"""A made-up library for the rules in ``fixtures/rekordbox_smart_lists.json``.

``fixtures/smart_list_parity_counts.json`` holds what the evaluator before the move to
``app/smart_list_rules.py`` found in it: any change here makes those numbers worthless.
"""

from __future__ import annotations

import json
import random
from collections.abc import Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import Any

FIXTURES = Path(__file__).parent / "fixtures"
RULES = json.loads((FIXTURES / "rekordbox_smart_lists.json").read_text(encoding="utf-8"))["rows"]
PARITY = json.loads((FIXTURES / "smart_list_parity_counts.json").read_text(encoding="utf-8"))

LIBRARY_SIZE = 5042
TODAY = date(2026, 3, 31)  # the last day of a month: "1 month ago" has no 31st

# The texts and My Tag ids the rules ask for, and spellings only some operators accept.
_ARTISTS = [*(f"text-{n}" for n in range(1, 6)), "TEXT-1", "Text-2, text-3", "Müßige Töne"]
_ARTISTS += ["MÜSSIGE TÖNE & text-4", "", None]
_GENRES = [*(f"text-{n}" for n in range(5, 14)), "TEXT-6", "Text-10 / text-13", "x text-7", ""]
_LABELS = ["text-6 & text-7", "text-6", "", None]
_TITLES = ['"text-8" it\'s', '"TEXT-8" IT\'S late', "text-8", None]
_COMMENTS = ["<text-9>", "x <TEXT-9>", "<text-9> x", "", None]
_OTHERS = ["text-10", "Text-10", "text-1", "", None]
_TAGS = ["2425617087", "4250924323", "3717974212", "3669140686", "3559433405", "1572661995"]
_TAGS += ["18002204", "1948441860", "522157501", "590240558", "20417356"]
_BPMS = [0.0, 120.0, 134.0, 141.0, 144.0, 145.0, 149.0, 155.0, 156.0, 159.0, 159.01, 200.0]


def tracks(count: int = LIBRARY_SIZE) -> list[dict[str, Any]]:
    """``count`` tracks with the keys of ``LiveRekordboxDB.tracks``; always the same ones."""
    rng = random.Random(20261226)

    def pick(values: Sequence[Any]) -> Any:
        return values[int(rng.random() * len(values))]

    def day() -> str:
        return pick(["", *[(TODAY - timedelta(days=int(rng.random() * 800))).isoformat()] * 9])

    return [
        {
            "ID": str(number),
            "Title": pick(_TITLES),
            "Artist": pick(_ARTISTS),
            "Album": pick(_OTHERS),
            "Genre": pick(_GENRES),
            "Label": pick(_LABELS),
            "Key": pick(_OTHERS),
            "Comment": pick(_COMMENTS),
            "Remixer": pick(_OTHERS),
            "Composer": pick(_OTHERS),
            "AlbumArtist": pick(_OTHERS),
            "OriginalArtist": pick(_OTHERS),
            "MixName": pick(_OTHERS),
            "path": f"C:/music/{pick(['text-10', 'text-1'])}/{pick(['text-10', 'Text-1.mp3'])}",
            "BPM": pick([*_BPMS, *[round(100 + rng.random() * 80, 2)] * len(_BPMS)]),
            "Rating": pick(range(6)),
            "ColorID": pick(range(9)),
            "TotalTime": pick([0.0, 119.0, 120.0, 121.0, 400.0]),
            "PlayCount": pick(range(4)),
            "ReleaseYear": pick([0, 1999, 2025, 2026]),
            "StockDate": day(),
            "ReleaseDate": day(),
            "DateCreated": day(),
            "TagIDs": [tag for tag in _TAGS if rng.random() < 0.4],
        }
        for number in range(1, count + 1)
    ]
