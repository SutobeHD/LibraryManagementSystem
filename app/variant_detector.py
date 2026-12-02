"""variant_detector — title-only variant classifier + clusterer (M1).

Classifies each track's variant label (radio/extended/remix/...) and links tracks
that are versions of the same work, persisting the result in the ``variants.db``
sidecar. Consumes the shared parsing API from ``app.external_track_match``
(``parse_version_tag`` / ``extract_title_stem``) — does NOT fork it.

M1 is title-only (no network, no new dep, <5s for 30k tracks). Reads already-loaded
``master.db`` rows passed in by the caller (no rbox interaction); writes only the
sidecar, guarded by a module-private ``_variants_db_write_lock`` (NOT the global
``master.db`` lock). M2 adds the Rust-fingerprint cluster pass; M3 adds AcoustID/MB.

Scoring (analysis-remix-detector OQ2/OQ3 + Findings 2026-05-15):
- classify: ``parse_version_tag`` label; untagged → ``original`` (recall floor).
- cluster: shared ``normalised_root``; same artist → confidence ``0.75`` (auto-group),
  artist mismatch (cross-artist remix) → ``0.55`` (suggestion).
- canonical picker: +0.3 original/unsuffixed, +0.2 earliest release, +0.1 shortest
  title; user-pinned ``is_canonical`` overrides; tiebreak lowest track id.

Rows (``source='title-regex'``), one per scanned track:
- cluster member: ``parent_track_id`` = the canonical, confidence 0.75 / 0.55;
- cluster canonical: ``parent_track_id`` NULL, confidence = best member edge;
- no other version: ``parent_track_id`` NULL, confidence 0.0 (no relation).
A user pin is its own row (``source='user-pin'``, ``is_canonical=1``) so a full
rescan, which replaces every ``title-regex`` row, keeps it.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
import uuid
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from app import external_track_match as etm
from app import variant_schema

logger = logging.getLogger(__name__)

#: Auto-group floor: same (root, artist). 0.5-0.74 = suggestion, <0.5 hidden.
CONFIDENCE_SAME_ARTIST = 0.75
CONFIDENCE_ROOT_ONLY = 0.55
#: A track's own row when no other version shares its root: no relation to show.
CONFIDENCE_UNLINKED = 0.0
CONFIDENCE_PIN = 1.0
SOURCE_TITLE = "title-regex"
SOURCE_PIN = "user-pin"

_variants_db_write_lock = threading.RLock()
_DB_PATH: Path | None = None
_MIGRATED: set[str] = set()

_INSERT_SQL = (
    "INSERT INTO track_variants "
    "(track_id, variant_label, normalised_root, remixer, parent_track_id, "
    "confidence, source, computed_at, is_canonical) "
    "VALUES (:track_id, :variant_label, :normalised_root, :remixer, "
    ":parent_track_id, :confidence, :source, :computed_at, :is_canonical)"
)


def _db_path(db_path: Path | None = None) -> Path:
    """Resolve the sidecar path. Explicit arg wins (tests); else lazy MUSIC_DIR."""
    global _DB_PATH
    if db_path is not None:
        return db_path
    if _DB_PATH is None:
        from app.config import MUSIC_DIR

        MUSIC_DIR.mkdir(parents=True, exist_ok=True)
        _DB_PATH = MUSIC_DIR / "variants.db"
    return _DB_PATH


def sidecar_path(db_path: Path | None = None) -> Path:
    """The sidecar file a call with ``db_path`` reads and writes."""
    return _db_path(db_path)


def _conn(db_path: Path | None = None) -> sqlite3.Connection:
    """Open the sidecar; the schema is created/migrated on a path's first open."""
    path = _db_path(db_path)
    key = str(path.resolve())
    if not path.exists():
        _MIGRATED.discard(key)
    c = sqlite3.connect(str(path), check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA synchronous=NORMAL")
    if key not in _MIGRATED:
        with _variants_db_write_lock:
            variant_schema.migrate(c)
            _MIGRATED.add(key)
    return c


@contextmanager
def _session(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    """One connection, committed on success, rolled back on error, always closed."""
    c = _conn(db_path)
    try:
        yield c
        c.commit()
    except BaseException:
        c.rollback()
        raise
    finally:
        c.close()


def init(db_path: Path | None = None) -> None:
    """Create/migrate the sidecar schema. Safe to call repeatedly."""
    with _variants_db_write_lock, _session(db_path) as c:
        variant_schema.migrate(c)


# ── Classification (pure, title-only) ──────────────────────────────────────────


def _primary_artist(artist: str) -> str:
    """Normalised primary-artist key for clustering (collab markers preserved)."""
    return etm.normalize_title(artist or "", nfd_fold=True)


def _track_id(track: dict[str, Any]) -> str | None:
    """The track's library id as a string (``ID``), or None when it has none."""
    raw = track.get("ID")
    if raw is None:
        return None
    text = str(raw).strip()
    return text or None


def _id_key(value: Any) -> tuple[int, int, str]:
    """Sort key: numeric ids by value (``"9"`` before ``"10"``), others after, by text."""
    text = "" if value is None else str(value).strip()
    if text.isdigit():
        return (0, int(text), "")
    return (1, 0, text)


def classify_track(track: dict[str, Any]) -> dict[str, Any]:
    """Classify one track row → a ``track_variants``-shaped dict (not yet persisted).

    ``track`` needs ``ID``/``Title``/``Artist`` (Rekordbox shape). Untagged titles
    classify as ``original`` (recall floor) with ``remixer=None``.
    """
    title = track.get("Title") or ""
    tag = etm.parse_version_tag(title)
    label = tag.label if tag is not None else "original"
    remixer = tag.remixer if tag is not None else None
    return {
        "track_id": track.get("ID"),
        "variant_label": label,
        "normalised_root": etm.extract_title_stem(title),
        "remixer": remixer,
        "primary_artist": _primary_artist(track.get("Artist") or ""),
    }


# ── Canonical picker (OQ2) ──────────────────────────────────────────────────────


def _release_year(track: dict[str, Any]) -> int | None:
    """Release year from the library row (``ReleaseYear``; 0 = unknown) or a date."""
    for key in ("ReleaseYear", "ReleaseDate", "Year"):
        raw = track.get(key)
        if raw is None or raw == "":
            continue
        try:
            year = int(str(raw).strip()[:4])
        except (ValueError, TypeError):
            continue
        if year > 0:
            return year
    return None


def pick_canonical(members: list[dict[str, Any]]) -> Any:
    """Return the ``ID`` of the cluster's canonical original (OQ2 order).

    ``members`` are raw track dicts (need ``ID``; optionally ``Title``/``ReleaseYear``/
    ``is_canonical``). User-pinned ``is_canonical`` wins; else weighted score; tiebreak
    lowest id (numeric order). Returns ``None`` only for an empty cluster.
    """
    if not members:
        return None
    pinned = [m for m in members if m.get("is_canonical")]
    if pinned:
        return min(pinned, key=lambda m: _id_key(m.get("ID"))).get("ID")

    years = [y for m in members if (y := _release_year(m)) is not None]
    earliest = min(years) if years else None
    # Members share the title root, so "shortest" compares the whole normalised title.
    lengths = {id(m): len(etm.normalize_title(m.get("Title") or "")) for m in members}
    shortest_len = min(lengths.values())

    def score(m: dict[str, Any]) -> float:
        s = 0.0
        tag = etm.parse_version_tag(m.get("Title") or "")
        if tag is None or tag.label == "original":
            s += 0.3
        if earliest is not None and _release_year(m) == earliest:
            s += 0.2
        if lengths[id(m)] == shortest_len:
            s += 0.1
        return s

    return min(members, key=lambda m: (-score(m), _id_key(m.get("ID")))).get("ID")


# ── Clustering ──────────────────────────────────────────────────────────────────


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _row(
    tid: str,
    c: dict[str, Any],
    parent: str | None,
    confidence: float,
    now: str,
) -> dict[str, Any]:
    return {
        "track_id": tid,
        "variant_label": c["variant_label"],
        "normalised_root": c["normalised_root"],
        "remixer": c["remixer"],
        "parent_track_id": parent,
        "confidence": confidence,
        "source": SOURCE_TITLE,
        "computed_at": now,
    }


def cluster_by_root(
    tracks: Iterable[dict[str, Any]],
    *,
    pinned: Collection[str] = frozenset(),
    include_unlinked: bool = False,
) -> list[dict[str, Any]]:
    """Group tracks sharing a ``normalised_root`` → ``track_variants`` rows.

    Each cluster picks one canonical (``pinned`` ids win); every other member becomes a
    row pointing at it. Confidence ``0.75`` when the member shares the canonical's
    primary artist, ``0.55`` for a cross-artist match (same root, different artist).
    ``include_unlinked`` adds the parent-less rows too: the canonical (confidence = its
    cluster's best edge) and every track with no other version (confidence 0.0) — what
    a scan persists. Ids come back as strings.
    """
    by_id: dict[str, dict[str, Any]] = {}
    for t in tracks:
        tid = _track_id(t)
        if tid is not None:
            by_id[tid] = t
    classified = {tid: classify_track(t) for tid, t in by_id.items()}

    groups: dict[str, list[str]] = defaultdict(list)
    loose: list[str] = []
    for tid, c in classified.items():
        if c["normalised_root"]:
            groups[c["normalised_root"]].append(tid)
        else:
            loose.append(tid)

    now = _now()
    rows: list[dict[str, Any]] = []
    for ids in groups.values():
        if len(ids) < 2:
            loose.extend(ids)
            continue
        canonical = pick_canonical(
            [{**by_id[i], "ID": i, "is_canonical": i in pinned} for i in ids]
        )
        canonical_artist = classified[canonical]["primary_artist"]
        best = CONFIDENCE_UNLINKED
        for tid in ids:
            if tid == canonical:
                continue
            same_artist = classified[tid]["primary_artist"] == canonical_artist
            confidence = CONFIDENCE_SAME_ARTIST if same_artist else CONFIDENCE_ROOT_ONLY
            best = max(best, confidence)
            rows.append(_row(tid, classified[tid], canonical, confidence, now))
        if include_unlinked:
            rows.append(_row(canonical, classified[canonical], None, best, now))
    if include_unlinked:
        rows.extend(_row(t, classified[t], None, CONFIDENCE_UNLINKED, now) for t in loose)
    return rows


# ── Persistence ──────────────────────────────────────────────────────────────────


def _insert_rows(c: sqlite3.Connection, rows: list[dict[str, Any]]) -> None:
    c.executemany(_INSERT_SQL, [{"is_canonical": 0, **r} for r in rows])


def _pinned_ids(c: sqlite3.Connection) -> set[str]:
    cur = c.execute(
        "SELECT track_id FROM track_variants WHERE source = ? AND is_canonical = 1",
        (SOURCE_PIN,),
    )
    return {str(r[0]) for r in cur.fetchall()}


def _row_out(row: sqlite3.Row) -> dict[str, Any]:
    """A stored row as the API returns it: ids as strings (the library's id type)."""
    d = dict(row)
    d["track_id"] = str(d["track_id"])
    if d.get("parent_track_id") is not None:
        d["parent_track_id"] = str(d["parent_track_id"])
    d["is_canonical"] = bool(d.get("is_canonical"))
    return d


def upsert_variant(row: dict[str, Any], *, db_path: Path | None = None) -> None:
    """Insert or replace one row (``track_id, source, parent_track_id``).

    A NULL ``parent_track_id`` never conflicts in SQLite's composite key, so the
    match is NULL-safe (``IS``) and replaced by hand.
    """
    with _variants_db_write_lock, _session(db_path) as c:
        c.execute(
            "DELETE FROM track_variants WHERE track_id = ? AND source = ? AND parent_track_id IS ?",
            (row["track_id"], row["source"], row.get("parent_track_id")),
        )
        _insert_rows(c, [row])


def summarize(rows: list[dict[str, Any]], tracks: int, started: float) -> dict[str, Any]:
    """Counts over ``cluster_by_root(..., include_unlinked=True)`` rows; ms since ``started``."""
    sizes = Counter(r["normalised_root"] for r in rows if r["normalised_root"])
    cluster_sizes = [n for n in sizes.values() if n >= 2]
    edges = [r for r in rows if r["parent_track_id"] is not None]
    return {
        "tracks": tracks,
        "classified": len(rows),
        "clusters": len(cluster_sizes),
        "clustered_tracks": sum(cluster_sizes),
        "largest_cluster": max(cluster_sizes, default=0),
        "edges": len(edges),
        "auto_grouped": sum(1 for r in edges if r["confidence"] >= CONFIDENCE_SAME_ARTIST),
        "suggested": sum(1 for r in edges if r["confidence"] < CONFIDENCE_SAME_ARTIST),
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
    }


def _set_meta(c: sqlite3.Connection, values: dict[str, Any]) -> None:
    c.executemany(
        "INSERT OR REPLACE INTO variant_meta (key, value) VALUES (?, ?)",
        [(k, str(v)) for k, v in values.items()],
    )


def scan(tracks: Iterable[dict[str, Any]], *, db_path: Path | None = None) -> dict[str, Any]:
    """Full title-only scan: replace every ``title-regex`` row in one transaction.

    User pins (``source='user-pin'``) survive and steer the canonical pick. Tracks no
    longer passed in lose their rows. Returns the scan summary (counts + ``elapsed_ms``).
    """
    started = time.perf_counter()
    track_list = list(tracks)
    logger.info("variant.scan.start tracks=%d", len(track_list))
    with _variants_db_write_lock, _session(db_path) as c:
        rows = cluster_by_root(track_list, pinned=_pinned_ids(c), include_unlinked=True)
        c.execute("DELETE FROM track_variants WHERE source = ?", (SOURCE_TITLE,))
        _insert_rows(c, rows)
        summary = summarize(rows, len(track_list), started)
        _set_meta(
            c,
            {
                "last_scan_at": _now(),
                "last_scan_tracks": len(track_list),
                "last_scan_ms": summary["elapsed_ms"],
            },
        )
    logger.info(
        "variant.scan.done tracks=%d clusters=%d edges=%d largest=%d ms=%.1f",
        summary["tracks"],
        summary["clusters"],
        summary["edges"],
        summary["largest_cluster"],
        summary["elapsed_ms"],
    )
    return summary


def rescan_tracks(
    track_ids: Iterable[Any],
    tracks: Iterable[dict[str, Any]],
    *,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Re-cluster only the clusters ``track_ids`` belong to, before and after.

    ``tracks`` is the whole library (the roots of every track decide cluster
    membership). Covers an import (new track joins or founds a cluster), a title
    edit (old and new cluster both rebuilt) and a removal (rows dropped).
    """
    started = time.perf_counter()
    wanted = {t for t in (_track_id({"ID": i}) for i in track_ids) if t is not None}
    by_id: dict[str, dict[str, Any]] = {}
    for t in tracks:
        tid = _track_id(t)
        if tid is not None:
            by_id[tid] = t
    roots = {tid: etm.extract_title_stem(t.get("Title") or "") for tid, t in by_id.items()}

    with _variants_db_write_lock, _session(db_path) as c:
        old_roots: set[str] = set()
        for tid in wanted:
            cur = c.execute(
                "SELECT normalised_root FROM track_variants WHERE source = ? AND track_id = ?",
                (SOURCE_TITLE, tid),
            )
            old_roots.update(r[0] for r in cur.fetchall())
        affected = ({roots[t] for t in wanted if t in roots} | old_roots) - {""}
        members = {tid for tid, root in roots.items() if root in affected}
        scope = members | {t for t in wanted if t in by_id}
        rows = cluster_by_root(
            [by_id[t] for t in scope], pinned=_pinned_ids(c), include_unlinked=True
        )
        c.executemany(
            "DELETE FROM track_variants WHERE source = ? AND normalised_root = ?",
            [(SOURCE_TITLE, r) for r in affected],
        )
        c.executemany(
            "DELETE FROM track_variants WHERE source = ? AND track_id = ?",
            [(SOURCE_TITLE, t) for t in wanted | scope],
        )
        _insert_rows(c, rows)

    sizes = Counter(r["normalised_root"] for r in rows if r["normalised_root"])
    own = [r for r in rows if r["track_id"] in wanted]
    return {
        **summarize(rows, len(wanted), started),
        "affected_roots": len(affected),
        "cluster_size": max((sizes[r["normalised_root"]] for r in own), default=0),
    }


def pin_canonical(
    track_id: Any,
    tracks: Iterable[dict[str, Any]],
    *,
    is_canonical: bool = True,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Pin (or unpin) ``track_id`` as its cluster's canonical original, then rebuild it.

    One pin per cluster: pinning drops the other members' pins. Raises ``KeyError``
    when the track is not in ``tracks``.
    """
    tid = _track_id({"ID": track_id})
    track_list = list(tracks)
    by_id = {t_id: t for t in track_list if (t_id := _track_id(t)) is not None}
    if tid is None or tid not in by_id:
        raise KeyError(f"track {track_id!r} not in library")
    c_info = classify_track(by_id[tid])
    root = c_info["normalised_root"]
    with _variants_db_write_lock, _session(db_path) as c:
        if is_canonical:
            siblings = (
                [
                    t
                    for t, tr in by_id.items()
                    if etm.extract_title_stem(tr.get("Title") or "") == root
                ]
                if root
                else [tid]
            )
            c.executemany(
                "DELETE FROM track_variants WHERE source = ? AND track_id = ?",
                [(SOURCE_PIN, t) for t in siblings],
            )
            _insert_rows(
                c,
                [
                    {
                        **_row(tid, c_info, None, CONFIDENCE_PIN, _now()),
                        "source": SOURCE_PIN,
                        "is_canonical": 1,
                    }
                ],
            )
        else:
            c.execute(
                "DELETE FROM track_variants WHERE source = ? AND track_id = ?", (SOURCE_PIN, tid)
            )
    rescan_tracks([tid], track_list, db_path=db_path)
    cluster = get_track_cluster(tid, db_path=db_path)
    logger.info("variant.pin track=%s is_canonical=%s", tid, is_canonical)
    return {
        "track_id": tid,
        "is_canonical": is_canonical,
        "canonical_track_id": cluster["canonical_track_id"] if cluster else None,
    }


# ── Reads ───────────────────────────────────────────────────────────────────────


def get_variants(track_id: Any, *, db_path: Path | None = None) -> list[dict[str, Any]]:
    """All stored rows for a track (every source), highest confidence first."""
    with _session(db_path) as c:
        rows = c.execute(
            "SELECT * FROM track_variants WHERE track_id = ? ORDER BY confidence DESC",
            (str(track_id),),
        ).fetchall()
    return [_row_out(r) for r in rows]


def _cluster_out(root: str, rows: list[dict[str, Any]], pins: set[str]) -> dict[str, Any]:
    canonical = next((r["track_id"] for r in rows if r["parent_track_id"] is None), None)
    if len(rows) < 2:
        canonical = None
    members = [
        {
            "track_id": r["track_id"],
            "variant_label": r["variant_label"],
            "remixer": r["remixer"],
            "parent_track_id": r["parent_track_id"],
            "confidence": r["confidence"],
            "canonical": r["track_id"] == canonical,
            "pinned": r["track_id"] in pins,
        }
        for r in rows
    ]
    members.sort(key=lambda m: (not m["canonical"], -m["confidence"], _id_key(m["track_id"])))
    return {"normalised_root": root, "canonical_track_id": canonical, "members": members}


def get_cluster(root_key: str, *, db_path: Path | None = None) -> dict[str, Any]:
    """Every scanned track with this title root, canonical first.

    ``{normalised_root, canonical_track_id, members[]}``; ``members`` is empty for an
    unknown root and ``canonical_track_id`` is None unless the root has 2+ tracks.
    """
    if not root_key:
        return {"normalised_root": root_key, "canonical_track_id": None, "members": []}
    with _session(db_path) as c:
        rows = [
            _row_out(r)
            for r in c.execute(
                "SELECT * FROM track_variants WHERE source = ? AND normalised_root = ?",
                (SOURCE_TITLE, root_key),
            ).fetchall()
        ]
        pins = _pinned_ids(c)
    return _cluster_out(root_key, rows, pins)


def get_track_cluster(track_id: Any, *, db_path: Path | None = None) -> dict[str, Any] | None:
    """The cluster of one track (it alone when nothing shares its root); None = unscanned."""
    with _session(db_path) as c:
        own = c.execute(
            "SELECT * FROM track_variants WHERE source = ? AND track_id = ?",
            (SOURCE_TITLE, str(track_id)),
        ).fetchone()
        pins = _pinned_ids(c)
    if own is None:
        return None
    row = _row_out(own)
    if not row["normalised_root"]:
        return _cluster_out("", [row], pins)
    return get_cluster(row["normalised_root"], db_path=db_path)


def stats(*, db_path: Path | None = None) -> dict[str, Any]:
    """Aggregate counters for ``GET /api/variants/stats`` (research doc Telemetry)."""
    with _session(db_path) as c:
        total = c.execute(
            "SELECT COUNT(*) FROM track_variants WHERE source = ?", (SOURCE_TITLE,)
        ).fetchone()[0]
        sizes = [
            r[0]
            for r in c.execute(
                "SELECT COUNT(*) FROM track_variants WHERE source = ? AND normalised_root != '' "
                "GROUP BY normalised_root HAVING COUNT(*) >= 2",
                (SOURCE_TITLE,),
            ).fetchall()
        ]
        edge_conf = c.execute(
            "SELECT confidence, COUNT(*) FROM track_variants WHERE source = ? "
            "AND parent_track_id IS NOT NULL GROUP BY confidence",
            (SOURCE_TITLE,),
        ).fetchall()
        labels = dict(
            c.execute(
                "SELECT variant_label, COUNT(*) FROM track_variants WHERE source = ? "
                "GROUP BY variant_label ORDER BY COUNT(*) DESC",
                (SOURCE_TITLE,),
            ).fetchall()
        )
        sources = dict(
            c.execute("SELECT source, COUNT(*) FROM track_variants GROUP BY source").fetchall()
        )
        meta = dict(c.execute("SELECT key, value FROM variant_meta").fetchall())
    clustered = sum(sizes)
    return {
        "total_classified": total,
        "total_clusters": len(sizes),
        "clustered_tracks": clustered,
        "dedup_hit_rate": round(clustered / total, 4) if total else 0.0,
        "largest_cluster": max(sizes, default=0),
        "auto_grouped_edges": sum(n for conf, n in edge_conf if conf >= CONFIDENCE_SAME_ARTIST),
        "suggested_edges": sum(n for conf, n in edge_conf if conf < CONFIDENCE_SAME_ARTIST),
        "labels": labels,
        "sources_distribution": sources,
        "last_scan_at": meta.get("last_scan_at"),
        "last_scan_tracks": int(meta["last_scan_tracks"]) if "last_scan_tracks" in meta else None,
        "last_scan_ms": float(meta["last_scan_ms"]) if "last_scan_ms" in meta else None,
    }


# ── Scan jobs (POST /api/variants/scan) ─────────────────────────────────────────

_jobs: dict[str, dict[str, Any]] = {}
_jobs_lock = threading.Lock()
_MAX_JOBS = 20


def start_job(total: int) -> str:
    """Register a queued scan job; the oldest beyond ``_MAX_JOBS`` are forgotten."""
    job_id = uuid.uuid4().hex
    with _jobs_lock:
        _jobs[job_id] = {"job_id": job_id, "status": "queued", "total": total, "done": 0}
        while len(_jobs) > _MAX_JOBS:
            _jobs.pop(next(iter(_jobs)))
    return job_id


def _update_job(job_id: str, **fields: Any) -> None:
    with _jobs_lock:
        if job_id in _jobs:
            _jobs[job_id].update(fields)


def get_job(job_id: str) -> dict[str, Any] | None:
    with _jobs_lock:
        job = _jobs.get(job_id)
        return dict(job) if job is not None else None


def run_scan_job(
    job_id: str,
    tracks: list[dict[str, Any]],
    track_ids: list[str] | None = None,
    *,
    db_path: Path | None = None,
) -> None:
    """Background body of a scan job: full scan, or only ``track_ids``' clusters."""
    _update_job(job_id, status="running")
    try:
        if track_ids is None:
            result = scan(tracks, db_path=db_path)
        else:
            result = rescan_tracks(track_ids, tracks, db_path=db_path)
    except Exception as exc:
        logger.error("variant.error.scan job=%s err=%s", job_id, exc, exc_info=True)
        _update_job(job_id, status="error", error=str(exc))
        return
    _update_job(job_id, status="done", done=result["tracks"], result=result)


# ── At-import hook (T-5) ────────────────────────────────────────────────────────


class LibrarySource(Protocol):
    def get_all_tracks(self) -> list[dict[str, Any]]: ...


_hook_pool: ThreadPoolExecutor | None = None


def _hook_executor() -> ThreadPoolExecutor:
    global _hook_pool
    with _jobs_lock:
        if _hook_pool is None:
            _hook_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="variant-hook")
        return _hook_pool


def _run_import_hook(
    track_id: str,
    library: LibrarySource,
    track: dict[str, Any] | None,
    db_path: Path,
) -> dict[str, Any] | None:
    try:
        tracks = list(library.get_all_tracks() or [])
        if track is not None and all(_track_id(t) != track_id for t in tracks):
            tracks.append({**track, "ID": track_id})
        result = rescan_tracks([track_id], tracks, db_path=db_path)
    except Exception as exc:
        logger.warning("variant.error.classify track=%s err=%s", track_id, exc)
        return None
    if result["cluster_size"] >= 2:
        logger.info("variant.dedup.hit track=%s versions=%d", track_id, result["cluster_size"])
    return result


def schedule_import_hook(
    track_id: Any,
    library: LibrarySource,
    *,
    track: dict[str, Any] | None = None,
    db_path: Path | None = None,
) -> Future[dict[str, Any] | None] | None:
    """Classify a just-imported track against the library, off the import thread.

    Returns at once (a Future, or None when it could not be queued) and never raises:
    an import must not fail or wait because of the variant sidecar. ``library`` is read
    in the worker; ``track`` stands in when the library snapshot lacks the new row. The
    sidecar path is fixed here, in the caller's context.
    """
    try:
        path = _db_path(db_path)
        return _hook_executor().submit(_run_import_hook, str(track_id), library, track, path)
    except Exception as exc:
        logger.warning("variant.error.hook track=%s err=%s", track_id, exc)
        return None
