"""Cue loading in `app.live_database`.

`rbox.get_cues()` reads djmdCue in one batch, so a single row with a NULL
in a non-null column fails the whole library: on the dev machine every
one of 4719 tracks loaded zero cues with only a single ERROR line to show
for it. The fallback reads Rekordbox's own per-track JSON mirror
(djmdContentCue) instead, which recovers 852 cues across 746 tracks.

Also pins the Num convention. `djmdCue.Kind` counts 0 = memory cue and
1, 2, 3, 5, 6, 7, 8, 9 = hot cues A-H (no 4: a real track with all eight hot
cues carries exactly those), while POSITION_MARK (xml_generator.py) and the
timeline (TimelineCanvas.jsx) read -1 = memory cue, 0-7 = hot cue A-H.
Passing Kind through as Num would label every memory cue "Hot Cue A"; Kind - 1
put D-G one pad late and H on a ninth pad.
"""

from __future__ import annotations

import json
import os
import sys
import threading
from datetime import datetime, timezone

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app.live_database import LiveRekordboxDB  # noqa: E402

# Exactly the rbox 0.1.7 `DjmdCue` attribute names the loader reads. The stub
# used to carry `hot_cue` / `commnt`, the loader read the same wrong names, and
# both passed together while real rows loaded as memory cues.
# test_djmd_cue_attr_names_match_rbox keeps this list honest.
DJMD_CUE_ATTRS = (
    "id",
    "content_id",
    "kind",
    "in_msec",
    "out_msec",
    "comment",
    "color",
    "color_table_index",
    "active_loop",
    "updated_at",
)


class FakeCue:
    def __init__(
        self,
        cid,
        ident="1",
        kind=0,
        in_msec=0,
        out_msec=-1,
        comment="",
        color=-1,
        color_table_index=None,
        active_loop=None,
        updated_at=None,
    ):
        self.content_id = cid
        self.id = ident
        self.kind = kind
        self.in_msec = in_msec
        self.out_msec = out_msec
        self.comment = comment
        self.color = color
        self.color_table_index = color_table_index
        self.active_loop = active_loop
        self.updated_at = updated_at


class FakeContentCueRow:
    def __init__(self, content_id, entries, raw=None, updated_at=None):
        self.id = f"row-{content_id}"
        self.content_id = content_id
        self.cues = raw if raw is not None else json.dumps(entries)
        self.updated_at = updated_at


class FakeDb:
    def __init__(self, cues=None, content_cues=None, cues_raises=False):
        self._cues = cues or []
        self._content_cues = content_cues or []
        self._cues_raises = cues_raises

    def get_cues(self):
        if self._cues_raises:
            raise RuntimeError("Diesel error: Unexpected null for non-null column")
        return list(self._cues)

    def get_content_cues(self):
        return list(self._content_cues)


def _db(fake, track_ids=("100", "200")):
    """A LiveRekordboxDB with just the state the cue loader touches.

    `.db` is a thread-local property, so the stub goes into the connection
    slot it reads rather than onto the instance.
    """
    inst = LiveRekordboxDB.__new__(LiveRekordboxDB)
    inst._local = threading.local()
    inst._local.conn = fake
    inst.tracks = {tid: {"ID": tid} for tid in track_ids}
    return inst


def _entry(content_id="100", ident="1", kind=1, in_msec=1000, out_msec=-1, comment=""):
    return {
        "ID": ident,
        "ContentID": content_id,
        "Kind": kind,
        "InMsec": in_msec,
        "OutMsec": out_msec,
        "Comment": comment,
    }


def test_uses_djmd_cue_when_it_is_readable():
    inst = _db(FakeDb(cues=[FakeCue("100", ident="7", kind=1, in_msec=500)]))
    inst._load_cues()

    assert [c["ID"] for c in inst.tracks["100"]["Cues"]] == ["7"]
    assert inst.tracks["100"]["Cues"][0]["InMsec"] == 500


def test_djmd_hot_cue_keeps_its_slot_name_and_colour():
    """A djmdCue hot cue must not degrade to a nameless memory cue."""
    inst = _db(
        FakeDb(
            cues=[
                FakeCue(
                    "100",
                    ident="7",
                    kind=3,
                    in_msec=1500,
                    comment="Drop",
                    color=2,
                    color_table_index=22,
                    active_loop=0,
                ),
                FakeCue("100", ident="8", kind=0, in_msec=250, comment="mem"),
            ]
        )
    )
    inst._load_cues()

    hot, mem = inst.tracks["100"]["Cues"]
    assert (hot["Kind"], hot["Num"], hot["Comment"]) == (3, 2, "Drop")
    assert (hot["Color"], hot["ColorTableIndex"], hot["ActiveLoop"]) == (2, 22, 0)
    assert (mem["Kind"], mem["Num"], mem["Comment"]) == (0, -1, "mem")
    assert mem["ColorTableIndex"] is None


def test_djmd_cue_attr_names_match_rbox():
    """Every attribute the loader reads exists on the real rbox class.

    `DjmdCue` has no `__getattr__`, so a misspelt name never raises — it just
    returns the getattr default. A stub cannot catch that; the real class can.
    """
    rbox_mod = pytest.importorskip("rbox")
    real = set(dir(rbox_mod._rbox.DjmdCue))
    assert set(DJMD_CUE_ATTRS) <= real, sorted(set(DJMD_CUE_ATTRS) - real)
    assert set(vars(FakeCue("1"))) == set(DJMD_CUE_ATTRS)


def test_mirror_carries_colour_fields_and_tolerates_their_absence():
    entry = _entry(kind=2) | {"Color": 5, "ColorTableIndex": 9, "ActiveLoop": 1}
    inst = _db(FakeDb(cues_raises=True, content_cues=[FakeContentCueRow("100", [entry, _entry()])]))
    inst._load_cues()

    full, bare = inst.tracks["100"]["Cues"]
    assert (full["Color"], full["ColorTableIndex"], full["ActiveLoop"]) == (5, 9, 1)
    assert (bare["Color"], bare["ColorTableIndex"], bare["ActiveLoop"]) == (None, None, None)


def test_falls_back_to_the_mirror_when_djmd_cue_raises():
    """The real-world case: one bad row kills the whole batch read."""
    inst = _db(
        FakeDb(
            cues_raises=True,
            content_cues=[FakeContentCueRow("100", [_entry(), _entry(ident="2", kind=0)])],
        )
    )
    inst._load_cues()

    assert len(inst.tracks["100"]["Cues"]) == 2


def test_fallback_warns_that_it_may_under_report(caplog):
    inst = _db(FakeDb(cues_raises=True, content_cues=[FakeContentCueRow("100", [_entry()])]))
    with caplog.at_level("WARNING"):
        inst._load_cues()

    assert any("djmdCue unreadable" in r.message for r in caplog.records)


@pytest.mark.parametrize(
    ("kind", "expected_num"),
    [(0, -1), (1, 0), (2, 1), (3, 2), (5, 3), (6, 4), (8, 6), (9, 7), (4, -1), (10, -1)],
)
def test_kind_maps_to_the_position_mark_num_convention(kind, expected_num):
    """Kind 0 is a memory cue (-1); Kinds 1-3, 5-9 are A-H; any other Kind stays a memory cue."""
    inst = _db(
        FakeDb(cues_raises=True, content_cues=[FakeContentCueRow("100", [_entry(kind=kind)])])
    )
    inst._load_cues()

    cue = inst.tracks["100"]["Cues"][0]
    assert cue["Num"] == expected_num
    assert cue["Kind"] == kind, "raw Rekordbox value stays available"


def test_out_point_marks_a_loop():
    inst = _db(
        FakeDb(
            cues_raises=True,
            content_cues=[
                FakeContentCueRow("100", [_entry(out_msec=5000), _entry(ident="2", out_msec=-1)])
            ],
        )
    )
    inst._load_cues()

    types = [c["Type"] for c in inst.tracks["100"]["Cues"]]
    assert types == [4, 0], "OutMsec > 0 is a loop (Type 4), otherwise a marker (Type 0)"


def test_cues_land_on_their_own_track():
    inst = _db(
        FakeDb(
            cues_raises=True,
            content_cues=[
                FakeContentCueRow("100", [_entry(content_id="100")]),
                FakeContentCueRow("200", [_entry(content_id="200"), _entry(content_id="200")]),
            ],
        )
    )
    inst._load_cues()

    assert len(inst.tracks["100"]["Cues"]) == 1
    assert len(inst.tracks["200"]["Cues"]) == 2


def test_cue_for_an_unknown_track_is_ignored():
    inst = _db(FakeDb(cues_raises=True, content_cues=[FakeContentCueRow("999", [_entry("999")])]))
    inst._load_cues()

    assert all("Cues" not in t for t in inst.tracks.values())


def test_unparsable_mirror_row_does_not_abort_the_rest():
    inst = _db(
        FakeDb(
            cues_raises=True,
            content_cues=[
                FakeContentCueRow("100", None, raw="{not json"),
                FakeContentCueRow("200", [_entry(content_id="200")]),
            ],
        )
    )
    inst._load_cues()

    assert "Cues" not in inst.tracks["100"]
    assert len(inst.tracks["200"]["Cues"]) == 1


def test_both_sources_failing_is_logged_not_raised(caplog):
    class Broken(FakeDb):
        def get_content_cues(self):
            raise RuntimeError("mirror gone too")

    inst = _db(Broken(cues_raises=True))
    with caplog.at_level("ERROR"):
        inst._load_cues()  # must not raise

    assert any("both sources" in r.message for r in caplog.records)


DAY = [datetime(2026, 1, d, tzinfo=timezone.utc) for d in range(1, 5)]


def test_the_mirror_says_which_tracks_it_has_a_row_for():
    """No row is not "no cues"; an empty list is (Rekordbox writes one after a deletion)."""
    rows = [
        FakeContentCueRow("100", []),
        FakeContentCueRow("200", None, raw="{not json"),
        FakeContentCueRow("300", None, raw=""),
    ]
    inst = _db(FakeDb(cues_raises=True, content_cues=rows), ("100", "200", "300", "400"))
    inst._load_cues()
    assert (inst.cue_mirror_ids, inst.cue_failed_ids) == ({"100"}, {"200"})


def test_the_newest_cue_edit_of_a_track_is_kept():
    iso = [d.isoformat() for d in DAY]
    entries = [_entry() | {"updated_at": iso[2]}, _entry(ident="2") | {"updated_at": "broken"}]
    mirror = [
        FakeContentCueRow("100", entries, updated_at=DAY[1]),
        FakeContentCueRow("200", [], updated_at=DAY[3]),  # its last cue was deleted
    ]
    inst = _db(FakeDb(cues_raises=True, content_cues=mirror), ("100", "200", "300"))
    inst._load_cues()
    assert inst.cue_times == {"100": DAY[2].timestamp(), "200": DAY[3].timestamp()}

    cues = [FakeCue("100", updated_at=DAY[0].replace(tzinfo=None)), FakeCue("300")]
    inst = _db(FakeDb(cues=cues, content_cues=mirror[1:]), ("100", "200", "300"))
    inst._load_cues()
    assert inst.cue_source == inst.CUE_SOURCE_DJMD
    assert inst.cue_times == {"100": DAY[0].timestamp(), "200": DAY[3].timestamp()}
