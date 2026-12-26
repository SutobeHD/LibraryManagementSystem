"""Index over the own library: which tracks are longer versions of which?

Built per request from the loaded tracks (about 0.2 s for 5000, less once the titles are
in ``titles.parse``'s cache), so it never shows a stale answer after an import.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from app.external_track_match import Candidate

from . import titles
from .scoring import BAND_ORDER, LIBRARY, Score, score_candidate, seconds

#: Two files this close in length count as the same version.
SAME_LENGTH_S = 3.0


@dataclass(frozen=True)
class Hit:
    """A candidate that passed, with its score."""

    candidate: Candidate
    score: Score
    #: Further files with the same version and length.
    copies: int = 0


def rank(hits: Iterable[Hit]) -> list[Hit]:
    """Best first: band, points, then the longer one."""
    return sorted(
        hits,
        key=lambda h: (
            BAND_ORDER.get(h.score.band or "", 9),
            -h.score.score,
            -(h.candidate.duration_s or 0.0),
            h.candidate.source_id,
        ),
    )


def as_candidate(track: Mapping[str, Any]) -> Candidate:
    """Library track → candidate."""
    return Candidate(
        source=LIBRARY,
        source_id=str(track.get("ID") or ""),
        title=str(track.get("Title") or ""),
        artist=str(track.get("Artist") or ""),
        duration_s=seconds(track.get("TotalTime")) or None,
        raw={"BPM": track.get("BPM")},
    )


def _sorted_words(*texts: str) -> str:
    return " ".join(sorted({w for t in texts for w in t.split()}))


def _keys(parts: titles.TitleParts) -> set[str]:
    """Lookup keys: the title, and artist + title words for files without an artist tag."""
    keys: set[str] = set()
    for reading in parts.readings:
        if not reading.stem:
            continue
        keys.add("t:" + reading.stem)
        if reading.names:
            keys.update("w:" + _sorted_words(name, reading.stem) for name in reading.names)
        else:
            keys.add("w:" + _sorted_words(reading.stem))
    return keys


class LibraryIndex:
    """Own tracks by title key."""

    def __init__(self, tracks: Iterable[Mapping[str, Any]]) -> None:
        self._tracks: dict[str, Mapping[str, Any]] = {}
        self._by_key: dict[str, list[str]] = defaultdict(list)
        for track in tracks:
            tid = str(track.get("ID") or "")
            if not tid:
                continue
            self._tracks[tid] = track
            for key in _keys(_parse(track)):
                self._by_key[key].append(tid)

    def _related(self, parts: titles.TitleParts) -> list[Mapping[str, Any]]:
        ids = {tid: None for key in sorted(_keys(parts)) for tid in self._by_key.get(key, ())}
        return [self._tracks[tid] for tid in ids]

    def longer_versions(self, track: Mapping[str, Any]) -> list[Hit]:
        """Longer versions of ``track`` in the library, best first, copies collapsed."""
        own_id = str(track.get("ID") or "")
        hits = []
        for other in self._related(_parse(track)):
            candidate = as_candidate(other)
            if candidate.source_id == own_id:
                continue
            score = score_candidate(candidate, track)
            if score.band:
                hits.append(Hit(candidate, score))
        kept: list[Hit] = []
        for hit in rank(hits):
            twin = next((i for i, k in enumerate(kept) if same_length(k, hit)), None)
            if twin is None:
                kept.append(hit)
            else:
                kept[twin] = Hit(kept[twin].candidate, kept[twin].score, kept[twin].copies + 1)
        return kept

    def owned(self, candidate: Candidate) -> str | None:
        """ID of the library track that is this very version (same title, same length)."""
        length = seconds(candidate.duration_s)
        if not length:
            return None
        parts = titles.parse(candidate.title or "", candidate.artist or "")
        for track in self._related(parts):
            mine = _parse(track)
            if (
                abs(seconds(track.get("TotalTime")) - length) <= SAME_LENGTH_S
                and mine.variants == parts.variants
                and mine.remixer == parts.remixer
                and (not mine.names or bool(mine.names & parts.names))
            ):
                return str(track.get("ID"))
        return None


def _parse(track: Mapping[str, Any]) -> titles.TitleParts:
    return titles.parse(str(track.get("Title") or ""), str(track.get("Artist") or ""))


def same_length(a: Hit, b: Hit) -> bool:
    """Both lengths known and close enough to be one version."""
    x, y = a.candidate.duration_s, b.candidate.duration_s
    return x is not None and y is not None and abs(x - y) <= SAME_LENGTH_S
