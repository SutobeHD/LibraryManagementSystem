"""Sound scan: compute the missing sound vectors of the library in the background.

New analyses store their vector themselves; this fills in the tracks analysed before that
existed. One run at a time, at most ``MAX_WORKERS`` files side by side in processes of low
priority, so the app and playback stay smooth. The analysis pools of the app use nearly
every core at normal priority and are no fit for hours of work, hence a pool of its own.

There is no saved job: every finished track is a row in ``track_vectors.db``, and a start
skips the rows that still match their file. So a run that was cancelled, or ended with the
app, goes on where it stopped. Audio files are only read.
"""

from __future__ import annotations

import logging
import multiprocessing
import os
import sys
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Collection, Mapping
from concurrent.futures import (
    FIRST_COMPLETED,
    BrokenExecutor,
    Executor,
    Future,
    ProcessPoolExecutor,
    wait,
)
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.database import _STREAMING_PREFIXES

from . import track_vector_store
from .track_vector_builder import VECTOR_VERSION, VectorUnavailableError, vector_of_file

logger = logging.getLogger("APP_MAIN")

MAX_WORKERS = 2
#: Failed tracks listed in the status; the count goes on.
MAX_FAILURES_LISTED = 20
#: Give up when this many files in a row take their process down: then it is not the files.
MAX_CRASHES = 5
_LOG_EVERY = 100


class BackfillBusyError(RuntimeError):
    """A run is going on already."""


class BackfillClosedError(RuntimeError):
    """The app is shutting down, no run starts any more."""


@dataclass(frozen=True, slots=True)
class Job:
    track_id: str
    title: str
    path: str


@dataclass(slots=True)
class Plan:
    """What a start found in the library."""

    jobs: list[Job] = field(default_factory=list)
    up_to_date: int = 0
    missing: int = 0
    streaming: int = 0
    #: Rows of tracks that are neither in the library nor on the disk any more.
    removed: int = 0


# --- Planning -----------------------------------------------------------------------


def _signature(path: str) -> tuple[int, int] | None:
    """Size and mtime of a file, None when it is not there."""
    try:
        st = os.stat(path)
    except (OSError, ValueError):
        return None
    return st.st_size, st.st_mtime_ns


def make_plan(tracks: Mapping[str, Mapping[str, Any]], only: Collection[str] | None = None) -> Plan:
    """Tracks without a vector that fits their file. ``only`` limits it to some track ids."""
    plan = Plan()
    stored = track_vector_store.signatures()
    in_library: set[str] = set()
    seen: set[str] = set()
    for track_id, track in list(tracks.items()):
        path = track.get("path") or ""
        chosen = only is None or track_id in only
        if not path or path.startswith(_STREAMING_PREFIXES):
            plan.streaming += chosen
            continue
        key = track_vector_store.path_key(path)
        in_library.add(key)
        if not chosen or key in seen:  # two library entries of one file: one job
            continue
        seen.add(key)
        signature = _signature(path)
        if signature is None:
            plan.missing += 1
        elif stored.get(key) == (*signature, VECTOR_VERSION):
            plan.up_to_date += 1
        else:
            plan.jobs.append(Job(track_id, track.get("Title") or Path(path).name, path))
    if in_library:
        plan.removed = _forget_gone(stored.keys() - in_library)
    return plan


def _forget_gone(keys: Collection[str]) -> int:
    """Remove rows whose file is gone. A drive that is not plugged in proves nothing."""
    gone = [k for k in keys if os.path.isdir(Path(k).anchor or "/") and not os.path.exists(k)]
    return track_vector_store.delete_keys(gone) if gone else 0


# --- Worker process -----------------------------------------------------------------


def _low_priority() -> None:
    """Initializer of a worker: everything else on the computer goes first."""
    try:
        import psutil

        me = psutil.Process()
        me.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS if sys.platform == "win32" else 10)
    except Exception as e:  # an initializer that raises breaks the whole pool
        logger.warning("op=vector_backfill low_priority_failed err=%s", type(e).__name__)


def compute_and_store(path: str) -> str | None:
    """Store the vector of one file; the reason in words when it has none."""
    try:
        track_vector_store.put(path, vector_of_file(path))
        return None
    except VectorUnavailableError as e:
        track_vector_store.delete(path)  # a row of the former content would be wrong
        return str(e)
    except FileNotFoundError:
        return "the file is gone"
    except Exception as e:  # decoders raise anything; one bad file must not end the run
        logger.warning("vector_extraction_failed err=%s", type(e).__name__)
        return f"the file cannot be read ({type(e).__name__})"


def make_pool(workers: int) -> Executor:
    return ProcessPoolExecutor(
        max_workers=workers,
        mp_context=multiprocessing.get_context("spawn"),
        initializer=_low_priority,
    )


# --- Run ----------------------------------------------------------------------------


class Backfill:
    """The one background run. ``status`` is cheap enough to poll."""

    def __init__(
        self,
        compute: Callable[[str], str | None] = compute_and_store,
        pool_factory: Callable[[int], Executor] = make_pool,
    ) -> None:
        self._compute = compute
        self._pool_factory = pool_factory
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._closed = False
        self._thread: threading.Thread | None = None
        self._busy = False
        self._current: list[str] = []
        self._run_started = 0.0
        self._status: dict[str, Any] = self._blank("idle")

    @staticmethod
    def _blank(state: str, **values: Any) -> dict[str, Any]:
        return {
            "state": state,
            "job_id": None,
            "workers": 0,
            "total": 0,
            "done": 0,
            "stored": 0,
            "failed": 0,
            "up_to_date": 0,
            "missing": 0,
            "streaming": 0,
            "removed": 0,
            "failures": [],
            "started_at": None,
            "finished_at": None,
            "error": None,
            **values,
        }

    def start(
        self,
        tracks: Mapping[str, Mapping[str, Any]],
        only: Collection[str] | None = None,
        workers: int = MAX_WORKERS,
    ) -> dict[str, Any]:
        """Plan the run and begin it.

        Raises ``BackfillBusyError`` while one is going on, ``BackfillClosedError`` after
        ``close``.
        """
        workers = max(1, min(MAX_WORKERS, workers))
        with self._lock:
            if self._closed:
                raise BackfillClosedError
            if self._busy:
                raise BackfillBusyError(self._status["job_id"])
            self._busy = True
            self._cancel.clear()
            self._status = self._blank(
                "preparing", job_id=uuid.uuid4().hex, workers=workers, started_at=time.time()
            )
        try:
            plan = make_plan(tracks, only)
            with self._lock:
                self._status.update(
                    total=len(plan.jobs),
                    up_to_date=plan.up_to_date,
                    missing=plan.missing,
                    streaming=plan.streaming,
                    removed=plan.removed,
                )
                if not self._cancel.is_set():
                    self._status["state"] = "running"
                self._run_started = time.monotonic()
            logger.info(
                "backfill_started total=%d up_to_date=%d missing=%d workers=%d",
                *(len(plan.jobs), plan.up_to_date, plan.missing, workers),
            )
            thread = threading.Thread(
                target=self._run, args=(plan.jobs, workers), name="vector-backfill", daemon=True
            )
            thread.start()
            self._thread = thread
        except BaseException as e:
            self._finish("failed", f"The scan could not start ({type(e).__name__}).")
            raise
        return self.status()

    def cancel(self) -> bool:
        """Stop after the tracks in work. False when nothing is running."""
        with self._lock:
            if not self._busy:
                return False
            self._cancel.set()
            self._status["state"] = "stopping"
        return True

    def close(self) -> None:
        """End the run for good because the app exits; call it before the workers are killed.

        Once this returns, the run hands no file to a process any more: a dead worker is
        then the exit at work, not a crash that calls for a new pool.
        """
        with self._lock:
            self._closed = True
        self.cancel()

    def join(self, timeout: float | None = None) -> bool:
        """Wait for the end of the run. True when it is over."""
        if self._thread is not None:
            self._thread.join(timeout)
        return not self._busy

    def status(self) -> dict[str, Any]:
        with self._lock:
            s = {**self._status, "failures": list(self._status["failures"])}
            s["current"] = list(self._current)
            elapsed = time.monotonic() - self._run_started
        end = s["finished_at"] or time.time()
        s["elapsed_s"] = round(end - s["started_at"], 1) if s["started_at"] else None
        s["eta_s"] = None
        if s["state"] == "running" and s["done"]:
            s["eta_s"] = round(elapsed / s["done"] * (s["total"] - s["done"]))
        return s

    def _finish(self, state: str, error: str | None = None) -> None:
        with self._lock:
            self._status.update(state=state, error=error, finished_at=time.time())
            self._current = []
            self._busy = False
            s = self._status
            logger.info(
                "backfill_ended state=%s done=%d total=%d stored=%d failed=%d",
                *(state, s["done"], s["total"], s["stored"], s["failed"]),
            )

    def _record(self, job: Job, problem: str | None) -> None:
        with self._lock:
            s = self._status
            s["done"] += 1
            s["failed" if problem else "stored"] += 1
            if problem and len(s["failures"]) < MAX_FAILURES_LISTED:
                s["failures"].append(
                    {"track_id": job.track_id, "title": job.title, "reason": problem}
                )
            done, total, failed = s["done"], s["total"], s["failed"]
        if done % _LOG_EVERY == 0:
            logger.info("backfill_progress done=%d total=%d failed=%d", done, total, failed)

    def _run(self, jobs: list[Job], workers: int) -> None:
        try:
            error = self._work(deque(jobs), workers) if jobs else None
        except Exception as e:
            logger.exception("backfill_failed")
            error = f"The scan broke off ({type(e).__name__})."
        if error:
            self._finish("failed", error)
            return
        with self._lock:
            complete = self._status["done"] == self._status["total"]
        self._finish("finished" if complete else "cancelled")

    def _work(self, waiting: deque[Job], workers: int) -> str | None:
        """Hand the jobs to the pool, never more than run at once. An error text ends the run.

        A process that dies takes every file in work with it, without saying which one it
        was. Those are repeated one at a time, so only the guilty file counts as failed.
        """
        running: dict[Future[str | None], Job] = {}
        one_by_one = crashes = 0
        pool = self._pool_factory(workers)
        try:
            while waiting or running:
                if self._cancel.is_set():
                    waiting.clear()
                broken = False
                while waiting and len(running) < (1 if one_by_one else workers):
                    # submit() starts the processes. Under the lock, so that none can start
                    # after cancel() or close() has returned.
                    with self._lock:
                        if self._cancel.is_set():
                            break
                        try:
                            running[pool.submit(self._compute, waiting[0].path)] = waiting[0]
                        except BrokenExecutor:  # died while idle
                            broken = True
                            break
                    waiting.popleft()
                with self._lock:
                    self._current = [j.title for j in running.values()]
                lost: list[Job] = []
                for future in wait(running, return_when=FIRST_COMPLETED).done:
                    job = running.pop(future)
                    try:
                        problem = future.result()
                    except BrokenExecutor:
                        lost.append(job)
                        continue
                    self._record(job, problem)
                    one_by_one, crashes = max(0, one_by_one - 1), 0
                if not (broken or lost):
                    continue
                if self._cancel.is_set():  # nothing is repeated, the next start does it
                    return None
                lost += running.values()
                running.clear()
                pool.shutdown(wait=False)
                if len(lost) == 1:
                    self._record(lost[0], "this file makes the scan process crash")
                    one_by_one, crashes = max(0, one_by_one - 1), crashes + 1
                    if crashes >= MAX_CRASHES:
                        return "The scan process keeps crashing."
                elif lost:
                    waiting.extendleft(reversed(lost))
                    one_by_one = len(lost)
                pool = self._pool_factory(workers)
            return None
        finally:
            pool.shutdown(wait=True, cancel_futures=True)


backfill = Backfill()
