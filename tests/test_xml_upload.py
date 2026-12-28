"""POST /api/xml/import: refuse a live library, never lose the previous XML library.

Measured on a copy of a real library: in live mode the route overwrote ``rekordbox.xml``
in the working directory and reloaded master.db (answer: "success", live counts); in XML
mode it replaced the library file without a backup; a broken upload replaced it too and
still answered "success".
"""

from __future__ import annotations

import asyncio
import xml.etree.ElementTree as ET
from pathlib import Path

import httpx
import pytest

from app import main
from app.database import LibraryNotOpen, RekordboxDB


def _xml(*titles: str) -> bytes:
    tracks = "".join(
        f'<TRACK TrackID="{i}" Name="{t}" Artist="A" Location="file://localhost/C:/m/{i}.mp3"/>'
        for i, t in enumerate(titles, start=1)
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?><DJ_PLAYLISTS Version="1.0.0">'
        f'<COLLECTION Entries="{len(titles)}">{tracks}</COLLECTION>'
        '<PLAYLISTS><NODE Type="0" Name="ROOT" Count="0"/></PLAYLISTS></DJ_PLAYLISTS>'
    ).encode()


def _upload(data: bytes, headers: dict[str, str], name: str = "lib.xml") -> httpx.Response:
    async def _go() -> httpx.Response:
        transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            return await ac.post(
                "/api/xml/import", files={"file": (name, data, "application/xml")}, headers=headers
            )

    return asyncio.run(_go())


@pytest.fixture
def xml_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> RekordboxDB:
    """XML library loaded from ``rekordbox.xml`` in the cwd, like the default XML mode."""
    monkeypatch.chdir(tmp_path)
    Path("rekordbox.xml").write_bytes(_xml("Old one"))
    db = RekordboxDB()
    db.mode = "xml"
    assert db.load_library("rekordbox.xml")
    monkeypatch.setattr(main, "db", db)
    return db


def _backups() -> list[Path]:
    return sorted(Path().glob("rekordbox.backup-*.xml"))


def test_live_library_is_refused_and_no_file_written(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, auth_token: dict[str, str]
) -> None:
    monkeypatch.chdir(tmp_path)
    Path("rekordbox.xml").write_bytes(b"user library")
    db = RekordboxDB()
    db.mode = "live"
    monkeypatch.setattr(main, "db", db)
    monkeypatch.setattr(db, "load_library", lambda *_a: pytest.fail("loaded in live mode"))

    r = _upload(_xml("New"), auth_token)

    assert r.status_code == 409, r.text
    assert "XML mode only" in r.json()["detail"]
    assert Path("rekordbox.xml").read_bytes() == b"user library"
    assert sorted(p.name for p in Path().iterdir()) == ["rekordbox.xml"]


def test_upload_becomes_the_library_and_the_old_file_is_kept(
    xml_db: RekordboxDB, auth_token: dict[str, str]
) -> None:
    old = Path("rekordbox.xml").read_bytes()

    r = _upload(_xml("New one", "New two"), auth_token)

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["tracks"] == 2
    [backup] = _backups()
    assert body["backup"] == backup.name
    assert backup.read_bytes() == old
    assert Path("rekordbox.xml").read_bytes() == _xml("New one", "New two")
    assert sorted(t["Title"] for t in xml_db.xml_db.tracks.values()) == ["New one", "New two"]
    assert not list(Path().glob("*.upload"))


def test_status_tells_an_imported_library_from_the_one_before(
    xml_db: RekordboxDB, auth_token: dict[str, str]
) -> None:
    """Every import writes rekordbox.xml: mode and path stay, only ``replaced`` moves."""
    start = main.get_lib_status()

    assert _upload(_xml("New one"), auth_token).status_code == 200
    imported = main.get_lib_status()
    assert (imported["mode"], imported["path"]) == (start["mode"], start["path"])
    assert imported["replaced"] == start["replaced"] + 1

    assert _upload(b"<DJ_PLAYLISTS>", auth_token).status_code == 400
    assert xml_db.load_library("rekordbox.xml")
    assert main.get_lib_status()["replaced"] == imported["replaced"]  # same library again

    xml_db.unload_library()
    xml_db.create_new_library(None, replace=True)
    empty = main.get_lib_status()
    assert (empty["loaded"], empty["path"]) == (True, start["path"])
    assert empty["replaced"] == imported["replaced"] + 1


@pytest.mark.parametrize(
    "data",
    [b"<DJ_PLAYLISTS><COLLECTION>", b"<?xml version='1.0'?><html><body/></html>", b""],
    ids=["truncated", "not-rekordbox", "empty"],
)
def test_bad_upload_is_400_and_changes_nothing(
    xml_db: RekordboxDB, auth_token: dict[str, str], data: bytes
) -> None:
    old = Path("rekordbox.xml").read_bytes()

    r = _upload(data, auth_token)

    assert r.status_code == 400, r.text
    assert Path("rekordbox.xml").read_bytes() == old
    assert _backups() == [] and not list(Path().glob("*.upload"))
    assert [t["Title"] for t in xml_db.xml_db.tracks.values()] == ["Old one"]


def test_failed_load_puts_the_old_file_back(
    xml_db: RekordboxDB, monkeypatch: pytest.MonkeyPatch, auth_token: dict[str, str]
) -> None:
    old = Path("rekordbox.xml").read_bytes()
    monkeypatch.setattr(xml_db, "load_library", lambda *_a: False)

    r = _upload(_xml("New"), auth_token)

    assert r.status_code == 400, r.text
    assert Path("rekordbox.xml").read_bytes() == old
    assert _backups() == []


def test_upload_that_breaks_halfway_leaves_the_old_library_open(
    xml_db: RekordboxDB, auth_token: dict[str, str]
) -> None:
    """The old file came back, but memory kept the upload's first track for the next save."""
    upload = _xml("New one", "New two").replace(b'TrackID="2"', b'TrackID="2" BitRate="320.0"')

    r = _upload(upload, auth_token)

    assert r.status_code == 400, r.text
    assert xml_db.loaded
    assert xml_db.update_tracks_metadata(["1"], {"Comment": "after the refusal"})
    saved = ET.parse("rekordbox.xml").findall("COLLECTION/TRACK")
    assert [(t.get("Name"), t.get("Comments")) for t in saved] == [("Old one", "after the refusal")]


def test_refusal_names_every_track_with_a_number_that_cannot_be_read(
    xml_db: RekordboxDB, auth_token: dict[str, str]
) -> None:
    """The XML Cleaner leaves "1,234" alone (two meanings); the loader only said "could not"."""
    upload = _xml("One", "Two", "Three", "Four", "Five")
    for i in (2, 3, 4, 5):
        upload = upload.replace(b'TrackID="%d"' % i, b'TrackID="%d" TotalTime="1,234"' % i)
    upload = upload.replace(b'TrackID="2" TotalTime="1,234"', b'TrackID="2" BitRate="320.000"')

    r = _upload(upload, auth_token)

    assert r.status_code == 400, r.text
    detail = r.json()["detail"]
    assert '"Two" (TrackID 2): BitRate="320.000"; "Three" (TrackID 3): TotalTime="1,234"' in detail
    assert "; 1 more tracks." in detail and "One" not in detail
    assert [t["Title"] for t in xml_db.xml_db.tracks.values()] == ["Old one"]

    assert _upload(_xml("New"), auth_token).status_code == 200
    assert xml_db.xml_db.load_error is None


@pytest.mark.parametrize(
    "child",
    ['<TEMPO Inizio="0.1" Bpm="128,0"/>', '<POSITION_MARK Name="A" Type="0" Start="" Num="0"/>'],
)
def test_refusal_names_a_broken_grid_or_cue_number(
    xml_db: RekordboxDB, auth_token: dict[str, str], child: str
) -> None:
    r = _upload(_xml("New").replace(b'.mp3"/>', f'.mp3">{child}</TRACK>'.encode()), auth_token)

    assert r.status_code == 400, r.text
    assert ('Bpm="128,0"' if "TEMPO" in child else 'Start=""') in r.json()["detail"]


def test_missing_and_empty_numbers_still_load(
    xml_db: RekordboxDB, auth_token: dict[str, str]
) -> None:
    upload = _xml("New").replace(
        b'.mp3"/>',
        b'.mp3" TotalTime="" Rating=""><TEMPO/><POSITION_MARK Red=""/></TRACK>',
    )

    assert _upload(upload, auth_token).status_code == 200
    (track,) = xml_db.xml_db.tracks.values()
    assert (track["TotalTime"], track["Rating"], track["BPM"]) == (0.0, 0, 0.0)
    assert track["beatGrid"] == [{"time": 0.0, "bpm": 0.0, "beat": 1, "metro": "4/4"}]
    assert (track["positionMarks"][0]["Num"], track["positionMarks"][0]["Red"]) == (-1, 0)


def test_upload_repairs_a_library_that_could_not_be_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, auth_token: dict[str, str]
) -> None:
    """The way out after a failed start; the unreadable file is kept as it was."""
    monkeypatch.chdir(tmp_path)
    broken = _xml("Old one").replace(b'TrackID="1"', b'TrackID="1" BitRate="320.0"')
    Path("rekordbox.xml").write_bytes(broken)
    db = RekordboxDB()
    db.mode = "xml"
    monkeypatch.setattr(main, "db", db)
    assert not db.load_library()
    with pytest.raises(LibraryNotOpen):  # an import of the folder watcher meanwhile
        db.add_track({"Title": "New song", "path": "C:/m/new.mp3"})

    r = _upload(_xml("New one"), auth_token)

    assert r.status_code == 200, r.text
    [backup] = _backups()
    assert backup.read_bytes() == broken
    assert db.loaded
    assert [t["Title"] for t in db.xml_db.tracks.values()] == ["New one"]


def test_pending_changes_are_saved_into_the_backup_not_over_the_upload(
    xml_db: RekordboxDB, auth_token: dict[str, str]
) -> None:
    xml_db.xml_db.flush_delay_s = xml_db.xml_db.flush_max_delay_s = 3600
    assert xml_db.xml_db.create_playlist("Edited, not saved yet")
    assert xml_db.xml_db.pending_save

    r = _upload(_xml("Imported"), auth_token)

    assert r.status_code == 200, r.text
    assert [t["Title"] for t in xml_db.xml_db.tracks.values()] == ["Imported"]
    assert Path("rekordbox.xml").read_bytes() == _xml("Imported")
    [backup] = _backups()
    assert b"Edited, not saved yet" in backup.read_bytes()
