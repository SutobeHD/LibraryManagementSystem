"""On-demand spectrogram PNG of one track, with the tier lines drawn in.

The decode streams through :func:`app.quality_audit.probe.decode_profile` (the
same ffmpeg pipe the scan uses) and folds STFT frames into a fixed number of
time columns, so memory stays flat for a 2-hour mix. Pure numpy + Pillow.
"""

from __future__ import annotations

import io
import threading
from collections import OrderedDict

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy import fft as sfft

from . import probe, spectrum, tiers

#: Plot area (pixels).
PLOT_W = 900
PLOT_H = 420
MARGIN_L = 56
MARGIN_R = 132
MARGIN_T = 30
MARGIN_B = 30
#: Dynamic range shown below the loudest pixel (dB).
RANGE_DB = 100.0
#: Rendered PNGs kept in memory (keyed by path + file signature).
CACHE_SIZE = 24
#: Vertical space one right-margin label needs (font size 11).
LABEL_H = 13

# Inferno-like ramp: dark -> purple -> orange -> pale yellow.
_RAMP = np.array(
    [
        (0, 0, 4),
        (40, 11, 84),
        (101, 21, 110),
        (159, 42, 99),
        (212, 72, 66),
        (245, 125, 21),
        (250, 193, 39),
        (252, 255, 164),
    ],
    dtype=np.float64,
)


def _lut() -> np.ndarray:
    xs = np.linspace(0, 1, len(_RAMP))
    t = np.linspace(0, 1, 256)
    return np.stack([np.interp(t, xs, _RAMP[:, c]) for c in range(3)], axis=1).astype(np.uint8)


_LUT = _lut()


class SpectrogramAccumulator:
    """Folds a stream of s16 PCM into ``columns`` time columns of mean power."""

    def __init__(self, sample_rate: int, channels: int, expected_samples: int, columns: int):
        self.sample_rate = sample_rate
        self.channels = channels
        self.n_fft = spectrum.fft_size_for(sample_rate)
        self.nbins = self.n_fft // 2 + 1
        self._win = np.hanning(self.n_fft).astype(np.float32)
        total_frames = max(1, expected_samples // self.n_fft)
        self.frames_per_col = max(1, -(-total_frames // max(1, columns)))
        self.cols: list[np.ndarray] = []
        self._acc = np.zeros(self.nbins, dtype=np.float64)
        self._n = 0
        self._carry = np.zeros((0, channels), dtype=np.int16)
        self._byte_carry = b""

    def feed_bytes(self, data: bytes) -> None:
        buf = self._byte_carry + data
        fb = 2 * self.channels
        usable = len(buf) - (len(buf) % fb)
        self._byte_carry = buf[usable:]
        if not usable:
            return
        pcm = np.frombuffer(buf[:usable], dtype="<i2").reshape(-1, self.channels)
        block = np.concatenate([self._carry, pcm]) if self._carry.size else pcm
        n_frames = block.shape[0] // self.n_fft
        self._carry = block[n_frames * self.n_fft :].copy()
        if n_frames == 0:
            return
        x = block[: n_frames * self.n_fft].reshape(n_frames, self.n_fft, self.channels)
        x = x.astype(np.float32).mean(axis=2) / 32768.0
        spec = sfft.rfft(x * self._win[None, :], axis=1)
        power = spec.real**2 + spec.imag**2
        for row in power:
            self._acc += row
            self._n += 1
            if self._n >= self.frames_per_col:
                self._flush()

    def _flush(self) -> None:
        if self._n:
            self.cols.append(10.0 * np.log10(self._acc / self._n + 1e-12))
        self._acc = np.zeros(self.nbins, dtype=np.float64)
        self._n = 0

    def matrix(self) -> np.ndarray | None:
        """(bins, columns) dB matrix, low frequencies first; None when nothing decoded."""
        self._flush()
        if not self.cols:
            return None
        return np.stack(self.cols, axis=1)


def _resample_rows(m: np.ndarray, rows: int) -> np.ndarray:
    """Average-pool / repeat frequency bins to ``rows`` image rows."""
    bins = m.shape[0]
    edges = np.linspace(0, bins, rows + 1).astype(int)
    out = np.empty((rows, m.shape[1]), dtype=np.float64)
    for r in range(rows):
        a, b = edges[r], max(edges[r] + 1, edges[r + 1])
        out[r] = m[a:b].max(axis=0)
    return out


def layout_labels(desired: list[int], height: int = LABEL_H) -> list[int]:
    """Push labels down until none overlaps the one above it; returns y per input label.

    A cutoff just above the A line (e.g. 21.1 kHz) or the squeezed tier lines of
    a hi-res file would otherwise print their labels on top of each other.
    """
    out = list(desired)
    last: int | None = None
    for i in sorted(range(len(desired)), key=lambda k: desired[k]):
        y = desired[i] if last is None else max(desired[i], last + height)
        out[i] = y
        last = y
    return out


def _font(size: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow < 10.1 has no size argument
        return ImageFont.load_default()


def render_png(
    m: np.ndarray,
    sample_rate: int,
    duration_s: float,
    *,
    cutoff_hz: float | None,
    title: str,
    subtitle: str,
) -> bytes:
    """Draw the dB matrix with frequency / time axes and the tier lines."""
    nyq = sample_rate / 2.0
    img_rows = _resample_rows(m, PLOT_H)[::-1]  # high frequencies on top
    top = float(np.percentile(img_rows, 99.9))
    norm = np.clip((img_rows - (top - RANGE_DB)) / RANGE_DB, 0.0, 1.0)
    idx = (norm * 255).astype(np.uint8)
    rgb = _LUT[idx]
    plot = Image.fromarray(rgb, mode="RGB").resize((PLOT_W, PLOT_H), Image.Resampling.BILINEAR)

    w = MARGIN_L + PLOT_W + MARGIN_R
    h = MARGIN_T + PLOT_H + MARGIN_B
    img = Image.new("RGB", (w, h), (14, 14, 18))
    img.paste(plot, (MARGIN_L, MARGIN_T))
    d = ImageDraw.Draw(img)
    f_small = _font(11)
    f_title = _font(13)

    def y_of(hz: float) -> int:
        return MARGIN_T + round((1.0 - min(hz, nyq) / nyq) * (PLOT_H - 1))

    # Frequency axis.
    step = 2000 if nyq <= 24000 else 5000 if nyq <= 50000 else 10000
    for hz in range(0, int(nyq) + 1, step):
        y = y_of(hz)
        d.line([(MARGIN_L - 4, y), (MARGIN_L, y)], fill=(150, 150, 160))
        d.text((4, y - 6), f"{hz / 1000:g}k", fill=(170, 170, 180), font=f_small)
    # Time axis.
    if duration_s > 0:
        t_step = 30 if duration_s <= 420 else 60 if duration_s <= 1200 else 300
        for t in range(0, int(duration_s) + 1, t_step):
            x = MARGIN_L + round(t / duration_s * (PLOT_W - 1))
            d.line([(x, MARGIN_T + PLOT_H), (x, MARGIN_T + PLOT_H + 4)], fill=(150, 150, 160))
            d.text(
                (x - 10, MARGIN_T + PLOT_H + 8),
                f"{t // 60}:{t % 60:02d}",
                fill=(170, 170, 180),
                font=f_small,
            )

    # Tier lines (D <= 17k, B >= 19k, A >= 20.5/21k) + the measured cutoff.
    lines = [
        (tiers.CUT_D_MAX, "D | C  17k", (248, 113, 113)),
        (tiers.CUT_B_MIN, "C | B  19k", (251, 191, 36)),
        (
            tiers.a_threshold(sample_rate),
            f"B | A  {tiers.a_threshold(sample_rate) / 1000:g}k",
            (74, 222, 128),
        ),
    ]
    x0, x1 = MARGIN_L, MARGIN_L + PLOT_W - 1
    labels: list[tuple[int, str, tuple[int, int, int]]] = []
    for hz, label, color in lines:
        if hz >= nyq:
            continue
        y = y_of(hz)
        for xs in range(x0, x1, 12):
            d.line([(xs, y), (min(xs + 6, x1), y)], fill=color, width=1)
        labels.append((y - 6, label, color))
    if cutoff_hz:
        y = y_of(cutoff_hz)
        d.line([(x0, y), (x1, y)], fill=(56, 189, 248), width=1)
        labels.append((y + 4, f"cutoff {cutoff_hz / 1000:.2f}k", (56, 189, 248)))
    placed = layout_labels([lab[0] for lab in labels])
    for ly, (_, text, color) in zip(placed, labels, strict=True):
        d.text((x1 + 8, ly), text, fill=color, font=f_small)

    d.text((MARGIN_L, 6), title[:110], fill=(235, 235, 240), font=f_title)
    d.text((x1 + 8, 6), subtitle[:24], fill=(170, 170, 180), font=f_small)
    d.rectangle([x0 - 1, MARGIN_T - 1, x1 + 1, MARGIN_T + PLOT_H], outline=(60, 60, 70))
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


_cache: OrderedDict[tuple[str, int, int], bytes] = OrderedDict()
_cache_lock = threading.Lock()


class SpectrogramError(RuntimeError):
    """The file cannot be decoded into a spectrogram."""


def spectrogram_png(path: str, *, title: str = "", subtitle: str = "") -> bytes:
    """PNG bytes of ``path``'s spectrogram (cached per file version). Read-only on the file."""
    sig = probe.file_signature(path)
    if sig is None:
        raise SpectrogramError("file missing")
    key = (path, sig[0], sig[1])
    with _cache_lock:
        hit = _cache.get(key)
        if hit is not None:
            _cache.move_to_end(key)
            return hit
    info = probe.ffprobe(path)
    if info.error or not info.sample_rate or not info.channels:
        raise SpectrogramError(info.error or "no audio stream")
    rate = min(info.sample_rate, probe.MAX_DECODE_RATE)
    out_ch = 1 if info.channels == 1 else 2
    expected = int((info.duration_s or 600.0) * rate)
    acc = SpectrogramAccumulator(rate, out_ch, expected, PLOT_W)
    d = probe.decode_profile(path, info.sample_rate, info.channels, on_pcm=acc.feed_bytes)
    if d.timed_out:  # a partial picture would be cached as the file's spectrogram
        raise SpectrogramError("decode timeout")
    m = acc.matrix()
    if m is None:
        raise SpectrogramError("decodes to no audio")
    analysis = spectrum.analyse_profile(d.profile, d.sample_rate)
    codec = info.codec or "?"
    kbps = f" {info.bitrate_kbps}k" if info.bitrate_kbps else ""
    png = render_png(
        m,
        rate,
        d.decoded_s,
        cutoff_hz=analysis.cutoff_hz,
        title=title or path,
        subtitle=subtitle or f"{codec}{kbps} {rate / 1000:g}k",
    )
    with _cache_lock:
        _cache[key] = png
        while len(_cache) > CACHE_SIZE:
            _cache.popitem(last=False)
    return png
