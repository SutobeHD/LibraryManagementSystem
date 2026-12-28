"""``find_similar``: order with a known answer, filters, reasons, missing vectors, the index."""

from __future__ import annotations

import math
import socket
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from app import recommender
from app import recommender_similar as rs
from app import track_vector_store as tvs
from app.track_vector_builder import SLICE_DIMS, VECTOR_VERSION

SOUND_ONLY = {"timbre": 0.6, "harmony": 0.4}


@pytest.fixture(autouse=True)
def vector_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "db" / "vectors.db"
    monkeypatch.setenv(tvs.ENV_DB_PATH, str(path))
    return path


def track(tid: str, **kw: Any) -> dict[str, Any]:
    base = {
        "Title": f"T{tid}",
        "Artist": f"A{tid}",
        "BPM": 128.0,
        "Key": "8A",
        "Genre": "",
        "TotalTime": 300,
        "path": f"/music/{tid}.wav",
    }
    return {**base, **kw}


def random_slices(rng: np.random.Generator) -> dict[str, np.ndarray]:
    return {name: rng.standard_normal(dim) for name, dim in SLICE_DIMS.items()}


def index_of(vectors: dict[str, dict[str, np.ndarray]]) -> rs.VectorIndex:
    """Index of ``{track id: slices}`` for the paths of ``track``."""
    return rs.VectorIndex(
        tvs.VectorTable(
            [tvs.path_key(f"/music/{tid}.wav") for tid in vectors],
            {n: np.array([v[n] for v in vectors.values()], np.float32) for n in SLICE_DIMS},
        )
    )


@pytest.fixture
def library() -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, np.ndarray]]]:
    """Seed ``s``; ``n1``..``n4`` drift away from it step by step among 200 unrelated tracks."""
    rng = np.random.default_rng(7)
    vectors = {f"x{i}": random_slices(rng) for i in range(200)}
    vectors["s"] = random_slices(rng)
    for step in (3, 1, 4, 2):
        drift = random_slices(rng)
        vectors[f"n{step}"] = {k: v + 0.25 * step * drift[k] for k, v in vectors["s"].items()}
    return {tid: track(tid) for tid in vectors}, vectors


def found(result: rs.SimilarResult) -> list[str]:
    return [r.track.id for r in result.rows]


# --- order -------------------------------------------------------------------


def test_nearest_sound_comes_first(library):
    tracks, vectors = library
    result = rs.find_similar("s", tracks, index_of(vectors), limit=4)
    assert found(result) == ["n1", "n2", "n3", "n4"]
    scores = [r.score for r in result.rows]
    assert scores == sorted(scores, reverse=True) and 0 < scores[-1] < scores[0] <= 1


def test_no_network(library, monkeypatch):
    def refuse(*_a: Any, **_kw: Any) -> None:
        raise AssertionError("find_similar opened a socket")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    tracks, vectors = library
    assert rs.find_similar("s", tracks, index_of(vectors), limit=4).rows


def test_a_twin_scores_one_in_every_part(library):
    tracks, vectors = library
    vectors["twin"], tracks["twin"] = vectors["s"], track("twin")
    row = rs.find_similar("s", tracks, index_of(vectors), limit=1).rows[0]
    assert row.track.id == "twin" and row.score == pytest.approx(1.0, abs=1e-5)
    assert {r.feature: r.subscore for r in row.reasons} == pytest.approx(
        dict.fromkeys((*rs.SOUND_PARTS, "tempo", "key"), 1.0), abs=1e-3
    )


def test_a_large_raw_dimension_does_not_decide_alone():
    """MFCC 0 is a level in the hundreds; unstandardised it hides the other 25 numbers."""
    rng = np.random.default_rng(3)
    vectors = {f"x{i}": random_slices(rng) for i in range(60)}
    vectors["s"] = random_slices(rng)
    vectors["near"] = {k: v + 0.1 for k, v in vectors["s"].items()}
    vectors["level"] = random_slices(rng)
    for v in vectors.values():
        v["mfcc"][0] = rng.normal(-300, 60)
    vectors["level"]["mfcc"][0] = vectors["s"]["mfcc"][0]
    tracks = {tid: track(tid) for tid in vectors}
    assert found(rs.find_similar("s", tracks, index_of(vectors), limit=1)) == ["near"]


def test_weights_change_the_order():
    rng = np.random.default_rng(5)
    vectors = {f"x{i}": random_slices(rng) for i in range(100)}
    seed = vectors["s"] = random_slices(rng)
    near = {name: v + rng.standard_normal(len(v)) for name, v in seed.items()}
    vectors["same_timbre"] = {**near, "mfcc": seed["mfcc"]}
    vectors["same_notes"] = {**near, "chroma": seed["chroma"]}
    tracks, index = {tid: track(tid) for tid in vectors}, index_of(vectors)
    for weights, winner in (
        ({"timbre": 0.9, "harmony": 0.1}, "same_timbre"),
        ({"timbre": 0.1, "harmony": 0.9}, "same_notes"),
    ):
        assert found(rs.find_similar("s", tracks, index, limit=1, weights=weights)) == [winner]


def test_early_stop_gives_the_same_list_as_scoring_everything():
    """Library parts can lift a track far above its place in the sound order."""
    rng = np.random.default_rng(11)
    vectors = {f"x{i}": random_slices(rng) for i in range(1500)}
    keys = ["8A", "8B", "3A", "9A", None]
    tracks = {
        tid: track(
            tid,
            BPM=float(rng.integers(120, 136)),
            Key=keys[rng.integers(5)],
            Genre=["Techno", "House"][rng.integers(2)],
            TagIDs=[str(rng.integers(4))],
        )
        for tid in vectors
    }
    tracks["x0"].update(BPM=128.0, Key="8A", Genre="House", TagIDs=["1"])
    index, w = index_of(vectors), rs.DEFAULT_WEIGHTS
    feats = {f.id: f for f in recommender.build_features(tracks)}
    seed, expected = feats["x0"], []
    for i, (tid, cand) in enumerate(feats.items()):
        if tid == "x0" or abs(cand.bpm - seed.bpm) > 0.06 * seed.bpm:
            continue
        parts = {
            p: max(0.0, float(index.unit[n][i] @ index.unit[n][0]))
            for p, n in rs.SOUND_PARTS.items()
        }
        parts["tempo"] = recommender.bpm_score(seed.bpm, cand.bpm, 0.06)
        parts["key"] = recommender.key_score(seed.camelot, cand.camelot)
        parts["tags"] = recommender.mytag_score(seed.mytag_ids, cand.mytag_ids)
        parts["genre"] = recommender.genre_score(seed.genre, cand.genre)
        if sum(v >= rs.REASON_MIN for v in parts.values()) >= 2:
            expected.append((-round(sum(w[p] * v for p, v in parts.items()), 6), tid))
    result = rs.find_similar("x0", tracks, index, limit=25)
    assert [(-r.score, r.track.id) for r in result.rows] == pytest.approx(sorted(expected)[:25])


def test_equal_scores_come_in_a_fixed_order(library):
    tracks, vectors = library
    for tid, bpm in (("c", 129.0), ("b", 127.0), ("a", 129.0)):
        vectors[tid], tracks[tid] = vectors["s"], track(tid, BPM=bpm)
    result = rs.find_similar("s", tracks, index_of(vectors), limit=3, weights=SOUND_ONLY)
    assert found(result) == ["a", "b", "c"]


# --- filters -----------------------------------------------------------------


def _ids(library, extra: dict[str, dict[str, Any]], seed: dict[str, Any] | None = None, **kw: Any):
    """Ids among ``extra``: tracks that sound like the seed and differ in the given fields."""
    tracks, vectors = library
    tracks["s"].update(seed or {})
    for tid, fields in extra.items():
        vectors[tid], tracks[tid] = vectors["s"], track(tid, **fields)
    result = rs.find_similar("s", tracks, index_of(vectors), limit=300, filters=rs.Filters(**kw))
    return set(found(result)) & set(extra), result


def test_tempo_window_limits(library):
    tempos = {"low": 94.0, "high": 106.0, "too_low": 93.9, "too_high": 106.1, "none": 0}
    extra = {tid: {"BPM": bpm} for tid, bpm in tempos.items()}
    assert _ids(library, extra, {"BPM": 100.0})[0] == {"low", "high"}
    assert _ids(library, extra, {"BPM": 100.0}, bpm_window=None)[0] == set(tempos)


def test_length_window_limits(library):
    lengths = {"low": 100, "high": 300, "too_low": 99, "too_high": 301, "none": None}
    extra = {tid: {"TotalTime": s} for tid, s in lengths.items()}
    assert _ids(library, extra, {"TotalTime": 200})[0] == {"low", "high"}
    assert _ids(library, extra, {"TotalTime": 200}, duration_window=None)[0] == set(lengths)


def test_same_artist_filter(library):
    extra = {"same": {"Artist": " dj ONE"}, "other": {"Artist": "DJ Two"}, "none": {"Artist": ""}}
    assert _ids(library, extra, {"Artist": "DJ One"})[0] == {"other", "none"}
    assert _ids(library, extra, {"Artist": "DJ One"}, same_artist=False)[0] == set(extra)
    assert _ids(library, extra, {"Artist": ""})[0] == set(extra)  # no name is no artist


def test_playlist_and_key_filters(library):
    extra = {"mate": {}, "other_key": {"Key": "9A"}, "no_key": {"Key": None}, "ok": {"Key": "Am"}}
    assert _ids(library, extra, playlist_mates={"mate", "s"})[0] == {"other_key", "no_key", "ok"}
    assert _ids(library, extra, key_strict=True)[0] == {"mate", "ok"}


def test_a_filter_the_seed_cannot_answer_is_named(library):
    seed = {"BPM": 0, "TotalTime": None, "Key": None}
    ids, result = _ids(library, {"slow": {"BPM": 80.0}}, seed, key_strict=True)
    assert ids == {"slow"}
    assert result.note == "Not filtered by tempo and length and key: unknown for this track."
    assert not {"tempo", "key"} & {r.feature for row in result.rows for r in row.reasons}
    assert result.rows[0].score == pytest.approx(1.0, abs=1e-5)  # unknown parts cost nothing


def test_an_empty_list_says_what_removed_the_tracks(library):
    tracks, vectors = library
    for tid in tracks:
        tracks[tid]["BPM"] = 128.0 if tid == "s" else 90.0
    result = rs.find_similar("s", tracks, index_of(vectors))
    assert result.rows == []
    assert result.note == "No similar track found: 204 differ too much in tempo."


# --- copies, reasons, missing data --------------------------------------------


def test_copies_of_a_recording(library):
    extra = {
        "copy1": {"Title": "Song", "Artist": "X"},
        "copy2": {"Title": "song ", "Artist": "x"},
        "seed_copy": {"Title": "Seed", "Artist": "Me"},
    }
    ids, _ = _ids(library, extra, {"Title": "Seed", "Artist": "Me"}, same_artist=False)
    assert ids == {"copy1"}


def test_reasons_in_plain_words(library):
    tracks, vectors = library
    vectors["m"] = vectors["s"]
    tracks["s"].update(Genre="Techno", TagIDs=["1", "2"])
    tracks["m"] = track("m", BPM=130.5, Key="8B", Genre="techno", TagIDs=["2"])
    row = rs.find_similar("s", tracks, index_of(vectors), limit=1, tag_names={"2": "Peak"}).rows[0]
    assert [r.text for r in row.reasons] == [
        "very similar sound (instruments and voices)",
        "very similar harmonies",
        "close tempo (128 and 130.5 BPM)",
        "matching key (8A and 8B)",
        "very similar brightness",
        "very similar loudness and dynamics",
        "same genre (techno)",
        "shared tags (Peak)",
    ]


def test_tags_of_supplies_what_the_rows_lack(library):
    tracks, vectors = library
    vectors["m"], tracks["m"] = vectors["s"], track("m")
    tags = {"s": ["1"], "m": ["1"]}
    result = rs.find_similar(
        "s", tracks, index_of(vectors), limit=1, tags_of=lambda tid: tags.get(tid, [])
    )
    assert "shared tags (1)" in [r.text for r in result.rows[0].reasons]


def test_one_matching_part_is_no_recommendation(library):
    tracks, vectors = library
    opposite = {k: -v for k, v in vectors["s"].items()}
    vectors["only_tempo"], tracks["only_tempo"] = opposite, track("only_tempo", Key="2B")
    assert "only_tempo" not in found(rs.find_similar("s", tracks, index_of(vectors), limit=300))


def test_missing_vectors(library):
    tracks, vectors = library
    index = index_of(vectors)
    tracks["new"] = track("new")
    tracks["sc"] = track("sc", path="soundcloud:tracks:1")
    with pytest.raises(recommender.SeedNotFound):
        rs.find_similar("nope", tracks, index)
    with pytest.raises(rs.VectorMissing, match="Analyse it"):
        rs.find_similar("new", tracks, index)
    with pytest.raises(rs.VectorMissing, match="no local file"):
        rs.find_similar("sc", tracks, index)
    with pytest.raises(rs.VectorMissing, match="No track has sound data"):
        rs.find_similar("s", tracks, rs.load_index())
    assert rs.find_similar("s", tracks, index).unanalysed == 1  # the streaming row has no file


def test_few_vectors_are_named():
    rng = np.random.default_rng(1)
    vectors = {tid: random_slices(rng) for tid in "sab"}
    result = rs.find_similar("s", {t: track(t) for t in vectors}, index_of(vectors))
    assert result.note is not None and "Only 3 tracks have sound data" in result.note


# --- weights -----------------------------------------------------------------


def test_weight_override():
    assert sum(rs.DEFAULT_WEIGHTS.values()) == pytest.approx(1.0)
    assert rs.parse_weights(None) == pytest.approx(rs.DEFAULT_WEIGHTS)
    w = rs.parse_weights(" timbre = 0 , harmony=1")
    assert w["timbre"] == 0 and sum(w.values()) == pytest.approx(1.0)
    assert w["harmony"] == pytest.approx(1 / 1.35)


@pytest.mark.parametrize(
    "text",
    [
        *("loudness=1", "timbre", "timbre=x", "timbre=-1", "timbre=nan", "timbre=2"),
        ",".join(f"{n}=0" for n in rs.DEFAULT_WEIGHTS),
    ],
)
def test_bad_weights_are_refused(text: str):
    with pytest.raises(ValueError, match="weight"):
        rs.parse_weights(text)


# --- index and store -----------------------------------------------------------


def test_index_follows_the_store(tmp_path: Path):
    rng = np.random.default_rng(2)
    a, b = tmp_path / "a.wav", tmp_path / "b.wav"
    for f in (a, b):
        f.write_bytes(b"x")
    before = tvs.revision()
    tvs.put(a, random_slices(rng))
    first = rs.load_index()
    assert len(first) == 1 and rs.load_index() is first
    tvs.put(b, random_slices(rng), version=VECTOR_VERSION + 1)
    assert len(rs.load_index()) == 1  # another version cannot be compared
    tvs.put(b, random_slices(rng))
    assert len(rs.load_index()) == 2 and rs.load_index().row_of(str(b)) == 1
    assert not tvs.delete(tmp_path / "none.wav") and tvs.revision() == before + 3
    assert tvs.signatures().keys() == {tvs.path_key(a), tvs.path_key(b)}
    assert tvs.delete_keys([tvs.path_key(a), "gone"]) == 1
    assert len(rs.load_index()) == 1 and rs.load_index().row_of(str(a)) == -1
    assert math.isclose(float(np.linalg.norm(first.unit["mfcc"][0])), 0.0)  # one row: no spread
