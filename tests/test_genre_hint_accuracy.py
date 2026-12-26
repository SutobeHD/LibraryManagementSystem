"""The accuracy measurement counts what it claims to count (scripts/genre_hint_accuracy.py)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.genre_atlas import GenreAtlas
from scripts.genre_hint_accuracy import (
    load_tracks,
    measure,
    strip_my_tags,
    truth_ids,
)


@pytest.fixture()
def atlas() -> GenreAtlas:
    def genre(gid: str, name: str, *aliases: str) -> dict:
        return {"id": gid, "name": name, "aliases": list(aliases), "family": "electronic"}

    return GenreAtlas(
        {
            "genres": [
                genre("raw-techno", "Raw Techno"),
                genre("hard-techno", "Hard Techno", "Hardtechno"),
                genre("house", "House"),
            ],
            "tags": [
                {"id": "tag-raw", "name": "Raw", "resolves_to": ["raw-techno", "gone"]},
            ],
            "scenes": [],
        }
    )


def test_strip_my_tags_keeps_the_rest_of_the_comment():
    assert strip_my_tags("https://x.y/z /* Raw / Clean Beat */") == "https://x.y/z"
    assert strip_my_tags(" /* Raw */") is None
    assert strip_my_tags("bought / vinyl") == "bought / vinyl"
    assert strip_my_tags(None) is None


def test_truth_uses_the_feature_normalisation(atlas):
    assert truth_ids(atlas, "HARDTECHNO")["strict"] == {"hard-techno"}
    # An ambiguous label has no genre of its own name; unknown ids of the label are dropped.
    assert truth_ids(atlas, "raw") == {"strict": set(), "label": {"raw-techno"}}
    assert truth_ids(atlas, "Polka") == {"strict": set(), "label": set()}


def test_my_tags_do_not_count_as_a_blind_hit(atlas):
    report = measure(
        atlas,
        [
            {"Title": "a", "Genre": "Raw", "Comment": "/* Raw / Clean Beat */"},
            {"Title": "b (House Remix)", "Genre": "house", "Comment": ""},
            {"Title": "c", "Genre": "", "Comment": "/* Raw */"},
        ],
    )
    total = report["overall"]
    assert total["n"] == 2
    assert total["with_my_tags"] == 1
    assert total["blind.label.1"] == 1  # only the title hit
    assert total["mytag.label.1"] == 2
    assert total["shipped.strict.1"] == 1  # "Raw" is a label, not a genre name
    assert report["untagged"] == {"n": 1, "none": 1, "with_my_tags": 1}
    assert report["constant"]["strict.1"] == {"hits": 1, "genres": ["house"]}


def test_ties_use_the_library_without_the_measured_track():
    def genre(gid: str) -> dict:
        bpm = {"min": 110, "typical": [120, 130], "max": 140}
        return {"id": gid, "name": gid, "family": "electronic", "level": 1, "bpm": bpm}

    tie = GenreAtlas({"genres": [genre("electro"), genre("house")]})
    one = {"Title": "a", "Genre": "house", "BPM": 125}
    # alone, its own tag must not lift House over the genre id order
    assert measure(tie, [one])["overall"]["blind.strict.1"] == 0
    assert measure(tie, [one, {**one, "Title": "b"}])["overall"]["blind.strict.1"] == 2


def test_real_appdata_is_refused(tmp_path, monkeypatch):
    (tmp_path / "Pioneer" / "rekordbox").mkdir(parents=True)
    (tmp_path / "Pioneer" / "rekordbox" / "master.db").write_bytes(b"")
    monkeypatch.setenv("APPDATA", str(tmp_path))
    with pytest.raises(SystemExit, match="real"):
        load_tracks(tmp_path)
    with pytest.raises(SystemExit, match="no Pioneer"):
        load_tracks(tmp_path / "elsewhere")
