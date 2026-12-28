"""The one process pool for audio analysis; it ends itself when nothing uses it.

``AudioAnalyzer`` and ``AnalysisEngine`` used to own a pool each, with up to
``cpu_count - 1`` workers that lived until the app quit. One worker holds ~250 MB of RAM
(1.7 GB committed) after its first track, so an idle app kept several GB.

``shared_pool()`` hands out one long-lived object. The real ``ProcessPoolExecutor``
behind it starts with the first job and is dropped after ``IDLE_SHUTDOWN_S`` without
one. Callers may therefore keep the object: ``submit()`` always finds a live pool.

Standard library only: ``app.main`` imports this at boot.
"""

import contextlib
import logging
import os
import tempfile
import threading
import time
from collections.abc import Callable
from concurrent.futures import Executor, Future, ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from functools import partial
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: Worker processes at most. Each one peaks at ~2.4 GB while it analyses.
MAX_WORKERS = 2

#: The worker processes end after this long without a job. The next analysis then pays
#: the start of a new worker and its librosa import again.
IDLE_SHUTDOWN_S = 300.0

#: Name prefix of the WAV the beat tracker hands to madmom (system temp folder).
BEATS_TEMP_PREFIX = "rbpro_beats_"

#: Left-over working files are only removed when older than this: a second backend on the
#: same PC may still be using its own.
STALE_FILE_AGE_S = 3600.0


def _worker_count() -> int:
    return max(1, min(MAX_WORKERS, (os.cpu_count() or 2) - 1))


class _Job:
    """One submitted call, open from before the inner ``submit()`` until it is done."""

    def __init__(self) -> None:
        self.future: Future | None = None
        self.started = threading.Event()  # a worker has it (or it is over)
        self.abandoned = False  # its caller gave up waiting


class AnalysisPool(Executor):
    """Executor whose worker processes start on demand and end when idle.

    Locks: ``_lock`` guards the state and is never held while the inner pool is called,
    because the inner pool runs our done callback under its own lock. ``_submit_lock``
    keeps the order of ``_open`` equal to the order of the inner queue; the callback
    does not take it.
    """

    def __init__(
        self,
        idle_s: float = IDLE_SHUTDOWN_S,
        executor_factory: Callable[..., Any] = ProcessPoolExecutor,
        timer_factory: Callable[..., Any] = threading.Timer,
    ) -> None:
        self._idle_s = idle_s
        self._executor_factory = executor_factory
        self._timer_factory = timer_factory
        self._lock = threading.Lock()
        self._submit_lock = threading.Lock()
        self._inner: Any = None
        self._workers = 1
        self._open: list[_Job] = []  # in queue order
        self._timer: Any = None

    # -- jobs ------------------------------------------------------------------

    def submit(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Future:
        with self._submit_lock:
            try:
                return self._submit_once(fn, args, kwargs)
            except BrokenProcessPool:
                # The pool broke between the check and the call; the next one is new.
                return self._submit_once(fn, args, kwargs)

    def _submit_once(self, fn: Callable[..., Any], args: tuple, kwargs: dict) -> Future:
        job = _Job()
        with self._lock:
            self._cancel_timer()
            # A dead worker breaks a ProcessPoolExecutor for good (``_broken`` is set
            # before its futures fail): replace it, its jobs already carry the error.
            if self._inner is None or getattr(self._inner, "_broken", False):
                self._workers = _worker_count()
                self._inner = self._executor_factory(max_workers=self._workers)
            inner = self._inner
            self._open.append(job)
            self._mark_started()
        try:
            future = inner.submit(fn, *args, **kwargs)
        except BaseException:
            self._finished(job)
            raise
        with self._lock:
            job.future = future
        future.add_done_callback(partial(self._finished, job))
        return future

    def _mark_started(self) -> None:
        """The queue is first in, first out: the oldest open jobs are the running ones.

        ``Future.running()`` cannot tell: it is already True for a job that only sits in
        the workers' call queue.
        """
        for job in self._open[: self._workers]:
            job.started.set()

    def _finished(self, job: _Job, _future: Future | None = None) -> None:
        """Done callback. Runs in the inner pool's thread: must not wait for that pool."""
        with self._lock:
            if job in self._open:
                self._open.remove(job)
            job.started.set()
            self._mark_started()
            if not self._open and self._inner is not None:
                self._start_timer()

    def result_of(self, future: Future, timeout: float) -> Any:
        """``future.result(timeout)`` whose clock starts when a worker takes the job.

        Waiting in line never times out. A future this pool does not know (or one that
        is over) is waited for as usual.
        """
        with self._lock:
            job = next((j for j in self._open if j.future is future), None)
        if job is None:
            return future.result(timeout=timeout)
        job.started.wait()
        try:
            return future.result(timeout=timeout)
        except TimeoutError:
            if not future.done():
                self._abandon(job)
            raise

    def _abandon(self, job: _Job) -> None:
        """Note a job nobody waits for; end the workers once such jobs hold all of them.

        One stuck job leaves the other worker free and may still finish. With every
        worker stuck, all later jobs would wait in line for good.
        """
        with self._lock:
            job.abandoned = True
            running = self._open[: self._workers]
            if len(running) < self._workers or not all(j.abandoned for j in running):
                return
            inner, self._inner = self._inner, None
        logger.error("Analysis pool: every worker is stuck in a timed-out job, ending them")
        for process in list((getattr(inner, "_processes", None) or {}).values()):
            with contextlib.suppress(OSError, ValueError, AttributeError):
                process.terminate()

    # -- end of the workers ----------------------------------------------------

    def _start_timer(self) -> None:
        self._cancel_timer()
        timer = self._timer_factory(self._idle_s, self._idle_over)
        timer.daemon = True
        self._timer = timer
        timer.start()

    def _cancel_timer(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _idle_over(self) -> None:
        with self._lock:
            # A timer that fired just before its cancel() finds an open job here, or a
            # newer timer; ending a pool that is idle again a little early is harmless.
            if self._open or self._inner is None:
                return
            inner, self._inner = self._inner, None
            self._cancel_timer()
        logger.info("Analysis pool idle for %.0f s: ending its worker processes", self._idle_s)
        inner.shutdown(wait=False)

    def shutdown(self, wait: bool = False, *, cancel_futures: bool = False) -> None:
        """End the workers now; running jobs finish. A later ``submit()`` starts new ones."""
        with self._submit_lock, self._lock:
            self._cancel_timer()
            inner, self._inner = self._inner, None
        if inner is not None:
            inner.shutdown(wait=wait, cancel_futures=cancel_futures)


_POOL = AnalysisPool()


def shared_pool() -> AnalysisPool:
    """The app's analysis pool, the same object on every call."""
    return _POOL


def result_when_run(executor: Any, future: Future, timeout: float) -> Any:
    """Result of ``future``; ``timeout`` counts from the start of the job, not its submit."""
    if isinstance(executor, AnalysisPool):
        return executor.result_of(future, timeout)
    return future.result(timeout=timeout)


def purge_stale_beat_files(folder: Path | None = None) -> int:
    """Remove beat-tracker WAVs that a killed worker left in the temp folder."""
    removed = 0
    oldest_kept = time.time() - STALE_FILE_AGE_S
    for path in (folder or Path(tempfile.gettempdir())).glob(f"{BEATS_TEMP_PREFIX}*.wav"):
        with contextlib.suppress(OSError):
            if path.is_file() and path.stat().st_mtime < oldest_kept:
                path.unlink()
                removed += 1
    return removed
