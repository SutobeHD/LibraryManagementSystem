"""Transcoding-robust audio fingerprint for the duplicate finder.

Haitsma-Kalker style sub-band energy-difference hash on a fixed-rate mono
decode, compared by bit error rate (BER) over every time offset so trimmed
copies match too. Controlled set 2026-12-02 (29 files): identical audio
BER 0, MP3 320/128, AAC 256, gain -3 dB, resample BER <= 0.033, a 20 s trim
0.11 at the right offset, unrelated tracks >= 0.469.

Pipeline (:func:`compute`):
  1. ffmpeg (a decode-only PATH build is enough: s16le) -> mono 5512 Hz, the
     first ``WINDOW_S`` seconds. The container duration comes from ffmpeg's
     input banner.
  2. Hann STFT, ``N_FFT`` 2048 (371 ms), ``HOP`` 256 (46.4 ms, 21.5 frames/s).
  3. 33 log-spaced bands 300-2000 Hz -> one 32-bit word per frame:
     bit m = 1 if (E[n,m] - E[n,m+1]) - (E[n-1,m] - E[n-1,m+1]) > 0.
  4. MD5 over the decoded PCM: identical audio (``exact``) together with the
     duration.

Quiet frames (``QUIET_DB`` below the window's loudest) are inactive: their
bits are noise and never count as agreement.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import subprocess
import time
from dataclasses import dataclass
from functools import lru_cache
from typing import Protocol

import numpy as np
from scipy import fft as sfft

from app.config import FFMPEG_BIN

logger = logging.getLogger(__name__)

#: Bumped whenever decode or hash parameters change: cached prints go stale.
FP_VERSION = 1
SAMPLE_RATE = 5512
WINDOW_S = 120.0
N_FFT = 2048
HOP = 256
FRAMES_PER_S = SAMPLE_RATE / HOP
BAND_LO_HZ = 300.0
BAND_HI_HZ = 2000.0
N_BANDS = 33
QUIET_DB = -45.0
DECODE_TIMEOUT_S = 60.0
_CHUNK_FRAMES = 512

_DURATION_RE = re.compile(rb"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_CREATE_NO_WINDOW = 0x08000000


class FingerprintError(Exception):
    """The file could not be decoded into a fingerprint.

    ``transient`` errors (timeout, killed) say nothing about the file and must
    not be cached as its result.
    """

    def __init__(self, message: str, *, transient: bool = False) -> None:
        super().__init__(message)
        self.transient = transient


class DecoderUnavailable(FingerprintError):
    """ffmpeg itself cannot be started: every file would fail the same way."""

    def __init__(self, message: str) -> None:
        super().__init__(message, transient=True)


class ProcessTracker(Protocol):
    """Receives each ffmpeg process while it runs, so a scan can kill it on cancel."""

    def add(self, proc: subprocess.Popen[bytes]) -> None: ...

    def discard(self, proc: subprocess.Popen[bytes]) -> None: ...


@dataclass(frozen=True)
class AudioFingerprint:
    """One file's fingerprint: ``words[i]`` belongs to frame i, ``active[i]`` says it counts."""

    words: np.ndarray
    active: np.ndarray
    digest: bytes
    duration_s: float | None
    decoded_s: float

    @property
    def frames(self) -> int:
        return len(self.words)

    def words_blob(self) -> bytes:
        return self.words.astype("<u4").tobytes()

    def active_blob(self) -> bytes:
        return np.packbits(self.active.astype(bool)).tobytes()

    @classmethod
    def from_blobs(
        cls,
        words_blob: bytes,
        active_blob: bytes,
        digest: bytes,
        duration_s: float | None,
        decoded_s: float,
    ) -> AudioFingerprint:
        words = np.frombuffer(words_blob, dtype="<u4").astype(np.uint32)
        bits = np.unpackbits(np.frombuffer(active_blob, dtype=np.uint8))[: len(words)]
        return cls(words, bits.astype(bool), bytes(digest), duration_s, float(decoded_s))


def _parse_duration(stderr: bytes) -> float | None:
    m = _DURATION_RE.search(stderr)
    if not m:
        return None
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))


def decode_window(
    path: str,
    *,
    ffmpeg: str = FFMPEG_BIN,
    window_s: float = WINDOW_S,
    timeout_s: float = DECODE_TIMEOUT_S,
    tracker: ProcessTracker | None = None,
) -> tuple[np.ndarray, float | None]:
    """Mono int16 PCM at ``SAMPLE_RATE`` (first ``window_s`` s) + container duration."""
    cmd = [
        ffmpeg,
        "-nostdin",
        "-hide_banner",
        "-nostats",
        "-v",
        "info",
        "-t",
        f"{window_s:.3f}",
        "-i",
        path,
        "-vn",
        "-sn",
        "-dn",
        "-ac",
        "1",
        "-ar",
        str(SAMPLE_RATE),
        "-c:a",
        "pcm_s16le",
        "-f",
        "s16le",
        "pipe:1",
    ]
    flags = _CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=flags,
        )
    except OSError as exc:
        raise DecoderUnavailable(f"ffmpeg not startable ({ffmpeg}): {exc}") from exc
    if tracker is not None:
        tracker.add(proc)
    try:
        try:
            out, err = proc.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired as exc:
            proc.kill()
            proc.communicate()
            raise FingerprintError(
                f"ffmpeg timed out after {timeout_s:.0f} s", transient=True
            ) from exc
    finally:
        if tracker is not None:
            tracker.discard(proc)
    if proc.returncode != 0:
        tail = err.decode("utf-8", errors="replace").strip().splitlines()[-1:] or ["?"]
        # POSIX: negative = killed by a signal, not a property of the file. (Windows
        # reports a kill as exit 1; the scan drops results once it is cancelled.)
        killed = proc.returncode < 0
        raise FingerprintError(f"ffmpeg exit {proc.returncode}: {tail[0][:200]}", transient=killed)
    pcm = np.frombuffer(out[: len(out) - len(out) % 2], dtype="<i2")
    return pcm, _parse_duration(err)


@lru_cache(maxsize=1)
def _analysis_tables() -> tuple[np.ndarray, np.ndarray]:
    window = np.hanning(N_FFT).astype(np.float32)
    edges = np.geomspace(BAND_LO_HZ, BAND_HI_HZ, N_BANDS + 1)
    freqs = np.fft.rfftfreq(N_FFT, 1.0 / SAMPLE_RATE)
    bands = np.zeros((len(freqs), N_BANDS), dtype=np.float32)
    for b in range(N_BANDS):
        bands[(freqs >= edges[b]) & (freqs < edges[b + 1]), b] = 1.0
    return window, bands


def hash_pcm(pcm: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """``(words uint32, active bool)`` for mono int16 PCM at ``SAMPLE_RATE``."""
    if len(pcm) < N_FFT + HOP:
        return np.zeros(0, np.uint32), np.zeros(0, bool)
    window, bands = _analysis_tables()
    y = pcm.astype(np.float32) / 32768.0
    frames = np.lib.stride_tricks.sliding_window_view(y, N_FFT)[::HOP]
    energies = np.empty((len(frames), N_BANDS), dtype=np.float32)
    # Chunked: a whole 120 s window as one complex matrix is ~21 MB per thread.
    for start in range(0, len(frames), _CHUNK_FRAMES):
        chunk = frames[start : start + _CHUNK_FRAMES] * window
        spec = sfft.rfft(chunk, axis=1)
        energies[start : start + len(chunk)] = (spec.real**2 + spec.imag**2) @ bands
    diff = energies[:, :-1] - energies[:, 1:]
    bits = (diff[1:] - diff[:-1]) > 0
    words = np.packbits(bits, axis=1, bitorder="little").view("<u4").ravel().astype(np.uint32)
    level = energies.sum(axis=1)
    floor = max(float(level.max()) * 10.0 ** (QUIET_DB / 10.0), 1e-9)
    loud = level > floor
    active = loud[1:] & loud[:-1]
    return words, active


def compute(
    path: str,
    *,
    ffmpeg: str = FFMPEG_BIN,
    window_s: float = WINDOW_S,
    tracker: ProcessTracker | None = None,
) -> AudioFingerprint:
    """Fingerprint one file. Raises :class:`FingerprintError` when it cannot be decoded."""
    t0 = time.perf_counter()
    pcm, duration = decode_window(path, ffmpeg=ffmpeg, window_s=window_s, tracker=tracker)
    if len(pcm) == 0:
        raise FingerprintError("no audio decoded")
    words, active = hash_pcm(pcm)
    digest = hashlib.md5(pcm.tobytes(), usedforsecurity=False).digest()
    fp = AudioFingerprint(words, active, digest, duration, len(pcm) / SAMPLE_RATE)
    logger.debug(
        "fingerprint path=%s frames=%d duration=%s elapsed=%.3f",
        path,
        fp.frames,
        duration,
        time.perf_counter() - t0,
    )
    return fp


# ── comparison ────────────────────────────────────────────────────────────────

_POPCOUNT8 = np.array([bin(i).count("1") for i in range(256)], dtype=np.uint8)


@dataclass(frozen=True)
class Alignment:
    """Best alignment of b against a: frame ``i`` of a matches frame ``i - offset`` of b."""

    ber: float
    offset: int
    overlap: int

    @property
    def offset_s(self) -> float:
        return self.offset / FRAMES_PER_S

    @property
    def overlap_s(self) -> float:
        return self.overlap / FRAMES_PER_S


def _planes(fp: AudioFingerprint) -> np.ndarray:
    bits = np.unpackbits(
        fp.words.astype("<u4").view(np.uint8).reshape(-1, 4), axis=1, bitorder="little"
    )
    planes = bits.T.astype(np.float64) * 2.0 - 1.0
    planes[:, ~fp.active] = 0.0
    return planes


def ber_at(a: AudioFingerprint, b: AudioFingerprint, offset: int) -> tuple[float, int]:
    """Exact BER over frames active in both at ``offset``; ``(1.0, 0)`` without overlap."""
    i0 = max(0, offset)
    i1 = min(a.frames, b.frames + offset)
    if i1 <= i0:
        return 1.0, 0
    both = a.active[i0:i1] & b.active[i0 - offset : i1 - offset]
    n = int(both.sum())
    if n == 0:
        return 1.0, 0
    x = (a.words[i0:i1] ^ b.words[i0 - offset : i1 - offset])[both]
    errors = int(_POPCOUNT8[x.astype("<u4").view(np.uint8)].sum(dtype=np.int64))
    return errors / (32.0 * n), n


def align(a: AudioFingerprint, b: AudioFingerprint, min_overlap: int) -> Alignment | None:
    """Lowest-BER offset over all offsets with >= ``min_overlap`` shared active frames.

    One FFT cross-correlation over the 32 bit planes (+-1, 0 when inactive)
    scores every offset at once; the winner is re-scored exactly.
    """
    n, m = a.frames, b.frames
    if min(n, m) < max(1, min_overlap):
        return None
    size = sfft.next_fast_len(n + m)
    pa, pb = _planes(a), _planes(b)
    corr = sfft.irfft(
        (sfft.rfft(pa, size, axis=1) * np.conj(sfft.rfft(pb, size, axis=1))).sum(axis=0), size
    )
    ma = a.active.astype(np.float64)
    mb = b.active.astype(np.float64)
    shared = sfft.irfft(sfft.rfft(ma, size) * np.conj(sfft.rfft(mb, size)), size)
    # Index d >= 0 at [d], d < 0 wraps to [size + d]: offsets -(m-1) .. n-1.
    order = np.concatenate([np.arange(size - (m - 1), size), np.arange(n)])
    offsets = np.arange(-(m - 1), n)
    c = corr[order]
    ov = np.rint(shared[order])
    ok = ov >= min_overlap
    if not ok.any():
        return None
    ber = np.full(len(offsets), np.inf)
    ber[ok] = 0.5 - c[ok] / (64.0 * ov[ok])
    k = int(np.argmin(ber))
    exact_ber, overlap = ber_at(a, b, int(offsets[k]))
    if overlap < min_overlap:
        return None
    return Alignment(exact_ber, int(offsets[k]), overlap)
