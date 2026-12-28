"""The library row a DAW render adds must point at the rendered file and carry its name.

PC test 2026-12-01 on a copy of the live library: six /api/audio/render calls left six
master.db rows with FolderPath "exports/daw_render_*.wav" (EXPORT_DIR is "./exports", so
the path was relative and Rekordbox can never find the file) and no title (the row data
said "Name"; live mode reads "Title"). ffmpeg is faked here: it writes the WAV slice the
real command would.

The row is a master.db write: refused with 409 while Rekordbox runs, checked again right
before it is written, and ``track_id`` is only answered for a row that exists. The render
used to return its own "R_<time>" id even when the write had failed.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import subprocess
import wave
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app import main, services
from app.library_format_swap import file_type_for
from app.live_database import LiveRekordboxDB
from app.main import ALLOWED_AUDIO_ROOTS, app
from app.services import AudioEngine

SR = 44100


class _Row:
    """``DjmdContent`` stand-in; the columns rbox ``create_content`` leaves empty."""

    def __init__(self, tid: str) -> None:
        self.id = tid
        self.title = ""
        self.bpm: int | None = None
        self.length: int | None = None
        self.file_type = 0


class _Library:
    """Facade stand-in; ``active_db.db`` plays the rbox handle of live mode."""

    def __init__(self, mode: str = "xml") -> None:
        self.mode = mode
        self.tracks: dict[str, dict[str, Any]] = {}
        self.added: list[dict[str, Any]] = []
        self.rows: dict[str, _Row] = {}  # FolderPath -> master.db row
        self.fail: Exception | None = None
        self.fail_after_create = False
        self.save_ok = True

    @property
    def active_db(self) -> _Library:
        return self

    @property
    def db(self) -> _Library:
        return self

    def get_content_by_path(self, path: str) -> _Row | None:
        return self.rows.get(path)

    def get_content_by_id(self, tid: str) -> _Row | None:
        return next((r for r in self.rows.values() if r.id == tid), None)

    def add_track(self, track_data: dict[str, Any]) -> str:
        if self.fail and not self.fail_after_create:
            raise self.fail
        # rbox keeps forward slashes, a lookup with backslashes finds nothing
        row = self.rows[Path(track_data["path"]).as_posix()] = _Row("4711")
        if self.fail:
            raise self.fail
        row.length = max(1, int(track_data["TotalTime"]))
        row.bpm = round(float(track_data["BPM"]) * 100)
        row.file_type = file_type_for(track_data["path"])
        self.added.append(track_data)
        self.tracks["4711"] = track_data
        return "4711"

    def delete_track(self, tid: str) -> bool:
        return self.tracks.pop(tid, None) is not None

    def save(self) -> bool:
        return self.save_ok


def _fake_ffmpeg(cmd: list[str], **_kw: Any) -> subprocess.CompletedProcess:
    if "-t" in cmd:  # one segment: write its length of stereo 16-bit silence
        frames = round(float(cmd[cmd.index("-t") + 1]) * SR)
        with wave.open(cmd[-1], "wb") as out:
            out.setnchannels(2)
            out.setsampwidth(2)
            out.setframerate(SR)
            out.writeframes(b"\x00" * 4 * frames)
    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")


@pytest.fixture
def library(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Library:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "exports").mkdir()
    monkeypatch.setattr(services, "EXPORT_DIR", Path("./exports"))
    monkeypatch.setattr(services.subprocess, "run", _fake_ffmpeg)
    lib = _Library()
    monkeypatch.setattr(services, "db", lib)
    return lib


def test_render_adds_the_edit_with_absolute_path_and_title(
    library: _Library, tmp_path: Path
) -> None:
    src = tmp_path / "Wavegroß.wav"
    src.write_bytes(b"RIFF")
    cuts = [{"start": 10.0, "end": 20.0}, {"start": 40.0, "end": 45.5}]

    edit = AudioEngine.render_segment(
        str(src), cuts, "Wavegroß (Edit).wav", row_refusal=lambda: None
    )

    assert edit == ("4711", None, "Wavegroß (Edit).wav")
    out = (tmp_path / "exports" / "Wavegroß (Edit).wav").resolve()
    with wave.open(str(out), "rb") as w:
        assert w.getnframes() == round(15.5 * SR)
    [row] = library.added
    assert row["path"] == str(out)
    assert Path(row["path"]).is_absolute()
    assert row["Title"] == "Wavegroß (Edit)"


# --- the route: Rekordbox guard and honest answer ---------------------------------


@pytest.fixture
def source(tmp_path: Path) -> Iterator[Path]:
    root = (tmp_path / "music").resolve()
    root.mkdir()
    src = root / "src.wav"
    src.write_bytes(b"RIFF")
    ALLOWED_AUDIO_ROOTS.append(root)
    try:
        yield src
    finally:
        with contextlib.suppress(ValueError):
            ALLOWED_AUDIO_ROOTS.remove(root)


def _render(source: Path, headers: dict[str, str]) -> httpx.Response:
    body = {
        "source_path": str(source),
        "filename": "src",
        "cuts": [{"start": 0.0, "end": 1.0}],
        "output_name": "edit.wav",
    }

    async def _go() -> httpx.Response:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            return await ac.post("/api/audio/render", json=body, headers=headers)

    return asyncio.run(_go())


def _use(
    monkeypatch: pytest.MonkeyPatch, lib: _Library | SimpleNamespace, *running: bool
) -> list[bool]:
    """``lib`` as the library; ``running`` = what each Rekordbox scan sees, in order."""
    scans: list[bool] = []

    def _scan() -> bool:
        scans.append(running[len(scans)])
        return scans[-1]

    monkeypatch.setattr(services, "db", lib)
    monkeypatch.setattr(main, "db", lib)
    monkeypatch.setattr(main, "_is_rekordbox_running", _scan)
    return scans


@pytest.mark.usefixtures("library")
def test_live_render_refused_while_rekordbox_runs(
    source: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, auth_token: dict[str, str]
) -> None:
    lib = _Library("live")
    _use(monkeypatch, lib, True)

    r = _render(source, auth_token)

    assert r.status_code == 409, r.text
    assert r.json()["detail"] == "Rekordbox is running. Close it before exporting edits."
    assert list((tmp_path / "exports").iterdir()) == []
    assert lib.rows == {}


@pytest.mark.usefixtures("library")
def test_rekordbox_started_during_the_render_keeps_the_file_and_writes_no_row(
    source: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, auth_token: dict[str, str]
) -> None:
    lib = _Library("live")
    scans = _use(monkeypatch, lib, False, True)

    r = _render(source, auth_token)

    assert r.status_code == 200, r.text
    assert r.json()["track_id"] is None
    assert "Rekordbox was started during the export" in r.json()["library_note"]
    assert [p.name for p in (tmp_path / "exports").iterdir()] == ["edit.wav"]
    assert lib.rows == {}
    assert scans == [False, True]


@pytest.mark.usefixtures("library")
def test_live_render_answers_the_id_master_db_gave(
    source: Path, monkeypatch: pytest.MonkeyPatch, auth_token: dict[str, str]
) -> None:
    lib = _Library("live")
    _use(monkeypatch, lib, False, False)

    body = _render(source, auth_token).json()

    assert (body["track_id"], body["library_note"]) == ("4711", None)
    assert len(lib.added) == 1


@pytest.mark.usefixtures("library")
@pytest.mark.parametrize("mode", ["live", "xml"])
def test_failed_row_write_answers_no_id(
    source: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    auth_token: dict[str, str],
    mode: str,
) -> None:
    lib = _Library(mode)
    lib.fail = RuntimeError("database is locked")
    _use(monkeypatch, lib, False, False)

    r = _render(source, auth_token)

    assert r.status_code == 200, r.text
    assert r.json()["track_id"] is None
    assert r.json()["library_note"] == "Not added to the library: database is locked"
    assert (tmp_path / "exports" / "edit.wav").exists()


@pytest.mark.usefixtures("library")
def test_row_created_but_not_filled_is_reported_as_incomplete(
    source: Path, monkeypatch: pytest.MonkeyPatch, auth_token: dict[str, str]
) -> None:
    lib = _Library("live")
    lib.fail, lib.fail_after_create = RuntimeError("artist write failed"), True
    _use(monkeypatch, lib, False, False)

    body = _render(source, auth_token).json()

    assert body["track_id"] == "4711"
    assert "incomplete: artist write failed" in body["library_note"]


class _MasterDb:
    """rbox handle under the real ``LiveRekordboxDB``: hands out copies, like rbox.

    ``fail_from``: the first ``update_content`` call (1 = title, 2 = analysis columns)
    that is refused.
    """

    def __init__(self, fail_from: int | None) -> None:
        self.fail_from = fail_from
        self.updates = 0
        self.row: _Row | None = None
        self.path = ""

    def create_content(self, path: str) -> _Row:
        self.row, self.path = _Row("4711"), Path(path).as_posix()
        return copy.copy(self.row)

    def get_content_by_path(self, path: str) -> _Row | None:
        return copy.copy(self.row) if path == self.path else None

    def get_content_by_id(self, tid: str) -> _Row | None:
        return copy.copy(self.row) if tid == "4711" else None

    def update_content(self, item: _Row) -> None:
        self.updates += 1
        if self.fail_from is not None and self.updates >= self.fail_from:
            raise RuntimeError("database is locked")
        self.row = copy.copy(item)

    def update_content_artist(self, tid: str, name: str) -> None: ...
    def update_content_album(self, tid: str, name: str) -> None: ...
    def update_content_genre(self, tid: str, name: str) -> None: ...


@pytest.mark.usefixtures("library")
@pytest.mark.parametrize(
    ("source_bpm", "fail_from", "note"),
    [
        (127.66, None, None),
        (None, None, None),  # nothing known about the source: BPM is no gap
        (127.66, 2, "length, BPM, file type could not be written."),
        (None, 2, "length, file type could not be written."),
    ],
)
def test_refused_analysis_columns_are_reported(
    source: Path,
    monkeypatch: pytest.MonkeyPatch,
    auth_token: dict[str, str],
    source_bpm: float | None,
    fail_from: int | None,
    note: str | None,
) -> None:
    """The live writer only logs this failure and still returns the id."""
    master = _MasterDb(fail_from)
    monkeypatch.setattr(LiveRekordboxDB, "db", property(lambda self: master))
    live = LiveRekordboxDB("does-not-exist.db")
    live.tracks = {}
    if source_bpm is not None:
        live.tracks["1"] = {"path": str(source), "BPM": source_bpm, "Artist": "A"}
    facade = SimpleNamespace(
        mode="live",
        active_db=live,
        tracks=live.tracks,
        add_track=live.add_track,
        save=lambda: True,
    )
    _use(monkeypatch, facade, False, False)

    body = _render(source, auth_token).json()

    assert body["track_id"] == "4711"
    if note is None:
        assert body["library_note"] is None
        assert (master.row.length, master.row.file_type) == (1, file_type_for("edit.wav"))
    else:
        assert body["library_note"] == (
            f"Added to the library, but its details are incomplete: {note}"
        )
        assert (master.row.title, master.row.length) == ("edit", None)


@pytest.mark.usefixtures("library")
def test_second_export_makes_a_second_file_and_a_second_row(
    source: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, auth_token: dict[str, str]
) -> None:
    lib = _Library("live")
    _use(monkeypatch, lib, False, False, False, False)

    first = _render(source, auth_token).json()
    second = _render(source, auth_token).json()

    assert (first["filename"], second["filename"]) == ("edit.wav", "edit (2).wav")
    assert (first["library_note"], second["library_note"]) == (None, None)
    assert [Path(t["path"]).name for t in lib.added] == ["edit.wav", "edit (2).wav"]
    assert [t["Title"] for t in lib.added] == ["edit", "edit (2)"]
    assert (tmp_path / "exports" / "edit (2).wav").is_file()


@pytest.mark.usefixtures("library")
def test_unsaved_xml_library_takes_the_row_back(
    source: Path, monkeypatch: pytest.MonkeyPatch, auth_token: dict[str, str]
) -> None:
    lib = _Library("xml")
    lib.save_ok = False
    _use(monkeypatch, lib)

    body = _render(source, auth_token).json()

    assert body["track_id"] is None
    assert "could not be saved" in body["library_note"]
    assert lib.tracks == {}


@pytest.mark.usefixtures("library")
def test_xml_mode_never_scans_for_rekordbox(
    source: Path, monkeypatch: pytest.MonkeyPatch, auth_token: dict[str, str]
) -> None:
    lib = _Library("xml")
    scans = _use(monkeypatch, lib)

    r = _render(source, auth_token)

    assert r.status_code == 200, r.text
    assert r.json()["track_id"] == "4711"
    assert scans == []
