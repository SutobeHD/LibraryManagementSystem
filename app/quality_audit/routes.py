"""``/api/quality/*`` — report, background scan, per-track override, spectrogram, plan.

Mutations (scan start/stop, override) sit behind ``require_session``. Every
write lands in the audit's own store (``store.py``); nothing here writes audio
files, ANLZ files or Rekordbox's ``master.db``, so the Rekordbox-running guard
has nothing to block. It is still reported: Rekordbox keeps some files open, and
a file it locks fails to open (``retry_failed`` re-measures those later).
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field

from app.auth import require_session
from app.database import db

from . import origins, probe, scanner, store, tiers

logger = logging.getLogger("QUALITY_AUDIT")

router = APIRouter(prefix="/api/quality", tags=["quality-audit"])

REPORT_TTL_S = 30.0
PAGE_MAX = 2000
RB_CHECK_TTL_S = 10.0
#: Concurrent spectrogram renders (each decodes a whole file).
_render_slots = threading.BoundedSemaphore(2)

TierName = Literal["A", "B", "C", "D"]


def _tracks() -> list[dict[str, Any]]:
    src = db.tracks
    if isinstance(src, dict):
        return list(src.values())
    return list(src or [])


def _track(tid: str) -> dict[str, Any]:
    src = db.tracks
    t = src.get(str(tid)) if isinstance(src, dict) else None
    if t is None and not isinstance(src, dict):
        rows = src or []
        t = next((x for x in rows if str(x.get("ID") or x.get("id") or "") == str(tid)), None)
    if t is None:
        raise HTTPException(status_code=404, detail="track not found")
    return t


_report_cache: dict[str, Any] = {"key": None, "at": 0.0, "report": None}
_report_lock = threading.Lock()


def _report() -> dict[str, Any]:
    tracks = _tracks()
    key = (store.version(), id(db.tracks), len(tracks))
    with _report_lock:
        hit = _report_cache["report"]
        fresh = time.monotonic() - _report_cache["at"] < REPORT_TTL_S
        if hit is not None and _report_cache["key"] == key and fresh:
            return hit
    report = scanner.build_report(tracks)
    with _report_lock:
        _report_cache.update(key=key, at=time.monotonic(), report=report)
    return report


def _invalidate_report() -> None:
    with _report_lock:
        _report_cache.update(key=None, report=None)


_rb_state: dict[str, Any] = {"at": 0.0, "running": False}


def _rekordbox_running() -> bool:
    """Process check (cached); False when rbox is unavailable."""
    now = time.monotonic()
    if now - _rb_state["at"] < RB_CHECK_TTL_S:
        return bool(_rb_state["running"])
    try:
        import rbox

        running = bool(rbox.is_rekordbox_running())
    except Exception as e:  # compiled extension: the raised type is not contractual
        logger.warning("quality: is_rekordbox_running() failed err=%s", e)
        running = False
    _rb_state.update(at=now, running=running)
    return running


def _status() -> dict[str, Any]:
    s = scanner.scanner.status()
    s["rekordbox_running"] = _rekordbox_running()
    s["stored"] = store.count_measurements()
    return s


@router.get("/report")
def quality_report(
    background: BackgroundTasks,
    tier: TierName | Literal["none"] | None = None,
    flag: str | None = None,
    action: Literal["upgrade", "keep"] | None = None,
    measured: bool | None = None,
    q: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=200, ge=1, le=PAGE_MAX),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """Tier counts for the whole library + one filtered page of rows."""
    if flag is not None and flag not in tiers.FLAGS:
        raise HTTPException(status_code=422, detail=f"unknown flag {flag!r}")
    report = _report()
    background.add_task(origins.pin)  # after the response: it opens every new record's file
    rows = scanner.filter_rows(
        report["rows"], tier=tier, flag=flag, measured=measured, action=action, q=q
    )
    return {
        "summary": report["summary"],
        "total": len(rows),
        "offset": offset,
        "rows": rows[offset : offset + limit],
        "scan": _status(),
    }


@router.get("/plan")
def quality_plan() -> dict[str, Any]:
    """Re-format plan: every C/D track with its suggested action (list only)."""
    rows = [r for r in _report()["rows"] if r.get("action")]
    rows = scanner.filter_rows(rows)
    counts: dict[str, dict[str, int]] = {}
    for r in rows:
        bucket = counts.setdefault(r["tier"], {})
        bucket[r["action"]] = bucket.get(r["action"], 0) + 1
    return {"counts": counts, "total": len(rows), "rows": rows}


@router.get("/status")
def quality_status() -> dict[str, Any]:
    return _status()


class ScanReq(BaseModel):
    track_ids: list[str] | None = Field(default=None, max_length=50000)
    rescan: bool = False
    retry_failed: bool = False
    workers: int = Field(default=scanner.DEFAULT_WORKERS, ge=1, le=scanner.MAX_WORKERS)


@router.post("/scan", dependencies=[Depends(require_session)])
def quality_scan(req: ScanReq) -> dict[str, Any]:
    """Start (or resume) the background scan. Already measured files are skipped."""
    tracks = _tracks()
    ids = set(map(str, req.track_ids)) if req.track_ids is not None else None
    if req.retry_failed:
        failed = scanner.failed_track_ids(tracks)
        ids = failed if ids is None else ids & failed
    jobs = scanner.scan_jobs(tracks, ids, only_unmeasured=not (req.rescan or req.retry_failed))
    try:
        scanner.scanner.start(jobs, workers=req.workers, rescan=req.rescan or req.retry_failed)
    except scanner.ScanBusyError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    _invalidate_report()
    return _status()


@router.post("/stop", dependencies=[Depends(require_session)])
def quality_stop() -> dict[str, Any]:
    """Stop the scan; finished measurements stay stored, the next start resumes."""
    scanner.scanner.stop()
    return _status()


@router.get("/track/{tid}")
def quality_track(tid: str) -> dict[str, Any]:
    track = _track(tid)
    scanner.adopt_moved(_tracks())
    return scanner.track_detail(track)


class OverrideReq(BaseModel):
    tier: TierName | None = None  # None clears the override
    note: str = Field(default="", max_length=500)


@router.post("/track/{tid}/override", dependencies=[Depends(require_session)])
def quality_override(tid: str, req: OverrideReq) -> dict[str, Any]:
    """Set (or with ``tier: null`` clear) the user's tier for one track."""
    track = _track(tid)
    path = str(track.get("path") or "")
    if scanner.is_stream(path):
        raise HTTPException(status_code=422, detail="streams have no tier")
    scanner.adopt_moved(_tracks())  # an override set before a rename is cleared, not revived
    key = store.path_key(path)
    if req.tier is None:
        store.clear_override(key)
    else:
        sig = probe.file_signature(path)
        store.set_override(
            key,
            req.tier,
            req.note.strip(),
            sig[0] if sig else None,
            sig[1] if sig else None,
            track_id=str(track.get("ID") or tid),
        )
    _invalidate_report()
    return scanner.track_detail(track)


@router.get("/track/{tid}/spectrogram.png")
def quality_spectrogram(tid: str) -> Response:
    """Spectrogram with the tier lines; decoded on demand (read-only on the file)."""
    # numpy + scipy + Pillow load on the first render, not when app.main imports this router.
    from . import spectrogram

    track = _track(tid)
    path = str(track.get("path") or "")
    if scanner.is_stream(path):
        raise HTTPException(status_code=422, detail="streams have no file")
    title = " - ".join(x for x in (track.get("Artist"), track.get("Title")) if x) or path
    if not _render_slots.acquire(timeout=60):
        raise HTTPException(status_code=503, detail="spectrogram renderer busy")
    try:
        png = spectrogram.spectrogram_png(path, title=title)
    except spectrogram.SpectrogramError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    finally:
        _render_slots.release()
    return Response(
        content=png, media_type="image/png", headers={"Cache-Control": "private, max-age=300"}
    )
