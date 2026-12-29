"""Hot cues, loops and memory cues for the USB stick's ANLZ files.

Rekordbox keeps cues only in its database: the cue lists of its share ANLZ are empty
even for a track with cues, so a copied file brings none to the player. The export
builds the lists from the library track instead and replaces the copied ones
(docs/reference/rbxport/export.md section 4.5):

  - .DAT: PCOB hot A-C + PCOB memory (what older players read);
  - .EXT: PCOB hot D-H + an empty PCOB memory list, then all cues again as PCO2
    hot + PCO2 memory (names, slots past C).

`anlz_writer` builds the entries; `_pcpt` / `_pcp2` set the fields where section 4.5
differs from it. Order is by slot (hot) and by position (memory), not by database row
as in 4.5: the row order is not loaded, and the bytes must not depend on which cue
source the library was read from.

Not written: cue colours. The device palette is not in this repo, so a hot cue shows
its slot's default colour. A cue outside pads A-H becomes a memory cue.

Three states (`TrackCues`): lists built from the library's cues; nothing said (a track
without cues, live or XML: the source file keeps its own lists — empty in Rekordbox's
files, the automatic cues in the ones this app's analysis wrote); and `known=False` —
the cue load failed, the stick keeps the lists it has.
"""

from __future__ import annotations

import hashlib
import logging
import struct
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .anlz_cue_patch import _walk_tags
from .anlz_usb_export import CUE_LIST_TAGS, TagKey, _read_source, replace_tags, tag_key
from .anlz_writer import _build_pco2, _build_pcob, _build_pcp2_entry, _build_pcpt_entry
from .usb_history import rooted_key

logger = logging.getLogger(__name__)

HOT, MEMORY = 1, 0  # cue list types
HOT_SLOTS = 8  # pads A-H
DAT_HOT_SLOTS = 3  # .DAT holds A-C, .EXT the rest
NO_CUE = 0xFFFF  # "no neighbour" in a PCPT's prev / next field
ACTIVE_LOOP = 4  # PCPT status; 0 for everything else
_MAX_MS = 0xFFFFFFFE  # 0xFFFFFFFF means "no loop end"

#: File suffix -> tags to put into that file.
FileTags = dict[str, dict[TagKey, bytes]]


@dataclass(frozen=True)
class TrackCues:
    """What the library says about one track's cues. `tags` empty: nothing to replace.

    `time`: the newest cue edit in the library (epoch seconds), None when unknown.
    """

    known: bool = True
    tags: FileTags = field(default_factory=dict)
    time: float | None = None

    @property
    def sig(self) -> str:
        """Changes with every cue edit; "" when the source says nothing about cues."""
        if not self.known:
            return "cues:unknown"
        if not self.tags:
            return ""
        h = hashlib.sha1()
        for suffix in sorted(self.tags):
            for (magic, cue_type), raw in sorted(self.tags[suffix].items()):
                h.update(f"{suffix}{magic!r}{cue_type}".encode())
                h.update(raw)
        return f"cues:{h.hexdigest()[:16]}"


# ─── library cues -> anlz_writer cues ────────────────────────────────────


def _clean_name(name: Any) -> str:
    """Encodable as UTF-16 (a lone surrogate is not) and free of the NUL terminator."""
    text = str(name or "").split("\0", 1)[0]
    return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


def _cue(num: Any, start_ms: Any, end_ms: Any, name: Any, active: Any = None) -> dict[str, Any]:
    """One cue as `anlz_writer` takes it. Raises ValueError / TypeError on a bad position."""
    slot = int(num) if num is not None else -1
    start = max(0, int(start_ms))
    if start > _MAX_MS:
        raise ValueError(f"position {start} ms out of range")
    end = min(int(end_ms if end_ms is not None else -1), _MAX_MS)
    hot = 0 <= slot < HOT_SLOTS
    return {
        "type": "hot_cue" if hot else "memory_cue",
        "number": slot if hot else 0,
        "time_ms": start,
        "loop_len_ms": max(0, end - start),
        "name": _clean_name(name),
        "active_loop": end > start and str(active or 0) not in ("0", "-1"),
    }


def _from_live(cue: dict) -> dict[str, Any]:
    """`LiveRekordboxDB._cue_dict`: milliseconds, Num -1 = memory, 0-7 = A-H."""
    return _cue(
        cue.get("Num"),
        cue["InMsec"],
        cue.get("OutMsec"),
        cue.get("Comment"),
        cue.get("ActiveLoop"),
    )


def _from_mark(mark: dict) -> dict[str, Any]:
    """An XML POSITION_MARK: seconds, `End` only on a loop."""
    end = mark.get("End")
    return _cue(
        mark.get("Num"),
        round(float(mark["Start"]) * 1000),
        None if end in (None, "") else round(float(end) * 1000),
        mark.get("Name"),
    )


def _split(cues: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """`(hot by slot, memory by position)`. A second cue on one pad becomes a memory cue."""
    pads: dict[int, dict[str, Any]] = {}
    memory: list[dict[str, Any]] = []
    for cue in sorted(cues, key=lambda c: (c["time_ms"], c["loop_len_ms"], c["name"])):
        if cue["type"] == "hot_cue" and cue["number"] not in pads:
            pads[cue["number"]] = cue
        else:
            memory.append({**cue, "type": "memory_cue", "number": 0})
    return [pads[slot] for slot in sorted(pads)], memory


# ─── cue lists ───────────────────────────────────────────────────────────


def _pcpt(cue: dict[str, Any], index: int, count: int) -> bytes:
    """PCPT: status 4 only on an active loop; memory entries link to their neighbours."""
    raw = bytearray(_build_pcpt_entry(cue))
    struct.pack_into(">I", raw, 0x10, ACTIVE_LOOP if cue["active_loop"] else 0)
    if cue["type"] == "memory_cue":
        prev = index - 1 if index else NO_CUE
        following = index + 1 if index + 1 < count else NO_CUE
        struct.pack_into(">HH", raw, 0x18, prev, following)
    return bytes(raw)


def _pcp2(cue: dict[str, Any]) -> bytes:
    """PCP2: constant 1 at 0x1d, zero tail to 88 bytes + comment."""
    raw = bytearray(_build_pcp2_entry(cue))
    raw[0x1D] = 1
    raw += bytes(40)
    struct.pack_into(">I", raw, 8, len(raw))
    return bytes(raw)


def _cue_list(header: bytes, count_at: int, entries: list[bytes]) -> bytes:
    """An empty list tag of `anlz_writer`, filled: total length and entry count follow."""
    raw = bytearray(header + b"".join(entries))
    struct.pack_into(">I", raw, 8, len(raw))
    struct.pack_into(">H", raw, count_at, len(entries))
    return bytes(raw)


def _pcob(cue_type: int, cues: list[dict[str, Any]]) -> bytes:
    entries = [_pcpt(c, i, len(cues)) for i, c in enumerate(cues)]
    raw = bytearray(_cue_list(_build_pcob(cue_type), 0x12, entries))
    if cue_type == MEMORY and cues:  # 0xFFFFFFFF stays on hot and empty lists
        struct.pack_into(">I", raw, 0x14, len(cues) - 1)
    return bytes(raw)


def _pco2(cue_type: int, cues: list[dict[str, Any]]) -> bytes:
    return _cue_list(_build_pco2(cue_type), 0x10, [_pcp2(c) for c in cues])


def build_cue_tags(cues: list[dict[str, Any]]) -> FileTags:
    """The cue lists of both files for `anlz_writer` cue dicts; empty lists for no cues."""
    hot, memory = _split(cues)
    return {
        ".DAT": {
            (b"PCOB", HOT): _pcob(HOT, [c for c in hot if c["number"] < DAT_HOT_SLOTS]),
            (b"PCOB", MEMORY): _pcob(MEMORY, memory),
        },
        ".EXT": {
            (b"PCOB", HOT): _pcob(HOT, [c for c in hot if c["number"] >= DAT_HOT_SLOTS]),
            (b"PCOB", MEMORY): _pcob(MEMORY, []),
            (b"PCO2", HOT): _pco2(HOT, hot),
            (b"PCO2", MEMORY): _pco2(MEMORY, memory),
        },
    }


def track_cues(track: dict) -> TrackCues:
    """The cues of a normalised source track (`app/library_source.py`).

    `cues` (live library) wins over `position_marks` (XML). A track without cues says
    nothing: the source file keeps the lists it has. This app's analysis writes automatic
    cues into its files only, so empty lists here would take them off the stick.
    """
    if track.get("cues_failed"):
        return TrackCues(known=False)
    live = track.get("cues")
    rows, convert = (live, _from_live) if live is not None else (None, _from_mark)
    if rows is None:
        rows = track.get("position_marks") or []
    edited = track.get("cues_time")
    if not rows:
        return TrackCues(time=edited)
    cues: list[dict[str, Any]] = []
    for row in rows:
        try:
            cues.append(convert(row))
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            logger.warning("[USB-CUES] track %s: cue skipped (%s)", track.get("id"), exc)
    return TrackCues(tags=build_cue_tags(cues), time=edited)


# ─── files ───────────────────────────────────────────────────────────────


def apply_cues(files: dict[str, bytes], tags: FileTags) -> dict[str, bytes]:
    """`files` (suffix -> bytes) with their cue lists replaced by `tags`.

    The exporter and the metadata sync's digest both go through here, so what counts as
    "the library's cues" is byte for byte what lands on the stick.
    """
    return {s: replace_tags(data, tags[s]) if tags.get(s) else data for s, data in files.items()}


#: The digest input of a stick without a single cue.
EMPTY_CUE_TAGS = build_cue_tags([])


def has_cues(tags: FileTags) -> bool:
    """Does any of these cue lists hold an entry? Lists without one are only a header."""
    return any(
        len(raw) > int.from_bytes(raw[4:8], "big")
        for lists in tags.values()
        for raw in lists.values()
    )


def failed_load_warning(failed: int, kept: int) -> str:
    """The sync result's line for `failed` tracks with `known=False`.

    `kept`: those with at least one cue on the stick; empty lists there do not count.
    """
    text = f"Cues of {failed} track(s) could not be loaded from the library"
    if kept:
        text += f", {kept} of them keep the cues they have on the stick"
    if failed > kept:
        text += f", {failed - kept} had none on the stick to keep"
    return text


def _read_ppth(dat: Path) -> str:
    """The audio path in a `.DAT` (its first tag), "" when there is none."""
    with dat.open("rb") as fh:
        head = fh.read(4096)
    if head[:4] != b"PMAI" or head[28:32] != b"PPTH":
        return ""
    length = int.from_bytes(head[40:44], "big")
    return head[44 : 44 + length].decode("utf-16-be", "replace").rstrip("\0")


def stick_cue_tags(anlz_root: Path, wanted: Iterable[tuple[str, str]]) -> dict[str, FileTags]:
    """Track id -> the cue lists its ANLZ on the stick holds now.

    For tracks whose cues could not be loaded. `wanted`: `(track id, audio path on the
    stick)`. Found by the path in the file, not by folder: a rebuilt stick database
    hands out new ids, and the folders follow them. Of several paths of one track, the
    first one with a file counts.
    """
    ids: dict[str, list[tuple[int, str]]] = {}
    for rank, (tid, path) in enumerate(wanted):
        if path:
            ids.setdefault(rooted_key(path), []).append((rank, tid))
    best: dict[str, int] = {}
    out: dict[str, FileTags] = {}
    if not ids:
        return out
    for dat in sorted(anlz_root.glob("*/*/*.[Dd][Aa][Tt]")):
        try:
            owners = ids.get(rooted_key(_read_ppth(dat)), [])
        except OSError as exc:
            logger.warning("[USB-CUES] %s unreadable: %s", dat, exc)
            continue
        if not owners:
            continue
        found: FileTags = {}
        for suffix, data in _read_source(dat).items():
            for magic, start, length in _walk_tags(data)[0]:
                if magic in CUE_LIST_TAGS:
                    key = tag_key(data, magic, start, length)
                    found.setdefault(suffix, {}).setdefault(key, data[start : start + length])
        for rank, tid in owners:
            if found and rank <= best.get(tid, rank):
                best[tid] = rank
                out[tid] = found
    return out
