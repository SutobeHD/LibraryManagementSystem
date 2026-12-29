"""Library-wide audio format conversion engine.

Production port of ``scripts/dev/safe_format_swap.py`` (proof artefact, commit
``fdb461c``) into a FastAPI-callable module. Used by:

- ``POST /api/library/format-swap/dry-run``
- ``POST /api/library/format-swap/execute``
- ``POST /api/library/format-swap/rollback``
- ``GET  /api/library/format-swap/manifests``
- ``GET  /api/library/format-swap/batch/{batch_id}``

Design source: ``docs/research/research/evaluated_library-format-converter.md``
(Stage-2 evaluated, Option A recommended). Behaviour parity with the proof
script: snapshot ``master.db`` trio (db + WAL + SHM) under
``%APPDATA%/MusicLibraryManager/format-swap-backups/<ts>/`` before the first
write, mutate ``rbox.MasterDb`` ``Content`` rows in place (preserves
``content_id`` → beatgrid / cues / hot-cues / memory-cues / MyTag / playlist
membership all stay linked), Pioneer auto-restart watchdog every 50 tracks,
per-track 600s FFmpeg timeout, atomic JSON manifest written after every track.

Rollback undoes a batch track by track from its manifest (row columns, file
renames, converted file). The master.db snapshot is a manual emergency backup
only (``README.txt`` next to it); the app never copies it back.

Why deviates from rule ``coding-rules.md:35`` 30s subprocess default: a 60-min
DJ-set source converts in 60-180s on slow USB / antivirus-scanned targets per
OQ3 in the research doc. Per-track timeout cap = 600s = ~10x safety margin.

Source: per-Track AAC priming-drift was verified empirically (2026-05-30) — for
SoundCloud m4a, ``-flags2 +skip_manual`` is a no-op vs default decode (sample-
identical output). User's 3041-track production run with default flags
confirmed beatgrid alignment acceptable. iTunes-Store AAC may differ → Phase-1a
per-source sanity check still recommended at deployment.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import uuid
from collections import Counter
from collections.abc import Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, cast

from app import ffmpeg_resolver, import_tracker
from app.config import FFMPEG_BIN
from app.database import db_lock
from app.quality_audit import origins, probe

logger = logging.getLogger("LIBRARY_FORMAT_SWAP")

# ── Rekordbox djmdContent.FileType integers ──
# Pioneer export codes. Verified 2026-10-20: Rekordbox's own analysis rewrites
# AIFF rows to 12, native library rows carry WAV=11 / FLAC=5. Earlier builds
# used AIFF=6 / WAV=5 / FLAC=11 and wrote 6 into existing library rows, so the
# code is never auto-detected from master.db — a lookup would copy that bug.

FILE_TYPE_MP3 = 1
FILE_TYPE_M4A = 4
FILE_TYPE_FLAC = 5
FILE_TYPE_WAV = 11
FILE_TYPE_AIFF = 12
# Wrong code of the earlier builds; app/filetype_repair.py rewrites it.
FILE_TYPE_AIFF_OLD = 6
# Rows of streaming services carry these and no file extension.
FILE_TYPES_STREAMING = frozenset({19, 25})

_FILE_TYPE_BY_SUFFIX = {
    ".mp3": FILE_TYPE_MP3,
    ".m4a": FILE_TYPE_M4A,
    ".mp4": FILE_TYPE_M4A,
    ".aac": FILE_TYPE_M4A,
    ".flac": FILE_TYPE_FLAC,
    ".wav": FILE_TYPE_WAV,
    ".aif": FILE_TYPE_AIFF,
    ".aiff": FILE_TYPE_AIFF,
}


def file_type_for(path: str | Path) -> int:
    """The Pioneer FileType code for an audio file's extension; 0 when unknown."""
    return _FILE_TYPE_BY_SUFFIX.get(Path(path).suffix.lower(), 0)


LOSSLESS_SOURCE_EXTS = frozenset({".aiff", ".aif", ".wav", ".flac", ".alac"})
# Audio the library subsets and the lossless/lossy counts look at. Which of the two a
# file is says quality_audit.probe.is_lossy_file: .m4a / .mp4 / .wav / .ogg go by the codec.
LIBRARY_AUDIO_EXTS = LOSSLESS_SOURCE_EXTS | {".m4a", ".mp4", ".mp3", ".aac", ".ogg", ".opus"}

TargetFormat = Literal["aiff", "flac", "wav", "mp3"]

TARGET_CONFIG: dict[str, dict[str, Any]] = {
    "aiff": {
        "ext": ".aiff",
        "codec_args": ["-c:a", "pcm_s16le"],
        "file_type": FILE_TYPE_AIFF,
        "expansion_ratio": 5.0,
        "required_encoder": "pcm_s16le",
    },
    "flac": {
        "ext": ".flac",
        "codec_args": ["-c:a", "flac"],
        "file_type": FILE_TYPE_FLAC,
        "expansion_ratio": 2.5,
        "required_encoder": "flac",
    },
    "wav": {
        "ext": ".wav",
        "codec_args": ["-c:a", "pcm_s16le"],
        "file_type": FILE_TYPE_WAV,
        "expansion_ratio": 5.0,
        "required_encoder": "pcm_s16le",
    },
    "mp3": {
        "ext": ".mp3",
        # CBR at the 320k ceiling; _build_ffmpeg_cmd lowers the "-b:a" value per
        # track for lossy sources and files made from one (_lossy_kbps_for).
        "codec_args": ["-c:a", "libmp3lame", "-b:a", "320k"],
        "file_type": FILE_TYPE_MP3,
        "expansion_ratio": 0.4,
        "required_encoder": "libmp3lame",
    },
}

# Extensions that already are the target format (an .aif row is AIFF too).
_SAME_FORMAT_EXTS: dict[str, tuple[str, ...]] = {
    "aiff": (".aiff", ".aif"),
    "flac": (".flac",),
    "wav": (".wav",),
    "mp3": (".mp3",),
}

# Encode-only targets for single files outside the engine (convert on import,
# app/import_convert.py). FormatSwapEngine and the format-swap routes keep the
# four TARGET_CONFIG targets. OGG / Opus / WMA do not play in Rekordbox or on a CDJ.
EXTRA_ENCODE_TARGETS: dict[str, dict[str, Any]] = {
    "alac": {"ext": ".m4a", "codec_args": ["-c:a", "alac"], "required_encoder": "alac"},
    "aac": {
        "ext": ".m4a",
        "codec_args": ["-c:a", "aac", "-b:a", "256k"],
        "required_encoder": "aac",
    },
    "ogg": {
        "ext": ".ogg",
        "codec_args": ["-c:a", "libvorbis", "-b:a", "320k"],
        "required_encoder": "libvorbis",
    },
    "opus": {
        "ext": ".opus",
        "codec_args": ["-c:a", "libopus", "-b:a", "256k"],
        "required_encoder": "libopus",
    },
    "wma": {
        "ext": ".wma",
        "codec_args": ["-c:a", "wmav2", "-b:a", "320k"],
        "required_encoder": "wmav2",
    },
}
ENCODE_TARGETS: dict[str, dict[str, Any]] = {**TARGET_CONFIG, **EXTRA_ENCODE_TARGETS}
LOSSY_TARGETS = frozenset({"mp3", "aac", "ogg", "opus", "wma"})
# Encoder limits measured 2026-12-18: libopus refuses > 256 kbps per channel,
# libvorbis > 240 kbps mono and < 45 kbps stereo.
_MONO_MAX_KBPS = {"ogg": 240, "opus": 256}
_MIN_KBPS = {"ogg": 48}

# 24-bit PCM codec per container. The aiff muxer has no pcm_s24le tag, so 24-bit
# AIFF is big-endian. 16-bit stays pcm_s16le (AIFF-C 'sowt'): the only PCM encoder
# of the stripped PATH ffmpeg, and what the library's AIFF files already are.
_PCM24_CODEC = {"aiff": "pcm_s24be", "wav": "pcm_s24le"}
# 16-bit sample format of the encoders that take several (see _flac_sample_fmt_for).
_LOSSLESS_S16_FMT = {"flac": "s16", "alac": "s16p"}

# Targets whose container carries a cover. WAV gets none (ffmpeg's wav muxer
# refuses picture streams). Export copies stream-copy it for mp3/flac.
_COVER_TARGETS = frozenset({"aiff", "flac", "mp3", "alac", "aac"})
_STREAM_COVER_TARGETS = frozenset({"mp3", "flac"})

# MPEG-1 Layer III CBR rates. 320 is the format's ceiling and the top of the
# CDJ-3000 MP3 spec; libmp3lame clamps anything above it to 320 anyway.
MP3_CBR_KBPS = (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)
MP3_MAX_KBPS = MP3_CBR_KBPS[-1]
# A nominal 256k AAC often probes a little under 256000 (VBR average, container
# rounding); without slack it would round down a whole step to 224.
_SOURCE_BITRATE_SLACK = 1.02

# OQ3 — 600s per-track subprocess timeout (deviates from 30s default; see docstring)
PER_TRACK_TIMEOUT_SEC = 600
WATCHDOG_INTERVAL = 50

# Output preflight slack. PC 2026-11-30: every source kind x target decoded to the
# exact source sample count; an MP3's header length counts encoder delay + padding
# (up to 52 ms over the decoded length). The slack also covers priming that two
# ffmpeg builds trim differently (encoder binary vs PATH ffprobe).
PREFLIGHT_TOLERANCE_SEC = 0.1

# OQ4 — disk-space pre-flight thresholds
DISK_HARD_ABORT_FACTOR = 1.5
DISK_WARN_FACTOR = 1.2

# Batch lock — serialises format-swap batches against each other ONLY. It does
# NOT serialise against the rest of the app: every other master.db writer takes
# `_db_write_lock` from app/database.py, a different lock object. Each actual DB
# mutation below therefore also takes `db_lock()`, narrowly — holding the global
# write lock for a whole multi-hour batch would freeze every other DB write.
# Lock order is always _engine_lock -> db_lock; never the reverse.
_engine_lock = threading.RLock()


def _backup_root() -> Path:
    base = Path(os.environ.get("APPDATA", str(Path.home() / ".local" / "share")))
    return base / "MusicLibraryManager" / "format-swap-backups"


def _rekordbox_dir() -> Path:
    base = Path(os.environ.get("APPDATA", str(Path.home() / ".config")))
    return base / "Pioneer" / "rekordbox"


def _ffprobe_bin() -> str:
    # ffprobe stays independent of per-encoder ffmpeg resolution — see
    # app/ffmpeg_resolver.py docstring (Electron bundles ship no ffprobe).
    return ffmpeg_resolver.resolve_ffprobe()


# ── Plan + result types ───────────────────────────────────────────────────


@dataclass
class TrackPlan:
    content_id: str
    source_path: Path
    target_path: Path
    source_file_type: int
    source_file_size: int
    copy_only: bool = False
    # The row's stored FolderPath / FileNameL ("C:/..." from Rekordbox), not
    # str(Path): a provisional manifest entry restores them verbatim. Same for
    # the stored BitRate / BitDepth / SampleRate.
    source_folder_path: str = ""
    source_file_name_l: str = ""
    source_audio: dict[str, int | None] = field(default_factory=dict)


@dataclass
class DryRunResult:
    scope: dict[str, Any]
    target: str
    tracks: list[dict[str, Any]]
    total_source_mb: float
    estimated_target_mb: float
    drive_free_mb: float
    drive_check_pass: bool
    target_file_type: int
    warning: str | None
    error: str | None
    # Export-mode extras (hand-serialised in main.py — new fields must also
    # land in the dry-run route dict or they never reach the frontend).
    mode: str = "in_place"
    dest_dir: str | None = None
    copy_only_tracks: int = 0
    encoder_available: bool = True
    encoder_binary: str | None = None
    encoder_reason: str | None = None


@dataclass
class ExecuteResult:
    batch_id: str
    manifest_path: str
    tracks_planned: int
    tracks_converted: int
    tracks_failed: int
    failures: list[dict[str, Any]]
    aborted: bool
    timestamp: str
    finished: bool
    error: str | None = None
    task_ids: list[str] = field(default_factory=list)
    mode: str = "in_place"


# In-memory batch registry — keyed by batch_id, polled via GET /batch/{id}.
_BATCHES: dict[str, ExecuteResult] = {}
_BATCHES_LOCK = threading.Lock()


def _store_batch(batch_id: str, result: ExecuteResult) -> None:
    with _BATCHES_LOCK:
        _BATCHES[batch_id] = result


def open_batch(mode: str = "in_place") -> str:
    """Register a batch before its thread starts; returns the id to poll.

    The first poll arrives while the engine still scans for Rekordbox or plans, and an
    error there would leave an id nobody knows: the UI polled 404 and spun forever.
    """
    batch_id = uuid.uuid4().hex[:12]
    _store_batch(
        batch_id,
        ExecuteResult(
            batch_id=batch_id,
            manifest_path="",
            tracks_planned=0,
            tracks_converted=0,
            tracks_failed=0,
            failures=[],
            aborted=False,
            timestamp=datetime.now().strftime("%Y%m%d-%H%M%S"),
            finished=False,
            mode=mode,
        ),
    )
    return batch_id


def _failure(plan: TrackPlan, error: str) -> dict[str, str]:
    """One entry of ``ExecuteResult.failures``; the UI lists ``name`` with ``error``."""
    return {"id": plan.content_id, "name": plan.source_path.name, "error": error}


def get_batch(batch_id: str) -> ExecuteResult | None:
    with _BATCHES_LOCK:
        return _BATCHES.get(batch_id)


# ── Helpers ───────────────────────────────────────────────────────────────


def _check_rekordbox_running() -> bool:
    try:
        import psutil

        for proc in psutil.process_iter(attrs=["name"]):
            name = (proc.info.get("name") or "").lower()
            if name in ("rekordbox", "rekordbox.exe"):
                return True
        return False
    except ImportError:
        if os.name == "nt":
            try:
                r = subprocess.run(["tasklist"], capture_output=True, text=True, timeout=10)
                return "rekordbox.exe" in r.stdout.lower()
            except (subprocess.SubprocessError, OSError):
                return False
        return False


def _kill_rekordbox_if_present() -> bool:
    """Periodic watchdog: kill Pioneer auto-restart so master.db writes don't race."""
    if not _check_rekordbox_running():
        return False
    try:
        import psutil

        killed = 0
        for proc in psutil.process_iter(attrs=["name"]):
            name = (proc.info.get("name") or "").lower()
            if "rekordbox" in name or "upmgr" in name:
                try:
                    proc.kill()
                    killed += 1
                except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                    continue
        return killed > 0
    except ImportError:
        if os.name == "nt":
            try:
                subprocess.run(
                    [
                        "powershell",
                        "-NoProfile",
                        "-Command",
                        "Get-Process | Where-Object { $_.Name -match 'rekordbox|Upmgr' } | "
                        "Stop-Process -Force",
                    ],
                    capture_output=True,
                    timeout=15,
                )
                return True
            except (subprocess.SubprocessError, OSError):
                return False
        return False


def _probe_sample_rate(audio_path: Path) -> int | None:
    try:
        r = subprocess.run(
            [
                _ffprobe_bin(),
                "-v",
                "error",
                "-select_streams",
                "a:0",
                "-show_entries",
                "stream=sample_rate",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(audio_path),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (subprocess.SubprocessError, OSError) as e:
        logger.debug("ffprobe SR failed for %s: %s", audio_path.name, e)
        return None
    m = re.search(r"\d+", r.stdout or "")
    if not m:
        return None
    try:
        return int(m.group())
    except ValueError:
        return None


def _is_mono(audio_path: Path) -> bool:
    """One-channel first audio stream; False when the probe fails."""
    cmd = [_ffprobe_bin(), "-v", "error", "-select_streams", "a:0"]
    cmd += ["-show_entries", "stream=channels", "-of", "default=nw=1:nk=1", str(audio_path)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except (subprocess.SubprocessError, OSError) as e:
        logger.debug("ffprobe channels failed for %s: %s", audio_path.name, e)
        return False
    return (r.stdout or "").split()[:1] == ["1"]


def _probe_bitrate_bps(audio_path: Path) -> int | None:
    """Audio bitrate in bit/s: the first audio stream's, else the container's.

    Container bitrate is the fallback only — it also counts embedded cover art.
    """
    try:
        r = subprocess.run(
            [
                _ffprobe_bin(),
                "-v",
                "error",
                "-select_streams",
                "a:0",
                "-show_entries",
                "stream=bit_rate:format=bit_rate",
                "-of",
                "json",
                str(audio_path),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        info = json.loads(r.stdout or "{}")
    except (subprocess.SubprocessError, OSError, ValueError) as e:
        logger.debug("ffprobe bitrate failed for %s: %s", audio_path.name, e)
        return None
    streams = info.get("streams") or [{}]
    for raw in (streams[0].get("bit_rate"), (info.get("format") or {}).get("bit_rate")):
        if raw is None:
            continue
        try:
            bps = int(raw)
        except (TypeError, ValueError):  # "N/A"
            continue
        if bps > 0:
            return bps
    return None


def _probe_bit_depth(audio_path: Path) -> int | None:
    """PCM bit depth of the first audio stream; None for lossy codecs or a failed probe."""
    try:
        r = subprocess.run(
            [
                _ffprobe_bin(),
                "-v",
                "error",
                "-select_streams",
                "a:0",
                "-show_entries",
                "stream=bits_per_raw_sample,bits_per_sample",
                "-of",
                "json",
                str(audio_path),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        stream = (json.loads(r.stdout or "{}").get("streams") or [{}])[0]
    except (subprocess.SubprocessError, OSError, ValueError) as e:
        logger.debug("ffprobe bit depth failed for %s: %s", audio_path.name, e)
        return None
    depths = []
    for raw in (stream.get("bits_per_raw_sample"), stream.get("bits_per_sample")):
        try:
            depths.append(int(raw))
        except (TypeError, ValueError):  # "N/A", missing
            continue
    best = max(depths, default=0)
    return best or None


# Audio columns of a djmdContent row: BitRate (kbps), BitDepth, SampleRate.
_ROW_AUDIO_COLUMNS = ("bit_rate", "bit_depth", "sample_rate")
# Rekordbox stores 16 for a codec without a bit depth (every analysed MP3 / AAC row).
_ROW_LOSSY_BIT_DEPTH = 16


def _stored_row_audio(row: Any) -> dict[str, int | None]:
    """The row's BitRate / BitDepth / SampleRate as stored, for the manifest."""
    values = {col: getattr(row, col, None) for col in _ROW_AUDIO_COLUMNS}
    return {col: v if isinstance(v, int) else None for col, v in values.items()}


def _probe_row_audio(path: Path) -> dict[str, int]:
    """BitRate / BitDepth / SampleRate of a converted file for its library row.

    The file's real values (user decision 2026-12-17), in Rekordbox's units: kbps cut
    off, not rounded (a 24-bit 44.1 kHz WAV is 2116), 16 bit for a lossy codec. FLAC gets
    its average bitrate, where Rekordbox itself leaves 0. ``RuntimeError`` when ffprobe
    cannot tell: the converter then fails the track before its original is renamed, the
    import (``services.py``) writes the row without these columns.
    """
    bps = _probe_bitrate_bps(path)
    rate = _probe_sample_rate(path)
    if not bps or not rate:
        raise RuntimeError("ffprobe reports no bitrate / sample rate for the converted file")
    return {
        "bit_rate": bps // 1000,
        "bit_depth": _probe_bit_depth(path) or _ROW_LOSSY_BIT_DEPTH,
        "sample_rate": rate,
    }


def _pcm_codec_for(src: Path, target: str) -> str | None:
    """24-bit PCM codec for an AIFF/WAV encode of a >16-bit source, else None (16-bit)."""
    codec = _PCM24_CODEC.get(target)
    if codec is None:
        return None
    depth = _probe_bit_depth(src)
    return codec if depth is not None and depth > 16 else None


def _flac_sample_fmt_for(src: Path, target: str) -> str | None:
    """16 bit for a FLAC / ALAC encode of a lossy source, else None (the encoder keeps the depth).

    AAC/MP3 decode to float, and ffmpeg's flac / alac encoders turn float into a
    24-bit file from a source that never had a bit depth. Lossy to AIFF/WAV is
    16 bit (pcm_s16le); lossy to FLAC now matches it. Lossless sources keep their
    depth (16 -> 16, 24 -> 24) — so does ALAC in an .m4a, which probes a depth.
    Only the lossless extensions skip the probe: an AAC in an .mp4 is lossy too.
    """
    s16 = _LOSSLESS_S16_FMT.get(target)
    if s16 is None or src.suffix.lower() in LOSSLESS_SOURCE_EXTS:
        return None
    depth = _probe_bit_depth(src)
    return s16 if depth is None or depth <= 16 else None


def _encoder_binary(codec: str) -> str:
    """ffmpeg binary that carries ``codec``; ``RuntimeError`` when none does."""
    resolved = ffmpeg_resolver.resolve_for_encoder(codec)
    if not resolved.available or not resolved.binary:
        raise RuntimeError(
            f"24-bit source needs an ffmpeg build with {codec} "
            f"({resolved.reason or 'none found'}) — not truncated to 16 bit"
        )
    return resolved.binary


def _embed_cover(src: Path, dst: Path) -> bool:
    """Copy the source's embedded cover into ``dst`` with mutagen; False when none was written.

    ffmpeg runs with ``-vn``: the stripped PATH build cannot stream-copy an MP3/M4A
    cover into AIFF ("dimensions not set"). Best effort — the converted audio stays
    when this fails.
    """
    import mutagen
    from mutagen.aiff import AIFF
    from mutagen.flac import FLAC, Picture
    from mutagen.id3 import APIC, ID3, ID3NoHeaderError
    from mutagen.mp4 import MP4, MP4Cover

    from app.usb_artwork import _extract_embedded

    image = _extract_embedded(src)
    if not image:
        return False
    mime = "image/png" if image[:4] == b"\x89PNG" else "image/jpeg"
    suffix = dst.suffix.lower()
    try:
        apic = APIC(encoding=3, mime=mime, type=3, desc="Cover", data=image)
        if suffix in (".aiff", ".aif"):
            aiff = AIFF(str(dst))
            if aiff.tags is None:
                aiff.add_tags()
            cast(Any, aiff.tags).add(apic)  # mypy keeps the narrowed None after add_tags()
            aiff.save()
        elif suffix == ".flac":
            flac = FLAC(str(dst))
            pic = Picture()
            pic.type = 3
            pic.mime = mime
            pic.data = image
            flac.add_picture(pic)
            flac.save()
        elif suffix == ".mp3":
            try:
                id3 = ID3(str(dst))
            except ID3NoHeaderError:
                id3 = ID3()
            id3.add(apic)
            id3.save(str(dst))
        elif suffix == ".m4a":
            mp4 = MP4(str(dst))
            if mp4.tags is None:
                mp4.add_tags()
            fmt = MP4Cover.FORMAT_PNG if mime == "image/png" else MP4Cover.FORMAT_JPEG
            cast(Any, mp4.tags)["covr"] = [MP4Cover(image, imageformat=fmt)]
            mp4.save()
        else:
            return False
    except (mutagen.MutagenError, OSError, ValueError) as e:
        logger.warning("cover not copied into %s: %s", dst.name, e)
        return False
    return True


def _convert_tmp_path(dst: Path) -> Path:
    """Work file next to ``dst``; ffmpeg picks the muxer from the kept extension."""
    return dst.with_name(f"{dst.stem}.lms-convert{dst.suffix}")


def _source_kbps_limit(src: Path) -> int | None:
    """Highest kbps worth encoding ``src`` at (2 % slack); None for real lossless audio.

    The lowest of the file's own bitrate, when it is lossy, and the bitrate of the lossy
    files it was made from (``origins``): an AIFF made from an MP3 128 holds no more than
    128. ``RuntimeError`` when a lossy file's bitrate cannot be probed rather than guess
    high; an origin recorded without a bitrate sets no limit.
    """
    rates: list[float] = []
    if probe.is_lossy_file(str(src)):
        source_bps = _probe_bitrate_bps(src)
        if source_bps is None:
            raise RuntimeError("ffprobe bitrate failed (needed to cap a lossy source)")
        rates.append(source_bps / 1000)
    made_from = origins.lowest_kbps(str(src))
    if made_from is not None:
        rates.append(made_from)
    return int(min(rates) * _SOURCE_BITRATE_SLACK) if rates else None


def _mp3_kbps_for(src: Path, target: str) -> int | None:
    """CBR kbps for an MP3 encode of ``src``; None for non-MP3 targets.

    Lossless sources get the 320k ceiling. A lossy source keeps its own bitrate
    (rounded down to a standard rate): a 256k AAC becomes a 256k MP3, never a
    320k one with nothing in the extra bits; the same for a file made from one.
    """
    return _lossy_kbps_for(src, target) if target == "mp3" else None


def _lossy_kbps_for(src: Path, target: str, requested: int | None = None) -> int | None:
    """kbps for a lossy encode of ``src``; None for lossless targets.

    ``requested`` (default and ceiling 320) never goes above ``_source_kbps_limit``;
    MP3 snaps down to its CBR steps, OGG / Opus stay inside their encoder's range.
    ``RuntimeError`` when a lossy source cannot be probed.
    """
    if target not in LOSSY_TARGETS:
        return None
    want = min(requested or MP3_MAX_KBPS, MP3_MAX_KBPS)
    limit = _source_kbps_limit(src)
    if limit is not None:
        want = min(want, limit)
    if target == "mp3":
        fitting = [k for k in MP3_CBR_KBPS if k <= want]
        return fitting[-1] if fitting else MP3_CBR_KBPS[0]
    mono_max = _MONO_MAX_KBPS.get(target)
    if mono_max is not None and want > mono_max and _is_mono(src):
        want = mono_max
    return max(want, _MIN_KBPS.get(target, MP3_CBR_KBPS[0]))


def _build_ffmpeg_cmd(
    src: Path,
    dst: Path,
    sample_rate: int,
    target: str,
    ffmpeg_bin: str | None = None,
    mp3_kbps: int | None = None,
    pcm_codec: str | None = None,
    sample_fmt: str | None = None,
) -> list[str]:
    """``mp3_kbps`` overrides the bitrate of the MP3 target (and of the other lossy
    encode targets; see ``_mp3_kbps_for`` / ``_lossy_kbps_for``);
    ``pcm_codec`` the AIFF/WAV 16-bit codec (see ``_pcm_codec_for``);
    ``sample_fmt`` pins the FLAC / ALAC sample format (see ``_flac_sample_fmt_for``)."""
    cfg = ENCODE_TARGETS[target]
    if ffmpeg_bin is None:
        resolved = ffmpeg_resolver.resolve_for_encoder(pcm_codec or str(cfg["required_encoder"]))
        ffmpeg_bin = resolved.binary or FFMPEG_BIN
    cmd: list[str] = [
        ffmpeg_bin,
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(src),
        "-vn",
    ]
    codec_args = list(cfg["codec_args"])
    if mp3_kbps is not None and target in LOSSY_TARGETS:
        codec_args[codec_args.index("-b:a") + 1] = f"{min(mp3_kbps, MP3_MAX_KBPS)}k"
    if pcm_codec is not None and target in _PCM24_CODEC:
        codec_args[1] = pcm_codec
    if sample_fmt is not None and target in _LOSSLESS_S16_FMT:
        codec_args.extend(["-sample_fmt", sample_fmt])
    cmd.extend(codec_args)
    # OGG / Opus keep their tags per stream, every other container globally.
    tags_from = "0:s:a:0" if src.suffix.lower() in (".ogg", ".opus") else "0"
    cmd.extend(
        [
            "-ar",
            str(sample_rate),
            "-map_metadata",
            tags_from,
            "-write_id3v2",
            "1",
            "-y",
            str(dst),
        ]
    )
    return cmd


def _build_export_ffmpeg_cmd(
    src: Path,
    dst: Path,
    sample_rate: int,
    target: str,
    keep_cover: bool,
    ffmpeg_bin: str | None,
    mp3_kbps: int | None = None,
    pcm_codec: str | None = None,
    sample_fmt: str | None = None,
) -> list[str]:
    """Export variant: mp3/flac can carry embedded cover art via stream copy.

    ``-map 0:v:0?`` — the ``?`` makes the video map optional so cover-less
    sources don't error. aiff/wav keep the plain ``-vn`` command (AIFF gets
    its cover from ``_embed_cover`` afterwards).
    """
    cmd = _build_ffmpeg_cmd(
        src, dst, sample_rate, target, ffmpeg_bin, mp3_kbps, pcm_codec, sample_fmt
    )
    if keep_cover and target in _STREAM_COVER_TARGETS:
        idx = cmd.index("-vn")
        cmd[idx : idx + 1] = ["-map", "0:a:0", "-map", "0:v:0?", "-c:v", "copy"]
    return cmd


def _exec_ffmpeg(cmd: list[str], dst: Path) -> None:
    """Raises ``RuntimeError`` on failure."""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=PER_TRACK_TIMEOUT_SEC)
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f"ffmpeg timeout after {PER_TRACK_TIMEOUT_SEC}s") from e
    except OSError as e:
        raise RuntimeError(f"ffmpeg launch failed: {e}") from e
    if r.returncode != 0 or not dst.exists() or dst.stat().st_size < 1024:
        msg = (r.stderr or "").strip()[:300] or f"rc={r.returncode}"
        raise RuntimeError(f"ffmpeg failed: {msg}")


def _run_ffmpeg_convert(
    src: Path,
    dst: Path,
    sample_rate: int,
    target: str,
    ffmpeg_bin: str | None = None,
    max_kbps: int | None = None,
) -> None:
    """Raises ``RuntimeError`` on failure (incl. an unprobeable lossy-source MP3 and
    a 24-bit source without a 24-bit PCM encoder). Copies the cover afterwards.

    ``max_kbps`` = requested lossy bitrate (convert on import), see ``_lossy_kbps_for``."""
    mp3_kbps = _lossy_kbps_for(src, target, max_kbps)
    pcm_codec = _pcm_codec_for(src, target)
    sample_fmt = _flac_sample_fmt_for(src, target)
    if pcm_codec is not None:
        ffmpeg_bin = _encoder_binary(pcm_codec)
    _exec_ffmpeg(
        _build_ffmpeg_cmd(
            src, dst, sample_rate, target, ffmpeg_bin, mp3_kbps, pcm_codec, sample_fmt
        ),
        dst,
    )
    if target in _COVER_TARGETS:
        _embed_cover(src, dst)


def _run_export_convert(
    src: Path,
    dst: Path,
    sample_rate: int,
    target: str,
    keep_cover: bool,
    ffmpeg_bin: str | None,
) -> None:
    """Cover-preserving convert with a single ``-vn`` retry on failure."""
    mp3_kbps = _mp3_kbps_for(src, target)
    pcm_codec = _pcm_codec_for(src, target)
    sample_fmt = _flac_sample_fmt_for(src, target)
    if pcm_codec is not None:
        ffmpeg_bin = _encoder_binary(pcm_codec)
    cmd_a = _build_export_ffmpeg_cmd(
        src, dst, sample_rate, target, keep_cover, ffmpeg_bin, mp3_kbps, pcm_codec, sample_fmt
    )
    cmd_plain = _build_ffmpeg_cmd(
        src, dst, sample_rate, target, ffmpeg_bin, mp3_kbps, pcm_codec, sample_fmt
    )
    cover_mapped = cmd_a != cmd_plain
    try:
        _exec_ffmpeg(cmd_a, dst)
    except RuntimeError:
        if not cover_mapped:
            raise
        logger.warning(
            "export convert: cover-map attempt failed for %s — retrying with -vn",
            src.name,
        )
        _exec_ffmpeg(cmd_plain, dst)
        cover_mapped = False
    if keep_cover and not cover_mapped and target in _COVER_TARGETS:
        _embed_cover(src, dst)


@dataclass(frozen=True)
class DecodedLength:
    samples: int
    sample_rate: int
    header_duration: float | None  # the container's own length, None when it has none


def _probe_decoded_length(path: Path) -> DecodedLength:
    """Decode the first audio stream with ffprobe: sum of every frame's sample count,
    sample rate and the container's duration. ``RuntimeError`` when it does not decode."""
    try:
        r = subprocess.run(
            [
                _ffprobe_bin(),
                "-v",
                "error",
                "-select_streams",
                "a:0",
                "-show_entries",
                "frame=nb_samples:stream=sample_rate:format=duration",
                "-of",
                "compact",
                str(path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=PER_TRACK_TIMEOUT_SEC,
        )
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f"ffprobe decode timeout after {PER_TRACK_TIMEOUT_SEC}s") from e
    except OSError as e:
        raise RuntimeError(f"ffprobe launch failed: {e}") from e
    samples = 0
    rate = 0
    duration: float | None = None
    for line in (r.stdout or "").splitlines():
        section, _, rest = line.partition("|")
        fields = dict(kv.split("=", 1) for kv in rest.split("|") if "=" in kv)
        try:
            if section == "frame":
                samples += int(fields.get("nb_samples") or 0)
            elif section == "stream":
                rate = int(fields.get("sample_rate") or 0)
            elif section == "format":
                duration = float(fields["duration"])
        except (KeyError, ValueError):  # "N/A"
            continue
    if r.returncode != 0 or samples <= 0 or rate <= 0:
        msg = (r.stderr or "").strip()[:200] or f"rc={r.returncode}, {samples} samples"
        raise RuntimeError(f"ffprobe could not decode {path.name}: {msg}")
    return DecodedLength(samples, rate, duration)


def _check_output(src: Path, out: Path, sample_rate: int | None = None) -> None:
    """Raise ``RuntimeError`` unless ``out`` holds the whole of ``src``.

    Runs before the original is renamed: decoded sample count and sample rate
    against the source's decode, the output's header length against the source's
    decoded length (a truncated file, or one whose header lies, fails the track).
    ``sample_rate`` = the rate the encode was asked for when it resamples; the
    decoded length is then compared in seconds.
    """
    want = _probe_decoded_length(src)
    got = _probe_decoded_length(out)
    rate = sample_rate or want.sample_rate
    if got.sample_rate != rate:
        expected = "source" if rate == want.sample_rate else "requested"
        raise RuntimeError(f"output check failed: {got.sample_rate} Hz, {expected} {rate} Hz")
    want_sec = want.samples / want.sample_rate
    # Counted in source samples: exact while the rate stays the same.
    got_samples = got.samples * want.sample_rate / got.sample_rate
    if abs(got_samples - want.samples) > want.sample_rate * PREFLIGHT_TOLERANCE_SEC:
        raise RuntimeError(
            f"output check failed: {got_samples / want.sample_rate:.1f} s long, source "
            f"{want_sec:.1f} s ({(got_samples - want.samples) / want.sample_rate:+.3f} s)"
        )
    if got.header_duration is None:
        raise RuntimeError("output check failed: output header has no duration")
    if abs(got.header_duration - want_sec) > PREFLIGHT_TOLERANCE_SEC:
        raise RuntimeError(
            f"output check failed: header says {got.header_duration:.3f} s, "
            f"source decodes to {want_sec:.3f} s"
        )


def _check_copy(src: Path, out: Path) -> None:
    """Raise ``RuntimeError`` unless ``out`` is a byte-for-byte copy of ``src``.

    The same bytes decode to the same audio, so a plain copy needs no decode. Not
    ``filecmp.cmp``: copy2 keeps the mtime, and filecmp answers from its cache for a
    path, size and mtime it has seen before.
    """
    want, got = src.stat().st_size, out.stat().st_size
    if want != got:
        raise RuntimeError(f"copy check failed: {got} bytes, source {want} bytes")
    with src.open("rb") as a, out.open("rb") as b:
        while chunk := a.read(1 << 20):
            if chunk != b.read(len(chunk)):
                raise RuntimeError("copy check failed: content differs from the source")


_SNAPSHOT_README = """\
Emergency backup of master.db, taken before format-converter batch {timestamp}.

The app never restores it. Rollback in the Format Converter undoes the batch
track by track (row path / name / type / size / bitrate / bit depth / sample
rate, file renames, converted file) and keeps every library change made after
the batch.

Manual restore - drops EVERY library change made after {timestamp}:
  1. Close this app and Rekordbox.
  2. In {rb_dir} delete master.db-wal and master.db-shm.
  3. Copy the master.db* files from this folder into {rb_dir}.
  4. The library now points at the original file names, but the originals are
     still named <name>.backup-{timestamp}: start the app and run Rollback for
     this batch in the Format Converter. It renames them back and deletes the
     converted files. (By hand: rename each <name>.backup-{timestamp} next to
     its track back to <name>, then delete the converted file.)
"""


_SNAPSHOT_FILES = ("master.db", "master.db-wal", "master.db-shm")


def _backup_master_db(timestamp: str) -> dict[str, str]:
    """Snapshot master.db + WAL + SHM. Returns ``{original_path: backup_path}``.

    Manual emergency backup only: rollback never copies it back (an open
    connection maps the -shm; PC 2026-11-28 the copy failed and broke the
    session, and it dropped every edit made after the batch).
    """
    rb_dir = _rekordbox_dir()
    backup_dir = _backup_root() / timestamp
    backup_dir.mkdir(parents=True, exist_ok=True)
    out: dict[str, str] = {}
    for suffix in ("", "-wal", "-shm"):
        src = rb_dir / f"master.db{suffix}"
        if src.exists():
            dst = backup_dir / f"master.db{suffix}"
            shutil.copy2(src, dst)
            out[str(src)] = str(dst)
    if out:
        try:
            (backup_dir / "README.txt").write_text(
                _SNAPSHOT_README.format(timestamp=timestamp, rb_dir=rb_dir), encoding="utf-8"
            )
        except OSError as e:
            logger.warning("snapshot README not written in %s: %s", backup_dir, e)
    return out


def _discard_snapshot(backup_dir: Path) -> None:
    """Remove what a failed ``_backup_master_db`` left; the folder only when empty."""
    for name in (*_SNAPSHOT_FILES, "README.txt"):
        with contextlib.suppress(OSError):
            (backup_dir / name).unlink(missing_ok=True)
    with contextlib.suppress(OSError):
        backup_dir.rmdir()


def _write_manifest(path: Path, manifest: dict[str, Any]) -> None:
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(manifest, indent=2, default=str), encoding="utf-8")
    tmp.replace(path)


def _is_there(path: Path | None) -> bool:
    """``exists()`` that answers False for a drive or share that cannot be asked."""
    try:
        return path is not None and path.exists()
    except (OSError, ValueError):
        return False


def _converted_path(track: dict[str, Any], original: Path, target_ext: str) -> Path | None:
    """The converted file of a manifest entry.

    A provisional entry (renamed, row update not reached) has ``new: None``; its file is
    ``target``, or the batch's ``src.with_suffix(ext)`` in manifests written before
    ``target`` existed.
    """
    new = track.get("new")
    named = (new.get("folder_path") if isinstance(new, dict) else None) or track.get("target")
    if named:
        return Path(named)
    return original.with_suffix(target_ext) if target_ext else None


def _target_size(track: dict[str, Any]) -> Any:
    """Size of the converted file as the batch wrote it; ``new.file_size`` in manifests
    written before ``target_size``."""
    size = track.get("target_size")
    new = track.get("new")
    return new.get("file_size") if size is None and isinstance(new, dict) else size


def _note_leftover(track: dict[str, Any], converted: Path) -> None:
    """A rollback put the original back and stopped there: the converted file is still the
    batch's, whatever a tag edit made of its size. The next rollback knows it by this one.
    """
    with contextlib.suppress(OSError):  # gone: nothing left to tell apart
        track["target_size"] = converted.stat().st_size


def _row_may_be_on(live_db: Any, track: dict[str, Any], path: Path) -> bool:
    """Whether the track's row points at ``path``; True when the row cannot be asked."""
    rbox_db = getattr(live_db, "db", None)
    if rbox_db is None:  # XML library or none loaded
        return True
    try:
        row = rbox_db.get_content_by_id(str(track.get("id")))
    except Exception as e:  # rbox raises its own MasterDbError (no common base)
        logger.warning("batch list: row %s not readable: %s", track.get("id"), e)
        return True
    return row is not None and bool(row.folder_path) and Path(row.folder_path) == path


def _source_key(track: Any) -> tuple[str, str, int] | None:
    """(row id, path, size) of the file a batch took; None when the entry does not say."""
    try:
        orig = track["original"]
        path = os.path.normcase(str(Path(orig["folder_path"])))
        return str(track["id"]), path, int(orig["audio_size"])
    except (KeyError, TypeError, ValueError):
        return None


def _target_ext(manifest: dict[str, Any]) -> str:
    """Extension the batch converted to; "" for a target this version does not know."""
    return str(TARGET_CONFIG.get(str(manifest.get("target")), {}).get("ext") or "")


def _note_taken(manifest: dict[str, Any], taken: dict[Any, set[str]]) -> None:
    """Add what this batch converted to ``taken``: ``_source_key`` -> its converted paths."""
    ext = _target_ext(manifest)
    for track in manifest.get("tracks") or []:
        key = _source_key(track)
        if key is None:
            continue
        converted = _converted_path(track, Path(track["original"]["folder_path"]), ext)
        taken.setdefault(key, set()).add(os.path.normcase(str(converted)))


def _entry_state(
    track: Any, target_ext: str, later: Mapping[Any, AbstractSet[str]], live_db: Any
) -> str:
    """What became of one manifest entry: ``open``, ``rolled_back``, ``missing`` or ``void``.

    The rollback's own mark counts first. Rollbacks before 2026-12-26 left none, so the
    rest tells: the ``.backup-<ts>`` is gone and the original is back under its name, or
    was again when a later batch took the same file (``later``: ``_source_key`` -> what
    those batches made of it). A file at the converted name is then theirs, or what a
    rollback could not delete; one of another size is a new one, or the converted one
    edited since while a rollback stopped before the row: only the row knows.
    ``missing`` = neither is there (originals deleted, drive not connected), a rollback
    has nothing to put back. ``void`` = the batch itself undid the track (row not written).
    """
    try:
        if track.get("rolled_back_at"):
            return "rolled_back"
        orig = track["original"]
        original, backup = Path(orig["folder_path"]), Path(orig["audio_backup"])
    except (AttributeError, KeyError, TypeError):
        return "missing"
    if _is_there(backup):
        return "open"
    retaken = later.get(_source_key(track))
    if retaken is None and not _is_there(original):
        return "missing"
    converted = _converted_path(track, original, target_ext)
    if converted is None or converted == original or not _is_there(converted):
        return "rolled_back" if track.get("new") else "void"
    if retaken is not None and os.path.normcase(str(converted)) in retaken:
        return "rolled_back"  # that batch's file: none converts onto an existing one
    try:
        size = orig.get("audio_size")
        if size is not None and _is_there(original) and original.stat().st_size != size:
            return "missing"  # another file took the original's name
        if not _not_the_batch_file(converted, _target_size(track)):
            return "open"  # a rollback could not delete it
    except OSError:
        return "open"
    if retaken is not None:
        return "rolled_back"  # the row was on the original again when that batch took it
    return "open" if _row_may_be_on(live_db, track, converted) else "rolled_back"


def _batch_state(
    manifest: dict[str, Any], later: Mapping[Any, AbstractSet[str]], live_db: Any
) -> dict[str, Any]:
    """``status`` of a batch (open / partly_rolled_back / rolled_back) and its counts."""
    ext = _target_ext(manifest)
    states = Counter(_entry_state(t, ext, later, live_db) for t in manifest.get("tracks") or [])
    left = states["open"] + states["missing"]
    if not left:
        status = "rolled_back"
    else:
        status = "partly_rolled_back" if states["rolled_back"] else "open"
    return {
        "status": status,
        "tracks_open": left,
        "tracks_rolled_back": states["rolled_back"],
        "originals_missing": states["missing"],
    }


def _snapshot_bytes(backup_dir: Path) -> int:
    """Size of the batch's master.db snapshot on disk."""
    total = 0
    for name in _SNAPSHOT_FILES:
        with contextlib.suppress(OSError):  # not every batch has all three
            total += (backup_dir / name).stat().st_size
    return total


def _not_the_batch_file(converted: Path, target_size: Any) -> str | None:
    """Skip reason when ``converted`` may not be the batch's output; None when it is.

    Asked once the ``.backup-<ts>`` is gone (rolled back before): a file at the
    converted name is then the leftover of a delete that failed, or a new file
    (a re-download, a purchase the row was relocated to) that must stay.
    """
    if target_size is None:
        return f"cannot tell whether {converted.name} is the batch's file"
    if converted.stat().st_size != int(target_size):
        return f"{converted.name} changed since the batch"
    return None


# ── Engine ─────────────────────────────────────────────────────────────────


class FormatSwapEngine:
    """Resolve a scope to a list of ``TrackPlan``s, dry-run or execute the
    batch swap, and provide manifest-backed rollback.

    ``live_db`` is a ``LiveRekordboxDB`` instance (typically
    ``app.main._require_live_db()``).
    """

    def __init__(self, live_db: Any, target: TargetFormat):
        if target not in TARGET_CONFIG:
            raise ValueError(f"Unknown target format: {target!r}")
        self.live_db = live_db
        self.target = target
        self.target_ext = str(TARGET_CONFIG[target]["ext"])

    # — Scope resolution —

    def _iter_live_contents(self) -> Any:
        """Shared iterator: yields rbox Content rows that aren't soft-deleted.

        Centralises the ``rb_local_deleted`` skip so the per-subset branches
        below stay focused on their predicate.
        """
        for c in self.live_db.db.get_contents():
            if getattr(c, "rb_local_deleted", False):
                continue
            yield c

    def _enumerate_by_track_ids(self, ids: list[str]) -> list[Any]:
        out: list[Any] = []
        for i in ids:
            try:
                c = self.live_db.db.get_content_by_id(str(i))
            except (RuntimeError, ValueError):
                continue
            if c is not None:
                out.append(c)
        return out

    def _enumerate_by_playlist(self, playlist_id: int | str) -> list[Any]:
        try:
            return list(self.live_db.db.get_playlist_contents(str(playlist_id)))
        except (RuntimeError, ValueError):
            return []

    def _enumerate_all_m4a(self) -> list[Any]:
        # Legacy entry point kept for the backward-compat 'all_m4a' alias —
        # see enumerate_scope. Implemented via _enumerate_by_subset to stay
        # in sync with the new subset_kind dispatch.
        return self._enumerate_by_subset(
            {"subset_kind": "by_file_type", "file_type": FILE_TYPE_M4A}
        )

    def _enumerate_by_path(self, base_path: str) -> list[Any]:
        norm = str(base_path).replace("\\", "/").rstrip("/").lower()
        if not norm:
            return []
        out: list[Any] = []
        for c in self._iter_live_contents():
            fp = (getattr(c, "folder_path", "") or "").replace("\\", "/").lower()
            if fp.startswith(norm + "/") or fp == norm:
                out.append(c)
        return out

    def _enumerate_by_subset(self, scope: dict[str, Any]) -> list[Any]:
        """Library-subset dispatcher.

        Accepts a scope dict with ``subset_kind`` in:
            all, all_lossy, all_lossless, ranked, unranked, by_color,
            uncolored, by_mytag, by_file_type
        Required extras:
            by_color → color_id (0..8)
            by_mytag → tag_id
            by_file_type → file_type (Rekordbox FileType integer)
        """
        sub = scope.get("subset_kind")
        if sub is None:
            raise ValueError("library_subset requires subset_kind")

        out: list[Any] = []

        if sub == "all":
            for c in self._iter_live_contents():
                if getattr(c, "folder_path", "") or "":
                    out.append(c)
            return out

        if sub in ("all_lossy", "all_lossless"):
            want_lossy = sub == "all_lossy"
            for c in self._iter_live_contents():
                fp = getattr(c, "folder_path", "") or ""
                if os.path.splitext(fp)[1].lower() not in LIBRARY_AUDIO_EXTS:
                    continue
                if probe.is_lossy_file(fp) is want_lossy:
                    out.append(c)
            return out

        if sub == "by_file_type":
            ft_raw = scope.get("file_type")
            if ft_raw is None:
                raise ValueError("subset_kind=by_file_type requires file_type")
            try:
                ft = int(ft_raw)
            except (TypeError, ValueError) as e:
                raise ValueError("subset_kind=by_file_type file_type must be int") from e
            for c in self._iter_live_contents():
                if not (getattr(c, "folder_path", "") or ""):
                    continue
                try:
                    if int(getattr(c, "file_type", 0) or 0) == ft:
                        out.append(c)
                except (TypeError, ValueError):
                    continue
            return out

        if sub == "ranked":
            for c in self._iter_live_contents():
                if not (getattr(c, "folder_path", "") or ""):
                    continue
                try:
                    if int(getattr(c, "rating", 0) or 0) > 0:
                        out.append(c)
                except (TypeError, ValueError):
                    continue
            return out

        if sub == "unranked":
            for c in self._iter_live_contents():
                if not (getattr(c, "folder_path", "") or ""):
                    continue
                try:
                    if int(getattr(c, "rating", 0) or 0) == 0:
                        out.append(c)
                except (TypeError, ValueError):
                    continue
            return out

        if sub == "by_color":
            cid_raw = scope.get("color_id")
            if cid_raw is None:
                raise ValueError("subset_kind=by_color requires color_id")
            try:
                cid = int(cid_raw)
            except (TypeError, ValueError) as e:
                raise ValueError("subset_kind=by_color color_id must be int") from e
            for c in self._iter_live_contents():
                if not (getattr(c, "folder_path", "") or ""):
                    continue
                try:
                    if int(getattr(c, "color_id", 0) or 0) == cid:
                        out.append(c)
                except (TypeError, ValueError):
                    continue
            return out

        if sub == "uncolored":
            for c in self._iter_live_contents():
                if not (getattr(c, "folder_path", "") or ""):
                    continue
                try:
                    if int(getattr(c, "color_id", 0) or 0) == 0:
                        out.append(c)
                except (TypeError, ValueError):
                    continue
            return out

        if sub == "by_mytag":
            tag_raw = scope.get("tag_id")
            if tag_raw is None:
                raise ValueError("subset_kind=by_mytag requires tag_id")
            tag_id_str = str(tag_raw)
            # live_db.track_to_tag_ids keys are str(track_id), values list[str]
            mapping = getattr(self.live_db, "track_to_tag_ids", {}) or {}
            for c in self._iter_live_contents():
                if not (getattr(c, "folder_path", "") or ""):
                    continue
                cid_str = str(getattr(c, "id", ""))
                tag_ids = mapping.get(cid_str) or []
                if tag_id_str in (str(t) for t in tag_ids):
                    out.append(c)
            return out

        raise ValueError(f"Unknown subset_kind: {sub!r}")

    def enumerate_scope(self, scope: dict[str, Any]) -> list[Any]:
        """Resolve a scope dict to rbox Content rows.

        scope shapes::

            {"kind": "track_ids", "ids": ["123", "456"]}
            {"kind": "playlist", "playlist_id": 12345}
            {"kind": "all_m4a"}   # legacy alias kept for backward compat
            {"kind": "library_subset", "subset_kind": "...",
             "color_id": int?, "tag_id": int?, "file_type": int?}
            {"kind": "path", "path": "C:/Users/.../Music/sub"}
        """
        kind = scope.get("kind")
        if kind == "track_ids":
            return self._enumerate_by_track_ids(list(scope.get("ids") or []))
        if kind == "playlist":
            pid = scope.get("playlist_id")
            if pid is None:
                raise ValueError("scope.playlist_id required")
            return self._enumerate_by_playlist(pid)
        if kind == "all_m4a":
            # Legacy alias — shim to library_subset/by_file_type. Manifest
            # writers keep scope.kind=='all_m4a' verbatim (no normalisation),
            # so old assertions + old API callers stay valid.
            return self._enumerate_all_m4a()
        if kind == "library_subset":
            return self._enumerate_by_subset(scope)
        if kind == "path":
            p = scope.get("path") or ""
            if not p:
                raise ValueError("scope.path required")
            return self._enumerate_by_path(str(p))
        raise ValueError(f"Unknown scope kind: {kind!r}")

    def _track_needs_conversion(self, c: Any) -> bool:
        try:
            fp = (getattr(c, "folder_path", "") or "").lower()
        except (AttributeError, TypeError):
            return False
        if not fp:
            return False
        # Skip if already at target format
        return not fp.endswith(_SAME_FORMAT_EXTS[self.target])

    def build_plans(self, scope: dict[str, Any]) -> list[TrackPlan]:
        plans: list[TrackPlan] = []
        for c in self.enumerate_scope(scope):
            if not self._track_needs_conversion(c):
                continue
            try:
                src = Path(c.folder_path)
                if not src.exists():
                    continue
            except (TypeError, ValueError, OSError):
                continue
            dst = src.with_suffix(self.target_ext)
            name_l = getattr(c, "file_name_l", None)
            try:
                plans.append(
                    TrackPlan(
                        content_id=str(c.id),
                        source_path=src,
                        target_path=dst,
                        source_file_type=int(getattr(c, "file_type", 0) or 0),
                        source_file_size=int(getattr(c, "file_size", 0) or 0),
                        source_folder_path=str(c.folder_path),
                        source_file_name_l=name_l if isinstance(name_l, str) else "",
                        source_audio=_stored_row_audio(c),
                    )
                )
            except (TypeError, ValueError):
                continue
        return plans

    def _build_export_plans(self, scope: dict[str, Any], dest_dir: Path) -> list[TrackPlan]:
        """Export-mode plans: flat layout into ``dest_dir``, no skip on
        already-at-target sources — those become ``copy_only`` plans instead.

        Collision handling is case-insensitive (Windows FS): second claimant
        of a name gets ``<stem> [<content_id>]<ext>``; a further collision
        (defensive — enumerate_scope can't yield the same content twice)
        appends a counter.
        """
        plans: list[TrackPlan] = []
        claimed: set[str] = set()
        for c in self.enumerate_scope(scope):
            try:
                fp = getattr(c, "folder_path", "") or ""
                if not fp:
                    continue
                src = Path(fp)
                if not src.exists():
                    continue
            except (TypeError, ValueError, OSError):
                continue
            content_id = str(c.id)
            copy_only = src.suffix.lower() == self.target_ext.lower()
            name = f"{src.stem}{self.target_ext}"
            if name.casefold() in claimed or (dest_dir / name).exists():
                name = f"{src.stem} [{content_id}]{self.target_ext}"
                counter = 2
                while name.casefold() in claimed or (dest_dir / name).exists():
                    name = f"{src.stem} [{content_id}]-{counter}{self.target_ext}"
                    counter += 1
            claimed.add(name.casefold())
            try:
                plans.append(
                    TrackPlan(
                        content_id=content_id,
                        source_path=src,
                        target_path=dest_dir / name,
                        source_file_type=int(getattr(c, "file_type", 0) or 0),
                        source_file_size=int(getattr(c, "file_size", 0) or 0),
                        copy_only=copy_only,
                    )
                )
            except (TypeError, ValueError):
                continue
        return plans

    # — Dry-run —

    def dry_run(self, scope: dict[str, Any]) -> DryRunResult:
        target_file_type = int(TARGET_CONFIG[self.target]["file_type"])
        try:
            plans = self.build_plans(scope)
        except ValueError as e:
            return DryRunResult(
                scope=scope,
                target=self.target,
                tracks=[],
                total_source_mb=0.0,
                estimated_target_mb=0.0,
                drive_free_mb=0.0,
                drive_check_pass=False,
                target_file_type=target_file_type,
                warning=None,
                error=str(e),
            )

        total_src = sum(p.source_file_size for p in plans)
        expansion = float(TARGET_CONFIG[self.target]["expansion_ratio"])
        estimated_target = total_src * expansion

        drive_free = 0
        drive_check_pass = True
        warning: str | None = None
        if plans:
            try:
                usage = shutil.disk_usage(str(plans[0].source_path.parent))
                drive_free = int(usage.free)
                required_hard = int(estimated_target * DISK_HARD_ABORT_FACTOR)
                required_warn = int(estimated_target * DISK_WARN_FACTOR)
                if drive_free < required_hard:
                    drive_check_pass = False
                elif drive_free < required_warn:
                    warning = (
                        f"Disk free {drive_free / 1024 / 1024:.0f} MB is borderline "
                        f"(need ~{required_warn / 1024 / 1024:.0f} MB at 1.2x margin)"
                    )
            except OSError as e:
                warning = f"Disk-free check failed: {e}"

        blocked = [p for p in plans if p.target_path.exists()]
        if blocked:
            names = ", ".join(p.target_path.name for p in blocked[:3])
            more = f" (+{len(blocked) - 3} more)" if len(blocked) > 3 else ""
            note = (
                f"{len(blocked)} target file(s) already exist next to the source and will "
                f"be skipped, never overwritten: {names}{more}"
            )
            warning = f"{warning} · {note}" if warning else note

        return DryRunResult(
            scope=scope,
            target=self.target,
            tracks=[
                {
                    "content_id": p.content_id,
                    "source": str(p.source_path),
                    "target": str(p.target_path),
                    "source_size": p.source_file_size,
                    "target_exists": p in blocked,
                }
                for p in plans
            ],
            total_source_mb=round(total_src / 1024 / 1024, 1),
            estimated_target_mb=round(estimated_target / 1024 / 1024, 1),
            drive_free_mb=round(drive_free / 1024 / 1024, 1),
            drive_check_pass=drive_check_pass,
            target_file_type=target_file_type,
            warning=warning,
            error=(
                None
                if drive_check_pass
                else (
                    f"Insufficient disk: need ~"
                    f"{(estimated_target * DISK_HARD_ABORT_FACTOR) / 1024 / 1024:.0f} MB at "
                    f"1.5x margin, free {drive_free / 1024 / 1024:.0f} MB"
                )
            ),
        )

    def export_dry_run(self, scope: dict[str, Any], dest_dir: Path) -> DryRunResult:
        """Preview an export-copies run. Disk check runs against the
        DESTINATION volume (nearest existing ancestor of ``dest_dir``), not
        the source volume like the in-place ``dry_run``.
        """
        target_file_type = int(TARGET_CONFIG[self.target]["file_type"])
        try:
            plans = self._build_export_plans(scope, dest_dir)
        except ValueError as e:
            return DryRunResult(
                scope=scope,
                target=self.target,
                tracks=[],
                total_source_mb=0.0,
                estimated_target_mb=0.0,
                drive_free_mb=0.0,
                drive_check_pass=False,
                target_file_type=target_file_type,
                warning=None,
                error=str(e),
                mode="export_copies",
                dest_dir=str(dest_dir),
            )

        expansion = float(TARGET_CONFIG[self.target]["expansion_ratio"])
        total_src = sum(p.source_file_size for p in plans)
        estimated_target = sum(
            p.source_file_size * (1.0 if p.copy_only else expansion) for p in plans
        )
        copy_only_tracks = sum(1 for p in plans if p.copy_only)

        drive_free = 0
        drive_check_pass = True
        warning: str | None = None
        if plans:
            try:
                probe = dest_dir
                while not probe.exists() and probe.parent != probe:
                    probe = probe.parent
                usage = shutil.disk_usage(str(probe))
                drive_free = int(usage.free)
                required_hard = int(estimated_target * DISK_HARD_ABORT_FACTOR)
                required_warn = int(estimated_target * DISK_WARN_FACTOR)
                if drive_free < required_hard:
                    drive_check_pass = False
                elif drive_free < required_warn:
                    warning = (
                        f"Disk free {drive_free / 1024 / 1024:.0f} MB is borderline "
                        f"(need ~{required_warn / 1024 / 1024:.0f} MB at 1.2x margin)"
                    )
            except OSError as e:
                warning = f"Disk-free check failed: {e}"

        encoder_available = True
        encoder_binary: str | None = None
        encoder_reason: str | None = None
        if any(not p.copy_only for p in plans):
            resolved = ffmpeg_resolver.resolve_for_encoder(
                str(TARGET_CONFIG[self.target]["required_encoder"])
            )
            encoder_available = resolved.available
            encoder_binary = resolved.binary
            encoder_reason = resolved.reason

        return DryRunResult(
            scope=scope,
            target=self.target,
            tracks=[
                {
                    "content_id": p.content_id,
                    "source": str(p.source_path),
                    "target": str(p.target_path),
                    "source_size": p.source_file_size,
                    "copy_only": p.copy_only,
                }
                for p in plans
            ],
            total_source_mb=round(total_src / 1024 / 1024, 1),
            estimated_target_mb=round(estimated_target / 1024 / 1024, 1),
            drive_free_mb=round(drive_free / 1024 / 1024, 1),
            drive_check_pass=drive_check_pass,
            target_file_type=target_file_type,
            warning=warning,
            error=(
                None
                if drive_check_pass
                else (
                    f"Insufficient disk on export target: need ~"
                    f"{(estimated_target * DISK_HARD_ABORT_FACTOR) / 1024 / 1024:.0f} MB at "
                    f"1.5x margin, free {drive_free / 1024 / 1024:.0f} MB"
                )
            ),
            mode="export_copies",
            dest_dir=str(dest_dir),
            copy_only_tracks=copy_only_tracks,
            encoder_available=encoder_available,
            encoder_binary=encoder_binary,
            encoder_reason=encoder_reason,
        )

    # — Execute —

    def execute(self, scope: dict[str, Any], batch_id: str | None = None) -> ExecuteResult:
        """Run the batch. Reports per-track progress via ``import_tracker``.

        Holds ``_engine_lock`` for the entire batch — serialises any other
        format-swap call — and takes ``db_lock()`` narrowly around the
        master.db snapshot and each per-track ``update_content``.
        Raises ``RuntimeError`` if Rekordbox is running — after storing the batch
        as finished with that error, so a poll of ``batch_id`` ends instead of
        answering 404 forever.
        """
        bid = batch_id or uuid.uuid4().hex[:12]
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        if _check_rekordbox_running():
            msg = "Rekordbox is running — close it before format-swap."
            _store_batch(
                bid,
                ExecuteResult(
                    batch_id=bid,
                    manifest_path="",
                    tracks_planned=0,
                    tracks_converted=0,
                    tracks_failed=0,
                    failures=[],
                    aborted=True,
                    timestamp=timestamp,
                    finished=True,
                    error=msg,
                ),
            )
            raise RuntimeError(msg)

        plans = self.build_plans(scope)

        result = ExecuteResult(
            batch_id=bid,
            manifest_path="",
            tracks_planned=len(plans),
            tracks_converted=0,
            tracks_failed=0,
            failures=[],
            aborted=False,
            timestamp=timestamp,
            finished=False,
        )
        _store_batch(bid, result)

        if not plans:
            result.finished = True
            _store_batch(bid, result)
            return result

        target_file_type = int(TARGET_CONFIG[self.target]["file_type"])
        backup_dir = _backup_root() / timestamp
        manifest_path = backup_dir / f"manifest-{timestamp}.json"
        # Snapshot + manifest are written when the first track reaches its
        # rename: a batch that converts nothing (every track skipped or failed)
        # leaves no backup folder and nothing to roll back.
        manifest: dict[str, Any] | None = None

        def save_manifest() -> None:
            if manifest is None:
                return
            _write_manifest(manifest_path, manifest)

        def start_manifest() -> dict[str, Any]:
            backup_dir.mkdir(parents=True, exist_ok=True)
            # Snapshot copies master.db + -wal + -shm one after another; a
            # concurrent write between the copies yields a torn backup. Manual
            # emergency backup only — rollback works from the manifest.
            with db_lock():
                db_backups = _backup_master_db(timestamp)
            result.manifest_path = str(manifest_path)
            _store_batch(bid, result)
            return {
                "timestamp": timestamp,
                "batch_id": bid,
                "scope": scope,
                "target": self.target,
                "target_file_type": target_file_type,
                "db_backups": db_backups,
                "tracks": [],
            }

        with _engine_lock:
            rbox_db = self.live_db.db
            for i, plan in enumerate(plans, 1):
                if i > 1 and i % WATCHDOG_INTERVAL == 0 and _kill_rekordbox_if_present():
                    logger.info(
                        "library_format_swap: watchdog killed re-launched Rekordbox at track %d/%d",
                        i,
                        len(plans),
                    )

                task_id = import_tracker.register(str(plan.source_path), source="format-swap")
                result.task_ids.append(task_id)

                src = plan.source_path
                dst = plan.target_path
                if not src.exists():
                    import_tracker.update(
                        task_id, status="Skipped", progress=100, error="file missing"
                    )
                    result.tracks_failed += 1
                    result.failures.append(_failure(plan, "source missing"))
                    _store_batch(bid, result)
                    continue
                if dst.exists():
                    # Another file (often its own library row) owns that name; a
                    # rollback would delete it as "the converted target".
                    err = f"target file already exists: {dst.name}"
                    import_tracker.update(task_id, status="Skipped", progress=100, error=err)
                    result.tracks_failed += 1
                    result.failures.append(_failure(plan, err))
                    _store_batch(bid, result)
                    continue

                import_tracker.update(task_id, status="Analyzing", progress=10)
                sample_rate = _probe_sample_rate(src)
                if not sample_rate:
                    import_tracker.update(
                        task_id,
                        status="Failed",
                        progress=100,
                        error="ffprobe SR failed",
                    )
                    result.tracks_failed += 1
                    result.failures.append(_failure(plan, "ffprobe SR failed"))
                    _store_batch(bid, result)
                    continue

                import_tracker.update(task_id, status="Analyzing", progress=30)
                # Encode into a work file, rename on success: a failed or killed
                # ffmpeg never leaves a truncated file under the target name.
                work = _convert_tmp_path(dst)
                try:
                    origin = origins.of_file(str(src))
                    with contextlib.suppress(FileNotFoundError):
                        work.unlink()  # leftover of an interrupted run
                    _run_ffmpeg_convert(src, work, sample_rate, self.target)
                    _check_output(src, work)
                    new_audio = _probe_row_audio(work)
                    # Rollback deletes a file at the converted name only while it
                    # still has this size once the backup is gone (_not_the_batch_file).
                    target_size = work.stat().st_size
                    work.rename(dst)
                except (RuntimeError, OSError) as e:
                    with contextlib.suppress(OSError):
                        work.unlink(missing_ok=True)
                    logger.error("convert failed for %s: %s", src.name, e)
                    import_tracker.update(task_id, status="Failed", progress=100, error=str(e))
                    result.tracks_failed += 1
                    result.failures.append(_failure(plan, str(e)))
                    _store_batch(bid, result)
                    continue

                import_tracker.update(task_id, status="Importing", progress=70)
                backup_audio = src.with_name(src.name + f".backup-{timestamp}")
                if manifest is None:
                    try:
                        manifest = start_manifest()
                    except OSError as e:
                        # Disk full / no permission on the backup drive. This is the
                        # batch's first rename: nothing is renamed without a snapshot.
                        logger.error("master.db snapshot failed, batch stopped: %s", e)
                        with contextlib.suppress(OSError):
                            dst.unlink()
                        if not manifest_path.exists():
                            _discard_snapshot(backup_dir)
                        err = f"master.db snapshot failed: {e}"
                        import_tracker.update(task_id, status="Failed", progress=100, error=err)
                        result.tracks_failed += 1
                        result.failures.append(_failure(plan, err))
                        result.error = f"{err} - batch stopped, no file renamed"
                        result.aborted = True
                        _store_batch(bid, result)
                        break
                audio_size: int | None = None
                with contextlib.suppress(OSError):  # stays None: rollback skips its size check
                    audio_size = src.stat().st_size
                # Provisional entry FIRST: the rename below is the point of no
                # return for this track. A hard abort (power loss, kill -9)
                # between rename and the manifest append further down would
                # otherwise orphan the .backup-<ts> file with nothing pointing
                # at it. `new` is filled in once the DB row is updated; until
                # then `target` names the converted file for a rollback.
                track_idx = len(manifest["tracks"])
                manifest["tracks"].append(
                    {
                        "id": plan.content_id,
                        "target": str(dst),
                        "target_size": target_size,
                        "origin": origin.to_dict() if origin else None,
                        "original": {
                            "folder_path": plan.source_folder_path or str(src),
                            "file_name_l": plan.source_file_name_l or src.name,
                            "file_type": plan.source_file_type,
                            "file_size": plan.source_file_size,
                            **plan.source_audio,
                            "audio_backup": str(backup_audio),
                            "audio_size": audio_size,
                        },
                        "new": None,
                    }
                )
                save_manifest()
                try:
                    src.rename(backup_audio)
                except OSError as e:
                    logger.error("backup-rename failed for %s: %s", src.name, e)
                    if dst.exists():
                        with contextlib.suppress(OSError):
                            dst.unlink()
                    import_tracker.update(
                        task_id,
                        status="Failed",
                        progress=100,
                        error=f"backup-rename: {e}",
                    )
                    result.tracks_failed += 1
                    result.failures.append(_failure(plan, f"backup-rename: {e}"))
                    _store_batch(bid, result)
                    continue

                # Rekordbox stores "C:/..."; str(Path) would write backslashes.
                new_folder_path = dst.as_posix()
                try:
                    new_size = dst.stat().st_size
                    # Read inside the lock: update_content writes the whole row, so
                    # an edit landing between a read outside it and the write is lost.
                    with db_lock():
                        c = rbox_db.get_content_by_id(plan.content_id)
                        old_folder_path = c.folder_path
                        old_file_name_l = c.file_name_l
                        old_file_type = int(c.file_type)
                        old_file_size = int(c.file_size or 0)
                        old_audio = _stored_row_audio(c)
                        c.folder_path = new_folder_path
                        c.file_name_l = dst.name
                        c.file_type = target_file_type
                        c.file_size = new_size
                        for col, value in new_audio.items():
                            setattr(c, col, value)
                        rbox_db.update_content(c)
                except Exception as e:  # pyrekordbox raises generic MasterDbError
                    logger.error("DB update failed for %s: %s", plan.content_id, e)
                    try:
                        if backup_audio.exists():
                            backup_audio.rename(src)
                        if dst.exists():
                            dst.unlink()
                    except OSError as inner:
                        logger.warning(
                            "per-track rollback also failed for %s: %s",
                            plan.content_id,
                            inner,
                        )
                    import_tracker.update(task_id, status="Failed", progress=100, error=f"db: {e}")
                    result.tracks_failed += 1
                    result.failures.append(_failure(plan, f"db: {e}"))
                    if "Rekordbox is running" in str(e):
                        logger.warning(
                            "library_format_swap: Rekordbox detected mid-batch — aborting"
                        )
                        result.aborted = True
                        save_manifest()
                        _store_batch(bid, result)
                        break
                    _store_batch(bid, result)
                    continue

                manifest["tracks"][track_idx] = {
                    "id": plan.content_id,
                    "target": str(dst),
                    "target_size": target_size,
                    "origin": origin.to_dict() if origin else None,
                    "original": {
                        "folder_path": old_folder_path,
                        "file_name_l": old_file_name_l,
                        "file_type": old_file_type,
                        "file_size": old_file_size,
                        **old_audio,
                        "audio_backup": str(backup_audio),
                        "audio_size": audio_size,
                    },
                    "new": {
                        "folder_path": new_folder_path,
                        "file_name_l": dst.name,
                        "file_type": target_file_type,
                        "file_size": new_size,
                        **new_audio,
                    },
                }
                save_manifest()
                self._sync_cached_row(plan.content_id, new_folder_path, new_audio)
                # The row now says 1411 kbps AIFF: the quality tiers need to know the MP3.
                origins.record(str(dst), plan.content_id, origin)
                result.tracks_converted += 1
                import_tracker.update(task_id, status="Completed", progress=100)
                _store_batch(bid, result)

        save_manifest()
        result.finished = True
        _store_batch(bid, result)
        return result

    def _sync_cached_row(self, content_id: str, path: str, audio: Mapping[str, Any]) -> None:
        """Point the loaded library's cached row at ``path`` with its bitrate / sample rate.

        Without it the track list kept the renamed-away source path and the old
        bitrate until the next library reload, and the folder watcher took the new
        file for an unknown one. ``audio`` = row columns (_ROW_AUDIO_COLUMNS); a
        column it does not name keeps its cached value.
        """
        tracks = getattr(self.live_db, "tracks", None)
        if not isinstance(tracks, dict):
            return
        row = tracks.get(content_id)
        if isinstance(row, dict):
            row["path"] = path
            for col, key in (("bit_rate", "Bitrate"), ("sample_rate", "SampleRate")):
                if col in audio:
                    row[key] = int(audio[col] or 0)

    # — Export copies —

    def export_copies(
        self,
        scope: dict[str, Any],
        dest_dir: Path,
        batch_id: str | None = None,
        keep_cover: bool = True,
    ) -> ExecuteResult:
        """Copy/convert scope tracks into ``dest_dir`` — read-only wrt the
        library. No Rekordbox gate, no master.db backup, no source rename, no
        db writes of any kind. Writes an export report (NOT a rollback
        manifest — originals are untouched, rollback stays an in-place-only
        concept) into ``dest_dir`` after every track.

        Each copy is written as a work file and gets its name only after the
        check the in-place batch runs (``_check_output``; a plain copy must be
        byte-identical): a truncated file is reported as failed and removed.
        """
        bid = batch_id or uuid.uuid4().hex[:12]
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        plans = self._build_export_plans(scope, dest_dir)

        result = ExecuteResult(
            batch_id=bid,
            manifest_path="",
            tracks_planned=len(plans),
            tracks_converted=0,
            tracks_failed=0,
            failures=[],
            aborted=False,
            timestamp=timestamp,
            finished=False,
            mode="export_copies",
        )
        _store_batch(bid, result)

        if not plans:
            result.finished = True
            _store_batch(bid, result)
            return result

        # Resolve a capable ffmpeg ONCE up front — but only when a convert
        # plan exists (all-copy batches need no ffmpeg at all). Defense in
        # depth behind the route preflight.
        ffmpeg_bin: str | None = None
        if any(not p.copy_only for p in plans):
            resolved = ffmpeg_resolver.resolve_for_encoder(
                str(TARGET_CONFIG[self.target]["required_encoder"])
            )
            if not resolved.available:
                result.error = resolved.reason or "no capable ffmpeg binary found"
                result.finished = True
                _store_batch(bid, result)
                return result
            ffmpeg_bin = resolved.binary

        dest_dir.mkdir(parents=True, exist_ok=True)

        # Disk preflight (hard-abort factor) against the DESTINATION volume.
        expansion = float(TARGET_CONFIG[self.target]["expansion_ratio"])
        estimated_target = sum(
            p.source_file_size * (1.0 if p.copy_only else expansion) for p in plans
        )
        try:
            usage = shutil.disk_usage(str(dest_dir))
            required_hard = int(estimated_target * DISK_HARD_ABORT_FACTOR)
            if usage.free < required_hard:
                result.error = (
                    f"Insufficient disk on export target: need ~"
                    f"{required_hard / 1024 / 1024:.0f} MB at 1.5x margin, "
                    f"free {usage.free / 1024 / 1024:.0f} MB"
                )
                result.finished = True
                _store_batch(bid, result)
                return result
        except OSError as e:
            logger.warning("export_copies: disk-free check failed (%s) — continuing", e)

        report_path = dest_dir / f"export-report-{bid}.json"
        result.manifest_path = str(report_path)
        _store_batch(bid, result)

        report: dict[str, Any] = {
            "batch_id": bid,
            "timestamp": timestamp,
            "mode": "export_copies",
            "target": self.target,
            "scope": scope,
            "dest_dir": str(dest_dir),
            "ffmpeg_binary": ffmpeg_bin,
            "keep_cover": keep_cover,
            "totals": {"planned": len(plans), "converted": 0, "copied": 0, "failed": 0},
            "tracks": [],
        }

        def save_report() -> None:
            tmp = report_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
            os.replace(tmp, report_path)

        save_report()

        with _engine_lock:
            for i, plan in enumerate(plans, 1):
                if i > 1 and i % WATCHDOG_INTERVAL == 0:
                    logger.info("export_copies: progress %d/%d (batch %s)", i, len(plans), bid)

                task_id = import_tracker.register(
                    str(plan.source_path), source="format-swap-export"
                )
                result.task_ids.append(task_id)

                src = plan.source_path
                dst = plan.target_path
                work = _convert_tmp_path(dst)
                entry: dict[str, Any] = {
                    "content_id": plan.content_id,
                    "source_path": str(src),
                    "dest_path": str(dst),
                    "action": "copied" if plan.copy_only else "converted",
                    "status": "ok",
                    "error": None,
                }
                try:
                    if not src.exists():
                        raise RuntimeError("source missing")
                    with contextlib.suppress(FileNotFoundError):
                        work.unlink()  # leftover of an interrupted run
                    origin = origins.of_file(str(src))
                    if plan.copy_only:
                        import_tracker.update(task_id, status="Importing", progress=40)
                        shutil.copy2(src, work)
                        _check_copy(src, work)
                    else:
                        import_tracker.update(task_id, status="Analyzing", progress=10)
                        sample_rate = _probe_sample_rate(src)
                        if not sample_rate:
                            raise RuntimeError("ffprobe SR failed")
                        import_tracker.update(task_id, status="Analyzing", progress=30)
                        _run_export_convert(
                            src, work, sample_rate, self.target, keep_cover, ffmpeg_bin
                        )
                        _check_output(src, work)
                    if dst.exists():  # free when planned, taken since
                        raise RuntimeError(f"target file already exists: {dst.name}")
                    work.rename(dst)
                except (RuntimeError, OSError) as e:
                    logger.error("export failed for %s: %s", src.name, e)
                    with contextlib.suppress(OSError):
                        work.unlink(missing_ok=True)
                    entry["status"] = "failed"
                    entry["error"] = str(e)
                    report["totals"]["failed"] += 1
                    report["tracks"].append(entry)
                    save_report()
                    import_tracker.update(task_id, status="Failed", progress=100, error=str(e))
                    result.tracks_failed += 1
                    result.failures.append(_failure(plan, str(e)))
                    _store_batch(bid, result)
                    continue

                origins.record(str(dst), None, origin)
                report["totals"]["copied" if plan.copy_only else "converted"] += 1
                report["tracks"].append(entry)
                save_report()
                result.tracks_converted += 1
                import_tracker.update(task_id, status="Completed", progress=100)
                _store_batch(bid, result)

        save_report()
        result.finished = True
        _store_batch(bid, result)
        return result

    # — Rollback —

    def rollback(self, manifest_filename: str) -> dict[str, Any]:
        """Undo one batch, track by track, from its manifest. Returns counters.

        Per track only what the batch changed goes back: the row's FolderPath,
        FileNameL, FileType, FileSize, BitRate, BitDepth and SampleRate (``db_lock``
        + ``update_content``, the batch's own write path), the ``.backup-<ts>`` file
        to its original name, and the converted file is deleted. Other columns and
        rows stay as they are, so edits made after the batch survive. master.db is
        never copied: the snapshot next to the manifest is a manual emergency
        backup. Copying it over the open database broke the running session (PC
        2026-11-28: the mapped -shm refused, every read failed until a restart) and
        dropped every edit made after the batch.

        A track whose row no longer points at the converted file (moved or
        converted again since), whose original name holds another file, or
        whose original audio is gone stays as it is and is listed in
        ``skipped``. A second run only finishes what an earlier one left (a
        failed row write, a converted file it could not delete); a file that
        took the converted name since is not the batch's and stays (skipped).
        A converted file edited while the row waited for that second run stays
        too, listed in ``kept``: the row goes back, the edited file is not deleted.
        ``tracks_done`` counts the entries handled: Rekordbox starting
        mid-rollback stops it (``aborted``), the rest stay untouched.
        A finished track gets ``rolled_back_at`` in the manifest (``list_manifests``).
        ``manifest_filename`` may be a basename (searched under all backup
        timestamp subdirs) or an absolute path.
        """
        if _check_rekordbox_running():
            raise RuntimeError("Rekordbox is running — close it before rollback.")

        mp = Path(manifest_filename)
        if not mp.is_absolute() or not mp.exists():
            base = _backup_root()
            found: Path | None = None
            if base.exists():
                for sub in base.iterdir():
                    if not sub.is_dir():
                        continue
                    candidate = sub / Path(manifest_filename).name
                    if candidate.exists():
                        found = candidate
                        break
            if not found:
                raise FileNotFoundError(f"manifest not found: {manifest_filename}")
            mp = found

        try:
            manifest = json.loads(mp.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            raise RuntimeError(f"manifest parse error: {e}") from e

        tracks = manifest.get("tracks") or []
        summary: dict[str, Any] = {
            "manifest": str(mp),
            "tracks_in_manifest": len(tracks),
            "tracks_done": 0,
            "rows_restored": 0,
            "audio_restored": 0,
            "target_deleted": 0,
            "skipped": [],
            "kept": [],
            "aborted": False,
            # master.db snapshot of the batch: manual emergency backup (README.txt)
            "emergency_backup_dir": str(mp.parent),
        }
        target_ext = _target_ext(manifest)
        with _engine_lock:
            rbox_db = self.live_db.db
            for track in tracks:
                done = self._rollback_track(rbox_db, track, target_ext)
                summary["tracks_done"] += 1
                for key in ("rows_restored", "audio_restored", "target_deleted"):
                    summary[key] += done[key]
                if done["skip"]:
                    tid = track.get("id") if isinstance(track, dict) else None
                    summary["skipped"].append({"id": str(tid), "reason": done["skip"]})
                    logger.warning("rollback: track %s left as it is: %s", tid, done["skip"])
                if done["kept"]:
                    summary["kept"].append({"id": str(track["id"]), "reason": done["kept"]})
                    logger.warning("rollback: track %s is back: %s", track["id"], done["kept"])
                if done["abort"]:
                    summary["aborted"] = True
                    break
                if done["finished"]:
                    track.setdefault("rolled_back_at", datetime.now().isoformat(timespec="seconds"))
            try:
                _write_manifest(mp, manifest)
            except OSError as e:  # the list then goes by the files on disk
                logger.warning("rollback: state not written to %s: %s", mp.name, e)
        logger.info(
            "rollback %s: %d rows, %d files back, %d converted removed, %d skipped",
            mp.name,
            summary["rows_restored"],
            summary["audio_restored"],
            summary["target_deleted"],
            len(summary["skipped"]),
        )
        return summary

    def _rollback_track(self, rbox_db: Any, track: Any, target_ext: str) -> dict[str, Any]:
        """Undo one manifest entry; see ``rollback``. Nothing changes when it is skipped.

        Order keeps the row on an existing file at every step: original file back
        first, then the row, then the converted file goes.
        """
        done: dict[str, Any] = {
            "rows_restored": 0,
            "audio_restored": 0,
            "target_deleted": 0,
            "skip": None,
            "kept": None,
            "abort": False,
            "finished": False,  # original back, converted file gone or kept
        }
        try:
            cid = str(track["id"])
            orig = track["original"]
            original = Path(orig["folder_path"])
            backup = Path(orig["audio_backup"])
        except (KeyError, TypeError):
            done["skip"] = "manifest entry incomplete"
            return done
        converted = _converted_path(track, original, target_ext)
        audio_size = orig.get("audio_size")
        target_size = _target_size(track)

        on_original = False
        keep: str | None = None
        try:
            with db_lock():
                row: Any = rbox_db.get_content_by_id(cid)
                current = Path(row.folder_path) if row is not None and row.folder_path else None
                on_converted = converted is not None and current == converted
                on_original = current == original
                if row is not None and not (on_converted or on_original):
                    done["skip"] = f"row now points at {current}"
                    return done
                if backup.exists():
                    if original.exists():
                        done["skip"] = f"{original.name} exists next to its backup"
                        return done
                    backup.rename(original)
                    done["audio_restored"] = 1
                else:
                    # Rolled back before: only what that run left may still go.
                    leftover = (
                        converted is not None and converted != original and converted.exists()
                    )
                    if (row is None or on_original) and not leftover:
                        done["finished"] = original.exists()
                        return done  # nothing of the batch is left
                    if not original.exists():
                        done["skip"] = f"original audio missing ({backup.name})"
                        return done
                    if audio_size is not None and original.stat().st_size != audio_size:
                        done["skip"] = f"{original.name} is another file now"
                        return done
                    if converted is not None and leftover:
                        keep = _not_the_batch_file(converted, target_size)
                        if keep and not (on_converted and track.get("row_pending")):
                            done["skip"] = keep
                            return done
                if on_converted:
                    # Provisional entries of older manifests carry no type/size.
                    file_type = orig.get("file_type")
                    file_type = int(file_type) if file_type is not None else file_type_for(original)
                    file_size = orig.get("file_size")
                    # The stored string as it was ("C:/..." from Rekordbox), not str(Path).
                    row.folder_path = str(orig["folder_path"])
                    row.file_name_l = orig.get("file_name_l") or original.name
                    if file_type:
                        row.file_type = file_type
                    row.file_size = (
                        int(file_size) if file_size is not None else original.stat().st_size
                    )
                    # Batches before 2026-12-18 never touched these and do not list them.
                    for col in _ROW_AUDIO_COLUMNS:
                        if col in orig:
                            setattr(row, col, orig[col])
                    rbox_db.update_content(row)
                    track.pop("row_pending", None)
                    done["rows_restored"] = 1
                    on_original = True
        except OSError as e:
            done["skip"] = f"file: {e}"
            return done
        except Exception as e:  # rbox raises its own MasterDbError (no common base)
            # Read failed: nothing changed. Write failed: the original is back under
            # its name and the row still on the converted file — consistent, and a
            # second rollback finishes the track.
            done["skip"] = f"row not reset: {e}"
            if done["audio_restored"] and converted is not None:
                _note_leftover(track, converted)
                track["row_pending"] = True  # the next run may reset it past an edit
            done["abort"] = "Rekordbox is running" in str(e)
            return done

        # Here the row is on the original again (or gone) and the original is back.
        if on_original:
            self._sync_cached_row(cid, str(orig["folder_path"]), orig)
        if keep:
            done["kept"] = keep
        elif converted is not None and converted != original and converted.exists():
            try:
                converted.unlink()
                done["target_deleted"] = 1
                origins.forget(str(converted))
            except OSError as e:
                logger.warning("rollback: converted file %s not deleted: %s", converted, e)
                _note_leftover(track, converted)
        self._restore_origin(original, cid, track.get("origin"))
        done["finished"] = (
            bool(keep) or converted is None or converted == original or not converted.exists()
        )
        return done

    @staticmethod
    def _restore_origin(original: Path, content_id: str, listed: Any) -> None:
        """Give ``original`` back the record a later batch of the chain replaced.

        AIFF (from an MP3) -> MP3 -> AIFF: the last batch records its own file under the
        first one's name, and its rollback drops that record. ``listed`` is the origin
        the manifest holds for ``original``.
        """
        if not isinstance(listed, dict) or not listed.get("codec") or not original.exists():
            return
        origin = origins.Origin(listed["codec"], listed.get("kbps"), listed.get("name") or "")
        if origins.of_file(str(original)) != origin:  # else its record or the file itself tells
            origins.record(str(original), content_id, origin)

    # — Manifest listing —

    @staticmethod
    def list_manifests(live_db: Any = None) -> list[dict[str, Any]]:
        """Every batch, newest first, with its rollback state and snapshot size.

        ``live_db`` is asked for a row only where the files cannot tell (``_entry_state``).
        """
        base = _backup_root()
        if not base.exists():
            return []
        out: list[dict[str, Any]] = []
        later: dict[Any, set[str]] = {}  # what the batches seen so far, all newer, converted
        for sub in sorted(base.iterdir(), reverse=True):
            if not sub.is_dir():
                continue
            for f in sub.iterdir():
                if not (f.name.startswith("manifest-") and f.suffix == ".json"):
                    continue
                try:
                    m = json.loads(f.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                out.append(
                    {
                        "filename": f.name,
                        "path": str(f),
                        "timestamp": m.get("timestamp"),
                        "target": m.get("target"),
                        "tracks": len(m.get("tracks") or []),
                        "scope_kind": (m.get("scope") or {}).get("kind"),
                        "batch_id": m.get("batch_id"),
                        **_batch_state(m, later, live_db),
                        "snapshot_bytes": _snapshot_bytes(sub),
                    }
                )
                _note_taken(m, later)
        return out
