"""Rekordbox intelligent lists (live mode) follow Rekordbox's operator codes.

The SmartList XML in djmdPlaylist uses 1 is, 2 is not, 3 greater, 4 less, 5 in range,
6 / 7 in (not in) the last, 8 contains, 9 does not contain, 10 starts with, 11 ends with,
and LogicalOperator 1 = all, 2 = any. The live evaluator read 1 as "contains", 3 as
"equals" and 4 as "not equals", so 13 of 38 lists on a 5041-track library came out
wrong ("Fast Trance" bpm > 159 showed 0 tracks instead of 48, "Kein Genre" the whole
library). The XML strings below are copied from that library.

No master.db: ``LiveRekordboxDB`` is built on a path that is never opened.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from app.live_database import LiveRekordboxDB


def _track(tid: str, **kw) -> dict:
    base = {
        "ID": tid,
        "Title": "",
        "Artist": "",
        "Album": "",
        "Genre": "",
        "Label": "",
        "Key": "",
        "Comment": "",
        "BPM": 0.0,
        "Rating": 0,
        "ColorID": 0,
        "TotalTime": 0.0,
        "PlayCount": 0,
        "ReleaseYear": 0,
        "StockDate": "",
        "TagIDs": [],
        "path": "",
    }
    base.update(kw)
    return base


TRACKS = [
    _track("1", Artist="Funk Tribu", Genre="Trance", BPM=160.0, TotalTime=400, Rating=4),
    _track("2", Artist="Funk Tribu, Extended Mix", Genre="Trance", BPM=159.0, TotalTime=90),
    _track("3", Artist="funk tribu", Genre="Hard Techno", BPM=141.0, TagIDs=["3979022742"]),
    _track("4", Artist="Other", Genre="Groove", BPM=140.0, TagIDs=["11539892"], Rating=5),
    _track("5", Artist="Other", Genre="", BPM=128.0, TotalTime=300, ColorID=8),
    _track("6", Artist="Other", Genre="Raw Techno", BPM=150.0, Title="Name Me"),
]


@pytest.fixture
def live() -> LiveRekordboxDB:
    db = LiveRekordboxDB("nowhere/master.db")
    db.tracks = {t["ID"]: t for t in TRACKS}
    return db


def _ids(live: LiveRekordboxDB, *conditions: str, logical: str = "1") -> list[str]:
    xml = (
        f'<NODE Id="1" LogicalOperator="{logical}" AutomaticUpdate="0">{"".join(conditions)}</NODE>'
    )
    return sorted(t["ID"] for t in live._get_smart_playlist_tracks(xml))


def _c(prop: str, op: int, left: str = "", right: str = "", unit: str = "") -> str:
    return (
        f'<CONDITION PropertyName="{prop}" Operator="{op}" ValueUnit="{unit}" '
        f'ValueLeft="{left}" ValueRight="{right}"/>'
    )


def test_is_means_equal_not_contains(live: LiveRekordboxDB) -> None:
    # 'FunkTribu' list: artist is "Funk Tribu"; case-insensitive, the featuring row stays out
    assert _ids(live, _c("artist", 1, "Funk Tribu")) == ["1", "3"]
    assert _ids(live, _c("artist", 2, "Funk Tribu")) == ["2", "4", "5", "6"]


def test_contains_and_does_not_contain(live: LiveRekordboxDB) -> None:
    assert _ids(live, _c("genre", 8, "Techno")) == ["3", "6"]
    # 'Untitled Intelligent List': genre does not contain A AND does not contain B
    assert _ids(live, _c("genre", 9, "Techno"), _c("genre", 9, "Trance")) == ["4", "5"]


def test_starts_and_ends_with(live: LiveRekordboxDB) -> None:
    assert _ids(live, _c("genre", 10, "raw")) == ["6"]
    assert _ids(live, _c("genre", 11, "techno")) == ["3", "6"]


def test_bpm_greater_less_range_are_bpm_times_100(live: LiveRekordboxDB) -> None:
    assert _ids(live, _c("bpm", 3, "15900", "0", "0")) == ["1"]  # 'Fast Trance'
    assert _ids(live, _c("bpm", 4, "14100", "0", "0")) == ["4", "5"]  # 'Slow groove'
    assert _ids(live, _c("bpm", 5, "14000", "15000", "0")) == ["3", "4", "6"]
    assert _ids(live, _c("bpm", 1, "14000")) == ["4"]


def test_duration_greater(live: LiveRekordboxDB) -> None:
    assert _ids(live, _c("duration", 3, "120")) == ["1", "5"]


def test_empty_genre_is_the_no_genre_list(live: LiveRekordboxDB) -> None:
    # 'Kein Genre': genre is "" -> tracks without a genre, not the whole library
    assert _ids(live, _c("genre", 1, "")) == ["5"]


def test_empty_rating_counts_as_no_stars(live: LiveRekordboxDB) -> None:
    # 'noo rating': rating is "" AND duration > 120
    assert _ids(live, _c("rating", 1, "", ""), _c("duration", 3, "120")) == ["5"]


def test_rating_range_and_colour(live: LiveRekordboxDB) -> None:
    assert _ids(live, _c("rating", 5, "4", "5")) == ["1", "4"]
    assert _ids(live, _c("grouping", 1, "8")) == ["5"]  # 'Service'


def test_mytag_signed_id_contains_and_not_contains(live: LiveRekordboxDB) -> None:
    # -315944554 is the signed 32-bit form of 3979022742
    assert _ids(live, _c("myTag", 8, "-315944554")) == ["3"]
    assert _ids(live, _c("genre", 1, "Groove"), _c("myTag", 9, "11539892")) == []
    assert _ids(live, _c("myTag", 9, "11539892")) == ["1", "2", "3", "5", "6"]


def test_any_is_logical_operator_2(live: LiveRekordboxDB) -> None:
    assert _ids(live, _c("genre", 1, "Groove"), _c("bpm", 3, "15900"), logical="2") == ["1", "4"]


def test_rekordbox_property_names(live: LiveRekordboxDB) -> None:
    assert _ids(live, _c("name", 8, "name")) == ["6"]
    assert _ids(live, _c("title", 8, "name")) == ["6"]  # spelling the app used to write
    assert _ids(live, _c("unknownProperty", 1, "x")) == []


def test_stock_date_in_the_last(live: LiveRekordboxDB) -> None:
    today = date.today()
    live.tracks["1"]["StockDate"] = (today - timedelta(days=2)).isoformat()
    live.tracks["2"]["StockDate"] = (today - timedelta(days=40)).isoformat()
    assert _ids(live, _c("stockDate", 6, "7", unit="day")) == ["1"]
    assert _ids(live, _c("stockDate", 7, "7", unit="day")) == ["2"]
    assert _ids(live, _c("stockDate", 3, (today - timedelta(days=10)).isoformat())) == ["1"]
