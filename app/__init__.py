"""Backend package; inside a pool worker it arms a parent-death guard.

ProcessPoolExecutor workers (ANLZ parser, analysis pools) block on their call
queue and never notice that the backend is gone — ``os._exit`` on shutdown, a
crash, a kill: a multiprocessing queue hands both pipe ends to the worker, so
it never sees EOF. Each one stayed behind as an orphan (~190 MB) and, in the
frozen build, kept the PyInstaller temp dir locked so the bootloader could not
delete it. Workers only compute and hand results back; ending them loses nothing.
"""

import contextlib
import multiprocessing as _mp
import os as _os
import threading as _threading
import time as _time

# multiprocessing publishes the parent handle only after the worker has imported
# its main module — which is what imports this package under ``python -m app.main``.
_PARENT_HANDLE_WAIT_S = 10.0


def _watch_parent() -> None:
    """Exit this process when the process that started it is gone."""
    deadline = _time.monotonic() + _PARENT_HANDLE_WAIT_S
    parent = _mp.parent_process()
    while parent is None:
        if _time.monotonic() > deadline:  # not a multiprocessing child after all
            return
        _time.sleep(0.05)
        parent = _mp.parent_process()
    parent.join()
    _os._exit(0)


def _arm_parent_death_guard() -> None:
    _threading.Thread(target=_watch_parent, name="parent-death-guard", daemon=True).start()


def terminate_worker_processes() -> int:
    """End this process's pool workers; returns how many were running.

    For exits that skip the executors' own teardown (``os._exit`` / ``os.execv``).
    """
    workers = _mp.active_children()
    for worker in workers:
        with contextlib.suppress(OSError, ValueError, AttributeError):
            worker.terminate()
    for worker in workers:
        with contextlib.suppress(OSError, ValueError, AssertionError):
            worker.join(timeout=1.0)
    return len(workers)


# spawn / forkserver: the worker imports this package itself, under its worker name
# (same test app.auth uses to keep workers from minting a session token).
if _mp.current_process().name != "MainProcess":
    _arm_parent_death_guard()
# fork: the worker inherits the already-imported package, nothing is re-run.
if hasattr(_os, "register_at_fork"):
    _os.register_at_fork(after_in_child=_arm_parent_death_guard)
