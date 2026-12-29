"""``POST /api/playlists/create`` with ``track_ids``: what "Duplizieren" relies on.

``frontend/src/utils/playlistCopy.js`` sends the whole list in one call and then compares
``GET /api/playlist/{id}/tracks`` with the original. Live mode keeps order and doubles. The
XML library holds a track once per list, so the copy of a list with doubles is shorter there:
the answer has to show that, the frontend tells the user.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app import main
from app.database import RekordboxDB
from app.live_database import LiveRekordboxDB


class _FakeRbox:
    """The rbox 0.1.7 calls behind create + add; an unknown track is refused."""

    def __init__(self, known: set[str]) -> None:
        self.known = known
        self.nodes: list[SimpleNamespace] = []
        self.songs: dict[str, list[SimpleNamespace]] = {}

    def _node(self, name: str, parent: str | None, attribute: int) -> SimpleNamespace:
        pid = str(100 + len(self.nodes))
        seq = sum(1 for n in self.nodes if n.parent_id == (parent or "root")) + 1
        node = SimpleNamespace(
            id=pid, name=name, parent_id=parent or "root", seq=seq, attribute=attribute
        )
        self.nodes.append(node)
        self.songs[pid] = []
        return node

    def create_playlist(self, name: str, parent: str | None) -> SimpleNamespace:
        return self._node(name, parent, 0)

    def create_playlist_folder(self, name: str, parent: str | None) -> SimpleNamespace:
        return self._node(name, parent, 1)

    def create_playlist_song(self, pid: str, cid: str) -> None:
        if cid not in self.known:
            raise RuntimeError(f"no content {cid}")
        self.songs[pid].append(SimpleNamespace(content_id=cid))

    def get_playlist_songs(self, pid: str) -> list[SimpleNamespace]:
        return list(self.songs[pid])


def _track(tid: str) -> dict[str, Any]:
    return {"id": tid, "TrackID": tid, "Title": f"T{tid}", "path": f"/lib/{tid}.mp3"}


@pytest.fixture
def live(monkeypatch: pytest.MonkeyPatch) -> _FakeRbox:
    handle = _FakeRbox({"1", "2", "3"})
    monkeypatch.setattr(LiveRekordboxDB, "db", property(lambda self: handle))
    db = RekordboxDB()
    db.mode = "live"
    db.live_db = LiveRekordboxDB("does-not-exist.db")
    db.live_db.tracks = {t: _track(t) for t in ("1", "2", "3")}
    db.loaded = True
    monkeypatch.setattr(main, "db", db)
    monkeypatch.setattr(main, "_is_rekordbox_running", lambda: False)
    return handle


@pytest.fixture
def xml(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> RekordboxDB:
    lib = tmp_path / "lib.xml"
    rows = "".join(
        f'<TRACK TrackID="{t}" Name="T{t}" Artist="A" Location="file://localhost/lib/{t}.mp3"/>'
        for t in (1, 2, 3)
    )
    lib.write_text(
        '<?xml version="1.0" encoding="UTF-8"?><DJ_PLAYLISTS Version="1.0.0">'
        f'<COLLECTION Entries="3">{rows}</COLLECTION>'
        '<PLAYLISTS><NODE Type="0" Name="ROOT" Count="0"/></PLAYLISTS></DJ_PLAYLISTS>',
        encoding="utf-8",
    )
    db = RekordboxDB()
    db.mode = "xml"
    assert db.xml_db.load_xml(str(lib))
    db.loaded = True
    monkeypatch.setattr(main, "db", db)
    return db


def _call(method: str, url: str, headers: dict[str, str], body: Any = None) -> Any:
    async def _go() -> httpx.Response:
        transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            return await ac.request(method, url, json=body, headers=headers)

    r = asyncio.run(_go())
    assert r.status_code == 200, r.text
    return r.json()


def _create(headers: dict[str, str], ids: list[str], **over: Any) -> str:
    body = {"name": "Set (Kopie)", "parent_id": "ROOT", "type": "1", "track_ids": ids, **over}
    answer = _call("POST", "/api/playlists/create", headers, body)
    assert answer["status"] == "success"
    return answer["id"]


def _ids(headers: dict[str, str], pid: str) -> list[str]:
    return [str(t["id"]) for t in _call("GET", f"/api/playlist/{pid}/tracks", headers)]


def test_live_keeps_order_and_doubles(live: _FakeRbox, auth_token: dict[str, str]) -> None:
    wanted = ["3", "1", "3", "2", "1"]
    pid = _create(auth_token, wanted)
    assert [s.content_id for s in live.songs[pid]] == wanted
    assert _ids(auth_token, pid) == wanted


def test_live_refused_track_is_missing_in_the_read_back(
    live: _FakeRbox, auth_token: dict[str, str]
) -> None:
    # The create answer says "success" all the same: only the comparison finds it.
    pid = _create(auth_token, ["1", "gone", "2"])
    assert _ids(auth_token, pid) == ["1", "2"]


def test_live_list_inside_a_new_folder(live: _FakeRbox, auth_token: dict[str, str]) -> None:
    folder = _create(auth_token, [], name="F (Kopie)", type="0")
    names = ["B", "A", "C"]
    for name in names:
        _create(auth_token, ["2", "2"], name=name, parent_id=folder)

    node = _call("GET", "/api/playlists/tree", auth_token)[0]
    assert (node["ID"], node["Type"]) == (folder, "0")
    assert [c["Name"] for c in node["Children"]] == names
    assert all(_ids(auth_token, c["ID"]) == ["2", "2"] for c in node["Children"])


def test_xml_keeps_order(xml: RekordboxDB, auth_token: dict[str, str]) -> None:
    assert _ids(auth_token, _create(auth_token, ["3", "1", "2"])) == ["3", "1", "2"]


def test_xml_double_shows_as_a_shorter_list(xml: RekordboxDB, auth_token: dict[str, str]) -> None:
    assert _ids(auth_token, _create(auth_token, ["3", "1", "3"])) == ["3", "1"]
