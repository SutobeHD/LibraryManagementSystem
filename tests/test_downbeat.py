"""Beat 1 of our own grid: the vote, the phrase windows and the cues that follow it."""

from __future__ import annotations

from itertools import pairwise

import numpy as np
import pytest

pytest.importorskip("librosa")

from app import analysis_engine as ae

SR = 44100
BEAT_S = 0.5  # 120 BPM


@pytest.fixture(autouse=True)
def _libs():
    assert ae._ensure_libs()


def _track(n_beats: int, one: int, *, lead_in_s: float = 0.0) -> np.ndarray:
    """A click on every beat; chord and bass change on beat ``one`` and every 4 beats after it."""
    chords = ((220.0, 277.2, 329.6), (174.6, 220.0, 261.6), (196.0, 246.9, 293.7))
    n = int(BEAT_S * SR)
    t = np.arange(n) / SR
    click = np.exp(-t * 60.0) * np.sin(2 * np.pi * 1000.0 * t)
    out = [np.zeros(int(lead_in_s * SR))]
    for i in range(n_beats):
        bar, pos = divmod(i - one, 4)
        beat = 0.3 * click + sum(0.08 * np.sin(2 * np.pi * f * t) for f in chords[bar % 3])
        if pos == 0:
            beat = beat + 0.6 * np.exp(-t * 8.0) * np.sin(2 * np.pi * 50.0 * t)
        out.append(beat)
    return np.concatenate(out).astype(np.float32)


def _times(n_beats: int, first_s: float = 0.0) -> np.ndarray:
    return first_s + np.arange(n_beats) * BEAT_S


def _beats(n: int, one: int, first_ms: int = 0) -> list[dict]:
    return [
        {"beat_number": (i - one) % 4 + 1, "tempo": 12000, "time_ms": first_ms + i * 500}
        for i in range(n)
    ]


# --- the vote --------------------------------------------------------------


@pytest.mark.parametrize("one", [0, 1, 2, 3])
def test_vote_finds_the_beat_where_chord_and_bass_change(one):
    assert ae._detect_downbeat(_track(64, one), SR, _times(64)) == one


def test_vote_uses_the_whole_track_not_the_first_16_beats():
    # 16 beats with the bass on another beat, then 80 beats of the real bar.
    y = np.concatenate([_track(16, 1), _track(80, 3)])
    assert ae._detect_downbeat(y, SR, _times(96)) == 3


def test_vote_follows_an_uneven_grid():
    # A tracked grid: tempo drifts, so no single period describes it.
    rng = np.random.default_rng(3)
    times = _times(64) + rng.uniform(-0.02, 0.02, 64).clip(0.0 - _times(64))
    assert ae._detect_downbeat(_track(64, 2), SR, times) == 2


def test_vote_takes_the_encoder_delay_off_the_beat_times():
    delay = BEAT_S  # a whole beat, so a missing correction moves the result by one
    y = _track(64, 2)
    assert ae._detect_downbeat(y, SR, _times(64) + delay, encoder_delay=delay) == 2


@pytest.mark.parametrize("n", [0, 1, 7])
def test_too_few_beats_give_zero(n):
    assert ae._detect_downbeat(_track(16, 2), SR, _times(n)) == 0


def test_eight_beats_are_enough_and_silence_does_not_fail():
    assert ae._detect_downbeat(_track(8, 2), SR, _times(8)) in range(4)
    assert ae._detect_downbeat(np.zeros(SR * 8, dtype=np.float32), SR, _times(16)) == 0


def test_beats_past_the_end_of_the_audio_do_not_fail():
    assert ae._detect_downbeat(_track(16, 0), SR, _times(40)) in range(4)


def test_a_position_without_beats_gets_no_share():
    shares = ae._phase_shares(np.array([1.0, 2.0]))
    assert shares.tolist() == pytest.approx([1 / 3, 2 / 3, 0.0, 0.0])
    assert ae._phase_shares(np.zeros(9)).tolist() == [0.0] * 4
    assert ae._phase_shares(np.array([])).tolist() == [0.0] * 4


def test_without_a_clue_the_bar_starts_with_the_first_sound():
    # Even tone, so neither vote says anything. The grid starts 3 beats after the
    # first sound: beat 1 lies one beat after the first grid beat.
    y = (0.3 * np.sin(2 * np.pi * 440.0 * np.arange(SR * 40) / SR)).astype(np.float32)
    first = 3 * BEAT_S
    assert ae._detect_downbeat(y, SR, _times(60, first), first_signal_t=0.0) == 1


def test_librosa_fallback_numbers_the_beats_by_the_vote(monkeypatch):
    monkeypatch.setattr(ae, "_MADMOM_AVAILABLE", False)
    seen: dict = {}

    def vote(y, sr, times, *rest):
        seen["n"] = len(times)
        return 2

    monkeypatch.setattr(ae, "_detect_downbeat", vote)
    beats = ae.detect_beats(_track(64, 2), SR)["beats"]
    assert seen["n"] == len(beats)
    assert [b["beat_number"] for b in beats[:6]] == [3, 4, 1, 2, 3, 4]


# --- phrases ---------------------------------------------------------------


def test_phrases_without_start_are_unchanged():
    y = _track(130, 0)
    dur = len(y) / SR
    base = ae.detect_phrases(y, SR, 120.0, dur)
    assert base == ae.detect_phrases(y, SR, 120.0, dur, 0.0)
    assert [p["start_ms"] % 16000 for p in base] == [0] * len(base)


def test_phrase_windows_start_on_the_first_beat_1():
    y = _track(200, 2, lead_in_s=1.3)
    phrases = ae.detect_phrases(y, SR, 120.0, len(y) / SR, 2.3)
    assert phrases[0]["start_ms"] == 0
    assert phrases[0]["start_time"] == 0.0
    assert len(phrases) > 1
    for prev, p in pairwise(phrases):
        assert p["start_ms"] == prev["end_ms"]
        assert (p["start_ms"] - 2300) % 16000 in (0, 15999)  # ms are cut, not rounded
    assert phrases[-1]["end_ms"] <= len(y) / SR * 1000


def test_first_downbeat_time():
    assert ae._first_downbeat_s(_beats(16, 2, first_ms=300)) == pytest.approx(1.3)
    assert ae._first_downbeat_s([{"beat_number": 3, "time_ms": 700}]) == pytest.approx(0.7)
    assert ae._first_downbeat_s([]) == 0.0


# --- cues ------------------------------------------------------------------


def _phrases(*starts_ms: int) -> list[dict]:
    labels = ("Intro", "Drop", "Bridge", "Chorus", "Outro")
    return [
        {"label": lab, "start_ms": s, "energy": 0.5}
        for lab, s in zip(labels, starts_ms, strict=False)
    ]


def test_phrase_cues_land_on_a_beat_1():
    beats = _beats(200, 2, first_ms=300)
    ones = {b["time_ms"] for b in beats if b["beat_number"] == 1}
    phrases = _phrases(0, 16000, 32600, 48900, 65000)

    hot = ae.generate_hot_cues(phrases, beats, 100.0)
    assert hot[0]["time_ms"] == 300  # cue A stays on the first beat
    assert len(hot) == 5
    assert {c["time_ms"] for c in hot[1:]} <= ones

    memory = ae.generate_memory_cues(phrases, beats)
    assert len(memory) == 5
    assert {c["time_ms"] for c in memory} <= ones


def test_cues_fall_back_to_the_nearest_beat_without_a_beat_1():
    beats = [{"time_ms": i * 500, "tempo": 12000} for i in range(100)]
    hot = ae.generate_hot_cues(_phrases(0, 16200, 32600), beats, 50.0)
    assert [c["time_ms"] for c in hot] == [0, 16000, 32500]


def test_hot_cues_without_beats_keep_the_phrase_time():
    hot = ae.generate_hot_cues(_phrases(0, 16200), [], 50.0)
    assert [c["time_ms"] for c in hot] == [0, 16200]


def test_full_analysis_with_a_late_first_beat_puts_phrases_and_cues_on_a_1(tmp_path, monkeypatch):
    sf = pytest.importorskip("soundfile")
    # The bar starts on the third beat, 1.3 s of silence come first.
    y = _track(200, 2, lead_in_s=1.3)
    path = tmp_path / "late.wav"
    sf.write(str(path), y, SR)
    monkeypatch.setattr(ae, "_MADMOM_AVAILABLE", False)
    grid = _times(200, 1.3)

    def beats_at(y, sr, encoder_delay=0.0, first_signal_t=0.0):
        one = ae._detect_downbeat(y, sr, grid, encoder_delay, first_signal_t)
        beats = [
            {"beat_number": (i - one) % 4 + 1, "tempo": 12000, "time_ms": round(t * 1000)}
            for i, t in enumerate(grid)
        ]
        return {
            "bpm": 120.0,
            "bpm_raw": 120.0,
            "beats": beats,
            "beat_count": len(beats),
            "downbeat_index": one,
            "grid_confidence": 1.0,
            "method": "stub",
        }

    monkeypatch.setattr(ae, "detect_beats", beats_at)
    res = ae.run_full_analysis(
        str(path), use_cache=False, auto_hot_cues=True, auto_memory_cues=True
    )
    assert res["status"] == "ok"
    assert res["downbeat_index"] == 2
    ones = [b["time_ms"] for b in res["beats"] if b["beat_number"] == 1]
    assert ones[0] == 2300
    assert res["hot_cues"][0]["time_ms"] == 1300
    assert len(res["hot_cues"]) > 1
    assert res["memory_cues"]
    assert {c["time_ms"] for c in res["hot_cues"][1:] + res["memory_cues"]} <= set(ones)
    for p in res["phrases"][1:]:
        assert min(abs(p["start_ms"] - o) for o in ones) <= 1
