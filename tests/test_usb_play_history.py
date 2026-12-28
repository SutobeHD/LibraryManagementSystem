"""Plays a player recorded on the stick -> play counts of the library.

export.pdb fixtures are built by the app's own writer plus history rows in the public
DeviceSQL layout; exportLibrary.db rows go in through Rekordbox's SQLCipher library when
it is installed. No file here was written by a real player.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import struct
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import usb_play_history as uph
from app.playcount_sync import load_usb_sync_meta, save_usb_sync_meta
from app.usb_metadata_sync import StickRow
from app.usb_pdb import write_export_pdb

_spec = importlib.util.spec_from_file_location(
    "stick_history", Path(__file__).parents[1] / "scripts" / "dev" / "stick_history.py"
)
tool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tool)

TITLES = {1: "Alpha", 2: "Böse Ümlaute", 3: "夜のドライブ", 4: "Delta"}
A, B, C, D = TITLES


def _file(n: int) -> str:
    return f"/Contents/Artist/{TITLES[n]}.mp3"


@pytest.fixture
def stick(tmp_path) -> Path:
    root = tmp_path / "stick"
    (root / "PIONEER" / "rekordbox").mkdir(parents=True)
    return root


def _pdb(stick: Path) -> Path:
    return stick / "PIONEER" / "rekordbox" / "export.pdb"


def _write_pdb(stick: Path, *lists: tuple[str, list[int]], tracks=TITLES) -> None:
    write_export_pdb(
        stick,
        contents=[
            {"id": n, "title": TITLES[n], "file_path": _file(n), "file_name": f"{TITLES[n]}.mp3"}
            for n in tracks
        ],
    )
    tool.plant_pdb(_pdb(stick), list(lists))


class _Library:
    """The parts of the library facade the counting uses, with a fake master.db."""

    mode = "live"
    loaded = True

    def __init__(self, tmp_path: Path, tracks=TITLES):
        self.active_db = SimpleNamespace(db_path=str(tmp_path / "master.db"))
        self.live_db_path = tmp_path / "master.db"
        self.live_db_path.write_bytes(b"")
        self.tracks = {
            str(100 + n): {
                "ID": str(100 + n),
                "Title": TITLES[n],
                "Artist": "Artist",
                "path": str(tmp_path / "music" / f"{TITLES[n]}.mp3"),
                "PlayCount": 0,
            }
            for n in tracks
        }
        self.live_db = self
        self.playlists: list = []
        self.stored = dict.fromkeys(self.tracks, 5)

    def get_all_tracks(self) -> list[dict]:
        return list(self.tracks.values())

    def get_content_by_id(self, tid: str):
        if tid not in self.stored:
            return None
        return SimpleNamespace(ID=tid, dj_play_count=self.stored[tid], rb_local_usn=1)


@pytest.fixture
def library(tmp_path, monkeypatch) -> _Library:
    """master.db writes land in `library.stored`; ids in `library.locked` fail."""
    from app import playcount_sync, usb_manager

    lib = _Library(tmp_path)
    lib.locked = set()

    def write(_path, finals, errors, written=None):
        for tid, (count, _lp) in finals.items():
            if tid in lib.locked:
                errors.append(f"PC DB update failed for track {tid}")
                continue
            lib.stored[tid] = written[tid] = count
        return len(written)

    monkeypatch.setattr(playcount_sync, "_write_pc_playcounts", write)
    monkeypatch.setattr(usb_manager, "PROFILES_FILE", tmp_path / "profiles.json")
    return lib


def _new(stick: Path, library: _Library) -> dict[str, int]:
    return {t["title"]: t["new_plays"] for t in uph.new_plays(stick, library).tracks.values()}


def _apply(stick: Path, library: _Library) -> dict:
    return uph.add_new_plays(stick, library, str(library.live_db_path))


def _one_library(monkeypatch, stick: Path, *lists: tuple[str, list[int]], tracks=TITLES) -> None:
    """exportLibrary.db as rbox would hand it out (rbox cannot write history)."""
    (stick / "PIONEER" / "rekordbox" / "exportLibrary.db").write_bytes(b"SQLCipher")

    def read(_path):
        rows = [StickRow(n, _file(n), f"{TITLES[n]}.mp3", TITLES[n], {}, "") for n in tracks]
        return [
            uph.PlaySession(
                name,
                [uph.PlayedFile(_file(n), TITLES[n]) for n in ids],
                (uph.ONE_LIBRARY,),
                uph.session_date(name),
            )
            for name, ids in lists
            if ids
        ], rows

    monkeypatch.setattr(uph, "_read_one_library", read)


def _titles(session: uph.PlaySession) -> list[str]:
    return [p.title for p in session.plays]


def _fingerprint(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in root.rglob("*")
        if p.is_file()
    }


# ─── reading ─────────────────────────────────────────────────────────────


def test_pdb_sessions_keep_order_and_replays(stick):
    _write_pdb(stick, ("HISTORY 001", [C, A, C]), ("2026-12-19", [B]))
    before = _fingerprint(stick)
    found = uph.read_stick_plays(stick)
    assert [(s.name, s.date, _titles(s)) for s in found.sessions] == [
        ("HISTORY 001", None, ["夜のドライブ", "Alpha", "夜のドライブ"]),
        ("2026-12-19", "2026-12-19", ["Böse Ümlaute"]),
    ]
    assert [r.path for r in found.rows] == [_file(n) for n in TITLES]
    assert found.warnings == []
    assert _fingerprint(stick) == before


def test_pdb_history_over_many_pages(stick):
    plays = [1 + n % 4 for n in range(2500)]
    _write_pdb(stick, ("HISTORY 001", plays))
    assert _titles(uph.read_stick_plays(stick).sessions[0]) == [TITLES[n] for n in plays]


def test_pdb_deleted_entry_is_not_read(stick):
    _write_pdb(stick, ("HISTORY 001", [A, B, C]))
    data = bytearray(_pdb(stick).read_bytes())
    flags = len(data) - 4  # the entries' page is the last one, its first row group ends it
    assert struct.unpack_from("<H", data, flags)[0] == 0b111
    struct.pack_into("<H", data, flags, 0b101)
    _pdb(stick).write_bytes(data)
    assert _titles(uph.read_stick_plays(stick).sessions[0]) == ["Alpha", "夜のドライブ"]


@pytest.mark.parametrize("lists", [[], [("HISTORY 001", [])]])
def test_empty_history(stick, library, lists):
    _write_pdb(stick, *lists)
    found = uph.read_stick_plays(stick)
    assert (found.sessions, found.warnings) == ([], [])
    assert _apply(stick, library)["new_plays"] == 0
    assert not (stick / "PIONEER" / "RB_EDITOR_SYNC.json").exists()


def test_damaged_pdb_is_a_warning(stick):
    _write_pdb(stick, ("HISTORY 001", [A, B]))
    whole = _pdb(stick).read_bytes()
    for broken in (b"", b"\0" * 40, whole[: len(whole) - 4096], b"\xff" * 9000):
        _pdb(stick).write_bytes(broken)
        found = uph.read_stick_plays(stick)
        assert found.sessions == []
        assert len(found.warnings) == 1, len(broken)


def test_pdb_page_chain_that_loops_ends(stick):
    _write_pdb(stick, ("HISTORY 001", [A]))
    data = bytearray(_pdb(stick).read_bytes())
    last = len(data) - 4096
    struct.pack_into("<I", data, last + 0x0C, last // 4096)
    for i in range(struct.unpack_from("<I", data, 8)[0]):
        if struct.unpack_from("<I", data, 0x1C + 16 * i)[0] == uph.T_HIST_E:
            struct.pack_into("<I", data, 0x1C + 16 * i + 12, 9999)  # never reached
    _pdb(stick).write_bytes(data)
    assert _titles(uph.read_stick_plays(stick).sessions[0]) == ["Alpha"]


@pytest.mark.parametrize(
    ("name", "date"),
    [
        ("HISTORY 001", None),
        ("2026-12-19", "2026-12-19"),
        ("HISTORY 20261219", "2026-12-19"),
        ("2026/02/30", None),
        ("1202612191", None),
    ],
)
def test_session_date_only_from_the_name(name, date):
    assert uph.session_date(name) == date


def test_same_session_in_both_databases_counts_once(stick, library, monkeypatch):
    _write_pdb(stick, ("HISTORY 001", [A, B, A]), ("HISTORY 002", [D]))
    _one_library(monkeypatch, stick, ("HISTORY 001", [A, B]))
    found = uph.read_stick_plays(stick)
    assert [(s.name, len(s.plays), s.sources) for s in found.sessions] == [
        ("HISTORY 001", 3, (uph.ONE_LIBRARY, uph.DEVICE_LIBRARY)),
        ("HISTORY 002", 1, (uph.DEVICE_LIBRARY,)),
    ]
    assert len(found.rows) == len(TITLES)
    assert _new(stick, library) == {"Alpha": 2, "Böse Ümlaute": 1, "Delta": 1}


def test_other_session_under_the_same_name_is_not_merged(stick, library, monkeypatch):
    _write_pdb(stick, ("HISTORY 001", [B, A]))
    _one_library(monkeypatch, stick, ("HISTORY 001", [A, B]))
    assert len(uph.read_stick_plays(stick).sessions) == 2
    assert _new(stick, library) == {"Alpha": 2, "Böse Ümlaute": 2}


# ─── counting ────────────────────────────────────────────────────────────


def test_second_sync_adds_nothing_and_a_grown_session_only_its_tail(stick, library):
    _write_pdb(stick, ("HISTORY 001", [A, B, A]))
    pdb = _pdb(stick).read_bytes()
    first = _apply(stick, library)
    assert (first["new_plays"], first["errors"]) == (3, [])
    assert (library.stored["101"], library.stored["102"]) == (7, 6)
    assert _pdb(stick).read_bytes() == pdb

    assert _new(stick, library) == {}
    assert _apply(stick, library)["new_plays"] == 0
    assert library.stored["101"] == 7

    _write_pdb(stick, ("HISTORY 001", [A, B, A, A, D]), ("HISTORY 002", [B]))
    assert _apply(stick, library)["new_plays"] == 3
    assert library.stored == {"101": 8, "102": 7, "103": 5, "104": 6}
    assert _new(stick, library) == {}


def test_last_played_is_the_date_of_the_new_session(stick, library):
    _write_pdb(stick, ("2026-12-01", [A]), ("2026-12-19", [A]), ("HISTORY 003", [B]))
    rows = uph.new_plays(stick, library).tracks
    assert rows["101"]["resolved_last_played"] == uph.datetime(2026, 12, 19).timestamp()
    assert rows["102"]["resolved_last_played"] == 0.0


def test_track_not_in_the_library_is_listed_and_counts_once_it_is_back(stick, library):
    gone = library.tracks.pop("102")
    _write_pdb(stick, ("HISTORY 001", [A, B, B]))
    plays = uph.new_plays(stick, library)
    assert plays.as_diff()["unmatched"] == [{"path": _file(B), "title": "Böse Ümlaute", "plays": 2}]
    assert _apply(stick, library)["new_plays"] == 1
    assert library.stored["102"] == 5

    library.tracks["102"] = gone
    assert _new(stick, library) == {"Böse Ümlaute": 2}
    _apply(stick, library)
    assert (library.stored["101"], library.stored["102"]) == (6, 7)


def test_file_name_alone_does_not_hand_plays_to_another_track(stick, library):
    """No profile for the stick: the whole library is searched, also by file name."""
    library.tracks.pop("102")
    library.tracks["200"] = {
        "ID": "200",
        "Title": "Another Recording",
        "Artist": "Somebody",
        "path": f"/music/other/{TITLES[B]}.mp3",
        "PlayCount": 0,
    }
    # Same file name and title under a path this app would not write: still the track.
    library.tracks["103"]["Artist"] = "Renamed Artist"
    _write_pdb(stick, ("HISTORY 001", [B, C]))
    plays = uph.new_plays(stick, library)
    assert list(plays.tracks) == ["103"]
    assert plays.as_diff()["unmatched"] == [{"path": _file(B), "title": TITLES[B], "plays": 1}]


def test_failed_track_stays_new(stick, library):
    _write_pdb(stick, ("HISTORY 001", [A, B]))
    library.locked = {"102"}
    result = _apply(stick, library)
    assert (result["new_plays"], len(result["errors"])) == (1, 1)
    library.locked = set()
    assert _new(stick, library) == {"Böse Ümlaute": 1}


def test_plays_of_tracks_a_sync_took_off_the_stick(stick, library, monkeypatch):
    """The sync deletes them from the kept exportLibrary.db; the rest stays counted."""
    _one_library(monkeypatch, stick, ("HISTORY 001", [A, B, C, A, B]))
    _apply(stick, library)
    _one_library(monkeypatch, stick, ("HISTORY 001", [B, C, B, D]), tracks=(B, C, D))
    assert _new(stick, library) == {"Delta": 1}
    # A is back on the stick and played again
    _one_library(monkeypatch, stick, ("HISTORY 001", [B, C, B, A]))
    assert _new(stick, library) == {"Alpha": 1}


def test_new_list_under_an_old_name_after_a_sync_emptied_the_pdb(stick, library):
    _write_pdb(stick, ("HISTORY 001", [A, B, C]))
    _apply(stick, library)
    _write_pdb(stick, ("HISTORY 001", [D]))
    assert _new(stick, library) == {"Delta": 1}
    _apply(stick, library)
    # The old record is gone: the new list may grow into the same plays.
    _write_pdb(stick, ("HISTORY 001", [D, A]))
    assert _new(stick, library) == {"Alpha": 1}


def test_renamed_track_stays_counted(stick, library, monkeypatch):
    _one_library(monkeypatch, stick, ("HISTORY 001", [A, B]))
    _apply(stick, library)
    monkeypatch.setitem(TITLES, A, "Alpha (Remastered)")
    library.tracks["101"] |= {"Title": TITLES[A], "path": f"/music/{TITLES[A]}.mp3"}
    _one_library(monkeypatch, stick, ("HISTORY 001", [A, B, A]))
    assert _new(stick, library) == {TITLES[A]: 1}


def test_unreadable_database_does_not_count_its_sessions_again(stick, library, monkeypatch):
    _write_pdb(stick, ("HISTORY 001", [A]))
    _one_library(monkeypatch, stick, ("HISTORY 001", [A, B]))
    _apply(stick, library)

    def broken(_path):
        raise uph.StickDbUnreadable("damaged")

    monkeypatch.setattr(uph, "_read_one_library", broken)
    plays = uph.new_plays(stick, library)
    assert (plays.tracks, len(plays.stick.warnings)) == ({}, 1)
    _write_pdb(stick, ("HISTORY 001", [A]), ("HISTORY 002", [D]))
    assert _apply(stick, library)["new_plays"] == 1
    # The database is back: what was counted from it is still known.
    _one_library(monkeypatch, stick, ("HISTORY 001", [A, B]))
    assert _new(stick, library) == {}


def test_two_libraries_count_the_same_stick_apart(stick, library, tmp_path):
    _write_pdb(stick, ("HISTORY 001", [A]))
    _apply(stick, library)
    library.active_db = SimpleNamespace(db_path=str(tmp_path / "other" / "master.db"))
    assert _new(stick, library) == {"Alpha": 1}


def test_count_comes_from_master_db_not_from_the_cache(stick, library):
    _write_pdb(stick, ("HISTORY 001", [A]))
    library.stored["101"] = 41
    _apply(stick, library)
    assert library.stored["101"] == 42


def test_write_protected_stick_changes_nothing(stick, library, monkeypatch):
    _write_pdb(stick, ("HISTORY 001", [A]))

    def refuse(*_a):
        raise RuntimeError("read-only")

    monkeypatch.setattr(uph, "save_usb_sync_meta", refuse)
    with pytest.raises(uph.PlayHistoryError, match="no play was counted"):
        _apply(stick, library)
    assert library.stored["101"] == 5


def test_stick_pulled_after_the_write_takes_the_counts_back(stick, library, monkeypatch):
    _write_pdb(stick, ("HISTORY 001", [A, B]))
    calls = []

    def once(root, meta):
        calls.append(meta)
        if len(calls) > 1:
            raise RuntimeError("device not ready")
        save_usb_sync_meta(root, meta)

    monkeypatch.setattr(uph, "save_usb_sync_meta", once)
    result = _apply(stick, library)
    assert (library.stored["101"], library.stored["102"]) == (5, 5)
    assert (result["committed"], result["new_plays"]) == (0, 0)
    assert "taken back" in result["errors"][0]


def test_damaged_sync_file_is_a_warning(stick, library):
    _write_pdb(stick, ("HISTORY 001", [A]))
    _apply(stick, library)
    meta = stick / "PIONEER" / "RB_EDITOR_SYNC.json"
    assert load_usb_sync_meta(str(stick))[uph.META_KEY]
    meta.write_text("{ torn", encoding="utf-8")
    assert "counted again" in uph.new_plays(stick, library).stick.warnings[0]
    meta.write_text(json.dumps({uph.META_KEY: {"x": 1}, "tracks": {}}), encoding="utf-8")
    assert uph.new_plays(stick, library).stick.warnings == []


# ─── routes ──────────────────────────────────────────────────────────────


def _call(method: str, url: str, **kw):
    import httpx

    from app import main
    from app.auth import SESSION_TOKEN

    async def go():
        transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
        headers = {"Authorization": f"Bearer {SESSION_TOKEN}"}
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver", headers=headers
        ) as ac:
            return await ac.request(method, url, **kw)

    return asyncio.run(go())


@pytest.fixture
def routes(library, monkeypatch) -> _Library:
    from app import main

    monkeypatch.setattr(main, "db", library)
    monkeypatch.setattr(main, "_is_rekordbox_running", lambda: False)
    return library


def _diff(stick: Path) -> dict:
    reply = _call("GET", "/api/usb/playcount/diff", params={"usb_root": str(stick)})
    assert reply.status_code == 200, reply.text
    return reply.json()["data"]


def test_routes_diff_apply_diff(stick, routes):
    _write_pdb(stick, ("HISTORY 001", [A, B, A]))
    data = _diff(stick)
    assert (data["source"], data["can_apply"], data["conflicts"]) == ("history", True, [])
    assert [
        (r["track_id"], r["pc_count"], r["new_plays"], r["resolved_count"]) for r in data["auto"]
    ] == [("101", 5, 2, 7), ("102", 5, 1, 6)]
    body = {"usb_root": str(stick), "history": True}
    done = _call("POST", "/api/usb/playcount/resolve", json=body).json()["data"]
    assert (done["committed"], done["new_plays"], done["errors"]) == (2, 3, [])
    assert routes.tracks["101"]["PlayCount"] == 7
    after = _diff(stick)
    assert (after["auto"], after["history"]["new_plays"]) == ([], 0)
    assert after["last_sync_ts"] > 0


def test_resolve_is_refused_while_rekordbox_runs_and_without_a_live_library(
    stick, routes, monkeypatch
):
    from app import main

    _write_pdb(stick, ("HISTORY 001", [A]))
    body = {"usb_root": str(stick), "history": True}
    monkeypatch.setattr(main, "_is_rekordbox_running", lambda: True)
    assert _call("POST", "/api/usb/playcount/resolve", json=body).status_code == 409
    monkeypatch.setattr(main, "_is_rekordbox_running", lambda: False)
    monkeypatch.setattr(routes, "mode", "xml", raising=False)
    assert _call("POST", "/api/usb/playcount/resolve", json=body).status_code == 409
    assert routes.stored["101"] == 5


def test_xml_library_shows_the_plays_of_its_own_tracks(stick, routes, tmp_path, monkeypatch):
    """The real XML library: its rows carry the id under another name than live rows."""
    from xml.sax.saxutils import quoteattr

    from app import main
    from app.database import RekordboxDB
    from app.xml_generator import location_for_path

    def load(*numbers: int) -> None:
        rows = "".join(
            f'<TRACK TrackID="{100 + n}" Name={quoteattr(TITLES[n])} Artist="Artist" PlayCount="5"'
            f" Location={quoteattr(location_for_path(routes.tracks[str(100 + n)]['path']))}/>"
            for n in numbers
        )
        path = tmp_path / "library.xml"
        path.write_text(
            f"<DJ_PLAYLISTS><COLLECTION>{rows}</COLLECTION></DJ_PLAYLISTS>", encoding="utf-8"
        )
        assert library.xml_db.load_xml(str(path))

    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    library = RekordboxDB()
    library.mode, library.loaded = "xml", True
    monkeypatch.setattr(main, "db", library)
    _write_pdb(stick, ("HISTORY 001", [A, B, B, C]))

    def rows(data: dict) -> list[tuple]:
        return [
            (r["track_id"], r["title"], r["pc_count"], r["new_plays"], r["resolved_count"])
            for r in data["auto"]
        ]

    load(A, B, C, D)
    data = _diff(stick)
    assert (data["source"], data["can_apply"], data["history"]["new_plays"]) == (
        "history",
        False,
        4,
    )
    assert rows(data) == [
        ("101", TITLES[A], 5, 1, 6),
        ("102", TITLES[B], 5, 2, 7),
        ("103", TITLES[C], 5, 1, 6),
    ]

    load(A, C, D)
    data = _diff(stick)
    assert rows(data) == [("101", TITLES[A], 5, 1, 6), ("103", TITLES[C], 5, 1, 6)]
    assert data["history"]["new_plays"] == 2
    assert data["history"]["unmatched"] == [{"path": _file(B), "title": TITLES[B], "plays": 2}]


def test_library_row_without_an_id_gets_no_plays(stick, library):
    library.tracks.pop("102")
    no_id = {"Title": "No Id", "Artist": "Somebody", "path": "", "PlayCount": 0}
    rows = [*library.tracks.values(), no_id]
    known = uph.library_tracks(SimpleNamespace(get_all_tracks=lambda: rows))
    assert [t["track_id"] for t in known] == ["101", "103", "104"]


def test_history_route_lists_the_sessions(stick, routes):
    url = "/api/usb/history"
    assert _call("POST", url, json={"drive": str(stick)}).status_code == 404
    _write_pdb(stick, ("HISTORY 001", [B, A]))
    (session,) = _call("POST", url, json={"drive": str(stick)}).json()["sessions"]
    assert session["name"] == "HISTORY 001"
    assert [(t["seq"], t["title"]) for t in session["tracks"]] == [
        (1, "Böse Ümlaute"),
        (2, "Alpha"),
    ]


def test_no_history_and_no_xml(stick, routes):
    _write_pdb(stick)
    data = _diff(stick)
    assert (data["source"], data["auto"], data["history"]) == ("none", [], None)


# ─── real exportLibrary.db ───────────────────────────────────────────────


def test_one_library_rows_are_read_from_a_copy(tmp_path, stick):
    pytest.importorskip("rbox")
    if tool.find_dll() is None:
        pytest.skip("needs Rekordbox's sqlite3.dll to plant history rows")
    from app.usb_one_library import OneLibraryUsbWriter
    from tests.test_onelibrary_track_limit import _library

    source = _library(tmp_path, 4)
    list(OneLibraryUsbWriter(str(stick), library_id="lib").sync(source, audio_copy=True))
    db_path = stick / "PIONEER" / "rekordbox" / "exportLibrary.db"
    db = tool.CipherDb(db_path)
    try:
        tool.inject(db, lists=2, plays=4, seed=3)
        tool.grow(db, plays=2, seed=3)
        planted = tool.dump(db)
    finally:
        db.close()
    before = _fingerprint(stick)
    found = uph.read_stick_plays(stick)
    assert found.warnings == []
    assert [[p.path for p in s.plays] for s in found.sessions] == [
        [path for hid, _cid, _seq, path in planted["plays"] if int(hid) == n] for n in (1, 2)
    ]
    assert [(s.name, len(s.plays)) for s in found.sessions] == [
        ("HISTORY 001", 4),
        ("HISTORY 002", 6),
    ]
    assert len(found.rows) == 4
    assert _fingerprint(stick) == before


def test_file_that_is_no_database_is_a_warning(stick):
    pytest.importorskip("rbox")
    (stick / "PIONEER" / "rekordbox" / "exportLibrary.db").write_bytes(b"not a database" * 999)
    found = uph.read_stick_plays(stick)
    assert (found.sessions, found.read, len(found.warnings)) == ([], set(), 1)


def test_a_play_counted_under_a_key_with_the_last_dot_stays_counted():
    """Records from before `path_key` dropped the dots of a folder name."""
    play = uph.PlayedFile("/Contents/N.W.A./T/a.mp3", "T")
    assert uph._matches(["/contents/n.w.a./t/a.mp3", "", 1], play)
    assert uph._matches([play.key, "", 1], play)
    assert not uph._matches(["/contents/nwa/t/a.mp3", "", 1], play)
