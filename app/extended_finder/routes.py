"""``/api/extended/*`` — longer versions of the own tracks: list, search, decide.

Reading never calls SoundCloud and never renews the login. Only ``POST /scan`` does, on a
background thread, with GET requests. ``/accept`` marks a hit; nothing is downloaded.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.auth import require_session
from app.database import db

from . import finder, store

router = APIRouter(prefix="/api/extended", tags=["extended"])

PAGE_MAX = 1000


class TrackLine(BaseModel):
    id: str
    title: str
    artist: str
    duration_s: float | None


class HitRow(BaseModel):
    source: Literal["library", "soundcloud"]
    source_id: str
    title: str
    artist: str
    duration_s: float | None
    longer_by_s: float | None
    band: Literal["high", "medium", "low"]
    score: float
    reason: str
    url: str | None
    copies: int = 0
    in_library_id: str | None
    decision: Literal["dismissed", "accepted"] | None


class TrackHits(BaseModel):
    track: TrackLine
    searched_at: str | None
    hits: list[HitRow]


class SourceState(BaseModel):
    state: str
    note: str


class CandidateList(BaseModel):
    total: int
    offset: int
    calibrated: bool
    soundcloud: SourceState
    items: list[TrackHits]


class JobStatus(BaseModel):
    job_id: str
    state: Literal["running", "done", "stopped", "failed"]
    total: int
    done: int
    cached: int
    calls: int
    failed: int
    found_tracks: int
    not_searched: int
    soundcloud: str
    note: str
    counts: dict[str, int]


class LastJob(BaseModel):
    job: JobStatus | None


class BadgeMap(BaseModel):
    badges: dict[str, Literal["confirmed", "high", "medium"]]


class ScanReq(BaseModel):
    #: None = every track that looks like a short version.
    track_ids: list[str] | None = Field(default=None, min_length=1, max_length=5000)
    force_rescan: bool = False


class DecisionReq(BaseModel):
    track_id: str = Field(min_length=1, max_length=64)
    source: Literal["library", "soundcloud"]
    source_id: str = Field(min_length=1, max_length=64)
    #: True takes an earlier answer back.
    undo: bool = False


class DecisionResult(BaseModel):
    track_id: str
    source: str
    source_id: str
    decision: Literal["dismissed", "accepted"] | None


def _tracks() -> list[dict[str, Any]]:
    # XML libraries key a track by `id` only; the finder reads `ID`.
    return [t if t.get("ID") else {**t, "ID": tid} for tid, t in (db.tracks or {}).items()]


def _require_track(track_id: str) -> None:
    if not any(str(t.get("ID")) == track_id for t in _tracks()):
        raise HTTPException(status_code=404, detail="Track not found")


@router.get("/candidates", response_model=CandidateList)
def extended_candidates(
    track_id: str | None = Query(default=None, max_length=64),
    band: Literal["high", "medium", "low"] | None = None,
    include_dismissed: bool = False,
    limit: int = Query(default=200, ge=1, le=PAGE_MAX),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """Tracks with a longer version. With ``track_id``: that track, also without a hit."""
    if track_id is not None:
        _require_track(track_id)
    try:
        items = finder.overview(
            _tracks(), track_id=track_id, band=band, include_dismissed=include_dismissed
        )
    except store.StoreError as exc:
        raise HTTPException(status_code=503, detail="suggestion_store_unavailable") from exc
    return {
        "total": len(items),
        "offset": offset,
        "calibrated": finder.calibrated(),
        "soundcloud": finder.soundcloud_state(),
        "items": items[offset : offset + limit],
    }


@router.get("/badges", response_model=BadgeMap)
def extended_badges() -> dict[str, Any]:
    """Track ID -> ``high`` / ``medium`` / ``confirmed`` for the mark. Dismissed hits are out."""
    try:
        return {"badges": finder.badges(_tracks())}
    except store.StoreError as exc:
        raise HTTPException(status_code=503, detail="suggestion_store_unavailable") from exc


@router.post("/scan", response_model=JobStatus, dependencies=[Depends(require_session)])
def extended_scan(req: ScanReq) -> dict[str, Any]:
    """Search SoundCloud in the background. Tracks with a fresh answer cost no call."""
    tracks = _tracks()
    if not {str(t.get("ID")) for t in tracks}.issuperset(req.track_ids or ()):
        raise HTTPException(status_code=404, detail="Track not found")
    try:
        return finder.scanner.start(tracks, track_ids=req.track_ids, force=req.force_rescan)
    except finder.ScanBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/stop", dependencies=[Depends(require_session)])
def extended_stop() -> dict[str, bool]:
    """End the running search after the current track. What was found stays."""
    finder.scanner.stop()
    return {"stopping": True}


@router.get("/status", response_model=LastJob)
def extended_status() -> dict[str, Any]:
    """The running or last search since the app started; ``job`` is null when there was none."""
    return {"job": finder.scanner.job()}


@router.get("/jobs/{job_id}", response_model=JobStatus)
def extended_job(job_id: str) -> dict[str, Any]:
    """Progress of the last search."""
    job = finder.scanner.job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


def _decide(req: DecisionReq, state: store.Decision) -> dict[str, Any]:
    _require_track(req.track_id)
    decision = None if req.undo else state
    try:
        # Taking an answer back also works when the hit is gone.
        if decision and not finder.is_hit(_tracks(), req.track_id, req.source, req.source_id):
            raise HTTPException(status_code=404, detail="Hit not found")
        store.decide(req.track_id, req.source, req.source_id, decision)
    except store.StoreError as exc:
        raise HTTPException(status_code=503, detail="suggestion_store_unavailable") from exc
    return {**req.model_dump(exclude={"undo"}), "decision": decision}


@router.post("/dismiss", response_model=DecisionResult, dependencies=[Depends(require_session)])
def extended_dismiss(req: DecisionReq) -> dict[str, Any]:
    """Hide the hit ("not this one"). It stays hidden after a new search."""
    return _decide(req, "dismissed")


@router.post("/accept", response_model=DecisionResult, dependencies=[Depends(require_session)])
def extended_accept(req: DecisionReq) -> dict[str, Any]:
    """Mark the hit as the wanted version. Downloads nothing."""
    return _decide(req, "accepted")
