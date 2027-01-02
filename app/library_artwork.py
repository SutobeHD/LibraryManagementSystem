"""Library artwork path -> image file on disk.

One resolver for `GET /api/artwork` (cover in the app) and the USB export (cover on
the stick), so both show the same image. A track's artwork path is either
Rekordbox's `djmdContent.ImagePath` (`/PIONEER/Artwork/...`, relative to the
Rekordbox share folder) or an absolute path into the LMS covers folder
(`COVERS_DIR`, where the import writes the cover it extracts from the file).
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path

from app.data_dir import app_data_dir

logger = logging.getLogger(__name__)

ARTWORK_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"})


def _lms_data_dir() -> Path:
    """%APPDATA%/MusicLibraryManager; the platformdirs user-data dir without APPDATA."""
    return app_data_dir(prefer_appdata=True)


# Not the code tree: the installed sidecar is a PyInstaller onefile, its code tree
# a temp dir that is unpacked on every start and deleted on exit.
COVERS_DIR = _lms_data_dir() / "covers"
# Read-only: the code-tree folder COVERS_DIR used to be (dev checkouts).
LEGACY_COVERS_DIR = Path(__file__).resolve().parent / "data" / "covers"

# A cover the import saved for one master.db row: row-<djmdContent.uuid>.jpg. Nothing
# goes into master.db for it, so the uuid in the name is the whole link. It is the only
# certain one: the id exists in other libraries too, a path changes with a rename, and a
# deleted and re-imported file is a new row with a new uuid.
_ROW_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_ROW_COVER = re.compile(rf"row-({_ROW_UUID.pattern})\.jpg")
# First bytes of what an <img> and Pillow can show: JPEG, PNG, GIF, BMP (WebP: below).
_IMAGE_MAGIC = (b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n", b"GIF8", b"BM")


class ArtworkPathError(ValueError):
    """An artwork path the resolver refuses; `status` is what `/api/artwork` answers."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


def rekordbox_share_dir() -> Path | None:
    """Rekordbox 6/7 share folder (root of ImagePath), or None without APPDATA."""
    app_data = os.environ.get("APPDATA")
    if not app_data:
        return None
    return Path(app_data) / "Pioneer" / "rekordbox" / "share"


def legacy_covers_dirs() -> list[Path]:
    """Folders older builds wrote imported covers to; read, never written."""
    dirs = [LEGACY_COVERS_DIR]
    app_data = os.environ.get("APPDATA")
    if app_data:
        # The import wrote to REKORDBOX_ROOT.parent / "app/data/covers" (inside
        # Pioneer's folder) and stored the absolute path as the track's artwork.
        dirs.append(Path(app_data) / "Pioneer" / "app" / "data" / "covers")
    return dirs


def resolve_artwork_path(path: str) -> Path:
    """The image file a library artwork path points at.

    Only image files inside the LMS covers folder, a legacy covers folder or the
    Rekordbox share pass.

    Raises:
        ArtworkPathError: 404 empty path, no such file or a saved row cover that is
            broken, 400 not an image type, 403 outside every allowed folder.
    """
    if not path:
        raise ArtworkPathError(404, "No path provided")
    share = rekordbox_share_dir()
    candidate = Path(path)
    if path.startswith("/PIONEER/"):
        if share is not None:
            # lstrip is load-bearing: share / "/PIONEER/x" would drop the share root.
            candidate = share / path.lstrip("/")
        else:
            logger.warning("APPDATA not found, cannot resolve PIONEER artwork path")
    file_path = candidate.resolve()

    if file_path.suffix.lower() not in ARTWORK_EXTENSIONS:
        raise ArtworkPathError(400, "Invalid artwork file type")
    roots = [COVERS_DIR.resolve(), *(d.resolve() for d in legacy_covers_dirs())]
    if share is not None:
        roots.append(share.resolve())
    if not any(file_path.is_relative_to(root) for root in roots):
        raise ArtworkPathError(403, "Access denied: path outside allowed artwork directories")
    if not file_path.is_file():
        raise ArtworkPathError(404, "Artwork file not found")
    if _ROW_COVER.fullmatch(file_path.name) and not _holds_image(file_path):
        raise ArtworkPathError(404, "Saved cover is not an image")
    return file_path


def is_image_data(data: bytes) -> bool:
    """Whether the bytes start like a picture the app can show or put on a stick."""
    return data.startswith(_IMAGE_MAGIC) or (data[:4] == b"RIFF" and data[8:12] == b"WEBP")


def _holds_image(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            return is_image_data(handle.read(12))
    except OSError as exc:
        logger.debug("[artwork] saved cover %s not readable: %s", path, exc)
        return False


def library_artwork_file(path: str | None) -> Path | None:
    """`resolve_artwork_path`, or None where the route would answer an error."""
    if not path:
        return None
    try:
        return resolve_artwork_path(path)
    except ArtworkPathError as exc:
        logger.debug("[artwork] library cover %r not usable: %s", path, exc.detail)
        return None
    except OSError as exc:  # resolve() on an unreadable / malformed path
        logger.debug("[artwork] library cover %r not resolvable: %s", path, exc)
        return None


def keep_cover_for_row(saved: str, row_uuid: str | None) -> str:
    """Name the cover an import just saved after its master.db row; returns its path.

    Without that name the cover is gone after a restart (`saved_row_cover`). Only a file
    of this import is renamed: one outside `COVERS_DIR`, or one that already belongs to a
    row, comes back unchanged, like a cover that could not be renamed.
    """
    uuid = (row_uuid or "").strip().lower()
    if not saved:
        return saved
    source = Path(saved)
    if source.parent != COVERS_DIR.resolve() or _ROW_COVER.fullmatch(source.name):
        return saved
    if not _ROW_UUID.fullmatch(uuid):
        logger.warning("[artwork] row uuid %r unusable, cover lasts until a restart", row_uuid)
        return saved
    target = source.with_name(f"row-{uuid}.jpg")
    try:
        source.replace(target)
    except OSError as exc:
        logger.warning("[artwork] cover of row %s lasts until a restart: %s", uuid, exc)
        return saved
    return str(target)


def saved_row_covers() -> dict[str, str]:
    """Row uuid -> cover saved by an import, from one look at `COVERS_DIR`.

    No picture is opened here (5000 opens took seconds, the whole track load 0.06 s):
    empty files are left out, a broken one is refused by `resolve_artwork_path`. Covers
    of imports before this naming (`<file name>_<second>.jpg`) fit no row for certain
    and are left out too; they stay on disk.
    """
    covers: dict[str, str] = {}
    try:
        with os.scandir(COVERS_DIR.resolve()) as entries:
            for entry in entries:
                match = _ROW_COVER.fullmatch(entry.name)
                if match and entry.is_file() and entry.stat().st_size:
                    covers[match.group(1)] = entry.path
    except OSError as exc:  # no import yet, or the folder is not readable
        logger.debug("[artwork] covers folder not listed: %s", exc)
    return covers


def saved_row_cover(covers: dict[str, str], row_uuid: str | None) -> str:
    """The cover in `covers` that belongs to this row, "" when there is none."""
    return covers.get((row_uuid or "").strip().lower(), "")
