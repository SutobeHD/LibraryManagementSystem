"""Tests for app/folder_watcher.py — auto-import folder watcher.

Focus on the file-stability guard (must NOT import a still-growing file) and
the stop()/add() lock interplay. The watchdog Observer + import callback are
not driven here; _wait_until_stable is a staticmethod fed a fake Path.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import sqlite3
import sys
import wave
from types import SimpleNamespace

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app import folder_watcher as fw  # noqa: E402
from app import import_refusals  # noqa: E402
from app.folder_watcher import FolderWatcher, _is_audio  # noqa: E402
from app.quality_audit import store  # noqa: E402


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


# --- files the import refused for good (app/import_refusals.py) -------------

_ANALYSIS_ERROR = "Audio analysis failed: not an audio file, or damaged (NoBackendError)"


@pytest.fixture
def refusal_store(tmp_path, monkeypatch):
    db_file = tmp_path / "store" / "quality.db"
    monkeypatch.setenv(store.ENV_DB_PATH, str(db_file))
    store.close()
    yield db_file
    store.close()


@pytest.fixture
def watched(tmp_path):
    folder = tmp_path / "watched"
    folder.mkdir()
    return folder


def _ffmpeg_says(monkeypatch, returncode=1, text="Invalid argument", pcm=b"", timed_out=False):
    """Stands in for the decode of a file; the default is what a text file gives."""

    def _decode(path, rate, channels, should_stop=None, on_pcm=None):
        if pcm and on_pcm:
            on_pcm(pcm)
        return SimpleNamespace(
            returncode=returncode, error_text=text, timed_out=timed_out, stopped=False
        )

    monkeypatch.setattr(import_refusals.probe, "decode_profile", _decode)


def _app_start(folder, error, refusal_of=lambda _p: None):
    """One start of the watcher over ``folder``; the names of the files it tried."""
    tried = []

    def _import(path):
        tried.append(path.name)
        raise error

    w = FolderWatcher(
        import_callback=lambda p: import_refusals.attempt(p, _import, refusal_of),
        is_known_callback=lambda p: import_refusals.still_refused(p, refusal_of),
    )
    w._initial_scan(folder)
    w.stop()
    return tried


def test_damaged_file_fails_once(refusal_store, watched, monkeypatch, caplog):
    bad = watched / "bad.mp3"
    bad.write_text("no audio in here")
    _ffmpeg_says(monkeypatch)
    error = RuntimeError(_ANALYSIS_ERROR)
    assert _app_start(watched, error) == ["bad.mp3"]
    store.close()
    with caplog.at_level("INFO", logger="IMPORT_REFUSALS"):
        assert _app_start(watched, error) == []
    assert "op=import_refusal skipped" in caplog.text and _ANALYSIS_ERROR in caplog.text

    stat = bad.stat()
    os.utime(bad, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))
    assert _app_start(watched, error) == ["bad.mp3"]
    bad.write_text("other content, still no audio")
    assert _app_start(watched, error) == ["bad.mp3"]
    assert _app_start(watched, error) == []


@pytest.mark.parametrize(
    "error",
    [
        RuntimeError("Rekordbox is running. Close it first."),
        sqlite3.OperationalError("database is locked"),
        OSError(28, "No space left on device"),
    ],
)
def test_error_that_can_pass_is_tried_again(refusal_store, watched, monkeypatch, error):
    (watched / "song.mp3").write_bytes(b"x" * 64)
    _ffmpeg_says(monkeypatch)
    assert _app_start(watched, error) == ["song.mp3"]
    assert _app_start(watched, error) == ["song.mp3"]


@pytest.mark.parametrize(
    "decode",
    [
        {"pcm": b"\0" * 4096},
        {"returncode": None, "text": "ffmpeg-start:missing"},
        {"returncode": -9},
        {"timed_out": True},
        {"text": "song.mp3: Permission denied"},
        {"text": "song.mp3: Input/output error"},
        {"text": "Decoding requested, but no decoder found for: xyz"},
    ],
)
def test_failed_analysis_without_proof_is_tried_again(refusal_store, watched, monkeypatch, decode):
    """Only ffmpeg that ran and heard nothing proves the file is no audio."""
    (watched / "song.mp3").write_bytes(b"x" * 64)
    _ffmpeg_says(monkeypatch, **decode)
    error = RuntimeError(_ANALYSIS_ERROR)
    assert _app_start(watched, error) == ["song.mp3"]
    assert _app_start(watched, error) == ["song.mp3"]


def test_locked_file_is_tried_again(refusal_store, watched, monkeypatch):
    (watched / "song.mp3").write_bytes(b"x" * 64)
    _ffmpeg_says(monkeypatch)
    monkeypatch.setattr(import_refusals, "_readable", lambda _p: False)
    error = RuntimeError(_ANALYSIS_ERROR)
    assert _app_start(watched, error) == ["song.mp3"]
    assert _app_start(watched, error) == ["song.mp3"]


def test_file_that_grows_during_the_import_is_tried_again(refusal_store, watched, monkeypatch):
    song = watched / "song.mp3"
    song.write_bytes(b"x" * 64)
    _ffmpeg_says(monkeypatch)

    def _import(path):
        path.write_bytes(b"x" * 128)
        raise RuntimeError(_ANALYSIS_ERROR)

    with pytest.raises(RuntimeError):
        import_refusals.attempt(song, _import, lambda _p: None)
    assert not import_refusals.still_refused(song, lambda _p: None)


def test_format_refusal_ends_when_the_library_takes_the_format(refusal_store, watched):
    (watched / "song.ogg").write_bytes(b"x" * 64)
    error = ValueError("Rekordbox cannot hold .ogg files")

    def _refuses(_path):
        return str(error)

    assert _app_start(watched, error, _refuses) == ["song.ogg"]
    assert _app_start(watched, error, _refuses) == []
    assert _app_start(watched, error) == ["song.ogg"]


def test_unreadable_store_never_blocks_the_watcher(watched, tmp_path, monkeypatch, caplog):
    (watched / "bad.mp3").write_text("no audio in here")
    broken = tmp_path / "broken.db"
    broken.write_bytes(b"this is no database" * 200)
    monkeypatch.setenv(store.ENV_DB_PATH, str(broken))
    store.close()
    _ffmpeg_says(monkeypatch)
    error = RuntimeError(_ANALYSIS_ERROR)
    try:
        assert _app_start(watched, error) == ["bad.mp3"]
        assert _app_start(watched, error) == ["bad.mp3"]
    finally:
        store.close()
    assert "store_not_readable" in caplog.text and "not_remembered" in caplog.text


def test_store_of_an_older_app_gets_the_table(refusal_store, tmp_path):
    song = tmp_path / "song.aiff"
    store.put_conversion("k", "aiff", str(song), "d1")
    store.close()
    with contextlib.closing(sqlite3.connect(refusal_store)) as con:
        con.execute("DROP TABLE refusals")
        con.execute("ALTER TABLE conversions DROP COLUMN track_id")
        con.commit()
    store.put_refusal("k", (3, 4), "format", "why")
    row = store.get_refusal("k")
    assert row is not None and (row["size"], row["mtime_ns"], row["reason"]) == (3, 4, "why")
    assert store.get_conversions("k") == [(str(song), "d1", None)]
    store.put_conversion("k", "aiff", str(song), "d1", "7")
    assert store.get_conversion("k", "aiff") == (str(song), "d1", "7")


def test_analysis_of_a_text_file_gives_the_message_that_is_recognised(tmp_path):
    from app.services import BeatAnalyzer

    bad = tmp_path / "bad.mp3"
    bad.write_text("no audio in here\n" * 40)
    with pytest.raises(RuntimeError) as e:
        BeatAnalyzer._legacy_analyze(str(bad))
    assert str(e.value).startswith(import_refusals._ANALYSIS_FAILED)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_real_ffmpeg_tells_text_from_audio(tmp_path):
    for name in ("bad.mp3", "bad.wav", "bad.flac", "bad.m4a"):
        bad = tmp_path / name
        bad.write_text("no audio in here\n" * 40)
        assert import_refusals._has_no_audio(bad), name
    song = tmp_path / "song.wav"
    with wave.open(str(song), "wb") as out:
        out.setparams((2, 2, 44100, 0, "NONE", ""))
        out.writeframes(bytes(4 * 4410))
    assert not import_refusals._has_no_audio(song)
