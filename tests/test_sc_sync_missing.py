"""SoundCloud sync: which tracks are missing, all likes, and the true reason of a failed fetch.

- ``sync_playlist`` returned counts only; the titles of the missing tracks were thrown away.
- Likes beyond 500 were left out of sync, sync-all and the match preview without a word.
- A failed fetch (429, network) was read as an empty playlist: sync said "No live tracks
  found", and a merge took it for "nothing to lose" and deleted the originals.
- A playlist that 404s (deleted, private) was read as an expired login and ended sync-all.

SoundCloud is faked at ``requests.get``, so the real client, engine and routes run.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import requests

from app import main, soundcloud_api
from app.soundcloud_api import (
    AuthExpiredError,
    PlaylistFetchError,
    SoundCloudPlaylistAPI,
    SoundCloudSyncEngine,
)

API = "https://api.soundcloud.com"
MERGE_BODY = {"playlist_ids": [1, 2], "merged_name": "both", "delete_originals": True}
LIKES_PATH = "/users/soundcloud:users:7/likes/tracks"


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
        self.likes: list[dict[str, Any]] = []
        self.likes_status = 200
        self.likes_pages: list[Any] | None = None  # raw page bodies instead of `likes`
        self.calls: list[str] = []

    def get(self, url: str, params: dict | None = None, **_kw: Any) -> _Response:
        parts = urlsplit(url)
        self.calls.append(parts.path)
        if parts.path == "/me":
            return _Response({"id": 7, "username": "dj"})
        if parts.path == "/users/soundcloud:users:7/playlists":
            return _Response([{"id": i, "title": f"pl{i}", "tracks": []} for i in self.playlists])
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
        }
        self.playlists: list[dict[str, Any]] = []
        self.members: dict[str, list[str]] = {}
        self.active_db = self

    def create_playlist(self, name: str, parent_id: str = "ROOT") -> dict[str, Any]:
        node = {"ID": str(100 + len(self.playlists)), "Name": name, "ParentID": parent_id}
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
