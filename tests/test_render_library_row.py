"""The library row a DAW render adds must point at the rendered file and carry its name.

PC test 2026-12-01 on a copy of the live library: six /api/audio/render calls left six
master.db rows with FolderPath "exports/daw_render_*.wav" (EXPORT_DIR is "./exports", so
the path was relative and Rekordbox can never find the file) and no title (the row data
said "Name"; live mode reads "Title"). ffmpeg is faked here: it writes the WAV slice the
real command would.
"""

from __future__ import annotations

import subprocess
import wave
from pathlib import Path
from typing import Any

import pytest

from app import services
from app.services import AudioEngine

SR = 44100


class _Library:
    def __init__(self) -> None:
        self.tracks: dict[str, dict[str, Any]] = {}
        self.added: list[dict[str, Any]] = []

    def add_track(self, track_data: dict[str, Any]) -> str:
        self.added.append(track_data)
        return "1"

    def save(self) -> bool:
        return True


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

    AudioEngine.render_segment(str(src), cuts, "Wavegroß (Edit).wav")

    out = (tmp_path / "exports" / "Wavegroß (Edit).wav").resolve()
    with wave.open(str(out), "rb") as w:
        assert w.getnframes() == round(15.5 * SR)
    [row] = library.added
    assert row["path"] == str(out)
    assert Path(row["path"]).is_absolute()
    assert row["Title"] == "Wavegroß (Edit)"
