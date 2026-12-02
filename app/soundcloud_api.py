"""
SoundCloud API client — playlists, likes, per-artist catalogue, and track search.

Uses the auth_token (stored in the OS keyring via `keyring.get_password`) for
authenticated requests. Public API only (`api.soundcloud.com`).

Resilience:
  - 429 backoff driven by the response body (`errors[].meta.reset_time`). The
    public API documents no `Retry-After` header, so the body is the real signal.
  - AuthExpiredError on 401/403, and on 404 only where a 404 genuinely means auth
    (`/me`). Artist endpoints pass `auth_404=False` and get NotFoundError instead,
    because a deleted / private / renamed artist legitimately 404s.
  - One shared `_sc_paginate` for every `linked_partitioning` cursor walk.
    `offset` is deprecated across the API and is no longer sent.
  - Dead/null track filtering.

ToU guardrails (owner decision — docs/research/implement/inprogress_library-artist-hub.md):
  - Catalogue fetches are user-initiated per artist. Nothing is pre-fetched.
  - Every fetch and every search takes a `CallBudget`: a hard per-run call cap
    that stops the walk and reports `truncated`, logged as
    `op=artist_sc_fetch … calls=N` / `op=artist_sc_search … calls=N`.
  - No response caching in this module — caching belongs in the sidecar with a TTL.
    The fetches used to be `@lru_cache`d on the OAuth token, which froze background
    syncs (new uploads never appeared) and pinned the token as a process-lifetime
    cache key.

The OAuth token is never logged — not at INFO, not at DEBUG, not redacted, and
never as a cache key.
"""

from __future__ import annotations

import functools
import logging
import os
import re
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from difflib import SequenceMatcher
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse, urlsplit, urlunsplit

import requests

if TYPE_CHECKING:
    import numpy as np
    import numpy.typing as npt

logger = logging.getLogger(__name__)

# SECURITY: Client ID is read from the SOUNDCLOUD_CLIENT_ID env var (set in .env).
# We never ship hardcoded credentials in the source — see .env.example for setup.
# If the env var is missing, the scraper below tries to extract a public web-
# player ID from soundcloud.com at runtime (cached in memory only).

# ──────────────────────────────────────────────────────────────────────────────
# Dynamic Client ID Scraper
# ──────────────────────────────────────────────────────────────────────────────

_DYNAMIC_CLIENT_ID: str | None = None
_DYNAMIC_CLIENT_ID_EXPIRES: float = 0.0
# A failed scrape is not retried for this long: a download asks for the id three
# times, and every attempt costs 1 + N page fetches with 5 s timeouts.
_SCRAPE_RETRY_AFTER_S = 60.0
_SCRAPE_FAILED_UNTIL: float = 0.0


_NO_CLIENT_ID_MSG = (
    "Could not resolve a SoundCloud client_id. "
    "Set SOUNDCLOUD_CLIENT_ID in your .env file (see .env.example), "
    "or check your network connection to soundcloud.com."
)


def get_sc_client_id() -> str:
    """
    Resolve a valid SoundCloud client_id for the public API (`api.soundcloud.com`).
    Resolution order:
      1. SOUNDCLOUD_CLIENT_ID environment variable (preferred — set in .env).
      2. In-memory cache from a previous successful scrape (1-hour TTL).
      3. Live scrape of soundcloud.com to extract the public web-player ID.

    Raises RuntimeError if all three fail — we never silently fall back to a
    hardcoded ID, because that would (a) leak a fingerprint to SoundCloud and
    (b) couple this codebase to a single shared client_id that could be
    revoked at any time.
    """
    env_id = os.environ.get("SOUNDCLOUD_CLIENT_ID")
    if env_id:
        return env_id
    web_id = _scrape_web_client_id()
    if web_id:
        return web_id
    raise RuntimeError(_NO_CLIENT_ID_MSG)


def get_sc_web_client_id() -> str:
    """client_id for `api-v2.soundcloud.com` (the web player's API): the scraped one first.

    api-v2 answers 403 to the OAuth app's SOUNDCLOUD_CLIENT_ID — with and without the
    user's token (PC test 2026-11-28) — and to that token even beside the web-player
    id. Preferring the env id here made every v2 call of the downloader fail: no tags,
    no cover, no stream for a track without the creator's download button. The env id
    stays the fallback for a failed scrape.
    """
    web_id = _scrape_web_client_id()
    if web_id:
        return web_id
    return get_sc_client_id()


def _scrape_web_client_id() -> str | None:
    """The public web-player client_id from soundcloud.com's JS bundles; cached 1 h."""
    global _DYNAMIC_CLIENT_ID, _DYNAMIC_CLIENT_ID_EXPIRES, _SCRAPE_FAILED_UNTIL
    now = time.time()

    # Pre-checks: use cached ID if still valid
    if _DYNAMIC_CLIENT_ID and now < _DYNAMIC_CLIENT_ID_EXPIRES:
        return _DYNAMIC_CLIENT_ID
    if now < _SCRAPE_FAILED_UNTIL:
        return None

    # STEALTH HEADERS: Mimic a standard desktop Chrome browser to bypass simple bot checks
    stealth_headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9,de;q=0.8",
        "DNT": "1",
        "Connection": "keep-alive",
        "Upgrade-Insecure-Requests": "1",
    }

    try:
        logger.info("[SC Scraper] Attempting to scrape dynamic client_id from soundcloud.com...")

        # Fast timeout (5s) to avoid stalling the backend if SC is hanging or proxying via Cloudflare challenge
        resp = requests.get("https://soundcloud.com", headers=stealth_headers, timeout=5.0)

        logger.info(
            f"[SC Scraper] Main page status: {resp.status_code}, HTML length: {len(resp.text)} bytes"
        )
        resp.raise_for_status()

        # Find script tags: <script crossorigin src="https://a-v2.sndcdn.com/assets/49-8c9df1fb.js">
        script_urls = re.findall(r'<script crossorigin src="([^"]+)"></script>', resp.text)
        if not script_urls:
            # Fallback regex if SC changes their markup
            script_urls = re.findall(r'src="([^"]+?sndcdn\.com/assets/[^"]+?\.js)"', resp.text)

        logger.info(f"[SC Scraper] Found {len(script_urls)} .js bundle links to scan.")

        # ROBUST REGEX: allows spaces between client_id, colon, and quotes, matches single or double quotes
        regex_pattern = r'client_id\s*:\s*["\']([a-zA-Z0-9]{32})["\']'

        # Iterate scripts looking for the 32-character client_id
        for url in script_urls:
            try:
                js_resp = requests.get(url, headers=stealth_headers, timeout=5.0)
                logger.debug(f"[SC Scraper] Scanning script: {url} (Status: {js_resp.status_code})")
            except Exception as e_script:
                logger.warning(
                    f"[SC Scraper] Skipped script {url} due to network error: {e_script}"
                )
                continue

            if js_resp.status_code == 200:
                match = re.search(regex_pattern, js_resp.text)
                if match:
                    new_id = match.group(1)
                    _DYNAMIC_CLIENT_ID = new_id
                    _DYNAMIC_CLIENT_ID_EXPIRES = now + 3600  # cache 1 hour
                    logger.info(
                        "[SC Scraper] SUCCESS — dynamic client_id resolved (%d chars), "
                        "cached for 1h.",
                        len(new_id),
                    )
                    return _DYNAMIC_CLIENT_ID
                else:
                    logger.debug(f"[SC Scraper] No client_id found in script: {url}")

        logger.warning("[SC Scraper] Regex found no client_id in any JS bundles.")

    except requests.exceptions.HTTPError as he:
        logger.error(
            f"[SC Scraper] Blocked by SC (Status {he.response.status_code}). Likely Cloudflare Challenge."
        )
    except requests.exceptions.Timeout:
        logger.error("[SC Scraper] Timeout after 5 seconds while reaching soundcloud.com")
    except Exception as e:
        logger.error(f"[SC Scraper] Unexpected error: {e}")

    # No hardcoded fallback by design — see module docstring. The user must
    # either provide their own SOUNDCLOUD_CLIENT_ID in .env, or accept that
    # SC public endpoints are unreachable when the scrape fails.
    _SCRAPE_FAILED_UNTIL = now + _SCRAPE_RETRY_AFTER_S
    return None


# SoundCloud API base URL.
# All endpoints use:  Authorization: OAuth <access_token>  +  ?client_id=<SC_CLIENT_ID>
SC_API_BASE = "https://api.soundcloud.com"

# Page size for collection endpoints. 200 is the documented maximum (default 50).
SC_PAGE_LIMIT = 200

# Page size for /users/{urn}/related — one hop, one page by default (ToU guardrail).
SC_RELATED_LIMIT = 50

# Polite spacing between pages of the same walk.
SC_PAGE_SLEEP_SECONDS = 0.3

# Last-resort stop for a cursor walk with no CallBudget: SoundCloud handing back
# a self-referential next_href would otherwise spin the sidecar forever.
SC_MAX_PAGES = 100

# Hard per-run call cap when a caller does not supply its own budget.
# 25 pages of 200 items covers a 5000-track artist; anything past that is a crawl.
SC_DEFAULT_CALL_BUDGET = 25

# Never sleep longer than this on a 429, whatever the server asks for.
SC_MAX_BACKOFF_SECONDS = 300.0

# Hosts accepted by resolve_user(). Anything else is refused before a request is
# made — /resolve takes a caller-supplied URL, so it is an SSRF surface.
_SC_RESOLVE_HOSTS = ("soundcloud.com", "www.soundcloud.com", "m.soundcloud.com")

_PERMALINK_RE = re.compile(r"^[A-Za-z0-9_-]{1,255}$")

# The normalised track contract between this client and the catalogue classifier.
# `isrc` + `label_name` joined on 2026-09-08 for name-based identification: a
# label upload of the artist's track carries the label in `label_name`, and the
# ISRC is the one identifier that survives a re-upload under a different account.
# Both are "" when the payload omits them — never guessed.
SC_TRACK_FIELDS: tuple[str, ...] = (
    "sc_id",
    "title",
    "permalink_url",
    "duration_ms",
    "uploader_urn",
    "uploader_name",
    "genre",
    "tag_list",
    "access",
    "streamable",
    "sharing",
    "downloadable",
    "created_at",
    "artwork_url",
    "isrc",
    "label_name",
)

SC_ARTIST_FIELDS: tuple[str, ...] = (
    "urn",
    "username",
    "permalink_url",
    "track_count",
    "followers_count",
    "avatar_url",
)

# ──────────────────────────────────────────────────────────────────────────────
# Custom Exceptions
# ──────────────────────────────────────────────────────────────────────────────


class AuthExpiredError(Exception):
    """Raised when the SoundCloud OAuth token is invalid or has expired."""

    pass


class RateLimitError(Exception):
    """Raised when the API rate limit is exceeded and retries are exhausted."""

    pass


class NotFoundError(Exception):
    """Raised when a SoundCloud resource is really gone (404), not an auth problem.

    A deleted, private or renamed artist 404s legitimately — raising
    AuthExpiredError there pops a bogus "please log in again" per dead artist.
    """

    pass


# ──────────────────────────────────────────────────────────────────────────────
# Per-run call budget (ToU guardrail) + result type that reports truncation
# ──────────────────────────────────────────────────────────────────────────────


@dataclass
class CallBudget:
    """Hard cap on HTTP calls for one user-initiated run.

    One `spend()` = one page fetch. Network-error and 429 retries inside `_sc_get`
    are not counted separately: they are the same logical call.
    """

    limit: int = SC_DEFAULT_CALL_BUDGET
    used: int = 0
    label: str = ""

    @property
    def remaining(self) -> int:
        return max(0, self.limit - self.used)

    @property
    def exhausted(self) -> bool:
        return self.used >= self.limit

    def try_spend(self) -> bool:
        """Consume one call. Returns False when the cap is already reached."""
        if self.exhausted:
            logger.warning(
                "op=artist_sc_budget label=%s state=exhausted limit=%d used=%d",
                self.label or "unlabelled",
                self.limit,
                self.used,
            )
            return False
        self.used += 1
        return True


class SCResultList(list):
    """A plain list that also reports how the walk ended.

    Callers that only iterate keep working; callers that must honour the ToU cap
    read `truncated` / `stop_reason` instead of guessing from the length.
    """

    def __init__(
        self,
        items: list | None = None,
        *,
        truncated: bool = False,
        stop_reason: str = "",
        calls_used: int = 0,
    ) -> None:
        super().__init__(items or [])
        self.truncated = truncated
        self.stop_reason = stop_reason
        self.calls_used = calls_used


class SCSearchResult(SCResultList):
    """`search_tracks_many` result: which queries actually went out and which did not.

    A query that was never sent because the budget ran dry is a bucket that was
    not looked at — the caller must be able to say so instead of reporting the
    artist as fully searched.
    """

    def __init__(
        self,
        items: list | None = None,
        *,
        truncated: bool = False,
        stop_reason: str = "",
        calls_used: int = 0,
        queries_run: tuple[str, ...] = (),
        queries_skipped: tuple[str, ...] = (),
    ) -> None:
        super().__init__(items, truncated=truncated, stop_reason=stop_reason, calls_used=calls_used)
        self.queries_run = queries_run
        self.queries_skipped = queries_skipped


# ──────────────────────────────────────────────────────────────────────────────
# Rate-Limited HTTP helper
# ──────────────────────────────────────────────────────────────────────────────


def _get_proxy() -> dict | None:
    """
    Read the HTTP proxy URL from app settings (persisted in settings.json).
    Returns a requests-compatible proxies dict, or None if no proxy is configured.
    Used by all SoundCloud API calls so corporate firewall users can route traffic.
    """
    try:
        from .services import SettingsManager

        proxy_url = (SettingsManager.load() or {}).get("http_proxy", "").strip()
        if proxy_url:
            return {"http": proxy_url, "https": proxy_url}
    except Exception as exc:
        logger.debug("[SC] _get_proxy: could not read settings: %s", exc)
    return None


def _parse_reset_time(value: Any, now: float) -> float | None:
    """Turn a 429 body's `reset_time` into seconds-to-wait.

    SoundCloud's own examples show an absolute timestamp, but the field is typed
    loosely in the spec, so accept epoch-seconds, epoch-milliseconds, an ISO-8601
    instant, or a plain delta. Returns None when the value is unusable.
    """
    if value is None or isinstance(value, bool):
        return None

    if isinstance(value, (int, float)):
        seconds = float(value)
    else:
        text = str(value).strip()
        if not text:
            return None
        try:
            seconds = float(text)
        except ValueError:
            try:
                parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            except ValueError:
                logger.debug("[SC] 429 reset_time not parseable: %r", text)
                return None
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return max(0.0, parsed.timestamp() - now)

    if seconds > 1e12:  # epoch milliseconds
        seconds /= 1000.0
    if seconds > 1e9:  # epoch seconds
        return max(0.0, seconds - now)
    return max(0.0, seconds)


def _rate_limit_wait(resp: requests.Response, fallback: float) -> float:
    """Seconds to wait after a 429.

    Order: `Retry-After` header (undocumented but honoured if present), then the
    documented body shape `errors[].meta.reset_time`, then the caller's fallback.
    Clamped to SC_MAX_BACKOFF_SECONDS so a bad server value cannot hang a run.
    """
    header = resp.headers.get("Retry-After")
    if header:
        try:
            return min(max(float(header), 0.0), SC_MAX_BACKOFF_SECONDS)
        except (TypeError, ValueError):
            logger.debug("[SC] 429 Retry-After not numeric: %r", header)

    try:
        body = resp.json()
    except (ValueError, AttributeError):
        body = None

    if isinstance(body, dict):
        now = time.time()
        for err in body.get("errors") or []:
            meta = err.get("meta") if isinstance(err, dict) else None
            if not isinstance(meta, dict):
                continue
            wait = _parse_reset_time(meta.get("reset_time"), now)
            if wait is not None:
                logger.warning(
                    "[SC] 429 rate_limit=%s reset_time=%s → waiting %.1fs",
                    meta.get("rate_limit"),
                    meta.get("reset_time"),
                    min(wait, SC_MAX_BACKOFF_SECONDS),
                )
                return min(wait, SC_MAX_BACKOFF_SECONDS)

    return min(max(fallback, 0.0), SC_MAX_BACKOFF_SECONDS)


def _is_sc_api_url(url: str) -> bool:
    """https on soundcloud.com or a subdomain — the only place the OAuth header may go."""
    try:
        parsed = urlparse(str(url))
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and (
        host == "soundcloud.com" or host.endswith(".soundcloud.com")
    )


def _log_url(url: str) -> str:
    """A URL safe to log: path only, query dropped.

    ``_sc_paginate`` follows a SERVER-SUPPLIED ``next_href``. SoundCloud's documented
    cursor does not carry credentials, but the repo rule on the OAuth token is absolute
    — not at INFO, not at DEBUG, not redacted — and an untrusted remote URL is no place
    to make an exception. The query string is never needed to read a log line.
    """
    try:
        split = urlsplit(str(url))
    except ValueError:
        return "<unparseable url>"
    base = urlunsplit((split.scheme, split.netloc, split.path, "", ""))
    return f"{base}?…" if split.query else base


_SECRET_QUERY_KEYS = ("client_id", "oauth_token", "access_token", "secret_token")

_SECRET_IN_TEXT_RE = re.compile(
    r"\b(" + "|".join(_SECRET_QUERY_KEYS) + r")=[^&\s\"'>]+", re.IGNORECASE
)


def _scrub_secrets(text: object) -> str:
    """Rendered text with any `client_id=…`-style query value stripped.

    `requests` builds its exception messages from the PREPARED url, so the
    unauthenticated path's `client_id` param lands inside `str(exc)` even where
    the call site only ever passed a bare url — `_log_url` never sees it.
    """
    return _SECRET_IN_TEXT_RE.sub(r"\1=…", str(text))


def _log_params(params: dict | None) -> dict:
    """A params dict safe to log: credential-bearing values replaced."""
    return {k: ("…" if k.lower() in _SECRET_QUERY_KEYS else v) for k, v in (params or {}).items()}


def _sc_get(
    url: str,
    headers: dict,
    params: dict | None = None,
    max_retries: int = 3,
    timeout: int = 15,
    *,
    auth_404: bool = True,
) -> requests.Response:
    """
    Perform a GET request against the SoundCloud API with automatic 429 backoff.

    On a 429 response:
      - Waits per `_rate_limit_wait` (body `reset_time` — there is no documented
        `Retry-After` header) and retries up to `max_retries` times.
    On 401/403:
      - Raises AuthExpiredError immediately.
    On 404:
      - `auth_404=True` (default) → AuthExpiredError. SoundCloud returns 404 on
        /me when the client_id is invalid or the token doesn't match the account,
        so on those endpoints a 404 really is an auth failure.
      - `auth_404=False` → NotFoundError. Artist endpoints pass this: a deleted,
        private or renamed artist 404s legitimately and must not be reported as
        an expired login.
    """
    delay = 1.0
    for attempt in range(max_retries + 1):
        try:
            logger.debug("[SC] GET Request to %s (params: %s)", _log_url(url), _log_params(params))
            resp = requests.get(
                url, headers=headers, params=params, timeout=timeout, proxies=_get_proxy()
            )
            logger.info("[SC] Response %s from %s", resp.status_code, _log_url(url))
        except requests.RequestException as exc:
            logger.warning(
                "[SC] Network error on attempt %d for %s: %s (%s)",
                attempt + 1,
                _log_url(url),
                type(exc).__name__,
                _scrub_secrets(exc),
            )
            if attempt >= max_retries:
                raise
            time.sleep(delay)
            delay *= 2
            continue

        if resp.status_code == 200:
            # EC10: Catch malformed/non-JSON responses from SoundCloud
            try:
                resp.json()  # Validate JSON parsability before returning
                # logger.debug(f"[SC] JSON Response snippet: {str(resp_json)[:200]}...")
                return resp
            except ValueError as json_err:
                logger.error(
                    f"[SC] Malformed JSON from {_log_url(url)}: {json_err}. "
                    f"Raw body snippet: {resp.text[:200]}"
                )
                raise ValueError(
                    f"SoundCloud returned non-JSON (status 200). Raw: {resp.text[:120]}"
                ) from json_err

        if resp.status_code in (401, 403):
            logger.error(
                f"[SC] Auth error {resp.status_code}: token invalid or expired. Body: {resp.text[:200]}"
            )
            raise AuthExpiredError(
                f"SoundCloud auth token is invalid or expired (HTTP {resp.status_code})."
            )

        if resp.status_code == 404:
            if auth_404:
                logger.error(
                    f"[SC] 404 Not Found from SoundCloud for {_log_url(url)}. "
                    f"Body: {resp.text[:200]}"
                )
                raise AuthExpiredError(
                    f"SoundCloud returned 404 for {_log_url(url)}. "
                    "Token or client_id may be invalid."
                )
            # _log_url, not the raw url: during pagination this is a SERVER-SUPPLIED
            # next_href whose query carries a client_id and cursor. The OAuth token is
            # header-borne so nothing secret escapes either way, but an untrusted
            # remote URL has no business landing in a log line verbatim.
            logger.info("[SC] 404 — resource gone (deleted, private or renamed): %s", _log_url(url))
            raise NotFoundError(f"SoundCloud resource not found: {_log_url(url)}")

        if resp.status_code == 429:
            retry_after = _rate_limit_wait(resp, delay * 2)
            logger.warning(
                "[SC] 429 Too Many Requests. Retrying in %.1fs (attempt %d/%d).",
                retry_after,
                attempt + 1,
                max_retries,
            )
            if attempt >= max_retries:
                raise RateLimitError("SoundCloud rate limit exceeded. Please try again later.")
            time.sleep(retry_after)
            delay = min(delay * 2, 60)
            continue

        # All other non-200 codes
        logger.error(
            f"[SC] Unexpected status {resp.status_code} for {_log_url(url)}: {resp.text[:200]}"
        )
        # Not resp.raise_for_status(): requests renders the PREPARED url — query
        # string and all — into its HTTPError message, which puts the url back in
        # every log that catches it. Same 4xx/5xx trigger, sanitised message,
        # `response=` kept so handlers reading `exc.response.status_code` still work.
        if resp.status_code >= 400:
            raise requests.HTTPError(
                f"SoundCloud returned HTTP {resp.status_code} for {_log_url(url)}",
                response=resp,
            )

    raise RateLimitError("Max retries reached.")


def _sc_paginate(
    url: str,
    headers: dict,
    params: dict | None = None,
    *,
    max_items: int | None = None,
    budget: CallBudget | None = None,
    auth_404: bool = True,
    timeout: int = 15,
    page_sleep: float = SC_PAGE_SLEEP_SECONDS,
    max_pages: int | None = None,
) -> tuple[list, bool, str]:
    """Walk a `linked_partitioning` collection and return (items, truncated, reason).

    The single cursor walk for the whole client — `get_playlists` and `get_likes`
    each hand-rolled this loop with divergent bugs. Handles both response shapes
    (bare list, or `{"collection": [...], "next_href": ...}`), never sends the
    deprecated `offset`, and stops early on `max_items` or an exhausted
    `CallBudget`, reporting which one via the `reason`.
    """
    items: list = []
    truncated = False
    reason = ""
    next_url: str | None = url
    page_params = dict(params or {})
    page_cap = SC_MAX_PAGES if max_pages is None else max_pages
    pages = 0

    while next_url:
        if pages >= page_cap:
            logger.warning(
                "[SC] paginate: page cap %d reached at %s — stopping.",
                page_cap,
                _log_url(next_url),
            )
            truncated, reason = True, "max_pages"
            break
        if budget is not None and not budget.try_spend():
            truncated, reason = True, "budget"
            break

        pages += 1
        resp = _sc_get(next_url, headers, page_params, timeout=timeout, auth_404=auth_404)
        data = resp.json()

        if isinstance(data, list):
            collection: Any = data
            next_url = None
        elif isinstance(data, dict):
            collection = data.get("collection", [])
            next_url = data.get("next_href")  # already carries its own query string
            page_params = {}
        else:
            logger.warning("[SC] paginate: unexpected payload type %s — stopping.", type(data))
            break

        if not isinstance(collection, list):
            logger.warning(
                "[SC] paginate: collection is %s, not a list — stopping.", type(collection)
            )
            break

        items.extend(collection)

        if max_items is not None and len(items) >= max_items:
            over = len(items) > max_items
            del items[max_items:]
            truncated = bool(next_url) or over
            reason = "max_items" if truncated else ""
            break

        if next_url and not _is_sc_api_url(next_url):
            # The cursor is server-supplied and the next GET would carry the OAuth
            # header: it only goes to SoundCloud itself.
            logger.warning(
                "[SC] paginate: next_href off SoundCloud (%s) — stopping.", _log_url(next_url)
            )
            truncated, reason = True, "foreign_next_href"
            break

        if next_url:
            time.sleep(page_sleep)

    return items, truncated, reason


def user_urn(user: str | int) -> str:
    """Build `soundcloud:users:{id}`. Numeric ids are deprecated API-wide (2025-04-23)."""
    text = str(user).strip()
    if text.startswith("soundcloud:users:"):
        return text
    if not text:
        raise ValueError("Empty SoundCloud user id.")
    return f"soundcloud:users:{text}"


def _keeps_cache_clear(func):
    """Keep a no-op `.cache_clear()` on fetches that used to be `@lru_cache`d.

    `app/main.py` still calls `SoundCloudPlaylistAPI.get_playlists.cache_clear()`
    before every fetch. The cache is gone (it was keyed on the OAuth token), but
    the attribute has to survive or that route 500s. Remove the shim once the
    caller does.
    """
    func.cache_clear = lambda: None
    return func


# ──────────────────────────────────────────────────────────────────────────────
# SoundCloud Playlist API
# ──────────────────────────────────────────────────────────────────────────────


class SoundCloudPlaylistAPI:
    """Fetches playlist and track data from SoundCloud."""

    @staticmethod
    def _get_headers(auth_token: str | None = None) -> dict:
        headers = {
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        }
        if auth_token:
            headers["Authorization"] = f"OAuth {auth_token}"
        return headers

    @staticmethod
    def _resolve_user_id(auth_token: str) -> int:
        """Resolve the current user's numeric ID from their auth token.
        Raises AuthExpiredError on 401/403/404."""
        resp = _sc_get(
            f"{SC_API_BASE}/me",
            headers=SoundCloudPlaylistAPI._get_headers(auth_token),
            params={} if auth_token else {"client_id": get_sc_client_id()},
            timeout=10,
        )
        data = resp.json()
        user_id = data.get("id")
        if not user_id:
            raise ValueError("Could not determine user ID from /me endpoint.")
        return user_id

    @staticmethod
    def get_user_profile(auth_token: str) -> dict:
        """
        Fetch the authenticated user's public profile from SoundCloud.
        Returns a dict with: id, username, full_name, avatar_url, permalink_url,
        followers_count, track_count.

        EC1: If avatar_url is null/missing, the key is still present (value=None).
             The frontend must render a fallback (initials/icon) in that case.
        EC2: Raises AuthExpiredError on 401/403/404 from the SC API.
        """
        resp = _sc_get(
            f"{SC_API_BASE}/me",
            headers=SoundCloudPlaylistAPI._get_headers(auth_token),
            params={} if auth_token else {"client_id": get_sc_client_id()},
            timeout=10,
        )
        data = resp.json()
        return {
            "id": data.get("id"),
            "username": data.get("username") or data.get("permalink") or "Unknown",
            "full_name": data.get("full_name") or "",
            "avatar_url": data.get("avatar_url"),  # may be None — frontend handles fallback
            "permalink_url": data.get("permalink_url") or "",
            "followers_count": data.get("followers_count", 0),
            "track_count": data.get("track_count", 0),
        }

    @staticmethod
    def _normalize_track(raw: dict | None) -> dict | None:
        """
        Convert a raw SoundCloud track object into our canonical format.
        Returns None for dead/deleted tracks (Criterion 9, 12).
        """
        if not raw or not isinstance(raw, dict):
            return None
        track_id = raw.get("id")
        if not track_id:
            return None

        title = raw.get("title", "")
        user = raw.get("user", {})
        artist = user.get("username", "") if isinstance(user, dict) else ""

        # A track with an id but no title + no user is likely deleted
        is_deleted = not title and not artist
        if is_deleted:
            logger.debug(f"[SC] Skipping deleted/empty track id={track_id}")
            return None

        # download_url is present in the API response when downloadable=True.
        # It points to the official /tracks/{id}/download endpoint.
        # We include it here so callers don't need a second API round-trip.
        return {
            "id": track_id,
            "title": title,
            "artist": artist,
            "duration": raw.get("duration", 0),
            "permalink_url": raw.get("permalink_url", ""),
            "artwork_url": raw.get("artwork_url"),
            "downloadable": raw.get("downloadable", False),
            "download_url": raw.get("download_url"),  # None when not downloadable
            # Popularity signal (app/popularity_engine.py). A null in the payload stays
            # None = "count unknown", never 0 plays.
            "playback_count": raw.get("playback_count", 0),
            "favoritings_count": raw.get("favoritings_count", 0),
        }

    @staticmethod
    def resolve_track_from_url(permalink_url: str, auth_token: str | None = None) -> dict | None:
        """
        Resolve a SoundCloud permalink URL to a normalized track dict.

        Uses the /resolve endpoint to look up any SC URL (track, playlist, user).
        Returns a normalized track dict (same shape as _normalize_track) when the
        URL resolves to a track, or None on failure / if it resolves to a non-track.

        This is used by the download endpoint when the caller provides only a URL
        (rather than pre-resolved track metadata), so the backend can check
        'downloadable' before making any download attempt.
        """
        headers = SoundCloudPlaylistAPI._get_headers(auth_token)
        params: dict = {"url": permalink_url}
        if not auth_token:
            params["client_id"] = get_sc_client_id()

        logger.info("[SC] Resolving URL: %s", permalink_url)
        try:
            # auth_404=False: /resolve 404s for a mistyped or deleted track. Read as an
            # expired login, the URL download answered 401 and the client burned a
            # token refresh on a typo (PC test 2026-11-28).
            resp = _sc_get(
                f"{SC_API_BASE}/resolve",
                headers=headers,
                params=params,
                timeout=10,
                auth_404=False,
            )
            data = resp.json()

            # /resolve returns the resource directly; check it's a track
            kind = data.get("kind", "")
            if kind != "track":
                logger.warning(
                    "[SC] resolve_track_from_url: kind=%s (not a track) for %s", kind, permalink_url
                )
                return None

            return SoundCloudPlaylistAPI._normalize_track(data)

        except AuthExpiredError:
            raise
        except Exception as exc:
            logger.error(
                "[SC] resolve_track_from_url failed for %s: %s",
                permalink_url,
                _scrub_secrets(exc),
            )
            return None

    @staticmethod
    @_keeps_cache_clear
    def get_playlists(auth_token: str) -> list[dict]:
        """
        Fetch ALL playlists for the authenticated user.
        Follows next_href pagination until exhausted (Criterion 8).
        Raises AuthExpiredError on token problems (Criterion 5).
        """
        urn = user_urn(SoundCloudPlaylistAPI._resolve_user_id(auth_token))
        headers = SoundCloudPlaylistAPI._get_headers(auth_token)

        params: dict[str, Any] = {"limit": SC_PAGE_LIMIT, "linked_partitioning": "true"}
        if not auth_token:
            params["client_id"] = get_sc_client_id()

        logger.info("[SC] Starting playlist fetch for %s", urn)
        raw_playlists, truncated, reason = _sc_paginate(
            f"{SC_API_BASE}/users/{urn}/playlists", headers, params
        )

        playlists: list[dict] = []
        for pl in raw_playlists:
            if not isinstance(pl, dict) or not pl.get("id"):
                continue
            tracks_raw = pl.get("tracks") or []
            # No hard limit — frontend handles scrolling
            track_preview = [
                t
                for t in (SoundCloudPlaylistAPI._normalize_track(tr) for tr in tracks_raw)
                if t is not None
            ]
            playlists.append(
                {
                    "id": pl.get("id"),
                    "title": pl.get("title", "Untitled"),
                    "track_count": pl.get("track_count", len(tracks_raw)),
                    "duration": pl.get("duration", 0),
                    "artwork_url": pl.get("artwork_url")
                    or (tracks_raw[0].get("artwork_url") if tracks_raw else None),
                    "permalink_url": pl.get("permalink_url", ""),
                    "created_at": pl.get("created_at", ""),
                    "is_public": pl.get("sharing", "public") != "private",
                    "tracks": track_preview,
                }
            )

        logger.info(
            "[SC] Fetched %d playlists for %s (truncated=%s reason=%s).",
            len(playlists),
            urn,
            truncated,
            reason or "-",
        )
        return playlists

    @staticmethod
    @_keeps_cache_clear
    def get_likes(auth_token: str, max_tracks: int = 500) -> dict:
        """
        Fetch user's liked tracks as a virtual playlist.
        Paginates until max_tracks reached or list exhausted (Criterion 8).
        Raises AuthExpiredError on token problems (Criterion 5).

        Uses `/users/{urn}/likes/tracks`; `/users/{id}/favorites` is deprecated
        in the public API spec.
        """
        urn = user_urn(SoundCloudPlaylistAPI._resolve_user_id(auth_token))
        headers = SoundCloudPlaylistAPI._get_headers(auth_token)

        params: dict[str, Any] = {
            "limit": min(SC_PAGE_LIMIT, max_tracks),
            "linked_partitioning": "true",
        }
        if not auth_token:
            params["client_id"] = get_sc_client_id()

        raw_items, _truncated, _reason = _sc_paginate(
            f"{SC_API_BASE}/users/{urn}/likes/tracks", headers, params, max_items=max_tracks
        )

        tracks: list[dict] = []
        for item in raw_items:
            normalized = SoundCloudPlaylistAPI._normalize_track(_unwrap_track(item))
            if normalized:
                tracks.append(normalized)

        logger.info("[SC] Fetched %d liked tracks for %s.", len(tracks), urn)
        return {
            "id": "likes",
            "title": "❤️ Liked Tracks",
            "track_count": len(tracks),
            "duration": sum(t.get("duration", 0) for t in tracks),
            "artwork_url": tracks[0].get("artwork_url") if tracks else None,
            "permalink_url": "",
            "created_at": "",
            "is_public": False,
            "is_likes": True,
            "tracks": tracks,
        }

    @staticmethod
    def get_full_playlist_tracks(playlist_id: int | str, auth_token: str) -> list[dict]:
        """
        Fetch ALL tracks for a specific playlist (not just the 20-track preview).
        Uses full representation and paginates (Criterion 8).
        """
        headers = SoundCloudPlaylistAPI._get_headers(auth_token)
        try:
            params = {"representation": "full"}
            if not auth_token:
                params["client_id"] = get_sc_client_id()
            resp = _sc_get(
                f"{SC_API_BASE}/playlists/{playlist_id}", headers=headers, params=params, timeout=20
            )
        except AuthExpiredError:
            raise
        except Exception as exc:
            logger.error(f"[SC] get_full_playlist_tracks({playlist_id}): {_scrub_secrets(exc)}")
            return []

        data = resp.json()
        if not isinstance(data, dict):
            logger.warning(f"[SC] Unexpected payload for playlist {playlist_id}.")
            return []

        raw_tracks = data.get("tracks", [])
        if not isinstance(raw_tracks, list):
            logger.warning(f"[SC] tracks field is not a list for playlist {playlist_id}.")
            return []

        result = []
        for raw in raw_tracks:
            normalized = SoundCloudPlaylistAPI._normalize_track(raw)
            if normalized:
                result.append(normalized)

        logger.info(
            f"[SC] get_full_playlist_tracks({playlist_id}): {len(result)} valid tracks (filtered from {len(raw_tracks)})."
        )
        return result


# ──────────────────────────────────────────────────────────────────────────────
# Artist catalogue — /users/{urn}/tracks, /reposts/tracks, /related, /resolve
# ──────────────────────────────────────────────────────────────────────────────


def _unwrap_track(item: Any) -> dict | None:
    """Return the track object, unwrapping `{"type": …, "track": {…}}` envelopes."""
    if not isinstance(item, dict):
        return None
    inner = item.get("track")
    return inner if isinstance(inner, dict) else item


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _as_str(value: Any) -> str:
    return "" if value is None else str(value)


def _artist_headers(auth_token: str) -> dict:
    """Headers for the artist endpoints. A token is required — no anonymous path.

    The catalogue is only ever fetched for an artist the user selected while
    logged in. Falling back to a scraped public client_id would return a
    different, partial view and quietly misreport what an artist has released.
    """
    if not auth_token:
        raise AuthExpiredError(
            "SoundCloud login required: the artist catalogue needs an authenticated session."
        )
    return SoundCloudPlaylistAPI._get_headers(auth_token)


def normalize_catalogue_track(raw: Any) -> dict | None:
    """Raw SC track → the normalised contract dict (`SC_TRACK_FIELDS`), or None.

    None means "not a usable track object" (no id, or an id with neither title
    nor uploader = a deleted stub). Missing fields become "" / 0 / False — never
    a guessed value. In particular `access` stays "" when the payload omits it,
    so a caller can never mistake "unknown" for "playable".
    """
    if not isinstance(raw, dict):
        return None

    track_id = raw.get("id")
    urn = _as_str(raw.get("urn"))
    if not track_id and not urn.startswith("soundcloud:tracks:"):
        return None

    raw_user = raw.get("user")
    user: dict = raw_user if isinstance(raw_user, dict) else {}
    uploader_name = _as_str(user.get("username"))
    title = _as_str(raw.get("title"))
    if not title and not uploader_name:
        logger.debug("[SC] Skipping deleted/empty track id=%s", track_id)
        return None

    uploader_id = user.get("urn") or user.get("id") or raw.get("user_id")

    return {
        "sc_id": urn if urn.startswith("soundcloud:tracks:") else f"soundcloud:tracks:{track_id}",
        "title": title,
        "permalink_url": _as_str(raw.get("permalink_url")),
        "duration_ms": _as_int(raw.get("duration")),
        "uploader_urn": user_urn(uploader_id) if uploader_id else "",
        "uploader_name": uploader_name,
        "genre": _as_str(raw.get("genre")),
        "tag_list": _as_str(raw.get("tag_list")),
        "access": _as_str(raw.get("access")),
        "streamable": bool(raw.get("streamable", False)),
        "sharing": _as_str(raw.get("sharing")),
        "downloadable": bool(raw.get("downloadable", False)),
        "created_at": _as_str(raw.get("created_at")),
        "artwork_url": _as_str(raw.get("artwork_url")),
        "isrc": _as_str(raw.get("isrc")),
        "label_name": _as_str(raw.get("label_name")),
    }


def _normalized_tracks(raw_items: list) -> list[dict]:
    """Unwrap + normalise a page of track objects, dropping dead / malformed entries."""
    tracks: list[dict] = []
    for item in raw_items:
        normalized = normalize_catalogue_track(_unwrap_track(item))
        if normalized:
            tracks.append(normalized)
    return tracks


def normalize_artist(raw: Any) -> dict | None:
    """Raw SC user → `SC_ARTIST_FIELDS` dict, or None when it carries no identity."""
    if not isinstance(raw, dict):
        return None
    identity = raw.get("urn") or raw.get("id")
    if not identity:
        return None
    return {
        "urn": user_urn(identity),
        "username": _as_str(raw.get("username")) or _as_str(raw.get("permalink")),
        "permalink_url": _as_str(raw.get("permalink_url")),
        "track_count": _as_int(raw.get("track_count")),
        "followers_count": _as_int(raw.get("followers_count")),
        "avatar_url": _as_str(raw.get("avatar_url")),
    }


def _fetch_track_collection(
    endpoint: str,
    label: str,
    user: str | int,
    auth_token: str,
    *,
    max_items: int | None,
    budget: CallBudget | None,
    extra_params: dict[str, Any] | None = None,
) -> SCResultList:
    """Shared walk for the two track collections. Returns normalised tracks."""
    urn = user_urn(user)
    headers = _artist_headers(auth_token)
    spent_before = budget.used if budget else 0

    params: dict[str, Any] = {
        "limit": SC_PAGE_LIMIT,
        "linked_partitioning": "true",
        # The legal gate: `preview` is a snippet and `blocked` is metadata only.
        # Without this the API defaults to "playable,preview" and snipped tracks
        # would land in the "missing" list as if they were fetchable.
        "access": "playable",
    }
    params.update(extra_params or {})

    raw_items, truncated, reason = _sc_paginate(
        f"{SC_API_BASE}/users/{urn}/{endpoint}",
        headers,
        params,
        max_items=max_items,
        budget=budget,
        auth_404=False,
    )

    tracks = _normalized_tracks(raw_items)

    calls = (budget.used - spent_before) if budget else 0
    logger.info(
        "op=artist_sc_fetch endpoint=%s artist=%s tracks=%d calls=%d truncated=%s reason=%s",
        label,
        urn,
        len(tracks),
        calls,
        truncated,
        reason or "-",
    )
    return SCResultList(tracks, truncated=truncated, stop_reason=reason, calls_used=calls)


def get_user_tracks(
    user_urn_or_id: str | int,
    auth_token: str,
    *,
    max_items: int | None = None,
    budget: CallBudget | None = None,
) -> SCResultList:
    """An artist's OWN uploads — `GET /users/{urn}/tracks`.

    Reposts are a different path and are NOT included here (see get_user_reposts).
    Stops early on `max_items` or an exhausted `budget`; the returned list reports
    `truncated` / `stop_reason` so a partial catalogue is never presented as complete.

    Raises AuthExpiredError without a token or on 401/403, NotFoundError when the
    artist is gone (deleted / private / renamed).
    """
    return _fetch_track_collection(
        "tracks",
        "tracks",
        user_urn_or_id,
        auth_token,
        max_items=max_items,
        budget=budget,
        extra_params={"sort": "desc"},
    )


def get_user_reposts(
    user_urn_or_id: str | int,
    auth_token: str,
    *,
    max_items: int | None = None,
    budget: CallBudget | None = None,
) -> SCResultList:
    """An artist's reposted tracks — `GET /users/{urn}/reposts/tracks`.

    Separate from their own uploads by design: a repost is someone else's upload.
    Same truncation and error contract as get_user_tracks. `sort` is not sent —
    it is documented on /tracks only.
    """
    return _fetch_track_collection(
        "reposts/tracks",
        "reposts",
        user_urn_or_id,
        auth_token,
        max_items=max_items,
        budget=budget,
    )


def get_related_artists(
    user_urn_or_id: str | int,
    auth_token: str,
    *,
    max_items: int | None = SC_RELATED_LIMIT,
    budget: CallBudget | None = None,
) -> SCResultList:
    """Related artists — `GET /users/{urn}/related`. ONE hop, never transitive.

    The returned User objects already carry `track_count` / `followers_count`, so
    ranking needs no follow-up call. An empty result is normal for a niche artist
    and is returned as an empty list, not an error — the caller falls back to
    local uploader co-occurrence. A 404 (artist gone) degrades the same way.
    """
    urn = user_urn(user_urn_or_id)
    headers = _artist_headers(auth_token)
    spent_before = budget.used if budget else 0

    params: dict[str, Any] = {
        "limit": min(SC_RELATED_LIMIT, max_items or SC_RELATED_LIMIT),
        "linked_partitioning": "true",
    }

    try:
        raw_items, truncated, reason = _sc_paginate(
            f"{SC_API_BASE}/users/{urn}/related",
            headers,
            params,
            max_items=max_items,
            budget=budget,
            auth_404=False,
        )
    except NotFoundError:
        logger.info("op=artist_sc_related artist=%s result=not_found", urn)
        return SCResultList([], stop_reason="not_found", calls_used=1)

    artists: list[dict] = []
    for item in raw_items:
        normalized = normalize_artist(item)
        if normalized:
            artists.append(normalized)

    calls = (budget.used - spent_before) if budget else 0
    logger.info(
        "op=artist_sc_fetch endpoint=related artist=%s artists=%d calls=%d truncated=%s",
        urn,
        len(artists),
        calls,
        truncated,
    )
    return SCResultList(artists, truncated=truncated, stop_reason=reason, calls_used=calls)


# ──────────────────────────────────────────────────────────────────────────────
# Artist profile — GET /users/{urn}, /users/{urn}/web-profiles, /users?q=
#
# Owner refinement 2026-09-26: find the artist's other profiles. The links an artist
# adds to their own SoundCloud page are the best evidence there is — they curated
# them. Everything here is untrusted remote text; URLs are validated by
# `app/artist_store/links.py` before anything stores, renders or opens them.
# ──────────────────────────────────────────────────────────────────────────────

#: Hard cap on one users search. The picker shows five; the rest is ranking slack.
SC_USER_SEARCH_LIMIT = 20

#: Profile fields beyond `SC_ARTIST_FIELDS` that help a person tell two accounts apart
#: (or carry links). `description` is the free-text bio — never rendered as HTML.
SC_PROFILE_FIELDS: tuple[str, ...] = (
    *SC_ARTIST_FIELDS,
    "permalink",
    "full_name",
    "city",
    "country",
    "description",
    "website",
    "website_title",
)


def normalize_user_profile(raw: Any) -> dict | None:
    """Raw SC user → `SC_PROFILE_FIELDS` dict, or None when it carries no identity."""
    base = normalize_artist(raw)
    if base is None:
        return None
    return {
        **base,
        "permalink": _as_str(raw.get("permalink")),
        "full_name": _as_str(raw.get("full_name")),
        "city": _as_str(raw.get("city")),
        "country": _as_str(raw.get("country")),
        "description": _as_str(raw.get("description")),
        "website": _as_str(raw.get("website")),
        "website_title": _as_str(raw.get("website_title")),
    }


def _spend(budget: CallBudget | None, op: str, urn: str) -> bool:
    if budget is not None and not budget.try_spend():
        logger.warning("op=%s artist=%s result=budget_exhausted", op, urn)
        return False
    return True


def get_user(
    user_urn_or_id: str | int,
    auth_token: str,
    *,
    budget: CallBudget | None = None,
) -> dict | None:
    """One account's full profile — `GET /users/{urn}` — as `SC_PROFILE_FIELDS`.

    None when the account is gone (404) or the budget is spent; the caller owns the
    budget and can tell the two apart via `budget.exhausted`.
    """
    urn = user_urn(user_urn_or_id)
    headers = _artist_headers(auth_token)
    if not _spend(budget, "artist_sc_user", urn):
        return None
    try:
        resp = _sc_get(f"{SC_API_BASE}/users/{urn}", headers=headers, timeout=10, auth_404=False)
    except NotFoundError:
        logger.info("op=artist_sc_user artist=%s result=not_found", urn)
        return None
    profile = normalize_user_profile(resp.json())
    logger.info("op=artist_sc_user artist=%s result=%s", urn, "ok" if profile else "unusable")
    return profile


def get_user_web_profiles(
    user_urn_or_id: str | int,
    auth_token: str,
    *,
    budget: CallBudget | None = None,
) -> SCResultList:
    """Links the artist added to their own profile — `GET /users/{urn}/web-profiles`.

    The endpoint returns a bare array (no cursor). Each entry is reduced to
    `{service, title, url, username}`; entries without a URL are dropped. A 404 is an
    empty list with `stop_reason="not_found"`, never an auth error.
    """
    urn = user_urn(user_urn_or_id)
    headers = _artist_headers(auth_token)
    if not _spend(budget, "artist_sc_web_profiles", urn):
        return SCResultList([], truncated=True, stop_reason="budget")
    try:
        resp = _sc_get(
            f"{SC_API_BASE}/users/{urn}/web-profiles",
            headers=headers,
            params={"limit": SC_PAGE_LIMIT},
            timeout=10,
            auth_404=False,
        )
    except NotFoundError:
        logger.info("op=artist_sc_web_profiles artist=%s result=not_found", urn)
        return SCResultList([], stop_reason="not_found", calls_used=1)
    data = resp.json()
    items = data.get("collection", []) if isinstance(data, dict) else data
    profiles: list[dict] = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        url = _as_str(item.get("url")).strip()
        if not url:
            continue
        profiles.append(
            {
                "service": _as_str(item.get("service")),
                "title": _as_str(item.get("title")),
                "url": url,
                "username": _as_str(item.get("username")),
            }
        )
    logger.info("op=artist_sc_web_profiles artist=%s links=%d", urn, len(profiles))
    return SCResultList(profiles, calls_used=1)


def search_users(
    query: str,
    auth_token: str,
    *,
    limit: int = SC_USER_SEARCH_LIMIT,
    budget: CallBudget | None = None,
) -> SCResultList:
    """Account search — `GET /users?q=` — one page, `SC_PROFILE_FIELDS` dicts.

    Suggestions only: display names are not unique, so nothing in this module links
    an artist to a result. A blank query costs nothing and returns nothing.
    """
    text = _clean_query(query)
    if not text:
        return SCResultList([], stop_reason="empty_query")
    headers = _artist_headers(auth_token)
    if not _spend(budget, "artist_sc_user_search", text):
        return SCResultList([], truncated=True, stop_reason="budget")
    size = max(1, min(int(limit), SC_USER_SEARCH_LIMIT))
    try:
        resp = _sc_get(
            f"{SC_API_BASE}/users",
            headers=headers,
            params={"q": text, "limit": size, "linked_partitioning": "true"},
            timeout=10,
            auth_404=False,
        )
    except NotFoundError:
        return SCResultList([], stop_reason="not_found", calls_used=1)
    data = resp.json()
    items = data.get("collection", []) if isinstance(data, dict) else data
    users = [u for u in (normalize_user_profile(i) for i in items or []) if u]
    logger.info("op=artist_sc_user_search query=%r users=%d", text, len(users))
    return SCResultList(users[:size], calls_used=1)


def _to_soundcloud_url(url_or_permalink: str) -> str:
    """Accept a full SC URL or a bare permalink; refuse anything off-platform.

    /resolve takes a caller-supplied URL, so this is an SSRF surface — the host
    allowlist mirrors the downloader's.
    """
    value = (url_or_permalink or "").strip()
    if not value:
        raise ValueError("Empty SoundCloud URL or permalink.")

    if "://" in value:
        parsed = urlparse(value)
        if parsed.scheme not in ("http", "https"):
            raise ValueError(f"Unsupported scheme for SoundCloud resolve: {parsed.scheme!r}")
        if parsed.hostname not in _SC_RESOLVE_HOSTS:
            raise ValueError(f"Refusing to resolve a non-SoundCloud host: {parsed.hostname!r}")
        return value

    slug = value.strip("/")
    if not _PERMALINK_RE.match(slug):
        raise ValueError(f"Not a valid SoundCloud permalink: {url_or_permalink!r}")
    return f"https://soundcloud.com/{slug}"


def resolve_user(
    url_or_permalink: str,
    auth_token: str,
    *,
    budget: CallBudget | None = None,
) -> dict | None:
    """Bind an artist to a SoundCloud account — `GET /resolve`.

    Returns the `SC_ARTIST_FIELDS` dict, or None when the URL is gone, resolves to
    something that is not a user, or the call budget is exhausted (the caller owns
    the budget and can tell the cases apart via `budget.exhausted`).
    """
    target = _to_soundcloud_url(url_or_permalink)
    headers = _artist_headers(auth_token)

    if budget is not None and not budget.try_spend():
        logger.warning("op=artist_sc_resolve url=%s result=budget_exhausted", target)
        return None

    try:
        resp = _sc_get(
            f"{SC_API_BASE}/resolve",
            headers=headers,
            params={"url": target},
            timeout=10,
            auth_404=False,
        )
    except NotFoundError:
        logger.info("op=artist_sc_resolve url=%s result=not_found", target)
        return None

    data = resp.json()
    kind = data.get("kind") if isinstance(data, dict) else None
    if kind and kind != "user":
        logger.warning("op=artist_sc_resolve url=%s result=kind_%s", target, kind)
        return None

    artist = normalize_artist(data)
    if artist is None:
        logger.warning("op=artist_sc_resolve url=%s result=unusable_payload", target)
        return None

    logger.info("op=artist_sc_resolve url=%s result=ok urn=%s", target, artist["urn"])
    return artist


# ──────────────────────────────────────────────────────────────────────────────
# Track search — GET /tracks?q=
#
# Most of a label-signed artist's catalogue is uploaded by labels, promo channels
# and DJs, so walking the artist's own account misses most of it (owner decision
# 2026-09-08). Search by name is how the rest is found; the uploader-URN match
# stays the highest-confidence signal, it just stops being the only one.
# ──────────────────────────────────────────────────────────────────────────────


def _clean_query(query: str) -> str:
    return " ".join(str(query or "").split())


def search_tracks(
    query: str,
    auth_token: str,
    *,
    max_items: int | None = None,
    budget: CallBudget | None = None,
) -> SCResultList:
    """Full-text track search — `GET /tracks?q=`. Same `SC_TRACK_FIELDS` dicts.

    Same cursor walk, `access=playable` gate and truncation contract as
    `get_user_tracks`: one budget unit per page, `truncated` / `stop_reason` on the
    result, `NotFoundError` on a 404 (never a bogus re-login). A blank query is an
    empty result with zero calls, not a search for everything.
    """
    text = _clean_query(query)
    if not text:
        return SCResultList([], stop_reason="empty_query")
    if max_items is not None and max_items <= 0:
        return SCResultList([], truncated=True, stop_reason="max_items")

    headers = _artist_headers(auth_token)
    spent_before = budget.used if budget else 0

    params: dict[str, Any] = {
        "q": text,
        "limit": SC_PAGE_LIMIT,
        "linked_partitioning": "true",
        "access": "playable",
    }

    raw_items, truncated, reason = _sc_paginate(
        f"{SC_API_BASE}/tracks",
        headers,
        params,
        max_items=max_items,
        budget=budget,
        auth_404=False,
    )

    tracks = _normalized_tracks(raw_items)

    calls = (budget.used - spent_before) if budget else 0
    logger.info(
        "op=artist_sc_search query=%r tracks=%d calls=%d truncated=%s reason=%s",
        text,
        len(tracks),
        calls,
        truncated,
        reason or "-",
    )
    return SCResultList(tracks, truncated=truncated, stop_reason=reason, calls_used=calls)


def search_tracks_many(
    queries: list[str] | tuple[str, ...],
    auth_token: str,
    *,
    max_items_per_query: int | None = None,
    budget: CallBudget | None = None,
) -> SCSearchResult:
    """Run `search_tracks` per query and merge, deduplicated by `sc_id`.

    An artist plus their aliases overlap heavily, so the first sighting of a track
    wins and order of first appearance is kept. Blank and case-insensitive
    duplicate queries are dropped before spending anything. When the shared
    budget runs dry the remaining queries are NOT sent — they are reported in
    `queries_skipped` with `stop_reason="budget"` so a caller can say which
    names were never looked up instead of claiming a complete search.
    Errors from the API (auth, 404, rate limit) propagate — a swallowed failure
    would read as an empty catalogue.
    """
    planned: list[str] = []
    seen_queries: set[str] = set()
    for raw in queries:
        text = _clean_query(raw)
        key = text.casefold()
        if text and key not in seen_queries:
            seen_queries.add(key)
            planned.append(text)

    merged: dict[str, dict] = {}
    run: list[str] = []
    skipped: list[str] = []
    calls = 0
    truncated = False
    reason = ""

    for index, text in enumerate(planned):
        if budget is not None and budget.exhausted:
            skipped = planned[index:]
            truncated, reason = True, "budget"
            break
        page = search_tracks(text, auth_token, max_items=max_items_per_query, budget=budget)
        run.append(text)
        calls += page.calls_used
        for track in page:
            merged.setdefault(track["sc_id"], track)
        if page.truncated:
            truncated = True
            if page.stop_reason == "budget" or not reason:
                reason = page.stop_reason

    if skipped:
        logger.warning(
            "op=artist_sc_search_many state=budget_exhausted run=%d skipped=%d",
            len(run),
            len(skipped),
        )
    logger.info(
        "op=artist_sc_search_many queries=%d tracks=%d calls=%d truncated=%s reason=%s",
        len(run),
        len(merged),
        calls,
        truncated,
        reason or "-",
    )
    return SCSearchResult(
        list(merged.values()),
        truncated=truncated,
        stop_reason=reason,
        calls_used=calls,
        queries_run=tuple(run),
        queries_skipped=tuple(skipped),
    )


# ──────────────────────────────────────────────────────────────────────────────
# Local-library match index
# ──────────────────────────────────────────────────────────────────────────────

#: Minimum combined ``artist - title`` ``SequenceMatcher`` ratio for a fuzzy match.
_FUZZY_MATCH_THRESHOLD = 0.65
_LCS_WORD_BITS = 64


@functools.lru_cache(maxsize=1)
def _numpy() -> Any:
    """numpy on first use only: ``app.main`` imports this module at sidecar boot."""
    import numpy

    return numpy


@functools.lru_cache(maxsize=1)
def _bit_tables() -> tuple[Any, Any]:
    """``(all-ones uint64, per-byte popcount table)``, built on the first index query."""
    np = _numpy()
    all_ones = np.uint64(0xFFFF_FFFF_FFFF_FFFF)
    byte_popcount = np.array([bin(i).count("1") for i in range(256)], dtype=np.int64)
    return all_ones, byte_popcount


#: A char present in at least this share of rows gets a dense mask column (whole-array
#: ops); rarer chars update only their own rows via fancy indexing.
_DENSE_COLUMN_MIN_SHARE = 0.25
#: ``bound >= ratio`` holds exactly in float (same ``2.0 * n / total`` rounding, ``n`` larger).
#: The slack only buys extra ``ratio()`` calls, never a missed or different match.
_BOUND_SLACK = 1e-9
#: A local track whose length differs from the SC track's by more than this is another
#: recording. PC test 2026-11-29 (71 SC tracks, 3 playlists): all 45 correct matches were
#: within 3 s; both wrong ones were 55 s and 83 s off, and the right file was in the library.
_LENGTH_TOLERANCE_S = 10.0


def _normalize_match_title(title: str) -> str:
    return re.sub(r"[^\w\s]", "", title.lower().strip())


def _track_seconds(track: Mapping[str, Any]) -> float:
    """Local track length in seconds (``TotalTime``), 0.0 when unknown."""
    try:
        return max(float(track.get("TotalTime") or 0), 0.0)
    except (TypeError, ValueError):
        return 0.0


class _LocalTrackIndex:
    """Snapshot of the local library, built once per sync / preview, for SC track matching.

    Answers exactly what the old per-SC-track brute force answered: the first track (dict
    order) whose normalised title equals the SC title wins with ``1.0``; otherwise the first
    track with the highest ``SequenceMatcher(None, sc, local).ratio()`` >= threshold.

    It just skips the ``ratio()`` calls that cannot change the answer. ``ratio`` is
    ``2*M / (len(a)+len(b))`` and the characters ``M`` in SequenceMatcher's matching blocks
    form a common subsequence, so ``M <= LCS(a, b)``. LCS against every local track at once:
    bit-parallel LCS (Allison-Dix / Hyyro) over one uint64 row per 64-char chunk of each
    local string. Summed chunk LCS >= whole-string LCS, so long strings stay a valid bound.
    Tracks are then scored best-bound-first and the scan stops once no bound can beat the
    best ratio found.

    With the SC track's length given, a local track more than ``_LENGTH_TOLERANCE_S``
    off is no candidate (unknown lengths never veto): the next exact-title hit or the
    next-best fuzzy candidate wins instead.
    """

    _dense: dict[str, npt.NDArray[np.uint64]]
    _sparse: dict[str, tuple[npt.NDArray[np.intp], npt.NDArray[np.uint64]]]

    def __init__(self, local_tracks: Mapping[str, Mapping[str, Any]]) -> None:
        self._source = local_tracks
        self._size = len(local_tracks)
        self._tids: list[str] = []
        self._combined: list[str] = []
        self._exact: dict[str, list[int]] = {}
        seconds: list[float] = []
        first_row: list[int] = []
        row_lengths: list[int] = []
        char_rows: dict[str, tuple[list[int], list[int]]] = {}

        for tid, track in local_tracks.items():
            local_title = (track.get("Title") or "").lower()
            local_artist = (track.get("Artist") or "").lower()
            combined = f"{local_artist} - {local_title}"
            norm_title = _normalize_match_title(local_title)
            if norm_title:
                self._exact.setdefault(norm_title, []).append(len(self._tids))
            self._tids.append(tid)
            self._combined.append(combined)
            seconds.append(_track_seconds(track))
            first_row.append(len(row_lengths))
            for start in range(0, len(combined), _LCS_WORD_BITS):
                chunk = combined[start : start + _LCS_WORD_BITS]
                row = len(row_lengths)
                masks: dict[str, int] = {}
                bit = 1
                for ch in chunk:
                    masks[ch] = masks.get(ch, 0) | bit
                    bit <<= 1
                for ch, mask in masks.items():
                    entry = char_rows.get(ch)
                    if entry is None:
                        char_rows[ch] = ([row], [mask])
                    else:
                        entry[0].append(row)
                        entry[1].append(mask)
                row_lengths.append(len(chunk))

        self._n_rows = len(row_lengths)
        np = _numpy()
        self._lengths = np.array([len(c) for c in self._combined], dtype=np.int64)
        self._seconds = np.array(seconds, dtype=np.float64)
        self._first_row = np.array(first_row, dtype=np.intp)
        self._row_lengths = np.array(row_lengths, dtype=np.int64)
        self._row_low_bits = np.array([(1 << n) - 1 for n in row_lengths], dtype=np.uint64)
        self._dense = {}
        self._sparse = {}
        dense_min_rows = self._n_rows * _DENSE_COLUMN_MIN_SHARE
        for ch, (rows, row_masks) in char_rows.items():
            row_idx = np.array(rows, dtype=np.intp)
            mask_arr = np.array(row_masks, dtype=np.uint64)
            if len(rows) >= dense_min_rows:
                column = np.zeros(self._n_rows, dtype=np.uint64)
                column[row_idx] = mask_arr
                self._dense[ch] = column
            else:
                self._sparse[ch] = (row_idx, mask_arr)

    @property
    def n_rows(self) -> int:
        return self._n_rows

    def covers(self, local_tracks: Mapping[str, Mapping[str, Any]]) -> bool:
        """True while ``local_tracks`` is the same, unresized mapping this index was built from.

        In-place edits of a track's Title/Artist are not detected: the index is a snapshot,
        meant to live for one request's engine.
        """
        return local_tracks is self._source and len(local_tracks) == self._size

    def lcs_upper_bounds(self, query: str) -> npt.NDArray[np.int64]:
        """Per local track (dict order): an upper bound on ``LCS(query, combined)``.

        Exact for local strings up to 64 chars, sum of per-chunk LCS beyond that.
        """
        np = _numpy()
        all_ones, byte_popcount = _bit_tables()
        if not self._tids:
            return np.zeros(0, dtype=np.int64)
        v = np.full(self._n_rows, all_ones, dtype=np.uint64)
        u = np.empty_like(v)
        kept = np.empty_like(v)
        for ch in query:
            column = self._dense.get(ch)
            if column is not None:
                np.bitwise_and(v, column, out=u)
                # u is a subset of v's bits, so v - u == v & ~column: no borrow crosses bits.
                np.subtract(v, u, out=kept)
                # Wraps mod 2**64; carries only travel upward, out of the row's low bits.
                np.add(v, u, out=v)
                np.bitwise_or(v, kept, out=v)
                continue
            sparse = self._sparse.get(ch)
            if sparse is None:
                # Char in no local track: u == 0 everywhere, v unchanged.
                continue
            rows, row_masks = sparse
            v_rows = v[rows]
            u_rows = v_rows & row_masks
            v[rows] = (v_rows + u_rows) | (v_rows - u_rows)
        np.bitwise_and(v, self._row_low_bits, out=v)
        ones = byte_popcount[v.view(np.uint8)].reshape(-1, 8).sum(axis=1)
        return np.add.reduceat(self._row_lengths - ones, self._first_row)

    def _length_agrees(self, idx: int, sc_seconds: float) -> bool:
        local = float(self._seconds[idx])
        return not sc_seconds or not local or abs(local - sc_seconds) <= _LENGTH_TOLERANCE_S

    def best_match(
        self, sc_title: str, sc_artist: str, sc_seconds: float | None = None
    ) -> tuple[str | None, float]:
        """``(local_track_id, score)`` for one SC track; ``(None, 0.0)`` below threshold.

        ``sc_seconds``: the SC track's length; None or 0 matches on names alone.
        """
        sc_s = float(sc_seconds) if sc_seconds and sc_seconds > 0 else 0.0
        sc_combined = f"{sc_artist} - {sc_title}".lower()
        sc_norm_title = _normalize_match_title(sc_title)
        if sc_norm_title:
            for hit in self._exact.get(sc_norm_title, ()):
                if self._length_agrees(hit, sc_s):
                    return self._tids[hit], 1.0
        if not self._tids:
            return None, 0.0

        np = _numpy()
        bounds = 2.0 * self.lcs_upper_bounds(sc_combined) / (self._lengths + len(sc_combined))
        candidates = np.flatnonzero(bounds >= _FUZZY_MATCH_THRESHOLD - _BOUND_SLACK)
        if sc_s:
            local = self._seconds[candidates]
            candidates = candidates[(local <= 0) | (np.abs(local - sc_s) <= _LENGTH_TOLERANCE_S)]
        # Highest bound first; equal bounds in dict order so ties resolve like the old loop.
        order = candidates[np.lexsort((candidates, -bounds[candidates]))]

        best_idx = -1
        best_ratio = 0.0
        for idx, bound in zip(order.tolist(), bounds[order].tolist(), strict=True):
            if bound < best_ratio - _BOUND_SLACK:
                break
            ratio = SequenceMatcher(None, sc_combined, self._combined[idx]).ratio()
            if ratio < _FUZZY_MATCH_THRESHOLD:
                continue
            if ratio > best_ratio or (ratio == best_ratio and idx < best_idx):
                best_ratio = ratio
                best_idx = idx

        if best_idx < 0:
            return None, 0.0
        return self._tids[best_idx], round(best_ratio, 3)


# ──────────────────────────────────────────────────────────────────────────────
# SoundCloud Sync Engine
# ──────────────────────────────────────────────────────────────────────────────


_FIND_OR_CREATE_LOCK = threading.Lock()


class SoundCloudSyncEngine:
    """Syncs SoundCloud playlists → local Rekordbox collection playlists."""

    SYNC_PREFIX = "SC_"

    def __init__(self, db_manager: Any) -> None:
        self.db = db_manager
        self._match_index: _LocalTrackIndex | None = None

    def _normalize_title(self, title: str) -> str:
        return _normalize_match_title(title)

    def _match_index_for(self, local_tracks: Mapping[str, Mapping[str, Any]]) -> _LocalTrackIndex:
        """Index for ``local_tracks``, built once and reused while that mapping is unchanged.

        One engine lives for one request, so a ``sync_all`` or merge run indexes the
        library once instead of once per SC track.
        """
        index = self._match_index
        if index is None or not index.covers(local_tracks):
            started = time.perf_counter()
            index = _LocalTrackIndex(local_tracks)
            self._match_index = index
            logger.info(
                "op=sc_match_index tracks=%d rows=%d elapsed_ms=%.1f",
                len(local_tracks),
                index.n_rows,
                (time.perf_counter() - started) * 1000,
            )
        return index

    def _fuzzy_match_track(
        self,
        sc_title: str,
        sc_artist: str,
        local_tracks: Mapping[str, Mapping[str, Any]],
        sc_duration_ms: int | None = None,
    ) -> str | None:
        """Find the best matching local track. Returns the local track ID or None."""
        tid, _ = self._fuzzy_match_with_score(sc_title, sc_artist, local_tracks, sc_duration_ms)
        return tid

    def _fuzzy_match_with_score(
        self,
        sc_title: str,
        sc_artist: str,
        local_tracks: Mapping[str, Mapping[str, Any]],
        sc_duration_ms: int | None = None,
    ) -> tuple[str | None, float]:
        """Find the best match and return (local_track_id, score). Score 0..1.

        Exact normalised-title hit wins with 1.0 (first in dict order); otherwise the
        highest combined ``artist - title`` ratio >= 0.65, ties to the earlier track.
        ``sc_duration_ms`` (SC's ``duration``) rules out local tracks of another length.
        """
        seconds = sc_duration_ms / 1000 if isinstance(sc_duration_ms, (int, float)) else None
        return self._match_index_for(local_tracks).best_match(sc_title, sc_artist, seconds)

    def find_or_create_playlist(self, sc_playlist_title: str) -> str | None:
        """Find existing synced playlist or create a new one. Returns playlist ID string.
        Respects the 'sc_sync_folder_id' setting: if set, creates the playlist inside
        that local Rekordbox folder instead of ROOT.
        """
        # Download threads finish in parallel: look-up + create must be one step, or two
        # tracks of a new playlist each create their own "SC_<title>".
        with _FIND_OR_CREATE_LOCK:
            return self._find_or_create_playlist(sc_playlist_title)

    def _find_or_create_playlist(self, sc_playlist_title: str) -> str | None:
        from .services import SettingsManager

        sync_name = f"{self.SYNC_PREFIX}{sc_playlist_title}"
        for pl in self.db.playlists:
            if pl.get("Name") == sync_name:
                return str(pl.get("ID"))
        try:
            if hasattr(self.db, "create_playlist"):
                # Determine target parent folder from settings
                target_folder_id = SettingsManager.load().get("sc_sync_folder_id") or "ROOT"
                logger.info(f"[SC] Creating playlist '{sync_name}' in folder id={target_folder_id}")
                # db.create_playlist() returns a node_data dict: {"ID": str, "Name": str, ...}
                node_data = self.db.create_playlist(sync_name, parent_id=target_folder_id)
                if isinstance(node_data, dict):
                    pid = str(node_data["ID"])
                else:
                    pid = str(node_data)
                logger.info(f"[SC] Created synced playlist: {sync_name} (ID: {pid})")
                return pid
            else:
                logger.warning("[SC] Database does not support create_playlist.")
        except Exception as exc:
            logger.error(f"[SC] Failed to create playlist {sync_name}: {exc}")
        return None

    def sync_playlist(self, sc_playlist: dict, auth_token: str) -> dict:
        """
        Sync a single SoundCloud playlist to local collection.
        Handles dead tracks gracefully (Criterion 9).
        """
        title = sc_playlist.get("title", "Untitled")
        sc_id = sc_playlist.get("id")

        result = {
            "playlist_title": title,
            "sc_id": sc_id,
            "matched": 0,
            "unmatched": 0,
            "already_synced": 0,
            "added": 0,
            "dead_tracks": 0,
            "errors": [],
        }

        # Fetch full track list
        if sc_playlist.get("is_likes"):
            sc_tracks = sc_playlist.get("tracks", [])
        else:
            # A playlist dict without an id used to build '/playlists/None', which SC
            # answers with a 404 -> a bogus 're-login' toast.
            sc_tracks = (
                SoundCloudPlaylistAPI.get_full_playlist_tracks(sc_id, auth_token) if sc_id else []
            )

        if not sc_tracks:
            result["errors"].append("No live tracks found in playlist (all may have been deleted).")
            return result

        pid = self.find_or_create_playlist(title)
        if not pid:
            result["errors"].append("Could not create or find local playlist.")
            return result

        # Existing track IDs in the local playlist (to skip re-adds)
        existing_track_ids: set = set()
        try:
            existing = self.db.get_playlist_tracks(pid)
            existing_track_ids = {str(t.get("id", t.get("ID", ""))) for t in existing}
        except Exception:
            pass

        local_tracks = self.db.tracks if hasattr(self.db, "tracks") else {}

        for sc_track in sc_tracks:
            sc_title = sc_track.get("title", "")
            sc_artist = sc_track.get("artist", "")

            if not sc_title:
                result["dead_tracks"] += 1
                continue

            matched_tid = self._fuzzy_match_track(
                sc_title, sc_artist, local_tracks, sc_track.get("duration")
            )
            if matched_tid:
                result["matched"] += 1
                if matched_tid in existing_track_ids:
                    result["already_synced"] += 1
                else:
                    try:
                        add = getattr(self.db, "add_track_to_playlist", None) or getattr(
                            self.db.active_db, "add_track_to_playlist", None
                        )
                        if add is None:
                            pass
                        elif add(pid, matched_tid) is False:
                            result["errors"].append(f"Failed to add '{sc_title}'")
                        else:
                            result["added"] += 1
                            # Two SC entries of one local track: the second is no re-add.
                            existing_track_ids.add(matched_tid)
                    except Exception as exc:
                        result["errors"].append(f"Failed to add '{sc_title}': {exc}")
            else:
                result["unmatched"] += 1

        return result

    def sync_all(self, playlists: list[dict], auth_token: str) -> list[dict]:
        """Sync all provided playlists sequentially."""
        results = []
        for pl in playlists:
            result = self.sync_playlist(pl, auth_token)
            results.append(result)
        return results

    def preview_matches(self, sc_playlist: dict, auth_token: str) -> list[dict]:
        """
        Dry-run: return per-track match details WITHOUT writing to the DB.
        Used by the Inspector Panel endpoint.
        Returns list of dicts:
          { sc_title, sc_artist, sc_url, local_id, local_title, local_artist, score, status }
          status: 'matched' | 'unmatched' | 'dead'
        """
        sc_id = sc_playlist.get("id")
        if sc_playlist.get("is_likes"):
            sc_tracks = sc_playlist.get("tracks", [])
        else:
            sc_tracks = (
                SoundCloudPlaylistAPI.get_full_playlist_tracks(sc_id, auth_token) if sc_id else []
            )

        local_tracks = self.db.tracks if hasattr(self.db, "tracks") else {}
        preview = []

        for sc_track in sc_tracks:
            sc_title = sc_track.get("title", "")
            sc_artist = sc_track.get("artist", "")

            if not sc_title:
                preview.append(
                    {
                        "sc_title": "",
                        "sc_artist": sc_artist,
                        "sc_url": sc_track.get("permalink_url", ""),
                        "local_id": None,
                        "local_title": None,
                        "local_artist": None,
                        "score": 0.0,
                        "status": "dead",
                    }
                )
                continue

            tid, score = self._fuzzy_match_with_score(
                sc_title, sc_artist, local_tracks, sc_track.get("duration")
            )
            if tid:
                local = local_tracks[tid]
                preview.append(
                    {
                        "sc_title": sc_title,
                        "sc_artist": sc_artist,
                        "sc_url": sc_track.get("permalink_url", ""),
                        "local_id": tid,
                        "local_title": local.get("Title", ""),
                        "local_artist": local.get("Artist", ""),
                        "score": score,
                        "status": "matched",
                    }
                )
            else:
                preview.append(
                    {
                        "sc_title": sc_title,
                        "sc_artist": sc_artist,
                        "sc_url": sc_track.get("permalink_url", ""),
                        "local_id": None,
                        "local_title": None,
                        "local_artist": None,
                        "score": 0.0,
                        "status": "unmatched",
                    }
                )

        return preview
