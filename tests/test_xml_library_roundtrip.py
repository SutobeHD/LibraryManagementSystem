"""Saving an XML library loses nothing (``RekordboxXMLDB.load_xml`` / ``_write_xml``).

The save used to write 13 attributes of a track. Play count, year, date added, bit rate and
everything the app does not know were gone after the first edit, playlists that name their
tracks by path came back empty, and a share lost the slashes of its path.
"""

from __future__ import annotations

import ntpath
import posixpath
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from xml.sax.saxutils import quoteattr

import pytest

# app.database -> app.live_database -> rbox (not installed on Linux CI).
pytest.importorskip("rbox", reason="pyrekordbox not installed on this platform")

import app.database as dbmod
from app.database import RekordboxXMLDB

_FULL = {
    "TrackID": "7",
    "Name": "Café & Bar",
    "Artist": "A",
    "Composer": "Co",
    "Album": "Al",
    "Grouping": "Peak",
    "Genre": "Techno",
    "Kind": "MP3 File",
    "Size": "9123456",
    "TotalTime": "301",
    "DiscNumber": "1",
    "TrackNumber": "4",
    "Year": "2019",
    "AverageBpm": "128.00",
    "DateAdded": "2021-03-04",
    "BitRate": "320",
    "SampleRate": "44100",
    "Comments": "c",
    "PlayCount": "42",
    "Rating": "204",
    "Location": "file://localhost/C:/M/%C3%BC%20%26%20x.mp3",
    "Remixer": "R",
    "Tonality": "8A",
    "Label": "L",
    "Mix": "Extended",
    "Colour": "0xFF0000",
    "ColorID": "2",
    "Lyricist": "Ly",
    "Subtitle": "S",
    "ISRC": "DEA123456789",
    "SomethingNew": "keep me",
}


def _element(tag: str, attrs: dict[str, str], inner: str = "") -> str:
    text = " ".join(f"{k}={quoteattr(v)}" for k, v in attrs.items())
    return f"<{tag} {text}>{inner}</{tag}>"


def _track(tid: str | None, location: str = "", **attrs: str) -> str:
    known = {"TrackID": tid} if tid is not None else {}
    return _element("TRACK", {**known, "Name": f"T{tid}", "Location": location, **attrs})


def _library(tmp_path: Path, tracks: str, playlists: str = "", before: str = "") -> Path:
    path = tmp_path / "library.xml"
    path.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<DJ_PLAYLISTS Version="1.0.0">\n  '
        f"{before}\n  <COLLECTION>{tracks}</COLLECTION>\n"
        f'<PLAYLISTS><NODE Type="0" Name="ROOT">{playlists}</NODE></PLAYLISTS></DJ_PLAYLISTS>',
        encoding="utf-8",
    )
    return path


def _open(path: Path) -> RekordboxXMLDB:
    db = RekordboxXMLDB()
    assert db.load_xml(str(path))
    return db


def _saved(db: RekordboxXMLDB) -> ET.Element:
    assert db.save_xml()
    return ET.parse(db._xml_path).getroot()


def _attrs(root: ET.Element) -> list[dict[str, str]]:
    return [dict(t.attrib) for t in root.iterfind("COLLECTION/TRACK")]


def _keys(root: ET.Element, playlist: str) -> list[str | None]:
    return [t.get("Key") for t in root.findall(f".//NODE[@Name='{playlist}']/TRACK")]


def _ids(db: RekordboxXMLDB, playlist: str) -> list[str]:
    [node] = [p for p in db.playlists if p["Name"] == playlist]
    return [t["id"] for t in db.get_playlist_tracks(node["ID"])]


def _pid(db: RekordboxXMLDB, playlist: str) -> str:
    [node] = [p for p in db.playlists if p["Name"] == playlist]
    return node["ID"]


def _on(monkeypatch: pytest.MonkeyPatch, system: str) -> None:
    """Paths of ``app.database`` as on Windows or Linux; no file access while it is on."""
    windows = system == "windows"
    fake = SimpleNamespace(
        name="nt" if windows else "posix",
        sep="\\" if windows else "/",
        path=ntpath if windows else posixpath,
    )
    monkeypatch.setattr(dbmod, "os", fake)


def test_an_edited_title_changes_only_the_title(tmp_path: Path) -> None:
    beats = '<TEMPO Inizio="0.1" Bpm="128.0" Metro="4/4" Battito="1"/>'
    db = _open(_library(tmp_path, _element("TRACK", _FULL, beats)))
    db.tracks["7"]["Title"] = "New"

    root = _saved(db)

    assert _attrs(root) == [{**_FULL, "Name": "New"}]
    assert [t.get("Bpm") for t in root.iter("TEMPO")] == ["128.0"]


def test_the_second_save_writes_the_same_bytes_and_a_load_the_same_library(tmp_path: Path) -> None:
    path = _library(
        tmp_path,
        _element("TRACK", _FULL)
        + _track("8", "file://localhost/C:/M/raw ü.mp3")
        + _track("9", "file://localhost//nas/share/b.mp3")
        + _track("7", "file://localhost/C:/M/double.mp3"),
        _element("NODE", {"Name": "Set", "Type": "1"}, '<TRACK Key="7"/><TRACK Key="7"/>'),
        '<PRODUCT Name="rekordbox" Version="7.2.10" Company="AlphaTheta"/>',
    )
    first = _open(path)
    _saved(first)
    once = path.read_bytes()
    second = _open(path)
    _saved(second)

    assert path.read_bytes() == once
    assert second.tracks == first.tracks
    assert _ids(second, "Set") == _ids(first, "Set") == ["7", "7"]


def test_an_attribute_the_file_lacks_is_not_invented(tmp_path: Path) -> None:
    db = _open(_library(tmp_path, '<TRACK TrackID="1" Name="A"/>'))
    db.tracks["1"]["Genre"] = "House"

    assert _attrs(_saved(db)) == [{"TrackID": "1", "Name": "A", "Genre": "House"}]


def test_values_the_app_changed_win(tmp_path: Path) -> None:
    db = _open(_library(tmp_path, _element("TRACK", _FULL)))
    db.tracks["7"].update(
        PlayCount=43, ReleaseYear=0, BPM=130.5, Remixer="", path="C:/N/50%41 x.mp3"
    )

    [track] = _attrs(_saved(db))

    changed = {"PlayCount": "43", "Year": "0", "AverageBpm": "130.5", "Remixer": ""}
    assert track == {**_FULL, **changed, "Location": "file://localhost/C:/N/50%2541%20x.mp3"}


@pytest.mark.parametrize(
    ("color_id", "colour"), [("5", "0x00FF00"), (5, "0x00FF00"), ("0", None), (None, None)]
)
def test_a_new_colour_replaces_both_notations(
    tmp_path: Path, color_id: Any, colour: str | None
) -> None:
    db = _open(_library(tmp_path, _element("TRACK", _FULL)))
    db.tracks["7"]["ColorID"] = color_id

    [track] = _attrs(_saved(db))

    assert (track["ColorID"], track.get("Colour")) == (str(color_id or 0), colour)


def test_a_new_track_gets_what_the_import_knows(tmp_path: Path) -> None:
    db = _open(_library(tmp_path, ""))
    new = {"id": "5", "Title": "N", "path": "C:/M/n.mp3", "Bitrate": 320, "SampleRate": 48000}
    db.add_track({**new, "StockDate": "2026-12-26 10:11:12", "PlayCount": 0})

    [track] = _attrs(_saved(db))

    assert (track["BitRate"], track["SampleRate"]) == ("320", "48000")
    assert track["DateAdded"] == "2026-12-26"
    assert not {"PlayCount", "Year", "Composer", "Mix"} & set(track)


def test_the_file_attributes_are_not_in_the_track_dict(tmp_path: Path) -> None:
    """The routes send whole track dicts to the UI."""
    db = _open(_library(tmp_path, _element("TRACK", _FULL)))

    assert "SomethingNew" not in db.tracks["7"]
    assert "keep me" not in str(dict(db.tracks["7"]))


def test_product_and_root_attributes_stay_and_leave_with_the_library(tmp_path: Path) -> None:
    product = '<PRODUCT Name="rekordbox" Version="7.2.10" Company="AlphaTheta"/>'
    path = _library(tmp_path, _track("1"), before=product)
    path.write_text(path.read_text("utf-8").replace('Version="1.0.0"', 'Version="1,0,0"'), "utf-8")
    db = _open(path)

    root = _saved(db)

    assert root.attrib == {"Version": "1,0,0"}
    assert [e.tag for e in root] == ["PRODUCT", "COLLECTION", "PLAYLISTS"]
    assert root[0].attrib == {"Name": "rekordbox", "Version": "7.2.10", "Company": "AlphaTheta"}

    db.start_empty(tmp_path / "new.xml", None)
    assert [e.tag for e in _saved(db)] == ["COLLECTION", "PLAYLISTS"]


# --- Location --------------------------------------------------------------

_WINDOWS_PATHS = [
    ("C:\\M\\50%41 x.mp3", "file://localhost/C:/M/50%2541%20x.mp3"),
    ("C:\\M\\ü #1 & [a].mp3", "file://localhost/C:/M/%C3%BC%20%231%20%26%20%5Ba%5D.mp3"),
    ("\\\\nas\\share\\b.mp3", "file://localhost//nas/share/b.mp3"),
    ("soundcloud:tracks\\42", "file://localhost/soundcloud:tracks/42"),
]
_POSIX_PATHS = [
    ("/home/me/50%41 x.mp3", "file://localhost/home/me/50%2541%20x.mp3"),
    ("/home/me/a\\b.mp3", "file://localhost/home/me/a%5Cb.mp3"),
    ("C:/M/a b.mp3", "file://localhost/C:/M/a%20b.mp3"),
]


@pytest.mark.parametrize(
    ("system", "path", "location"),
    [("windows", *c) for c in _WINDOWS_PATHS] + [("linux", *c) for c in _POSIX_PATHS],
)
def test_a_path_survives_save_and_load(
    monkeypatch: pytest.MonkeyPatch, system: str, path: str, location: str
) -> None:
    db = RekordboxXMLDB()
    _on(monkeypatch, system)

    assert dbmod._location_attr(path) == location
    assert db._decode_path(location) == path


@pytest.mark.parametrize(
    ("system", "location", "path"),
    [
        ("windows", "file://localhost/C:/M/a b ü.mp3", "C:\\M\\a b ü.mp3"),  # older versions
        ("windows", "file:///C:/M/a%20b.mp3", "C:\\M\\a b.mp3"),
        ("windows", "file://C:/M/a.mp3", "C:\\M\\a.mp3"),
        ("windows", "C:/M/a.mp3", "C:\\M\\a.mp3"),
        ("windows", "file://localhost/C:/M/100%%20x.mp3", "C:\\M\\100% x.mp3"),
        ("windows", "file://nas/share/b.mp3", "\\\\nas\\share\\b.mp3"),
        ("windows", "file:////nas/share/b.mp3", "\\\\nas\\share\\b.mp3"),
        ("linux", "file://localhost/home/me/a%20b.mp3", "/home/me/a b.mp3"),
        ("linux", "file://localhost//home/me/a.mp3", "/home/me/a.mp3"),
        ("linux", "file:///home/me/a.mp3", "/home/me/a.mp3"),
        ("linux", "/home/me/a.mp3", "/home/me/a.mp3"),
        ("linux", "file://localhost/C:/M/a.mp3", "C:/M/a.mp3"),
    ],
)
def test_locations_of_older_versions_and_rekordbox_load(
    monkeypatch: pytest.MonkeyPatch, system: str, location: str, path: str
) -> None:
    db = RekordboxXMLDB()
    _on(monkeypatch, system)

    assert db._decode_path(location) == path


def test_only_a_location_rekordbox_cannot_read_is_rewritten(tmp_path: Path) -> None:
    kept = ["file://localhost/C:/M/a's%20(1)%2c.mp3", "file://localhost/C:/M/%E4.mp3", ""]
    raw = "file://localhost/C:/M/ü 1.mp3"
    tracks = "".join(_track(str(i), loc) for i, loc in enumerate([*kept, raw], 1))

    saved = [t["Location"] for t in _attrs(_saved(_open(_library(tmp_path, tracks))))]

    assert saved == [*kept, "file://localhost/C:/M/%C3%BC%201.mp3"]


# --- Playlists -------------------------------------------------------------


def _playlist(name: str, *keys: str, **attrs: str) -> str:
    entries = "".join(_element("TRACK", {"Key": k}) for k in keys)
    return _element("NODE", {"Name": name, "Type": "1", **attrs}, entries)


def test_a_playlist_that_names_its_tracks_by_path_is_filled(tmp_path: Path) -> None:
    a, b = "file://localhost/C:/M/%C3%BC%20a.mp3", "file://localhost/C:/M/b.mp3"
    playlist = _playlist("Set", b, "file://localhost/C:/M/ü a.mp3", b, "", KeyType="1")
    path = _library(tmp_path, _track("1", a) + _track("2", b) + _track("3"), playlist)

    root = _saved(_open(path))

    assert _keys(root, "Set") == ["2", "1", "2"]
    [node] = root.findall(".//NODE[@Name='Set']")
    assert (node.get("KeyType"), node.get("Entries")) == ("0", "3")
    assert _ids(_open(path), "Set") == ["2", "1", "2"]


def test_repeated_entries_stay_and_edits_take_one(tmp_path: Path) -> None:
    tracks = "".join(_track(i) for i in "123")
    db = _open(_library(tmp_path, tracks, _playlist("Set", "1", "2", "1", "3", "1")))
    assert _ids(db, "Set") == ["1", "2", "1", "3", "1"]

    assert db.reorder_playlist_track(_pid(db, "Set"), "3", 0)
    assert _ids(db, "Set") == ["3", "1", "2", "1", "1"]
    assert db.remove_track_from_playlist(_pid(db, "Set"), "1")
    assert _keys(_saved(db), "Set") == ["3", "2", "1", "1"]
    assert db.delete_track("1")
    assert _keys(_saved(db), "Set") == ["3", "2"]
    assert not db.remove_track_from_playlist(_pid(db, "Set"), "1")


def test_tracks_that_share_an_id_are_all_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    notices: list[str] = []
    monkeypatch.setattr(dbmod, "add_notice", lambda _kind, message, *_: notices.append(message))
    names = [("4", "first"), ("4", "second"), ("9", "other"), (None, "none"), ("4", "third")]
    tracks = "".join(_track(tid, Name=name) for tid, name in names)
    # "12": an entry whose track is gone; a new id must not bring it back.
    path = _library(tmp_path, tracks, _playlist("Set", "4", "12", "9"))
    db = _open(path)

    assert {tid: t["Title"] for tid, t in db.tracks.items()} == {
        "4": "first",
        "13": "second",
        "9": "other",
        "14": "none",
        "15": "third",
    }
    assert [t["id"] for t in db.tracks.values()] == list(db.tracks)
    assert _ids(db, "Set") == ["4", "9"]
    [message] = notices
    assert message.startswith("3 track(s) in library.xml")

    _saved(db)
    _open(path)
    assert len(notices) == 1, "the saved file has no doubled id"
