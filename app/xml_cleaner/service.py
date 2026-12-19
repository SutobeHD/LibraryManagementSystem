"""One scan in memory, one background job at a time: scan a file, then write its clean copy."""

from __future__ import annotations

import logging
import shutil
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO

from app.config import EXPORT_DIR, TEMP_DIR

from . import defects, files, writer
from .defects import Report
from .source import CHUNK_BYTES, MAX_XML_BYTES, Cancelled, Source, XmlSourceError, open_source
from .writer import Choice, Choices

logger = logging.getLogger("XML_CLEANER")


class Busy(Exception):
    """A scan or a write is still running."""


class NotFound(Exception):
    """No such job or scan (the app was restarted, or a newer scan replaced it)."""


class BadChoice(ValueError):
    """The picked fixes do not belong to this report."""


@dataclass(slots=True)
class Job:
    kind: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    status: str = "running"
    stage: str = ""
    done: int = 0
    total: int = 0
    error: str | None = None
    result: dict[str, Any] | None = None
    started: float = field(default_factory=time.monotonic)
    cancel: threading.Event = field(default_factory=threading.Event)

    def step(self, stage: str, done: int, total: int) -> None:
        self.stage, self.done, self.total = stage, done, total

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.id,
            "kind": self.kind,
            "status": self.status,
            "stage": self.stage,
            "done": self.done,
            "total": self.total,
            "percent": int(100 * self.done / self.total) if self.total else 0,
            "error": self.error,
            "result": self.result,
        }


@dataclass(slots=True)
class Scan:
    id: str
    name: str
    folder: Path
    uploaded: bool
    source: Source
    report: Report
    disk: files.Disk
    seconds: float


class XmlCleaner:
    def __init__(self, work_dir: Path | None = None, export_dir: Path | None = None) -> None:
        self.work_dir = work_dir or TEMP_DIR / "xml_cleaner"
        self.export_dir = export_dir or EXPORT_DIR
        self._lock = threading.Lock()
        self._job: Job | None = None
        self._scan: Scan | None = None

    # ── jobs ──────────────────────────────────────────────────────────────────

    def _start(self, kind: str, work: Callable[[Job], dict[str, Any]]) -> dict[str, Any]:
        job = Job(kind)
        with self._lock:
            if self._job is not None and self._job.status == "running":
                raise Busy
            self._job = job
        threading.Thread(
            target=self._run, args=(job, work), name="xml-cleaner", daemon=True
        ).start()
        return job.to_dict()

    def _run(self, job: Job, work: Callable[[Job], dict[str, Any]]) -> None:
        status = "failed"
        try:
            job.result = work(job)
            status = "done"
        except Cancelled:
            status = "cancelled"
        except XmlSourceError as e:
            job.error = str(e)
        except OSError as e:
            job.error = f"{e.strerror or e}"
            logger.warning("op=%s err=%s", job.kind, e)
        except Exception as e:
            # A worker thread has no other place to report a bug.
            job.error = "Unexpected error, see the log."
            logger.exception("op=%s err=%s", job.kind, e)
        finally:
            job.status = status
            logger.info(
                "op=%s status=%s elapsed=%.1fs", job.kind, status, time.monotonic() - job.started
            )

    def job(self, job_id: str) -> dict[str, Any]:
        job = self._job
        if job is None or job.id != job_id:
            raise NotFound
        return job.to_dict()

    def cancel(self, job_id: str) -> dict[str, Any]:
        job = self._job
        if job is None or job.id != job_id:
            raise NotFound
        job.cancel.set()
        return job.to_dict()

    # ── scan ──────────────────────────────────────────────────────────────────

    def _clear_work_dir(self) -> None:
        shutil.rmtree(self.work_dir, ignore_errors=True)
        self.work_dir.mkdir(parents=True, exist_ok=True)

    def stage_upload(self, src: BinaryIO) -> Path:
        """Keep an upload for the scan. Raises ``Busy`` / ``XmlSourceError``."""
        with self._lock:
            if self._job is not None and self._job.status == "running":
                raise Busy
            self._scan = None
            self._clear_work_dir()
        staged = self.work_dir / f"{uuid.uuid4().hex}.xml"
        size = 0
        with open(staged, "wb") as f:
            while chunk := src.read(CHUNK_BYTES):
                size += len(chunk)
                if size > MAX_XML_BYTES:
                    break
                f.write(chunk)
        if size > MAX_XML_BYTES:
            staged.unlink(missing_ok=True)
            raise XmlSourceError("The file is larger than 2 GB, more than the cleaner can read.")
        return staged

    def start_scan(
        self, path: Path, *, name: str | None = None, uploaded: bool = False, audio: bool = True
    ) -> dict[str, Any]:
        """Check ``path`` in the background; the job's result is the overview."""

        def work(job: Job) -> dict[str, Any]:
            self._scan = None
            if not uploaded:
                self._clear_work_dir()
            cancelled = job.cancel.is_set
            source = open_source(
                path,
                self.work_dir / f"{uuid.uuid4().hex}.repaired.xml",
                lambda done, total: job.step("read", done, total),
                cancelled,
            )
            disk = files.Disk()
            report = defects.analyse(source.index, source.repairs, disk, job.step, cancelled)
            if audio:
                # Here, not at the top: it loads numpy, which the app start must not wait for.
                from . import audio_twins

                audio_twins.find(report, job.step, cancelled)
            scan = Scan(
                id=job.id,
                name=name or path.name,
                folder=self.export_dir.resolve() if uploaded else path.parent,
                uploaded=uploaded,
                source=source,
                report=report,
                disk=disk,
                seconds=time.monotonic() - job.started,
            )
            self._scan = scan
            return self._overview(scan, audio)

        return self._start("scan", work)

    def scan(self, scan_id: str) -> Scan:
        scan = self._scan
        if scan is None or scan.id != scan_id:
            raise NotFound
        return scan

    def discard(self, scan_id: str) -> None:
        self.scan(scan_id)
        with self._lock:
            if self._job is not None and self._job.status == "running":
                raise Busy
            self._scan = None
            self._clear_work_dir()

    @staticmethod
    def _overview(scan: Scan, audio: bool) -> dict[str, Any]:
        report, index = scan.report, scan.source.index
        repairs = report.repairs
        return {
            "scan_id": scan.id,
            "name": scan.name,
            "folder": str(scan.folder),
            "uploaded": scan.uploaded,
            "size": index.size,
            "product": index.product,
            "sha256": scan.source.original_sha256,
            "seconds": round(scan.seconds, 1),
            "tracks": len(index.tracks),
            "playlists": sum(1 for n in index.nodes if n.attrs.get("Type") == "1"),
            "entries": sum(len(n.entries) for n in index.nodes),
            "kinds": [
                {
                    "kind": kind,
                    "count": report.count(kind),
                    "fixable": report.fixable(kind),
                    "selectable": kind in defects.SELECTABLE_KINDS,
                    "preselected": kind in report.preselected,
                }
                for kind in defects.KINDS
            ],
            "repairs": {
                "control_chars": repairs.control_chars,
                "ampersands": repairs.ampersands,
                "bad_bytes": repairs.bad_bytes,
                "encoding": repairs.encoding,
            },
            "audio_compared": report.audio_files if audio else None,
            "audio_note": report.audio_note,
        }

    def items(self, scan_id: str, kind: str, offset: int, limit: int) -> dict[str, Any]:
        """One page of findings of ``kind``."""
        report = self.scan(scan_id).report
        rows = report.items.get(kind)
        if rows is None:
            raise BadChoice(f"No list for {kind[:40]!r}.")
        tracks = report.index.tracks

        def member(i: int) -> dict[str, Any]:
            return {
                "track": i,
                "label": defects.track_label(tracks[i], report.files[i]),
                "detail": defects.file_detail(tracks[i], report.files[i]),
                "path": report.files[i].path,
                "id": tracks[i].attrs.get("TrackID", ""),
                "cues": len(tracks[i].cues),
                "entries": report.usage[i],
            }

        return {
            "kind": kind,
            "total": len(rows),
            "offset": offset,
            "items": [
                {
                    "index": n,
                    "label": item.label,
                    "where": item.where,
                    "before": item.before,
                    "after": item.after,
                    "note": item.note,
                    "path": report.files[item.track].path if item.track >= 0 else "",
                    "members": [member(i) for i in item.members],
                    "keep": item.keep,
                }
                for n, item in enumerate(rows[offset : offset + limit], start=offset)
            ],
        }

    # ── copy ──────────────────────────────────────────────────────────────────

    @staticmethod
    def check_choices(report: Report, choices: Choices) -> None:
        for kind, choice in choices.items():
            if kind not in defects.SELECTABLE_KINDS:
                raise BadChoice(f"Unknown fix {kind[:40]!r}.")
            items = report.items[kind]
            if any(not 0 <= n < len(items) for n in (*choice.exclude, *choice.keep)):
                raise BadChoice(f"A picked row is not in the list of {kind!r}.")
            if any(track not in items[n].members for n, track in choice.keep.items()):
                raise BadChoice("The entry to keep is not one of its group.")

    def preview(self, scan_id: str, choices: Choices) -> dict[str, Any]:
        """Numbers of the copy these picks would give."""
        report = self.scan(scan_id).report
        self.check_choices(report, choices)
        return writer.summary(report, writer.decide(report, choices))

    def start_write(self, scan_id: str, choices: Choices) -> dict[str, Any]:
        scan = self.scan(scan_id)
        self.check_choices(scan.report, choices)

        def work(job: Job) -> dict[str, Any]:
            out = writer.decide(scan.report, choices)
            scan.folder.mkdir(parents=True, exist_ok=True)
            copy = writer.write_copy(
                scan.source,
                scan.report,
                out,
                scan.folder,
                Path(scan.name).stem,
                job.step,
                job.cancel.is_set,
            )
            return {
                "path": str(copy),
                "name": copy.name,
                "size": copy.stat().st_size,
                "original": None if scan.uploaded else str(scan.source.original),
                "original_sha256": scan.source.original_sha256,
                "summary": writer.summary(scan.report, out),
                "check": writer.remaining(scan.report, choices, copy, scan.disk),
            }

        return self._start("write", work)


cleaner = XmlCleaner()

__all__ = ["BadChoice", "Busy", "Choice", "NotFound", "XmlCleaner", "cleaner"]
