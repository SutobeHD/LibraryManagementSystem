"""Rules of Rekordbox's intelligent playlists: model, codec, evaluator and converter.

Rekordbox keeps the rule of an intelligent playlist as one line of XML in
``djmdPlaylist.SmartList``::

    <NODE Id="-172839171" LogicalOperator="1" AutomaticUpdate="0"><CONDITION
    PropertyName="stockDate" Operator="6" ValueUnit="month" ValueLeft="12" ValueRight=""/></NODE>

(pyrekordbox issue #131, a real row; the line break is only for this comment.) This
module reads that text into :class:`SmartRule`, writes it back in the same shape, finds
the tracks it matches and converts the rules of the app's old smart-playlist editor.
Standard library only, no I/O, no import from the rest of the app.

Sources, named in the comments below: "Findings" = the dated entries in
``docs/research/implement/inprogress_smart-playlists-rekordbox-format.md`` (38 rows of a
real library, the property table inside ``rekordbox.exe``). What no source proves is
marked UNPROVEN.

Nothing is dropped silently. A condition the model cannot interpret is kept with
``raw=True`` and written back as it was; text that cannot be written back unchanged is
refused with :class:`SmartListError`, so the caller leaves the stored rule alone.
"""

from __future__ import annotations

import calendar
import logging
import math
import re
import xml.etree.ElementTree as ET
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Literal

logger = logging.getLogger(__name__)

# Caps of this app, not of Rekordbox: a stored rule is a few hundred characters.
MAX_XML_BYTES = 64 * 1024
MAX_CONDITIONS = 100
MAX_VALUE_CHARS = 1024

Kind = Literal["text", "bpm", "duration", "number", "rating", "date", "tag", "colour"]


class SmartListError(ValueError):
    """A rule that cannot be read, written or converted without loss."""


class SmartListParseError(SmartListError):
    """Stored rule XML that is hostile, damaged or holds more than the model can keep."""


class SmartListValueError(SmartListError):
    """A property, operator or value Rekordbox's rule format does not have."""


# ── Rekordbox's vocabulary ────────────────────────────────────────────────

ALL, ANY = 1, 2  # LogicalOperator (OQ1; the 38 real rows only hold 1)

# Operator codes (OQ1: pyrekordbox smartlist.py, Rekordbox 7.2.18 manual p. 58-59).
IS, IS_NOT, GREATER, LESS, IN_RANGE, IN_LAST, NOT_IN_LAST = 1, 2, 3, 4, 5, 6, 7
CONTAINS, NOT_CONTAINS, STARTS_WITH, ENDS_WITH = 8, 9, 10, 11

_TEXT_OPS = (IS, IS_NOT, CONTAINS, NOT_CONTAINS, STARTS_WITH, ENDS_WITH)
_NUMBER_OPS = (IS, IS_NOT, GREATER, LESS, IN_RANGE)
OPERATORS_BY_KIND: dict[Kind, tuple[int, ...]] = {
    "text": _TEXT_OPS,
    "bpm": _NUMBER_OPS,
    "duration": _NUMBER_OPS,
    "number": _NUMBER_OPS,
    "rating": _NUMBER_OPS,
    "date": (*_NUMBER_OPS, IN_LAST, NOT_IN_LAST),
    "tag": (CONTAINS, NOT_CONTAINS),
    "colour": (IS, IS_NOT),
}
_OPERATOR_BY_TEXT = {str(op): op for op in range(IS, ENDS_WITH + 1)}

UNITS = ("day", "month")  # ValueUnit of IN_LAST / NOT_IN_LAST (rekordbox.exe, OQ1 + OQ6)

# djmdColor ids, the same table as app/main.py and app/usb_pdb.py.
COLOURS = {
    1: "Pink",
    2: "Red",
    3: "Orange",
    4: "Yellow",
    5: "Green",
    6: "Aqua",
    7: "Blue",
    8: "Purple",
}


@dataclass(frozen=True)
class PropertySpec:
    """One property of Rekordbox's intelligent-playlist dialog."""

    label: str  # as the dialog shows it
    kind: Kind

    @property
    def operators(self) -> tuple[int, ...]:
        return OPERATORS_BY_KIND[self.kind]


# PropertyName -> dialog label, from the table inside rekordbox.exe 7.2.10 / 7.2.20
# (Findings "OQ1 + OQ6 deepened"). Not what one would guess: Composer = producer,
# Color = grouping, Time = duration, DJ play count = counter, Date Added = stockDate.
PROPERTIES: dict[str, PropertySpec] = {
    "name": PropertySpec("Track Title", "text"),
    "artist": PropertySpec("Artist", "text"),
    "album": PropertySpec("Album", "text"),
    "genre": PropertySpec("Genre", "text"),
    "albumArtist": PropertySpec("Album artist", "text"),
    "comments": PropertySpec("Comments", "text"),
    "producer": PropertySpec("Composer", "text"),
    "mixName": PropertySpec("Mix name", "text"),
    "remixedBy": PropertySpec("Remixer", "text"),
    "label": PropertySpec("Label", "text"),
    "key": PropertySpec("Key", "text"),
    "originalArtist": PropertySpec("Original artist", "text"),
    "fileName": PropertySpec("File name", "text"),
    "bpm": PropertySpec("BPM", "bpm"),
    "duration": PropertySpec("Time", "duration"),
    "year": PropertySpec("Year", "number"),
    "counter": PropertySpec("DJ play count", "number"),
    "rating": PropertySpec("Rating", "rating"),
    "stockDate": PropertySpec("Date Added", "date"),
    "dateCreated": PropertySpec("Date Created", "date"),
    "dateReleased": PropertySpec("Release Date", "date"),
    "myTag": PropertySpec("My Tag", "tag"),
    "grouping": PropertySpec("Color", "colour"),
}


# ── Model ─────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class SmartCondition:
    """One ``<CONDITION>``; the values are Rekordbox's encoded strings.

    ``operator`` is a code 1-11, or the stored text when Rekordbox's table does not have
    it. ``raw`` marks a condition the model cannot interpret (unknown property, operator
    or value format): never offered for editing, always written back unchanged.
    """

    property: str
    operator: int | str
    unit: str = ""
    left: str = ""
    right: str = ""
    raw: bool = False


@dataclass(frozen=True)
class SmartRule:
    """A whole rule. ``automatic_update`` is Rekordbox's "Update automatically" box.

    The box is the user's setting: kept as stored, "0" only for a rule that never had
    one. What "1" changes inside Rekordbox is UNPROVEN (Findings 2026-12-17).
    """

    logical: int = ALL
    automatic_update: str = "0"
    conditions: tuple[SmartCondition, ...] = ()


# ── Value codecs ──────────────────────────────────────────────────────────

_INT32_LIMIT = 2**31
_UINT32_LIMIT = 2**32
_WHOLE_NUMBER = re.compile("[0-9]{1,9}")
_ID = re.compile("-?[0-9]{1,10}")


def to_signed32(number: int | str) -> int:
    """Playlist or My Tag id -> the signed 32-bit form Rekordbox writes (OQ1, 38/38 rows)."""
    # int() alone would also take 1.7, True and "1_000".
    if isinstance(number, str):
        if not _ID.fullmatch(number):
            raise SmartListValueError("id is not a whole number")
    elif isinstance(number, bool) or not isinstance(number, int):
        raise SmartListValueError("id is not a whole number")
    n = int(number)
    if not -_INT32_LIMIT <= n < _UINT32_LIMIT:
        raise SmartListValueError("id does not fit into 32 bits")
    return n - _UINT32_LIMIT if n >= _INT32_LIMIT else n


def to_unsigned32(number: int | str) -> int:
    """The other way: signed value of a rule -> id as in the database tables."""
    return to_signed32(number) % _UINT32_LIMIT


def _decimal(value: Any) -> Decimal:
    """A finite number >= 0 from user input, JSON or an old rule."""
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:  # ValueError: int with > 4300 digits
        raise SmartListValueError("value is not a number") from exc
    if not number.is_finite() or not 0 <= number < 10**9:
        raise SmartListValueError("value is not a number in the allowed range")
    return number


def _whole(value: str) -> int:
    """A stored whole number, as Rekordbox writes it."""
    if not _WHOLE_NUMBER.fullmatch(value):
        raise SmartListValueError("value must be a whole number")
    return int(value)


def encode_bpm(bpm: float | str) -> str:
    """128.5 -> "12850" (OQ1: BPM x 100)."""
    return str(int((_decimal(bpm) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP)))


def decode_bpm(value: str) -> float:
    """ "12850" -> 128.5."""
    return _whole(value) / 100


def encode_time(minutes: int, seconds: int) -> str:
    """2 min 0 s -> "120" (OQ1: seconds; the dialog has a field for each)."""
    if minutes < 0 or not 0 <= seconds < 60:
        raise SmartListValueError("time needs minutes >= 0 and seconds 0-59")
    return str(minutes * 60 + seconds)


def decode_time(value: str) -> tuple[int, int]:
    """ "120" -> (2, 0)."""
    return divmod(_whole(value), 60)


def encode_rating(stars: int, operator: int) -> str:
    """Stars -> value. "No stars" is the empty string for is / is not.

    2 of the 3 "no stars" rows of the real library; the third holds "0" with the filler
    "0", which reads the same and is written back as it was.
    """
    if stars not in range(6):
        raise SmartListValueError("rating must be 0 to 5 stars")
    return "" if stars == 0 and operator in (IS, IS_NOT) else str(int(stars))


def decode_rating(value: str) -> int:
    """Value -> stars; "" is no stars."""
    if value and not re.fullmatch("[0-5]", value):
        raise SmartListValueError("rating must be 0 to 5 stars")
    return int(value or 0)


def encode_tag(tag_id: int | str) -> str:
    """My Tag 3882759978 -> "-412207318"."""
    return str(to_signed32(tag_id))


def decode_tag(value: str) -> str:
    """ "-412207318" -> "3882759978", the form rbox hands out."""
    return str(to_unsigned32(value))


def encode_date(day: date) -> str:
    """Absolute date, ``YYYY-MM-DD``. UNPROVEN: no real rule with one was seen (OQ6)."""
    return day.isoformat()


def decode_date(value: str) -> date:
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise SmartListValueError("date must be YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise SmartListValueError("date does not exist") from exc


# ── Checks ────────────────────────────────────────────────────────────────

_FORBIDDEN_CHARS = re.compile("[\x00-\x1f\ud800-\udfff\ufffe\uffff]")


def _check_text(value: Any) -> None:
    if not isinstance(value, str):
        raise SmartListValueError("condition values must be strings")
    if len(value) > MAX_VALUE_CHARS:
        raise SmartListValueError(f"condition value is longer than {MAX_VALUE_CHARS} characters")
    if _FORBIDDEN_CHARS.search(value):
        raise SmartListValueError("condition value contains a control character")


def _check_value(kind: Kind, operator: int, value: str) -> None:
    """Refuse a value that is not in Rekordbox's encoding for this kind of property."""
    if kind == "text":
        return  # also "": the real "no genre" rule
    if kind == "date" and operator not in (IN_LAST, NOT_IN_LAST):
        decode_date(value)
    elif kind == "rating":
        decode_rating(value)
        if not value and operator not in (IS, IS_NOT):
            raise SmartListValueError("rating needs a number of stars")
    elif kind == "tag":
        if encode_tag(value) != value:
            raise SmartListValueError("My Tag id must be a signed 32-bit number")
    elif kind == "colour":
        if value not in map(str, COLOURS):
            raise SmartListValueError("colour id must be 1 to 8")
    else:
        _whole(value)


def _check_condition(cond: SmartCondition) -> None:
    """Refuse a condition Rekordbox's own dialog could not have made."""
    spec = PROPERTIES.get(cond.property)
    if spec is None:
        raise SmartListValueError("unknown property")
    if cond.operator not in spec.operators:
        raise SmartListValueError(f"operator does not exist for {cond.property}")
    _check_value(spec.kind, cond.operator, cond.left)
    if cond.operator == IN_RANGE:
        _check_value(spec.kind, cond.operator, cond.right)
    elif cond.right not in ("", "0"):  # the two fillers of the real rows (OQ1)
        raise SmartListValueError("second value without a range")
    if cond.unit not in (UNITS if cond.operator in (IN_LAST, NOT_IN_LAST) else ("", "0")):
        raise SmartListValueError("unit does not fit the operator")


def _operator_text(operator: Any) -> str:
    """The operator as the XML holds it; refuses what is neither a code nor stored text."""
    if isinstance(operator, str):
        return operator
    # The cap is ours: str() of an int with more than 4300 digits raises a bare ValueError.
    if isinstance(operator, bool) or not isinstance(operator, int) or abs(operator) > _INT32_LIMIT:
        raise SmartListValueError("operator must be a number")
    return str(operator)


def _check_strings(cond: SmartCondition) -> None:
    operator = _operator_text(cond.operator)
    for text in (cond.property, operator, cond.unit, cond.left, cond.right):
        _check_text(text)


def _mark_raw(cond: SmartCondition) -> SmartCondition:
    """Set ``raw`` by what the condition is, whatever the source said."""
    _check_strings(cond)
    try:
        _check_condition(cond)
        raw = False
    except SmartListValueError:
        raw = True
    return SmartCondition(cond.property, cond.operator, cond.unit, cond.left, cond.right, raw)


def make_condition(
    prop: str,
    operator: int,
    left: str,
    right: str | None = None,
    unit: str | None = None,
) -> SmartCondition:
    """A new condition; fields left out get the filler Rekordbox writes there.

    OQ1, real rows: ``bpm`` has unit "0" and an unused second value "0", ``rating`` with
    stars an unused second value "0", everything else empty strings.
    """
    if unit is None:
        unit = "0" if prop == "bpm" else ""
    if right is None:
        right = "0" if prop == "bpm" or (prop == "rating" and left) else ""
        if operator == IN_RANGE:
            raise SmartListValueError("a range needs a second value")
    cond = SmartCondition(prop, operator, unit, left, right)
    _check_strings(cond)
    _check_condition(cond)
    return cond


# ── XML ───────────────────────────────────────────────────────────────────

_ROOT_TAGS = ("NODE", "SmartList")  # SmartList: the rule inside an XML-mode library file
_ROOT_ATTRS = {"Id", "LogicalOperator", "AutomaticUpdate"}
# In the order of the real rows (OQ1, 72/72 conditions).
_CONDITION_ATTRS = ("PropertyName", "Operator", "ValueUnit", "ValueLeft", "ValueRight")
# A line break or tab inside a quoted value: an XML parser turns it into a space.
_BREAK_IN_VALUE = re.compile("""=\\s*(?:"[^"]*[\\t\\r\\n]|'[^']*[\\t\\r\\n])""")


class _RuleTree(ET.TreeBuilder):
    def start_ns(self, prefix: str, uri: str) -> None:
        """ElementTree hides xmlns declarations from the attribute checks."""
        raise SmartListParseError("rule declares an XML namespace")


def _read_xml(xml: str) -> ET.Element:
    if not isinstance(xml, str) or not xml.strip():
        raise SmartListParseError("rule is empty")
    if len(xml) > MAX_XML_BYTES:
        raise SmartListParseError("rule is larger than 64 KiB")
    try:
        size = len(xml.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise SmartListParseError("rule is not valid text") from exc
    if size > MAX_XML_BYTES:
        raise SmartListParseError("rule is larger than 64 KiB")
    # Before the parser sees it: DOCTYPE / ENTITY (entity expansion), and comments, CDATA
    # and processing instructions, which the parser would drop. No real row has any.
    if "<!" in xml or "<?" in xml:
        raise SmartListParseError("rule contains a declaration or comment")
    if xml.startswith("\ufeff"):
        raise SmartListParseError("rule starts with a byte order mark")
    if _BREAK_IN_VALUE.search(xml):
        raise SmartListParseError("rule has a line break inside a value")
    try:
        return ET.fromstring(xml, parser=ET.XMLParser(target=_RuleTree()))
    except ET.ParseError as exc:
        raise SmartListParseError("rule is not well-formed XML") from exc


def _has_text(text: str | None) -> bool:
    # XML's own white space only: str.strip() would also drop U+00A0, U+2028 and others.
    return bool(text and text.strip(" \t\r\n"))


def _parse_condition(element: ET.Element) -> SmartCondition:
    if element.tag != "CONDITION" or len(element):
        raise SmartListParseError("rule has nested or unknown elements")
    if _has_text(element.text) or _has_text(element.tail):
        raise SmartListParseError("rule has text between its elements")
    if set(element.attrib) != set(_CONDITION_ATTRS):
        raise SmartListParseError("condition has missing or unknown attributes")
    prop, operator, unit, left, right = (element.attrib[name] for name in _CONDITION_ATTRS)
    return _mark_raw(
        SmartCondition(prop, _OPERATOR_BY_TEXT.get(operator, operator), unit, left, right)
    )


def parse(xml: str) -> SmartRule:
    """Read a stored rule. Raises :class:`SmartListError` when it could not be kept whole.

    The root's ``Id`` is not part of the rule: it repeats the id of the playlist row
    (OQ1, 38/38 rows) and :func:`serialize` gets it from there.
    """
    root = _read_xml(xml)
    if root.tag not in _ROOT_TAGS:
        raise SmartListParseError("rule has an unknown root element")
    if _has_text(root.text):
        raise SmartListParseError("rule has text between its elements")
    if not set(root.attrib) <= _ROOT_ATTRS:
        raise SmartListParseError("rule has unknown attributes")
    logical = root.get("LogicalOperator")
    if logical not in ("1", "2"):
        raise SmartListParseError("rule has an unknown LogicalOperator")
    # Every real row has the attribute; a missing one reads as the unticked box.
    automatic_update = root.get("AutomaticUpdate", "0")
    if automatic_update not in ("0", "1"):
        raise SmartListParseError("rule has an unknown AutomaticUpdate")
    if len(root) > MAX_CONDITIONS:
        raise SmartListParseError(f"rule has more than {MAX_CONDITIONS} conditions")
    return SmartRule(
        logical=int(logical),
        automatic_update=automatic_update,
        conditions=tuple(_parse_condition(child) for child in root),
    )


def _attr(name: str, value: str) -> str:
    # UNPROVEN: no real row with an escaped character was seen. These four are what
    # XML needs inside "..." plus ">"; any XML parser reads them back.
    for char, entity in (("&", "&amp;"), ("<", "&lt;"), (">", "&gt;"), ('"', "&quot;")):
        value = value.replace(char, entity)
    return f'{name}="{value}"'


def _check_rule(rule: SmartRule) -> None:
    if rule.logical not in (ALL, ANY):
        raise SmartListValueError("logical must be 1 (all) or 2 (any)")
    if rule.automatic_update not in ("0", "1"):
        raise SmartListValueError('automatic_update must be "0" or "1"')
    if len(rule.conditions) > MAX_CONDITIONS:
        raise SmartListValueError(f"rule has more than {MAX_CONDITIONS} conditions")


def serialize(rule: SmartRule, list_id: int | str | None = None) -> str:
    """The rule as Rekordbox writes it, without an XML declaration.

    Hand-written because ElementTree puts a space before ``/>`` and Rekordbox does not.
    ``list_id`` is the id of the playlist row; ``None`` writes ``Id="0"``. Whether
    Rekordbox accepts 0 is UNPROVEN (owner check 8a of the plan).
    """
    _check_rule(rule)
    node_id = 0 if list_id is None else to_signed32(list_id)
    parts = [
        f'<NODE Id="{node_id}" LogicalOperator="{rule.logical}" '
        f'AutomaticUpdate="{rule.automatic_update}">'
    ]
    for cond in rule.conditions:
        _check_strings(cond)
        if not cond.raw:
            _check_condition(cond)
        values = (cond.property, _operator_text(cond.operator), cond.unit, cond.left, cond.right)
        attrs = " ".join(map(_attr, _CONDITION_ATTRS, values))
        parts.append(f"<CONDITION {attrs}/>")
    parts.append("</NODE>")
    xml = "".join(parts)
    if len(xml.encode("utf-8")) > MAX_XML_BYTES:  # parse() would refuse it
        raise SmartListValueError("rule is larger than 64 KiB")
    return xml


# ── JSON (API shape) ──────────────────────────────────────────────────────

_RULE_KEYS = {"logical", "automatic_update", "conditions"}
_CONDITION_KEYS = {"property", "operator", "unit", "left", "right", "raw"}


def to_json(rule: SmartRule) -> dict[str, Any]:
    """The rule as plain JSON data; values stay in Rekordbox's encoding."""
    return {
        "logical": rule.logical,
        "automatic_update": rule.automatic_update,
        "conditions": [
            {
                "property": cond.property,
                "operator": cond.operator,
                "unit": cond.unit,
                "left": cond.left,
                "right": cond.right,
                "raw": cond.raw,
            }
            for cond in rule.conditions
        ],
    }


def _condition_from_json(data: Any) -> SmartCondition:
    if not isinstance(data, Mapping) or not set(data) <= _CONDITION_KEYS:
        raise SmartListValueError("condition has unknown fields")
    prop, operator, left = data.get("property"), data.get("operator"), data.get("left", "")
    unit, right = data.get("unit"), data.get("right")
    _check_text(prop)
    operator_text = _operator_text(operator)
    operator = _OPERATOR_BY_TEXT.get(operator_text, operator_text)
    _check_text(left)
    if data.get("raw") is True:
        # Only a row that was stored like this may pass; the caller compares it (TM4).
        unit, right = "" if unit is None else unit, "" if right is None else right
        return _mark_raw(SmartCondition(prop, operator, unit, left, right))
    if data.get("raw") not in (None, False):
        raise SmartListValueError("raw must be true or false")
    return make_condition(prop, operator, left, right, unit)


def from_json(data: Any, automatic_update_default: str = "0") -> SmartRule:
    """Validate client data into a rule.

    ``automatic_update_default`` fills an omitted field: the stored value on an update,
    "0" for a new list. ``raw`` conditions pass unchecked - the caller must compare them
    with the stored rule.
    """
    if not isinstance(data, Mapping) or not set(data) <= _RULE_KEYS:
        raise SmartListValueError("rule has unknown fields")
    logical, conditions = data.get("logical"), data.get("conditions")
    if isinstance(logical, bool) or not isinstance(logical, int):
        raise SmartListValueError("logical must be 1 (all) or 2 (any)")
    if not isinstance(conditions, (list, tuple)) or not conditions:
        raise SmartListValueError("rule needs at least one condition")
    if len(conditions) > MAX_CONDITIONS:
        raise SmartListValueError(f"rule has more than {MAX_CONDITIONS} conditions")
    rule = SmartRule(
        logical=logical,
        automatic_update=data.get("automatic_update", automatic_update_default),
        conditions=tuple(_condition_from_json(item) for item in conditions),
    )
    _check_rule(rule)
    return rule


# ── Evaluator ─────────────────────────────────────────────────────────────

Track = dict[str, Any]
TrackTest = Callable[[Track], bool]
# PropertyName -> how to read that property off a track, in the unit the rules use
# (rating in stars, colour as djmdColor id, My Tag as a collection of id strings).
TrackView = Mapping[str, Callable[[Track], Any]]

_ALIASES = {"title": "name", "comment": "comments"}  # spellings older app code wrote


def _field(key: str) -> Callable[[Track], Any]:
    return lambda track: track.get(key)


def _file_name(track: Track) -> str:
    return str(track.get("path") or "").replace("\\", "/").rpartition("/")[2]


# The track dicts of LiveRekordboxDB.
LIVE_VIEW: TrackView = {
    "name": _field("Title"),
    "artist": _field("Artist"),
    "album": _field("Album"),
    "genre": _field("Genre"),
    "albumArtist": _field("AlbumArtist"),
    "comments": _field("Comment"),
    "producer": _field("Composer"),
    "mixName": _field("MixName"),
    "remixedBy": _field("Remixer"),
    "label": _field("Label"),
    "key": _field("Key"),
    "originalArtist": _field("OriginalArtist"),
    "fileName": _file_name,
    "bpm": _field("BPM"),
    "duration": _field("TotalTime"),
    "year": _field("ReleaseYear"),
    "counter": _field("PlayCount"),
    "rating": _field("Rating"),
    "stockDate": _field("StockDate"),
    "dateCreated": _field("DateCreated"),
    "dateReleased": _field("ReleaseDate"),
    "myTag": _field("TagIDs"),
    "grouping": _field("ColorID"),
}


# ``Colour`` of a TRACK in Rekordbox's own XML -> djmdColor id; the save writes the same ones.
_XML_COLOURS = {
    "0xff007f": 1,
    "0xff0000": 2,
    "0xffa500": 3,
    "0xffff00": 4,
    "0x00ff00": 5,
    "0x25fde9": 6,
    "0x0000ff": 7,
    "0x660099": 8,
}


def xml_view(tag_ids: Mapping[str, Collection[str]]) -> TrackView:
    """The track dicts of the XML mode; ``tag_ids`` = track id -> ids of its My Tags.

    rekordbox.xml counts a star as 51 (0-255), the app's own editor stores 1-5 there. The
    numbers may still be strings. What the XML does not have (album artist, original
    artist, two dates) reads as empty, and so does Rekordbox's ``Mix``: only the app's own
    ``Subtitle`` is read as the mix name.
    """

    def stars(track: Track) -> Any:
        rating = _number(track.get("Rating"))
        if rating is None:
            return track.get("Rating")
        return round(rating if rating <= 5 else rating / 51)  # as xml_generator.xml_rating

    def colour(track: Track) -> Any:
        # Rekordbox writes only ``Colour``. The loader keeps it beside the dict; a colour set
        # or cleared in the app is in ColorID and wins.
        if track.get("ColorID") is not None:
            return track["ColorID"]
        text = getattr(track, "file_attrs", {}).get("Colour")
        return text and _XML_COLOURS.get(text.lower(), text)

    return {
        **LIVE_VIEW,
        "mixName": _field("Subtitle"),
        "rating": stars,
        "grouping": colour,
        "myTag": lambda track: tag_ids.get(str(track.get("id"))),
    }


def _number(value: Any, factor: int = 1) -> float | None:
    """A number of a track or a rule; nothing counts as 0 ("rating is <empty>" = no stars)."""
    try:
        number = float(value or 0)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(number):  # "nan" is not equal to anything, "inf" above everything
        return None
    return number if factor == 1 else round(number * factor)


_TEXT_TESTS: dict[int, Callable[[str, str], bool]] = {
    IS: lambda text, wanted: text == wanted,
    IS_NOT: lambda text, wanted: text != wanted,
    CONTAINS: lambda text, wanted: wanted in text,
    NOT_CONTAINS: lambda text, wanted: wanted not in text,
    STARTS_WITH: lambda text, wanted: text.startswith(wanted),
    ENDS_WITH: lambda text, wanted: text.endswith(wanted),
}
# Numbers, and days as "YYYY-MM-DD".
_ORDER_TESTS: dict[int, Callable[[Any, Any, Any], bool]] = {
    IS: lambda value, left, _: value == left,
    IS_NOT: lambda value, left, _: value != left,
    GREATER: lambda value, left, _: value > left,
    LESS: lambda value, left, _: value < left,
    IN_RANGE: lambda value, left, right: left <= value <= right,
}


def _never(_track: Track) -> bool:
    return False


def _text_test(cond: SmartCondition, read: Callable[[Track], Any]) -> TrackTest:
    compare = _TEXT_TESTS.get(cond.operator)
    if compare is None:
        return _never
    wanted = cond.left.casefold()  # Rekordbox ignores case, also for "is" (OQ3 + OQ9)
    return lambda track: compare(str(read(track) or "").casefold(), wanted)


def _number_test(cond: SmartCondition, read: Callable[[Track], Any]) -> TrackTest:
    compare = _ORDER_TESTS.get(cond.operator)
    left, right = _number(cond.left), _number(cond.right)
    if compare is None or left is None or right is None:
        return _never
    # Nothing stands for 0 only where Rekordbox writes it so: with "is" / "is not", and for a
    # rating, where it is "no stars". As any other bound it is no number.
    if (
        cond.operator not in (IS, IS_NOT)
        and cond.property != "rating"
        and not (cond.left and (cond.right or cond.operator != IN_RANGE))
    ):
        return _never
    factor = 100 if cond.property == "bpm" else 1  # rules store BPM x 100

    def test(track: Track) -> bool:
        value = _number(read(track), factor)
        return value is not None and compare(value, left, right)

    return test


def _tag_test(cond: SmartCondition, read: Callable[[Track], Any]) -> TrackTest:
    if not cond.left:
        return _never
    try:
        tag = str(to_unsigned32(cond.left))
    except SmartListValueError:
        tag = cond.left  # the ids of the XML mode are no numbers
    if cond.operator == CONTAINS:
        return lambda track: tag in (read(track) or ())
    if cond.operator == NOT_CONTAINS:
        return lambda track: tag not in (read(track) or ())
    return _never


def _months_before(day: date, months: int) -> date:
    """The same day ``months`` earlier, or the last one of that month (31 March -> 28 Feb)."""
    year, month = divmod(day.year * 12 + day.month - 1 - months, 12)
    return date(year, month + 1, min(day.day, calendar.monthrange(year, month + 1)[1]))


def _first_day(cond: SmartCondition, today: date) -> str | None:
    """The day "in the last ..." starts on. ``week`` / ``year``: read, never written."""
    unit = cond.unit.lower()
    try:
        count = _whole(cond.left)
        if unit == "month":  # by calendar, as rbox and pyrekordbox do (OQ9)
            return _months_before(today, count).isoformat()
        return (
            today - timedelta(days=count * {"day": 1, "week": 7, "year": 365}[unit])
        ).isoformat()
    except (KeyError, ValueError, OverflowError):
        return None


def _date_test(cond: SmartCondition, read: Callable[[Track], Any], today: date) -> TrackTest:
    operator, left, right = cond.operator, cond.left[:10], cond.right[:10]
    if operator in (IN_LAST, NOT_IN_LAST):
        first = _first_day(cond, today)
        if first is None:
            return _never
        # From that day on = not before it.
        compare = (lambda day, *_: day >= first) if operator == IN_LAST else _ORDER_TESTS[LESS]
        left = first
    elif operator in _ORDER_TESTS:
        compare = _ORDER_TESTS[operator]
        try:
            for bound in (left, right) if operator == IN_RANGE else (left,):
                decode_date(bound)
        except SmartListValueError:
            return _never
    else:
        return _never

    def test(track: Track) -> bool:
        day = str(read(track) or "")[:10]
        return bool(day) and compare(day, left, right)  # no date: in no date list

    return test


def _condition_test(cond: SmartCondition, view: TrackView, today: date) -> TrackTest:
    name = _ALIASES.get(cond.property, cond.property)
    spec = PROPERTIES.get(name)
    if spec is None:
        logger.debug("smart list: unknown property %r matches no track", cond.property)
        return _never
    read = view[name]
    if spec.kind == "text":
        return _text_test(cond, read)
    if spec.kind == "tag":
        return _tag_test(cond, read)
    if spec.kind == "date":
        return _date_test(cond, read, today)
    return _number_test(cond, read)


def track_test(
    rule: SmartRule, view: TrackView = LIVE_VIEW, today: date | None = None
) -> TrackTest:
    """The rule as a test for one track. A condition nobody can interpret matches none:
    unknown property, operator or unit, or a value that is no number / date / tag.

    ``raw`` conditions are read as far as they make sense (``ValueUnit="week"``). A rule
    without conditions matches every track; what Rekordbox shows for it is UNPROVEN.
    """
    day = today or date.today()
    tests = [_condition_test(cond, view, day) for cond in rule.conditions]
    if len(tests) == 1:
        return tests[0]
    # A match of ANY, a miss of ALL settles it. A plain loop: any() and all() over a
    # generator cost a third more, and this runs once per track and list.
    settles = rule.logical == ANY and bool(tests)

    def combined(track: Track) -> bool:
        for test in tests:
            if test(track) is settles:
                return settles
        return not settles

    return combined


def evaluate(
    rule: SmartRule,
    tracks: Iterable[Track],
    view: TrackView = LIVE_VIEW,
    today: date | None = None,
) -> list[Track]:
    """The tracks the rule matches, in their order; the dicts themselves, no copies."""
    return list(filter(track_test(rule, view, today), tracks))


# ── Rules of the app's old editor ─────────────────────────────────────────

# Field id -> PropertyName (OQ6 table); 11 (Bitrate) has no Rekordbox twin.
_APP_FIELDS = {
    "1": "name",
    "2": "artist",
    "3": "album",
    "4": "genre",
    "5": "comments",
    "6": "counter",
    "7": "rating",
    "8": "bpm",
    "9": "year",
    "10": "stockDate",
    "12": "key",
    "13": "duration",
    "14": "grouping",
    "15": "label",
}
_APP_TEXT_OPS = {
    "1": IS,
    "2": IS_NOT,
    "5": CONTAINS,
    "6": NOT_CONTAINS,
    "7": STARTS_WITH,
    "8": ENDS_WITH,
}
_APP_NUMBER_OPS = {"1": IS, "2": IS_NOT, "3": GREATER, "4": LESS, "0": IN_RANGE}
_APP_DATE_OPS = {"3": IN_LAST, "4": NOT_IN_LAST}
_APP_DATE_UNITS = {"1": (1, "day"), "2": (7, "day"), "3": (1, "month")}


def _app_whole(number: Decimal, operator: int, is_right: bool) -> int:
    """A value between two of Rekordbox's steps -> the step that selects the same tracks.

    "< x" and "from x" go up, "> x" and "to x" down. "is" / "is not" have no such step
    and go to the nearest one.
    """
    if operator in (IS, IS_NOT):
        return int(number.quantize(Decimal(1), rounding=ROUND_HALF_UP))
    round_up = operator == LESS or (operator == IN_RANGE and not is_right)
    return math.ceil(number) if round_up else math.floor(number)


def _app_number(kind: Kind, operator: int, value: Any, is_right: bool, notes: list[str]) -> str:
    """Number of an old rule -> Rekordbox's value.

    app/smart_playlist_engine.py cut the fraction of year, play count and rating before
    it compared, so "year < 1990.5" was "< 1990"; it compared BPM and time as they are.
    """
    number = _decimal(value)
    if kind in ("number", "rating") and number != int(number):
        number = Decimal(int(number))
        notes.append("fraction cut off")
    if kind == "rating":
        # XML mode compared Rekordbox's 0-255 scale (51 per star), live mode stars. 1-5
        # can only be stars: the scale has no step below 51.
        if number > 255:
            raise SmartListValueError("rating is out of range")
        stars = number if number <= 5 else number / 51
        if operator in (IS, IS_NOT) and stars != int(stars):
            notes.append("rating rounded to whole stars")
        return encode_rating(_app_whole(stars, operator, is_right), operator)
    steps = number * 100 if kind == "bpm" else number
    whole = _app_whole(steps, operator, is_right)
    if whole != steps:
        notes.append("BPM rounded to 2 decimals" if kind == "bpm" else "rounded to whole seconds")
    return str(whole)


def _app_condition(data: Any, notes: list[str]) -> SmartCondition:
    """One old condition; raises with the reason when Rekordbox has no twin for it."""
    if not isinstance(data, Mapping):
        raise SmartListValueError("not a condition")
    field, app_op = str(data.get("Field", "")), str(data.get("Operator", "1"))
    left, right = data.get("ValueLeft"), data.get("ValueRight")
    left, right = "" if left is None else left, "" if right is None else right
    if field == "11":
        raise SmartListValueError("Rekordbox has no Bitrate condition")
    prop = _APP_FIELDS.get(field)
    if prop is None:
        raise SmartListValueError("unknown field")
    kind = PROPERTIES[prop].kind

    if kind == "date":
        if app_op == "0":
            raise SmartListValueError("Rekordbox has no relative date range")
        operator = _APP_DATE_OPS.get(app_op)
        if operator is None:
            raise SmartListValueError("operator does not exist for this field")
        app_unit = str(data.get("ValueUnit") or "0")
        if app_unit == "0":  # the old editor showed "days" while the rule still held 0
            app_unit = "1"
            notes.append("unit was not stored, read as days")
        if app_unit not in _APP_DATE_UNITS:
            raise SmartListValueError("unknown unit")
        factor, unit = _APP_DATE_UNITS[app_unit]
        amount = _decimal(left) * factor
        if amount != int(amount):
            raise SmartListValueError("Rekordbox counts whole days or months only")
        return make_condition(prop, operator, str(int(amount)), unit=unit)

    ops = _APP_TEXT_OPS if kind in ("text", "colour") else _APP_NUMBER_OPS
    operator = ops.get(app_op)
    if operator is None:
        raise SmartListValueError("operator does not exist for this field")
    if kind in ("text", "colour"):
        return make_condition(prop, operator, str(left))
    second = _app_number(kind, operator, right, True, notes) if operator == IN_RANGE else None
    return make_condition(prop, operator, _app_number(kind, operator, left, False, notes), second)


def from_app_criteria(criteria: Any) -> tuple[SmartRule, list[str]]:
    """Convert a rule of the app's old editor (``Field`` ids) to Rekordbox's format.

    Returns the rule and a report: one line for each condition that was dropped or
    changed, with its position and the reason, never with its values. A rating limit
    moved from the 0-255 scale to the star that selects the same tracks is no change. The old
    ``AutomaticUpdate`` was a constant without a control, so it becomes "0".
    """
    if not isinstance(criteria, Mapping):
        raise SmartListValueError("rule is not an object")
    items = criteria.get("conditions") or []
    if not isinstance(items, (list, tuple)):
        raise SmartListValueError("rule has no list of conditions")
    if len(items) > MAX_CONDITIONS:
        raise SmartListValueError(f"rule has more than {MAX_CONDITIONS} conditions")
    # Same reading as app/smart_playlist_engine.py: everything but these is "any".
    match_all = str(criteria.get("LogicalOperator", "all")).lower() in ("all", "and", "1")
    conditions: list[SmartCondition] = []
    report: list[str] = []
    for position, item in enumerate(items, 1):
        notes: list[str] = []
        try:
            conditions.append(_app_condition(item, notes))
        except SmartListValueError as exc:
            notes = [f"dropped, {exc}"]
        if notes:
            report.append(f"condition {position}: {', '.join(dict.fromkeys(notes))}")
    return SmartRule(ALL if match_all else ANY, "0", tuple(conditions)), report
