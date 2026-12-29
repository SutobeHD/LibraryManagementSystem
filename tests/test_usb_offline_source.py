"""A track whose PC file is out of reach keeps the file the last sync put on the stick.

The normal case: a stick without a player history, whose exportLibrary.db every sync
rebuilds from the template. The paths come from PIONEER/.lms-stick-tracks.json. Full
writer runs against a folder stick under `tmp_path` need rbox; the relocation tests need
nothing.
"""

from __future__ import annotations

import io
import json
import logging
from pathlib import Path

import pytest

from app import usb_history, usb_one_library
from app.usb_one_library import relocate_audio_files


@pytest.fixture(autouse=True)
def _every_log_record_is_kept(caplog):
    caplog.set_level(logging.DEBUG)


# ─── relocation leaves the kept file alone ───────────────────────────────


def _put(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _record(stick: Path, tracks: dict[str, str], library: str = "lib") -> None:
    (stick / "PIONEER").mkdir(parents=True, exist_ok=True)
    usb_history.save_stick_tracks(stick / "PIONEER", library, tracks)


def test_file_of_an_offline_track_is_not_moved_to_its_twin(tmp_path):
    """Two library tracks with the same bytes and file name; one music drive is off."""
    stick = tmp_path / "stick"
    kept = _put(stick / "Contents" / "A" / "T" / "x.mp3", b"same" * 50)
    twin = _put(tmp_path / "pc" / "x.mp3", b"same" * 50)
    dest = stick / "Contents" / "B" / "T" / "x.mp3"

    report = relocate_audio_files(stick, [(twin, dest), (None, kept)])

    assert kept.exists() and not dest.exists()
    assert report["relocated"] == report["duplicates_removed"] == 0


def test_later_pass_without_the_offline_track_leaves_its_file(tmp_path):
    """The rekordbox.xml pass plans only reachable files: the recorded paths tell it."""
    stick = tmp_path / "stick"
    kept = _put(stick / "Contents" / "A" / "T" / "x.mp3", b"same" * 50)
    dest = _put(stick / "Contents" / "B" / "T" / "x.mp3", b"same" * 50)
    twin = _put(tmp_path / "pc" / "x.mp3", b"same" * 50)
    _record(stick, {"1": "/Contents/A/T/x.mp3", "2": "/Contents/B/T/x.mp3"})

    report = relocate_audio_files(stick, [(twin, dest)])

    assert kept.exists() and dest.exists()
    assert report["duplicates_removed"] == 0


def test_renamed_artist_still_moves_the_recorded_file(tmp_path):
    stick = tmp_path / "stick"
    old = _put(stick / "Contents" / "Old" / "T" / "x.mp3", b"same" * 50)
    src = _put(tmp_path / "pc" / "x.mp3", b"same" * 50)
    dest = stick / "Contents" / "New" / "T" / "x.mp3"
    _record(stick, {"1": "/Contents/Old/T/x.mp3"})

    assert relocate_audio_files(stick, [(src, dest)])["relocated"] == 1
    assert dest.exists() and not old.exists()


@pytest.mark.parametrize("text", ["", "[]", '{"tracks": []}', '{"tracks": {"1": null}}'])
def test_broken_record_does_not_stop_relocation(tmp_path, text):
    stick = tmp_path / "stick"
    _put(stick / "Contents" / "Old" / "T" / "x.mp3", b"same" * 50)
    src = _put(tmp_path / "pc" / "x.mp3", b"same" * 50)
    _put(stick / "PIONEER" / usb_history.STICK_TRACKS_NAME, text.encode())

    dest = stick / "Contents" / "New" / "T" / "x.mp3"
    assert relocate_audio_files(stick, [(src, dest)])["relocated"] == 1


# ─── full sync on a folder stick (rbox) ──────────────────────────────────


@pytest.fixture
def lib(tmp_path, monkeypatch):
    """`lib(n)`: a live library of n tracks, each with its own embedded cover."""
    pytest.importorskip("rbox")
    from app import anlz_sidecar
    from tests import test_onelibrary_track_limit as helpers

    def boom(*_a, **_k):
        raise AssertionError("sync must use the sidecar, not re-analyse")

    monkeypatch.setattr(anlz_sidecar, "write_companion_anlz", boom)

    def make(n: int, mode: str = "live"):
        source = helpers._library(tmp_path, n)
        source.mode = mode
        for i, t in enumerate(source.tracks):
            _embed_cover(Path(t["path"]), i)
        return source

    return make


def _embed_cover(audio: Path, i: int) -> None:
    from mutagen.id3 import APIC, ID3
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (90, 90), (10 * i % 256, 200 - 9 * i % 200, 90)).save(out, "PNG")
    tags = ID3()
    tags.add(APIC(encoding=3, mime="image/png", type=3, desc="", data=out.getvalue()))
    tags.save(str(audio))


def _sync(stick: Path, source, library: str = "lib", **options) -> str:
    """One normal sync; its last message."""
    writer = usb_one_library.OneLibraryUsbWriter(str(stick), library_id=library)
    events = list(writer.sync(source, **options))
    assert not [e for e in events if e.get("stage") in ("error", "warning")], events
    assert events[-1]["stage"] == "complete"
    return events[-1]["message"]


def _rows(stick: Path) -> dict[str, dict]:
    """Per title: path, file fields and cover bytes; both databases must agree on the path."""
    import gc

    import rbox

    from tests import test_onelibrary_track_limit as helpers

    rb_dir = stick / "PIONEER" / "rekordbox"
    db = rbox.OneLibrary(str(rb_dir / "exportLibrary.db"))
    try:
        images = {int(i.id): i.path or "" for i in db.get_images()}
        rows = {}
        for c in db.get_contents():
            cover = images.get(int(c.image_id or 0), "")
            rows[c.title] = {
                "path": c.path,
                "file": (c.file_name, int(c.file_type), c.file_size, c.sampling_rate),
                "cover": (stick / cover.lstrip("/")).read_bytes() if cover else b"",
            }
    finally:
        del db
        gc.collect()
    pdb = helpers._pdb_tracks(helpers._read_pdb(rb_dir / "export.pdb"))
    assert {t["title"]: t["path"] for t in pdb.values()} == {
        title: r["path"] for title, r in rows.items()
    }
    return rows


def _content_paths(stick: Path) -> list[str]:
    """Path of every content row (`_rows` keeps one row per title)."""
    import gc

    import rbox

    db = rbox.OneLibrary(str(stick / "PIONEER" / "rekordbox" / "exportLibrary.db"))
    try:
        return sorted(c.path or "" for c in db.get_contents())
    finally:
        del db
        gc.collect()


def _hide(*tracks: dict) -> None:
    """The music drive with these files is unplugged."""
    for t in tracks:
        path = Path(t["path"])
        path.rename(path.with_name(path.name + ".off"))


def _recorded(stick: Path) -> dict:
    return json.loads(
        (stick / "PIONEER" / usb_history.STICK_TRACKS_NAME).read_text(encoding="utf-8")
    )


def test_offline_tracks_keep_path_cover_and_file_fields_over_two_syncs(tmp_path, lib):
    source, stick = lib(20), tmp_path / "stick"
    _sync(stick, source)
    first, recorded = _rows(stick), _recorded(stick)
    assert len({r["cover"] for r in first.values()}) == 20

    _hide(*source.tracks[1::2])
    # Another order puts each track into another template slot.
    source.tracks.reverse()
    for options in ({}, {"copy_new_audio": False}):
        message = _sync(stick, source, **options)
        assert "20 tracks, 10 of them with the file already on the stick" in message
        assert _rows(stick) == first
        assert _recorded(stick) == recorded


def test_offline_track_renamed_in_the_library_keeps_its_old_file(tmp_path, lib):
    source, stick = lib(3), tmp_path / "stick"
    _sync(stick, source)
    first = _rows(stick)

    gone, online = source.tracks[0], source.tracks[1]
    _hide(gone)
    # Also converted since: the row describes the file that is on the stick.
    gone.update(artist="New Artist", title="New", path=gone["path"].replace(".mp3", ".aiff"))
    online["artist"] = "Moved"
    _sync(stick, source)
    rows = _rows(stick)
    assert rows["New"] == first["Track 0000"]
    assert rows["Track 0001"]["path"] == "/Contents/Moved/Track 0001/track_0001.mp3"

    # Drive back on: the file moves to where the new names belong.
    gone["path"] = gone["path"].replace(".aiff", ".mp3")
    Path(gone["path"] + ".off").rename(gone["path"])
    _sync(stick, source)
    assert _rows(stick)["New"]["path"] == "/Contents/New Artist/New/track_0000.mp3"
    assert not (stick / first["Track 0000"]["path"].lstrip("/")).exists()


def test_folder_of_an_offline_file_is_not_restyled(tmp_path, lib):
    source, stick = lib(2), tmp_path / "stick"
    for t in source.tracks:
        t["artist"] = "boys noize"
    _sync(stick, source)
    _hide(source.tracks[0])
    source.tracks[1]["artist"] = "Boys Noize"
    _sync(stick, source)
    paths = {r["path"].split("/")[2] for r in _rows(stick).values()}
    assert paths == {"boys noize"} == {p.name for p in (stick / "Contents").iterdir()}


def _playlist_a_then_b(source, stick: Path) -> tuple[list[dict], list[dict], dict[str, dict]]:
    """Sync "A" (first half), then only "B": the tracks of both and the rows of A's sync."""
    half = len(source.tracks) // 2
    a, b = source.tracks[:half], source.tracks[half:]
    source.playlists = [
        {"id": n, "name": n, "parent_id": "ROOT", "type": "1", "track_ids": [t["id"] for t in ts]}
        for n, ts in (("A", a), ("B", b))
    ]
    _sync(stick, source, playlist_filter=["A"])
    first = _rows(stick)
    assert set(first) == {t["title"] for t in a}
    _sync(stick, source, playlist_filter=["B"])
    assert set(_rows(stick)) == {t["title"] for t in b}
    return a, b, first


def test_playlist_of_an_earlier_sync_plays_without_the_pc_files(tmp_path, lib):
    source, stick = lib(20), tmp_path / "stick"
    a, b, first = _playlist_a_then_b(source, stick)
    _hide(*a)
    for _ in range(2):
        message = _sync(stick, source, playlist_filter=["A"])
        assert "10 tracks, 10 of them with the file already on the stick" in message
        assert _rows(stick) == first
        assert all((stick / r["path"].lstrip("/")).is_file() for r in first.values())
        assert set(_recorded(stick)["tracks"]) == {t["id"] for t in a}
        assert set(_recorded(stick)["earlier"]) == {t["id"] for t in b}


def test_reachable_track_does_not_ask_for_its_earlier_path(tmp_path, lib):
    source, stick = lib(2), tmp_path / "stick"
    (track,), _b, first = _playlist_a_then_b(source, stick)
    old = stick / first[track["title"]]["path"].lstrip("/")
    track["artist"] = "Renamed"
    assert "already on the stick" not in _sync(stick, source, playlist_filter=["A"])
    assert _rows(stick)[track["title"]]["path"] == f"/Contents/Renamed/{track['title']}/{old.name}"
    assert not old.exists()  # moved, as for any renamed track


def test_earlier_paths_that_do_not_count_give_an_empty_one(tmp_path, lib):
    source, stick = lib(12), tmp_path / "stick"
    a, b, first = _playlist_a_then_b(source, stick)
    fine, deleted, forgotten, outside, dots, owned = a
    _hide(*a)
    data = _recorded(stick)
    earlier = data["earlier"]
    (stick / earlier[deleted["id"]].lstrip("/")).unlink()
    del earlier[forgotten["id"]]
    _put(stick / "PIONEER" / "x.mp3", b"x")
    earlier[outside["id"]] = "/PIONEER/x.mp3"
    earlier[dots["id"]] = earlier[dots["id"]].replace("/Contents/", "/Contents/x/../")
    earlier[owned["id"]] = data["tracks"][b[0]["id"]].upper()
    _put(stick / "PIONEER" / usb_history.STICK_TRACKS_NAME, json.dumps(data).encode())

    assert "6 tracks, 1 of them" in _sync(stick, source, playlist_filter=["A"])
    rows = _rows(stick)
    assert rows.pop(fine["title"]) == first[fine["title"]]
    assert [r["path"] for r in rows.values()] == [""] * 5


@pytest.mark.parametrize("library", ["other", "lib"])
def test_earlier_paths_need_the_same_library_and_the_key(tmp_path, lib, library):
    """For "lib" the file is as an older version writes it: without `earlier`."""
    source, stick = lib(2), tmp_path / "stick"
    (track,), _b, _first = _playlist_a_then_b(source, stick)
    _hide(track)
    if library == "lib":
        data = _recorded(stick)
        del data["earlier"]
        _put(stick / "PIONEER" / usb_history.STICK_TRACKS_NAME, json.dumps(data).encode())
    message = _sync(stick, source, library=library, playlist_filter=["A"])
    assert "already on the stick" not in message
    assert _rows(stick)[track["title"]]["path"] == ""


def test_earlier_file_another_track_of_this_sync_uses_is_not_used_twice(tmp_path, lib):
    """Two earlier entries name one file, and a reachable track asks for a third one's."""
    source, stick = lib(8), tmp_path / "stick"
    a, b, first = _playlist_a_then_b(source, stick)
    keeps, second, third, _fourth = a
    online = b[0]
    _hide(*a)
    data = _recorded(stick)
    data["earlier"][second["id"]] = data["earlier"][keeps["id"]].upper()
    _put(stick / "PIONEER" / usb_history.STICK_TRACKS_NAME, json.dumps(data).encode())
    online.update(artist=third["artist"], title=third["title"].upper())
    third["artist"] = "Renamed since"
    other_drive = tmp_path / "other drive"
    other_drive.mkdir()
    online["path"] = str(Path(online["path"]).rename(other_drive / Path(third["path"]).name))

    _sync(stick, source, playlist_filter=["A", "B"])
    rows = _rows(stick)
    assert rows[keeps["title"]]["path"] == first[keeps["title"]]["path"]
    assert rows[second["title"]]["path"] == rows[third["title"]]["path"] == ""
    assert rows[online["title"]]["path"].casefold() == first[third["title"]]["path"].casefold()


def test_earlier_tracks_keep_path_and_embedded_cover_on_a_kept_stick_db(tmp_path, lib, monkeypatch):
    """A played track keeps the stick's own database; the cover is in the file on the stick."""
    from tests.test_usb_history import _played

    source, stick = lib(4), tmp_path / "stick"
    a, b, first = _playlist_a_then_b(source, stick)
    both = {**first, **_rows(stick)}
    assert all(r["cover"] for r in both.values())
    _hide(*a)
    _played(monkeypatch, {b[0]["title"]: 2})
    message = _sync(stick, source, playlist_filter=["A", "B"])
    assert "4 tracks, 2 of them with the file already on the stick" in message
    assert "player history" in message
    assert _rows(stick) == both


def test_earlier_path_of_a_kept_row_is_not_used_twice(tmp_path, lib, monkeypatch):
    """The track file does not know the row's track, whose PC file is out of reach too."""
    from tests.test_usb_history import _played

    source, stick = lib(4), tmp_path / "stick"
    a, b, _first = _playlist_a_then_b(source, stick)
    row, played = b
    before = _rows(stick)
    _hide(a[0], row)
    data = _recorded(stick)
    data["earlier"] = {a[0]["id"]: data["tracks"].pop(row["id"])}
    _put(stick / "PIONEER" / usb_history.STICK_TRACKS_NAME, json.dumps(data).encode())
    _played(monkeypatch, {played["title"]: 2})
    assert "player history" in _sync(stick, source, playlist_filter=["A", "B"])
    rows = _rows(stick)
    assert rows[row["title"]] == before[row["title"]]
    assert rows[a[0]["title"]]["path"] == ""


def test_paths_that_cannot_be_read_back_forget_the_earlier_files(tmp_path, lib, monkeypatch):
    source, stick = lib(2), tmp_path / "stick"
    (track,), _b, _first = _playlist_a_then_b(source, stick)
    assert set(_recorded(stick)["earlier"]) == {track["id"]}

    class Unreadable:
        def get_contents(self):
            raise RuntimeError("Diesel error: Unexpected null for non-null column")

    writer = usb_one_library.OneLibraryUsbWriter
    read_back = writer._stick_tracks
    with monkeypatch.context() as broken:
        broken.setattr(
            writer, "_stick_tracks", staticmethod(lambda _db, ids: read_back(Unreadable(), ids))
        )
        _sync(stick, source, playlist_filter=["B"])
    assert _recorded(stick)["tracks"] == _recorded(stick)["earlier"] == {}


def _twins(source, stick: Path) -> tuple[dict, dict, dict[str, dict]]:
    """Two entries with their own PC file, same bytes and name; synced, then only "C" is."""
    a, twin, other = source.tracks
    pc = Path(twin["path"]).parent.parent / "twin" / Path(a["path"]).name
    Path(twin["path"]).unlink()
    twin["path"] = str(_put(pc, Path(a["path"]).read_bytes()))
    source.playlists = [
        {"id": n, "name": n, "parent_id": "ROOT", "type": "1", "track_ids": [t["id"] for t in ts]}
        for n, ts in (("A", [a]), ("Twin", [twin]), ("Both", [a, twin]), ("C", [other]))
    ]
    _sync(stick, source, playlist_filter=["Both"])
    first = _rows(stick)
    _sync(stick, source, playlist_filter=["C"])
    return a, twin, first


@pytest.mark.parametrize("mode", ["live", "xml"])
@pytest.mark.parametrize("own_copy", [True, False], ids=["twin has its copy", "twin has none"])
def test_twin_does_not_take_the_file_of_a_track_outside_the_sync(tmp_path, lib, mode, own_copy):
    source, stick = lib(3, mode), tmp_path / "stick"
    a, twin, first = _twins(source, stick)
    if not own_copy:
        (stick / first[twin["title"]]["path"].lstrip("/")).unlink()

    _sync(stick, source, playlist_filter=["Twin"])
    assert _rows(stick)[twin["title"]]["path"] == first[twin["title"]]["path"]
    assert all((stick / r["path"].lstrip("/")).is_file() for r in first.values())

    _hide(a, twin)
    assert "2 tracks, 2 of them" in _sync(stick, source, playlist_filter=["Both"])
    assert _rows(stick) == first


@pytest.mark.parametrize("mode", ["live", "xml"])
def test_renamed_track_that_comes_back_moves_its_own_file_not_the_twins(tmp_path, lib, mode):
    source, stick = lib(3, mode), tmp_path / "stick"
    a, twin, first = _twins(source, stick)
    old_twin, old_a = (stick / first[t["title"]]["path"].lstrip("/") for t in (twin, a))
    # Without a rule the first path in the alphabet goes: that is the other one's.
    assert str(old_a) < str(old_twin)
    twin.update(artist="Renamed", title="New")

    _sync(stick, source, playlist_filter=["Twin"])
    assert _rows(stick)["New"]["path"] == f"/Contents/Renamed/New/{old_twin.name}"
    assert old_a.is_file() and not old_twin.exists()


def _new_ids(source, ids: list[str]) -> None:
    """The XML library comes back with other track ids."""
    new = dict(zip((t["id"] for t in source.tracks), ids, strict=True))
    for t in source.tracks:
        t["id"] = new[t["id"]]
    for p in source.playlists:
        p["track_ids"] = [new[tid] for tid in p["track_ids"]]


@pytest.mark.parametrize("own_copy", [True, False], ids=["twin has its copy", "twin has none"])
@pytest.mark.parametrize("reused", [True, False], ids=["ids swapped", "new ids"])
def test_twin_does_not_take_the_file_after_an_xml_library_got_new_ids(
    tmp_path, lib, own_copy, reused
):
    source, stick = lib(3, "xml"), tmp_path / "stick"
    a, twin, first = _twins(source, stick)
    if not own_copy:
        (stick / first[twin["title"]]["path"].lstrip("/")).unlink()
    _new_ids(source, [twin["id"], a["id"], "903"] if reused else ["901", "902", "903"])

    for _ in range(2):  # the first one can drop the old entry from the track file
        _sync(stick, source, playlist_filter=["Twin"])
        assert _rows(stick)[twin["title"]]["path"] == first[twin["title"]]["path"]
        assert all((stick / r["path"].lstrip("/")).is_file() for r in first.values())


def test_renamed_track_with_a_new_id_moves_its_own_file_not_the_twins(tmp_path, lib):
    source, stick = lib(3, "xml"), tmp_path / "stick"
    a, twin, first = _twins(source, stick)
    old_twin, old_a = (stick / first[t["title"]]["path"].lstrip("/") for t in (twin, a))
    assert str(old_a) < str(old_twin)
    _new_ids(source, ["901", "902", "903"])
    twin.update(artist="Renamed", title="New")

    _sync(stick, source, playlist_filter=["Twin"])
    assert _rows(stick)["New"]["path"] == f"/Contents/Renamed/New/{old_twin.name}"
    assert old_a.is_file() and not old_twin.exists()


def test_file_of_a_track_deleted_from_the_library_moves_to_its_new_entry(tmp_path, lib):
    """Imported again under another artist: moved as before, not a second copy."""
    source, stick = lib(3), tmp_path / "stick"
    a, twin, first = _twins(source, stick)
    (stick / first[twin["title"]]["path"].lstrip("/")).unlink()
    source.tracks.remove(a)
    source.playlists = [p for p in source.playlists if p["id"] == "Twin"]
    twin.update(id="5000", artist="Renamed")
    source.playlists[0]["track_ids"] = ["5000"]

    _sync(stick, source, playlist_filter=["Twin"])
    assert not (stick / first[a["title"]]["path"].lstrip("/")).exists()


def test_file_missing_on_the_stick_too_gives_an_empty_path(tmp_path, lib):
    source, stick = lib(2), tmp_path / "stick"
    _sync(stick, source)
    _hide(*source.tracks)
    (stick / _rows(stick)["Track 0000"]["path"].lstrip("/")).unlink()
    assert "2 tracks, 1 of them" in _sync(stick, source)
    rows = _rows(stick)
    assert rows["Track 0000"]["path"] == ""
    assert rows["Track 0001"]["path"].endswith("/track_0001.mp3")


def test_paths_recorded_for_another_library_are_not_used(tmp_path, lib):
    source, stick = lib(1), tmp_path / "stick"
    _sync(stick, source)
    _hide(*source.tracks)
    assert "already on the stick" not in _sync(stick, source, library="other")
    assert _rows(stick)["Track 0000"]["path"] == ""


def test_recorded_paths_outside_contents_are_ignored(tmp_path, lib, caplog):
    source, stick = lib(5), tmp_path / "stick"
    _sync(stick, source)
    _hide(*source.tracks)
    _put(tmp_path / "outside.mp3", b"x")
    _put(stick / "PIONEER" / "inside.mp3", b"x")
    data = _recorded(stick)
    bad = [
        "/Contents/../../outside.mp3",
        "/Contents/../PIONEER/inside.mp3",
        str(tmp_path / "outside.mp3"),
        "/Contents/a\0b.mp3",
        "/Contents",
    ]
    data["tracks"] = dict(zip(data["tracks"], bad, strict=True))
    _put(stick / "PIONEER" / usb_history.STICK_TRACKS_NAME, json.dumps(data).encode())

    assert "already on the stick" not in _sync(stick, source)
    assert {r["path"] for r in _rows(stick).values()} == {""}
    assert "is outside Contents, ignored" in caplog.text


def test_one_file_never_goes_to_two_tracks(tmp_path, lib):
    source, stick = lib(4), tmp_path / "stick"
    _sync(stick, source)
    first = _rows(stick)
    a, b, c, online = source.tracks
    _hide(a, b, c)
    # b's id names a's file. c got another artist in the library, its file still lies
    # under the old one, and that is where the reachable track belongs now.
    data = _recorded(stick)
    data["tracks"][b["id"]] = "/Contents/x/../" + data["tracks"][a["id"]].split("/", 2)[2]
    _put(stick / "PIONEER" / usb_history.STICK_TRACKS_NAME, json.dumps(data).encode())
    online.update(artist=c["artist"], title=c["title"].upper())
    c["artist"] = "Renamed since"
    other_drive = tmp_path / "other drive"
    other_drive.mkdir()
    online["path"] = str(Path(online["path"]).rename(other_drive / Path(c["path"]).name))

    assert "4 tracks, 1 of them" in _sync(stick, source)
    rows = _rows(stick)
    assert rows[a["title"]]["path"] == first[a["title"]]["path"]
    assert rows[b["title"]]["path"] == rows[c["title"]]["path"] == ""
    assert rows[online["title"]]["path"].casefold() == first[c["title"]]["path"].casefold()


def test_reachable_namesake_leaves_the_file_of_the_offline_track(tmp_path, lib):
    """It asks for the path the offline track's file has: it gets a file of its own."""
    source, stick = lib(3), tmp_path / "stick"
    _sync(stick, source)
    first = _rows(stick)
    _a, offline, online = source.tracks
    kept = stick / first[offline["title"]]["path"].lstrip("/")
    before = kept.read_bytes()
    _hide(offline)
    online.update(artist=offline["artist"], title=offline["title"].upper())
    other_drive = tmp_path / "other drive"
    other_drive.mkdir()
    online["path"] = str(Path(online["path"]).rename(other_drive / Path(offline["path"]).name))

    for _ in range(2):  # the second sync finds both files where the first one left them
        assert "3 tracks, 1 of them" in _sync(stick, source)
        rows = _rows(stick)
        assert rows[offline["title"]]["path"] == first[offline["title"]]["path"]
        assert kept.read_bytes() == before
        own = stick / rows[online["title"]]["path"].lstrip("/")
        assert own.name == f"{kept.stem} ({online['id']}){kept.suffix}"
        assert own.read_bytes() == Path(online["path"]).read_bytes() != before


def _namesakes(source, tmp_path, artist="Artist.") -> tuple[dict, dict]:
    """Two tracks with the same artist, title and file name in two PC folders."""
    a, b = source.tracks[:2]
    folder = tmp_path / "second folder"
    folder.mkdir()
    # Windows creates the folder without the last dot, the record has it.
    a["artist"] = artist
    b.update(artist=a["artist"], title=a["title"], album="Twin")
    b["path"] = str(Path(b["path"]).rename(folder / Path(a["path"]).name))
    return a, b


def test_namesakes_keep_their_own_files_while_offline(tmp_path, lib):
    source, stick = lib(3), tmp_path / "stick"
    a, b = _namesakes(source, tmp_path)
    _sync(stick, source)
    recorded = _recorded(stick)
    assert recorded["tracks"][a["id"]] != recorded["tracks"][b["id"]]

    for hidden, count in ((b, 1), (a, 2)):
        _hide(hidden)
        assert f"3 tracks, {count} of them" in _sync(stick, source)
        assert _content_paths(stick) == sorted(recorded["tracks"].values())
        assert _recorded(stick) == recorded


@pytest.mark.parametrize("artist", ["Artist", "Artist."])
@pytest.mark.parametrize("gone", ["the one whose file it is", "the other one"])
def test_one_file_for_two_namesakes_from_an_older_version(tmp_path, lib, gone, artist):
    """Older versions wrote one file for both. The offline track stays playable with it."""
    source, stick = lib(3), tmp_path / "stick"
    a, b = _namesakes(source, tmp_path, artist)
    _sync(stick, source)
    data = _recorded(stick)
    shared, own = data["tracks"][a["id"]], data["tracks"][b["id"]]
    (stick / own.lstrip("/")).unlink()
    data["tracks"][b["id"]] = shared
    _put(stick / "PIONEER" / usb_history.STICK_TRACKS_NAME, json.dumps(data).encode())
    on_stick = stick / shared.lstrip("/")
    before = on_stick.read_bytes()

    hidden = a if gone == "the one whose file it is" else b
    _hide(hidden)
    assert "3 tracks, 1 of them" in _sync(stick, source)
    now = _recorded(stick)["tracks"]
    assert now[hidden["id"]] == shared
    assert now[a["id"]] == shared
    assert now[b["id"]] == (own if hidden is a else shared)
    assert on_stick.read_bytes() == before

    Path(hidden["path"] + ".off").rename(hidden["path"])  # the drive is back
    _sync(stick, source)
    now = _recorded(stick)["tracks"]
    assert (now[a["id"]], now[b["id"]]) == (shared, own)
    for t in (a, b):
        assert (stick / now[t["id"]].lstrip("/")).read_bytes() == Path(t["path"]).read_bytes()


def test_cover_from_the_pc_folder_survives_without_the_pc_file(tmp_path, lib):
    """Folder.jpg is never copied to the stick: the cover of the last sync stays."""
    from mutagen.id3 import ID3
    from PIL import Image

    source, stick = lib(4), tmp_path / "stick"
    for i, t in enumerate(source.tracks[:3]):
        ID3(t["path"]).delete(t["path"])
        audio = Path(t["path"])
        folder = tmp_path / f"album {i}"
        folder.mkdir()
        t["path"] = str(audio.rename(folder / audio.name))
        Image.new("RGB", (90, 90), (80 * i, 10, 90)).save(folder / "folder.jpg")
    source.tracks[0]["artist"] = "Artist."  # a folder Windows spells without the dot
    _sync(stick, source)
    first = _rows(stick)
    assert len({r["cover"] for r in first.values()} - {b""}) == 4

    gone = source.tracks[:2]
    _hide(*gone)
    for t in gone:
        (Path(t["path"]).parent / "folder.jpg").rename(Path(t["path"]).parent / "folder.off")
    source.tracks.reverse()  # other slots, other image ids
    for _ in range(2):
        _sync(stick, source)
        assert _rows(stick) == first

    # A PC file without any cover source loses its cover, as before.
    (Path(source.tracks[1]["path"]).parent / "folder.jpg").unlink()
    _sync(stick, source)
    covers = {title: r["cover"] for title, r in _rows(stick).items()}
    assert covers == {t: b"" if t == "Track 0002" else r["cover"] for t, r in first.items()}


def test_cover_path_outside_the_artwork_folder_is_not_read(tmp_path):
    from app import usb_artwork

    pioneer = tmp_path / "PIONEER"
    for folder in (tmp_path, pioneer / "Artwork" / "00001"):
        _put(folder / "a1.jpg", b"small")
        _put(folder / "a1_m.jpg", b"medium")

    good = usb_artwork.read_kept_cover(pioneer, 1, "/PIONEER/Artwork/00001/a1.jpg", {"1": "d"})
    assert good == usb_artwork.KeptCover(b"small", b"medium", "d")
    for bad in ("/PIONEER/Artwork/../../a1.jpg", str(tmp_path / "a1.jpg"), "/PIONEER/a\0.jpg"):
        assert usb_artwork.read_kept_cover(pioneer, 1, bad, {}) is None


def test_xml_library_needs_the_path_the_track_leads_to(tmp_path, lib):
    """Ids of an XML library are not stable: id 1001 may be another song after a re-import."""
    source, stick = lib(2, mode="xml"), tmp_path / "stick"
    _sync(stick, source)
    first = _rows(stick)
    _hide(*source.tracks)
    source.tracks[1]["title"] = "Another Song"
    assert "2 tracks, 1 of them" in _sync(stick, source)
    rows = _rows(stick)
    assert rows["Track 0000"] == first["Track 0000"]
    assert rows["Another Song"]["path"] == ""
