"""Duplicate scan: fingerprint cache, candidate search, match classes, groups, job runner.

Flow of :func:`run_scan` (one library scan):
  1. ``index``       stat every path; cached fingerprints (path + size + mtime
                     + :data:`~app.audio_fingerprint.FP_VERSION`) are reused.
  2. ``fingerprint`` the rest on a thread pool (ffmpeg subprocesses, numpy).
                     Cancel kills the running ffmpeg processes at once. A
                     failure is cached too, unless it is transient (timeout,
                     kill, file gone, locked or changed since step 1).
  3. ``match``       candidates from an inverted index over a value-sampled
                     quarter of all fingerprint words with offset votes, then
                     every candidate pair is aligned and classified.
  4. groups          union-find over the classified pairs, then each component
                     is split: a group is a reference + the members that match
                     it directly (no chains). The reference is the best copy
                     (lossless, then real kbps; a file made from a lossy one
                     counts as that one) among the full-length files
                     that have an ``exact``/``encode`` copy and those copies,
                     of one copy family (one with a lossless file first, then
                     the one that holds the longest file); next to a
                     ``partial`` member it is not "the better copy".

Match classes (``kind``):
  * ``exact``   identical decoded audio and duration (copy, retag, WAV/FLAC/AIFF
                of the same PCM). Confidence 1.0.
  * ``encode``  same recording, other encode: same length within
                :data:`ENCODE_MAX_DUR_DIFF_S`, BER <= :data:`ENCODE_MAX_BER` at
                an offset within :data:`ENCODE_MAX_OFFSET_S`.
  * ``partial`` possible duplicate (trimmed / edited): BER <=
                :data:`PARTIAL_MAX_BER` over >= :data:`MIN_OVERLAP_S` at any
                offset.
Confidence = 1 - 2 * BER (0 = unrelated audio), for ``partial`` scaled by the
matched overlap up to :data:`FULL_OVERLAP_S`.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import os
import sqlite3
import subprocess
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from app import audio_fingerprint as afp

if TYPE_CHECKING:
    from app.quality_audit.origins import Origin

logger = logging.getLogger(__name__)

KIND_EXACT = "exact"
KIND_ENCODE = "encode"
KIND_PARTIAL = "partial"
KIND_REFERENCE = "reference"
_KIND_RANK = {KIND_REFERENCE: 0, KIND_EXACT: 1, KIND_ENCODE: 2, KIND_PARTIAL: 3}

EXACT_MAX_DUR_DIFF_S = 0.05
ENCODE_MAX_BER = 0.20
ENCODE_MAX_OFFSET_S = 2.0
ENCODE_MAX_DUR_DIFF_S = 2.0
PARTIAL_MAX_BER = 0.30
MIN_OVERLAP_S = 20.0
MIN_OVERLAP_FLOOR_S = 5.0
FULL_OVERLAP_S = 60.0

#: Index keeps words whose multiplicative hash has these top bits zero (1/4).
SAMPLE_BITS = 2
#: Words shared by more entries than this are too common to vote (silence, drones).
MAX_BUCKET = 64
#: Offset votes (+-1 frame) a pair needs before it is aligned.
MIN_VOTES = 6
#: Components up to this size compare every member with a reference directly.
MAX_DIRECT_COMPONENT = 64

LOSSLESS_EXT = frozenset({".aiff", ".aif", ".wav", ".flac", ".alac"})
_HASH_MULT = np.uint32(2654435761)
_CACHE_FLUSH_EVERY = 64
#: How often a consumer waiting on one decode checks the cancel flag.
CANCEL_POLL_S = 0.25
#: A decode still running after this is hung outside ffmpeg's own timeout (e.g.
#: CreateProcess on a stuck MSIX app-execution alias never returns): the scan stops.
DECODE_STALL_S = afp.DECODE_TIMEOUT_S + 30.0
_CACHE_DIRNAME = "MusicLibraryManager"
_CACHE_FILENAME = "fingerprints.db"


# ── files + cache ─────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class FileStat:
    path: str
    key: str
    size: int
    mtime_ns: int


def path_key(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def stat_paths(paths: Sequence[str]) -> list[FileStat]:
    """``FileStat`` for every readable file; duplicates (same key) collapse to the first."""
    out: list[FileStat] = []
    seen: set[str] = set()
    for p in paths:
        key = path_key(p)
        if key in seen:
            continue
        try:
            st = os.stat(p)
        except OSError:
            continue
        seen.add(key)
        out.append(FileStat(p, key, st.st_size, st.st_mtime_ns))
    return out


def fingerprint_db_path() -> Path:
    """``%APPDATA%/MusicLibraryManager/fingerprints.db`` (platformdirs dir without APPDATA)."""
    app_data = os.environ.get("APPDATA")
    if app_data:
        return Path(app_data) / _CACHE_DIRNAME / _CACHE_FILENAME
    from platformdirs import user_data_dir

    return Path(user_data_dir(_CACHE_DIRNAME, appauthor=False)) / _CACHE_FILENAME


@dataclass(frozen=True)
class CacheEntry:
    fingerprint: afp.AudioFingerprint | None
    error: str | None


class FingerprintCache:
    """SQLite store keyed on the normalised path; valid while size, mtime and version match."""

    _SCHEMA = (
        "CREATE TABLE IF NOT EXISTS fingerprints ("
        " path TEXT PRIMARY KEY, size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL,"
        " version INTEGER NOT NULL, words BLOB, active BLOB, digest BLOB,"
        " duration REAL, decoded REAL, error TEXT, updated REAL NOT NULL)"
    )

    def __init__(self, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False, timeout=10)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute(self._SCHEMA)
        self._conn.commit()

    def lookup(self, stats: Sequence[FileStat]) -> dict[str, CacheEntry]:
        by_key = {s.key: s for s in stats}
        keys = list(by_key)
        hits: dict[str, CacheEntry] = {}
        with self._lock:
            for start in range(0, len(keys), 500):
                chunk = keys[start : start + 500]
                marks = ",".join("?" * len(chunk))
                rows = self._conn.execute(
                    "SELECT path, size, mtime_ns, version, words, active, digest, duration,"
                    f" decoded, error FROM fingerprints WHERE path IN ({marks})",
                    chunk,
                ).fetchall()
                for row in rows:
                    st = by_key.get(row[0])
                    if st is None or row[1] != st.size or row[2] != st.mtime_ns:
                        continue
                    if row[3] != afp.FP_VERSION:
                        continue
                    if row[9]:
                        hits[row[0]] = CacheEntry(None, row[9])
                        continue
                    fp = afp.AudioFingerprint.from_blobs(row[4], row[5], row[6], row[7], row[8])
                    hits[row[0]] = CacheEntry(fp, None)
        return hits

    def store(
        self, rows: Sequence[tuple[FileStat, afp.AudioFingerprint | None, str | None]]
    ) -> None:
        if not rows:
            return
        now = time.time()
        values: list[tuple[Any, ...]] = []
        for st, fp, err in rows:
            if fp is not None:
                values.append(
                    (
                        st.key,
                        st.size,
                        st.mtime_ns,
                        afp.FP_VERSION,
                        fp.words_blob(),
                        fp.active_blob(),
                        fp.digest,
                        fp.duration_s,
                        fp.decoded_s,
                        None,
                        now,
                    )
                )
            else:
                values.append(
                    (
                        st.key,
                        st.size,
                        st.mtime_ns,
                        afp.FP_VERSION,
                        None,
                        None,
                        None,
                        None,
                        None,
                        err,
                        now,
                    )
                )
        with self._lock:
            self._conn.executemany(
                "INSERT OR REPLACE INTO fingerprints (path, size, mtime_ns, version, words, active,"
                " digest, duration, decoded, error, updated) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                values,
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()


# ── candidate search ──────────────────────────────────────────────────────────


def _pack(lo: np.ndarray, hi: np.ndarray, d: np.ndarray) -> np.ndarray:
    return (
        (lo.astype(np.int64) << 40) | (hi.astype(np.int64) << 18) | (d.astype(np.int64) + (1 << 17))
    )


def find_candidates(
    fps: Sequence[afp.AudioFingerprint],
    *,
    sample_bits: int = SAMPLE_BITS,
    max_bucket: int = MAX_BUCKET,
    min_votes: int = MIN_VOTES,
) -> list[tuple[int, int]]:
    """Index pairs ``(i, j)``, i < j, that share >= ``min_votes`` words at one offset (+-1 frame).

    Words are sampled by value, not position, so a matching pair keeps the
    same quarter of its words on both sides at any offset.
    """
    words_l: list[np.ndarray] = []
    track_l: list[np.ndarray] = []
    pos_l: list[np.ndarray] = []
    shift = np.uint32(32 - sample_bits)
    for t, fp in enumerate(fps):
        if fp.frames == 0:
            continue
        keep = fp.active & (((fp.words * _HASH_MULT) >> shift) == 0)
        idx = np.flatnonzero(keep)
        words_l.append(fp.words[idx])
        track_l.append(np.full(len(idx), t, dtype=np.int32))
        pos_l.append(idx.astype(np.int32))
    if not words_l:
        return []
    words = np.concatenate(words_l)
    tracks = np.concatenate(track_l)
    pos = np.concatenate(pos_l)
    order = np.argsort(words, kind="stable")
    words, tracks, pos = words[order], tracks[order], pos[order]

    starts = np.flatnonzero(np.r_[True, words[1:] != words[:-1]])
    sizes = np.diff(np.r_[starts, len(words)])
    good = (sizes >= 2) & (sizes <= max_bucket)
    if not good.any():
        return []
    sel = np.repeat(good, sizes)
    words, tracks, pos = words[sel], tracks[sel], pos[sel]
    sizes = sizes[good]
    first = np.repeat(np.cumsum(np.r_[0, sizes[:-1]]), sizes)
    end = first + np.repeat(sizes, sizes)
    idx_all = np.arange(len(words))

    keys_l: list[np.ndarray] = []
    for k in range(1, int(sizes.max())):
        i = idx_all[idx_all + k < end]
        if len(i) == 0:
            break
        j = i + k
        ti, tj = tracks[i], tracks[j]
        other = ti != tj
        if not other.any():
            # Repeats inside one track only (a loop, a held chord): nothing to vote.
            continue
        i, j, ti, tj = i[other], j[other], ti[other], tj[other]
        swap = ti > tj
        lo = np.where(swap, tj, ti)
        hi = np.where(swap, ti, tj)
        d = np.where(swap, pos[j] - pos[i], pos[i] - pos[j])
        keys_l.append(np.stack([lo, hi, d]))
    if not keys_l:
        # No bucket holds two different tracks: a library without duplicates.
        return []
    lo, hi, d = np.concatenate(keys_l, axis=1)

    best: dict[tuple[int, int], int] = {}
    for bias in (0, 1):
        packed = _pack(lo, hi, (d + bias) >> 1)
        uniq, counts = np.unique(packed, return_counts=True)
        pair = uniq >> 18
        bounds = np.flatnonzero(np.r_[True, pair[1:] != pair[:-1]])
        peak = np.maximum.reduceat(counts, bounds)
        for p, c in zip(pair[bounds].tolist(), peak.tolist(), strict=True):
            key = (p >> 22, p & ((1 << 22) - 1))
            if c > best.get(key, 0):
                best[key] = c
    return sorted(k for k, c in best.items() if c >= min_votes)


# ── classification ────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Relation:
    """How ``b`` relates to ``a``; ``offset_s`` > 0: b starts that far into a."""

    kind: str
    confidence: float
    ber: float
    offset_s: float
    overlap_s: float


def _length_s(fp: afp.AudioFingerprint) -> float:
    return fp.duration_s if fp.duration_s is not None else fp.decoded_s


def _relation(kind: str, confidence: float, alignment: afp.Alignment) -> Relation:
    return Relation(
        kind,
        round(confidence, 3),
        round(alignment.ber, 4),
        round(alignment.offset_s, 2),
        round(alignment.overlap_s, 1),
    )


def classify(a: afp.AudioFingerprint, b: afp.AudioFingerprint) -> Relation | None:
    """Relation of b to a, or None when they are not the same recording."""
    dur_diff = abs(_length_s(a) - _length_s(b))
    if a.digest == b.digest and dur_diff <= EXACT_MAX_DUR_DIFF_S:
        return Relation(KIND_EXACT, 1.0, 0.0, 0.0, round(min(a.decoded_s, b.decoded_s), 1))
    shorter = min(a.decoded_s, b.decoded_s)
    min_s = max(MIN_OVERLAP_FLOOR_S, min(MIN_OVERLAP_S, 0.8 * shorter))
    scores = afp.offset_scores(a, b, int(min_s * afp.FRAMES_PER_S))
    if scores is None:
        return None
    if dur_diff <= ENCODE_MAX_DUR_DIFF_S:
        # Same length: copies line up near offset 0. A loop-based track can score
        # lower whole bars away, so the near-zero alignment decides first.
        local = scores.best(int(ENCODE_MAX_OFFSET_S * afp.FRAMES_PER_S))
        if local is not None and local.ber <= ENCODE_MAX_BER:
            return _relation(KIND_ENCODE, max(0.0, 1.0 - 2.0 * local.ber), local)
    alignment = scores.best()
    if alignment is None or alignment.ber > PARTIAL_MAX_BER:
        return None
    score = max(0.0, 1.0 - 2.0 * alignment.ber)
    return _relation(
        KIND_PARTIAL, score * min(1.0, alignment.overlap_s / FULL_OVERLAP_S), alignment
    )


def _swap(rel: Relation) -> Relation:
    return Relation(rel.kind, rel.confidence, rel.ber, -rel.offset_s, rel.overlap_s)


# ── grouping ──────────────────────────────────────────────────────────────────


class _UnionFind:
    """Sets over the indices seen so far; a set's root is its smallest index."""

    def __init__(self) -> None:
        self.parent: dict[int, int] = {}

    def find(self, x: int) -> int:
        parent = self.parent
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[max(ra, rb)] = min(ra, rb)


def _pick_reference(
    members: Sequence[int],
    copies: Callable[[int, Sequence[int]], set[int]],
    stats: Sequence[FileStat],
    fps: Sequence[afp.AudioFingerprint],
    made_from: Mapping[str, Origin],
) -> int:
    """Best copy among ``members``: a full-length copy, then lossless, then the real kbps.

    Only files within :data:`ENCODE_MAX_DUR_DIFF_S` of the longest count as full
    length, so a short lossless clip of a song never outranks the whole song, and
    an MP3 128 with a second more lead-in never outranks the MP3 320. Length alone
    is no copy: another edit of nearly the same length (``partial`` to the rest)
    would turn the original and its copies into possible matches of the edit. So
    the pool is the full-length files with an ``exact``/``encode`` copy plus those
    copies; all full-length files only when none of them has a copy. When the
    edit has a copy too, the pool holds two copy families and a few tag bytes
    (a hair more kbps) would pick between the recordings again, so one family
    is picked first: one with a lossless file (the reference stays the best
    copy, a lossy-only edit never beats a lossless original), then the one
    that holds the longest file. If that is the edit's family, the edit stays
    the reference; length cannot tell it from the original.
    ``copies(x, members)`` gives those copies of ``x``; it may also hold members
    grouped since, so only the ones still in ``members`` count. ``made_from``
    holds the lossy origin of converted files: an AIFF made from an MP3 128 is
    not lossless here and has 128 kbps.
    """
    length = {x: _length_s(fps[x]) for x in members}
    longest = max(length.values())
    full = [x for x in members if length[x] >= longest - ENCODE_MAX_DUR_DIFF_S]
    families = _UnionFind()
    for x in full:
        for y in copies(x, members):
            if y in length:
                families.union(x, y)

    def lossless(x: int) -> bool:
        st = stats[x]
        return Path(st.path).suffix.lower() in LOSSLESS_EXT and st.key not in made_from

    def quality(x: int) -> tuple[bool, float, int]:
        kbps = stats[x].size * 8 / 1000 / length[x] if length[x] > 0 else 0.0
        origin = made_from.get(stats[x].key)
        if origin is not None:
            kbps = min(kbps, origin.kbps or 0)
        return (lossless(x), kbps, -x)

    if not families.parent:
        return max(full, key=quality)
    by_root: dict[int, list[int]] = {}
    for x in families.parent:
        by_root.setdefault(families.find(x), []).append(x)
    top = max(
        by_root.values(),
        key=lambda fam: (any(map(lossless, fam)), max((length[x], -x) for x in fam)),
    )
    return max(top, key=quality)


class ScanCancelled(Exception):
    """Raised inside the match phase when the scan was cancelled."""


def build_groups(
    stats: Sequence[FileStat],
    fps: Sequence[afp.AudioFingerprint],
    *,
    cancelled: Callable[[], bool] = lambda: False,
    made_from: Mapping[str, Origin] | None = None,
) -> list[dict[str, Any]]:
    """Duplicate groups over ``stats[i]`` / ``fps[i]`` (same length, same order).

    ``made_from`` = ``{FileStat.key: origin}`` of the files made from a lossy one.
    """
    n = len(fps)
    relations: dict[tuple[int, int], Relation] = {}

    by_digest: dict[bytes, list[int]] = {}
    for i, fp in enumerate(fps):
        by_digest.setdefault(fp.digest, []).append(i)
    for members in by_digest.values():
        # Star edges are enough for union-find; members are related to the
        # reference afterwards anyway.
        for other in members[1:]:
            rel = classify(fps[members[0]], fps[other])
            if rel is not None:
                relations[(members[0], other)] = rel

    t0 = time.perf_counter()
    candidates = find_candidates(fps)
    logger.info(
        "[DUP] %d candidate pairs from %d prints in %.2fs",
        len(candidates),
        n,
        time.perf_counter() - t0,
    )
    for count, (i, j) in enumerate(candidates):
        if count % 64 == 0 and cancelled():
            raise ScanCancelled
        if (i, j) in relations:
            continue
        rel = classify(fps[i], fps[j])
        if rel is not None:
            relations[(i, j)] = rel

    uf = _UnionFind()
    for i, j in relations:
        uf.union(i, j)
    components: dict[int, set[int]] = {}
    for i, j in relations:
        components.setdefault(uf.find(i), set()).update((i, j))

    groups: list[dict[str, Any]] = []
    for component in components.values():
        if cancelled():
            raise ScanCancelled
        for ref, attached in _split_component(component, relations, stats, fps, made_from or {}):
            rows = [_member_row(stats[ref], KIND_REFERENCE, 1.0, 0.0, 0.0, fps[ref])]
            rows += [
                _member_row(stats[m], rel.kind, rel.confidence, rel.ber, rel.offset_s, fps[m])
                for m, rel in attached
            ]
            rows[1:] = sorted(
                rows[1:], key=lambda r: (_KIND_RANK[r["match_class"]], -r["confidence"], r["path"])
            )
            kind = max((r["match_class"] for r in rows[1:]), key=lambda k: _KIND_RANK[k])
            confidence = min(r["confidence"] for r in rows[1:])
            groups.append(
                {
                    "master": stats[ref].path,
                    "match_class": kind,
                    "confidence": confidence,
                    "similarity": confidence,
                    "members": rows,
                }
            )
    groups.sort(key=lambda g: (_KIND_RANK[g["match_class"]], -g["confidence"], g["master"]))
    return groups


def _known_relation(
    ref: int, other: int, relations: dict[tuple[int, int], Relation]
) -> Relation | None:
    """Relation of ``other`` to ``ref`` among the matched pairs (oriented from ref)."""
    if ref < other:
        return relations.get((ref, other))
    rel = relations.get((other, ref))
    return _swap(rel) if rel is not None else None


def _split_component(
    members: set[int],
    relations: dict[tuple[int, int], Relation],
    stats: Sequence[FileStat],
    fps: Sequence[afp.AudioFingerprint],
    made_from: Mapping[str, Origin],
) -> list[tuple[int, list[tuple[int, Relation]]]]:
    """Groups of one connected component: a reference + the members that match it.

    Union-find also chains A-B-C where only A-B and B-C match (a DJ-set recording
    that contains two different tracks). A group keeps only members that match
    its reference; the rest form groups among themselves, each with its own
    reference (:func:`_pick_reference`). Small components classify a pair
    without a matched relation directly, large ones use the matched pairs only.
    """
    left = sorted(members)
    direct = len(left) <= MAX_DIRECT_COMPONENT
    classified: dict[tuple[int, int], Relation | None] = {}

    def relation(ref: int, other: int) -> Relation | None:
        rel = _known_relation(ref, other, relations)
        if rel is None and (direct or fps[ref].digest == fps[other].digest):
            if (ref, other) not in classified:
                classified[(ref, other)] = classify(fps[ref], fps[other])
            rel = classified[(ref, other)]
        return rel

    copy_of: dict[int, set[int]] = {}

    def copies(x: int, among: Sequence[int]) -> set[int]:
        # Once per file, not per pick (that was cubic in a big component): members
        # only leave ``left``, so the set found at the first ask stays exact once
        # the pick drops the members grouped since.
        if x not in copy_of:
            lx = _length_s(fps[x])
            found: set[int] = set()
            for y in among:
                if y == x or abs(_length_s(fps[y]) - lx) > ENCODE_MAX_DUR_DIFF_S:
                    continue
                rel = relation(x, y)
                if rel is not None and rel.kind in (KIND_EXACT, KIND_ENCODE):
                    found.add(y)
            copy_of[x] = found
        return copy_of[x]

    out: list[tuple[int, list[tuple[int, Relation]]]] = []
    while len(left) >= 2:
        ref = _pick_reference(left, copies, stats, fps, made_from)
        rest = [m for m in left if m != ref]
        attached: list[tuple[int, Relation]] = []
        left = []
        for m in rest:
            rel = relation(ref, m)
            if rel is None:
                left.append(m)
            else:
                attached.append((m, rel))
        if attached:
            out.append((ref, attached))
    return out


def _member_row(
    stat: FileStat,
    kind: str,
    confidence: float,
    ber: float,
    offset_s: float,
    fp: afp.AudioFingerprint,
) -> dict[str, Any]:
    return {
        "path": stat.path,
        "match_class": kind,
        "confidence": confidence,
        "ber": ber,
        "offset_s": offset_s,
        "duration_s": round(_length_s(fp), 2),
    }


# ── job runner ────────────────────────────────────────────────────────────────


class ScanControl:
    """Cancel flag + the ffmpeg processes of one scan (an ``afp.ProcessTracker``)."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._procs: set[subprocess.Popen[bytes]] = set()

    def is_cancelled(self) -> bool:
        return self._event.is_set()

    def add(self, proc: subprocess.Popen[bytes]) -> None:
        with self._lock:
            self._procs.add(proc)
            kill = self._event.is_set()
        if kill:
            _kill(proc)

    def discard(self, proc: subprocess.Popen[bytes]) -> None:
        with self._lock:
            self._procs.discard(proc)

    def cancel(self) -> None:
        self._event.set()
        with self._lock:
            procs = list(self._procs)
        for proc in procs:
            _kill(proc)


def _kill(proc: subprocess.Popen[bytes]) -> None:
    try:
        proc.kill()
    except OSError as exc:
        logger.debug("[DUP] kill ffmpeg pid=%s failed: %s", proc.pid, exc)


_controls: dict[str, ScanControl] = {}


def request_cancel(job_id: str) -> bool:
    """Cancel a running scan; False when no scan with that id is running."""
    ctl = _controls.get(job_id)
    if ctl is None:
        return False
    ctl.cancel()
    logger.info("[DUP] cancel requested: job_id=%s", job_id)
    return True


FingerprintFn = Callable[..., afp.AudioFingerprint]


def decoder_binary() -> str:
    """The configured ``ffmpeg_path`` when it exists, else the PATH ``ffmpeg``.

    Decoding needs no encoder, so a decode-only build is fine.
    """
    from app.config import FFMPEG_BIN
    from app.ffmpeg_resolver import configured_settings_ffmpeg

    configured = configured_settings_ffmpeg()
    if configured and Path(configured).exists():
        return configured
    return FFMPEG_BIN


async def run_scan(
    job_id: str,
    job: dict[str, Any],
    paths: Sequence[str],
    *,
    workers: int,
    cache_path: Path | None = None,
    enrich: Callable[[list[dict[str, Any]]], list[dict[str, Any]]] | None = None,
    made_from: Callable[[], Mapping[str, Origin]] | None = None,
    fingerprint_fn: FingerprintFn | None = None,
) -> None:
    """Run one scan, keeping ``job`` (the polled status dict) up to date. Never raises.

    ``job["cancel_requested"]`` set before the scan registered its control (a
    cancel while queued) cancels it at once.
    """
    ctl = ScanControl()
    _controls[job_id] = ctl
    if job.get("cancel_requested"):
        ctl.cancel()
    t0 = time.monotonic()
    cache: FingerprintCache | None = None
    executor: ThreadPoolExecutor | None = None
    try:
        job.update(phase="index", done=0, cached=0, failed=0)
        fn: FingerprintFn
        if fingerprint_fn is None:
            binary = await asyncio.to_thread(decoder_binary)
            fn = functools.partial(afp.compute, ffmpeg=binary)
        else:
            fn = fingerprint_fn
        stats = await asyncio.to_thread(stat_paths, list(paths))
        job["total"] = len(stats)
        try:
            cache = await asyncio.to_thread(FingerprintCache, cache_path or fingerprint_db_path())
            hits = await asyncio.to_thread(cache.lookup, stats)
        except sqlite3.Error as exc:
            logger.warning("[DUP] fingerprint cache unavailable, scanning without: %s", exc)
            cache, hits = None, {}
        prints: dict[str, afp.AudioFingerprint] = {}
        for key, entry in hits.items():
            if entry.fingerprint is not None:
                prints[key] = entry.fingerprint
        job["cached"] = len(hits)
        job["failed"] = sum(1 for e in hits.values() if e.fingerprint is None)
        job["done"] = len(hits)
        todo = [s for s in stats if s.key not in hits]
        job["phase"] = "fingerprint"
        logger.info(
            "[DUP] job %s: %d files, %d cached, %d to fingerprint",
            job_id,
            len(stats),
            len(hits),
            len(todo),
        )

        executor = ThreadPoolExecutor(max_workers=max(1, workers), thread_name_prefix="dup-fp")
        pending: list[tuple[FileStat, afp.AudioFingerprint | None, str | None]] = []
        loop = asyncio.get_running_loop()
        jobs: Iterator[FileStat] = iter(todo)

        async def _flush() -> None:
            if cache is None or not pending:
                return
            batch = pending[:]
            pending.clear()
            try:
                await asyncio.to_thread(cache.store, batch)
            except sqlite3.Error as exc:
                logger.warning("[DUP] fingerprint cache write failed: %s", exc)

        decoder_error: list[str] = []

        async def _consume() -> None:
            for st in jobs:
                if ctl.is_cancelled() or decoder_error:
                    return
                fp: afp.AudioFingerprint | None = None
                err: str | None = None
                transient = False
                fut = loop.run_in_executor(executor, _call_fingerprint, fn, st, ctl)
                outcome = await _wait_decode(fut, lambda: ctl.is_cancelled() or bool(decoder_error))
                if outcome == "stopped":
                    return
                if outcome == "stalled":
                    decoder_error.append(
                        f"the decoder did not finish within {DECODE_STALL_S:.0f} s ({st.path}); "
                        "check the ffmpeg path in the settings"
                    )
                    return
                try:
                    fp = fut.result()
                except afp.DecoderUnavailable as exc:
                    decoder_error.append(str(exc))
                    return
                except afp.FingerprintError as exc:
                    err, transient = str(exc), exc.transient
                except Exception as exc:
                    logger.warning("[DUP] fingerprint failed for %s: %s", st.path, exc)
                    err, transient = f"{type(exc).__name__}: {exc}", True
                if ctl.is_cancelled():
                    return
                if fp is not None:
                    prints[st.key] = fp
                else:
                    job["failed"] += 1
                    logger.debug("[DUP] no fingerprint for %s: %s", st.path, err)
                job["done"] += 1
                if not transient:
                    pending.append((st, fp, err))
                if len(pending) >= _CACHE_FLUSH_EVERY:
                    await _flush()

        await asyncio.gather(*(_consume() for _ in range(max(1, workers))))
        if decoder_error:
            await _flush()
            raise RuntimeError(decoder_error[0])
        executor.shutdown(wait=False, cancel_futures=True)
        executor = None
        await _flush()
        logger.info(
            "[DUP] job %s: fingerprints %d/%d (%d cached, %d failed) in %.1fs",
            job_id,
            len(prints),
            len(stats),
            job["cached"],
            job["failed"],
            time.monotonic() - t0,
        )
        if ctl.is_cancelled():
            raise ScanCancelled

        job["phase"] = "match"
        usable = [s for s in stats if s.key in prints]
        groups = await asyncio.to_thread(
            build_groups,
            usable,
            [prints[s.key] for s in usable],
            cancelled=ctl.is_cancelled,
            made_from=await asyncio.to_thread(made_from) if made_from else None,
        )
        if enrich is not None:
            job["phase"] = "enrich"
            groups = await asyncio.to_thread(enrich, groups)
        if ctl.is_cancelled():
            raise ScanCancelled
        job.update(status="done", phase="done", groups=groups)
        logger.info(
            "[DUP] job %s complete: %d groups in %.1fs", job_id, len(groups), time.monotonic() - t0
        )
    except ScanCancelled:
        job.update(status="cancelled", phase="cancelled")
        logger.info(
            "[DUP] job %s cancelled after %.1fs (%d done)",
            job_id,
            time.monotonic() - t0,
            job.get("done", 0),
        )
    except Exception as exc:
        logger.error("[DUP] job %s failed: %s", job_id, exc, exc_info=True)
        job.update(status="error", phase="error", error=str(exc))
    finally:
        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=True)
        if cache is not None:
            try:
                cache.close()
            except sqlite3.Error as exc:
                logger.debug("[DUP] cache close failed: %s", exc)
        job["elapsed_s"] = round(time.monotonic() - t0, 1)
        job["finished_time"] = time.time()
        _controls.pop(job_id, None)


def _call_fingerprint(fn: FingerprintFn, st: FileStat, ctl: ScanControl) -> afp.AudioFingerprint:
    if ctl.is_cancelled():
        raise afp.FingerprintError("cancelled", transient=True)
    try:
        return fn(st.path, tracker=ctl)
    except afp.FingerprintError as exc:
        if exc.transient or _unchanged(st):
            raise
        # Moved, deleted or rewritten since the index stat (drive unplugged, the
        # converter replaced it): the error belongs to that moment, not the file.
        raise afp.FingerprintError(str(exc), transient=True) from exc


def _unchanged(st: FileStat) -> bool:
    """The file still has the size and mtime the index saw."""
    try:
        now = os.stat(st.path)
    except OSError:
        return False
    return now.st_size == st.size and now.st_mtime_ns == st.mtime_ns


async def _wait_decode(
    fut: asyncio.Future[afp.AudioFingerprint], should_stop: Callable[[], bool]
) -> str:
    """``"done"``, ``"stopped"`` (cancel / scan failing) or ``"stalled"`` for one decode.

    A decode thread can block where neither ffmpeg's timeout nor Cancel reaches it:
    CreateProcess on a hung MSIX app-execution alias never returns, so there is no
    process to kill. Awaiting the future alone kept such a job "running" for good,
    and every later scan got 409. The thread itself stays blocked; the scan moves on.
    """
    start = time.monotonic()
    while not fut.done():
        await asyncio.wait({fut}, timeout=CANCEL_POLL_S)
        if fut.done():
            break
        if should_stop():
            fut.add_done_callback(_drop_outcome)
            return "stopped"
        if time.monotonic() - start >= DECODE_STALL_S:
            fut.add_done_callback(_drop_outcome)
            return "stalled"
    return "done"


def _drop_outcome(fut: asyncio.Future[afp.AudioFingerprint]) -> None:
    """Mark a late result of an abandoned decode as retrieved (no asyncio warning)."""
    if not fut.cancelled():
        fut.exception()
