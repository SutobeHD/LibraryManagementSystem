"""Sync All writes the playlists ticked for each stick, never the whole library.

Every profile carries the default `sync_mode: "full"`, which nobody can choose in the app:
Sync All took it for "the whole library" on every stick, "Sync Now" writes the ticked
playlists. An empty choice means "no filter" further down, so it must be refused before
anything is written. Real writers and template; sticks are folders under `tmp_path`, no
drive of this PC is probed.
"""

from __future__ import annotations

import asyncio
import gc
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app import library_source, main, usb_manager
from app.usb_manager import UsbDetector, UsbProfileManager, UsbSyncEngine

rbox = pytest.importorskip("rbox")

from tests.test_onelibrary_track_limit import _library, no_analysis  # noqa: E402

pytestmark = pytest.mark.usefixtures("no_analysis")

NONE = "no playlists selected"
GONE = "the selected playlists hold no tracks any more"
#: Playlist id -> which of the six tracks it holds.
LISTS = {"1": [0, 1], "2": [2, 3, 4], "3": [], "4": [5]}
WHOLE = {f"Track {i:04d}" for i in range(6)}


def _titles(*lists: str) -> set[str]:
    return {f"Track {i:04d}" for pid in lists for i in LISTS[pid]}


@pytest.fixture
def source(tmp_path: Path, monkeypatch):
    lib = _library(tmp_path, 6)
    ids = [t["id"] for t in lib.tracks]
    lib.playlists = [
        {
            "id": pid,
            "name": f"List {pid}",
            "parent_id": "ROOT",
            # 4 = intelligent: only the source the writer uses knows its tracks.
            "type": "4" if pid == "4" else "1",
            "track_ids": [ids[i] for i in rows],
        }
        for pid, rows in LISTS.items()
    ]
    monkeypatch.setattr(library_source, "from_db", lambda _db: lib)
    return lib


@pytest.fixture
def scan(tmp_path: Path, monkeypatch, source) -> list[dict]:
    """The connected devices; no drive of this PC is probed."""
    devices: list[dict] = []
    monkeypatch.setattr(usb_manager, "PROFILES_FILE", tmp_path / "usb_profiles.json")
    monkeypatch.setattr(UsbDetector, "_get_removable_drives", staticmethod(lambda: []))
    monkeypatch.setattr(UsbDetector, "_scan_uncached", classmethod(lambda cls: list(devices)))
    monkeypatch.setattr(UsbDetector, "_scan_cache", None)
    library = SimpleNamespace(db_path=str(tmp_path / "library.xml"))
    monkeypatch.setattr(type(main.db), "active_db", library)
    return devices


@pytest.fixture
def plug(scan: list[dict], tmp_path: Path):
    def _plug(label: str, ticks: list | None = None, **profile: object) -> Path:
        root = tmp_path / label.lower()
        root.mkdir()
        (root / "own.txt").write_text("the user's file", encoding="utf-8")
        dev = {"device_id": label, "drive": str(root), "label": label, "filesystem": "exFAT"}
        scan.append(dev)
        UsbProfileManager.save_profile({**dev, "sync_playlists": ticks or [], **profile})
        return root

    return _plug


@pytest.fixture
def post(auth_token):
    def _post(url: str, body: dict | None = None) -> dict:
        async def _go() -> httpx.Response:
            transport = httpx.ASGITransport(app=main.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
                return await ac.post(url, json=body, headers=auth_token)

        r = asyncio.run(_go())
        assert r.status_code == 200, r.text
        gc.collect()  # rbox keeps the stick's database open until then
        return r.json()

    return _post


def _tree(root: Path) -> dict[str, bytes | None]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes() if p.is_file() else None
        for p in root.rglob("*")
    }


def _on_stick(root: Path) -> set[str]:
    """Titles in exportLibrary.db; rekordbox.xml and the audio files must agree."""
    db = rbox.OneLibrary(str(root / "PIONEER" / "rekordbox" / "exportLibrary.db"))
    try:
        titles = {c.title for c in db.get_contents()}
    finally:
        del db
        gc.collect()
    titles = {t for t in titles if t and not t.startswith("__placeholder_")}
    xml = ET.parse(root / "PIONEER" / "rekordbox.xml").getroot()
    assert {t.get("Name") for t in xml.iter("TRACK") if t.get("Name")} == titles
    assert len(list((root / "Contents").rglob("*.mp3"))) == len(titles)
    return titles


def _last_sync(label: str) -> str | None:
    profile = UsbProfileManager.get_profile(label)
    assert profile is not None
    return profile["last_sync"]


# --- Sync All ----------------------------------------------------------------


def test_each_stick_gets_only_its_ticked_playlists(plug, post) -> None:
    a = plug("A", ["1"])
    b = plug("B", ["2", "4"], sync_mode="playlists_only")

    out = post("/api/usb/sync/all")

    assert out["status"] == "success"
    assert out["result"]["message"] == "All 2 devices synced"
    assert out["result"]["warnings"] == []
    assert _on_stick(a) == _titles("1")
    assert _on_stick(b) == _titles("2", "4")
    assert _last_sync("A") and _last_sync("B")


@pytest.mark.parametrize("ticks, reason", [([], NONE), (["3"], GONE), (["98", "99"], GONE)])
@pytest.mark.parametrize("mode", ["full", "playlists_only"])
def test_a_stick_without_a_playlist_to_sync_is_left_alone(mode, ticks, reason, plug, post) -> None:
    a, b = plug("A", ["1"]), plug("B", ticks, sync_mode=mode)
    before = _tree(b)

    out = post("/api/usb/sync/all")

    assert out["status"] == "success"
    assert out["result"]["message"] == "1 of 2 devices synced"
    assert out["result"]["warnings"] == [f"B: {reason}"]
    own = [e for e in out["events"] if e.get("device") == "B" and e.get("warnings")]
    assert [(e["stage"], e["warnings"]) for e in own] == [("skipped", [reason])]
    assert _on_stick(a) == _titles("1")
    assert _tree(b) == before
    assert _last_sync("B") is None


def test_synced_left_out_and_failed_are_told_apart(plug, post) -> None:
    a, b, c = plug("A", ["1"]), plug("B"), plug("C", ["2"])
    (c / ".rbep_sync_lock").touch()

    out = post("/api/usb/sync/all")

    assert out["status"] == "error"
    assert out["result"]["message"].startswith("1 of 3 devices failed: C: Sync is currently locked")
    assert len(out["result"]["errors"]) == 1
    assert out["result"]["warnings"] == [f"B: {NONE}"]
    assert _on_stick(a) == _titles("1")
    assert not (b / "PIONEER").exists()
    assert _last_sync("A") and not _last_sync("B") and not _last_sync("C")


def test_nothing_to_sync_on_any_stick_is_no_success(plug, post) -> None:
    sticks = [plug("A"), plug("B", ["99"])]
    before = [_tree(s) for s in sticks]

    out = post("/api/usb/sync/all")

    assert out["status"] == "error"
    assert out["result"]["stage"] == "error"
    assert out["result"]["message"] == f"Nothing was synced — A: {NONE}; B: {GONE}"
    assert out["result"]["warnings"] == []  # the page appends them to the message
    assert [_tree(s) for s in sticks] == before


def test_ticks_saved_twice_as_a_number_or_deleted(plug, post) -> None:
    a = plug("A", [1, "1", "99"])

    assert post("/api/usb/sync/all")["status"] == "success"

    assert _on_stick(a) == _titles("1")


def test_metadata_only_runs_without_ticks(plug, post) -> None:
    a = plug("A", sync_mode="metadata_only")
    body = {"device_id": "A", "sync_type": "collection"}
    assert post("/api/usb/sync", body)["status"] == "success"
    (a / "PIONEER" / "rekordbox.xml").unlink()

    out = post("/api/usb/sync/all")

    assert out["status"] == "success", out["result"]
    assert out["result"]["warnings"] == []
    assert _on_stick(a) == WHOLE


# --- one stick ---------------------------------------------------------------


@pytest.mark.parametrize("ids, reason", [([], NONE), (None, NONE), (["3", "99"], GONE)])
def test_the_route_refuses_a_choice_without_tracks(ids, reason, plug, post) -> None:
    a = plug("A", ["1"])
    before, profile = _tree(a), UsbProfileManager.get_profile("A")

    out = post("/api/usb/sync", {"device_id": "A", "sync_type": "playlists", "playlist_ids": ids})

    assert out["status"] == "error"
    assert out["result"]["message"] == reason[0].upper() + reason[1:]
    assert _tree(a) == before
    assert UsbProfileManager.get_profile("A") == profile


def test_a_playlist_whose_tracks_left_the_library_holds_none(source, plug, post) -> None:
    source.playlists[2]["track_ids"] = ["4711"]
    a = plug("A", ["3"])
    before = _tree(a)

    out = post("/api/usb/sync", {"device_id": "A", "sync_type": "playlists", "playlist_ids": ["3"]})

    assert out["result"]["message"] == GONE[0].upper() + GONE[1:]
    assert _tree(a) == before


def test_sync_type_collection_still_writes_everything(plug, post) -> None:
    a = plug("A", ["1"])

    assert post("/api/usb/sync", {"device_id": "A", "sync_type": "collection"})["status"] == (
        "success"
    )

    assert _on_stick(a) == WHOLE
    assert _last_sync("A")
    assert UsbProfileManager.get_profile("A")["sync_playlists"] == ["1"]


def test_the_choice_of_the_route_is_kept_after_a_clean_sync(plug, post) -> None:
    a = plug("A", ["1"])

    post("/api/usb/sync", {"device_id": "A", "sync_type": "playlists", "playlist_ids": ["2"]})

    assert _on_stick(a) == _titles("2")
    assert UsbProfileManager.get_profile("A")["sync_playlists"] == ["2"]


# --- last_sync ---------------------------------------------------------------


def _run(scope: str, root: Path):
    engine = UsbSyncEngine(str(root.parent / "library.xml"), str(root), "exFAT")
    profile = UsbProfileManager.get_profile("A")
    assert profile is not None
    if scope == "collection":
        return engine.sync_collection(profile)
    return engine.sync_playlists(profile, ["1"])


SCOPES = pytest.mark.parametrize("scope", ["collection", "playlists"])


@SCOPES
@pytest.mark.parametrize("ends", ["failed", "locked", "cancelled"])
def test_a_sync_that_did_not_finish_keeps_last_sync(ends, scope, plug, monkeypatch) -> None:
    a = plug("A", ["2"], last_sync="2026-12-01T10:00:00")
    before = UsbProfileManager.get_profile("A")
    if ends == "failed":

        def broken(_self, _profile, _ids=None):
            yield {"stage": "error", "message": "disk full", "progress": -1}

        monkeypatch.setattr(UsbSyncEngine, "_sync_library_legacy", broken)
    elif ends == "locked":
        (a / ".rbep_sync_lock").touch()

    run = _run(scope, a)
    if ends == "cancelled":
        next(
            e for e in run if e["message"].startswith("Writing Legacy") or "Legacy" in e["message"]
        )
        run.close()
    else:
        assert list(run)[-1]["stage"] == "error"

    assert UsbProfileManager.get_profile("A") == before


@SCOPES
def test_edits_of_the_profile_during_a_sync_stay(scope, plug) -> None:
    run = _run(scope, plug("A", ["1"]))
    next(run)
    UsbProfileManager.save_profile({"device_id": "A", "sync_playlists": ["2"], "label": "New"})

    assert list(run)[-1]["stage"] == "complete"

    stored = UsbProfileManager.get_profile("A")
    assert (stored["sync_playlists"], stored["label"]) == (["2"], "New")
    assert stored["last_sync"]


@SCOPES
def test_a_profile_deleted_during_a_sync_stays_deleted(scope, plug) -> None:
    run = _run(scope, plug("A", ["1"]))
    next(run)
    UsbProfileManager.delete_profile("A")

    assert list(run)[-1]["stage"] == "complete"

    assert UsbProfileManager.get_profile("A") is None
