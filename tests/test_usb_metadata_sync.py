"""Metadata sync rewrites the stick databases and copies no audio (PC test 2026-11-28).

`sync_type=metadata` skipped exportLibrary.db and export.pdb (an outdated "SQLCipher"
excuse) and ran only the rekordbox.xml writer, which also moved the files of renamed
tracks: on the 40-track test stick 5 of 40 rows in exportLibrary.db / export.pdb then
pointed at files that were gone. The OneLibrary writer also never set the colour, so the
template's colour 6 showed on tracks 3, 4, 10 and 11 of every stick.

Uses the real template + rbox; sticks and audio are files under `tmp_path`.
"""

from __future__ import annotations

import hashlib
import struct
import unicodedata
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import usb_one_library
from app.usb_manager import UsbSyncEngine

rbox = pytest.importorskip("rbox")

from tests.test_onelibrary_track_limit import (  # noqa: E402
    T_TRACKS,
    _decode_string,
    _library,
    _read_pdb,
)

pytestmark = pytest.mark.usefixtures("no_analysis")


@pytest.fixture
def no_analysis(monkeypatch):
    from app import anlz_sidecar

    def boom(*_a, **_k):
        raise AssertionError("sync must use the sidecar, not re-analyse")

    monkeypatch.setattr(anlz_sidecar, "write_companion_anlz", boom)


def _sync(stick: Path, source, **kw) -> list[dict]:
    writer = usb_one_library.OneLibraryUsbWriter(str(stick))
    return list(writer.sync(source, audio_copy=True, copy_anlz=True, write_pdb=True, **kw))


def _one_rows(stick: Path) -> dict[str, dict]:
    import gc

    db = rbox.OneLibrary(str(stick / "PIONEER" / "rekordbox" / "exportLibrary.db"))
    try:
        return {
            c.title: {"color": c.color_id, "rating": c.rating, "path": c.path}
            for c in db.get_contents()
        }
    finally:
        del db
        gc.collect()


def _pdb_rows(stick: Path) -> dict[str, dict]:
    out = {}
    for page in _read_pdb(stick / "PIONEER" / "rekordbox" / "export.pdb")[T_TRACKS]:
        for row in page:
            offs = struct.unpack_from("<21H", row, 0x5E)
            out[_decode_string(row, offs[17])] = {"color": row[0x58], "rating": row[0x59]}
    return out


def _audio(stick: Path) -> dict[str, tuple[int, str]]:
    return {
        str(p.relative_to(stick)): (
            p.stat().st_mtime_ns,
            hashlib.sha256(p.read_bytes()).hexdigest(),
        )
        for p in (stick / "Contents").rglob("*")
        if p.is_file()
    }


def test_colour_lands_in_both_databases(tmp_path: Path) -> None:
    source = _library(tmp_path, 16)
    for i, t in enumerate(source.tracks):
        t["color_id"] = str(i % 9) if i % 4 else ""  # "" = no colour, as the live source says
    stick = tmp_path / "stick"
    stick.mkdir()
    assert _sync(stick, source)[-1]["stage"] == "complete"

    want = {t["title"]: int(t["color_id"] or 0) for t in source.tracks}
    assert {k: v["color"] for k, v in _one_rows(stick).items()} == want
    assert {k: v["color"] for k, v in _pdb_rows(stick).items()} == want


def test_metadata_only_rewrites_rows_and_copies_no_audio(tmp_path: Path) -> None:
    source = _library(tmp_path, 6)
    new = source.tracks[4:]
    source.tracks = source.tracks[:4]
    stick = tmp_path / "stick"
    stick.mkdir()
    assert _sync(stick, source)[-1]["stage"] == "complete"
    before = _audio(stick)

    source.tracks[0]["rating"] = 4
    source.tracks[1]["color_id"] = "3"
    source.tracks += new  # in the library now, not on the stick yet
    events = _sync(stick, source, copy_new_audio=False)

    assert events[-1]["stage"] == "complete", events
    assert events[-1]["not_on_stick"] == 2
    assert _audio(stick) == before
    rows = _one_rows(stick)
    assert set(rows) == {t["title"] for t in source.tracks[:4]}
    assert rows["Track 0000"]["rating"] == 4
    assert rows["Track 0001"]["color"] == 3
    assert _pdb_rows(stick)["Track 0000"]["rating"] == 4
    for r in rows.values():
        assert (stick / r["path"].lstrip("/")).is_file()


def test_engine_metadata_sync_needs_an_export(tmp_path: Path) -> None:
    engine = UsbSyncEngine(str(tmp_path / "master.db"), str(tmp_path / "stick"))
    events = list(engine.sync_metadata({"drive": str(tmp_path / "stick")}))
    assert events[-1]["stage"] == "error"
    assert "Run a normal sync first" in events[-1]["message"]


def test_engine_metadata_sync_runs_both_writers_without_copying(tmp_path, monkeypatch) -> None:
    stick = tmp_path / "stick"
    engine = UsbSyncEngine(str(tmp_path / "master.db"), str(stick))
    engine.usb_db_path.parent.mkdir(parents=True)
    engine.usb_db_path.write_bytes(b"x")
    seen: list[tuple[str, object, bool]] = []

    def one(profile, playlist_ids=None):
        seen.append(("one", playlist_ids, engine.copy_new_audio))
        yield {"stage": "complete", "message": "OneLibrary export written: 3 tracks"}

    def legacy(profile, playlist_ids=None):
        seen.append(("legacy", playlist_ids, engine.copy_new_audio))
        engine.not_on_stick += 1
        yield {"stage": "complete", "message": "Synced"}

    monkeypatch.setattr(engine, "_sync_library_one", one)
    monkeypatch.setattr(engine, "_sync_library_legacy", legacy)
    monkeypatch.setattr("app.usb_manager.UsbProfileManager.save_profile", lambda p: p)
    library = SimpleNamespace(
        iter_tracks=lambda: [{"id": "1"}], get_playlist_track_ids=lambda _p: ["1"]
    )
    monkeypatch.setattr("app.library_source.from_db", lambda _db: library)

    profile = {"device_id": "d", "drive": str(stick), "sync_playlists": ["p1"]}
    events = list(engine.sync_metadata(profile))

    assert seen == [("one", ["p1"], False), ("legacy", ["p1"], False)]
    assert engine.copy_new_audio is True
    assert events[-1]["stage"] == "complete"
    assert "exportLibrary.db, export.pdb and rekordbox.xml" in events[-1]["message"]
    assert events[-1]["not_on_stick"] == 1


def test_a_row_is_found_under_the_other_spelling_of_its_path() -> None:
    from app.usb_metadata_sync import StickRow, match_rows

    composed = "/Contents/Künstler/Übermut/ü.mp3"
    decomposed = unicodedata.normalize("NFD", composed).replace("/", "\\")
    row = StickRow(7, composed, "ü.mp3", "Übermut", {}, "")
    tracks = [{"id": "1", "title": "Other", "path": "D:/x/other.mp3"}]
    assert match_rows(tracks, [row], {"1": decomposed}, {}) == {"1": row}
