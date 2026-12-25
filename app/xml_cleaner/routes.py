"""``/api/xml/clean/*``: report on a Rekordbox XML, preview of the fixes, clean copy.

Never touches the library this app has open; loading an XML is ``POST /api/xml/import``.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable
from pathlib import Path, PureWindowsPath
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field

from app.auth import require_session

from .service import BadChoice, Busy, Choice, NotFound, cleaner
from .source import XmlSourceError
from .writer import Choices

router = APIRouter(
    prefix="/api/xml/clean", tags=["xml-cleaner"], dependencies=[Depends(require_session)]
)


class ScanReq(BaseModel):
    path: str = Field(max_length=4096)
    #: Compare the sound of files that look alike (decodes them once, then cached).
    audio: bool = True


class FixReq(BaseModel):
    exclude: list[int] = Field(default_factory=list)
    keep: dict[int, int] = Field(default_factory=dict)


class FixesReq(BaseModel):
    fixes: dict[str, FixReq] = Field(default_factory=dict)

    def choices(self) -> Choices:
        return {k: Choice(set(f.exclude), dict(f.keep)) for k, f in self.fixes.items()}


def _call(fn: Callable[..., dict[str, Any]], *args: Any, **kwargs: Any) -> dict[str, Any]:
    try:
        return fn(*args, **kwargs)
    except Busy as e:
        raise HTTPException(409, "The XML Cleaner is still working on another file.") from e
    except NotFound as e:
        raise HTTPException(404, "This scan is no longer open. Scan the file again.") from e
    except BadChoice as e:
        raise HTTPException(422, str(e)) from e
    except XmlSourceError as e:
        raise HTTPException(400, str(e)) from e


def _xml_path(raw: str) -> Path:
    """Absolute path of a local ``.xml`` file, or HTTP 400 / 404."""
    text = raw.strip().strip('"')
    if text.replace("/", "\\").startswith("\\\\"):
        # Opening it would send this computer's Windows login to the server it names.
        raise HTTPException(
            400, "Copy the file to a local drive first, network paths are not read."
        )
    path = Path(text)
    if not path.is_absolute() or path.suffix.lower() != ".xml":
        raise HTTPException(400, "Choose an .xml file with its full path.")
    path = Path(os.path.normpath(path))
    if not path.is_file():
        raise HTTPException(404, "There is no such file.")
    return path


@router.post("/scan")
def scan(req: ScanReq) -> dict[str, Any]:
    """Start the check of a file on this computer. Returns the job."""
    return _call(cleaner.start_scan, _xml_path(req.path), audio=req.audio)


@router.post("/upload")
async def upload(file: UploadFile = File(...), audio: bool = Form(True)) -> dict[str, Any]:
    """Start the check of an uploaded file; its clean copy goes to the app's export folder."""
    name = PureWindowsPath(file.filename or "").name
    if not name.lower().endswith(".xml"):
        raise HTTPException(400, "Only .xml files can be checked.")

    def _work() -> dict[str, Any]:
        return cleaner.start_scan(
            cleaner.stage_upload(file.file), name=name, uploaded=True, audio=audio
        )

    return await asyncio.to_thread(_call, _work)


@router.get("/jobs/{job_id}")
def job(job_id: str) -> dict[str, Any]:
    """Stage, percent and, when done, the result of a scan or a write."""
    return _call(cleaner.job, job_id)


@router.post("/jobs/{job_id}/cancel")
def cancel(job_id: str) -> dict[str, Any]:
    return _call(cleaner.cancel, job_id)


@router.get("/scans/{scan_id}/items")
def items(
    scan_id: str,
    kind: str,
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
) -> dict[str, Any]:
    """One page of the findings of a kind."""
    return _call(cleaner.items, scan_id, kind, offset, limit)


@router.post("/scans/{scan_id}/preview")
def preview(scan_id: str, req: FixesReq) -> dict[str, Any]:
    """Numbers of the copy the picked fixes would give. Writes nothing."""
    return _call(cleaner.preview, scan_id, req.choices())


@router.post("/scans/{scan_id}/write")
def write(scan_id: str, req: FixesReq) -> dict[str, Any]:
    """Start writing the clean copy under a new name. Returns the job."""
    return _call(cleaner.start_write, scan_id, req.choices())


@router.delete("/scans/{scan_id}")
def discard(scan_id: str) -> dict[str, Any]:
    """Forget a scan and its staged upload."""

    def _drop() -> dict[str, Any]:
        cleaner.discard(scan_id)
        return {"status": "success"}

    return _call(_drop)
