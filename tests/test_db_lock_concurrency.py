"""Library writers serialise on ``db_lock``: a track edit vs an analysis write or a library load.

A comment edit through the facade (``RekordboxDB.update_tracks_metadata``) races a writer
that works from something it read earlier:

* ``AnalysisDBWriter.analyze_and_save`` (DSP stubbed, real ANLZ writer) writes BPM +
  analysed, then the key. rbox's ``update_content`` writes the WHOLE row, so a row read
  before the edit and written after it puts the old comment back;
* ``POST /api/library/load`` in live mode caches the rows it read: an edit made after that
  read is in master.db, but the app shows the old comment;
* the same route in XML mode empties ``tracks`` and refills it: an edit saved in between
  writes the half-filled library over the file.

The race is forced, not left to timing: the other writer stops right after its read until
the edit has finished or is blocked on ``_db_write_lock``. A recording ``_db_write_lock``
stamps every hold, and the handle notes at each write whether the writing thread holds the
lock. The ``no_lock`` runs make the lock a no-op and must show the damage, or the tests
prove nothing.

CI runs on an in-memory master.db. ``LMS_TEST_MASTER_DB=<path to a master.db>`` also runs
the live races through real rbox on a copy of that file in ``tmp_path``; the file is only
read.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import threading
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app import database, main
from app.analysis_db_writer import REKORDBOX_ANALYSED, AnalysisDBWriter, library_key_name
from app.database import RekordboxDB, RekordboxXMLDB
from app.live_database import LiveRekordboxDB

OLD_COMMENT = "comment before the race"
NEW_COMMENT = "comment written during the race"
ANALYSIS: dict[str, Any] = {
    "status": "ok",
    "bpm": 126.5,
    "key": "Am",
    "camelot": "8A",
    "key_id": 22,
    "duration": 4.0,
    "beats": [{"time_ms": i * 474, "tempo": 12650, "beat_number": i % 4 + 1} for i in range(8)],
}
#: rbox ``MasterDb`` calls that change a ``djmdContent`` row.
WRITES = frozenset(
    {
        "update_content",
        "update_content_key",
        "update_content_artist",
        "update_content_genre",
        "update_content_album",
    }
)
#: rbox calls whose rows a writer may still hold when the edit lands.
ROW_READS = frozenset({"get_content_by_id", "get_contents"})
_TIMEOUT_S = 30.0


class _Race:
    """Events both threads wait on, behind one condition so no notification is lost."""

    def __init__(self) -> None:
        self._cv = threading.Condition()
        self.events: set[str] = set()
        self._armed: tuple[str, str] | None = None

    def note(self, event: str) -> None:
        with self._cv:
            self.events.add(event)
            self._cv.notify_all()

    def wait_any(self, *events: str) -> None:
        with self._cv:
            if not self._cv.wait_for(lambda: self.events.intersection(events), _TIMEOUT_S):
                raise TimeoutError(f"none of {events} after {_TIMEOUT_S}s: {sorted(self.events)}")

    def arm(self, thread: str, read: str) -> None:
        """Make ``thread``'s next ``read`` the one that races the edit."""
        self._armed = (thread, read)

    def after_read(self, read: str) -> None:
        """Reads call this with their result in hand; the armed one then waits for the edit."""
        if self._armed == (threading.current_thread().name, read):
            self._armed = None
            self.note("stale read")
            self.wait_any("edit blocked", "edit done")


class _RecordingRLock:
    """``threading.RLock`` that stamps every outermost hold and reports a blocked acquire."""

    def __init__(self, race: _Race) -> None:
        self._lock = threading.RLock()
        self._mine = threading.local()
        self._race = race
        self.holds: list[tuple[str, float, float]] = []  # (thread, acquired, released)

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        if not self._lock.acquire(blocking=False):
            if not blocking:
                return False
            self._race.note(f"{threading.current_thread().name} blocked")
            if not self._lock.acquire(timeout=timeout):
                return False
        depth = getattr(self._mine, "depth", 0)
        if depth == 0:
            self._mine.since = time.perf_counter()
        self._mine.depth = depth + 1
        return True

    def release(self) -> None:
        self._mine.depth -= 1
        if self._mine.depth == 0:
            name = threading.current_thread().name
            self.holds.append((name, self._mine.since, time.perf_counter()))
        self._lock.release()

    def held_by_me(self) -> bool:
        return getattr(self._mine, "depth", 0) > 0

    def __enter__(self) -> bool:
        return self.acquire()

    def __exit__(self, *exc: object) -> None:
        self.release()


class _Handle:
    """One thread's master.db connection: logs each write, reports each row read to the race."""

    def __init__(self, inner: Any, lock: _RecordingRLock, race: _Race, log: list) -> None:
        self._inner = inner
        self._lock = lock
        self._race = race
        self._log = log

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._inner, name)

        def write(*args: Any, **kwargs: Any) -> Any:
            me = threading.current_thread().name
            self._log.append((me, name, time.perf_counter(), self._lock.held_by_me()))
            return attr(*args, **kwargs)

        def read(*args: Any) -> Any:
            rows = attr(*args)
            self._race.after_read(name)
            return rows

        return write if name in WRITES else read if name in ROW_READS else attr


class _Live(LiveRekordboxDB):
    """``LiveRekordboxDB`` whose per-thread connection comes from ``connect``."""

    def __init__(self, connect: Callable[[], Any]) -> None:
        super().__init__("unused.db")
        self._connect = connect
        self.loaded = True

    @property
    def db(self) -> Any:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._local.conn = self._connect()
        return conn


class _FakeMasterDb:
    """In-memory master.db: rows come back as copies, ``update_content`` stores all columns."""

    def __init__(self, share: Path, row: dict[str, Any]) -> None:
        self._share = share
        self._rows = {str(row["id"]): dict(row)}
        self._keys = {"1": "6A", "2": "8A"}  # Camelot names, like the measured library
        self._mutex = threading.Lock()  # one statement at a time, as in SQLite

    def share_directory(self) -> str:
        return str(self._share)

    def get_content_by_id(self, tid: str) -> SimpleNamespace | None:
        with self._mutex:
            row = self._rows.get(str(tid))
            return SimpleNamespace(**row) if row is not None else None

    def get_contents(self) -> list[SimpleNamespace]:
        with self._mutex:
            return [SimpleNamespace(**r) for r in self._rows.values()]

    def get_keys(self) -> list[SimpleNamespace]:
        with self._mutex:
            return [SimpleNamespace(id=k, name=n) for k, n in self._keys.items()]

    def _none(self) -> list[Any]:
        return []

    # The other tables a library load reads.
    get_artists = get_albums = get_genres = get_labels = get_my_tags = get_playlists = _none

    def update_content(self, item: SimpleNamespace) -> None:
        with self._mutex:
            self._rows[str(item.id)] = dict(vars(item))

    def update_content_key(self, tid: str, name: str) -> None:
        with self._mutex:
            key_id = next((k for k, n in self._keys.items() if n == name), None)
            if key_id is None:
                key_id = str(len(self._keys) + 1)
                self._keys[key_id] = name
            self._rows[str(tid)]["key_id"] = key_id


@dataclass
class _Library:
    connect: Callable[[], Any]  # a raw master.db connection, opened in the calling thread
    tid: str


def _fake_library(tmp_path: Path) -> _Library:
    store = _FakeMasterDb(
        tmp_path / "share",
        {
            "id": "101",
            "title": "Race Track",
            "commnt": OLD_COMMENT,
            "bpm": 0,
            "analysed": 0,
            "key_id": "1",
            "artist_id": None,
            "album_id": None,
            "genre_id": None,
            "label_id": None,
            "rating": 0,
            "analysis_data_path": "/PIONEER/USBANLZ/abc/def-race/ANLZ0000.DAT",
        },
    )
    return _Library(lambda: store, "101")


def _copied_library(tmp_path: Path) -> _Library:
    """A copy of ``LMS_TEST_MASTER_DB`` in ``tmp_path``; one analysed row set to a known state."""
    src = os.environ.get("LMS_TEST_MASTER_DB")
    if not src:
        pytest.skip("LMS_TEST_MASTER_DB=<master.db> runs this race on a copy of a real library")
    rbox = pytest.importorskip("rbox")
    copy_dir = tmp_path / "rekordbox"
    (copy_dir / "share").mkdir(parents=True)  # rbox reports no share dir until it exists
    for suffix in ("", "-wal", "-shm"):
        if Path(src + suffix).is_file():
            shutil.copy2(src + suffix, copy_dir / f"master.db{suffix}")
    copy = str(copy_dir / "master.db")
    setup = rbox.MasterDb(copy)
    share = Path(setup.share_directory() or "")
    # The analysis writes ANLZ files there: never outside the copy.
    assert share.resolve().is_relative_to(tmp_path.resolve()), f"share dir {share} not in the copy"
    row = next(c for c in setup.get_contents() if c.analysis_data_path)
    row.commnt = OLD_COMMENT
    row.bpm = 0
    row.analysed = 0
    setup.update_content(row)
    return _Library(lambda: rbox.MasterDb(copy), str(row.id))


@pytest.fixture(params=["fake", "rbox_copy"])
def library(request: pytest.FixtureRequest, tmp_path: Path) -> _Library:
    return _fake_library(tmp_path) if request.param == "fake" else _copied_library(tmp_path)


def _facade(mode: str, live: LiveRekordboxDB | None = None) -> RekordboxDB:
    """The facade over test backends only; ``__init__`` would look for the host's master.db."""
    facade = RekordboxDB.__new__(RekordboxDB)
    facade.mode, facade.live_db, facade.live_db_path = mode, live, Path("unused.db")
    facade.xml_db, facade.loaded = RekordboxXMLDB(), True
    return facade


def _run(target: Callable[[], Any], name: str, out: dict[str, Any]) -> threading.Thread:
    def body() -> None:
        try:
            out[name] = target()
        except BaseException as e:  # surfaced by the assertions below, not swallowed
            out[name] = e

    # daemon: after a real deadlock the run must still end, not wait for a stuck thread
    thread = threading.Thread(target=body, name=name, daemon=True)
    thread.start()
    return thread


def _race_the_edit(
    race: _Race, facade: RekordboxDB, tid: str, name: str, writer: Callable[[], Any]
) -> Any:
    """Run ``writer`` on a thread called ``name`` against the edit of ``tid``. Its result."""

    def edit() -> bool:
        race.wait_any("stale read")
        try:
            return facade.update_tracks_metadata([tid], {"Comment": NEW_COMMENT})
        finally:
            race.note("edit done")

    out: dict[str, Any] = {}
    threads = [_run(writer, name, out), _run(edit, "edit", out)]
    for t in threads:
        t.join(_TIMEOUT_S)
    assert not any(t.is_alive() for t in threads), f"deadlock: {out}"
    assert out["edit"] is True, out["edit"]
    return out[name]


@pytest.mark.parametrize("locked", [True, False], ids=["db_lock", "no_lock"])
def test_analysis_write_and_track_edit_serialise(
    library: _Library, locked: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    race = _Race()
    lock = _RecordingRLock(race)
    monkeypatch.setattr(database, "_db_write_lock", lock)
    if not locked:
        monkeypatch.setattr(database, "db_lock", contextlib.nullcontext)
    log: list[tuple[str, str, float, bool]] = []
    live = _Live(lambda: _Handle(library.connect(), lock, race, log))
    audio = tmp_path / "race.mp3"  # the stubbed DSP never opens it
    audio.write_bytes(b"ID3")
    live.tracks[library.tid] = {"ID": library.tid, "BPM": 0.0, "path": str(audio)}
    writer = live.get_analysis_writer()
    monkeypatch.setattr(writer, "_run_analysis", lambda path, depth: dict(ANALYSIS))
    update_db = writer._update_db

    def armed_update_db(track_id: str, analysis: dict[str, Any]) -> bool:
        # Its re-read is the racing one, not the ANLZ path lookup before the DSP.
        race.arm("analysis", "get_content_by_id")
        return update_db(track_id, analysis)

    monkeypatch.setattr(writer, "_update_db", armed_update_db)
    result = _race_the_edit(
        race,
        _facade("live", live),
        library.tid,
        "analysis",
        lambda: writer.analyze_and_save(library.tid, force=True),
    )
    assert result["status"] == "ok", result

    reader = library.connect()  # fresh connection, this thread: what master.db holds now
    row = reader.get_content_by_id(library.tid)
    key_names = {k.id: k.name for k in reader.get_keys()}
    assert row.bpm == round(ANALYSIS["bpm"] * 100)
    assert row.analysed == REKORDBOX_ANALYSED
    want_key = library_key_name(ANALYSIS["key_id"], writer.key_notation(), ANALYSIS["camelot"])
    assert key_names[row.key_id] == want_key

    analysis_writes = [t for who, _, t, _ in log if who == "analysis"]
    edit_writes = [t for who, _, t, _ in log if who == "edit"]
    if not locked:
        assert row.commnt == OLD_COMMENT  # the race is real: the stale row won
        assert not all(held for who, _, _, held in log if who == "analysis")
        return

    assert row.commnt == NEW_COMMENT
    assert "edit blocked" in race.events  # the edit really had to wait for the analysis
    assert all(held for *_, held in log), log  # every write inside _db_write_lock
    assert max(analysis_writes) < min(edit_writes)
    spans = sorted(lock.holds, key=lambda h: h[1])
    assert all(nxt[1] >= prev[2] for prev, nxt in pairwise(spans)), spans
    assert live.tracks[library.tid]["BPM"] == ANALYSIS["bpm"]
    held_ms = {who: round((end - start) * 1000, 1) for who, start, end in spans}
    print(f"lock holds ms={held_ms} writes analysis={len(analysis_writes)} edit={len(edit_writes)}")


@pytest.mark.parametrize("locked", [True, False], ids=["db_lock", "no_lock"])
def test_live_reload_and_track_edit_serialise(
    library: _Library, locked: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    race = _Race()
    lock = _RecordingRLock(race)
    monkeypatch.setattr(database, "_db_write_lock", lock if locked else contextlib.nullcontext())
    live = _Live(lambda: _Handle(library.connect(), lock, race, []))
    monkeypatch.setattr(live, "_start_beatgrid_background_load", lambda: None)  # a worker process
    # rbox cannot read djmdCue in every library. pytest keeps that log record, its traceback
    # keeps the connection, and rbox complains when another thread drops it.
    monkeypatch.setattr(live, "_load_cues", lambda: None)
    facade = _facade("live", live)
    monkeypatch.setattr(main, "db", facade)
    race.arm("load", "get_contents")
    answer = _race_the_edit(race, facade, library.tid, "load", lambda: main.load_lib(None))

    assert answer["status"] == "success", answer
    assert library.connect().get_content_by_id(library.tid).commnt == NEW_COMMENT
    shown = live.tracks[library.tid]["Comment"]
    if not locked:
        assert shown == OLD_COMMENT  # saved, yet the app shows the value from before the edit
        return
    assert "edit blocked" in race.events  # the edit really had to wait for the load
    assert shown == NEW_COMMENT


def _comments_on_disk(library_xml: Path) -> dict[str | None, str | None]:
    return {t.get("TrackID"): t.get("Comments") for t in ET.parse(library_xml).iter("TRACK")}


@pytest.mark.parametrize("locked", [True, False], ids=["db_lock", "no_lock"])
def test_xml_load_and_track_edit_serialise(
    locked: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    race = _Race()
    lock = _RecordingRLock(race)
    monkeypatch.setattr(database, "_db_write_lock", lock if locked else contextlib.nullcontext())
    ids = [str(i) for i in range(1, 21)]
    rows = "".join(
        f'<TRACK TrackID="{i}" Comments="{OLD_COMMENT}" Location="file://localhost/C:/m/{i}.mp3"/>'
        for i in ids
    )
    library_xml = tmp_path / "library.xml"
    library_xml.write_text(
        f"<DJ_PLAYLISTS><COLLECTION>{rows}</COLLECTION><PLAYLISTS/></DJ_PLAYLISTS>",
        encoding="utf-8",
    )
    facade = _facade("xml")
    assert facade.load_library(str(library_xml))  # race a reload: no save touches an unopened file
    monkeypatch.setattr(main, "db", facade)
    parse_track = RekordboxXMLDB._parse_track

    def gated_parse_track(self: RekordboxXMLDB, node: ET.Element, tid: str) -> None:
        parse_track(self, node, tid)
        race.after_read("_parse_track")

    monkeypatch.setattr(RekordboxXMLDB, "_parse_track", gated_parse_track)
    race.arm("load", "_parse_track")  # the first of 20 tracks is in memory, the edit hits it
    request = main.LoadLibReq(path=str(library_xml))
    answer = _race_the_edit(race, facade, ids[0], "load", lambda: main.load_lib(request))

    assert (answer["status"], answer["tracks"]) == ("success", len(ids)), answer
    assert not facade.xml_db.pending_save  # no later flush repairs the file
    if not locked:
        assert list(_comments_on_disk(library_xml)) == ids[:1]  # 19 tracks gone from the file
        return
    assert "edit blocked" in race.events  # the edit really had to wait for the load
    want = {**dict.fromkeys(ids, OLD_COMMENT), ids[0]: NEW_COMMENT}
    assert _comments_on_disk(library_xml) == want
    assert {tid: t["Comment"] for tid, t in facade.xml_db.tracks.items()} == want


def test_recording_lock_is_the_lock_db_lock_takes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Guard for the tests above: ``db_lock`` resolves ``_db_write_lock`` at call time."""
    lock = _RecordingRLock(_Race())
    monkeypatch.setattr(database, "_db_write_lock", lock)
    with database.db_lock():
        assert lock.held_by_me()
    assert not lock.held_by_me()
    assert [h[0] for h in lock.holds] == [threading.current_thread().name]
