"""At-import variant hook in ``ImportManager.process_import`` (analysis-remix-detector T-5).

The doc placed the hook in ``analysis_engine.py``; it sits in the import service
instead, right after ``db.add_track``. The import must neither wait for it nor fail
because of it (T-VD-17). The ``db`` facade is a stub, the sidecar the session sandbox.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest

from app import services, variant_detector


class _Facade:
    """The ``db`` facade as ``process_import`` sees it (XML mode, no master.db)."""

    def __init__(self, existing: list[dict[str, Any]], new_id: str | None = "2") -> None:
        self.mode = "xml"
        self.playlists = [{"ID": "p1", "Name": "Import"}]
        self.existing = existing
        self.new_id = new_id

    def add_track(self, track_data: dict[str, Any]) -> str | None:
        return self.new_id

    def get_playlist_tracks(self, pid: str) -> list[dict[str, Any]]:
        return [{"ID": self.new_id}]  # already in "Import": no XML auto-export

    def get_all_tracks(self) -> list[dict[str, Any]]:
        return list(self.existing)  # snapshot without the new row: hook uses track_data


@pytest.fixture
def audio(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "in" / "a.wav"
    path.parent.mkdir()
    path.write_bytes(b"RIFF")
    monkeypatch.setattr(
        "app.audio_tags.read_tags", lambda p: {"title": "Strobe (Extended Mix)", "artist": "A"}
    )
    monkeypatch.setattr(services.SettingsManager, "load", lambda: {"write_tags_to_files": False})
    monkeypatch.setattr("app.anlz_sidecar.write_companion_anlz", lambda *a, **k: None)
    return path


_RESULT = {"status": "ok", "bpm": 128.0, "key": "Am", "duration": 60.0, "beats": []}


def _drain_hook() -> None:
    """The hook pool has one worker: a no-op queued behind the hook ends after it."""
    variant_detector._hook_executor().submit(lambda: None).result(timeout=10)


def test_import_links_the_new_track_to_its_versions(
    audio: Path, monkeypatch: pytest.MonkeyPatch, variants_sidecar_sandbox: Path
) -> None:
    facade = _Facade([{"ID": "1", "Title": "Strobe", "Artist": "A"}])
    monkeypatch.setattr(services, "db", facade)

    tid, _ = services.ImportManager.process_import(audio, analysis_result=dict(_RESULT))
    _drain_hook()

    assert tid == "2"
    rows = variant_detector.get_variants("2", db_path=variants_sidecar_sandbox)
    assert [(r["variant_label"], r["parent_track_id"]) for r in rows] == [("extended", "1")]


def test_import_does_not_wait_for_or_fail_on_the_hook(
    audio: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def slow_boom(*_a: Any, **_k: Any) -> None:
        time.sleep(0.5)
        raise RuntimeError("classifier exploded")

    monkeypatch.setattr(variant_detector, "rescan_tracks", slow_boom)
    monkeypatch.setattr(services, "db", _Facade([]))

    t0 = time.perf_counter()
    tid, _ = services.ImportManager.process_import(audio, analysis_result=dict(_RESULT))
    elapsed = time.perf_counter() - t0
    _drain_hook()

    assert tid == "2"
    assert elapsed < 0.5
    assert "variant.error.classify" in caplog.text


def test_import_without_a_track_id_skips_the_hook(
    audio: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[Any] = []
    monkeypatch.setattr(variant_detector, "schedule_import_hook", lambda *a, **k: calls.append(a))
    monkeypatch.setattr(services, "db", _Facade([], new_id=None))

    services.ImportManager.process_import(audio, analysis_result=dict(_RESULT))

    assert calls == []
