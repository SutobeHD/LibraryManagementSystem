"""Strict "is this SoundCloud track already in the library?" check for playlist downloads.

Not the sync matcher (``SoundCloudSyncEngine``, fuzzy from 0.65): a wrong hit here means
the user never gets the track. So only an equal title AND an equal artist AND two known
lengths within ``LENGTH_TOLERANCE_S`` count, and only a local file that a SoundCloud stream
cannot beat (lossless, or at least ``MIN_GOOD_KBPS``), by what the file holds and by what it
was made from. Everything in doubt is a miss, and the caller downloads as before.
"""

from __future__ import annotations

import logging
import os
import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.quality_audit.origins import Origin

logger = logging.getLogger(__name__)

#: Both lengths known and at most this far apart.
LENGTH_TOLERANCE_S = 2.0
#: The best stream SoundCloud serves is 256 kbps AAC (Go+); at this rate it is no gain.
MIN_GOOD_KBPS = 256
#: The same for an MP3 rate estimated from size and length: Rekordbox keeps whole seconds, so
#: an MP3 256 comes out at 255. The next lower rate, 224, and a VBR V0 (~245) stay below.
MIN_GOOD_ESTIMATED_KBPS = 251
#: The same for AAC, whose rate is taken from size and length: a file made at 256 kbps comes
#: out a little lower or higher (248 and up in a real library, AAC 160 with a cover at 205).
MIN_GOOD_AAC_KBPS = 240
#: Part of its size an MP3 inside a WAV may lack: of one with a variable rate the header
#: holds an average or what the encoder aimed at.
LOSSY_WAV_SLACK = 0.03
#: Files whose row holds the PCM rate (1411/1536) whatever the file really has.
AAC_EXTS = frozenset({".m4a", ".mp4", ".aac"})
#: ``.m4a`` is not here: AAC or ALAC. ALAC passes on its real rate (``_checked``).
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


def _checked(hit: LibraryHit, origin: Origin | None) -> LibraryHit | None:
    """``hit`` with the rate its audio really has, or None when a stream may beat it.

    The row holds the PCM rate for AAC, for an MP3 inside a WAV and for a file converted
    from a lossy one. ``origin``: that lossy original; one of unknown rate is a miss. A WAV
    that cannot be read, holds no audio or ends before its row's length is a miss as well.
    """
    from app.quality_audit import probe, scanner  # only when a title matches

    path, ext = str(hit.path), hit.path.suffix.lower()
    if ext in AAC_EXTS:
        rate = scanner.aac_file_kbps({"path": path, "TotalTime": hit.length_s}) or 0
        if rate < MIN_GOOD_AAC_KBPS:
            return None
        hit = replace(hit, bitrate=rate)
    elif ext == ".wav":
        wav = probe.wav_audio(path)
        if wav is None:
            return None
        whole = wav.byte_rate * (hit.length_s - LENGTH_TOLERANCE_S)
        if wav.audio_bytes < whole * (1 - LOSSY_WAV_SLACK if wav.lossy else 1):
            return None
        if wav.lossy:
            rate = round(wav.audio_bytes * 8 / hit.length_s / 1000)
            if rate < MIN_GOOD_ESTIMATED_KBPS:
                return None
            hit = replace(hit, bitrate=rate, lossy_audio=True)
    elif not hit.lossless and hit.bitrate < MIN_GOOD_KBPS:
        return None
    if origin is None:
        return hit
    rate = origin.kbps or 0
    if rate < (MIN_GOOD_ESTIMATED_KBPS if origin.codec == "mp3" else MIN_GOOD_AAC_KBPS):
        return None
    # A lossless row may hold no rate at all.
    return replace(hit, bitrate=min(hit.bitrate or rate, rate), lossy_audio=True)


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
    """The library by (title, artist). Built once per playlist request, then only read.

    ``prepare`` opens the files that come into question, all at once in a thread; ``find``
    then answers on the event loop.
    """

    def __init__(self, tracks: Mapping[str, Any] | Iterable[Any]) -> None:
        self._by_key: dict[tuple[str, str], list[LibraryHit]] = {}
        #: Track id -> the hit by what its file holds, None when that is not good enough.
        self._judged: dict[str, LibraryHit | None] = {}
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

    def _near(self, title: object, artist: object, duration_ms: object) -> list[LibraryHit]:
        length = _number(duration_ms) / 1000
        key = _key(title, artist)
        if key is None or length <= 0:
            return []
        return [
            h for h in self._by_key.get(key, ()) if abs(h.length_s - length) <= LENGTH_TOLERANCE_S
        ]

    def _judge(self, hits: Iterable[LibraryHit]) -> bool:
        """Look into the files of ``hits`` not seen yet; whether there were any.

        The origins are brought up to date first (``origins.sync``): a record goes by the
        audio, so neither a purchased file in the place of a converted one nor a converted
        file with new tags or a new name counts as the other. A file that is not there now
        stays a miss, also when its drive comes back before ``find``.
        """
        new = {h.track_id: h for h in hits if h.track_id not in self._judged}
        if not new:
            return False
        from app.quality_audit import scanner, store

        self._judged.update(dict.fromkeys(new))
        try:
            there = {tid: h for tid, h in new.items() if os.path.isfile(h.path)}
            known = scanner.origins_now(
                [
                    {"ID": tid, "path": str(h.path), "TotalTime": h.length_s}
                    for tid, h in there.items()
                ]
            )
            for tid, h in there.items():
                self._judged[tid] = _checked(h, known.get(store.path_key(str(h.path))))
        except Exception as exc:  # as in from_db: what was not looked at is downloaded
            logger.warning("[SC-DL] library files not checked: %s", exc)
        return True

    def prepare(self, sc_tracks: Iterable[Mapping[str, Any]]) -> bool:
        """Judge the files ``find`` will ask for; whether there were any. Opens files: no event
        loop. ``sc_tracks`` are SoundCloud's own (``title``, ``artist``, ``duration`` in ms)."""
        return self._judge(
            h
            for t in sc_tracks
            for h in self._near(t.get("title"), t.get("artist"), t.get("duration"))
        )

    def find(self, *, title: str, artist: str, duration_ms: int | None) -> LibraryHit | None:
        """The library track to use instead of a download, or None: download."""
        near = self._near(title, artist, duration_ms)
        self._judge(near)
        hits = [h for h in (self._judged[n.track_id] for n in near) if h is not None]
        # Duplicates in the library: the best file, then the first id.
        hits.sort(key=lambda h: (not h.lossless, -h.bitrate, h.track_id))
        # A row whose file is gone would put a dead track into the playlist. Not Path.is_file:
        # that raises for a locked drive.
        return next((h for h in hits if os.path.isfile(h.path)), None)
