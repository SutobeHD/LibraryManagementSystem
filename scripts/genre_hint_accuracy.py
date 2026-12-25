"""Measure how well the genre-atlas hints (app/genre_atlas.py) hit the library's own genre tags.

Usage (always on a COPY of the user data, never on the real one):

    python scripts/genre_hint_accuracy.py --appdata <copy of %APPDATA%> [--top 10] [--json out.json]

Every track with a genre tag is ranked three times with the inputs of
``GET /api/track/{tid}/genre-suggestions``:

* ``blind``: the genre tag and the My Tag block of the comment are withheld. The real accuracy.
* ``mytag``: only the genre tag is withheld. Rekordbox copies My Tags into the comment
  (``/* Raw / Clean Beat */``), so the user's own answer is often still in the input: this is
  the accuracy for tracks that carry My Tags, not a blind one.
* ``shipped``: the genre tag is passed in, as the route does. Circular by design; it only shows
  whether the tag itself resolves to a genre the user would recognise.

Ties are ordered by the genre counts of the library as in the route: the measured track is left
out of the counts, in every mode, so its own tag never helps it.

A candidate hits when it is the tag's genre after the same normalisation the feature uses:

* ``strict``: the normalised tag equals the candidate's name or one of its aliases. This is the
  rule ``library_spelling()`` uses to show a candidate under the user's own spelling.
* ``label``: strict, or the tag is an ambiguous atlas label ("Raw", "Groove", "Trance") and the
  candidate is one of the genres that label resolves to. Lenient: compare with ``constant``.

``constant`` is the share the best fixed answer reaches without looking at the track.

``scripts/library_analysis.py`` has a looser agreement figure: it counts only tracks that got a
suggestion, uses only the label rule and drops the whole comment with its SoundCloud link. Here a
track without a suggestion is a miss, and only the My Tag block is dropped.

Measurement only: nothing is written except the optional JSON file.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.genre_atlas import GenreAtlas, normalize_key  # noqa: E402

MODES = ("blind", "mytag", "shipped")
RULES = ("strict", "label")
RANKS = (1, 3)
MAX_BPM = 400.0  # GENRE_HINT_MAX_BPM in app/main.py
_MY_TAG_BLOCK = re.compile(r"/\*.*?\*/", re.DOTALL)


def truth_ids(atlas: GenreAtlas, tag: str) -> dict[str, set[str]]:
    """Atlas genre ids that count as a hit for a library tag, per rule."""
    key = normalize_key(tag)

    def named(entry: dict[str, Any]) -> bool:
        names = [entry.get("name"), *(entry.get("aliases") or [])]
        return bool(key) and key in {normalize_key(n) for n in names}

    strict = {gid for gid, g in atlas.genres.items() if named(g)}
    label = set(strict)
    for entry in atlas.tags.values():
        if named(entry):
            label |= {gid for gid in entry.get("resolves_to") or [] if gid in atlas.genres}
    return {"strict": strict, "label": label}


def track_inputs(track: dict[str, Any]) -> dict[str, Any]:
    """The arguments the suggestion route passes to ``suggest()``, without the genre."""

    def text(*keys: str) -> str | None:
        for key in keys:
            value = track.get(key)
            if value is not None and str(value).strip():
                return str(value)
        return None

    try:
        bpm = float(track.get("BPM") or 0)
    except (TypeError, ValueError):
        bpm = 0.0
    return {
        "title": text("Title"),
        "artist": text("Artist", "ArtistName"),
        "comment": text("Comment"),
        "label": text("Label"),
        "bpm": bpm if 0 < bpm < MAX_BPM else None,
    }


def strip_my_tags(comment: str | None) -> str | None:
    """The comment without the ``/* My Tag / My Tag */`` blocks Rekordbox writes into it."""
    return _MY_TAG_BLOCK.sub(" ", comment).strip() or None if comment else None


def constant_baseline(
    truths: dict[str, dict[str, set[str]]], groups: dict[str, Counter[str]]
) -> dict[str, dict[str, Any]]:
    """Best fixed Top-1 / Top-3 answer per rule (Top-3 picked greedily)."""
    out: dict[str, dict[str, Any]] = {}
    for rule in RULES:
        left = {key: row["n"] for key, row in groups.items()}
        picks: list[str] = []
        hits = 0
        for rank in range(1, max(RANKS) + 1):
            gain: Counter[str] = Counter()
            for key, n in left.items():
                gain.update({gid: n for gid in truths[key][rule]})
            if gain:
                gid, n = min(gain.items(), key=lambda kv: (-kv[1], kv[0]))
                picks.append(gid)
                hits += n
                left = {k: v for k, v in left.items() if gid not in truths[k][rule]}
            if rank in RANKS:
                out[f"{rule}.{rank}"] = {"hits": hits, "genres": list(picks)}
    return out


def measure(atlas: GenreAtlas, tracks: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Hit counts overall and per normalised library genre."""
    truths: dict[str, dict[str, set[str]]] = {}
    spellings: dict[str, Counter[str]] = defaultdict(Counter)
    groups: dict[str, Counter[str]] = defaultdict(Counter)
    first: dict[str, Counter[str]] = defaultdict(Counter)
    evidence: dict[str, Counter[str]] = {"bpm_only": Counter(), "metadata": Counter()}
    untagged: Counter[str] = Counter()
    tracks = list(tracks)
    library = Counter(str(t.get("Genre") or "").strip() for t in tracks)

    for track in tracks:
        tag = str(track.get("Genre") or "").strip()
        inputs = track_inputs(track)
        comment = inputs["comment"]
        bare = {**inputs, "comment": strip_my_tags(comment)}
        others = library.copy()
        others[tag] -= 1
        order = {"limit": max(RANKS), "library_counts": atlas.library_counts(others.elements())}
        blind = atlas.suggest(**bare, genre=None, **order)
        has_my_tags = bool(comment) and bare["comment"] != comment.strip()
        source = (
            "none" if not blind["candidates"] else "bpm_only" if blind["bpm_only"] else "metadata"
        )
        key = normalize_key(tag)
        if not key:
            untagged["n"] += 1
            untagged[source] += 1
            untagged["with_my_tags"] += has_my_tags
            continue
        if key not in truths:
            truths[key] = truth_ids(atlas, tag)
        spellings[key][tag] += 1
        row = groups[key]
        row["n"] += 1
        row[f"source.{source}"] += 1
        row["with_my_tags"] += has_my_tags
        results = {
            "blind": blind,
            "mytag": atlas.suggest(**inputs, genre=None, **order),
            "shipped": atlas.suggest(**inputs, genre=tag, **order),
        }
        for mode in MODES:
            ids = [c["id"] for c in results[mode]["candidates"]]
            if mode == "blind":
                first[key][ids[0] if ids else "-"] += 1
            for rule in RULES:
                for rank in RANKS:
                    hit = bool(truths[key][rule] & set(ids[:rank]))
                    row[f"{mode}.{rule}.{rank}"] += hit
                    if mode == "blind" and source in evidence:
                        evidence[source][f"{mode}.{rule}.{rank}"] += hit
        if source in evidence:
            evidence[source]["n"] += 1

    overall: Counter[str] = Counter()
    for row in groups.values():
        overall.update(row)
    genres = [
        {
            "genre": spellings[key].most_common(1)[0][0],
            "key": key,
            "atlas_strict": sorted(truths[key]["strict"]),
            "atlas_label": sorted(truths[key]["label"]),
            "blind_first": first[key].most_common(3),
            **row,
        }
        for key, row in sorted(groups.items(), key=lambda kv: (-kv[1]["n"], kv[0]))
    ]
    return {
        "atlas": atlas.info(),
        "overall": dict(overall),
        "constant": constant_baseline(truths, groups),
        "evidence": {k: dict(v) for k, v in evidence.items()},
        "untagged": dict(untagged),
        "genres": genres,
    }


def _pct(row: dict[str, Any], field: str) -> str:
    n = row.get("n", 0)
    return f"{100 * row.get(field, 0) / n:.1f}" if n else "-"


def markdown(report: dict[str, Any], top: int) -> str:
    """The report as a Markdown table (percent of the tracks in the row)."""
    fields = [f"{m}.{r}.{k}" for m in MODES for r in RULES for k in RANKS]
    head = ["genre", "tracks", *(f.replace(".", " ") for f in fields)]
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    overall = report["overall"]
    rows = [("**all tagged**", overall)]
    rows += [(f"blind evidence: {k}", v) for k, v in report["evidence"].items()]
    rows += [(g["genre"], g) for g in report["genres"][:top]]
    for name, row in rows:
        cells = [_pct(row, f) if name[:5] != "blind" or f[:5] == "blind" else "" for f in fields]
        lines.append(
            "| " + " | ".join([name.replace("|", "/"), str(row.get("n", 0)), *cells]) + " |"
        )
    return "\n".join(lines)


def load_tracks(appdata: Path) -> list[dict[str, Any]]:
    """All tracks of the Rekordbox library below ``appdata`` (a copy of %APPDATA%)."""
    if not (appdata / "Pioneer" / "rekordbox" / "master.db").is_file():
        raise SystemExit(f"no Pioneer/rekordbox/master.db below {appdata}")
    real = os.environ.get("APPDATA")
    if real and Path(real).resolve() == appdata.resolve():
        raise SystemExit("--appdata is the real %APPDATA%: measure on a copy")
    os.environ["APPDATA"] = str(appdata.resolve())
    from app.database import db

    if db.mode != "live" or not db.load_library():
        raise SystemExit("the library copy did not load in Rekordbox Live mode")
    return list(db.tracks.values())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--appdata", type=Path, required=True, help="copy of %%APPDATA%%")
    parser.add_argument("--top", type=int, default=10, help="genres listed in the table")
    parser.add_argument("--json", type=Path, help="write the full report here")
    args = parser.parse_args()
    report = measure(GenreAtlas.load(), load_tracks(args.appdata))
    if args.json:
        args.json.write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    print(markdown(report, args.top))
    print(f"\nconstant: {report['constant']}")
    print(f"with My Tags: {report['overall'].get('with_my_tags', 0)}")
    print(f"untagged: {report['untagged']}")
    for g in report["genres"][: args.top]:
        print(f"{g['genre']}: strict={g['atlas_strict']} first={g['blind_first']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
