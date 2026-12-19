"""POST /api/duplicates/scan: the path check runs off the event loop.

The UI sends every library path. The handler resolved and stat'ed each one inside its
``async def``: on a 5042-track library copy that held the event loop for 1.36 s (a health
ping every 50 ms waited 1364 ms). Now one worker-thread job; the answer is unchanged:
existing files only, resolved, in request order, 400 when none is left. While a scan
runs, a new one is refused (409) before a single path is checked.
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any

import httpx
import pytest

import app.main as main


def _post(paths: list[str], auth_token: dict[str, str]) -> tuple[httpx.Response, int]:
    async def _go() -> tuple[httpx.Response, int]:
        transport = httpx.ASGITransport(app=main.app, client=("127.0.0.1", 12345))
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            r = await ac.post(
                "/api/duplicates/scan", json={"track_paths": paths}, headers=auth_token
            )
            # The route starts the scan as a task: let it run before the loop closes.
            await asyncio.sleep(0)
            return r, threading.get_ident()

    return asyncio.run(_go())


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    runs: list[list[str]] = []

    async def fake_scan(job_id: str, paths: list[str]) -> None:
        runs.append(paths)

    monkeypatch.setattr(main, "_run_duplicate_scan", fake_scan)
    # Own job table: one scan at a time, so a job another test left running would 409 here.
    monkeypatch.setattr(main, "_dup_jobs", {})
    return runs


def test_scan_checks_paths_in_a_worker_thread(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    auth_token: dict[str, str],
    started: list[list[str]],
) -> None:
    files = [tmp_path / f"t{i}.mp3" for i in range(3)]
    for f in files:
        f.write_bytes(b"x")
    seen: dict[str, Any] = {}
    real = main._valid_scan_paths

    def spy(paths: list[str]) -> list[str]:
        seen["thread"] = threading.get_ident()
        return real(paths)

    monkeypatch.setattr(main, "_valid_scan_paths", spy)
    request = [str(files[2]), str(tmp_path / "gone.mp3"), str(tmp_path), str(files[0])]

    r, loop_thread = _post(request, auth_token)

    assert r.status_code == 200, r.text
    assert r.json()["data"]["total"] == 2
    assert seen["thread"] != loop_thread
    assert started == [[str(files[2].resolve()), str(files[0].resolve())]]


def test_scan_without_an_existing_file_is_400(
    tmp_path: Path, auth_token: dict[str, str], started: list[list[str]]
) -> None:
    r, _ = _post([str(tmp_path / "gone.mp3"), str(tmp_path)], auth_token)

    assert r.status_code == 400
    assert started == []


def test_scan_while_one_runs_is_409_before_any_path_check(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    auth_token: dict[str, str],
    started: list[list[str]],
) -> None:
    track = tmp_path / "t.mp3"
    track.write_bytes(b"x")
    main._dup_jobs["busy"] = {"status": "running", "start_time": 1.0}
    checked: list[list[str]] = []
    monkeypatch.setattr(main, "_valid_scan_paths", lambda paths: checked.append(paths) or [])

    r, _ = _post([str(track)], auth_token)

    assert r.status_code == 409
    assert "busy" in r.json()["detail"]
    assert checked == []
    assert started == []
