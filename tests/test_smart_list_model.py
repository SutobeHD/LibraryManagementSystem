"""The rule table of the editor (frontend/src/utils/smartListModel.js) against the backend.

``tests/fixtures/smart_list_model.json`` holds what ``app/smart_list_rules.py`` knows and
how it judges a set of values. This test compares the file with the module,
``smartListModel.test.js`` compares the editor with the file: a change on one side alone
turns one of them red. After a wanted change of the module, write the file again:

    python -m tests.test_smart_list_model
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app import smart_list_rules as sl

FIXTURES = Path(__file__).parent / "fixtures"
RULES = FIXTURES / "rekordbox_smart_lists.json"
MODEL = FIXTURES / "smart_list_model.json"

OPERATOR_NAMES = (
    "IS",
    "IS_NOT",
    "GREATER",
    "LESS",
    "IN_RANGE",
    "IN_LAST",
    "NOT_IN_LAST",
    "CONTAINS",
    "NOT_CONTAINS",
    "STARTS_WITH",
    "ENDS_WITH",
)
# One property per kind and per way its values are read.
READINGS = (
    ("name", sl.IS),
    ("bpm", sl.IS),
    ("duration", sl.LESS),
    ("year", sl.GREATER),
    ("rating", sl.IS),
    ("rating", sl.GREATER),
    ("stockDate", sl.IS),
    ("stockDate", sl.IN_LAST),
    ("myTag", sl.CONTAINS),
    ("grouping", sl.IS),
)
# fmt: off
STORED_VALUES = (
    "", "0", "5", "6", "8", "9", "007", "12", "-1", "+5", "1.5", " 5", "5 ", "5\n", "1_0", "1e3",
    "999999999", "1234567890", "-2147483648", "-2147483649", "2147483647", "2147483648", "-0",
    "2026-02-28", "2026-02-30", "2024-02-29", "0000-01-01", "0001-01-01", "9999-12-31",
    "2026-2-3", "2026-13-01", "x", "ü & \"<日本>\"", "\U0001f600", "\t", "\x7f", "\ud800",
    "\ufffe", "\uffff", "\u0663",
)
BPM_INPUTS = (
    "128", "128.5", "128.004", "128.005", "128.995", "0.29", "1.005", ".5", "5.", "0", " 90 ",
    "9999999.99", "9999999.995", "10000000", "", ".", "-1", "1,5", "x", "Infinity",
)
# fmt: on
TIME_INPUTS = ((2, 0), (0, 59), (0, 60), (125, 5), (0, 0), (16666666, 39), (16666666, 40))
TEXT_SIZES = ("", "a", "&", "<", ">", '"', "'", "&amp;", "\x7f", "ü", "日本", "\U0001f600")
LONGEST_LIST_ID = -(2**31)
TAG_INPUTS = ("3882759978", "-412207318", "20417356", "4294967295", "4294967296", "0", "", "x")


def _value_or_none(encode: Callable[..., str], *args: Any) -> str | None:
    """What the backend stores for an input, ``None`` when it refuses it."""
    try:
        return encode(*args)
    except sl.SmartListValueError:
        return None


def _stored_bpm(text: str) -> str:
    return sl.make_condition("bpm", sl.IS, sl.encode_bpm(text)).left


def _stored_time(minutes: int, seconds: int) -> str:
    return sl.make_condition("duration", sl.IS, sl.encode_time(minutes, seconds)).left


def _readable(prop: str, op: int, unit: str, left: str, right: str) -> bool:
    """Whether the backend can interpret a stored condition (it keeps the others raw)."""
    json_condition = {
        "property": prop,
        "operator": op,
        "unit": unit,
        "left": left,
        "right": right,
        "raw": True,  # decided by content, never by this claim
    }
    try:
        rule = sl.from_json({"logical": sl.ALL, "conditions": [json_condition]})
    except sl.SmartListValueError:
        return False
    return not rule.conditions[0].raw


def _size(rule: sl.SmartRule) -> int:
    """Bytes of the stored text with the longest playlist id, which the editor assumes."""
    return len(sl.serialize(rule, LONGEST_LIST_ID).encode("utf-8"))


def _text_rule(*texts: str) -> sl.SmartRule:
    return sl.SmartRule(
        conditions=tuple(sl.make_condition("name", sl.CONTAINS, text) for text in texts)
    )


def _full_rules() -> list[dict[str, Any]]:
    """Text lengths of the largest rule the backend saves, and of one a byte larger."""
    count = sl.MAX_XML_BYTES // sl.MAX_VALUE_CHARS
    rest = sl.MAX_XML_BYTES - _size(_text_rule(*[""] * count))
    longest = [min(sl.MAX_VALUE_CHARS, rest - i * sl.MAX_VALUE_CHARS) for i in range(count)]
    # Overhead takes the room of the last texts: those come out negative and stay empty.
    lengths = [max(length, 0) for length in longest]
    larger = [*lengths[:-1], lengths[-1] + 1]
    return [
        {"lengths": case, "accepted": _is_saved(_text_rule(*("x" * length for length in case)))}
        for case in (lengths, larger)
    ]


def _is_saved(rule: sl.SmartRule) -> bool:
    try:
        sl.serialize(rule, LONGEST_LIST_ID)
    except sl.SmartListValueError:
        return False
    return True


def _split(cases: list[Any], good: Callable[[Any], bool]) -> dict[str, list[Any]]:
    return {
        "readable": [case for case in cases if good(case)],
        "unreadable": [case for case in cases if not good(case)],
    }


def _new_conditions() -> list[dict[str, Any]]:
    """Every property with every operator, fields left out so the backend fills them."""
    samples = {
        "text": ("a", "b"),
        "bpm": ("12850", "13000"),
        "duration": ("125", "3600"),
        "number": ("2020", "2026"),
        "rating": ("3", "5"),
        "date": ("2024-02-29", "2026-12-31"),
        "tag": ("-412207318", ""),
        "colour": ("4", ""),
    }
    conditions = []
    for prop, spec in sl.PROPERTIES.items():
        left, right = samples[spec.kind]
        for op in spec.operators:
            relative = op in (sl.IN_LAST, sl.NOT_IN_LAST)
            conditions.append(
                sl.make_condition(
                    prop,
                    op,
                    "12" if relative else left,
                    right if op == sl.IN_RANGE else None,
                    "month" if relative else None,
                )
            )
    conditions.append(sl.make_condition("rating", sl.IS, sl.encode_rating(0, sl.IS)))
    conditions.append(sl.make_condition("rating", sl.LESS, sl.encode_rating(0, sl.LESS)))
    return sl.to_json(sl.SmartRule(conditions=tuple(conditions)))["conditions"]


def build() -> dict[str, list[Any]]:
    """Everything the editor has to agree with, from the module itself."""
    ranges = (("name", sl.IS, "5"), ("bpm", sl.IS, "5"), ("rating", sl.IS, "5"))
    ranges += (("bpm", sl.IN_RANGE, "5"), ("stockDate", sl.IN_LAST, "5"))
    ranges += (("stockDate", sl.IN_RANGE, "2026-01-01"), ("rating", sl.IN_RANGE, "5"))
    unit_and_right = [
        (unit, right)
        for unit in ("", "0", "day", "month", "week")
        for right in ("", "0", "5", "2026-01-01")
    ]
    rows = json.loads(RULES.read_text(encoding="utf-8"))["rows"]
    rules = [sl.parse(row["xml"]) for row in rows]
    return {
        "about": [
            "Written by tests/test_smart_list_model.py from app/smart_list_rules.py; do not edit.",
            "Read by that test and by frontend/src/utils/smartListModel.test.js.",
        ],
        "logical": [{"ALL": sl.ALL, "ANY": sl.ANY}],
        "operators": [{name: getattr(sl, name) for name in OPERATOR_NAMES}],
        "units": list(sl.UNITS),
        "colours": [[str(number), name] for number, name in sl.COLOURS.items()],
        "limits": [
            {
                "conditions": sl.MAX_CONDITIONS,
                "value_chars": sl.MAX_VALUE_CHARS,
                "rule_bytes": sl.MAX_XML_BYTES,
            }
        ],
        "properties": [
            {
                "property": name,
                "label": spec.label,
                "kind": spec.kind,
                "operators": list(spec.operators),
            }
            for name, spec in sl.PROPERTIES.items()
        ],
        "stored_values": [
            {
                "property": prop,
                "operator": op,
                **_split(
                    list(STORED_VALUES),
                    lambda left, prop=prop, op=op: _readable(
                        prop,
                        op,
                        "day" if op == sl.IN_LAST else "",
                        left,
                        "",
                    ),
                ),
            }
            for prop, op in READINGS
        ],
        "unit_and_right": [
            {
                "property": prop,
                "operator": op,
                "left": left,
                **_split(
                    [list(pair) for pair in unit_and_right],
                    lambda pair, prop=prop, op=op, left=left: _readable(
                        prop, op, pair[0], left, pair[1]
                    ),
                ),
            }
            for prop, op, left in ranges
        ],
        "bpm_inputs": [[text, _value_or_none(_stored_bpm, text)] for text in BPM_INPUTS],
        "time_inputs": [[*time, _value_or_none(_stored_time, *time)] for time in TIME_INPUTS],
        "rating_inputs": [
            [stars, op, _value_or_none(sl.encode_rating, stars, op)]
            for op in (sl.IS, sl.IS_NOT, sl.GREATER, sl.LESS)
            for stars in range(-1, 7)
        ],
        "tag_inputs": [[text, _value_or_none(sl.encode_tag, text)] for text in TAG_INPUTS],
        "new_conditions": _new_conditions(),
        "text_sizes": [[text, _size(_text_rule(text))] for text in TEXT_SIZES],
        "full_rules": _full_rules(),
        "rules": [sl.to_json(rule) for rule in rules],
        "rule_sizes": [_size(rule) for rule in rules],
    }


def _text(model: dict[str, list[Any]]) -> str:
    """One entry per line, so a change shows as a small diff."""
    parts = [
        f"  {json.dumps(key)}: [\n"
        + ",\n".join(f"    {json.dumps(item)}" for item in items)
        + "\n  ]"
        for key, items in model.items()
    ]
    return "{\n" + ",\n".join(parts) + "\n}\n"


def test_editor_table_is_the_table_of_the_backend() -> None:
    stored = json.loads(MODEL.read_text(encoding="utf-8"))
    built = json.loads(_text(build()))
    assert stored.keys() == built.keys()
    for key, items in built.items():
        assert stored[key] == items, f"{key}: run python -m tests.test_smart_list_model"


def test_the_file_covers_the_whole_vocabulary() -> None:
    codes = {name: value for name, value in vars(sl).items() if name in OPERATOR_NAMES}
    used = {op for operators in sl.OPERATORS_BY_KIND.values() for op in operators}
    assert set(codes.values()) == used
    assert {sl.PROPERTIES[prop].kind for prop, _ in READINGS} == set(sl.OPERATORS_BY_KIND)


def test_the_full_rules_sit_on_the_limit() -> None:
    fits, too_large = _full_rules()
    assert (fits["accepted"], too_large["accepted"]) == (True, False)
    assert _size(_text_rule(*("x" * length for length in fits["lengths"]))) == sl.MAX_XML_BYTES


if __name__ == "__main__":
    MODEL.write_text(_text(build()), encoding="utf-8", newline="\n")
