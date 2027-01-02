"""Resumable background scan + report / re-format plan assembly.

The scan measures one file per worker at a time (ffprobe, the lossy original
beside a converted file, LAME header, full decode -> spectrum) and writes each
result to the own store the moment it is done. Stopping kills the in-flight
decodes and keeps everything finished; starting again skips every file whose
stored row still matches its (size, mtime_ns) and the current pipeline - that
is the resume. Nothing here writes audio, ANLZ or ``master.db``.

The report joins the library's track list with the store: measured tracks get
the full verdict, the rest a provisional paper tier from Rekordbox fields and
file size (no ffprobe), so the view is useful before the first scan.
"""

from __future__ import annotations

import logging
import queue
import sqlite3
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import origins, probe, store, tiers

if TYPE_CHECKING:
    from .spectrum import ProfileAnalysis

logger = logging.getLogger("QUALITY_AUDIT")

#: Bump when the decode or the profile computation changes (forces re-decode).
MEASURE_VERSION = 1
#: Bump when analyse_profile() changes; rows are re-analysed from the stored profile.
ANALYSIS_VERSION = 2

DEFAULT_WORKERS = 2
MAX_WORKERS = 4
#: File-signature cache lifetime for report refreshes (s).
SIG_TTL_S = 60.0
#: Directory-listing cache lifetime (s).
LISTING_TTL_S = 300.0
STREAMING_PREFIXES = ("soundcloud:", "spotify:", "tidal:", "beatport:")


class ScanBusyError(RuntimeError):
    """A scan is already running."""


class ToolFailure(RuntimeError):
    """ffprobe / ffmpeg did not run, was ended from outside or stalled: nothing about the file.

    Not stored - a stored row would rate the file D (undecodable / truncated) and
    keep it cached; unstored, the next scan measures it again.
    """


@dataclass(frozen=True)
class ScanJob:
    track_id: str
    path: str
    title: str = ""


def is_stream(path: str) -> bool:
    return not path or path.startswith(STREAMING_PREFIXES)


# ── measurement ──────────────────────────────────────────────────────────────


def measure_file(
    path: str,
    listing: probe.DirListingCache,
    should_stop: Callable[[], bool] | None = None,
) -> dict[str, Any] | None:
    """Measure one file. Returns the store record, or None when stopped mid-decode."""
    # numpy loads with the first measurement, not when app.main imports the router.
    from . import spectrum

    started = time.monotonic()
    info = probe.ffprobe(path)
    if probe.is_tool_error(info.error):
        raise ToolFailure(info.error)
    source: dict[str, Any] | None = None
    if not info.error and probe.is_lossless_codec(info.codec):
        original = probe.find_lossy_original(path, listing)
        if original:
            src_info = probe.ffprobe(original)
            if probe.is_tool_error(src_info.error):  # else the paper tier loses the original
                raise ToolFailure(src_info.error)
            source = {"name": Path(original).name, "probe": src_info.to_dict()}
    encoder = probe.mp3_encoder_settings(path) if (info.codec or "") == "mp3" else None
    decode: dict[str, Any] | None = None
    profile_blob: bytes | None = None
    analysis: dict[str, Any] | None = None
    if not info.error and info.sample_rate and info.channels:
        d = probe.decode_profile(path, info.sample_rate, info.channels, should_stop)
        if d.stopped:
            return None
        if d.timed_out:  # stalled read or hung decoder; stored it would rate "truncated" (D)
            raise ToolFailure(f"ffmpeg decode timeout ({probe.DECODE_TIMEOUT_S} s)")
        if probe.tool_failed(d.returncode) or (d.error_text or "").startswith("ffmpeg-start:"):
            raise ToolFailure(f"ffmpeg rc={d.returncode} {d.error_text or ''}".strip())
        st = d.stats
        decode = {
            "decoded_s": round(d.decoded_s, 3),
            "error_lines": d.error_lines,
            "error_text": d.error_text,
            "returncode": d.returncode,
            "sample_rate": d.sample_rate,
            "channels": d.channels,
            "n_fft": d.n_fft,
            "frames_total": st.frames_total if st else 0,
            "frames_profile": st.frames_profile if st else 0,
            "peak": st.peak if st else 0,
            "clip_samples": st.clip_samples if st else 0,
            "samples": st.samples if st else 0,
            "side_ratio_db": None
            if (st is None or st.side_ratio_db is None)
            else round(st.side_ratio_db, 1),
            "decode_s": round(d.elapsed_s, 3),
        }
        if d.profile is not None:
            profile_blob = spectrum.profile_to_bytes(d.profile)
        analysis = spectrum.analyse_profile(d.profile, d.sample_rate).to_dict()
    return {
        "probe": info.to_dict(),
        "source": source,
        "encoder": encoder,
        "decode": decode,
        "profile": profile_blob,
        "analysis": analysis,
        "elapsed_ms": round((time.monotonic() - started) * 1000),
    }


def _row_is_current(row: dict[str, Any] | None, sig: tuple[int, int] | None) -> bool:
    return (
        row is not None
        and sig is not None
        and row.get("size") == sig[0]
        and row.get("mtime_ns") == sig[1]
        and row.get("measure_version") == MEASURE_VERSION
    )


def scan_one(
    job: ScanJob,
    rescan: bool,
    listing: probe.DirListingCache,
    should_stop: Callable[[], bool],
) -> str:
    """Measure + store one job. Outcome: measured | cached | missing | failed | stopped."""
    key = store.path_key(job.path)
    sig = probe.file_signature(job.path)
    if sig is None:
        return "missing"
    if not rescan and _row_is_current(store.get_measurement(key), sig):
        return "cached"
    rec = measure_file(job.path, listing, should_stop)
    if rec is None:
        return "stopped"
    rec["source"] = origins.settle(job.path, job.track_id, sig, rec["source"])
    store.put_measurement(
        key,
        size=sig[0],
        mtime_ns=sig[1],
        measure_version=MEASURE_VERSION,
        elapsed_ms=rec["elapsed_ms"],
        probe=rec["probe"],
        source=rec["source"],
        encoder=rec["encoder"],
        decode=rec["decode"],
        profile=rec["profile"],
        analysis_version=ANALYSIS_VERSION,
        analysis=rec["analysis"],
        track_id=job.track_id,
    )
    return "failed" if rec["probe"].get("error") else "measured"


# ── background scanner ───────────────────────────────────────────────────────


class QualityScanner:
    """One background scan at a time; status() is cheap enough to poll."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        #: Workers that have not reached their exit block yet. The last one out
        #: sets the final state; ``is_alive()`` of the others cannot decide that,
        #: a worker that just left the lock is still alive for a moment.
        self._active = 0
        self._status: dict[str, Any] = {"state": "idle", "total": 0, "done": 0}
        self._current: dict[str, str] = {}
        self._times: list[float] = []

    def is_running(self) -> bool:
        with self._lock:
            return self._active > 0

    def start(self, jobs: list[ScanJob], workers: int = DEFAULT_WORKERS, rescan: bool = False):
        workers = max(1, min(MAX_WORKERS, int(workers)))
        with self._lock:
            if self._active > 0:
                raise ScanBusyError("a quality scan is already running")
            self._stop.clear()
            q: queue.Queue[ScanJob] = queue.Queue()
            for job in jobs:
                q.put(job)
            self._current = {}
            self._times = []
            self._status = {
                "state": "running",
                "total": len(jobs),
                "done": 0,
                "measured": 0,
                "cached": 0,
                "missing": 0,
                "failed": 0,
                "workers": workers,
                "rescan": rescan,
                "started_at": time.time(),
                "finished_at": None,
                "last_error": None,
            }
            listing = probe.DirListingCache()
            self._active = workers
            self._threads = [
                threading.Thread(
                    target=self._work,
                    args=(q, rescan, listing),
                    name=f"quality-scan-{i}",
                    daemon=True,
                )
                for i in range(workers)
            ]
            for t in self._threads:
                t.start()
        logger.info("quality scan started: %d jobs, %d workers", len(jobs), workers)
        return self.status()

    def stop(self) -> dict[str, Any]:
        with self._lock:
            if self._active > 0:
                self._stop.set()
                self._status["state"] = "stopping"
        return self.status()

    def wait(self, timeout: float | None = None) -> bool:
        """Join the workers (tests / shutdown). True when all are gone."""
        deadline = None if timeout is None else time.monotonic() + timeout
        for t in list(self._threads):
            left = None if deadline is None else max(0.0, deadline - time.monotonic())
            t.join(left)
        return not self.is_running()

    def _work(self, q: queue.Queue[ScanJob], rescan: bool, listing: probe.DirListingCache):
        name = threading.current_thread().name
        while not self._stop.is_set():
            try:
                job = q.get_nowait()
            except queue.Empty:
                break
            with self._lock:
                self._current[name] = job.title or Path(job.path).name
            t0 = time.monotonic()
            try:
                outcome = scan_one(job, rescan, listing, self._stop.is_set)
            except Exception as e:  # one broken file must not end the scan
                logger.warning("quality scan: track %s failed (%s)", job.track_id, type(e).__name__)
                outcome = "failed"
                with self._lock:
                    self._status["last_error"] = type(e).__name__
            with self._lock:
                self._current.pop(name, None)
                if outcome != "stopped":
                    self._status["done"] += 1
                    self._status[outcome] = self._status.get(outcome, 0) + 1
                    if outcome == "measured":
                        self._times.append(time.monotonic() - t0)
        with self._lock:
            self._current.pop(name, None)
            self._active -= 1
            if self._active == 0:
                stopped = self._stop.is_set() and self._status["done"] < self._status["total"]
                self._status["state"] = "stopped" if stopped else "finished"
                self._status["finished_at"] = time.time()
                logger.info(
                    "quality scan %s: %d/%d done (%d measured, %d cached)",
                    self._status["state"],
                    self._status["done"],
                    self._status["total"],
                    self._status.get("measured", 0),
                    self._status.get("cached", 0),
                )

    def status(self) -> dict[str, Any]:
        with self._lock:
            s = dict(self._status)
            s["current"] = sorted(self._current.values())
            times = list(self._times)
        if times:
            per_track = sum(times) / len(times)
            s["avg_track_s"] = round(per_track, 3)
            remaining = max(0, s.get("total", 0) - s.get("done", 0))
            workers = max(1, int(s.get("workers") or 1))
            s["eta_s"] = round(remaining * per_track / workers) if s["state"] == "running" else None
        else:
            s["avg_track_s"] = None
            s["eta_s"] = None
        if s.get("started_at"):
            end = s.get("finished_at") or time.time()
            s["elapsed_s"] = round(end - s["started_at"], 1)
        return s


scanner = QualityScanner()


# ── report ───────────────────────────────────────────────────────────────────


class _TtlCache:
    def __init__(self, ttl: float) -> None:
        self.ttl = ttl
        self._data: dict[str, tuple[float, Any]] = {}
        self._lock = threading.Lock()

    def get(self, key: str, compute: Callable[[], Any]) -> Any:
        now = time.monotonic()
        with self._lock:
            hit = self._data.get(key)
            if hit is not None and now - hit[0] < self.ttl:
                return hit[1]
        value = compute()
        with self._lock:
            self._data[key] = (now, value)
        return value

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


_sig_cache = _TtlCache(SIG_TTL_S)
_listing_holder: dict[str, Any] = {"at": 0.0, "listing": probe.DirListingCache()}


def _listing() -> probe.DirListingCache:
    if time.monotonic() - _listing_holder["at"] > LISTING_TTL_S:
        _listing_holder["listing"] = probe.DirListingCache()
        _listing_holder["at"] = time.monotonic()
    return _listing_holder["listing"]


def clear_caches() -> None:
    """Forget file signatures + directory listings (tests, after file operations)."""
    _sig_cache.clear()
    # Not "at" = 0.0: monotonic() counts from boot, so within the TTL that is not in the past.
    _listing_holder["listing"] = probe.DirListingCache()


def _signature(path: str) -> tuple[int, int] | None:
    return _sig_cache.get(path, lambda: probe.file_signature(path))


def adopt_moved(tracks: Iterable[dict[str, Any]]) -> int:
    """Move the store rows of renamed or relinked files to the track's new path.

    Smart Rename, Rekordbox's relocate and the format converter give a track a new
    path. Keyed by the path alone, its measurement and the user's override were lost
    (a whole-library rename threw away the whole scan; review PR #139). A row moves
    to a track that has none when no track uses the row's path and its file is gone:
    matched by track ID, else by a (size, mtime_ns) no other such row or track
    shares. Rows written before they carried the track ID get it. Returns rows moved.
    """
    live: dict[str, tuple[str, str]] = {}
    for t in tracks:
        path = str(t.get("path") or "")
        if not is_stream(path):
            live[store.path_key(path)] = (str(t.get("ID") or t.get("id") or ""), path)
    moved = 0
    for table in store.TABLES:
        rows = store.identities(table)
        store.stamp_track_ids(
            table,
            [(k, tid) for k, (tid, _) in live.items() if tid and k in rows and not rows[k][0]],
        )
        orphans = {k: v for k, v in rows.items() if k not in live}
        misses = [k for k in live if k not in rows]
        if orphans and misses:
            moved += store.move_rows(table, _moves(live, orphans, misses))
    return moved


def _moves(
    live: dict[str, tuple[str, str]],
    orphans: dict[str, tuple[str | None, int | None, int | None]],
    misses: list[str],
) -> list[tuple[str, str, str]]:
    """``(old key, new key, track ID)`` for every miss exactly one orphan belongs to."""
    gone_at: dict[str, bool] = {}

    def gone(key: str) -> bool:  # a row whose file is still there stays with that file
        if key not in gone_at:
            gone_at[key] = probe.file_signature(key) is None
        return gone_at[key]

    by_tid: dict[str, list[str]] = {}
    for key, (tid, _, _) in orphans.items():
        if tid:
            by_tid.setdefault(tid, []).append(key)
    moves: list[tuple[str, str, str]] = []
    left: list[str] = []
    for new in misses:
        tid = live[new][0]
        cands = [k for k in by_tid.get(tid, []) if gone(k)] if tid else []
        if len(cands) == 1:
            moves.append((cands[0], new, tid))
        elif not cands:
            left.append(new)
    taken = {old for old, _, _ in moves}
    by_sig: dict[tuple[int, int], list[str]] = {}
    for key, (_, size, mtime_ns) in orphans.items():
        if key not in taken and size is not None and mtime_ns is not None and gone(key):
            by_sig.setdefault((size, mtime_ns), []).append(key)
    if by_sig and left:  # only then the misses' signatures are worth a stat
        sig_of = {k: _signature(live[k][1]) for k in left}
        misses_per_sig = Counter(sig_of.values())
        for new, sig in sig_of.items():
            cands = by_sig.get(sig, []) if sig else []
            if len(cands) == 1 and misses_per_sig[sig] == 1:
                moves.append((cands[0], new, live[new][0]))
    return moves


def _current_analysis(key: str, row: dict[str, Any]) -> ProfileAnalysis | None:
    """The stored analysis, recomputed from the stored profile when its version is old."""
    from . import spectrum

    if row.get("analysis_version") != ANALYSIS_VERSION:
        blob = store.get_profile(key)
        sr = (row.get("decode") or {}).get("sample_rate") or 0
        analysis = spectrum.analyse_profile(spectrum.profile_from_bytes(blob), sr) if blob else None
        store.update_analysis(key, ANALYSIS_VERSION, analysis.to_dict() if analysis else None)
        row["analysis"] = analysis.to_dict() if analysis else None
        row["analysis_version"] = ANALYSIS_VERSION
    a = row.get("analysis")
    if not a:
        return None
    return spectrum.ProfileAnalysis(
        **{k: a.get(k) for k in spectrum.ProfileAnalysis.__dataclass_fields__}
    )


def _measurement_of(decode: dict[str, Any] | None) -> tiers.Measurement | None:
    if not decode:
        return None
    samples = int(decode.get("samples") or 0)
    channels = int(decode.get("channels") or 1)
    clip = int(decode.get("clip_samples") or 0)
    return tiers.Measurement(
        decoded_s=float(decode.get("decoded_s") or 0.0),
        error_lines=int(decode.get("error_lines") or 0),
        frames_profile=int(decode.get("frames_profile") or 0),
        clip_ratio=(clip / (samples * channels)) if samples else 0.0,
        side_ratio_db=decode.get("side_ratio_db"),
        sample_rate=decode.get("sample_rate"),
    )


def _size_kbps(size: int | None, length_s: float) -> int | None:
    if not size or length_s <= 0:
        return None
    return round(size * 8 / length_s / 1000)


def aac_file_kbps(track: Mapping[str, Any]) -> int | None:
    """Bitrate of an .m4a/.mp4/.aac row, by file size and length.

    Rekordbox stores the PCM rate (1411/1536) for AAC. None: another format, no length,
    or a file that cannot be read. An embedded cover counts too: a large one adds tens of
    kbps, so AAC 160 can come out above 186.
    """
    path = str(track.get("path") or "")
    if tiers.file_ext(path) not in tiers._AAC_EXTS:
        return None
    sig = probe.file_signature(path)
    return _size_kbps(sig[0], float(track.get("TotalTime") or 0)) if sig else None


def _known_origins(
    tracks: Iterable[dict[str, Any]], measurements: dict[str, dict[str, Any]]
) -> dict[str, origins.Origin]:
    return origins.sync(tracks, measurements, _listing(), _signature, is_stream)


def library_origins(tracks: Iterable[dict[str, Any]]) -> dict[str, origins.Origin]:
    """``{store.path_key: origin}`` of the tracks whose file was made from a lossy one.

    For code outside the audit that goes by the file extension. A file that cannot be
    reached (drive off) counts by its record. Never raises: without the store a file
    counts as what it looks like.
    """
    tracks = list(tracks)
    try:
        known = _known_origins(tracks, store.all_measurements())
        return {**origins.unreachable(tracks, _signature, is_stream), **known}
    except (sqlite3.Error, OSError) as e:
        logger.warning("quality: origins not readable err=%s", e)
        return {}


def origins_now(tracks: Iterable[dict[str, Any]]) -> dict[str, origins.Origin]:
    """``library_origins`` of a few files for a decision that must not miss a lossy one.

    Looks at the disk, not at signatures and folder listings that may be older than the
    file, and raises (``sqlite3.Error``, ``OSError``) when the store cannot be read.
    """
    return origins.sync(
        tracks,
        store.all_measurements(),
        probe.DirListingCache(),
        probe.file_signature,
        is_stream,
    )


def evaluate_track(
    track: dict[str, Any],
    measurements: dict[str, dict[str, Any]],
    overrides: dict[str, dict[str, Any]],
    known_origins: dict[str, origins.Origin],
) -> dict[str, Any]:
    """Report row for one library track (verdict + the facts behind it)."""
    path = str(track.get("path") or "")
    tid = str(track.get("ID") or track.get("id") or "")
    base = {
        "id": tid,
        "title": track.get("Title") or track.get("Name") or "",
        "artist": track.get("Artist") or "",
        "ext": tiers.file_ext(path) if path else "",
    }
    if is_stream(path):
        return {**base, "stream": True, "tier": None, "flags": [], "reasons": [], "measured": False}
    key = store.path_key(path)
    sig = _signature(path)
    exists = sig is not None
    rb_length = float(track.get("TotalTime") or 0.0)
    row = measurements.get(key)
    current = _row_is_current(row, sig)
    origin = known_origins.get(key)
    probe_info: probe.ProbeInfo | None = None
    source_info: probe.ProbeInfo | None = None
    analysis = None
    measurement = None
    if current and row is not None:
        probe_info = probe.ProbeInfo.from_dict(row.get("probe"))
        src = row.get("source") or None
        source_info = probe.ProbeInfo.from_dict(src.get("probe")) if src else None
        paper = tiers.paper_rating(
            exists=True, probe=probe_info, source=source_info, encoder_settings=row.get("encoder")
        )
        analysis = _current_analysis(key, row)
        measurement = _measurement_of(row.get("decode"))
    else:
        paper = tiers.provisional_paper(
            ext=base["ext"],
            exists=exists,
            rb_bitrate=int(track.get("Bitrate") or 0),
            rb_sample_rate=int(track.get("SampleRate") or 0),
            size_kbps=_size_kbps(sig[0] if sig else None, rb_length),
        )
    if origin is not None:
        paper = tiers.cap_by_origin(paper, origin.codec, origin.kbps)
    # The user's tier persists (user rule 2026-10-24), also after a tag write changed
    # the file's (size, mtime_ns) or a rename its path (adopt_moved); set on another
    # version of the file, it is ``stale``.
    ov = overrides.get(key)
    ov_stale = bool(
        ov is not None
        and ov.get("size") is not None
        and sig is not None
        and (ov["size"], ov["mtime_ns"]) != sig
    )
    verdict = tiers.judge(
        ext=base["ext"],
        paper=paper,
        probe=probe_info,
        analysis=analysis,
        measurement=measurement,
        has_source=source_info is not None or origin is not None,
        rb_length_s=rb_length or None,
        override_tier=ov["tier"] if ov else None,
        override_note=(ov.get("note") or "") if ov else "",
    )
    if verdict.override is not None:
        verdict.override["stale"] = ov_stale
    out = {
        **base,
        **verdict.to_dict(),
        "stream": False,
        "measured": bool(current),
        "stale": bool(row is not None and not current and exists),
        "exists": exists,
        "hard_edge": bool(analysis.hard_edge) if analysis else None,
        "codec": probe_info.codec if probe_info else None,
        "kbps": probe_info.bitrate_kbps if probe_info else (int(track.get("Bitrate") or 0) or None),
        "sample_rate": probe_info.sample_rate
        if probe_info
        else (int(track.get("SampleRate") or 0) or None),
        "source": (
            {"codec": origin.codec, "kbps": origin.kbps}
            if origin is not None
            else {"codec": source_info.codec, "kbps": source_info.bitrate_kbps}
            if source_info is not None
            else None
        ),
    }
    action = tiers.plan_action(verdict)
    if action:
        out["action"], out["action_reason"] = action
    return out


def build_report(tracks: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Rows for every track + summary counts (tiers, paper/spectral matrix, flags)."""
    t0 = time.monotonic()
    tracks = list(tracks)
    adopt_moved(tracks)
    measurements = store.all_measurements()
    overrides = store.all_overrides()
    known = _known_origins(tracks, measurements)
    rows = [evaluate_track(t, measurements, overrides, known) for t in tracks]
    files = [r for r in rows if not r.get("stream")]
    tier_counts = Counter(r["tier"] for r in files if r.get("tier"))
    paper_counts = Counter(r["paper_tier"] for r in files if r.get("paper_tier"))
    measured = [r for r in files if r.get("measured")]
    spectral_counts = Counter(r["spectral_tier"] for r in measured if r.get("spectral_tier"))
    matrix: dict[str, dict[str, int]] = {p: dict.fromkeys(tiers.TIERS, 0) for p in tiers.TIERS}
    for r in measured:
        p, s = r.get("paper_tier"), r.get("spectral_tier")
        if p in matrix and s in tiers.RANK:
            matrix[p][s] += 1
    flag_counts = Counter(f for r in files for f in r.get("flags") or [])
    summary = {
        "total": len(rows),
        "files": len(files),
        "streams": len(rows) - len(files),
        "measured": len(measured),
        "stale": sum(1 for r in files if r.get("stale")),
        "missing": sum(1 for r in files if not r.get("exists")),
        "tiers": {t: tier_counts.get(t, 0) for t in tiers.TIERS},
        "paper_tiers": {t: paper_counts.get(t, 0) for t in tiers.TIERS},
        "spectral_tiers": {t: spectral_counts.get(t, 0) for t in tiers.TIERS},
        "measured_paper_tiers": {
            t: sum(1 for r in measured if r.get("paper_tier") == t) for t in tiers.TIERS
        },
        "matrix": matrix,
        "flags": {f: flag_counts.get(f, 0) for f in tiers.FLAGS},
        "plan": dict(Counter(r["action"] for r in files if r.get("action"))),
        "build_ms": round((time.monotonic() - t0) * 1000),
    }
    return {"summary": summary, "rows": rows}


def _sort_key(r: dict[str, Any]) -> tuple[int, int, str, str]:
    rank = tiers.RANK.get(r.get("tier") or "", -1)
    return (
        -rank,
        -len(r.get("flags") or []),
        (r.get("artist") or "").lower(),
        (r.get("title") or "").lower(),
    )


def filter_rows(
    rows: list[dict[str, Any]],
    *,
    tier: str | None = None,
    flag: str | None = None,
    measured: bool | None = None,
    action: str | None = None,
    q: str | None = None,
) -> list[dict[str, Any]]:
    out = [r for r in rows if not r.get("stream")]
    if tier:
        out = [r for r in out if r.get("tier") == tier]
    if flag:
        out = [r for r in out if flag in (r.get("flags") or [])]
    if measured is not None:
        out = [r for r in out if bool(r.get("measured")) == measured]
    if action:
        out = [r for r in out if r.get("action") == action]
    if q:
        needle = q.lower()
        out = [
            r
            for r in out
            if needle in (r.get("title") or "").lower() or needle in (r.get("artist") or "").lower()
        ]
    return sorted(out, key=_sort_key)


def scan_jobs(
    tracks: Iterable[dict[str, Any]],
    track_ids: set[str] | None = None,
    only_unmeasured: bool = True,
) -> list[ScanJob]:
    """Jobs for the scan, lossless containers first (that is where fakes hide)."""
    tracks = list(tracks)
    adopt_moved(tracks)
    measurements = store.all_measurements() if only_unmeasured else {}
    jobs: list[tuple[int, str, ScanJob]] = []
    for t in tracks:
        path = str(t.get("path") or "")
        tid = str(t.get("ID") or t.get("id") or "")
        if is_stream(path) or (track_ids is not None and tid not in track_ids):
            continue
        if only_unmeasured:
            sig = _signature(path)
            if sig is not None and _row_is_current(measurements.get(store.path_key(path)), sig):
                continue
        ext = tiers.file_ext(path)
        order = 0 if ext in (".flac", ".wav", ".aif", ".aiff") else 1
        jobs.append((order, path.lower(), ScanJob(tid, path, str(t.get("Title") or ""))))
    jobs.sort(key=lambda j: (j[0], j[1]))
    return [j[2] for j in jobs]


def failed_track_ids(tracks: Iterable[dict[str, Any]]) -> set[str]:
    """Tracks whose stored measurement could not open or fully decode the file.

    Rekordbox holds some files open while it runs; those fail here and are worth
    one more try once it is closed.
    """
    tracks = list(tracks)
    adopt_moved(tracks)
    measurements = store.all_measurements()
    out: set[str] = set()
    for t in tracks:
        path = str(t.get("path") or "")
        if is_stream(path):
            continue
        row = measurements.get(store.path_key(path))
        if row is None:
            continue
        dec = row.get("decode") or {}
        if (
            (row.get("probe") or {}).get("error")
            or not dec
            or dec.get("returncode") not in (0, None)
            or dec.get("error_lines")
        ):
            out.add(str(t.get("ID") or t.get("id") or ""))
    return out


def track_detail(track: dict[str, Any]) -> dict[str, Any]:
    """Report row + raw measurement for one track (detail drawer)."""
    path = str(track.get("path") or "")
    measurements = store.all_measurements() if not is_stream(path) else {}
    known = _known_origins([track], measurements)
    row = evaluate_track(track, measurements, store.all_overrides(), known)
    if not is_stream(path):
        m = measurements.get(store.path_key(path))
        if m is not None:
            row["measurement"] = {
                "measured_at": m.get("measured_at"),
                "elapsed_ms": m.get("elapsed_ms"),
                "probe": m.get("probe"),
                "source": m.get("source"),
                "encoder": m.get("encoder"),
                "decode": m.get("decode"),
                "analysis": m.get("analysis"),
            }
    return row
