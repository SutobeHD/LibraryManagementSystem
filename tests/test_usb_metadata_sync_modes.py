"""USB metadata sync modes: smart, manual PC is Main / USB is Main, category choice.

The panel promised these since PR #119 and showed them disabled. Decision table and
tag surgery are pure; the end-to-end tests run the real template stick + rbox with a
library stand-in (rows with usn / updated_at, metadata writes) under `tmp_path`.
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import hashlib
import json
import shutil
import sys
import tempfile
import weakref
import xml.etree.ElementTree as ET
from collections.abc import Callable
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
from tests.test_usb_history import _played  # noqa: E402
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
        # No baseline: a newer-looking stick is no proof, never pulled (PR #141 review).
        (
            SMART,
            "ratings",
            1,
            5,
            None,
            False,
            False,
            Decision(KEEP_STICK, True, "no_baseline", "stick"),
        ),
        (SMART, "ratings", 1, 5, None, False, True, Decision(TO_STICK, True, "no_baseline", "pc")),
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
        genres = {int(g.id): g.name or "" for g in db.get_genres()}
        return {
            c.title: {
                "rating": c.rating,
                "color": c.color_id,
                "comment": c.dj_comment or "",
                "anlz": c.analysis_data_file_path,
                "bpm": c.bpmx100,
                "genre": genres.get(int(c.genre_id or 0), ""),
                "path": c.path,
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


def _no_analysis(monkeypatch) -> None:
    from app import anlz_sidecar

    def boom(*_a, **_k):
        raise AssertionError("metadata sync must never re-analyse")

    monkeypatch.setattr(anlz_sidecar, "write_companion_anlz", boom)


def _wire(folder: Path, source: _LiveSource, monkeypatch) -> tuple[_Library, UsbSyncEngine, dict]:
    """The app on the library in `folder`: (library stand-in, engine, stick profile)."""
    _no_analysis(monkeypatch)
    lib = _Library(source, folder / "master.db")
    engine = UsbSyncEngine(str(lib.live_db_path), str(folder / "stick"))
    monkeypatch.setattr("app.library_source.from_db", lambda _db: source)
    monkeypatch.setattr("app.database.db", lib)
    monkeypatch.setattr("app.usb_manager.UsbProfileManager.save_profile", lambda p: p)
    monkeypatch.setattr("app.usb_manager.UsbProfileManager.get_settings", lambda: {})
    monkeypatch.setattr(mds, "_rekordbox_running", lambda: False)
    return lib, engine, {"device_id": "dev", "drive": str(folder / "stick")}


def _first_sync(root: Path) -> tuple[Path, Path, _LiveSource, dict]:
    """A library of 6 tracks and its stick after a normal sync, written once.

    `(master copy, folder it was written in, source, profile)`: the baseline holds hashes
    of the PC paths, so a copy is only right at the place the first sync saw. The profile
    remembers the playlists that sync sent.
    """
    folder, master = root / "rig", root / "master"
    folder.mkdir()
    base = _library(folder, 6)
    source = _LiveSource(base.tracks, base.playlists, folder / "side_per_track")
    for t in source.tracks:
        _trio(source.get_anlz_sidecar_dir(t), hot_ms=(1000,), mem_ms=(9000,))
    (folder / "master.db").write_bytes(b"stand-in master.db")
    (folder / "stick").mkdir()
    with pytest.MonkeyPatch.context() as mp:
        # Outlives the test that runs it, so not the cache folder of that one test.
        mp.setattr("app.anlz_sidecar.anlz_cache_root", lambda: root / "anlz_cache")
        _lib, engine, profile = _wire(folder, source, mp)
        events = list(engine.sync_playlists(profile, ["all"], ["library_one"]))
    assert events[-1]["stage"] == "complete", events[-1]
    folder.rename(master)
    return master, folder, source, profile


class _SyncedOnce:
    """The first sync, run once and again only when its folder could not be given back.

    A test that fails with a stick DB open keeps the folder locked on Windows; without a
    new one every later test of the file would fail too.
    """

    def __init__(self, new_root: Callable[[], Path]) -> None:
        self._new_root = new_root
        self._made: tuple[Path, Path, _LiveSource, dict] | None = None

    def get(self) -> tuple[Path, Path, _LiveSource, dict]:
        if self._made is None or self._made[1].exists():
            self._made = _first_sync(self._new_root())
        return self._made


@pytest.fixture(scope="module")
def synced_once(tmp_path_factory) -> _SyncedOnce:
    return _SyncedOnce(lambda: tmp_path_factory.mktemp("synced"))


@pytest.fixture
def rig(monkeypatch, synced_once):
    """The synced stick with its library, a fresh copy (mtimes kept) for each test.

    Each open of a stick DB derives its SQLCipher key anew (0.3-0.6 s), so the first
    sync, the same for every test, is not run again.
    """
    master, folder, first, first_profile = synced_once.get()
    shutil.copytree(master, folder)
    source = _LiveSource(
        [dict(t) for t in first.tracks],
        [{**p, "track_ids": list(p["track_ids"])} for p in first.playlists],
        first.sidecar,
    )
    stick = folder / "stick"
    lib, engine, _fresh = _wire(folder, source, monkeypatch)
    profile = dict(first_profile)

    def run(mode="manual", main="pc", categories=None, dry_run=False) -> dict:
        opts = SyncOptions.parse(mode, main, categories, dry_run)
        return list(engine.sync_metadata(profile, ["library_one"], opts))[-1]

    yield SimpleNamespace(
        source=source, lib=lib, stick=stick, engine=engine, profile=profile, run=run, tmp=folder
    )
    gc.collect()
    with contextlib.suppress(PermissionError):  # still open after a failure: see _SyncedOnce
        folder.rename(tempfile.mkdtemp(dir=folder.parent, prefix="used-") + "/rig")


def test_a_folder_left_locked_by_a_failed_test_is_replaced(tmp_path, monkeypatch) -> None:
    made: list[Path] = []

    def first_sync(root: Path):
        made.append(root)
        return root / "master", root / "rig", None, {}

    monkeypatch.setattr(f"{__name__}._first_sync", first_sync)
    roots = iter([tmp_path / "a", tmp_path / "b"])
    once = _SyncedOnce(lambda: next(roots))
    assert once.get() is once.get() and made == [tmp_path / "a"]
    (tmp_path / "a" / "rig").mkdir(parents=True)  # the rename of the teardown failed
    assert once.get()[1] == tmp_path / "b" / "rig"
    assert once.get()[1] == tmp_path / "b" / "rig" and len(made) == 2


def _baseline(stick: Path) -> dict:
    return json.loads((stick / "PIONEER" / mds.BASELINE_NAME).read_text(encoding="utf-8"))


def test_a_normal_sync_seeds_the_baseline_and_an_unchanged_stick_is_not_written(rig) -> None:
    seeded = _baseline(rig.stick)  # the rig's normal sync wrote every row from the library
    assert set(seeded["tracks"]) == {t["id"] for t in rig.source.tracks}
    assert seeded["stick_db"]["edited_at"] == 0.0 and not seeded["legacy_stale"]
    assert all(len(e["values"]) == len(mds.CATEGORIES) for e in seeded["tracks"].values())
    before = _files(rig.stick)

    first = rig.run()
    assert first["stage"] == "complete", first
    assert first["message"].startswith("Nothing to write (6 tracks)")
    assert first["written"] == {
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

    (rig.stick / "PIONEER" / mds.BASELINE_NAME).unlink()  # a stick synced before this version
    again = rig.run()
    assert again["written"]["stick_files"] and again["written"]["baseline"], again
    assert again["plan"]["rewrite_reasons"] == ["no baseline (none)"]
    assert rig.run()["message"].startswith("Nothing to write")

    list(rig.engine.sync_playlists(rig.profile, ["all"], ["library_one"]))
    reseeded = _baseline(rig.stick)
    assert reseeded["stick_db"]["edited_at"] == 0.0
    assert {k: v["values"] for k, v in reseeded["tracks"].items()} == {
        k: v["values"] for k, v in seeded["tracks"].items()
    }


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


@pytest.mark.parametrize("during", ["rewrite", "read-back"])
def test_a_swapped_stick_after_a_library_write_says_what_landed(rig, monkeypatch, during) -> None:
    """The stick goes after smart mode wrote the library: the last event says both."""
    from app.usb_manager import StickSwappedError, UsbSyncEngine
    from app.usb_metadata_sync import MetadataSync

    assert rig.run()["stage"] == "complete"
    old = _pdb_rows(rig.stick)["Track 0000"]["rating"]
    _edit_stick(rig.stick, "Track 0000", rating=(old + 1) % 6)
    baseline = _baseline(rig.stick)
    swapped = []

    def check(_self) -> None:
        if swapped:
            raise StickSwappedError("KL")

    step = "_rewrite" if during == "rewrite" else "_new_baseline"
    original = getattr(MetadataSync, step)

    def swap(self, *args, **kwargs):
        swapped.append(True)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(UsbSyncEngine, "check_stick", check)
    monkeypatch.setattr(MetadataSync, step, swap)

    failed = rig.run("smart")
    assert failed["stage"] == "error"
    assert failed["message"].startswith("1 track(s) updated in the library (snapshot taken), but")
    assert "Stick 'KL' was removed or replaced during the sync." in failed["message"]
    assert _baseline(rig.stick) == baseline or during == "rewrite"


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

    # Same failure, then USB is Main (writes no stick file): the baseline it saves must
    # still say export.pdb lags, so the next stick write rebuilds it.
    _edit_stick(rig.stick, "Track 0001", rating=5)
    monkeypatch.setattr(usb_one_library, "_remove_stick_file", lambda _p: False)
    assert rig.run("smart")["stage"] == "error"
    monkeypatch.setattr(usb_one_library, "_remove_stick_file", remove)
    usb = rig.run("manual", "usb", ["ratings"])
    assert usb["message"].startswith("Nothing to write") and _baseline(rig.stick)["legacy_stale"]
    synced = rig.run()
    assert synced["written"]["stick_files"], synced
    assert _pdb_rows(rig.stick)["Track 0001"]["rating"] == 5


# ── a stick with plays: rows the writer left as they were ─────────────────


def _content_ids(stick: Path) -> dict[str, int]:
    """title -> content row id. A play names the id, so it belongs to whoever has the row."""
    db = rbox.OneLibrary(str(_db(stick)))
    try:
        return {c.title: int(c.id) for c in db.get_contents()}
    finally:
        del db
        gc.collect()


def test_row_a_full_stick_left_behind_is_written_by_the_next_metadata_sync(
    rig, monkeypatch
) -> None:
    """A normal sync cannot copy a played track's changed file: the row stays, and the
    baseline it seeds must not say that the library's values are on the stick."""
    from app import usb_one_library

    _played(monkeypatch, {"Track 0001": 2})
    ids = _content_ids(rig.stick)
    audio = Path(rig.source.get_track("1001")["path"])
    audio.write_bytes(audio.read_bytes() + b"\x02" * 100)
    rig.lib.edit("1001", genre="House")
    copy = usb_one_library._copy_file_atomic

    def full_stick(src: Path, dst: Path) -> None:
        if Path(src) == audio:
            raise OSError(28, "No space left on device")
        copy(src, dst)

    with monkeypatch.context() as full:
        full.setattr(usb_one_library, "_copy_file_atomic", full_stick)
        assert list(rig.engine.sync_playlists(rig.profile, ["all"], ["library_one"]))[-1][
            "stage"
        ] == ("complete")
    assert rig.engine.rows_left == {"1001": "failed"}
    assert _rows(rig.stick)["Track 0001"]["genre"] == "Techno"
    assert "writer" not in _baseline(rig.stick)["tracks"]["1001"]

    synced = rig.run()
    assert synced["stage"] == "complete" and synced["written"]["stick_files"], synced
    assert _rows(rig.stick)["Track 0001"]["genre"] == "House"
    assert _content_ids(rig.stick) == ids
    assert rig.run()["message"].startswith("Nothing to write")


class _RefusesTrack:
    """Real rbox handle that cannot write the row of one track."""

    def __init__(self, db, title: str) -> None:
        self._db, self._title = db, title

    def __getattr__(self, name):
        return getattr(self._db, name)

    def update_content(self, slot):
        if slot.title == self._title:
            raise RuntimeError("Diesel error: disk I/O error")
        return self._db.update_content(slot)


def test_metadata_sync_reports_a_row_it_could_not_write(rig, monkeypatch) -> None:
    from app import usb_one_library

    _played(monkeypatch, {"Track 0001": 2})
    rig.lib.edit("1001", genre="House")
    with monkeypatch.context() as broken:
        broken.setattr(
            usb_one_library,
            "rbox",
            SimpleNamespace(OneLibrary=lambda p: _RefusesTrack(rbox.OneLibrary(p), "Track 0001")),
        )
        failed = rig.run()
    assert failed["stage"] == "error", failed
    assert "1001:row" in failed["message"] and "write failed, see log" in failed["message"]
    assert _rows(rig.stick)["Track 0001"]["genre"] == "Techno"

    assert rig.run()["stage"] == "complete"
    assert _rows(rig.stick)["Track 0001"]["genre"] == "House"


def test_metadata_sync_keeps_the_row_of_a_renamed_file(rig, monkeypatch) -> None:
    """A rename written into the file too. A metadata sync copies no audio, so the stick
    still has the old file: row and plays stay until a normal sync brings the new one."""
    _played(monkeypatch, {"Track 0001": 2})
    ids, rows = _content_ids(rig.stick), _rows(rig.stick)
    rig.lib.edit("1001", artist="Renamed")
    audio = Path(rig.source.get_track("1001")["path"])
    audio.write_bytes(audio.read_bytes() + b"\x01" * 100)

    out = rig.run()
    assert out["stage"] == "error", out
    assert "renamed or re-tagged file not copied by a metadata sync" in out["message"]
    assert out["message"].endswith("run a normal sync.")
    assert (_content_ids(rig.stick), _rows(rig.stick)) == (ids, rows)

    events = list(rig.engine.sync_playlists(rig.profile, ["all"], ["library_one"]))
    assert events[-1]["stage"] == "complete" and rig.engine.rows_left == {}
    assert _content_ids(rig.stick) == ids
    assert (rig.stick / "Contents" / "Renamed" / "Track 0001" / audio.name).is_file()
    assert rig.run()["message"].startswith("Nothing to write")


def test_metadata_sync_without_the_pc_file_writes_the_row(rig, monkeypatch) -> None:
    """One file missing on the PC must not make every metadata sync end on an error."""
    _played(monkeypatch, {"Track 0001": 2})
    ids, path = _content_ids(rig.stick), _rows(rig.stick)["Track 0001"]["path"]
    Path(rig.source.get_track("1001")["path"]).rename(rig.tmp / "elsewhere.mp3")
    rig.lib.edit("1001", genre="House")

    out = rig.run()
    assert out["stage"] == "complete" and out["written"]["stick_files"], out
    row = _rows(rig.stick)["Track 0001"]
    assert (row["genre"], row["path"]) == ("House", path)
    assert _content_ids(rig.stick) == ids
    assert rig.run()["message"].startswith("Nothing to write")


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


# ── review of PR #141 ────────────────────────────────────────────────────


def test_default_sync_follows_every_field_the_writers_emit(rig, monkeypatch) -> None:
    """PR #119 rebuilt the stick files on every default sync; the no-op skip only looked at
    the six categories and rb_local_usn. Genre / artist / album edits bump no usn
    (update_content_genre & co.), an XML library has none, and nothing looked at export.pdb.
    """
    t = rig.source.tracks
    assert rig.run()["stage"] == "complete"
    rig.source.get_track(t[0]["id"]).update(genre="House")  # no usn bump

    done = rig.run()

    assert done["written"]["stick_files"], done
    assert _rows(rig.stick)["Track 0000"]["genre"] == "House"
    assert rig.run()["message"].startswith("Nothing to write")

    rig.lib.mode = "xml"  # an XML library: no master.db row, no usn
    rig.lib.get_content_by_id = lambda _tid: None
    rig.lib.edit(t[1]["id"], bpm=150.0, genre="Electro")
    done = rig.run()
    assert done["written"]["stick_files"], done
    row = _rows(rig.stick)["Track 0001"]
    assert (row["bpm"], row["genre"]) == (15000, "Electro")

    pdb = rig.stick / "PIONEER" / "rekordbox" / "export.pdb"
    pdb.unlink()
    done = rig.run()
    assert done["written"]["stick_files"] and pdb.is_file(), done
    assert any("export.pdb" in r for r in done["plan"]["rewrite_reasons"])
    assert rig.run()["message"].startswith("Nothing to write")

    off = {"usb_write_legacy_pdb": False}  # the writer deletes a stale export.pdb then
    monkeypatch.setattr("app.usb_manager.UsbProfileManager.get_settings", lambda: off)
    done = rig.run()
    assert done["written"]["stick_files"] and not pdb.exists(), done
    assert rig.run()["message"].startswith("Nothing to write")


def test_smart_after_a_normal_or_subset_sync_never_pulls_an_old_stick_value(rig) -> None:
    """Review of PR #141. A normal sync deleted the baseline and a PC is Main subset run
    stored nothing for an unticked value that differed. Smart then had no baseline, took
    the whole exportLibrary.db mtime (the app's own rewrite, or a stick edit of another
    track) as the stick's time, and wrote the stick's old value into master.db.
    """
    t = rig.source.tracks
    rig.lib.edit(t[0]["id"], color_id="3")
    assert rig.run("manual", "pc", ["ratings"])["stage"] == "complete"

    done = rig.run("smart")

    assert done["stage"] == "complete", done
    assert rig.lib.writes == [] and t[0]["color_id"] == "3"
    assert done["plan"]["to_stick"] == {"color": 1} and done["plan"]["conflicts"] == 0
    assert _rows(rig.stick)["Track 0000"]["color"] == 3

    list(rig.engine.sync_playlists(rig.profile, ["all"], ["library_one"]))  # normal sync
    rig.lib.edit(t[1]["id"], rating=3)
    _edit_stick(rig.stick, "Track 0002", rating=2)  # later, another track, on the stick
    done = rig.run("smart")
    assert (done["plan"]["to_stick"], done["plan"]["to_pc"]) == ({"ratings": 1}, {"ratings": 1})
    assert done["plan"]["conflicts"] == 0
    assert (t[1]["rating"], t[2]["rating"]) == (3, 2)
    assert _rows(rig.stick)["Track 0001"]["rating"] == 3


def test_smart_without_a_baseline_never_pulls_into_the_library(rig) -> None:
    """A stick with no baseline (synced before this version): the stick database's time
    covers every row, so a stick written after the library row proves nothing about one
    value. Smart leaves both sides as they are and lists the conflict; a library edit made
    after the stick's last write still wins, and the app's own rewrite does not count as one.
    """
    t = rig.source.tracks
    (rig.stick / "PIONEER" / mds.BASELINE_NAME).unlink()
    rig.lib.edit(t[0]["id"], when=OLD, rating=1)
    _edit_stick(rig.stick, "Track 0000", rating=3)
    rig.lib.edit(t[1]["id"], when=FUTURE, rating=4)
    _edit_stick(rig.stick, "Track 0001", rating=2)

    done = rig.run("smart")

    assert done["stage"] == "complete", done
    assert rig.lib.writes == []
    plan = done["plan"]
    assert (plan["to_stick"], plan["to_pc"]) == ({"ratings": 1}, {})
    assert plan["kept_on_stick"] == {"ratings": 1}
    got = {(c["title"], c["winner"], c["reason"]) for c in plan["conflict_details"]}
    assert got == {("Track 0000", "stick", "no_baseline"), ("Track 0001", "pc", "no_baseline")}
    rows = _rows(rig.stick)
    assert (rows["Track 0000"]["rating"], rows["Track 0001"]["rating"]) == (3, 4)

    # The app's own rewrite is no stick edit: a library edit made after the stick's last
    # outside write wins, also after a subset run kept the stick's value.
    (rig.stick / "PIONEER" / mds.BASELINE_NAME).unlink()
    _edit_stick(rig.stick, "Track 0003", rating=2)
    rig.lib.edit(t[3]["id"], rating=4)
    assert rig.run("manual", "pc", ["color"])["written"]["stick_files"]
    assert _rows(rig.stick)["Track 0003"]["rating"] == 2  # unticked: the stick keeps it
    again = rig.run("smart")
    got = {(c["title"], c["winner"]) for c in again["plan"]["conflict_details"]}
    assert got == {("Track 0000", "stick"), ("Track 0003", "pc")}, again["plan"]
    rows = _rows(rig.stick)
    assert (rows["Track 0000"]["rating"], rows["Track 0003"]["rating"]) == (3, 4)
    assert rig.lib.writes == []


def test_bpm_travels_with_the_beat_grid(rig) -> None:
    """Panel: Beat Grids = 'Beat grid and BPM data', unticked ones keep the stick's values.
    The row BPM came from the PC every time, so a kept grid lost its BPM."""
    t = rig.source.tracks
    rig.lib.edit(t[0]["id"], bpm=140.0, rating=4)

    done = rig.run("manual", "pc", ["ratings"])

    assert done["plan"]["to_stick"] == {"ratings": 1}, done["plan"]
    row = _rows(rig.stick)["Track 0000"]
    assert (row["rating"], row["bpm"]) == (4, 12000)
    done = rig.run()
    assert done["plan"]["to_stick"] == {"beat_grids": 1}, done["plan"]
    assert _rows(rig.stick)["Track 0000"]["bpm"] == 14000

    _edit_stick(rig.stick, "Track 0004", bpmx100=13000)  # tempo edited on the stick
    rig.lib.edit(t[1]["id"], rating=5)
    done = rig.run("smart")
    assert done["plan"]["kept_on_stick"] == {"beat_grids": 1}, done["plan"]
    assert done["written"]["stick_files"] and rig.lib.writes == []
    assert _rows(rig.stick)["Track 0004"]["bpm"] == 13000
    assert rig.run("smart")["message"].startswith("Nothing to write")


def test_a_library_edit_while_the_writers_run_is_no_stick_value(rig, monkeypatch) -> None:
    """Review of PR #141, second round. The seed after a normal sync (and after the full
    rewrite) took each track's writer digest from the library as it was when the seed
    ran. The writers take their track list when they start, and a sync that copies audio
    runs for minutes: an edit made meanwhile counted as written, the next PC is Main run
    said 'Nothing to write' and exportLibrary.db / export.pdb kept the old value.
    """
    t = rig.source.tracks
    pending: list[tuple[str, str]] = []
    write_one = UsbSyncEngine._sync_library_one

    def edit_after_the_writer(self, *args, **kwargs):
        yield from write_one(self, *args, **kwargs)
        while pending:  # the UI, an artist merge or the metadata fixer, mid-sync
            tid, genre = pending.pop()
            rig.source.get_track(tid).update(genre=genre)  # a genre edit bumps no usn

    monkeypatch.setattr(UsbSyncEngine, "_sync_library_one", edit_after_the_writer)
    pending.append((t[0]["id"], "Edited During Sync"))
    events = list(rig.engine.sync_playlists(rig.profile, ["all"], ["library_one"]))
    assert events[-1]["stage"] == "complete", events[-1]
    assert _rows(rig.stick)["Track 0000"]["genre"] == "Techno"  # written before the edit

    done = rig.run()

    assert done["written"]["stick_files"], done
    assert done["plan"]["rewrite_reasons"] == [
        "1 track(s) changed in the library since the last stick write"
    ]
    assert _rows(rig.stick)["Track 0000"]["genre"] == "Edited During Sync"
    assert rig.run()["message"].startswith("Nothing to write")

    # The full rewrite (no exportLibrary.db, rekordbox.xml left) seeds the same way.
    _db(rig.stick).unlink()
    (rig.stick / "PIONEER" / "rekordbox.xml").write_text("<DJ_PLAYLISTS/>", encoding="utf-8")
    pending.append((t[1]["id"], "Also Mid-Sync"))
    rebuilt = rig.run()
    assert rebuilt["stage"] == "complete", rebuilt
    assert _rows(rig.stick)["Track 0001"]["genre"] == "Techno"
    done = rig.run()
    assert done["written"]["stick_files"], done
    assert _rows(rig.stick)["Track 0001"]["genre"] == "Also Mid-Sync"
    assert rig.run()["message"].startswith("Nothing to write")


def test_live_rekordbox_xml_takes_the_kept_bpm_in_its_own_unit(tmp_path, monkeypatch) -> None:
    """Live rekordbox.xml reads master.db itself: the kept BPM comes from the overlay and
    must print as plain BPM like every other track (rbox `bpm` = BPM x100)."""
    import types

    from tests.test_usb_lookup_batching import FakeMasterDb

    contents = [
        SimpleNamespace(
            id=str(i),
            title=f"T{i}",
            artist_id=None,
            album_id=None,
            length=300,
            bpm=12800,
            key_id="",
            rating=1,
            commnt="",
            folder_path=str(tmp_path / f"t{i}.mp3"),
            file_name_l=f"t{i}.mp3",
        )
        for i in (1, 2)
    ]
    fake = types.ModuleType("rbox")
    fake.MasterDb = lambda _path: FakeMasterDb(contents, [], [])  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "rbox", fake)
    monkeypatch.setattr(usb_manager.time, "sleep", lambda _s: None)
    usb = tmp_path / "usb"
    (usb / "PIONEER").mkdir(parents=True)
    engine = UsbSyncEngine(str(tmp_path / "master.db"), str(usb))
    engine.copy_new_audio = False
    engine.metadata_overlay = {"1": {"bpm": 130.5, "rating": 4}}

    events = list(engine._sync_library_legacy({"drive": str(usb)}, None))

    assert events[-1]["stage"] == "complete", events[-1]
    got = {
        t.get("TrackID"): (t.get("AverageBpm"), t.get("Rating"))
        for t in ET.parse(usb / "PIONEER" / "rekordbox.xml").iter("TRACK")
    }
    assert got == {"1": ("130.50", "204"), "2": ("128.00", "51")}


# ── rekordbox.xml written by an older version ────────────────────────────

BOTH = ["library_one", "library_legacy"]


class _XmlMasterDb:
    """master.db as the rekordbox.xml writer reads it: the rows of the rig's library."""

    def __init__(self, source: _LiveSource) -> None:
        self._source = source

    def get_contents(self) -> list:
        return [
            SimpleNamespace(
                id=t["id"],
                title=t["title"],
                artist_id=t["artist"],
                album_id=t["album"],
                genre_id=t["genre"],
                key_id=t["key"],
                length=t["duration_ms"] // 1000,
                bpm=round(t["bpm"] * 100),
                rating=t.get("rating") or 0,
                color_id=t.get("color_id"),
                commnt=t.get("comment") or "",
                folder_path=t["path"],
                file_name_l=Path(t["path"]).name,
            )
            for t in self._source.tracks
        ]

    def get_playlist_contents(self, pid: str) -> list:
        ids = next(p["track_ids"] for p in self._source.playlists if p["id"] == pid)
        return [c for c in self.get_contents() if c.id in ids]

    def get_playlist_by_id(self, pid: str) -> SimpleNamespace:
        return next(SimpleNamespace(**p) for p in self._source.playlists if p["id"] == pid)

    def _names(self, key: str) -> list:
        return [
            SimpleNamespace(id=n, name=n) for n in sorted({t[key] for t in self._source.tracks})
        ]

    def get_artists(self) -> list:
        return self._names("artist")

    def get_albums(self) -> list:
        return self._names("album")

    def get_genres(self) -> list:
        return self._names("genre")

    def get_keys(self) -> list:
        return self._names("key")


def _xml(stick: Path) -> dict[str, tuple[str | None, str | None, str | None]]:
    """TrackID -> (Rating, Genre, Colour) of the stick's rekordbox.xml."""
    root = ET.parse(stick / "PIONEER" / "rekordbox.xml").getroot()
    return {
        str(t.get("TrackID")): (t.get("Rating"), t.get("Genre"), t.get("Colour"))
        for t in root.iterfind("COLLECTION/TRACK")
    }


def _set_baseline(stick: Path, **fields) -> None:
    """Change the stick's baseline; None drops a field."""
    data = {**_baseline(stick), **fields}
    (stick / "PIONEER" / mds.BASELINE_NAME).write_text(
        json.dumps({k: v for k, v in data.items() if v is not None}), encoding="utf-8"
    )


@pytest.fixture
def old_stick(rig, monkeypatch):
    """The rig after a normal sync with both library types by the app before
    fix/usb-xml-values: Rating 0-5, no Genre, no Colour, no format in the baseline."""
    monkeypatch.setattr(rbox, "MasterDb", lambda _path: _XmlMasterDb(rig.source))
    monkeypatch.setattr(usb_manager.time, "sleep", lambda _s: None)
    rig.source.tracks[0].update(rating=4, color_id="5")
    rig.source.tracks[1].update(rating=1)
    last = list(rig.engine.sync_playlists(rig.profile, ["all"], BOTH))[-1]
    assert last["stage"] == "complete", last
    assert _baseline(rig.stick)["xml_format"] == mds.XML_FORMAT  # a normal sync records it
    path = rig.stick / "PIONEER" / "rekordbox.xml"
    tree = ET.parse(path)
    for t in tree.getroot().iterfind("COLLECTION/TRACK"):
        t.set("Rating", str(int(t.get("Rating", "0")) // 51))
        t.attrib.pop("Genre", None)
        t.attrib.pop("Colour", None)
    tree.write(path, encoding="utf-8", xml_declaration=True)
    legacy = {**_baseline(rig.stick)["legacy"], mds.LEGACY_XML: mds._file_sig(path)}
    _set_baseline(rig.stick, legacy=legacy, xml_format=None)
    assert _xml(rig.stick)["1000"] == ("4", None, None)

    def run(mode="manual", main="pc", types=BOTH, dry_run=False) -> dict:
        opts = SyncOptions.parse(mode, main, None, dry_run)
        return list(rig.engine.sync_metadata(rig.profile, types, opts))[-1]

    rig.sync = run
    return rig


OLD_XML = "rekordbox.xml written by an older version of this app"


@pytest.mark.parametrize("mode", ["manual", "smart"])
def test_an_old_rekordbox_xml_is_renewed_once(old_stick, mode) -> None:
    rig, t = old_stick, old_stick.source.tracks
    before = _files(rig.stick)
    preview = rig.sync(mode, dry_run=True)
    assert preview["plan"]["rewrite_reasons"] == [OLD_XML]
    assert _files(rig.stick) == before

    done = rig.sync(mode)

    assert done["stage"] == "complete", done
    assert done["plan"]["rewrite_reasons"] == [OLD_XML]
    assert done["plan"]["conflicts"] == 0 and rig.lib.writes == []
    got = _xml(rig.stick)
    assert got["1000"] == ("204", "Techno", "0x00FF00")
    assert got["1001"] == ("51", "Techno", None)
    after = _files(rig.stick)
    assert {k: v for k, v in after.items() if k.startswith("Contents")} == {
        k: v for k, v in before.items() if k.startswith("Contents")
    }

    assert rig.sync(mode)["message"].startswith("Nothing to write")
    assert _files(rig.stick) == after

    # The agreed values survived: a change on either side is still told apart.
    rig.lib.edit(t[2]["id"], rating=3)
    _edit_stick(rig.stick, "Track 0003", dj_comment="cdj note")
    done = rig.sync("smart")
    assert (done["plan"]["to_stick"], done["plan"]["to_pc"]) == ({"ratings": 1}, {"tags": 1})
    assert done["plan"]["conflicts"] == 0 and OLD_XML not in done["plan"]["rewrite_reasons"]
    assert rig.lib.writes == [(t[3]["id"], {"Comment": "cdj note"})]
    assert _rows(rig.stick)["Track 0002"]["rating"] == 3
    assert _xml(rig.stick)["1002"][0] == "153"


def test_changes_are_told_apart_in_the_run_that_renews_the_file(old_stick) -> None:
    rig, t = old_stick, old_stick.source.tracks
    rig.lib.edit(t[2]["id"], rating=3)
    _edit_stick(rig.stick, "Track 0003", dj_comment="cdj note")
    rig.lib.edit(t[4]["id"], when=FUTURE, rating=5)  # both sides: the newer one wins
    _edit_stick(rig.stick, "Track 0004", rating=2)

    done = rig.sync("smart")

    plan = done["plan"]
    assert (plan["to_stick"], plan["to_pc"]) == ({"ratings": 2}, {"tags": 1}), plan
    assert plan["conflicts"] == 1 and OLD_XML in plan["rewrite_reasons"]
    assert rig.lib.writes == [(t[3]["id"], {"Comment": "cdj note"})]
    assert {k: v[0] for k, v in _xml(rig.stick).items() if k in ("1002", "1004")} == {
        "1002": "153",
        "1004": "255",
    }
    assert rig.sync("smart")["message"].startswith("Nothing to write")


def test_runs_that_do_not_write_the_file_leave_its_format_old(old_stick) -> None:
    rig = old_stick
    before = _files(rig.stick)
    # USB is Main writes no stick file, and without the XML type there is no file to renew.
    assert rig.sync(main="usb")["message"].startswith("Nothing to write")
    assert rig.sync(types=["library_one"])["message"].startswith("Nothing to write")
    assert _files(rig.stick) == before  # not even the baseline

    rig.lib.edit("1001", rating=2)
    done = rig.sync(types=["library_one"])
    assert done["written"]["stick_files"] and OLD_XML not in done["plan"]["rewrite_reasons"]
    assert "xml_format" not in _baseline(rig.stick)
    assert _xml(rig.stick)["1001"] == ("1", None, None)

    assert OLD_XML in rig.sync()["plan"]["rewrite_reasons"]
    assert _xml(rig.stick)["1001"] == ("102", "Techno", None)
    assert rig.sync()["message"].startswith("Nothing to write")


def test_a_failed_or_cancelled_rewrite_is_tried_again(old_stick, monkeypatch) -> None:
    rig = old_stick
    old = _baseline(rig.stick)

    def refuse(_path):
        raise RuntimeError("master.db is locked")

    with monkeypatch.context() as mp:
        mp.setattr(rbox, "MasterDb", refuse)
        assert rig.sync()["stage"] == "error"
    assert _baseline(rig.stick) == old

    run = rig.engine.sync_metadata(rig.profile, BOTH, SyncOptions())
    next(e for e in run if str(e.get("message", "")).startswith("Legacy: "))
    run.close()
    assert _baseline(rig.stick) == old

    assert OLD_XML in rig.sync()["plan"]["rewrite_reasons"]
    assert _baseline(rig.stick)["xml_format"] == mds.XML_FORMAT


def test_the_format_of_a_newer_app_is_no_reason_and_stays(old_stick) -> None:
    rig, newer = old_stick, mds.XML_FORMAT + 1
    _set_baseline(rig.stick, xml_format=newer)
    before = _files(rig.stick)
    assert rig.sync()["message"].startswith("Nothing to write")
    assert _files(rig.stick) == before

    rig.lib.edit("1002", rating=3)
    done = rig.sync()
    assert done["written"]["stick_files"] and OLD_XML not in done["plan"]["rewrite_reasons"]
    assert _baseline(rig.stick)["xml_format"] == newer


def test_a_missing_file_and_a_foreign_baseline_follow_their_own_rule(old_stick) -> None:
    rig = old_stick
    (rig.stick / "PIONEER" / "rekordbox.xml").unlink()
    done = rig.sync()
    assert done["plan"]["rewrite_reasons"] == [OLD_XML, "rekordbox.xml missing on the stick"]
    assert _xml(rig.stick)["1000"] == ("204", "Techno", "0x00FF00")
    assert rig.sync()["message"].startswith("Nothing to write")

    _set_baseline(rig.stick, library="another library", xml_format=None)
    done = rig.sync()
    assert done["plan"]["rewrite_reasons"] == ["no baseline (other_library)"]
    assert _baseline(rig.stick)["xml_format"] == mds.XML_FORMAT
    assert rig.sync()["message"].startswith("Nothing to write")


def test_a_stick_with_only_rekordbox_xml_gets_the_format(old_stick) -> None:
    rig = old_stick
    _db(rig.stick).unlink()
    assert rig.sync()["stage"] == "complete"
    assert _xml(rig.stick)["1000"] == ("204", "Techno", "0x00FF00")
    assert _baseline(rig.stick)["xml_format"] == mds.XML_FORMAT
    assert rig.sync()["message"].startswith("Nothing to write")


@pytest.mark.parametrize("value", [None, "1", 1.0, True, [1]])
def test_an_unreadable_format_counts_as_old(value) -> None:
    assert mds._xml_format({"xml_format": value}) == 0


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
