"""Same library, seed and options: same rows in the same order. Ties follow a fixed rule."""

from __future__ import annotations

import ast
import random
from pathlib import Path

import pytest

from app import analysis_engine, recommender
from app.recommender import Recommender, TrackFeatures

KEYS = [f"{n}{m}" for n in range(1, 13) for m in "AB"]


def library(n: int = 400) -> list[TrackFeatures]:
    rng = random.Random(7)
    return [
        TrackFeatures(
            id=str(i),
            title=f"T{i}",
            artist="A",
            bpm=float(rng.randint(120, 140)),  # coarse values: many ties
            camelot=rng.choice(KEYS),
            genre=rng.choice(["Techno", "House", ""]),
            mytag_ids=frozenset(rng.sample("abcd", rng.randint(0, 3))),
        )
        for i in range(n)
    ]


def answer(lib: list[TrackFeatures], seed: str = "0") -> list[tuple[str, float, tuple[str, ...]]]:
    return [(r.track_id, r.score, tuple(r.reasons)) for r in Recommender(lib).local(seed, 50)]


def test_repeated_calls_give_one_answer() -> None:
    rec = Recommender(library())
    seen = {tuple(r.track_id for r in rec.local("0", limit=50)) for _ in range(100)}
    assert len(seen) == 1
    assert len(seen.pop()) == 50


def test_order_of_the_library_does_not_matter() -> None:
    lib = library()
    first = answer(lib)
    assert len({score for _, score, _ in first}) < len(first), "the data must hold ties"
    for shuffle in range(5):
        random.Random(shuffle).shuffle(lib)
        assert answer(lib) == first


def test_ties_smaller_bpm_step_then_id() -> None:
    def t(tid: str, bpm: float, camelot: str = "8A") -> TrackFeatures:
        return TrackFeatures(id=tid, title=tid, artist="A", bpm=bpm, camelot=camelot, genre="G")

    # b, a and c differ from the seed by 2 BPM up or down; y and x score without a BPM match.
    lib = [t("s", 128), t("c", 130), t("b", 126), t("a", 130), t("y", 90), t("x", 91), t("w", 90)]
    assert [r.track_id for r in Recommender(lib).local("s")] == ["a", "b", "c", "x", "w", "y"]


def test_ranker_has_no_random_source_and_no_audio_stack() -> None:
    tree = ast.parse(Path(recommender.__file__).read_text(encoding="utf-8"))
    imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    imported |= {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert not imported & {"random", "secrets", "time", "librosa", "essentia", "madmom"}


def test_key_map_is_the_one_of_the_analysis(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(analysis_engine, "_CAMELOT_MAP", {"A minor": "5B"})
    recommender._engine_keys.cache_clear()
    try:
        assert recommender.to_camelot("Am") == "5B"
    finally:
        recommender._engine_keys.cache_clear()
