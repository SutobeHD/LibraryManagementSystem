"""external_track_match — shared title/version parsing + fuzzy-match + fingerprint.

Single home for the track-identity primitives four sister docs depend on
(remix-detector, extended-remix-finder, quality-upgrade-finder,
underground-mainstream). M1 lifts the SoundCloud sync engine's title normaliser +
fuzzy matcher to module-level pure functions and adds the version-tag parser +
fingerprint/adapter surface the sisters consume.

Pure, no DB/network/async at module level; stdlib imports only at module level —
numpy is imported on first :class:`LocalTrackIndex` use (``app.main`` imports the SC
engine, and with it this module, at sidecar boot). The only module state is
``ADAPTER_REGISTRY`` (tests reset it via an autouse fixture). ``master.db`` writers,
``_db_write_lock``, and ``rbox``/``pyrekordbox`` are deliberately NOT imported —
enforced by ``test_module_has_no_db_writer_imports``.

Matching: :func:`fuzzy_match_with_score` is the brute-force reference (one
``SequenceMatcher`` per candidate); :class:`LocalTrackIndex` answers the same question
for many queries against one library snapshot, identical results, far fewer ratio calls.
The SoundCloud sync engine delegates to both (T-10).

Scope note: M1 ships the parsing/matching core + a PATH-detect fingerprint shell
(no ``fpcalc`` binary bundled — degrades to unavailable). Real source adapters
(Discogs/Beatport) are M2/M3; the ``SourcePlugin`` Protocol + registry exist now so
they slot in without an API change.
"""

from __future__ import annotations

import contextlib
import logging
import re
import shutil
import subprocess
import time
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

if TYPE_CHECKING:
    import numpy as np
    import numpy.typing as npt

logger = logging.getLogger(__name__)

#: Canonical version label set (12 members). Order = stem-family first
#: (original→acapella), then derivation-family (vip→mashup). Set semantics:
#: ordering is for readability only. Shared verbatim with analysis-remix-detector.
VersionLabel = Literal[
    "original",
    "extended",
    "radio",
    "club",
    "dub",
    "instrumental",
    "acapella",
    "vip",
    "remix",
    "bootleg",
    "edit",
    "mashup",
]

VERSION_LABELS: frozenset[str] = frozenset(
    {
        "original",
        "extended",
        "radio",
        "club",
        "dub",
        "instrumental",
        "acapella",
        "vip",
        "remix",
        "bootleg",
        "edit",
        "mashup",
    }
)


# ── Dataclasses ───────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class VersionTag:
    """A parsed version descriptor. ``modifiers`` carries compound/year tokens."""

    label: VersionLabel
    remixer: str | None = None
    modifiers: tuple[str, ...] = ()


@dataclass(frozen=True)
class Candidate:
    """One external-source match returned by ``SourcePlugin.search``."""

    source: str
    source_id: str
    title: str
    artist: str
    duration_s: float | None = None
    version_tag: VersionTag | None = None
    url: str | None = None
    raw: dict = field(default_factory=dict, hash=False, compare=False)


@dataclass(frozen=True)
class Fingerprint:
    """A computed acoustic fingerprint (Chromaprint via ``fpcalc``)."""

    fpcalc_hash: str
    duration_s: float


# ── Fingerprint-unavailable sentinels ──────────────────────────────────────────


@dataclass(frozen=True)
class FingerprintUnavailable:
    """Base sentinel: fingerprinting could not produce a result."""

    reason: str


@dataclass(frozen=True)
class BinaryMissing(FingerprintUnavailable):
    """``fpcalc`` not found on PATH (M1 default — binary not bundled)."""


@dataclass(frozen=True)
class Timeout(FingerprintUnavailable):
    """``fpcalc`` exceeded the timeout."""


@dataclass(frozen=True)
class DecodeError(FingerprintUnavailable):
    """``fpcalc`` ran but failed to decode the audio / parse output."""


# ── Adapter errors ──────────────────────────────────────────────────────────────


class AdapterError(Exception):
    """Base of the source-adapter error hierarchy."""


class AdapterNotRegistered(AdapterError):
    """Lookup for an adapter name absent from the registry."""


class AdapterTransportError(AdapterError):
    """Network/HTTP failure inside a ``SourcePlugin.search``."""


class AdapterQuotaExceeded(AdapterError):
    """Adapter refused because its API quota is exhausted."""


class AdapterParseError(AdapterError):
    """Adapter could not parse a source payload."""


# ── SourcePlugin Protocol + registry ────────────────────────────────────────────


@runtime_checkable
class SourcePlugin(Protocol):
    """Duck-typed external-source adapter. No class hierarchy required."""

    name: str

    async def search(
        self, title: str, artist: str, duration_s: float | None = None, *, max_results: int = 20
    ) -> list[Candidate]: ...

    def parse_version(self, raw: str) -> VersionTag | None: ...

    def quota_remaining(self) -> int | None: ...


ADAPTER_REGISTRY: dict[str, SourcePlugin] = {}


def register_adapter(name: str, plugin: SourcePlugin) -> None:
    """Register (or replace) an adapter under ``name``. Idempotent."""
    ADAPTER_REGISTRY[name] = plugin


def get_adapter(name: str) -> SourcePlugin:
    """Look up a registered adapter; raise :class:`AdapterNotRegistered` if absent."""
    try:
        return ADAPTER_REGISTRY[name]
    except KeyError:
        raise AdapterNotRegistered(name) from None


def list_adapters() -> list[str]:
    """Names of all registered adapters."""
    return sorted(ADAPTER_REGISTRY)


# ── Pure title functions ─────────────────────────────────────────────────────────

_NON_WORD_RE = re.compile(r"[^\w\s]")
_FEAT_RE = re.compile(r"\s+(feat\.?|ft\.?|featuring|with)\s+.*$", re.IGNORECASE)
_TAIL_PAREN_RE = re.compile(r"\s*[(\[][^()\[\]]*[)\]]\s*$")
_TRAILING_DASH_VARIANT_RE = re.compile(
    r"\s[-–—]\s.*$",  # noqa: RUF001 - en/em dashes are real title separators
)


def normalize_title(title: str, *, nfd_fold: bool = True) -> str:
    """Lowercase, accent-fold, strip non-word punctuation.

    Lift of ``SoundCloudSyncEngine._normalize_title``. ``nfd_fold`` (default on)
    adds NFD accent-folding — new vs the current stdlib-only behaviour; callers
    needing byte-equivalence with the old matcher pass ``nfd_fold=False``.
    """
    text = title.lower().strip()
    if nfd_fold:
        text = "".join(
            c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c)
        )
    return _NON_WORD_RE.sub("", text)


@lru_cache(maxsize=4096)
def extract_title_stem(title: str, *, drop_features: bool = True) -> str:
    """Strip tail variant groups + optional feat. clauses → canonical grouping root.

    Removes trailing ``(...)``/``[...]`` groups and ``- Extended Mix`` style
    trailing-dash variants; with ``drop_features`` also drops ``feat./ft.`` tails.
    Result is lowercased + whitespace-collapsed (NOT punctuation-stripped — that's
    :func:`normalize_title`'s job).
    """
    text = title.strip()
    if drop_features:
        text = _FEAT_RE.sub("", text)
    # Strip repeated tail par/bracket groups (e.g. "X (a) (b)").
    prev = None
    while prev != text:
        prev = text
        text = _TAIL_PAREN_RE.sub("", text)
    text = _TRAILING_DASH_VARIANT_RE.sub("", text)
    return re.sub(r"\s+", " ", text).strip().lower()


# parse_version_tag regex catalogue — anchored at title tail, case-insensitive.
# Shapes lifted verbatim from analysis-remix-detector Findings 2026-05-15.
_PURE_VARIANT_RE = re.compile(
    r"[(\[](?P<v>Original|Extended|Radio|Club|Dub|Instrumental|Acapella|VIP)"
    r"(?:\s+(?:Mix|Edit|Version|Cut))?[)\]]\s*$",
    re.IGNORECASE,
)
_YEAR_EDIT_RE = re.compile(
    r"[(\[](?P<year>(?:19|20)\d{2})\s+(?P<kind>Edit|Remaster(?:ed)?|Version)[)\]]\s*$",
    re.IGNORECASE,
)
_REMIXER_RE = re.compile(
    r"[(\[](?P<remixer>[^()\[\]]+?)\s+"
    r"(?P<kind>Remix|Bootleg|Edit|Rework|Flip|Refix|Mashup|Dub|VIP)[)\]]\s*$",
    re.IGNORECASE,
)
_COMPOUND_RE = re.compile(
    r"[(\[](?P<remixer>[^()\[\]]+?)\s+(?P<mod>Extended|Club|Dub|Instrumental)\s+"
    r"(?P<kind>Remix|Mix)[)\]]\s*$",
    re.IGNORECASE,
)
_TRAILING_DASH_TAG_RE = re.compile(
    r"\s[-–—]\s(?P<v>Extended|Radio|Club|Dub|Instrumental|Acapella|VIP|Original)"  # noqa: RUF001
    r"(?:\s+(?:Mix|Edit|Version))?\s*$",
    re.IGNORECASE,
)

#: Derivation-kind token → canonical label.
_KIND_TO_LABEL: dict[str, VersionLabel] = {
    "remix": "remix",
    "bootleg": "bootleg",
    "flip": "bootleg",
    "refix": "bootleg",
    "rework": "bootleg",
    "edit": "edit",
    "remaster": "edit",
    "remastered": "edit",
    "version": "edit",
    "mashup": "mashup",
    "dub": "dub",
    "vip": "vip",
}


def _pure_label(token: str) -> VersionLabel:
    """Map a pure-variant token (Original/Extended/...) to its canonical label."""
    return token.lower()  # type: ignore[return-value]  # token ∈ VERSION_LABELS by regex


def parse_version_tag(title: str) -> VersionTag | None:
    """Parse the tail version descriptor of ``title`` → :class:`VersionTag` or ``None``.

    Title-only (no source context): an adapter's ``parse_version`` overrides
    source-aware cases (e.g. SoundCloud ``original mix`` = radio cut). Returns
    ``None`` when no recognised variant suffix is present.
    """
    if not title:
        return None

    # Compound ("(Artist Extended Remix)") before the plainer remixer shape so the
    # modifier token isn't swallowed into the remixer name.
    m = _COMPOUND_RE.search(title)
    if m:
        kind = m.group("kind").lower()
        label: VersionLabel = "remix" if kind == "remix" else "extended"
        return VersionTag(
            label=label,
            remixer=m.group("remixer").strip(),
            modifiers=(m.group("mod").title(), "Remix" if kind == "remix" else "Mix"),
        )

    m = _YEAR_EDIT_RE.search(title)
    if m:
        return VersionTag(label="edit", remixer=None, modifiers=(m.group("year"),))

    m = _REMIXER_RE.search(title)
    if m:
        kind = m.group("kind").lower()
        mapped = _KIND_TO_LABEL.get(kind, "remix")
        return VersionTag(
            label=mapped,
            remixer=m.group("remixer").strip(),
            modifiers=(m.group("kind").title(),),
        )

    m = _PURE_VARIANT_RE.search(title)
    if m:
        token = m.group("v")
        return VersionTag(label=_pure_label(token), remixer=None, modifiers=(token.title(),))

    m = _TRAILING_DASH_TAG_RE.search(title)
    if m:
        token = m.group("v")
        return VersionTag(label=_pure_label(token), remixer=None, modifiers=(token.title(),))

    return None


# ── Fuzzy matching against a local library ───────────────────────────────────────

#: Minimum combined ``artist - title`` ``SequenceMatcher`` ratio for a fuzzy match.
FUZZY_MATCH_THRESHOLD = 0.65
#: A local track whose length differs from the query's by more than this is another
#: recording. PC test 2026-11-29 (71 SC tracks, 3 playlists): all 45 correct matches were
#: within 3 s; both wrong ones were 55 s and 83 s off, and the right file was in the library.
LENGTH_TOLERANCE_S = 10.0


def _track_seconds(track: Mapping[str, Any]) -> float:
    """Local track length in seconds (``TotalTime``), 0.0 when unknown."""
    try:
        return max(float(track.get("TotalTime") or 0), 0.0)
    except (TypeError, ValueError):
        return 0.0


def _query_seconds(duration_s: float | None) -> float:
    """Query length in seconds; 0.0 (= match on names alone) when unknown."""
    return float(duration_s) if duration_s and duration_s > 0 else 0.0


def fuzzy_match_with_score(
    query_title: str,
    query_artist: str,
    candidates: Mapping[str, Mapping[str, Any]],
    *,
    threshold: float = FUZZY_MATCH_THRESHOLD,
    duration_s: float | None = None,
) -> tuple[str | None, float]:
    """Best fuzzy match over ``candidates`` → ``(best_id_or_None, rounded_score)``.

    Brute-force reference of the SoundCloud sync matcher: combined ``artist - title``
    ``SequenceMatcher`` ratio, with an exact-normalised-title short-circuit returning
    score ``1.0`` (first in dict order); ties go to the earlier candidate.
    ``candidates`` maps id → track dict with ``Title`` / ``Artist`` (+ ``TotalTime``)
    keys.

    ``duration_s``: the query's length. A candidate more than ``LENGTH_TOLERANCE_S``
    off is skipped, for the exact-title hit as for the fuzzy pick; an unknown length
    (None/0, either side) never vetoes. :class:`LocalTrackIndex` answers identically.
    """
    query_s = _query_seconds(duration_s)
    sc_combined = f"{query_artist} - {query_title}".lower()
    sc_norm_title = normalize_title(query_title, nfd_fold=False)
    best_match: str | None = None
    best_ratio = 0.0

    for tid, track in candidates.items():
        if query_s:
            local_s = _track_seconds(track)
            if local_s and abs(local_s - query_s) > LENGTH_TOLERANCE_S:
                continue
        local_title = (track.get("Title") or "").lower()
        local_artist = (track.get("Artist") or "").lower()
        local_combined = f"{local_artist} - {local_title}"

        if sc_norm_title and sc_norm_title == normalize_title(local_title, nfd_fold=False):
            return tid, 1.0

        ratio = SequenceMatcher(None, sc_combined, local_combined).ratio()
        if ratio > best_ratio and ratio >= threshold:
            best_ratio = ratio
            best_match = tid

    return best_match, round(best_ratio, 3)


_LCS_WORD_BITS = 64


@lru_cache(maxsize=1)
def _numpy() -> Any:
    """numpy on first use only: ``app.main`` imports this module at sidecar boot."""
    import numpy

    return numpy


@lru_cache(maxsize=1)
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


class LocalTrackIndex:
    """Snapshot of a local library, built once per sync / preview, for track matching.

    Answers exactly what :func:`fuzzy_match_with_score` (default threshold) answers: the
    first track (dict order) whose normalised title equals the query title wins with
    ``1.0``; otherwise the first track with the highest
    ``SequenceMatcher(None, query, local).ratio()`` >= ``FUZZY_MATCH_THRESHOLD``.

    It just skips the ``ratio()`` calls that cannot change the answer. ``ratio`` is
    ``2*M / (len(a)+len(b))`` and the characters ``M`` in SequenceMatcher's matching blocks
    form a common subsequence, so ``M <= LCS(a, b)``. LCS against every local track at once:
    bit-parallel LCS (Allison-Dix / Hyyro) over one uint64 row per 64-char chunk of each
    local string. Summed chunk LCS >= whole-string LCS, so long strings stay a valid bound.
    Tracks are then scored best-bound-first and the scan stops once no bound can beat the
    best ratio found.

    With the query's length given, a local track more than ``LENGTH_TOLERANCE_S``
    off is no candidate (unknown lengths never veto): the next exact-title hit or the
    next-best fuzzy candidate wins instead.
    """

    _dense: dict[str, npt.NDArray[np.uint64]]
    _sparse: dict[str, tuple[npt.NDArray[np.intp], npt.NDArray[np.uint64]]]

    def __init__(self, local_tracks: Mapping[str, Mapping[str, Any]]) -> None:
        self._source = local_tracks
        # An import may add a row meanwhile; `covers` then says no, by the size read here.
        rows = list(local_tracks.items())
        self._size = len(rows)
        self._tids: list[str] = []
        self._combined: list[str] = []
        self._exact: dict[str, list[int]] = {}
        seconds: list[float] = []
        first_row: list[int] = []
        row_lengths: list[int] = []
        char_rows: dict[str, tuple[list[int], list[int]]] = {}

        for tid, track in rows:
            local_title = (track.get("Title") or "").lower()
            local_artist = (track.get("Artist") or "").lower()
            combined = f"{local_artist} - {local_title}"
            norm_title = normalize_title(local_title, nfd_fold=False)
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

    def _length_agrees(self, idx: int, query_s: float) -> bool:
        local = float(self._seconds[idx])
        return not query_s or not local or abs(local - query_s) <= LENGTH_TOLERANCE_S

    def best_match(
        self, title: str, artist: str, duration_s: float | None = None
    ) -> tuple[str | None, float]:
        """``(local_track_id, score)`` for one query; ``(None, 0.0)`` below threshold.

        ``duration_s``: the query track's length; None or 0 matches on names alone.
        """
        query_s = _query_seconds(duration_s)
        sc_combined = f"{artist} - {title}".lower()
        sc_norm_title = normalize_title(title, nfd_fold=False)
        if sc_norm_title:
            for hit in self._exact.get(sc_norm_title, ()):
                if self._length_agrees(hit, query_s):
                    return self._tids[hit], 1.0
        if not self._tids:
            return None, 0.0

        np = _numpy()
        bounds = 2.0 * self.lcs_upper_bounds(sc_combined) / (self._lengths + len(sc_combined))
        candidates = np.flatnonzero(bounds >= FUZZY_MATCH_THRESHOLD - _BOUND_SLACK)
        if query_s:
            local = self._seconds[candidates]
            candidates = candidates[(local <= 0) | (np.abs(local - query_s) <= LENGTH_TOLERANCE_S)]
        # Highest bound first; equal bounds in dict order so ties resolve like the brute force.
        order = candidates[np.lexsort((candidates, -bounds[candidates]))]

        best_idx = -1
        best_ratio = 0.0
        for idx, bound in zip(order.tolist(), bounds[order].tolist(), strict=True):
            if bound < best_ratio - _BOUND_SLACK:
                break
            ratio = SequenceMatcher(None, sc_combined, self._combined[idx]).ratio()
            if ratio < FUZZY_MATCH_THRESHOLD:
                continue
            if ratio > best_ratio or (ratio == best_ratio and idx < best_idx):
                best_ratio = ratio
                best_idx = idx

        if best_idx < 0:
            return None, 0.0
        return self._tids[best_idx], round(best_ratio, 3)


# ── Fingerprint surface (PATH-detect only at M1) ─────────────────────────────────


@lru_cache(maxsize=1)
def is_fingerprinting_available() -> bool:
    """True iff ``fpcalc`` is resolvable on PATH (cached). Lets callers skip batches."""
    return shutil.which("fpcalc") is not None


def fingerprint(
    audio_path: str | Path,
    *,
    sample_seconds: int = 120,
    timeout: float = 10.0,
    allowed_roots: list[Path] | None = None,
) -> Fingerprint | FingerprintUnavailable:
    """Compute a Chromaprint fingerprint via ``fpcalc``.

    Validates ``audio_path`` is inside an allowed root before spawning the
    subprocess (sandbox). ``allowed_roots`` defaults to a lazy import of
    ``app.main.ALLOWED_AUDIO_ROOTS`` (kept lazy so an empty-at-import value
    doesn't bind). Returns a :class:`FingerprintUnavailable` subclass rather than
    raising on the expected failure modes.
    """
    if not is_fingerprinting_available():
        return BinaryMissing("fpcalc not found on PATH")

    path = Path(audio_path).resolve()
    if allowed_roots is None:
        try:
            from app.main import ALLOWED_AUDIO_ROOTS as _roots

            allowed_roots = [Path(r).resolve() for r in _roots]
        except Exception:
            allowed_roots = []
    if not any(path.is_relative_to(root) for root in allowed_roots):
        return DecodeError(f"path outside allowed roots: {path}")

    started = time.monotonic()
    try:
        proc = subprocess.run(
            ["fpcalc", "-length", str(sample_seconds), str(path)],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return Timeout(f"fpcalc exceeded {timeout}s")
    elapsed = time.monotonic() - started
    logger.info("fpcalc path=%s elapsed=%.3fs rc=%d", path, elapsed, proc.returncode)

    if proc.returncode != 0:
        return DecodeError(f"fpcalc rc={proc.returncode}: {proc.stderr.strip()[:200]}")

    fp_hash: str | None = None
    duration: float | None = None
    for line in proc.stdout.splitlines():
        if line.startswith("FINGERPRINT="):
            fp_hash = line[len("FINGERPRINT=") :].strip()
        elif line.startswith("DURATION="):
            with contextlib.suppress(ValueError):
                duration = float(line[len("DURATION=") :].strip())
    if not fp_hash or duration is None:
        return DecodeError("fpcalc output missing FINGERPRINT/DURATION")
    return Fingerprint(fpcalc_hash=fp_hash, duration_s=duration)
