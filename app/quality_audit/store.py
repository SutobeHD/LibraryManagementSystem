"""Own SQLite cache of the quality audit: measurements + per-track overrides.

Lives in the app's user-data dir (``quality_audit.db`` beside ``auth.db`` and
``metadata_fixer_log.db``), never inside Rekordbox's ``master.db`` - so no write
here ever needs the Rekordbox-running guard or ``db_lock()``.
``LMS_QUALITY_DB=<file>`` pins the location (tests, PC runs on a library copy).

Rows are keyed by the normalised file path and carry the file's (size,
mtime_ns) at measurement time: a changed file is stale and gets re-measured.
An override keeps applying after the file changed (a tag write changes it too);
the report marks it ``stale`` until the user sets it again or clears it.

One shared connection behind one lock: the scan writes ~2 rows/s, the report
reads all rows once per refresh - contention is irrelevant at that rate.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from platformdirs import user_data_dir

logger = logging.getLogger("QUALITY_AUDIT")

_APP_DIRNAME = "MusicLibraryManager"
_DB_FILENAME = "quality_audit.db"
ENV_DB_PATH = "LMS_QUALITY_DB"
SCHEMA_VERSION = 1

_lock = threading.RLock()
_conn: sqlite3.Connection | None = None
_conn_path: Path | None = None
_version = 0  # bumped on every write; report cache key

_SCHEMA = """
CREATE TABLE IF NOT EXISTS measurements (
    path             TEXT PRIMARY KEY,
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
    tier       TEXT NOT NULL,
    note       TEXT NOT NULL DEFAULT '',
    size       INTEGER,
    mtime_ns   INTEGER,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def db_path() -> Path:
    pinned = os.environ.get(ENV_DB_PATH)
    if pinned:
        return Path(pinned)
    return Path(user_data_dir(_APP_DIRNAME, appauthor=False, roaming=False)) / _DB_FILENAME


def path_key(path: str) -> str:
    """Store key of a file path: one spelling per file on this OS."""
    return os.path.normcase(os.path.normpath(path))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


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
    conn.execute(
        "INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)",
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
    "path, size, mtime_ns, measure_version, measured_at, elapsed_ms, probe, source, "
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
) -> None:
    with _lock:
        conn = _connect()
        conn.execute(
            "INSERT OR REPLACE INTO measurements(path, size, mtime_ns, measure_version, "
            "measured_at, elapsed_ms, probe, source, encoder, decode, profile, "
            "analysis_version, analysis) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                key,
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


def set_override(key: str, tier: str, note: str, size: int | None, mtime_ns: int | None) -> None:
    with _lock:
        conn = _connect()
        conn.execute(
            "INSERT OR REPLACE INTO overrides(path, tier, note, size, mtime_ns, created_at) "
            "VALUES (?,?,?,?,?,?)",
            (key, tier, note, size, mtime_ns, _now()),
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
            .execute("SELECT path, tier, note, size, mtime_ns, created_at FROM overrides")
            .fetchall()
        )
    return {r["path"]: dict(r) for r in rows}
