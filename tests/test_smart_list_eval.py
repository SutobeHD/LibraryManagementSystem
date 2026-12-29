"""The evaluator in ``app/smart_list_rules.py``: views, months by calendar, same members as before."""

from datetime import date
from types import SimpleNamespace

import pytest

from app import database
from app import smart_list_rules as sl
from app.live_database import LiveRekordboxDB
from tests import smart_list_fixture as made_up


def _matches(track, name, operator, left="", right="", unit="", *, view=sl.LIVE_VIEW, today=None):
    rule = sl.SmartRule(sl.ALL, True, (sl.SmartCondition(name, operator, unit, left, right),))
    return sl.evaluate(rule, [track], view, today) == [track]


def _loaded(*rows, albums=(), artists=()):
    """Tracks as the live loader builds them from rbox rows."""
    db = LiveRekordboxDB("does-not-exist.db")
    empty = [
        "get_genres",
        "get_labels",
        "get_keys",
        "get_composers",
        "get_remixers",
        "get_lyricists",
    ]
    db._local.conn = SimpleNamespace(
        get_contents=lambda: rows,
        get_albums=lambda: albums,
        get_artists=lambda: artists,
        **{name: lambda: [] for name in empty},
    )
    db._load_metadata_maps()
    db.track_to_tags, db.track_to_tag_ids = {}, {}
    db._load_tracks()
    return db.tracks


def _row(rid, **fields):
    links = dict.fromkeys(("artist_id", "album_id", "genre_id", "label_id", "key_id"))
    return SimpleNamespace(**{"id": rid, "title": "t", "stock_date": None, **links, **fields})


def test_new_properties():
    tracks = _loaded(
        _row(
            "1",
            album_id="7",
            org_artist_id="9",
            subtitle="Dub Mix",
            release_date="2024-02-29",
            date_created="2023-01-05",
        ),
        _row("2", album_id="8", org_artist_id=None, subtitle=None, release_date=None),
        albums=[
            SimpleNamespace(id="7", name="A", album_artist_id="8"),
            SimpleNamespace(id="8", name="B", album_artist_id=None),
        ],
        artists=[SimpleNamespace(id="8", name="Various"), SimpleNamespace(id="9", name="First")],
    )
    full, bare = tracks["1"], tracks["2"]
    keys = ("AlbumArtist", "OriginalArtist", "MixName", "ReleaseDate", "DateCreated")
    assert [full[k] for k in keys] == ["Various", "First", "Dub Mix", "2024-02-29", "2023-01-05"]
    assert [bare[k] for k in keys] == [""] * 5  # never None, never the text "None"

    for name, operator, left, right in [
        ("albumArtist", sl.IS, "various", ""),
        ("originalArtist", sl.STARTS_WITH, "fir", ""),
        ("mixName", sl.CONTAINS, "dub", ""),
        ("dateReleased", sl.IS, "2024-02-29", ""),
        ("dateCreated", sl.IN_RANGE, "2023-01-01", "2023-01-31"),
    ]:
        assert _matches(full, name, operator, left, right), name
        assert not _matches(bare, name, operator, left, right), name


def test_every_property_can_be_read_in_both_modes():
    assert set(sl.LIVE_VIEW) == set(sl.xml_view({})) == set(sl.PROPERTIES)


@pytest.mark.parametrize(
    ("path", "name"),
    [("C:\\Music\\A.mp3", "a.mp3"), ("/Music/a.MP3", "A.mp3"), ("a.mp3", "a.mp3"), (None, "")],
)
def test_file_name_is_the_last_part_of_the_path(path, name):
    assert _matches({"path": path}, "fileName", sl.IS, name)


def _in_last(day, count, unit, today, name="stockDate", operator=sl.IN_LAST):
    track = {"StockDate": day, "DateCreated": day, "ReleaseDate": day}
    return _matches(track, name, operator, count, unit=unit, today=today)


@pytest.mark.parametrize(
    ("today", "months", "first"),
    [
        (date(2026, 3, 31), "1", "2026-02-28"),  # the short month has no 31st
        (date(2024, 3, 31), "1", "2024-02-29"),
        (date(2026, 1, 15), "1", "2025-12-15"),
        (date(2026, 3, 31), "12", "2025-03-31"),
        (date(2024, 2, 29), "12", "2023-02-28"),
        (date(2026, 12, 26), "0", "2026-12-26"),
    ],
)
@pytest.mark.parametrize("name", ["stockDate", "dateCreated", "dateReleased"])
def test_calendar_months(today, months, first, name):
    before = date.fromordinal(date.fromisoformat(first).toordinal() - 1).isoformat()
    assert _in_last(first, months, "month", today, name)
    assert not _in_last(before, months, "month", today, name)
    assert not _in_last(first, months, "month", today, name, sl.NOT_IN_LAST)
    assert _in_last(before, months, "month", today, name, sl.NOT_IN_LAST)


@pytest.mark.parametrize(
    ("unit", "first", "before"),
    [
        ("day", "2026-03-29", "2026-03-28"),
        ("week", "2026-03-17", "2026-03-16"),
        ("year", "2024-03-31", "2024-03-30"),
    ],
)
def test_other_units(unit, first, before):
    today = date(2026, 3, 31)
    assert _in_last(first, "2", unit, today)
    assert not _in_last(before, "2", unit, today)


@pytest.mark.parametrize(
    ("count", "unit"), [("1", "fortnight"), ("x", "day"), ("99999999", "day"), ("999999", "month")]
)
def test_a_span_nobody_can_read_matches_nothing(count, unit):
    today = date(2026, 3, 31)
    assert not _in_last("2026-03-31", count, unit, today)
    assert not _in_last("2026-03-31", count, unit, today, operator=sl.NOT_IN_LAST)


def test_a_track_without_a_date_is_in_no_date_list():
    today = date(2026, 3, 31)
    for operator in (sl.IN_LAST, sl.NOT_IN_LAST):
        assert not _in_last("", "1", "month", today, operator=operator)
    assert not _matches({"StockDate": None}, "stockDate", sl.IS_NOT, "2026-01-01")
    assert not _matches({"StockDate": ""}, "stockDate", sl.LESS, "2026-01-01")


def test_xml_view():
    view = sl.xml_view({"11": {"mt_12ab", "4250924323"}})
    track = {"id": "11", "Rating": "204", "ColorID": "3", "Subtitle": "Dub", "BPM": "128.00"}

    def matches(*condition):
        return _matches(track, *condition, view=view)

    assert matches("rating", sl.IS, "4")  # 204 / 51
    assert matches("rating", sl.IN_RANGE, "3", "5")
    assert not matches("rating", sl.GREATER, "4")
    assert _matches({"id": "1"}, "rating", sl.IS, "", view=view)
    assert not _matches({"Rating": "?"}, "rating", sl.IS, "0", view=view)
    assert matches("grouping", sl.IS, "3")
    assert matches("mixName", sl.IS, "dub")
    assert matches("bpm", sl.IS, "12800")
    assert matches("myTag", sl.CONTAINS, "mt_12ab")
    assert matches("myTag", sl.CONTAINS, "-44042973")  # Rekordbox writes tag ids signed
    assert not matches("myTag", sl.NOT_CONTAINS, "mt_12ab")
    assert matches("myTag", sl.NOT_CONTAINS, "mt_other")
    assert _matches({"id": "12"}, "myTag", sl.NOT_CONTAINS, "mt_12ab", view=view)
    assert not matches("albumArtist", sl.IS, "x")  # not in the XML


@pytest.mark.parametrize("stars", range(1, 6))
def test_xml_view_reads_a_rating_set_in_the_app(stars):
    view = sl.xml_view({})
    for stored in (stars, str(stars), stars * 51):  # editor, saved file, Rekordbox
        track = {"Rating": stored}
        assert _matches(track, "rating", sl.IS, str(stars), view=view), stored
        assert not _matches(track, "rating", sl.IS, "", view=view), stored


def test_xml_view_reads_the_colour_rekordbox_writes(tmp_path):
    path = tmp_path / "library.xml"
    path.write_text(
        '<DJ_PLAYLISTS Version="1.0.0"><COLLECTION Entries="5">'
        '<TRACK TrackID="1" Name="a" Colour="0xFF0000"/><TRACK TrackID="2" Name="b"/>'
        '<TRACK TrackID="3" Name="c" Colour="0x0000FF" ColorID="3"/>'
        '<TRACK TrackID="4" Name="d" Colour="0xff0000"/>'
        '<TRACK TrackID="5" Name="e" Colour="0x123456"/>'
        '</COLLECTION><PLAYLISTS><NODE Type="0" Name="ROOT" Count="0"/></PLAYLISTS>'
        "</DJ_PLAYLISTS>",
        encoding="utf-8",
    )
    db = database.RekordboxXMLDB()
    assert db.load_xml(str(path))

    def found(operator, colour):
        rule = sl.SmartRule(sl.ALL, "0", (sl.SmartCondition("grouping", operator, "", colour),))
        return [t["id"] for t in sl.evaluate(rule, db.tracks.values(), sl.xml_view({}))]

    assert found(sl.IS, "2") == ["1", "4"]
    assert found(sl.IS, "3") == ["3"]  # the app's own attribute wins
    assert found(sl.IS_NOT, "2") == ["2", "3"]  # 5: a colour nobody knows is in neither
    db.tracks["1"]["ColorID"] = 0  # cleared in the app, the file still has the old one
    assert found(sl.IS, "2") == ["4"]


def test_xml_colours_are_those_the_save_writes():
    written = {colour.lower(): int(number) for number, colour in database._COLOURS.items()}
    assert written == sl._XML_COLOURS


@pytest.mark.parametrize(
    ("name", "operator", "left", "right"),
    [
        *[("bpm", op, bad, "") for op in (sl.IS_NOT, sl.LESS) for bad in ("nan", "inf", "x")],
        *[("counter", op, "", "") for op in (sl.GREATER, sl.LESS)],
        *[("rating", sl.IN_RANGE, *pair) for pair in (("0", "inf"), ("nan", "5"))],
        *[("counter", sl.IN_RANGE, *pair) for pair in (("", "5"), ("0", ""))],
        *[
            ("stockDate", op, bad, "")
            for op in (sl.IS_NOT, sl.LESS, sl.GREATER)
            for bad in ("31.12.2025", "2025-02-30", "")
        ],
        ("stockDate", sl.IN_RANGE, "", "2026-12-31"),
        ("stockDate", sl.IN_RANGE, "2020-01-01", "later"),
        ("stockDate", sl.NOT_IN_LAST, "-5", ""),
        ("myTag", sl.NOT_CONTAINS, "", ""),
    ],
)
def test_a_value_nobody_can_read_matches_nothing(name, operator, left, right):
    track = {"BPM": 128.0, "PlayCount": 3, "Rating": 3, "StockDate": "2025-06-01", "TagIDs": ["1"]}
    unit = "day" if operator == sl.NOT_IN_LAST else ""
    assert not _matches(track, name, operator, left, right, unit, today=date(2026, 3, 31))


def test_values_that_can_be_read_although_rekordbox_writes_them_differently():
    track = {"BPM": 0.0, "PlayCount": 3, "StockDate": "2025-06-01 10:00"}
    assert _matches(track, "bpm", sl.IS, "")  # nothing = 0, as "no stars"
    assert _matches(track, "counter", sl.LESS, "3.5")
    assert _matches(track, "stockDate", sl.IS, "2025-06-01 00:00:00")
    assert _matches(track, "stockDate", sl.LESS, "2025-06-02", "x")  # no range: not used


@pytest.mark.parametrize(
    ("operator", "left", "right", "found"),
    [
        (sl.IS, "", "", [0]),
        (sl.IS_NOT, "", "", [1, 3, 5]),
        (sl.GREATER, "", "", [1, 3, 5]),
        (sl.LESS, "", "", []),
        (sl.IN_RANGE, "", "3", [0, 1, 3]),
        (sl.IN_RANGE, "3", "", []),
    ],
)
def test_an_empty_rating_is_no_stars_for_every_operator(operator, left, right, found):
    """Rekordbox writes "no stars" as nothing at all ("rating is <empty>" in its own rows)."""
    tracks = [{"Rating": stars} for stars in (0, 1, 3, 5)]
    hits = [t["Rating"] for t in tracks if _matches(t, "rating", operator, left, right)]
    assert hits == found


def test_all_any_and_what_nobody_can_interpret():
    tracks = [{"Artist": "a", "Genre": "x"}, {"Artist": "a", "Genre": "y"}, {"Artist": "b"}]
    artist = sl.SmartCondition("artist", sl.IS, "", "A", "")
    genre = sl.SmartCondition("genre", sl.IS, "", "X", "")
    unknown = sl.SmartCondition("mood", sl.IS, "", "", "")

    def found(logical, *conditions):
        return sl.evaluate(sl.SmartRule(logical, True, conditions), tracks)

    assert found(sl.ALL, artist, genre) == tracks[:1]
    assert found(sl.ANY, artist, genre) == tracks[:2]
    assert found(sl.ANY, genre, unknown) == tracks[:1]
    assert found(sl.ALL, artist, unknown) == []
    assert found(sl.ALL, artist)[0] is tracks[0]  # the dicts themselves
    assert found(sl.ALL) == found(sl.ANY) == tracks


def test_an_unreadable_rule_gives_an_empty_list(caplog):
    db = LiveRekordboxDB("does-not-exist.db")
    db.tracks = {"1": {"Artist": "a"}}
    assert db._get_smart_playlist_tracks("<NODE") == []
    assert "cannot be read" in caplog.text


# Where the members differ from the evaluator before the move, why, and the rule spelled out.
_CHANGED = {
    # 12 calendar months; before 12 x 30 days, which began on 2025-04-05.
    "date added in the last 12 months": lambda t: t["StockDate"] >= "2025-03-31",
    # dateReleased and dateCreated were unknown and matched nothing (0 tracks).
    "absolute dates": lambda t: (
        "2025-01-31" <= t["ReleaseDate"] <= "2026-02-28"
        and t["DateCreated"] > "2024-02-29"
        and "" < t["StockDate"] < "2025-12-31"  # not in the last 90 days
    ),
    # "is not" on albumArtist, mixName and originalArtist, unknown before, adds the last six.
    "every other property": lambda t: (
        any(
            str(t[key] or "").lower() != "text-10"
            for key in ("Album", "AlbumArtist", "Composer", "MixName", "Remixer", "Key")
        )
        or str(t["OriginalArtist"] or "").lower() != "text-10"
        or not t["path"].endswith("/text-10")
        or 1990 <= t["ReleaseYear"] <= 1999
        or t["PlayCount"] < 3
    ),
}


@pytest.mark.parametrize("row", made_up.RULES, ids=lambda row: row["name"])
def test_parity_frozen_counts(row, made_up_tracks):
    found = sl.evaluate(sl.parse(row["xml"]), made_up_tracks, today=made_up.TODAY)
    before = made_up.PARITY["made_up_library"][row["name"]]
    changed = _CHANGED.get(row["name"])
    if changed is None:
        assert len(found) == before
    else:
        assert found == [track for track in made_up_tracks if changed(track)]
        assert len(found) > before


@pytest.fixture(scope="module")
def made_up_tracks():
    return made_up.tracks()
