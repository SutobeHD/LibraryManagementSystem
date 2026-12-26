"""Convert on import: one file through the Format-Converter's encode path, then the import.

Both import routes (``POST /api/audio/import``, ``POST /api/library/import-paths``) call
``convert_and_import`` per file when the import panel's "Convert on import" is on.

Order per file - the original is untouched until the converted file is checked AND imported:

1. encode into a work file next to the target (``library_format_swap._run_ffmpeg_convert``),
   then the tags the import reads and ffmpeg dropped (``_carry_tags``)
2. decode preflight against the source (``library_format_swap._check_output``), rename
3. import the converted file (the route's import function)
4. backup on: original -> ``<backup folder>/<day>/`` byte-identical + ``import-originals.jsonl``;
   backup off: it stays where it is (only an upload's copy in MUSIC_DIR, the app's own, goes)

After 3 the quality audit's store learns the lossy origin of the new file
(``quality_audit/origins.py``) and which source it came from (``converted_before``).

No path deletes a file of the user's. A failure in 1-3 removes the converted file and
leaves the original where it was.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, cast

import mutagen
from fastapi import HTTPException
from mutagen.id3 import ID3, TSRC
from mutagen.mp4 import MP4
from pydantic import BaseModel, Field, model_validator

from app import audio_tags, ffmpeg_resolver
from app import library_format_swap as lfs
from app.folder_watcher import BACKUP_LIST_NAME
from app.quality_audit import origins, store

logger = logging.getLogger("IMPORT_CONVERT")

ImportTarget = Literal["aiff", "flac", "wav", "mp3", "alac", "aac", "ogg", "opus", "wma"]
STANDARD_TARGETS = ("aiff", "flac", "wav", "mp3")
EXTRA_TARGETS = ("alac", "aac", "ogg", "opus", "wma")
NOT_IN_REKORDBOX = frozenset({"ogg", "opus", "wma"})
SAMPLE_RATE_CHOICES = (44100, 48000, 96000)
BITRATE_CHOICES = (128, 192, 256, 320)
# MP3 (Layer III), WMA and libvorbis with a bitrate stop at 48 kHz, ffmpeg's AAC at
# 96 kHz (measured 2026-12-18); libopus encodes 48 kHz only.
_MAX_RATE = {"mp3": 48000, "wma": 48000, "ogg": 48000, "aac": 96000}
_FIXED_RATE = {"opus": 48000}
_SAME_FORMAT_EXTS = {
    "aiff": (".aiff", ".aif"),
    "flac": (".flac",),
    "wav": (".wav",),
    "mp3": (".mp3",),
    "ogg": (".ogg",),
    "opus": (".opus",),
    "wma": (".wma",),
}
_LOWER_BITRATE_FACTOR = 0.9
SETTINGS_KEY = "import_backup_dir"
MANIFEST_NAME = BACKUP_LIST_NAME
_HASH_CHUNK = 1 << 20
# One backup day folder + its list, shared by concurrent upload workers.
_BACKUP_LOCK = threading.Lock()
# Every upload has its own worker thread: without a cap 100 dropped files ran 100 ffmpeg.
_ENCODE_SLOTS = threading.BoundedSemaphore(2)
# Paths running conversions work on: the target names (their files do not exist yet)
# and the originals.
_CLAIM_LOCK = threading.Lock()
_CLAIMED: set[Path] = set()


def allowed_sample_rates(target: str) -> tuple[int, ...]:
    """Explicit sample rates the panel may ask for with ``target``."""
    if target in _FIXED_RATE:
        return (_FIXED_RATE[target],)
    cap = _MAX_RATE.get(target)
    return tuple(r for r in SAMPLE_RATE_CHOICES if cap is None or r <= cap)


def output_sample_rate(target: str, source_rate: int, requested: int | None) -> int:
    """The rate the encode runs at: the request, else the source's within the encoder's limits."""
    if target in _FIXED_RATE:
        return _FIXED_RATE[target]
    rate = requested or source_rate
    cap = _MAX_RATE.get(target)
    while cap is not None and rate > cap:
        rate //= 2  # 88.2 -> 44.1, 96 -> 48, 192 -> 96 (AAC) or 48
    return rate


class ImportConvertOptions(BaseModel):
    """The import panel's "Convert on import" block. ``sample_rate`` None = the source's."""

    target: ImportTarget
    bitrate_kbps: int | None = Field(default=None, ge=32, le=320)
    sample_rate: int | None = None
    backup_originals: bool = True

    @model_validator(mode="after")
    def _rate_fits_target(self) -> ImportConvertOptions:
        if self.sample_rate is not None and self.sample_rate not in allowed_sample_rates(
            self.target
        ):
            raise ValueError(f"{self.sample_rate} Hz is not available for {self.target}")
        return self


def default_backup_dir() -> Path:
    """Default backup folder: inside the user's music folder, where the mock pointed."""
    return Path.home() / "Music" / "LMS Import Originals"


def backup_dir_from(settings: dict[str, Any]) -> Path:
    raw = str(settings.get(SETTINGS_KEY) or "").strip()
    return Path(raw).expanduser() if raw else default_backup_dir()


def _folder_problem(folder: Path, validate_dir: Callable[[str], Path]) -> str | None:
    """Why originals cannot go to ``folder``, None when they can."""
    try:
        validate_dir(str(folder))
    except HTTPException as e:
        return str(e.detail).replace("dest_dir", "the folder")
    return None


def _target_problem(target: str, refusal: Callable[[str], str | None]) -> str | None:
    """Why ``target`` cannot be imported now, None when it can. ``refusal`` = the loaded
    library's answer for a file name (Rekordbox takes no OGG / Opus / WMA)."""
    cfg = lfs.ENCODE_TARGETS[target]
    if refusal(f"x{cfg['ext']}"):
        return "The Rekordbox library cannot hold this format."
    encoder = str(cfg["required_encoder"])
    if not ffmpeg_resolver.resolve_for_encoder(encoder).available:
        return (
            f"No ffmpeg with the {encoder} encoder for {target.upper()}: "
            "set a full FFmpeg build in Settings > Export."
        )
    return None


def options_payload(
    settings: dict[str, Any],
    validate_dir: Callable[[str], Path],
    refusal: Callable[[str], str | None],
) -> dict[str, Any]:
    """What the import panel offers: targets with availability, rates, backup folder."""
    targets = []
    for t in STANDARD_TARGETS + EXTRA_TARGETS:
        cfg = lfs.ENCODE_TARGETS[t]
        problem = _target_problem(t, refusal)
        targets.append(
            {
                "id": t,
                "standard": t in STANDARD_TARGETS,
                "lossy": t in lfs.LOSSY_TARGETS,
                "rekordbox": t not in NOT_IN_REKORDBOX,
                "ext": cfg["ext"],
                "available": problem is None,
                "reason": problem,
                "sample_rates": list(allowed_sample_rates(t)),
            }
        )
    folder = backup_dir_from(settings)
    return {
        "targets": targets,
        "bitrates": list(BITRATE_CHOICES),
        "backup_dir": str(folder),
        "backup_dir_default": str(default_backup_dir()),
        "backup_dir_custom": bool(str(settings.get(SETTINGS_KEY) or "").strip()),
        "backup_dir_problem": _folder_problem(folder, validate_dir),
    }


@dataclass
class ImportConvertJob:
    """One import request's conversion: options + where the originals go."""

    options: ImportConvertOptions
    backup_root: Path | None  # None = backup off
    upload: bool = False  # sources are the app's own copies in MUSIC_DIR, not the user's files
    # One folder per day, not per request: the panel uploads one file per request.
    day: str = field(default_factory=lambda: datetime.now().strftime("%Y-%m-%d"))


def _folder_error(e: HTTPException, folder: Path) -> HTTPException:
    detail = str(e.detail).replace("dest_dir", "the folder")
    return HTTPException(e.status_code, f"Backup folder {folder}: {detail}")


def prepare(
    options: ImportConvertOptions,
    settings: dict[str, Any],
    validate_dir: Callable[[str], Path],
    refusal: Callable[[str], str | None],
    upload: bool = False,
) -> ImportConvertJob:
    """Checks before anything is queued; ``HTTPException`` for a request that cannot run.

    ``validate_dir`` = the export-folder policy of ``app/main.py`` (local drive, not a
    protected or watched folder - a backup inside a scan folder would be re-imported).
    """
    problem = _target_problem(options.target, refusal)
    if problem:
        raise HTTPException(409, problem)
    root = None
    if options.backup_originals:
        folder = backup_dir_from(settings)
        try:
            root = validate_dir(str(folder))
        except HTTPException as e:
            raise _folder_error(e, folder) from e
    return ImportConvertJob(options, root, upload)


def validate_backup_dir(raw: str, validate_dir: Callable[[str], Path]) -> str:
    """Normalised setting value for ``raw`` ("" = default); ``HTTPException`` if refused."""
    raw = (raw or "").strip()
    folder = Path(raw).expanduser() if raw else default_backup_dir()
    try:
        resolved = validate_dir(str(folder))
    except HTTPException as e:
        raise _folder_error(e, folder) from e
    return str(resolved) if raw else ""


@dataclass
class ConvertResult:
    imported: Any  # the import function's return value
    path: Path  # the file that was imported
    converted: bool
    backup: Path | None = None
    note: str = ""


def target_path(src: Path, target: str) -> Path:
    """Where ``src`` converted to ``target`` goes (``_claimed_target`` if that is taken)."""
    ext = str(lfs.ENCODE_TARGETS[target]["ext"])
    if src.suffix.lower() == ext:
        return src.with_name(f"{src.stem} (converted){ext}")
    return src.with_suffix(ext)


def _same_format(src: Path, target: str) -> bool:
    suffix = src.suffix.lower()
    if target in ("alac", "aac"):
        if suffix not in (".m4a", ".mp4"):  # .aac / .alac: Rekordbox takes neither
            return False
        # ALAC carries a bit depth, AAC decodes to float (as _flac_sample_fmt_for).
        return (lfs._probe_bit_depth(src) is not None) == (target == "alac")
    return suffix in _SAME_FORMAT_EXTS[target]


def needs_conversion(src: Path, options: ImportConvertOptions, rate: int, source_rate: int) -> bool:
    """False when ``src`` already is the target: same format and rate, bitrate not lowered."""
    if not _same_format(src, options.target) or rate != source_rate:
        return True
    if options.target in lfs.LOSSY_TARGETS and options.bitrate_kbps:
        # Re-encode only to go clearly lower: a 256k AAC probes at 256-262k.
        source_bps = lfs._probe_bitrate_bps(src) or 0
        return options.bitrate_kbps * 1000 < source_bps * _LOWER_BITRATE_FACTOR
    return False


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(_HASH_CHUNK):
            h.update(chunk)
    return h.hexdigest()


def _kbps(path: Path) -> int | None:
    bps = lfs._probe_bitrate_bps(path)
    return round(bps / 1000) if bps else None


def _origin(src: Path, source_rate: int) -> dict[str, Any]:
    """Source format, bitrate, rate, depth, sha256: what the converted row came from."""
    return {
        "path": str(src),
        "format": src.suffix.lower().lstrip("."),
        "kbps": _kbps(src),
        "sample_rate": source_rate,
        "bit_depth": lfs._probe_bit_depth(src),
        "size": src.stat().st_size,
        "sha256": _sha256(src),
    }


def _free_name(first: Path) -> Path:
    """``first``, or ``stem (N).ext`` when that name is on disk or claimed."""
    candidate, n = first, 2
    while candidate.exists() or candidate in _CLAIMED:
        candidate = first.with_name(f"{first.stem} ({n}){first.suffix}")
        n += 1
    return candidate


@contextlib.contextmanager
def _claimed_target(src: Path, target: str) -> Iterator[Path]:
    """A free name for the converted ``src``: no existing file is overwritten, and two
    parallel uploads of ``a.flac`` and ``a.wav`` never write the same ``a.aiff``."""
    with _CLAIM_LOCK:
        dst = _free_name(target_path(src, target))
        _CLAIMED.update((src, dst))
    try:
        yield dst
    finally:
        with _CLAIM_LOCK:
            _CLAIMED.difference_update((src, dst))


def is_converting(path: Path) -> bool:
    """``path`` belongs to a running conversion: its import makes the library row, the
    folder watcher (which sees the new file at once) must not import it as well."""
    with _CLAIM_LOCK:
        claimed = list(_CLAIMED)
    return any(p == path or p.resolve() == path for p in claimed)


def _write_isrc(path: Path, isrc: str) -> None:
    """ISRC into ID3 / MP4 tags; ``audio_tags.write_tags`` has no ISRC field."""
    f = cast(Any, mutagen.File(str(path)))
    if f is None:
        return
    if isinstance(f.tags, ID3):
        f.tags.setall("TSRC", [TSRC(encoding=3, text=[isrc])])
    elif isinstance(f, MP4):
        f["----:com.apple.iTunes:ISRC"] = [isrc.encode()]
    else:
        return
    f.save()


def _carry_tags(src: Path, out: Path) -> None:
    """What the import reads from ``src`` and ffmpeg did not bring into ``out``.

    ffmpeg writes a WAV's tags as a RIFF INFO list nobody here reads, the comment as
    ``TXXX:comment`` / ``DESCRIPTION``, and drops the ISRC between tag families. Fields
    that arrived stay as they are (a full release date is not cut down to its year).
    """
    want, have = audio_tags.read_tags(src), audio_tags.read_tags(out)
    lost = {k: v for k, v in want.items() if v and have.get(k) != v}
    cover = audio_tags.read_artwork(src) if out.suffix.lower() == ".wav" else None
    if lost or cover:
        audio_tags.write_tags(out, lost, artwork=cover, backup=False)
    if "isrc" in lost:
        try:
            _write_isrc(out, lost["isrc"])
        except (mutagen.MutagenError, OSError, ValueError) as e:
            logger.warning("op=import_convert isrc_not_written file=%s err=%s", out.name, e)


def _publish(work: Path, dst: Path) -> None:
    """Give ``work`` its final name. ``FileExistsError`` when another program has made
    ``dst`` since the name was picked; that file stays."""
    if os.name != "nt":  # rename replaces an existing file there, a hard link never does
        try:
            os.link(work, dst)
        except FileExistsError:
            raise
        except OSError:  # no hard links on this drive (exFAT, some network shares)
            if dst.exists():
                raise FileExistsError(f"{dst} exists") from None
        else:
            work.unlink()
            return
    work.rename(dst)


def _encode(src: Path, dst: Path, rate: int, options: ImportConvertOptions) -> None:
    """``src`` -> ``dst`` via a checked work file. ``RuntimeError`` / ``OSError``: no ``dst``."""
    work = lfs._convert_tmp_path(dst)
    try:
        work.unlink(missing_ok=True)  # leftover of an interrupted run
        lfs._run_ffmpeg_convert(src, work, rate, options.target, max_kbps=options.bitrate_kbps)
        _carry_tags(src, work)
        lfs._check_output(src, work, rate)
        _publish(work, dst)
    except (RuntimeError, OSError):
        with contextlib.suppress(OSError):
            work.unlink(missing_ok=True)
        raise


def _same_drive(a: Path, b: Path) -> bool:
    try:
        return os.stat(a).st_dev == os.stat(b).st_dev
    except OSError:
        return False


def _move_identical(src: Path, dest: Path, sha256: str) -> None:
    """Move ``src`` to ``dest`` without changing a byte: rename on one drive, else
    copy + sha256 compare + delete. On an error ``src`` is kept and no copy is left."""
    if _same_drive(src, dest.parent):
        with contextlib.suppress(OSError):
            src.rename(dest)
            return
    try:
        shutil.copy2(src, dest)
        if _sha256(dest) != sha256:
            raise RuntimeError("backup copy differs from the original")
        src.unlink()
    except (OSError, RuntimeError):
        with contextlib.suppress(OSError):
            dest.unlink(missing_ok=True)
        raise


def _back_up_original(
    src: Path, dst: Path, job: ImportConvertJob, origin: dict[str, Any], result: ConvertResult
) -> None:
    """Move ``src`` into the day folder and list it there. Never undoes the import: a
    failed move leaves the original where it was and says so in ``result.note``."""
    folder = cast(Path, job.backup_root) / job.day
    with _BACKUP_LOCK:
        try:
            folder.mkdir(parents=True, exist_ok=True)
            backup = _free_name(folder / src.name)
            _move_identical(src, backup, str(origin["sha256"]))
        except (OSError, RuntimeError) as e:
            logger.warning("op=import_convert original_kept src=%s err=%s", src, e)
            result.note = f"Original not backed up, still at {src}: {e}"
            return
        result.backup = backup
        logger.info("op=import_convert original_backup src=%s backup=%s", src, backup)
        converted = {
            "path": str(dst),
            "target": job.options.target,
            "kbps": _kbps(dst),
            "sample_rate": lfs._probe_sample_rate(dst),
        }
        entry = {
            "at": datetime.now().isoformat(timespec="seconds"),
            "original": origin,
            "backup": str(backup),
            "converted": converted,
        }
        try:
            with (folder / MANIFEST_NAME).open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError as e:
            logger.warning("op=import_convert manifest_failed dir=%s err=%s", folder, e)


@dataclass(frozen=True)
class LibraryLookup:
    """How the records ask the library: the path of a track ID, the track ID of a path."""

    path_of: Callable[[str], Path | None]
    id_of: Callable[[Path], str | None]


def _source_keys(src: Path) -> list[str]:
    """Store keys of ``src``: as spelled, then resolved. The folder watcher sees resolved
    paths, and for a mapped network drive that is a UNC path, not ``Z:``."""
    keys = [store.path_key(str(src.absolute()))]
    with contextlib.suppress(OSError, RuntimeError):
        keys.append(store.path_key(str(src.resolve())))
    return list(dict.fromkeys(keys))


def _remember(
    src: Path, dst: Path, target: str, imported: Any, lossy: origins.Origin | None
) -> None:
    """Record what ``dst`` was made of: its lossy origin and its source. Never raises."""
    imported_id = imported[0] if isinstance(imported, tuple) else imported
    track_id = str(imported_id) if imported_id else None
    origins.record(str(dst), track_id, lossy)
    digest = origins.audio_digest(str(src))
    if digest is None:
        return
    try:
        for key in _source_keys(src):
            store.put_conversion(key, target, str(dst), digest, track_id)
    except (sqlite3.Error, OSError) as e:
        logger.warning("op=import_convert source_not_recorded src=%s err=%s", src.name, e)


def _library_file(converted: str, track_id: str | None, library: LibraryLookup) -> Path | None:
    """The file of the library that ``converted`` is now, None when it has left.

    By track ID first: Smart Rename, the format converter and Rekordbox's relocate give the
    track a new path, and another track may get the old one. By path when the ID is unknown
    (older records) or gone (removed and imported again); the record then takes the new ID.
    """
    if track_id and (path := library.path_of(track_id)) is not None:
        return path
    now = library.id_of(Path(converted))
    if now is None:
        return None
    try:
        store.set_conversion_track(converted, now)
    except (sqlite3.Error, OSError) as e:
        logger.warning("op=import_convert track_not_recorded track=%s err=%s", now, e)
    return Path(converted)


def converted_before(src: Path, target: str, library: LibraryLookup) -> Path | None:
    """The file of the library an earlier import made of ``src`` in ``target``, or None.

    From the record, never from the name: ``01.flac`` and ``01.wav`` can be two songs. The
    audio must still be the converted one; tags may have changed. A ``src`` that is gone
    (moved to the backup by the same drop) needs no comparison.
    """
    try:
        row = store.get_conversion(store.path_key(str(src.absolute())), target)
    except (sqlite3.Error, OSError) as e:
        logger.warning("op=import_convert record_not_readable src=%s err=%s", src.name, e)
        return None
    if row is None:
        return None
    converted, digest, track_id = row
    if src.exists() and origins.audio_digest(str(src)) != digest:
        return None
    return _library_file(converted, track_id, library)


def converted_in_library(src: Path, library: LibraryLookup) -> Path | None:
    """The file of the library an earlier import made of ``src``, whatever the target.

    For the ways in without an import panel (folder watcher, folder scan): with "Backup
    originals" off the original stays where it is and is no new track. Other audio under the
    same path, or a converted track that has left the library: None. A digest is only
    computed for a ``src`` that has a record.
    """
    try:
        rows = [row for key in _source_keys(src) for row in store.get_conversions(key)]
    except (sqlite3.Error, OSError) as e:
        logger.warning("op=import_convert record_not_readable src=%s err=%s", src.name, e)
        return None
    if not rows:
        return None
    digest = origins.audio_digest(str(src))
    for converted, source_digest, track_id in rows:
        if digest != source_digest:
            continue
        track = _library_file(converted, track_id, library)
        if track is not None:
            logger.info("op=import_convert original_skipped src=%s track=%s", src, track)
            return track
    return None


def convert_and_import(
    src: Path,
    job: ImportConvertJob,
    do_import: Callable[[Path], Any],
    is_known: Callable[[Path], bool] | None = None,
) -> ConvertResult:
    """Convert ``src`` (when needed), import the result, then move ``src`` to the backup.

    Raises ``RuntimeError`` / the import's exception with ``src`` untouched. ``is_known``
    tells whether a failed import still created the row - then the converted file stays.
    """
    opts = job.options
    source_rate = lfs._probe_sample_rate(src)
    if not source_rate:
        raise RuntimeError("ffprobe could not read the sample rate")
    rate = output_sample_rate(opts.target, source_rate, opts.sample_rate)
    if not needs_conversion(src, opts, rate, source_rate):
        note = f"Already {opts.target.upper()} - imported as it is"
        return ConvertResult(do_import(src), src, converted=False, note=note)
    with _claimed_target(src, opts.target) as dst:
        with _ENCODE_SLOTS:
            origin = _origin(src, source_rate) if job.backup_root is not None else {}
            lossy = origins.of_file(str(src))
            _encode(src, dst, rate, opts)
        logger.info("op=import_convert converted src=%s dst=%s rate=%s", src, dst, rate)
        try:
            imported = do_import(dst)
        except Exception:
            if is_known is not None and is_known(dst):
                _remember(src, dst, opts.target, None, lossy)
            else:
                with contextlib.suppress(OSError):
                    dst.unlink(missing_ok=True)
            raise
        _remember(src, dst, opts.target, imported, lossy)
    result = ConvertResult(imported, dst, converted=True)
    if job.backup_root is not None:
        _back_up_original(src, dst, job, origin, result)
    elif job.upload:
        try:
            src.unlink()  # the app's copy; the user's file was only read by the browser
        except OSError as e:
            logger.warning("op=import_convert upload_copy_kept src=%s err=%s", src, e)
    return result
