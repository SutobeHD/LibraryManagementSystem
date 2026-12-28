import contextlib
import copy
import datetime
import json
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
import wave
import xml.etree.ElementTree as ET
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

import psutil
from mutagen.flac import FLAC
from mutagen.id3 import APIC, ID3

from . import timeline_render
from .analysis_cache import DEFAULT_DEPTH, DEPTH_RANK
from .config import EXPORT_DIR, FFMPEG_BIN, REKORDBOX_ROOT
from .database import db, db_lock
from .library_format_swap import file_type_for

try:
    import soundfile as sf

    _HAS_SOUNDFILE = True
except ImportError:
    _HAS_SOUNDFILE = False
    logger_import = logging.getLogger(__name__)
    logger_import.warning("soundfile not available — FLAC export disabled")

try:
    import lameenc

    _HAS_LAMEENC = True
except ImportError:
    _HAS_LAMEENC = False
    logger_import = logging.getLogger(__name__)
    logger_import.warning("lameenc not available — MP3 export disabled")

logger = logging.getLogger(__name__)


class XMLProcessor:
    REMOVE_STRINGS = ["(Original Mix)", "(Extended Mix)", "Original Mix"]
    MIN_TRACKS_THRESHOLD = 5
    MISSING_ARTIST_NAME = "!!SERVICE!!"
    MISSING_ARTIST_COLOR_ID = "8"

    @staticmethod
    def clean_tag(text: str) -> str:
        if not text:
            return ""
        cleaned = text.strip()
        for bad_str in XMLProcessor.REMOVE_STRINGS:
            if bad_str in cleaned:
                cleaned = cleaned.replace(bad_str, "")
        return " ".join(cleaned.split())

    @staticmethod
    def create_node(parent, name, type_id="0"):
        node = ET.SubElement(parent, "NODE")
        node.set("Name", name)
        node.set("Type", type_id)
        node.set("Count", "0")
        if type_id == "1":
            node.set("KeyType", "0")
            node.set("Entries", "0")
        return node

    @staticmethod
    def get_or_create_path(root_node, path_str):
        current_node = root_node
        parts = [p for p in path_str.replace("\\", "/").split("/") if p]
        for part in parts:
            found = None
            for child in current_node.findall("NODE"):
                if child.get("Name") == part and child.get("Type") == "0":
                    found = child
                    break
            if found:
                current_node = found
            else:
                current_node = XMLProcessor.create_node(current_node, part, "0")
        return current_node

    @staticmethod
    def process(input_path, output_path, artist_folder, label_folder):
        tree = ET.parse(input_path)
        root = tree.getroot()
        if root.tag != "DJ_PLAYLISTS":
            raise ValueError("Invalid Rekordbox XML")

        collection = root.find("COLLECTION")
        playlists_root = root.find("PLAYLISTS")
        if collection is None or playlists_root is None:
            raise ValueError("Invalid XML Structure")

        tracks = list(collection.findall("TRACK"))
        artist_map = defaultdict(list)
        label_map = defaultdict(list)

        for track in tracks:
            tid = track.get("TrackID")

            # Cleaning
            for attr in ["Name", "Artist", "Album", "Label"]:
                track.set(attr, XMLProcessor.clean_tag(track.get(attr, "")))

            # Service Check
            artist_val = track.get("Artist", "").strip()
            if not artist_val:
                track.set("Artist", XMLProcessor.MISSING_ARTIST_NAME)
                track.set("ColorID", XMLProcessor.MISSING_ARTIST_COLOR_ID)
                artist_val = XMLProcessor.MISSING_ARTIST_NAME

            if artist_val:
                artist_map[artist_val].append(tid)
            label_val = track.get("Label", "").strip()
            if label_val:
                label_map[label_val].append(tid)

        # Playlist Gen
        root_node = playlists_root.find("NODE")
        if root_node is None:
            root_node = XMLProcessor.create_node(playlists_root, "ROOT", "0")

        # Artists
        target_art = XMLProcessor.get_or_create_path(root_node, artist_folder)
        for art, tids in artist_map.items():
            if len(tids) >= XMLProcessor.MIN_TRACKS_THRESHOLD:
                pl = XMLProcessor.create_node(target_art, art, "1")
                pl.set("Entries", str(len(tids)))
                for t in tids:
                    ET.SubElement(pl, "TRACK").set("Key", t)

        # Labels
        target_lbl = XMLProcessor.get_or_create_path(root_node, label_folder)
        for lbl, tids in label_map.items():
            if len(tids) >= XMLProcessor.MIN_TRACKS_THRESHOLD:
                pl = XMLProcessor.create_node(target_lbl, lbl, "1")
                pl.set("Entries", str(len(tids)))
                for t in tids:
                    ET.SubElement(pl, "TRACK").set("Key", t)

        tree.write(output_path, encoding="utf-8", xml_declaration=True)
        return output_path


class SystemGuard:
    @staticmethod
    def is_rekordbox_running() -> bool:
        for proc in psutil.process_iter(["name"]):
            try:
                if "rekordbox" in proc.info["name"].lower():
                    return True
            except (AttributeError, KeyError, psutil.NoSuchProcess, psutil.AccessDenied) as e:
                logger.debug(
                    "services.is_rekordbox_running: skipped pid=%s (%s)",
                    proc.pid,
                    e,
                )
        return False


class RenderedEdit(NamedTuple):
    """What became of the library row of a rendered edit; the file itself is written."""

    #: Id the library gave the new row, None when no row was written.
    track_id: str | None
    #: Sentence for the user when the row is missing or incomplete, else None.
    library_note: str | None
    #: Real name in EXPORT_DIR; differs from the wanted one when that was taken.
    filename: str | None = None


class AudioEngine:
    @staticmethod
    def check_ffmpeg() -> bool:
        try:
            subprocess.run([FFMPEG_BIN, "-version"], capture_output=True, check=True, timeout=10)
            return True
        except (FileNotFoundError, OSError, subprocess.SubprocessError) as e:
            logger.error("FFmpeg not available at %s (%s)", FFMPEG_BIN, e)
            return False

    @staticmethod
    def render_segment(
        source_path: str,
        cuts: list,
        output_filename: str,
        fade_in=False,
        fade_out=False,
        *,
        row_refusal: Callable[[], str | None],
        plan: timeline_render.TimelinePlan | None = None,
    ) -> RenderedEdit:
        """Render ``cuts`` into ``EXPORT_DIR/output_filename`` and add it to the library.

        A name that is taken becomes "name (2)", see ``RenderedEdit.filename``. With a
        ``plan`` the edit is mixed from it and ``cuts`` is not read.

        ``row_refusal`` is asked right before the row is written (a render takes minutes,
        Rekordbox can start meanwhile): a reason keeps the file and writes no row. A row
        that could not be written never fails the render, ``library_note`` says so.
        """
        if not AudioEngine.check_ffmpeg():
            raise RuntimeError(
                "FFmpeg not installed or not found in system PATH. Please install FFmpeg."
            )
        if not os.path.exists(source_path):
            raise FileNotFoundError(f"File not found: {source_path}")
        temp_files = []
        # Everything unfinished lives here and goes with the folder, also after an error
        work = Path(tempfile.mkdtemp(prefix="temp_", dir=EXPORT_DIR))
        try:
            # ── Build timeline plan: (src_path, src_start, src_end) tuples ────
            # cuts may contain three types:
            #   - 'delete' / no type with start/end: remove that range from the source timeline
            #   - 'insert': paste an extra slice at insertAt (from src, range [start..end])
            # Anything not explicitly an insert/delete is treated as a literal slice
            # (legacy "make-section" mode — preserves backwards compatibility).

            try:
                src_dur = (
                    AudioEngine.get_duration(source_path)
                    if hasattr(AudioEngine, "get_duration")
                    else None
                )
            except Exception:
                src_dur = None
            if src_dur is None:
                # ffprobe fallback
                try:
                    pr = subprocess.run(
                        [
                            FFMPEG_BIN.replace("ffmpeg", "ffprobe"),
                            "-v",
                            "error",
                            "-show_entries",
                            "format=duration",
                            "-of",
                            "default=noprint_wrappers=1:nokey=1",
                            source_path,
                        ],
                        capture_output=True,
                        text=True,
                        timeout=10,
                    )
                    src_dur = float(pr.stdout.strip()) if pr.returncode == 0 else 0
                except Exception:
                    src_dur = 0

            has_modes = any(c.get("type") in ("insert", "delete", "cut") for c in cuts)
            timeline = []  # ordered (src, t_start, t_end)

            if plan is not None:
                temp_files.append(
                    timeline_render.mix_to_wav(plan, work, fade_in=fade_in, fade_out=fade_out)
                )
            elif has_modes:
                # 1. Start from full track
                base_segments = [(source_path, 0.0, float(src_dur))]
                # 2. Apply deletes (type == 'delete' or 'cut')
                for c in [c for c in cuts if c.get("type") in ("delete", "cut")]:
                    cs, ce = float(c["start"]), float(c["end"])
                    if ce <= cs:
                        continue
                    new_segs = []
                    for s, ts, te in base_segments:
                        if ce <= ts or cs >= te:
                            new_segs.append((s, ts, te))
                            continue
                        if cs > ts:
                            new_segs.append((s, ts, cs))
                        if ce < te:
                            new_segs.append((s, ce, te))
                    base_segments = new_segs
                timeline = list(base_segments)
                # 3. Apply inserts at insertAt position on the (already-deleted) timeline
                for c in [c for c in cuts if c.get("type") == "insert"]:
                    insert_at = float(c.get("insertAt", 0))
                    seg_src = c.get("src", source_path)
                    if not os.path.exists(seg_src):
                        seg_src = source_path
                    seg_start, seg_end = float(c["start"]), float(c["end"])
                    if seg_end <= seg_start:
                        continue
                    # Walk current timeline, find the segment that contains insert_at
                    new_tl = []
                    cursor = 0.0
                    inserted = False
                    for s, ts, te in timeline:
                        seg_dur = te - ts
                        if not inserted and cursor + seg_dur >= insert_at:
                            split_offset = insert_at - cursor
                            split_point = ts + split_offset
                            if split_offset > 0:
                                new_tl.append((s, ts, split_point))
                            new_tl.append((seg_src, seg_start, seg_end))
                            if split_point < te:
                                new_tl.append((s, split_point, te))
                            inserted = True
                        else:
                            new_tl.append((s, ts, te))
                        cursor += seg_dur
                    if not inserted:
                        new_tl.append((seg_src, seg_start, seg_end))
                    timeline = new_tl
            else:
                # Legacy: literal cut list = ordered output segments
                for c in cuts:
                    s = c.get("src", source_path)
                    if not os.path.exists(s):
                        s = source_path
                    timeline.append((s, float(c["start"]), float(c["end"])))

            for i, (cut_src, start, end) in enumerate(timeline):
                duration = end - start

                # Skip zero-duration segments which cause FFmpeg to fail
                if duration <= 0:
                    logger.warning(f"Skipping zero-duration segment at index {i} ({start} - {end})")
                    continue

                logger.info(f"[Segment {i}] Checking source: {cut_src}")
                if not cut_src or not os.path.exists(cut_src):
                    logger.warning(
                        f"Segment source not found: {cut_src}, falling back to master source"
                    )
                    cut_src = source_path

                temp = work / f"segment_{i}.wav"

                filters = []
                if fade_in and i == 0:
                    filters.append("afade=t=in:st=0:d=1.0")
                if fade_out and i == len(timeline) - 1:
                    filters.append(f"afade=t=out:st={max(0, duration - 1)}:d=1.0")
                f_arg = ["-af", ",".join(filters)] if filters else []

                # Sample-accurate seek: -ss AFTER -i (decode then trim) to avoid
                # keyframe drift that misaligns pasted regions.
                cmd = [
                    FFMPEG_BIN,
                    "-y",
                    "-i",
                    cut_src,
                    "-ss",
                    str(max(0, start)),
                    "-t",
                    str(duration),
                    *f_arg,
                    "-vn",
                    "-map",
                    "0:a",
                    "-ar",
                    "44100",
                    "-ac",
                    "2",
                    "-c:a",
                    "pcm_s16le",
                    str(temp),
                ]
                logger.info(f"[Segment {i}] FFmpeg command: {' '.join(cmd)}")
                logger.info(
                    f"[Segment {i}] Cut details - start: {start}s, end: {end}s, duration: {duration}s"
                )
                logger.info(f"[Segment {i}] Source file: {cut_src}")
                logger.info(f"[Segment {i}] Source exists: {os.path.exists(cut_src)}")
                logger.info(f"[Segment {i}] Output file: {temp}")

                _ffmpeg_t0 = time.monotonic()
                result = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=timeline_render.FFMPEG_TIMEOUT_S,
                )
                _ffmpeg_elapsed = time.monotonic() - _ffmpeg_t0
                if result.returncode != 0:
                    logger.error(
                        f"[Segment {i}] FFmpeg FAILED (rc={result.returncode}, elapsed={_ffmpeg_elapsed:.2f}s)"
                    )
                    logger.error(f"[Segment {i}] STDERR: {result.stderr}")
                    logger.error(f"[Segment {i}] STDOUT: {result.stdout}")
                    raise RuntimeError(f"FFmpeg failed for segment {i}: {result.stderr}")

                logger.info(
                    f"[Segment {i}] FFmpeg ok: rc=0 elapsed=%.2fs out=%s" % (_ffmpeg_elapsed, temp),
                )
                temp_files.append(temp)

            if not temp_files:
                raise ValueError("No valid segments to render")

            # Written here first, moved to its free name once complete
            output_ext = Path(output_filename).suffix.lower()
            final_path = work / f"out{output_ext}"

            # Always concatenate as WAV first
            wav_path = work / "concat.wav" if output_ext != ".wav" else final_path

            # Use Python's wave module to concatenate the standardized WAV files
            with wave.open(str(wav_path), "wb") as outfile:
                with wave.open(str(temp_files[0]), "rb") as infile:
                    outfile.setparams(infile.getparams())

                for tf in temp_files:
                    with wave.open(str(tf), "rb") as infile:
                        outfile.writeframes(infile.readframes(infile.getnframes()))

            logger.info(f"Concatenated WAV to {wav_path}")

            # Convert to target format if not WAV
            if output_ext == ".mp3":
                if not _HAS_LAMEENC:
                    raise RuntimeError("MP3 export requires lameenc: pip install lameenc")
                # Read concatenated WAV as raw PCM samples, encode with lameenc (LAME)
                with wave.open(str(wav_path), "rb") as wf:
                    channels = wf.getnchannels()
                    sample_rate = wf.getframerate()
                    n_frames = wf.getnframes()
                    raw_pcm = wf.readframes(n_frames)
                # lameenc expects int16 interleaved samples
                encoder = lameenc.Encoder()
                encoder.set_bit_rate(320)
                encoder.set_in_sample_rate(sample_rate)
                encoder.set_channels(channels)
                encoder.set_quality(2)  # 2 = near-best, 7 = fastest
                mp3_data = encoder.encode(raw_pcm)
                mp3_data += encoder.flush()
                with open(str(final_path), "wb") as f:
                    f.write(mp3_data)
                with contextlib.suppress(OSError):
                    os.remove(str(wav_path))
                logger.info(f"Encoded MP3 via lameenc: {final_path} ({len(mp3_data) // 1024} KB)")
            elif output_ext == ".flac":
                if not _HAS_SOUNDFILE:
                    raise RuntimeError("FLAC export requires soundfile: pip install soundfile")
                # Read WAV via soundfile and re-encode as FLAC (lossless)
                data, sample_rate = sf.read(str(wav_path), dtype="int16")
                sf.write(str(final_path), data, sample_rate, subtype="PCM_16", format="FLAC")
                with contextlib.suppress(OSError):
                    os.remove(str(wav_path))
                logger.info(f"Encoded FLAC via soundfile: {final_path}")
            else:
                logger.info(f"Exported WAV: {final_path}")

            final_path = timeline_render.publish(
                final_path, EXPORT_DIR / output_filename, AudioEngine._library_has_file
            )

            # Library row (optional: the export stays a success without it)
            try:
                orig_track = None
                for t in db.tracks.values():
                    if t.get("path") == source_path:
                        orig_track = t
                        break

                kind_map = {".wav": "WAV File", ".mp3": "MP3 File", ".flac": "FLAC File"}
                total_duration = (
                    plan.length_s if plan else sum([c["end"] - c["start"] for c in cuts])
                )

                edit_name = final_path.stem
                track_data = {
                    # XML mode takes this id, live mode gets its own from master.db
                    "TrackID": f"R_{uuid.uuid4().hex[:12]}",
                    "Name": edit_name,
                    # Live mode reads "Title" (master.db rows were created untitled)
                    "Title": edit_name,
                    "Artist": orig_track.get("Artist", "LibraryManagementSystem")
                    if orig_track
                    else "LibraryManagementSystem",
                    "Album": "Edits",
                    "Genre": orig_track.get("Genre", "") if orig_track else "",
                    "Kind": kind_map.get(output_ext, "Audio File"),
                    "Size": str(final_path.stat().st_size),
                    "TotalTime": str(int(total_duration)),
                    "DateAdded": datetime.datetime.now().strftime("%Y-%m-%d"),
                    "Bitrate": "320" if output_ext == ".mp3" else "2304",
                    "SampleRate": "44100",
                    # EXPORT_DIR is "./exports": a relative path made a master.db row
                    # Rekordbox can never resolve ("exports/edit.wav").
                    "path": str(final_path.resolve()),
                    "BPM": orig_track.get("BPM", orig_track.get("AverageBpm", "0"))
                    if orig_track
                    else "0",
                }

                row = AudioEngine._add_rendered_row(track_data, row_refusal)
                return row._replace(filename=final_path.name)
            except Exception as db_err:  # rbox raises its own error types
                logger.warning("op=render_row file=%s failed: %s", final_path.name, db_err)
                return RenderedEdit(None, f"Not added to the library: {db_err}", final_path.name)
        except Exception as e:
            logger.error(f"Render failed: {e}")
            raise RuntimeError(f"Render failed: {e}")
        finally:
            shutil.rmtree(work, ignore_errors=True)
            if work.exists():
                logger.warning("op=render could not remove %s", work)

    @staticmethod
    def _library_has_file(path: Path) -> bool:
        """Whether a track points at ``path``. Its file may be gone: a new one under that
        name would play with the length and the cues of the old edit."""
        full = path.resolve()
        try:
            with db_lock():
                if db.mode == "live":
                    return db.active_db.db.get_content_by_path(full.as_posix()) is not None
                wanted = os.path.normcase(full)
                return any(
                    os.path.normcase(str(t.get("path") or "")) == wanted for t in db.tracks.values()
                )
        except Exception as e:  # rbox raises its own error types; the row check follows anyway
            logger.warning("op=render_name file=%s lookup failed: %s", path.name, e)
            return False

    @staticmethod
    def _add_rendered_row(
        track_data: dict[str, Any], row_refusal: Callable[[], str | None]
    ) -> RenderedEdit:
        """Write the library row of a rendered file. Raises when no row was written.

        One ``db_lock`` over check and write: waiting for another writer after the check
        would leave Rekordbox time to start.
        """
        path = track_data["path"]
        # rbox stores and looks up FolderPath with forward slashes, also on Windows
        row_path = Path(path).as_posix()
        with db_lock():
            refusal = row_refusal()
            if refusal:
                logger.warning("op=render_row file=%s skipped: %s", Path(path).name, refusal)
                return RenderedEdit(None, f"Not added to the library: {refusal}")

            live = db.active_db if db.mode == "live" else None
            if live is not None and live.db.get_content_by_path(row_path) is not None:
                return RenderedEdit(
                    None, "Not added again: the library already has a track for this file."
                )
            try:
                tid = db.add_track(track_data)
            except Exception as e:
                # The live writer creates the row first and fills it after. rbox cannot
                # delete a row, so a failure in between leaves one the user must know of.
                row = live.db.get_content_by_path(row_path) if live is not None else None
                if row is None:
                    raise
                logger.error("op=render_row tid=%s incomplete: %s", row.id, e)
                return RenderedEdit(
                    str(row.id), f"Added to the library, but its details are incomplete: {e}"
                )
            if not tid:
                raise RuntimeError("the library returned no track id")
            if not db.save():  # XML file not writable: take the row out of memory again
                db.delete_track(tid)
                raise RuntimeError("the library file could not be saved")
            note = (
                AudioEngine._row_gap_note(live, str(tid), track_data) if live is not None else None
            )
            return RenderedEdit(str(tid), note)

    @staticmethod
    def _row_gap_note(live: Any, tid: str, track_data: dict[str, Any]) -> str | None:
        """Sentence for the user when length, BPM or file type did not land in master.db.

        ``LiveRekordboxDB.add_track`` only logs a refused write of these columns and still
        returns the id, so the row is read back and compared. None when all is there.
        """
        try:
            row = live.db.get_content_by_id(tid)
        except Exception as e:  # rbox raises its own error types
            logger.error("op=render_row tid=%s read-back failed: %s", tid, e)
            return f"Added to the library, but its details could not be checked: {e}"
        try:
            bpm = round(float(track_data.get("BPM") or 0) * 100)
        except (TypeError, ValueError):
            bpm = 0
        wanted = {
            "length": ("length", round(float(track_data["TotalTime"]))),
            "BPM": ("bpm", bpm),
            "file type": ("file_type", file_type_for(track_data["path"])),
        }
        # 0 = the writer had nothing to write (source without BPM, edit under a second)
        missing = [
            label
            for label, (column, value) in wanted.items()
            if value > 0 and getattr(row, column, None) != value
        ]
        if not missing:
            return None
        logger.error("op=render_row tid=%s incomplete: missing %s", tid, missing)
        return (
            "Added to the library, but its details are incomplete: "
            f"{', '.join(missing)} could not be written."
        )

    @staticmethod
    def slice_audio(source_path: str, start: float, end: float):
        if not AudioEngine.check_ffmpeg():
            raise RuntimeError("FFmpeg not found")

        if not os.path.exists(source_path):
            raise FileNotFoundError(f"Source not found: {source_path}")

        duration = end - start
        if duration <= 0:
            raise ValueError("Invalid duration")

        unique_id = f"slice_{int(time.time() * 1000)}"
        temp_path = EXPORT_DIR / f"{unique_id}.wav"

        # Standardize to WAV PCM for frontend compatibility
        cmd = [
            FFMPEG_BIN,
            "-y",
            "-ss",
            str(float(start)),
            "-t",
            str(float(duration)),
            "-i",
            source_path,
            "-ac",
            "2",
            "-ar",
            "44100",
            "-c:a",
            "pcm_s16le",
            str(temp_path),
        ]

        try:
            logger.info("ffmpeg slice start: args=%s", " ".join(cmd))
            _t0 = time.monotonic()
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeline_render.FFMPEG_TIMEOUT_S,
            )
            _elapsed = time.monotonic() - _t0
            if result.returncode != 0:
                logger.error(
                    "ffmpeg slice FAILED: rc=%s elapsed=%.2fs stderr=%s",
                    result.returncode,
                    _elapsed,
                    result.stderr,
                )
                raise RuntimeError(f"FFmpeg slice failed: {result.stderr}")
            logger.info(
                "ffmpeg slice done: rc=0 elapsed=%.2fs out=%s",
                _elapsed,
                temp_path,
            )
            return str(temp_path)
        except Exception as e:
            logger.error(f"Slice error: {e}")
            raise e

    @staticmethod
    def generate_multiband_waveform(path: str, pixels_per_second: int = 50):
        """Generates 3-band waveform data for professional visualization."""
        import numpy as np
        from scipy.signal import butter, lfilter

        from .librosa_loader import load_librosa

        librosa = load_librosa()

        logger.info(f"Generating multiband waveform for {path} at {pixels_per_second} pps")

        # 1. Load audio (Mono, downsampled for speed)
        y, sr = librosa.load(path, sr=22050, mono=True)
        duration = librosa.get_duration(y=y, sr=sr)
        points = int(duration * pixels_per_second)

        # 2. Filter Design
        def butter_lowpass(cut, fs, order=3):
            nyq = 0.5 * fs
            c = cut / nyq
            return butter(order, c, btype="low")

        def butter_bandpass(lowcut, highcut, fs, order=3):
            nyq = 0.5 * fs
            return butter(order, [lowcut / nyq, highcut / nyq], btype="band")

        def butter_highpass(cut, fs, order=3):
            nyq = 0.5 * fs
            return butter(order, cut / nyq, btype="high")

        # 3. Apply Filters (Low: <250Hz, Mid: 250-2500Hz, High: >2500Hz)
        b_l, a_l = butter_lowpass(250, sr)
        b_m, a_m = butter_bandpass(250, 2500, sr)
        b_h, a_h = butter_highpass(2500, sr)

        y_l = lfilter(b_l, a_l, y)
        y_m = lfilter(b_m, a_m, y)
        y_h = lfilter(b_h, a_h, y)

        # 4. Extract Envelope (RMS)
        hop = max(1, len(y) // points)

        def get_envelopes(data):
            # Pad to match points exactly
            env = librosa.feature.rms(y=data, frame_length=hop * 2, hop_length=hop)[0]
            if len(env) > points:
                env = env[:points]
            elif len(env) < points:
                env = np.pad(env, (0, points - len(env)))
            return env

        low_env = get_envelopes(y_l)
        mid_env = get_envelopes(y_m)
        high_env = get_envelopes(y_h)

        # 5. Normalize (Global)
        glob_max = max(np.max(low_env), np.max(mid_env), np.max(high_env))
        if glob_max > 0:
            low_env = (low_env / glob_max).round(4)
            mid_env = (mid_env / glob_max).round(4)
            high_env = (high_env / glob_max).round(4)

        return {
            "low": low_env.tolist(),
            "mid": mid_env.tolist(),
            "high": high_env.tolist(),
            "duration": duration,
            "points": points,
        }


class FileManager:
    @staticmethod
    def move_track(current, target_folder):
        src, dst_dir = Path(current), Path(target_folder)
        if not src.exists():
            raise FileNotFoundError()
        dst_dir.mkdir(parents=True, exist_ok=True)
        dst = dst_dir / src.name
        counter = 1
        while dst.exists():
            if src.resolve() == dst.resolve():
                return str(dst)
            dst = dst_dir / f"{src.stem}_{counter}{src.suffix}"
            counter += 1
        shutil.move(str(src), str(dst))
        return str(dst)


class LibraryTools:
    @staticmethod
    def find_duplicates():
        if not db.tracks:
            return []
        # Basic duplicate detection by Name and Artist
        counts = defaultdict(list)
        for tid, track in db.tracks.items():
            # `or ""`: a live row can hold Title None (16 on a real library), which
            # crashed the scan. No title is no evidence of a duplicate: 14 untitled
            # "New Import" rows formed one group.
            key = (
                (track.get("Title") or "").strip().lower(),
                (track.get("Artist") or "").strip().lower(),
            )
            if not key[0]:
                continue
            counts[key].append(tid)

        duplicates = []
        for key, ids in counts.items():
            if len(ids) > 1:
                duplicates.append(
                    {
                        "Title": db.tracks[ids[0]].get("Title"),
                        "Artist": db.tracks[ids[0]].get("Artist"),
                        "count": len(ids),
                        "ids": ids,
                    }
                )
        return duplicates

    TITLE_ARTIST_SEPARATORS = (" - ", " – ", " — ", " | ")

    @staticmethod
    def plan_clean_titles(track_ids: list[str]) -> list[dict[str, str]]:
        """Titles that repeat the artist, ``[{id, old, new}]``. Reads only.

        One rule: the title split at the first separator (" - ", " – ", " — ", " | ")
        whose first or last part equals the artist (case-insensitive) loses that
        part: "Odymel - Your Eyes" by Odymel -> "Your Eyes". Brackets ("(feat. X)",
        "[Remix]") and non-ASCII stay as they are. A title that would come out
        empty is left alone.
        """
        plan: list[dict[str, str]] = []
        for tid in dict.fromkeys(str(t) for t in track_ids):
            track = db.get_track_details(tid)
            if not track:
                continue
            title = track.get("Title") or ""
            artist = (track.get("Artist") or "").strip().casefold()
            if not title or not artist:
                continue
            new_title = title
            for sep in LibraryTools.TITLE_ARTIST_SEPARATORS:
                if sep not in title:
                    continue
                parts = title.split(sep)
                if parts[0].strip().casefold() == artist:
                    new_title = sep.join(parts[1:]).strip()
                    break
                if parts[-1].strip().casefold() == artist:
                    new_title = sep.join(parts[:-1]).strip()
                    break
            if new_title and new_title != title:
                plan.append({"id": tid, "old": title, "new": new_title})
        return plan

    @staticmethod
    def clean_track_titles(
        track_ids: list[str],
        dry_run: bool = False,
        write_title: Any = None,
    ) -> dict[str, Any]:
        """Apply ``plan_clean_titles``. ``dry_run`` returns the plan, writes nothing.

        ``write_title(tid, title)`` writes one title and returns the file-tag
        status; the route passes the normal track edit (master.db, then the file
        tag when ``write_tags_to_files`` is on). Default: master.db only. ``success``
        keeps each old title, so a caller can write it back.
        """
        plan = LibraryTools.plan_clean_titles(track_ids)
        results: dict[str, Any] = {"dry_run": dry_run, "success": [], "errors": []}
        if dry_run:
            results["success"] = plan
            return results
        for item in plan:
            try:
                if write_title is not None:
                    file_tags = write_title(item["id"], item["new"])
                elif db.update_tracks_metadata([item["id"]], {"Title": item["new"]}):
                    file_tags = "skipped"
                else:
                    raise RuntimeError("library write returned False")
            except Exception as e:  # rbox and the track-field checks raise their own types
                logger.warning("op=clean_titles tid=%s err=%s", item["id"], e)
                results["errors"].append({"id": item["id"], "error": str(e)})
                continue
            results["success"].append({**item, "file_tags": file_tags})
        return results

    @staticmethod
    def _legacy_by_artist_folder(auto_folder_id: str) -> dict[str, Any] | None:
        """The folder the retired "By Artist" generator left behind, if any."""
        node = next(
            (
                p
                for p in db.playlists
                if p.get("Name") == "By Artist" and p.get("ParentID") == auto_folder_id
            ),
            None,
        )
        if not node:
            return None
        return {
            "id": node.get("ID"),
            "name": node.get("Name"),
            "playlists": sum(1 for p in db.playlists if p.get("ParentID") == node.get("ID")),
        }

    @staticmethod
    def generate_smart_playlists(
        artist_threshold: int = 5, label_threshold: int = 5
    ) -> dict[str, Any]:
        """Build the "By Label" auto-playlists. Artists are no longer generated here.

        The retired "By Artist" branch grouped on the raw ``track["Artist"]``
        string, so `boys noize` and `Boys Noize` became two folders, and its
        per-artist loop created unconditionally — every re-run duplicated every
        playlist. The `Artists` folder in Rekordbox now belongs to
        ``app/artist_store/projection.py``, which is alias-aware, id-mapped and
        idempotent. ``artist_threshold`` is accepted for call compatibility and
        ignored.

        Returns a report. ``legacy_by_artist`` is non-None while a folder from
        the old generator is still in the library — nothing deletes it here; the
        user's playlists are theirs to keep or remove.

        Re-runs reuse the label's playlist in "By Label" and only add tracks it
        lacks (``labels_updated`` / ``tracks_added``); nothing is ever removed.
        Every run used to create each label playlist again, side by side.
        """
        with db_lock():
            return LibraryTools._generate_label_playlists(label_threshold)

    @staticmethod
    def _generate_label_playlists(label_threshold: int) -> dict[str, Any]:
        artists_note = {
            "source": "artist_hub",
            "endpoint": "/api/artists/projection/sync",
            "note": (
                "Artist playlists come from the Artist Hub projection "
                "(folder 'Artists'); this generator no longer writes them."
            ),
        }
        label_map = defaultdict(list)
        for tid, track in db.tracks.items():
            label = track.get("Label")
            if label:
                label_map[label].append(tid)

        # 1. Ensure "Auto Playlists" folder
        auto_folder_node = next(
            (p for p in db.playlists if p["Name"] == "Auto Playlists" and p["Type"] == "0"), None
        )
        if not auto_folder_node:
            auto_folder_node = db.create_playlist(
                "Auto Playlists", parent_id="ROOT", is_folder=True
            )

        if not auto_folder_node:
            return {
                "ok": False,
                "labels_created": 0,
                "artists": artists_note,
                "legacy_by_artist": None,
            }
        auto_folder_id = auto_folder_node["ID"]

        legacy_by_artist = LibraryTools._legacy_by_artist_folder(auto_folder_id)

        # 2. Labels Folder
        lbl_folder_node = next(
            (
                p
                for p in db.playlists
                if p["Name"] == "By Label" and p["ParentID"] == auto_folder_id
            ),
            None,
        )
        if not lbl_folder_node:
            lbl_folder_node = db.create_playlist(
                "By Label", parent_id=auto_folder_id, is_folder=True
            )

        labels_created = labels_updated = labels_unchanged = tracks_added = 0
        failed: list[str] = [] if lbl_folder_node else ["By Label"]
        if lbl_folder_node:
            lbl_folder_id = lbl_folder_node["ID"]
            existing = {
                p["Name"]: p
                for p in db.playlists
                if p.get("ParentID") == lbl_folder_id and p.get("Type") == "1"
            }
            for lbl, tids in label_map.items():
                if len(tids) < label_threshold:
                    continue
                node = existing.get(lbl)
                if node is None:
                    if db.create_playlist(lbl, parent_id=lbl_folder_id, tracks=tids):
                        labels_created += 1
                    else:
                        failed.append(lbl)
                    continue
                have = set(db.get_playlist_track_ids(node["ID"]))
                missing = [t for t in tids if t not in have]
                added = sum(1 for t in missing if db.add_track_to_playlist(node["ID"], t))
                tracks_added += added
                if added < len(missing):
                    failed.append(lbl)
                if added:
                    labels_updated += 1
                elif not missing:
                    labels_unchanged += 1

        db.save()
        return {
            "ok": not failed,
            "labels_created": labels_created,
            "labels_updated": labels_updated,
            "labels_unchanged": labels_unchanged,
            "tracks_added": tracks_added,
            "labels_failed": failed,
            "artists": artists_note,
            "legacy_by_artist": legacy_by_artist,
        }

    @staticmethod
    def smart_rename(track_ids, pattern):
        from .smart_rename import rename_tracks

        return rename_tracks(db, track_ids, pattern)


class SettingsManager:
    CONFIG = Path("settings.json")
    DEFAULT = {
        "default_export_format": "wav",
        "default_export_dir": "",  # If empty, falls back to EXPORT_DIR (./exports). User can pick any folder.
        "ffmpeg_path": "",  # Full-build FFmpeg override for format-swap; empty = auto-detect
        "theme": "dark",
        "auto_snap": True,
        "db_path": "",
        "artist_view_threshold": 0,
        "ranking_filter_mode": "all",  # all, unrated, untagged
        "insights_playcount_threshold": 0,
        "insights_bitrate_threshold": 320,
        "hide_streaming": False,
        "remember_lib_mode": False,
        "last_lib_mode": "xml",
        "soundcloud_auth_token": "",
        "sc_sync_folder_id": None,  # local Rekordbox playlist ID to create SC playlists inside
        "sc_auth_mode": "gui",  # "gui" = in-app OAuth window | "browser" = OS default browser
        "sc_download_format": "aiff",  # aiff|alac|flac|wav|mp3|original ("auto" = original)
        "analysis_depth": DEFAULT_DEPTH,  # "rekordbox" | "high" — how much run_full_analysis computes
        "legacy_pdb_stub": False,  # opt-in: write header-only export.pdb for CDJ-2000nxs2 (experimental — see app/usb_pdb.py)
        "scan_folders": [],  # absolute paths watched for new audio files (FolderWatcher)
        "import_backup_dir": "",  # 'Backup originals' folder; "" = ~/Music/LMS Import Originals
        # opt-in: refresh favourite catalogues while the app is idle (artist_store.sync)
        "artist_background_sync": False,
    }
    # Caps mirror app/main.py SetReq validator. Load-path is intentionally
    # tolerant: legacy settings.json files predating the validator must keep
    # the app bootable. We strip silently (logger.info, not warning) so the
    # next user-driven Save round-trips a clean payload through SetReq.
    _LOAD_MAX_KEYS = 64
    _LOAD_MAX_KEY_LEN = 64
    _LOAD_MAX_VALUE_BYTES = 8 * 1024
    _LOAD_MAX_LIST_ITEMS = 256
    # Retired keys stripped on load so a stale settings.json stops round-tripping them.
    # analysis_quality (fast/standard/thorough) was never read; analysis_depth replaces it.
    # sc_aggressive_mode + its two reveal flags: hidden SoundCloud switch, removed 2026-12-23.
    _LEGACY_KEYS = frozenset(
        {
            "analysis_quality",
            "sc_aggressive_mode",
            "_sc_expert_clicks",
            "_sc_expert_revealed",
        }
    )

    @classmethod
    def _sanitize_loaded(cls, data: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k, v in data.items():
            if k in cls._LEGACY_KEYS:
                logger.info("settings: dropped key=%s reason=legacy", k)
                continue
            if not isinstance(k, str) or len(k) > cls._LOAD_MAX_KEY_LEN:
                logger.info(
                    "settings: dropped key=%s reason=key_len>%d",
                    str(k)[:64],
                    cls._LOAD_MAX_KEY_LEN,
                )
                continue
            if isinstance(v, list) and len(v) > cls._LOAD_MAX_LIST_ITEMS:
                logger.info(
                    "settings: dropped key=%s reason=list_items>%d",
                    k,
                    cls._LOAD_MAX_LIST_ITEMS,
                )
                continue
            if isinstance(v, dict) and len(v) > cls._LOAD_MAX_KEYS:
                logger.info(
                    "settings: dropped key=%s reason=dict_keys>%d",
                    k,
                    cls._LOAD_MAX_KEYS,
                )
                continue
            try:
                size = len(json.dumps(v, separators=(",", ":"), default=str).encode("utf-8"))
            except (TypeError, ValueError):
                logger.info("settings: dropped key=%s reason=unserializable", k)
                continue
            if size > cls._LOAD_MAX_VALUE_BYTES:
                logger.info(
                    "settings: dropped key=%s reason=value_bytes>%d",
                    k,
                    cls._LOAD_MAX_VALUE_BYTES,
                )
                continue
            out[k] = v
        return out

    @classmethod
    def analysis_depth(cls, override: str | None = None) -> str:
        """The analysis depth to run with: ``override`` if given, else the stored setting.

        Call once per job in the main process and pass the value down; worker
        processes must not read settings.json (``CONFIG`` is cwd-relative).
        """
        if override is not None:
            if override not in DEPTH_RANK:
                raise ValueError(f"unknown analysis depth {override!r}")
            return override
        return str(cls.load().get("analysis_depth", DEFAULT_DEPTH))

    @classmethod
    def load(cls) -> dict[str, Any]:
        try:
            with open(cls.CONFIG, encoding="utf-8") as f:
                raw = json.load(f)
            if not isinstance(raw, dict):
                logger.warning(
                    "services.SettingsManager.load: non-dict payload, using defaults",
                )
                return dict(cls.DEFAULT)
            sanitized = cls._sanitize_loaded(raw)
            merged = {**cls.DEFAULT, **sanitized}
            # SetReq.model_dump() writes undeclared Literal fields as null; GET must
            # still hand the frontend a valid depth.
            stored_depth = merged.get("analysis_depth")
            if not isinstance(stored_depth, str) or stored_depth not in DEPTH_RANK:
                merged["analysis_depth"] = DEFAULT_DEPTH
            return merged
        except FileNotFoundError:
            # No settings file yet — the normal state of a fresh install, and
            # the defaults are the right answer. Not worth a WARNING on every
            # boot (it fired twice per startup and read as a fault).
            logger.debug("services.SettingsManager.load: no %s yet, using defaults", cls.CONFIG)
            return dict(cls.DEFAULT)
        except (OSError, json.JSONDecodeError) as e:
            # A settings file that exists but cannot be read IS a fault:
            # the user's configuration is silently not being applied.
            logger.warning(
                "services.SettingsManager.load: %s unreadable, using defaults — %s",
                cls.CONFIG,
                e,
            )
            return dict(cls.DEFAULT)

    @classmethod
    def save(cls, cfg: dict[str, Any]) -> None:
        """Write settings atomically: tmp file + os.replace.

        A crash mid-write would otherwise leave ``settings.json`` truncated
        and the next startup would silently fall back to defaults.
        """
        payload = json.dumps(cfg, indent=2)
        tmp_path = cls.CONFIG.with_suffix(cls.CONFIG.suffix + ".tmp")
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                f.write(payload)
            os.replace(tmp_path, cls.CONFIG)
        except OSError as e:
            logger.error(
                "services.SettingsManager.save: write failed err=%s",
                e,
            )
            with contextlib.suppress(OSError):
                tmp_path.unlink()
            raise


class MetadataManager:
    """Manual name mappings (artist / label / album merges).

    ``get_mapped_name`` runs once per track while the artist and label lists
    are built, so the parsed file is cached instead of re-read per lookup.
    The cached dict is never mutated in place: ``load()`` hands out a deep
    copy and ``save()`` swaps in a new one only after the write succeeded.
    That is what lets the lookup read it without taking the lock.
    """

    MAPPINGS_FILE = Path("metadata_mappings.json")
    # Hand edits to the file are picked up at most this late. A stat per
    # lookup (~29 us on Windows) would cost more than the cache saves.
    _RECHECK_INTERVAL_S = 2.0

    _cache: dict[str, dict[str, str]] | None = None
    _cache_key: Path | None = None
    _cache_sig: tuple[int, int] | None = None
    _cache_checked_at = 0.0
    _cache_lock = threading.RLock()

    @staticmethod
    def _empty() -> dict[str, dict[str, str]]:
        return {"artists": {}, "labels": {}, "albums": {}}

    @staticmethod
    def _file_sig(path: Path) -> tuple[int, int] | None:
        try:
            st = path.stat()
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size)

    @classmethod
    def _read_from_disk(cls, path: Path) -> dict[str, dict[str, str]]:
        if not path.exists():
            return cls._empty()
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError) as e:
            logger.warning(
                "services.MetadataManager.load: returning empty mappings — %s",
                e,
            )
            return cls._empty()
        if not isinstance(data, dict):
            logger.warning(
                "services.MetadataManager.load: non-dict payload, returning empty mappings",
            )
            return cls._empty()
        return data

    @classmethod
    def _mappings(cls) -> dict[str, dict[str, str]]:
        """The cached mappings. Shared and read-only — never mutate the result."""
        cache = cls._cache
        if (
            cache is not None
            and cls._cache_key is cls.MAPPINGS_FILE
            and time.monotonic() - cls._cache_checked_at < cls._RECHECK_INTERVAL_S
        ):
            return cache
        with cls._cache_lock:
            path = cls.MAPPINGS_FILE
            # Signature before content: a write racing the read leaves a stale
            # signature, which only forces one more re-read later.
            sig = cls._file_sig(path)
            if cls._cache is not None and cls._cache_key is path and cls._cache_sig == sig:
                cls._cache_checked_at = time.monotonic()
                return cls._cache
            data = cls._read_from_disk(path)
            cls._cache = data
            cls._cache_key = path
            cls._cache_sig = sig
            cls._cache_checked_at = time.monotonic()
            return data

    @classmethod
    def load(cls) -> dict[str, dict[str, str]]:
        return copy.deepcopy(cls._mappings())

    @classmethod
    def save(cls, data: dict[str, dict[str, str]]) -> None:
        """Write atomically (tmp + os.replace), then update the cache.

        On a failed write the cache keeps the previous mappings, so a merge
        the file does not hold is never applied in memory either.
        """
        payload = json.dumps(data, indent=2)
        with cls._cache_lock:
            path = cls.MAPPINGS_FILE
            tmp_path = path.with_suffix(path.suffix + ".tmp")
            try:
                with open(tmp_path, "w", encoding="utf-8") as f:
                    f.write(payload)
                os.replace(tmp_path, path)
            except OSError as e:
                logger.error("services.MetadataManager.save: write failed err=%s", e)
                with contextlib.suppress(OSError):
                    tmp_path.unlink()
                raise
            cls._cache = copy.deepcopy(data)
            cls._cache_key = path
            cls._cache_sig = cls._file_sig(path)
            cls._cache_checked_at = time.monotonic()

    @classmethod
    def add_mapping(cls, category: str, source_name: str, target_name: str) -> None:
        # Held across load + save so two concurrent merges cannot drop one.
        with cls._cache_lock:
            data = cls.load()
            if category not in data:
                data[category] = {}
            data[category][source_name] = target_name
            cls.save(data)

    @classmethod
    def get_mapped_name(cls, category: str, name: str) -> str:
        return cls._mappings().get(category, {}).get(name, name)


def _library_beat_grid(beats: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Engine beats (PQTZ: time_ms, tempo = BPM x 100, beat_number) as library grid entries.

    The shape the ANLZ loader gives every library track and the XML export reads
    (time in s, bpm, beat, metro). An entry already in that shape passes through.
    """
    return [
        b
        if "time" in b
        else {
            "time": round(b["time_ms"] / 1000.0, 4),
            "bpm": b["tempo"] / 100.0,
            "beat": b["beat_number"],
            "metro": "4/4",
        }
        for b in beats
    ]


class BeatAnalyzer:
    """
    Track analyzer used by POST /api/track/{tid}/analyze.
    Now delegates to the production AnalysisEngine for BPM, Key, Phrases & LUFS,
    then enriches the result with drop detection and dynamic grid logic.
    """

    # Import the production engine once
    _engine_available = False
    _engine_checked = False

    @classmethod
    def _check_engine(cls):
        if cls._engine_checked:
            return cls._engine_available
        cls._engine_checked = True
        try:
            from .analysis_engine import run_full_analysis as _rfa

            cls._run_engine = staticmethod(_rfa)
            cls._engine_available = True
        except ImportError:
            cls._engine_available = False
        return cls._engine_available

    @staticmethod
    def analyze(path: str, depth: str = DEFAULT_DEPTH):
        """
        Full track analysis with Rekordbox-grade accuracy.
        Delegates to analysis_engine.py, then enriches with drop detection
        and dynamic grid for backward compatibility.
        """
        logger.info(f"Starting analysis for: {path} (depth={depth})")
        if not os.path.exists(path):
            raise FileNotFoundError(f"Audio file not found: {path}")

        # --- Try production engine first ---
        if BeatAnalyzer._check_engine():
            try:
                from .analysis_engine import run_full_analysis

                result = run_full_analysis(path, depth=depth)

                if result.get("status") == "ok":
                    logger.info(
                        f"Engine result: BPM={result['bpm']}, Key={result['key']}, "
                        f"Beats={result['beat_count']}, Phrases={len(result.get('phrases', []))}"
                    )

                    full_beat_list = _library_beat_grid(result.get("beats", []))

                    # Convert phrases to legacy format
                    phrases_legacy = []
                    for p in result.get("phrases", []):
                        phrases_legacy.append(
                            {
                                "name": p.get("label", "PHRASE"),
                                "start": p.get("start_time", 0),
                                "end": p.get("end_time", 0),
                                "color": "#3b82f6" if p.get("mood") != "high" else "#ef4444",
                            }
                        )

                    # Detect drop time from phrases
                    drop_time = 0.0
                    for p in result.get("phrases", []):
                        if p.get("label") == "Drop":
                            drop_time = p.get("start_time", 0.0)
                            break

                    return {
                        "bpm": result["bpm"],
                        "key": result["key"],
                        "camelot": result.get("camelot", ""),
                        "key_id": result.get("key_id", 0),
                        "phrases": phrases_legacy,
                        "lufs": result.get("lufs", -100.0),
                        "peak": result.get("peak", 0.0),
                        "beats": full_beat_list,
                        "tempoAnchors": result.get("tempo_anchors", []),
                        "totalTime": result.get("duration", 0),
                        "dropTime": drop_time,
                        # New v2 fields
                        "key_confidence": result.get("key_confidence", 0),
                        "beat_method": result.get("beat_method", ""),
                        "key_method": result.get("key_method", ""),
                        "openkey": result.get("openkey", ""),
                    }

            except Exception as e:
                logger.warning(f"Production engine failed, falling back to legacy: {e}")

        # --- Legacy fallback (original implementation) ---
        return BeatAnalyzer._legacy_analyze(path)

    @staticmethod
    def _legacy_analyze(path: str):
        """Legacy analysis fallback using basic librosa."""
        try:
            import numpy as np
            from scipy.ndimage import gaussian_filter1d

            from .librosa_loader import load_librosa

            librosa = load_librosa()
        except ImportError:
            raise RuntimeError("Audio analysis dependencies missing (librosa, scipy).")

        y = None
        try:
            y, sr = librosa.load(path, sr=None)
            duration = librosa.get_duration(y=y, sr=sr)

            onset_env = librosa.onset.onset_strength(y=y, sr=sr)
            hop_length = 512
            win_length_sec = 8.0
            int(win_length_sec * sr / hop_length)

            candidates = [None, 140, 150, 160]
            best_bpm, best_beats, max_score = 0, [], -1

            for start_bpm in candidates:
                kw = {"onset_envelope": onset_env, "sr": sr}
                if start_bpm:
                    kw["start_bpm"] = start_bpm
                tempo, beats = librosa.beat.beat_track(**kw)
                tempo = float(tempo)
                if len(beats) > 2:
                    intervals = np.diff(beats)
                    score = 1.0 / (np.std(intervals) + 1e-6)
                    if tempo < 100.0:
                        score *= 0.5
                    if 130.0 <= tempo <= 160.0:
                        score *= 1.2
                    if score > max_score:
                        max_score = score
                        best_bpm = float(tempo)
                        best_beats = beats

            bpm_global = float(best_bpm) if best_bpm else 128.0
            if 125.0 <= bpm_global <= 165.0 and abs(bpm_global - round(bpm_global)) < 0.35:
                bpm_global = float(round(bpm_global))

            beat_times = (
                librosa.frames_to_time(best_beats, sr=sr) if len(best_beats) > 0 else np.array([])
            )
            beat_duration = 60.0 / bpm_global if bpm_global > 0 else 0.5

            full_beat_list = []
            curr_time = float(beat_times[0]) if len(beat_times) > 0 else 0.0
            while curr_time < duration:
                full_beat_list.append(
                    {
                        "time": round(curr_time, 4),
                        "bpm": bpm_global,
                        "beat": (len(full_beat_list) % 4) + 1,
                        "metro": "4/4",
                    }
                )
                curr_time += beat_duration

            key_info = BeatAnalyzer.detect_key(y, sr)
            lufs = BeatAnalyzer.calculate_lufs(y, sr)

            return {
                "bpm": round(bpm_global, 2),
                "key": key_info["key"],
                "camelot": key_info["camelot"],
                "phrases": [],
                "lufs": lufs,
                "peak": round(float(np.max(np.abs(y))), 4),
                "beats": full_beat_list,
                "tempoAnchors": [
                    {"time": 0.0, "bpm": round(bpm_global, 3), "beat": 1, "metro": "4/4"}
                ],
                "totalTime": duration,
                "dropTime": 0.0,
            }
        except Exception as e:
            logger.error(f"Legacy analysis failed for {path}: {e!r}", exc_info=True)
            reason = str(e).strip()
            if not reason:  # audioread's NoBackendError and EOFError carry no text
                what = "unexpected error" if y is not None else "not an audio file, or damaged"
                reason = f"{what} ({type(e).__name__})"
            raise RuntimeError(f"Audio analysis failed: {reason}") from e

    @staticmethod
    def detect_key(y, sr):
        """Key detection -- delegates to engine if available, else basic K-S."""
        try:
            from .analysis_engine import _ensure_libs
            from .analysis_engine import detect_key as engine_detect_key

            if _ensure_libs():
                result = engine_detect_key(y, sr)
                return {"key": result.get("key", "Unknown"), "camelot": result.get("camelot", "")}
        except ImportError:
            pass

        # Fallback: basic chroma correlation
        import numpy as np

        from .librosa_loader import load_librosa

        librosa = load_librosa()
        chroma = librosa.feature.chroma_cqt(y=y, sr=sr)
        chroma_mean = np.mean(chroma, axis=1)

        major_profile = np.array(
            [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88]
        )
        minor_profile = np.array(
            [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17]
        )

        major_corr, minor_corr = [], []
        for i in range(12):
            major_corr.append(np.corrcoef(chroma_mean, np.roll(major_profile, i))[0, 1])
            minor_corr.append(np.corrcoef(chroma_mean, np.roll(minor_profile, i))[0, 1])

        maj_idx, maj_score = np.argmax(major_corr), max(major_corr)
        min_idx, min_score = np.argmax(minor_corr), max(minor_corr)

        keys = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
        cam_maj = ["8B", "3B", "10B", "5B", "12B", "7B", "2B", "9B", "4B", "11B", "6B", "1B"]
        cam_min = ["5A", "12A", "7A", "2A", "9A", "4A", "11A", "6A", "1A", "8A", "3A", "10A"]

        if maj_score > min_score:
            return {"key": keys[maj_idx] + " Major", "camelot": cam_maj[maj_idx]}
        return {"key": keys[min_idx] + " Minor", "camelot": cam_min[min_idx]}

    @staticmethod
    def detect_phrases(y, sr, bpm, duration):
        """Phrase detection -- delegates to engine if available."""
        try:
            from .analysis_engine import _ensure_libs
            from .analysis_engine import detect_phrases as engine_detect_phrases

            if _ensure_libs():
                phrases = engine_detect_phrases(y, sr, bpm, duration)
                return [
                    {
                        "name": p.get("label", "PHRASE"),
                        "start": p.get("start_time", 0),
                        "end": p.get("end_time", 0),
                        "color": "#3b82f6",
                    }
                    for p in phrases
                ]
        except ImportError:
            pass

        # Fallback: basic MFCC segmentation
        import numpy as np

        from .librosa_loader import load_librosa

        librosa = load_librosa()
        try:
            hop_length = 2048
            mfcc = librosa.feature.mfcc(y=y, sr=sr, hop_length=hop_length)
            n_segments = min(12, max(4, int(duration / 20)))
            boundaries = librosa.segment.agglomerative(mfcc, n_segments)
            boundary_times = librosa.frames_to_time(boundaries, sr=sr, hop_length=hop_length)
            boundary_times = np.sort(np.unique(np.concatenate(([0], boundary_times, [duration]))))

            phrases = []
            for i in range(len(boundary_times) - 1):
                start, end = boundary_times[i], boundary_times[i + 1]
                if i == 0:
                    label = "INTRO"
                elif i == len(boundary_times) - 2:
                    label = "OUTRO"
                else:
                    label = f"PHRASE {i}"
                phrases.append(
                    {
                        "name": label,
                        "start": round(float(start), 3),
                        "end": round(float(end), 3),
                        "color": "#3b82f6",
                    }
                )
            return phrases
        except Exception as e:
            logger.warning(f"Phrase detection failed: {e}")
            return []

    @staticmethod
    def calculate_lufs(y, sr):
        """LUFS calculation -- delegates to engine if available."""
        try:
            from .analysis_engine import _ensure_libs
            from .analysis_engine import calculate_lufs as engine_lufs

            if _ensure_libs():
                return engine_lufs(y, sr)
        except ImportError:
            pass

        # Fallback: simple RMS-based approximation
        import numpy as np

        try:
            mean_sq = np.mean(y**2)
            return round(float(10 * np.log10(mean_sq + 1e-12) + 0.691), 2)
        except Exception:
            return -100.0


class ImportManager:
    @staticmethod
    def process_import(
        file_path: Path,
        analysis_result: dict | None = None,
        depth: str | None = None,
        tag_backup: bool = True,
    ):
        """Orchestrates analysis and library insertion for a new file.

        analysis_result: optional, full output of run_full_analysis. If passed,
        re-analysis is skipped and beatgrid/cues/waveform are taken from there.
        depth: analysis depth for this import; None = the stored setting, read
        once here (main process) and passed to the engine and the ANLZ sidecar.
        tag_backup: False for a file the app just made itself (convert on import) -
        a copy of it would only push real originals out of the capped backup store.
        """
        logger.info(f"Processing new import: {file_path}")
        refusal = getattr(db, "import_refusal", None)
        reason = refusal(file_path) if refusal else None
        if reason:
            raise ValueError(reason)
        depth = SettingsManager.analysis_depth(depth)
        try:
            # 1. Analyze (skip if pre-computed result provided)
            if analysis_result:
                analysis = {
                    "bpm": analysis_result.get("bpm", 0),
                    "key": analysis_result.get("key", ""),
                    "camelot": analysis_result.get("camelot", ""),
                    "key_id": analysis_result.get("key_id", 0),
                    "phrases": analysis_result.get("phrases", []),
                    "lufs": analysis_result.get("lufs", 0),
                    "peak": analysis_result.get("peak", 0),
                    "totalTime": analysis_result.get("duration", 0),
                    # Raw PQTZ beats became the track's beatGrid: the auto-export
                    # failed with KeyError 'time' after every SoundCloud download.
                    "beats": _library_beat_grid(analysis_result.get("beats") or []),
                    "hot_cues": analysis_result.get("hot_cues", []),
                    "memory_cues": analysis_result.get("memory_cues", []),
                }
            else:
                analysis = BeatAnalyzer.analyze(str(file_path), depth=depth)

            # 1.5 Extract Cover Art
            artwork_path = ""
            try:
                # Ensure covers dir exists
                from .library_artwork import COVERS_DIR

                COVERS_DIR.mkdir(parents=True, exist_ok=True)

                # Each import re-extracts cover art rather than hash-matching against existing
                # cover files; the disk hit is negligible vs. the cost of the surrounding
                # mutagen probe, and dedup would need a SHA index we don't currently maintain.
                art_data = None

                if file_path.suffix.lower() == ".mp3":
                    try:
                        audio = ID3(file_path)
                        for tag in audio.values():
                            if isinstance(tag, APIC):
                                art_data = tag.data  # type: ignore[attr-defined]  # mutagen APIC stub gap
                                break
                    except Exception as e:
                        logger.debug(
                            "services: ID3 artwork lookup failed for %s (%s)",
                            file_path,
                            e,
                        )
                elif file_path.suffix.lower() == ".flac":
                    try:
                        audio = FLAC(file_path)
                        if audio.pictures:  # type: ignore[attr-defined]  # mutagen stub gap: FLAC/ID3 union not narrowed here
                            art_data = audio.pictures[0].data  # type: ignore[attr-defined]  # mutagen stub gap: FLAC/ID3 union not narrowed here
                    except Exception as e:
                        logger.debug(
                            "services: FLAC artwork lookup failed for %s (%s)",
                            file_path,
                            e,
                        )
                if not art_data:
                    # AIFF / WAV (ID3 chunk) and M4A (covr): SoundCloud downloads as AIFF
                    # and HLS streams (.m4a) lost their cover on import.
                    from . import audio_tags

                    art_data = audio_tags.read_artwork(file_path)

                if art_data:
                    # Save with unique name based on file stem
                    bg_name = f"{file_path.stem}_{int(time.time())}.jpg"
                    bg_path = COVERS_DIR / bg_name
                    with open(bg_path, "wb") as f:
                        f.write(art_data)
                    # Fix path for frontend: absolute or relative strictly?
                    # Let's use absolute path for internally managed, but relative for portability?
                    # Rekordbox uses absolute. Let's stick to absolute for now to be safe with serving.
                    artwork_path = str(bg_path.resolve())
                    logger.info(f"Extracted artwork to {artwork_path}")
            except Exception as e:
                logger.warning(f"Failed to extract artwork: {e}")

            # 2. Read native tags (ID3/Vorbis/MP4/WAV-RIFF) before falling
            # back to filename-based defaults. Without this every imported
            # track ended up as Artist="New Import" / Album="Imported" which
            # then poisoned the USB folder layout (PIONEER/Contents/<Artist>
            # /<Album>/file). See audio_tags.read_tags for the probe order.
            try:
                from . import audio_tags

                tags = audio_tags.read_tags(file_path)
            except Exception as exc:
                logger.warning(f"Tag read failed for {file_path}: {exc}")
                tags = {}

            title = tags.get("title") or file_path.stem
            artist = tags.get("artist") or "Unknown Artist"
            album = tags.get("album") or ""
            genre = tags.get("genre") or ""
            comment = tags.get("comment") or ""
            try:
                year = int(tags.get("year") or 0)
            except (TypeError, ValueError):
                year = 0

            logger.info(
                "Import metadata resolved: title=%r artist=%r album=%r genre=%r year=%s",
                title,
                artist,
                album,
                genre,
                year,
            )

            # The file's real bitrate (kbps), sample rate and bit depth for the new row.
            from .library_format_swap import _probe_row_audio

            try:
                audio_columns = _probe_row_audio(file_path)
            except RuntimeError as e:
                logger.warning("op=import_audio_columns file=%s err=%s", file_path.name, e)
                audio_columns = {}

            # 3. Prepare track data
            track_data = {
                "Title": title,
                "Artist": artist,
                "Album": album,
                "Genre": genre,
                "Comment": comment,
                "ReleaseYear": year,
                "ISRC": tags.get("isrc") or "",
                "BPM": analysis["bpm"],
                "Key": analysis["key"],
                "KeyID": analysis.get("key_id", 0),
                "Camelot": analysis["camelot"],
                "phrases": analysis.get("phrases", []),
                "Loudness": analysis.get("lufs", 0),
                "Peak": analysis.get("peak", 0),
                "path": str(file_path.absolute()),
                "TotalTime": analysis["totalTime"],
                "Bitrate": audio_columns.get("bit_rate", 0),
                "SampleRate": audio_columns.get("sample_rate", 0),
                "BitDepth": audio_columns.get("bit_depth", 0),
                "beatGrid": analysis["beats"],
                "Artwork": artwork_path,
                "positionMarks": [],
            }

            # 3. Add to Collection
            tid = db.add_track(track_data)
            logger.info(f"Import successful! Track ID: {tid}")

            # 3.5 Mirror analysis into the audio file's native tags (best-effort).
            try:
                from . import audio_tags
                from .services import SettingsManager as _SM

                cfg = _SM.load() if hasattr(_SM, "load") else {}
                if cfg.get("write_tags_to_files", True) and audio_tags.write_tags(
                    file_path,
                    {
                        "BPM": track_data.get("BPM"),
                        "Key": track_data.get("Key"),
                        "Comment": track_data.get("Comment"),
                    },
                    backup=tag_backup,
                ):
                    db.refresh_file_size(str(tid), file_path)
            except Exception as e:
                logger.debug(f"ID3 sync after import skipped: {e}")

            # 4. Add to "Import" Playlist
            # Case-insensitive search
            import_playlists = [p for p in db.playlists if p["Name"].lower() == "import"]

            if not import_playlists:
                logger.info("Creating 'Import' playlist...")
                target_pl = db.create_playlist("Import")
            else:
                # If multiple found, use the first one (or arguably the one with most tracks, but first is stable)
                if len(import_playlists) > 1:
                    logger.warning(
                        f"Found {len(import_playlists)} 'Import' playlists. Using the first one."
                    )
                    # Optional: We could consolidate here, but that might be a heavy operation for an import.
                    # For now, just pick one.
                target_pl = import_playlists[0]

            if target_pl:
                pid = target_pl["ID"]
                # Check if track is already in playlist to avoid duplicates
                current_tracks = db.get_playlist_tracks(pid)
                if not any(str(t.get("ID") or t.get("id")) == str(tid) for t in current_tracks):
                    if db.add_track_to_playlist(pid, tid):
                        logger.info(f"Added track {tid} to 'Import' playlist ({pid})")

                        # AUTO-EXPORT: Trigger Bridge XML generation so Rekordbox sees it
                        try:
                            from .rekordbox_bridge import RekordboxBridge

                            export_path = (
                                Path(REKORDBOX_ROOT).parent / "exports" / "rekordbox_export.xml"
                            )
                            export_path.parent.mkdir(parents=True, exist_ok=True)
                            RekordboxBridge.export_collection([str(tid)], export_path)
                            logger.info(f"Auto-export triggered for track {tid} to {export_path}")
                        except Exception as exp_err:
                            logger.warning(f"Auto-export failed: {exp_err}")
                else:
                    logger.info(f"Track {tid} already in 'Import' playlist.")

            # 5. ANLZ files (DAT/EXT/2EX): beat grid, waveform and cues for Rekordbox and
            # the CDJ. Live library: into Rekordbox's share at the row's own path, which
            # also records AnalysisDataPath + analysed, so Rekordbox, analyze-full and
            # the USB export treat the track like one Rekordbox analysed. Otherwise:
            # the LMS ANLZ cache. Best-effort: never fail an import because of this.
            try:
                from .anlz_sidecar import write_companion_anlz

                full_result = analysis_result if analysis_result else None
                # If a tracker task is bound to this thread, surface ANLZ-stage progress
                try:
                    from . import import_tracker

                    if hasattr(threading.current_thread(), "_lms_import_tid"):
                        import_tracker.update(
                            threading.current_thread()._lms_import_tid,  # type: ignore[attr-defined]  # deliberate per-thread tag; threading.Thread has no slot for it
                            status="ANLZ",
                            progress=85,
                        )
                except Exception:
                    pass
                if getattr(db, "mode", None) == "live":
                    if full_result is None:
                        from .analysis_engine import run_full_analysis

                        full_result = run_full_analysis(str(file_path), depth=depth) or {}
                    # analysed=105 makes Rekordbox trust the files and never re-analyse:
                    # a failed or empty analysis must not get that far.
                    if full_result.get("status") == "ok" and full_result.get("beats"):
                        db.attach_import_anlz(str(tid), full_result)
                    else:
                        logger.warning(f"ANLZ not attached for {file_path}: no usable analysis")
                else:
                    write_companion_anlz(file_path, full_result, depth=depth)
            except Exception as anlz_err:
                logger.warning(f"ANLZ write skipped for {file_path}: {anlz_err}")

            return tid, analysis
        except Exception as e:
            logger.error(f"Import manager failed for {file_path}: {e}", exc_info=True)
            raise


class ProjectManager:
    PROJECTS_DIR = Path("PRJ")

    @staticmethod
    def ensure_dir() -> None:
        ProjectManager.PROJECTS_DIR.mkdir(exist_ok=True)

    @staticmethod
    def save_project(name: str, data: dict[str, Any]) -> str:
        ProjectManager.ensure_dir()
        filename = ProjectManager.PROJECTS_DIR / f"{name}.prj"
        try:
            with open(filename, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
            return True
        except Exception as e:
            logger.error(f"Failed to save project {name}: {e}")
            raise e

    @staticmethod
    def load_project(name: str) -> dict[str, Any] | None:
        filename = ProjectManager.PROJECTS_DIR / f"{name}.prj"
        if not filename.exists():
            # Try without extension if passed
            filename = ProjectManager.PROJECTS_DIR / name
            if not filename.exists():
                raise FileNotFoundError("Project not found")

        try:
            with open(filename, encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logger.error(f"Failed to load project {name}: {e}")
            raise e

    @staticmethod
    def list_projects() -> list[str]:
        ProjectManager.ensure_dir()
        projects = []
        for f in ProjectManager.PROJECTS_DIR.glob("*.prj"):
            projects.append({"name": f.stem, "updated": os.path.getmtime(f)})
        # Sort by newest
        projects.sort(key=lambda x: x["updated"], reverse=True)
        return projects
