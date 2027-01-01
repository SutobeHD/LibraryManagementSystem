"""Player history on a stick survives a re-sync (app/usb_history.py + OneLibrary writer).

Unit tests for the slot plan, the play drop and the path memory need nothing. The
sync tests run the full writer against a folder stick under `tmp_path` and need
rbox; rbox cannot create history rows, so `_played` adds the plays to what its
handle reports. The last tests plant real rows the way a player stores them
(scripts/dev/stick_history.py, Rekordbox's SQLCipher dll) and only run on a
Windows PC with Rekordbox installed.
"""

from __future__ import annotations

import gc
import importlib.util
import json
import logging
import shutil
import struct
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import usb_history
from app.usb_history import HistoryEntry, StickHistory, plan_slots

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _every_log_record_is_kept(caplog):
    """Some handlers keep their records. An rbox error in one would keep, through its
    traceback, the handle of the function that met it, and the stick DB open."""
    caplog.set_level(logging.DEBUG)


# ─── slot plan ───────────────────────────────────────────────────────────


def test_path_key_ignores_case_normal_form_and_separators():
    assert usb_history.path_key("/Contents/Beyoncé/A.MP3") == usb_history.path_key(
        "\\contents\\beyoncé\\a.mp3"
    )


def test_path_key_drops_dots_and_spaces_windows_does_not_store():
    key = usb_history.path_key("/Contents/N.W.A./Ph.D. /a.mp3")
    assert key == usb_history.path_key("/Contents/N.W.A/Ph.D/a.mp3") == usb_history.path_key(key)
    assert key != usb_history.path_key("/Contents/NWA/PhD/a.mp3")
    assert usb_history.path_key("/Contents/../a.mp3") == "/contents/../a.mp3"


def test_track_keeps_the_row_holding_its_file():
    rows = {
        1: ("/Contents/A/a.mp3", 100),
        2: ("/Contents/B/b.mp3", 200),
        3: ("/Contents/C/c.mp3", 9),
    }
    plan = plan_slots(rows, [("/contents/b/B.mp3", 0), None, ("/Contents/D/d.mp3", 400)])
    assert plan.ordered == [2, None, None]  # size 0: the PC file is out of reach
    assert plan.kept == {2}
    assert plan.stale == [1, 3]


def test_name_and_size_alone_do_not_identify_a_file():
    rows = {4: ("/Contents/Old Name/x.mp3", 500), 5: ("/Contents/Other/y.mp3", 500)}
    wanted = [("/Contents/New Name/x.mp3", 500), ("/Contents/Z/y.mp3", 500)]
    asked = []

    def same_file(i: int, cid: int) -> bool:
        asked.append((i, cid))
        return cid == 4

    plan = plan_slots(rows, wanted, same_file=same_file)
    assert plan.ordered == [4, None]
    assert plan.stale == [5]
    assert asked == [(0, 4), (1, 5)]
    assert plan_slots(rows, wanted).ordered == [None, None]


def test_rows_of_one_path_go_out_lowest_id_first_rows_with_plays_stay():
    rows = {5: ("/Contents/A/a.mp3", 1), 2: ("/Contents/A/a.mp3", 1)}
    assert plan_slots(rows, [("/Contents/A/a.mp3", 1)] * 3).ordered == [2, 5, None]
    assert plan_slots(rows, [("/Contents/A/a.mp3", 1)], played={5}).ordered == [5]
    assert plan_slots(rows, [("/Contents/A/a.mp3", 1)] * 2, played={5}).ordered == [2, 5]


def test_new_track_never_gets_the_row_of_a_track_that_left():
    rows = {1: ("/Contents/Gone/gone.mp3", 300)}
    plan = plan_slots(rows, [("/Contents/New/new.mp3", 300)], same_file=lambda _i, _cid: True)
    assert plan.ordered == [None]
    assert plan.stale == [1]


OLD = "/Contents/Old/Title/x.mp3"


@pytest.mark.parametrize(
    ("now", "stable_ids", "found"),
    [
        ("/Contents/New/Title/x.mp3", False, True),  # artist renamed
        ("/Contents/Old/Title/x.aiff", False, True),  # file converted
        ("/Contents/New/New/x.mp3", False, True),  # title edited, same file name
        ("/Contents/New/Title/y.mp3", False, True),  # file renamed, same title
        ("/Contents/New/New/y.mp3", False, False),  # the id may name another song
        ("/Contents/New/New/y.mp3", True, True),  # ... not in a Rekordbox library
    ],
)
def test_track_is_found_at_the_path_of_the_last_sync(now, stable_ids, found):
    rows = {7: (OLD, 100)}
    plan = plan_slots(rows, [(now, 555)], known=[OLD], stable_ids=stable_ids)
    assert plan.ordered == [7 if found else None]


def test_a_path_that_belongs_to_another_track_now_is_not_followed_without_stable_ids():
    """An XML library re-created with new ids: id 0 named the file track 1 has now."""
    rows = {7: (OLD, 100)}
    wanted = [("/Contents/New/Title/x.mp3", 100), (OLD, 100)]
    assert plan_slots(rows, wanted, known=[OLD, ""]).ordered == [None, 7]
    assert plan_slots(rows, wanted, known=[OLD, ""], stable_ids=True).ordered == [7, None]


class _Play:
    def __init__(self, cid: int):
        self.id = cid


class _FakeDb:
    """rbox 0.1.7 behaviour: delete_history_content deletes, then raises."""

    def __init__(self, plays: list[tuple[int, int]]):
        self.plays = list(plays)

    def delete_history_content(self, hid: int, cid: int) -> None:
        self.plays = [p for p in self.plays if p != (hid, cid)]
        raise RuntimeError("Diesel error: column index out of range")

    def get_history_contents(self, hid: int) -> list[_Play]:
        return [_Play(c) for h, c in self.plays if h == hid]


def test_plays_of_leaving_tracks_are_dropped_and_counted():
    plays = [(1, 10), (1, 11), (1, 10), (2, 12), (2, 11), (3, 10)]
    history = StickHistory(
        entries=[HistoryEntry(h, c) for h, c in plays], rows={10: ("", 0), 11: ("", 0)}
    )
    assert (history.lists, history.played) == (3, {10, 11, 12})
    db = _FakeDb(plays)
    counts = usb_history.drop_entries(db, history, kept={11, 12})
    # List 3 held plays of the leaving track only: it is empty now and not counted.
    assert counts == {"lists": 2, "kept": 3, "dropped": 3, "lost": 0}
    assert db.plays == [(1, 11), (2, 12), (2, 11)]
    assert usb_history.carried(history, {11, 12}) == 3


class _BrokenLists:
    """rbox when one `history` row cannot be read: the list call fails for all."""

    def __init__(self, good: set[int], empty_column: set[int]):
        self.good, self.empty_column = good, empty_column

    def get_histories(self):
        raise RuntimeError("Diesel error: Unexpected null for non-null column")

    def get_history_by_id(self, hid: int):
        if hid in self.empty_column:
            raise RuntimeError("Diesel error: Unexpected null for non-null column")
        return _Play(hid) if hid in self.good else None


def test_lists_are_found_by_id_when_one_row_breaks_the_list_call():
    assert usb_history._history_ids(_BrokenLists({1, 400}, {3})) == [1, 3, 400]
    with pytest.raises(RuntimeError):  # the broken row is out of reach: unreadable, not empty
        usb_history._history_ids(_BrokenLists({1}, set()))


# ─── files next to the stick DB ──────────────────────────────────────────


def test_stick_tracks_belong_to_one_library(tmp_path):
    tracks = {"7": "/Contents/Beyoncé/T/t.mp3"}
    assert usb_history.load_stick_tracks(tmp_path, "lib") == {}
    usb_history.save_stick_tracks(tmp_path, "lib", tracks)
    assert usb_history.load_stick_tracks(tmp_path, "lib") == tracks
    assert usb_history.load_stick_tracks(tmp_path, "other") == {}
    assert [p.name for p in tmp_path.iterdir()] == [usb_history.STICK_TRACKS_NAME]
    for broken in ("{", "[]", json.dumps({"version": 1, "library": "lib", "tracks": []})):
        (tmp_path / usb_history.STICK_TRACKS_NAME).write_text(broken, encoding="utf-8")
        assert usb_history.load_stick_tracks(tmp_path, "lib") == {}


def _stick_file(stick: Path, path: str) -> str:
    """An audio file at stick path `path`; returns `path`."""
    file = stick / path.lstrip("/")
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(b"x")
    return path


def _track_file(stick: Path) -> dict:
    return json.loads(
        (stick / "PIONEER" / usb_history.STICK_TRACKS_NAME).read_text(encoding="utf-8")
    )


def test_tracks_of_earlier_syncs_are_remembered_while_their_file_is_there(tmp_path):
    pioneer = tmp_path / "PIONEER"
    pioneer.mkdir()
    a, b, c, d = (_stick_file(tmp_path, f"/Contents/{n}/T/t.mp3") for n in "ABCD")

    usb_history.save_stick_tracks(pioneer, "lib", {"1": a, "2": b})
    assert usb_history.load_earlier_tracks(pioneer, "lib") == {}
    usb_history.save_stick_tracks(pioneer, "lib", {"3": c})
    assert usb_history.load_stick_tracks(pioneer, "lib") == {"3": c}
    assert usb_history.load_earlier_tracks(pioneer, "lib") == {"1": a, "2": b}

    # One sync further: the entries of both keys go on. Track 2's file is deleted.
    (tmp_path / b.lstrip("/")).unlink()
    usb_history.save_stick_tracks(pioneer, "lib", {"4": d})
    assert usb_history.load_earlier_tracks(pioneer, "lib") == {"1": a, "3": c}

    # Track 1 is back at another path, track 5 has the file of track 3 (other spelling).
    usb_history.save_stick_tracks(pioneer, "lib", {"1": b, "5": c.upper()})
    assert usb_history.load_earlier_tracks(pioneer, "lib") == {"4": d}

    assert _track_file(tmp_path)["version"] == 1  # an older app still reads `tracks`
    assert usb_history.load_earlier_tracks(pioneer, "other") == {}
    usb_history.save_stick_tracks(pioneer, "other", {"9": a})
    assert _track_file(tmp_path)["earlier"] == {}


def test_paths_not_read_back_leave_nothing_to_remember(tmp_path):
    """Whose file is whose is not known then: the old paths could name another track's."""
    (tmp_path / "PIONEER").mkdir()
    a = _stick_file(tmp_path, "/Contents/A/T/t.mp3")
    usb_history.save_stick_tracks(tmp_path / "PIONEER", "lib", {"1": a})
    usb_history.save_stick_tracks(tmp_path / "PIONEER", "lib", None)
    assert _track_file(tmp_path)["tracks"] == _track_file(tmp_path)["earlier"] == {}


@pytest.mark.parametrize("key", ["tracks", "earlier"])
def test_only_files_inside_contents_are_remembered(tmp_path, key):
    pioneer = tmp_path / "stick" / "PIONEER"
    good = _stick_file(tmp_path / "stick", "/Contents/A/T/t.mp3")
    _stick_file(tmp_path, "/outside.mp3")
    _stick_file(tmp_path / "stick", "/PIONEER/inside.mp3")
    old = dict(
        enumerate(
            [
                good,
                "/Contents/../../outside.mp3",
                "/Contents/A/../A/T/t.mp3",
                "\\Contents\\..\\PIONEER\\inside.mp3",
                "/PIONEER/inside.mp3",
                str(tmp_path / "outside.mp3"),
                "/Contents/a\0b.mp3",
                "/Contents",
                "",
            ]
        )
    )
    data = {"version": 1, "library": "lib", "tracks": {}, key: old}
    (pioneer / usb_history.STICK_TRACKS_NAME).write_text(json.dumps(data), encoding="utf-8")
    usb_history.save_stick_tracks(pioneer, "lib", {})
    assert _track_file(tmp_path / "stick")["earlier"] == {"0": good}


@pytest.mark.parametrize("earlier", [None, [], "x", 5, {"1": None, "2": 7, "3": ["/Contents"]}])
def test_broken_earlier_counts_as_none(tmp_path, earlier):
    """`None`: a file of an older version has no such key."""
    pioneer = tmp_path / "PIONEER"
    pioneer.mkdir()
    a = _stick_file(tmp_path, "/Contents/A/T/t.mp3")
    data = {"version": 1, "library": "lib", "tracks": {"8": a}, "earlier": earlier}
    if earlier is None:
        del data["earlier"]
    (pioneer / usb_history.STICK_TRACKS_NAME).write_text(json.dumps(data), encoding="utf-8")
    assert usb_history.load_stick_tracks(pioneer, "lib") == {"8": a}
    assert usb_history.load_earlier_tracks(pioneer, "lib") == {}
    usb_history.save_stick_tracks(pioneer, "lib", {})
    assert _track_file(tmp_path)["earlier"] == {"8": a}


def test_last_sync_overrules_earlier_ones_in_a_changed_file(tmp_path):
    (tmp_path / "PIONEER").mkdir()
    a, b, c = (_stick_file(tmp_path, f"/Contents/{n}/T/t.mp3") for n in "ABC")
    data = {
        "version": 1,
        "library": "lib",
        "tracks": {"1": a, "2": b},
        "earlier": {"1": c, "3": b.upper(), "4": c},
    }
    (tmp_path / "PIONEER" / usb_history.STICK_TRACKS_NAME).write_text(json.dumps(data))
    assert usb_history.load_earlier_tracks(tmp_path / "PIONEER", "lib") == {"4": c}


def test_set_aside_keeps_every_old_database_with_its_wal(tmp_path):
    db = tmp_path / "exportLibrary.db"
    names = []
    for n, wal in enumerate((b"", b"frames")):
        db.write_bytes(b"old %d" % n)
        Path(f"{db}-wal").write_bytes(wal)
        names.append(usb_history.set_aside(db, tmp_path))
        assert not db.exists()
    assert names == [".lms-exportLibrary-old-1.db", ".lms-exportLibrary-old-2.db"]
    assert [(tmp_path / n).read_bytes() for n in names] == [b"old 0", b"old 1"]
    assert not (tmp_path / f"{names[0]}-wal").exists()
    assert (tmp_path / f"{names[1]}-wal").read_bytes() == b"frames"
    assert usb_history.set_aside(db, tmp_path) == ""


# ─── full sync on a folder stick (rbox) ──────────────────────────────────


@pytest.fixture
def onelib():
    pytest.importorskip("rbox")
    from tests import test_onelibrary_track_limit as helpers

    return helpers


@pytest.fixture
def no_analysis(monkeypatch):
    from app import anlz_sidecar

    def boom(*_a, **_k):
        raise AssertionError("sync must use the sidecar, not re-analyse")

    monkeypatch.setattr(anlz_sidecar, "write_companion_anlz", boom)


class _PlayedDb:
    """A real rbox handle that also reports `plays[title]` plays per track, in list 1."""

    def __init__(self, db, plays: dict[str, int]):
        self._db, self._plays = db, plays

    def __getattr__(self, name):
        return getattr(self._db, name)

    def get_histories(self) -> list[SimpleNamespace]:
        return [SimpleNamespace(id=1)]

    def get_history_contents(self, _hid: int) -> list:
        found = []
        for cid in range(1, 100):
            try:
                row = self._db.get_content_by_id(cid)
            except Exception:  # a half-written row
                continue
            if row is not None:
                found += [row] * self._plays.get(row.title, 0)
        return found


def _played(monkeypatch, plays: dict[str, int]) -> None:
    """From now on the stick reads back as if a player played each title that often."""
    import rbox

    stand_in = SimpleNamespace(OneLibrary=lambda p: _PlayedDb(rbox.OneLibrary(p), plays))
    monkeypatch.setattr(usb_history, "rbox", stand_in)


def _db_path(stick: Path) -> Path:
    return stick / "PIONEER" / "rekordbox" / "exportLibrary.db"


def _sync(stick: Path, source, **options) -> list[dict]:
    """One sync the way the engine runs it: with the library's id."""
    from app.usb_one_library import OneLibraryUsbWriter

    writer = OneLibraryUsbWriter(str(stick), library_id="lib")
    return list(writer.sync(source, audio_copy=True, copy_anlz=True, **options))


@pytest.fixture(scope="module")
def first_syncs(tmp_path_factory) -> dict:
    """Fresh sticks written once per kind of library: (folder, source). Read only."""
    return {}


@pytest.fixture
def synced(onelib, tmp_path, tmp_path_factory, no_analysis, first_syncs):
    """`synced(n)`: a library of n tracks in `tmp_path` and a stick after its first sync.

    Each open of a stick DB derives its SQLCipher key anew (0.3-0.6 s), so the same first
    sync is run once per module and copied. The copies keep the mtimes; nothing on the
    stick names the PC folder.
    """

    def make(n: int, *, mode: str = "xml", covers: bool = False):
        key = (n, mode, covers)
        if key not in first_syncs:
            folder = tmp_path_factory.mktemp("first_sync")
            source = onelib._library(folder, n)
            source.mode = mode
            if covers:
                _with_covers(source, folder)
            _final(_sync(folder / "stick", source))
            first_syncs[key] = (folder, source)
        folder, first = first_syncs[key]
        shutil.copytree(folder, tmp_path, dirs_exist_ok=True)
        tracks = [
            {**t, "path": str(tmp_path / Path(t["path"]).relative_to(folder))} for t in first.tracks
        ]
        playlists = [{**p, "track_ids": list(p["track_ids"])} for p in first.playlists]
        source = onelib._Source(tracks, playlists, tmp_path / first.sidecar.relative_to(folder))
        source.mode = mode
        return source, tmp_path / "stick"

    return make


def _state(stick: Path) -> dict:
    import rbox

    db = rbox.OneLibrary(str(_db_path(stick)))
    try:
        images = {int(i.id): i.path or "" for i in db.get_images()}
        rows = {
            int(c.id): {
                "title": c.title,
                "path": c.path,
                "refs": (c.artist_id, c.album_id, c.genre_id, c.key_id),
                "anlz": c.analysis_data_file_path,
                "cover": images.get(int(c.image_id or 0), ""),
            }
            for c in db.get_contents()
        }
        playlists = {
            p.name: [int(x.id) for x in db.get_playlist_contents(int(p.id))]
            for p in db.get_playlists()
        }
        number = db.get_properties()[0].number_of_contents
    finally:
        del db
        gc.collect()
    return {
        "rows": rows,
        "ids": {r["title"]: cid for cid, r in rows.items()},
        "playlists": playlists,
        "number": number,
        "covers": sorted(path for path in images.values() if path),
    }


def _edit_rows(stick: Path, **fields) -> None:
    """Set the same values on every content row of the stick."""
    import rbox

    db = rbox.OneLibrary(str(_db_path(stick)))
    try:
        for row in db.get_contents():
            for name, value in fields.items():
                setattr(row, name, value)
            db.update_content(row)
    finally:
        del db
        gc.collect()


def _dangling_artists(onelib, stick: Path) -> list[str]:
    """Albums and tracks on the stick that name an artist row which is not there."""
    import rbox

    db = rbox.OneLibrary(str(_db_path(stick)))
    try:
        artists = {int(a.id) for a in db.get_artists()}
        bad = [f"db album {a.name}" for a in db.get_albums() if (a.artist_id or 0) not in artists]
        bad += [f"db track {c.title}" for c in db.get_contents() if c.artist_id not in artists]
    finally:
        del db
        gc.collect()
    tables = onelib._read_pdb(stick / "PIONEER" / "rekordbox" / "export.pdb")

    def u32(table: int, offset: int) -> list[int]:
        rows = [row for page in tables.get(table, []) for row in page]
        return [struct.unpack_from("<I", row, offset)[0] for row in rows]

    pdb_artists = set(u32(2, 4))
    bad += [f"pdb album artist {i}" for i in u32(3, 8) if i not in pdb_artists]
    return bad


def _without(helpers, source, title: str, extra: dict | None = None):
    gone = next(t["id"] for t in source.tracks if t["title"] == title)
    tracks = [t for t in source.tracks if t["id"] != gone] + ([extra] if extra else [])
    playlists = [
        {**p, "track_ids": [tid for tid in p["track_ids"] if tid != gone]} for p in source.playlists
    ]
    if extra:
        playlists[0]["track_ids"].append(extra["id"])
    return helpers._Source(tracks, playlists, source.sidecar)


def _new_track(audio: Path) -> dict:
    return {
        "id": "2000",
        "title": "Fresh",
        "artist": "",
        "album": "",
        "genre": "",
        "key": "",
        "label": "",
        "bpm": 125.0,
        "duration_ms": 30000,
        "path": str(audio),
    }


def _final(events: list[dict]) -> dict:
    assert not [e for e in events if e.get("stage") in ("error", "warning")], events
    assert events[-1]["stage"] == "complete"
    return events[-1]


def _only_warning(events: list[dict]) -> str:
    assert events[-1]["stage"] == "complete", events[-1]
    warnings = [e["message"] for e in events if e.get("stage") == "warning"]
    assert len(warnings) == 1, warnings
    return warnings[0]


def test_fresh_stick_writes_no_history(onelib, tmp_path, no_analysis):
    source = onelib._library(tmp_path, 4)
    assert usb_history.read_stick_history(_db_path(tmp_path / "stick")) is None
    final = _final(_sync(tmp_path / "stick", source))
    assert final["history"] is None
    assert final["message"] == "OneLibrary export written: 4 tracks"
    assert usb_history.read_stick_history(_db_path(tmp_path / "stick")) is None


def test_resync_keeps_rows_of_played_tracks(synced, monkeypatch):
    source, stick = synced(6)
    before = _state(stick)

    _played(monkeypatch, {"Track 0001": 2, "Track 0003": 1})
    final = _final(_sync(stick, source))
    after = _state(stick)

    assert final["history"] == {"lists": 1, "kept": 3, "dropped": 0, "lost": 0}
    assert "player history: 3 play(s) kept in 1 list(s), 0 dropped" in final["message"]
    assert after == before


def test_track_that_left_drops_its_plays_new_track_gets_a_template_row(
    onelib, tmp_path, synced, monkeypatch
):
    source, stick = synced(6)
    before = _state(stick)
    _edit_rows(stick, track_no=7, disc_no=3)  # values a new row must not take over

    audio = tmp_path / "music" / "fresh.mp3"
    audio.write_bytes(b"\xff\xfb" + b"\x01" * 80)
    _played(monkeypatch, {"Track 0001": 2, "Track 0003": 1})
    final = _final(_sync(stick, _without(onelib, source, "Track 0001", _new_track(audio))))
    after = _state(stick)

    assert final["history"] == {"lists": 1, "kept": 1, "dropped": 2, "lost": 0}
    assert "Track 0001" not in after["ids"]
    assert {t: cid for t, cid in after["ids"].items() if t != "Fresh"} == {
        t: cid for t, cid in before["ids"].items() if t != "Track 0001"
    }
    new_id = after["ids"]["Fresh"]
    assert new_id > max(before["rows"])
    assert after["rows"][new_id]["refs"] == (None, None, None, None)
    assert after["rows"][new_id]["anlz"] not in {r["anlz"] for r in before["rows"].values()}
    assert after["number"] == 6

    import rbox

    db = rbox.OneLibrary(str(_db_path(stick)))
    rows = {c.title: (c.track_no, c.disc_no) for c in db.get_contents()}
    del db
    gc.collect()
    assert rows["Fresh"] == (0, 0) and rows["Track 0003"] == (7, 3)
    tables = onelib._read_pdb(stick / "PIONEER" / "rekordbox" / "export.pdb")
    assert set(onelib._pdb_tracks(tables)) == set(after["rows"])


def test_other_recording_with_the_same_name_and_size_gets_its_own_row(
    onelib, tmp_path, synced, monkeypatch
):
    """Two WAV files of one length have the same size: the plays must not change tracks."""
    source, stick = synced(6)
    before = _state(stick)

    played_file = Path(source.tracks[1]["path"])
    other = tmp_path / "other" / played_file.name
    other.parent.mkdir()
    other.write_bytes(played_file.read_bytes()[:-4] + b"\x07" * 4)
    _played(monkeypatch, {"Track 0001": 2, "Track 0003": 1})
    final = _final(_sync(stick, _without(onelib, source, "Track 0001", _new_track(other))))

    assert final["history"] == {"lists": 1, "kept": 1, "dropped": 2, "lost": 0}
    assert _state(stick)["ids"]["Fresh"] not in before["rows"]


@pytest.mark.parametrize(
    ("mode", "changes"),
    [("xml", {"artist": "Renamed"}), ("live", {"artist": "Renamed", "title": "New Title"})],
)
def test_renamed_track_with_new_tags_keeps_its_row(onelib, synced, monkeypatch, mode, changes):
    """The rename is written into the file too: path, size and bytes all differ."""
    source, stick = synced(6, mode=mode)
    before = _state(stick)

    track = source.tracks[1]
    track.update(changes)
    path = Path(track["path"])
    if mode == "live":
        path = path.rename(path.with_name("renamed.mp3"))
        track["path"] = str(path)
    path.write_bytes(path.read_bytes() + b"\x03" * 40)
    _played(monkeypatch, {"Track 0001": 2})
    final = _final(_sync(stick, source))
    row = _state(stick)["rows"][before["ids"]["Track 0001"]]

    assert final["history"] == {"lists": 1, "kept": 2, "dropped": 0, "lost": 0}
    assert (row["title"], Path(row["path"]).name) == (track["title"], path.name)
    assert row["path"] != before["rows"][before["ids"]["Track 0001"]]["path"]
    assert _dangling_artists(onelib, stick) == []


def test_album_of_a_renamed_artist_names_the_new_one(onelib, tmp_path, no_analysis, monkeypatch):
    source = onelib._library(tmp_path, 4)
    for i, t in enumerate(source.tracks):
        t["artist"], t["album"] = ("Alpha", "First LP") if i < 2 else ("Beta", "Second LP")
    stick = tmp_path / "stick"
    _final(_sync(stick, source))

    for t in source.tracks[:2]:
        t["artist"] = "Alpha Renamed"
    _played(monkeypatch, {"Track 0001": 1, "Track 0003": 1})
    assert _final(_sync(stick, source))["history"]["kept"] == 2
    assert _dangling_artists(onelib, stick) == []


def test_failed_write_keeps_the_row_and_its_plays(onelib, synced, monkeypatch):
    """A played track whose new file cannot be copied (full stick) has not left the stick."""
    from app import usb_one_library

    source, stick = synced(6)
    before = _state(stick)

    changed = next(t for t in source.tracks if t["title"] == "Track 0001")
    Path(changed["path"]).write_bytes(b"\xff\xfb" + b"\x02" * 200)  # re-tagged: size differs
    changed["artist"] = "Renamed"
    real_copy = usb_one_library._copy_file_atomic

    def full_stick(src: Path, dst: Path) -> None:
        if Path(src) == Path(changed["path"]):
            raise OSError(28, "No space left on device")
        real_copy(src, dst)

    monkeypatch.setattr(usb_one_library, "_copy_file_atomic", full_stick)
    _played(monkeypatch, {"Track 0001": 2, "Track 0003": 1})
    final = _final(_sync(stick, source))

    assert final["history"] == {"lists": 1, "kept": 3, "dropped": 0, "lost": 0}
    assert final["rows_left"] == {changed["id"]: "failed"}
    assert final["message"].startswith(
        "OneLibrary export written: 5 tracks, 1 more left as the last sync wrote them "
        "(write failed, see log)"
    )
    after = _state(stick)
    assert after == before
    assert _dangling_artists(onelib, stick) == []
    tables = onelib._read_pdb(stick / "PIONEER" / "rekordbox" / "export.pdb")
    assert set(onelib._pdb_tracks(tables)) == set(after["rows"])


def _with_covers(source, tmp_path: Path) -> None:
    """Each track in a folder of its own with a cover.jpg."""
    from PIL import Image

    for i, t in enumerate(source.tracks):
        folder = tmp_path / "music" / str(i)
        folder.mkdir()
        t["path"] = str(Path(t["path"]).rename(folder / Path(t["path"]).name))
        Image.new("RGB", (300, 300), (60 * i, 10, 90)).save(folder / "cover.jpg")


@pytest.mark.parametrize("copy_new_audio", [True, False], ids=["sync", "metadata-sync"])
def test_unreachable_pc_files_keep_what_the_stick_has(
    tmp_path, synced, monkeypatch, copy_new_audio
):
    """Music drive switched off: the files, covers and plays on the stick stay, and the
    rows still get the library's values."""
    source, stick = synced(4, covers=True)
    before = _state(stick)

    (tmp_path / "music").rename(tmp_path / "drive off")
    source.tracks[1]["title"] = "New Title"
    _played(monkeypatch, {"Track 0001": 2, "Track 0003": 1})
    final = _final(_sync(stick, source, copy_new_audio=copy_new_audio))

    assert final["history"] == {"lists": 1, "kept": 3, "dropped": 0, "lost": 0}
    assert final["rows_left"] == {}
    assert "4 tracks, 4 of them with the file already on the stick" in final["message"]
    before["rows"][before["ids"]["Track 0001"]]["title"] = "New Title"
    before["ids"]["New Title"] = before["ids"].pop("Track 0001")
    assert _state(stick) == before
    assert len(before["covers"]) == 4


def test_track_of_an_earlier_sync_gets_its_file_on_a_kept_stick_db(
    onelib, tmp_path, synced, monkeypatch
):
    """The stick DB stays because of the plays of another track; this one left it before."""
    source, stick = synced(4, mode="live", covers=True)
    before = _state(stick)
    _final(_sync(stick, _without(onelib, source, "Track 0003")))

    (tmp_path / "music").rename(tmp_path / "drive off")
    _played(monkeypatch, {"Track 0001": 2})
    final = _final(_sync(stick, source))
    after = _state(stick)

    assert final["history"] == {"lists": 1, "kept": 2, "dropped": 0, "lost": 0}
    assert "4 tracks, 4 of them with the file already on the stick" in final["message"]
    paths = {r["title"]: r["path"] for r in after["rows"].values()}
    assert paths == {r["title"]: r["path"] for r in before["rows"].values()}
    # Its cover lay beside the PC file; it must not show the one of another row.
    assert after["rows"][after["ids"]["Track 0003"]]["cover"] == ""
    assert len(after["covers"]) == 3


def test_plays_only_of_tracks_that_left_rebuild_from_template(onelib, synced, monkeypatch):
    source, stick = synced(4)

    _played(monkeypatch, {"Track 0001": 2})
    final = _final(_sync(stick, _without(onelib, source, "Track 0001")))

    assert final["history"] == {"lists": 0, "kept": 0, "dropped": 2, "lost": 0}
    assert sorted(_state(stick)["rows"]) == [1, 2, 3]


def test_cover_of_a_track_that_left_is_not_named_any_more(onelib, tmp_path, synced, monkeypatch):
    source, stick = synced(4, covers=True)
    assert len(_state(stick)["covers"]) == 4

    (tmp_path / "music" / "0" / "cover.jpg").unlink()
    _played(monkeypatch, {"Track 0001": 1})
    _final(_sync(stick, _without(onelib, source, "Track 0003")))
    after = _state(stick)

    assert {r["title"]: bool(r["cover"]) for r in after["rows"].values()} == {
        "Track 0000": False,
        "Track 0001": True,
        "Track 0002": True,
    }
    assert len(after["covers"]) == 2
    assert all((stick / path.lstrip("/")).is_file() for path in after["covers"])


# ─── a stick DB the sync cannot build on ─────────────────────────────────


def test_playlists_not_cleared_rebuilds_and_warns(synced, monkeypatch):
    source, stick = synced(4)

    _played(monkeypatch, {"Track 0002": 3})
    monkeypatch.setattr(usb_history, "clear_playlists", lambda _path: False)
    events = _sync(stick, source)

    assert "could not be kept: its playlists could not be cleared" in _only_warning(events)
    assert events[-1]["history"] == {"lists": 0, "kept": 0, "dropped": 0, "lost": 3}
    assert "3 not kept" in events[-1]["message"]


def test_unreadable_stick_db_is_set_aside_and_said(synced, monkeypatch):
    source, stick = synced(4)
    before = _state(stick)
    damaged = _db_path(stick).read_bytes()[:9000]
    _db_path(stick).write_bytes(damaged)

    def refuse(_path: str):  # rbox retries for 30 s before it says this
        raise RuntimeError("Connection pool error: database disk image is malformed")

    monkeypatch.setattr(usb_history, "rbox", SimpleNamespace(OneLibrary=refuse))
    message = _only_warning(_sync(stick, source))
    assert message.startswith("exportLibrary.db on the stick could not be read")
    assert message.endswith("PIONEER/.lms-exportLibrary-old-1.db")
    assert (stick / "PIONEER" / ".lms-exportLibrary-old-1.db").read_bytes() == damaged
    assert _state(stick) == before


def test_row_a_killed_sync_left_half_written_does_not_cost_the_history(synced, monkeypatch):
    import rbox

    source, stick = synced(4)
    before = _state(stick)
    db = rbox.OneLibrary(str(_db_path(stick)))
    with pytest.raises(Exception, match="null"):
        db.create_content("/x.mp3")  # what `_new_slot` fills in with its next call
    with pytest.raises(Exception, match="null"):
        db.get_contents()
    del db
    gc.collect()

    _played(monkeypatch, {"Track 0002": 3})
    assert _final(_sync(stick, source))["history"]["kept"] == 3
    assert _state(stick) == before


def test_stick_written_by_rekordbox_is_rebuilt_and_said(synced, monkeypatch, caplog):
    """Its rows carry values this writer does not know: never built on."""
    source, stick = synced(4)
    _edit_rows(stick, master_content_id=4711, track_no=7)
    old = _db_path(stick).read_bytes()

    _played(monkeypatch, {"Track 0002": 3})
    events = _sync(stick, source)
    held, message = (e["message"] for e in events if e["stage"] == "warning")
    assert held == "This stick held a Rekordbox library. A copy is in PIONEER/.lms-backup-1"
    assert "(3 plays) could not be kept: its exportLibrary.db was written by Rekordbox" in message
    assert message in caplog.text  # the sync route returns only its last event
    kept = "PIONEER/.lms-backup-1/rekordbox/exportLibrary.db"
    assert message.endswith(kept)
    assert (stick / kept).read_bytes() == old
    assert not list((stick / "PIONEER").glob(".lms-exportLibrary-old-*"))  # not stored twice
    assert events[-1]["history"] == {"lists": 0, "kept": 0, "dropped": 0, "lost": 3}

    _final(_sync(stick, source))  # our own file again: kept from here on
    assert not (stick / "PIONEER" / ".lms-backup-2").exists()


@pytest.mark.parametrize("opened", ["before", "during"])
def test_stick_db_open_in_another_program_is_an_error(synced, monkeypatch, opened):
    """The new data would stay in the -wal file, and the sync used to end on "complete"."""
    import rbox

    from app.usb_one_library import OneLibraryUsbWriter

    source, stick = synced(4)
    before = _db_path(stick).read_bytes()
    _played(monkeypatch, {"Track 0002": 3})

    other = rbox.OneLibrary(str(_db_path(stick))) if opened == "before" else None
    if other:
        other.get_contents()
    events = []
    for event in OneLibraryUsbWriter(str(stick)).sync(source, audio_copy=True, copy_anlz=True):
        events.append(event)
        if event["stage"] == "tracks" and other is None:
            other = rbox.OneLibrary(str(_db_path(stick)))
            other.get_contents()
    assert events[-1]["stage"] == "error"
    assert "another program" in events[-1]["message"] and "Close" in events[-1]["message"]
    if opened == "before" and sys.platform == "win32":  # elsewhere only the end tells
        assert [e["stage"] for e in events if e["stage"] != "preparing"] == ["error"]
        assert _db_path(stick).read_bytes() == before
    del other
    gc.collect()
    assert _final(_sync(stick, source))["history"]["kept"] == 3


# ─── real player rows (Windows PC with Rekordbox) ────────────────────────


@pytest.fixture
def tool():
    """scripts/dev/stick_history.py: the stick DB through Rekordbox's own SQLCipher dll."""
    if sys.platform != "win32":
        pytest.skip("needs Rekordbox's SQLCipher dll")
    spec = importlib.util.spec_from_file_location(
        "stick_history", ROOT / "scripts" / "dev" / "stick_history.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if module.find_dll() is None:
        pytest.skip("Rekordbox not installed")
    return module


def _dump(tool, stick: Path) -> dict:
    db = tool.CipherDb(_db_path(stick))
    try:
        return tool.dump(db)
    finally:
        db.close()


def test_real_history_rows_survive_resync(onelib, synced, tool):
    source, stick = synced(6)
    assert _dump(tool, stick)["plays"] == []

    db = tool.CipherDb(_db_path(stick))
    try:
        tool.inject(db, lists=2, plays=4, seed=3)
    finally:
        db.close()
    planted = _dump(tool, stick)
    assert len(planted["plays"]) == 8

    final = _final(_sync(stick, source))
    kept = _dump(tool, stick)
    assert final["history"] == {"lists": 2, "kept": 8, "dropped": 0, "lost": 0}
    assert kept["lists"] == planted["lists"]
    assert kept["plays"] == planted["plays"]
    assert kept["play_counts"] == planted["play_counts"]
    assert (kept["playlists"], kept["playlist_links"]) == (
        planted["playlists"],
        planted["playlist_links"],
    )

    gone_path = max(planted["play_counts"], key=lambda p: (planted["play_counts"][p], p))
    gone_title = next(
        t["title"] for t in source.tracks if Path(t["path"]).name == Path(gone_path).name
    )
    final = _final(_sync(stick, _without(onelib, source, gone_title)))
    left = _dump(tool, stick)
    dropped = planted["play_counts"][gone_path]
    assert final["history"] == {"lists": 2, "kept": 8 - dropped, "dropped": dropped, "lost": 0}
    assert left["plays"] == [p for p in planted["plays"] if p[3] != gone_path]
    assert left["lists"] == planted["lists"]


def test_lists_with_empty_columns_are_read(onelib, tmp_path, tool):
    """The history columns accept NULL, and rbox then refuses to list the table."""
    from app.usb_one_library import OneLibraryUsbWriter

    for n, columns in enumerate(
        ("1,'HISTORY 001',0,NULL", "1,'HISTORY 001',NULL,0", "NULL,'HISTORY 001',0,0", "1,NULL,0,0")
    ):
        path = tmp_path / f"{n}.db"
        shutil.copyfile(OneLibraryUsbWriter.TEMPLATE_DB, path)
        db = tool.CipherDb(path)
        try:
            db.query(
                "INSERT INTO history (history_id, sequenceNo, name, attribute, history_id_parent)"
                f" VALUES (3,{columns})"
            )
            db.query("INSERT INTO history_content VALUES (3,2,1),(3,5,2)")
        finally:
            db.close()
        history = usb_history.read_stick_history(path)
        assert history is not None and history.entries == [HistoryEntry(3, 2), HistoryEntry(3, 5)]
