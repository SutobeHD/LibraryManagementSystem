"""Tracks with the same artist, title and file name are separate files on the stick.

`Contents/<artist>/<title>/<file>` does not tell two versions of a track apart: both
writers copied them to one path, the last one won and both rows played it (measured
2026-12-26: 4 such pairs in a library of 4943 files, 2 of them with different sizes).

The tests run the real `UsbSyncEngine` against a stick folder under `tmp_path`, once as
a Rekordbox library (rekordbox.xml from `rbox.MasterDb`, here a stand-in) and once as an
XML library. Every row is checked by the bytes of the file it points at.
"""

from __future__ import annotations

import gc
import os
import time
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import anlz_sidecar, library_source, usb_manager, usb_one_library
from app.usb_manager import UsbSyncEngine
from app.usb_one_library import TrackNames
from tests.test_anlz_usb_export import _source_trio

rbox = pytest.importorskip("rbox")

from tests.test_onelibrary_track_limit import _Source  # noqa: E402
from tests.test_usb_lookup_batching import FakeMasterDb  # noqa: E402

LOW, HIGH = "101", "202"


class Lab:
    """A library, a stick folder and the count of files a sync copied."""

    def __init__(self, tmp: Path, mode: str) -> None:
        self.tmp, self.mode = tmp, mode
        self.stick, self.music = tmp / "stick", tmp / "music"
        self.stick.mkdir()
        self.tracks: list[dict] = []
        self.on_list: list[str] = []
        self.copied: list[Path] = []
        self.sidecar = _source_trio(tmp / "side").parent

    def add(self, tid: str, rel: str, data: bytes, artist="Boys Noize", title="Xpress") -> None:
        audio = self.music / rel
        audio.parent.mkdir(parents=True, exist_ok=True)
        audio.write_bytes(data)
        self.tracks.append(
            {
                "id": tid,
                "title": title,
                "artist": artist,
                "album": "",
                "genre": "",
                "key": "",
                "label": "",
                "bpm": 128.0,
                # The one field that names the track in its exportLibrary.db row.
                "duration_ms": int(tid) * 1000,
                "path": str(audio),
            }
        )
        self.on_list.append(tid)

    @property
    def source(self) -> _Source:
        playlist = {"id": "p", "name": "P", "parent_id": "ROOT", "type": "1"}
        src = _Source(self.tracks, [playlist | {"track_ids": self.on_list}], self.sidecar)
        src.mode = self.mode
        return src

    def master_db(self) -> FakeMasterDb:
        names = sorted({t["artist"] for t in self.tracks})
        contents = [
            SimpleNamespace(
                id=t["id"],
                title=t["title"],
                artist_id=str(names.index(t["artist"]) + 1),
                album_id=None,
                genre_id="",
                bpm=12800,
                rating=0,
                color_id=0,
                key_id="",
                length=int(t["id"]),
                folder_path=t["path"],
                file_name_l=Path(t["path"]).name,
            )
            for t in self.tracks
        ]
        artists = [SimpleNamespace(id=str(i), name=n) for i, n in enumerate(names, 1)]
        songs = {"p": [SimpleNamespace(id=i) for i in self.on_list]}
        playlists = [SimpleNamespace(id="p", name="P", attribute=0, parent_id="root", seq=1)]
        return FakeMasterDb(contents, artists, [], playlists, songs)

    def engine(self) -> UsbSyncEngine:
        name = "library.xml" if self.mode == "xml" else "master.db"
        return UsbSyncEngine(str(self.tmp / name), str(self.stick), "FAT32")

    def sync(self, playlists: list[str] | None = None) -> int:
        """One sync with a fresh engine; how many files it copied."""
        self.copied.clear()
        profile = {"device_id": "d", "drive": str(self.stick)}
        engine = self.engine()
        events = list(
            engine.sync_playlists(profile, playlists)
            if playlists
            else engine.sync_collection(profile)
        )
        assert events[-1]["stage"] == "complete", events[-3:]
        gc.collect()
        return len(self.copied)

    def row_files(self) -> dict[str, Path]:
        """Track id -> the file its exportLibrary.db row plays."""
        db = rbox.OneLibrary(str(self.stick / "PIONEER" / "rekordbox" / "exportLibrary.db"))
        try:
            return {
                str(c.length): self.stick / c.path.lstrip("/")
                for c in db.get_contents()
                if not (c.title or "").startswith("__placeholder_")
            }
        finally:
            del db
            gc.collect()

    def playlist(self) -> list[str]:
        """Track ids of the stick's playlist P, in order."""
        db = rbox.OneLibrary(str(self.stick / "PIONEER" / "rekordbox" / "exportLibrary.db"))
        try:
            lists = [p for p in db.get_playlists() if p.name == "P"]
            return [str(c.length) for c in db.get_playlist_contents(lists[0].id)]
        finally:
            del db
            gc.collect()

    def xml_files(self) -> dict[str, Path]:
        """Track id -> the file its rekordbox.xml entry plays."""
        root = ET.parse(self.stick / "PIONEER" / "rekordbox.xml").getroot()
        out = {}
        for node in root.iter("TRACK"):
            if node.get("Location"):
                loc = urllib.parse.unquote(node.get("Location"))
                out[node.get("TrackID")] = self.stick / loc[loc.index("Contents/") :]
        return out

    def audio(self) -> list[str]:
        root = self.stick / "Contents"
        return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())

    def check(self, ids: list[str] | None = None) -> dict[str, Path]:
        """Every row and every XML entry plays the bytes of its own PC file."""
        rows, entries = self.row_files(), self.xml_files()
        ids = ids or [t["id"] for t in self.tracks]
        assert sorted(rows) == sorted(entries) == sorted(ids)
        for t in self.tracks:
            if t["id"] in ids:
                want = Path(t["path"]).read_bytes()
                assert rows[t["id"]].read_bytes() == want, t["id"]
                assert entries[t["id"]].read_bytes() == want, t["id"]
        return rows


@pytest.fixture(params=["live", "xml"])
def lab(request, tmp_path: Path, monkeypatch) -> Lab:
    def boom(*_a, **_k):
        raise AssertionError("sync must use the sidecar, not re-analyse")

    monkeypatch.setattr(anlz_sidecar, "write_companion_anlz", boom)
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    monkeypatch.setattr(usb_manager, "PROFILES_FILE", tmp_path / "usb_profiles.json")
    monkeypatch.setattr(usb_manager.UsbProfileManager, "save_profile", lambda p: p)
    out = Lab(tmp_path, request.param)
    monkeypatch.setattr(library_source, "from_db", lambda _db: out.source)
    monkeypatch.setattr(rbox, "MasterDb", lambda _path: out.master_db())

    atomic, stream = usb_one_library._copy_file_atomic, UsbSyncEngine._copy_into_stick

    def count_atomic(src, dst, *a, **k):
        if "Contents" in Path(dst).parts:
            out.copied.append(Path(dst))
        return atomic(src, dst, *a, **k)

    def count_stream(self, src, dest):
        done = stream(self, src, dest)
        if done:
            out.copied.append(Path(dest))
        return done

    monkeypatch.setattr(usb_one_library, "_copy_file_atomic", count_atomic)
    monkeypatch.setattr(UsbSyncEngine, "_copy_into_stick", count_stream)
    return out


def _old_stick(lab: Lab) -> None:
    """A sync from before the fix: every track gets the path it asked for."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(TrackNames, "settle", lambda *_a, **_k: None)
        lab.sync()


def _pair(
    lab: Lab, first: bytes = b"\xff\xfb" + b"A" * 90, second: bytes = b"\xff\xfb" + b"B" * 90
):
    # The higher id comes first: the library's order must not decide.
    lab.add(HIGH, "v2/xpress.mp3", second)
    lab.add(LOW, "v1/xpress.mp3", first)


@pytest.mark.parametrize("size", [90, 40], ids=["same-size", "other-size"])
def test_two_tracks_get_two_files_and_a_second_sync_copies_nothing(lab: Lab, size: int) -> None:
    _pair(lab, second=b"\xff\xfb" + b"B" * size)
    assert lab.sync() == 2
    rows = lab.check()
    if lab.mode == "live":
        assert lab.audio() == [
            "Boys Noize/Xpress/xpress (202).mp3",
            "Boys Noize/Xpress/xpress.mp3",
        ]
        assert rows[LOW].name == "xpress.mp3"
    assert len(lab.audio()) == 2
    assert lab.sync() == 0
    assert lab.check() == rows
    # Another track order in the library changes nothing either.
    lab.tracks.reverse()
    assert lab.sync() == 0
    assert lab.check() == rows


def test_names_that_differ_only_in_case(lab: Lab) -> None:
    lab.add(LOW, "v1/Xpress.mp3", b"\xff\xfb" + b"A" * 90)
    lab.add(HIGH, "v2/XPRESS.MP3", b"\xff\xfb" + b"B" * 90, artist="BOYS NOIZE", title="xpress")
    assert lab.sync() == 2
    rows = lab.check()
    assert len({str(p).casefold() for p in rows.values()}) == 2
    assert lab.sync() == 0
    assert lab.check() == rows


@pytest.mark.parametrize("leaves", [LOW, HIGH])
def test_one_leaves_the_playlist_and_comes_back(lab: Lab, leaves: str) -> None:
    _pair(lab)
    stays = HIGH if leaves == LOW else LOW
    lab.sync(["p"])
    rows = lab.check()
    lab.on_list = [stays]
    assert lab.sync(["p"]) == 0
    assert lab.check([stays])[stays] == rows[stays]
    lab.on_list = [LOW, HIGH]
    lab.sync(["p"])
    assert lab.check() == rows
    assert lab.sync(["p"]) == 0


def test_the_second_one_joins_later(lab: Lab) -> None:
    """The higher id is on the stick alone first: it keeps the plain name."""
    _pair(lab)
    lab.on_list = [HIGH]
    assert lab.sync(["p"]) == 1
    alone = lab.check([HIGH])[HIGH]
    lab.on_list = [HIGH, LOW]
    assert lab.sync(["p"]) == 1
    assert lab.check()[HIGH] == alone


def test_long_names_keep_their_suffix_on_fat32(lab: Lab) -> None:
    name = "n" * 120 + ".mp3"
    title = "T" * 90
    lab.add(LOW, f"v1/{name}", b"\xff\xfb" + b"A" * 90, title=title)
    lab.add(HIGH, f"v2/{name}", b"\xff\xfb" + b"B" * 90, title=title)
    assert lab.sync() == 2
    rows = lab.check()
    assert all(len(str(p)) <= 240 for p in rows.values())
    assert all(p.suffix == ".mp3" for p in rows.values())
    assert lab.sync() == 0
    assert lab.check() == rows


def test_the_same_source_file_twice_stays_one_file(lab: Lab) -> None:
    lab.add(LOW, "v1/xpress.mp3", b"\xff\xfb" + b"A" * 90)
    lab.add(HIGH, "v1/xpress.mp3", b"\xff\xfb" + b"A" * 90)
    assert lab.sync() == 1
    lab.check()
    assert lab.audio() == ["Boys Noize/Xpress/xpress.mp3"]
    assert lab.sync() == 0


def test_a_stick_from_before_the_fix_is_healed(lab: Lab) -> None:
    _pair(lab)
    _old_stick(lab)
    assert lab.audio() == ["Boys Noize/Xpress/xpress.mp3"]
    # The old file belongs to one of the two: only the other one is copied.
    assert lab.sync() == 1
    rows = lab.check()
    assert len(lab.audio()) == 2
    assert lab.sync() == 0
    assert lab.check() == rows


def test_an_artist_rename_moves_both_files(lab: Lab) -> None:
    """The relocation pass takes each track's own file along, not the other one's."""
    _pair(lab)
    lab.sync()
    names = {tid: p.name for tid, p in lab.check().items()}
    for t in lab.tracks:
        t["artist"] = "Boys Noize Records"
    assert lab.sync() == 0
    rows = lab.check()
    assert {tid: p.name for tid, p in rows.items()} == names
    assert len(lab.audio()) == 2
    assert all(a.startswith("Boys Noize Records/") for a in lab.audio())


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


def test_tracks_nobody_shares_a_path_with_keep_it(tmp_path: Path) -> None:
    contents = tmp_path / "stick" / "Contents"
    asked = [
        ("1", str(tmp_path / "a.mp3"), contents / "A" / "T" / "a.mp3"),
        ("2", str(tmp_path / "b.mp3"), contents / "A" / "T" / "b.mp3"),
        ("3", str(tmp_path / "c" / "a.mp3"), contents / "B" / "T" / "a.mp3"),
    ]
    names = TrackNames(contents)
    names.settle(asked)
    assert [names.dest(i, raw) for i, _s, raw in asked] == [raw for _i, _s, raw in asked]
    assert not any(names.is_shared(i) for i, _s, _r in asked)


def test_a_suffix_never_lands_on_a_third_track(tmp_path: Path) -> None:
    """A PC file that is itself called `song (2).mp3` keeps its name."""
    folder = tmp_path / "stick" / "Contents" / "A" / "T"
    asked = [
        ("1", str(tmp_path / "v1" / "song.mp3"), folder / "song.mp3"),
        ("2", str(tmp_path / "v2" / "song.mp3"), folder / "song.mp3"),
        ("3", str(tmp_path / "v3" / "song (2).mp3"), folder / "song (2).mp3"),
    ]
    names = TrackNames(tmp_path / "stick" / "Contents")
    names.settle(asked)
    got = [names.dest(i, raw).name for i, _s, raw in asked]
    assert got == ["song.mp3", "song (2-2).mp3", "song (2).mp3"]


@pytest.mark.parametrize("name", ["x" * 251 + ".mp3", "ü" * 251 + ".mp3"])
def test_the_suffix_survives_the_name_limit(tmp_path: Path, name: str) -> None:
    folder = tmp_path / "Contents" / "A"
    names = TrackNames(tmp_path / "Contents")
    names.settle([(i, str(tmp_path / i / name), folder / name) for i in ("1", "2")])
    dest = names.dest("2", folder / name)
    assert dest.name.endswith(" (2).mp3")
    assert len(dest.name) == 255
    assert os.path.normcase(dest.parent) == os.path.normcase(folder)


# 40 characters are the cut of a folder name; a dot in last place goes with it.
CUT = "Orchestra of the Extraordinary Gentlemen"[:39]


def test_a_folder_name_cut_at_a_dot(lab: Lab) -> None:
    """Such a track syncs once, stays put, and an artist rename brings its file along."""
    lab.add(LOW, "v1/xpress.mp3", b"\xff\xfb" + b"A" * 90, artist=CUT + ". Live")
    assert lab.sync() == 1
    rows = lab.check()
    assert rows[LOW].parent.parent.name == CUT
    assert lab.sync() == 0
    assert lab.check() == rows
    lab.tracks[0]["artist"] = "Other"
    assert lab.sync() == 0
    lab.check()
    lab.tracks[0]["artist"] = CUT + ". Live"
    assert lab.sync() == 0
    assert lab.check() == rows
    assert len(lab.audio()) == 1


def test_a_stick_with_the_dot_folder_of_an_older_sync(lab: Lab) -> None:
    """Folders used to keep the dot: the file is taken over, not copied again."""
    lab.add(LOW, "v1/xpress.mp3", b"\xff\xfb" + b"A" * 90, artist=CUT + ". Live")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            UsbSyncEngine, "_folder_name", lambda self, n: self._clean_filename(n)[:40].strip()
        )
        assert lab.sync() == 1
    assert lab.row_files()[LOW].parent.parent.name == CUT + "."
    for _ in range(2):
        assert lab.sync() == 0
        assert lab.check()[LOW].parent.parent.name == CUT
        assert len(lab.audio()) == 1


def test_folders_that_differ_only_in_the_last_dot(lab: Lab) -> None:
    """One folder on the stick, so the two tracks need two file names."""
    lab.add(HIGH, "v2/xpress.mp3", b"\xff\xfb" + b"B" * 90, artist=CUT + ". Live")
    lab.add(LOW, "v1/xpress.mp3", b"\xff\xfb" + b"A" * 90, artist=CUT)
    assert lab.sync() == 2
    rows = lab.check()
    assert len(lab.audio()) == 2
    assert lab.sync() == 0
    assert lab.check() == rows
