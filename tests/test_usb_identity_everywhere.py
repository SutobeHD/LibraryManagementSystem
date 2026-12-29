"""Sync All, eject, play history, play counts and contents keep to the picked stick.

Second half of `test_usb_stick_identity.py`: these ways still trusted a stored drive
letter, or the drive the view had when it was opened. Windows gives the letter of a
pulled stick to the next one. The guard tests swap the stick in the middle of a real
sync. Sticks are folders under `tmp_path` or letters no PC has mounted; no real drive is
scanned, ejected or written.
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest

from app import main, usb_manager, usb_one_library
from app import usb_play_history as uph
from app.usb_manager import (
    DuplicateStickIdError,
    StickNotConnectedError,
    UsbActions,
    UsbDetector,
    UsbProfileManager,
    UsbSyncEngine,
)
from app.usb_metadata_sync import BASELINE_NAME
from tests import test_usb_play_history as hist
from tests import test_usb_same_name as same
from tests import test_usb_stick_identity as ident
from tests.test_usb_stick_identity import _dev, _request, _stick, _tree

# Fixtures: connected devices; folders count as drives; library and play-count routes;
# a real sync of a small library (master.db and XML).
scan, roots = ident.scan, ident.roots
library, routes = hist.library, hist.routes
lab = same.lab


class _Engine(ident._Engine):
    made: ClassVar[list[_Engine]] = []

    def __init__(self, *args: str) -> None:
        super().__init__(*args)
        _Engine.made.append(self)


@pytest.fixture
def engines(scan: list[dict], monkeypatch) -> list[_Engine]:
    monkeypatch.setattr(usb_manager, "UsbSyncEngine", _Engine)
    monkeypatch.setattr(main, "UsbSyncEngine", _Engine)
    monkeypatch.setattr(_Engine, "made", [])
    return _Engine.made


def _profile(device_id: str, drive: Path | str) -> None:
    UsbProfileManager.save_profile(
        {"device_id": device_id, "drive": str(drive), "label": f"L-{device_id}"}
    )


def _errors(events: list[dict]) -> list[str]:
    return [e["message"] for e in events if e["stage"] == "error"]


# --- Sync All ----------------------------------------------------------------


def test_sync_all_follows_a_moved_stick(scan, roots, engines, tmp_path: Path) -> None:
    """A went from E to F, B is on E now and has no profile."""
    e, f = _stick(tmp_path / "E", "B"), _stick(tmp_path / "F", "A")
    _profile("A", e)
    scan.extend([_dev("B", e), _dev("A", f, "NTFS")])
    before = _tree(e)

    events = list(UsbActions.update_all("master.db"))

    assert _errors(events) == []
    assert (f / "synced.txt").exists()
    assert _tree(e) == before
    assert _Engine.used == [(str(f), "NTFS")]
    assert engines[0].expected_stick["device_id"] == "A"


def test_sync_all_leaves_the_stick_on_an_old_letter_alone(
    scan, roots, engines, tmp_path: Path
) -> None:
    """A was there when the run started; B has its letter by the time A's turn comes."""
    e, f = _stick(tmp_path / "E", "B"), _stick(tmp_path / "F", "C")
    _profile("A", e)
    _profile("C", f)
    UsbDetector._scan_cache = (time.monotonic(), [_dev("A", e), _dev("C", f)])
    scan.extend([_dev("B", e), _dev("C", f)])
    before = _tree(e)

    events = list(UsbActions.update_all("master.db"))

    failed = f"L-A: {StickNotConnectedError('L-A')}"
    assert _errors(events) == [failed, f"1 of 2 devices failed: {failed}"]
    assert _tree(e) == before
    assert (f / "synced.txt").exists()


def test_sync_all_touches_neither_of_two_sticks_with_one_id(
    scan, roots, engines, tmp_path: Path
) -> None:
    e, f = _stick(tmp_path / "E", "image"), _stick(tmp_path / "F", "A")
    _profile("A", f)
    scan.extend([_dev("A", e), _dev("A", f)])
    before = _tree(e), _tree(f)

    events = list(UsbActions.update_all("master.db"))

    failed = f"L-A: {DuplicateStickIdError()}"
    assert _errors(events) == [failed, f"1 of 1 devices failed: {failed}"]
    assert (_tree(e), _tree(f)) == before
    assert engines == []


def test_sync_all_goes_on_when_a_profile_is_deleted_meanwhile(
    scan, roots, engines, tmp_path: Path, monkeypatch
) -> None:
    e, f = _stick(tmp_path / "E", "A"), _stick(tmp_path / "F", "C")
    _profile("A", e)
    _profile("C", f)
    scan.extend([_dev("A", e), _dev("C", f)])
    listed = UsbProfileManager.get_profiles()
    monkeypatch.setattr(UsbProfileManager, "get_profiles", lambda: listed)
    UsbProfileManager.delete_profile("A")

    events = list(UsbActions.update_all("master.db"))

    failed = "L-A: The profile was deleted. Nothing was changed."
    assert _errors(events) == [failed, f"1 of 2 devices failed: {failed}"]
    assert _Engine.used == [(str(f), "exFAT")]


def test_a_single_sync_tells_the_engine_its_stick(
    scan, roots, engines, tmp_path: Path, auth_token
) -> None:
    root = _stick(tmp_path / "E", "A")
    scan.append(_dev("A", root))

    r = _request(auth_token, "POST", "/api/usb/sync", {"device_id": "A"})

    assert r.status_code == 200, r.text
    assert engines[0].expected_stick["device_id"] == "A"


# --- eject -------------------------------------------------------------------


@pytest.fixture
def ejected(scan: list[dict], monkeypatch) -> list[str]:
    """PowerShell calls; none is run."""
    calls: list[str] = []

    def run(cmd: list[str], **_kw: object) -> SimpleNamespace:
        calls.append(cmd[-1])
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(usb_manager.subprocess, "run", run)
    monkeypatch.setattr(usb_manager.time, "sleep", lambda _s: None)
    return calls


@pytest.mark.parametrize("known", [True, False])
def test_eject_takes_the_stick_with_the_id(known: bool, scan, ejected, auth_token) -> None:
    if known:
        _profile("A", "R:")
    scan.extend([_dev("B", "R:"), _dev("A", "Q:")])
    wrong = _request(auth_token, "POST", "/api/usb/eject", {"drive": "R:", "device_id": "A"})
    assert (wrong.status_code, ejected) == (409, [])

    r = _request(auth_token, "POST", "/api/usb/eject", {"drive": "Q:", "device_id": "A"})

    assert r.json()["status"] == "success", r.text
    assert len(ejected) == 1
    assert "ParseName('Q:')" in ejected[0]


@pytest.mark.parametrize(
    ("devices", "text"),
    [
        ([("B", "Q:")], StickNotConnectedError("L-A")),
        ([("A", "Q:"), ("A", "R:")], DuplicateStickIdError()),
        ([("B", "Q:"), ("A", "R:")], StickNotConnectedError("L-A")),
    ],
    ids=["absent", "double", "other letter than confirmed"],
)
def test_eject_refuses_any_other_stick(devices, text, scan, ejected, auth_token) -> None:
    _profile("A", "Q:")
    scan.extend(_dev(i, d) for i, d in devices)

    r = _request(auth_token, "POST", "/api/usb/eject", {"drive": "Q:", "device_id": "A"})

    assert (r.status_code, r.json()["detail"]) == (409, str(text))
    assert ejected == []


def test_eject_without_an_id_works_as_before(scan, ejected, auth_token) -> None:
    r = _request(auth_token, "POST", "/api/usb/eject", {"drive": "Q:"})

    assert r.json()["status"] == "success"
    assert "ParseName('Q:')" in ejected[0]


# --- play history and play counts --------------------------------------------


@pytest.fixture
def played(scan, routes, tmp_path: Path) -> Path:
    """B, with one session on it, is mounted where A was when the view opened."""
    root = tmp_path / "stick"
    (root / "PIONEER" / "rekordbox").mkdir(parents=True)
    hist._write_pdb(root, ("HISTORY 001", [hist.A, hist.B, hist.A]))
    (root / "PIONEER" / "rekordbox.xml").write_text("<DJ_PLAYLISTS/>", encoding="utf-8")
    scan.append(_dev("B", root))
    return root


def _play_calls(root: Path, device_id: str) -> list[tuple[str, str, dict]]:
    body = {"usb_root": str(root), "device_id": device_id}
    choice = {"track_id": "101", "strategy": "take_usb", "pc_count": 5, "usb_count": 9}
    xml = {"usb_xml_path": str(root / "PIONEER" / "rekordbox.xml")}
    return [
        ("POST", "/api/usb/history", {"json": {"drive": str(root), "device_id": device_id}}),
        ("GET", "/api/usb/playcount/diff", {"params": body | xml}),
        ("POST", "/api/usb/playcount/resolve", {"json": body | {"history": True}}),
        ("POST", "/api/usb/playcount/resolve", {"json": body | xml | {"resolutions": [choice]}}),
    ]


@pytest.mark.parametrize("known", [True, False])
@pytest.mark.parametrize("call", range(4))
def test_plays_of_another_stick_are_refused(
    call: int, known: bool, roots, scan, played: Path, routes, tmp_path: Path
) -> None:
    if known:
        _profile("A", played)
    scan.append(_dev("A", _stick(tmp_path / "elsewhere", "A")))
    before, counts = _tree(played), dict(routes.stored)
    method, url, kw = _play_calls(played, "A")[call]

    r = hist._call(method, url, **kw)

    label = "L-A" if known else "A"
    assert (r.status_code, r.json()["detail"]) == (409, str(StickNotConnectedError(label)))
    assert _tree(played) == before
    assert routes.stored == counts


def test_plays_of_the_right_stick_are_counted(roots, played: Path, routes) -> None:
    history, diff, apply_plays, _ = _play_calls(played, "B")

    assert len(hist._call(history[0], history[1], **history[2]).json()["sessions"]) == 1
    data = hist._call(diff[0], diff[1], **diff[2]).json()["data"]
    assert [(r["track_id"], r["new_plays"]) for r in data["auto"]] == [("101", 2), ("102", 1)]
    done = hist._call(apply_plays[0], apply_plays[1], **apply_plays[2])
    assert done.json()["data"]["new_plays"] == 3, done.text
    assert routes.stored["101"] == 7
    # and the id is really asked for: the same call for another stick is refused
    assert hist._call(diff[0], diff[1], params=diff[2]["params"] | {"device_id": "X"}).is_error


def test_plays_of_a_folder_stick_need_no_scan_hit(scan, played: Path, routes) -> None:
    scan.clear()
    _profile("F", played)
    _, diff, apply_plays, _ = _play_calls(played, "F")

    assert hist._call(diff[0], diff[1], **diff[2]).status_code == 200
    assert hist._call(apply_plays[0], apply_plays[1], **apply_plays[2]).status_code == 200
    assert routes.stored["101"] == 7
    assert hist._call(diff[0], diff[1], params=diff[2]["params"] | {"device_id": "X"}).is_error


@pytest.mark.parametrize("call", [1, 3])
def test_an_xml_outside_the_stick_is_refused(
    call: int, roots, played: Path, routes, tmp_path: Path
) -> None:
    other = tmp_path / "stick-2.xml"
    other.write_text("<DJ_PLAYLISTS/>", encoding="utf-8")
    counts = dict(routes.stored)
    method, url, kw = _play_calls(played, "B")[call]
    next(iter(kw.values()))["usb_xml_path"] = str(other)

    r = hist._call(method, url, **kw)

    assert r.status_code == 400, r.text
    assert other.read_text(encoding="utf-8") == "<DJ_PLAYLISTS/>"
    assert routes.stored == counts


@pytest.mark.parametrize("spelling", ["Q:\\", "Q:/", "q:/"])
def test_plays_use_the_profile_of_the_mounted_stick(spelling: str, scan, library) -> None:
    """Both sticks were on Q: at some time; the scan says which one is there now."""
    _profile("A", "Q:")
    _profile("B", "Q:")
    assert uph._matcher(Path(spelling), library).profile == {}

    scan.append(_dev("B", "Q:"))
    UsbDetector._scan_cache = None
    assert uph._matcher(Path(spelling), library).profile["device_id"] == "B"

    scan[:] = [_dev("C", "Q:"), _dev("A", "R:")]
    UsbDetector._scan_cache = None
    assert uph._matcher(Path(spelling), library).profile == {}


# --- contents ----------------------------------------------------------------


def test_contents_of_two_sticks_with_one_id_are_refused(scan, tmp_path: Path, auth_token) -> None:
    root = _stick(tmp_path / "E", "A")
    scan.append(_dev("A", root))
    one = _request(auth_token, "GET", "/api/usb/A/contents", None)
    assert one.json()["tracks"]["library_one_status"] != "not_found"
    none = _request(auth_token, "GET", "/api/usb/X/contents", None)
    assert none.json()["tracks"]["library_one_status"] == "not_found"

    scan.append(_dev("A", _stick(tmp_path / "F", "image")))
    UsbDetector._scan_cache = None
    two = _request(auth_token, "GET", "/api/usb/A/contents", None)

    assert (two.status_code, two.json()["detail"]) == (409, str(DuplicateStickIdError()))


# --- the stick changes during a sync -----------------------------------------

_ID = hashlib.md5(b"1").hexdigest()[:12]
_STOPPED = (
    "Stick 'KL' was removed or replaced during the sync. "
    "The sync was stopped; plug it in again and sync once more."
)


class _Drive:
    """The volume on the engine's drive."""

    def __init__(self) -> None:
        self.volume = {"label": "KL", "serial": 1, "filesystem": "FAT32"}
        self.asked = 0

    def read(self, _drive: str) -> dict:
        self.asked += 1
        return self.volume


@pytest.fixture
def drive(monkeypatch) -> _Drive:
    out = _Drive()
    monkeypatch.setattr(UsbDetector, "_get_volume_info", staticmethod(out.read))
    return out


def _engine(lab: same.Lab) -> tuple[UsbSyncEngine, dict]:
    engine = lab.engine()
    profile = {"device_id": _ID, "drive": str(lab.stick), "label": "KL"}
    engine.expected_stick = profile
    return engine, profile


def _fill(lab: same.Lab, tracks: int = 7) -> Path:
    """Tracks to copy and the baseline of an earlier metadata sync."""
    for n in range(1, tracks + 1):
        lab.add(str(n), f"{n}.mp3", f"{n}".encode() * 50, title=f"Title {n}")
    baseline = lab.stick / "PIONEER" / BASELINE_NAME
    baseline.parent.mkdir(parents=True)
    baseline.write_text("{}", encoding="utf-8")
    return baseline


def _written(stick: Path) -> dict[str, bytes | None]:
    """Without the lock, and the database SQLite still closes."""
    skip = ("PIONEER/rekordbox/exportLibrary.db", ".rbep_sync_lock")
    return {k: v for k, v in _tree(stick).items() if not k.startswith(skip)}


def _swap_at(events, drive: _Drive, stick: Path, hit: Callable[[dict], bool], volume: dict):
    """Runs the sync, puts another volume on the drive at the first event `hit` takes."""
    before, seen = None, []
    for event in events:
        seen.append(event)
        if before is None and hit(event):
            before = _written(stick)
            drive.volume = volume
    assert before is not None, [e.get("stage") for e in seen]
    return before, seen


OTHER = {"label": "B", "serial": 2, "filesystem": "FAT32"}
GONE = {"label": "USB Drive", "serial": 0, "filesystem": ""}


@pytest.mark.parametrize("volume", [OTHER, GONE], ids=["other stick", "pulled"])
@pytest.mark.parametrize(
    "point",
    ["Preparing", "Writing OneLibrary", "Writing playlist tree", "Writing Legacy XML"],
)
@pytest.mark.parametrize("kind", ["collection", "playlists"])
def test_a_sync_stops_when_the_stick_changes(
    kind: str, point: str, volume: dict, lab, roots, drive: _Drive
) -> None:
    baseline = _fill(lab)
    engine, profile = _engine(lab)
    run = (
        engine.sync_collection(profile)
        if kind == "collection"
        else engine.sync_playlists(profile, ["p"])
    )
    if point == "Writing Legacy XML" and kind == "playlists":
        point = "Starting Legacy XML"

    before, events = _swap_at(
        run, drive, lab.stick, lambda e: e["message"].startswith(point), volume
    )

    assert (events[-1]["stage"], events[-1]["message"]) == ("error", _STOPPED)
    assert _written(lab.stick) == before
    assert not (lab.stick / "PIONEER" / "rekordbox.xml").exists()
    assert baseline.exists() is (point == "Preparing")


class _OpenDb:
    """The open exportLibrary.db: its n-th track write swaps the stick, and fails if `dead`."""

    def __init__(self, db: Any, swap: Callable[[], None], at: int, dead: bool) -> None:
        self._db, self._swap, self._at, self._dead = db, swap, at, dead
        self._writes = 0

    def __getattr__(self, name: str) -> Any:
        return getattr(self._db, name)

    def update_content(self, row: Any) -> None:
        self._writes += str(row.title).startswith("Title ")  # not the empty rows added first
        if self._writes == self._at:
            self._swap()
        if self._dead and self._writes >= self._at:
            raise OSError("disk I/O error")
        self._db.update_content(row)


@pytest.mark.parametrize("at", [7, 20], ids=["track 7", "last track"])
@pytest.mark.parametrize("dead", [False, True], ids=["db still open", "db fails"])
def test_a_sync_writes_no_track_after_the_swapped_one(
    dead: bool, at: int, lab, roots, drive: _Drive, monkeypatch
) -> None:
    """A pull can break the open database: each track fails then, and none is reported."""
    baseline = _fill(lab, 20)
    engine, profile = _engine(lab)
    open_db = usb_one_library.rbox.OneLibrary
    pruned: list[Path] = []

    def swap() -> None:
        drive.volume = OTHER

    monkeypatch.setattr(
        usb_one_library,
        "rbox",
        SimpleNamespace(OneLibrary=lambda path: _OpenDb(open_db(path), swap, at, dead)),
    )
    monkeypatch.setattr(
        usb_one_library.usb_artwork, "prune_artwork", lambda root, *_: pruned.append(root)
    )

    events = list(engine.sync_collection(profile))

    assert (events[-1]["stage"], events[-1]["message"]) == ("error", _STOPPED)
    assert len(list((lab.stick / "Contents").rglob("*.mp3"))) == at
    assert pruned == []
    assert not (lab.stick / "PIONEER" / "rekordbox.xml").exists()
    assert not baseline.exists()


@pytest.mark.parametrize("step", ["_write_playlists", "_write_pdb_from_db"])
def test_a_swap_during_the_last_steps_leaves_the_other_stick_alone(
    step: str, lab, roots, drive: _Drive, monkeypatch
) -> None:
    """Without the old format its files are deleted; the database is opened once more."""
    _fill(lab)
    engine, profile = _engine(lab)
    write_pdb = step == "_write_pdb_from_db"
    monkeypatch.setattr(
        UsbProfileManager, "get_settings", lambda: {"usb_write_legacy_pdb": write_pdb}
    )
    writer = usb_one_library.OneLibraryUsbWriter
    pdb = lab.stick / "PIONEER" / "rekordbox" / "export.pdb"
    reopened: list[bool] = []

    def swap(_self, *_args) -> None:
        drive.volume = OTHER
        pdb.write_bytes(b"of the other stick")

    monkeypatch.setattr(writer, step, swap)
    monkeypatch.setattr(writer, "_reopen_for_recovery", lambda _self: reopened.append(True))

    events = list(engine.sync_collection(profile))

    assert (events[-1]["stage"], events[-1]["message"]) == ("error", _STOPPED)
    assert pdb.read_bytes() == b"of the other stick"
    assert reopened == []


def test_a_legacy_sync_stops_between_two_files(lab, roots, drive: _Drive, monkeypatch) -> None:
    """Only the XML writer runs, so it copies the audio itself."""
    _fill(lab)
    engine, profile = _engine(lab)
    copy = UsbSyncEngine._copy_into_stick

    def swap_after_three(self, src: Path, dest: Path) -> bool:
        done = copy(self, src, dest)
        if len(lab.copied) == 3:
            drive.volume = OTHER
        return done

    monkeypatch.setattr(UsbSyncEngine, "_copy_into_stick", swap_after_three)

    events = list(engine.sync_collection(profile, ["library_legacy"]))

    assert (events[-1]["stage"], events[-1]["message"]) == ("error", _STOPPED)
    assert len(lab.copied) == 5
    assert not (lab.stick / "PIONEER" / "rekordbox.xml").exists()


@pytest.mark.parametrize("point", ["Comparing library", "Flushing", "Legacy: Flushing"])
def test_a_metadata_sync_stops_when_the_stick_changes(
    point: str, lab, roots, drive: _Drive
) -> None:
    _fill(lab)
    engine, profile = _engine(lab)
    assert list(engine.sync_collection(profile))[-1]["stage"] == "complete"
    lab.tracks[0]["title"] = "Renamed"
    engine, profile = _engine(lab)
    point = "Legacy: Flushing" if "Flush" in point else point

    before, events = _swap_at(
        engine.sync_metadata(profile),
        drive,
        lab.stick,
        lambda e: e["message"].startswith(point),
        OTHER,
    )

    assert (events[-1]["stage"], events[-1]["message"]) == ("error", _STOPPED)
    assert _written(lab.stick) == before


def test_a_sync_of_the_right_stick_and_of_a_folder(lab, monkeypatch, drive: _Drive) -> None:
    """The stick that stays is checked and finished; a folder stick is never asked."""
    _fill(lab)
    engine, profile = _engine(lab)
    drive.volume = OTHER
    engine.check_stick()
    assert list(engine.sync_collection(profile))[-1]["stage"] == "complete"
    assert drive.asked == 0

    monkeypatch.setattr(usb_manager, "_is_folder_path", lambda _drive: False)
    drive.volume = {"label": "KL", "serial": 1, "filesystem": "FAT32"}
    engine, profile = _engine(lab)
    assert list(engine.sync_collection(profile))[-1]["stage"] == "complete"
    assert drive.asked > 5
