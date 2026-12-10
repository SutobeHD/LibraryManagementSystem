"""File-side inputs of the quality audit: ffprobe facts, the lossy original, the PCM decode.

Read-only on audio. Every subprocess carries a timeout, runs without a console
window and at below-normal priority on Windows: the scan runs in the background
of a desktop app the user is working in.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app import ffmpeg_resolver

if TYPE_CHECKING:
    from .spectrum import PcmStats

logger = logging.getLogger("QUALITY_AUDIT")

FFPROBE_TIMEOUT_S = 30
#: Whole-file decode budget. A 2-hour mix decodes in well under a minute; a
#: decode still running after this is a hung binary or a dying disk.
DECODE_TIMEOUT_S = 600
#: Pipe read size (bytes). ~1.5 s of 48 kHz stereo s16.
READ_CHUNK = 1 << 18
#: Highest rate decoded natively; DSD and other exotic rates are resampled to it.
MAX_DECODE_RATE = 192000
#: Characters of ffmpeg's error output kept per track.
MAX_ERROR_TEXT = 400

#: Lossy codecs (ffprobe codec_name). Everything not listed here and not lossless
#: is treated as lossy with MP3-style thresholds (see tiers.py).
LOSSLESS_CODECS = frozenset(
    {
        "flac",
        "alac",
        "wavpack",
        "ape",
        "tta",
        "tak",
        "mlp",
        "truehd",
        "wmalossless",
        "shorten",
        "als",
        "ralf",
    }
)

#: Extensions the format converter (app/library_format_swap.py) leaves behind as
#: ``<stem><ext>.backup-<ts>`` next to the converted file.
LOSSY_SOURCE_EXTS = (".m4a", ".mp3", ".aac", ".ogg", ".opus", ".wma", ".mp4")

_WIN_FLAGS = 0
if sys.platform == "win32":
    # CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS
    _WIN_FLAGS = 0x08000000 | 0x00004000


#: Exit codes of a tool that never ran or was ended from outside - a machine
#: problem, not a property of the file. Windows: 0xC0000142 DLL init failed (the
#: process could not start; PC run 2026-12-07: 56 files stored as undecodable),
#: 0x40010004 terminated by a debugger / job object (2 decodes cut short ->
#: "truncated"), 0xC000013A Ctrl+C. POSIX: negative = killed by a signal.
_TOOL_FAILURE_RC = frozenset({0xC0000142, 0x40010004, 0xC000013A})
#: ProbeInfo.error values that come from the tool, never from the file.
_TOOL_ERRORS = ("ffprobe-missing", "ffprobe-os:", "ffprobe-failed(")


def tool_failed(returncode: int | None) -> bool:
    """True when ffprobe / ffmpeg did not run to its own end (see _TOOL_FAILURE_RC)."""
    if returncode is None:
        return False
    return returncode < 0 or (returncode & 0xFFFFFFFF) in _TOOL_FAILURE_RC


def is_tool_error(error: str | None) -> bool:
    """True for a probe error that says nothing about the file (tool missing / not started)."""
    return bool(error) and str(error).startswith(_TOOL_ERRORS)


def is_lossless_codec(codec: str | None) -> bool:
    c = (codec or "").lower()
    return c in LOSSLESS_CODECS or c.startswith("pcm_") or c.startswith("dsd_")


@dataclass(frozen=True)
class ProbeInfo:
    """ffprobe facts of the first audio stream (None = unknown)."""

    codec: str | None
    container: str | None
    sample_rate: int | None
    channels: int | None
    bits: int | None
    bitrate_kbps: int | None  # stream bit_rate, else container bit_rate
    duration_s: float | None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> ProbeInfo | None:
        if not d:
            return None
        return cls(**{k: d.get(k) for k in cls.__dataclass_fields__})


def _int_or_none(v: Any) -> int | None:
    try:
        i = int(v)
    except (TypeError, ValueError):
        return None
    return i if i > 0 else None


def ffprobe(path: str) -> ProbeInfo:
    """Probe ``path``. Never raises; failures come back in ``error``."""
    binary = ffmpeg_resolver.resolve_ffprobe()
    cmd = [
        binary,
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        "-select_streams",
        "a:0",
        path,
    ]
    try:
        r = subprocess.run(
            cmd, capture_output=True, timeout=FFPROBE_TIMEOUT_S, creationflags=_WIN_FLAGS
        )
    except FileNotFoundError:
        return ProbeInfo(None, None, None, None, None, None, None, error="ffprobe-missing")
    except subprocess.TimeoutExpired:
        return ProbeInfo(None, None, None, None, None, None, None, error="ffprobe-timeout")
    except OSError as e:
        return ProbeInfo(None, None, None, None, None, None, None, error=f"ffprobe-os:{e.errno}")
    try:
        data = json.loads((r.stdout or b"").decode("utf-8", errors="replace") or "{}")
    except json.JSONDecodeError:
        data = {}
    streams = data.get("streams") or []
    fmt = data.get("format") or {}
    if not streams and tool_failed(r.returncode):
        return ProbeInfo(
            None, None, None, None, None, None, None, error=f"ffprobe-failed(rc={r.returncode})"
        )
    if not streams:
        err = (r.stderr or b"").decode("utf-8", errors="replace").strip()[:MAX_ERROR_TEXT]
        return ProbeInfo(
            None,
            fmt.get("format_name"),
            None,
            None,
            None,
            None,
            None,
            error=err or f"no-audio-stream(rc={r.returncode})",
        )
    s = streams[0]
    br = _int_or_none(s.get("bit_rate")) or _int_or_none(fmt.get("bit_rate"))
    try:
        duration = float(fmt.get("duration") or s.get("duration") or 0) or None
    except (TypeError, ValueError):
        duration = None
    return ProbeInfo(
        codec=(s.get("codec_name") or None),
        container=(fmt.get("format_name") or None),
        sample_rate=_int_or_none(s.get("sample_rate")),
        channels=_int_or_none(s.get("channels")),
        bits=_int_or_none(s.get("bits_per_raw_sample")) or _int_or_none(s.get("bits_per_sample")),
        bitrate_kbps=None if br is None else round(br / 1000),
        duration_s=duration,
    )


def mp3_encoder_settings(path: str) -> str | None:
    """LAME preset string from the Xing/LAME header ("-V 0", "-b 320"), when present."""
    try:
        from mutagen.mp3 import MP3, HeaderNotFoundError

        info = MP3(path).info
    except (ImportError, OSError, ValueError) as e:
        logger.debug("quality: mutagen read failed (%s)", type(e).__name__)
        return None
    except HeaderNotFoundError:
        return None
    settings = getattr(info, "encoder_settings", "") or ""
    return settings.strip() or None


class DirListingCache:
    """``os.listdir`` per directory, memoised for one scan / report pass."""

    def __init__(self) -> None:
        self._cache: dict[str, list[str]] = {}
        self._lock = threading.Lock()

    def names(self, directory: str) -> list[str]:
        with self._lock:
            hit = self._cache.get(directory)
        if hit is not None:
            return hit
        try:
            names = os.listdir(directory)
        except OSError:
            names = []
        with self._lock:
            self._cache[directory] = names
        return names


def find_lossy_original(path: str, listing: DirListingCache) -> str | None:
    """Newest ``<stem><lossy-ext>.backup-<ts>`` sibling of a converted file, else None."""
    p = Path(path)
    prefix = p.stem.lower()
    best: tuple[str, str] | None = None
    for name in listing.names(str(p.parent)):
        low = name.lower()
        if not low.startswith(prefix) or ".backup-" not in low:
            continue
        middle, _, stamp = low[len(prefix) :].partition(".backup-")
        if middle not in LOSSY_SOURCE_EXTS:
            continue
        if best is None or stamp > best[0]:
            best = (stamp, name)
    return None if best is None else str(p.parent / best[1])


@dataclass(frozen=True)
class DecodeResult:
    """One full decode of a file: profile + PCM statistics + what ffmpeg complained about."""

    profile: Any  # np.ndarray | None (kept untyped: dataclass stays importable w/o numpy typing)
    n_fft: int
    sample_rate: int
    channels: int
    stats: PcmStats | None
    decoded_s: float
    error_lines: int
    error_text: str | None
    returncode: int | None
    stopped: bool  # killed because the scan was stopped
    timed_out: bool
    elapsed_s: float


def _decode_rate(sample_rate: int) -> int:
    return min(sample_rate, MAX_DECODE_RATE)


def decode_profile(
    path: str,
    sample_rate: int,
    channels: int,
    should_stop: Callable[[], bool] | None = None,
    on_pcm: Callable[[bytes], None] | None = None,
) -> DecodeResult:
    """Decode ``path`` to s16le through ffmpeg and accumulate its spectrum.

    ``channels`` > 2 is downmixed to stereo. ``should_stop`` is polled between
    reads; a True answer kills ffmpeg and returns ``stopped=True``. ``on_pcm``
    receives every raw chunk (the spectrogram renderer taps the same decode).
    """
    # numpy + scipy load with the first decode, not when app.main imports the router.
    from .spectrum import SpectrumAccumulator

    started = time.monotonic()
    rate = _decode_rate(sample_rate)
    out_ch = 1 if channels == 1 else 2
    acc = SpectrumAccumulator(rate, out_ch)
    resolved = ffmpeg_resolver.resolve_for_encoder("pcm_s16le")
    binary = resolved.binary or "ffmpeg"
    cmd = [binary, "-hide_banner", "-nostdin", "-v", "error", "-i", path]
    cmd += ["-map", "0:a:0", "-vn", "-sn", "-dn", "-ac", str(out_ch)]
    if rate != sample_rate:
        cmd += ["-ar", str(rate)]
    cmd += ["-f", "s16le", "-acodec", "pcm_s16le", "pipe:1"]
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            creationflags=_WIN_FLAGS,
        )
    except OSError as e:
        return DecodeResult(
            None,
            acc.n_fft,
            rate,
            out_ch,
            None,
            0.0,
            1,
            f"ffmpeg-start:{e}",
            None,
            False,
            False,
            0.0,
        )

    err_chunks: list[bytes] = []

    def _drain_stderr() -> None:
        assert proc.stderr is not None
        for line in proc.stderr:
            if sum(len(c) for c in err_chunks) < 64_000:
                err_chunks.append(line)

    t_err = threading.Thread(target=_drain_stderr, daemon=True)
    t_err.start()

    stopped = False
    timed_out = False
    assert proc.stdout is not None
    try:
        while True:
            if should_stop is not None and should_stop():
                stopped = True
                break
            if time.monotonic() - started > DECODE_TIMEOUT_S:
                timed_out = True
                break
            data = proc.stdout.read(READ_CHUNK)
            if not data:
                break
            acc.feed_bytes(data)
            if on_pcm is not None:
                on_pcm(data)
    finally:
        if stopped or timed_out:
            proc.kill()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)
        t_err.join(timeout=5)

    err = b"".join(err_chunks).decode("utf-8", errors="replace").strip()
    lines = [ln for ln in err.splitlines() if ln.strip()]
    profile, _ = acc.profile()
    return DecodeResult(
        profile=profile,
        n_fft=acc.n_fft,
        sample_rate=rate,
        channels=out_ch,
        stats=acc.stats(),
        decoded_s=acc.samples / float(rate),
        error_lines=len(lines),
        error_text=(err[:MAX_ERROR_TEXT] or None),
        returncode=proc.returncode,
        stopped=stopped,
        timed_out=timed_out,
        elapsed_s=time.monotonic() - started,
    )


def file_signature(path: str) -> tuple[int, int] | None:
    """(size, mtime_ns) or None when the file is gone / unreadable."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return int(st.st_size), int(st.st_mtime_ns)
