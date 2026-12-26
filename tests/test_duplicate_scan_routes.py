"""Duplicate scan routes: start returns at once, one scan at a time, cancel, latest, results."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any

import httpx
import pytest

import app.main as main
from app import audio_fingerprint as afp
from app import duplicate_scan as ds
from tests.test_audio_fingerprint import make_fp, music_like


@pytest.fixture
def clean_jobs(monkeypatch: pytest.MonkeyPatch) -> dict[str, dict[str, Any]]:
    jobs: dict[str, dict[str, Any]] = {}
    monkeypatch.setattr(main, "_dup_jobs", jobs)
    monkeypatch.setattr(main, "_dup_scan_lock", None)
    monkeypatch.setattr(main.db, "loaded", False, raising=False)
    return jobs


def _client(headers: dict[str, str]) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=main.app), base_url="http://test", headers=headers
    )


def _paths(tmp_path: Path, n: int) -> list[str]:
    out = []
    for i in range(n):
        p = tmp_path / f"t{i:02d}.mp3"
        p.write_bytes(b"x" * (i + 1))
        out.append(str(p))
    return out


def test_scan_runs_in_background_409_while_running_then_cancel(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    clean_jobs: dict[str, dict[str, Any]],
    auth_token: dict[str, str],
) -> None:
    paths = _paths(tmp_path, 30)
    release = threading.Event()
    prints = {p: make_fp(music_like(20, i), 100.0) for i, p in enumerate(paths)}

    def blocking(path: str, tracker: Any = None) -> afp.AudioFingerprint:
        release.wait(5)
        return prints[path]

    real_run = ds.run_scan

    async def run_with_fake(*args: Any, **kwargs: Any) -> None:
        kwargs["fingerprint_fn"] = blocking
        kwargs["cache_path"] = tmp_path / "fp.db"
        await real_run(*args, **kwargs)

    monkeypatch.setattr(ds, "run_scan", run_with_fake)

    async def scenario() -> None:
        async with _client(auth_token) as c:
            r = await c.post(
                "/api/duplicates/scan", json={"track_paths": [*paths, str(tmp_path / "gone.mp3")]}
            )
            assert r.status_code == 200, r.text
            job_id = r.json()["data"]["job_id"]
            assert r.json()["data"]["total"] == 30
            assert clean_jobs[job_id]["status"] == "running"

            again = await c.post("/api/duplicates/scan", json={"track_paths": paths})
            assert again.status_code == 409

            latest = (await c.get("/api/duplicates/latest")).json()["data"]
            assert latest["job_id"] == job_id and latest["status"] == "running"

            r = await c.post("/api/duplicates/cancel", json={"job_id": job_id})
            assert r.json()["data"]["cancelled"] is True
            release.set()
            for _ in range(200):
                status = (await c.get("/api/duplicates/results", params={"job_id": job_id})).json()[
                    "data"
                ]
                if status["status"] != "running":
                    break
                await asyncio.sleep(0.02)
            assert status["status"] == "cancelled"
            assert status["done"] < 30

            r = await c.post("/api/duplicates/cancel", json={"job_id": job_id})
            assert r.json()["data"] == {"cancelled": False, "status": "cancelled"}
            assert (
                await c.post("/api/duplicates/cancel", json={"job_id": "nope"})
            ).status_code == 404

            # A new scan may start once the old one is finished.
            r = await c.post("/api/duplicates/scan", json={"track_paths": paths[:3]})
            assert r.status_code == 200

    asyncio.run(scenario())


def _scan_to_end(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    auth_token: dict[str, str],
    prints: dict[str, afp.AudioFingerprint],
) -> dict[str, Any]:
    real_run = ds.run_scan

    async def run_with_fake(*args: Any, **kwargs: Any) -> None:
        kwargs["fingerprint_fn"] = lambda p, tracker=None: prints[p]
        kwargs["cache_path"] = tmp_path / "fp.db"
        await real_run(*args, **kwargs)

    monkeypatch.setattr(ds, "run_scan", run_with_fake)

    async def scenario() -> dict[str, Any]:
        async with _client(auth_token) as c:
            r = await c.post("/api/duplicates/scan", json={"track_paths": list(prints)})
            job_id = r.json()["data"]["job_id"]
            for _ in range(200):
                data = (await c.get("/api/duplicates/results", params={"job_id": job_id})).json()[
                    "data"
                ]
                if data["status"] != "running":
                    return data
                await asyncio.sleep(0.02)
            raise AssertionError("scan did not finish")

    return asyncio.run(scenario())


def test_scan_without_duplicates_is_done_with_no_groups(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    clean_jobs: dict[str, dict[str, Any]],
    auth_token: dict[str, str],
) -> None:
    # Used to end in status "error" with numpy's reduceat IndexError as the message.
    paths = _paths(tmp_path, 3)
    prints = {p: make_fp(music_like(30, 10 + i), 120.0) for i, p in enumerate(paths)}
    data = _scan_to_end(tmp_path, monkeypatch, auth_token, prints)
    assert data["status"] == "done", data.get("error")
    assert data["groups"] == []


def test_scan_done_groups_carry_classes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    clean_jobs: dict[str, dict[str, Any]],
    auth_token: dict[str, str],
) -> None:
    paths = _paths(tmp_path, 4)
    base = music_like(30, 1)
    prints = {
        paths[0]: make_fp(base, 120.0),
        paths[1]: make_fp(base.copy(), 120.0),
        paths[2]: make_fp(music_like(30, 2), 120.0),
        paths[3]: make_fp(music_like(30, 3), 120.0),
    }
    data = _scan_to_end(tmp_path, monkeypatch, auth_token, prints)
    assert data["status"] == "done", data.get("error")
    assert data["total"] == data["done"] == 4
    (group,) = data["groups"]
    assert group["match_class"] == "exact" and group["similarity"] == 1.0
    assert {d["match_class"] for d in group["duplicates"]} == {"reference", "exact"}
    assert {"title", "format", "bitrate", "size_mb"} <= set(group["duplicates"][0])


def test_finished_scan_serves_the_librarys_current_play_counts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    clean_jobs: dict[str, dict[str, Any]],
    auth_token: dict[str, str],
) -> None:
    # A merge adds plays after the scan: the kept track's card showed the scan's 0 for good.
    keep, dup, gone = _paths(tmp_path, 3)
    tracks = [{"path": keep, "PlayCount": 0}, {"path": dup, "PlayCount": 2}]
    monkeypatch.setattr(main.db, "loaded", True, raising=False)
    monkeypatch.setattr(main.db, "get_all_tracks", lambda: tracks, raising=False)
    scanned = [{"path": keep}, {"path": dup}, {"path": gone, "play_count": 7}]
    groups = main._enrich_duplicate_groups([{"master": keep, "members": scanned}])
    clean_jobs["j"] = {"status": "done", "start_time": 1, "groups": groups}

    async def plays() -> list[list[int]]:
        async with _client(auth_token) as c:
            answers = [
                await c.get("/api/duplicates/results", params={"job_id": "j"}),
                await c.get("/api/duplicates/latest"),
            ]
        jobs = [r.json()["data"] for r in answers]
        return [[t["play_count"] for t in j["groups"][0]["duplicates"]] for j in jobs]

    assert asyncio.run(plays()) == [[0, 2, 7]] * 2
    tracks[0]["PlayCount"] = 2
    assert asyncio.run(plays()) == [[2, 2, 7]] * 2
    tracks[0]["PlayCount"] = 0  # undone
    assert asyncio.run(plays()) == [[0, 2, 7]] * 2


def test_latest_without_scans_is_null(
    clean_jobs: dict[str, dict[str, Any]], auth_token: dict[str, str]
) -> None:
    async def scenario() -> Any:
        async with _client(auth_token) as c:
            return (await c.get("/api/duplicates/latest")).json()

    assert asyncio.run(scenario()) == {"status": "ok", "data": None}


def test_old_finished_jobs_are_pruned(clean_jobs: dict[str, dict[str, Any]]) -> None:
    for i in range(main._DUP_JOBS_KEPT + 3):
        clean_jobs[f"j{i}"] = {"status": "done", "start_time": i}
    clean_jobs["run"] = {"status": "running", "start_time": 99}
    main._prune_dup_jobs()
    assert "run" in clean_jobs
    assert len(clean_jobs) == main._DUP_JOBS_KEPT + 1
    assert "j0" not in clean_jobs


def test_scan_task_ending_without_status_does_not_block_next_scan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    clean_jobs: dict[str, dict[str, Any]],
    auth_token: dict[str, str],
) -> None:
    # A stand-in scan that never sets a final status left the job "running":
    # every later POST answered 409 until a restart.
    async def no_status(job_id: str, paths: list[str]) -> None:
        return None

    monkeypatch.setattr(main, "_run_duplicate_scan", no_status)
    paths = _paths(tmp_path, 2)

    async def scenario() -> tuple[str, int, int]:
        async with _client(auth_token) as c:
            first = await c.post("/api/duplicates/scan", json={"track_paths": paths})
            job_id = first.json()["data"]["job_id"]
            for _ in range(100):
                if clean_jobs[job_id]["status"] != "running":
                    break
                await asyncio.sleep(0.01)
            second = await c.post("/api/duplicates/scan", json={"track_paths": paths})
            gone = await c.post(
                "/api/duplicates/scan", json={"track_paths": [str(tmp_path / "gone.mp3")]}
            )
            return job_id, second.status_code, gone.status_code

    job_id, second, gone = asyncio.run(scenario())
    assert clean_jobs[job_id]["status"] == "error"
    assert second == 200
    assert gone == 400
