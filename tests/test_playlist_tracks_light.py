"""Track-list routes answer light rows by default (app/main.py ``_track_list_response``).

``GET /api/playlist/{pid}/tracks`` used to return the cached track dicts whole, beat
grid included: ~31 kB per track. PC test 2026-11-29 on a copy of the real library:
the 2579-track smart list "Kein Genre" was 78 MB, took 8.8 s, and FastAPI encoded it
on the event loop, so every other request waited as long. No frontend caller reads
beatGrid / Cues / positionMarks / phrases from a list row; the editors load the one
track (``/api/track/{id}``, ``/api/track/{id}/beatgrid``).

The contracts:

* playlist, smart-playlist evaluate, artist / label / album lists and the artist
  page's local tracks leave out ``_LIGHT_DROP_FIELDS`` unless ``light=false``;
* every other field is unchanged, and the playlist route still adds ``id``,
  ``ArtistName`` and ``filename``;
* the projection copies, never mutates the cached dicts (USB export and
  rekordbox.xml read grids and cues from them);
* the lists are encoded in the threadpool, not on the event loop;
* a light row stays small: payload per track is bounded, whatever the grid length.

The library is a real ``RekordboxDB`` facade in XML mode with hand-filled tracks.
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any

import httpx
import pytest

from app import main, services
from app.database import RekordboxDB
from app.library_source import XmlLibrarySource
from app.main import app

HEAVY = main._LIGHT_DROP_FIELDS
GRID_LEN = 700
#: A light row of the fixture is ~0.4 kB; a full one ~45 kB. Real rows: 31 kB -> ~1 kB.
LIGHT_ROW_MAX_BYTES = 1500

SMART_CRITERIA = {
    "LogicalOperator": "all",
    "conditions": [{"Field": "4", "Operator": "1", "ValueLeft": "Techno"}],
}


def _get(url: str, params: dict[str, str] | None = None) -> httpx.Response:
    async def _go() -> httpx.Response:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            return await ac.get(url, params=params)

    return asyncio.run(_go())


def _grid(n: int) -> list[dict[str, Any]]:
    return [
        {"time": round(i * 0.46875, 5), "bpm": 128.0, "beat": (i % 4) + 1, "metro": "4/4"}
        for i in range(n)
    ]


def _track(tid: str, path: str) -> dict[str, Any]:
    return {
        "id": tid,
        "TrackID": tid,
        "Title": f"Title {tid}",
        "Artist": "Some Artist",
        "Album": "Some Album",
        "BPM": 128.0,
        "Key": "8A",
        "Genre": "Techno",
        "Label": "Some Label",
        "TotalTime": 300,
        "Rating": 3,
        "path": path,
        "beatGrid": _grid(GRID_LEN),
        "Cues": [{"Name": "Drop", "Start": 60.0, "Num": 0, "Type": "0"}],
        "positionMarks": [{"Name": "Drop", "Type": "0", "Start": 60.0, "Num": 0}],
        "phrases": [{"start": 0.0, "end": 30.0, "label": "Intro"}],
    }


@pytest.fixture
def facade(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RekordboxDB:
    monkeypatch.setattr(
        services.SettingsManager, "load", staticmethod(lambda: {"hide_streaming": False})
    )
    lib = RekordboxDB()
    lib.mode = "xml"
    xml = lib.xml_db
    xml.xml_path = tmp_path / "rekordbox.xml"
    xml.tracks = {tid: _track(tid, str(tmp_path / f"{tid} a&b.mp3")) for tid in ("1", "2", "3")}
    xml.playlists = [
        {"ID": "P1", "Name": "List", "Type": "1", "ParentID": "ROOT"},
        {"ID": "S1", "Name": "Smart", "Type": "4", "ParentID": "ROOT", "SmartList": SMART_CRITERIA},
    ]
    xml.playlists_tracks = {"P1": [xml.tracks["2"], xml.tracks["1"]]}
    xml._extract_metadata()
    xml.loaded = True
    lib.loaded = True
    monkeypatch.setattr(main, "db", lib)
    return lib


def _assert_light(row: dict[str, Any], cached: dict[str, Any]) -> None:
    assert not set(HEAVY) & set(row), sorted(set(HEAVY) & set(row))
    for k, v in cached.items():
        if k not in HEAVY:
            assert row[k] == v, k


def _assert_cache_intact(facade: RekordboxDB) -> None:
    for t in facade.xml_db.tracks.values():
        assert len(t["beatGrid"]) == GRID_LEN
        assert t["Cues"] and t["positionMarks"] and t["phrases"]


# --- /api/playlist/{pid}/tracks ---------------------------------------------------


def test_playlist_rows_are_light_by_default(facade: RekordboxDB) -> None:
    r = _get("/api/playlist/P1/tracks")
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/json"
    body = r.json()
    assert [t["id"] for t in body] == ["2", "1"]
    for row in body:
        cached = facade.xml_db.tracks[row["id"]]
        _assert_light(row, cached)
        assert row["ArtistName"] == "Some Artist"
        assert row["filename"] == f"{row['id']}%20a%26b.mp3"
    _assert_cache_intact(facade)
    assert "ArtistName" not in facade.xml_db.tracks["1"]


@pytest.mark.parametrize("flag", ["false", "0"])
def test_playlist_light_false_keeps_the_heavy_fields(facade: RekordboxDB, flag: str) -> None:
    body = _get("/api/playlist/P1/tracks", {"light": flag}).json()
    for row in body:
        cached = facade.xml_db.tracks[row["id"]]
        assert {k: v for k, v in row.items() if k not in ("ArtistName", "filename")} == cached


def test_playlist_payload_per_track_stays_small(facade: RekordboxDB) -> None:
    light = _get("/api/playlist/P1/tracks")
    full = _get("/api/playlist/P1/tracks", {"light": "false"})
    assert len(light.content) / 2 < LIGHT_ROW_MAX_BYTES, len(light.content)
    assert len(full.content) > 20 * len(light.content)


def test_unknown_playlist_is_an_empty_list(facade: RekordboxDB) -> None:
    r = _get("/api/playlist/nope/tracks")
    assert r.status_code == 200
    assert r.json() == []


def test_playlist_list_is_encoded_in_the_threadpool(
    facade: RekordboxDB, monkeypatch: pytest.MonkeyPatch
) -> None:
    loop_threads: list[threading.Thread] = []
    encode_threads: list[threading.Thread] = []
    real_encode = main._encode_track_list

    def spy(tracks: list[dict[str, Any]]) -> bytes:
        encode_threads.append(threading.current_thread())
        return real_encode(tracks)

    monkeypatch.setattr(main, "_encode_track_list", spy)

    async def _go() -> httpx.Response:
        loop_threads.append(threading.current_thread())
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            return await ac.get("/api/playlist/P1/tracks")

    r = asyncio.run(_go())
    assert r.status_code == 200, r.text
    assert len(r.json()) == 2
    assert encode_threads and encode_threads[0] is not loop_threads[0]


def test_usb_source_keeps_grids_after_a_light_playlist_fetch(facade: RekordboxDB) -> None:
    assert _get("/api/playlist/P1/tracks").status_code == 200
    exported = XmlLibrarySource(facade.xml_db).get_track("1")
    assert exported is not None
    assert len(exported["beats"]) == GRID_LEN
    assert exported["position_marks"]


# --- smart-playlist evaluate --------------------------------------------------------


def test_smart_evaluate_is_light_by_default(facade: RekordboxDB) -> None:
    r = _get("/api/playlists/smart/S1/evaluate")
    assert r.status_code == 200, r.text
    body = r.json()
    assert sorted(t["id"] for t in body) == ["1", "2", "3"]
    for row in body:
        _assert_light(row, facade.xml_db.tracks[row["id"]])
    _assert_cache_intact(facade)


def test_smart_evaluate_light_false_is_the_full_rows(facade: RekordboxDB) -> None:
    body = _get("/api/playlists/smart/S1/evaluate", {"light": "false"}).json()
    assert sorted(body, key=lambda t: t["id"]) == [facade.xml_db.tracks[i] for i in "123"]


# --- /api/{artist,label,album}/{id}/tracks -------------------------------------------


def _first_id(rows: list[dict[str, Any]]) -> str:
    assert rows, "fixture produced no metadata rows"
    return str(rows[0]["id"])


@pytest.mark.parametrize("kind", ["artist", "label", "album"])
def test_metadata_track_lists_are_light_by_default(facade: RekordboxDB, kind: str) -> None:
    ids = {
        "artist": lambda: _first_id(facade.get_all_artists()),
        "label": lambda: _first_id(facade.xml_db.get_all_labels()),
        "album": lambda: _first_id(facade.xml_db.get_all_albums()),
    }
    aid = ids[kind]()
    light = _get(f"/api/{kind}/{aid}/tracks")
    assert light.status_code == 200, light.text
    rows = light.json()
    assert sorted(t["id"] for t in rows) == ["1", "2", "3"]
    for row in rows:
        _assert_light(row, facade.xml_db.tracks[row["id"]])
    full = _get(f"/api/{kind}/{aid}/tracks", {"light": "false"}).json()
    assert all(len(t["beatGrid"]) == GRID_LEN for t in full)
    _assert_cache_intact(facade)


# --- /api/artists/{id}/local-tracks ---------------------------------------------------


def test_artist_local_tracks_are_light_by_default(
    facade: RekordboxDB, monkeypatch: pytest.MonkeyPatch
) -> None:
    role = {"role": "primary", "confidence": "high", "source": "artist_field", "reason": "x"}

    def fake_local_tracks(db: Any, collection_id: str) -> dict[str, Any]:
        assert db is facade
        rows = [{**t, "artist_role": role} for t in facade.xml_db.tracks.values()]
        return {"collection_id": collection_id, "tracks": rows, "counts": {"total": len(rows)}}

    monkeypatch.setattr(main.artist_attribution, "local_tracks", fake_local_tracks)

    r = _get("/api/artists/a_1/local-tracks")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ok" and body["counts"] == {"total": 3}
    for row in body["tracks"]:
        _assert_light(row, facade.xml_db.tracks[row["id"]])
        assert row["artist_role"] == role

    full = _get("/api/artists/a_1/local-tracks", {"light": "false"}).json()
    assert all(len(t["beatGrid"]) == GRID_LEN for t in full["tracks"])
    _assert_cache_intact(facade)
