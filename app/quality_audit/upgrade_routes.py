"""``/api/quality/upgrades/*``: search a folder for better files, decide on the findings.

Every route needs the session, the reads too: they return file paths. Accepting a
finding records the decision only; no audio file and no database of Rekordbox changes.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.auth import require_session

from . import probe, routes, scanner, upgrade_store, upgrades

logger = logging.getLogger("QUALITY_AUDIT")

router = APIRouter(
    prefix="/api/quality/upgrades",
    tags=["quality-audit"],
    dependencies=[Depends(require_session)],
)

PAGE_MAX = 500
_STATES: dict[str, upgrade_store.State] = {
    "accept": "accepted",
    "reject": "rejected",
    "reopen": "open",
}


class ScanIn(BaseModel):
    folder: str = Field(min_length=1, max_length=4096)
    #: Only these tracks; None = every C/D track of the library.
    track_ids: list[str] | None = Field(default=None, max_length=10_000)
    workers: int = Field(default=scanner.DEFAULT_WORKERS, ge=1, le=scanner.MAX_WORKERS)


class DecisionIn(BaseModel):
    decision: Literal["accept", "reject", "reopen"]


def _audio_rules() -> tuple[list[Path], frozenset[str]]:
    """Allowed roots and extensions; imported late, ``app.main`` mounts this router."""
    from app import main

    return main.ALLOWED_AUDIO_ROOTS, frozenset(main.ALLOWED_AUDIO_EXTENSIONS)


def _folder(text: str, roots: list[Path]) -> Path:
    """The folder, resolved and inside an allowed root."""
    given = Path(text)
    if not given.is_absolute():
        raise HTTPException(status_code=400, detail="folder must be an absolute path")
    try:
        folder = given.resolve()
    except (ValueError, OSError):
        raise HTTPException(status_code=400, detail="invalid folder") from None
    # Before looking at the disk: the answer must not tell what lies outside the roots.
    if not any(folder.is_relative_to(root) for root in roots):
        logger.warning("SECURITY: upgrade scan outside the allowed roots blocked")
        raise HTTPException(status_code=403, detail="folder is outside the allowed directories")
    if not folder.is_dir():
        raise HTTPException(status_code=404, detail="folder not found")
    return folder


@router.post("/scan")
def start_scan(body: ScanIn) -> dict[str, Any]:
    """Search ``folder`` for better files of the C/D tracks (background, one at a time)."""
    roots, extensions = _audio_rules()
    folder = _folder(body.folder, roots)
    tracks = routes._tracks()
    if not tracks:
        raise HTTPException(status_code=503, detail="no library loaded")
    try:
        return upgrades.finder.start(
            upgrades.Request(
                folder=folder,
                extensions=extensions,
                tracks=tracks,
                track_ids=None if body.track_ids is None else frozenset(body.track_ids),
                workers=body.workers,
            )
        )
    except scanner.ScanBusyError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e


@router.post("/stop")
def stop_scan() -> dict[str, Any]:
    return upgrades.finder.stop()


@router.get("/status")
def scan_status() -> dict[str, Any]:
    return upgrades.finder.status()


def _describe(row: dict[str, Any], tracks: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """A stored finding plus what has changed on disk and in the library since."""
    sig = probe.file_signature(row["path"])
    out = {k: v for k, v in row.items() if k not in ("path_key", "track_size", "track_mtime_ns")}
    track = tracks.get(row["track_id"])
    path = None if track is None else str(track.get("path") or "")
    out["exists"] = sig is not None
    out["changed"] = sig is not None and sig != (row["size"], row["mtime_ns"])
    out["track_in_library"] = path is not None
    out["track_changed"] = path is not None and (
        path != row["track_path"]
        or (probe.file_signature(path) or (None, None))
        != (row["track_size"], row["track_mtime_ns"])
    )
    return out


def _tracks_by_id() -> dict[str, dict[str, Any]]:
    return {str(t.get("ID") or t.get("id") or ""): t for t in routes._tracks()}


def _is_same_track(row: dict[str, Any], track: dict[str, Any]) -> bool:
    title = track.get("Title") or track.get("Name") or ""  # like ``scanner.build_report``
    name = upgrade_store.track_name(track.get("Artist") or "", title)
    return upgrade_store.is_same_track(row, str(track.get("path") or ""), name)


@router.get("")
def list_candidates(
    state: upgrade_store.State | None = None,
    verdict: Literal["upgrade", "doubtful", "all"] = "upgrade",
    track_id: str | None = Query(default=None, max_length=64),
    limit: int = Query(default=200, ge=1, le=PAGE_MAX),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """Findings, worst tracks first. ``doubtful`` ones only on request."""
    total, rows = upgrade_store.find(
        state=state,
        verdict=None if verdict == "all" else verdict,
        track_id=track_id,
        limit=limit,
        offset=offset,
    )
    tracks = _tracks_by_id() if rows else {}
    return {
        "total": total,
        "offset": offset,
        "counts": upgrade_store.counts(),
        "rows": [_describe(r, tracks) for r in rows],
    }


@router.post("/{candidate_id}/decision")
def decide(candidate_id: int, body: DecisionIn) -> dict[str, Any]:
    """Record accept / reject / reopen. Nothing is swapped."""
    row = upgrade_store.get(candidate_id)
    if row is None:
        raise HTTPException(status_code=404, detail="candidate not found")
    if body.decision == "accept":
        tracks = _tracks_by_id()
        now = _describe(row, tracks)
        if not now["track_in_library"]:
            raise HTTPException(status_code=409, detail="the track is no longer in the library")
        if not _is_same_track(row, tracks[row["track_id"]]):
            raise HTTPException(status_code=409, detail="the track changed, scan the folder again")
        if not now["exists"]:
            raise HTTPException(status_code=409, detail="the file is gone, scan the folder again")
        if now["changed"]:
            raise HTTPException(status_code=409, detail="the file changed, scan the folder again")
    if not upgrade_store.decide(candidate_id, _STATES[body.decision]):
        raise HTTPException(status_code=404, detail="candidate not found")
    decided = upgrade_store.get(candidate_id)
    if decided is None:
        raise HTTPException(status_code=404, detail="candidate not found")
    return _describe(decided, _tracks_by_id())
