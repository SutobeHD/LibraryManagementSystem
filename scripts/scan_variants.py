"""scan_variants — title-only variant scan of a whole library from the command line.

Reads every track of a Rekordbox ``master.db`` (read-only, via rbox) or a JSON list of
track dicts, classifies + clusters the titles with ``app.variant_detector`` and writes
the ``variants.db`` sidecar (full replace of the title rows; user pins survive).
Never writes master.db. Same result as ``POST /api/variants/scan`` on that library.

    python scripts/scan_variants.py                          # %APPDATA% master.db -> ./music/variants.db
    python scripts/scan_variants.py --master-db C:/copy/master.db --db tmp/variants.db
    python scripts/scan_variants.py --dry-run --sample 20 --seed 7   # hand-check clusters
    python scripts/scan_variants.py --tracks-json tracks.json --json

analysis-remix-detector T-5 (CLI half).
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import variant_detector  # noqa: E402


def default_master_db() -> Path:
    return Path(os.environ.get("APPDATA", "")) / "Pioneer" / "rekordbox" / "master.db"


def load_master_db(path: Path) -> list[dict[str, Any]]:
    """Track dicts as the live library builds them (``ID``/``Title``/``Artist``/``ReleaseYear``)."""
    import rbox

    master = rbox.MasterDb(str(path))
    artists = {a.id: a.name for a in master.get_artists()}
    return [
        {
            "ID": str(c.id),
            "Title": c.title or "",
            "Artist": artists.get(c.artist_id, ""),
            "ReleaseYear": int(c.release_year or 0),
        }
        for c in master.get_contents()
    ]


def load_tracks_json(path: Path) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    tracks = data["tracks"] if isinstance(data, dict) else data
    if not isinstance(tracks, list):
        raise ValueError(f"{path}: expected a list of track objects")
    return tracks


def _clusters(rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        if r["normalised_root"]:
            groups[r["normalised_root"]].append(r)
    return {k: v for k, v in groups.items() if len(v) >= 2}


def _print_cluster(root: str, members: list[dict[str, Any]], by_id: dict[str, Any]) -> None:
    print(f"\n== {root!r} ({len(members)} tracks)")
    for r in sorted(members, key=lambda m: (m["parent_track_id"] is not None, -m["confidence"])):
        t = by_id.get(r["track_id"], {})
        mark = "canon" if r["parent_track_id"] is None else f"{r['confidence']:.2f} "
        print(f"   {mark} {r['variant_label']:12} {t.get('Title', '')!r} | {t.get('Artist', '')!r}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--master-db", type=Path, help="Rekordbox master.db (read-only)")
    src.add_argument("--tracks-json", type=Path, help="JSON list of {ID, Title, Artist, ...}")
    ap.add_argument("--db", type=Path, help="variants.db sidecar (default: ./music/variants.db)")
    ap.add_argument("--dry-run", action="store_true", help="classify + cluster, write nothing")
    ap.add_argument("--show", type=int, default=0, help="print the N largest clusters")
    ap.add_argument("--sample", type=int, default=0, help="print N random clusters")
    ap.add_argument("--seed", type=int, default=7, help="seed for --sample")
    ap.add_argument("--json", action="store_true", help="print the summary as JSON")
    args = ap.parse_args(argv)

    t0 = time.perf_counter()
    if args.tracks_json:
        if not args.tracks_json.is_file():
            print(f"track list not found: {args.tracks_json}", file=sys.stderr)
            return 2
        tracks = load_tracks_json(args.tracks_json)
        source = str(args.tracks_json)
    else:
        master = args.master_db or default_master_db()
        if not master.is_file():
            print(f"master.db not found: {master}", file=sys.stderr)
            return 2
        tracks = load_master_db(master)
        source = str(master)
    load_s = time.perf_counter() - t0

    t1 = time.perf_counter()
    if args.dry_run:
        rows = variant_detector.cluster_by_root(tracks, include_unlinked=True)
        summary = variant_detector.summarize(rows, len(tracks), t1)
        sidecar = None
    else:
        summary = variant_detector.scan(tracks, db_path=args.db)
        sidecar = str(variant_detector.sidecar_path(args.db))
        rows = []
    scan_s = time.perf_counter() - t1

    report = {
        **summary,
        "source": source,
        "sidecar": sidecar,
        "load_s": round(load_s, 3),
        "scan_s": round(scan_s, 3),
        "total_s": round(time.perf_counter() - t0, 3),
    }
    if args.show or args.sample:
        if not rows:
            rows = variant_detector.cluster_by_root(tracks, include_unlinked=True)
        clusters = _clusters(rows)
        sizes = Counter(len(v) for v in clusters.values())
        report["size_histogram"] = dict(sorted(sizes.items()))

    if args.json:
        print(json.dumps(report, indent=1, ensure_ascii=False))
    else:
        for key, value in report.items():
            print(f"{key:18} {value}")

    if args.show or args.sample:
        by_id = {str(t.get("ID")): t for t in tracks}
        if args.show:
            for root, members in sorted(clusters.items(), key=lambda kv: -len(kv[1]))[: args.show]:
                _print_cluster(root, members, by_id)
        if args.sample:
            keys = sorted(clusters)
            pick = random.Random(args.seed).sample(keys, min(args.sample, len(keys)))
            for root in pick:
                _print_cluster(root, clusters[root], by_id)
    return 0


if __name__ == "__main__":
    sys.exit(main())
