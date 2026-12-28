"""Gold set for the extended finder: the rows are valid, and no calibration without them.

One JSON object per line in ``tests/fixtures/extended_finder_gold.jsonl``. The file starts
empty: judging 200 tracks by ear and catalogue is the user's work (plan task T-03).
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from app.extended_finder.scoring import WEIGHTS_FILE, load_weights

GOLD = Path(__file__).parent / "fixtures" / "extended_finder_gold.jsonl"
GENRES = ("trance", "house-techno", "pop-hiphop", "disco-funk")
PER_GENRE = 50
SOURCES = {"discogs", "sc", "beatport"}
FIELDS = {
    "artist": str,
    "title": str,
    "genre": str,
    "has_extended": bool,
    "extended_source": (str, type(None)),
    "gold_extended_url": (str, type(None)),
    "notes": str,
}


def problems(row: Any) -> list[str]:
    """What is wrong with one row; empty when it can be used."""
    if not isinstance(row, dict) or set(row) != set(FIELDS):
        return ["fields must be exactly " + ", ".join(FIELDS)]
    bad = [f"{k} has the wrong type" for k, kind in FIELDS.items() if not isinstance(row[k], kind)]
    if bad:
        return bad
    if not row["artist"].strip() or not row["title"].strip():
        bad.append("artist and title are needed")
    if row["genre"] not in GENRES:
        bad.append("unknown genre")
    if row["has_extended"]:
        if row["extended_source"] not in SOURCES:
            bad.append("extended_source is needed")
        url = urlsplit(row["gold_extended_url"] or "")
        if url.scheme != "https" or not url.hostname:
            bad.append("gold_extended_url must be an https address")
    elif row["extended_source"] is not None or row["gold_extended_url"] is not None:
        bad.append("no source or address without an extended version")
    return bad


def load_gold() -> list[Any]:
    lines = GOLD.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def _row(**changes: Any) -> dict[str, Any]:
    row = {
        "artist": "Some Artist",
        "title": "Some Song",
        "genre": "trance",
        "has_extended": True,
        "extended_source": "discogs",
        "gold_extended_url": "https://www.discogs.com/release/1",
        "notes": "",
    }
    return {**row, **changes}


def test_rows_in_the_file_are_valid() -> None:
    rows = load_gold()
    assert {i: p for i, row in enumerate(rows, 1) if (p := problems(row))} == {}
    names = [(r["artist"].casefold(), r["title"].casefold()) for r in rows]
    assert len(names) == len(set(names)), "a track is listed twice"


def test_calibrated_weights_need_the_full_gold_set() -> None:
    if not load_weights(WEIGHTS_FILE).calibrated:
        return
    counts = Counter(row["genre"] for row in load_gold())
    assert all(counts[genre] >= PER_GENRE for genre in GENRES)


@pytest.mark.parametrize(
    "row",
    [_row(), _row(has_extended=False, extended_source=None, gold_extended_url=None)],
)
def test_validator_accepts_good_rows(row: dict[str, Any]) -> None:
    assert problems(row) == []


@pytest.mark.parametrize(
    "row",
    [
        [],
        {"artist": "A"},
        _row(extra=1),
        _row(artist=" "),
        _row(genre="polka"),
        _row(has_extended="yes"),
        _row(extended_source=None),
        _row(extended_source="youtube"),
        _row(gold_extended_url=None),
        _row(gold_extended_url="http://www.discogs.com/release/1"),
        _row(has_extended=False),
    ],
)
def test_validator_rejects_bad_rows(row: Any) -> None:
    assert problems(row)
