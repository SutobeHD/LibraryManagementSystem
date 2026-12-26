"""Scores one candidate against one library track: same recording, only longer?

Two steps. First the knock-out rules: another person's remix, a live / sped-up /
instrumental version, another artist, a length that is not longer. What is left gets
points for artist, title, length and version name (``Weights``) and lands in a band.

The numbers are NOT calibrated: they follow the plan's sketch, the hand-labelled gold set
(``tests/fixtures/extended_finder_gold.jsonl``) is still empty. ``CALIBRATED`` says so and
the routes pass it on. A calibration run may drop a ``scoring_weights.json`` next to this
file; without one the defaults below apply.
"""

from __future__ import annotations

import json
import logging
import math
from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields, replace
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from app.external_track_match import Candidate

from . import titles

logger = logging.getLogger("EXTENDED_FINDER")

Band = Literal["high", "medium", "low"]
BAND_ORDER: dict[str, int] = {"high": 0, "medium": 1, "low": 2}

LIBRARY = "library"
SOUNDCLOUD = "soundcloud"

WEIGHTS_FILE = Path(__file__).with_name("scoring_weights.json")


@dataclass(frozen=True)
class Weights:
    """Points per signal, band limits and length rules (seconds)."""

    artist: float = 0.40
    artist_unknown: float = 0.20
    title: float = 0.30
    length: float = 0.10
    version_name: float = 0.20
    original_name: float = 0.10
    #: Taken off when the BPM of both files is known and does not fit.
    tempo_penalty: float = 0.20
    band_high: float = 0.85
    band_medium: float = 0.65
    band_low: float = 0.45
    #: A longer version is at least this much longer, absolute and relative.
    min_gain_s: float = 30.0
    min_gain_ratio: float = 1.12
    #: Longer than this, or than this many times the track, is a set, not a version.
    max_length_s: float = 1200.0
    max_gain_ratio: float = 4.0
    #: Title similarity below which two titles are different songs.
    min_title_ratio: float = 0.90
    calibrated: bool = False


DEFAULT_WEIGHTS = Weights()


class WeightsError(ValueError):
    """``scoring_weights.json`` cannot be used."""


def load_weights(path: Path = WEIGHTS_FILE) -> Weights:
    """Weights from a calibration run, or the defaults when there is no file.

    Raises:
        WeightsError: unreadable JSON, an unknown key or a value that is no number.
    """
    if not path.is_file():
        return DEFAULT_WEIGHTS
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise WeightsError(f"{path.name}: {exc}") from exc
    known = {f.name for f in fields(Weights)}
    if not isinstance(raw, dict) or set(raw) - known:
        raise WeightsError(f"{path.name}: unknown keys")
    for key, value in raw.items():
        if key == "calibrated":
            ok = isinstance(value, bool)
        else:
            ok = isinstance(value, (int, float)) and not isinstance(value, bool)
            ok = ok and math.isfinite(value)
        if not ok:
            raise WeightsError(f"{path.name}: {key} is not usable")
    weights = replace(DEFAULT_WEIGHTS, **raw)
    if not weights.band_high >= weights.band_medium >= weights.band_low:
        raise WeightsError(f"{path.name}: bands are not in order")
    logger.info("op=score_calibration_load calibrated=%s", weights.calibrated)
    return weights


@lru_cache(maxsize=1)
def active_weights() -> Weights:
    """The weights in use; a broken file is logged and the defaults apply."""
    try:
        return load_weights()
    except WeightsError as exc:
        logger.error("op=score_calibration_load state=failed err=%s", exc)
        return DEFAULT_WEIGHTS


@dataclass(frozen=True)
class Score:
    """Result for one candidate. ``band`` None = no longer version; ``reason`` says why."""

    score: float
    band: Band | None
    reason: str
    gain_s: float | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _no(reason: str, gain_s: float | None = None) -> Score:
    return Score(0.0, None, reason, gain_s)


def seconds(value: Any) -> float:
    """A length in seconds, 0.0 when missing or not a usable number."""
    try:
        number = float(value or 0)
    except (TypeError, ValueError):
        return 0.0
    return number if math.isfinite(number) and number > 0 else 0.0


def clock(value: float) -> str:
    """``195`` → ``3:15``."""
    total = round(abs(value))
    return f"{total // 60}:{total % 60:02d}"


#: Titles that name no song. Without a matching artist they say nothing.
_GENERIC_TITLES = frozenset(
    {"unknown", "untitled", "edit", "mix", "remix", "track", "intro", "outro", "id", "audio", "new"}
)


@dataclass(frozen=True)
class _Identity:
    artist_known: bool
    title_ratio: float


def _digits(stem: str) -> list[str]:
    return sorted(w for w in stem.split() if any(c.isdigit() for c in w))


def _identity(mine: titles.TitleParts, theirs: titles.TitleParts, floor: float) -> _Identity | None:
    """Best agreement over all readings. None = another song or another artist."""
    best: _Identity | None = None
    for a in mine.readings:
        for b in theirs.readings:
            hit = _pair(a, b, floor)
            if hit and (best is None or _rank(hit) > _rank(best)):
                best = hit
    return best


def _rank(hit: _Identity) -> tuple[bool, float]:
    return hit.artist_known, hit.title_ratio


def _artist_inside_title(bare: titles.Reading, named: titles.Reading) -> bool:
    """``Gigi D'Agostino Campane`` without an artist tag = that artist, that title."""
    extra = bare.bag - named.bag
    return bool(extra) and named.bag < bare.bag and extra == titles.name_words(named.names)


def _pair(a: titles.Reading, b: titles.Reading, floor: float) -> _Identity | None:
    if not a.stem or not b.stem:
        return None
    if a.names and b.names and not a.names & b.names:
        return None
    if a.names and b.names:
        known = True
    else:
        if not a.names and b.names and _artist_inside_title(a, b):
            return _Identity(True, 1.0)
        if not b.names and a.names and _artist_inside_title(b, a):
            return _Identity(True, 1.0)
        known = False
        if a.stem in _GENERIC_TITLES or b.stem in _GENERIC_TITLES or a.stem.isdigit():
            return None
    if a.stem == b.stem:
        return _Identity(known, 1.0)
    if _digits(a.stem) != _digits(b.stem):
        return None
    ratio = SequenceMatcher(None, a.stem, b.stem).ratio()
    return _Identity(known, ratio) if ratio >= floor else None


def _tempo_differs(bpm_a: float, bpm_b: float) -> bool:
    """More than 4 % apart, also when one file is counted at half or double time."""
    if not bpm_a or not bpm_b:
        return False
    ratio = bpm_a / bpm_b
    return all(abs(ratio * factor - 1.0) > 0.04 for factor in (0.5, 1.0, 2.0))


def _variant_note(mine: titles.TitleParts, theirs: titles.TitleParts) -> str:
    extra = theirs.variants - mine.variants
    if extra:
        words = {"altered": "sped up, slowed down or otherwise altered", "live": "a live version"}
        words["preview"] = "only a preview"
        return "It is " + ", ".join(words.get(v, f"a {v} version") for v in sorted(extra)) + "."
    return "Your track is another variant (" + ", ".join(sorted(mine.variants)) + ")."


def score_candidate(
    candidate: Candidate,
    library_track: Mapping[str, Any],
    *,
    weights: Weights | None = None,
) -> Score:
    """Is ``candidate`` a longer version of ``library_track``? Never raises on bad tags."""
    w = weights or active_weights()
    mine = titles.parse(
        str(library_track.get("Title") or ""), str(library_track.get("Artist") or "")
    )
    theirs = titles.parse(candidate.title or "", candidate.artist or "")

    same = _identity(mine, theirs, w.min_title_ratio)
    if same is None:
        return _no("Another song or another artist.")
    if mine.variants != theirs.variants:
        return _no(_variant_note(mine, theirs))
    if mine.remixer != theirs.remixer or mine.derived != theirs.derived:
        return _no("A remix or edit by someone else.")

    my_s = seconds(library_track.get("TotalTime"))
    their_s = seconds(candidate.duration_s)
    gain = their_s - my_s if my_s and their_s else None
    named_long = theirs.length_kind == "long"
    if their_s > w.max_length_s:
        return _no("Too long for one track, looks like a set.", gain)
    if gain is not None:
        if gain < w.min_gain_s or their_s < my_s * w.min_gain_ratio:
            return _no("Not longer than your track.", gain)
        if their_s > my_s * w.max_gain_ratio:
            return _no("Too long for a version of this track.", gain)
    elif not named_long or mine.length_kind == "long":
        return _no("The length is unknown, so nothing shows that it is longer.")
    if theirs.length_kind == "short" and mine.length_kind != "short":
        return _no("It is called a short version.", gain)

    return _points(w, mine, theirs, same, gain, their_s, library_track, candidate)


def _points(
    w: Weights,
    mine: titles.TitleParts,
    theirs: titles.TitleParts,
    same: _Identity,
    gain: float | None,
    their_s: float,
    library_track: Mapping[str, Any],
    candidate: Candidate,
) -> Score:
    score = w.artist if same.artist_known else w.artist_unknown
    said = ["same artist" if same.artist_known else "artist not known for both"]
    score += w.title * same.title_ratio
    said.append("same title" if same.title_ratio == 1.0 else "nearly the same title")
    if mine.remixer:
        said.append("same remix or edit")
    if gain is not None:
        score += w.length
        said.append(f"{clock(gain)} longer")
    else:
        said.append("length unknown")
    if theirs.length_kind == "long":
        score += w.version_name
        said.append("named as a long version")
    elif theirs.length_kind == "original":
        score += w.original_name
        said.append("named as the original mix")

    capped = gain is None or same.title_ratio < 1.0
    if mine.unnamed_edit:
        capped = True
        said.append("the title does not say who made the edit")
    if (
        candidate.source == SOUNDCLOUD
        and not titles.split_names(candidate.artist or "") & mine.names
    ):
        capped = True
        said.append("uploaded by someone else")
    if _tempo_differs(seconds(library_track.get("BPM")), seconds((candidate.raw or {}).get("BPM"))):
        score -= w.tempo_penalty
        capped = True
        said.append("but another tempo")

    score = round(min(max(score, 0.0), 1.0), 3)
    band: Band | None = None
    if score >= w.band_high:
        band = "medium" if capped else "high"
    elif score >= w.band_medium:
        band = "medium"
    elif score >= w.band_low:
        band = "low"
    text = ", ".join(said)
    return Score(score, band, text[0].upper() + text[1:] + ".", gain)
