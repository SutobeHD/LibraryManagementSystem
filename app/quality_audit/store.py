"""Own SQLite store of the quality audit: measurements, per-track overrides, lossy origins.

Lives in the app's user-data dir (``quality_audit.db`` beside ``auth.db`` and
``metadata_fixer_log.db``), never inside Rekordbox's ``master.db`` - so no write
here ever needs the Rekordbox-running guard or ``db_lock()``.
``LMS_QUALITY_DB=<file>`` pins the location (tests, PC runs on a library copy).

Rows are keyed by the normalised file path and carry the file's (size,
mtime_ns) at measurement time: a changed file is stale and gets re-measured.
An override keeps applying after the file changed (a tag write changes it too);
the report marks it ``stale`` until the user sets it again or clears it.
Rows also carry the track ID, so a renamed or relinked file keeps them
(``scanner.adopt_moved`` moves them to the new path). ``origins`` is no cache: what a
converted file was made from is recorded once and cannot be measured again
(``origins.py``, which also moves its rows: only with the audio). ``conversions`` says which
file convert on import made of a source (``app/import_convert.py``), ``refusals`` which files
the folder watcher need not try again (``app/import_refusals.py``). ``upgrade_files`` and
``upgrade_candidates`` belong to the search for better files (``upgrade_store.py``).

One shared connection behind one lock: the scan writes ~2 rows/s, the report
reads all rows once per refresh - contention is irrelevant at that rate.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.data_dir import app_data_dir

logger = logging.getLogger("QUALITY_AUDIT")

_DB_FILENAME = "quality_audit.db"
ENV_DB_PATH = "LMS_QUALITY_DB"
SCHEMA_VERSION = 5
#: Tables whose rows follow a track to its new path (``scanner.adopt_moved``).
TABLES = ("measurements", "overrides")

_lock = threading.RLock()
_conn: sqlite3.Connection | None = None
_conn_path: Path | None = None
_version = 0  # bumped on every write; report cache key

_SCHEMA = """
CREATE TABLE IF NOT EXISTS measurements (
    path             TEXT PRIMARY KEY,
    track_id         TEXT,
    size             INTEGER NOT NULL,
    mtime_ns         INTEGER NOT NULL,
    measure_version  INTEGER NOT NULL,
    measured_at      TEXT NOT NULL,
    elapsed_ms       INTEGER,
    probe            TEXT,
    source           TEXT,
    encoder          TEXT,
    decode           TEXT,
    profile          BLOB,
    analysis_version INTEGER,
    analysis         TEXT
);
CREATE TABLE IF NOT EXISTS overrides (
    path       TEXT PRIMARY KEY,
    track_id   TEXT,
    tier       TEXT NOT NULL,
    note       TEXT NOT NULL DEFAULT '',
    size       INTEGER,
    mtime_ns   INTEGER,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS origins (
    path       TEXT PRIMARY KEY,
    track_id   TEXT,
    size       INTEGER NOT NULL,
    mtime_ns   INTEGER NOT NULL,
    codec      TEXT,
    kbps       INTEGER,
    name       TEXT NOT NULL DEFAULT '',
    digest     TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS conversions (
    source     TEXT NOT NULL,
    target     TEXT NOT NULL,
    converted  TEXT NOT NULL,
    digest     TEXT NOT NULL,
    created_at TEXT NOT NULL,
    track_id   TEXT,
    PRIMARY KEY (source, target)
);
CREATE TABLE IF NOT EXISTS refusals (
    path       TEXT PRIMARY KEY,
    size       INTEGER NOT NULL,
    mtime_ns   INTEGER NOT NULL,
    kind       TEXT NOT NULL,
    reason     TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS upgrade_files (
    path             TEXT PRIMARY KEY,
    size             INTEGER NOT NULL,
    mtime_ns         INTEGER NOT NULL,
    measure_version  INTEGER NOT NULL,
    analysis_version INTEGER NOT NULL,
    record           TEXT NOT NULL,
    measured_at      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS upgrade_candidates (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    track_id       TEXT NOT NULL,
    track_path     TEXT NOT NULL,
    track_name     TEXT NOT NULL,
    track_size     INTEGER,
    track_mtime_ns INTEGER,
    path           TEXT NOT NULL,
    path_key       TEXT NOT NULL,
    size           INTEGER NOT NULL,
    mtime_ns       INTEGER NOT NULL,
    verdict        TEXT NOT NULL,
    tier           TEXT NOT NULL,
    current_tier   TEXT NOT NULL,
    score          REAL NOT NULL,
    delta_s        REAL NOT NULL,
    facts          TEXT NOT NULL,
    state          TEXT NOT NULL DEFAULT 'open',
    found_at       TEXT NOT NULL,
    decided_at     TEXT,
    UNIQUE (track_id, path_key)
);
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

#: Per-table statements; table names come from TABLES only, never from a caller.
_SQL = {
    t: {
        "add_track_id": f"ALTER TABLE {t} ADD COLUMN track_id TEXT",
        "identities": f"SELECT path, track_id, size, mtime_ns FROM {t}",
        "stamp": f"UPDATE {t} SET track_id = ? WHERE path = ? AND track_id IS NULL",
        "move": f"UPDATE OR IGNORE {t} SET path = ?, track_id = ? WHERE path = ?",
        "drop": f"DELETE FROM {t} WHERE path = ?",
    }
    for t in TABLES
}


def db_path() -> Path:
    pinned = os.environ.get(ENV_DB_PATH)
    if pinned:
        return Path(pinned)
    return app_data_dir() / _DB_FILENAME


def path_key(path: str) -> str:
    """Store key of a file path: one spelling per file on this OS."""
    return os.path.normcase(os.path.normpath(path))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM pragma_table_info(?)", (table,))}


def _connect() -> sqlite3.Connection:
    global _conn, _conn_path
    path = db_path()
    if _conn is not None and _conn_path == path:
        return _conn
    if _conn is not None:
        _conn.close()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(_SCHEMA)
    # schema 1 -> 2: rows carry the track ID. 2 -> 3: origins,
    # 3 -> 4: conversions, 4 -> 5: upgrade_*, all created above. refusals and the track ID
    # in conversions came without a new version: an older app does not look at them.
    for table in TABLES:
        if "track_id" not in _columns(conn, table):
            conn.execute(_SQL[table]["add_track_id"])
    if "track_id" not in _columns(conn, "conversions"):
        conn.execute("ALTER TABLE conversions ADD COLUMN track_id TEXT")
    conn.execute(
        "INSERT INTO meta(key, value) VALUES ('schema_version', ?) ON CONFLICT(key) DO UPDATE "
        "SET value = excluded.value WHERE CAST(value AS INTEGER) < CAST(excluded.value AS INTEGER)",
        (str(SCHEMA_VERSION),),
    )
    conn.commit()
    _conn, _conn_path = conn, path
    return conn


def close() -> None:
    """Drop the shared connection (tests switch the DB path between cases)."""
    global _conn, _conn_path
    with _lock:
        if _conn is not None:
            _conn.close()
        _conn, _conn_path = None, None


def version() -> int:
    return _version


def _bump() -> None:
    global _version
    _version += 1


def _loads(text: str | None) -> Any:
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def _row_meta(r: sqlite3.Row) -> dict[str, Any]:
    return {
        "path": r["path"],
        "track_id": r["track_id"],
        "size": r["size"],
        "mtime_ns": r["mtime_ns"],
        "measure_version": r["measure_version"],
        "measured_at": r["measured_at"],
        "elapsed_ms": r["elapsed_ms"],
        "probe": _loads(r["probe"]),
        "source": _loads(r["source"]),
        "encoder": r["encoder"],
        "decode": _loads(r["decode"]),
        "analysis_version": r["analysis_version"],
        "analysis": _loads(r["analysis"]),
    }


_META_COLUMNS = (
    "path, track_id, size, mtime_ns, measure_version, measured_at, elapsed_ms, probe, source, "
    "encoder, decode, analysis_version, analysis"
)


def put_measurement(
    key: str,
    *,
    size: int,
    mtime_ns: int,
    measure_version: int,
    elapsed_ms: int,
    probe: dict[str, Any] | None,
    source: dict[str, Any] | None,
    encoder: str | None,
    decode: dict[str, Any] | None,
    profile: bytes | None,
    analysis_version: int,
    analysis: dict[str, Any] | None,
    track_id: str | None = None,
) -> None:
    with _lock:
        conn = _connect()
        conn.execute(
            "INSERT OR REPLACE INTO measurements(path, track_id, size, mtime_ns, "
            "measure_version, measured_at, elapsed_ms, probe, source, encoder, decode, "
            "profile, analysis_version, analysis) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                key,
                track_id or None,
                size,
                mtime_ns,
                measure_version,
                _now(),
                elapsed_ms,
                json.dumps(probe) if probe is not None else None,
                json.dumps(source) if source is not None else None,
                encoder,
                json.dumps(decode) if decode is not None else None,
                profile,
                analysis_version,
                json.dumps(analysis) if analysis is not None else None,
            ),
        )
        conn.commit()
        _bump()


def get_measurement(key: str) -> dict[str, Any] | None:
    with _lock:
        r = (
            _connect()
            .execute(f"SELECT {_META_COLUMNS} FROM measurements WHERE path = ?", (key,))
            .fetchone()
        )
    return None if r is None else _row_meta(r)


def all_measurements() -> dict[str, dict[str, Any]]:
    """Every row without its profile blob, keyed by path key."""
    with _lock:
        rows = _connect().execute(f"SELECT {_META_COLUMNS} FROM measurements").fetchall()
    return {r["path"]: _row_meta(r) for r in rows}


def get_profile(key: str) -> bytes | None:
    with _lock:
        r = _connect().execute("SELECT profile FROM measurements WHERE path = ?", (key,)).fetchone()
    return None if r is None else r["profile"]


def update_analysis(key: str, analysis_version: int, analysis: dict[str, Any] | None) -> None:
    with _lock:
        conn = _connect()
        conn.execute(
            "UPDATE measurements SET analysis_version = ?, analysis = ? WHERE path = ?",
            (analysis_version, json.dumps(analysis) if analysis is not None else None, key),
        )
        conn.commit()
        _bump()


def count_measurements() -> int:
    with _lock:
        return int(_connect().execute("SELECT COUNT(*) FROM measurements").fetchone()[0])


def set_override(
    key: str,
    tier: str,
    note: str,
    size: int | None,
    mtime_ns: int | None,
    track_id: str | None = None,
) -> None:
    with _lock:
        conn = _connect()
        conn.execute(
            "INSERT OR REPLACE INTO overrides(path, track_id, tier, note, size, mtime_ns, "
            "created_at) VALUES (?,?,?,?,?,?,?)",
            (key, track_id or None, tier, note, size, mtime_ns, _now()),
        )
        conn.commit()
        _bump()


def clear_override(key: str) -> bool:
    with _lock:
        conn = _connect()
        cur = conn.execute("DELETE FROM overrides WHERE path = ?", (key,))
        conn.commit()
        _bump()
        return cur.rowcount > 0


def all_overrides() -> dict[str, dict[str, Any]]:
    with _lock:
        rows = (
            _connect()
            .execute("SELECT path, track_id, tier, note, size, mtime_ns, created_at FROM overrides")
            .fetchall()
        )
    return {r["path"]: dict(r) for r in rows}


_ORIGIN_COLUMNS = "path, track_id, size, mtime_ns, codec, kbps, name, digest"


def put_origins(rows: Sequence[dict[str, Any]]) -> None:
    """Insert or replace lossy origins; keys of a row as in _ORIGIN_COLUMNS."""
    if not rows:
        return
    with _lock:
        conn = _connect()
        conn.executemany(
            f"INSERT OR REPLACE INTO origins({_ORIGIN_COLUMNS}, created_at) VALUES (:path, "
            ":track_id, :size, :mtime_ns, :codec, :kbps, :name, :digest, :created_at)",
            [{**r, "created_at": _now()} for r in rows],
        )
        conn.commit()
        _bump()


def get_origin(key: str) -> dict[str, Any] | None:
    with _lock:
        r = (
            _connect()
            .execute(f"SELECT {_ORIGIN_COLUMNS} FROM origins WHERE path = ?", (key,))
            .fetchone()
        )
    return None if r is None else dict(r)


def all_origins() -> dict[str, dict[str, Any]]:
    with _lock:
        rows = _connect().execute(f"SELECT {_ORIGIN_COLUMNS} FROM origins").fetchall()
    return {r["path"]: dict(r) for r in rows}


def unpinned_origins() -> list[tuple[str, int, int]]:
    """``(path key, size, mtime_ns)`` of every lossy origin that has no digest yet."""
    with _lock:
        rows = (
            _connect()
            .execute(
                "SELECT path, size, mtime_ns FROM origins "
                "WHERE digest IS NULL AND codec IS NOT NULL"
            )
            .fetchall()
        )
    return [(r["path"], r["size"], r["mtime_ns"]) for r in rows]


def pin_origin(key: str, digest: str, size: int, mtime_ns: int) -> bool:
    """Add the digest to an origin still without one and still of that file version.

    No ``_bump()``: a digest only matters once the file changes, the report stays valid.
    """
    with _lock:
        conn = _connect()
        hit = conn.execute(
            "UPDATE origins SET digest = ? "
            "WHERE path = ? AND size = ? AND mtime_ns = ? AND digest IS NULL",
            (digest, key, size, mtime_ns),
        ).rowcount
        conn.commit()
    return bool(hit)


def drop_origin(key: str) -> None:
    with _lock:
        conn = _connect()
        if conn.execute("DELETE FROM origins WHERE path = ?", (key,)).rowcount:
            _bump()
        conn.commit()


def put_conversion(
    source_key: str, target: str, converted: str, digest: str, track_id: str | None = None
) -> None:
    """Convert on import made ``converted`` (track ``track_id``) of the source; ``digest`` =
    the source's audio."""
    with _lock:
        conn = _connect()
        conn.execute(
            "INSERT OR REPLACE INTO conversions"
            "(source, target, converted, digest, created_at, track_id) VALUES (?,?,?,?,?,?)",
            (source_key, target, converted, digest, _now(), track_id),
        )
        conn.commit()


def set_conversion_track(converted: str, track_id: str) -> None:
    """The library lists the file ``converted`` as the track ``track_id``."""
    with _lock:
        conn = _connect()
        conn.execute(
            "UPDATE conversions SET track_id = ? WHERE converted = ?", (track_id, converted)
        )
        conn.commit()


def get_conversion(source_key: str, target: str) -> tuple[str, str, str | None] | None:
    """``(converted path, digest of the source's audio, track ID)`` of the last conversion."""
    with _lock:
        r = (
            _connect()
            .execute(
                "SELECT converted, digest, track_id FROM conversions "
                "WHERE source = ? AND target = ?",
                (source_key, target),
            )
            .fetchone()
        )
    return None if r is None else (r["converted"], r["digest"], r["track_id"])


def get_conversions(source_key: str) -> list[tuple[str, str, str | None]]:
    """``(converted path, digest of the source's audio, track ID)`` per target, newest first."""
    with _lock:
        rows = (
            _connect()
            .execute(
                "SELECT converted, digest, track_id FROM conversions WHERE source = ? "
                "ORDER BY created_at DESC, target",
                (source_key,),
            )
            .fetchall()
        )
    return [(r["converted"], r["digest"], r["track_id"]) for r in rows]


def put_refusal(key: str, signature: tuple[int, int], kind: str, reason: str) -> None:
    """The import refused the file ``key`` for good; ``signature`` = its (size, mtime_ns)."""
    with _lock:
        conn = _connect()
        conn.execute(
            "INSERT OR REPLACE INTO refusals(path, size, mtime_ns, kind, reason, created_at) "
            "VALUES (?,?,?,?,?,?)",
            (key, *signature, kind, reason, _now()),
        )
        conn.commit()


def get_refusal(key: str) -> dict[str, Any] | None:
    with _lock:
        r = _connect().execute("SELECT * FROM refusals WHERE path = ?", (key,)).fetchone()
    return None if r is None else dict(r)


def identities(table: str) -> dict[str, tuple[str | None, int | None, int | None]]:
    """``{path key: (track_id, size, mtime_ns)}`` of every row of ``table`` (one of TABLES)."""
    with _lock:
        rows = _connect().execute(_SQL[table]["identities"]).fetchall()
    return {r["path"]: (r["track_id"], r["size"], r["mtime_ns"]) for r in rows}


def stamp_track_ids(table: str, pairs: list[tuple[str, str]]) -> None:
    """Give rows written before rows carried a track ID theirs: ``(key, track_id)`` pairs."""
    if not pairs:
        return
    with _lock:
        conn = _connect()
        conn.executemany(_SQL[table]["stamp"], [(tid, key) for key, tid in pairs])
        conn.commit()


def move_rows(table: str, moves: Sequence[tuple[str, str, str | None]]) -> int:
    """Re-key rows: ``(old key, new key, track_id)``. A row already at the new key wins.

    Returns the rows moved.
    """
    if not moves:
        return 0
    moved = 0
    with _lock:
        conn = _connect()
        for old, new, tid in moves:
            if conn.execute(_SQL[table]["move"], (new, tid or None, old)).rowcount:
                moved += 1
            else:
                conn.execute(_SQL[table]["drop"], (old,))
        conn.commit()
        _bump()
    return moved
