"""Defect report over an ``XmlIndex``: what is wrong, and what the fix would write.

Every finding is an ``Item`` of one kind. ``after is None`` means it can only be reported.
Nothing here writes; ``writer.build_plan`` turns the kinds the user picked into edits.
"""

from __future__ import annotations

import os
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

from . import files
from .source import Cancelled, Node, Repairs, Track, XmlIndex

ILLEGAL_CHAR = "illegal_char"
DUPLICATE_ID = "duplicate_id"
BAD_ID = "bad_id"
TWIN_FILE = "twin_file"
TWIN_AUDIO = "twin_audio"
MISSING_FILE = "missing_file"
BAD_PATH = "bad_path"
BAD_NUMBER = "bad_number"
BLANK_TITLE = "blank_title"
PADDED_TEXT = "padded_text"
DEAD_ENTRY = "dead_entry"
REPEATED_ENTRY = "repeated_entry"
EMPTY_PLAYLIST = "empty_playlist"
WRONG_COUNT = "wrong_count"
NO_ARTIST = "no_artist"
OFFLINE_FILE = "offline_file"

#: Report order. ``illegal_char`` is always fixed (the file is unreadable otherwise).
KINDS: tuple[str, ...] = (
    ILLEGAL_CHAR,
    DUPLICATE_ID,
    BAD_ID,
    TWIN_FILE,
    TWIN_AUDIO,
    MISSING_FILE,
    BAD_PATH,
    BAD_NUMBER,
    BLANK_TITLE,
    PADDED_TEXT,
    DEAD_ENTRY,
    REPEATED_ENTRY,
    EMPTY_PLAYLIST,
    WRONG_COUNT,
    NO_ARTIST,
    OFFLINE_FILE,
)
INFO_KINDS = frozenset({NO_ARTIST, OFFLINE_FILE})
#: Not preselected: another file or an entry somebody may want goes away.
OPTIONAL_KINDS = frozenset({TWIN_AUDIO, REPEATED_ENTRY, EMPTY_PLAYLIST})
SELECTABLE_KINDS = frozenset(KINDS) - INFO_KINDS - {ILLEGAL_CHAR}

#: ``Comments`` is left out on purpose: a leading blank there is part of `` /* tag */``.
TEXT_FIELDS = (
    "Name",
    "Artist",
    "Composer",
    "Album",
    "Grouping",
    "Genre",
    "Remixer",
    "Tonality",
    "Label",
    "Mix",
)
_INT_FIELDS = (
    "Size",
    "DiscNumber",
    "TrackNumber",
    "Year",
    "BitRate",
    "SampleRate",
    "PlayCount",
    "Rating",
)
_FLOAT_FIELDS = ("TotalTime", "AverageBpm")
#: What an entry that stays takes from a removed twin when its own value is empty.
FILL_FIELDS = (
    *TEXT_FIELDS,
    "Comments",
    "Year",
    "DiscNumber",
    "TrackNumber",
    "AverageBpm",
    "Rating",
    "PlayCount",
    "Colour",
    "ColorID",
    "DateAdded",
)

_EDGE = " \t\r\n\x0b\x0c\x85\xa0\u1680\u2028\u2029\u202f\u205f\u3000\ufeff\u200b\u2060" + "".join(
    chr(c) for c in range(0x2000, 0x200B)
)
_GAP = re.compile(r"\s{2,}|[\t\r\n\x0b\x0c\x85\u2028\u2029]")
_DIGITS = re.compile(r"-?\d+")
_MIN_SEC = re.compile(r"(\d+):([0-5]\d)")
#: A value "0" / "0.00" in these means "not set".
_ZERO_IS_EMPTY = frozenset(
    {"Year", "DiscNumber", "TrackNumber", "AverageBpm", "Rating", "PlayCount"}
)


@dataclass(slots=True)
class Item:
    """One finding. ``track`` / ``node`` / ``entry`` / ``child`` index the ``XmlIndex``."""

    label: str
    where: str
    before: str
    after: str | None
    note: str = ""
    track: int = -1
    node: int = -1
    entry: int = -1
    child: int = -1
    attr: str = ""
    #: Twins only: every member (track index) and the one that stays by default.
    members: list[int] = field(default_factory=list)
    keep: int = -1


@dataclass(slots=True)
class Report:
    index: XmlIndex
    repairs: Repairs
    files: list[files.FileRef]
    items: dict[str, list[Item]]
    #: Playlist entries per track.
    usage: list[int]
    by_id: dict[str, int]
    by_location: dict[str, int]
    by_path: dict[str, int]
    preselected: frozenset[str] = frozenset()
    #: Files compared by sound, and why not (None = fine or nothing to compare).
    audio_files: int = 0
    audio_note: str | None = None

    def track_of(self, node: Node, key: str) -> int | None:
        """Track a playlist entry names. A TrackID used twice means its first track."""
        if not node.keyed_by_location:
            return self.by_id.get(key)
        hit = self.by_location.get(key)
        if hit is not None or not key:
            return hit
        return self.by_path.get(files.path_key(files.local_path(key)))

    def count(self, kind: str) -> int:
        return self.repairs.total if kind == ILLEGAL_CHAR else len(self.items[kind])

    def fixable(self, kind: str) -> int:
        if kind == ILLEGAL_CHAR:
            return self.repairs.total
        return sum(1 for i in self.items[kind] if i.after is not None)


# ── values ────────────────────────────────────────────────────────────────────


def tidy(text: str) -> str:
    """Without blanks around it and without double blanks; single odd blanks inside stay."""
    return _GAP.sub(" ", text.strip(_EDGE))


def clean_number(name: str, raw: str) -> str | None:
    """Corrected value of a number field, None when ``raw`` is fine (empty counts as fine)."""
    if not raw:
        return None
    text = raw.strip().replace(",", ".")
    if name in _FLOAT_FIELDS:
        if re.fullmatch(r"-?\d+(\.\d+)?", raw):
            return None
        m = _MIN_SEC.fullmatch(text)
        if m and name == "TotalTime":
            return str(int(m.group(1)) * 60 + int(m.group(2)))
        num = re.match(r"-?\d+(\.\d+)?", text)
        return num.group() if num else "0"
    digits = _DIGITS.match(text)
    value = digits.group() if digits else "0"  # "320.0", "320 kbps", "2023-05-01", "3/12"
    if name == "Rating":
        stars = int(value)
        # Rekordbox counts 0, 51 ... 255; no value of its own lies in 1-5.
        value = str(stars * 51) if 1 <= stars <= 5 else str(min(max(stars, 0), 255))
    return None if value == raw else value


def is_empty(name: str, value: str) -> bool:
    if not value.strip(_EDGE):
        return True
    return name in _ZERO_IS_EMPTY and re.fullmatch(r"0+(\.0+)?", value.strip()) is not None


def title_from_path(path: str, artist: str) -> str:
    """Title for a track without one: the file name, minus a leading "Artist - "."""
    stem = tidy(re.split(r"[\\/]", path)[-1].rpartition(".")[0])
    prefix = f"{tidy(artist)} - "
    if len(prefix) > 3 and stem.casefold().startswith(prefix.casefold()):
        stem = stem[len(prefix) :].strip(_EDGE)
    return stem


def cleaned_attrs(track: Track, file: files.FileRef) -> dict[str, str]:
    """``track.attrs`` with text, numbers and path corrected (title and ID untouched)."""
    out = dict(track.attrs)
    for name in TEXT_FIELDS:
        if name in out:
            out[name] = tidy(out[name])
    for name in (*_INT_FIELDS, *_FLOAT_FIELDS):
        better = clean_number(name, out.get(name, ""))
        if better is not None:
            out[name] = better
    if file.fixed_location:
        out["Location"] = file.fixed_location
    return out


# ── labels ────────────────────────────────────────────────────────────────────


def track_label(track: Track, file: files.FileRef) -> str:
    title = tidy(track.attrs.get("Name", ""))
    artist = tidy(track.attrs.get("Artist", ""))
    if title:
        return f"{artist} - {title}" if artist else title
    name = re.split(r"[\\/]", file.path)[-1]
    return name or f"TrackID {track.attrs.get('TrackID', '?')}"


def node_path(nodes: list[Node], node: Node) -> str:
    """``Folder / Playlist`` without the ROOT node."""
    names: list[str] = []
    current: Node | None = node
    while current is not None:
        if current.parent >= 0 or current.attrs.get("Name") != "ROOT":
            names.append(current.attrs.get("Name", "") or "(no name)")
        current = nodes[current.parent] if current.parent >= 0 else None
    return " / ".join(reversed(names)) or "ROOT"


# ── checks ────────────────────────────────────────────────────────────────────


def _free_ids(used: set[str]) -> Iterator[str]:
    """Lowest unused numbers (same rule as ``xml_generator._assign_track_ids``)."""
    n = 1
    while True:
        if str(n) not in used:
            used.add(str(n))
            yield str(n)
        n += 1


def _keep_rank(report: Report, i: int) -> tuple[Any, ...]:
    """Which twin stays: cue points, playlists, filled fields, plays, grid, then file order."""
    t = report.index.tracks[i]
    filled = sum(1 for n in FILL_FIELDS if not is_empty(n, t.attrs.get(n, "")))
    plays = t.attrs.get("PlayCount", "")
    return (
        len(t.cues),
        report.usage[i],
        filled,
        int(plays) if plays.isascii() and plays.isdigit() else 0,
        t.tempos > 0,
        -i,
    )


def best_member(report: Report, members: list[int]) -> int:
    return max(members, key=lambda i: _keep_rank(report, i))


def twin_item(report: Report, members: list[int], where: str, note: str = "") -> Item:
    keep = best_member(report, members)
    track = report.index.tracks[keep]
    return Item(
        label=track_label(track, report.files[keep]),
        where=where,
        before=f"{len(members)} entries",
        after="1 entry",
        note=note,
        track=keep,
        members=members,
        keep=keep,
    )


def _ids(report: Report) -> None:
    tracks = report.index.tracks
    used = {t.attrs.get("TrackID", "") for t in tracks}
    seen: dict[str, int] = {}
    fresh = _free_ids(used)
    entries: Counter[str] = Counter(
        e.key for n in report.index.nodes if not n.keyed_by_location for e in n.entries
    )
    for t in tracks:
        tid = t.attrs.get("TrackID", "")
        label = track_label(t, report.files[t.index])
        if not (tid.isascii() and tid.isdigit()):
            lost = entries[tid] if tid else 0
            report.items[BAD_ID].append(
                Item(
                    label=label,
                    where="TrackID",
                    before=tid or "(none)",
                    after=next(fresh),
                    note=f"{lost} playlist entries follow" if lost else "",
                    track=t.index,
                    attr="TrackID",
                )
            )
        elif tid in seen:
            first = tracks[seen[tid]]
            note = f'ID {tid} stays with "{track_label(first, report.files[first.index])}"'
            if entries[tid]:
                note += f" and its {entries[tid]} playlist entries"
            report.items[DUPLICATE_ID].append(
                Item(
                    label=label,
                    where="TrackID",
                    before=tid,
                    after=next(fresh),
                    note=note,
                    track=t.index,
                    attr="TrackID",
                )
            )
        seen.setdefault(tid, t.index)


def _track_fields(report: Report) -> None:
    items = report.items
    for t in report.index.tracks:
        file = report.files[t.index]
        label = track_label(t, file)
        clean = cleaned_attrs(t, file)
        for name in TEXT_FIELDS:
            raw = t.attrs.get(name, "")
            # An all-blank title is its own kind; other all-blank fields just become empty.
            if raw != clean.get(name, "") and not (name == "Name" and not clean[name]):
                items[PADDED_TEXT].append(
                    Item(label, name, raw, clean[name], track=t.index, attr=name)
                )
        for name in (*_INT_FIELDS, *_FLOAT_FIELDS):
            raw = t.attrs.get(name, "")
            if raw != clean.get(name, ""):
                note = "stars, Rekordbox counts 51-255" if name == "Rating" else ""
                items[BAD_NUMBER].append(
                    Item(label, name, raw, clean[name], note, track=t.index, attr=name)
                )
        for child, (_start, _raw_end, what) in enumerate(t.bad_children):
            items[BAD_NUMBER].append(
                Item(
                    label,
                    what.split(" ")[0] + " " + what.split(" ")[1],
                    what,
                    "removed",
                    track=t.index,
                    child=child,
                )
            )
        if file.fixed_location:
            items[BAD_PATH].append(
                Item(
                    label,
                    "Location",
                    t.attrs.get("Location", ""),
                    file.fixed_location,
                    track=t.index,
                    attr="Location",
                )
            )
        if not clean.get("Name"):
            streaming = file.state == files.STREAM
            title = "" if streaming else title_from_path(file.path, clean.get("Artist", ""))
            items[BLANK_TITLE].append(
                Item(
                    label,
                    "Name",
                    t.attrs.get("Name", ""),
                    title or None,
                    ""
                    if title
                    else "streaming track: no file name to take a title from"
                    if streaming
                    else "no file name to take a title from",
                    track=t.index,
                    attr="Name",
                )
            )
        if not clean.get("Artist") and file.state != files.STREAM:
            items[NO_ARTIST].append(Item(label, "Artist", "", None, track=t.index))


def _files(report: Report) -> None:
    tracks = report.index.tracks
    by_identity: dict[object, list[int]] = defaultdict(list)
    offline: Counter[str] = Counter()
    for t, f in zip(tracks, report.files, strict=True):
        if f.state in (files.MISSING, files.NO_PATH):
            entries = report.usage[t.index]
            note = (
                f"in {entries} playlist {'entry' if entries == 1 else 'entries'}" if entries else ""
            )
            report.items[MISSING_FILE].append(
                Item(
                    track_label(t, f),
                    "File" if f.path else "Location",
                    f.path or "(no file path)",
                    "removed",
                    note,
                    track=t.index,
                )
            )
        elif f.state == files.OFFLINE:
            offline[f.volume] += 1
        if f.identity is not None:
            by_identity[f.identity].append(t.index)
    for members in by_identity.values():
        if len(members) > 1:
            f = report.files[members[0]]
            report.items[TWIN_FILE].append(twin_item(report, members, f.path))
    for volume, n in offline.most_common():
        report.items[OFFLINE_FILE].append(
            Item(
                volume,
                "Drive",
                f"{n} {'track' if n == 1 else 'tracks'}",
                None,
                "not checked: not connected, or not on this computer; the tracks stay",
            )
        )


def _playlists(report: Report) -> None:
    nodes, tracks = report.index.nodes, report.index.tracks
    items = report.items
    for node in nodes:
        where = node_path(nodes, node)
        name = node.attrs.get("Name", "")
        if tidy(name) != name and tidy(name):
            items[PADDED_TEXT].append(
                Item(where, "Playlist name", name, tidy(name), node=node.index, attr="Name")
            )
        seen: dict[int, int] = {}
        for pos, entry in enumerate(node.entries):
            i = report.track_of(node, entry.key)
            if i is None:
                items[DEAD_ENTRY].append(
                    Item(
                        where,
                        f"Position {pos + 1}",
                        entry.key or "(no key)",
                        "removed",
                        "no such track in the file",
                        node=node.index,
                        entry=pos,
                    )
                )
                continue
            if i in seen:
                near = " right behind each other" if pos - seen[i] == 1 else ""
                items[REPEATED_ENTRY].append(
                    Item(
                        track_label(tracks[i], report.files[i]),
                        where,
                        f"positions {seen[i] + 1} and {pos + 1}{near}",
                        "later one removed",
                        track=i,
                        node=node.index,
                        entry=pos,
                    )
                )
            seen[i] = pos
        if node.attrs.get("Type") == "1" and not node.entries:
            items[EMPTY_PLAYLIST].append(
                Item(where, "Playlist", "0 entries", "removed", node=node.index)
            )
        attr, actual = count_of(node)
        if node.attrs.get(attr) != str(actual):
            items[WRONG_COUNT].append(
                Item(
                    where,
                    attr,
                    node.attrs.get(attr, "(none)"),
                    str(actual),
                    node=node.index,
                    attr=attr,
                )
            )
    for n, coll in enumerate(report.index.collections):
        if coll.entries != str(coll.tracks):
            items[WRONG_COUNT].append(
                Item(
                    "Collection",
                    "Entries",
                    coll.entries or "(none)",
                    str(coll.tracks),
                    attr="Entries",
                    entry=n,
                )
            )


def count_of(node: Node) -> tuple[str, int]:
    """Count attribute of a node and the number it should hold."""
    if node.is_folder:
        return "Count", len(node.children)
    return "Entries", len(node.entries)


StageFn = Callable[[str, int, int], None]


def analyse(
    index: XmlIndex,
    repairs: Repairs,
    disk: files.Disk,
    stage: StageFn = lambda _name, _done, _total: None,
    cancelled: Callable[[], bool] = lambda: False,
) -> Report:
    """Every defect except ``twin_audio`` (``audio_twins.find`` adds those)."""
    tracks = index.tracks
    refs: list[files.FileRef] = []
    for n, t in enumerate(tracks):
        if n % 200 == 0:
            if cancelled():
                raise Cancelled
            stage("files", n, len(tracks))
        refs.append(files.look_up(t.attrs.get("Location", ""), disk))
    stage("files", len(tracks), len(tracks))

    by_id: dict[str, int] = {}
    by_location: dict[str, int] = {}
    by_path: dict[str, int] = {}
    for t, f in zip(tracks, refs, strict=True):
        tid, location = t.attrs.get("TrackID", ""), t.attrs.get("Location", "")
        if tid:
            by_id.setdefault(tid, t.index)
        if location:
            by_location.setdefault(location, t.index)
        if f.path:
            by_path.setdefault(files.path_key(f.path), t.index)
    report = Report(
        index=index,
        repairs=repairs,
        files=refs,
        items={k: [] for k in KINDS if k != ILLEGAL_CHAR},
        usage=[0] * len(tracks),
        by_id=by_id,
        by_location=by_location,
        by_path=by_path,
    )
    for node in index.nodes:
        for entry in node.entries:
            i = report.track_of(node, entry.key)
            if i is not None:
                report.usage[i] += 1

    _ids(report)
    _files(report)
    _track_fields(report)
    _playlists(report)

    pre = set(SELECTABLE_KINDS) - OPTIONAL_KINDS
    checked = sum(1 for f in refs if f.state in (files.OK, files.MISSING))
    gone = sum(1 for f in refs if f.state == files.MISSING)
    if gone * 2 > checked:
        pre.discard(MISSING_FILE)  # most files gone: a moved folder or another computer
    report.preselected = frozenset(pre)
    return report


def file_detail(track: Track, file: files.FileRef) -> str:
    """``MP3 320 kbps, 3:45`` for a twin's row."""
    parts = [os.path.splitext(file.path)[1].lstrip(".").upper()]
    rate = track.attrs.get("BitRate", "")
    if rate.isdigit() and rate != "0":
        parts[0] = f"{parts[0]} {rate} kbps".strip()
    seconds = clean_number("TotalTime", track.attrs.get("TotalTime", ""))
    raw = seconds if seconds is not None else track.attrs.get("TotalTime", "")
    if raw and raw != "0":
        total = int(float(raw))
        parts.append(f"{total // 60}:{total % 60:02d}")
    return ", ".join(p for p in parts if p)
