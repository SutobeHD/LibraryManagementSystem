"""Files the folder watcher need not try again: the import refused them for good.

The watcher scans its folders at every start of the app, so one broken file in a watched
folder came back as a Failed task each time. A lasting refusal is written into the app's own
store (``quality_audit.db``, table ``refusals``) and the watcher passes the file over while
its size and mtime stay the same.

Two reasons last, both proven after the failure and never read from its text alone:

* ``format``: the active library cannot hold such files. Asked again on every start, the
  library mode or the list of formats may have changed.
* ``unreadable``: the analysis failed AND ffmpeg, which ran, finds no audio in a file that can
  be read from start to end.

Everything else (Rekordbox running, locked database, disk error, ffmpeg missing, a file that
changed meanwhile) may pass next time and is not recorded. Only the watcher asks here: an
import the user starts always tries and shows its error.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.quality_audit import probe, store

logger = logging.getLogger("IMPORT_REFUSALS")

FORMAT = "format"
UNREADABLE = "unreadable"
#: How ``services.BeatAnalyzer`` starts the message of a failed analysis.
_ANALYSIS_FAILED = "Audio analysis failed"
#: ffmpeg messages (lower case) about the PC or the ffmpeg build, not about the file.
_NOT_THE_FILE = (
    "permission denied",
    "input/output error",
    "no such file",
    "cannot allocate memory",
    "resource temporarily unavailable",
    "too many open files",
    "protocol not found",
    "decoder not found",
    "no decoder",
    "not implemented",
    "not supported",
)
_READ_CHUNK = 1 << 20

#: ``db.import_refusal``: why the library cannot take a file, None when it can.
RefusalOf = Callable[[Path], "str | None"]


def _readable(path: Path) -> bool:
    """The whole file can be read now; False = locked, gone or a disk error."""
    try:
        with path.open("rb") as f:
            while f.read(_READ_CHUNK):
                pass
    except OSError as e:
        logger.info("op=import_refusal not_readable file=%s err=%s", path, type(e).__name__)
        return False
    return True


def _has_no_audio(path: Path) -> bool:
    """ffmpeg ran to its end and decoded not one sample. False when in doubt."""
    heard: list[int] = []
    # Rate and channels only shape the output; the first sound ends the decode.
    d = probe.decode_profile(
        str(path), 44100, 2, lambda: bool(heard), lambda pcm: heard.append(len(pcm))
    )
    if heard or d.returncode is None or probe.tool_failed(d.returncode):
        return False
    text = (d.error_text or "").lower()
    return not (d.timed_out or d.stopped or any(t in text for t in _NOT_THE_FILE))


def _lasting_reason(path: Path, exc: Exception, refusal_of: RefusalOf) -> tuple[str, str] | None:
    """``(kind, reason)`` when the import of ``path`` can never pass as things are."""
    refusal = refusal_of(path)
    if refusal:
        return FORMAT, refusal
    if str(exc).startswith(_ANALYSIS_FAILED) and _readable(path) and _has_no_audio(path):
        return UNREADABLE, str(exc)
    return None


def attempt(path: Path, importer: Callable[[Path], Any], refusal_of: RefusalOf) -> Any:
    """``importer(path)``. Its error is raised again, a lasting one is remembered first."""
    before = probe.file_signature(str(path))
    try:
        return importer(path)
    except Exception as exc:
        try:
            lasting = _lasting_reason(path, exc, refusal_of)
            if lasting and before is not None and probe.file_signature(str(path)) == before:
                store.put_refusal(store.path_key(str(path.absolute())), before, *lasting)
                logger.info("op=import_refusal remembered kind=%s file=%s", lasting[0], path)
        except (sqlite3.Error, OSError, RuntimeError, ValueError) as e:
            logger.warning("op=import_refusal not_remembered file=%s err=%s", path, e)
        raise


def still_refused(path: Path, refusal_of: RefusalOf) -> bool:
    """An earlier import refused this very file for good. False when the store fails."""
    try:
        row = store.get_refusal(store.path_key(str(path.absolute())))
    except (sqlite3.Error, OSError) as e:
        logger.warning("op=import_refusal store_not_readable file=%s err=%s", path, e)
        return False
    if row is None or probe.file_signature(str(path)) != (row["size"], row["mtime_ns"]):
        return False
    if row["kind"] == FORMAT and not refusal_of(path):
        return False
    logger.info("op=import_refusal skipped file=%s reason=%s", path, row["reason"])
    return True
