"""Loading an XML library is all or nothing (``RekordboxXMLDB.load_xml``).

A number Python refuses (``BitRate="320.0"``) stops a load halfway. The tracks read until
then used to stay in memory, bound to the new file, and the next save wrote them over it.
A load that worked kept the playlist entries of the library before it and saved them into
a playlist of the same name.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from app import main
from app.database import RekordboxDB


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
