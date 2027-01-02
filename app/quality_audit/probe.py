"""File-side inputs of the quality audit: ffprobe facts, the lossy original, the PCM decode.

Read-only on audio. Every subprocess carries a timeout, runs without a console
window and at below-normal priority on Windows: the scan runs in the background
of a desktop app the user is working in.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO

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
#: Seconds between two looks at the stop flag and the decode deadline. The pipe
#: is read in its own thread, so an ffmpeg that stalls without writing (hung
#: network share, dying disk, cloud placeholder) cannot hold the worker.
POLL_S = 0.25
#: Chunks the pipe reader may run ahead of the spectrum (bounds the memory).
QUEUE_CHUNKS = 4
#: Wait for a killed ffmpeg to exit; one that cannot (stuck in kernel I/O) is
#: left behind, the worker moves on.
KILL_WAIT_S = 5.0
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

#: Extensions that settle lossless / lossy without a look into the file (is_lossy_file).
_LOSSLESS_EXTS = frozenset({".aiff", ".aif", ".wav", ".flac", ".alac"})
_LOSSY_EXTS = frozenset({".mp3", ".aac", ".ogg", ".opus", ".wma"})
#: MP4 containers hold AAC or Apple Lossless.
_MP4_EXTS = frozenset({".m4a", ".mp4"})
#: Sample entry names (stsd) of the lossless codecs an MP4 can hold.
_MP4_LOSSLESS = frozenset(
    {"alac", "fLaC", "lpcm", "sowt", "twos", "in24", "in32", "fl32", "fl64", "ipcm", "fpcm"}
)
#: Format tags of a WAV with lossless audio: PCM, float, A-law and mu-law (as in
#: is_lossless_codec), ALAC, FLAC. An extensible one names its tag in the sub format.
_WAV_LOSSLESS = frozenset({0x0001, 0x0003, 0x0006, 0x0007, 0x6C61, 0xF1AC})
_WAV_EXTENSIBLE = b"\xfe\xff"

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


def _mp4_boxes(f: BinaryIO, start: int, end: int) -> Iterator[tuple[bytes, int, int]]:
    """(name, body start, end) of the boxes between ``start`` and ``end``."""
    pos = start
    while pos + 8 <= end:
        f.seek(pos)
        length, name = struct.unpack(">I4s", f.read(8))
        head = 8
        if length == 1:
            length, head = struct.unpack(">Q", f.read(8))[0], 16
        elif length == 0:
            length = end - pos
        if length < head:
            return
        yield name, pos + head, min(pos + length, end)
        pos += length


def _mp4_find(f: BinaryIO, span: tuple[int, int], *names: bytes) -> tuple[int, int] | None:
    """Body of the first box at the path ``names`` below ``span``."""
    for name in names:
        hit = next(((s, e) for n, s, e in _mp4_boxes(f, *span) if n == name), None)
        if hit is None:
            return None
        span = hit
    return span


def mp4_audio_format(path: str) -> str | None:
    """Sample entry of an MP4's first audio track ("mp4a", "alac"); None when unreadable.

    Reads the box headers only: 849 files in 0.1 s, where mutagen walks every fragment of
    an HLS download (4-5 s) and ffprobe starts a process per file.
    """
    try:
        with open(path, "rb") as f:
            moov = _mp4_find(f, (0, os.fstat(f.fileno()).st_size), b"moov")
            for name, start, end in _mp4_boxes(f, *moov) if moov else ():
                if name != b"trak":
                    continue
                handler = _mp4_find(f, (start, end), b"mdia", b"hdlr")
                if handler is None:
                    continue
                f.seek(handler[0] + 8)  # version + flags, pre_defined
                if f.read(4) != b"soun":
                    continue
                stsd = _mp4_find(f, (start, end), b"mdia", b"minf", b"stbl", b"stsd")
                if stsd is None:
                    continue
                f.seek(stsd[0] + 12)  # version + flags, entry count, entry size
                return f.read(4).decode("latin-1") or None
    except (OSError, ValueError, struct.error) as e:
        logger.debug("quality: MP4 boxes not readable (%s)", type(e).__name__)
    return None


def find_chunk(f: BinaryIO, size: int, order: str, wanted: bytes) -> tuple[int, int] | None:
    """(start, length) of the chunk ``wanted`` in an AIFF (">") or WAV ("<") file."""
    pos = 12
    while pos + 8 <= size:
        f.seek(pos)
        name, length = struct.unpack(f"{order}4sI", f.read(8))
        if name == wanted:
            return pos + 8, min(length, size - pos - 8)
        pos += 8 + length + (length & 1)
    return None


def without_tags(f: BinaryIO, size: int) -> tuple[int, int]:
    """(start, end) of the file between ID3v2 in front and ID3v1 / APEv2 at the end.

    Nothing but tags: ``end`` is not behind ``start``.
    """
    start, end = 0, size
    while start + 10 <= end:
        f.seek(start)
        head = f.read(10)
        if head[:3] != b"ID3":
            break
        length = 0
        for b in head[6:10]:
            length = (length << 7) | (b & 0x7F)
        start += 10 + length + (10 if head[5] & 0x10 else 0)
    if end - start >= 128:
        f.seek(end - 128)
        if f.read(3) == b"TAG":
            end -= 128
    if end - start >= 32:
        f.seek(end - 32)
        foot = f.read(32)
        if foot[:8] == b"APETAGEX":
            length, _count, flags = struct.unpack("<III", foot[12:24])
            end -= length + (32 if flags & 0x80000000 else 0)
    return start, end


def _wav_is_lossy(f: BinaryIO) -> bool | None:
    """By the format tag of the ``fmt `` chunk; an MP3 that is only named ``.wav`` is lossy."""
    head = f.read(12)
    if head[:3] == b"ID3" or (len(head) > 1 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0):
        return True
    if head[:4] not in (b"RIFF", b"RF64") or head[8:] != b"WAVE":
        return None
    span = find_chunk(f, os.fstat(f.fileno()).st_size, "<", b"fmt ")
    if span is None:
        return None
    f.seek(span[0])
    fmt = f.read(min(span[1], 26))
    tag = fmt[24:26] if fmt[:2] == _WAV_EXTENSIBLE else fmt[:2]
    return int.from_bytes(tag, "little") not in _WAV_LOSSLESS if len(tag) == 2 else None


@dataclass(frozen=True)
class WavAudio:
    """What a ``.wav`` really holds."""

    lossy: bool
    audio_bytes: int  # without tags and cover
    byte_rate: int  # of the format chunk; 0 for an MP3 that is only named ``.wav``


def wav_audio(path: str) -> WavAudio | None:
    """Kind and amount of the audio in a ``.wav``; None when it holds none that can be read."""
    try:
        with open(path, "rb") as f:
            lossy = _wav_is_lossy(f)
            if lossy is None:
                return None
            size = os.fstat(f.fileno()).st_size
            f.seek(0)
            if f.read(4) not in (b"RIFF", b"RF64"):
                start, end = without_tags(f, size)
                return WavAudio(True, end - start, 0) if start < end else None
            fmt, data = (find_chunk(f, size, "<", name) for name in (b"fmt ", b"data"))
            if fmt is None or data is None:
                return None
            # 0: the writer never came back to fill in the size. The audio runs to the end.
            audio_bytes = data[1] or size - data[0]
            if audio_bytes <= 0:
                return None
            f.seek(fmt[0] + 8)
            byte_rate = int.from_bytes(f.read(4), "little")
    except (OSError, ValueError, struct.error) as e:
        logger.debug("quality: wav not readable (%s)", type(e).__name__)
        return None
    return WavAudio(lossy, audio_bytes, byte_rate) if byte_rate or lossy else None


def _ogg_is_lossy(f: BinaryIO) -> bool | None:
    """By the first packet of the first page: FLAC names itself, the rest is lossy."""
    head = f.read(27)
    if len(head) < 27 or head[:4] != b"OggS":
        return None
    f.seek(27 + head[26])  # behind the segment table
    return f.read(5) != b"\x7fFLAC"


def _by_header(path: str, look: Callable[[BinaryIO], bool | None], unknown: bool) -> bool:
    """``look`` at the start of ``path``; ``unknown`` when it cannot be read or tell."""
    try:
        with open(path, "rb") as f:
            found = look(f)
    except (OSError, ValueError, struct.error) as e:
        logger.debug("quality: header not readable (%s)", type(e).__name__)
        return unknown
    return unknown if found is None else found


def is_lossy_file(path: str) -> bool | None:
    """Whether ``path`` holds lossy audio; None for an extension that is no known audio.

    The one place that decides this for code going by the file name. Containers that hold
    both kinds are decided by the codec inside: ``.m4a`` / ``.mp4`` (AAC or ALAC; lossy when
    unreadable), ``.wav`` (PCM or e.g. MP3; lossless when unreadable), ``.ogg`` (Vorbis,
    Opus or FLAC; lossy when unreadable). The others hold one kind and are not opened.
    What a lossless file was made from is another question: ``origins``.
    """
    ext = os.path.splitext(path)[1].lower()
    if ext in _MP4_EXTS:
        return mp4_audio_format(path) not in _MP4_LOSSLESS
    if ext == ".wav":
        return _by_header(path, _wav_is_lossy, unknown=False)
    if ext == ".ogg":
        return _by_header(path, _ogg_is_lossy, unknown=True)
    if ext in _LOSSY_EXTS:
        return True
    return False if ext in _LOSSLESS_EXTS else None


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


def _run_ffprobe(cmd: list[str]) -> subprocess.CompletedProcess[bytes] | None:
    """Run ffprobe; None when it ran past FFPROBE_TIMEOUT_S and was killed.

    Not ``subprocess.run``: on a timeout it kills ffprobe and then waits, on Windows
    without a limit, until the pipes close. Behind a shim or a .cmd wrapper the real
    ffprobe is a child of the killed process and keeps them open until it ends: a 2 s
    timeout returned after 20 s (review PR #139) and held a scan stop or a spectrogram
    render slot that long. Here the pipes get POLL_S after the kill; readers still
    blocked on a child's pipe are left behind.
    """
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
        creationflags=_WIN_FLAGS,
    )
    try:
        out, err = proc.communicate(timeout=FFPROBE_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        _kill(proc)
        try:
            proc.communicate(timeout=POLL_S)
        except subprocess.TimeoutExpired:
            try:
                proc.wait(timeout=KILL_WAIT_S)
            except subprocess.TimeoutExpired:
                logger.warning("quality: ffprobe pid %s did not exit after kill", proc.pid)
        return None
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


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
        r = _run_ffprobe(cmd)
    except FileNotFoundError:
        return ProbeInfo(None, None, None, None, None, None, None, error="ffprobe-missing")
    except OSError as e:
        return ProbeInfo(None, None, None, None, None, None, None, error=f"ffprobe-os:{e.errno}")
    if r is None:
        return ProbeInfo(None, None, None, None, None, None, None, error="ffprobe-timeout")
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
    """LAME preset string from the Xing/LAME header ("-V 0", "-b 320"), when present.

    Optional: a file mutagen cannot read gives None, never an error. Its open errors
    and ID3 errors (ID3v2.5 -> ID3UnsupportedVersionError) are neither OSError nor
    ValueError; they used to end the whole measurement (review PR #139).
    """
    try:
        import mutagen
        from mutagen.mp3 import MP3
    except ImportError:
        return None
    try:
        info = MP3(path).info
    except (mutagen.MutagenError, OSError, ValueError) as e:
        logger.debug("quality: mutagen read failed (%s)", type(e).__name__)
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
    """Newest ``<stem><lossy-ext>.backup-<ts>`` sibling of a converted file, else None.

    ``listing`` outlives the files it names (a report's 300 s, a scan's to its end), so a
    name counts only while its file is there.
    """
    p = Path(path)
    prefix = p.stem.lower()
    found: list[tuple[str, str]] = []
    for name in listing.names(str(p.parent)):
        low = name.lower()
        if not low.startswith(prefix) or ".backup-" not in low:
            continue
        middle, _, stamp = low[len(prefix) :].partition(".backup-")
        if middle in LOSSY_SOURCE_EXTS:
            found.append((stamp, str(p.parent / name)))
    for _, original in sorted(found, key=lambda f: f[0], reverse=True):
        if file_signature(original) is not None:
            return original
    return None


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


def _kill(proc: subprocess.Popen[bytes]) -> None:
    try:
        proc.kill()
    except OSError as e:
        logger.debug("quality: ffmpeg kill failed (%s)", type(e).__name__)


def _reap(proc: subprocess.Popen[bytes], timeout: float) -> bool:
    """Wait for ``proc``, kill it once ``timeout`` has passed. False: it would not exit."""
    try:
        proc.wait(timeout=timeout)
        return True
    except subprocess.TimeoutExpired:
        pass
    _kill(proc)
    try:
        proc.wait(timeout=KILL_WAIT_S)
        return True
    except subprocess.TimeoutExpired:
        logger.warning("quality: ffmpeg pid %s did not exit after kill", proc.pid)
        return False


def decode_profile(
    path: str,
    sample_rate: int,
    channels: int,
    should_stop: Callable[[], bool] | None = None,
    on_pcm: Callable[[bytes], None] | None = None,
) -> DecodeResult:
    """Decode ``path`` to s16le through ffmpeg and accumulate its spectrum.

    ``channels`` > 2 is downmixed to stereo. ``should_stop`` and the
    DECODE_TIMEOUT_S deadline are checked every POLL_S, also while ffmpeg writes
    nothing; either one kills ffmpeg and returns ``stopped`` / ``timed_out``.
    ``on_pcm`` receives every raw chunk (the spectrogram renderer taps the same
    decode).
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

    t_err = threading.Thread(target=_drain_stderr, name="quality-decode-err", daemon=True)
    t_err.start()

    # A blocking pipe read would hide the stop flag and the deadline for as long as
    # ffmpeg writes nothing: it runs in its own thread, b"" marks the end of output.
    chunks: queue.Queue[bytes] = queue.Queue(maxsize=QUEUE_CHUNKS)
    abandoned = threading.Event()

    def _put(item: bytes) -> bool:
        while not abandoned.is_set():
            try:
                chunks.put(item, timeout=POLL_S)
                return True
            except queue.Full:
                continue
        return False

    def _read_stdout() -> None:
        assert proc.stdout is not None
        try:
            while True:
                data = proc.stdout.read(READ_CHUNK)
                if not data or not _put(data):
                    return
        except (OSError, ValueError) as e:
            logger.debug("quality: decode pipe read ended (%s)", type(e).__name__)
        finally:
            # This reader is the pipe's only user. Closed, a decoder that outlived the kill
            # (the real ffmpeg behind a shim / .cmd wrapper) fails its next write and exits.
            # Left open, it blocked on the full pipe for good and kept the audio file open:
            # rename -> WinError 32 a minute after a stop (review PR #139).
            try:
                proc.stdout.close()
            except OSError as e:
                logger.debug("quality: decode pipe close failed (%s)", type(e).__name__)
            _put(b"")

    t_out = threading.Thread(target=_read_stdout, name="quality-decode-out", daemon=True)
    t_out.start()

    finished = stopped = timed_out = False
    deadline = started + DECODE_TIMEOUT_S
    try:
        while True:
            try:
                data = chunks.get(timeout=POLL_S)
            except queue.Empty:
                data = None
            if data == b"":
                finished = True
                break
            if data:
                acc.feed_bytes(data)
                if on_pcm is not None:
                    on_pcm(data)
            if should_stop is not None and should_stop():
                stopped = True
                break
            if time.monotonic() > deadline:
                timed_out = True
                break
    finally:
        abandoned.set()
        if not finished:
            _kill(proc)
        exited = _reap(proc, 10.0 if finished else KILL_WAIT_S)
        # A killed decode's output is thrown away, and its pipes can outlive the kill:
        # behind a shim or a .cmd wrapper the real decoder can be a child process that
        # still holds them. Waiting KILL_WAIT_S per reader then held Stop and the
        # timeout 10 s longer (review PR #139 repro with a .cmd decoder).
        join_s = (KILL_WAIT_S if finished else POLL_S) if exited else 0.0
        t_out.join(timeout=join_s)
        t_err.join(timeout=join_s)

    err = b"".join(list(err_chunks)).decode("utf-8", errors="replace").strip()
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
