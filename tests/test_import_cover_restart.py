"""An imported track keeps its cover in the app after a restart.

The import saved the picture in ``COVERS_DIR`` and gave its path only to the track in
memory; the master.db row has no ``ImagePath`` (Rekordbox fills that in), so the next
start showed no cover. Now the picture is named after the row's uuid and ``_load_tracks``
looks it up there. Nothing is written to master.db for it.

No real master.db: the rbox handle is a stand-in that keeps its rows over a "restart".
"""

from __future__ import annotations

import os
import struct
import uuid
import zlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mutagen.id3 import APIC, ID3

from app import audio_tags, library_artwork, services
from app.live_database import LiveRekordboxDB

REKORDBOX_COVER = "/PIONEER/Artwork/0ab/12345-abcd/artwork.jpg"


def _png(shade: int) -> bytes:
    """A valid 1x1 grey PNG, one per shade."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = struct.pack(">I", zlib.crc32(kind + data))
        return struct.pack(">I", len(data)) + kind + data + crc

    header = struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0)
    pixels = zlib.compress(bytes([0, shade]))
    return (
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", pixels) + chunk(b"IEND", b"")
    )


def _mp3(path: Path, art: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xff\xfb" + b"\0" * 64)
    tags = ID3()
    tags.add(APIC(encoding=3, mime="image/png", type=3, desc="", data=art))
    tags.save(str(path))
    return path


class _MasterDb:
    """One library file: its rows outlive every ``LiveRekordboxDB`` opened on it."""

    def __init__(self) -> None:
        self.rows: list[SimpleNamespace] = []
        self.written: list[str] = []

    def create_content(self, path: str) -> SimpleNamespace:
        row = SimpleNamespace(
            id=str(len(self.rows) + 1),
            uuid=str(uuid.uuid4()),
            title="",
            folder_path=path,
            image_path=None,
            artist_id=None,
            album_id=None,
            genre_id=None,
            label_id=None,
            key_id=None,
        )
        self.rows.append(row)
        return row

    def get_contents(self) -> list[SimpleNamespace]:
        return list(self.rows)

    def get_content_by_id(self, tid: str) -> SimpleNamespace | None:
        return next((r for r in self.rows if r.id == str(tid)), None)

    def update_content(self, item: SimpleNamespace) -> None:
        self.written.append(item.id)

    def get_keys(self) -> list[Any]:
        return []


class _Facade:
    """The ``db`` facade as ``process_import`` sees it, in front of a live library."""

    mode = "live"

    def __init__(self, live: LiveRekordboxDB) -> None:
        self.playlists = [{"ID": "p1", "Name": "Import"}]
        self.live = live

    def add_track(self, track_data: dict[str, Any]) -> str | None:
        return self.live.add_track(track_data)

    def get_playlist_tracks(self, pid: str) -> list[dict[str, Any]]:
        return list(self.live.tracks.values())  # already in "Import": no XML auto-export


@pytest.fixture
def covers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "covers"
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setattr(library_artwork, "COVERS_DIR", folder)
    monkeypatch.setattr(services, "REKORDBOX_ROOT", tmp_path / "rb")
    monkeypatch.setattr("app.audio_tags.read_tags", lambda p: {})
    monkeypatch.setattr(services.SettingsManager, "load", lambda: {"write_tags_to_files": False})
    monkeypatch.setattr("app.anlz_sidecar.write_companion_anlz", lambda p, r=None: None)
    monkeypatch.setattr(
        LiveRekordboxDB, "db", property(lambda self: LIBRARIES[Path(self.db_path).name])
    )
    monkeypatch.setattr(LiveRekordboxDB, "update_track_metadata", lambda self, tid, u: True)
    LIBRARIES.clear()
    return folder


LIBRARIES: dict[str, _MasterDb] = {}


def _start(name: str = "a.db") -> LiveRekordboxDB:
    """A start of the app on library ``name``."""
    LIBRARIES.setdefault(name, _MasterDb())
    live = LiveRekordboxDB(name)
    live.artist_map = live.album_map = live.genre_map = live.label_map = live.key_map = {}
    live.remixer_map = live.lyricist_map = live.composer_map = live.album_artist_map = {}
    live.track_to_tags = {}
    live.track_to_tag_ids = {}
    live._load_tracks()
    return live


def _import(live: LiveRekordboxDB, audio: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    before = set(live.tracks)
    monkeypatch.setattr(services, "db", _Facade(live))
    services.ImportManager.process_import(
        audio, analysis_result={"bpm": 120.0, "key": "", "duration": 10.0, "beats": []}
    )
    (tid,) = set(live.tracks) - before
    return tid


def _shown(live: LiveRekordboxDB, tid: str) -> bytes | None:
    """The picture `/api/artwork` and the stick take for the track."""
    path = library_artwork.library_artwork_file(live.tracks[tid]["Artwork"])
    return path.read_bytes() if path else None


def test_imported_cover_survives_a_restart(
    covers: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    live = _start()
    tid = _import(live, _mp3(tmp_path / "m" / "a.mp3", _png(1)), monkeypatch)
    assert _shown(live, tid) == _png(1)
    assert _shown(_start(), tid) == _png(1)
    assert LIBRARIES["a.db"].rows[0].image_path is None  # nothing in master.db


def test_cover_of_rekordbox_wins(
    covers: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tid = _import(_start(), _mp3(tmp_path / "a.mp3", _png(1)), monkeypatch)
    LIBRARIES["a.db"].rows[0].image_path = REKORDBOX_COVER
    assert _start().tracks[tid]["Artwork"] == REKORDBOX_COVER


def test_renamed_track_keeps_its_cover_and_a_new_file_at_its_old_path_gets_none(
    covers: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    audio = _mp3(tmp_path / "a.mp3", _png(1))
    tid = _import(_start(), audio, monkeypatch)
    library = LIBRARIES["a.db"]
    library.rows[0].folder_path = "D:/other/b.mp3"
    other = library.create_content(str(audio))  # added by Rekordbox, no cover
    live = _start()
    assert _shown(live, tid) == _png(1)
    assert not live.tracks[other.id]["Artwork"]


def test_deleted_and_imported_again_shows_the_new_cover(
    covers: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    audio = _mp3(tmp_path / "a.mp3", _png(1))
    first = _import(_start(), audio, monkeypatch)
    LIBRARIES["a.db"].rows.clear()
    again = _import(_start(), _mp3(audio, _png(2)), monkeypatch)
    assert again == first  # same id, same path, another row
    assert _shown(_start(), again) == _png(2)


def test_same_id_and_same_file_in_another_library(
    covers: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    audio = _mp3(tmp_path / "a.mp3", _png(1))
    tid = _import(_start("a.db"), audio, monkeypatch)
    _start("b.db")
    LIBRARIES["b.db"].create_content(str(audio))
    assert not _start("b.db").tracks[tid]["Artwork"]  # no import there: no cover

    LIBRARIES["b.db"].rows.clear()
    assert _import(_start("b.db"), _mp3(audio, _png(2)), monkeypatch) == tid
    assert _shown(_start("b.db"), tid) == _png(2)
    assert _shown(_start("a.db"), tid) == _png(1)


def test_two_files_of_one_name_imported_in_the_same_second(
    covers: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second picture overwrote the first before either had its final name."""
    monkeypatch.setattr(services.time, "time", lambda: 1_800_000_000.0)
    live = _start()
    nested: list[str] = []
    add_track = live.add_track

    def add_while_another_runs(data: dict[str, Any]) -> str | None:
        if not nested:
            nested.append("")
            nested[0] = _import(live, _mp3(tmp_path / "y" / "a.mp3", _png(2)), monkeypatch)
        return add_track(data)

    monkeypatch.setattr(live, "add_track", add_while_another_runs)
    monkeypatch.setattr(services, "db", _Facade(live))
    services.ImportManager.process_import(
        _mp3(tmp_path / "x" / "a.mp3", _png(1)),
        analysis_result={"bpm": 120.0, "key": "", "duration": 10.0, "beats": []},
    )
    (outer,) = set(live.tracks) - set(nested)
    again = _start()
    assert (_shown(again, outer), _shown(again, nested[0])) == (_png(1), _png(2))


@pytest.mark.parametrize("damage", ["missing", "empty", "folder", "no covers folder"])
def test_unusable_picture_means_no_cover(
    covers: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    tid = _import(_start(), _mp3(tmp_path / "a.mp3", _png(1)), monkeypatch)
    (picture,) = covers.iterdir()
    if damage == "empty":
        picture.write_bytes(b"")
    else:
        picture.unlink()
        if damage == "folder":
            picture.mkdir()
        elif damage == "no covers folder":
            covers.rmdir()
    assert not _start().tracks[tid]["Artwork"]


def test_broken_picture_is_refused_where_it_is_used(
    covers: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Loading the library opens no picture; app, stick and tag writing each look."""
    audio = _mp3(tmp_path / "a.mp3", _png(1))
    tid = _import(_start(), audio, monkeypatch)
    (picture,) = covers.iterdir()
    picture.write_bytes(b"\0" * 64)
    path = _start().tracks[tid]["Artwork"]
    with pytest.raises(library_artwork.ArtworkPathError) as err:
        library_artwork.resolve_artwork_path(path)  # GET /api/artwork
    assert err.value.status == 404
    assert library_artwork.library_artwork_file(path) is None  # stick: the embedded cover
    assert audio_tags.load_artwork(path) is None  # tag writing: keeps the embedded cover


def test_older_pictures_stay_on_disk_unused(covers: Path) -> None:
    """`<file name>_<second>.jpg` fits two rows with that file name: no guess."""
    covers.mkdir()
    (covers / "a_1800000000.jpg").write_bytes(_png(1))
    _start()
    row = LIBRARIES["a.db"].create_content("C:/m/a.mp3")
    assert not _start().tracks[row.id]["Artwork"]
    assert (covers / "a_1800000000.jpg").exists()


def test_only_the_picture_of_this_import_is_renamed(covers: Path, tmp_path: Path) -> None:
    covers.mkdir()
    foreign = tmp_path / "cover.jpg"
    taken = covers / f"row-{uuid.uuid4()}.jpg"
    for path in (foreign, taken):
        path.write_bytes(_png(1))
        assert library_artwork.keep_cover_for_row(str(path), str(uuid.uuid4())) == str(path)
        assert path.exists()
    fresh = covers / "import-1.jpg"
    fresh.write_bytes(_png(1))
    for bad in (None, "", "../../x", "1"):
        assert library_artwork.keep_cover_for_row(str(fresh), bad) == str(fresh)
    assert library_artwork.keep_cover_for_row("", str(uuid.uuid4())) == ""


def test_one_look_at_the_folder_and_no_picture_opened_per_load(
    covers: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    live = _start()
    for n in range(5):
        _import(live, _mp3(tmp_path / f"{n}.mp3", _png(n)), monkeypatch)
    looks: list[Any] = []
    scandir, path_open = os.scandir, Path.open
    monkeypatch.setattr(library_artwork.os, "scandir", lambda p: looks.append(p) or scandir(p))
    monkeypatch.setattr(Path, "open", lambda p, *a, **k: looks.append(p) or path_open(p, *a, **k))
    again = _start()
    assert len(looks) == 1
    assert all(row["Artwork"] for row in again.tracks.values())
