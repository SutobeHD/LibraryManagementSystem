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
* a light row stays small: payload per track is bounded, whatever the grid length;
* an unknown playlist is a 404 and a failed read a 500 with a text, in both library modes.
  Both used to be 200 with ``[]``, so the page showed an empty playlist and a copy of it
  was made empty. Without an open library and during a load ``[]`` stays.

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
from app.live_database import LiveRekordboxDB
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


# --- a failed read is no empty list ----------------------------------------------------

RULE = (
    '<NODE Id="1" LogicalOperator="1" AutomaticUpdate="0"><CONDITION PropertyName="genre" '
    'Operator="1" ValueUnit="" ValueLeft="Techno" ValueRight=""/></NODE>'
)
BOTH_ROUTES = pytest.mark.parametrize("url", ["/api/library/tracks", "/api/playlist/P1/tracks"])


def _node(pid: str, kind: str, parent: str = "ROOT", **more: Any) -> dict[str, Any]:
    return {"ID": pid, "Name": pid, "Type": kind, "ParentID": parent, **more}


@pytest.fixture
def live_facade(facade: RekordboxDB, tmp_path: Path) -> RekordboxDB:
    """The facade in live mode: P1 and the empty E1 as lists, a folder with two lists that
    share a track, an empty folder, and intelligent lists with and without a readable rule."""
    live = LiveRekordboxDB(str(tmp_path / "master.db"))
    live.tracks = {
        tid: {**_track(tid, str(tmp_path / f"{tid}.mp3")), "ID": tid} for tid in ("1", "2", "3")
    }
    live.playlists = [
        _node("P1", "1"),
        _node("E1", "1"),
        _node("F1", "0"),
        _node("F2", "0", "F1"),
        _node("L1", "1", "F1"),
        _node("L2", "1", "F2"),
        _node("F0", "0"),
        _node("S1", "4", smart_list=RULE),
        _node("S2", "4", smart_list="<NODE"),
        _node("S3", "4", smart_list=None),
    ]
    live.playlists_tracks.update(
        {"P1": ["2", "1", "2", "gone"], "L1": ["3", "1"], "L2": ["1", "2"]}
    )
    live.loaded = True
    facade.live_db = live
    facade.mode = "live"
    return facade


@pytest.fixture(params=["xml", "live"])
def either(request: pytest.FixtureRequest) -> RekordboxDB:
    return request.getfixturevalue("facade" if request.param == "xml" else "live_facade")


def _break(monkeypatch: pytest.MonkeyPatch, lib: RekordboxDB) -> None:
    """Every read of the track table fails; it is where both routes get their rows."""

    def _broken(_source: Any) -> Any:
        raise RuntimeError("database disk image is malformed")

    monkeypatch.setattr(lib, "_strip_streaming", _broken)
    monkeypatch.setattr(lib, "_get_hide_streaming_setting", lambda: True)


def test_unknown_playlist_is_not_found(either: RekordboxDB) -> None:
    r = _get("/api/playlist/nope/tracks")
    assert r.status_code == 404
    assert r.json() == {"detail": "This playlist is not in the library."}


@BOTH_ROUTES
def test_failed_read_is_an_error(
    either: RekordboxDB, monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    _break(monkeypatch, either)
    r = _get(url)
    assert r.status_code == 500
    what = "playlist" if "playlist" in url else "library"
    assert r.json() == {"detail": f"The {what} could not be read: database disk image is malformed"}


def test_error_inside_the_live_reader_is_an_error(live_facade: RekordboxDB) -> None:
    assert live_facade.live_db is not None
    live_facade.live_db.playlists_tracks = None
    assert live_facade.get_playlist_tracks("P1") == []  # its other callers rely on it
    assert _get("/api/playlist/P1/tracks").status_code == 500


def test_unreadable_rule_is_an_error(live_facade: RekordboxDB) -> None:
    r = _get("/api/playlist/S2/tracks")
    assert r.status_code == 500
    assert "rule of this intelligent playlist cannot be read" in r.json()["detail"]


def _made_in_the_app(lib: RekordboxDB) -> str:
    """An intelligent playlist made in the app: criteria, no rows. Only track 2 matches."""
    assert lib.active_db is not None
    lib.active_db.tracks["2"]["Genre"] = "House"
    rule = {"Field": "4", "Operator": "1", "ValueLeft": "House"}
    criteria = {"LogicalOperator": "all", "conditions": [rule]}
    if lib.mode == "xml":
        lib.xml_db.playlists.append(_node("M1", "4", SmartList=criteria))
    else:
        lib.playlists.append(_node("M1", "1"))
        assert lib.update_smart_playlist("M1", criteria)
    return "M1"


def test_intelligent_playlist_made_in_the_app_lists_its_matches(either: RekordboxDB) -> None:
    pid = _made_in_the_app(either)
    assert either.active_db.read_playlist_tracks(pid) == []  # the backend has no rows for it
    r = _get(f"/api/playlist/{pid}/tracks")
    assert r.status_code == 200, r.text
    assert [t["id"] for t in r.json()] == ["2"]
    assert either.read_playlist_tracks(pid) == either.get_playlist_tracks(pid)


def test_failed_evaluation_of_an_app_made_list_is_an_error(
    either: RekordboxDB, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _broken(_pid: str) -> Any:
        raise RuntimeError("no answer")

    pid = _made_in_the_app(either)
    monkeypatch.setattr(either, "evaluate_smart_playlist", _broken)
    r = _get(f"/api/playlist/{pid}/tracks")
    assert r.status_code == 500
    assert r.json() == {"detail": "The playlist could not be read: no answer"}


def test_empty_playlist_is_an_empty_list(either: RekordboxDB) -> None:
    if either.mode == "xml":
        either.xml_db.playlists.append(_node("E1", "1"))
    r = _get("/api/playlist/E1/tracks")
    assert (r.status_code, r.json()) == (200, [])


def test_live_reader_lists_what_the_lenient_one_lists(live_facade: RekordboxDB) -> None:
    live = live_facade.live_db
    assert live is not None
    rows = {p["ID"]: live.get_playlist_tracks(p["ID"]) for p in live.playlists if p["ID"] != "S2"}
    assert {pid: live.read_playlist_tracks(pid) for pid in rows} == rows
    shown = {pid: [t["ID"] for t in tracks] for pid, tracks in rows.items()}
    assert shown["P1"] == ["2", "1", "2"]
    assert shown["F1"] == ["3", "1", "2"]
    assert shown["S1"] == ["1", "2", "3"]
    assert shown["E1"] == shown["F0"] == shown["S3"] == []
    assert live.read_playlist_tracks("ROOT") == live.get_playlist_tracks("ROOT") != []


@pytest.mark.parametrize("url", ["/api/library/tracks", "/api/playlist/nope/tracks"])
@pytest.mark.parametrize("state", ["nothing open", "load running"])
def test_no_library_or_a_running_load_stays_an_empty_list(
    either: RekordboxDB, monkeypatch: pytest.MonkeyPatch, url: str, state: str
) -> None:
    if state == "nothing open":
        either.loaded = False
    else:
        either._loads_running = 1
    _break(monkeypatch, either)
    r = _get(url)
    assert (r.status_code, r.json()) == (200, [])


def test_a_load_that_ends_during_the_read_stays_an_empty_list(
    facade: RekordboxDB, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _ends(_pid: str) -> Any:
        facade._loads_running = 0
        raise main.PlaylistNotFound("P1")

    facade._loads_running = 1
    monkeypatch.setattr(facade, "read_playlist_tracks", _ends)
    r = _get("/api/playlist/P1/tracks")
    assert (r.status_code, r.json()) == (200, [])


def test_fresh_install_is_an_empty_list(monkeypatch: pytest.MonkeyPatch) -> None:
    lib = RekordboxDB()
    lib.mode = "xml"
    monkeypatch.setattr(main, "db", lib)
    for url in ("/api/library/tracks", "/api/playlist/P1/tracks"):
        r = _get(url)
        assert (r.status_code, r.json()) == (200, [])
