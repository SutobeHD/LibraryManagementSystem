"""Library audit for popularity normalisation (underground-mainstream T7, OQ2/OQ12).

Two measurements decide how ``app/popularity_engine.py`` normalises:

* **Genre coverage + cluster histogram** — coverage < 0.50 keeps the ECDF
  library-wide only; 0.50-0.80 is hybrid; >= 0.80 makes genre-aware the default.
  A genre cluster only gets its own ECDF once it holds ``min_genre_cluster`` samples.
* **ISRC coverage per source** — sizes the ISRC-first vs fuzzy match split for M2.

Pure: the caller passes the track mapping (``app.database.db.tracks`` in the app),
nothing here touches the network or ``master.db``. The result is emitted as
``popularity_audit.json`` next to ``popularity.sqlite`` and re-used for 24 h.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

AUDIT_VERSION = 1
AUDIT_FILENAME = "popularity_audit.json"
AUDIT_MAX_AGE_SECONDS = 86_400
#: Below this genre coverage the genre-aware ECDF is off (half the library untagged).
GENRE_AWARE_MIN_COVERAGE = 0.50
#: At or above this coverage genre-aware is the default, library-wide only the fallback.
GENRE_DEFAULT_MIN_COVERAGE = 0.80
CLUSTER_HARD_MIN = 100
CLUSTER_SOFT_MIN = 50
TOP_GENRES = 20

_TAIL_PAREN_RE = re.compile(r"\([^)]*\)\s*$")
_WS_RE = re.compile(r"\s+")
_SC_URL_RE = re.compile(r"https?://(?:www\.|m\.)?soundcloud\.com/", re.IGNORECASE)
_STREAMING_PREFIXES = ("soundcloud:", "spotify:", "tidal:", "beatport:")

_REQUIRED_KEYS: dict[str, type | tuple[type, ...]] = {
    "audit_version": int,
    "generated_at": int,
    "total": int,
    "coverage": (int, float),
    "null_count": int,
    "distinct_genres": int,
    "clusters_ge_100": int,
    "clusters_ge_50": int,
    "genre_mode": str,
    "genre_aware": bool,
    "top_genres": dict,
    "isrc": dict,
}
_GENRE_MODES = ("library_only", "hybrid", "genre_default")


def normalize_genre(raw: Any) -> str:
    """``"Techno (Peak Time) "`` → ``"techno"``: lowercase, drop a trailing
    parenthetical, collapse whitespace. Without it ``Techno`` / ``techno`` /
    ``Techno `` fragment into clusters that never reach the size threshold."""
    text = str(raw or "").strip().lower()
    text = _TAIL_PAREN_RE.sub("", text).strip()
    return _WS_RE.sub(" ", text)


def genre_mode(coverage: float) -> str:
    """Decision rule of OQ2 for a measured genre coverage."""
    if coverage < GENRE_AWARE_MIN_COVERAGE:
        return "library_only"
    if coverage < GENRE_DEFAULT_MIN_COVERAGE:
        return "hybrid"
    return "genre_default"


def track_source(track: Mapping[str, Any]) -> str:
    """Where a library track came from, as far as its row tells."""
    path = str(track.get("path") or "").replace("\\", "/").lower()
    for prefix in _STREAMING_PREFIXES:
        if path.startswith(prefix):
            return prefix[:-1]
    if path.startswith(("http://", "https://")):
        return "stream"
    if _SC_URL_RE.search(str(track.get("Comment") or "")) or "/soundcloud/" in path:
        return "soundcloud"
    return "local"


def run_audit(tracks: Mapping[str, Mapping[str, Any]], *, now: float | None = None) -> dict:
    """Genre + ISRC histograms over ``tracks`` (track id → track dict)."""
    genres: Counter[str] = Counter()
    null_count = 0
    by_source: Counter[str] = Counter()
    isrc_by_source: Counter[str] = Counter()
    for track in tracks.values():
        genre = normalize_genre(track.get("Genre"))
        if genre:
            genres[genre] += 1
        else:
            null_count += 1
        source = track_source(track)
        by_source[source] += 1
        if str(track.get("ISRC") or "").strip():
            isrc_by_source[source] += 1

    total = len(tracks)
    coverage = (total - null_count) / total if total else 0.0
    isrc_total = sum(isrc_by_source.values())
    return {
        "audit_version": AUDIT_VERSION,
        "generated_at": int(now if now is not None else time.time()),
        "total": total,
        "coverage": round(coverage, 3),
        "null_count": null_count,
        "distinct_genres": len(genres),
        "clusters_ge_100": sum(1 for c in genres.values() if c >= CLUSTER_HARD_MIN),
        "clusters_ge_50": sum(1 for c in genres.values() if c >= CLUSTER_SOFT_MIN),
        "genre_mode": genre_mode(coverage),
        "genre_aware": coverage >= GENRE_AWARE_MIN_COVERAGE,
        "top_genres": dict(genres.most_common(TOP_GENRES)),
        "isrc": {
            "total": isrc_total,
            "coverage": round(isrc_total / total, 3) if total else 0.0,
            "by_source": {
                src: {
                    "tracks": n,
                    "isrc": isrc_by_source[src],
                    "pct": round(100.0 * isrc_by_source[src] / n, 1) if n else 0.0,
                }
                for src, n in by_source.most_common()
            },
        },
    }


def validate_audit(audit: Any) -> list[str]:
    """Shape errors of an audit document; empty list = valid."""
    if not isinstance(audit, dict):
        return ["audit is not an object"]
    errors: list[str] = []
    for key, kind in _REQUIRED_KEYS.items():
        if key not in audit:
            errors.append(f"missing key {key}")
        elif isinstance(audit[key], bool) and kind is not bool:
            errors.append(f"{key} is a bool")
        elif not isinstance(audit[key], kind):
            errors.append(f"{key} has type {type(audit[key]).__name__}")
    if errors:
        return errors
    if not 0.0 <= float(audit["coverage"]) <= 1.0:
        errors.append("coverage outside 0..1")
    if audit["genre_mode"] not in _GENRE_MODES:
        errors.append(f"genre_mode {audit['genre_mode']!r} unknown")
    if audit["null_count"] > audit["total"]:
        errors.append("null_count > total")
    if any(not isinstance(v, int) or v < 0 for v in audit["top_genres"].values()):
        errors.append("top_genres counts must be non-negative ints")
    by_source = audit["isrc"].get("by_source")
    if not isinstance(by_source, dict):
        errors.append("isrc.by_source missing")
    elif sum(int(s.get("tracks", 0)) for s in by_source.values()) != audit["total"]:
        errors.append("isrc.by_source tracks do not sum to total")
    return errors


def write_audit(audit: dict, path: Path) -> Path:
    """Atomic write (temp file + ``os.replace``), same as ``analysis_cache``'s index."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(audit, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
    return path


def read_audit(path: Path) -> dict | None:
    """The stored audit, or None when missing, unreadable or malformed."""
    try:
        audit = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        logger.warning("op=popularity_audit_read path=%s err=%s", path.name, exc)
        return None
    return audit if not validate_audit(audit) else None


def log_summary(audit: Mapping[str, Any]) -> None:
    """One structured line (``audit_summary`` telemetry) — counts only, no genre names."""
    logger.info(
        "op=popularity_audit_summary total=%d coverage=%.3f genre_mode=%s "
        "clusters_ge_100=%d clusters_ge_50=%d isrc_coverage=%.3f",
        audit["total"],
        audit["coverage"],
        audit["genre_mode"],
        audit["clusters_ge_100"],
        audit["clusters_ge_50"],
        audit["isrc"]["coverage"],
    )


def load_or_run_audit(
    tracks: Mapping[str, Mapping[str, Any]],
    path: Path,
    *,
    max_age: int = AUDIT_MAX_AGE_SECONDS,
    now: float | None = None,
) -> dict:
    """Cached audit when younger than ``max_age`` and the library size is unchanged;
    otherwise a fresh run, written to ``path``."""
    ts = now if now is not None else time.time()
    cached = read_audit(path)
    if (
        cached is not None
        and ts - cached["generated_at"] < max_age
        and cached["total"] == len(tracks)
    ):
        return cached
    audit = run_audit(tracks, now=ts)
    try:
        write_audit(audit, path)
    except OSError as exc:
        logger.warning("op=popularity_audit_write path=%s err=%s", path.name, exc)
    log_summary(audit)
    return audit
