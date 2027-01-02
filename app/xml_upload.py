"""Load an uploaded Rekordbox XML as the XML library (``POST /api/xml/import``).

Measured on a copy of a real library, the route used to copy the upload over
``rekordbox.xml`` in the backend's working directory and answer "success" in every case:
in live mode it then reloaded master.db (the upload was never loaded, a user's XML library
there was gone); in XML mode the previous library file was replaced without a backup; a
broken upload replaced it too, while the old library stayed in memory.

Now the upload is staged next to the target and read first, the old file is kept as
``<stem>.backup-<stamp><suffix>``, and a failed load puts it back. The XML is loaded as
it is; cleaning a file is the job of ``app/xml_cleaner`` (it writes a copy).
"""

from __future__ import annotations

import logging
import os
import shutil
import time
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO

from .xml_cleaner.source import Malformed, XmlSourceError, read_index

logger = logging.getLogger(__name__)


class InvalidLibraryXml(ValueError):
    """The upload is no Rekordbox library XML; nothing was replaced."""


def check_library_xml(path: Path) -> None:
    """Raise ``InvalidLibraryXml`` unless ``path`` is a complete Rekordbox library XML.

    One streaming pass: 5 s for a 265 MB library, where building the tree took 36 s.
    """
    try:
        read_index(path)
    except XmlSourceError as e:
        hint = ""
        if isinstance(e, Malformed) and e.repairable:
            hint = " The XML Cleaner (Tools) can write a repaired copy."
        raise InvalidLibraryXml(f"{e}{hint}") from e


def _backup_path(target: Path) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    candidate = target.with_name(f"{target.stem}.backup-{stamp}{target.suffix}")
    n = 1
    while candidate.exists():
        candidate = target.with_name(f"{target.stem}.backup-{stamp}-{n}{target.suffix}")
        n += 1
    return candidate


def replace_library_xml(
    src: BinaryIO,
    target: Path,
    load: Callable[[str], bool],
    chunk_bytes: int,
    load_error: Callable[[], str | None] = lambda: None,
    swapped: Callable[[Path | None], Callable[[], None]] = lambda _backup: lambda: None,
) -> Path | None:
    """Validate the upload, keep the old ``target``, swap the upload in and load it.

    Returns the backup path (None when there was no file). Raises ``InvalidLibraryXml``
    with ``target`` unchanged when the upload does not parse or does not load;
    ``load_error`` says why ``load`` answered False, None = not known. Caller
    holds ``db_lock`` and has flushed the current library.

    ``swapped`` gets the backup path as soon as the new file is in place, and answers with
    what takes its work back when the load fails. Not after the load: that takes half a
    minute for a large library, and the app can end in it.
    """
    staged = target.with_name(target.name + ".upload")
    with open(staged, "wb") as f:
        shutil.copyfileobj(src, f, chunk_bytes)
    try:
        check_library_xml(staged)
    except InvalidLibraryXml:
        staged.unlink(missing_ok=True)
        raise

    backup = _backup_path(target) if target.exists() else None
    if backup is not None:
        os.replace(target, backup)
    os.replace(staged, target)
    take_back = swapped(backup)
    if load(str(target)):
        logger.info("op=xml_upload loaded=%s backup=%s", target, backup)
        return backup

    if backup is not None:
        os.replace(backup, target)
    else:
        target.unlink(missing_ok=True)
    take_back()
    why = load_error()
    raise InvalidLibraryXml(
        f"The XML could not be loaded as a library. {why}. Correct them in the file and load it again."
        if why
        else "The XML could not be loaded as a library."
    )
