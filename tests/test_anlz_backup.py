"""Backups and atomic writes of ANLZ files (app/anlz_writer.py, app/anlz_cue_patch.py).

The first backup of a file holds what Rekordbox wrote. It must survive any number of
runs, and neither a failed backup nor a failed write may change an existing file.
"""

from __future__ import annotations

import os
import shutil
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app import anlz_cue_patch as patch
from app import anlz_writer as writer
from app.phrase_generator import commit_phrase_cues

T0 = datetime(2026, 12, 25, 12, 0, 0)
BEATS = [{"beat_number": (i % 4) + 1, "tempo": 12800, "time_ms": i * 500} for i in range(8)]


class _Clock:
    """Stands in for ``datetime`` in anlz_writer."""

    def __init__(self) -> None:
        self.value = T0

    def now(self) -> datetime:
        return self.value


@pytest.fixture
def clock(monkeypatch) -> _Clock:
    c = _Clock()
    monkeypatch.setattr(writer, "datetime", c)
    monkeypatch.setattr(writer, "_REPLACE_BACKOFF_S", 0)
    return c


@pytest.fixture
def anlz(tmp_path) -> Path:
    """A track folder as Rekordbox leaves it. The brackets would break a glob on the path."""
    d = tmp_path / "share [1]"
    d.mkdir()
    dat = writer.build_dat("X:/t.mp3", BEATS, [0] * 400, [1] * 400, [1] * 100, [], [])
    (d / "ANLZ0000.DAT").write_bytes(dat)
    ext = writer.build_ext("X:/t.mp3", BEATS, [1] * 20, [1] * 20, [[1] * 6] * 5, [], 9000, [], [])
    (d / "ANLZ0000.EXT").write_bytes(ext)
    (d / "ANLZ0000.2EX").write_bytes(writer.build_2ex("X:/t.mp3", [[1] * 3] * 5, [[1] * 3] * 5))
    return d


def _cues(run: int) -> list[dict]:
    return [{"type": "memory_cue", "time_ms": 1000 + run, "number": 0, "name": f"R{run}"}]


def _patch(d: Path, run: int) -> dict:
    return patch.patch_memory_cues(str(d), _cues(run))


def _rewrite(d: Path, run: int) -> dict:
    result = {
        "beats": BEATS,
        "bpm": 128.0,
        "duration": 9,
        "memory_cues": _cues(run),
        "waveform": {"pwv7": [[run] * 3] * 5, "pwv6": [[run] * 3] * 5},
    }
    return writer.write_anlz_files(str(d), "X:/t.mp3", result)


RUNNERS = pytest.mark.parametrize("run", [_patch, _rewrite])


def _state(d: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in d.iterdir()}


def _backups(d: Path, name: str = "ANLZ0000.DAT") -> list[Path]:
    return sorted(d.glob(f"{name}.bak-*"))


@RUNNERS
def test_original_survives_many_runs(anlz, clock, run):
    original = _state(anlz)
    contents = []
    for n in range(6):
        run(anlz, n)
        contents.append((anlz / "ANLZ0000.DAT").read_bytes())
        clock.value += timedelta(minutes=1)
    for name, data in original.items():
        backups = _backups(anlz, name)
        assert len(backups) == 4  # the oldest + the newest 3
        assert backups[0].read_bytes() == data
    # The newest three hold what runs 3..5 replaced, i.e. the results of runs 2..4.
    assert [p.read_bytes() for p in _backups(anlz)[1:]] == contents[2:5]
    assert not list(anlz.glob("*.tmp"))


@RUNNERS
def test_runs_in_one_second_do_not_overwrite_a_backup(anlz, clock, run):
    original = _state(anlz)
    for n in range(2):
        run(anlz, n)
    names = [p.name for p in _backups(anlz)]
    assert names == [
        "ANLZ0000.DAT.bak-20261225-120000",
        "ANLZ0000.DAT.bak-20261225-120000-000001",
    ]
    for name, data in original.items():
        assert _backups(anlz, name)[0].read_bytes() == data
    for n in range(2, 7):  # pruning frees low numbers; they must not be used again
        run(anlz, n)
    for name, data in original.items():
        assert _backups(anlz, name)[0].read_bytes() == data
    assert [p.name[-6:] for p in _backups(anlz)[1:]] == ["000004", "000005", "000006"]


def test_old_names_stay_valid_and_sort_with_new_ones(anlz, clock):
    dat = anlz / "ANLZ0000.DAT"
    for i, stamp in enumerate(["20251101-080000", "20251102-080000", "20261225-120000"]):
        (anlz / f"{dat.name}.bak-{stamp}").write_bytes(bytes([i]))
    foreign = anlz / f"{dat.name}.bak-mine"
    foreign.write_bytes(b"by hand")
    before = dat.read_bytes()
    _patch(anlz, 0)
    clock.value += timedelta(seconds=1)
    _patch(anlz, 1)
    stamps = [p.name.split(".bak-")[1] for p in _backups(anlz)]
    assert stamps == [
        "20251101-080000",
        "20261225-120000",
        "20261225-120000-000001",
        "20261225-120001",
        "mine",
    ]
    assert _backups(anlz)[2].read_bytes() == before
    assert foreign.read_bytes() == b"by hand"


def test_clock_set_back_does_not_cost_the_original(anlz, clock):
    original = (anlz / "ANLZ0000.DAT").read_bytes()
    _patch(anlz, 0)
    clock.value -= timedelta(hours=1)
    for n in range(1, 6):
        _patch(anlz, n)
        clock.value += timedelta(minutes=1)
    assert _backups(anlz)[0].read_bytes() == original


@RUNNERS
@pytest.mark.parametrize("bad", ["ANLZ0000.DAT", "ANLZ0000.EXT", "ANLZ0000.2EX"])
def test_failed_backup_changes_nothing(anlz, clock, monkeypatch, run, bad):
    before = _state(anlz)
    copy = writer._copy_to_backup

    def _fail(src, dst):
        if src.name == bad:
            raise OSError(28, "No space left on device")
        copy(src, dst)

    monkeypatch.setattr(writer, "_copy_to_backup", _fail)
    with pytest.raises(writer.AnlzBackupError, match=bad):
        run(anlz, 0)
    assert _state(anlz) == before


@RUNNERS
@pytest.mark.parametrize("bad", ["ANLZ0000.DAT", "ANLZ0000.EXT"])
def test_failed_write_changes_nothing(anlz, clock, monkeypatch, run, bad):
    """The disk runs full in the middle of the new content."""
    _patch(anlz, 9)
    before = _state(anlz)
    write = writer._write_tmp
    new_content = []

    def _full(target, data):
        if target.name == bad and data != before[bad]:  # not the backup copy
            new_content.append(data)

            class _Full:
                def __init__(self, f):
                    self.f = f

                def __enter__(self):
                    return self

                def __exit__(self, *_):
                    self.f.close()

                def write(self, d):
                    self.f.write(d[: len(d) // 2])
                    raise OSError(28, "No space left on device")

            monkeypatch.setattr(writer, "open", lambda p, m: _Full(open(p, m)), raising=False)  # noqa: SIM115
        return write(target, data)

    monkeypatch.setattr(writer, "_write_tmp", _full)
    with pytest.raises(OSError, match="No space left"):
        run(anlz, 0)
    assert new_content
    assert _state(anlz) == before  # old bytes, no temp file, no useless extra backup


@RUNNERS
def test_refused_swap_rolls_the_first_file_back(anlz, clock, monkeypatch, run):
    before = _state(anlz)
    replace = os.replace

    def _refuse(src, dst):
        if Path(dst).name == "ANLZ0000.EXT":
            raise PermissionError(13, "in use")
        replace(src, dst)

    monkeypatch.setattr(writer.os, "replace", _refuse)
    with pytest.raises(PermissionError):
        run(anlz, 0)
    assert _state(anlz) == before


def test_failed_first_write_leaves_no_new_file(tmp_path, clock, monkeypatch):
    replace = os.replace

    def _refuse(src, dst):
        if Path(dst).name == "ANLZ0000.EXT":
            raise PermissionError(13, "in use")
        replace(src, dst)

    monkeypatch.setattr(writer.os, "replace", _refuse)
    with pytest.raises(PermissionError):
        _rewrite(tmp_path, 0)
    assert _state(tmp_path) == {}


def test_short_lock_is_ridden_out(anlz, clock, monkeypatch):
    replace = os.replace
    calls = []

    def _once(src, dst):
        calls.append(dst)
        if len(calls) == 1:
            raise PermissionError(13, "in use")
        replace(src, dst)

    monkeypatch.setattr(writer.os, "replace", _once)
    assert _patch(anlz, 0)["dat"] is True
    assert len(calls) == 3


@pytest.mark.skipif(
    sys.platform != "win32" and getattr(os, "geteuid", lambda: 0)() == 0,
    reason="root writes read-only files",
)
def test_read_only_file_is_refused(anlz, clock):
    dat = anlz / "ANLZ0000.DAT"
    before = dat.read_bytes()
    dat.chmod(0o444)
    try:
        with pytest.raises(PermissionError):
            _patch(anlz, 0)
        assert dat.read_bytes() == before
        assert not list(anlz.glob("*.tmp"))
    finally:
        for p in anlz.iterdir():
            p.chmod(0o644)


def test_left_over_temp_file_is_replaced(anlz, clock):
    (anlz / "ANLZ0000.DAT.tmp").write_bytes(b"cut off by a crash")
    original = (anlz / "ANLZ0000.DAT").read_bytes()
    _patch(anlz, 0)
    assert _backups(anlz)[0].read_bytes() == original
    assert not list(anlz.glob("*.tmp"))


def test_parallel_runs_keep_every_backup_distinct(anlz, clock):
    original = (anlz / "ANLZ0000.DAT").read_bytes()
    results: list[dict] = []
    threads = [
        threading.Thread(target=lambda n=n: results.append(_patch(anlz, n))) for n in range(8)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    names = [b for r in results for b in r["backups"]]
    assert len(names) == len(set(names)) == 24
    assert _backups(anlz)[0].read_bytes() == original


def test_backup_keeps_bytes_and_mtime(anlz, clock):
    dat = anlz / "ANLZ0000.DAT"
    os.utime(dat, (1_700_000_000, 1_700_000_000))
    copy = anlz.parent / "copy.DAT"
    shutil.copy2(dat, copy)
    _patch(anlz, 0)
    backup = _backups(anlz)[0]
    assert backup.read_bytes() == copy.read_bytes()
    assert int(backup.stat().st_mtime) == 1_700_000_000


def test_phrase_commit_reports_the_failed_backup(anlz, clock, monkeypatch):
    before = _state(anlz)

    def _fail(src, dst):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(writer, "_copy_to_backup", _fail)
    with pytest.raises(RuntimeError, match=r"Backup of ANLZ0000\.DAT failed, nothing was changed"):
        commit_phrase_cues(1, [], "unused.db", anlz_dirs={1: str(anlz)})
    assert _state(anlz) == before
