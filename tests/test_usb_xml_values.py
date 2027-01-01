"""PIONEER/rekordbox.xml on the stick: stars, genre and colour as Rekordbox reads them.

Both TRACK writers (live master.db and XML library) and the star scale the XML library
hands to the stick databases.
"""

from __future__ import annotations

import sys
import types
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import library_source, usb_manager
from app.library_source import XmlLibrarySource
from app.usb_manager import UsbSyncEngine, _xml_colour_attr
from app.usb_metadata_sync import row_values


class _MasterDb:
    """The read surface `_sync_library_legacy` uses, with call counts."""

    def __init__(self, contents: list) -> None:
        self.calls: Counter[str] = Counter()
        self._contents = contents

    def get_contents(self) -> list:
        return self._contents

    def get_artists(self) -> list:
        return []

    def get_albums(self) -> list:
        return []

    def get_keys(self) -> list:
        return [SimpleNamespace(id="k1", name="Dbm")]

    def get_genres(self) -> list:
        self.calls["get_genres"] += 1
        return [
            SimpleNamespace(id="g1", name="Tech\x13 House & Co"),
            SimpleNamespace(id="g2", name=None),
        ]

    def get_genre_by_id(self, _ident: str) -> None:
        self.calls["get_genre_by_id"] += 1


def _row(tmp_path: Path, tid: str, **values: object) -> SimpleNamespace:
    base = {
        "id": tid,
        "title": f"T{tid}",
        "artist_id": None,
        "album_id": None,
        "genre_id": None,
        "key_id": None,
        "length": 300,
        "bpm": 12800,
        "rating": 0,
        "color_id": None,
        "commnt": "",
        "folder_path": str(tmp_path / f"t{tid}.mp3"),
        "file_name_l": f"t{tid}.mp3",
    }
    return SimpleNamespace(**{**base, **values})


@pytest.fixture
def engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> UsbSyncEngine:
    monkeypatch.setattr(usb_manager.time, "sleep", lambda _s: None)
    usb = tmp_path / "usb"
    (usb / "PIONEER").mkdir(parents=True)
    return UsbSyncEngine(str(tmp_path / "master.db"), str(usb))


def _sync(engine: UsbSyncEngine) -> dict[str, ET.Element]:
    events = list(engine._sync_library_legacy({"drive": str(engine.usb_root)}, None))
    assert events[-1]["stage"] == "complete", events[-1]
    root = ET.parse(engine.usb_pioneer / "rekordbox.xml").getroot()
    return {str(t.get("TrackID")): t for t in root.iterfind("COLLECTION/TRACK")}


@pytest.fixture
def live(monkeypatch: pytest.MonkeyPatch):
    def install(contents: list) -> _MasterDb:
        db = _MasterDb(contents)
        fake = types.ModuleType("rbox")
        fake.MasterDb = lambda _path: db  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "rbox", fake)
        return db

    return install


# ── live writer ──────────────────────────────────────────────────────────


def test_live_rating_counts_51_per_star(engine, live, tmp_path) -> None:
    values = [0, 1, 2, 3, 4, 5, None, ""]
    live([_row(tmp_path, str(i), rating=v) for i, v in enumerate(values)])

    got = _sync(engine)

    assert [got[str(i)].get("Rating") for i in range(len(values))] == [
        "0",
        "51",
        "102",
        "153",
        "204",
        "255",
        "0",
        "0",
    ]


def test_live_values_kept_on_the_stick_are_written_on_the_same_scale(
    engine, live, tmp_path
) -> None:
    """The overlay holds the stick's stars and colour id, not XML values."""
    live([_row(tmp_path, str(i), rating=1, color_id="2") for i in (1, 2, 3)])
    engine.metadata_overlay = {"1": {"rating": 3, "color_id": 5}, "2": {"rating": 0, "color_id": 0}}

    got = _sync(engine)

    assert {k: (t.get("Rating"), t.get("Colour")) for k, t in got.items()} == {
        "1": ("153", "0x00FF00"),
        "2": ("0", None),
        "3": ("51", "0xFF0000"),
    }


def test_live_genre_is_the_name_from_one_bulk_query(engine, live, tmp_path) -> None:
    ids = {"1": "g1", "2": "g2", "3": "gone", "4": None, "5": ""}
    db = live([_row(tmp_path, tid, genre_id=gid) for tid, gid in ids.items()])

    got = _sync(engine)

    assert {k: t.get("Genre") for k, t in got.items()} == {
        "1": "Tech House & Co",
        "2": "",
        "3": "",
        "4": "",
        "5": "",
    }
    assert db.calls == {"get_genres": 1}


def test_live_colour_only_where_one_is_set(engine, live, tmp_path) -> None:
    ids = {"1": "1", "2": 8, "3": 0, "4": "0", "5": 9, "6": None, "7": "", "8": "x"}
    live([_row(tmp_path, tid, color_id=cid) for tid, cid in ids.items()])

    got = _sync(engine)

    assert {k: t.get("Colour") for k, t in got.items() if "Colour" in t.attrib} == {
        "1": "0xFF007F",
        "2": "0x660099",
    }


def test_live_bpm_and_key_stay_and_the_contents_view_reads_them(
    engine, live, tmp_path, monkeypatch
) -> None:
    live([_row(tmp_path, "1", key_id="k1")])

    row = _sync(engine)["1"]

    assert (row.get("AverageBpm"), row.get("Tonality")) == ("128.00", "Dbm")
    assert "PlayCount" not in row.attrib  # the play-count diff reads this file
    monkeypatch.setattr(
        usb_manager.UsbDetector,
        "scan",
        lambda *_a, **_k: [{"device_id": "d1", "drive": str(engine.usb_root)}],
    )
    view = usb_manager.UsbProfileManager.get_usb_contents("d1")["library_legacy_flat"]
    assert [(t["BPM"], t["Key"]) for t in view] == [(12800, "Dbm")]


def test_colour_table_is_the_one_of_the_xml_library() -> None:
    from app.database import _COLOURS

    assert {str(i): _xml_colour_attr(i).get("Colour") for i in range(1, 9)} == _COLOURS


# ── XML library ──────────────────────────────────────────────────────────


def _xml_source(tracks: dict[str, dict]) -> XmlLibrarySource:
    return XmlLibrarySource(SimpleNamespace(tracks=tracks, playlists=[], playlists_tracks={}))


@pytest.mark.parametrize(
    ("stored", "stars"),
    [
        (0, 0),
        (51, 1),
        (102, 2),
        (153, 3),
        (204, 4),
        (255, 5),
        ("153", 3),
        (1, 1),
        (3, 3),
        (5, 5),
        (999, 5),
        (-1, 0),
        (None, 0),
        ("", 0),
        ("n/a", 0),
    ],
)
def test_xml_library_rating_becomes_stars(stored: object, stars: int) -> None:
    track = _xml_source({"1": {"Rating": stored}}).get_track("1")
    assert track is not None
    assert track["rating"] == stars
    # what the metadata sync compares; exportLibrary.db clamps the same way
    assert row_values(track["rating"], None, None)["ratings"] == stars


def test_xml_library_writer_rating_and_colour(tmp_path, monkeypatch, engine) -> None:
    source = _xml_source(
        {
            "1": {"Rating": 153, "ColorID": "3", "BPM": 128.0, "Key": "8A", "Genre": "House"},
            "2": {"Rating": 3, "ColorID": 7},  # saved by the app's track table
            "3": {"Rating": None, "ColorID": None},
            "4": {"Rating": 255, "ColorID": "12"},
        }
    )
    for tid, track in source.db.tracks.items():
        track.update(Title=f"T{tid}", path=str(tmp_path / f"t{tid}.mp3"))
    monkeypatch.setattr(library_source, "from_db", lambda _db: source)
    engine.local_path = tmp_path / "library.xml"

    got = _sync(engine)

    assert {k: (t.get("Rating"), t.get("Colour")) for k, t in got.items()} == {
        "1": ("153", "0xFFA500"),
        "2": ("153", "0x0000FF"),
        "3": ("0", None),
        "4": ("255", None),
    }
    assert (got["1"].get("AverageBpm"), got["1"].get("Tonality"), got["1"].get("Genre")) == (
        "128.00",
        "8A",
        "House",
    )


# ── characters XML 1.0 cannot hold ───────────────────────────────────────


@pytest.mark.parametrize("mode", ["live", "xml"])
def test_broken_characters_do_not_break_rekordbox_xml(
    tmp_path, monkeypatch, engine, live, mode
) -> None:
    title = "A\ufffeB\uffffC\ud83dD \U0001f3a7 \ufffd"
    if mode == "live":
        live([_row(tmp_path, "1", title=title), _row(tmp_path, "2")])
    else:
        source = _xml_source({"1": {"Title": title}, "2": {"Title": "T2"}})
        for tid, track in source.db.tracks.items():
            track["path"] = str(tmp_path / f"t{tid}.mp3")
        monkeypatch.setattr(library_source, "from_db", lambda _db: source)
        engine.local_path = tmp_path / "library.xml"

    got = _sync(engine)  # parses the file

    assert {k: t.get("Name") for k, t in got.items()} == {"1": "ABCD \U0001f3a7 \ufffd", "2": "T2"}
