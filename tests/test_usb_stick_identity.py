"""USB actions only touch the stick the user picked, never the one that got its old letter.

Stick A is unplugged, stick B is mounted on A's stored drive. Sync, reset, preview and
player settings of A must answer 409 and leave B alone; before, reset deleted B's whole
PIONEER folder. Sticks are folders under `tmp_path`: `_is_folder_path` is patched so
they count as drive roots, and the scan never probes a real drive.
"""

from __future__ import annotations

import asyncio
import math
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import httpx
import pytest

from app import main, usb_manager
from app.usb_manager import (
    DuplicateStickIdError,
    StickNotConnectedError,
    StickUnclearError,
    UsbDetector,
    UsbProfileManager,
    _is_folder_path,
)

#: Ends a red run. A correct one never waits this long, and no assertion measures it.
WAIT_S = 60


class _Engine:
    """Stands in for UsbSyncEngine: writes into the drive it was given."""

    used: ClassVar[list[tuple[str, str]]] = []

    def __init__(self, _db: str, drive: str, filesystem: str = "") -> None:
        self.drive = drive
        _Engine.used.append((drive, filesystem))

    def calculate_diff(self, _ids: list[str] | None) -> dict:
        return {"tracks": {"to_add": 0}}

    def _sync(self, *_args: object):
        (Path(self.drive) / "synced.txt").write_text("sync")
        yield {"stage": "complete", "message": "ok", "progress": 100}

    sync_collection = sync_playlists = sync_metadata = _sync


@pytest.fixture
def scan(tmp_path: Path, monkeypatch) -> list[dict]:
    """The connected devices; tests edit the list. No drive of this PC is probed."""
    devices: list[dict] = []
    monkeypatch.setattr(usb_manager, "PROFILES_FILE", tmp_path / "usb_profiles.json")
    monkeypatch.setattr(UsbDetector, "_scan_uncached", classmethod(lambda cls: list(devices)))
    monkeypatch.setattr(UsbDetector, "_scan_cache", None)
    monkeypatch.setattr(main, "UsbSyncEngine", _Engine)
    library = SimpleNamespace(db_path="master.db")
    monkeypatch.setattr(type(main.db), "active_db", library)
    monkeypatch.setattr(_Engine, "used", [])
    return devices


@pytest.fixture
def roots(monkeypatch) -> None:
    """Temp folders count as drive roots, as `E:` would."""
    monkeypatch.setattr(usb_manager, "_is_folder_path", lambda _drive: False)


def _stick(root: Path, name: str) -> Path:
    for rel in ("PIONEER/rekordbox/exportLibrary.db", "PIONEER/MYSETTING.DAT", "PIONEER/own.txt"):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(f"{name} {rel}".encode())
    return root


def _tree(root: Path) -> dict[str, bytes | None]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes() if p.is_file() else None
        for p in sorted(root.rglob("*"))
    }


def _dev(device_id: str, root: Path, filesystem: str = "exFAT") -> dict:
    return {
        "device_id": device_id,
        "drive": str(root),
        "label": device_id,
        "filesystem": filesystem,
    }


def _call(headers: dict[str, str], action: str, device_id: str) -> httpx.Response:
    settings = {"device_id": device_id, "values": {}}
    method, url, body = {
        "reset": ("POST", "/api/usb/reset", {"device_id": device_id}),
        "sync collection": ("POST", "/api/usb/sync", {"device_id": device_id}),
        "sync playlists": (
            "POST",
            "/api/usb/sync",
            {"device_id": device_id, "sync_type": "playlists", "playlist_ids": ["1"]},
        ),
        "sync metadata": (
            "POST",
            "/api/usb/sync",
            {"device_id": device_id, "sync_type": "metadata"},
        ),
        "diff": ("GET", f"/api/usb/diff/{device_id}", None),
        "mysettings read": ("GET", f"/api/usb/mysettings/{device_id}", None),
        "mysettings write": ("POST", "/api/usb/mysettings", settings),
    }[action]
    return _request(headers, method, url, body)


def _request(headers: dict[str, str], method: str, url: str, body: dict | None) -> httpx.Response:
    async def _go() -> httpx.Response:
        transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            return await ac.request(method, url, json=body, headers=headers)

    return asyncio.run(_go())


ACTIONS = [
    "reset",
    "sync collection",
    "sync playlists",
    "sync metadata",
    "diff",
    "mysettings read",
    "mysettings write",
]


@pytest.mark.parametrize("action", ACTIONS)
def test_absent_stick_leaves_the_stick_on_its_old_letter_alone(
    action: str, scan: list[dict], roots, tmp_path: Path, auth_token
) -> None:
    b = _stick(tmp_path / "letter", "B")
    UsbProfileManager.save_profile({"device_id": "A", "label": "Club", "drive": str(b)})
    scan.append(_dev("B", b))
    before, stored = _tree(b), UsbProfileManager.get_profile("A")

    r = _call(auth_token, action, "A")

    assert r.status_code == 409, r.text
    assert "Stick 'Club' is not connected" in r.json()["detail"]
    assert _tree(b) == before
    assert _Engine.used == []
    assert UsbProfileManager.get_profile("A") == stored


@pytest.mark.parametrize("action", ACTIONS)
def test_a_stick_on_a_new_letter_is_used_there(
    action: str, scan: list[dict], roots, tmp_path: Path, auth_token, monkeypatch
) -> None:
    from app import usb_mysettings

    seen: list[Path] = []
    monkeypatch.setattr(usb_mysettings, "read_settings", lambda root: seen.append(root) or {})
    monkeypatch.setattr(usb_mysettings, "invalid_values", lambda _root, _values: [])
    monkeypatch.setattr(
        usb_mysettings,
        "write_settings",
        lambda root, _values: seen.append(root) or list(usb_mysettings.SCHEMA),
    )
    b, a = _stick(tmp_path / "old", "B"), _stick(tmp_path / "new", "A")
    UsbProfileManager.save_profile({"device_id": "A", "drive": str(b), "filesystem": "FAT32"})
    scan.extend([_dev("B", b), _dev("A", a)])
    before = _tree(b)

    r = _call(auth_token, action, "A")

    assert r.status_code == 200, r.text
    assert _tree(b) == before
    stored = UsbProfileManager.get_profile("A")
    assert (stored["drive"], stored["filesystem"]) == (str(a), "exFAT")
    if action == "reset":
        assert not (a / "PIONEER" / "own.txt").exists()
    elif action.startswith("mysettings"):
        assert seen == [a]
    else:
        assert _Engine.used == [(str(a), "exFAT")]


def test_reset_does_not_trust_a_cached_scan(
    scan: list[dict], roots, tmp_path: Path, auth_token
) -> None:
    """Sticks swapped within the 3 s the scan is cached."""
    letter = _stick(tmp_path / "letter", "B")
    UsbProfileManager.save_profile({"device_id": "A", "drive": str(letter)})
    scan.append(_dev("A", letter))
    assert UsbDetector.scan()[0]["device_id"] == "A"
    scan[:] = [_dev("B", letter)]
    before = _tree(letter)

    assert _call(auth_token, "reset", "A").status_code == 409
    assert _tree(letter) == before


def test_rescan_does_not_take_over_a_scan_that_was_already_running(monkeypatch) -> None:
    started, count = threading.Event(), []

    def slow(cls) -> list[dict]:
        count.append(1)
        number = len(count)
        started.set()
        time.sleep(0.2)
        return [{"device_id": f"scan{number}"}]

    monkeypatch.setattr(UsbDetector, "_scan_uncached", classmethod(slow))
    monkeypatch.setattr(UsbDetector, "_scan_cache", None)
    running = threading.Thread(target=UsbDetector.scan)
    running.start()
    assert started.wait(WAIT_S)

    assert UsbDetector.rescan() == [{"device_id": "scan2"}]
    running.join(WAIT_S)


def _probes(monkeypatch, tmp_path: Path, probe, drives: list[str], timeout: float) -> None:
    """Real `_scan_uncached` over made-up drives, `probe(drive)` in place of the real one."""
    monkeypatch.setattr(usb_manager, "PROFILES_FILE", tmp_path / "usb_profiles.json")
    monkeypatch.setattr(UsbDetector, "_get_removable_drives", staticmethod(lambda: drives))
    monkeypatch.setattr(UsbDetector, "_probe_drive", classmethod(lambda cls, d, _bus: probe(d)))
    monkeypatch.setattr(UsbDetector, "_PROBE_TIMEOUT_SEC", timeout)
    monkeypatch.setattr(UsbDetector, "_scan_cache", None)
    monkeypatch.setattr(UsbDetector, "_hung_probes", {})


def _unhurried_scan(monkeypatch, hanging: list[str], release: threading.Event) -> list[float]:
    """Let only the ``hanging`` drives run into the probe timeout, however slow this PC is.

    The scan gets a clock that moves only while it waits for a hanging drive: that wait asks
    for its timeout, the clock jumps by it, the drive has timed out. An answering drive takes
    no time on this clock. Returns every timeout asked for, ``inf`` for a wait without one.
    """
    now, waits = [0.0], []

    class Pool(ThreadPoolExecutor):
        def submit(self, fn: Callable, drive: str, *args: object) -> Future:
            began = threading.Event()

            def run() -> object:
                began.set()
                return fn(drive, *args)

            future = super().submit(run)
            real_result = future.result

            def result(timeout: float | None = None) -> object:
                waits.append(math.inf if timeout is None else timeout)
                if drive not in hanging or release.is_set():
                    return real_result(WAIT_S)
                assert began.wait(WAIT_S)  # not begun, the scan would cancel it: not hung
                now[0] += waits[-1]
                raise FutureTimeout

            future.result = result
            return future

    clock = SimpleNamespace(**{**vars(time), "monotonic": lambda: now[0]})
    monkeypatch.setattr(usb_manager, "time", clock)
    monkeypatch.setattr(usb_manager, "ThreadPoolExecutor", Pool)
    return waits


def test_a_probe_that_times_out_counts_as_not_connected(tmp_path: Path, monkeypatch) -> None:
    release = threading.Event()

    def hangs(_drive: str) -> dict:
        release.wait(WAIT_S)
        return _dev("A", tmp_path)

    _probes(monkeypatch, tmp_path, hangs, ["Q:\\"], timeout=0.05)
    UsbProfileManager.save_profile({"device_id": "A", "drive": "Q:"})

    try:
        with pytest.raises(StickNotConnectedError):
            UsbProfileManager.resolve_connected("A")
    finally:
        release.set()


def test_hanging_drives_do_not_hold_up_the_picked_stick(tmp_path: Path, monkeypatch) -> None:
    """The scan waits for all probes together, not per drive, and leaves the hung ones behind."""
    release, probed, ended = threading.Event(), [], []
    hanging = [f"hang{i}" for i in range(10)]

    def probe(drive: str) -> dict:
        probed.append(drive)
        if drive in hanging:
            release.wait(WAIT_S)
            ended.append(drive)
        else:
            time.sleep(0.2)  # a busy PC: slower than the timeout, and still an answer
        return _dev(drive, tmp_path / drive)

    _probes(monkeypatch, tmp_path, probe, [*hanging, "A"], timeout=0.05)
    waits = _unhurried_scan(monkeypatch, hanging, release)
    UsbProfileManager.save_profile({"device_id": "A", "drive": "Q:"})
    try:
        assert UsbProfileManager.resolve_connected("A")["drive"] == str(tmp_path / "A")
        assert ended == [], "the scan waited for a hanging drive"
        # The time asked for, not the time that passed: a timeout for each of the ten is 0.5.
        assert sum(waits) == pytest.approx(0.05)
        # A drive whose probe still runs is not probed a second time.
        UsbDetector.rescan()
        assert sorted(probed) == sorted([*hanging, "A", "A"])
    finally:
        release.set()
    for hung in list(UsbDetector._hung_probes.values()):
        hung.result()
    assert len(UsbDetector.rescan()) == 11


@pytest.mark.parametrize("action", ACTIONS)
def test_a_clone_is_not_used_while_the_stored_drive_hangs(
    action: str, scan: list[dict], roots, tmp_path: Path, monkeypatch, auth_token
) -> None:
    """F holds the picked stick and hangs, E is an image of it and answers."""
    clone, picked = _stick(tmp_path / "E", "clone"), _stick(tmp_path / "F", "picked")
    UsbProfileManager.save_profile({"device_id": "A", "label": "Club", "drive": str(picked)})
    stored = UsbProfileManager.get_profile("A")
    scan.append(_dev("A", clone))
    _hang(monkeypatch, picked)
    before = _tree(clone), _tree(picked)

    r = _call(auth_token, action, "A")

    assert r.status_code == 409, r.text
    assert "does not answer" in r.json()["detail"]
    assert (_tree(clone), _tree(picked)) == before
    assert _Engine.used == []
    assert UsbProfileManager.get_profile("A") == stored


def _hang(monkeypatch, root: Path) -> None:
    """The probed name ends with a backslash, the stored one does not."""
    probed = str(root) + "\\"
    monkeypatch.setattr(UsbDetector, "_hung_probes", {probed: Future()})
    monkeypatch.setattr(UsbDetector, "_get_removable_drives", staticmethod(lambda: [probed]))


@pytest.mark.parametrize("hangs_at_save", [True, False])
def test_a_profile_save_does_not_move_the_profile_to_a_clone(
    hangs_at_save: bool, scan: list[dict], roots, tmp_path: Path, monkeypatch, auth_token
) -> None:
    """The UI posts the scanned drive with every playlist click: the clone's, here.

    Either F already hangs then, or both sticks answer and F hangs only afterwards.
    """
    clone, picked = _stick(tmp_path / "E", "clone"), _stick(tmp_path / "F", "picked")
    UsbProfileManager.save_profile({"device_id": "A", "label": "Club", "drive": str(picked)})
    scan.append(_dev("A", clone))
    if hangs_at_save:
        _hang(monkeypatch, picked)
    else:
        scan.append(_dev("A", picked))
    before = _tree(clone), _tree(picked)

    body = {**_dev("A", clone), "connected": True, "sync_playlists": ["1", "2"]}
    saved = _request(auth_token, "POST", "/api/usb/profiles", body)

    assert saved.status_code == 200, saved.text
    assert saved.json()["profile"]["sync_playlists"] == ["1", "2"]
    stored = UsbProfileManager.get_profile("A")
    assert (stored["drive"], stored["sync_playlists"]) == (str(picked), ["1", "2"])

    scan[:] = [_dev("A", clone)]
    _hang(monkeypatch, picked)
    r = _call(auth_token, "reset", "A")

    assert r.status_code == 409, r.text
    assert (_tree(clone), _tree(picked)) == before


def test_a_profile_save_takes_the_new_letter_of_the_only_stick(
    scan: list[dict], roots, tmp_path: Path, auth_token
) -> None:
    UsbProfileManager.save_profile({"device_id": "A", "drive": str(tmp_path / "old")})
    scan.append(_dev("A", tmp_path / "new"))

    r = _request(auth_token, "POST", "/api/usb/profiles", _dev("A", tmp_path / "new"))

    assert r.status_code == 200, r.text
    assert UsbProfileManager.get_profile("A")["drive"] == str(tmp_path / "new")


def test_a_hanging_stored_drive_blocks_only_while_it_is_there(tmp_path: Path, monkeypatch) -> None:
    release, drives = threading.Event(), ["E:\\", "F:\\"]

    def probe(drive: str) -> dict:
        if drive == "F:\\":
            release.wait(WAIT_S)
        else:
            time.sleep(0.2)  # a busy PC: slower than the timeout, and still an answer
        return {**_dev("A", tmp_path), "drive": drive.rstrip("\\")}

    _probes(monkeypatch, tmp_path, probe, drives, timeout=0.05)
    _unhurried_scan(monkeypatch, ["F:\\"], release)
    UsbProfileManager.save_profile({"device_id": "A", "drive": "F:"})
    try:
        for _ in range(2):  # the second scan skips F, its probe still runs
            with pytest.raises(StickUnclearError):
                UsbProfileManager.resolve_connected("A")
        assert UsbProfileManager.get_profile("A")["drive"] == "F:"
        drives.remove("F:\\")  # unplugged, the thread never came back
        assert UsbProfileManager.resolve_connected("A")["drive"] == "E:"
    finally:
        release.set()


@pytest.mark.parametrize("known", [True, False])
@pytest.mark.parametrize("action", ACTIONS)
def test_two_sticks_with_the_same_id_are_both_left_alone(
    action: str, known: bool, scan: list[dict], roots, tmp_path: Path, auth_token
) -> None:
    """F holds the picked stick, E an image of it: same volume serial, same id."""
    clone, picked = _stick(tmp_path / "E", "clone"), _stick(tmp_path / "F", "picked")
    if known:
        UsbProfileManager.save_profile({"device_id": "A", "drive": str(picked)})
    stored = UsbProfileManager.get_profile("A")
    scan.extend([_dev("A", clone), _dev("A", picked)])
    before = _tree(clone), _tree(picked)

    r = _call(auth_token, action, "A")

    creates = action.startswith("sync") or action == "diff"
    assert r.status_code == (409 if known or creates else 404), r.text
    if r.status_code == 409:
        assert r.json()["detail"] == str(DuplicateStickIdError())
    assert (_tree(clone), _tree(picked)) == before
    assert _Engine.used == []
    assert UsbProfileManager.get_profile("A") == stored


@pytest.mark.parametrize("action", ["reset", "sync playlists", "diff", "mysettings read"])
def test_a_profile_on_a_folder_works_without_a_scan_hit(
    action: str, scan: list[dict], tmp_path: Path, auth_token
) -> None:
    folder = _stick(tmp_path / "folder", "F")
    UsbProfileManager.save_profile({"device_id": "F", "drive": str(folder)})

    r = _call(auth_token, action, "F")

    assert r.status_code == 200, r.text
    if action == "reset":
        assert not (folder / "PIONEER" / "own.txt").exists()
    if action == "sync playlists":
        assert (folder / "synced.txt").exists()


@pytest.mark.parametrize("action", ACTIONS)
def test_unknown_device_is_still_404(action: str, scan: list[dict], auth_token) -> None:
    assert _call(auth_token, action, "nobody").status_code == 404
    assert _Engine.used == []


def test_only_sync_and_preview_create_a_profile(
    scan: list[dict], roots, tmp_path: Path, auth_token
) -> None:
    root = _stick(tmp_path / "new", "N")
    scan.append(_dev("N", root))
    before = _tree(root)

    assert _call(auth_token, "reset", "N").status_code == 404
    assert _tree(root) == before
    assert _call(auth_token, "diff", "N").status_code == 200
    assert UsbProfileManager.get_profile("N")["drive"] == str(root)


@pytest.mark.parametrize(
    ("drive", "folder"),
    [
        ("G:", False),
        ("G:\\", False),
        ("g:/", False),
        ("G", False),
        ("", False),
        ("/", False),
        ("C:\\test\\stick", True),
        ("C:/test/stick", True),
        ("/media/cdj", True),
    ],
)
def test_drive_roots_and_folders_are_told_apart(drive: str, folder: bool) -> None:
    assert _is_folder_path(drive) is folder
