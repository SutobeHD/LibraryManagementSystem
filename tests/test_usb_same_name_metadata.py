"""Tracks with the same artist, title and file name: metadata syncs and offline tracks.

The second half of tests/test_usb_same_name.py, which has the library, the stick folder and
the normal syncs. Two files because every sync here opens the encrypted exportLibrary.db
about six times (0.3 s each), and the CI spreads its parts by file.
"""

from __future__ import annotations

import gc
from pathlib import Path

import pytest

from tests.test_usb_same_name import HIGH, LOW, Lab, _old_stick, _pair, lab


def _edit(lab: Lab, **fields) -> None:
    """Another tempo and genre per track, so the metadata sync has rows to write."""
    for i, t in enumerate(lab.tracks, 1):
        t.update({"bpm": t["bpm"] + i, "genre": f"Genre {t['id']}"} | fields)


def _metadata_sync(lab: Lab, playlists: list[str] | None = None) -> None:
    """A metadata sync that writes the stick and copies no audio."""
    lab.copied.clear()
    profile = {"device_id": "d", "drive": str(lab.stick), "sync_playlists": playlists or []}
    events = list(lab.engine().sync_metadata(profile))
    gc.collect()
    assert events[-1]["stage"] == "complete", events[-3:]
    assert events[-1]["message"].startswith("Metadata "), events[-1]
    assert lab.copied == []


@pytest.mark.parametrize("artist", ["Boys Noize", "Boys Noize Records"])
def test_a_metadata_sync_keeps_each_row_on_its_file(lab: Lab, artist: str) -> None:
    _pair(lab)
    lab.sync()
    names = {tid: p.name for tid, p in lab.check().items()}
    _edit(lab, artist=artist)
    _metadata_sync(lab)
    rows = lab.check()
    assert {tid: p.name for tid, p in rows.items()} == names
    assert {p.parent.parent.name for p in rows.values()} == {artist}


@pytest.mark.parametrize("artist", ["Boys Noize", "Boys Noize Records"])
@pytest.mark.parametrize("database", ["there", "gone"])
def test_a_metadata_sync_keeps_both_tracks_on_an_old_stick(
    lab: Lab, database: str, artist: str
) -> None:
    """It copies no audio: both go on sharing the file until the next normal sync."""
    if database == "gone" and artist != "Boys Noize" and lab.mode == "xml":
        pytest.skip("nothing on the stick tells where the renamed tracks were")
    _pair(lab, second=b"\xff\xfb" + b"B" * 40)
    _old_stick(lab)
    shared = lab.row_files()
    assert len(set(shared.values())) == 1
    _edit(lab, artist=artist)
    if database == "gone":
        (lab.stick / "PIONEER" / "rekordbox" / "exportLibrary.db").unlink()
    for _ in range(2):
        _metadata_sync(lab)
        assert lab.row_files() == lab.xml_files() == shared
        assert lab.playlist() == [HIGH, LOW]
        _edit(lab)
    assert lab.sync() >= 1
    assert len(set(lab.check().values())) == 2


def test_a_metadata_sync_leaves_a_new_namesake_out(lab: Lab) -> None:
    """It has no file on the stick and must not play the other one's."""
    _pair(lab)
    lab.on_list = [HIGH]
    lab.sync(["p"])
    lab.on_list = [HIGH, LOW]
    _edit(lab)
    _metadata_sync(lab, ["p"])
    lab.check([HIGH])


def test_a_track_renamed_to_its_namesake_keeps_its_own_file(lab: Lab) -> None:
    """Two artists before, one now: a metadata sync has no way to add the suffix."""
    _pair(lab)
    lab.tracks[0]["artist"] = "Boys Noise"
    lab.sync()
    _edit(lab, artist="Boys Noize")
    _metadata_sync(lab)
    lab.check()


@pytest.mark.parametrize("gone", [[LOW], [HIGH], [LOW, HIGH]], ids=["low", "high", "both"])
def test_offline_tracks_on_an_old_stick_keep_the_shared_file(lab: Lab, gone: list[str]) -> None:
    _pair(lab)
    _old_stick(lab)
    shared = lab.row_files()[LOW]
    before = shared.read_bytes()
    hidden = [Path(t["path"]) for t in lab.tracks if t["id"] in gone]
    for p in hidden:
        p.rename(p.with_name(p.name + ".off"))
    lab.sync()
    rows = lab.row_files()
    assert {tid: rows[tid] for tid in gone} == dict.fromkeys(gone, shared)
    assert shared.read_bytes() == before
    for p in hidden:
        p.with_name(p.name + ".off").rename(p)
    lab.sync()
    lab.check()


def test_an_offline_track_never_takes_the_plain_file_of_its_namesake(lab: Lab) -> None:
    """An XML library may come back with the ids swapped."""
    _pair(lab)
    lab.sync()
    if lab.mode == "live":
        pytest.skip("ids are stable")
    rows = lab.check()
    a, b = lab.tracks
    a["id"], b["id"] = b["id"], a["id"]
    for t in (a, b):
        Path(t["path"]).rename(t["path"] + ".off")
    lab.sync()
    db_rows = lab.row_files()
    for tid in (LOW, HIGH):
        assert db_rows[tid] != rows[tid]
