"""Convert on import (``app/import_convert.py``) + the converter helpers it reuses.

Unit tests fake ffmpeg / ffprobe; the ``real_ffmpeg`` tests encode short sine files
with the resolved encoder binary and skip when this machine has none.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import threading
import wave
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app import (
    audio_tags,
    ffmpeg_resolver,
    folder_watcher,
    import_refusals,
    import_tracker,
    main,
    smart_rename,
)
from app import import_convert as ic
from app import library_format_swap as lfs
from app.live_database import LiveRekordboxDB
from app.main import app
from app.quality_audit import origins, probe, store

_REAL_CHECK_OUTPUT = lfs._check_output
_REAL_CONVERT = ic.convert_and_import

#: A library that has every file, for tests that only look at the record.
_HAS_ALL = ic.LibraryLookup(path_of=lambda _tid: None, id_of=lambda _p: "1")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _options(**kw: Any) -> ic.ImportConvertOptions:
    return ic.ImportConvertOptions(**{"target": "aiff", **kw})


# ── options + rate / bitrate rules ───────────────────────────────────────────


class TestOptions:
    @pytest.mark.parametrize(
        ("target", "rate"),
        [("mp3", 96000), ("wma", 96000), ("ogg", 96000), ("opus", 44100), ("aiff", 22050)],
    )
    def test_rate_the_target_cannot_take_is_refused(self, target: str, rate: int) -> None:
        with pytest.raises(ValidationError):
            _options(target=target, sample_rate=rate)

    @pytest.mark.parametrize("kbps", [16, 400])
    def test_bitrate_outside_32_to_320_is_refused(self, kbps: int) -> None:
        with pytest.raises(ValidationError):
            _options(target="mp3", bitrate_kbps=kbps)

    def test_unknown_target_is_refused(self) -> None:
        with pytest.raises(ValidationError):
            _options(target="mp2")

    @pytest.mark.parametrize(
        ("target", "source", "requested", "expected"),
        [
            ("aiff", 96000, None, 96000),
            ("flac", 44100, 48000, 48000),
            ("mp3", 96000, None, 48000),  # Layer III stops at 48 kHz
            ("mp3", 88200, None, 44100),
            ("mp3", 44100, None, 44100),
            ("wma", 176400, None, 44100),
            ("opus", 44100, None, 48000),  # libopus encodes 48 kHz only
            ("aac", 96000, None, 96000),
            ("aac", 192000, None, 96000),  # ffmpeg's AAC encoder stops at 96 kHz
            ("aac", 176400, None, 88200),
            ("ogg", 96000, None, 48000),  # libvorbis with a bitrate stops at 48 kHz
            ("mp3", 192000, None, 48000),
        ],
    )
    def test_output_rate(self, target: str, source: int, requested: Any, expected: int) -> None:
        assert ic.output_sample_rate(target, source, requested) == expected

    def test_panel_rates_per_target(self) -> None:
        assert ic.allowed_sample_rates("aiff") == (44100, 48000, 96000)
        assert ic.allowed_sample_rates("mp3") == (44100, 48000)
        assert ic.allowed_sample_rates("opus") == (48000,)


class TestLossyKbps:
    @pytest.mark.parametrize(
        ("requested", "expected"), [(None, 320), (320, 320), (200, 192), (128, 128)]
    )
    def test_lossless_source_gets_the_request_snapped_to_mp3_steps(
        self, monkeypatch: pytest.MonkeyPatch, requested: Any, expected: int
    ) -> None:
        def _no_probe(_p: Path) -> int:
            raise AssertionError("lossless sources are not probed")

        monkeypatch.setattr(lfs, "_probe_bitrate_bps", _no_probe)
        assert lfs._lossy_kbps_for(Path("/m/a.flac"), "mp3", requested) == expected

    @pytest.mark.parametrize(
        ("target", "source_bps", "expected"),
        [("mp3", 128_000, 128), ("mp3", 256_000, 256), ("aac", 128_000, 130), ("ogg", 96_000, 97)],
    )
    def test_lossy_source_is_never_inflated(
        self, monkeypatch: pytest.MonkeyPatch, target: str, source_bps: int, expected: int
    ) -> None:
        monkeypatch.setattr(lfs, "_probe_bitrate_bps", lambda _p: source_bps)
        assert lfs._lossy_kbps_for(Path("/m/a.m4a"), target, 320) == expected

    def test_wma_source_counts_as_lossy(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(lfs, "_probe_bitrate_bps", lambda _p: 128_000)
        assert lfs._lossy_kbps_for(Path("/m/a.WMA"), "mp3", 320) == 128

    def test_unprobeable_lossy_source_fails(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(lfs, "_probe_bitrate_bps", lambda _p: None)
        with pytest.raises(RuntimeError, match="bitrate"):
            lfs._lossy_kbps_for(Path("/m/a.mp3"), "aac", 256)

    @pytest.mark.parametrize(
        ("target", "mono", "requested", "expected"),
        [
            ("opus", True, 320, 256),
            ("opus", False, 320, 320),
            ("ogg", True, 320, 240),
            ("ogg", True, 192, 192),
            ("ogg", False, 32, 48),  # below libvorbis' stereo floor
            ("aac", True, 320, 320),
        ],
    )
    def test_request_stays_inside_the_encoder_range(
        self,
        monkeypatch: pytest.MonkeyPatch,
        target: str,
        mono: bool,
        requested: int,
        expected: int,
    ) -> None:
        monkeypatch.setattr(lfs, "_is_mono", lambda _p: mono)
        assert lfs._lossy_kbps_for(Path("/m/a.flac"), target, requested) == expected

    def test_lossless_target_has_no_rate(self) -> None:
        assert lfs._lossy_kbps_for(Path("/m/a.mp3"), "alac", 320) is None

    def test_engine_targets_keep_the_old_rule(self, monkeypatch: pytest.MonkeyPatch) -> None:
        cmds: list[list[str]] = []
        monkeypatch.setattr(lfs, "_probe_bitrate_bps", lambda _p: 256_000)
        monkeypatch.setattr(lfs, "_exec_ffmpeg", lambda cmd, dst: cmds.append(cmd))
        lfs._run_ffmpeg_convert(Path("/m/a.m4a"), Path("/m/a.mp3"), 44100, "mp3", "ff")
        lfs._run_ffmpeg_convert(Path("/m/a.flac"), Path("/m/b.mp3"), 44100, "mp3", "ff", 192)
        lfs._run_ffmpeg_convert(Path("/m/a.flac"), Path("/m/c.ogg"), 44100, "ogg", "ff", 256)
        assert [c[c.index("-b:a") + 1] for c in cmds] == ["256k", "192k", "256k"]
        assert cmds[2][cmds[2].index("-c:a") + 1] == "libvorbis"


class TestConverterCommand:
    @pytest.mark.parametrize(
        ("name", "spec"), [("a.ogg", "0:s:a:0"), ("a.OPUS", "0:s:a:0"), ("a.flac", "0")]
    )
    def test_ogg_tags_are_read_from_the_stream(self, name: str, spec: str) -> None:
        cmd = lfs._build_ffmpeg_cmd(Path(f"/m/{name}"), Path("/m/b.aiff"), 44100, "aiff", "ff")
        assert cmd[cmd.index("-map_metadata") + 1] == spec

    @pytest.mark.parametrize(
        ("name", "depth", "expected"),
        [("a.mp3", None, "s16p"), ("a.m4a", 24, None), ("a.flac", None, None)],
    )
    def test_alac_of_a_lossy_source_is_16_bit(
        self, monkeypatch: pytest.MonkeyPatch, name: str, depth: Any, expected: Any
    ) -> None:
        monkeypatch.setattr(lfs, "_probe_bit_depth", lambda _p: depth)
        fmt = lfs._flac_sample_fmt_for(Path(f"/m/{name}"), "alac")
        assert fmt == expected
        cmd = lfs._build_ffmpeg_cmd(
            Path(f"/m/{name}"), Path("/m/b.m4a"), 44100, "alac", "ff", sample_fmt=fmt
        )
        assert ("-sample_fmt" in cmd) is (expected is not None)


class TestCheckOutputResample:
    @pytest.mark.parametrize(
        ("got", "error"),
        [
            ((480000, 48000, 10.0), None),
            ((479000, 48000, 9.98), None),  # within 0.1 s
            ((240000, 48000, 10.0), "5.0 s long, source 10.0 s"),
            ((441000, 44100, 10.0), "44100 Hz, requested 48000 Hz"),
            ((480000, 48000, 5.0), "header says 5.000 s"),
        ],
    )
    def test_resampled_output_is_compared_in_seconds(
        self, monkeypatch: pytest.MonkeyPatch, got: tuple[int, int, float], error: Any
    ) -> None:
        lengths = {"src": lfs.DecodedLength(441000, 44100, 10.0), "out": lfs.DecodedLength(*got)}
        monkeypatch.setattr(lfs, "_probe_decoded_length", lambda p: lengths[p.stem])
        if error is None:
            _REAL_CHECK_OUTPUT(Path("/m/src.flac"), Path("/m/out.aiff"), 48000)
        else:
            with pytest.raises(RuntimeError, match=error):
                _REAL_CHECK_OUTPUT(Path("/m/src.flac"), Path("/m/out.aiff"), 48000)


class TestNeedsConversion:
    @pytest.mark.parametrize(
        ("name", "target", "rate", "kbps", "source_bps", "expected"),
        [
            ("a.aiff", "aiff", 44100, None, None, False),
            ("a.aif", "aiff", 44100, None, None, False),
            ("a.flac", "aiff", 44100, None, None, True),
            ("a.aiff", "aiff", 48000, None, None, True),  # resample asked
            ("a.mp3", "mp3", 44100, 320, 320_000, False),
            ("a.mp3", "mp3", 44100, 128, 320_000, True),  # clearly lower
            ("a.mp3", "mp3", 44100, 256, 262_144, False),  # a 256k file probing high
            ("a.mp3", "mp3", 44100, None, 320_000, False),
            ("a.wav", "mp3", 44100, 320, None, True),
        ],
    )
    def test_same_format_is_imported_as_is(
        self,
        monkeypatch: pytest.MonkeyPatch,
        name: str,
        target: str,
        rate: int,
        kbps: Any,
        source_bps: Any,
        expected: bool,
    ) -> None:
        monkeypatch.setattr(lfs, "_probe_bitrate_bps", lambda _p: source_bps)
        opts = _options(target=target, bitrate_kbps=kbps)
        assert ic.needs_conversion(Path(f"/m/{name}"), opts, rate, 44100) is expected

    @pytest.mark.parametrize(
        ("depth", "target", "expected"),
        [(16, "alac", False), (None, "alac", True), (None, "aac", False), (24, "aac", True)],
    )
    @pytest.mark.parametrize("suffix", [".m4a", ".mp4"])
    def test_m4a_tells_alac_from_aac_by_bit_depth(
        self, monkeypatch: pytest.MonkeyPatch, depth: Any, target: str, expected: bool, suffix: str
    ) -> None:
        monkeypatch.setattr(lfs, "_probe_bit_depth", lambda _p: depth)
        monkeypatch.setattr(lfs, "_probe_bitrate_bps", lambda _p: 256_000)
        opts = _options(target=target)
        assert ic.needs_conversion(Path(f"/m/a{suffix}"), opts, 44100, 44100) is expected

    def test_target_path(self) -> None:
        assert ic.target_path(Path("/m/x.flac"), "aiff") == Path("/m/x.aiff")
        assert ic.target_path(Path("/m/x.wav"), "alac") == Path("/m/x.m4a")
        assert ic.target_path(Path("/m/x.MP3"), "mp3") == Path("/m/x (converted).mp3")


# ── convert_and_import with a fake encoder ───────────────────────────────────


@pytest.fixture
def fake_encode(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Encode = write ``ENCODED`` bytes; probes answer 44.1 kHz / 900 kbps / 16 bit.

    The origin probe answers what ffprobe says about these bytes: no audio. A real start
    of ffprobe per song may take 30 s each, three of them outlast the wait in ``_join``.
    """
    state: dict[str, Any] = {"calls": [], "fail_encode": None, "fail_check": None}

    def _encode(src: Path, dst: Path, rate: int, target: str, ffmpeg_bin=None, max_kbps=None):
        state["calls"].append((src, dst, rate, target, max_kbps))
        dst.write_bytes(b"ENCODED" * 300)
        if state["fail_encode"]:
            raise RuntimeError(state["fail_encode"])

    def _check(src: Path, out: Path, sample_rate: int | None = None) -> None:
        if state["fail_check"]:
            raise RuntimeError(state["fail_check"])

    monkeypatch.setattr(lfs, "_run_ffmpeg_convert", _encode)
    monkeypatch.setattr(lfs, "_check_output", _check)
    monkeypatch.setattr(lfs, "_probe_sample_rate", lambda _p: 44100)
    monkeypatch.setattr(lfs, "_probe_bitrate_bps", lambda _p: 900_000)
    monkeypatch.setattr(lfs, "_probe_bit_depth", lambda _p: 16)
    no_audio = probe.ProbeInfo(None, None, None, None, None, None, None, error="no audio")
    monkeypatch.setattr(probe, "ffprobe", lambda _p: no_audio)
    return state


@pytest.fixture
def original(tmp_path: Path) -> Path:
    src = tmp_path / "drop" / "Song.flac"
    src.parent.mkdir()
    src.write_bytes(bytes(range(256)) * 400)
    return src


def _job(
    tmp_path: Path, backup: bool = True, upload: bool = False, **kw: Any
) -> ic.ImportConvertJob:
    opts = _options(backup_originals=backup, **kw)
    return ic.ImportConvertJob(opts, tmp_path / "backups" if backup else None, upload, day="D1")


def _backed_up(folder: Path) -> list[dict[str, Any]]:
    lines = (folder / ic.MANIFEST_NAME).read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


class TestConvertAndImport:
    def test_backup_on_moves_the_original_byte_identical(
        self, tmp_path: Path, fake_encode: dict[str, Any], original: Path
    ) -> None:
        sha = _sha(original)
        imported: list[Path] = []
        res = ic.convert_and_import(original, _job(tmp_path), lambda p: imported.append(p) or "7")

        dst = original.with_suffix(".aiff")
        assert imported == [dst] and res.imported == "7" and res.path == dst and res.converted
        assert not original.exists() and dst.exists()
        backup = tmp_path / "backups" / "D1" / "Song.flac"
        assert res.backup == backup and _sha(backup) == sha
        (entry,) = _backed_up(backup.parent)
        assert entry["original"]["path"] == str(original)
        assert entry["original"]["sha256"] == sha and entry["original"]["format"] == "flac"
        assert entry["backup"] == str(backup)
        assert entry["converted"]["path"] == str(dst) and entry["converted"]["target"] == "aiff"
        assert not list(original.parent.glob("*.lms-convert*"))

    def test_backup_name_clash_gets_a_number(
        self, tmp_path: Path, fake_encode: dict[str, Any], original: Path
    ) -> None:
        clash = tmp_path / "backups" / "D1" / "Song.flac"
        clash.parent.mkdir(parents=True)
        clash.write_bytes(b"older backup")
        res = ic.convert_and_import(original, _job(tmp_path), lambda p: "1")
        assert res.backup == clash.parent / "Song (2).flac"
        assert clash.read_bytes() == b"older backup"

    def test_one_day_folder_lists_every_original(
        self, tmp_path: Path, fake_encode: dict[str, Any], original: Path
    ) -> None:
        second = original.with_name("Zwei ä.wav")
        second.write_bytes(b"w" * 5000)
        for src in (original, second):  # one request per upload = one job per file
            ic.convert_and_import(src, _job(tmp_path), lambda p: "1")
        folder = tmp_path / "backups" / "D1"
        assert [Path(e["backup"]).name for e in _backed_up(folder)] == ["Song.flac", "Zwei ä.wav"]
        assert [p.name for p in (tmp_path / "backups").iterdir()] == ["D1"]

    def test_backup_off_never_deletes_the_users_file(
        self, tmp_path: Path, fake_encode: dict[str, Any], original: Path
    ) -> None:
        sha = _sha(original)
        res = ic.convert_and_import(original, _job(tmp_path, backup=False), lambda p: "1")
        assert res.converted and res.backup is None and _sha(original) == sha
        assert sorted(p.name for p in original.parent.iterdir()) == ["Song.aiff", "Song.flac"]
        assert not (tmp_path / "backups").exists()

    def test_backup_off_removes_the_apps_upload_copy(
        self, tmp_path: Path, fake_encode: dict[str, Any], original: Path
    ) -> None:
        job = _job(tmp_path, backup=False, upload=True)
        seen: list[bool] = []
        ic.convert_and_import(original, job, lambda p: seen.append(original.exists()))
        assert seen == [True]  # still there while the import runs
        assert [p.name for p in original.parent.iterdir()] == ["Song.aiff"]

    @pytest.mark.parametrize("failure", ["fail_encode", "fail_check"])
    def test_encode_or_check_failure_keeps_the_original(
        self, tmp_path: Path, fake_encode: dict[str, Any], original: Path, failure: str
    ) -> None:
        sha = _sha(original)
        fake_encode[failure] = "boom"
        with pytest.raises(RuntimeError, match="boom"):
            ic.convert_and_import(original, _job(tmp_path), lambda p: pytest.fail("imported"))
        assert _sha(original) == sha
        assert sorted(p.name for p in original.parent.iterdir()) == ["Song.flac"]
        assert not (tmp_path / "backups").exists()

    def test_import_failure_removes_the_converted_file(
        self, tmp_path: Path, fake_encode: dict[str, Any], original: Path
    ) -> None:
        def _fail(p: Path) -> None:
            raise ValueError("Track already exists")

        with pytest.raises(ValueError):
            ic.convert_and_import(original, _job(tmp_path), _fail, lambda p: False)
        assert sorted(p.name for p in original.parent.iterdir()) == ["Song.flac"]

    def test_import_failure_after_the_row_keeps_the_converted_file(
        self, tmp_path: Path, fake_encode: dict[str, Any], original: Path
    ) -> None:
        def _fail(p: Path) -> None:
            raise RuntimeError("playlist write failed")

        with pytest.raises(RuntimeError):
            ic.convert_and_import(original, _job(tmp_path), _fail, lambda p: True)
        assert sorted(p.name for p in original.parent.iterdir()) == ["Song.aiff", "Song.flac"]

    def test_existing_target_is_never_overwritten(
        self, tmp_path: Path, fake_encode: dict[str, Any], original: Path
    ) -> None:
        other = original.with_suffix(".aiff")
        other.write_bytes(b"someone else's file")
        res = ic.convert_and_import(original, _job(tmp_path), lambda p: p)
        assert other.read_bytes() == b"someone else's file"
        assert res.imported == res.path == original.with_name("Song (2).aiff")

    def test_target_made_by_another_program_meanwhile_is_kept(
        self, tmp_path: Path, fake_encode: dict[str, Any], original: Path, monkeypatch
    ) -> None:
        other = original.with_suffix(".aiff")
        monkeypatch.setattr(lfs, "_check_output", lambda *_a: other.write_bytes(b"theirs"))
        with pytest.raises(FileExistsError):
            ic.convert_and_import(original, _job(tmp_path), lambda p: "1")
        assert other.read_bytes() == b"theirs"
        assert sorted(p.name for p in original.parent.iterdir()) == ["Song.aiff", "Song.flac"]

    @pytest.mark.parametrize("hard_links", [True, False])
    def test_publish_off_windows_never_replaces_a_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hard_links: bool
    ) -> None:
        def _no_link(*_a: Any) -> None:
            raise PermissionError("operation not permitted")  # exFAT

        fake_os = SimpleNamespace(name="posix", link=os.link if hard_links else _no_link)
        monkeypatch.setattr(ic, "os", fake_os)
        work, dst = tmp_path / "a.lms-convert.aiff", tmp_path / "a.aiff"
        work.write_bytes(b"mine")
        ic._publish(work, dst)
        assert dst.read_bytes() == b"mine" and not work.exists()
        work.write_bytes(b"second")
        with pytest.raises(FileExistsError):
            ic._publish(work, dst)
        assert dst.read_bytes() == b"mine"

    def test_lossy_origin_of_the_converted_file_is_recorded(
        self, tmp_path: Path, fake_encode: dict[str, Any], original: Path
    ) -> None:
        mp3 = original.with_name("Lossy.mp3")
        mp3.write_bytes(b"m" * 4096)
        lossy = ic.convert_and_import(mp3, _job(tmp_path), lambda p: ("42", {}))
        lossless = ic.convert_and_import(original, _job(tmp_path), lambda p: ("43", {}))
        row = store.get_origin(store.path_key(str(lossy.path)))
        assert row is not None and (row["codec"], row["track_id"]) == ("mp3", "42")
        assert store.get_origin(store.path_key(str(lossless.path))) is None
        assert origins.of_file(str(lossy.path)) is not None

    def test_converted_before_needs_the_same_audio_and_target(
        self, tmp_path: Path, fake_encode: dict[str, Any], original: Path
    ) -> None:
        assert ic.converted_before(original, "aiff", _HAS_ALL) is None
        res = ic.convert_and_import(original, _job(tmp_path, backup=False), lambda p: "1")
        assert ic.converted_before(original, "aiff", _HAS_ALL) == res.path
        assert ic.converted_before(original, "mp3", _HAS_ALL) is None
        assert ic.converted_before(original.with_suffix(".wav"), "aiff", _HAS_ALL) is None
        original.write_bytes(b"another song" * 900)
        assert ic.converted_before(original, "aiff", _HAS_ALL) is None

    def test_failed_import_with_a_row_is_still_recorded(
        self, tmp_path: Path, fake_encode: dict[str, Any], original: Path
    ) -> None:
        def _fails(_p: Path) -> str:
            raise ValueError("analysis failed")

        with pytest.raises(ValueError, match="analysis"):
            ic.convert_and_import(original, _job(tmp_path), _fails, lambda _p: True)
        assert ic.converted_before(original, "aiff", _HAS_ALL) == original.with_suffix(".aiff")

    def test_parallel_uploads_of_one_stem_get_two_files(
        self, tmp_path: Path, fake_encode: dict[str, Any], original: Path
    ) -> None:
        wav = original.with_suffix(".wav")
        wav.write_bytes(b"w" * 5000)
        both = threading.Barrier(2, timeout=10)

        def _import(p: Path) -> Path:
            both.wait()  # both conversions are past their name choice, neither has finished
            return p

        paths: list[Path] = []
        jobs = [
            threading.Thread(
                target=lambda src=src: paths.append(
                    ic.convert_and_import(src, _job(tmp_path), _import).path
                )
            )
            for src in (original, wav)
        ]
        for t in jobs:
            t.start()
        for t in jobs:
            t.join(timeout=20)
        assert sorted(p.name for p in paths) == ["Song (2).aiff", "Song.aiff"]
        assert len({dst for _src, dst, *_rest in fake_encode["calls"]}) == 2
        assert not ic._CLAIMED

    def test_running_conversion_is_known_to_the_folder_watcher(
        self, tmp_path: Path, fake_encode: dict[str, Any], original: Path
    ) -> None:
        """A watched folder reports the new file after 2.5 s, long before its row exists:
        the watcher imported it (and the original) a second time."""
        dst = original.with_suffix(".aiff")
        during: list[bool] = []

        def _import(p: Path) -> str:
            during.extend(ic.is_converting(f.resolve()) for f in (original, dst))
            during.append(ic.is_converting(original.with_name("Other.flac")))
            return "1"

        ic.convert_and_import(original, _job(tmp_path), _import)
        assert during == [True, True, False]
        assert not ic.is_converting(original.resolve()) and not ic.is_converting(dst.resolve())

    def test_at_most_two_encodes_at_once(
        self, tmp_path: Path, fake_encode: dict[str, Any], original: Path, monkeypatch
    ) -> None:
        running: list[int] = []
        peak: list[int] = []
        encode = lfs._run_ffmpeg_convert
        release = threading.Event()

        def _slow(*a: Any, **kw: Any) -> None:
            running.append(1)
            peak.append(len(running))
            release.wait(timeout=10)
            encode(*a, **kw)
            running.pop()

        monkeypatch.setattr(lfs, "_run_ffmpeg_convert", _slow)
        files = [original.with_name(f"t{i}.flac") for i in range(6)]
        for f in files:
            f.write_bytes(b"x" * 5000)
        jobs = [
            threading.Thread(target=ic.convert_and_import, args=(f, _job(tmp_path), lambda p: "1"))
            for f in files
        ]
        for t in jobs:
            t.start()
        while len(peak) < 2:
            threading.Event().wait(0.01)
        release.set()
        for t in jobs:
            t.join(timeout=20)
        assert len(peak) == 6 and max(peak) == 2

    def test_same_format_is_imported_unchanged(
        self, tmp_path: Path, fake_encode: dict[str, Any], original: Path
    ) -> None:
        res = ic.convert_and_import(original, _job(tmp_path, target="flac"), lambda p: p)
        assert res.imported == original and not res.converted and original.exists()
        assert res.note == "Already FLAC - imported as it is"
        assert fake_encode["calls"] == [] and not (tmp_path / "backups").exists()

    def test_request_reaches_the_encoder(
        self, tmp_path: Path, fake_encode: dict[str, Any], original: Path
    ) -> None:
        job = _job(tmp_path, target="mp3", bitrate_kbps=192, sample_rate=48000)
        ic.convert_and_import(original, job, lambda p: "1")
        ((_src, dst, rate, target, kbps),) = fake_encode["calls"]
        assert (dst.name, rate, target, kbps) == ("Song.lms-convert.mp3", 48000, "mp3", 192)

    def test_cross_drive_backup_copies_and_verifies(
        self, tmp_path: Path, fake_encode: dict[str, Any], original: Path, monkeypatch
    ) -> None:
        monkeypatch.setattr(ic, "_same_drive", lambda a, b: False)
        sha = _sha(original)
        res = ic.convert_and_import(original, _job(tmp_path), lambda p: "1")
        assert res.backup is not None and _sha(res.backup) == sha and not original.exists()

    def test_backup_copy_mismatch_keeps_the_original(
        self, tmp_path: Path, fake_encode: dict[str, Any], original: Path, monkeypatch
    ) -> None:
        monkeypatch.setattr(ic, "_same_drive", lambda a, b: False)
        monkeypatch.setattr(ic, "_sha256", lambda p: "x" if "backups" in str(p) else "y")
        res = ic.convert_and_import(original, _job(tmp_path), lambda p: "1")
        assert res.backup is None and original.exists() and "not backed up" in res.note
        assert not list((tmp_path / "backups" / "D1").iterdir())

    def test_locked_original_leaves_no_second_copy(
        self, tmp_path: Path, fake_encode: dict[str, Any], original: Path, monkeypatch
    ) -> None:
        monkeypatch.setattr(ic, "_same_drive", lambda a, b: False)
        unlink = Path.unlink

        def _locked(self: Path, missing_ok: bool = False) -> None:
            if self == original:
                raise PermissionError("in use by another program")
            unlink(self, missing_ok=missing_ok)

        monkeypatch.setattr(Path, "unlink", _locked)
        res = ic.convert_and_import(original, _job(tmp_path), lambda p: "1")
        assert res.converted and res.backup is None and original.exists()
        assert "in use by another program" in res.note
        assert not list((tmp_path / "backups" / "D1").iterdir())


# ── tags the import reads ────────────────────────────────────────────────────


def _wav(path: Path) -> Path:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(44100)
        w.writeframes(bytes(4 * 4410))
    return path


_TAGS = {
    "title": "Tïtle",
    "artist": "Artist & Co",
    "album": "Album X",
    "genre": "Techno",
    "comment": "a comment",
    "isrc": "DEABC1234567",
}


class TestCarryTags:
    def test_tags_isrc_and_cover_reach_a_wav(self, tmp_path: Path) -> None:
        src, out = _wav(tmp_path / "a.wav"), _wav(tmp_path / "b.wav")
        audio_tags.write_tags(src, _TAGS, artwork=b"\xff\xd8cover", backup=False)
        ic._write_isrc(src, _TAGS["isrc"])
        ic._carry_tags(src, out)
        got = audio_tags.read_tags(out)
        assert {k: got[k] for k in _TAGS} == _TAGS
        assert audio_tags.read_artwork(out) == b"\xff\xd8cover"

    def test_untagged_file_keeps_the_name_of_its_source(self, tmp_path: Path) -> None:
        src = _wav(tmp_path / "Some Artist - Some Title.wav")
        out = _wav(tmp_path / "Some Artist - Some Title (converted).lms-convert.wav")
        ic._carry_tags(src, out)
        got = audio_tags.read_tags(out)
        assert (got["artist"], got["title"]) == ("Some Artist", "Some Title")

    def test_fields_that_arrived_are_not_rewritten(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        tags = {
            "src": {"title": "T", "year": "2024", "comment": "c", "isrc": ""},
            "out": {"title": "T", "year": "2024", "comment": "", "isrc": ""},
        }
        written: list[dict[str, Any]] = []
        monkeypatch.setattr(audio_tags, "read_tags", lambda p: tags[Path(p).stem])
        monkeypatch.setattr(
            audio_tags, "write_tags", lambda p, u, **kw: written.append({**u, **kw})
        )
        ic._carry_tags(tmp_path / "src.flac", tmp_path / "out.aiff")
        assert written == [{"comment": "c", "artwork": None, "backup": False}]


def _takes_all(_path: str) -> None:
    return None


class TestPrepare:
    def test_missing_encoder_is_409(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            ffmpeg_resolver, "resolve_for_encoder", lambda enc: SimpleNamespace(available=False)
        )
        with pytest.raises(HTTPException) as e:
            ic.prepare(_options(target="opus"), {}, lambda raw: Path(raw), _takes_all)
        assert e.value.status_code == 409 and "libopus" in str(e.value.detail)

    def test_format_the_rekordbox_library_cannot_hold_is_409(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            ffmpeg_resolver, "resolve_for_encoder", lambda enc: SimpleNamespace(available=True)
        )
        live = LiveRekordboxDB.import_refusal
        with pytest.raises(HTTPException) as e:
            ic.prepare(_options(target="ogg"), {}, lambda raw: Path(raw), live)
        assert e.value.status_code == 409 and "cannot hold" in str(e.value.detail)
        targets = ic.options_payload({}, lambda raw: Path(raw), live)["targets"]
        refused = {t["id"] for t in targets if not t["available"]}
        assert refused == {"ogg", "opus", "wma"} == set(ic.NOT_IN_REKORDBOX)
        assert all(t["reason"] for t in targets if not t["available"])

    def test_refused_backup_folder_names_the_folder(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr(
            ffmpeg_resolver, "resolve_for_encoder", lambda enc: SimpleNamespace(available=True)
        )

        def _refuse(raw: str) -> Path:
            raise HTTPException(409, "dest_dir is inside a watched scan folder")

        settings = {ic.SETTINGS_KEY: str(tmp_path / "bk")}
        with pytest.raises(HTTPException) as e:
            ic.prepare(_options(), settings, _refuse, _takes_all)
        assert e.value.status_code == 409
        assert str(tmp_path / "bk") in str(e.value.detail)
        assert "the folder is inside a watched scan folder" in str(e.value.detail)
        assert ic.options_payload(settings, _refuse, _takes_all)["backup_dir_problem"] == (
            "the folder is inside a watched scan folder"
        )
        job = ic.prepare(_options(backup_originals=False), settings, _refuse, _takes_all)
        assert job.backup_root is None and not job.upload

    def test_default_folder_is_in_the_music_folder(self) -> None:
        assert ic.backup_dir_from({}) == Path.home() / "Music" / "LMS Import Originals"
        assert ic.backup_dir_from({ic.SETTINGS_KEY: "  "}) == ic.default_backup_dir()


# ── routes ────────────────────────────────────────────────────────────────────


def _request(method: str, url: str, headers: dict[str, str], **kw: Any) -> httpx.Response:
    async def _go() -> httpx.Response:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            return await ac.request(method, url, headers=headers, **kw)

    return asyncio.run(_go())


def _join(name_prefix: str) -> None:
    for t in threading.enumerate():
        if t.name.startswith(name_prefix) and t is not threading.current_thread():
            t.join(timeout=60)
            assert not t.is_alive(), f"{t.name} still runs after 60 s"


@pytest.fixture
def route_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Stub library + settings; ``convert_and_import`` records its job and imports as is."""
    library = SimpleNamespace(tracks={}, import_refusal=_takes_all)
    settings: dict[str, Any] = {"scan_folders": [], ic.SETTINGS_KEY: str(tmp_path / "bk")}
    seen: list[tuple[Path, ic.ImportConvertJob]] = []

    def _convert(src: Path, job: ic.ImportConvertJob, do_import: Any, is_known: Any = None):
        seen.append((src, job))
        return ic.ConvertResult(do_import(src), src, converted=False)

    def _process_import(fp: Path, **_kw: Any) -> tuple[str, dict[str, Any]]:
        library.tracks[f"t{len(library.tracks)}"] = {"path": str(Path(fp).absolute())}
        return f"t{len(library.tracks) - 1}", {}

    monkeypatch.setattr(main, "db", library)
    monkeypatch.setattr(main, "_reject_while_rekordbox_runs", lambda *_a: None)
    monkeypatch.setattr(main.SettingsManager, "load", staticmethod(lambda: dict(settings)))
    monkeypatch.setattr(main.SettingsManager, "save", staticmethod(settings.update))
    monkeypatch.setattr(main.ImportManager, "process_import", staticmethod(_process_import))
    monkeypatch.setattr(ic, "convert_and_import", _convert)
    monkeypatch.setattr(
        ffmpeg_resolver, "resolve_for_encoder", lambda enc: SimpleNamespace(available=True)
    )
    monkeypatch.setattr(import_tracker, "_TASKS", {})
    return SimpleNamespace(settings=settings, seen=seen, library=library)


class TestRoutes:
    def test_import_paths_passes_the_options(
        self, tmp_path: Path, route_env: SimpleNamespace, auth_token: dict[str, str]
    ) -> None:
        f = tmp_path / "drop" / "a.flac"
        f.parent.mkdir()
        f.write_bytes(b"x" * 64)
        body = {
            "paths": [str(f)],
            "convert": {"target": "mp3", "bitrate_kbps": 320, "backup_originals": True},
        }
        r = _request("POST", "/api/library/import-paths", auth_token, json=body)
        assert r.status_code == 200, r.text
        _join("drop-import")
        ((src, job),) = route_env.seen
        assert src == f and job.options.target == "mp3" and job.options.bitrate_kbps == 320
        assert job.backup_root == (tmp_path / "bk").resolve()
        (task,) = import_tracker.get_all().values()
        assert task["status"] == "Completed"
        assert [s["stage"] for s in task["stage_history"]][:3] == [
            "Queued",
            "Converting",
            "Analyzing",
        ]

    def test_import_paths_without_convert_never_converts(
        self, tmp_path: Path, route_env: SimpleNamespace, auth_token: dict[str, str]
    ) -> None:
        f = tmp_path / "drop" / "a.flac"
        f.parent.mkdir()
        f.write_bytes(b"x" * 64)
        r = _request("POST", "/api/library/import-paths", auth_token, json={"paths": [str(f)]})
        assert r.status_code == 200, r.text
        _join("drop-import")
        assert route_env.seen == [] and len(route_env.library.tracks) == 1

    def test_backup_folder_inside_a_scan_folder_is_refused(
        self, tmp_path: Path, route_env: SimpleNamespace, auth_token: dict[str, str]
    ) -> None:
        route_env.settings["scan_folders"] = [str(tmp_path)]
        f = tmp_path / "a.flac"
        f.write_bytes(b"x")
        body = {"paths": [str(f)], "convert": {"target": "aiff"}}
        r = _request("POST", "/api/library/import-paths", auth_token, json=body)
        assert r.status_code == 409 and "Backup folder" in r.json()["detail"]
        assert import_tracker.get_all() == {}

    def test_leftover_work_file_in_a_dropped_folder_is_no_track(
        self, tmp_path: Path, route_env: SimpleNamespace, auth_token: dict[str, str]
    ) -> None:
        drop = tmp_path / "drop"
        drop.mkdir()
        song = drop / "a.flac"
        song.write_bytes(b"x" * 64)
        lfs._convert_tmp_path(song.with_suffix(".aiff")).write_bytes(b"half a song")
        r = _request("POST", "/api/library/import-paths", auth_token, json={"paths": [str(drop)]})
        assert r.status_code == 200 and r.json()["queued_total"] == 1, r.text
        _join("drop-import")
        assert [Path(t["path"]).name for t in route_env.library.tracks.values()] == ["a.flac"]

    def test_dropping_a_folder_again_skips_its_converted_originals(
        self, tmp_path: Path, route_env: SimpleNamespace, auth_token: dict[str, str]
    ) -> None:
        drop = tmp_path / "drop"
        drop.mkdir()
        for name in ("a.flac", "b.flac"):
            (drop / name).write_bytes(b"x" * 64)
        (drop / "a.aiff").write_bytes(b"converted before")
        route_env.library.tracks["7"] = {"path": str(drop / "a.aiff")}
        ic._remember(drop / "a.flac", drop / "a.aiff", "aiff", "7", None)
        body = {"paths": [str(drop / "a.flac"), str(drop / "b.flac")]}
        body["convert"] = {"target": "aiff", "backup_originals": False}  # type: ignore[assignment]
        r = _request("POST", "/api/library/import-paths", auth_token, json=body)
        assert r.status_code == 200, r.text
        _join("drop-import")
        assert [src.name for src, _job_ in route_env.seen] == ["b.flac"]
        skipped = [t for t in import_tracker.get_all().values() if t["status"] == "Skipped"]
        assert [(t["error"], t["local_track_id"]) for t in skipped] == [
            ("Already in library as a.aiff", "7")
        ]

    def test_dropping_the_original_again_finds_the_renamed_track(
        self, route_env: SimpleNamespace, left_over: Path, auth_token: dict[str, str]
    ) -> None:
        _rename(route_env.library, "c1", "New name")
        body = {"paths": [str(left_over)], "convert": {"target": "aiff", "backup_originals": False}}
        r = _request("POST", "/api/library/import-paths", auth_token, json=body)
        assert r.status_code == 200, r.text
        _join("drop-import")
        (task,) = import_tracker.get_all().values()
        assert (task["status"], task["error"], task["local_track_id"]) == (
            "Skipped",
            "Already in library as New name.aiff",
            "c1",
        )
        assert route_env.seen == []

    @pytest.mark.parametrize("backup", [True, False])
    def test_two_songs_with_one_stem_are_both_imported(
        self,
        tmp_path: Path,
        route_env: SimpleNamespace,
        fake_encode: dict[str, Any],
        auth_token: dict[str, str],
        monkeypatch: pytest.MonkeyPatch,
        backup: bool,
    ) -> None:
        """01.flac + 01.wav, and song.wav beside a song.aiff the library already has."""
        monkeypatch.setattr(ic, "convert_and_import", _REAL_CONVERT)
        monkeypatch.setattr(main, "_validate_export_dir", Path)
        drop = tmp_path / "drop"
        drop.mkdir()
        for name in ("01.flac", "01.wav", "song.wav", "song.aiff"):
            (drop / name).write_bytes(name.encode() * 600)
        route_env.library.tracks["old"] = {"path": str(drop / "song.aiff")}
        convert = {"target": "aiff", "backup_originals": backup}

        def _drop() -> tuple[list[str], list[str]]:
            import_tracker._TASKS.clear()
            body = {"paths": [str(drop)], "convert": convert}
            r = _request("POST", "/api/library/import-paths", auth_token, json=body)
            assert r.status_code == 200, r.text
            _join("drop-import")
            tasks = import_tracker.get_all().values()
            assert all(t["status"] in ("Completed", "Skipped") for t in tasks), list(tasks)
            return (
                sorted(Path(t["path"]).name for t in route_env.library.tracks.values()),
                sorted(str(t["status"]) for t in tasks),
            )

        rows = ["01 (2).aiff", "01.aiff", "song (2).aiff", "song.aiff"]
        assert _drop() == (rows, ["Completed"] * 3 + ["Skipped"])
        # Again: the originals left there (backup off) are known by their record.
        assert _drop() == (rows, ["Skipped"] * (4 if backup else 7))

    def test_backed_up_originals_are_no_new_tracks(
        self, tmp_path: Path, route_env: SimpleNamespace, auth_token: dict[str, str]
    ) -> None:
        day = tmp_path / "Music" / "LMS Import Originals" / "2026-12-23"
        day.mkdir(parents=True)
        for f in (day / "old.flac", tmp_path / "Music" / "new.flac"):
            f.write_bytes(b"x" * 64)
        (day / ic.MANIFEST_NAME).write_text("{}\n", encoding="utf-8")

        def _drop(folder: Path) -> list[str]:
            body = {"paths": [str(folder)]}
            r = _request("POST", "/api/library/import-paths", auth_token, json=body)
            assert r.status_code == 200, r.text
            _join("drop-import")
            return sorted(Path(t["path"]).name for t in route_env.library.tracks.values())

        assert _drop(tmp_path / "Music") == ["new.flac"]
        assert _drop(day.parent) == ["new.flac", "old.flac"]  # picked on purpose

    def test_converted_file_gets_no_tag_backup(
        self, tmp_path: Path, route_env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[tuple[str, dict[str, Any]]] = []
        monkeypatch.setattr(
            main.ImportManager,
            "process_import",
            staticmethod(lambda p, **kw: calls.append((p.name, kw)) or ("1", {})),
        )
        src = tmp_path / "a.flac"
        job = ic.ImportConvertJob(_options(), None)

        def _convert(s: Path, j: Any, do_import: Any, is_known: Any = None) -> ic.ConvertResult:
            do_import(s)  # already the target format
            return ic.ConvertResult(do_import(s.with_suffix(".aiff")), s, converted=True)

        monkeypatch.setattr(ic, "convert_and_import", _convert)
        main._import_one(src, "tid", job, progress=20)
        assert calls == [("a.flac", {}), ("a.aiff", {"tag_backup": False})]

    def test_bad_convert_options_are_422(
        self, tmp_path: Path, route_env: SimpleNamespace, auth_token: dict[str, str]
    ) -> None:
        body = {"paths": [str(tmp_path)], "convert": {"target": "mp3", "sample_rate": 96000}}
        r = _request("POST", "/api/library/import-paths", auth_token, json=body)
        assert r.status_code == 422

    def test_upload_passes_the_options(
        self, tmp_path: Path, route_env: SimpleNamespace, auth_token: dict[str, str], monkeypatch
    ) -> None:
        monkeypatch.setattr(main, "MUSIC_DIR", tmp_path / "music")
        (tmp_path / "music").mkdir()
        convert = json.dumps({"target": "aiff", "backup_originals": False})
        r = _request(
            "POST",
            "/api/audio/import?wait=true",
            auth_token,
            files={"files": ("Up.flac", b"y" * 64, "audio/flac")},
            data={"convert": convert},
        )
        assert r.status_code == 200, r.text
        assert r.json()[0]["status"] == "success"
        ((src, job),) = route_env.seen
        assert src == tmp_path / "music" / "Up.flac"
        assert job.options.target == "aiff" and job.backup_root is None and job.upload

    def test_upload_in_a_relative_music_folder_reports_full_paths(
        self, tmp_path: Path, route_env: SimpleNamespace, auth_token: dict[str, str], monkeypatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(main, "MUSIC_DIR", Path("music"))
        (tmp_path / "music").mkdir()

        def _convert(src: Path, job: Any, do_import: Any, is_known: Any = None) -> Any:
            return ic.ConvertResult(do_import(src), src.with_suffix(".aiff"), converted=True)

        monkeypatch.setattr(ic, "convert_and_import", _convert)
        r = _request(
            "POST",
            "/api/audio/import?wait=true",
            auth_token,
            files={"files": ("Up.flac", b"y" * 64, "audio/flac")},
            data={"convert": json.dumps({"target": "aiff", "backup_originals": False})},
        )
        assert r.status_code == 200, r.text
        (task,) = import_tracker.get_all().values()
        assert Path(task["converted_path"]) == (tmp_path / "music" / "Up.aiff")

    def test_upload_with_bad_convert_json_is_422(
        self, route_env: SimpleNamespace, auth_token: dict[str, str]
    ) -> None:
        r = _request(
            "POST",
            "/api/audio/import",
            auth_token,
            files={"files": ("Up.flac", b"y", "audio/flac")},
            data={"convert": '{"target": "mp2"}'},
        )
        assert r.status_code == 422

    def test_options_and_backup_dir_setting(
        self, tmp_path: Path, route_env: SimpleNamespace, auth_token: dict[str, str]
    ) -> None:
        r = _request("GET", "/api/import/options", auth_token)
        assert r.status_code == 200, r.text
        body = r.json()
        assert [t["id"] for t in body["targets"]][:4] == ["aiff", "flac", "wav", "mp3"]
        assert body["backup_dir"] == str(tmp_path / "bk") and body["backup_dir_custom"]
        assert body["backup_dir_problem"] is None

        new = tmp_path / "originals"
        r = _request("POST", "/api/import/backup-dir", auth_token, json={"path": str(new)})
        assert r.status_code == 200, r.text
        assert route_env.settings[ic.SETTINGS_KEY] == str(new.resolve())

        r = _request("POST", "/api/import/backup-dir", auth_token, json={"path": "relative/x"})
        assert r.status_code == 422
        assert route_env.settings[ic.SETTINGS_KEY] == str(new.resolve())

        r = _request("POST", "/api/import/backup-dir", auth_token, json={"path": ""})
        assert r.status_code == 200 and route_env.settings[ic.SETTINGS_KEY] == ""
        assert r.json()["backup_dir"] == str(ic.default_backup_dir())


# ── real ffmpeg ───────────────────────────────────────────────────────────────


def _encoder_or_skip(codec: str) -> str:
    resolved = ffmpeg_resolver.resolve_for_encoder(codec)
    if not resolved.available or not resolved.binary:
        pytest.skip(f"no ffmpeg with {codec}")
    if not shutil.which(ffmpeg_resolver.resolve_ffprobe()):
        pytest.skip("no ffprobe")
    return resolved.binary


def _sine(tmp: Path, name: str, codec_args: list[str], rate: int = 44100) -> Path:
    ff = _encoder_or_skip("flac")
    out = tmp / name
    lavfi = f"sine=frequency=440:duration=3:sample_rate={rate}"
    head = [ff, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", lavfi, "-ac", "2"]
    subprocess.run(
        [*head, *codec_args, "-y", str(out)],
        check=True,
        timeout=60,
    )
    return out


def _stream(path: Path) -> dict[str, Any]:
    entries = "stream=codec_name,sample_rate,bit_rate"
    probe = [ffmpeg_resolver.resolve_ffprobe(), "-v", "error", "-select_streams", "a:0"]
    r = subprocess.run(
        [*probe, "-show_entries", entries, "-of", "json", str(path)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    return json.loads(r.stdout)["streams"][0]


@pytest.mark.parametrize(
    ("src_name", "src_args", "target", "kbps", "rate", "codec", "out_rate"),
    [
        ("a.flac", ["-c:a", "flac"], "aiff", None, None, "pcm_s16le", 44100),
        ("b.aiff", ["-c:a", "pcm_s16le"], "mp3", 320, None, "mp3", 44100),
        ("c.flac", ["-c:a", "flac"], "flac", None, 48000, "flac", 48000),
        ("d.wav", ["-c:a", "pcm_s16le"], "alac", None, None, "alac", 44100),
        ("e.wav", ["-c:a", "pcm_s16le"], "aac", 256, None, "aac", 44100),
        ("f.wav", ["-c:a", "pcm_s16le"], "ogg", 192, None, "vorbis", 44100),
        ("g.wav", ["-c:a", "pcm_s16le"], "opus", 128, None, "opus", 48000),
        ("h.wav", ["-c:a", "pcm_s16le"], "wma", 192, None, "wmav2", 44100),
    ],
)
def test_real_encode_passes_the_preflight(
    tmp_path: Path,
    src_name: str,
    src_args: list[str],
    target: str,
    kbps: Any,
    rate: Any,
    codec: str,
    out_rate: int,
) -> None:
    _encoder_or_skip(str(lfs.ENCODE_TARGETS[target]["required_encoder"]))
    src = _sine(tmp_path, src_name, src_args)
    sha = _sha(src)
    job = ic.ImportConvertJob(
        _options(target=target, bitrate_kbps=kbps, sample_rate=rate),
        tmp_path / "bk",
    )
    imported: list[Path] = []
    res = ic.convert_and_import(src, job, lambda p: imported.append(p))
    assert res.converted and imported == [res.path] and res.path.exists()
    info = _stream(res.path)
    assert info["codec_name"] == codec and int(info["sample_rate"]) == out_rate
    if target == "mp3":
        assert int(info["bit_rate"]) == kbps * 1000
    assert res.backup is not None and _sha(res.backup) == sha and not src.exists()


# ── a converted original that stays in a watched folder ──────────────────────


def _watcher_start(monkeypatch: pytest.MonkeyPatch, folder: Path) -> list[tuple[str, str]]:
    """The watcher as the app starts it, over ``folder``: name + status of its tasks."""
    monkeypatch.setattr(folder_watcher, "_instance", None)
    monkeypatch.setattr(import_tracker, "_TASKS", {})
    main._start_folder_watcher()
    watcher = folder_watcher.get_watcher()
    assert watcher is not None
    try:
        watcher._initial_scan(folder)
    finally:
        folder_watcher.shutdown_watcher()
    return sorted(
        (Path(t["file_path"]).name, t["status"]) for t in import_tracker.get_all().values()
    )


def _folder_scan(
    monkeypatch: pytest.MonkeyPatch, folder: Path, auth_token: dict[str, str]
) -> list[tuple[str, str]]:
    monkeypatch.setattr(import_tracker, "_TASKS", {})
    r = _request("POST", "/api/library/scan-folder", auth_token, json={"path": str(folder)})
    assert r.status_code == 200, r.text
    _join("scan-")
    return sorted(
        (Path(t["file_path"]).name, t["status"]) for t in import_tracker.get_all().values()
    )


@pytest.fixture(params=["watcher", "scan-folder"])
def look_through(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, auth_token: dict[str, str]
) -> Any:
    """One pass over a folder by the watcher or by the folder scan."""
    if request.param == "watcher":
        return lambda folder: _watcher_start(monkeypatch, folder)
    return lambda folder: _folder_scan(monkeypatch, folder, auth_token)


@pytest.fixture
def left_over(route_env: SimpleNamespace, original: Path) -> Path:
    """``Song.flac`` was imported as ``Song.aiff``, backup off: both are in the folder."""
    converted = original.with_suffix(".aiff")
    converted.write_bytes(b"FORM" * 100)
    route_env.library.tracks["c1"] = {"path": str(converted)}
    ic._remember(original, converted, "aiff", "c1", None)
    main._resolve_cached.cache_clear()
    return original


def _rename(library: SimpleNamespace, tid: str, stem: str) -> Path:
    """Smart Rename on the stub library; returns the new file."""

    def _update(track_id: str, path: str) -> bool:
        library.tracks[track_id]["path"] = Path(path).as_posix()
        return True

    db = SimpleNamespace(get_track_details=library.tracks.get, update_track_path=_update)
    done = smart_rename.rename_tracks(db, [tid], stem)
    assert done["errors"] == [], done
    main._resolve_cached.cache_clear()
    return Path(done["success"][0]["path"])


class TestLeftOverOriginal:
    def test_is_never_imported_a_second_time(
        self, route_env: SimpleNamespace, left_over: Path, look_through: Any
    ) -> None:
        for _start in range(2):
            assert look_through(left_over.parent) == []
        assert list(route_env.library.tracks) == ["c1"]

    def test_other_audio_under_the_same_path_is_imported(
        self, route_env: SimpleNamespace, left_over: Path, look_through: Any
    ) -> None:
        left_over.write_bytes(b"another song" * 900)
        assert look_through(left_over.parent) == [("Song.flac", "Completed")]

    def test_is_imported_when_the_converted_track_has_left_the_library(
        self, route_env: SimpleNamespace, left_over: Path, look_through: Any
    ) -> None:
        del route_env.library.tracks["c1"]
        left_over.with_suffix(".aiff").unlink()
        assert look_through(left_over.parent) == [("Song.flac", "Completed")]

    def test_stays_known_after_the_converted_track_was_renamed(
        self, route_env: SimpleNamespace, left_over: Path, look_through: Any
    ) -> None:
        assert _rename(route_env.library, "c1", "New name").name == "New name.aiff"
        for _start in range(2):
            assert look_through(left_over.parent) == []
        assert list(route_env.library.tracks) == ["c1"]

    def test_stays_known_after_a_relocate_or_a_format_change(
        self, route_env: SimpleNamespace, left_over: Path, look_through: Any
    ) -> None:
        """Both keep the row's ID; the old path may go to another track."""
        moved = left_over.parent.parent / "elsewhere" / "Song.mp3"
        moved.parent.mkdir()
        left_over.with_suffix(".aiff").rename(moved)
        route_env.library.tracks["c1"]["path"] = moved.as_posix()
        assert look_through(left_over.parent) == []

    def test_record_without_a_track_id_learns_it(
        self, route_env: SimpleNamespace, left_over: Path, look_through: Any
    ) -> None:
        """Written before records had the ID; or the track was removed and imported again."""
        for unknown in (None, "gone"):
            path = route_env.library.tracks["c1"]["path"]
            ic._remember(left_over, Path(path), "aiff", unknown, None)
            assert look_through(left_over.parent) == []
            _rename(route_env.library, "c1", f"After {unknown}")
            assert look_through(left_over.parent) == []

    def test_renamed_converted_track_that_was_removed_counts_no_more(
        self, route_env: SimpleNamespace, left_over: Path, look_through: Any
    ) -> None:
        _rename(route_env.library, "c1", "New name").unlink()
        del route_env.library.tracks["c1"]
        assert look_through(left_over.parent) == [("Song.flac", "Completed")]

    def test_only_a_recorded_source_is_read(
        self,
        route_env: SimpleNamespace,
        left_over: Path,
        look_through: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        (left_over.parent / "new.flac").write_bytes(b"n" * 64)
        digest_of: list[str] = []
        real = origins.audio_digest

        def _digest(path: str) -> str | None:
            digest_of.append(Path(path).name)
            return real(path)

        monkeypatch.setattr(origins, "audio_digest", _digest)
        assert look_through(left_over.parent) == [("new.flac", "Completed")]
        assert digest_of == ["Song.flac"]

    def test_unreadable_record_imports_as_before(
        self,
        route_env: SimpleNamespace,
        left_over: Path,
        look_through: Any,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        def _broken(_key: str) -> Any:
            raise sqlite3.DatabaseError("file is not a database")

        monkeypatch.setattr(store, "get_conversions", _broken)
        assert look_through(left_over.parent) == [("Song.flac", "Completed")]
        assert "record_not_readable" in caplog.text


def test_import_by_hand_of_a_remembered_file_still_shows_its_error(
    tmp_path: Path,
    route_env: SimpleNamespace,
    auth_token: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bad = tmp_path / "drop" / "bad.mp3"
    bad.parent.mkdir()
    bad.write_text("no audio in here")

    def _fails(_fp: Path, **_kw: Any) -> None:
        raise RuntimeError("Audio analysis failed: not an audio file, or damaged (X)")

    monkeypatch.setattr(main.ImportManager, "process_import", staticmethod(_fails))
    monkeypatch.setattr(import_refusals, "_has_no_audio", lambda _p: True)
    assert _watcher_start(monkeypatch, bad.parent) == [("bad.mp3", "Failed")]
    assert _watcher_start(monkeypatch, bad.parent) == []

    r = _request("POST", "/api/library/import-paths", auth_token, json={"paths": [str(bad)]})
    assert r.status_code == 200, r.text
    _join("drop-import")
    (task,) = import_tracker.get_all().values()
    assert task["status"] == "Failed" and "damaged" in task["error"]
    assert _folder_scan(monkeypatch, bad.parent, auth_token) == [("bad.mp3", "Failed")]
