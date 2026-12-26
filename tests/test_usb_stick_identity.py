"""USB actions only touch the stick the user picked, never the one that got its old letter.

Stick A is unplugged, stick B is mounted on A's stored drive. Sync, reset, preview and
player settings of A must answer 409 and leave B alone; before, reset deleted B's whole
PIONEER folder. Sticks are folders under `tmp_path`: `_is_folder_path` is patched so
they count as drive roots, and the scan never probes a real drive.
"""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import httpx
import pytest

from app import main, usb_manager
from app.usb_manager import (
    StickNotConnectedError,
    UsbDetector,
    UsbProfileManager,
    _is_folder_path,
)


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
    assert started.wait(5)

    assert UsbDetector.rescan() == [{"device_id": "scan2"}]
    running.join(5)


def test_a_probe_that_times_out_counts_as_not_connected(tmp_path: Path, monkeypatch) -> None:
    def hangs(cls, _drive: str, _bus: dict) -> dict:
        time.sleep(0.3)
        return _dev("A", tmp_path)

    monkeypatch.setattr(usb_manager, "PROFILES_FILE", tmp_path / "usb_profiles.json")
    monkeypatch.setattr(UsbDetector, "_get_removable_drives", staticmethod(lambda: ["Q:\\"]))
    monkeypatch.setattr(UsbDetector, "_probe_drive", classmethod(hangs))
    monkeypatch.setattr(UsbDetector, "_PROBE_TIMEOUT_SEC", 0.05)
    monkeypatch.setattr(UsbDetector, "_scan_cache", None)
    UsbProfileManager.save_profile({"device_id": "A", "drive": "Q:"})

    with pytest.raises(StickNotConnectedError):
        UsbProfileManager.resolve_connected("A")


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
