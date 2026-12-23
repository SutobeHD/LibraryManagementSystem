"""Merge duplicates in a live Rekordbox library without deleting anything, with undo.

rbox 0.1.7 cannot delete a ``djmdContent`` row, so the duplicate stays in the library:
its playlist entries go to the kept track, its plays are added there, and its comment
gets the ``[Duplicate]`` marker (deleting it is the user's step, in Rekordbox). Audio
files are never touched, no tag is written.

rbox commits every call on its own. One merge therefore runs as a list of small,
reversible writes (:class:`_PlaylistStep`, :class:`_ContentWrite`), each read back; when
one fails the finished ones are taken back in reverse. Before the first write the plan
goes into the shared undo log (``metadata_fixer_log.db``, run kind ``duplicate_merge``),
and the first merge per library and session takes a ``master.db`` snapshot.

Measured on a library copy (rbox 0.1.7): ``create_playlist_song(pid, cid, n)`` takes
n = 1..len+1 and moves the rest down, ``delete_playlist_song(row)`` moves the rest up,
both refuse nothing but unknown ids. A deleted entry comes back as a new row (new ID,
same playlist / position / track). ``update_content`` skips ``None``, so a NULL comment
or play count comes back as '' / 0. Entries on playlist folders cannot be written.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from itertools import pairwise
from pathlib import Path
from typing import Any

from app import phrase_db_writer as snapshots
from app.metadata_fixer import schema as undo_log

logger = logging.getLogger(__name__)

#: ``runs.note`` kind; the metadata fixer and the artist merge skip foreign kinds.
RUN_KIND = "duplicate_merge"
#: In front of the duplicate's comment. No colour: the user's colour labels carry his own
#: names and feed smart playlists.
MARKER = "[Duplicate]"
SNAPSHOT_MARKER = ".dupmergebak-"
SNAPSHOT_KEEP = 3

_ENTITY_PLAYLIST = "playlist"
_ACTIVE = (undo_log.RUN_COMPLETED, undo_log.RUN_IN_PROGRESS, undo_log.RUN_REVERT_PARTIAL)
#: djmdPlaylist.Attribute: 0 playlist, 1 folder, 4 smart playlist.
_PLAYLIST, _FOLDER, _SMART = 0, 1, 4

#: Library path -> snapshot taken before this session's first merge. Guarded by db_lock().
_session_snapshot: dict[str, str] = {}


class MergeError(RuntimeError):
    """Refused before any write; the message is meant for the user."""


class UndoConflict(MergeError):
    """Rows changed since the merge. ``can_skip``: the rest can still be undone."""

    def __init__(self, conflicts: list[str], can_skip: bool = True) -> None:
        super().__init__("Changed since the merge: " + "; ".join(conflicts))
        self.conflicts = conflicts
        self.can_skip = can_skip


class WriteFailed(RuntimeError):
    """A library write failed half way. ``restored``: the library is as it was before."""

    def __init__(self, message: str, restored: bool) -> None:
        super().__init__(message)
        self.restored = restored


# ---------------------------------------------------------------- reversible writes


def _rows(mdb: Any, pid: str) -> list[tuple[str, str]]:
    """``[(row id, content id)]`` of one playlist in track order, read from the library."""
    rows = sorted(mdb.get_playlist_songs(pid), key=lambda r: int(r.track_no or 0))
    return [(str(r.id), str(r.content_id)) for r in rows]


def _content(mdb: Any, cid: str) -> Any:
    row = mdb.get_content_by_id(cid)
    if row is None:
        raise LookupError(f"track {cid} is not in the library")
    return row


@dataclass(frozen=True)
class _PlaylistStep:
    """One entry in or out: the playlist goes from ``before`` to ``after`` (content ids)."""

    pid: str
    before: list[str]
    after: list[str]

    def apply(self, mdb: Any) -> None:
        rows = _rows(mdb, self.pid)
        order = [cid for _, cid in rows]
        if order == self.after:
            return
        if order != self.before:
            raise RuntimeError(f"playlist {self.pid} is not in the planned order")
        longer = max(self.before, self.after, key=len)
        shorter = min(self.before, self.after, key=len)
        at = next((i for i, cid in enumerate(shorter) if cid != longer[i]), len(shorter))
        if longer is self.after:
            mdb.create_playlist_song(self.pid, longer[at], at + 1)
        else:
            mdb.delete_playlist_song(rows[at][0])
        if [cid for _, cid in _rows(mdb, self.pid)] != self.after:
            raise RuntimeError(f"playlist {self.pid} reads back in another order")

    def reversed(self) -> _PlaylistStep:
        return _PlaylistStep(self.pid, self.after, self.before)


def _same(a: Any, b: Any) -> bool:
    """Equal column values; NULL, '' and 0 are one value (rbox cannot write NULL)."""
    return (a or None) == (b or None)


@dataclass(frozen=True)
class _ContentWrite:
    """One djmdContent column: ``commnt`` or ``dj_play_count`` from ``before`` to ``after``."""

    cid: str
    attr: str
    before: Any
    after: Any

    def apply(self, mdb: Any) -> None:
        row = _content(mdb, self.cid)
        current = getattr(row, self.attr)
        if _same(current, self.after):
            return
        if not _same(current, self.before):
            raise RuntimeError(f"{self.attr} of track {self.cid} is not the planned value")
        empty: Any = "" if self.attr == "commnt" else 0
        setattr(row, self.attr, self.after or empty)
        mdb.update_content(row)
        if not _same(getattr(_content(mdb, self.cid), self.attr), self.after):
            raise RuntimeError(f"{self.attr} of track {self.cid} reads back differently")

    def reversed(self) -> _ContentWrite:
        return _ContentWrite(self.cid, self.attr, self.after, self.before)


_Write = _PlaylistStep | _ContentWrite


def _run_writes(mdb: Any, writes: Sequence[_Write], what: str) -> None:
    """Apply ``writes`` in order; on any failure take them back, then raise WriteFailed.

    ``BaseException``: an rbox panic is none of ``Exception``.
    """
    started: list[_Write] = []
    try:
        for write in writes:
            started.append(write)  # before the call: rbox may commit and still raise
            write.apply(mdb)
    except BaseException as exc:
        logger.error("op=%s status=failed err=%s", what, exc, exc_info=True)
        stuck = 0
        for write in reversed(started):
            try:
                write.reversed().apply(mdb)
            except BaseException as undo_exc:
                stuck += 1
                logger.error("op=%s take_back=failed write=%r err=%s", what, write, undo_exc)
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        raise WriteFailed(what, restored=not stuck) from exc


# --------------------------------------------------------------------------- plan


@dataclass(frozen=True)
class _PlaylistPlan:
    """``states``: the content-id orders from before the merge to merged, one step apart."""

    pid: str
    name: str
    rows: list[tuple[str, str]]
    states: list[list[str]]

    def steps(self) -> list[_PlaylistStep]:
        return [_PlaylistStep(self.pid, a, b) for a, b in pairwise(self.states)]


@dataclass(frozen=True)
class _Plan:
    keep_id: str
    dup_ids: list[str]
    playlists: list[_PlaylistPlan]
    contents: list[_ContentWrite]

    @property
    def moved(self) -> int:
        return sum(len(p.states[1]) > len(p.states[0]) for p in self.playlists)

    @property
    def dropped(self) -> int:
        """Entries that go without a new one: the kept track is already in that playlist."""
        dups = set(self.dup_ids)
        return sum(c in dups for p in self.playlists for c in p.states[0]) - self.moved

    @property
    def plays(self) -> tuple[int, int] | None:
        for w in self.contents:
            if w.attr == "dj_play_count":
                return int(w.before or 0), int(w.after)
        return None

    def writes(self) -> list[_Write]:
        return _in_order([s for p in self.playlists for s in p.steps()], self.contents)


def _in_order(steps: list[_PlaylistStep], contents: list[_ContentWrite]) -> list[_Write]:
    """Entries in, columns, entries out: a deleted entry comes back with a new row ID, so a
    failure before the last part is taken back without a trace."""
    return [
        *(s for s in steps if len(s.after) > len(s.before)),
        *contents,
        *(s for s in steps if len(s.after) < len(s.before)),
    ]


def _states(order: list[str], keep_id: str, dups: set[str]) -> list[list[str]]:
    """``order`` -> merged: the kept track enters at the first duplicate, duplicates leave."""
    states = [order]
    if keep_id not in order:
        at = next(i for i, cid in enumerate(order) if cid in dups)
        states.append([*order[:at], keep_id, *order[at:]])
    while any(cid in dups for cid in states[-1]):
        cur = states[-1]
        at = next(i for i, cid in enumerate(cur) if cid in dups)
        states.append([*cur[:at], *cur[at + 1 :]])
    return states


def _attribute(playlist: Any) -> int:
    value = playlist.attribute
    return int(getattr(value, "value", value) or 0)


def _live(db: Any) -> Any:
    live = getattr(db, "live_db", None)
    if getattr(db, "mode", None) != "live" or live is None:
        raise MergeError("This merge needs the live Rekordbox library.")
    return live


def _plan(db: Any, mdb: Any, keep_id: str, dup_ids: list[str], merge_play_counts: bool) -> _Plan:
    """What the merge writes, from fresh rows. Raises LookupError / MergeError; writes nothing."""
    keep = _content(mdb, keep_id)
    dup_rows = {d: _content(mdb, d) for d in dup_ids}
    merged_before = {
        m["id"]: run
        for run in _active_runs(db)
        for m in run["note"]["merged"]
        if mdb.get_content_by_id(run["note"]["kept"]["id"]) is not None
    }
    for cid, row in {keep_id: keep, **dup_rows}.items():
        title = row.title or cid
        if cid in merged_before:
            kept = merged_before[cid]["note"]["kept"]["title"]
            raise MergeError(f'"{title}" is already merged into "{kept}". Undo that merge first.')
        if cid != keep_id and (row.commnt or "").startswith(MARKER):
            raise MergeError(
                f'"{title}" carries {MARKER} in its comment from an earlier merge that cannot be '
                "undone here. Remove the marker from the comment to merge it again."
            )

    dups = set(dup_ids)
    playlists = []
    for pl in mdb.get_playlists():
        if _attribute(pl) != _PLAYLIST:
            continue
        pid = str(pl.id)
        songs = sorted(mdb.get_playlist_songs(pid), key=lambda r: int(r.track_no or 0))
        if not any(str(s.content_id) in dups for s in songs):
            continue
        if [s.track_no for s in songs] != list(range(1, len(songs) + 1)):
            raise MergeError(
                f'Playlist "{pl.name}" has gaps in its track numbers. Nothing changed.'
            )
        rows = [(str(s.id), str(s.content_id)) for s in songs]
        states = _states([cid for _, cid in rows], keep_id, dups)
        playlists.append(_PlaylistPlan(pid, str(pl.name or ""), rows, states))

    contents = []
    added = sum(int(r.dj_play_count or 0) for r in dup_rows.values()) if merge_play_counts else 0
    if added:
        plays = int(keep.dj_play_count or 0)
        contents.append(_ContentWrite(keep_id, "dj_play_count", keep.dj_play_count, plays + added))
    for did, row in dup_rows.items():
        comment = f"{MARKER} {row.commnt}" if row.commnt else MARKER
        contents.append(_ContentWrite(did, "commnt", row.commnt, comment))
    return _Plan(keep_id, dup_ids, playlists, contents)


# -------------------------------------------------------------------- undo record


def _library_key(db: Any) -> str:
    return os.path.normcase(os.path.abspath(str(db.live_db_path)))


def _active_runs(db: Any) -> list[dict[str, Any]]:
    """Merges of this library that are not undone, newest first, ``note`` parsed."""
    if not undo_log.db_exists():
        return []
    undo_log.init_db()
    runs = []
    for run in undo_log.list_runs():
        if run["status"] not in _ACTIVE:
            continue
        try:
            note = json.loads(str(run["note"] or ""))
        except ValueError:
            continue
        if (
            isinstance(note, dict)
            and note.get("kind") == RUN_KIND
            and note.get("library") == _library_key(db)
        ):
            runs.append({**run, "note": note})
    return runs


def _record(plan: _Plan, note: dict[str, Any]) -> str:
    """Journal every old value; runs before the first library write."""
    undo_log.init_db()
    run_id = undo_log.create_run([], note=json.dumps(note))
    try:
        for p in plan.playlists:
            undo_log.record_mutation(
                run_id,
                None,
                None,
                "entries",
                before_value=None,
                after_value=None,
                before_json={"name": p.name, "rows": p.rows},
                after_json={"order": p.states[-1]},
                entity_kind=_ENTITY_PLAYLIST,
                entity_id=p.pid,
            )
        for w in plan.contents:
            undo_log.record_mutation(
                run_id,
                w.cid,
                None,
                w.attr,
                before_value=None if w.before is None else str(w.before),
                after_value=str(w.after),
                before_json={w.attr: w.before},
                after_json={w.attr: w.after},
            )
    except sqlite3.Error:
        _set_status(run_id, undo_log.RUN_FAILED)  # half a record is no merge
        raise
    return run_id


def _recorded_plan(run: Mapping[str, Any]) -> _Plan:
    keep_id = run["note"]["kept"]["id"]
    dup_ids = [m["id"] for m in run["note"]["merged"]]
    playlists, contents = [], []
    for m in undo_log.get_mutations(str(run["run_id"])):
        before: Any = m["before_json"]
        after: Any = m["after_json"]
        if m["entity_kind"] == _ENTITY_PLAYLIST:
            rows = [(row_id, cid) for row_id, cid in before["rows"]]
            states = _states([cid for _, cid in rows], keep_id, set(dup_ids))
            playlists.append(_PlaylistPlan(str(m["entity_id"]), before["name"], rows, states))
        else:
            attr = str(m["field"])
            contents.append(_ContentWrite(str(m["content_id"]), attr, before[attr], after[attr]))
    return _Plan(keep_id, dup_ids, playlists, contents)


def _set_status(run_id: str, status: str) -> None:
    """The library is written already: a log that cannot be updated must not fail the call."""
    try:
        undo_log.set_run_status(run_id, status)
    except sqlite3.Error as exc:
        logger.error("op=duplicate_merge run=%s status=%s not stored err=%s", run_id, status, exc)


def _snapshot(db: Any) -> str:
    """``master.db`` (+ -wal + playlist XML) as it was before this session's first merge."""
    path = str(db.live_db_path)
    known = _session_snapshot.get(path)
    if known and Path(known).is_file():
        return known
    created = snapshots.backup_master_db(path, marker=SNAPSHOT_MARKER)
    if not created:
        raise FileNotFoundError(path)
    snapshots.prune_backup_sets(path, marker=SNAPSHOT_MARKER, keep=SNAPSHOT_KEEP)
    _session_snapshot[path] = created[0]
    return created[0]


# ------------------------------------------------------------- what stays behind

#: Lists outside the playlists that hold track rows: kind -> (list reader, row reader).
_LINK_LISTS = {
    "history": ("get_histories", "get_history_songs"),
    "samplers": ("get_samplers", "get_sampler_songs"),
    "hot_cue_banks": ("get_hot_cue_banklists", "get_hot_cue_banklist_songs"),
    "related_tracks": ("get_related_tracks", "get_related_tracks_songs"),
}


def _link_rows(mdb: Any, kind: str) -> Iterator[Any]:
    if kind == "tag_list":
        yield from mdb.get_song_tag_lists()
    elif kind == "playlist_folders":
        for pl in mdb.get_playlists():
            if _attribute(pl) == _FOLDER:
                yield from mdb.get_playlist_songs(pl.id)
    else:
        lists, songs = _LINK_LISTS[kind]
        for item in getattr(mdb, lists)():
            yield from getattr(mdb, songs)(item.id)


def _links(mdb: Any, dups: set[str]) -> tuple[dict[str, Counter[str]], list[str]]:
    """``{kind: {content id: rows}}`` still pointing at a duplicate, and the unreadable kinds."""
    counts: dict[str, Counter[str]] = {}
    unread = []
    for kind in (*_LINK_LISTS, "tag_list", "playlist_folders"):
        try:
            ids = [str(row.content_id) for row in _link_rows(mdb, kind)]
        except Exception as exc:  # rbox raises its own type; one NULL fails the whole list
            logger.warning("op=duplicate_merge read=%s status=failed err=%s", kind, exc)
            ids = []
            unread.append(kind)
        counts[kind] = Counter(cid for cid in ids if cid in dups)
    return counts, unread


def _describe(live: Any, mdb: Any, plan: _Plan) -> dict[str, Any]:
    """The merge in words for the dialog and the answer, incl. what stays on the duplicates."""
    before, after = plan.plays or (0, 0)
    keep_row = _content(mdb, plan.keep_id)
    keep = {**(live.tracks.get(plan.keep_id) or {})}
    plays = after if plan.plays else int(keep_row.dj_play_count or 0)
    keep["PlayCount"] = plays
    keep_tags = set(live.track_to_tag_ids.get(plan.keep_id) or ())
    links, unread = _links(mdb, set(plan.dup_ids))
    colors = {str(c.id): c.commnt for c in mdb.get_colors()}
    smart = [
        (str(p.name or ""), live._parse_smart_rules(p.smart_list))
        for p in mdb.get_playlists()
        if _attribute(p) == _SMART and p.smart_list
    ]

    duplicates = []
    for did in plan.dup_ids:
        row = _content(mdb, did)
        track = live.tracks.get(did) or {}
        cues = track.get("Cues") or []
        hot = sum(1 for c in cues if int(c.get("Num", -1)) >= 0)
        rating, color = int(track.get("Rating") or 0), int(track.get("ColorID") or 0)
        duplicates.append(
            {
                **_track_info(live, did, row),
                "plays": int(row.dj_play_count or 0),
                "stays": {
                    "my_tags": [
                        str(live.tag_id_to_name.get(t, t))
                        for t in live.track_to_tag_ids.get(did) or ()
                        if t not in keep_tags
                    ],
                    "hot_cues": hot,
                    "memory_cues": len(cues) - hot,
                    "rating": rating if rating != int(keep.get("Rating") or 0) else 0,
                    "color": (
                        colors.get(str(color)) or f"#{color}"
                        if color and color != int(keep.get("ColorID") or 0)
                        else ""
                    ),
                    "smart_playlists": [
                        name
                        for name, rules in smart
                        if rules
                        and live._apply_smart_rules(track, rules)
                        and not live._apply_smart_rules(keep, rules)
                    ],
                    **{kind: found[did] for kind, found in links.items()},
                },
            }
        )
    return {
        "kept": {**_track_info(live, plan.keep_id, keep_row), "cues": len(keep.get("Cues") or [])},
        "playlists": [
            {
                "id": p.pid,
                "name": p.name,
                "moved": int(len(p.states[1]) > len(p.states[0])),
                "removed": sum(cid in plan.dup_ids for cid in p.states[0]),
            }
            for p in plan.playlists
        ],
        "entries_moved": plan.moved,
        "entries_dropped": plan.dropped,
        "plays_added": after - before,
        "play_count": plays,
        "duplicates": duplicates,
        "unread": unread,
    }


def _track_info(live: Any, cid: str, row: Any) -> dict[str, str]:
    track = live.tracks.get(cid) or {}
    return {
        "id": cid,
        "path": str(track.get("path") or row.folder_path or ""),
        "title": str(row.title or ""),
        "artist": str(track.get("Artist") or ""),
    }


# --------------------------------------------------------------------- public API


def _clean_ids(keep_id: str, remove_ids: Iterable[str]) -> tuple[str, list[str]]:
    keep_id = str(keep_id)
    dup_ids = [d for d in dict.fromkeys(str(r) for r in remove_ids) if d and d != keep_id]
    if not dup_ids:
        raise LookupError("none of the duplicates is in the library")
    return keep_id, dup_ids


def preview(
    db: Any, keep_id: str, remove_ids: Iterable[str], merge_play_counts: bool = True
) -> dict[str, Any]:
    """What :func:`merge` would do and what stays on the duplicates. Writes nothing."""
    from app.database import db_lock

    keep_id, dup_ids = _clean_ids(keep_id, remove_ids)
    with db_lock():
        live = _live(db)
        mdb = live.db
        return _describe(live, mdb, _plan(db, mdb, keep_id, dup_ids, merge_play_counts))


def merge(
    db: Any, keep_id: str, remove_ids: Iterable[str], merge_play_counts: bool = True
) -> dict[str, Any]:
    """Fold ``remove_ids`` into ``keep_id``; the duplicates stay, marked in their comment.

    In a playlist without the kept track it takes the first duplicate's place; every other
    entry of a duplicate leaves that playlist. Raises ``LookupError`` (unknown track),
    :class:`MergeError` (refused, nothing written) or :class:`WriteFailed`.
    """
    from app.database import db_lock

    keep_id, dup_ids = _clean_ids(keep_id, remove_ids)
    with db_lock():
        live = _live(db)
        mdb = live.db
        plan = _plan(db, mdb, keep_id, dup_ids, merge_play_counts)
        result = _describe(live, mdb, plan)
        try:
            snapshot = _snapshot(db)
            note = {
                "kind": RUN_KIND,
                "library": _library_key(db),
                "snapshot": snapshot,
                "kept": {k: result["kept"][k] for k in ("id", "path", "title", "artist")},
                "merged": [
                    {k: d[k] for k in ("id", "path", "title", "artist")}
                    for d in result["duplicates"]
                ],
                **{k: result[k] for k in ("entries_moved", "entries_dropped", "plays_added")},
            }
            run_id = _record(plan, note)
        except (OSError, sqlite3.Error) as exc:
            logger.error("op=duplicate_merge status=refused err=%s", exc)
            raise MergeError(
                "Could not write the backup or the undo record. Nothing was changed."
            ) from exc
        try:
            _run_writes(mdb, plan.writes(), "duplicate_merge")
        except WriteFailed as exc:
            failed = undo_log.RUN_FAILED if exc.restored else undo_log.RUN_REVERT_PARTIAL
            _set_status(run_id, failed)
            _refresh(db, live, mdb, plan)
            raise WriteFailed(
                "The merge failed half way and was taken back. The library is as it was before."
                if exc.restored
                else "The merge failed half way and could not be taken back completely. Use "
                f"Undo merge on this group, or restore the backup {Path(snapshot).name}.",
                exc.restored,
            ) from exc
        _set_status(run_id, undo_log.RUN_COMPLETED)
        _refresh(db, live, mdb, plan)
    logger.info(
        "op=duplicate_merge run=%s keep=%s duplicates=%d moved=%d dropped=%d plays_added=%d",
        run_id,
        keep_id,
        len(dup_ids),
        plan.moved,
        plan.dropped,
        result["plays_added"],
    )
    return {**result, "run_id": run_id, "snapshot": snapshot}


def _refresh(db: Any, live: Any, mdb: Any, plan: _Plan) -> None:
    """Bring the loaded library in line with the rows just written."""
    for p in plan.playlists:
        live._refresh_playlist_tracks(p.pid)
    for cid in {w.cid for w in plan.contents}:
        track = live.tracks.get(cid)
        row = mdb.get_content_by_id(cid)
        if track is not None and row is not None:
            track["Comment"] = row.commnt or ""
            track["PlayCount"] = int(row.dj_play_count or 0)
    db._bump_tracks_version()


def list_merges(db: Any) -> list[dict[str, Any]]:
    """This library's merges that are not undone, newest first.

    Without its kept track or without any of its duplicates a merge is over: not listed.
    """
    from app.database import db_lock

    with db_lock():
        live = _live(db)
        runs = _active_runs(db)
    merges = []
    for run in runs:
        note = run["note"]
        tracks = [note["kept"], *note["merged"]]
        for t in tracks:  # a renamed or converted file: the group shows today's path
            t["path"] = (live.tracks.get(t["id"]) or {}).get("path") or t["path"]
        present = [t["id"] in live.tracks for t in tracks]
        if not present[0] or not any(present[1:]):
            continue
        merges.append(
            {
                "run_id": run["run_id"],
                "created_at": run["created_at"],
                "interrupted": run["status"] != undo_log.RUN_COMPLETED,
                "undoable": all(present),
                **{k: v for k, v in note.items() if k not in ("kind", "library")},
            }
        )
    return merges


def _way_back(p: _PlaylistPlan, plan: _Plan, order: list[str]) -> list[list[str]] | None:
    """One-step orders from today's ``order`` to the duplicates' entries back in place.

    Changes elsewhere in the playlist stay (later merges swap other entries, the user adds
    or moves some): a duplicate goes back to where the kept track stands now, an entry that
    was taken out goes back between the neighbours it had. ``None`` when that place is gone.
    """
    if order in p.states:  # untouched since, or a merge that stopped on the way
        return p.states[p.states.index(order) :: -1]
    before, merged = p.states[0], p.states[-1]
    swapped = plan.keep_id not in before
    if any(d in order for d in plan.dup_ids) or (swapped and order.count(plan.keep_id) != 1):
        return None
    place: dict[int, int] = {}  # index in the merged order -> index today
    for op, a1, a2, b1, b2 in SequenceMatcher(None, merged, order, autojunk=False).get_opcodes():
        if op == "equal" or (op == "replace" and a2 - a1 == b2 - b1):
            place.update(zip(range(a1, a2), range(b1, b2), strict=True))
    if swapped:
        place[merged.index(plan.keep_id)] = order.index(plan.keep_id)

    back: list[tuple[int, int, str]] = []  # (place today, rank, duplicate)
    ahead = 0  # merged entries in front of the current one
    for rank, cid in enumerate(before):
        if cid not in plan.dup_ids:
            ahead += 1
            continue
        if swapped and not back:
            ahead += 1  # the kept track's own entry: the duplicate goes back right behind it
        if ahead - 1 in place:
            back.append((place[ahead - 1] + 1, rank, cid))
        elif ahead in place:
            back.append((place[ahead], rank, cid))
        else:
            return None
    way = [order]
    for at, _rank, cid in sorted(back, reverse=True):
        way.append([*way[-1][:at], cid, *way[-1][at:]])
    if swapped:
        way.append([cid for cid in way[-1] if cid != plan.keep_id])
    return way


def _undo_writes(
    mdb: Any, plan: _Plan, titles: Mapping[str, str]
) -> tuple[list[_Write], list[str]]:
    """The way back from what the library holds now, and what changed since the merge.

    For a changed column only the merge's own part is taken back (its plays, its marker).
    """
    existing = {str(p.id) for p in mdb.get_playlists()}
    steps: list[_PlaylistStep] = []
    contents: list[_ContentWrite] = []
    conflicts = []
    for p in plan.playlists:
        if p.pid not in existing:
            conflicts.append(f'playlist "{p.name}" no longer exists')
            continue
        way = _way_back(p, plan, [cid for _, cid in _rows(mdb, p.pid)])
        if way is None:
            conflicts.append(f'playlist "{p.name}" was changed')
            continue
        steps += [_PlaylistStep(p.pid, a, b) for a, b in pairwise(way)]
    for w in plan.contents:
        now = getattr(_content(mdb, w.cid), w.attr)
        if _same(now, w.before) or _same(now, w.after):
            contents.append(w.reversed())
        elif w.attr == "dj_play_count":
            now, merged_count = int(now or 0), int(w.after)
            conflicts.append(
                f'"{titles[w.cid]}" has {now} plays now, {merged_count} after the merge'
            )
            if now > merged_count:
                old = now - (merged_count - int(w.before or 0))
                contents.append(_ContentWrite(w.cid, w.attr, now, old))
        else:
            conflicts.append(f'the comment of "{titles[w.cid]}" was changed')
            if str(now or "").startswith(MARKER):
                old_text = str(now).removeprefix(MARKER).removeprefix(" ")
                contents.append(_ContentWrite(w.cid, w.attr, now, old_text))
    return _in_order(steps, contents), conflicts


def _later_play_merge(mdb: Any, runs: list[dict[str, Any]], run: dict[str, Any]) -> str | None:
    """Duplicates of a newer merge that also added plays to ``run``'s kept track.

    Both recorded absolute counts, so only newest first leads back to the old one. A merge
    that cannot be undone any more (a track of it was deleted) does not block. ``runs`` is
    :func:`_active_runs`, newest first.
    """
    if _recorded_plan(run).plays is None:
        return None
    kept_id = run["note"]["kept"]["id"]
    for later in runs[: runs.index(run)]:
        merged = later["note"]["merged"]
        if (
            later["note"]["kept"]["id"] == kept_id
            and _recorded_plan(later).plays is not None
            and all(mdb.get_content_by_id(m["id"]) is not None for m in merged)
        ):
            return ", ".join(f'"{m["title"]}"' for m in merged)
    return None


def undo(db: Any, run_id: str, skip_changed: bool = False) -> dict[str, Any]:
    """Put playlists, play count and comments back to what they were before ``run_id``.

    Raises ``LookupError`` (no such merge), :class:`UndoConflict` when rows changed since
    (``skip_changed`` undoes the rest; later edits stay) or :class:`WriteFailed`.
    """
    from app.database import db_lock

    with db_lock():
        live = _live(db)
        mdb = live.db
        runs = _active_runs(db)
        run = next((r for r in runs if r["run_id"] == run_id), None)
        if run is None:
            raise LookupError("no such merge, or it is undone already")
        kept = run["note"]["kept"]
        for later in runs:
            if kept["id"] in (m["id"] for m in later["note"]["merged"]):
                into = later["note"]["kept"]["title"]
                raise UndoConflict(
                    [f'"{kept["title"]}" was merged into "{into}" since, undo that merge first'],
                    can_skip=False,
                )
        if merged_later := _later_play_merge(mdb, runs, run):
            raise UndoConflict(
                [f'{merged_later} was merged into "{kept["title"]}" since, undo that merge first'],
                can_skip=False,
            )
        titles = {t["id"]: t["title"] for t in (run["note"]["kept"], *run["note"]["merged"])}
        gone = [t for cid, t in titles.items() if mdb.get_content_by_id(cid) is None]
        if gone:
            raise UndoConflict([f'"{t}" is no longer in the library' for t in gone], can_skip=False)
        plan = _recorded_plan(run)
        writes, conflicts = _undo_writes(mdb, plan, titles)
        if conflicts and not skip_changed:
            raise UndoConflict(conflicts)
        try:
            _run_writes(mdb, writes, "duplicate_merge_undo")
        except WriteFailed as exc:
            if not exc.restored:
                _set_status(run_id, undo_log.RUN_REVERT_PARTIAL)
            _refresh(db, live, mdb, plan)
            raise WriteFailed(
                "The undo failed half way. The merge stands as before."
                if exc.restored
                else "The undo failed half way and the library is in between. Try Undo merge again.",
                exc.restored,
            ) from exc
        _set_status(run_id, undo_log.RUN_REVERTED)
        _refresh(db, live, mdb, plan)
    logger.info("op=duplicate_merge_undo run=%s skipped=%d", run_id, len(conflicts))
    return {
        "run_id": run_id,
        "kept": run["note"]["kept"],
        "merged": run["note"]["merged"],
        "skipped": conflicts,
    }
