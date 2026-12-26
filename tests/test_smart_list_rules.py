"""Rule model + codec of Rekordbox's intelligent playlists (app/smart_list_rules.py).

T1-T9 of docs/research/implement/inprogress_smart-playlists-rekordbox-format.md plus
seeded random round trips. The rule strings are in tests/fixtures/rekordbox_smart_lists.json;
its ``origin`` says which are real and which were written for the tests.
"""

from __future__ import annotations

import ast
import json
import random
import re
import sys
from datetime import date
from pathlib import Path

import pytest

from app import smart_list_rules as sl
from app.smart_list_rules import (
    SmartCondition,
    SmartListError,
    SmartListParseError,
    SmartRule,
    from_app_criteria,
    from_json,
    make_condition,
    parse,
    serialize,
    to_json,
)

FIXTURE = Path(__file__).parent / "fixtures" / "rekordbox_smart_lists.json"
ROWS = json.loads(FIXTURE.read_text(encoding="utf-8"))["rows"]

TEXT_PROPERTIES = [
    "name",
    "artist",
    "album",
    "genre",
    "albumArtist",
    "comments",
    "producer",
    "mixName",
    "remixedBy",
    "label",
    "key",
    "originalArtist",
    "fileName",
]
# pyrekordbox VALID_OPS (smartlist.py at 50b4604), written out here on purpose.
VALID_OPS = {
    **{name: [1, 2, 8, 9, 10, 11] for name in TEXT_PROPERTIES},
    **{name: [1, 2, 3, 4, 5] for name in ("bpm", "duration", "year", "counter", "rating")},
    **{name: [1, 2, 3, 4, 5, 6, 7] for name in ("stockDate", "dateCreated", "dateReleased")},
    "myTag": [8, 9],
    "grouping": [1, 2],
}


def _node(*conditions: str, attrs: str = 'LogicalOperator="1" AutomaticUpdate="0"') -> str:
    return f'<NODE Id="1" {attrs}>{"".join(conditions)}</NODE>'


def _xml(prop: str, op: object, left: str = "", right: str = "", unit: str = "") -> str:
    return (
        f'<CONDITION PropertyName="{prop}" Operator="{op}" ValueUnit="{unit}" '
        f'ValueLeft="{left}" ValueRight="{right}"/>'
    )


def _json(*conditions: dict, **rule: object) -> dict:
    return {"logical": 1, "conditions": list(conditions), **rule}


GENRE = {"property": "genre", "operator": 1, "left": "text"}


# ── T1 ────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("row", ROWS, ids=lambda row: row["name"])
def test_fixture_round_trip_byte_identical(row: dict) -> None:
    list_id = int(re.search(r'Id="(-?\d+)"', row["xml"])[1])
    rule = parse(row["xml"])
    assert serialize(rule, list_id) == row["xml"]
    # the database holds the id unsigned
    assert serialize(rule, list_id % 2**32) == row["xml"]
    assert [i for i, cond in enumerate(rule.conditions) if cond.raw] == row.get("raw", [])
    again = from_json(json.loads(json.dumps(to_json(rule))))
    assert again == rule
    assert serialize(again, list_id) == row["xml"]


def test_fixture_says_what_is_real() -> None:
    assert {row["origin"] for row in ROWS} == {"real", "library-condition", "synthetic"}
    seen = {cond.property for row in ROWS for cond in parse(row["xml"]).conditions}
    assert seen >= set(VALID_OPS)


# ── T2 ────────────────────────────────────────────────────────────────────


def test_property_table_matches_rekordbox() -> None:
    assert len(sl.PROPERTIES) == 23
    assert {name: list(spec.operators) for name, spec in sl.PROPERTIES.items()} == VALID_OPS
    labels = {name: spec.label for name, spec in sl.PROPERTIES.items()}
    assert labels["producer"] == "Composer"
    assert labels["grouping"] == "Color"
    assert labels["duration"] == "Time"
    assert labels["counter"] == "DJ play count"
    assert labels["stockDate"] == "Date Added"
    assert len(set(labels.values())) == 23


@pytest.mark.parametrize("prop", VALID_OPS)
def test_operator_outside_the_set_is_refused(prop: str) -> None:
    for op in set(range(0, 13)) - set(VALID_OPS[prop]):
        with pytest.raises(SmartListError, match="operator"):
            make_condition(prop, op, "1", "1")
        with pytest.raises(SmartListError, match="operator"):
            serialize(SmartRule(conditions=(SmartCondition(prop, op, "", "1", "1"),)))
        with pytest.raises(SmartListError, match="operator"):
            from_json(_json({"property": prop, "operator": op, "left": "1", "right": "1"}))


# ── T3 ────────────────────────────────────────────────────────────────────


def test_value_codecs() -> None:
    assert sl.encode_bpm(128.5) == sl.encode_bpm("128.5") == "12850"
    assert sl.encode_bpm(0.29) == "29"  # 0.29 * 100 is 28.999... in floating point
    assert sl.decode_bpm("12850") == 128.5
    assert sl.encode_time(2, 0) == "120"
    assert sl.decode_time("125") == (2, 5)
    assert sl.encode_rating(0, sl.IS) == sl.encode_rating(0, sl.IS_NOT) == ""
    assert sl.encode_rating(0, sl.GREATER) == "0"
    assert sl.encode_rating(3, sl.IS) == "3"
    assert [sl.decode_rating(value) for value in ("", "0", "5")] == [0, 0, 5]
    assert sl.COLOURS[4] == "Yellow"
    assert sl.encode_tag("3882759978") == sl.encode_tag(3882759978) == "-412207318"
    assert sl.decode_tag("-412207318") == "3882759978"
    assert sl.encode_tag(20417356) == sl.decode_tag("20417356") == "20417356"
    assert sl.encode_date(date(2026, 2, 3)) == "2026-02-03"
    assert sl.decode_date("2026-02-03") == date(2026, 2, 3)
    assert make_condition("stockDate", sl.IN_LAST, "12", unit="month").unit == "month"


@pytest.mark.parametrize(
    ("codec", "args"),
    [
        (sl.encode_bpm, ("fast",)),
        (sl.encode_bpm, ("-1",)),
        (sl.encode_bpm, (float("nan"),)),
        (sl.decode_bpm, ("128.5",)),
        (sl.decode_time, ("2:00",)),
        (sl.encode_time, (1, 60)),
        (sl.encode_rating, (6, sl.IS)),
        (sl.decode_rating, ("6",)),
        (sl.encode_tag, (2**32,)),
        (sl.encode_tag, ("tag",)),
        (sl.decode_date, ("2026-02-30",)),
        (sl.decode_date, ("20260203",)),
    ],
)
def test_value_codecs_refuse(codec, args: tuple) -> None:
    with pytest.raises(SmartListError):
        codec(*args)


@pytest.mark.parametrize(
    ("prop", "op", "left", "right", "unit"),
    [
        ("bpm", 3, "128.5", None, None),
        ("bpm", 5, "12000", "", None),
        ("bpm", 5, "12000", None, None),
        ("year", 1, "", None, None),
        ("year", 1, "\u0662\u0660", None, None),  # digits, but not 0-9
        ("rating", 1, "6", None, None),
        ("rating", 3, "", None, None),
        ("grouping", 1, "9", None, None),
        ("myTag", 8, "3882759978", None, None),  # unsigned
        ("myTag", 8, "007", None, None),
        ("stockDate", 1, "7", None, None),
        ("stockDate", 6, "2026-01-01", None, "day"),
        ("stockDate", 6, "7", None, None),
        ("stockDate", 6, "7", None, "week"),
        ("genre", 1, "text", "second", None),
        ("genre", 1, "text", None, "day"),
        ("nonsense", 1, "text", None, None),
    ],
)
def test_wrong_value_formats_are_refused(prop, op, left, right, unit) -> None:
    with pytest.raises(SmartListError):
        make_condition(prop, op, left, right, unit)
    data = {"property": prop, "operator": op, "left": left, "right": right, "unit": unit}
    with pytest.raises(SmartListError):
        from_json(_json(data))


# ── T4 ────────────────────────────────────────────────────────────────────


def test_serialize_layout_and_defaults() -> None:
    rule = SmartRule(
        conditions=(
            make_condition("bpm", sl.GREATER, "15900"),
            make_condition("bpm", sl.IN_RANGE, "12000", "12850"),
            make_condition("rating", sl.IS, "3"),
            make_condition("rating", sl.IS, ""),
            make_condition("genre", sl.CONTAINS, "text"),
            make_condition("stockDate", sl.IN_LAST, "12", unit="month"),
        )
    )
    assert serialize(rule, 5) == (
        '<NODE Id="5" LogicalOperator="1" AutomaticUpdate="0">'
        '<CONDITION PropertyName="bpm" Operator="3" ValueUnit="0" ValueLeft="15900" ValueRight="0"/>'
        '<CONDITION PropertyName="bpm" Operator="5" ValueUnit="0" ValueLeft="12000" ValueRight="12850"/>'
        '<CONDITION PropertyName="rating" Operator="1" ValueUnit="" ValueLeft="3" ValueRight="0"/>'
        '<CONDITION PropertyName="rating" Operator="1" ValueUnit="" ValueLeft="" ValueRight=""/>'
        '<CONDITION PropertyName="genre" Operator="8" ValueUnit="" ValueLeft="text" ValueRight=""/>'
        '<CONDITION PropertyName="stockDate" Operator="6" ValueUnit="month" ValueLeft="12" ValueRight=""/>'
        "</NODE>"
    )


def test_automatic_update_is_kept_as_stored() -> None:
    ticked = parse(_node(_xml("genre", 1), attrs='LogicalOperator="2" AutomaticUpdate="1"'))
    assert (ticked.logical, ticked.automatic_update) == (2, "1")
    assert 'LogicalOperator="2" AutomaticUpdate="1"' in serialize(ticked)
    assert parse(_node(_xml("genre", 1), attrs='LogicalOperator="1"')).automatic_update == "0"
    # omitted by the client: the caller's default, the stored value on an update
    assert from_json(_json(GENRE)).automatic_update == "0"
    assert from_json(_json(GENRE), "1").automatic_update == "1"
    assert from_json(_json(GENRE, automatic_update="0"), "1").automatic_update == "0"


# ── T5 ────────────────────────────────────────────────────────────────────


def test_values_escaped_and_control_chars_rejected() -> None:
    nasty = '"/><CONDITION PropertyName="x"/> & < > &amp; \' ä 💿'
    rule = SmartRule(conditions=(make_condition("name", sl.IS, nasty),))
    xml = serialize(rule)
    assert xml.count("<CONDITION") == 1
    assert (
        'ValueLeft="&quot;/&gt;&lt;CONDITION PropertyName=&quot;x&quot;/&gt; '
        "&amp; &lt; &gt; &amp;amp; ' ä 💿\"" in xml
    )
    assert parse(xml) == rule
    for bad in [chr(n) for n in range(0x20)] + ["\ud800", "\uffff", "x" * 1025]:
        with pytest.raises(SmartListError):
            make_condition("name", sl.IS, bad)
        with pytest.raises(SmartListError):
            serialize(SmartRule(conditions=(SmartCondition("new", 1, "", bad, "", raw=True),)))
        with pytest.raises(SmartListError):
            from_json(_json({**GENRE, "left": bad}))
    assert make_condition("name", sl.IS, "x" * 1024).left == "x" * 1024


def test_serialize_never_writes_more_than_parse_reads() -> None:
    long = make_condition("name", sl.IS, "x" * 1024)
    assert len(parse(serialize(SmartRule(conditions=(long,) * 50))).conditions) == 50
    with pytest.raises(SmartListError, match="64 KiB"):
        serialize(SmartRule(conditions=(long,) * 100))


# ── T6 ────────────────────────────────────────────────────────────────────

_OK = _xml("genre", 1, "text")


@pytest.mark.parametrize(
    "xml",
    [
        '<!DOCTYPE NODE [<!ENTITY a "aaaa">]>' + _node(_xml("genre", 1, "&a;")),
        '<!ENTITY a "aaaa">' + _node(_OK),
        "<!DOCTYPE NODE>" + _node(_OK),
        _node("<!-- note -->", _OK),
        _node("<![CDATA[x]]>", _OK),
        _node("<?php x?>", _OK),
        _node(_xml("genre", 1, "&unknown;")),
        _node(_xml("genre", 1, "x" * 70_000)),
        _node(_xml("genre", 1, "ä" * 40_000)),
        _node(*[_OK] * 101),
        "<OTHER/>",
        _node(_node(_OK)),
        _node(_OK.replace("/>", "><X/></CONDITION>")),
        _node(_OK, "text"),
        _node("text", _OK),
        _node(_OK.replace("/>", ' Extra="1"/>')),
        _node(_OK.replace(' ValueRight=""', "")),
        _node(_OK, attrs='LogicalOperator="1" AutomaticUpdate="0" Extra="1"'),
        _node(_OK, attrs='LogicalOperator="1" AutomaticUpdate="2"'),
        _node(_OK, attrs='LogicalOperator="1" AutomaticUpdate=""'),
        _node(_OK, attrs='LogicalOperator="3" AutomaticUpdate="0"'),
        _node(_OK, attrs='AutomaticUpdate="0"'),
        _node(_xml("genre", 1, "two\nlines")),
        _node(_OK)[:-3],
        "\ud800",
        "",
        "   ",
        None,
        b"<NODE/>",
    ],
    ids=lambda xml: repr(xml)[-60:],  # pytest puts the id into an environment variable
)
def test_parse_refuses_hostile_xml(xml) -> None:
    with pytest.raises(SmartListParseError):
        parse(xml)


def test_parse_refuses_values_it_could_not_write_back() -> None:
    for value in ("a&#10;b", "x" * 1025):
        with pytest.raises(SmartListError):
            parse(_node(_xml("genre", 1, value)))


def test_parse_accepts_the_limits_and_the_library_file_root() -> None:
    assert len(parse(_node(*[_OK] * 100)).conditions) == 100
    pretty = '<SmartList LogicalOperator="2">\n  ' + _OK + "\n</SmartList>"
    assert parse(pretty) == SmartRule(2, "0", (make_condition("genre", 1, "text"),))


# ── T7 ────────────────────────────────────────────────────────────────────

RAW_XML = [
    _xml("futureThing", 3, "1 &amp; 2", "x", "unit"),
    _xml("myTag", 1, "20417356"),  # operator the property does not have
    _xml("genre", 12, "text"),
    _xml("genre", "08", "text"),  # not the code 8: the text must survive
    _xml("genre", "", "text"),
    _xml("stockDate", 6, "3", "", "week"),
    _xml("bpm", 1, "fast"),
]


def test_unknown_rows_kept_raw() -> None:
    attrs = 'LogicalOperator="2" AutomaticUpdate="1"'
    rule = parse(_node(_xml("genre", 1, "old"), *RAW_XML, attrs=attrs))
    assert [cond.raw for cond in rule.conditions] == [False] + [True] * len(RAW_XML)
    data = to_json(rule)
    data["conditions"][0]["left"] = "new"
    edited = from_json(json.loads(json.dumps(data)))
    assert serialize(edited, 1) == _node(_xml("genre", 1, "new"), *RAW_XML, attrs=attrs)


def test_raw_must_be_said_and_is_not_believed() -> None:
    unknown = {"property": "futureThing", "operator": 1, "left": "x"}
    with pytest.raises(SmartListError, match="unknown property"):
        from_json(_json(unknown))
    assert from_json(_json({**unknown, "raw": True})).conditions[0].raw
    # a condition the model knows stays editable, whatever the client claims
    assert not from_json(_json({**GENRE, "raw": True})).conditions[0].raw


@pytest.mark.parametrize(
    "data",
    [
        None,
        [],
        {"logical": 1},
        {"logical": 1, "conditions": []},
        {"logical": 1, "conditions": [GENRE] * 101},
        {"logical": 3, "conditions": [GENRE]},
        {"logical": True, "conditions": [GENRE]},
        {"logical": "all", "conditions": [GENRE]},
        {"conditions": [GENRE]},
        _json(GENRE, automatic_update=1),
        _json(GENRE, automatic_update=None),
        _json(GENRE, extra=1),
        _json({**GENRE, "extra": 1}),
        _json({**GENRE, "raw": "yes"}),
        _json({**GENRE, "left": 5}),
        _json({**GENRE, "unit": 0}),
        _json({**GENRE, "unit": 0, "raw": True}),
        _json({**GENRE, "operator": True}),
        _json({**GENRE, "operator": None}),
        _json({**GENRE, "property": None}),
        _json("genre"),
    ],
)
def test_from_json_refuses(data) -> None:
    with pytest.raises(SmartListError):
        from_json(data)


# ── T8 ────────────────────────────────────────────────────────────────────


def test_id_signed_int32() -> None:
    rule = SmartRule(conditions=(make_condition("genre", sl.IS, "text"),))

    def written(list_id) -> str:
        return re.search(r'Id="([^"]*)"', serialize(rule, list_id))[1]

    assert written(4122128125) == written("4122128125") == "-172839171"
    assert written(2**31 - 1) == "2147483647"
    assert written(2**31) == "-2147483648"
    assert written(1234) == "1234"
    assert written(None) == "0"
    for bad in (2**32, -(2**31) - 1, "root"):
        with pytest.raises(SmartListError):
            serialize(rule, bad)


# ── T9 ────────────────────────────────────────────────────────────────────


def _app(field: str, op: str, left="", right="", unit="0") -> dict:
    return {
        "Field": field,
        "Operator": op,
        "ValueLeft": left,
        "ValueRight": right,
        "ValueUnit": unit,
    }


@pytest.mark.parametrize(
    ("old", "expected"),
    [
        (_app("1", "1", "text"), ("name", 1, "", "text", "")),
        (_app("2", "2", "text"), ("artist", 2, "", "text", "")),
        (_app("3", "5", "text"), ("album", 8, "", "text", "")),
        (_app("4", "6", "text"), ("genre", 9, "", "text", "")),
        (_app("5", "7", "text"), ("comments", 10, "", "text", "")),
        (_app("12", "8", "text"), ("key", 11, "", "text", "")),
        (_app("15", "1", None), ("label", 1, "", "", "")),
        (_app("6", "3", "5"), ("counter", 3, "", "5", "")),
        (_app("9", "0", "1990", "1999"), ("year", 5, "", "1990", "1999")),
        (_app("13", "4", "120"), ("duration", 4, "", "120", "")),
        (_app("8", "0", "120", "130.5"), ("bpm", 5, "0", "12000", "13050")),
        (_app("8", "1", 128), ("bpm", 1, "0", "12800", "0")),
        (_app("14", "1", "4"), ("grouping", 1, "", "4", "")),
        (_app("10", "3", "30", unit="1"), ("stockDate", 6, "day", "30", "")),
        (_app("10", "4", "2", unit="2"), ("stockDate", 7, "day", "14", "")),
        (_app("10", "3", "6", unit="3"), ("stockDate", 6, "month", "6", "")),
        # rating: stars, or the 0-255 scale of the XML file (51 per star)
        (_app("7", "1", "4"), ("rating", 1, "", "4", "0")),
        (_app("7", "1", "204"), ("rating", 1, "", "4", "0")),
        (_app("7", "2", "0"), ("rating", 2, "", "", "")),
        (_app("7", "3", "100"), ("rating", 3, "", "1", "0")),  # > 100: from 102 = 2 stars
        (_app("7", "4", "100"), ("rating", 4, "", "2", "0")),  # < 100: up to 51 = 1 star
        (_app("7", "0", "100", "210"), ("rating", 5, "", "2", "4")),
    ],
)
def test_from_app_criteria(old: dict, expected: tuple) -> None:
    rule, report = from_app_criteria({"LogicalOperator": "all", "conditions": [old]})
    assert rule.conditions == (SmartCondition(*expected),)
    assert report == []
    assert parse(serialize(rule)) == rule


def test_from_app_criteria_reports_what_has_no_twin() -> None:
    rule, report = from_app_criteria(
        {
            "LogicalOperator": "any",
            "AutomaticUpdate": "1",
            "conditions": [
                _app("11", "3", "320"),
                _app("4", "1", "secret-text"),
                _app("10", "0", "1", "7", "1"),
                _app("99", "1", "x"),
                _app("8", "5", "120"),
                _app("8", "1", ""),
                _app("4", "1", "line\nbreak"),
                "nonsense",
                _app("10", "3", "30"),  # unit never stored: the editor showed "days"
                _app("13", "3", "120.5"),
                _app("7", "1", "100"),
            ],
        }
    )
    assert (rule.logical, rule.automatic_update) == (2, "0")
    assert [(c.property, c.left, c.unit) for c in rule.conditions] == [
        ("genre", "secret-text", ""),
        ("stockDate", "30", "day"),
        ("duration", "120", ""),
        ("rating", "2", ""),
    ]
    assert len(report) == 10
    assert [line.split(":")[0] for line in report] == [
        f"condition {n}" for n in (1, 3, 4, 5, 6, 7, 8, 9, 10, 11)
    ]
    assert "Bitrate" in report[0]
    assert "relative date range" in report[1]
    assert not any("secret" in line for line in report)


def test_from_app_criteria_edges() -> None:
    assert from_app_criteria({}) == (SmartRule(), [])
    for bad in (None, [], {"conditions": "x"}, {"conditions": [_app("4", "1")] * 101}):
        with pytest.raises(SmartListError):
            from_app_criteria(bad)


# ── Random round trips ────────────────────────────────────────────────────

_ALPHABET = "abc XYZ 019 äöüßé 日本 💿 &<>\"' = / ; &amp; \u00a0\u0085\u2028"


def _random_condition(rng: random.Random) -> SmartCondition:
    def text() -> str:
        return "".join(rng.choices(_ALPHABET, k=rng.randrange(0, 20)))

    if rng.random() < 0.2:
        op = rng.choice(["", "0", "12", "x&y", "08"])
        return SmartCondition(text(), op, text(), text(), text(), raw=True)
    prop = rng.choice(list(sl.PROPERTIES))
    spec = sl.PROPERTIES[prop]
    op = rng.choice(spec.operators)

    def value() -> str:
        if spec.kind == "text":
            return text()
        if spec.kind == "rating":
            return sl.encode_rating(rng.randrange(6), op)
        if spec.kind == "tag":
            return sl.encode_tag(rng.randrange(2**32))
        if spec.kind == "colour":
            return str(rng.randint(1, 8))
        if spec.kind == "date" and op not in (sl.IN_LAST, sl.NOT_IN_LAST):
            return sl.encode_date(date.fromordinal(rng.randrange(700_000, 760_000)))
        return str(rng.randrange(100_000))

    unit = rng.choice(sl.UNITS) if op in (sl.IN_LAST, sl.NOT_IN_LAST) else None
    return make_condition(prop, op, value(), value() if op == sl.IN_RANGE else None, unit)


def test_random_rules_round_trip() -> None:
    rng = random.Random(20261226)
    for _ in range(2000):
        rule = SmartRule(
            logical=rng.choice([1, 2]),
            automatic_update=rng.choice(["0", "1"]),
            conditions=tuple(_random_condition(rng) for _ in range(rng.randint(1, 8))),
        )
        list_id = rng.randrange(2**32)
        xml = serialize(rule, list_id)
        assert parse(xml) == rule
        assert serialize(parse(xml), list_id) == xml
        assert from_json(json.loads(json.dumps(to_json(rule)))) == rule


def test_random_damage_never_raises_anything_else() -> None:
    rng = random.Random(7)
    for _ in range(3000):
        xml = list(rng.choice(ROWS)["xml"])
        for _ in range(rng.randint(1, 3)):
            xml[rng.randrange(len(xml))] = rng.choice(["", "<", '"', "&", "\x00", "\n", "9", "!"])
        try:
            rule = parse("".join(xml))
        except SmartListError:
            continue
        assert parse(serialize(rule)) == rule


def test_module_imports_standard_library_only() -> None:
    tree = ast.parse(Path(sl.__file__).read_text(encoding="utf-8"))
    names = [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
    names += [n.module or "." for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
    assert {name.split(".")[0] for name in names} <= sys.stdlib_module_names
