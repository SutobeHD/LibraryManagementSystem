"""Convert on import: one file through the Format-Converter's encode path, then the import.

Both import routes (``POST /api/audio/import``, ``POST /api/library/import-paths``) call
``convert_and_import`` per file when the import panel's "Convert on import" is on.

Order per file - the original is untouched until the converted file is checked AND imported:

1. encode into a work file next to the target (``library_format_swap._run_ffmpeg_convert``)
2. decode preflight against the source (``library_format_swap._check_output``), rename
3. import the converted file (the route's import function)
4. original -> backup folder (byte-identical, ``import-originals.json``) or deleted (backup off)

A failure in 1-3 removes the converted file and leaves the original where it was.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import shutil
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field, model_validator

from app import ffmpeg_resolver
from app import library_format_swap as lfs

logger = logging.getLogger("IMPORT_CONVERT")

ImportTarget = Literal["aiff", "flac", "wav", "mp3", "alac", "aac", "ogg", "opus", "wma"]
STANDARD_TARGETS = ("aiff", "flac", "wav", "mp3")
EXTRA_TARGETS = ("alac", "aac", "ogg", "opus", "wma")
NOT_IN_REKORDBOX = frozenset({"ogg", "opus", "wma"})
SAMPLE_RATE_CHOICES = (44100, 48000, 96000)
BITRATE_CHOICES = (128, 192, 256, 320)
# MP3 (Layer III) and WMA encode up to 48 kHz; libopus encodes 48 kHz only.
_MAX_RATE = {"mp3": 48000, "wma": 48000}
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
MANIFEST_NAME = "import-originals.json"
_HASH_CHUNK = 1 << 20
# Backup batch folders + their manifest are shared by concurrent upload workers.
_BACKUP_LOCK = threading.Lock()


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
    if cap is not None and rate > cap:
        rate = 44100 if rate % 44100 == 0 else 48000  # 88.2 / 176.4 -> 44.1, 96 / 192 -> 48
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


def options_payload(settings: dict[str, Any]) -> dict[str, Any]:
    """What the import panel offers: targets with encoder availability, rates, backup folder."""
    targets = []
    for t in STANDARD_TARGETS + EXTRA_TARGETS:
        cfg = lfs.ENCODE_TARGETS[t]
        resolved = ffmpeg_resolver.resolve_for_encoder(str(cfg["required_encoder"]))
        targets.append(
            {
                "id": t,
                "standard": t in STANDARD_TARGETS,
                "lossy": t in lfs.LOSSY_TARGETS,
                "rekordbox": t not in NOT_IN_REKORDBOX,
                "ext": cfg["ext"],
                "available": resolved.available,
                "reason": None if resolved.available else resolved.reason or "no encoder",
                "sample_rates": list(allowed_sample_rates(t)),
            }
        )
    return {
        "targets": targets,
        "bitrates": list(BITRATE_CHOICES),
        "backup_dir": str(backup_dir_from(settings)),
        "backup_dir_default": str(default_backup_dir()),
        "backup_dir_custom": bool(str(settings.get(SETTINGS_KEY) or "").strip()),
    }


@dataclass
class ImportConvertJob:
    """One import request's conversion: options + backup batch folder (made on first use)."""

    options: ImportConvertOptions
    backup_root: Path | None  # None = backup off
    stamp: str = field(default_factory=lambda: datetime.now().strftime("%Y%m%d-%H%M%S"))

    @property
    def batch_dir(self) -> Path | None:
        return self.backup_root / self.stamp if self.backup_root is not None else None


def _folder_error(e: HTTPException, folder: Path) -> HTTPException:
    detail = str(e.detail).replace("dest_dir", "the folder")
    return HTTPException(e.status_code, f"Backup folder {folder}: {detail}")


def prepare(
    options: ImportConvertOptions,
    settings: dict[str, Any],
    validate_dir: Callable[[str], Path],
) -> ImportConvertJob:
    """Checks before anything is queued; ``HTTPException`` for a request that cannot run.

    ``validate_dir`` = the export-folder policy of ``app/main.py`` (local drive, not a
    protected or watched folder - a backup inside a scan folder would be re-imported).
    """
    encoder = str(lfs.ENCODE_TARGETS[options.target]["required_encoder"])
    if not ffmpeg_resolver.resolve_for_encoder(encoder).available:
        raise HTTPException(
            409,
            f"No ffmpeg with the {encoder} encoder for {options.target.upper()}: "
            "set a full FFmpeg build in Settings > Export.",
        )
    root = None
    if options.backup_originals:
        folder = backup_dir_from(settings)
        try:
            root = validate_dir(str(folder))
        except HTTPException as e:
            raise _folder_error(e, folder) from e
    return ImportConvertJob(options, root)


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
    original_deleted: bool = False
    note: str = ""


def target_path(src: Path, target: str) -> Path:
    ext = str(lfs.ENCODE_TARGETS[target]["ext"])
    if src.suffix.lower() == ext:
        return src.with_name(f"{src.stem} (converted){ext}")
    return src.with_suffix(ext)


def _same_format(src: Path, target: str) -> bool:
    suffix = src.suffix.lower()
    if target in ("alac", "aac"):
        if suffix not in (".m4a", ".mp4"):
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


def _origin(src: Path, source_rate: int, with_hash: bool) -> dict[str, Any]:
    """Source format, bitrate, rate, depth (+ sha256): what the converted row came from."""
    out: dict[str, Any] = {
        "path": str(src),
        "format": src.suffix.lower().lstrip("."),
        "kbps": _kbps(src),
        "sample_rate": source_rate,
        "bit_depth": lfs._probe_bit_depth(src),
        "size": src.stat().st_size,
    }
    if with_hash:
        out["sha256"] = _sha256(src)
    return out


def _free_name(folder: Path, name: str) -> Path:
    candidate = folder / name
    stem, suffix = Path(name).stem, Path(name).suffix
    n = 2
    while candidate.exists():
        candidate = folder / f"{stem} ({n}){suffix}"
        n += 1
    return candidate


def _same_drive(a: Path, b: Path) -> bool:
    try:
        return os.stat(a).st_dev == os.stat(b).st_dev
    except OSError:
        return False


def _move_identical(src: Path, dest: Path, sha256: str) -> None:
    """Move ``src`` to ``dest`` without changing a byte: rename on one drive, else
    copy + sha256 compare + delete. ``RuntimeError`` (original kept) on a mismatch."""
    if _same_drive(src, dest.parent):
        with contextlib.suppress(OSError):
            src.rename(dest)
            return
    shutil.copy2(src, dest)
    if _sha256(dest) != sha256:
        dest.unlink(missing_ok=True)
        raise RuntimeError("backup copy differs from the original")
    src.unlink()


def _append_manifest(batch_dir: Path, entry: dict[str, Any]) -> None:
    path = batch_dir / MANIFEST_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        data = {"created": datetime.now().isoformat(timespec="seconds"), "files": []}
    data["files"].append(entry)
    tmp = path.with_name(MANIFEST_NAME + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(path)


def _settle_original(
    src: Path, dst: Path, job: ImportConvertJob, origin: dict[str, Any], result: ConvertResult
) -> None:
    """Backup or delete the original once its converted file is in the library.

    A failure here never undoes the import: the original simply stays where it was.
    """
    batch_dir = job.batch_dir
    try:
        if batch_dir is None:
            src.unlink()
            result.original_deleted = True
            logger.info("op=import_convert original_deleted src=%s", src)
            return
        with _BACKUP_LOCK:
            batch_dir.mkdir(parents=True, exist_ok=True)
            backup = _free_name(batch_dir, src.name)
            _move_identical(src, backup, str(origin["sha256"]))
            result.backup = backup
            _append_manifest(
                batch_dir,
                {
                    "original": origin,
                    "backup": str(backup),
                    "converted": {
                        "path": str(dst),
                        "target": job.options.target,
                        "kbps": _kbps(dst),
                        "sample_rate": lfs._probe_sample_rate(dst),
                        "size": dst.stat().st_size,
                    },
                    "at": datetime.now().isoformat(timespec="seconds"),
                },
            )
        logger.info("op=import_convert original_backup src=%s backup=%s", src, backup)
    except (OSError, RuntimeError) as e:
        logger.warning("op=import_convert original_kept src=%s err=%s", src, e)
        result.note = f"original kept at {src}: {e}"


def convert_and_import(
    src: Path,
    job: ImportConvertJob,
    do_import: Callable[[Path], Any],
    is_known: Callable[[Path], bool] | None = None,
) -> ConvertResult:
    """Convert ``src`` (when needed), import the result, then back up / delete ``src``.

    Raises ``RuntimeError`` / the import's exception with ``src`` untouched. ``is_known``
    tells whether a failed import still created the row - then the converted file stays.
    """
    opts = job.options
    source_rate = lfs._probe_sample_rate(src)
    if not source_rate:
        raise RuntimeError("ffprobe could not read the sample rate")
    rate = output_sample_rate(opts.target, source_rate, opts.sample_rate)
    if not needs_conversion(src, opts, rate, source_rate):
        return ConvertResult(
            do_import(src), src, converted=False, note=f"already {opts.target.upper()}"
        )
    dst = target_path(src, opts.target)
    if dst.exists():
        raise RuntimeError(f"target file already exists: {dst.name}")
    origin = _origin(src, source_rate, with_hash=job.batch_dir is not None)
    work = lfs._convert_tmp_path(dst)
    try:
        with contextlib.suppress(FileNotFoundError):
            work.unlink()  # leftover of an interrupted run
        lfs._run_ffmpeg_convert(src, work, rate, opts.target, max_kbps=opts.bitrate_kbps)
        lfs._check_output(src, work, rate)
        work.rename(dst)
    except (RuntimeError, OSError):
        with contextlib.suppress(OSError):
            work.unlink(missing_ok=True)
        raise
    logger.info(
        "op=import_convert converted src=%s dst=%s target=%s rate=%s", src, dst, opts.target, rate
    )
    try:
        imported = do_import(dst)
    except Exception:
        if is_known is None or not is_known(dst):
            with contextlib.suppress(OSError):
                dst.unlink(missing_ok=True)
        raise
    result = ConvertResult(imported, dst, converted=True)
    _settle_original(src, dst, job, origin, result)
    return result
