"""Where a track's ``Location`` points and whether that file is there.

Rekordbox writes ``file://localhost/C:/Music/A%20%231.mp3``: spaces and non-ASCII
percent-encoded, ``#``, ``,`` and brackets often raw. Streaming tracks carry
``file://localhost/soundcloud:tracks:123`` and have no file. A file on a drive that is not
connected, on another computer or on a network share is ``offline``: not checked.
"""

from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass
from urllib.parse import unquote

from app.xml_generator import is_streaming_path, location_for_path

OK = "ok"
MISSING = "missing"
OFFLINE = "offline"
STREAM = "stream"
NO_PATH = "none"

OTHER_COMPUTER = "another computer"
NETWORK = "network share"

#: The forms Windows takes for a share or a device: ``\\server``, ``\\?\``, ``\\.\``, ``\??\``.
_REMOTE = ("\\\\", "\\??\\")
_DRIVE = re.compile(r"[A-Za-z]:(?=[\\/]|$)")
#: What Rekordbox can read: the prefix, then printable ASCII with ``%`` only as an escape.
_READABLE = re.compile(r"file://localhost/(?:[!-$&-\[\]-~]|%[0-9A-Fa-f]{2})*")
_MOUNTS = re.compile(r"(/Volumes/[^/]+|/mnt/[^/]+|/(?:run/)?media/[^/]+/[^/]+)(?:/|$)")
#: Windows refuses longer paths without the ``\\?\`` prefix (a "missing" file that exists).
_WIN_MAX_PATH = 248


@dataclass(slots=True)
class FileRef:
    """One track's file. Equal ``identity`` = the same file."""

    path: str
    state: str
    identity: object
    size: int = 0
    volume: str = ""
    #: The Location to write when the one in the XML is not readable for Rekordbox.
    fixed_location: str | None = None


class Disk:
    """File lookups with a memory: the check of the finished copy asks the same questions."""

    def __init__(self) -> None:
        self._stats: dict[str, os.stat_result | None] = {}
        self._volumes: dict[str, bool] = {}

    def stat(self, path: str) -> os.stat_result | None:
        """``os.stat`` of a regular file, else None."""
        if path not in self._stats:
            full = path
            if os.name == "nt" and len(path) >= _WIN_MAX_PATH and _DRIVE.match(path):
                full = "\\\\?\\" + path
            try:
                st: os.stat_result | None = os.stat(full)
                if st is not None and not stat.S_ISREG(st.st_mode):
                    st = None
            except (OSError, ValueError):
                st = None
            self._stats[path] = st
        return self._stats[path]

    def volume_online(self, volume: str) -> bool:
        if volume not in self._volumes:
            self._volumes[volume] = os.path.isdir(volume)
        return self._volumes[volume]


def _strip_scheme(location: str) -> str:
    """The path part of a Location, still percent-encoded."""
    if location[:5].lower() != "file:":
        return location
    rest = location[5:]
    if not rest.startswith("//"):
        return rest
    host, _, tail = rest[2:].partition("/")
    if host.lower() in ("", "localhost"):
        return "/" + tail
    if _DRIVE.fullmatch(host):  # file://C:/Music/x.mp3
        return f"{host}/{tail}"
    return f"//{host}/{tail}"


def _native(path: str) -> str:
    if len(path) > 2 and path[0] == "/" and _DRIVE.match(path, 1):
        path = path[1:]
    if _DRIVE.match(path) and os.name != "nt":
        return path  # a Windows path; this system's normpath would not understand it
    return os.path.normpath(path) if path else ""


def _volume(path: str) -> str | None:
    """Drive or mount a path lives on, None when it belongs to another system."""
    if os.name == "nt":
        drive = os.path.splitdrive(path)[0]
        return drive + os.sep if drive else None
    if _DRIVE.match(path):
        return None
    m = _MOUNTS.match(path)
    return m.group(1) if m else "/"


def stream_uri(location: str) -> str | None:
    """``soundcloud:tracks:123`` for a streaming track's Location, else None."""
    uri = unquote(_strip_scheme(location.strip())).lstrip("/")
    return uri if is_streaming_path(uri) else None


def path_key(path: str) -> str:
    return os.path.normcase(path)


def local_path(location: str) -> str:
    """Decoded local path, without looking at the disk."""
    return _native(unquote(_strip_scheme(location.strip())))


def _is_remote(path: str) -> bool:
    return path.replace("/", "\\").startswith(_REMOTE)


def _may_ask(path: str) -> bool:
    """Whether looking at ``path`` stays on this computer's own drives.

    Asking Windows about a share signs in to whatever server the XML names.
    """
    if os.name == "nt":
        return re.match(r"[A-Za-z]:\\", path) is not None
    return not _is_remote(path)


def look_up(location: str, disk: Disk) -> FileRef:
    """Resolve ``location``: decoded path, state on disk, corrected Location if needed."""
    raw = location.strip()
    rest = _strip_scheme(raw)
    if not rest.strip("/"):
        return FileRef("", NO_PATH, None)
    uri = stream_uri(raw)
    if uri is not None:
        return FileRef(uri, STREAM, ("stream", uri))

    # A "%" in a file name is written raw by some tools, and old ones encode in cp1252.
    candidates = [unquote(rest), rest, unquote(rest, encoding="cp1252")]
    paths = list(dict.fromkeys(_native(c) for c in candidates))
    network = _is_remote(paths[0])
    path = paths[0]
    if _may_ask(path):
        path = next((p for p in paths if _may_ask(p) and disk.stat(p)), path)
    fixed = None
    if path != paths[0] or not _READABLE.fullmatch(raw):
        fixed = location_for_path(path)
        if path.replace("/", "\\").startswith("\\\\"):  # a share keeps its second slash
            fixed = fixed.replace("file://localhost/", "file://localhost//", 1)
        if fixed == raw:
            fixed = None

    if network:
        return FileRef(path, OFFLINE, path_key(path), volume=NETWORK, fixed_location=fixed)
    if not _may_ask(path):
        return FileRef(path, OFFLINE, path_key(path), volume=OTHER_COMPUTER, fixed_location=fixed)
    st = disk.stat(path)
    if st is not None:
        # Two spellings of one file (link, subst drive) share the file number; size and
        # time guard against file systems that make these numbers up.
        ident: object = (
            (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns) if st.st_ino else path_key(path)
        )
        return FileRef(path, OK, ident, size=st.st_size, fixed_location=fixed)
    volume = _volume(path)
    if volume is None or not disk.volume_online(volume):
        where = volume or OTHER_COMPUTER
        return FileRef(path, OFFLINE, path_key(path), volume=where, fixed_location=fixed)
    return FileRef(path, MISSING, path_key(path), volume=volume, fixed_location=fixed)
