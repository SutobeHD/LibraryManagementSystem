"""Folder drop into a playlist — ``group_into_playlist`` of ``/api/library/import-paths``.

* only a normal playlist of the folder's name is filled, at the top level first; a folder
  or a smart list of that name used to take the tracks, which were then shown nowhere;
* a track is in the playlist before its task is 'Completed' or 'Skipped': the page reads
  its lists again when the last task ends and used to be faster than the playlist;
* no usable file, no playlist; the log counts only tracks that were really added.

Both library modes, the live one over an rbox stand-in. ``process_import`` is faked:
nothing analyses audio or opens a master.db.
"""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app import import_tracker, main
from app.database import RekordboxDB
from app.live_database import LiveRekordboxDB
from tests.test_import_dedup import _join_threads, _post, _touch
from tests.test_live_playlist_b11 import _FakeRbox

NAME = "Techno"
ATTRIBUTE = {"1": 0, "0": 1, "4": 4}  # Type -> rbox attribute


class _Rbox(_FakeRbox):
    def create_playlist(self, name: str, parent: str | None) -> SimpleNamespace:
        nid = self._id()
        self.add_node(nid, parent or "root", len(self.nodes) + 1)
        self.nodes[nid].name = name
        return self.nodes[nid]


class Library:
    """The facade ``main.db`` in one mode, with playlists the tests plant."""

    def __init__(self, mode: str, monkeypatch: pytest.MonkeyPatch) -> None:
        self.db = RekordboxDB()
        self.rbox = _Rbox()
        self.mode = self.db.mode = mode
        if mode == "live":
            monkeypatch.setattr(LiveRekordboxDB, "db", property(lambda _self: self.rbox))
            self.db.live_db = LiveRekordboxDB("does-not-exist.db")
        self.active = self.db.live_db if mode == "live" else self.db.xml_db
        self.active.loaded = self.db.loaded = True
        monkeypatch.setattr(self.db.xml_db, "_mark_dirty", lambda: None)  # no file is written

    def plant(self, pid: str, type_: str, parent: str = "ROOT", name: str = NAME) -> None:
        if self.mode == "live":
            self.rbox.add_node(pid, "root" if parent == "ROOT" else parent, len(self.rbox.nodes))
            self.rbox.nodes[pid].name = name
            self.rbox.nodes[pid].attribute = ATTRIBUTE[type_]
            self.active._refresh_playlist_nodes()
        else:
            self.active.playlists.append(
                {"ID": pid, "Name": name, "Type": type_, "ParentID": parent}
            )

    def add_track(self, tid: str, path: Path) -> None:
        self.active.tracks[tid] = {"id": tid, "ID": tid, "path": str(path.absolute())}

    def named(self) -> list[dict[str, Any]]:
        return [p for p in self.db.playlists if p["Name"] == NAME]

    def members(self, pid: str) -> list[str]:
        return self.db.get_playlist_track_ids(pid)


@pytest.fixture(params=["xml", "live"])
def lib(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Library:
    library = Library(request.param, monkeypatch)
    monkeypatch.setattr(main, "db", library.db)
    monkeypatch.setattr(main, "_reject_while_rekordbox_runs", lambda _what: None)
    monkeypatch.setattr(import_tracker, "_TASKS", {})
    main._resolve_cached.cache_clear()

    def process_import(fp: Path) -> tuple[str, dict[str, Any]]:
        if "broken" in fp.name:
            raise ValueError("no audio")
        library.add_track(f"id-{fp.stem}", fp)
        return f"id-{fp.stem}", {}

    monkeypatch.setattr(main.ImportManager, "process_import", staticmethod(process_import))
    return library


def _drop(folder: Path, auth_token: dict[str, str]) -> None:
    body = {"paths": [str(folder)], "group_into_playlist": True}
    r = _post("/api/library/import-paths", body, auth_token)
    assert r.status_code == 200, r.text
    _join_threads("drop-import")


def _folder(tmp_path: Path, *names: str) -> Path:
    for name in names:
        _touch(tmp_path / NAME / name)
    return tmp_path / NAME


@pytest.mark.parametrize("type_", ["0", "4"], ids=["folder", "smart list"])
def test_a_folder_or_smart_list_of_that_name_is_not_used(
    lib: Library, tmp_path: Path, auth_token: dict[str, str], type_: str
) -> None:
    lib.plant("other", type_)
    _drop(_folder(tmp_path, "a.mp3"), auth_token)

    assert lib.members("other") == []
    new = [p for p in lib.named() if p["ID"] != "other"]
    assert [(p["Type"], p["ParentID"]) for p in new] == [("1", "ROOT")]
    assert lib.members(new[0]["ID"]) == ["id-a"]


def test_a_playlist_inside_a_folder_is_used(
    lib: Library, tmp_path: Path, auth_token: dict[str, str]
) -> None:
    lib.plant("crate", "0", name="Crate")
    lib.plant("inner", "1", parent="crate")
    _drop(_folder(tmp_path, "a.mp3"), auth_token)

    assert [p["ID"] for p in lib.named()] == ["inner"]
    assert lib.members("inner") == ["id-a"]


def test_the_top_level_playlist_wins(
    lib: Library, tmp_path: Path, auth_token: dict[str, str]
) -> None:
    lib.plant("crate", "0", name="Crate")
    lib.plant("inner", "1", parent="crate")
    lib.plant("top", "1")
    _drop(_folder(tmp_path, "a.mp3"), auth_token)

    assert (lib.members("inner"), lib.members("top")) == ([], ["id-a"])


def test_a_track_is_in_the_playlist_before_its_task_ends(
    lib: Library, tmp_path: Path, auth_token: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _folder(tmp_path, "new.mp3", "known.mp3")
    lib.add_track("id-known", folder / "known.mp3")
    seen: dict[str, tuple[str, bool]] = {}
    real_update = import_tracker.update

    def spy(tid: str, **fields: Any) -> None:
        if fields.get("status") in ("Completed", "Skipped"):
            track = fields["local_track_id"]
            linked = any(track in lib.members(p["ID"]) for p in lib.named())
            seen[track] = (fields["status"], linked)
        real_update(tid, **fields)

    monkeypatch.setattr(import_tracker, "update", spy)
    _drop(folder, auth_token)

    assert seen == {"id-new": ("Completed", True), "id-known": ("Skipped", True)}


def test_no_usable_file_no_playlist(
    lib: Library, tmp_path: Path, auth_token: dict[str, str]
) -> None:
    _drop(_folder(tmp_path, "broken.mp3"), auth_token)
    assert lib.named() == []


def test_only_added_tracks_are_counted_and_none_twice(
    lib: Library,
    tmp_path: Path,
    auth_token: dict[str, str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    folder = _folder(tmp_path, "a.mp3", "b.mp3", "broken.mp3")
    caplog.set_level(logging.INFO)
    _drop(folder, auth_token)
    _drop(folder, auth_token)

    done = [r.getMessage() for r in caplog.records if "import-paths complete" in r.getMessage()]
    assert ["linked=2" in done[0], "linked=0" in done[1]] == [True, True], done
    (playlist,) = lib.named()
    assert sorted(lib.members(playlist["ID"])) == ["id-a", "id-b"]


def test_a_failing_playlist_does_not_fail_the_import(
    lib: Library, tmp_path: Path, auth_token: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    class Panic(BaseException):  # like pyo3's PanicException: no Exception
        pass

    def boom(_pid: str, _tid: str) -> bool:
        raise Panic("rbox")

    monkeypatch.setattr(lib.active, "add_track_to_playlist", boom)
    _drop(_folder(tmp_path, "a.mp3", "b.mp3"), auth_token)

    assert [t["status"] for t in import_tracker.get_all().values()] == ["Completed"] * 2
