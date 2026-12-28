"""Measure the local recommender on a synthetic library (default 50 000 tracks).

Usage: ``python scripts/dev/recommender_bench.py [tracks] [seeds]``

Prints median and P95 for the two parts of one request: reading the library rows into
features, and ranking them. No real library, no audio and no network are touched.
"""

from __future__ import annotations

import random
import statistics
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.recommender import Recommender, build_features

GENRES = ("Techno", "Hard Techno", "House", "Trance", "Drum & Bass", "", "")
TAGS = tuple(str(i) for i in range(20))


def synthetic_library(count: int) -> dict[str, dict[str, Any]]:
    rng = random.Random(1)
    return {
        str(i): {
            "Title": f"Track {i}",
            "Artist": f"Artist {i % 900}",
            "BPM": round(rng.gauss(138, 12), 2),
            "Key": f"{rng.randint(1, 12)}{rng.choice('AB')}",
            "Genre": rng.choice(GENRES),
            "TagIDs": rng.sample(TAGS, rng.randint(0, 4)),
            "path": f"C:/music/{i}.mp3",
        }
        for i in range(count)
    }


def line(name: str, values: list[float]) -> str:
    p95 = statistics.quantiles(values, n=20)[-1]
    return f"{name:<10} median {statistics.median(values):7.1f} ms   P95 {p95:7.1f} ms"


def main() -> None:
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 50_000
    seeds = int(sys.argv[2]) if len(sys.argv) > 2 else 30
    rows = synthetic_library(count)
    build: list[float] = []
    rank: list[float] = []
    for tid in random.Random(2).sample(sorted(rows), seeds):
        start = time.perf_counter()
        rec = Recommender(build_features(rows))
        middle = time.perf_counter()
        rec.local(tid)
        end = time.perf_counter()
        build.append((middle - start) * 1000)
        rank.append((end - middle) * 1000)
    print(f"{count} tracks, {seeds} seeds")
    print(line("features", build))
    print(line("ranking", rank))
    print(line("request", [a + b for a, b in zip(build, rank, strict=True)]))


if __name__ == "__main__":
    main()
