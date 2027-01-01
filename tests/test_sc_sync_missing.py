"""SoundCloud sync: which tracks are missing, all likes, and the true reason of a failed fetch.

- ``sync_playlist`` returned counts only; the titles of the missing tracks were thrown away.
- Likes beyond 500 were left out of sync, sync-all and the match preview without a word.
- A failed fetch (429, network) was read as an empty playlist: sync said "No live tracks
  found", and a merge took it for "nothing to lose" and deleted the originals.
- A merge with ``delete_originals`` checked only what SoundCloud returned: a track that
  stood only in the local list went with it. An unreadable list of playlists was "none".
  In XML mode a playlist entry whose track is not in the library went with it too.
- A playlist that 404s (deleted, private) was read as an expired login and ended sync-all.

SoundCloud is faked at ``requests.get``, so the real client, engine and routes run.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree as ET

import httpx
import pytest
import requests

from app import main, soundcloud_api
from app.database import RekordboxDB, RekordboxXMLDB
from app.soundcloud_api import (
    AuthExpiredError,
    PlaylistFetchError,
    SoundCloudPlaylistAPI,
    SoundCloudSyncEngine,
)

API = "https://api.soundcloud.com"
MERGE_BODY = {"playlist_ids": [1, 2], "merged_name": "both", "delete_originals": True}
PLAYLISTS_PATH = "/users/soundcloud:users:7/playlists"
UNREADABLE = "SoundCloud sent an unreadable answer."
LIKES_PATH = "/users/soundcloud:users:7/likes/tracks"
_REAL_SLEEP = time.sleep  # the `sc` fixture takes it away


def _sc_track(n: int, title: str | None = None) -> dict[str, Any]:
    """`title` names a track of the library; without one its length alone rules a match out."""
    return {
        "id": n,
        "title": title or f"Nowhere {n}",
        "user": {"username": f"Artist {n}"},
        "duration": 300_000 if title else 90_000,
        "permalink_url": f"https://soundcloud.com/a/{n}",
    }


class _Response:
    def __init__(self, data: Any, status: int = 200) -> None:
        self._data = data
        self.status_code = status
        self.text = str(data)
        self.headers: dict[str, str] = {}

    def json(self) -> Any:
        return self._data


class _FakeSoundCloud:
    """Answers per path. A playlist's value is its tracks, a status code or an exception."""

    def __init__(self) -> None:
        self.playlists: dict[int, Any] = {}
        self.titles: dict[int, str] = {}  # "pl<id>" where none is set
        self.listing: list[Any] | None = None  # raw page bodies of the list of playlists
        self.likes: list[dict[str, Any]] = []
        self.likes_status = 200
        self.likes_pages: list[Any] | None = None  # raw page bodies instead of `likes`
        self.calls: list[str] = []

    def row(self, i: int) -> dict[str, Any]:
        return {"id": i, "title": self.titles.get(i, f"pl{i}"), "tracks": []}

    def cut_after(self, *ids: int) -> None:
        """The list of playlists: these on the first page, the second one is unreadable."""
        more = f"{API}{PLAYLISTS_PATH}?cursor=1"
        first = {"collection": [self.row(i) for i in ids], "next_href": more}
        self.listing = [first, {"collection": None}]

    def get(self, url: str, params: dict | None = None, **_kw: Any) -> _Response:
        parts = urlsplit(url)
        self.calls.append(parts.path)
        if parts.path == "/me":
            return _Response({"id": 7, "username": "dj"})
        if parts.path == PLAYLISTS_PATH:
            if self.listing is not None:
                page = int(parse_qs(parts.query).get("cursor", ["0"])[0])
                return _Response(self.listing[page])
            return _Response([self.row(i) for i in self.playlists])
        if parts.path == LIKES_PATH:
            if self.likes_status != 200:
                return _Response({}, self.likes_status)
            start = int(parse_qs(parts.query).get("cursor", ["0"])[0])
            if self.likes_pages is not None:
                return _Response(self.likes_pages[start])
            end = start + 200
            more = f"{API}{LIKES_PATH}?cursor={end}" if end < len(self.likes) else None
            return _Response({"collection": self.likes[start:end], "next_href": more})
        answer = self.playlists[int(parts.path.rsplit("/", 1)[1])]
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, int):
            return _Response({}, answer)
        return _Response({"tracks": answer} if isinstance(answer, list) else answer)


class _FakeDb:
    mode = "live"

    def __init__(self) -> None:
        self.tracks = {
            "10": {"Title": "Known One", "Artist": "Artist 1", "TotalTime": 300},
            "20": {"Title": "Known Two", "Artist": "Artist 2", "TotalTime": 300},
            "30": {"Title": "Only Here", "Artist": "Artist 3", "TotalTime": 300},
        }
        self.playlists: list[dict[str, Any]] = []
        self.members: dict[str, list[str]] = {}
        self._next_id = 99
        self.loads = 0
        self.active_db = self

    def library_mark(self) -> tuple[str, int]:
        return self.mode, self.loads

    def create_playlist(self, name: str, parent_id: str = "ROOT") -> dict[str, Any]:
        self._next_id += 1
        node = {"ID": str(self._next_id), "Name": name, "ParentID": parent_id}
        self.playlists.append(node)
        self.members[node["ID"]] = []
        return node

    def get_playlist_tracks(self, pid: str) -> list[dict[str, Any]]:
        return [{"ID": t} for t in self.members[str(pid)]]

    def add_track_to_playlist(self, pid: str, tid: str) -> bool:
        self.members[str(pid)].append(str(tid))
        return True

    def delete_playlist(self, pid: str) -> bool:
        self.playlists = [p for p in self.playlists if p["ID"] != str(pid)]
        return self.members.pop(str(pid), None) is not None

    def by_name(self) -> dict[str, list[str]]:
        return {p["Name"]: self.members[p["ID"]] for p in self.playlists}

    def pid(self, name: str) -> str:
        return next(p["ID"] for p in self.playlists if p["Name"] == name)


class _HidingFacade:
    """``RekordboxDB`` with "hide streaming": it filters, ``active_db`` does not."""

    def __init__(self, backend: _FakeDb, hidden: str) -> None:
        self.active_db = backend
        self._hidden = hidden

    def __getattr__(self, name: str) -> Any:
        return getattr(self.active_db, name)

    def get_playlist_tracks(self, pid: str) -> list[dict[str, Any]]:
        return [t for t in self.active_db.get_playlist_tracks(pid) if t["ID"] != self._hidden]


@pytest.fixture
def sc(monkeypatch: pytest.MonkeyPatch) -> _FakeSoundCloud:
    fake = _FakeSoundCloud()
    monkeypatch.setattr(soundcloud_api.requests, "get", fake.get)
    monkeypatch.setattr(soundcloud_api.time, "sleep", lambda _s: None)
    return fake


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> _FakeDb:
    fake = _FakeDb()
    monkeypatch.setattr(main, "db", fake)
    monkeypatch.setattr(main, "_is_rekordbox_running", lambda: False)
    monkeypatch.setattr(main, "_sc_access_token", lambda: "tok")
    return fake


@pytest.fixture
def post(auth_token: dict[str, str]) -> Callable[..., httpx.Response]:
    def _post(url: str, body: dict | None = None) -> httpx.Response:
        async def _go() -> httpx.Response:
            transport = httpx.ASGITransport(app=main.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://t") as ac:
                return await ac.post(f"/api/soundcloud/{url}", json=body, headers=auth_token)

        return asyncio.run(_go())

    return _post


@pytest.fixture
def get(auth_token: dict[str, str]) -> Callable[..., httpx.Response]:
    def _get(url: str) -> httpx.Response:
        async def _go() -> httpx.Response:
            transport = httpx.ASGITransport(app=main.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://t") as ac:
                return await ac.get(f"/api/soundcloud/{url}", headers=auth_token)

        return asyncio.run(_go())

    return _get


class TestMissingList:
    def test_names_every_missing_track_in_sc_order(self, sc, db) -> None:
        no_link = {**_sc_track(5), "permalink_url": None}
        sc.playlists[1] = [_sc_track(9), _sc_track(1, "Known One"), _sc_track(3), no_link]

        res = SoundCloudSyncEngine(db).sync_playlist({"id": 1, "title": "pl1"}, "tok")

        assert res["missing"] == [
            {"title": "Nowhere 9", "artist": "Artist 9", "url": "https://soundcloud.com/a/9"},
            {"title": "Nowhere 3", "artist": "Artist 3", "url": "https://soundcloud.com/a/3"},
            {"title": "Nowhere 5", "artist": "Artist 5", "url": ""},
        ]
        assert (res["unmatched"], res["matched"], res["added"]) == (3, 1, 1)
        assert res["errors"] == []

    def test_is_there_when_nothing_matches(self, sc, db) -> None:
        sc.playlists[1] = [_sc_track(9)]
        res = SoundCloudSyncEngine(db).sync_playlist({"id": 1, "title": "pl1"}, "tok")
        assert [m["title"] for m in res["missing"]] == ["Nowhere 9"]
        assert db.playlists == []


class TestLikes:
    @pytest.fixture(autouse=True)
    def many_likes(self, sc) -> None:
        # The last one is in the library: only a full load finds it.
        sc.likes = [_sc_track(n) for n in range(1000, 1649)] + [_sc_track(2, "Known Two")]

    def test_view_keeps_its_cap_and_says_so(self, sc) -> None:
        likes = SoundCloudPlaylistAPI.get_likes("tok")
        assert (likes["track_count"], likes["truncated"]) == (500, True)

    def test_exactly_at_the_cap_is_not_truncated(self, sc) -> None:
        sc.likes = sc.likes[:500]
        likes = SoundCloudPlaylistAPI.get_likes("tok")
        assert (likes["track_count"], likes["truncated"]) == (500, False)

    @pytest.mark.parametrize(
        ("url", "body"), [("sync", {"playlist_ids": [], "include_likes": True}), ("sync-all", None)]
    )
    def test_sync_loads_all_of_them(self, sc, db, post, url, body) -> None:
        (res,) = post(url, body).json()["results"]
        assert (res["matched"], res["unmatched"], len(res["missing"])) == (1, 649, 649)
        assert res["errors"] == []
        assert db.by_name() == {"SC_❤️ Liked Tracks": ["20"]}

    def test_preview_loads_all_of_them(self, sc, db, post) -> None:
        d = post("preview-matches", {"playlist_id": 0, "is_likes": True}).json()
        assert (d["total"], d["matched"], d["truncated"]) == (650, 1, False)

    def test_preview_names_the_page_limit(self, sc, db, post, monkeypatch) -> None:
        monkeypatch.setattr(soundcloud_api, "SC_MAX_PAGES", 2)
        d = post("preview-matches", {"playlist_id": 0, "is_likes": True}).json()
        assert (d["total"], d["unmatched"], d["truncated"]) == (400, 400, True)

    def test_the_page_limit_is_named(self, sc, db, monkeypatch) -> None:
        monkeypatch.setattr(soundcloud_api, "SC_MAX_PAGES", 2)
        res = SoundCloudSyncEngine(db).sync_playlist(soundcloud_api.SC_LIKES_PLAYLIST, "tok")
        assert res["unmatched"] == 400
        assert res["errors"] == [
            "Only the first 400 tracks were loaded, there are more on SoundCloud."
        ]

    def test_shared_likes_entry_stays_unchanged(self, sc, db) -> None:
        before = dict(soundcloud_api.SC_LIKES_PLAYLIST)
        SoundCloudPlaylistAPI.get_likes("tok")
        SoundCloudSyncEngine(db).sync_playlist(soundcloud_api.SC_LIKES_PLAYLIST, "tok")
        assert before == soundcloud_api.SC_LIKES_PLAYLIST

    @pytest.mark.parametrize("cut", [True, False])
    def test_download_keeps_the_cap_and_says_so(
        self, sc, db, post, monkeypatch, tmp_path, cut
    ) -> None:
        class _Gate:
            def download_track(self, **kw: Any) -> str:
                return kw["sc_track_id"]

            def get_task_status(self, _tid: str) -> None:
                return None

        if not cut:
            sc.likes = sc.likes[:3]
        monkeypatch.setattr(main, "MUSIC_DIR", tmp_path)
        monkeypatch.setattr(main, "sc_downloader", _Gate())
        d = post("download-playlist", {"playlist_id": 0, "is_likes": True}).json()
        assert d["queued"] == (500 if cut else 3)
        assert ("Only the first 500 likes" in d["message"]) is cut


class TestFailedFetch:
    @pytest.mark.parametrize(
        ("answer", "reason", "status"),
        [
            (429, "rate limit", 429),
            (404, "Not found on SoundCloud", 404),
            (503, "HTTP 503", 502),
            (requests.ConnectionError("secret-host refused"), "No connection", 502),
            (requests.ReadTimeout("slow"), "did not answer in time", 502),
            ({"tracks": None}, "unreadable", 502),
        ],
    )
    def test_client_raises_the_true_reason(self, sc, answer, reason, status) -> None:
        sc.playlists[1] = answer
        with pytest.raises(PlaylistFetchError, match=reason) as err:
            SoundCloudPlaylistAPI.get_full_playlist_tracks(1, "tok")
        assert err.value.status_code == status
        assert "secret-host" not in str(err.value)

    def test_an_empty_playlist_is_no_failure(self, sc) -> None:
        sc.playlists[1] = []
        assert SoundCloudPlaylistAPI.get_full_playlist_tracks(1, "tok") == []

    def test_expired_login_stays_one(self, sc) -> None:
        sc.playlists[1] = 401
        with pytest.raises(AuthExpiredError):
            SoundCloudPlaylistAPI.get_full_playlist_tracks(1, "tok")

    @pytest.mark.parametrize(("answer", "reason"), [(429, "rate limit"), (404, "Not found")])
    def test_one_failing_playlist_does_not_end_sync_all(self, sc, db, post, answer, reason) -> None:
        sc.playlists = {1: [_sc_track(1, "Known One")], 2: answer, 3: [_sc_track(2, "Known Two")]}
        sc.likes = [_sc_track(2, "Known Two")]
        r = post("sync-all")
        assert r.status_code == 200, r.text
        one, two, three, likes = r.json()["results"]
        assert (one["added"], two["added"], three["added"], likes["added"]) == (1, 0, 1, 1)
        assert reason in two["errors"][0]
        assert "No live tracks" not in two["errors"][0]
        assert r.json()["message"].endswith("3 tracks added, 1 with errors")
        assert set(db.by_name()) == {"SC_pl1", "SC_pl3", "SC_❤️ Liked Tracks"}

    def test_failing_likes_do_not_end_sync_all(self, sc, db, post) -> None:
        sc.playlists[1] = [_sc_track(1, "Known One")]
        sc.likes_status = 429
        one, likes = post("sync-all").json()["results"]
        assert one["added"] == 1
        assert "rate limit" in likes["errors"][0]

    @pytest.mark.parametrize(
        ("url", "body"),
        [
            ("sync", {"playlist_ids": [1]}),
            ("sync-all", None),
            ("preview-matches", {"playlist_id": 1}),
            ("merge", {"playlist_ids": [1], "merged_name": "m"}),
            ("download-playlist", {"playlist_id": 1}),
        ],
    )
    def test_expired_login_is_401(self, sc, db, post, monkeypatch, tmp_path, url, body) -> None:
        monkeypatch.setattr(main, "MUSIC_DIR", tmp_path)
        sc.playlists[1] = 401
        r = post(url, body)
        assert (r.status_code, r.json()["detail"]) == (401, "auth_expired")

    @pytest.mark.parametrize(
        ("url", "body"),
        [("preview-matches", {"playlist_id": 1}), ("download-playlist", {"playlist_id": 1})],
    )
    def test_preview_and_download_name_the_reason(
        self, sc, db, post, monkeypatch, tmp_path, url, body
    ) -> None:
        monkeypatch.setattr(main, "MUSIC_DIR", tmp_path)
        sc.playlists[1] = 429
        r = post(url, body)
        assert r.status_code == 429
        assert "rate limit" in r.json()["detail"]


class TestUnreadableAnswer:
    @pytest.mark.parametrize("body", [{"collection": None}, {"collection": "x"}, {}, None])
    def test_likes_are_not_called_empty(self, sc, db, post, body) -> None:
        sc.playlists[1] = [_sc_track(1, "Known One")]
        sc.likes_pages = [body]
        pl, likes = post("sync-all").json()["results"]
        assert (pl["matched"], pl["errors"]) == (1, [])
        assert likes["errors"] == [
            "Could not load the tracks: SoundCloud sent an unreadable answer."
        ]
        assert post("preview-matches", {"playlist_id": 0, "is_likes": True}).status_code == 502

    def test_a_later_likes_page_cuts_the_list_with_a_note(self, sc, db, post) -> None:
        first = {
            "collection": [_sc_track(1, "Known One"), _sc_track(9)],
            "next_href": f"{API}{LIKES_PATH}?cursor=1",
        }
        sc.likes_pages = [first, {"collection": None}]
        (res,) = post("sync", {"playlist_ids": [], "include_likes": True}).json()["results"]
        assert (res["matched"], res["unmatched"]) == (1, 1)
        assert res["errors"] == [
            "Only the first 2 tracks were loaded, there are more on SoundCloud."
        ]

    def test_no_likes_at_all_stay_a_readable_empty_list(self, sc, db) -> None:
        res = SoundCloudSyncEngine(db).sync_playlist(soundcloud_api.SC_LIKES_PLAYLIST, "tok")
        assert res["errors"] == ["No live tracks found in playlist (all may have been deleted)."]

    def test_a_playlist_that_is_not_json_does_not_end_sync_all(
        self, sc, db, post, monkeypatch
    ) -> None:
        def _get(url: str, **kw: Any) -> _Response:
            resp = sc.get(url, **kw)
            if url.endswith("/playlists/1"):

                def _no_json() -> Any:
                    raise requests.exceptions.JSONDecodeError("no json", "<html>", 0)

                resp.json = _no_json
            return resp

        monkeypatch.setattr(soundcloud_api.requests, "get", _get)
        sc.playlists = {1: [], 2: [_sc_track(2, "Known Two")]}
        bad, good, _likes = post("sync-all").json()["results"]
        assert bad["errors"][0].startswith("Could not load the tracks: ")
        assert good["matched"] == 1


class TestMerge:
    @pytest.fixture(autouse=True)
    def originals(self, sc, db) -> None:
        sc.playlists = {1: [_sc_track(1, "Known One")], 2: [_sc_track(2, "Known Two")]}
        for name, tid in (("SC_pl1", "10"), ("SC_pl2", "20")):
            db.add_track_to_playlist(db.create_playlist(name)["ID"], tid)

    def test_failed_fetch_changes_nothing(self, sc, db, post) -> None:
        before = db.by_name()
        sc.playlists[2] = 429
        r = post("merge", MERGE_BODY)
        assert r.status_code == 429
        assert "rate limit" in r.json()["detail"]
        assert db.by_name() == before

    def test_failed_reread_keeps_the_originals(self, sc, db, post, monkeypatch) -> None:
        """No match in either source: an empty "required" set used to pass the check."""
        sc.playlists = {1: [_sc_track(8)], 2: [_sc_track(9)]}

        def _broken(_pid: str) -> list:
            raise RuntimeError("db gone")

        monkeypatch.setattr(db, "get_playlist_tracks", _broken)
        d = post("merge", MERGE_BODY).json()
        assert d["deleted_playlists"] == []
        assert "Re-read" in d["skipped_deletion_reason"]
        assert {"SC_pl1", "SC_pl2"} <= set(db.by_name())

    def test_good_merge_still_deletes_the_originals(self, sc, db, post) -> None:
        assert post("merge", MERGE_BODY).status_code == 200
        assert db.by_name() == {"SC_both": ["10", "20"]}

    # ── tracks that exist only in the local list ────────────────────────────
    def test_a_track_only_in_the_local_list_moves_along(self, sc, db, post) -> None:
        """Lost before: "30" is not on SoundCloud, so nothing missed it."""
        db.add_track_to_playlist(db.pid("SC_pl1"), "30")
        d = post("merge", MERGE_BODY).json()
        assert db.by_name() == {"SC_both": ["10", "20", "30"]}
        assert d["deleted_playlists"] == ["SC_pl1", "SC_pl2"]
        assert (d["tracks_added"], d["skipped_deletion_reason"]) == (3, None)

    def test_an_empty_soundcloud_playlist_loses_nothing(self, sc, db, post) -> None:
        sc.playlists[1] = []
        post("merge", MERGE_BODY)
        assert db.by_name() == {"SC_both": ["20", "10"]}

    def test_a_track_twice_in_the_original_goes_in_once(self, sc, db, post) -> None:
        for _ in range(2):
            db.add_track_to_playlist(db.pid("SC_pl2"), "30")
        post("merge", MERGE_BODY)
        assert db.by_name() == {"SC_both": ["10", "20", "30"]}

    def test_without_delete_originals_only_the_matches_are_added(self, sc, db, post) -> None:
        db.add_track_to_playlist(db.pid("SC_pl1"), "30")
        d = post("merge", {**MERGE_BODY, "delete_originals": False}).json()
        assert db.by_name() == {"SC_pl1": ["10", "30"], "SC_pl2": ["20"], "SC_both": ["10", "20"]}
        assert (d["deleted_playlists"], d["skipped_deletion_reason"]) == ([], None)

    def test_a_never_synced_playlist_is_no_error(self, sc, db, post) -> None:
        db.delete_playlist(db.pid("SC_pl2"))
        d = post("merge", MERGE_BODY).json()
        assert db.by_name() == {"SC_both": ["10", "20"]}
        assert (d["deleted_playlists"], d["skipped_deletion_reason"]) == (["SC_pl1"], None)

    @pytest.mark.parametrize("refused", ["20", "30"])
    def test_a_track_that_cannot_be_added_keeps_all(
        self, sc, db, post, monkeypatch, refused: str
    ) -> None:
        """ "20" is a match of SoundCloud, "30" stands only in the local list."""
        db.add_track_to_playlist(db.pid("SC_pl2"), "30")
        add = db.add_track_to_playlist
        monkeypatch.setattr(
            db, "add_track_to_playlist", lambda pid, tid: tid != refused and add(pid, tid)
        )
        d = post("merge", MERGE_BODY).json()
        assert d["deleted_playlists"] == []
        assert "originals kept" in d["skipped_deletion_reason"]
        assert db.by_name()["SC_pl1"] == ["10"]
        assert db.by_name()["SC_pl2"] == ["20", "30"]

    def test_an_add_that_only_claims_success_keeps_all(self, sc, db, post, monkeypatch) -> None:
        db.add_track_to_playlist(db.pid("SC_pl2"), "30")
        add = db.add_track_to_playlist
        monkeypatch.setattr(
            db, "add_track_to_playlist", lambda pid, tid: tid == "30" or add(pid, tid)
        )
        d = post("merge", MERGE_BODY).json()
        assert "SC_pl2" in d["skipped_deletion_reason"]
        assert db.by_name()["SC_pl1"] == ["10"]
        assert db.by_name()["SC_pl2"] == ["20", "30"]

    def test_a_hidden_track_of_the_original_is_not_overlooked(
        self, sc, db, post, monkeypatch
    ) -> None:
        """The facade leaves hidden streaming tracks out; the library itself has them."""
        db.add_track_to_playlist(db.pid("SC_pl1"), "30")
        facade = _HidingFacade(db, hidden="30")
        monkeypatch.setattr(main, "db", facade)
        post("merge", MERGE_BODY)
        assert db.by_name() == {"SC_both": ["10", "20", "30"]}

    # ── which list is an original at all ────────────────────────────────────
    def test_two_local_lists_of_one_name_are_kept_and_named(self, sc, db, post) -> None:
        db.add_track_to_playlist(db.create_playlist("SC_pl1")["ID"], "30")
        d = post("merge", MERGE_BODY).json()
        assert d["deleted_playlists"] == []
        assert "'SC_pl1'" in d["skipped_deletion_reason"]
        assert sorted(p["Name"] for p in db.playlists) == ["SC_both", "SC_pl1", "SC_pl1", "SC_pl2"]

    def test_the_merged_list_is_never_its_own_original(self, sc, db, post) -> None:
        sc.titles[1] = "both"
        db.add_track_to_playlist(db.create_playlist("SC_both")["ID"], "30")
        d = post("merge", MERGE_BODY).json()
        assert d["deleted_playlists"] == ["SC_pl2"]
        assert db.by_name() == {"SC_pl1": ["10"], "SC_both": ["30", "10", "20"]}

    def test_two_sources_of_one_title_delete_their_list_once(self, sc, db, post) -> None:
        sc.titles[2] = "pl1"
        d = post("merge", MERGE_BODY).json()
        assert (d["deleted_playlists"], d["skipped_deletion_reason"]) == (["SC_pl1"], None)
        assert db.by_name() == {"SC_pl2": ["20"], "SC_both": ["10", "20"]}

    @pytest.mark.parametrize("node_type", ["0", "4"])
    def test_a_folder_or_smart_list_is_no_original(self, sc, db, post, node_type: str) -> None:
        db.playlists[0]["Type"] = node_type
        d = post("merge", MERGE_BODY).json()
        assert d["deleted_playlists"] == ["SC_pl2"]
        assert "SC_pl1" in db.by_name()

    @pytest.mark.parametrize("node_type", ["0", "4"])
    @pytest.mark.parametrize("delete_originals", [True, False])
    def test_a_folder_or_smart_list_is_no_target(
        self, sc, db, post, node_type: str, delete_originals: bool
    ) -> None:
        """XML mode counted the tracks as added and the save left them out."""
        db.create_playlist("SC_both")["Type"] = node_type
        before = db.by_name()
        r = post("merge", {**MERGE_BODY, "delete_originals": delete_originals})
        assert r.status_code == 409
        assert "'SC_both' is a folder or smart list" in r.json()["detail"]
        assert db.by_name() == before

    def test_a_plain_list_beside_a_folder_of_that_name_is_the_target(self, sc, db, post) -> None:
        db.create_playlist("SC_both")["Type"] = "0"
        plain = db.create_playlist("SC_both")["ID"]
        assert post("merge", MERGE_BODY).json()["tracks_added"] == 2
        assert db.members[plain] == ["10", "20"]

    # ── other writers while it runs ─────────────────────────────────────────
    def test_a_waiting_edit_gets_its_turn_between_the_adds(self, sc, db, post, monkeypatch) -> None:
        """It waited for the whole merge, ran into its timeout and was made twice."""
        monkeypatch.setattr(main, "_SC_MERGE_HOLD_S", 0.0, raising=False)
        monkeypatch.setattr(main.time, "sleep", _REAL_SLEEP)
        db.add_track_to_playlist(db.pid("SC_pl2"), "30")
        add = db.add_track_to_playlist
        seen: list[int] = []
        waiting = threading.Event()

        def _edit() -> None:
            waiting.set()
            with main.db_lock():
                seen.append(len(db.members[db.pid("SC_both")]))

        other = threading.Thread(target=_edit)

        def _add(pid: str, tid: str) -> bool:
            if not waiting.is_set():
                other.start()
                assert waiting.wait(5)
                _REAL_SLEEP(0.05)  # from the event to the wait for the lock
            return add(pid, tid)

        monkeypatch.setattr(db, "add_track_to_playlist", _add)
        d = post("merge", MERGE_BODY).json()
        other.join(5)
        assert seen == [1]
        assert (d["tracks_added"], db.by_name()) == (3, {"SC_both": ["10", "20", "30"]})

    @pytest.mark.parametrize("change", ["library", "target"])
    def test_a_change_between_the_adds_stops_it(self, sc, db, post, monkeypatch, change) -> None:
        monkeypatch.setattr(main, "_SC_MERGE_HOLD_S", 0.0, raising=False)

        def _between(_s: float) -> None:
            if change == "library":
                db.loads += 1
            elif "SC_both" in db.by_name():
                db.delete_playlist(db.pid("SC_both"))

        monkeypatch.setattr(main.time, "sleep", _between)
        r = post("merge", MERGE_BODY)
        assert r.status_code == 409
        assert "stopped after 1 added" in r.json()["detail"]
        assert {"SC_pl1": ["10"], "SC_pl2": ["20"]}.items() <= db.by_name().items()

    def test_a_library_opened_after_the_last_add_keeps_its_lists(
        self, sc, db, post, monkeypatch
    ) -> None:
        """All adds fit in one group; only the check before the delete can see it."""

        def _after_the_adds(_s: float) -> None:
            assert db.by_name()["SC_both"] == ["10", "20"]
            db.loads += 1

        monkeypatch.setattr(main.time, "sleep", _after_the_adds)
        r = post("merge", MERGE_BODY)
        assert r.status_code == 409
        assert "stopped after 2 added" in r.json()["detail"]
        assert {"SC_pl1": ["10"], "SC_pl2": ["20"]}.items() <= db.by_name().items()

    def test_a_failed_delete_is_reported(self, sc, db, post, monkeypatch) -> None:
        monkeypatch.setattr(db, "delete_playlist", lambda _pid: False)
        d = post("merge", MERGE_BODY).json()
        assert d["deleted_playlists"] == []
        assert "'SC_pl1', 'SC_pl2'" in d["skipped_deletion_reason"]

    # ── ids SoundCloud does not return ──────────────────────────────────────
    def test_a_missing_id_is_named_and_its_list_stays(self, sc, db, post) -> None:
        del sc.playlists[2]
        d = post("merge", MERGE_BODY).json()
        assert d["missing_playlist_ids"] == [2]
        assert db.by_name() == {"SC_pl2": ["20"], "SC_both": ["10"]}

    @pytest.mark.parametrize("ids", [[8, 9], []])
    def test_no_id_found_creates_nothing(self, sc, db, post, ids: list[int]) -> None:
        before = db.by_name()
        r = post("merge", {**MERGE_BODY, "playlist_ids": ids})
        assert r.status_code == 404
        assert db.by_name() == before

    def test_ids_as_text_are_the_same_ids(self, sc, db, post) -> None:
        sc.listing = [[{**sc.row(i), "id": str(i)} for i in (1, 2)]]
        assert post("merge", MERGE_BODY).json()["missing_playlist_ids"] == []

    def test_unreadable_list_is_an_error(self, sc, db, post) -> None:
        before = db.by_name()
        sc.listing = [{"collection": None}]
        r = post("merge", MERGE_BODY)
        assert (r.status_code, r.json()["detail"]) == (502, UNREADABLE)
        assert db.by_name() == before

    def test_cut_list_merges_what_it_has(self, sc, db, post) -> None:
        sc.cut_after(1)
        d = post("merge", MERGE_BODY).json()
        assert (d["missing_playlist_ids"], d["deleted_playlists"]) == ([2], ["SC_pl1"])

    def test_rekordbox_running_reads_and_writes_nothing(self, sc, db, post, monkeypatch) -> None:
        monkeypatch.setattr(main, "_is_rekordbox_running", lambda: True)
        before = db.by_name()
        assert post("merge", MERGE_BODY).status_code == 409
        assert (sc.calls, db.by_name()) == ([], before)

    def test_expired_login_stays_a_401(self, sc, db, post, monkeypatch) -> None:
        monkeypatch.setattr(soundcloud_api.requests, "get", lambda *_a, **_kw: _Response({}, 401))
        r = post("merge", MERGE_BODY)
        assert (r.status_code, r.json()["detail"]) == (401, "auth_expired")


class TestMergeInXmlMode:
    """Real ``RekordboxDB`` on an XML file. Entry "99" of SC_pl1 names no track of the library."""

    LOCATIONS: ClassVar = {n: f"file://localhost/C:/t/{n}.wav" for n in ("10", "20", "99")}

    @pytest.fixture(params=["0", "1"], ids=["by-id", "by-path"])
    def open_library(
        self, request, sc, db, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> Iterator[Callable[..., RekordboxDB]]:
        sc.playlists = {1: [_sc_track(1, "Known One")], 2: [_sc_track(2, "Known Two")]}
        opened: list[RekordboxXMLDB] = []

        def _open(first: list[str], second: list[str]) -> RekordboxDB:
            key_of = self.LOCATIONS if request.param == "1" else {n: n for n in self.LOCATIONS}
            tracks = "".join(
                f'<TRACK TrackID="{tid}" Name="{title}" Artist="Artist {n}" TotalTime="300" '
                f'Location="{self.LOCATIONS[tid]}"/>'
                for n, (tid, title) in enumerate((("10", "Known One"), ("20", "Known Two")), 1)
            )
            lists = "".join(
                f'<NODE Name="{name}" Type="1" KeyType="{request.param}" Entries="{len(ids)}">'
                + "".join(f'<TRACK Key="{key_of[i]}"/>' for i in ids)
                + "</NODE>"
                for name, ids in (("SC_pl1", first), ("SC_pl2", second))
            )
            path = tmp_path / "lib.xml"
            path.write_text(
                f'<DJ_PLAYLISTS Version="1.0.0"><COLLECTION Entries="2">{tracks}</COLLECTION>'
                f'<PLAYLISTS><NODE Type="0" Name="ROOT" Count="2">{lists}</NODE></PLAYLISTS>'
                "</DJ_PLAYLISTS>",
                encoding="utf-8",
            )
            library = RekordboxDB()
            library.mode = "xml"
            assert library.xml_db.load_xml(str(path))
            opened.append(library.xml_db)
            monkeypatch.setattr(main, "db", library)
            return library

        yield _open
        for xml in opened:  # leave nothing for the exit flush
            xml._discard_pending()

    @staticmethod
    def _saved(library: RekordboxDB) -> dict[str, list[str]]:
        """{playlist: numbers its entries name} as the file holds them after a save."""
        assert library.xml_db.save_xml()
        root = ET.parse(library.xml_db.xml_path).getroot()
        return {
            str(node.get("Name")): [Path(t.get("Key", "")).stem for t in node.findall("TRACK")]
            for node in root.iterfind(".//PLAYLISTS//NODE[@Type='1']")
        }

    def test_an_entry_without_a_track_keeps_the_originals(self, open_library, post) -> None:
        library = open_library(["10", "99"], ["20"])
        d = post("merge", MERGE_BODY).json()
        assert self._saved(library) == {
            "SC_pl1": ["10", "99"],
            "SC_pl2": ["20"],
            "SC_both": ["10", "20"],
        }
        assert d["deleted_playlists"] == []
        assert "'SC_pl1' has 1 entry" in d["skipped_deletion_reason"]
        assert d["skipped_deletion_reason"] in d["message"]

    def test_a_list_of_only_such_entries_is_not_empty(self, open_library, post) -> None:
        library = open_library(["99"], ["20"])
        assert post("merge", MERGE_BODY).json()["deleted_playlists"] == []
        assert self._saved(library)["SC_pl1"] == ["99"]

    def test_lists_with_all_tracks_still_go(self, open_library, post) -> None:
        library = open_library(["10"], ["20", "10"])
        d = post("merge", MERGE_BODY).json()
        assert self._saved(library) == {"SC_both": ["10", "20"]}
        assert d["deleted_playlists"] == ["SC_pl1", "SC_pl2"]
        assert d["skipped_deletion_reason"] is None

    def test_another_library_during_the_matching_is_not_touched(
        self, open_library, post, tmp_path, monkeypatch
    ) -> None:
        """The matches are ids of the old library; the new one has other tracks under them."""
        library = open_library(["10"], ["20"])
        other = tmp_path / "other.xml"
        other.write_text(
            (tmp_path / "lib.xml").read_text(encoding="utf-8").replace("Known", "Foreign"),
            encoding="utf-8",
        )
        match = SoundCloudSyncEngine._fuzzy_match_track

        def _load_then_match(engine, *args: Any) -> str | None:
            found = match(engine, *args)
            if Path(library.xml_db.xml_path) != other:
                assert library.load_library(str(other))
            return found

        monkeypatch.setattr(SoundCloudSyncEngine, "_fuzzy_match_track", _load_then_match)
        r = post("merge", MERGE_BODY)
        assert r.status_code == 409
        assert "nothing was merged" in r.json()["detail"]
        assert self._saved(library) == {"SC_pl1": ["10"], "SC_pl2": ["20"]}


class TestListOfPlaylists:
    """GET /playlists and sync-all: unreadable is an error, cut short says so."""

    def test_unreadable_is_an_error_and_not_none(self, sc, db, get, post) -> None:
        sc.listing = [{"collection": None}]
        for r in (get("playlists"), post("sync-all")):
            assert (r.status_code, r.json()["detail"]) == (502, UNREADABLE)
        assert db.playlists == []

    def test_cut_list_carries_the_flag(self, sc, db, get, post) -> None:
        sc.playlists = {1: [_sc_track(1, "Known One")], 2: []}
        sc.cut_after(1)
        d = get("playlists").json()
        assert [p["id"] for p in d["playlists"]] == [1]
        assert d["playlists_truncated"] is True
        assert "message" not in d
        d = post("sync-all").json()
        assert d["playlists_truncated"] is True
        assert "not complete" in d["message"]
        assert db.by_name() == {"SC_pl1": ["10"]}

    def test_an_account_without_playlists_stays_a_200(self, sc, db, get, post) -> None:
        d = get("playlists").json()
        assert (d["playlists"], d["playlists_truncated"]) == ([], False)
        d = post("sync-all").json()
        assert d["playlists_truncated"] is False
        assert "not complete" not in d["message"]
