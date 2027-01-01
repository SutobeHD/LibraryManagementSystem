"""
SoundCloud Downloader — Dedup-aware download pipeline with two acquisition paths.

ACQUISITION PATHS
=================
1. Official download endpoint (preferred):
     GET https://api.soundcloud.com/tracks/{id}/download
   Used when the creator enabled the download button (`downloadable: true`).
   Returns the original uploaded file (WAV, FLAC, or MP3).

2. Stream reconstruction (fallback):
     GET https://api-v2.soundcloud.com/tracks/{id}  →  media.transcodings[]
   Uses the exact same signed CDN streams the SoundCloud web player plays for
   the authenticated user. Supports `progressive` (direct MP3) and `hls`
   (segment download + ffmpeg copy-mux to .m4a).

LEGAL BOUNDARIES
================
We only download what the user's own account has streaming access to via
SoundCloud's own API — we do NOT circumvent any DRM, paywall, or access
control. Explicit gates:

  - `snipped: true` transcodings are rejected (30-second preview clips for
    paywalled content the user has no full access to — saving those as full
    tracks would be misleading).
  - 401/403 responses from the transcoding-signing endpoint are respected;
    the track is skipped without retrying through another path.
  - `hq` (Go+ 256 kbps AAC) transcodings are ONLY used when SoundCloud itself
    returns them — SC only does this for accounts with an active Go+
    subscription. We never probe for higher quality than the user has paid
    for.
  - Encrypted (DRM) transcodings are never touched; the card says so.
  - No re-encoding of HLS segments: ffmpeg is invoked with `-c copy` which
    just repackages the existing AAC/MP3 bytes into a standard container.

This matches the legal surface of the SoundCloud web player itself — it is a
Terms-of-Service question (civil contract between user and SoundCloud), not a
copyright circumvention question.

DEDUPLICATION
=============
Two-layer dedup is applied before every download:
  1. SoundCloud track ID → O(1) SQLite indexed query
  2. SHA-256 content hash after download → catches re-uploads with new IDs

FILE ORGANIZATION
=================
  {MUSIC_DIR}/SoundCloud/{sanitized_artist}/{sanitized_title}.{ext}

POST-DOWNLOAD PIPELINE
======================
  1. SHA-256 hash → content-based dedup check
  2. Registry update (status = downloaded)
  3. Background: BPM/key analysis → registry update (status = analyzed)
  4. Background: Auto-import into library + auto-sort into matching SC playlist

A playlist request also passes the library (sc_library_link): a track that is already
there in good quality is linked into SC_<title> instead of downloaded.
"""

import contextlib
import ipaddress
import logging
import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Sequence
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin, urlparse

import requests

from . import download_registry as registry
from .config import MUSIC_DIR
from .ffmpeg_resolver import resolve_for_encoder, resolve_for_protocols
from .slot_queue import SlotQueue

if TYPE_CHECKING:
    from .artist_store.recognizer import Recognition
    from .sc_library_link import LibraryHit, LibraryIndex

logger = logging.getLogger(__name__)

# Allowed audio extensions from official SC downloads
_ALLOWED_EXTS = frozenset(
    {".mp3", ".wav", ".flac", ".aiff", ".aif", ".ogg", ".opus", ".m4a", ".aac"}
)

# Maximum per-component filename length (Windows MAX_PATH-safe)
_MAX_NAME_LEN = 80

# Network timeouts
_API_TIMEOUT = 15  # seconds — URL resolution / redirect
_DOWNLOAD_TIMEOUT = 180  # seconds — actual file download (large files up to ~500 MB)

# Disk-exhaustion guard. 1 GiB > any plausible single SC audio file.
_MAX_DOWNLOAD_BYTES = 1_073_741_824  # 1 GiB

# Hosts the final download URL is allowed to live on. Anything outside this
# list is SSRF surface — see project_sc_downloader_security memory.
_ALLOWED_CDN_HOST_SUFFIXES = (
    "sndcdn.com",
    "soundcloud.com",
    # Signed HLS playlists: api-v2 hands out playback.media-streaming.soundcloud.cloud
    # (PC test 2026-11-28). Without it every stream-only track failed. Kept out of the
    # first-party list below: the URL is signed and never needs the user's token.
    "media-streaming.soundcloud.cloud",
    "amazonaws.com",
    "cloudfront.net",
    "akamaihd.net",
    "akamaized.net",
)

# Hosts the OAuth bearer is allowed to reach. Strict SC-only subset of the
# CDN allowlist — signed AWS/Cloudfront/Akamai URLs carry their own query
# signature and must never see the user's token.
_SC_FIRST_PARTY_HOST_SUFFIXES = (
    "soundcloud.com",
    "sndcdn.com",
)

# ffmpeg's default protocol set includes `file:` and `concat:`. A hostile
# m3u8 from a compromised CDN could read local files — pin to network only.
_FFMPEG_PROTOCOL_WHITELIST = "https,tls,tcp,crypto,httpproxy"
# What an HLS fetch cannot do without; crypto/httpproxy stay optional.
_HLS_REQUIRED_PROTOCOLS = ("https", "tls", "tcp")

# Small files the app reads into memory (HLS playlists, covers): a cap each, redirects
# followed by hand so that every hop passes the allowlist.
_MAX_PLAYLIST_BYTES = 10 * 1024 * 1024
_MAX_ARTWORK_BYTES = 10 * 1024 * 1024
_MAX_REDIRECTS = 5
_MAX_NESTED_PLAYLISTS = 16
_MAX_HLS_LINE = 4095  # ffmpeg cuts a longer playlist line, so it would read another URL

_PLAIN_STREAM_PROTOCOLS = ("progressive", "hls")
_QUALITY_RANK = {"hq": 2, "sq": 1, "lq": 0}

# v2 API — needed for `media.transcodings[]`. The public v1 (api.soundcloud.com)
# doesn't expose the transcoding URLs used by the web player.
_V2_API_BASE = "https://api-v2.soundcloud.com"

# Browser-like User-Agent — the v2 /tracks endpoint will reject generic clients.
_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

# Content-Type → extension mapping
_CT_MAP: dict[str, str] = {
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/flac": ".flac",
    "audio/x-flac": ".flac",
    "audio/aiff": ".aiff",
    "audio/x-aiff": ".aiff",
    "audio/ogg": ".ogg",
    "audio/opus": ".opus",
    "audio/aac": ".aac",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
}


# ── Filename helpers ───────────────────────────────────────────────────────────

# M6: Windows reserved device names. Even with a safe extension, naming a
# file CON.mp3 / NUL.txt etc. fails or opens the device handle. Match the
# stem (before optional dot+ext) case-insensitively.
_WIN_RESERVED_RE = re.compile(
    r"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\.|$)",
    re.IGNORECASE,
)


def _sanitize_name(name: str) -> str:
    """
    Convert an artist/title string to a safe filesystem component.
    Strips Windows/Unix path-illegal characters, collapses whitespace, limits length.

    M6: also prefixes Windows-reserved device names (CON, PRN, AUX, NUL,
    COM1–9, LPT1–9) with an underscore so the resulting path can never
    resolve to a device handle.
    """
    if not name or not name.strip():
        return "Unknown"
    # Replace illegal chars (Windows: < > : " / \ | ? * and control chars)
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)
    safe = re.sub(r"\s+", " ", safe).strip(" ._")
    if len(safe) > _MAX_NAME_LEN:
        safe = safe[:_MAX_NAME_LEN].rstrip(" ._")
    if _WIN_RESERVED_RE.match(safe):
        safe = "_" + safe
    return safe or "Unknown"


def _build_save_path(artist: str, title: str, ext: str) -> Path:
    """
    Canonical path for a downloaded track:
      {MUSIC_DIR}/SoundCloud/{sanitized_artist}/{sanitized_title}.{ext}

    Handles filename collisions by appending a numeric suffix.
    Creates the artist subdirectory if it doesn't exist.
    """
    artist_dir = MUSIC_DIR / "SoundCloud" / _sanitize_name(artist)
    artist_dir.mkdir(parents=True, exist_ok=True)
    stem = _sanitize_name(title)
    candidate = artist_dir / f"{stem}{ext}"
    counter = 1
    while candidate.exists():
        candidate = artist_dir / f"{stem} ({counter}){ext}"
        counter += 1

    # L1: Windows MAX_PATH = 260 (without the \\?\ prefix). We aim for ≤250 to
    # leave headroom for the ".part" temp-file suffix used during download.
    # If the candidate is too long, truncate the stem and retry collision-handling.
    MAX_TOTAL = 250
    if len(str(candidate)) > MAX_TOTAL:
        overflow = len(str(candidate)) - MAX_TOTAL
        # Reserve room for ext + " (NN)" collision suffix.
        new_stem_len = max(8, len(stem) - overflow - 8)
        truncated_stem = stem[:new_stem_len].rstrip(" ._") or "track"
        logger.warning(
            "[SC-DL] Path > %d chars, truncating stem %r -> %r",
            MAX_TOTAL,
            stem,
            truncated_stem,
        )
        candidate = artist_dir / f"{truncated_stem}{ext}"
        counter = 1
        while candidate.exists():
            candidate = artist_dir / f"{truncated_stem} ({counter}){ext}"
            counter += 1
    return candidate


def _guess_extension(content_type: str, url: str) -> str:
    """Determine file extension from Content-Type header, falling back to URL path."""
    ct_lower = content_type.lower()
    for mime, ext in _CT_MAP.items():
        if mime in ct_lower:
            return ext
    # Fall back: extract from URL path before the query string
    url_stem = url.split("?")[0]
    suffix = Path(url_stem).suffix.lower()
    return suffix if suffix in _ALLOWED_EXTS else ".mp3"


def _host_matches_suffixes(
    url: str,
    suffixes: tuple[str, ...],
    *,
    allow_http: bool = False,
    reject_ip_literals: bool = False,
) -> bool:
    """Shared primitive behind `_is_sc_first_party_url` and `_is_allowed_cdn_url`.

    `host == apex` OR `host endswith ".apex"` — the dotted form blocks the
    `evil.sndcdn.com.attacker.com` suffix-confusion attack while still
    accepting the apex domain itself.
    """
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    allowed_schemes = ("http", "https") if allow_http else ("https",)
    if parsed.scheme not in allowed_schemes:
        return False
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    if reject_ip_literals:
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass  # not a literal — proceed
        else:
            return False
    return host in suffixes or any(host.endswith("." + s) for s in suffixes)


def _url_host(url: str) -> str:
    """Hostname only, for log lines: a signed CDN query never belongs in a log."""
    try:
        return urlparse(url).hostname or "?"
    except ValueError:
        return "?"


def _is_sc_first_party_url(url: str) -> bool:
    """The OAuth bearer must only ever leave the process for these hosts."""
    return _host_matches_suffixes(url, _SC_FIRST_PARTY_HOST_SUFFIXES)


def _is_allowed_cdn_url(url: str) -> bool:
    """Final-URL SSRF guard: only hosts that may receive a download GET."""
    return _host_matches_suffixes(
        url, _ALLOWED_CDN_HOST_SUFFIXES, allow_http=True, reject_ip_literals=True
    )


_PRINTABLE_URL_RE = re.compile(r"[\x21-\x5b\x5d-\x7e]+")  # ASCII, no space, no backslash
_URL_IN_TEXT_RE = re.compile(r"https?://[^\s'\"]+")


def _is_fetchable_url(url: str) -> bool:
    """``_is_allowed_cdn_url``, https only, and spelled so that every URL parser agrees.

    A backslash or user info lets two parsers read two different hosts out of one URL
    (``https://evil.example\\@sndcdn.com/``): checked here, fetched there.
    """
    if not _PRINTABLE_URL_RE.fullmatch(url) or not url.lower().startswith("https://"):
        return False
    return _is_allowed_cdn_url(url) and "@" not in urlparse(url).netloc


def _hosts_only(text: str) -> str:
    """``text`` with every URL cut down to its host: ffmpeg's errors quote signed URLs."""
    return _URL_IN_TEXT_RE.sub(lambda m: f"<{_url_host(m.group(0))}>", text)


# ── Network helpers ────────────────────────────────────────────────────────────

# The downloader's own calls to api / api-v2 back off on HTTP 429: a playlist burst
# otherwise ended in "no stream / paywall" failures. Waits follow SoundCloud's answer
# (soundcloud_api._rate_limit_wait), capped so one track cannot hold a thread for long.
_MAX_429_RETRIES = 3
_MAX_429_WAIT_S = 60.0


class SoundCloudRateLimited(RuntimeError):
    """SoundCloud still answered 429 after every backoff."""


def _api_get(url: str, **kwargs) -> requests.Response:
    """``requests.get`` that waits and retries up to _MAX_429_RETRIES times on HTTP 429.

    Raises SoundCloudRateLimited when the limit outlasts the retries; network errors
    propagate as before.
    """
    from .soundcloud_api import _rate_limit_wait

    fallback = 2.0
    for attempt in range(_MAX_429_RETRIES + 1):
        resp = requests.get(url, **kwargs)
        if resp.status_code != 429:
            return resp
        wait = min(_rate_limit_wait(resp, fallback), _MAX_429_WAIT_S)
        resp.close()
        if attempt == _MAX_429_RETRIES:
            break
        logger.warning(
            "[SC-DL] HTTP 429 from %s, retry %d/%d in %.1fs",
            _url_host(url),
            attempt + 1,
            _MAX_429_RETRIES,
            wait,
        )
        time.sleep(wait)
        fallback *= 2
    raise SoundCloudRateLimited(f"HTTP 429 from {_url_host(url)}")


class StreamRefusal(Enum):
    """Why a track has no stream to download; the value is the text the user reads."""

    DRM = (
        "Download fehlgeschlagen: Der Track ist DRM-geschützt. SoundCloud liefert ihn nur "
        "verschlüsselt aus, solche Streams lädt die App nicht."
    )
    PREVIEW = (
        "Download fehlgeschlagen: Für dein Konto gibt es nur die 30-Sekunden-Vorschau "
        "(Go+ ohne Abo)."
    )
    NO_ACCESS = (
        "Download fehlgeschlagen: SoundCloud verweigert deinem Konto den Zugriff "
        "(privat oder Paywall)."
    )
    UNAVAILABLE = (
        "Download fehlgeschlagen: kein verfügbarer Stream. Der Track ist gelöscht, privat "
        "oder gesperrt."
    )
    NETWORK = (
        "Download fehlgeschlagen: SoundCloud war nicht erreichbar oder hat fehlerhaft "
        "geantwortet. Bitte später erneut versuchen."
    )


class StreamUnavailable(RuntimeError):
    """No stream this account may download; ``str()`` is the text for the user."""

    def __init__(self, reason: StreamRefusal) -> None:
        super().__init__(reason.value)
        self.reason = reason


class _FetchRefused(RuntimeError):
    """A small fetch the guards or the server turned down. The text names hosts only."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def _fetch_small(url: str, max_bytes: int, auth_token: str | None = None) -> tuple[bytes, str]:
    """GET a playlist or cover into memory; returns (body, URL it really came from).

    Every redirect hop has to pass ``_is_fetchable_url`` before it is requested, and the
    token goes to first-party hosts only. Raises ``_FetchRefused`` or
    ``requests.RequestException``.
    """
    for _hop in range(_MAX_REDIRECTS + 1):
        if not _is_fetchable_url(url):
            raise _FetchRefused(f"URL outside the CDN allowlist, host={_url_host(url)}")
        headers = {"User-Agent": _UA}
        if auth_token and _is_sc_first_party_url(url):
            headers["Authorization"] = f"OAuth {auth_token}"
        with requests.get(
            url, headers=headers, stream=True, timeout=_API_TIMEOUT, allow_redirects=False
        ) as resp:
            location = resp.headers.get("Location")
            if 300 <= resp.status_code < 400 and location:
                url = urljoin(url, location)
                continue
            if resp.status_code != 200:
                raise _FetchRefused(
                    f"HTTP {resp.status_code} from {_url_host(url)}", resp.status_code
                )
            body = bytearray()
            for chunk in resp.iter_content(chunk_size=65_536):
                body += chunk
                if len(body) > max_bytes:
                    raise _FetchRefused(f"more than {max_bytes} bytes from {_url_host(url)}")
            return bytes(body), url
    raise _FetchRefused(f"more than {_MAX_REDIRECTS} redirects, last host={_url_host(url)}")


def _resolve_official_download_url(
    sc_track_id: str,
    auth_token: str | None,
) -> str | None:
    """
    Resolve the official download URL for a downloadable SC track.

    Flow:
      GET /tracks/{id}/download  →  follow redirect(s)  →  return final URL

    The final URL points to the CDN (typically AWS S3). We stream from there.
    Returns None on any network or HTTP error; caller decides what to do.
    """
    from .soundcloud_api import SC_API_BASE, get_sc_client_id

    headers: dict[str, str] = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        )
    }
    if auth_token:
        headers["Authorization"] = f"OAuth {auth_token}"

    params: dict[str, str] = {} if auth_token else {"client_id": get_sc_client_id()}
    url = f"{SC_API_BASE}/tracks/{sc_track_id}/download"
    logger.info("[SC-DL] Resolving official download URL: sc_id=%s", sc_track_id)

    try:
        # H8: ``stream=True`` opens an unbuffered connection — without an
        # explicit close the underlying urllib3 connection leaks back into
        # the pool with un-drained body bytes. ``with`` guarantees release
        # via ``resp.close()`` on every exit path.
        with _api_get(
            url,
            headers=headers,
            params=params,
            allow_redirects=True,  # follow the 302 chain to the CDN
            timeout=_API_TIMEOUT,
            stream=True,  # avoid buffering the body here
        ) as resp:
            resp.raise_for_status()
            final_url = resp.url
            # SSRF guard: only accept resolved URLs that land on a known SC
            # CDN host. Without this, a hostile redirect could point us at
            # localhost / cloud metadata / an attacker host — and the
            # subsequent _stream_file_to_temp call would attach the OAuth
            # token to that request and write the response to disk.
            if not _is_allowed_cdn_url(final_url):
                logger.warning(
                    "[SC-DL] Rejected resolved URL outside CDN allowlist for sc_id=%s",
                    sc_track_id,
                )
                return None
            logger.info("[SC-DL] Resolved to host=%s", _url_host(final_url))
            return final_url

    except requests.HTTPError as exc:
        code = exc.response.status_code if exc.response is not None else "?"
        logger.error("[SC-DL] HTTP %s resolving download URL for sc_id=%s", code, sc_track_id)
        return None
    except requests.RequestException as exc:
        logger.error(
            "[SC-DL] Network error resolving download URL (sc_id=%s): %s",
            sc_track_id,
            type(exc).__name__,
        )
        return None
    except SoundCloudRateLimited as exc:  # the stream path below has its own backoff
        logger.warning("[SC-DL] Official download rate-limited (sc_id=%s): %s", sc_track_id, exc)
        return None


def _normalize_track_id(raw) -> str | None:
    """
    Coerce a track-id value into a clean string ID.

    Older registry rows accidentally stored the full
    ``str((tid, analysis_dict))`` representation (the historical Tuple bug),
    e.g. ``('1778088975330', {'bpm': 154.0, ...})``. We pull the first
    numeric token out of that to recover a usable ID. Returns None when
    nothing usable is found.
    """
    if raw is None:
        return None
    if isinstance(raw, (int,)):
        return str(raw)
    s = str(raw)
    if not s or s.lower() == "none":
        return None
    # Hard length cap before any parsing: a real SC track-id is ≤ 20 digits
    # and the historical tuple-blob bug topped out around ~400 chars. A
    # multi-KB string here is corrupt input — bail rather than feed it to
    # ast.literal_eval (worst-case quadratic on pathological literals).
    if len(s) > 2048:
        logger.warning(
            "[SC-DL] _normalize_track_id: oversized input (%d chars) — rejecting", len(s)
        )
        return None
    # Already clean (purely digits, optional underscore prefix for XML mode)
    if s.isdigit() or (
        s.startswith("pl_") is False and "_" not in s and " " not in s and "(" not in s
    ):
        return s
    # Try to literal-eval in case it's a real tuple repr
    try:
        import ast

        v = ast.literal_eval(s)
        if isinstance(v, tuple) and v:
            return _normalize_track_id(v[0])
    except (ValueError, SyntaxError):
        pass
    # Fallback: regex out the first long digit run (tids are 13+ digits)
    import re

    m = re.search(r"\d{6,}", s)
    return m.group(0) if m else None


def _resolve_stream_via_transcodings(
    sc_track_id: str,
    auth_token: str | None,
) -> dict:
    """
    Resolve a signed CDN stream URL via the v2 `media.transcodings[]` array.

    This is the same mechanism the SoundCloud web player uses. We only use what
    SC itself returns for the authenticated account — no paywall circumvention,
    no DRM bypass. See module docstring for the legal boundary contract.

    Returns a dict:
        {url: <signed CDN URL>, protocol: "progressive"|"hls",
         mime_type: str, quality: "sq"|"hq"}
    Raises StreamUnavailable with the reason: DRM only, preview only, no access
    (401/403), nothing there, or a network error. A rate limit that outlasts the
    backoff stays SoundCloudRateLimited.
    """
    from .soundcloud_api import get_sc_web_client_id

    base_headers = {"User-Agent": _UA, "Accept": "application/json"}
    auth_headers = dict(base_headers)
    if auth_token:
        auth_headers["Authorization"] = f"OAuth {auth_token}"

    try:
        client_id = get_sc_web_client_id()
    except RuntimeError as exc:
        logger.error("[SC-DL] No client_id available for sc_id=%s: %s", sc_track_id, exc)
        raise StreamUnavailable(StreamRefusal.NETWORK) from exc
    params = {"client_id": client_id}

    # Step 1 — fetch v2 track metadata (includes media.transcodings[]) ────────
    # Try with OAuth first; if SC rejects (often because token's v1-style is
    # incompatible with v2), retry anonymously like the soundcloud-dl extension
    # does — client_id alone is enough for public tracks.
    track_data = None
    used_auth = bool(auth_token)
    refusal = StreamRefusal.NO_ACCESS
    attempts = []
    if auth_token:
        attempts.append((auth_headers, "auth"))
    attempts.append((base_headers, "anon"))
    for attempt_headers, attempt_label in attempts:
        try:
            resp = _api_get(
                f"{_V2_API_BASE}/tracks/{sc_track_id}",
                headers=attempt_headers,
                params=params,
                timeout=_API_TIMEOUT,
            )
            if resp.status_code in (401, 403):
                logger.info(
                    "[SC-DL] v2 metadata HTTP %s on attempt=%s for sc_id=%s",
                    resp.status_code,
                    attempt_label,
                    sc_track_id,
                )
                continue  # try next variant
            if resp.status_code in (404, 410):
                logger.info(
                    "[SC-DL] v2 metadata HTTP %s on attempt=%s for sc_id=%s",
                    resp.status_code,
                    attempt_label,
                    sc_track_id,
                )
                if refusal is not StreamRefusal.NETWORK:
                    refusal = StreamRefusal.UNAVAILABLE
                continue
            resp.raise_for_status()
            track_data = resp.json()
            used_auth = attempt_label == "auth"
            break
        except requests.RequestException as exc:
            logger.warning(
                "[SC-DL] v2 metadata fetch error attempt=%s sc_id=%s: %s",
                attempt_label,
                sc_track_id,
                type(exc).__name__,
            )
            refusal = StreamRefusal.NETWORK
            continue
        except ValueError:
            logger.warning(
                "[SC-DL] v2 metadata non-JSON attempt=%s sc_id=%s",
                attempt_label,
                sc_track_id,
            )
            refusal = StreamRefusal.NETWORK
            continue

    if track_data is None:
        logger.warning("[SC-DL] No track data for sc_id=%s (reason=%s)", sc_track_id, refusal.name)
        raise StreamUnavailable(refusal)

    transcodings = (track_data.get("media") or {}).get("transcodings") or []
    track_auth = track_data.get("track_authorization")

    if not transcodings:
        logger.warning(
            "[SC-DL] sc_id=%s has no transcodings (private/removed/unavailable)",
            sc_track_id,
        )
        raise StreamUnavailable(StreamRefusal.UNAVAILABLE)

    # Legal gate: reject 30s-preview (`snipped`) transcodings — those are what
    # SC serves when the user has NO full access to the track. Downloading the
    # preview and saving as a full file would be misleading and cross from
    # "what I can stream" into "what I'm circumventing".
    full_transcodings = [t for t in transcodings if not t.get("snipped", False)]
    if not full_transcodings:
        logger.warning(
            "[SC-DL] sc_id=%s only exposes snipped previews — "
            "user has no full streaming access. Skipping.",
            sc_track_id,
        )
        raise StreamUnavailable(StreamRefusal.PREVIEW)

    # Only plain streams: `cbc-/ctr-encrypted-hls` is DRM and stays untouched (legal
    # boundary). Ranked before choosing — picking first and checking after failed a
    # track whose encrypted entry happened to come first.
    playable = [
        t
        for t in full_transcodings
        if (t.get("format") or {}).get("protocol") in _PLAIN_STREAM_PROTOCOLS
    ]
    protocols = sorted({str((t.get("format") or {}).get("protocol")) for t in full_transcodings})
    encrypted = any("encrypted" in protocol for protocol in protocols)
    # What is left to say when no plain stream can be had.
    no_plain = StreamRefusal.DRM if encrypted else StreamRefusal.UNAVAILABLE
    if not playable:
        logger.warning(
            "[SC-DL] sc_id=%s offers no plain stream (protocols=%s) — DRM or unsupported",
            sc_track_id,
            protocols,
        )
        raise StreamUnavailable(no_plain)

    # Rank: hq (Go+) > sq > lq, then progressive > hls (simpler muxing), then a fixed
    # bitrate preset over adaptive `abr_*`. Without the lq step a list that starts
    # with the 96 kbps `lq` entry kept it over `sq` (PC test 2026-11-28). SC only
    # returns `hq` when the authenticated account is Go+ — we honor whatever SC
    # chose to expose; we never probe for paid quality.
    def _rank(t: dict) -> tuple:
        quality = _QUALITY_RANK.get(str(t.get("quality")), 0)
        proto = 1 if (t.get("format") or {}).get("protocol") == "progressive" else 0
        fixed = 0 if str(t.get("preset") or "").startswith("abr") else 1
        return (quality, proto, fixed)

    def _sign(tc_url: str) -> tuple[dict | None, StreamRefusal]:
        """(signed body, why not). NO_ACCESS only when every attempt got 401/403."""
        # `tc_url` comes out of a response body, so the token rides along only when
        # it points at SoundCloud itself.
        with_auth = used_auth
        if with_auth and not _is_sc_first_party_url(tc_url):
            logger.warning(
                "[SC-DL] Transcoding URL off SoundCloud (host=%s) — signing without the token",
                _url_host(tc_url),
            )
            with_auth = False
        sign_params = {"client_id": client_id}
        if track_auth:
            sign_params["track_authorization"] = track_auth
        sign_attempts = [(auth_headers if with_auth else base_headers, "primary")]
        if with_auth:
            sign_attempts.append((base_headers, "anon-fallback"))
        denials = 0
        failure = no_plain
        for s_headers, s_label in sign_attempts:
            try:
                resp = _api_get(tc_url, headers=s_headers, params=sign_params, timeout=_API_TIMEOUT)
                if resp.status_code >= 400:
                    # Status only: requests' HTTPError text carries the full query
                    # (client_id, track_authorization).
                    logger.info(
                        "[SC-DL] Transcoding sign HTTP %s on %s for sc_id=%s",
                        resp.status_code,
                        s_label,
                        sc_track_id,
                    )
                    denials += resp.status_code in (401, 403)
                    if resp.status_code >= 500:
                        failure = StreamRefusal.NETWORK
                    continue
                return resp.json(), failure
            except requests.RequestException as exc:
                logger.warning(
                    "[SC-DL] Transcoding sign error %s sc_id=%s: %s",
                    s_label,
                    sc_track_id,
                    type(exc).__name__,
                )
                failure = StreamRefusal.NETWORK
            except ValueError:
                logger.warning(
                    "[SC-DL] Transcoding sign non-JSON %s sc_id=%s",
                    s_label,
                    sc_track_id,
                )
                failure = StreamRefusal.NETWORK
        return None, StreamRefusal.NO_ACCESS if denials == len(sign_attempts) else failure

    # Step 2 — resolve the signed CDN URL, best candidate first ───────────────────
    # A candidate whose signing fails hands over to the next: the adaptive `abr_sq`
    # entry 404s on signing for some tracks while the fixed `lq` one signs fine. A
    # 401/403 is SoundCloud refusing this account — respected, no other candidate.
    signed = None
    best: dict = {}
    refusal = no_plain
    for candidate in sorted(playable, key=_rank, reverse=True):
        tc_url = candidate.get("url")
        if not tc_url:
            continue
        signed, failure = _sign(tc_url)
        if signed is not None and signed.get("url"):
            best = candidate
            break
        signed = None
        if failure is StreamRefusal.NO_ACCESS:
            refusal = failure
            break
        if failure is StreamRefusal.NETWORK:
            refusal = failure

    if signed is None:
        logger.warning(
            "[SC-DL] No signed stream for sc_id=%s (%d candidates, reason=%s)",
            sc_track_id,
            len(playable),
            refusal.name,
        )
        raise StreamUnavailable(refusal)

    fmt = best.get("format") or {}
    protocol = fmt.get("protocol")
    mime = fmt.get("mime_type", "")
    quality = best.get("quality", "sq")
    cdn_url = signed["url"]

    logger.info(
        "[SC-DL] Resolved transcoding: sc_id=%s protocol=%s quality=%s mime=%s",
        sc_track_id,
        protocol,
        quality,
        mime,
    )
    return {
        "url": cdn_url,
        "protocol": protocol,
        "mime_type": mime,
        "quality": quality,
    }


# Overlapping on purpose (lookahead): a quoted "URI=" cannot hide the real attribute
# behind it. ffmpeg also takes an unquoted value and one without its closing quote.
_HLS_URI_ATTR_RE = re.compile(r"""(?=URI=(?:"([^"]*)|([^,\s"]*)))""")
_URI_SCHEME_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*:")


def _resolve_hls_uri(base: str, uri: str) -> str:
    """Absolute https URL of a playlist entry on an allowed host, or ``_FetchRefused``."""
    if not _PRINTABLE_URL_RE.fullmatch(uri):
        raise _FetchRefused("playlist entry with unusual characters")
    if _URI_SCHEME_RE.match(uri) and not uri.lower().startswith("https://"):
        raise _FetchRefused(f"playlist entry with scheme {uri.split(':', 1)[0][:20]!r}")
    url = urljoin(base, uri)
    if not _is_fetchable_url(url):
        raise _FetchRefused(f"playlist names a host outside the allowlist: {_url_host(url)}")
    return url


def _read_hls_playlist(url: str, auth_token: str | None) -> tuple[str, list[str], list[str]]:
    """Fetch one m3u8: (URL it came from, nested playlist URLs, every other URL in it).

    Read the way ffmpeg reads it — lines end at CR, LF or NUL, a URI may stand in any
    tag — so nothing ffmpeg would fetch goes unchecked.
    """
    body, base = _fetch_small(url, _MAX_PLAYLIST_BYTES, auth_token)
    lines = [
        line.rstrip(" \t\v\f")
        for line in re.split(r"[\r\n\0]", body.decode("utf-8", errors="replace"))
    ]
    if lines[0] != "#EXTM3U":
        raise _FetchRefused(f"no HLS playlist from {_url_host(base)}")
    playlists: list[str] = []
    media: list[str] = []
    variant_next = has_segments = False
    for line in lines[1:]:
        if len(line) > _MAX_HLS_LINE:
            raise _FetchRefused("playlist line too long")
        if line.startswith("#"):
            variant_next = variant_next or line.startswith("#EXT-X-STREAM-INF:")
            target = playlists if line.startswith("#EXT-X-MEDIA:") else media
            for match in _HLS_URI_ATTR_RE.finditer(line):
                uri = match.group(1) or match.group(2)
                if uri:
                    target.append(_resolve_hls_uri(base, uri))
        elif line:
            (playlists if variant_next else media).append(_resolve_hls_uri(base, line))
            has_segments = has_segments or not variant_next
            variant_next = False
    if has_segments and "#EXT-X-ENDLIST" not in lines:
        # ffmpeg would fetch an open-ended playlist again and again, unchecked.
        raise _FetchRefused(f"open-ended HLS playlist from {_url_host(base)}")
    return base, playlists, media


def _check_hls_playlist(m3u8_url: str, auth_token: str | None) -> tuple[str, bool]:
    """Check every host an HLS playlist sends ffmpeg to, nested playlists one level deep.

    Returns the playlist URL after its redirects and whether every URL is SoundCloud's
    own: ffmpeg sends one header set to all of them. Raises ``_FetchRefused`` (foreign
    host, not a playlist, too large) or ``requests.RequestException``.
    """
    base, nested, urls = _read_hls_playlist(m3u8_url, auth_token)
    nested = list(dict.fromkeys(nested))
    if len(nested) > _MAX_NESTED_PLAYLISTS:
        raise _FetchRefused(f"{len(nested)} nested playlists")
    for nested_url in nested:
        sub_base, deeper, sub_urls = _read_hls_playlist(nested_url, auth_token)
        if deeper:
            raise _FetchRefused("playlists nested more than one level deep")
        urls += [nested_url, sub_base, *sub_urls]
    return base, all(_is_sc_first_party_url(url) for url in (base, *urls))


def _download_hls_to_temp(
    m3u8_url: str,
    auth_token: str | None,
    mime_type: str,
) -> Path | None:
    """
    Download an HLS playlist via ffmpeg and copy-mux into a single audio file.

    We use ffmpeg `-c copy` so there is NO re-encoding — the existing AAC or
    MP3 segments are just repackaged into a standard container. This keeps us
    away from any transcoding/re-encoding that could be read as content
    alteration, and preserves the exact audio bytes SC served.

    Returns the temp file path on success, or None on failure.
    """
    # Pick container by codec hint — AAC streams need .m4a + aac_adtstoasc BSF,
    # MP3 streams can stay .mp3. Default to .m4a (SC HLS is almost always AAC).
    is_mp3 = (
        "mpeg" in mime_type.lower()
        and "mp4" not in mime_type.lower()
        and "aac" not in mime_type.lower()
    )
    ext = ".mp3" if is_mp3 else ".m4a"

    # SSRF guard: m3u8 URL must already be a known SC CDN host. The signed
    # URL came from _resolve_stream_via_transcodings which fetched it from
    # SC's authenticated API — if SC ever pointed us elsewhere, we'd hand
    # the OAuth header to a stranger.
    if not _is_allowed_cdn_url(m3u8_url):
        logger.warning(
            "[SC-DL] HLS m3u8 URL rejected by CDN allowlist host=%s", _url_host(m3u8_url)
        )
        return None

    # The PATH ffmpeg can be a decode-only build without network protocols
    # (Lexicon ships one) — pick a binary that can actually fetch https.
    ffmpeg = resolve_for_protocols(_HLS_REQUIRED_PROTOCOLS)
    if not ffmpeg.available or not ffmpeg.binary:
        logger.error(
            "[SC-DL] HLS download needs an ffmpeg with network support (%s). "
            "Set 'ffmpeg_path' in Settings to a full ffmpeg build.",
            ffmpeg.reason,
        )
        return None

    # ffmpeg's protocol whitelist knows no hosts: read the playlist first and check every
    # URL in it. ffmpeg then fetches the same signed playlist again from the checked URL.
    try:
        m3u8_url, all_first_party = _check_hls_playlist(m3u8_url, auth_token)
    except _FetchRefused as exc:
        logger.warning("[SC-DL] HLS playlist refused: %s", exc)
        return None
    except requests.RequestException as exc:
        logger.error(
            "[SC-DL] HLS playlist fetch failed host=%s: %s", _url_host(m3u8_url), type(exc).__name__
        )
        return None

    with tempfile.NamedTemporaryFile(prefix="rbpro_sc_", suffix=ext, delete=False) as tf:
        out_path = Path(tf.name)

    # ``-protocol_whitelist`` is critical: without it, ffmpeg's default
    # protocol list includes ``file:`` and ``concat:``. A hostile m3u8
    # could reference local files (read leak) or chain unexpected sources.
    # We pin to TLS/TCP only — exactly enough for an https HLS stream.
    # ``-fflags +nobuffer`` keeps memory bounded on long playlists.
    cmd = [
        ffmpeg.binary,
        "-hide_banner",
        "-loglevel",
        "error",
        "-protocol_whitelist",
        _FFMPEG_PROTOCOL_WHITELIST,
        "-user_agent",
        _UA,
    ]
    # PRIVACY: ffmpeg sends one header set to the playlist and to every segment, so
    # the OAuth token rides along only when all of those URLs are SC first-party.
    # NOTE: where the token IS sent, it does land in the OS process listing
    # (ffmpeg accepts headers only as CLI args). Acceptable trade-off — a
    # local attacker who can read process args can already read the OS
    # keyring on the same machine. The alternative (Python-side segment
    # download + offline mux) doubles complexity for ~zero defensive benefit
    # on a single-user desktop app.
    if auth_token and all_first_party:
        cmd += ["-headers", f"Authorization: OAuth {auth_token}\r\n"]
    cmd += ["-i", m3u8_url, "-c", "copy"]
    # Hard cap on muxed output size — defence against a malicious playlist
    # that loops segments forever to fill the disk. ffmpeg -fs aborts cleanly
    # once the output file would exceed the byte budget.
    cmd += ["-fs", str(_MAX_DOWNLOAD_BYTES)]
    if not is_mp3:
        # AAC-in-ADTS → MP4 container requires this bitstream filter
        cmd += ["-bsf:a", "aac_adtstoasc"]
    cmd += ["-y", str(out_path)]

    try:
        logger.info("[SC-DL] HLS mux via ffmpeg → %s", out_path.name)
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=_DOWNLOAD_TIMEOUT * 2,
        )
        if result.returncode != 0:
            logger.error(
                "[SC-DL] ffmpeg failed (code %d): %s",
                result.returncode,
                _hosts_only(result.stderr or "")[:500],
            )
            out_path.unlink(missing_ok=True)
            return None

        size = out_path.stat().st_size
        if size < 1024:
            logger.error("[SC-DL] ffmpeg output too small (%d bytes) — aborting", size)
            out_path.unlink(missing_ok=True)
            return None
        # ffmpeg -fs (above) is authoritative on the byte budget — no second check.

        logger.info("[SC-DL] HLS muxed %d bytes → %s", size, out_path.name)
        return out_path

    except subprocess.TimeoutExpired:
        logger.error("[SC-DL] ffmpeg timed out after %ds", _DOWNLOAD_TIMEOUT * 2)
        out_path.unlink(missing_ok=True)
        return None
    except OSError as exc:
        logger.error("[SC-DL] ffmpeg not available or failed: %s", exc)
        out_path.unlink(missing_ok=True)
        return None


def _stream_file_to_temp(
    download_url: str,
    auth_token: str | None,
) -> Path | None:
    """
    Stream the audio file from `download_url` into a secure named temp file.

    Returns the temp file path on success.
    Returns None on any network error, allowlist rejection, or size violation.
    Partial temp files are unlinked before returning None — caller never sees
    them.
    """
    # SSRF guard: only stream from known SC CDN hosts. Belt-and-suspenders
    # vs. _resolve_official_download_url's check — direct callers in tests or
    # future code paths can't bypass it.
    if not _is_allowed_cdn_url(download_url):
        logger.warning(
            "[SC-DL] download URL rejected by CDN allowlist host=%s", _url_host(download_url)
        )
        return None

    headers: dict[str, str] = {
        "User-Agent": _UA,
    }
    # PRIVACY: only attach the OAuth token when the URL is SC-owned. Signed
    # CDN URLs (S3 / Cloudfront / Akamai) carry their own short-lived query
    # signature and have no need for our bearer token — sending it there
    # leaks the user's credential into a third-party operator's access logs
    # AND can trigger 400/403 from AWS, which rejects unknown auth schemes.
    if auth_token and _is_sc_first_party_url(download_url):
        headers["Authorization"] = f"OAuth {auth_token}"

    tmp_path: Path | None = None
    try:
        resp = requests.get(
            download_url,
            headers=headers,
            stream=True,
            timeout=_DOWNLOAD_TIMEOUT,
            allow_redirects=False,  # redirect target would re-need allowlist
        )
        resp.raise_for_status()

        # Early reject on advertised oversize — saves the whole transfer.
        content_length = resp.headers.get("Content-Length")
        if (
            content_length
            and content_length.isdigit()
            and int(content_length) > _MAX_DOWNLOAD_BYTES
        ):
            logger.warning(
                "[SC-DL] Content-Length %s exceeds limit %d — aborting download",
                content_length,
                _MAX_DOWNLOAD_BYTES,
            )
            resp.close()
            return None

        content_type = resp.headers.get("Content-Type", "")
        ext = _guess_extension(content_type, download_url)

        oversize = False
        with tempfile.NamedTemporaryFile(prefix="rbpro_sc_", suffix=ext, delete=False) as tf:
            tmp_path = Path(tf.name)
            total = 0
            for chunk in resp.iter_content(chunk_size=65_536):
                if not chunk:
                    continue
                total += len(chunk)
                # Hard cap: bail mid-stream if the upstream keeps sending.
                # Protects against malicious / corrupted upstreams that
                # omit Content-Length or lie about it.
                if total > _MAX_DOWNLOAD_BYTES:
                    oversize = True
                    break
                tf.write(chunk)
        if oversize:
            # Unlinked only after the `with` closed the handle: Windows refuses to
            # delete an open file, which left the partial (up to 1 GiB) in %TEMP%.
            logger.warning(
                "[SC-DL] Stream exceeded size limit (%d > %d) — aborting",
                total,
                _MAX_DOWNLOAD_BYTES,
            )
            resp.close()
            tmp_path.unlink(missing_ok=True)
            return None

        logger.info("[SC-DL] Streamed %d bytes to temp=%s", total, tmp_path.name)
        return tmp_path

    except requests.RequestException as exc:
        logger.error(
            "[SC-DL] Streaming failed from host=%s: %s", _url_host(download_url), type(exc).__name__
        )
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        return None


# ── Metadata + post-processing helpers ─────────────────────────────────────────


def _fetch_sc_metadata(
    sc_track_id: str,
    auth_token: str | None,
) -> dict | None:
    """Fetch SoundCloud v2 track metadata (independent of stream resolution).

    Used to populate native ID3/MP4/AIFF tags on the downloaded file.
    Tries OAuth first, then anonymous client_id — same fallback pattern as
    `_resolve_stream_via_transcodings`. Returns the raw v2 dict or None.
    """
    from .soundcloud_api import get_sc_web_client_id

    base_headers = {"User-Agent": _UA, "Accept": "application/json"}
    auth_headers = dict(base_headers)
    if auth_token:
        auth_headers["Authorization"] = f"OAuth {auth_token}"

    try:
        client_id = get_sc_web_client_id()
    except RuntimeError:
        return None

    params = {"client_id": client_id}
    attempts = ([(auth_headers, "auth")] if auth_token else []) + [(base_headers, "anon")]

    for headers, label in attempts:
        try:
            resp = _api_get(
                f"{_V2_API_BASE}/tracks/{sc_track_id}",
                headers=headers,
                params=params,
                timeout=_API_TIMEOUT,
            )
            if resp.status_code in (401, 403):
                continue
            resp.raise_for_status()
            return resp.json()
        except SoundCloudRateLimited as exc:  # tags are best effort: the file stays
            logger.warning("[SC-DL] metadata for tags skipped: %s", exc)
            return None
        except (requests.RequestException, ValueError) as exc:
            logger.debug("[SC-DL] metadata fetch failed (%s): %s", label, type(exc).__name__)
            continue
    return None


def _fetch_artwork_bytes(artwork_url: str | None) -> bytes | None:
    """Download SC cover artwork. Replaces -large with -t500x500 for higher res.

    SC's artwork_url returns 100x100 (-large.jpg) by convention. The same CDN
    serves -t500x500.jpg for the bigger version we want embedded in the file.
    Returns JPEG or PNG bytes, or None on any problem (foreign host, 404, network,
    too large, not an image): a missing cover never costs the download.
    """
    if not artwork_url:
        return None
    hi_res = artwork_url.replace("-large.", "-t500x500.")
    try:
        try:
            data, _ = _fetch_small(hi_res, _MAX_ARTWORK_BYTES)
        except _FetchRefused as exc:
            if exc.status != 404 or hi_res == artwork_url:
                raise
            data, _ = _fetch_small(artwork_url, _MAX_ARTWORK_BYTES)  # the original size
    except _FetchRefused as exc:
        logger.warning("[SC-DL] artwork skipped: %s", exc)
        return None
    except requests.RequestException as exc:
        logger.warning(
            "[SC-DL] artwork fetch failed host=%s: %s", _url_host(artwork_url), type(exc).__name__
        )
        return None
    if not data.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n")):
        logger.warning("[SC-DL] artwork skipped: neither JPEG nor PNG")
        return None
    return data


def _cover_url(sc_meta: dict, file_path: Path) -> str | None:
    """The track's artwork, else the uploader's avatar, as SoundCloud itself shows it.

    The avatar never replaces a cover the file already carries (an original upload), and
    SoundCloud's placeholder picture is no cover.
    """
    if sc_meta.get("artwork_url"):
        return sc_meta["artwork_url"]
    avatar = (sc_meta.get("user") or {}).get("avatar_url")
    if not avatar or "default_avatar" in avatar:
        return None
    from . import audio_tags

    return None if audio_tags.read_artwork(file_path) else avatar


def _recognize_download(sc_meta: dict) -> "Recognition | None":
    """Artist recognition for one download (artist hub T-29); None keeps SC's names.

    Decides the Artist/Title the file is born with and who is on it — see
    ``app/artist_store/recognizer.py``. Never raises: a recognition failure must not
    cost the download (Threat T19); the tags then say what SoundCloud says, as before.
    """
    try:
        from .artist_store import recognizer
        from .database import db

        return recognizer.recognize(sc_meta, db if getattr(db, "loaded", False) else None)
    except Exception as exc:
        logger.warning("[SC-DL] Artist recognition skipped: %s", exc)
        return None


def _apply_sc_metadata(
    file_path: Path,
    sc_meta: dict,
    sc_playlist_title: str | None,
    *,
    artist: str | None = None,
    title: str | None = None,
) -> bool:
    """Write SoundCloud track metadata (title/artist/genre/year/cover/ISRC) onto
    the downloaded audio file via mutagen. ``artist``/``title`` are the recognizer's
    names when it ran; otherwise SoundCloud's own fields decide, as they always did.

    Maps SC fields:
      title          → ID3 TIT2 / MP4 ©nam / Vorbis title
      user.username  → ID3 TPE1 / MP4 ©ART / Vorbis artist
      genre          → ID3 TCON / MP4 ©gen / Vorbis genre
      created_at     → year (YYYY only)
      permalink_url  → ID3 COMM / Vorbis comment (origin URL)
      pub_meta.isrc  → ID3 TSRC / Vorbis isrc
      artwork_url    → ID3 APIC / MP4 covr / FLAC Picture (else user.avatar_url)
      sc_playlist    → ID3 TALB / MP4 ©alb (when provided — useful for filing)

    Best-effort — never raises. Returns True on partial/full success.
    """
    from . import audio_tags

    user = sc_meta.get("user") or {}
    pub = sc_meta.get("publisher_metadata") or {}

    artist = artist or pub.get("artist") or user.get("username") or "Unknown Artist"
    title = title or pub.get("release_title") or sc_meta.get("title") or file_path.stem
    album = pub.get("album_title") or sc_playlist_title or ""

    # Year: prefer release_date, fall back to created_at. Both are ISO-8601.
    raw_date = sc_meta.get("release_date") or sc_meta.get("created_at") or ""
    year = ""
    if isinstance(raw_date, str) and len(raw_date) >= 4 and raw_date[:4].isdigit():
        year = raw_date[:4]

    updates = {
        "Title": title,
        "Artist": artist,
        "Album": album,
        "Genre": sc_meta.get("genre") or "",
        "Year": year,
        "Comment": sc_meta.get("permalink_url") or "",
    }
    isrc = pub.get("isrc")
    if isrc:
        # audio_tags.write_tags doesn't have an ISRC alias — skip silently.
        # The library already stores it in the DB; file-level ISRC is optional.
        logger.debug("[SC-DL] ISRC available but not yet wired into audio_tags: %s", isrc)

    artwork_bytes = _fetch_artwork_bytes(_cover_url(sc_meta, file_path))

    try:
        # The file is this download's own output, seconds old: a backup copy would only
        # crowd user-edit originals out of the capped tag-write backup store.
        ok = audio_tags.write_tags(file_path, updates, artwork=artwork_bytes, backup=False)
        if ok:
            logger.info(
                "[SC-DL] Tags written: %s — title=%r artist=%r genre=%r year=%s art=%s",
                file_path.name,
                title,
                artist,
                updates["Genre"],
                year,
                len(artwork_bytes) if artwork_bytes else 0,
            )
        return ok
    except Exception as exc:
        logger.warning("[SC-DL] Tag write failed for %s: %s", file_path.name, exc)
        return False


# ── Download format (setting sc_download_format) ───────────────────────────────

# Setting values. "auto" is the old name of "original" and stays valid in settings.json.
DOWNLOAD_FORMATS = ("aiff", "alac", "flac", "wav", "mp3", "original")

# Per target: extension, codec args for a 16-bit or lossy source, codec args for a deeper
# lossless source. Rules of the format converter (app/library_format_swap.py): AIFF stays
# pcm_s16le (AIFF-C 'sowt', like the library's AIFF files) unless the source has more than
# 16 bit. A lossy source has no bit depth: pinned to 16 bit, ffmpeg would otherwise write
# its float samples as 24-bit FLAC/ALAC (measured 2026-11-30).
_TARGET_ENCODE: dict[str, tuple[str, list[str], list[str]]] = {
    "aiff": (".aiff", ["-c:a", "pcm_s16le"], ["-c:a", "pcm_s24be"]),
    "wav": (".wav", ["-c:a", "pcm_s16le"], ["-c:a", "pcm_s24le"]),
    "flac": (
        ".flac",
        ["-c:a", "flac", "-sample_fmt", "s16"],
        ["-c:a", "flac", "-sample_fmt", "s32"],
    ),
    "alac": (
        ".m4a",
        ["-c:a", "alac", "-sample_fmt", "s16p"],
        ["-c:a", "alac", "-sample_fmt", "s32p"],
    ),
    "mp3": (".mp3", ["-c:a", "libmp3lame"], ["-c:a", "libmp3lame"]),
}
# A file that already is the target is never encoded again (an MP3 stays the MP3 it is).
_TARGET_SAME_EXTS = {
    "aiff": (".aiff", ".aif"),
    "wav": (".wav",),
    "flac": (".flac",),
    "mp3": (".mp3",),
}
# A 60-min set to lossless PCM can take minutes on a slow disk (plan perf budget).
_CONVERT_TIMEOUT = _DOWNLOAD_TIMEOUT * 2


def _download_target() -> str:
    """The ``sc_download_format`` setting as one of DOWNLOAD_FORMATS.

    "auto", null (a settings POST without the key) and unknown values keep the file as
    SoundCloud served it, as before the dropdown; so does any error reading the setting.
    """
    try:
        from .services import SettingsManager

        value = SettingsManager.load().get("sc_download_format")
    except Exception as exc:
        logger.warning("[SC-DL] sc_download_format unreadable, keeping the source format: %s", exc)
        return "original"
    return value if value in DOWNLOAD_FORMATS else "original"


def _is_alac(path: Path) -> bool:
    """True for an .m4a holding Apple Lossless; an HLS download is AAC."""
    import mutagen
    from mutagen.mp4 import MP4

    try:
        info = MP4(str(path)).info
    except (mutagen.MutagenError, OSError, ValueError) as exc:
        logger.debug("[SC-DL] codec probe failed for %s: %s", path.name, exc)
        return False
    # getattr: mutagen types FileType.info as None, MP4 sets an MP4Info at load.
    return str(getattr(info, "codec", "")).startswith("alac")


def _format_label(path: Path) -> str:
    """Format name for the download task card: AAC or ALAC for an .m4a, else the extension."""
    suffix = path.suffix.lower()
    if suffix in (".m4a", ".mp4"):
        return "ALAC" if _is_alac(path) else "AAC"
    if suffix == ".aif":
        return "AIFF"
    return suffix.lstrip(".").upper() or "?"


def _free_path(path: Path) -> Path:
    """``path``, or ``stem (N).ext`` when that name is taken: a convert never overwrites."""
    candidate, n = path, 1
    while candidate.exists():
        candidate = path.with_name(f"{path.stem} ({n}){path.suffix}")
        n += 1
    return candidate


def _convert_to_target_format(src_path: Path, target: str) -> Path | None:
    """Encode a fresh download into ``target`` (one of DOWNLOAD_FORMATS).

    Returns the new file (the source is deleted), ``src_path`` itself when there is
    nothing to do ("original", or the file already is that format), or None when the
    conversion failed and the source stays as it is.

    ``-map_metadata 0`` keeps the source's own tags. ``-vn`` drops its cover, which not
    every container takes as a stream; mutagen writes it back, with the tag fields the
    app reads. MP3 is CBR: 320k from a lossless source, a lossy one keeps its own rate
    (a 256k AAC never becomes 320k).
    """
    encode = _TARGET_ENCODE.get(target)
    if encode is None or src_path.suffix.lower() in _TARGET_SAME_EXTS.get(target, ()):
        return src_path
    if target == "alac" and _is_alac(src_path):
        return src_path

    from . import audio_tags
    from . import library_format_swap as converter
    from .quality_audit import origins

    ext, args_16, args_deep = encode
    try:
        if target == "mp3":
            args = [*args_16, "-b:a", f"{converter._mp3_kbps_for(src_path, 'mp3')}k"]
        else:
            depth = converter._probe_bit_depth(src_path)
            args = args_deep if depth is not None and depth > 16 else args_16
    except RuntimeError as exc:  # a lossy source whose bitrate cannot be probed
        logger.error("[SC-DL] %s conversion skipped for %s: %s", target, src_path.name, exc)
        return None

    ffmpeg = resolve_for_encoder(args[1])
    if not ffmpeg.available or not ffmpeg.binary:
        logger.error("[SC-DL] %s conversion skipped, no usable ffmpeg: %s", target, ffmpeg.reason)
        return None

    work = src_path.with_name(f"{src_path.stem}.tmp{ext}")
    cmd = [ffmpeg.binary, "-hide_banner", "-loglevel", "error", "-i", str(src_path), "-vn"]
    cmd += [*args, "-map_metadata", "0"]
    if target == "aiff":
        cmd += ["-write_id3v2", "1"]  # the source's tags into the ID3 chunk Rekordbox reads
    cmd += ["-y", str(work)]
    lossy = origins.of_file(str(src_path))  # the source is deleted below
    started = time.monotonic()
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=_CONVERT_TIMEOUT)
    except subprocess.TimeoutExpired:
        logger.error("[SC-DL] %s conversion timed out after %ds", target, _CONVERT_TIMEOUT)
        work.unlink(missing_ok=True)
        return None
    except OSError as exc:
        logger.error("[SC-DL] ffmpeg unavailable for %s conversion: %s", target, exc)
        return None
    if result.returncode != 0 or not work.is_file() or work.stat().st_size < 1024:
        logger.error(
            "[SC-DL] %s conversion failed (code=%s): %s",
            target,
            result.returncode,
            (result.stderr or "")[:300],
        )
        work.unlink(missing_ok=True)
        return None

    # ffmpeg maps tags per container (WAV only gets a RIFF INFO list mutagen and the
    # importer do not read): the source's fields and cover go on once more via mutagen.
    carried = {k: v for k, v in audio_tags.read_tags(src_path).items() if v}
    cover = audio_tags.read_artwork(src_path)
    if (carried or cover) and not audio_tags.write_tags(work, carried, artwork=cover, backup=False):
        logger.warning("[SC-DL] source tags/cover not carried into %s", work.name)
    try:
        src_path.unlink()
    except OSError as exc:
        logger.warning("[SC-DL] could not remove the pre-convert source %s: %s", src_path, exc)
    final = _free_path(src_path.with_suffix(ext))
    try:
        work.replace(final)
    except OSError as exc:  # the source may be gone already: keep the converted file
        logger.warning("[SC-DL] converted file kept as %s: %s", work.name, exc)
        final = work
    origins.record(str(final), None, lossy)  # an AIFF from an MP3 stream is not lossless
    logger.info(
        "[SC-DL] Converted to %s in %.1fs: %s (%d bytes)",
        target,
        time.monotonic() - started,
        final.name,
        final.stat().st_size,
    )
    return final


def _library_track_for(file_path: Path) -> str | None:
    """Id of the library track whose file is ``file_path``, or None."""
    try:
        from .database import db

        tracks = dict(getattr(db, "tracks", None) or {})
    except Exception as exc:  # no library loaded: nothing to match
        logger.debug("[SC-DL] library lookup skipped: %s", exc)
        return None
    target = file_path.absolute()  # MUSIC_DIR is cwd-relative; library paths are absolute
    for tid, track in tracks.items():
        path = track.get("path") if isinstance(track, dict) else None
        if path and Path(path) == target:
            return str(tid)
    return None


def _never_imported(record: dict) -> bool:
    """A finished download that never reached the library.

    'import_failed' rows, and 'analyzed' rows without a library id: what a failed import
    left behind before that status existed. In-flight rows are not: their own thread may
    still import (a restart frees a dead run's rows, download_registry.recover_interrupted).
    """
    if record.get("status") not in ("import_failed", "analyzed"):
        return False
    return not _normalize_track_id(record.get("local_track_id"))


def _import_retry_file(record: dict) -> Path | None:
    """The file of a download that never reached the library, for a retry; else None.

    The file must still be where the download put it.
    """
    if not _never_imported(record):
        return None
    raw = record.get("file_path")
    path = Path(raw) if raw else None
    return path if path is not None and path.is_file() else None


def _dedup_record(sc_track_id: str) -> dict | None:
    """The registry row that stops a new download of the track, or None: download it.

    A row stops it unless it failed, or unless the download never reached the library
    and its file is gone: nothing is left to import, and a skip would keep the track out
    of the library for good.
    """
    if not registry.is_already_downloaded(sc_track_id):
        return None
    record = registry.get_record(sc_track_id) or {}
    if _never_imported(record) and _import_retry_file(record) is None:
        logger.info(
            "[SC-DL] sc_id=%s never reached the library and its file is gone: downloading again",
            sc_track_id,
        )
        return None
    return record


# ── Downloader ─────────────────────────────────────────────────────────────────

#: At the same time, over all requests. A playlist click used to start one download and
#: one full analysis thread per track, which froze the PC from about 50 tracks on.
MAX_PARALLEL_DOWNLOADS = 3
MAX_PARALLEL_ANALYSES = 1
#: rbox holds the GIL for a whole playlist write (0.1 to 0.9 s), and any other thread gets
#: one step in between. So links start once a request has handed over all its tracks (no
#: new one for LINK_SETTLE_S), and leave a gap for other requests after each write.
LINK_SETTLE_S = 1.0
LINK_GAP_S = 0.05

# The task list goes out whole with every poll: all running tasks stay, of the finished
# ones only the newest (app/import_tracker.py keeps as many).
MAX_FINISHED_TASKS = 500
# Same set as TERMINAL_TASK_STATES in frontend/src/hooks/useTaskPolling.js.
TERMINAL_TASK_STATES = frozenset(
    {
        "Completed",
        "Failed",
        "Error",
        "Analysis Failed",
        "Import Failed",
        "Skipped",
        "Linked",
        "Duplicate",
    }
)


def _ended_at(task: dict) -> float:
    """When a finished task ended: the time of its last stage."""
    history = task.get("stage_history") or [{}]
    return float(history[-1].get("ts") or task.get("start_time") or 0.0)


class SoundCloudDownloader:
    """
    Queue-based manager for SoundCloud downloads.
    ``MAX_PARALLEL_DOWNLOADS`` downloads and ``MAX_PARALLEL_ANALYSES`` analysis + import
    jobs run at a time in daemon threads; the rest waits as "Queued" (for a download) or
    "Waiting" (downloaded, for the analysis).

    Public API:
      download_track(...)    → task_id str  (returns immediately)
      get_task_status(id)    → dict | None
      note_names(sc_id, …)   → tasks touched (user applied / undid a name correction)
      cleanup_processes()    → atexit hook (no-op — no subprocesses to kill)
    """

    def __init__(self) -> None:
        # Read without the lock (GET /api/soundcloud/tasks): this dict never changes size and
        # a task in it never changes; writers put new dicts in place under the lock.
        self.tasks: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._downloads = SlotQueue("sc-dl", MAX_PARALLEL_DOWNLOADS)
        self._analyses = SlotQueue("sc-analyze", MAX_PARALLEL_ANALYSES)
        self._links = SlotQueue("sc-link", 1)
        self._last_request = 0.0  # time.monotonic() of the last download_track call
        # Look-up, add and move of one playlist entry are one step (_auto_add_to_playlist).
        self._playlist_lock = threading.Lock()
        # sc id -> other playlist requests that met the track in flight: linked at its end.
        self._followers: dict[str, list[tuple[str, Sequence[str] | None]]] = {}

    # ── Public entry point ─────────────────────────────────────────────────────

    def download_track(
        self,
        *,
        sc_track_id: str,
        sc_permalink_url: str,
        title: str,
        artist: str,
        duration_ms: int = 0,
        downloadable: bool,
        get_token: Callable[[], str] | None = None,
        sc_playlist_title: str | None = None,
        on_complete: Callable | None = None,
        sc_order: Sequence[str] | None = None,
        library: "LibraryIndex | None" = None,
    ) -> str:
        """
        Queue a track for download. Returns a task_id immediately.

        Legal compliance gate:
          - downloadable must be True (set by the creator on SoundCloud).
            Non-downloadable tracks are rejected without making any network request.

        Deduplication gate:
          - Checks registry by sc_track_id before starting.
          - After download, checks SHA-256 hash against registry.

        Args:
          sc_track_id       : SoundCloud numeric track ID (as string)
          sc_permalink_url  : SC track URL (registry row + the task's `url`)
          title, artist     : Track metadata for file naming + registry
          duration_ms       : Track duration in ms (from SC API)
          downloadable      : Must be True — from SC API 'downloadable' field
          get_token         : Gives the OAuth access token. Called when the job starts, not
                              when it is queued: a token lives about an hour, a playlist
                              can wait longer. None = no login, anonymous access
          sc_playlist_title : Optional source playlist name for auto-sort
          on_complete       : Optional callback(task_id: str, success: bool, file_path: Path | None)
          sc_order          : The playlist request's track ids in SoundCloud's order: the
                              track takes its place in SC_<title>. None = a single track,
                              which goes before the waiting tracks of a playlist.
          library           : Strict lookup; a hit is linked instead of downloaded
        """
        self._last_request = time.monotonic()
        task_id = self._new_task_id(sc_track_id)

        # Note: `downloadable` is kept as a signal (preferred path: original
        # uploaded file via /tracks/{id}/download), but no longer a hard gate.
        # When the creator hasn't enabled the download button, we fall back to
        # the same signed streams the SoundCloud web player uses for this user.
        # Legal boundaries live in _resolve_stream_via_transcodings (see module
        # docstring): snipped previews, 401/403, and unavailable tracks are
        # skipped there.

        # ── Gate: Deduplication — skip download but STILL link to playlist ────
        existing = _dedup_record(sc_track_id)
        if existing is not None:
            # A request by track id alone brings no link; the registry kept the first one.
            task_url = sc_permalink_url or existing.get("sc_permalink_url") or ""
            retry_file = _import_retry_file(existing)
            if retry_file is not None:
                return self._retry_import(
                    task_id,
                    sc_track_id=sc_track_id,
                    url=task_url,
                    title=title,
                    artist=artist,
                    file_path=retry_file,
                    sc_playlist_title=sc_playlist_title,
                    on_complete=on_complete,
                    sc_order=sc_order,
                )
            in_flight = existing.get("status") in registry.IN_FLIGHT
            if in_flight and sc_playlist_title:
                # Its own job links it only into the playlist it was started for.
                with self._lock:
                    waiting = self._followers.setdefault(str(sc_track_id), [])
                    if all(title_ != sc_playlist_title for title_, _ in waiting):
                        waiting.append((sc_playlist_title, sc_order))
                # Finished meanwhile: that job may have looked before the line above.
                existing = registry.get_record(sc_track_id) or existing
                in_flight = existing.get("status") in registry.IN_FLIGHT
            logger.info(
                "[SC-DL] Skipped download sc_id=%s '%s' — already in registry. "
                "Linking to playlist if applicable.",
                sc_track_id,
                title,
            )
            raw_id = existing.get("local_track_id")
            local_track_id = _normalize_track_id(raw_id)
            # Self-heal: if registry held a Tuple-string blob, persist the cleaned ID
            if local_track_id and raw_id and str(raw_id) != local_track_id:
                try:
                    registry.update_analysis(
                        sc_track_id=str(sc_track_id),
                        bpm=existing.get("bpm"),
                        key_str=existing.get("key_str"),
                        confidence=existing.get("confidence"),
                        local_track_id=local_track_id,
                    )
                    logger.info(
                        "[SC-DL] Registry self-heal sc_id=%s: %r → %s",
                        sc_track_id,
                        str(raw_id)[:40],
                        local_track_id,
                    )
                except Exception as exc:
                    logger.debug("[SC-DL] registry self-heal skipped: %s", exc)
            links = bool(sc_playlist_title and local_track_id)
            self._set_task(
                task_id,
                {
                    "id": task_id,
                    "sc_track_id": sc_track_id,
                    "url": task_url,
                    "title": title,
                    "artist": artist,
                    "playlist_title": sc_playlist_title or "",
                    "status": "Queued" if links else "Skipped",
                    "progress": 0 if links else 100,
                    "duplicate": True,
                    "already_running": in_flight,
                    "note": "Läuft bereits, kein zweiter Download" if in_flight else None,
                    "error": None,
                    "start_time": time.time(),
                    "stage_history": [
                        {"stage": "Queued" if links else "Skipped", "ts": time.time()}
                    ],
                    "local_track_id": local_track_id,
                    "bpm": existing.get("bpm"),
                    "key": existing.get("key_str"),
                    "file_path": existing.get("file_path"),
                },
            )
            if sc_playlist_title and local_track_id:
                self._queue_link(task_id, str(local_track_id), sc_playlist_title, sc_order)
            if on_complete:
                on_complete(task_id, True, None)
            return task_id

        # ── Gate: Library — link a good local file instead of downloading it ──
        if library is not None and not downloadable:
            hit = library.find(title=title, artist=artist, duration_ms=duration_ms)
            if hit is not None:
                return self._link_library_track(
                    task_id,
                    hit,
                    sc_track_id=sc_track_id,
                    url=sc_permalink_url,
                    title=title,
                    artist=artist,
                    duration_ms=duration_ms,
                    sc_playlist_title=sc_playlist_title,
                    sc_order=sc_order,
                    on_complete=on_complete,
                )

        # Register as 'downloading' immediately to block parallel duplicates
        registry.register_download(
            sc_track_id=sc_track_id,
            title=title,
            artist=artist,
            duration_ms=duration_ms,
            sc_permalink_url=sc_permalink_url,
            sc_playlist_title=sc_playlist_title,
            status="downloading",
        )

        self._set_task(
            task_id,
            {
                "id": task_id,
                "sc_track_id": sc_track_id,
                "url": sc_permalink_url or "",
                "title": title,
                "artist": artist,
                "playlist_title": sc_playlist_title or "",
                "status": "Queued",
                "progress": 0,
                "error": None,
                "start_time": time.time(),
                "stage_history": [{"stage": "Queued", "ts": time.time()}],
                "local_track_id": None,
                "bpm": None,
                "key": None,
                "file_path": None,
            },
        )

        def _run() -> None:
            # The card's clock and the "abandoned task" check count work, not waiting.
            self._update_task(task_id, start_time=time.time())
            try:
                auth_token = get_token() if get_token else None
            except Exception as exc:
                from .soundcloud_api import AuthExpiredError

                # Never on without it: the file would be the stream instead of the
                # original, and count as downloaded.
                logger.warning(
                    "[SC-DL] No token for sc_id=%s, not downloaded: %s",
                    sc_track_id,
                    type(exc).__name__,
                )
                err = (
                    "SoundCloud-Anmeldung abgelaufen. Bitte neu anmelden und erneut laden."
                    if isinstance(exc, AuthExpiredError)
                    else "SoundCloud-Anmeldung konnte nicht erneuert werden. Später erneut laden."
                )
                registry.mark_failed(sc_track_id, err)
                self._update_task(task_id, status="Failed", error=err)
                if on_complete:
                    on_complete(task_id, False, None)
                return
            try:
                self._do_download(
                    task_id=task_id,
                    sc_track_id=sc_track_id,
                    sc_permalink_url=sc_permalink_url,
                    title=title,
                    artist=artist,
                    duration_ms=duration_ms,
                    downloadable=downloadable,
                    auth_token=auth_token,
                    sc_playlist_title=sc_playlist_title,
                    on_complete=on_complete,
                    sc_order=sc_order,
                )
            except Exception as exc:
                logger.error(
                    "[SC-DL] Unhandled error in download thread (task=%s): %s",
                    task_id,
                    exc,
                    exc_info=True,
                )
                self._update_task(task_id, status="Error", error=str(exc))
                registry.mark_failed(sc_track_id, str(exc))
                if on_complete:
                    on_complete(task_id, False, None)

        self._downloads.submit(_run, first=sc_order is None)
        return task_id

    def _new_task_id(self, sc_track_id: str) -> str:
        """A second click within the same second must not overwrite the running card."""
        base = f"sc_{sc_track_id}_{int(time.time())}"
        with self._lock:
            task_id, n = base, 2
            while task_id in self.tasks:
                task_id = f"{base}_{n}"
                n += 1
            return task_id

    def _link_library_track(
        self,
        task_id: str,
        hit: "LibraryHit",
        *,
        sc_track_id: str,
        url: str,
        title: str,
        artist: str,
        duration_ms: int,
        sc_playlist_title: str | None,
        sc_order: Sequence[str] | None,
        on_complete: Callable | None,
    ) -> str:
        """Use the library's own file: registry row + SC_<title> entry, no download."""
        logger.info(
            "[SC-DL] sc_id=%s '%s' is in the library as %s (%s, %d kbps): linked, not downloaded",
            sc_track_id,
            title,
            hit.track_id,
            hit.path.suffix.lstrip("."),
            hit.bitrate,
        )
        registry.register_download(
            sc_track_id=sc_track_id,
            title=title,
            artist=artist,
            duration_ms=duration_ms,
            sc_permalink_url=url,
            sc_playlist_title=sc_playlist_title,
            file_path=hit.path,
            file_format=hit.path.suffix.lower().lstrip("."),
            status="downloaded",
        )
        registry.update_analysis(
            sc_track_id=sc_track_id, bpm=hit.bpm, key_str=hit.key, local_track_id=hit.track_id
        )
        now = time.time()
        status = "Queued" if sc_playlist_title else "Skipped"
        self._set_task(
            task_id,
            {
                "id": task_id,
                "sc_track_id": sc_track_id,
                "url": url or "",
                "title": title,
                "artist": artist,
                "playlist_title": sc_playlist_title or "",
                "status": status,
                "progress": 0 if sc_playlist_title else 100,
                "duplicate": True,
                "library_match": True,
                "note": "Schon in der Library, nicht geladen",
                "error": None,
                "start_time": now,
                "stage_history": [{"stage": status, "ts": now}],
                "local_track_id": hit.track_id,
                "bpm": hit.bpm,
                "key": hit.key,
                "file_path": str(hit.path),
            },
        )
        if sc_playlist_title:
            self._queue_link(task_id, hit.track_id, sc_playlist_title, sc_order)
        if on_complete:
            on_complete(task_id, True, None)
        return task_id

    def _queue_link(
        self,
        task_id: str,
        local_track_id: str,
        sc_playlist_title: str,
        sc_order: Sequence[str] | None,
    ) -> None:
        """Put a track that needs no download into SC_<title>, in the background.

        Done inside the request, 60 of them came near or passed the UI's 10 s request
        timeout and stopped the whole backend meanwhile.
        """

        def _link() -> None:
            time.sleep(LINK_GAP_S)
            while time.monotonic() - self._last_request < LINK_SETTLE_S:
                time.sleep(LINK_GAP_S)
            self._update_task(task_id, status="Sorting", progress=98)
            try:
                linked = self._auto_add_to_playlist(local_track_id, sc_playlist_title, sc_order)
            except BaseException as exc:  # an rbox (pyo3) panic is no Exception
                logger.error(
                    "[SC-DL] Linking track %s into 'SC_%s' failed: %s",
                    local_track_id,
                    sc_playlist_title,
                    exc,
                    exc_info=True,
                )
                linked = False
            if linked:
                self._update_task(task_id, status="Linked", progress=100)
                return
            self._update_task(
                task_id,
                status="Skipped",
                progress=100,
                note=f"Nicht in die Playlist 'SC_{sc_playlist_title}' eingetragen",
            )

        self._links.submit(_link)

    # ── Core download logic ────────────────────────────────────────────────────

    def _do_download(
        self,
        *,
        task_id: str,
        sc_track_id: str,
        sc_permalink_url: str,
        title: str,
        artist: str,
        duration_ms: int,
        downloadable: bool,
        auth_token: str | None,
        sc_playlist_title: str | None,
        on_complete: Callable | None,
        sc_order: Sequence[str] | None = None,
    ) -> None:
        """Full download + hash + registry pipeline. Runs in a background thread."""

        tmp_path: Path | None = None

        try:
            # Step 1 — Resolve a usable source URL.
            # Two-stage fallback:
            #   (a) Official /download endpoint if the creator enabled it.
            #   (b) v2 transcodings[] (same streams the web player plays).
            self._update_task(task_id, status="Resolving", progress=5)
            logger.info(
                "[SC-DL] Starting: sc_id=%s title='%s' downloadable=%s",
                sc_track_id,
                title,
                downloadable,
            )

            source: dict | None = None
            if downloadable:
                official_url = _resolve_official_download_url(sc_track_id, auth_token)
                if official_url:
                    source = {
                        "url": official_url,
                        "protocol": "progressive",
                        "mime_type": "",
                        "quality": "original",
                    }
                else:
                    logger.info(
                        "[SC-DL] Official /download endpoint failed for sc_id=%s; "
                        "falling back to transcodings[]",
                        sc_track_id,
                    )

            if source is None:
                try:
                    source = _resolve_stream_via_transcodings(sc_track_id, auth_token)
                except StreamUnavailable as exc:
                    err = str(exc)
                    self._update_task(task_id, status="Failed", error=err)
                    registry.mark_failed(sc_track_id, err)
                    if on_complete:
                        on_complete(task_id, False, None)
                    return

            # Step 2 — Download by protocol ────────────────────────────────────
            self._update_task(task_id, status="Downloading", progress=15)
            protocol = source.get("protocol")

            if protocol == "hls":
                tmp_path = _download_hls_to_temp(
                    source["url"],
                    auth_token,
                    source.get("mime_type", ""),
                )
            else:
                # progressive — including the official /download redirect
                tmp_path = _stream_file_to_temp(source["url"], auth_token)

            if not tmp_path:
                err = "Datei-Download fehlgeschlagen (Netzwerkfehler oder ffmpeg-Problem)."
                self._update_task(task_id, status="Failed", error=err)
                registry.mark_failed(sc_track_id, err)
                if on_complete:
                    on_complete(task_id, False, None)
                return

            self._update_task(task_id, status="Processing", progress=80)

            # Step 3 — Move to organized final location ────────────────────────
            ext = tmp_path.suffix.lower() or ".mp3"
            final_path = _build_save_path(artist, title, ext)
            shutil.move(str(tmp_path), str(final_path))
            tmp_path = None  # moved, no longer needs cleanup
            logger.info("[SC-DL] Saved: %s", final_path)

            # Step 3a — Download format (sc_download_format, AIFF by default) ──
            # The source codec is whatever SC served (MP3/AAC/WAV/FLAC). A lossless
            # target re-wraps it without further loss but cannot add quality: a lossy
            # stream stays lossy inside. Hash + tags go onto the converted file.
            target = _download_target()
            source_format = _format_label(final_path)
            logger.info("[SC-DL] format-policy=%s source=%s", target, ext.lstrip("."))
            if target != "original":
                self._update_task(task_id, status="Converting", progress=82)
                converted = _convert_to_target_format(final_path, target)
                if converted is None:
                    logger.warning(
                        "[SC-DL] %s conversion failed, keeping source format: %s",
                        target,
                        final_path.name,
                    )
                else:
                    final_path = converted
                    ext = final_path.suffix.lower()
            self._update_task(
                task_id,
                format_target=target,
                format_source=source_format,
                format_result=_format_label(final_path),
            )

            # Step 3b — Write SC metadata + cover art onto the file ────────────
            self._update_task(task_id, status="Tagging", progress=84)
            recognition = self._tag_download(
                task_id, final_path, sc_track_id, auth_token, sc_playlist_title
            )
            if recognition is not None:
                # The registry row keeps the names the file carries.
                artist, title = recognition.artist, recognition.title or title

            file_size = final_path.stat().st_size
            logger.info("[SC-DL] Final size: %d bytes (%s)", file_size, final_path.name)

            # Step 4 — SHA-256: content-based duplicate check ──────────────────
            self._update_task(task_id, status="Hashing", progress=88)
            sha256 = registry.compute_sha256(final_path)

            if sha256:
                existing = registry.find_by_hash(sha256)
                if existing and existing["sc_track_id"] != sc_track_id:
                    # Same content under a different SC ID — remove the duplicate
                    logger.warning(
                        "[SC-DL] Content duplicate: sc_id=%s matches existing sc_id=%s. "
                        "Removing duplicate file.",
                        sc_track_id,
                        existing["sc_track_id"],
                    )
                    final_path.unlink(missing_ok=True)
                    registry.mark_failed(
                        sc_track_id, f"Duplicate content (matches sc_id={existing['sc_track_id']})"
                    )
                    self._update_task(
                        task_id,
                        status="Duplicate",
                        progress=100,
                        error=(
                            f"Dieser Track ist bereits vorhanden als "
                            f"'{existing.get('title', '?')}' von '{existing.get('artist', '?')}'."
                        ),
                    )
                    if on_complete:
                        on_complete(task_id, False, None)
                    return

            # Step 5 — Register as downloaded ──────────────────────────────────
            registry.register_download(
                sc_track_id=sc_track_id,
                title=title,
                artist=artist,
                duration_ms=duration_ms,
                sc_permalink_url=sc_permalink_url,
                sc_playlist_title=sc_playlist_title,
                file_path=final_path,
                file_format=ext.lstrip("."),
                file_size_bytes=file_size,
                sha256_hash=sha256,
                status="downloaded",
            )
            if recognition is not None:
                # The upsert never touches names: the row `download()` inserted still
                # holds SoundCloud's. History search + the duplicate notice read these.
                registry.set_names(sc_track_id, title=title, artist=artist)

            self._update_task(task_id, status="Downloaded", progress=85)
            logger.info("[SC-DL] Downloaded: '%s' → %s", title, final_path)

            if on_complete:
                on_complete(task_id, True, final_path)

            # Step 6 — Trigger background analysis (must not raise) ────────────
            self._trigger_analysis_async(
                sc_track_id, final_path, sc_playlist_title, task_id=task_id, sc_order=sc_order
            )

        except Exception as exc:
            logger.error(
                "[SC-DL] Unexpected error in _do_download (sc_id=%s): %s",
                sc_track_id,
                exc,
                exc_info=True,
            )
            # Clean up temp file if the move hadn't happened yet
            if tmp_path and tmp_path.exists():
                with contextlib.suppress(OSError):
                    tmp_path.unlink()
            if isinstance(exc, SoundCloudRateLimited):
                err = f"SoundCloud drosselt gerade ({exc}) — später erneut versuchen."
            else:
                err = f"Interner Fehler: {exc}"
            self._update_task(task_id, status="Error", error=err)
            registry.mark_failed(sc_track_id, err)
            if on_complete:
                on_complete(task_id, False, None)

    def _tag_download(
        self,
        task_id: str,
        final_path: Path,
        sc_track_id: str,
        auth_token: str | None,
        sc_playlist_title: str | None,
    ) -> "Recognition | None":
        """Step 3b — SoundCloud's metadata + cover onto the file, under recognized names.

        Without this the file keeps whatever (often bare) tags the uploader set and
        ImportManager falls back to filename parsing; with it, USB exports build a clean
        Artist/Album tree and ID3 readers show full metadata. The recognizer decides the
        Artist/Title first (artist hub T-29) and the task carries its answer for the
        Download Manager. Returns it — None when SoundCloud sent no metadata or the
        recognizer failed, and the tags then say what SoundCloud says.
        """
        sc_meta = _fetch_sc_metadata(sc_track_id, auth_token) or {}
        if not sc_meta:
            logger.info("[SC-DL] No v2 metadata for tag-writing on sc_id=%s", sc_track_id)
            return None
        recognition = _recognize_download(sc_meta)
        if recognition is not None:
            fields = {"artist": recognition.artist, "recognition": recognition.as_dict()}
            if recognition.title:
                fields["title"] = recognition.title
            self._update_task(task_id, **fields)
        try:
            _apply_sc_metadata(
                final_path,
                sc_meta,
                sc_playlist_title,
                artist=recognition.artist if recognition else None,
                title=recognition.title if recognition else None,
            )
        except Exception as exc:
            logger.warning("[SC-DL] Tag application failed for %s: %s", final_path.name, exc)
        return recognition

    # ── Post-download pipeline ─────────────────────────────────────────────────

    def _trigger_analysis_async(
        self,
        sc_track_id: str,
        file_path: Path,
        sc_playlist_title: str | None,
        task_id: str | None = None,
        sc_order: Sequence[str] | None = None,
    ) -> None:
        """
        Queue BPM/key analysis and auto-import ("Waiting" until a slot is free).
        Errors here must NOT bubble up — the download itself already succeeded.
        """

        def _analyze() -> None:
            local_track_id: str | None = None
            try:
                if task_id and (self.get_task_status(task_id) or {}).get("import_retry"):
                    # A retry card only: the download set these itself. Without a
                    # format_source/-target, nothing says what SoundCloud had served.
                    label = _format_label(file_path)
                    self._update_task(task_id, format_result=None if label == "?" else label)
                # Mark as analyzing in registry
                registry.register_download(
                    sc_track_id=sc_track_id,
                    title="",
                    artist="",
                    status="analyzing",
                )
                if task_id:
                    self._update_task(task_id, status="Analyzing", progress=90)

                from .analysis_engine import run_full_analysis
                from .services import SettingsManager

                depth = SettingsManager.analysis_depth()
                logger.info(
                    "[SC-DL] Analyzing (full pipeline, depth=%s): %s", depth, file_path.name
                )
                result = run_full_analysis(str(file_path), depth=depth)
                bpm = result.get("bpm")
                key = result.get("key")
                conf = result.get("key_confidence", result.get("confidence"))

                # Auto-import into library — pass full analysis result so the
                # importer can persist beatgrid + cues + waveform without
                # re-running analysis.
                if task_id:
                    self._update_task(
                        task_id,
                        status="Importing",
                        progress=93,
                        bpm=bpm,
                        key=key,
                        file_path=str(file_path),
                    )
                local_track_id, import_error = self._auto_import(file_path, analysis_result=result)
                if task_id and local_track_id:
                    self._update_task(task_id, local_track_id=local_track_id)

                # Write companion ANLZ binary files (DAT/EXT/2EX) so CDJs get
                # beatgrid + cues + colored waveforms when this track lands on
                # a USB stick.
                try:
                    self._write_companion_anlz(file_path, result)
                except Exception as exc:
                    logger.warning("[SC-DL] ANLZ generation failed for %s: %s", file_path.name, exc)

                registry.update_analysis(
                    sc_track_id=sc_track_id,
                    bpm=bpm,
                    key_str=key,
                    confidence=conf,
                    local_track_id=local_track_id,
                )
                logger.info(
                    "[SC-DL] Analysis done: sc_id=%s bpm=%.1f key=%s local_id=%s",
                    sc_track_id,
                    bpm or 0,
                    key or "?",
                    local_track_id,
                )

                if not local_track_id:
                    # On disk but not in the library (Rekordbox holding master.db, say).
                    # Not "Completed": the next download request imports this file.
                    self._mark_import_failed(
                        task_id, sc_track_id, f"Library-Import fehlgeschlagen: {import_error}"
                    )
                    return

                # Auto-sort into SC playlist after import
                if sc_playlist_title:
                    if task_id:
                        self._update_task(task_id, status="Sorting", progress=98)
                    self._auto_add_to_playlist(local_track_id, sc_playlist_title, sc_order)
                with self._lock:
                    followers = self._followers.pop(str(sc_track_id), [])
                for other_title, other_order in followers:
                    self._auto_add_to_playlist(local_track_id, other_title, other_order)

                if task_id:
                    self._update_task(task_id, status="Completed", progress=100)

            except BaseException as exc:  # an rbox (pyo3) panic is no Exception
                logger.error(
                    "[SC-DL] Background analysis failed for sc_id=%s: %s",
                    sc_track_id,
                    exc,
                    exc_info=True,
                )
                if not local_track_id:
                    # Left at 'analyzing', every later request was skipped as a duplicate.
                    # Before the task status: whoever sees "Analysis Failed" may retry at once.
                    self._mark_import_failed(None, sc_track_id, f"Analyse fehlgeschlagen: {exc}")
                if task_id:
                    self._update_task(
                        task_id, status="Analysis Failed", progress=100, error=str(exc)
                    )

        if task_id:
            self._update_task(task_id, status="Waiting", progress=88)
        self._analyses.submit(_analyze)

    def _mark_import_failed(self, task_id: str | None, sc_track_id: str, reason: str) -> None:
        """Registry 'import_failed' (the dedup gate retries it) + a truthful task status."""
        message = f"{reason[:300]} — Datei liegt bereit, erneuter Download importiert sie."
        registry.register_download(
            sc_track_id=sc_track_id,
            title="",
            artist="",
            status="import_failed",
            error_message=message,
        )
        if task_id:
            self._update_task(task_id, status="Import Failed", progress=100, error=message)

    def _retry_import(
        self,
        task_id: str,
        *,
        sc_track_id: str,
        url: str,
        title: str,
        artist: str,
        file_path: Path,
        sc_playlist_title: str | None,
        on_complete: Callable | None,
        sc_order: Sequence[str] | None = None,
    ) -> str:
        """Analyse + import a file whose earlier import failed; nothing is downloaded."""
        logger.info("[SC-DL] Import retry sc_id=%s from %s", sc_track_id, file_path.name)
        # Before the job is queued: a second request meanwhile sees 'analyzing' and skips.
        registry.register_download(sc_track_id=sc_track_id, title="", artist="", status="analyzing")
        now = time.time()
        self._set_task(
            task_id,
            {
                "id": task_id,
                "sc_track_id": sc_track_id,
                "url": url,
                "title": title,
                "artist": artist,
                "playlist_title": sc_playlist_title or "",
                "status": "Waiting",
                "progress": 88,
                "error": None,
                "start_time": now,
                "stage_history": [{"stage": "Waiting", "ts": now}],
                "import_retry": True,
                "local_track_id": None,
                "bpm": None,
                "key": None,
                "file_path": str(file_path),
            },
        )
        if on_complete:
            on_complete(task_id, True, None)  # no new file, as for a dedup skip
        self._trigger_analysis_async(
            sc_track_id, file_path, sc_playlist_title, task_id=task_id, sc_order=sc_order
        )
        return task_id

    def _auto_import(
        self, file_path: Path, analysis_result: dict | None = None
    ) -> tuple[str | None, str | None]:
        """
        Import the downloaded track into the library.
        Returns ``(track_id, None)``, or ``(None, reason)`` when the import failed.
        Passes full analysis result (if any) so the importer skips re-analysis.
        """
        try:
            from .services import ImportManager

            result = ImportManager.process_import(file_path, analysis_result=analysis_result)
            # process_import returns (tid, analysis) tuple — unpack
            if isinstance(result, tuple) and len(result) >= 1:
                track_id = result[0]
            else:
                track_id = result
            if track_id:
                logger.info("[SC-DL] Imported into library: track_id=%s", track_id)
                return str(track_id), None
            logger.warning("[SC-DL] Import returned no track_id for %s", file_path)
            return None, "keine Track-ID vom Import"
        except Exception as exc:
            logger.error("[SC-DL] Auto-import failed for %s: %s", file_path, exc)
            known = _library_track_for(file_path)
            if known:
                # An earlier attempt got the row in and failed after it ("already exists").
                logger.info("[SC-DL] %s is in the library already as %s", file_path.name, known)
                return known, None
            return None, str(exc) or type(exc).__name__

    def _write_companion_anlz(self, file_path: Path, result: dict) -> None:
        """Write DAT/EXT/2EX into the LMS ANLZ cache (never next to the audio file).

        See app/anlz_sidecar.py for the layout. In live mode the import already put
        the trio into Rekordbox's share; this copy is the USB export's fallback when
        that attach failed.
        """
        from .anlz_sidecar import write_companion_anlz as _write

        target = _write(file_path, result)
        if target:
            logger.info("[SC-DL] ANLZ written → %s", target)

    def _auto_add_to_playlist(
        self,
        local_track_id: str,
        sc_playlist_title: str,
        sc_order: Sequence[str] | None = None,
    ) -> bool:
        """
        Add the imported track to the matching local SC_ playlist, at its SoundCloud place
        when ``sc_order`` names the playlist's order. A track already in there stays put.
        Creates the playlist if it doesn't exist (via SoundCloudSyncEngine).
        False when the track is not in it afterwards.
        """
        with self._playlist_lock:
            return self._add_and_place(local_track_id, sc_playlist_title, sc_order)

    def _add_and_place(
        self, local_track_id: str, sc_playlist_title: str, sc_order: Sequence[str] | None
    ) -> bool:
        try:
            from .database import db
            from .soundcloud_api import SoundCloudSyncEngine

            engine = SoundCloudSyncEngine(db)
            pid = engine.find_or_create_playlist(sc_playlist_title)
            if not pid:
                logger.warning("[SC-DL] Could not find/create playlist for '%s'", sc_playlist_title)
                return False

            # A re-run of a playlist download links every already-downloaded track
            # again; live mode's add never checks membership, so it stacked copies.
            present = {
                str(t.get("ID", t.get("id", ""))) for t in (db.get_playlist_tracks(pid) or [])
            }
            if str(local_track_id) in present:
                logger.info(
                    "[SC-DL] Track %s already in 'SC_%s' (pid=%s)",
                    local_track_id,
                    sc_playlist_title,
                    pid,
                )
                return True

            add_fn = (
                db.add_track_to_playlist
                if hasattr(db, "add_track_to_playlist")
                else (db.active_db.add_track_to_playlist if hasattr(db, "active_db") else None)
            )
            if add_fn:
                if not add_fn(pid, local_track_id):
                    logger.warning("[SC-DL] Track %s not added to pid=%s", local_track_id, pid)
                    return False
                logger.info(
                    "[SC-DL] Auto-sorted track %s into 'SC_%s' (pid=%s)",
                    local_track_id,
                    sc_playlist_title,
                    pid,
                )
                if sc_order:
                    self._place_in_order(db, pid, str(local_track_id), sc_order)
                return True
            logger.warning("[SC-DL] DB has no add_track_to_playlist method.")

        except Exception as exc:
            logger.error(
                "[SC-DL] auto_add_to_playlist failed (playlist='%s'): %s",
                sc_playlist_title,
                exc,
            )
        return False

    def _place_in_order(
        self, db: Any, pid: str, local_track_id: str, sc_order: Sequence[str]
    ) -> None:
        """Move a just added track behind its nearest SoundCloud predecessor in the list.

        Downloads finish in any order. Only the new entry moves, so what the user put into
        the list, or moved there, keeps its order. Without a predecessor it goes before
        its nearest successor, and without that it stays at the end.
        """
        imported = registry.local_track_ids(sc_order)
        rank: dict[str, int] = {}
        for pos, sc_id in enumerate(sc_order):
            if sc_id in imported:
                rank.setdefault(imported[sc_id], pos)
        mine = rank.get(local_track_id)
        if mine is None or not hasattr(db, "reorder_playlist_track"):
            return
        others = [t for t in map(str, db.get_playlist_track_ids(pid)) if t != local_track_id]
        placed = [(rank[t], index) for index, t in enumerate(others) if t in rank]
        before = [entry for entry in placed if entry[0] < mine]
        after = [entry for entry in placed if entry[0] > mine]
        if before:
            target = max(before)[1] + 1
        elif after:
            target = min(after)[1]
        else:
            return
        if target < len(others) and not db.reorder_playlist_track(pid, local_track_id, target):
            logger.warning(
                "[SC-DL] Track %s stays at the end of playlist %s: move failed", local_track_id, pid
            )

    # ── State helpers ──────────────────────────────────────────────────────────

    def _set_task(self, task_id: str, data: dict) -> None:
        with self._lock:
            self.tasks = {**self.tasks, task_id: data}
            if data.get("status") in TERMINAL_TASK_STATES:
                self._drop_old_finished(task_id)

    def _update_task(self, task_id: str, **kwargs) -> None:
        with self._lock:
            cur = self.tasks.get(task_id)
            if cur is None:
                return
            task = {**cur, **kwargs}
            # Capture stage transitions in history for UI timeline
            if "status" in kwargs:
                new_stage = kwargs["status"]
                history = cur.get("stage_history", [])
                if not history or history[-1].get("stage") != new_stage:
                    task["stage_history"] = [*history, {"stage": new_stage, "ts": time.time()}]
            self.tasks[task_id] = task
            if kwargs.get("status") in TERMINAL_TASK_STATES:
                self._drop_old_finished(task_id)

    def _drop_old_finished(self, just_ended: str) -> None:
        """Keep the newest ``MAX_FINISHED_TASKS`` finished tasks. The caller holds the lock.

        ``just_ended`` always stays, also when the clock was set back: the page has to see
        every task once as finished.
        """
        finished = [
            task_id
            for task_id, task in self.tasks.items()
            if task_id != just_ended and task.get("status") in TERMINAL_TASK_STATES
        ]
        excess = len(finished) + 1 - MAX_FINISHED_TASKS
        if excess <= 0:
            return
        finished.sort(key=lambda task_id: _ended_at(self.tasks[task_id]))
        dropped = set(finished[:excess])
        self.tasks = {k: v for k, v in self.tasks.items() if k not in dropped}

    def get_task_status(self, task_id: str) -> dict | None:
        with self._lock:
            return self.tasks.get(task_id)

    def note_names(self, sc_track_id: str, *, artist: str, title: str) -> int:
        """Every task of one SoundCloud track shows the names the track carries now.

        Called after the user applied a recognizer suggestion or undid one (artist hub
        T-31); ``recognition.applied`` tells the Download Manager which names won. The
        task and its recognition dict are replaced, not mutated: ``GET /api/soundcloud/tasks``
        serialises these dicts outside the lock. Returns the number of tasks touched.
        """
        sc_id = str(sc_track_id)
        touched = 0
        with self._lock:
            for task_id, cur in list(self.tasks.items()):
                if str(cur.get("sc_track_id")) != sc_id:
                    continue
                task = {**cur, "artist": artist, "title": title}
                recognition = cur.get("recognition")
                if isinstance(recognition, dict):
                    task["recognition"] = {
                        **recognition,
                        "applied": {"artist": artist, "title": title},
                    }
                self.tasks[task_id] = task
                touched += 1
        return touched

    def cleanup_processes(self) -> None:
        """No-op: kept for API compatibility. No subprocesses used."""
        logger.debug("[SC-DL] cleanup_processes called (no-op — HTTP-based downloader)")


# Module-level singleton used by main.py
sc_downloader = SoundCloudDownloader()
