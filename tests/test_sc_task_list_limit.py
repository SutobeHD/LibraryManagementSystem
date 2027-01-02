"""The list of SoundCloud download tasks stays bounded and is safe to read without the lock."""

from __future__ import annotations

import copy
import json
import re
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from app import soundcloud_downloader as sdl

LIMIT = 500
POLLING_JS = Path(__file__).parents[1] / "frontend" / "src" / "hooks" / "useTaskPolling.js"


class Clock:
    """Stands in for ``time`` in the downloader: one second per look."""

    def __init__(self) -> None:
        self.now = 1_000.0

    def time(self) -> float:
        self.now += 1
        return self.now


@pytest.fixture
def clock(monkeypatch) -> Clock:
    fake = Clock()
    monkeypatch.setattr(sdl, "time", fake)
    return fake


def _add(dl: sdl.SoundCloudDownloader, task_id: str, status: str = "Queued", **extra: Any) -> None:
    now = sdl.time.time()
    dl._set_task(
        task_id,
        {
            "id": task_id,
            "sc_track_id": task_id,
            "title": "Title",
            "artist": "Artist",
            "status": status,
            "start_time": now,
            "stage_history": [{"stage": status, "ts": now}],
            **extra,
        },
    )


def test_600_finished_and_3_running_leave_the_newest_500_and_the_running(clock) -> None:
    dl = sdl.SoundCloudDownloader()
    for name in ("run0", "run1", "run2"):
        _add(dl, name)
    for i in range(600):
        _add(dl, f"t{i}")
        dl._update_task(f"t{i}", status="Completed", progress=100)

    assert list(dl.tasks) == ["run0", "run1", "run2", *(f"t{i}" for i in range(100, 600))]


def test_newest_goes_by_the_end_not_by_the_start(clock) -> None:
    dl = sdl.SoundCloudDownloader()
    _add(dl, "slow")  # the oldest entry, still loading while all others come and go
    for i in range(LIMIT + 50):
        _add(dl, f"t{i}", status="Skipped")
    dl._update_task("slow", status="Completed")

    assert dl.tasks["slow"]["status"] == "Completed"
    assert len(dl.tasks) == LIMIT
    _add(dl, "next", status="Skipped")
    assert "slow" in dl.tasks
    assert "t51" not in dl.tasks and "t52" in dl.tasks


def test_running_tasks_are_never_dropped(clock) -> None:
    dl = sdl.SoundCloudDownloader()
    for i in range(LIMIT + 100):
        _add(dl, f"t{i}")
        dl._update_task(f"t{i}", status="Downloading")

    assert len(dl.tasks) == LIMIT + 100


def test_a_task_that_just_ended_stays_when_the_clock_was_set_back(clock) -> None:
    dl = sdl.SoundCloudDownloader()
    for i in range(LIMIT):
        _add(dl, f"t{i}", status="Completed")
    clock.now = 1.0
    _add(dl, "late")
    dl._update_task("late", status="Completed")

    assert dl.tasks["late"]["status"] == "Completed"
    assert len(dl.tasks) == LIMIT
    assert "t0" not in dl.tasks


def test_an_update_of_a_dropped_task_does_not_bring_it_back(clock) -> None:
    dl = sdl.SoundCloudDownloader()
    for i in range(LIMIT + 1):
        _add(dl, f"t{i}", status="Completed")
    assert "t0" not in dl.tasks

    dl._update_task("t0", status="Completed", progress=100)

    assert "t0" not in dl.tasks
    assert dl.get_task_status("t0") is None
    assert len(dl.tasks) == LIMIT


@pytest.mark.parametrize("status", sorted(sdl.__dict__.get("TERMINAL_TASK_STATES", ())))
def test_every_end_state_counts_as_finished(clock, status) -> None:
    dl = sdl.SoundCloudDownloader()
    for i in range(LIMIT + 1):
        _add(dl, f"t{i}")
        dl._update_task(f"t{i}", status=status)

    assert len(dl.tasks) == LIMIT


def test_end_states_are_those_of_the_page() -> None:
    block = re.search(
        r"TERMINAL_TASK_STATES = new Set\(\[(.*?)\]\)", POLLING_JS.read_text("utf-8"), re.S
    )
    assert block is not None
    assert set(re.findall(r"'([^']+)'", block[1])) == sdl.TERMINAL_TASK_STATES


def test_a_snapshot_does_not_change_afterwards(clock) -> None:
    dl = sdl.SoundCloudDownloader()
    _add(dl, "a", recognition={"raw_artist": "Label"})
    listing = dl.tasks
    snapshot = dict(listing)
    before = copy.deepcopy(snapshot)

    dl._update_task("a", status="Downloading", progress=15, file_path="x.mp3")
    dl.note_names("a", artist="Boys Noize", title="Starter")
    _add(dl, "b")

    assert snapshot == before
    assert list(listing) == ["a"]  # adding a task makes a new list
    task = dl.tasks["a"]
    assert (task["status"], task["progress"], task["file_path"]) == ("Downloading", 15, "x.mp3")
    assert [entry["stage"] for entry in task["stage_history"]] == ["Queued", "Downloading"]
    assert (task["artist"], task["title"]) == ("Boys Noize", "Starter")


def test_the_same_stage_twice_is_one_history_entry(clock) -> None:
    dl = sdl.SoundCloudDownloader()
    _add(dl, "a")
    dl._update_task("a", status="Downloading", progress=15)
    dl._update_task("a", status="Downloading", progress=40)

    assert [entry["stage"] for entry in dl.tasks["a"]["stage_history"]] == ["Queued", "Downloading"]
    assert dl.tasks["a"]["progress"] == 40


def test_the_list_can_be_serialised_while_a_worker_changes_it() -> None:
    """As the route does it: no lock. Python code walks every dict, so threads can switch."""
    dl = sdl.SoundCloudDownloader()
    for i in range(50):
        _add(dl, f"old{i}")
    errors: list[BaseException] = []
    done = threading.Event()

    def work() -> None:
        try:
            for i in range(1500):
                _add(dl, f"t{i}")
                dl._update_task(f"t{i}", status="Downloading", **{f"extra{i % 7}": i})
                dl.note_names(f"t{i}", artist="A", title="B")
                dl._update_task(f"t{i}", status="Completed", progress=100)
        except BaseException as exc:
            errors.append(exc)
        finally:
            done.set()

    def walk(value: Any) -> Any:
        if isinstance(value, dict):
            return {k: walk(v) for k, v in value.items()}
        if isinstance(value, list):
            return [walk(v) for v in value]
        return value

    old_interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-5)
    worker = threading.Thread(target=work, daemon=True)
    try:
        worker.start()
        while not done.is_set():
            json.dumps(dl.tasks)
            walk(dl.tasks)
    finally:
        sys.setswitchinterval(old_interval)
        worker.join()

    assert errors == []
    assert len(dl.tasks) == 50 + LIMIT
