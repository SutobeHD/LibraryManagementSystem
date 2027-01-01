"""A cached per-thread SQLite connection belongs to the file it was opened on.

Worker threads can outlive the event loop that started them (anyio >= 4.17 shares one pool
between loops). The stores keep one connection per thread, so such a thread went on using the
previous database file after the path had changed.
"""

from __future__ import annotations

import sqlite3
import threading
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import ModuleType

import pytest

from app import auth_db
from app.artist_store import schema as artist_schema
from app.metadata_fixer import schema as fixer_schema
from app.track_edits import schema as edits_schema

STORES = [auth_db, artist_schema, fixer_schema, edits_schema]


def _use_auth() -> int:
    auth_db.create_device(uuid.uuid4().hex, "phone")
    return len(auth_db.list_devices())


def _use_artists() -> int:
    artist_schema.create_collection("Artist")
    return len(artist_schema.list_collections())


def _use_fixer() -> int:
    fixer_schema.init_db()  # every caller does, at the start of each operation
    fixer_schema.create_run([1])
    return len(fixer_schema.list_runs())


def _use_edits() -> int:
    return len(edits_schema._connect().execute("SELECT * FROM track_edits").fetchall())


USES = [(auth_db, _use_auth), (artist_schema, _use_artists), (fixer_schema, _use_fixer)]
USES.append((edits_schema, _use_edits))


def _file_of(conn: sqlite3.Connection) -> Path:
    return Path(conn.execute("PRAGMA database_list").fetchone()[2])


@pytest.fixture()
def worker() -> Iterator[ThreadPoolExecutor]:
    """One thread that lives for the whole test, like a pooled request worker."""
    with ThreadPoolExecutor(max_workers=1) as pool:
        yield pool


@pytest.mark.parametrize("store", STORES, ids=lambda module: module.__name__)
def test_a_surviving_thread_follows_the_database_path(
    store: ModuleType, worker: ThreadPoolExecutor, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = tmp_path / "first" / "store.db", tmp_path / "second" / "store.db"

    monkeypatch.setattr(store, "_db_path", lambda: first)
    before = worker.submit(store._connect).result()
    assert _file_of(before) == first

    monkeypatch.setattr(store, "_db_path", lambda: second)
    after = worker.submit(store._connect).result()
    try:
        assert _file_of(after) == second
        with pytest.raises(sqlite3.ProgrammingError):
            before.execute("SELECT 1")
    finally:
        after.close()


@pytest.mark.parametrize("store", STORES, ids=lambda module: module.__name__)
def test_an_unchanged_path_keeps_the_connection(
    store: ModuleType, worker: ThreadPoolExecutor, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store, "_db_path", lambda: tmp_path / "store.db")
    first = worker.submit(store._connect).result()
    try:
        assert worker.submit(store._connect).result() is first
    finally:
        first.close()


@pytest.mark.parametrize(("store", "use"), USES, ids=lambda value: value.__name__)
def test_each_new_file_has_its_tables_before_the_first_use(
    store: ModuleType,
    use: Callable[[], int],
    worker: ThreadPoolExecutor,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two surviving threads, one path change, and back."""
    with ThreadPoolExecutor(max_workers=1) as other:
        for name in ("first", "second", "first"):
            monkeypatch.setattr(store, "_db_path", lambda n=name: tmp_path / f"{n}.db")
            for thread in (worker, other):
                thread.submit(use).result()
        for thread in (worker, other):
            thread.submit(lambda: store._local.conn.close()).result()


@pytest.mark.parametrize("store", STORES, ids=lambda module: module.__name__)
def test_an_open_store_follows_lms_data_dir_without_touching_the_folder(
    store: ModuleType, worker: ThreadPoolExecutor, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    created: list[Path] = []
    mkdir = Path.mkdir

    def _mkdir(self: Path, *args: object, **kwargs: object) -> None:
        created.append(self)
        mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", _mkdir)
    monkeypatch.setenv("LMS_DATA_DIR", str(tmp_path / "first"))
    conn = worker.submit(store._connect).result()
    created.clear()
    assert worker.submit(store._connect).result() is conn
    assert created == []

    monkeypatch.setenv("LMS_DATA_DIR", str(tmp_path / "second"))
    conn = worker.submit(store._connect).result()
    try:
        assert _file_of(conn).parent == tmp_path / "second"
    finally:
        conn.close()


@pytest.mark.parametrize("store", [auth_db, artist_schema], ids=lambda module: module.__name__)
def test_threads_that_open_a_new_file_together_all_get_it(
    store: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SQLite does not wait for the lock of the first switch to WAL: one thread at a time."""
    threads, rounds = 6, 10
    start = threading.Barrier(threads, timeout=30)

    def _open() -> None:
        start.wait()
        store._connect()

    with ThreadPoolExecutor(max_workers=threads) as pool:
        for n in range(rounds):
            monkeypatch.setattr(store, "_db_path", lambda n=n: tmp_path / f"{n}.db")
            opened = [pool.submit(_open) for _ in range(threads)]
            assert [str(f.exception()) for f in opened if f.exception()] == []
        closed = [
            pool.submit(lambda: (start.wait(), store._local.conn.close())) for _ in range(threads)
        ]
        for f in closed:
            f.result()
