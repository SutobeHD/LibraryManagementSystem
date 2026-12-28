"""Time ``find_similar`` on synthetic tracks: ``python scripts/dev/bench_similar_tracks.py [tracks]``.

Cold: open the vector store, load and standardise every vector, first query. Warm: queries
for different seeds with the index in memory, as the route runs them (without HTTP). The
random library loses more than half of its tracks to the default filters. Everything lives
in a temporary folder.
"""

from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app import recommender_similar as rs
from app import track_vector_store as tvs
from app.track_vector_builder import SLICE_DIMS, VECTOR_VERSION

SEEDS = 200
CLUSTERS = 200  # random vectors without groups would have no near neighbours at all


def fill(tracks: int, rng: np.random.Generator) -> dict[str, dict]:
    """Rows for the store (one transaction, no files) and the matching library."""
    centres = {n: rng.standard_normal((CLUSTERS, d)) for n, d in SLICE_DIMS.items()}
    group = rng.integers(CLUSTERS, size=tracks)
    blobs = [
        (centres[n][group] + 0.7 * rng.standard_normal((tracks, d))).astype("<f4")
        for n, d in SLICE_DIMS.items()
    ]
    paths = [str(Path(tempfile.gettempdir()) / "bench" / f"{i}.wav") for i in range(tracks)]
    tvs.revision()  # creates the tables
    with sqlite3.connect(tvs.db_path()) as conn:
        conn.executemany(
            "INSERT INTO track_vectors VALUES (?,1,1,?,?,?,?,?,1)",
            (
                (tvs.path_key(p), *(b[i].tobytes() for b in blobs), VECTOR_VERSION)
                for i, p in enumerate(paths)
            ),
        )
    conn.close()
    keys = [f"{h}{m}" for h in range(1, 13) for m in "AB"]
    bpm, length = rng.normal(128, 12, tracks), rng.normal(320, 90, tracks)
    return {
        str(i): {
            "Title": f"Track {i}",
            "Artist": f"Artist {rng.integers(tracks // 8)}",
            "BPM": round(float(bpm[i]), 2),
            "TotalTime": int(max(60, length[i])),
            "Key": keys[rng.integers(24)],
            "Genre": f"Genre {rng.integers(12)}",
            "TagIDs": [str(t) for t in rng.integers(20, size=2)],
            "path": p,
        }
        for i, p in enumerate(paths)
    }


def main() -> None:
    tracks = int(sys.argv[1]) if len(sys.argv) > 1 else 50_000
    rng = np.random.default_rng(1)
    with tempfile.TemporaryDirectory() as folder:
        os.environ[tvs.ENV_DB_PATH] = str(Path(folder) / "vectors.db")
        library = fill(tracks, rng)

        start = time.perf_counter()
        index = rs.load_index()
        loaded = time.perf_counter()
        rs.find_similar("0", library, index)
        print(
            f"{tracks} tracks, cold: {(time.perf_counter() - start) * 1000:.0f} ms "
            f"(load {(loaded - start) * 1000:.0f} ms)"
        )

        for name, filters in (
            ("default filters", rs.Filters()),
            ("no filters", rs.Filters(None, None, same_artist=False)),
            ("every track filtered out", rs.Filters(playlist_mates=library.keys())),
        ):
            times, hits = [], 0
            for seed in rng.integers(tracks, size=SEEDS if "every" not in name else 20):
                start = time.perf_counter()
                result = rs.find_similar(str(seed), library, rs.load_index(), filters=filters)
                times.append((time.perf_counter() - start) * 1000)
                hits += len(result.rows)
            p50, p95 = np.percentile(times, [50, 95])
            print(
                f"warm, {name}: median {p50:.0f} ms, P95 {p95:.0f} ms, {hits / len(times):.0f} hits"
            )

        rejected = np.mean(
            [
                rs._Skip(
                    rs.recommender.build_features({"0": library["0"]})[0],
                    library["0"],
                    rs.Filters(),
                )(t, row)
                for t, row in library.items()
            ]
        )
        print(f"default filters reject {rejected:.0%} (seed 0)")


if __name__ == "__main__":
    main()
