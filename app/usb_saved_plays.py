"""Plays of export.pdb a sync would erase, kept on the stick until they are counted.

Every sync writes export.pdb anew with empty history tables: `usb_pdb` has no verified
layout for them. A Device-Library player records its sessions only there, so they were
gone before the user could add them to the play counts. `keep_uncounted_plays` therefore
copies the sessions that are not counted yet to `PIONEER/.lms-saved-plays.json` before the
sync touches a database. `usb_play_history.read_stick_plays` hands them out together with
the lists of both databases, and `forget_counted` drops them once they are counted.

A kept session may still be in export.pdb as well: the sync failed, or only the write of
that file did. Then it is one session, and the list in export.pdb may have grown. After a
rebuild the same list name is a new session, also when it begins with the same tracks.
Afterwards the two look alike, so the sync records it at once: `close_rebuilt` compares
export.pdb with its state before the sync. When that is not known the session stays open:
a play too few can be corrected, one counted twice stays in the library unseen.

Each play keeps the library track id its file had at that moment. A later sync may rename
the file or take it off the stick, the id still names the track.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from collections.abc import Generator, Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, NamedTuple

from .usb_history import (
    STICK_TRACKS_NAME,
    StickDbNotOpened,
    StickDbUnreadable,
    load_stick_tracks,
    path_key,
)

logger = logging.getLogger(__name__)

SAVED_PLAYS_NAME = ".lms-saved-plays.json"
DAMAGED_NAME = ".lms-saved-plays.damaged.json"
_VERSION = 1
#: The file lies on a stick, so it is foreign input. 8 MB are about 40,000 plays.
_MAX_BYTES = 8 * 1024 * 1024

#: A sync adds sessions while a count drops others.
_file_lock = threading.Lock()


class SavedPlaysUnreadable(RuntimeError):
    """The file is there, but its content is not what this module writes."""


@dataclass(frozen=True)
class SavedPlay:
    """One play with what `usb_metadata_sync.match_rows` needs to find its track."""

    path: str
    title: str
    file_name: str
    #: id in the library the session names, "" = not known
    track_id: str

    @property
    def key(self) -> str:
        return path_key(self.path)


@dataclass
class SavedSession:
    """One list of export.pdb, plays in order."""

    name: str
    plays: list[SavedPlay]
    #: `usb_metadata_sync.library_key` of the library the track ids belong to
    library: str = ""
    #: exportLibrary.db held the beginning of this list
    part: bool = False
    #: export.pdb was rebuilt since: the list is only here
    closed: bool = False

    @property
    def keys(self) -> list[str]:
        return [p.key for p in self.plays]


@dataclass
class SavedPlays:
    """Content of the file."""

    sessions: list[SavedSession] = field(default_factory=list)


class StickBefore(NamedTuple):
    """What `keep_uncounted_plays` learned about the stick before the sync."""

    #: state of export.pdb for `close_rebuilt`, None = not known
    pdb: str | None
    #: why rbox could not open exportLibrary.db, "" = it could, or nobody tried
    not_opened: str = ""


def _pdb_mark(usb_root: Path) -> str | None:
    """Content of export.pdb as a hash, "" when it is missing, None when not readable."""
    try:
        with open(usb_root / "PIONEER" / "rekordbox" / "export.pdb", "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()
    except FileNotFoundError:
        return ""
    except OSError as exc:
        logger.warning("[Saved-plays] export.pdb not readable: %s", exc)
        return None


# ─── the file ────────────────────────────────────────────────────────────


def _typed(data: Any, **fields: type) -> dict[str, Any]:
    """The named fields of a JSON object, each of exactly this type."""
    if not isinstance(data, dict):
        raise ValueError("not an object")
    for name, kind in fields.items():
        if type(data.get(name)) is not kind:
            raise ValueError(f"{name} is not {kind.__name__}")
    return {name: data[name] for name in fields}


def _parse(raw: bytes) -> SavedPlays:
    data = json.loads(raw.decode("utf-8"))
    # A lone surrogate passes json.loads but no later answer of the API.
    json.dumps(data, ensure_ascii=False).encode("utf-8")
    if _typed(data, version=int)["version"] != _VERSION:
        raise ValueError(f"version {data['version']}")
    saved = SavedPlays(**_typed(data, sessions=list))
    saved.sessions = [
        SavedSession(**_typed(s, name=str, plays=list, library=str, part=bool, closed=bool))
        for s in saved.sessions
    ]
    for session in saved.sessions:
        session.plays = [
            SavedPlay(**_typed(p, path=str, title=str, file_name=str, track_id=str))
            for p in session.plays
        ]
    saved.sessions = [s for s in saved.sessions if s.plays]
    return saved


def load_saved_plays(usb_root: Path) -> SavedPlays | None:
    """The kept sessions, None when there is no file. Raises SavedPlaysUnreadable."""
    try:
        with open(usb_root / "PIONEER" / SAVED_PLAYS_NAME, "rb") as fh:
            raw = fh.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            raise ValueError("too large")
        return _parse(raw)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError) as exc:
        raise SavedPlaysUnreadable(str(exc)) from exc


def _write(usb_root: Path, saved: SavedPlays) -> None:
    """Replace the file as a whole; without a session it goes. Raises OSError."""
    path = usb_root / "PIONEER" / SAVED_PLAYS_NAME
    if not saved.sessions:
        path.unlink(missing_ok=True)
        return
    raw = json.dumps({"version": _VERSION, **asdict(saved)}, ensure_ascii=False).encode("utf-8")
    if len(raw) > _MAX_BYTES:
        raise OSError(f"{len(raw) / 1e6:.0f} MB of recorded plays are too many")
    tmp = path.with_name(path.name + ".tmp")
    try:
        with open(tmp, "wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())  # export.pdb is replaced next
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError as exc:
            logger.debug("[Saved-plays] %s stays: %s", tmp.name, exc)
        raise


# ─── before a sync ───────────────────────────────────────────────────────


def _warning(message: str) -> dict:
    logger.warning("[Saved-plays] %s", message)
    return {"stage": "warning", "message": message, "progress": 1}


def _track_ids(pioneer: Path) -> tuple[str, dict[str, str]]:
    """`(library, path key -> track id)` of the last sync; a path two tracks share is left out."""
    try:
        data = json.loads((pioneer / STICK_TRACKS_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "", {}
    library = data.get("library") if isinstance(data, dict) else None
    if not isinstance(library, str):
        return "", {}
    ids: dict[str, str] = {}
    shared: set[str] = set()
    for tid, path in load_stick_tracks(pioneer, library).items():
        key = path_key(path)
        if key in ids:
            shared.add(key)
        ids[key] = tid
    return library, {key: tid for key, tid in ids.items() if key not in shared}


def _uncounted_sessions(usb_root: Path) -> tuple[list[SavedSession], list[SavedSession], str]:
    """Sessions of export.pdb: `(only there and not counted yet, the others, not opened)`.

    The last is `StickBefore.not_opened`.

    Raises StickDbUnreadable when export.pdb cannot be read.
    """
    from . import usb_play_history as history

    folder = usb_root / "PIONEER" / "rekordbox"
    pdb = folder / history.DEVICE_LIBRARY
    try:
        if not pdb.stat().st_size:
            return [], [], ""
    except FileNotFoundError:
        return [], [], ""
    except OSError as exc:
        raise StickDbUnreadable(str(exc)) from exc
    sessions, rows = history._read_device_library(pdb)
    if not sessions:
        return [], [], ""

    counted = history.counted_sessions(usb_root, sessions)
    in_one: list[history.PlaySession] = []
    not_opened = ""
    if not all(counted) and (folder / history.ONE_LIBRARY).is_file():
        try:
            in_one = history._read_one_library(folder / history.ONE_LIBRARY)[0]
        except StickDbUnreadable as exc:
            logger.info("[Saved-plays] exportLibrary.db not compared: %s", exc)
            not_opened = str(exc) if isinstance(exc, StickDbNotOpened) else ""
    files = {path_key(r.path): r for r in rows}
    library, ids = _track_ids(usb_root / "PIONEER")
    keep: list[SavedSession] = []
    rest: list[SavedSession] = []
    for session, done in zip(sessions, counted, strict=True):
        twin = next((s for s in in_one if history._same_session(s, session)), None)
        if twin is not None:
            in_one.remove(twin)
            done = done or len(session.plays) <= len(twin.plays)
        plays = [
            SavedPlay(p.path, p.title, files[p.key].file_name, ids.get(p.key, ""))
            for p in session.plays
        ]
        saved = SavedSession(session.name, plays, library, part=twin is not None)
        (rest if done else keep).append(saved)
    return keep, rest, not_opened


def _pop_open(sessions: list[SavedSession], now: SavedSession) -> None:
    """Take out the session `now` is a later state of."""
    same = [
        s
        for s in sessions
        if not s.closed and s.name == now.name and s.keys == now.keys[: len(s.plays)]
    ]
    if same:
        longest = max(same, key=lambda s: len(s.plays))
        sessions[:] = [s for s in sessions if s is not longest]


def keep_uncounted_plays(drive: str | Path) -> Generator[dict, None, StickBefore]:
    """Keep the sessions of export.pdb that no count has seen; yields warnings only.

    To be called before a sync changes a database on the stick. No file that was there
    before changes except this module's own. Returns the state of export.pdb, for
    `close_rebuilt` after the sync, and whether exportLibrary.db could not be opened, for
    the writer: rbox waits 30 s each time.
    """
    from .usb_play_history import stick_root

    usb_root = stick_root(str(drive))
    mark = _pdb_mark(usb_root)
    try:
        keep, rest, not_opened = _uncounted_sessions(usb_root)
    except StickDbUnreadable as exc:
        yield _warning(
            "export.pdb on the stick could not be read: plays a player recorded in it "
            f"are not kept ({exc})"
        )
        return StickBefore(mark)
    path = usb_root / "PIONEER" / SAVED_PLAYS_NAME
    warnings: list[str] = []
    with _file_lock:
        try:
            try:
                saved = load_saved_plays(usb_root) or SavedPlays()
            except SavedPlaysUnreadable as exc:
                os.replace(path, path.with_name(DAMAGED_NAME))
                warnings.append(
                    "The plays earlier syncs kept on the stick could not be read and will not be "
                    f"counted. The old file stays as PIONEER/{DAMAGED_NAME} ({exc})"
                )
                saved = SavedPlays()
            before = len(saved.sessions)
            for session in [*keep, *rest]:
                _pop_open(saved.sessions, session)
            # What is still open has left export.pdb without `close_rebuilt` seeing it.
            changed = _close(saved) or len(saved.sessions) != before
            saved.sessions += keep
            if keep or changed:
                _write(usb_root, saved)
                logger.info(
                    "[Saved-plays] %d play(s) in %d list(s) of export.pdb kept, %d list(s) in all",
                    sum(len(s.plays) for s in keep),
                    len(keep),
                    len(saved.sessions),
                )
        except OSError as exc:
            plays = sum(len(s.plays) for s in keep)
            warnings.append(
                f"{plays} play(s) in {len(keep)} list(s) a player recorded on this stick could "
                f"not be kept ({exc.strerror or exc}): the sync empties the history in "
                "export.pdb, so they can no longer be counted"
                if keep
                else f"The kept plays on the stick could not be updated ({exc.strerror or exc})"
            )
    for message in warnings:
        yield _warning(message)
    return StickBefore(mark, not_opened)


def _close(saved: SavedPlays) -> bool:
    """Mark every session as gone from export.pdb; whether one was still open."""
    was_open = [s for s in saved.sessions if not s.closed]
    for session in was_open:
        session.closed = True
    return bool(was_open)


# ─── after a sync ────────────────────────────────────────────────────────


def close_rebuilt(drive: str | Path, before: str | None) -> None:
    """Close the kept sessions if the sync replaced or removed export.pdb.

    `before` is `StickBefore.pdb` of `keep_uncounted_plays`. A file with a session in it never
    equals the rebuilt one, which has none. Never raises: it runs however the sync ended.
    """
    from .usb_play_history import stick_root

    usb_root = stick_root(str(drive))
    now = _pdb_mark(usb_root)
    if before is None or now is None or now == before:
        return
    with _file_lock:
        try:
            saved = load_saved_plays(usb_root)
            if saved is not None and _close(saved):
                _write(usb_root, saved)
        except (OSError, SavedPlaysUnreadable) as exc:
            logger.warning("[Saved-plays] kept sessions not marked as closed: %s", exc)


# ─── after a count ───────────────────────────────────────────────────────


def forget_counted(usb_root: Path, counted: Iterable[tuple[str, list[str]]]) -> None:
    """Drop the kept sessions `(name, path keys of the plays)`, one per entry.

    Only after the count is recorded on the stick. When this fails, that record still
    keeps their plays from counting again.
    """
    with _file_lock:
        try:
            saved = load_saved_plays(usb_root)
            if saved is None:
                return
            before = len(saved.sessions)
            for name, keys in counted:
                hit = next((s for s in saved.sessions if s.name == name and s.keys == keys), None)
                if hit is not None:
                    saved.sessions = [s for s in saved.sessions if s is not hit]
            if len(saved.sessions) != before:
                _write(usb_root, saved)
        except (OSError, SavedPlaysUnreadable) as exc:
            logger.warning("[Saved-plays] counted sessions stay in the file: %s", exc)
