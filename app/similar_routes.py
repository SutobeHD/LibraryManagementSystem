"""``GET /api/similar/local`` (tracks that sound alike) and ``/api/track-vectors/backfill``.

The search reads the loaded library and the stored sound vectors. The scan behind
``backfill`` fills the vector store in the background (``app/track_vector_backfill.py``).
Library, tags and audio files stay untouched.

Both modules are imported on first use: they need numpy, which must not load at boot
(``tests/test_librosa_lazy_import.py``).
"""

from __future__ import annotations

import logging
import time
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app import recommender
from app.auth import require_session
from app.database import db

logger = logging.getLogger("APP_MAIN")

SLOW_QUERY_MS = 150.0

router = APIRouter(prefix="/api", tags=["similar-tracks"], dependencies=[Depends(require_session)])


class SimilarReason(BaseModel):
    feature: str
    subscore: float
    text: str


class SimilarTrackOut(BaseModel):
    track_id: str
    title: str
    artist: str
    bpm: float | None
    camelot: str | None
    score: float
    reasons: list[SimilarReason]


class SimilarResponse(BaseModel):
    seed_track_id: str
    results: list[SimilarTrackOut]
    #: Library tracks with a file that cannot appear yet: no sound data.
    unanalysed_count: int
    vector_version: int
    latency_ms: float
    #: Plain words for an empty or limited answer.
    note: str | None = None


def _playlist_mates(track_id: str) -> set[str]:
    """Tracks that share a playlist with this one. Folders and smart lists do not count.

    Reads the members the backend holds in memory, not ``db.get_playlist_track_ids``: that
    asks rbox once per playlist, 0.3-0.4 s for 226 playlists on a request thread. A change
    made outside the app since the library was loaded is not seen, which is fine for a filter.
    """
    members = db.active_db.playlists_tracks
    mates: set[str] = set()
    for playlist in list(db.playlists):
        if str(playlist.get("Type")) != "1":
            continue
        # Live mode keeps ids, XML mode the track dicts themselves.
        ids = {
            str(m.get("id") or m.get("TrackID")) if isinstance(m, dict) else str(m)
            for m in list(members.get(str(playlist["ID"]), ()))
        }
        if track_id in ids:
            mates |= ids
    return mates


@router.get("/similar/local")
def similar_local(
    seed_track_id: str = Query(min_length=1, max_length=200),
    limit: int = Query(20, ge=1, le=100),
    exclude_same_artist: bool = True,
    exclude_same_playlist: bool = True,
    bpm_window: float = Query(0.06, ge=0.0, le=1.0),
    duration_window_pct: float = Query(0.5, ge=0.0, le=1.0),
    key_strict: bool = False,
    weights: str | None = Query(None, max_length=300),
) -> SimilarResponse:
    """Library tracks that sound like ``seed_track_id``, best first, each with its reasons.

    ``bpm_window`` / ``duration_window_pct``: largest difference as a share of the seed
    (0.06 = 6 %); 1 switches the filter off. ``weights`` overrides single parts, for example
    ``timbre=0.6,harmony=0``.

    404: the seed is not in the library. 422: it has no sound data, or bad ``weights``.
    """
    from app import recommender_similar
    from app.track_vector_builder import VECTOR_VERSION

    start = time.perf_counter()
    try:
        parsed = recommender_similar.parse_weights(weights)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=f"weights: {e}.") from e
    source = db.active_db
    tag_names = {str(t["id"]): t["name"] for t in source.list_mytags()}
    tags_of = None
    if tag_names and db.mode == "xml":  # XML rows carry no TagIDs

        def tags_of(tid: str) -> list[str]:
            return [str(m["id"]) for m in source.get_track_mytags(tid)]

    try:
        found = recommender_similar.find_similar(
            seed_track_id,
            db.tracks,
            recommender_similar.load_index(),
            limit=limit,
            weights=parsed,
            filters=recommender_similar.Filters(
                bpm_window=bpm_window if bpm_window < 1 else None,
                duration_window=duration_window_pct if duration_window_pct < 1 else None,
                same_artist=exclude_same_artist,
                key_strict=key_strict,
                playlist_mates=_playlist_mates(seed_track_id) if exclude_same_playlist else (),
            ),
            tags_of=tags_of,
            tag_names=tag_names,
        )
    except recommender.SeedNotFound as e:
        raise HTTPException(status_code=404, detail="Track not found in the library.") from e
    except recommender_similar.VectorMissing as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    latency_ms = round((time.perf_counter() - start) * 1000, 1)
    logger.info(
        "%s seed_id=%s count=%d unanalysed=%d latency_ms=%.1f",
        "similar_query_slow" if latency_ms > SLOW_QUERY_MS else "similar_query",
        seed_track_id,
        len(found.rows),
        found.unanalysed,
        latency_ms,
    )
    return SimilarResponse(
        seed_track_id=seed_track_id,
        results=[
            SimilarTrackOut(
                track_id=r.track.id,
                title=r.track.title,
                artist=r.track.artist,
                bpm=r.track.bpm,
                camelot=r.track.camelot,
                score=r.score,
                reasons=[
                    SimilarReason(feature=x.feature, subscore=x.subscore, text=x.text)
                    for x in r.reasons
                ],
            )
            for r in found.rows
        ],
        unanalysed_count=found.unanalysed,
        vector_version=VECTOR_VERSION,
        latency_ms=latency_ms,
        note=found.note,
    )


# --- Sound scan ----------------------------------------------------------------------


class BackfillRequest(BaseModel):
    #: Only these tracks; default is the whole library.
    track_ids: list[str] | None = Field(default=None, min_length=1, max_length=50_000)
    #: Files computed side by side.
    workers: Literal[1, 2] = 2


class BackfillFailure(BaseModel):
    track_id: str
    title: str
    reason: str


class BackfillStatus(BaseModel):
    state: Literal["idle", "preparing", "running", "stopping", "finished", "cancelled", "failed"]
    job_id: str | None
    workers: int
    #: Tracks this run has to compute; ``done`` = ``stored`` + ``failed``.
    total: int
    done: int
    stored: int
    failed: int
    #: Tracks the start skipped: vector still valid, file missing, streaming.
    up_to_date: int
    missing: int
    streaming: int
    #: Stored vectors dropped because file and library entry are gone.
    removed: int
    failures: list[BackfillFailure]
    current: list[str]
    started_at: float | None
    finished_at: float | None
    elapsed_s: float | None
    eta_s: int | None
    error: str | None


@router.post("/track-vectors/backfill", status_code=202)
def start_backfill(body: BackfillRequest | None = None) -> BackfillStatus:
    """Compute the missing sound vectors in the background and answer with the first status.

    A later start goes on where the last run stopped. 409: a run is going on. 404: a track
    id is unknown. 422: the library is empty. 503: the app is shutting down.
    """
    from app import track_vector_backfill

    body = body or BackfillRequest()
    tracks: dict[str, dict[str, Any]] = db.tracks
    if not tracks:
        raise HTTPException(status_code=422, detail="No library is loaded.")
    only = None if body.track_ids is None else set(body.track_ids)
    if only and (unknown := sum(tid not in tracks for tid in only)):
        raise HTTPException(status_code=404, detail=f"{unknown} tracks are not in the library.")
    try:
        status = track_vector_backfill.backfill.start(tracks, only, body.workers)
    except track_vector_backfill.BackfillBusyError as e:
        raise HTTPException(status_code=409, detail="The sound scan is already running.") from e
    except track_vector_backfill.BackfillClosedError as e:
        raise HTTPException(status_code=503, detail="The app is shutting down.") from e
    return BackfillStatus(**status)


@router.get("/track-vectors/backfill")
def backfill_status() -> BackfillStatus:
    """The current run, else the last one since the app started, else ``idle``."""
    from app import track_vector_backfill

    return BackfillStatus(**track_vector_backfill.backfill.status())


@router.post("/track-vectors/backfill/cancel")
def cancel_backfill() -> BackfillStatus:
    """Stop after the tracks in work; what is stored stays. 409: nothing is running."""
    from app import track_vector_backfill

    if not track_vector_backfill.backfill.cancel():
        raise HTTPException(status_code=409, detail="The sound scan is not running.")
    return BackfillStatus(**track_vector_backfill.backfill.status())
