"""SoundCloud playlist sync: findings of the PC test on the real library (2026-11-29).

- A same-title or similar-name local track of another length is another recording: the
  matcher skips it when SC's duration is known (2 of 47 matches were such mix-ups, the
  right file was in the library both times).
- One local track matched by two SC entries is added once, not twice.
- A playlist with no track in the library creates no empty ``SC_<title>``.
- A failed playlist add is reported, not counted as added.
- A re-run of a playlist download does not stack the same track in ``SC_<title>`` again.
- Parallel download threads create ``SC_<title>`` once.
- ``/sync`` and ``/sync-all`` run the engine off the event loop (two playlists stalled
  every other request for 2.4 s).
- ``/download-playlist`` counts registry hits apart: the UI announced a re-run of a fully
  downloaded playlist as "2 Downloads gestartet" and its re-download prompt never fired.
  A hit is what the gate skipped, not any registry row: an import retry or a new download
  of a row that never reached the library counted as "already downloaded", the prompt
  fired, and its force run downloaded the track a second time beside that work.
"""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app import database, download_registry, main, services
from app.soundcloud_api import SoundCloudSyncEngine
from app.soundcloud_downloader import SoundCloudDownloader


class _FakeDb:
    """Live-mode-like library: ``add_track_to_playlist`` never checks membership."""

    def __init__(self, tracks: dict[str, dict[str, Any]], create_delay: float = 0.0) -> None:
        self.tracks = tracks
        self.playlists: list[dict[str, Any]] = []
        self.members: dict[str, list[str]] = {}
        self.create_calls = 0
        self.create_delay = create_delay
        self.add_result: bool = True
        self.active_db = self

    def create_playlist(self, name: str, parent_id: str = "ROOT") -> dict[str, Any]:
        self.create_calls += 1
        time.sleep(self.create_delay)
        pid = str(100 + len(self.playlists))
        node = {"ID": pid, "Name": name, "Type": "1", "ParentID": parent_id}
        self.playlists.append(node)
        self.members[pid] = []
        return node

    def get_playlist_tracks(self, pid: str) -> list[dict[str, Any]]:
        return [self.tracks[t] for t in self.members.get(str(pid), [])]

    def add_track_to_playlist(self, pid: str, tid: str) -> bool:
        if self.add_result:
            self.members[str(pid)].append(str(tid))
        return self.add_result


def _track(tid: str, title: str, artist: str, seconds: float) -> dict[str, Any]:
    return {"ID": tid, "Title": title, "Artist": artist, "TotalTime": seconds}


@pytest.fixture(autouse=True)
def _no_settings_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(services.SettingsManager, "load", staticmethod(lambda: {}))


# Shapes taken from the real library: "Hollow" twice, the Viruks pair.
_LIBRARY = {
    "pearl": _track("pearl", "Hollow", "P.E.A.R.L.", 352),
    "bsq": _track("bsq", "Hollow", "", 268),
    "elirith": _track("elirith", "Elirith", "Viruks", 304),
    "aesir": _track("aesir", "Viruks - ÆSIR", "Viruks", 359),
}


class TestLengthVeto:
    def test_same_title_of_other_length_gives_way_to_the_right_one(self) -> None:
        engine = SoundCloudSyncEngine(_FakeDb(_LIBRARY))
        assert engine._fuzzy_match_with_score("Hollow", "bsquared", _LIBRARY, 268_565) == (
            "bsq",
            1.0,
        )

    def test_fuzzy_candidate_of_other_length_gives_way_to_the_right_one(self) -> None:
        engine = SoundCloudSyncEngine(_FakeDb(_LIBRARY))
        # Without a length the shared artist used to pull in "Elirith"; the titles alone
        # hardly resemble each other, so that is no candidate any more.
        assert engine._fuzzy_match_track("ÆSIR", "Viruks", _LIBRARY) == "aesir"
        assert engine._fuzzy_match_track("ÆSIR", "Viruks", _LIBRARY, 359_758) == "aesir"
        library = {
            "one": _track("one", "Night Drive", "Viruks", 200),
            "two": _track("two", "Night Driving", "Viruks", 360),
        }
        engine = SoundCloudSyncEngine(_FakeDb(library))
        assert engine._fuzzy_match_track("Night Drives", "Viruks", library) == "one"
        assert engine._fuzzy_match_track("Night Drives", "Viruks", library, 359_758) == "two"

    def test_no_candidate_of_the_right_length_is_a_miss(self) -> None:
        library = {"elirith": _LIBRARY["elirith"]}
        engine = SoundCloudSyncEngine(_FakeDb(library))
        assert engine._fuzzy_match_with_score("Elirith", "Viruks", library, 200_000) == (None, 0.0)

    def test_unknown_length_never_vetoes(self) -> None:
        library = {"t": _track("t", "Hollow", "P.E.A.R.L.", 0)}
        engine = SoundCloudSyncEngine(_FakeDb(library))
        assert engine._fuzzy_match_track("Hollow", "x", library, 268_565) == "t"
        assert engine._fuzzy_match_track("Hollow", "x", _LIBRARY, None) == "pearl"
        assert engine._fuzzy_match_track("Hollow", "x", _LIBRARY, 0) == "pearl"

    def test_within_tolerance_still_matches(self) -> None:
        engine = SoundCloudSyncEngine(_FakeDb(_LIBRARY))
        assert engine._fuzzy_match_track("Elirith", "Viruks", _LIBRARY, 309_500) == "elirith"


class TestSyncPlaylist:
    @staticmethod
    def _likes(*tracks: tuple[str, str, int]) -> dict[str, Any]:
        return {
            "is_likes": True,
            "title": "Likes",
            "tracks": [
                {"title": t, "artist": a, "duration": d, "permalink_url": f"u{i}"}
                for i, (t, a, d) in enumerate(tracks)
            ],
        }

    def test_two_sc_entries_of_one_local_track_add_it_once(self) -> None:
        db = _FakeDb(_LIBRARY)
        engine = SoundCloudSyncEngine(db)
        # Two SC uploads of one recording (original + repost/edit with the same name).
        result = engine.sync_playlist(
            self._likes(("Elirith", "Viruks", 304_509), ("Elirith", "Viruks", 304_000)), "tok"
        )
        assert db.members[db.playlists[0]["ID"]] == ["elirith"]
        assert (result["matched"], result["added"], result["already_synced"]) == (2, 1, 1)

    def test_preview_and_sync_take_the_right_length(self) -> None:
        db = _FakeDb(_LIBRARY)
        engine = SoundCloudSyncEngine(db)
        playlist = self._likes(("ÆSIR", "Viruks", 359_758), ("Elirith", "Viruks", 304_509))
        preview = engine.preview_matches(playlist, "tok")
        assert [p["local_id"] for p in preview] == ["aesir", "elirith"]
        engine.sync_playlist(playlist, "tok")
        assert db.members[db.playlists[0]["ID"]] == ["aesir", "elirith"]

    def test_no_match_creates_no_playlist(self) -> None:
        db = _FakeDb(_LIBRARY)
        result = SoundCloudSyncEngine(db).sync_playlist(
            # Elirith is in the library, but 104 s longer: the length veto rules it out.
            self._likes(("Nothing Here", "Nobody", 200_000), ("Elirith", "Viruks", 200_000)),
            "tok",
        )
        assert (db.create_calls, db.playlists) == (0, [])
        assert (result["matched"], result["unmatched"], result["added"]) == (0, 2, 0)
        assert result["errors"] == []

    def test_first_match_still_creates_the_playlist(self) -> None:
        db = _FakeDb(_LIBRARY)
        result = SoundCloudSyncEngine(db).sync_playlist(
            self._likes(("Nothing Here", "Nobody", 200_000), ("Elirith", "Viruks", 304_509)),
            "tok",
        )
        assert [p["Name"] for p in db.playlists] == ["SC_Likes"]
        assert db.members[db.playlists[0]["ID"]] == ["elirith"]
        assert (result["matched"], result["unmatched"], result["added"]) == (1, 1, 1)

    def test_failed_add_is_an_error_not_an_add(self) -> None:
        db = _FakeDb(_LIBRARY)
        db.add_result = False
        result = SoundCloudSyncEngine(db).sync_playlist(
            self._likes(("Elirith", "Viruks", 304_509)), "tok"
        )
        assert (result["matched"], result["added"]) == (1, 0)
        assert result["errors"] == ["Failed to add 'Elirith'"]


class TestDownloadAutoSort:
    def test_relinking_a_downloaded_track_does_not_stack_it(self, monkeypatch) -> None:
        db = _FakeDb(_LIBRARY)
        monkeypatch.setattr(database, "db", db)
        dl = SoundCloudDownloader()
        for _ in range(3):
            dl._auto_add_to_playlist("elirith", "acid setlist")
        assert [p["Name"] for p in db.playlists] == ["SC_acid setlist"]
        assert db.members[db.playlists[0]["ID"]] == ["elirith"]

    def test_parallel_threads_create_the_playlist_once(self, monkeypatch) -> None:
        db = _FakeDb(_LIBRARY, create_delay=0.05)
        monkeypatch.setattr(database, "db", db)
        dl = SoundCloudDownloader()
        threads = [
            threading.Thread(target=dl._auto_add_to_playlist, args=(tid, "acid setlist"))
            for tid in ("elirith", "aesir")
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert db.create_calls == 1
        assert sorted(db.members[db.playlists[0]["ID"]]) == ["aesir", "elirith"]

    def test_a_list_deleted_after_the_look_up_is_made_again(self, monkeypatch, tmp_path) -> None:
        """XML mode: a merge deletes the original between the look-up and the add. The
        track was filed under the old id, called added, and gone with the next save."""
        library = database.RekordboxDB()
        library.mode = "xml"
        xml = library.xml_db
        xml.xml_path = tmp_path / "lib.xml"
        xml.tracks = {"1": {"id": "1", "TrackID": "1", "Title": "T"}}
        monkeypatch.setattr(xml, "_mark_dirty", lambda: None)
        monkeypatch.setattr(database, "db", library)
        old = library.create_playlist("SC_set")["ID"]
        look_up = library.get_playlist_tracks

        def _deleted_meanwhile(pid: str) -> list[dict[str, Any]]:
            found = look_up(pid)
            if pid == old:
                library.delete_playlist(old)
                time.sleep(0.03)  # XML ids are made of the clock
            return found

        monkeypatch.setattr(library, "get_playlist_tracks", _deleted_meanwhile)
        assert SoundCloudDownloader()._auto_add_to_playlist("1", "set") is True
        (node,) = [p for p in library.playlists if p["Name"] == "SC_set"]
        assert node["ID"] != old
        assert [t["id"] for t in xml.playlists_tracks[node["ID"]]] == ["1"]
        assert library.add_track_to_playlist(old, "1") is False
        assert old not in xml.playlists_tracks


class TestSyncRoutes:
    @pytest.mark.parametrize(
        ("url", "body"),
        [("/api/soundcloud/sync", {"playlist_ids": [1]}), ("/api/soundcloud/sync-all", None)],
    )
    def test_engine_runs_off_the_event_loop(
        self, monkeypatch: pytest.MonkeyPatch, auth_token: dict[str, str], url, body
    ) -> None:
        on_loop_thread: list[bool] = []

        class _Engine:
            def __init__(self, _db: Any) -> None:
                pass

            def sync_all(self, playlists: list[dict], _token: str) -> list[dict]:
                on_loop_thread.append(threading.current_thread() is threading.main_thread())
                return [{"added": 0, "matched": 0, "unmatched": 0} for _ in playlists]

        api = main.SoundCloudPlaylistAPI
        monkeypatch.setattr(main, "db", SimpleNamespace(mode="live", active_db=object()))
        monkeypatch.setattr(main, "_is_rekordbox_running", lambda: False)
        monkeypatch.setattr(main, "_sc_access_token", lambda: "tok")
        monkeypatch.setattr(main, "SoundCloudSyncEngine", _Engine)
        monkeypatch.setattr(api, "get_playlists", staticmethod(lambda _t: [{"id": 1}]))
        monkeypatch.setattr(api, "get_likes", staticmethod(lambda _t: {"id": "likes"}))

        async def _go() -> httpx.Response:
            transport = httpx.ASGITransport(app=main.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://t") as ac:
                return await ac.post(url, json=body, headers=auth_token)

        r = asyncio.run(_go())
        assert r.status_code == 200, r.text
        assert on_loop_thread == [False]


class _GateStub:
    """The downloader as the route sees it: one task per track, a skip for each hit."""

    def __init__(self, hits: set[str]) -> None:
        self.hits = hits
        self.calls: list[str] = []
        self.token_sources: list[Any] = []
        self.tasks: dict[str, dict[str, Any]] = {}

    def download_track(self, **kw: Any) -> str:
        sc_id = kw["sc_track_id"]
        self.calls.append(sc_id)
        self.token_sources.append(kw["get_token"])
        skip = sc_id in self.hits
        self.tasks[f"task_{sc_id}"] = (
            {"status": "Skipped", "duplicate": True} if skip else {"status": "Queued"}
        )
        return f"task_{sc_id}"

    def get_task_status(self, task_id: str) -> dict[str, Any] | None:
        return self.tasks.get(task_id)

    def delete_finished(self, sc_id: str) -> bool:
        self.hits.discard(sc_id)
        return True


class TestDownloadPlaylistRoute:
    @pytest.fixture(autouse=True)
    def playlist(self, monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
        tracks = [{"id": 1, "title": "A"}, {"id": 2, "title": "B"}]
        monkeypatch.setattr(main, "_sc_access_token", lambda: "tok")
        monkeypatch.setattr(main.sc_auth, "token_for_job", lambda: "tok")
        monkeypatch.setattr(main, "MUSIC_DIR", tmp_path)
        monkeypatch.setattr(download_registry, "_REGISTRY_DB", tmp_path / "download_registry.db")
        download_registry.init_registry()
        monkeypatch.setattr(
            main.SoundCloudPlaylistAPI,
            "get_full_playlist_tracks",
            staticmethod(lambda _pid, _tok: [dict(t) for t in tracks]),
        )

    @pytest.fixture
    def gate(self, monkeypatch: pytest.MonkeyPatch) -> _GateStub:
        stub = _GateStub(hits={"1"})
        monkeypatch.setattr(main, "sc_downloader", stub)
        monkeypatch.setattr(main.download_registry, "delete_finished", stub.delete_finished)
        return stub

    @staticmethod
    def _post(body: dict, headers: dict[str, str], status: int = 200) -> dict:
        async def _go() -> httpx.Response:
            transport = httpx.ASGITransport(app=main.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://t") as ac:
                return await ac.post(
                    "/api/soundcloud/download-playlist", json=body, headers=headers
                )

        r = asyncio.run(_go())
        assert r.status_code == status, r.text
        return r.json()

    def test_registry_hits_are_counted_apart(self, gate, auth_token) -> None:
        d = self._post({"playlist_id": 5}, auth_token)
        assert (d["queued"], d["already_downloaded"], d["skipped"]) == (2, 1, 0)
        assert gate.calls == ["1", "2"]  # the hit still gets its task: it links into SC_<title>
        assert d["message"].startswith("Queued 1 downloads (1 already downloaded")

    @pytest.mark.parametrize(("truncated", "cut_at"), [(True, 2), (False, 0)])
    def test_capped_likes_are_told(
        self, monkeypatch: pytest.MonkeyPatch, gate, auth_token, truncated: bool, cut_at: int
    ) -> None:
        likes = {"tracks": [{"id": 1, "title": "A"}, {"id": 2, "title": "B"}]}
        monkeypatch.setattr(
            main.SoundCloudPlaylistAPI,
            "get_likes",
            staticmethod(lambda _tok: {**likes, "truncated": truncated}),
        )
        d = self._post({"playlist_id": 0, "is_likes": True}, auth_token)
        assert d["likes_cut_at"] == cut_at
        assert ("Only the first 2 likes" in d["message"]) is truncated

    def test_unreadable_likes_are_no_empty_playlist(
        self, monkeypatch: pytest.MonkeyPatch, gate, auth_token
    ) -> None:
        monkeypatch.setattr(
            main.SoundCloudPlaylistAPI,
            "get_likes",
            staticmethod(lambda _tok: {"tracks": [], "truncated": True}),
        )
        body = {"playlist_id": 0, "is_likes": True}
        d = self._post(body, auth_token, status=502)
        assert "unreadable answer" in d["detail"]
        assert gate.calls == []

    def test_the_jobs_get_a_token_source_and_not_a_token(self, gate, auth_token) -> None:
        self._post({"playlist_id": 5}, auth_token)
        assert gate.token_sources == [main.sc_auth.token_for_job] * 2

    def test_force_has_no_registry_hits(self, gate, auth_token) -> None:
        d = self._post({"playlist_id": 5, "force": True}, auth_token)
        assert (d["queued"], d["already_downloaded"], d["force_reset"]) == (2, 0, 2)

    def test_rows_the_gate_works_on_are_no_registry_hits(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path, auth_token
    ) -> None:
        """Never imported: the gate retries the import (file there) or downloads anew
        (file gone). Counted as hits, the UI offered to download all again, and its force
        run started a second download of the track beside that work."""
        downloader = SoundCloudDownloader()
        # No network, no analysis thread: the gate's choice is all this test reads.
        monkeypatch.setattr(downloader, "_do_download", lambda **_kw: None)
        monkeypatch.setattr(downloader, "_trigger_analysis_async", lambda *_a, **_kw: None)
        monkeypatch.setattr(main, "sc_downloader", downloader)
        kept = tmp_path / "A.aiff"
        kept.write_bytes(b"FORM")
        for sc_id, path in (("1", kept), ("2", tmp_path / "B.aiff")):
            download_registry.register_download(
                sc_track_id=sc_id, title="", artist="", file_path=path, status="import_failed"
            )

        d = self._post({"playlist_id": 5}, auth_token)

        assert (d["queued"], d["already_downloaded"]) == (2, 0)
        retry, fresh = (downloader.get_task_status(t) for t in d["task_ids"])
        assert (retry["import_retry"], retry["file_path"]) == (True, str(kept))
        assert fresh["status"] == "Queued" and not fresh.get("import_retry")
        assert not retry.get("duplicate") and not fresh.get("duplicate")

        # A forced click now: both are at work, nothing is reset or started beside them.
        again = self._post({"playlist_id": 5, "force": True}, auth_token)
        assert (again["force_reset"], again["already_running"]) == (0, 2)
        rows = [download_registry.get_record(i)["status"] for i in ("1", "2")]
        assert rows == ["analyzing", "downloading"]

        # Imported meanwhile: the next run is a plain skip again, so the prompt may ask.
        download_registry.update_analysis(sc_track_id="1", local_track_id="5001")
        download_registry.update_analysis(sc_track_id="2", local_track_id="5002")
        d = self._post({"playlist_id": 5}, auth_token)
        assert (d["queued"], d["already_downloaded"]) == (2, 2)

    def test_library_files_are_looked_at_off_the_event_loop(
        self, gate, auth_token, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.quality_audit import origins
        from app.sc_library_link import LibraryIndex

        seen: list[Any] = []
        main_thread = threading.current_thread()

        def prepare(_self: LibraryIndex, tracks: list[dict[str, Any]]) -> bool:
            assert not gate.calls  # before the first track is asked for
            seen.append((threading.current_thread() is main_thread, [t["id"] for t in tracks]))
            return True

        monkeypatch.setattr(LibraryIndex, "prepare", prepare)
        monkeypatch.setattr(origins, "pin", lambda: seen.append("pin"))
        assert self._post({"playlist_id": 5}, auth_token)["queued"] == 2
        assert seen == [(False, [1, 2]), "pin"]

        seen.clear()
        gate.calls.clear()
        self._post({"playlist_id": 5, "force": True}, auth_token)
        assert seen == []  # a forced run downloads what the library has, too
