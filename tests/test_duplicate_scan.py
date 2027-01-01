"""Duplicate scan: classes, candidates, groups, fingerprint cache, cancellable job runner."""

from __future__ import annotations

import asyncio
import os
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from app import audio_fingerprint as afp
from app import duplicate_scan as ds
from app.quality_audit.origins import Origin
from tests.test_audio_fingerprint import SR, make_fp, music_like


def noisy(pcm: np.ndarray, sigma: float, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return np.clip(pcm + rng.normal(0, sigma, len(pcm)), -32768, 32767).astype(np.int16)


# ── classify ──────────────────────────────────────────────────────────────────


def test_classify_exact_needs_same_audio_and_length() -> None:
    pcm = music_like(40, 1)
    a = make_fp(pcm, duration=300.0)
    rel = ds.classify(a, make_fp(pcm.copy(), duration=300.0))
    assert rel is not None and rel.kind == ds.KIND_EXACT and rel.confidence == 1.0
    longer = ds.classify(a, make_fp(pcm.copy(), duration=320.0))
    assert longer is not None and longer.kind == ds.KIND_PARTIAL, "same window, other length"


def test_classify_other_encode() -> None:
    pcm = music_like(40, 2)
    rel = ds.classify(make_fp(pcm, 240.0), make_fp(noisy(pcm, 150, 3), 240.3))
    assert rel is not None
    assert rel.kind == ds.KIND_ENCODE
    assert 0.8 < rel.confidence < 1.0
    assert rel.offset_s == 0.0


def test_classify_trimmed_copy_is_partial_with_offset() -> None:
    pcm = music_like(90, 4)
    trimmed = pcm[int(20 * SR) :]
    rel = ds.classify(make_fp(pcm, 300.0), make_fp(trimmed, 280.0))
    assert rel is not None
    assert rel.kind == ds.KIND_PARTIAL
    assert rel.offset_s == pytest.approx(20.0, abs=0.05)
    assert rel.confidence > 0.5


def test_classify_loop_track_with_encoder_delay_is_encode_near_zero() -> None:
    """A copy delayed by half a hop (encoder delay) of a 4-s loop track.

    A whole period away the frame grid lines up better than at offset 0, so the
    global optimum sits 4 s off; the same-length copy must still be an encode.
    """
    period = 172 * afp.HOP + afp.HOP // 2
    loop = music_like(period / SR + 0.01, 30)[:period]
    pcm = np.tile(loop, 12)
    delayed = np.concatenate([np.zeros(afp.HOP // 2, np.int16), pcm[: -(afp.HOP // 2)]])
    a, b = make_fp(pcm, 300.0), make_fp(delayed, 300.0)
    scores = afp.offset_scores(a, b, 200)
    assert scores is not None
    assert abs(scores.best().offset_s) > ds.ENCODE_MAX_OFFSET_S, "precondition"
    rel = ds.classify(a, b)
    assert rel is not None and rel.kind == ds.KIND_ENCODE
    assert abs(rel.offset_s) <= 0.05


def test_classify_unrelated_is_none() -> None:
    assert ds.classify(make_fp(music_like(60, 5), 200.0), make_fp(music_like(60, 6), 200.0)) is None


# ── candidates + groups ───────────────────────────────────────────────────────


def _library(
    n_unrelated: int = 12,
) -> tuple[list[ds.FileStat], list[afp.AudioFingerprint], dict[str, int]]:
    base_a = music_like(60, 100)
    base_b = music_like(90, 101)
    items: list[tuple[str, np.ndarray, float]] = [
        ("a.aiff", base_a, 300.0),
        ("a copy.aiff", base_a.copy(), 300.0),
        ("a 128.mp3", noisy(base_a, 200, 1), 300.02),
        ("b.wav", base_b, 400.0),
        ("b trimmed.aiff", base_b[int(20 * SR) :], 380.0),
    ]
    items += [(f"other {i}.mp3", music_like(60, 200 + i), 250.0) for i in range(n_unrelated)]
    stats = [
        ds.FileStat(f"/music/{name}", ds.path_key(f"/music/{name}"), 10_000_000 + i, 1)
        for i, (name, _, _) in enumerate(items)
    ]
    fps = [make_fp(pcm, dur) for _, pcm, dur in items]
    index = {name: i for i, (name, _, _) in enumerate(items)}
    return stats, fps, index


def test_find_candidates_keeps_related_pairs_only() -> None:
    _, fps, idx = _library()
    pairs = set(ds.find_candidates(fps))
    expected = {
        tuple(sorted((idx["a.aiff"], idx["a copy.aiff"]))),
        tuple(sorted((idx["a.aiff"], idx["a 128.mp3"]))),
        tuple(sorted((idx["a copy.aiff"], idx["a 128.mp3"]))),
        tuple(sorted((idx["b.wav"], idx["b trimmed.aiff"]))),
    }
    assert expected <= pairs
    assert not {p for p in pairs if max(p) >= 5}, "unrelated tracks must not become candidates"


@pytest.mark.parametrize("n", [1, 3, 10])
def test_no_duplicates_gives_no_candidates_and_no_groups(n: int) -> None:
    """Words repeat inside each track, but no bucket holds two tracks.

    That crashed in maximum.reduceat (IndexError) and failed every scan of a
    library without duplicates.
    """
    fps = [make_fp(music_like(60, 500 + i), 250.0) for i in range(n)]
    stats = [ds.FileStat(f"/m/{i}.mp3", ds.path_key(f"/m/{i}.mp3"), 1000 + i, 1) for i in range(n)]
    assert ds.find_candidates(fps) == []
    assert ds.build_groups(stats, fps) == []


def test_build_groups_classes_reference_and_order() -> None:
    stats, fps, _ = _library()
    groups = ds.build_groups(stats, fps)
    assert [g["match_class"] for g in groups] == [ds.KIND_ENCODE, ds.KIND_PARTIAL]
    enc, part = groups
    names = [Path(m["path"]).name for m in enc["members"]]
    assert names[0] in {"a.aiff", "a copy.aiff"}
    assert [m["match_class"] for m in enc["members"]] == [
        ds.KIND_REFERENCE,
        ds.KIND_EXACT,
        ds.KIND_ENCODE,
    ]
    assert enc["confidence"] == enc["members"][-1]["confidence"] == enc["similarity"]
    assert Path(part["master"]).name == "b.wav", "the full-length file wins the reference"
    trimmed = part["members"][1]
    assert trimmed["match_class"] == ds.KIND_PARTIAL
    assert trimmed["offset_s"] == pytest.approx(20.0, abs=0.05)
    assert trimmed["duration_s"] == 380.0


def _groups_of(
    items: list[tuple[str, np.ndarray, float, int]], **made_from: Origin
) -> list[dict[str, Any]]:
    """build_groups over (name, pcm, length s, size bytes) plus 6 unrelated tracks.

    ``made_from``: file name without extension -> the lossy file an AIFF came from.
    """
    items = items + [(f"x {i}.mp3", music_like(60, 400 + i), 250.0, 9_000_000) for i in range(6)]
    stats = [ds.FileStat(f"/m/{n}", ds.path_key(f"/m/{n}"), size, 1) for n, _, _, size in items]
    return ds.build_groups(
        stats,
        [make_fp(pcm, dur) for _, pcm, dur, _ in items],
        made_from={ds.path_key(f"/m/{n}.aiff"): o for n, o in made_from.items()},
    )


def _members(group: dict[str, Any]) -> list[tuple[str, str]]:
    return [(Path(m["path"]).name, m["match_class"]) for m in group["members"]]


def test_reference_is_the_whole_song_not_a_short_lossless_clip_of_it() -> None:
    """A 56-s WAV recording holding 40 s of a 184-s MP3 song (library group #317).

    Lossless ranked first, so the clip became the reference, the UI's default
    KEEP, and the whole song was the copy to remove.
    """
    song = music_like(120, 7)
    clip = np.concatenate([music_like(10, 8), song[20 * SR : 60 * SR], music_like(6, 9)])
    (group,) = _groups_of(
        [
            ("Paralyzed.mp3", song, 184.5, 7_400_000),
            ("REC-2026-02-25.wav", clip, 56.3, 9_900_000),
        ]
    )
    assert Path(group["master"]).name == "Paralyzed.mp3"
    assert _members(group) == [
        ("Paralyzed.mp3", ds.KIND_REFERENCE),
        ("REC-2026-02-25.wav", ds.KIND_PARTIAL),
    ]


def test_reference_among_full_length_copies_is_lossless_then_bitrate() -> None:
    """Copies within 2 s of the longest count as full length; there quality decides.

    The old key put the rounded length before the bitrate: an MP3 128 with 0.6 s
    more lead-in (301 s) beat the MP3 320 (300 s).
    """
    base = music_like(120, 11)
    lead = np.concatenate([np.zeros(int(0.6 * SR), np.int16), base])[: len(base)]
    mp3s: list[tuple[str, np.ndarray, float, int]] = [
        ("song 320.mp3", noisy(base, 60, 3), 300.3, int(320_000 / 8 * 300.3)),
        ("song 128.mp3", noisy(lead, 200, 4), 300.9, int(128_000 / 8 * 300.9)),
    ]
    (group,) = _groups_of(mp3s)
    assert group["match_class"] == ds.KIND_ENCODE
    assert Path(group["master"]).name == "song 320.mp3"

    # 1.9 s shorter than the longest copy is still full length: lossless wins.
    (group,) = _groups_of([("song.flac", base, 299.0, 30_000_000), *mp3s])
    assert _members(group)[0] == ("song.flac", ds.KIND_REFERENCE)
    assert {kind for _, kind in _members(group)[1:]} == {ds.KIND_ENCODE}


def test_reference_takes_a_converted_file_for_the_lossy_one_it_came_from() -> None:
    """An AIFF made from an MP3 128 was "lossless" and beat the MP3 320 of the song."""
    base = music_like(120, 12)
    aiff = ("converted.aiff", noisy(base, 200, 4), 300.0, 53_000_000)
    mp3 = ("song 320.mp3", noisy(base, 60, 3), 300.0, 12_000_000)
    real = ("song.flac", base, 300.0, 30_000_000)

    def best(*items: tuple[str, np.ndarray, float, int], **made_from: Origin) -> str:
        (group,) = _groups_of(list(items), **made_from)
        return Path(group["master"]).name

    assert best(aiff, mp3) == "converted.aiff"  # nothing known: by its extension
    assert best(aiff, mp3, converted=Origin("mp3", 128)) == "song 320.mp3"
    assert best(aiff, mp3, converted=Origin("mp3", None)) == "song 320.mp3"
    assert best(aiff, mp3, real, converted=Origin("mp3", 128)) == "song.flac"
    low = ("song 96.mp3", *mp3[1:3], 3_600_000)
    assert best(aiff, low, converted=Origin("mp3", 128)) == "converted.aiff"


@pytest.mark.parametrize(
    ("orig_s", "mp3_s", "edit_s", "edit_copy"),
    [
        (305.07, 305.08, 303.55, None),
        (303.6, 303.61, 305.08, None),
        (301.5, 303.2, 305.08, None),
        (305.07, 305.08, 303.55, "bass go (edit).mp3"),
        (305.07, 305.08, 303.55, "bass go (edit) copy.aiff"),
    ],
    ids=[
        "mp3-longest",
        "edit-longest",
        "original-2s-below-edit",
        "edit-has-its-own-mp3",
        "edit-has-an-exact-copy",
    ],
)
def test_reference_is_the_original_with_copies_not_another_edit_of_its_length(
    orig_s: float, mp3_s: float, edit_s: float, edit_copy: str | None
) -> None:
    """Another artist's edit within 2 s of the original (library group 'bass go').

    Length alone made all three full length, and the edit AIFF (a few tag bytes
    more, so a hair more 'kbps') became the reference: the original and its
    MP3 320 copy were only possible matches, the copy no longer pre-ticked. The
    edit keeps half the song. Third case: the original is more than 2 s shorter
    than the edit, but its MP3 copy is full length. Last two: the edit has a
    copy of its own (an MP3, a retagged AIFF), so both copy families were in the
    pool and the tag bytes picked the edit again; now only the family that holds
    the longest file counts.
    """
    song = music_like(120, 21)
    half = len(song) // 2
    edit = np.concatenate([song[:half], music_like(120, 22)[half:]])
    items = [
        ("bass go.aiff", song, orig_s, int(192_000 * orig_s) + 400),
        ("bass go.mp3", noisy(song, 60, 23), mp3_s, int(40_000 * mp3_s)),
        ("bass go (edit).aiff", edit, edit_s, int(192_000 * edit_s) + 1_200),
    ]
    if edit_copy is not None and edit_copy.endswith(".mp3"):
        copy_s = edit_s + 0.01
        items.append((edit_copy, noisy(edit, 60, 24), copy_s, int(40_000 * copy_s)))
    elif edit_copy is not None:
        items.append((edit_copy, edit.copy(), edit_s, int(192_000 * edit_s) + 1_100))
    (group,) = _groups_of(items)
    members = _members(group)
    assert members[:2] == [("bass go.aiff", ds.KIND_REFERENCE), ("bass go.mp3", ds.KIND_ENCODE)]
    assert sorted(members[2:]) == sorted((name, ds.KIND_PARTIAL) for name, *_ in items[2:])


@pytest.mark.parametrize(
    "exact_copy", [True, False], ids=["edit-mp3-with-an-exact-copy", "edit-mp3-320-and-mp3-128"]
)
def test_reference_family_with_a_lossless_file_beats_a_longer_lossy_only_edit(
    exact_copy: bool,
) -> None:
    """Original AIFF + its MP3 vs a 1.5 s longer edit that exists only as MP3s.

    Picking the copy family by its longest file alone made the edit's lossy MP3
    the reference (auto KEEP), the lossless original and its copy only possible
    matches, the original's copy not pre-ticked. A family with a lossless file
    comes first; length decides between two families only after that.
    """
    song = music_like(120, 21)
    half = len(song) // 2
    edit = np.concatenate([song[:half], music_like(120, 22)[half:]])
    edit_mp3 = noisy(edit, 60, 24)
    if exact_copy:
        copy = ("bass go (edit) copy.mp3", edit_mp3.copy(), 305.08, int(40_000 * 305.08) + 300)
    else:
        copy = ("bass go (edit) 128.mp3", noisy(edit, 200, 25), 305.09, int(16_000 * 305.09))
    (group,) = _groups_of(
        [
            ("bass go.aiff", song, 303.6, int(192_000 * 303.6) + 400),
            ("bass go.mp3", noisy(song, 60, 23), 303.61, int(40_000 * 303.61)),
            ("bass go (edit).mp3", edit_mp3, 305.08, int(40_000 * 305.08)),
            copy,
        ]
    )
    members = _members(group)
    assert members[:2] == [("bass go.aiff", ds.KIND_REFERENCE), ("bass go.mp3", ds.KIND_ENCODE)]
    assert ("bass go (edit).mp3", ds.KIND_PARTIAL) in members[2:]
    assert all(
        kind == ds.KIND_PARTIAL and name.startswith("bass go (edit)") for name, kind in members[2:]
    )


def test_split_of_a_big_component_looks_up_each_pair_about_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """300 files of one length chained by matches: the pick must not rescan all pairs.

    Looking for the copies of every full-length file on every pick made a big
    component cubic (3.2 M relation lookups here, 15 s at 1000 files).
    """
    n = 300
    fps = [
        afp.AudioFingerprint(
            words=np.zeros(4, np.uint32),
            active=np.ones(4, bool),
            digest=i.to_bytes(2, "little"),
            duration_s=200.0 + (i % 5) * 0.1,
            decoded_s=200.0,
        )
        for i in range(n)
    ]
    stats = [ds.FileStat(f"/m/{i}.mp3", f"/m/{i}.mp3", 8_000_000 + i, 1) for i in range(n)]
    relations = {
        (i, i + 1): ds.Relation(
            ds.KIND_ENCODE if i % 10 == 0 else ds.KIND_PARTIAL, 0.5, 0.25, 0.0, 200.0
        )
        for i in range(n - 1)
    }
    lookups = 0
    known = ds._known_relation

    def counting(
        ref: int, other: int, rel: dict[tuple[int, int], ds.Relation]
    ) -> ds.Relation | None:
        nonlocal lookups
        lookups += 1
        return known(ref, other, rel)

    monkeypatch.setattr(ds, "_known_relation", counting)
    groups = ds._split_component(set(range(n)), relations, stats, fps, {})
    assert n > ds.MAX_DIRECT_COMPONENT
    grouped = [x for ref, attached in groups for x in (ref, *(m for m, _rel in attached))]
    assert groups and len(grouped) == len(set(grouped))
    assert lookups <= 2 * n * n


def test_groups_do_not_chain_through_a_recording() -> None:
    """A DJ-set recording that contains two tracks must not glue those tracks together.

    The tracks are full length (300 s); the 80-s recording holds 40 s of each.
    """
    x = music_like(60, 40)
    y = music_like(60, 41)
    rec = noisy(np.concatenate([x[: 40 * SR], y[: 40 * SR]]), 100, 42)
    items: list[tuple[str, np.ndarray, float, int]] = [
        ("x.aiff", x, 300.0, 30_000_000),
        ("y.aiff", y, 300.0, 20_000_000),
        ("set.mp3", rec, 80.0, 3_000_000),
    ]
    items += [(f"other {i}.mp3", music_like(60, 300 + i), 250.0, 9_000_000) for i in range(6)]
    stats = [ds.FileStat(f"/m/{n}", ds.path_key(f"/m/{n}"), size, 1) for n, _, _, size in items]
    fps = [make_fp(pcm, dur) for _, pcm, dur, _ in items]
    assert {(0, 2), (1, 2)} <= set(ds.find_candidates(fps)), "precondition: the set matches both"

    groups = ds.build_groups(stats, fps)
    assert len(groups) == 1
    assert [Path(m["path"]).name for m in groups[0]["members"]] == ["x.aiff", "set.mp3"]
    assert groups[0]["members"][1]["match_class"] == ds.KIND_PARTIAL
    # 40 s shared + 20 s where the set has moved on to y: BER over the whole overlap.
    assert groups[0]["members"][1]["ber"] < 0.25


def test_build_groups_honours_cancel() -> None:
    stats, fps, _ = _library()
    with pytest.raises(ds.ScanCancelled):
        ds.build_groups(stats, fps, cancelled=lambda: True)


# ── cache ─────────────────────────────────────────────────────────────────────


def test_cache_round_trip_and_invalidation(tmp_path: Path) -> None:
    cache = ds.FingerprintCache(tmp_path / "fp.db")
    fp = make_fp(music_like(20, 7), 20.0)
    st = ds.FileStat("/m/x.mp3", ds.path_key("/m/x.mp3"), 100, 5)
    bad = ds.FileStat("/m/bad.mp3", ds.path_key("/m/bad.mp3"), 7, 1)
    cache.store([(st, fp, None), (bad, None, "ffmpeg exit 1: Invalid data")])
    hits = cache.lookup([st, bad])
    assert np.array_equal(hits[st.key].fingerprint.words, fp.words)
    assert hits[bad.key].fingerprint is None and "Invalid data" in hits[bad.key].error
    changed = ds.FileStat(st.path, st.key, 101, 5)
    touched = ds.FileStat(st.path, st.key, 100, 6)
    assert cache.lookup([changed]) == {} and cache.lookup([touched]) == {}
    cache.close()


def test_cache_ignores_other_fingerprint_versions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = ds.FingerprintCache(tmp_path / "fp.db")
    st = ds.FileStat("/m/x.mp3", ds.path_key("/m/x.mp3"), 100, 5)
    cache.store([(st, make_fp(music_like(10, 8)), None)])
    monkeypatch.setattr(afp, "FP_VERSION", afp.FP_VERSION + 1)
    assert cache.lookup([st]) == {}
    cache.close()


def test_stat_paths_skips_missing_and_duplicate_paths(tmp_path: Path) -> None:
    f = tmp_path / "a.mp3"
    f.write_bytes(b"x")
    stats = ds.stat_paths([str(f), str(tmp_path / "gone.mp3"), str(f)])
    assert [s.path for s in stats] == [str(f)]


def test_fingerprint_db_lives_in_appdata(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("LMS_DATA_DIR")
    monkeypatch.setenv("APPDATA", str(tmp_path))
    assert ds.fingerprint_db_path() == tmp_path / "MusicLibraryManager" / "fingerprints.db"


# ── job runner ────────────────────────────────────────────────────────────────


def _files(tmp_path: Path, n: int) -> list[str]:
    out = []
    for i in range(n):
        p = tmp_path / f"t{i:03d}.mp3"
        p.write_bytes(b"x" * (i + 1))
        out.append(str(p))
    return out


def _fake_prints(paths: list[str]) -> dict[str, afp.AudioFingerprint]:
    """t000/t001 the same audio, t002 an encode of it; everything else unrelated."""
    base = music_like(40, 50)
    prints = {p: make_fp(music_like(40, 60 + i), 200.0) for i, p in enumerate(paths)}
    prints[paths[0]] = make_fp(base, 200.0)
    prints[paths[1]] = make_fp(base.copy(), 200.0)
    prints[paths[2]] = make_fp(noisy(base, 150, 2), 200.1)
    return prints


def test_run_scan_groups_caches_and_reuses(tmp_path: Path) -> None:
    paths = _files(tmp_path, 8)
    prints = _fake_prints(paths)
    calls: list[str] = []
    active = 0
    peak = 0
    lock = threading.Lock()

    def fake(path: str, tracker: Any = None) -> afp.AudioFingerprint:
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
            calls.append(path)
        time.sleep(0.01)
        with lock:
            active -= 1
        if path.endswith("t007.mp3"):
            raise afp.FingerprintError("ffmpeg exit 1: Invalid data")
        return prints[path]

    cache = tmp_path / "fp.db"
    job: dict[str, Any] = {"status": "running"}
    asyncio.run(ds.run_scan("j1", job, paths, workers=3, cache_path=cache, fingerprint_fn=fake))
    assert job["status"] == "done", job.get("error")
    assert (job["total"], job["done"], job["cached"], job["failed"]) == (8, 8, 0, 1)
    assert 1 < peak <= 3
    assert len(job["groups"]) == 1
    group = job["groups"][0]
    assert group["match_class"] == ds.KIND_ENCODE
    assert sorted(Path(m["path"]).name for m in group["members"]) == [
        "t000.mp3",
        "t001.mp3",
        "t002.mp3",
    ]

    calls.clear()
    job2: dict[str, Any] = {"status": "running"}
    asyncio.run(ds.run_scan("j2", job2, paths, workers=3, cache_path=cache, fingerprint_fn=fake))
    assert calls == [], "warm scan must not fingerprint again (failures are cached too)"
    assert (job2["cached"], job2["failed"]) == (8, 1)
    assert job2["groups"] == job["groups"]

    os.utime(paths[3], ns=(1, 1))
    job3: dict[str, Any] = {"status": "running"}
    asyncio.run(ds.run_scan("j3", job3, paths, workers=3, cache_path=cache, fingerprint_fn=fake))
    assert calls == [paths[3]], "a touched file is fingerprinted again"


@pytest.mark.parametrize("n", [1, 3])
def test_run_scan_without_duplicates_is_done_with_no_groups(tmp_path: Path, n: int) -> None:
    paths = _files(tmp_path, n)
    prints = {p: make_fp(music_like(40, 70 + i), 200.0) for i, p in enumerate(paths)}
    job: dict[str, Any] = {"status": "running"}
    asyncio.run(
        ds.run_scan(
            "n1",
            job,
            paths,
            workers=2,
            cache_path=tmp_path / "fp.db",
            fingerprint_fn=lambda p, tracker=None: prints[p],
        )
    )
    assert job["status"] == "done", job.get("error")
    assert job["groups"] == []
    assert (job["done"], job["failed"]) == (n, 0)


def test_run_scan_transient_errors_are_not_cached(tmp_path: Path) -> None:
    paths = _files(tmp_path, 2)
    prints = _fake_prints(_files(tmp_path, 3))

    def flaky(path: str, tracker: Any = None) -> afp.AudioFingerprint:
        raise afp.FingerprintError("ffmpeg timed out after 60 s", transient=True)

    cache = tmp_path / "fp.db"
    job: dict[str, Any] = {}
    asyncio.run(ds.run_scan("t1", job, paths, workers=2, cache_path=cache, fingerprint_fn=flaky))
    assert job["status"] == "done" and job["failed"] == 2
    job2: dict[str, Any] = {}
    asyncio.run(
        ds.run_scan(
            "t2",
            job2,
            paths,
            workers=2,
            cache_path=cache,
            fingerprint_fn=lambda p, tracker=None: prints[p],
        )
    )
    assert job2["cached"] == 0 and job2["failed"] == 0


def test_failure_of_a_file_gone_since_the_index_is_not_cached(tmp_path: Path) -> None:
    """Moved away between the index stat and its decode (drive unplugged, converter swap).

    The error row used to stay for good: the file was 'unreadable' in every later
    scan until its mtime changed. Whatever ffmpeg said, the re-stat decides.
    """
    paths = _files(tmp_path, 3)
    prints = _fake_prints(paths)
    away = tmp_path / "away.mp3"

    def vanishing(path: str, tracker: Any = None) -> afp.AudioFingerprint:
        if path == paths[1]:
            os.replace(path, away)
            raise afp.FingerprintError("ffmpeg exit 1: Invalid data found when processing input")
        return prints[path]

    cache = tmp_path / "fp.db"
    job: dict[str, Any] = {}
    asyncio.run(
        ds.run_scan("v1", job, paths, workers=1, cache_path=cache, fingerprint_fn=vanishing)
    )
    assert job["status"] == "done" and job["failed"] == 1
    os.replace(away, paths[1])  # back unchanged: same size and mtime

    calls: list[str] = []

    def fine(path: str, tracker: Any = None) -> afp.AudioFingerprint:
        calls.append(path)
        return prints[path]

    job2: dict[str, Any] = {}
    asyncio.run(ds.run_scan("v2", job2, paths, workers=1, cache_path=cache, fingerprint_fn=fine))
    assert calls == [paths[1]], "decoded again, not served as a cached failure"
    assert (job2["cached"], job2["failed"]) == (2, 0)
    assert len(job2["groups"]) == 1


def test_run_scan_missing_decoder_fails_the_scan(tmp_path: Path) -> None:
    paths = _files(tmp_path, 5)

    def missing(path: str, tracker: Any = None) -> afp.AudioFingerprint:
        raise afp.DecoderUnavailable("ffmpeg not startable (ffmpeg): [WinError 2]")

    cache = tmp_path / "fp.db"
    job: dict[str, Any] = {}
    asyncio.run(ds.run_scan("m1", job, paths, workers=2, cache_path=cache, fingerprint_fn=missing))
    assert job["status"] == "error"
    assert "ffmpeg not startable" in job["error"]
    assert ds.FingerprintCache(cache).lookup(ds.stat_paths(paths)) == {}


def test_cancel_mid_scan_stops_quickly_and_keeps_finished_prints(tmp_path: Path) -> None:
    paths = _files(tmp_path, 40)
    prints = _fake_prints(paths)
    calls: list[str] = []
    cancelled = threading.Event()

    def gated(path: str, tracker: Any = None) -> afp.AudioFingerprint:
        calls.append(path)
        if len(calls) > 8:  # from the ninth on, a decode lasts until the cancel
            cancelled.wait(60)
        return prints[path]

    cache = tmp_path / "fp.db"
    job: dict[str, Any] = {"status": "running"}

    async def scenario() -> None:
        task = asyncio.create_task(
            ds.run_scan("c1", job, paths, workers=2, cache_path=cache, fingerprint_fn=gated)
        )
        while job.get("done", 0) < 6:
            await asyncio.sleep(0.01)
        assert ds.request_cancel("c1")
        cancelled.set()
        await task

    asyncio.run(scenario())
    assert job["status"] == "cancelled"
    assert 6 <= job["done"] < 40
    assert len(calls) <= 10, "no decode starts after the cancel"
    assert "groups" not in job
    assert not ds.request_cancel("c1"), "finished scans are no longer cancellable"
    cached = ds.FingerprintCache(cache).lookup(ds.stat_paths(paths))
    assert 6 <= len(cached) <= job["done"]


def test_cancel_requested_while_queued_stops_before_any_decode(tmp_path: Path) -> None:
    paths = _files(tmp_path, 5)
    calls: list[str] = []

    def fake(path: str, tracker: Any = None) -> afp.AudioFingerprint:
        calls.append(path)
        return make_fp(music_like(10, 1))

    job: dict[str, Any] = {"status": "running", "cancel_requested": True}
    asyncio.run(
        ds.run_scan("q1", job, paths, workers=2, cache_path=tmp_path / "fp.db", fingerprint_fn=fake)
    )
    assert job["status"] == "cancelled"
    assert calls == []


#: A hung decode outlasts the longest wait for its scan: a scan that waits for the decode is
#: caught however slow the PC is.
HANG_S = 60
SCAN_END_S = 30


def _hung_decoder(release: threading.Event, started: threading.Event) -> ds.FingerprintFn:
    """A decode stuck before ffmpeg runs: CreateProcess on a hung MSIX alias never returns,
    so neither ffmpeg's timeout nor ScanControl.cancel() (no process to kill) reaches it."""

    def hung(path: str, tracker: Any = None) -> afp.AudioFingerprint:
        started.set()
        release.wait(HANG_S)
        raise afp.FingerprintError("released", transient=True)

    return hung


def test_cancel_ends_the_scan_while_a_decode_hangs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ds, "CANCEL_POLL_S", 0.02)
    paths = _files(tmp_path, 4)
    release, started = threading.Event(), threading.Event()
    job: dict[str, Any] = {"status": "running"}

    async def scenario() -> None:
        task = asyncio.create_task(
            ds.run_scan(
                "h1",
                job,
                paths,
                workers=2,
                cache_path=tmp_path / "fp.db",
                fingerprint_fn=_hung_decoder(release, started),
            )
        )
        assert await asyncio.to_thread(started.wait, SCAN_END_S)
        assert job["status"] == "running" and job["phase"] == "fingerprint"
        assert ds.request_cancel("h1")
        await asyncio.wait_for(task, timeout=SCAN_END_S)
        release.set()  # late results land while the loop is still alive
        await asyncio.sleep(0.1)

    try:
        asyncio.run(scenario())
    finally:
        release.set()
    assert job["status"] == "cancelled"


def test_a_decode_that_never_returns_fails_the_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ds, "CANCEL_POLL_S", 0.02)
    monkeypatch.setattr(ds, "DECODE_STALL_S", 0.3)
    paths = _files(tmp_path, 4)
    release, started = threading.Event(), threading.Event()
    job: dict[str, Any] = {"status": "running"}

    async def scenario() -> None:
        await asyncio.wait_for(
            ds.run_scan(
                "h2",
                job,
                paths,
                workers=2,
                cache_path=tmp_path / "fp.db",
                fingerprint_fn=_hung_decoder(release, started),
            ),
            timeout=SCAN_END_S,
        )
        release.set()
        await asyncio.sleep(0.1)

    try:
        asyncio.run(scenario())
    finally:
        release.set()
    assert job["status"] == "error"
    assert "did not finish" in job["error"] and "ffmpeg path" in job["error"]
    assert not ds.request_cancel("h2"), "the failed scan no longer counts as running"


def test_scan_control_kills_registered_processes() -> None:
    class FakeProc:
        pid = 1

        def __init__(self) -> None:
            self.killed = 0

        def kill(self) -> None:
            self.killed += 1

    ctl = ds.ScanControl()
    running = FakeProc()
    ctl.add(running)  # type: ignore[arg-type]
    ctl.cancel()
    assert running.killed == 1 and ctl.is_cancelled()
    late = FakeProc()
    ctl.add(late)  # type: ignore[arg-type]
    assert late.killed == 1, "a process started after cancel is killed at once"
