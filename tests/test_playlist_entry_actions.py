"""Remove and move act on one entry of a playlist that holds a track several times.

Both calls used to look for the first entry of the track id, so the X on the second of two
equal rows took the first one out, and a removal that removed nothing answered success.
With ``index`` / ``from_index`` (position in GET /api/playlist/{pid}/tracks) the clicked
entry is meant, and a position that holds another track by now changes nothing.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

# app.database -> app.live_database -> rbox (not installed on Linux CI).
pytest.importorskip("rbox", reason="pyrekordbox not installed on this platform")

from app import main
from app.database import RekordboxDB
from app.live_database import LiveRekordboxDB, PlaylistEntryChanged, playlist_entry_place
from tests.test_live_playlist_b11 import _FakeRbox, live, rb
from tests.test_xml_library_roundtrip import _ids, _keys, _library, _open, _pid, _saved, _track

_CHANGED = "The playlist has changed. Reload it and try again."
_MISSING = "This track is not in the playlist."


def _fill(rb: _FakeRbox, live: LiveRekordboxDB, *cids: str) -> list[str]:
    """Put ``cids`` into playlist B; returns the row ids, which tell equal tracks apart."""
    rows = [rb.create_playlist_song("B", cid).id for cid in cids]
    live._refresh_playlist_tracks("B")
    return rows


def _rows(rb: _FakeRbox) -> list[str]:
    return [s.id for s in rb.get_playlist_songs("B")]


def _shown(live: LiveRekordboxDB) -> list[str]:
    return [t["ID"] for t in live.get_playlist_tracks("B")]


# --- live -------------------------------------------------------------------------------


@pytest.mark.parametrize("index", [0, 2, 4], ids=["first row", "middle", "last row"])
def test_live_removes_the_named_entry_of_three(
    rb: _FakeRbox,
    live: LiveRekordboxDB,
    index: int,
) -> None:
    rows = _fill(rb, live, "t1", "t2", "t1", "t3", "t1")

    assert live.remove_track_from_playlist("B", "t1", index=index)

    assert _rows(rb) == rows[:index] + rows[index + 1 :]
    assert _shown(live) == [s.content_id for s in rb.get_playlist_songs("B")]


def test_live_removes_the_only_entry(rb: _FakeRbox, live: LiveRekordboxDB) -> None:
    _fill(rb, live, "t1")
    assert live.remove_track_from_playlist("B", "t1", index=0)
    assert (_rows(rb), _shown(live)) == ([], [])


@pytest.mark.parametrize("index", range(5))
@pytest.mark.parametrize("target", [-3, 0, 1, 2, 3, 4, 99])
def test_live_moves_the_named_entry(
    rb: _FakeRbox,
    live: LiveRekordboxDB,
    index: int,
    target: int,
) -> None:
    cids = ["t1", "t2", "t1", "t3", "t1"]
    rows = _fill(rb, live, *cids)

    assert live.reorder_playlist_track("B", cids[index], target, from_index=index)

    expected = rows[:index] + rows[index + 1 :]
    expected.insert(max(0, min(target, 4)), rows[index])
    assert _rows(rb) == expected


def test_live_counts_without_entries_whose_track_is_gone(
    rb: _FakeRbox,
    live: LiveRekordboxDB,
) -> None:
    """The list the caller sees leaves "gone" out; positions count what is listed."""
    a, gone, b, c, d = _fill(rb, live, "t1", "gone", "t2", "t1", "t3")
    assert _shown(live) == ["t1", "t2", "t1", "t3"]

    assert live.reorder_playlist_track("B", "t1", 1, from_index=2)
    assert _shown(live) == ["t1", "t1", "t2", "t3"]
    assert _rows(rb) == [a, gone, c, b, d]

    assert live.remove_track_from_playlist("B", "t1", index=1)
    assert _rows(rb) == [a, gone, b, d]


@pytest.mark.parametrize("index", [-1, 1, 3, 99])
def test_live_other_track_at_the_position_changes_nothing(
    rb: _FakeRbox,
    live: LiveRekordboxDB,
    index: int,
) -> None:
    rows = _fill(rb, live, "t1", "t2", "t1")
    with pytest.raises(PlaylistEntryChanged):
        live.remove_track_from_playlist("B", "t1", index=index)
    with pytest.raises(PlaylistEntryChanged):
        live.reorder_playlist_track("B", "t1", 0, from_index=index)
    assert _rows(rb) == rows


def test_live_refusal_refreshes_a_stale_list(
    rb: _FakeRbox,
    live: LiveRekordboxDB,
) -> None:
    """The caller reloads after a refusal; the list it gets then must be the current one."""
    rows = _fill(rb, live, "t1", "t2", "t1")
    rb.delete_playlist_song(rows[0])  # behind the cache's back
    with pytest.raises(PlaylistEntryChanged):
        live.remove_track_from_playlist("B", "t1", index=2)
    assert _shown(live) == ["t2", "t1"]


def test_live_folder_and_intelligent_list_have_no_entries(
    rb: _FakeRbox,
    live: LiveRekordboxDB,
) -> None:
    rb.create_playlist_song("P", "t1")  # the only track folder G lists
    live._refresh_playlist_tracks("P")
    rows = _fill(rb, live, "t1")
    next(p for p in live.playlists if p["ID"] == "B")["Type"] = "4"
    for pid in ("G", "B"):
        with pytest.raises(PlaylistEntryChanged):
            live.remove_track_from_playlist(pid, "t1", index=0)
    assert _rows(rb) == rows


def test_live_without_a_position_takes_the_first(
    rb: _FakeRbox,
    live: LiveRekordboxDB,
) -> None:
    a, b, c = _fill(rb, live, "t1", "t2", "t1")
    assert live.reorder_playlist_track("B", "t1", 1)
    assert _rows(rb) == [b, a, c]
    assert live.remove_track_from_playlist("B", "t1")
    assert _rows(rb) == [b, c]
    assert live.remove_track_from_playlist("B", "t4") is False


def test_entry_place_with_hidden_entries_between() -> None:
    shown = [0, 2, 5]  # places 1, 3 and 4 are not listed
    assert playlist_entry_place(shown, 2, 0) == (5, 0)
    assert playlist_entry_place(shown, 2, 1) == (5, 2)
    assert playlist_entry_place(shown, 0, 1) == (0, 4)  # right before the entry at 5
    assert playlist_entry_place(shown, 0, 9) == (0, 5)  # right after it
    assert playlist_entry_place(shown, 1, 1) == (2, 2)


# --- XML --------------------------------------------------------------------------------


def _xml(tmp_path: Path, *keys: str) -> Path:
    tracks = "".join(_track(k, f"file://localhost/C:/M/{k}.mp3") for k in ("1", "2", "3"))
    tracks += _track("9", "spotify:track:9")
    entries = "".join(f'<TRACK Key="{k}"/>' for k in keys)
    return _library(
        tmp_path,
        tracks,
        f'<NODE Name="Set" Type="1" KeyType="0" Entries="{len(keys)}">{entries}</NODE>',
    )


@pytest.mark.parametrize(
    ("index", "left"), [(0, "2131"), (2, "1231"), (4, "1213")], ids=["first", "middle", "last"]
)
def test_xml_removes_the_named_entry_of_three(tmp_path: Path, index: int, left: str) -> None:
    db = _open(_xml(tmp_path, "1", "2", "1", "3", "1"))
    assert db.remove_track_from_playlist(_pid(db, "Set"), "1", index=index)
    assert _ids(db, "Set") == list(left)
    assert _keys(_saved(db), "Set") == list(left)


@pytest.mark.parametrize(
    ("target", "order"), [(0, "11231"), (3, "12311"), (99, "12311"), (-5, "11231"), (1, "11231")]
)
def test_xml_moves_the_named_entry(tmp_path: Path, target: int, order: str) -> None:
    db = _open(_xml(tmp_path, "1", "2", "1", "3", "1"))
    assert db.reorder_playlist_track(_pid(db, "Set"), "1", target, from_index=2)
    assert _keys(_saved(db), "Set") == list(order)


@pytest.mark.parametrize("index", [-1, 1, 3, 99])
def test_xml_other_track_at_the_position_changes_nothing(tmp_path: Path, index: int) -> None:
    path = _xml(tmp_path, "1", "2", "1")
    db, before = _open(path), path.read_bytes()
    with pytest.raises(PlaylistEntryChanged):
        db.remove_track_from_playlist(_pid(db, "Set"), "1", index=index)
    with pytest.raises(PlaylistEntryChanged):
        db.reorder_playlist_track(_pid(db, "Set"), "1", 0, from_index=index)
    assert _ids(db, "Set") == ["1", "2", "1"]
    assert path.read_bytes() == before


def test_xml_without_a_position_takes_the_first(tmp_path: Path) -> None:
    db = _open(_xml(tmp_path, "1", "2", "1"))
    pid = _pid(db, "Set")
    assert db.reorder_playlist_track(pid, "1", 1)
    assert _ids(db, "Set") == ["2", "1", "1"]
    assert db.remove_track_from_playlist(pid, "1")
    assert _ids(db, "Set") == ["2", "1"]
    assert db.remove_track_from_playlist(pid, "3") is False
    assert db.reorder_playlist_track(pid, "3", 0) is False


# --- facade and routes -----------------------------------------------------------------

Post = Callable[..., httpx.Response]


@pytest.fixture
def post(auth_token: dict[str, str]) -> Post:
    def _post(action: str, **body: Any) -> httpx.Response:
        async def _call() -> httpx.Response:
            transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
                return await ac.post(f"/api/playlists/{action}", json=body, headers=auth_token)

        return asyncio.run(_call())

    return _post


@pytest.fixture
def facade(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RekordboxDB:
    """XML library behind the routes; "Set" = 1, 9 (streaming), 2, 1, 3."""
    db = RekordboxDB()
    db.mode = "xml"
    assert db.load_library(str(_xml(tmp_path, "1", "9", "2", "1", "3")))
    monkeypatch.setattr(db, "_get_hide_streaming_setting", lambda: False)
    monkeypatch.setattr(main, "db", db)
    return db


def _set(db: RekordboxDB) -> list[str]:
    return _ids(db.xml_db, "Set")


def test_routes_act_on_the_named_entry(facade: RekordboxDB, post: Post) -> None:
    pid = _pid(facade.xml_db, "Set")
    r = post("reorder", pid=pid, track_id="1", target_index=4, from_index=3)
    assert (r.status_code, _set(facade)) == (200, ["1", "9", "2", "3", "1"]), r.text
    r = post("remove-track", pid=pid, track_id="1", index=4)
    assert (r.status_code, _set(facade)) == (200, ["1", "9", "2", "3"]), r.text


def test_routes_count_what_the_list_shows_while_streaming_is_hidden(
    facade: RekordboxDB, post: Post, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(facade, "_get_hide_streaming_setting", lambda: True)
    pid = _pid(facade.xml_db, "Set")
    assert [t["id"] for t in facade.get_playlist_tracks(pid)] == ["1", "2", "1", "3"]

    r = post("reorder", pid=pid, track_id="1", target_index=1, from_index=2)
    assert (r.status_code, _set(facade)) == (200, ["1", "9", "1", "2", "3"]), r.text
    r = post("remove-track", pid=pid, track_id="1", index=1)
    assert (r.status_code, _set(facade)) == (200, ["1", "9", "2", "3"]), r.text
    r = post("remove-track", pid=pid, track_id="3", index=3)  # its place in the full list
    assert (r.status_code, _set(facade)) == (409, ["1", "9", "2", "3"]), r.text


@pytest.mark.parametrize("index", [-1, 2, 5])
def test_routes_refuse_a_changed_playlist(facade: RekordboxDB, post: Post, index: int) -> None:
    pid = _pid(facade.xml_db, "Set")
    for r in (
        post("remove-track", pid=pid, track_id="1", index=index),
        post("reorder", pid=pid, track_id="1", target_index=0, from_index=index),
    ):
        assert (r.status_code, r.json()["detail"]) == (409, _CHANGED)
    assert _set(facade) == ["1", "9", "2", "1", "3"]


def test_routes_without_a_position(facade: RekordboxDB, post: Post) -> None:
    pid = _pid(facade.xml_db, "Set")
    assert post("reorder", pid=pid, track_id="1", target_index=2).status_code == 200
    assert _set(facade) == ["9", "2", "1", "1", "3"]
    assert post("remove-track", pid=pid, track_id="3").status_code == 200
    for r in (
        post("remove-track", pid=pid, track_id="3"),
        post("reorder", pid=pid, track_id="3", target_index=0),
    ):
        assert (r.status_code, r.json()["detail"]) == (404, _MISSING)
    assert _set(facade) == ["9", "2", "1", "1"]


def test_route_says_500_when_the_write_failed(
    facade: RekordboxDB, post: Post, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = _pid(facade.xml_db, "Set")
    monkeypatch.setattr(facade.xml_db, "remove_track_from_playlist", lambda *_a, **_k: False)
    monkeypatch.setattr(facade.xml_db, "reorder_playlist_track", lambda *_a, **_k: False)
    assert post("remove-track", pid=pid, track_id="1", index=0).status_code == 500
    assert post("reorder", pid=pid, track_id="1", target_index=2, from_index=0).status_code == 500
