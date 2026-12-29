"""Mix a Studio edit the way the browser's WAV export does, and name exports safely.

``AudioEngine.render_segment`` only glued cuts together: gaps, region gain, speed and the
``.rbep`` volume steps were lost in MP3 and FLAC. The reference for all of it is
``renderTimeline`` in ``frontend/src/audio/DawEngine.js``. A request that sends none of the
timeline fields gets no plan (:func:`build_plan` returns None) and is cut as before.

Sources are decoded to 16-bit like in the cut-list path, so parts of an MP3 above full
scale are clipped before the gain; the browser clips them after it.
"""

from __future__ import annotations

import itertools
import logging
import math
import os
import subprocess
import wave
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO, NamedTuple

from pydantic import BaseModel, ConfigDict

from .config import FFMPEG_BIN

# numpy is loaded by the first render: app.main imports this module at every start.
if TYPE_CHECKING:
    import numpy as np

logger = logging.getLogger(__name__)

SAMPLE_RATE = 44100
CHANNELS = 2
_FRAME_BYTES = 2 * CHANNELS
_FULL_SCALE = 32768.0

#: One ffmpeg call of a timeline render. The dialog itself waits without a limit, so a
#: call that hangs has to end here. Cuts without a timeline use ``cut_timeout_s``.
FFMPEG_TIMEOUT_S = 180
#: Longest edit. The encoders hold the PCM in memory (4 h = 2.5 GB).
MAX_TIMELINE_S = 4 * 3600.0
#: Highest position inside a source file.
MAX_SOURCE_S = 24 * 3600.0
MAX_GAIN = 100.0  # +40 dB
MAX_VOLUME = 2.0  # renderTimeline clamps the volume steps to 0..2

_BLOCK_FRAMES = 1 << 16
_READ_FRAMES = 1 << 20

TIMELINE_FIELDS = ("timeline_start", "duration", "gain")


class RenderCut(BaseModel):
    """One entry of ``cuts``. All other keys (start, end, src, type, ...) pass through."""

    model_config = ConfigDict(extra="allow")

    timeline_start: float | None = None  # seconds; left out = right after the cut before
    duration: float | None = None  # seconds on the timeline; left out = end - start
    gain: float | None = None


class VolumeStep(BaseModel):
    """From ``start_sec`` on, the whole edit plays at ``vol`` (until the next step)."""

    start_sec: float
    vol: float


class Region(NamedTuple):
    src: str
    source_start: float
    source_end: float
    timeline_start: float
    duration: float
    gain: float


class TimelinePlan(NamedTuple):
    regions: list[Region]
    volume: list[tuple[float, float]]  # (second, factor), sorted by time
    length_s: float


def _number(values: Mapping[str, Any], key: str, what: str, high: float) -> float:
    value = values.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{what}: {key} must be a number.")
    if not 0 <= value <= high:  # NaN fails this too
        raise ValueError(f"{what}: {key} must be between 0 and {high:g}.")
    return float(value)


def build_plan(
    cuts: Sequence[Mapping[str, Any]],
    volume: Sequence[Mapping[str, Any]],
    source_path: str,
) -> TimelinePlan | None:
    """Checked timeline of a request, or None when it uses no timeline field at all.

    Raises ``ValueError`` with a sentence for the user when a value is out of range.
    """
    if not volume and not any(c.get(f) is not None for c in cuts for f in TIMELINE_FIELDS):
        return None

    regions: list[Region] = []
    cursor = 0.0
    for i, cut in enumerate(cuts, start=1):
        what = f"Region {i}"
        if cut.get("type") in ("insert", "delete", "cut"):
            raise ValueError(f"{what}: insert and delete cuts cannot be placed on a timeline.")
        start = _number(cut, "start", what, MAX_SOURCE_S)
        end = _number(cut, "end", what, MAX_SOURCE_S)

        def _optional(key: str, default: float, high: float, cut=cut, what=what) -> float:
            return default if cut.get(key) is None else _number(cut, key, what, high)

        at = _optional("timeline_start", cursor, MAX_TIMELINE_S)
        duration = _optional("duration", max(0.0, end - start), MAX_TIMELINE_S)
        gain = _optional("gain", 1.0, MAX_GAIN)
        cursor = at + duration
        if cursor > MAX_TIMELINE_S:
            raise ValueError(
                f"The edit is longer than {MAX_TIMELINE_S / 3600:g} hours and cannot be exported."
            )
        if end <= start or duration <= 0:
            logger.warning("op=timeline_plan region=%d has no length, skipped", i)
            continue
        regions.append(Region(str(cut.get("src") or source_path), start, end, at, duration, gain))
    if not regions:
        raise ValueError("The edit has no region with a length.")

    steps = [
        (
            _number(step, "start_sec", f"Volume step {i}", MAX_SOURCE_S),
            min(MAX_VOLUME, _number(step, "vol", f"Volume step {i}", math.inf)),
        )
        for i, step in enumerate(volume, start=1)
    ]
    # Stable: of two steps at the same time the later one wins, as in Web Audio
    steps.sort(key=lambda s: s[0])
    return TimelinePlan(regions, steps, max(r.timeline_start + r.duration for r in regions))


class _Source:
    """A decoded source: raw 44.1 kHz stereo 16-bit, silent outside its length."""

    def __init__(self, handle: BinaryIO, size: int) -> None:
        self._handle = handle
        self.frames = size // _FRAME_BYTES

    def read(self, first: int, count: int) -> np.ndarray:
        import numpy as np

        out = np.zeros((count, CHANNELS), dtype=np.float32)
        have = min(count, self.frames - first)
        if have > 0:
            self._handle.seek(first * _FRAME_BYTES)
            raw = np.frombuffer(self._handle.read(have * _FRAME_BYTES), dtype="<i2")
            out[:have] = raw.reshape(-1, CHANNELS) / np.float32(_FULL_SCALE)
        return out

    def stretched(self, position: float, rate: float, first: int, count: int) -> np.ndarray:
        """``count`` output frames from output frame ``first`` on, read at ``rate``.

        Linear interpolation, pitch follows speed: what an AudioBufferSourceNode does.
        """
        import numpy as np

        out = np.zeros((count, CHANNELS), dtype=np.float32)
        step = max(1, int(_READ_FRAMES / rate))
        for done in range(0, count, step):
            n = min(step, count - done)
            pos = position + (first + done + np.arange(n, dtype=np.float64)) * rate
            base = np.floor(pos).astype(np.int64)
            origin = int(base[0])
            if origin >= self.frames:
                break
            data = self.read(origin, int(base[-1]) - origin + 2)
            frac = (pos - base).astype(np.float32)[:, None]
            base -= origin
            out[done : done + n] = data[base] * (1 - frac) + data[base + 1] * frac
        return out


def _decode(src: str, until_s: float, out: Path) -> None:
    cmd = [FFMPEG_BIN, "-y", "-i", src, "-t", str(until_s), "-vn", "-map", "0:a:0"]
    cmd += ["-ar", str(SAMPLE_RATE), "-ac", str(CHANNELS), "-c:a", "pcm_s16le"]
    cmd += ["-f", "s16le", str(out)]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=FFMPEG_TIMEOUT_S)
    except subprocess.TimeoutExpired as e:
        logger.error("op=timeline_decode src=%s stopped after %d s", src, FFMPEG_TIMEOUT_S)
        raise RuntimeError(
            f"FFmpeg took too long and was stopped after {FFMPEG_TIMEOUT_S} s"
        ) from e
    if result.returncode != 0:
        logger.error("op=timeline_decode src=%s rc=%d: %s", src, result.returncode, result.stderr)
        raise RuntimeError(f"FFmpeg could not read {Path(src).name}: {result.stderr[-300:]}")


def _frame(seconds: float) -> int:
    return round(seconds * SAMPLE_RATE)


def mix_to_wav(
    plan: TimelinePlan,
    work: Path,
    *,
    fade_in: bool = False,
    fade_out: bool = False,
) -> Path:
    """Render ``plan`` to a 16-bit WAV inside ``work``; the caller deletes ``work``."""
    import numpy as np

    until: dict[str, float] = {}
    for r in plan.regions:
        until[r.src] = max(until.get(r.src, 0.0), r.source_end)
    total = math.ceil(plan.length_s * SAMPLE_RATE - 1e-6)  # 15.5 s must not gain a frame
    out_path = work / "mix.wav"
    handles: list[BinaryIO] = []
    try:
        sources: dict[str, _Source] = {}
        for i, (src, end) in enumerate(until.items()):
            raw = work / f"source_{i}.pcm"
            _decode(src, end + 1.0, raw)  # a little more: interpolation reads one ahead
            handle = raw.open("rb")
            handles.append(handle)
            sources[src] = _Source(handle, raw.stat().st_size)
        with wave.open(str(out_path), "wb") as out:
            out.setnchannels(CHANNELS)
            out.setsampwidth(2)
            out.setframerate(SAMPLE_RATE)
            for a in range(0, total, _BLOCK_FRAMES):
                block = _mix_block(plan, sources, a, min(total, a + _BLOCK_FRAMES))
                if fade_in or fade_out:
                    block *= _fade(a, len(block), total, fade_in, fade_out)
                pcm = np.clip(np.rint(block * _FULL_SCALE), -32768, 32767).astype("<i2")
                out.writeframes(pcm.tobytes())
    finally:
        for handle in handles:
            handle.close()
    logger.info(
        "op=timeline_mix regions=%d volume_steps=%d frames=%d",
        len(plan.regions),
        len(plan.volume),
        total,
    )
    return out_path


def _mix_block(plan: TimelinePlan, sources: dict[str, _Source], a: int, b: int) -> np.ndarray:
    """Output frames ``a``..``b``: every region that plays there, summed."""
    import numpy as np

    block = np.zeros((b - a, CHANNELS), dtype=np.float32)
    for r in plan.regions:
        # Both edges are rounded, so regions that touch leave neither gap nor overlap
        first, last = _frame(r.timeline_start), _frame(r.timeline_start + r.duration)
        lo, hi = max(a, first), min(b, last)
        if lo >= hi:
            continue
        source, rate = sources[r.src], (r.source_end - r.source_start) / r.duration
        # Less than half a frame of drift over the region is rounding, not a speed change
        if abs(rate - 1.0) * (last - first) < 0.5:
            audio = source.read(_frame(r.source_start) + lo - first, hi - lo)
        else:
            audio = source.stretched(r.source_start * SAMPLE_RATE, rate, lo - first, hi - lo)
        block[lo - a : hi - a] += audio * np.float32(r.gain)
    if plan.volume:
        starts = [_frame(t) for t, _ in plan.volume]
        factors = np.array([1.0, *(v for _, v in plan.volume)], dtype=np.float32)
        block *= factors[np.searchsorted(starts, np.arange(a, b), side="right")][:, None]
    return block


def _fade(a: int, count: int, total: int, fade_in: bool, fade_out: bool) -> np.ndarray:
    """Linear ramp over the first and last second of the edit."""
    import numpy as np

    # float64: float32 cannot count past frame 2^24 (380 s), the ramp would stand still
    at = np.arange(a, a + count, dtype=np.float64)
    ramp = np.ones(count)
    if fade_in:
        ramp *= np.clip(at / SAMPLE_RATE, 0, 1)
    if fade_out:
        ramp *= np.clip((total - at) / SAMPLE_RATE, 0, 1)
    return ramp.astype(np.float32)[:, None]


def publish(tmp: Path, wanted: Path, taken: Callable[[Path], bool] = lambda _p: False) -> Path:
    """Move ``tmp`` to ``wanted`` or the next free "name (2)"; never replaces a file.

    ``taken`` names paths that are not free although no file is there. The name is claimed
    by creating it exclusively, so two exports that end together get two names.
    """
    for n in itertools.count(1):
        target = wanted if n == 1 else wanted.with_name(f"{wanted.stem} ({n}){wanted.suffix}")
        if taken(target):
            continue
        try:
            target.open("xb").close()
        except FileExistsError:
            continue
        except PermissionError:  # Windows: a folder of that name
            if target.is_dir():
                continue
            raise
        try:
            os.replace(tmp, target)
        except OSError:
            target.unlink(missing_ok=True)
            raise
        return target
    raise AssertionError("unreachable")
