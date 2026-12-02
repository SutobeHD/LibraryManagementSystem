"""Popularity library audit (underground-mainstream T8): genre + ISRC coverage.

Usage:
    python scripts/dev/popularity_audit_cli.py                       # the app's live library
    python scripts/dev/popularity_audit_cli.py --db <master.db>      # a live master.db
    python scripts/dev/popularity_audit_cli.py --xml <rekordbox.xml> # an XML export
    python scripts/dev/popularity_audit_cli.py --out popularity_audit.json --json

Prints what the popularity engine decides from the library (``app/popularity_audit.py``):
genre coverage < 0.50 -> library-wide ECDF only, 0.50-0.80 hybrid, >= 0.80 genre-aware
by default; clusters with >= 100 / >= 50 tracks; ISRC coverage per source (sizes the
ISRC-first vs fuzzy split of M2). Reads the library only; the one file written is --out.
Default library = ``%APPDATA%/Pioneer/rekordbox/master.db`` (set APPDATA to audit a copy).

Exit codes: 0 ok, 1 library not loadable, 2 audit failed validation.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import popularity_audit  # noqa: E402

_MODE_TEXT = {
    "library_only": "library-wide ECDF only",
    "hybrid": "genre ECDF for tracks in a big enough cluster, library-wide for the rest",
    "genre_default": "genre-aware ECDF by default, library-wide as fallback",
}


def default_master_db() -> Path:
    appdata = Path(os.environ.get("APPDATA", ""))
    for sub in ("rekordbox", "rekordbox6"):
        candidate = appdata / "Pioneer" / sub / "master.db"
        if candidate.exists():
            return candidate
    return appdata / "Pioneer" / "rekordbox" / "master.db"


def load_tracks(db: Path | None, xml: Path | None) -> Mapping[str, Mapping[str, Any]] | None:
    """Track dict of the library, or None when it cannot be loaded."""
    if xml is not None:
        from app.database import RekordboxXMLDB

        lib = RekordboxXMLDB()
        return lib.tracks if lib.load_xml(str(xml)) else None
    from app.live_database import LiveRekordboxDB

    path = db or default_master_db()
    if not path.exists():
        print(f"no master.db at {path}", file=sys.stderr)
        return None
    live = LiveRekordboxDB(str(path))
    return live.tracks if live.load() else None


def render(audit: Mapping[str, Any]) -> str:
    lines = [
        f"popularity audit: {audit['total']} tracks",
        f"  genre coverage {audit['coverage']:.3f} ({audit['null_count']} without genre)"
        f" -> {audit['genre_mode']}: {_MODE_TEXT[audit['genre_mode']]}",
        f"  distinct genres {audit['distinct_genres']}, clusters >= 100: "
        f"{audit['clusters_ge_100']}, >= 50: {audit['clusters_ge_50']}",
    ]
    if audit["top_genres"]:
        top = ", ".join(f"{g} {n}" for g, n in list(audit["top_genres"].items())[:10])
        lines.append(f"  top genres: {top}")
    isrc = audit["isrc"]
    lines.append(f"  ISRC coverage {isrc['coverage']:.3f} ({isrc['total']} tracks)")
    lines.append(f"    {'source':<12} {'isrc':>6} / {'tracks':<6} {'pct':>6}")
    for source, row in isrc["by_source"].items():
        lines.append(f"    {source:<12} {row['isrc']:>6} / {row['tracks']:<6} {row['pct']:>5.1f}%")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--db", type=Path, help="live master.db (default: %%APPDATA%% library)")
    src.add_argument("--xml", type=Path, help="Rekordbox XML export")
    ap.add_argument("--out", type=Path, help="also write the audit JSON here")
    ap.add_argument("--json", action="store_true", help="print the full audit JSON")
    ap.add_argument("-v", "--verbose", action="store_true", help="show loader logs")
    args = ap.parse_args(argv)
    # The live loader's background beat-grid thread logs ANLZ trouble at ERROR, which has
    # nothing to do with the audit; a load failure still ends in exit code 1.
    logging.basicConfig(level=logging.INFO if args.verbose else logging.CRITICAL)

    tracks = load_tracks(args.db, args.xml)
    if tracks is None:
        print("library could not be loaded", file=sys.stderr)
        return 1
    audit = popularity_audit.run_audit(tracks)
    errors = popularity_audit.validate_audit(audit)
    if errors:
        print("audit invalid: " + "; ".join(errors), file=sys.stderr)
        return 2
    print(json.dumps(audit, indent=2, ensure_ascii=False) if args.json else render(audit))
    if args.out is not None:
        popularity_audit.write_audit(audit, args.out)
        print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
