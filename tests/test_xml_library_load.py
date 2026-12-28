"""Loading an XML library is all or nothing (``RekordboxXMLDB.load_xml``).

A number Python refuses (``BitRate="320.0"``) stops a load halfway. The tracks read until
then used to stay in memory, bound to the new file, and the next save wrote them over it.
A load that worked kept the playlist entries of the library before it and saved them into
a playlist of the same name.

A file that is not open (first load failed, not loaded yet, unloaded) is never written: the
library in memory is empty then. The folder watcher's scan at startup used to add its new
song to that empty library, and the next save left 1 of 20 tracks in the file.
"""

from __future__ import annotations

import asyncio
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from app import main, services
from app.database import LibraryNotOpen, RekordboxDB


def _library(path: Path, in_set: tuple[int, ...], broken: int | None = None) -> bytes:
    """Write six tracks and a playlist "Set" holding ``in_set``; ``broken`` has a bad BitRate."""
    root = ET.Element("DJ_PLAYLISTS", Version="1.0.0")
    collection = ET.SubElement(root, "COLLECTION", Entries="6")
    for i in range(1, 7):
        ET.SubElement(
            collection,
            "TRACK",
            TrackID=str(i),
            Name=f"{path.stem} {i}",
            BitRate="320.0" if i == broken else "320",
            Location=f"file://localhost/C:/m/{i}.mp3",
        )
    folder = ET.SubElement(ET.SubElement(root, "PLAYLISTS"), "NODE", Name="ROOT", Type="0")
    playlist = ET.SubElement(folder, "NODE", Name="Set", Type="1")
    for i in in_set:
        ET.SubElement(playlist, "TRACK", Key=str(i))
    ET.ElementTree(root).write(path, encoding="utf-8")
    return path.read_bytes()


def _set_in_app(db: RekordboxDB) -> list[str]:
    [playlist] = [p for p in db.playlists if p["Name"] == "Set"]
    return [t["id"] for t in db.get_playlist_tracks(playlist["ID"])]


def _set_on_disk(path: Path) -> list[str | None]:
    return [t.get("Key") for t in ET.parse(path).findall(".//NODE[@Name='Set']/TRACK")]


@pytest.fixture
def mine(tmp_path: Path) -> Path:
    return tmp_path / "mine.xml"


@pytest.fixture
def db(mine: Path, monkeypatch: pytest.MonkeyPatch) -> RekordboxDB:
    """``mine.xml`` open as the XML library behind the routes, playlist "Set" = tracks 1 + 2."""
    _library(mine, in_set=(1, 2))
    db = RekordboxDB()
    db.mode = "xml"
    assert db.load_library(str(mine))
    monkeypatch.setattr(main, "db", db)
    return db


def test_load_that_breaks_halfway_keeps_the_open_library(
    db: RekordboxDB, mine: Path, tmp_path: Path
) -> None:
    other = tmp_path / "other.xml"
    before = _library(other, in_set=(5,), broken=4)

    answer = main.load_lib(main.LoadLibReq(path=str(other)))

    assert (answer["status"], answer["path"]) == ("error", str(mine)), answer
    status = main.get_lib_status()
    assert (status["loaded"], status["path"], status["tracks"]) == (True, str(mine), 6)
    assert [t["Title"] for t in db.xml_db.tracks.values()] == [f"mine {i}" for i in range(1, 7)]
    assert _set_in_app(db) == ["1", "2"]

    assert db.update_tracks_metadata(["1"], {"Comment": "after the failed load"})
    assert other.read_bytes() == before
    saved = ET.parse(mine).findall("COLLECTION/TRACK")
    assert [t.get("Name") for t in saved] == [f"mine {i}" for i in range(1, 7)]
    assert saved[0].get("Comments") == "after the failed load"
    assert _set_on_disk(mine) == ["1", "2"]


def test_failed_load_with_nothing_open_reports_no_library(db: RekordboxDB, tmp_path: Path) -> None:
    db.unload_library()
    broken = tmp_path / "broken.xml"
    _library(broken, in_set=(), broken=4)

    answer = main.load_lib(main.LoadLibReq(path=str(broken)))

    assert answer["status"] == "error"
    status = main.get_lib_status()
    assert (status["loaded"], status["tracks"], status["playlists"]) == (False, 0, 0)


@pytest.mark.parametrize("target", ["other.xml", "mine.xml"], ids=["another", "changed outside"])
def test_playlists_hold_what_the_loaded_file_says(
    db: RekordboxDB, tmp_path: Path, target: str
) -> None:
    path = tmp_path / target
    _library(path, in_set=(4,))
    request = main.LoadLibReq(path=str(path)) if target == "other.xml" else None

    answer = main.load_lib(request)  # without a path: the file that is open

    assert (answer["status"], answer["path"]) == ("success", str(path)), answer
    assert _set_in_app(db) == ["4"]
    assert db.save()
    assert _set_on_disk(path) == ["4"]


@pytest.fixture(params=["first load failed", "not loaded yet", "unloaded"])
def closed(
    request: pytest.FixtureRequest, mine: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[RekordboxDB]:
    """``mine.xml`` is the library file of the app, but it is not in memory."""
    _library(mine, in_set=(1, 2), broken=4 if request.param == "first load failed" else None)
    db = RekordboxDB()
    db.mode = "xml"
    db.xml_db.xml_path = mine
    if request.param != "not loaded yet":
        assert db.load_library(str(mine)) is (request.param == "unloaded")
    if request.param == "unloaded":
        db.unload_library()
    monkeypatch.setattr(main, "db", db)
    monkeypatch.setattr(services, "db", db)
    yield db
    db.xml_db._discard_pending()  # nothing left for the flusher or the exit flush


_ADDS: dict[str, Callable[[RekordboxDB], Any]] = {
    "track": lambda db: db.add_track({"Title": "New", "path": "C:/m/new.mp3"}),
    "playlist": lambda db: db.create_playlist("New"),
    "folder": lambda db: db.create_folder("New"),
    "smart playlist": lambda db: db.create_smart_playlist("New", {}),
    "new mytag": lambda db: db.active_db.create_mytag("New"),
    "track mytags": lambda db: db.active_db.set_track_mytags("1", ["mt_1"]),
    "deleted mytag": lambda db: db.active_db.delete_mytag("mt_1"),
}


@pytest.mark.parametrize("add", _ADDS.values(), ids=list(_ADDS))
def test_a_library_that_is_not_open_takes_nothing_new(
    closed: RekordboxDB, mine: Path, add: Callable[[RekordboxDB], Any]
) -> None:
    before = mine.read_bytes()

    with pytest.raises(LibraryNotOpen, match=r"mine\.xml is not open"):
        add(closed)

    assert not closed.xml_db.pending_save
    assert (closed.tracks, closed.playlists) == ({}, [])
    assert mine.read_bytes() == before


def test_no_save_replaces_a_library_that_is_not_open(closed: RekordboxDB, mine: Path) -> None:
    before = mine.read_bytes()

    assert main.sync_lib() == {"status": "error"}
    closed.xml_db.tracks["9"] = {"id": "9", "Title": "New"}  # past the check in add_track
    closed.xml_db._mark_dirty()

    assert not closed.xml_db.flush()
    assert mine.read_bytes() == before


def test_import_into_a_library_that_is_not_open_fails(
    closed: RekordboxDB, mine: Path, tmp_path: Path
) -> None:
    """What the folder watcher calls for every new file, also right after a failed start."""
    before = mine.read_bytes()
    song = tmp_path / "new song.mp3"
    song.write_bytes(b"ID3")

    with pytest.raises(ValueError, match=r"mine\.xml is not open"):
        services.ImportManager.process_import(song, analysis_result={"bpm": 128.0})

    assert mine.read_bytes() == before
    assert song.read_bytes() == b"ID3"


def test_create_playlist_route_says_why(
    closed: RekordboxDB, mine: Path, auth_token: dict[str, str]
) -> None:
    async def _post() -> httpx.Response:
        transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            return await ac.post("/api/playlists/create", json={"name": "New"}, headers=auth_token)

    before = mine.read_bytes()
    r = asyncio.run(_post())

    assert r.status_code == 409, r.text
    assert "library file mine.xml is not open" in r.json()["detail"]  # the name, no path
    assert mine.read_bytes() == before


def test_unload_leaves_no_playlist_an_edit_could_change(db: RekordboxDB) -> None:
    [pid] = [p["ID"] for p in db.playlists if p["Name"] == "Set"]
    db.unload_library()

    assert not db.remove_track_from_playlist(pid, "1")
    assert not db.reorder_playlist_track(pid, "1", 1)
    assert not db.xml_db.pending_save


def test_imports_without_a_library_file_start_one(mine: Path) -> None:
    db = RekordboxDB()
    db.mode = "xml"
    db.xml_db.xml_path = mine

    for title in ("First", "Second"):  # the second save meets the file the first one made
        db.add_track({"TrackID": title, "Title": title, "path": f"C:/m/{title}.mp3"})
        assert db.save()

    assert [t.get("Name") for t in ET.parse(mine).iter("TRACK")] == ["First", "Second"]


def _labelled(path: Path, tag: str, tracks: int, broken: bool = False) -> None:
    """Write ``tracks`` tracks with label "Label<tag>" and album "Album<tag>"."""
    root = ET.Element("DJ_PLAYLISTS", Version="1.0.0")
    collection = ET.SubElement(root, "COLLECTION")
    for i in range(tracks):
        ET.SubElement(
            collection,
            "TRACK",
            TrackID=f"{ord(tag)}{i}",
            Name=f"{tag} {i}",
            Label=f"Label{tag}",
            Album=f"Album{tag}",
            BitRate="bad" if broken and i == tracks - 1 else "320",
            Location=f"file://localhost/C:/m/{tag}{i}.mp3",
        )
    ET.ElementTree(root).write(path, encoding="utf-8")


def _counts(db: RekordboxDB) -> tuple[dict[str, int], dict[str, int]]:
    labels = {row["name"]: row["track_count"] for row in main.get_labels()}
    return labels, {row["name"]: row["track_count"] for row in db.get_all_albums()}


def test_labels_and_albums_follow_the_open_library(
    db: RekordboxDB, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b, broken = (tmp_path / f"{name}.xml" for name in ("a", "b", "broken"))
    _labelled(a, "A", 4)
    _labelled(b, "B", 3)
    _labelled(broken, "C", 2, broken=True)

    assert db.load_library(str(a))
    assert _counts(db) == ({"LabelA": 4}, {"AlbumA": 4})
    assert db.load_library(str(b))
    assert _counts(db) == ({"LabelB": 3}, {"AlbumB": 3})

    # A view that reads while a load runs counts the tracks read so far.
    parse = db.xml_db._parse_track

    def parse_and_read(node: ET.Element, tid: str) -> None:
        parse(node, tid)
        _counts(db)

    monkeypatch.setattr(db.xml_db, "_parse_track", parse_and_read)
    assert not db.load_library(str(broken))
    assert _counts(db) == ({"LabelB": 3}, {"AlbumB": 3})

    db.create_new_library(str(tmp_path / "new.xml"))
    assert _counts(db) == ({}, {})

    assert db.load_library(str(b))
    assert _counts(db) == ({"LabelB": 3}, {"AlbumB": 3})
    db.unload_library()
    assert _counts(db) == ({}, {})
