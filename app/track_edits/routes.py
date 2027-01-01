"""``/api/track-edits`` — read and save cue / loop / beat grid edits of one track.

Every write lands in ``track_edits.db`` (``schema.py``). Nothing here writes
``master.db``, an ANLZ file, the XML or a stick.

Answers: 503 while the library loads or none is loaded (the track dict is empty or half
full then, so a 404 would be a lie; the detail says which of the two it is), 404 only
for a loaded library without the track, 409 with ``{reason, message, current}`` when the
save does not fit the current state, 422 for values that cannot be saved, 500 for a
stored row that is damaged (it is left alone).
"""

from __future__ import annotations

import logging
import math
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.auth import require_session
from app.database import _db_write_lock, db
from app.xml_generator import is_streaming_path

from . import model, schema

logger = logging.getLogger("TRACK_EDITS")

router = APIRouter(prefix="/api/track-edits", tags=["track-edits"])

#: ``load_library`` holds the lock for the whole load (many seconds). Reads give up.
LOCK_TIMEOUT_S = 2.0
_LOADING = "library is loading"
_NOT_LOADED = "no library is loaded"  # unloaded, or the load failed: waiting does not help

PartName = Literal["cues", "grid"]
_PARTS: tuple[PartName, ...] = ("cues", "grid")


class CuesPut(BaseModel):
    rev: int = Field(ge=0, strict=True)
    base_token: str
    items: list[dict[str, Any]]


class GridPut(BaseModel):
    rev: int = Field(ge=0, strict=True)
    base_token: str
    beats: list[dict[str, Any]]


@dataclass(frozen=True)
class _Now:
    """What the library holds for one part right now."""

    state: Literal["ok", "loading", "error"]
    items: list[model.Item]
    cue_source: str | None = None


@dataclass(frozen=True)
class _Snapshot:
    """One track, copied out of the shared dicts under the library lock."""

    lib: str
    tid: str
    track: dict[str, Any] | None
    parts: dict[str, _Now]


# ------------------------------------------------------------------------- library side


@contextmanager
def _library() -> Iterator[str]:
    """The library lock for a short read; yields the library key. 503 without one."""
    if not _db_write_lock.acquire(timeout=LOCK_TIMEOUT_S):
        raise HTTPException(status_code=503, detail=_LOADING)
    try:
        # set_mode() alone switches the backend without loading it: ask both.
        if not db.loaded or not getattr(db.active_db, "loaded", False):
            raise HTTPException(status_code=503, detail=_NOT_LOADED)
        yield schema.library_key(db.mode, db.live_db_path if db.mode == "live" else db.xml_path)
    finally:
        _db_write_lock.release()


def _cues_now(tid: str, track: dict[str, Any]) -> _Now:
    if db.mode == "live":
        live = db.active_db
        source = live.cue_source
        if source in (None, live.CUE_SOURCE_FAILED) or tid in live.cue_failed_ids:
            return _Now("error", [], source)
        return _Now("ok", model.cues_from_live(track.get("Cues") or []), source)
    return _Now("ok", model.cues_from_xml(track.get("positionMarks") or []), "xml")


def _grid_now(tid: str, track: dict[str, Any]) -> _Now:
    # Timeout 0: a look, never a wait - every writer stands behind the lock held here.
    if not db.wait_for_beatgrids(0):
        return _Now("loading", [])
    beats = track.get("beatGrid") or []
    if db.mode == "live":
        if not beats and tid in db.active_db.grid_failed_ids:
            return _Now("error", [])
        return _Now("ok", model.grid_from_live(beats))
    return _Now("ok", model.grid_from_xml(beats, _finite(track.get("TotalTime"))))


def _snapshot(tid: str, parts: tuple[PartName, ...] = _PARTS) -> _Snapshot:
    with _library() as lib:
        shared = db.get_track_details(tid)
        if shared is None:
            return _Snapshot(lib, tid, None, {})
        track = dict(shared)
        now: dict[str, _Now] = {}
        for part in parts:
            try:
                now[part] = (_cues_now if part == "cues" else _grid_now)(tid, track)
            except model.SourceError as exc:
                logger.warning("track %s: %s", tid, exc)
                source = getattr(db.active_db, "cue_source", None) if part == "cues" else None
                now[part] = _Now("error", [], source)
        return _Snapshot(lib, tid, track, now)


def _known(snap: _Snapshot) -> dict[str, Any]:
    if snap.track is None:
        raise HTTPException(status_code=404, detail="track not found")
    return snap.track


def _finite(value: Any) -> float:
    try:
        number = float(value or 0)
    except (TypeError, ValueError):
        return 0.0
    return number if math.isfinite(number) else 0.0


def _track_info(tid: str, track: dict[str, Any]) -> dict[str, Any]:
    path = str(track.get("path") or "")
    streaming = is_streaming_path(path)
    try:
        exists = bool(path) and not streaming and Path(path).is_file()
    except (OSError, ValueError):
        exists = False
    return {
        "id": tid,
        "title": track.get("Title") or "",
        "artist": track.get("Artist") or "",
        "path": path,
        "bpm": _finite(track.get("BPM")),
        "key": track.get("Key") or "",
        "duration_s": _finite(track.get("TotalTime")),
        "streaming": streaming,
        "file_exists": exists,
    }


# --------------------------------------------------------------------------- store side


@contextmanager
def _store_errors() -> Iterator[None]:
    """Turn store failures into a 500 that says what is wrong."""
    try:
        yield
    except schema.StoreTooNew as exc:
        logger.error("%s", exc)
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    except (sqlite3.Error, OSError) as exc:
        logger.error("track_edits.db: %s: %s", type(exc).__name__, exc)
        raise HTTPException(
            status_code=500, detail=f"The edit store track_edits.db failed: {exc}"
        ) from exc


@dataclass(frozen=True)
class _Edit:
    """A live row, parsed."""

    items: list[model.Item]
    base: list[model.Item]
    cue_source: str | None


def _edit(row: schema.EditRow | None) -> _Edit | None:
    if row is None or row.payload_json is None:
        return None
    try:
        return _Edit(
            model.load(row.payload_json, row.part),
            model.load(row.base_json, row.part),
            row.cue_source,
        )
    except model.DamagedEdit as exc:
        logger.error(
            "damaged edit: track %s, %s, rev %d: %s", row.content_id, row.part, row.rev, exc
        )
        raise HTTPException(
            status_code=500,
            detail=f"The saved {row.part} edit of track {row.content_id} is damaged and was "
            f"left as it is (rev {row.rev}). Discard it to start again from Rekordbox.",
        ) from exc


def _part(now: _Now, row: schema.EditRow | None) -> dict[str, Any]:
    """One part of the answer.

    ``base_token`` names the state ``items`` stand on, ``current_token`` the library's
    state now; saving with ``current_token`` accepts the new state as base.

    ``base_changed`` compares the two only when both were read from the same cue source.
    If ``base_cue_source`` is not ``cue_source`` it is always false and means "unknown":
    differing tokens can then be a real change or just the gaps of the mirror.
    """
    edit = _edit(row)
    readable = now.state == "ok"
    current = model.token(now.items) if readable else None
    out: dict[str, Any] = {
        "state": now.state if not readable or now.items or edit else "none",
        "source": "app" if edit else "rekordbox",
        "items": edit.items if edit else now.items,
        "base_token": model.token(edit.base) if edit else current,
        "current_token": current,
        "base_changed": False,
        "rev": row.rev if row else 0,
        "cue_source": now.cue_source,
        "base_cue_source": edit.cue_source if edit else now.cue_source,
    }
    if edit and readable and edit.cue_source == now.cue_source:
        out["base_changed"] = out["base_token"] != current
    return out


def _conflict(reason: str, message: str, now: _Now, row: schema.EditRow | None) -> HTTPException:
    return HTTPException(
        status_code=409,
        detail={"reason": reason, "message": message, "current": _part(now, row)},
    )


def _clean(
    part: PartName,
    items: list[dict[str, Any]],
    base: list[model.Item],
    edit: _Edit | None,
    end: float,
) -> list[model.Item]:
    if part == "cues":
        return model.clean_cues(items, base, edit.items if edit else [], end)
    return model.clean_beats(items, base, end)


def _is_same(
    part: PartName, items: list[dict[str, Any]], now: _Now, edit: _Edit | None, end: float
) -> bool:
    """True when the server already holds ``items``: the client missed our answer."""
    try:
        return _clean(part, items, edit.base if edit else now.items, edit, end) == (
            edit.items if edit else now.items
        )
    except model.InvalidEdit:
        return False


def _save(
    tid: str, part: PartName, rev: int, base_token: str, items: list[dict[str, Any]]
) -> dict[str, Any]:
    snap = _snapshot(tid, (part,))
    track, now = _known(snap), snap.parts[part]
    if now.state == "loading":
        raise HTTPException(status_code=503, detail="beat grids are still loading")
    if now.state == "error":
        raise _conflict(
            "source_error",
            f"The {part} of this track could not be read from the library, so nothing was saved.",
            now,
            _read_row(snap, part),
        )
    end = _finite(track.get("TotalTime"))
    with _store_errors(), schema.writing() as conn:
        row = schema.get_row(snap.lib, tid, part, conn)
        edit = _edit(row)
        if rev != (row.rev if row else 0):
            if _is_same(part, items, now, edit, end):
                return _part(now, row)
            raise _conflict("rev", "This track was changed somewhere else.", now, row)

        if edit and base_token == model.token(edit.base):
            base, source = edit.base, edit.cue_source
        elif base_token == model.token(now.items):
            base, source = now.items, now.cue_source
        else:
            raise _conflict("base_moved", "The library changed this track meanwhile.", now, row)

        try:
            cleaned = _clean(part, items, base, edit, end)
        except model.InvalidEdit as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        # Cues read from another source than the base are no measure for "unedited":
        # the mirror can lack a track's cues, and an emptied list would match it.
        original = now.items if source == now.cue_source else base
        if cleaned == original:
            if edit:
                schema.discard_row(conn, snap.lib, tid, part)
        elif not (edit and edit.items == cleaned and edit.base == base):
            schema.put_row(
                conn,
                snap.lib,
                schema.EditRow(
                    content_id=tid,
                    part=part,
                    payload_json=model.dump(cleaned),
                    base_json=model.dump(base),
                    cue_source=source,
                    rev=rev + 1,
                    title=str(track.get("Title") or ""),
                    artist=str(track.get("Artist") or ""),
                    path=str(track.get("path") or ""),
                    updated_at=schema.now_iso(),
                ),
            )
        saved = _part(now, schema.get_row(snap.lib, tid, part, conn))
    return saved  # after the commit


def _read_row(snap: _Snapshot, part: str) -> schema.EditRow | None:
    with _store_errors():
        return schema.get_row(snap.lib, snap.tid, part)


# ------------------------------------------------------------------------------- routes


@router.get("")
def list_edits() -> list[dict[str, Any]]:
    """All live edits of the open library, also of tracks that have left it."""
    with _library() as lib:
        present = set(db.active_db.tracks)
    with _store_errors():
        rows = schema.live_rows(lib)
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        entry = out.setdefault(
            row.content_id,
            {
                "content_id": row.content_id,
                "parts": [],
                "title": row.title,
                "artist": row.artist,
                "path": row.path,
                "in_library": row.content_id in present,
            },
        )
        entry["parts"].append({"part": row.part, "rev": row.rev, "updated_at": row.updated_at})
    return list(out.values())


@router.get("/{tid}")
def get_edits(tid: str) -> dict[str, Any]:
    """Track, cues and grid: the saved edit where there is one, else the library's state."""
    snap = _snapshot(tid)
    track = _known(snap)
    return {
        "track": _track_info(tid, track),
        **{part: _part(snap.parts[part], _read_row(snap, part)) for part in _PARTS},
    }


@router.get("/{tid}/{part}")
def get_stored_edit(tid: str, part: PartName) -> dict[str, Any]:
    """The stored edit of one part alone, also of a track that has left the library.

    The page offers it for the same file under a new id; 404 without a live edit.
    """
    with _library() as lib:
        pass
    with _store_errors():
        row = schema.get_row(lib, tid, part)
    edit = _edit(row)
    if row is None or edit is None:
        raise HTTPException(status_code=404, detail=f"no saved {part} edit for track {tid}")
    return {
        "content_id": row.content_id,
        "part": row.part,
        "rev": row.rev,
        "updated_at": row.updated_at,
        "title": row.title,
        "artist": row.artist,
        "path": row.path,
        "items": edit.items,
    }


@router.put("/{tid}/cues", dependencies=[Depends(require_session)])
def put_cues(tid: str, req: CuesPut) -> dict[str, Any]:
    """Save the whole cue list of a track; answers the new state of the part."""
    return _save(tid, "cues", req.rev, req.base_token, req.items)


@router.put("/{tid}/grid", dependencies=[Depends(require_session)])
def put_grid(tid: str, req: GridPut) -> dict[str, Any]:
    """Save the whole beat grid of a track; answers the new state of the part."""
    return _save(tid, "grid", req.rev, req.base_token, req.beats)


@router.delete("/{tid}/{part}", dependencies=[Depends(require_session)])
def discard_edit(tid: str, part: PartName, rev: int = Query(ge=0)) -> dict[str, Any]:
    """Discard one part. Works for tracks that have left the library and for damaged rows."""
    snap = _snapshot(tid, (part,))
    now = snap.parts.get(part) or _Now("ok", [])
    with _store_errors(), schema.writing() as conn:
        row = schema.get_row(snap.lib, tid, part, conn)
        if row is None:
            _known(snap)
        elif row.payload_json is not None:
            if rev != row.rev:
                raise _conflict("rev", "This track was changed somewhere else.", now, row)
            schema.discard_row(conn, snap.lib, tid, part)
            row = schema.get_row(snap.lib, tid, part, conn)
        # else: already discarded, the client missed our answer
        state = _part(now, row)
    return state
