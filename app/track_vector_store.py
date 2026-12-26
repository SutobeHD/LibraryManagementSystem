"""Own SQLite store of the sound vectors (``track_vectors.db``), never Rekordbox's ``master.db``.

Lives in the app's user-data dir beside ``quality_audit.db`` and ``auth.db``;
``LMS_TRACK_VECTORS_DB=<file>`` pins the location (tests, PC runs on a library copy).

Rows are keyed by the normalised file path, not by the Rekordbox track ID: the analysis
knows only the file, and a re-imported track gets a new ID but keeps its vector. Each row
carries the file's size and mtime at analysis time and the ``vector_version`` that built it.

The analysis runs in several worker processes, so every call opens its own connection (WAL,
busy timeout) and SQLite does the locking: safe across threads and processes, and nothing is
shared through a fork. Other owners may add sibling tables to the file, so there is no
file-wide version key.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from platformdirs import user_data_dir

from .track_vector_builder import SLICE_DIMS, VECTOR_VERSION

logger = logging.getLogger(__name__)

_APP_DIRNAME = "MusicLibraryManager"
_DB_FILENAME = "track_vectors.db"
ENV_DB_PATH = "LMS_TRACK_VECTORS_DB"
_BUSY_TIMEOUT_S = 10.0
#: On disk: little-endian float32, whatever the machine.
_DTYPE = np.dtype("<f4")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS track_vectors (
    path            TEXT    PRIMARY KEY,
    size            INTEGER NOT NULL,
    mtime_ns        INTEGER NOT NULL,
    mfcc_blob       BLOB    NOT NULL,
    chroma_blob     BLOB    NOT NULL,
    spectral_blob   BLOB    NOT NULL,
    dynamics_blob   BLOB    NOT NULL,
    vector_version  INTEGER NOT NULL,
    computed_at     INTEGER NOT NULL
)
"""
_BLOBS = "mfcc_blob, chroma_blob, spectral_blob, dynamics_blob"


@dataclass(frozen=True)
class VectorTable:
    """All vectors of one version: row ``i`` of every matrix belongs to ``paths[i]``."""

    paths: list[str]
    slices: dict[str, np.ndarray]


def db_path() -> Path:
    pinned = os.environ.get(ENV_DB_PATH)
    if pinned:
        return Path(pinned)
    return Path(user_data_dir(_APP_DIRNAME, appauthor=False, roaming=False)) / _DB_FILENAME


def path_key(path: str | Path) -> str:
    """Store key of a file path: one spelling per file on this OS."""
    return os.path.normcase(os.path.abspath(path))


def _set_wal(conn: sqlite3.Connection) -> None:
    """Switch a new file to WAL (the mode stays in the file, later calls only read it).

    SQLite does not apply the busy timeout to this switch: when several workers meet at a
    new file, all but one get "database is locked" at once. Hence the retry.
    """
    deadline = time.monotonic() + _BUSY_TIMEOUT_S
    while True:
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            return
        except sqlite3.OperationalError as e:
            if "locked" not in str(e) or time.monotonic() > deadline:
                raise
            time.sleep(0.02)


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=_BUSY_TIMEOUT_S)
    try:
        conn.row_factory = sqlite3.Row
        _set_wal(conn)
        conn.execute("PRAGMA synchronous=NORMAL")
        with conn:
            conn.execute(_SCHEMA)
            yield conn
    finally:
        conn.close()


def _checked_blobs(slices: Mapping[str, np.ndarray]) -> list[bytes]:
    if set(slices) != set(SLICE_DIMS):
        raise ValueError(f"expected the slices {sorted(SLICE_DIMS)}, got {sorted(slices)}")
    blobs = []
    for name, dim in SLICE_DIMS.items():
        arr = np.asarray(slices[name], dtype=_DTYPE)
        if arr.shape != (dim,):
            raise ValueError(f"slice {name}: expected shape ({dim},), got {arr.shape}")
        if not np.all(np.isfinite(arr)):
            raise ValueError(f"slice {name}: NaN or infinite value")
        blobs.append(arr.tobytes())
    return blobs


def _slices(row: sqlite3.Row) -> dict[str, np.ndarray] | None:
    """The slices of a row, None when a blob does not have its length."""
    blobs = {name: row[f"{name}_blob"] for name in SLICE_DIMS}
    if any(len(blobs[name]) != dim * _DTYPE.itemsize for name, dim in SLICE_DIMS.items()):
        return None
    return {n: np.frombuffer(b, dtype=_DTYPE).astype(np.float32) for n, b in blobs.items()}


def put(path: str | Path, slices: Mapping[str, np.ndarray], version: int = VECTOR_VERSION) -> None:
    """Store (or replace) the vector of an existing file, all four slices in one statement.

    Raises ``ValueError`` for a wrong slice set, shape or a non-finite value, ``OSError``
    when the file is gone.
    """
    blobs = _checked_blobs(slices)
    st = os.stat(path)
    with _connect() as conn:
        conn.execute(
            f"INSERT OR REPLACE INTO track_vectors(path, size, mtime_ns, {_BLOBS}, "
            "vector_version, computed_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (path_key(path), st.st_size, st.st_mtime_ns, *blobs, version, int(time.time())),
        )


def get(path: str | Path, version: int = VECTOR_VERSION) -> dict[str, Any] | None:
    """``{slices, size, mtime_ns, computed_at}`` of one file, None without a usable row."""
    with _connect() as conn:
        row = conn.execute(
            f"SELECT size, mtime_ns, computed_at, {_BLOBS} FROM track_vectors "
            "WHERE path = ? AND vector_version = ?",
            (path_key(path), version),
        ).fetchone()
    slices = None if row is None else _slices(row)
    if slices is None:
        return None
    return {"slices": slices, **{k: row[k] for k in ("size", "mtime_ns", "computed_at")}}


def bulk_load(version: int = VECTOR_VERSION) -> VectorTable:
    """Every vector of ``version`` as one float32 matrix per slice, ordered by path."""
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT path, {_BLOBS} FROM track_vectors WHERE vector_version = ? ORDER BY path",
            (version,),
        ).fetchall()
    good = [(r["path"], s) for r in rows if (s := _slices(r)) is not None]
    if len(good) < len(rows):
        logger.warning("op=vector_bulk_load damaged_rows=%d", len(rows) - len(good))
    return VectorTable(
        paths=[p for p, _ in good],
        slices={
            name: np.array([s[name] for _, s in good], dtype=np.float32).reshape(-1, dim)
            for name, dim in SLICE_DIMS.items()
        },
    )


def delete(path: str | Path) -> bool:
    """Forget one file. True when there was a row."""
    with _connect() as conn:
        cur = conn.execute("DELETE FROM track_vectors WHERE path = ?", (path_key(path),))
        return cur.rowcount > 0
