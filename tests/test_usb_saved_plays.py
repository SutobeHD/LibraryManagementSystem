"""A sync empties the history of export.pdb; plays not counted by then stay countable.

`_stick_sync` does what a sync does to these files: keep, new export.pdb with empty
history tables, new `.lms-stick-tracks.json`, close. The tests at the end run the real engine.
"""

from __future__ import annotations

import errno
import json
import logging
import os
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import usb_history, usb_saved_plays
from app import usb_play_history as uph
from app.playcount_sync import load_usb_sync_meta, save_usb_sync_meta
from app.usb_metadata_sync import library_key
from app.usb_pdb import write_export_pdb
from tests.test_usb_case_folders import env
from tests.test_usb_play_history import (
    TITLES,
    A,
    B,
    C,
    D,
    _apply,
    _diff,
    _file,
    _fingerprint,
    _new,
    _one_library,
    _pdb,
    _titles,
    _write_pdb,
    library,
    routes,
    stick,
    tool,
)

pytestmark = pytest.mark.filterwarnings("error::pytest.PytestUnraisableExceptionWarning")


def _saved_file(stick: Path) -> Path:
    return stick / "PIONEER" / usb_saved_plays.SAVED_PLAYS_NAME


def _saved(stick: Path) -> list[tuple[str, int]]:
    saved = usb_saved_plays.load_saved_plays(stick)
    return [(s.name, len(s.plays)) for s in saved.sessions] if saved else []


def _keep(stick: Path) -> list[str]:
    """A sync that ends before it writes."""
    return _around(stick, lambda: None)


def _around(stick: Path, write: Callable[[], None]) -> list[str]:
    """`write` between the two calls of a sync; the warnings of the first."""
    events: list[dict] = []

    def keep():
        return (yield from usb_saved_plays.keep_uncounted_plays(stick))

    steps = keep()
    while True:
        try:
            events.append(next(steps))
        except StopIteration as end:
            before = end.value.pdb
            break
    write()
    usb_saved_plays.close_rebuilt(stick, before)
    assert all(e["stage"] == "warning" for e in events)
    return [e["message"] for e in events]


def _written(stick: Path, library, files: dict[int, str]) -> None:
    """The stick after a complete write of these tracks: `files` is title number -> path."""
    write_export_pdb(
        stick,
        contents=[
            {"id": n, "title": TITLES[n], "file_path": path, "file_name": path.rsplit("/", 1)[1]}
            for n, path in files.items()
        ],
    )
    usb_history.save_stick_tracks(
        stick / "PIONEER",
        library_key(str(library.live_db_path)),
        {str(100 + n): path for n, path in files.items()},
    )


def _stick_sync(stick: Path, library, files: dict[int, str] | None = None) -> list[str]:
    files = {n: _file(n) for n in TITLES} if files is None else files
    return _around(stick, lambda: _written(stick, library, files))


def _play(stick: Path, *lists: tuple[str, list[int]]) -> None:
    tool.plant_pdb(_pdb(stick), list(lists))


# ─── plays survive a sync ────────────────────────────────────────────────


def test_plays_of_a_stick_synced_before_counting(stick, library):
    _write_pdb(stick, ("HISTORY 001", [A, B, A]), ("2026-12-19", [C]))
    before = uph.read_stick_plays(stick).sessions
    assert _stick_sync(stick, library) == []
    found = uph.read_stick_plays(stick)
    assert [(s.name, s.date, _titles(s), s.sources) for s in found.sessions] == [
        (s.name, s.date, _titles(s), s.sources) for s in before
    ]
    assert found.warnings == []
    fingerprint = _fingerprint(stick)
    assert _new(stick, library) == {"Alpha": 2, "Böse Ümlaute": 1, "夜のドライブ": 1}
    assert _fingerprint(stick) == fingerprint  # a diff only reads

    assert _apply(stick, library)["new_plays"] == 4
    assert (library.stored["101"], library.stored["102"], library.stored["103"]) == (7, 6, 6)
    assert not _saved_file(stick).exists()
    assert _apply(stick, library)["new_plays"] == 0


def test_several_syncs_with_plays_in_between(stick, library):
    _write_pdb(stick, ("HISTORY 001", [A]))
    _stick_sync(stick, library)
    _stick_sync(stick, library)
    _play(stick, ("HISTORY 001", [A, B]))
    _stick_sync(stick, library)
    _play(stick, ("HISTORY 001", [D]))
    _stick_sync(stick, library)
    assert _saved(stick) == [("HISTORY 001", 1), ("HISTORY 001", 2), ("HISTORY 001", 1)]
    assert _new(stick, library) == {"Alpha": 2, "Böse Ümlaute": 1, "Delta": 1}
    assert _apply(stick, library)["new_plays"] == 4
    assert _new(stick, library) == {}


@pytest.mark.parametrize("second", [[A, B], [A, B, C], [A], [D]])
def test_new_list_under_the_same_name_is_a_session_of_its_own(stick, library, second):
    _write_pdb(stick, ("HISTORY 001", [A, B]))
    _stick_sync(stick, library)
    _play(stick, ("HISTORY 001", second))
    assert len(uph.read_stick_plays(stick).sessions) == 2
    assert _apply(stick, library)["new_plays"] == 2 + len(second)
    assert _apply(stick, library)["new_plays"] == 0


def test_nothing_is_written_without_uncounted_plays(stick, library):
    assert _keep(stick) == []  # no export.pdb
    _pdb(stick).write_bytes(b"")
    assert _keep(stick) == []
    _write_pdb(stick)
    assert _keep(stick) == []
    assert not _saved_file(stick).exists()


# ─── the list is still in export.pdb ─────────────────────────────────────


def test_failed_sync_leaves_one_session_that_may_grow(stick, library):
    _write_pdb(stick, ("HISTORY 001", [A, B]))
    _written(stick, library, {n: _file(n) for n in TITLES})
    _play(stick, ("HISTORY 001", [A, B]))
    for _ in range(2):  # both syncs end before they write
        _keep(stick)
        assert _saved(stick) == [("HISTORY 001", 2)]
        assert _new(stick, library) == {"Alpha": 1, "Böse Ümlaute": 1}
    _play(stick, ("HISTORY 001", [A, B, B]))
    assert _new(stick, library) == {"Alpha": 1, "Böse Ümlaute": 2}
    _stick_sync(stick, library)
    assert _saved(stick) == [("HISTORY 001", 3)]
    assert _apply(stick, library)["new_plays"] == 3
    assert _apply(stick, library)["new_plays"] == 0


def _sync_without_pdb(stick: Path, library) -> None:
    """export.pdb could not be written, the rest of the sync goes on."""
    pdb = _pdb(stick).read_bytes()

    def write() -> None:
        _written(stick, library, {n: _file(n) for n in TITLES})
        _pdb(stick).write_bytes(pdb)

    assert _around(stick, write) == []


@pytest.mark.parametrize("then", [None, _sync_without_pdb, _stick_sync])
def test_write_that_did_not_replace_the_pdb(stick, library, then):
    _write_pdb(stick, ("HISTORY 001", [A, B]))
    _sync_without_pdb(stick, library)
    assert _new(stick, library) == {"Alpha": 1, "Böse Ümlaute": 1}
    _play(stick, ("HISTORY 001", [A, B, C]))
    if then:
        then(stick, library)
        assert _saved(stick) == [("HISTORY 001", 3)]
    assert _new(stick, library) == {"Alpha": 1, "Böse Ümlaute": 1, "夜のドライブ": 1}
    assert _apply(stick, library)["new_plays"] == 3
    assert _apply(stick, library)["new_plays"] == 0


def test_neither_kept_nor_replaced(stick, library, monkeypatch):
    """Full stick: the file still holds the list as an earlier sync saw it."""
    _write_pdb(stick, ("HISTORY 001", [A, B]))
    _sync_without_pdb(stick, library)
    _play(stick, ("HISTORY 001", [A, B, C]))
    with monkeypatch.context() as patch:

        def full(*_a):
            raise OSError(errno.ENOSPC, "No space left on device")

        patch.setattr(usb_saved_plays, "_write", full)
        assert "could not be kept" in _keep(stick)[0]
    assert _new(stick, library) == {"Alpha": 1, "Böse Ümlaute": 1, "夜のドライブ": 1}


def test_pdb_that_was_not_readable_before_the_sync_closes_nothing(stick, library):
    _write_pdb(stick, ("HISTORY 001", [A, B]))
    _keep(stick)
    usb_saved_plays.close_rebuilt(stick, None)
    assert [s.closed for s in usb_saved_plays.load_saved_plays(stick).sessions] == [False]


def test_sync_that_was_cut_off_is_closed_by_the_next(stick, library):
    """Stick pulled right after export.pdb was replaced: `close_rebuilt` never ran."""
    _write_pdb(stick, ("HISTORY 001", [A, B]))
    _keep(stick)
    _written(stick, library, {n: _file(n) for n in TITLES})
    assert _new(stick, library) == {"Alpha": 1, "Böse Ümlaute": 1}
    _stick_sync(stick, library)
    _play(stick, ("HISTORY 001", [A, B, C]))
    assert _new(stick, library) == {"Alpha": 2, "Böse Ümlaute": 2, "夜のドライブ": 1}


def test_pdb_that_is_no_longer_written(stick, library):
    _write_pdb(stick, ("HISTORY 001", [A]))
    _stick_sync(stick, library)
    _pdb(stick).unlink()
    assert _new(stick, library) == {"Alpha": 1}


# ─── already counted ─────────────────────────────────────────────────────


def test_counted_before_the_sync_is_not_kept(stick, library):
    _write_pdb(stick, ("HISTORY 001", [A, B]))
    _apply(stick, library)
    _stick_sync(stick, library)
    assert not _saved_file(stick).exists()
    assert _new(stick, library) == {}


def test_tail_played_after_a_count_is_kept(stick, library):
    _write_pdb(stick, ("HISTORY 001", [A, B]))
    _apply(stick, library)
    _play(stick, ("HISTORY 001", [A, B, C]))
    _stick_sync(stick, library)
    assert _new(stick, library) == {"夜のドライブ": 1}
    assert _apply(stick, library)["new_plays"] == 1
    assert not _saved_file(stick).exists()


def test_counted_after_a_failed_sync_goes_with_the_next(stick, library, monkeypatch):
    """Counted, but the file could not be updated: the record alone keeps it from counting."""
    _write_pdb(stick, ("HISTORY 001", [A, B]))
    _stick_sync(stick, library)
    with monkeypatch.context() as patch:
        patch.setattr(usb_saved_plays, "forget_counted", lambda *_a: None)
        patch.setattr(uph, "forget_counted", lambda *_a: None)
        assert _apply(stick, library)["new_plays"] == 2
    assert _saved(stick) == [("HISTORY 001", 2)]
    assert _new(stick, library) == {}
    assert _apply(stick, library)["new_plays"] == 0
    assert not _saved_file(stick).exists()
    assert library.stored["101"] == 6


def test_file_write_protected_after_the_count(stick, library, monkeypatch):
    _write_pdb(stick, ("HISTORY 001", [A]), ("HISTORY 002", [B]))
    _stick_sync(stick, library)

    def refuse(*_a):
        raise OSError(errno.EROFS, "Read-only file system")

    with monkeypatch.context() as patch:
        patch.setattr(usb_saved_plays, "_write", refuse)
        assert _apply(stick, library)["errors"] == []
    assert _apply(stick, library)["new_plays"] == 0


def test_count_that_is_not_remembered_keeps_the_sessions(stick, library, monkeypatch):
    _write_pdb(stick, ("HISTORY 001", [A]))
    _stick_sync(stick, library)
    real, calls = uph.save_usb_sync_meta, []

    def once(root, meta):
        calls.append(1)
        if len(calls) > 1:
            raise RuntimeError("stick pulled")
        return real(root, meta)

    with monkeypatch.context() as patch:
        patch.setattr(uph, "save_usb_sync_meta", once)
        assert _apply(stick, library)["errors"]
    assert _saved(stick) == [("HISTORY 001", 1)]
    assert _new(stick, library) == {"Alpha": 1}


def test_session_stays_until_every_known_track_is_counted(stick, library):
    _write_pdb(stick, ("HISTORY 001", [A, B]), ("HISTORY 002", [C]))
    _stick_sync(stick, library)
    library.locked = {"102"}
    assert _apply(stick, library)["new_plays"] == 2
    assert _saved(stick) == [("HISTORY 001", 2)]
    library.locked = set()
    assert _new(stick, library) == {"Böse Ümlaute": 1}
    assert _apply(stick, library)["new_plays"] == 1
    assert not _saved_file(stick).exists()


def test_sessions_of_another_library_stay(stick, library):
    _write_pdb(stick, ("HISTORY 001", [A]))
    _stick_sync(stick, library)
    tracks, library.tracks = library.tracks, {}
    assert _apply(stick, library)["new_plays"] == 0
    library.tracks = tracks
    assert _new(stick, library) == {"Alpha": 1}


# ─── the track is not what it was ────────────────────────────────────────


def test_track_that_left_and_track_the_sync_renamed(stick, library):
    _written(stick, library, {n: _file(n) for n in TITLES})
    _play(stick, ("HISTORY 001", [A, B, C]))
    library.tracks["102"].update(Title="New Name", path=str(stick.parent / "x" / "New Name.mp3"))
    _stick_sync(stick, library, {B: "/Contents/Artist/New Name.mp3", C: _file(C)})
    plays = uph.new_plays(stick, library)
    assert {tid: t["new_plays"] for tid, t in plays.tracks.items()} == {
        "101": 1,
        "102": 1,
        "103": 1,
    }
    _apply(stick, library)
    assert _apply(stick, library)["new_plays"] == 0


def test_track_that_left_without_a_known_id(stick, library):
    """Stick of another program: the ids are not known, path and title have to do."""
    _write_pdb(stick, ("HISTORY 001", [A, B]))
    _stick_sync(stick, library, {C: _file(C)})
    assert _new(stick, library) == {"Alpha": 1, "Böse Ümlaute": 1}


def test_ids_of_one_library_mean_nothing_in_another(stick, library, tmp_path):
    _written(stick, library, {n: _file(n) for n in TITLES})
    _play(stick, ("HISTORY 001", [A]))
    _stick_sync(stick, library)
    library.active_db.db_path = str(tmp_path / "other.db")
    library.live_db_path = tmp_path / "other.db"
    library.tracks = {"101": {**library.tracks["104"], "ID": "101"}, "7": library.tracks["101"]}
    library.tracks["7"] = {**library.tracks["7"], "ID": "7"}
    assert list(uph.new_plays(stick, library).tracks) == ["7"]


# ─── next to exportLibrary.db ────────────────────────────────────────────


def test_session_of_both_databases_is_not_kept(stick, library, monkeypatch):
    _write_pdb(stick, ("HISTORY 001", [A, B]), ("HISTORY 002", [C]))
    _one_library(monkeypatch, stick, ("HISTORY 001", [A, B]))
    _stick_sync(stick, library)
    assert _saved(stick) == [("HISTORY 002", 1)]
    assert _apply(stick, library)["new_plays"] == 3
    assert _apply(stick, library)["new_plays"] == 0


@pytest.mark.parametrize("gone", [[], [A]])
def test_session_longer_in_the_pdb_counts_once(stick, library, monkeypatch, gone):
    _write_pdb(stick, ("HISTORY 001", [A, B, C, D, C, D]))
    _one_library(monkeypatch, stick, ("HISTORY 001", [A, B]))
    assert _saved(stick) == []
    left = [n for n in TITLES if n not in gone]
    _stick_sync(stick, library, {n: _file(n) for n in left})
    # The sync deletes the plays of a track that leaves from exportLibrary.db.
    ours = [n for n in (A, B) if n in left]
    _one_library(monkeypatch, stick, ("HISTORY 001", ours), tracks=left)
    assert _new(stick, library) == {"Alpha": 1, "Böse Ümlaute": 1, "夜のドライブ": 2, "Delta": 2}
    assert _apply(stick, library)["new_plays"] == 6
    assert not _saved_file(stick).exists()
    assert _new(stick, library) == {}


def test_list_of_the_other_player_type_under_the_same_name(stick, library, monkeypatch):
    _write_pdb(stick, ("HISTORY 001", [A, B]))
    _stick_sync(stick, library)
    _one_library(monkeypatch, stick, ("HISTORY 001", [A, B]))
    assert _new(stick, library) == {"Alpha": 2, "Böse Ümlaute": 2}


def test_unreadable_one_library_costs_no_plays(stick, library, monkeypatch):
    _write_pdb(stick, ("HISTORY 001", [A]))
    _one_library(monkeypatch, stick)

    def broken(_path):
        raise usb_history.StickDbUnreadable("malformed")

    monkeypatch.setattr(uph, "_read_one_library", broken)
    _stick_sync(stick, library)
    assert _saved(stick) == [("HISTORY 001", 1)]


# ─── what can go wrong with the file ─────────────────────────────────────


def _valid(**change) -> dict:
    play = {"path": "/a.mp3", "title": "a", "file_name": "a.mp3", "track_id": ""}
    session = {"name": "S", "plays": [play], "library": "", "part": False, "closed": True}
    return {"version": 1, "sessions": [{**session, **change}]}


BAD = {
    "empty": b"",
    "cut": json.dumps(_valid()).encode()[:-9],
    "binary": b"\xff\xfe\x00",
    "list": b"[]",
    "deep": b"[" * 200_000,
    "version": json.dumps({**_valid(), "version": 2}).encode(),
    "name": json.dumps(_valid(name=7)).encode(),
    "plays": json.dumps(_valid(plays=["/a.mp3"])).encode(),
    "path": json.dumps(_valid(plays=[{"path": None}])).encode(),
    "surrogate": json.dumps(_valid(name="\ud800")).encode(),
    "large": json.dumps(_valid()).encode() + b" " * usb_saved_plays._MAX_BYTES,
}


@pytest.mark.parametrize("raw", BAD.values(), ids=BAD)
def test_damaged_file_is_a_warning(stick, library, raw):
    _write_pdb(stick, ("HISTORY 001", [A]))
    _saved_file(stick).write_bytes(raw)
    found = uph.read_stick_plays(stick)
    assert [s.name for s in found.sessions] == ["HISTORY 001"]
    assert ["earlier syncs kept" in w for w in found.warnings] == [True]
    assert _apply(stick, library)["new_plays"] == 1
    assert _saved_file(stick).read_bytes() == raw

    _play(stick, ("HISTORY 002", [B]))
    (warning,) = _stick_sync(stick, library)
    assert usb_saved_plays.DAMAGED_NAME in warning
    assert (stick / "PIONEER" / usb_saved_plays.DAMAGED_NAME).read_bytes() == raw
    assert _new(stick, library) == {"Böse Ümlaute": 1}


def test_valid_file_of_the_damaged_cases_is_read(stick):
    _saved_file(stick).write_bytes(json.dumps(_valid()).encode())
    assert _saved(stick) == [("S", 1)]


def test_unreadable_file_does_not_lose_what_is_counted(stick, library):
    _write_pdb(stick, ("HISTORY 001", [A, B]))
    _stick_sync(stick, library)
    library.locked = {"102"}
    _apply(stick, library)
    good = _saved_file(stick).read_bytes()
    _saved_file(stick).write_bytes(b"{")
    _play(stick, ("HISTORY 007", [D]))
    library.locked = set()
    assert _apply(stick, library)["new_plays"] == 1
    _saved_file(stick).write_bytes(good)
    assert _new(stick, library) == {"Böse Ümlaute": 1}


@pytest.mark.parametrize("where", ["write", "replace"])
def test_full_stick_is_said_before_the_pdb_goes(stick, library, monkeypatch, caplog, where):
    _write_pdb(stick, ("HISTORY 001", [A, B]))
    _stick_sync(stick, library)
    _play(stick, ("HISTORY 002", [C]))
    before = _fingerprint(stick)

    def full(*_a):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(usb_saved_plays.os, "fsync" if where == "write" else "replace", full)
    (message,) = _keep(stick)
    assert message.startswith("1 play(s) in 1 list(s)") and "No space left" in message
    assert message in caplog.text
    assert _fingerprint(stick) == before  # what was kept is still there, no half file


def test_too_many_plays_for_the_file(stick, monkeypatch):
    _write_pdb(stick, ("HISTORY 001", [A, B]))
    monkeypatch.setattr(usb_saved_plays, "_MAX_BYTES", 100)
    (message,) = _keep(stick)
    assert "too many" in message
    assert not _saved_file(stick).exists()


def test_unreadable_pdb_is_said(stick):
    _write_pdb(stick, ("HISTORY 001", [A]))
    _pdb(stick).write_bytes(_pdb(stick).read_bytes()[:-4096])
    (message,) = _keep(stick)
    assert "export.pdb" in message and "not kept" in message


# ─── routes and the real engine ──────────────────────────────────────────


def test_diff_route_after_a_sync(stick, routes):
    _write_pdb(stick, ("HISTORY 001", [A, B, A]))
    before = _diff(stick)
    _stick_sync(stick, routes)
    assert _diff(stick) == before


def _engine(env: dict, scope: str = "collection") -> list[dict]:
    from app.usb_manager import UsbSyncEngine

    engine = UsbSyncEngine(str(env["tmp"] / "library.xml"), str(env["stick"]), "FAT32")
    profile = {"device_id": "d", "drive": str(env["stick"])}
    if scope == "collection":
        return list(engine.sync_collection(profile))
    return list(engine.sync_playlists(profile, ["p"]))


def _pdb_titles(stick: Path) -> dict[str, int]:
    """Title -> row id in export.pdb."""
    return {r.title: -r.id - 1 for r in uph._read_device_library(_pdb(stick))[1]}


@pytest.mark.parametrize("scope", ["collection", "playlists"])
def test_real_sync_keeps_the_plays(env, scope):
    stick = env["stick"]
    assert _engine(env, scope)[-1]["stage"] == "complete"
    ids = _pdb_titles(stick)
    _play(stick, ("HISTORY 001", [ids["Intro"], ids["Outro"], ids["Intro"]]))
    planted = _pdb(stick).read_bytes()
    events = _engine(env, scope)
    assert events[-1]["stage"] == "complete"
    assert _pdb(stick).read_bytes() != planted
    assert uph._read_device_library(_pdb(stick))[0] == []
    (session,) = uph.read_stick_plays(stick).sessions
    assert (session.name, _titles(session)) == ("HISTORY 001", ["Intro", "Outro", "Intro"])
    assert [p.track_id for p in session.plays] == ["100", "101", "100"]
    _engine(env, scope)
    assert _saved(stick) == [("HISTORY 001", 3)]


def test_real_sync_that_cannot_replace_the_pdb(env, monkeypatch):
    """export.pdb open in another program: its list goes on and stays one session."""
    stick = env["stick"]
    _engine(env)
    ids = _pdb_titles(stick)
    _play(stick, ("HISTORY 001", [ids["Intro"], ids["Outro"]]))
    planted = _pdb(stick).read_bytes()
    replace = os.replace

    def locked(src, dst, **kw):
        if Path(dst).name == "export.pdb":
            raise PermissionError(errno.EACCES, "in use", str(dst))
        return replace(src, dst, **kw)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", locked)
        last = _engine(env)[-1]
    assert last["stage"] == "error" and "Device Library: export.pdb" in last["message"]
    assert _pdb(stick).read_bytes() == planted
    _play(stick, ("HISTORY 001", [ids["Intro"], ids["Outro"], ids["Intro"]]))
    (session,) = uph.read_stick_plays(stick).sessions
    assert _titles(session) == ["Intro", "Outro", "Intro"]
    _engine(env)
    assert _saved(stick) == [("HISTORY 001", 3)]


@pytest.mark.parametrize("scope", ["collection", "playlists"])
@pytest.mark.parametrize("name", ["export.pdb", "exportExt.pdb"])
def test_sync_says_which_device_library_file_was_not_written(env, monkeypatch, scope, name):
    """The writers of usb_pdb only log a failure: the sync ended as a success."""
    replace = os.replace

    def locked(src, dst, **kw):
        if Path(dst).name == name:
            raise PermissionError(errno.EACCES, "in use", str(dst))
        return replace(src, dst, **kw)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", locked)
        # pytest keeps log records: the exception in them holds the database open.
        patch.setattr(logging.getLogger("app.usb_pdb"), "disabled", True)
        events = _engine(env, scope)
    (error,) = [e for e in events[:-1] if e["stage"] == "error"]
    assert f"Device Library: {name} on the stick" in error["message"]
    assert events[-1]["stage"] == "error" and error["message"] in events[-1]["message"]
    folder = _pdb(env["stick"]).parent
    # The two files belong together: no new tags next to an old export.pdb.
    assert (folder / "export.pdb").exists() == (name == "exportExt.pdb")
    assert not (folder / "exportExt.pdb").exists()
    assert _engine(env, scope)[-1]["stage"] == "complete"


def test_sync_says_when_the_device_library_step_breaks(env, monkeypatch):
    from app.usb_one_library import OneLibraryUsbWriter

    def broken(*_a):
        raise RuntimeError("rbox")

    monkeypatch.setattr(OneLibraryUsbWriter, "_write_pdb_from_db", broken)
    last = _engine(env)[-1]
    assert last["stage"] == "error" and "export.pdb / exportExt.pdb" in last["message"]


def test_real_sync_warns_first_when_the_plays_cannot_be_kept(env, monkeypatch):
    stick = env["stick"]
    _engine(env)
    _play(stick, ("HISTORY 001", [_pdb_titles(stick)["Intro"]]))

    def full(*_a):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(usb_saved_plays, "_write", full)
    events = _engine(env)
    stages = [e["stage"] for e in events]
    assert events[-1]["stage"] == "complete"
    assert "could not be kept" in events[stages.index("warning")]["message"]
    assert stages.index("warning") < stages.index("pdb")


def _route_sync(env: dict, monkeypatch, headers: dict[str, str], sync_type: str) -> dict:
    """The answer of POST /api/usb/sync for the folder stick of `env`."""
    from app import main
    from app.usb_manager import UsbDetector, UsbProfileManager
    from tests.test_usb_sync_result import _post

    profile = {
        "device_id": "CLUB",
        "drive": str(env["stick"]),
        "label": "CLUB",
        "filesystem": "FAT32",
        "sync_playlists": ["p"],
    }
    UsbProfileManager._save_all({"profiles": {"CLUB": profile}})
    monkeypatch.setattr(UsbDetector, "_scan_uncached", classmethod(lambda _cls: []))
    monkeypatch.setattr(UsbDetector, "_scan_cache", None)
    active = SimpleNamespace(db_path=str(env["tmp"] / "library.xml"))
    monkeypatch.setattr(type(main.db), "active_db", active)
    body = {"device_id": "CLUB", "sync_type": sync_type, "playlist_ids": ["p"]}
    response = _post(headers, "/api/usb/sync", body)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("sync_type", ["playlists", "metadata"])
@pytest.mark.parametrize(
    "folder, said, kept",
    [
        (".lms-saved-plays.json.tmp", "3 play(s) in 1 list(s) a player recorded", 0),
        (".lms-saved-plays.json", "The plays earlier syncs kept on the stick could not be read", 3),
    ],
    ids=["not written", "not read"],
)
def test_sync_route_names_what_happened_to_the_plays(
    env, monkeypatch, auth_token, sync_type, folder, said, kept
):
    """A folder in the place of one of our files: the answer of both syncs says so."""
    stick = env["stick"]
    _engine(env, "playlists")
    ids = _pdb_titles(stick)
    _play(stick, ("HISTORY 001", [ids["Intro"], ids["Outro"], ids["Intro"]]))
    (stick / "PIONEER" / folder).mkdir()
    out = _route_sync(env, monkeypatch, auth_token, sync_type)
    assert out["status"] == "success", out
    (warning,) = out["result"]["warnings"]
    assert warning.startswith(said)
    assert ("could not be kept" in warning) == (not kept)
    assert _saved(stick) == ([("HISTORY 001", kept)] if kept else [])


@pytest.mark.parametrize(
    "sync_type, opened",
    [
        ("playlists", 1),
        ("metadata", 2),  # its own comparison of library and stick comes first
    ],
)
@pytest.mark.parametrize("ours", [True, False])
def test_damaged_one_library_is_opened_once(env, monkeypatch, auth_token, sync_type, opened, ours):
    """rbox waits 30 s each time before it says that it cannot open the file."""
    import rbox

    stick = env["stick"]
    _engine(env, "playlists")
    _play(stick, ("HISTORY 001", [_pdb_titles(stick)["Intro"]]))
    if not ours:
        (stick / "PIONEER" / usb_history.STICK_TRACKS_NAME).unlink()
    one = _pdb(stick).with_name("exportLibrary.db")
    damaged = one.read_bytes()[:9000]
    one.write_bytes(damaged)
    real = rbox.OneLibrary
    opens: list[str] = []

    def without_the_wait(path: str):
        if Path(path).read_bytes() == damaged:
            opens.append(path)
            raise RuntimeError("Connection pool error: timed out waiting for connection")
        return real(path)

    monkeypatch.setattr(rbox, "OneLibrary", without_the_wait)
    out = _route_sync(env, monkeypatch, auth_token, sync_type)
    assert out["status"] == "success", out
    assert len(opens) == opened
    assert _saved(stick) == [("HISTORY 001", 1)]
    # Whose library it was, its copy and what the user is told do not depend on that.
    said = " ".join(out["result"]["warnings"])
    assert "exportLibrary.db on the stick could not be read" in said
    backups = list((stick / "PIONEER").glob(f"{usb_history.BACKUP_PREFIX}*"))
    assert len(backups) == (0 if ours else 1)
    assert ("held a Rekordbox library" in said) == (not ours)
    if not ours:
        (copy,) = backups[0].rglob("exportLibrary.db")
        assert copy.read_bytes() == damaged


def test_refused_sync_of_a_rekordbox_stick_changes_none_of_its_files(env, monkeypatch):
    from tests.test_usb_foreign_backup import _as_rekordbox, _refused

    stick = env["stick"]
    _engine(env)
    _as_rekordbox(stick)
    _play(stick, ("HISTORY 001", [_pdb_titles(stick)["Intro"]]))
    before = _fingerprint(stick)

    def full(_pioneer: Path) -> str:
        raise OSError(errno.ENOSPC, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(usb_history, "back_up", full)
        events = _engine(env)
    assert events[-1]["stage"] == "error" and "could not be backed up" in events[-1]["message"]
    after = _fingerprint(stick)
    # The engine takes our memory of the last metadata sync away before any stage.
    before.pop("PIONEER/.lms-metadata-sync.json", None)
    assert after.pop(_saved_file(stick).relative_to(stick).as_posix())
    assert after == before
    assert len(uph.read_stick_plays(stick).sessions) == 1

    assert _engine(env)[-1]["stage"] == "complete"
    (session,) = uph.read_stick_plays(stick).sessions
    assert _titles(session) == ["Intro"]
