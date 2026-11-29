"""Tests for app.library_format_swap.

Covers the parts that can be tested without a real master.db: target config,
FFmpeg command shape, dry-run on empty scopes, manifest listing on empty
backup tree, and rollback against a hand-crafted manifest.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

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
    def test_cap_rounds_down_to_a_standard_rate(self, source_bps, expected):
        assert lfs._mp3_kbps_cap(source_bps) == expected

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

        engine = FormatSwapEngine(MagicMock(), "aiff")
        result = engine.rollback("manifest-20260101-000000.json")

        assert result["audio_restored"] == 1
        assert result["target_deleted"] == 1
        assert orig_path.exists()
        assert orig_path.read_bytes() == b"original m4a bytes"
        assert not new_path.exists()
        assert not backup_path.exists()  # renamed away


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

    def test_rollback_db_restore_holds_the_lock(self):
        """rollback() overwrites master.db wholesale via shutil.copy2."""
        import ast

        tree = self._module_tree()
        rollback = next(
            n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "rollback"
        )
        copies = [
            n.lineno
            for n in ast.walk(rollback)
            if isinstance(n, ast.Call) and getattr(n.func, "attr", None) == "copy2"
        ]
        assert copies, "rollback no longer restores master.db by copy2 — update this test"
        unguarded = [ln for ln in copies if not self._guarded_by_db_lock(tree, ln)]
        assert not unguarded, f"rollback copy2 outside db_lock at line(s) {unguarded}"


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
    return SimpleNamespace(
        src=src,
        dst=music / "a.aiff",
        work=music / "a.lms-convert.aiff",
        content=content,
        live=live,
        engine=FormatSwapEngine(live, "aiff"),
        scope={"kind": "track_ids", "ids": ["7"]},
    )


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
        assert swap_env.content.folder_path == str(swap_env.dst)
        assert swap_env.content.file_type == FILE_TYPE_AIFF
        # The loaded library follows: the old path no longer exists on disk.
        assert swap_env.live.tracks["7"]["path"] == str(swap_env.dst)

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


class TestRollbackReloadsTheLibrary:
    def test_rollback_reloads_after_the_snapshot_restore(self, tmp_path, monkeypatch):
        backups = tmp_path / "backups" / "20260101-000000"
        backups.mkdir(parents=True)
        (backups / "manifest-20260101-000000.json").write_text(
            json.dumps({"timestamp": "20260101-000000", "db_backups": {}, "tracks": []})
        )
        monkeypatch.setattr(lfs, "_backup_root", lambda: tmp_path / "backups")
        monkeypatch.setattr(lfs, "_check_rekordbox_running", lambda: False)
        live = MagicMock()
        live.load.return_value = True
        result = FormatSwapEngine(live, "aiff").rollback("manifest-20260101-000000.json")
        live.load.assert_called_once()
        assert result["library_reloaded"] is True
        assert result["restart_required"] is False

    def test_partial_db_restore_asks_for_a_restart_instead_of_reloading(
        self, tmp_path, monkeypatch
    ):
        # PC 2026-11-28: copy2 over the mapped master.db-shm failed (EINVAL); the
        # reload then read the restored WAL through the stale wal-index and failed.
        rb = tmp_path / "rb"
        rb.mkdir()
        backups = tmp_path / "backups" / "20260101-000000"
        backups.mkdir(parents=True)
        db_backups = {}
        for suffix in ("", "-wal", "-shm"):
            (rb / f"master.db{suffix}").write_bytes(b"live")
            (backups / f"master.db{suffix}").write_bytes(b"snap")
            db_backups[str(rb / f"master.db{suffix}")] = str(backups / f"master.db{suffix}")
        (backups / "manifest-20260101-000000.json").write_text(
            json.dumps({"timestamp": "20260101-000000", "db_backups": db_backups, "tracks": []})
        )
        monkeypatch.setattr(lfs, "_backup_root", lambda: tmp_path / "backups")
        monkeypatch.setattr(lfs, "_check_rekordbox_running", lambda: False)
        real_copy = lfs.shutil.copy2

        def _copy(src, dst, *a, **k):
            if str(dst).endswith("-shm"):
                raise OSError(22, "Invalid argument")
            return real_copy(src, dst, *a, **k)

        monkeypatch.setattr(lfs.shutil, "copy2", _copy)
        live = MagicMock()
        result = FormatSwapEngine(live, "aiff").rollback("manifest-20260101-000000.json")
        live.load.assert_not_called()
        assert result["restart_required"] is True
        assert result["db_restore_failed"] == ["master.db-shm"]
        assert result["db_restored"] is False
        assert (rb / "master.db").read_bytes() == b"snap"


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
