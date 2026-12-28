"""metadata-fixer apply/revert tests (T5 — app/metadata_fixer/applier.py).

Covers: db_lock held once per write, undo-log journalling, apply→revert DB
value byte-identity, file-SHA-1 round-trip through revert, and the
write_tags=False short-circuit. Uses a fake DB + monkeypatched lock/tag-write
so no real master.db or rbox import is touched.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import xml.etree.ElementTree as ET
from contextlib import contextmanager

import pytest

from app.metadata_fixer import applier, schema
from app.track_fields import UnknownTrackIds


class FakeDB:
    """Dict-backed stand-in for the RekordboxDB slice the applier uses."""

    def __init__(self, tracks):
        self.tracks = tracks  # {tid: {field: value, "path": ...}}

    def get_track_details(self, tid):
        t = self.tracks.get(tid)
        return dict(t) if t is not None else None

    def update_tracks_metadata(self, ids, updates):
        for tid in ids:
            if tid not in self.tracks:
                return False
            self.tracks[tid].update(updates)
        return True


@pytest.fixture
def fresh_db(tmp_path, monkeypatch):
    db_file = tmp_path / "metadata_fixer_log.db"
    monkeypatch.setattr(schema, "_db_path", lambda: db_file)
    if getattr(schema._local, "conn", None) is not None:
        schema._local.conn.close()
        del schema._local.conn
    schema.init_db()
    yield schema
    if getattr(schema._local, "conn", None) is not None:
        schema._local.conn.close()
        del schema._local.conn


@pytest.fixture
def lock_counter(monkeypatch):
    """Replace the db_lock with a counting no-op context manager."""
    calls = {"n": 0}

    @contextmanager
    def _counting_lock():
        calls["n"] += 1
        yield

    monkeypatch.setattr(applier, "_db_lock", _counting_lock)
    return calls


@pytest.fixture
def no_tag_write(monkeypatch):
    """Stub the audio tag write so tests never touch real files by default."""
    written = []
    monkeypatch.setattr(applier, "_write_tags", lambda src, updates: written.append((src, updates)))
    return written


def test_apply_holds_db_write_lock(fresh_db, lock_counter, no_tag_write):
    db = FakeDB({"1": {"Title": "01 - Intro", "path": None}})
    fixes = [applier.FixRequest("1", rule_id=4, field="Title", after_value="Intro")]
    applier.apply_fixes(db, fixes, rule_ids=[4])
    assert lock_counter["n"] == 1  # exactly one locked write for one fix


def test_apply_writes_db_and_journals(fresh_db, lock_counter, no_tag_write):
    db = FakeDB({"1": {"Title": "01 - Intro", "path": "/m/1.mp3"}})
    fixes = [applier.FixRequest("1", rule_id=4, field="Title", after_value="Intro")]
    run_id, applied = applier.apply_fixes(db, fixes, rule_ids=[4])
    assert applied == 1
    assert db.tracks["1"]["Title"] == "Intro"  # master.db written
    run = fresh_db.get_run(run_id)
    assert run["status"] == schema.RUN_COMPLETED
    assert run["mutation_count"] == 1
    (mut,) = fresh_db.get_mutations(run_id)
    assert mut["before_value"] == "01 - Intro"
    assert mut["after_value"] == "Intro"
    assert mut["before_json"]["Title"] == "01 - Intro"  # full pre-image stored
    # tag mirror requested with the same updates
    assert no_tag_write == [("/m/1.mp3", {"Title": "Intro"})]


def test_apply_then_revert_restores_db_value(fresh_db, lock_counter, no_tag_write):
    db = FakeDB({"1": {"Title": "01 - Intro", "path": "/m/1.mp3"}})
    fixes = [applier.FixRequest("1", rule_id=4, field="Title", after_value="Intro")]
    run_id, _ = applier.apply_fixes(db, fixes, rule_ids=[4])
    assert db.tracks["1"]["Title"] == "Intro"

    reverted = applier.revert_run(db, run_id)
    assert reverted == 1
    assert db.tracks["1"]["Title"] == "01 - Intro"  # restored byte-identical
    assert fresh_db.get_run(run_id)["status"] == schema.RUN_REVERTED
    (mut,) = fresh_db.get_mutations(run_id)
    assert mut["reverted"] is True
    # second revert is a no-op (mutation already flagged)
    assert applier.revert_run(db, run_id) == 0


def test_apply_revert_file_sha1_round_trip(fresh_db, lock_counter, tmp_path, monkeypatch):
    # Real file whose bytes mirror the field value, with a tag-write stub that
    # actually rewrites the file -> proves the applier's SHA-1 capture + revert
    # restore the original bytes (ID3 byte-identity, modelled).
    audio = tmp_path / "track.mp3"
    audio.write_bytes(b"01 - Intro")

    def fake_write(src, updates):
        audio.write_bytes(updates["Title"].encode())

    monkeypatch.setattr(applier, "_write_tags", fake_write)
    before = hashlib.sha1(audio.read_bytes()).hexdigest()

    db = FakeDB({"1": {"Title": "01 - Intro", "path": str(audio)}})
    run_id, _ = applier.apply_fixes(
        db, [applier.FixRequest("1", 4, "Title", "Intro")], rule_ids=[4]
    )
    (mut,) = fresh_db.get_mutations(run_id)
    assert mut["before_sha1"] == before
    assert mut["after_sha1"] == hashlib.sha1(b"Intro").hexdigest()  # file changed

    applier.revert_run(db, run_id)
    assert hashlib.sha1(audio.read_bytes()).hexdigest() == before  # bytes restored


def test_write_tags_disabled_skips_tag_mirror(fresh_db, lock_counter, monkeypatch):
    called = []
    monkeypatch.setattr(applier, "_write_tags", lambda *a: called.append(a))
    db = FakeDB({"1": {"Title": "01 - Intro", "path": "/m/1.mp3"}})
    applier.apply_fixes(
        db, [applier.FixRequest("1", 4, "Title", "Intro")], rule_ids=[4], write_tags=False
    )
    assert called == []  # never mirrored to file


def test_apply_skips_failed_db_write(fresh_db, lock_counter, no_tag_write):
    db = FakeDB({})  # unknown track -> update_tracks_metadata returns False
    run_id, applied = applier.apply_fixes(
        db, [applier.FixRequest("missing", 4, "Title", "X")], rule_ids=[4]
    )
    assert applied == 0
    assert fresh_db.get_run(run_id)["mutation_count"] == 0  # nothing journalled


class RaisingFakeDB(FakeDB):
    """The real facade's answer to an id the library lacks: ``UnknownTrackIds``."""

    def update_tracks_metadata(self, ids, updates):
        unknown = [tid for tid in ids if tid not in self.tracks]
        if unknown:
            raise UnknownTrackIds(unknown)
        return super().update_tracks_metadata(ids, updates)


def test_apply_skips_a_track_the_library_no_longer_holds(fresh_db, lock_counter, no_tag_write):
    db = RaisingFakeDB({"1": {"Title": "01 - Intro", "path": "/m/1.mp3"}})
    run_id, applied = applier.apply_fixes(
        db,
        [applier.FixRequest("gone", 4, "Title", "X"), applier.FixRequest("1", 4, "Title", "Intro")],
        rule_ids=[4],
    )
    assert applied == 1
    assert db.tracks["1"]["Title"] == "Intro"
    assert fresh_db.get_run(run_id)["mutation_count"] == 1


# --- v2: entity revert, honest status, sha1 skip ---------------------------

# Verbatim v1 DDL of a shipped install — the legacy log DB below is built from
# it, so the migration is exercised against the real pre-v2 shape.
_V1_DDL = """
CREATE TABLE runs (
    run_id         TEXT PRIMARY KEY,
    created_at     TEXT NOT NULL,
    status         TEXT NOT NULL,
    rule_ids       TEXT NOT NULL,
    note           TEXT NOT NULL DEFAULT '',
    mutation_count INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE mutations (
    mutation_id  TEXT PRIMARY KEY,
    run_id       TEXT NOT NULL REFERENCES runs(run_id),
    content_id   TEXT NOT NULL,
    rule_id      INTEGER NOT NULL,
    field        TEXT NOT NULL,
    before_value TEXT,
    after_value  TEXT,
    before_json  TEXT NOT NULL,
    before_sha1  TEXT,
    after_sha1   TEXT,
    file_path    TEXT,
    reverted     INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL
);
CREATE INDEX idx_mutations_run ON mutations(run_id);
"""


class EntityDB(FakeDB):
    """FakeDB that can also resurrect a journalled entity row (artist-merge undo)."""

    def __init__(self, tracks, *, restorable=True):
        super().__init__(tracks)
        self.restored = []
        self._restorable = restorable

    def restore_entity(self, entity_kind, entity_id, row):
        if not self._restorable:
            return False
        self.restored.append((entity_kind, entity_id, row))
        return True


def _sha1_spy(monkeypatch):
    """Count _file_sha1 calls instead of timing them."""
    calls = []

    def _spy(path):
        calls.append(path)
        return None

    monkeypatch.setattr(applier, "_file_sha1", _spy)
    return calls


def test_skips_sha1_when_not_writing_tags(fresh_db, lock_counter, monkeypatch, tmp_path):
    audio = tmp_path / "track.mp3"
    audio.write_bytes(b"01 - Intro")
    calls = _sha1_spy(monkeypatch)
    monkeypatch.setattr(applier, "_write_tags", lambda src, updates: None)

    db = FakeDB({"1": {"Title": "01 - Intro", "path": str(audio)}})
    run_id, applied = applier.apply_fixes(
        db, [applier.FixRequest("1", 4, "Title", "Intro")], rule_ids=[4], write_tags=False
    )

    assert applied == 1
    assert calls == []  # no file touched -> no whole-file read
    (mut,) = fresh_db.get_mutations(run_id)
    assert mut["before_sha1"] is None
    assert mut["after_sha1"] is None
    assert mut["file_path"] == str(audio)  # path still journalled


def test_hashes_twice_when_writing_tags(fresh_db, lock_counter, monkeypatch, tmp_path):
    audio = tmp_path / "track.mp3"
    audio.write_bytes(b"01 - Intro")
    calls = _sha1_spy(monkeypatch)
    monkeypatch.setattr(applier, "_write_tags", lambda src, updates: None)

    db = FakeDB({"1": {"Title": "01 - Intro", "path": str(audio)}})
    applier.apply_fixes(db, [applier.FixRequest("1", 4, "Title", "Intro")], rule_ids=[4])

    assert calls == [str(audio), str(audio)]  # before + after, behaviour unchanged


def test_revert_reinserts_deleted_entity(fresh_db, lock_counter, no_tag_write):
    run_id = fresh_db.create_run([])
    pre = {"ID": "7", "Name": "boys noize"}
    fresh_db.record_mutation(
        run_id,
        None,
        None,
        "Artist",
        before_value="boys noize",
        after_value=None,
        before_json=pre,
        entity_kind=schema.ENTITY_ARTIST,
        entity_id="7",
    )
    db = EntityDB({})

    assert applier.revert_run(db, run_id) == 1
    assert db.restored == [(schema.ENTITY_ARTIST, "7", pre)]
    assert lock_counter["n"] == 1  # the re-INSERT holds the master.db lock
    assert fresh_db.get_run(run_id)["status"] == schema.RUN_REVERTED
    (mut,) = fresh_db.get_mutations(run_id)
    assert mut["reverted"] is True
    assert no_tag_write == []  # entity row never touches a file


def test_revert_reinserts_entity_from_after_json(fresh_db, lock_counter, no_tag_write):
    run_id = fresh_db.create_run([])
    removed = {"ID": "7", "Name": "boys noize"}
    fresh_db.record_mutation(
        run_id,
        None,
        None,
        "Artist",
        before_value=None,
        after_value=None,
        before_json={},  # caller journalled the removed row as the post-image
        after_json=removed,
        entity_kind=schema.ENTITY_ARTIST,
        entity_id="7",
    )
    db = EntityDB({})
    assert applier.revert_run(db, run_id) == 1
    assert db.restored == [(schema.ENTITY_ARTIST, "7", removed)]


def test_entity_revert_without_support_is_not_complete(
    fresh_db, lock_counter, no_tag_write, caplog
):
    run_id = fresh_db.create_run([])
    fresh_db.record_mutation(
        run_id,
        None,
        None,
        "Artist",
        before_value="boys noize",
        after_value=None,
        before_json={"ID": "7", "Name": "boys noize"},
        entity_kind=schema.ENTITY_ARTIST,
        entity_id="7",
    )
    db = FakeDB({})  # plain fixer DB slice: no restore_entity

    with caplog.at_level("WARNING"):
        assert applier.revert_run(db, run_id) == 0
    assert fresh_db.get_run(run_id)["status"] == schema.RUN_REVERT_PARTIAL
    (mut,) = fresh_db.get_mutations(run_id)
    assert mut["reverted"] is False  # still pending, so a retry picks it up


def test_partial_revert_is_not_reported_complete(fresh_db, lock_counter, no_tag_write):
    db = FakeDB({"1": {"Title": "a1", "path": None}, "2": {"Title": "a2", "path": None}})
    run_id, applied = applier.apply_fixes(
        db,
        [applier.FixRequest("1", 4, "Title", "b1"), applier.FixRequest("2", 4, "Title", "b2")],
        rule_ids=[4],
    )
    assert applied == 2

    del db.tracks["1"]  # one track vanished -> its revert write fails
    assert applier.revert_run(db, run_id) == 1
    assert db.tracks["2"]["Title"] == "a2"  # the survivor was restored
    assert fresh_db.get_run(run_id)["status"] == schema.RUN_REVERT_PARTIAL

    db.tracks["1"] = {"Title": "b1", "path": None}  # retry once it is back
    assert applier.revert_run(db, run_id) == 1
    assert db.tracks["1"]["Title"] == "a1"
    assert fresh_db.get_run(run_id)["status"] == schema.RUN_REVERTED


def test_pre_v2_row_still_reverts(tmp_path, monkeypatch, lock_counter, no_tag_write):
    """A run journalled by the shipped v1 name-fixer reverts after the migration."""
    db_file = tmp_path / "metadata_fixer_log.db"
    conn = sqlite3.connect(str(db_file))
    try:
        conn.executescript(_V1_DDL)
        conn.execute(
            "INSERT INTO runs (run_id, created_at, status, rule_ids, note, mutation_count) "
            "VALUES ('run-v1', '2026-01-01T00:00:00+00:00', 'completed', '[4]', '', 1)"
        )
        conn.execute(
            "INSERT INTO mutations (mutation_id, run_id, content_id, rule_id, field, "
            "before_value, after_value, before_json, before_sha1, after_sha1, file_path, "
            "reverted, created_at) VALUES ('mut-v1', 'run-v1', '1', 4, 'Title', '01 - Intro', "
            "'Intro', ?, NULL, NULL, NULL, 0, '2026-01-01T00:00:01+00:00')",
            (json.dumps({"ID": "1", "Title": "01 - Intro"}),),
        )
        conn.commit()
    finally:
        conn.close()

    monkeypatch.setattr(schema, "_db_path", lambda: db_file)
    if getattr(schema._local, "conn", None) is not None:
        schema._local.conn.close()
        del schema._local.conn
    try:
        schema.init_db()
        db = FakeDB({"1": {"Title": "Intro", "path": None}})
        assert applier.revert_run(db, "run-v1") == 1
        assert db.tracks["1"]["Title"] == "01 - Intro"
        assert schema.get_run("run-v1")["status"] == schema.RUN_REVERTED
    finally:
        if getattr(schema._local, "conn", None) is not None:
            schema._local.conn.close()
            del schema._local.conn


# --- pre-image, stale guard, conflict guard, raw column restore, abort ------


class LiveCacheDB(FakeDB):
    """``get_track_details`` hands out the LIVE cache dict, as ``LiveRekordboxDB`` does."""

    def get_track_details(self, tid):
        return self.tracks.get(tid)


def test_pre_image_is_journalled_before_the_write(fresh_db, lock_counter, no_tag_write):
    # The write updates the live cache dict in place; journalling that dict itself
    # recorded the AFTER value as the pre-image.
    db = LiveCacheDB({"1": {"Title": "01 - Intro", "path": None}})
    run_id, _ = applier.apply_fixes(
        db, [applier.FixRequest("1", 4, "Title", "Intro")], rule_ids=[4]
    )
    (mut,) = fresh_db.get_mutations(run_id)
    assert mut["before_json"]["Title"] == "01 - Intro"
    assert mut["before_value"] == "01 - Intro"


def test_row_changed_since_the_scan_is_skipped_not_overwritten(
    fresh_db, lock_counter, no_tag_write
):
    db = FakeDB({"1": {"Title": "01 - Intro (edited)", "path": "/m/1.mp3"}})
    stats = applier.RunStats()
    run_id, applied = applier.apply_fixes(
        db,
        [applier.FixRequest("1", 4, "Title", "Intro", expect_before="01 - Intro")],
        rule_ids=[4],
        stats=stats,
    )
    assert applied == 0
    assert stats.stale == 1
    assert db.tracks["1"]["Title"] == "01 - Intro (edited)"
    assert no_tag_write == []
    assert fresh_db.get_run(run_id)["mutation_count"] == 0


def test_expect_before_ignores_surrounding_whitespace(fresh_db, lock_counter, no_tag_write):
    db = FakeDB({"1": {"Title": "01 - Intro  ", "path": None}})
    run_id, applied = applier.apply_fixes(
        db,
        [applier.FixRequest("1", 4, "Title", "Intro", expect_before="01 - Intro")],
        rule_ids=[4],
    )
    assert applied == 1
    applier.revert_run(db, run_id)
    assert db.tracks["1"]["Title"] == "01 - Intro  "  # the raw value comes back, spaces too


def test_revert_leaves_a_field_edited_after_the_run(fresh_db, lock_counter, no_tag_write):
    db = FakeDB(
        {"1": {"Title": "01 - Intro", "path": None}, "2": {"Title": "02 - B", "path": None}}
    )
    run_id, _ = applier.apply_fixes(
        db,
        [applier.FixRequest("1", 4, "Title", "Intro"), applier.FixRequest("2", 4, "Title", "B")],
        rule_ids=[4],
    )
    db.tracks["1"]["Title"] = "Intro (Club Mix)"  # the user fixed it by hand afterwards

    stats = applier.RunStats()
    assert applier.revert_run(db, run_id, stats=stats) == 1
    assert stats.conflicts == 1
    assert db.tracks["1"]["Title"] == "Intro (Club Mix)"  # later edit kept
    assert db.tracks["2"]["Title"] == "02 - B"
    assert fresh_db.get_run(run_id)["status"] == schema.RUN_REVERT_PARTIAL
    pending = [m for m in fresh_db.get_mutations(run_id) if not m["reverted"]]
    assert [m["content_id"] for m in pending] == ["1"]


class RefusingDB(FakeDB):
    """Rows stay readable, writes are refused (rbox while Rekordbox runs)."""

    refuse = False

    def update_tracks_metadata(self, ids, updates):
        return False if self.refuse else super().update_tracks_metadata(ids, updates)


_STACKED_BEFORE = "02 - Don’t Stop"


def _stacked_run(db):
    """Two fixes of one title, as ``compose`` plans them: rule 4, then rule 6."""
    run_id, applied = applier.apply_fixes(
        db,
        [
            applier.FixRequest("1", 4, "Title", "Don’t Stop"),
            applier.FixRequest("1", 6, "Title", "Don't Stop"),
        ],
        rule_ids=[4, 6],
    )
    assert applied == 2
    return run_id


def test_refused_revert_of_a_stacked_field_is_no_conflict(fresh_db, lock_counter, no_tag_write):
    # PC test 2026-12-01: a revert refused while Rekordbox ran reported 4 "edited after
    # the fix" fields — the older fix of each stacked title faced the newer value.
    db = RefusingDB({"1": {"Title": _STACKED_BEFORE, "path": None}})
    run_id = _stacked_run(db)

    db.refuse = True
    stats = applier.RunStats()
    assert applier.revert_run(db, run_id, stats=stats) == 0
    assert stats.conflicts == 0
    assert db.tracks["1"]["Title"] == "Don't Stop"
    assert fresh_db.get_run(run_id)["status"] == schema.RUN_REVERT_PARTIAL

    db.refuse = False  # Rekordbox closed: the retry takes both back
    stats = applier.RunStats()
    assert applier.revert_run(db, run_id, stats=stats) == 2
    assert stats.conflicts == 0
    assert db.tracks["1"]["Title"] == _STACKED_BEFORE
    assert fresh_db.get_run(run_id)["status"] == schema.RUN_REVERTED


def test_user_edit_of_a_stacked_field_counts_once(fresh_db, lock_counter, no_tag_write):
    db = FakeDB({"1": {"Title": _STACKED_BEFORE, "path": None}})
    run_id = _stacked_run(db)
    db.tracks["1"]["Title"] = "Don't Stop (Club Mix)"  # edited by hand after the run

    stats = applier.RunStats()
    assert applier.revert_run(db, run_id, stats=stats) == 0
    assert stats.conflicts == 1  # one field kept, not one per stacked fix
    assert db.tracks["1"]["Title"] == "Don't Stop (Club Mix)"
    assert all(not m["reverted"] for m in fresh_db.get_mutations(run_id))


class _Row:
    """A raw ``DjmdContent`` row: plain attributes + ``to_dict`` like rbox's objects."""

    def __init__(self, **cols):
        self.__dict__.update(cols)

    def to_dict(self):
        return dict(self.__dict__)


class RawDB:
    """Live-like facade: raw rows + a live cache; artist writes mint ids like rbox.

    ``update_tracks_metadata({"Artist": name})`` finds-or-creates an artist row by
    name — also for ``""``, the way ``update_content_artist`` mints an empty-name row.
    Every write bumps ``rb_local_usn``, as ``update_content`` does. ``update_content``
    skips a None attribute, as rbox 0.1.7 does: it cannot write NULL.
    """

    def __init__(self, rows):
        self.rows = {tid: _Row(id=tid, **cols) for tid, cols in rows.items()}
        self.artist_ids = {"Somebody": "A1"}
        self.minted_names = []
        self.cache = {
            tid: {
                "ID": tid,
                "Title": r.title,
                "Artist": self._name(r.artist_id),
                "path": r.folder_path,
            }
            for tid, r in self.rows.items()
        }

    def _name(self, artist_id):
        return next((n for n, i in self.artist_ids.items() if i == artist_id), "")

    def get_artist_by_id(self, artist_id):
        name = self._name(artist_id)
        return _Row(id=artist_id, name=name) if name else None

    def get_track_details(self, tid):
        return self.cache.get(tid)

    def get_content_by_id(self, tid):
        row = self.rows.get(tid)
        return None if row is None else _Row(**row.to_dict())

    def update_content(self, item):
        row = self.rows[item.id]
        for col, value in item.to_dict().items():
            if value is not None and col != "rb_local_usn":
                setattr(row, col, value)
        row.rb_local_usn += 1
        return True

    def update_tracks_metadata(self, ids, updates):
        for tid in ids:
            row = self.rows[tid]
            if "Title" in updates:
                row.title = updates["Title"]
                self.cache[tid]["Title"] = updates["Title"]
            if "Artist" in updates:
                name = updates["Artist"]
                if name not in self.artist_ids:
                    self.artist_ids[name] = f"A{len(self.artist_ids) + 1}"
                    self.minted_names.append(name)
                row.artist_id = self.artist_ids[name]
                self.cache[tid]["Artist"] = name
            row.rb_local_usn += 1
        return True


def test_raw_column_restore_puts_back_the_artist_link(fresh_db, lock_counter, no_tag_write):
    db = RawDB(
        {
            "1": {
                "title": "Strobe (Deadmau5)",
                "artist_id": None,
                "rb_local_usn": 10,
                "bpm": 12800,
                "folder_path": None,
            }
        }
    )
    pre = db.rows["1"].to_dict()
    fixes = [
        applier.FixRequest("1", 1, "Artist", "Deadmau5", expect_before=""),
        applier.FixRequest("1", 1, "Title", "Strobe", expect_before="Strobe (Deadmau5)"),
    ]
    run_id, applied = applier.apply_fixes(db, fixes, rule_ids=[1])
    assert applied == 2
    assert db.rows["1"].artist_id == "A2"
    assert db.rows["1"].title == "Strobe"

    assert applier.revert_run(db, run_id) == 2
    after = db.rows["1"].to_dict()
    # PR #129 review: the NULL pre-image was set as None, which rbox skips — the run's
    # artist stayed linked while the run read "reverted". "" is "no artist" too.
    assert after["artist_id"] == ""  # the link is cleared, not pointed at a "" artist
    assert "" not in db.minted_names
    same = ("rb_local_usn", "artist_id")
    unchanged = {k: v for k, v in after.items() if k not in same}
    assert unchanged == {k: v for k, v in pre.items() if k not in same}
    assert after["rb_local_usn"] > pre["rb_local_usn"]  # Rekordbox must see the revert
    assert db.cache["1"]["Artist"] == ""
    assert db.cache["1"]["Title"] == "Strobe (Deadmau5)"
    assert fresh_db.get_run(run_id)["status"] == schema.RUN_REVERTED
    # the journalled raw pre-image is exactly the row before the apply
    first = fresh_db.get_mutations(run_id)[0]
    assert first["before_json"]["djmd_content"] == pre


# --- master.db, not the cache: edits made in Rekordbox while the app stays open ----


def _rekordbox_edit(db: RawDB, tid: str, **cols) -> None:
    """Rekordbox writes master.db while the app runs: the raw row changes, the cache not."""
    row = db.rows[tid]
    for col, value in cols.items():
        setattr(row, col, value)
    row.rb_local_usn += 1


def _raw_track(title: str, artist_id: str | None = "A1", cls: type[RawDB] = RawDB) -> RawDB:
    return cls(
        {"1": {"title": title, "artist_id": artist_id, "rb_local_usn": 10, "folder_path": None}}
    )


def _rule1_pair(title: str, artist: str, scanned_title: str) -> list[applier.FixRequest]:
    """A rule-1 finding as ``service.plan_fixes`` plans it: the artist, then the title."""
    return [
        applier.FixRequest("1", 1, "Artist", artist, expect_before=""),
        applier.FixRequest("1", 1, "Title", title, expect_before=scanned_title),
    ]


def test_post_image_is_journalled_after_the_write(fresh_db, lock_counter, no_tag_write):
    db = _raw_track("01 - Intro")
    run_id, _ = applier.apply_fixes(
        db, [applier.FixRequest("1", 4, "Title", "Intro", expect_before="01 - Intro")], rule_ids=[4]
    )
    (mut,) = fresh_db.get_mutations(run_id)
    assert mut["before_json"]["djmd_content"]["title"] == "01 - Intro"
    assert mut["after_json"]["djmd_content"]["title"] == "Intro"
    assert mut["after_json"]["djmd_content"]["rb_local_usn"] == 11


def test_revert_keeps_a_title_edited_in_rekordbox(fresh_db, lock_counter, no_tag_write):
    # PR #129 review, reproduced on a library copy: the conflict check read the cache,
    # which an edit made in Rekordbox never reaches, and wrote the old title over it.
    db = _raw_track("2. New Thang")
    run_id, applied = applier.apply_fixes(
        db,
        [applier.FixRequest("1", 4, "Title", "New Thang", expect_before="2. New Thang")],
        rule_ids=[4],
    )
    assert applied == 1
    _rekordbox_edit(db, "1", title="My own title (edited in Rekordbox)")
    assert db.cache["1"]["Title"] == "New Thang"  # the cache never saw the edit

    stats = applier.RunStats()
    assert applier.revert_run(db, run_id, stats=stats) == 0
    assert stats.conflicts == 1
    assert db.rows["1"].title == "My own title (edited in Rekordbox)"
    assert fresh_db.get_run(run_id)["status"] == schema.RUN_REVERT_PARTIAL


def test_revert_keeps_an_artist_repointed_in_rekordbox(fresh_db, lock_counter, no_tag_write):
    db = _raw_track("Strobe (Deadmau5)", artist_id=None)
    run_id, applied = applier.apply_fixes(
        db,
        [
            applier.FixRequest("1", 1, "Artist", "Deadmau5", expect_before=""),
            applier.FixRequest("1", 1, "Title", "Strobe", expect_before="Strobe (Deadmau5)"),
        ],
        rule_ids=[1],
    )
    assert applied == 2
    _rekordbox_edit(db, "1", artist_id="A1")  # "Somebody", set in Rekordbox

    stats = applier.RunStats()
    assert applier.revert_run(db, run_id, stats=stats) == 1
    assert stats.conflicts == 1
    assert db.rows["1"].artist_id == "A1"  # the later edit stays
    assert db.rows["1"].title == "Strobe (Deadmau5)"  # the untouched field comes back


def test_row_journalled_without_post_image_checks_master_db(fresh_db, lock_counter, no_tag_write):
    db = _raw_track("Intro")  # what the run wrote
    pre = {**db.rows["1"].to_dict(), "title": "01 - Intro"}
    run_id = fresh_db.create_run([4])
    fresh_db.record_mutation(
        run_id,
        "1",
        4,
        "Title",
        before_value="01 - Intro",
        after_value="Intro",
        before_json={"ID": "1", "Title": "01 - Intro", "djmd_content": pre},
    )
    _rekordbox_edit(db, "1", title="Edited in Rekordbox")

    stats = applier.RunStats()
    assert applier.revert_run(db, run_id, stats=stats) == 0
    assert stats.conflicts == 1
    assert db.rows["1"].title == "Edited in Rekordbox"


def test_apply_skips_a_title_edited_in_rekordbox_since_the_scan(
    fresh_db, lock_counter, no_tag_write
):
    # PR #129 review: the stale guard compared the reviewed value with the cache, so a
    # Rekordbox edit made since the scan was overwritten by a fix nobody checked against it.
    db = _raw_track("3. Burnin")
    _rekordbox_edit(db, "1", title="My own title (edited in Rekordbox)")
    stats = applier.RunStats()
    run_id, applied = applier.apply_fixes(
        db,
        [applier.FixRequest("1", 4, "Title", "Burnin", expect_before="3. Burnin")],
        rule_ids=[4],
        stats=stats,
    )
    assert (applied, stats.stale) == (0, 1)
    assert db.rows["1"].title == "My own title (edited in Rekordbox)"
    assert fresh_db.get_run(run_id)["mutation_count"] == 0


def test_apply_skips_an_artist_set_in_rekordbox_since_the_scan(
    fresh_db, lock_counter, no_tag_write
):
    db = _raw_track("Strobe (Deadmau5)", artist_id=None)
    _rekordbox_edit(db, "1", artist_id="A1")  # the cache still shows no artist
    assert db.cache["1"]["Artist"] == ""
    stats = applier.RunStats()
    run_id, applied = applier.apply_fixes(
        db,
        [applier.FixRequest("1", 1, "Artist", "Deadmau5", expect_before="")],
        rule_ids=[1],
        stats=stats,
    )
    assert (applied, stats.stale) == (0, 1)
    assert db.rows["1"].artist_id == "A1"
    assert db.minted_names == []
    assert fresh_db.get_run(run_id)["mutation_count"] == 0


def test_apply_resolves_the_stored_artist_name_by_id(fresh_db, lock_counter, no_tag_write):
    # An unchanged row is no false "stale": artist_id A1 reads back as "Somebody".
    db = _raw_track("Song", artist_id="A1")
    run_id, applied = applier.apply_fixes(
        db,
        [applier.FixRequest("1", 5, "Artist", "Somebody Else", expect_before="Somebody")],
        rule_ids=[5],
    )
    assert applied == 1
    (mut,) = fresh_db.get_mutations(run_id)
    assert mut["before_value"] == "Somebody"
    assert mut["after_json"]["djmd_content"]["artist_id"] == db.artist_ids["Somebody Else"]


@pytest.mark.parametrize(
    "edit",
    [{"artist_id": "A1"}, {"title": "Song (Someone) [edited in Rekordbox]"}],
    ids=["artist-set", "title-edited"],
)
def test_rule1_pair_is_skipped_whole_when_one_field_changed(
    edit, fresh_db, lock_counter, no_tag_write
):
    # PR #129 review, reproduced with rbox on a synthetic library: only the fix of the
    # edited field counted as stale, its partner was written — a stripped title next to
    # the artist set in Rekordbox, or a new artist next to the title edited there.
    db = _raw_track("Song (Someone)", artist_id=None)
    _rekordbox_edit(db, "1", **edit)
    before = db.rows["1"].to_dict()
    stats = applier.RunStats()
    run_id, applied = applier.apply_fixes(
        db, _rule1_pair("Song", "Someone", "Song (Someone)"), rule_ids=[1], stats=stats
    )
    assert (applied, stats.stale, stats.skipped) == (0, 2, 0)
    assert db.rows["1"].to_dict() == before  # neither half written
    assert db.minted_names == []
    assert fresh_db.get_run(run_id)["mutation_count"] == 0


def test_stacked_fixes_check_the_scanned_value_once(fresh_db, lock_counter, no_tag_write):
    # As plan_fixes stacks them: the second fix expects the first one's result.
    db = _raw_track(_STACKED_BEFORE)
    curly = _STACKED_BEFORE.removeprefix("02 - ")  # rule 4's result, rule 6's input
    stats = applier.RunStats()
    _run_id, applied = applier.apply_fixes(
        db,
        [
            applier.FixRequest("1", 4, "Title", curly, expect_before=_STACKED_BEFORE),
            applier.FixRequest("1", 6, "Title", "Don't Stop", expect_before=curly),
        ],
        rule_ids=[4, 6],
        stats=stats,
    )
    assert (applied, stats.stale) == (2, 0)
    assert db.rows["1"].title == "Don't Stop"


class ArtistRefusingDB(RawDB):
    """The library refuses every artist write (``update_tracks_metadata`` -> False)."""

    def update_tracks_metadata(self, ids, updates):
        return False if "Artist" in updates else super().update_tracks_metadata(ids, updates)


def test_a_refused_fix_ends_its_track(fresh_db, lock_counter, no_tag_write):
    db = _raw_track("Song (Someone)", artist_id=None, cls=ArtistRefusingDB)
    stats = applier.RunStats()
    run_id, applied = applier.apply_fixes(
        db, _rule1_pair("Song", "Someone", "Song (Someone)"), rule_ids=[1], stats=stats
    )
    assert (applied, stats.skipped, stats.stale) == (0, 2, 0)
    assert db.rows["1"].title == "Song (Someone)"  # the artist's name is not stripped away
    assert fresh_db.get_run(run_id)["mutation_count"] == 0


class DeafArtistDB(RawDB):
    """``update_content`` reports success but drops the ``artist_id`` change."""

    def update_content(self, item):
        item.artist_id = self.rows[item.id].artist_id
        return super().update_content(item)


def test_a_restore_that_did_not_land_stays_pending(fresh_db, lock_counter, no_tag_write):
    db = _raw_track("Strobe (Deadmau5)", artist_id=None, cls=DeafArtistDB)
    run_id, applied = applier.apply_fixes(
        db, _rule1_pair("Strobe", "Deadmau5", "Strobe (Deadmau5)"), rule_ids=[1]
    )
    assert applied == 2
    linked = db.rows["1"].artist_id

    stats = applier.RunStats()
    assert applier.revert_run(db, run_id, stats=stats) == 1  # the title only
    assert stats.conflicts == 0
    assert db.rows["1"].title == "Strobe (Deadmau5)"
    assert db.rows["1"].artist_id == linked
    assert db.cache["1"]["Artist"] == "Deadmau5"  # the cache is not told otherwise
    assert fresh_db.get_run(run_id)["status"] == schema.RUN_REVERT_PARTIAL
    (pending,) = [m for m in fresh_db.get_mutations(run_id) if not m["reverted"]]
    assert pending["field"] == "Artist"


def test_abort_stops_before_the_next_write(fresh_db, lock_counter, no_tag_write, monkeypatch):
    monkeypatch.setattr(applier, "ABORT_CHECK_EVERY", 1)
    answers = iter([False, False, True])
    db = FakeDB({str(i): {"Title": f"0{i} - T{i}", "path": None} for i in range(1, 6)})
    stats = applier.RunStats()
    run_id, applied = applier.apply_fixes(
        db,
        [applier.FixRequest(str(i), 4, "Title", f"T{i}") for i in range(1, 6)],
        rule_ids=[4],
        stats=stats,
        should_abort=lambda: next(answers),
    )
    assert applied == 2
    assert stats.aborted is True
    assert db.tracks["3"]["Title"] == "03 - T3"
    assert fresh_db.get_run(run_id)["status"] == schema.RUN_FAILED
    assert applier.revert_run(db, run_id) == 2  # an aborted run is still revertable
    assert db.tracks["1"]["Title"] == "01 - T1"


def test_revert_without_tag_writes_counts_the_files_left(
    fresh_db, lock_counter, tmp_path, monkeypatch
):
    audio = tmp_path / "t.mp3"
    audio.write_bytes(b"01 - Intro")

    def fake_write(src, updates):
        audio.write_bytes(updates["Title"].encode())
        return True

    monkeypatch.setattr(applier, "_write_tags", fake_write)
    db = FakeDB({"1": {"Title": "01 - Intro", "path": str(audio)}})
    run_id, _ = applier.apply_fixes(
        db, [applier.FixRequest("1", 4, "Title", "Intro")], rule_ids=[4]
    )
    stats = applier.RunStats()
    assert applier.revert_run(db, run_id, write_tags=False, stats=stats) == 1
    assert db.tracks["1"]["Title"] == "01 - Intro"
    assert stats.files_left == 1
    assert audio.read_bytes() == b"Intro"  # the setting forbids touching the file


# --------------------------------------------------------------- XML mode (rows carry "id")

_XML_LIBRARY = """<?xml version="1.0" encoding="UTF-8"?>
<DJ_PLAYLISTS Version="1.0.0">
  <PRODUCT Name="rekordbox" Version="6.0.0" Company="AlphaTheta"/>
  <COLLECTION Entries="3">
    <TRACK TrackID="11" Name="01 - Intro" Artist="Jack" Location=""/>
    <TRACK TrackID="12" Name="Strobe (Deadmau5)" Location=""/>
    <TRACK TrackID="13" Name="Clean Title" Artist="Clean Artist" Location=""/>
  </COLLECTION>
  <PLAYLISTS><NODE Type="0" Name="ROOT" Count="0"/></PLAYLISTS>
</DJ_PLAYLISTS>
"""


@pytest.fixture
def xml_library(tmp_path):
    """The real library facade in XML mode on a small file. Yields ``(db, names_on_disk)``."""
    pytest.importorskip("rbox")
    from app.database import RekordboxDB

    path = tmp_path / "rekordbox.xml"
    path.write_text(_XML_LIBRARY, encoding="utf-8")
    db = RekordboxDB()
    db.mode = "xml"
    assert db.load_library(str(path))

    def names_on_disk():
        return {
            t.get("TrackID"): (t.get("Name"), t.get("Artist"))
            for t in ET.parse(path).getroot().iter("TRACK")
        }

    yield db, names_on_disk


def test_xml_row_is_journalled_with_its_id_and_reverted(fresh_db, no_tag_write, xml_library):
    db, names_on_disk = xml_library
    assert "ID" not in db.tracks["11"]  # the shape this test is about
    before = names_on_disk()
    run_id, applied = applier.apply_fixes(
        db, [applier.FixRequest("11", 4, "Title", "Intro", "01 - Intro")], rule_ids=[4]
    )
    assert applied == 1
    assert names_on_disk() == {**before, "11": ("Intro", "Jack"), "12": (before["12"][0], "")}
    (mut,) = fresh_db.get_mutations(run_id)
    assert mut["before_json"]["ID"] == "11"
    assert mut["before_json"]["Title"] == "01 - Intro"

    assert applier.revert_run(db, run_id) == 1
    assert fresh_db.get_run(run_id)["status"] == schema.RUN_REVERTED
    assert names_on_disk()["11"] == before["11"]
    assert db.tracks["11"]["Title"] == "01 - Intro"


def test_xml_row_without_an_artist_attribute_can_be_reverted(fresh_db, no_tag_write, xml_library):
    db, names_on_disk = xml_library
    assert db.tracks["12"]["Artist"] is None
    fixes = [
        applier.FixRequest("12", 1, "Artist", "Deadmau5", ""),
        applier.FixRequest("12", 1, "Title", "Strobe", "Strobe (Deadmau5)"),
    ]
    run_id, applied = applier.apply_fixes(db, fixes, rule_ids=[1])
    assert applied == 2
    assert names_on_disk()["12"] == ("Strobe", "Deadmau5")

    assert applier.revert_run(db, run_id) == 2
    assert fresh_db.get_run(run_id)["status"] == schema.RUN_REVERTED
    assert names_on_disk()["12"] == ("Strobe (Deadmau5)", "")


def test_the_image_id_of_a_live_row_is_its_own(fresh_db, lock_counter, no_tag_write):
    db = FakeDB({"1": {"ID": "1", "id": "other", "Title": "01 - Intro", "path": None}})
    run_id, _ = applier.apply_fixes(
        db, [applier.FixRequest("1", 4, "Title", "Intro")], rule_ids=[4]
    )
    (mut,) = fresh_db.get_mutations(run_id)
    assert mut["before_json"]["ID"] == "1"
    assert "id" not in mut["before_json"]
