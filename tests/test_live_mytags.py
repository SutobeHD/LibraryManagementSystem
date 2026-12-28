"""Live MyTag writes: report failure, keep the cache equal to master.db, hold db_lock.

rbox 0.1.7's MasterDb reads MyTags but has no writer. ``POST /api/track/{tid}/mytags``
still answered 200 "success" (with an ``errors`` list), and a failed removal dropped
the tag from the cache: the track view no longer matched master.db. Loading also
listed a tag twice on 1094 tracks of a 5041-track library, where master.db links
the same (tag, track) pair twice. No master.db here: the rbox handle is a stub.
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app import main
from app.database import RekordboxXMLDB, _db_write_lock
from app.live_database import LiveRekordboxDB


class _ReadOnlyRbox:
    """rbox 0.1.7 as measured: MyTag reads only."""

    def __init__(self) -> None:
        self.tags = [SimpleNamespace(id="10", name="Raw"), SimpleNamespace(id="11", name="Acid")]
        self.links = {"10": ["1", "1", "2"], "11": ["1"]}  # track 1 linked to Raw twice

    def get_my_tags(self) -> list[Any]:
        return self.tags

    def get_my_tag_contents(self, tag_id: str) -> list[Any]:
        return [SimpleNamespace(id=c) for c in self.links.get(tag_id, [])]


class _WritingRbox(_ReadOnlyRbox):
    """A future rbox with a MyTag writer; records whether db_lock was held."""

    def __init__(self, fail_remove: bool = False) -> None:
        super().__init__()
        self.fail_remove = fail_remove
        self.calls: list[tuple[str, str, str]] = []
        self.lock_free_elsewhere: list[bool] = []

    def _lock_free_for_another_thread(self) -> bool:
        seen: list[bool] = []

        def probe() -> None:
            got = _db_write_lock.acquire(blocking=False)
            if got:
                _db_write_lock.release()
            seen.append(got)

        t = threading.Thread(target=probe)
        t.start()
        t.join()
        return seen[0]

    def add_to_my_tag(self, tag_id: str, content_id: str) -> None:
        self.lock_free_elsewhere.append(self._lock_free_for_another_thread())
        self.calls.append(("add", tag_id, content_id))

    def remove_from_my_tag(self, tag_id: str, content_id: str) -> None:
        if self.fail_remove:
            raise RuntimeError("row locked")
        self.calls.append(("remove", tag_id, content_id))


class _StubLive(LiveRekordboxDB):
    """The rbox handle is per thread; routes run in a worker thread, so pin one stub."""

    def __init__(self, rbox_stub: Any) -> None:
        super().__init__("nowhere/master.db")
        self._stub = rbox_stub

    @property
    def db(self) -> Any:
        return self._stub


def _live(rbox_stub: Any) -> LiveRekordboxDB:
    live = _StubLive(rbox_stub)
    live._load_mytags()
    live.tracks = {
        "1": {"ID": "1", "TagIDs": live.track_to_tag_ids["1"], "MyTag": ""},
        "2": {"ID": "2", "TagIDs": live.track_to_tag_ids["2"], "MyTag": ""},
    }
    return live


def test_load_lists_each_tag_once_per_track() -> None:
    live = _live(_ReadOnlyRbox())
    assert live.track_to_tag_ids["1"] == ["10", "11"]
    assert live.track_to_tags["1"] == ["Raw", "Acid"]


def test_failed_writes_raise_and_leave_the_cache_alone() -> None:
    live = _live(_ReadOnlyRbox())

    with pytest.raises(RuntimeError, match="2 MyTag change"):
        live.set_track_mytags("1", ["11", "99"])  # remove 10, add 99: neither can be written

    assert live.get_track_mytags("1") == [{"id": "10", "name": "Raw"}, {"id": "11", "name": "Acid"}]
    with pytest.raises(RuntimeError, match="cannot write MyTags"):
        live.create_mytag("Ümläut 🎧")
    with pytest.raises(RuntimeError, match="cannot write MyTags"):
        live.delete_mytag("10")
    assert [(t["id"], t["name"]) for t in live.list_mytags()] == [("10", "Raw"), ("11", "Acid")]


def test_written_changes_update_every_cached_view_under_db_lock() -> None:
    rb = _WritingRbox()
    live = _live(rb)
    live.tag_id_to_name["12"] = "Dark"

    out = live.set_track_mytags("1", ["11", "12"])

    assert out == {"added": ["12"], "removed": ["10"], "errors": []}
    assert rb.calls == [("add", "12", "1"), ("remove", "10", "1")]
    assert rb.lock_free_elsewhere == [False]  # db_lock held during the write
    assert live.tracks["1"]["TagIDs"] == ["11", "12"]  # smart lists read this
    assert live.tracks["1"]["MyTag"] == "Acid, Dark"


def test_partial_failure_keeps_what_was_written() -> None:
    live = _live(_WritingRbox(fail_remove=True))
    live.tag_id_to_name["12"] = "Dark"

    with pytest.raises(
        RuntimeError, match=r"1 MyTag change\(s\) not written \(1 added, 0 removed\)"
    ):
        live.set_track_mytags("1", ["11", "12"])

    assert live.track_to_tag_ids["1"] == ["10", "11", "12"]  # 10 still in master.db


def _call(method: str, url: str, headers: dict[str, str], body: Any = None) -> httpx.Response:
    async def _go() -> httpx.Response:
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as ac:
            return await ac.request(method, url, json=body, headers=headers)

    return asyncio.run(_go())


def test_route_reports_a_failed_write(
    monkeypatch: pytest.MonkeyPatch, auth_token: dict[str, str]
) -> None:
    live = _live(_ReadOnlyRbox())
    monkeypatch.setattr(main, "db", SimpleNamespace(mode="xml", active_db=live))

    r = _call("POST", "/api/track/1/mytags", auth_token, {"tag_ids": ["11"]})

    assert r.status_code == 500, r.text
    assert "not written" in r.json()["detail"]
    assert live.track_to_tag_ids["1"] == ["10", "11"]


class _GroupedRbox(_WritingRbox):
    """Rows as rbox 0.1.7 returns them: groups (attribute 1) and tags share one table."""

    def __init__(self) -> None:
        super().__init__()

        def tag(tid: str, name: str, attribute: int, parent: str) -> SimpleNamespace:
            return SimpleNamespace(id=tid, name=name, attribute=attribute, parent_id=parent)

        self.tags = [
            tag("20", "Acid", 0, "2"),  # listed before its group
            tag("1", "SubGenre", 1, "root"),
            tag("10", "Raw", 0, "1"),
            tag("11", "Acid", 0, "1"),
            tag("2", "Components", 1, "root"),
            tag("30", "Loose", 0, "gone"),
        ]
        self.links["20"] = ["2"]


def test_list_leaves_groups_out_and_names_the_group_of_each_tag() -> None:
    live = _live(_GroupedRbox())

    assert live.list_mytags() == [
        {"id": "20", "name": "Acid", "group": "Components"},
        {"id": "10", "name": "Raw", "group": "SubGenre"},
        {"id": "11", "name": "Acid", "group": "SubGenre"},
        {"id": "30", "name": "Loose", "group": None},
    ]
    assert live.get_track_mytags("2") == [{"id": "20", "name": "Acid"}, {"id": "10", "name": "Raw"}]


def test_format_swap_picker_counts_tags_without_groups(monkeypatch: pytest.MonkeyPatch) -> None:
    live = _live(_GroupedRbox())
    monkeypatch.setattr(main, "db", SimpleNamespace(mode="live", active_db=live))

    counts = {t["tag_id"]: t["count"] for t in main.format_swap_picker_mytags()}

    assert counts == {20: 1, 10: 2, 11: 1, 30: 0}


def test_a_group_cannot_be_assigned(
    monkeypatch: pytest.MonkeyPatch, auth_token: dict[str, str]
) -> None:
    rb = _GroupedRbox()
    live = _live(rb)
    monkeypatch.setattr(main, "db", SimpleNamespace(mode="xml", active_db=live))

    r = _call("POST", "/api/track/1/mytags", auth_token, {"tag_ids": ["10", "20", "1"]})

    assert r.status_code == 400, r.text
    assert "SubGenre is a MyTag group" in r.json()["detail"]
    assert rb.calls == []  # not even the valid tag of the same request
    assert live.track_to_tag_ids["1"] == ["10", "11"]


def test_xml_library_refuses_mytag_writes_and_reads_empty(
    monkeypatch: pytest.MonkeyPatch, auth_token: dict[str, str]
) -> None:
    """The Rekordbox XML has no field for MyTags: they were gone after a restart."""
    xml = RekordboxXMLDB()
    xml.tracks = {"1": {"id": "1"}}
    monkeypatch.setattr(main, "db", SimpleNamespace(mode="xml", active_db=xml))

    for method, url, body in (
        ("POST", "/api/mytags", {"name": "Peak"}),
        ("POST", "/api/track/1/mytags", {"tag_ids": ["7"]}),
        ("DELETE", "/api/mytags/7", None),
    ):
        r = _call(method, url, auth_token, body)
        assert r.status_code == 409, (url, r.text)
        assert r.json()["detail"] == "MyTags can only be saved in Rekordbox live mode."
    assert not xml.pending_save  # nothing for /api/library/sync to call saved

    for url in ("/api/mytags", "/api/track/1/mytags", "/api/library/format-swap/mytags"):
        r = _call("GET", url, auth_token)
        assert (r.status_code, r.json()) == (200, []), url

    # The format swap shares the guard; it reads rbox rows, which an XML library lacks (was a 500).
    r = _call(
        "POST",
        "/api/library/format-swap/rollback",
        auth_token,
        {"manifest_filename": "none.json"},
    )
    assert (r.status_code, r.json()["detail"]) == (409, "This only works in Rekordbox live mode.")
