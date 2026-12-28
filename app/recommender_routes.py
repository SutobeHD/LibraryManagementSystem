"""``GET /api/recommend/local`` and ``/soundcloud`` — which track fits after this one.

``local`` ranks the loaded library with ``app/recommender.py``, ``soundcloud`` the tracks
SoundCloud lists as related. The library, the audio files and the SoundCloud account stay
untouched; the only write is one line in the app's own event log, off with
``log_events=false``.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Literal

import requests
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from app import recommender, recommender_soundcloud, soundcloud_auth
from app.auth import require_session
from app.database import db
from app.soundcloud_api import AuthExpiredError, RateLimitError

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


class SoundCloudRecommendation(Recommendation):
    """``track_id`` is ``soundcloud:tracks:<id>``, ``artist`` the uploader."""

    permalink_url: str
    artwork_url: str
    duration_ms: int
    genre: str
    #: The same recording in the library (only with ``hide_owned=false``).
    local_track_id: str | None


class SoundCloudResponse(BaseModel):
    seed: SeedTrack
    #: None when the seed was not found on SoundCloud.
    seed_sc_id: str | None
    mode: str
    weights_preset: str
    results: list[SoundCloudRecommendation]
    #: Related tracks left out because the library has them.
    filtered_count: int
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


def _seed(ranker: recommender.Recommender, track_id: str) -> recommender.TrackFeatures:
    """The seed track, or the HTTP error both routes answer."""
    try:
        return ranker.seed(track_id)
    except recommender.SeedNotFound as e:
        raise HTTPException(status_code=404, detail="Track not found in the library.") from e
    except recommender.SeedNotAnalyzed as e:
        logger.warning("recommender.seed_not_analyzed seed_id=%s", e)
        raise HTTPException(
            status_code=422, detail="Seed track has no BPM/key analysis. Run analysis first."
        ) from e


def _seed_model(seed: recommender.TrackFeatures) -> SeedTrack:
    return SeedTrack(
        id=seed.id,
        title=seed.title,
        artist=seed.artist,
        bpm=seed.bpm or 0.0,
        camelot=seed.camelot or "",
    )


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
    seed = _seed(ranker, track_id)
    rows = ranker.local(
        seed.id,
        limit=limit,
        bpm_tol=bpm_tol,
        key_strict=key_strict,
        weights_preset=weights_preset,
    )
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
        seed=_seed_model(seed),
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


def _ask_soundcloud(seed_id: str, row: dict[str, Any]) -> tuple[str | None, list[dict[str, Any]]]:
    """SoundCloud id of the seed and its related tracks, or a readable HTTP error.

    A missing or expired login is a 503 and not a 401: the app answers a 401 with its login
    flow, and a recommendation must never open one.
    """

    def _read(token: str) -> tuple[str | None, list[dict[str, Any]]]:
        sc_id = recommender_soundcloud.seed_sc_id(seed_id, row, token)
        return sc_id, recommender_soundcloud.related_tracks(sc_id, token) if sc_id else []

    try:
        return soundcloud_auth.with_fresh_token(_read)
    except AuthExpiredError as e:
        status, error = 503, e
        detail = "SoundCloud is not connected or the login has expired. Connect it in the settings."
    except RateLimitError as e:
        status, error = 429, e
        detail = "SoundCloud allows no more requests right now. Try again in a few minutes."
    except (soundcloud_auth.TransientRefreshError, requests.RequestException, ValueError) as e:
        status, error = 503, e
        detail = "SoundCloud does not answer right now. Try again later."
    logger.warning(
        "recommender.sc_fetch_fail seed_id=%s err_type=%s", seed_id, type(error).__name__
    )
    raise HTTPException(status_code=status, detail=detail) from error


@router.get("/soundcloud", dependencies=[Depends(require_session)])
def recommend_soundcloud(
    track_id: str = Query(min_length=1, max_length=200),
    limit: int = Query(20, ge=1, le=50),
    source: Literal["related"] = "related",
    hide_owned: bool = True,
    log_events: bool = True,
) -> SoundCloudResponse:
    """Tracks SoundCloud lists as related to ``track_id`` (a library track), best fit first.

    At most two reads on SoundCloud, kept for five minutes. ``hide_owned``: leave out what
    the library already has.

    404: the seed is not in the library. 422: it has no BPM or key yet. 429: SoundCloud's
    rate limit. 503: not connected, or SoundCloud does not answer. A seed that SoundCloud
    does not have is an empty answer with a ``note``.
    """
    start = time.perf_counter()
    ranker = _load_recommender()
    seed = _seed(ranker, track_id)
    tracks: dict[str, dict[str, Any]] = {str(tid): t for tid, t in list(db.tracks.items())}
    sc_id, related = _ask_soundcloud(seed.id, tracks.get(seed.id, {}))
    owned = recommender_soundcloud.owned_ids(related, tracks) if related else {}
    # The seed itself and other uploads of it are no recommendation, owned or not.
    others = [t for t in related if t["sc_id"] != sc_id and owned.get(t["sc_id"]) != seed.id]
    shown = [t for t in others if not (hide_owned and t["sc_id"] in owned)]
    filtered = len(others) - len(shown)
    rows = ranker.soundcloud(
        seed.id, [recommender_soundcloud.features(t, seed.genre) for t in shown], limit
    )
    latency_ms = round((time.perf_counter() - start) * 1000, 1)

    note = None
    if sc_id is None:
        note = "This track was not found on SoundCloud."
    elif not rows:
        note = (
            "The library already has every related track. Try hide_owned=false."
            if filtered
            else "SoundCloud lists no related tracks."
        )
    logger.info(
        "recommender.sc.served seed_id=%s count=%d latency_ms=%.1f hide_owned=%s filtered_count=%d",
        seed.id,
        len(rows),
        latency_ms,
        hide_owned,
        filtered,
    )
    if log_events:
        recommender.log_event(
            seed.id, "soundcloud", "key_first", [r.track_id for r in rows], latency_ms
        )
    by_id = {t["sc_id"]: t for t in shown}
    return SoundCloudResponse(
        seed=_seed_model(seed),
        seed_sc_id=sc_id,
        mode="soundcloud",
        weights_preset="key_first",
        results=[
            SoundCloudRecommendation(
                track_id=r.track_id,
                title=r.track.title,
                artist=r.track.artist,
                bpm=r.track.bpm,
                camelot=r.track.camelot,
                streaming=True,
                score=r.score,
                reasons=r.reasons,
                permalink_url=by_id[r.track_id]["permalink_url"],
                artwork_url=by_id[r.track_id]["artwork_url"],
                duration_ms=by_id[r.track_id]["duration_ms"],
                genre=by_id[r.track_id]["genre"],
                local_track_id=owned.get(r.track_id),
            )
            for r in rows
        ],
        filtered_count=filtered,
        latency_ms=latency_ms,
        note=note,
    )
