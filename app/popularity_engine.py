"""Popularity sidecar engine — SoundCloud-only at M1 (underground-mainstream T1-T10).

Estimates a track's cross-platform popularity (underground ↔ mainstream) and
caches it per (track_id, platform) in a sidecar SQLite DB, so a cold 30k-track
scan (hours-scale) runs once and later reads are O(1) until the TTL expires.

Storage: ``~/.cache/rb_editor_pro/popularity/popularity.sqlite`` (XDG-cache
convention, mirrors ``app/analysis_cache.py:44``). Sidecar — NOT Rekordbox
``master.db`` (Pioneer hardware rejects unknown columns silently), so no
``_db_write_lock`` and ``rm popularity.sqlite`` is a clean reset.

Layers:

* Store (T1-T3) — ``PopularityStore``: WAL sidecar, migrate-on-open, CRUD.
* Math (T4) — ``log10(1 + count)`` + empirical CDF per platform (library-wide, or
  per genre cluster when the audit allows it), bands. Spotify's ``popularity`` is a
  platform-internal 0-100 rank, not a playcount: it skips log10 + ECDF and enters as
  ``raw / 100`` (carve-out live from day one, although M1 fetches SoundCloud only).
* Aggregate (T5) — weighted mean, weights from ``settings.json``
  (``popularity_weights``, default SoundCloud 0.80 / Spotify 0.20 / Last.fm 0 /
  Beatport 0). Platforms without data drop out; nothing needs Spotify keys.
* SoundCloud lookup — the track's own SoundCloud URL in its Comment resolves
  exactly (``permalink``); otherwise one ``/tracks?q=`` search page is fuzzy-matched
  at 0.80 (``external_track_match``) with a 10 s duration veto (``fuzzy``). No match
  is cached as a ``none`` row so the TTL also holds back misses.
* Service — per-track read / refresh and the single-flight background scan the
  routes in ``app/main.py`` call; counters flushed as ``op=popularity_telemetry``.

The library and the settings are passed in (``app.database.db.tracks``,
``SettingsManager.load()``); this module imports neither ``app.database`` nor
``app.main``. Every outbound call goes through a host allowlist
(``ALLOWED_HOSTS``). Never logged: raw playcounts, titles, tokens.
"""

from __future__ import annotations

import bisect
import logging
import math
import re
import sqlite3
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import requests

from . import external_track_match as etm
from . import popularity_audit
from .soundcloud_api import (
    SC_API_BASE,
    SC_PAGE_SLEEP_SECONDS,
    AuthExpiredError,
    CallBudget,
    NotFoundError,
    RateLimitError,
    SoundCloudPlaylistAPI,
    _sc_get,
)
from .soundcloud_auth import TransientRefreshError

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
DEFAULT_TTL_SECONDS = 86_400  # 24h for SC; per-platform override at M2
Platform = Literal["soundcloud", "spotify", "lastfm", "beatport"]

PLATFORMS: tuple[str, ...] = ("soundcloud", "spotify", "lastfm", "beatport")
#: Refresh cadence per platform (OQ5): SoundCloud daily, the rest weekly.
PLATFORM_TTL_SECONDS: dict[str, int] = {
    "soundcloud": DEFAULT_TTL_SECONDS,
    "spotify": 7 * DEFAULT_TTL_SECONDS,
    "lastfm": 7 * DEFAULT_TTL_SECONDS,
    "beatport": 7 * DEFAULT_TTL_SECONDS,
}
#: Spotify ``popularity`` is a recency-weighted 0-100 rank, not a playcount. log10 +
#: library ECDF over it is a percentile of a percentile (collapses toward 0.5).
RAW_PCT_PLATFORMS: frozenset[str] = frozenset({"spotify"})

DEFAULT_WEIGHTS: dict[str, float] = {
    "soundcloud": 0.80,
    "spotify": 0.20,
    "lastfm": 0.0,
    "beatport": 0.0,
}
#: Fetched when settings name none. M1 has a SoundCloud adapter only; the others
#: join as their adapters land (M2) — until then they are simply not fetched.
DEFAULT_PLATFORMS: tuple[str, ...] = ("soundcloud", "spotify", "lastfm")
DEFAULT_BANDS: dict[str, float] = {"underground_max": 0.25, "niche_max": 0.55, "rising_max": 0.75}
BAND_KEYS: tuple[str, ...] = ("underground_max", "niche_max", "rising_max")
BAND_UNKNOWN = "unknown"
DEFAULT_MIN_GENRE_CLUSTER = 100
#: Below ~30 samples one track flips a band (OQ12): the setting is clamped here.
MIN_GENRE_CLUSTER_FLOOR = 30

#: Cross-platform fuzzy threshold (OQ7): a wrong track's playcount poisons the score
#: worse than a miss, so stricter than the within-SoundCloud sync matcher (0.65).
FUZZY_MATCH_THRESHOLD = 0.80
#: A candidate whose length differs by more than this is another cut of the track.
DURATION_VETO_SECONDS = 10.0
SC_SEARCH_LIMIT = 10
#: Threat model S/I: popularity talks to these hosts and nowhere else.
ALLOWED_HOSTS: frozenset[str] = frozenset({"api.soundcloud.com"})

_SC_TRACK_URL_RE = re.compile(
    r"https?://(?:www\.|m\.)?soundcloud\.com/([A-Za-z0-9_-]+)/([A-Za-z0-9_-]+)(/s-[A-Za-z0-9]+)?",
    re.IGNORECASE,
)
# Second path segments that name a page of the user, not a track.
_SC_NON_TRACK_SEGMENTS = frozenset(
    {
        "sets",
        "likes",
        "tracks",
        "reposts",
        "albums",
        "popular-tracks",
        "followers",
        "following",
        "comments",
        "spotlight",
        "toptracks",
    }
)
# "Artist - Title" uploads (labels, channels) carry the artist in the title.
_TITLE_ARTIST_SPLIT_RE = re.compile(r"\s+[-–—]\s+")  # noqa: RUF001 - real title separators


def _default_db_path() -> Path:
    p = Path.home() / ".cache" / "rb_editor_pro" / "popularity" / "popularity.sqlite"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


class PopularityStore:
    """Per-track per-platform popularity sidecar. SQLite WAL, threadsafe writes."""

    def __init__(self, db_path: Path | None = None):
        self._db_path = db_path or _default_db_path()
        self._lock = threading.Lock()
        # Bumped on every write; keys the in-memory ECDF cache of PopularityService.
        self._version = 0
        self._init_schema()

    @property
    def db_path(self) -> Path:
        return self._db_path

    @property
    def version(self) -> int:
        return self._version

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """Per-call WAL connection with Row factory; commits on clean exit."""
        conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    # ── Schema + migrate-on-open framework (T1 + T2) ──────────────────────────

    def _init_schema(self) -> None:
        """Create tables if absent, then migrate forward to ``SCHEMA_VERSION``.

        Migrate-on-open contract: read ``popularity_meta.schema_version`` and run
        ``_migrate_vN_to_vN+1`` until current. Each migration is an idempotent
        transaction. A fresh DB is stamped at the current version directly.
        """
        with self._connect() as c:
            c.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS popularity (
                  track_id TEXT NOT NULL, platform TEXT NOT NULL,
                  raw_count INTEGER, log_count REAL, percentile REAL,
                  fetched_at INTEGER NOT NULL,
                  match_method TEXT, match_confidence REAL,
                  PRIMARY KEY (track_id, platform)
                );
                CREATE INDEX IF NOT EXISTS ix_pop_fetched ON popularity(fetched_at);
                CREATE TABLE IF NOT EXISTS popularity_meta (
                  key TEXT PRIMARY KEY, value TEXT NOT NULL
                );
                """
            )
            row = c.execute(
                "SELECT value FROM popularity_meta WHERE key = 'schema_version'"
            ).fetchone()
            current = int(row["value"]) if row is not None else 0

        if current == 0:
            # Fresh DB (tables just created at the current shape) — stamp directly.
            self._set_schema_version(SCHEMA_VERSION)
            return
        if current < SCHEMA_VERSION:
            self._migrate(current)
        elif current > SCHEMA_VERSION:
            logger.warning(
                "popularity DB schema_version=%d newer than code SCHEMA_VERSION=%d",
                current,
                SCHEMA_VERSION,
            )

    def _set_schema_version(self, version: int) -> None:
        with self._connect() as c:
            c.execute(
                "INSERT OR REPLACE INTO popularity_meta (key, value) VALUES ('schema_version', ?)",
                (str(version),),
            )

    def _migrate(self, from_version: int) -> None:
        """Apply ordered migrations ``from_version`` → ``SCHEMA_VERSION``.

        v2 (M2) will add ``genre_at_fetch`` / ``ecdf_basis``; v3 (M3)
        ``weight_profile_at_fetch``. No migrations defined yet at v1.
        """
        version = from_version
        while version < SCHEMA_VERSION:
            migrator = getattr(self, f"_migrate_v{version}_to_v{version + 1}", None)
            if migrator is None:
                raise RuntimeError(
                    f"no migration path from popularity schema v{version} to v{version + 1}"
                )
            migrator()
            version += 1
            self._set_schema_version(version)
            logger.info("op=popularity_schema_migration from=%d to=%d", version - 1, version)

    def schema_version(self) -> int:
        """Stored schema version (0 if unstamped — should not happen post-init)."""
        with self._connect() as c:
            row = c.execute(
                "SELECT value FROM popularity_meta WHERE key = 'schema_version'"
            ).fetchone()
        return int(row["value"]) if row is not None else 0

    # ── CRUD (T3) ─────────────────────────────────────────────────────────────

    def upsert(
        self,
        track_id: str,
        platform: Platform | str,
        *,
        raw_count: int | None,
        log_count: float | None = None,
        percentile: float | None = None,
        match_method: str | None = None,
        match_confidence: float | None = None,
        fetched_at: int | None = None,
    ) -> None:
        """Insert or replace one (track_id, platform) popularity row.

        ``fetched_at`` defaults to now (epoch seconds); pass an explicit value to
        backdate a row (used by tests + TTL sweeps).
        """
        if not track_id:
            raise ValueError("track_id must be non-empty")
        if not platform:
            raise ValueError("platform must be non-empty")
        ts = int(fetched_at if fetched_at is not None else time.time())
        with self._lock, self._connect() as c:
            c.execute(
                "INSERT OR REPLACE INTO popularity "
                "(track_id, platform, raw_count, log_count, percentile, fetched_at, "
                "match_method, match_confidence) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    track_id,
                    platform,
                    raw_count,
                    log_count,
                    percentile,
                    ts,
                    match_method,
                    match_confidence,
                ),
            )
            self._version += 1

    def get(self, track_id: str, platform: Platform | str) -> dict[str, Any] | None:
        """Fetch one row, or ``None``."""
        with self._connect() as c:
            row = c.execute(
                "SELECT * FROM popularity WHERE track_id = ? AND platform = ?",
                (track_id, platform),
            ).fetchone()
        return dict(row) if row is not None else None

    def get_all(self, track_id: str) -> list[dict[str, Any]]:
        """All platform rows for a track (the per-track breakdown panel)."""
        with self._connect() as c:
            rows = c.execute(
                "SELECT * FROM popularity WHERE track_id = ? ORDER BY platform",
                (track_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def rows_for_platform(self, platform: Platform | str) -> list[dict[str, Any]]:
        """Every row of one platform (ECDF sample + scan planning)."""
        with self._connect() as c:
            rows = c.execute(
                "SELECT track_id, platform, raw_count, fetched_at, match_method "
                "FROM popularity WHERE platform = ?",
                (platform,),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_stale(
        self, ttl_seconds: int = DEFAULT_TTL_SECONDS, *, now: int | None = None
    ) -> list[dict[str, Any]]:
        """Rows whose ``fetched_at`` is older than ``ttl_seconds`` (refresh queue)."""
        cutoff = int(now if now is not None else time.time()) - ttl_seconds
        with self._connect() as c:
            rows = c.execute(
                "SELECT * FROM popularity WHERE fetched_at < ? ORDER BY fetched_at",
                (cutoff,),
            ).fetchall()
        return [dict(r) for r in rows]

    def update_percentiles(
        self, platform: Platform | str, percentiles: Mapping[str, float | None]
    ) -> int:
        """Store recomputed percentiles (they move as the library sample grows)."""
        if not percentiles:
            return 0
        with self._lock, self._connect() as c:
            cur = c.executemany(
                "UPDATE popularity SET percentile = ? WHERE track_id = ? AND platform = ?",
                [(pct, tid, platform) for tid, pct in percentiles.items()],
            )
            self._version += 1
            return cur.rowcount

    def delete(self, track_id: str, platform: Platform | str | None = None) -> int:
        """Drop one platform row (or all rows for a track). Returns rows deleted."""
        with self._lock, self._connect() as c:
            if platform is None:
                cur = c.execute("DELETE FROM popularity WHERE track_id = ?", (track_id,))
            else:
                cur = c.execute(
                    "DELETE FROM popularity WHERE track_id = ? AND platform = ?",
                    (track_id, platform),
                )
            self._version += 1
            return cur.rowcount


# ── Normalisation math (T4) ────────────────────────────────────────────────────


def log_count(raw: int | None) -> float | None:
    """``log10(1 + raw)`` — squashes the six-order playcount range; None = no count."""
    if raw is None:
        return None
    return math.log10(1 + max(int(raw), 0))


class Ecdf:
    """Empirical CDF of one sample: ``percentile(x)`` = share of samples <= x."""

    __slots__ = ("_sorted",)

    def __init__(self, samples: Iterable[float]) -> None:
        self._sorted = sorted(samples)

    def __len__(self) -> int:
        return len(self._sorted)

    def percentile(self, value: float) -> float | None:
        if not self._sorted:
            return None
        return bisect.bisect_right(self._sorted, value) / len(self._sorted)


def display_mode(platform: str) -> str:
    """How the 2D display reads a platform: ECDF percentile or the platform's own 0-100."""
    return "raw_pct" if platform in RAW_PCT_PLATFORMS else "ecdf"


def normalize_for_aggregate(
    platform: str, raw: int | float | None, ecdf: Ecdf | None = None
) -> float | None:
    """0..1 score of one platform value; None when there is nothing to rank."""
    if raw is None:
        return None
    if platform in RAW_PCT_PLATFORMS:
        return min(max(float(raw) / 100.0, 0.0), 1.0)
    lc = log_count(int(raw))
    if ecdf is None or lc is None:
        return None
    return ecdf.percentile(lc)


def score_to_band(score: float | None, bands: Mapping[str, float] | None = None) -> str:
    """underground < 0.25 <= niche < 0.55 <= rising < 0.75 <= mainstream (tunable)."""
    if score is None:
        return BAND_UNKNOWN
    b = bands or DEFAULT_BANDS
    if score < b["underground_max"]:
        return "underground"
    if score < b["niche_max"]:
        return "niche"
    if score < b["rising_max"]:
        return "rising"
    return "mainstream"


@dataclass(frozen=True)
class EcdfIndex:
    """Library-wide ECDF per platform plus per-genre ECDFs of eligible clusters."""

    library: Mapping[str, Ecdf]
    genre: Mapping[tuple[str, str], Ecdf]
    genre_aware: bool

    def lookup(self, platform: str, genre: str) -> tuple[Ecdf | None, str]:
        """The ECDF a track is ranked against + its basis label."""
        if self.genre_aware and genre:
            cluster = self.genre.get((platform, genre))
            if cluster is not None:
                return cluster, "genre_ecdf"
        return self.library.get(platform), "library_ecdf"


def build_ecdf_index(
    rows: Iterable[Mapping[str, Any]],
    genre_of: Mapping[str, str],
    *,
    genre_aware: bool,
    min_genre_cluster: int = DEFAULT_MIN_GENRE_CLUSTER,
) -> EcdfIndex:
    """ECDFs over ``log10(1 + count)`` of the library's scored rows.

    ``genre_of`` maps every library track id to its normalised genre ("" = none);
    rows of tracks no longer in the library are ignored. A genre cluster gets its
    own ECDF only with ``min_genre_cluster`` samples; the rest rank library-wide.
    Raw-pct platforms (Spotify) never enter an ECDF.
    """
    by_platform: dict[str, list[float]] = {}
    by_cluster: dict[tuple[str, str], list[float]] = {}
    for row in rows:
        platform = str(row["platform"])
        tid = str(row["track_id"])
        if platform in RAW_PCT_PLATFORMS or tid not in genre_of:
            continue
        lc = log_count(row.get("raw_count"))
        if lc is None:
            continue
        by_platform.setdefault(platform, []).append(lc)
        genre = genre_of[tid]
        if genre_aware and genre:
            by_cluster.setdefault((platform, genre), []).append(lc)
    library = {p: Ecdf(v) for p, v in by_platform.items()}
    clusters = {k: Ecdf(v) for k, v in by_cluster.items() if len(v) >= min_genre_cluster}
    return EcdfIndex(library=library, genre=clusters, genre_aware=genre_aware)


# ── Aggregate + settings (T5) ──────────────────────────────────────────────────


def aggregate(
    scores: Mapping[str, float | None], weights: Mapping[str, float]
) -> tuple[float | None, str | None]:
    """Weighted mean over platforms with a score AND a positive weight.

    Confidence: ``high`` with two or more contributing platforms, ``low`` with one,
    ``None`` with none (OQ6: unknown band, never a pessimistic "underground").
    """
    num = den = 0.0
    used = 0
    for platform, score in scores.items():
        weight = float(weights.get(platform, 0.0))
        if score is None or weight <= 0:
            continue
        num += weight * score
        den += weight
        used += 1
    if used == 0:
        return None, None
    return num / den, ("high" if used >= 2 else "low")


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def _settings_weights(value: Any) -> dict[str, float]:
    weights = dict(DEFAULT_WEIGHTS)
    if value is None:
        return weights
    if not isinstance(value, Mapping):
        logger.warning("op=popularity_settings key=popularity_weights state=ignored")
        return weights
    for platform, weight in value.items():
        if platform in weights and _is_number(weight) and weight >= 0:
            weights[platform] = float(weight)
        else:
            logger.warning(
                "op=popularity_settings key=popularity_weights entry=%s state=ignored",
                str(platform)[:32],
            )
    return weights


def _settings_platforms(value: Any) -> tuple[str, ...]:
    if value is None:
        return DEFAULT_PLATFORMS
    try:
        return parse_platforms(value)
    except ValueError:
        logger.warning("op=popularity_settings key=popularity_platforms state=ignored")
        return DEFAULT_PLATFORMS


def _settings_bands(value: Any) -> dict[str, float]:
    if value is None:
        return dict(DEFAULT_BANDS)
    bands = dict(DEFAULT_BANDS)
    if isinstance(value, Mapping):
        for key in BAND_KEYS:
            if key in value and _is_number(value[key]):
                bands[key] = float(value[key])
    cuts = [bands[k] for k in BAND_KEYS]
    if not isinstance(value, Mapping) or not (0.0 <= cuts[0] <= cuts[1] <= cuts[2] <= 1.0):
        logger.warning("op=popularity_settings key=popularity_bands state=ignored")
        return dict(DEFAULT_BANDS)
    return bands


def _settings_min_cluster(value: Any) -> int:
    if value is None:
        return DEFAULT_MIN_GENRE_CLUSTER
    if not _is_number(value):
        logger.warning("op=popularity_settings key=popularity.min_genre_cluster state=ignored")
        return DEFAULT_MIN_GENRE_CLUSTER
    return max(int(value), MIN_GENRE_CLUSTER_FLOOR)


def parse_platforms(value: Any) -> tuple[str, ...]:
    """Known platform names in order, deduplicated; ValueError on anything else."""
    if not isinstance(value, list | tuple):
        raise ValueError("platforms must be a list")
    out: list[str] = []
    for name in value:
        if name not in PLATFORMS:
            raise ValueError(f"unknown platform {str(name)[:32]!r}")
        if name not in out:
            out.append(name)
    return tuple(out)


@dataclass(frozen=True)
class PopularityConfig:
    """The popularity keys of ``settings.json``; a missing or invalid key = default."""

    enabled: bool = True
    weights: Mapping[str, float] = field(default_factory=lambda: dict(DEFAULT_WEIGHTS))
    platforms: tuple[str, ...] = DEFAULT_PLATFORMS
    bands: Mapping[str, float] = field(default_factory=lambda: dict(DEFAULT_BANDS))
    min_genre_cluster: int = DEFAULT_MIN_GENRE_CLUSTER

    @classmethod
    def from_settings(cls, settings: Mapping[str, Any] | None) -> PopularityConfig:
        s = settings or {}
        enabled = s.get("popularity_enabled", True)
        return cls(
            enabled=enabled if isinstance(enabled, bool) else True,
            weights=_settings_weights(s.get("popularity_weights")),
            platforms=_settings_platforms(s.get("popularity_platforms")),
            bands=_settings_bands(s.get("popularity_bands")),
            min_genre_cluster=_settings_min_cluster(s.get("popularity.min_genre_cluster")),
        )


# ── Telemetry (T10) ────────────────────────────────────────────────────────────


class PopularityTelemetry:
    """Counters for the M1 markers, logged as one ``op=popularity_telemetry`` line
    every ``FLUSH_EVENTS`` events or ``FLUSH_SECONDS``. Counts and ratios only —
    never a raw playcount (library fingerprint), a title or a key."""

    FLUSH_EVENTS = 1000
    FLUSH_SECONDS = 300.0

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._counts: Counter[str] = Counter()
        self._events = 0
        self._since = clock()

    def count(self, key: str, n: int = 1) -> None:
        with self._lock:
            self._counts[key] += n
            self._events += n
            if (
                self._events >= self.FLUSH_EVENTS
                or self._clock() - self._since >= self.FLUSH_SECONDS
            ):
                self._flush_locked()

    def flush(self) -> dict[str, Any]:
        with self._lock:
            return self._flush_locked()

    def _flush_locked(self) -> dict[str, Any]:
        c = self._counts
        elapsed = max(self._clock() - self._since, 1e-9)
        fetches = c["fetches"]

        def ratio(num: int, den: int) -> float:
            return round(num / den, 3) if den else 0.0

        summary: dict[str, Any] = {
            "events": self._events,
            "fetches": fetches,
            "fetch_rate": round(fetches / elapsed, 3),
            "cache_hit_ratio": ratio(c["cache_hits"], c["requests"]),
            "isrc_match_success": ratio(c["isrc_match"], fetches),
            "mbid_match_success": ratio(c["mbid_match"], fetches),
            "permalink_match_rate": ratio(c["permalink_match"], fetches),
            "fuzzy_match_rate": ratio(c["fuzzy_match"], fetches),
            "no_match_rate": ratio(c["no_match"], fetches),
            "fetch_errors": c["fetch_errors"],
            "ttl_skip_rate": ratio(c["ttl_skips"], c["ttl_skips"] + fetches),
            "rate_limit_hit": c["rate_limit_hit"],
            "outbound_host_denied": c["outbound_host_denied"],
        }
        if self._events:
            logger.info(
                "op=popularity_telemetry %s",
                " ".join(f"{k}={v}" for k, v in summary.items()),
            )
        self._counts = Counter()
        self._events = 0
        self._since = self._clock()
        return summary


# ── SoundCloud lookup ──────────────────────────────────────────────────────────


class OutboundHostDeniedError(Exception):
    """A popularity call aimed at a host outside ``ALLOWED_HOSTS``."""


@dataclass(frozen=True)
class Lookup:
    """Outcome of one platform lookup for one track."""

    status: Literal["matched", "no_match", "no_query", "error"]
    raw_count: int | None = None
    match_method: str | None = None
    match_confidence: float | None = None
    calls: int = 0


Fetch = Callable[..., Any]


def sc_permalink_from_comment(comment: Any) -> str | None:
    """The SoundCloud track URL a Comment carries (downloads write it), or None."""
    m = _SC_TRACK_URL_RE.search(str(comment or ""))
    if not m or m.group(2).lower() in _SC_NON_TRACK_SEGMENTS:
        return None
    return f"https://soundcloud.com/{m.group(1)}/{m.group(2)}{m.group(3) or ''}"


def _clean(text: Any) -> str:
    return " ".join(str(text or "").split())


def sc_search_query(track: Mapping[str, Any]) -> str | None:
    """``artist title`` for the search path; None without both (a title-only search
    matches covers and namesakes — a miss is cheaper than a wrong count)."""
    artist, title = _clean(track.get("Artist")), _clean(track.get("Title"))
    if not artist or not title:
        return None
    return f"{artist} {title}"[:200]


def sc_can_lookup(track: Mapping[str, Any]) -> bool:
    return sc_permalink_from_comment(track.get("Comment")) is not None or bool(
        sc_search_query(track)
    )


def _count(value: Any) -> int | None:
    if _is_number(value) and value >= 0:
        return int(value)
    return None


def _split_artist_title(title: str) -> tuple[str, str] | None:
    parts = _TITLE_ARTIST_SPLIT_RE.split(title, maxsplit=1)
    if len(parts) == 2 and parts[0].strip() and parts[1].strip():
        return parts[0].strip(), parts[1].strip()
    return None


def lookup_soundcloud(track: Mapping[str, Any], token: str, *, get: Fetch) -> Lookup:
    """SoundCloud playcount of one library track — exactly one API call.

    ``get(url, headers, params, timeout=)`` performs it (``PopularityService`` passes
    its host-guarded ``_sc_get``). 404 / not a track / below the fuzzy threshold =
    ``no_match``; network trouble = ``error`` (not cached). AuthExpiredError and
    RateLimitError propagate: the caller stops instead of caching misses.
    """
    headers = SoundCloudPlaylistAPI._get_headers(token)
    url = sc_permalink_from_comment(track.get("Comment"))
    params: dict[str, Any]
    if url:
        endpoint, params, timeout = f"{SC_API_BASE}/resolve", {"url": url}, 10
    else:
        query = sc_search_query(track)
        if query is None:
            return Lookup("no_query")
        endpoint = f"{SC_API_BASE}/tracks"
        params = {"q": query, "limit": SC_SEARCH_LIMIT, "linked_partitioning": "true"}
        timeout = 15
    try:
        data = get(endpoint, headers, params, timeout=timeout).json()
    except NotFoundError:
        return Lookup("no_match", match_method="none", calls=1)
    except (requests.RequestException, ValueError, OutboundHostDeniedError) as exc:
        logger.warning(
            "op=popularity_sc_fetch tid=%s state=error err=%s",
            track.get("ID", "?"),
            type(exc).__name__,
        )
        return Lookup("error", calls=1)

    if url:
        norm = (
            SoundCloudPlaylistAPI._normalize_track(data)
            if isinstance(data, dict) and data.get("kind") == "track"
            else None
        )
        if norm is None:
            return Lookup("no_match", match_method="none", calls=1)
        return Lookup(
            "matched",
            raw_count=_count(norm.get("playback_count")),
            match_method="permalink",
            match_confidence=1.0,
            calls=1,
        )

    items = data.get("collection") if isinstance(data, dict) else data
    local_s = float(track.get("TotalTime") or 0)
    candidates: dict[str, dict[str, str]] = {}
    counts: dict[str, int | None] = {}
    for item in items if isinstance(items, list) else []:
        norm = SoundCloudPlaylistAPI._normalize_track(item)
        if norm is None:
            continue
        sc_s = float(norm.get("duration") or 0) / 1000.0
        if local_s > 0 and sc_s > 0 and abs(sc_s - local_s) > DURATION_VETO_SECONDS:
            continue
        sid = str(norm["id"])
        # A payload ``"title": null`` survives _normalize_track when the uploader is set.
        title = _clean(norm.get("title"))
        counts[sid] = _count(norm.get("playback_count"))
        candidates[sid] = {"Title": title, "Artist": _clean(norm.get("artist"))}
        split = _split_artist_title(title)
        if split is not None:
            candidates[f"{sid}#title"] = {"Title": split[1], "Artist": split[0]}
    best, score = etm.fuzzy_match_with_score(
        _clean(track.get("Title")),
        _clean(track.get("Artist")),
        candidates,
        threshold=FUZZY_MATCH_THRESHOLD,
    )
    if best is None:
        return Lookup("no_match", match_method="none", calls=1)
    return Lookup(
        "matched",
        raw_count=counts[best.split("#", 1)[0]],
        match_method="fuzzy",
        match_confidence=score,
        calls=1,
    )


#: platform -> lookup. M1 ships SoundCloud; Spotify / Last.fm adapters land with M2.
ADAPTERS: dict[str, Callable[..., Lookup]] = {"soundcloud": lookup_soundcloud}
_CAN_LOOKUP: dict[str, Callable[[Mapping[str, Any]], bool]] = {"soundcloud": sc_can_lookup}


def is_fresh(row: Mapping[str, Any] | None, platform: str, now: float | None = None) -> bool:
    if row is None:
        return False
    ttl = PLATFORM_TTL_SECONDS.get(platform, DEFAULT_TTL_SECONDS)
    return (now if now is not None else time.time()) - int(row["fetched_at"]) < ttl


# ── Service: read / refresh / background scan (routes in app/main.py) ─────────

# Lookup keys + what the audit and the genre ECDF read (``popularity_audit.run_audit``).
_SNAPSHOT_FIELDS = ("ID", "Title", "Artist", "Comment", "TotalTime", "Genre", "ISRC", "path")
_MAX_JOBS_KEPT = 20
_TOKEN_RECHECK_EVERY = 100
_ECDF_MAX_AGE_SECONDS = 300.0


@dataclass
class ScanJob:
    """One background scan; mutated by its worker thread, read by the status route."""

    job_id: str
    platforms: tuple[str, ...]
    queued: int
    ttl_skipped: int
    unmatchable: int
    state: str = "running"
    done: int = 0
    matched: int = 0
    unmatched: int = 0
    errors: int = 0
    calls_used: int = 0
    error: str | None = None
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None

    def summary(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "state": self.state,
            "platforms": list(self.platforms),
            "queued": self.queued,
            "ttl_skipped": self.ttl_skipped,
            "unmatchable": self.unmatchable,
            "done": self.done,
            "matched": self.matched,
            "unmatched": self.unmatched,
            "errors": self.errors,
            "calls_used": self.calls_used,
            "error": self.error,
            "started_at": int(self.started_at),
            "finished_at": int(self.finished_at) if self.finished_at else None,
        }


class PopularityService:
    """What the popularity routes call: per-track payload, refresh, background scan."""

    def __init__(
        self,
        store: PopularityStore | None = None,
        *,
        audit_path: Path | None = None,
        sc_get: Fetch | None = None,
        sleep: Callable[[float], None] = time.sleep,
        telemetry: PopularityTelemetry | None = None,
    ) -> None:
        self.store = store or PopularityStore()
        self.audit_path = audit_path or self.store.db_path.parent / popularity_audit.AUDIT_FILENAME
        self.telemetry = telemetry or PopularityTelemetry()
        self._transport = sc_get or _sc_get
        self._sleep = sleep
        self._ecdf_lock = threading.Lock()
        self._ecdf_key: tuple[Any, ...] | None = None
        self._ecdf_built = 0.0
        self._ecdf: EcdfIndex | None = None
        self._jobs_lock = threading.Lock()
        self._jobs: dict[str, ScanJob] = {}
        self._active_job: str | None = None

    # -- outbound ---------------------------------------------------------------

    def _http_get(
        self, url: str, headers: dict, params: dict | None = None, *, timeout: int = 15
    ) -> Any:
        host = (urlsplit(url).hostname or "").lower()
        if host not in ALLOWED_HOSTS:
            self.telemetry.count("outbound_host_denied")
            logger.warning("op=popularity_outbound_host_denied host=%s", host[:64])
            raise OutboundHostDeniedError(host)
        return self._transport(url, headers, params, timeout=timeout, auth_404=False)

    # -- reads ------------------------------------------------------------------

    def audit(self, tracks: Mapping[str, Mapping[str, Any]], *, max_age: int | None = None) -> dict:
        """Genre/ISRC audit, lazily run and cached 24 h next to the sidecar (T7)."""
        return popularity_audit.load_or_run_audit(
            tracks,
            self.audit_path,
            max_age=popularity_audit.AUDIT_MAX_AGE_SECONDS if max_age is None else max_age,
        )

    def ecdf_index(
        self,
        tracks: Mapping[str, Mapping[str, Any]],
        config: PopularityConfig,
        audit: Mapping[str, Any],
    ) -> EcdfIndex:
        genre_aware = bool(audit.get("genre_aware"))
        platforms = tuple(p for p in config.platforms if p not in RAW_PCT_PLATFORMS)
        key = (
            self.store.version,
            id(tracks),
            len(tracks),
            genre_aware,
            config.min_genre_cluster,
            platforms,
        )
        with self._ecdf_lock:
            fresh = time.monotonic() - self._ecdf_built < _ECDF_MAX_AGE_SECONDS
            if self._ecdf is not None and self._ecdf_key == key and fresh:
                return self._ecdf
            genre_of = {
                str(tid): popularity_audit.normalize_genre(t.get("Genre"))
                for tid, t in tracks.items()
            }
            rows: list[dict[str, Any]] = []
            for platform in platforms:
                rows.extend(self.store.rows_for_platform(platform))
            index = build_ecdf_index(
                rows,
                genre_of,
                genre_aware=genre_aware,
                min_genre_cluster=config.min_genre_cluster,
            )
            self._ecdf, self._ecdf_key, self._ecdf_built = index, key, time.monotonic()
            return index

    def track_payload(
        self,
        tid: str,
        tracks: Mapping[str, Mapping[str, Any]],
        config: PopularityConfig,
        *,
        count_request: bool = True,
    ) -> dict[str, Any]:
        """GET shape: aggregate + band + confidence + per-platform 2D-display rows."""
        audit = self.audit(tracks)
        index = self.ecdf_index(tracks, config, audit)
        genre = popularity_audit.normalize_genre(tracks[tid].get("Genre"))
        now = time.time()
        scores: dict[str, float | None] = {}
        platforms_out: list[dict[str, Any]] = []
        any_fresh = False
        for row in self.store.get_all(tid):
            platform = row["platform"]
            if platform not in config.platforms:
                continue
            ecdf, basis = index.lookup(platform, genre)
            pct = normalize_for_aggregate(platform, row["raw_count"], ecdf)
            scores[platform] = pct
            stale = not is_fresh(row, platform, now)
            any_fresh = any_fresh or not stale
            platforms_out.append(
                {
                    "platform": platform,
                    "raw_count": row["raw_count"],
                    "log_count": (
                        round(lc, 4) if (lc := log_count(row["raw_count"])) is not None else None
                    ),
                    "percentile": round(pct, 4) if pct is not None else None,
                    "display_mode": display_mode(platform),
                    "ecdf_basis": "raw_pct" if platform in RAW_PCT_PLATFORMS else basis,
                    "ecdf_size": len(ecdf) if ecdf is not None else 0,
                    "weight": float(config.weights.get(platform, 0.0)),
                    "match_method": row["match_method"],
                    "match_confidence": row["match_confidence"],
                    "fetched_at": row["fetched_at"],
                    "stale": stale,
                }
            )
        score, confidence = aggregate(scores, config.weights)
        if count_request:
            self.telemetry.count("requests")
            if any_fresh:
                self.telemetry.count("cache_hits")
        return {
            "track_id": tid,
            "aggregate_score": round(score, 4) if score is not None else None,
            "aggregate_band": score_to_band(score, config.bands),
            "confidence": confidence,
            "weights": dict(config.weights),
            "platforms": platforms_out,
            "audit": {
                "genre_mode": audit.get("genre_mode"),
                "coverage": audit.get("coverage"),
                "total": audit.get("total"),
                "generated_at": audit.get("generated_at"),
            },
        }

    # -- fetch ------------------------------------------------------------------

    def fetch_platforms(
        self, config: PopularityConfig, wanted: Iterable[str] | None = None
    ) -> tuple[str, ...]:
        """Platforms a refresh / scan fetches: settings ∩ request ∩ adapters that exist."""
        allowed = [p for p in config.platforms if p in ADAPTERS]
        if wanted is None:
            return tuple(allowed)
        wanted_set = set(wanted)
        return tuple(p for p in allowed if p in wanted_set)

    def _record(self, tid: str, platform: str, result: Lookup) -> None:
        """Persist one lookup; ``error`` / ``no_query`` leave the sidecar untouched."""
        if result.calls:
            self.telemetry.count("fetches", result.calls)
        if result.status == "matched":
            self.telemetry.count(
                "permalink_match" if result.match_method == "permalink" else "fuzzy_match"
            )
            self.store.upsert(
                tid,
                platform,
                raw_count=result.raw_count,
                log_count=log_count(result.raw_count),
                match_method=result.match_method,
                match_confidence=result.match_confidence,
            )
        elif result.status == "no_match":
            self.telemetry.count("no_match")
            self.store.upsert(tid, platform, raw_count=None, match_method="none")
        elif result.status == "error":
            self.telemetry.count("fetch_errors")

    def _lookup(self, platform: str, track: Mapping[str, Any], token: str) -> Lookup:
        try:
            return ADAPTERS[platform](track, token, get=self._http_get)
        except RateLimitError:
            self.telemetry.count("rate_limit_hit")
            raise

    def _persist_percentiles(
        self,
        tracks: Mapping[str, Mapping[str, Any]],
        config: PopularityConfig,
        platforms: Iterable[str],
        only: Iterable[str] | None = None,
    ) -> None:
        audit = self.audit(tracks)
        index = self.ecdf_index(tracks, config, audit)
        only_set = set(only) if only is not None else None
        for platform in platforms:
            out: dict[str, float | None] = {}
            for row in self.store.rows_for_platform(platform):
                tid = str(row["track_id"])
                if tid not in tracks or (only_set is not None and tid not in only_set):
                    continue
                genre = popularity_audit.normalize_genre(tracks[tid].get("Genre"))
                ecdf, _basis = index.lookup(platform, genre)
                pct = normalize_for_aggregate(platform, row["raw_count"], ecdf)
                out[tid] = round(pct, 6) if pct is not None else None
            self.store.update_percentiles(platform, out)

    def refresh(
        self,
        tid: str,
        tracks: Mapping[str, Mapping[str, Any]],
        config: PopularityConfig,
        *,
        token: str,
        force: bool = False,
        platforms: Iterable[str] | None = None,
    ) -> dict[str, Any]:
        """Fetch ``tid`` unless fresh within its TTL (``force`` bypasses); GET shape back."""
        track = tracks[tid]
        fetched: list[str] = []
        for platform in self.fetch_platforms(config, platforms):
            if not force and is_fresh(self.store.get(tid, platform), platform):
                self.telemetry.count("ttl_skips")
                continue
            self._record(tid, platform, self._lookup(platform, track, token))
            fetched.append(platform)
        if fetched:
            self._persist_percentiles(tracks, config, fetched, only=[tid])
        return self.track_payload(tid, tracks, config, count_request=False)

    # -- background scan ----------------------------------------------------------

    def start_scan(
        self,
        tracks: Mapping[str, Mapping[str, Any]],
        config: PopularityConfig,
        *,
        token_provider: Callable[[], str | None],
        platforms: Iterable[str] | None = None,
        limit: int | None = None,
        force: bool = False,
    ) -> tuple[ScanJob, bool]:
        """Queue every track due for a fetch and run them on a daemon thread.

        Single-flight: while a scan runs, its job comes back with ``created=False``.
        Tracks fresh within the TTL count as ``ttl_skipped``; tracks without a
        Comment URL and without artist + title as ``unmatchable``. ``limit`` caps
        the tracks of this run; the call budget is one call per queued lookup.
        """
        with self._jobs_lock:
            active = self._jobs.get(self._active_job or "")
            if active is not None and active.state == "running":
                return active, False
            fetch = self.fetch_platforms(config, platforms)
            snapshot = {
                str(tid): {k: t.get(k) for k in _SNAPSHOT_FIELDS} for tid, t in tracks.items()
            }
            existing = {
                p: {str(r["track_id"]): r for r in self.store.rows_for_platform(p)} for p in fetch
            }
            now = time.time()
            plan: list[tuple[str, tuple[str, ...]]] = []
            ttl_skipped = unmatchable = 0
            for tid, track in snapshot.items():
                due = tuple(p for p in fetch if force or not is_fresh(existing[p].get(tid), p, now))
                if not due:
                    ttl_skipped += 1
                    continue
                due = tuple(p for p in due if _CAN_LOOKUP[p](track))
                if not due:
                    unmatchable += 1
                    continue
                plan.append((tid, due))
            if limit is not None:
                plan = plan[:limit]
            job = ScanJob(
                job_id=uuid.uuid4().hex[:12],
                platforms=fetch,
                queued=len(plan),
                ttl_skipped=ttl_skipped,
                unmatchable=unmatchable,
            )
            self._jobs[job.job_id] = job
            self._active_job = job.job_id
            for old in list(self._jobs)[:-_MAX_JOBS_KEPT]:
                self._jobs.pop(old, None)
        self.telemetry.count("ttl_skips", ttl_skipped)
        logger.info(
            "op=popularity_scan job=%s state=start queued=%d ttl_skipped=%d unmatchable=%d",
            job.job_id,
            job.queued,
            ttl_skipped,
            unmatchable,
        )
        # The worker reads the snapshot only: iterating the live library dict from a
        # thread races a reload or an import ("dictionary changed size").
        threading.Thread(
            target=self._run_scan,
            args=(job, plan, snapshot, config, token_provider, limit is None),
            daemon=True,
            name=f"popularity-scan-{job.job_id}",
        ).start()
        return job, True

    def scan_status(self, job_id: str) -> dict[str, Any] | None:
        with self._jobs_lock:
            job = self._jobs.get(job_id)
        return job.summary() if job is not None else None

    def _scan_one(
        self,
        job: ScanJob,
        budget: CallBudget,
        tid: str,
        due: tuple[str, ...],
        track: Mapping[str, Any],
        token: str,
    ) -> bool:
        """Look one track up on each due platform; False once the call budget is spent."""
        for platform in due:
            if not budget.try_spend():
                job.error = "budget"
                return False
            result = self._lookup(platform, track, token)
            job.calls_used += result.calls
            self._record(tid, platform, result)
            if result.status == "matched":
                job.matched += 1
            elif result.status == "no_match":
                job.unmatched += 1
            elif result.status == "error":
                job.errors += 1
            self._sleep(SC_PAGE_SLEEP_SECONDS)
        return True

    def _run_scan(
        self,
        job: ScanJob,
        plan: list[tuple[str, tuple[str, ...]]],
        snapshot: Mapping[str, Mapping[str, Any]],
        config: PopularityConfig,
        token_provider: Callable[[], str | None],
        full: bool,
    ) -> None:
        budget = CallBudget(limit=sum(len(due) for _tid, due in plan), label="popularity_scan")
        t0 = time.monotonic()
        token: str | None = None
        state = "error"
        error: str | None = "internal"
        try:
            if full:
                self.audit(snapshot, max_age=0)  # re-audit on every full scan (Findings #5)
            for i, (tid, due) in enumerate(plan):
                if i % _TOKEN_RECHECK_EVERY == 0:
                    token = token_provider()
                    if not token:
                        raise AuthExpiredError("no SoundCloud login")
                if not self._scan_one(job, budget, tid, due, snapshot[tid], token or ""):
                    break
                job.done += 1
            state, error = "done", None
        except AuthExpiredError:
            error = "auth_expired"
        except TransientRefreshError:
            error = "sc_refresh_unavailable"
        except RateLimitError:
            error = "rate_limited"
        except (sqlite3.Error, OSError) as exc:
            logger.error("op=popularity_scan job=%s state=failed err=%s", job.job_id, exc)
            error = "storage"
        finally:
            try:
                self._persist_percentiles(snapshot, config, job.platforms)
            except (sqlite3.Error, OSError) as exc:
                logger.warning("op=popularity_percentiles job=%s err=%s", job.job_id, exc)
            job.error = job.error or error  # "budget" from _scan_one survives a clean exit
            job.finished_at = time.time()
            with self._jobs_lock:
                if self._active_job == job.job_id:
                    self._active_job = None
            logger.info(
                "op=popularity_scan job=%s state=%s done=%d matched=%d unmatched=%d "
                "errors=%d calls=%d elapsed_s=%.1f error=%s",
                job.job_id,
                state,
                job.done,
                job.matched,
                job.unmatched,
                job.errors,
                job.calls_used,
                time.monotonic() - t0,
                job.error or "-",
            )
            self.telemetry.flush()
            # Last: a poller that sees "done" finds every row and percentile written.
            job.state = state
