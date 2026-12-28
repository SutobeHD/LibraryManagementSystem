"""How many tracks of a library already have a longer version in it, and how fast is that?

Reads a library COPY given with ``--appdata`` (the folder that holds ``Pioneer``) and
prints counts, timings and, with ``--list``, every hit for reading by eye. Without
``--appdata`` it times a synthetic library. Never goes online, writes nothing itself.

    python scripts/dev/extended_finder_survey.py --appdata tmp/kl/appdata --list
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


def synthetic(count: int) -> list[dict[str, Any]]:
    """Every fourth title comes as short and extended version."""
    tracks = []
    for i in range(count):
        extended = i % 4 == 1
        number = i - 1 if extended else i
        title = f"Night Drive {number}" + (" (Extended Mix)" if extended else "")
        length = 360.0 if extended else 190.0
        tracks.append(
            {"ID": str(i), "Title": title, "Artist": f"Artist {number % 700}", "TotalTime": length}
        )
    return tracks


def from_copy(appdata: Path) -> list[dict[str, Any]]:
    """Load the copy. The real folder is refused."""
    real = os.environ.get("APPDATA")
    if real and appdata.resolve() == Path(real).resolve():
        raise SystemExit("That is the real AppData folder. Give a copy.")
    os.environ["APPDATA"] = str(appdata.resolve())
    from app.database import db

    db.set_mode("live")
    if not db.load_library():
        raise SystemExit("The library copy could not be loaded.")
    return list(db.tracks.values())


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--appdata", type=Path, help="copy of the AppData folder")
    parser.add_argument("--count", type=int, default=5000, help="synthetic tracks")
    parser.add_argument("--list", action="store_true", help="print every hit")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    tracks = from_copy(args.appdata) if args.appdata else synthetic(args.count)
    from app.extended_finder import finder, titles
    from app.extended_finder.library import LibraryIndex
    from app.extended_finder.scoring import clock, seconds

    titles.parse.cache_clear()
    for run in ("first", "again"):
        start = time.perf_counter()
        index = LibraryIndex(tracks)
        built = time.perf_counter()
        found = [(t, hits) for t in tracks if (hits := index.longer_versions(t))]
        end = time.perf_counter()
        print(f"{run}: index {built - start:.3f} s, all tracks {end - built:.3f} s")

    best = Counter(hits[0].score.band for _, hits in found)
    asked = [t for t in tracks if finder.wants_search(t, index)]
    askable = sum(1 for t in asked if finder.search_text(t))
    print(f"tracks {len(tracks)}, with a longer version {len(found)}, best band {dict(best)}")
    print(f"look short and have no sure long version {len(asked)}, searchable {askable}")
    if args.list:
        for track, hits in found:
            print(f"\n{track['Artist']} | {track['Title']} | {clock(seconds(track['TotalTime']))}")
            for hit in hits:
                c = hit.candidate
                length = clock(c.duration_s or 0)
                print(f"  {hit.score.band}: {c.artist} | {c.title} | {length} | {hit.score.reason}")


if __name__ == "__main__":
    main()
