"""Batched master.db lookups in the USB scan / diff / legacy-export paths.

`app/usb_manager.py` used to pay one rbox round-trip per track for artist and
album names, open master.db once per reader, and match the diff with a scan of
every USB track per missing local track. These tests pin the batched shape
with a counting fake `rbox` module (5k tracks, no real master.db):

* one `MasterDb` open per diff / per legacy export,
* one bulk `get_artists()` / `get_albums()` call per batch, zero `*_by_id`,
* the diff counts every track once: add + update + unchanged is the local total,
  remove + update + unchanged the stick's.
"""

from __future__ import annotations

import random
import sys
import types
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import usb_manager
from app.usb_manager import UsbSyncEngine, _match_updates, _NameLookup, _split_unchanged

N_TRACKS = 5000
N_ARTISTS = 40
N_ALBUMS = 25


class FakeMasterDb:
    """Counts every getter call; mirrors the rbox 0.1.7 MasterDb read surface.

    Deliberately has no `get_artist` / `get_album` — rbox doesn't either.
    """

    def __init__(self, contents, artists, albums, playlists=(), playlist_songs=None):
        self.calls: Counter[str] = Counter()
        self._contents = list(contents)
        self._artists = list(artists)
        self._albums = list(albums)
        self._playlists = list(playlists)
        self._playlist_songs = playlist_songs or {}

    def get_contents(self):
        self.calls["get_contents"] += 1
        return list(self._contents)

    def get_artists(self):
        self.calls["get_artists"] += 1
        return list(self._artists)

    def get_albums(self):
        self.calls["get_albums"] += 1
        return list(self._albums)

    def get_artist_by_id(self, ident):
        self.calls["get_artist_by_id"] += 1
        return next((a for a in self._artists if str(a.id) == str(ident)), None)

    def get_album_by_id(self, ident):
        self.calls["get_album_by_id"] += 1
        return next((a for a in self._albums if str(a.id) == str(ident)), None)

    def get_playlists(self):
        self.calls["get_playlists"] += 1
        return list(self._playlists)

    def get_playlist_by_id(self, ident):
        self.calls["get_playlist_by_id"] += 1
        return next((p for p in self._playlists if str(p.id) == str(ident)), None)

    def get_playlist_contents(self, ident):
        self.calls["get_playlist_contents"] += 1
        return list(self._playlist_songs.get(str(ident), []))


def _library(audio_root: Path | None = None, n: int = N_TRACKS):
    artists = [SimpleNamespace(id=str(i), name=f"Artist {i}") for i in range(1, N_ARTISTS + 1)]
    albums = [SimpleNamespace(id=str(i), name=f"Album {i}") for i in range(1, N_ALBUMS + 1)]
    contents = []
    for i in range(1, n + 1):
        folder = str(audio_root / f"t{i}.mp3") if audio_root else f"Z:/does-not-exist/t{i}.mp3"
        contents.append(
            SimpleNamespace(
                id=str(i),
                title=f"Track {i}",
                # Every 7th track has no artist, every 5th no album.
                artist_id=None if i % 7 == 0 else str(i % N_ARTISTS + 1),
                album_id=None if i % 5 == 0 else str(i % N_ALBUMS + 1),
                genre_id="",
                bpm=12800,
                rating=0,
                color_id=0,
                key_id="",
                length=300,
                folder_path=folder,
                file_name_l=f"t{i}.mp3",
            )
        )
    return contents, artists, albums


@pytest.fixture
def fake_rbox(monkeypatch):
    """Install a fake `rbox` module: `MasterDb(...)` returns `state["db"]`,
    `OneLibrary(...)` (the stick's exportLibrary.db) returns `state["usb"]`."""
    state: dict = {"opens": 0, "db": None, "usb": None}

    def _open(path):
        state["opens"] += 1
        if state["db"] is None:
            raise RuntimeError("cannot open")
        return state["db"]

    def _open_stick(path):
        if state["usb"] is None:
            raise RuntimeError("cannot open stick db")
        return state["usb"]

    mod = types.ModuleType("rbox")
    mod.MasterDb = _open  # type: ignore[attr-defined]
    mod.OneLibrary = _open_stick  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "rbox", mod)
    return state


# ---------------------------------------------------------------------------
# _NameLookup
# ---------------------------------------------------------------------------


class TestNameLookup:
    def test_one_bulk_call_for_many_lookups(self) -> None:
        contents, artists, albums = _library()
        db = FakeMasterDb(contents, artists, albums)
        lookup = _NameLookup(db, "get_artists", "get_artist_by_id")
        names = [lookup(c.artist_id) for c in contents]
        assert db.calls["get_artists"] == 1
        assert db.calls["get_artist_by_id"] == 0
        assert names[0] == "Artist 2"
        assert names[6] == ""  # track 7: no artist

    def test_unknown_and_falsy_ids_are_empty(self) -> None:
        db = FakeMasterDb([], [SimpleNamespace(id="1", name=None)], [])
        lookup = _NameLookup(db, "get_artists", "get_artist_by_id")
        assert lookup(None) == ""
        assert lookup("") == ""
        assert lookup(0) == ""
        assert lookup("999") == ""
        assert lookup("1") == ""  # name None → "" like `getattr(...) or ""`
        assert db.calls["get_artist_by_id"] == 0

    def test_int_and_str_ids_hit_the_same_entry(self) -> None:
        db = FakeMasterDb([], [SimpleNamespace(id=12, name="Twelve")], [])
        lookup = _NameLookup(db, "get_artists", "get_artist_by_id")
        assert lookup("12") == "Twelve"
        assert lookup(12) == "Twelve"

    def test_bulk_failure_falls_back_to_memoised_by_id(self) -> None:
        contents, artists, albums = _library()
        db = FakeMasterDb(contents, artists, albums)

        def _boom():
            db.calls["get_artists"] += 1
            raise RuntimeError("bad row")

        db.get_artists = _boom  # type: ignore[method-assign]
        lookup = _NameLookup(db, "get_artists", "get_artist_by_id")
        names = [lookup(c.artist_id) for c in contents]
        assert names[0] == "Artist 2"
        # One by-id call per DISTINCT artist, not per track.
        assert db.calls["get_artist_by_id"] == N_ARTISTS

    def test_by_id_failure_in_fallback_is_empty_and_memoised(self) -> None:
        db = FakeMasterDb([], [], [])
        db.get_artists = lambda: (_ for _ in ()).throw(RuntimeError("x"))  # type: ignore[method-assign]

        def _raise(ident):
            db.calls["get_artist_by_id"] += 1
            raise RuntimeError("row gone")

        db.get_artist_by_id = _raise  # type: ignore[method-assign]
        lookup = _NameLookup(db, "get_artists", "get_artist_by_id")
        assert lookup("5") == ""
        assert lookup("5") == ""
        assert db.calls["get_artist_by_id"] == 1


# ---------------------------------------------------------------------------
# calculate_diff — one open, bulk artist names
# ---------------------------------------------------------------------------


class TestCalculateDiffBatching:
    def test_one_open_and_constant_getter_calls(self, tmp_path: Path, fake_rbox) -> None:
        contents, artists, albums = _library()
        db = FakeMasterDb(contents, artists, albums, playlists=[SimpleNamespace(id="p1", name="A")])
        fake_rbox["db"] = db
        engine = UsbSyncEngine(str(tmp_path / "master.db"), str(tmp_path / "usb"))

        diff = engine.calculate_diff()

        assert fake_rbox["opens"] == 1  # was 2 (tracks reader + playlists reader)
        assert db.calls["get_artists"] == 1
        assert db.calls["get_artist_by_id"] == 0
        assert db.calls["get_contents"] == 1
        assert db.calls["get_playlists"] == 1
        assert diff["total_local"] == N_TRACKS
        assert diff["tracks"]["to_add"] == N_TRACKS  # empty stick
        assert diff["playlists"]["local_total"] == 1

    def test_local_tracks_carry_real_artist_names(self, tmp_path: Path, fake_rbox) -> None:
        contents, artists, albums = _library(n=14)
        fake_rbox["db"] = FakeMasterDb(contents, artists, albums)
        engine = UsbSyncEngine(str(tmp_path / "master.db"), str(tmp_path / "usb"))
        tracks = engine._read_local_tracks()
        assert tracks["1"]["ArtistName"] == "Artist 2"
        assert tracks["7"]["ArtistName"] == ""
        assert tracks["7"]["ArtistID"] == ""

    def test_open_failure_returns_empty_without_second_open(
        self, tmp_path: Path, fake_rbox
    ) -> None:
        fake_rbox["db"] = None
        engine = UsbSyncEngine(str(tmp_path / "master.db"), str(tmp_path / "usb"))
        diff = engine.calculate_diff()
        assert fake_rbox["opens"] == 1
        assert diff["total_local"] == 0
        assert diff["playlists"]["local_total"] == 0


# ---------------------------------------------------------------------------
# _split_unchanged + _match_updates — every track counts once
#
# These tests used to compare `_match_updates` with a verbatim copy of the old
# nested loop. That loop was the bug: it let two library tracks take the same
# stick row, left every update in `to_add` and `to_remove` as well, and saw only
# one of several tracks with an equal hash. The reference below is the new rule
# written as plain list scans.
# ---------------------------------------------------------------------------


def _reference_diff(local_tracks, usb_tracks):
    """The matching rule as a naive scan: (to_add, to_update pairs, to_remove, unchanged)."""

    def name(track):
        return ((track["Title"] or "").lower(), (track["ArtistName"] or "").lower())

    def take(rows, wanted):
        hit = next((i for i, row in enumerate(rows) if wanted(row)), None)
        return None if hit is None else rows.pop(hit)

    usb_left = list(usb_tracks.values())
    local_left = []
    unchanged = 0
    for lt in local_tracks.values():
        if take(usb_left, lambda ut, lt=lt: ut["_hash"] == lt["_hash"]) is None:
            local_left.append(lt)
        else:
            unchanged += 1
    to_add, to_update = [], []
    for lt in local_left:
        ut = take(usb_left, lambda ut, lt=lt: name(ut) == name(lt))
        if ut is None:
            to_add.append(lt)
        else:
            to_update.append({"local": lt, "usb": ut})
    return to_add, to_update, usb_left, unchanged


def _track(tid, title, artist, duration, bpm):
    t = {"ID": tid, "Title": title, "ArtistName": artist, "Duration": duration, "BPM": bpm}
    t["_hash"] = f"{title}|{artist}|{duration}|{bpm}"
    return t


def _random_side(rng: random.Random, prefix: str, n: int) -> dict[str, dict]:
    titles = ["Intro", "intro", "INTRO", "Drift", "Bloom", "Night Run", "ÄÖÜ", ""]
    artists = ["DJ A", "dj a", "B", "", "Ünder", "C c"]
    return {
        f"{prefix}{i}": _track(
            f"{prefix}{i}",
            rng.choice(titles),
            rng.choice(artists),
            rng.choice([300, 301]),
            rng.choice([12800, 12900]),
        )
        for i in range(n)
    }


def _pairs(updates):
    return [(id(u["local"]), id(u["usb"])) for u in updates]


def _ids(tracks):
    return [t["ID"] for t in tracks]


class TestMatchUpdates:
    @pytest.mark.parametrize("seed", range(25))
    def test_randomised_fixture_matches_the_rule(self, seed: int) -> None:
        rng = random.Random(seed)
        local = _random_side(rng, "L", rng.randint(0, 60))
        usb = _random_side(rng, "U", rng.randint(0, 60))

        local_left, usb_left = _split_unchanged(local, usb)
        to_add, to_update, to_remove = _match_updates(local_left, usb_left)
        unchanged = len(local) - len(local_left)

        # Which of several equal-hash rows is the surplus one is free; the counts are not.
        ref_add, ref_update, ref_remove, ref_unchanged = _reference_diff(local, usb)
        assert unchanged == ref_unchanged == len(usb) - len(usb_left)
        assert Counter(t["_hash"] for t in to_add) == Counter(t["_hash"] for t in ref_add)
        assert len(to_update) == len(ref_update)
        assert len(to_remove) == len(ref_remove)
        assert len(to_add) + len(to_update) + unchanged == len(local)
        assert len(to_remove) + len(to_update) + unchanged == len(usb)
        # One-to-one: no stick row serves two library tracks.
        paired = _pairs(to_update)
        assert len({u for _, u in paired}) == len({lo for lo, _ in paired}) == len(to_update)

    def test_first_usb_match_in_stick_order_wins(self) -> None:
        local = [_track("L1", "Drift", "A", 300, 1)]
        usb = [_track("U1", "drift", "a", 999, 1), _track("U2", "DRIFT", "A", 998, 1)]
        to_add, to_update, to_remove = _match_updates(local, usb)
        assert to_add == []
        assert [(u["local"]["ID"], u["usb"]["ID"]) for u in to_update] == [("L1", "U1")]
        assert _ids(to_remove) == ["U2"]

    def test_none_artist_on_stick_no_longer_crashes(self) -> None:
        # USB `LEFT JOIN djmdArtist` miss → ArtistName None; it counts as "".
        local = [_track("L1", "Drift", "", 300, 1)]
        usb = [{"ID": "U1", "Title": "Drift", "ArtistName": None, "_hash": "x"}]
        to_add, to_update, to_remove = _match_updates(local, usb)
        assert (to_add, to_remove) == ([], [])
        assert to_update[0]["usb"]["ID"] == "U1"

    def test_key_computed_once_per_track(self, monkeypatch) -> None:
        """O(local + usb) — not O(to_add x usb)."""
        local = [_track(f"L{i}", f"T{i}", "A", 1, 1) for i in range(N_TRACKS)]
        usb = [_track(f"U{i}", f"T{i}", "B", 2, 2) for i in range(N_TRACKS)]
        real = usb_manager._diff_name_key
        calls = {"n": 0}

        def counting(track):
            calls["n"] += 1
            return real(track)

        monkeypatch.setattr(usb_manager, "_diff_name_key", counting)
        assert _match_updates(local, usb)[1] == []
        assert calls["n"] == 2 * N_TRACKS


# ---------------------------------------------------------------------------
# Legacy XML export — bulk names, one open, same output
# ---------------------------------------------------------------------------


def _run_legacy(engine: UsbSyncEngine, playlist_ids=None) -> list[dict]:
    return list(engine._sync_library_legacy({"drive": str(engine.usb_root)}, playlist_ids))


@pytest.fixture
def legacy_engine(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(usb_manager.time, "sleep", lambda s: None)
    usb = tmp_path / "usb"
    (usb / "PIONEER").mkdir(parents=True)
    return UsbSyncEngine(str(tmp_path / "master.db"), str(usb))


class TestLegacyExportBatching:
    def test_constant_lookups_for_5k_tracks(self, legacy_engine, fake_rbox) -> None:
        contents, artists, albums = _library()
        db = FakeMasterDb(contents, artists, albums)
        fake_rbox["db"] = db

        events = _run_legacy(legacy_engine)

        assert events[-1]["stage"] == "complete", events[-1]
        assert events[-1]["skipped_missing"] == N_TRACKS
        assert fake_rbox["opens"] == 1
        assert db.calls["get_artists"] == 1
        assert db.calls["get_albums"] == 1
        # Was 2 per track (artist + album by id) = ~8.6k calls here.
        assert db.calls["get_artist_by_id"] == 0
        assert db.calls["get_album_by_id"] == 0

        xml = ET.parse(legacy_engine.usb_pioneer / "rekordbox.xml").getroot()
        rows = {t.get("TrackID"): t for t in xml.iter("TRACK")}
        assert len(rows) == N_TRACKS
        assert rows["1"].get("Artist") == "Artist 2"
        assert rows["1"].get("Album") == "Album 2"
        assert rows["7"].get("Artist") == ""
        assert rows["5"].get("Album") == ""

    def test_copied_files_land_under_the_artist_folder(
        self, tmp_path: Path, legacy_engine, fake_rbox
    ) -> None:
        audio = tmp_path / "audio"
        audio.mkdir()
        contents, artists, albums = _library(audio_root=audio, n=8)
        for c in contents:
            Path(c.folder_path).write_bytes(b"ID3" + c.id.encode())
        db = FakeMasterDb(contents, artists, albums)
        fake_rbox["db"] = db

        events = _run_legacy(legacy_engine)

        assert events[-1]["stage"] == "complete", events[-1]
        assert events[-1]["copied"] == 8
        contents_dir = legacy_engine.usb_root / "Contents"
        assert (contents_dir / "Artist 2" / "Track 1" / "t1.mp3").read_bytes() == b"ID31"
        # `_clean_filename("")` yields "Unknown" (pre-existing), not "UnknownArtist".
        assert (contents_dir / "Unknown" / "Track 7" / "t7.mp3").is_file()
        # Relocation pre-pass + copy loop share the one bulk fetch.
        assert db.calls["get_artists"] == 1
        assert db.calls["get_artist_by_id"] == 0

    def test_playlist_filter_still_resolves(self, legacy_engine, fake_rbox) -> None:
        contents, artists, albums = _library(n=20)
        db = FakeMasterDb(
            contents,
            artists,
            albums,
            playlists=[SimpleNamespace(id="p1", name="Set")],
            playlist_songs={"p1": [contents[0], contents[3]]},
        )
        fake_rbox["db"] = db

        events = _run_legacy(legacy_engine, ["p1"])

        assert events[-1]["stage"] == "complete", events[-1]
        xml = ET.parse(legacy_engine.usb_pioneer / "rekordbox.xml").getroot()
        collection = xml.find("COLLECTION")
        assert collection is not None
        assert sorted(t.get("TrackID") for t in collection.iter("TRACK")) == ["1", "4"]
        assert fake_rbox["opens"] == 1


# ---------------------------------------------------------------------------
# Golden output — rekordbox.xml + copied files byte-pinned
# ---------------------------------------------------------------------------

_GOLDEN_ROWS = [
    # (id, title, artist_id, album_id, kind, file_name_l)
    ("1", "Intro", "1", "1", "file", "intro.mp3"),
    ("2", "Tit\x13le", "2", None, "file", "title.mp3"),
    ("3", "No Artist", None, "2", "file", "noartist.mp3"),
    ("4", "Ghost", "3", "1", "missing", "ghost.mp3"),
    ("5", "Stream", "1", None, "stream", ""),
    ("6", "Unknown Id", "999", "999", "file", "unknown.mp3"),
    ("7", "CON", "1", "2", "file", ""),
]


def _golden_db(audio: Path) -> FakeMasterDb:
    artists = [
        SimpleNamespace(id="1", name="Ärtist/One"),
        SimpleNamespace(id="2", name="  dots.. "),
        SimpleNamespace(id="3", name=None),
    ]
    albums = [SimpleNamespace(id="1", name="Alb<1>"), SimpleNamespace(id="2", name="B & C")]
    contents = []
    for tid, title, aid, alid, kind, fname in _GOLDEN_ROWS:
        if kind == "stream":
            folder = f"soundcloud:tracks:{tid}"
        else:
            # The file carries the FileNameL name, as in Rekordbox: the stick name comes
            # from the path (`_stick_file_name`), and this keeps the pinned output.
            folder = str(audio / (fname if kind == "file" and fname else f"src{tid}.mp3"))
            if kind == "file":
                Path(folder).write_bytes(f"audio-{tid}".encode())
        contents.append(
            SimpleNamespace(
                id=tid,
                title=title,
                artist_id=aid,
                album_id=alid,
                length=int(tid) * 61,
                bpm=12000 + int(tid),
                key_id="",
                rating=int(tid) % 5,
                folder_path=folder,
                file_name_l=fname,
            )
        )
    return FakeMasterDb(contents, artists, albums)


def _golden_snapshot(engine: UsbSyncEngine, audio: Path) -> tuple[str, list[tuple[str, bytes]]]:
    """rekordbox.xml with the tmp roots replaced, plus every file on the stick."""
    import urllib.parse

    def _url(p: str) -> str:
        return urllib.parse.quote(f"file://localhost/{p}".replace("\\", "/"), safe=":/./-_~")

    xml = (engine.usb_pioneer / "rekordbox.xml").read_text(encoding="utf-8")
    xml = xml.replace(_url(str(engine.usb_root.resolve())), "<USB>")
    xml = xml.replace(_url(str(audio)), "<AUDIO>")
    files = sorted(
        (p.relative_to(engine.usb_root).as_posix(), p.read_bytes())
        for p in (engine.usb_root / "Contents").rglob("*")
        if p.is_file()
    )
    return xml, files


# Produced by the pre-batching implementation (HEAD 3dcd5bc) on _golden_db.
# + Comments (2026-11-28): the live writer now exports the track comment.
# AverageBpm (2026-12-28): plain BPM, no longer the raw rbox value (BPM x100).
# Rating (2026-12-28): 51 per star, as the XML format wants it; + Genre.
_GOLDEN_XML = '<?xml version=\'1.0\' encoding=\'UTF-8\'?>\n<DJ_PLAYLISTS Version="1.0.0"><COLLECTION Entries="7"><TRACK TrackID="1" Name="Intro" Artist="\xc4rtist/One" Album="Alb&lt;1&gt;" TotalTime="61" AverageBpm="120.01" Tonality="" Genre="" Rating="51" Comments="" Location="<USB>/Contents/%C3%84rtist_One/Intro/intro.mp3" /><TRACK TrackID="2" Name="Title" Artist="  dots.. " Album="" TotalTime="122" AverageBpm="120.02" Tonality="" Genre="" Rating="102" Comments="" Location="<USB>/Contents/dots/Title/title.mp3" /><TRACK TrackID="3" Name="No Artist" Artist="" Album="B &amp; C" TotalTime="183" AverageBpm="120.03" Tonality="" Genre="" Rating="153" Comments="" Location="<USB>/Contents/Unknown/No%20Artist/noartist.mp3" /><TRACK TrackID="4" Name="Ghost" Artist="" Album="Alb&lt;1&gt;" TotalTime="244" AverageBpm="120.04" Tonality="" Genre="" Rating="204" Comments="" Location="<AUDIO>/src4.mp3" /><TRACK TrackID="6" Name="Unknown Id" Artist="" Album="" TotalTime="366" AverageBpm="120.06" Tonality="" Genre="" Rating="51" Comments="" Location="<USB>/Contents/Unknown/Unknown%20Id/unknown.mp3" /><TRACK TrackID="7" Name="CON" Artist="\xc4rtist/One" Album="B &amp; C" TotalTime="427" AverageBpm="120.07" Tonality="" Genre="" Rating="102" Comments="" Location="<USB>/Contents/%C3%84rtist_One/_CON/src7.mp3" /></COLLECTION></DJ_PLAYLISTS>'
_GOLDEN_FILES = [
    ("Contents/Unknown/No Artist/noartist.mp3", b"audio-3"),
    ("Contents/Unknown/Unknown Id/unknown.mp3", b"audio-6"),
    ("Contents/dots/Title/title.mp3", b"audio-2"),
    ("Contents/\xc4rtist_One/Intro/intro.mp3", b"audio-1"),
    ("Contents/\xc4rtist_One/_CON/src7.mp3", b"audio-7"),
]


def _legacy_view(monkeypatch, stick: Path) -> list[tuple[int, str]]:
    """(BPM x100, key) per track as `GET /api/usb/{id}/contents` returns them."""
    monkeypatch.setattr(
        usb_manager.UsbDetector, "scan", lambda *a, **k: [{"device_id": "d1", "drive": str(stick)}]
    )
    out = usb_manager.UsbProfileManager.get_usb_contents("d1")
    assert out["library_legacy_status"] == "loaded"
    return [(t["BPM"], t["Key"]) for t in out["library_legacy_flat"]]


class TestLegacyExportGolden:
    def test_output_matches_pre_batching_export(
        self, tmp_path: Path, legacy_engine, fake_rbox
    ) -> None:
        audio = tmp_path / "audio"
        audio.mkdir()
        fake_rbox["db"] = _golden_db(audio)

        events = _run_legacy(legacy_engine)

        assert events[-1]["stage"] == "complete", events[-1]
        xml, files = _golden_snapshot(legacy_engine, audio)
        assert xml == _GOLDEN_XML
        assert files == _GOLDEN_FILES

    def test_live_xml_has_real_bpm_and_key_names_and_the_contents_view_shows_them(
        self, tmp_path: Path, legacy_engine, fake_rbox, monkeypatch
    ) -> None:
        """UI check 2026-12-28: BPM 14100.0 and Key 922831886 on the stick's Legacy tab."""
        audio = tmp_path / "audio"
        audio.mkdir()
        contents, artists, albums = _library(audio, n=3)
        contents[0].bpm, contents[0].key_id = 14100, "922831886"
        contents[1].bpm, contents[1].key_id = 12855, "404"  # no such key row
        contents[2].bpm, contents[2].key_id = None, None
        db = FakeMasterDb(contents, artists, albums)
        db.get_keys = lambda: [SimpleNamespace(id="922831886", name="Dbm")]
        fake_rbox["db"] = db

        assert _run_legacy(legacy_engine)[-1]["stage"] == "complete"

        xml = ET.parse(legacy_engine.usb_pioneer / "rekordbox.xml")
        assert [(t.get("AverageBpm"), t.get("Tonality")) for t in xml.iter("TRACK")] == [
            ("141.00", "Dbm"),
            ("128.55", ""),
            ("0.00", ""),
        ]
        assert _legacy_view(monkeypatch, legacy_engine.usb_root) == [
            (14100, "Dbm"),
            (12855, ""),
            (0, ""),
        ]

    def test_contents_view_reads_the_xml_of_an_older_sync(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """Older live syncs wrote BPM x100 and the key's row id; the file stays on the stick."""
        (tmp_path / "PIONEER").mkdir()
        (tmp_path / "PIONEER" / "rekordbox.xml").write_text(
            '<DJ_PLAYLISTS Version="1.0.0"><COLLECTION Entries="4">'
            '<TRACK TrackID="1" AverageBpm="14100.00" Tonality="922831886" />'
            '<TRACK TrackID="2" AverageBpm="155.00" Tonality="8A" />'
            '<TRACK TrackID="3" AverageBpm="0.00" Tonality="" />'
            '<TRACK TrackID="4" />'
            "</COLLECTION></DJ_PLAYLISTS>",
            encoding="utf-8",
        )
        assert _legacy_view(monkeypatch, tmp_path) == [
            (14100, ""),
            (15500, "8A"),
            (0, ""),
            (0, ""),
        ]


# ---------------------------------------------------------------------------
# calculate_diff end-to-end — real artist names make hashes line up
# ---------------------------------------------------------------------------


class FakeStickDb:
    """The read surface of rbox `OneLibrary` that `_usb_library` uses."""

    def __init__(self, rows: list[tuple[str, str, str | None, int, int]], playlists=()):
        self._artists = []
        self._contents = []
        for tid, title, artist, length, bpm in rows:
            aid = f"a{tid}" if artist is not None else None
            if aid:
                self._artists.append(SimpleNamespace(id=aid, name=artist))
            self._contents.append(
                SimpleNamespace(id=tid, title=title, artist_id=aid, length=length, bpmx100=bpm)
            )
        self._playlists = [SimpleNamespace(id=f"s{i}", name=n) for i, n in enumerate(playlists)]

    def get_artists(self):
        return list(self._artists)

    def get_contents(self):
        return list(self._contents)

    def get_playlists(self):
        return list(self._playlists)


def _stick(engine: UsbSyncEngine, fake_rbox: dict, rows, playlists=()) -> None:
    engine.usb_db_path.parent.mkdir(parents=True, exist_ok=True)
    engine.usb_db_path.write_bytes(b"SQLCipher stand-in")
    fake_rbox["usb"] = FakeStickDb(rows, playlists)


class TestCalculateDiffEndToEnd:
    def test_same_artist_on_both_sides_is_unchanged(self, tmp_path: Path, fake_rbox) -> None:
        artists = [SimpleNamespace(id="1", name="Artist A"), SimpleNamespace(id="2", name="B")]
        contents = [
            SimpleNamespace(id="1", title="Drift", artist_id="1", length=300, bpm=12800),
            SimpleNamespace(id="2", title="Bloom", artist_id="2", length=200, bpm=12000),
            SimpleNamespace(id="3", title="New One", artist_id="1", length=100, bpm=12500),
        ]
        fake_rbox["db"] = FakeMasterDb(contents, artists, [])
        engine = UsbSyncEngine(str(tmp_path / "master.db"), str(tmp_path / "usb"))
        _stick(
            engine,
            fake_rbox,
            [
                ("10", "Drift", "Artist A", 300, 12800),  # identical → hash match
                ("11", "bloom", "b", 999, 12000),  # same name, other length → update
                ("12", "Gone", "X", 1, 1),  # not local → remove
            ],
        )

        diff = engine.calculate_diff()

        # Before the artist fix every local ArtistName was "", so "Drift" never
        # hash-matched and to_add was 3. "Bloom" is one update, not also an add
        # and a removal.
        assert diff["tracks"] == {"to_add": 1, "to_remove": 1, "to_update": 1, "unchanged": 1}

    @pytest.mark.parametrize(
        ("local", "stick", "expected"),
        [
            pytest.param(
                [("Drift", "A", 300, 12800), ("Drift", "A", 300, 12800), ("Bloom", "B", 200, 1)],
                [],
                (3, 0, 0, 0),
                id="empty-stick-with-format-copies",
            ),
            pytest.param(
                [("Drift", "A", 300, 12800), ("Drift", "A", 300, 12800)],
                [("Drift", "A", 300, 12800)],
                (1, 0, 0, 1),
                id="stick-holds-one-of-two-copies",
            ),
            pytest.param(
                [("Drift", "A", 300, 12800)],
                [("Drift", "A", 300, 12800), ("Drift", "A", 300, 12800)],
                (0, 0, 1, 1),
                id="library-holds-one-of-two-copies",
            ),
            pytest.param(
                [("Drift", "A", 300, 12800)],
                [("Drift", "A", 300, 12700)],
                (0, 1, 0, 0),
                id="other-bpm",
            ),
            pytest.param(
                [("Drift", "A", 300, 12800), ("Drift", "A", 300, 12800)],
                [("Drift", "A", 300, 12700), ("Drift", "A", 300, 12700)],
                (0, 2, 0, 0),
                id="two-copies-both-edited",
            ),
            pytest.param(
                [("Drift", "A", 300, 12800), ("Drift", "A", 300, 12800)],
                [("Drift", "A", 300, 12700)],
                (1, 1, 0, 0),
                id="two-copies-edited-one-on-the-stick",
            ),
            pytest.param(
                [("Drift", None, 300, 12800), ("Bloom", None, 200, 12000)],
                [("Drift", None, 300, 12800), ("Bloom", None, 200, 11900)],
                (0, 1, 0, 1),
                id="none-artist",
            ),
            pytest.param(
                [("Drift", "A", None, None)],
                [("Drift", "A", 0, 0)],
                (0, 0, 0, 1),
                id="no-length-in-the-library",
            ),
            pytest.param(
                # The stick reader skips rows without a title (empty template slots).
                [("", "", 300, 12800), (None, None, 200, 12000), ("Drift", "", 100, 1)],
                [("", None, 300, 12800), ("Drift", None, 100, 1)],
                (2, 0, 0, 1),
                id="empty-title-and-artist",
            ),
        ],
    )
    def test_every_track_counts_once(
        self, tmp_path: Path, fake_rbox, local, stick, expected
    ) -> None:
        names = sorted({artist for _, artist, _, _ in local if artist})
        contents = [
            SimpleNamespace(id=str(i), title=title, artist_id=artist, length=length, bpm=bpm)
            for i, (title, artist, length, bpm) in enumerate(local, 1)
        ]
        fake_rbox["db"] = FakeMasterDb(contents, [SimpleNamespace(id=n, name=n) for n in names], [])
        engine = UsbSyncEngine(str(tmp_path / "master.db"), str(tmp_path / "usb"))
        if stick:
            _stick(engine, fake_rbox, [(str(100 + i), *row) for i, row in enumerate(stick)])

        diff = engine.calculate_diff()

        counts = diff["tracks"]
        assert (
            counts["to_add"],
            counts["to_update"],
            counts["to_remove"],
            counts["unchanged"],
        ) == expected
        assert diff["total_local"] == len(local)
        kept = counts["to_update"] + counts["unchanged"]
        assert counts["to_add"] + kept == diff["total_local"]
        assert counts["to_remove"] + kept == diff["total_usb"]
