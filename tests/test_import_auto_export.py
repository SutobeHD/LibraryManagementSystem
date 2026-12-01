"""Import -> auto-export XML (``ImportManager.process_import`` -> ``export_collection``).

PC test 2026-11-30 on a copy of the real library: a SoundCloud download (precomputed
analysis) logged "Auto-export failed: 'time'" - the raw PQTZ beats (time_ms / tempo /
beat_number) became the track's beatGrid and the XML TEMPO loop reads ``beat["time"]``.
A plain import got one step further and failed on the missing
``%APPDATA%/Pioneer/exports`` folder. No import ever wrote the XML.
"""

from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

from app import rekordbox_bridge, services

_PQTZ = [
    {"beat_number": 1, "tempo": 12800, "time_ms": 500, "confidence": 1.0},
    {"beat_number": 2, "tempo": 12800, "time_ms": 969, "confidence": 0.9},
    {"beat_number": 3, "tempo": 12800, "time_ms": 1438, "confidence": 0.9},
]
_FULL = {
    "status": "ok",
    "bpm": 128.0,
    "key": "Am",
    "camelot": "8A",
    "key_id": 22,
    "duration": 60.0,
    "beats": _PQTZ,
}
_GRID = [
    {"time": 0.5, "bpm": 128.0, "beat": 1, "metro": "4/4"},
    {"time": 0.969, "bpm": 128.0, "beat": 2, "metro": "4/4"},
    {"time": 1.438, "bpm": 128.0, "beat": 3, "metro": "4/4"},
]


class _Facade:
    """The ``db`` facade in live mode, for the import and the bridge it calls."""

    mode = "live"

    def __init__(self) -> None:
        self.playlists: list[dict[str, Any]] = [{"ID": "p1", "Name": "Import"}]
        self.tracks: dict[str, dict[str, Any]] = {}

    def add_track(self, track_data: dict[str, Any]) -> str:
        # LiveRekordboxDB.add_track caches the grid exactly as the import hands it over.
        self.tracks["7"] = {
            "ID": "7",
            "Title": track_data.get("Title"),
            "path": track_data["path"],
            "BPM": track_data.get("BPM"),
            "beatGrid": track_data.get("beatGrid", []),
        }
        return "7"

    def get_playlist_tracks(self, pid: str) -> list[dict[str, Any]]:
        return []

    def add_track_to_playlist(self, pid: str, tid: str) -> bool:
        return True

    def get_track_details(self, tid: str) -> dict[str, Any] | None:
        return self.tracks.get(str(tid))

    def wait_for_beatgrids(self, timeout: float | None = None) -> bool:
        return True

    def attach_import_anlz(self, tid: str, result: dict[str, Any]) -> str:
        return "/PIONEER/USBANLZ/abc/def/ANLZ0000.DAT"


@pytest.fixture
def facade(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Facade:
    inst = _Facade()
    monkeypatch.setattr(services, "db", inst)
    monkeypatch.setattr(rekordbox_bridge, "db", inst)
    monkeypatch.setattr(services, "REKORDBOX_ROOT", tmp_path / "appdata" / "Pioneer" / "rekordbox")
    monkeypatch.setattr("app.audio_tags.read_tags", lambda p: {"title": "T"})
    monkeypatch.setattr(services.SettingsManager, "load", lambda: {"write_tags_to_files": False})
    monkeypatch.setattr("app.analysis_engine.run_full_analysis", lambda p, *a, **k: dict(_FULL))
    return inst


@pytest.fixture
def audio(tmp_path: Path) -> Path:
    path = tmp_path / "music" / "a.wav"
    path.parent.mkdir()
    path.write_bytes(b"RIFF")
    return path


def _auto_export(tmp_path: Path) -> Path:
    return tmp_path / "appdata" / "Pioneer" / "exports" / "rekordbox_export.xml"


def test_precomputed_analysis_reaches_the_library_in_the_grid_shape(
    facade: _Facade, audio: Path
) -> None:
    services.ImportManager.process_import(audio, analysis_result=dict(_FULL))

    assert facade.tracks["7"]["beatGrid"] == _GRID


@pytest.mark.parametrize("precomputed", [True, False], ids=["soundcloud", "plain"])
def test_import_auto_export_writes_every_beat_as_tempo(
    facade: _Facade,
    audio: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    precomputed: bool,
) -> None:
    if not precomputed:  # BeatAnalyzer.analyze hands over the converted grid
        plain = {"bpm": 128.0, "key": "Am", "camelot": "8A", "beats": _GRID, "totalTime": 60.0}
        monkeypatch.setattr(
            services.BeatAnalyzer, "analyze", staticmethod(lambda p, **_kw: dict(plain))
        )
    assert not _auto_export(tmp_path).parent.exists()

    with caplog.at_level(logging.INFO, logger="app.services"):
        services.ImportManager.process_import(
            audio, analysis_result=dict(_FULL) if precomputed else None
        )

    assert "Auto-export failed" not in caplog.text
    tempos = ET.parse(_auto_export(tmp_path)).getroot().findall("COLLECTION/TRACK/TEMPO")
    assert len(tempos) == len(_PQTZ)
    assert [t.get("Inizio") for t in tempos] == ["0.5", "0.969", "1.438"]
    assert {t.get("Bpm") for t in tempos} == {"128.0"}
    assert [t.get("Battito") for t in tempos] == ["1", "2", "3"]


def test_beat_analyzer_and_import_share_one_conversion() -> None:
    assert services._library_beat_grid(_PQTZ) == _GRID
    assert services._library_beat_grid(_GRID) == _GRID  # already converted: unchanged
    assert services._library_beat_grid([]) == []
