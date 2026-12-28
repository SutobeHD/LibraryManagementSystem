"""Upgrade finder: better files for the C/D tracks of the library, from a folder.

One background scan: read name and length of every audio file in the folder, pair them
with the C/D tracks (``upgrade_match`` + length), measure the paired files with the audit
itself (``scanner.measure_file``) and keep those whose tier is really better. The tier is
the audit's own, the worse of paper value and spectrum. That alone lets one fake through:
an MP3 128 whose lowpass sits at 17.2 kHz is D by bitrate, a WAV made from it C by
spectrum. So a file that shows lossy evidence must also reach higher than the track.

Read-only on audio files, ``master.db`` and the library: findings go to
``upgrade_store``. Swapping the file in is a later step of the plan
(``docs/research/implement/*library-quality-upgrade-finder.md``, T-11).
"""

from __future__ import annotations

import logging
import os
import queue
import threading
import time
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

import mutagen

from app.audio_tags import read_tags

from . import origins, probe, scanner, store, tiers, upgrade_match, upgrade_store

logger = logging.getLogger("QUALITY_AUDIT")

T = TypeVar("T")

#: Tiers worth replacing.
WEAK_TIERS = frozenset({"C", "D"})
#: Files one scan reads; the rest is reported as ``truncated``.
MAX_FILES = 50_000
#: Length from the file header vs. the track: only sorts out what cannot be it.
HEADER_TOLERANCE_S = 3.0
#: Decoded length vs. decoded length: the same recording.
LENGTH_TOLERANCE_S = 1.0
#: The same against Rekordbox's length (whole seconds), when the track cannot be decoded.
RB_LENGTH_TOLERANCE_S = 2.0
_SKIP_DIRS = frozenset({"$recycle.bin", "system volume information"})

DOUBT_ROLLOFF = "rolloff"
#: Made from a lossy file, but from a better one than the track is.
DOUBT_CONVERTED = "converted"
#: Lossy and of a higher bitrate, yet cut off where the track is: may be made from it.
DOUBT_SAME_EDGE = "same_edge"
#: Findings of the measurement that make a better tier doubtful, unless the track has them too.
_DOUBT_CODES = (
    tiers.R_DUAL_MONO,
    tiers.R_UNMEASURABLE,
    tiers.R_DECODE_ERRORS,
    tiers.R_SHORT,
    tiers.R_EXT_MISMATCH,
)


@dataclass(frozen=True)
class AudioFile:
    """A file of the folder: name from its tags, length from its header (None = unknown)."""

    path: str
    title: str
    artist: str
    name: upgrade_match.Name
    header_s: float | None


@dataclass
class Target:
    """A C/D track of the library."""

    track_id: str
    path: str
    title: str
    artist: str
    tier: str
    name: upgrade_match.Name
    rb_length_s: float
    row: dict[str, Any]
    length_s: float | None = None
    tolerance_s: float = RB_LENGTH_TOLERANCE_S
    matches: list[tuple[AudioFile, upgrade_match.Match]] = field(default_factory=list)


# ── folder ───────────────────────────────────────────────────────────────────


def walk_audio(
    folder: Path, extensions: Collection[str], stop: Callable[[], bool] = lambda: False
) -> tuple[list[str], bool]:
    """Audio files under ``folder`` and whether ``MAX_FILES`` cut the list.

    Links and junctions that lead out of the folder are not followed: the folder was
    checked against the allowed roots, their target was not.
    """
    root = folder.resolve()
    seen: set[Path] = set()
    out: list[str] = []
    for here, dirs, names in os.walk(root):
        if stop():
            break
        # Noted when entered, not when listed: ``os.walk`` lists a link to a sibling
        # without entering it, and the sibling itself must still be read.
        try:
            real_here = Path(here).resolve()
        except OSError:
            real_here = Path(here)
        if real_here in seen:
            dirs.clear()
            continue
        seen.add(real_here)
        kept = []
        for d in sorted(dirs):
            if d.startswith(".") or d.lower() in _SKIP_DIRS:
                continue
            try:
                real = (Path(here) / d).resolve()
            except OSError:
                continue
            if real.is_relative_to(root):
                kept.append(d)
        dirs[:] = kept
        for n in sorted(names):
            p = Path(here) / n
            if p.suffix.lower() not in extensions or n.startswith("._") or p.is_symlink():
                continue
            if len(out) >= MAX_FILES:
                return out, True
            out.append(str(p))
    return out, False


def _header_length(path: str) -> float | None:
    """Length from the file header; None when unreadable or only estimated."""
    try:
        info = getattr(mutagen.File(path), "info", None)
    except (mutagen.MutagenError, OSError, ValueError) as e:
        logger.debug("upgrades: %s unreadable err=%s", Path(path).name, type(e).__name__)
        return None
    length = float(getattr(info, "length", 0.0) or 0.0)
    # An MP3 without a frame count: mutagen guesses from the first bitrate.
    return length if length > 0 and not getattr(info, "sketchy", False) else None


def read_file(path: str) -> AudioFile:
    tags = read_tags(path)
    name = upgrade_match.parse(tags["title"], tags["artist"])
    return AudioFile(path, tags["title"], tags["artist"], name, _header_length(path))


# ── pairing ──────────────────────────────────────────────────────────────────


def weak_tracks(
    tracks: Sequence[dict[str, Any]], track_ids: Collection[str] | None = None
) -> tuple[list[Target], int]:
    """The C/D tracks, and how many library files the audit has not measured yet.

    An unmeasured track has its paper tier only: a fake 320 still counts as B there and
    is no target until the audit has measured it.
    """
    by_id = {str(t.get("ID") or t.get("id") or ""): t for t in tracks}
    out: list[Target] = []
    unmeasured = 0
    for row in scanner.build_report(tracks)["rows"]:
        if row.get("stream"):
            continue
        if row.get("exists") and not row.get("measured"):
            unmeasured += 1
        tid = row["id"]
        if row.get("tier") not in WEAK_TIERS or (track_ids is not None and tid not in track_ids):
            continue
        track = by_id[tid]
        out.append(
            Target(
                track_id=tid,
                path=str(track.get("path") or ""),
                title=row["title"],
                artist=row["artist"],
                tier=row["tier"],
                name=upgrade_match.parse(row["title"], row["artist"]),
                rb_length_s=float(track.get("TotalTime") or 0.0),
                row=row,
            )
        )
    return out, unmeasured


def pair(targets: Sequence[Target], files: Iterable[AudioFile]) -> int:
    """Fill ``Target.matches`` by name and header length; returns the number of pairs."""
    # Tracks by what must be equal, then by length: a name is compared with a handful of
    # tracks instead of with every C/D track.
    groups: dict[tuple[object, ...], list[Target]] = {}
    for t in targets:
        t.matches.clear()
        groups.setdefault(t.name.blocking_key, []).append(t)
    lengths = {}
    for key, group in groups.items():
        group.sort(key=lambda t: t.rb_length_s)
        lengths[key] = [t.rb_length_s for t in group]
    pairs = 0
    for f in files:
        key = f.name.blocking_key
        group = groups.get(key)
        if group is None:
            continue
        near = group
        if f.header_s is not None:
            lens = lengths[key]
            unknown = group[: bisect_right(lens, 0.0)]
            lo = max(len(unknown), bisect_left(lens, f.header_s - HEADER_TOLERANCE_S))
            near = unknown + group[lo : bisect_right(lens, f.header_s + HEADER_TOLERANCE_S)]
        own = store.path_key(f.path)
        for t in near:
            found = upgrade_match.match(t.name, f.name)
            if found is not None and not _same_file(t.path, f.path, own):
                t.matches.append((f, found))
                pairs += 1
    return pairs


def _same_file(track_path: str, path: str, key: str) -> bool:
    if store.path_key(track_path) == key:
        return True
    try:
        return Path(track_path).samefile(path)
    except OSError:  # the track's file is missing
        return False


# ── judging ──────────────────────────────────────────────────────────────────


def set_reference_length(target: Target) -> bool:
    """The length a candidate must have; False when nothing tells it.

    The decoded length of the track's own file, else (missing, cut off, undecodable)
    the length Rekordbox knows.
    """
    broken = tiers.DEFECT_CODES & {
        *target.row.get("codes", ()),
    } - {tiers.R_SAMPLE_RATE, tiers.R_MONO}
    decoded = 0.0
    if target.row.get("measured") and not broken:
        row = store.get_measurement(store.path_key(target.path)) or {}
        decoded = float((row.get("decode") or {}).get("decoded_s") or 0.0)
    if decoded > 0:
        target.length_s, target.tolerance_s = decoded, LENGTH_TOLERANCE_S
    elif target.rb_length_s > 0:
        target.length_s, target.tolerance_s = target.rb_length_s, RB_LENGTH_TOLERANCE_S
    else:
        target.length_s = None
    return target.length_s is not None


def _origin_of(path: str, codec: str | None) -> origins.Origin | None:
    """The lossy file ``path`` was made from. A lossy file names itself: that is no origin."""
    found = origins.of_file(path)
    if found is None or (found.name == Path(path).name and found.codec == codec):
        return None
    return found


def _lossy_evidence(target: Target, row: dict[str, Any]) -> str | None:
    """``not_better``, a doubt, or None for a candidate that was cut by a lossy encoder."""
    made_from_lossy = not {tiers.FLAG_CONVERTED, tiers.FLAG_INFLATED}.isdisjoint(row["flags"])
    cut, current = row.get("cutoff_hz"), target.row.get("cutoff_hz")
    if row.get("hard_edge") and cut and current and cut <= current + tiers.BOUNDARY_CHECK_HZ:
        return "not_better" if made_from_lossy else DOUBT_SAME_EDGE
    return DOUBT_CONVERTED if made_from_lossy else None


@dataclass(frozen=True)
class Judged:
    outcome: str  # upgrade | doubtful | not_better | other_length | unreadable
    facts: dict[str, Any] = field(default_factory=dict)
    tier: str = ""
    delta_s: float = 0.0


def judge(
    target: Target,
    file: AudioFile,
    found: upgrade_match.Match,
    measurement: dict[str, Any],
    origin: origins.Origin | None,
    override: dict[str, Any] | None = None,
) -> Judged:
    """Whether ``file`` is a better copy of ``target``'s recording."""
    decoded = float((measurement.get("decode") or {}).get("decoded_s") or 0.0)
    if decoded <= 0 or target.length_s is None:
        return Judged("unreadable")
    delta = decoded - target.length_s
    if abs(delta) > target.tolerance_s:
        return Judged("other_length", delta_s=delta)
    key = store.path_key(file.path)
    row = scanner.evaluate_track(
        {"path": file.path, "TotalTime": target.length_s},
        {key: measurement},
        {key: override} if override else {},
        {key: origin} if origin else {},
    )
    if not row.get("measured"):  # changed since it was measured: the tier is a guess
        return Judged("unreadable")
    tier = row.get("tier")
    if tier not in tiers.RANK or tiers.RANK[tier] >= tiers.RANK[target.tier]:
        return Judged("not_better", tier=tier or "")
    evidence = _lossy_evidence(target, row)
    if evidence == "not_better":
        return Judged("not_better", tier=tier)
    doubts = [*found.doubts, *([evidence] if evidence else [])]
    doubts += [
        c for c in _DOUBT_CODES if c in row["codes"] and c not in target.row.get("codes", ())
    ]
    # Rolls off low without a hard edge: a dull master, or a lossy source blurred by a
    # resampler. The audit does not rate that, an offer must not be built on it.
    analysis = scanner._current_analysis(key, measurement)
    rolloff = tiers.spectral_rating(analysis, row.get("sample_rate")).rolloff_tier
    if tiers.RANK[tiers.worse(tier, rolloff) or tier] >= tiers.RANK[target.tier]:
        doubts.append(DOUBT_ROLLOFF)
    facts = {
        "title": file.title,
        "artist": file.artist,
        "length_s": round(decoded, 2),
        "track_length_s": round(target.length_s, 2),
        "doubts": doubts,
        **{
            k: row.get(k)
            for k in (
                "codec",
                "kbps",
                "sample_rate",
                "paper_tier",
                "spectral_tier",
                "cutoff_hz",
                "flags",
                "codes",
                "source",
            )
        },
        "current": {k: target.row.get(k) for k in ("codec", "kbps", "cutoff_hz", "codes")},
    }
    return Judged(
        upgrade_store.DOUBTFUL if doubts else upgrade_store.UPGRADE, facts, tier, round(delta, 2)
    )


# ── background scan ──────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Request:
    folder: Path
    extensions: frozenset[str]
    tracks: Sequence[dict[str, Any]]
    track_ids: frozenset[str] | None = None
    workers: int = scanner.DEFAULT_WORKERS


class UpgradeScanner:
    """One background search at a time; ``status()`` is cheap enough to poll."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._running = False
        self._status: dict[str, Any] = {"state": "idle", "phase": None}

    def start(self, request: Request) -> dict[str, Any]:
        with self._lock:
            if self._running:
                raise scanner.ScanBusyError("an upgrade scan is already running")
            self._stop.clear()
            self._running = True
            self._status = {
                "state": "running",
                "phase": "index",
                "folder": str(request.folder),
                "done": 0,
                "total": 0,
                "files": 0,
                "truncated": False,
                "targets": 0,
                "unmeasured_tracks": 0,
                "pairs": 0,
                "measured": 0,
                "cached": 0,
                "failed": 0,
                "skipped_tracks": 0,
                "upgrade": 0,
                "doubtful": 0,
                "not_better": 0,
                "other_length": 0,
                "unreadable": 0,
                "started_at": time.time(),
                "finished_at": None,
                "last_error": None,
            }
            self._thread = threading.Thread(
                target=self._run, args=(request,), name="quality-upgrades", daemon=True
            )
            self._thread.start()
        return self.status()

    def stop(self) -> dict[str, Any]:
        with self._lock:
            if self._running:
                self._stop.set()
                self._status["state"] = "stopping"
        return self.status()

    def wait(self, timeout: float | None = None) -> bool:
        """Join the scan (tests / shutdown). True when none is running."""
        if self._thread is not None:
            self._thread.join(timeout)
        return not self.is_running()

    def is_running(self) -> bool:
        with self._lock:
            return self._running

    def status(self) -> dict[str, Any]:
        with self._lock:
            s = dict(self._status)
        if s.get("started_at"):
            s["elapsed_s"] = round((s["finished_at"] or time.time()) - s["started_at"], 1)
        return s

    def _set(self, **values: Any) -> None:
        with self._lock:
            self._status.update(values)

    def _count(self, key: str) -> None:
        with self._lock:
            self._status[key] += 1

    def _run(self, request: Request) -> None:
        state = "failed"
        try:
            self._search(request)
            state = "stopped" if self._stop.is_set() else "finished"
        except Exception as e:  # the thread's last frame: without it the state stays "running"
            logger.exception("upgrades: scan failed")
            self._set(last_error=type(e).__name__)
        with self._lock:
            self._status.update(state=state, phase=None, finished_at=time.time())
            self._running = False
            s = self._status
            logger.info(
                "upgrades: scan %s: %d files, %d targets, %d pairs, %d upgrades, %d doubtful",
                *(s[k] for k in ("state", "files", "targets", "pairs", "upgrade", "doubtful")),
            )

    def _each(self, phase: str, items: Sequence[T], workers: int, fn: Callable[[T], None]) -> None:
        """Run ``fn`` over ``items`` in daemon threads until done or stopped."""
        self._set(phase=phase, done=0, total=len(items))
        q: queue.Queue[T] = queue.Queue()
        for item in items:
            q.put(item)

        def work() -> None:
            while not self._stop.is_set():
                try:
                    item = q.get_nowait()
                except queue.Empty:
                    return
                try:
                    fn(item)
                except Exception as e:  # one broken file must not end the scan
                    logger.warning("upgrades: %s failed (%s)", phase, type(e).__name__)
                    self._count("failed")
                    self._set(last_error=type(e).__name__)
                self._count("done")

        threads = [
            threading.Thread(target=work, name=f"quality-upgrades-{phase}-{i}", daemon=True)
            for i in range(max(1, min(scanner.MAX_WORKERS, workers, len(items))))
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

    def _search(self, request: Request) -> None:
        stopped = self._stop.is_set
        scanner.clear_caches()  # a file changed in the last minute would keep its old size
        paths, truncated = walk_audio(request.folder, request.extensions, stopped)
        self._set(files=len(paths), truncated=truncated)
        files: list[AudioFile] = []
        self._each("index", paths, request.workers, lambda p: files.append(read_file(p)))
        if stopped():
            return
        self._set(phase="match")
        files.sort(key=lambda f: f.path)
        targets, unmeasured = weak_tracks(request.tracks, request.track_ids)
        looked_at = {t.track_id for t in targets}
        pair(targets, files)
        targets = [t for t in targets if t.matches]

        # The tier to beat and the length to meet come from the track's own file.
        todo = [t for t in targets if t.row.get("exists") and not t.row.get("measured")]
        if todo and not stopped():
            listing = probe.DirListingCache()

            def measure_track(t: Target) -> None:
                scanner.scan_one(
                    scanner.ScanJob(t.track_id, t.path, t.title), False, listing, stopped
                )

            self._each("tracks", todo, request.workers, measure_track)
            if stopped():
                return
            wanted = {t.track_id: t for t in targets}
            fresh, unmeasured = weak_tracks(request.tracks, wanted.keys())
            for t in fresh:
                t.matches = wanted[t.track_id].matches
            targets = fresh
        ready = [
            t
            for t in targets
            if (t.row.get("measured") or not t.row.get("exists")) and set_reference_length(t)
        ]
        unjudged = {t.track_id for t in targets} - {t.track_id for t in ready}
        self._set(
            targets=len(looked_at),
            unmeasured_tracks=unmeasured,
            pairs=sum(len(t.matches) for t in ready),
            skipped_tracks=len(unjudged),
        )
        keep = self._judge_all(ready, request)
        keep |= {
            (t.track_id, store.path_key(f.path))
            for t in targets
            if t.track_id in unjudged
            for f, _ in t.matches
        }
        if not stopped() and not truncated:
            only = None if request.track_ids is None else request.track_ids
            upgrade_store.drop_open(str(request.folder), only, keep)

    def _judge_all(self, targets: Sequence[Target], request: Request) -> set[tuple[str, str]]:
        """Measure every paired file once and store what is better; returns what to keep."""
        by_file: dict[str, list[tuple[Target, AudioFile, upgrade_match.Match]]] = {}
        for t in targets:
            for f, m in t.matches:
                by_file.setdefault(f.path, []).append((t, f, m))
        library = {
            store.path_key(str(t["path"])): str(t.get("ID") or t.get("id") or "")
            for t in request.tracks
            if t.get("path") and not scanner.is_stream(str(t["path"]))
        }
        overrides = store.all_overrides()
        listing = probe.DirListingCache()
        keep: set[tuple[str, str]] = set()

        def judge_file(path: str) -> None:
            key = store.path_key(path)
            entries = by_file[path]
            # Until it is judged: a tool that failed says nothing about an older finding.
            keep.update((t.track_id, key) for t, _, _ in entries)
            sig = probe.file_signature(path)
            if sig is None:
                self._count("unreadable")
                return
            measurement = self._measure(path, key, sig, listing)
            if measurement is None:
                return
            origin = _origin_of(path, (measurement.get("probe") or {}).get("codec"))
            for t, f, m in entries:
                judged = judge(t, f, m, measurement, origin, overrides.get(key))
                self._count(judged.outcome)
                if judged.outcome not in (upgrade_store.UPGRADE, upgrade_store.DOUBTFUL):
                    keep.discard((t.track_id, key))
                    continue
                track_sig = probe.file_signature(t.path)
                upgrade_store.save(
                    {
                        "track_id": t.track_id,
                        "track_path": t.path,
                        "track_name": upgrade_store.track_name(t.artist, t.title),
                        "track_size": track_sig[0] if track_sig else None,
                        "track_mtime_ns": track_sig[1] if track_sig else None,
                        "path": path,
                        "path_key": key,
                        "size": sig[0],
                        "mtime_ns": sig[1],
                        "verdict": judged.outcome,
                        "tier": judged.tier,
                        "current_tier": t.tier,
                        "score": m.score,
                        "delta_s": judged.delta_s,
                        "facts": {**judged.facts, "library_track_id": library.get(key)},
                    }
                )

        self._each("measure", sorted(by_file), request.workers, judge_file)
        return keep

    def _measure(
        self, path: str, key: str, sig: tuple[int, int], listing: probe.DirListingCache
    ) -> dict[str, Any] | None:
        """The audit's measurement of the file (a library file has one), else a new one."""
        for row in (store.get_measurement(key), upgrade_store.get_file(key)):
            if (
                row is not None
                and scanner._row_is_current(row, sig)
                and row["analysis_version"] == scanner.ANALYSIS_VERSION
            ):
                self._count("cached")
                return row
        record = scanner.measure_file(path, listing, self._stop.is_set)
        if record is None:  # stopped
            return None
        self._count("measured")
        upgrade_store.put_file(
            key, sig, (scanner.MEASURE_VERSION, scanner.ANALYSIS_VERSION), record
        )
        return upgrade_store.get_file(key)


finder = UpgradeScanner()
