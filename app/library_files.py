"""What keeps an XML library file from getting lost when it is written or replaced.

Measured on copies of a library: one control character in an imported tag made the saved
file unreadable, and the standalone start then answered the failed load with a new empty
library on the same path (21 tracks -> 0). A file another program had replaced was
overwritten by the next save without a copy (25 -> 20).

``app/database.py`` uses this module for every write of the library file: forbidden
characters never reach the file, the new file is parsed before it takes the old one's
place, and a version the app did not write itself is kept as a dated copy first. The
notices tell the UI what a save in the background did (``GET /api/library/notices``).
"""

from __future__ import annotations

import itertools
import logging
import os
import shutil
import threading
import time
import xml.etree.ElementTree as ET
from collections import deque
from pathlib import Path
from typing import Any, TextIO
from xml.parsers import expat

from .track_fields import strip_xml_illegal

logger = logging.getLogger(__name__)

#: (mtime_ns, size) of a file: differs once another program wrote it.
FileState = tuple[int, int]

#: ElementTree writes one short string per attribute; they are cleaned in blocks of this many.
_CLEAN_BLOCK = 20_000
_MAX_NOTICES = 20


class LibraryFileExists(RuntimeError):
    """Refused: a new library would replace this file and the caller did not ask for that."""

    def __init__(self, path: Path) -> None:
        super().__init__(f"The library file {path.name} already exists. Nothing was changed.")
        self.path = path


class LibraryNotSaved(RuntimeError):
    """The library file could not be written; the file on disk is the old one."""


def file_state(path: Path) -> FileState | None:
    """Identity of the file on disk, ``None`` when there is none."""
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    return st.st_mtime_ns, st.st_size


def keep_dated_copy(path: Path, label: str) -> Path:
    """Copy ``path`` to ``<stem>.<label>-<stamp><suffix>`` next to it; raises ``OSError``.

    A copy, not a rename: a crash right after it must not leave the library without a file,
    the next start would take that for "no library yet".
    """
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for n in itertools.count():
        extra = f"-{n}" if n else ""
        copy = path.with_name(f"{path.stem}.{label}-{stamp}{extra}{path.suffix}")
        try:
            copy.touch(exist_ok=False)
        except FileExistsError:
            continue
        try:
            shutil.copy2(path, copy)
        except OSError:
            copy.unlink(missing_ok=True)
            raise
        return copy
    raise AssertionError("unreachable")


class _CleanWriter:
    """File-like target for ``ElementTree.write`` that drops what XML 1.0 forbids."""

    def __init__(self, fh: TextIO) -> None:
        self._fh = fh
        self._pieces: list[str] = []

    def write(self, text: str) -> None:
        self._pieces.append(text)
        if len(self._pieces) >= _CLEAN_BLOCK:
            self.drain()

    def drain(self) -> None:
        self._fh.write(strip_xml_illegal("".join(self._pieces)))
        self._pieces.clear()


def write_clean_xml(tree: ET.ElementTree, path: Path) -> None:
    """Write ``tree`` as UTF-8 to ``path``, flushed to the disk, then prove it parses.

    Cleaning the text on its way out covers every track, mark, playlist and rule with one
    check. Raises ``xml.parsers.expat.ExpatError`` when the written file is not well-formed.
    """
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("<?xml version='1.0' encoding='utf-8'?>\n")
        writer = _CleanWriter(fh)
        tree.write(writer, encoding="unicode")
        writer.drain()
        fh.flush()
        os.fsync(fh.fileno())
    with open(path, "rb") as fh:
        expat.ParserCreate().ParseFile(fh)


# --- notices -----------------------------------------------------------------------------

_notices: deque[dict[str, Any]] = deque(maxlen=_MAX_NOTICES)
_notices_lock = threading.Lock()


def add_notice(kind: str, message: str, path: Path, copy: Path | None = None) -> None:
    """Tell the UI about something a save did that nobody asked for."""
    with _notices_lock:
        # Milliseconds, not 1, 2, 3: an id must not repeat after a backend restart, the UI
        # remembers the last one it showed.
        last = _notices[-1]["id"] if _notices else 0
        _notices.append(
            {
                "id": max(last + 1, int(time.time() * 1000)),
                "kind": kind,
                "message": message,
                "file": str(path.absolute()),
                "copy": str(copy.absolute()) if copy else None,
            }
        )


def notices_after(notice_id: int) -> list[dict[str, Any]]:
    """Notices newer than ``notice_id``, oldest first."""
    with _notices_lock:
        return [dict(n) for n in _notices if n["id"] > notice_id]
