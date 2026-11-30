"""Load an uploaded Rekordbox XML as the XML library (``POST /api/xml/clean``).

Measured on a copy of a real library, the route used to copy the upload over
``rekordbox.xml`` in the backend's working directory and answer "success" in every case:
in live mode it then reloaded master.db (the upload was never loaded, a user's XML library
there was gone); in XML mode the previous library file was replaced without a backup; a
broken upload replaced it too, while the old library stayed in memory.

Now the upload is staged next to the target and parsed first, the old file is kept as
``<stem>.backup-<stamp><suffix>``, and a failed load puts it back. The XML is loaded as
it is: nothing is cleaned and no Artist/Label folders are built.
"""

from __future__ import annotations

import logging
import os
import shutil
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO

logger = logging.getLogger(__name__)


class InvalidLibraryXml(ValueError):
    """The upload is no Rekordbox library XML; nothing was replaced."""


def check_library_xml(path: Path) -> None:
    """Raise ``InvalidLibraryXml`` unless ``path`` parses as ``DJ_PLAYLISTS`` + ``COLLECTION``."""
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError) as e:
        raise InvalidLibraryXml(f"Not a readable XML file: {e}") from e
    if root.tag != "DJ_PLAYLISTS" or root.find("COLLECTION") is None:
        raise InvalidLibraryXml("Not a Rekordbox library XML (no DJ_PLAYLISTS / COLLECTION).")


def _backup_path(target: Path) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    candidate = target.with_name(f"{target.stem}.backup-{stamp}{target.suffix}")
    n = 1
    while candidate.exists():
        candidate = target.with_name(f"{target.stem}.backup-{stamp}-{n}{target.suffix}")
        n += 1
    return candidate


def replace_library_xml(
    src: BinaryIO, target: Path, load: Callable[[str], bool], chunk_bytes: int
) -> Path | None:
    """Validate the upload, keep the old ``target``, swap the upload in and load it.

    Returns the backup path (None when there was no file). Raises ``InvalidLibraryXml``
    with ``target`` unchanged when the upload does not parse or does not load. Caller
    holds ``db_lock`` and has flushed the current library.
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
    if load(str(target)):
        logger.info("op=xml_upload loaded=%s backup=%s", target, backup)
        return backup

    if backup is not None:
        os.replace(backup, target)
    else:
        target.unlink(missing_ok=True)
    raise InvalidLibraryXml("The XML could not be loaded as a library.")
