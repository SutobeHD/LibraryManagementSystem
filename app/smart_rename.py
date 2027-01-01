"""Smart-rename: audio files on disk from a token pattern, library row follows the file.

``POST /api/tools/rename``. Tokens ``%Artist%``, ``%Title%``, ``%BPM%``, ``%Key%``.
``frontend/src/utils/renamePattern.js`` mirrors :func:`build_name` for the preview; keep
both in step (``tests/test_smart_rename.py`` and ``renamePattern.test.js`` share cases).

Measured on a copy of a real library (live mode) the old version renamed 7 of 9 files
and left every master.db row on the old name, reported "success" for each; the preview
said ``[129]`` where the file got ``[128]`` (Python rounds 128.5 to even); a second
collision failed; an empty title produced a file named ``.mp3``.
"""

from __future__ import annotations

import logging
import math
import os
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# Characters Windows refuses in a file name, plus control characters.
_ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = re.compile(r"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$", re.IGNORECASE)
#: Longest full path classic Windows tools (and Rekordbox) open: MAX_PATH 260 - NUL.
MAX_PATH_CHARS = 259
MAX_NAME_CHARS = 255
_MAX_COLLISION_SUFFIX = 999


def _bpm_text(value: Any) -> str:
    """Whole BPM, half rounded up like JS ``Math.round`` (Python's round goes to even)."""
    try:
        bpm = float(value or 0)
    except (TypeError, ValueError):
        bpm = 0.0
    return str(math.floor(bpm + 0.5)) if math.isfinite(bpm) else "0"


def build_name(track: Mapping[str, Any], pattern: str) -> str:
    """File stem for ``track``; "" when nothing usable is left.

    Also "" when the pattern asks for an artist or title the track does not have: the old
    file name may be the only place that holds it.

    A slash in the artist joins two names, so it becomes a hyphen. At the start or end of
    the artist it joins nothing and goes, with the spaces around it. Anywhere else a slash
    is dropped like every other character Windows refuses.
    """
    for field in ("Artist", "Title"):
        value = _ILLEGAL.sub("", str(track.get(field) or ""))
        if f"%{field}%" in pattern and not value.strip():
            return ""
    # \Z, not $: Python's $ also matches before a final line break, JavaScript's does not.
    artist = re.sub(r"^ */[ /]*| */[ /]*\Z", "", str(track.get("Artist") or ""))
    name = (
        pattern.replace("%Artist%", artist.replace("/", "-"))
        .replace("%Title%", str(track.get("Title") or ""))
        .replace("%BPM%", _bpm_text(track.get("BPM")))
        .replace("%Key%", str(track.get("Key") or ""))
    )
    # Windows drops trailing dots and spaces from a name on its own.
    name = _ILLEGAL.sub("", name).strip().rstrip(". ")
    if _RESERVED.match(name):
        name = "_" + name
    return name


def free_target(src: Path, stem: str) -> Path:
    """``src``'s folder + ``stem`` + suffix; ``_1``, ``_2``... while another file has the name."""
    target = src.with_name(stem + src.suffix)
    n = 0
    while _taken(target, src):
        n += 1
        if n > _MAX_COLLISION_SUFFIX:
            raise FileExistsError(f"no free name for {stem}{src.suffix}")
        target = src.with_name(f"{stem}_{n}{src.suffix}")
    return target


def _taken(target: Path, src: Path) -> bool:
    """Another file already has ``target``'s name.

    A name the OS cannot even look up (POSIX ENAMETOOLONG; Windows answers False) is
    not taken; the caller's length check refuses it.
    """
    try:
        return target.exists() and not _same_file(target, src)
    except OSError:
        return False


def _same_file(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def rename_tracks(db: Any, track_ids: Iterable[str], pattern: str) -> dict[str, list[Any]]:
    """Rename each track's file and point its library row at the new name.

    A row the library cannot update gets its file name back. ``success`` items carry
    ``id``, ``from``, ``to`` (the final name, collision suffix included) and ``path`` (the
    row's new file path); ``errors`` are strings that start with the track id.
    """
    results: dict[str, list[Any]] = {"success": [], "errors": []}
    for tid in (str(t) for t in track_ids):
        track = db.get_track_details(tid)
        if not track:
            results["errors"].append(f"{tid}: track not found")
            continue
        stem = build_name(track, pattern)
        if not stem:
            results["errors"].append(
                f"{tid}: no artist or title for the pattern, or an empty file name"
            )
            continue
        src = Path(str(track.get("path") or ""))
        if not src.is_file():
            results["errors"].append(f"{tid}: file not found: {src}")
            continue
        try:
            target = free_target(src, stem)
        except FileExistsError as e:
            results["errors"].append(f"{tid}: {e}")
            continue
        if str(target) == str(src):
            continue  # already named like that (a case-only change still renames)
        if len(target.name) > MAX_NAME_CHARS or len(str(target)) > MAX_PATH_CHARS:
            results["errors"].append(
                f"{tid}: new name too long ({len(target.name)} chars, path {len(str(target))}; "
                f"max {MAX_NAME_CHARS} / {MAX_PATH_CHARS})"
            )
            continue
        try:
            os.rename(src, target)
        except OSError as e:
            results["errors"].append(f"{tid}: {e}")
            continue
        if not db.update_track_path(tid, str(target)):
            try:
                os.rename(target, src)
                results["errors"].append(f"{tid}: library not updated, file name restored")
            except OSError as e:
                logger.error("op=smart_rename rollback failed tid=%s err=%s", tid, e)
                results["errors"].append(
                    f"{tid}: library not updated and the file stays at {target.name}: {e}"
                )
            continue
        # As the library lists it now, so a view that holds the row can take it over.
        path = (db.get_track_details(tid) or {}).get("path") or str(target)
        results["success"].append(
            {"id": tid, "from": src.name, "to": target.name, "path": str(path)}
        )
    logger.info(
        "op=smart_rename renamed=%d errors=%d", len(results["success"]), len(results["errors"])
    )
    return results
