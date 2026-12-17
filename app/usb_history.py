"""Play history a player recorded on a stick, kept across a re-sync.

Players record what they played on the stick itself. OneLibrary players
(CDJ-3000X, OPUS-QUAD, XDJ-AZ) write exportLibrary.db: one `history` row per
list or folder (`history_id`, `sequenceNo`, `name`, `attribute` 0 list /
1 folder, `history_id_parent` 0 = top level) and one `history_content` row per
play (`history_id`, `content_id`, `sequenceNo`; no primary key, a track played
twice is two rows). Device-Library players (CDJ-3000, CDJ-2000NXS2) write
export.pdb tables 11/12 instead.

Every sync used to rebuild exportLibrary.db from the template, so the history
was gone afterwards. rbox 0.1.7 cannot write it back: `create_history` fails on
every call ("Invalid parent ID: 0") and `NewHistory` has no Python constructor.
The rows only survive if the stick's own file stays. So when it holds plays of
tracks that stay on the stick, the sync builds on that file instead of the
template: every track keeps the content row that already holds its file
(`plan_slots` - the plays keep pointing at the right track and are never
rewritten, and player data on that row such as the play count stays with its
track), the plays of tracks that leave are deleted and counted (`drop_entries`),
and the playlists go so the sync can write them again (`clear_playlists`).

rbox 0.1.7 quirks this module works around (measured on a template copy):
- `delete_history_content` deletes the rows, then always raises "column index
  out of range" (also when nothing matched): the result is read back instead.
- `delete_content` of a row with plays deletes it and its plays, then raises
  the same error and skips the rest of its cascade (myTag links): the plays
  are therefore removed before the content rows go.

export.pdb history is not carried: there is no verified page layout for
tables 11/12 in the writer (registry todo, usb-onelibrary-export).
"""

from __future__ import annotations

import gc
import logging
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

try:
    import rbox
except Exception:  # rbox missing / broken wheel: the template path never calls in here
    rbox = None


def _rbox_failure(exc: BaseException) -> bool:
    """rbox raises OneLibraryError, and pyo3's PanicException (a BaseException) on a panic.

    A stick DB is foreign input: a panic while reading it must fall back to the
    template rebuild like any other unreadable file, or the stick can never be
    synced again.
    """
    return isinstance(exc, Exception) or type(exc).__name__ == "PanicException"


def path_key(path: str) -> str:
    """Compare key for a stick path: one spelling per file on FAT32 / exFAT.

    Both file systems ignore case, and a name read back from the stick may be
    in another Unicode normal form than the one the library hands out.
    """
    return unicodedata.normalize("NFC", (path or "").replace("\\", "/")).casefold()


@dataclass(frozen=True)
class HistoryEntry:
    """One play: list and content row it points at."""

    history_id: int
    content_id: int


@dataclass
class StickHistory:
    """What the stick's exportLibrary.db held before the sync touched it."""

    lists: int
    entries: list[HistoryEntry]
    #: every content row of the stick DB: id -> (USB path, file size)
    rows: dict[int, tuple[str, int]]


@dataclass
class SlotPlan:
    """Content row per track on a kept stick DB.

    `ordered[i]` is the row id track i keeps (None: it needs a new row),
    `stale` the rows no track keeps - their tracks left the stick.
    """

    ordered: list[int | None]
    stale: list[int]
    kept: set[int]


def read_stick_history(db_path: Path) -> StickHistory | None:
    """History lists, plays and content rows of the stick DB, or None.

    None when there is nothing to keep: no file, no play recorded, or a file
    rbox cannot read (then the template rebuild replaces it, as before).
    Opens and releases its own handle: the caller may replace the file next.
    """
    if rbox is None or not Path(db_path).is_file():
        return None
    try:
        db = rbox.OneLibrary(str(db_path))
    except BaseException as exc:
        if not _rbox_failure(exc):
            raise
        logger.warning("[USB-history] stick DB unreadable, history not kept: %s", exc)
        return None
    try:
        lists = db.get_histories()
        entries = [
            HistoryEntry(int(h.id), int(c.id))
            for h in lists
            for c in db.get_history_contents(int(h.id))
        ]
        if not entries:
            return None
        rows = {int(c.id): (str(c.path or ""), int(c.file_size or 0)) for c in db.get_contents()}
        return StickHistory(lists=len(lists), entries=entries, rows=rows)
    except BaseException as exc:
        if not _rbox_failure(exc):
            raise
        logger.warning("[USB-history] stick history unreadable, not kept: %s", exc)
        return None
    finally:
        # The only reference: dropping it here closes the file before the caller
        # replaces it (Windows keeps an open SQLite file locked).
        del db
        gc.collect()


def plan_slots(rows: dict[int, tuple[str, int]], wanted: list[tuple[str, int] | None]) -> SlotPlan:
    """Give each track the stick row that already holds its file.

    `wanted[i]` is `(USB path, source file size)` for track i, None when it gets
    no file on the stick. A row matches by path first. A track whose path
    changed (artist renamed: the relocation pass moves the file) takes a row
    left over with the same file name and byte size - the test that pass uses
    to call it the same file. A path held by several rows hands them out lowest
    id first. Rows no track takes are `stale`. A track without a row of its own
    gets None, never a stale row: that row's player data (plays, play count,
    saved cues) belongs to the track that left.
    """
    by_path: dict[str, list[int]] = {}
    for cid in sorted(rows):
        key = path_key(rows[cid][0])
        if key:
            by_path.setdefault(key, []).append(cid)
    ordered: list[int | None] = []
    for want in wanted:
        ids = by_path.get(path_key(want[0])) if want else None
        ordered.append(ids.pop(0) if ids else None)

    taken = {cid for cid in ordered if cid is not None}
    by_file: dict[tuple[str, int], list[int]] = {}
    for cid in sorted(rows):
        path, size = rows[cid]
        if cid not in taken and path and size > 0:
            by_file.setdefault((path_key(path).rsplit("/", 1)[-1], size), []).append(cid)
    for i, want in enumerate(wanted):
        if ordered[i] is None and want and want[1] > 0:
            ids = by_file.get((path_key(want[0]).rsplit("/", 1)[-1], want[1]))
            if ids:
                ordered[i] = ids.pop(0)

    kept = {cid for cid in ordered if cid is not None}
    stale = [cid for cid in sorted(rows) if cid not in kept]
    return SlotPlan(ordered=ordered, stale=stale, kept=kept)


def carried(history: StickHistory, kept: set[int]) -> int:
    """Plays whose content row a track keeps."""
    return sum(1 for e in history.entries if e.content_id in kept)


def clear_playlists(db_path: Path) -> bool:
    """Delete every playlist of the stick DB so the sync can write them anew.

    Children before parents; rbox removes each playlist's track links with it.
    True only when the read-back finds no playlist and no link left - a link
    left behind would land in the new playlist that gets its id.
    Opens and releases its own handle.
    """
    if rbox is None:
        return False
    try:
        db = rbox.OneLibrary(str(db_path))
    except BaseException as exc:
        if not _rbox_failure(exc):
            raise
        logger.warning("[USB-history] stick DB not reopened for playlists: %s", exc)
        return False
    try:
        parent = {int(p.id): int(p.parent_id or 0) for p in db.get_playlists()}

        def depth(pid: int) -> int:
            seen: set[int] = set()
            while parent.get(pid, 0) and pid not in seen:
                seen.add(pid)
                pid = parent[pid]
            return len(seen)

        ids = sorted(parent, key=depth, reverse=True)
        for pid in ids:
            try:
                db.delete_playlist(pid)
            except Exception as exc:  # rbox OneLibraryError: gone with its folder already
                logger.debug("[USB-history] playlist %d not deleted: %s", pid, exc)
        if db.get_playlists():
            logger.warning("[USB-history] stick playlists could not all be deleted")
            return False
        if any(db.get_playlist_contents(pid) for pid in ids):
            logger.warning("[USB-history] playlist links left on the stick")
            return False
        return True
    except BaseException as exc:
        if not _rbox_failure(exc):
            raise
        logger.warning("[USB-history] stick playlists not cleared: %s", exc)
        return False
    finally:
        del db
        gc.collect()


def drop_entries(db: Any, history: StickHistory, kept: set[int]) -> dict[str, int]:
    """Delete the plays of tracks that leave the stick; return the counts.

    Runs before those content rows are deleted: rbox's `delete_content` stops
    its cascade on the first play it meets (module docstring), and it would
    take the plays with it anyway. `db` is the sync's open rbox handle.
    """
    gone = [e for e in history.entries if e.content_id not in kept]
    for hid, cid in sorted({(e.history_id, e.content_id) for e in gone}):
        try:
            db.delete_history_content(hid, cid)
        except Exception as exc:  # rbox 0.1.7 raises after deleting; read it back
            logger.debug("[USB-history] delete_history_content(%d, %d): %s", hid, cid, exc)
        try:
            left = any(int(c.id) == cid for c in db.get_history_contents(hid))
        except Exception as exc:  # rbox OneLibraryError
            logger.warning("[USB-history] list %d not read back: %s", hid, exc)
            continue
        if left:
            logger.warning(
                "[USB-history] plays of content %d still in list %d; "
                "deleting the content row removes them",
                cid,
                hid,
            )
    counts = {
        "lists": history.lists,
        "kept": len(history.entries) - len(gone),
        "dropped": len(gone),
        "lost": 0,
    }
    logger.info(
        "[USB-history] %d play(s) kept in %d list(s), %d dropped (track left the stick)",
        counts["kept"],
        counts["lists"],
        counts["dropped"],
    )
    return counts
