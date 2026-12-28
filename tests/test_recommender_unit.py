"""Scoring rules of ``app/recommender.py``: key, BPM, genre, MyTag, energy, reasons, seeds."""

from __future__ import annotations

import math

import pytest

from app.analysis_engine import _CAMELOT_MAP
from app.recommender import (
    CAMELOT_DISTANCE,
    MIN_REASONS,
    REASON_THRESHOLD,
    WEIGHTS_PRESETS,
    Recommender,
    SeedNotAnalyzed,
    SeedNotFound,
    TrackFeatures,
    bpm_score,
    build_features,
    energy_score,
    genre_score,
    key_score,
    mytag_score,
    score_pair,
    to_camelot,
)

KEY_FIRST = WEIGHTS_PRESETS["key_first"]


def track(tid: str, **kw: object) -> TrackFeatures:
    base: dict = {"title": f"T{tid}", "artist": "A", "bpm": 128.0, "camelot": "8A"}
    return TrackFeatures(id=tid, **{**base, **kw})


def ids(rec: Recommender, seed: str = "seed", **kw: object) -> list[str]:
    return [r.track_id for r in rec.local(seed, **kw)]  # type: ignore[arg-type]


# --- weights and key ------------------------------------------------------------------


def test_presets_are_the_approved_ones() -> None:
    assert KEY_FIRST == {"key": 0.35, "bpm": 0.30, "genre": 0.15, "mytag": 0.10, "energy": 0.10}
    assert WEIGHTS_PRESETS["bpm_first"] == {**KEY_FIRST, "key": 0.30, "bpm": 0.35}
    for weights in WEIGHTS_PRESETS.values():
        assert sum(weights.values()) == pytest.approx(1.0)


@pytest.mark.parametrize(
    ("cand", "expected"),
    [
        ("8A", 1.0),
        ("9A", 0.7),
        ("7A", 0.7),
        ("8B", 0.7),  # relative major: 0.7, not full credit
        ("10A", 0.3),
        ("6A", 0.3),
        ("11A", 0.0),
        ("9B", 0.0),
        ("2A", 0.0),
    ],
)
def test_key_table(cand: str, expected: float) -> None:
    assert key_score("8A", cand) == expected
    assert key_score(cand, "8A") == expected


def test_key_wheel_closes_at_twelve() -> None:
    assert key_score("12A", "1A") == 0.7
    assert key_score("1B", "11B") == 0.3
    # Per seed: itself, +-1, +-2, relative.
    assert len(CAMELOT_DISTANCE) == 24 * 6


def test_key_strict_and_unknown() -> None:
    assert key_score("8A", "8A", strict=True) == 1.0
    assert key_score("8A", "9A", strict=True) == 0.0
    assert key_score("8A", None) == 0.0
    assert key_score(None, "8A") == 0.0


@pytest.mark.parametrize(
    ("name", "code"),
    [
        ("8A", "8A"),
        ("08a", "8A"),
        ("12B", "12B"),
        ("Am", "8A"),
        ("A minor", "8A"),
        ("Amin", "8A"),
        ("Bbm", "3A"),
        ("A#m", "3A"),
        ("B♭m", "3A"),
        ("Abm", "1A"),
        ("Dbm", "12A"),
        ("Ebm", "2A"),
        ("C", "8B"),
        ("Ab", "4B"),
        ("B", "1B"),
        ("Cb", "1B"),
        ("Emaj", "12B"),
        ("1m", "8A"),
        ("1d", "8B"),
        (" 6A ", "6A"),
        ("", None),
        (None, None),
        ("13A", None),
        ("0A", None),
        ("H", None),
        ("Unknown", None),
        ("All", None),
    ],
)
def test_key_names_of_every_notation(name: str | None, code: str | None) -> None:
    assert to_camelot(name) == code


def test_every_engine_key_name_is_read() -> None:
    assert {name: to_camelot(name) for name in _CAMELOT_MAP} == _CAMELOT_MAP


# --- bpm ------------------------------------------------------------------------------


def test_bpm_curve() -> None:
    assert bpm_score(128, 128, 0.06) == 1.0
    assert bpm_score(100, 106, 0.06) == pytest.approx(math.exp(-1))
    assert bpm_score(128, 133, 0.06) == pytest.approx(bpm_score(128, 123, 0.06))
    assert bpm_score(128, 130, 0.06) > bpm_score(128, 132, 0.06) > bpm_score(128, 136, 0.06)


def test_bpm_is_cut_beyond_one_and_a_half_sigma() -> None:
    assert bpm_score(100, 108.9, 0.06) > 0
    assert bpm_score(100, 109.1, 0.06) == 0.0
    assert bpm_score(100, 109.1, 0.09) > 0


@pytest.mark.parametrize("cand", [87.0, 348.0])
def test_half_and_double_tempo_do_not_match(cand: float) -> None:
    assert bpm_score(174, cand, 0.15) == 0.0


# --- genre, tags, energy --------------------------------------------------------------


def test_genre() -> None:
    assert genre_score("Hard Techno", "HARD TECHNO") == 1.0
    assert genre_score("Techno", "Tech House") == 0.0
    assert genre_score("", "") == 0.0


def test_mytag_is_shared_over_the_larger_set() -> None:
    one, two, five = frozenset("a"), frozenset("ab"), frozenset("abcde")
    assert mytag_score(two, two) == 1.0
    assert mytag_score(one, five) == pytest.approx(0.2)
    assert mytag_score(one, frozenset("x")) == 0.0
    assert mytag_score(frozenset(), frozenset()) == 0.0


def test_energy() -> None:
    assert energy_score(0.4, 0.4) == 1.0
    assert energy_score(0.2, 0.7) == pytest.approx(0.5)
    assert energy_score(None, 0.7) == 0.0
    assert energy_score(0.7, None) == 0.0


# --- one pair -------------------------------------------------------------------------


def test_full_match_scores_one_and_names_every_rule() -> None:
    kw: dict = {"genre": "Techno", "mytag_ids": frozenset({"1", "2"}), "brightness": 0.3}
    row = score_pair(
        track("a", **kw), track("b", **kw), KEY_FIRST, tag_names={"1": "peak-time", "2": "dark"}
    )
    assert row.score == 1.0
    assert row.reasons == [
        "key 8A→8A (same key)",
        "bpm Δ0.0%",
        "genre: Techno",
        "tags: dark, peak-time",
        "energy 0.30→0.30",
    ]


def test_score_is_the_weighted_sum() -> None:
    seed = track("a", bpm=100.0, genre="Techno")
    row = score_pair(seed, track("b", bpm=106.0, camelot="9A", genre="House"), KEY_FIRST)
    assert row.score == pytest.approx(0.35 * 0.7 + 0.30 * math.exp(-1), abs=1e-6)
    assert row.reasons == ["key 8A→9A (Camelot +1)", "bpm Δ6.0%"]


@pytest.mark.parametrize(
    ("seed", "cand", "text"),
    [("1A", "12A", "Camelot -1"), ("12A", "2A", "Camelot +2"), ("8A", "8B", "relative")],
)
def test_key_reason_names_the_way(seed: str, cand: str, text: str) -> None:
    row = score_pair(track("a", camelot=seed), track("b", camelot=cand), KEY_FIRST)
    assert text in row.reasons[0]


# --- ranking --------------------------------------------------------------------------


def test_order_and_limit() -> None:
    lib = [
        track("seed", genre="Techno"),
        track("clash", camelot="2A", genre="Techno"),
        track("neighbour", camelot="9A", genre="Techno"),
        track("best", genre="Techno"),
        track("slower", bpm=124.0, genre="Techno"),
    ]
    rec = Recommender(lib)
    assert ids(rec) == ["best", "slower", "neighbour", "clash"]
    assert ids(rec, limit=2) == ["best", "slower"]


def test_presets_change_the_order() -> None:
    lib = [
        track("seed", bpm=100.0),
        track("same_key", bpm=108.9),  # key 1.0, bpm e^-2.2
        track("same_bpm", camelot="10A", bpm=100.0),  # key 0.3, bpm 1.0
        track("two_steps", camelot="10A", bpm=105.6),
    ]
    near = 6.0 * math.sqrt(-math.log(0.3))  # bpm subscore exactly mirrors the key subscore
    lib[1] = track("same_key", bpm=100.0 + near)
    rec = Recommender(lib)
    assert ids(rec)[0] == "same_key"
    assert ids(rec, weights_preset="bpm_first")[0] == "same_bpm"


def test_rows_have_two_reasons_above_the_threshold() -> None:
    lib = [track("seed", genre="Techno")]
    lib += [
        track(f"{b}{k}{g}", bpm=float(b), camelot=k, genre=g)
        for b in range(110, 150, 3)
        for k in ("8A", "9A", "10B", "3A")
        for g in ("Techno", "", "House")
    ]
    rows = Recommender(lib).local("seed", limit=1000)
    assert 5 <= len(rows) < len(lib) - 1
    for row in rows:
        assert len(row.reasons) >= MIN_REASONS
        assert all(r.contribution >= REASON_THRESHOLD for r in row.reason_records)


def test_candidates_without_bpm_or_key() -> None:
    lib = [
        track("seed", genre="Techno"),
        track("no_bpm", bpm=None, genre="Techno"),
        track("no_key", camelot=None, genre="Techno"),
        track("only_key", bpm=None),
        track("nothing", bpm=None, camelot=None),
    ]
    assert ids(Recommender(lib)) == ["no_bpm", "no_key"]


def test_seed_and_its_copies_are_left_out() -> None:
    lib = [
        track("seed", title="Strobe", artist="Deadmau5"),
        track("copy", title=" strobe", artist="deadmau5 "),
        track("other", title="Strobe", artist="Somebody"),
    ]
    assert ids(Recommender(lib)) == ["other"]


def test_a_recording_is_listed_once_and_the_limit_is_still_filled() -> None:
    lib = [
        track("seed"),
        track("b", title="Getting Down", artist="Mischluft"),
        track("a", title="getting down ", artist="Mischluft"),
        track("far", title="Getting Down", artist="Mischluft", bpm=129.0),
        track("next", bpm=130.0),
        track("last", bpm=131.0),
    ]
    for order in (lib, lib[::-1]):
        assert ids(Recommender(order), limit=2) == ["a", "next"]
        assert ids(Recommender(order)) == ["a", "next", "last"]


def test_key_strict_only_scores_the_same_key_but_does_not_filter() -> None:
    lib = [
        track("seed", genre="Techno"),
        track("genre", camelot="9A", genre="Techno"),
        track("bpm_only", camelot="9A"),
    ]
    rows = Recommender(lib).local("seed", key_strict=True)
    assert [(r.track_id, [x.split()[0] for x in r.reasons]) for r in rows] == [
        ("genre", ["bpm", "genre:"])
    ]


def test_untitled_tracks_are_not_copies_of_each_other() -> None:
    lib = [track("seed", title="", artist=""), track("b", title="", artist="")]
    lib.append(track("c", title="", artist=""))
    assert ids(Recommender(lib)) == ["b", "c"]


def test_seed_errors() -> None:
    rec = Recommender([track("no_bpm", bpm=None), track("no_key", camelot=None)])
    for tid in ("no_bpm", "no_key"):
        with pytest.raises(SeedNotAnalyzed):
            rec.local(tid)
    with pytest.raises(SeedNotFound):
        rec.local("missing")
    with pytest.raises(SeedNotFound):
        Recommender([]).local("seed")


def test_library_with_only_the_seed() -> None:
    assert Recommender([track("seed")]).local("seed") == []


# --- library rows ---------------------------------------------------------------------


def test_features_from_library_rows() -> None:
    rows = {
        "1": {
            "Title": "One",
            "Artist": "A",
            "BPM": 128.0,
            "Key": "Am",
            "Genre": " Techno ",
            "TagIDs": ["7", 8],
            "path": "C:/m/one.mp3",
        },
        "2": {"Title": None, "Artist": None, "BPM": 0.0, "Key": None, "Genre": None, "path": None},
        "3": {"Title": "S", "BPM": "x", "Key": "?", "path": "soundcloud:tracks:1"},
        "4": {"BPM": float("nan")},
    }
    one, two, three, four = build_features(rows, {"2": ["9"]}, {"1": 0.5})
    assert (one.bpm, one.camelot, one.genre) == (128.0, "8A", "Techno")
    assert (one.mytag_ids, one.brightness, one.streaming) == (frozenset({"7", "8"}), 0.5, False)
    assert (two.title, two.bpm, two.camelot, two.genre) == ("", None, None, "")
    assert (two.mytag_ids, two.brightness) == (frozenset({"9"}), None)
    assert (three.bpm, three.camelot, three.streaming) == (None, None, True)
    assert four.bpm is None
