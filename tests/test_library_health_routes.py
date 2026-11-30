"""Library-Health lists (/api/insights/low_quality|lost|no_artwork) answer light rows.

They returned the cached full track dicts. Once the beat grids were loaded, "Lost" on a
5042-track library (4403 rows) was 130 MB, serialised by FastAPI on the event loop:
19 s in which no other request was answered. Now light rows, encoded in the threadpool.
"""

from __future__ import annotations

import asyncio
import inspect
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app import main

GRID = [{"time": i * 0.5, "bpm": 128.0, "beat": i % 4 + 1} for i in range(2000)]


def _track(tid: str, bitrate: int, plays: int, artwork: str) -> dict[str, Any]:
    return {
        "ID": tid,
        "Title": f"T{tid}",
        "Artist": "A",
        "Bitrate": bitrate,
        "PlayCount": plays,
        "Artwork": artwork,
        "path": f"C:/Music/{tid}.mp3",
        "beatGrid": GRID,
        "Cues": [{"start": 1.0}],
        "positionMarks": [{"Start": 1.0}],
        "phrases": [{"beat": 1}],
    }


@pytest.fixture
def library(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, dict[str, Any]]:
    monkeypatch.chdir(tmp_path)  # default settings: bitrate 320, playcount 0
    tracks = {
        "1": _track("1", 128, 0, ""),
        "2": _track("2", 320, 3, "/PIONEER/Artwork/a.jpg"),
        "3": _track("3", 0, 0, "/PIONEER/Artwork/b.jpg"),
        "4": _track("4", 256, 1, ""),
    }
    fake = SimpleNamespace(
        tracks=tracks,
        get_tracks_missing_artwork=lambda: [t for t in tracks.values() if not t["Artwork"]],
    )
    monkeypatch.setattr(main, "db", fake)
    return tracks


def _get(url: str) -> httpx.Response:
    async def _go() -> httpx.Response:
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            return await ac.get(url)

    return asyncio.run(_go())


@pytest.mark.parametrize(
    ("mode", "ids"),
    [("low_quality", ["1", "4"]), ("lost", ["1", "3"]), ("no_artwork", ["1", "4"])],
)
def test_health_list_is_light_and_complete(
    library: dict[str, dict[str, Any]], mode: str, ids: list[str]
) -> None:
    r = _get(f"/api/insights/{mode}")

    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/json")
    rows = r.json()
    assert [t["ID"] for t in rows] == ids
    for t in rows:
        assert not {"beatGrid", "Cues", "positionMarks", "phrases"} & set(t)
        assert t["Title"] == f"T{t['ID']}" and t["path"].endswith(".mp3")
    # The cached dicts keep their grids: the USB export and XML writer read them.
    assert all(len(t["beatGrid"]) == len(GRID) for t in library.values())


@pytest.mark.parametrize(
    "route", ["get_low_quality_tracks", "get_lost_tracks", "get_no_artwork_tracks"]
)
def test_health_routes_run_in_the_threadpool(route: str) -> None:
    assert not inspect.iscoroutinefunction(getattr(main, route))
