"""The library's hot cues, loops and memory cues in the stick's ANLZ files.

Rekordbox's share ANLZ hold empty cue lists, so the export builds them from the library
track (`app/usb_cues.py`, format: docs/reference/rbxport/export.md section 4.5).
"""

from __future__ import annotations

import gc
import os
import struct
import time
import unicodedata
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import anlz_usb_export as ux
from app import usb_cues, usb_history
from app.anlz_cue_patch import _walk_tags
from app.library_source import LiveLibrarySource, XmlLibrarySource
from tests.test_anlz_usb_export import STICK, _LiveSrc, _source_trio, _writer

HOT, MEM = (b"PCOB", 1), (b"PCOB", 0)
HOT2, MEM2 = (b"PCO2", 1), (b"PCO2", 0)
NONE = 0xFFFFFFFF


def _live(num, ms, end=-1, name="", **extra) -> dict:
    """A cue as `LiveRekordboxDB._cue_dict` gives it."""
    return {"Num": num, "InMsec": ms, "OutMsec": end, "Comment": name, **extra}


def _u32(raw: bytes, at: int) -> int:
    return struct.unpack_from(">I", raw, at)[0]


def _lists(data: bytes) -> dict:
    out = {}
    for magic, start, length in _walk_tags(data)[0]:
        if magic in ux.CUE_LIST_TAGS:
            out[ux.tag_key(data, magic, start, length)] = data[start : start + length]
    return out


def _entries(raw: bytes) -> list[bytes]:
    """The PCPT / PCP2 entries of one list, checked against its header."""
    off, out = _u32(raw, 4), []
    while off < len(raw):
        size = _u32(raw, off + 8)
        out.append(raw[off : off + size])
        off += size
    assert _u32(raw, 8) == len(raw) == off
    assert struct.unpack_from(">H", raw, 0x12 if raw[:4] == b"PCOB" else 0x10)[0] == len(out)
    return out


def _legacy(raw: bytes) -> list[tuple]:
    """(slot, kind, start, loop end) of a PCOB list."""
    return [(_u32(e, 0x0C), e[0x1C], _u32(e, 0x20), _u32(e, 0x24)) for e in _entries(raw)]


def _extended(raw: bytes) -> list[tuple]:
    """(slot, kind, start, loop end, name) of a PCO2 list."""
    return [
        (
            _u32(e, 0x0C),
            e[0x10],
            _u32(e, 0x14),
            _u32(e, 0x18),
            e[0x2C : 0x2C + _u32(e, 0x28)].decode("utf-16-be").rstrip("\0"),
        )
        for e in _entries(raw)
    ]


def _tags_of(cues: list[dict]) -> dict:
    got = usb_cues.track_cues({"id": "1", "cues": cues, "cues_failed": False})
    assert got.known
    return got.tags


# ── lists ────────────────────────────────────────────────────────────────


def test_slots_loops_and_names_land_in_the_right_lists() -> None:
    tags = _tags_of(
        [
            _live(3, 40_000, name="D"),
            _live(-1, 9_000, 13_000, "Schleife"),
            _live(0, 0, name="Größe 🎧"),
            _live(7, 80_000, 84_000),
            _live(-1, 5_000),
        ]
    )
    dat, ext = tags[".DAT"], tags[".EXT"]
    assert _legacy(dat[HOT]) == [(1, 1, 0, NONE)]
    assert _legacy(dat[MEM]) == [(0, 1, 5_000, NONE), (0, 2, 9_000, 13_000)]
    assert _legacy(ext[HOT]) == [(4, 1, 40_000, NONE), (8, 2, 80_000, 84_000)]
    assert _legacy(ext[MEM]) == []
    assert _extended(ext[HOT2]) == [
        (1, 1, 0, NONE, "Größe 🎧"),
        (4, 1, 40_000, NONE, "D"),
        (8, 2, 80_000, 84_000, ""),
    ]
    assert _extended(ext[MEM2]) == [(0, 1, 5_000, NONE, ""), (0, 2, 9_000, 13_000, "Schleife")]


def test_header_and_entry_fields_follow_the_documented_layout() -> None:
    tags = _tags_of(
        [_live(-1, 1_000), _live(-1, 2_000), _live(-1, 3_000), _live(0, 1), _live(1, 2, name="x")]
    )
    assert _u32(tags[".DAT"][MEM], 0x14) == 2  # count - 1; "none" on hot and empty lists
    assert _u32(tags[".DAT"][HOT], 0x14) == _u32(tags[".EXT"][MEM], 0x14) == NONE
    links = [struct.unpack_from(">HH", e, 0x18) for e in _entries(tags[".DAT"][MEM])]
    assert links == [(0xFFFF, 1), (0, 2), (1, 0xFFFF)]
    assert [struct.unpack_from(">HH", e, 0x18) for e in _entries(tags[".DAT"][HOT])] == [
        (0xFFFF, 0xFFFF)
    ] * 2
    assert all(len(e) == 56 for e in _entries(tags[".DAT"][MEM]))
    for entry in _entries(tags[".EXT"][HOT2]) + _entries(tags[".EXT"][MEM2]):
        assert len(entry) == 88 + _u32(entry, 0x28) and entry[0x1D] == 1


def test_only_an_active_loop_has_the_active_status() -> None:
    tags = _tags_of(
        [
            _live(0, 1_000, 2_000, ActiveLoop=1),
            _live(1, 1_000, 2_000, ActiveLoop=0),
            _live(2, 1_000, ActiveLoop=1),
        ]
    )
    assert [_u32(e, 0x10) for e in _entries(tags[".DAT"][HOT])] == [4, 0, 0]


def test_cues_without_a_pad_of_their_own_become_memory_cues() -> None:
    cues = [_live(n, 1_000 * (n + 1)) for n in range(10)]  # I and J have no pad here
    cues += [_live(0, 500_000), _live(None, 600_000)]  # a second A; no slot known
    tags = _tags_of(cues)
    assert [e[0] for e in _extended(tags[".EXT"][HOT2])] == list(range(1, 9))
    assert [e[2] for e in _extended(tags[".EXT"][MEM2])] == [9_000, 10_000, 500_000, 600_000]


def test_a_broken_cue_is_skipped_and_never_stops_the_export(caplog) -> None:
    tags = _tags_of(
        [
            _live(0, None),
            _live(1, 2**40),
            _live(2, -20),
            {"Num": 3},
            _live(4, 7_000, 3_000, "a\ud800b\0c"),  # end before start: no loop
        ]
    )
    assert [e[:4] for e in _extended(tags[".EXT"][HOT2])] == [(3, 1, 0, NONE), (5, 1, 7_000, NONE)]
    assert _extended(tags[".EXT"][HOT2])[1][4] == "a\ufffdb"
    assert caplog.text.count("cue skipped") == 3


def test_the_order_of_the_library_does_not_change_the_bytes() -> None:
    cues = [_live(2, 5), _live(-1, 9_000), _live(0, 7), _live(-1, 3_000)]
    a, b = ({"id": "1", "cues": c} for c in (cues, cues[::-1]))
    assert usb_cues.track_cues(a) == usb_cues.track_cues(b)
    assert usb_cues.track_cues(a).sig == usb_cues.track_cues(b).sig


def test_empty_lists_are_the_ones_rekordbox_writes() -> None:
    tags = usb_cues.build_cue_tags([])
    assert tags == usb_cues.EMPTY_CUE_TAGS
    assert tags[".DAT"][HOT].hex() == "50434f42000000180000001800000001" + "00000000ffffffff"
    assert tags[".EXT"][MEM2].hex() == "50434f32000000140000001400000000" + "00000000"


# ── sources ──────────────────────────────────────────────────────────────


def _live_source(cue_source="djmdCue", failed=(), **extra) -> LiveLibrarySource:
    tracks = {"1": {"Title": "a", "Cues": [_live(0, 1_000)]}, "2": {"Title": "b"}}
    state = {"cue_source": cue_source, "cue_failed_ids": frozenset(failed), **extra}
    return LiveLibrarySource(SimpleNamespace(tracks=tracks, **state))


def test_a_live_track_carries_its_cues_and_whether_they_loaded() -> None:
    src = _live_source()
    assert [len(t["cues"]) for t in src.iter_tracks()] == [1, 0]
    without = usb_cues.track_cues(src.get_track("2"))
    assert without.known and not without.tags and without.sig == ""
    dated = _live_source(cue_times={"2": 5.0})
    assert [usb_cues.track_cues(t).time for t in dated.iter_tracks()] == [None, 5.0]

    one_failed = _live_source(failed=["1"])
    assert [t["cues_failed"] for t in one_failed.iter_tracks()] == [True, False]
    for state in (None, "failed"):
        got = usb_cues.track_cues(_live_source(state).get_track("2"))
        assert not got.known and not got.tags


def test_the_failed_state_is_the_one_of_the_live_database() -> None:
    pytest.importorskip("rbox")
    from app.live_database import LiveRekordboxDB

    assert not usb_cues.track_cues(
        _live_source(LiveRekordboxDB.CUE_SOURCE_FAILED).get_track("1")
    ).known


def test_a_track_the_mirror_has_no_row_for_is_unknown_not_empty() -> None:
    pytest.importorskip("rbox")
    from app.live_database import LiveRekordboxDB

    state = LiveRekordboxDB.CUE_SOURCE_MIRROR
    for seen, want in ((frozenset(), [False, True]), (frozenset({"2"}), [False, False])):
        src = _live_source(state, cue_mirror_ids=seen)
        assert [t["cues_failed"] for t in src.iter_tracks()] == want


def test_xml_marks_give_the_same_lists_as_live_cues() -> None:
    marks = [
        {"Name": "Drop", "Type": "0", "Start": 61.0305, "Num": 0},
        {"Name": "", "Type": "4", "Start": 10.0, "End": 12.5, "Num": -1},
    ]
    track = XmlLibrarySource._normalize("5", {"Title": "x", "positionMarks": marks})
    live = {"id": "5", "cues": [_live(0, 61_030, name="Drop"), _live(-1, 10_000, 12_500)]}
    assert usb_cues.track_cues(track).tags == usb_cues.track_cues(live).tags
    # An XML track without marks says nothing: the file keeps its own lists.
    bare = usb_cues.track_cues(XmlLibrarySource._normalize("6", {"Title": "y"}))
    assert bare.known and not bare.tags and bare.sig == ""


# ── export ───────────────────────────────────────────────────────────────


def _others(data: bytes) -> list[bytes]:
    return [
        data[s : s + n]
        for magic, s, n in _walk_tags(data)[0]
        if magic not in ux.CUE_LIST_TAGS and magic != b"PPTH"
    ]


def test_the_export_replaces_the_cue_lists_and_nothing_else(tmp_path: Path) -> None:
    src = _source_trio(tmp_path / "pc")
    src_dat = src if src.suffix == ".DAT" else src / "ANLZ0000.DAT"
    plain, with_cues = tmp_path / "plain", tmp_path / "cues"
    cues = [_live(0, 1_234), _live(-1, 5_678)]
    before = {p.name: p.read_bytes() for p in src_dat.parent.iterdir()}
    ux.export_trio(src_dat, plain, STICK)
    ux.export_trio(src_dat, with_cues, STICK, cue_tags=_tags_of(cues))

    for name in ("ANLZ0000.DAT", "ANLZ0000.EXT", "ANLZ0000.2EX"):
        a, b = (plain / name).read_bytes(), (with_cues / name).read_bytes()
        assert _others(a) == _others(b)
        assert _u32(b, 8) == len(b)
    assert (plain / "ANLZ0000.2EX").read_bytes() == (with_cues / "ANLZ0000.2EX").read_bytes()
    assert _lists((with_cues / "ANLZ0000.DAT").read_bytes()) == _tags_of(cues)[".DAT"]
    assert _lists((with_cues / "ANLZ0000.EXT").read_bytes()) == _tags_of(cues)[".EXT"]
    assert {p.name: p.read_bytes() for p in src_dat.parent.iterdir()} == before


def test_tags_the_stick_keeps_win_over_the_library(tmp_path: Path) -> None:
    src = _source_trio(tmp_path / "pc")
    src_dat = src if src.suffix == ".DAT" else src / "ANLZ0000.DAT"
    writer = _writer(tmp_path)
    stick = _tags_of([_live(1, 77)])
    writer.anlz_keep = {"7": {s: {k: v for k, v in t.items() if k[1]} for s, t in stick.items()}}
    track = {"id": "7", "cues": [_live(0, 1_000), _live(-1, 2_000)]}
    rel = writer._generate_or_copy_anlz_for(track, "7", _LiveSrc(src_dat), STICK)
    got = _lists((tmp_path / "stick" / rel.lstrip("/")).read_bytes())
    assert _legacy(got[HOT]) == [(2, 1, 77, NONE)]
    assert _legacy(got[MEM]) == [(0, 1, 2_000, NONE)]


@pytest.mark.parametrize("rekordbox_share", [True, False])
def test_automatic_cues_of_our_analysis_ship_when_the_library_has_none(
    tmp_path: Path, rekordbox_share
) -> None:
    from app import usb_metadata_sync as mds
    from tests.test_usb_metadata_sync_modes import _trio

    dat = _trio(tmp_path / "pc", hot_ms=(1_000, 2_000), mem_ms=(3_000,))
    src = _LiveSrc(dat) if rekordbox_share else _LiveSrc(None, dat.parent)
    writer = _writer(tmp_path)

    def export(cues: list[dict]) -> tuple[list, list]:
        track = {"id": "7", "cues": cues, "cues_failed": False}
        rel = writer._generate_or_copy_anlz_for(track, "7", src, STICK)
        out = tmp_path / "stick" / rel.lstrip("/")
        # The metadata sync must see the same cues as the export writes.
        pc = mds.load_anlz([dat], None, usb_cues.track_cues(track))
        assert pc.digests == mds.load_anlz([out]).digests
        lists = _lists(out.with_suffix(".EXT").read_bytes())
        return [e[2] for e in _extended(lists[HOT2])], [e[2] for e in _extended(lists[MEM2])]

    assert export([]) == ([1_000, 2_000], [3_000])
    assert export([_live(3, 9_000)]) == ([9_000], [])  # the user's cues replace them


# ── whole syncs (template stick, rbox) ───────────────────────────────────


@pytest.fixture
def rig(tmp_path: Path, monkeypatch):
    """Three tracks on a stick written the way it was before the cue export."""
    pytest.importorskip("rbox")
    from tests import test_usb_metadata_sync_modes as modes

    monkeypatch.setattr("app.anlz_sidecar.anlz_cache_root", lambda: tmp_path / "anlz_cache")
    base = modes._library(tmp_path, 3)
    source = modes._LiveSource(base.tracks, base.playlists, tmp_path / "side")
    for t in source.tracks:
        modes._trio(source.get_anlz_sidecar_dir(t))
    (tmp_path / "master.db").write_bytes(b"stand-in master.db")
    stick = tmp_path / "stick"
    stick.mkdir()
    _lib, engine, profile = modes._wire(tmp_path, source, monkeypatch)

    def sync() -> dict:
        return list(engine.sync_playlists(profile, ["all"], ["library_one"]))[-1]

    def meta(mode="smart", categories=None, dry_run=False) -> dict:
        opts = modes.SyncOptions.parse(mode, "pc", categories, dry_run)
        return list(engine.sync_metadata(profile, ["library_one"], opts))[-1]

    def on_stick(track: dict) -> list[tuple]:
        dat = modes._stick_dat(stick, track["title"])
        lists = _lists(dat.with_suffix(".EXT").read_bytes())
        return [e[:4] for e in _extended(lists[HOT2]) + _extended(lists[MEM2])]

    def files() -> dict[str, str]:
        return {
            k: v[1]
            for k, v in modes._files(stick).items()
            if "USBANLZ" in k and not k.endswith(".2EX")
        }

    assert sync()["stage"] == "complete"
    yield SimpleNamespace(
        source=source,
        engine=engine,
        profile=profile,
        tracks=source.tracks,
        sync=sync,
        meta=meta,
        on_stick=on_stick,
        anlz=files,
        all_files=lambda: modes._files(stick),
        baseline=stick / "PIONEER" / modes.mds.BASELINE_NAME,
    )
    gc.collect()


def _set_cues(rig) -> None:
    for i, t in enumerate(rig.tracks):
        t.update(cues=[_live(0, 1_000 + i), _live(-1, 9_000 + i)], cues_failed=False)


WANT = [[(1, 1, 1_000 + i, NONE), (0, 1, 9_000 + i, NONE)] for i in range(3)]


@pytest.mark.parametrize("with_baseline", [True, False])
def test_an_old_stick_gets_the_cues_without_a_conflict(rig, with_baseline) -> None:
    if not with_baseline:
        rig.baseline.unlink()
    assert [rig.on_stick(t) for t in rig.tracks] == [[]] * 3
    _set_cues(rig)
    done = rig.meta()
    assert done["stage"] == "complete", done
    assert done["plan"]["conflicts"] == 0 and done["plan"]["to_stick"]["hot_cues"] == 3
    assert [rig.on_stick(t) for t in rig.tracks] == WANT

    before = rig.all_files()
    assert rig.meta()["message"].startswith("Nothing to write")
    assert rig.all_files() == before


def test_one_changed_cue_rewrites_the_files_of_one_track(rig) -> None:
    _set_cues(rig)
    assert rig.sync()["stage"] == "complete"
    assert [rig.on_stick(t) for t in rig.tracks] == WANT
    before = rig.anlz()
    rig.tracks[1]["cues"] = [_live(0, 4_321), _live(-1, 9_001)]
    assert rig.meta()["stage"] == "complete"
    after = rig.anlz()
    changed = [k for k in before if after.get(k) != before[k]]
    assert set(after) == set(before) and len(changed) == 2  # its .DAT and .EXT
    assert rig.on_stick(rig.tracks[1])[0] == (1, 1, 4_321, NONE)
    rig.tracks[1]["cues"] = []  # deleted in Rekordbox: gone on the stick too
    rig.meta()
    assert rig.on_stick(rig.tracks[1]) == [] and rig.on_stick(rig.tracks[0]) == WANT[0]


@pytest.mark.parametrize("how", ["sync", "smart"])
def test_a_failed_cue_load_clears_nothing_on_the_stick(rig, how, caplog) -> None:
    _set_cues(rig)
    rig.sync()
    before = rig.anlz()
    for t in rig.tracks:
        t.update(cues=[], cues_failed=True)
    rig.tracks[0]["genre"] = "Changed"  # something else makes the stick be written
    done = rig.sync() if how == "sync" else rig.meta(how)
    assert done["stage"] == "complete", done
    assert [rig.on_stick(t) for t in rig.tracks] == WANT
    assert rig.anlz() == before
    assert "could not be loaded" in caplog.text
    assert done["warnings"] == [usb_cues.failed_load_warning(3, 3)]


def _fail(tracks: list[dict]) -> None:
    for t in tracks:
        t.update(cues=[], cues_failed=True)


def test_a_failed_cue_load_is_told_with_its_numbers() -> None:
    start = "Cues of 3 track(s) could not be loaded from the library, "
    kept, none = "of them keep the cues they have on the stick", "had none on the stick to keep"
    assert usb_cues.failed_load_warning(3, 3) == f"{start}3 {kept}"
    assert usb_cues.failed_load_warning(3, 1) == f"{start}1 {kept}, 2 {none}"
    assert usb_cues.failed_load_warning(3, 0) == f"{start}3 {none}"


def test_a_metadata_sync_that_writes_nothing_tells_it_too(rig) -> None:
    _set_cues(rig)
    rig.sync()
    assert rig.meta()["warnings"] == []
    _fail(rig.tracks[:2])
    before = rig.all_files()
    done = rig.meta()
    assert done["message"].startswith("Nothing to write"), done
    assert rig.all_files() == before
    assert done["warnings"] == [usb_cues.failed_load_warning(2, 2)]


def test_a_track_new_on_the_stick_has_no_cues_there_to_keep(rig, tmp_path) -> None:
    root = tmp_path / "stick" / "PIONEER" / "USBANLZ"
    for part in sorted(root.rglob("ANLZ0000.*")):
        part.unlink()
    _fail(rig.tracks[:2])
    assert rig.sync()["warnings"] == [usb_cues.failed_load_warning(2, 0)]


def test_empty_cue_lists_on_the_stick_are_no_cues_to_keep(rig) -> None:
    """The usual track has none: only those with a cue there count as kept."""
    _fail(rig.tracks)
    none = [usb_cues.failed_load_warning(3, 0)]
    assert rig.meta(dry_run=True)["warnings"] == none
    done = rig.meta()
    assert done["message"].startswith("Nothing to write"), done
    assert done["warnings"] == none
    assert rig.sync()["warnings"] == none


@pytest.mark.parametrize("how", ["sync", "smart"])
def test_only_tracks_with_a_cue_on_the_stick_count_as_kept(rig, how) -> None:
    rig.tracks[0].update(cues=[_live(-1, 9_000)], cues_failed=False)
    rig.sync()
    _fail(rig.tracks)
    rig.tracks[1]["genre"] = "Changed"  # the stick is written
    one = [usb_cues.failed_load_warning(3, 1)]
    assert rig.meta(dry_run=True)["warnings"] == one
    assert (rig.sync() if how == "sync" else rig.meta())["warnings"] == one


def test_the_preview_and_the_sync_agree_when_the_anlz_files_are_gone(rig, tmp_path) -> None:
    _set_cues(rig)
    rig.sync()
    for part in sorted((tmp_path / "stick" / "PIONEER" / "USBANLZ").rglob("ANLZ0000.*")):
        part.unlink()
    _fail(rig.tracks[:2])
    none = [usb_cues.failed_load_warning(2, 0)]
    assert rig.meta(dry_run=True)["warnings"] == none
    # A sync of the ratings alone writes nothing here and has nothing to say about cues.
    ratings = rig.meta(categories=["ratings"])
    assert ratings["message"].startswith("Nothing to write"), ratings
    assert ratings["warnings"] == []
    assert rig.sync()["warnings"] == none


def test_a_ratings_sync_speaks_of_cues_only_when_it_rewrites_the_files(rig) -> None:
    _set_cues(rig)
    rig.sync()
    _fail(rig.tracks)
    assert rig.meta(categories=["ratings"])["warnings"] == []
    rig.tracks[0]["rating"] = 4
    kept = [usb_cues.failed_load_warning(3, 3)]
    assert rig.meta(categories=["ratings"], dry_run=True)["warnings"] == kept
    assert rig.meta(categories=["ratings"])["warnings"] == kept


@pytest.mark.parametrize("sync_mode", ["full", "playlists_only", "metadata_only"])
def test_sync_all_tells_it_for_each_stick(rig, monkeypatch, sync_mode) -> None:
    from app import usb_manager as um

    _set_cues(rig)
    rig.sync()
    _fail(rig.tracks)
    stick = {
        **rig.profile,
        "device_id": "CLUB",
        "label": "CLUB",
        "connected": True,
        "sync_mode": sync_mode,
        "sync_playlists": ["all"],
        "library_types": ["library_one"],
    }
    monkeypatch.setattr(um.UsbDetector, "scan", staticmethod(lambda: []))
    monkeypatch.setattr(um.UsbProfileManager, "get_profiles", staticmethod(lambda: [stick]))
    monkeypatch.setattr(um.UsbProfileManager, "resolve_connected", staticmethod(lambda _id: stick))
    monkeypatch.setattr(um, "UsbSyncEngine", lambda *_a, **_k: rig.engine)
    monkeypatch.setattr(rig.engine, "_sync_library_legacy", lambda *_a, **_k: iter(()))
    last = list(um.UsbActions.update_all("unused"))[-1]
    assert last["stage"] == "complete", last
    assert last["warnings"] == [f"CLUB: {usb_cues.failed_load_warning(3, 3)}"]


@pytest.mark.parametrize("field", ["artist", "title"])
@pytest.mark.parametrize(("mode", "how"), [("live", "sync"), ("live", "smart"), ("xml", "sync")])
def test_a_renamed_track_keeps_its_stick_cues_when_the_load_fails(rig, mode, how, field) -> None:
    """The rename moves the audio; the ANLZ on the stick still name the old path."""
    rig.source.mode = mode
    _set_cues(rig)
    assert rig.sync()["stage"] == "complete"
    assert [rig.on_stick(t) for t in rig.tracks] == WANT
    for i, t in enumerate(rig.tracks):
        t.update({field: f"Renamed {i}", "cues": [], "cues_failed": True})
    for _ in range(2):  # the second sync finds them at the new path
        done = rig.sync() if how == "sync" else rig.meta(how)
        assert done["stage"] == "complete", done
        assert [rig.on_stick(t) for t in rig.tracks] == WANT


def test_a_recorded_path_counts_only_while_it_is_this_tracks() -> None:
    old = ["/Contents/A/Song/a.mp3", "/Contents/B/Other/b.mp3", "/Contents/C/Third/c.mp3", ""]
    new = [
        "/Contents/A2/Song/a.mp3",  # artist renamed
        "/Contents/X/Thing/x.mp3",  # the id names another song now
        "/Contents/C/Third/c.mp3",
        "/Contents/D/New/d.mp3",
    ]
    assert usb_history.recorded_paths(old, new, stable_ids=True) == old
    assert usb_history.recorded_paths(old, new, stable_ids=False) == [old[0], "", old[2], ""]
    # Track 1 goes where track 0 was: the place is not track 0's any more.
    taken = [new[0], old[0], new[2], new[3]]
    assert usb_history.recorded_paths(old, taken, stable_ids=False)[0] == ""


def test_the_first_path_with_a_file_gives_the_stick_lists(rig, tmp_path) -> None:
    _set_cues(rig)
    rig.sync()
    root = tmp_path / "stick" / "PIONEER" / "USBANLZ"
    dats = sorted(root.rglob("*.DAT"))
    first, last = (usb_cues._read_ppth(dats[i]) for i in (0, -1))
    for order in ([first, last], [last, first]):
        wanted = [("x", "/Contents/none.mp3"), *(("x", path) for path in order)]
        dat = dats[0] if order[0] == first else dats[-1]
        assert usb_cues.stick_cue_tags(root, wanted)["x"][".DAT"] == _lists(dat.read_bytes())


def test_the_stick_lists_are_found_by_path_when_the_ids_are_new(rig, tmp_path) -> None:
    _set_cues(rig)
    rig.sync()
    root = tmp_path / "stick" / "PIONEER" / "USBANLZ"
    dat = next(root.rglob("*.DAT"))
    path = usb_cues._read_ppth(dat)
    found = usb_cues.stick_cue_tags(root, [("x", path.upper()), ("y", "/Contents/none.mp3")])
    assert set(found) == {"x"}
    assert found["x"][".DAT"] == _lists(dat.read_bytes())


@pytest.mark.parametrize("in_file", ["composed", "decomposed"])
def test_the_stick_lists_are_found_under_the_other_spelling_of_a_path(tmp_path, in_file) -> None:
    """Decomposed umlaut, backslashes, no leading slash: still the same file."""
    composed = "/Contents/Künstler/Übermut/Übermut.mp3"
    decomposed = unicodedata.normalize("NFD", composed).replace("/", "\\").lstrip("\\")
    path, asked = composed, decomposed
    if in_file == "decomposed":
        path, asked = asked, path
    src = _source_trio(tmp_path / "pc")
    src_dat = src if src.suffix == ".DAT" else src / "ANLZ0000.DAT"
    cues = _tags_of([_live(0, 1_234)])
    ux.export_trio(src_dat, tmp_path / "stick" / "P000" / "00000001", path, cue_tags=cues)
    found = usb_cues.stick_cue_tags(tmp_path / "stick", [("x", asked)])
    assert found["x"][".DAT"] == cues[".DAT"]


# ── cue conflicts: the library's edit time against the stick file ────────

DAY_S = 86_400.0


def _conflict(rig, tmp_path: Path, with_baseline: bool, pc_age: float, cues) -> dict:
    """Track 0: the stick's hot cue moved a day ago, the library's cues `pc_age` s ago."""
    from tests import test_usb_metadata_sync_modes as modes

    now = time.time()
    _set_cues(rig)
    assert rig.sync()["stage"] == "complete"
    stick, title = tmp_path / "stick", rig.tracks[0]["title"]
    modes._edit_stick_cues(stick, title, modes._trio(tmp_path / "donor", hot_ms=(7_000,)))
    for path in modes._stick_dat(stick, title).parent.iterdir():
        os.utime(path, (now - DAY_S, now - DAY_S))
    for path in (tmp_path / "side").glob("*/ANLZ0000.*"):  # a cue edit leaves these alone
        os.utime(path, (now - 30 * DAY_S, now - 30 * DAY_S))
    if not with_baseline:
        rig.baseline.unlink()
    rig.tracks[0].update(cues=cues, cues_time=now - pc_age)
    return rig.meta()


@pytest.mark.parametrize("with_baseline", [True, False])
def test_a_later_library_cue_edit_wins_the_conflict(rig, tmp_path, with_baseline) -> None:
    cues = [_live(0, 4_321), _live(-1, 9_000)]
    done = _conflict(rig, tmp_path, with_baseline, 60, cues)
    assert done["stage"] == "complete", done
    [conflict] = done["plan"]["conflict_details"]
    assert (conflict["category"], conflict["winner"]) == ("hot_cues", "pc")
    assert rig.on_stick(rig.tracks[0]) == [(1, 1, 4_321, NONE), WANT[0][1]]
    assert rig.meta()["message"].startswith("Nothing to write")


@pytest.mark.parametrize("with_baseline", [True, False])
def test_a_later_stick_cue_edit_stays_on_the_stick(rig, tmp_path, with_baseline) -> None:
    cues = [_live(0, 4_321), _live(-1, 9_000)]
    done = _conflict(rig, tmp_path, with_baseline, 2 * DAY_S, cues)
    [conflict] = done["plan"]["conflict_details"]
    assert (conflict["category"], conflict["winner"]) == ("hot_cues", "stick")
    assert rig.on_stick(rig.tracks[0])[0] == (1, 1, 7_000, NONE)


def test_a_later_deletion_in_the_library_wins_too(rig, tmp_path) -> None:
    _conflict(rig, tmp_path, True, 60, [])
    assert rig.on_stick(rig.tracks[0]) == []


def test_a_library_without_cue_times_wins_only_with_cues_of_its_own() -> None:
    from app import usb_metadata_sync as mds

    pc, stick = (mds.AnlzSide(Path("x"), "", mtime, {}) for mtime in (10.0, 20.0))
    some = usb_cues.track_cues(
        {"id": "1", "position_marks": [{"Start": 1.0, "Num": 0, "Type": "0", "Name": ""}]}
    )
    assert mds._cues_newer(some, pc, stick) is None  # `decide`: the library wins
    assert mds._cues_newer(usb_cues.TrackCues(), pc, stick) is False
    assert mds._cues_newer(usb_cues.TrackCues(time=30.0), pc, stick) is True


@pytest.mark.parametrize("how", ["sync", "smart"])
def test_a_track_missing_in_the_mirror_keeps_its_cues_on_the_stick(rig, how) -> None:
    from app.live_database import LiveRekordboxDB

    _set_cues(rig)
    rig.sync()
    before = rig.anlz()
    db = SimpleNamespace(tracks={}, cue_source=LiveRekordboxDB.CUE_SOURCE_MIRROR)
    for t in rig.tracks:
        got = LiveLibrarySource(db)._with_cues(str(t["id"]), {"Title": t["title"]})
        t.update({k: got[k] for k in ("cues", "cues_failed", "cues_time")})
    rig.tracks[0]["genre"] = "Changed"  # something else makes the stick be written
    done = rig.sync() if how == "sync" else rig.meta(how)
    assert done["stage"] == "complete", done
    assert [rig.on_stick(t) for t in rig.tracks] == WANT
    assert rig.anlz() == before
