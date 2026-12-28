"""Rules-based "next track" ranking over the local library (feature ``recommender-rules-baseline``).

Answers "which track of my library mixes well after this one" from data the library
already holds: key, BPM, genre, MyTags and, where known, brightness. Every rule gives a
subscore in ``[0, 1]``; the score is their weighted sum. No audio is opened, nothing is
learned, nothing is random: the same library, seed and options always give the same rows
in the same order. HTTP side: ``app/recommender_routes.py``; reads from
SoundCloud: ``app/recommender_soundcloud.py``.

Rules (plan: ``docs/research/implement/inprogress_recommender-rules-baseline.md``):

* **key** — Camelot distance: same 1.0, one step or relative major/minor 0.7, two steps
  0.3, else 0.
* **bpm** — Gaussian with sigma ``bpm_tol * seed_bpm``, 0 beyond 1.5 sigma. Half and double
  tempo are *not* matched (87 against 174 BPM scores 0).
* **genre** — equal or not, ignoring case and outer spaces. An empty genre matches nothing.
* **mytag** — shared tags / larger of the two tag counts.
* **energy** — ``1 - |brightness difference|``. Unknown on either side scores 0.
"""

from __future__ import annotations

import heapq
import json
import logging
import math
import os
import re
import threading
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, NamedTuple

from app.data_dir import app_data_dir
from app.database import _STREAMING_PREFIXES

logger = logging.getLogger("APP_MAIN")

WeightsPreset = Literal["key_first", "bpm_first"]

#: Rule weights per preset; each sums to 1.
WEIGHTS_PRESETS: dict[str, dict[str, float]] = {
    "key_first": {"key": 0.35, "bpm": 0.30, "genre": 0.15, "mytag": 0.10, "energy": 0.10},
    "bpm_first": {"key": 0.30, "bpm": 0.35, "genre": 0.15, "mytag": 0.10, "energy": 0.10},
}

SAME_KEY = 1.0
#: One Camelot step or the relative major/minor (user default 0.7, not full credit).
NEIGHBOUR_KEY = 0.7
TWO_STEPS_KEY = 0.3

#: A rule counts as a reason from this weighted contribution on.
REASON_THRESHOLD = 0.05
#: A row needs this many reasons: one matching property alone is no recommendation.
MIN_REASONS = 2
#: The BPM curve is cut to 0 beyond this many sigmas.
BPM_CLIP_SIGMAS = 1.5
DEFAULT_BPM_TOL = 0.06
WIDER_BPM_TOL = 0.09

LOG_MAX_BYTES = 100 * 1024 * 1024
_LOG_NAME = "recommendations.log.jsonl"
_log_lock = threading.Lock()


class SeedNotFound(LookupError):
    """The seed id is not in the library."""


class SeedNotAnalyzed(ValueError):
    """The seed has no BPM or no readable key, so nothing can be ranked against it."""


# --- Keys ---------------------------------------------------------------------------


def _camelot_step(a: str, b: str) -> tuple[int, bool]:
    """Signed way round the wheel from ``a`` to ``b`` (-5..6) and whether the letter changes."""
    step = (int(b[:-1]) - int(a[:-1])) % 12
    return (step - 12 if step > 6 else step), a[-1] != b[-1]


def _key_compat(a: str, b: str) -> float:
    step, other_mode = _camelot_step(a, b)
    if other_mode:
        return NEIGHBOUR_KEY if step == 0 else 0.0
    return {0: SAME_KEY, 1: NEIGHBOUR_KEY, 2: TWO_STEPS_KEY}.get(abs(step), 0.0)


_CAMELOT_CODES = tuple(f"{hour}{letter}" for hour in range(1, 13) for letter in "AB")

#: ``(seed, candidate) -> subscore``; pairs that clash are not listed.
CAMELOT_DISTANCE: dict[tuple[str, str], float] = {
    (a, b): score
    for a in _CAMELOT_CODES
    for b in _CAMELOT_CODES
    if (score := _key_compat(a, b)) > 0
}

_PITCH = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
_ACCIDENTAL = {"": 0, "#": 1, "♯": 1, "b": -1, "♭": -1}
_CLASSIC_KEY = re.compile(r"([A-Ga-g])([#♯b♭]?)\s*(maj(?:or)?|min(?:or)?|M|m)?")


def _pitch_and_mode(root: str, accidental: str, mode: str | None) -> tuple[int, bool]:
    minor = mode == "m" or (mode or "").lower().startswith("min")
    return (_PITCH[root.upper()] + _ACCIDENTAL[accidental]) % 12, minor


def _parse_classic(text: str) -> tuple[int, bool] | None:
    match = _CLASSIC_KEY.fullmatch(text)
    return _pitch_and_mode(*match.groups()) if match else None


@lru_cache(maxsize=1)
def _engine_keys() -> tuple[dict[str, str], dict[tuple[int, bool] | None, str]]:
    """Camelot code by Open Key code and by pitch, from the key map of the analysis.

    Read on first use: ``analysis_engine`` imports numpy, which must not load at boot.
    """
    from app.analysis_engine import _CAMELOT_MAP, _OPENKEY_MAP

    by_open_key = {_OPENKEY_MAP[name]: code for name, code in _CAMELOT_MAP.items()}
    by_pitch = {_parse_classic(name): code for name, code in _CAMELOT_MAP.items()}
    return by_open_key, by_pitch


def to_camelot(key: str | None) -> str | None:
    """Camelot code of a library key name; None when it is empty or not a key.

    One library mixes notations: tracks analysed under another Rekordbox preference keep
    theirs. Reads Camelot (``8A``, ``08a``), Open Key (``1m``) and classic names (``Am``,
    ``Bbm``, ``F# minor``).
    """
    text = (key or "").strip()
    code = text.lstrip("0").upper()
    if code in _CAMELOT_CODES:
        return code
    by_open_key, by_pitch = _engine_keys()
    return by_open_key.get(text.lstrip("0").lower()) or by_pitch.get(_parse_classic(text))


# --- Features -----------------------------------------------------------------------


class TrackFeatures(NamedTuple):
    """What the rules look at. ``None`` / empty means the library does not know it."""

    id: str
    title: str = ""
    artist: str = ""
    bpm: float | None = None
    camelot: str | None = None
    genre: str = ""
    mytag_ids: frozenset[str] = frozenset()
    brightness: float | None = None
    streaming: bool = False


def bpm_or_none(value: Any) -> float | None:
    try:
        bpm = float(value or 0)
    except (TypeError, ValueError):
        return None
    return bpm if math.isfinite(bpm) and bpm > 0 else None


def build_features(
    tracks: Mapping[str, Mapping[str, Any]],
    tag_ids: Mapping[str, Iterable[str]] | None = None,
    brightness: Mapping[str, float] | None = None,
) -> list[TrackFeatures]:
    """Features of every library track. Only the track rows are read, never a file.

    ``tag_ids`` is for libraries whose rows carry no ``TagIDs`` (XML mode). ``brightness``
    maps track id to ``mood["brightness"]`` of the analysis; no library stores it today.
    """
    tag_ids = tag_ids or {}
    brightness = brightness or {}
    camelot: dict[Any, str | None] = {}
    out = []
    for raw_id, t in list(tracks.items()):
        tid = str(raw_id)
        key = t.get("Key")
        if key not in camelot:
            camelot[key] = to_camelot(key)
        tags = t.get("TagIDs") or tag_ids.get(tid)
        out.append(
            TrackFeatures(
                id=tid,
                title=t.get("Title") or "",
                artist=t.get("Artist") or "",
                bpm=bpm_or_none(t.get("BPM")),
                camelot=camelot[key],
                genre=(t.get("Genre") or "").strip(),
                mytag_ids=frozenset(map(str, tags)) if tags else frozenset(),
                brightness=brightness.get(tid),
                streaming=(t.get("path") or "").startswith(_STREAMING_PREFIXES),
            )
        )
    return out


# --- Scoring ------------------------------------------------------------------------


class Contributions(NamedTuple):
    """Weighted subscores of one pair; their sum is the score."""

    key: float
    bpm: float
    genre: float
    mytag: float
    energy: float


@dataclass(frozen=True, slots=True)
class Reason:
    feature: str
    contribution: float
    detail: str


@dataclass(frozen=True, slots=True)
class ResultRow:
    track: TrackFeatures
    score: float
    reason_records: list[Reason] = field(default_factory=list)

    @property
    def track_id(self) -> str:
        return self.track.id

    @property
    def reasons(self) -> list[str]:
        return [r.detail for r in self.reason_records]


def bpm_score(seed_bpm: float | None, cand_bpm: float | None, bpm_tol: float) -> float:
    if not seed_bpm or not cand_bpm:
        return 0.0
    sigmas = (cand_bpm - seed_bpm) / (bpm_tol * seed_bpm)
    return 0.0 if abs(sigmas) > BPM_CLIP_SIGMAS else math.exp(-(sigmas**2))


def key_score(seed_key: str | None, cand_key: str | None, strict: bool = False) -> float:
    if not seed_key or not cand_key:
        return 0.0
    if strict:
        return 1.0 if seed_key == cand_key else 0.0
    return CAMELOT_DISTANCE.get((seed_key, cand_key), 0.0)


def genre_score(seed_genre: str, cand_genre: str) -> float:
    return 1.0 if seed_genre and seed_genre.casefold() == cand_genre.casefold() else 0.0


def mytag_score(seed_tags: frozenset[str], cand_tags: frozenset[str]) -> float:
    if not seed_tags or not cand_tags:
        return 0.0
    return len(seed_tags & cand_tags) / max(len(seed_tags), len(cand_tags))


def energy_score(seed: float | None, cand: float | None) -> float:
    return 0.0 if seed is None or cand is None else 1.0 - abs(seed - cand)


def contributions(
    seed: TrackFeatures,
    cand: TrackFeatures,
    weights: Mapping[str, float],
    bpm_tol: float = DEFAULT_BPM_TOL,
    key_strict: bool = False,
) -> Contributions:
    return Contributions(  # by position: runs once per library track
        weights["key"] * key_score(seed.camelot, cand.camelot, key_strict),
        weights["bpm"] * bpm_score(seed.bpm, cand.bpm, bpm_tol),
        weights["genre"] * genre_score(seed.genre, cand.genre),
        weights["mytag"] * mytag_score(seed.mytag_ids, cand.mytag_ids),
        weights["energy"] * energy_score(seed.brightness, cand.brightness),
    )


def _total(parts: Contributions) -> float:
    """Rounded, so that float noise never decides between two equally good tracks."""
    return round(sum(parts), 6)


def _key_detail(seed_key: str, cand_key: str) -> str:
    step, other_mode = _camelot_step(seed_key, cand_key)
    if other_mode:
        how = "relative major/minor"
    else:
        how = f"Camelot {step:+d}" if step else "same key"
    return f"key {seed_key}→{cand_key} ({how})"


def _reasons(
    seed: TrackFeatures,
    cand: TrackFeatures,
    parts: Contributions,
    tag_names: Mapping[str, str],
) -> list[Reason]:
    """One readable line per rule that contributes at least ``REASON_THRESHOLD``."""
    out = []
    for feature, value in parts._asdict().items():
        if value < REASON_THRESHOLD:
            continue
        if feature == "key":
            detail = _key_detail(seed.camelot or "", cand.camelot or "")
        elif feature == "bpm":
            delta = abs((cand.bpm or 0) - (seed.bpm or 0)) / (seed.bpm or 1)
            detail = f"bpm Δ{delta:.1%}"
        elif feature == "genre":
            detail = f"genre: {cand.genre}"
        elif feature == "mytag":
            shared = sorted(tag_names.get(i, i) for i in seed.mytag_ids & cand.mytag_ids)
            detail = f"tags: {', '.join(shared)}"
        else:
            detail = f"energy {seed.brightness:.2f}→{cand.brightness:.2f}"
        out.append(Reason(feature, value, detail))
    return out


def score_pair(
    seed: TrackFeatures,
    cand: TrackFeatures,
    weights: Mapping[str, float],
    bpm_tol: float = DEFAULT_BPM_TOL,
    key_strict: bool = False,
    tag_names: Mapping[str, str] | None = None,
) -> ResultRow:
    """Score of ``cand`` as the track after ``seed``, with its reasons. No I/O."""
    parts = contributions(seed, cand, weights, bpm_tol, key_strict)
    return ResultRow(cand, _total(parts), _reasons(seed, cand, parts, tag_names or {}))


class Recommender:
    """Ranks one snapshot of the library. ``tag_names`` only makes the reasons readable."""

    def __init__(
        self, library: list[TrackFeatures], tag_names: Mapping[str, str] | None = None
    ) -> None:
        self.library = library
        self.tag_names = dict(tag_names or {})
        self._by_id = {t.id: t for t in library}

    def seed(self, seed_id: str) -> TrackFeatures:
        """The seed track; raises ``SeedNotFound`` / ``SeedNotAnalyzed``."""
        seed = self._by_id.get(str(seed_id))
        if seed is None:
            raise SeedNotFound(seed_id)
        if seed.bpm is None or seed.camelot is None:
            raise SeedNotAnalyzed(seed_id)
        return seed

    def local(
        self,
        seed_id: str,
        limit: int = 20,
        bpm_tol: float = DEFAULT_BPM_TOL,
        key_strict: bool = False,
        weights_preset: WeightsPreset = "key_first",
    ) -> list[ResultRow]:
        """Best ``limit`` library tracks after the seed, best first.

        Ties: smaller BPM difference, then track id. The order of the library does not
        matter. A recording (same title and artist) is listed once, as its best placed copy;
        the seed and its copies are left out. ``key_strict`` is no filter: only the same key
        scores, but a track in another key can still appear through its other rules.
        """
        seed = self.seed(seed_id)
        weights = WEIGHTS_PRESETS[weights_preset]
        ranked = []
        for cand in self.library:
            parts = contributions(seed, cand, weights, bpm_tol, key_strict)
            if len([p for p in parts if p >= REASON_THRESHOLD]) < MIN_REASONS:
                continue
            if cand.id == seed.id:
                continue
            distance = abs(cand.bpm - seed.bpm) if cand.bpm and seed.bpm else math.inf
            ranked.append((-_total(parts), distance, cand.id, cand))
        # Ids are unique, so the comparison never reaches the track itself.
        heapq.heapify(ranked)
        best: list[TrackFeatures] = []
        taken = {_recording(seed)}
        while ranked and len(best) < limit:
            cand = heapq.heappop(ranked)[-1]
            name = _recording(cand)
            if name is not None and name in taken:
                continue
            taken.add(name)
            best.append(cand)
        return [
            score_pair(seed, cand, weights, bpm_tol, key_strict, self.tag_names) for cand in best
        ]

    def soundcloud(
        self, seed_id: str, related: list[TrackFeatures], limit: int = 20
    ) -> list[ResultRow]:
        """Ranks the related tracks SoundCloud lists for the seed, given in its order.

        Same rules and weights as ``local``, but ``MIN_REASONS`` does not apply: most
        SoundCloud tracks carry no BPM or key, and being listed is a reason of its own. Ties
        keep SoundCloud's order. A recording is listed once.
        """
        seed = self.seed(seed_id)
        rows = []
        taken = {_recording(seed)}
        for place, cand in enumerate(related, start=1):
            name = _recording(cand)
            if name is not None and name in taken:
                continue
            taken.add(name)
            row = score_pair(seed, cand, WEIGHTS_PRESETS["key_first"], tag_names=self.tag_names)
            row.reason_records.append(Reason("soundcloud", 0.0, f"SoundCloud related #{place}"))
            rows.append(row)
        return sorted(rows, key=lambda r: -r.score)[:limit]


def _recording(track: TrackFeatures) -> tuple[str, str] | None:
    """Identity of a recording across its copies; None when title or artist is missing."""
    title, artist = track.title.strip().casefold(), track.artist.strip().casefold()
    return (title, artist) if title and artist else None


# --- Event log ----------------------------------------------------------------------


def log_path() -> Path:
    return app_data_dir() / _LOG_NAME


def log_event(
    seed_id: str,
    mode: str,
    weights_preset: str,
    returned_ids: list[str],
    latency_ms: float,
) -> None:
    """Append one answered request as a JSON line (track ids only, no titles).

    Above ``LOG_MAX_BYTES`` the file becomes ``….jsonl.1`` and replaces the older one. A log
    that cannot be written is reported and never fails the request.
    """
    event = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "seed_id": seed_id,
        "mode": mode,
        "weights_preset": weights_preset,
        "returned_track_ids": returned_ids,
        "latency_ms": latency_ms,
        "result_count": len(returned_ids),
    }
    path = log_path()
    try:
        with _log_lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and (size := path.stat().st_size) > LOG_MAX_BYTES:
                os.replace(path, path.with_name(f"{path.name}.1"))
                logger.info("recommender.log_rotated old_size_mb=%.1f", size / 1024 / 1024)
            with path.open("a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(event) + "\n")
    except OSError as e:
        logger.warning("recommender.log_failed path=%s error=%s", path, e)
