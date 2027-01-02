"""Saving an XML library loses nothing (``RekordboxXMLDB.load_xml`` / ``_write_xml``).

The save used to write 13 attributes of a track. Play count, year, date added, bit rate and
everything the app does not know were gone after the first edit, playlists that name their
tracks by path came back empty, and a share lost the slashes of its path.
"""

from __future__ import annotations

import ntpath
import posixpath
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from xml.sax.saxutils import quoteattr

import pytest

# app.database -> app.live_database -> rbox (not installed on Linux CI).
pytest.importorskip("rbox", reason="pyrekordbox not installed on this platform")

import app.database as dbmod
from app import rekordbox_bridge, services
from app.database import RekordboxDB, RekordboxXMLDB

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


def test_an_imported_file_gets_the_day_of_the_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Through ``process_import``: its track data names no date."""
    db = RekordboxDB()
    db.mode = "xml"
    db.xml_db = _open(_library(tmp_path, ""))
    monkeypatch.setattr(services, "db", db)
    monkeypatch.setattr(rekordbox_bridge, "db", db)
    monkeypatch.setattr(services, "REKORDBOX_ROOT", tmp_path / "Pioneer" / "rekordbox")
    monkeypatch.setattr("app.audio_tags.read_tags", lambda p: {"title": "T"})
    monkeypatch.setattr(services.SettingsManager, "load", lambda: {"write_tags_to_files": False})
    monkeypatch.setattr(
        "app.library_format_swap._probe_row_audio",
        lambda p: {"bit_rate": 705, "sample_rate": 44100, "bit_depth": 16},
    )
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"RIFF")
    analysis = {"status": "ok", "bpm": 128.0, "key": "Am", "duration": 60.0, "beats": []}
    days = {date.today().isoformat()}

    services.ImportManager.process_import(audio, analysis_result=analysis)

    days.add(date.today().isoformat())  # midnight in between
    [track] = _attrs(_saved(db.xml_db))
    assert track["DateAdded"] in days
    assert (track["BitRate"], track["SampleRate"]) == ("705", "44100")


@pytest.mark.parametrize(
    ("given", "saved"),
    [
        ({"DateAdded": "2024-05-01"}, "2024-05-01"),  # a rendered edit
        ({"StockDate": "2023-01-02", "DateAdded": "2024-05-01"}, "2023-01-02"),
    ],
)
def test_a_date_the_new_track_brings_is_kept(
    tmp_path: Path, given: dict[str, str], saved: str
) -> None:
    db = _open(_library(tmp_path, ""))
    db.add_track({"TrackID": "1", "Title": "N", "path": "C:/M/n.mp3", **given})

    assert [t["DateAdded"] for t in _attrs(_saved(db))] == [saved]


# --- Cues, beats and playlist nodes ----------------------------------------

_MARKS = [
    {"Name": "", "Type": "0", "Start": "1.250", "Num": "-1"},
    {"Name": "In", "Type": "0", "Start": "2", "Num": "0", "Red": "40", "Green": "226", "Blue": "0"},
    {"Name": "", "Type": "4", "Start": "3.0", "End": "0.000", "Num": "-1", "Future": "x"},
    {"Type": "0", "Start": "4.0", "End": "", "Red": ""},
]
_TEMPOS = [
    {"Inizio": "0.1", "Bpm": "128.0", "Metro": "4/4", "Battito": "1"},
    {"Inizio": "9.1", "Bpm": "130.00", "Metro": "4/4", "Battito": "2", "Future": "y"},
    {"Inizio": "19.1", "Bpm": "131.0"},
]


def _marked(tmp_path: Path) -> RekordboxXMLDB:
    inner = [_element("TEMPO", t) for t in _TEMPOS] + [_element("POSITION_MARK", m) for m in _MARKS]
    return _open(_library(tmp_path, _element("TRACK", _FULL, "".join(inner))))


def _children(root: ET.Element, tag: str) -> list[dict[str, str]]:
    return [dict(e.attrib) for e in root.iter(tag)]


def test_cues_and_beats_stay_as_the_file_had_them(tmp_path: Path) -> None:
    db = _marked(tmp_path)
    db.tracks["7"]["Title"] = "New"

    root = _saved(db)

    assert _children(root, "POSITION_MARK") == _MARKS
    assert _children(root, "TEMPO") == _TEMPOS


def test_an_edited_or_new_cue_is_written_with_what_the_app_knows(tmp_path: Path) -> None:
    db = _marked(tmp_path)
    marks = db.tracks["7"]["positionMarks"]
    marks[0].update(Start=1.5, Red=255, Green=0, Blue=0)
    del marks[2]["End"]
    marks.append({"Name": "New", "Start": 5.0, "Num": 1, "Red": 9})
    marks.append({"Name": "Bare", "Start": 6.0})
    db.tracks["7"]["beatGrid"][1]["bpm"] = 125.0

    root = _saved(db)

    red = {"Red": "255", "Green": "0", "Blue": "0"}
    loop = {k: v for k, v in _MARKS[2].items() if k != "End"}
    assert _children(root, "POSITION_MARK") == [
        {**_MARKS[0], "Start": "1.5", **red},
        _MARKS[1],
        loop,
        _MARKS[3],
        {"Name": "New", "Type": "0", "Start": "5.0", "Num": "1", **red, "Red": "9"},
        {"Name": "Bare", "Type": "0", "Start": "6.0", "Num": "-1"},
    ]
    assert _children(root, "TEMPO") == [_TEMPOS[0], {**_TEMPOS[1], "Bpm": "125.0"}, _TEMPOS[2]]


def test_importing_the_same_xml_finds_no_changed_cue(
    tmp_path: Path,
) -> None:
    """The import compares its cue dicts with those of the library."""
    db = _marked(tmp_path)
    row = rekordbox_bridge._import_row(ET.parse(db._xml_path).find("COLLECTION/TRACK"), "xml")

    assert row["positionMarks"] == db.tracks["7"]["positionMarks"]


def test_unknown_attributes_of_playlist_nodes_stay(tmp_path: Path) -> None:
    inner = _element("NODE", {"Name": "Set", "Type": "1", "Future": "p"}, '<TRACK Key="1"/>')
    smart = _element("NODE", {"Name": "Smart", "Type": "4", "Future": "s"})
    folder = _element("NODE", {"Name": "F", "Type": "0", "Future": "f"}, inner + smart)
    path = _library(tmp_path, _track("1"), folder)
    text = path.read_text("utf-8").replace('Name="ROOT"', 'Name="ROOT" Future="r"')
    path.write_text(text, "utf-8")
    db = _open(path)
    assert db.rename_playlist(_pid(db, "Set"), "Renamed")

    nodes = {n.get("Name"): n.get("Future") for n in _saved(db).iter("NODE")}

    assert nodes == {"ROOT": "r", "F": "f", "Renamed": "p", "Smart": "s"}
    assert "Future" not in str(db.get_playlist_tree())
    db.start_empty(tmp_path / "new.xml", None)
    assert [n.get("Future") for n in _saved(db).iter("NODE")] == [None]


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
    ("soundcloud:tracks/9", "file://localhost/soundcloud:tracks/9"),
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
        ("linux", "file://localhost/tidal:12345", "tidal:12345"),
        ("windows", "file://localhost/soundcloud:tracks/9", "soundcloud:tracks\\9"),
    ],
)
def test_locations_of_older_versions_and_rekordbox_load(
    monkeypatch: pytest.MonkeyPatch, system: str, location: str, path: str
) -> None:
    db = RekordboxXMLDB()
    _on(monkeypatch, system)

    assert db._decode_path(location) == path


@pytest.mark.parametrize(
    ("location", "saved"),
    [
        ("file://localhost/C:/M/a's%20(1)%2c.mp3", None),
        ("file://localhost/C:/M/%E4.mp3", None),
        ("", None),
        ("https://x.y/a%20b?c=1&d", None),
        ("file://localhost/C:/M/ü 1.mp3", "file://localhost/C:/M/%C3%BC%201.mp3"),
        ("file://localhost/C:\\M\\a b.mp3", "file://localhost/C:/M/a%20b.mp3"),
        ("file://localhost/C:/M/%E4 ü.mp3", "file://localhost/C:/M/%E4%20%C3%BC.mp3"),
        ("file://localhost/C:/M/100%%20x.mp3", "file://localhost/C:/M/100%25%20x.mp3"),
        # A path of the other system: rebuilt from the decoded path it lost its start.
        ("file://localhost/Users/me/ü x.mp3", "file://localhost/Users/me/%C3%BC%20x.mp3"),
        ("https://x.y/a b", "https://x.y/a%20b"),
        ("C:/M/a b.mp3", "file://localhost/C:/M/a%20b.mp3"),
        ("file:///C:/M/a b.mp3", "file://localhost/C:/M/a%20b.mp3"),
    ],
)
def test_only_a_location_rekordbox_cannot_read_is_rewritten(
    tmp_path: Path, location: str, saved: str | None
) -> None:
    def decoded(library: RekordboxXMLDB) -> str:
        # Linux reads "C:\\M" and "/C:/M" as they stand; saved, both are "C:/M".
        return library.tracks["1"]["path"].replace("\\", "/").lstrip("/")

    path = _library(tmp_path, _track("1", location))
    db = _open(path)
    before = decoded(db)

    assert [t["Location"] for t in _attrs(_saved(db))] == [location if saved is None else saved]
    assert decoded(_open(path)) == before


# --- Playlists -------------------------------------------------------------


def _playlist(name: str, *keys: str, **attrs: str) -> str:
    entries = "".join(_element("TRACK", {"Key": k}) for k in keys)
    return _element("NODE", {"Name": name, "Type": "1", **attrs}, entries)


def test_a_playlist_that_names_its_tracks_by_path_is_filled(tmp_path: Path) -> None:
    a, b = "file://localhost/C:/M/%C3%BC%20a.mp3", "file://localhost/C:/M/b.mp3"
    playlist = _playlist("Set", b, "file://localhost/C:/M/ü a.mp3", b, "", KeyType="1")
    path = _library(tmp_path, _track("1", a) + _track("2", b) + _track("3"), playlist)

    db = _open(path)
    root = _saved(db)

    assert db._by_path is None, "it would keep the tracks alive after an unload"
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


# ── ids made from the clock ─────────────────────────────────────────────────────


@pytest.fixture
def stopped_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Everything happens in one step of the clock (15.6 ms on Windows)."""
    clock = SimpleNamespace(time=lambda: 1_800_000_000.0, monotonic=time.monotonic)
    monkeypatch.setattr(dbmod, "time", clock)


def test_each_label_list_is_saved_with_its_own_tracks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stopped_clock: None
) -> None:
    """The folder and all lists had one id and one track list; each new list emptied it."""
    want = {f"L{n}": [str(10 * n + i) for i in range(5)] for n in range(1, 5)}
    tracks = "".join(_track(tid, Label=label) for label, tids in want.items() for tid in tids)
    db = RekordboxDB()
    db.mode = "xml"
    db.xml_db = _open(_library(tmp_path, tracks))
    monkeypatch.setattr(services, "db", db)

    report = services.LibraryTools.generate_smart_playlists(label_threshold=5)

    assert (report["ok"], report["labels_created"]) == (True, 4)
    nodes = {p["Name"]: p for p in db.xml_db.playlists}
    assert len({p["ID"] for p in nodes.values()}) == len(nodes) == 6
    assert {nodes[label]["ParentID"] for label in want} == {nodes["By Label"]["ID"]}
    root = _saved(db.xml_db)
    assert {label: _keys(root, label) for label in want} == want
    assert db.xml_db.delete_playlist(nodes["Auto Playlists"]["ID"])
    assert db.xml_db.playlists == []


def test_the_id_of_a_deleted_list_is_not_given_out_again(
    tmp_path: Path, stopped_clock: None
) -> None:
    """A page that still shows the deleted list would edit the new one."""
    db = _open(_library(tmp_path, ""))
    gone = db.create_playlist("gone")["ID"]
    assert db.delete_playlist(gone)

    made = [db.create_smart_playlist("smart", {}), db.create_folder("F"), db.create_playlist("P")]

    assert len({gone, *(node["ID"] for node in made)}) == 4


def test_threads_never_get_the_same_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stopped_clock: None
) -> None:
    """Create routes and the two import workers take no lock: the library's methods do."""
    db = _open(_library(tmp_path, ""))

    def slow_miss(_id: str) -> None:
        time.sleep(0.005)  # the other threads get their turn between counting and answering

    class SlowTracks(dict):
        get = staticmethod(slow_miss)

    monkeypatch.setattr(db, "find_playlist", slow_miss)
    db.tracks = SlowTracks()
    with ThreadPoolExecutor(4) as pool:
        lists = list(pool.map(db.create_playlist, [f"P{n}" for n in range(12)]))
        tracks = list(pool.map(db.add_track, [{"Title": f"T{n}"} for n in range(12)]))

    assert len({node["ID"] for node in lists}) == 12
    assert len(set(tracks)) == len(db.tracks) == 12


def test_new_tracks_of_one_import_are_all_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stopped_clock: None
) -> None:
    """They had one id, so each replaced the one before it."""
    db = RekordboxDB()
    db.mode = "xml"
    taken = "1800000000001"  # given out by the app earlier, in the file since
    db.xml_db = _open(_library(tmp_path, _track(taken, "file://localhost/C:/M/old.mp3")))
    monkeypatch.setattr(rekordbox_bridge, "db", db)
    (tmp_path / "other").mkdir()
    names = ["a", "b", "c"]
    new = "".join(_track(n, f"file://localhost/C:/M/{n}.mp3") for n in names)

    result = rekordbox_bridge.RekordboxBridge.import_library(str(_library(tmp_path / "other", new)))

    assert (result["added"], result["errors"]) == (3, [])
    saved = {t["Name"]: t["TrackID"] for t in _attrs(_saved(db.xml_db))}
    assert set(saved) == {f"T{taken}", "Ta", "Tb", "Tc"}
    assert len(set(saved.values())) == 4
