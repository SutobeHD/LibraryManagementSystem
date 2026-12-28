"""SoundCloud side of the recommender: which SoundCloud track is the seed, what does
SoundCloud list next to it, and which of those tracks are already in the library.

Read only. The token is handed in per call and goes to ``app/soundcloud_api.py`` alone; it
is never stored, logged or part of a cache key. Ranking: ``app/recommender.py``. HTTP
side: ``app/recommender_routes.py``.
"""

from __future__ import annotations

import re
import threading
import time
import unicodedata
from collections.abc import Mapping
from typing import Any

from app import download_registry, soundcloud_api
from app.artist_store.catalogue import (
    TOKEN_OVERLAP_FLOOR,
    derivation_key,
    normalize_isrc,
    title_stems,
    token_overlap,
)
from app.external_track_match import LENGTH_TOLERANCE_S, LocalTrackIndex
from app.recommender import TrackFeatures, bpm_or_none, to_camelot

#: Related lists and name searches are asked again after this time.
CACHE_TTL_S = 300.0
CACHE_MAX_ENTRIES = 128
#: Names this similar are the same recording (version and length must agree as well).
OWNED_THRESHOLD = 0.85
#: A library track without an artist needs the same title and this close a length.
NO_ARTIST_TOLERANCE_S = 3.0
_SEARCH_RESULTS = 20

_SC_PATH = re.compile(r"soundcloud:tracks:\d+", re.ASCII)
_ARTIST_SPLIT = re.compile(r"[,;/&+]|\s(?:x|vs\.?|feat\.?|ft\.?|and|und)\s", re.IGNORECASE)
_NON_WORD = re.compile(r"[\W_]+")
#: Artist fields hold leftovers such as "Mischluft, Extended Mix"; these words name nobody.
_NO_NAME = frozenset(
    [
        "bootleg",
        "club",
        "dl",
        "download",
        "dub",
        "edit",
        "extended",
        "free",
        "master",
        "mix",
        "official",
        "original",
        "premiere",
        "radio",
        "remaster",
        "remastered",
        "remix",
        "rework",
        "version",
        "vip",
    ]
)
_TAGS = re.compile(r'"([^"]+)"|(\S+)')


class _Cache:
    """Small thread-safe store; entries expire, the oldest goes first when it is full."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: dict[Any, tuple[float, Any]] = {}

    def get(self, key: Any) -> tuple[Any] | None:
        """The stored value in a 1-tuple, so that a stored None is told from a miss."""
        with self._lock:
            stored = self._entries.get(key)
        return (stored[1],) if stored and time.monotonic() - stored[0] < CACHE_TTL_S else None

    def put(self, key: Any, value: Any) -> None:
        with self._lock:
            self._entries.pop(key, None)
            while len(self._entries) >= CACHE_MAX_ENTRIES:
                del self._entries[next(iter(self._entries))]
            self._entries[key] = (time.monotonic(), value)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


cache = _Cache()


# --- Same recording? ----------------------------------------------------------------


def _words(text: str) -> str:
    """Lower case words with single spaces and no accents, padded for whole-word search."""
    plain = unicodedata.normalize("NFD", text)
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    return f" {_NON_WORD.sub(' ', plain.casefold()).strip()} "


def _names_artist(artist: str, text: str) -> bool:
    """Whether ``text`` names one of the artists; a single letter is no evidence."""
    haystack = _words(text)
    names = map(_words, _ARTIST_SPLIT.split(artist))
    return any(len(n) > 3 and n in haystack and not _NO_NAME.issuperset(n.split()) for n in names)


def _seconds(row: Mapping[str, Any]) -> float:
    try:
        return max(float(row.get("TotalTime") or 0), 0.0)
    except (TypeError, ValueError):
        return 0.0


class LibraryMatcher:
    """Finds the library track that is the same recording as a SoundCloud track.

    An equal title is not enough: related tracks come from any artist, and short titles
    repeat. The version (remix, edit) has to agree, the length too when both are known,
    and one side has to name the artist of the other.
    """

    def __init__(self, tracks: Mapping[str, Mapping[str, Any]]) -> None:
        self._tracks = {str(tid): t for tid, t in list(tracks.items())}
        self._names = LocalTrackIndex(self._tracks)
        self._by_isrc: dict[str, str] = {}
        self._by_path: dict[str, str] = {}
        self._by_stem: dict[str, list[str]] = {}
        for tid, t in self._tracks.items():
            if isrc := normalize_isrc(t.get("ISRC")):
                self._by_isrc.setdefault(isrc, tid)
            if _SC_PATH.fullmatch(path := t.get("path") or ""):
                self._by_path.setdefault(path, tid)
            for stem in title_stems(t.get("Title") or "", (t.get("Artist") or "",)):
                self._by_stem.setdefault(stem, []).append(tid)

    def find(self, track: Mapping[str, Any]) -> str | None:
        """Library id for a ``SC_TRACK_FIELDS`` dict, or None."""
        exact = self._by_path.get(track["sc_id"]) or self._by_isrc.get(
            normalize_isrc(track["isrc"])
        )
        if exact:
            return exact
        title, uploader = track["title"], track["uploader_name"]
        seconds = track["duration_ms"] / 1000
        stems = title_stems(title, (uploader,))
        for stem in stems:
            for tid in self._by_stem.get(stem, ()):
                if self._same_version(tid, title, seconds) and self._same_artist(tid, track):
                    return tid
        tid, score = self._names.best_match(title, uploader, seconds)
        if tid is None or score < OWNED_THRESHOLD:
            return None
        row = self._tracks[tid]
        own = title_stems(row.get("Title") or "", (row.get("Artist") or "",))
        close = any(token_overlap(a, b) >= TOKEN_OVERLAP_FLOOR for a in stems for b in own)
        same = close and self._same_version(tid, title, seconds) and self._same_artist(tid, track)
        return tid if same else None

    def _same_version(self, tid: str, title: str, seconds: float) -> bool:
        row = self._tracks[tid]
        own = _seconds(row)
        if own and seconds and abs(own - seconds) > LENGTH_TOLERANCE_S:
            return False
        return derivation_key(row.get("Title") or "") == derivation_key(title)

    def _same_artist(self, tid: str, track: Mapping[str, Any]) -> bool:
        row = self._tracks[tid]
        title, artist = row.get("Title") or "", row.get("Artist") or ""
        uploader = track["uploader_name"]
        if _names_artist(artist, f"{uploader} | {track['title']}"):
            return True
        if _names_artist(uploader, f"{artist} | {title}"):
            return True
        own, other = _seconds(row), track["duration_ms"] / 1000
        return bool(
            not artist.strip() and own and other and abs(own - other) <= NO_ARTIST_TOLERANCE_S
        )


def owned_ids(
    related: list[dict[str, Any]], tracks: Mapping[str, Mapping[str, Any]]
) -> dict[str, str]:
    """``sc_id`` -> library id for the related tracks that are already in the library."""
    numbers = {t["sc_id"]: t["sc_id"].rpartition(":")[2] for t in related}
    downloaded = download_registry.local_track_ids(numbers.values())
    matcher = LibraryMatcher(tracks)
    out = {}
    for track in related:
        tid = downloaded.get(numbers[track["sc_id"]])
        if tid is None or tid not in tracks:  # deleted from the library since
            tid = matcher.find(track)
        if tid is not None:
            out[track["sc_id"]] = tid
    return out


# --- Reads from SoundCloud ----------------------------------------------------------


def seed_sc_id(seed_id: str, row: Mapping[str, Any], token: str) -> str | None:
    """SoundCloud id of a library track; None when SoundCloud has no matching track.

    A SoundCloud streaming row carries it, a download of this app is in the registry. Any
    other track costs one name search, and only the same recording counts as found.
    """
    path = row.get("path") or ""
    if _SC_PATH.fullmatch(path):
        return path
    known = f"soundcloud:tracks:{download_registry.sc_track_id_for(seed_id)}"
    if _SC_PATH.fullmatch(known):
        return known
    title, artist = (row.get("Title") or "").strip(), (row.get("Artist") or "").strip()
    if not title:
        return None
    key = ("seed", seed_id, title, artist)
    if hit := cache.get(key):
        return hit[0]
    found = soundcloud_api.search_tracks(
        f"{artist} {title}",
        token,
        max_items=_SEARCH_RESULTS,
        budget=soundcloud_api.CallBudget(limit=1, label="recommend_seed"),
    )
    matcher = LibraryMatcher({seed_id: row})
    sc_id = next((t["sc_id"] for t in found if matcher.find(t)), None)
    cache.put(key, sc_id)
    return sc_id


def related_tracks(sc_id: str, token: str) -> list[dict[str, Any]]:
    """What SoundCloud lists next to ``sc_id``, in its order. Empty when the track is gone.

    Always the full page: the caller drops owned tracks before it cuts to its limit.
    """
    key = ("related", sc_id)
    if hit := cache.get(key):
        return hit[0]
    try:
        tracks = soundcloud_api.get_related_tracks(
            sc_id, token, limit=soundcloud_api.SC_RELATED_LIMIT
        )
    except soundcloud_api.NotFoundError:  # logged by the client
        tracks = []
    tracks = list({t["sc_id"]: t for t in tracks}.values())
    cache.put(key, tracks)
    return tracks


def features(track: Mapping[str, Any], seed_genre: str) -> TrackFeatures:
    """The rule inputs of a SoundCloud track. BPM and key only where the uploader set them.

    The genre of the seed counts as met when it is one of the track's tags.
    """
    tags = {(a or b).casefold() for a, b in _TAGS.findall(track["tag_list"])}
    return TrackFeatures(
        id=track["sc_id"],
        title=track["title"],
        artist=track["uploader_name"],
        bpm=bpm_or_none(track["bpm"]),
        camelot=to_camelot(track["key_signature"]),
        genre=seed_genre if seed_genre.casefold() in tags else track["genre"].strip(),
        streaming=True,
    )
