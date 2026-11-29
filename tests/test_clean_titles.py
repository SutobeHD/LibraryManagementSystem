"""Clean titles: drop the artist from titles that repeat it, preview first.

``POST /api/library/clean-titles`` called ``db.update_track_title``, a method no
backend has: the first title it would change raised AttributeError (HTTP 500), so
the button never cleaned anything. It now writes through the normal track edit,
offers ``dry_run`` and never empties a title. No library file is touched here.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest

from app import main, services
from app.services import LibraryTools

TRACKS = {
    "1": {"ID": "1", "Artist": "Odymel", "Title": "Odymel - Your Eyes", "path": ""},
    "2": {
        "ID": "2",
        "Artist": "Odymel",
        "Title": "ODYMEL | Live at DOUR FESTIVAL 2024",
        "path": "",
    },
    "3": {"ID": "3", "Artist": "Viruks", "Title": "Le jour se lève (feat. X) - Viruks", "path": ""},
    "4": {"ID": "4", "Artist": "HighT", "Title": "HighT - Out Of Control [FREE DL]", "path": ""},
    "5": {"ID": "5", "Artist": "Someone", "Title": "Other - Track", "path": ""},
    "6": {"ID": "6", "Artist": "Odymel", "Title": "Odymel - ", "path": ""},
    "7": {"ID": "7", "Artist": "", "Title": "A - B", "path": ""},
    "8": {"ID": "8", "Artist": "BENTK", "Title": None, "path": ""},
}


class _Lib:
    """Facade stand-in: track lookup + the bulk track edit, recording every write."""

    mode = "xml"

    def __init__(self, fail: set[str] | None = None) -> None:
        self.tracks = {k: dict(v) for k, v in TRACKS.items()}
        self.writes: list[tuple[list[str], dict[str, Any]]] = []
        self.fail = fail or set()

    def get_track_details(self, tid: str) -> dict[str, Any] | None:
        return self.tracks.get(str(tid))

    def update_tracks_metadata(self, track_ids: list[str], updates: dict[str, Any]) -> bool:
        if set(track_ids) & self.fail:
            raise RuntimeError("rbox refused")
        self.writes.append((list(track_ids), dict(updates)))
        for tid in track_ids:
            self.tracks[tid].update(updates)
        return True


@pytest.fixture
def lib(monkeypatch: pytest.MonkeyPatch) -> _Lib:
    fake = _Lib()
    monkeypatch.setattr(services, "db", fake)
    monkeypatch.setattr(main, "db", fake)
    monkeypatch.setattr(main.SettingsManager, "load", lambda: {"write_tags_to_files": False})
    return fake


def test_plan_covers_both_ends_keeps_brackets_and_unicode(lib: _Lib) -> None:
    plan = LibraryTools.plan_clean_titles([*TRACKS, "1", "missing"])

    assert plan == [
        {"id": "1", "old": "Odymel - Your Eyes", "new": "Your Eyes"},
        {
            "id": "2",
            "old": "ODYMEL | Live at DOUR FESTIVAL 2024",
            "new": "Live at DOUR FESTIVAL 2024",
        },
        {
            "id": "3",
            "old": "Le jour se lève (feat. X) - Viruks",
            "new": "Le jour se lève (feat. X)",
        },
        {"id": "4", "old": "HighT - Out Of Control [FREE DL]", "new": "Out Of Control [FREE DL]"},
    ]  # "Odymel - " would come out empty: left alone; duplicate id once
    assert lib.writes == []


def test_dry_run_writes_nothing(lib: _Lib) -> None:
    out = LibraryTools.clean_track_titles(list(TRACKS), dry_run=True)

    assert out["dry_run"] is True
    assert [x["id"] for x in out["success"]] == ["1", "2", "3", "4"]
    assert lib.writes == []


def test_failed_write_is_reported_and_the_rest_goes_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _Lib(fail={"2"})
    monkeypatch.setattr(services, "db", fake)

    out = LibraryTools.clean_track_titles(list(TRACKS))

    assert [x["id"] for x in out["success"]] == ["1", "3", "4"]
    assert out["errors"] == [{"id": "2", "error": "rbox refused"}]
    assert fake.tracks["2"]["Title"] == "ODYMEL | Live at DOUR FESTIVAL 2024"


def _post(body: dict[str, Any], headers: dict[str, str]) -> httpx.Response:
    async def _go() -> httpx.Response:
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as ac:
            return await ac.post("/api/library/clean-titles", json=body, headers=headers)

    return asyncio.run(_go())


def test_route_previews_then_writes_each_title_once(lib: _Lib, auth_token: dict[str, str]) -> None:
    pre = _post({"track_ids": list(TRACKS), "dry_run": True}, auth_token)
    assert pre.status_code == 200, pre.text
    assert len(pre.json()["success"]) == 4
    assert lib.writes == []

    r = _post({"track_ids": list(TRACKS)}, auth_token)

    assert r.status_code == 200, r.text
    assert [(x["id"], x["new"], x["file_tags"]) for x in r.json()["success"]] == [
        ("1", "Your Eyes", "skipped"),
        ("2", "Live at DOUR FESTIVAL 2024", "skipped"),
        ("3", "Le jour se lève (feat. X)", "skipped"),
        ("4", "Out Of Control [FREE DL]", "skipped"),
    ]
    assert lib.writes == [
        (["1"], {"Title": "Your Eyes"}),
        (["2"], {"Title": "Live at DOUR FESTIVAL 2024"}),
        (["3"], {"Title": "Le jour se lève (feat. X)"}),
        (["4"], {"Title": "Out Of Control [FREE DL]"}),
    ]
    again = _post({"track_ids": list(TRACKS)}, auth_token)
    assert again.json()["success"] == []  # nothing left to clean
