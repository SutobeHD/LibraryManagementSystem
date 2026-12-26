"""``track_suggestions.db``: search cache, SoundCloud hits and the user's decisions.

Lives in the app's user-data dir beside ``quality_audit.db``, never in Rekordbox's
``master.db``. ``LMS_SUGGESTIONS_DB=<file>`` pins the location (tests).

``searches`` is the cache: one row per track and source with the query it was made for. An
empty answer is asked again after 7 days, a useful one after 30. A re-tagged track has
another query and is searched again. ``candidates`` holds what came back, without a score:
the list scores on read, so a corrected title or new weights apply at once.
``decisions`` is no cache: "not this one" survives every new search.

``kind`` keeps room for the remix detector, which plans to share this file.
"""

from __future__ import annotations

import hashlib
import logging
import os
import sqlite3
import threading
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

from platformdirs import user_data_dir

from app.external_track_match import Candidate

logger = logging.getLogger("EXTENDED_FINDER")

_APP_DIRNAME = "MusicLibraryManager"
_DB_FILENAME = "track_suggestions.db"
ENV_DB_PATH = "LMS_SUGGESTIONS_DB"
SCHEMA_VERSION = 1
KIND = "extended"
TTL_FOUND = timedelta(days=30)
TTL_EMPTY = timedelta(days=7)

Decision = Literal["dismissed", "accepted"]

_lock = threading.RLock()
_conn: sqlite3.Connection | None = None
_conn_path: Path | None = None

_SCHEMA = """
CREATE TABLE IF NOT EXISTS searches (
    kind        TEXT NOT NULL,
    track_id    TEXT NOT NULL,
    source      TEXT NOT NULL,
    query_hash  TEXT NOT NULL,
    searched_at TEXT NOT NULL,
    expires_at  TEXT NOT NULL,
    hits        INTEGER NOT NULL,
    PRIMARY KEY (kind, track_id, source)
);
CREATE TABLE IF NOT EXISTS candidates (
    kind       TEXT NOT NULL,
    track_id   TEXT NOT NULL,
    source     TEXT NOT NULL,
    source_id  TEXT NOT NULL,
    title      TEXT NOT NULL,
    artist     TEXT NOT NULL,
    duration_s REAL,
    url        TEXT NOT NULL,
    found_at   TEXT NOT NULL,
    PRIMARY KEY (kind, track_id, source, source_id)
);
CREATE TABLE IF NOT EXISTS decisions (
    kind       TEXT NOT NULL,
    track_id   TEXT NOT NULL,
    source     TEXT NOT NULL,
    source_id  TEXT NOT NULL,
    state      TEXT NOT NULL,
    decided_at TEXT NOT NULL,
    PRIMARY KEY (kind, track_id, source, source_id)
);
CREATE TABLE IF NOT EXISTS schema_meta (version INTEGER NOT NULL);
"""


class StoreError(RuntimeError):
    """The suggestion store cannot be opened, read or written."""


def db_path() -> Path:
    pinned = os.environ.get(ENV_DB_PATH)
    if pinned:
        return Path(pinned)
    return Path(user_data_dir(_APP_DIRNAME, appauthor=False, roaming=False)) / _DB_FILENAME


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _open() -> sqlite3.Connection:
    """The shared connection, reopened when the pinned path changes. Hold ``_lock``."""
    global _conn, _conn_path
    path = db_path()
    if _conn is not None and _conn_path == path:
        return _conn
    close()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False, timeout=10)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(_SCHEMA)
        row = conn.execute("SELECT version FROM schema_meta").fetchone()
        if row is None:
            conn.execute("INSERT INTO schema_meta (version) VALUES (?)", (SCHEMA_VERSION,))
            conn.commit()
        elif row[0] > SCHEMA_VERSION:
            raise StoreError(f"{path.name} was written by a newer version of the app")
    except (sqlite3.Error, StoreError):
        conn.close()
        raise
    _conn, _conn_path = conn, path
    return conn


def close() -> None:
    """Close the shared connection (tests, app exit)."""
    global _conn, _conn_path
    with _lock:
        if _conn is not None:
            _conn.close()
        _conn = _conn_path = None


def _run(work: Sequence[tuple[str, Sequence[object]]]) -> None:
    """Execute all statements in one transaction.

    Raises:
        StoreError: nothing was written.
    """
    with _lock:
        try:
            with _open() as conn:
                for sql, params in work:
                    conn.execute(sql, params)
        except (sqlite3.Error, OSError) as exc:
            logger.error("op=extended_store state=write_failed err=%s", exc)
            raise StoreError(str(exc)) from exc


def _rows(sql: str, params: Sequence[object] = ()) -> list[tuple]:
    with _lock:
        try:
            return _open().execute(sql, params).fetchall()
        except (sqlite3.Error, OSError) as exc:
            logger.error("op=extended_store state=read_failed err=%s", exc)
            raise StoreError(str(exc)) from exc


def query_hash(query: str) -> str:
    """Cache key of a search text."""
    return hashlib.sha256(query.casefold().encode("utf-8")).hexdigest()[:32]


def fresh_searches(source: str) -> dict[str, str]:
    """track_id → query hash of every search whose answer still counts."""
    rows = _rows(
        "SELECT track_id, query_hash FROM searches WHERE kind = ? AND source = ? AND expires_at > ?",
        (KIND, source, _now().isoformat()),
    )
    return dict(rows)


def searched_at(source: str) -> dict[str, str]:
    """track_id → time of the last search."""
    sql = "SELECT track_id, searched_at FROM searches WHERE kind = ? AND source = ?"
    return dict(_rows(sql, (KIND, source)))


def save_search(track_id: str, source: str, query: str, found: Sequence[Candidate]) -> None:
    """Replace what is known about one track at one source. Decisions stay."""
    now = _now()
    expires = now + (TTL_FOUND if found else TTL_EMPTY)
    key = (KIND, track_id, source)
    work: list[tuple[str, Sequence[object]]] = [
        ("DELETE FROM candidates WHERE kind = ? AND track_id = ? AND source = ?", key),
        (
            "INSERT OR REPLACE INTO searches VALUES (?, ?, ?, ?, ?, ?, ?)",
            (*key, query_hash(query), now.isoformat(), expires.isoformat(), len(found)),
        ),
    ]
    work += [
        (
            "INSERT OR REPLACE INTO candidates VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (*key, c.source_id, c.title, c.artist, c.duration_s, c.url or "", now.isoformat()),
        )
        for c in found
    ]
    _run(work)


def candidates(track_id: str | None = None) -> dict[str, list[Candidate]]:
    """Stored hits per track, for one track or all."""
    sql = "SELECT track_id, source, source_id, title, artist, duration_s, url FROM candidates"
    rows = _rows(
        sql + " WHERE kind = ? AND (? IS NULL OR track_id = ?) ORDER BY track_id, source_id",
        (KIND, track_id, track_id),
    )
    out: dict[str, list[Candidate]] = {}
    for tid, source, source_id, title, artist, duration_s, url in rows:
        out.setdefault(tid, []).append(
            Candidate(source, source_id, title, artist, duration_s, url=url)
        )
    return out


def decisions() -> dict[tuple[str, str, str], str]:
    """(track_id, source, source_id) → ``dismissed`` / ``accepted``."""
    sql = "SELECT track_id, source, source_id, state FROM decisions WHERE kind = ?"
    return {(t, s, i): state for t, s, i, state in _rows(sql, (KIND,))}


def decide(track_id: str, source: str, source_id: str, state: Decision | None) -> None:
    """Remember the user's answer to one hit; ``None`` takes it back."""
    key = (KIND, track_id, source, source_id)
    if state is None:
        where = "kind = ? AND track_id = ? AND source = ? AND source_id = ?"
        _run([(f"DELETE FROM decisions WHERE {where}", key)])
    else:
        sql = "INSERT OR REPLACE INTO decisions VALUES (?, ?, ?, ?, ?, ?)"
        _run([(sql, (*key, state, _now().isoformat()))])
