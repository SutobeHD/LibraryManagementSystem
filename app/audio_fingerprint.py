"""Transcoding-robust audio fingerprint for the duplicate finder.

Haitsma-Kalker style sub-band energy-difference hash on a fixed-rate mono
decode, compared by bit error rate (BER) over every time offset so trimmed
copies match too. Measured 2026-12-02 (controlled set of 29 files + library
pairs): see docs/research/implement/inprogress_library-duplicate-fingerprint.md.

Pipeline (:func:`compute`):
  1. ffmpeg (a decode-only PATH build is enough: s16le) -> mono 5512 Hz, the
     first ``WINDOW_S`` seconds. The container duration comes from ffmpeg's
     input banner.
  2. Hann STFT, ``N_FFT`` 2048 (371 ms), ``HOP`` 128 (23.2 ms, 43 frames/s).
  3. 33 log-spaced bands 300-2000 Hz -> one 32-bit word per frame:
     bit m = 1 if (E[n,m] - E[n,m+1]) - (E[n-1,m] - E[n-1,m+1]) > 0.
  4. MD5 over the decoded PCM: identical audio (``exact``) together with the
     duration.

Quiet frames (``QUIET_DB`` below the window's loudest) are inactive: their
bits are noise and never count as agreement.
"""

from __future__ import annotations

import errno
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
FP_VERSION = 2
SAMPLE_RATE = 5512
WINDOW_S = 120.0
N_FFT = 2048
# Encoder delay shifts a lossy decode by ~13-25 ms (LAME: 1105 samples at
# 44.1 kHz), about one hop here. With a 46.4 ms hop the shift fell mid-hop:
# same-master MP3/AAC copies scored BER 0.10-0.17 and loop-based tracks aligned
# whole bars off (library 2026-12-02); with 23.2 ms they score 0.005-0.10.
HOP = 128
FRAMES_PER_S = SAMPLE_RATE / HOP
BAND_LO_HZ = 300.0
BAND_HI_HZ = 2000.0
N_BANDS = 33
QUIET_DB = -45.0
DECODE_TIMEOUT_S = 60.0
_CHUNK_FRAMES = 512

_DURATION_RE = re.compile(rb"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_CREATE_NO_WINDOW = 0x08000000
# ffmpeg could not open or read the file at that moment (gone, locked by another
# process, drive unplugged): says nothing about its audio, so never cached.
_IO_ERRNOS = frozenset(
    {
        errno.EPERM,
        errno.ENOENT,
        errno.EIO,
        errno.ENXIO,
        errno.EAGAIN,
        errno.ENOMEM,
        errno.EACCES,
        errno.EBUSY,
        errno.ENODEV,
    }
)
_IO_MESSAGES = (
    "No such file or directory",
    "Permission denied",
    "Input/output error",
    "Device or resource busy",
    "Resource temporarily unavailable",
    "No such device",
    "Cannot allocate memory",
)


class FingerprintError(Exception):
    """The file could not be decoded into a fingerprint.

    ``transient`` errors (timeout, killed, file gone or locked) say nothing about
    the file's audio and must not be cached as its result.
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


def _io_failure(returncode: int, stderr: str) -> bool:
    """True when ffmpeg failed to open or read the file itself, not to decode its audio.

    ffmpeg exits with its AVERROR(errno), i.e. -errno: Windows keeps all 32 bits
    (ENOENT arrives as 4294967294, EACCES as 4294967283), POSIX only the low 8
    (254), which collide with other codes, so the message decides there.
    """
    if returncode >= 1 << 31 and (1 << 32) - returncode in _IO_ERRNOS:
        return True
    return any(msg in stderr for msg in _IO_MESSAGES)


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
        text = err.decode("utf-8", errors="replace")
        tail = text.strip().splitlines()[-1:] or ["?"]
        # POSIX: negative = killed by a signal, not a property of the file. (Windows
        # reports a kill as exit 1; the scan drops results once it is cancelled.)
        transient = proc.returncode < 0 or _io_failure(proc.returncode, text)
        raise FingerprintError(
            f"ffmpeg exit {proc.returncode}: {tail[0][:200]}", transient=transient
        )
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
    # Chunked: a whole 120 s window as one complex matrix is ~42 MB per thread.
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


@dataclass(frozen=True)
class OffsetScores:
    """BER of b against a at every offset ``-(b.frames-1) .. a.frames-1`` (inf: too little overlap)."""

    a: AudioFingerprint
    b: AudioFingerprint
    offsets: np.ndarray
    ber: np.ndarray
    min_overlap: int

    def best(self, max_offset: int | None = None) -> Alignment | None:
        """Lowest-BER offset (within +-``max_offset`` frames when given), re-scored exactly."""
        ber = self.ber
        if max_offset is not None:
            ber = np.where(np.abs(self.offsets) <= max_offset, ber, np.inf)
        k = int(np.argmin(ber))
        if not np.isfinite(ber[k]):
            return None
        exact_ber, overlap = ber_at(self.a, self.b, int(self.offsets[k]))
        if overlap < self.min_overlap:
            return None
        return Alignment(exact_ber, int(self.offsets[k]), overlap)


def offset_scores(
    a: AudioFingerprint, b: AudioFingerprint, min_overlap: int
) -> OffsetScores | None:
    """Score every offset with >= ``min_overlap`` shared active frames at once.

    One FFT cross-correlation over the 32 bit planes (+-1, 0 when inactive);
    None when no offset has enough overlap.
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
    return OffsetScores(a, b, offsets, ber, min_overlap)


def align(
    a: AudioFingerprint, b: AudioFingerprint, min_overlap: int, max_offset: int | None = None
) -> Alignment | None:
    """Lowest-BER offset over all offsets (or within +-``max_offset`` frames)."""
    scores = offset_scores(a, b, min_overlap)
    return scores.best(max_offset) if scores is not None else None
