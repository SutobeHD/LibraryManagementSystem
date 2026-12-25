"""Write the clean copy: the user's picks -> ``Outcome`` -> byte edits -> new file -> check.

The copy is the original with edits spliced in, never a rebuilt tree: attributes this app
does not know, line ends and wrapped tags stay as Rekordbox wrote them. The original is
opened for reading only. A copy that does not read back exactly as planned is deleted.
"""

from __future__ import annotations

import logging
import mmap
import os
import re
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path

from . import defects, files
from .defects import Report
from .source import (
    CHUNK_BYTES,
    Buffer,
    Cancelled,
    Cue,
    ProgressFn,
    Source,
    Track,
    XmlSourceError,
    element_end,
    file_sha256,
    is_self_closing,
    read_index,
    tag_end,
)

logger = logging.getLogger("XML_CLEANER")

#: Cue points closer than this are the same point (Rekordbox writes milliseconds).
SAME_CUE_S = 0.005
#: Rekordbox and the players hold ten memory cues / loops per track.
MAX_MEMORY_CUES = 10
HOT_CUE_SLOTS = 8


class OriginalChanged(XmlSourceError):
    """The original is no longer the file that was scanned."""


@dataclass(slots=True)
class Choice:
    """What the user picked for one kind: every item except ``exclude``."""

    exclude: set[int] = field(default_factory=set)
    #: Twins: item index -> track index that stays.
    keep: dict[int, int] = field(default_factory=dict)


Choices = dict[str, Choice]


@dataclass(slots=True)
class Outcome:
    """The copy before it is written. Track / node numbers are those of the ``XmlIndex``."""

    #: Final attributes of every track that stays and changes.
    attrs: dict[int, dict[str, str]] = field(default_factory=dict)
    missing: set[int] = field(default_factory=set)
    #: Removed twin -> the track that stays.
    merged: dict[int, int] = field(default_factory=dict)
    #: Children to drop: track -> (start, raw_end).
    drop_children: dict[int, list[tuple[int, int]]] = field(default_factory=dict)
    grid_from: dict[int, int] = field(default_factory=dict)
    #: Cue points taken over: track -> (cue, written as memory cue).
    new_cues: dict[int, list[tuple[Cue, bool]]] = field(default_factory=dict)
    #: Playlist entries that change: (node, position) -> new key, None = removed.
    entries: dict[tuple[int, int], str | None] = field(default_factory=dict)
    node_attrs: dict[int, dict[str, str]] = field(default_factory=dict)
    dropped_nodes: set[int] = field(default_factory=set)
    collection_entries: dict[int, str] = field(default_factory=dict)
    fixed: Counter[str] = field(default_factory=Counter)
    #: Cue points of a removed twin that found no room in the entry that stays.
    cues_left_out: int = 0

    @property
    def removed(self) -> set[int]:
        return self.missing | self.merged.keys()


# ── outcome ───────────────────────────────────────────────────────────────────


def _picked(report: Report, choices: Choices, kind: str) -> Iterable[tuple[int, defects.Item]]:
    choice = choices.get(kind)
    if choice is None:
        return
    for n, item in enumerate(report.items[kind]):
        if item.after is not None and n not in choice.exclude:
            yield n, item


def _merge_twins(report: Report, choices: Choices, out: Outcome) -> list[tuple[int, int]]:
    """Fill ``out.merged``; returns the same-file pairs (removed, stays) in merge order."""

    def survivor(i: int) -> int:
        while i in out.merged:
            i = out.merged[i]
        return i

    same_file: list[tuple[int, int]] = []
    for kind in (defects.TWIN_FILE, defects.TWIN_AUDIO):
        for n, item in _picked(report, choices, kind):
            members = [i for i in item.members if i not in out.missing]
            alive = {survivor(i) for i in members}
            if len(alive) < 2:
                continue
            keep = survivor(choices[kind].keep.get(n, item.keep))
            if keep not in alive:
                keep = defects.best_member(report, sorted(alive))
            for i in sorted(alive - {keep}):
                out.merged[i] = keep
                if kind == defects.TWIN_FILE:
                    same_file.append((i, keep))
            out.fixed[kind] += 1
    for i in list(out.merged):
        out.merged[i] = survivor(i)
    return same_file


def _take_cues(out: Outcome, have: list[Cue], cues: list[Cue], keep: int) -> None:
    """Cue points of a removed twin: its hot cue slot if free, else a memory cue."""
    taken = out.new_cues.setdefault(keep, [])

    def is_hot(cue: Cue, as_memory: bool) -> bool:
        return not as_memory and cue.num not in ("-1", "")

    for cue in cues:
        present = [(c, False) for c in have] + taken
        same = [
            is_hot(c, m)
            for c, m in present
            if abs(c.pos - cue.pos) < SAME_CUE_S and c.type == cue.type
        ]
        hot = is_hot(cue, False)
        if hot in same or (hot is False and same):
            continue
        slots = {c.num for c, m in present if is_hot(c, m)}
        if hot and cue.num not in slots and len(slots) < HOT_CUE_SLOTS:
            taken.append((cue, False))
            continue
        if same:
            continue  # the point itself is there already
        if sum(1 for c, m in present if not is_hot(c, m)) >= MAX_MEMORY_CUES:
            out.cues_left_out += 1
            continue
        taken.append((cue, hot))


def _good_tempos(track: Track) -> int:
    """Readable grid markers of a track; the broken ones are never taken over."""
    return track.tempos - sum(1 for b in track.bad_children if b[2].startswith("beat grid"))


def _merge_data(report: Report, out: Outcome, pairs: list[tuple[int, int]]) -> None:
    """The entry that stays takes what only the removed one has."""
    tracks = report.index.tracks
    for gone, keep in pairs:
        if keep in out.merged:
            continue  # it goes itself, into another file with its own cue points and grid
        mine, theirs = _attrs(report, out, keep), _attrs(report, out, gone)
        for name in defects.FILL_FIELDS:
            value = theirs.get(name, "")
            if defects.is_empty(name, mine.get(name, "")) and not defects.is_empty(name, value):
                mine = out.attrs[keep] = {**mine, name: value}
        # ``gone`` may have taken cue points or a grid from an earlier merge itself.
        cues = tracks[gone].cues + [c for c, _ in out.new_cues.pop(gone, [])]
        if cues:
            _take_cues(out, tracks[keep].cues, cues, keep)
        grid = out.grid_from.pop(gone, gone)
        if not tracks[keep].tempos and keep not in out.grid_from and _good_tempos(tracks[grid]):
            out.grid_from[keep] = grid
    out.new_cues = {k: v for k, v in out.new_cues.items() if v}


def _attrs(report: Report, out: Outcome, i: int) -> dict[str, str]:
    return out.attrs.get(i) or report.index.tracks[i].attrs


def _set(report: Report, out: Outcome, i: int, name: str, value: str) -> None:
    out.attrs[i] = {**_attrs(report, out, i), name: value}


def _final_ids(report: Report, choices: Choices, out: Outcome) -> None:
    """New TrackIDs: the picked ones, plus where a moved playlist entry needs a clear target."""
    fresh = {
        item.track: item
        for kind in (defects.DUPLICATE_ID, defects.BAD_ID)
        for item in report.items[kind]
    }
    for kind in (defects.DUPLICATE_ID, defects.BAD_ID):
        for _, item in _picked(report, choices, kind):
            _set(report, out, item.track, "TrackID", str(item.after))
            out.fixed[kind] += 1
    for keep in set(out.merged.values()):
        unclear = fresh.get(keep)
        old = report.index.tracks[keep].attrs.get("TrackID")
        if unclear and _attrs(report, out, keep).get("TrackID") == old:
            _set(report, out, keep, "TrackID", str(unclear.after))


def _playlists(report: Report, choices: Choices, out: Outcome) -> None:
    nodes, tracks = report.index.nodes, report.index.tracks
    drop: dict[tuple[int, int], str] = {
        (item.node, item.entry): kind
        for kind in (defects.DEAD_ENTRY, defects.REPEATED_ENTRY)
        for _, item in _picked(report, choices, kind)
    }
    once = choices.get(defects.REPEATED_ENTRY)
    spared_repeats = {
        (item.node, item.entry)
        for n, item in enumerate(report.items[defects.REPEATED_ENTRY])
        if once is not None and n in once.exclude
    }
    left: dict[int, int] = {}
    for node in nodes:
        count = 0
        locations: set[str] = set()
        seen: dict[int, set[int]] = {}
        for pos, entry in enumerate(node.entries):
            i = report.track_of(node, entry.key)
            at = (node.index, pos)
            if i is None:
                if at in drop:
                    out.entries[at] = None
                    out.fixed[defects.DEAD_ENTRY] += 1
                else:
                    count += 1
                continue
            target = out.merged.get(i, i)
            before = seen.setdefault(target, set())
            doubled = bool(before) and i not in before  # two twins in one playlist
            before.add(i)
            if target in out.missing or doubled or at in drop:
                out.entries[at] = None
                if at in drop:
                    out.fixed[drop[at]] += 1
                continue
            name = "Location" if node.keyed_by_location else "TrackID"
            final = _attrs(report, out, target).get(name, "")
            if once is not None and node.keyed_by_location and at not in spared_repeats:
                # Two spellings of one path became the same entry.
                if final in locations:
                    out.entries[at] = None
                    out.fixed[defects.REPEATED_ENTRY] += 1
                    continue
                locations.add(final)
            count += 1
            moved = target != i or final != tracks[i].attrs.get(name, "")
            if moved and final != entry.key:
                out.entries[at] = final
        left[node.index] = count

    for _, item in _picked(report, choices, defects.PADDED_TEXT):
        if item.node >= 0:
            out.node_attrs[item.node] = {**nodes[item.node].attrs, "Name": str(item.after)}
    empty = choices.get(defects.EMPTY_PLAYLIST)
    if empty is not None:
        spared = {
            item.node
            for n, item in enumerate(report.items[defects.EMPTY_PLAYLIST])
            if n in empty.exclude
        }
        for node in nodes:
            # Also the ones the other fixes have emptied: the copy shall have none.
            if node.attrs.get("Type") == "1" and not left[node.index] and node.index not in spared:
                out.dropped_nodes.add(node.index)
                out.fixed[defects.EMPTY_PLAYLIST] += 1

    wrong = {item.node for _, item in _picked(report, choices, defects.WRONG_COUNT)}
    out.fixed[defects.WRONG_COUNT] = sum(1 for _ in _picked(report, choices, defects.WRONG_COUNT))
    for node in nodes:
        if node.index in out.dropped_nodes:
            continue
        children = sum(1 for c in node.children if c not in out.dropped_nodes)
        attr, old = defects.count_of(node)
        new = children if node.is_folder else left[node.index]
        if node.index in wrong or new != old:
            attrs = out.node_attrs.get(node.index, node.attrs)
            if attrs.get(attr) != str(new):
                out.node_attrs[node.index] = {**attrs, attr: str(new)}


def _collections(report: Report, choices: Choices, out: Outcome) -> None:
    wrong = {i.entry for _, i in _picked(report, choices, defects.WRONG_COUNT) if i.node < 0}
    gone = out.removed
    first = 0
    for n, coll in enumerate(report.index.collections):
        removed = sum(1 for i in range(first, first + coll.tracks) if i in gone)
        first += coll.tracks
        final = str(coll.tracks - removed)
        if (removed or n in wrong) and coll.entries != final:
            out.collection_entries[n] = final


def decide(report: Report, choices: Choices) -> Outcome:
    """What the copy will hold. Reads no file; the preview and the writer share it."""
    out = Outcome()
    out.fixed[defects.ILLEGAL_CHAR] = report.repairs.total
    for _, item in _picked(report, choices, defects.MISSING_FILE):
        out.missing.add(item.track)
        out.fixed[defects.MISSING_FILE] += 1
    pairs = _merge_twins(report, choices, out)
    for kind in (defects.PADDED_TEXT, defects.BAD_NUMBER, defects.BAD_PATH):
        for _, item in _picked(report, choices, kind):
            out.fixed[kind] += 1
            if item.child >= 0:
                start, raw_end, _what = report.index.tracks[item.track].bad_children[item.child]
                out.drop_children.setdefault(item.track, []).append((start, raw_end))
            elif item.track >= 0:
                _set(report, out, item.track, item.attr, str(item.after))
    _merge_data(report, out, pairs)
    for _, item in _picked(report, choices, defects.BLANK_TITLE):
        out.fixed[defects.BLANK_TITLE] += 1
        if defects.is_empty("Name", _attrs(report, out, item.track).get("Name", "")):
            _set(report, out, item.track, "Name", str(item.after))
    _final_ids(report, choices, out)
    _playlists(report, choices, out)
    _collections(report, choices, out)
    for i in out.removed:
        out.attrs.pop(i, None)
        out.drop_children.pop(i, None)
    tracks = report.index.tracks
    out.attrs = {i: a for i, a in out.attrs.items() if a != tracks[i].attrs}
    return out


def summary(report: Report, out: Outcome) -> dict[str, int]:
    """Numbers of the copy against the original, for the preview and the result."""
    nodes = report.index.nodes
    playlists = [n for n in nodes if n.attrs.get("Type") == "1"]
    entries = sum(len(n.entries) for n in nodes)
    return {
        "tracks_before": len(report.index.tracks),
        "tracks_after": len(report.index.tracks) - len(out.removed),
        "missing_removed": len(out.missing),
        "twins_merged": len(out.merged),
        "tracks_changed": len(
            out.attrs.keys() | out.drop_children.keys() | out.new_cues.keys() | out.grid_from.keys()
        ),
        "playlists_before": len(playlists),
        "playlists_after": sum(1 for n in playlists if n.index not in out.dropped_nodes),
        "entries_before": entries,
        "entries_after": entries - sum(1 for key in out.entries.values() if key is None),
        "entries_moved": sum(1 for key in out.entries.values() if key is not None),
        "cues_taken_over": sum(len(v) for v in out.new_cues.values()),
        "cues_left_out": out.cues_left_out,
        "grids_taken_over": len(out.grid_from),
    }


# ── edits ─────────────────────────────────────────────────────────────────────

_ATTR = re.compile(rb"""([^\s=<>"'/]+)(\s*=\s*)("[^"]*"|'[^']*')""")
_TEMPO = re.compile(rb"""\s*<TEMPO\b(?:[^>"']|"[^"]*"|'[^']*')*>(?:\s*</TEMPO\s*>)?""")
_ESCAPES = {
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "\n": "&#10;",
    "\r": "&#13;",
    "\t": "&#9;",
}
_TO_ESCAPE = re.compile('[&<>"\n\r\t]')

Edit = tuple[int, int, bytes]


def _quoted(value: str) -> bytes:
    return b'"' + _TO_ESCAPE.sub(lambda m: _ESCAPES[m.group()], value).encode("utf-8") + b'"'


def rewrite_tag(raw: bytes, old: dict[str, str], new: dict[str, str]) -> bytes:
    """Start tag ``raw`` with the values that differ replaced and missing ones appended."""
    changed = {k.encode("utf-8"): v for k, v in new.items() if old.get(k) != v}

    def _one(m: re.Match[bytes]) -> bytes:
        value = changed.pop(m.group(1), None)
        return m.group() if value is None else m.group(1) + m.group(2) + _quoted(value)

    body = _ATTR.sub(_one, raw)
    if changed:
        end = len(body) - (2 if is_self_closing(body, len(body)) else 1)
        extra = b"".join(b" " + k + b"=" + _quoted(v) for k, v in changed.items())
        body = body[:end].rstrip() + extra + body[end:]
    return body


def _blank_before(buf: Buffer, start: int) -> int:
    """Start of the white space in front of ``start``; removing it leaves no empty line."""
    while start > 0 and buf[start - 1 : start] in (b" ", b"\t", b"\r", b"\n"):
        start -= 1
    return start


def _piece(buf: Buffer, start: int, raw_end: int) -> bytes:
    """An element with the white space in front of it, as it stands in the file."""
    return bytes(buf[_blank_before(buf, start) : element_end(buf, start, raw_end)])


def _track_edits(report: Report, out: Outcome, buf: Buffer, i: int) -> Iterable[Edit]:
    track = report.index.tracks[i]
    tag = tag_end(buf, track.start)
    raw = bytes(buf[track.start : tag])
    head = rewrite_tag(raw, track.attrs, out.attrs.get(i, track.attrs))
    grid = b""
    if i in out.grid_from:
        donor = report.index.tracks[out.grid_from[i]]
        bad = {start for start, _, _ in donor.bad_children}
        body = bytes(buf[donor.tempo_start : donor.raw_end])
        lead = bytes(buf[_blank_before(buf, donor.tempo_start) : donor.tempo_start])
        for m in _TEMPO.finditer(body):
            at = donor.tempo_start + m.start() + (len(m.group()) - len(m.group().lstrip()))
            if at not in bad:
                grid += (lead if m.start() == 0 else b"") + m.group()
    cues = b""
    for cue, as_memory in out.new_cues.get(i, []):
        piece = _piece(buf, cue.start, cue.raw_end)
        if as_memory:
            blank = len(piece) - len(piece.lstrip())
            end = tag_end(piece, blank)
            piece = (
                piece[:blank]
                + rewrite_tag(piece[blank:end], {"Num": cue.num}, {"Num": "-1"})
                + piece[end:]
            )
        cues += piece
    if is_self_closing(raw, len(raw)):
        if grid or cues:
            lead = bytes(buf[_blank_before(buf, track.start) : track.start])
            head = head[:-2].rstrip() + b">" + grid + cues + lead + b"</TRACK>"
        if head != raw:
            yield track.start, tag, head
        return
    if head + grid != raw:
        yield track.start, tag, head + grid
    for start, raw_end in out.drop_children.get(i, []):
        yield max(tag, _blank_before(buf, start)), element_end(buf, start, raw_end), b""
    if cues:
        at = max(tag, _blank_before(buf, track.raw_end))
        yield at, at, cues


def make_edits(report: Report, out: Outcome, buf: Buffer) -> list[Edit]:
    """Every byte range that changes, in file order, without overlaps."""
    index = report.index
    edits: list[Edit] = []

    def _remove(start: int, raw_end: int) -> None:
        edits.append((_blank_before(buf, start), element_end(buf, start, raw_end), b""))

    def _retag(start: int, old: dict[str, str], new: dict[str, str]) -> None:
        end = tag_end(buf, start)
        edits.append((start, end, rewrite_tag(bytes(buf[start:end]), old, new)))

    gone = out.removed
    for n, value in out.collection_entries.items():
        entries = index.collections[n].entries
        _retag(
            index.collections[n].start,
            {} if entries is None else {"Entries": entries},
            {"Entries": value},
        )
    for i in gone:
        _remove(index.tracks[i].start, index.tracks[i].raw_end)
    touched = (
        out.attrs.keys() | out.drop_children.keys() | out.new_cues.keys() | out.grid_from.keys()
    )
    for i in touched - gone:
        edits.extend(_track_edits(report, out, buf, i))
    for node_i in out.dropped_nodes:
        _remove(index.nodes[node_i].start, index.nodes[node_i].raw_end)
    for node_i, attrs in out.node_attrs.items():
        if node_i not in out.dropped_nodes:
            _retag(index.nodes[node_i].start, index.nodes[node_i].attrs, attrs)
    for (node_i, pos), key in out.entries.items():
        if node_i in out.dropped_nodes:
            continue
        entry = index.nodes[node_i].entries[pos]
        if key is None:
            _remove(entry.start, entry.raw_end)
        else:
            _retag(entry.start, {"Key": entry.key}, {"Key": key})
    edits.sort(key=lambda e: (e[0], e[1]))
    for (_, end, _), (start, _, _) in pairwise(edits):
        if start < end:
            raise RuntimeError(f"xml cleaner: overlapping edits at byte {start}")
    return edits


# ── file ──────────────────────────────────────────────────────────────────────


def _reserve(folder: Path, stem: str) -> Path:
    """Create an empty ``<stem>-clean.xml`` (or ``-clean-2`` ...); nothing is overwritten."""
    stem = re.sub(r"-clean(?:-\d+)?$", "", stem)
    n = 1
    while True:
        path = folder / f"{stem}-clean{'' if n == 1 else f'-{n}'}.xml"
        try:
            path.open("xb").close()
            return path
        except FileExistsError:
            n += 1


def _splice(
    base: Path,
    target: Path,
    edits: list[Edit],
    buf: Buffer,
    progress: ProgressFn,
    cancelled: Callable[[], bool],
) -> None:
    size = base.stat().st_size
    with open(target, "wb") as f:
        pos = 0
        for start, end, new in [*edits, (size, size, b"")]:
            while pos < start:
                if cancelled():
                    raise Cancelled
                step = min(start, pos + CHUNK_BYTES)
                f.write(buf[pos:step])
                pos = step
                if step < start or start == size:
                    progress(pos, size)
            f.write(new)
            pos = end
        f.flush()
        os.fsync(f.fileno())
    progress(size, size)


def check_copy(report: Report, out: Outcome, copy: Path, progress: ProgressFn) -> None:
    """Read ``copy`` back and compare it with the plan, value by value."""
    index = read_index(copy, progress)
    old = report.index
    gone = out.removed
    stay = [t for t in old.tracks if t.index not in gone]
    problems: list[str] = []
    if len(index.tracks) != len(stay):
        problems.append(f"{len(index.tracks)} tracks instead of {len(stay)}")
    for new, track in zip(index.tracks, stay, strict=False):
        i = track.index
        dropped = {s for s, _ in out.drop_children.get(i, [])}
        bad = [b for b in track.bad_children if b[0] not in dropped]
        tempos = track.tempos - sum(
            1 for s, _, what in track.bad_children if s in dropped and what.startswith("beat grid")
        )
        if i in out.grid_from:
            donor = old.tracks[out.grid_from[i]]
            tempos += _good_tempos(donor)
        cues = len(track.cues) + len(out.new_cues.get(i, []))
        if (
            new.attrs != out.attrs.get(i, track.attrs)
            or new.tempos != tempos
            or len(new.cues) != cues
            or len(new.bad_children) != len(bad)
        ):
            problems.append(f"track {defects.track_label(track, report.files[i])}")
    nodes = [n for n in old.nodes if n.index not in out.dropped_nodes]
    if len(index.nodes) != len(nodes):
        problems.append(f"{len(index.nodes)} playlists and folders instead of {len(nodes)}")
    for new_node, node in zip(index.nodes, nodes, strict=False):
        keys = [
            out.entries.get((node.index, pos), entry.key) for pos, entry in enumerate(node.entries)
        ]
        if new_node.attrs != out.node_attrs.get(node.index, node.attrs) or [
            e.key for e in new_node.entries
        ] != [k for k in keys if k is not None]:
            problems.append(f"playlist {defects.node_path(old.nodes, node)}")
    if problems:
        logger.error("op=check_copy problems=%d first=%s", len(problems), problems[:5])
        raise XmlSourceError(
            f"The copy did not read back as planned ({problems[0]}), so it was deleted. "
            "The original is unchanged."
        )


def write_copy(
    source: Source,
    report: Report,
    out: Outcome,
    folder: Path,
    stem: str,
    stage: defects.StageFn = lambda _name, _done, _total: None,
    cancelled: Callable[[], bool] = lambda: False,
) -> Path:
    """Write and check the clean copy in ``folder``. Returns its path; a failure leaves none."""
    base = source.index.path
    target = _reserve(folder, stem)
    part = target.with_name(target.name + ".part")
    try:
        with open(base, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as buf:
            if len(buf) != source.index.size:
                raise OriginalChanged("The file changed since the scan. Scan it again.")
            edits = make_edits(report, out, buf)
            _splice(
                base, part, edits, buf, lambda done, total: stage("write", done, total), cancelled
            )
        check_copy(report, out, part, lambda done, total: stage("check", done, total))
        if file_sha256(source.original) != source.original_sha256:
            raise OriginalChanged("The file changed since the scan. Scan it again.")
        os.replace(part, target)
    except BaseException:
        part.unlink(missing_ok=True)
        target.unlink(missing_ok=True)
        raise
    return target


def remaining(
    report: Report, choices: Choices, copy: Path, disk: files.Disk
) -> dict[str, dict[str, int]]:
    """Second look at the finished copy: found before, left now, left on purpose.

    Every kind that was found is in it, picked or not: a kind nobody can fix has no check
    box, and the user must still see that it is in the copy.
    """
    again = defects.analyse(read_index(copy), type(report.repairs)(), disk)
    result: dict[str, dict[str, int]] = {}
    for kind in (defects.ILLEGAL_CHAR, *defects.KINDS[1:]):
        picked = kind == defects.ILLEGAL_CHAR or kind in choices
        if kind in defects.INFO_KINDS or not (picked or report.count(kind)):
            continue
        after, fixable = again.count(kind), again.fixable(kind)
        if kind == defects.TWIN_AUDIO:
            # Comparing the sound again would take minutes: are two of a group still listed?
            listed = Counter(f.path for f in again.files)
            groups = [{report.files[i].path for i in g.members} for g in report.items[kind]]
            after = fixable = sum(1 for g in groups if sum(listed[p] for p in g) > 1)
        if not picked:
            spared = fixable
        else:
            spared = len(choices[kind].exclude) if kind in choices else 0
        result[kind] = {
            "before": report.count(kind),
            "after": after,
            "after_fixable": fixable,
            "left_out": spared,
        }
    return result
