"""Tables of the upgrade finder in the audit's own store (``store.py``, never master.db).

``upgrade_files`` caches the measurement of a candidate file. It is apart from
``measurements`` because those rows belong to library tracks: the report counts them and
``scanner.adopt_moved`` moves them. ``upgrade_candidates`` holds what a scan found per
track, with the user's decision. A decision outlives a rescan while the finding is the
same (an accepted file must be unchanged, too); accepting records the wish only, nothing here or in ``upgrades.py`` swaps a file.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Any, Literal

from . import store

UPGRADE = "upgrade"
DOUBTFUL = "doubtful"
OPEN = "open"
ACCEPTED = "accepted"
REJECTED = "rejected"
State = Literal["open", "accepted", "rejected"]


# ── measurement cache ────────────────────────────────────────────────────────


def get_file(key: str) -> dict[str, Any] | None:
    """Stored measurement of a candidate file, shaped like ``store.get_measurement``."""
    with store._lock:
        r = (
            store._connect()
            .execute(
                "SELECT size, mtime_ns, measure_version, analysis_version, record "
                "FROM upgrade_files WHERE path = ?",
                (key,),
            )
            .fetchone()
        )
    record = store._loads(r["record"]) if r is not None else None
    if not isinstance(record, dict):
        return None
    return {
        **record,
        "size": r["size"],
        "mtime_ns": r["mtime_ns"],
        "measure_version": r["measure_version"],
        "analysis_version": r["analysis_version"],
    }


def put_file(
    key: str, sig: tuple[int, int], versions: tuple[int, int], record: dict[str, Any]
) -> None:
    """Store a measurement; ``versions`` = (MEASURE_VERSION, ANALYSIS_VERSION)."""
    kept = {k: record.get(k) for k in ("probe", "source", "encoder", "decode", "analysis")}
    with store._lock:
        conn = store._connect()
        conn.execute(
            "INSERT OR REPLACE INTO upgrade_files(path, size, mtime_ns, measure_version, "
            "analysis_version, record, measured_at) VALUES (?,?,?,?,?,?,?)",
            (key, *sig, *versions, json.dumps(kept), store._now()),
        )
        conn.commit()


# ── candidates ───────────────────────────────────────────────────────────────


def _row(r: sqlite3.Row) -> dict[str, Any]:
    out = {k: r[k] for k in r.keys()}  # noqa: SIM118 - iterating a Row yields values
    out["facts"] = store._loads(out["facts"]) or {}
    return out


def track_name(artist: str, title: str) -> str:
    return f"{artist} - {title}"


def is_same_track(old: Mapping[str, Any] | sqlite3.Row, path: str, name: str) -> bool:
    """The finding ``old`` belongs to the track with this path and ``track_name``.

    Rekordbox gives a freed track ID to another track, so the ID alone is not the track.
    """
    return store.path_key(old["track_path"]) == store.path_key(path) or old["track_name"] == name


def _still_decided(old: sqlite3.Row, new: dict[str, Any]) -> bool:
    """The decision was about this finding: same track, same verdict, same tier.

    "Accepted" is a yes to that one file, so it needs the unchanged file as well.
    """
    if old["state"] == ACCEPTED and (old["size"], old["mtime_ns"]) != (
        new["size"],
        new["mtime_ns"],
    ):
        return False
    return is_same_track(old, new["track_path"], new["track_name"]) and (
        old["verdict"],
        old["tier"],
    ) == (new["verdict"], new["tier"])


_WRITTEN = (
    "track_path",
    "track_name",
    "track_size",
    "track_mtime_ns",
    "path",
    "size",
    "mtime_ns",
    "verdict",
    "tier",
    "current_tier",
    "score",
    "delta_s",
    "facts",
)
_INSERT = (
    f"INSERT INTO upgrade_candidates({', '.join(_WRITTEN)}, found_at, track_id, path_key) "
    f"VALUES ({', '.join('?' * (len(_WRITTEN) + 3))})"
)
_UPDATE = (
    f"UPDATE upgrade_candidates SET {', '.join(f'{c} = ?' for c in _WRITTEN)}, "
    "found_at = ?, state = ?, decided_at = ? WHERE id = ?"
)


def save(found: dict[str, Any]) -> None:
    """Insert or refresh one finding (keys: ``track_id``, ``path_key`` and ``_WRITTEN``)."""
    values = [json.dumps(found[c]) if c == "facts" else found[c] for c in _WRITTEN]
    with store._lock:
        conn = store._connect()
        old = conn.execute(
            "SELECT * FROM upgrade_candidates WHERE track_id = ? AND path_key = ?",
            (found["track_id"], found["path_key"]),
        ).fetchone()
        if old is None:
            conn.execute(_INSERT, (*values, store._now(), found["track_id"], found["path_key"]))
        else:
            keep = _still_decided(old, found)
            state = (old["state"], old["decided_at"]) if keep else (OPEN, None)
            conn.execute(_UPDATE, (*values, store._now(), *state, old["id"]))
        conn.commit()


def drop_open(folder: str, track_ids: Collection[str] | None, keep: set[tuple[str, str]]) -> int:
    """Remove undecided findings under ``folder`` a complete scan did not find again.

    ``keep``: (track_id, path_key) found or not judged this time. ``track_ids`` limits it
    to the tracks that scan looked at.
    """
    root = Path(store.path_key(folder))
    with store._lock:
        conn = store._connect()
        rows = conn.execute(
            "SELECT id, track_id, path_key FROM upgrade_candidates WHERE state = ?", (OPEN,)
        ).fetchall()
        gone = [
            (r["id"],)
            for r in rows
            if (r["track_id"], r["path_key"]) not in keep
            and (track_ids is None or r["track_id"] in track_ids)
            and Path(r["path_key"]).is_relative_to(root)
        ]
        conn.executemany("DELETE FROM upgrade_candidates WHERE id = ?", gone)
        conn.commit()
    return len(gone)


_FILTER = "(? IS NULL OR state = ?) AND (? IS NULL OR verdict = ?) AND (? IS NULL OR track_id = ?)"


def find(
    *,
    state: str | None = None,
    verdict: str | None = None,
    track_id: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> tuple[int, list[dict[str, Any]]]:
    """Matching findings: total and one page, worst tracks and best candidates first."""
    args = (state, state, verdict, verdict, track_id, track_id)
    with store._lock:
        conn = store._connect()
        total = conn.execute(
            f"SELECT COUNT(*) FROM upgrade_candidates WHERE {_FILTER}", args
        ).fetchone()[0]
        rows = conn.execute(
            f"SELECT * FROM upgrade_candidates WHERE {_FILTER} "
            "ORDER BY current_tier DESC, track_name, track_id, tier, score DESC, id "
            "LIMIT ? OFFSET ?",
            (*args, limit, offset),
        ).fetchall()
    return int(total), [_row(r) for r in rows]


def get(candidate_id: int) -> dict[str, Any] | None:
    with store._lock:
        r = (
            store._connect()
            .execute("SELECT * FROM upgrade_candidates WHERE id = ?", (candidate_id,))
            .fetchone()
        )
    return None if r is None else _row(r)


def counts() -> dict[str, dict[str, int]]:
    """``{verdict: {state: n}}`` over all findings."""
    out = {v: {OPEN: 0, ACCEPTED: 0, REJECTED: 0} for v in (UPGRADE, DOUBTFUL)}
    with store._lock:
        rows = (
            store._connect()
            .execute("SELECT verdict, state, COUNT(*) FROM upgrade_candidates GROUP BY 1, 2")
            .fetchall()
        )
    for verdict, state, n in rows:
        out.setdefault(verdict, {})[state] = n
    return out


def decide(candidate_id: int, state: State) -> bool:
    """Record the user's decision; False when the finding is gone.

    A track takes one file: accepting one reopens the other accepted one of the track.
    """
    decided_at = None if state == OPEN else store._now()
    with store._lock:
        conn = store._connect()
        if state == ACCEPTED:
            conn.execute(
                "UPDATE upgrade_candidates SET state = ?, decided_at = NULL WHERE state = ? "
                "AND id <> ? AND track_id = (SELECT track_id FROM upgrade_candidates WHERE id = ?)",
                (OPEN, ACCEPTED, candidate_id, candidate_id),
            )
        done = conn.execute(
            "UPDATE upgrade_candidates SET state = ?, decided_at = ? WHERE id = ?",
            (state, decided_at, candidate_id),
        ).rowcount
        conn.commit()
    return done > 0
