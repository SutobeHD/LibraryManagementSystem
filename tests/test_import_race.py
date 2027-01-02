"""An import adds a library row while another thread walks ``db.tracks``.

``db.tracks`` is the backend's own dict. The known-check of an import resolves
paths while it loops over it, which lets other threads run: a second import
(folder watcher, SoundCloud download, drop) that added its row meanwhile ended
the loop with ``RuntimeError: dictionary changed size during iteration``. The
file was then not imported, and a dropped one stayed "Queued" for ever.

No threads and no sleeps play the second writer here: the row is added from
inside the loop, by the resolve stand-in or by the row the loop looks at.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import BackgroundTasks

from app import database, import_tracker, main, rekordbox_bridge, services
from app.analysis_db_writer import AnalysisDBWriter
from app.artist_store import attribution, catalogue
from app.external_track_match import LocalTrackIndex
from app.library_source import LiveLibrarySource, XmlLibrarySource
from app.live_database import LiveRekordboxDB

ROWS = 20


class _GrowingResolve:
    """``_resolve_cached`` stand-in: every call adds a row, as another import would."""

    def __init__(self, tracks: dict[str, Any]) -> None:
        self.tracks = tracks
        self.added = 0

    def __call__(self, p: str) -> str:
        self.added += 1
        self.tracks[f"other-{self.added}"] = {"path": f"/other/{self.added}.mp3"}
        return p

    def cache_clear(self) -> None:
        pass


@pytest.fixture
def library(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    lib = SimpleNamespace(tracks={f"t{i}": {"path": f"/lib/{i}.mp3"} for i in range(ROWS)})
    monkeypatch.setattr(main, "db", lib)
    monkeypatch.setattr(import_tracker, "_TASKS", {})
    return lib


@pytest.fixture
def growing(library: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> _GrowingResolve:
    stand_in = _GrowingResolve(library.tracks)
    monkeypatch.setattr(main, "_resolve_cached", stand_in)
    return stand_in


def _drop(files: list[Path], headers: dict[str, str]) -> dict[str, dict[str, Any]]:
    """Drop ``files``, wait for the import thread, return the tasks by file name."""

    async def _go() -> httpx.Response:
        transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            body = {"paths": [str(f) for f in files]}
            return await ac.post("/api/library/import-paths", json=body, headers=headers)

    r = asyncio.run(_go())
    assert r.status_code == 200, r.text
    for t in threading.enumerate():
        if t.name == "drop-import":
            t.join(timeout=60)
            assert not t.is_alive()
    return {Path(t["file_path"]).name: t for t in import_tracker.get_all().values()}


@pytest.fixture
def dropped(tmp_path: Path) -> list[Path]:
    files = [tmp_path / "drop" / f"f{i}.mp3" for i in range(3)]
    files[0].parent.mkdir()
    for f in files:
        f.write_bytes(b"not really audio")
    return files


@pytest.fixture
def imported(library: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    names: list[str] = []

    def process_import(fp: Path) -> tuple[str, dict[str, Any]]:
        names.append(Path(fp).name)
        library.tracks[f"new-{len(names)}"] = {"path": str(fp)}
        return f"new-{len(names)}", {}

    monkeypatch.setattr(main.ImportManager, "process_import", staticmethod(process_import))
    return names


# --- the known-check ---------------------------------------------------------


def test_known_paths_while_rows_are_added(growing: _GrowingResolve) -> None:
    paths = main._track_paths_snapshot()
    assert {f"/lib/{i}.mp3" for i in range(ROWS)} <= paths
    assert growing.added == ROWS


def test_track_id_while_rows_are_added(growing: _GrowingResolve) -> None:
    last = Path(f"/lib/{ROWS - 1}.mp3")
    growing.tracks[f"t{ROWS - 1}"]["path"] = str(last)
    assert main._track_id_for_path(last) == f"t{ROWS - 1}"
    assert main._track_id_for_path(Path("/lib/none.mp3")) is None


def test_a_row_added_during_one_check_is_known_to_the_next(growing: _GrowingResolve) -> None:
    main._track_paths_snapshot()
    assert "/other/1.mp3" in main._track_paths_snapshot()


def test_known_check_with_streaming_tracks_hidden(monkeypatch: pytest.MonkeyPatch) -> None:
    """With ``hide_streaming`` on, ``db.tracks`` itself loops over the backend's dict."""
    tracks: dict[str, Any] = {}
    tracks.update({f"t{i}": _GrowingRow(tracks, path=f"/lib/{i}.mp3") for i in range(ROWS)})
    kept = database.RekordboxDB._strip_streaming(tracks)
    assert list(kept) == [f"t{i}" for i in range(ROWS)]


# --- drop import -------------------------------------------------------------


def test_drop_imports_every_file_while_rows_are_added(
    growing: _GrowingResolve,
    dropped: list[Path],
    imported: list[str],
    auth_token: dict[str, str],
) -> None:
    tasks = _drop(dropped, auth_token)
    assert imported == ["f0.mp3", "f1.mp3", "f2.mp3"]
    assert [tasks[f.name]["status"] for f in dropped] == ["Completed"] * 3


@pytest.mark.parametrize(
    ("error", "reason"),
    [(RuntimeError("library went away"), "library went away"), (KeyError(), "KeyError")],
)
@pytest.mark.parametrize("broken", ["_known_import_path", "_track_id_for_path"])
def test_drop_whose_known_check_raises_ends_as_failed(
    broken: str,
    error: Exception,
    reason: str,
    library: SimpleNamespace,
    dropped: list[Path],
    imported: list[str],
    auth_token: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """f1 is the broken one: it says why, and the files around it are imported."""
    library.tracks["known-f1"] = {"path": str(dropped[1])}
    real: Callable[..., Any] = getattr(main, broken)

    def check(path: Path, *args: Any) -> Any:
        if path.name == "f1.mp3":
            raise error
        return real(path, *args)

    monkeypatch.setattr(main, broken, check)
    with caplog.at_level("INFO", logger=main.logger.name):
        tasks = _drop(dropped, auth_token)

    assert (tasks["f1.mp3"]["status"], tasks["f1.mp3"]["error"]) == ("Failed", reason)
    assert tasks["f1.mp3"]["progress"] == 100
    assert imported == ["f0.mp3", "f2.mp3"]
    assert tasks["f0.mp3"]["status"] == tasks["f2.mp3"]["status"] == "Completed"
    assert "import-paths complete: imported=2 skipped=1" in caplog.text


# --- requests answered while an import adds rows -------------------------------


class _GrowingRow(dict):
    """A track row: whoever reads a field of it finds one more row in the library."""

    def __init__(self, tracks: dict[str, Any], **fields: Any) -> None:
        super().__init__(fields)
        self.tracks = tracks

    def get(self, key: str, default: Any = None) -> Any:
        self.tracks[f"other-{len(self.tracks)}"] = {}
        return super().get(key, default)


@pytest.fixture
def growing_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Three equal tracks in a library that grows with every field read."""
    tracks: dict[str, Any] = {}
    song = tmp_path / "outside" / "a.mp3"
    song.parent.mkdir()
    song.write_bytes(b"x")
    fields = {"Title": "A", "Artist": "B", "Label": "L", "Album": "C", "BPM": 0}
    fields["path"] = str(song.resolve())
    tracks.update({f"t{i}": _GrowingRow(tracks, **fields) for i in range(3)})
    folders = [
        {"ID": "1", "Name": "Auto Playlists", "Type": "0", "ParentID": "ROOT"},
        {"ID": "2", "Name": "By Label", "Type": "0", "ParentID": "1"},
    ]
    lib = SimpleNamespace(
        tracks=tracks,
        playlists=folders,
        mode="xml",
        song=song,
        writable_track_fields=lambda: set(),
        save=lambda: True,
    )
    for module in (main, services, rekordbox_bridge):
        monkeypatch.setattr(module, "db", lib)
    monkeypatch.setattr(main, "ALLOWED_AUDIO_ROOTS", [])
    return lib


def _import_empty_xml(lib: SimpleNamespace) -> None:
    xml = lib.song.with_name("empty.xml")
    xml.write_text("<DJ_PLAYLISTS><COLLECTION/></DJ_PLAYLISTS>", encoding="utf-8")
    assert rekordbox_bridge.RekordboxBridge.import_library(str(xml))["errors"] == []


def _format_swap_scope(lib: SimpleNamespace) -> None:
    scope = main._FormatSwapScope(kind="path", path=str(lib.song.parent))
    assert main._scope_to_dict(scope)["path"] == str(lib.song.parent.resolve())


REQUESTS: dict[str, Callable[[SimpleNamespace], Any]] = {
    "audio path": lambda lib: main.validate_audio_path(str(lib.song)),
    "insights lost": lambda lib: main.get_lost_tracks(),
    "insights low quality": lambda lib: main.get_low_quality_tracks(BackgroundTasks()),
    "format swap scope": _format_swap_scope,
    "analyze status": lambda lib: main.get_analyze_capabilities(),
    "duplicates": lambda lib: services.LibraryTools.find_duplicates(),
    "label playlists": lambda lib: services.LibraryTools._generate_label_playlists(99),
    "xml source": lambda lib: list(XmlLibrarySource(lib).iter_tracks()),
    "live source": lambda lib: list(LiveLibrarySource(lib).iter_tracks()),
    "xml import": _import_empty_xml,
}


@pytest.mark.parametrize("request_name", REQUESTS)
def test_requests_survive_a_growing_library(request_name: str, growing_db: SimpleNamespace) -> None:
    REQUESTS[request_name](growing_db)
    assert len(growing_db.tracks) > 3  # the library did grow during the loop


# --- the backends' own loops ----------------------------------------------------

_SMART_LIST = (
    '<NODE Id="1" LogicalOperator="1" AutomaticUpdate="1"><CONDITION PropertyName="artist" '
    'Operator="1" ValueUnit="" ValueLeft="B" ValueRight=""/></NODE>'
)

BACKEND_READS: dict[str, Callable[[Any], Any]] = {
    "labels": lambda b: b.get_all_labels()[0]["track_count"],
    "albums": lambda b: b.get_all_albums()[0]["track_count"],
    "tracks by artist": lambda b: len(b.get_tracks_by_artist("art_0")),
    "tracks by label": lambda b: len(b.get_tracks_by_label("lbl_0")),
    "tracks by album": lambda b: len(b.get_tracks_by_album("alb_0")),
}
LIVE_READS: dict[str, Callable[[Any], Any]] = {
    "smart playlist": lambda b: len(b._get_smart_playlist_tracks(_SMART_LIST)),
    "unanalyzed ids": lambda b: len(b.get_unanalyzed_track_ids()),
    "unanalyzed tracks": lambda b: len(AnalysisDBWriter(b).get_unanalyzed_tracks()),
}


def _backend(cls: type, lib: SimpleNamespace) -> Any:
    """A backend of ``cls`` over the growing library, without a file behind it."""
    backend = cls.__new__(cls)
    backend.tracks = lib.tracks
    backend.artists = [{"id": "art_0", "name": "B"}]
    return backend


@pytest.mark.parametrize(
    ("cls", "read"),
    [
        *(
            pytest.param(cls, read, id=f"{cls.__name__}-{name}")
            for cls in (LiveRekordboxDB, database.RekordboxXMLDB)
            for name, read in BACKEND_READS.items()
        ),
        *(pytest.param(LiveRekordboxDB, read, id=name) for name, read in LIVE_READS.items()),
    ],
)
def test_backend_reads_survive_a_growing_library(
    cls: type, read: Callable[[Any], Any], growing_db: SimpleNamespace
) -> None:
    assert read(_backend(cls, growing_db)) == 3
    assert len(growing_db.tracks) > 3


@pytest.mark.parametrize(
    ("cls", "refresh"),
    [(LiveRekordboxDB, "_finalize_ui_metadata"), (database.RekordboxXMLDB, "_extract_metadata")],
)
def test_metadata_refresh_survives_a_growing_library(
    cls: type, refresh: str, growing_db: SimpleNamespace
) -> None:
    """Hardening only: ``refresh_metadata`` and ``add_track`` already share one lock."""
    backend = _backend(cls, growing_db)
    getattr(backend, refresh)()
    assert [(a["name"], a["track_count"]) for a in backend.artists] == [("B", 3)]


def test_missing_artwork_survives_a_growing_library(
    growing_db: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(database.RekordboxDB, "tracks", growing_db.tracks)
    facade = database.RekordboxDB.__new__(database.RekordboxDB)
    assert len(facade.get_tracks_missing_artwork()) == 3


def test_playlist_match_index_survives_a_growing_library(growing_db: SimpleNamespace) -> None:
    """The index holds the rows it started with and says that it is out of date."""
    index = LocalTrackIndex(growing_db.tracks)
    assert index._tids == ["t0", "t1", "t2"]
    assert not index.covers(growing_db.tracks)


class _GrowingId(str):
    """A track id: whoever turns it into text finds one more row in the library."""

    tracks: dict[str, Any]

    def __str__(self) -> str:
        self.tracks[f"other-{len(self.tracks)}"] = {}
        return str.__str__(self)


def test_artist_catalogue_survives_a_growing_library() -> None:
    tracks: dict[str, Any] = {}
    for i in range(3):
        tid = _GrowingId(f"t{i}")
        tid.tracks = tracks
        tracks[tid] = {"Title": "A"}
    assert len(list(catalogue._iter_local(tracks))) == 3
    assert len(tracks) > 3


def test_artist_attribution_survives_a_growing_library(growing_db: SimpleNamespace) -> None:
    for i, row in enumerate(list(growing_db.tracks.values())):
        row["id"] = f"t{i}"
    assert sorted(attribution._library_tracks(growing_db)) == ["t0", "t1", "t2"]
    assert len(growing_db.tracks) > 3
