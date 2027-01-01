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
from difflib import SequenceMatcher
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


@pytest.mark.parametrize(
    ("title", "label"),
    [
        ("Strobe (Mira Club Mix)", "club"),
        ("Strobe (Mira Dub Mix)", "dub"),
        ("Strobe (Mira Instrumental Mix)", "instrumental"),
        ("Strobe (Mira Extended Mix)", "extended"),
        ("Strobe (Mira Club Remix)", "remix"),
    ],
)
def test_parse_version_tag_named_mix_keeps_its_own_label(title, label):
    tag = etm.parse_version_tag(title)
    assert tag is not None
    assert (tag.label, tag.remixer) == (label, "Mira")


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


# ── title core: decorated uploads ────────────────────────────────────────────


def _match(title, artist, library, seconds):
    """Both matchers' common answer."""
    want = etm.fuzzy_match_with_score(title, artist, library, duration_s=seconds)
    assert etm.LocalTrackIndex(library).best_match(title, artist, seconds) == want
    return want


def _local(title="Glass Harbour", artist="Mira Voss", seconds=300):
    return {"Title": title, "Artist": artist, "TotalTime": seconds}


@pytest.mark.parametrize(
    "title",
    [
        "Mira Voss - Glass Harbour [ABC001]",
        "Mira Voss - Glass Harbour [ABC 001] [FREE DL]",
        "Mira Voss – Glass Harbour (Free Download)",  # noqa: RUF001 - real title separator
        "Premiere: Mira Voss - Glass Harbour [XYZ-012]",
        "Mira Voss - Glass Harbour (Original Mix) (Out Now)",
        "Mira Voss - Glass Harbour - ABC001",
        "Glass Harbour (feat. Someone Else) [ABC001]",
    ],
)
def test_decorated_upload_hits_the_plain_local_track(title):
    library = {"x": _local("Other Thing", "Nobody"), "t": _local()}
    assert _match(title, "Some Label Channel", library, 301.2) == ("t", etm.CORE_MATCH_SCORE)


def test_decorated_local_title_hits_too():
    library = {"t": _local("Glass Harbour [FREE DL]", "Some Label Channel")}
    assert _match("Mira Voss - Glass Harbour", "Mira Voss", library, 300)[0] == "t"


@pytest.mark.parametrize(
    ("title", "local_title"),
    [
        ("Mira Voss - Glass Harbour (Kern Remix) [ABC001]", "Glass Harbour"),
        ("Mira Voss - Glass Harbour [ABC001]", "Glass Harbour (Kern Remix)"),
        ("Mira Voss - Glass Harbour (Kern Remix) [ABC001]", "Glass Harbour (Holt Remix)"),
        ("Mira Voss - Glass Harbour (VIP) [ABC001]", "Glass Harbour"),
        ("Mira Voss - Glass Harbour (Extended Mix) [ABC001]", "Glass Harbour"),
        ("Mira Voss - Glass Harbour (Live) [ABC001]", "Glass Harbour"),
        ("Mira Voss - Glass Harbour - Kern Edit [ABC001]", "Glass Harbour"),
        # The version word shares its group with promo wording or a guest, or looks like a code.
        ("Mira Voss - Glass Harbour (VIP Free Download)", "Glass Harbour"),
        ("Mira Voss - Glass Harbour [Remix Free DL]", "Glass Harbour"),
        ("Mira Voss - Glass Harbour (Extended Free DL)", "Glass Harbour"),
        ("Mira Voss - Glass Harbour (Edit Free DL)", "Glass Harbour"),
        ("Mira Voss - Glass Harbour (Bootleg Free DL)", "Glass Harbour"),
        ("Mira Voss - Glass Harbour (Slowed Free DL)", "Glass Harbour"),
        ("Mira Voss - Glass Harbour (Live Premiere)", "Glass Harbour"),
        ("Mira Voss - Glass Harbour (VIP2)", "Glass Harbour"),
        ("Mira Voss - Glass Harbour (Dub2)", "Glass Harbour"),
        ("Mira Voss - Glass Harbour (Rework2)", "Glass Harbour"),
        ("Mira Voss - Glass Harbour (Live01)", "Glass Harbour"),
        ("Mira Voss - Glass Harbour - VIP2", "Glass Harbour"),
        ("Mira Voss - Glass Harbour (feat. Bob, Kern Remix)", "Glass Harbour"),
        ("Glass Harbour - Live at Berghain", "Slow Rain - Live at Berghain"),
        ("Glass Harbour - Remastered in 2011", "Slow Rain - Remastered in 2011"),
    ],
)
def test_other_version_never_shares_the_core(title, local_title):
    assert etm.title_core(title).key != etm.title_core(local_title).key
    library = {"t": _local(local_title)}
    assert _match(title, "Some Label Channel", library, 300) == (None, 0.0)


@pytest.mark.parametrize(
    ("local_s", "query_s", "hit"),
    [(300, 302.0, True), (300, 304.0, False), (300, None, False), (300, 0, False), (0, 300, False)],
)
def test_core_needs_both_lengths_and_a_small_gap(local_s, query_s, hit):
    library = {"t": _local(seconds=local_s)}
    title = "Premiere: Mira Voss - Glass Harbour [ABC001]"
    assert _match(title, "Some Label Channel", library, query_s)[0] == ("t" if hit else None)


@pytest.mark.parametrize("name", ["Intro", "Untitled", "ID", "Track 2", "Ooh"])
def test_generic_core_needs_the_agreeing_artist(name):
    title = f"Mira Voss - {name} [ABC001]"
    assert etm.title_core(title).generic
    foreign = {"t": _local(name, "Somebody Different")}
    assert _match(title, "Some Label Channel", foreign, 300) == (None, 0.0)
    own = {"x": foreign["t"], "t": _local(name)}
    assert _match(title, "Some Label Channel", own, 300)[0] == "t"


def test_two_core_candidates():
    title = "Premiere: Mira Voss - Glass Harbour [ABC001]"
    foreign = {"a": _local(artist="Kern"), "b": _local(artist="Holt")}
    assert _match(title, "Some Label Channel", foreign, 300) == (None, 0.0)
    assert _match(title, "Some Label Channel", {**foreign, "t": _local()}, 302)[0] == "t"
    by_code = {**foreign, "t": _local(artist="Premiere, ABC001")}
    assert _match("Glass Harbour [ABC001]", "Some Label Channel", by_code, 302)[0] == "t"
    copies = {"far": _local(seconds=302), "near": _local(seconds=300)}
    assert _match(title, "Some Label Channel", copies, 300)[0] == "near"


def test_same_uploader_with_another_short_title_is_a_miss():
    library = {"t": _local("Razor", "Klangwerk Nord")}
    combined = SequenceMatcher(None, "klangwerk nord - plasma", "klangwerk nord - razor").ratio()
    assert combined >= etm.FUZZY_MATCH_THRESHOLD
    for seconds in (None, 300):
        assert _match("Plasma", "Klangwerk Nord", library, seconds) == (None, 0.0)
    # A very short name behind "Artist - " is still the same name.
    tiny = {"t": _local("Pt 1", "Klangwerk Nord")}
    assert _match("Klangwerk Nord - Pt 1", "Klangwerk Nord", tiny, None)[0] == "t"
    # The same rule keeps a misspelt title.
    assert _match("Razzor", "Klangwerk Nord", library, 300)[0] == "t"


@pytest.mark.parametrize(
    "suffix",
    [
        " (Original Mix)",
        " - Original Mix",
        " [FREE DL]",
        " (Kern Remix)",
        " - Extended Mix",
        " VIP",
    ],
)
def test_shared_suffix_does_not_make_two_titles_alike(suffix):
    query, local = f"Plasma{suffix}", f"Razor{suffix}"
    combined = [f"klangwerk nord - {title.lower()}" for title in (query, local)]
    assert SequenceMatcher(None, *combined).ratio() >= etm.FUZZY_MATCH_THRESHOLD
    library = {"t": _local(local, "Klangwerk Nord")}
    for seconds in (None, 300):
        assert _match(query, "Klangwerk Nord", library, seconds) == (None, 0.0)
    # The same name with a slip in it still matches.
    assert _match(f"Razzor{suffix}", "Klangwerk Nord", library, 300)[0] == "t"


def test_slip_in_the_version_word_still_matches():
    library = {"t": _local("Razor (Original Mix)", "Klangwerk Nord")}
    assert _match("Razor (Original Mxi)", "Klangwerk Nord", library, 300)[0] == "t"
    library = {"t": _local("Razor (Kern Remix)", "Klangwerk Nord")}
    assert _match("Razor (Kern Remx)", "Klangwerk Nord", library, 300)[0] == "t"


@pytest.mark.parametrize(
    ("title", "same_as"),
    [
        ("Glass Harbour (VIP Free Download)", "Glass Harbour (VIP)"),
        ("Glass Harbour (feat. Bob, Kern Remix)", "Glass Harbour (Kern Remix)"),
        ("Glass Harbour (Original Mix Free DL)", "Glass Harbour"),
        ("Glass Harbour [Label Free Download]", "Glass Harbour"),
        ("Mira Voss - Live Forever", "Live Forever"),
    ],
)
def test_title_core_drops_only_the_decoration(title, same_as):
    assert etm.title_core(title).key == etm.title_core(same_as).key


def test_title_core_keeps_a_name_that_looks_like_a_code():
    assert etm.title_core("Mira Voss - Harbour99").key == "harbour99"
    assert etm.title_core("Harbour99").key == "harbour99"
    assert etm.title_core("[FREE DL]").key == ""
    parts = {etm.title_core(f"Mira Voss - Glass Harbour Part {n} [ABC001]").key for n in (1, 2)}
    assert parts == {"glassharbourpart1", "glassharbourpart2"}


@pytest.mark.parametrize("tail", ["Part 2", "Part II", "Pt.2", "Vol. 2", "Kern Remix Part 2"])
def test_dash_part_that_only_counts_keeps_the_name_in_front(tail):
    assert etm.title_core(f"Glass Harbour - {tail}").key.startswith("glassharbour")


def test_index_equals_brute_force_on_decorated_titles():
    rng = random.Random(11)
    names = ("Glass Harbour", "Intro", "Night", "Slow Rain", "Harbour99", "Razor", "Plasma")
    artists = ("Mira Voss", "Kern", "Holt & Kern", "Label", "", "Kern, ABC001")
    tails = (
        "",
        "",
        " (Kern Remix)",
        " (Original Mix)",
        " [ABC001]",
        " [FREE DL]",
        " (VIP)",
        " - Live",
    )

    def title() -> str:
        lead = rng.choice(("", "", "Mira Voss - ", "Premiere: Kern - ", "Label Premiere | "))
        return lead + rng.choice(names) + rng.choice(tails) + rng.choice(tails)

    library = {
        str(i): _local(title(), rng.choice(artists), rng.choice((0, 200, 202, 204, 300)))
        for i in range(120)
    }
    index = etm.LocalTrackIndex(library)
    core_hits = 0
    for _ in range(1000):
        query = (title(), rng.choice(artists))
        seconds = rng.choice((None, 201.0, 203.5, 299.0, 306.0))
        got = index.best_match(*query, seconds)
        assert got == etm.fuzzy_match_with_score(*query, library, duration_s=seconds), query
        core_hits += got[1] == etm.CORE_MATCH_SCORE
    assert core_hits > 10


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
