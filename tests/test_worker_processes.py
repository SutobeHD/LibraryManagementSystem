"""Pool workers must not outlive the backend process.

``os._exit`` on shutdown (and a crash or kill) used to leave ProcessPoolExecutor
workers blocked on their call queue forever. Both tests run the pool in a child
interpreter, so no pool of the pytest process itself is touched.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import psutil

REPO_ROOT = Path(__file__).resolve().parent.parent

# The worker imports ``app`` like a real pool worker does (its task functions live
# in the package); that import is what arms the parent-death guard.
_PARENT = """
import importlib
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor

import app


def main() -> None:
    pool = ProcessPoolExecutor(max_workers=1, initializer=importlib.import_module, initargs=("app",))
    print("worker", pool.submit(os.getpid).result(timeout=60), flush=True)
    if sys.argv[1] == "terminate":
        print("ended", app.terminate_worker_processes(), flush=True)
    time.sleep(120)


if __name__ == "__main__":
    main()
"""


# The real interpreter, not a venv launcher: on Windows the launcher keeps its whole
# process tree in a kill-on-close job, which would end the worker for us and hide a
# missing guard. The child only needs the standard library and the ``app`` package.
_PYTHON = getattr(sys, "_base_executable", None) or sys.executable


def _start(tmp_path: Path, mode: str) -> subprocess.Popen[str]:
    script = tmp_path / "pool_parent.py"
    script.write_text(_PARENT, encoding="utf-8")
    return subprocess.Popen(
        [_PYTHON, str(script), mode],
        cwd=REPO_ROOT,
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
        stdout=subprocess.PIPE,
        text=True,
    )


def _read_value(proc: subprocess.Popen[str], key: str) -> int:
    assert proc.stdout is not None
    line = proc.stdout.readline().split()
    assert line[:1] == [key], f"expected '{key} <n>', got {line!r}"
    return int(line[1])


def _gone_within(pid: int, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not psutil.pid_exists(pid):
            return True
        try:
            if psutil.Process(pid).status() == psutil.STATUS_ZOMBIE:
                return True
        except psutil.NoSuchProcess:
            return True
        time.sleep(0.05)
    return False


def test_worker_exits_when_its_parent_is_killed(tmp_path: Path) -> None:
    proc = _start(tmp_path, "wait")
    try:
        worker = _read_value(proc, "worker")
        assert psutil.pid_exists(worker)
        proc.kill()
        proc.wait(timeout=10)
        assert _gone_within(worker, 10), "pool worker survived the death of its parent"
    finally:
        proc.kill()


def test_terminate_worker_processes_ends_the_pool(tmp_path: Path) -> None:
    proc = _start(tmp_path, "terminate")
    try:
        worker = _read_value(proc, "worker")
        assert _read_value(proc, "ended") == 1
        assert _gone_within(worker, 5), "worker still alive after terminate_worker_processes()"
        assert proc.poll() is None, "ending the workers must not end the parent"
    finally:
        proc.kill()
