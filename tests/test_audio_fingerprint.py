"""Sub-band hash fingerprint: invariances, offset search, blobs, ffmpeg decode."""

from __future__ import annotations

import hashlib
import shutil
import wave
from pathlib import Path

import numpy as np
import pytest

from app import audio_fingerprint as afp

SR = afp.SAMPLE_RATE


def music_like(seconds: float, seed: int) -> np.ndarray:
    """int16 'music': a new random chord in 200-2500 Hz every 250 ms plus a little noise."""
    rng = np.random.default_rng(seed)
    n = int(seconds * SR)
    t = np.arange(n) / SR
    y = np.zeros(n)
    step = SR // 4
    for start in range(0, n, step):
        seg = slice(start, min(n, start + step))
        for _ in range(4):
            f = rng.uniform(200, 2500)
            y[seg] += rng.uniform(0.2, 1.0) * np.sin(2 * np.pi * f * t[seg] + rng.uniform(0, 6.3))
    y += rng.normal(0, 0.02, n)
    y /= np.abs(y).max() * 1.25
    return (y * 32767).astype(np.int16)


def make_fp(pcm: np.ndarray, duration: float | None = None) -> afp.AudioFingerprint:
    words, active = afp.hash_pcm(pcm)
    digest = hashlib.md5(pcm.tobytes(), usedforsecurity=False).digest()
    return afp.AudioFingerprint(words, active, digest, duration, len(pcm) / SR)


def test_hash_shape_and_determinism() -> None:
    pcm = music_like(30, 1)
    w1, a1 = afp.hash_pcm(pcm)
    w2, a2 = afp.hash_pcm(pcm.copy())
    expected = (len(pcm) - afp.N_FFT) // afp.HOP + 1 - 1
    assert w1.dtype == np.uint32 and len(w1) == expected == len(a1)
    assert np.array_equal(w1, w2) and np.array_equal(a1, a2)
    assert a1.all(), "a continuous signal has no quiet frames"
    # A chord lasts ~11 hops here, so neighbouring words repeat now and then.
    assert len(np.unique(w1)) > 0.7 * len(w1), "words carry information"


def test_too_short_signal_gives_empty_print() -> None:
    words, active = afp.hash_pcm(np.zeros(afp.N_FFT, np.int16))
    assert len(words) == 0 and len(active) == 0


def test_gain_change_keeps_the_words() -> None:
    pcm = music_like(30, 2)
    quieter = (pcm.astype(np.float64) * 0.5).astype(np.int16)
    a, b = make_fp(pcm), make_fp(quieter)
    ber, overlap = afp.ber_at(a, b, 0)
    assert overlap == a.frames
    assert ber < 0.02


def test_silence_is_inactive_and_never_counts() -> None:
    pcm = np.concatenate([np.zeros(SR * 5, np.int16), music_like(25, 3)])
    fp = make_fp(pcm)
    # Word k reads analysis frames k and k+1; both must lie in the silence.
    quiet_frames = (5 * SR - afp.N_FFT) // afp.HOP - 1
    assert quiet_frames > 150
    assert not fp.active[:quiet_frames].any()
    assert fp.active[-100:].all()


def test_align_finds_a_trim_offset() -> None:
    pcm = music_like(60, 4)
    trim_frames = 200
    trimmed = pcm[trim_frames * afp.HOP :]
    a, b = make_fp(pcm), make_fp(trimmed)
    al = afp.align(a, b, min_overlap=200)
    assert al is not None
    assert al.offset == trim_frames
    assert al.ber < 0.01
    assert abs(al.offset_s - trim_frames * afp.HOP / SR) < 1e-9


def test_align_off_grid_trim_still_matches() -> None:
    pcm = music_like(60, 5)
    trimmed = pcm[int(20.0 * SR) :]  # 20 s is not a multiple of the hop
    al = afp.align(make_fp(pcm), make_fp(trimmed), min_overlap=200)
    assert al is not None
    assert abs(al.offset_s - 20.0) < 0.05
    assert al.ber < 0.25


def test_align_unrelated_audio_stays_near_random() -> None:
    al = afp.align(make_fp(music_like(60, 6)), make_fp(music_like(60, 7)), min_overlap=400)
    assert al is not None
    assert al.ber > 0.4


def test_noise_added_copy_has_low_ber() -> None:
    pcm = music_like(40, 8)
    rng = np.random.default_rng(9)
    noisy = np.clip(pcm + rng.normal(0, 150, len(pcm)), -32768, 32767).astype(np.int16)
    al = afp.align(make_fp(pcm), make_fp(noisy), min_overlap=400)
    assert al is not None and al.offset == 0
    assert al.ber < 0.1


def test_offset_scores_best_honours_max_offset() -> None:
    pcm = music_like(60, 13)
    a, b = make_fp(pcm), make_fp(pcm[int(20.0 * SR) :])
    scores = afp.offset_scores(a, b, min_overlap=200)
    assert scores is not None
    assert abs(scores.best().offset_s - 20.0) < 0.05
    near = scores.best(max_offset=int(2 * afp.FRAMES_PER_S))
    assert near is not None
    assert abs(near.offset) <= int(2 * afp.FRAMES_PER_S)
    assert near.ber > 0.3, "no match within 2 s of zero"


def test_align_respects_min_overlap() -> None:
    a = make_fp(music_like(10, 10))
    assert afp.align(a, a, min_overlap=a.frames + 1) is None


def test_blob_round_trip() -> None:
    pcm = np.concatenate([np.zeros(SR * 3, np.int16), music_like(20, 11)])
    fp = make_fp(pcm, duration=123.45)
    back = afp.AudioFingerprint.from_blobs(
        fp.words_blob(), fp.active_blob(), fp.digest, fp.duration_s, fp.decoded_s
    )
    assert np.array_equal(back.words, fp.words)
    assert np.array_equal(back.active, fp.active)
    assert back.digest == fp.digest and back.duration_s == 123.45


def test_parse_duration_from_ffmpeg_banner() -> None:
    err = b"Input #0, aiff, from 'x.aiff':\n  Duration: 00:05:18.12, start: 0.000000, bitrate: 1536 kb/s\n"
    assert afp._parse_duration(err) == pytest.approx(318.12)
    assert afp._parse_duration(b"Duration: N/A, bitrate: N/A") is None


@pytest.mark.parametrize(
    ("code", "stderr", "io"),
    [
        # Windows keeps ffmpeg's whole AVERROR(errno) exit code.
        (4294967294, "Error opening input files: No such file or directory", True),
        (4294967283, "Error opening input files: Permission denied", True),  # locked
        (4294967291, "Error demuxing input file 0: Input/output error", True),
        (4294967274, "Error opening input files: Invalid argument", False),  # not audio
        # POSIX keeps 8 bits (254 = -2 & 0xFF), so the message decides.
        (254, "x.wav: No such file or directory", True),
        (243, "Error opening input files: Permission denied", True),
        (183, "Error opening input files: Invalid data found when processing input", False),
        (1, "Conversion failed!", False),
    ],
)
def test_open_and_read_failures_are_told_apart_from_bad_audio(
    code: int, stderr: str, io: bool
) -> None:
    assert afp._io_failure(code, stderr) is io


def test_missing_decoder_is_its_own_error(tmp_path: Path) -> None:
    with pytest.raises(afp.DecoderUnavailable) as info:
        afp.decode_window(str(tmp_path / "x.wav"), ffmpeg=str(tmp_path / "no-ffmpeg-here"))
    assert info.value.transient


def _write_wav(path: Path, pcm: np.ndarray, rate: int) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.astype("<i2").tobytes())


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg on PATH")
def test_compute_decodes_with_ffmpeg(tmp_path: Path) -> None:
    pcm = music_like(30, 12)
    path = tmp_path / "a.wav"
    _write_wav(path, pcm, SR)
    fp = afp.compute(str(path))
    assert fp.duration_s == pytest.approx(30.0, abs=0.05)
    assert fp.decoded_s == pytest.approx(30.0, abs=0.01)
    ref = make_fp(pcm)
    assert afp.ber_at(fp, ref, 0)[0] < 0.01


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg on PATH")
def test_compute_rejects_a_non_audio_file(tmp_path: Path) -> None:
    path = tmp_path / "not-audio.mp3"
    path.write_bytes(b"this is not audio" * 100)
    with pytest.raises(afp.FingerprintError) as info:
        afp.compute(str(path))
    assert not info.value.transient


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg on PATH")
def test_compute_of_a_missing_file_is_transient(tmp_path: Path) -> None:
    # ffmpeg exits 4294967294 (Windows) / 254 (POSIX) here, never negative.
    with pytest.raises(afp.FingerprintError) as info:
        afp.compute(str(tmp_path / "gone.wav"))
    assert info.value.transient
