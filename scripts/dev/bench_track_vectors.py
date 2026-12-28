"""Speed of the sound vectors on synthetic audio (about half a minute).

    python scripts/dev/bench_track_vectors.py [--rows 50000]

Prints the time ``compute_track_vector`` takes for a 5-minute track and a 60-minute mix with
its extra memory, one ``put``, and ``bulk_load`` over ``--rows`` rows. Works in its own
temporary folder: neither the real vector store nor the library is opened.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


def _track(minutes: float) -> np.ndarray:
    from app.track_vector_builder import SAMPLE_RATE

    n = int(minutes * 60 * SAMPLE_RATE)
    beat = SAMPLE_RATE // 2
    hit = np.exp(-12.0 * np.arange(beat) / SAMPLE_RATE).astype(np.float32)
    noise = np.random.default_rng(0).standard_normal(n, dtype=np.float32)
    return 0.1 * noise * np.resize(hit, n)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--rows", type=int, default=50_000)
    rows = parser.parse_args().rows

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        # Both must be set before app code runs: the defaults lie in the user's data folder.
        os.environ["LMS_TRACK_VECTORS_DB"] = str(Path(tmp) / "vectors.db")
        os.environ.setdefault("NUMBA_CACHE_DIR", str(Path(tmp) / "numba"))
        from app import track_vector_builder as tvb
        from app import track_vector_store as tvs

        sr = tvb.SAMPLE_RATE
        tvb.compute_track_vector(_track(0.2), sr, lufs=-10.0)  # imports and filter banks
        for minutes in (5, 60):
            y = _track(minutes)
            times = []
            for _ in range(3 if minutes == 5 else 1):  # the best run: other programs only add time
                started = time.perf_counter()
                slices = tvb.compute_track_vector(y, sr, lufs=-10.0)
                times.append(time.perf_counter() - started)
            tracemalloc.start()
            tvb.compute_track_vector(y, sr, lufs=-10.0)
            peak = tracemalloc.get_traced_memory()[1]
            tracemalloc.stop()
            print(
                f"compute {minutes:>2} min: {min(times):.2f} s, "
                f"+{peak / 2**20:.0f} MB on {y.nbytes / 2**20:.0f} MB of audio"
            )

        for i in range(100):
            (Path(tmp) / f"{i}.wav").touch()
        started = time.perf_counter()
        for i in range(100):
            tvs.put(Path(tmp) / f"{i}.wav", slices)
        print(f"put: {(time.perf_counter() - started) * 10:.1f} ms per track")

        conn = sqlite3.connect(tvs.db_path())
        with conn:
            conn.execute(
                "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < ?) "
                "INSERT INTO track_vectors SELECT 'x' || i, size, mtime_ns, mfcc_blob, "
                "chroma_blob, spectral_blob, dynamics_blob, vector_version, computed_at "
                "FROM n, (SELECT * FROM track_vectors LIMIT 1)",
                (rows - 100,),
            )
        conn.close()
        started = time.perf_counter()
        table = tvs.bulk_load()
        took = time.perf_counter() - started
        size = tvs.db_path().stat().st_size / 2**20
        print(f"bulk_load: {len(table.paths)} rows in {took * 1000:.0f} ms, file {size:.0f} MB")


if __name__ == "__main__":
    main()
