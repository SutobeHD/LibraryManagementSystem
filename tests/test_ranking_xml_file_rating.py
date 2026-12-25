"""An edit of an XML library writes the rating into the audio file in stars.

Rekordbox XML stores one star as 51. Ranking sends that value for an XML library, and
the tag writer, which takes 0-5 stars and clamps, turned every rating into five stars
in the user's file. All files are made here, under ``tmp_path``.
"""

from __future__ import annotations

import struct
from pathlib import Path
from typing import Any

import pytest
from mutagen.flac import FLAC
from mutagen.id3 import ID3
from mutagen.mp4 import MP4

from app import main
from app.database import RekordboxDB, RekordboxXMLDB
from tests.test_track_batch_writes import _batch, _req

_POPM = {0: 0, 1: 1, 2: 64, 3: 128, 4: 196, 5: 255}


def _atom(name: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data) + 8) + name + data


def _make(path: Path) -> None:
    """The smallest file the tag writer of this suffix accepts (no audio frames)."""
    if path.suffix == ".flac":
        # STREAMINFO: 44.1 kHz, 2 channels, 16 bit, 0 samples.
        rate = (44100 << 44) | (1 << 41) | (15 << 36)
        info = struct.pack(">HH", 4096, 4096) + bytes(6) + struct.pack(">Q", rate) + bytes(16)
        path.write_bytes(b"fLaC" + b"\x80" + len(info).to_bytes(3, "big") + info)
    elif path.suffix == ".m4a":
        mdhd = _atom(b"mdhd", bytes(12) + struct.pack(">II", 44100, 44100) + bytes(4))
        hdlr = _atom(b"hdlr", bytes(8) + b"soun" + bytes(13))
        moov = _atom(b"moov", _atom(b"trak", _atom(b"mdia", mdhd + hdlr)))
        path.write_bytes(_atom(b"ftyp", b"M4A " + bytes(4)) + moov)
    else:
        path.write_bytes(b"\xff\xfb\x90\x00" + bytes(4096))


def _file_rating(path: Path) -> Any:
    """The rating as the file stores it, in stars (POPM: the raw byte)."""
    if path.suffix == ".flac":
        return float(FLAC(str(path))["rating"][0]) * 5
    if path.suffix == ".m4a":
        return int(bytes(MP4(str(path))["----:com.apple.iTunes:RATING"][0])) / 20
    return ID3(str(path)).getall("POPM")[0].rating


@pytest.fixture
def xml_lib(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    files = {"1": tmp_path / "a.mp3", "2": tmp_path / "b.flac", "3": tmp_path / "c.m4a"}
    for path in files.values():
        _make(path)
    rows = "".join(f'<TRACK TrackID="{tid}" Name="T{tid}" Artist="X"/>' for tid in files)
    lib = tmp_path / "lib.xml"
    lib.write_text(
        f'<DJ_PLAYLISTS Version="1.0.0"><COLLECTION Entries="3">{rows}</COLLECTION>'
        '<PLAYLISTS><NODE Type="0" Name="ROOT" Count="0"/></PLAYLISTS></DJ_PLAYLISTS>',
        encoding="utf-8",
    )
    db = RekordboxDB()
    db.mode = "xml"
    assert db.xml_db.load_xml(str(lib))
    # Set after loading: a Location is a URL with a drive letter, tmp_path is not on Linux.
    for tid, path in files.items():
        db.xml_db.tracks[tid]["path"] = str(path)
    monkeypatch.setattr(main, "db", db)
    monkeypatch.setattr(main, "_is_rekordbox_running", lambda: False)
    # No write_tags_to_files key: the default, which is on.
    monkeypatch.setattr(main.SettingsManager, "load", staticmethod(dict))
    return files


@pytest.mark.parametrize("stars", range(6))
def test_ranking_rating_reaches_the_file_in_stars(xml_lib, tmp_path, auth_token, stars) -> None:
    for tid, path in xml_lib.items():
        r = _req("POST", f"/api/track/{tid}", {"Rating": stars * 51}, auth_token)
        assert r.json() == {"status": "success", "file_tags": "written"}, r.text
        assert _file_rating(path) == (_POPM[stars] if tid == "1" else pytest.approx(stars))

    saved = RekordboxXMLDB()
    assert saved.load_xml(str(tmp_path / "lib.xml"))
    # The library keeps Rekordbox's own scale.
    assert [saved.tracks[tid]["Rating"] for tid in xml_lib] == [stars * 51] * 3


def test_batch_edit_takes_both_scales(xml_lib, auth_token) -> None:
    # The track table sends 0-5 stars for an XML library, too.
    for rating in (3, 153):
        r = _batch(["1", "2", "3"], {"Rating": rating}, auth_token)
        assert set(r.json()["file_tags"].values()) == {"written"}, r.text
        assert _file_rating(xml_lib["1"]) == 128
        assert _file_rating(xml_lib["2"]) == pytest.approx(3)
        assert _file_rating(xml_lib["3"]) == 3


def test_live_rating_is_not_rescaled(monkeypatch: pytest.MonkeyPatch) -> None:
    db = RekordboxDB()
    db.mode = "live"
    monkeypatch.setattr(main, "db", db)
    assert main._file_tag_values({"Rating": 4, "Genre": "House"}) == {"Rating": 4, "Genre": "House"}
