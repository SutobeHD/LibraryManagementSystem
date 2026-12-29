"""One-time repair of AIFF rows that earlier builds stored with FileType 6 instead of 12.

``scan`` counts the rows, ``start_repair`` rewrites them, ``start_undo`` takes one batch
back. Only ``djmdContent.FileType`` is set; rbox itself stamps ``updated_at`` and
``rb_local_usn`` of the row and the ``localUpdateCount`` counter in ``agentRegistry``.

One rbox row write costs about 0.1 s (2868 rows took minutes on a library copy), so a run
is a background job. rbox holds the GIL for that whole time, so the run sleeps
``ROW_PAUSE_S`` between rows: without it every request of the app waits. Everything that may refuse it (another run, no rows, snapshot,
manifest) happens before the first write and before ``start_*`` returns.

Safety net per run: a ``master.db`` snapshot next to the library
(``phrase_db_writer.backup_master_db``, the newest ``SNAPSHOT_KEEP`` stay) and a manifest
``format-swap-backups/file-type-repair/<batch id>.json`` with each row's old code. The
manifest is saved every ``SAVE_EVERY`` rows: after a crash a row may still say ``planned``
although it was written, so undo and the count for the UI compare planned rows with the
library.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

from app import library_format_swap as lfs
from app import phrase_db_writer as snapshots
from app.database import db_lock

logger = logging.getLogger(__name__)

OLD_CODE = lfs.FILE_TYPE_AIFF_OLD
NEW_CODE = lfs.FILE_TYPE_AIFF

SNAPSHOT_MARKER = ".filetypebak-"
SNAPSHOT_KEEP = 3
SAMPLE_LIMIT = 20
#: Problem rows in the job answer; the manifest names all of them.
PROBLEM_LIMIT = 50
#: Changed tracks the job answer names, so the user finds the trial tracks in Rekordbox.
NAME_LIMIT = 5
SAVE_EVERY = 25
#: Free time for the rest of the app after each row write. Simulated with 112 ms writes that
#: hold the GIL: 8 parallel requests took 11 s without a pause and 0.01 s with this one.
ROW_PAUSE_S = 0.05
# A virus scanner or indexer can hold the just written file open for a moment on Windows.
_REPLACE_ATTEMPTS = 10
_REPLACE_RETRY_S = 0.1

_BATCH_ID_FORMAT = "%Y%m%d-%H%M%S-%f"
_BATCH_ID_RE = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9]{6}")

# Row states in a manifest.
_PLANNED = "planned"
_CHANGED = "changed"
_SKIPPED = "skipped"
_FAILED = "failed"
_NOT_REACHED = "not_reached"
_UNDONE = "undone"
_UNDO_SKIPPED = "undo_skipped"
_UNDOABLE = frozenset({_CHANGED, _PLANNED})


class RepairError(RuntimeError):
    """Refused before any write; the message is meant for the user."""

    status = 409


class UnknownBatch(RepairError):
    status = 404


class BackupFailed(RepairError):
    status = 500


@dataclass
class RepairJob:
    """Progress and result of the running or last run."""

    kind: Literal["repair", "undo"]
    batch_id: str = ""
    total: int = 0
    changed: int = 0
    skipped: int = 0
    failed: int = 0
    finished: bool = False
    aborted: bool = False
    error: str | None = None
    names: list[str] = field(default_factory=list)
    problems: list[dict[str, str]] = field(default_factory=list)


_job: RepairJob | None = None
_job_lock = threading.Lock()


def current_job() -> dict[str, Any] | None:
    """The running or last run of this session."""
    job = _job
    return asdict(job) if job else None


# ── Reading the library ───────────────────────────────────────────────────


def _is_aiff(path: Any) -> bool:
    return lfs.file_type_for(str(path or "")) == NEW_CODE


def _code(row: Any) -> int:
    return int(row.file_type or 0)


def _rows(live: Any) -> Iterator[Any]:
    for row in live.db.get_contents():
        if not getattr(row, "rb_local_deleted", False):
            yield row


def _codes(live: Any) -> dict[str, int]:
    with db_lock():
        return {str(row.id): _code(row) for row in live.db.get_contents()}


def _describe(live: Any, row: Any) -> dict[str, Any]:
    cached = (getattr(live, "tracks", None) or {}).get(str(row.id)) or {}
    path = str(row.folder_path or "").replace("\\", "/")
    return {
        "id": str(row.id),
        "title": str(row.title or ""),
        "artist": str(cached.get("Artist") or ""),
        "file_name": path.rsplit("/", 1)[-1],
        "file_type": _code(row),
    }


def scan(live: Any) -> dict[str, Any]:
    """Count the AIFF rows with the old code; other suffix/code mismatches are only reported."""
    to_repair = already_right = other = 0
    samples: list[dict[str, Any]] = []
    other_samples: list[dict[str, Any]] = []
    with db_lock():
        for row in _rows(live):
            expected = lfs.file_type_for(str(row.folder_path or ""))
            code = _code(row)
            if not expected or code in lfs.FILE_TYPES_STREAMING:
                continue
            if expected == code:
                already_right += expected == NEW_CODE
            elif expected == NEW_CODE and code == OLD_CODE:
                to_repair += 1
                if len(samples) < SAMPLE_LIMIT:
                    samples.append(_describe(live, row))
            else:
                other += 1
                if len(other_samples) < SAMPLE_LIMIT:
                    other_samples.append({**_describe(live, row), "expected": expected})
    return {
        "to_repair": to_repair,
        "already_right": already_right,
        "samples": samples,
        "other_mismatches": other,
        "other_samples": other_samples,
    }


# ── Manifests ─────────────────────────────────────────────────────────────


def _manifest_dir() -> Path:
    return lfs._backup_root() / "file-type-repair"


def _manifest_path(batch_id: str) -> Path:
    """Manifest file of ``batch_id``; the id comes from the client."""
    base = _manifest_dir().resolve()
    if _BATCH_ID_RE.fullmatch(batch_id):
        path = (base / f"{batch_id}.json").resolve()
        if path.is_relative_to(base):
            return path
    raise UnknownBatch("Unknown repair batch.")


def _new_batch_id() -> str:
    """Sortable UTC stamp that no manifest uses yet (the Windows clock ticks in 16 ms steps)."""
    now = datetime.now(timezone.utc)
    while _manifest_path(now.strftime(_BATCH_ID_FORMAT)).exists():
        now += timedelta(microseconds=1)
    return now.strftime(_BATCH_ID_FORMAT)


def _save(manifest: dict[str, Any]) -> None:
    path = _manifest_path(manifest["batch_id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    for attempt in range(1, _REPLACE_ATTEMPTS + 1):
        try:
            tmp.replace(path)
            return
        except PermissionError:
            if attempt == _REPLACE_ATTEMPTS:
                raise
            time.sleep(_REPLACE_RETRY_S)


def _load(path: Path) -> dict[str, Any]:
    manifest = json.loads(path.read_text(encoding="utf-8"))
    rows = manifest.get("rows") if isinstance(manifest, dict) else None
    if not isinstance(rows, list) or not all(
        isinstance(r, dict) and {"id", "old", "state"} <= r.keys() for r in rows
    ):
        raise ValueError(f"not a repair manifest: {path.name}")
    return manifest


def _same_library(manifest: dict[str, Any], db_path: str) -> bool:
    return os.path.normcase(str(manifest.get("db_path"))) == os.path.normcase(db_path)


def _manifests(db_path: str) -> Iterator[tuple[str, dict[str, Any]]]:
    """Batch id and manifest of each run on this library, newest first."""
    for path in sorted(_manifest_dir().glob("*.json"), reverse=True):
        try:
            manifest = _load(path)
        except (OSError, ValueError) as exc:
            logger.warning("op=filetype_repair manifest=%s unreadable err=%s", path.name, exc)
            continue
        if _same_library(manifest, db_path):
            yield path.stem, manifest


def _undoable(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    return [r for r in manifest["rows"] if r["state"] in _UNDOABLE]


def _drop_unwritten(manifest: dict[str, Any], codes: dict[str, int], newer: set[str]) -> None:
    """Take rows a crashed run never reached off the undo list.

    ``newer`` = the rows of all later runs. A later run only lists rows that still had the
    old code, so this run did not write them, whatever code they carry now.
    """
    for row in manifest["rows"]:
        if row["state"] == _PLANNED and (row["id"] in newer or codes.get(row["id"]) == row["old"]):
            row["state"] = _NOT_REACHED


def _has_planned(manifest: dict[str, Any]) -> bool:
    return any(r["state"] == _PLANNED for r in manifest["rows"])


def last_batch(live: Any, db_path: str) -> dict[str, Any] | None:
    """The newest batch of this library that can be undone, else its newest one."""
    newest: dict[str, Any] | None = None
    codes: dict[str, int] | None = None
    newer: set[str] = set()
    for batch_id, manifest in _manifests(db_path):
        if _has_planned(manifest):
            codes = codes if codes is not None else _codes(live)
            _drop_unwritten(manifest, codes, newer)
        newer.update(r["id"] for r in manifest["rows"])
        left = len(_undoable(manifest))
        undone = sum(r["state"] == _UNDONE for r in manifest["rows"])
        batch = {
            "id": batch_id,
            "created_at": manifest.get("created_at", ""),
            "count": left or undone,
            "can_undo": left > 0,
            "undone": undone > 0 and not left,
        }
        if left:
            return batch
        newest = newest or batch
    return newest


# ── Runs ──────────────────────────────────────────────────────────────────


def _snapshot(db_path: str) -> str:
    try:
        with db_lock():
            created = snapshots.backup_master_db(db_path, marker=SNAPSHOT_MARKER)
            if not created:
                raise FileNotFoundError(db_path)
            snapshots.prune_backup_sets(db_path, marker=SNAPSHOT_MARKER, keep=SNAPSHOT_KEEP)
    except OSError as exc:
        logger.error("op=filetype_repair snapshot failed err=%s", exc)
        raise BackupFailed(
            "The Rekordbox database could not be backed up. Nothing was changed."
        ) from exc
    return created[0]


def _save_or_refuse(manifest: dict[str, Any]) -> None:
    try:
        _save(manifest)
    except OSError as exc:
        logger.error("op=filetype_repair manifest not written err=%s", exc)
        raise BackupFailed("The undo list could not be written. Nothing was changed.") from exc


def _set_code(live: Any, content_id: str, old: int, new: int) -> tuple[str, str | None]:
    """Write ``new`` over ``old`` in one row: ``(track name, why it was skipped)``.

    Read, check and write under one lock: ``update_content`` writes the whole row back.
    """
    with db_lock():
        mdb = live.db
        row = mdb.get_content_by_id(content_id)
        if row is None or getattr(row, "rb_local_deleted", False):
            return content_id, "no longer in the library"
        name = str(row.title or "") or _describe(live, row)["file_name"] or content_id
        if not _is_aiff(row.folder_path):
            return name, "no longer an AIFF file"
        if _code(row) != old:
            return name, f"type code is {_code(row)}, expected {old}"
        row.file_type = new
        mdb.update_content(row)
    return name, None


def _write_rows(
    live: Any,
    job: RepairJob,
    manifest: dict[str, Any],
    rows: list[dict[str, Any]],
    *,
    codes: tuple[int, int],
    states: tuple[str, str, str],
) -> None:
    """Rewrite ``rows`` from ``codes[0]`` to ``codes[1]``, re-read them, close the manifest.

    ``states`` = the state a row gets when it was written, skipped, failed.
    """
    old, new = codes
    written, skipped, failed = states
    names: dict[str, str] = {}
    outcome: dict[str, str] = {}
    for n, row in enumerate(rows):
        cid = row["id"]
        if n:
            time.sleep(ROW_PAUSE_S)  # outside db_lock, so a waiting request gets both
        if n and n % lfs.WATCHDOG_INTERVAL == 0 and lfs._check_rekordbox_running():
            job.aborted = True
            break
        try:
            names[cid], reason = _set_code(live, cid, old, new)
        except Exception as exc:  # rbox raises its own type
            logger.error("op=filetype_repair tid=%s status=failed err=%s", cid, exc)
            if "Rekordbox is running" in str(exc):
                job.aborted = True
                break
            outcome[cid], row["reason"] = failed, str(exc)
            job.failed += 1
        else:
            if reason:
                outcome[cid], row["reason"] = skipped, reason
                job.skipped += 1
            else:
                outcome[cid] = written
                row.pop("reason", None)
                job.changed += 1
        row["state"] = outcome[cid]
        if (n + 1) % SAVE_EVERY == 0:
            try:
                _save(manifest)
            except OSError as exc:
                logger.warning("op=filetype_repair manifest not updated err=%s", exc)

    _check_result(live, job, rows, outcome, new, (written, failed))
    for row in rows:
        if row["id"] in outcome:
            row["state"] = outcome[row["id"]]
        elif job.kind == "repair":
            row["state"] = _NOT_REACHED
    done = list(outcome.values())
    # Counted from ``outcome``: a failed undo keeps its row state, so it can be repeated.
    job.changed, job.skipped, job.failed = (done.count(s) for s in states)
    job.names = [names[i] for i, s in outcome.items() if s == written and i in names][:NAME_LIMIT]
    job.problems = [
        {"id": r["id"], "name": names.get(r["id"], r["id"]), "reason": r.get("reason", "")}
        for r in rows
        if outcome.get(r["id"]) in (skipped, failed)
    ][:PROBLEM_LIMIT]


def _check_result(
    live: Any,
    job: RepairJob,
    rows: list[dict[str, Any]],
    outcome: dict[str, str],
    new: int,
    states: tuple[str, str],
) -> None:
    """Correct ``outcome`` with what the library really holds now."""
    written, failed = states
    try:
        found = _codes(live)
    except Exception as exc:  # rbox raises its own type
        logger.error("op=filetype_repair re-read failed err=%s", exc)
        job.error = "The result could not be read back from the library."
        return
    for row in rows:
        state, code = outcome.get(row["id"]), found.get(row["id"])
        if state == written and code != new:
            outcome[row["id"]], row["reason"] = failed, f"reads back as type code {code}"
        elif state == failed and code == new:
            outcome[row["id"]] = written
            row.pop("reason", None)


def _run_job(job: RepairJob, prepare: Callable[[], Callable[[], None]]) -> dict[str, Any]:
    """Run ``prepare`` and the writes it returns in one thread; return once it is prepared.

    One thread, because it holds the converter's engine lock from the first read to the
    last write. An error in ``prepare`` is raised here and leaves no job behind.
    """
    global _job
    with _job_lock:
        if _job and not _job.finished:
            raise RepairError("A repair is already running. Wait until it is finished.")
        previous, _job = _job, job
    ready: Future[None] = Future()

    def _work() -> None:
        global _job
        if not lfs._engine_lock.acquire(blocking=False):
            _job = previous
            ready.set_exception(RepairError("A format conversion is running. Try again later."))
            return
        try:
            try:
                write = prepare()
            except Exception as exc:  # handed to the request; rbox raises its own type
                _job = previous
                ready.set_exception(exc)
                return
            ready.set_result(None)
            try:
                write()
            except Exception as exc:  # last resort: the job must end, or no new one starts
                logger.exception("op=filetype_repair kind=%s crashed", job.kind)
                job.error = f"{type(exc).__name__}: {exc}"
        finally:
            lfs._engine_lock.release()
            job.finished = True

    threading.Thread(target=_work, daemon=True, name=f"file-type-{job.kind}").start()
    ready.result()
    return asdict(job)


def _finish(job: RepairJob, manifest: dict[str, Any]) -> None:
    try:
        _save(manifest)
    except OSError as exc:
        # The rows still say "planned" there, which undo covers.
        logger.error("op=filetype_repair manifest not finished err=%s", exc)
        job.error = job.error or "The undo list could not be updated."
    logger.info(
        "op=filetype_repair kind=%s batch=%s total=%d changed=%d skipped=%d failed=%d aborted=%s",
        job.kind,
        job.batch_id,
        job.total,
        job.changed,
        job.skipped,
        job.failed,
        job.aborted,
    )


def start_repair(live: Any, db_path: str, limit: int | None = None) -> dict[str, Any]:
    """Start rewriting 6 -> 12 for all (or the first ``limit``) old AIFF rows."""
    job = RepairJob("repair")

    def prepare() -> Callable[[], None]:
        with db_lock():
            ids = [
                str(r.id) for r in _rows(live) if _is_aiff(r.folder_path) and _code(r) == OLD_CODE
            ][:limit]
        if not ids:
            raise RepairError("No AIFF track has the old type code.")
        snapshot = _snapshot(db_path)
        manifest: dict[str, Any] = {
            "batch_id": _new_batch_id(),
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "db_path": db_path,
            "snapshot": snapshot,
            "new": NEW_CODE,
            "state": "running",
            "rows": [{"id": i, "old": OLD_CODE, "state": _PLANNED} for i in ids],
        }
        _save_or_refuse(manifest)
        job.batch_id, job.total = manifest["batch_id"], len(ids)

        def write() -> None:
            _write_rows(
                live,
                job,
                manifest,
                manifest["rows"],
                codes=(OLD_CODE, NEW_CODE),
                states=(_CHANGED, _SKIPPED, _FAILED),
            )
            manifest["state"] = "aborted" if job.aborted else "finished"
            _finish(job, manifest)

        return write

    return _run_job(job, prepare)


def start_undo(live: Any, db_path: str, batch_id: str) -> dict[str, Any]:
    """Start setting the rows of one batch back to 6, as far as they still carry 12."""
    path = _manifest_path(batch_id)
    job = RepairJob("undo", batch_id=batch_id)

    def prepare() -> Callable[[], None]:
        try:
            manifest = _load(path)
        except FileNotFoundError as exc:
            raise UnknownBatch("Unknown repair batch.") from exc
        except (OSError, ValueError) as exc:
            logger.error("op=filetype_repair manifest=%s unreadable err=%s", path.name, exc)
            raise RepairError("The undo list of this repair cannot be read.") from exc
        if not _same_library(manifest, db_path):
            raise RepairError("This repair belongs to another library.")
        if _has_planned(manifest):
            newer = {
                row["id"]
                for later, other in _manifests(db_path)
                if later > batch_id
                for row in other["rows"]
            }
            _drop_unwritten(manifest, _codes(live), newer)
        rows = _undoable(manifest)
        if not rows:
            _save_or_refuse(manifest)
            raise RepairError("This repair is already undone.")
        manifest["undo_snapshot"] = _snapshot(db_path)
        manifest["state"] = "undoing"
        _save_or_refuse(manifest)
        job.total = len(rows)

        def write() -> None:
            _write_rows(
                live,
                job,
                manifest,
                rows,
                codes=(NEW_CODE, OLD_CODE),
                states=(_UNDONE, _UNDO_SKIPPED, _CHANGED),
            )
            manifest["state"] = "partly_undone" if _undoable(manifest) else "undone"
            _finish(job, manifest)

        return write

    return _run_job(job, prepare)
