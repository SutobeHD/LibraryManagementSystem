"""Twins that are different files with the same audio.

Fingerprinting a whole library takes minutes, so only plausible pairs are compared: same
file size, same artist + title, or same file name (copy suffix aside) with about the same
length. What they are is decided by sound alone, with the Duplicate Finder's matcher and
fingerprint cache: ``exact`` (identical audio) and ``encode`` (other encode of the same
recording). Its ``partial`` class (trimmed / edited) is no twin.
"""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app import duplicate_scan

from . import files
from .defects import TWIN_AUDIO, Item, Report, StageFn, twin_item
from .source import Cancelled, Track

logger = logging.getLogger("XML_CLEANER")

MAX_LENGTH_DIFF_S = 3.0
WORKERS = 2
_POLL_S = 0.3
_MIN_KEY = 4
_NOISE = re.compile(r"[\W_]+")
_COPY_SUFFIX = re.compile(r"(?:\s*\(\d{1,2}\)|\s*-\s*(?:copy|kopie)(?:\s*\(\d{1,2}\))?|_\d)$", re.I)
_LOSSLESS = frozenset({"wav", "aif", "aiff", "flac"})


def _key(text: str) -> str:
    return _NOISE.sub("", text.casefold())


def _seconds(track: Track) -> float | None:
    try:
        value = float(track.attrs.get("TotalTime", ""))
    except ValueError:
        return None
    return value if value > 0 else None


def candidates(report: Report) -> list[int]:
    """One track per file that has a plausible partner, in file order."""
    buckets: dict[tuple[str, str], list[int]] = defaultdict(list)
    seen: set[object] = set()
    for t, f in zip(report.index.tracks, report.files, strict=True):
        if f.state != files.OK or f.identity in seen:
            continue
        seen.add(f.identity)
        buckets["size", str(f.size)].append(t.index)
        stem = re.split(r"[\\/]", f.path)[-1].rpartition(".")[0]
        names = {
            _key(t.attrs.get("Artist", "") + t.attrs.get("Name", "")),
            _key(_COPY_SUFFIX.sub("", stem)),
        }
        for name in names:
            if len(name) >= _MIN_KEY:
                buckets["name", name].append(t.index)
    picked: set[int] = set()
    for (kind, _), members in buckets.items():
        if len(members) < 2:
            continue
        if kind == "size":
            picked.update(members)
            continue
        lengths = {i: _seconds(report.index.tracks[i]) for i in members}
        for a in members:
            for b in members:
                la, lb = lengths[a], lengths[b]
                if a != b and (la is None or lb is None or abs(la - lb) <= MAX_LENGTH_DIFF_S):
                    picked.add(a)
                    break
    return sorted(picked)


def _quality(report: Report, i: int) -> tuple[Any, ...]:
    """Default pick: cue points first (they cannot move to another file), then quality."""
    track, file = report.index.tracks[i], report.files[i]
    ext = file.path.rpartition(".")[2].lower()
    lossless = ext in _LOSSLESS or "ALAC" in track.attrs.get("Kind", "")
    rate = track.attrs.get("BitRate", "")
    kbps = int(rate) if rate.isascii() and rate.isdigit() else 0
    return bool(track.cues), lossless, kbps, len(track.cues), report.usage[i], -i


def _items(report: Report, groups: list[dict[str, Any]], by_path: dict[str, int]) -> list[Item]:
    same_file: dict[object, list[int]] = defaultdict(list)
    for t, f in zip(report.index.tracks, report.files, strict=True):
        if f.state == files.OK:
            same_file[f.identity].append(t.index)
    out: list[Item] = []
    for group in groups:
        rows = [
            r
            for r in group["members"]
            if r["match_class"]
            in (
                duplicate_scan.KIND_REFERENCE,
                duplicate_scan.KIND_EXACT,
                duplicate_scan.KIND_ENCODE,
            )
            and files.path_key(r["path"]) in by_path
        ]
        if len(rows) < 2:
            continue
        # Every entry of each file: merging one of two entries would leave the other behind.
        members = sorted(
            i
            for r in rows
            for i in same_file[report.files[by_path[files.path_key(r["path"])]].identity]
        )
        worst = min(r["confidence"] for r in rows)
        exact = all(r["match_class"] != duplicate_scan.KIND_ENCODE for r in rows)
        item = twin_item(
            report,
            members,
            "identical audio" if exact else "same recording, other encode",
            "" if exact else f"{worst:.0%} alike",
        )
        item.keep = item.track = max(members, key=lambda i: _quality(report, i))
        out.append(item)
    out.sort(key=lambda i: i.members[0])
    return out


def find(
    report: Report,
    stage: StageFn = lambda _name, _done, _total: None,
    cancelled: Callable[[], bool] = lambda: False,
    *,
    cache_path: Path | None = None,
    fingerprint_fn: duplicate_scan.FingerprintFn | None = None,
) -> None:
    """Add ``twin_audio`` items to ``report``. A decoder problem becomes ``audio_note``."""
    picked = candidates(report)
    by_path = {files.path_key(report.files[i].path): i for i in picked}
    report.audio_files = len(by_path)
    if len(by_path) < 2:
        return
    paths = [report.files[i].path for i in picked]
    job_id = f"xml-cleaner-{uuid.uuid4().hex}"
    job: dict[str, Any] = {"status": "running", "total": len(paths), "done": 0, "groups": []}

    async def _run() -> None:
        task = asyncio.create_task(
            duplicate_scan.run_scan(
                job_id,
                job,
                paths,
                workers=WORKERS,
                cache_path=cache_path,
                fingerprint_fn=fingerprint_fn,
            )
        )
        while not task.done():
            stage("audio", int(job["done"]), len(paths))
            if cancelled():
                duplicate_scan.request_cancel(job_id)
            await asyncio.wait({task}, timeout=_POLL_S)
        await task

    asyncio.run(_run())
    if cancelled() or job["status"] == "cancelled":
        raise Cancelled
    if job["status"] != "done":
        report.audio_note = str(job.get("error") or "the audio comparison failed")
        logger.warning("op=audio_twins status=%s err=%s", job["status"], report.audio_note)
        return
    stage("audio", len(paths), len(paths))
    failed = int(job.get("failed") or 0)
    if failed:
        report.audio_note = f"{failed} of {len(paths)} files could not be decoded"
    report.items[TWIN_AUDIO] = _items(report, job["groups"], by_path)
