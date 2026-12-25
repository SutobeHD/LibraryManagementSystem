"""track_edits.schema — sidecar DB for cue / loop / beat grid edits.

One row per (library, track, part). ``payload_json`` NULL = discarded: the row stays so
``rev`` never restarts and an answer from before the discard cannot match again.

Pattern: ``app/artist_store/schema.py`` (platformdirs path, per-thread connection, WAL,
own write lock, ``SCHEMA_VERSION``). ``_db_write_lock`` is never touched here. Two
differences on purpose, because these rows are user work that exists nowhere else:
``synchronous=FULL`` (a confirmed save survives a power cut), and a file written by a
newer version is refused instead of only logged.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from platformdirs import user_data_dir

logger = logging.getLogger("TRACK_EDITS")

_APP_DIRNAME = "MusicLibraryManager"
_DB_FILENAME = "track_edits.db"

SCHEMA_VERSION = 1

PART_CUES = "cues"
PART_GRID = "grid"

_BUSY_TIMEOUT_S = 5.0

_local = threading.local()
_write_lock = threading.Lock()
_init_lock = threading.Lock()
_ready: set[str] = set()


class StoreTooNew(RuntimeError):
    """``track_edits.db`` was written by a newer version of the app."""


@dataclass(frozen=True)
class EditRow:
    """One stored row, JSON still unparsed (``model.py`` decides whether it is damaged)."""

    content_id: str
    part: str
    payload_json: str | None
    base_json: str | None
    cue_source: str | None
    rev: int
    title: str
    artist: str
    path: str
    updated_at: str


_DDL_V1 = """
CREATE TABLE IF NOT EXISTS track_edits (
    library_key  TEXT NOT NULL,                  -- library_key(): mode + absolute path
    content_id   TEXT NOT NULL,                  -- Rekordbox content id / XML TrackID
    part         TEXT NOT NULL CHECK (part IN ('cues', 'grid')),
    payload_json TEXT,                           -- NULL = discarded
    base_json    TEXT,                           -- Rekordbox state the edit was made on
    cue_source   TEXT,                           -- where the base cues were read from
    rev          INTEGER NOT NULL,               -- only ever rises
    title        TEXT NOT NULL DEFAULT '',       -- snapshot: names a track that has left
    artist       TEXT NOT NULL DEFAULT '',
    path         TEXT NOT NULL DEFAULT '',
    updated_at   TEXT NOT NULL,
    PRIMARY KEY (library_key, content_id, part)
);
CREATE TABLE IF NOT EXISTS store_meta (
    key TEXT PRIMARY KEY, value TEXT NOT NULL
);
"""

_COLUMNS = (
    "content_id, part, payload_json, base_json, cue_source, rev, title, artist, path, updated_at"
)


def _db_path() -> Path:
    base = Path(user_data_dir(_APP_DIRNAME, appauthor=False, roaming=False))
    return base / _DB_FILENAME


def library_key(mode: str, path: str | Path) -> str:
    """Key of one library: ``live:<master.db>`` or ``xml:<file>``, absolute, OS case rules."""
    return f"{mode}:{os.path.normcase(os.path.abspath(path))}"


def _close_thread_conn() -> None:
    conn: sqlite3.Connection | None = getattr(_local, "conn", None)
    if conn is not None:
        conn.close()
    _local.conn = None
    _local.path = None


def migrate(conn: sqlite3.Connection) -> int:
    """Bring ``conn`` to ``SCHEMA_VERSION``. Idempotent; refuses a newer file untouched."""
    has_meta = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'store_meta'"
    ).fetchall()
    rows = (
        conn.execute("SELECT value FROM store_meta WHERE key = 'schema_version'").fetchall()
        if has_meta
        else []
    )
    current = int(rows[0][0]) if rows else 0
    if current > SCHEMA_VERSION:
        raise StoreTooNew(
            f"track_edits.db has version {current}, this app knows {SCHEMA_VERSION}. "
            "Update the app to open these edits."
        )
    if current < SCHEMA_VERSION:
        conn.executescript(_DDL_V1)
        conn.execute(
            "INSERT OR REPLACE INTO store_meta (key, value) VALUES ('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )
        conn.commit()
    return SCHEMA_VERSION


def _connect() -> sqlite3.Connection:
    """This thread's connection, its file at ``SCHEMA_VERSION``."""
    path = str(_db_path())
    conn: sqlite3.Connection | None = getattr(_local, "conn", None)
    if conn is not None and getattr(_local, "path", None) == path:
        return conn
    _close_thread_conn()
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=_BUSY_TIMEOUT_S, check_same_thread=False)
    try:
        conn.row_factory = sqlite3.Row
        with _init_lock:
            if path not in _ready:
                with _write_lock:
                    migrate(conn)
                    conn.execute("PRAGMA journal_mode=WAL")
                _ready.add(path)
        conn.execute("PRAGMA synchronous=FULL")
    except BaseException:
        conn.close()
        raise
    _local.conn = conn
    _local.path = path
    return conn


@contextmanager
def writing() -> Iterator[sqlite3.Connection]:
    """The module lock plus one transaction, so read-check-write is one step.

    ``BEGIN IMMEDIATE`` keeps a second process out as well. Commits on success, rolls
    back on any error; the caller may only report success after the block.
    """
    conn = _connect()
    with _write_lock:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise


def _row(row: sqlite3.Row) -> EditRow:
    return EditRow(**{key: row[key] for key in row.keys()})  # noqa: SIM118 - sqlite3.Row


def get_row(
    lib: str, content_id: str, part: str, conn: sqlite3.Connection | None = None
) -> EditRow | None:
    rows = (
        (conn or _connect())
        .execute(
            f"SELECT {_COLUMNS} FROM track_edits "
            "WHERE library_key = ? AND content_id = ? AND part = ?",
            (lib, content_id, part),
        )
        .fetchall()
    )
    return _row(rows[0]) if rows else None


def live_rows(lib: str) -> list[EditRow]:
    """All edits of one library that are not discarded; the JSON columns stay unread."""
    rows = (
        _connect()
        .execute(
            "SELECT content_id, part, NULL AS payload_json, NULL AS base_json, cue_source, rev, "
            "title, artist, path, updated_at FROM track_edits "
            "WHERE library_key = ? AND payload_json IS NOT NULL ORDER BY content_id, part",
            (lib,),
        )
        .fetchall()
    )
    return [_row(r) for r in rows]


def put_row(conn: sqlite3.Connection, lib: str, row: EditRow) -> None:
    """Insert or replace one row inside ``writing()``."""
    conn.execute(
        f"INSERT OR REPLACE INTO track_edits (library_key, {_COLUMNS}) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            lib,
            row.content_id,
            row.part,
            row.payload_json,
            row.base_json,
            row.cue_source,
            row.rev,
            row.title,
            row.artist,
            row.path,
            row.updated_at,
        ),
    )


def discard_row(conn: sqlite3.Connection, lib: str, content_id: str, part: str) -> None:
    """Drop the edit, keep the row: ``payload_json`` NULL and ``rev`` + 1."""
    conn.execute(
        "UPDATE track_edits SET payload_json = NULL, rev = rev + 1, updated_at = ? "
        "WHERE library_key = ? AND content_id = ? AND part = ?",
        (now_iso(), lib, content_id, part),
    )


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
