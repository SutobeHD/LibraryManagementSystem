"""What players recorded on a stick: played tracks per session, and which of them are new.

One reader for both databases a player can write to:

- `exportLibrary.db` (OneLibrary players): `history` / `history_content`, read through
  rbox. The file is copied to a temp folder first: opening it in place creates
  `-wal` / `-shm` files on the stick, and reading past a half-written row needs it
  deleted (`usb_history._contents`). Reading changes nothing on the stick.
- `export.pdb` (Device-Library players): tables 0x11 (lists) and 0x12 (entries), read as
  bytes. The file is foreign input: every offset is checked, a page chain never loops.

Neither database stores a date for a session, so `PlaySession.date` is only set when the
list's name carries one. rbox hands the plays out in the order they were written and
does not expose `sequenceNo`.

Which plays are new is remembered per library in the play-count sync's own file on the
stick (`playcount_sync.load_usb_sync_meta`, key `play_history`): per session the plays in
order, each with "already counted". A session that grew adds only its new plays.

A sync empties the history of export.pdb. The sessions not counted by then lie in a file
of their own (`usb_saved_plays`) and are read like the ones still in a database.
"""

from __future__ import annotations

import gc
import json
import logging
import re
import shutil
import struct
import tempfile
import threading
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from . import usb_history
from .playcount_sync import (
    _SYNC_META_FILENAME,
    load_usb_sync_meta,
    resolve_playcounts,
    save_usb_sync_meta,
)
from .usb_history import StickDbNotOpened, StickDbUnreadable, path_key
from .usb_metadata_sync import MetadataSync, StickRow, SyncOptions, read_stick_rows
from .usb_pdb import PDB_PAGE_HEADER_LEN, T_HIST_E, T_HIST_PL, T_TRACKS
from .usb_saved_plays import (
    SavedPlaysUnreadable,
    SavedSession,
    forget_counted,
    load_saved_plays,
)

logger = logging.getLogger(__name__)

ONE_LIBRARY = "exportLibrary.db"
DEVICE_LIBRARY = "export.pdb"

#: Key of the counted plays in the stick's sync file: `{library id: {"sessions": [...]}}`.
META_KEY = "play_history"

_DATE = re.compile(r"(?<!\d)(20\d{2})([-./]?)(0[1-9]|1[0-2])\2(0[1-9]|[12]\d|3[01])(?!\d)")
_INDEX_PAGE = 0x40
_ROW_GROUP = 36
_TRACK_STRINGS = 0x5E
_TRACK_TITLE, _TRACK_FILE, _TRACK_PATH = 17, 19, 20

#: Two applies at once would both see the same plays as new.
_apply_lock = threading.Lock()


class PlayHistoryError(RuntimeError):
    """The plays cannot be counted; the message is meant for the user."""


# ─── model ───────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class PlayedFile:
    """One play: the stick file, and the library track it belongs to ("" = none)."""

    path: str
    title: str
    track_id: str = ""

    @property
    def key(self) -> str:
        return path_key(self.path)


@dataclass
class PlaySession:
    """One history list of a player, plays in order."""

    name: str
    plays: list[PlayedFile]
    sources: tuple[str, ...]
    date: str | None = None
    #: plays from the start that a sync kept (`usb_saved_plays`), and the library their
    #: track ids belong to
    saved: int = 0
    library: str = ""

    @property
    def timestamp(self) -> float:
        return datetime.fromisoformat(self.date).timestamp() if self.date else 0.0


@dataclass
class StickPlays:
    """All sessions with a play in them, and every track row of the stick."""

    sessions: list[PlaySession] = field(default_factory=list)
    rows: list[StickRow] = field(default_factory=list)
    #: databases that exist and were read completely
    read: set[str] = field(default_factory=set)
    warnings: list[str] = field(default_factory=list)
    #: files of the kept plays as they were then; not a sign that they are on the stick now
    saved_rows: list[StickRow] = field(default_factory=list)
    #: the kept plays are there but not readable
    saved_unread: bool = False


def session_date(name: str) -> str | None:
    """ISO date in a list name ("2026-12-19", "20261219"), None without a valid one."""
    hit = _DATE.search(name)
    if hit is None:
        return None
    try:
        return datetime(int(hit[1]), int(hit[3]), int(hit[4])).date().isoformat()
    except ValueError:
        return None


# ─── exportLibrary.db ────────────────────────────────────────────────────


def _read_one_library(db_path: Path) -> tuple[list[PlaySession], list[StickRow]]:
    """Sessions and track rows, read from a copy.

    Raises StickDbUnreadable, as StickDbNotOpened when rbox cannot open the file at all.
    """
    if usb_history.rbox is None:
        raise StickDbUnreadable("rbox is not installed")
    with tempfile.TemporaryDirectory(prefix="lms-history-", ignore_cleanup_errors=True) as tmp:
        copy = Path(tmp) / db_path.name
        db: Any = None
        opening = False
        try:
            shutil.copyfile(db_path, copy)
            wal = db_path.with_name(db_path.name + "-wal")
            if wal.is_file():
                shutil.copyfile(wal, copy.with_name(wal.name))
            opening = True
            db = usb_history.rbox.OneLibrary(str(copy))
            opening = False
            sessions: list[PlaySession] = []
            for hid in usb_history._history_ids(db):
                plays = [
                    PlayedFile(c.path or "", c.title or "") for c in db.get_history_contents(hid)
                ]
                if plays:
                    name = _list_name(db, hid)
                    sessions.append(PlaySession(name, plays, (ONE_LIBRARY,), session_date(name)))
            usb_history._contents(db)  # drops half-written rows of the copy
            db = None
            gc.collect()
            return sessions, read_stick_rows(copy)
        except BaseException as exc:
            if not usb_history._rbox_failure(exc):
                raise
            reason = str(exc) or type(exc).__name__
        finally:
            db = None
            gc.collect()  # an open handle keeps the copy locked on Windows
    raise StickDbNotOpened(reason) if opening else StickDbUnreadable(reason)


def _list_name(db: Any, history_id: int) -> str:
    try:
        return str(db.get_history_by_id(history_id).name or "")
    except Exception as exc:  # rbox OneLibraryError: a column rbox expects is NULL
        logger.info("[Play-history] list %d has no readable name: %s", history_id, str(exc))
        return f"#{history_id}"


# ─── export.pdb ──────────────────────────────────────────────────────────


def _pdb_string(data: bytes, pos: int) -> str:
    """DeviceSQL string at `pos`: short ASCII, long ASCII (0x40) or long UTF-16-LE (0x90)."""
    kind = data[pos]
    if kind & 1:
        return data[pos + 1 : pos + (kind >> 1)].decode("ascii", "replace")
    raw = data[pos + 4 : pos + struct.unpack_from("<H", data, pos + 1)[0]]
    if kind & 0x10:
        return raw.decode("utf-16-le", "replace").rstrip("\x00")
    return raw.decode("ascii", "replace")


def _pdb_rows(data: bytes, table: int) -> Iterator[int]:
    """File offsets of the rows of one table that are not deleted."""
    page_size, tables = struct.unpack_from("<II", data, 4)
    if not 512 <= page_size <= 65536 or tables > 64:
        raise ValueError(f"page size {page_size}, {tables} tables")
    first = last = 0
    for i in range(tables):
        kind, _empty, begin, end = struct.unpack_from("<IIII", data, 0x1C + 16 * i)
        if kind == table:
            first, last = begin, end
            break
    seen: set[int] = set()
    page = first
    while page and page not in seen:
        seen.add(page)
        base = page * page_size
        end = base + page_size
        if end > len(data):
            raise ValueError(f"table {table:#x}: page {page} is beyond the end of the file")
        kind, following = struct.unpack_from("<II", data, base + 8)
        if kind != table:
            break  # the chain of the last page points at a page not in use yet
        if not data[base + 0x1B] & _INDEX_PAGE:
            slots = int.from_bytes(data[base + 0x18 : base + 0x1B], "little") & 0x1FFF
            if slots * 2 > page_size:
                raise ValueError(f"table {table:#x}: page {page} claims {slots} rows")
            for slot in range(slots):
                group = end - _ROW_GROUP * (slot // 16 + 1)
                present = struct.unpack_from("<H", data, group + 32)[0]
                if present >> (slot % 16) & 1:
                    offset = struct.unpack_from("<H", data, group + 30 - 2 * (slot % 16))[0]
                    yield base + PDB_PAGE_HEADER_LEN + offset
        if page == last:
            break
        page = following


def _read_device_library(pdb_path: Path) -> tuple[list[PlaySession], list[StickRow]]:
    """Sessions and track rows of an export.pdb. Raises StickDbUnreadable."""
    try:
        data = pdb_path.read_bytes()
        names: dict[int, str] = {}
        for pos in _pdb_rows(data, T_HIST_PL):
            names[struct.unpack_from("<I", data, pos)[0]] = _pdb_string(data, pos + 4)
        entries = [struct.unpack_from("<III", data, pos) for pos in _pdb_rows(data, T_HIST_E)]
        files: dict[int, StickRow] = {}
        for pos in _pdb_rows(data, T_TRACKS):
            track_id = struct.unpack_from("<I", data, pos + 0x48)[0]
            starts = struct.unpack_from("<21H", data, pos + _TRACK_STRINGS)
            files[track_id] = StickRow(
                id=-track_id - 1,  # never the id of an exportLibrary.db row
                path=_pdb_string(data, pos + starts[_TRACK_PATH]),
                file_name=_pdb_string(data, pos + starts[_TRACK_FILE]),
                title=_pdb_string(data, pos + starts[_TRACK_TITLE]),
                values={},
                anlz_dat="",
            )
    except (OSError, struct.error, IndexError, ValueError) as exc:
        raise StickDbUnreadable(str(exc)) from exc

    by_list: dict[int, list[tuple[int, int]]] = {}
    for track_id, list_id, index in entries:
        by_list.setdefault(list_id, []).append((index, track_id))
    sessions: list[PlaySession] = []
    for list_id, plays in sorted(by_list.items()):
        name = names.get(list_id, f"#{list_id}")
        known = [files[t] for _i, t in sorted(plays, key=lambda p: p[0]) if t in files]
        if len(known) < len(plays):
            logger.warning(
                "[Play-history] %s: %d plays of tracks export.pdb does not list",
                name,
                len(plays) - len(known),
            )
        if known:
            played = [PlayedFile(row.path, row.title) for row in known]
            sessions.append(PlaySession(name, played, (DEVICE_LIBRARY,), session_date(name)))
    return sessions, list(files.values())


# ─── both ────────────────────────────────────────────────────────────────


def _same_session(a: PlaySession, b: PlaySession) -> bool:
    """Same name, and one list of plays is the beginning of the other."""
    size = min(len(a.plays), len(b.plays))
    return a.name == b.name and [p.key for p in a.plays[:size]] == [p.key for p in b.plays[:size]]


def stick_root(drive: str) -> Path:
    """`E:` means the root of the drive, not the current folder on it."""
    return Path(drive + "\\") if re.fullmatch(r"[A-Za-z]:", drive) else Path(drive)


def is_root_of(drive: str | None, usb_root: Path) -> bool:
    """`drive` (``E:``, ``E:/`` or a folder) and `usb_root` are the same place."""
    if not drive:
        return False
    return path_key(str(stick_root(drive))).rstrip("/") == path_key(str(usb_root)).rstrip("/")


def read_stick_plays(usb_root: Path) -> StickPlays:
    """Every session on the stick. A session both databases hold is there once."""
    found = StickPlays()
    folder = usb_root / "PIONEER" / "rekordbox"
    for name, read in (
        (ONE_LIBRARY, _read_one_library),
        (DEVICE_LIBRARY, _read_device_library),
    ):
        if not (folder / name).is_file():
            continue
        try:
            sessions, rows = read(folder / name)
        except StickDbUnreadable as exc:
            logger.warning("[Play-history] %s is not readable: %s", name, exc)
            found.warnings.append(f"{name} could not be read, plays in it are missing here.")
            continue
        found.read.add(name)
        paths = {path_key(r.path) for r in found.rows}
        found.rows += [r for r in rows if path_key(r.path) not in paths]
        twins = list(found.sessions)
        for session in sessions:
            twin = next((s for s in twins if _same_session(s, session)), None)
            if twin is None:
                found.sessions.append(session)
                continue
            twins.remove(twin)
            twin.sources += session.sources
            if len(session.plays) > len(twin.plays):
                twin.plays = session.plays
    _add_saved(usb_root, found)
    return found


def _add_saved(usb_root: Path, found: StickPlays) -> None:
    """Add the sessions earlier syncs kept. One a database still holds is there once."""
    try:
        saved = load_saved_plays(usb_root)
    except SavedPlaysUnreadable as exc:
        logger.warning("[Play-history] kept plays not readable: %s", exc)
        found.warnings.append(
            "The plays earlier syncs kept on the stick could not be read, they are missing here."
        )
        found.saved_unread = True
        return
    if saved is None:
        return
    free = list(found.sessions)
    only_saved: list[PlaySession] = []
    for entry in saved.sessions:
        plays = [PlayedFile(p.path, p.title, p.track_id) for p in entry.plays]
        for p in entry.plays:
            row_id = -len(found.saved_rows) - 1
            found.saved_rows.append(StickRow(row_id, p.path, p.file_name, p.title, {}, ""))
        twin = next((s for s in free if _holds(s, entry)), None)
        if twin is None:
            twin = PlaySession(entry.name, plays, (DEVICE_LIBRARY,), session_date(entry.name))
            only_saved.append(twin)
        else:
            free.remove(twin)
            twin.plays = plays + twin.plays[len(plays) :]
            if DEVICE_LIBRARY not in twin.sources:
                twin.sources += (DEVICE_LIBRARY,)
        twin.saved, twin.library = len(plays), entry.library
    found.sessions = only_saved + found.sessions


def _holds(session: PlaySession, entry: SavedSession) -> bool:
    """`session` of a database is the kept list, maybe longer by now.

    In exportLibrary.db only when the list was there already (`entry.part`), then
    possibly without the plays of tracks that left the stick.
    """
    if session.name != entry.name:
        return False
    keys, kept = [p.key for p in session.plays], entry.keys
    if keys[: len(kept)] == kept:
        return (not entry.closed and DEVICE_LIBRARY in session.sources) or (
            entry.part and ONE_LIBRARY in session.sources
        )
    left = iter(kept)
    return entry.part and ONE_LIBRARY in session.sources and all(key in left for key in keys)


# ─── already counted ─────────────────────────────────────────────────────


def _matches(record: list, play: PlayedFile) -> bool:
    """`record` is `[path key, track id, counted]`; a rename changes only the path."""
    if record[0] == play.key or bool(play.track_id and record[1] == play.track_id):
        return True
    # Written before `path_key` dropped the dots at the end of a folder name.
    return path_key(str(record[0])) == play.key


def _align(session: PlaySession, record: dict, on_stick: set[str]) -> list[bool] | None:
    """Per play of `session` whether `record` counted it, None when it is another session.

    export.pdb: a player only appends, so the record is the beginning of the session.
    exportLibrary.db: a sync also deletes the plays of tracks that left the stick, all
    plays of a track at once (`usb_history.drop_entries`), so the record may hold more.
    Counted from both, the record holds the list of export.pdb, which may have been longer.
    """
    known: list[list] = record["plays"]
    if ONE_LIBRARY not in session.sources:
        if len(known) > len(session.plays) or not all(map(_matches, known, session.plays)):
            return None
        return [bool(r[2]) for r in known] + [False] * (len(session.plays) - len(known))
    if DEVICE_LIBRARY in record["sources"]:
        for held in (known, [r for r in known if r[0] in on_stick]):
            if len(session.plays) <= len(held) and all(map(_matches, held, session.plays)):
                return [bool(r[2]) for r in held[: len(session.plays)]]
    gone: set[str] = set()
    while True:
        counted: list[bool] = []
        matched: set[str] = set()
        skipped: list[str] = []
        for entry in known:
            at = len(counted)
            if (
                entry[0] not in gone
                and at < len(session.plays)
                and _matches(entry, session.plays[at])
            ):
                counted.append(bool(entry[2]))
                matched.add(entry[0])
            else:
                skipped.append(entry[0])
        torn = matched & set(skipped)
        if not torn:
            break
        gone |= torn
    # Skipped although its file is there: the track came back after it had left. More of
    # those than plays in common is a new list under an old name.
    if not counted or sum(key in on_stick for key in skipped) > len(counted):
        return None
    return counted + [False] * (len(session.plays) - len(counted))


def _counted(stick: StickPlays, records: list[dict]) -> tuple[list[list[bool]], list[dict]]:
    """`(per session: counted per play, records of sessions the stick no longer shows)`.

    A session of export.pdb under the name of one counted from exportLibrary.db is taken
    off the list while that file is unreadable: they may be the same and cannot be compared.
    """
    on_stick = {path_key(r.path) for r in stick.rows}
    left = list(records)
    shown: list[PlaySession] = []
    flags: list[list[bool]] = []
    for session in stick.sessions:
        best: tuple[int, dict, list[bool]] | None = None
        for record in left:
            if record["name"] != session.name:
                continue
            found = _align(session, record, on_stick)
            if found is not None and (best is None or len(record["plays"]) > best[0]):
                best = (len(record["plays"]), record, found)
        if best is not None:
            left.remove(best[1])
        elif ONE_LIBRARY not in stick.read and any(
            r["name"] == session.name and ONE_LIBRARY in r["sources"] for r in left
        ):
            continue
        shown.append(session)
        flags.append(best[2] if best else [False] * len(session.plays))
    stick.sessions = shown
    return flags, left


def _sync_file_damaged(usb_root: Path) -> bool:
    """The sync file is there but not readable: `load_usb_sync_meta` then says "never synced"."""
    try:
        return not isinstance(
            json.loads((usb_root / _SYNC_META_FILENAME).read_text(encoding="utf-8")), dict
        )
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return True


def _records(meta: dict, library_id: str) -> list[dict]:
    """The counted sessions of this library; anything malformed is left out."""
    store = meta.get(META_KEY)
    mine = store.get(library_id) if isinstance(store, dict) else None
    sessions = mine.get("sessions") if isinstance(mine, dict) else None
    return [
        s
        for s in (sessions if isinstance(sessions, list) else [])
        if isinstance(s, dict)
        and isinstance(s.get("name"), str)
        and isinstance(s.get("sources"), list)
        and isinstance(s.get("plays"), list)
        and all(isinstance(p, list) and len(p) == 3 for p in s["plays"])
    ]


def counted_sessions(usb_root: Path, sessions: list[PlaySession]) -> list[bool]:
    """Per session of export.pdb whether some library has counted all it could match."""
    meta = load_usb_sync_meta(str(usb_root))
    store = meta.get(META_KEY)
    records = [r for key in (store if isinstance(store, dict) else {}) for r in _records(meta, key)]

    def done(session: PlaySession, record: dict) -> bool:
        known: list[list] = record["plays"]
        return (
            record["name"] == session.name
            and len(known) == len(session.plays)
            and all(map(_matches, known, session.plays))
            and _all_counted((str(tid), bool(counted)) for _key, tid, counted in known)
        )

    return [any(done(s, r) for r in records) for s in sessions]


def _all_counted(plays: Iterable[tuple[str, bool]]) -> bool:
    """No play `(track id, counted)` with a library track is left, and one was counted.

    Without the last part a session would go because the wrong library is open.
    """
    plays = list(plays)
    return any(counted for _tid, counted in plays) and all(c or not tid for tid, c in plays)


# ─── against the library ─────────────────────────────────────────────────


def library_tracks(library: Any) -> list[dict]:
    """The library's tracks the way the play-count diff compares them.

    A row without an id is left out: the plays of an unmatched file have no id either.
    """
    return [
        {
            "track_id": tid,
            "title": t.get("Name") or t.get("Title") or t.get("title") or "",
            "artist": t.get("Artist") or t.get("artist") or "",
            "play_count": int(t.get("PlayCount") or t.get("play_count") or 0),
            "last_played": float(t.get("last_played") or 0.0),
        }
        for t in library.get_all_tracks()
        # live cache rows carry "ID", rows of an XML library "id"
        if (tid := str(t.get("ID") or t.get("id") or t.get("TrackID") or ""))
    ]


def _matcher(usb_root: Path, library: Any) -> MetadataSync:
    """The metadata sync of this stick: it owns the rule which stick file is which track.

    The profile is that of the stick mounted on `usb_root` now. A stored drive letter only
    says where a stick was last, so several profiles can hold the same one; it counts for
    a folder used as a stick, which no scan finds. No match: an empty profile.
    """
    from .usb_manager import UsbDetector, UsbProfileManager, UsbSyncEngine, _is_folder_path

    profiles = UsbProfileManager._load_all().get("profiles", {})
    if _is_folder_path(str(usb_root)):
        profile = next((p for p in profiles.values() if is_root_of(p.get("drive"), usb_root)), {})
    else:
        mounted = next((d for d in UsbDetector.scan() if is_root_of(d["drive"], usb_root)), {})
        profile = profiles.get(mounted.get("device_id"), {})
    active = getattr(library, "active_db", None)
    db_path = getattr(active, "db_path", None) or getattr(active, "xml_path", None)
    engine = UsbSyncEngine(str(db_path), str(usb_root), profile.get("filesystem", ""))
    return MetadataSync(engine, profile, SyncOptions(), library=library)


@dataclass
class NewPlays:
    """The stick's plays against the library: what a sync would add."""

    stick: StickPlays
    library_id: str
    meta: dict
    counted: list[list[bool]]
    kept_records: list[dict]
    #: track id -> diff row, only tracks with a new play
    tracks: dict[str, dict]

    def as_diff(self) -> dict:
        """The `history` part of the diff; `auto` carries the tracks."""
        missing: dict[str, dict] = {}
        sessions = []
        for session, counted in zip(self.stick.sessions, self.counted, strict=True):
            new = 0
            for play, done in zip(session.plays, counted, strict=True):
                if done:
                    continue
                if play.track_id:
                    new += 1
                    continue
                row = missing.setdefault(play.key, {"path": play.path, "title": play.title})
                row["plays"] = row.get("plays", 0) + 1
            sessions.append(
                {
                    "name": session.name,
                    "date": session.date,
                    "sources": list(session.sources),
                    "plays": len(session.plays),
                    "new_plays": new,
                }
            )
        return {
            "sessions": sessions,
            "new_plays": sum(t["new_plays"] for t in self.tracks.values()),
            "unmatched": list(missing.values()),
        }

    def record(self, written: set[str]) -> dict:
        """The sync file's content once the new plays of the tracks in `written` count."""
        sessions = [
            {
                "name": session.name,
                "plays": [
                    [p.key, p.track_id, int(done or p.track_id in written)]
                    for p, done in zip(session.plays, counted, strict=True)
                ],
                "sources": list(session.sources),
            }
            for session, counted in zip(self.stick.sessions, self.counted, strict=True)
        ]
        store = self.meta.get(META_KEY)
        store = dict(store) if isinstance(store, dict) else {}
        store[self.library_id] = {
            "sessions": sessions + self.kept_records,
            "last_sync_ts": time.time(),
        }
        return {**self.meta, META_KEY: store}

    @property
    def last_sync_ts(self) -> float:
        store = self.meta.get(META_KEY)
        mine = store.get(self.library_id) if isinstance(store, dict) else None
        return float(mine.get("last_sync_ts") or 0.0) if isinstance(mine, dict) else 0.0

    def forget_saved(self, usb_root: Path, written: set[str]) -> None:
        """Drop the kept sessions that are counted now. After `record` is on the stick."""
        forget_counted(
            usb_root,
            [
                (s.name, [p.key for p in s.plays[: s.saved or None]])
                for s, counted in zip(self.stick.sessions, self.counted, strict=True)
                if _all_counted(
                    (p.track_id, done or p.track_id in written)
                    for p, done in zip(s.plays, counted, strict=True)
                )
            ],
        )


def new_plays(usb_root: Path, library: Any, stick: StickPlays | None = None) -> NewPlays:
    """Compare the stick's sessions with the library and with what was counted before."""
    stick = stick or read_stick_plays(usb_root)
    matcher = _matcher(usb_root, library)
    known = {t["track_id"]: t for t in library_tracks(library)}
    track_of = {path_key(r.path): tid for tid, r in matcher.match_library(stick.rows).items()}
    for session in stick.sessions:
        # The id a sync kept outlives a rename; a database row has none.
        ids = known if session.library == matcher.library_id else {}
        session.plays = [
            p if p.track_id in ids else replace(p, track_id=track_of.get(p.key, ""))
            for p in session.plays
        ]
    lost = {p.key for s in stick.sessions for p in s.plays[: s.saved] if not p.track_id}
    if lost:  # in a call of its own: a track has one row, and it may have a current one
        rows = [r for r in stick.saved_rows if path_key(r.path) in lost]
        rows = list({path_key(r.path): r for r in rows}.values())
        then = {path_key(r.path): tid for tid, r in matcher.match_library(rows).items()}
        for session in stick.sessions:
            session.plays[: session.saved] = [
                p if p.track_id else replace(p, track_id=then.get(p.key, ""))
                for p in session.plays[: session.saved]
            ]

    meta = load_usb_sync_meta(str(usb_root))
    if _sync_file_damaged(usb_root):
        stick.warnings.append(
            "The record of the plays counted before is damaged: plays may be counted again."
        )
    counted, missing = _counted(stick, _records(meta, matcher.library_id))
    # A list that is gone from a database that was read is gone for good. One whose
    # database is missing or unreadable may come back.
    kept = [
        r
        for r in missing
        if not set(r["sources"]) <= stick.read
        or (stick.saved_unread and DEVICE_LIBRARY in r["sources"])
    ]

    tracks: dict[str, dict] = {}
    for session, done in zip(stick.sessions, counted, strict=True):
        for play, is_counted in zip(session.plays, done, strict=True):
            pc = known.get(play.track_id)
            if is_counted or pc is None:
                continue
            row = tracks.setdefault(
                play.track_id,
                {
                    "track_id": play.track_id,
                    "title": pc["title"] or play.title,
                    "artist": pc["artist"],
                    "pc_count": _stored_count(library, play.track_id, pc["play_count"]),
                    "new_plays": 0,
                    "resolved_last_played": 0.0,
                    "source": "history",
                },
            )
            row["new_plays"] += 1
            row["resolved_count"] = row["pc_count"] + row["new_plays"]
            row["resolved_last_played"] = max(row["resolved_last_played"], session.timestamp)
    return NewPlays(stick, matcher.library_id, meta, counted, kept, tracks)


def _stored_count(library: Any, track_id: str, cached: int) -> int:
    """Play count in master.db now; the cache may predate a Rekordbox session."""
    getter = getattr(library, "get_content_by_id", None)
    try:
        row = getter(track_id) if getter else None
    except Exception as exc:  # rbox raises its own types
        logger.warning("[Play-history] track %s not read from master.db: %s", track_id, exc)
        row = None
    count = getattr(row, "dj_play_count", None)
    return cached if row is None else int(count or 0)


def add_new_plays(usb_root: Path, library: Any, pc_db_path: str) -> dict:
    """Add the stick's new plays to master.db and remember them on the stick.

    Read again here, not taken from the caller: a diff shown before another sync must
    not count twice. The sync file is written once before master.db changes, so a
    write-protected stick stops the sync instead of leaving plays that count again.

    Returns the result of `resolve_playcounts` plus `new_plays` (plays added).

    Raises:
        PlayHistoryError: nothing was changed.
    """
    with _apply_lock:
        plays = new_plays(usb_root, library)
        rows = plays.tracks
        if not rows:
            plays.forget_saved(usb_root, set())
            return {**resolve_playcounts([], None, None), "pc_db_skipped": False, "new_plays": 0}
        try:
            save_usb_sync_meta(str(usb_root), plays.meta)
        except RuntimeError as exc:
            raise PlayHistoryError(
                f"The stick cannot be written, so no play was counted: {exc}"
            ) from exc
        result = resolve_playcounts(
            [
                {
                    "track_id": tid,
                    "strategy": "sum",
                    "pc_count": row["pc_count"],
                    "usb_count": row["new_plays"],
                    "usb_last_played": row["resolved_last_played"],
                }
                for tid, row in rows.items()
            ],
            pc_db_path,
            None,
        )
        written = set(result["pc_counts"])
        result["new_plays"] = sum(rows[tid]["new_plays"] for tid in written)
        try:
            save_usb_sync_meta(str(usb_root), plays.record(written))
        except RuntimeError as exc:
            logger.error("[Play-history] counted plays not remembered, taking them back: %s", exc)
            back = resolve_playcounts(
                [
                    {"track_id": tid, "strategy": "take_pc", "pc_count": rows[tid]["pc_count"]}
                    for tid in written
                ],
                pc_db_path,
                None,
            )
            result["committed"] -= back["committed"]
            result["pc_counts"].update(back["pc_counts"])
            result["new_plays"] = sum(
                rows[tid]["new_plays"] for tid in written - set(back["pc_counts"])
            )
            result["errors"] += [f"The stick could not be written, counts taken back: {exc}"]
            result["errors"] += back["errors"]
        else:
            plays.forget_saved(usb_root, written)
        return result
