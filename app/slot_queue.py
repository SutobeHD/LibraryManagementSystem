"""A FIFO job queue with a fixed number of worker threads.

Why not ``ThreadPoolExecutor``: its threads are joined at interpreter exit, so closing the
app would wait for every queued download. These are daemon threads that end when the queue
is empty.
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from collections.abc import Callable

logger = logging.getLogger(__name__)


class SlotQueue:
    """Runs submitted jobs, at most ``limit`` at a time, in the order they came."""

    def __init__(self, name: str, limit: int) -> None:
        self._name = name
        self._limit = max(1, limit)
        self._lock = threading.Lock()
        self._first: deque[Callable[[], None]] = deque()
        self._jobs: deque[Callable[[], None]] = deque()
        self._workers = 0

    def submit(self, job: Callable[[], None], *, first: bool = False) -> None:
        """Queue a job and return at once. ``first``: before all jobs queued without it."""
        with self._lock:
            (self._first if first else self._jobs).append(job)
            if self._workers >= self._limit:
                return
            self._workers += 1
        try:
            threading.Thread(target=self._work, daemon=True, name=self._name).start()
        except RuntimeError:  # no thread to be had: do not keep the slot
            with self._lock:
                self._workers -= 1
            raise

    def _work(self) -> None:
        while True:
            with self._lock:
                if not (self._first or self._jobs):
                    self._workers -= 1
                    return
                job = (self._first or self._jobs).popleft()
            try:
                job()
            except BaseException as exc:
                # BaseException: rbox (pyo3) panics are no Exception. Whatever a job
                # raises, the slot must go on to the next one.
                logger.error("[%s] job failed: %s", self._name, exc, exc_info=True)
