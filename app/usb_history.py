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

A rename moves a track to another stick path, and with the new name in its tags
the file's bytes, often its size, change too: nothing on the stick says any more
that it is the same track. Each sync therefore leaves the stick path per library
track id in `PIONEER/.lms-stick-tracks.json` (`save_stick_tracks`). `tracks` in it are
those of the last sync, `earlier` those of the syncs before whose file is still there:
only for a track whose PC file is out of reach (`load_earlier_tracks`).

rbox 0.1.7 quirks this module works around (measured on a template copy):
- `delete_history_content` deletes the rows, then always raises "column index
  out of range" (also when nothing matched): the result is read back instead.
- `delete_content` of a row with plays deletes it and its plays, then raises
  the same error and skips the rest of its cascade (myTag links): the plays
  are therefore removed before the content rows go.
- `delete_history` gives the lists after it a new `sequenceNo`. A list whose last
  play goes therefore stays on the stick, empty: no history row is rewritten.
- One row with a NULL where rbox expects a value makes every list read of its
  table fail (`get_contents`, `get_histories`). Reading by id still works for the
  others, so the rows are found that way (`_scan_ids`).
- There is no `close()`: the file stays open as long as anything refers to the
  handle. An exception does, through the frames of its traceback, and a kept log
  record keeps the exceptions passed to it. Functions that get a `db` log `str(exc)`.

A stick Rekordbox exported itself is never built on: its library is copied to
`PIONEER/.lms-backup-<n>/` before the sync changes anything (`foreign_library`,
`back_up`). As long as that folder is there, the audio files the stick held at that
moment stay where they are: the paths in the copy still name them (`kept_audio`).

export.pdb history is not carried: there is no verified page layout for
tables 11/12 in the writer (registry todo, usb-onelibrary-export).
"""

from __future__ import annotations

import errno
import gc
import json
import logging
import os
import shutil
import tempfile
import time
import unicodedata
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, NamedTuple

logger = logging.getLogger(__name__)

try:
    import rbox
except Exception:  # rbox missing / broken wheel: the template path never calls in here
    rbox = None


#: Stick path per library track id as the last write of exportLibrary.db left them.
STICK_TRACKS_NAME = ".lms-stick-tracks.json"
_STICK_TRACKS_VERSION = 1

#: Folder in PIONEER/ with the library a stick held before our first sync, plus a number.
BACKUP_PREFIX = ".lms-backup-"
#: In a backup folder: the files that lay in Contents/ then, as paths below Contents/.
AUDIO_LIST_NAME = ".lms-audio.json"
#: Free space that must be left after a backup: the sync writes its databases next.
_BACKUP_RESERVE = 32 * 1024 * 1024
#: Seconds between attempts to rename the finished copy (a virus scanner may hold a file).
_RENAME_WAIT_S = 0.5

#: Ids without a row before a scan by id ends (10,000 reads take 0.04 s).
_ID_GAP = 10_000


class StickDbUnreadable(RuntimeError):
    """rbox cannot read the stick's exportLibrary.db: whether it held plays is unknown."""


class StickDbNotOpened(StickDbUnreadable):
    """rbox could not even open the file. It waits 30 s before it says so."""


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
    in another Unicode normal form than the one the library hands out. Windows
    drops dots and spaces at the end of a name: `N.W.A./` and `N.W.A/` are one folder.
    """
    folded = unicodedata.normalize("NFC", (path or "").replace("\\", "/")).casefold()
    return "/".join(name.rstrip(" .") or name for name in folded.split("/"))


def rooted_key(path: str) -> str:
    """`path_key` of a path below the stick's root, with or without the leading slash."""
    return path_key(path).lstrip("/")


@dataclass(frozen=True)
class HistoryEntry:
    """One play: list and content row it points at."""

    history_id: int
    content_id: int


@dataclass
class StickHistory:
    """What the stick's exportLibrary.db held before the sync touched it."""

    entries: list[HistoryEntry]
    #: every content row of the stick DB: id -> (USB path, file size)
    rows: dict[int, tuple[str, int]]
    #: `masterContentId` of those rows: the PC library rows they were exported from
    master_ids: frozenset[int] = frozenset()

    @property
    def lists(self) -> int:
        """Lists with a play in them; folders and empty lists do not count."""
        return len({e.history_id for e in self.entries})

    @property
    def played(self) -> set[int]:
        """Content rows with at least one play."""
        return {e.content_id for e in self.entries}


@dataclass
class SlotPlan:
    """Content row per track on a kept stick DB.

    `ordered[i]` is the row id track i keeps (None: it needs a new row),
    `stale` the rows no track keeps - their tracks left the stick.
    """

    ordered: list[int | None]
    stale: list[int]
    kept: set[int]


def _scan_ids(get: Callable[[int], Any]) -> tuple[list[int], list[int]]:
    """`(readable, half-empty)` row ids of a table whose list call fails.

    `get` is rbox's by-id read: None for a missing id, "Unexpected null for
    non-null column" for a row with a NULL where rbox expects a value. Any other
    error is not one bad row but a damaged file, and goes to the caller.
    """
    readable: list[int] = []
    half: list[int] = []
    row_id = misses = 0
    while misses < _ID_GAP:
        row_id += 1
        try:
            row = get(row_id)
        except Exception as exc:  # rbox OneLibraryError
            if "unexpected null" not in str(exc).lower():
                raise
            half.append(row_id)
            misses = 0
            continue
        if row is None:
            misses += 1
            continue
        readable.append(row_id)
        misses = 0
    return readable, half


def _history_ids(db: Any) -> list[int]:
    """Ids of all history lists and folders.

    The history columns accept NULL and what a player writes there is not
    verified. The plays of such a list are read by its id like any other.
    """
    try:
        return [int(h.id) for h in db.get_histories()]
    except Exception as exc:  # rbox OneLibraryError
        readable, half = _scan_ids(db.get_history_by_id)
        if not half:  # not an empty column: calling this "no plays" would lose them
            raise
        logger.info("[USB-history] history lists read one by one: %s", str(exc))
        return sorted(readable + half)


def _contents(db: Any) -> list[Any]:
    """All content rows, after removing those a killed sync left half-written.

    `OneLibraryUsbWriter._new_slot` adds a row with empty columns and fills it
    with the next call. A sync that dies in between leaves the row, and no list
    read gets past it. Nobody played it: the caller has read the content row of
    every play before.
    """
    try:
        return list(db.get_contents())
    except Exception as exc:  # rbox OneLibraryError
        logger.info("[USB-history] content rows read one by one: %s", str(exc))
    for cid in _scan_ids(db.get_content_by_id)[1]:
        db.delete_content(cid)
        logger.warning("[USB-history] half-written content row %d removed", cid)
    return list(db.get_contents())


def read_stick_history(db_path: Path) -> StickHistory | None:
    """History lists, plays and content rows of the stick DB, or None.

    None when there is nothing to keep: no file, an empty one, or no play
    recorded. Raises `StickDbUnreadable` when rbox cannot read the file: the
    caller replaces it like one without plays, but has to say so.
    Half-written content rows are removed on the way (`_contents`).
    Opens and releases its own handle: the caller may replace the file next.
    """
    path = Path(db_path)
    if rbox is None or not path.is_file() or not path.stat().st_size:
        return None
    reason = ""
    db = None
    try:
        db = rbox.OneLibrary(str(path))
        entries = [
            HistoryEntry(hid, int(c.id))
            for hid in _history_ids(db)
            for c in db.get_history_contents(hid)
        ]
        if not entries:
            return None
        contents = _contents(db)
        return StickHistory(
            entries=entries,
            rows={int(c.id): (str(c.path or ""), int(c.file_size or 0)) for c in contents},
            master_ids=frozenset(int(c.master_content_id or 0) for c in contents),
        )
    except BaseException as exc:
        if not _rbox_failure(exc):
            raise
        reason = str(exc) or type(exc).__name__
    finally:
        # The only reference: dropping it here closes the file before the caller
        # replaces it (Windows keeps an open SQLite file locked).
        del db
        gc.collect()
    # Outside the handler: a chained exception keeps the frames that hold the handle.
    raise StickDbUnreadable(reason)


def read_cover_images(db_path: Path, keys: Collection[str]) -> dict[str, tuple[int, str]]:
    """Cover of the content rows at `keys` (`path_key`s): key -> (image id, image path).

    Rows without a cover are left out, and so is everything when rbox cannot read
    the file. Opens and releases its own handle, like `read_stick_history`.
    """
    path = Path(db_path)
    if rbox is None or not keys or not path.is_file() or not path.stat().st_size:
        return {}
    covers: dict[str, tuple[int, str]] = {}
    db = None
    try:
        db = rbox.OneLibrary(str(path))
        images = {int(i.id): str(i.path or "") for i in db.get_images()}
        for c in _contents(db):
            key, image_id = path_key(str(c.path or "")), int(c.image_id or 0)
            if key in keys and images.get(image_id):
                covers.setdefault(key, (image_id, images[image_id]))
    except BaseException as exc:
        if not _rbox_failure(exc):
            raise
        logger.warning("[USB-history] covers of the last sync not read: %s", str(exc))
    finally:
        del db
        gc.collect()
    return covers


def _title_and_stem(key: str) -> tuple[str, str]:
    """Title folder and file stem of a `/Contents/<artist>/<title>/<file>` key."""
    path = PurePosixPath(key)
    return path.parent.name, path.stem


def recorded_paths(known: list[str], planned: list[str], *, stable_ids: bool) -> list[str]:
    """`known[i]` where it is the place of track i on the stick, else "".

    `known` holds the paths the last sync recorded per track id, `planned` where the
    tracks go now. Without stable ids (an XML file written by another tool) an id may name
    another song: there the rule of `plan_slots` counts, one of title folder and file name
    is the same and no track belongs to that path now.
    """
    if stable_ids:
        return list(known)
    claimed = {path_key(path) for path in planned}
    out: list[str] = []
    for old, new in zip(known, planned, strict=True):
        key, key_new = path_key(old), path_key(new)
        same = key == key_new
        if not same and key and key_new and key not in claimed:
            before, now = _title_and_stem(key), _title_and_stem(key_new)
            same = before[0] == now[0] or before[1] == now[1]
        out.append(old if same else "")
    return out


def plan_slots(
    rows: dict[int, tuple[str, int]],
    wanted: list[tuple[str, int] | None],
    known: list[str] | None = None,
    stable_ids: bool = False,
    same_file: Callable[[int, int], bool] | None = None,
    played: Collection[int] = (),
) -> SlotPlan:
    """Give each track the stick row that already holds its file.

    `wanted[i]` is `(USB path, PC file size)` for track i: size 0 when its PC
    file cannot be read, None for a track without a file. `known[i]` is the path
    the last sync gave this library track. A track takes the first row it finds:

    1. at `known[i]`. In a library that may come back with new ids
       (`stable_ids` False: an XML file written by another tool) only when the
       artist folder or the file type is all that changed, and no other track
       belongs there now;
    2. at the planned path;
    3. at `known[i]`, when the title or the file name changed, not both;
    4. left over, with the same file name and size, when `same_file(i, row id)`
       finds the same content. Name and size alone also fit two recordings.

    Tracks that share a path get its rows lowest id first; with more rows than
    tracks, the rows with plays (`played`) are the ones that stay. Rows no track
    takes are `stale`. A track without a row of its own gets None, never a stale
    row: that row's player data (plays, play count, saved cues) belongs to the
    track that left.
    """
    free: dict[str, list[int]] = {}
    for cid in sorted(rows):
        key = path_key(rows[cid][0])
        if key:
            free.setdefault(key, []).append(cid)
    planned = [path_key(want[0]) if want else "" for want in wanted]
    claimed = set(planned)
    sure = [""] * len(wanted)
    likely = [""] * len(wanted)
    for i, path in enumerate(known or []):
        key = path_key(path)
        if stable_ids or key == planned[i]:
            sure[i] = key
        elif planned[i] and key not in claimed:
            old, new = _title_and_stem(key), _title_and_stem(planned[i])
            if old == new:
                sure[i] = key
            elif old[0] == new[0] or old[1] == new[1]:
                likely[i] = key

    ordered: list[int | None] = [None] * len(wanted)

    def played_first(cid: int) -> tuple[bool, int]:
        return cid not in played, cid

    for keys in (sure, planned, likely):
        asking: dict[str, list[int]] = {}
        for i, key in enumerate(keys):
            if ordered[i] is None and free.get(key):
                asking.setdefault(key, []).append(i)
        for key, tracks in asking.items():
            stay = sorted(sorted(free[key], key=played_first)[: len(tracks)])
            for i, cid in zip(tracks, stay, strict=False):
                ordered[i] = cid
                free[key].remove(cid)

    by_file: dict[tuple[str, int], list[int]] = {}
    for key, ids in free.items():
        for cid in ids:
            by_file.setdefault((PurePosixPath(key).name, rows[cid][1]), []).append(cid)
    for i, want in enumerate(wanted):
        if same_file is None or ordered[i] is not None or not want or want[1] <= 0:
            continue
        left = by_file.get((PurePosixPath(planned[i]).name, want[1]), [])
        for cid in sorted(left, key=played_first):
            if same_file(i, cid):
                ordered[i] = cid
                left.remove(cid)
                break

    kept = {cid for cid in ordered if cid is not None}
    stale = [cid for cid in sorted(rows) if cid not in kept]
    return SlotPlan(ordered=ordered, stale=stale, kept=kept)


def set_aside(db_path: Path, folder: Path) -> str:
    """Move the stick DB to `folder` before the template replaces it; the new name, or "".

    For plays the sync cannot carry over: the file stays on the stick, so they
    are not lost for good. "" when the move failed (the rebuild then replaces it).
    """
    n = 1
    while (target := Path(folder) / f".lms-exportLibrary-old-{n}.db").exists():
        n += 1
    try:
        os.rename(db_path, target)
        # A -wal with frames belongs to the file: without it they would be missing there.
        wal = Path(f"{db_path}-wal")
        if wal.exists() and wal.stat().st_size:
            os.rename(wal, f"{target}-wal")
    except OSError as exc:
        logger.warning("[USB-history] %s not set aside: %s", Path(db_path).name, exc)
    return target.name if target.exists() else ""


class StickOrigin(NamedTuple):
    """Who wrote the library on a stick, and why rbox could not read it ("" when it did)."""

    foreign: bool
    unreadable: str = ""


def _anlz_path(content_id: int) -> str:
    """Folder our writer gives a content row, as the row stores it."""
    bucket, inner = anlz_bucket(content_id)
    return f"/PIONEER/USBANLZ/{bucket}/{inner}/"


def anlz_bucket(content_id: int) -> tuple[str, str]:
    """`(P<id // 256 hex>, <id hex>)`: our folders below PIONEER/USBANLZ/."""
    cid = max(int(content_id), 0)
    return f"P{cid // 256:03X}", f"{cid:08X}"


def _origin_rows(db_path: Path) -> list[tuple[int, int, str]]:
    """`(id, master_content_id, analysis path)` of every content row.

    Read from a throw-away copy on the PC: opening the file itself would already
    change it, SQLite moves the -wal into it. Raises `StickDbUnreadable` when rbox
    cannot read the rows, OSError when the file cannot be copied.
    """
    reason = ""
    with tempfile.TemporaryDirectory(prefix="lms-stick-", ignore_cleanup_errors=True) as tmp:
        copy = Path(tmp) / db_path.name
        for ext in ("", "-wal"):
            part = Path(f"{db_path}{ext}")
            if part.exists():
                shutil.copyfile(part, f"{copy}{ext}")
        db = None
        try:
            db = rbox.OneLibrary(str(copy))
            try:
                rows = list(db.get_contents())
            except Exception as exc:  # rbox OneLibraryError: one row with a NULL is enough
                rows = [db.get_content_by_id(cid) for cid in _scan_ids(db.get_content_by_id)[0]]
                if not rows:
                    reason = str(exc) or type(exc).__name__
            if not reason:
                return [
                    (int(r.id), int(r.master_content_id or 0), r.analysis_data_file_path or "")
                    for r in rows
                ]
        except BaseException as exc:
            if not _rbox_failure(exc):
                raise
            reason = str(exc) or type(exc).__name__
        finally:
            del db
            gc.collect()
    raise StickDbUnreadable(reason)


def foreign_library(
    pioneer: Path, own_master_ids: Collection[int], not_opened: str = ""
) -> StickOrigin:
    """Whether Rekordbox or another program wrote the library on the stick.

    Told by exportLibrary.db: a row whose `master_content_id` is not one of the
    template's (`own_master_ids`) is not ours. The template's ids are real Rekordbox
    ids, so a Rekordbox stick can hold nothing but those: they count as ours only with
    our path memory (`STICK_TRACKS_NAME`) next to them, or when every analysis path is
    one our writer gives. A track whose analysis never reached the stick keeps the
    template's path; without the path memory such a stick is copied once for nothing.
    A stick without that file, or with one rbox cannot read, counts as foreign unless
    the path memory is there. `not_opened` is the reason when rbox already failed to open
    the file in this sync (`StickDbNotOpened`): it is not opened again.
    Changes nothing on the stick. OSError when it cannot be read.
    """
    db_path = Path(pioneer) / "rekordbox" / "exportLibrary.db"
    pdb_path = db_path.with_name("export.pdb")
    ours = (Path(pioneer) / STICK_TRACKS_NAME).exists()
    if not db_path.is_file() or not db_path.stat().st_size:
        return StickOrigin(not ours and pdb_path.is_file() and pdb_path.stat().st_size > 0)
    try:
        if not_opened:
            raise StickDbNotOpened(not_opened)
        rows = _origin_rows(db_path)
    except StickDbUnreadable as exc:
        logger.info("[USB-history] stick DB not readable, origin by our own files: %s", exc)
        return StickOrigin(not ours, str(exc) or type(exc).__name__)
    if {master_id for _cid, master_id, _anlz in rows} - set(own_master_ids):
        return StickOrigin(True)
    if ours or not rows:
        return StickOrigin(False)
    analysed = [(cid, anlz) for cid, _master_id, anlz in rows if anlz]
    return StickOrigin(
        not analysed or any(not anlz.startswith(_anlz_path(cid)) for cid, anlz in analysed)
    )


def _library_files(pioneer: Path) -> list[Path]:
    """The files a sync replaces or deletes. Audio is not among them, nor is USBANLZ:
    Rekordbox names its analysis folders differently from ours."""
    rb_dir = pioneer / "rekordbox"
    names = ("exportLibrary.db", "exportLibrary.db-wal", "export.pdb", "exportExt.pdb")
    files = [*(rb_dir / name for name in names), pioneer / "rekordbox.xml"]
    files += sorted((pioneer / "Artwork").rglob("*"))
    return [f for f in files if f.is_file()]


def _audio_below(contents: Path) -> list[str]:
    """Every file below Contents/, as a path relative to it."""
    return sorted(
        (Path(folder) / name).relative_to(contents).as_posix()
        for folder, _dirs, names in os.walk(contents)
        for name in names
    )


def kept_audio(stick: Path) -> frozenset[str]:
    """`path_key` of each file below Contents/ that a backup on the stick needs.

    The databases in a backup name the audio by its path at that time, so a sync must
    not move or delete those files (`usb_one_library.FolderNames.hold`). Deleting the
    backup folder ends that. With an unreadable list every file there is now counts.
    """
    contents = Path(stick) / "Contents"
    kept: set[str] = set()
    for folder in (Path(stick) / "PIONEER").glob(f"{BACKUP_PREFIX}*"):
        if not folder.name.removeprefix(BACKUP_PREFIX).isdecimal():
            continue
        try:
            files = json.loads((folder / AUDIO_LIST_NAME).read_text(encoding="utf-8"))["files"]
            kept.update(path_key(name) for name in files)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            logger.warning("[USB-history] audio list of %s not readable: %s", folder.name, exc)
            kept.update(path_key(name) for name in _audio_below(contents))
    return frozenset(kept)


def back_up(pioneer: Path) -> str:
    """Copy the stick's library to `PIONEER/.lms-backup-<n>/`; the folder's name.

    Same layout as in PIONEER/, so copying the folder's content back restores it. The
    audio is not copied but listed (`AUDIO_LIST_NAME`): later syncs leave those files
    where the copied databases expect them (`kept_audio`). The
    number is one above the highest so far: no older backup is touched. The copy
    carries `.part` in its name until it is complete. Raises OSError when it does not
    fit or a file cannot be copied; the half copy is gone then and nothing else changed.
    """
    pioneer = Path(pioneer)
    taken = [p.name.removeprefix(BACKUP_PREFIX) for p in pioneer.glob(f"{BACKUP_PREFIX}*")]
    number = max((int(n) for n in taken if n.isdecimal()), default=0) + 1
    target = pioneer / f"{BACKUP_PREFIX}{number}"
    half = target.with_name(target.name + ".part")
    if half.exists():  # a sync that was killed while copying
        shutil.rmtree(half)
    files = _library_files(pioneer)
    need = sum(f.stat().st_size for f in files) + _BACKUP_RESERVE
    free = shutil.disk_usage(pioneer).free
    if free < need:
        raise OSError(
            errno.ENOSPC,
            f"it needs {need / 1e6:.0f} MB of free space, the stick has {free / 1e6:.0f} MB",
        )
    try:
        for src in files:
            dst = half / src.relative_to(pioneer)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            if dst.stat().st_size != src.stat().st_size:
                raise OSError(errno.EIO, f"copy of {src.name} is incomplete")
        half.mkdir(parents=True, exist_ok=True)
        audio = {"files": _audio_below(pioneer.parent / "Contents")}
        (half / AUDIO_LIST_NAME).write_text(json.dumps(audio, ensure_ascii=False), encoding="utf-8")
        for attempt in range(5):
            try:
                os.rename(half, target)
                break
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(_RENAME_WAIT_S)
    finally:
        if half.exists():
            shutil.rmtree(half, ignore_errors=True)
    logger.info("[USB-history] %d library file(s) copied to %s", len(files), target)
    return target.name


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
            logger.debug("[USB-history] delete_history_content(%d, %d): %s", hid, cid, str(exc))
        try:
            left = any(int(c.id) == cid for c in db.get_history_contents(hid))
        except Exception as exc:  # rbox OneLibraryError
            logger.warning("[USB-history] list %d not read back: %s", hid, str(exc))
            continue
        if left:
            logger.warning(
                "[USB-history] plays of content %d still in list %d; "
                "deleting the content row removes them",
                cid,
                hid,
            )
    counts = {
        "lists": len({e.history_id for e in history.entries if e.content_id in kept}),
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


def _read_stick_tracks(pioneer: Path, library: str) -> dict[str, Any]:
    """The stick's track file, {} when it is missing, damaged or of another library."""
    path = Path(pioneer) / STICK_TRACKS_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        logger.warning("[USB-history] %s not readable: %s", path.name, exc)
        return {}
    if (
        not isinstance(data, dict)
        or data.get("version") != _STICK_TRACKS_VERSION
        or data.get("library") != library
        or not isinstance(data.get("tracks"), dict)
    ):
        return {}
    return data


def load_stick_tracks(pioneer: Path, library: str) -> dict[str, str]:
    """Stick path per library track id, as the last OneLibrary write left them.

    Empty when the stick has no such file or it belongs to another library
    (`library` is `usb_metadata_sync.library_key`): track ids only mean something
    inside one library.
    """
    tracks = _read_stick_tracks(pioneer, library).get("tracks", {})
    return {str(tid): str(stick_path) for tid, stick_path in tracks.items()}


def _earlier_of(data: dict[str, Any]) -> dict[str, str]:
    """`earlier` of a track file without what `tracks` overrules and paths with `..`."""
    earlier = data.get("earlier")
    if not isinstance(earlier, dict):
        return {}
    tracks = data["tracks"]
    owned = {path_key(str(stick_path)) for stick_path in tracks.values()}
    return {
        tid: stick_path
        for tid, stick_path in earlier.items()
        if tid not in tracks
        and isinstance(stick_path, str)
        and ".." not in stick_path.replace("\\", "/").split("/")
        and path_key(stick_path) not in owned
    }


def load_earlier_tracks(pioneer: Path, library: str) -> dict[str, str]:
    """Stick path per id of tracks that were on the stick before the last sync, not in it.

    Only for a track whose PC file is out of reach: everything else goes by
    `load_stick_tracks`. No id and no path of the last sync is in here. The caller
    checks that the file is there and inside Contents/.
    """
    data = _read_stick_tracks(pioneer, library)
    return _earlier_of(data) if data else {}


def files_left_out(
    pioneer: Path, library: str, everyone: Iterable[Any], synced: Iterable[Any]
) -> list[str]:
    """Remembered stick paths of the library's tracks that are not part of this sync.

    `everyone`: the ids of the whole library, `synced` those of this sync. The relocation
    pass must not give such a file to a twin with the same bytes and name. A track that
    was deleted from the library needs its file no more.
    """
    data = _read_stick_tracks(pioneer, library) if library else {}
    if not data:
        return []
    known = {**_earlier_of(data), **data["tracks"]}
    left_out = {str(tid) for tid in everyone} - {str(tid) for tid in synced}
    return [str(known[tid]) for tid in left_out & known.keys()]


def _still_there(pioneer: Path, tracks: dict[str, str]) -> dict[str, str]:
    """The entries of `tracks` whose file exists inside the stick's Contents/."""
    root = Path(pioneer).parent
    there: dict[str, str] = {}
    try:
        contents = (root / "Contents").resolve()
    except (OSError, RuntimeError) as exc:
        logger.warning("[USB-history] Contents not readable: %s", exc)
        return there
    for tid, stick_path in tracks.items():
        try:
            found = (root / stick_path.lstrip("/")).resolve()
            if found.is_relative_to(contents) and found.is_file():
                there[tid] = stick_path
        except (OSError, ValueError, RuntimeError) as exc:  # unreadable, NUL, symlink loop
            logger.debug("[USB-history] path of track %s forgotten: %s", tid, exc)
    return there


def save_stick_tracks(pioneer: Path, library: str, tracks: dict[str, str] | None) -> None:
    """Record the stick path per library track id after a OneLibrary write.

    Tracks the file knew before and this sync did not write go to `earlier` as long as
    their file is on the stick and belongs to none of `tracks`. None: the paths of this
    sync are not known, so nobody can tell whose the old files are, all are forgotten.

    Kept apart from the metadata-sync baseline: that one goes before every normal
    sync and comes back only after a clean one, while the paths are true as soon
    as the database is written. Without the file a renamed track is only found by
    its content, so a failed write is logged, not raised.
    """
    path = Path(pioneer) / STICK_TRACKS_NAME
    tmp = path.with_name(path.name + ".tmp")
    earlier: dict[str, str] = {}
    if tracks is not None and (before := _read_stick_tracks(pioneer, library)):
        last = {str(tid): str(stick_path) for tid, stick_path in before["tracks"].items()}
        # The rules of the reader, with the new `tracks` in charge.
        known = {"tracks": tracks, "earlier": {**_earlier_of(before), **last}}
        earlier = _still_there(pioneer, _earlier_of(known))
    data = {
        "version": _STICK_TRACKS_VERSION,
        "library": library,
        "tracks": tracks or {},
        "earlier": earlier,
    }
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        logger.warning("[USB-history] %s not written: %s", path.name, exc)
