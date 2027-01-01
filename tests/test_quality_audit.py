"""Quality audit A-D: spectrum measurement, tier rules, flags, store, resumable scan, routes.

Tier thresholds are the user's (2026-10-24, memory "Quality Tiers"); the spectral
cases use synthetic noise with a known lowpass, so they need no audio fixtures.
Only the last two tests need ffmpeg and skip without it.
"""

from __future__ import annotations

import asyncio
import inspect
import itertools
import json
import math
import os
import queue
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import numpy as np
import pytest
from fastapi import FastAPI
from scipy import signal

from app.auth import require_session
from app.quality_audit import probe, routes, scanner, spectrum, store, tiers

SR = 44100


def _noise(seconds: float = 12.0, seed: int = 1) -> np.ndarray:
    """Music-like stereo noise (1/f-ish tilt), float in [-0.8, 0.8]."""
    rng = np.random.default_rng(seed)
    white = rng.standard_normal((int(SR * seconds), 2))
    b, a = signal.butter(1, 2000 / (SR / 2))
    x = signal.lfilter(b, a, white, axis=0) * 0.6 + white * 0.05
    return x / (np.abs(x).max() * 1.25)


def _lowpass(x: np.ndarray, hz: float) -> np.ndarray:
    """Encoder-style lowpass: brick wall with a 150 Hz ramp (a Butterworth is far softer)."""
    spec = np.fft.rfft(x, axis=0)
    f = np.fft.rfftfreq(x.shape[0], 1 / SR)
    gain = np.clip((hz + 75 - f) / 150, 0.0, 1.0)
    return np.fft.irfft(spec * gain[:, None], n=x.shape[0], axis=0)


def _analyse(x: np.ndarray, channels: int = 2) -> tuple[spectrum.ProfileAnalysis, Any]:
    acc = spectrum.SpectrumAccumulator(SR, channels)
    pcm = np.clip(np.round(x * 32767), -32768, 32767).astype(np.int16)
    raw = pcm.reshape(-1, channels).tobytes()
    for i in range(0, len(raw), 100_003):  # odd chunking: partial samples carried
        acc.feed_bytes(raw[i : i + 100_003])
    profile, _ = acc.profile()
    return spectrum.analyse_profile(profile, SR), acc.stats()


# ── spectrum ─────────────────────────────────────────────────────────────────


def test_lowpass_at_16k_is_a_hard_edge_rated_d() -> None:
    a, _ = _analyse(_lowpass(_noise(), 16000))
    assert a.method == "step" and a.hard_edge
    assert 15700 <= a.cutoff_hz <= 16400
    assert tiers.spectral_rating(a, SR).tier == "D"


@pytest.mark.parametrize(("hz", "tier"), [(18000, "C"), (19600, "B")])
def test_lowpass_lands_in_its_spectral_tier(hz: int, tier: str) -> None:
    a, _ = _analyse(_lowpass(_noise(), hz))
    assert a.hard_edge
    assert abs(a.cutoff_hz - hz) < 300
    assert tiers.spectral_rating(a, SR).tier == tier


def test_full_band_noise_has_no_step_and_rates_a() -> None:
    a, stats = _analyse(_noise())
    assert a.method == "level" and not a.hard_edge
    assert a.cutoff_hz >= tiers.CUT_A_MIN_44K
    assert tiers.spectral_rating(a, SR).tier == "A"
    assert stats.frames_profile >= tiers.MIN_RELIABLE_FRAMES


def test_quiet_full_band_content_is_not_cut_off() -> None:
    """HF 80 dB under a loud bass line, but far above the s16 floor (PC case 2026-12-02)."""
    rng = np.random.default_rng(3)
    t = np.arange(SR * 12) / SR
    bass = 0.8 * np.sin(2 * np.pi * 55 * t)
    x = np.stack([bass, bass], axis=1) + rng.standard_normal((t.size, 2)) * 0.002
    a, _ = _analyse(x)
    assert a.method == "level"
    assert a.cutoff_hz >= tiers.CUT_A_MIN_44K
    assert tiers.spectral_rating(a, SR).tier == "A"


def test_silence_has_no_cutoff() -> None:
    a, stats = _analyse(np.zeros((SR * 2, 2)))
    assert a.cutoff_hz is None and a.method == "silent"
    assert stats.frames_profile == 0


def test_clipping_and_dual_mono_are_measured() -> None:
    x = _noise(4.0)
    x[: SR // 2] = np.sign(x[: SR // 2]) * 1.2  # hard-clipped half second
    x[:, 1] = x[:, 0]
    _, stats = _analyse(x)
    assert stats.clip_samples > 0
    assert stats.side_ratio_db is not None and stats.side_ratio_db < tiers.DUAL_MONO_DB


def test_profile_round_trips_through_float16() -> None:
    p = np.linspace(-70.0, 60.0, 2049)
    back = spectrum.profile_from_bytes(spectrum.profile_to_bytes(p))
    assert np.max(np.abs(back - p)) < 0.1


# ── paper tier ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("codec", "kbps", "enc", "tier"),
    [
        ("mp3", 128, None, "D"),
        ("mp3", 160, None, "C"),
        ("mp3", 224, None, "C"),
        ("mp3", 256, None, "B"),
        ("mp3", 320, None, "B"),
        ("mp3", 228, "-V 0", "B"),
        ("aac", 96, None, "D"),
        ("aac", 128, None, "C"),
        ("aac", 188, None, "B"),
        ("opus", 128, None, "B"),
        ("opus", 64, None, "D"),
    ],
)
def test_lossy_paper_tier(codec: str, kbps: int, enc: str | None, tier: str) -> None:
    assert tiers.lossy_tier(codec, kbps, enc) == tier


def _probe(codec: str, kbps: int | None = None, **kw: Any) -> probe.ProbeInfo:
    base = dict(
        codec=codec,
        container=None,
        sample_rate=44100,
        channels=2,
        bits=16,
        bitrate_kbps=kbps,
        duration_s=300.0,
    )
    base.update(kw)
    return probe.ProbeInfo(**base)


def test_paper_rating_rules() -> None:
    assert tiers.paper_rating(exists=False, probe=None).tier == "D"
    assert tiers.paper_rating(exists=True, probe=_probe("flac")).tier == "A"
    bad = probe.ProbeInfo(None, None, None, None, None, None, None, error="Invalid data")
    assert tiers.paper_rating(exists=True, probe=bad).defect
    assert tiers.paper_rating(exists=True, probe=_probe("mp3", 320, channels=1)).tier == "D"
    assert tiers.paper_rating(exists=True, probe=_probe("flac", sample_rate=22050)).tier == "D"
    # lossless container + known lossy original = the original's tier (memory "konvertiert")
    src = _probe("aac", 256)
    assert tiers.paper_rating(exists=True, probe=_probe("pcm_s16be"), source=src).tier == "B"


def test_provisional_paper_uses_size_for_m4a() -> None:
    # Rekordbox stores the PCM rate for AAC; size / length is the real one.
    r = tiers.provisional_paper(
        ext=".m4a",
        exists=True,
        rb_bitrate=1411,
        rb_sample_rate=44100,
        size_kbps=258,
    )
    assert r.tier == "B"


def test_a_known_lossy_origin_caps_the_paper_tier() -> None:
    aiff = tiers.provisional_paper(
        ext=".aiff", exists=True, rb_bitrate=1411, rb_sample_rate=44100, size_kbps=1411
    )
    assert aiff.tier == "A"
    assert tiers.cap_by_origin(aiff, "mp3", 320).tier == "B"
    capped = tiers.cap_by_origin(aiff, "aac", 130)
    assert (capped.tier, capped.reasons) == ("C", ("lossless container, lossy original aac 130k",))
    # a lossy file made from it carries no more than the original did
    mp3 = tiers.paper_rating(exists=True, probe=_probe("mp3", 320))
    assert tiers.cap_by_origin(mp3, "mp3", 128).tier == "D"
    assert tiers.cap_by_origin(mp3, "mp3", 320) is mp3
    missing = tiers.paper_rating(exists=False, probe=None)
    assert tiers.cap_by_origin(missing, "mp3", 128) is missing  # a defect keeps its reason


# ── verdict + flags ──────────────────────────────────────────────────────────


def _analysis(cut: float, hard: bool, step: float | None = None) -> spectrum.ProfileAnalysis:
    return spectrum.ProfileAnalysis(
        cutoff_hz=cut,
        step_hz=step if step is not None else (cut + 200 if hard else None),
        step_db=30.0 if hard else None,
        hard_edge=hard,
        floor_db=-68.0,
        peak_db=30.0,
        method="step" if hard else "level",
    )


def _judge(
    ext: str, pr: probe.ProbeInfo, a: spectrum.ProfileAnalysis | None, **kw: Any
) -> tiers.Verdict:
    paper = tiers.paper_rating(exists=True, probe=pr, source=kw.pop("source", None))
    m = tiers.Measurement(
        decoded_s=kw.pop("decoded_s", 300.0),
        frames_profile=kw.pop("frames", 2000),
        sample_rate=pr.sample_rate,
    )
    return tiers.judge(
        ext=ext,
        paper=paper,
        probe=pr,
        analysis=a,
        measurement=m,
        has_source=kw.pop("has_source", False),
        rb_length_s=kw.pop("rb_length_s", 300.0),
        **kw,
    )


def test_fake_lossless_is_converted_inflated_and_d() -> None:
    v = _judge(".flac", _probe("flac"), _analysis(16630, True))
    assert v.tier == "D"
    assert "converted" in v.flags and "inflated" in v.flags
    assert tiers.plan_action(v)[0] == tiers.ACTION_UPGRADE


def test_known_lossy_original_is_converted_not_inflated() -> None:
    v = _judge(
        ".aiff",
        _probe("pcm_s16be"),
        _analysis(19800, True),
        source=_probe("aac", 256),
        has_source=True,
    )
    assert v.tier == "B"
    assert v.flags == ["converted"]


def test_upsampled_mp3_is_inflated() -> None:
    v = _judge(".mp3", _probe("mp3", 320), _analysis(16200, True))
    assert v.paper.tier == "B" and v.tier == "D"
    assert "inflated" in v.flags and "converted" not in v.flags


def test_cutoff_near_a_deciding_line_is_check() -> None:
    v = _judge(".mp3", _probe("mp3", 160), _analysis(17100, True))
    assert v.tier == "C"
    assert "check" in v.flags and tiers.R_BOUNDARY in v.codes
    # the same distance to a line that changes nothing is no doubt
    v = _judge(".mp3", _probe("mp3", 128), _analysis(16900, True))
    assert v.tier == "D" and "check" not in v.flags


@pytest.mark.parametrize("cut", [19800, 18000, 16000])
def test_rolloff_without_hard_edge_is_check_not_a_lower_tier(cut: int) -> None:
    """Decision A1 (2026-11-08): only a hard edge rates; a soft roll-off is "prüfen"."""
    s = tiers.spectral_rating(_analysis(cut, False), SR)
    assert s.tier is None and s.rolloff_tier in ("B", "C", "D")
    v = _judge(".wav", _probe("pcm_s16le"), _analysis(cut, False))
    assert v.tier == "A" and v.flags == ["check"] and tiers.R_NATURAL in v.codes
    assert tiers.plan_action(v) is None
    # lossy: the paper tier stands; a roll-off below it is a doubt, not "aufgeblasen"
    v = _judge(".mp3", _probe("mp3", 320), _analysis(cut, False))
    assert v.tier == "B" and v.flags == ([] if s.rolloff_tier == "B" else ["check"])


def test_full_band_without_edge_is_a_and_needs_no_check() -> None:
    assert tiers.spectral_rating(_analysis(20600, False), SR).tier == "A"
    v = _judge(".flac", _probe("flac"), _analysis(20600, False))
    assert v.tier == "A" and v.flags == []
    # just under the A line: still A (the paper), the roll-off only adds "check"
    v = _judge(".flac", _probe("flac"), _analysis(20400, False))
    assert v.tier == "A" and v.flags == ["check"]


def test_truncated_file_is_a_defect() -> None:
    v = _judge(".mp3", _probe("mp3", 320), _analysis(20100, True), decoded_s=120.0)
    assert v.tier == "D" and "defect" in v.flags
    assert tiers.plan_action(v)[0] == tiers.ACTION_UPGRADE


def test_override_wins_and_is_marked() -> None:
    v = _judge(".mp3", _probe("mp3", 320), _analysis(16200, True), override_tier="B")
    assert v.tier == "B" and "override" in v.flags
    assert v.override == {"tier": "B", "note": "", "auto_tier": "D"}


# ── store + resumable scan ───────────────────────────────────────────────────


@pytest.fixture
def qstore(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_file = tmp_path / "quality_audit.db"
    monkeypatch.setenv(store.ENV_DB_PATH, str(db_file))
    store.close()
    scanner.clear_caches()
    yield db_file
    store.close()


def test_store_round_trip_and_override(qstore: Path) -> None:
    v0 = store.version()
    store.put_measurement(
        "k1",
        size=10,
        mtime_ns=20,
        measure_version=scanner.MEASURE_VERSION,
        elapsed_ms=5,
        probe={"codec": "mp3"},
        source=None,
        encoder=None,
        decode={"decoded_s": 1.0},
        profile=b"\x00\x00",
        analysis_version=scanner.ANALYSIS_VERSION,
        analysis={"cutoff_hz": 16000},
    )
    row = store.get_measurement("k1")
    assert row["probe"] == {"codec": "mp3"} and row["size"] == 10
    assert store.get_profile("k1") == b"\x00\x00"
    store.set_override("k1", "C", "by ear", 10, 20)
    assert store.all_overrides()["k1"]["tier"] == "C"
    assert store.clear_override("k1") and store.all_overrides() == {}
    assert store.version() > v0
    assert qstore.exists()


def _fake_record(path: str) -> dict[str, Any]:
    return {
        "probe": _probe("mp3", 320).to_dict(),
        "source": None,
        "encoder": None,
        "decode": {
            "decoded_s": 300.0,
            "error_lines": 0,
            "returncode": 0,
            "sample_rate": 44100,
            "channels": 2,
            "frames_profile": 2000,
            "samples": 300 * 44100,
            "clip_samples": 0,
            "side_ratio_db": -12.0,
        },
        "profile": None,
        "analysis": _analysis(20100, True).to_dict(),
        "elapsed_ms": 1,
    }


@pytest.fixture
def library_files(tmp_path: Path) -> list[dict[str, Any]]:
    music = tmp_path / "music"
    music.mkdir()
    tracks = []
    for i in range(6):
        p = music / f"t{i}.mp3"
        p.write_bytes(b"x" * (100 + i))
        tracks.append(
            {"ID": str(i), "Title": f"T{i}", "path": str(p), "TotalTime": 300, "Bitrate": 320}
        )
    tracks.append({"ID": "99", "Title": "stream", "path": "soundcloud:tracks:1"})
    return tracks


#: How long a stand-in tool holds its pipes when nothing ends it. Code that waits for it
#: finds it ended; code that keeps its own budget (about 1 s) returns long before.
HOLD_S = 60.0
#: Limit of a wait for an outcome that must come. Only a hang reaches it, so it says
#: nothing about the speed of the PC. Longer than HOLD_S: a red run ends by itself.
WAIT_S = 2 * HOLD_S


def _wait_for(reached: Callable[[], bool]) -> bool:
    deadline = time.monotonic() + WAIT_S
    while not reached():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.001)
    return True


def test_scan_stops_and_resumes_without_remeasuring(
    qstore: Path, library_files: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = threading.Semaphore(0)
    measured: list[str] = []

    def fake_measure(path, listing, should_stop=None):
        while not gate.acquire(timeout=0.01):
            if should_stop is not None and should_stop():
                return None  # killed mid-decode
        measured.append(path)
        return _fake_record(path)

    monkeypatch.setattr(scanner, "measure_file", fake_measure)
    jobs = scanner.scan_jobs(library_files)
    assert len(jobs) == 6  # the stream is skipped
    sc = scanner.QualityScanner()
    sc.start(jobs, workers=1)
    gate.release()
    gate.release()
    assert _wait_for(lambda: sc.status()["done"] == 2)
    sc.stop()
    assert sc.wait(WAIT_S)
    st = sc.status()
    assert st["state"] == "stopped" and st["done"] == 2 and st["measured"] == 2
    assert store.count_measurements() == 2

    jobs = scanner.scan_jobs(library_files)  # resume: only the 4 unmeasured
    assert len(jobs) == 4
    for _ in range(4):
        gate.release()
    sc.start(jobs, workers=2)
    assert sc.wait(WAIT_S)
    st = sc.status()
    assert st["state"] == "finished" and st["measured"] == 4
    assert store.count_measurements() == 6
    assert len(measured) == len(set(measured)) == 6

    report = scanner.build_report(library_files)
    s = report["summary"]
    assert s["measured"] == 6 and s["streams"] == 1 and s["tiers"]["B"] == 6


def test_changed_file_is_stale_and_rescanned(
    qstore: Path, library_files: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scanner, "measure_file", lambda p, listing, s=None: _fake_record(p))
    sc = scanner.QualityScanner()
    sc.start(scanner.scan_jobs(library_files), workers=2)
    assert sc.wait(WAIT_S)
    Path(library_files[0]["path"]).write_bytes(b"changed and longer")
    scanner.clear_caches()
    jobs = scanner.scan_jobs(library_files)
    assert [j.track_id for j in jobs] == ["0"]
    row = scanner.build_report(library_files)["rows"][0]
    assert row["stale"] and not row["measured"]


_SCHEMA_1 = """
CREATE TABLE measurements (path TEXT PRIMARY KEY, size INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL, measure_version INTEGER NOT NULL, measured_at TEXT NOT NULL,
    elapsed_ms INTEGER, probe TEXT, source TEXT, encoder TEXT, decode TEXT, profile BLOB,
    analysis_version INTEGER, analysis TEXT);
CREATE TABLE overrides (path TEXT PRIMARY KEY, tier TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
    size INTEGER, mtime_ns INTEGER, created_at TEXT NOT NULL);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT INTO meta VALUES ('schema_version', '1');
"""


def _rename(track: dict[str, Any], name: str) -> str:
    """What Smart Rename does: os.rename + the library row's new path. Returns the old path."""
    old = Path(track["path"])
    os.rename(old, old.with_name(name))
    track["path"] = str(old.with_name(name))
    scanner.clear_caches()
    return str(old)


def _put(track: dict[str, Any], track_id: str | None) -> None:
    """Store _fake_record() for ``track`` as the scan would."""
    rec, sig = _fake_record(track["path"]), probe.file_signature(track["path"])
    assert sig is not None
    store.put_measurement(
        store.path_key(track["path"]),
        size=sig[0],
        mtime_ns=sig[1],
        measure_version=scanner.MEASURE_VERSION,
        elapsed_ms=1,
        probe=rec["probe"],
        source=None,
        encoder=None,
        decode=rec["decode"],
        profile=None,
        analysis_version=scanner.ANALYSIS_VERSION,
        analysis=rec["analysis"],
        track_id=track_id,
    )


def test_a_schema_1_store_is_migrated_and_its_rows_follow_a_rename(
    qstore: Path, library_files: list[dict[str, Any]]
) -> None:
    """Rows written before they carried a track ID follow a rename by (size, mtime_ns)."""
    con = sqlite3.connect(qstore)
    con.executescript(_SCHEMA_1)
    for t in library_files[:2]:
        rec, sig = _fake_record(t["path"]), probe.file_signature(t["path"])
        con.execute(
            "INSERT INTO measurements(path, size, mtime_ns, measure_version, measured_at, "
            "probe, decode, analysis_version, analysis) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                store.path_key(t["path"]),
                *sig,
                scanner.MEASURE_VERSION,
                "2026-12-10",
                json.dumps(rec["probe"]),
                json.dumps(rec["decode"]),
                scanner.ANALYSIS_VERSION,
                json.dumps(rec["analysis"]),
            ),
        )
    sig1 = probe.file_signature(library_files[1]["path"])
    con.execute(
        "INSERT INTO overrides VALUES (?, 'C', 'ear', ?, ?, '2026-12-10')",
        (store.path_key(library_files[1]["path"]), *sig1),
    )
    con.commit()
    con.close()

    _rename(library_files[1], "Artist - Title.mp3")
    rows = {r["id"]: r for r in scanner.build_report(library_files)["rows"]}
    assert rows["1"]["measured"] and rows["1"]["tier"] == "C" and "override" in rows["1"]["flags"]
    assert rows["1"]["override"]["stale"] is False
    k0, k1 = (store.path_key(t["path"]) for t in library_files[:2])
    assert store.identities("measurements") == {
        k0: ("0", *probe.file_signature(library_files[0]["path"])),  # stamped in place
        k1: ("1", *sig1),  # moved by its signature, stamped on the way
    }
    assert set(store.all_overrides()) == {k1}
    assert [j.track_id for j in scanner.scan_jobs(library_files)] == ["2", "3", "4", "5"]
    con = sqlite3.connect(qstore)
    version = con.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0]
    con.close()
    assert version == str(store.SCHEMA_VERSION) == "5"


def test_a_row_moves_only_to_a_track_it_clearly_belongs_to(
    qstore: Path, library_files: list[dict[str, Any]]
) -> None:
    """Track ID first, a signature only when unambiguous, never away from a file still there."""
    a, b = library_files[3], library_files[4]
    Path(b["path"]).write_bytes(Path(a["path"]).read_bytes())
    st = Path(a["path"]).stat()
    os.utime(b["path"], ns=(st.st_atime_ns, st.st_mtime_ns))  # a and b: one signature
    for t in library_files[:6]:
        _put(t, None if t in (a, b) else t["ID"])  # a, b: written before rows had track IDs
    t0 = library_files[0]
    store.set_override(
        store.path_key(t0["path"]), "D", "", *probe.file_signature(t0["path"]), track_id="0"
    )

    # relinked to another file (format converter, a re-download): moved by track ID, stale
    mp3 = Path(t0["path"])
    mp3.rename(mp3.with_name(mp3.name + ".backup-20261217"))
    t0["path"] = str(mp3.with_suffix(".aiff"))
    Path(t0["path"]).write_bytes(b"pcm" * 500)
    # removed from the library, its file kept: a copy of that file does not take its row
    copy = Path(library_files[2]["path"]).with_name("copy.mp3")
    shutil.copy2(library_files[2]["path"], copy)
    library_files[2] = {**library_files[2], "ID": "7", "path": str(copy)}
    # two rows of one signature, both files renamed, one of them left in the library
    _rename(a, "a2.mp3")
    _rename(b, "b2.mp3")
    library_files.remove(b)

    rows = {r["id"]: r for r in scanner.build_report(library_files)["rows"]}
    assert rows["0"]["stale"] and not rows["0"]["measured"]
    assert rows["0"]["tier"] == "D" and rows["0"]["override"]["stale"] is True
    assert store.path_key(str(mp3)) not in store.all_measurements()
    assert not rows["7"]["measured"] and not rows["7"]["stale"]
    assert not rows["3"]["measured"]
    assert {j.track_id for j in scanner.scan_jobs(library_files)} == {"0", "3", "7"}


def test_stop_with_every_worker_mid_decode_ends_stopped(
    qstore: Path, library_files: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """All workers leave together on stop; one of them must still close the scan.

    The last-out check used to ask ``is_alive()`` of the other workers, which a
    worker that has just released the lock still passes: about half of these
    stops stayed "stopping" for good (PC probe 2026-12-07: 99 of 200).
    """

    def blocked_measure(path, listing, should_stop=None):
        while should_stop is None or not should_stop():
            time.sleep(0.001)
        return None  # killed mid-decode

    monkeypatch.setattr(scanner, "measure_file", blocked_measure)
    jobs = scanner.scan_jobs(library_files)
    for _ in range(40):
        sc = scanner.QualityScanner()
        sc.start(jobs, workers=4)
        assert _wait_for(lambda sc=sc: len(sc.status()["current"]) == 4)
        sc.stop()
        assert sc.wait(WAIT_S)
        st = sc.status()
        assert st["state"] == "stopped" and st["done"] == 0
        assert not sc.is_running()
    assert store.count_measurements() == 0


def test_tool_failure_codes_are_not_file_problems() -> None:
    assert probe.tool_failed(0xC0000142) and probe.tool_failed(0x40010004)
    assert probe.tool_failed(-9)  # POSIX: killed by a signal
    for rc in (None, 0, 1, 0xC0000005):  # 0xC0000005: crashed on this file = file defect
        assert not probe.tool_failed(rc)
    for err in ("ffprobe-failed(rc=3221225794)", "ffprobe-missing", "ffprobe-os:13"):
        assert probe.is_tool_error(err)
    for err in (None, "", "ffprobe-timeout", "t.aiff: Invalid data found when processing input"):
        assert not probe.is_tool_error(err)


def test_ffprobe_that_cannot_start_reports_a_tool_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing = str(tmp_path / "no-ffprobe")
    monkeypatch.setattr(probe.ffmpeg_resolver, "resolve_ffprobe", lambda: missing)
    assert probe.ffprobe("t.aiff").error == "ffprobe-missing"

    def run(rc: int, err: bytes):
        return lambda cmd: subprocess.CompletedProcess(cmd, rc, b"", err)

    monkeypatch.setattr(probe, "_run_ffprobe", run(0xC0000142, b""))
    assert probe.is_tool_error(probe.ffprobe("t.aiff").error)
    monkeypatch.setattr(probe, "_run_ffprobe", run(1, b"t.aiff: Invalid data found"))
    info = probe.ffprobe("t.aiff")
    assert info.error and not probe.is_tool_error(info.error)  # the file's own problem


def _replace_tools(monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    """Every ffprobe / ffmpeg the probe starts is ``python -c <code>`` (no ffmpeg needed)."""
    real_popen = subprocess.Popen
    monkeypatch.setattr(probe.ffmpeg_resolver, "resolve_ffprobe", lambda: "ffprobe")
    monkeypatch.setattr(
        probe.ffmpeg_resolver, "resolve_for_encoder", lambda enc: SimpleNamespace(binary="ffmpeg")
    )
    monkeypatch.setattr(
        probe.subprocess, "Popen", lambda cmd, **kw: real_popen([sys.executable, "-c", code], **kw)
    )


def _wrapper(child: str) -> str:
    """Code of a shim / .cmd wrapper: runs ``child`` on its own pipes and waits for it.

    Killing the wrapper leaves ``child`` running with the pipes.
    """
    return (
        "import subprocess, sys; "
        f"subprocess.Popen([sys.executable, '-c', {child!r}], stdout=sys.stdout, "
        "stderr=sys.stderr, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)).wait()"
    )


class _StalledTool:
    """An ffprobe / ffmpeg that writes nothing and holds its pipes for HOLD_S.

    A test proves "returned without waiting for the tool" by ``ended == 0`` instead of by
    a number of seconds, which a slow PC misses.
    """

    def __init__(self, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.folder = folder
        self.procs: list[subprocess.Popen[bytes]] = []
        self._monkeypatch = monkeypatch
        # A wait for the pipes that is bounded by KILL_WAIT_S has to show up in ``ended``.
        monkeypatch.setattr(probe, "KILL_WAIT_S", 10 * HOLD_S)

    @property
    def started(self) -> int:
        return len(list(self.folder.glob("started-*")))

    @property
    def ended(self) -> int:
        return len(list(self.folder.glob("ended-*")))

    def release(self) -> None:
        (self.folder / "release").touch()

    def install(self, *, behind_wrapper: bool) -> None:
        code = (
            "import os, pathlib, time\n"
            f"folder = pathlib.Path({str(self.folder)!r})\n"
            "(folder / f'started-{os.getpid()}').touch()\n"
            f"end = time.monotonic() + {HOLD_S}\n"
            "while time.monotonic() < end and not (folder / 'release').exists():\n"
            "    time.sleep(0.05)\n"
            "(folder / f'ended-{os.getpid()}').touch()\n"
        )
        _replace_tools(self._monkeypatch, _wrapper(code) if behind_wrapper else code)
        start = probe.subprocess.Popen

        def start_and_wait(cmd: list[str], **kw: Any) -> subprocess.Popen[bytes]:
            before = self.started
            proc = start(cmd, **kw)
            self.procs.append(proc)
            # No budget may run out before the tool that has to outlast it is running.
            assert _wait_for(lambda: self.started > before or proc.poll() is not None)
            assert self.started > before, f"stand-in tool died at its start, rc={proc.returncode}"
            return proc

        self._monkeypatch.setattr(probe.subprocess, "Popen", start_and_wait)


@pytest.fixture
def stalled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_StalledTool]:
    folder = tmp_path / "stalled"
    folder.mkdir()
    tool = _StalledTool(folder, monkeypatch)
    yield tool
    tool.release()


class _Waits:
    """The time limits the probe asks for on the test's thread, in order.

    ``ended == 0`` only proves "returned within HOLD_S". A limit that is ignored, or a
    literal delay of a few seconds, shows here on a PC of any speed.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.log: list[tuple[str, float]] = []
        self._thread = threading.get_ident()
        self._inside = False
        for owner, name in (
            (subprocess.Popen, "communicate"),
            (subprocess.Popen, "wait"),
            (subprocess.Popen, "kill"),
            (threading.Thread, "join"),
            (queue.Queue, "get"),
        ):
            monkeypatch.setattr(owner, name, self._recording(name, getattr(owner, name)))

    def _recording(self, name: str, real: Callable[..., Any]) -> Callable[..., Any]:
        signature = inspect.signature(real)

        def call(*args: Any, **kw: Any) -> Any:
            # What subprocess itself waits for inside communicate() is not the probe's.
            if self._inside or threading.get_ident() != self._thread:
                return real(*args, **kw)
            limit = signature.bind(*args, **kw).arguments.get("timeout")
            self.log.append((name, math.inf if limit is None else limit))
            self._inside = True
            try:
                return real(*args, **kw)
            finally:
                self._inside = False

        return call

    def _kill_at(self) -> int:
        return [name for name, _ in self.log].index("kill")

    def before_kill(self) -> list[tuple[str, float]]:
        return self.log[: self._kill_at()]

    def for_pipes_after_kill(self) -> list[float]:
        """Without ``wait``: that is for the exit of the killed process, not for its pipes."""
        after = self.log[self._kill_at() :]
        return [limit for name, limit in after if name not in ("kill", "wait")]


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> _Waits:
    return _Waits(monkeypatch)


def test_ffprobe_timeout_returns_when_a_child_of_ffprobe_keeps_its_pipes(
    waits: _Waits, stalled: _StalledTool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ffprobe timeout holds although a child of the killed ffprobe keeps the pipes.

    Review PR #139 repro (.cmd ffprobe whose child waits 20 s, writes nothing, timeout
    2 s): subprocess.run killed only the .cmd, then waited (Windows: without a limit)
    for the pipes to close - 20.25 s. ffprobe runs before every decode and inside a
    spectrogram render slot, so a stop stayed in 'stopping' that long.
    """
    stalled.install(behind_wrapper=True)
    monkeypatch.setattr(probe, "FFPROBE_TIMEOUT_S", 1.0)
    info = probe.ffprobe("wrapped.flac")
    assert stalled.started == 1 and stalled.ended == 0  # the child still holds the pipes
    assert info.error == "ffprobe-timeout"
    assert waits.before_kill() == [("communicate", probe.FFPROBE_TIMEOUT_S)]
    assert sum(waits.for_pipes_after_kill()) <= probe.POLL_S


def test_find_lossy_original_skips_backups_deleted_since_the_listing(tmp_path: Path) -> None:
    older = tmp_path / "a.mp3.backup-20260501-100000"
    newest = tmp_path / "a.mp3.backup-20260502-100000"
    older.write_bytes(b"x")
    newest.write_bytes(b"x")
    track, listing = str(tmp_path / "a.aiff"), probe.DirListingCache()
    assert probe.find_lossy_original(track, listing) == str(newest)
    newest.unlink()
    assert probe.find_lossy_original(track, listing) == str(older)
    older.unlink()
    assert probe.find_lossy_original(track, listing) is None


def test_measure_file_raises_tool_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """PC run 2026-12-07: ffprobe that never started -> 56 files stored as undecodable (D)."""
    f = tmp_path / "t.aiff"
    f.write_bytes(b"x" * 64)
    listing = probe.DirListingCache()
    no_start = probe.ProbeInfo(None, None, None, None, None, None, None, "ffprobe-failed(rc=1)")
    monkeypatch.setattr(probe, "ffprobe", lambda p: no_start)
    with pytest.raises(scanner.ToolFailure):
        scanner.measure_file(str(f), listing)

    monkeypatch.setattr(probe, "ffprobe", lambda p: _probe("pcm_s16le"))
    monkeypatch.setattr(probe, "find_lossy_original", lambda p, listing: None)
    killed = probe.DecodeResult(
        None, 4096, SR, 2, None, 117.6, 0, None, 0x40010004, False, False, 1
    )
    monkeypatch.setattr(probe, "decode_profile", lambda *a, **k: killed)
    with pytest.raises(scanner.ToolFailure):  # was stored as "truncated" (D)
        scanner.measure_file(str(f), listing)

    stalled = probe.DecodeResult(None, 4096, SR, 2, None, 12.0, 0, None, 1, False, True, 600)
    monkeypatch.setattr(probe, "decode_profile", lambda *a, **k: stalled)
    with pytest.raises(scanner.ToolFailure):  # a decode timeout was stored as "truncated" (D)
        scanner.measure_file(str(f), listing)


def test_clear_caches_drops_listings_right_after_boot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CI 2026-12-23: a runner booted under LISTING_TTL_S ago kept the listing it should drop."""
    monkeypatch.setattr(scanner.time, "monotonic", lambda: 30.0)
    scanner.clear_caches()
    assert scanner._listing().names(str(tmp_path)) == []
    (tmp_path / "a.mp3").write_bytes(b"x")
    scanner.clear_caches()
    assert scanner._listing().names(str(tmp_path)) == ["a.mp3"]


def _decode_until(by: str, monkeypatch: pytest.MonkeyPatch) -> probe.DecodeResult:
    """Decode with a budget that runs out, or with a stop at the second look at the flag."""
    if by == "timeout":
        monkeypatch.setattr(probe, "DECODE_TIMEOUT_S", 1.0)
        return probe.decode_profile("stalled.flac", SR, 2)
    monkeypatch.setattr(probe, "DECODE_TIMEOUT_S", 10 * HOLD_S)
    looks = itertools.count()
    d = probe.decode_profile("stalled.flac", SR, 2, should_stop=lambda: next(looks) > 0)
    assert next(looks) == 2  # the first look that said stop ended it
    return d


def _assert_decode_waits(waits: _Waits) -> None:
    """Stop flag and deadline looked at every POLL_S; one POLL_S per pipe after the kill."""
    assert all(name == "get" and limit <= probe.POLL_S for name, limit in waits.before_kill())
    after = waits.for_pipes_after_kill()
    assert len(after) <= 2 and all(limit <= probe.POLL_S for limit in after)


def test_decode_times_out_when_its_budget_is_used_up(
    waits: _Waits, stalled: _StalledTool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not before DECODE_TIMEOUT_S and not later, on a clock that only the test moves."""
    stalled.install(behind_wrapper=False)
    now = [1000.0]
    monkeypatch.setattr(probe, "time", SimpleNamespace(monotonic=lambda: now[0]))
    # Clock at each look at the stop flag, which comes right before the look at the clock.
    at_look = [now[0], *(now[0] + probe.DECODE_TIMEOUT_S + d for d in (-0.1, 0.1))]
    looks: list[float] = []

    def should_stop() -> bool:
        if len(looks) == len(at_look):
            return True  # the budget is used up and the decode still runs
        now[0] = at_look[len(looks)]
        looks.append(now[0])
        return False

    d = probe.decode_profile("stalled.flac", SR, 2, should_stop=should_stop)
    assert d.timed_out and not d.stopped
    assert looks == at_look  # it went on just before the end of the budget
    assert stalled.started == 1 and stalled.ended == 0
    _assert_decode_waits(waits)


@pytest.mark.parametrize("by", ["timeout", "stop"])
def test_decode_that_writes_nothing_times_out_and_stops(
    by: str, waits: _Waits, stalled: _StalledTool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An ffmpeg that writes nothing is killed at the decode timeout and on stop.

    Review PR #139: both were only checked between two pipe reads, so an ffmpeg
    stalled without output (hung share, dying disk) held its worker until it exited:
    a stop stayed in 'stopping', the 600 s timeout never fired.
    """
    stalled.install(behind_wrapper=False)
    d = _decode_until(by, monkeypatch)
    assert stalled.started == 1 and stalled.ended == 0  # killed, not waited for
    assert d.returncode not in (None, 0)
    assert (d.timed_out, d.stopped) == (by == "timeout", by == "stop")
    assert d.decoded_s == 0.0
    _assert_decode_waits(waits)


@pytest.mark.parametrize("by", ["timeout", "stop"])
def test_decode_returns_when_a_child_of_the_decoder_keeps_its_pipes(
    by: str, waits: _Waits, stalled: _StalledTool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stop and timeout return at once although a child of the killed decoder holds the pipes.

    Behind a shim or a .cmd wrapper the real decoder is a child of the process the
    decode kills. Review PR #139 repro (.cmd decoder that waits, writes nothing): after
    the kill the decode still waited 5 s per pipe reader, stop at 1 s returned at 11 s.
    """
    stalled.install(behind_wrapper=True)
    d = _decode_until(by, monkeypatch)
    assert stalled.started == 1 and stalled.ended == 0  # the child still holds the pipes
    assert (d.timed_out, d.stopped) == (by == "timeout", by == "stop")
    _assert_decode_waits(waits)


def test_a_decoder_left_running_by_a_stop_gets_a_closed_pipe_and_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real decoder behind a killed wrapper fails its next write after a stop and exits.

    Review PR #139 repro (real ffmpeg behind a .cmd wrapper, 300 s WAV, stop after the
    first chunk): the decode's stdout stayed open, so the orphaned ffmpeg blocked on the
    full pipe for good and kept the audio file open - rename failed with WinError 32 at
    15/30/45/60 s, until the sidecar restarted.
    """
    ended = tmp_path / "ended"
    writer = (
        "import os, pathlib, sys, threading\n"
        f"threading.Timer({HOLD_S}, os._exit, (1,)).start()\n"  # bounds a red run
        "try:\n"
        "    while True:\n"
        "        sys.stdout.buffer.write(bytes(1 << 16))\n"
        "        sys.stdout.buffer.flush()\n"
        "except OSError:\n"
        f"    pathlib.Path({str(ended)!r}).touch()\n"
        "os._exit(0)\n"
    )
    _replace_tools(monkeypatch, _wrapper(writer))
    got: list[int] = []
    d = probe.decode_profile(
        "wrapped.flac", SR, 2, should_stop=lambda: bool(got), on_pcm=lambda b: got.append(len(b))
    )
    assert d.stopped and got  # the PCM came from the writer: the wrapper writes nothing
    assert _wait_for(ended.exists)


def test_decode_reads_the_whole_pipe(monkeypatch: pytest.MonkeyPatch) -> None:
    """The pipe reader thread hands over every byte and ends with the process."""
    _replace_tools(monkeypatch, f"import sys; sys.stdout.buffer.write(bytes({SR * 3 * 4}))")
    monkeypatch.setattr(probe, "DECODE_TIMEOUT_S", HOLD_S)  # reached = the end was not seen
    before = set(threading.enumerate())
    d = probe.decode_profile("ok.wav", SR, 2)
    assert d.decoded_s == pytest.approx(3.0) and d.returncode == 0
    assert not d.stopped and not d.timed_out
    assert _wait_for(
        lambda: not [t for t in set(threading.enumerate()) - before if "decode" in t.name]
    )


def test_stop_ends_a_scan_whose_decoders_write_nothing(
    qstore: Path,
    library_files: list[dict[str, Any]],
    stalled: _StalledTool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stalled.install(behind_wrapper=False)
    monkeypatch.setattr(probe, "ffprobe", lambda p: _probe("aac", 256))
    sc = scanner.QualityScanner()
    sc.start(scanner.scan_jobs(library_files), workers=2)
    assert _wait_for(lambda: stalled.started == 2)  # both workers have a decoder that stalls
    sc.stop()
    assert sc.wait(WAIT_S)
    assert stalled.started == 2 and stalled.ended == 0  # stopped, not waited for
    assert all(p.returncode not in (None, 0) for p in stalled.procs)  # killed, none left running
    st = sc.status()
    assert st["state"] == "stopped" and st["done"] == 0
    assert store.count_measurements() == 0


def test_tool_failure_stores_nothing_and_the_next_scan_retries(
    qstore: Path, library_files: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    flaky = library_files[0]["path"]

    def measure(path, listing, should_stop=None):
        if path == flaky:
            raise scanner.ToolFailure("ffprobe-failed(rc=3221225794)")
        return _fake_record(path)

    monkeypatch.setattr(scanner, "measure_file", measure)
    sc = scanner.QualityScanner()
    sc.start(scanner.scan_jobs(library_files), workers=2)
    assert sc.wait(WAIT_S)
    st = sc.status()
    assert st["state"] == "finished" and st["failed"] == 1 and st["measured"] == 5
    assert st["last_error"] == "ToolFailure"
    assert store.count_measurements() == 5
    assert [j.track_id for j in scanner.scan_jobs(library_files)] == ["0"]


def test_an_id3_tag_mutagen_rejects_does_not_cost_the_measurement(
    qstore: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An MP3 whose ID3 tag mutagen cannot read is measured and stored (review PR #139).

    Mutagen's own errors (ID3v2.5 -> ID3UnsupportedVersionError, an open error wrapped
    in MutagenError) are neither OSError nor ValueError: the optional LAME-preset read
    ended the measurement, the track counted as failed, nothing was stored, 'Retry
    unreadable' never listed it and every resume scheduled it again.
    """
    f = tmp_path / "v25.mp3"
    f.write_bytes(b"ID3\x05\x00\x00\x00\x00\x00\x00" + b"\xff\xfb\x90\x64" + bytes(4000))
    assert probe.mp3_encoder_settings(str(f)) is None
    assert probe.mp3_encoder_settings(str(tmp_path / "gone.mp3")) is None
    _replace_tools(monkeypatch, f"import sys; sys.stdout.buffer.write(bytes({SR * 2 * 4}))")
    monkeypatch.setattr(probe, "ffprobe", lambda p: _probe("mp3", 320, duration_s=2.0))
    tracks = [{"ID": "1", "Title": "v25", "path": str(f), "TotalTime": 2, "Bitrate": 320}]
    sc = scanner.QualityScanner()
    sc.start(scanner.scan_jobs(tracks), workers=1)
    assert sc.wait(WAIT_S)
    st = sc.status()
    assert st["measured"] == 1 and st["failed"] == 0 and st["last_error"] is None
    assert store.count_measurements() == 1
    assert scanner.failed_track_ids(tracks) == set() and scanner.scan_jobs(tracks) == []


# ── routes ───────────────────────────────────────────────────────────────────


class _FakeDb:
    def __init__(self, tracks: list[dict[str, Any]]) -> None:
        self.tracks = {t["ID"]: t for t in tracks}


@pytest.fixture
def quality_api(
    qstore: Path, library_files: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> FastAPI:
    monkeypatch.setattr(routes, "db", _FakeDb(library_files))
    monkeypatch.setattr(routes, "_rekordbox_running", lambda: False)
    monkeypatch.setattr(scanner, "measure_file", lambda p, listing, s=None: _fake_record(p))
    monkeypatch.setattr(scanner, "scanner", scanner.QualityScanner())
    routes._invalidate_report()
    api = FastAPI()
    api.include_router(routes.router)
    api.dependency_overrides[require_session] = lambda: None
    return api


def _client(api: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url="http://t")


def test_routes_scan_report_override_plan(quality_api: FastAPI) -> None:
    async def run() -> None:
        async with _client(quality_api) as c:
            r = await c.get("/api/quality/report")
            assert r.status_code == 200
            body = r.json()
            assert body["summary"]["files"] == 6 and body["summary"]["measured"] == 0

            r = await c.post("/api/quality/scan", json={"track_ids": ["0", "1", "2"]})
            assert r.status_code == 200, r.text
            assert scanner.scanner.wait(WAIT_S)
            r = await c.get("/api/quality/status")
            assert r.json()["state"] == "finished" and r.json()["measured"] == 3

            r = await c.get("/api/quality/report", params={"measured": True})
            assert r.json()["total"] == 3

            r = await c.post("/api/quality/track/1/override", json={"tier": "D", "note": "ear"})
            assert r.status_code == 200
            assert r.json()["tier"] == "D" and "override" in r.json()["flags"]
            r = await c.get("/api/quality/report", params={"flag": "override"})
            assert [x["id"] for x in r.json()["rows"]] == ["1"]
            r = await c.get("/api/quality/plan")
            assert [x["id"] for x in r.json()["rows"]] == ["1"]
            assert r.json()["rows"][0]["action"] == tiers.ACTION_UPGRADE

            r = await c.post("/api/quality/track/1/override", json={"tier": None})
            assert "override" not in r.json()["flags"]
            r = await c.post("/api/quality/track/99/override", json={"tier": "A"})
            assert r.status_code == 422  # a stream has no tier
            r = await c.get("/api/quality/report", params={"flag": "nope"})
            assert r.status_code == 422

    asyncio.run(run())


def test_override_outlives_a_tag_write(
    quality_api: FastAPI, library_files: list[dict[str, Any]]
) -> None:
    """An override still applies after a tag write changed the file (user rule 2026-10-24).

    Tag writes are on by default and change the file's (size, mtime_ns); the override
    used to stop applying, silently. Now it applies and is marked stale.
    """

    async def run() -> None:
        async with _client(quality_api) as c:
            r = await c.post("/api/quality/track/1/override", json={"tier": "D", "note": "ear"})
            assert r.json()["override"]["stale"] is False
            f = Path(library_files[1]["path"])
            st = f.stat()
            os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
            scanner.clear_caches()
            routes._invalidate_report()

            body = (await c.get("/api/quality/track/1")).json()
            assert body["tier"] == "D" and "override" in body["flags"]
            assert body["override"] == {"tier": "D", "note": "ear", "auto_tier": "B", "stale": True}
            r = await c.get("/api/quality/report", params={"flag": "override"})
            assert [x["id"] for x in r.json()["rows"]] == ["1"]

            r = await c.post("/api/quality/track/1/override", json={"tier": "D", "note": "ear"})
            assert r.json()["override"]["stale"] is False  # set again: this version

    asyncio.run(run())


def test_a_renamed_file_keeps_its_measurement_and_override(
    quality_api: FastAPI, library_files: list[dict[str, Any]]
) -> None:
    """Smart Rename changes a track's path, not its file (review PR #139).

    Keyed by the path alone, the renamed track lost its measurement (measured again,
    old row left behind; a whole-library rename = the whole ~35 min scan) and the
    user's override, silently.
    """

    async def run() -> None:
        async with _client(quality_api) as c:
            assert (await c.post("/api/quality/scan", json={"track_ids": ["1"]})).status_code == 200
            assert scanner.scanner.wait(WAIT_S)
            r = await c.post("/api/quality/track/1/override", json={"tier": "C", "note": "ear"})
            assert r.json()["tier"] == "C"
            old = _rename(library_files[1], "Artist - Title.mp3")
            routes._invalidate_report()

            body = (await c.get("/api/quality/track/1")).json()
            assert body["measured"] and body["tier"] == "C" and "override" in body["flags"]
            assert body["override"]["stale"] is False
            key = store.path_key(library_files[1]["path"])
            assert set(store.all_measurements()) == set(store.all_overrides()) == {key}
            assert store.path_key(old) != key
            r = await c.get("/api/quality/report", params={"flag": "override"})
            assert [x["id"] for x in r.json()["rows"]] == ["1"]
            assert "1" not in {j.track_id for j in scanner.scan_jobs(library_files)}

            _rename(library_files[1], "Artist - Title (2).mp3")  # cleared before any report
            r = await c.post("/api/quality/track/1/override", json={"tier": None})
            assert "override" not in r.json()["flags"] and r.json()["measured"]
            assert store.all_overrides() == {}  # not left behind at the old path

    asyncio.run(run())


def test_report_pages_past_page_max(qstore: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The whole report pages through by offset; one page is capped at PAGE_MAX.

    Review PR #139: 'Show more' grew `limit` past PAGE_MAX (422 from 2100 rows on).
    The view pages by offset with QUALITY_PAGE_MAX, which must stay PAGE_MAX.
    """
    n = routes.PAGE_MAX + 500
    tracks = [
        {"ID": str(i), "Title": f"T{i}", "path": f"/nowhere/t{i}.mp3", "Bitrate": 320}
        for i in range(n)
    ]
    monkeypatch.setattr(routes, "db", _FakeDb(tracks))
    monkeypatch.setattr(routes, "_rekordbox_running", lambda: False)
    routes._invalidate_report()
    api = FastAPI()
    api.include_router(routes.router)

    async def run() -> list[str]:
        async with _client(api) as c:
            r = await c.get("/api/quality/report", params={"limit": routes.PAGE_MAX + 1})
            assert r.status_code == 422
            ids: list[str] = []
            while True:
                params = {"offset": len(ids), "limit": routes.PAGE_MAX}
                body = (await c.get("/api/quality/report", params=params)).json()
                ids += [x["id"] for x in body["rows"]]
                if not body["rows"] or len(ids) >= body["total"]:
                    return ids

    ids = asyncio.run(run())
    assert len(ids) == len(set(ids)) == n

    constants = Path(__file__).parents[1] / "frontend" / "src" / "config" / "constants.js"
    m = re.search(r"QUALITY_PAGE_MAX = ([\d_]+);", constants.read_text(encoding="utf-8"))
    assert m and int(m.group(1).replace("_", "")) == routes.PAGE_MAX


def test_mutations_need_a_session(quality_api: FastAPI) -> None:
    quality_api.dependency_overrides.clear()

    async def run() -> None:
        async with _client(quality_api) as c:
            assert (await c.post("/api/quality/scan", json={})).status_code == 401
            assert (await c.post("/api/quality/stop")).status_code == 401
            r = await c.post("/api/quality/track/1/override", json={"tier": "A"})
            assert r.status_code == 401

    asyncio.run(run())


# ── ffmpeg-backed (skipped without ffmpeg) ───────────────────────────────────

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not on PATH")


@needs_ffmpeg
def test_decode_profile_through_ffmpeg(tmp_path: Path) -> None:
    sf = pytest.importorskip("soundfile")
    wav = tmp_path / "lp.wav"
    sf.write(str(wav), _lowpass(_noise(8.0), 16000).astype(np.float32), SR, subtype="PCM_16")
    info = probe.ffprobe(str(wav))
    assert info.codec == "pcm_s16le" and info.sample_rate == SR
    d = probe.decode_profile(str(wav), info.sample_rate, info.channels or 2)
    assert abs(d.decoded_s - 8.0) < 0.1 and not d.stopped
    a = spectrum.analyse_profile(d.profile, d.sample_rate)
    assert a.hard_edge and tiers.spectral_rating(a, SR).tier == "D"


@needs_ffmpeg
def test_spectrogram_png(tmp_path: Path) -> None:
    sf = pytest.importorskip("soundfile")
    from app.quality_audit import spectrogram

    wav = tmp_path / "s.wav"
    sf.write(str(wav), _noise(5.0).astype(np.float32), SR, subtype="PCM_16")
    png = spectrogram.spectrogram_png(str(wav), title="t")
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    with pytest.raises(spectrogram.SpectrogramError):
        spectrogram.spectrogram_png(str(tmp_path / "missing.wav"))


def test_spectrogram_labels_do_not_overlap() -> None:
    """Cutoff 21.1 kHz sits 12 px above the 20.5 kHz line (PC check 2026-12-02)."""
    from app.quality_audit import spectrogram

    h = spectrogram.LABEL_H
    a_label, cutoff_label, far = 100 - 6, 88 + 4, 300
    ys = spectrogram.layout_labels([a_label, cutoff_label, far])
    assert ys[2] == far  # untouched when free
    assert abs(ys[0] - ys[1]) >= h
    assert min(ys[0], ys[1]) == cutoff_label  # the upper label keeps its place
    squeezed = spectrogram.layout_labels([50, 52, 54, 56])  # hi-res: tier lines 2 px apart
    assert all(b - a >= h for a, b in itertools.pairwise(squeezed))
