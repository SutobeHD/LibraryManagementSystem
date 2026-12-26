"""``GET /api/recommend/local`` — which library track fits after this one.

Reads the loaded library and ranks it with ``app/recommender.py``. The library and the
audio files stay untouched; the only write is one line in the app's own event log, off
with ``log_events=false``.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from app import recommender
from app.auth import require_session
from app.database import db

logger = logging.getLogger("APP_MAIN")

router = APIRouter(prefix="/api/recommend", tags=["recommender"])


class SeedTrack(BaseModel):
    id: str
    title: str
    artist: str
    bpm: float
    camelot: str


class Recommendation(BaseModel):
    track_id: str
    title: str
    artist: str
    bpm: float | None
    camelot: str | None
    #: A streaming row without a local file (only while streaming tracks are not hidden).
    streaming: bool
    score: float
    reasons: list[str]


class RecommendResponse(BaseModel):
    seed: SeedTrack
    mode: str
    weights_preset: str
    results: list[Recommendation]
    latency_ms: float
    note: str | None = None


def _load_recommender() -> recommender.Recommender:
    """Snapshot of the library as it is now, so an edited key or tag counts at once.

    ``db.tracks`` already leaves out streaming tracks when the user hides them.
    """
    tracks: dict[str, dict[str, Any]] = db.tracks
    source = db.active_db
    tag_names = {t["id"]: t["name"] for t in source.list_mytags()}
    tag_ids: dict[str, list[str]] = {}
    if tag_names and db.mode == "xml":  # XML rows carry no TagIDs
        tag_ids = {tid: [m["id"] for m in source.get_track_mytags(tid)] for tid in list(tracks)}
    return recommender.Recommender(recommender.build_features(tracks, tag_ids), tag_names)


def _empty_note(bpm_tol: float, key_strict: bool) -> str:
    hints = []
    if bpm_tol < recommender.WIDER_BPM_TOL:
        hints.append(f"bpm_tol={recommender.WIDER_BPM_TOL}")
    if key_strict:
        hints.append("key_strict=false")
    return "No track of the library fits." + (f" Try {' and '.join(hints)}." if hints else "")


@router.get("/local", dependencies=[Depends(require_session)])
def recommend_local(
    track_id: str = Query(min_length=1, max_length=200),
    limit: int = Query(20, ge=1, le=50),
    bpm_tol: float = Query(recommender.DEFAULT_BPM_TOL, ge=0.01, le=0.15),
    key_strict: bool = False,
    weights_preset: recommender.WeightsPreset = "key_first",
    log_events: bool = True,
) -> RecommendResponse:
    """Library tracks that mix well after ``track_id``, best first. One seed per request.

    ``key_strict``: only the same key scores; other keys can still appear through BPM plus
    genre or tags. A recording that is in the library twice is listed once.

    404: the seed is not in the library. 422: it has no BPM or key yet.
    """
    start = time.perf_counter()
    ranker = _load_recommender()
    try:
        seed = ranker.seed(track_id)
        rows = ranker.local(
            seed.id,
            limit=limit,
            bpm_tol=bpm_tol,
            key_strict=key_strict,
            weights_preset=weights_preset,
        )
    except recommender.SeedNotFound as e:
        raise HTTPException(status_code=404, detail="Track not found in the library.") from e
    except recommender.SeedNotAnalyzed as e:
        logger.warning("recommender.seed_not_analyzed seed_id=%s", e)
        raise HTTPException(
            status_code=422, detail="Seed track has no BPM/key analysis. Run analysis first."
        ) from e
    latency_ms = round((time.perf_counter() - start) * 1000, 1)

    note = None if rows else _empty_note(bpm_tol, key_strict)
    logger.info(
        "recommender.local.served seed_id=%s count=%d latency_ms=%.1f weights_preset=%s "
        "bpm_tol=%s key_strict=%s",
        seed.id,
        len(rows),
        latency_ms,
        weights_preset,
        bpm_tol,
        key_strict,
    )
    if log_events:
        recommender.log_event(
            seed.id, "local", weights_preset, [r.track_id for r in rows], latency_ms
        )
    return RecommendResponse(
        seed=SeedTrack(
            id=seed.id,
            title=seed.title,
            artist=seed.artist,
            bpm=seed.bpm or 0.0,
            camelot=seed.camelot or "",
        ),
        mode="local",
        weights_preset=weights_preset,
        results=[
            Recommendation(
                track_id=r.track_id,
                title=r.track.title,
                artist=r.track.artist,
                bpm=r.track.bpm,
                camelot=r.track.camelot,
                streaming=r.track.streaming,
                score=r.score,
                reasons=r.reasons,
            )
            for r in rows
        ],
        latency_ms=latency_ms,
        note=note,
    )
