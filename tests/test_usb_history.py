"""Player history on a stick survives a re-sync (app/usb_history.py + OneLibrary writer).

Unit tests for the slot plan and the play drop need nothing. The sync tests run
the full writer against a folder stick under `tmp_path` and need rbox; rbox
cannot create history rows, so they stand the plays in through
`read_stick_history`. The last test plants real rows the way a player stores
them (scripts/dev/stick_history.py, Rekordbox's SQLCipher dll) and only runs on
a Windows PC with Rekordbox installed.
"""

from __future__ import annotations

import gc
import importlib.util
import sys
from pathlib import Path

import pytest

from app import usb_history
from app.usb_history import HistoryEntry, StickHistory, plan_slots

ROOT = Path(__file__).resolve().parents[1]


# ─── slot plan ───────────────────────────────────────────────────────────


def test_path_key_ignores_case_normal_form_and_separators():
    assert usb_history.path_key("/Contents/Beyoncé/A.MP3") == usb_history.path_key(
        "\\contents\\beyoncé\\a.mp3"
    )


def test_track_keeps_the_row_holding_its_file():
    rows = {
        1: ("/Contents/A/a.mp3", 100),
        2: ("/Contents/B/b.mp3", 200),
        3: ("/Contents/C/c.mp3", 9),
    }
    plan = plan_slots(rows, [("/contents/b/B.mp3", 200), None, ("/Contents/D/d.mp3", 400)])
    assert plan.ordered == [2, None, None]
    assert plan.kept == {2}
    assert plan.stale == [1, 3]


def test_relocated_file_keeps_its_row_by_name_and_size():
    rows = {4: ("/Contents/Old Name/x.mp3", 500), 5: ("/Contents/Other/y.mp3", 500)}
    plan = plan_slots(rows, [("/Contents/New Name/x.mp3", 500), ("/Contents/Z/y.mp3", 501)])
    assert plan.ordered == [4, None]
    assert plan.stale == [5]


def test_rows_of_one_path_go_out_lowest_id_first():
    rows = {5: ("/Contents/A/a.mp3", 1), 2: ("/Contents/A/a.mp3", 1)}
    assert plan_slots(rows, [("/Contents/A/a.mp3", 1)] * 3).ordered == [2, 5, None]


def test_new_track_never_gets_the_row_of_a_track_that_left():
    rows = {1: ("/Contents/Gone/gone.mp3", 300)}
    plan = plan_slots(rows, [("/Contents/New/new.mp3", 300)])
    assert plan.ordered == [None]
    assert plan.stale == [1]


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
    plays = [(1, 10), (1, 11), (1, 10), (2, 12), (2, 11)]
    history = StickHistory(
        lists=2, entries=[HistoryEntry(h, c) for h, c in plays], rows={10: ("", 0), 11: ("", 0)}
    )
    db = _FakeDb(plays)
    counts = usb_history.drop_entries(db, history, kept={11, 12})
    assert counts == {"lists": 2, "kept": 3, "dropped": 2, "lost": 0}
    assert db.plays == [(1, 11), (2, 12), (2, 11)]
    assert usb_history.carried(history, {11, 12}) == 3


def test_no_stick_db_means_no_history(tmp_path):
    assert usb_history.read_stick_history(tmp_path / "exportLibrary.db") is None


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


def _db_path(stick: Path) -> Path:
    return stick / "PIONEER" / "rekordbox" / "exportLibrary.db"


def _state(stick: Path) -> dict:
    import rbox

    db = rbox.OneLibrary(str(_db_path(stick)))
    try:
        rows = {
            int(c.id): {
                "title": c.title,
                "path": c.path,
                "refs": (c.artist_id, c.album_id, c.genre_id, c.key_id),
                "anlz": c.analysis_data_file_path,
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
    }


def _stand_in_plays(monkeypatch, plays: dict[str, int]) -> None:
    """The stick DB reads back as if a player played each title `plays[title]` times."""
    import rbox

    def read(db_path: Path) -> StickHistory | None:
        if not Path(db_path).is_file():
            return None
        db = rbox.OneLibrary(str(db_path))
        try:
            rows = {int(c.id): (c.path or "", int(c.file_size or 0)) for c in db.get_contents()}
            titles = {int(c.id): c.title for c in db.get_contents()}
        finally:
            del db
            gc.collect()
        entries = [
            HistoryEntry(1, cid)
            for cid, title in titles.items()
            for _ in range(plays.get(title, 0))
        ]
        return StickHistory(lists=1, entries=entries, rows=rows) if entries else None

    monkeypatch.setattr(usb_history, "read_stick_history", read)


def _without(helpers, source, title: str, extra: dict | None = None):
    gone = next(t["id"] for t in source.tracks if t["title"] == title)
    tracks = [t for t in source.tracks if t["id"] != gone] + ([extra] if extra else [])
    playlists = [
        {**p, "track_ids": [tid for tid in p["track_ids"] if tid != gone]} for p in source.playlists
    ]
    if extra:
        playlists[0]["track_ids"].append(extra["id"])
    return helpers._Source(tracks, playlists, source.sidecar)


def _final(events: list[dict]) -> dict:
    assert not [e for e in events if e.get("stage") in ("error", "warning")], events
    assert events[-1]["stage"] == "complete"
    return events[-1]


def test_fresh_stick_writes_no_history(onelib, tmp_path, no_analysis):
    source = onelib._library(tmp_path, 4)
    final = _final(onelib._sync(tmp_path / "stick", source))
    assert final["history"] is None
    assert final["message"] == "OneLibrary export written: 4 tracks"


def test_resync_keeps_rows_of_played_tracks(onelib, tmp_path, no_analysis, monkeypatch):
    source = onelib._library(tmp_path, 6)
    stick = tmp_path / "stick"
    _final(onelib._sync(stick, source))
    before = _state(stick)

    _stand_in_plays(monkeypatch, {"Track 0001": 2, "Track 0003": 1})
    final = _final(onelib._sync(stick, source))
    after = _state(stick)

    assert final["history"] == {"lists": 1, "kept": 3, "dropped": 0, "lost": 0}
    assert "player history: 3 play(s) kept in 1 list(s), 0 dropped" in final["message"]
    assert after["ids"] == before["ids"]
    assert after["playlists"] == before["playlists"]
    assert after["number"] == 6
    assert after["rows"] == before["rows"]


def test_track_that_left_drops_its_plays_new_track_gets_own_row(
    onelib, tmp_path, no_analysis, monkeypatch
):
    source = onelib._library(tmp_path, 6)
    stick = tmp_path / "stick"
    _final(onelib._sync(stick, source))
    before = _state(stick)

    fresh_audio = tmp_path / "music" / "fresh.mp3"
    fresh_audio.write_bytes(b"\xff\xfb" + b"\x01" * 80)
    fresh = {
        "id": "2000",
        "title": "Fresh",
        "artist": "",
        "album": "",
        "genre": "",
        "key": "",
        "label": "",
        "bpm": 125.0,
        "duration_ms": 30000,
        "path": str(fresh_audio),
    }
    _stand_in_plays(monkeypatch, {"Track 0001": 2, "Track 0003": 1})
    final = _final(onelib._sync(stick, _without(onelib, source, "Track 0001", fresh)))
    after = _state(stick)

    assert final["history"] == {"lists": 1, "kept": 1, "dropped": 2, "lost": 0}
    assert "Track 0001" not in after["ids"]
    for title, cid in after["ids"].items():
        if title != "Fresh":
            assert before["ids"][title] == cid
    # A new row, cloned from the lowest stick row: none of that track's refs or ANLZ.
    assert after["ids"]["Fresh"] > max(before["rows"])
    base = before["rows"][min(before["rows"])]
    assert all(ref is not None for ref in base["refs"])
    assert after["rows"][after["ids"]["Fresh"]]["refs"] == (None, None, None, None)
    assert after["rows"][after["ids"]["Fresh"]]["anlz"] != base["anlz"]
    assert after["number"] == 6

    tables = onelib._read_pdb(stick / "PIONEER" / "rekordbox" / "export.pdb")
    assert set(onelib._pdb_tracks(tables)) == set(after["rows"])


def test_failed_write_keeps_the_row_and_its_plays(onelib, tmp_path, no_analysis, monkeypatch):
    """A played track whose new file cannot be copied (full stick) has not left the stick."""
    from app import usb_one_library

    source = onelib._library(tmp_path, 6)
    stick = tmp_path / "stick"
    _final(onelib._sync(stick, source))
    before = _state(stick)

    changed = next(t for t in source.tracks if t["title"] == "Track 0001")
    Path(changed["path"]).write_bytes(b"\xff\xfb" + b"\x02" * 200)  # re-tagged: size differs
    real_copy = usb_one_library._copy_file_atomic

    def full_stick(src: Path, dst: Path) -> None:
        if Path(src) == Path(changed["path"]):
            raise OSError(28, "No space left on device")
        real_copy(src, dst)

    monkeypatch.setattr(usb_one_library, "_copy_file_atomic", full_stick)
    _stand_in_plays(monkeypatch, {"Track 0001": 2, "Track 0003": 1})
    final = _final(onelib._sync(stick, source))
    after = _state(stick)

    assert final["history"] == {"lists": 1, "kept": 3, "dropped": 0, "lost": 0}
    assert final["message"].startswith(
        "OneLibrary export written: 5 tracks, 1 more left as the last sync wrote them"
    )
    assert after["ids"] == before["ids"]
    assert after["rows"] == before["rows"]
    assert after["playlists"] == before["playlists"]
    assert after["number"] == 6
    tables = onelib._read_pdb(stick / "PIONEER" / "rekordbox" / "export.pdb")
    assert set(onelib._pdb_tracks(tables)) == set(after["rows"])


def test_plays_only_of_tracks_that_left_rebuild_from_template(
    onelib, tmp_path, no_analysis, monkeypatch
):
    source = onelib._library(tmp_path, 4)
    stick = tmp_path / "stick"
    _final(onelib._sync(stick, source))

    _stand_in_plays(monkeypatch, {"Track 0001": 2})
    final = _final(onelib._sync(stick, _without(onelib, source, "Track 0001")))

    assert final["history"] == {"lists": 0, "kept": 0, "dropped": 2, "lost": 0}
    assert sorted(_state(stick)["rows"]) == [1, 2, 3]


def test_playlists_not_cleared_rebuilds_and_warns(onelib, tmp_path, no_analysis, monkeypatch):
    source = onelib._library(tmp_path, 4)
    stick = tmp_path / "stick"
    _final(onelib._sync(stick, source))

    _stand_in_plays(monkeypatch, {"Track 0002": 3})
    monkeypatch.setattr(usb_history, "clear_playlists", lambda _path: False)
    events = onelib._sync(stick, source)

    warnings = [e for e in events if e.get("stage") == "warning"]
    assert len(warnings) == 1 and "could not be kept" in warnings[0]["message"]
    assert events[-1]["history"] == {"lists": 0, "kept": 0, "dropped": 0, "lost": 3}
    assert "3 not kept" in events[-1]["message"]


# ─── real player rows (Windows PC with Rekordbox) ────────────────────────


def _dev_tool():
    spec = importlib.util.spec_from_file_location(
        "stick_history", ROOT / "scripts" / "dev" / "stick_history.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _dump(tool, stick: Path) -> dict:
    db = tool.CipherDb(_db_path(stick))
    try:
        return tool.dump(db)
    finally:
        db.close()


@pytest.mark.skipif(sys.platform != "win32", reason="needs Rekordbox's SQLCipher dll")
def test_real_history_rows_survive_resync(onelib, tmp_path, no_analysis):
    tool = _dev_tool()
    if tool.find_dll() is None:
        pytest.skip("Rekordbox not installed")
    source = onelib._library(tmp_path, 6)
    stick = tmp_path / "stick"
    _final(onelib._sync(stick, source))
    assert _dump(tool, stick)["plays"] == []

    db = tool.CipherDb(_db_path(stick))
    try:
        tool.inject(db, lists=2, plays=4, seed=3)
    finally:
        db.close()
    planted = _dump(tool, stick)
    assert len(planted["plays"]) == 8

    final = _final(onelib._sync(stick, source))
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
    final = _final(onelib._sync(stick, _without(onelib, source, gone_title)))
    left = _dump(tool, stick)
    dropped = planted["play_counts"][gone_path]
    assert final["history"] == {"lists": 2, "kept": 8 - dropped, "dropped": dropped, "lost": 0}
    assert left["plays"] == [p for p in planted["plays"] if p[3] != gone_path]
    assert left["lists"] == planted["lists"]
