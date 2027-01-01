"""The XML library file is never lost: forbidden characters, crashes, other programs, /new.

Reproduced on copies before the fix: a control character in an imported tag left a file no
parser reads, the standalone start then replaced it with an empty one (21 tracks -> 0), and
a file another program had replaced was overwritten without a copy (25 tracks -> 20).
"""

from __future__ import annotations

import asyncio
import itertools
import os
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from app import database, library_files, main
from app.database import RekordboxDB
from app.library_files import LibraryFileExists, LibraryNotSaved, notices_after


def _write_library(path: Path, tracks: int) -> bytes:
    root = ET.Element("DJ_PLAYLISTS", Version="1.0.0")
    collection = ET.SubElement(root, "COLLECTION", Entries=str(tracks))
    for i in range(1, tracks + 1):
        location = f"file://localhost/C:/m/{i}.mp3"
        ET.SubElement(collection, "TRACK", TrackID=str(i), Name=f"T{i}", Location=location)
    ET.SubElement(ET.SubElement(root, "PLAYLISTS"), "NODE", Name="ROOT", Type="0")
    ET.ElementTree(root).write(path, encoding="utf-8")
    return path.read_bytes()


def _tracks_in(path: Path) -> int:
    return len(ET.parse(path).findall("COLLECTION/TRACK"))


def _others(path: Path) -> list[Path]:
    """Every file beside the library: dated copies and leftovers."""
    return sorted(p for p in path.parent.iterdir() if p != path)


@pytest.fixture
def lib(tmp_path: Path) -> Path:
    folder = tmp_path / "lib"
    folder.mkdir()
    return folder / "standalone.xml"


@pytest.fixture(autouse=True)
def no_old_notices() -> Iterator[None]:
    library_files._notices.clear()
    yield
    library_files._notices.clear()


@pytest.fixture
def db(lib: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[RekordboxDB]:
    """20 tracks open from ``standalone.xml``, behind the routes."""
    _write_library(lib, 20)
    db = RekordboxDB()
    db.mode = "xml"
    assert db.load_library(str(lib))
    db.xml_db.flush_delay_s = db.xml_db.flush_max_delay_s = 60.0
    monkeypatch.setattr(main, "db", db)
    yield db
    db.xml_db._discard_pending()  # nothing left for the atexit flush


def _call(method: str, url: str, headers: dict[str, str], **kw: Any) -> httpx.Response:
    async def go() -> httpx.Response:
        transport = httpx.ASGITransport(app=main.app, client=("127.0.0.1", 5000))
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as c:
            return await c.request(method, url, headers=headers, **kw)

    return asyncio.run(go())


@pytest.fixture
def auth() -> dict[str, str]:
    from app.auth import SESSION_TOKEN

    return {"Authorization": f"Bearer {SESSION_TOKEN}"}


# --- 1. forbidden characters, and a file that must parse ---------------------------------


@pytest.mark.parametrize("bad", ["\x00", "\x0b", "\x1f", "\ud800", "￾"])
def test_forbidden_characters_never_reach_the_file(
    db: RekordboxDB, lib: Path, bad: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = itertools.count(1_700_000_000_000)  # playlist ids are the time in milliseconds
    monkeypatch.setattr(database.time, "time", lambda: next(clock) / 1000.0)
    db.add_track(
        {
            "TrackID": "21",
            "Title": f"Ti{bad}tle",
            "Artist": f"A{bad}ß 日本 🎧",
            "Comment": f"line\ntwo{bad}",
            "path": "C:/m/21.mp3",
            "beatGrid": [{"time": 0.5, "bpm": 120.0, "beat": 1, "metro": f"4{bad}/4"}],
            "positionMarks": [{"Name": f"Dr{bad}op", "Start": 1.0}],
        }
    )
    playlist = db.create_playlist(f"Set{bad} A")
    db.add_track_to_playlist(playlist["ID"], "21")
    db.create_smart_playlist(
        f"Smart{bad}",
        {"conditions": [{"Field": "Artist", "Operator": "1", "ValueLeft": f"x{bad}y"}]},
    )
    assert db.save()

    again = RekordboxDB()
    again.mode = "xml"
    assert again.load_library(str(lib))
    assert len(again.tracks) == 21
    track = again.tracks["21"]
    assert (track["Title"], track["Artist"]) == ("Title", "Aß 日本 🎧")
    assert track["Comment"] == "line\ntwo"
    assert track["beatGrid"][0]["metro"] == "4/4"
    assert track["positionMarks"][0]["Name"] == "Drop"
    assert [p["Name"] for p in again.playlists] == ["Set A", "Smart"]
    assert [t["id"] for t in again.get_playlist_tracks(again.playlists[0]["ID"])] == ["21"]


def test_a_path_with_a_forbidden_character_still_finds_its_file(db: RekordboxDB, lib: Path) -> None:
    path = os.path.normpath("C:/m/a\x01b\ufffe.mp3")
    db.add_track({"TrackID": "21", "Title": "x", "path": path})
    assert db.save()
    again = RekordboxDB()
    again.mode = "xml"
    assert again.load_library(str(lib))
    # POSIX reads "C:/m" as an absolute path below the root, as for every other track.
    assert again.tracks["21"]["path"].lstrip("/") == path


def test_a_file_that_does_not_parse_never_replaces_the_old_one(
    db: RekordboxDB, lib: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = lib.read_bytes()
    monkeypatch.setattr(library_files, "strip_xml_illegal", lambda text: text)
    db.add_track({"TrackID": "21", "Title": "a\x01b", "path": "C:/m/21.mp3"})

    assert db.save() is False
    assert db.save() is False
    assert lib.read_bytes() == before
    assert _others(lib) == []
    assert db.xml_db.pending_save, "the change must stay in memory for a later save"
    [notice] = notices_after(0)  # two failures, told once
    assert notice["kind"] == "save_failed"

    monkeypatch.undo()
    assert db.save()
    assert _tracks_in(lib) == 21


def test_crash_between_the_new_file_and_the_swap(
    db: RekordboxDB, lib: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = lib.read_bytes()

    class Crash(BaseException):
        """Not an Exception: nothing in the app may catch it, like a killed process."""

    def die(src: Any, dst: Any) -> None:
        raise Crash

    db.add_track({"TrackID": "21", "Title": "x", "path": "C:/m/21.mp3"})
    with monkeypatch.context() as m:
        m.setattr(database.os, "replace", die)
        m.setattr(Path, "unlink", lambda *a, **kw: None)  # a dead process cleans up nothing
        with pytest.raises(Crash):
            db.save()
    assert lib.read_bytes() == before
    leftover = lib.with_name("standalone.xml.tmp")
    assert _others(lib) == [leftover]

    after_restart = RekordboxDB()
    after_restart.mode = "xml"
    assert after_restart.load_library(str(lib))
    assert len(after_restart.tracks) == 20
    after_restart.add_track({"TrackID": "21", "Title": "x", "path": "C:/m/21.mp3"})
    assert after_restart.save()
    assert (_tracks_in(lib), _others(lib)) == (21, [])


# --- 2. /api/library/new and the reason of a failed load ---------------------------------


def test_new_refuses_a_file_with_content(db: RekordboxDB, lib: Path, auth: dict[str, str]) -> None:
    before = lib.read_bytes()
    r = _call("POST", "/api/library/new", auth, json={"path": str(lib)})
    assert r.status_code == 409
    assert r.json()["reason"] == "file_exists"
    assert Path(r.json()["file"]) == lib
    assert lib.read_bytes() == before
    assert len(db.tracks) == 20


def test_new_with_replace_keeps_a_dated_copy(
    db: RekordboxDB, lib: Path, auth: dict[str, str]
) -> None:
    db.add_track({"TrackID": "21", "Title": "unsaved", "path": "C:/m/21.mp3"})
    r = _call("POST", "/api/library/new", auth, json={"path": str(lib), "replace": True})
    assert r.status_code == 200
    assert r.json()["status"] == "success"
    [copy] = _others(lib)
    assert Path(r.json()["backup"]) == copy
    assert copy.name.startswith("standalone.backup-")
    assert _tracks_in(copy) == 21, "changes not saved yet belong into the copy"
    assert _tracks_in(lib) == 0
    assert notices_after(0) == []


@pytest.mark.parametrize("content", [None, b""])
def test_new_creates_a_missing_or_empty_file(
    db: RekordboxDB, lib: Path, content: bytes | None
) -> None:
    target = lib.parent / "sub" / "new.xml"
    if content is not None:
        target.parent.mkdir()
        target.write_bytes(content)
    assert db.create_new_library(str(target)) is None
    assert _tracks_in(target) == 0
    assert _others(target) == []


def test_new_that_cannot_be_written_leaves_the_library_open(
    db: RekordboxDB, lib: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = lib.read_bytes()

    def no_space(tree: Any, path: Path) -> None:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as m:
        m.setattr(database, "write_clean_xml", no_space)
        with pytest.raises(LibraryNotSaved):
            db.create_new_library(str(lib), replace=True)
    assert lib.read_bytes() == before
    assert len(db.tracks) == 20
    db.add_track({"TrackID": "21", "Title": "x", "path": "C:/m/21.mp3"})
    assert db.save()
    assert _tracks_in(lib) == 21


def test_load_tells_missing_from_unreadable(
    db: RekordboxDB, lib: Path, auth: dict[str, str]
) -> None:
    missing = lib.with_name("nothing.xml")
    damaged = lib.with_name("damaged.xml")
    damaged.write_bytes(_write_library(damaged, 3).replace(b"T2", b"T\x01"))
    other = lib.with_name("itunes.xml")
    other.write_text("<plist><dict/></plist>", encoding="utf-8")
    for path, reason in ((missing, "missing"), (damaged, "unreadable"), (other, "unreadable")):
        before = path.read_bytes() if path.exists() else None
        body = _call("POST", "/api/library/load", auth, json={"path": str(path)}).json()
        assert (body["status"], body["reason"]) == ("error", reason)
        assert Path(body["file"]) == path
        assert path.name in body["message"]
        assert (path.read_bytes() if path.exists() else None) == before
        assert len(db.tracks) == 20, "the open library stays open"
    ok = _call("POST", "/api/library/load", auth, json={"path": str(lib)}).json()
    assert (ok["status"], ok["tracks"], ok.get("reason")) == ("success", 20, None)


def test_new_after_a_damaged_load_is_refused(db: RekordboxDB, lib: Path) -> None:
    """The old standalone start: load failed, so create. That is where 21 tracks went."""
    lib.write_bytes(lib.read_bytes().replace(b"T2", b"T\x01"))
    before = lib.read_bytes()
    assert not db.load_library(str(lib))
    with pytest.raises(LibraryFileExists):
        db.create_new_library(str(lib))
    assert lib.read_bytes() == before


# --- 4. the file was changed by another program ------------------------------------------


def test_foreign_version_is_kept_before_a_save(
    db: RekordboxDB, lib: Path, auth: dict[str, str]
) -> None:
    foreign = _write_library(lib, 25)
    db.add_track({"TrackID": "21", "Title": "mine", "path": "C:/m/21.mp3"})
    assert db.save()

    assert _tracks_in(lib) == 21
    [copy] = _others(lib)
    assert copy.name.startswith("standalone.external-")
    assert copy.read_bytes() == foreign
    [notice] = _call("GET", "/api/library/notices", auth).json()["notices"]
    assert notice["kind"] == "external_change"
    assert Path(notice["copy"]) == copy
    url = f"/api/library/notices?after={notice['id']}"
    assert _call("GET", url, auth).json() == {"notices": []}

    db.add_track({"TrackID": "22", "Title": "mine", "path": "C:/m/22.mp3"})
    assert db.save()
    assert _others(lib) == [copy], "our own save is not a foreign change"


def test_same_size_and_other_mtime_counts_as_changed(db: RekordboxDB, lib: Path) -> None:
    lib.write_bytes(lib.read_bytes().replace(b"T2", b"X2"))
    st = lib.stat()
    os.utime(lib, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    db.add_track({"TrackID": "21", "Title": "mine", "path": "C:/m/21.mp3"})
    assert db.save()
    [copy] = _others(lib)
    assert b"X2" in copy.read_bytes()


def test_no_save_when_the_foreign_version_cannot_be_copied(
    db: RekordboxDB, lib: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    foreign = _write_library(lib, 25)
    db.add_track({"TrackID": "21", "Title": "mine", "path": "C:/m/21.mp3"})

    def full(src: Any, dst: Any) -> None:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as m:
        m.setattr(library_files.shutil, "copy2", full)
        assert db.save() is False
    assert lib.read_bytes() == foreign
    assert _others(lib) == []
    assert db.xml_db.pending_save
    assert db.save()
    assert (_tracks_in(lib), len(_others(lib))) == (21, 1)


def test_failed_swap_after_the_copy_does_not_copy_again(
    db: RekordboxDB, lib: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_library(lib, 25)
    db.add_track({"TrackID": "21", "Title": "mine", "path": "C:/m/21.mp3"})

    def locked(src: Any, dst: Any) -> None:
        raise PermissionError("in use")

    with monkeypatch.context() as m:
        m.setattr(database.os, "replace", locked)
        assert db.save() is False
        assert db.save() is False
    assert _tracks_in(lib) == 25
    assert db.save()
    assert (_tracks_in(lib), len(_others(lib))) == (21, 1)


def test_failed_load_does_not_forget_the_file_state(db: RekordboxDB, lib: Path) -> None:
    assert not db.load_library(str(lib.with_name("nothing.xml")))
    db.add_track({"TrackID": "21", "Title": "mine", "path": "C:/m/21.mp3"})
    assert db.save()
    assert _others(lib) == []


def test_add_to_a_deleted_playlist_is_an_error(
    db: RekordboxDB, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """It answered 200, the page said "Track added to playlist!" and the entry was lost."""
    monkeypatch.setattr(main, "_is_rekordbox_running", lambda: False)
    tid = next(iter(db.tracks))
    pid = db.create_playlist("Set")["ID"]
    body = {"pid": pid, "track_id": tid}
    assert _call("POST", "/api/playlists/add-track", auth, json=body).status_code == 200
    db.delete_playlist(pid)
    r = _call("POST", "/api/playlists/add-track", auth, json=body)
    assert (r.status_code, "no longer in the library" in r.json()["detail"]) == (404, True)
    body = {"pid": db.create_playlist("Set 2")["ID"], "track_id": "no such track"}
    assert _call("POST", "/api/playlists/add-track", auth, json=body).status_code == 500


def test_the_library_mark_tells_every_change_of_library(db: RekordboxDB, lib: Path) -> None:
    marks = [db.library_mark()]
    db.create_playlist("Set")
    assert db.library_mark() == marks[0]
    assert not db.load_library(str(lib.with_name("none.xml")))
    assert db.library_mark() == marks[0]  # a failed load leaves the library open
    assert db.load_library(str(lib))
    marks.append(db.library_mark())
    db.unload_library()
    marks.append(db.library_mark())
    db.create_new_library(str(lib), replace=True)
    marks.append(db.library_mark())
    assert len(set(marks)) == 4
