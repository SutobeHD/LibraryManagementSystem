"""metadata_fixer.service — the route-facing half of the metadata fixer (T2 + T6).

* :func:`scan_report` — read-only report over the library's cached rows (T2).
* :func:`report_csv` — the same report as CSV (one line per changed field).
* :func:`plan_fixes` — turn a reviewed selection into :class:`applier.FixRequest` s.
  Every selected match carries the ``before`` values the user saw; a track whose
  row no longer holds them is skipped, never re-detected into a fix nobody saw.
  Several fixes of one track are composed (``detector.compose``), so two fixes of
  one field stack instead of the second overwriting the first.
* :func:`run_apply` / :func:`run_revert` — one journalled run each, run by
  :data:`JOBS` off the request thread (T6).
  A run notes the library it was made in and is only reverted there
  (:func:`made_in_another_library`); a job stops writing once another library is
  opened (:class:`LibraryChanged`). An import and a new library take over the file of
  the old one: its runs then follow the backup copy (:func:`library_replaced`).
* :func:`list_runs` — the fixer's own runs; the undo log is shared with the artist
  merge, so runs are told apart by their ``note`` kind.

Route-free and db-injected like the applier: tests drive it with a fake library.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import sqlite3
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.logging_utils import safe_error_message_str
from app.metadata_fixer import applier, detector, schema
from app.usb_metadata_sync import library_key

logger = logging.getLogger("METADATA_FIXER")

#: ``runs.note`` kind of a fixer run (the artist merge writes ``artist_merge``).
RUN_KIND = "metadata_fixer"

#: Detector field -> ``update_tracks_metadata`` key.
FIELD_KEYS: dict[str, str] = {"title": "Title", "artist": "Artist"}

#: An apply over more tracks than this must carry ``reviewed`` == its track count —
#: the "I reviewed N tracks" gate. The UI asks; the route refuses without it.
REVIEW_GATE_TRACKS = 50

#: Most selected findings one apply takes.
MAX_ITEMS = 20_000

#: Skip reasons :func:`plan_fixes` reports per track.
SKIP_UNKNOWN_TRACK = "unknown_track"
SKIP_CHANGED = "changed_since_scan"
SKIP_NOT_APPLICABLE = "not_applicable"
SKIP_NOTHING_TO_FIX = "nothing_to_fix"

# OWASP CSV-injection lead characters: a spreadsheet runs such a cell as a formula.
_CSV_FORMULA_LEADS = ("=", "+", "-", "@", "\t", "\r")

ProgressFn = Callable[[int, int], None]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _fields(track: Mapping[str, Any]) -> dict[str, str]:
    """The detector's view of a cached library row: stripped title + artist."""
    return {
        "title": str(track.get("Title") or "").strip(),
        "artist": str(track.get("Artist") or "").strip(),
    }


def match_key(track_id: str, rule_id: int) -> str:
    return f"{track_id}:{rule_id}"


# --------------------------------------------------------------------------- scan


def scan_report(
    tracks: Iterable[Mapping[str, Any]], *, rule_ids: Iterable[int] | None = None
) -> dict[str, Any]:
    """Every finding of the catalogue over ``tracks`` (cached library rows). Pure.

    ``applicable`` = the rule may batch-apply and the match rewrites something;
    ``preselect`` = applicable and the detector suggests ticking it by default.
    """
    started = time.perf_counter()
    wanted = None if rule_ids is None else frozenset(rule_ids)
    rules = [r for r in detector.rules() if wanted is None or r.rule_id in wanted]
    active = {r.rule_id: r.active for r in rules}

    rows: list[dict[str, str]] = []
    for track in tracks:
        tid = str(track.get("ID") or track.get("id") or "")  # XML rows carry "id"
        if tid:
            rows.append({"id": tid, **_fields(track)})

    matches: list[dict[str, Any]] = []
    for row, m in detector.scan(rows, rule_ids=[r.rule_id for r in rules]):
        applicable = bool(active.get(m.rule_id)) and m.rewrites
        matches.append(
            {
                "key": match_key(row["id"], m.rule_id),
                "track_id": row["id"],
                "rule_id": m.rule_id,
                "rule_name": m.rule_name,
                "confidence": m.confidence,
                "applicable": applicable,
                "preselect": applicable and m.preselect,
                "note": m.note,
                "title": row["title"],
                "artist": row["artist"],
                "before": dict(m.before),
                "suggested": dict(m.suggested),
            }
        )

    counts = Counter(m["rule_id"] for m in matches)
    return {
        "scan_id": uuid.uuid4().hex,
        "scanned_at": _now_iso(),
        "tracks_scanned": len(rows),
        "tracks_with_matches": len({m["track_id"] for m in matches}),
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
        "review_gate_tracks": REVIEW_GATE_TRACKS,
        "rules": [
            {
                "rule_id": r.rule_id,
                "name": r.name,
                "active": r.active,
                "count": counts.get(r.rule_id, 0),
            }
            for r in rules
        ],
        "matches": matches,
    }


def _csv_cell(value: Any) -> str:
    text = "" if value is None else str(value)
    return f"'{text}" if text.startswith(_CSV_FORMULA_LEADS) else text


def report_csv(report: Mapping[str, Any]) -> str:
    """One line per changed field of every finding; flag-only findings get one line.

    UTF-8 with a BOM so a spreadsheet reads the umlauts; cells a spreadsheet would
    run as a formula are quoted with a leading apostrophe.
    """
    out = io.StringIO()
    out.write("﻿")
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(
        [
            "track_id",
            "rule_id",
            "rule",
            "applicable",
            "field",
            "before",
            "suggested",
            "artist",
            "title",
        ]
    )
    for m in report.get("matches", []):
        before = m.get("before") or {}
        suggested = m.get("suggested") or {}
        changed = [f for f, v in suggested.items() if before.get(f) != v] or list(suggested)
        for fieldname in changed:
            writer.writerow(
                [
                    _csv_cell(m.get("track_id")),
                    m.get("rule_id"),
                    m.get("rule_name"),
                    "yes" if m.get("applicable") else "no",
                    fieldname,
                    _csv_cell(before.get(fieldname, "")),
                    _csv_cell(suggested.get(fieldname, "")),
                    _csv_cell(m.get("artist")),
                    _csv_cell(m.get("title")),
                ]
            )
    return out.getvalue()


# --------------------------------------------------------------------------- planning


@dataclass
class Plan:
    """What an apply will write, and what it left out (with a reason per track)."""

    fixes: list[applier.FixRequest] = field(default_factory=list)
    tracks: int = 0  # distinct tracks the selection named
    rule_ids: list[int] = field(default_factory=list)
    skipped: list[dict[str, Any]] = field(default_factory=list)

    @property
    def tracks_to_change(self) -> int:
        return len({f.content_id for f in self.fixes})


def plan_fixes(db: Any, items: Sequence[Mapping[str, Any]]) -> Plan:
    """Fix requests for the selected findings, re-validated against the live rows.

    ``items``: one per ticked finding, ``{track_id, rule_id, before}`` with the
    ``before`` values the scan showed. A track is skipped when it is gone, when its
    row no longer holds those values, or when none of its selected rules applies.
    """
    selected: dict[str, dict[str, Any]] = {}
    for item in items:
        tid = str(item.get("track_id") or "")
        if not tid:
            continue
        entry = selected.setdefault(tid, {"rules": set(), "before": {}, "clash": False})
        entry["rules"].add(int(item["rule_id"]))
        for fieldname, value in (item.get("before") or {}).items():
            if fieldname not in FIELD_KEYS:
                continue
            seen = entry["before"].setdefault(fieldname, str(value).strip())
            if seen != str(value).strip():
                entry["clash"] = True

    plan = Plan(tracks=len(selected))
    used_rules: set[int] = set()
    for tid, entry in selected.items():
        track = db.get_track_details(tid)
        if track is None:
            plan.skipped.append({"track_id": tid, "reason": SKIP_UNKNOWN_TRACK})
            continue
        current = _fields(track)
        if entry["clash"] or any(current[f] != v for f, v in entry["before"].items()):
            plan.skipped.append({"track_id": tid, "reason": SKIP_CHANGED})
            continue
        rules = {r for r in entry["rules"] if r in detector.ACTIVE_RULE_IDS}
        if not rules:
            plan.skipped.append({"track_id": tid, "reason": SKIP_NOT_APPLICABLE})
            continue
        steps = detector.compose(current, rules)
        if not steps:
            plan.skipped.append({"track_id": tid, "reason": SKIP_NOTHING_TO_FIX})
            continue
        for step in steps:
            used_rules.add(step.rule_id)
            for fieldname, after in step.suggested.items():
                before = step.before.get(fieldname, current[fieldname])
                if before == after:
                    continue
                plan.fixes.append(
                    applier.FixRequest(
                        content_id=tid,
                        rule_id=step.rule_id,
                        field=FIELD_KEYS[fieldname],
                        after_value=after,
                        expect_before=before,
                    )
                )
    plan.rule_ids = sorted(used_rules)
    return plan


# --------------------------------------------------------------------------- runs


def run_note(run: Mapping[str, Any]) -> dict[str, Any] | None:
    """The run's parsed note, or None when it is not JSON."""
    try:
        payload = json.loads(run.get("note") or "")
    except (TypeError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def is_fixer_run(run: Mapping[str, Any]) -> bool:
    """A fixer run: kind ``metadata_fixer``, or an empty note (runs journalled before kinds)."""
    note = run_note(run)
    if note is None:
        return not str(run.get("note") or "").strip()
    return note.get("kind") == RUN_KIND


def list_runs() -> list[dict[str, Any]]:
    """The fixer's runs, newest first, with per-run change counts. Never creates the log."""
    if not schema.db_exists():
        return []
    schema.init_db()
    out: list[dict[str, Any]] = []
    for run in schema.list_runs():
        if not is_fixer_run(run):
            continue
        mutations = schema.get_mutations(str(run["run_id"]))
        note = run_note(run) or {}
        out.append(
            {
                "run_id": run["run_id"],
                "created_at": run["created_at"],
                "status": run["status"],
                "rule_ids": run["rule_ids"],
                "changes": len(mutations),
                "pending": sum(1 for m in mutations if not m["reverted"]),
                "tracks": len({m["content_id"] for m in mutations}),
                "write_tags": bool(note.get("write_tags", False)),
            }
        )
    return out


@dataclass(frozen=True)
class OpenLibrary:
    """The library in use at one moment.

    ``replaced``: how often an import or a new library took the place of the open one.
    Both write the same file, so only this tells a running job old from new. ``key`` is
    what a run notes; :func:`library_replaced` moves it along with the old library.
    """

    key: str
    replaced: int


def open_library(db: Any) -> OpenLibrary:
    return OpenLibrary(f"{db.mode}:{library_key(db.library_path)}", db.replaced_count)


# The labels of the XML mode page. An import copies the file over rekordbox.xml, so its runs
# would not be found there. Without the word "Rekordbox": the page shows a 409 that has it
# as "Rekordbox is open".
REPLACED_HINT = (
    'If it was replaced, open its backup file with "Defined Path" in XML mode, not with "Import".'
)


def library_replaced(target: Path, kept: Path | None) -> Callable[[], None]:
    """The XML library in ``target`` was replaced; the old one is now in ``kept``.

    Its runs are noted for ``kept`` from here on, or for no library when there is no copy.
    Otherwise they would count as made in the new library, which can hold the same track
    ids. Call it in the ``db_lock()`` hold that did the replacement. Never raises for a log
    that cannot be written: the library is already replaced by then.

    Returns what gives exactly these runs back to ``target``, for a replacement that fails.
    """
    old = f"xml:{library_key(target)}"
    new = f"xml:{library_key(kept)}" if kept is not None else f"gone:{library_key(target)}"
    before: list[tuple[str, str]] = []
    moved: list[tuple[str, str]] = []

    def take_back() -> None:
        if not before:
            return
        try:
            with schema._write_lock, schema._connect() as conn:
                conn.executemany("UPDATE runs SET note = ? WHERE run_id = ?", before)
        except (sqlite3.Error, OSError) as e:
            logger.error(
                "op=metadata_fixer_library_take_back err=%s", safe_error_message_str(str(e))
            )

    if not schema.db_exists():
        return take_back
    try:
        schema.init_db()
        with schema._write_lock, schema._connect() as conn:
            for run in conn.execute("SELECT run_id, note FROM runs").fetchall():
                note = run_note(dict(run)) or {}
                if note.get("kind") == RUN_KIND and note.get("library") == old:
                    before.append((run["note"], run["run_id"]))
                    moved.append((json.dumps({**note, "library": new}), run["run_id"]))
            conn.executemany("UPDATE runs SET note = ? WHERE run_id = ?", moved)
    except (sqlite3.Error, OSError) as e:
        logger.error("op=metadata_fixer_library_replaced err=%s", safe_error_message_str(str(e)))
        return take_back
    if moved:
        logger.info("op=metadata_fixer_library_replaced runs=%d kept=%s", len(moved), bool(kept))
    return take_back


def made_in_another_library(run: Mapping[str, Any], opened: OpenLibrary) -> bool:
    """True when ``run`` notes another library. A run from before the note had it: False."""
    noted = (run_note(run) or {}).get("library")
    return noted is not None and noted != opened.key


class LibraryChanged(RuntimeError):
    """Another library was opened while a job wrote to the one it was started for."""


class _BoundLibrary:
    """``db`` for as long as ``opened`` is the library in use; afterwards it finds no
    track and writes nothing.

    The applier asks for every method inside the ``db_lock()`` hold that also does the
    write, and opening a library needs that lock. It refuses instead of raising: the
    applier then still puts back the file tags of the tracks it has already reverted.
    """

    def __init__(self, db: Any, opened: OpenLibrary) -> None:
        self._db = db
        self._opened = opened
        self.refused = False

    def library_changed(self) -> bool:
        # Locked: a load that fails names the new file until it has put the old one back.
        from app.database import db_lock  # lazy, like applier._db_lock

        with db_lock():
            self.refused = self.refused or open_library(self._db) != self._opened
            return self.refused

    def __getattr__(self, name: str) -> Any:
        found = getattr(self._db, name)
        return _nothing if self.library_changed() else found

    def abort_when_changed(self, should_abort: applier.AbortFn | None) -> applier.AbortFn:
        return lambda: self.library_changed() or (should_abort is not None and should_abort())


def _nothing(*_args: Any, **_kwargs: Any) -> None:
    return None


def run_apply(
    db: Any,
    plan: Plan,
    *,
    opened: OpenLibrary,
    write_tags: bool,
    should_abort: applier.AbortFn | None = None,
    progress: ProgressFn | None = None,
) -> dict[str, Any]:
    """Apply ``plan`` as one journalled run. Returns the job result.

    ``opened``: the library ``plan`` was made for. :class:`LibraryChanged` when another
    one was opened before the last write; what was written until then is journalled.
    """
    schema.init_db()
    bound = _BoundLibrary(db, opened)
    stats = applier.RunStats()
    note = json.dumps(
        {
            "kind": RUN_KIND,
            "tracks": plan.tracks_to_change,
            "fixes": len(plan.fixes),
            "write_tags": bool(write_tags),
            "library": opened.key,
        }
    )
    started = time.monotonic()
    run_id, applied = applier.apply_fixes(
        bound,
        plan.fixes,
        rule_ids=plan.rule_ids,
        write_tags=write_tags,
        note=note,
        on_progress=progress,
        stats=stats,
        should_abort=bound.abort_when_changed(should_abort),
    )
    elapsed = time.monotonic() - started
    changed = {str(m["content_id"]) for m in schema.get_mutations(run_id)}
    logger.info(
        "op=metadata_fixer_apply run=%s fixes=%d applied=%d tracks=%d stale=%d skipped=%d "
        "tags=%d/%d aborted=%s elapsed=%.2f",
        run_id,
        len(plan.fixes),
        applied,
        len(changed),
        stats.stale,
        stats.skipped,
        stats.tags_written,
        stats.tags_written + stats.tags_failed,
        stats.aborted,
        elapsed,
    )
    if bound.refused:
        schema.set_run_status(run_id, schema.RUN_FAILED)
        raise LibraryChanged(
            f"Another library was opened. {applied} of {len(plan.fixes)} fixes were written to "
            "the first one, nothing to the new one."
        )
    return {
        "run_id": run_id,
        "planned": len(plan.fixes),
        "applied": applied,
        "tracks_changed": len(changed),
        "skipped": plan.skipped,
        "write_tags": bool(write_tags),
        "stats": stats.as_dict(),
        "elapsed_s": round(elapsed, 3),
    }


def pending_count(run_id: str) -> int:
    return sum(1 for m in schema.get_mutations(run_id) if not m["reverted"])


def run_revert(
    db: Any,
    run_id: str,
    *,
    opened: OpenLibrary,
    write_tags: bool,
    should_abort: applier.AbortFn | None = None,
    progress: ProgressFn | None = None,
) -> dict[str, Any]:
    """Revert one fixer run. Returns the job result.

    ``opened``: the library the run was checked against. :class:`LibraryChanged` when
    another one was opened before the last write; the rest of the run stays revertable.
    """
    schema.init_db()
    bound = _BoundLibrary(db, opened)
    stats = applier.RunStats()
    started = time.monotonic()
    reverted = applier.revert_run(
        bound,
        run_id,
        write_tags=write_tags,
        on_progress=progress,
        stats=stats,
        should_abort=bound.abort_when_changed(should_abort),
    )
    elapsed = time.monotonic() - started
    run = schema.get_run(run_id) or {}
    left = pending_count(run_id)
    logger.info(
        "op=metadata_fixer_revert run=%s reverted=%d left=%d conflicts=%d files_exact=%d "
        "files_rewritten=%d files_failed=%d elapsed=%.2f",
        run_id,
        reverted,
        left,
        stats.conflicts,
        stats.files_exact,
        stats.files_rewritten,
        stats.files_failed,
        elapsed,
    )
    if bound.refused:
        raise LibraryChanged(
            f"Another library was opened. {reverted} changes were reverted in the first one, "
            f"{left} are left. Open it again, then revert. {REPLACED_HINT}"
        )
    return {
        "run_id": run_id,
        "reverted": reverted,
        "left": left,
        "status": run.get("status"),
        "write_tags": bool(write_tags),
        "stats": stats.as_dict(),
        "elapsed_s": round(elapsed, 3),
    }


# --------------------------------------------------------------------------- jobs


class JobRunner:
    """Single-flight background runner for apply / revert, polled by job id.

    One job at a time: two writers interleaving would journal one track's changes
    across two runs. Records live in memory — a sidecar restart forgets them, the
    undo log does not.
    """

    def __init__(self) -> None:
        self._jobs: dict[str, dict[str, Any]] = {}
        self._guard = threading.Lock()
        self._busy = threading.Lock()

    def busy(self) -> bool:
        return self._busy.locked()

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self._guard:
            job = self._jobs.get(job_id)
            return dict(job) if job is not None else None

    def _set(self, job_id: str, **values: Any) -> None:
        with self._guard:
            self._jobs[job_id].update(values)

    def start(
        self, kind: str, total: int, work: Callable[[ProgressFn], dict[str, Any]]
    ) -> str | None:
        """Run ``work(progress)`` on a thread. None while another job runs."""
        if not self._busy.acquire(blocking=False):
            return None
        job_id = uuid.uuid4().hex
        with self._guard:
            self._jobs[job_id] = {
                "job_id": job_id,
                "kind": kind,
                "status": "running",
                "total": total,
                "done": 0,
                "percent": 0.0,
                "result": None,
                "error": None,
                "started_at": _now_iso(),
                "finished_at": None,
            }

        def progress(done: int, of: int) -> None:
            self._set(job_id, done=done, percent=round(100.0 * done / of, 1) if of else 100.0)

        def runner() -> None:
            try:
                result = work(progress)
                self._set(job_id, status="done", result=result, percent=100.0)
            except Exception as exc:  # the job must report, never die silently
                logger.error(
                    "metadata_fixer job %s (%s) failed: %s", job_id, kind, exc, exc_info=True
                )
                self._set(job_id, status="error", error=safe_error_message_str(str(exc)))
            finally:
                self._set(job_id, finished_at=_now_iso())
                self._busy.release()

        logger.info("metadata_fixer job start: job_id=%s kind=%s total=%d", job_id, kind, total)
        threading.Thread(target=runner, name=f"metadata-fixer-{kind}", daemon=True).start()
        return job_id


JOBS = JobRunner()
