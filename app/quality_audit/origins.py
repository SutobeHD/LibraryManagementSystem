"""Lossy origins: what a converted file was before the conversion.

An AIFF made from an MP3 looks lossless to ffprobe, and the spectrum cannot always
tell (AAC 256 reaches 20 kHz). So the format converter records the lossy source (codec +
kbps) of every file it writes, and the report and the scan record the original they find
beside a file converted earlier (``<stem>.m4a.backup-<ts>``): deleting that backup no
longer turns the file into tier A. Kept in the audit's own store (``store.py``), never in
``master.db`` and never in the file's tags.

A record belongs to the audio, not to the path. ``audio_digest`` samples the audio
payload without the tags, so the record survives a tag write and a rename, and ends when
other audio (a purchased lossless file) takes the path. Such a row stays with
``codec = NULL``: without it the backup still lying there would claim the new file again.
"""

from __future__ import annotations

import hashlib
import logging
import os
import sqlite3
import struct
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

from . import probe, store, tiers

logger = logging.getLogger("QUALITY_AUDIT")

#: Codec of a lossy source ffprobe cannot read, by extension.
_EXT_CODEC = {
    ".mp3": "mp3",
    ".m4a": "aac",
    ".mp4": "aac",
    ".aac": "aac",
    ".ogg": "vorbis",
    ".opus": "opus",
    ".wma": "wmav2",
}
_LOSSLESS_CONTAINERS = (".aif", ".aiff", ".wav", ".flac")
_pin_lock = threading.Lock()

#: The digest reads this many windows spread over the audio, not the whole file.
_WINDOWS = 8
_WINDOW_BYTES = 8192
#: Seconds one report may spend on opening files: a digest takes ~10 ms for a file that is
#: not in the OS cache (PC 2026-12-18), 0.4 ms else, the tags of an original ~3.5 ms (past
#: the budget its rate goes by the whole size, until the scan measures it). Reports only check changed files; a record the report
#: writes itself gets its digest from ``pin()`` and is taken at its word until then.
DIGEST_BUDGET_S = 1.0
#: Seconds one ``pin()`` run may take; the next report's run goes on from there.
PIN_BUDGET_S = 120.0


@dataclass(frozen=True)
class Origin:
    """The lossy file the audio once was. ``kbps`` None = unknown (rated D)."""

    codec: str
    kbps: int | None
    name: str = ""

    @property
    def tier(self) -> str:
        return tiers.lossy_tier(self.codec, self.kbps)

    def to_dict(self) -> dict[str, Any]:
        return {"codec": self.codec, "kbps": self.kbps, "name": self.name}


def worst(*origins: Origin | None) -> Origin | None:
    """The lossy step that limits the audio: lowest tier, then lowest bitrate."""
    known = [o for o in origins if o is not None]
    if not known:
        return None
    return max(known, key=lambda o: (tiers.RANK[o.tier], -(o.kbps or 0)))


# ── audio identity ───────────────────────────────────────────────────────────


def _flac_frames(f: BinaryIO, size: int, start: int) -> tuple[int, int] | None:
    pos = start + 4
    while pos + 4 <= size:
        f.seek(pos)
        head = f.read(4)
        pos += 4 + int.from_bytes(head[1:4], "big")
        if head[0] & 0x80:  # last metadata block
            return pos, size - pos
    return None


def _mdat(f: BinaryIO, size: int) -> tuple[int, int] | None:
    pos, best = 0, None
    while pos + 8 <= size:
        f.seek(pos)
        length, name = struct.unpack(">I4s", f.read(8))
        head = 8
        if length == 1:
            length, head = struct.unpack(">Q", f.read(8))[0], 16
        elif length == 0:
            length = size - pos
        if length < head:
            break
        span = (pos + head, min(length, size - pos) - head)
        if name == b"mdat" and (best is None or span[1] > best[1]):
            best = span
        pos += length
    return best


def _audio_span(f: BinaryIO, size: int) -> tuple[int, int]:
    """(start, length) of the audio payload; a container it cannot walk counts whole."""
    f.seek(0)
    magic = f.read(12)
    span: tuple[int, int] | None = None
    if magic[:4] == b"FORM":
        span = probe.find_chunk(f, size, ">", b"SSND")
    elif magic[:4] == b"RIFF":
        span = probe.find_chunk(f, size, "<", b"data")
    elif magic[4:8] == b"ftyp":
        span = _mdat(f, size)
    if span is None:
        start, end = probe.without_tags(f, size)
        if start >= end:
            return 0, size
        f.seek(start)
        span = _flac_frames(f, end, start) if f.read(4) == b"fLaC" else (start, end - start)
    return span if span is not None and span[1] > 0 else (0, size)


def audio_digest(path: str) -> str | None:
    """Identity of the audio in ``path``, tags left out; None when it cannot be read.

    Length of the payload plus 8 windows of 8 KiB spread over it, not the whole file.
    Two decodes of different sources never agree in all of them; the same file with
    other tags always does.
    """
    try:
        with open(path, "rb") as f:
            size = os.fstat(f.fileno()).st_size
            start, length = _audio_span(f, size)
            h = hashlib.sha256(str(length).encode())
            step = max(0, length - _WINDOW_BYTES) / (_WINDOWS - 1)
            for i in range(_WINDOWS):
                f.seek(start + int(i * step))
                h.update(f.read(min(_WINDOW_BYTES, length)))
    except (OSError, struct.error) as e:
        logger.debug("origins: no digest (%s)", type(e).__name__)
        return None
    return h.hexdigest()[:32]


Row = dict[str, Any]
Signature = tuple[int, int]
DigestOf = Callable[[str], "str | None"]


def _row(
    path: str, track_id: str | None, sig: Signature, origin: Origin | None, digest: str | None
) -> Row:
    return {
        "path": store.path_key(path),
        "track_id": track_id or None,
        "size": sig[0],
        "mtime_ns": sig[1],
        "codec": origin.codec if origin else None,
        "kbps": origin.kbps if origin else None,
        "name": origin.name if origin else "",
        "digest": digest,
    }


def _origin(row: Row | None) -> Origin | None:
    if row is None or not row["codec"]:
        return None
    return Origin(row["codec"], row["kbps"], row["name"])


def _from_source(source: dict[str, Any] | None) -> Origin | None:
    """The origin in a measurement's ``source`` (the original found beside the file)."""
    info = probe.ProbeInfo.from_dict((source or {}).get("probe"))
    if source is None or info is None or not info.codec or probe.is_lossless_codec(info.codec):
        return None
    return Origin(info.codec, info.bitrate_kbps, str(source.get("name") or ""))


def _same_audio(path: str, sig: Signature, row: Row, digest_of: DigestOf) -> bool | None:
    """Whether ``path`` holds the audio ``row`` was written for; None = not checked now.

    A row without a digest cannot tell and counts as yes: a converted file must never
    pass as lossless, the reverse the user can overrule.
    """
    if (row["size"], row["mtime_ns"]) == sig or row["digest"] is None:
        return True
    digest = digest_of(path)
    return None if digest is None else digest == row["digest"]


def _unproven(sig: Signature, row: Row) -> bool:
    """The file changed before its record got a digest: same audio or not, nothing tells."""
    return row["digest"] is None and (row["size"], row["mtime_ns"]) != sig


# ── the converter's side ─────────────────────────────────────────────────────


def of_file(path: str) -> Origin | None:
    """The lossy origin a copy of ``path``'s audio inherits; None when it has none.

    The worst step counts, however many followed it.
    """
    return worst(*_steps(path))


def lowest_kbps(path: str) -> int | None:
    """The lowest bitrate among ``path``'s lossy steps: more is wasted on a new encode.

    Not the worst step's: an MP3 224 (tier C) made from an AAC 192 (tier B) holds 192.
    None when no step has a known bitrate.
    """
    return min((o.kbps for o in _steps(path) if o is not None and o.kbps), default=None)


def _steps(path: str) -> tuple[Origin | None, ...]:
    """The file itself when it is lossy, and what it was converted from: its record, else a
    ``.backup-<ts>`` original beside it."""
    info = probe.ffprobe(path)
    name, ext = Path(path).name, Path(path).suffix.lower()
    own: Origin | None = None
    if info.codec and not info.error:
        if not probe.is_lossless_codec(info.codec):
            own = Origin(info.codec, info.bitrate_kbps, name)
    elif ext in _EXT_CODEC:
        own = Origin(_EXT_CODEC[ext], None, name)
    sig = probe.file_signature(path)
    try:
        row = store.get_origin(store.path_key(path))
    except (sqlite3.Error, OSError) as e:
        logger.warning("origins: store not readable err=%s", e)
        row = None
    if row is not None and sig is not None:
        same = _same_audio(path, sig, row, audio_digest)
        return (own,) if same is False else (own, _origin(row))
    return (own or _beside(path, probe.DirListingCache()),)


def record(path: str, track_id: str | None, origin: Origin | None) -> None:
    """Remember ``origin`` for the file just written to ``path`` (None: it has none).

    Never raises: the conversion is done, and the backup beside the file still tells.
    """
    try:
        sig = probe.file_signature(path) if origin is not None else None
        if sig is None:
            store.drop_origin(store.path_key(path))
        else:
            store.put_origins([_row(path, track_id, sig, origin, audio_digest(path))])
    except (sqlite3.Error, OSError) as e:
        logger.warning("origins: %s not recorded err=%s", Path(path).name, e)


def forget(path: str) -> None:
    """Drop the record of a file that was deleted (rollback). Never raises."""
    record(path, None, None)


def _mp3_bytes(path: str) -> int | None:
    """Size of an MP3 without tags and cover; None when it cannot be read or holds no more."""
    try:
        with open(path, "rb") as f:
            start, end = probe.without_tags(f, os.fstat(f.fileno()).st_size)
    except (OSError, struct.error) as e:
        logger.debug("origins: size of the original not readable (%s)", type(e).__name__)
        return None
    return end - start if start < end else None


def _beside(
    path: str,
    listing: probe.DirListingCache,
    length_s: float | None = None,
    cut_tags: bool = True,
) -> Origin | None:
    """The lossy original lying beside a converted file as ``.backup-<ts>``.

    With ``length_s`` the bitrate is estimated from the size (a report must not start one
    ffprobe per track), else ffprobe reads it. ``cut_tags``: of an MP3 without its tags and
    cover, which opens the file.
    """
    original = probe.find_lossy_original(path, listing)
    if original is None:
        return None
    # From the file name behind the stem: a folder or the stem may contain ".backup-" too.
    name = Path(original).name
    ext = name.lower()[len(Path(path).stem.lower()) :].partition(".backup-")[0]
    codec = _EXT_CODEC.get(ext, "mp3")
    if length_s is None:
        info = probe.ffprobe(original)
        if info.codec and probe.is_lossless_codec(info.codec):  # ALAC in an .m4a
            return None
        return Origin(info.codec or codec, info.bitrate_kbps, name)
    size = _mp3_bytes(original) if cut_tags and ext == ".mp3" else None
    if size is None:
        size = (probe.file_signature(original) or (0, 0))[0]
    kbps = round(size * 8 / length_s / 1000) if size and length_s > 0 else None
    if codec == "aac" and (kbps or 0) >= tiers.ALAC_MIN_KBPS:
        return None
    return Origin(codec, kbps, name)


# ── the audit's side ─────────────────────────────────────────────────────────


def settle(
    path: str, track_id: str | None, sig: Signature, source: dict[str, Any] | None
) -> dict[str, Any] | None:
    """The scan's word on one file: verify its record, or write it from ``source``.

    ``source`` is the original the measurement found beside the file. Returned as is, or
    None when the record knows that other audio has replaced the converted file.
    """
    found = _from_source(source)
    row = store.get_origin(store.path_key(path))
    if row is None:
        if found is not None:
            store.put_origins([_row(path, track_id, sig, found, audio_digest(path))])
        return source
    if found is None and _unproven(sig, row):
        return source  # no original to compare with: the record stays as it is
    origin = _origin(row)
    same = _same_audio(path, sig, row, audio_digest)
    if same is False:
        origin = None
    elif origin is not None and found is not None and found.name == origin.name:
        origin = found  # measured, where the report had estimated the bitrate by size
    digest = None if same is None else audio_digest(path)
    if digest is not None:  # else unreadable just now: nothing to pin the record to
        new = _row(path, track_id or row["track_id"], sig, origin, digest)
        if new != row:
            store.put_origins([new])
    return None if origin is None else source


def sync(
    tracks: Iterable[dict[str, Any]],
    measurements: dict[str, dict[str, Any]],
    listing: probe.DirListingCache,
    signature: Callable[[str], Signature | None],
    is_stream: Callable[[str], bool],
) -> dict[str, Origin]:
    """``{path key: origin}`` of every library file made from a lossy one.

    Brings the records up to date on the way: a changed file is checked against its
    digest, a record follows its renamed file (signature or track ID, the audio decides),
    and an original lying beside a file without a record is recorded. A file changed before
    its record got a digest keeps the origin, but the record keeps the old signature unless
    the original still lies beside it: ``pin()`` must not tie it to audio nobody compared.
    """
    rows = store.all_origins()
    live: dict[str, tuple[dict[str, Any], str, Signature]] = {}
    for t in tracks:
        path = str(t.get("path") or "")
        sig = None if is_stream(path) else signature(path)
        if sig is not None:
            live[store.path_key(path)] = (t, path, sig)
    by_tid: dict[str, list[Row]] = {}
    by_sig: dict[Signature, list[Row]] = {}
    for key, r in rows.items():
        if key not in live:
            by_sig.setdefault((r["size"], r["mtime_ns"]), []).append(r)
            if r["track_id"]:
                by_tid.setdefault(r["track_id"], []).append(r)

    deadline = time.monotonic() + DIGEST_BUDGET_S
    digests: dict[str, str | None] = {}

    def digest_of(path: str) -> str | None:
        if path not in digests:
            digests[path] = audio_digest(path) if time.monotonic() < deadline else None
        return digests[path]

    out: dict[str, Origin] = {}
    puts: list[Row] = []
    for key, (t, path, sig) in live.items():
        tid = str(t.get("ID") or t.get("id") or "") or None
        row = rows.get(key)
        same: bool | None = True
        if row is not None:
            same = _same_audio(path, sig, row, digest_of)
        else:  # renamed or relinked since: the row of the same audio
            for r in (*by_sig.get(sig, ()), *by_tid.get(tid or "", ())):
                same = _same_audio(path, sig, r, digest_of)
                if same is not False:
                    row = r
                    break
        if row is not None:
            origin = None if same is False else _origin(row)
        else:
            m = measurements.get(key)
            if m is not None and (m["size"], m["mtime_ns"]) == sig:
                origin = _from_source(m.get("source"))
            elif tiers.file_ext(path) in _LOSSLESS_CONTAINERS:
                length_s = float(t.get("TotalTime") or 0.0)
                origin = _beside(path, listing, length_s, cut_tags=time.monotonic() < deadline)
            else:
                origin = None
        if origin is not None:
            out[key] = origin
        if same is None or (row is None and origin is None):  # not checked now / nothing to say
            continue
        digest = digests.get(path) or (row["digest"] if row is not None else None)
        if row is not None and same and _unproven(sig, row):
            digest = None
            if _beside(path, listing, float(t.get("TotalTime") or 0.0), cut_tags=False) is None:
                sig = (row["size"], row["mtime_ns"])  # nothing ties the new audio to the record
        new = _row(path, tid or (row or {}).get("track_id"), sig, origin, digest)
        if new != rows.get(key):
            puts.append(new)
    try:
        store.put_origins(puts)
    except (sqlite3.Error, OSError) as e:  # this report is right without them
        logger.warning("origins: %d records not written err=%s", len(puts), e)
    return out


def unreachable(
    tracks: Iterable[dict[str, Any]],
    signature: Callable[[str], Signature | None],
    is_stream: Callable[[str], bool],
) -> dict[str, Origin]:
    """``{path key: origin}`` recorded for library files that cannot be reached (drive off).

    ``sync`` leaves them out: it goes by the file that is there. Here the last word on the
    path stands.
    """
    rows = store.all_origins()
    out: dict[str, Origin] = {}
    for t in tracks:
        path = str(t.get("path") or "")
        key = store.path_key(path)
        origin = _origin(rows.get(key))
        if origin is not None and not is_stream(path) and signature(path) is None:
            out[key] = origin
    return out


def pin() -> int:
    """Give every record without a digest the one of its file; returns how many got it.

    ``sync`` writes such records (2864 files converted earlier in the user's library): a
    purchased file that took over the path or the track would count as the converted one.
    Runs in the background after everything that calls ``sync`` (quality report, import
    page, duplicate scan), since it opens every file.
    A file changed since its record was written is left out: its audio may be another.
    """
    if not _pin_lock.acquire(blocking=False):
        return 0  # the run of an earlier report is at it
    pinned = 0
    try:
        deadline = time.monotonic() + PIN_BUDGET_S
        for key, size, mtime_ns in store.unpinned_origins():
            if time.monotonic() > deadline:
                break
            sig = (size, mtime_ns)
            if probe.file_signature(key) != sig:
                continue
            digest = audio_digest(key)
            if digest is not None and probe.file_signature(key) == sig:
                pinned += store.pin_origin(key, digest, size, mtime_ns)
    except (sqlite3.Error, OSError) as e:
        logger.warning("origins: digests not written err=%s", e)
    finally:
        _pin_lock.release()
    return pinned


def limiting_kbps(known: Mapping[str, Origin]) -> dict[str, int]:
    """``{path key: kbps}`` of the lossy originals that limit a bitrate list.

    For lists that go by the library row's bitrate: the row carries the real rate of the
    new file (1411 for an AIFF), which says nothing about an MP3 128 inside it. An MP3
    always counts. Another codec only in tier C or D: AAC 256 is no low quality, though
    below a threshold meant for MP3 (320). ``known``: what ``scanner.library_origins`` found.
    """
    return {
        key: int(origin.kbps)
        for key, origin in known.items()
        if origin.kbps and (origin.codec == "mp3" or origin.tier in ("C", "D"))
    }
