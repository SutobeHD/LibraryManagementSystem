"""
audio_tags — write metadata back to the source audio file.

Until now metadata edits (title, artist, comment, rating, genre, …) lived only
in the Rekordbox database / XML library. This module mirrors the changes onto
disk so the file's own ID3 / Vorbis / MP4 tags match — useful for portability
to other DJ apps, media players, and DJ pools.

Format coverage:
  * MP3            — ID3v2.4 (TIT2/TPE1/TALB/TCON/COMM, POPM rating, APIC)
  * FLAC           — Vorbis comments + Picture block
  * M4A / MP4 / AAC— iTunes-style atoms (©nam/©ART/©alb/©gen + covr)
  * OGG / OPUS     — Vorbis comments
  * AIFF / WAV     — ID3 chunk (mutagen.aiff / mutagen.wave)

Failures are non-fatal: if a file is locked, missing, or in an unsupported
format the function logs and returns False; the DB write still stands.

Every write goes through ``app/tag_backups.py``: the first write to a file keeps an
exact copy of it in the backup store, and the writer edits a temp copy that is
``os.replace``d over the original, so a crash mid-save never leaves a damaged file.
"""

from __future__ import annotations

import contextlib
import logging
import os
import threading
from collections.abc import Iterable
from pathlib import Path
from types import TracebackType
from typing import Any

import mutagen

from app import tag_backups
from app.library_artwork import is_image_data

logger = logging.getLogger("AUDIO_TAGS")

# Map app-level field names → format-agnostic keys we know how to write.
# The "rating" channel is special (POPM in ID3, "rating" Vorbis tag).
_FIELD_ALIASES = {
    "Title": "title",
    "Name": "title",
    "title": "title",
    "Artist": "artist",
    "ArtistName": "artist",
    "artist": "artist",
    "Album": "album",
    "album": "album",
    "Genre": "genre",
    "genre": "genre",
    "Comment": "comment",
    "Comments": "comment",
    "comment": "comment",
    "Rating": "rating",
    "rating": "rating",  # 0-5 stars in our DB
    "Year": "year",
    "year": "year",
    "Bpm": "bpm",
    "BPM": "bpm",
    "bpm": "bpm",
    "Key": "key",
    "key": "key",
}


def _normalize_fields(updates: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in (updates or {}).items():
        if v is None:
            continue
        canonical = _FIELD_ALIASES.get(k)
        if canonical:
            out[canonical] = v
    return out


def tag_fields(updates: dict[str, Any]) -> dict[str, Any]:
    """The part of a library update the file's tags store (``ColorID`` is not one)."""
    return _normalize_fields(updates)


# One lock per audio file: mutagen rewrites the whole tag block, so two writes must
# never interleave on it. Re-entrant, because the edit routes hold it from their
# master.db write through ``write_tags``. Grows with the files written, bounded by
# the library.
_file_locks: dict[str, Any] = {}
_file_locks_guard = threading.Lock()


def _file_key(path: str | Path) -> str:
    try:
        resolved = str(Path(path).resolve())
    except (OSError, RuntimeError):
        resolved = os.path.abspath(path)
    return os.path.normcase(resolved)


def _file_lock(key: str) -> Any:
    with _file_locks_guard:
        lock = _file_locks.get(key)
        if lock is None:
            lock = _file_locks[key] = threading.RLock()
        return lock


class FileWriteLocks:
    """Context manager holding the tag-write lock of every file in ``paths``.

    Keys are resolved at construction, so a caller can build it before taking another
    lock and enter it inside that lock. Acquired in sorted order, so two holders
    never deadlock.
    """

    def __init__(self, paths: Iterable[str | Path]) -> None:
        keys = sorted({_file_key(p) for p in paths if p})
        self._locks = [_file_lock(k) for k in keys]

    def __enter__(self) -> FileWriteLocks:
        taken: list[Any] = []
        try:
            for lock in self._locks:
                lock.acquire()
                taken.append(lock)
        except BaseException:
            for lock in reversed(taken):
                lock.release()
            raise
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        for lock in reversed(self._locks):
            lock.release()


def _rating_to_popm(stars: int) -> int:
    """Convert 0-5 star rating to ID3 POPM 0-255 byte (Windows Media scale)."""
    try:
        s = int(stars)
    except (TypeError, ValueError):
        return 0
    s = max(0, min(5, s))
    return {0: 0, 1: 1, 2: 64, 3: 128, 4: 196, 5: 255}[s]


_MP4_KEY_ATOM = "----:com.apple.iTunes:initialkey"


def _artwork_mime(artwork: bytes) -> str:
    """MIME type for the cover frame, from the image's own first bytes."""
    return "image/png" if artwork.startswith(b"\x89PNG\r\n\x1a\n") else "image/jpeg"


def _write_mp3(path: Path, fields: dict[str, Any], artwork: bytes | None, suffix: str) -> bool:
    from mutagen.id3 import (
        APIC,
        COMM,
        ID3,
        POPM,
        TALB,
        TBPM,
        TCON,
        TIT2,
        TKEY,
        TPE1,
        TYER,
        ID3NoHeaderError,
    )

    try:
        try:
            tags = ID3(str(path))
        except ID3NoHeaderError:
            tags = ID3()

        if "title" in fields:
            tags.delall("TIT2")
            tags.add(TIT2(encoding=3, text=str(fields["title"])))
        if "artist" in fields:
            tags.delall("TPE1")
            tags.add(TPE1(encoding=3, text=str(fields["artist"])))
        if "album" in fields:
            tags.delall("TALB")
            tags.add(TALB(encoding=3, text=str(fields["album"])))
        if "genre" in fields:
            tags.delall("TCON")
            tags.add(TCON(encoding=3, text=str(fields["genre"])))
        if "year" in fields:
            tags.delall("TYER")
            tags.add(TYER(encoding=3, text=str(fields["year"])))
        if "bpm" in fields:
            tags.delall("TBPM")
            tags.add(TBPM(encoding=3, text=str(fields["bpm"])))
        if "key" in fields:
            tags.delall("TKEY")
            tags.add(TKEY(encoding=3, text=str(fields["key"])))
        if "comment" in fields:
            tags.delall("COMM")
            tags.add(COMM(encoding=3, lang="eng", desc="", text=str(fields["comment"])))
        if "rating" in fields:
            tags.delall("POPM")
            tags.add(
                POPM(email="rating@rb-editor", rating=_rating_to_popm(fields["rating"]), count=0)
            )
        if artwork:
            tags.delall("APIC")
            tags.add(
                APIC(encoding=3, mime=_artwork_mime(artwork), type=3, desc="Cover", data=artwork)
            )

        tags.save(str(path), v2_version=4)
        return True
    except Exception as exc:
        logger.warning("MP3 tag write failed for %s: %s", path, exc)
        return False


def _write_flac(path: Path, fields: dict[str, Any], artwork: bytes | None, suffix: str) -> bool:
    from mutagen.flac import FLAC, Picture

    try:
        f = FLAC(str(path))
        for src, dst in (
            ("title", "title"),
            ("artist", "artist"),
            ("album", "album"),
            ("genre", "genre"),
            ("year", "date"),
            ("bpm", "bpm"),
            ("key", "initialkey"),
            ("comment", "comment"),
        ):
            if src in fields:
                f[dst] = str(fields[src])
        if "rating" in fields:
            # FMPS-style rating: 0.0–1.0 float, 5 stars = 1.0
            try:
                stars = max(0, min(5, int(fields["rating"])))
                f["rating"] = str(stars / 5.0)
            except (TypeError, ValueError):
                pass
        if artwork:
            pic = Picture()
            pic.type = 3
            pic.mime = _artwork_mime(artwork)
            pic.desc = "Cover"
            pic.data = artwork
            f.clear_pictures()
            f.add_picture(pic)
        f.save()
        return True
    except Exception as exc:
        logger.warning("FLAC tag write failed for %s: %s", path, exc)
        return False


def _write_mp4(path: Path, fields: dict[str, Any], artwork: bytes | None, suffix: str) -> bool:
    from mutagen.mp4 import MP4, MP4Cover

    try:
        m = MP4(str(path))
        atom_map = {
            "title": "\xa9nam",
            "artist": "\xa9ART",
            "album": "\xa9alb",
            "genre": "\xa9gen",
            "year": "\xa9day",
            "comment": "\xa9cmt",
        }
        for src, atom in atom_map.items():
            if src in fields:
                m[atom] = [str(fields[src])]
        if "bpm" in fields:
            with contextlib.suppress(TypeError, ValueError):
                m["tmpo"] = [round(float(fields["bpm"]))]
        if "key" in fields:
            # Freeform names are case-sensitive in mutagen: drop every spelling, or a
            # reader could still find the old key beside the new one.
            for name in [k for k in (m.tags or {}) if k.lower() == _MP4_KEY_ATOM.lower()]:
                del m[name]
            key = str(fields["key"]).strip()
            if key:
                m[_MP4_KEY_ATOM] = [key.encode("utf-8")]
        if "rating" in fields:
            # MP4 uses 0-100 in iTunes "rate" atom (custom freeform).
            try:
                stars = max(0, min(5, int(fields["rating"])))
                m["----:com.apple.iTunes:RATING"] = [str(stars * 20).encode()]
            except (TypeError, ValueError):
                pass
        if artwork:
            png = _artwork_mime(artwork) == "image/png"
            imageformat = MP4Cover.FORMAT_PNG if png else MP4Cover.FORMAT_JPEG
            m["covr"] = [MP4Cover(artwork, imageformat=imageformat)]
        m.save()
        return True
    except Exception as exc:
        logger.warning("MP4 tag write failed for %s: %s", path, exc)
        return False


def _write_ogg(path: Path, fields: dict[str, Any], artwork: bytes | None, suffix: str) -> bool:
    """Covers .ogg (Vorbis) and .opus (OggOpus). Artwork in Ogg is rare; skipped.

    ``suffix`` is the real file's: ``path`` is the temp copy the write lands in.
    """
    try:
        if suffix == ".opus":
            from mutagen.oggopus import OggOpus as Ogg
        else:
            from mutagen.oggvorbis import OggVorbis as Ogg
        f = Ogg(str(path))
        for src, dst in (
            ("title", "title"),
            ("artist", "artist"),
            ("album", "album"),
            ("genre", "genre"),
            ("year", "date"),
            ("bpm", "bpm"),
            ("key", "initialkey"),
            ("comment", "comment"),
        ):
            if src in fields:
                f[dst] = str(fields[src])
        f.save()
        return True
    except Exception as exc:
        logger.warning("OGG/OPUS tag write failed for %s: %s", path, exc)
        return False


def _write_aiff_wav(path: Path, fields: dict[str, Any], artwork: bytes | None, suffix: str) -> bool:
    """AIFF and WAV both store an ID3 chunk; mutagen has dedicated wrappers.

    ``suffix`` is the real file's: ``path`` is the temp copy the write lands in.
    """
    try:
        if suffix == ".wav":
            from mutagen.wave import WAVE as Container
        else:  # .aiff / .aif
            from mutagen.aiff import AIFF as Container
        c = Container(str(path))
        if c.tags is None:
            c.add_tags()
        from mutagen.id3 import (
            APIC,
            COMM,
            POPM,
            TALB,
            TBPM,
            TCON,
            TIT2,
            TKEY,
            TPE1,
            TYER,
        )

        tags = c.tags
        if tags is None:
            # add_tags() above is documented to create the chunk; if it silently
            # did not, every tags.add() below would raise AttributeError one
            # line at a time. Fail once, with the path.
            raise RuntimeError(f"mutagen add_tags() produced no ID3 chunk for {path}")
        if "title" in fields:
            tags.delall("TIT2")
            tags.add(TIT2(encoding=3, text=str(fields["title"])))
        if "artist" in fields:
            tags.delall("TPE1")
            tags.add(TPE1(encoding=3, text=str(fields["artist"])))
        if "album" in fields:
            tags.delall("TALB")
            tags.add(TALB(encoding=3, text=str(fields["album"])))
        if "genre" in fields:
            tags.delall("TCON")
            tags.add(TCON(encoding=3, text=str(fields["genre"])))
        if "year" in fields:
            tags.delall("TYER")
            tags.add(TYER(encoding=3, text=str(fields["year"])))
        if "bpm" in fields:
            tags.delall("TBPM")
            tags.add(TBPM(encoding=3, text=str(fields["bpm"])))
        if "key" in fields:
            tags.delall("TKEY")
            tags.add(TKEY(encoding=3, text=str(fields["key"])))
        if "comment" in fields:
            tags.delall("COMM")
            tags.add(COMM(encoding=3, lang="eng", desc="", text=str(fields["comment"])))
        if "rating" in fields:
            tags.delall("POPM")
            tags.add(
                POPM(email="rating@rb-editor", rating=_rating_to_popm(fields["rating"]), count=0)
            )
        if artwork:
            tags.delall("APIC")
            tags.add(
                APIC(encoding=3, mime=_artwork_mime(artwork), type=3, desc="Cover", data=artwork)
            )
        c.save()
        return True
    except Exception as exc:
        logger.warning("AIFF/WAV tag write failed for %s: %s", path, exc)
        return False


_DISPATCH = {
    ".mp3": _write_mp3,
    ".flac": _write_flac,
    ".m4a": _write_mp4,
    ".mp4": _write_mp4,
    ".aac": _write_mp4,
    ".alac": _write_mp4,
    ".ogg": _write_ogg,
    ".opus": _write_ogg,
    ".aiff": _write_aiff_wav,
    ".aif": _write_aiff_wav,
    ".wav": _write_aiff_wav,
}


def write_tags(
    path: str | Path,
    updates: dict[str, Any],
    artwork: bytes | None = None,
    *,
    backup: bool = True,
) -> bool:
    """
    Mirror updates into the audio file's native tag format.

    Returns True on success, False on any failure (the DB write should still
    proceed regardless — file write-back is best-effort). On False the file is
    byte-identical to before: the writer only ever edits a temp copy.

    ``backup`` (default on) keeps an exact copy of the file in the tag-write backup
    store before the first write to it; no copy, no write. Pass False only for a
    file the app produced itself moments ago (a fresh download).
    """
    if not updates and not artwork:
        return True
    p = Path(path)
    if not p.is_file():
        logger.info("Skipping tag write — file not found: %s", path)
        return False
    handler = _DISPATCH.get(p.suffix.lower())
    if handler is None:
        logger.info("Skipping tag write — unsupported format: %s", p.suffix)
        return False
    fields = _normalize_fields(updates)
    if not fields and not artwork:
        return True
    try:
        with _file_lock(_file_key(p)):
            return _write_file(p, handler, fields, artwork, backup)
    except PermissionError as exc:
        # Common on Windows when Rekordbox or another player holds the file.
        logger.warning("Tag write blocked (file in use): %s — %s", path, exc)
        return False
    except Exception as exc:
        logger.error("Tag write crashed for %s: %s", path, exc, exc_info=True)
        return False


def _write_file(
    p: Path,
    handler: Any,
    fields: dict[str, Any],
    artwork: bytes | None,
    backup: bool,
) -> bool:
    """Backup (first write only), then the handler on a temp copy swapped in atomically."""
    if not os.access(p, os.W_OK):
        logger.warning("op=tag_write status=read_only ext=%s", p.suffix.lower())
        return False
    entry = None
    if backup:
        try:
            entry = tag_backups.ensure_backup(p)
        except OSError as exc:
            logger.warning(
                "op=tag_backup status=failed ext=%s err=%s — tags not written",
                p.suffix.lower(),
                exc.strerror or type(exc).__name__,
            )
            return False
    suffix = p.suffix.lower()
    ok = tag_backups.atomic_rewrite(p, lambda tmp: handler(tmp, fields, artwork, suffix))
    if ok and entry is not None:
        try:
            tag_backups.record_written(entry, p)
        except OSError as exc:
            # The write landed and the copy is intact; only the "this was us" marker is
            # missing, so the next write takes one extra copy. Not a failed write.
            logger.warning("op=tag_backup_mark key=%s err=%s", entry.key, exc.strerror)
    return ok


def read_artwork(path: str | Path) -> bytes | None:
    """The first embedded cover of an audio file, or None.

    One reader for every container ``write_tags`` writes a cover into: ID3 APIC (MP3,
    and the ID3 chunk of AIFF / WAV, which ``mutagen.id3.ID3()`` alone cannot open),
    FLAC pictures, MP4 ``covr``. Never raises.
    """
    try:
        f = mutagen.File(str(path))
    except Exception as exc:  # mutagen raises many types on broken or foreign files
        logger.debug("op=read_artwork err=%s", type(exc).__name__)
        return None
    if f is None:
        return None
    pictures = getattr(f, "pictures", None)
    if pictures:
        return bytes(pictures[0].data)
    tags = f.tags
    if tags is None:
        return None
    if hasattr(tags, "getall"):
        for frame in tags.getall("APIC"):
            if frame.data:
                return bytes(frame.data)
        return None
    covers = tags.get("covr") if hasattr(tags, "get") else None
    if covers:
        return bytes(covers[0])
    return None


def load_artwork(image_path: str | Path) -> bytes | None:
    """Read an artwork file from disk into bytes, or None on any failure."""
    if not image_path:
        return None
    p = Path(image_path)
    if not p.is_file():
        return None
    try:
        data = p.read_bytes()
    except Exception as exc:
        logger.warning("Could not load artwork %s: %s", image_path, exc)
        return None
    if not is_image_data(data):  # would replace the good cover inside the audio file
        logger.warning("Artwork %s is not an image", image_path)
        return None
    return data


# Tag-key candidates per format. Mutagen's auto-detected `File` exposes raw
# tag containers, so we probe each format's canonical keys in priority order.
# This is deliberate (not a workaround): older M4A and legacy ID3v1 files use
# different atoms / frame ids than the modern spec, and the only reliable read
# strategy is "try each known key, take the first hit". The lists below are the
# canonical-first / legacy-last fallback chains.
_READ_KEYS = {
    "title": ["TIT2", "title", "\xa9nam", "Title", "TITLE"],
    "artist": ["TPE1", "artist", "\xa9ART", "Artist", "ARTIST", "TPE2", "Author"],
    "album": ["TALB", "album", "\xa9alb", "Album", "ALBUM", "WM/AlbumTitle"],
    "albumartist": ["TPE2", "albumartist", "aART", "AlbumArtist", "WM/AlbumArtist"],
    "genre": ["TCON", "genre", "\xa9gen", "Genre", "GENRE", "WM/Genre"],
    "year": ["TDRC", "TYER", "date", "\xa9day", "Year", "YEAR", "DATE", "WM/Year"],
    "comment": ["COMM::eng", "COMM", "comment", "\xa9cmt", "Comment", "COMMENT"],
    "bpm": ["TBPM", "bpm", "tmpo", "BPM", "WM/BeatsPerMinute"],
    "key": [
        "TKEY",
        "initialkey",
        _MP4_KEY_ATOM,
        "Key",
        "INITIALKEY",
        "WM/InitialKey",
    ],
    "isrc": ["TSRC", "isrc", "----:com.apple.iTunes:ISRC", "ISRC", "WM/ISRC"],
}


def _coerce_tag_value(raw) -> str:
    """Reduce mutagen's various return types (Frame, list, MP4FreeForm) to a clean str."""
    if raw is None:
        return ""
    # mutagen ID3 frames have a `.text` attribute (TIT2, TPE1, …) or are
    # already iterable (COMM). MP4 atoms come back as a list.
    text = getattr(raw, "text", raw)
    if isinstance(text, list):
        if not text:
            return ""
        text = text[0]
    if isinstance(text, bytes):
        try:
            text = text.decode("utf-8", errors="ignore")
        except Exception:
            return ""
    return str(text).strip()


def _parse_filename(stem: str) -> dict[str, str]:
    """Fallback parser for "Artist - Title" patterns common in DJ pools.

    Splits on the first " - " (en-dash and em-dash also accepted). Returns
    `{"artist": "...", "title": "..."}` or `{"title": stem}` if no separator.
    """
    import re

    parts = re.split(r"\s+[-–—]\s+", stem, maxsplit=1)
    if len(parts) == 2 and parts[0].strip() and parts[1].strip():
        return {"artist": parts[0].strip(), "title": parts[1].strip()}
    return {"title": stem.strip()}


def read_tags(path: str | Path) -> dict[str, str]:
    """Read metadata tags from any supported audio file.

    Strategy:
      1. mutagen.File() auto-detects the format
      2. Probe each canonical key list per logical field
      3. If artist/title missing, fall back to filename "Artist - Title" parsing

    Returns a dict with possibly-empty string values: title, artist, album,
    albumartist, genre, year, comment, bpm, key, isrc. Never raises.
    """
    p = Path(path)
    out: dict[str, str] = {k: "" for k in _READ_KEYS}

    try:
        audio = mutagen.File(str(p))
    except Exception as exc:
        logger.debug("mutagen.File failed for %s: %s", p, exc)
        audio = None

    if audio is not None:
        tags = getattr(audio, "tags", None) or audio
        for field, candidates in _READ_KEYS.items():
            for key in candidates:
                try:
                    if key in tags:
                        val = _coerce_tag_value(tags[key])
                        if val:
                            out[field] = val
                            break
                except Exception:
                    continue

    # Filename fallback — only fills missing fields, never overwrites real tags
    if not out["artist"] or not out["title"]:
        parsed = _parse_filename(p.stem)
        if not out["artist"] and "artist" in parsed:
            out["artist"] = parsed["artist"]
        if not out["title"]:
            out["title"] = parsed.get("title", p.stem)

    # Year normalisation: trim "2024-01-15" → "2024"
    if out["year"] and len(out["year"]) >= 4:
        out["year"] = out["year"][:4]

    return out
