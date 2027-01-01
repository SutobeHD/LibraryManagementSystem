"""
LibrarySource — uniform abstraction over Live (master.db) and XML modes.

Used by USB-sync to read tracks/playlists/cues regardless of mode.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from pathlib import Path

logger = logging.getLogger(__name__)


def _to_float(v, default: float = 0.0) -> float:
    """Best-effort float. Tolerates None/'' and non-numeric strings — a single
    malformed tag (e.g. BPM='n/a') must not raise and abort the whole
    iter_tracks() sync."""
    if v is None or v == "":
        return default
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _to_int(v, default: int = 0) -> int:
    """Best-effort int via _to_float (handles '5', '5.0', None, garbage)."""
    return int(_to_float(v, default))


def _xml_stars(v) -> int:
    """`Rating` of an XML library as 0-5 stars, the unit both stick databases store.

    Rekordbox's file counts 51 per star (0/51/../255); the app's own track table saves
    1-5 there as well, so both scales occur in one library.
    """
    rating = _to_int(v)
    return max(0, rating if rating <= 5 else min(5, round(rating / 51)))


class LibrarySource:
    """Common interface."""

    mode: str = ""

    def iter_tracks(self) -> Iterable[dict]:
        raise NotImplementedError

    def iter_playlists(self) -> Iterable[dict]:
        """yields {id, name, parent_id, type ('0'|'1'|'4'), track_ids: list}"""
        raise NotImplementedError

    def get_track(self, tid) -> dict | None:
        raise NotImplementedError

    def get_playlist_track_ids(self, pid) -> list[str]:
        raise NotImplementedError

    def get_rekordbox_anlz_dat(self, track: dict) -> Path | None:
        """The ``.DAT`` Rekordbox's own analysis wrote for this track, if the mode has one."""
        return None

    def get_anlz_sidecar_dir(self, track: dict) -> Path | None:
        """Directory with LMS-generated ANLZ files for the track (cache, then legacy)."""
        path = track.get("path")
        if not path:
            return None
        from .anlz_sidecar import legacy_sidecar_dir_for, sidecar_dir_for

        # The writer keys the folder on the RESOLVED path. Hashing the stored
        # string instead missed every sidecar whose path differs from it (`..`,
        # a relative path, letter case on Windows) and re-ran a full analysis.
        try:
            candidates = (sidecar_dir_for(Path(path)), legacy_sidecar_dir_for(Path(path)))
        except (OSError, ValueError) as exc:
            logger.debug("sidecar lookup skipped for %r: %s", path, exc)
            return None
        return next((c for c in candidates if c.exists()), None)


class XmlLibrarySource(LibrarySource):
    """Reads from RekordboxXMLDB."""

    mode = "xml"

    def __init__(self, xml_db):
        self.db = xml_db

    def iter_tracks(self) -> Iterable[dict]:
        for tid, t in list(self.db.tracks.items()):
            yield self._normalize(tid, t)

    def get_track(self, tid) -> dict | None:
        t = self.db.tracks.get(str(tid))
        return self._normalize(str(tid), t) if t else None

    def iter_playlists(self) -> Iterable[dict]:
        for p in self.db.playlists:
            pid = str(p.get("ID"))
            t_ids = [
                str(t.get("id") or t.get("TrackID")) for t in self.db.playlists_tracks.get(pid, [])
            ]
            yield {
                "id": pid,
                "name": p.get("Name", ""),
                "parent_id": p.get("ParentID", "ROOT"),
                "type": p.get("Type", "1"),
                "track_ids": t_ids,
                "smart_list": p.get("SmartList") if p.get("Type") == "4" else None,
            }

    def get_playlist_track_ids(self, pid) -> list[str]:
        pid = str(pid)
        return [str(t.get("id") or t.get("TrackID")) for t in self.db.playlists_tracks.get(pid, [])]

    @staticmethod
    def _normalize(tid: str, t: dict) -> dict:
        return {
            "id": tid,
            "title": t.get("Title") or "",
            "artist": t.get("Artist") or "",
            "album": t.get("Album") or "",
            "genre": t.get("Genre") or "",
            "label": t.get("Label") or "",
            "key": t.get("Key") or "",
            "bpm": _to_float(t.get("BPM")),
            "path": t.get("path") or "",
            "duration_ms": int(_to_float(t.get("TotalTime")) * 1000),
            "rating": _xml_stars(t.get("Rating")),
            "color_id": t.get("ColorID") or "",
            "comment": t.get("Comment") or "",
            "bitrate": _to_int(t.get("Bitrate")),
            "play_count": _to_int(t.get("PlayCount")),
            "release_year": _to_int(t.get("ReleaseYear")),
            "artwork": t.get("Artwork") or "",
            "beats": t.get("beatGrid") or [],
            "position_marks": t.get("positionMarks") or [],
        }


class LiveLibrarySource(LibrarySource):
    """Reads from rbox.MasterDb (Live mode)."""

    mode = "live"

    def __init__(self, live_db):
        self.live_db = live_db

    def iter_tracks(self) -> Iterable[dict]:
        for tid, t in list(self.live_db.tracks.items()):
            yield self._with_cues(str(tid), t)

    def get_track(self, tid) -> dict | None:
        t = self.live_db.tracks.get(str(tid))
        return self._with_cues(str(tid), t) if t else None

    def _with_cues(self, tid: str, t: dict) -> dict:
        """The normalised track plus its cues (`usb_cues.track_cues` reads both keys).

        `cues_failed`: the library could not load them, so "no cues" proves nothing. In
        the mirror fallback that includes a track without a mirror row: Rekordbox may
        never have written it (`LiveRekordboxDB._load_cues`).
        `cues_time`: the newest cue edit (epoch seconds), None when the library has none.
        """
        state = getattr(self.live_db, "cue_source", None)
        failed = state in (None, "failed") or (
            state == "mirror"
            and not t.get("Cues")
            and tid not in getattr(self.live_db, "cue_mirror_ids", ())
        )
        return {
            **self._normalize(tid, t),
            "cues": t.get("Cues") or [],
            "cues_failed": failed or tid in getattr(self.live_db, "cue_failed_ids", ()),
            "cues_time": getattr(self.live_db, "cue_times", {}).get(tid),
        }

    def iter_playlists(self) -> Iterable[dict]:
        for p in self.live_db.playlists:
            pid = str(p.get("ID"))
            tracks = (
                self.live_db.get_playlist_tracks(pid)
                if hasattr(self.live_db, "get_playlist_tracks")
                else []
            )
            yield {
                "id": pid,
                "name": p.get("Name", ""),
                "parent_id": p.get("ParentID") or "ROOT",
                "type": p.get("Type", "1"),
                "track_ids": [str(t.get("id") or t.get("ID")) for t in tracks],
                "smart_list": p.get("SmartList") if p.get("Type") == "4" else None,
            }

    def get_playlist_track_ids(self, pid) -> list[str]:
        if hasattr(self.live_db, "get_playlist_tracks"):
            return [
                str(t.get("id") or t.get("ID")) for t in self.live_db.get_playlist_tracks(str(pid))
            ]
        return []

    def get_rekordbox_anlz_dat(self, track: dict) -> Path | None:
        """The ``.DAT`` at the AnalysisDataPath master.db records, when it is on disk.

        Via ``anlz_safe.resolve_anlz_dat``: rbox's own path helpers abort the process
        for a row without a path.
        """
        tid = track.get("id")
        master = getattr(self.live_db, "db", None)
        if not tid or master is None:
            return None
        from .anlz_safe import resolve_anlz_dat

        dat = resolve_anlz_dat(master, str(tid))
        if not dat:
            return None
        try:
            return Path(dat) if Path(dat).is_file() else None
        except OSError as exc:
            logger.debug("rekordbox ANLZ lookup skipped for %s: %s", tid, exc)
            return None

    @staticmethod
    def _normalize(tid: str, t: dict) -> dict:
        # TotalTime in seconds (<10000) → ms; an already-ms value (TotalTime in
        # ms, or duration_ms) is kept as-is. The 10000 threshold is applied to the
        # RESOLVED duration so a duration_ms-only track is no longer multiplied by
        # 1000 (the guard previously tested TotalTime, which was None -> x1000 bug).
        dur = _to_float(t.get("TotalTime")) or _to_float(t.get("duration_ms"))
        dur_ms = int(dur * 1000) if dur < 10000 else int(dur)
        return {
            "id": tid,
            "title": t.get("Title") or t.get("title") or "",
            "artist": t.get("Artist") or t.get("artist") or "",
            "album": t.get("Album") or t.get("album") or "",
            "genre": t.get("Genre") or t.get("genre") or "",
            "label": t.get("Label") or t.get("label") or "",
            "key": t.get("Key") or t.get("key") or "",
            "bpm": _to_float(t.get("BPM") or t.get("bpm")),
            "path": t.get("path") or t.get("folder_path") or "",
            "duration_ms": dur_ms,
            "rating": _to_int(t.get("Rating")),
            "color_id": t.get("ColorID") or "",
            "comment": t.get("Comment") or "",
            "bitrate": _to_int(t.get("Bitrate") or t.get("BitRate")),
            "play_count": _to_int(t.get("PlayCount")),
            "release_year": _to_int(t.get("ReleaseYear")),
            "artwork": t.get("Artwork") or "",
            "beats": t.get("beatGrid") or [],
            "position_marks": t.get("positionMarks") or [],
        }


def from_db(db_wrapper) -> LibrarySource:
    """Factory: pick correct source from DBWrapper."""
    if db_wrapper.mode == "live" and getattr(db_wrapper, "live_db", None):
        return LiveLibrarySource(db_wrapper.live_db)
    return XmlLibrarySource(db_wrapper.xml_db)
