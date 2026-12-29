"""The shared analysis pool: one pool, two workers, gone when idle. No real workers here."""

import os
import threading
import time
from concurrent.futures import Future
from concurrent.futures.process import BrokenProcessPool

import pytest

from app import analysis_pool
from app.analysis_pool import AnalysisPool
from app.audio_analyzer import AudioAnalyzer


class _Inner:
    """Stands in for ``ProcessPoolExecutor``: jobs stay open until the test ends them."""

    def __init__(self, max_workers: int) -> None:
        self.max_workers = max_workers
        self.jobs: list[Future] = []
        self.ended: list[dict] = []
        self._broken = False
        self._processes: dict = {}

    def submit(self, fn, *args, **kwargs) -> Future:
        if self._broken:
            raise BrokenProcessPool("dead worker")
        if self.ended:
            raise RuntimeError("cannot schedule new futures after shutdown")
        self.jobs.append(Future())
        return self.jobs[-1]

    def shutdown(self, **kwargs) -> None:
        self.ended.append(kwargs)


class _Timer:
    def __init__(self, interval, function) -> None:
        self.interval, self.function = interval, function
        self.daemon = self.started = self.cancelled = False

    def start(self) -> None:
        self.started = True

    def cancel(self) -> None:
        self.cancelled = True


class _Bench:
    def __init__(self) -> None:
        self.inners: list[_Inner] = []
        self.timers: list[_Timer] = []
        self.pool = AnalysisPool(executor_factory=self._inner, timer_factory=self._timer)

    def _inner(self, max_workers: int) -> _Inner:
        self.inners.append(_Inner(max_workers))
        return self.inners[-1]

    def _timer(self, interval, function) -> _Timer:
        self.timers.append(_Timer(interval, function))
        return self.timers[-1]


@pytest.fixture
def bench(monkeypatch) -> _Bench:
    monkeypatch.setattr(os, "cpu_count", lambda: 16)
    return _Bench()


# --- one pool, two workers ---------------------------------------------------


def test_both_getters_hand_out_the_same_pool():
    pytest.importorskip("numpy")
    from app.analysis_engine import AnalysisEngine

    assert AudioAnalyzer.get_executor() is AnalysisEngine.get_executor()
    assert AudioAnalyzer.get_executor() is AudioAnalyzer.get_executor()


@pytest.mark.parametrize(("cpus", "workers"), [(16, 2), (3, 2), (2, 1), (1, 1), (None, 1)])
def test_never_more_than_two_workers(bench, monkeypatch, cpus, workers):
    monkeypatch.setattr(os, "cpu_count", lambda: cpus)
    for _ in range(5):
        bench.pool.submit(abs, 1)
    assert [inner.max_workers for inner in bench.inners] == [workers]


def test_nothing_starts_before_the_first_job(bench):
    assert bench.inners == []
    assert bench.timers == []


# --- idle --------------------------------------------------------------------


def test_workers_end_after_the_idle_time_and_come_back(bench):
    pool = bench.pool  # a caller that keeps its reference
    pool.submit(abs, 1)
    bench.inners[0].jobs[0].set_result(1)

    (timer,) = bench.timers
    assert (timer.interval, timer.daemon, timer.started) == (300.0, True, True)
    timer.function()
    assert bench.inners[0].ended == [{"wait": False}]

    again = pool.submit(abs, 2)
    assert len(bench.inners) == 2
    bench.inners[1].jobs[0].set_result(2)
    assert again.result(timeout=0) == 2


def test_an_open_job_keeps_the_workers(bench):
    bench.pool.submit(abs, 1)
    bench.pool.submit(abs, 2)
    bench.inners[0].jobs[0].set_result(1)
    assert bench.timers == []  # one of two is still open


def test_a_new_job_cancels_the_idle_timer(bench):
    bench.pool.submit(abs, 1)
    bench.inners[0].jobs[0].set_result(1)
    bench.pool.submit(abs, 2)

    assert bench.timers[0].cancelled
    bench.timers[0].function()  # it fired in the same moment: must not end the pool
    assert bench.inners[0].ended == []
    assert len(bench.inners) == 1


def test_a_failed_and_a_cancelled_job_count_as_done(bench):
    bench.pool.submit(abs, 1)
    second = bench.pool.submit(abs, 2)
    bench.inners[0].jobs[0].set_exception(ValueError("bad file"))
    second.cancel()
    assert len(bench.timers) == 1


def test_shutdown_ends_the_workers_but_not_the_pool(bench):
    bench.pool.submit(abs, 1)
    bench.pool.shutdown()
    assert len(bench.inners[0].ended) == 1
    bench.pool.submit(abs, 2)
    assert len(bench.inners) == 2


# --- broken pool -------------------------------------------------------------


def test_a_broken_pool_is_replaced_and_its_jobs_are_not_counted(bench):
    bench.pool.submit(abs, 1)
    broken = bench.inners[0]
    broken._broken = True
    broken.jobs[0].set_exception(BrokenProcessPool("worker died"))

    bench.pool.submit(abs, 2)
    assert len(bench.inners) == 2
    bench.inners[1].jobs[0].set_result(2)
    assert not bench.timers[-1].cancelled  # nothing open any more
    bench.timers[-1].function()
    assert len(bench.inners[1].ended) == 1


def test_a_pool_that_breaks_during_submit_is_replaced(bench):
    class _BreaksNow(_Inner):
        def submit(self, fn, *args, **kwargs):
            self._broken = True
            return super().submit(fn, *args, **kwargs)

    first = _BreaksNow(2)
    factories = iter([lambda max_workers: first, bench._inner])
    pool = AnalysisPool(
        executor_factory=lambda max_workers: next(factories)(max_workers),
        timer_factory=bench._timer,
    )
    pool.submit(abs, 1)
    bench.inners[0].jobs[0].set_result(1)
    assert not bench.timers[-1].cancelled


# --- the clock of a waiting caller -------------------------------------------


def _wait_in_thread(pool, future, timeout):
    outcome: list = []

    def _run() -> None:
        try:
            outcome.append(pool.result_of(future, timeout))
        except Exception as exc:
            outcome.append(exc)

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    return thread, outcome


def test_waiting_in_line_never_times_out(bench):
    futures = [bench.pool.submit(abs, n) for n in range(3)]
    jobs = bench.inners[0].jobs
    thread, outcome = _wait_in_thread(bench.pool, futures[2], timeout=0.05)
    # What ProcessPoolExecutor does with a job that only sits in the workers' call queue.
    jobs[2].set_running_or_notify_cancel()
    thread.join(timeout=0.4)
    assert thread.is_alive()  # 8x its timeout: still in line, still waiting

    jobs[0].set_result(0)  # a worker is free: now its clock runs
    thread.join(timeout=10)
    assert isinstance(outcome[0], TimeoutError)


def test_a_result_comes_through_the_wait(bench):
    futures = [bench.pool.submit(abs, n) for n in range(3)]
    thread, outcome = _wait_in_thread(bench.pool, futures[2], timeout=10)
    for job in bench.inners[0].jobs:
        job.set_result("done")
    thread.join(timeout=10)
    assert outcome == ["done"]
    assert bench.pool.result_of(futures[0], 0) == "done"  # over: no longer known


class _Process:
    terminated = False

    def terminate(self) -> None:
        self.terminated = True


def test_workers_that_are_all_stuck_are_ended(bench):
    """Else every later job would wait in line for good, without a timeout."""
    stuck = [bench.pool.submit(abs, n) for n in range(2)]
    process = _Process()
    bench.inners[0]._processes = {1: process}

    with pytest.raises(TimeoutError):
        bench.pool.result_of(stuck[0], 0.01)
    assert not process.terminated  # the other worker still serves

    with pytest.raises(TimeoutError):
        bench.pool.result_of(stuck[1], 0.01)
    assert process.terminated
    bench.pool.submit(abs, 3)
    assert len(bench.inners) == 2


# --- AudioAnalyzer keeps the newest results ----------------------------------


def test_finished_tasks_are_capped_and_running_ones_stay(monkeypatch):
    import app.audio_analyzer as aa

    pending: list[Future] = []

    class _Pool:
        def submit(self, fn, *args, **kwargs):
            pending.append(Future())
            return pending[-1]

    class _Engine:
        run_full_analysis = None

    monkeypatch.setattr(aa, "_load_engine", lambda: _Engine())
    monkeypatch.setattr(AudioAnalyzer, "get_executor", classmethod(lambda cls: _Pool()))
    monkeypatch.setattr(AudioAnalyzer, "_tasks", {})

    AudioAnalyzer.analyze_track("running", "x.mp3")
    AudioAnalyzer.analyze_track("slow", "x.mp3")
    for n in range(60):
        AudioAnalyzer.analyze_track(f"t{n}", "x.mp3")
        pending[-1].set_result({"bpm": float(n)})
    pending[1].set_result({"bpm": 1.0})  # submitted early, finished last: newest

    assert len(AudioAnalyzer._tasks) == 51
    assert AudioAnalyzer.get_status("running")["status"] == "processing"
    assert AudioAnalyzer.get_status("slow")["status"] == "done"
    assert AudioAnalyzer.get_status("t59")["status"] == "done"
    assert AudioAnalyzer.get_status("t10")["status"] == "not_found"


# --- working files of the beat tracker ---------------------------------------


def test_a_failed_temp_write_leaves_no_file(tmp_path, monkeypatch):
    np = pytest.importorskip("numpy")
    sf = pytest.importorskip("soundfile")
    import tempfile

    from app import analysis_engine

    written: list[str] = []

    def _full_disk(path, *args, **kwargs):
        written.append(os.path.basename(path))
        raise OSError("no space left on device")

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(sf, "write", _full_disk)

    assert analysis_engine.detect_beats_madmom(np.zeros(8, dtype="float32"), 44100) is None
    assert len(written) == 1
    assert written[0].startswith("rbpro_beats_")
    assert list(tmp_path.iterdir()) == []


def test_only_old_beat_files_are_purged(tmp_path):
    old = time.time() - 2 * analysis_pool.STALE_FILE_AGE_S
    names = ["rbpro_beats_old.wav", "rbpro_beats_young.wav", "tmpabc.wav", "rbpro_beats_x.txt"]
    for name in names:
        (tmp_path / name).write_bytes(b"x")
        if name != "rbpro_beats_young.wav":
            os.utime(tmp_path / name, (old, old))

    assert analysis_pool.purge_stale_beat_files(tmp_path) == 1
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(names[1:])
