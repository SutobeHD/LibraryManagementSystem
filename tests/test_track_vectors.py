"""Sound vectors for "similar tracks": builder, store and the hook in run_full_analysis."""

from __future__ import annotations

import json
import multiprocessing
import sqlite3
import sys
import threading
import tracemalloc
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pytest

from app import track_vector_builder as tvb
from app import track_vector_store as tvs

pytest.importorskip("librosa")
sf = pytest.importorskip("soundfile")

SR = tvb.SAMPLE_RATE


@pytest.fixture(autouse=True)
def vector_db(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "db" / "vectors.db"
    monkeypatch.setenv(tvs.ENV_DB_PATH, str(path))
    return path


def _song(seconds: float, root_hz: float = 220.0, noise: float = 0.02, seed: int = 1) -> np.ndarray:
    """A chord with a noisy hit twice a second."""
    t = np.arange(int(seconds * SR)) / SR
    chord = sum(np.sin(2 * np.pi * root_hz * r * t) for r in (1.0, 1.25, 1.5))
    hits = np.exp(-12.0 * (t % 0.5)) * np.random.default_rng(seed).standard_normal(len(t))
    return (0.1 * chord + (0.1 + noise) * hits).astype(np.float32)


def _vector(y: np.ndarray, lufs: float = -12.0, channels: int = 2) -> dict[str, np.ndarray]:
    return tvb.compute_track_vector(y, SR, lufs=lufs, channels=channels)


def _slices(value: float = 1.0) -> dict[str, np.ndarray]:
    return {n: np.full(d, value, dtype=np.float32) for n, d in tvb.SLICE_DIMS.items()}


def _assert_same(a: dict[str, np.ndarray], b: dict[str, np.ndarray], rtol: float = 0.0) -> None:
    assert list(a) == list(b)
    for name in a:
        np.testing.assert_allclose(a[name], b[name], rtol=rtol, atol=rtol, err_msg=name)


# --- builder -----------------------------------------------------------------


def test_four_named_float32_slices_with_plausible_values():
    y = _song(8.0)
    before = y.copy()
    v = _vector(y)

    assert {n: a.shape for n, a in v.items()} == {n: (d,) for n, d in tvb.SLICE_DIMS.items()}
    assert sum(tvb.SLICE_DIMS.values()) == 46
    assert all(a.dtype == np.float32 and np.isfinite(a).all() for a in v.values())
    # A3 / C#4 / E4: exactly these three pitch classes lead.
    assert set(np.argsort(v["chroma"])[-3:]) == {9, 1, 4}
    centroid, rolloff, bandwidth, flatness_db = v["spectral"]
    assert 100 < centroid < rolloff < tvb.MAX_HZ
    assert bandwidth > 0 > flatness_db
    lufs, crest_db, spread_db, rise_db = v["dynamics"]
    assert lufs == -12.0
    assert crest_db > 3 and spread_db > 0 and rise_db > 0
    np.testing.assert_array_equal(y, before)


def test_dynamics_follow_the_sound():
    t = np.arange(8 * SR) / SR
    steady = (0.3 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    v = _vector(steady)["dynamics"]
    assert v[1] == pytest.approx(3.01, abs=0.05)  # crest factor of a sine
    assert v[2] == pytest.approx(0.0, abs=0.05)
    assert v[3] < 0.5 * _vector(_song(8.0))["dynamics"][3]


def test_silence_around_the_track_does_not_count():
    y = _song(8.0)
    pad = np.zeros(100 * tvb._HOP, dtype=np.float32)
    a, b = _vector(y), _vector(np.concatenate([pad, y, pad]))
    # Only the frames across the two hard edges differ. Counted in, the silence (more than half
    # of the file) would move the first coefficient by hundreds. The spread half of the mfcc
    # slice is left out: one hard cut shows there in a file this short.
    a["mfcc"], b["mfcc"] = a["mfcc"][:13], b["mfcc"][:13]
    for name in tvb.SLICE_DIMS:
        np.testing.assert_allclose(a[name], b[name], rtol=0.07, atol=1.5, err_msg=name)


def test_block_size_does_not_change_the_vector(monkeypatch):
    y = _song(12.0)
    whole = _vector(y)
    monkeypatch.setattr(tvb, "_BLOCK_FRAMES", 50)
    _assert_same(_vector(y), whole, rtol=1e-4)


def test_a_long_mix_needs_little_extra_memory():
    """Less than what the audio itself takes: no copy of the whole signal."""
    y = np.tile(_song(30.0), 40)
    _vector(y[: 10 * SR])
    tracemalloc.start()
    try:
        _vector(y)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 0.75 * y.nbytes


def test_a_lossy_top_cut_keeps_the_timbre():
    """The band above MAX_HZ is what an MP3 loses: it must not move the timbre slices."""
    y = _song(8.0)
    spectrum = np.fft.rfft(y)
    spectrum[np.fft.rfftfreq(len(y), 1 / SR) > 15500] = 0
    cut = np.fft.irfft(spectrum, len(y)).astype(np.float32)
    a, b = _vector(y), _vector(cut)
    for name in ("mfcc", "chroma", "spectral"):
        np.testing.assert_allclose(a[name], b[name], rtol=0.01, atol=0.05, err_msg=name)


@pytest.mark.parametrize("bad", [np.nan, np.inf, -np.inf])
def test_nan_and_inf_samples_give_no_vector(bad):
    y = _song(5.0)
    y[1000] = bad
    with pytest.raises(tvb.VectorUnavailableError, match="NaN or infinite samples"):
        _vector(y)


@pytest.mark.parametrize(
    ("y", "reason"),
    [
        (np.zeros(0, dtype=np.float32), "too short"),
        (_song(0.05), "too short"),
        (_song(2.0), "audible sound"),
        (np.zeros(10 * SR, dtype=np.float32), "0.0 s of audible sound"),
        (np.full(10 * SR, 1e-6, dtype=np.float32), "0.0 s of audible sound"),
        (np.concatenate([_song(1.0), np.zeros(10 * SR, dtype=np.float32)]), "audible sound"),
    ],
    ids=["empty", "below-one-frame", "2s", "silence", "hiss-floor", "1s-then-silence"],
)
def test_no_vector_without_enough_sound(y, reason):
    with pytest.raises(tvb.VectorUnavailableError, match=reason):
        _vector(y)


@pytest.mark.parametrize("lufs", [-100.0, float("nan"), float("-inf")])
def test_no_vector_when_loudness_was_not_measured(lufs):
    with pytest.raises(tvb.VectorUnavailableError, match="loudness"):
        _vector(_song(5.0), lufs=lufs)


def test_wrong_rate_or_shape_is_a_programming_error():
    y = _song(4.0)
    with pytest.raises(ValueError, match="22050"):
        tvb.compute_track_vector(y, 22050, lufs=-10.0)
    with pytest.raises(ValueError, match="mono"):
        tvb.compute_track_vector(np.stack([y, y]), SR, lufs=-10.0)


# --- store -------------------------------------------------------------------


@pytest.fixture
def audio(tmp_path) -> Path:
    p = tmp_path / "a.wav"
    p.write_bytes(b"0123456789")
    return p


def test_put_get_replace_delete(audio):
    assert tvs.get(audio) is None
    first = _vector(_song(5.0))
    tvs.put(audio, first)
    row = tvs.get(audio)
    assert row is not None
    _assert_same(row["slices"], first)
    assert row["size"] == 10 and row["mtime_ns"] == audio.stat().st_mtime_ns
    assert row["computed_at"] > 0

    tvs.put(audio, _slices(2.0))
    assert tvs.bulk_load().paths == [tvs.path_key(audio)]
    _assert_same(tvs.get(audio)["slices"], _slices(2.0))

    assert tvs.delete(audio) is True
    assert tvs.delete(audio) is False
    assert tvs.get(audio) is None


def test_store_uses_wal_and_the_pinned_file(audio, vector_db):
    tvs.put(audio, _slices())
    assert vector_db.is_file()
    with sqlite3.connect(vector_db) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    conn.close()


def test_another_vector_version_is_not_served(audio):
    tvs.put(audio, _slices(), version=tvb.VECTOR_VERSION)
    newer = tvb.VECTOR_VERSION + 1
    assert tvs.get(audio, version=newer) is None
    assert tvs.bulk_load(version=newer).paths == []
    tvs.put(audio, _slices(3.0), version=newer)
    assert tvs.get(audio, version=tvb.VECTOR_VERSION) is None
    assert tvs.bulk_load(version=newer).paths == [tvs.path_key(audio)]


def test_bulk_load_stacks_one_matrix_per_slice(tmp_path):
    for i in range(3):
        p = tmp_path / f"{i}.wav"
        p.touch()
        tvs.put(p, _slices(float(i)))
    table = tvs.bulk_load()
    assert table.paths == [tvs.path_key(tmp_path / f"{i}.wav") for i in range(3)]
    for name, dim in tvb.SLICE_DIMS.items():
        assert table.slices[name].shape == (3, dim)
        assert table.slices[name].dtype == np.float32
        np.testing.assert_array_equal(table.slices[name][:, 0], [0, 1, 2])


def test_bulk_load_of_an_empty_store_keeps_the_shapes():
    table = tvs.bulk_load()
    assert table.paths == []
    assert {n: m.shape for n, m in table.slices.items()} == {
        n: (0, d) for n, d in tvb.SLICE_DIMS.items()
    }


def test_damaged_row_is_left_out(audio, tmp_path, vector_db, caplog):
    other = tmp_path / "b.wav"
    other.touch()
    tvs.put(audio, _slices())
    tvs.put(other, _slices())
    conn = sqlite3.connect(vector_db)
    with conn:
        conn.execute(
            "UPDATE track_vectors SET chroma_blob = x'00' WHERE path = ?", (tvs.path_key(audio),)
        )
    conn.close()
    assert tvs.get(audio) is None
    assert tvs.bulk_load().paths == [tvs.path_key(other)]
    assert "damaged_rows=1" in caplog.text


def test_put_refuses_wrong_slices(audio):
    bad_value, bad_shape, missing = _slices(), _slices(), _slices()
    bad_value["mfcc"][3] = np.nan
    bad_shape["chroma"] = np.zeros(11, dtype=np.float32)
    del missing["dynamics"]
    for slices in (bad_value, bad_shape, missing):
        with pytest.raises(ValueError, match="slice"):
            tvs.put(audio, slices)
    assert tvs.bulk_load().paths == []


def test_parallel_writers_lose_nothing(tmp_path):
    """Analysis = worker processes, server = threads, all on one file that is still absent."""
    files = [tmp_path / f"{i}.wav" for i in range(60)]
    for f in files:
        f.touch()
    ctx = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(3, mp_context=ctx) as procs, ThreadPoolExecutor(6) as threads:
        jobs = [
            (procs if i % 2 else threads).submit(tvs.put, f, _slices(float(i)))
            for i, f in enumerate(files)
        ]
        for job in jobs:
            job.result()
    table = tvs.bulk_load()
    stored = dict(zip(table.paths, table.slices["mfcc"][:, 0], strict=True))
    assert stored == {tvs.path_key(f): float(i) for i, f in enumerate(files)}


def test_first_use_waits_for_a_locked_new_file(audio, vector_db):
    """SQLite's busy timeout does not cover the switch to WAL: another worker's first write
    must delay ours, not fail it."""
    vector_db.parent.mkdir()
    other = sqlite3.connect(vector_db, isolation_level=None, check_same_thread=False)
    other.execute("BEGIN EXCLUSIVE")
    other.execute("CREATE TABLE t(x)")
    release = threading.Timer(0.5, lambda: other.execute("COMMIT"))
    release.start()
    try:
        tvs.put(audio, _slices())
    finally:
        release.join()
        other.close()
    assert tvs.get(audio) is not None


# --- hook in the analysis ----------------------------------------------------


@pytest.fixture
def analyse(tmp_path, monkeypatch):
    from app import analysis_cache, analysis_engine

    cache = analysis_cache.AnalysisCache(str(tmp_path / "cache"))
    monkeypatch.setattr(analysis_cache, "_default_cache", cache)

    def run(path: Path, **kw):
        cache.clear()
        return analysis_engine.run_full_analysis(str(path), **kw)

    return run


def test_analysis_stores_the_vector_and_mono_equals_stereo(analyse, tmp_path):
    y = _song(8.0)
    mono, stereo = tmp_path / "mono.wav", tmp_path / "stereo.wav"
    sf.write(mono, y, SR, subtype="FLOAT")
    sf.write(stereo, np.stack([y, y], axis=1), SR, subtype="FLOAT")

    results = {p: analyse(p) for p in (mono, stereo)}
    assert [r["channels"] for r in results.values()] == [1, 2]
    rows = [tvs.get(p)["slices"] for p in (mono, stereo)]
    assert rows[1]["dynamics"][0] == pytest.approx(results[stereo]["lufs"])
    for name in tvb.SLICE_DIMS:
        np.testing.assert_allclose(rows[0][name], rows[1][name], atol=0.02, err_msg=name)


def test_partial_and_uncached_runs_store_nothing(analyse, tmp_path):
    p = tmp_path / "a.wav"
    sf.write(p, _song(6.0), SR)
    assert analyse(p, use_cache=False)["status"] == "ok"
    assert analyse(p, duration_cap_arg=4.0)["status"] == "ok"
    assert tvs.bulk_load().paths == []


def test_a_cached_result_brings_no_vector_until_a_deeper_run(analyse, tmp_path):
    """The gap the backfill has to close: a repeated analysis never adds a missing vector."""
    from app.analysis_engine import run_full_analysis

    p = tmp_path / "a.wav"
    sf.write(p, _song(6.0), SR)
    analyse(p, depth="rekordbox")
    tvs.delete(p)
    assert run_full_analysis(str(p), depth="rekordbox")["cache_hit"] is True
    assert tvs.get(p) is None
    assert run_full_analysis(str(p), depth="high")["cache_hit"] is False
    assert tvs.get(p) is not None


@pytest.mark.parametrize("broken", ["compute", "store"])
def test_a_failing_vector_never_changes_the_analysis(
    analyse, tmp_path, monkeypatch, caplog, broken
):
    p = tmp_path / "a.wav"
    sf.write(p, _song(6.0), SR)
    good = analyse(p)
    assert tvs.get(p) is not None

    def boom(*_a, **_kw):
        raise MemoryError("boom")

    if broken == "compute":
        monkeypatch.setattr(tvb, "compute_track_vector", boom)
    else:
        monkeypatch.setattr(tvs, "put", boom)
    bad = analyse(p)
    assert bad["status"] == "ok"
    assert json.dumps(bad, default=repr) == json.dumps(good, default=repr)
    assert "vector_extraction_failed file=a.wav err=MemoryError" in caplog.text
    assert str(tmp_path) not in "".join(
        r.getMessage() for r in caplog.records if "vector_extraction_failed" in r.getMessage()
    )


def test_an_unloadable_vector_module_never_breaks_the_analysis(
    analyse, tmp_path, monkeypatch, caplog
):
    p = tmp_path / "a.wav"
    sf.write(p, _song(6.0), SR)
    monkeypatch.setitem(sys.modules, "app.track_vector_builder", None)
    assert analyse(p)["status"] == "ok"
    assert "op=vector_extraction_failed err=ModuleNotFoundError" in caplog.text


def test_a_file_that_became_silent_loses_its_old_vector(analyse, tmp_path):
    p = tmp_path / "a.wav"
    sf.write(p, _song(6.0), SR)
    analyse(p)
    assert tvs.get(p) is not None
    sf.write(p, np.zeros(6 * SR, dtype=np.float32), SR)
    analyse(p)
    assert tvs.get(p) is None
