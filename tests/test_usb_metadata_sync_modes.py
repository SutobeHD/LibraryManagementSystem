"""USB metadata sync modes: smart, manual PC is Main / USB is Main, category choice.

The panel promised these since PR #119 and showed them disabled. Decision table and
tag surgery are pure; the end-to-end tests run the real template stick + rbox with a
library stand-in (rows with usn / updated_at, metadata writes) under `tmp_path`.
"""

from __future__ import annotations

import asyncio
import gc
import hashlib
import json
import sys
import weakref
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app import anlz_usb_export as ux
from app import usb_manager
from app import usb_metadata_sync as mds
from app.anlz_writer import build_2ex, build_dat, build_ext
from app.usb_manager import UsbSyncEngine
from app.usb_metadata_sync import (
    KEEP_STICK,
    TO_PC,
    TO_STICK,
    Decision,
    OptionsError,
    SyncOptions,
    decide,
)

rbox = pytest.importorskip("rbox")

from tests.test_anlz_usb_export import BEATS, LOCAL, PHRASES  # noqa: E402
from tests.test_onelibrary_track_limit import _library, _Source  # noqa: E402
from tests.test_usb_metadata_sync import _pdb_rows  # noqa: E402

OLD = datetime(2020, 1, 1, tzinfo=timezone.utc)
FUTURE = datetime.now(timezone.utc) + timedelta(days=1)


# ── options + decision table ─────────────────────────────────────────────


def test_options_parse_validates_and_drops_play_counts() -> None:
    assert SyncOptions.parse().is_default
    opts = SyncOptions.parse("SMART", "pc", ["ratings", "play_counts"], True)
    assert (opts.mode, opts.categories, opts.dry_run) == ("smart", {"ratings"}, True)
    usb = SyncOptions.parse("manual", "usb", ["ratings", "hot_cues", "beat_grids"])
    assert usb.active_categories() == ("ratings",)
    assert usb.may_write_pc and not usb.writes_stick
    for bad in ({"mode": "auto"}, {"main": "cloud"}, {"categories": ["ratings", "bpm"]}):
        with pytest.raises(OptionsError):
            SyncOptions.parse(**bad)


SMART = SyncOptions.parse("smart")
PC_MAIN = SyncOptions.parse("manual", "pc")
USB_MAIN = SyncOptions.parse("manual", "usb")


@pytest.mark.parametrize(
    ("opts", "cat", "pc", "stick", "base", "has_base", "pc_newer", "want"),
    [
        (SMART, "ratings", 3, 3, 1, True, None, Decision(None)),
        (PC_MAIN, "ratings", 4, 2, 2, True, False, Decision(TO_STICK, False, "pc_main", "pc")),
        (USB_MAIN, "color", 4, 2, 4, True, True, Decision(TO_PC, False, "usb_main", "stick")),
        (SMART, "ratings", 4, 2, 2, True, False, Decision(TO_STICK, False, "pc_changed", "pc")),
        (SMART, "color", 2, 6, 2, True, True, Decision(TO_PC, False, "stick_changed", "stick")),
        (
            SMART,
            "hot_cues",
            "a",
            "b",
            "a",
            True,
            True,
            Decision(KEEP_STICK, False, "stick_changed", "stick"),
        ),
        (SMART, "tags", "p", "s", "b", True, True, Decision(TO_STICK, True, "both_changed", "pc")),
        (SMART, "tags", "p", "s", "b", True, False, Decision(TO_PC, True, "both_changed", "stick")),
        (SMART, "tags", "p", "s", "b", True, None, Decision(TO_STICK, True, "both_changed", "pc")),
        (SMART, "ratings", 1, 5, None, False, False, Decision(TO_PC, True, "no_baseline", "stick")),
        (
            SMART,
            "beat_grids",
            "a",
            "b",
            None,
            False,
            False,
            Decision(KEEP_STICK, True, "no_baseline", "stick"),
        ),
    ],
)
def test_decision_table(opts, cat, pc, stick, base, has_base, pc_newer, want) -> None:
    assert decide(opts, cat, pc, stick, base, has_base, pc_newer) == want


# ── ANLZ tag surgery ─────────────────────────────────────────────────────


def _trio(folder: Path, hot_ms: tuple[int, ...] = (), mem_ms: tuple[int, ...] = ()) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    hot = [{"number": i, "type": "hot_cue", "time_ms": ms} for i, ms in enumerate(hot_ms)]
    mem = [{"type": "memory_cue", "time_ms": ms} for ms in mem_ms]
    (folder / "ANLZ0000.DAT").write_bytes(
        build_dat(LOCAL, BEATS, [0] * 400, [7] * 400, [3] * 100, hot_cues=hot, memory_cues=mem)
    )
    (folder / "ANLZ0000.EXT").write_bytes(
        build_ext(
            LOCAL,
            BEATS,
            [1] * 900,
            [2] * 900,
            [[1, 2, 3, 4, 5, 6]] * 1200,
            phrases=PHRASES,
            duration_ms=30000,
            hot_cues=hot,
            memory_cues=mem,
            bpm=128.0,
        )
    )
    (folder / "ANLZ0000.2EX").write_bytes(build_2ex(LOCAL, [[1, 2, 3]] * 300, [[4, 5, 6]] * 1200))
    return folder / "ANLZ0000.DAT"


def _digests(dat: Path) -> dict[str, str]:
    files = ux._read_source(dat)
    return {c: mds.category_digest(files, c) for c in mds.ANLZ_CATEGORIES}


def test_replace_tags_swaps_one_category_and_keeps_the_file_valid(tmp_path: Path) -> None:
    a = _trio(tmp_path / "a", hot_ms=(1000,), mem_ms=(5000,))
    b = _trio(tmp_path / "b", hot_ms=(2000, 3000, 4000))
    keep = mds.category_tags(ux._read_source(b), "hot_cues")
    assert set(keep) == {".DAT", ".EXT"}

    out = tmp_path / "out"
    written = ux.export_trio(a, out, "/Contents/A/T/t.mp3", keep_tags=keep)
    assert written == ["ANLZ0000.DAT", "ANLZ0000.EXT", "ANLZ0000.2EX"]
    got = _digests(out / "ANLZ0000.DAT")  # _read_source validates the rebuilt files
    assert got["hot_cues"] == _digests(b)["hot_cues"] != _digests(a)["hot_cues"]
    assert got["memory_cues"] == _digests(a)["memory_cues"]
    assert got["beat_grids"] == _digests(a)["beat_grids"]
    for name in ("ANLZ0000.DAT", "ANLZ0000.EXT"):
        data = (out / name).read_bytes()
        assert int.from_bytes(data[8:12], "big") == len(data)


# ── end to end ───────────────────────────────────────────────────────────


class _LiveSource(_Source):
    """`_library` tracks, but one ANLZ sidecar per track (cues can differ per track)."""

    mode = "live"

    def get_anlz_sidecar_dir(self, track):
        return self.sidecar / str(track["id"])

    def get_track(self, tid):
        return next((t for t in self.tracks if t["id"] == str(tid)), None)


_KEYS = {"Rating": "rating", "ColorID": "color_id", "Comment": "comment"}


class _Library:
    """The `db` facade as the metadata sync uses it: live rows + metadata writes."""

    mode = "live"

    def __init__(self, source: _LiveSource, db_file: Path) -> None:
        self.source, self.live_db_path = source, db_file
        self.usn = {t["id"]: 1 for t in source.tracks}
        self.updated = {t["id"]: OLD for t in source.tracks}
        self.writes: list[tuple[str, dict]] = []
        self.fail_on: str | None = None

    def get_content_by_id(self, tid):
        tid = str(tid)
        return SimpleNamespace(rb_local_usn=self.usn[tid], updated_at=self.updated[tid])

    def edit(self, tid: str, when: datetime | None = None, **fields) -> None:
        """A library edit: values, usn and updated_at move together."""
        self.source.get_track(tid).update(fields)
        self.usn[tid] += 1
        self.updated[tid] = when or datetime.now(timezone.utc)

    def update_tracks_metadata(self, ids, fields) -> None:
        for tid in ids:
            if tid == self.fail_on:
                raise RuntimeError("disk full")
            self.edit(tid, **{_KEYS[k]: v for k, v in fields.items()})
            self.writes.append((tid, dict(fields)))


def _db(stick: Path) -> Path:
    return stick / "PIONEER" / "rekordbox" / "exportLibrary.db"


def _rows(stick: Path) -> dict[str, dict]:
    db = rbox.OneLibrary(str(_db(stick)))
    try:
        return {
            c.title: {
                "rating": c.rating,
                "color": c.color_id,
                "comment": c.dj_comment or "",
                "anlz": c.analysis_data_file_path,
            }
            for c in db.get_contents()
        }
    finally:
        del db
        gc.collect()


def _edit_stick(stick: Path, title: str, **fields) -> None:
    """A CDJ-side edit of one exportLibrary.db row."""
    db = rbox.OneLibrary(str(_db(stick)))
    try:
        for c in db.get_contents():
            if c.title == title:
                for key, value in fields.items():
                    setattr(c, key, value)
                db.update_content(c)
    finally:
        del db
        gc.collect()


def _stick_dat(stick: Path, title: str) -> Path:
    return stick / _rows(stick)[title]["anlz"].lstrip("/")


def _edit_stick_cues(stick: Path, title: str, donor: Path) -> None:
    """A CDJ-side hot-cue edit: the donor trio's hot cues into the stick's ANLZ files."""
    keep = mds.category_tags(ux._read_source(donor), "hot_cues")
    dat = _stick_dat(stick, title)
    for suffix, tags in keep.items():
        path = dat.with_suffix(suffix)
        path.write_bytes(ux.replace_tags(path.read_bytes(), tags))


def _files(stick: Path) -> dict[str, tuple[int, str]]:
    """Every stick file except the lock: (mtime_ns, sha256)."""
    return {
        str(p.relative_to(stick)): (
            p.stat().st_mtime_ns,
            hashlib.sha256(p.read_bytes()).hexdigest(),
        )
        for p in stick.rglob("*")
        if p.is_file() and p.name != ".rbep_sync_lock"
    }


@pytest.fixture
def rig(tmp_path: Path, monkeypatch):
    from app import anlz_sidecar

    def boom(*_a, **_k):
        raise AssertionError("metadata sync must never re-analyse")

    monkeypatch.setattr(anlz_sidecar, "write_companion_anlz", boom)
    base = _library(tmp_path, 6)
    source = _LiveSource(base.tracks, base.playlists, tmp_path / "side_per_track")
    for t in source.tracks:
        _trio(source.get_anlz_sidecar_dir(t), hot_ms=(1000,), mem_ms=(9000,))
    db_file = tmp_path / "master.db"
    db_file.write_bytes(b"stand-in master.db")
    lib = _Library(source, db_file)
    stick = tmp_path / "stick"
    stick.mkdir()
    engine = UsbSyncEngine(str(db_file), str(stick))
    monkeypatch.setattr("app.library_source.from_db", lambda _db: source)
    monkeypatch.setattr("app.database.db", lib)
    monkeypatch.setattr("app.usb_manager.UsbProfileManager.save_profile", lambda p: p)
    monkeypatch.setattr("app.usb_manager.UsbProfileManager.get_settings", lambda: {})
    monkeypatch.setattr(mds, "_rekordbox_running", lambda: False)
    profile = {"device_id": "dev", "drive": str(stick)}
    events = list(engine.sync_playlists(profile, ["all"], ["library_one"]))
    assert events[-1]["stage"] == "complete", events[-1]

    def run(mode="manual", main="pc", categories=None, dry_run=False) -> dict:
        opts = SyncOptions.parse(mode, main, categories, dry_run)
        return list(engine.sync_metadata(profile, ["library_one"], opts))[-1]

    return SimpleNamespace(
        source=source, lib=lib, stick=stick, engine=engine, profile=profile, run=run, tmp=tmp_path
    )


def _baseline(stick: Path) -> dict:
    return json.loads((stick / "PIONEER" / mds.BASELINE_NAME).read_text(encoding="utf-8"))


def test_pc_main_writes_once_then_nothing_and_a_normal_sync_drops_the_baseline(rig) -> None:
    first = rig.run()
    assert first["stage"] == "complete", first
    assert first["written"]["stick_files"] and first["written"]["baseline"]
    assert first["plan"]["rewrite_reasons"] == ["no baseline (none)"]
    assert set(_baseline(rig.stick)["tracks"]) == {t["id"] for t in rig.source.tracks}
    before = _files(rig.stick)

    second = rig.run()
    assert second["stage"] == "complete", second
    assert second["message"].startswith("Nothing to write (6 tracks)")
    assert second["written"] == {
        "library_rows": 0,
        "stick_files": False,
        "baseline": False,
        "backup": [],
    }
    assert _files(rig.stick) == before  # db, pdb, ANLZ, audio, baseline: untouched
    assert rig.lib.writes == []

    preview = rig.run("smart", dry_run=True)
    assert preview["plan"]["dry_run"] and preview["message"].startswith("Preview (6 tracks)")
    assert _files(rig.stick) == before

    list(rig.engine.sync_playlists(rig.profile, ["all"], ["library_one"]))
    assert not (rig.stick / "PIONEER" / mds.BASELINE_NAME).exists()


def test_manual_pc_main_category_choice_keeps_unticked_values_on_the_stick(rig) -> None:
    assert rig.run()["stage"] == "complete"
    t = rig.source.tracks
    audio = {k: v for k, v in _files(rig.stick).items() if k.startswith("Contents")}
    rig.lib.edit(t[0]["id"], rating=5)
    rig.lib.edit(t[1]["id"], color_id="3")
    _edit_stick(rig.stick, "Track 0002", dj_comment="cdj note")
    _trio(rig.source.get_anlz_sidecar_dir(t[3]), hot_ms=(1500, 2500), mem_ms=(9000,))
    old_hot = _digests(_stick_dat(rig.stick, "Track 0003"))["hot_cues"]

    done = rig.run("manual", "pc", ["ratings", "beat_grids"])

    assert done["stage"] == "complete", done
    assert done["plan"]["to_stick"] == {"ratings": 1}
    rows = _rows(rig.stick)
    assert rows["Track 0000"]["rating"] == 5
    assert rows["Track 0001"]["color"] == 0  # colour not ticked: the stick keeps its own
    assert rows["Track 0002"]["comment"] == "cdj note"  # comment not ticked: kept
    assert _digests(_stick_dat(rig.stick, "Track 0003"))["hot_cues"] == old_hot
    pdb = _pdb_rows(rig.stick)
    assert (pdb["Track 0000"]["rating"], pdb["Track 0001"]["color"]) == (5, 0)
    assert rig.lib.writes == []
    assert {k: v for k, v in _files(rig.stick).items() if k.startswith("Contents")} == audio

    # Hot cues ticked now: the PC's two cues reach the stick, the colour still stays.
    done = rig.run("manual", "pc", ["ratings", "hot_cues"])
    assert done["plan"]["to_stick"] == {"hot_cues": 1}, done["plan"]
    pc_hot = _digests(rig.source.get_anlz_sidecar_dir(t[3]) / "ANLZ0000.DAT")["hot_cues"]
    assert _digests(_stick_dat(rig.stick, "Track 0003"))["hot_cues"] == pc_hot
    assert _rows(rig.stick)["Track 0001"]["color"] == 0


def test_usb_main_pulls_ticked_rows_into_the_library_and_leaves_the_stick(rig) -> None:
    assert rig.run()["stage"] == "complete"
    t = rig.source.tracks
    _edit_stick(rig.stick, "Track 0000", rating=2)
    _edit_stick(rig.stick, "Track 0001", color_id=7)
    _edit_stick(rig.stick, "Track 0002", dj_comment="from the booth")
    before = {k: v for k, v in _files(rig.stick).items() if not k.endswith(mds.BASELINE_NAME)}

    rig.lib.mode = "xml"
    refused = rig.run("manual", "usb", ["ratings"])
    assert (refused["stage"], refused["code"]) == ("error", mds.CODE_NEEDS_LIVE)
    rig.lib.mode = "live"

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(mds, "_rekordbox_running", lambda: True)
        blocked = rig.run("manual", "usb", ["ratings", "color"])
    assert (blocked["stage"], blocked["code"]) == ("error", mds.CODE_REKORDBOX_RUNNING)
    assert rig.lib.writes == []

    done = rig.run("manual", "usb", ["ratings", "color", "hot_cues"])

    assert done["stage"] == "complete", done
    assert sorted(rig.lib.writes) == [(t[0]["id"], {"Rating": 2}), (t[1]["id"], {"ColorID": 7})]
    assert t[2].get("comment", "") == ""  # comment not ticked: library untouched
    assert "hot_cues" in done["plan"]["skipped_categories"]
    assert done["written"]["backup"] and all(".mdsyncbak-" in b for b in done["written"]["backup"])
    after = _files(rig.stick)
    assert {k: v for k, v in after.items() if not k.endswith(mds.BASELINE_NAME)} == before

    again = rig.run("manual", "usb", ["ratings", "color"])
    assert again["message"].startswith("Nothing to write"), again
    assert len(rig.lib.writes) == 2


def test_usb_main_pull_makes_the_next_stick_sync_rebuild_export_pdb(rig) -> None:
    """A CDJ edit lands in exportLibrary.db only; USB is Main writes no stick file.

    PC test 2026-12-16: export.pdb / rekordbox.xml kept the old rating, and the next
    PC is Main sync saw library == exportLibrary.db and wrote nothing, so they stayed
    behind for good.
    """
    assert rig.run()["stage"] == "complete"
    old = _pdb_rows(rig.stick)["Track 0000"]["rating"]
    _edit_stick(rig.stick, "Track 0000", rating=(old + 2) % 6)

    pulled = rig.run("manual", "usb", ["ratings"])
    assert pulled["written"]["library_rows"] == 1 and pulled["written"]["stick_files"] is False
    assert "follow with the next PC is Main" in pulled["message"]
    assert _pdb_rows(rig.stick)["Track 0000"]["rating"] == old  # stick files not written
    assert _baseline(rig.stick)["legacy_stale"] is True
    again = rig.run("manual", "usb", ["ratings"])
    assert again["message"].startswith("Nothing to write") and not again["written"]["baseline"]

    synced = rig.run()
    assert synced["written"]["stick_files"], synced
    assert any("export.pdb" in r for r in synced["plan"]["rewrite_reasons"])
    assert _pdb_rows(rig.stick)["Track 0000"]["rating"] == (old + 2) % 6
    assert _baseline(rig.stick)["legacy_stale"] is False
    assert rig.run()["message"].startswith("Nothing to write")


def test_stick_write_failure_after_a_library_write_says_what_landed(rig, monkeypatch) -> None:
    """Smart writes the library first, then the stick. PC test 2026-12-16: the stick write
    failed (file in use) and the panel showed only that, not the 3 values the library had
    already taken (snapshot taken). The last event, the one the route returns, says both.
    """
    from app import usb_one_library

    assert rig.run()["stage"] == "complete"
    old = _pdb_rows(rig.stick)["Track 0000"]["rating"]
    _edit_stick(rig.stick, "Track 0000", rating=(old + 1) % 6)
    remove = usb_one_library._remove_stick_file
    monkeypatch.setattr(usb_one_library, "_remove_stick_file", lambda _p: False)

    failed = rig.run("smart")
    assert failed["stage"] == "error"
    assert failed["message"].startswith("1 track(s) updated in the library (snapshot taken)")
    assert "in use by another program" in failed["message"]
    monkeypatch.setattr(usb_one_library, "_remove_stick_file", remove)

    healed = rig.run("smart")  # library == stick now; the stick files catch up
    assert healed["stage"] == "complete" and healed["written"]["stick_files"], healed
    assert healed["written"]["library_rows"] == 0
    assert _pdb_rows(rig.stick)["Track 0000"]["rating"] == (old + 1) % 6
    assert rig.run("smart")["message"].startswith("Nothing to write")


def test_stick_contents_view_lets_go_of_export_library_db(tmp_path, monkeypatch) -> None:
    """The USB view lists the stick (GET /api/usb/{id}/contents) before any sync.

    PC test 2026-12-16: the playlist walk closed over the rbox handle in a reference
    cycle, so it outlived the call until the cyclic GC ran on another thread. pyo3 does
    not drop an unsendable handle there, exportLibrary.db stayed open, and the metadata
    sync clicked next failed: "exportLibrary.db on the stick is in use" (WinError 32).
    """
    db = tmp_path / "PIONEER" / "rekordbox" / "exportLibrary.db"
    db.parent.mkdir(parents=True)
    db.write_bytes(b"")
    opened: list[weakref.ref] = []

    class OneLibrary:  # rbox.OneLibrary stand-in: only refcounting may free it
        def __init__(self, path: str) -> None:
            opened.append(weakref.ref(self))

        def get_artists(self) -> list:
            return [SimpleNamespace(id=3, name="Artist")]

        def get_albums(self) -> list:
            return []

        def get_contents(self) -> list:
            return [
                SimpleNamespace(
                    id=1,
                    title="Track",
                    artist_id=3,
                    album_id=None,
                    bpmx100=12800,
                    length=200,
                    path="/Contents/Artist/Track.mp3",
                )
            ]

        def get_playlists(self) -> list:
            return [
                SimpleNamespace(id=7, name="Crate", parent_id=0, seq=1, attribute=1),
                SimpleNamespace(id=8, name="Set", parent_id=7, seq=1, attribute=0),
            ]

        def get_playlist_contents(self, playlist_id: int) -> list:
            return [SimpleNamespace(content_id=1)]

    monkeypatch.setitem(sys.modules, "rbox", SimpleNamespace(OneLibrary=OneLibrary))
    monkeypatch.setattr(
        usb_manager.UsbDetector,
        "scan",
        lambda *a, **k: [{"device_id": "d1", "drive": str(tmp_path)}],
    )
    gc.disable()
    try:
        out = usb_manager.UsbProfileManager.get_usb_contents("d1")
        handle_alive = opened[0]() is not None
    finally:
        gc.enable()
    assert out["library_one_status"] == "loaded"
    assert [t["Title"] for t in out["library_one_flat"]] == ["Track"]
    assert [(p["name"], p["parent"], p["track_keys"]) for p in out["library_one_playlists"]] == [
        ("Crate", "ROOT", []),
        ("Set", "Crate", ["1"]),
    ]
    assert not handle_alive, "exportLibrary.db handle outlived the contents call"


def test_failed_library_write_sets_the_rows_written_so_far_back(rig) -> None:
    assert rig.run()["stage"] == "complete"
    t = rig.source.tracks
    for i in range(3):
        _edit_stick(rig.stick, f"Track {i:04d}", rating=4)
    baseline = _baseline(rig.stick)
    rig.lib.fail_on = t[2]["id"]

    failed = rig.run("manual", "usb", ["ratings"])

    assert failed["stage"] == "error" and "2 row(s) set back" in failed["message"], failed
    assert [x.get("rating", 0) for x in t[:3]] == [0, 0, 0]
    assert _baseline(rig.stick) == baseline


def test_smart_newer_side_wins_and_stick_cue_edits_stay_on_the_stick(rig) -> None:
    assert rig.run("smart")["stage"] == "complete"
    t = rig.source.tracks
    rig.lib.edit(t[0]["id"], rating=4)  # PC only
    _edit_stick(rig.stick, "Track 0001", color_id=6)  # stick only
    rig.lib.edit(t[2]["id"], when=FUTURE, comment="pc says")  # both, PC newer
    _edit_stick(rig.stick, "Track 0002", dj_comment="stick says")
    rig.lib.edit(t[3]["id"], when=OLD, rating=1)  # both, stick newer
    _edit_stick(rig.stick, "Track 0003", rating=3)
    _edit_stick_cues(rig.stick, "Track 0004", _trio(rig.tmp / "donor", hot_ms=(7000, 8000)))
    cdj_hot = _digests(_stick_dat(rig.stick, "Track 0004"))["hot_cues"]
    audio = {k: v for k, v in _files(rig.stick).items() if k.startswith("Contents")}

    done = rig.run("smart")

    assert done["stage"] == "complete", done
    plan = done["plan"]
    assert plan["to_stick"] == {"ratings": 1, "tags": 1}
    assert plan["to_pc"] == {"color": 1, "ratings": 1}
    assert plan["kept_on_stick"] == {"hot_cues": 1}
    assert plan["conflicts"] == 2
    winners = {(c["title"], c["category"]): c["winner"] for c in plan["conflict_details"]}
    assert winners == {("Track 0002", "tags"): "pc", ("Track 0003", "ratings"): "stick"}
    assert (t[1]["color_id"], t[3]["rating"]) == (6, 3)
    rows = _rows(rig.stick)
    assert rows["Track 0000"]["rating"] == 4
    assert rows["Track 0001"]["color"] == 6
    assert rows["Track 0002"]["comment"] == "pc says"
    assert rows["Track 0003"]["rating"] == 3
    assert _digests(_stick_dat(rig.stick, "Track 0004"))["hot_cues"] == cdj_hot
    pdb = _pdb_rows(rig.stick)
    assert (pdb["Track 0001"]["color"], pdb["Track 0003"]["rating"]) == (6, 3)
    assert {k: v for k, v in _files(rig.stick).items() if k.startswith("Contents")} == audio

    before = _files(rig.stick)
    writes = len(rig.lib.writes)
    again = rig.run("smart")
    assert again["message"].startswith("Nothing to write"), again
    assert again["plan"]["kept_on_stick"] == {"hot_cues": 1}
    assert _files(rig.stick) == before
    assert len(rig.lib.writes) == writes


# ── route ────────────────────────────────────────────────────────────────


def _post_sync(body: dict, headers: dict) -> httpx.Response:
    from app.main import app

    async def _go() -> httpx.Response:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            return await ac.post("/api/usb/sync", json=body, headers=headers)

    return asyncio.run(_go())


@pytest.fixture
def route(tmp_path: Path, monkeypatch):
    """`/api/usb/sync` with the profile, the library and the engine's run stubbed."""
    from app import main

    seen: list = []
    events: list[dict] = [{"stage": "complete", "message": "ok", "progress": 100}]

    def sync_metadata(_engine, _profile, _libs, options=None):
        seen.append(options)
        yield from events

    monkeypatch.setattr(
        main, "_get_or_create_profile", lambda _id: {"device_id": "dev", "drive": str(tmp_path)}
    )
    monkeypatch.setattr(main, "db", SimpleNamespace(active_db=SimpleNamespace(db_path="m.db")))
    monkeypatch.setattr(main.UsbSyncEngine, "sync_metadata", sync_metadata)
    return SimpleNamespace(seen=seen, events=events)


def test_route_passes_the_panel_options_and_keeps_the_old_default(route, auth_token) -> None:
    old = _post_sync({"device_id": "dev", "sync_type": "metadata"}, auth_token)
    assert old.status_code == 200 and old.json()["status"] == "success"
    assert route.seen[-1].is_default and not route.seen[-1].dry_run

    body = {
        "device_id": "dev",
        "sync_type": "metadata",
        "metadata_mode": "smart",
        "metadata_categories": ["ratings", "play_counts"],
        "dry_run": True,
    }
    assert _post_sync(body, auth_token).status_code == 200
    assert route.seen[-1] == SyncOptions("smart", "pc", frozenset({"ratings"}), True)


def test_route_refuses_unknown_options_before_any_run(route, auth_token) -> None:
    for bad in ({"metadata_mode": "auto"}, {"metadata_categories": ["bpm"]}):
        r = _post_sync({"device_id": "dev", "sync_type": "metadata", **bad}, auth_token)
        assert r.status_code == 400, r.text
    assert route.seen == []


def test_route_answers_409_while_rekordbox_blocks_a_library_write(route, auth_token) -> None:
    msg = "Rekordbox is running. Close it before syncing stick metadata into the library."
    route.events[:] = [
        {"stage": "error", "message": msg, "progress": -1, "code": "rekordbox_running"}
    ]
    body = {"device_id": "dev", "sync_type": "metadata", "metadata_main": "usb"}
    r = _post_sync(body, auth_token)
    assert (r.status_code, r.json()["detail"]) == (409, msg)
