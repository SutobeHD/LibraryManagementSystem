"""variant_schema + variant_detector tests (analysis-remix-detector T-2, T-3, T-5, T-6).

Title-only M1 path: schema/migration, classification (consuming the shared
external_track_match API), canonical picking (OQ2), clustering + confidence
tiers (OQ3), sidecar persistence, incremental rescans, pins, stats, scan jobs and
the at-import hook. Pure stdlib sqlite3 — no network, no master.db, no rbox.
db_path injected so no real MUSIC_DIR is touched.

T-VD-01..03 (precision/recall on the 200-track owner corpus) stay pending until
T-1 lands ``tests/fixtures/variant_detector/labelled_corpus.json``; the synthetic
corpus next to it checks the same shape on made-up titles.
"""

from __future__ import annotations

import ast
import json
import sqlite3
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from app import variant_detector as vd
from app import variant_schema

FIXTURES = Path(__file__).parent / "fixtures" / "variant_detector"


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "variants.db"


def _t(tid: Any, title: str, artist: str = "Deadmau5", **extra: Any) -> dict[str, Any]:
    return {"ID": tid, "Title": title, "Artist": artist, **extra}


# ── variant_schema (T-2) ──────────────────────────────────────────────────────


def test_migrate_creates_tables_and_stamps_version():
    conn = sqlite3.connect(":memory:")
    assert variant_schema.migrate(conn) == variant_schema.SCHEMA_VERSION
    names = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    assert {"track_variants", "variant_meta"} <= names
    idx = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
    }
    assert {"ix_variants_root", "ix_variants_parent"} <= idx


def test_migrate_idempotent():
    conn = sqlite3.connect(":memory:")
    variant_schema.migrate(conn)
    assert variant_schema.migrate(conn) == variant_schema.SCHEMA_VERSION


def test_migrate_leaves_newer_db_untouched(caplog):
    conn = sqlite3.connect(":memory:")
    variant_schema.migrate(conn)
    variant_schema._set_schema_version(conn, variant_schema.SCHEMA_VERSION + 9)
    conn.commit()
    assert variant_schema.migrate(conn) == variant_schema.SCHEMA_VERSION + 9


# ── classify_track (T-3) ───────────────────────────────────────────────────────


def test_classify_extended_mix():
    c = vd.classify_track({"ID": 1, "Title": "Strobe (Extended Mix)", "Artist": "Deadmau5"})
    assert c["variant_label"] == "extended"
    assert c["normalised_root"] == "strobe"
    assert c["remixer"] is None


def test_classify_remix_captures_remixer():
    c = vd.classify_track({"ID": 2, "Title": "Strobe (Eric Prydz Remix)", "Artist": "Deadmau5"})
    assert c["variant_label"] == "remix"
    assert c["remixer"] == "Eric Prydz"


def test_classify_untagged_defaults_to_original():
    c = vd.classify_track({"ID": 3, "Title": "Strobe", "Artist": "Deadmau5"})
    assert c["variant_label"] == "original"


@pytest.mark.xfail(
    strict=True,
    reason="external_track_match.parse_version_tag tries the remixer shape before the pure "
    "variant shape: '(Radio Edit)' -> remixer 'Radio', label 'edit' (9 of 5042 real titles). "
    "Fix belongs to external-track-match (PR #130 owns that file).",
)
def test_classify_radio_edit_is_radio():
    c = vd.classify_track({"ID": 4, "Title": "Bayside (Radio Edit)", "Artist": "X"})
    assert (c["variant_label"], c["remixer"]) == ("radio", None)


# ── pick_canonical (OQ2) ──────────────────────────────────────────────────────


def test_pick_canonical_prefers_original():
    members = [
        {"ID": 10, "Title": "Strobe (Extended Mix)"},
        {"ID": 11, "Title": "Strobe"},
    ]
    assert vd.pick_canonical(members) == 11


def test_pick_canonical_user_pin_overrides():
    members = [
        {"ID": 10, "Title": "Strobe", "is_canonical": 0},
        {"ID": 11, "Title": "Strobe (VIP)", "is_canonical": 1},
    ]
    assert vd.pick_canonical(members) == 11


def test_pick_canonical_tiebreak_lowest_id():
    members = [
        {"ID": 20, "Title": "Strobe"},
        {"ID": 9, "Title": "Strobe"},
    ]
    assert vd.pick_canonical(members) == 9


def test_pick_canonical_tiebreak_is_numeric_for_string_ids():
    # Library ids are strings ("9" < "10" as text would pick "10").
    members = [{"ID": "10", "Title": "Strobe"}, {"ID": "9", "Title": "Strobe"}]
    assert vd.pick_canonical(members) == "9"
    pinned = [
        {"ID": "10", "Title": "A", "is_canonical": 1},
        {"ID": "9", "Title": "B", "is_canonical": 1},
    ]
    assert vd.pick_canonical(pinned) == "9"


def test_pick_canonical_earliest_release():
    members = [
        {"ID": 30, "Title": "Strobe (Edit)", "ReleaseDate": "2010-01-01"},
        {"ID": 31, "Title": "Strobe (Edit)", "ReleaseDate": "2007-01-01"},
    ]
    assert vd.pick_canonical(members) == 31


def test_pick_canonical_reads_the_library_release_year():
    # Library rows carry ReleaseYear (0 = unknown), not ReleaseDate.
    members = [
        {"ID": 30, "Title": "Strobe (A Remix)", "ReleaseYear": 2010},
        {"ID": 31, "Title": "Strobe (B Remix)", "ReleaseYear": 2007},
        {"ID": 29, "Title": "Strobe (C Remix)", "ReleaseYear": 0},
    ]
    assert vd.pick_canonical(members) == 31


def test_pick_canonical_shortest_whole_title_breaks_a_tie():
    # Members share the root, so the bonus must look at the whole title.
    members = [
        {"ID": 1, "Title": "Strobe (Some Long Remixer Name Remix)"},
        {"ID": 2, "Title": "Strobe (Kiro Remix)"},
    ]
    assert vd.pick_canonical(members) == 2


def test_pick_canonical_empty():
    assert vd.pick_canonical([]) is None


# ── cluster_by_root + confidence tiers (OQ3) ──────────────────────────────────


def test_cluster_same_artist_high_confidence():
    tracks = [_t(1, "Strobe"), _t(2, "Strobe (Extended Mix)")]
    rows = vd.cluster_by_root(tracks)
    assert len(rows) == 1
    assert rows[0]["track_id"] == "2"
    assert rows[0]["parent_track_id"] == "1"
    assert rows[0]["confidence"] == vd.CONFIDENCE_SAME_ARTIST


def test_cluster_cross_artist_lower_confidence():
    tracks = [_t(1, "Strobe"), _t(2, "Strobe (Someone Remix)", "Other DJ")]
    rows = vd.cluster_by_root(tracks)
    assert rows[0]["confidence"] == vd.CONFIDENCE_ROOT_ONLY


def test_cluster_singleton_emits_no_edge():
    rows = vd.cluster_by_root([_t(1, "Lonely Track", "X")])
    assert rows == []


def test_cluster_include_unlinked_adds_canonical_and_singletons():
    tracks = [
        _t(1, "Strobe"),
        _t(2, "Strobe (Extended Mix)"),
        _t(3, "Lonely", "X"),
        _t(4, "(Intro)", "X"),  # empty root: never grouped, still classified
        _t(5, "(Outro)", "Y"),
    ]
    rows = {r["track_id"]: r for r in vd.cluster_by_root(tracks, include_unlinked=True)}
    assert set(rows) == {"1", "2", "3", "4", "5"}
    assert rows["1"]["parent_track_id"] is None
    assert rows["1"]["confidence"] == vd.CONFIDENCE_SAME_ARTIST  # best edge of its cluster
    assert rows["3"]["confidence"] == vd.CONFIDENCE_UNLINKED
    assert rows["4"]["parent_track_id"] is None and rows["5"]["parent_track_id"] is None


def test_cluster_pinned_member_becomes_canonical():
    tracks = [_t(1, "Strobe"), _t(2, "Strobe (Extended Mix)")]
    rows = vd.cluster_by_root(tracks, pinned={"2"})
    assert [(r["track_id"], r["parent_track_id"]) for r in rows] == [("1", "2")]


# ── synthetic corpus (stand-in for the T-1 owner corpus) ────────────────────────


def _corpus(name: str) -> list[dict[str, Any]]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))["tracks"]


def _as_library(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"ID": r["track_id"], "Title": r["title"], "Artist": r["artist"]} for r in rows]


def test_synthetic_corpus_is_stratified():
    buckets = Counter(r["genre"] for r in _corpus("synthetic_corpus.json"))
    assert set(buckets) == {"techno", "house", "dnb", "ambient", "pop", "rock"}
    assert min(buckets.values()) >= 5


def test_synthetic_corpus_labels_roots_and_parents():
    corpus = _corpus("synthetic_corpus.json")
    stored = {
        r["track_id"]: r for r in vd.cluster_by_root(_as_library(corpus), include_unlinked=True)
    }
    hits = 0
    for row in corpus:
        c = vd.classify_track(
            {"ID": row["track_id"], "Title": row["title"], "Artist": row["artist"]}
        )
        parent = row["expected_parent"]
        hits += (
            c["variant_label"] == row["expected_label"]
            and c["normalised_root"] == row["expected_root"]
            and c["remixer"] == row["expected_remixer"]
            and stored[str(row["track_id"])]["parent_track_id"]
            == (None if parent is None else str(parent))
        )
    assert hits / len(corpus) >= 0.95


@pytest.mark.skipif(
    not (FIXTURES / "labelled_corpus.json").exists(),
    reason="T-VD-01..03 pending: T-1 owner corpus (200 hand-labelled library tracks) not checked in",
)
def test_labelled_corpus_precision_and_recall_gates():
    corpus = _corpus("labelled_corpus.json")
    labelled = [r for r in corpus if r.get("expected_label")]
    predicted = {
        r["track_id"]: vd.classify_track(
            {"ID": r["track_id"], "Title": r["title"], "Artist": r["artist"]}
        )["variant_label"]
        for r in labelled
    }
    tagged = [r for r in labelled if predicted[r["track_id"]] != "original"]
    precision = sum(predicted[r["track_id"]] == r["expected_label"] for r in tagged) / max(
        len(tagged), 1
    )
    variants = [r for r in labelled if r["expected_label"] != "original"]
    recall = sum(predicted[r["track_id"]] == r["expected_label"] for r in variants) / max(
        len(variants), 1
    )
    assert precision >= 0.95
    assert recall >= 0.80
    for genre in {r["genre"] for r in labelled}:
        bucket = [r for r in tagged if r["genre"] == genre]
        if len(bucket) >= 5:
            hit = sum(predicted[r["track_id"]] == r["expected_label"] for r in bucket)
            assert hit / len(bucket) >= 0.95, genre


# ── persistence: full scan (T-3/T-5) ─────────────────────────────────────────


def test_scan_persists_every_track_and_reads_back(db_path):
    tracks = [
        _t(1, "Strobe"),
        _t(2, "Strobe (Radio Mix)"),
        _t(3, "Strobe (Club Mix)"),
        _t(4, "Ghosts", "Other"),
    ]
    summary = vd.scan(tracks, db_path=db_path)
    assert summary["classified"] == 4
    assert summary["clusters"] == 1
    assert summary["edges"] == 2
    assert summary["auto_grouped"] == 2
    v2 = vd.get_variants(2, db_path=db_path)
    assert v2[0]["parent_track_id"] == "1"
    assert v2[0]["track_id"] == "2"
    cluster = vd.get_cluster("strobe", db_path=db_path)
    assert cluster["canonical_track_id"] == "1"
    assert cluster["members"][0]["track_id"] == "1"
    assert {m["track_id"] for m in cluster["members"]} == {"1", "2", "3"}
    assert vd.get_track_cluster("4", db_path=db_path)["members"][0]["canonical"] is False


def test_full_rescan_replaces_old_rows(db_path):
    vd.scan([_t(1, "Strobe"), _t(2, "Strobe (Club Mix)")], db_path=db_path)
    vd.scan([_t(1, "Strobe"), _t(2, "Ghosts (Club Mix)")], db_path=db_path)
    assert vd.get_cluster("strobe", db_path=db_path)["canonical_track_id"] is None
    assert len(vd.get_variants("2", db_path=db_path)) == 1


def test_scan_of_an_empty_library_clears_the_title_rows(db_path):
    vd.scan([_t(1, "Strobe"), _t(2, "Strobe (Club Mix)")], db_path=db_path)
    assert vd.scan([], db_path=db_path)["classified"] == 0
    assert vd.stats(db_path=db_path)["total_classified"] == 0


def test_upsert_replaces_in_place(db_path):
    vd.init(db_path)
    row = {
        "track_id": 5,
        "variant_label": "remix",
        "normalised_root": "x",
        "remixer": "A",
        "parent_track_id": 4,
        "confidence": 0.75,
        "source": vd.SOURCE_TITLE,
        "computed_at": "2026-05-30T00:00:00+00:00",
    }
    vd.upsert_variant(row, db_path=db_path)
    vd.upsert_variant({**row, "confidence": 0.55}, db_path=db_path)
    got = vd.get_variants(5, db_path=db_path)
    assert len(got) == 1
    assert got[0]["confidence"] == 0.55


def test_upsert_with_null_parent_does_not_duplicate(db_path):
    row = {
        "track_id": 7,
        "variant_label": "original",
        "normalised_root": "x",
        "remixer": None,
        "parent_track_id": None,
        "confidence": 0.0,
        "source": vd.SOURCE_TITLE,
        "computed_at": "2026-05-30T00:00:00+00:00",
    }
    vd.upsert_variant(row, db_path=db_path)
    vd.upsert_variant(row, db_path=db_path)
    assert len(vd.get_variants(7, db_path=db_path)) == 1


def test_sidecar_recreated_after_delete(db_path):
    vd.scan([_t(1, "Strobe")], db_path=db_path)
    for suffix in ("", "-wal", "-shm"):
        Path(f"{db_path}{suffix}").unlink(missing_ok=True)
    assert vd.get_variants("1", db_path=db_path) == []  # schema rebuilt, no crash


# ── incremental rescan (at-import hook / track_ids scan) ─────────────────────


def test_rescan_tracks_adds_an_import_to_its_cluster(db_path):
    library = [_t(1, "Strobe"), _t(2, "Ghosts", "Other")]
    vd.scan(library, db_path=db_path)
    library.append(_t(3, "Strobe (Extended Mix)"))
    result = vd.rescan_tracks(["3"], library, db_path=db_path)
    assert result["cluster_size"] == 2
    assert vd.get_variants("3", db_path=db_path)[0]["parent_track_id"] == "1"
    assert vd.get_cluster("strobe", db_path=db_path)["canonical_track_id"] == "1"


def test_rescan_tracks_moves_a_retitled_track(db_path):
    library = [_t(1, "Strobe"), _t(2, "Strobe (Club Mix)"), _t(3, "Ghosts")]
    vd.scan(library, db_path=db_path)
    library[1] = _t(2, "Ghosts (Club Mix)")
    vd.rescan_tracks(["2"], library, db_path=db_path)
    assert vd.get_cluster("strobe", db_path=db_path)["canonical_track_id"] is None
    assert vd.get_cluster("ghosts", db_path=db_path)["canonical_track_id"] == "3"


def test_rescan_tracks_drops_a_removed_track(db_path):
    library = [_t(1, "Strobe"), _t(2, "Strobe (Club Mix)")]
    vd.scan(library, db_path=db_path)
    vd.rescan_tracks(["2"], library[:1], db_path=db_path)
    assert vd.get_variants("2", db_path=db_path) == []
    assert vd.get_cluster("strobe", db_path=db_path)["canonical_track_id"] is None


def test_rescan_matches_a_full_scan(db_path, tmp_path):
    library = _as_library(_corpus("synthetic_corpus.json"))
    vd.scan(library[:-6], db_path=db_path)
    for t in library[-6:]:
        vd.rescan_tracks([t["ID"]], library, db_path=db_path)
    full = tmp_path / "full.db"
    vd.scan(library, db_path=full)

    def rows(path: Path) -> set[tuple[Any, ...]]:
        with sqlite3.connect(path) as c:
            return set(
                c.execute(
                    "SELECT track_id, variant_label, normalised_root, parent_track_id, confidence "
                    "FROM track_variants"
                ).fetchall()
            )

    assert rows(db_path) == rows(full)


# ── pins (POST /api/variants/{id}/pin-canonical) ─────────────────────────────


def test_pin_canonical_switches_and_survives_a_full_rescan(db_path):
    library = [_t(1, "Strobe"), _t(2, "Strobe (Extended Mix)"), _t(3, "Strobe (Club Mix)")]
    vd.scan(library, db_path=db_path)
    out = vd.pin_canonical("2", library, db_path=db_path)
    assert out["canonical_track_id"] == "2"
    vd.scan(library, db_path=db_path)
    cluster = vd.get_cluster("strobe", db_path=db_path)
    assert cluster["canonical_track_id"] == "2"
    assert [m["pinned"] for m in cluster["members"]] == [True, False, False]


def test_one_pin_per_cluster(db_path):
    library = [_t(1, "Strobe"), _t(2, "Strobe (Extended Mix)"), _t(3, "Strobe (Club Mix)")]
    vd.scan(library, db_path=db_path)
    vd.pin_canonical("2", library, db_path=db_path)
    vd.pin_canonical("3", library, db_path=db_path)
    assert vd.get_cluster("strobe", db_path=db_path)["canonical_track_id"] == "3"
    assert vd.stats(db_path=db_path)["sources_distribution"][vd.SOURCE_PIN] == 1


def test_unpin_restores_the_scored_pick(db_path):
    library = [_t(1, "Strobe"), _t(2, "Strobe (Extended Mix)")]
    vd.scan(library, db_path=db_path)
    vd.pin_canonical("2", library, db_path=db_path)
    out = vd.pin_canonical("2", library, is_canonical=False, db_path=db_path)
    assert out["canonical_track_id"] == "1"


def test_pin_unknown_track_raises(db_path):
    with pytest.raises(KeyError):
        vd.pin_canonical("99", [_t(1, "Strobe")], db_path=db_path)


# ── stats + jobs ──────────────────────────────────────────────────────────────


def test_stats_counts(db_path):
    vd.scan(
        [
            _t(1, "Strobe"),
            _t(2, "Strobe (Club Mix)"),
            _t(3, "Strobe (X Remix)", "Other"),
            _t(4, "Solo"),
        ],
        db_path=db_path,
    )
    s = vd.stats(db_path=db_path)
    assert s["total_classified"] == 4
    assert s["total_clusters"] == 1
    assert s["clustered_tracks"] == 3
    assert s["dedup_hit_rate"] == 0.75
    assert (s["auto_grouped_edges"], s["suggested_edges"]) == (1, 1)
    assert s["labels"]["original"] == 2
    assert s["last_scan_tracks"] == 4
    assert s["last_scan_at"]


def test_stats_on_a_fresh_sidecar(db_path):
    s = vd.stats(db_path=db_path)
    assert (s["total_classified"], s["total_clusters"], s["last_scan_at"]) == (0, 0, None)


def test_scan_job_runs_and_reports(db_path):
    job = vd.start_job(total=2)
    vd.run_scan_job(job, [_t(1, "Strobe"), _t(2, "Strobe (Club Mix)")], db_path=db_path)
    got = vd.get_job(job)
    assert got["status"] == "done"
    assert got["result"]["clusters"] == 1


def test_scan_job_records_a_failure(db_path, monkeypatch):
    def boom(*_a: Any, **_k: Any) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(vd, "scan", boom)
    job = vd.start_job(total=1)
    vd.run_scan_job(job, [_t(1, "Strobe")], db_path=db_path)
    assert vd.get_job(job)["status"] == "error"
    assert "disk I/O" in vd.get_job(job)["error"]


def test_job_registry_is_bounded():
    ids = [vd.start_job(total=0) for _ in range(vd._MAX_JOBS + 5)]
    assert vd.get_job(ids[0]) is None
    assert vd.get_job(ids[-1]) is not None


# ── at-import hook (T-5, T-VD-17) ─────────────────────────────────────────────


class _Library:
    def __init__(self, tracks: list[dict[str, Any]]) -> None:
        self.tracks = tracks

    def get_all_tracks(self) -> list[dict[str, Any]]:
        return list(self.tracks)


def test_import_hook_links_the_new_track(db_path):
    lib = _Library([_t(1, "Strobe"), _t(2, "Strobe (Extended Mix)")])
    fut = vd.schedule_import_hook("2", lib, db_path=db_path)
    assert fut is not None
    assert fut.result(timeout=10)["cluster_size"] == 2
    assert vd.get_variants("2", db_path=db_path)[0]["parent_track_id"] == "1"


def test_import_hook_uses_the_track_when_the_snapshot_lacks_it(db_path):
    lib = _Library([_t(1, "Strobe")])
    fut = vd.schedule_import_hook("5", lib, track=_t(None, "Strobe (Club Mix)"), db_path=db_path)
    assert fut.result(timeout=10)["cluster_size"] == 2


def test_import_hook_never_blocks_or_raises(db_path, monkeypatch, caplog):
    """T-VD-17: the import returns at once even when classification throws."""
    release = threading.Event()

    def slow_then_boom(*_a: Any, **_k: Any) -> None:
        release.wait(5)
        raise ValueError("classifier exploded")

    monkeypatch.setattr(vd, "rescan_tracks", slow_then_boom)
    t0 = time.perf_counter()
    fut = vd.schedule_import_hook("1", _Library([_t(1, "Strobe")]), db_path=db_path)
    assert time.perf_counter() - t0 < 0.1
    release.set()
    assert fut.result(timeout=10) is None
    assert "variant.error.classify" in caplog.text


def test_import_hook_survives_a_library_without_tracks_api(db_path):
    fut = vd.schedule_import_hook("1", object(), db_path=db_path)  # type: ignore[arg-type]
    assert fut.result(timeout=10) is None


# ── invariants: lock, no master.db, sidecar location, speed ──────────────────


def test_lock_reentrancy(db_path):
    """T-VD-05: the sidecar RLock allows a nested write from the same thread."""
    row = {
        "track_id": 1,
        "variant_label": "original",
        "normalised_root": "x",
        "remixer": None,
        "parent_track_id": None,
        "confidence": 0.0,
        "source": vd.SOURCE_TITLE,
        "computed_at": "t",
    }
    with vd._variants_db_write_lock:
        vd.upsert_variant(row, db_path=db_path)
        vd.scan([_t(1, "Strobe")], db_path=db_path)


def test_module_never_touches_master_db(db_path, monkeypatch):
    """T-VD-06: no master.db lock, no rbox/pyrekordbox/app.database import."""
    tree = ast.parse(Path(vd.__file__).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
            imported.update(f"{node.module}.{a.name}" for a in node.names)
    assert not {m for m in imported if "rbox" in m or "rekordbox" in m or m.endswith("database")}

    from app import database

    class _Tripwire:
        def __enter__(self) -> None:
            raise AssertionError("master.db write lock taken by the variant detector")

        def __exit__(self, *exc: object) -> None:
            return None

        def acquire(self, *a: Any, **k: Any) -> bool:
            raise AssertionError("master.db write lock taken by the variant detector")

    monkeypatch.setattr(database, "_db_write_lock", _Tripwire())
    lib = [_t(1, "Strobe"), _t(2, "Strobe (Club Mix)")]
    vd.scan(lib, db_path=db_path)
    vd.rescan_tracks(["2"], lib, db_path=db_path)
    vd.pin_canonical("2", lib, db_path=db_path)


def test_sidecar_defaults_to_music_dir(tmp_path, monkeypatch):
    """T-VD-07: without an explicit path the sidecar is MUSIC_DIR/variants.db."""
    from app import config

    monkeypatch.setattr(config, "MUSIC_DIR", tmp_path / "music")
    monkeypatch.setattr(vd, "_DB_PATH", None)
    assert vd._db_path() == tmp_path / "music" / "variants.db"
    vd.scan([_t(1, "Strobe")])
    assert (tmp_path / "music" / "variants.db").exists()


def test_scan_30k_wall_time(db_path):
    """T-VD-09: a cold 30k-track title scan stays under 5 s on one thread."""
    words = ["night", "drive", "echo", "pulse", "solar", "glass", "river", "storm", "neon", "dust"]
    suffixes = ["", " (Extended Mix)", " (Radio Mix)", " (Kiro Remix)", " (Dub)", " - Original Mix"]
    tracks = [
        _t(i, f"{words[i % 10]} {words[(i // 10) % 10]} {i // 600}{suffixes[i % 6]}", f"A{i % 900}")
        for i in range(30_000)
    ]
    t0 = time.perf_counter()
    summary = vd.scan(tracks, db_path=db_path)
    assert time.perf_counter() - t0 < 5.0
    assert summary["classified"] == 30_000
