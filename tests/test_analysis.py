"""
Regression tests for the analysis pipeline.

Synthetic-track-based: deterministic, no external audio dependencies.
Run with: pytest tests/ -xvs
"""

from __future__ import annotations

import importlib.util
import os
import struct
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Tuple

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np

# E2E pipeline tests need librosa (and friends). CI Linux runners don't
# install the heavy audio stack, so the e2e/kwarg tests skip there. The
# helper / pure-numpy tests in this file still run.
_requires_librosa = pytest.mark.skipif(
    importlib.util.find_spec("librosa") is None,
    reason="librosa not installed on this platform",
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _synth_track(
    bpm: float = 130.0,
    duration_s: float = 12.0,
    sr: int = 44100,
    stereo: bool = False,
) -> tuple[np.ndarray, int]:
    """Generate a synthetic 4/4 track with kick/snare/hihat for tests."""
    n = int(sr * duration_s)
    y = np.zeros(n, dtype=np.float32)
    bp = 60.0 / bpm

    def kick(length: float = 0.12) -> np.ndarray:
        m = int(length * sr)
        env = np.exp(-np.linspace(0, 8, m))
        return (np.sin(2 * np.pi * 60 * np.arange(m) / sr) * env * 0.6).astype(np.float32)

    def snare(length: float = 0.08) -> np.ndarray:
        m = int(length * sr)
        env = np.exp(-np.linspace(0, 12, m))
        return np.random.randn(m).astype(np.float32) * env * 0.3

    i = 0
    t = 0.5
    while t < duration_s - 0.5:
        s = int(t * sr)
        if i % 4 in (0, 2):
            samp = kick()
            y[s : s + len(samp)] += samp[: max(0, n - s)]
        else:
            samp = snare()
            y[s : s + len(samp)] += samp[: max(0, n - s)]
        t += bp
        i += 1

    if stereo:
        # Slight L/R difference
        L = y * 0.95
        R = y * 1.05
        return np.stack([L, R]), sr
    return y, sr


def _write_wav(y: np.ndarray, sr: int, suffix: str = ".wav") -> str:
    import soundfile as sf

    fd, path = tempfile.mkstemp(suffix=suffix)
    os.close(fd)
    if y.ndim == 2 and y.shape[0] == 2:
        y = y.T  # soundfile expects (n, channels)
    sf.write(path, y, sr)
    return path


@pytest.fixture(autouse=True)
def isolated_cache(monkeypatch, tmp_path):
    """Each test gets its own cache dir."""
    from app import analysis_cache

    cache = analysis_cache.AnalysisCache(str(tmp_path / "cache"))
    monkeypatch.setattr(analysis_cache, "_default_cache", cache)
    yield


@pytest.fixture(autouse=True)
def reset_settings():
    """Restore default settings after each test (env vars may have been set)."""
    yield
    # Re-read env (monkeypatch already removed test-only env vars)
    from app import analysis_settings

    analysis_settings.reload_settings()


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


def test_settings_defaults():
    from app.analysis_settings import get_settings

    s = get_settings()
    assert s.bpm_detect_min == 60.0
    assert s.bpm_output_max == 215.0
    assert s.bpm_detect_max == 220.0
    assert s.color_gamma == 0.65
    assert s.cue_max_hot == 8


def test_settings_env_override(monkeypatch):
    monkeypatch.setenv("RB_ANALYSIS_BPM_OUTPUT_MAX", "175")
    from app.analysis_settings import reload_settings

    s = reload_settings()
    assert s.bpm_output_max == 175.0


# ---------------------------------------------------------------------------
# Format-aware encoder delay
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "ext,expected",
    [
        ("foo.flac", 0.0),
        ("foo.wav", 0.0),
        ("foo.aiff", 0.0),
        ("foo.ogg", 0.0),
        ("foo.opus", 0.0),
        # MP3 lead-in comes from the frame header; no readable file -> 0.
        ("foo.mp3", 0.0),
        # MP4 container: the decoder drops the priming samples itself.
        ("foo.m4a", 0.0),
        ("foo.mp4", 0.0),
        ("foo.aac", 0.0479),
    ],
)
def test_encoder_delay_per_format(ext, expected):
    from app.analysis_engine import get_encoder_delay

    assert get_encoder_delay(ext) == expected


# ---------------------------------------------------------------------------
# Octave correction
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "input_bpm,expected",
    [
        (30.0, 120.0),  # 30 → 60 → 120
        (60.0, 120.0),  # 60 → 120
        (65.0, 130.0),  # half-time of 130
        (80.0, 80.0),  # already in range
        (130.0, 130.0),
        (180.0, 180.0),
        (200.0, 200.0),  # fast DnB preserved (was folded to 100 @ old max 180)
        (210.0, 210.0),  # near upper bound preserved
        (215.0, 215.0),  # exactly output max
        (216.0, 108.0),  # just over output max → halved
        (440.0, 110.0),  # 440 → 220 → 110 (two halvings)
    ],
)
def test_octave_correct(input_bpm, expected):
    from app.analysis_engine import _octave_correct

    assert _octave_correct(input_bpm) == expected


def test_octave_window_constrains_to_coarse_octave():
    """The madmom octave-prior: window centred on coarse, clamped to range."""
    from app.analysis_engine import _octave_window

    # fast track: coarse 196 → window excludes the half (98) so the DBN can't pick it
    lo, hi = _octave_window(196.0, 60, 220)
    assert lo == 140 and hi == 220  # 196/1.4=140, 196*1.4=274→clamp 220
    assert not (lo <= 98 <= hi)
    # slow track: coarse 79 → window excludes the double (158)
    lo, hi = _octave_window(79.0, 60, 220)
    assert lo == 60 and hi == 111  # 79/1.4=56→clamp 60, round(79*1.4)=111
    assert not (lo <= 158 <= hi)


def test_octave_window_fallbacks():
    """Unusable coarse / too-narrow span → full detection range, never a bad window."""
    from app.analysis_engine import _octave_window

    assert _octave_window(0.0, 60, 220) == (60, 220)  # coarse unusable
    assert _octave_window(-5.0, 60, 220) == (60, 220)  # negative
    # a window narrower than min_span collapses back to the full range
    assert _octave_window(100.0, 60, 220, min_span=200) == (60, 220)
    # a valid mid window stays put
    assert _octave_window(128.0, 60, 220) == (91, 179)


def test_essentia_flat_to_sharp_maps_to_valid_keys():
    """essentia spells black keys as flats; normalised sharps must hit our maps."""
    from app.analysis_engine import _CAMELOT_MAP, _FLAT_TO_SHARP, _REKORDBOX_KEY_ID

    assert _FLAT_TO_SHARP == {"Db": "C#", "Eb": "D#", "Gb": "F#", "Ab": "G#", "Bb": "A#"}
    for sharp in _FLAT_TO_SHARP.values():
        for scale in ("major", "minor"):
            full = f"{sharp} {scale}"
            assert _CAMELOT_MAP.get(full), f"no Camelot for {full}"
            assert _REKORDBOX_KEY_ID.get(full), f"no key_id for {full}"


def test_madmom_compat_shims_idempotent():
    """Shim restores pre-3.10 collections ABCs + NumPy aliases madmom needs."""
    import collections

    from app.analysis_engine import _apply_madmom_compat_shims

    _apply_madmom_compat_shims()
    _apply_madmom_compat_shims()  # idempotent — second call must not raise
    assert hasattr(collections, "MutableSequence")
    assert collections.MutableSequence is collections.abc.MutableSequence


# ---------------------------------------------------------------------------
# Stereo features
# ---------------------------------------------------------------------------


def test_stereo_features_mono():
    from app.analysis_engine import compute_stereo_features

    y_mono = np.random.randn(44100).astype(np.float32)
    assert compute_stereo_features(y_mono, 44100) is None


def test_stereo_features_identical():
    from app.analysis_engine import compute_stereo_features

    chan = np.random.randn(44100).astype(np.float32)
    y = np.stack([chan, chan])
    f = compute_stereo_features(y, 44100)
    assert f is not None
    assert f["width"] < 0.01
    assert f["is_mono"] is True
    assert f["phase_correlation"] == pytest.approx(1.0, abs=0.01)


def test_stereo_features_distinct():
    from app.analysis_engine import compute_stereo_features

    L = np.sin(2 * np.pi * 100 * np.arange(44100) / 44100).astype(np.float32)
    R = np.sin(2 * np.pi * 200 * np.arange(44100) / 44100).astype(np.float32)
    y = np.stack([L, R])
    f = compute_stereo_features(y, 44100)
    assert f["width"] > 0.5
    assert not f["is_mono"]


# ---------------------------------------------------------------------------
# Replay gain
# ---------------------------------------------------------------------------


def test_replay_gain_silent():
    from app.analysis_engine import calculate_replay_gain

    assert calculate_replay_gain(-100.0) == 0.0
    assert calculate_replay_gain(None) == 0.0


def test_replay_gain_loud():
    from app.analysis_engine import calculate_replay_gain

    # Track at -10 LUFS, target -18 → gain -8 dB
    assert calculate_replay_gain(-10.0) == -8.0


def test_replay_gain_quiet():
    from app.analysis_engine import calculate_replay_gain

    assert calculate_replay_gain(-26.0) == 8.0


# ---------------------------------------------------------------------------
# Hot cues
# ---------------------------------------------------------------------------


def test_hot_cues_max_8():
    from app.analysis_engine import generate_hot_cues

    phrases = [
        {
            "label": "Drop",
            "start_ms": i * 4000,
            "end_ms": (i + 1) * 4000,
            "energy": 0.9,
            "mood": "high",
            "id": 5,
        }
        for i in range(20)
    ]
    beats = [{"beat_number": (j % 4) + 1, "tempo": 12800, "time_ms": j * 500} for j in range(200)]
    cues = generate_hot_cues(phrases, beats, 80.0)
    assert len(cues) <= 8
    assert cues[0]["name"] == "Start"


def test_hot_cues_color_assignment():
    from app.analysis_engine import generate_hot_cues

    phrases = [
        {"label": "Intro", "start_ms": 0, "end_ms": 8000, "energy": 0.2, "mood": "low", "id": 1},
        {
            "label": "Drop",
            "start_ms": 8000,
            "end_ms": 16000,
            "energy": 0.9,
            "mood": "high",
            "id": 5,
        },
    ]
    beats = [{"beat_number": (j % 4) + 1, "tempo": 12800, "time_ms": j * 500} for j in range(40)]
    cues = generate_hot_cues(phrases, beats, 16.0)
    drop_cue = next((c for c in cues if c["name"] == "Drop"), None)
    assert drop_cue is not None
    assert drop_cue["color_id"] == 2  # red


# ---------------------------------------------------------------------------
# Fixed-interval beatmatch grid (memory_cue_grid)
# ---------------------------------------------------------------------------


def _grid_beats(n: int = 256, beat_ms: int = 500, downbeat: int = 0):
    """n beats at constant spacing; beat_number cycles 1..4 from `downbeat`."""
    return [
        {"beat_number": ((j - downbeat) % 4) + 1, "tempo": 12000, "time_ms": j * beat_ms}
        for j in range(n)
    ]


def test_grid_cues_spacing_16_bars():
    from app.analysis_engine import generate_grid_memory_cues

    beats = _grid_beats(n=260, beat_ms=500)  # 64 beats = 16 bars = 32000 ms
    cues = generate_grid_memory_cues(beats, bars=16, max_cues=99)
    assert [c["time_ms"] for c in cues] == [0, 32000, 64000, 96000, 128000]
    assert all(c["type"] == "memory_cue" for c in cues)
    assert [c["name"] for c in cues] == ["P1", "P2", "P3", "P4", "P5"]


def test_grid_cues_custom_bars():
    from app.analysis_engine import generate_grid_memory_cues

    beats = _grid_beats(n=128, beat_ms=500)
    cues = generate_grid_memory_cues(beats, bars=8, max_cues=99)  # 8 bars = 16000 ms
    assert [c["time_ms"] for c in cues] == [0, 16000, 32000, 48000]


def test_grid_cues_anchors_to_downbeat():
    from app.analysis_engine import generate_grid_memory_cues

    # First downbeat (beat_number == 1) is at index 3 → 1500 ms
    beats = _grid_beats(n=200, beat_ms=500, downbeat=3)
    cues = generate_grid_memory_cues(beats, bars=16, max_cues=99)
    assert cues[0]["time_ms"] == 1500
    assert cues[1]["time_ms"] == 1500 + 32000


def test_grid_cues_respects_max_cap():
    from app.analysis_engine import generate_grid_memory_cues

    beats = _grid_beats(n=2000, beat_ms=500)
    cues = generate_grid_memory_cues(beats, bars=16, max_cues=4)
    assert len(cues) == 4


def test_grid_cues_empty_beats():
    from app.analysis_engine import generate_grid_memory_cues

    assert generate_grid_memory_cues([], bars=16) == []


def test_grid_cues_invalid_bars():
    from app.analysis_engine import generate_grid_memory_cues

    beats = _grid_beats(n=64)
    assert generate_grid_memory_cues(beats, bars=0) == []


def test_grid_setting_default_off():
    from app.analysis_settings import get_settings

    s = get_settings()
    assert s.memory_cue_grid is False
    assert s.memory_cue_grid_bars == 16


def test_grid_setting_env_override(monkeypatch):
    monkeypatch.setenv("RB_ANALYSIS_MEMORY_CUE_GRID", "1")
    monkeypatch.setenv("RB_ANALYSIS_MEMORY_CUE_GRID_BARS", "8")
    from app.analysis_settings import reload_settings

    s = reload_settings()
    assert s.memory_cue_grid is True
    assert s.memory_cue_grid_bars == 8


@_requires_librosa
def test_e2e_memory_cue_grid_kwarg():
    """memory_cue_grid=True yields an evenly spaced grid in run_full_analysis."""
    from app.analysis_engine import run_full_analysis

    # 90 s @ 128 BPM → 16-bar grid (~30 s) yields >= 2 evenly spaced cues.
    y, sr = _synth_track(bpm=128.0, duration_s=90.0)
    path = _write_wav(y, sr)
    try:
        grid = run_full_analysis(path, use_cache=False, memory_cue_grid=True)
        phrase = run_full_analysis(path, use_cache=False, memory_cue_grid=False)
        assert grid["status"] == "ok"
        gms = [c["time_ms"] for c in grid["memory_cues"]]
        assert len(gms) >= 2
        # Even spacing: gaps within 1 bar (~1875 ms @128bpm) of each other
        gaps = [gms[i + 1] - gms[i] for i in range(len(gms) - 1)]
        assert max(gaps) - min(gaps) < 2000
        # Distinct from the phrase-boundary mode
        assert gms != [c["time_ms"] for c in phrase["memory_cues"]]
    finally:
        os.unlink(path)


# ---------------------------------------------------------------------------
# ANLZ binary structure
# ---------------------------------------------------------------------------


def test_pcpt_entry_size():
    from app.anlz_writer import _build_pcpt_entry

    cue = {
        "type": "hot_cue",
        "number": 0,
        "time_ms": 1000,
        "color_id": 1,
        "color_rgb": (0, 0, 0),
        "loop_len_ms": 0,
    }
    entry = _build_pcpt_entry(cue)
    assert len(entry) == 56
    assert entry[:4] == b"PCPT"


def test_pcpt_entry_const_fields():
    """Cue entry carries the two consts the Rekordbox format mandates.

    crate-digger cue_entry: u1 const = 0x10000 (after status), u2 const = 1000
    (after type+pad). We previously wrote 0x100000 and zero — which strict
    parsers (pyrekordbox) reject and which diverge from real Rekordbox files.
    """
    from app.anlz_writer import _build_pcpt_entry

    entry = _build_pcpt_entry({"type": "hot_cue", "number": 0, "time_ms": 1000, "loop_len_ms": 0})
    # layout: PCPT(4) lh(4) lt(4) hot_cue(4) status(4) u1(4) ...
    u1 = struct.unpack(">I", entry[20:24])[0]
    assert u1 == 0x10000, f"u1 const must be 0x10000, got {u1:#x}"
    # ... order_first(2) order_last(2) type(1) pad(1) u2(2)
    u2 = struct.unpack(">H", entry[30:32])[0]
    assert u2 == 1000, f"u2 const must be 1000, got {u2}"


def test_pssi_beat_anchoring():
    from app.anlz_writer import _build_pssi

    phrases = [
        {"label": "Intro", "start_ms": 0, "end_ms": 8000, "id": 1},
        {"label": "Drop", "start_ms": 8000, "end_ms": 16000, "id": 5},
    ]
    bpm = 120.0  # 8000ms = 16 beats
    pssi = _build_pssi(phrases, bpm, 16000)
    assert pssi[:4] == b"PSSI"
    # Decode 1st entry start_beat (offset 32 = end of header, then +2)
    start_beat = struct.unpack(">H", pssi[32 + 2 : 32 + 4])[0]
    assert start_beat == 0
    # 2nd entry should have start_beat=16
    sb2 = struct.unpack(">H", pssi[32 + 24 + 2 : 32 + 24 + 4])[0]
    assert sb2 == 16


def _pssi_entry_id(pssi: bytes, i: int) -> int:
    """Decode phrase_id of entry i (header=32, entry=24, phrase_id at +4)."""
    off = 32 + i * 24 + 4
    return struct.unpack(">H", pssi[off : off + 2])[0]


def _pssi_mood(pssi: bytes) -> int:
    """Decode the mood field (header: 4sIII=16B, entry_count@16, mood@18)."""
    return struct.unpack(">H", pssi[18:20])[0]


def test_pssi_phrase_id_high_mood_bank():
    from app.anlz_writer import _build_pssi

    # All-high mood → bank 1: Chorus=5, Outro=6, Drop=5, Up=2, Intro=1
    phrases = [
        {"label": "Intro", "start_ms": 0, "end_ms": 4000, "mood": "high"},
        {"label": "Up", "start_ms": 4000, "end_ms": 8000, "mood": "high"},
        {"label": "Drop", "start_ms": 8000, "end_ms": 12000, "mood": "high"},
        {"label": "Chorus", "start_ms": 12000, "end_ms": 16000, "mood": "high"},
        {"label": "Outro", "start_ms": 16000, "end_ms": 20000, "mood": "high"},
    ]
    pssi = _build_pssi(phrases, 120.0, 20000)
    assert _pssi_mood(pssi) == 1
    assert [_pssi_entry_id(pssi, i) for i in range(5)] == [1, 2, 5, 5, 6]


def test_pssi_phrase_id_mid_mood_bank():
    from app.anlz_writer import _build_pssi

    # All-mid mood → bank 2: Verse=2, Bridge=8, Chorus=9, Outro=10
    phrases = [
        {"label": "Intro", "start_ms": 0, "end_ms": 4000, "mood": "mid"},
        {"label": "Verse", "start_ms": 4000, "end_ms": 8000, "mood": "mid"},
        {"label": "Bridge", "start_ms": 8000, "end_ms": 12000, "mood": "mid"},
        {"label": "Chorus", "start_ms": 12000, "end_ms": 16000, "mood": "mid"},
        {"label": "Outro", "start_ms": 16000, "end_ms": 20000, "mood": "mid"},
    ]
    pssi = _build_pssi(phrases, 120.0, 20000)
    assert _pssi_mood(pssi) == 2
    assert [_pssi_entry_id(pssi, i) for i in range(5)] == [1, 2, 8, 9, 10]


def test_pssi_phrase_id_helper_defaults_to_intro():
    from app.anlz_writer import _pssi_phrase_id

    # Unknown label → Intro (id 1, valid in every bank)
    assert _pssi_phrase_id("Nonsense", 1) == 1
    assert _pssi_phrase_id("Nonsense", 99) == 1  # unknown bank → mid default


def test_pqt2_compact_format():
    from app.anlz_writer import _build_pqt2

    beats = [{"beat_number": (i % 4) + 1, "tempo": 13000, "time_ms": i * 462} for i in range(140)]
    pqt2 = _build_pqt2(beats, 130.0)
    assert pqt2[:4] == b"PQT2"
    # Should be 56 header + 140 * 2 entries
    assert len(pqt2) == 56 + 140 * 2


# ---------------------------------------------------------------------------
# E2E with synthetic audio
# ---------------------------------------------------------------------------


@_requires_librosa
def test_e2e_full_analysis_synth():
    from app.analysis_engine import run_full_analysis

    y, sr = _synth_track(bpm=130.0, duration_s=10.0)
    path = _write_wav(y, sr)
    try:
        result = run_full_analysis(path)
        assert result["status"] == "ok"
        assert 125 <= result["bpm"] <= 135
        assert result["pass"] == "full"
        assert result["channels"] == 1
        assert result["sample_rate_native"] == 44100
        assert "stereo" in result
        assert "mood" in result
        assert "genre_hint" in result
        assert "replay_gain" in result
        assert result["grid_confidence"] >= 0.0
        assert all("confidence" in b for b in result["beats"])
    finally:
        os.unlink(path)


#: Analysis stages only the full pass runs / both passes run.
_FULL_ONLY_STAGES = (
    "generate_waveform_data",
    "detect_phrases",
    "detect_tempo_changes",
    "generate_pvbr",
    "calculate_lufs",
    "_generate_cues",
)
_SHARED_STAGES = ("detect_beats", "detect_key")


@_requires_librosa
def test_e2e_quick_analysis_does_less_work(monkeypatch: pytest.MonkeyPatch):
    """The quick pass runs beats and key once each and none of the full-only stages."""
    from app import analysis_engine

    calls: Counter[str] = Counter()

    def counted(name: str):
        original = getattr(analysis_engine, name)

        def stage(*args, **kwargs):
            calls[name] += 1
            return original(*args, **kwargs)

        return stage

    for name in (*_FULL_ONLY_STAGES, *_SHARED_STAGES):
        monkeypatch.setattr(analysis_engine, name, counted(name))

    y, sr = _synth_track(bpm=130.0, duration_s=10.0)
    path = _write_wav(y, sr)
    try:
        quick = analysis_engine.run_quick_analysis(path)
        assert quick["status"] == "ok"
        assert quick["pass"] == "quick"
        assert "waveform" not in quick
        assert "mood" not in quick
        assert calls == dict.fromkeys(_SHARED_STAGES, 1)

        # The full pass goes through every counted stage, so the zeros above mean something.
        calls.clear()
        assert analysis_engine.run_full_analysis(path, use_cache=False)["status"] == "ok"
        assert set(calls) == {*_FULL_ONLY_STAGES, *_SHARED_STAGES}
    finally:
        os.unlink(path)


@_requires_librosa
def test_e2e_cache_hit():
    from app.analysis_engine import run_full_analysis

    y, sr = _synth_track(bpm=130.0, duration_s=8.0)
    path = _write_wav(y, sr)
    try:
        r1 = run_full_analysis(path)
        assert not r1["cache_hit"]
        r2 = run_full_analysis(path)
        assert r2["cache_hit"]
        assert r1["bpm"] == r2["bpm"]
    finally:
        os.unlink(path)


def test_cue_toggles_via_kwargs():
    """Per-call override disables hot cues + memory cues."""
    from app.analysis_engine import run_full_analysis

    y, sr = _synth_track(bpm=130.0, duration_s=8.0)
    path = _write_wav(y, sr)
    try:
        result = run_full_analysis(path, auto_hot_cues=False, auto_memory_cues=False)
        assert result["hot_cues"] == []
        assert result["memory_cues"] == []
    finally:
        os.unlink(path)


def test_cue_toggles_via_settings(monkeypatch):
    """Setting RB_ANALYSIS_AUTO_HOT_CUES=0 disables hot cues globally."""
    monkeypatch.setenv("RB_ANALYSIS_AUTO_HOT_CUES", "0")
    from app import analysis_settings

    s = analysis_settings.reload_settings()
    assert s.auto_hot_cues is False

    from app.analysis_engine import run_full_analysis

    y, sr = _synth_track(bpm=130.0, duration_s=8.0)
    path = _write_wav(y, sr)
    try:
        result = run_full_analysis(path)  # no kwarg -- settings should win
        assert result["hot_cues"] == []
        # memory cues stay enabled (different setting)
        assert isinstance(result["memory_cues"], list)
    finally:
        os.unlink(path)


@_requires_librosa
def test_cue_toggles_kwarg_overrides_settings(monkeypatch):
    """Per-call kwarg overrides the global setting."""
    monkeypatch.setenv("RB_ANALYSIS_AUTO_HOT_CUES", "0")  # disable globally
    from app import analysis_settings

    analysis_settings.reload_settings()

    from app.analysis_engine import run_full_analysis

    y, sr = _synth_track(bpm=130.0, duration_s=8.0)
    path = _write_wav(y, sr)
    try:
        # Override: enable hot cues for this call
        result = run_full_analysis(path, auto_hot_cues=True)
        assert len(result["hot_cues"]) > 0
    finally:
        os.unlink(path)


def test_e2e_anlz_write_roundtrip():
    from app.analysis_engine import run_full_analysis
    from app.anlz_writer import write_anlz_files

    y, sr = _synth_track(bpm=130.0, duration_s=8.0)
    path = _write_wav(y, sr)
    out_dir = tempfile.mkdtemp()
    try:
        result = run_full_analysis(path)
        paths = write_anlz_files(out_dir, path, result)
        assert "dat" in paths
        assert "ext" in paths
        assert os.path.getsize(paths["dat"]) > 0
        assert os.path.getsize(paths["ext"]) > 0

        with open(paths["dat"], "rb") as f:
            magic = f.read(4)
        assert magic == b"PMAI"
    finally:
        os.unlink(path)
        import shutil

        shutil.rmtree(out_dir)
