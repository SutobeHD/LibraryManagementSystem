"""A download whose library import failed: truthful status, and a retry imports it.

Before: the task said "Completed", the registry said 'analyzed' without a library id,
and every later download request of the track was skipped as a duplicate, so the file
never reached the library (seen live with Rekordbox running). The analysis thread runs
for real with analysis, import and ANLZ stubbed; the registry SQL is real.
"""

from __future__ import annotations

import sys
import time
import types
from pathlib import Path

import pytest

from app import download_registry, services
from app import soundcloud_downloader as dl

SC_ID = "4242"


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setattr(download_registry, "_REGISTRY_DB", tmp_path / "download_registry.db")
    download_registry.init_registry()
    engine = types.ModuleType("app.analysis_engine")
    engine.run_full_analysis = lambda path, **_kw: {"bpm": 126.0, "key": "8A", "status": "ok"}
    monkeypatch.setitem(sys.modules, "app.analysis_engine", engine)
    imports: list[Path] = []
    state = {"fail": "database is locked"}

    def process_import(file_path, analysis_result=None):
        imports.append(Path(file_path))
        if state["fail"]:
            raise RuntimeError(state["fail"])
        return "5099", analysis_result

    monkeypatch.setattr(services.ImportManager, "process_import", staticmethod(process_import))
    downloader = dl.SoundCloudDownloader()
    monkeypatch.setattr(downloader, "_write_companion_anlz", lambda *_a: None)
    audio = tmp_path / "Artist" / "Track.aiff"
    audio.parent.mkdir()
    audio.write_bytes(b"FORM" + b"\0" * 4096)
    return downloader, audio, imports, state


def _wait(downloader: dl.SoundCloudDownloader, task_id: str, ends: set[str]) -> dict:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        task = downloader.get_task_status(task_id) or {}
        if task.get("status") in ends:
            return task
        time.sleep(0.02)
    raise AssertionError(f"task {task_id} stuck at {downloader.get_task_status(task_id)}")


def _downloaded(audio: Path) -> None:
    download_registry.register_download(
        sc_track_id=SC_ID,
        title="Track",
        artist="Artist",
        file_path=audio,
        file_format="aiff",
        status="downloaded",
    )


def _request(downloader, calls=None) -> str:
    return downloader.download_track(
        sc_track_id=SC_ID,
        sc_permalink_url="https://soundcloud.com/artist/track",
        title="Track",
        artist="Artist",
        downloadable=False,
        on_complete=(lambda *a: calls.append(a)) if calls is not None else None,
    )


def test_a_failed_import_is_not_completed_and_a_new_request_imports_the_file(env) -> None:
    downloader, audio, imports, state = env
    _downloaded(audio)
    downloader.tasks["t1"] = {"id": "t1", "sc_track_id": SC_ID, "stage_history": []}

    downloader._trigger_analysis_async(SC_ID, audio, None, task_id="t1")
    task = _wait(downloader, "t1", {"Completed", "Import Failed", "Analysis Failed"})

    assert task["status"] == "Import Failed"
    assert "database is locked" in task["error"]
    assert "Completed" not in [s["stage"] for s in task["stage_history"]]
    row = download_registry.get_record(SC_ID)
    assert (row["status"], row["local_track_id"], row["bpm"]) == ("import_failed", None, 126.0)
    assert download_registry.is_already_downloaded(SC_ID)  # no second network download

    # Rekordbox closed: the same download request now imports the file on disk.
    state["fail"] = None
    calls: list[tuple] = []
    retry = _request(downloader, calls)
    task = _wait(downloader, retry, {"Completed", "Import Failed", "Analysis Failed"})

    assert task["status"] == "Completed" and task["import_retry"] is True
    assert task["local_track_id"] == "5099"
    assert imports == [audio, audio]
    assert calls == [(retry, True, None)]
    row = download_registry.get_record(SC_ID)
    assert (row["status"], row["local_track_id"]) == ("analyzed", "5099")

    # Imported now: the next request is the ordinary duplicate skip.
    skip = _request(downloader)
    assert downloader.get_task_status(skip)["status"] == "Skipped"
    assert imports == [audio, audio]


def test_a_crashed_analysis_frees_the_track_for_a_retry(env, monkeypatch) -> None:
    downloader, audio, imports, state = env
    state["fail"] = None
    _downloaded(audio)

    def boom(path, **_kw):
        raise ValueError("corrupt frame")

    monkeypatch.setattr(sys.modules["app.analysis_engine"], "run_full_analysis", boom)
    row_when_shown: list[str] = []
    update_task = downloader._update_task

    def spy(task_id, **fields):
        if fields.get("status") == "Analysis Failed":
            row_when_shown.append(download_registry.get_record(SC_ID)["status"])
        return update_task(task_id, **fields)

    monkeypatch.setattr(downloader, "_update_task", spy)
    downloader.tasks["t1"] = {"id": "t1", "sc_track_id": SC_ID, "stage_history": []}
    downloader._trigger_analysis_async(SC_ID, audio, None, task_id="t1")
    task = _wait(downloader, "t1", {"Completed", "Import Failed", "Analysis Failed"})

    assert task["status"] == "Analysis Failed"
    # Free before the failure is visible: a retry in that gap was skipped as a duplicate.
    assert row_when_shown == ["import_failed"]
    assert download_registry.get_record(SC_ID)["status"] == "import_failed"
    assert dl._import_retry_file(download_registry.get_record(SC_ID)) == audio
    assert imports == []


def test_a_retry_of_a_file_already_in_the_library_links_it(env, monkeypatch) -> None:
    """An earlier attempt got the row in and failed after it: "already exists" is done."""
    import app.database as database

    downloader, audio, _imports, state = env
    state["fail"] = f"Track already exists in Rekordbox: {audio.name}"
    library = types.SimpleNamespace(tracks={"7001": {"path": str(audio.absolute())}})
    monkeypatch.setattr(database, "db", library)
    _downloaded(audio)
    downloader.tasks["t1"] = {"id": "t1", "sc_track_id": SC_ID, "stage_history": []}

    downloader._trigger_analysis_async(SC_ID, audio, None, task_id="t1")
    task = _wait(downloader, "t1", {"Completed", "Import Failed", "Analysis Failed"})

    assert (task["status"], task["local_track_id"]) == ("Completed", "7001")
    row = download_registry.get_record(SC_ID)
    assert (row["status"], row["local_track_id"]) == ("analyzed", "7001")


def test_a_lock_failure_is_not_mistaken_for_a_library_track(env, monkeypatch) -> None:
    import app.database as database

    downloader, audio, _imports, _state = env
    other = audio.with_name("Other.aiff")
    monkeypatch.setattr(
        database, "db", types.SimpleNamespace(tracks={"7002": {"path": str(other.absolute())}})
    )
    _downloaded(audio)
    downloader.tasks["t1"] = {"id": "t1", "sc_track_id": SC_ID, "stage_history": []}

    downloader._trigger_analysis_async(SC_ID, audio, None, task_id="t1")
    task = _wait(downloader, "t1", {"Completed", "Import Failed", "Analysis Failed"})

    assert task["status"] == "Import Failed"


def test_an_analysis_cut_off_by_a_restart_is_imported_by_the_next_request(env, monkeypatch) -> None:
    """App closed or backend restarted mid-analysis: the row stayed 'analyzing', and every
    later request was skipped as a duplicate, so the file never reached the library."""
    _old, audio, imports, state = env
    state["fail"] = None
    _downloaded(audio)
    download_registry.register_download(sc_track_id=SC_ID, title="", artist="", status="analyzing")

    download_registry.init_registry()  # the next start: nothing of the dead run is going
    downloader = dl.SoundCloudDownloader()
    monkeypatch.setattr(downloader, "_write_companion_anlz", lambda *_a: None)
    task = _wait(
        downloader,
        _request(downloader),
        {"Completed", "Import Failed", "Analysis Failed", "Skipped"},
    )

    assert (task["status"], task.get("import_retry")) == ("Completed", True)
    assert imports == [audio]
    row = download_registry.get_record(SC_ID)
    assert (row["status"], row["local_track_id"]) == ("analyzed", "5099")


@pytest.mark.parametrize(
    ("status", "local_id", "file_there", "action"),
    [
        ("import_failed", None, True, "import"),
        ("analyzed", None, True, "import"),  # what a failed import left before this fix
        ("import_failed", None, False, "download"),  # file gone: nothing left to import
        ("analyzed", None, False, "download"),
        ("analyzed", "5000", True, "skip"),  # imported: a plain duplicate
        ("analyzed", "5000", False, "skip"),
        ("analyzing", None, True, "skip"),  # in flight here: its own thread imports it
        ("downloading", None, False, "skip"),
        ("failed", None, False, "download"),
    ],
)
def test_what_a_new_request_does_with_the_registry_row(
    env, monkeypatch, status, local_id, file_there, action
) -> None:
    downloader, audio, _imports, _state = env
    if not file_there:
        audio.unlink()
    download_registry.register_download(
        sc_track_id=SC_ID, title="Track", artist="Artist", file_path=audio, status=status
    )
    if local_id:
        download_registry.update_analysis(sc_track_id=SC_ID, local_track_id=local_id)
    # No network, no analysis thread: the gate's choice is all this test reads.
    monkeypatch.setattr(downloader, "_do_download", lambda **_kw: None)
    monkeypatch.setattr(downloader, "_trigger_analysis_async", lambda *_a, **_kw: None)

    task = downloader.get_task_status(_request(downloader))

    if task.get("duplicate"):
        got = "skip"
    elif task.get("import_retry"):
        got = "import"
    else:
        got = "download"
    assert got == action
    expected_row = {"import": "analyzing", "download": "downloading", "skip": status}[action]
    assert download_registry.get_record(SC_ID)["status"] == expected_row


@pytest.mark.parametrize(
    ("status", "local_id", "file_there", "retried"),
    [
        ("import_failed", None, True, True),
        ("analyzed", None, True, True),  # what a failed import left before this fix
        ("analyzed", "5000", True, False),  # imported: a plain duplicate
        # In flight: its own thread may still import. A restart frees a dead run's row
        # (download_registry.recover_interrupted).
        ("analyzing", None, True, False),
        ("downloading", None, True, False),
        ("import_failed", None, False, False),  # file gone: nothing to import
    ],
)
def test_which_rows_are_retried(tmp_path, status, local_id, file_there, retried) -> None:
    audio = tmp_path / "x.aiff"
    if file_there:
        audio.write_bytes(b"FORM")
    row = {"status": status, "local_track_id": local_id, "file_path": str(audio)}

    assert (dl._import_retry_file(row) == audio) is retried
