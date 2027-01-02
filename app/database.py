import atexit
import inspect
import itertools
import json
import logging
import os
import re
import threading
import time
import weakref
import xml.etree.ElementTree as ET
from collections import defaultdict
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import date
from functools import lru_cache, wraps
from pathlib import Path
from types import MappingProxyType
from typing import Any, NamedTuple, TypeVar
from urllib.parse import quote, unquote

from .library_files import (
    FileState,
    LibraryFileExists,
    LibraryNotSaved,
    add_notice,
    file_state,
    keep_dated_copy,
    write_clean_xml,
)
from .live_database import (
    LiveRekordboxDB,
    PlaylistEntryChanged,
    PlaylistNotFound,
    playlist_entry_place,
)
from .track_fields import (
    UnknownTrackIds,
    normalise_track_updates,
    quote_xml_illegal,
    writable_fields,
)

logger = logging.getLogger(__name__)

# Module-level reentrant lock that serialises all mutating operations on the
# global `db` singleton against concurrent FastAPI request threads.
# RLock is used so methods that internally call other mutating methods
# (e.g. `update_tracks_metadata` → `save_xml`) don't deadlock themselves.
_db_write_lock = threading.RLock()

_MISSING = object()

# os.replace attempts in save_xml. On Windows a virus scanner or the search indexer can
# hold a freshly written file open for a moment; a short retry rides that out.
_REPLACE_ATTEMPTS = 3
_REPLACE_RETRY_S = 0.05

# XML-mode mutations mark the library dirty instead of rewriting rekordbox.xml (every
# track, one <TEMPO> per beat) each time. The file is written once mutations pause for
# _SAVE_DEBOUNCE_S, and at the latest _SAVE_MAX_DELAY_S after the first unsaved one, so
# a steady stream of edits cannot postpone the write forever.
_SAVE_DEBOUNCE_S = 2.0
_SAVE_MAX_DELAY_S = 10.0
# How long the exit flush waits for a writer still holding _db_write_lock.
_EXIT_FLUSH_LOCK_TIMEOUT_S = 10.0

_STREAMING_PREFIXES = ("soundcloud:", "spotify:", "tidal:", "beatport:")


def _int_attr(value: Any) -> str:
    """Integer XML attribute; anything unparsable becomes 0 instead of failing the save."""
    try:
        return str(int(value or 0))
    except (TypeError, ValueError):
        return "0"


def _text_attr(value: Any) -> str:
    return "" if value is None else str(value)


def _number_attr(value: Any) -> str:
    return str(value or 0)


def _date_attr(value: Any) -> str:
    """Rekordbox's ``YYYY-MM-DD``; a text that does not start with a date stays as it is."""
    text = _text_attr(value).strip()
    return text[:10] if re.match(r"\d{4}-\d{2}-\d{2}", text) else text


# A Location Rekordbox can read: the prefix, then printable ASCII with "%" only as an escape.
_READABLE_LOCATION = re.compile(r"file://localhost/(?:[!-$&-\[\]-~]|%[0-9A-Fa-f]{2})*")
_WINDOWS_PATH = re.compile(r"[A-Za-z]:\\|\\\\")
# What makes it unreadable: a "%" that starts no escape, and everything that needs one.
_UNREADABLE_CHAR = re.compile(r"%(?![0-9A-Fa-f]{2})|[^!-\[\]-~]")


def _location_attr(path: Any) -> str:
    """``Location`` for ``path``, encoded like ``xml_generator.location_for_path``.

    Unlike there, a share keeps its second slash (``file://localhost//nas/music/a.mp3``) and
    a relative path stays relative instead of pointing into the app's working folder.
    """
    text = _text_attr(path)
    if text.startswith(("file://", "http")):
        return quote_xml_illegal(text.replace(os.sep, "/").replace(" ", "%20"))
    if os.name == "nt" or _WINDOWS_PATH.match(text):  # on POSIX "\\" can be part of a name
        text = text.replace("\\", "/")
    encoded = quote(text, safe=":/", errors="replace")
    if text.startswith("//"):
        return "file://localhost//" + encoded.lstrip("/")
    if ":" in text or text.startswith("/"):
        return "file://localhost/" + encoded.lstrip("/")
    return encoded


def _readable_location(raw: str, path: str) -> str:
    """``Location`` of a track whose path the app did not change; ``raw`` is the file's text.

    Only what Rekordbox cannot read is escaped. A text without ``file://localhost/`` in front
    is built from ``path`` instead, except the address of another service.
    """
    if not raw or _READABLE_LOCATION.fullmatch(raw):
        return raw
    prefix = "file://localhost/"
    if raw.startswith(prefix):
        rest = raw.removeprefix(prefix)
        if _WINDOWS_PATH.match(rest):
            rest = rest.replace("\\", "/")
        return prefix + _UNREADABLE_CHAR.sub(lambda m: quote(m[0], errors="replace"), rest)
    if "://" in raw and not raw.startswith("file://"):
        return _UNREADABLE_CHAR.sub(lambda m: quote(m[0], errors="replace"), raw)
    # "\ufffd": the escapes were not UTF-8, only the old text still names the file.
    return raw if "\ufffd" in path else _location_attr(path)


#: Attributes of a ``TRACK`` besides its id: name in the file, key in the track dict, value ->
#: text. The first group is written for every new track, the second when there is a value.
_ALWAYS_WRITTEN: tuple[tuple[str, str, Callable[[Any], str]], ...] = (
    ("Name", "Title", _text_attr),
    ("Artist", "Artist", _text_attr),
    ("Album", "Album", _text_attr),
    ("AverageBpm", "BPM", _number_attr),
    ("Location", "path", _location_attr),
    ("Tonality", "Key", _text_attr),
    ("Genre", "Genre", _text_attr),
    ("Label", "Label", _text_attr),
    ("TotalTime", "TotalTime", _number_attr),
    ("Comments", "Comment", _text_attr),
    ("Rating", "Rating", _int_attr),
)
_WRITTEN_WITH_VALUE: tuple[tuple[str, str, Callable[[Any], str]], ...] = (
    ("ColorID", "ColorID", _int_attr),
    ("BitRate", "Bitrate", _int_attr),
    ("SampleRate", "SampleRate", _int_attr),
    ("PlayCount", "PlayCount", _int_attr),
    ("Year", "ReleaseYear", _int_attr),
    ("DateAdded", "StockDate", _date_attr),
    ("Composer", "Composer", _text_attr),
    ("Remixer", "Remixer", _text_attr),
    ("Lyricist", "Lyricist", _text_attr),
    ("Subtitle", "Subtitle", _text_attr),
    ("ISRC", "ISRC", _text_attr),
)
_KNOWN_ATTRS = frozenset(
    {"TrackID", *(name for name, _, _ in (*_ALWAYS_WRITTEN, *_WRITTEN_WITH_VALUE))}
)
# ``Colour`` of Rekordbox's XML format for the ColorID 1-8 (pink ... purple).
_COLOURS = {
    "1": "0xFF007F",
    "2": "0xFF0000",
    "3": "0xFFA500",
    "4": "0xFFFF00",
    "5": "0x00FF00",
    "6": "0x25FDE9",
    "7": "0x0000FF",
    "8": "0x660099",
}
_COLOR_IDS = {int(colour, 16): color_id for color_id, colour in _COLOURS.items()}
_HEX_COLOUR = re.compile(r"\s*(?:0[xX]|#)?([0-9A-Fa-f]{6})\s*")


def _color_id(node: ET.Element) -> str | None:
    """``ColorID`` of a ``TRACK``, else that of its ``Colour``: Rekordbox writes only the hex."""
    color_id = node.get("ColorID")
    if color_id:
        return color_id
    colour = _HEX_COLOUR.fullmatch(node.get("Colour", ""))
    return _COLOR_IDS.get(int(colour[1], 16), color_id) if colour else color_id


#: Attributes of a ``TEMPO`` and a ``POSITION_MARK``: name in the file, key in the dict, value
#: when the app gives none. None = the attribute is left out.
_TEMPO_ATTRS: tuple[tuple[str, str, Any], ...] = (
    ("Inizio", "time", 0),
    ("Bpm", "bpm", 0),
    ("Battito", "beat", 1),
    ("Metro", "metro", "4/4"),
)
_TEMPO_NAMES = frozenset(name for name, _, _ in _TEMPO_ATTRS)
_MARK_COLOURS = ("Red", "Green", "Blue")
_MARK_ATTRS: tuple[tuple[str, str, Any], ...] = (
    ("Name", "Name", ""),
    ("Type", "Type", "0"),
    ("Start", "Start", 0),
    ("Num", "Num", -1),
    *((name, name, None) for name in _MARK_COLOURS),
    ("End", "End", None),
)
_MARK_NAMES = frozenset(name for name, _, _ in _MARK_ATTRS)
#: Attributes of a ``SmartList`` and of its ``CONDITION`` elements, same columns.
_RULE_ATTRS: tuple[tuple[str, str, Any], ...] = (
    ("LogicalOperator", "LogicalOperator", "all"),
    ("AutomaticUpdate", "AutomaticUpdate", "1"),
)
_RULE_NAMES = frozenset(name for name, _, _ in _RULE_ATTRS)
_CONDITION_ATTRS: tuple[tuple[str, str, Any], ...] = (
    ("Field", "Field", ""),
    ("Operator", "Operator", "1"),
    ("ValueLeft", "ValueLeft", ""),
    ("ValueRight", "ValueRight", ""),
    ("ValueUnit", "ValueUnit", "0"),
)
_CONDITION_NAMES = frozenset(name for name, _, _ in _CONDITION_ATTRS)
#: Attributes of a playlist ``NODE`` the save makes itself.
_NODE_NAMES = frozenset({"Name", "Type", "Count", "Entries", "KeyType"})

_Item = TypeVar("_Item", bound="_FileItem")


class _FileItem(dict):
    """Track, beat, cue or playlist dict that remembers its XML element, for the next save.

    Attributes, not keys: the routes hand whole track dicts to the UI.
    """

    __slots__ = ("file_attrs", "file_values")

    #: The attributes as they stand in the file.
    file_attrs: dict[str, str]
    #: What the app read from them. A key with another value now was changed by the app.
    file_values: dict[str, Any]

    @classmethod
    def of(cls: type[_Item], values: dict[str, Any], node: ET.Element) -> _Item:
        item = cls(values)
        item.file_attrs = node.attrib
        item.file_values = values
        return item


class _FileTrack(_FileItem):
    """Track dict that also keeps the child elements the app does not know."""

    __slots__ = ("file_children",)

    #: Each with the ``TEMPO`` / ``POSITION_MARK`` before it: tag (None = no such) and how
    #: many of that tag stand before it (None = all).
    file_children: tuple[tuple[str | None, int | None, ET.Element], ...]


class _FileEntry(NamedTuple):
    """A ``TRACK`` of a playlist as the file has it."""

    attrs: dict[str, str]
    #: Id of the track it names; None = no such track in the collection.
    tid: str | None


class _FileList(_FileItem):
    """Playlist dict that also keeps what its shown tracks and its rule do not tell.

    On the node, so it leaves with a deleted playlist and stays with a moved one.
    """

    __slots__ = ("by_location", "file_entries", "file_rule")

    #: All entries in file order; empty when the shown tracks tell everything.
    file_entries: tuple[_FileEntry, ...]
    #: ``KeyType="1"``: the entries name their tracks by ``Location``.
    by_location: bool
    #: ``SmartList`` element of the file.
    file_rule: ET.Element | None


def _unknown_attrs(item: dict[str, Any], known: frozenset[str]) -> dict[str, str]:
    """The attributes of ``item``'s element in the file that the app does not know."""
    if not isinstance(item, _FileItem):
        return {}
    return {name: text for name, text in item.file_attrs.items() if name not in known}


def _tempo_attrs(beat: dict[str, Any]) -> dict[str, str]:
    if isinstance(beat, _FileItem):
        return _child_attrs(beat, _TEMPO_ATTRS, _TEMPO_NAMES)
    out = {name: str(beat.get(key, default)) for name, key, default in _TEMPO_ATTRS}
    out["Metro"] = beat.get("metro", "4/4")  # no str(): a wrong type refuses the save
    return out


def _mark_attrs(mark: dict[str, Any]) -> dict[str, str]:
    out = _child_attrs(mark, _MARK_ATTRS, _MARK_NAMES)
    if not isinstance(mark, _FileItem) and any(name in out for name in _MARK_COLOURS):
        for name in _MARK_COLOURS:
            out.setdefault(name, "0")
    return out


def _child_attrs(
    item: dict[str, Any], fields: tuple[tuple[str, str, Any], ...], known: frozenset[str]
) -> dict[str, str]:
    """Like ``_track_attrs``: what the app did not change goes back as the file had it."""
    out: dict[str, str] = {}
    for name, key, default in fields:
        value = item.get(key)
        if isinstance(item, _FileItem) and value == item.file_values.get(key):
            if name in item.file_attrs:
                out[name] = item.file_attrs[name]
            continue
        value = default if value is None else value
        if value is not None:
            out[name] = str(value)
    return {**out, **_unknown_attrs(item, known)}


def _unknown_children(
    node: ET.Element, tempos: int, marks: int
) -> tuple[tuple[str | None, int | None, ET.Element], ...]:
    """``_FileTrack.file_children`` of a ``TRACK`` with that many known children."""
    if len(node) == tempos + marks:
        return ()
    total = {"TEMPO": tempos, "POSITION_MARK": marks}
    seen = dict.fromkeys(total, 0)
    last: str | None = None
    out: list[tuple[str | None, int | None, ET.Element]] = []
    for child in node:
        if child.tag in seen:
            seen[child.tag] += 1
            last = child.tag
            continue
        if not (child.tail or "").strip():
            child.tail = None  # only the line break of the old file
        count = None if last is None or seen[last] == total[last] else seen[last]
        out.append((last, count, child))
    return tuple(out)


def _add_unknown_children(t_node: ET.Element, track: dict[str, Any], tempos: int) -> None:
    """Put the unknown children back at their place among the ``TEMPO`` and cue elements."""
    if not isinstance(track, _FileTrack) or not track.file_children:
        return
    marks = len(t_node) - tempos
    placed: list[tuple[int, ET.Element]] = []
    for tag, count, child in track.file_children:
        start, size = (0, tempos) if tag == "TEMPO" else (tempos, marks)
        if tag is None:
            start = size = 0
        placed.append((start + (size if count is None else min(count, size)), child))
    placed.sort(key=lambda p: p[0])
    for index, child in reversed(placed):
        t_node.insert(index, child)


def place_drop_mark(track: dict[str, Any], start: float) -> None:
    """Set the one DROP memory cue an analysis gives an XML track, or move it to ``start``.

    A hot cue the user named DROP is not it. 0.0 = no drop was found: nothing changes.
    """
    if not start:
        return
    marks = track.get("positionMarks") or []
    track["positionMarks"] = marks
    for mark in marks:
        if (mark.get("Name"), str(mark.get("Type")), mark.get("Num")) == ("DROP", "0", -1):
            mark["Start"] = start
            return
    drop = {"Name": "DROP", "Type": "0", "Start": start, "Num": -1}
    marks.append({**drop, "Red": 255, "Green": 0, "Blue": 0})


def _places(ids: list[str]) -> dict[str, list[int]]:
    places: defaultdict[str, list[int]] = defaultdict(list)
    for i, tid in enumerate(ids):
        places[tid].append(i)
    return places


def _entry_positions(old: list[str], new: list[str]) -> list[int | None]:
    """Where each track id of ``old`` stands in ``new`` now, None = it is gone.

    A track that is listed twice keeps its order, and a further entry of it is the last one.
    With fewer entries of it the neighbours tell which are left; where they do not, the later
    ones: removing a track takes its first entry.
    """
    out: list[int | None] = [None] * len(old)
    where_old, where_new = _places(old), _places(new)
    free: set[int] = set()
    for tid, places in where_old.items():
        now = where_new.get(tid, [])
        if len(places) <= len(now):
            for i, j in zip(places, now, strict=False):
                out[i] = j
        else:
            free.update(now)
    around_old, around_new = [None, *old, None], [None, *new, None]
    for first, end in ((0, 3), (0, 2), (1, 3), (1, 2)):  # both neighbours ... none
        if not free:
            break
        left: defaultdict[tuple[str | None, ...], list[int]] = defaultdict(list)
        for j in sorted(free):
            left[tuple(around_new[j + first : j + end])].append(j)
        for i in reversed(range(len(out))):
            key = tuple(around_old[i + first : i + end])
            if len(key) == 2 and None in key:
                continue  # the end of the list is no neighbour
            found = left.get(key)
            if found and out[i] is None:
                out[i] = j = found.pop()
                free.discard(j)
    return out


def _location_key(entry: _FileEntry | None, track: dict[str, Any], location: str) -> str:
    """``Key`` of a track in a list by path: its text in the file while the path is the same."""
    if entry and isinstance(track, _FileItem) and track["path"] == track.file_values["path"]:
        return _readable_location(entry.attrs["Key"], track["path"])
    return location


def _playlist_entries(
    node: dict[str, Any], tracks: list[dict[str, Any]], locations: Mapping[str, str]
) -> tuple[bool, list[dict[str, str]]]:
    """Attributes of the ``TRACK`` elements of a playlist, and whether they name paths.

    ``tracks`` = the entries the app shows. Those without a track come back behind the entry
    they followed in the file, or the nearest one before it that is still there. They keep a
    list by path as it is: its other entries are then named by path too (``locations``).
    """
    ids = [str(t.get("id") or t.get("TrackID")) for t in tracks]
    entries = node.file_entries if isinstance(node, _FileList) else ()
    if not entries:
        return False, [{"Key": tid} for tid in ids]
    positions = iter(_entry_positions([e.tid for e in entries if e.tid is not None], ids))
    at: dict[int, _FileEntry] = {}
    behind: defaultdict[int, list[dict[str, str]]] = defaultdict(list)
    place = -1  # the start of the list
    for entry in entries:
        if entry.tid is None:
            behind[place].append(dict(entry.attrs))
        elif (position := next(positions)) is not None:
            place = position
            at[place] = entry
    by_location = isinstance(node, _FileList) and node.by_location and bool(behind)
    out = behind[-1]
    for i, (tid, track) in enumerate(zip(ids, tracks, strict=True)):
        known = at.get(i)
        key = _location_key(known, track, locations.get(tid, "")) if by_location else tid
        if not key:
            logger.warning("save_xml: track %s has no path for its list by path", tid)
        out.append({**(known.attrs if known else {}), "Key": key})
        out.extend(behind.get(i, ()))
    return by_location, out


def _rule_values(
    values: Mapping[str, Any], fields: tuple[tuple[str, str, Any], ...]
) -> dict[str, str]:
    texts = ((key, values.get(key), default) for _, key, default in fields)
    return {key: default if value is None else str(value) for key, value, default in texts}


def _add_smart_list(parent_node: ET.Element, node: dict[str, Any]) -> None:
    """Append ``<SmartList>`` with its conditions inside a Type=4 playlist.

    The editor hands over a new dict without what the app does not know: that comes from the
    file, for a condition from the equal one there, else from one for the same field.
    """
    criteria = node.get("SmartList") or {}
    if not criteria:
        return
    rule: dict[str, Any] = _rule_values(criteria, _RULE_ATTRS)
    conditions = [_rule_values(c, _CONDITION_ATTRS) for c in criteria.get("conditions", [])]
    element = node.file_rule if isinstance(node, _FileList) else None
    if element is not None:
        rule = _with_file_part(rule, _RULE_ATTRS, element)
        left = element.findall("CONDITION")
        for same in (lambda c, e: c == _rule_values(e.attrib, _CONDITION_ATTRS), _same_field):
            for i, condition in enumerate(conditions):
                known = next((e for e in left if same(condition, e)), None)
                if known is not None and not isinstance(condition, _FileItem):
                    conditions[i] = _with_file_part(condition, _CONDITION_ATTRS, known)
                    left.remove(known)
    sl = ET.SubElement(parent_node, "SmartList", _child_attrs(rule, _RULE_ATTRS, _RULE_NAMES))
    for condition in conditions:
        attrs = _child_attrs(condition, _CONDITION_ATTRS, _CONDITION_NAMES)
        ET.SubElement(sl, "CONDITION", attrs)


def _with_file_part(
    values: dict[str, str], fields: tuple[tuple[str, str, Any], ...], element: ET.Element
) -> _FileItem:
    item = _FileItem.of(_rule_values(element.attrib, fields), element)
    item.update(values)
    return item


def _same_field(condition: dict[str, str], element: ET.Element) -> bool:
    return condition["Field"] == element.get("Field")


def _track_attrs(tid: str, track: dict[str, Any]) -> dict[str, str]:
    """The attributes of a track's ``TRACK`` element.

    What the app did not change goes back as the file had it: attributes the app does not
    know, the notation of a number ("120.00"), and nothing for an attribute that was not
    there. A changed or new value is written from the track dict.
    """
    out = {"TrackID": str(tid)}
    if not isinstance(track, _FileItem):
        for name, key, to_text in _ALWAYS_WRITTEN:
            out[name] = to_text(track.get(key))
        for name, key, to_text in _WRITTEN_WITH_VALUE:
            if track.get(key):
                out[name] = to_text(track[key])
        return out
    attrs, values = track.file_attrs, track.file_values
    changed = set()
    for name, key, to_text in (*_ALWAYS_WRITTEN, *_WRITTEN_WITH_VALUE):
        value = track.get(key)
        same = value == values[key]
        if name == "ColorID":  # the UI sends 2 for "2", and 0 for none
            same = str(value or 0) == str(values[key] or 0)
        if not same:
            changed.add(name)
            out[name] = to_text(value)
        elif name in attrs:
            out[name] = attrs[name]
    if "Location" in out and "Location" not in changed:
        out["Location"] = _readable_location(out["Location"], track["path"])
    out.update(_unknown_attrs(track, _KNOWN_ATTRS))
    if "ColorID" in changed and "Colour" in out:  # one colour, two notations
        colour = _COLOURS.get(out["ColorID"])
        if colour:
            out["Colour"] = colour
        else:
            del out["Colour"]
    return out


def _free_track_ids(root: ET.Element) -> Iterator[str]:
    """Ids no track and no playlist entry of the file uses, also no entry without a track."""
    used = {t.get("TrackID") for t in root.iterfind("COLLECTION/TRACK")}
    used.update(t.get("Key") for t in root.iterfind("PLAYLISTS//TRACK"))
    numbers = [int(i) for i in used if i and re.fullmatch(r"[0-9]{1,18}", i)]
    return map(str, itertools.count(max(numbers, default=0) + 1))


def _write_atomically(
    tree: ET.ElementTree, target: Path, before_swap: Callable[[], None] | None = None
) -> None:
    """Write ``tree`` beside ``target``, then swap it in: a failed write leaves the old file.

    ``tree.write`` used to stream straight onto the library file, so an attribute it
    could not serialise raised halfway and left the file truncated and unloadable. A
    read-only library file stays refused; ``os.replace`` alone would swap it out on POSIX.
    ``before_swap`` runs once the new file is complete and proven to parse; what it raises
    stops the swap.
    """
    if target.exists() and not os.access(target, os.W_OK):
        raise PermissionError(f"library file is read-only: {target}")
    tmp = target.with_name(target.name + ".tmp")
    try:
        write_clean_xml(tree, tmp)
        if before_swap is not None:
            before_swap()
        for attempt in range(_REPLACE_ATTEMPTS):
            try:
                os.replace(tmp, target)
                break
            except PermissionError:
                if attempt == _REPLACE_ATTEMPTS - 1:
                    raise
                time.sleep(_REPLACE_RETRY_S)
    finally:
        tmp.unlink(missing_ok=True)


@contextmanager
def db_lock():
    """Acquire `_db_write_lock` for the duration of the `with` block.

    Use this when several mutations must form one atomic transaction
    from a route handler, e.g.::

        with db_lock():
            db.add_track(...)
            db.add_track_to_playlist(...)

    The mutating methods of the library classes are already wrapped
    (`serialise_mutators`), so you only need this for multi-step transactions.
    """
    with _db_write_lock:
        yield


def _serialised(method):
    """Decorator: serialise a method against `_db_write_lock`."""

    @wraps(method)
    def wrapper(self, *args, **kwargs):
        with _db_write_lock:
            return method(self, *args, **kwargs)

    return wrapper


#: A public method whose name starts like this changes the library.
_MUTATOR_PREFIXES = (
    "add_",
    "create_",
    "delete_",
    "ensure_",
    "load_",
    "move_",
    "refresh_",
    "remove_",
    "rename_",
    "reorder_",
    "save",
    "set_",
    "unload_",
    "update_",
)


def serialise_mutators(cls):
    """Run every public mutator of ``cls`` (told by its name) under `_db_write_lock`.

    Replaces a hand-kept list of names that fell behind. A writer with another name takes
    ``db_lock()`` itself, like ``attach_import_anlz``, which holds it only around its row
    write. ``tests/test_master_db_lock_guard.py`` finds writers by the rbox calls they
    make, so one that does neither fails there.
    """
    for name, attr in list(vars(cls).items()):
        if inspect.isfunction(attr) and name.startswith(_MUTATOR_PREFIXES):
            setattr(cls, name, _serialised(attr))
    return cls


def _invalidates_tracks(method):
    """Decorator: drop the facade's memoised `tracks` view once ``method`` returns.

    The bump runs after the mutation, never before: a reader racing a bump that
    preceded the change would memoise the old state under the new version.
    """

    @wraps(method)
    def wrapper(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        finally:
            self._bump_tracks_version()

    return wrapper


# Every RekordboxXMLDB, so the exit flush reaches libraries with a pending save.
_xml_dbs: "weakref.WeakSet[RekordboxXMLDB]" = weakref.WeakSet()


def flush_pending_saves(lock_timeout: float = _EXIT_FLUSH_LOCK_TIMEOUT_S) -> bool:
    """Write every XML library with unsaved changes. True when none is left dirty.

    Registered with ``atexit``. A shutdown that ends in ``os._exit`` skips atexit
    and must call this itself first. Waits at most ``lock_timeout`` seconds for a
    writer holding ``_db_write_lock`` so a wedged request cannot hang the exit.
    """
    ok = True
    for xml_db in list(_xml_dbs):
        if not xml_db.pending_save:
            continue
        if not _db_write_lock.acquire(timeout=lock_timeout):
            logger.error("flush_pending_saves: db lock busy, %s not saved", xml_db._xml_path)
            ok = False
            continue
        try:
            ok = xml_db.flush() and ok
        finally:
            _db_write_lock.release()
    return ok


atexit.register(flush_pending_saves)


class LibraryNotOpen(RuntimeError):
    """Refused: the XML library file is on disk but not in memory, nothing can be added to it."""


#: Tracks named in ``RekordboxXMLDB.load_error``; a broken export can have thousands.
_MAX_NAMED_TRACKS = 3


class UnreadableNumber(ValueError):
    """An XML number that cannot be read; the text names the track, field and value."""


def _xml_number(
    node: ET.Element, attr: str, cast: Callable[[str], Any], *, empty_ok: bool = False
) -> Any:
    """``attr`` as a number, 0 when it is missing (or empty, with ``empty_ok``)."""
    raw = node.get(attr)
    if raw is None or (not raw and empty_ok):
        return cast("0")
    try:
        return cast(raw)
    except ValueError as e:
        raise UnreadableNumber(f'{attr}="{raw}"') from e


class RekordboxXMLDB:
    #: Why the last ``load_xml`` failed, in words for the user; None = it did not, or see the log.
    load_error: str | None = None

    #: What ``load_xml`` replaces, and puts back when the file fails halfway.
    _LOADED_STATE = (
        "_xml_path",
        "_file_state",
        "tracks",
        "playlists",
        "playlists_tracks",
        "artists",
        "genres",
        "_root_attrs",
        "_other_sections",
        "_root_node_attrs",
        "_collection_attrs",
        "_playlists_attrs",
    )
    #: ``DJ_PLAYLISTS`` attributes and the elements beside COLLECTION and PLAYLISTS
    #: (``PRODUCT``) of the loaded file; the save writes them back.
    _root_attrs: Mapping[str, str] = MappingProxyType({})
    _other_sections: tuple[ET.Element, ...] = ()
    #: Attributes of the ``ROOT`` playlist node the app does not know.
    _root_node_attrs: Mapping[str, str] = MappingProxyType({})
    #: Attributes of ``COLLECTION`` and ``PLAYLISTS`` the app does not know.
    _collection_attrs: Mapping[str, str] = MappingProxyType({})
    _playlists_attrs: Mapping[str, str] = MappingProxyType({})
    #: Path -> track, built for the first playlist that names tracks by path; load only.
    _by_path: dict[str, dict[str, Any]] | None = None

    #: Number in the id given out last. It only rises, also over a load: an id the UI still
    #: holds must not name something newer.
    _last_id = 0

    #: Why the last ``load_xml`` failed: ("missing" | "unreadable", cause). None = it did not.
    load_failure: tuple[str, str] | None = None

    def __init__(self):
        self._xml_path = Path("rekordbox.xml")
        # The library file as this app last read or wrote it; None = never.
        self._file_state: FileState | None = None
        self._save_failure_told = False
        self.tracks = {}  # ID -> Track Dict
        self.playlists = []  # List of playlist nodes
        self.playlists_tracks = defaultdict(list)
        self.artists = []
        self.genres = []
        self.loaded = False
        # Coalesced save state. _flush_cv guards the fields below; lock order is
        # _db_write_lock -> _flush_cv, never the reverse.
        self.flush_delay_s = _SAVE_DEBOUNCE_S
        self.flush_max_delay_s = _SAVE_MAX_DELAY_S
        self._flush_cv = threading.Condition(threading.Lock())
        self._dirty = False
        self._mutation_gen = 0
        self._first_dirty_at = 0.0
        self._last_mutation_at = 0.0
        self._flusher: threading.Thread | None = None
        _xml_dbs.add(self)

    @property
    def xml_path(self) -> Path:
        """Library file path. Flushes pending changes first, so whoever opens it sees them."""
        if self._dirty:
            self.flush()
        return self._xml_path

    @xml_path.setter
    def xml_path(self, value: str | Path) -> None:
        # Pending changes belong to the file they were made against.
        if self._dirty:
            self.flush()
        if Path(value) != self._xml_path:
            self._file_state = None
        self._xml_path = Path(value)

    @property
    def pending_save(self) -> bool:
        """True while a mutation is in memory but not yet in the library file."""
        return self._dirty

    def _file_not_open(self) -> bool:
        """True while the library file exists but was never loaded or written from here.

        Nothing loaded yet, the first load failed, or the user unloaded the library:
        memory is empty then, and a save would replace the whole file with that.
        """
        return not self.loaded and self._xml_path.exists()

    def _require_open(self) -> None:
        """Refuse a track or playlist that could never be saved (``_file_not_open``)."""
        if self._file_not_open():
            raise LibraryNotOpen(
                f"The library file {self._xml_path.name} is not open (not loaded yet, or it "
                "could not be read). Nothing was changed."
            )

    def import_refusal(self, path: str | Path) -> str | None:
        """Why this library cannot take the file ``path`` now, None when it can: its own
        file is not open. Asked before the analysis, which would be for nothing."""
        try:
            self._require_open()
        except LibraryNotOpen as e:
            return str(e)
        return None

    def _mark_dirty(self) -> None:
        """Record a mutation and make sure the debounce flusher is running."""
        now = time.monotonic()
        with self._flush_cv:
            self._mutation_gen += 1
            if not self._dirty:
                self._dirty = True
                self._first_dirty_at = now
            self._last_mutation_at = now
            if self._flusher is None:
                self._flusher = threading.Thread(
                    target=self._flush_loop, name="xml-save-debounce", daemon=True
                )
                self._flusher.start()

    def _flush_loop(self) -> None:
        """Write once mutations pause; exit when clean, or after a failed write.

        A failed write leaves the library dirty and stops the thread instead of
        retrying in a loop: the next mutation, an explicit flush or the exit flush
        tries again.
        """
        while True:
            with self._flush_cv:
                while True:
                    if not self._dirty:
                        self._flusher = None
                        return
                    now = time.monotonic()
                    due = min(
                        self._last_mutation_at + self.flush_delay_s,
                        self._first_dirty_at + self.flush_max_delay_s,
                    )
                    if now >= due:
                        break
                    self._flush_cv.wait(due - now)
            if not self.flush():
                with self._flush_cv:
                    self._flusher = None
                return

    def flush(self) -> bool:
        """Write pending changes now. True when the file holds everything in memory."""
        with _db_write_lock:
            if not self._dirty:
                return True
            return self.save_xml()

    def _discard_pending(self) -> None:
        """Forget unsaved changes: memory was replaced by (or reset away from) the file."""
        with self._flush_cv:
            self._dirty = False
            self._flush_cv.notify_all()

    def load_xml(self, path: str) -> bool:
        """Replace the library in memory with the file at ``path``. False = nothing replaced.

        All or nothing: a file that broke halfway used to leave its first tracks in
        memory, bound to that file, and the next save wrote the fragment over it. Call
        this through ``RekordboxDB.load_library``: ``tracks`` is half full while it runs,
        so no save may get in between.
        """
        if self._dirty and not self.flush():
            logger.warning("load_xml: unsaved changes to %s are lost", self._xml_path)
        before = {name: getattr(self, name) for name in self._LOADED_STATE}
        self.load_error = None
        self.load_failure = None
        try:
            # Before the read: a file replaced while it is read counts as changed later.
            state = file_state(Path(path))
            tree = ET.parse(path)
            root = tree.getroot()
            if root.tag != "DJ_PLAYLISTS":
                # It would open as an empty library and be overwritten by the next save.
                raise ValueError(f"not a Rekordbox library (root element <{root.tag}>)")
            self._xml_path = Path(path)
            self._file_state = state
            self._root_attrs = dict(root.attrib)
            self._other_sections = tuple(
                e for e in root if e.tag not in ("COLLECTION", "PLAYLISTS")
            )
            for section in self._other_sections:
                section.tail = None

            # PARSE COLLECTION
            collection = root.find("COLLECTION")
            self.tracks = {}
            self._collection_attrs = {}
            renumbered = 0
            if collection is not None:
                self._collection_attrs = {
                    k: v for k, v in collection.attrib.items() if k != "Entries"
                }
                unreadable: list[str] = []
                free_ids = _free_track_ids(root)
                for t in collection.findall("TRACK"):
                    tid = t.get("TrackID")
                    if not tid or tid in self.tracks:
                        tid = next(free_ids)
                        renumbered += 1
                    try:
                        self._parse_track(t, tid)
                    except UnreadableNumber as e:
                        # Not read as 0: the next save would write the 0 over the value.
                        unreadable.append(
                            f'"{t.get("Name", "")}" (TrackID {t.get("TrackID")}): {e}'
                        )
                if unreadable:
                    self.load_error = "Numbers that cannot be read: " + "; ".join(
                        unreadable[:_MAX_NAMED_TRACKS]
                    )
                    if len(unreadable) > _MAX_NAMED_TRACKS:
                        self.load_error += f"; {len(unreadable) - _MAX_NAMED_TRACKS} more tracks"
                    raise UnreadableNumber(self.load_error)

            # PARSE PLAYLISTS (accept both schemas: with or without ROOT wrapper)
            playlists_root = root.find("PLAYLISTS")
            self.playlists = []
            self._root_node_attrs = {}
            self._playlists_attrs = {}
            # Keyed by position + name: entries of the library before this one would join
            # a playlist of the same name here.
            self.playlists_tracks = defaultdict(list)
            if playlists_root is not None:
                self._playlists_attrs = dict(playlists_root.attrib)
                top_nodes = playlists_root.findall("NODE")
                # Standard Rekordbox-XML: single ROOT wrapper of Type=0 carrying all top-level playlists
                if len(top_nodes) == 1 and top_nodes[0].get("Type") == "0":
                    self._root_node_attrs = {
                        k: v for k, v in top_nodes[0].attrib.items() if k not in _NODE_NAMES
                    }
                    self.playlists = self._parse_playlist_node(top_nodes[0], parent_id="ROOT")
                else:
                    # Flat fallback: NODEs directly under PLAYLISTS are the top-level playlists
                    self.playlists = self._recursive_playlist_parse(playlists_root, "ROOT")

            # Extract Metadata
            self._extract_metadata()
            self.loaded = True
            self._discard_pending()
            if renumbered:
                logger.warning("load_xml: %d track(s) got a new TrackID", renumbered)
                add_notice(
                    "track_ids",
                    f"{renumbered} track(s) in {self._xml_path.name} had no TrackID or one that "
                    "another track already uses. They got a new number, all tracks are kept.",
                    self._xml_path,
                )
            logger.info(
                f"Loaded XML: {len(self.tracks)} tracks, {len(self.playlists)} playlist nodes"
            )
            return True
        except Exception as e:
            for name, value in before.items():
                setattr(self, name, value)
            reason = "missing" if isinstance(e, FileNotFoundError) else "unreadable"
            self.load_failure = (reason, str(e))
            logger.error(f"Failed to load XML: {e}")
            return False
        finally:
            self._by_path = None  # it would keep every track of this library alive
            # After a failed load too: a reader may have counted the half-read tracks.
            self._forget_label_album_counts()

    def _parse_track(self, node: ET.Element, tid: str) -> None:
        track = _FileTrack.of(
            {
                "id": tid,
                "Title": node.get("Name"),
                "Artist": node.get("Artist"),
                "Album": node.get("Album"),
                "BPM": _xml_number(node, "AverageBpm", float, empty_ok=True),
                "Rating": _xml_number(node, "Rating", int, empty_ok=True),
                "ColorID": _color_id(node),
                "Comment": node.get("Comments"),
                "path": self._decode_path(node.get("Location", "")),
                "Key": node.get("Tonality"),
                "Genre": node.get("Genre"),
                "Label": node.get("Label"),
                "TotalTime": _xml_number(node, "TotalTime", float, empty_ok=True),
                "Bitrate": _xml_number(node, "BitRate", int, empty_ok=True),
                "PlayCount": _xml_number(node, "PlayCount", int, empty_ok=True),
                "Composer": node.get("Composer", ""),
                "Remixer": node.get("Remixer", ""),
                "Lyricist": node.get("Lyricist", ""),
                "Subtitle": node.get("Subtitle", ""),
                "ReleaseYear": _xml_number(node, "Year", int, empty_ok=True),
                "StockDate": node.get("DateAdded", ""),
                "SampleRate": _xml_number(node, "SampleRate", int, empty_ok=True),
                "ISRC": node.get("ISRC", ""),
            },
            node,
        )
        self.tracks[tid] = track

        beat_grid = []
        for tempo in node.findall("TEMPO"):
            beat = {
                "time": _xml_number(tempo, "Inizio", float),
                "bpm": _xml_number(tempo, "Bpm", float),
                "beat": _xml_number(tempo, "Battito", int) if "Battito" in tempo.attrib else 1,
                "metro": tempo.get("Metro", "4/4"),
            }
            # Only where the dict loses something, also the notation of a number ("120.00"):
            # a grid can have a TEMPO per beat.
            known = (
                tempo.attrib.keys() == _TEMPO_NAMES
                and str(beat["bpm"]) == tempo.attrib["Bpm"]
                and str(beat["time"]) == tempo.attrib["Inizio"]
            )
            beat_grid.append(beat if known else _FileItem.of(beat, tempo))
        self.tracks[tid]["beatGrid"] = beat_grid

        position_marks = []
        for mark in node.findall("POSITION_MARK"):
            m_data = {
                "Name": mark.get("Name", ""),
                "Type": mark.get("Type", "0"),
                "Start": _xml_number(mark, "Start", float),
                "Num": _xml_number(mark, "Num", int) if "Num" in mark.attrib else -1,
            }
            for name in _MARK_COLOURS:
                if name in mark.attrib:
                    m_data[name] = _xml_number(mark, name, int, empty_ok=True)
            if mark.get("End"):
                m_data["End"] = _xml_number(mark, "End", float)
            position_marks.append(_FileItem.of(m_data, mark))
        self.tracks[tid]["positionMarks"] = position_marks
        track.file_children = _unknown_children(node, len(beat_grid), len(position_marks))

    def _decode_path(self, location: str) -> str:
        if not location:
            return ""
        try:
            path = location
            if path.startswith("file://localhost/"):
                path = path.removeprefix("file://localhost/")
                if os.name == "nt" and path.startswith("/"):
                    path = "/" + path  # file://localhost//nas/music/a.mp3
            elif path.startswith("file://"):
                path = path.removeprefix("file://")
                host = path.partition("/")[0]
                if host and ":" not in host:
                    path = "//" + path  # file://nas/music/a.mp3
            decoded = unquote(path)

            if os.name == "nt" and re.match(r"/+[A-Za-z][\w+.-]*:", decoded):
                decoded = decoded.lstrip("/")  # a drive or "soundcloud:"
            elif (
                os.name != "nt"
                and not decoded.startswith(("/", *_STREAMING_PREFIXES))
                and ":" not in decoded[0:3]
            ):
                # Writers (xml_generator.location_for_path, Rekordbox) drop the root
                # slash after "localhost/"; on POSIX the path must get it back. A
                # streaming address ("soundcloud:tracks/9") never had one.
                decoded = "/" + decoded
            return os.path.normpath(decoded)
        except Exception as e:
            logger.error(f"Error decoding path {location}: {e}")
            return location

    def _parse_playlist_node(self, node, parent_id):
        if node is None:
            return []
        return self._recursive_playlist_parse(node, parent_id)

    def _recursive_playlist_parse(self, node, parent_id, seq_start=0):
        flat_list = []
        if node is None:
            return []
        for i, child in enumerate(node.findall("NODE")):
            child_name = child.get("Name")
            child_type = child.get("Type")
            my_id = f"{parent_id}_{i}_{child_name}"
            node_data = _FileList.of(
                {
                    "ID": my_id,
                    "Name": child_name,
                    "ParentID": parent_id,
                    "Type": child_type,
                    "Seq": seq_start + i,
                },
                child,
            )
            node_data.file_entries = ()
            node_data.by_location = child.get("KeyType") == "1"
            node_data.file_rule = None
            if child_type == "1":
                node_data.file_entries = self._cache_playlist_tracks(my_id, child)
                node_data["Count"] = len(self.playlists_tracks[my_id])
                node_data["Entries"] = child.get("Entries", "0")
            elif child_type == "4":
                # Smart playlist — parse SmartList sub-element if present
                from .smart_playlist_engine import from_xml_node

                node_data.file_rule = sl = child.find("SmartList")
                node_data["SmartList"] = from_xml_node(sl) if sl is not None else {}
                # Cache materialised tracks too (snapshot at load)
                node_data.file_entries = self._cache_playlist_tracks(my_id, child)
                node_data["Entries"] = child.get("Entries", "0")
            flat_list.append(node_data)
            if child_type == "0":
                flat_list.extend(self._recursive_playlist_parse(child, my_id))
        return flat_list

    def _cache_playlist_tracks(self, pid: str, node: ET.Element) -> tuple[_FileEntry, ...]:
        """Fill the list the app shows; return ``_FileList.file_entries`` for the save."""
        if not hasattr(self, "playlists_tracks"):
            self.playlists_tracks = defaultdict(list)
        by_location = node.get("KeyType") == "1"
        entries: list[_FileEntry] = []
        more_than_shown = False
        for t in node.findall("TRACK"):
            key = t.get("Key")
            track = self._track_at(key) if by_location else self.tracks.get(key)
            if track is not None:
                self.playlists_tracks[pid].append(track)
            elif not key:
                continue  # names nothing
            entries.append(_FileEntry(t.attrib, None if track is None else str(track["id"])))
            more_than_shown = more_than_shown or track is None or len(t.attrib) > 1
        return tuple(entries) if more_than_shown else ()

    def _track_at(self, location: str | None) -> dict[str, Any] | None:
        """The track a playlist entry of ``KeyType="1"`` names by its ``Location``."""
        if self._by_path is None:
            self._by_path = {}
            for track in self.tracks.values():
                self._by_path.setdefault(os.path.normcase(track["path"]), track)
        path = self._decode_path(location or "")
        return self._by_path.get(os.path.normcase(path)) if path else None

    def get_playlist_tracks(self, pid):
        return self.playlists_tracks.get(str(pid), [])

    def entries_without_track(self, pid: str) -> int:
        """Entries of the file's list that name no track of the collection; not shown, but saved."""
        node = self.find_playlist(pid)
        entries = node.file_entries if isinstance(node, _FileList) else ()
        return sum(entry.tid is None for entry in entries)

    def read_playlist_tracks(self, pid: str) -> list[dict[str, Any]]:
        """``get_playlist_tracks``, but an unknown id raises ``PlaylistNotFound``."""
        if self.find_playlist(pid) is None:
            raise PlaylistNotFound(str(pid))
        return self.get_playlist_tracks(pid)

    def get_track_details(self, tid):
        return self.tracks.get(str(tid))

    def _extract_metadata(self):
        artist_counts = defaultdict(int)
        genre_counts = defaultdict(int)
        for t in self.tracks.values():
            if t.get("Artist"):
                track_artists = self._split_artists(t["Artist"])
                for artist in track_artists:
                    artist_counts[artist] += 1
            if t.get("Genre"):
                genre_counts[t["Genre"]] += 1

        self.artists = []
        threshold = 0
        try:
            from .services import SettingsManager

            threshold = SettingsManager.load().get("artist_view_threshold", 0)
        except (OSError, ValueError, KeyError, AttributeError) as e:
            logger.warning(
                "database: failed to load artist_view_threshold — using 0 (%s)",
                e,
            )

        for i, (name, count) in enumerate(sorted(artist_counts.items())):
            if count >= threshold:
                self.artists.append({"id": f"art_{i}", "name": name, "track_count": count})
        self.genres = [
            {"id": f"gen_{i}", "name": name, "track_count": count}
            for i, (name, count) in enumerate(sorted(genre_counts.items()))
        ]

    def _forget_label_album_counts(self) -> None:
        """Drop the cached label and album lists: tracks were added, deleted or replaced."""
        self.get_all_labels.cache_clear()
        self.get_all_albums.cache_clear()

    @lru_cache(maxsize=1)
    def get_all_labels(self):
        label_counts = defaultdict(int)
        for t in self.tracks.values():
            label = t.get("Label")
            if label:
                normalized = self._normalize_artist_name(label)
                label_counts[normalized] += 1
        return [
            {"id": f"lbl_{i}", "name": name, "track_count": count}
            for i, (name, count) in enumerate(sorted(label_counts.items()))
        ]

    @lru_cache(maxsize=1)
    def get_all_albums(self):
        album_counts = defaultdict(int)
        for t in self.tracks.values():
            album = t.get("Album")
            if album:
                album_counts[album] += 1
        return [
            {"id": f"alb_{i}", "name": name, "track_count": count}
            for i, (name, count) in enumerate(sorted(album_counts.items()))
        ]

    def _split_artists(self, artist_str):
        if not artist_str:
            return []
        # Split by common separators: , & / ; feat. ft. vs. with
        parts = re.split(
            r"(?i),|&|/|;|\s+feat\.?\s+|\s+ft\.?\s+|\s+vs\.?\s+|\s+with\s+", artist_str
        )
        out = []
        for part in parts:
            part = part.strip()
            if not part:
                continue
            # Normalisation can consume the whole name: "Premiere:", "01 - " and
            # "supported by" all collapse to "". An empty name became a ghost
            # entry in the artist list that counted tracks but resolved back to
            # none, because get_tracks_by_artist bails on a falsy name. Keep the
            # raw part instead so the tracks stay reachable.
            out.append(self._normalize_artist_name(part) or part)
        return out

    def _normalize_artist_name(self, name):
        if not name:
            return ""

        # 0. Check for manual mapping first
        try:
            from .services import MetadataManager

            mapped = MetadataManager.get_mapped_name("artists", name)
            if mapped != name:
                return mapped
        except Exception as e:
            logger.debug(
                "database: artist-name mapping failed for %r (%s)",
                name,
                e,
            )

        # 1. Strip leading numbers like "01 ", "1. ", "02-", "1 "
        name = re.sub(r"^\d{1,2}[\s.-]+", "", name)

        # 2. Strip common prefixes (case insensitive)
        name = re.sub(r"(?i)^.*(supported by|premiere:?|exclusive:?|dj\s+)\s*", "", name)

        # 3. Strip common suffixes (case insensitive)
        name = re.sub(
            r"(?i)\s+(re-?edit|edit|r[em]+ix|rework|bootleg|flip|cut|vip)\s*.*$", "", name
        )

        return name.strip()

    def get_tracks_by_artist(self, aid):
        artist_name = next((a["name"] for a in self.artists if a["id"] == aid), None)
        if not artist_name:
            return []
        return [
            t
            for t in self.tracks.values()
            if artist_name in self._split_artists(t.get("Artist", ""))
        ]

    def get_tracks_by_label(self, aid):
        label_name = next((l["name"] for l in self.get_all_labels() if l["id"] == aid), None)
        if not label_name:
            return []
        return [
            t
            for t in self.tracks.values()
            if self._normalize_artist_name(t.get("Label", "")) == label_name
        ]

    def get_tracks_by_album(self, aid):
        album_name = next((a["name"] for a in self.get_all_albums() if a["id"] == aid), None)
        if not album_name:
            return []
        return [t for t in self.tracks.values() if t.get("Album") == album_name]

    def _new_id(self, find: Callable[[str], Any], prefix: str = "") -> str:
        """An id for a new track or playlist node that ``find`` does not know.

        The time in ms alone repeats: Windows moves the clock in steps of 15.6 ms.
        Needs no lock of its own: only ``add_*`` and ``create_*`` methods call it, and
        ``serialise_mutators`` runs those one at a time.
        """
        self._last_id = max(int(time.time() * 1000), self._last_id + 1)
        while find(f"{prefix}{self._last_id}") is not None:
            self._last_id += 1
        return f"{prefix}{self._last_id}"

    def add_track(self, track_data):
        self._require_open()
        tid = track_data.get("TrackID") or self._new_id(self.tracks.get)
        track_data["id"] = tid
        if not track_data.get("StockDate"):
            track_data["StockDate"] = track_data.get("DateAdded") or date.today().isoformat()
        self.tracks[tid] = track_data
        self._mark_dirty()
        self._forget_label_album_counts()
        logger.info(f"Added track {tid} to XML library.")
        return tid

    def _holder_of_playlist_id(self, pid: str) -> Any:
        """The node with this id, or the track list kept under it; ``None`` = the id is free.

        A list that is no longer in the tree can still have its tracks here.
        """
        node = self.find_playlist(pid)
        return node if node is not None else self.playlists_tracks.get(pid)

    def create_playlist(self, name, parent_id="ROOT", is_folder=False):
        """Create a new playlist node in the XML library.
        Type "1" = playlist (holds tracks), Type "0" = folder (holds children).
        """
        self._require_open()
        pid = self._new_id(self._holder_of_playlist_id, "pl_")
        node = {
            "ID": pid,
            "Name": name,
            "Type": "0" if is_folder else "1",
            "ParentID": parent_id,
            "Tracks": [],
        }
        self.playlists.append(node)
        self.playlists_tracks[pid] = []
        self._mark_dirty()
        logger.info(f"Created XML playlist '{name}' (pid={pid})")
        return node

    def add_track_to_playlist(self, pid, tid):
        """Append track tid to playlist pid in the XML library."""
        pid = str(pid)
        tid = str(tid)
        track = self.tracks.get(tid)
        if not track:
            logger.warning(f"add_track_to_playlist: track {tid} not in library")
            return False
        if self.find_playlist(pid) is None:
            # Filed under an id no list has, the entry would be lost with the next save.
            logger.warning("add_track_to_playlist: no playlist %s (deleted?)", pid)
            return False
        existing_ids = {
            str(t.get("id") or t.get("TrackID")) for t in self.playlists_tracks.get(pid, [])
        }
        if tid in existing_ids:
            return True  # already there
        self.playlists_tracks[pid].append(track)
        self._mark_dirty()
        return True

    def find_playlist_by_name(self, name):
        """Walk playlists tree, return first matching node."""

        def _walk(nodes):
            for n in nodes:
                if n.get("Name") == name:
                    return n
                children = n.get("Children") or []
                hit = _walk(children)
                if hit:
                    return hit
            return None

        return _walk(self.playlists)

    def find_playlist(self, pid):
        """Get playlist node by ID."""
        pid = str(pid)
        for p in self.playlists:
            if str(p.get("ID")) == pid:
                return p
        return None

    def get_playlist_tree(self):
        """Build hierarchical tree (same shape as LiveRekordboxDB.get_playlist_tree)."""
        if not self.playlists:
            return []
        node_map = {r["ID"]: {**r, "Children": []} for r in self.playlists}
        tree = []
        for r in self.playlists:
            pid = r.get("ParentID")
            if pid in node_map:
                node_map[pid]["Children"].append(node_map[r["ID"]])
            elif str(pid).upper() == "ROOT":
                tree.append(node_map[r["ID"]])
        for node in node_map.values():
            node["Children"].sort(key=lambda x: x.get("Seq", 0))
        tree.sort(key=lambda x: x.get("Seq", 0))
        return tree

    @staticmethod
    def _playlist_entry_index(tracks: list[dict[str, Any]], tid: str, index: int | None) -> int:
        """Index of the entry an edit means: the first of ``tid`` (-1: none) or ``index``.

        Raises ``PlaylistEntryChanged`` when ``index`` does not hold that track.
        """
        ids = (str(t.get("id") or t.get("TrackID")) for t in tracks)
        if index is None:
            return next((i for i, known in enumerate(ids) if known == tid), -1)
        if not 0 <= index < len(tracks) or list(ids)[index] != tid:
            raise PlaylistEntryChanged(f"position {index} does not hold track {tid}")
        return index

    def remove_track_from_playlist(self, pid, tid, index: int | None = None):
        """Remove track tid from playlist pid (does not delete from collection).

        One entry per call: a playlist can hold a track twice. The first, or the one at
        0-based ``index``. Same as live mode.
        """
        pid = str(pid)
        tid = str(tid)
        tracks = self.playlists_tracks.get(pid, [])
        idx = self._playlist_entry_index(tracks, tid, index)
        if idx < 0:
            return False
        del tracks[idx]
        self._mark_dirty()
        return True

    def reorder_playlist_track(self, pid, tid, new_index, from_index: int | None = None):
        """Move track tid within playlist pid to position new_index (0-based).

        The first entry of the track moves, or the one at ``from_index``.
        """
        pid = str(pid)
        tid = str(tid)
        tracks = self.playlists_tracks.get(pid, [])
        idx = self._playlist_entry_index(tracks, tid, from_index)
        if idx < 0:
            return False
        track = tracks.pop(idx)
        new_index = max(0, min(new_index, len(tracks)))
        tracks.insert(new_index, track)
        self._mark_dirty()
        return True

    def rename_playlist(self, pid, new_name):
        """Rename playlist/folder by id."""
        node = self.find_playlist(pid)
        if not node:
            return False
        node["Name"] = new_name
        self._mark_dirty()
        return True

    def move_playlist(self, pid, new_parent_id, target_id=None, position=None):
        """Move playlist node. position can be:
        - int (XML-native order)
        - "inside"/"before"/"after" with target_id (Live-DB style)
        """
        node = self.find_playlist(pid)
        if not node:
            return False
        # Determine final parent
        if position in ("inside",) and target_id:
            new_parent_id = target_id
        elif position in ("before", "after") and target_id:
            sibling = self.find_playlist(target_id)
            if sibling:
                new_parent_id = sibling.get("ParentID") or "ROOT"
        # Cycle protection
        target = (
            self.find_playlist(new_parent_id) if new_parent_id and new_parent_id != "ROOT" else None
        )
        if target:
            cur = target
            while cur:
                if str(cur.get("ID")) == str(pid):
                    logger.warning("move_playlist: cycle detected")
                    return False
                pp = cur.get("ParentID")
                cur = self.find_playlist(pp) if pp and pp != "ROOT" else None
        node["ParentID"] = str(new_parent_id) if new_parent_id else "ROOT"
        if isinstance(position, int):
            self.playlists.remove(node)
            siblings = [p for p in self.playlists if p.get("ParentID") == node["ParentID"]]
            if 0 <= position < len(siblings):
                insert_at = self.playlists.index(siblings[position])
            else:
                insert_at = len(self.playlists)
            self.playlists.insert(insert_at, node)
        self._mark_dirty()
        return True

    def delete_playlist(self, pid):
        """Delete playlist + all child playlists/folders recursively."""
        pid = str(pid)
        node = self.find_playlist(pid)
        if not node:
            return False

        def _collect_descendants(parent_id):
            result = [parent_id]
            for p in self.playlists:
                if p.get("ParentID") == parent_id:
                    result.extend(_collect_descendants(str(p.get("ID"))))
            return result

        to_delete = set(_collect_descendants(pid))
        self.playlists = [p for p in self.playlists if str(p.get("ID")) not in to_delete]
        for did in to_delete:
            self.playlists_tracks.pop(did, None)
        self._mark_dirty()
        logger.info(f"Deleted XML playlist tree rooted at {pid} ({len(to_delete)} nodes)")
        return True

    def create_folder(self, name, parent_id="ROOT"):
        """Convenience wrapper: create_playlist(is_folder=True)."""
        return self.create_playlist(name, parent_id=parent_id, is_folder=True)

    def create_smart_playlist(self, name, criteria, parent_id="ROOT"):
        """Smart playlist (Type=4). criteria = dict matching Rekordbox <SmartList> spec.
        Example: {"LogicalOperator": "all", "AutomaticUpdate": "1",
                  "conditions": [{"Field": "8", "Operator": "0", "ValueLeft": "120", "ValueRight": "130", "ValueUnit": "0"}]}
        """
        self._require_open()
        pid = self._new_id(self._holder_of_playlist_id, "pl_")
        node = {
            "ID": pid,
            "Name": name,
            "Type": "4",
            "ParentID": parent_id,
            "Tracks": [],
            "SmartList": criteria or {},
        }
        self.playlists.append(node)
        self.playlists_tracks[pid] = []
        self._mark_dirty()
        return node

    def update_smart_playlist(self, pid, criteria):
        node = self.find_playlist(pid)
        if not node:
            return False
        node["SmartList"] = criteria
        self._mark_dirty()
        return True

    def evaluate_smart_playlist(self, pid):
        """Apply smart-list criteria → list of matching tracks."""
        from .smart_playlist_engine import evaluate

        node = self.find_playlist(pid)
        if not node or node.get("Type") != "4":
            return []
        return evaluate(node.get("SmartList", {}), list(self.tracks.values()))

    def delete_track(self, tid):
        tid = str(tid)
        if tid in self.tracks:
            del self.tracks[tid]
            # Remove from every playlist
            for pid in list(self.playlists_tracks.keys()):
                self.playlists_tracks[pid] = [
                    t
                    for t in self.playlists_tracks[pid]
                    if str(t.get("id") or t.get("TrackID")) != tid
                ]
            self._mark_dirty()
            self._forget_label_album_counts()
            logger.info(f"Deleted track {tid} from XML library.")
            return True
        return False

    def save_xml(self) -> bool:
        """Write the library file now, pending debounce or not. True on success.

        Clears the dirty flag only when no mutation slipped in while the file was
        being built, so a change made mid-write still gets its own save.
        """
        with _db_write_lock:
            with self._flush_cv:
                gen = self._mutation_gen
            error = self._write_xml()
            ok = error is None
            if ok:
                self._save_failure_told = False
                with self._flush_cv:
                    if self._mutation_gen == gen:
                        self._dirty = False
                        self._flush_cv.notify_all()
            elif not self._save_failure_told:
                # Once per run of failures: every further edit fails the same way.
                self._save_failure_told = True
                add_notice(
                    "save_failed",
                    f"The library could not be saved ({error}). The file on disk is unchanged, "
                    "your latest changes are only in memory.",
                    self._xml_path,
                )
            return ok

    def _keep_foreign_version(self) -> None:
        """Copy the library file aside when another program wrote it since we last did.

        Raises ``OSError`` when the copy fails: the save must not go on then.
        """
        state = file_state(self._xml_path)
        if state is None or state == self._file_state:
            return
        copy = keep_dated_copy(self._xml_path, "external")
        self._file_state = state  # kept: a retry after a failed swap needs no second copy
        logger.warning(
            "save_xml: %s was changed outside the app, its version is kept as %s",
            self._xml_path,
            copy.name,
        )
        add_notice(
            "external_change",
            f"{self._xml_path.name} was changed by another program. Your library was saved "
            f"over it, the other version is kept as {copy.name}.",
            self._xml_path,
            copy,
        )

    def start_empty(self, path: Path, state: FileState | None) -> None:
        """Become an empty library in ``path`` and write it; ``state`` = the file it replaces.

        Raises ``LibraryNotSaved`` with the library before it still open.
        """
        before = {name: getattr(self, name) for name in (*self._LOADED_STATE, "loaded")}
        self._xml_path = path
        self._file_state = state
        self.tracks = {}
        self.playlists = []
        self.playlists_tracks = defaultdict(list)
        self.artists = []
        self.genres = []
        self._root_attrs = {}
        self._other_sections = ()
        self._root_node_attrs = {}
        self._collection_attrs = {}
        self._playlists_attrs = {}
        self.loaded = True
        error = self._write_xml()
        if error is not None:
            for name, value in before.items():
                setattr(self, name, value)
            self._forget_label_album_counts()
            raise LibraryNotSaved(f"The new library could not be written: {error}")
        self._forget_label_album_counts()
        self._discard_pending()

    def _write_xml(self) -> str | None:
        """Write the library file; None on success, else why the file on disk is unchanged."""
        try:
            if self._file_not_open():
                logger.error("save_xml: %s was never loaded, not overwriting it", self._xml_path)
                return "the file is not open"
            root = ET.Element("DJ_PLAYLISTS", {"Version": "1.0.0", **self._root_attrs})
            root.extend(self._other_sections)
            count = str(len(self.tracks))
            collection = ET.SubElement(
                root, "COLLECTION", dict(self._collection_attrs), Entries=count
            )
            locations: dict[str, str] = {}
            for tid, track in self.tracks.items():
                t_node = ET.SubElement(collection, "TRACK", _track_attrs(tid, track))
                locations[str(tid)] = t_node.get("Location", "")
                for beat in track.get("beatGrid", []):
                    ET.SubElement(t_node, "TEMPO", _tempo_attrs(beat))
                tempos = len(t_node)
                for mark in track.get("positionMarks", []):
                    ET.SubElement(t_node, "POSITION_MARK", _mark_attrs(mark))
                _add_unknown_children(t_node, track, tempos)
            playlists_root = ET.SubElement(root, "PLAYLISTS", dict(self._playlists_attrs))
            # Wrap in a top-level ROOT NODE (Type=0) so the Rekordbox XML schema
            # — and our own _recursive_playlist_parse — can walk the tree.
            playlists_root_node = ET.SubElement(
                playlists_root,
                "NODE",
                dict(self._root_node_attrs),
                Name="ROOT",
                Type="0",
                Count=str(len([p for p in self.playlists if p.get("ParentID") == "ROOT"])),
            )

            def build_xml_node(parent_node, pid):
                children = [p for p in self.playlists if p["ParentID"] == pid]
                for child in sorted(children, key=lambda x: x.get("Seq", 0)):
                    ctype = child.get("Type", "1")
                    node = ET.SubElement(
                        parent_node,
                        "NODE",
                        _unknown_attrs(child, _NODE_NAMES),
                        Name=child["Name"],
                        Type=ctype,
                    )
                    if ctype == "0":
                        # Folder
                        node.set(
                            "Count",
                            str(len([p for p in self.playlists if p["ParentID"] == child["ID"]])),
                        )
                        build_xml_node(node, child["ID"])
                    elif ctype == "4":
                        # Smart playlist
                        _add_smart_list(node, child)
                        # Optional: also persist current materialised matches for tools that read XML literally
                        try:
                            from .smart_playlist_engine import evaluate as _eval_smart

                            matched = _eval_smart(
                                child.get("SmartList") or {}, list(self.tracks.values())
                            )
                        except Exception:
                            matched = []
                        by_location, entries = _playlist_entries(child, matched, locations)
                        if by_location:
                            node.set("KeyType", "1")
                        node.set("Entries", str(len(entries)))
                        for attrs in entries:
                            ET.SubElement(node, "TRACK", attrs)
                    else:
                        # Normal playlist (Type=1)
                        tracks_in_pl = self.playlists_tracks.get(child["ID"], [])
                        by_location, entries = _playlist_entries(child, tracks_in_pl, locations)
                        node.set("KeyType", "1" if by_location else "0")  # else by TrackID
                        node.set("Entries", str(len(entries)))
                        for attrs in entries:
                            ET.SubElement(node, "TRACK", attrs)

            build_xml_node(playlists_root_node, "ROOT")
            _write_atomically(ET.ElementTree(root), self._xml_path, self._keep_foreign_version)
            self._file_state = file_state(self._xml_path)
            self.loaded = True  # a library made by its first save: the file is ours from now on
            logger.info(f"Saved XML to {self._xml_path}")
            return None
        except Exception as e:
            logger.error(f"Failed to save XML: {e}", exc_info=True)
            return str(e) or type(e).__name__


class RekordboxDB:
    # Class-level defaults: tests build the facade with __new__, skipping __init__.
    # Bumped after every facade method that can change the track dict (see the
    # _invalidates_tracks loop below); keys the memoised filtered `tracks` view.
    _tracks_version: int = 0
    # (source dict, len at build, _tracks_version at build, filtered dict)
    _tracks_memo: tuple[dict[Any, Any], int, int, dict[Any, Any]] | None = None
    # (settings-file stat key, hide_streaming)
    _hide_streaming_cache: tuple[tuple[Any, ...], bool] | None = None
    # How often an import or "new library" put another library in place. Both write the same
    # file (rekordbox.xml), so mode and path alone do not tell the old library from the new.
    replaced_count: int = 0
    # How often a library was loaded or closed; see `library_mark`.
    _libraries_opened: int = 0
    # Loads running now; see `loading`. The lock is shared by all instances, held for a count.
    _loads_running: int = 0
    _loads_lock = threading.Lock()

    def __init__(self):
        # Discover Live DB path
        # 1. Try existing Rekordbox installation
        self.live_db_path = Path(os.path.expandvars(r"%APPDATA%\Pioneer\rekordbox\master.db"))
        if not self.live_db_path.exists():
            self.live_db_path = Path(os.path.expandvars(r"%APPDATA%\Pioneer\rekordbox6\master.db"))

        # 2. Fallback: standalone master.db inside our own app-data folder
        # (created on demand via OneLibrary.create — see ensure_standalone_master_db)
        if not self.live_db_path.exists():
            standalone_dir = Path(
                os.path.expandvars(r"%APPDATA%\LibraryManagementSystem\rekordbox")
            )
            self.live_db_path = standalone_dir / "master.db"

        self.mode = "live" if self.live_db_path.exists() else "xml"
        self.xml_db = RekordboxXMLDB()
        self.live_db = None
        self.loaded = False
        logger.info(f"Database initialized (Mode: {self.mode})")

    def ensure_standalone_master_db(self) -> bool:
        """Create an empty master.db at our private location if Rekordbox isn't installed.
        Uses rbox.OneLibrary.create — produces a CDJ-compatible Library One DB.
        """
        if self.live_db_path.exists():
            return True
        try:
            import rbox

            self.live_db_path.parent.mkdir(parents=True, exist_ok=True)
            mytag_dbid = "lms_local_master"
            rbox.OneLibrary.create(str(self.live_db_path), mytag_dbid)
            logger.info(f"Created standalone master.db at {self.live_db_path}")
            return True
        except Exception as e:
            logger.error(f"Failed to create standalone master.db: {e}")
            return False

    @staticmethod
    def _settings_stat_key(config: Path) -> tuple[Any, ...] | None:
        """Identity of the settings file on disk; None when it cannot be stat'ed.

        SettingsManager.save swaps in a fresh file via os.replace, so the inode
        changes on every save even inside one mtime tick.
        """
        try:
            st = config.stat()
        except FileNotFoundError:
            return (str(config), None)
        except OSError:
            return None
        return (str(config), st.st_mtime_ns, st.st_size, st.st_ino)

    def _get_hide_streaming_setting(self) -> bool:
        """``hide_streaming`` from settings.json, re-read only when the file changed."""
        try:
            from .services import SettingsManager

            key = self._settings_stat_key(Path(SettingsManager.CONFIG))
            cached = self._hide_streaming_cache
            if key is not None and cached is not None and cached[0] == key:
                return cached[1]
            hide = bool(SettingsManager.load().get("hide_streaming", False))
            if key is not None:
                self._hide_streaming_cache = (key, hide)
            return hide
        except (OSError, ValueError, KeyError, AttributeError) as e:
            logger.warning(
                "database: failed to read hide_streaming setting — defaulting to False (%s)",
                e,
            )
            return False

    @staticmethod
    def _strip_streaming(tracks_source: Any) -> Any:
        """Drop streaming-service tracks from a dict or list; anything else passes through."""

        def is_streaming(t):
            # Check both 'path' (standardized) and 'Location' (raw XML)
            p = t.get("path", t.get("Location", ""))
            if not p:
                return False
            return p.startswith(_STREAMING_PREFIXES)

        if isinstance(tracks_source, dict):
            return {tid: t for tid, t in tracks_source.items() if not is_streaming(t)}
        elif isinstance(tracks_source, list):
            return [t for t in tracks_source if not is_streaming(t)]
        return tracks_source

    def _filter_tracks(self, tracks_source):
        if not self._get_hide_streaming_setting():
            return tracks_source
        return self._strip_streaming(tracks_source)

    def _bump_tracks_version(self) -> None:
        self._tracks_version += 1
        self._tracks_memo = None

    @property
    def tracks(self):
        """Track dict of the active backend, minus streaming tracks when hidden.

        The filtered copy is memoised until the source dict is swapped, changes
        size, or a facade mutator bumps ``_tracks_version``. It is shared between
        callers: read it, never write into it.
        """
        source = self.active_db.tracks
        if not self._get_hide_streaming_setting():
            return source
        if not isinstance(source, dict):
            return self._strip_streaming(source)
        memo = self._tracks_memo
        version = self._tracks_version
        size = len(source)
        if memo is not None and memo[0] is source and memo[1] == size and memo[2] == version:
            return memo[3]
        filtered = self._strip_streaming(source)
        self._tracks_memo = (source, size, version, filtered)
        return filtered

    @property
    def playlists(self):
        return self.active_db.playlists

    @property
    def artists(self):
        return self.active_db.artists

    @property
    def genres(self):
        return self.active_db.genres

    @property
    def xml_path(self):
        return self.xml_db.xml_path

    @property
    def active_db(self):
        if self.mode == "live":
            if not self.live_db:
                self.live_db = LiveRekordboxDB(str(self.live_db_path))
            return self.live_db
        return self.xml_db

    def set_mode(self, mode: str) -> bool:
        if mode not in ["xml", "live"]:
            return False
        if mode == "live" and not self.live_db_path.exists():
            # auto-create our private standalone master.db so Live works without Rekordbox
            if not self.ensure_standalone_master_db():
                logger.error(
                    "Cannot switch to live mode: master.db unavailable and standalone creation failed"
                )
                return False
        self.mode = mode
        logger.info(f"Switched to mode: {self.mode}")
        return True

    @property
    def loading(self) -> bool:
        """A load is filling ``tracks``: the count is not final, even while ``loaded`` is True.

        ``loaded`` stays True during a reload, from the load before it.
        """
        return self._loads_running > 0

    def library_mark(self) -> tuple[str, int, int]:
        """Equal to an earlier mark only while the library open back then still is.

        For work that reads ids first and writes them later: another library can hold
        other tracks under the same ids. A load counts when it is done, so a mark taken
        while one runs is outdated too.
        """
        return self.mode, self.replaced_count, self._libraries_opened

    def load_library(self, path: str | None = None) -> bool:
        with self._loads_lock:
            self._loads_running += 1
        try:
            success = self._load_active(path)
            if success:
                self._libraries_opened += 1
            return success
        finally:
            with self._loads_lock:
                self._loads_running -= 1

    def _load_active(self, path: str | None) -> bool:
        if self.mode == "live":
            success = self.active_db.load()
            self.loaded = success
            return success
        else:
            if not path:
                path = "rekordbox.xml"
            success = self.xml_db.load_xml(path)
            self.loaded = self.xml_db.loaded  # a failed load leaves the open library open
            return success

    def unload_library(self) -> bool:
        # Save what is pending, then forget it: a debounced write after the reset
        # would overwrite the library file with an empty collection.
        if not self.xml_db.flush():
            logger.warning("unload_library: unsaved XML changes are lost")
        self.xml_db.tracks = {}
        self.xml_db._forget_label_album_counts()
        self.xml_db.playlists = []
        self.xml_db.playlists_tracks = defaultdict(list)
        self.xml_db._root_attrs = {}
        self.xml_db._other_sections = ()
        self.xml_db._root_node_attrs = {}
        self.xml_db._collection_attrs = {}
        self.xml_db._playlists_attrs = {}
        self.xml_db.loaded = False
        self.xml_db._discard_pending()
        if self.live_db:
            self.live_db.tracks = {}
            self.live_db.loaded = False
        self.loaded = False
        self._libraries_opened += 1
        return True

    def create_new_library(self, path: str | None = None, replace: bool = False) -> Path | None:
        """Start an empty XML library in ``path``; returns the dated copy of the file it replaced.

        Raises ``LibraryFileExists`` for a file with content unless ``replace``, and
        ``LibraryNotSaved`` / ``OSError`` when the copy or the new file cannot be written. The
        open library stays open in every one of these cases.
        """
        target = Path(path) if path else Path("rekordbox.xml")
        if not self.xml_db.flush():
            raise LibraryNotSaved("The open library could not be saved. Nothing was replaced.")
        state = file_state(target)
        kept = None
        if state is not None and state[1] > 0:
            if not replace:
                raise LibraryFileExists(target)
            kept = keep_dated_copy(target, "backup")
        target.parent.mkdir(parents=True, exist_ok=True)
        self.xml_db.start_empty(target, state)
        self.mode = "xml"
        self.loaded = True
        self.replaced_count += 1
        logger.info("Created new empty library at %s (old file kept as %s)", target, kept)
        return kept

    def refresh_metadata(self) -> None:
        if not self.active_db:
            return
        if hasattr(self.active_db, "_finalize_ui_metadata"):
            self.active_db._finalize_ui_metadata()
        elif hasattr(self.active_db, "_extract_metadata"):
            self.active_db._extract_metadata()

    # Delegate methods
    def get_all_tracks(self) -> list[dict[str, Any]]:
        return list(self.tracks.values())

    def get_all_artists(self) -> list[dict[str, Any]]:
        return self.active_db.artists

    def get_all_genres(self) -> list[dict[str, Any]]:
        return self.active_db.genres

    def get_all_labels(self) -> list[dict[str, Any]]:
        if hasattr(self.active_db, "get_all_labels"):
            return self.active_db.get_all_labels()
        return []

    def get_all_albums(self) -> list[dict[str, Any]]:
        if hasattr(self.active_db, "get_all_albums"):
            return self.active_db.get_all_albums()
        return []

    def get_playlist_tree(self) -> list[dict[str, Any]]:
        if hasattr(self.active_db, "get_playlist_tree"):
            return self.active_db.get_playlist_tree()
        return []

    def get_tracks_by_artist(self, aid: str) -> list[dict[str, Any]]:
        return self._filter_tracks(self.active_db.get_tracks_by_artist(aid))

    def get_tracks_by_label(self, aid: str) -> list[dict[str, Any]]:
        if hasattr(self.active_db, "get_tracks_by_label"):
            return self._filter_tracks(self.active_db.get_tracks_by_label(aid))
        return []

    def get_tracks_by_album(self, aid: str) -> list[dict[str, Any]]:
        if hasattr(self.active_db, "get_tracks_by_album"):
            return self._filter_tracks(self.active_db.get_tracks_by_album(aid))
        return []

    def get_playlist_tracks(self, pid: str) -> list[dict[str, Any]]:
        # A smart list made in the app holds criteria, no track rows; the backends'
        # own lookup listed it as empty. Rekordbox's lists carry XML, not a dict.
        node = next((p for p in self.playlists if str(p.get("ID")) == str(pid)), None)
        criteria = node.get("SmartList") if node and node.get("Type") == "4" else None
        if isinstance(criteria, dict) and criteria.get("conditions"):
            return self._filter_tracks(self.evaluate_smart_playlist(pid))
        return self._filter_tracks(self.active_db.get_playlist_tracks(pid))

    def read_playlist_tracks(self, pid: str) -> list[dict[str, Any]]:
        """The rows of ``get_playlist_tracks``; raises where that one answers ``[]``.

        ``PlaylistNotFound`` for an unknown id, any error of the read as it is.
        """
        node = next((p for p in self.playlists if str(p.get("ID")) == str(pid)), None)
        criteria = node.get("SmartList") if node and node.get("Type") == "4" else None
        if isinstance(criteria, dict) and criteria.get("conditions"):  # made in the app
            return self._filter_tracks(self.evaluate_smart_playlist(pid))
        return self._filter_tracks(self.active_db.read_playlist_tracks(pid))

    def get_track_details(self, tid: str) -> dict[str, Any] | None:
        return self.active_db.get_track_details(tid)

    def wait_for_beatgrids(self, timeout: float | None = None) -> bool:
        """True once the active library's beat grids are in memory; False on timeout.

        Live mode loads them on a background thread after ``load_library`` returns
        (``LiveRekordboxDB.wait_for_beatgrids``, default ``BEATGRID_WAIT_TIMEOUT_S``);
        XML mode parses them with the tracks. Never call this under ``db_lock()``: the
        wait would hold every writer.
        """
        wait = getattr(self.active_db, "wait_for_beatgrids", None)
        return True if wait is None else bool(wait(timeout))

    def import_refusal(self, path: str | Path) -> str | None:
        """Why the active library cannot take the file ``path``, None when it can."""
        refusal = getattr(self.active_db, "import_refusal", None)
        return refusal(path) if refusal else None

    def add_track(self, track_data: dict[str, Any]) -> str | None:
        if hasattr(self.active_db, "add_track"):
            return self.active_db.add_track(track_data)
        return None

    def refresh_file_size(self, tid: str, path: str | Path) -> None:
        """Live mode: FileSize of a row whose file the app just wrote tags into. The XML
        library stores no size."""
        refresh = getattr(self.active_db, "refresh_file_size", None)
        if refresh:
            refresh(tid, path)

    def attach_import_anlz(self, tid: str, analysis_result: dict[str, Any]) -> str | None:
        """Live mode: ANLZ into Rekordbox's share + ``AnalysisDataPath``. Else None.

        Not wrapped by ``_serialised``: the live method writes the ANLZ files outside
        ``db_lock`` and takes it only around its own ``master.db`` write.
        """
        live = self.live_db
        if self.mode == "live" and live is not None and hasattr(live, "attach_import_anlz"):
            return live.attach_import_anlz(tid, analysis_result)
        return None

    def delete_track(self, tid: str) -> bool:
        if hasattr(self.active_db, "delete_track"):
            return self.active_db.delete_track(tid)
        return False

    def rename_playlist(self, pid: str, name: str) -> bool:
        if hasattr(self.active_db, "rename_playlist"):
            return self.active_db.rename_playlist(pid, name)
        return False

    def move_playlist(
        self,
        pid: str,
        new_parent_id: str,
        target_id: str | None = None,
        position: str | None = None,
    ) -> bool:
        if hasattr(self.active_db, "move_playlist"):
            return self.active_db.move_playlist(pid, new_parent_id, target_id, position)
        return False

    def delete_playlist(self, pid: str) -> bool:
        if hasattr(self.active_db, "delete_playlist"):
            return self.active_db.delete_playlist(pid)
        return False

    def _backend_entry_place(self, pid: str, index: int, target: int = 0) -> tuple[int, int]:
        """Positions in ``get_playlist_tracks`` as the backend counts them.

        They differ while streaming tracks are hidden: the backend lists those too.
        """
        rows = self.active_db.get_playlist_tracks(pid)
        listed = {id(t) for t in self._filter_tracks(rows)}
        shown = [i for i, t in enumerate(rows) if id(t) in listed]
        return playlist_entry_place(shown, index, target)

    def reorder_playlist_track(
        self, pid: str, tid: str, new_index: int, from_index: int | None = None
    ) -> bool:
        """Move one entry: the first of the track, or the one listed at ``from_index``."""
        if hasattr(self.active_db, "reorder_playlist_track"):
            if from_index is None:
                return self.active_db.reorder_playlist_track(pid, tid, new_index)
            from_index, new_index = self._backend_entry_place(pid, from_index, new_index)
            return self.active_db.reorder_playlist_track(pid, tid, new_index, from_index=from_index)
        return False

    def create_folder(self, name: str, parent_id: str = "ROOT") -> dict[str, Any] | None:
        if hasattr(self.active_db, "create_folder"):
            return self.active_db.create_folder(name, parent_id)
        if hasattr(self.active_db, "create_playlist"):
            return self.active_db.create_playlist(name, parent_id, is_folder=True)
        return None

    def create_smart_playlist(
        self, name: str, criteria: dict[str, Any], parent_id: str = "ROOT"
    ) -> dict[str, Any] | None:
        if hasattr(self.active_db, "create_smart_playlist"):
            return self.active_db.create_smart_playlist(name, criteria, parent_id)
        # Fallback for LiveDB: register the criteria on a normal Type-1 playlist
        # and store SmartList JSON in our SC-side cache so evaluate still works.
        if hasattr(self.active_db, "create_playlist"):
            node = self.active_db.create_playlist(name, parent_id, is_folder=False)
            if not node:
                return None
            pid = node.get("ID") if isinstance(node, dict) else getattr(node, "id", None)
            if pid:
                node["Type"] = "4"
                node["SmartList"] = criteria or {}
                if not hasattr(self, "_smart_overlay"):
                    self._smart_overlay = {}
                self._smart_overlay[str(pid)] = criteria or {}
            return node
        return None

    def update_smart_playlist(self, pid: str, criteria: dict[str, Any]) -> bool:
        if hasattr(self.active_db, "update_smart_playlist"):
            return self.active_db.update_smart_playlist(pid, criteria)
        node = next((p for p in self.playlists if str(p.get("ID")) == str(pid)), None)
        if node is None or node.get("smart_list"):
            # A Rekordbox intelligent list keeps its rules in master.db, which this
            # path never writes: an edit would hold for this session only.
            return False
        if not hasattr(self, "_smart_overlay"):
            self._smart_overlay = {}
        self._smart_overlay[str(pid)] = criteria
        node["Type"] = "4"
        node["SmartList"] = criteria  # the tree hands this to the editor
        return True

    def evaluate_smart_playlist(self, pid: str) -> list[dict[str, Any]]:
        if hasattr(self.active_db, "evaluate_smart_playlist"):
            return self.active_db.evaluate_smart_playlist(pid)
        # Fallback evaluator using our smart engine + DB-wrapper tracks
        from .smart_playlist_engine import evaluate as _eval

        criteria = (getattr(self, "_smart_overlay", {}) or {}).get(str(pid)) or {}
        if not criteria:
            return []
        return _eval(criteria, list(self.tracks.values()))

    def get_tracks_missing_artwork(self) -> list[dict[str, Any]]:
        """Returns a list of tracks where Artwork is empty or None."""
        missing: list[dict[str, Any]] = []
        for t in self.tracks.values():
            if not t.get("Artwork"):
                missing.append(t)
        return missing

    def create_playlist(
        self,
        name: str,
        parent_id: str = "ROOT",
        is_folder: bool = False,
        tracks: list[str] | None = None,
    ) -> dict[str, Any] | None:
        if hasattr(self.active_db, "create_playlist"):
            pl = self.active_db.create_playlist(name, parent_id, is_folder)
            if pl and tracks:
                pid = pl.get("ID") if isinstance(pl, dict) else getattr(pl, "id", None)
                if pid:
                    for tid in tracks:
                        self.add_track_to_playlist(str(pid), str(tid))
            return pl
        return None

    def add_track_to_playlist(self, pid: str, tid: str) -> bool:
        if hasattr(self.active_db, "add_track_to_playlist"):
            return self.active_db.add_track_to_playlist(pid, tid)
        return False

    def remove_track_from_playlist(self, pid: str, tid: str, index: int | None = None) -> bool:
        """Remove one entry: the first of the track, or the one listed at ``index``."""
        if hasattr(self.active_db, "remove_track_from_playlist"):
            if index is None:
                return self.active_db.remove_track_from_playlist(pid, tid)
            place, _ = self._backend_entry_place(pid, index)
            return self.active_db.remove_track_from_playlist(pid, tid, index=place)
        return False

    def get_playlist_children(self, parent_id: str = "ROOT") -> list[dict[str, Any]]:
        """Direct children of a playlist folder, read from the backend not the cache."""
        if hasattr(self.active_db, "get_playlist_children"):
            return self.active_db.get_playlist_children(parent_id)
        return [p for p in self.playlists if str(p.get("ParentID")) == str(parent_id)]

    def get_playlist_by_id(self, pid: str) -> dict[str, Any] | None:
        """One playlist/folder node by id, or None when it no longer exists.

        Read, not a write — deliberately outside `_db_write_lock` so verifying a
        stored id doesn't serialise against every other writer.
        """
        if hasattr(self.active_db, "get_playlist_by_id"):
            return self.active_db.get_playlist_by_id(pid)
        return next((p for p in self.playlists if str(p.get("ID")) == str(pid)), None)

    def get_playlist_track_ids(self, pid: str) -> list[str]:
        """Track ids currently in a playlist, read from the backend not the cache."""
        if hasattr(self.active_db, "get_playlist_track_ids"):
            return self.active_db.get_playlist_track_ids(pid)
        ids: list[str] = []
        for t in self.get_playlist_tracks(pid) or []:
            tid = t.get("ID") or t.get("id") or t.get("TrackID")
            if tid:
                ids.append(str(tid))
        return ids

    def playlist_xml_path(self) -> str | None:
        """Rekordbox's masterPlaylists6.xml path, or None when the backend has none.

        None is a hard stop for anything that creates playlists: rbox skips the XML
        update without it and Rekordbox drops those playlists on the next restart.
        """
        if hasattr(self.active_db, "playlist_xml_path"):
            return self.active_db.playlist_xml_path()
        return None

    def get_playlist_by_path(self, path: list[str]) -> dict[str, Any] | None:
        """Resolve a folder/playlist path like ["Artists", "Boys Noize"].

        Returns the FIRST match. `djmdPlaylist` enforces no uniqueness on
        (Name, ParentID), so same-named siblings are legal and cannot be told
        apart here — hold the returned ID if you need a stable handle.
        """
        if hasattr(self.active_db, "get_playlist_by_path"):
            return self.active_db.get_playlist_by_path(path)
        parent = "ROOT"
        node = None
        for name in path:
            node = next(
                (
                    p
                    for p in self.playlists
                    if p.get("Name") == name and str(p.get("ParentID")) == str(parent)
                ),
                None,
            )
            if node is None:
                return None
            parent = node["ID"]
        return node

    def get_unanalyzed_track_ids(self) -> list[str]:
        """Track IDs with no analysis yet. Live mode only — the XML backend
        has no analysis-state column, so it reports nothing to analyse."""
        if self.mode == "live" and self.live_db is not None:
            return self.live_db.get_unanalyzed_track_ids()
        return []

    def get_analysis_writer(self) -> Any | None:
        """``AnalysisDBWriter`` bound to the loaded live library, else None.

        None outside live mode, and in live mode until the live library has
        loaded. ``live_db`` existing proves nothing: any ``active_db`` read creates
        it empty, and a writer over an empty ``tracks`` dict answers "not found"
        for every id. Not wrapped by ``_serialised``: it hands out the writer and
        writes nothing itself; the writer takes ``db_lock`` around its own
        ``master.db`` write.
        """
        live = self.live_db
        if self.mode == "live" and live is not None and getattr(live, "loaded", False):
            return live.get_analysis_writer()
        return None

    def save(self) -> bool:
        if hasattr(self.active_db, "save_xml"):
            return self.active_db.save_xml()
        return True  # Live DB is auto-saved or handled via updates

    def writable_track_fields(self) -> frozenset[str]:
        """Field keys ``update_tracks_metadata`` accepts for the active backend."""
        return writable_fields(self.mode)

    def update_tracks_metadata(self, track_ids: list[str], updates: dict[str, Any]) -> bool:
        """Apply ``updates`` to every track. True only once the backend holds them.

        Raises before touching any track: ``TrackFieldError`` (a ``ValueError``) when a
        key is outside ``writable_track_fields()`` or a value has the wrong type or range
        (``app.track_fields``), ``UnknownTrackIds`` (a ``LookupError``) naming every id
        the library lacks. Live mode: a write that fails partway restores the rows
        already written and raises ``TrackWriteFailed``. XML mode: False when the
        library file cannot be saved; memory is then rolled back to what the file
        still holds.
        """
        updates = normalise_track_updates(updates, self.mode)
        if self.mode == "live":
            return self.active_db.update_tracks_metadata(track_ids, updates)
        tracks = self.xml_db.tracks
        unknown = [tid for tid in dict.fromkeys(track_ids) if tid not in tracks]
        if unknown:
            logger.warning("update_tracks_metadata: unknown XML track id(s) %s", unknown[:5])
            raise UnknownTrackIds(unknown)
        before = {tid: {k: tracks[tid].get(k, _MISSING) for k in updates} for tid in track_ids}
        for tid in track_ids:
            tracks[tid].update(updates)
        if self.xml_db.save_xml():
            return True
        for tid, old in before.items():  # the file still holds the old values
            for key, value in old.items():
                if value is _MISSING:
                    tracks[tid].pop(key, None)
                else:
                    tracks[tid][key] = value
        return False

    def update_track_comment(self, tid: str, comment: str) -> bool:
        return self.update_tracks_metadata([tid], {"Comment": comment})

    def update_track_path(self, tid: str, new_path: str) -> bool:
        """Update the on-disk file path of a track after a rename operation.

        XML mode: rewrites both the in-memory track dict's ``path`` key and
        re-encodes ``Location`` on the next ``save_xml()`` (Location is
        derived from path, not stored separately in memory). The XML file
        is persisted before returning.

        Live mode: ``LiveRekordboxDB.update_track_path`` writes the row's
        FolderPath (full path) + FileNameL, the way the format swap relinks a
        row. It used to update the cache only and return False, which the
        rename ignored: the master.db row kept the old, now missing file.
        """
        tid = str(tid)
        if self.mode == "xml":
            if tid not in self.xml_db.tracks:
                logger.warning("update_track_path: track %s not in XML DB", tid)
                return False
            self.xml_db.tracks[tid]["path"] = new_path
            self.xml_db.save_xml()
            logger.info("update_track_path: XML track %s -> %s", tid, new_path)
            return True
        if self.live_db is None:
            return False
        return self.live_db.update_track_path(tid, new_path)

    # --- Artist-entity passthroughs (Artist-Hub merge) -------------------
    #
    # The merge repoints tracks with `update_content(item)`, NOT with
    # `update_content_artist(id, name)`: the latter leaves the content row's
    # `rb_local_usn` stale (measured 330569 before AND after — see
    # docs/research/implement/inprogress_library-artist-hub.md, wave 5), and
    # Rekordbox uses that counter for change tracking and cloud sync.
    #
    # These sit on the facade so `app/artist_store/merge.py` never reaches
    # through `active_db` and every write stays inside `_db_write_lock`.
    # They are the raw rbox row objects, not UI dicts — the merge mutates
    # exactly one attribute on a row it re-read inside the lock.

    def _rbox_handle(self) -> Any | None:
        """rbox ``MasterDb`` of the live backend, or None (XML mode / not loaded)."""
        backend = self.active_db
        if backend is None:
            return None
        try:
            return getattr(backend, "db", None)
        except Exception as e:  # rbox is a compiled ext — raised type is not contractual
            logger.warning("database: rbox handle unavailable (%s)", e)
            return None

    def get_content_by_id(self, tid: str) -> Any | None:
        """Raw ``DjmdContent`` row, or None in XML mode / when rbox cannot serve it."""
        handle = self._rbox_handle()
        getter = getattr(handle, "get_content_by_id", None)
        if getter is None:
            return None
        return getter(str(tid))

    def update_content(self, item: Any) -> bool:
        """Write a whole ``DjmdContent`` row back. Bumps ``rb_local_usn`` + ``updated_at``.

        Full-row write: only pass a row re-read inside the same lock, or a stale
        snapshot silently clobbers BPM / key / comment / colour / rating.
        """
        handle = self._rbox_handle()
        writer = getattr(handle, "update_content", None)
        if writer is None:
            return False
        writer(item)
        return True

    def get_artist_by_name(self, name: str) -> Any | None:
        """``DjmdArtist`` row for an EXACT (case-sensitive) name, or None."""
        handle = self._rbox_handle()
        getter = getattr(handle, "get_artist_by_name", None)
        if getter is None:
            return None
        return getter(str(name))

    def get_artist_by_id(self, artist_id: str) -> Any | None:
        """``DjmdArtist`` row for ``artist_id``, or None (XML mode / no such row)."""
        handle = self._rbox_handle()
        getter = getattr(handle, "get_artist_by_id", None)
        if getter is None:
            return None
        return getter(str(artist_id))

    def create_artist(self, name: str) -> Any | None:
        """Insert a ``DjmdArtist`` row and return it (rbox mints the id + USN)."""
        handle = self._rbox_handle()
        creator = getattr(handle, "create_artist", None)
        if creator is None:
            return None
        return creator(str(name))

    def delete_artist(self, artist_id: str) -> bool:
        """Hard-delete a ``DjmdArtist`` row. No tombstone.

        Collateral, measured: it also NULLs ``ArtistID``, ``RemixerID``,
        ``OrgArtistID``, ``ComposerID`` and ``Lyricist`` on every referencing
        content row and leaves those rows' ``rb_local_usn`` stale. Callers must
        prove the row is unreferenced first.
        """
        handle = self._rbox_handle()
        deleter = getattr(handle, "delete_artist", None)
        if deleter is None:
            return False
        deleter(str(artist_id))
        return True

    # --- Cue + beatgrid persistence -------------------------------------
    #
    # POST /api/track/cues/save, POST /api/track/grid/save and their GET
    # counterparts called these four methods, but none of them existed on
    # the facade and there is no __getattr__ — every call raised
    # AttributeError, so the waveform editor's save button returned HTTP
    # 500 for as long as it has been wired up.
    #
    # STOPGAP: a JSON sidecar next to the logs, NOT master.db and NOT the
    # ANLZ files. Cues saved here are visible to this app only — they do
    # not reach Rekordbox or a CDJ. Ported from the unmerged
    # claude/gallant-lumiere-cff8ae branch; proper rbox + PQTZ/PCOB wiring
    # is still outstanding (see docs/research inprogress_waveform-editor-
    # extensions).

    def _cue_sidecar_path(self) -> Path:
        from .config import LOG_DIR

        return Path(LOG_DIR) / "cue_overrides.json"

    def _beatgrid_sidecar_path(self) -> Path:
        from .config import LOG_DIR

        return Path(LOG_DIR) / "beatgrid_overrides.json"

    def _sidecar_write(self, sidecar: Path, tid: str, payload: Any, what: str) -> bool:
        """tmp-file + rename so a crash mid-write can't truncate the sidecar."""
        try:
            data: dict[str, Any] = {}
            if sidecar.exists():
                try:
                    data = json.loads(sidecar.read_text(encoding="utf-8"))
                except (json.JSONDecodeError, OSError) as e:
                    logger.warning("%s: sidecar unreadable, starting fresh: %s", what, e)
                    data = {}
            data[str(tid)] = payload

            sidecar.parent.mkdir(parents=True, exist_ok=True)
            tmp = sidecar.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(sidecar)
            logger.info("%s: track=%s persisted %d entries", what, tid, len(payload))
            return True
        except OSError as e:
            logger.error("%s: write failed for track %s: %s", what, tid, e)
            return False

    def _sidecar_read(self, sidecar: Path, tid: str, what: str) -> Any | None:
        if not sidecar.exists():
            return None
        try:
            data = json.loads(sidecar.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as e:
            logger.warning("%s: sidecar unreadable: %s", what, e)
            return None
        return data.get(str(tid))

    def save_track_cues(self, tid: str, cues: list[dict[str, Any]]) -> bool:
        return self._sidecar_write(self._cue_sidecar_path(), tid, cues, "save_track_cues")

    def get_track_cues(self, tid: str) -> list[dict[str, Any]]:
        """Sidecar override first, then whatever the active DB loaded."""
        override = self._sidecar_read(self._cue_sidecar_path(), tid, "get_track_cues")
        if override is not None:
            return override
        track = self.get_track_details(tid)
        if track and "Cues" in track:
            return track["Cues"]
        return []

    def save_track_beatgrid(self, tid: str, beat_grid: list[dict[str, Any]]) -> bool:
        return self._sidecar_write(
            self._beatgrid_sidecar_path(), tid, beat_grid, "save_track_beatgrid"
        )

    def get_track_beatgrid(self, tid: str) -> list[dict[str, Any]]:
        override = self._sidecar_read(self._beatgrid_sidecar_path(), tid, "get_track_beatgrid")
        if override is not None:
            return override
        track = self.get_track_details(tid)
        if track and track.get("beatGrid"):
            return track["beatGrid"]
        return []


# Facade methods that can add, drop, swap or re-path tracks. Wrapped inside the lock
# below, so the memo bump lands before the lock is released.
for _name in (
    "set_mode",
    "load_library",
    "unload_library",
    "create_new_library",
    "add_track",
    "delete_track",
    "update_tracks_metadata",
    "update_track_path",
):
    setattr(RekordboxDB, _name, _invalidates_tracks(getattr(RekordboxDB, _name)))

# Lock every mutating method, so concurrent route handlers can't race against each other.
# The live library too: routes, imports and merges also call it directly, past the facade.
# Reads (tracks property, get_track_details, get_playlist_tracks, etc.) are NOT wrapped —
# they snapshot the underlying dicts on access.
for _cls in (RekordboxXMLDB, LiveRekordboxDB, RekordboxDB):
    serialise_mutators(_cls)
del _name, _cls


db = RekordboxDB()
