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
from app import rekordbox_bridge
from app.database import RekordboxDB, RekordboxXMLDB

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

    assert folder == f"pl_{_NOW_MS}"
    assert one == str(_NOW_MS + 4)  # lists and tracks share one counter
    assert len({folder, first, second, smart}) == 4
    assert all(pid.startswith("pl_") for pid in (first, second, smart))
    assert len({one, two, three}) == 3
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


def test_an_xml_import_adds_every_track(
    db: RekordboxXMLDB, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``import_library`` adds track after track, many in one clock step."""
    names = [f"T{i}" for i in range(300)]
    source = tmp_path / "source.xml"
    source.write_text(
        '<DJ_PLAYLISTS Version="1.0.0"><COLLECTION>'
        + "".join(f'<TRACK Name="{n}" Location="file://localhost/C:/M/{n}.mp3"/>' for n in names)
        + "</COLLECTION></DJ_PLAYLISTS>",
        encoding="utf-8",
    )
    facade = RekordboxDB()
    monkeypatch.setattr(facade, "mode", "xml")
    monkeypatch.setattr(facade, "xml_db", db)
    monkeypatch.setattr(rekordbox_bridge, "db", facade)

    result = rekordbox_bridge.RekordboxBridge.import_library(str(source))

    assert (result["added"], result["errors"]) == (300, [])
    assert sorted(t["Title"] for t in db.tracks.values()) == sorted(names)
    # No gaps: the ids stay far below 2**53, where a JavaScript number stops being exact.
    assert sorted(int(tid) for tid in db.tracks) == list(range(_NOW_MS, _NOW_MS + 300))


def test_many_new_lists_of_one_clock_step_get_consecutive_ids(db: RekordboxXMLDB) -> None:
    ids = [db.create_playlist(f"L{i}")["ID"] for i in range(100)]

    assert ids == [f"pl_{_NOW_MS + i}" for i in range(100)]


def test_a_clock_set_back_does_not_give_an_id_twice(
    db: RekordboxXMLDB, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = db.create_playlist("First")["ID"]
    assert db.delete_playlist(first)
    monkeypatch.setattr(dbmod.time, "time", lambda: _NOW_S - 3600)

    assert db.create_playlist("Second")["ID"] == f"pl_{_NOW_MS + 1}"
