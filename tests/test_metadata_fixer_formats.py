"""T3 (M0 gate, PC part): per-format tag round trip of a metadata-fixer apply + revert.

Real containers (soundfile writes MP3/FLAC/AIFF/WAV, an aac ffmpeg writes M4A — that
case skips without one). The fix runs through the real ``audio_tags.write_tags``, so
the tag-write backup store (``tag_backups``, under the test sandbox's APPDATA) takes the
pre-image copy; the revert must give the file back byte for byte.

Measured 2026-12-01: re-writing the old title value is byte-identical for MP3, AIFF,
WAV and M4A, but not for FLAC (the Vorbis comment block is rebuilt). That is why the
revert restores the backup copy and only falls back to re-writing the values when no
copy with the run's pre-image hash exists.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from app import audio_tags
from app.metadata_fixer import applier, schema
from tests.test_tag_backups import _real_file

SUFFIXES = [".mp3", ".flac", ".aiff", ".wav", ".m4a"]
REWRITE_STABLE = {".mp3", ".aiff", ".wav", ".m4a"}


def _sha1(path: Path) -> str:
    return hashlib.sha1(path.read_bytes()).hexdigest()


class _Library:
    def __init__(self, path: Path) -> None:
        self.tracks = {"1": {"ID": "1", "Title": "01 - Intro", "Artist": "X", "path": str(path)}}

    def get_track_details(self, tid: str):
        return self.tracks.get(tid)

    def update_tracks_metadata(self, ids, updates) -> bool:
        for tid in ids:
            self.tracks[tid].update(updates)
        return True


@pytest.fixture
def undo_log(tmp_path, monkeypatch):
    monkeypatch.setattr(schema, "_db_path", lambda: tmp_path / "metadata_fixer_log.db")
    conn = getattr(schema._local, "conn", None)
    if conn is not None:
        conn.close()
        del schema._local.conn
    schema.init_db()
    yield
    conn = getattr(schema._local, "conn", None)
    if conn is not None:
        conn.close()
        del schema._local.conn


def _tagged(tmp_path: Path, suffix: str) -> Path:
    path = _real_file(tmp_path / f"track{suffix}")
    assert audio_tags.write_tags(path, {"Title": "01 - Intro", "Artist": "X"}, backup=False)
    return path


@pytest.mark.parametrize("suffix", SUFFIXES)
def test_apply_then_revert_tag_sha1_equal_per_format(tmp_path, undo_log, suffix) -> None:
    path = _tagged(tmp_path, suffix)
    before = _sha1(path)
    lib = _Library(path)

    stats = applier.RunStats()
    run_id, applied = applier.apply_fixes(
        lib,
        [applier.FixRequest("1", 4, "Title", "Intro", expect_before="01 - Intro")],
        rule_ids=[4],
        stats=stats,
    )
    assert (applied, stats.tags_written) == (1, 1)
    assert audio_tags.read_tags(path)["title"] == "Intro"
    (mutation,) = schema.get_mutations(run_id)
    assert mutation["before_sha1"] == before
    assert mutation["after_sha1"] == _sha1(path) != before

    revert = applier.RunStats()
    assert applier.revert_run(lib, run_id, stats=revert) == 1
    assert _sha1(path) == before  # byte for byte, every format
    assert revert.files_exact == 1
    assert lib.tracks["1"]["Title"] == "01 - Intro"


@pytest.mark.parametrize("suffix", [".flac", ".mp3"])
def test_file_the_app_wrote_before_gets_its_old_values_written_back(
    tmp_path, undo_log, suffix
) -> None:
    """The fallback path: no backup copy carries the run's pre-image hash.

    The backup store keeps a file as it was before the app's FIRST write. After an
    earlier edit in the app that copy predates the run; restoring it would undo the
    earlier edit too, so the revert writes the old title back instead (byte-stable for
    MP3, not for FLAC).
    """
    path = _tagged(tmp_path, suffix)
    assert audio_tags.write_tags(path, {"Comment": "edited in the app"})  # backup taken here
    pre_run = _sha1(path)
    lib = _Library(path)
    run_id, applied = applier.apply_fixes(
        lib,
        [applier.FixRequest("1", 4, "Title", "Intro", expect_before="01 - Intro")],
        rule_ids=[4],
    )
    assert applied == 1

    stats = applier.RunStats()
    assert applier.revert_run(lib, run_id, stats=stats) == 1
    assert (stats.files_exact, stats.files_rewritten, stats.files_failed) == (0, 1, 0)
    tags = audio_tags.read_tags(path)
    assert tags["title"] == "01 - Intro"
    assert tags["comment"] == "edited in the app"  # the earlier edit is not undone
    assert (_sha1(path) == pre_run) is (suffix in REWRITE_STABLE)


@pytest.mark.parametrize("suffix", SUFFIXES)
def test_rewriting_the_old_title_round_trips_per_format(tmp_path, suffix) -> None:
    """The revert's fallback path (no backup copy): is re-writing the value enough?"""
    if suffix not in REWRITE_STABLE:
        pytest.xfail("FLAC: re-writing the old value rebuilds the Vorbis block (2026-12-01)")
    path = _tagged(tmp_path, suffix)
    before = _sha1(path)
    assert audio_tags.write_tags(path, {"Title": "Intro"}, backup=False)
    assert _sha1(path) != before
    assert audio_tags.write_tags(path, {"Title": "01 - Intro"}, backup=False)
    assert _sha1(path) == before
