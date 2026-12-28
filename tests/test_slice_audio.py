"""Preview slices in ``exports/``: they go away again, the user's own files never do."""

import os
import re
import subprocess
import time
from pathlib import Path

import pytest

from app import services
from app.services import AudioEngine


@pytest.fixture
def exports(tmp_path, monkeypatch) -> Path:
    folder = tmp_path / "exports"
    folder.mkdir()
    monkeypatch.setattr(services, "EXPORT_DIR", folder)
    monkeypatch.setattr(AudioEngine, "check_ffmpeg", staticmethod(lambda: True))
    return folder


@pytest.fixture
def source(tmp_path) -> str:
    path = tmp_path / "track.wav"
    path.write_bytes(b"RIFF")
    return str(path)


def _ffmpeg(monkeypatch, outcome) -> None:
    def _run(cmd, **kwargs):
        Path(cmd[-1]).write_bytes(b"part of a file")
        if isinstance(outcome, Exception):
            raise outcome
        return subprocess.CompletedProcess(cmd, outcome, "", "ffmpeg says no")

    monkeypatch.setattr(services.subprocess, "run", _run)


def _aged(path: Path, age_s: float) -> Path:
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(b"x")
    then = time.time() - age_s
    os.utime(path, (then, then))
    return path


def test_two_slices_in_the_same_millisecond_get_two_files(exports, source, monkeypatch):
    _ffmpeg(monkeypatch, 0)
    monkeypatch.setattr(services.time, "time", lambda: 1_790_000_000.0)
    paths = {AudioEngine.slice_audio(source, 0, 1) for _ in range(2)}
    assert len(paths) == 2
    for path in paths:
        assert Path(path).parent == exports
        assert re.fullmatch(r"slice_1790000000000_[0-9a-f]{8}\.wav", Path(path).name)


def test_old_slices_go_and_everything_else_stays(exports, source, monkeypatch):
    _ffmpeg(monkeypatch, 0)
    day = 86_400
    gone = [
        _aged(exports / "slice_1790000000000.wav", day),  # name of older versions
        _aged(exports / "slice_1790000000000_0a1b2c3d.wav", day),
    ]
    kept = [
        _aged(exports / "slice_1790000000001_0a1b2c3d.wav", 60),
        _aged(exports / "slice of life.wav", day),
        _aged(exports / "slice_2.wav", day),
        _aged(exports / "slice_1790000000000.mp3", day),
        _aged(exports / "my slice_1790000000000.wav", day),
        _aged(exports / "sub" / "slice_1790000000000.wav", day),
    ]
    new = Path(AudioEngine.slice_audio(source, 0, 1))
    assert not any(p.exists() for p in gone)
    assert all(p.exists() for p in [*kept, new])


@pytest.mark.parametrize("outcome", [1, OSError("ffmpeg gone")])
def test_a_failed_slice_leaves_no_partial_file(exports, source, monkeypatch, outcome):
    _ffmpeg(monkeypatch, outcome)
    with pytest.raises((RuntimeError, OSError)):
        AudioEngine.slice_audio(source, 0, 1)
    assert list(exports.iterdir()) == []


def test_the_start_clears_what_a_crash_left_behind(exports, tmp_path, monkeypatch):
    main = pytest.importorskip("app.main")
    import asyncio
    import tempfile

    async def _no_scheduler() -> None:
        return None

    temp = tmp_path / "temp"
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    monkeypatch.setattr(main, "MUSIC_DIR", tmp_path / "none")
    monkeypatch.setattr(main.download_registry, "init_registry", lambda: None)
    monkeypatch.setattr(main.db, "load_library", lambda: None)
    monkeypatch.setattr(main, "_start_folder_watcher", lambda: None)
    monkeypatch.setattr(main, "_artist_sync_scheduler", _no_scheduler)
    monkeypatch.setattr(main, "_artist_sync_task", None)
    day = 86_400
    gone = [
        _aged(exports / "slice_1790000000000_0a1b2c3d.wav", day),
        _aged(temp / "rbpro_beats_old.wav", day),
    ]
    kept = [
        _aged(exports / "My Edit.wav", day),
        _aged(temp / "rbpro_beats_young.wav", 60),  # a second backend may be using it
        _aged(temp / "tmp123.wav", day),  # another program's
    ]

    asyncio.run(main._on_startup())

    assert not any(p.exists() for p in gone)
    assert all(p.exists() for p in kept)
