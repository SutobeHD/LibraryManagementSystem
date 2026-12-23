"""Tests for app/folder_watcher.py — auto-import folder watcher.

Focus on the file-stability guard (must NOT import a still-growing file) and
the stop()/add() lock interplay. The watchdog Observer + import callback are
not driven here; _wait_until_stable is a staticmethod fed a fake Path.
"""

from __future__ import annotations

import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app import folder_watcher as fw  # noqa: E402
from app.folder_watcher import FolderWatcher, _is_audio  # noqa: E402


class _FakeStat:
    def __init__(self, size):
        self.st_size = size


class _FakePath:
    """Yields a scripted sequence of sizes from .stat(); an Exception value is
    raised instead (to simulate a vanished file)."""

    def __init__(self, sizes):
        self._sizes = list(sizes)
        self._i = 0

    def stat(self):
        s = self._sizes[min(self._i, len(self._sizes) - 1)]
        self._i += 1
        if isinstance(s, Exception):
            raise s
        return _FakeStat(s)


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(fw.time, "sleep", lambda *_: None)


# --- _is_audio (pure) ------------------------------------------------------


def test_is_audio():
    from pathlib import Path

    assert _is_audio(Path("/m/x.MP3")) is True
    assert _is_audio(Path("/m/x.flac")) is True
    assert _is_audio(Path("/m/x.txt")) is False
    assert _is_audio(Path("/m/x")) is False


def test_converter_work_file_is_never_imported(tmp_path):
    """The converter's half-written ``Song.lms-convert.aiff`` became a library row of its
    own when the folder of the converted file was watched."""
    from app.library_format_swap import _convert_tmp_path

    song = tmp_path / "Song.aiff"
    work = _convert_tmp_path(song)
    assert _is_audio(work) and not fw.is_importable(work)
    assert fw.is_importable(song)

    w = FolderWatcher(import_callback=lambda p: None, is_known_callback=lambda p: False)
    w._enqueue(work)
    assert w.status()["pending_imports"] == 0
    w._enqueue(song)
    assert w.status()["pending_imports"] == 1
    w.stop()


def test_originals_backed_up_by_the_import_are_left_out(tmp_path):
    """The user watches ~/Music, and "LMS Import Originals" lies in there."""
    day = tmp_path / "LMS Import Originals" / "2026-12-23"
    day.mkdir(parents=True)
    (day / fw.BACKUP_LIST_NAME).write_text("{}\n", encoding="utf-8")
    for f in (day / "original.flac", tmp_path / "song.flac"):
        f.write_bytes(b"x")
    seen = []
    w = FolderWatcher(import_callback=seen.append, is_known_callback=lambda p: False)
    w._initial_scan(tmp_path)
    w.stop()
    assert seen == [tmp_path / "song.flac"]


# --- _wait_until_stable ----------------------------------------------------


def test_stable_file_is_ready():
    assert FolderWatcher._wait_until_stable(_FakePath([100, 100]), attempts=6) is True


def test_growing_file_is_not_ready():
    """Regression: a file still being copied (size changes every read) must
    return False on timeout, not True — else a truncated file gets imported."""
    growing = _FakePath([100, 200, 300, 400, 500, 600])
    assert FolderWatcher._wait_until_stable(growing, attempts=6) is False


def test_empty_file_is_not_ready():
    assert FolderWatcher._wait_until_stable(_FakePath([0, 0, 0]), attempts=3) is False


def test_vanished_file_is_not_ready():
    gone = _FakePath([FileNotFoundError()])
    assert FolderWatcher._wait_until_stable(gone, attempts=6) is False


# --- stop() / add() lock interplay -----------------------------------------


def test_add_after_stop_returns_false():
    w = FolderWatcher(import_callback=lambda p: None, is_known_callback=lambda p: False)
    w.stop()
    # _stopped guard: add() must refuse and never touch the shut-down executor
    assert w.add(str(ROOT)) is False
    st = w.status()
    assert st["running"] is False
    assert st["folders"] == []


def test_normalize_resolves_to_absolute():
    out = FolderWatcher._normalize(ROOT)
    assert out and os.path.isabs(out)
    # idempotent: normalizing an already-resolved path yields the same value
    assert FolderWatcher._normalize(out) == out
