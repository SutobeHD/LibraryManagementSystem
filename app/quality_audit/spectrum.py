"""Spectral measurement on decoded 16-bit PCM: cutoff, lowpass step, clipping, stereo.

Input is interleaved ``s16le`` PCM as ffmpeg writes it to a pipe (the PATH ffmpeg
on this project's machines is decode-only and carries no float encoder, see
``app/ffmpeg_resolver.py``). 16 bit is plenty here: the rounding floor of an
s16 decode sits ~130 dB below a full-scale sine per STFT bin, far under any
music content near 20 kHz.

Two stages, both pure numpy:

* :class:`SpectrumAccumulator` streams the PCM chunk by chunk (bounded memory,
  a 60-min mix costs the same RAM as a 3-min track) and keeps a loudness-gated
  mean-dB spectrum ("profile"), clipping runs, peak and mid/side energy.
* :func:`analyse_profile` reads the profile: the highest lowpass *step* into a
  flat floor (what every lossy encoder leaves behind) gives the cutoff and marks
  a hard edge; without a step the cutoff is the highest bin within 60 dB of the
  profile peak (the user-confirmed "-60 dB" rule, memory "Quality Tiers"), or
  clearly above the floor when the spectrum tilts smoothly to Nyquist.

Profile units: ``10*log10(|rfft(hann * x)|^2)`` with ``x`` in [-1, 1]. A
full-scale sine lands at about +60 dB per bin, the s16 rounding floor at about
-70 dB. :data:`DB_PER_BIN_FULL_SCALE` converts to dBFS for display.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

import numpy as np
from scipy import fft as sfft

#: |sample| at or above this counts as full scale (s16 max is 32767).
CLIP_LEVEL = 32766
#: A clipped run is at least this many consecutive full-scale samples.
CLIP_RUN = 3

#: Frame-RMS gates (dBFS). Frames are bucketed by loudness; the profile uses the
#: loudest buckets until they hold GATE_MIN_SHARE of all frames, so a quiet
#: intro or a fade-out does not drag the HF estimate down.
GATE_EDGES_DB = (-30.0, -45.0, -60.0)
GATE_MIN_SHARE = 0.30
#: Frames below this RMS are silence and never enter the profile.
SILENCE_DB = -70.0

#: Profile level of a full-scale sine (Hann window, n_fft samples): +20*log10(n_fft/4).
#: Kept per n_fft in :func:`full_scale_db`; this is the 4096-point value for docs.
DB_PER_BIN_FULL_SCALE = 60.2

# --- profile analysis (Hz unless noted) ---
SMOOTH_HZ = 60
STEP_SEARCH_MIN_HZ = 11000
#: Step detector windows: mean level in [f-OUTER, f-INNER] vs [f+INNER, f+OUTER].
STEP_INNER_HZ = 300
STEP_OUTER_HZ = 1000
#: A drop of at least this much (dB) into a flat region is a lowpass step.
STEP_MIN_DB = 10.0
#: ... and at least this much is a hard (encoder-style) edge.
HARD_EDGE_MIN_DB = 15.0
#: The region above a step counts as flat when its p90-p10 spread stays under this.
PLATEAU_SPREAD_DB = 10.0
#: Bins next to Nyquist left out of floor / plateau statistics (resampler roll-off).
NYQUIST_GUARD_HZ = 150
#: Without a step: cutoff = highest bin within this many dB of the profile peak ...
LEVEL_BELOW_PEAK_DB = 60.0
#: ... or this many dB above the top-band floor, whichever reaches higher. At a step:
#: highest bin this many dB above the floor behind the step.
FLOOR_MARGIN_DB = 10.0
#: Without any drop >= STEP_MIN_DB above STEP_SEARCH_MIN_HZ (a smooth tilt to Nyquist),
#: everything this many dB above the s16 rounding floor is content too. PC check
#: 2026-12-02: a full-band acid WAV sat 22-25 dB above that floor up to 21.9 kHz but
#: 60 dB under its bass peak, and both tests above put its cutoff at 15.4 kHz (D).
ABOVE_QUANT_FLOOR_DB = 15.0
#: A cutoff must hold over this bandwidth (a lone tone is not content).
SUSTAIN_HZ = 200
#: Below this many profile frames (~10 s at 44.1 kHz) the measurement is "short".
MIN_RELIABLE_FRAMES = 100


def fft_size_for(sample_rate: int) -> int:
    """STFT size keeping bins near 10-12 Hz wide for every common rate."""
    if sample_rate <= 48000:
        return 4096
    if sample_rate <= 96000:
        return 8192
    return 16384


def full_scale_db(n_fft: int) -> float:
    """Profile level of a full-scale sine for ``n_fft`` (Hann: peak = n_fft/4)."""
    return float(20.0 * np.log10(n_fft / 4.0))


def quantization_floor_db(n_fft: int) -> float:
    """Profile level of s16 rounding noise: (q^2 / 12) * sum(hann^2), q = 1/32768."""
    return float(10.0 * np.log10((1.0 / 32768.0) ** 2 / 12.0 * 3.0 * n_fft / 8.0))


@dataclass(frozen=True)
class PcmStats:
    """Everything one decode pass yields besides the profile."""

    frames_total: int  # STFT frames seen (all loudness buckets)
    frames_profile: int  # frames that went into the profile
    samples: int  # PCM sample frames (per channel) decoded
    peak: int  # max |sample| (s16)
    clip_samples: int  # samples inside full-scale runs of >= CLIP_RUN, all channels
    side_ratio_db: float | None  # side vs mid energy (dB); None for mono, -inf-ish for L == R


class SpectrumAccumulator:
    """Streams interleaved s16 PCM and accumulates a loudness-gated mean-dB spectrum."""

    def __init__(self, sample_rate: int, channels: int) -> None:
        if sample_rate <= 0 or channels <= 0:
            raise ValueError("sample_rate and channels must be positive")
        self.sample_rate = sample_rate
        self.channels = channels
        self.n_fft = fft_size_for(sample_rate)
        self.nbins = self.n_fft // 2 + 1
        self._win = np.hanning(self.n_fft).astype(np.float32)
        n_buckets = len(GATE_EDGES_DB) + 1
        self._acc = np.zeros((n_buckets, self.nbins), dtype=np.float64)
        self._cnt = np.zeros(n_buckets, dtype=np.int64)
        self._carry = np.zeros((0, channels), dtype=np.int16)
        self._byte_carry = b""
        self.samples = 0
        self.frames_total = 0
        self.peak = 0
        self.clip_samples = 0
        self._mid = 0.0
        self._side = 0.0

    def feed_bytes(self, data: bytes) -> None:
        """Feed raw interleaved s16le bytes (any length; partial samples are carried)."""
        if not data:
            return
        buf = self._byte_carry + data
        frame_bytes = 2 * self.channels
        usable = len(buf) - (len(buf) % frame_bytes)
        self._byte_carry = buf[usable:]
        if usable:
            pcm = np.frombuffer(buf[:usable], dtype="<i2").reshape(-1, self.channels)
            self.feed(pcm)

    def feed(self, pcm: np.ndarray) -> None:
        """Feed an ``(n, channels)`` int16 block."""
        if pcm.size == 0:
            return
        if pcm.ndim != 2 or pcm.shape[1] != self.channels:
            raise ValueError("pcm must be (n, channels)")
        self.samples += pcm.shape[0]
        wide = pcm.astype(np.int32)
        absval = np.abs(wide)
        self.peak = max(self.peak, int(absval.max()))
        clipped = absval >= CLIP_LEVEL
        if clipped.shape[0] >= CLIP_RUN:
            run = clipped[CLIP_RUN - 1 :].copy()
            for k in range(1, CLIP_RUN):
                run &= clipped[CLIP_RUN - 1 - k : clipped.shape[0] - k]
            self.clip_samples += int(run.sum())
        if self.channels == 2:
            left = wide[:, 0].astype(np.float64)
            right = wide[:, 1].astype(np.float64)
            self._mid += float(np.square(left + right).sum())
            self._side += float(np.square(left - right).sum())

        block = np.concatenate([self._carry, pcm]) if self._carry.size else pcm
        n_frames = block.shape[0] // self.n_fft
        self._carry = block[n_frames * self.n_fft :].copy()
        if n_frames == 0:
            return
        x = block[: n_frames * self.n_fft].reshape(n_frames, self.n_fft, self.channels)
        x = x.astype(np.float32) / 32768.0
        self.frames_total += n_frames
        rms = np.sqrt(np.mean(x * x, axis=(1, 2)) + 1e-20)
        rms_db = 20.0 * np.log10(rms)
        keep = rms_db > SILENCE_DB
        if not keep.any():
            return
        x = x[keep]
        rms_db = rms_db[keep]
        spec = sfft.rfft(x * self._win[None, :, None], axis=1)
        power = (spec.real**2 + spec.imag**2).mean(axis=2)
        pdb = 10.0 * np.log10(power + 1e-12)
        bucket = np.zeros(rms_db.shape[0], dtype=np.int64)
        for edge in GATE_EDGES_DB:
            bucket += (rms_db < edge).astype(np.int64)
        for b in range(self._acc.shape[0]):
            m = bucket == b
            if m.any():
                self._acc[b] += pdb[m].sum(axis=0)
                self._cnt[b] += int(m.sum())

    def profile(self) -> tuple[np.ndarray | None, int]:
        """Gated mean-dB profile and the number of frames in it (None when all silent)."""
        total = int(self._cnt.sum())
        if total == 0:
            return None, 0
        acc = np.zeros(self.nbins, dtype=np.float64)
        n = 0
        for b in range(self._acc.shape[0]):
            acc += self._acc[b]
            n += int(self._cnt[b])
            if n >= GATE_MIN_SHARE * total:
                break
        return acc / max(n, 1), n

    def stats(self) -> PcmStats:
        _, n_profile = self.profile()
        side_ratio: float | None = None
        if self.channels == 2 and self._mid > 0:
            side_ratio = float(10.0 * np.log10((self._side + 1e-9) / self._mid))
        return PcmStats(
            frames_total=self.frames_total,
            frames_profile=n_profile,
            samples=self.samples,
            peak=self.peak,
            clip_samples=self.clip_samples,
            side_ratio_db=side_ratio,
        )


@dataclass(frozen=True)
class ProfileAnalysis:
    """What the profile says about the bandwidth (all Hz values rounded to 1 Hz)."""

    cutoff_hz: float | None  # highest frequency with real content
    step_hz: float | None  # centre of the lowpass step, None without a step
    step_db: float | None  # level drop across the step
    hard_edge: bool  # step >= HARD_EDGE_MIN_DB into a flat floor (encoder lowpass)
    floor_db: float | None  # level of the flat region above the step / top band
    peak_db: float | None  # profile maximum
    method: str  # "step" | "level" | "silent"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _smooth(a: np.ndarray, k: int) -> np.ndarray:
    if k <= 1:
        return a.copy()
    kernel = np.ones(k) / k
    pad = np.pad(a, (k // 2, k - 1 - k // 2), mode="edge")
    return np.convolve(pad, kernel, mode="valid")


def _window_means(s: np.ndarray, inner: int, outer: int) -> tuple[np.ndarray, np.ndarray]:
    """Mean of s over [i-outer, i-inner) and (i+inner, i+outer] for every i (NaN at the rims)."""
    n = len(s)
    c = np.concatenate([[0.0], np.cumsum(s)])
    idx = np.arange(n)
    pre = np.full(n, np.nan)
    post = np.full(n, np.nan)
    ok_pre = idx - outer >= 0
    lo, hi = idx[ok_pre] - outer, idx[ok_pre] - inner
    pre[ok_pre] = (c[hi] - c[lo]) / (hi - lo)
    ok_post = idx + outer + 1 <= n
    lo, hi = idx[ok_post] + inner + 1, idx[ok_post] + outer + 1
    post[ok_post] = (c[hi] - c[lo]) / (hi - lo)
    return pre, post


def _highest_sustained(mask: np.ndarray, run: int, start: int) -> int | None:
    """Highest index i >= start such that mask[i-run+1 .. i] are all True."""
    count = 0
    for i in range(len(mask) - 1, start - 1, -1):
        if mask[i]:
            count += 1
            if count >= run:
                return i + run - 1
        else:
            count = 0
    return None


def analyse_profile(profile_db: np.ndarray | None, sample_rate: int) -> ProfileAnalysis:
    """Cutoff + lowpass step from a mean-dB profile (see module docstring)."""
    if profile_db is None or len(profile_db) < 16 or sample_rate <= 0:
        return ProfileAnalysis(None, None, None, False, None, None, "silent")
    n = len(profile_db)
    df = (sample_rate / 2.0) / (n - 1)
    s = _smooth(np.asarray(profile_db, dtype=np.float64), max(1, round(SMOOTH_HZ / df)))
    peak = float(s.max())
    top = n - max(1, round(NYQUIST_GUARD_HZ / df))  # exclusive end of usable bins
    inner = max(1, round(STEP_INNER_HZ / df))
    outer = max(inner + 2, round(STEP_OUTER_HZ / df))
    lo = max(outer, round(STEP_SEARCH_MIN_HZ / df))

    pre, post = _window_means(s, inner, outer)
    drop = pre - post
    cand_hi = top - outer - 1
    step_idx: int | None = None
    if cand_hi > lo:
        cands = np.where(drop[lo:cand_hi] >= STEP_MIN_DB)[0] + lo
        # Highest step first: a partial band (LAME sfb21) below the real lowpass
        # also drops, but it is followed by content, not by a flat floor.
        for i in cands[::-1]:
            region = s[i + inner : top]
            if region.size < 3:
                continue
            p10, p90 = np.percentile(region, [10, 90])
            if p90 - p10 <= PLATEAU_SPREAD_DB:
                # Refine to the strongest drop within one outer window below.
                j0 = max(lo, i - outer)
                seg = drop[j0 : i + 1]
                step_idx = j0 + int(np.nanargmax(seg))
                break

    run = max(2, round(SUSTAIN_HZ / df))
    if step_idx is not None:
        step_db = float(drop[step_idx])
        region = s[step_idx + inner : top]
        floor = float(np.median(region))
        # Content ends where the level sinks to FLOOR_MARGIN_DB above the floor behind
        # the step. An encoder's partial top band (LAME sfb21: ~16 kHz up to the
        # lowpass at 128-160 kbps) sits 20 dB down, but it is content; a -6 dB
        # passband edge put real 160k encodes at 16.2 kHz (D) instead of 17.4 (C).
        lo_c = max(0, step_idx - outer)
        hi_c = min(top - 1, step_idx + inner)
        found = _highest_sustained(s[: hi_c + 1] > floor + FLOOR_MARGIN_DB, run, lo_c)
        cut = step_idx if found is None else found
        return ProfileAnalysis(
            cutoff_hz=round(cut * df),
            step_hz=round(step_idx * df),
            step_db=round(step_db, 1),
            hard_edge=step_db >= HARD_EDGE_MIN_DB,
            floor_db=round(floor, 1),
            peak_db=round(peak, 1),
            method="step",
        )

    top_band = s[max(0, top - round(1000 / df)) : top]
    top_floor = float(np.percentile(top_band, 10)) if top_band.size else None
    # Two content tests, the more generous one wins: within LEVEL_BELOW_PEAK_DB of
    # the peak (user rule), or FLOOR_MARGIN_DB above the top-band floor. Quiet but
    # real HF on a lossless master passes the second; lossy sources never get here
    # because their lowpass is a step.
    start = round(1000 / df)
    hi = _highest_sustained(s[:top] > peak - LEVEL_BELOW_PEAK_DB, run, start)
    tests = []
    if top_floor is not None:
        tests.append(top_floor + FLOOR_MARGIN_DB)
    smooth_tilt = cand_hi <= lo or float(np.nanmax(drop[lo:cand_hi])) < STEP_MIN_DB
    if smooth_tilt:
        tests.append(quantization_floor_db(2 * (n - 1)) + ABOVE_QUANT_FLOOR_DB)
    for level in tests:
        found = _highest_sustained(s[:top] > level, run, start)
        if found is not None and (hi is None or found > hi):
            hi = found
    cutoff = None if hi is None else round(min(hi, top - 1) * df)
    return ProfileAnalysis(
        cutoff_hz=cutoff,
        step_hz=None,
        step_db=None,
        hard_edge=False,
        floor_db=None if top_floor is None else round(top_floor, 1),
        peak_db=round(peak, 1),
        method="level",
    )


def profile_to_bytes(profile_db: np.ndarray) -> bytes:
    """Compact storage form: float16 little-endian (0.01-0.06 dB precision is plenty)."""
    return np.asarray(profile_db, dtype="<f2").tobytes()


def profile_from_bytes(blob: bytes) -> np.ndarray:
    return np.frombuffer(blob, dtype="<f2").astype(np.float64)
