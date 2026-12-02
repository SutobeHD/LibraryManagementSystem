"""XML mode: the Labels / Albums lists follow track edits and library reloads.

``RekordboxXMLDB.get_all_labels`` / ``get_all_albums`` were ``lru_cache``-d methods,
cleared only by add_track / delete_track. A metadata edit and loading another XML
kept the first rollup: the Labels tab still listed "Label One" after the track was
renamed, and after switching to a second library it listed the first library's
labels (PC probe 2026-12-02 on main 2c7bec1). Found on the parked quality-gate
branch (f20f5e9), fixed here by computing the rollup per call, like live mode.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

# app.database -> app.live_database -> rbox (not installed on Linux CI).
pytest.importorskip("rbox", reason="pyrekordbox not installed on this platform")

from app.database import RekordboxDB

_XML = """<?xml version="1.0" encoding="UTF-8"?>
<DJ_PLAYLISTS Version="1.0.0"><PRODUCT Name="rekordbox" Version="6.8.4" Company="AlphaTheta"/>
<COLLECTION Entries="2">
<TRACK TrackID="1" Name="One" Artist="A" Album="{a1}" Label="{l1}" Location="file://localhost/C:/x/1.mp3"/>
<TRACK TrackID="2" Name="Two" Artist="B" Album="{a2}" Label="{l2}" Location="file://localhost/C:/x/2.mp3"/>
</COLLECTION><PLAYLISTS><NODE Type="0" Name="ROOT" Count="0"/></PLAYLISTS></DJ_PLAYLISTS>
"""


def _write(path: Path, a1: str, a2: str, l1: str, l2: str) -> Path:
    path.write_text(_XML.format(a1=a1, a2=a2, l1=l1, l2=l2), encoding="utf-8")
    return path


def _names(rows: list[dict]) -> list[str]:
    return sorted(r["name"] for r in rows)


@pytest.fixture
def db(tmp_path: Path) -> Iterator[RekordboxDB]:
    facade = RekordboxDB()
    facade.set_mode("xml")
    assert facade.load_library(str(_write(tmp_path / "a.xml", "Alb 1", "Alb 2", "Lab 1", "Lab 2")))
    yield facade
    facade.xml_db.flush()


def test_rollups_follow_a_metadata_edit(db: RekordboxDB) -> None:
    assert _names(db.get_all_albums()) == ["Alb 1", "Alb 2"]
    assert _names(db.get_all_labels()) == ["Lab 1", "Lab 2"]

    assert db.update_tracks_metadata(["1"], {"Album": "New Alb", "Label": "New Lab"})

    assert _names(db.get_all_albums()) == ["Alb 2", "New Alb"]
    assert _names(db.get_all_labels()) == ["Lab 2", "New Lab"]
    label_id = next(r["id"] for r in db.get_all_labels() if r["name"] == "New Lab")
    assert [t["Title"] for t in db.get_tracks_by_label(label_id)] == ["One"]


def test_rollups_follow_loading_another_library(db: RekordboxDB, tmp_path: Path) -> None:
    assert _names(db.get_all_labels()) == ["Lab 1", "Lab 2"]
    second = _write(tmp_path / "b.xml", "Other", "Other", "Other Lab", "Other Lab")

    assert db.load_library(str(second))

    assert _names(db.get_all_albums()) == ["Other"]
    assert _names(db.get_all_labels()) == ["Other Lab"]
    album_id = db.get_all_albums()[0]["id"]
    assert len(db.get_tracks_by_album(album_id)) == 2


def test_add_and_delete_still_update_the_rollups(db: RekordboxDB) -> None:
    tid = db.xml_db.add_track(
        {"TrackID": "3", "Title": "Three", "Album": "Alb 3", "Label": "Lab 3"}
    )
    assert "Alb 3" in _names(db.get_all_albums())
    assert "Lab 3" in _names(db.get_all_labels())

    assert db.xml_db.delete_track(tid)
    assert _names(db.get_all_albums()) == ["Alb 1", "Alb 2"]
    assert _names(db.get_all_labels()) == ["Lab 1", "Lab 2"]
