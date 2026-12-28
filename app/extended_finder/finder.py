"""Background SoundCloud search and the merged list of longer versions per track.

The own library is always asked first and needs no scan: ``overview`` works it out from
the loaded tracks. ``scan`` only adds SoundCloud: one search per track, at most
``MAX_CALLS`` per run with a pause between two calls, answers cached in ``store``. A whole
library therefore takes several runs; every run goes on where the last one stopped.

A run never fails because of SoundCloud. No login, an expired one, a rate limit or a dead
connection end the SoundCloud part with a plain note; the library hits stay.
"""

from __future__ import annotations

import logging
import threading
import uuid
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import urlsplit

import requests

from app import soundcloud_api as sc
from app import soundcloud_auth as sc_auth
from app.external_track_match import Candidate

from . import store, titles
from .library import Hit, LibraryIndex, as_candidate, rank, same_length
from .scoring import LIBRARY, SOUNDCLOUD, active_weights, score_candidate, seconds

logger = logging.getLogger("EXTENDED_FINDER")

#: SoundCloud searches per run, and the pause between two of them.
MAX_CALLS = 300
CALL_PAUSE_S = 0.5
#: Search results looked at per track.
RESULTS_PER_SEARCH = 50
#: SoundCloud hits kept per track.
KEEP_PER_TRACK = 10
#: From this length on a whole-library run takes a track for complete already.
FULL_LENGTH_S = 300.0
#: Give up on SoundCloud after this many failed searches in a row.
MAX_FAILURES = 3

NOTES = {
    "ok": "",
    "not_logged_in": "Not signed in to SoundCloud. Only your own library was searched.",
    "login_expired": "The SoundCloud login has expired. Sign in again to search there.",
    "rate_limited": "SoundCloud asked for a break. Start the search again later.",
    "unreachable": "SoundCloud did not answer. Start the search again later.",
    "call_limit": "The search limit of one run is reached. Start it again to go on.",
}


class ScanBusyError(RuntimeError):
    """A search is already running."""


@dataclass
class ScanJob:
    """Progress of one run."""

    job_id: str
    total: int
    state: str = "running"  # running | done | stopped | failed
    done: int = 0
    cached: int = 0
    calls: int = 0
    failed: int = 0
    found_tracks: int = 0
    not_searched: int = 0
    soundcloud: str = "ok"
    counts: Counter[str] = field(default_factory=Counter)

    def as_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["counts"] = dict(self.counts)
        out["note"] = NOTES[self.soundcloud]
        return out


def search_text(track: Mapping[str, Any]) -> str | None:
    """What to type into SoundCloud's search. None = the tags are too thin to ask."""
    parts = titles.read(track)
    reading = next((r for r in parts.readings if r.names and r.stem), None)
    if reading is None:
        return None
    words = [min(reading.names), reading.stem, *sorted(parts.remixer)]
    return " ".join(dict.fromkeys(" ".join(words).split()))


def wants_search(track: Mapping[str, Any], index: LibraryIndex) -> bool:
    """Whole-library run: only tracks that look like a short version without a long one."""
    parts = titles.read(track)
    length = seconds(track.get("TotalTime"))
    if parts.length_kind == "long" or parts.variants or not 0 < length < FULL_LENGTH_S:
        return False
    return not any(h.score.band == "high" for h in index.longer_versions(track))


def _safe_url(url: Any) -> str:
    """The page on soundcloud.com, or empty: the app offers it as a link."""
    try:
        parts = urlsplit(str(url or ""))
        host = (parts.hostname or "").lower()
    except ValueError:
        return ""
    ours = host == "soundcloud.com" or host.endswith(".soundcloud.com")
    return str(url) if parts.scheme == "https" and ours else ""


def soundcloud_candidate(item: Mapping[str, Any]) -> Candidate:
    """One ``search_tracks`` result → candidate. The uploader stands in for the artist."""
    return Candidate(
        source=SOUNDCLOUD,
        source_id=str(item.get("sc_id") or ""),
        title=str(item.get("title") or ""),
        artist=str(item.get("uploader_name") or ""),
        duration_s=seconds(item.get("duration_ms")) / 1000.0 or None,
        url=_safe_url(item.get("permalink_url")),
    )


def _good_hits(track: Mapping[str, Any], found: Iterable[Candidate]) -> list[Hit]:
    unique = {c.source_id: c for c in found if c.source_id}
    hits = [Hit(c, score_candidate(c, track)) for c in unique.values()]
    return rank(h for h in hits if h.score.band)


class Scanner:
    """One search run at a time, on its own thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._job: ScanJob | None = None

    def start(
        self,
        tracks: Sequence[Mapping[str, Any]],
        *,
        track_ids: Iterable[str] | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        """Start a run over ``track_ids``, or over every track that looks short.

        Raises:
            ScanBusyError: a run is active.
        """
        wanted = None if track_ids is None else {str(t) for t in track_ids}
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise ScanBusyError("A search is already running.")
            total = len(tracks) if wanted is None else len(wanted)
            self._stop.clear()
            self._job = job = ScanJob(job_id=uuid.uuid4().hex, total=total)
            self._thread = threading.Thread(
                target=self._run, args=(job, tracks, wanted, force), name="extended", daemon=True
            )
            self._thread.start()
            return job.as_dict()

    def stop(self) -> None:
        """Ask the run to end after the current search."""
        self._stop.set()

    def wait(self, timeout: float | None = None) -> None:
        """Block until the run has ended."""
        thread = self._thread
        if thread is not None:
            thread.join(timeout)

    def job(self, job_id: str | None = None) -> dict[str, Any] | None:
        """The last run, or None when there is none or it has another ID."""
        job = self._job
        if job is None or (job_id is not None and job.job_id != job_id):
            return None
        return job.as_dict()

    def _run(
        self,
        job: ScanJob,
        tracks: Sequence[Mapping[str, Any]],
        wanted: set[str] | None,
        force: bool,
    ) -> None:
        try:
            if wanted is None:
                index = LibraryIndex(tracks)
                todo = [t for t in tracks if wants_search(t, index)]
            else:
                todo = [t for t in tracks if str(t.get("ID")) in wanted]
            job.total = len(todo)
            self._search_all(job, todo, force)
            job.state = "stopped" if self._stop.is_set() else "done"
        except store.StoreError:
            job.state = "failed"
        except Exception:  # thread boundary: the job must never stay "running"
            logger.exception("op=extended_scan state=failed")
            job.state = "failed"
        logger.info(
            "op=extended_scan state=%s soundcloud=%s total=%d calls=%d cached=%d found=%d",
            job.state,
            job.soundcloud,
            job.total,
            job.calls,
            job.cached,
            job.found_tracks,
        )

    def _search_all(self, job: ScanJob, todo: list[Mapping[str, Any]], force: bool) -> None:
        fresh = {} if force else store.fresh_searches(SOUNDCLOUD)
        budget = sc.CallBudget(limit=MAX_CALLS, label="extended_finder")
        failures = 0
        for track in todo:
            if self._stop.is_set():
                break
            tid = str(track.get("ID"))
            query = search_text(track)
            if query is None:
                job.not_searched += 1
            elif fresh.get(tid) == store.query_hash(query):
                job.cached += 1
            elif job.soundcloud != "ok":
                job.not_searched += 1
            elif budget.exhausted:
                job.soundcloud = "call_limit"
                job.not_searched += 1
            else:
                if job.calls and self._stop.wait(CALL_PAUSE_S):
                    break
                outcome = self._search_one(job, track, tid, query, budget)
                job.calls = budget.used
                failures = 0 if outcome else failures + 1
                if failures >= MAX_FAILURES and job.soundcloud == "ok":
                    job.soundcloud = "unreachable"
            job.done += 1

    def _search_one(
        self,
        job: ScanJob,
        track: Mapping[str, Any],
        tid: str,
        query: str,
        budget: sc.CallBudget,
    ) -> bool:
        """Search and store one track. False = no answer, nothing is cached."""
        try:
            token = sc_auth.get_access_token()
            if token is None:
                job.soundcloud = "not_logged_in"
                job.not_searched += 1
                return False
            found = sc.search_tracks(query, token, max_items=RESULTS_PER_SEARCH, budget=budget)
        except sc.AuthExpiredError:
            job.soundcloud = "login_expired"
        except sc.RateLimitError:
            job.soundcloud = "rate_limited"
        except sc_auth.TransientRefreshError:
            job.soundcloud = "unreachable"
        except (sc.NotFoundError, requests.RequestException, ValueError) as exc:
            logger.warning("op=extended_search state=failed err=%s", type(exc).__name__)
        else:
            hits = _good_hits(track, map(soundcloud_candidate, found))[:KEEP_PER_TRACK]
            store.save_search(tid, SOUNDCLOUD, query, [h.candidate for h in hits])
            job.found_tracks += bool(hits)
            job.counts.update(str(h.score.band) for h in hits)
            return True
        if job.soundcloud != "ok":
            logger.warning("op=extended_search state=%s", job.soundcloud)
        job.failed += 1
        return False


scanner = Scanner()


def soundcloud_state() -> dict[str, Any]:
    """Can SoundCloud be asked right now? Reads the login, renews nothing."""
    logged_in = bool(sc_auth.token_status()["authenticated"])
    last = scanner.job()
    state = "ok" if logged_in else "not_logged_in"
    if logged_in and last and last["soundcloud"] not in ("ok", "not_logged_in"):
        state = last["soundcloud"]
    return {"state": state, "note": NOTES[state]}


def _describe(hit: Hit, decision: str | None, owned: str | None) -> dict[str, Any]:
    c = hit.candidate
    return {
        "source": c.source,
        "source_id": c.source_id,
        "title": c.title,
        "artist": c.artist,
        "duration_s": c.duration_s,
        "longer_by_s": hit.score.gain_s,
        "band": hit.score.band,
        "score": hit.score.score,
        "reason": hit.score.reason,
        "url": c.url or None,
        "copies": hit.copies,
        "in_library_id": c.source_id if c.source == LIBRARY else owned,
        "decision": decision,
    }


def overview(
    tracks: Sequence[Mapping[str, Any]],
    *,
    track_id: str | None = None,
    band: str | None = None,
    include_dismissed: bool = False,
) -> list[dict[str, Any]]:
    """Every track with a longer version: library hits first, then SoundCloud."""
    index = LibraryIndex(tracks)
    stored = store.candidates(track_id)
    decided = store.decisions()
    times = store.searched_at(SOUNDCLOUD)
    items = []
    for track in tracks:
        tid = str(track.get("ID"))
        if track_id is not None and tid != track_id:
            continue
        hits = index.longer_versions(track)
        rows = []
        for hit in [*hits, *_good_hits(track, stored.get(tid, ()))]:
            candidate = hit.candidate
            decision = decided.get((tid, candidate.source, candidate.source_id))
            if (band and hit.score.band != band) or (
                decision == "dismissed" and not include_dismissed
            ):
                continue
            owned = index.owned(candidate) if candidate.source == SOUNDCLOUD else None
            if owned and any(same_length(own, hit) for own in hits):
                continue  # already listed as the library's own hit
            rows.append(_describe(hit, decision, owned))
        if rows or track_id is not None:
            items.append({"track": _track_line(track), "searched_at": times.get(tid), "hits": rows})
    return items


def badges(tracks: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """Track ID -> best band of its hits, ``confirmed`` once the user accepted one.

    Tracks with doubtful ("low") hits only are left out.
    """
    best: dict[str, str] = {}
    for item in overview(tracks):
        marks = {"confirmed" if h["decision"] == "accepted" else h["band"] for h in item["hits"]}
        band = next((b for b in ("confirmed", "high", "medium") if b in marks), None)
        if band:
            best[item["track"]["id"]] = band
    return best


def is_hit(tracks: Sequence[Mapping[str, Any]], track_id: str, source: str, source_id: str) -> bool:
    """Is this a longer version of the track right now? Copies the list folds together count too.

    Raises:
        StoreError: the stored SoundCloud hits cannot be read.
    """
    by_id = {str(t.get("ID")): t for t in tracks}
    track = by_id.get(track_id)
    if track is None:
        return False
    if source == LIBRARY:
        other = by_id.get(source_id)
        found = [as_candidate(other)] if other is not None and source_id != track_id else []
    else:
        found = store.candidates(track_id).get(track_id, [])
    return any(h.candidate.source_id == source_id for h in _good_hits(track, found))


def _track_line(track: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": str(track.get("ID")),
        "title": str(track.get("Title") or ""),
        "artist": titles.artist_of(track),
        "duration_s": seconds(track.get("TotalTime")) or None,
    }


def calibrated() -> bool:
    """False until the weights come from the labelled gold set."""
    return active_weights().calibrated
