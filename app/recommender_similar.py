"""Which library tracks sound like this one? Ranking for ``GET /api/similar/local``.

Compares the stored sound vectors (``app/track_vector_store.py``) with the seed's and adds
tempo, key, tags and genre from the library rows. No audio is read and nothing is written.

Every part gives 0..1, the score is their weighted sum:

==========  ==================================================================
timbre      cosine of the MFCC slice: instruments, voices, sound colour
harmony     cosine of the chroma slice: which notes sound
brightness  cosine of the spectral slice
dynamics    cosine of the dynamics slice: loudness, quiet and loud passages
tempo, key, tags, genre   same rules as ``app/recommender.py``
==========  ==================================================================

The slices hold raw values of very different size, so each dimension is standardised over
the whole store first; otherwise MFCC 0 alone would decide. A negative cosine counts as 0.

Speed: the sound parts are computed for all tracks at once; filters and library parts run in
Python, best sound first, and stop when no later track can still reach the list.
"""

from __future__ import annotations

import logging
import math
import threading
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np

from app.database import _STREAMING_PREFIXES

from . import recommender, track_vector_store
from .track_vector_builder import VECTOR_VERSION

logger = logging.getLogger("APP_MAIN")

#: Part of the score -> slice of the vector.
SOUND_PARTS = {
    "timbre": "mfcc",
    "harmony": "chroma",
    "brightness": "spectral",
    "dynamics": "dynamics",
}
DEFAULT_WEIGHTS: dict[str, float] = {
    "timbre": 0.45,
    "harmony": 0.20,
    "brightness": 0.05,
    "dynamics": 0.05,
    "tempo": 0.10,
    "key": 0.08,
    "tags": 0.04,
    "genre": 0.03,
}
#: From this subscore on a part is named as a reason.
REASON_MIN = 0.2
#: A row needs this many reasons (fewer when fewer parts have a weight).
MIN_REASONS = 2
#: Below this many vectors the comparison has little to standardise on.
FEW_VECTORS = 50
_CHUNK = 256


class VectorMissing(ValueError):
    """The seed has no sound data; the message says why and what to do."""


# --- Vectors ------------------------------------------------------------------------


class VectorIndex:
    """All vectors of one store state, standardised and ready for the cosine."""

    def __init__(self, table: track_vector_store.VectorTable) -> None:
        self._row = {path: i for i, path in enumerate(table.paths)}
        self.unit = {name: _standardised_unit(m) for name, m in table.slices.items()}

    def __len__(self) -> int:
        return len(self._row)

    def row_of(self, path: str | None) -> int:
        """Matrix row of a library path, -1 without a vector."""
        if not path or path.startswith(_STREAMING_PREFIXES):
            return -1
        return self._row.get(_key_of(path), -1)


@lru_cache(maxsize=200_000)
def _key_of(path: str) -> str:
    """``path_key`` costs more than everything else per track, and never changes."""
    return track_vector_store.path_key(path)


def _standardised_unit(matrix: np.ndarray) -> np.ndarray:
    """Rows as unit vectors after bringing every column to mean 0 and spread 1."""
    if not len(matrix):
        return matrix
    m = matrix.astype(np.float64)
    spread = m.std(axis=0)
    m = (m - m.mean(axis=0)) / np.where(spread > 1e-9, spread, 1.0)
    length = np.linalg.norm(m, axis=1, keepdims=True)
    return (m / np.where(length > 1e-9, length, 1.0)).astype(np.float32)


_index_lock = threading.Lock()
_index: tuple[tuple[Path, int, int], VectorIndex] | None = None


def load_index() -> VectorIndex:
    """The vectors as stored now. Kept in memory until any process changes the store."""
    global _index
    with _index_lock:
        # Read before the rows: a write in between only means one more load next time.
        state = (
            track_vector_store.db_path(),
            VECTOR_VERSION,
            track_vector_store.revision(),
        )
        if _index is None or _index[0] != state:
            _index = (state, VectorIndex(track_vector_store.bulk_load(VECTOR_VERSION)))
            old = sum(v != VECTOR_VERSION for *_, v in track_vector_store.signatures().values())
            if old:
                logger.warning(
                    "vector_version_mismatch current=%d other_rows=%d", VECTOR_VERSION, old
                )
        return _index[1]


# --- Request and answer -------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Filters:
    """What is left out before ranking. ``None`` switches a window off."""

    #: Largest tempo difference as a share of the seed's BPM.
    bpm_window: float | None = 0.06
    #: Largest length difference as a share of the seed's length.
    duration_window: float | None = 0.5
    same_artist: bool = True
    key_strict: bool = False
    #: Track ids that share a playlist with the seed; empty = not filtered.
    playlist_mates: Collection[str] = frozenset()


@dataclass(frozen=True, slots=True)
class Reason:
    feature: str
    subscore: float
    text: str


@dataclass(frozen=True, slots=True)
class SimilarTrack:
    track: recommender.TrackFeatures
    score: float
    reasons: list[Reason]


@dataclass(frozen=True, slots=True)
class SimilarResult:
    seed: recommender.TrackFeatures
    rows: list[SimilarTrack] = field(default_factory=list)
    #: Tracks with a local file but no sound data.
    unanalysed: int = 0
    note: str | None = None


def parse_weights(text: str | None) -> dict[str, float]:
    """``"timbre=0.6,harmony=0"`` over the defaults, scaled to sum 1.

    Raises ``ValueError`` for an unknown name, a value outside 0..1 or all zero.
    """
    weights = dict(DEFAULT_WEIGHTS)
    for item in filter(None, (part.strip() for part in (text or "").split(","))):
        name, _, value = (x.strip() for x in item.partition("="))
        if name not in weights:
            raise ValueError(f"unknown weight '{name}', known are {', '.join(weights)}")
        try:
            number = float(value)
        except ValueError:
            raise ValueError(f"weight '{name}' needs a number, got '{value}'") from None
        if not 0.0 <= number <= 1.0:  # also refuses nan
            raise ValueError(f"weight '{name}' must be between 0 and 1")
        weights[name] = number
    return _scaled(weights)


def _scaled(weights: Mapping[str, float]) -> dict[str, float]:
    total = sum(weights.values())
    if total <= 0:
        raise ValueError("at least one weight must be above 0")
    return {name: w / total for name, w in weights.items()}


# --- Ranking ------------------------------------------------------------------------


def _number(value: Any) -> float | None:
    try:
        number = float(value or 0)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _outside(seed: float, cand: float | None, window: float) -> bool:
    return cand is None or abs(cand - seed) > window * seed * (1 + 1e-9)


def _why_missing(track: Mapping[str, Any], index: VectorIndex) -> str:
    path = track.get("path") or ""
    if not path or path.startswith(_STREAMING_PREFIXES):
        return "This track has no local file, so its sound cannot be compared."
    if not len(index):
        return "No track has sound data yet. Start the sound scan of the library first."
    return "This track has no sound data yet. Analyse it or start the sound scan of the library."


def find_similar(
    seed_id: str,
    tracks: Mapping[str, Mapping[str, Any]],
    index: VectorIndex,
    *,
    limit: int = 20,
    weights: Mapping[str, float] | None = None,
    filters: Filters | None = None,
    tags_of: Callable[[str], Iterable[str]] | None = None,
    tag_names: Mapping[str, str] | None = None,
) -> SimilarResult:
    """The ``limit`` tracks closest to ``seed_id``, best first, each with its reasons.

    ``tracks`` are library rows by id. ``tags_of`` supplies tag ids where the rows carry no
    ``TagIDs`` (XML mode). A recording that is in the library twice is listed once, copies of
    the seed not at all.

    Raises ``recommender.SeedNotFound``, or ``VectorMissing`` for a seed without sound data.
    """
    filters = filters or Filters()
    tracks = dict(tracks)  # the library may be reloaded meanwhile

    def features(tid: str) -> recommender.TrackFeatures:
        tags = {tid: tags_of(tid)} if tags_of and not tracks[tid].get("TagIDs") else None
        return recommender.build_features({tid: tracks[tid]}, tags)[0]

    if seed_id not in tracks:
        raise recommender.SeedNotFound(seed_id)
    seed_row = index.row_of(tracks[seed_id].get("path"))
    if seed_row < 0:
        raise VectorMissing(_why_missing(tracks[seed_id], index))
    seed = features(seed_id)

    known = {
        "tempo": seed.bpm is not None,
        "key": seed.camelot is not None,
        "tags": bool(seed.mytag_ids),
        "genre": bool(seed.genre),
    }
    used = {n: w for n, w in (weights or DEFAULT_WEIGHTS).items() if w > 0 and known.get(n, True)}
    if not used:
        return SimilarResult(seed, note="The seed track has none of the weighted properties.")
    used = _scaled(used)

    ids = list(tracks)
    rows = np.fromiter((index.row_of(t.get("path")) for t in tracks.values()), np.int64, len(ids))
    unanalysed = sum(
        bool(path := tracks[ids[i]].get("path")) and not path.startswith(_STREAMING_PREFIXES)
        for i in np.flatnonzero(rows < 0)
    )
    subscores = {
        part: np.maximum(index.unit[name] @ index.unit[name][seed_row], 0.0)
        for part, name in SOUND_PARTS.items()
        if part in used
    }
    sound = np.zeros(len(index))
    for part, values in subscores.items():
        sound += used[part] * values
    library_weight = sum(w for part, w in used.items() if part not in SOUND_PARTS)

    order = np.flatnonzero(rows >= 0)
    order = order[np.argsort(-sound[rows[order]], kind="stable")]

    skip = _Skip(seed, tracks[seed_id], filters)
    needed = min(MIN_REASONS, len(used))
    best: dict[Any, tuple[tuple[float, float, str], recommender.TrackFeatures, dict]] = {}
    top: list = []
    for start in range(0, len(order), _CHUNK):
        chunk = order[start : start + _CHUNK]
        ceiling = sound[rows[chunk[0]]] + library_weight
        if len(top) == limit and ceiling < -top[-1][0][0] - 1e-6:
            break
        for i in chunk:
            tid = ids[i]
            if tid == seed_id or skip(tid, tracks[tid]):
                continue
            cand = features(tid)
            if skip.after_features(cand):
                continue
            parts = {part: float(values[rows[i]]) for part, values in subscores.items()}
            parts.update(_library_parts(seed, cand, used))
            if sum(value >= REASON_MIN for value in parts.values()) < needed:
                skip.counts["unlike"] += 1
                continue
            score = round(sum(used[part] * value for part, value in parts.items()), 6)
            distance = abs(cand.bpm - seed.bpm) if cand.bpm and seed.bpm else math.inf
            entry = ((-score, distance, tid), cand, parts)
            recording = recommender.recording_identity(cand) or tid
            if recording not in best or entry[0] < best[recording][0]:
                best[recording] = entry
        top = sorted(best.values(), key=lambda entry: entry[0])[:limit]

    names = tag_names or {}
    return SimilarResult(
        seed,
        [
            SimilarTrack(c, -rank[0], _reasons(seed, c, parts, used, names))
            for rank, c, parts in top
        ],
        unanalysed,
        _note(seed, filters, index, skip, found=bool(top)),
    )


class _Skip:
    """The filters, counting what each one removed."""

    def __init__(
        self, seed: recommender.TrackFeatures, row: Mapping[str, Any], filters: Filters
    ) -> None:
        self.seed = seed
        self.filters = filters
        self.counts: Counter[str] = Counter()
        self.length = _number(row.get("TotalTime"))
        self.artist = seed.artist.strip().casefold()
        self.recording = recommender.recording_identity(seed)

    def __call__(self, tid: str, row: Mapping[str, Any]) -> bool:
        f, why = self.filters, None
        if (
            f.bpm_window is not None
            and self.seed.bpm
            and _outside(self.seed.bpm, _number(row.get("BPM")), f.bpm_window)
        ):
            why = "tempo"
        elif (
            f.duration_window is not None
            and self.length
            and _outside(self.length, _number(row.get("TotalTime")), f.duration_window)
        ):
            why = "length"
        elif (
            f.same_artist
            and self.artist
            and (row.get("Artist") or "").strip().casefold() == self.artist
        ):
            why = "artist"
        elif tid in f.playlist_mates:
            why = "playlist"
        if why:
            self.counts[why] += 1
        return why is not None

    def after_features(self, cand: recommender.TrackFeatures) -> bool:
        """The two checks that need the parsed key or name."""
        if self.filters.key_strict and self.seed.camelot and cand.camelot != self.seed.camelot:
            self.counts["key"] += 1
            return True
        return self.recording is not None and recommender.recording_identity(cand) == self.recording


def _library_parts(
    seed: recommender.TrackFeatures, cand: recommender.TrackFeatures, used: Collection[str]
) -> dict[str, float]:
    parts = {}
    if "tempo" in used:
        parts["tempo"] = recommender.bpm_score(seed.bpm, cand.bpm, recommender.DEFAULT_BPM_TOL)
    if "key" in used:
        parts["key"] = recommender.key_score(seed.camelot, cand.camelot)
    if "tags" in used:
        parts["tags"] = recommender.mytag_score(seed.mytag_ids, cand.mytag_ids)
    if "genre" in used:
        parts["genre"] = recommender.genre_score(seed.genre, cand.genre)
    return parts


# --- Words --------------------------------------------------------------------------

_SOUND_WORDS = {
    "timbre": "sound (instruments and voices)",
    "harmony": "harmonies",
    "brightness": "brightness",
    "dynamics": "loudness and dynamics",
}
_FILTER_WORDS = {
    "tempo": "{} differ too much in tempo",
    "length": "{} differ too much in length",
    "artist": "{} are by the same artist",
    "playlist": "{} are in a playlist with this track",
    "key": "{} have another key",
    "unlike": "{} have too little in common",
}


def _reason_text(
    part: str,
    value: float,
    seed: recommender.TrackFeatures,
    cand: recommender.TrackFeatures,
    tag_names: Mapping[str, str],
) -> str:
    if part in _SOUND_WORDS:
        level = "very similar" if value >= 0.8 else "similar" if value >= 0.5 else "roughly similar"
        return f"{level} {_SOUND_WORDS[part]}"
    if part == "tempo":
        a, b = f"{seed.bpm:.4g}", f"{cand.bpm:.4g}"
        return f"same tempo ({a} BPM)" if a == b else f"close tempo ({a} and {b} BPM)"
    if part == "key":
        if seed.camelot == cand.camelot:
            return f"same key ({seed.camelot})"
        return f"matching key ({seed.camelot} and {cand.camelot})"
    if part == "genre":
        return f"same genre ({cand.genre})"
    shared = sorted(tag_names.get(i, i) for i in seed.mytag_ids & cand.mytag_ids)
    return f"shared tags ({', '.join(shared)})"


def _reasons(
    seed: recommender.TrackFeatures,
    cand: recommender.TrackFeatures,
    parts: Mapping[str, float],
    used: Mapping[str, float],
    tag_names: Mapping[str, str],
) -> list[Reason]:
    """The parts that speak for the track, the heaviest contribution first."""
    named = sorted(
        (p for p, value in parts.items() if value >= REASON_MIN), key=lambda p: -used[p] * parts[p]
    )
    return [
        Reason(p, round(parts[p], 3), _reason_text(p, parts[p], seed, cand, tag_names))
        for p in named
    ]


def _note(
    seed: recommender.TrackFeatures,
    filters: Filters,
    index: VectorIndex,
    skip: _Skip,
    found: bool,
) -> str | None:
    """What the reader should know: why the list is empty, which filter could not work."""
    notes = []
    if not found:
        counts = [_FILTER_WORDS[k].format(n) for k, n in skip.counts.most_common()]
        why = f": {', '.join(counts)}" if counts else ": no other track has sound data"
        notes.append(f"No similar track found{why}.")
    unknown = []
    if filters.bpm_window is not None and seed.bpm is None:
        unknown.append("tempo")
    if filters.duration_window is not None and skip.length is None:
        unknown.append("length")
    if filters.key_strict and seed.camelot is None:
        unknown.append("key")
    if unknown:
        notes.append(f"Not filtered by {' and '.join(unknown)}: unknown for this track.")
    if len(index) < FEW_VECTORS:
        notes.append(f"Only {len(index)} tracks have sound data, so the comparison is rough.")
    return " ".join(notes) or None
