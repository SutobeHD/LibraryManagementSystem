#!/usr/bin/env python3
"""Time the name + length matching of the upgrade finder (dev tool, < 1 minute).

Pairs library tracks with an index of made-up folder files, the most one scan reads
(``upgrades.MAX_FILES``): 500 tracks, then the whole library as if every track were C/D
(the worst case). No audio file is opened, the track paths are replaced: names and lengths
are all it uses.

    python scripts/dev/measure_upgrade_matching.py <copy of master.db> [--files 50000] [--seed 7]

Every library track is once in the index under its own name and length, the rest are other
versions, other lengths and invented names. Prints one JSON object; ``found_self`` counts
the tracks whose own name was paired.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

_VERSIONS = ("Extended Mix", "Radio Edit", "Dub Mix", "VIP", "Live", "Someone Remix")
_WORDS = [
    "night",
    "solar",
    "echo",
    "drift",
    "raw",
    "signal",
    "deep",
    "velvet",
    "motion",
    "acid",
    "temple",
    "ghost",
    "line",
]


def _index(tracks: list[dict[str, Any]], count: int, seed: int) -> list[tuple[str, str, float]]:
    """(title, artist, seconds) of the files: the tracks themselves, then made-up ones."""
    rng = random.Random(seed)
    out = [(t["Title"] or "", t["Artist"] or "", float(t["TotalTime"] or 0)) for t in tracks][
        :count
    ]
    real = list(out)
    while len(out) < count:
        kind = rng.randrange(3)
        title, artist, length = rng.choice(real)
        if kind == 0:
            title = f"{title} ({rng.choice(_VERSIONS)})"
        elif kind == 1:
            length += rng.uniform(5, 120)
        else:
            title, artist = " ".join(rng.choices(_WORDS, k=3)), " ".join(rng.choices(_WORDS, k=2))
        out.append((title, artist, length))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("master_db", type=Path)
    ap.add_argument("--files", type=int, default=50_000)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()
    if not args.master_db.is_file():
        ap.error(f"no such file: {args.master_db}")

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        os.environ["LMS_QUALITY_DB"] = str(Path(tmp) / "quality_audit.db")  # never the real store
        from app.live_database import LiveRekordboxDB
        from app.quality_audit import upgrade_match, upgrades

        db = LiveRekordboxDB(str(args.master_db))
        db.load()
        # Paths that lead nowhere: no drive is touched, and a missing file counts as D.
        tracks = [
            {**t, "path": str(Path(tmp) / f"{i}{Path(t['path']).suffix}")}
            for i, t in enumerate(db.tracks.values())
            if ":" not in t["path"][2:]  # streams have no file
        ]
        targets, _ = upgrades.weak_tracks(tracks)
        names = _index(tracks, args.files, args.seed)
        t0 = time.perf_counter()
        files = [
            upgrades.AudioFile(
                str(Path(tmp) / "folder" / f"{i}.flac"), t, a, upgrade_match.parse(t, a), s or None
            )
            for i, (t, a, s) in enumerate(names)
        ]
        t1 = time.perf_counter()
        result = {
            "library_tracks": len(tracks),
            "files": len(files),
            "parse_s": round(t1 - t0, 2),
            "runs": [],
        }
        for count in (min(500, len(targets)), len(targets)):
            some = targets[:: max(1, len(targets) // count)][:count]
            t2 = time.perf_counter()
            pairs = upgrades.pair(some, files)
            result["runs"].append(
                {
                    "targets": count,
                    "pair_s": round(time.perf_counter() - t2, 2),
                    "pairs": pairs,
                    "found_self": sum(
                        any((f.title, f.artist) == (t.title, t.artist) for f, _ in t.matches)
                        for t in some
                    ),
                }
            )
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
