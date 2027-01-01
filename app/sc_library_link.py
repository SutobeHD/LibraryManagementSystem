"""Strict "is this SoundCloud track already in the library?" check for playlist downloads.

Not the sync matcher (``SoundCloudSyncEngine``, fuzzy from 0.65): a wrong hit here means
the user never gets the track. So only an equal title AND an equal artist AND two known
lengths within ``LENGTH_TOLERANCE_S`` count, and only a local file that a SoundCloud stream
cannot beat (lossless, or at least ``MIN_GOOD_KBPS``). Everything in doubt is a miss, and
the caller downloads as before.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: Both lengths known and at most this far apart.
LENGTH_TOLERANCE_S = 2.0
#: The best stream SoundCloud serves is 256 kbps AAC (Go+); at this rate it is no gain.
MIN_GOOD_KBPS = 256
#: The same for AAC, whose rate is taken from size and length: a file made at 256 kbps comes
#: out a little lower or higher (248 and up in a real library, AAC 160 with a cover at 205).
MIN_GOOD_AAC_KBPS = 240
#: Files whose row holds the PCM rate (1411/1536) whatever the file really has.
AAC_EXTS = frozenset({".m4a", ".mp4", ".aac"})
#: ``.m4a`` is not here: AAC or ALAC. ALAC passes on its real rate (``_with_real_rate``).
LOSSLESS_EXTS = frozenset({".wav", ".aif", ".aiff", ".flac"})

#: Typographic single/double quotes and en/em dash -> their ASCII form.
_TYPOGRAPHY = str.maketrans("\u2018\u2019\u201c\u201d\u2013\u2014", "''\"\"--")


@dataclass(frozen=True)
class LibraryHit:
    """One library track, with what the download task and the registry row show of it."""

    track_id: str
    path: Path
    length_s: float
    bitrate: int
    bpm: float | None
    key: str | None
    #: Lossy audio behind a lossless extension: an MP3 in a WAV, an AIFF made from an MP3.
    lossy_audio: bool = False

    @property
    def lossless(self) -> bool:
        return not self.lossy_audio and self.path.suffix.lower() in LOSSLESS_EXTS

    @property
    def good_enough(self) -> bool:
        if self.path.suffix.lower() in AAC_EXTS:
            return self.bitrate >= MIN_GOOD_AAC_KBPS
        return self.lossless or self.bitrate >= MIN_GOOD_KBPS


def _with_real_rate(hit: LibraryHit, limits: Mapping[str, int]) -> LibraryHit:
    """``hit`` with the rate its audio really has; 0, so not good enough, when unreadable.

    The row holds the PCM rate for AAC, for an MP3 inside a WAV and for a file converted
    from a lossy one. ``limits``: ``origins.limiting_kbps()``, the rate of those originals.
    """
    from app.quality_audit import probe, scanner, store  # only when a title matches

    path = str(hit.path)
    if hit.path.suffix.lower() in AAC_EXTS:
        rate = scanner.aac_file_kbps({"path": path, "TotalTime": hit.length_s})
        hit = replace(hit, bitrate=rate or 0)
    elif hit.lossless and probe.is_lossy_file(path):
        sig = probe.file_signature(path)
        rate = round(sig[0] * 8 / hit.length_s / 1000) if sig else 0
        hit = replace(hit, bitrate=rate, lossy_audio=True)
    limit = limits.get(store.path_key(path))
    if limit is None:
        return hit
    # A lossless row may hold no rate at all; a lossy one without a rate stays unknown.
    rate = min(hit.bitrate or limit, limit) if hit.lossless else min(hit.bitrate, limit)
    return replace(hit, bitrate=rate, lossy_audio=True)


def _norm(text: object) -> str:
    """Case, Unicode form, typographic quotes/dashes and runs of spaces do not count."""
    plain = unicodedata.normalize("NFKC", str(text or "")).translate(_TYPOGRAPHY)
    return re.sub(r"\s+", " ", plain).strip().casefold()


def _key(title: object, artist: object) -> tuple[str, str] | None:
    """(title, artist) normalised, or None when one is empty.

    SoundCloud titles often repeat the uploader ("LINIX - Track" by LINIX); that prefix
    goes, but only when it is exactly the artist.
    """
    name, who = _norm(title), _norm(artist)
    if who and name.startswith(f"{who} - "):
        name = name[len(who) + 3 :].strip()
    return (name, who) if name and who else None


def _number(value: object) -> float:
    try:
        return float(value or 0)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0


class LibraryIndex:
    """The library by (title, artist). Built once per playlist request, then only read."""

    def __init__(self, tracks: Mapping[str, Any] | Iterable[Any]) -> None:
        self._by_key: dict[tuple[str, str], list[LibraryHit]] = {}
        self._limits: dict[str, int] | None = None
        items = tracks.items() if isinstance(tracks, Mapping) else ()
        for tid, track in list(items):
            if not isinstance(track, Mapping):
                continue
            key = _key(track.get("Title") or track.get("Name"), track.get("Artist"))
            length = _number(track.get("TotalTime"))
            path = track.get("path")
            if key is None or length <= 0 or not path:
                continue
            self._by_key.setdefault(key, []).append(
                LibraryHit(
                    track_id=str(tid),
                    path=Path(str(path)),
                    length_s=length,
                    bitrate=int(_number(track.get("Bitrate"))),
                    bpm=_number(track.get("BPM")) or None,
                    key=str(track.get("Key") or "") or None,
                )
            )

    @classmethod
    def from_db(cls, db: Any) -> LibraryIndex:
        """Of the loaded library; empty (every lookup a miss) when none is loaded."""
        try:
            return cls(getattr(db, "tracks", None) or {})
        except Exception as exc:  # any backend; a download must not depend on this check
            logger.warning("[SC-DL] library lookup not available: %s", exc)
            return cls({})

    def _origin_limits(self) -> dict[str, int]:
        """Read with the first title that matches, then kept: one read per playlist."""
        if self._limits is None:
            from app.quality_audit import origins

            self._limits = origins.limiting_kbps()
        return self._limits

    def find(self, *, title: str, artist: str, duration_ms: int | None) -> LibraryHit | None:
        """The library track to use instead of a download, or None: download."""
        length = _number(duration_ms) / 1000
        key = _key(title, artist)
        if key is None or length <= 0:
            return None
        near = [
            h for h in self._by_key.get(key, ()) if abs(h.length_s - length) <= LENGTH_TOLERANCE_S
        ]
        if not near:
            return None
        hits = [
            h for h in (_with_real_rate(h, self._origin_limits()) for h in near) if h.good_enough
        ]
        # Duplicates in the library: the best file, then the first id.
        hits.sort(key=lambda h: (not h.lossless, -h.bitrate, h.track_id))
        # A row whose file is gone would put a dead track into the playlist.
        return next((h for h in hits if h.path.is_file()), None)
