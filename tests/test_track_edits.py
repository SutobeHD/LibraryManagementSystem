"""Track-Editor store: the one cue / grid shape, saving, conflicts, failures, auth.

The library is a real ``RekordboxDB`` facade on a temp folder: XML cases parse a real
file, live cases fill ``LiveRekordboxDB`` through its own loaders with a stub reader.
"""

from __future__ import annotations

import asyncio
import copy
import json
import sqlite3
import threading
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute

import app.live_database as live_database
from app.anlz_safe import SafeAnlzParser, _has_unread_beats, _parse_beatgrids_in_worker
from app.auth import require_session
from app.database import RekordboxDB, _db_write_lock
from app.track_edits import model, routes, schema

API = "/api/track-edits"


# ------------------------------------------------------------------------------- set-up


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    path = tmp_path / "data" / "track_edits.db"
    monkeypatch.setattr(schema, "_db_path", lambda: path)
    yield path
    schema._close_thread_conn()


def _cue(ident: str, kind: int, start: int, end: int = -1, name: str = "", **raw: Any) -> Any:
    return SimpleNamespace(
        id=ident, content_id="100", kind=kind, in_msec=start, out_msec=end, comment=name, **raw
    )


class _Reader:
    """The two rbox calls the cue loader makes. ``None`` = the call fails."""

    def __init__(self, cues: list[Any] | None, mirror: list[Any] | None = None) -> None:
        self.cues, self.mirror = cues, mirror

    def get_cues(self) -> list[Any]:
        if self.cues is None:
            raise RuntimeError("Unexpected null for non-null column")
        return self.cues

    def get_content_cues(self) -> list[Any]:
        if self.mirror is None:
            raise RuntimeError("mirror unreadable")
        return self.mirror


CUES = [
    _cue("11", 1, 1000, name="Intro", color=2, color_table_index=22, active_loop=0),
    _cue("12", 5, 5000, 9000, name="Loop", active_loop=1),
    _cue("13", 0, 30000, name="mem"),
]
BEATS = [{"time": 0.05 + i * 0.5, "bpm": 120.0, "beat": i % 4 + 1} for i in range(8)]


def _reload(db: RekordboxDB, cues: list[Any] | None, mirror: list[Any] | None = None) -> None:
    """What ``LiveRekordboxDB.load`` does with tracks and cues."""
    live = db.active_db
    for track in live.tracks.values():
        track.pop("Cues", None)
    live._local.conn = _Reader(cues, mirror)
    live._load_cues()
    live._local.conn = None


@pytest.fixture
def live(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: Path) -> RekordboxDB:
    db = RekordboxDB()
    db.live_db_path = tmp_path / "rekordbox" / "master.db"
    db.live_db_path.parent.mkdir()
    db.live_db_path.write_bytes(b"not really a database" * 100)
    db.mode = "live"
    db.active_db.tracks = {
        "100": {
            "ID": "100",
            "Title": "Song",
            "Artist": "Someone",
            "path": str(tmp_path / "song.mp3"),
            "BPM": 120.0,
            "Key": "8A",
            "TotalTime": 60.0,
            "beatGrid": copy.deepcopy(BEATS),
        },
        "200": {"ID": "200", "Title": "Stream", "path": "soundcloud:tracks:1", "TotalTime": 0.0},
    }
    db.active_db.loaded = db.loaded = True
    _reload(db, CUES)
    monkeypatch.setattr(routes, "db", db)
    return db


class TestClient:
    """Sync calls through httpx.ASGITransport."""

    __test__ = False

    def __init__(self, headers: dict[str, str]) -> None:
        self.app = FastAPI()
        self.app.include_router(routes.router)
        self.headers = headers

    def request(
        self, method: str, url: str, headers: dict[str, str] | None = None, **kwargs: Any
    ) -> httpx.Response:
        async def call() -> httpx.Response:
            transport = httpx.ASGITransport(app=self.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
                return await c.request(
                    method, url, headers=self.headers | (headers or {}), **kwargs
                )

        return asyncio.run(call())

    def get(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("GET", url, **kwargs)

    def put(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("PUT", url, **kwargs)

    def delete(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("DELETE", url, **kwargs)


@pytest.fixture
def client(auth_token: dict[str, str]) -> TestClient:
    return TestClient(dict(auth_token))


def _get(client: TestClient, tid: str = "100") -> dict[str, Any]:
    r = client.get(f"{API}/{tid}")
    assert r.status_code == 200, r.text
    return r.json()


def _put(client: TestClient, state: dict[str, Any], items: list[Any], **over: Any) -> Any:
    body = {"rev": state["rev"], "base_token": state["base_token"], "items": items} | over
    return client.put(f"{API}/100/cues", json=body)


def _put_grid(client: TestClient, state: dict[str, Any], beats: list[Any]) -> Any:
    body = {"rev": state["rev"], "base_token": state["base_token"], "beats": beats}
    return client.put(f"{API}/100/grid", json=body)


def _renamed(state: dict[str, Any], name: str = "New") -> list[dict[str, Any]]:
    items = copy.deepcopy(state["items"])
    items[0]["name"] = name
    return items


NEW = {"id": "new-1", "slot": 7, "in_ms": 12000, "out_ms": None, "name": "Drop", "rgb": [255, 0, 1]}


# ------------------------------------------------------------------------------ one shape


def test_live_cues_shape(live: RekordboxDB, client: TestClient) -> None:
    cues = _get(client)["cues"]
    assert (cues["state"], cues["source"], cues["cue_source"], cues["rev"]) == (
        "ok",
        "rekordbox",
        "djmdCue",
        0,
    )
    assert cues["items"][0] == {
        "id": "11",
        "slot": 0,
        "in_ms": 1000,
        "out_ms": None,
        "name": "Intro",
        "active_loop": False,
        "rgb": None,
        "readonly": False,
        "raw": {"Kind": 1, "Color": 2, "ColorTableIndex": 22, "ActiveLoop": 0},
    }
    loop, mem = cues["items"][1:]
    assert (loop["slot"], loop["out_ms"], loop["active_loop"]) == (3, 9000, True)
    assert mem["slot"] == -1


def test_unknown_kind_is_readonly_and_missing_ids_are_made_unique() -> None:
    entry = live_database.LiveRekordboxDB._cue_dict
    cues = model.cues_from_live(
        [entry("9", 4, 10, -1, ""), entry("", 0, 5, -1, ""), entry("", 0, 5, -1, "")]
    )
    assert [(c["id"], c["readonly"]) for c in cues] == [
        ("rb--1-5", False),
        ("rb--1-5-1", False),
        ("9", True),
    ]
    assert cues[2]["raw"]["Kind"] == 4


XML = """<?xml version="1.0" encoding="UTF-8"?>
<DJ_PLAYLISTS Version="1.0.0"><COLLECTION Entries="1">
<TRACK TrackID="100" Name="Song" Artist="Someone" TotalTime="{total}" AverageBpm="120"
 Location="file://localhost/C:/Music/song.mp3">{tempo}
<POSITION_MARK Name="A" Type="0" Start="1.5" Num="0" Red="40" Green="226" Blue="20"/>
<POSITION_MARK Name="twin" Type="0" Start="2.001" Num="-1" Red="0" Green="0" Blue="0"/>
<POSITION_MARK Name="twin" Type="0" Start="2.001" Num="-1"/>
<POSITION_MARK Name="loop" Type="4" Start="3" End="4.25" Num="1"/>
<POSITION_MARK Name="fade" Type="1" Start="0.5" End="1" Num="-1"/>
</TRACK></COLLECTION><PLAYLISTS><NODE Type="0" Name="ROOT" Count="0"/></PLAYLISTS></DJ_PLAYLISTS>
"""
ONE_TEMPO = '<TEMPO Inizio="0.025" Bpm="120.00" Metro="4/4" Battito="3"/>'
TWO_TEMPO = ONE_TEMPO + '<TEMPO Inizio="1.025" Bpm="100.00" Metro="4/4" Battito="1"/>'


def _open_xml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tempo: str, total: str = "4"
) -> RekordboxDB:
    path = tmp_path / "lib.xml"
    path.write_text(XML.format(tempo=tempo, total=total), encoding="utf-8")
    db = RekordboxDB()
    db.mode = "xml"
    assert db.load_library(str(path))
    monkeypatch.setattr(routes, "db", db)
    return db


def test_xml_cues_shape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: Path, client: TestClient
) -> None:
    _open_xml(tmp_path, monkeypatch, ONE_TEMPO)
    cues = _get(client)["cues"]
    assert cues["cue_source"] == "xml"
    got = [
        (c["id"], c["slot"], c["in_ms"], c["out_ms"], c["rgb"], c["readonly"])
        for c in cues["items"]
    ]
    assert got == [
        ("xml--1-500-0", -1, 500, 1000, None, True),
        ("xml-0-1500-0", 0, 1500, None, [40, 226, 20], False),
        ("xml--1-2001-0", -1, 2001, None, None, False),
        ("xml--1-2001-1", -1, 2001, None, None, False),
        ("xml-1-3000-0", 1, 3000, 4250, None, False),
    ]
    # One twin deleted, the other kept: a valid edit, and the readonly fade came back.
    r = _put(client, cues, [c for c in cues["items"] if c["id"] != "xml--1-2001-0"])
    assert r.status_code == 200, r.text
    assert len(r.json()["items"]) == 4


def test_xml_grid_one_and_two_tempo_nodes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: Path, client: TestClient
) -> None:
    _open_xml(tmp_path, monkeypatch, ONE_TEMPO)
    grid = _get(client)["grid"]["items"]
    assert [b["time_ms"] for b in grid] == [25 + 500 * k for k in range(8)]
    assert [b["beat"] for b in grid[:4]] == [3, 4, 1, 2]
    assert {b["bpm_x100"] for b in grid} == {12000}

    _open_xml(tmp_path, monkeypatch, TWO_TEMPO)
    grid = _get(client)["grid"]["items"]
    assert [(b["time_ms"], b["bpm_x100"], b["beat"]) for b in grid] == [
        (25, 12000, 3),
        (525, 12000, 4),
        (1025, 10000, 1),
        (1625, 10000, 2),
        (2225, 10000, 3),
        (2825, 10000, 4),
        (3425, 10000, 1),
    ]


def test_xml_grid_does_not_sum_rounding() -> None:
    beats = model.grid_from_xml([{"time": 0.0, "bpm": 174.0, "beat": 1}], 600.0)
    assert len(beats) == 1740, "the beat on the very end is not in the track"
    assert beats[-1]["time_ms"] == round(1739 * 60000 / 174)


def test_xml_marker_just_after_a_beat_adds_no_stray_beat() -> None:
    """Real grids step by up to 1.3 beats at a correction; a gap of two beats is filled."""
    marks = [{"time": t, "bpm": 120.0, "beat": b} for t, b in ((0.0, 1), (0.65, 2), (1.65, 4))]
    beats = model.grid_from_xml(marks, 0.0)
    assert [(b["time_ms"], b["beat"]) for b in beats] == [(0, 1), (650, 2), (1150, 3), (1650, 4)]


def test_xml_grid_with_one_tempo_per_beat_stays_as_it_is() -> None:
    beats = model.grid_from_xml(BEATS, 0.0)
    assert beats == model.grid_from_live(BEATS)


@pytest.mark.parametrize("bad", ['Inizio="nan" Bpm="120"', 'Inizio="0" Bpm="99999999999"'])
def test_unreadable_xml_grid_is_an_error_not_an_empty_grid(
    bad: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: Path, client: TestClient
) -> None:
    _open_xml(tmp_path, monkeypatch, f"<TEMPO {bad}/>", total="600")
    answer = _get(client)
    assert (answer["grid"]["state"], answer["cues"]["state"]) == ("error", "ok")


# --------------------------------------------------------------------------- track header


def test_track_header(live: RekordboxDB, client: TestClient, tmp_path: Path) -> None:
    assert _get(client)["track"] == {
        "id": "100",
        "title": "Song",
        "artist": "Someone",
        "path": str(tmp_path / "song.mp3"),
        "bpm": 120.0,
        "key": "8A",
        "duration_s": 60.0,
        "streaming": False,
        "file_exists": False,
    }
    (tmp_path / "song.mp3").write_bytes(b"x")
    assert _get(client)["track"]["file_exists"] is True
    stream = _get(client, "200")
    assert (stream["track"]["streaming"], stream["track"]["file_exists"]) == (True, False)
    assert (stream["cues"]["state"], stream["grid"]["state"]) == ("none", "none")


# --------------------------------------------------------------------------------- saving


def test_first_save_survives_a_restart(live: RekordboxDB, client: TestClient, store: Path) -> None:
    before = _get(client)["cues"]
    shared = copy.deepcopy(live.active_db.tracks)
    master = live.live_db_path.read_bytes()
    saved = _put(client, before, [*_renamed(before), NEW]).json()
    assert (saved["source"], saved["rev"], saved["base_changed"]) == ("app", 1, False)
    assert saved["items"][2] == NEW | {"active_loop": False, "readonly": False, "raw": {}}

    schema._ready.clear()
    schema._close_thread_conn()
    assert _get(client)["cues"] == saved
    row = (
        sqlite3.connect(store)
        .execute("SELECT base_json, rev, title, artist, path, cue_source FROM track_edits")
        .fetchall()
    )
    assert json.loads(row[0][0]) == before["items"]
    assert row[0][1:] == (1, "Song", "Someone", live.active_db.tracks["100"]["path"], "djmdCue")

    assert live.active_db.tracks == shared, "the shared track dicts were changed"
    assert live.live_db_path.read_bytes() == master
    assert [p.name for p in live.live_db_path.parent.iterdir()] == ["master.db"]


def test_grid_save_and_back_to_the_original(live: RekordboxDB, client: TestClient) -> None:
    grid = _get(client)["grid"]
    moved = [b | {"time_ms": b["time_ms"] + 10} for b in grid["items"]]
    saved = _put_grid(client, grid, moved).json()
    assert (saved["items"], saved["source"], saved["rev"]) == (moved, "app", 1)
    back = _put_grid(client, saved, grid["items"]).json()
    assert (back["items"], back["source"], back["rev"]) == (grid["items"], "rekordbox", 2)
    assert client.get(API).json() == []


def test_unedited_save_makes_no_row(live: RekordboxDB, client: TestClient) -> None:
    cues = _get(client)["cues"]
    same = _put(client, cues, list(reversed(cues["items"]))).json()
    assert (same["source"], same["rev"]) == ("rekordbox", 0)


def test_rev_conflict_and_lost_answer(live: RekordboxDB, client: TestClient) -> None:
    start = _get(client)["cues"]
    saved = _put(client, start, _renamed(start)).json()
    again = _put(client, start, _renamed(start))
    assert (again.status_code, again.json()) == (200, saved), "lost answer"
    clash = _put(client, start, _renamed(start, "Other"))
    assert clash.status_code == 409
    assert clash.json()["detail"]["reason"] == "rev"
    assert clash.json()["detail"]["current"] == saved
    assert _get(client)["cues"] == saved


def test_first_save_needs_the_current_base(live: RekordboxDB, client: TestClient) -> None:
    old = _get(client)["cues"]
    _reload(live, CUES[:2])
    r = _put(client, old, _renamed(old))
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert detail["reason"] == "base_moved"
    assert detail["current"] == _get(client)["cues"]
    assert client.get(API).json() == []


def test_later_save_keeps_or_replaces_the_base(live: RekordboxDB, client: TestClient) -> None:
    start = _get(client)["cues"]
    saved = _put(client, start, _renamed(start)).json()
    _reload(live, CUES[:2])
    moved = _get(client)["cues"]
    assert (moved["base_changed"], moved["base_token"]) == (True, start["base_token"])
    assert moved["items"] == saved["items"]

    kept = _put(client, moved, _renamed(start, "Two")).json()
    assert (kept["base_changed"], kept["base_token"]) == (True, start["base_token"])
    wrong = _put(client, kept, _renamed(start, "Three"), base_token="nonsense")
    assert wrong.json()["detail"]["reason"] == "base_moved"
    taken = _put(client, kept, _renamed(start, "Two"), base_token=kept["current_token"]).json()
    assert (taken["base_changed"], taken["base_token"]) == (False, kept["current_token"])
    assert taken["rev"] == 3


def test_discard_then_save_keeps_rev_rising(live: RekordboxDB, client: TestClient) -> None:
    start = _get(client)["cues"]
    _put(client, start, _renamed(start))
    url = f"{API}/100/cues"
    assert client.delete(url, params={"rev": 0}).status_code == 409
    gone = client.delete(url, params={"rev": 1})
    assert gone.status_code == 200
    assert (gone.json()["source"], gone.json()["rev"]) == ("rekordbox", 2)
    assert gone.json()["items"] == start["items"]
    assert client.delete(url, params={"rev": 1}).json() == gone.json(), "lost answer"
    assert _put(client, start, _renamed(start)).status_code == 409, "rev 0 is over"
    assert _put(client, gone.json(), _renamed(start)).json()["rev"] == 3
    assert client.delete(f"{API}/100/title", params={"rev": 1}).status_code == 422


def test_list_names_edits_and_orphans(live: RekordboxDB, client: TestClient) -> None:
    state = _get(client)
    _put(client, state["cues"], _renamed(state["cues"]))
    _put_grid(client, state["grid"], state["grid"]["items"][:-1])
    [entry] = client.get(API).json()
    assert [(p["part"], p["rev"]) for p in entry["parts"]] == [("cues", 1), ("grid", 1)]
    assert (entry["content_id"], entry["title"], entry["in_library"]) == ("100", "Song", True)

    track = live.active_db.tracks.pop("100")
    assert client.get(f"{API}/100").status_code == 404
    [entry] = client.get(API).json()
    assert (entry["in_library"], entry["artist"], entry["path"]) == (
        False,
        "Someone",
        track["path"],
    )
    assert client.delete(f"{API}/100/cues", params={"rev": 1}).json()["rev"] == 2
    assert [p["part"] for p in client.get(API).json()[0]["parts"]] == ["grid"]
    assert client.delete(f"{API}/999/cues", params={"rev": 0}).status_code == 404

    live.live_db_path = live.live_db_path.with_name("other.db")
    assert client.get(API).json() == [], "another library has its own edits"


def test_stored_edit_is_readable_without_its_track(live: RekordboxDB, client: TestClient) -> None:
    url = f"{API}/100/cues"
    assert client.get(url).status_code == 404, "nothing stored yet"
    cues = _get(client)["cues"]
    saved = _put(client, cues, _renamed(cues)).json()
    path = live.active_db.tracks["100"]["path"]
    stored = client.get(url).json()
    assert stored["items"] == saved["items"]
    assert (stored["content_id"], stored["part"], stored["rev"]) == ("100", "cues", 1)
    assert (stored["title"], stored["artist"], stored["path"]) == ("Song", "Someone", path)
    assert stored["updated_at"]
    assert client.get(f"{API}/100/grid").status_code == 404
    assert client.get(f"{API}/100/beats").status_code == 422

    live.active_db.tracks.pop("100")
    assert client.get(url).json() == stored
    assert client.delete(url, params={"rev": 1}).status_code == 200
    assert client.get(url).status_code == 404, "discarded"

    live.loaded = False
    assert client.get(url).status_code == 503


# ----------------------------------------------------------------------------- validation


@pytest.mark.parametrize(
    ("change", "text"),
    [
        ({"slot": 0}, "used twice"),
        ({"slot": 8}, "slot"),
        ({"slot": True}, "slot"),
        ({"in_ms": -1}, "before the track"),
        ({"in_ms": "5"}, "not a number"),
        ({"in_ms": 1e300}, "out of range"),
        ({"out_ms": 12000}, "not after its start"),
        ({"in_ms": 61001}, "behind the end"),
        ({"out_ms": 61001}, "behind the end"),
        ({"name": "x" * 257}, "longer"),
        ({"name": "a\nb"}, "control"),
        ({"name": "\ud800"}, "control"),
        ({"rgb": [1, 2]}, "colour"),
        ({"rgb": [1, 2, 256]}, "colour"),
        ({"active_loop": True}, "active loop"),
        ({"readonly": True}, "read-only"),
        ({"id": ""}, "no id"),
        ({"id": "11"}, "twice"),
    ],
)
def test_bad_cues_are_refused(
    change: dict[str, Any], text: str, live: RekordboxDB, client: TestClient
) -> None:
    cues = _get(client)["cues"]
    body = {"rev": 0, "base_token": cues["base_token"], "items": [*cues["items"], NEW | change]}
    r = client.put(
        f"{API}/100/cues",
        content=json.dumps(body),
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 422
    assert text in r.json()["detail"]
    assert client.get(API).json() == []


@pytest.mark.parametrize("number", ["NaN", "Infinity"])
def test_not_a_number_is_refused(number: str, live: RekordboxDB, client: TestClient) -> None:
    token = _get(client)["cues"]["base_token"]
    item = json.dumps(NEW).replace("12000", number)
    body = f'{{"rev": 0, "base_token": "{token}", "items": [{item}]}}'
    r = client.put(f"{API}/100/cues", content=body, headers={"Content-Type": "application/json"})
    assert (r.status_code, "out of range" in r.text) == (422, True)


def test_limits_at_the_edge_pass(live: RekordboxDB, client: TestClient) -> None:
    cues = _get(client)["cues"]
    fill = [NEW | {"id": f"m{i}", "slot": -1, "in_ms": 61000} for i in range(497)]
    assert _put(client, cues, [*cues["items"], *fill]).status_code == 200
    more = [*cues["items"], *fill, NEW]
    assert "more than 500" in _put(client, _get(client)["cues"], more).json()["detail"]


def test_no_end_check_without_a_known_length(live: RekordboxDB, client: TestClient) -> None:
    live.active_db.tracks["100"]["TotalTime"] = 0.0
    cues = _get(client)["cues"]
    assert _put(client, cues, [*cues["items"], NEW | {"in_ms": 10**7}]).status_code == 200


def test_odd_rekordbox_cues_do_not_block_a_save(live: RekordboxDB, client: TestClient) -> None:
    odd = [
        _cue("1", 1, 90_000_000, name="far\x07" + "x" * 300),
        _cue("2", 1, -5),
        _cue("3", 4, 700, name="unknown kind"),
    ]
    _reload(live, [*odd, *CUES[1:]])
    cues = _get(client)["cues"]
    good = _put(client, cues, [*cues["items"], NEW])
    assert good.status_code == 200, good.text
    state = good.json()
    without = [c for c in state["items"] if c["id"] != "3"]
    assert "missing" in _put(client, state, without).json()["detail"]
    changed = [c | ({"name": "x"} if c["id"] == "3" else {}) for c in state["items"]]
    assert "read-only" in _put(client, state, changed).json()["detail"]
    touched = [c | ({"in_ms": 90_000_001} if c["id"] == "1" else {}) for c in state["items"]]
    assert _put(client, state, touched).status_code == 422


def test_client_cannot_change_raw(live: RekordboxDB, client: TestClient) -> None:
    cues = _get(client)["cues"]
    items = _renamed(cues)
    items[0]["raw"] = {"Kind": 99}
    items[1].pop("raw")
    assert [c["raw"] for c in _put(client, cues, items).json()["items"]] == [
        c["raw"] for c in cues["items"]
    ]


@pytest.mark.parametrize(
    ("beat", "text"),
    [
        ({"time_ms": 3550, "bpm_x100": 12000, "beat": 1}, "not after"),
        ({"time_ms": 4000, "bpm_x100": 12000, "beat": 0}, "1-4"),
        ({"time_ms": 4000, "bpm_x100": 12000, "beat": 5}, "1-4"),
        ({"time_ms": 4000, "bpm_x100": 0, "beat": 1}, "tempo"),
        ({"time_ms": 61001, "bpm_x100": 12000, "beat": 1}, "behind the end"),
        ({"time_ms": 4000, "beat": 1}, "not a number"),
    ],
)
def test_bad_beats_are_refused(
    beat: dict[str, Any], text: str, live: RekordboxDB, client: TestClient
) -> None:
    grid = _get(client)["grid"]
    r = _put_grid(client, grid, [*grid["items"], beat])
    assert r.status_code == 422
    assert text in r.json()["detail"]


def test_odd_rekordbox_beats_pass_and_beats_are_limited() -> None:
    odd = [{"time_ms": t, "bpm_x100": 0, "beat": 0} for t in (900, 100)]
    good = {"time_ms": 1000, "bpm_x100": 12000, "beat": 1}
    assert model.clean_beats([*odd, good], odd, 0.0) == [*odd, good]
    with pytest.raises(model.InvalidEdit, match="not after"):
        model.clean_beats([good, *odd], odd, 0.0)
    with pytest.raises(model.InvalidEdit, match="more than"):
        model.clean_beats([good] * (model.MAX_BEATS + 1), [], 0.0)


# ------------------------------------------------------------------ failures of the library


def test_failed_cue_source_refuses_saving(live: RekordboxDB, client: TestClient) -> None:
    good = _get(client)["cues"]
    _reload(live, None, None)
    cues = _get(client)["cues"]
    assert (cues["state"], cues["items"], cues["base_token"]) == ("error", [], None)
    r = _put(client, good, _renamed(good))
    assert (r.status_code, r.json()["detail"]["reason"]) == (409, "source_error")
    assert client.get(API).json() == []


def test_saved_edit_stays_visible_when_the_source_fails(
    live: RekordboxDB, client: TestClient
) -> None:
    start = _get(client)["cues"]
    saved = _put(client, start, _renamed(start)).json()
    _reload(live, None, None)
    cues = _get(client)["cues"]
    assert (cues["state"], cues["source"], cues["items"]) == ("error", "app", saved["items"])
    assert client.delete(f"{API}/100/cues", params={"rev": 1}).json()["rev"] == 2


def test_other_cue_source_is_no_change_and_no_original(
    live: RekordboxDB, client: TestClient
) -> None:
    """The mirror lacks this track's cues: an emptied list is still an edit."""
    start = _get(client)["cues"]
    saved = _put(client, start, _renamed(start)).json()
    _reload(live, None, [])
    cues = _get(client)["cues"]
    assert (cues["cue_source"], cues["base_changed"]) == ("mirror", False)
    assert (cues["base_cue_source"], saved["base_cue_source"]) == ("djmdCue", "djmdCue")
    assert cues["base_token"] != cues["current_token"]
    emptied = _put(client, saved, []).json()
    assert (emptied["source"], emptied["items"], emptied["rev"]) == ("app", [], 2)
    back = _put(client, emptied, start["items"]).json()
    assert (back["source"], back["base_cue_source"]) == ("rekordbox", "mirror")


def test_cues_that_appear_in_another_source_are_not_hidden_silently(
    live: RekordboxDB, client: TestClient
) -> None:
    """Edited while the mirror had no cues, then djmdCue shows the real ones."""
    _reload(live, None, [])
    empty = _get(client)["cues"]
    assert (empty["state"], empty["base_cue_source"]) == ("none", "mirror")
    assert _put(client, empty, [NEW]).status_code == 200
    _reload(live, CUES)
    cues = _get(client)["cues"]
    assert [c["id"] for c in cues["items"]] == ["new-1"]
    assert (cues["base_cue_source"], cues["cue_source"]) == ("mirror", "djmdCue")
    assert cues["base_token"] != cues["current_token"]


@pytest.mark.parametrize("blob", ["{broken", '{"ID": "1"}', '["x", {"ID": "1", "Kind": 1}]'])
def test_unreadable_mirror_row_is_an_error_for_its_track(
    blob: str, live: RekordboxDB, client: TestClient
) -> None:
    _reload(live, None, [SimpleNamespace(id="1", content_id="100", cues=blob)])
    assert _get(client)["cues"]["state"] == "error"
    assert _get(client, "200")["cues"]["state"] == "none"


def test_grid_states(
    live: RekordboxDB, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    grid = _get(client)["grid"]
    backend = live.active_db
    backend._grid_requested += 1
    loading = _get(client)["grid"]
    assert (loading["state"], loading["items"]) == ("loading", [])
    assert _put_grid(client, grid, grid["items"][:-1]).status_code == 503
    backend._grid_done = backend._grid_requested

    def crash(*_: Any) -> dict[str, Any]:
        raise RuntimeError("batch died")

    del backend.tracks["100"]["beatGrid"]
    monkeypatch.setattr(SafeAnlzParser, "load_all_beatgrids", crash)
    backend._load_beatgrids_from_anlz()
    assert _get(client)["grid"]["state"] == "error"
    assert _put_grid(client, grid, []).json()["detail"]["reason"] == "source_error"

    monkeypatch.setattr(SafeAnlzParser, "load_all_beatgrids", lambda *_: {})
    backend._load_beatgrids_from_anlz()
    assert _get(client)["grid"]["state"] == "none"


def test_parser_names_the_tracks_it_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    """One chunk fails, one works; a path lookup that fails takes all of them."""
    monkeypatch.setattr(
        "app.anlz_safe.resolve_anlz_paths",
        lambda _db, ids: {t: {"DAT": t} for t in ids if t != "9"},
    )

    class Executor:
        def submit(self, _fn: Any, chunk: list[tuple[str, str]]) -> Any:
            def result(timeout: float) -> dict[str, Any]:
                if chunk[0][0] == "1":
                    raise RuntimeError("worker error")
                return {tid: [{"time": 0.0}] if tid != "4" else [] for tid, _ in chunk}

            return SimpleNamespace(result=result)

    parser = SafeAnlzParser()
    monkeypatch.setattr(parser, "_ensure_executor", Executor)
    assert set(parser.load_all_beatgrids("x", ["1", "2", "3", "4", "9"], chunk_size=2)) == {"3"}
    assert parser.failed_ids == {"1", "2", "4"}

    def no_paths(*_: Any) -> dict[str, Any]:
        raise RuntimeError("no database")

    monkeypatch.setattr("app.anlz_safe.resolve_anlz_paths", no_paths)
    assert parser.load_all_beatgrids("x", ["3", "9"]) == {}
    assert parser.failed_ids == {"3", "9"}


def test_beats_the_reader_cannot_parse_are_no_empty_grid(tmp_path: Path) -> None:
    """One odd field makes pyrekordbox refuse the file: 354 beats once looked like none."""

    def dat(name: str, *tags: bytes) -> str:
        body = b"".join(tags)
        path = tmp_path / name
        head = b"PMAI" + (28).to_bytes(4, "big") + (28 + len(body)).to_bytes(4, "big")
        path.write_bytes(head + bytes(16) + body)
        return str(path)

    def tag(kind: bytes, content: bytes) -> bytes:
        return kind + (24).to_bytes(4, "big") + (12 + len(content)).to_bytes(4, "big") + content

    grid = tag(b"PQTZ", bytes(8) + (2).to_bytes(4, "big") + b"\xff" * 16)
    empty = tag(b"PQTZ", bytes(8) + (0).to_bytes(4, "big"))
    other = tag(b"PPTH", bytes(40))
    (tmp_path / "junk.DAT").write_bytes(b"junk")
    items = [
        ("odd", dat("odd.DAT", other, grid)),
        ("cut", dat("cut.DAT", other, grid[:-8])),
        ("empty", dat("empty.DAT", other, empty)),
        ("without", dat("without.DAT", other)),
        ("junk", str(tmp_path / "junk.DAT")),
        ("gone", str(tmp_path / "gone.DAT")),
    ]
    assert [tid for tid, path in items if _has_unread_beats(path)] == ["odd", "cut", "junk"]

    pytest.importorskip("pyrekordbox")
    assert _parse_beatgrids_in_worker(items) == {"odd": [], "cut": [], "junk": []}


def test_503_while_the_library_loads(
    live: RekordboxDB, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    cues = _get(client)["cues"]
    monkeypatch.setattr(routes, "LOCK_TIMEOUT_S", 0.05)
    held, release = threading.Event(), threading.Event()

    def loader() -> None:
        with _db_write_lock:
            held.set()
            release.wait(10)

    thread = threading.Thread(target=loader)
    thread.start()
    held.wait(5)
    try:
        answers = [
            client.get(f"{API}/100"),
            client.get(API),
            client.get(f"{API}/100/cues"),
            _put(client, cues, _renamed(cues)),
            client.delete(f"{API}/100/cues", params={"rev": 0}),
        ]
    finally:
        release.set()
        thread.join()
    assert [(r.status_code, r.json()["detail"]) for r in answers] == [
        (503, "library is loading")
    ] * 5

    # Nothing is loading below, so the text must not invite a page to wait.
    live.active_db.loaded = False  # set_mode() without a load
    r = client.get(f"{API}/999")
    assert (r.status_code, r.json()["detail"]) == (503, "no library is loaded")
    live.active_db.loaded, live.loaded = True, False  # unloaded, or a failed load
    r = client.get(f"{API}/999")
    assert (r.status_code, r.json()["detail"]) == (503, "no library is loaded")
    live.loaded = True
    assert client.get(f"{API}/999").status_code == 404


# ------------------------------------------------------------------- failures of the store


@pytest.mark.parametrize("text", ["{broken", '"text"', '[{"id": "1"}]', "[NaN]"])
def test_damaged_row_is_named_and_left_alone(
    text: str, live: RekordboxDB, client: TestClient, store: Path
) -> None:
    cues = _get(client)["cues"]
    saved = _put(client, cues, _renamed(cues)).json()

    def raw_row() -> Any:
        con = sqlite3.connect(store)
        try:
            return con.execute("SELECT * FROM track_edits").fetchall()
        finally:
            con.close()

    con = sqlite3.connect(store)
    con.execute("UPDATE track_edits SET payload_json = ?", (text,))
    con.commit()
    con.close()
    before = raw_row()
    for r in (
        client.get(f"{API}/100"),
        client.get(f"{API}/100/cues"),
        _put(client, saved, _renamed(cues, "x")),
    ):
        assert r.status_code == 500
        assert "damaged" in r.json()["detail"]
    assert raw_row() == before
    assert client.get(API).json()[0]["parts"][0]["rev"] == 1
    assert client.delete(f"{API}/100/cues", params={"rev": 1}).json()["rev"] == 2
    assert _get(client)["cues"]["source"] == "rekordbox"


def test_failed_write_is_not_reported_as_saved(
    live: RekordboxDB, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    cues = _get(client)["cues"]
    real = schema.put_row

    def fail(*args: Any) -> None:
        real(*args)
        raise sqlite3.OperationalError("disk is full")

    monkeypatch.setattr(schema, "put_row", fail)
    r = _put(client, cues, _renamed(cues))
    assert (r.status_code, "disk is full" in r.json()["detail"]) == (500, True)
    assert _get(client)["cues"] == cues


def test_store_of_a_newer_version_is_refused_untouched(
    live: RekordboxDB, client: TestClient, store: Path
) -> None:
    store.parent.mkdir()
    con = sqlite3.connect(store)
    con.execute("CREATE TABLE store_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    con.execute("INSERT INTO store_meta VALUES ('schema_version', '99')")
    con.commit()
    con.close()
    before = store.read_bytes()
    r = client.get(f"{API}/100")
    assert (r.status_code, "version 99" in r.json()["detail"]) == (500, True)
    assert store.read_bytes() == before


def test_library_key_is_absolute(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    key = schema.library_key("xml", "rekordbox.xml")
    assert key == schema.library_key("xml", tmp_path / "sub" / ".." / "rekordbox.xml")
    assert key != schema.library_key("live", tmp_path / "rekordbox.xml")


# ----------------------------------------------------------------------------------- auth


def test_put_and_delete_need_a_token(live: RekordboxDB, client: TestClient) -> None:
    cues = _get(client)["cues"]
    client.headers.pop("Authorization")
    assert _put(client, cues, _renamed(cues)).status_code == 401
    assert _put_grid(client, cues, []).status_code == 401
    assert client.delete(f"{API}/100/cues", params={"rev": 0}).status_code == 401
    assert client.get(API).json() == []


# Older than this test and without a write: a liveness ping and a dry run.
KNOWN_OPEN = {("POST", "/api/system/heartbeat"), ("POST", "/api/artists/merge/preview")}


def test_every_mutating_route_of_the_app_needs_a_session() -> None:
    """New routes too: a POST/PUT/PATCH/DELETE without ``require_session`` fails here."""
    from app import main

    def guarded(dependant: Any) -> bool:
        return any(d.call is require_session or guarded(d) for d in dependant.dependencies)

    unguarded = {
        (method, route.path)
        for route in main.app.routes
        if isinstance(route, APIRoute) and not guarded(route.dependant)
        for method in route.methods & {"POST", "PUT", "PATCH", "DELETE"}
    }
    assert unguarded == KNOWN_OPEN
    assert {r.path for r in main.app.routes if r.path.startswith(API)} == {
        API,
        f"{API}/{{tid}}",
        f"{API}/{{tid}}/cues",
        f"{API}/{{tid}}/grid",
        f"{API}/{{tid}}/{{part}}",
    }
