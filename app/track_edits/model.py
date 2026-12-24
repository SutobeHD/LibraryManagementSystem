"""track_edits.model — one shape for cues and beat grids, whatever library they come from.

Cue: ``{id, slot, in_ms, out_ms, name, active_loop, rgb, readonly, raw}``. ``slot`` is -1
for a memory cue and 0-7 for hot cues A-H, ``rgb`` is ``[r, g, b]`` or None. ``raw``
keeps the source values a later writer needs back; the server fills it, a client cannot
change it. ``rgb`` is None for every ``master.db`` cue: its colour is only known as the
index in ``raw`` (nothing here maps it to a colour).

Beat: ``{time_ms, bpm_x100, beat}``.

Pure functions: no database, no file, no lock. Nothing changes its input.
"""

from __future__ import annotations

import hashlib
import json
import math
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from itertools import pairwise
from typing import Any

from app.live_database import LiveRekordboxDB

Item = dict[str, Any]

MAX_CUES = 500
MAX_NAME = 256
MAX_BEATS = 100_000
#: Rekordbox stores positions as signed 32 bit milliseconds and tempo as unsigned 16 bit.
MAX_MS = 2**31 - 1
MAX_BPM_X100 = 2**16 - 1
END_TOLERANCE_MS = 1000

_XML_TYPE_CUE = "0"
_XML_TYPE_LOOP = "4"
#: A TEMPO node starts a new segment. A beat this close before it (in beats) is that
#: node's own first beat: real grids step by up to 1.3 beats at a correction.
_SEGMENT_JOIN = 0.5


class SourceError(ValueError):
    """The library's own cues or grid cannot be read."""


class InvalidEdit(ValueError):
    """The client sent something that cannot be saved. The text is shown to the user."""


class DamagedEdit(ValueError):
    """A stored row does not hold what this module wrote."""


# ------------------------------------------------------------------- library -> one shape


def _ms(seconds: Any) -> int:
    return round(float(seconds) * 1000)


def _sorted_cues(items: Iterable[Item]) -> list[Item]:
    return sorted(items, key=lambda c: (c["in_ms"], c["slot"], c["id"]))


def cues_from_live(cues: Iterable[Mapping[str, Any]]) -> list[Item]:
    """``Cues`` of a live track (``LiveRekordboxDB._cue_dict``)."""
    out: list[Item] = []
    seen: dict[str, int] = {}
    known_kinds = LiveRekordboxDB.HOT_CUE_NUM_BY_KIND.keys() | {0}
    try:
        for cue in cues:
            in_ms, out_ms = int(cue["InMsec"]), int(cue["OutMsec"])
            slot = int(cue["Num"])
            cid = str(cue.get("ID") or "") or f"rb-{slot}-{in_ms}"
            seen[cid] = n = seen.get(cid, -1) + 1
            out.append(
                {
                    "id": f"{cid}-{n}" if n else cid,
                    "slot": slot,
                    "in_ms": in_ms,
                    "out_ms": out_ms if out_ms > 0 else None,
                    "name": str(cue.get("Comment") or ""),
                    "active_loop": out_ms > 0 and bool(cue.get("ActiveLoop")),
                    "rgb": None,
                    "readonly": cue["Kind"] not in known_kinds,
                    "raw": {
                        key: cue.get(key)
                        for key in ("Kind", "Color", "ColorTableIndex", "ActiveLoop")
                    },
                }
            )
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise SourceError(f"cue not readable: {type(exc).__name__}: {exc}") from exc
    return _sorted_cues(out)


def cues_from_xml(marks: Iterable[Mapping[str, Any]]) -> list[Item]:
    """``positionMarks`` of an XML track. Marks carry no id: slot + start + count make one."""
    out: list[Item] = []
    seen: dict[tuple[int, int], int] = {}
    try:
        for mark in marks:
            num, kind = int(mark.get("Num", -1)), str(mark.get("Type", _XML_TYPE_CUE))
            in_ms = _ms(mark.get("Start", 0))
            end = mark.get("End")
            slot = num if 0 <= num <= 7 else -1
            rgb = [int(mark.get(c) or 0) for c in ("Red", "Green", "Blue")]
            n = seen.get((slot, in_ms), 0)
            seen[slot, in_ms] = n + 1
            out.append(
                {
                    "id": f"xml-{slot}-{in_ms}-{n}",
                    "slot": slot,
                    "in_ms": in_ms,
                    "out_ms": _ms(end) if end else None,
                    "name": str(mark.get("Name") or ""),
                    "active_loop": False,
                    "rgb": rgb if any(rgb) else None,
                    "readonly": kind not in (_XML_TYPE_CUE, _XML_TYPE_LOOP) or not -1 <= num <= 7,
                    "raw": {"Type": kind, "Num": num},
                }
            )
    except (AttributeError, TypeError, ValueError, OverflowError) as exc:
        raise SourceError(f"cue not readable: {type(exc).__name__}: {exc}") from exc
    return _sorted_cues(out)


def grid_from_live(beats: Iterable[Mapping[str, Any]]) -> list[Item]:
    """``beatGrid`` of a live track: one entry per beat, from the ANLZ file."""
    try:
        return [
            {
                "time_ms": _ms(b["time"]),
                "bpm_x100": round(float(b["bpm"]) * 100),
                "beat": int(b["beat"]),
            }
            for b in beats
        ]
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise SourceError(f"beat grid not readable: {type(exc).__name__}: {exc}") from exc


def _beats_per_bar(metro: Any) -> int:
    """Bar length from ``Metro`` ("4/4"). Beat numbers end at 4, so a longer bar counts as 4."""
    head = str(metro or "").partition("/")[0]
    return int(head) if head in ("1", "2", "3", "4") else 4


def grid_from_xml(tempos: Iterable[Mapping[str, Any]], duration_s: float) -> list[Item]:
    """``beatGrid`` of an XML track: TEMPO segments, expanded to single beats.

    Every beat is computed from the start of its segment, so no rounding adds up. A
    segment runs to the next one, the last to the end of the track; without a known
    length (``TotalTime`` 0) the last segment gives its first beat only.
    """
    out: list[Item] = []
    try:
        segments = sorted(
            (
                (float(t["time"]), float(t["bpm"]), int(t.get("beat", 1)), t.get("metro"))
                for t in tempos
            ),
            key=lambda s: s[0],
        )
        for i, (start, bpm, beat, metro) in enumerate(segments):
            if not (math.isfinite(start) and math.isfinite(bpm)):
                raise ValueError("TEMPO is not a number")
            period = 60.0 / bpm if bpm > 0 else math.inf
            if i + 1 < len(segments):
                count = math.ceil((segments[i + 1][0] - start) / period - _SEGMENT_JOIN)
            else:
                count = math.floor((duration_s - start) / period) + 1 if duration_s > 0 else 1
            count = max(count, 1)
            if len(out) + count > MAX_BEATS:
                raise ValueError(f"more than {MAX_BEATS} beats")
            bar = _beats_per_bar(metro)
            out.extend(
                {
                    "time_ms": _ms(start + k * period if k else start),
                    "bpm_x100": round(bpm * 100),
                    "beat": (beat - 1 + k) % bar + 1 if k else beat,
                }
                for k in range(count)
            )
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise SourceError(f"beat grid not readable: {type(exc).__name__}: {exc}") from exc
    return out


# ------------------------------------------------------------------------ stored <-> shape


def dump(items: Sequence[Item]) -> str:
    return json.dumps(items, sort_keys=True, separators=(",", ":"), allow_nan=False)


def token(items: Sequence[Item]) -> str:
    """Hash of a normalised state."""
    return hashlib.sha256(dump(items).encode()).hexdigest()[:32]


_CUE_TYPES: dict[str, tuple[type, ...]] = {
    "id": (str,),
    "slot": (int,),
    "in_ms": (int,),
    "out_ms": (int, type(None)),
    "name": (str,),
    "active_loop": (bool,),
    "rgb": (list, type(None)),
    "readonly": (bool,),
    "raw": (dict,),
}
_BEAT_TYPES: dict[str, tuple[type, ...]] = {
    "time_ms": (int,),
    "bpm_x100": (int,),
    "beat": (int,),
}


def load(text: str | None, part: str) -> list[Item]:
    """Parse a stored column. ``DamagedEdit`` for anything ``dump`` did not write."""
    try:
        data = json.loads(text or "")
    except (ValueError, RecursionError) as exc:
        raise DamagedEdit(f"not JSON: {exc}") from exc
    types = _CUE_TYPES if part == "cues" else _BEAT_TYPES
    if not isinstance(data, list) or not all(
        isinstance(e, dict)
        and e.keys() == types.keys()
        and all(isinstance(e[key], allowed) for key, allowed in types.items())
        for e in data
    ):
        raise DamagedEdit("not a list of " + part)
    return data


# --------------------------------------------------------------------- client -> validated


def _number(value: Any, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidEdit(f"{what} is not a number")
    if not -MAX_MS <= value <= MAX_MS:  # also catches NaN and infinity
        raise InvalidEdit(f"{what} is out of range")
    return round(value)


def _name(value: Any, what: str) -> str:
    if not isinstance(value, str):
        raise InvalidEdit(f"{what}: name is not text")
    if len(value) > MAX_NAME:
        raise InvalidEdit(f"{what}: name is longer than {MAX_NAME} characters")
    if any(unicodedata.category(ch) in ("Cc", "Cs") for ch in value):
        raise InvalidEdit(f"{what}: name contains control characters")
    return value


def _rgb(value: Any, what: str) -> list[int] | None:
    if value is None:
        return None
    if not isinstance(value, list) or len(value) != 3:
        raise InvalidEdit(f"{what}: colour is not [r, g, b]")
    rgb = [_number(v, f"{what}: colour") for v in value]
    if not all(0 <= v <= 255 for v in rgb):
        raise InvalidEdit(f"{what}: colour is not in 0-255")
    return rgb if any(rgb) else None


def _end_ms(duration_s: float) -> int | None:
    return round(duration_s * 1000) + END_TOLERANCE_MS if duration_s > 0 else None


def _new_cue(item: Mapping[str, Any], raw: Item, end_ms: int | None) -> Item:
    cid = item["id"]
    what = f"cue {cid}"
    if item.get("readonly"):
        raise InvalidEdit(f"{what} is read-only but not in the Rekordbox state")
    slot = item.get("slot")
    if isinstance(slot, bool) or not isinstance(slot, int) or not -1 <= slot <= 7:
        raise InvalidEdit(f"{what}: slot is not -1 or 0-7")
    in_ms = _number(item.get("in_ms"), f"{what}: start")
    out_ms = None if item.get("out_ms") is None else _number(item["out_ms"], f"{what}: end")
    if in_ms < 0:
        raise InvalidEdit(f"{what} starts before the track")
    if out_ms is not None and out_ms <= in_ms:
        raise InvalidEdit(f"{what}: loop end is not after its start")
    if end_ms is not None and max(in_ms, out_ms or 0) > end_ms:
        raise InvalidEdit(f"{what} is behind the end of the track")
    active = item.get("active_loop", False)
    if not isinstance(active, bool):
        raise InvalidEdit(f"{what}: active_loop is not true or false")
    if active and out_ms is None:
        raise InvalidEdit(f"{what}: an active loop needs an end")
    return {
        "id": cid,
        "slot": slot,
        "in_ms": in_ms,
        "out_ms": out_ms,
        "name": _name(item.get("name", ""), what),
        "active_loop": active,
        "rgb": _rgb(item.get("rgb"), what),
        "readonly": False,
        "raw": raw,
    }


def clean_cues(
    items: Sequence[Mapping[str, Any]],
    base: Sequence[Item],
    stored: Sequence[Item],
    duration_s: float,
) -> list[Item]:
    """Validate the client's cues; the result is sorted and safe to store.

    A cue equal to its ``base`` entry always passes: Rekordbox holds cues these rules
    would refuse, and one of them must not block every save. ``raw`` comes from ``base``
    or the ``stored`` edit, never from the client.
    """
    if len(items) > max(MAX_CUES, len(base)):
        raise InvalidEdit(f"more than {MAX_CUES} cues")
    by_id = {c["id"]: c for c in base}
    raw_by_id = {c["id"]: c["raw"] for c in (*stored, *base)}
    end_ms = _end_ms(duration_s)
    out: dict[str, Item] = {}
    for item in items:
        cid = item.get("id")
        if not isinstance(cid, str) or not cid:
            raise InvalidEdit("a cue has no id")
        _name(cid, "cue id")
        if cid in out:
            raise InvalidEdit(f"cue {cid} is there twice")
        old = by_id.get(cid)
        if old is not None and all(item.get(k) == v for k, v in old.items() if k != "raw"):
            out[cid] = old
        elif old is not None and old["readonly"]:
            raise InvalidEdit(f"cue {cid} is read-only and was changed")
        else:
            out[cid] = _new_cue(item, raw_by_id.get(cid, {}), end_ms)
    for cid, old in by_id.items():
        if old["readonly"] and cid not in out:
            raise InvalidEdit(f"cue {cid} is read-only and is missing")
    slots: dict[int, Item] = {}
    for cue in out.values():
        other = slots.setdefault(cue["slot"], cue)
        if cue["slot"] < 0 or other is cue:
            continue
        if by_id.get(cue["id"]) is not cue or by_id.get(other["id"]) is not other:
            raise InvalidEdit(f"hot cue {'ABCDEFGH'[cue['slot']]} is used twice")
    return _sorted_cues(out.values())


def clean_beats(
    beats: Sequence[Mapping[str, Any]], base: Sequence[Item], duration_s: float
) -> list[Item]:
    """Validate the client's beats. Beats (and neighbours) taken from ``base`` always pass."""

    def key(b: Item) -> tuple[int, int, int]:
        return b["time_ms"], b["bpm_x100"], b["beat"]

    if len(beats) > max(MAX_BEATS, len(base)):
        raise InvalidEdit(f"more than {MAX_BEATS} beats")
    base_keys = [key(b) for b in base]
    known = set(base_keys)
    known_pairs = set(pairwise(base_keys))
    end_ms = _end_ms(duration_s)
    out: list[Item] = []
    prev: tuple[int, int, int] | None = None
    for i, raw in enumerate(beats, 1):
        what = f"beat {i}"
        beat = {
            "time_ms": _number(raw.get("time_ms"), f"{what}: time"),
            "bpm_x100": _number(raw.get("bpm_x100"), f"{what}: tempo"),
            "beat": _number(raw.get("beat"), f"{what}: number"),
        }
        cur = key(beat)
        if cur not in known:
            if not 1 <= beat["beat"] <= 4:
                raise InvalidEdit(f"{what}: number is not 1-4")
            if not 1 <= beat["bpm_x100"] <= MAX_BPM_X100:
                raise InvalidEdit(f"{what}: tempo is out of range")
            if beat["time_ms"] < 0:
                raise InvalidEdit(f"{what} is before the track")
            if end_ms is not None and beat["time_ms"] > end_ms:
                raise InvalidEdit(f"{what} is behind the end of the track")
        if prev is not None and cur[0] <= prev[0] and (prev, cur) not in known_pairs:
            raise InvalidEdit(f"{what} is not after the beat before it")
        out.append(beat)
        prev = cur
    return out
