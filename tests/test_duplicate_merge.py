"""Duplicate merges: refuse a live library, really merge an XML library.

On a copy of a real Rekordbox library (live mode) ``POST /api/duplicates/merge`` answered
``ok, removed 0`` and changed nothing: it read ``TrackID``/``track_id``, keys no library
track dict has, and rbox cannot delete a row anyway. ``/api/tools/duplicates/merge``
answered ``removed: 1``, removed nothing and added the master to the duplicate's
playlists. ``merge-all`` deleted without moving playlist entries, and the title/artist
scan crashed on a row whose Title is None.
"""

from __future__ import annotations

import asyncio
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import httpx
import pytest

from app import main, services
from app.database import RekordboxDB

_MERGE_ROUTES: list[tuple[str, dict[str, Any] | None]] = [
    ("/api/duplicates/merge", {"keep_path": "C:/a.mp3", "remove_paths": ["C:/b.mp3"]}),
    ("/api/tools/duplicates/merge", {"keep_id": "1", "remove_ids": ["2"]}),
    ("/api/tools/duplicates/merge-all", None),
]


def _post(url: str, body: dict[str, Any] | None, headers: dict[str, str]) -> httpx.Response:
    async def _go() -> httpx.Response:
        transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            if body is None:
                return await ac.post(url, headers=headers)
            return await ac.post(url, json=body, headers=headers)

    return asyncio.run(_go())


class _LiveDB:
    """Live facade stand-in: any method call is recorded (none may happen)."""

    mode = "live"
    loaded = True

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        self.calls.append(name)
        return lambda *_a, **_k: True


@pytest.mark.parametrize(("url", "body"), _MERGE_ROUTES, ids=[u for u, _ in _MERGE_ROUTES])
def test_live_library_merge_is_refused_before_any_write(
    monkeypatch: pytest.MonkeyPatch, auth_token: dict[str, str], url: str, body: Any
) -> None:
    fake = _LiveDB()
    monkeypatch.setattr(main, "db", fake)
    monkeypatch.setattr(services, "db", fake)
    monkeypatch.setattr(main, "_is_rekordbox_running", lambda: False)

    r = _post(url, body, auth_token)

    assert r.status_code == 409, r.text
    assert "Merging duplicates is not supported for the Rekordbox library" in r.text
    assert fake.calls == []


def _track(tid: str, path: Path, title: str, plays: int, artist: str = "Artist") -> str:
    loc = "file://localhost/" + path.as_posix().lstrip("/").replace(" ", "%20")
    return (
        f'<TRACK TrackID="{tid}" Name="{title}" Artist="{artist}" Location="{loc}" '
        f'PlayCount="{plays}" BitRate="320"/>'
    )


@pytest.fixture
def xml_library(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[RekordboxDB, Path]:
    monkeypatch.chdir(tmp_path)
    music = tmp_path / "music"
    music.mkdir()
    paths = {k: music / f"{k} song.mp3" for k in ("a", "b", "c", "d")}
    for p in paths.values():
        p.write_bytes(b"ID3")
    lib = tmp_path / "lib.xml"
    lib.write_text(
        '<?xml version="1.0" encoding="UTF-8"?><DJ_PLAYLISTS Version="1.0.0">'
        '<COLLECTION Entries="4">'
        + _track("1", paths["a"], "Song", 2)
        + _track("2", paths["b"], "Song", 5)
        + _track("3", paths["c"], "Other", 0)
        + _track("4", paths["d"], "Song", 1)
        + "</COLLECTION><PLAYLISTS>"
        '<NODE Type="0" Name="ROOT" Count="2">'
        '<NODE Name="Only dup" Type="1" KeyType="0" Entries="2">'
        '<TRACK Key="3"/><TRACK Key="2"/></NODE>'
        '<NODE Name="Both" Type="1" KeyType="0" Entries="3">'
        '<TRACK Key="1"/><TRACK Key="2"/><TRACK Key="3"/></NODE>'
        "</NODE></PLAYLISTS></DJ_PLAYLISTS>",
        encoding="utf-8",
    )
    db = RekordboxDB()
    db.mode = "xml"
    assert db.xml_db.load_xml(str(lib))
    db.loaded = True
    monkeypatch.setattr(main, "db", db)
    monkeypatch.setattr(services, "db", db)
    monkeypatch.setattr(main, "_is_rekordbox_running", lambda: False)
    return db, lib


def _saved(lib: Path) -> tuple[list[str], dict[str, list[str]]]:
    """Track ids + playlist entries as written to the library file."""
    root = ET.parse(lib).getroot()
    ids = [t.get("TrackID") for t in root.iter("TRACK") if t.get("TrackID")]
    pls = {
        n.get("Name"): [t.get("Key") for t in n.findall("TRACK")]
        for n in root.iter("NODE")
        if n.get("Type") == "1"
    }
    return ids, pls


def test_path_merge_removes_dup_moves_playlist_entries_and_sums_plays(
    xml_library: tuple[RekordboxDB, Path], auth_token: dict[str, str]
) -> None:
    db, lib = xml_library
    keep = db.xml_db.tracks["1"]["path"]
    dup = db.xml_db.tracks["2"]["path"]

    r = _post(
        "/api/duplicates/merge",
        {"keep_path": keep, "remove_paths": [dup, dup], "merge_play_counts": True},
        auth_token,
    )

    assert r.status_code == 200, r.text
    assert r.json()["data"] == {
        "removed": 1,
        "merged_play_count": 7,
        "playlist_entries_moved": 1,
    }
    assert "2" not in db.xml_db.tracks
    assert db.xml_db.tracks["1"]["PlayCount"] == 7
    ids, pls = _saved(lib)
    assert ids == ["1", "3", "4"]
    # The master takes the duplicate's place; a playlist holding both keeps one entry.
    assert pls == {"Only dup": ["3", "1"], "Both": ["1", "3"]}
    assert Path(dup).exists(), "merge never deletes files"


def test_path_merge_unknown_master_is_404(
    xml_library: tuple[RekordboxDB, Path], auth_token: dict[str, str]
) -> None:
    db, _ = xml_library
    r = _post(
        "/api/duplicates/merge",
        {"keep_path": "C:/nowhere.mp3", "remove_paths": [db.xml_db.tracks["2"]["path"]]},
        auth_token,
    )
    assert r.status_code == 404, r.text
    assert "2" in db.xml_db.tracks


def test_id_merge_counts_real_removals(
    xml_library: tuple[RekordboxDB, Path], auth_token: dict[str, str]
) -> None:
    _, lib = xml_library

    r = _post(
        "/api/tools/duplicates/merge", {"keep_id": "1", "remove_ids": ["2", "99"]}, auth_token
    )

    assert r.status_code == 200, r.text
    assert r.json()["removed"] == 1
    ids, pls = _saved(lib)
    assert ids == ["1", "3", "4"]
    assert pls["Only dup"] == ["3", "1"]


def test_merge_all_keeps_playlists_and_skips_blank_or_none_titles(
    xml_library: tuple[RekordboxDB, Path], auth_token: dict[str, str]
) -> None:
    db, lib = xml_library
    db.xml_db.tracks["3"]["Title"] = None  # a live row can hold Title None
    db.xml_db.tracks["3"]["Artist"] = "New Import"
    db.xml_db.add_track(
        {"TrackID": "5", "Title": None, "Artist": "New Import", "path": "C:/m/x.mp3"}
    )

    groups = services.LibraryTools.find_duplicates()
    assert [sorted(g["ids"]) for g in groups] == [["1", "2", "4"]]

    r = _post("/api/tools/duplicates/merge-all", None, auth_token)

    assert r.status_code == 200, r.text
    assert r.json()["groups_merged"] == 1
    ids, pls = _saved(lib)
    assert len(ids) == 3 and {"3", "5"} < set(ids)
    kept = next(i for i in ids if i not in ("3", "5"))
    assert pls == {"Only dup": ["3", kept], "Both": [kept, "3"]}
