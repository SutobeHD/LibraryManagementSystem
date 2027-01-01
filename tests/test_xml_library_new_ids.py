"""A new list or track of an XML library never gets an id that is in use.

The ids were the plain milliseconds of a clock that moves in steps of about 15 ms on
Windows: two calls in one step shared an id, a folder became its own parent and the second
track replaced the first.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

# app.database -> app.live_database -> rbox (not installed on Linux CI).
pytest.importorskip("rbox", reason="pyrekordbox not installed on this platform")

import app.database as dbmod
from app.database import RekordboxXMLDB

_NOW_S = 1_800_000_000.0
_NOW_MS = 1_800_000_000_000
_RULES = {
    "LogicalOperator": "all",
    "AutomaticUpdate": "1",
    "conditions": [
        {"Field": "8", "Operator": "0", "ValueLeft": "120", "ValueRight": "130", "ValueUnit": "0"}
    ],
}


@pytest.fixture
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RekordboxXMLDB:
    """An empty XML library; the clock stands still."""
    path = tmp_path / "library.xml"
    path.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<DJ_PLAYLISTS Version="1.0.0">'
        '<COLLECTION/><PLAYLISTS><NODE Type="0" Name="ROOT"/></PLAYLISTS></DJ_PLAYLISTS>',
        encoding="utf-8",
    )
    library = RekordboxXMLDB()
    assert library.load_xml(str(path))
    monkeypatch.setattr(dbmod.time, "time", lambda: _NOW_S)
    return library


def _new_track(tmp_path: Path, name: str) -> dict[str, Any]:
    return {"Title": name, "Artist": "A", "path": str(tmp_path / f"{name}.mp3")}


def _tree(db: RekordboxXMLDB) -> dict[str, tuple[str, str, list[str]]]:
    """Name -> (type, name of the parent, titles of its tracks)."""
    names = {str(p["ID"]): p["Name"] for p in db.playlists}
    return {
        p["Name"]: (
            p["Type"],
            names.get(str(p["ParentID"]), "ROOT"),
            [t["Title"] for t in db.get_playlist_tracks(p["ID"])],
        )
        for p in db.playlists
    }


def test_new_lists_and_tracks_of_one_clock_step_stay_apart(
    db: RekordboxXMLDB, tmp_path: Path
) -> None:
    folder = db.create_playlist("Folder", is_folder=True)["ID"]
    first = db.create_playlist("First", parent_id=folder)["ID"]
    second = db.create_playlist("Second", parent_id=folder)["ID"]
    smart = db.create_smart_playlist("Smart", _RULES, parent_id=folder)["ID"]
    one, two, three = (db.add_track(_new_track(tmp_path, n)) for n in ("One", "Two", "Three"))
    for pid, tid in ((first, one), (first, two), (second, three)):
        assert db.add_track_to_playlist(pid, tid)

    assert [folder, first, second, smart] == [f"pl_{_NOW_MS + i}" for i in range(4)]
    assert [one, two, three] == [str(_NOW_MS + i) for i in range(3)]
    expected = {
        "Folder": ("0", "ROOT", []),
        "First": ("1", "Folder", ["One", "Two"]),
        "Second": ("1", "Folder", ["Three"]),
        "Smart": ("4", "Folder", []),
    }
    assert _tree(db) == expected

    assert db.save_xml()
    again = RekordboxXMLDB()
    assert again.load_xml(db._xml_path)
    assert _tree(again) == expected
    assert sorted(t["Title"] for t in again.tracks.values()) == ["One", "Three", "Two"]


def test_an_id_held_only_by_the_track_lists_is_not_given_again(db: RekordboxXMLDB) -> None:
    db.playlists_tracks[f"pl_{_NOW_MS}"] = []

    assert db.create_playlist("New")["ID"] == f"pl_{_NOW_MS + 1}"


def test_a_handed_in_track_id_is_kept_and_not_given_again(
    db: RekordboxXMLDB, tmp_path: Path
) -> None:
    handed_in = {**_new_track(tmp_path, "Mine"), "TrackID": str(_NOW_MS)}

    assert db.add_track(handed_in) == str(_NOW_MS)
    assert db.add_track(_new_track(tmp_path, "New")) == str(_NOW_MS + 1)
    assert db.tracks[str(_NOW_MS)]["Title"] == "Mine"


def test_an_id_from_a_saved_library_is_not_given_again(db: RekordboxXMLDB, tmp_path: Path) -> None:
    db.add_track(_new_track(tmp_path, "Old"))
    assert db.save_xml()
    again = RekordboxXMLDB()
    assert again.load_xml(db._xml_path)

    again.add_track(_new_track(tmp_path, "New"))

    assert again.save_xml()
    saved = ET.parse(again._xml_path).getroot().findall("COLLECTION/TRACK")
    assert {t.get("TrackID"): t.get("Name") for t in saved} == {
        str(_NOW_MS): "Old",
        str(_NOW_MS + 1): "New",
    }
