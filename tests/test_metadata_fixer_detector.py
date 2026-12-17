"""M0 detector tests — read-only malformation detection.

Covers the exact signatures from the plan
(docs/research/implement/accepted_metadata-name-fixer.md, Recommendation M0)
plus a synthetic per-rule precision/recall corpus for the high-precision
subset {1, 4, 5, 6, 7, 8}.
"""

from __future__ import annotations

import unicodedata

import pytest

from app.metadata_fixer import detector
from app.metadata_fixer.detector import ACTIVE_RULE_IDS, Match, scan


def _matches_for(track: dict[str, str], rule_id: int) -> list[Match]:
    return [m for _t, m in scan([track]) if m.rule_id == rule_id]


# --------------------------------------------------------------------------- #
# Per-class unit behaviour
# --------------------------------------------------------------------------- #
def test_class1_artist_in_parens_precision_recall() -> None:
    # positives: empty artist + "Title (Artist)"
    positives = [{"artist": "", "title": f"Track{i} (Artist{i})"} for i in range(100)]
    # negatives: paren is a mix/version descriptor, or artist already set
    negatives = [{"artist": "", "title": f"Track{i} (Original Mix)"} for i in range(50)]
    negatives += [{"artist": "Somebody", "title": f"Track{i} (Whoever)"} for i in range(50)]

    tp = sum(1 for t in positives if _matches_for(t, 1))
    fp = sum(1 for t in negatives if _matches_for(t, 1))
    recall = tp / len(positives)
    precision = tp / (tp + fp) if (tp + fp) else 1.0
    assert recall >= 0.95
    assert precision >= 0.98

    # exact rewrite
    (m,) = _matches_for({"artist": "", "title": "Strobe (Deadmau5)"}, 1)
    assert m.suggested == {"artist": "Deadmau5", "title": "Strobe"}


def test_class4_track_num_prefix_strips_only_leading() -> None:
    (m,) = _matches_for({"artist": "X", "title": "01 - Intro"}, 4)
    assert m.suggested["title"] == "Intro"
    # no leading number -> no match
    assert _matches_for({"artist": "X", "title": "Track 01"}, 4) == []
    # Adversarial negative: real release name must survive (not zero-padded)
    assert _matches_for({"artist": "X", "title": "19 - Naughty Forty"}, 4) == []


def test_class5_html_entities_unescape_idempotent() -> None:
    track = {"artist": "X", "title": "Rock &amp; Roll"}
    (m,) = _matches_for(track, 5)
    once = m.suggested["title"]
    assert once == "Rock & Roll"
    # second pass over already-fixed value yields no match (idempotent)
    assert _matches_for({"artist": "X", "title": once}, 5) == []


def test_class6_smart_quotes_to_ascii_then_nfc() -> None:
    track = {"artist": "X", "title": "Don’t Stop"}  # noqa: RUF001 — smart quote is the fixture
    (m,) = _matches_for(track, 6)
    assert m.suggested["title"] == "Don't Stop"
    assert m.suggested["title"] == unicodedata.normalize("NFC", m.suggested["title"])


def test_class7_double_encoded_anchor_match_case_insensitive() -> None:
    track = {"artist": "daft punk", "title": "Daft Punk - One More Time (Daft Punk Remix)"}
    (m,) = _matches_for(track, 7)
    assert m.suggested["title"] == "One More Time (Daft Punk Remix)"
    # prefix that is not the artist must not strip
    assert _matches_for({"artist": "X", "title": "Y - Z"}, 7) == []


def test_class8_catalog_no_bracket_strip_collision_safe() -> None:
    (m,) = _matches_for({"artist": "X", "title": "Strobe [MAU5001]"}, 8)
    assert m.suggested["title"] == "Strobe"
    # mix-name bracket preserved
    assert _matches_for({"artist": "X", "title": "Strobe [Original Mix]"}, 8) == []


# --------------------------------------------------------------------------- #
# Corpus-level SLO + zero-write guarantee
# --------------------------------------------------------------------------- #
def _seeded_corpus() -> dict[int, dict[str, list[dict[str, str]]]]:
    """100 positives + 100 negatives per active class."""
    corpus: dict[int, dict[str, list[dict[str, str]]]] = {}
    corpus[1] = {
        "pos": [{"artist": "", "title": f"Song{i} (Artist{i})"} for i in range(100)],
        "neg": [{"artist": "A", "title": f"Song{i}"} for i in range(100)],
    }
    corpus[4] = {
        "pos": [{"artist": "A", "title": f"0{i % 9 + 1} - Song{i}"} for i in range(100)],
        "neg": [{"artist": "A", "title": f"Song{i}"} for i in range(100)],
    }
    corpus[5] = {
        "pos": [{"artist": "A", "title": f"Rock{i} &amp; Roll"} for i in range(100)],
        "neg": [{"artist": "A", "title": f"Rock{i} and Roll"} for i in range(100)],
    }
    corpus[6] = {
        "pos": [{"artist": "A", "title": f"Don’t{i}"} for i in range(100)],  # noqa: RUF001
        "neg": [{"artist": "A", "title": f"Dont{i}"} for i in range(100)],
    }
    corpus[7] = {
        "pos": [{"artist": f"Artist{i}", "title": f"Artist{i} - Song{i}"} for i in range(100)],
        "neg": [{"artist": f"Artist{i}", "title": f"Song{i}"} for i in range(100)],
    }
    corpus[8] = {
        "pos": [{"artist": "A", "title": f"Song{i} [AB{1000 + i}]"} for i in range(100)],
        "neg": [{"artist": "A", "title": f"Song{i} [Original Mix]"} for i in range(100)],
    }
    return corpus


def test_detector_full_500_corpus_per_rule_precision_recall() -> None:
    corpus = _seeded_corpus()
    assert set(corpus) == set(ACTIVE_RULE_IDS)
    for rule_id, sets in corpus.items():
        tp = sum(1 for t in sets["pos"] if _matches_for(t, rule_id))
        fp = sum(1 for t in sets["neg"] if _matches_for(t, rule_id))
        recall = tp / len(sets["pos"])
        precision = tp / (tp + fp) if (tp + fp) else 1.0
        assert recall >= 0.95, f"rule {rule_id} recall {recall:.3f}"
        assert precision >= 0.98, f"rule {rule_id} precision {precision:.3f}"


def test_detector_zero_writes_smoke() -> None:
    """scan() must never mutate the input track dicts."""
    tracks = [
        {"artist": "", "title": "Strobe (Deadmau5)"},
        {"artist": "X", "title": "01 - Intro"},
        {"artist": "X", "title": "Rock &amp; Roll"},
    ]
    snapshot = [dict(t) for t in tracks]
    scan(tracks)
    assert tracks == snapshot


def test_class2_feat_is_suggestion_only_not_active() -> None:
    # class 2 fires as a low-confidence suggestion, excluded from the active subset
    (m,) = _matches_for({"artist": "Avicii", "title": "Levels (feat. Ne-Yo)"}, 2)
    assert m.confidence < 0.8
    assert 2 not in ACTIVE_RULE_IDS
    # restricting scan to active rules drops class 2
    active_hits = [
        mm
        for _t, mm in scan(
            [{"artist": "Avicii", "title": "Levels (feat. Ne-Yo)"}], rule_ids=ACTIVE_RULE_IDS
        )
    ]
    assert all(mm.rule_id != 2 for mm in active_hits)


@pytest.mark.parametrize("bad", [{}, {"title": None}, {"artist": None, "title": None}])
def test_scan_tolerates_missing_or_none_fields(bad: dict) -> None:
    assert scan([bad]) == []


# --------------------------------------------------------------------------- #
# Real-library false positives (PC scan 2026-11-30/12-01, 5042-track library copy)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "title",
    [
        "Chroma vs. Sonica (Vreschen Mashup)",
        "Malugi Vs AJ Tracey, MITTÄ, Free DL - Notice Grove (MITTÄ Mashup)",
        "Song (Free Download)",
        "Song (Official Audio)",
        "Song (Extended)",
    ],
)
def test_class1_credit_parens_are_not_an_artist(title: str) -> None:
    # Both rule-1 hits on the real library were remix/mashup credits, not artists.
    assert _matches_for({"artist": "", "title": title}, 1) == []


@pytest.mark.parametrize(
    "inner",
    [
        "Lyrics",
        "Lyric Video",
        "Audio",
        "Music Video",
        "HQ",
        "HD",
        "Visualizer",
        "Visualiser",
        "Sped Up",
        "Slowed + Reverb",
        "Nightcore",
        "Acoustic",
        "Unplugged",
        "Explicit",
        "Clean",
        "Bonus Track",
        "Part 2",
        "Pt. 1",
        "Part II",
        "Reprise",
        "Interlude",
        "Prod. by Metro Boomin",
        "Deluxe",
        "feat. Ne-Yo",
        "ft. Ne-Yo",
    ],
)
def test_class1_upload_and_release_descriptors_are_not_an_artist(inner: str) -> None:
    # PR #129 review: with an empty artist each of these became the Artist.
    assert _matches_for({"artist": "", "title": f"Song ({inner})"}, 1) == []


def test_class1_is_offered_but_never_preselected() -> None:
    # No measured true positive on a real library yet: the user ticks each one.
    (m,) = _matches_for({"artist": "", "title": "Strobe (Deadmau5)"}, 1)
    assert m.preselect is False
    assert m.note == "artist_guess"
    assert 1 in ACTIVE_RULE_IDS  # still applicable once ticked


@pytest.mark.parametrize("title", ["Strobe (MAU5001)", "Song (ABC123)"])
def test_class1_leaves_a_catalogue_number_to_rule_8(title: str) -> None:
    # PR #129 review: rule 1 ran first in compose(), took "MAU5001" as the artist and
    # kept rule 8 from stripping it.
    track = {"artist": "", "title": title}
    assert _matches_for(track, 1) == []
    steps = detector.compose(track, [1, 8])
    assert [s.rule_id for s in steps] == [8]
    assert steps[-1].suggested == {"title": title.split(" (")[0]}


def test_class1_stem_carrying_artist_dash_title_is_left_alone() -> None:
    # "Artist - Title (X)": the artist already sits in the stem, the paren is a credit.
    assert _matches_for({"artist": "", "title": "Strobe - Live Edit (Deadmau5)"}, 1) == []
    (m,) = _matches_for({"artist": "", "title": "Strobe (Deadmau5)"}, 1)
    assert m.suggested == {"artist": "Deadmau5", "title": "Strobe"}


@pytest.mark.parametrize(
    ("artist", "title"),
    [
        # artist field holds a title fragment -> the "prefix" is not an artist
        ("BULLETS, VIP OPENING MIX", "BULLETS, VIP OPENING MIX - PRADA2000 X HiTMiLØW"),
        ("Kobosil, Kobosil 44 Rush Mix", "Kobosil, Kobosil 44 Rush Mix - Rosa Anschütz Rigid"),
        ("I Need Your Lovin Remix (Future.666)", "I Need Your Lovin Remix (Future.666) - HÖR"),
        # remainder is a bare remix credit -> stripping leaves a credit as the title
        ("LA ISLA BONITA, FREE DL", "LA ISLA BONITA, FREE DL - BRUNO WØLF EDIT"),
        ("Taxi Aus Berlin, FREE DL", "Taxi Aus Berlin, FREE DL - THRESHØLD Trance EDIT"),
    ],
)
def test_class7_title_fragment_artist_or_bare_credit_is_left_alone(artist: str, title: str) -> None:
    assert _matches_for({"artist": artist, "title": title}, 7) == []


def test_class7_real_double_encoded_titles_still_fire() -> None:
    cases = {
        ("Charlotte de Witte", "Charlotte de Witte - Memento Mori (Original Mix)"): (
            "Memento Mori (Original Mix)"
        ),
        ("mischluft", "Mischluft -  Entertain Me (Extended Mix)"): "Entertain Me (Extended Mix)",
        ("DAS BO, DJ HTTPS", "DAS BO, DJ HTTPS - TÜRLICH TÜRLICH (DJ HTTPS Remix)"): (
            "TÜRLICH TÜRLICH (DJ HTTPS Remix)"
        ),
    }
    for (artist, title), want in cases.items():
        (m,) = _matches_for({"artist": artist, "title": title}, 7)
        assert m.suggested == {"title": want}


def test_class6_nfc_only_change_is_offered_but_not_preselected() -> None:
    decomposed = unicodedata.normalize("NFD", "Industria Acéfala")
    (m,) = _matches_for({"artist": "Dextro", "title": decomposed}, 6)
    assert m.suggested == {"title": "Industria Acéfala"}
    assert m.preselect is False  # OQ9: CDJ check of NFC still pending
    assert m.note == "unicode_nfc_only"
    (quote,) = _matches_for({"artist": "X", "title": "We’ll Never Die"}, 6)  # noqa: RUF001
    assert quote.preselect is True
    assert quote.note == ""


def test_match_rewrites_is_false_for_the_flag_only_rule() -> None:
    (flag,) = _matches_for({"artist": "Avicii", "title": "Levels (feat. Ne-Yo)"}, 2)
    assert flag.rewrites is False
    (fix,) = _matches_for({"artist": "X", "title": "01 - Intro"}, 4)
    assert fix.rewrites is True


def test_rules_lists_the_catalogue_in_apply_order() -> None:
    ids = [r.rule_id for r in detector.rules()]
    assert ids == [1, 2, 4, 5, 6, 7, 8]
    assert {r.rule_id for r in detector.rules() if r.active} == set(ACTIVE_RULE_IDS)


def test_compose_stacks_two_fixes_of_one_field() -> None:
    track = {"artist": "X", "title": "01 - Don’t Stop"}  # noqa: RUF001
    # independent matches each rewrite the ORIGINAL title ...
    assert _matches_for(track, 4)[0].suggested == {"title": "Don’t Stop"}  # noqa: RUF001
    assert _matches_for(track, 6)[0].suggested == {"title": "01 - Don't Stop"}
    # ... composed they stack, each step seeing the value the previous one left
    steps = detector.compose(track, [6, 4])
    assert [s.rule_id for s in steps] == [4, 6]  # catalogue order, not request order
    assert steps[0].before == {"title": "01 - Don’t Stop"}  # noqa: RUF001
    assert steps[1].before == {"title": "Don’t Stop"}  # noqa: RUF001
    assert steps[-1].suggested == {"title": "Don't Stop"}
    assert track == {"artist": "X", "title": "01 - Don’t Stop"}  # noqa: RUF001  input untouched


def test_compose_drops_flag_only_and_no_longer_firing_rules() -> None:
    track = {"artist": "Konings", "title": "Konings - Destination Calabria [ADC021] (feat. Y)"}
    steps = detector.compose(track, [2, 7])
    assert [s.rule_id for s in steps] == [7]  # rule 2 only flags
    assert detector.compose({"artist": "X", "title": "Intro"}, [4]) == []
