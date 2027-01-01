"""metadata_fixer.applier — atomic apply + revert for the metadata fixer (T5).

M1 mutation engine. For each requested fix it runs the plan's 6-step order:

  1. snapshot the current ``DjmdContent`` row (pre-image) — inside ``db_lock()``,
  2. under the same ``db_lock()`` hold: write ``master.db`` (``update_tracks_metadata``)
     and snapshot the row as written (post-image),
  3. ``before_sha1`` = SHA-1 of the audio file bytes (file's tag-write lock held),
  4. best-effort mirror the change into the audio file's tags,
  5. ``after_sha1`` = SHA-1 of the file after the tag write,
  6. journal one undo-log row (``schema.record_mutation``).

Steps 3-5 are skipped entirely when ``write_tags=False``: no file is touched, so
hashing it twice would only read the whole library off disk for nothing. The file's
tag-write lock is taken before the ``master.db`` lock is released (as the track-edit
routes do), so a concurrent edit of the same track cannot land its tag in between.

The journalled pre-image (``before_json``) is a copy of the row as it was before the
write: the cached ``ID``/``Title``/``Artist``/``path`` plus, when the backend can
serve it, the raw ``DjmdContent`` row under ``djmd_content``. (It used to be the
live cache dict itself, which the write updates in place — the "pre-image" was
journalled after the write.)

A :class:`FixRequest` may carry ``expect_before``: the value the user reviewed. It
is compared inside the lock, right before the write, with what ``master.db`` holds
(the raw column; an artist resolved from ``artist_id``) — not with the library
cache, which is rebuilt only on a library load and so misses an edit made in
Rekordbox while the app stays open. The cache is used only where no raw row exists
(XML mode). A track is checked whole, in the same lock hold as its first write:
every field its fixes change must still hold the reviewed value. A rule-1 finding
is two fixes (artist, then title); writing one half next to a field edited since
the scan would be a change nobody reviewed. So a track that changed since the scan
is skipped with all its fixes (``RunStats.stale`` counts each), never overwritten.
A later fix of the track checks its own field again (two rules stacked on one
title expect the earlier one's result); one that finds it changed, or that the
library refuses, ends the track: its remaining fixes are not written either. The
row as written is journalled as the post-image (``after_json``).

:func:`revert_run` replays a run's mutations in reverse. A field whose ``master.db``
column no longer holds the run's post-image (edited since, in the app or in
Rekordbox) is left alone and counted as a conflict — the revert never clobbers a
later edit. A content row whose raw pre-image carries the field's column is
restored column-for-column through ``update_content`` (``RESTORE_COLUMNS``) — the
field setter cannot do that for an artist: ``update_content_artist(tid, "")`` mints
an empty-name ``DjmdArtist`` row instead of clearing ``artist_id``. rbox 0.1.7's
``update_content`` cannot write NULL (a None attribute leaves the column as it is),
so a NULL pre-image comes back as ``""``: the library and Rekordbox read both as
"no artist". The row is read back after the write; a column that does not hold the
restored value counts as a failed revert (the mutation stays pending, the run
``revert_partial``). The artist row an Artist fix found or created stays,
unreferenced. Older rows fall back to the field setter.

Files the run re-tagged are then put back: byte-for-byte from the tag-write backup
(``app/tag_backups.py``) when the file is still exactly what the run left and a
backup copy has the run's ``before_sha1``, else by re-writing the old tag values.
The backup store keeps a file as it was before the app's FIRST write to it, so a
file the app had written before the run takes the second path (FLAC and OGG then
differ from the pre-run bytes: their comment block is rebuilt).

A mutation journalled against a whole entity (``entity_kind != 'content'``, e.g. a
``DjmdArtist`` row an artist merge deleted) is instead re-INSERTed through the
injected DB's ``restore_entity``.

``update_content`` bumps ``rb_local_usn`` + ``updated_at`` on every write, revert
included — Rekordbox's change tracking must see the revert. Every other column
comes back as the pre-image holds it.

Every ``master.db`` write holds ``db_lock()`` — the M1 own-writers half of the
invariant. The systemic retrofit of the other unguarded writers is a parked topic
(see the research doc Risks section); this module does not own that fix.

The DB handle is injected (not imported) so tests drive a fake. ``db_lock``,
``audio_tags`` and ``tag_backups`` are reached through thin lazily-imported
indirections (:func:`_db_lock`, :func:`_write_tags`, :func:`_file_locks`,
:func:`_restore_exact`) so importing this module doesn't pull the heavy
``app.database`` → ``rbox``/``anlz_safe`` chain, and tests can monkeypatch them.
"""

from __future__ import annotations

import hashlib
import logging
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager, ExitStack
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Protocol

from app.metadata_fixer import schema
from app.track_fields import TrackFieldError, UnknownTrackIds

logger = logging.getLogger("METADATA_FIXER_APPLIER")

#: Library field -> ``DjmdContent`` column a revert writes the journalled pre-image
#: value back into. Measured 2026-11-30 on a library copy: ``update_content`` bumps
#: only ``rb_local_usn`` + ``updated_at`` besides the column it sets.
RESTORE_COLUMNS: dict[str, str] = {"Title": "title", "Artist": "artist_id"}

#: Cached-track keys journalled next to the raw row. The cache also carries the beat
#: grid and cues — neither needed for a revert nor small. The id is journalled as "ID"
#: in both library modes (:func:`_pre_image`).
_TRACK_KEYS = ("ID", "Title", "Artist", "path")

#: Library paths that are no local file (streaming rows) never get a tag write.
_STREAMING_PREFIXES = ("soundcloud:", "spotify:", "tidal:", "beatport:")

#: ``should_abort`` is polled before every this-many writes (a process scan, ~20 ms).
ABORT_CHECK_EVERY = 25

ProgressFn = Callable[[int, int], None]
AbortFn = Callable[[], bool]


def _db_lock() -> AbstractContextManager[None]:
    """Acquire the global master.db write lock (lazy import; monkeypatch target)."""
    from app.database import db_lock

    return db_lock()


def _write_tags(src: str, updates: dict[str, Any]) -> bool:
    """Best-effort audio-file tag mirror (lazy import; monkeypatch target)."""
    from app import audio_tags

    return bool(audio_tags.write_tags(src, updates))


def _file_locks(paths: list[str]) -> AbstractContextManager[Any]:
    """Tag-write locks of ``paths`` (``audio_tags.FileWriteLocks``; monkeypatch target)."""
    from app import audio_tags

    return audio_tags.FileWriteLocks(paths)


def _restore_exact(path: str, want_sha1: str) -> bool:
    """Put back the tag-write backup copy whose bytes hash to ``want_sha1``.

    Only a copy with exactly the run's pre-image qualifies: the backup store keeps the
    file as it was before the app's FIRST write, which predates this run when another
    edit wrote the file earlier — restoring that one would undo the other edit too.
    Caller holds the file's tag-write lock. Never raises.
    """
    from app import tag_backups

    try:
        for entry, _payload in reversed(tag_backups.generations(path)):
            if _file_sha1(str(entry.copy)) == want_sha1:
                return bool(tag_backups.restore(path, entry))
    except (OSError, ValueError) as exc:
        logger.warning("metadata_fixer: exact file restore failed: %s", exc)
    return False


@dataclass(frozen=True)
class FixRequest:
    """One requested change: set ``content_id``'s ``field`` to ``after_value``.

    ``field`` is the ``master.db`` key forwarded to ``update_tracks_metadata`` —
    ``"Title"`` or ``"Artist"`` (``"ArtistName"`` is UI-only and refused by
    ``app.track_fields``). Mapping a detector ``Match`` to a ``FixRequest`` is the
    service's job (``service.plan_fixes``), not the applier's.
    """

    content_id: str
    rule_id: int
    field: str
    after_value: str
    #: The (stripped) value the user reviewed; None = no check.
    expect_before: str | None = None


@dataclass
class RunStats:
    """Counters one apply / revert fills in (optional out-parameter)."""

    skipped: int = 0  # apply: refused by the library (unknown id, bad value) + the track's rest
    stale: int = 0  # apply: fixes of a track edited since the scan, left unwritten
    tags_written: int = 0
    tags_failed: int = 0
    conflicts: int = 0  # revert: the field was edited after the run, left alone
    files_exact: int = 0  # revert: file back byte-for-byte (or never changed)
    files_rewritten: int = 0  # revert: old tag values written again
    files_failed: int = 0
    files_left: int = 0  # revert without tag writes: files keep the run's tags
    aborted: bool = False  # should_abort() said stop (Rekordbox opened mid-run)

    def as_dict(self) -> dict[str, int | bool]:
        return dict(self.__dict__)


class _DB(Protocol):
    """Minimal slice of ``RekordboxDB`` the applier needs (injected).

    Optional, probed with ``getattr``: ``get_content_by_id`` / ``update_content``
    (raw ``DjmdContent`` pre-/post-image + column restore — the live facade has both),
    ``get_artist_by_id`` (an artist field read from ``master.db``, not the cache) and
    ``restore_entity(entity_kind, entity_id, row) -> bool`` (only a DB that journals
    whole-entity mutations, the artist merge, provides it).
    """

    def get_track_details(self, tid: str) -> dict[str, Any] | None: ...

    def update_tracks_metadata(self, track_ids: list[str], updates: dict[str, Any]) -> bool: ...


def _file_sha1(path: str | None) -> str | None:
    """SHA-1 of a file's bytes, or ``None`` if absent/unreadable (best-effort)."""
    if not path:
        return None
    p = Path(path)
    if not p.is_file():
        return None
    h = hashlib.sha1()  # integrity marker, not a security primitive
    try:
        with p.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
    except OSError as exc:
        logger.warning("metadata_fixer: sha1 read failed for %s: %s", path, exc)
        return None
    return h.hexdigest()


def _tag_target(src: Any) -> str | None:
    """The path a tag write may touch: a non-empty, non-streaming library path."""
    if not src or not isinstance(src, str) or src.startswith(_STREAMING_PREFIXES):
        return None
    return src


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return str(value)


def _content_snapshot(db: _DB, content_id: str) -> dict[str, Any] | None:
    """Raw ``DjmdContent`` row as JSON-safe dict, or None (XML mode, fake DB, rbox error)."""
    getter = getattr(db, "get_content_by_id", None)
    if getter is None:
        return None
    try:
        item = getter(str(content_id))
        raw = item.to_dict() if item is not None else None
    except Exception as exc:  # rbox is a compiled extension: raised type not contractual
        logger.warning("metadata_fixer: pre-image read failed for %s: %s", content_id, exc)
        return None
    if not isinstance(raw, dict):
        return None
    return {str(k): _json_safe(v) for k, v in raw.items()}


def _pre_image(db: _DB, content_id: str, fields: Iterable[str]) -> dict[str, Any]:
    """Copy of the row before the write (``fields`` included). Caller holds ``db_lock()``.

    An XML-mode row carries its id as ``id`` and None for an attribute the file lacks.
    The image holds ``ID`` in both modes, and "" for such a ``fields`` value: the library
    refuses None, so an undo would fail. After it the file has the attribute, empty.
    """
    cached = db.get_track_details(content_id) or {}
    fields = tuple(fields)
    keys = dict.fromkeys((*_TRACK_KEYS, *fields))
    image: dict[str, Any] = {k: _json_safe(cached.get(k)) for k in keys if k in cached}
    if not image.get("ID") and cached.get("id"):
        image["ID"] = _json_safe(cached["id"])
    raw = _content_snapshot(db, content_id)
    if raw is not None:
        image["djmd_content"] = raw
    else:
        image.update({f: "" for f in fields if f in cached and cached[f] is None})
    return image


def _text(value: Any) -> str:
    return "" if value is None else str(value)


def _artist_name(db: _DB, artist_id: Any) -> str | None:
    """Name of ``DjmdArtist`` ``artist_id``, or None when the DB cannot look it up.

    Same mapping as the library cache (``artist_map.get(artist_id, "")``): no id and
    an id without a row both read as "".
    """
    if not _text(artist_id).strip():
        return ""
    getter = getattr(db, "get_artist_by_id", None)
    if getter is None:
        return None
    try:
        row = getter(str(artist_id))
    except Exception as exc:  # rbox is a compiled extension: raised type not contractual
        logger.warning("metadata_fixer: artist lookup failed for %s: %s", artist_id, exc)
        return None
    return "" if row is None else _text(getattr(row, "name", None))


def _stored_value(db: _DB, raw: Any, field: str) -> str | None:
    """``field`` as the raw ``DjmdContent`` snapshot ``raw`` holds it; None = unknown.

    The library cache is rebuilt only on a library load: it misses an edit made in
    Rekordbox while the app stays open. The raw row does not.
    """
    column = RESTORE_COLUMNS.get(field)
    if not isinstance(raw, dict) or column is None or column not in raw:
        return None
    if field == "Artist":
        return _artist_name(db, raw[column])
    return _text(raw[column])


def _update(db: _DB, content_id: str, updates: dict[str, Any]) -> bool:
    """One ``master.db`` write. Caller holds ``db_lock()``. False = row refused."""
    try:
        return bool(db.update_tracks_metadata([content_id], updates))
    except (UnknownTrackIds, TrackFieldError) as exc:
        logger.warning("metadata_fixer: library refused %s: %s", content_id, exc)
        return False


def _norm(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _value_now(db: _DB, image: Mapping[str, Any], field: str) -> Any:
    """``field`` as ``master.db`` holds it in the pre-image; the cache only without a raw row."""
    stored = _stored_value(db, image.get("djmd_content"), field)
    return stored if stored is not None else image.get(field)


def _reviewed_values(fixes: Iterable[FixRequest]) -> dict[str, dict[str, str]]:
    """Per track, the value the user reviewed of every field its fixes change.

    That is the first fix's ``expect_before`` per field: a later fix of the same field
    (two rules stacked on one title) expects the earlier one's result, not the scan's.
    A field whose first fix carries no ``expect_before`` is not checked.
    """
    first: dict[str, dict[str, str | None]] = defaultdict(dict)
    for fix in fixes:
        first[fix.content_id].setdefault(fix.field, fix.expect_before)
    return {
        tid: {f: v for f, v in fields.items() if v is not None} for tid, fields in first.items()
    }


#: ``_apply_one`` outcomes. Anything but ``_APPLIED`` ends the track's run of fixes.
_APPLIED = "applied"
_STALE = "stale"
_REFUSED = "refused"


def _apply_one(
    db: _DB,
    run_id: str,
    fix: FixRequest,
    *,
    write_tags: bool,
    stats: RunStats,
    reviewed: Mapping[str, str] | None = None,
) -> str:
    """Write one fix. ``reviewed``: the track's first fix only — every field to check.

    The check and the write share one ``db_lock()`` hold: no in-app writer lands
    between them (Rekordbox, another process, can still).
    """
    updates = {fix.field: fix.after_value}
    expected = dict(reviewed or {})
    if fix.expect_before is not None:
        expected.setdefault(fix.field, fix.expect_before)
    fields = list(dict.fromkeys((fix.field, *expected)))
    with ExitStack() as held:
        with _db_lock():
            before_json = _pre_image(db, fix.content_id, fields)
            now = {f: _value_now(db, before_json, f) for f in fields}
            if any(_norm(now[f]) != want for f, want in expected.items()):
                return _STALE  # edited since the scan (here or in Rekordbox): no longer fits
            if not _update(db, fix.content_id, updates):
                return _REFUSED
            before_value = now[fix.field]
            after_raw = _content_snapshot(db, fix.content_id)
            src = before_json.get("path")
            target = _tag_target(src) if write_tags else None
            if target is not None:
                held.enter_context(_file_locks([target]))
        before_sha1 = after_sha1 = None
        if target is not None:
            before_sha1 = _file_sha1(target)
            if _write_tags(target, updates):
                stats.tags_written += 1
            else:
                stats.tags_failed += 1
            after_sha1 = _file_sha1(target)

    schema.record_mutation(
        run_id,
        fix.content_id,
        fix.rule_id,
        fix.field,
        before_value=before_value,
        after_value=fix.after_value,
        before_json=before_json,
        after_json=None if after_raw is None else {"djmd_content": after_raw},
        before_sha1=before_sha1,
        after_sha1=after_sha1,
        file_path=src if isinstance(src, str) else None,
    )
    return _APPLIED


def _abort_now(should_abort: AbortFn | None, index: int, stats: RunStats) -> bool:
    """Poll ``should_abort`` every :data:`ABORT_CHECK_EVERY` items (index is 0-based)."""
    if should_abort is None or index % ABORT_CHECK_EVERY:
        return False
    if should_abort():
        stats.aborted = True
    return stats.aborted


def apply_fixes(
    db: _DB,
    fixes: Iterable[FixRequest],
    *,
    rule_ids: Sequence[int],
    write_tags: bool = True,
    note: str = "",
    on_progress: ProgressFn | None = None,
    stats: RunStats | None = None,
    should_abort: AbortFn | None = None,
) -> tuple[str, int]:
    """Apply ``fixes`` in one journalled run. Returns ``(run_id, applied_count)``.

    A track whose reviewed fields changed since the scan is skipped with all its
    fixes (``stats.stale`` counts each). A fix the library refuses is skipped
    (``stats.skipped``); a refused or stale fix ends its track, so the track's later
    fixes count the same way unwritten. ``should_abort`` returning True stops the run
    before its next write (``stats.aborted``, run ``failed``). Anything that raises
    marks the run ``failed`` and propagates. Either way what was written so far
    stays journalled, so the run can still be reverted.
    """
    stats = stats if stats is not None else RunStats()
    todo = list(fixes)
    unchecked = _reviewed_values(todo)  # popped at each track's first fix
    ended: dict[str, str] = {}  # track -> the outcome that stopped its fixes
    run_id = schema.create_run(list(rule_ids), note)
    applied = 0
    try:
        for index, fix in enumerate(todo):
            if _abort_now(should_abort, index, stats):
                logger.warning("metadata_fixer: run %s aborted after %d writes", run_id, applied)
                break
            outcome = ended.get(fix.content_id)
            if outcome is None:
                outcome = _apply_one(
                    db,
                    run_id,
                    fix,
                    write_tags=write_tags,
                    stats=stats,
                    reviewed=unchecked.pop(fix.content_id, None),
                )
            if outcome == _APPLIED:
                applied += 1
            else:
                ended[fix.content_id] = outcome
                if outcome == _STALE:
                    stats.stale += 1
                else:
                    stats.skipped += 1
            if on_progress is not None:
                on_progress(index + 1, len(todo))
    except Exception:
        schema.set_run_status(run_id, schema.RUN_FAILED)
        raise
    schema.set_run_status(run_id, schema.RUN_FAILED if stats.aborted else schema.RUN_COMPLETED)
    return run_id, applied


def _restore_entity(db: _DB, mutation: dict[str, Any]) -> bool:
    """Re-INSERT a journalled entity row (the undo of a merge's ``delete_artist``).

    Pre-image first, ``after_json`` as the fallback for callers that journal the
    removed row as the post-image. Returns False — never raises — when the row
    or the injected DB cannot support it, so the caller can report a partial
    revert instead of a complete one.
    """
    entity_kind = str(mutation.get("entity_kind") or "")
    entity_id = mutation.get("entity_id")
    before = mutation.get("before_json")
    after = mutation.get("after_json")
    row = before if isinstance(before, dict) and before else after
    restore = getattr(db, "restore_entity", None)
    if restore is None or not entity_id or not isinstance(row, dict) or not row:
        logger.warning(
            "metadata_fixer: cannot revert %s entity %s (restore_entity=%s, row=%s)",
            entity_kind or "?",
            entity_id,
            restore is not None,
            bool(row),
        )
        return False
    with _db_lock():
        return bool(restore(entity_kind, str(entity_id), row))


def _restore_column(
    db: _DB, content_id: str, field: str, column: str, value: Any, before_value: Any
) -> bool:
    """Write one raw ``DjmdContent`` column back. Caller holds ``db_lock()``.

    Re-reads the row inside the lock: ``update_content`` writes the WHOLE row, so a
    stale object would clobber every other column. rbox 0.1.7 skips a None attribute
    (measured 2026-12-10: the column kept the run's artist id, only ``rb_local_usn``
    moved), so NULL goes back as "". The row is read back: False unless the column
    now holds the restored value.
    """
    want = "" if value is None else value
    try:
        item = db.get_content_by_id(content_id)  # type: ignore[attr-defined]
        if item is None:
            return False
        setattr(item, column, want)
        if not db.update_content(item):  # type: ignore[attr-defined]
            return False
        landed = db.get_content_by_id(content_id)  # type: ignore[attr-defined]
    except Exception as exc:  # rbox raises its own error types
        logger.warning("metadata_fixer: column restore failed for %s: %s", content_id, exc)
        return False
    if landed is None or _text(getattr(landed, column, None)) != _text(want):
        logger.warning("metadata_fixer: column restore of %s.%s did not land", content_id, column)
        return False
    cached = db.get_track_details(content_id)
    if cached is not None:
        cached[field] = "" if before_value is None else before_value
    return True


#: ``_revert_content`` outcomes. ``_HELD``: a newer change of the same field is still
#: in place, so this older one waits for it (no write tried, no user edit).
_REVERTED = "reverted"
_FAILED = "failed"
_CONFLICT = "conflict"
_HELD = "held"


def _edited_since_run(db: _DB, mutation: dict[str, Any], column: str | None) -> bool:
    """True when the field no longer holds what the run wrote: a later edit to keep.

    Read from ``master.db`` whenever the backend serves raw rows: the column against
    the run's journalled post-image (``after_json``), or, for a row journalled
    without one, the field's stored value against ``after_value``. The library cache
    follows only this app's own edits, so it is the last resort (XML mode, fakes).
    Caller holds ``db_lock()``.
    """
    content_id = str(mutation["content_id"])
    field = str(mutation["field"])
    now = _content_snapshot(db, content_id) if column is not None else None
    if now is not None and column in now:
        after = (mutation.get("after_json") or {}).get("djmd_content")
        if isinstance(after, dict) and column in after:
            return _text(now[column]) != _text(after[column])
        stored = _stored_value(db, now, field)
        if stored is not None:
            return _norm(stored) != _norm(mutation.get("after_value"))
    cached = db.get_track_details(content_id)
    return cached is not None and _norm(cached.get(field)) != _norm(mutation.get("after_value"))


def _revert_content(db: _DB, mutation: dict[str, Any]) -> str:
    content_id = str(mutation["content_id"])
    field = str(mutation["field"])
    before_value = mutation["before_value"]
    pre = (mutation.get("before_json") or {}).get("djmd_content")
    column = RESTORE_COLUMNS.get(field)
    raw_backend = hasattr(db, "get_content_by_id") and hasattr(db, "update_content")
    with _db_lock():
        if _edited_since_run(db, mutation, column):
            return _CONFLICT  # edited after the run (here or in Rekordbox): that value stays
        if raw_backend and isinstance(pre, dict) and column is not None and column in pre:
            ok = _restore_column(db, content_id, field, column, pre[column], before_value)
        else:
            ok = _update(db, content_id, {field: before_value})
    return _REVERTED if ok else _FAILED


def _revert_file(
    path: str,
    run_rows: list[dict[str, Any]],
    reverted_now: list[dict[str, Any]],
    stats: RunStats,
) -> None:
    """Put one re-tagged file back. ``run_rows``: all of the run's rows of it, oldest first."""
    first_before = run_rows[0].get("before_sha1")
    last_after = run_rows[-1].get("after_sha1")
    complete = all(r["reverted"] for r in run_rows)
    with _file_locks([path]):
        if complete and first_before:
            current = _file_sha1(path)
            if current == first_before:
                stats.files_exact += 1  # the run never changed it (tag write failed)
                return
            if current == last_after and _restore_exact(path, str(first_before)):
                stats.files_exact += 1
                return
        # Oldest pre-run value per field among the rows reverted in this pass
        # (``reverted_now`` arrives newest first, the replay order).
        values: dict[str, Any] = {}
        for row in reversed(reverted_now):
            values.setdefault(str(row["field"]), row["before_value"])
        updates = {k: ("" if v is None else v) for k, v in values.items()}
        if _write_tags(path, updates):
            stats.files_rewritten += 1
        else:
            stats.files_failed += 1


def revert_run(
    db: _DB,
    run_id: str,
    *,
    write_tags: bool = True,
    on_progress: ProgressFn | None = None,
    stats: RunStats | None = None,
    should_abort: AbortFn | None = None,
) -> int:
    """Undo a run in reverse order. Returns the number of restored mutations.

    Content rows get their pre-image back; entity rows are re-INSERTed. A field the
    user edited after the run is left alone (``stats.conflicts``, once per field: its
    older changes wait behind the newest one, as they do behind a failed write). With
    ``write_tags`` the files the run re-tagged (rows with an ``after_sha1``) are put
    back too; without, they keep the run's tags (``stats.files_left``). Rows that
    fail, conflict or are cut off by ``should_abort`` stay pending and leave the run
    in ``RUN_REVERT_PARTIAL`` — a later revert retries them. The run is only
    ``RUN_REVERTED`` when nothing was left behind.
    """
    stats = stats if stats is not None else RunStats()
    pending = [m for m in schema.get_mutations(run_id, reverse=True) if not m["reverted"]]
    reverted = 0
    failed = 0
    retagged: dict[str, list[dict[str, Any]]] = defaultdict(list)
    left: set[str] = set()
    # (content_id, field) whose newer change this pass left in place. Its older changes
    # (two fixes stacked on one title) would face the newer value and count as a user
    # edit — measured 2026-12-01: a revert refused while Rekordbox ran reported 4.
    held: set[tuple[str, str]] = set()
    for index, m in enumerate(pending):
        if _abort_now(should_abort, index, stats):
            failed += len(pending) - index
            break
        kind = str(m.get("entity_kind") or schema.ENTITY_CONTENT)
        if kind != schema.ENTITY_CONTENT:
            outcome = _REVERTED if _restore_entity(db, m) else _FAILED
        else:
            key = (str(m["content_id"]), str(m["field"]))
            outcome = _HELD if key in held else _revert_content(db, m)
            if outcome == _FAILED:
                logger.warning("metadata_fixer: revert db update failed for %s", m["content_id"])
            if outcome != _REVERTED:
                held.add(key)
        if outcome == _REVERTED:
            schema.mark_mutation_reverted(str(m["mutation_id"]))
            reverted += 1
            target = _tag_target(m.get("file_path"))
            if kind == schema.ENTITY_CONTENT and target and m.get("after_sha1"):
                if write_tags:
                    retagged[target].append(m)
                elif m.get("after_sha1") != m.get("before_sha1"):
                    left.add(target)
        else:
            failed += 1
            if outcome == _CONFLICT:
                stats.conflicts += 1
        if on_progress is not None:
            on_progress(index + 1, len(pending))
    stats.files_left = len(left)

    if retagged:
        by_file: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in schema.get_mutations(run_id):
            target = _tag_target(row.get("file_path"))
            if target in retagged and row.get("after_sha1"):
                by_file[target].append(row)
        for path, rows in retagged.items():
            _revert_file(path, by_file[path], rows, stats)

    if failed:
        logger.warning(
            "metadata_fixer: run %s partially reverted (%d restored, %d left)",
            run_id,
            reverted,
            failed,
        )
    schema.set_run_status(run_id, schema.RUN_REVERT_PARTIAL if failed else schema.RUN_REVERTED)
    return reverted
