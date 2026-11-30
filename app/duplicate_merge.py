"""Merge duplicate library tracks into one master track (XML library).

Used by ``POST /api/duplicates/merge`` (DuplicateView) and ``/api/tools/duplicates/merge``
(+ ``merge-all``). The routes refuse a live Rekordbox library before calling in: rbox 0.1.7
cannot delete a ``djmdContent`` row.

The merge routes used to read ``TrackID``/``track_id``, keys no library track dict has, so
they removed nothing and still answered ok; ``merge-all`` deleted without moving playlist
entries, so a playlist lost the song.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from typing import Any

logger = logging.getLogger(__name__)


def track_id(track: Mapping[str, Any]) -> str:
    """Library id of a track dict: live ``ID``, XML ``id``, raw XML ``TrackID``."""
    return str(track.get("ID") or track.get("id") or track.get("TrackID") or "")


def _play_count(track: Mapping[str, Any]) -> int:
    try:
        return int(track.get("PlayCount") or 0)
    except (TypeError, ValueError):
        return 0


def merge_tracks(
    db: Any, keep_id: str, remove_ids: Iterable[str], merge_play_counts: bool = False
) -> dict[str, Any]:
    """Fold ``remove_ids`` into ``keep_id``: playlist entries, play counts, then delete.

    In every normal playlist holding a removed track the master takes the removed
    track's position (unless the master is already in that playlist). A removed id that
    is unknown, equal to ``keep_id`` or listed twice is skipped. Raises ``KeyError`` when
    ``keep_id`` is not in the library. Caller holds ``db_lock`` and saves afterwards.
    """
    keep_id = str(keep_id)
    tracks = db.tracks
    master = tracks.get(keep_id)
    if master is None:
        raise KeyError(keep_id)

    playlists = [p for p in db.playlists if str(p.get("Type", "1")) == "1"]
    removed: list[str] = []
    moved = 0
    merged_play_count = _play_count(master)
    for rid in dict.fromkeys(str(r) for r in remove_ids):
        dup = tracks.get(rid)
        if rid == keep_id or dup is None:
            continue
        dup_plays = _play_count(dup)
        for pl in playlists:
            pid = str(pl.get("ID", ""))
            ids = [track_id(t) for t in db.active_db.get_playlist_tracks(pid)]
            if rid not in ids or keep_id in ids:
                continue
            if db.add_track_to_playlist(pid, keep_id):
                db.reorder_playlist_track(pid, keep_id, ids.index(rid))
                moved += 1
        if db.delete_track(rid):
            removed.append(rid)
            if merge_play_counts:
                merged_play_count += dup_plays
        else:
            logger.warning("op=merge_tracks delete refused tid=%s", rid)

    if merge_play_counts and removed:
        master["PlayCount"] = merged_play_count
    logger.info(
        "op=merge_tracks keep=%s removed=%d playlist_entries_moved=%d",
        keep_id,
        len(removed),
        moved,
    )
    return {
        "removed": len(removed),
        "removed_ids": removed,
        "playlist_entries_moved": moved,
        "merged_play_count": merged_play_count,
    }
