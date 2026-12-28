"""The sound scan: plan, one run at a time, cancel, resume, crashes, a real worker process."""

from __future__ import annotations

import multiprocessing
import os
import sys
import threading
import time
from collections.abc import Iterator
from concurrent.futures import Executor, Future, ThreadPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from app import track_vector_backfill as tvf
from app import track_vector_store as tvs
from app.track_vector_builder import SAMPLE_RATE, SLICE_DIMS, VECTOR_VERSION

#: Only ends a test that hangs; no test measures time.
HANG_S = 120


@pytest.fixture(autouse=True)
def vector_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "db" / "vectors.db"
    monkeypatch.setenv(tvs.ENV_DB_PATH, str(path))
    return path


def slices() -> dict[str, np.ndarray]:
    return {n: np.ones(d, np.float32) for n, d in SLICE_DIMS.items()}


@pytest.fixture
def tracks(tmp_path: Path) -> dict[str, dict[str, Any]]:
    rows = {}
    for tid in "abcdef":
        path = tmp_path / f"{tid}.wav"
        path.write_bytes(tid.encode())
        rows[tid] = {"Title": f"T{tid}", "path": str(path)}
    return rows


class Gate:
    """Fake computation: stores a vector, after ``open()`` when it starts closed."""

    def __init__(self, closed: bool = False) -> None:
        self.calls: list[str] = []
        self.started = threading.Semaphore(0)
        self._open = threading.Event()
        self.most_at_once = self._now = 0
        self._lock = threading.Lock()
        if not closed:
            self.open()

    def open(self) -> None:
        self._open.set()

    def __call__(self, path: str) -> str | None:
        with self._lock:
            self.calls.append(Path(path).stem)
            self._now += 1
            self.most_at_once = max(self.most_at_once, self._now)
        self.started.release()
        assert self._open.wait(HANG_S)
        with self._lock:
            self._now -= 1
        if Path(path).stem == "c" and Path(path).read_bytes() == b"broken":
            return "no sound in the file"
        tvs.put(path, slices())
        return None


Runs = list[tuple[tvf.Backfill, Gate]]


@pytest.fixture
def runs() -> Iterator[Runs]:
    """Runs of a test; whatever happens, none of their threads outlives it."""
    made: Runs = []
    yield made
    for run, gate in made:
        run.cancel()
        gate.open()
        assert run.join(HANG_S)


def new_run(runs: Runs, closed: bool = False) -> tuple[tvf.Backfill, Gate]:
    gate = Gate(closed)
    run = tvf.Backfill(gate, ThreadPoolExecutor)
    runs.append((run, gate))
    return run, gate


def finished(run: tvf.Backfill) -> dict[str, Any]:
    assert run.join(HANG_S)
    return run.status()


# --- plan --------------------------------------------------------------------


def test_plan_sorts_the_library(tmp_path, tracks):
    tvs.put(tracks["a"]["path"], slices())
    tvs.put(tracks["b"]["path"], slices(), version=VECTOR_VERSION + 1)
    tvs.put(tracks["c"]["path"], slices())
    Path(tracks["c"]["path"]).write_bytes(b"new content")
    os.remove(tracks["d"]["path"])
    tracks["sc"] = {"Title": "S", "path": "soundcloud:tracks:1"}
    tracks["none"] = {"Title": "N", "path": None}
    tracks["e2"] = {"Title": "", "path": tracks["e"]["path"]}
    plan = tvf.make_plan(tracks)
    assert [j.track_id for j in plan.jobs] == ["b", "c", "e", "f"]
    assert (plan.up_to_date, plan.missing, plan.streaming, plan.removed) == (1, 1, 2, 0)
    assert [j.track_id for j in tvf.make_plan(tracks, {"b", "a"}).jobs] == ["b"]
    assert [j.title for j in tvf.make_plan(tracks, {"e2"}).jobs] == ["e.wav"]


def test_plan_forgets_only_what_is_gone_from_library_and_disk(tmp_path, tracks, monkeypatch):
    for tid in "abc":
        tvs.put(tracks[tid]["path"], slices())
    gone, unlisted, gone_but_listed = (tracks[t]["path"] for t in "abc")
    os.remove(gone)
    os.remove(gone_but_listed)
    del tracks["a"], tracks["b"]
    assert tvf.make_plan({}).removed == 0  # no library loaded proves nothing
    with monkeypatch.context() as m:
        m.setattr(tvf.os.path, "isdir", lambda _: False)  # its drive is not plugged in
        assert tvf.make_plan(tracks).removed == 0
    assert tvf.make_plan(tracks).removed == 1
    assert tvs.signatures().keys() == {tvs.path_key(unlisted), tvs.path_key(gone_but_listed)}


# --- run ---------------------------------------------------------------------


def test_run_stores_everything_and_reports_failures(tracks, runs):
    Path(tracks["c"]["path"]).write_bytes(b"broken")
    run, gate = new_run(runs)
    assert run.status()["state"] == "idle"
    assert run.start(tracks)["job_id"]
    s = finished(run)
    assert (s["state"], s["total"], s["done"], s["stored"], s["failed"]) == ("finished", 6, 6, 5, 1)
    assert s["failures"] == [{"track_id": "c", "title": "Tc", "reason": "no sound in the file"}]
    assert s["current"] == [] and s["error"] is None and s["finished_at"] >= s["started_at"]
    assert sorted(gate.calls) == list("abcdef") and len(tvs.signatures()) == 5


def test_second_start_is_refused_and_never_more_than_two_at_once(tracks, runs):
    run, gate = new_run(runs, closed=True)
    first = run.start(tracks, workers=99)
    assert first["workers"] == tvf.MAX_WORKERS == 2
    for _ in range(2):
        assert gate.started.acquire(timeout=HANG_S)
    with pytest.raises(tvf.BackfillBusyError):
        run.start(tracks)
    assert run.status()["job_id"] == first["job_id"]
    gate.open()
    assert finished(run)["stored"] == 6 and gate.most_at_once <= 2
    assert run.start(tracks)["job_id"] != first["job_id"]
    assert finished(run)["up_to_date"] == 6


def test_cancel_keeps_what_is_done_and_the_next_start_goes_on(tracks, runs):
    run, gate = new_run(runs, closed=True)
    run.start(tracks)
    for _ in range(2):
        assert gate.started.acquire(timeout=HANG_S)
    assert run.cancel() and run.status()["state"] == "stopping"
    gate.open()
    s = finished(run)
    assert (s["state"], s["done"], s["stored"]) == ("cancelled", 2, 2)
    assert not run.cancel()
    later, gate2 = new_run(runs)  # a new object: what counts is in the store
    later.start(tracks)
    s = finished(later)
    assert (s["state"], s["total"], s["up_to_date"], s["stored"]) == ("finished", 4, 2, 4)
    assert not set(gate.calls) & set(gate2.calls)


def test_a_failed_start_frees_the_scan(tracks, runs, monkeypatch):
    run, _ = new_run(runs)
    with monkeypatch.context() as m, pytest.raises(OSError):
        m.setattr(tvs, "signatures", lambda: (_ for _ in ()).throw(OSError("disk")))
        run.start(tracks)
    assert run.status()["state"] == "failed" and "OSError" in run.status()["error"]
    run.start(tracks)
    assert finished(run)["state"] == "finished"


class CrashingPool(Executor):
    """Breaks like a process pool: a guilty file takes down everything submitted to it."""

    guilty: frozenset[str] = frozenset()

    def __init__(self, workers: int) -> None:
        self.workers = workers
        self.open: list[tuple[Future, Any, str]] = []

    def submit(self, fn: Any, /, path: str) -> Future:  # type: ignore[override]
        self.open.append((Future(), fn, path))
        future = self.open[-1][0]
        if len(self.open) == self.workers or Path(path).stem in self.guilty:
            crash = any(Path(p).stem in self.guilty for _, _, p in self.open)
            for f, call, p in self.open:
                if crash:
                    f.set_exception(BrokenProcessPool("died"))
                else:
                    f.set_result(call(p))
            self.open = []
        return future

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        self.open = []


def test_only_the_guilty_file_fails_when_a_process_dies(tracks, monkeypatch):
    monkeypatch.setattr(CrashingPool, "guilty", frozenset("b"))
    gate = Gate()
    pools = []

    def pool(_workers: int) -> CrashingPool:
        # After the crash the files run alone, so a pool of one answers each of them.
        pools.append(CrashingPool(1 if pools else 2))
        return pools[-1]

    run = tvf.Backfill(gate, pool)
    run.start(tracks)
    s = finished(run)
    assert (s["state"], s["stored"], s["failed"]) == ("finished", 5, 1)
    assert [f["track_id"] for f in s["failures"]] == ["b"]
    assert "crash" in s["failures"][0]["reason"]


def test_a_pool_that_always_dies_ends_the_run(tracks, monkeypatch):
    monkeypatch.setattr(CrashingPool, "guilty", frozenset("abcdef"))
    run = tvf.Backfill(Gate(), CrashingPool)
    run.start(tracks)
    s = finished(run)
    assert s["state"] == "failed" and s["error"] == "The scan process keeps crashing."
    assert s["failed"] == tvf.MAX_CRASHES


# --- exit of the app ---------------------------------------------------------


def _log_and_wait(path: str) -> str | None:
    """Real worker: note the call, then stay busy until the test releases it."""
    folder = Path(path).parent
    with (folder / "calls.log").open("a", encoding="utf-8") as f:
        f.write(f"{Path(path).stem}\n")
    deadline = time.monotonic() + HANG_S
    while not (folder / "release").exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    return None


@pytest.mark.parametrize("way", ["shutdown", "restart"])
def test_exit_ends_the_run_and_starts_no_new_worker(way, tmp_path, tracks, monkeypatch, auth_token):
    """The workers are killed while the run goes on; it must not take that for a crash."""
    import asyncio

    import httpx

    from app import main

    others = set(multiprocessing.active_children())
    log = tmp_path / "calls.log"
    pools: list[Executor] = []
    exited = threading.Event()

    def pool(workers: int) -> Executor:
        pools.append(tvf.make_pool(workers))
        return pools[-1]

    def own_workers() -> set[Any]:
        return set(multiprocessing.active_children()) - others

    def terminate() -> int:  # the real one would also end pools of other tests
        workers = own_workers()
        for w in workers:
            w.terminate()
            w.join(HANG_S)
        return len(workers)

    run = tvf.Backfill(_log_and_wait, pool)
    monkeypatch.setattr(tvf, "backfill", run)
    monkeypatch.setattr(main, "terminate_worker_processes", terminate)
    monkeypatch.setattr(main, "_flush_pending_db_saves", lambda: None)
    monkeypatch.setattr(main, "_shutdown_event", threading.Event())
    monkeypatch.setattr(main.folder_watcher, "shutdown_watcher", lambda: None)
    monkeypatch.setattr(main, "_restart_refusal", lambda: None)
    monkeypatch.setattr(main.os, "_exit", lambda _code: exited.set())
    monkeypatch.setattr(main.os, "execv", lambda _exe, _argv: exited.set())

    async def restart() -> int:
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
            return (await c.post("/api/system/restart", headers=auth_token)).status_code

    try:
        run.start(tracks)
        deadline = time.monotonic() + HANG_S
        while not log.exists() or len(log.read_text().split()) < 2:
            assert time.monotonic() < deadline, "the workers never began"
            time.sleep(0.05)
        if way == "shutdown":
            main._graceful_shutdown()
        else:
            assert asyncio.run(restart()) == 200
        assert exited.wait(HANG_S)

        assert run.join(20), "the run went on after its workers were killed"
        assert sorted(log.read_text().split()) == ["a", "b"]
        assert len(pools) == 1 and not own_workers()
        s = run.status()
        assert (s["state"], s["done"], s["failed"]) == ("cancelled", 0, 0)
        with pytest.raises(tvf.BackfillClosedError):
            run.start(tracks)
    finally:
        (tmp_path / "release").touch()
        run.cancel()
        assert run.join(HANG_S)


def test_nothing_is_submitted_once_close_has_returned(tracks):
    """close() can come between the run's check of the stop flag and its submit."""
    submitted: list[str] = []
    at_close: list[int] = []

    def close() -> None:
        run.close()
        at_close.append(len(submitted))

    class Pool(CrashingPool):
        def submit(self, fn: Any, /, path: str) -> Future:  # type: ignore[override]
            if not submitted:
                closer.start()
                closer.join(0.2)
                assert closer.is_alive(), "close() returned while a file was being handed over"
            submitted.append(path)
            return super().submit(fn, path)

    run = tvf.Backfill(Gate(), lambda _workers: Pool(1))
    closer = threading.Thread(target=close)
    run.start(tracks)
    s = finished(run)
    closer.join(HANG_S)
    assert at_close == [len(submitted)] == [s["done"]]
    assert s["error"] is None


# --- worker ------------------------------------------------------------------


def _wav(path: Path, sr: int = SAMPLE_RATE, seconds: float = 6.0) -> Path:
    sf = pytest.importorskip("soundfile")
    pytest.importorskip("librosa")
    t = np.arange(int(sr * seconds)) / sr
    hits = np.exp(-12 * (t % 0.5)) * np.random.default_rng(1).standard_normal(len(t))
    y = 0.2 * np.sin(2 * np.pi * 220 * t) + 0.1 * hits
    sf.write(path, np.column_stack([y, 0.8 * y]), sr)
    return path


def test_worker_stores_the_vector_the_analysis_stores(tmp_path):
    from app.analysis_engine import run_full_analysis

    path = _wav(tmp_path / "song.wav", sr=48000)
    assert tvf.compute_and_store(str(path)) is None
    scanned = tvs.get(path)["slices"]
    assert tvs.delete(path)
    run_full_analysis(str(path))
    for name, values in tvs.get(path)["slices"].items():
        np.testing.assert_allclose(scanned[name], values, rtol=1e-5, atol=1e-5, err_msg=name)


def test_worker_answers_in_words_for_files_without_a_vector(tmp_path):
    path = _wav(tmp_path / "short.wav", seconds=0.5)
    tvs.put(path, slices())
    assert tvf.compute_and_store(str(path)) and tvs.get(path) is None
    assert tvf.compute_and_store(str(tmp_path / "none.wav")) == "the file is gone"
    broken = tmp_path / "text.wav"
    broken.write_text("not audio")
    assert "cannot be read" in (tvf.compute_and_store(str(broken)) or "")


def _nice(_: str) -> int:
    import psutil

    return int(psutil.Process().nice())


def test_the_real_pool_runs_at_low_priority(tmp_path):
    psutil = pytest.importorskip("psutil")
    with tvf.make_pool(1) as pool:
        nice = pool.submit(_nice, "").result(HANG_S)
    if sys.platform == "win32":
        assert nice == int(psutil.BELOW_NORMAL_PRIORITY_CLASS)
    else:
        assert nice >= 10
