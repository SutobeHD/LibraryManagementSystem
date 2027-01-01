"""What a USB sync, Sync All and Initialize report at the end is what happened.

`/api/usb/sync` answers with the last event only. With both formats that was the XML
step's, so skipped tracks and a play history that was not kept never reached the user;
Sync All said "All N devices synced" whatever failed; an unplugged stick was a raw 500,
or its folder was created. The writers are stand-ins here, sticks are folders under
`tmp_path`; no real drive is touched.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app import main, usb_manager, usb_mysettings
from app.usb_manager import UsbActions, UsbDetector, UsbProfileManager, UsbSyncEngine

NOT_KEPT = "The play history on the stick (3 plays) could not be kept"
NOTE = " — player history: 5 play(s) kept in 1 list(s), 2 dropped (track left the stick)"
ONE_DONE = {
    "stage": "complete",
    "message": "OneLibrary export written: 25 tracks" + NOTE,
    "progress": 100,
    "history": {"lists": 1, "kept": 5, "dropped": 2, "lost": 0},
    "not_on_stick": 0,
}
XML_DONE = {
    "stage": "complete",
    "message": "Synced: 0 copied, 25 already on the stick",
    "progress": 100,
    "copied": 0,
    "already_on_stick": 25,
    "skipped_missing": 0,
    "skipped_streaming": 0,
}
# A letter without a drive on this PC; on Linux no letter is one.
NO_DRIVE = next(
    (f"{c}:" for c in "ZYXWVUTSRQPONMLKJIHGFEDBA" if not Path(f"{c}:\\").exists()), None
)


def _warning(text: str) -> dict:
    return {"stage": "warning", "message": text, "progress": 2}


def _error(text: str) -> dict:
    return {"stage": "error", "message": text, "progress": -1}


@pytest.fixture
def writers(monkeypatch) -> dict[str, list[dict]]:
    """The events of both writers; a test changes them. Keys: one, xml, or a stick folder.

    The library has one track, in playlist "1".
    """
    library = SimpleNamespace(
        iter_tracks=lambda: iter([{"id": "t1"}]),
        get_playlist_track_ids=lambda pid: ["t1"] if pid == "1" else [],
    )
    monkeypatch.setattr("app.library_source.from_db", lambda _db: library)
    events: dict[str, list[dict]] = {"one": [ONE_DONE], "xml": [XML_DONE]}

    def one(self, _profile, _playlist_ids=None):
        self.library_at_risk = False
        yield from events.get(self.usb_root.name, events["one"])

    def xml(_self, _profile, _playlist_ids=None):
        yield from events["xml"]

    monkeypatch.setattr(UsbSyncEngine, "_sync_library_one", one)
    monkeypatch.setattr(UsbSyncEngine, "_sync_library_legacy", xml)
    monkeypatch.setattr(UsbSyncEngine, "_reset_metadata_baseline", lambda _self: None)
    monkeypatch.setattr(usb_manager.time, "sleep", lambda _s: None)
    return events


@pytest.fixture
def scan(tmp_path: Path, monkeypatch, writers) -> list[dict]:
    """The connected devices. No drive of this PC is probed."""
    devices: list[dict] = []
    monkeypatch.setattr(usb_manager, "PROFILES_FILE", tmp_path / "usb_profiles.json")
    monkeypatch.setattr(UsbDetector, "_scan_uncached", classmethod(lambda cls: list(devices)))
    monkeypatch.setattr(UsbDetector, "_scan_cache", None)
    monkeypatch.setattr(type(main.db), "active_db", SimpleNamespace(db_path="master.db"))
    return devices


def _plug(scan: list[dict], root: Path, label: str, **profile: object) -> dict:
    root.mkdir(exist_ok=True)
    dev = {"device_id": label, "drive": str(root), "label": label, "filesystem": "exFAT"}
    scan.append(dev)
    return UsbProfileManager.save_profile({**dev, "sync_playlists": ["1"], **profile})


def _post(headers: dict[str, str], url: str, body: dict | None = None) -> httpx.Response:
    async def _go() -> httpx.Response:
        transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            return await ac.post(url, json=body, headers=headers)

    return asyncio.run(_go())


def _sync(headers: dict[str, str], scope: str, device_id: str = "CLUB") -> dict:
    body = {"device_id": device_id, "sync_type": scope, "playlist_ids": ["1"]}
    r = _post(headers, "/api/usb/sync", body)
    assert r.status_code == 200, r.text
    return r.json()


SCOPES = pytest.mark.parametrize("scope", ["collection", "playlists"])


# --- one stick ---------------------------------------------------------------


@SCOPES
def test_history_note_and_counts_reach_the_answer(scope, scan, tmp_path, auth_token):
    _plug(scan, tmp_path / "club", "CLUB")

    out = _sync(auth_token, scope)

    assert out["status"] == "success"
    assert out["result"]["message"] == ONE_DONE["message"]
    assert out["result"]["warnings"] == []
    assert out["result"]["history"]["kept"] == 5
    assert out["result"]["copied"] == 0 and out["result"]["already_on_stick"] == 25


@SCOPES
def test_warnings_reach_the_answer(scope, scan, writers, tmp_path, auth_token):
    writers["one"] = [_warning(NOT_KEPT), ONE_DONE]
    writers["xml"] = [{**XML_DONE, "skipped_missing": 2, "skipped_streaming": 1}]
    _plug(scan, tmp_path / "club", "CLUB")

    out = _sync(auth_token, scope)

    assert out["status"] == "success"
    assert out["result"]["warnings"] == [NOT_KEPT]
    assert out["result"]["message"].endswith("audio not copied: 2 missing on this PC, 1 streaming")


def test_skipped_tracks_are_a_warning_not_a_failure(scan, writers, tmp_path, auth_token):
    """The OneLibrary writer ends on a "warning" then; the XML summary is the one shown."""
    skipped = "OneLibrary: 20/25 tracks written (5 skipped)"
    writers["one"] = [{**_warning(skipped), "history": None}]
    writers["xml"] = [{**XML_DONE, "skipped_missing": 2}]
    _plug(scan, tmp_path / "club", "CLUB")

    out = _sync(auth_token, "collection")

    assert out["status"] == "success"
    assert out["result"]["warnings"] == [skipped]
    assert out["result"]["message"] == "Legacy: " + XML_DONE["message"]


@SCOPES
def test_a_failed_writer_ends_incomplete_and_keeps_the_warnings(
    scope, scan, writers, tmp_path, auth_token
):
    writers["one"] = [_warning(NOT_KEPT), _error("exportLibrary.db is in use")]
    _plug(scan, tmp_path / "club", "CLUB")

    out = _sync(auth_token, scope)

    assert out["status"] == "error"
    assert out["result"]["message"] == "Sync incomplete — exportLibrary.db is in use"
    assert out["result"]["errors"] == ["exportLibrary.db is in use"]
    assert out["result"]["warnings"] == [NOT_KEPT]


@SCOPES
def test_exactly_one_final_event(scope, tmp_path, writers, monkeypatch):
    monkeypatch.setattr(UsbProfileManager, "save_profile", lambda p: p)
    engine = UsbSyncEngine(str(tmp_path / "master.db"), str(tmp_path), "exFAT")
    profile = {"device_id": "CLUB", "drive": str(tmp_path)}
    run = engine.sync_collection(profile) if scope == "collection" else None
    events = list(run or engine.sync_playlists(profile, ["1"]))
    assert [i for i, e in enumerate(events) if "warnings" in e] == [len(events) - 1]


# --- nothing there -----------------------------------------------------------


@SCOPES
def test_missing_folder_is_not_created(scope, scan, tmp_path, auth_token):
    gone = tmp_path / "gone"
    UsbProfileManager.save_profile({"device_id": "CLUB", "label": "Club", "drive": str(gone)})

    out = _sync(auth_token, scope)

    assert out["status"] == "error"
    assert "Stick 'Club' is not connected" in out["result"]["message"]
    assert not gone.exists()
    assert not UsbProfileManager.get_profile("CLUB").get("last_sync")


@pytest.mark.skipif(NO_DRIVE is None, reason="every drive letter is taken")
@SCOPES
def test_missing_drive_is_not_connected(scope, tmp_path, writers, monkeypatch):
    """The stick goes away between the scan and the sync."""
    monkeypatch.chdir(tmp_path)  # "Z:\\" is a plain file name on Linux
    monkeypatch.setattr(UsbProfileManager, "save_profile", lambda _p: pytest.fail("saved"))
    engine = UsbSyncEngine(str(tmp_path / "master.db"), NO_DRIVE, "exFAT")
    profile = {"device_id": "CLUB", "label": "Club", "drive": NO_DRIVE}
    run = engine.sync_collection(profile) if scope == "collection" else None

    last = list(run or engine.sync_playlists(profile, ["1"]))[-1]

    assert last["stage"] == "error"
    assert "Stick 'Club' is not connected" in last["message"]
    assert list(tmp_path.iterdir()) == []


@pytest.mark.skipif(NO_DRIVE is None, reason="every drive letter is taken")
@pytest.mark.parametrize("form", ["{}", "{}\\", "{}/"])
def test_initialize_without_the_drive(form, tmp_path, monkeypatch, auth_token):
    monkeypatch.chdir(tmp_path)

    r = _post(auth_token, "/api/usb/initialize", {"drive": form.format(NO_DRIVE)})

    assert r.status_code == 409, r.text
    assert r.json()["detail"] == (f"Stick not connected ({NO_DRIVE}). Plug it in and scan again.")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("name", ["gone", "gone/deeper", ""])
def test_initialize_without_the_folder(name, tmp_path, monkeypatch, auth_token):
    monkeypatch.chdir(tmp_path)  # an empty drive must not mean the working directory

    r = _post(auth_token, "/api/usb/initialize", {"drive": name and str(tmp_path / name)})

    assert r.status_code == 409, r.text
    assert "Stick not connected" in r.json()["detail"]
    assert list(tmp_path.iterdir()) == []


def test_initialize_names_any_other_reason(tmp_path, monkeypatch, auth_token):
    def full(_root):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(usb_mysettings, "write_defaults", full)

    r = _post(auth_token, "/api/usb/initialize", {"drive": str(tmp_path)})

    assert r.status_code == 500
    assert r.json()["detail"] == "Failed to initialize library: No space left on device"


# --- format, then initialize -------------------------------------------------


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (None, None),
        (
            usb_manager.NoStickToInitializeError("Z:\\"),
            "Stick not connected (Z:). Plug it in and scan again",
        ),
        (OSError(28, "No space left on device"), "No space left on device"),
        (RuntimeError("no defaults"), "no defaults"),
    ],
)
def test_a_finished_format_is_reported(failure, reason, monkeypatch, auth_token):
    """The stick is wiped and the token used: a failing skeleton step is no failed format."""

    def initialize(_drive):
        if failure:
            raise failure

    ran: list[list[str]] = []

    def run(args, **_kw):
        ran.append(args)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("platform.system", lambda: "Windows")
    monkeypatch.setattr("subprocess.run", run)
    monkeypatch.setattr(usb_manager, "refuse_reason_for_format", lambda _drive: None)
    monkeypatch.setattr(UsbDetector, "initialize_usb", initialize)
    token = {"drive": "Z:", "expires_at": time.time() + 60, "used": False}
    monkeypatch.setitem(main._format_tokens, "t", token)

    body = {"drive": "Z:", "token": "t", "typed_confirmation": "FORMAT Z"}
    r = _post(auth_token, "/api/usb/format/confirm", body)

    assert r.status_code == 200, r.text
    assert len(ran) == 1 and "Format-Volume -DriveLetter Z " in ran[0][-1]
    assert r.json()["prepared"] is (failure is None)
    done = "Drive Z: formatted as FAT32 'CDJ'"
    failed = f", but the Pioneer folders could not be created: {reason}. Use Initialize."
    assert r.json()["message"] == done + (failed if failure else " and CDJ-prepared.")


# --- metadata sync -----------------------------------------------------------


@pytest.mark.parametrize("fails", [False, True])
def test_metadata_sync_keeps_the_writer_warnings(fails, scan, writers, tmp_path, auth_token):
    """It ends on its own event; one stick alone and Sync All must both name them."""
    writers["one"] = [_warning(NOT_KEPT), _error("disk full") if fails else ONE_DONE]
    _plug(scan, tmp_path / "club", "CLUB", sync_mode="metadata_only", sync_playlists=["1"])
    rekordbox = tmp_path / "club" / "PIONEER"
    rekordbox.mkdir()
    (rekordbox / "rekordbox.xml").write_text("<x/>", encoding="utf-8")  # no plan needed then

    single = _sync(auth_token, "metadata")
    every = _post(auth_token, "/api/usb/sync/all").json()

    assert single["status"] == every["status"] == ("error" if fails else "success")
    assert single["result"]["warnings"] == [NOT_KEPT]
    assert every["result"]["warnings"] == [f"CLUB: {NOT_KEPT}"]
    if not fails:
        assert single["result"]["message"].startswith("Metadata written to exportLibrary.db")


# --- Sync All ----------------------------------------------------------------


def test_a_profile_without_a_label_counts_once(scan, writers, tmp_path, auth_token):
    writers["one"] = [_warning(NOT_KEPT), _error("disk full")]
    _plug(scan, tmp_path / "a", "STICK A")
    UsbProfileManager.save_profile({"device_id": "STICK A", "label": None})

    result = _post(auth_token, "/api/usb/sync/all").json()["result"]

    assert result["message"] == "1 of 1 devices failed: STICK A: Sync incomplete — disk full"
    assert result["warnings"] == [f"STICK A: {NOT_KEPT}"]


def test_all_sticks_fine(scan, writers, tmp_path, auth_token):
    writers["b"] = [_warning(NOT_KEPT), ONE_DONE]
    _plug(scan, tmp_path / "a", "STICK A")
    _plug(scan, tmp_path / "b", "STICK B", sync_mode="playlists_only", sync_playlists=["1"])

    out = _post(auth_token, "/api/usb/sync/all").json()

    assert out["status"] == "success"
    assert out["result"]["message"] == "All 2 devices synced"
    assert out["result"]["warnings"] == [f"STICK B: {NOT_KEPT}"]
    json.dumps(out["events"])


def test_one_of_two_sticks_fails(scan, writers, tmp_path, auth_token):
    writers["a"] = [_warning(NOT_KEPT), ONE_DONE]
    writers["b"] = [_error("disk full")]
    _plug(scan, tmp_path / "a", "STICK A")
    _plug(scan, tmp_path / "b", "STICK B")

    out = _post(auth_token, "/api/usb/sync/all").json()

    assert out["status"] == "error"
    assert out["result"]["stage"] == "error"
    assert out["result"]["message"] == (
        "1 of 2 devices failed: STICK B: Sync incomplete — disk full"
    )
    assert out["result"]["warnings"] == [f"STICK A: {NOT_KEPT}"]


def test_a_crash_of_one_stick_is_a_failure(scan, monkeypatch, tmp_path, auth_token):
    def crash(_self, _profile, _ids, _types):
        raise RuntimeError("rbox gave up")
        yield

    monkeypatch.setattr(UsbSyncEngine, "sync_playlists", crash)
    _plug(scan, tmp_path / "a", "STICK A")

    result = _post(auth_token, "/api/usb/sync/all").json()["result"]

    assert result["message"] == "1 of 1 devices failed: STICK A: rbox gave up"


def test_an_unknown_sync_mode_is_not_synced(scan, tmp_path, auth_token):
    _plug(scan, tmp_path / "a", "STICK A", sync_mode="selective")
    _plug(scan, tmp_path / "b", "STICK B")

    out = _post(auth_token, "/api/usb/sync/all").json()

    assert out["status"] == "error"
    assert (
        "1 of 2 devices failed: Syncing STICK A... nothing was synced" in (out["result"]["message"])
    )


def test_no_stick_connected_is_no_failure(scan, auth_token):
    out = _post(auth_token, "/api/usb/sync/all").json()
    assert out["status"] == "success"
    assert "No connected USB devices" in out["result"]["message"]


@pytest.mark.parametrize("a_fails", [True, False])
@pytest.mark.parametrize("device_first", [True, False])
@pytest.mark.parametrize("named", [True, False])
def test_a_stick_refused_before_its_sync_counts(a_fails, device_first, named, monkeypatch):
    """An error event of the resolve step, before or after the "device" event."""
    start = [{"stage": "device", "message": f"Syncing {c}...", "device": c} for c in "AB"]
    refused = _error("Stick 'B' is not connected") | ({"device": "B"} if named else {})
    second = [start[1], refused] if device_first else [refused]
    done = {"stage": "complete", "message": "All 2 devices synced", "progress": 100, "devices": 2}
    first = {**(_error("disk full") if a_fails else ONE_DONE), "device": "A"}
    fake = [start[0], first, *second, done]
    monkeypatch.setattr(UsbActions, "_sync_each", staticmethod(lambda _db: iter(fake)))

    last = list(UsbActions.update_all("master.db"))[-1]

    b = ("B: " if named else "") + "Stick 'B' is not connected"
    assert last["stage"] == "error"
    assert last["errors"] == (["A: disk full", b] if a_fails else [b])
    assert last["message"].startswith(f"{len(last['errors'])} of 2 devices failed: ")
