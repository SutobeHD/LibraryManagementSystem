"""external_track_match unit tests (external-track-match-unified-module T-1, T-3..T-10).

Covers the standalone module: pure title functions, version-tag parser (per the
remix-detector regex catalogue), fuzzy matcher (brute force + ``LocalTrackIndex``) and
its SoundCloud-sync baseline, fingerprint PATH-detect shell, adapter registry, and the
no-DB-writer-imports invariant.

The labelled-corpus recall gate (T8) reads ``fixtures/external_track_match/
titles_corpus.json`` (T-1 scaffold). Its rows are owner labelling (T-2): every row's
shape is checked now, the recall gate skips until the corpus holds ``min_rows`` rows.
"""

from __future__ import annotations

import ast
import json
import random
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from app import external_track_match as etm

_FIXTURES = Path(__file__).parent / "fixtures" / "external_track_match"


@pytest.fixture(autouse=True)
def _reset_registry():
    """Module-global ADAPTER_REGISTRY must not leak across tests."""
    saved = dict(etm.ADAPTER_REGISTRY)
    etm.ADAPTER_REGISTRY.clear()
    yield
    etm.ADAPTER_REGISTRY.clear()
    etm.ADAPTER_REGISTRY.update(saved)


# ── normalize_title ──────────────────────────────────────────────────────────


def test_normalize_title_lowercases_and_strips_punct():
    assert etm.normalize_title("Strobe!") == "strobe"


def test_normalize_title_handles_accents():
    assert etm.normalize_title("Pacífico") == "pacifico"


def test_normalize_title_nfd_fold_off_keeps_accent():
    # nfd_fold=False mirrors the old stdlib-only matcher (accent survives as \w).
    assert etm.normalize_title("Pacífico", nfd_fold=False) == "pacífico"


# ── extract_title_stem ──────────────────────────────────────────────────────


def test_extract_title_stem_strips_paren_suffix():
    assert etm.extract_title_stem("Strobe (Radio Edit)") == "strobe"


def test_extract_title_stem_strips_bracket_suffix():
    assert etm.extract_title_stem("Strobe [Extended Mix]") == "strobe"


def test_extract_title_stem_strips_trailing_dash_variant():
    assert etm.extract_title_stem("Strobe - Extended Mix") == "strobe"


def test_extract_title_stem_drops_feat_by_default():
    assert etm.extract_title_stem("Song feat. X") == "song"
    assert etm.extract_title_stem("Song feat. X", drop_features=False) == "song feat. x"


def test_extract_title_stem_round_trip_shapes_collapse():
    root = "strobe"
    assert (
        etm.extract_title_stem("Strobe (Radio Edit)")
        == etm.extract_title_stem("Strobe - Extended Mix")
        == etm.extract_title_stem("Strobe (Deadmau5 Club Mix)")
        == root
    )


# ── parse_version_tag ────────────────────────────────────────────────────────


def test_parse_version_tag_returns_none_on_no_suffix():
    assert etm.parse_version_tag("Strobe") is None


def test_parse_version_tag_pure_variant():
    tag = etm.parse_version_tag("Strobe (Extended Mix)")
    assert tag is not None
    assert tag.label == "extended"
    assert tag.remixer is None
    assert tag.modifiers == ("Extended",)


def test_parse_version_tag_captures_remixer():
    tag = etm.parse_version_tag("Strobe (Deadmau5 Remix)")
    assert tag.label == "remix"
    assert tag.remixer == "Deadmau5"


def test_parse_version_tag_bootleg_synonyms_map_to_bootleg():
    for kind in ("Bootleg", "Flip", "Refix", "Rework"):
        tag = etm.parse_version_tag(f"Track (SomeDJ {kind})")
        assert tag.label == "bootleg", kind
        assert tag.remixer == "SomeDJ"


def test_parse_version_tag_captures_year_modifier():
    tag = etm.parse_version_tag("Strobe (2024 Edit)")
    assert tag.label == "edit"
    assert tag.modifiers == ("2024",)


def test_parse_version_tag_compound_extended_remix():
    tag = etm.parse_version_tag("Strobe (Deadmau5 Extended Remix)")
    assert tag.label == "remix"
    assert tag.remixer == "Deadmau5"
    assert "Extended" in tag.modifiers


def test_parse_version_tag_trailing_dash():
    tag = etm.parse_version_tag("Strobe - Club Mix")
    assert tag.label == "club"


def test_parse_version_tag_all_labels_canonical():
    samples = [
        "A (Extended Mix)",
        "A (Radio Edit)",
        "A (Club Mix)",
        "A (Dub)",
        "A (Instrumental)",
        "A (Acapella)",
        "A (VIP)",
        "A (X Remix)",
        "A (X Bootleg)",
        "A (2020 Edit)",
        "A (X Mashup)",
        "A (Original Mix)",
    ]
    for s in samples:
        tag = etm.parse_version_tag(s)
        assert tag is not None and tag.label in etm.VERSION_LABELS, s


# ── fuzzy_match_with_score (verbatim port) ───────────────────────────────────


def test_fuzzy_match_exact_normalised_title_short_circuits():
    cands = {"t1": {"Title": "Strobe", "Artist": "Deadmau5"}}
    tid, score = etm.fuzzy_match_with_score("strobe!", "deadmau5", cands)
    assert tid == "t1"
    assert score == 1.0


def test_fuzzy_match_below_threshold_returns_none():
    cands = {"t1": {"Title": "Totally Different", "Artist": "Other"}}
    tid, score = etm.fuzzy_match_with_score("Strobe", "Deadmau5", cands)
    assert tid is None
    assert score == 0.0


def test_fuzzy_match_picks_best_above_threshold():
    cands = {
        "t1": {"Title": "Strobe (Radio Edit)", "Artist": "Deadmau5"},
        "t2": {"Title": "Ghosts n Stuff", "Artist": "Deadmau5"},
    }
    tid, score = etm.fuzzy_match_with_score("Strobe Radio Edit", "Deadmau5", cands)
    assert tid == "t1"
    assert 0.65 <= score <= 1.0


def test_fuzzy_match_duration_vetoes_exact_title_of_other_length():
    cands = {
        "long": {"Title": "Hollow", "Artist": "A", "TotalTime": 352},
        "right": {"Title": "Hollow", "Artist": "B", "TotalTime": 268},
    }
    assert etm.fuzzy_match_with_score("Hollow", "x", cands) == ("long", 1.0)
    assert etm.fuzzy_match_with_score("Hollow", "x", cands, duration_s=268.6) == ("right", 1.0)
    assert etm.fuzzy_match_with_score("Hollow", "x", cands, duration_s=600) == (None, 0.0)


def test_fuzzy_match_unknown_length_never_vetoes():
    cands = {"t": {"Title": "Hollow", "Artist": "A", "TotalTime": 0}}
    assert etm.fuzzy_match_with_score("Hollow", "x", cands, duration_s=999) == ("t", 1.0)
    timed = {"t": {"Title": "Hollow", "Artist": "A", "TotalTime": 352}}
    for unknown in (None, 0):
        assert etm.fuzzy_match_with_score("Hollow", "x", timed, duration_s=unknown) == ("t", 1.0)


def _sc_baseline() -> dict:
    return json.loads((_FIXTURES / "sc_baseline.json").read_text(encoding="utf-8"))


def test_fuzzy_match_with_score_equivalence_to_sc_baseline():
    """T13: 50 queries recorded from the SC sync engine BEFORE T-10 moved its matcher here.

    The module brute force, ``LocalTrackIndex`` and the engine (now a delegate) must all
    still give the recorded ``(local_id, score)`` pair — veto, ties and Unicode included.
    """
    from app.soundcloud_api import SoundCloudSyncEngine

    doc = _sc_baseline()
    library = doc["library"]
    assert len(doc["queries"]) == 50
    index = etm.LocalTrackIndex(library)
    engine = SoundCloudSyncEngine(MagicMock())
    for q in doc["queries"]:
        want = tuple(q["expected"])
        ms = q["duration_ms"]
        seconds = ms / 1000 if ms is not None else None
        title, artist = q["title"], q["artist"]
        assert etm.fuzzy_match_with_score(title, artist, library, duration_s=seconds) == want, q
        assert index.best_match(title, artist, seconds) == want, q
        assert engine._fuzzy_match_with_score(title, artist, library, ms) == want, q


def test_local_track_index_equals_brute_force_with_lengths():
    """Small vocabulary: many same-title tracks, equal ratios and veto hits at once."""
    rng = random.Random(7)
    words = ("deep", "water", "hollow", "night", "drive", "acid", "rain", "echo", "ritual")

    def phrase() -> str:
        return " ".join(rng.choice(words) for _ in range(rng.randint(1, 3)))

    library = {
        str(i): {
            "Title": phrase(),
            "Artist": rng.choice(("ana", "bo", "cy", "")),
            "TotalTime": rng.choice((0, 180, 185, 300, 305, 420)),
        }
        for i in range(300)
    }
    index = etm.LocalTrackIndex(library)
    for _ in range(300):
        title, artist = phrase(), rng.choice(("ana", "bo", "cy", "zed"))
        seconds = rng.choice((None, 0, 182.0, 300.0, 311.0, 500.0))
        assert index.best_match(title, artist, seconds) == etm.fuzzy_match_with_score(
            title, artist, library, duration_s=seconds
        ), (title, artist, seconds)


def test_soundcloud_engine_uses_the_module_index():
    """T-10: the SC engine keeps no matcher of its own."""
    from app import soundcloud_api

    assert soundcloud_api._LocalTrackIndex is etm.LocalTrackIndex
    engine = soundcloud_api.SoundCloudSyncEngine(MagicMock())
    assert engine._normalize_title("Café, Olé!") == etm.normalize_title(
        "Café, Olé!", nfd_fold=False
    )


# ── labelled titles corpus (T-1 scaffold; rows = T-2 owner labelling) ────────


def _corpus() -> dict:
    return json.loads((_FIXTURES / "titles_corpus.json").read_text(encoding="utf-8"))


def _check_row(row: dict, labels: set[str]) -> None:
    assert isinstance(row.get("title"), str) and row["title"].strip(), row
    assert row.get("expected_label") is None or row["expected_label"] in labels, row
    assert row.get("expected_remixer") is None or isinstance(row["expected_remixer"], str), row
    mods = row.get("expected_modifiers")
    assert isinstance(mods, list) and all(isinstance(m, str) for m in mods), row
    assert isinstance(row.get("source"), str), row


def test_titles_corpus_header_matches_module():
    schema = _corpus()["schema"]
    assert schema["version"] == 1
    assert set(schema["labels"]) == etm.VERSION_LABELS
    assert set(schema["fields"]) >= {
        "title",
        "expected_label",
        "expected_remixer",
        "expected_modifiers",
        "source",
    }
    assert schema["min_rows"] >= 200
    _check_row(schema["example_row"], set(schema["labels"]))


def test_titles_corpus_rows_are_well_formed():
    doc = _corpus()
    labels = set(doc["schema"]["labels"])
    titles = [row["title"] for row in doc["rows"]]
    assert len(titles) == len(set(titles)), "duplicate titles in the corpus"
    for row in doc["rows"]:
        _check_row(row, labels)


def test_parse_version_tag_label_recall():
    """T8: label recall >= recall_target over the labelled corpus (Goals metric)."""
    doc = _corpus()
    schema, rows = doc["schema"], doc["rows"]
    if len(rows) < schema["min_rows"]:
        pytest.skip(f"T-2 pending: {len(rows)}/{schema['min_rows']} labelled titles")
    per_label: dict[str, int] = {}
    tagged = hits = 0
    for row in rows:
        want = row["expected_label"]
        if want is None:
            continue
        per_label[want] = per_label.get(want, 0) + 1
        tagged += 1
        tag = etm.parse_version_tag(row["title"])
        hits += tag is not None and tag.label == want
    thin = {lab: n for lab, n in per_label.items() if n < schema["min_rows_per_label"]}
    assert not thin, f"labels below min_rows_per_label: {thin}"
    assert hits / tagged >= schema["recall_target"], f"recall {hits}/{tagged}"


# ── adapter registry ─────────────────────────────────────────────────────────


class _StubPlugin:
    name = "stub"

    async def search(self, title, artist, duration_s=None, *, max_results=20):
        return []

    def parse_version(self, raw):
        return None

    def quota_remaining(self):
        return None


def test_register_get_list_adapter():
    p = _StubPlugin()
    etm.register_adapter("stub", p)
    assert etm.get_adapter("stub") is p
    assert "stub" in etm.list_adapters()


def test_register_adapter_idempotent_replace():
    a, b = _StubPlugin(), _StubPlugin()
    etm.register_adapter("stub", a)
    etm.register_adapter("stub", b)
    assert etm.get_adapter("stub") is b
    assert etm.list_adapters().count("stub") == 1


def test_get_adapter_unknown_raises():
    with pytest.raises(etm.AdapterNotRegistered):
        etm.get_adapter("nope")


def test_stub_plugin_satisfies_protocol():
    assert isinstance(_StubPlugin(), etm.SourcePlugin)


# ── fingerprint ──────────────────────────────────────────────────────────────


def test_fingerprint_unavailable_when_binary_missing(monkeypatch):
    etm.is_fingerprinting_available.cache_clear()
    monkeypatch.setattr(etm.shutil, "which", lambda _name: None)
    result = etm.fingerprint("/music/x.mp3", allowed_roots=[Path("/music")])
    assert isinstance(result, etm.BinaryMissing)
    etm.is_fingerprinting_available.cache_clear()


def test_fingerprint_rejects_path_outside_roots(monkeypatch):
    etm.is_fingerprinting_available.cache_clear()
    monkeypatch.setattr(etm.shutil, "which", lambda _name: "/usr/bin/fpcalc")
    result = etm.fingerprint("/etc/passwd", allowed_roots=[Path("/music")])
    assert isinstance(result, etm.DecodeError)
    etm.is_fingerprinting_available.cache_clear()


# ── no-DB-writer-imports invariant (T-9) ─────────────────────────────────────


def test_module_has_no_db_writer_imports():
    src = Path(etm.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    forbidden = {"rbox", "pyrekordbox", "app.database", "app.live_database"}
    assert not (imported & forbidden), f"forbidden imports: {imported & forbidden}"
