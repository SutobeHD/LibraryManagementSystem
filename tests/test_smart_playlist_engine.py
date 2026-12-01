"""Tests for app/smart_playlist_engine.py — the smart-playlist rule evaluator.

Pure logic, no I/O. Locks the operator/field semantics (Rekordbox-XML subset)
so a refactor can't silently change which tracks a smart playlist matches.
"""

from __future__ import annotations

import os
import sys
import time
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app import smart_playlist_engine as spe  # noqa: E402

# --- helpers ---------------------------------------------------------------


def _cond(field, op, left, right="", unit="0"):
    return {
        "Field": str(field),
        "Operator": str(op),
        "ValueLeft": left,
        "ValueRight": right,
        "ValueUnit": unit,
    }


def _crit(conditions, logical="all"):
    return {"LogicalOperator": logical, "conditions": conditions}


TRACKS = [
    {
        "id": 1,
        "Title": "Sunset Drive",
        "Artist": "Aria",
        "Genre": "House",
        "BPM": 124.0,
        "Rating": 5,
    },
    {"id": 2, "Title": "Night Run", "Artist": "Beck", "Genre": "Techno", "BPM": 140.0, "Rating": 3},
    {"id": 3, "Title": "Dawn", "Artist": "Aria", "Genre": "Ambient", "BPM": 90.0, "Rating": 1},
]


# --- numeric operators -----------------------------------------------------


def test_numeric_equals_and_range():
    eq = spe.evaluate(_crit([_cond(8, 1, "124")]), TRACKS)  # BPM == 124
    assert [t["id"] for t in eq] == [1]
    rng = spe.evaluate(_crit([_cond(8, 0, "100", "130")]), TRACKS)  # 100..130
    assert [t["id"] for t in rng] == [1]


def test_numeric_greater_and_less():
    gt = spe.evaluate(_crit([_cond(8, 3, "125")]), TRACKS)  # BPM > 125
    assert [t["id"] for t in gt] == [2]
    lt = spe.evaluate(_crit([_cond(8, 4, "100")]), TRACKS)  # BPM < 100
    assert [t["id"] for t in lt] == [3]


def test_rating_field_is_numeric():
    hi = spe.evaluate(_crit([_cond(7, 3, "2")]), TRACKS)  # Rating > 2
    assert {t["id"] for t in hi} == {1, 2}


# --- string operators ------------------------------------------------------


def test_string_contains_starts_ends_equals():
    contains = spe.evaluate(_crit([_cond(1, 5, "run")]), TRACKS)  # Title contains 'run' (ci)
    assert [t["id"] for t in contains] == [2]
    starts = spe.evaluate(_crit([_cond(1, 7, "Sun")]), TRACKS)
    assert [t["id"] for t in starts] == [1]
    ends = spe.evaluate(_crit([_cond(1, 8, "ive")]), TRACKS)
    assert [t["id"] for t in ends] == [1]
    eq = spe.evaluate(_crit([_cond(2, 1, "aria")]), TRACKS)  # case-insensitive equals
    assert {t["id"] for t in eq} == {1, 3}


def test_string_not_contains():
    out = spe.evaluate(_crit([_cond(4, 6, "house")]), TRACKS)  # Genre not contains house
    assert {t["id"] for t in out} == {2, 3}


# --- logical operators -----------------------------------------------------


def test_logical_all_vs_any():
    conds = [_cond(2, 1, "Aria"), _cond(8, 3, "100")]  # Artist=Aria AND BPM>100
    assert [t["id"] for t in spe.evaluate(_crit(conds, "all"), TRACKS)] == [1]
    # Artist=Aria OR BPM>100 → 1 (both), 2 (bpm), 3 (artist)
    assert {t["id"] for t in spe.evaluate(_crit(conds, "any"), TRACKS)} == {1, 2, 3}


# --- edge cases ------------------------------------------------------------


def test_empty_criteria_returns_all():
    assert spe.evaluate({}, TRACKS) == TRACKS
    assert spe.evaluate(_crit([]), TRACKS) == TRACKS


def test_unknown_field_matches_nothing():
    assert spe.evaluate(_crit([_cond(99, 1, "x")]), TRACKS) == []


def test_missing_track_value_is_not_a_match():
    tracks = [{"id": 9, "Title": "NoBpm"}]  # no BPM key
    assert spe.evaluate(_crit([_cond(8, 3, "1")]), tracks) == []


def test_non_numeric_value_does_not_crash():
    # bad ValueLeft for a numeric field → condition false, never raises
    assert spe.evaluate(_crit([_cond(8, 1, "not-a-number")]), TRACKS) == []


# --- relative date fields --------------------------------------------------


def test_date_newer_and_older_than_days():
    now = time.time()
    recent = time.strftime("%Y-%m-%d", time.localtime(now - 2 * 86400))
    old = time.strftime("%Y-%m-%d", time.localtime(now - 60 * 86400))
    tracks = [{"id": "r", "StockDate": recent}, {"id": "o", "StockDate": old}]
    # op 3 (>) with unit days = newer than N days ago
    newer = spe.evaluate(_crit([_cond(10, 3, "10", unit="1")]), tracks)
    assert [t["id"] for t in newer] == ["r"]
    # op 4 (<) = older than N days ago
    older = spe.evaluate(_crit([_cond(10, 4, "10", unit="1")]), tracks)
    assert [t["id"] for t in older] == ["o"]


# --- XML round-trip --------------------------------------------------------


def test_from_xml_node_parses_conditions():
    xml = (
        '<SmartList LogicalOperator="any" AutomaticUpdate="1">'
        '<CONDITION Field="8" Operator="3" ValueLeft="120" ValueRight="" ValueUnit="0"/>'
        "</SmartList>"
    )
    node = ET.fromstring(xml)
    crit = spe.from_xml_node(node)
    assert crit["LogicalOperator"] == "any"
    assert len(crit["conditions"]) == 1
    assert crit["conditions"][0]["Field"] == "8"
    # parsed criteria drives evaluate end-to-end
    assert {t["id"] for t in spe.evaluate(crit, TRACKS)} == {1, 2}


def test_from_xml_node_none_returns_empty():
    assert spe.from_xml_node(None) == {}


def test_to_xml_attrs_roundtrips_root_flags():
    attrs = spe.to_xml_attrs({"LogicalOperator": "any", "AutomaticUpdate": "0"})
    assert attrs == {"LogicalOperator": "any", "AutomaticUpdate": "0"}
    assert spe.to_xml_attrs({}) == {}


def test_missing_text_value_counts_as_empty():
    # 16 library rows carry no title: "is not X" / "does not contain X" must keep them
    tracks = [{"id": 1, "Title": None}, {"id": 2, "Title": "Unknown"}]
    assert [t["id"] for t in spe.evaluate(_crit([_cond(1, 2, "Unknown")]), tracks)] == [1]
    assert [t["id"] for t in spe.evaluate(_crit([_cond(1, 6, "nkn")]), tracks)] == [1]
    assert [t["id"] for t in spe.evaluate(_crit([_cond(1, 1, "Unknown")]), tracks)] == [2]
    assert spe.evaluate(_crit([_cond(10, 3, "10", unit="1")]), [{"id": 3}]) == []


# --- facade: smart lists made in the app (live mode keeps criteria in RAM) ----------


class _LiveStub:
    """Live backend without smart-list methods, as LiveRekordboxDB: the overlay path."""

    def __init__(self) -> None:
        self.tracks = {
            "1": {"ID": "1", "BPM": 128.0},
            "2": {"ID": "2", "BPM": 140.0},
            "3": {"ID": "3", "BPM": 141.0},
        }
        self.playlists = [
            {
                "ID": "50",
                "Name": "Fast Trance",
                "Type": "4",
                "ParentID": "ROOT",
                "smart_list": "<NODE/>",
            }
        ]

    def create_playlist(self, name, parent_id="ROOT", is_folder=False):
        node = {"ID": "77", "Name": name, "Type": "1", "ParentID": parent_id}
        self.playlists.append(node)
        return node

    def get_playlist_tracks(self, pid):
        return []  # LiveRekordboxDB: a Type-1 row without songs


def _facade(monkeypatch):
    from app.database import RekordboxDB

    facade = RekordboxDB.__new__(RekordboxDB)
    facade.mode = "live"
    facade.live_db = _LiveStub()
    monkeypatch.setattr(RekordboxDB, "_get_hide_streaming_setting", lambda self: False)
    return facade


def test_app_smart_list_track_list_shows_its_matches(monkeypatch):
    facade = _facade(monkeypatch)
    node = facade.create_smart_playlist("130+", _crit([_cond(8, 3, "130")]))

    assert [t["ID"] for t in facade.get_playlist_tracks(node["ID"])] == ["2", "3"]
    assert facade.get_playlist_tracks("50") == []  # Rekordbox list: backend's own lookup


def test_update_keeps_tree_node_and_track_list_in_step(monkeypatch):
    facade = _facade(monkeypatch)
    node = facade.create_smart_playlist("130+", _crit([_cond(8, 3, "130")]))
    new = _crit([_cond(8, 4, "130")])

    assert facade.update_smart_playlist(node["ID"], new) is True
    tree_node = next(p for p in facade.playlists if p["ID"] == node["ID"])
    assert tree_node["SmartList"] == new  # the editor opens with what was saved
    assert [t["ID"] for t in facade.get_playlist_tracks(node["ID"])] == ["1"]


def test_update_refuses_rekordbox_lists_and_unknown_ids(monkeypatch):
    facade = _facade(monkeypatch)
    assert facade.update_smart_playlist("50", _crit([_cond(8, 3, "1")])) is False
    assert facade.update_smart_playlist("404", _crit([_cond(8, 3, "1")])) is False
    assert "SmartList" not in facade.playlists[0]


def test_update_route_refused_edit_is_409_not_success(monkeypatch, auth_token):
    # the editor toasted "updated" on {"status": "error"} with HTTP 200
    import asyncio

    import httpx

    from app import main

    facade = _facade(monkeypatch)
    monkeypatch.setattr(main, "db", facade)

    async def _post(body):
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as ac:
            return await ac.post("/api/playlists/smart/update", json=body, headers=auth_token)

    refused = asyncio.run(_post({"pid": "50", "criteria": _crit([_cond(8, 3, "1")])}))
    assert refused.status_code == 409, refused.text

    node = facade.create_smart_playlist("130+", _crit([_cond(8, 3, "130")]))
    ok = asyncio.run(_post({"pid": node["ID"], "criteria": _crit([_cond(8, 3, "1")])}))
    assert ok.status_code == 200 and ok.json() == {"status": "success"}
