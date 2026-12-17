"""Concurrent master.db writers serialise on ``db_lock``: an analysis write vs a track edit.

Two threads write one ``djmdContent`` row at the same moment:

* ``analysis``: ``AnalysisDBWriter.analyze_and_save`` (DSP stubbed, real ANLZ writer)
  re-reads the row, writes it back whole with BPM + analysed, then the key;
* ``edit``: a comment edit through the facade (``RekordboxDB.update_tracks_metadata``
  -> ``LiveRekordboxDB``) re-reads the row and writes it back whole with the comment.

rbox's ``update_content`` writes the WHOLE row: an analysis that read the row before
the edit and writes after it puts the old comment back. The handle holds the analysis
write until the edit has finished or is blocked on ``_db_write_lock``, so the race is
forced, not left to timing. A recording ``_db_write_lock`` stamps every hold, and the
handle notes at each write whether the writing thread holds the lock. The ``no_lock``
runs swap ``db_lock`` for a no-op and must show the clobber, or the test proves nothing.

CI runs on an in-memory row. ``LMS_TEST_MASTER_DB=<path to a master.db>`` also runs the
race through real rbox on a copy of that file in ``tmp_path``; the file is only read.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app import database
from app.analysis_db_writer import REKORDBOX_ANALYSED, AnalysisDBWriter, library_key_name
from app.database import RekordboxDB
from app.live_database import LiveRekordboxDB

OLD_COMMENT = "comment before the race"
NEW_COMMENT = "comment written while the analysis runs"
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
_TIMEOUT_S = 30.0


class _Race:
    """Events both threads wait on, behind one condition so no notification is lost."""

    def __init__(self) -> None:
        self._cv = threading.Condition()
        self.events: set[str] = set()

    def note(self, event: str) -> None:
        with self._cv:
            self.events.add(event)
            self._cv.notify_all()

    def wait_any(self, *events: str) -> None:
        with self._cv:
            if not self._cv.wait_for(lambda: self.events.intersection(events), _TIMEOUT_S):
                raise TimeoutError(f"none of {events} after {_TIMEOUT_S}s: {sorted(self.events)}")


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
    """One thread's master.db connection: logs each write, forces the race.

    The analysis thread's first ``update_content`` (its re-read row in hand) waits until
    the edit thread has written or is blocked on ``_db_write_lock``.
    """

    def __init__(self, inner: Any, lock: _RecordingRLock, race: _Race, log: list) -> None:
        self._inner = inner
        self._lock = lock
        self._race = race
        self._log = log

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._inner, name)
        if name not in WRITES:
            return attr

        def write(*args: Any, **kwargs: Any) -> Any:
            me = threading.current_thread().name
            if (
                me == "analysis"
                and name == "update_content"
                and "analysis writes" not in self._race.events
            ):
                self._race.note("analysis writes")
                self._race.wait_any("edit blocked", "edit done")
            self._log.append((me, name, time.perf_counter(), self._lock.held_by_me()))
            return attr(*args, **kwargs)

        return write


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
    setup.update_content(row)
    return _Library(lambda: rbox.MasterDb(copy), str(row.id))


@pytest.fixture(params=["fake", "rbox_copy"])
def library(request: pytest.FixtureRequest, tmp_path: Path) -> _Library:
    return _fake_library(tmp_path) if request.param == "fake" else _copied_library(tmp_path)


def _run(target: Callable[[], Any], name: str, out: dict[str, Any]) -> threading.Thread:
    def body() -> None:
        try:
            out[name] = target()
        except BaseException as e:  # surfaced by the assertions below, not swallowed
            out[name] = e

    thread = threading.Thread(target=body, name=name)
    thread.start()
    return thread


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
    facade = RekordboxDB.__new__(RekordboxDB)
    facade.mode, facade.live_db, facade.loaded = "live", live, True
    writer = live.get_analysis_writer()
    monkeypatch.setattr(writer, "_run_analysis", lambda path, depth: dict(ANALYSIS))

    def edit() -> bool:
        race.wait_any("analysis writes")
        try:
            return facade.update_tracks_metadata([library.tid], {"Comment": NEW_COMMENT})
        finally:
            race.note("edit done")

    out: dict[str, Any] = {}
    threads = [
        _run(lambda: writer.analyze_and_save(library.tid, force=True), "analysis", out),
        _run(edit, "edit", out),
    ]
    for t in threads:
        t.join(_TIMEOUT_S)
    assert not any(t.is_alive() for t in threads), "deadlock"
    assert out["analysis"]["status"] == "ok", out["analysis"]
    assert out["edit"] is True, out["edit"]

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


def test_recording_lock_is_the_lock_db_lock_takes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Guard for the test above: ``db_lock`` resolves ``_db_write_lock`` at call time."""
    lock = _RecordingRLock(_Race())
    monkeypatch.setattr(database, "_db_write_lock", lock)
    with database.db_lock():
        assert lock.held_by_me()
    assert not lock.held_by_me()
    assert [h[0] for h in lock.holds] == [threading.current_thread().name]
