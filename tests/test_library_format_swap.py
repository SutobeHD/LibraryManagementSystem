"""Tests for app.library_format_swap.

Covers the parts that can be tested without a real master.db: target config,
FFmpeg command shape, dry-run on empty scopes, manifest listing on empty
backup tree, and rollback against a hand-crafted manifest.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sqlite3
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import BackgroundTasks

from app import ffmpeg_resolver as resolver_mod
from app import library_format_swap as lfs
from app.ffmpeg_resolver import ResolvedFfmpeg
from app.library_format_swap import (
    DISK_HARD_ABORT_FACTOR,
    DISK_WARN_FACTOR,
    FILE_TYPE_AIFF,
    FILE_TYPE_FLAC,
    FILE_TYPE_M4A,
    FILE_TYPE_MP3,
    FILE_TYPE_WAV,
    PER_TRACK_TIMEOUT_SEC,
    TARGET_CONFIG,
    WATCHDOG_INTERVAL,
    FormatSwapEngine,
    _build_export_ffmpeg_cmd,
    _build_ffmpeg_cmd,
    _run_export_convert,
)
from app.library_format_swap import (
    get_batch as _get_batch,
)
from app.quality_audit import probe, store
from app.quality_audit.origins import Origin


class TestTargetConfig:
    def test_all_four_targets_present(self):
        assert set(TARGET_CONFIG.keys()) == {"aiff", "flac", "wav", "mp3"}

    def test_each_target_has_required_keys(self):
        for name, cfg in TARGET_CONFIG.items():
            assert "ext" in cfg, f"{name} missing ext"
            assert "codec_args" in cfg, f"{name} missing codec_args"
            assert "file_type" in cfg, f"{name} missing file_type"
            assert "expansion_ratio" in cfg, f"{name} missing expansion_ratio"
            assert "required_encoder" in cfg, f"{name} missing required_encoder"
            assert cfg["ext"].startswith("."), f"{name} ext must start with dot"
            assert isinstance(cfg["codec_args"], list), f"{name} codec_args not list"
            assert cfg["codec_args"][0] == "-c:a", f"{name} codec_args[0] not -c:a"
            assert isinstance(cfg["file_type"], int), f"{name} file_type not int"

    def test_required_encoder_matches_codec_args(self):
        # required_encoder is the capability contract — must name the same
        # encoder codec_args actually invoke.
        for name, cfg in TARGET_CONFIG.items():
            assert cfg["required_encoder"] == cfg["codec_args"][1], name
        assert TARGET_CONFIG["aiff"]["required_encoder"] == "pcm_s16le"
        assert TARGET_CONFIG["wav"]["required_encoder"] == "pcm_s16le"
        assert TARGET_CONFIG["flac"]["required_encoder"] == "flac"
        assert TARGET_CONFIG["mp3"]["required_encoder"] == "libmp3lame"

    def test_file_type_codes(self):
        assert TARGET_CONFIG["aiff"]["file_type"] == FILE_TYPE_AIFF
        assert TARGET_CONFIG["flac"]["file_type"] == FILE_TYPE_FLAC
        assert TARGET_CONFIG["wav"]["file_type"] == FILE_TYPE_WAV
        assert TARGET_CONFIG["mp3"]["file_type"] == FILE_TYPE_MP3

    def test_expansion_ratios_plausible(self):
        # AIFF/WAV uncompressed PCM ~5x AAC; FLAC ~2.5x; MP3 (re-encode) <1x
        assert TARGET_CONFIG["aiff"]["expansion_ratio"] >= 4
        assert TARGET_CONFIG["wav"]["expansion_ratio"] >= 4
        assert TARGET_CONFIG["flac"]["expansion_ratio"] >= 2
        assert TARGET_CONFIG["mp3"]["expansion_ratio"] < 1


class TestConstants:
    def test_timeout_above_rule_default_with_documented_reason(self):
        # OQ3 — 600s defended in research; deviates from coding-rules.md 30s default
        assert PER_TRACK_TIMEOUT_SEC == 600

    def test_disk_thresholds_from_oq4(self):
        assert DISK_HARD_ABORT_FACTOR == 1.5
        assert DISK_WARN_FACTOR == 1.2
        assert DISK_HARD_ABORT_FACTOR > DISK_WARN_FACTOR

    def test_watchdog_interval(self):
        assert WATCHDOG_INTERVAL >= 10  # too small = thrash; too big = miss restarts

    def test_filetype_m4a_is_4(self):
        # safe_format_swap.py-proven Pioneer convention
        assert FILE_TYPE_M4A == 4

    def test_filetype_codes_match_pioneer_export(self):
        # What Rekordbox's own analysis writes into djmdContent.FileType.
        # Old wrong values were AIFF=6 / WAV=5 / FLAC=11.
        assert FILE_TYPE_MP3 == 1
        assert FILE_TYPE_M4A == 4
        assert FILE_TYPE_FLAC == 5
        assert FILE_TYPE_WAV == 11
        assert FILE_TYPE_AIFF == 12


class TestFfmpegCommand:
    @pytest.mark.parametrize(
        "target,expected_codec",
        [("aiff", "pcm_s16le"), ("wav", "pcm_s16le"), ("flac", "flac"), ("mp3", "libmp3lame")],
    )
    def test_ffmpeg_cmd_codec_for_target(self, target, expected_codec):
        src = Path("/tmp/src.m4a")
        dst = Path("/tmp/dst" + TARGET_CONFIG[target]["ext"])
        cmd = _build_ffmpeg_cmd(src, dst, 48000, target)
        assert "-c:a" in cmd
        idx = cmd.index("-c:a")
        assert cmd[idx + 1] == expected_codec

    def test_ffmpeg_cmd_has_vn_to_drop_cover_art(self):
        # Cover-art-crash regression: FFmpeg refuses AIFF + PNG output without -vn
        cmd = _build_ffmpeg_cmd(Path("/tmp/s.m4a"), Path("/tmp/d.aiff"), 44100, "aiff")
        assert "-vn" in cmd

    def test_ffmpeg_cmd_locks_sample_rate_to_source(self):
        cmd = _build_ffmpeg_cmd(Path("/tmp/s.m4a"), Path("/tmp/d.aiff"), 96000, "aiff")
        assert "-ar" in cmd
        assert "96000" in cmd
        idx = cmd.index("-ar")
        assert cmd[idx + 1] == "96000"

    def test_ffmpeg_cmd_overwrite_flag(self):
        cmd = _build_ffmpeg_cmd(Path("/tmp/s.m4a"), Path("/tmp/d.aiff"), 48000, "aiff")
        assert "-y" in cmd

    def test_ffmpeg_cmd_preserves_metadata(self):
        cmd = _build_ffmpeg_cmd(Path("/tmp/s.m4a"), Path("/tmp/d.aiff"), 48000, "aiff")
        assert "-map_metadata" in cmd

    def test_mp3_target_is_320k_cbr(self):
        # Project MP3 policy: 320 CBR ceiling (CDJ-3000 MP3 spec max), not VBR V0.
        cmd = _build_ffmpeg_cmd(Path("/tmp/s.flac"), Path("/tmp/d.mp3"), 48000, "mp3")
        assert "-q:a" not in cmd
        assert cmd[cmd.index("-b:a") + 1] == "320k"

    def test_mp3_bitrate_override_sets_the_cbr_rate(self):
        cmd = _build_ffmpeg_cmd(Path("/tmp/s.m4a"), Path("/tmp/d.mp3"), 44100, "mp3", "ff", 256)
        assert cmd[cmd.index("-b:a") + 1] == "256k"

    def test_mp3_bitrate_override_never_exceeds_320(self):
        cmd = _build_ffmpeg_cmd(Path("/tmp/s.wav"), Path("/tmp/d.mp3"), 44100, "mp3", "ff", 640)
        assert cmd[cmd.index("-b:a") + 1] == "320k"

    def test_mp3_bitrate_override_ignored_for_other_targets(self):
        cmd = _build_ffmpeg_cmd(Path("/tmp/s.m4a"), Path("/tmp/d.flac"), 44100, "flac", "ff", 256)
        assert "-b:a" not in cmd

    def test_export_cmd_carries_the_mp3_rate(self):
        cmd = _build_export_ffmpeg_cmd(
            Path("/tmp/s.m4a"), Path("/tmp/d.mp3"), 44100, "mp3", True, "ff", 192
        )
        assert cmd[cmd.index("-b:a") + 1] == "192k"
        assert "0:v:0?" in cmd


class TestMp3BitratePolicy:
    """Lossless -> 320k CBR; lossy -> the source's own rate, rounded down, never inflated."""

    @pytest.mark.parametrize(
        "source_bps,expected",
        [
            (256_000, 256),
            (251_500, 256),  # nominal 256k probed a hair low (VBR average) -> 2 % slack
            (249_000, 224),
            (192_000, 192),
            (128_000, 128),
            (320_000, 320),
            (500_000, 320),
            (20_000, 32),
        ],
    )
    def test_cap_rounds_down_to_a_standard_rate(self, monkeypatch, source_bps, expected):
        monkeypatch.setattr(lfs, "_probe_bitrate_bps", lambda _p: source_bps)
        assert lfs._mp3_kbps_for(Path("/m/a.mp3"), "mp3") == expected

    def test_lossless_source_gets_320_without_probing(self, monkeypatch):
        def _no_probe(_p):
            raise AssertionError("lossless sources must not be probed")

        monkeypatch.setattr(lfs, "_probe_bitrate_bps", _no_probe)
        assert lfs._mp3_kbps_for(Path("/m/a.flac"), "mp3") == 320
        assert lfs._mp3_kbps_for(Path("/m/a.AIFF"), "mp3") == 320

    def test_lossy_source_keeps_its_bitrate(self, monkeypatch):
        # 256k AAC stays 256k — re-encoding it at 320 only invents bits.
        monkeypatch.setattr(lfs, "_probe_bitrate_bps", lambda _p: 256_000)
        assert lfs._mp3_kbps_for(Path("/m/a.m4a"), "mp3") == 256

    def test_unprobeable_lossy_source_fails_instead_of_guessing_high(self, monkeypatch):
        monkeypatch.setattr(lfs, "_probe_bitrate_bps", lambda _p: None)
        with pytest.raises(RuntimeError, match="bitrate"):
            lfs._mp3_kbps_for(Path("/m/a.opus"), "mp3")

    def test_non_mp3_target_has_no_rate(self, monkeypatch):
        monkeypatch.setattr(lfs, "_probe_bitrate_bps", lambda _p: 128_000)
        assert lfs._mp3_kbps_for(Path("/m/a.m4a"), "aiff") is None

    @pytest.mark.parametrize(
        "stdout,expected",
        [
            ('{"streams":[{"bit_rate":"256000"}],"format":{"bit_rate":"262144"}}', 256_000),
            ('{"streams":[{}],"format":{"bit_rate":"160000"}}', 160_000),
            ('{"streams":[],"format":{"bit_rate":"N/A"}}', None),
            ("not json", None),
        ],
    )
    def test_probe_prefers_stream_over_container_bitrate(self, monkeypatch, stdout, expected):
        seen = {}

        def _run(cmd, **kwargs):
            seen["cmd"], seen["timeout"] = cmd, kwargs.get("timeout")
            return SimpleNamespace(stdout=stdout, returncode=0)

        monkeypatch.setattr(lfs, "_ffprobe_bin", lambda: "ffprobe")
        monkeypatch.setattr(lfs.subprocess, "run", _run)
        assert lfs._probe_bitrate_bps(Path("/m/a.m4a")) == expected
        assert seen["timeout"] == 30

    def test_probe_launch_failure_is_none(self, monkeypatch):
        def _run(cmd, **kwargs):
            raise OSError("no ffprobe")

        monkeypatch.setattr(lfs, "_ffprobe_bin", lambda: "ffprobe")
        monkeypatch.setattr(lfs.subprocess, "run", _run)
        assert lfs._probe_bitrate_bps(Path("/m/a.m4a")) is None

    @pytest.mark.parametrize("convert", ["in_place", "export"])
    def test_convert_paths_encode_a_lossy_source_at_its_own_rate(self, monkeypatch, convert):
        cmds: list[list[str]] = []
        monkeypatch.setattr(lfs, "_probe_bitrate_bps", lambda _p: 256_000)
        monkeypatch.setattr(lfs, "_exec_ffmpeg", lambda cmd, dst: cmds.append(cmd))
        src, dst = Path("/m/a.m4a"), Path("/m/a.mp3")
        if convert == "in_place":
            lfs._run_ffmpeg_convert(src, dst, 44100, "mp3", "ff")
        else:
            lfs._run_export_convert(src, dst, 44100, "mp3", True, "ff")
        assert cmds and all(c[c.index("-b:a") + 1] == "256k" for c in cmds)


class TestEngineConstructor:
    def test_rejects_unknown_target(self):
        live_db = MagicMock()
        with pytest.raises(ValueError, match="Unknown target"):
            FormatSwapEngine(live_db, "ogg")  # type: ignore[arg-type]

    def test_accepts_all_four_targets(self):
        live_db = MagicMock()
        for t in ("aiff", "flac", "wav", "mp3"):
            engine = FormatSwapEngine(live_db, t)
            assert engine.target == t
            assert engine.target_ext == TARGET_CONFIG[t]["ext"]


class TestScopeEnumeration:
    def test_unknown_scope_kind_raises(self):
        engine = FormatSwapEngine(MagicMock(), "aiff")
        with pytest.raises(ValueError, match="Unknown scope"):
            engine.enumerate_scope({"kind": "moon"})

    def test_track_ids_scope_with_empty_list(self):
        live_db = MagicMock()
        live_db.db.get_content_by_id.return_value = None
        engine = FormatSwapEngine(live_db, "aiff")
        result = engine.enumerate_scope({"kind": "track_ids", "ids": []})
        assert result == []

    def test_playlist_scope_hands_rbox_the_id_as_text(self):
        # The UI sends a number; rbox raised "'int' object cannot be cast as 'str'" and the
        # whole playlist scope answered 500 (PC 2026-12-19). A MagicMock takes anything.
        def contents(playlist_id):
            if not isinstance(playlist_id, str):
                raise TypeError("argument 'id': 'int' object cannot be cast as 'str'")
            return ["row"] if playlist_id == "156054080" else []

        live = SimpleNamespace(db=SimpleNamespace(get_playlist_contents=contents))
        engine = FormatSwapEngine(live, "aiff")
        assert engine.enumerate_scope({"kind": "playlist", "playlist_id": 156054080}) == ["row"]
        assert engine.enumerate_scope({"kind": "playlist", "playlist_id": 1}) == []

    def test_playlist_scope_requires_id(self):
        engine = FormatSwapEngine(MagicMock(), "aiff")
        with pytest.raises(ValueError, match="playlist_id"):
            engine.enumerate_scope({"kind": "playlist"})

    def test_path_scope_requires_path(self):
        engine = FormatSwapEngine(MagicMock(), "aiff")
        with pytest.raises(ValueError, match="path"):
            engine.enumerate_scope({"kind": "path"})

    def test_skips_already_target_ext(self):
        live_db = MagicMock()
        c1 = MagicMock(folder_path="/a/song.m4a", file_type=4, file_size=100, id="1")
        c1.rb_local_deleted = False
        c2 = MagicMock(folder_path="/a/song.aiff", file_type=12, file_size=500, id="2")
        c2.rb_local_deleted = False
        live_db.db.get_contents.return_value = [c1, c2]
        engine = FormatSwapEngine(live_db, "aiff")
        # Filter step
        assert engine._track_needs_conversion(c1) is True
        assert engine._track_needs_conversion(c2) is False


class TestDryRun:
    def test_empty_scope_returns_zero(self):
        live_db = MagicMock()
        live_db.db.get_contents.return_value = []
        live_db.db.get_content_by_id.return_value = None
        engine = FormatSwapEngine(live_db, "aiff")
        result = engine.dry_run({"kind": "track_ids", "ids": []})
        assert result.tracks == []
        assert result.total_source_mb == 0.0
        assert result.estimated_target_mb == 0.0
        assert result.drive_check_pass is True  # nothing requested = pass

    def test_target_file_type_ignores_legacy_library_rows(self):
        # Older builds wrote AIFF rows with FileType 6. The engine must use
        # the verified code, not copy whatever an existing row carries.
        legacy = MagicMock(folder_path="/a/old.aiff", file_type=6, file_size=500, id="9")
        legacy.rb_local_deleted = False
        live_db = MagicMock()
        live_db.db.get_contents.return_value = [legacy]
        live_db.db.get_content_by_id.return_value = None
        engine = FormatSwapEngine(live_db, "aiff")
        result = engine.dry_run({"kind": "track_ids", "ids": []})
        assert result.target_file_type == FILE_TYPE_AIFF == 12

    def test_invalid_scope_returns_error(self):
        live_db = MagicMock()
        live_db.db.get_contents.return_value = []
        engine = FormatSwapEngine(live_db, "aiff")
        result = engine.dry_run({"kind": "path"})  # missing path
        assert result.error is not None
        assert result.tracks == []


class TestManifestListing:
    def test_empty_backup_dir_returns_empty(self, tmp_path, monkeypatch):
        # Redirect _backup_root to an empty tmp dir
        from app import library_format_swap as mod

        monkeypatch.setattr(mod, "_backup_root", lambda: tmp_path / "no-such-dir")
        assert FormatSwapEngine.list_manifests() == []

    def test_lists_manifests_newest_first(self, tmp_path, monkeypatch):
        from app import library_format_swap as mod

        backup_root = tmp_path / "backups"
        backup_root.mkdir()
        monkeypatch.setattr(mod, "_backup_root", lambda: backup_root)

        for ts in ("20260601-100000", "20260602-200000", "20260603-300000"):
            sub = backup_root / ts
            sub.mkdir()
            (sub / f"manifest-{ts}.json").write_text(
                json.dumps(
                    {
                        "timestamp": ts,
                        "target": "aiff",
                        "tracks": [],
                        "scope": {"kind": "all_m4a"},
                        "batch_id": ts,
                    }
                )
            )

        result = FormatSwapEngine.list_manifests()
        assert len(result) == 3
        # Sorted newest-first
        assert result[0]["timestamp"] == "20260603-300000"
        assert result[-1]["timestamp"] == "20260601-100000"
        assert all(r["target"] == "aiff" for r in result)
        assert all(r["scope_kind"] == "all_m4a" for r in result)


class TestRollback:
    def test_rejects_missing_manifest(self, tmp_path, monkeypatch):
        from app import library_format_swap as mod

        monkeypatch.setattr(mod, "_backup_root", lambda: tmp_path / "none")
        monkeypatch.setattr(mod, "_check_rekordbox_running", lambda: False)
        engine = FormatSwapEngine(MagicMock(), "aiff")
        with pytest.raises(FileNotFoundError, match="manifest not found"):
            engine.rollback("manifest-doesnotexist.json")

    def test_rejects_when_rekordbox_running(self):
        from app import library_format_swap as mod

        with patch.object(mod, "_check_rekordbox_running", return_value=True):
            engine = FormatSwapEngine(MagicMock(), "aiff")
            with pytest.raises(RuntimeError, match="Rekordbox"):
                engine.rollback("anything.json")

    def test_restores_audio_files_from_manifest(self, tmp_path, monkeypatch):
        from app import library_format_swap as mod

        # Build a fake batch on disk
        music = tmp_path / "music"
        music.mkdir()
        backups = tmp_path / "backups" / "20260101-000000"
        backups.mkdir(parents=True)

        # The "renamed-out" m4a backup + "converted" aiff
        orig_path = music / "song.m4a"
        backup_path = music / "song.m4a.backup-20260101-000000"
        new_path = music / "song.aiff"
        backup_path.write_bytes(b"original m4a bytes")
        new_path.write_bytes(b"converted aiff bytes")

        manifest = {
            "timestamp": "20260101-000000",
            "db_backups": {},  # no DB ops for this test
            "tracks": [
                {
                    "id": "1",
                    "original": {
                        "folder_path": str(orig_path),
                        "file_name_l": "song.m4a",
                        "file_type": 4,
                        "file_size": 18,
                        "audio_backup": str(backup_path),
                    },
                    "new": {
                        "folder_path": str(new_path),
                        "file_name_l": "song.aiff",
                        "file_type": 12,
                        "file_size": 21,
                    },
                }
            ],
        }
        manifest_file = backups / "manifest-20260101-000000.json"
        manifest_file.write_text(json.dumps(manifest))

        monkeypatch.setattr(mod, "_backup_root", lambda: tmp_path / "backups")
        monkeypatch.setattr(mod, "_check_rekordbox_running", lambda: False)

        row = _make_content("1", folder_path=str(new_path), file_type=12, file_size=21)
        row.file_name_l = "song.aiff"
        live = MagicMock()
        live.db.get_content_by_id.return_value = row
        engine = FormatSwapEngine(live, "aiff")
        result = engine.rollback("manifest-20260101-000000.json")

        assert result["audio_restored"] == 1
        assert result["target_deleted"] == 1
        assert result["rows_restored"] == 1
        assert orig_path.exists()
        assert orig_path.read_bytes() == b"original m4a bytes"
        assert not new_path.exists()
        assert not backup_path.exists()  # renamed away
        assert (row.folder_path, row.file_name_l, row.file_type, row.file_size) == (
            str(orig_path),
            "song.m4a",
            4,
            18,
        )


class TestBatchTracking:
    def test_get_batch_returns_none_for_unknown_id(self):
        from app.library_format_swap import get_batch

        assert get_batch("nonexistent-batch-id") is None


# ── Library-subset enumeration ──────────────────────────────────────────────


def _make_content(
    cid: str,
    *,
    folder_path: str = "/m/track.m4a",
    file_type: int = FILE_TYPE_M4A,
    file_size: int = 100,
    rating: int = 0,
    color_id: int = 0,
    deleted: bool = False,
):
    """Build a MagicMock that quacks like an rbox Content row."""
    c = MagicMock()
    c.id = cid
    c.folder_path = folder_path
    c.file_type = file_type
    c.file_size = file_size
    c.rating = rating
    c.color_id = color_id
    c.rb_local_deleted = deleted
    return c


def _build_live_db(contents, *, track_to_tag_ids=None):
    live = MagicMock()
    live.db.get_contents.return_value = contents
    live.track_to_tag_ids = track_to_tag_ids or {}
    return live


class TestEnumerateLibrarySubset:
    """One assertion per subset_kind branch in _enumerate_by_subset."""

    def _fixture(self):
        # Mixed contents across every dimension exercised by the dispatcher
        return [
            _make_content("1", folder_path="/m/a.m4a", file_type=4, rating=0, color_id=0),
            _make_content("2", folder_path="/m/b.mp3", file_type=1, rating=4, color_id=1),
            _make_content("3", folder_path="/m/c.flac", file_type=5, rating=0, color_id=2),
            _make_content("4", folder_path="/m/d.aiff", file_type=12, rating=5, color_id=0),
            _make_content("5", folder_path="/m/e.wav", file_type=11, rating=3, color_id=3),
            _make_content("6", folder_path="/m/del.m4a", file_type=4, deleted=True),
        ]

    def test_subset_all_skips_deleted(self):
        live = _build_live_db(self._fixture())
        engine = FormatSwapEngine(live, "aiff")
        ids = [c.id for c in engine._enumerate_by_subset({"subset_kind": "all"})]
        assert ids == ["1", "2", "3", "4", "5"]

    def test_subset_all_lossy(self):
        live = _build_live_db(self._fixture())
        engine = FormatSwapEngine(live, "aiff")
        ids = [c.id for c in engine._enumerate_by_subset({"subset_kind": "all_lossy"})]
        assert set(ids) == {"1", "2"}  # .m4a + .mp3

    def test_subset_all_lossless(self):
        live = _build_live_db(self._fixture())
        engine = FormatSwapEngine(live, "aiff")
        ids = [c.id for c in engine._enumerate_by_subset({"subset_kind": "all_lossless"})]
        assert set(ids) == {"3", "4", "5"}  # .flac + .aiff + .wav

    def test_subset_by_file_type_m4a(self):
        live = _build_live_db(self._fixture())
        engine = FormatSwapEngine(live, "aiff")
        ids = [
            c.id
            for c in engine._enumerate_by_subset(
                {"subset_kind": "by_file_type", "file_type": FILE_TYPE_M4A}
            )
        ]
        assert ids == ["1"]

    def test_subset_ranked(self):
        live = _build_live_db(self._fixture())
        engine = FormatSwapEngine(live, "aiff")
        ids = [c.id for c in engine._enumerate_by_subset({"subset_kind": "ranked"})]
        assert set(ids) == {"2", "4", "5"}

    def test_subset_unranked(self):
        live = _build_live_db(self._fixture())
        engine = FormatSwapEngine(live, "aiff")
        ids = [c.id for c in engine._enumerate_by_subset({"subset_kind": "unranked"})]
        assert set(ids) == {"1", "3"}

    def test_subset_by_color(self):
        live = _build_live_db(self._fixture())
        engine = FormatSwapEngine(live, "aiff")
        ids = [
            c.id for c in engine._enumerate_by_subset({"subset_kind": "by_color", "color_id": 1})
        ]
        assert ids == ["2"]

    def test_subset_uncolored(self):
        live = _build_live_db(self._fixture())
        engine = FormatSwapEngine(live, "aiff")
        ids = [c.id for c in engine._enumerate_by_subset({"subset_kind": "uncolored"})]
        assert set(ids) == {"1", "4"}

    def test_subset_by_mytag(self):
        # tag-id 99 is on tracks 2 + 4
        mapping = {"2": ["99"], "3": ["7"], "4": ["99", "12"]}
        live = _build_live_db(self._fixture(), track_to_tag_ids=mapping)
        engine = FormatSwapEngine(live, "aiff")
        ids = [c.id for c in engine._enumerate_by_subset({"subset_kind": "by_mytag", "tag_id": 99})]
        assert set(ids) == {"2", "4"}


class TestAllM4aBackwardCompat:
    def test_all_m4a_matches_by_file_type_4(self):
        contents = [
            _make_content("1", folder_path="/m/a.m4a", file_type=4),
            _make_content("2", folder_path="/m/b.mp3", file_type=1),
            _make_content("3", folder_path="/m/c.m4a", file_type=4),
        ]
        live = _build_live_db(contents)
        engine = FormatSwapEngine(live, "aiff")
        legacy = engine.enumerate_scope({"kind": "all_m4a"})
        new = engine.enumerate_scope(
            {
                "kind": "library_subset",
                "subset_kind": "by_file_type",
                "file_type": FILE_TYPE_M4A,
            }
        )
        assert [c.id for c in legacy] == [c.id for c in new] == ["1", "3"]


class TestLibrarySubsetMissingRequiredParam:
    def test_by_color_without_color_id(self):
        engine = FormatSwapEngine(_build_live_db([]), "aiff")
        with pytest.raises(ValueError, match="color_id"):
            engine.enumerate_scope({"kind": "library_subset", "subset_kind": "by_color"})

    def test_by_mytag_without_tag_id(self):
        engine = FormatSwapEngine(_build_live_db([]), "aiff")
        with pytest.raises(ValueError, match="tag_id"):
            engine.enumerate_scope({"kind": "library_subset", "subset_kind": "by_mytag"})

    def test_by_file_type_without_file_type(self):
        engine = FormatSwapEngine(_build_live_db([]), "aiff")
        with pytest.raises(ValueError, match="file_type"):
            engine.enumerate_scope({"kind": "library_subset", "subset_kind": "by_file_type"})

    def test_library_subset_without_subset_kind(self):
        engine = FormatSwapEngine(_build_live_db([]), "aiff")
        with pytest.raises(ValueError, match="subset_kind"):
            engine.enumerate_scope({"kind": "library_subset"})

    def test_unknown_subset_kind_raises(self):
        engine = FormatSwapEngine(_build_live_db([]), "aiff")
        with pytest.raises(ValueError, match="subset_kind"):
            engine.enumerate_scope({"kind": "library_subset", "subset_kind": "nonsense"})


class TestMasterDbWriteLock:
    """`master.db` writers must hold `_db_write_lock` from app.database.

    The engine shipped with a private `_engine_lock` and a comment claiming it
    "serialises every rbox.MasterDb mutation" — it did not: every other writer
    in the app takes a different lock object, so a concurrent comment/MyTag
    edit could clobber the new `folder_path` and leave master.db pointing at a
    file that had just been renamed to `.backup-<ts>`.

    Checked structurally rather than with an allowlist of method names — an
    allowlist drifts the moment someone adds a write path.
    """

    MUTATION_SITES = {
        "update_content": "per-track path/type/size rewrite",
        "_backup_master_db": "torn 3-file snapshot of a live WAL database",
    }

    @staticmethod
    def _module_tree():
        import ast
        from pathlib import Path

        import app.library_format_swap as mod

        return ast.parse(Path(mod.__file__).read_text(encoding="utf-8"))

    @staticmethod
    def _guarded_by_db_lock(tree, target_line: int) -> bool:
        """True if `target_line` sits inside a `with db_lock():` block."""
        import ast

        for node in ast.walk(tree):
            if not isinstance(node, ast.With):
                continue
            takes_db_lock = any(
                isinstance(item.context_expr, ast.Call)
                and getattr(item.context_expr.func, "id", None) == "db_lock"
                for item in node.items
            )
            if not takes_db_lock:
                continue
            end = getattr(node, "end_lineno", node.lineno)
            if node.lineno <= target_line <= end:
                return True
        return False

    def test_db_lock_is_the_global_write_lock(self):
        """Not a second private RLock that only serialises this module."""
        import app.database as db_mod
        import app.library_format_swap as mod

        assert mod.db_lock is db_mod.db_lock
        with mod.db_lock():
            assert db_mod._db_write_lock._is_owned()

    @pytest.mark.parametrize("callee", sorted(MUTATION_SITES))
    def test_every_master_db_mutation_holds_the_lock(self, callee):
        import ast

        tree = self._module_tree()
        sites = [
            n
            for n in ast.walk(tree)
            if isinstance(n, ast.Call)
            and (getattr(n.func, "attr", None) == callee or getattr(n.func, "id", None) == callee)
        ]
        assert sites, f"no call site found for {callee} — did it get renamed?"
        unguarded = [n.lineno for n in sites if not self._guarded_by_db_lock(tree, n.lineno)]
        assert not unguarded, (
            f"{callee} ({self.MUTATION_SITES[callee]}) called outside `with db_lock():` "
            f"at line(s) {unguarded}"
        )

    def test_rollback_never_copies_a_database_file(self):
        """PC 2026-11-28: copy2 of the snapshot over the open master.db failed on the
        mapped -shm and broke every read of the running session. Rollback works per
        row; the snapshot stays a manual emergency backup."""
        import ast

        tree = self._module_tree()
        funcs = [
            n
            for n in ast.walk(tree)
            if isinstance(n, ast.FunctionDef) and n.name in ("rollback", "_rollback_track")
        ]
        assert len(funcs) == 2
        copies = [
            n.lineno
            for f in funcs
            for n in ast.walk(f)
            if isinstance(n, ast.Call)
            and (getattr(n.func, "attr", None) or getattr(n.func, "id", None))
            in ("copy2", "copy", "copyfile", "move", "replace", "_backup_master_db")
        ]
        assert not copies, f"rollback copies/replaces files at line(s) {copies}"


# ── PC-test 2026-11-28 regressions ──────────────────────────────────────────

_JPEG = b"\xff\xd8\xff\xe0" + b"cover-bytes" * 20


def _tiny_aiff(path: Path) -> Path:
    """Smallest AIFF mutagen accepts: COMM + SSND, 10 stereo 16-bit frames, 44.1 kHz."""
    import struct

    frames = 10
    comm = struct.pack(">hIh", 2, frames, 16) + bytes.fromhex("400eac44000000000000")
    ssnd = struct.pack(">II", 0, 0) + b"\x00\x00" * 2 * frames
    body = (
        b"AIFF"
        + b"COMM"
        + struct.pack(">I", len(comm))
        + comm
        + b"SSND"
        + struct.pack(">I", len(ssnd))
        + ssnd
    )
    path.write_bytes(b"FORM" + struct.pack(">I", len(body)) + body)
    return path


def _mp3_with_cover(path: Path) -> Path:
    from mutagen.id3 import APIC, ID3

    path.write_bytes(b"\xff\xfb\x90\x00" + b"\x00" * 400)
    tags = ID3()
    tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=_JPEG))
    tags.save(str(path))
    return path


@pytest.fixture
def origin_store(tmp_path, monkeypatch):
    """An own, empty quality store for the test."""
    monkeypatch.setenv(store.ENV_DB_PATH, str(tmp_path / "quality.db"))
    store.close()
    yield
    store.close()


# What ffprobe says about a 16-bit 44.1 kHz stereo AIFF.
AIFF_AUDIO = {"bit_rate": 1411, "bit_depth": 16, "sample_rate": 44100}


@pytest.fixture
def swap_env(tmp_path, monkeypatch):
    """One m4a library row on disk + an engine wired to tmp dirs; ffmpeg faked."""
    music = tmp_path / "music"
    music.mkdir()
    src = music / "a.m4a"
    src.write_bytes(b"m4a-original" * 100)
    content = _make_content("7", folder_path=str(src), file_type=FILE_TYPE_M4A, file_size=1200)
    content.file_name_l = src.name
    live = MagicMock()
    live.db.get_content_by_id.return_value = content
    live.tracks = {"7": {"ID": "7", "path": str(src)}}
    monkeypatch.setattr(lfs, "_backup_root", lambda: tmp_path / "backups")
    monkeypatch.setattr(lfs, "_rekordbox_dir", lambda: tmp_path / "rb")
    monkeypatch.setattr(lfs, "_check_rekordbox_running", lambda: False)
    monkeypatch.setattr(lfs, "_probe_sample_rate", lambda _p: 44100)
    # Faked encodes are no audio; TestOutputPreflight / TestRowValues drive the real ones.
    monkeypatch.setattr(lfs, "_check_output", lambda _src, _out: None)
    monkeypatch.setattr(lfs, "_probe_row_audio", lambda _p: dict(AIFF_AUDIO))
    return SimpleNamespace(
        src=src,
        dst=music / "a.aiff",
        work=music / "a.lms-convert.aiff",
        content=content,
        live=live,
        engine=FormatSwapEngine(live, "aiff"),
        scope={"kind": "track_ids", "ids": ["7"]},
        backups=tmp_path / "backups",
        rb=tmp_path / "rb",
    )


def _fake_encode(src, dst, sample_rate, target, ffmpeg_bin=None):
    dst.write_bytes(b"A" * 4096)


class TestRekordboxRunningBatch:
    def test_refused_batch_is_stored_finished_with_the_error(self, monkeypatch):
        # Raised before _store_batch, the UI polled /batch/<id> into a 404 forever.
        monkeypatch.setattr(lfs, "_check_rekordbox_running", lambda: True)
        engine = FormatSwapEngine(MagicMock(), "aiff")
        with pytest.raises(RuntimeError, match="Rekordbox is running"):
            engine.execute({"kind": "track_ids", "ids": ["1"]}, batch_id="rb-running-1")
        stored = _get_batch("rb-running-1")
        assert stored is not None
        assert stored.finished is True
        assert "Rekordbox is running" in (stored.error or "")
        assert stored.tracks_converted == 0

    def test_execute_route_answers_409_before_starting_a_batch(self, monkeypatch, auth_token):
        import httpx

        from app import main

        live = SimpleNamespace(mode="live", active_db=SimpleNamespace(list_mytags=lambda: []))
        monkeypatch.setattr(main, "db", live)
        monkeypatch.setattr(main, "_is_rekordbox_running", lambda: True)

        def _tripwire(*_a, **_k):
            raise AssertionError("engine built while Rekordbox runs")

        monkeypatch.setattr(lfs, "FormatSwapEngine", _tripwire)

        async def _go():
            transport = httpx.ASGITransport(app=main.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
                return await c.post(
                    "/api/library/format-swap/execute",
                    json={"target": "aiff", "scope": {"kind": "track_ids", "ids": ["1"]}},
                    headers=auth_token,
                )

        r = asyncio.run(_go())
        assert r.status_code == 409, r.text
        assert r.json()["detail"].startswith("Rekordbox is running")


@pytest.mark.parametrize(
    ("route", "method", "mode"),
    [("execute", "execute", "in_place"), ("export", "export_copies", "export_copies")],
)
class TestBatchIsKnownBeforeItsThread:
    """The UI polls as soon as the route has answered; the engine stores its own entry only
    after the Rekordbox scan and the planning."""

    def _run(self, monkeypatch, auth_token, tmp_path, route, method, work, until_finished):
        import httpx

        from app import main

        live = SimpleNamespace(mode="live", active_db=SimpleNamespace(list_mytags=lambda: []))
        monkeypatch.setattr(main, "db", live)
        monkeypatch.setattr(main, "_is_rekordbox_running", lambda: False)
        monkeypatch.setattr(main, "_validate_export_dir", lambda _d: tmp_path / "out")
        monkeypatch.setattr(
            lfs.ffmpeg_resolver,
            "resolve_for_encoder",
            lambda enc: ResolvedFfmpeg(available=True, binary="ff", source="x", reason=None),
        )
        monkeypatch.setattr(FormatSwapEngine, method, work)

        async def go():
            transport = httpx.ASGITransport(app=main.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
                r = await c.post(
                    f"/api/library/format-swap/{route}",
                    json={
                        "target": "aiff",
                        "scope": {"kind": "track_ids", "ids": ["1"]},
                        "dest_dir": str(tmp_path),
                    },
                    headers=auth_token,
                )
                assert r.status_code == 200, r.text
                url = f"/api/library/format-swap/batch/{r.json()['batch_id']}"
                for _ in range(100):
                    poll = await c.get(url)
                    if not until_finished or poll.status_code != 200 or poll.json()["finished"]:
                        return poll
                    await asyncio.sleep(0.05)
                return poll

        return asyncio.run(go())

    def test_first_poll_is_answered(self, monkeypatch, auth_token, tmp_path, route, method, mode):
        import threading

        planning = threading.Event()
        try:
            poll = self._run(
                monkeypatch,
                auth_token,
                tmp_path,
                route,
                method,
                lambda *_a, **_k: planning.wait(10),
                until_finished=False,
            )
        finally:
            planning.set()
        assert poll.status_code == 200, poll.text
        assert (poll.json()["finished"], poll.json()["mode"]) == (False, mode)

    def test_error_while_planning_ends_the_batch(
        self, monkeypatch, auth_token, tmp_path, route, method, mode
    ):
        def broken(*_a, **_k):
            raise TypeError("no such playlist")

        poll = self._run(
            monkeypatch, auth_token, tmp_path, route, method, broken, until_finished=True
        )
        assert poll.status_code == 200, poll.text
        assert poll.json()["finished"] is True
        assert poll.json()["error"] == "TypeError: no such playlist"


class TestInPlaceFileSafety:
    def test_converted_file_lands_under_the_target_name(self, swap_env, monkeypatch):
        calls: list[Path] = []

        def _fake(src, dst, sample_rate, target, ffmpeg_bin=None):
            calls.append(dst)
            dst.write_bytes(b"A" * 4096)

        monkeypatch.setattr(lfs, "_run_ffmpeg_convert", _fake)
        res = swap_env.engine.execute(swap_env.scope)
        assert res.tracks_converted == 1, res.failures
        assert calls == [swap_env.work]  # ffmpeg writes the work file, never the target
        assert swap_env.dst.read_bytes() == b"A" * 4096
        assert not swap_env.work.exists()
        assert not swap_env.src.exists()  # renamed to .backup-<ts>
        assert swap_env.content.folder_path == swap_env.dst.as_posix()
        assert swap_env.content.file_type == FILE_TYPE_AIFF
        # The loaded library follows: the old path no longer exists on disk.
        assert swap_env.live.tracks["7"]["path"] == swap_env.dst.as_posix()

    def test_failed_encode_leaves_no_partial_file(self, swap_env, monkeypatch):
        def _fake(src, dst, sample_rate, target, ffmpeg_bin=None):
            dst.write_bytes(b"partial" * 1000)
            raise RuntimeError("ffmpeg failed: rc=15")

        monkeypatch.setattr(lfs, "_run_ffmpeg_convert", _fake)
        original = swap_env.src.read_bytes()
        res = swap_env.engine.execute(swap_env.scope)
        assert res.tracks_failed == 1 and res.tracks_converted == 0
        assert "rc=15" in res.failures[0]["error"]
        assert not swap_env.work.exists()
        assert not swap_env.dst.exists()
        assert swap_env.src.read_bytes() == original
        swap_env.live.db.update_content.assert_not_called()

    def test_leftover_work_file_of_a_killed_run_is_replaced(self, swap_env, monkeypatch):
        swap_env.work.write_bytes(b"truncated by a kill")

        def _fake(src, dst, sample_rate, target, ffmpeg_bin=None):
            assert not dst.exists(), "stale work file not cleared"
            dst.write_bytes(b"B" * 4096)

        monkeypatch.setattr(lfs, "_run_ffmpeg_convert", _fake)
        res = swap_env.engine.execute(swap_env.scope)
        assert res.tracks_converted == 1
        assert swap_env.dst.read_bytes() == b"B" * 4096

    def test_existing_target_file_is_never_overwritten(self, swap_env, monkeypatch):
        # ffmpeg -y overwrote a sibling 'a.aiff'; a rollback then deleted it.
        swap_env.dst.write_bytes(b"someone else's aiff")

        def _tripwire(*_a, **_k):
            raise AssertionError("encoded over an existing file")

        monkeypatch.setattr(lfs, "_run_ffmpeg_convert", _tripwire)
        dry = swap_env.engine.dry_run(swap_env.scope)
        assert dry.tracks[0]["target_exists"] is True
        assert "already exist" in (dry.warning or "")
        res = swap_env.engine.execute(swap_env.scope)
        assert res.tracks_failed == 1
        assert "target file already exists" in res.failures[0]["error"]
        assert swap_env.dst.read_bytes() == b"someone else's aiff"
        assert swap_env.src.exists()
        swap_env.live.db.update_content.assert_not_called()

    def test_aif_source_is_already_aiff(self):
        engine = FormatSwapEngine(MagicMock(), "aiff")
        assert engine._track_needs_conversion(_make_content("1", folder_path="/m/x.AIF")) is False
        assert engine._track_needs_conversion(_make_content("2", folder_path="/m/x.m4a")) is True


class TestPcmBitDepth:
    @pytest.mark.parametrize(
        ("stream", "expected"),
        [
            ({"bits_per_raw_sample": "24", "bits_per_sample": 0}, 24),  # FLAC 24
            ({"bits_per_raw_sample": "N/A", "bits_per_sample": 24}, 24),  # WAV 24
            ({"bits_per_raw_sample": "16", "bits_per_sample": 0}, 16),
            ({"bits_per_sample": 0}, None),  # AAC / MP3
        ],
    )
    def test_probe_bit_depth(self, monkeypatch, stream, expected):
        out = json.dumps({"streams": [stream]})
        monkeypatch.setattr(lfs, "_ffprobe_bin", lambda: "ffprobe")
        monkeypatch.setattr(
            lfs.subprocess, "run", lambda *_a, **_k: SimpleNamespace(stdout=out, returncode=0)
        )
        assert lfs._probe_bit_depth(Path("/m/x.flac")) == expected

    @pytest.mark.parametrize(
        ("target", "depth", "codec"),
        [
            ("aiff", 24, "pcm_s24be"),  # the aiff muxer has no pcm_s24le tag
            ("wav", 24, "pcm_s24le"),
            ("aiff", 16, None),
            ("wav", None, None),
            ("flac", 24, None),  # flac keeps the source depth by itself
            ("mp3", 24, None),
        ],
    )
    def test_codec_keeps_24_bit(self, monkeypatch, target, depth, codec):
        monkeypatch.setattr(lfs, "_probe_bit_depth", lambda _p: depth)
        assert lfs._pcm_codec_for(Path("/m/x.flac"), target) == codec

    def test_cmd_uses_the_24_bit_codec(self):
        cmd = _build_ffmpeg_cmd(
            Path("/m/x.flac"), Path("/m/x.aiff"), 44100, "aiff", "ff", None, "pcm_s24be"
        )
        assert cmd[cmd.index("-c:a") + 1] == "pcm_s24be"

    def test_24_bit_source_fails_instead_of_truncating(self, monkeypatch):
        monkeypatch.setattr(lfs, "_probe_bit_depth", lambda _p: 24)
        monkeypatch.setattr(
            lfs.ffmpeg_resolver,
            "resolve_for_encoder",
            lambda enc: ResolvedFfmpeg(available=False, binary=None, source=None, reason="none"),
        )
        monkeypatch.setattr(lfs, "_exec_ffmpeg", lambda *_a: pytest.fail("encoded at 16 bit"))
        with pytest.raises(RuntimeError, match="pcm_s24be"):
            lfs._run_ffmpeg_convert(Path("/m/x.flac"), Path("/m/x.aiff"), 44100, "aiff", "ff")

    def test_24_bit_encode_uses_a_binary_with_that_encoder(self, monkeypatch):
        cmds: list[list[str]] = []
        monkeypatch.setattr(lfs, "_probe_bit_depth", lambda _p: 24)
        monkeypatch.setattr(
            lfs.ffmpeg_resolver,
            "resolve_for_encoder",
            lambda enc: ResolvedFfmpeg(
                available=True, binary=f"full-{enc}", source="x", reason=None
            ),
        )
        monkeypatch.setattr(lfs, "_exec_ffmpeg", lambda cmd, dst: cmds.append(cmd))
        monkeypatch.setattr(lfs, "_embed_cover", lambda *_a: False)
        lfs._run_ffmpeg_convert(Path("/m/x.wav"), Path("/m/x.aiff"), 44100, "aiff", "stripped")
        assert cmds[0][0] == "full-pcm_s24be"
        assert cmds[0][cmds[0].index("-c:a") + 1] == "pcm_s24be"


class TestCoverCopy:
    def test_cover_lands_in_an_aiff(self, tmp_path):
        from mutagen.aiff import AIFF

        src = _mp3_with_cover(tmp_path / "s.mp3")
        dst = _tiny_aiff(tmp_path / "d.aiff")
        assert lfs._embed_cover(src, dst) is True
        pics = AIFF(str(dst)).tags.getall("APIC")
        assert [p.data for p in pics] == [_JPEG]

    def test_cover_lands_in_an_mp3(self, tmp_path):
        from mutagen.id3 import ID3

        src = _mp3_with_cover(tmp_path / "s.mp3")
        dst = tmp_path / "d.mp3"
        dst.write_bytes(b"\xff\xfb\x90\x00" + b"\x00" * 400)
        assert lfs._embed_cover(src, dst) is True
        assert [p.data for p in ID3(str(dst)).getall("APIC")] == [_JPEG]

    def test_source_without_cover_leaves_the_file_alone(self, tmp_path):
        src = tmp_path / "s.mp3"
        src.write_bytes(b"\xff\xfb\x90\x00" + b"\x00" * 400)
        dst = _tiny_aiff(tmp_path / "d.aiff")
        before = dst.read_bytes()
        assert lfs._embed_cover(src, dst) is False
        assert dst.read_bytes() == before

    @pytest.mark.parametrize(("target", "embeds"), [("aiff", True), ("mp3", True), ("wav", False)])
    def test_in_place_convert_copies_the_cover(self, monkeypatch, target, embeds):
        # -vn dropped every cover; the stripped PATH ffmpeg cannot stream-copy one into AIFF.
        seen: list[Path] = []
        monkeypatch.setattr(lfs, "_probe_bit_depth", lambda _p: 16)
        monkeypatch.setattr(lfs, "_probe_bitrate_bps", lambda _p: 256_000)
        monkeypatch.setattr(lfs, "_exec_ffmpeg", lambda *_a: None)
        monkeypatch.setattr(lfs, "_embed_cover", lambda s, d: seen.append(d) or True)
        dst = Path(f"/m/x.lms-convert.{target}")
        lfs._run_ffmpeg_convert(Path("/m/x.m4a"), dst, 44100, target, "ff")
        assert seen == ([dst] if embeds else [])


class _FakeRbox:
    """Hands out a copy per get_content_by_id; only update_content persists it (as rbox)."""

    def __init__(self, rows):
        self.rows = {cid: dict(row) for cid, row in rows.items()}
        self.writes: list[str] = []
        self.fail: Exception | None = None

    def get_content_by_id(self, cid):
        row = self.rows.get(str(cid))
        return None if row is None else SimpleNamespace(id=str(cid), **row)

    def update_content(self, item):
        if self.fail is not None:
            raise self.fail
        self.writes.append(item.id)
        self.rows[item.id] = {k: v for k, v in vars(item).items() if k != "id"}
        return True


@pytest.fixture
def rollback_env(swap_env, monkeypatch):
    """swap_env on a fake master.db with one m4a row; ``convert()`` runs one aiff batch."""
    fake = _FakeRbox(
        {
            "7": {
                "folder_path": str(swap_env.src),
                "file_name_l": swap_env.src.name,
                "file_type": FILE_TYPE_M4A,
                "file_size": 1200,
                "commnt": "",
                "rating": 0,
            }
        }
    )
    swap_env.live.db = fake
    swap_env.fake = fake
    swap_env.rb.mkdir()
    (swap_env.rb / "master.db").write_bytes(b"live db")
    (swap_env.rb / "master.db-wal").write_bytes(b"live wal")

    def convert() -> str:
        monkeypatch.setattr(lfs, "_run_ffmpeg_convert", _fake_encode)
        res = swap_env.engine.execute(swap_env.scope)
        assert res.tracks_converted == 1, res.failures
        assert fake.rows["7"]["folder_path"] == swap_env.dst.as_posix()
        return Path(res.manifest_path).name

    swap_env.convert = convert
    return swap_env


def _write_manifest(tmp_path, tracks, target="aiff"):
    folder = tmp_path / "backups" / "20260101-000000"
    folder.mkdir(parents=True)
    manifest = {
        "timestamp": "20260101-000000",
        "target": target,
        "db_backups": {},
        "tracks": tracks,
    }
    (folder / "manifest-20260101-000000.json").write_text(json.dumps(manifest))
    return "manifest-20260101-000000.json"


class TestPerTrackRollback:
    """Rollback undoes the batch row by row and never copies the master.db snapshot back."""

    def test_restores_the_batch_columns_and_keeps_later_edits(self, rollback_env):
        env = rollback_env
        original = env.src.read_bytes()
        stored = env.src.as_posix()  # Rekordbox stores "C:/..."; restored verbatim
        env.fake.rows["7"]["folder_path"] = stored
        manifest = env.convert()
        # Edits after the batch: one on the converted row, one in another master.db page.
        env.fake.rows["7"]["commnt"] = "edited after the batch"
        env.fake.rows["7"]["rating"] = 5
        (env.rb / "master.db").write_bytes(b"live db, later edits")

        res = env.engine.rollback(manifest)

        assert (res["rows_restored"], res["audio_restored"], res["target_deleted"]) == (1, 1, 1)
        assert res["skipped"] == [] and res["aborted"] is False
        row = env.fake.rows["7"]
        assert (row["folder_path"], row["file_name_l"], row["file_type"], row["file_size"]) == (
            stored,
            "a.m4a",
            FILE_TYPE_M4A,
            1200,
        )
        assert (row["commnt"], row["rating"]) == ("edited after the batch", 5)
        assert env.src.read_bytes() == original
        assert not env.dst.exists()
        assert not list(env.src.parent.glob("*.backup-*"))
        assert env.live.tracks["7"]["path"] == stored
        env.live.load.assert_not_called()  # nothing was swapped under the session
        assert (env.rb / "master.db").read_bytes() == b"live db, later edits"
        assert (env.rb / "master.db-wal").read_bytes() == b"live wal"
        snap = Path(res["emergency_backup_dir"])
        assert (snap / "master.db").read_bytes() == b"live db"  # kept, never restored
        assert "never restores it" in (snap / "README.txt").read_text(encoding="utf-8")

    def test_row_write_holds_the_global_db_lock(self, rollback_env):
        import app.database as db_mod

        manifest = rollback_env.convert()
        held: list[bool] = []
        write = rollback_env.fake.update_content

        def _spy(item):
            held.append(db_mod._db_write_lock._is_owned())
            return write(item)

        rollback_env.fake.update_content = _spy
        rollback_env.engine.rollback(manifest)
        assert held == [True]

    def test_batch_writes_back_a_row_read_inside_the_lock(self, rollback_env):
        # update_content writes the whole row: with the read outside db_lock, an edit
        # landing between that read and the write was lost.
        import app.database as db_mod

        fake = rollback_env.fake
        read, write = fake.get_content_by_id, fake.update_content
        reads: list[tuple[object, bool]] = []
        held: list[bool] = []

        def _read(cid):
            row = read(cid)
            reads.append((row, db_mod._db_write_lock._is_owned()))
            return row

        def _write(item):
            held.append(next(locked for row, locked in reads if row is item))
            return write(item)

        fake.get_content_by_id, fake.update_content = _read, _write
        rollback_env.convert()

        assert held == [True]
        assert reads[0][1] is False  # build_plans reads unlocked; only the written row counts

    def test_row_moved_after_the_batch_is_left_alone(self, rollback_env):
        env = rollback_env
        manifest = env.convert()
        moved = str(env.src.parent / "moved" / "a.aiff")
        env.fake.rows["7"]["folder_path"] = moved
        writes = len(env.fake.writes)

        res = env.engine.rollback(manifest)

        assert (res["rows_restored"], res["audio_restored"], res["target_deleted"]) == (0, 0, 0)
        assert "row now points at" in res["skipped"][0]["reason"]
        assert len(env.fake.writes) == writes
        assert env.fake.rows["7"]["folder_path"] == moved
        assert env.dst.exists() and not env.src.exists()
        assert list(env.src.parent.glob("a.m4a.backup-*"))

    def test_file_at_the_original_name_is_never_overwritten(self, rollback_env):
        env = rollback_env
        manifest = env.convert()
        env.src.write_bytes(b"a new file under the old name")

        res = env.engine.rollback(manifest)

        assert "exists next to its backup" in res["skipped"][0]["reason"]
        assert env.src.read_bytes() == b"a new file under the old name"
        assert env.dst.exists()
        assert env.fake.rows["7"]["folder_path"] == env.dst.as_posix()

    def test_missing_original_audio_keeps_the_converted_file(self, rollback_env):
        env = rollback_env
        manifest = env.convert()
        for backup in env.src.parent.glob("a.m4a.backup-*"):
            backup.unlink()  # the UI says backups stay until the user deletes them

        res = env.engine.rollback(manifest)

        assert "original audio missing" in res["skipped"][0]["reason"]
        assert env.dst.read_bytes() == b"A" * 4096  # the only copy of the track
        assert env.fake.rows["7"]["folder_path"] == env.dst.as_posix()

    def test_second_rollback_changes_nothing(self, rollback_env):
        env = rollback_env
        manifest = env.convert()
        assert env.engine.rollback(manifest)["rows_restored"] == 1
        writes = len(env.fake.writes)

        again = env.engine.rollback(manifest)

        assert (again["rows_restored"], again["audio_restored"], again["target_deleted"]) == (
            0,
            0,
            0,
        )
        assert again["skipped"] == []
        assert len(env.fake.writes) == writes
        assert env.src.exists()

    def test_new_file_at_the_converted_name_survives_a_second_rollback(self, rollback_env):
        # The backup is gone after the first rollback: a file that took the converted
        # name since is not the batch's, and a repeat click must not delete it.
        env = rollback_env
        manifest = env.convert()
        assert env.engine.rollback(manifest)["target_deleted"] == 1
        env.dst.write_bytes(b"a different aiff")
        writes = len(env.fake.writes)

        res = env.engine.rollback(manifest)

        assert (res["rows_restored"], res["audio_restored"], res["target_deleted"]) == (0, 0, 0)
        assert res["skipped"][0]["reason"] == "a.aiff changed since the batch"
        assert env.dst.read_bytes() == b"a different aiff"
        assert env.fake.rows["7"]["folder_path"] == str(env.src)
        assert len(env.fake.writes) == writes

    def test_row_relocated_to_a_new_file_at_the_converted_name_is_left_alone(self, rollback_env):
        # E.g. a purchased AIFF under the old converted name, the row relocated to it.
        env = rollback_env
        manifest = env.convert()
        env.engine.rollback(manifest)
        env.dst.write_bytes(b"purchased aiff" * 10)
        env.fake.rows["7"]["folder_path"] = str(env.dst)
        writes = len(env.fake.writes)

        res = env.engine.rollback(manifest)

        assert (res["rows_restored"], res["audio_restored"], res["target_deleted"]) == (0, 0, 0)
        assert res["skipped"][0]["reason"] == "a.aiff changed since the batch"
        assert env.dst.read_bytes() == b"purchased aiff" * 10
        assert env.fake.rows["7"]["folder_path"] == str(env.dst)
        assert len(env.fake.writes) == writes
        assert env.src.exists()

    def test_converted_file_a_failed_delete_left_goes_on_the_next_rollback(
        self, rollback_env, monkeypatch
    ):
        env = rollback_env
        manifest = env.convert()
        real_unlink = Path.unlink

        def in_use(self, *args, **kwargs):
            if self == env.dst:
                raise PermissionError("in use by a player")
            return real_unlink(self, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", in_use)
        res = env.engine.rollback(manifest)
        assert (res["rows_restored"], res["audio_restored"], res["target_deleted"]) == (1, 1, 0)
        monkeypatch.setattr(Path, "unlink", real_unlink)

        res = env.engine.rollback(manifest)

        assert (res["rows_restored"], res["audio_restored"], res["target_deleted"]) == (0, 0, 1)
        assert res["skipped"] == []
        assert not env.dst.exists() and env.src.exists()

    @pytest.mark.parametrize(
        ("new", "reason"),
        [
            (None, "cannot tell whether a.aiff is the batch's file"),
            ({"file_size": 99}, "a.aiff changed since the batch"),
            ({"file_size": 14}, None),
        ],
    )
    def test_older_manifest_tells_the_converted_file_by_its_row_size(
        self, tmp_path, monkeypatch, new, reason
    ):
        # Manifests without `target_size`: `new.file_size` is the converted file's
        # size; a provisional entry (`new: None`) of that format records none.
        music = tmp_path / "m"
        music.mkdir()
        (music / "a.m4a").write_bytes(b"orig")  # rolled back before: backup gone
        (music / "a.aiff").write_bytes(b"someone's aiff")  # 14 bytes
        if new is not None:
            new = {"folder_path": str(music / "a.aiff"), **new}
        entry = {
            "id": "1",
            "original": {
                "folder_path": str(music / "a.m4a"),
                "file_name_l": "a.m4a",
                "audio_backup": str(music / "a.m4a.backup-ts"),
            },
            "new": new,
        }
        name = _write_manifest(tmp_path, [entry])
        monkeypatch.setattr(lfs, "_backup_root", lambda: tmp_path / "backups")
        monkeypatch.setattr(lfs, "_check_rekordbox_running", lambda: False)
        fake = _FakeRbox({"1": {"folder_path": str(music / "a.m4a"), "file_name_l": "a.m4a"}})
        live = MagicMock()
        live.db = fake

        res = FormatSwapEngine(live, "aiff").rollback(name)

        assert fake.writes == []
        if reason is None:  # the batch's leftover: the size it was written with
            assert res["target_deleted"] == 1 and res["skipped"] == []
            assert not (music / "a.aiff").exists()
        else:
            assert res["target_deleted"] == 0
            assert res["skipped"][0]["reason"] == reason
            assert (music / "a.aiff").read_bytes() == b"someone's aiff"

    def test_provisional_entry_keeps_the_rows_own_strings_and_the_converted_size(
        self, rollback_env, monkeypatch
    ):
        # The entry stays provisional when the row update fails. A rollback restores
        # its FolderPath / FileNameL verbatim, so they are the row's, not str(Path).
        env = rollback_env
        stored = f"{env.src.parent}/./{env.src.name}"  # str(Path(stored)) drops "/./"
        env.fake.rows["7"]["folder_path"] = stored
        env.fake.rows["7"]["file_name_l"] = "A.m4a"
        env.fake.fail = RuntimeError("database is locked")
        monkeypatch.setattr(lfs, "_run_ffmpeg_convert", _fake_encode)

        res = env.engine.execute(env.scope)

        assert (res.tracks_converted, res.tracks_failed) == (0, 1)
        entry = json.loads(Path(res.manifest_path).read_text(encoding="utf-8"))["tracks"][0]
        assert entry["new"] is None
        assert entry["original"]["folder_path"] == stored
        assert entry["original"]["file_name_l"] == "A.m4a"
        assert entry["target_size"] == 4096
        assert env.src.exists() and not env.dst.exists()  # the batch put the file back

    def test_failed_row_write_leaves_an_existing_file_and_a_retry_finishes(self, rollback_env):
        env = rollback_env
        manifest = env.convert()
        env.fake.fail = RuntimeError("database is locked")

        res = env.engine.rollback(manifest)

        assert (res["rows_restored"], res["audio_restored"], res["target_deleted"]) == (0, 1, 0)
        assert "row not reset" in res["skipped"][0]["reason"]
        assert env.fake.rows["7"]["folder_path"] == env.dst.as_posix()
        assert env.dst.exists() and env.src.exists()  # the row's file is still there

        env.fake.fail = None
        res = env.engine.rollback(manifest)

        assert (res["rows_restored"], res["audio_restored"], res["target_deleted"]) == (1, 0, 1)
        assert env.fake.rows["7"]["folder_path"] == str(env.src)
        assert not env.dst.exists()

    def test_original_name_holding_another_file_is_left_alone(self, rollback_env):
        env = rollback_env
        manifest = env.convert()
        env.fake.fail = RuntimeError("database is locked")
        env.engine.rollback(manifest)  # original back, row still on the converted file
        env.fake.fail = None
        env.src.write_bytes(b"other")  # replaced meanwhile: size differs from the original

        res = env.engine.rollback(manifest)

        assert "is another file now" in res["skipped"][0]["reason"]
        assert env.dst.exists()
        assert env.fake.rows["7"]["folder_path"] == env.dst.as_posix()

    def test_rekordbox_starting_mid_rollback_stops_it(self, tmp_path, monkeypatch):
        music = tmp_path / "m"
        music.mkdir()
        rows, tracks = {}, []
        for cid in ("1", "2"):
            (music / f"{cid}.m4a.backup-ts").write_bytes(b"orig")
            (music / f"{cid}.aiff").write_bytes(b"conv")
            rows[cid] = {"folder_path": str(music / f"{cid}.aiff"), "file_name_l": f"{cid}.aiff"}
            tracks.append(
                {
                    "id": cid,
                    "original": {
                        "folder_path": str(music / f"{cid}.m4a"),
                        "file_name_l": f"{cid}.m4a",
                        "audio_backup": str(music / f"{cid}.m4a.backup-ts"),
                    },
                    "new": {"folder_path": str(music / f"{cid}.aiff")},
                }
            )
        name = _write_manifest(tmp_path, tracks)
        monkeypatch.setattr(lfs, "_backup_root", lambda: tmp_path / "backups")
        monkeypatch.setattr(lfs, "_check_rekordbox_running", lambda: False)
        fake = _FakeRbox(rows)
        fake.fail = RuntimeError("Rekordbox is running")
        live = MagicMock()
        live.db = fake

        res = FormatSwapEngine(live, "aiff").rollback(name)

        assert res["aborted"] is True
        assert [s["id"] for s in res["skipped"]] == ["1"]  # track 2 never touched
        assert (res["tracks_done"], res["tracks_in_manifest"]) == (1, 2)  # UI: 1 untouched
        assert (music / "2.m4a.backup-ts").exists() and (music / "2.aiff").exists()

    def test_provisional_entry_restores_the_files_without_a_row_write(self, tmp_path, monkeypatch):
        # Renamed, then the batch died before the row update: the row is still original.
        music = tmp_path / "m"
        music.mkdir()
        (music / "a.m4a.backup-ts").write_bytes(b"orig")
        (music / "a.aiff").write_bytes(b"conv")
        entry = {
            "id": "1",
            "target": str(music / "a.aiff"),
            "original": {
                "folder_path": str(music / "a.m4a"),
                "file_name_l": "a.m4a",
                "audio_backup": str(music / "a.m4a.backup-ts"),
                "audio_size": 4,
            },
            "new": None,
        }
        name = _write_manifest(tmp_path, [entry])
        monkeypatch.setattr(lfs, "_backup_root", lambda: tmp_path / "backups")
        monkeypatch.setattr(lfs, "_check_rekordbox_running", lambda: False)
        fake = _FakeRbox({"1": {"folder_path": str(music / "a.m4a"), "file_name_l": "a.m4a"}})
        live = MagicMock()
        live.db = fake

        res = FormatSwapEngine(live, "aiff").rollback(name)

        assert (res["rows_restored"], res["audio_restored"], res["target_deleted"]) == (0, 1, 1)
        assert fake.writes == []
        assert (music / "a.m4a").read_bytes() == b"orig"
        assert not (music / "a.aiff").exists()

    def test_old_provisional_entry_on_the_converted_row_is_reset(self, tmp_path, monkeypatch):
        # Manifest from before `target`/`file_type`: the row update landed, the
        # manifest update did not. Converted name = the batch's src.with_suffix().
        music = tmp_path / "m"
        music.mkdir()
        (music / "a.m4a.backup-ts").write_bytes(b"original")
        (music / "a.aiff").write_bytes(b"conv")
        entry = {
            "id": "1",
            "original": {
                "folder_path": str(music / "a.m4a"),
                "file_name_l": "a.m4a",
                "audio_backup": str(music / "a.m4a.backup-ts"),
            },
            "new": None,
        }
        name = _write_manifest(tmp_path, [entry])
        monkeypatch.setattr(lfs, "_backup_root", lambda: tmp_path / "backups")
        monkeypatch.setattr(lfs, "_check_rekordbox_running", lambda: False)
        row = {"folder_path": str(music / "a.aiff"), "file_name_l": "a.aiff", "file_type": 12}
        row["file_size"] = 4
        fake = _FakeRbox({"1": row})
        live = MagicMock()
        live.db = fake

        res = FormatSwapEngine(live, "aiff").rollback(name)

        assert res["rows_restored"] == 1 and res["target_deleted"] == 1
        restored = fake.rows["1"]
        assert restored["folder_path"] == str(music / "a.m4a")
        assert restored["file_type"] == FILE_TYPE_M4A  # from the extension, not left at 12
        assert restored["file_size"] == len(b"original")  # the restored file's size
        assert not (music / "a.aiff").exists()

    def test_deleted_row_still_gets_its_audio_back(self, rollback_env):
        env = rollback_env
        manifest = env.convert()
        del env.fake.rows["7"]

        res = env.engine.rollback(manifest)

        assert (res["rows_restored"], res["audio_restored"], res["target_deleted"]) == (0, 1, 1)
        assert env.src.exists() and not env.dst.exists()


_REAL_CHECK_OUTPUT = lfs._check_output
_REAL_PROBE_ROW_AUDIO = lfs._probe_row_audio


class TestRowValues:
    """The row gets the new file's real bitrate / depth / rate and a "C:/..." path."""

    M4A_ROW = {"bit_rate": 256, "bit_depth": 16, "sample_rate": 48000}

    def _convert(self, env) -> tuple[str, dict]:
        env.fake.rows["7"].update(self.M4A_ROW, folder_path=env.src.as_posix())
        env.live.tracks["7"].update(Bitrate=256, SampleRate=48000)
        name = env.convert()
        folder = name.removeprefix("manifest-").removesuffix(".json")
        manifest = json.loads((env.backups / folder / name).read_text(encoding="utf-8"))
        return name, manifest["tracks"][0]

    def test_row_manifest_and_loaded_library_carry_the_real_values(self, rollback_env):
        env = rollback_env
        _name, entry = self._convert(env)

        row = env.fake.rows["7"]
        assert {k: row[k] for k in AIFF_AUDIO} == AIFF_AUDIO
        assert row["folder_path"] == env.dst.as_posix() and "\\" not in row["folder_path"]
        assert {k: entry["new"][k] for k in AIFF_AUDIO} == AIFF_AUDIO
        assert {k: entry["original"][k] for k in self.M4A_ROW} == self.M4A_ROW
        cached = env.live.tracks["7"]
        assert (cached["path"], cached["Bitrate"], cached["SampleRate"]) == (
            env.dst.as_posix(),
            1411,
            44100,
        )

    def test_rollback_restores_them(self, rollback_env):
        env = rollback_env
        name, _entry = self._convert(env)
        assert env.engine.rollback(name)["rows_restored"] == 1
        row = env.fake.rows["7"]
        assert {k: row[k] for k in self.M4A_ROW} == self.M4A_ROW
        cached = env.live.tracks["7"]
        assert (cached["Bitrate"], cached["SampleRate"]) == (256, 48000)

    def test_rollback_restores_an_unanalysed_rows_empty_values(self, rollback_env):
        env = rollback_env
        env.fake.rows["7"].update(bit_rate=None, bit_depth=None, sample_rate=None)
        name = env.convert()
        assert env.fake.rows["7"]["bit_rate"] == 1411
        assert env.engine.rollback(name)["rows_restored"] == 1
        row = env.fake.rows["7"]
        assert (row["bit_rate"], row["bit_depth"], row["sample_rate"]) == (None, None, None)

    def test_rollback_of_an_older_batch_leaves_the_values_alone(self, rollback_env):
        # Manifests written before 2026-12-18 do not list them: nothing to restore.
        env = rollback_env
        name, _entry = self._convert(env)
        folder = env.backups / name.removeprefix("manifest-").removesuffix(".json")
        manifest = json.loads((folder / name).read_text(encoding="utf-8"))
        for part in ("original", "new"):
            for key in self.M4A_ROW:
                del manifest["tracks"][0][part][key]
        (folder / name).write_text(json.dumps(manifest), encoding="utf-8")

        assert env.engine.rollback(name)["rows_restored"] == 1

        assert {k: env.fake.rows["7"][k] for k in AIFF_AUDIO} == AIFF_AUDIO
        assert env.live.tracks["7"]["Bitrate"] == 1411

    def test_unreadable_values_fail_the_track_before_any_rename(self, rollback_env, monkeypatch):
        env = rollback_env

        def _unreadable(_path):
            raise RuntimeError("ffprobe reports no bitrate / sample rate for the converted file")

        monkeypatch.setattr(lfs, "_run_ffmpeg_convert", _fake_encode)
        monkeypatch.setattr(lfs, "_probe_row_audio", _unreadable)
        before = dict(env.fake.rows["7"])
        res = env.engine.execute(env.scope)
        assert (res.tracks_converted, res.tracks_failed) == (0, 1)
        assert env.src.exists() and not env.dst.exists() and not env.work.exists()
        assert env.fake.rows["7"] == before and env.fake.writes == []

    @pytest.mark.parametrize(
        ("bps", "depth", "rate", "expected"),
        [
            (2_116_800, 24, 44100, (2116, 24, 44100)),  # Rekordbox's own 24-bit WAV rows
            (1_536_000, 16, 48000, (1536, 16, 48000)),
            (320_000, None, 44100, (320, 16, 44100)),  # no depth in a lossy codec
        ],
    )
    def test_probe_uses_rekordboxs_units(self, monkeypatch, bps, depth, rate, expected):
        monkeypatch.setattr(lfs, "_probe_bitrate_bps", lambda _p: bps)
        monkeypatch.setattr(lfs, "_probe_bit_depth", lambda _p: depth)
        monkeypatch.setattr(lfs, "_probe_sample_rate", lambda _p: rate)
        got = _REAL_PROBE_ROW_AUDIO(Path("x.aiff"))
        assert (got["bit_rate"], got["bit_depth"], got["sample_rate"]) == expected

    @pytest.mark.parametrize(("bps", "rate"), [(None, 44100), (320_000, None)])
    def test_probe_refuses_to_guess(self, monkeypatch, bps, rate):
        monkeypatch.setattr(lfs, "_probe_bitrate_bps", lambda _p: bps)
        monkeypatch.setattr(lfs, "_probe_bit_depth", lambda _p: 16)
        monkeypatch.setattr(lfs, "_probe_sample_rate", lambda _p: rate)
        with pytest.raises(RuntimeError, match="no bitrate / sample rate"):
            _REAL_PROBE_ROW_AUDIO(Path("x.aiff"))


class TestOutputPreflight:
    COMPACT = (
        "frame|nb_samples=47\nframe|nb_samples=1152\nframe|nb_samples=785\n"
        "stream|sample_rate=44100\nformat|duration=1.985306\n"
    )

    def test_probe_sums_every_decoded_frame(self, monkeypatch):
        seen: list[list[str]] = []

        def _run(cmd, **_k):
            seen.append(cmd)
            return SimpleNamespace(stdout=self.COMPACT, stderr="", returncode=0)

        monkeypatch.setattr(lfs, "_ffprobe_bin", lambda: "ffprobe")
        monkeypatch.setattr(lfs.subprocess, "run", _run)
        got = lfs._probe_decoded_length(Path("/m/x.mp3"))
        assert got == lfs.DecodedLength(1984, 44100, 1.985306)
        assert "frame=nb_samples:stream=sample_rate:format=duration" in seen[0]
        assert seen[0][-1] == str(Path("/m/x.mp3"))

    def test_probe_of_an_undecodable_file_raises(self, monkeypatch):
        out = SimpleNamespace(
            stdout="stream|sample_rate=44100\nformat|duration=N/A\n",
            stderr="Invalid data found when processing input",
            returncode=1,
        )
        monkeypatch.setattr(lfs, "_ffprobe_bin", lambda: "ffprobe")
        monkeypatch.setattr(lfs.subprocess, "run", lambda *_a, **_k: out)
        with pytest.raises(RuntimeError, match="could not decode"):
            lfs._probe_decoded_length(Path("/m/x.aiff"))

    @pytest.mark.parametrize(
        ("got", "error"),
        [
            ((441000, 44100, 10.0), None),
            ((441000, 44100, 10.052), None),  # MP3 header counts delay + padding
            ((441000 - 4410, 44100, 9.9), None),  # 0.1 s slack
            ((220500, 44100, 10.0), "5.0 s long, source 10.0 s"),  # truncated
            ((441000, 48000, 9.1875), "48000 Hz"),
            ((441000, 44100, None), "no duration"),
            ((441000, 44100, 5.0), "header says 5.000 s"),
        ],
    )
    def test_check_output(self, monkeypatch, got, error):
        lengths = {"src": lfs.DecodedLength(441000, 44100, 9.98), "out": lfs.DecodedLength(*got)}
        monkeypatch.setattr(lfs, "_probe_decoded_length", lambda p: lengths[p.stem])
        if error is None:
            _REAL_CHECK_OUTPUT(Path("/m/src.m4a"), Path("/m/out.aiff"))
        else:
            with pytest.raises(RuntimeError, match=error):
                _REAL_CHECK_OUTPUT(Path("/m/src.m4a"), Path("/m/out.aiff"))

    def test_truncated_output_fails_the_track_and_keeps_the_original(self, swap_env, monkeypatch):
        env = swap_env
        monkeypatch.setattr(lfs, "_check_output", _REAL_CHECK_OUTPUT)
        monkeypatch.setattr(lfs, "_run_ffmpeg_convert", _fake_encode)
        lengths = {
            env.src: lfs.DecodedLength(441000, 44100, 10.0),
            env.work: lfs.DecodedLength(220500, 44100, 10.0),
        }
        monkeypatch.setattr(lfs, "_probe_decoded_length", lambda p: lengths[p])
        original = env.src.read_bytes()

        res = env.engine.execute(env.scope)

        assert (res.tracks_converted, res.tracks_failed) == (0, 1)
        assert "output check failed: 5.0 s long, source 10.0 s" in res.failures[0]["error"]
        assert env.src.read_bytes() == original
        assert not env.work.exists() and not env.dst.exists()
        assert not list(env.src.parent.glob("*.backup-*"))
        env.live.db.update_content.assert_not_called()
        assert res.manifest_path == "" and not env.backups.exists()


class TestFlacBitDepth:
    @pytest.mark.parametrize(
        ("name", "depth", "fmt"),
        [
            ("a.m4a", None, "s16"),  # AAC: no bit depth, ffmpeg would write 24 bit
            ("a.mp3", None, "s16"),
            ("a.m4a", 24, None),  # ALAC 24 in an .m4a keeps 24 bit
            ("a.m4a", 16, "s16"),
            ("a.mp4", None, "s16"),  # AAC in .mp4 (a FileType 4 row): came out 24 bit
            ("a.mp4", 24, None),
        ],
    )
    def test_lossy_source(self, monkeypatch, name, depth, fmt):
        monkeypatch.setattr(lfs, "_probe_bit_depth", lambda _p: depth)
        assert lfs._flac_sample_fmt_for(Path(f"/m/{name}"), "flac") == fmt

    @pytest.mark.parametrize("name", ["a.flac", "a.wav", "a.aiff", "a.aif"])
    def test_lossless_source_keeps_its_depth(self, monkeypatch, name):
        monkeypatch.setattr(lfs, "_probe_bit_depth", lambda _p: pytest.fail("probed lossless"))
        assert lfs._flac_sample_fmt_for(Path(f"/m/{name}"), "flac") is None

    @pytest.mark.parametrize("target", ["aiff", "wav", "mp3"])
    def test_other_targets_are_unchanged(self, monkeypatch, target):
        monkeypatch.setattr(lfs, "_probe_bit_depth", lambda _p: None)
        assert lfs._flac_sample_fmt_for(Path("/m/a.m4a"), target) is None

    def test_cmd_pins_the_sample_format(self):
        args = (Path("/m/a.m4a"), Path("/m/a.flac"), 44100, "flac", "ff", None, None, "s16")
        cmd = _build_ffmpeg_cmd(*args)
        i = cmd.index("-c:a")
        assert cmd[i : i + 4] == ["-c:a", "flac", "-sample_fmt", "s16"]
        aiff = _build_ffmpeg_cmd(
            Path("/m/a.m4a"), Path("/m/a.aiff"), 44100, "aiff", "ff", None, None, "s16"
        )
        assert "-sample_fmt" not in aiff

    @pytest.mark.parametrize("convert", ["in_place", "export"])
    def test_convert_paths_encode_a_lossy_flac_at_16_bit(self, monkeypatch, convert):
        cmds: list[list[str]] = []
        monkeypatch.setattr(lfs, "_probe_bit_depth", lambda _p: None)
        monkeypatch.setattr(lfs, "_exec_ffmpeg", lambda cmd, dst: cmds.append(cmd))
        monkeypatch.setattr(lfs, "_embed_cover", lambda *_a: False)
        if convert == "in_place":
            lfs._run_ffmpeg_convert(Path("/m/a.m4a"), Path("/m/a.flac"), 44100, "flac", "ff")
        else:
            _run_export_convert(Path("/m/a.m4a"), Path("/m/a.flac"), 44100, "flac", False, "ff")
        assert cmds
        assert all(c[c.index("-sample_fmt") + 1] == "s16" for c in cmds)


class TestSnapshotOnlyWhenSomethingConverts:
    def test_all_skipped_batch_writes_no_snapshot(self, swap_env, monkeypatch):
        swap_env.rb.mkdir()
        (swap_env.rb / "master.db").write_bytes(b"live")
        swap_env.dst.write_bytes(b"someone else's aiff")  # the only track is skipped
        monkeypatch.setattr(lfs, "_run_ffmpeg_convert", _fake_encode)

        res = swap_env.engine.execute(swap_env.scope)

        assert (res.tracks_planned, res.tracks_converted, res.tracks_failed) == (1, 0, 1)
        assert res.manifest_path == ""
        assert not swap_env.backups.exists()
        assert FormatSwapEngine.list_manifests() == []

    def test_all_failed_batch_writes_no_snapshot(self, swap_env, monkeypatch):
        swap_env.rb.mkdir()
        (swap_env.rb / "master.db").write_bytes(b"live")

        def _fail(*_a, **_k):
            raise RuntimeError("ffmpeg failed: rc=1")

        monkeypatch.setattr(lfs, "_run_ffmpeg_convert", _fail)
        res = swap_env.engine.execute(swap_env.scope)
        assert res.tracks_failed == 1
        assert res.manifest_path == "" and not swap_env.backups.exists()

    def test_converting_batch_snapshots_before_the_first_rename(self, swap_env, monkeypatch):
        swap_env.rb.mkdir()
        (swap_env.rb / "master.db").write_bytes(b"live db")
        (swap_env.rb / "master.db-wal").write_bytes(b"live wal")
        during_encode: list[bool] = []

        def _encode(src, dst, *_a, **_k):
            during_encode.append(swap_env.backups.exists())
            dst.write_bytes(b"A" * 4096)

        monkeypatch.setattr(lfs, "_run_ffmpeg_convert", _encode)
        res = swap_env.engine.execute(swap_env.scope)

        assert res.tracks_converted == 1
        assert during_encode == [False]
        manifest_path = Path(res.manifest_path)
        names = {p.name for p in manifest_path.parent.iterdir()}
        assert names == {"README.txt", manifest_path.name, "master.db", "master.db-wal"}
        entry = json.loads(manifest_path.read_text(encoding="utf-8"))["tracks"][0]
        assert entry["target"] == str(swap_env.dst)
        assert entry["target_size"] == 4096
        assert entry["original"]["audio_size"] == 1200
        assert entry["new"]["folder_path"] == swap_env.dst.as_posix()

    def test_failed_snapshot_stops_the_batch_before_any_rename(self, rollback_env, monkeypatch):
        # The snapshot runs after the first encode. Disk full there let the error
        # escape: the converted file stayed next to the untouched source (every later
        # batch skipped the track: "target file already exists") with a half snapshot.
        env = rollback_env
        second = env.src.parent / "b.m4a"
        second.write_bytes(b"m4a-second" * 100)
        env.fake.rows["8"] = {
            **env.fake.rows["7"],
            "folder_path": str(second),
            "file_name_l": second.name,
        }
        encoded: list[Path] = []

        def _encode(src, dst, *_a, **_k):
            encoded.append(src)
            dst.write_bytes(b"A" * 4096)

        real_copy2 = lfs.shutil.copy2

        def _disk_full(src, dst, *a, **k):
            if str(src).endswith("-wal"):  # master.db is copied, then the disk is full
                raise OSError(28, "No space left on device")
            return real_copy2(src, dst, *a, **k)

        monkeypatch.setattr(lfs, "_run_ffmpeg_convert", _encode)
        monkeypatch.setattr(lfs.shutil, "copy2", _disk_full)

        res = env.engine.execute({"kind": "track_ids", "ids": ["7", "8"]})

        assert res.finished is True and res.aborted is True
        assert "master.db snapshot failed" in (res.error or "")
        assert (res.tracks_converted, res.tracks_failed) == (0, 1)
        assert "master.db snapshot failed" in res.failures[0]["error"]
        assert encoded == [env.src]  # stopped: b.m4a never encoded
        assert env.src.read_bytes() == b"m4a-original" * 100 and second.exists()
        assert not env.dst.exists() and not env.work.exists()
        assert not list(env.src.parent.glob("*.backup-*"))
        assert env.fake.writes == []
        assert res.manifest_path == ""
        # No half snapshot left behind (the empty backup root may stay).
        assert not env.backups.exists() or not list(env.backups.rglob("*"))

    def test_snapshot_readme_says_how_to_get_the_originals_back(self, tmp_path, monkeypatch):
        # Copying master.db back alone left every converted track pointing at an
        # original that is still named <name>.backup-<ts>.
        rb = tmp_path / "rb"
        rb.mkdir()
        (rb / "master.db").write_bytes(b"db")
        monkeypatch.setattr(lfs, "_rekordbox_dir", lambda: rb)
        monkeypatch.setattr(lfs, "_backup_root", lambda: tmp_path / "backups")

        lfs._backup_master_db("20260101-000000")

        readme = (tmp_path / "backups" / "20260101-000000" / "README.txt").read_text(
            encoding="utf-8"
        )
        assert "4. " in readme
        assert "<name>.backup-20260101-000000" in readme
        assert "run Rollback" in readme


@contextlib.contextmanager
def _undeletable(monkeypatch, path: Path):
    """Another program holds ``path`` while the block runs."""
    unlink = Path.unlink

    def held(self, missing_ok=False):
        if self == path:
            raise PermissionError("in use")
        unlink(self, missing_ok=missing_ok)

    with monkeypatch.context() as m:
        m.setattr(Path, "unlink", held)
        yield


class TestBatchState:
    """list_manifests: what became of each batch, and what its snapshot takes on disk."""

    def _state(self, live=None, batch: int = 0) -> tuple[str, int, int, int]:
        m = FormatSwapEngine.list_manifests(live)[batch]
        keys = ("status", "tracks_open", "tracks_rolled_back", "originals_missing")
        return tuple(m[k] for k in keys)

    def _drop_marks(self, env, name: str) -> None:
        """The manifest as a rollback before the marks left it."""
        path = next(env.backups.rglob(name))
        manifest = json.loads(path.read_text(encoding="utf-8"))
        for track in manifest["tracks"]:
            assert track.pop("rolled_back_at")
        path.write_text(json.dumps(manifest), encoding="utf-8")

    def _age(self, env, name: str) -> str:
        """The batch moved to an earlier second, the next one here takes the same names.
        Only after its rollback: the ``.backup-`` file keeps its name. Returns the new one."""
        path = next(env.backups.rglob(name))
        folder, old = path.parent, "20260101-000000"
        text = path.read_text(encoding="utf-8").replace(folder.name, old)
        path.write_text(text, encoding="utf-8")
        aged = path.rename(folder / f"manifest-{old}.json").name
        folder.rename(folder.with_name(old))
        return aged

    def test_open_then_rolled_back_and_the_snapshot_stays(self, rollback_env):
        env = rollback_env
        name = env.convert()
        assert self._state() == ("open", 1, 0, 0)
        size = FormatSwapEngine.list_manifests()[0]["snapshot_bytes"]
        assert size == len(b"live db") + len(b"live wal")
        env.engine.rollback(name)
        assert self._state() == ("rolled_back", 0, 1, 0)
        assert FormatSwapEngine.list_manifests()[0]["snapshot_bytes"] == size
        self._drop_marks(env, name)
        assert self._state() == ("rolled_back", 0, 1, 0)

    def test_the_mark_outlives_the_files(self, rollback_env):
        env = rollback_env
        env.engine.rollback(env.convert())
        env.src.unlink()  # deleted or moved long after the rollback
        assert self._state() == ("rolled_back", 0, 1, 0)

    def test_original_deleted_by_hand_is_open_and_said(self, rollback_env):
        env = rollback_env
        env.convert()
        next(env.src.parent.glob("*.backup-*")).unlink()
        assert self._state() == ("open", 1, 0, 1)

    def test_converted_file_that_could_not_be_deleted_keeps_it_open(
        self, rollback_env, monkeypatch
    ):
        env = rollback_env
        name = env.convert()
        with _undeletable(monkeypatch, env.dst):
            env.engine.rollback(name)
        assert env.src.exists() and env.dst.exists()
        assert self._state() == ("open", 1, 0, 0)
        env.engine.rollback(name)
        assert self._state() == ("rolled_back", 0, 1, 0)

    def test_refused_row_write_keeps_it_open(self, rollback_env):
        env = rollback_env
        name = env.convert()
        env.fake.fail = RuntimeError("database is locked")
        assert env.engine.rollback(name)["skipped"]
        assert self._state()[0] == "open"

    def test_refused_row_write_with_an_edited_file_stays_open_and_can_be_finished(
        self, rollback_env
    ):
        env = rollback_env
        name = env.convert()
        env.dst.write_bytes(env.dst.read_bytes() + b"a tag edit after the batch")
        env.fake.fail = RuntimeError("database is locked")
        assert "row not reset" in env.engine.rollback(name)["skipped"][0]["reason"]
        assert env.src.exists() and env.fake.rows["7"]["folder_path"] == env.dst.as_posix()
        assert self._state(env.live) == ("open", 1, 0, 0)
        env.fake.fail = None
        res = env.engine.rollback(name)
        assert res["skipped"] == [] and res["target_deleted"] == 1
        assert env.fake.rows["7"]["folder_path"] == str(env.src) and not env.dst.exists()
        assert self._state(env.live) == ("rolled_back", 0, 1, 0)

    def test_file_edited_while_its_row_waits_is_kept_and_the_row_goes_back(self, rollback_env):
        """The row still names the converted file after a refused row write, so the next
        edit lands in it. That must not lock the batch out of its second rollback."""
        env = rollback_env
        name = env.convert()
        env.dst.write_bytes(env.dst.read_bytes() + b"a tag edit after the batch")
        env.fake.fail = RuntimeError("database is locked")
        env.engine.rollback(name)
        env.dst.write_bytes(env.dst.read_bytes() + b"edited again")
        assert self._state(env.live) == ("open", 1, 0, 0)
        res = env.engine.rollback(name)
        assert "row not reset" in res["skipped"][0]["reason"] and res["kept"] == []
        env.fake.fail = None
        res = env.engine.rollback(name)
        assert (res["skipped"], res["rows_restored"], res["target_deleted"]) == ([], 1, 0)
        assert res["kept"] == [{"id": "7", "reason": "a.aiff changed since the batch"}]
        assert env.fake.rows["7"]["folder_path"] == str(env.src)
        assert env.dst.read_bytes().endswith(b"edited again")
        manifest = json.loads(next(env.backups.rglob(name)).read_text(encoding="utf-8"))
        assert "row_pending" not in manifest["tracks"][0]
        assert self._state(env.live) == ("rolled_back", 0, 1, 0)

    def test_edited_file_that_could_not_be_deleted_goes_on_the_next_rollback(
        self, rollback_env, monkeypatch
    ):
        env = rollback_env
        name = env.convert()
        env.dst.write_bytes(env.dst.read_bytes() + b"a tag edit after the batch")
        with _undeletable(monkeypatch, env.dst):
            env.engine.rollback(name)
        assert self._state(env.live) == ("open", 1, 0, 0)
        assert env.engine.rollback(name)["skipped"] == []
        assert not env.dst.exists()
        assert self._state(env.live) == ("rolled_back", 0, 1, 0)

    def test_unmarked_batch_beside_a_file_of_another_size_goes_by_the_row(self, rollback_env):
        """A rollback before the marks: finished with a new file at the converted name, or
        stopped before the row with the converted file edited since."""
        env = rollback_env
        name = env.convert()
        env.engine.rollback(name)
        self._drop_marks(env, name)
        env.dst.write_bytes(b"a new download")
        assert self._state(env.live) == ("rolled_back", 0, 1, 0)
        env.fake.rows["7"]["folder_path"] = env.dst.as_posix()
        assert self._state(env.live) == ("open", 1, 0, 0)
        assert self._state(None) == ("open", 1, 0, 0)  # XML library: nobody to ask

        def locked(_cid):
            raise RuntimeError("database is locked")

        env.fake.get_content_by_id = locked
        assert self._state(env.live) == ("open", 1, 0, 0)

    def test_unmarked_batch_whose_track_was_converted_again_is_rolled_back(self, rollback_env):
        env = rollback_env
        first = env.convert()
        env.engine.rollback(first)
        self._drop_marks(env, first)
        self._age(env, first)
        second = env.convert()
        assert not env.src.exists()
        assert self._state(env.live, batch=0) == ("open", 1, 0, 0)
        assert self._state(env.live, batch=1) == ("rolled_back", 0, 1, 0)
        # Another file under the original's name proves nothing about the first batch.
        path = next(env.backups.rglob(second))
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["tracks"][0]["original"]["audio_size"] += 1
        path.write_text(json.dumps(manifest), encoding="utf-8")
        assert self._state(env.live, batch=1) == ("open", 1, 0, 1)

    def test_leftover_stays_open_when_its_original_was_converted_again(
        self, rollback_env, monkeypatch
    ):
        env = rollback_env
        name = env.convert()
        with _undeletable(monkeypatch, env.dst):
            env.engine.rollback(name)
        first = self._age(env, name)
        later = FormatSwapEngine(env.live, "flac").execute(env.scope)
        assert later.tracks_converted == 1 and env.dst.exists() and not env.src.exists()
        assert self._state(env.live, batch=0) == ("open", 1, 0, 0)
        assert self._state(env.live, batch=1) == ("open", 1, 0, 0)
        env.engine.rollback(Path(later.manifest_path).name)
        assert self._state(env.live, batch=0) == ("rolled_back", 0, 1, 0)
        assert self._state(env.live, batch=1) == ("open", 1, 0, 0)
        res = env.engine.rollback(first)
        assert (res["skipped"], res["target_deleted"]) == ([], 1) and not env.dst.exists()
        assert self._state(env.live, batch=1) == ("rolled_back", 0, 1, 0)

    def test_leftover_of_a_later_batch_is_not_the_first_ones(self, rollback_env, monkeypatch):
        env = rollback_env
        first = env.convert()
        env.engine.rollback(first)
        self._drop_marks(env, first)
        self._age(env, first)
        second = env.convert()
        with _undeletable(monkeypatch, env.dst):
            env.engine.rollback(second)
        assert env.src.exists() and env.dst.exists()
        assert self._state(env.live, batch=0) == ("open", 1, 0, 0)
        assert self._state(env.live, batch=1) == ("rolled_back", 0, 1, 0)

    def test_the_route_asks_the_loaded_library(self, rollback_env, monkeypatch):
        from app import main

        env = rollback_env
        name = env.convert()
        env.engine.rollback(name)
        self._drop_marks(env, name)
        env.dst.write_bytes(b"a new download")
        monkeypatch.setattr(main, "db", SimpleNamespace(active_db=env.live))
        assert main.format_swap_list_manifests()["manifests"][0]["status"] == "rolled_back"

    def test_partly_rolled_back_and_a_track_the_batch_undid(self, tmp_path, monkeypatch):
        monkeypatch.setattr(lfs, "_backup_root", lambda: tmp_path / "backups")

        def entry(stem: str, **more) -> dict:
            original = tmp_path / f"{stem}.m4a"
            return {
                "original": {
                    "folder_path": str(original),
                    "audio_backup": f"{original}.backup-20260101-000000",
                },
                "new": {"folder_path": str(tmp_path / f"{stem}.aiff")},
                **more,
            }

        (tmp_path / "back.m4a").write_bytes(b"x")
        (tmp_path / "undone.m4a").write_bytes(b"x")
        (tmp_path / "open.m4a.backup-20260101-000000").write_bytes(b"x")
        (tmp_path / "open.aiff").write_bytes(b"x")
        tracks = [entry("back"), entry("open"), entry("undone", new=None)]
        _write_manifest(tmp_path, tracks)
        assert self._state() == ("partly_rolled_back", 1, 1, 0)

    def test_damaged_entries_do_not_break_the_list(self, tmp_path, monkeypatch):
        monkeypatch.setattr(lfs, "_backup_root", lambda: tmp_path / "backups")
        _write_manifest(tmp_path, [None, {}, {"original": {}}])
        assert self._state() == ("open", 3, 0, 3)
        assert FormatSwapEngine.list_manifests()[0]["snapshot_bytes"] == 0

    def test_unwritable_manifest_does_not_fail_the_rollback(self, rollback_env, monkeypatch):
        env = rollback_env
        name = env.convert()

        def full(*_a):
            raise OSError("disk full")

        monkeypatch.setattr(lfs, "_write_manifest", full)
        assert env.engine.rollback(name)["audio_restored"] == 1
        assert self._state() == ("rolled_back", 0, 1, 0)


class TestLossyOrigin:
    """The batch remembers what a file was made from; the quality tiers read it."""

    MP3_128 = Origin("mp3", 128, "a.m4a")

    def _origins(self) -> dict[str, tuple]:
        return {
            Path(k).name: (r["codec"], r["kbps"], r["track_id"])
            for k, r in store.all_origins().items()
        }

    def test_batch_records_the_origin_and_rollback_drops_it(
        self, rollback_env, origin_store, monkeypatch
    ):
        env = rollback_env
        seen: list[bool] = []
        monkeypatch.setattr(
            lfs.origins,
            "of_file",
            lambda p: seen.append(Path(p).exists()) or self.MP3_128,
        )
        name = env.convert()
        assert seen == [True]  # asked before the source is renamed away
        assert self._origins() == {"a.aiff": ("mp3", 128, "7")}
        folder = env.backups / name.removeprefix("manifest-").removesuffix(".json")
        entry = json.loads((folder / name).read_text(encoding="utf-8"))["tracks"][0]
        assert entry["origin"] == {"codec": "mp3", "kbps": 128, "name": "a.m4a"}

        assert env.engine.rollback(name)["target_deleted"] == 1
        assert self._origins() == {}

    def test_lossless_source_records_none(self, rollback_env, origin_store, monkeypatch):
        monkeypatch.setattr(lfs.origins, "of_file", lambda _p: None)
        rollback_env.convert()
        assert self._origins() == {}

    def test_failed_track_records_none(self, rollback_env, origin_store, monkeypatch):
        monkeypatch.setattr(lfs.origins, "of_file", lambda _p: self.MP3_128)
        monkeypatch.setattr(lfs, "_run_ffmpeg_convert", _fake_encode)
        rollback_env.fake.fail = RuntimeError("database is locked")
        res = rollback_env.engine.execute(rollback_env.scope)
        assert (res.tracks_converted, res.tracks_failed) == (0, 1)
        assert res.failures[0]["name"] == "a.m4a"
        assert self._origins() == {}

    def test_unwritable_store_does_not_fail_the_batch(
        self, rollback_env, origin_store, monkeypatch
    ):
        def locked(_rows):
            raise sqlite3.OperationalError("database is locked")

        monkeypatch.setattr(lfs.origins, "of_file", lambda _p: self.MP3_128)
        monkeypatch.setattr(store, "put_origins", locked)
        rollback_env.convert()  # asserts tracks_converted == 1

    def test_unreadable_origin_fails_the_track_not_the_batch(
        self, rollback_env, origin_store, monkeypatch
    ):
        def gone(_p):
            raise OSError("device not ready")

        monkeypatch.setattr(lfs.origins, "of_file", gone)
        monkeypatch.setattr(lfs, "_run_ffmpeg_convert", _fake_encode)
        res = rollback_env.engine.execute(rollback_env.scope)
        assert (res.finished, res.tracks_converted, res.tracks_failed) == (True, 0, 1)
        assert "device not ready" in res.failures[0]["error"]
        assert rollback_env.src.exists()

    def test_rollback_of_a_chain_gives_the_first_file_its_origin_back(
        self, rollback_env, origin_store, monkeypatch
    ):
        class Clock(datetime):  # one batch per second, as by hand
            ticks = 0

            @classmethod
            def now(cls, tz=None):
                cls.ticks += 1
                return datetime(2026, 1, 1, tzinfo=tz) + timedelta(seconds=cls.ticks)

        def fake_probe(path: str) -> probe.ProbeInfo:
            codec, kbps = {
                ".m4a": ("aac", 128),
                ".mp3": ("mp3", 320),
            }.get(Path(path.partition(".backup-")[0]).suffix, ("pcm_s16be", 1411))
            return probe.ProbeInfo(codec, None, 44100, 2, 16, kbps, 300.0)

        monkeypatch.setattr(lfs, "datetime", Clock)
        monkeypatch.setattr(probe, "ffprobe", fake_probe)
        monkeypatch.setattr(lfs, "_run_ffmpeg_convert", _fake_encode)
        env = rollback_env

        def batch(target: str) -> str:
            res = FormatSwapEngine(env.live, target).execute(env.scope)
            assert res.tracks_converted == 1, res.failures
            return Path(res.manifest_path).name

        batch("aiff")
        first = {"a.aiff": ("aac", 128, "7")}
        assert self._origins() == first
        next(env.src.parent.glob("a.m4a.backup-*")).unlink()  # only the record tells now
        to_mp3, back_to_aiff = batch("mp3"), batch("aiff")
        assert env.engine.rollback(back_to_aiff)["target_deleted"] == 1
        assert env.engine.rollback(to_mp3)["target_deleted"] == 1
        assert [f.name for f in env.src.parent.iterdir()] == ["a.aiff"]
        assert self._origins() == first

    def test_low_bitrate_list_keeps_an_mp3_128_after_its_conversion(
        self, origin_store, tmp_path, monkeypatch
    ):
        # The row of the new AIFF says 1411 kbps: by that alone it left the list.
        from app import main

        files = {}
        names = ("from_mp3.aiff", "from_aac.aiff", "real.aiff", "from_low_aac.aiff")
        for tid, name in zip("1234", names, strict=True):
            files[tid] = tmp_path / name
            files[tid].write_bytes(b"x" * 2000)
        lfs.origins.record(str(files["1"]), "1", Origin("mp3", 128))
        lfs.origins.record(str(files["2"]), "2", Origin("aac", 256))
        lfs.origins.record(str(files["4"]), "4", Origin("aac", 128))
        tracks = {
            tid: {"ID": tid, "path": f.as_posix(), "Bitrate": 1411} for tid, f in files.items()
        }
        monkeypatch.setattr(main, "db", SimpleNamespace(tracks=tracks))
        listed = json.loads(main.get_low_quality_tracks(BackgroundTasks()).body)
        assert [t["ID"] for t in listed] == ["1", "4"]


@pytest.fixture
def export_env(tmp_path, monkeypatch, origin_store):
    """Three library files in ``src``; ffmpeg faked, the preflight's decode too."""
    src = tmp_path / "src"
    src.mkdir()
    rows = {}
    for cid, name in (("1", "a.m4a"), ("2", "b.m4a"), ("3", "c.mp3")):
        (src / name).write_bytes(name.encode() * 500)
        rows[cid] = _make_content(cid, folder_path=str(src / name))
    live = MagicMock()
    live.db.get_content_by_id.side_effect = lambda cid: rows[str(cid)]
    monkeypatch.setattr(
        lfs.ffmpeg_resolver,
        "resolve_for_encoder",
        lambda enc: ResolvedFfmpeg(available=True, binary="ff", source="x", reason=None),
    )
    monkeypatch.setattr(lfs, "_probe_sample_rate", lambda _p: 44100)
    monkeypatch.setattr(
        lfs, "_run_export_convert", lambda _src, dst, *_a: dst.write_bytes(b"M" * 4096)
    )

    def decoded(path: Path) -> lfs.DecodedLength:
        """Full length (10 s) for a source and a whole output, 4 s for a cut one."""
        size = path.stat().st_size
        sec = 4.0 if path.suffix == ".mp3" and size < 4096 else 10.0
        return lfs.DecodedLength(int(sec * 44100), 44100, sec)

    monkeypatch.setattr(lfs, "_probe_decoded_length", decoded)
    return SimpleNamespace(
        src=src,
        dest=tmp_path / "out",
        engine=FormatSwapEngine(live, "mp3"),
        scope={"kind": "track_ids", "ids": ["1", "2", "3"]},
    )


class TestExportPreflight:
    def _names(self, env) -> list[str]:
        return sorted(p.name for p in env.dest.iterdir() if p.suffix != ".json")

    def _report(self, env) -> dict:
        return json.loads(next(env.dest.glob("export-report-*.json")).read_text("utf-8"))

    def test_truncated_convert_is_reported_and_removed(self, export_env, monkeypatch):
        env = export_env

        def cut(src, dst, *_a):  # rc 0 and over 1 KB, what the old check let through
            dst.write_bytes(b"M" * (2000 if src.name == "b.m4a" else 4096))

        monkeypatch.setattr(lfs, "_run_export_convert", cut)
        res = env.engine.export_copies(env.scope, env.dest)

        assert (res.tracks_converted, res.tracks_failed) == (2, 1)
        assert self._names(env) == ["a.mp3", "c.mp3"]
        failure = res.failures[0]
        assert (failure["id"], failure["name"]) == ("2", "b.m4a")
        assert "output check failed" in failure["error"] and "-6.000 s" in failure["error"]
        report = self._report(env)
        assert report["totals"] == {"planned": 3, "converted": 1, "copied": 1, "failed": 1}
        assert [t["status"] for t in report["tracks"]] == ["ok", "failed", "ok"]

    @pytest.mark.parametrize(
        ("change", "reason"),
        [
            (lambda b: b[:-100], "bytes, source"),
            (lambda b: b[:700] + b"\x00" + b[701:], "content differs"),
        ],
    )
    def test_damaged_plain_copy_is_reported_and_removed(
        self, export_env, monkeypatch, change, reason
    ):
        env = export_env
        real_copy = lfs.shutil.copy2

        def bad_copy(src, dst):
            real_copy(src, dst)
            Path(dst).write_bytes(change(Path(dst).read_bytes()))

        monkeypatch.setattr(lfs.shutil, "copy2", bad_copy)
        res = env.engine.export_copies({"kind": "track_ids", "ids": ["3"]}, env.dest)
        assert (res.tracks_converted, res.tracks_failed) == (0, 1)
        assert "copy check failed" in res.failures[0]["error"]
        assert reason in res.failures[0]["error"]
        assert self._names(env) == []

    def test_plain_copy_is_not_decoded(self, export_env, monkeypatch):
        # A VBR MP3 without a Xing header would fail the header check of _check_output.
        env = export_env

        def _tripwire(_path):
            raise AssertionError("a byte-identical copy was decoded")

        monkeypatch.setattr(lfs, "_probe_decoded_length", _tripwire)
        res = env.engine.export_copies({"kind": "track_ids", "ids": ["3"]}, env.dest)
        assert res.tracks_converted == 1
        assert (env.dest / "c.mp3").read_bytes() == (env.src / "c.mp3").read_bytes()

    def test_name_taken_while_converting_is_never_overwritten(self, export_env, monkeypatch):
        env = export_env

        def taken(_src, dst, *_a):
            dst.write_bytes(b"M" * 4096)
            (env.dest / "a.mp3").write_bytes(b"someone else's")

        monkeypatch.setattr(lfs, "_run_export_convert", taken)
        res = env.engine.export_copies({"kind": "track_ids", "ids": ["1"]}, env.dest)
        assert res.failures[0]["error"] == "target file already exists: a.mp3"
        assert (env.dest / "a.mp3").read_bytes() == b"someone else's"
        assert self._names(env) == ["a.mp3"]

    def test_copies_carry_their_origin(self, export_env, monkeypatch):
        # A copy imported later must not count as lossless either.
        monkeypatch.setattr(lfs.origins, "of_file", lambda p: Origin("aac", 256, Path(p).name))
        export_env.engine.export_copies(export_env.scope, export_env.dest)
        rows = store.all_origins().values()
        assert {(Path(r["path"]).name, r["name"], r["track_id"]) for r in rows} == {
            ("a.mp3", "a.m4a", None),
            ("b.mp3", "b.m4a", None),
            ("c.mp3", "c.mp3", None),
        }


class TestExportPartialCleanup:
    def test_failed_export_removes_its_partial_file(self, tmp_path, monkeypatch):
        src = tmp_path / "a.m4a"
        src.write_bytes(b"m4a" * 100)
        live = MagicMock()
        live.db.get_content_by_id.return_value = _make_content("3", folder_path=str(src))
        monkeypatch.setattr(
            lfs.ffmpeg_resolver,
            "resolve_for_encoder",
            lambda enc: ResolvedFfmpeg(available=True, binary="ff", source="x", reason=None),
        )
        monkeypatch.setattr(lfs, "_probe_sample_rate", lambda _p: 44100)

        def _fake(src_, dst, *_a):
            dst.write_bytes(b"partial" * 500)
            raise RuntimeError("ffmpeg failed: rc=1")

        monkeypatch.setattr(lfs, "_run_export_convert", _fake)
        dest = tmp_path / "out"
        res = FormatSwapEngine(live, "mp3").export_copies({"kind": "track_ids", "ids": ["3"]}, dest)
        assert res.tracks_failed == 1
        assert not (dest / "a.mp3").exists()
        assert src.exists()
