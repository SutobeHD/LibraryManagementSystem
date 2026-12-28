"""Opening an XML library: a mode switch that loads nothing, and songs that wait for a library.

``POST /api/library/mode`` always read ``rekordbox.xml`` first, about 30 s for 265 MB, although
the start screen opens another file right after it. The UI gave up after 10 s.

While the library file was not open, an import ran the whole analysis and then failed, and the
folder watcher looked at the song again only at the next start of the app.
"""

from __future__ import annotations

import asyncio
import threading
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException

from app import folder_watcher, import_tracker, main, services
from app.database import LibraryNotOpen, RekordboxDB
from app.folder_watcher import FolderWatcher
from app.quality_audit import store


def _library(path: Path, *tracks: str) -> bytes:
    root = ET.Element("DJ_PLAYLISTS", Version="1.0.0")
    collection = ET.SubElement(root, "COLLECTION", Entries=str(len(tracks)))
    for i, name in enumerate(tracks, 1):
        ET.SubElement(
            collection,
            "TRACK",
            TrackID=str(i),
            Name=name,
            Location=f"file://localhost/C:/m/{i}.mp3",
        )
    ET.SubElement(ET.SubElement(root, "PLAYLISTS"), "NODE", Name="ROOT", Type="0")
    ET.ElementTree(root).write(path, encoding="utf-8")
    return path.read_bytes()


def _until(done: Callable[[], bool], timeout: float = 20.0) -> None:
    end = time.monotonic() + timeout
    while not done():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.01)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The backend's folder with a ``rekordbox.xml`` of two tracks in it."""
    folder = tmp_path / "home"
    folder.mkdir()
    monkeypatch.chdir(folder)
    _library(folder / "rekordbox.xml", "One", "Two")
    monkeypatch.setattr(main.SettingsManager, "save", lambda _s: None)
    return folder


@pytest.fixture
def db(home: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[RekordboxDB]:
    """XML mode, nothing loaded yet."""
    db = RekordboxDB()
    db.mode = "xml"
    monkeypatch.setattr(main, "db", db)
    monkeypatch.setattr(services, "db", db)
    yield db
    db.xml_db._discard_pending()


# --- the mode switch --------------------------------------------------------


def test_switch_without_load_reads_no_file(
    db: RekordboxDB, monkeypatch: pytest.MonkeyPatch
) -> None:
    db.mode, db.loaded = "live", True

    def _must_not_run(_path: str) -> bool:
        raise AssertionError("load_xml was called")

    monkeypatch.setattr(db.xml_db, "load_xml", _must_not_run)

    assert main.set_lib_mode(main.DBModeReq(mode="xml", load=False)) == {
        "status": "success",
        "mode": "xml",
    }
    status = main.get_lib_status()
    assert (status["mode"], status["loaded"], status["tracks"]) == ("xml", False, 0)


def test_switch_loads_by_default(db: RekordboxDB) -> None:
    assert main.set_lib_mode(main.DBModeReq(mode="xml")) == {"status": "success", "mode": "xml"}
    assert db.loaded and len(db.tracks) == 2


def test_switch_says_when_the_file_was_not_loaded(db: RekordboxDB, home: Path) -> None:
    (home / "rekordbox.xml").write_text("<DJ_PLAYLISTS><COLL", encoding="utf-8")
    answer = main.set_lib_mode(main.DBModeReq(mode="xml"))
    assert (answer["status"], answer["reason"]) == ("success", "unreadable")
    assert "rekordbox.xml could not be read" in answer["message"]


def test_status_says_that_a_reload_still_fills_the_library(
    db: RekordboxDB, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``loaded`` is still True then: the top bar took the partial count for the final one."""
    assert db.load_library("rekordbox.xml")
    seen: list[dict[str, Any]] = []
    parse = db.xml_db._parse_track

    def _parse_and_ask(*args: Any) -> None:
        parse(*args)
        seen.append(main.get_lib_status())

    monkeypatch.setattr(db.xml_db, "_parse_track", _parse_and_ask)
    assert db.load_library("rekordbox.xml")

    assert [(s["loaded"], s["loading"], s["tracks"]) for s in seen] == [
        (True, True, 1),
        (True, True, 2),
    ]
    status = main.get_lib_status()
    assert (status["loaded"], status["loading"], status["tracks"]) == (True, False, 2)


def test_status_does_not_say_loading_after_a_load_that_raised(
    db: RekordboxDB, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _raise(_path: str) -> bool:
        raise OSError("disk gone")

    monkeypatch.setattr(db.xml_db, "load_xml", _raise)
    with pytest.raises(OSError, match="disk gone"):
        db.load_library("rekordbox.xml")
    assert main.get_lib_status()["loading"] is False


def test_status_between_switch_and_load_is_not_the_other_library(
    db: RekordboxDB, monkeypatch: pytest.MonkeyPatch
) -> None:
    db.mode, db.loaded = "live", True
    seen: list[dict[str, Any]] = []

    def _settings() -> dict[str, Any]:
        seen.append(main.get_lib_status())
        return {}

    monkeypatch.setattr(main.SettingsManager, "load", _settings)
    main.set_lib_mode(main.DBModeReq(mode="xml"))
    assert (seen[0]["mode"], seen[0]["loaded"]) == ("xml", False)
    assert main.get_lib_status()["loaded"] is True


def test_switch_without_load_keeps_the_open_library_and_its_edit(
    db: RekordboxDB, home: Path
) -> None:
    """The library in memory stays bound to its own file; the edit lands there."""
    mine = home / "mine.xml"
    _library(mine, "Mine")
    other = (home / "rekordbox.xml").read_bytes()
    assert db.load_library(str(mine))
    db.xml_db.flush_delay_s = 60.0
    db.xml_db.tracks["1"]["Title"] = "Edited"
    db.xml_db._mark_dirty()
    assert db.xml_db.pending_save

    main.set_lib_mode(main.DBModeReq(mode="xml", load=False))

    assert db.loaded and [t["Title"] for t in db.tracks.values()] == ["Edited"]
    assert db.xml_db.flush()
    assert [t.get("Name") for t in ET.parse(mine).iter("TRACK")] == ["Edited"]
    assert (home / "rekordbox.xml").read_bytes() == other


def test_nothing_is_written_after_a_switch_without_load(db: RekordboxDB, home: Path) -> None:
    before = (home / "rekordbox.xml").read_bytes()
    main.set_lib_mode(main.DBModeReq(mode="xml", load=False))
    with pytest.raises(LibraryNotOpen):
        db.add_track({"Title": "New", "path": "C:/m/new.mp3"})
    assert main.sync_lib() == {"status": "error"}
    assert (home / "rekordbox.xml").read_bytes() == before


# --- a refusal before the analysis ------------------------------------------


@pytest.fixture
def no_analysis(monkeypatch: pytest.MonkeyPatch) -> None:
    def _must_not_run(*_a: Any, **_k: Any) -> dict[str, Any]:
        raise AssertionError("the analysis ran")

    monkeypatch.setattr(services.BeatAnalyzer, "analyze", _must_not_run)


def test_import_is_refused_before_the_analysis(
    db: RekordboxDB, no_analysis: None, tmp_path: Path
) -> None:
    song = tmp_path / "song.mp3"
    song.write_bytes(b"ID3")
    with pytest.raises(ValueError, match=r"rekordbox\.xml is not open"):
        services.ImportManager.process_import(song)


def test_refusal_ends_with_the_open_library(db: RekordboxDB, home: Path) -> None:
    assert "not open" in (db.import_refusal("a.ogg") or "")
    assert main._format_refusal("a.ogg") is None  # not a matter of the format
    assert db.load_library()
    assert db.import_refusal("a.ogg") is None
    db.unload_library()
    assert db.import_refusal("a.mp3")
    (home / "rekordbox.xml").unlink()
    assert db.import_refusal("a.mp3") is None  # no file: the first import starts one


@pytest.mark.parametrize("route", ["import-paths", "scan-folder", "upload"])
def test_import_routes_say_it_at_once(db: RekordboxDB, tmp_path: Path, route: str) -> None:
    with pytest.raises((LibraryNotOpen, HTTPException), match="is not open"):
        if route == "import-paths":
            asyncio.run(main.import_paths(main.ImportPathsReq(paths=[str(tmp_path)])))
        elif route == "scan-folder":
            asyncio.run(main.scan_folder(main.PathRequest(path=str(tmp_path))))
        else:
            asyncio.run(main.import_audio(files=[]))


# --- the folder watcher -----------------------------------------------------


@pytest.fixture
def watched(tmp_path: Path) -> Path:
    folder = tmp_path / "watched"
    folder.mkdir()
    return folder.resolve()


class _App:
    """The app's own watcher (``main._start_folder_watcher``); imports write a real row."""

    def __init__(self, db: RekordboxDB) -> None:
        self.db = db
        self.imported: list[str] = []

    def process_import(self, path: Path) -> str | None:
        reason = self.db.import_refusal(path)
        if reason:
            raise ValueError(reason)
        self.imported.append(path.name)
        return self.db.add_track({"TrackID": path.name, "Title": path.stem, "path": str(path)})

    @property
    def watcher(self) -> FolderWatcher:
        watcher = folder_watcher.get_watcher()
        assert watcher is not None
        return watcher

    def waiting(self) -> int:
        return self.watcher.status()["waiting_for_library"]

    def idle(self) -> None:
        """Every job handed to the watcher so far is done."""
        jobs = [self.watcher._executor.submit(threading.Event().wait, 0.05) for _ in range(2)]
        for job in jobs:
            job.result(timeout=20)


@pytest.fixture
def app(
    db: RekordboxDB, watched: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[_App]:
    app = _App(db)
    monkeypatch.setenv(store.ENV_DB_PATH, str(tmp_path / "store" / "quality.db"))
    store.close()
    monkeypatch.setattr(folder_watcher, "_instance", None)
    monkeypatch.setattr(folder_watcher, "STABILITY_INTERVAL", 0.0)
    monkeypatch.setattr(services.ImportManager, "process_import", staticmethod(app.process_import))
    monkeypatch.setattr(main.SettingsManager, "load", lambda: {"scan_folders": [str(watched)]})
    import_tracker._TASKS.clear()
    yield app
    folder_watcher.shutdown_watcher()
    import_tracker._TASKS.clear()
    store.close()


def _song(folder: Path, name: str) -> Path:
    song = folder / name
    song.write_bytes(b"ID3 " + name.encode())
    return song


def _open_by_mode(home: Path) -> None:
    main.set_lib_mode(main.DBModeReq(mode="xml"))


def _open_by_load(home: Path) -> None:
    assert main.load_lib(main.LoadLibReq(path=str(home / "rekordbox.xml")))["status"] == "success"


def _open_by_new(home: Path) -> None:
    answer = main.create_new_lib(main.NewLibReq(path=str(home / "new.xml")))
    assert answer["status"] == "success"


@pytest.mark.parametrize("open_library", [_open_by_mode, _open_by_load, _open_by_new])
def test_song_found_without_a_library_is_imported_once_it_is_open(
    app: _App, home: Path, watched: Path, open_library: Callable[[Path], None]
) -> None:
    _song(watched, "scan.mp3")
    main._start_folder_watcher()
    _until(lambda: app.waiting() == 1)
    assert import_tracker.get_all() == {}  # may well be in the closed library: no failed task

    late = _song(watched, "late.mp3")
    app.watcher._run_import(str(late))  # what a file event ends in
    [task] = import_tracker.get_all().values()
    assert task["status"] == "Failed" and "is not open" in task["error"]
    assert (app.waiting(), app.imported) == (2, [])

    main.set_lib_mode(main.DBModeReq(mode="xml", load=False))  # opens nothing
    app.idle()
    assert (app.waiting(), app.imported) == (2, [])

    open_library(home)
    _until(lambda: len(app.imported) == 2)
    main._import_waiting_files()  # nothing left
    app.idle()

    assert sorted(app.imported) == ["late.mp3", "scan.mp3"]
    assert app.waiting() == 0
    titles = [t["Title"] for t in app.db.tracks.values()]
    assert titles.count("late") == titles.count("scan") == 1


def test_known_gone_and_unwatched_files_are_not_imported(
    app: _App, home: Path, watched: Path, tmp_path: Path
) -> None:
    second = (tmp_path / "second").resolve()
    second.mkdir()
    gone, known, stays = (_song(watched, n) for n in ("gone.mp3", "known.mp3", "stays.mp3"))
    _song(second, "unwatched.mp3")
    main._start_folder_watcher()
    app.watcher.add(str(second))
    _until(lambda: app.waiting() == 4)

    app.watcher.remove(str(second))
    assert app.waiting() == 3
    gone.unlink()
    _library(home / "rekordbox.xml")
    tree = ET.parse(home / "rekordbox.xml")
    ET.SubElement(
        tree.getroot()[0],
        "TRACK",
        TrackID="7",
        Name="known",
        Location="file://localhost/" + known.as_posix().lstrip("/"),
    )
    tree.write(home / "rekordbox.xml", encoding="utf-8")

    _open_by_load(home)
    _until(lambda: bool(app.imported))
    app.idle()
    assert app.imported == [stays.name]


def _watcher(watched: Path, state: dict[str, bool], importer: Callable[[Path], Any]) -> Any:
    w = FolderWatcher(importer, lambda _p: False, library_closed_callback=lambda: state["closed"])
    w._observers[str(watched)] = _NoObserver()  # type: ignore[assignment]
    return w


class _NoObserver:
    def stop(self) -> None: ...
    def join(self, timeout: float | None = None) -> None: ...
    def is_alive(self) -> bool:
        return True


def test_other_failures_are_not_tried_again(watched: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(folder_watcher, "STABILITY_INTERVAL", 0.0)
    tried: list[Path] = []

    def _fails(path: Path) -> None:
        tried.append(path)
        raise RuntimeError("Audio analysis failed")

    song = _song(watched, "bad.mp3")
    w = _watcher(watched, {"closed": False}, _fails)
    w._run_import(str(song))
    w._initial_scan(watched)
    w.library_opened()
    assert len(tried) == 2 and w.status()["waiting_for_library"] == 0
    w.stop()


@pytest.mark.parametrize("source", ["event", "waiting list"])
def test_library_that_opens_during_the_refusal_is_not_missed(
    watched: Path, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    """Refused, then a library opens just before the file is put on the waiting list.

    The first worker is held until the second one is through with the list: the second one
    leaves out files a worker still has in hand, and nobody else looks at them again.
    """
    monkeypatch.setattr(folder_watcher, "STABILITY_INTERVAL", 0.0)
    monkeypatch.setattr(folder_watcher, "DEBOUNCE_SECONDS", 0.01)
    state = {"closed": False}
    calls: list[Path] = []
    done: list[Path] = []
    list_done = threading.Event()

    def _import(path: Path) -> None:
        calls.append(path)
        if len(calls) == 1:
            state["closed"] = True
            raise ValueError("not open")
        done.append(path)

    song = _song(watched, "song.mp3")
    w = _watcher(watched, state, _import)
    wait_for_library, import_waiting = w._wait_for_library, w._import_waiting

    def _opens_first(path: Path) -> None:
        state["closed"] = False
        wait_for_library(path)
        assert list_done.wait(10)

    def _import_waiting(keys: list[str]) -> None:
        import_waiting(keys)
        list_done.set()

    monkeypatch.setattr(w, "_wait_for_library", _opens_first)
    monkeypatch.setattr(w, "_import_waiting", _import_waiting)
    if source == "event":
        w._enqueue(song)
    else:
        w._waiting[str(song)] = None
        w.library_opened()
    assert list_done.wait(10)
    assert done == [song]
    assert w.status()["waiting_for_library"] == 0
    w.stop()


def test_waiting_list_is_bounded_and_ends_with_stop(
    watched: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(folder_watcher, "MAX_WAITING", 3)
    done: list[Path] = []
    state = {"closed": True}
    w = _watcher(watched, state, done.append)
    for i in range(5):
        _song(watched, f"{i}.mp3")
    w._initial_scan(watched)
    w._initial_scan(watched)  # the same files again
    assert w.status()["waiting_for_library"] == 3
    w.stop()
    state["closed"] = False
    w.library_opened()
    assert done == [] and w.status()["waiting_for_library"] == 0
