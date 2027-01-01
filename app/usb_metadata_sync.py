"""USB metadata sync modes: smart, manual PC is Main / USB is Main, category choice.

Plan first, write second. Per track and category the plan compares three values:
the library's (PC), the stick's (`exportLibrary.db` rows, stick ANLZ files) and the
baseline — the agreed value after the last sync, kept on the stick in
`PIONEER/.lms-metadata-sync.json` (precedent: `PIONEER/Artwork/.lms-artwork.json`).
A normal sync (audio copy) writes every row from the library, so it records a fresh
baseline at its end (`seed`), from the library as its writers started (`WriteStart`).

* manual + PC is Main  — ticked categories go PC -> stick; the stick keeps its own
  value of every unticked category (row overlay, ANLZ tags kept from its old file);
* manual + USB is Main — ticked row categories go stick -> master.db, the stick is
  not written. Hot cues, memory cues and the beat grid cannot: rbox 0.1.7 MasterDb
  has no cue writer (registry `rekordbox-cue-beatgrid-write`);
* smart — the side that changed since the baseline wins. Both changed: conflict,
  the newer side wins — the master.db row's `updated_at` against the last time
  something other than this app wrote the stick database. Beat grid: the mtimes of
  both ANLZ files. Cues: the library's newest cue edit against the mtime of the stick
  file, because a cue edit does not touch the library's ANLZ. A library that dates no
  cue (XML) wins a cue conflict, also over cues edited on a player.
  No baseline value: conflict, the library wins only when its row is the
  newer one; else both sides keep their value (the stick's time covers every row,
  so it proves nothing about one value). A stick-side ANLZ change is kept on the
  stick and reported, never pulled.

The row BPM belongs to the beat grid: it goes and stays with it.

Nothing differs -> nothing is written: not master.db, not the stick, not the
baseline. Whether the stick files are behind is judged by everything the writers
emit, not only by the six categories: a digest of each track's other fields and its
PC analysis files, export.pdb / rekordbox.xml as the last write left them, and the
format this app wrote rekordbox.xml in (`XML_FORMAT`: an older one is renewed once). Stick
-> PC writes need live mode and a closed Rekordbox, take a master.db snapshot set
first (`.mdsyncbak-`, newest 5 kept) and run inside one `db_lock()`; a write that
fails sets the rows written so far back.

Stick truth is `exportLibrary.db`. `export.pdb` is rebuilt from it and
`rekordbox.xml` from master.db plus the overlay; neither is read. USB is Main writes
no stick file, so after a pull those two lag behind exportLibrary.db until the next
run that writes the stick (baseline `legacy_stale` makes that run rewrite).
"""

from __future__ import annotations

import gc
import hashlib
import json
import logging
import os
from collections import Counter
from collections.abc import Callable, Collection, Generator, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .anlz_cue_patch import _walk_tags
from .anlz_usb_export import TagKey, _read_source, tag_key
from .usb_cues import EMPTY_CUE_TAGS, TrackCues, apply_cues, failed_load_warning, track_cues
from .usb_history import rooted_key
from .usb_one_library import _color_id, left_reasons

logger = logging.getLogger(__name__)

MODE_SMART = "smart"
MODE_MANUAL = "manual"
MAIN_PC = "pc"
MAIN_USB = "usb"

# Panel ids. `tags` is the comment field ("Tags & Comments" in the panel).
CAT_RATINGS = "ratings"
CAT_COLOR = "color"
CAT_TAGS = "tags"
CAT_HOT_CUES = "hot_cues"
CAT_MEMORY_CUES = "memory_cues"
CAT_BEAT_GRIDS = "beat_grids"
ROW_CATEGORIES = (CAT_RATINGS, CAT_COLOR, CAT_TAGS)
ANLZ_CATEGORIES = (CAT_HOT_CUES, CAT_MEMORY_CUES, CAT_BEAT_GRIDS)
CATEGORIES = ROW_CATEGORIES + ANLZ_CATEGORIES
# Accepted and ignored: play counts have their own panel (registry usb-playcount-sync).
IGNORED_CATEGORIES = frozenset({"play_counts"})

# Row category -> (LibrarySource track key, master.db write key).
_ROW_FIELDS = {
    CAT_RATINGS: ("rating", "Rating"),
    CAT_COLOR: ("color_id", "ColorID"),
    CAT_TAGS: ("comment", "Comment"),
}
# rekordbox.xml attribute the legacy writer takes from the overlay.
XML_OVERLAY_ATTRS = {"rating": "Rating", "comment": "Comments"}

# ANLZ category -> tags (magic, PCOB/PCO2 list type). They ride byte-for-byte from the
# PC file onto the stick (`anlz_usb_export`), so digests compare across the two sides.
_ANLZ_TAGS: dict[str, tuple[TagKey, ...]] = {
    CAT_BEAT_GRIDS: ((b"PQTZ", None), (b"PQT2", None)),
    CAT_HOT_CUES: ((b"PCOB", 1), (b"PCO2", 1)),
    CAT_MEMORY_CUES: ((b"PCOB", 0), (b"PCO2", 0)),
}
_ANLZ_READ = (".DAT", ".EXT")
_ANLZ_STAT = (".DAT", ".EXT", ".2EX")

BASELINE_NAME = ".lms-metadata-sync.json"
# 2: beat-grid value carries the row BPM; writer digests and stick file states.
BASELINE_VERSION = 2
# What the rekordbox.xml writers (usb_manager) emit; kept in the baseline as `xml_format`,
# missing = older. Raise it when their values change: every stick that gets a rekordbox.xml
# and has a lower number is then rewritten once.
# `BASELINE_VERSION` cannot say that, another one drops the values agreed so far.
# 1: Rating 51 per star, genre name, Colour.
XML_FORMAT = 1
BACKUP_MARKER = ".mdsyncbak-"
BACKUP_KEEP = 5
CONFLICT_DETAIL_CAP = 200

TO_STICK = "to_stick"
TO_PC = "to_pc"
KEEP_STICK = "keep_stick"

# Stick files a rewrite rebuilds, relative to PIONEER/.
STICK_DB = "rekordbox/exportLibrary.db"
LEGACY_PDB = "rekordbox/export.pdb"
LEGACY_XML = "rekordbox.xml"

# What the OneLibrary writer takes from a library track besides the six categories
# (`OneLibraryUsbWriter.sync`); rekordbox.xml takes a subset. Any change needs a rewrite.
_WRITER_FIELDS = (
    "title",
    "artist",
    "album",
    "genre",
    "key",
    "label",
    "bpm",
    "duration_ms",
    "release_year",
    "bitrate",
    "path",
    "artwork",
)

CODE_REKORDBOX_RUNNING = "rekordbox_running"
CODE_NEEDS_LIVE = "needs_live"


class OptionsError(ValueError):
    """Unknown mode, main source or category."""


class RekordboxRunningError(RuntimeError):
    """Rekordbox holds master.db open; nothing was written."""


@dataclass(frozen=True)
class SyncOptions:
    """What one metadata sync does. Defaults = the PC -> stick sync of PR #119."""

    mode: str = MODE_MANUAL
    main: str = MAIN_PC
    categories: frozenset[str] = frozenset(CATEGORIES)
    dry_run: bool = False

    @classmethod
    def parse(
        cls,
        mode: str | None = None,
        main: str | None = None,
        categories: Iterable[str] | None = None,
        dry_run: bool | None = False,
    ) -> SyncOptions:
        """Validated options; None = default. Raises OptionsError."""
        mode_v = (mode or MODE_MANUAL).strip().lower()
        main_v = (main or MAIN_PC).strip().lower()
        if mode_v not in (MODE_SMART, MODE_MANUAL):
            raise OptionsError(f"unknown metadata sync mode {mode!r}")
        if main_v not in (MAIN_PC, MAIN_USB):
            raise OptionsError(f"unknown main source {main!r}")
        cats = set(CATEGORIES if categories is None else categories)
        unknown = cats - set(CATEGORIES) - IGNORED_CATEGORIES
        if unknown:
            raise OptionsError(f"unknown metadata categories: {', '.join(sorted(unknown))}")
        return cls(mode_v, main_v, frozenset(cats & set(CATEGORIES)), bool(dry_run))

    @property
    def usb_main(self) -> bool:
        return self.mode == MODE_MANUAL and self.main == MAIN_USB

    @property
    def may_write_pc(self) -> bool:
        return self.mode == MODE_SMART or self.usb_main

    @property
    def writes_stick(self) -> bool:
        return not self.usb_main

    @property
    def is_default(self) -> bool:
        return (
            self.mode == MODE_MANUAL
            and self.main == MAIN_PC
            and self.categories == frozenset(CATEGORIES)
        )

    def active_categories(self) -> tuple[str, ...]:
        """Ticked categories in panel order, minus what this direction cannot carry."""
        cats = [c for c in CATEGORIES if c in self.categories]
        if self.usb_main:
            cats = [c for c in cats if c in ROW_CATEGORIES]
        return tuple(cats)

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "main": self.main,
            "categories": [c for c in CATEGORIES if c in self.categories],
        }


# ─── values ──────────────────────────────────────────────────────────────


def row_values(rating: Any, color: Any, comment: Any) -> dict[str, Any]:
    """Row categories as the stick stores them — the OneLibrary writer's own rules."""
    try:
        stars = max(0, min(5, int(rating or 0)))
    except (TypeError, ValueError):
        stars = 0
    return {CAT_RATINGS: stars, CAT_COLOR: _color_id(color), CAT_TAGS: str(comment or "")}


def _track_row_values(track: dict) -> dict[str, Any]:
    return row_values(track.get("rating"), track.get("color_id"), track.get("comment"))


def bpm_x100(bpm: Any) -> int:
    """Row BPM as the stick stores it — the OneLibrary writer's own rule (round, x100)."""
    try:
        return round(float(bpm or 0) * 100)
    except (TypeError, ValueError):
        return 0


def writer_fields(track: dict) -> list[Any]:
    """What the stick writers take from a library track outside the six categories."""
    return [track.get(k) for k in _WRITER_FIELDS]


def writer_digest(track: dict, anlz_sig: str = "", fields: list[Any] | None = None) -> str:
    """Digest of `writer_fields` plus the state of the track's PC analysis files.

    Waveforms ride along with those files. `fields`: the values as a `WriteStart`
    took them (default: the track's own)."""
    raw = json.dumps([writer_fields(track) if fields is None else fields, anlz_sig], default=str)
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def _file_sig(path: Path) -> str | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return f"{st.st_size}:{st.st_mtime_ns}"


def stick_file_sigs(pioneer: Path) -> dict[str, str | None]:
    """`size:mtime_ns` of the stick files a rewrite rebuilds, None = missing.

    The database's WAL counts: a CDJ or Rekordbox write may sit there.
    """
    out = {name: _file_sig(pioneer / name) for name in (STICK_DB, LEGACY_PDB, LEGACY_XML)}
    db = pioneer / STICK_DB
    wal = _file_sig(db.with_name(db.name + "-wal"))
    if out[STICK_DB] and wal:
        out[STICK_DB] = f"{out[STICK_DB]}|wal:{wal}"
    return out


@dataclass(frozen=True)
class WriteStart:
    """Stick file states and library writer inputs, taken just before the writers run.

    For a sync that writes every row from the library (normal sync, full rewrite).
    `fields`: each track's `writer_fields` (None: unread). The writers take their
    track list when they start and run for minutes; `seed` digests these fields, so
    an edit made meanwhile still counts as a change on the next run."""

    files: dict[str, str | None]
    fields: dict[str, list[Any]] | None

    @classmethod
    def take(cls, pioneer: Path, tracks: Callable[[], Iterable[dict]]) -> WriteStart:
        """`tracks` yields the library tracks the writers read (`LibrarySource.iter_tracks`)."""
        fields: dict[str, list[Any]] | None
        try:
            fields = {str(t.get("id")): writer_fields(t) for t in tracks()}
        except Exception as exc:  # rbox / a library not loaded: no common base type
            logger.warning("usb_metadata_sync: library not read before the writers (%s)", exc)
            fields = None
        return cls(stick_file_sigs(pioneer), fields)


def _key_text(key: TagKey) -> str:
    magic, cue_type = key
    return f"{magic.decode('ascii', 'replace')}/{'' if cue_type is None else cue_type}"


def category_tags(files: dict[str, bytes], category: str) -> dict[str, dict[TagKey, bytes]]:
    """`{suffix: {tag key: tag bytes}}` of one ANLZ category, first tag per key."""
    wanted = set(_ANLZ_TAGS[category])
    out: dict[str, dict[TagKey, bytes]] = {}
    for suffix in _ANLZ_READ:
        data = files.get(suffix)
        if not data:
            continue
        tags, _end = _walk_tags(data)
        for magic, start, total_len in tags:
            key = tag_key(data, magic, start, total_len)
            if key in wanted:
                out.setdefault(suffix, {}).setdefault(key, data[start : start + total_len])
    return out


def category_digest(files: dict[str, bytes], category: str) -> str:
    """Short digest of one ANLZ category's tags (equal bytes -> equal digest)."""
    h = hashlib.sha1(category.encode())
    for suffix, tags in sorted(category_tags(files, category).items()):
        for key in sorted(tags, key=_key_text):
            h.update(f"{suffix}:{_key_text(key)}".encode())
            h.update(tags[key])
    return h.hexdigest()[:16]


EMPTY_DIGESTS = {c: category_digest({}, c) for c in ANLZ_CATEGORIES}
CUE_CATEGORIES = (CAT_HOT_CUES, CAT_MEMORY_CUES)


def _no_cue_digests(category: str) -> frozenset[str]:
    """Digests of a stick trio without one cue: empty lists in both files, only in the
    `.DAT` (no `.EXT`, or one without lists), or no list at all."""
    files = {
        s: bytes(4) + b"\0\0\0\x1c" + bytes(20) + b"".join(t.values())
        for s, t in EMPTY_CUE_TAGS.items()
    }
    subsets = (files, {".DAT": files[".DAT"]}, {})
    return frozenset(category_digest(f, category) for f in subsets)


def anlz_values(digests: dict[str, str], bpm: int) -> dict[str, str]:
    """ANLZ category values of one side. The row BPM (x100) rides with the beat grid:
    a grid kept on the stick keeps its BPM, a grid sent to it takes the PC's along."""
    out = {c: digests[c] for c in ANLZ_CATEGORIES}
    out[CAT_BEAT_GRIDS] = f"{digests[CAT_BEAT_GRIDS]}@{bpm}"
    return out


def _stat_sig(dat: Path) -> tuple[str, float]:
    """`(signature, newest mtime)` of a trio — size + mtime of each file present."""
    parts: list[str] = []
    newest = 0.0
    for suffix in _ANLZ_STAT:
        path = dat.with_suffix(suffix)
        try:
            st = path.stat()
        except OSError:
            continue
        parts.append(f"{suffix}:{st.st_mtime_ns}:{st.st_size}")
        newest = max(newest, st.st_mtime)
    return "|".join(parts), newest


@dataclass
class AnlzSide:
    """One side's ANLZ state for one track."""

    dat: Path
    sig: str
    mtime: float
    digests: dict[str, str]

    def cache(self) -> dict[str, Any]:
        return {"sig": self.sig, "digests": dict(self.digests)}

    def kept_tags(self, categories: Iterable[str]) -> dict[str, dict[TagKey, bytes]]:
        """The tags of `categories` read fresh from this side's files, per suffix."""
        files = _read_source(self.dat)
        out: dict[str, dict[TagKey, bytes]] = {}
        for cat in categories:
            for suffix, tags in category_tags(files, cat).items():
                out.setdefault(suffix, {}).update(tags)
        return out


def _same_but_cues(cached: dict | None, stat_sig: str) -> str | None:
    """The cached signature when only its cue part may differ from `stat_sig`."""
    old = str((cached or {}).get("sig") or "")
    return old if old == stat_sig or old.startswith(f"{stat_sig}|cues:") else None


def load_anlz(
    candidates: Iterable[Path], cached: dict | None = None, cues: TrackCues | None = None
) -> AnlzSide | None:
    """First candidate `.DAT` whose trio validates (the writer's own pick), digested.

    `cached` (`{"sig", "digests"}` from the baseline) is reused when the files carry
    the same size + mtime, so an unchanged library is not re-read on every sync.

    `cues` (PC side): the library's cues replace the files' lists as in the export, and
    are part of the signature, so a cue edit alone counts as a change. Cues that could
    not be loaded leave the cached state as it is.
    """
    for dat in candidates:
        sig, mtime = _stat_sig(dat)
        if not sig:
            continue
        if cues is not None and cues.sig:
            old = None if cues.known else _same_but_cues(cached, sig)
            sig = old or f"{sig}|{cues.sig}"
        if (
            cached
            and cached.get("sig") == sig
            and set(cached.get("digests", {})) >= set(ANLZ_CATEGORIES)
        ):
            return AnlzSide(dat, sig, mtime, dict(cached["digests"]))
        files = _read_source(dat)
        if files:
            if cues is not None:
                files = apply_cues(files, cues.tags)
            return AnlzSide(
                dat, sig, mtime, {c: category_digest(files, c) for c in ANLZ_CATEGORIES}
            )
    return None


def _cues_newer(cues: TrackCues, pc: AnlzSide, stick: AnlzSide) -> bool | None:
    """Is the library's cue state newer than the stick's? None: the library has no time.

    A track without library cues takes its lists from the PC file, so that file's age
    counts too; the edit time is then the one of the deletion.
    """
    if not cues.tags:
        return max(pc.mtime, cues.time or 0.0) > stick.mtime
    return None if cues.time is None else cues.time > stick.mtime


def pc_anlz_candidates(track: dict, source: Any) -> list[Path]:
    """The `.DAT` files the OneLibrary writer would try, minus its analysis fallback."""
    out: list[Path] = []
    lookup = getattr(source, "get_rekordbox_anlz_dat", None)
    if lookup is not None:
        try:
            dat = lookup(track)
        except Exception as exc:  # rbox raises its own types
            logger.warning("usb_metadata_sync: ANLZ lookup failed for %s: %s", track.get("id"), exc)
            dat = None
        if dat is not None:
            out.append(Path(dat))
    sidecar = getattr(source, "get_anlz_sidecar_dir", None)
    if sidecar is not None:
        try:
            folder = sidecar(track)
        except (OSError, ValueError) as exc:
            logger.debug(
                "usb_metadata_sync: sidecar lookup failed for %s: %s", track.get("id"), exc
            )
            folder = None
        if folder and Path(folder).exists():
            out.append(Path(folder) / "ANLZ0000.DAT")
    return out


# ─── stick side ──────────────────────────────────────────────────────────


@dataclass
class StickRow:
    id: int
    path: str
    file_name: str
    title: str
    values: dict[str, Any]
    anlz_dat: str
    bpm: int = 0  # bpmx100


def read_stick_rows(db_path: Path) -> list[StickRow]:
    """Track rows of a stick's `exportLibrary.db` (rbox; the file is SQLCipher).

    The handle is dropped before returning so a rewrite can replace the file.
    """
    import rbox

    onedb = None
    try:
        onedb = rbox.OneLibrary(str(db_path))
        rows: list[StickRow] = []
        for c in onedb.get_contents():
            rows.append(
                StickRow(
                    id=int(c.id),
                    path=c.path or "",
                    file_name=c.file_name or "",
                    title=c.title or "",
                    values=row_values(c.rating, c.color_id, c.dj_comment),
                    anlz_dat=c.analysis_data_file_path or "",
                    bpm=int(c.bpmx100 or 0),
                )
            )
        return rows
    finally:
        del onedb
        gc.collect()


def match_rows(
    tracks: list[dict],
    rows: list[StickRow],
    planned: dict[str, str],
    remembered: dict[str, str],
    name_needs_title: bool = False,
    path_only: Collection[str] = (),
) -> dict[str, StickRow]:
    """PC track id -> its stick row. One row per track.

    Order: the path the baseline remembers (survives an artist rename on the PC),
    the path the writer would give the track now, the PC file name when exactly one
    unclaimed row carries it (`name_needs_title`: and the track's title as well), but
    never for the ids in `path_only`: another library track has the same file name.
    """
    by_path: dict[str, list[StickRow]] = {}
    by_name: dict[str, list[StickRow]] = {}
    for row in rows:
        by_path.setdefault(rooted_key(row.path), []).append(row)
        if row.file_name:
            by_name.setdefault(row.file_name.casefold(), []).append(row)
    taken: set[int] = set()
    out: dict[str, StickRow] = {}

    def claim(candidates: list[StickRow] | None) -> StickRow | None:
        for row in candidates or []:
            if row.id not in taken:
                taken.add(row.id)
                return row
        return None

    for paths in (remembered, planned):
        for t in tracks:
            tid = str(t["id"])
            if tid in out or not paths.get(tid):
                continue
            hit = claim(by_path.get(rooted_key(paths[tid])))
            if hit is not None:
                out[tid] = hit
    for t in tracks:
        tid = str(t["id"])
        name = Path(t.get("path") or "").name.casefold()
        if tid in out or not name or tid in path_only:
            continue
        free = [r for r in by_name.get(name, []) if r.id not in taken]
        if name_needs_title:
            title = str(t.get("title") or "").strip().casefold()
            free = [r for r in free if r.title.strip().casefold() == title]
        if len(free) == 1:
            taken.add(free[0].id)
            out[tid] = free[0]
    return out


# ─── baseline ────────────────────────────────────────────────────────────


def library_key(path: Any) -> str:
    """Stable, non-identifying id of the library a baseline belongs to."""
    try:
        text = str(Path(str(path)).resolve())
    except (OSError, ValueError):
        text = str(path)
    return hashlib.sha1(text.casefold().encode()).hexdigest()[:16]


def load_baseline(path: Path, library: str) -> tuple[dict[str, Any], str]:
    """`(baseline, state)`; state none | ok | other_library | unreadable."""
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}, "none"
    except OSError as exc:
        logger.warning("usb_metadata_sync: baseline unreadable (%s)", exc)
        return {}, "unreadable"
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        logger.warning("usb_metadata_sync: baseline is not JSON (%s)", exc)
        return {}, "unreadable"
    if not isinstance(data, dict) or data.get("version") != BASELINE_VERSION:
        return {}, "unreadable"
    if data.get("library") != library:
        return {}, "other_library"
    return data, "ok"


def _baseline_body(data: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in data.items() if k != "saved_at"}


def _xml_format(baseline: dict[str, Any]) -> int:
    """Highest `XML_FORMAT` recorded for the stick's rekordbox.xml; 0 = before it was kept."""
    value = baseline.get("xml_format")
    return value if type(value) is int else 0


def save_baseline(path: Path, data: dict[str, Any]) -> bool:
    """Write `data` atomically; False (no write) when the file already says the same."""
    old, _state = load_baseline(path, data.get("library", ""))
    if old and _baseline_body(old) == _baseline_body(data):
        return False
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)
    return True


# ─── plan ────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Decision:
    direction: str | None
    conflict: bool = False
    reason: str = ""
    winner: str = ""


def decide(
    options: SyncOptions,
    category: str,
    pc: Any,
    stick: Any,
    base: Any,
    has_base: bool,
    pc_newer: bool | None,
) -> Decision:
    """Where one value goes. `pc_newer` None (unknown) lets the PC win a conflict.

    Without a baseline value nothing says the stick changed this value: the stick's
    time covers the whole database. A stick that looks newer then keeps its value and
    the library keeps its own (KEEP_STICK): smart never pulls on that alone.
    """
    if pc == stick:
        return Decision(None)
    if options.mode == MODE_MANUAL:
        if options.main == MAIN_PC:
            return Decision(TO_STICK, reason="pc_main", winner="pc")
        return Decision(TO_PC, reason="usb_main", winner="stick")
    pull = TO_PC if category in ROW_CATEGORIES else KEEP_STICK
    if has_base:
        if pc == base:
            return Decision(pull, reason="stick_changed", winner="stick")
        if stick == base:
            return Decision(TO_STICK, reason="pc_changed", winner="pc")
        reason = "both_changed"
    else:
        reason = "no_baseline"
        pull = KEEP_STICK
    if pc_newer is False:
        return Decision(pull, conflict=True, reason=reason, winner="stick")
    return Decision(TO_STICK, conflict=True, reason=reason, winner="pc")


@dataclass
class TrackPlan:
    pc_id: str
    title: str
    track: dict
    planned: str
    row: StickRow
    pc_values: dict[str, Any]
    stick_values: dict[str, Any]
    base_entry: dict[str, Any]
    usn: int | None
    pc_time: float | None
    pc_anlz: AnlzSide | None
    stick_anlz: AnlzSide | None
    writer: str = ""  # writer_digest of the library track
    decisions: dict[str, Decision] = field(default_factory=dict)

    @property
    def base_values(self) -> dict[str, Any]:
        return self.base_entry.get("values", {})

    def final_value(self, category: str) -> Any:
        """The value both sides hold after a decided sync. KEEP_STICK has none: the
        sides differ, the baseline keeps its old value (`_new_baseline`)."""
        d = self.decisions.get(category)
        if d is not None and d.direction == TO_PC:
            return self.stick_values.get(category)
        return self.pc_values.get(category)

    def stick_target(self, category: str) -> Any:
        """What the stick holds after a rewrite."""
        d = self.decisions.get(category)
        if d is not None and d.direction in (None, TO_STICK):
            return self.pc_values.get(category)
        return self.stick_values.get(category)

    def kept_anlz(self) -> list[str]:
        """ANLZ categories whose stick tags a rewrite keeps (not synced, or stick-side change)."""
        if self.pc_anlz is None or self.stick_anlz is None:
            return []
        out = []
        for cat in ANLZ_CATEGORIES:
            d = self.decisions.get(cat)
            if d is not None and d.direction in (None, TO_STICK):
                continue
            if self.stick_anlz.digests[cat] != self.pc_anlz.digests[cat]:
                out.append(cat)
        return out


@dataclass
class Plan:
    options: SyncOptions
    tracks: list[TrackPlan]
    not_on_stick: int
    stick_rows_left_out: int
    would_add: int
    baseline_state: str
    playlists_sig: str
    skipped: dict[str, str] = field(default_factory=dict)
    rewrite_reasons: list[str] = field(default_factory=list)
    # export.pdb / rekordbox.xml still hold values the last USB-is-Main run took from
    # exportLibrary.db into the library (that run does not write the stick).
    legacy_stale: bool = False
    # stick_file_sigs() when the plan was made; the legacy files a rewrite with this
    # run's library types rebuilds, and what the baseline says the last write left.
    stick_files: dict[str, str | None] = field(default_factory=dict)
    legacy_expected: tuple[str, ...] = ()
    legacy_dropped: tuple[str, ...] = ()  # deleted by that rewrite (setting off)
    base_legacy: dict[str, str] = field(default_factory=dict)
    # Last time something other than this app wrote the stick database (0 = never
    # since it was rebuilt from the library).
    stick_time: float = 0.0
    cues_unknown: int = 0  # matched tracks whose library cues could not be loaded
    cues_kept: int = 0  # those of them with at least one cue on the stick

    @property
    def cue_warnings(self) -> list[str]:
        """For a sync of the cues, or one that rewrites the ANLZ files all the same."""
        concerned = self.rewrite_reasons or set(CUE_CATEGORIES) & set(
            self.options.active_categories()
        )
        if not (self.cues_unknown and concerned):
            return []
        return [failed_load_warning(self.cues_unknown, self.cues_kept)]

    def count(self, direction: str) -> dict[str, int]:
        out: dict[str, int] = {}
        for tp in self.tracks:
            for cat, d in tp.decisions.items():
                if d.direction == direction:
                    out[cat] = out.get(cat, 0) + 1
        return out

    def conflicts(self) -> list[tuple[TrackPlan, str, Decision]]:
        return [(tp, cat, d) for tp in self.tracks for cat, d in tp.decisions.items() if d.conflict]

    def alike(self) -> int:
        """Values both sides now hold that differ from the baseline. The last stick write
        put the baseline value into export.pdb / rekordbox.xml, so those lag (a pull whose
        stick rewrite failed, or the same edit made on both sides)."""
        return sum(
            1
            for tp in self.tracks
            for cat, base in tp.base_values.items()
            if cat in tp.pc_values and tp.pc_values[cat] == tp.stick_values.get(cat) != base
        )

    def pc_updates(self) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
        """`({track id: master.db updates}, {track id: the values before})` for TO_PC."""
        new: dict[str, dict[str, Any]] = {}
        old: dict[str, dict[str, Any]] = {}
        for tp in self.tracks:
            for cat, d in tp.decisions.items():
                if d.direction == TO_PC and cat in _ROW_FIELDS:
                    key = _ROW_FIELDS[cat][1]
                    new.setdefault(tp.pc_id, {})[key] = tp.stick_values[cat]
                    old.setdefault(tp.pc_id, {})[key] = tp.pc_values[cat]
        return new, old

    def overlay(self) -> dict[str, dict[str, Any]]:
        """Row values a rewrite takes from the stick instead of the library.

        Unticked categories and values the stick keeps (KEEP_STICK). The row BPM stays
        whenever the stick keeps its beat grid.
        """
        grids_synced = CAT_BEAT_GRIDS in self.options.active_categories()
        out: dict[str, dict[str, Any]] = {}
        for tp in self.tracks:
            extra: dict[str, Any] = {}
            for cat in ROW_CATEGORIES:
                d = tp.decisions.get(cat)
                if d is not None and d.direction != KEEP_STICK:
                    continue  # pushed, agreed, or already written into the library
                if tp.stick_values[cat] != tp.pc_values[cat]:
                    extra[_ROW_FIELDS[cat][0]] = tp.stick_values[cat]
            grid = tp.decisions.get(CAT_BEAT_GRIDS)
            keep_bpm = not grids_synced or (grid is not None and grid.direction == KEEP_STICK)
            if keep_bpm and tp.row.bpm != bpm_x100(tp.track.get("bpm")):
                extra["bpm"] = tp.row.bpm / 100
            if extra:
                out[tp.pc_id] = extra
        return out

    def anlz_keep(self) -> dict[str, dict[str, dict[TagKey, bytes]]]:
        """Per track: the stick's own ANLZ tags a rewrite puts back (read fresh)."""
        out: dict[str, dict[str, dict[TagKey, bytes]]] = {}
        for tp in self.tracks:
            keep = tp.kept_anlz()
            if keep and tp.stick_anlz is not None:
                tags = tp.stick_anlz.kept_tags(keep)
                if tags:
                    out[tp.pc_id] = tags
        return out

    def summary(self) -> dict[str, Any]:
        details = []
        for tp, cat, d in self.conflicts()[:CONFLICT_DETAIL_CAP]:
            row_cat = cat in ROW_CATEGORIES
            details.append(
                {
                    "track_id": tp.pc_id,
                    "title": tp.title,
                    "category": cat,
                    "pc": tp.pc_values.get(cat) if row_cat else None,
                    "stick": tp.stick_values.get(cat) if row_cat else None,
                    "winner": d.winner,
                    "reason": d.reason,
                }
            )
        return {
            **self.options.to_dict(),
            "dry_run": self.options.dry_run,
            "tracks_matched": len(self.tracks),
            "not_on_stick": self.not_on_stick,
            "stick_rows_left_out": self.stick_rows_left_out,
            "to_stick": self.count(TO_STICK),
            "to_pc": self.count(TO_PC),
            "kept_on_stick": self.count(KEEP_STICK),
            "conflicts": len(self.conflicts()),
            "conflict_details": details,
            "skipped_categories": dict(self.skipped),
            "baseline": self.baseline_state,
            "rewrite": bool(self.rewrite_reasons) and self.options.writes_stick,
            "rewrite_reasons": list(self.rewrite_reasons),
        }


def playlists_signature(source: Any, playlist_ids: list[str]) -> str:
    """Digest of the playlist tree the stick gets: what `_write_playlists` writes, in order."""
    from .usb_manager import _is_excluded_playlist

    playlists = [p for p in source.iter_playlists() if not _is_excluded_playlist(p.get("name", ""))]
    if playlist_ids:
        by_id = {str(p.get("id")): p for p in playlists}
        keep: set[str] = set()
        for pid in playlist_ids:
            cur = str(pid)
            while cur in by_id and cur not in keep:
                keep.add(cur)
                cur = str(by_id[cur].get("parent_id") or "")
        playlists = [p for p in playlists if str(p.get("id")) in keep]
    h = hashlib.sha1()
    for p in playlists:
        h.update(
            json.dumps(
                [
                    str(p.get("id")),
                    p.get("name") or "",
                    str(p.get("parent_id") or ""),
                    str(p.get("type") or ""),
                    [str(t) for t in p.get("track_ids") or []],
                ]
            ).encode()
        )
    return h.hexdigest()[:16]


def _rekordbox_running() -> bool:
    """Process check like the routes' guard. No rbox / failed scan -> False (fails open)."""
    try:
        import rbox
    except ImportError:
        return False
    try:
        return bool(rbox.is_rekordbox_running())
    except Exception as exc:  # compiled extension: the raised type is not contractual
        logger.warning("usb_metadata_sync: is_rekordbox_running() failed err=%s", exc)
        return False


def _timestamp(value: Any) -> float | None:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.timestamp()
    return None


def _db_mtime(path: Path) -> float:
    """Newest mtime of a SQLite file and its WAL (a CDJ / Rekordbox write may sit in either)."""
    newest = path.stat().st_mtime
    wal = path.with_name(path.name + "-wal")
    try:
        newest = max(newest, wal.stat().st_mtime)
    except OSError:
        pass
    return newest


class OverlaySource:
    """A LibrarySource whose track dicts carry per-track overrides."""

    def __init__(self, inner: Any, overlay: dict[str, dict[str, Any]]) -> None:
        self._inner = inner
        self._overlay = overlay
        self.mode = getattr(inner, "mode", "")

    def _apply(self, track: dict) -> dict:
        extra = self._overlay.get(str(track.get("id")))
        return {**track, **extra} if extra else track

    def iter_tracks(self) -> Iterable[dict]:
        for track in self._inner.iter_tracks():
            yield self._apply(track)

    def get_track(self, tid: Any) -> dict | None:
        track = self._inner.get_track(tid)
        return self._apply(track) if track else track

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class PlanError(RuntimeError):
    """The stick or the library could not be read."""


class LibraryWriteError(RuntimeError):
    """A master.db write failed; the message says what was set back."""


def _error(message: str, code: str = "") -> dict[str, Any]:
    event: dict[str, Any] = {"stage": "error", "message": message, "progress": -1}
    if code:
        event["code"] = code
    return event


def _total(counts: dict[str, int]) -> int:
    return sum(counts.values())


def _library_moved(tp: TrackPlan, entry: dict[str, Any]) -> bool:
    """The library side of a track changed since the stick was last written from it.

    The digest sees every field the writers emit (an artist / genre / album edit bumps
    no `rb_local_usn`; an XML library has none). The usn adds master.db edits the
    in-memory cache has not seen yet (rekordbox.xml reads master.db itself).
    """
    if entry.get("writer") != tp.writer:
        return True
    old = entry.get("usn")
    return old is not None and tp.usn is not None and old != tp.usn


NO_CUE_WRITER = "stick -> PC not possible: writing cues / beat grids into Rekordbox is not built"


class MetadataSync:
    """One metadata sync of one stick: plan, then the writes the plan needs."""

    def __init__(
        self,
        engine: Any,
        profile: dict,
        options: SyncOptions,
        library: Any = None,
        source: Any = None,
    ) -> None:
        self.engine = engine
        self.profile = profile
        self.options = options
        self._library = library
        self._source = source
        self.baseline_path = Path(engine.usb_pioneer) / BASELINE_NAME
        self.library_id = library_key(engine.local_path)
        self.writer_error = ""
        self.writer_warnings: list[str] = []  # play history not kept, foreign library, ...
        # The writers a rewrite runs (`run` / the caller of `seed` set them).
        self.library_types: list[str] = ["library_one", "library_legacy"]

    @property
    def library(self) -> Any:
        if self._library is None:
            from .database import db

            self._library = db
        return self._library

    @property
    def source(self) -> Any:
        if self._source is None:
            from .library_source import from_db

            self._source = from_db(self.library)
        return self._source

    # ── reading ──────────────────────────────────────────────────────────

    def _sync_set(self) -> list[dict]:
        """Library tracks the stick's writers cover: its playlists, else the collection."""
        tracks = list(self.source.iter_tracks())
        playlist_ids = list(self.profile.get("sync_playlists") or [])
        if not playlist_ids:
            return tracks
        wanted: set[str] = set()
        for pid in playlist_ids:
            try:
                wanted.update(str(t) for t in self.source.get_playlist_track_ids(pid))
            except Exception as exc:  # rbox raises its own types
                logger.warning("usb_metadata_sync: playlist %s unreadable: %s", pid, exc)
        return [t for t in tracks if str(t.get("id")) in wanted]

    def _planned_path(self, track: dict, shared: bool = False) -> str:
        """Where the writers put the track; `shared`: the path without its own suffix."""
        raw = track.get("path") or ""
        if not raw:
            return ""
        asked = (track.get("artist") or "", track.get("title") or "", Path(raw).name)
        if shared:
            dest = self.engine._raw_dest_path(*asked)
        else:
            dest = self.engine._track_dest(track["id"], *asked)
        try:
            rel = Path(dest).relative_to(self.engine.usb_root)
        except ValueError:
            return ""
        return "/" + rel.as_posix()

    def _row_paths(
        self, tracks: list[dict], rows: list[StickRow], planned: dict[str, str]
    ) -> dict[str, str]:
        """`planned`, but the plain path for same-named tracks that still share it.

        A stick from before they got files of their own has one row per track there:
        handed out in track order, as they were written.
        """
        shared = [t for t in tracks if self.engine.track_names.is_shared(t["id"])]
        if not shared:
            return planned
        at_path = Counter(rooted_key(r.path) for r in rows)
        plain = {str(t["id"]): self._planned_path(t, shared=True) for t in shared}
        return planned | {tid: p for tid, p in plain.items() if at_path[rooted_key(p)] > 1}

    def _match(
        self,
        tracks: list[dict],
        rows: list[StickRow],
        base_tracks: dict[str, dict],
        name_needs_title: bool = False,
    ) -> tuple[dict[str, str], dict[str, StickRow]]:
        """`(planned stick path, stick row)` per track id."""
        ids = {str(t["id"]) for t in tracks}
        self.engine.settle_track_names(self.source.iter_tracks(), planned=ids)
        planned = {str(t["id"]): self._planned_path(t) for t in tracks}
        remembered = {tid: e.get("path", "") for tid, e in base_tracks.items()}
        shared = {tid for tid in ids if self.engine.track_names.is_shared(tid)}
        lookup = self._row_paths(tracks, rows, planned)
        matched = match_rows(tracks, rows, lookup, remembered, name_needs_title, shared)
        return planned, matched

    def match_library(self, rows: list[StickRow]) -> dict[str, StickRow]:
        """Library track id -> its stick row, for callers that need no plan.

        The tracks of the sync set match as in `build_plan`, but a file name counts only
        with the same title: alone it hands them rows of tracks the library does not
        have (the set is the whole library for a stick without a playlist selection).
        The rest of the library may own what is left (a playlist taken out of the
        profile), by stick path only.
        """
        baseline, _state = load_baseline(self.baseline_path, self.library_id)
        base_tracks: dict[str, dict] = baseline.get("tracks", {}) if baseline else {}
        tracks = self._sync_set()
        matched = self._match(tracks, rows, base_tracks, name_needs_title=True)[1]
        done = {str(t["id"]) for t in tracks}
        rest = [t for t in self.source.iter_tracks() if str(t["id"]) not in done]
        if rest:
            taken = {r.id for r in matched.values()}
            planned = {str(t["id"]): self._planned_path(t) for t in rest}
            planned = self._row_paths(rest, rows, planned)
            remembered = {tid: e.get("path", "") for tid, e in base_tracks.items()}
            free = [r for r in rows if r.id not in taken]
            by_path_only = [{"id": t["id"]} for t in rest]
            matched |= match_rows(by_path_only, free, planned, remembered)
        return matched

    def _pc_row(self, tid: str) -> tuple[int | None, float | None]:
        """`(rb_local_usn, updated_at)` of the master.db row; (None, None) outside live mode."""
        getter = getattr(self.library, "get_content_by_id", None)
        if getter is None:
            return None, None
        try:
            row = getter(tid)
        except Exception as exc:  # rbox raises its own types
            logger.debug("usb_metadata_sync: row %s unreadable: %s", tid, exc)
            return None, None
        if row is None:
            return None, None
        usn = getattr(row, "rb_local_usn", None)
        return (int(usn) if usn is not None else None), _timestamp(getattr(row, "updated_at", None))

    def _legacy_files(self) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """`(rebuilt, deleted)`: the files besides exportLibrary.db a rewrite with
        `library_types` writes, and the ones it removes (export.pdb while the
        `usb_write_legacy_pdb` setting is off) — `sync_playlists` / `sync_collection`."""
        types = set(self.library_types)
        mirrored = bool(self.profile.get("sync_mirrored"))
        if mirrored and self.profile.get("sync_playlists"):
            types |= {"library_one", "library_legacy"}
        rebuilt: list[str] = []
        deleted: list[str] = []
        if "library_one" in types:
            from .usb_manager import UsbProfileManager

            settings = UsbProfileManager.get_settings() or {}
            (rebuilt if settings.get("usb_write_legacy_pdb", True) else deleted).append(LEGACY_PDB)
        if "library_legacy" in types or mirrored:
            rebuilt.append(LEGACY_XML)
        return tuple(rebuilt), tuple(deleted)

    def build_plan(self, options: SyncOptions | None = None, read_pc_rows: bool = True) -> Plan:
        """The plan for `options` (default: this sync's). `read_pc_rows=False` skips the
        master.db row reads (usn, updated_at): the seed after a normal sync needs neither."""
        opts = options or self.options
        baseline, base_state = load_baseline(self.baseline_path, self.library_id)
        base_tracks: dict[str, dict] = baseline.get("tracks", {}) if baseline else {}
        stick_db = Path(self.engine.usb_db_path)
        files = stick_file_sigs(Path(self.engine.usb_pioneer))
        recorded = baseline.get("stick_db") or {}
        if files[STICK_DB] and recorded.get("sig") == files[STICK_DB]:
            # Only this app wrote the database since: its own rewrites date no value.
            stick_time = float(recorded.get("edited_at") or 0.0)
        else:
            stick_time = _db_mtime(stick_db)
        rows = read_stick_rows(stick_db)
        legacy_expected, legacy_dropped = self._legacy_files()
        tracks = self._sync_set()
        planned, matched = self._match(tracks, rows, base_tracks)

        active = opts.active_categories()
        skipped: dict[str, str] = {}
        if opts.usb_main:
            skipped = {c: NO_CUE_WRITER for c in ANLZ_CATEGORIES if c in opts.categories}
        # ANLZ is read whenever the stick may be rewritten: a category that is not synced
        # keeps the stick's own tags, so they must be known too.
        need_anlz = opts.writes_stick

        no_cues = {c: _no_cue_digests(c) for c in CUE_CATEGORIES}
        plans: list[TrackPlan] = []
        not_on_stick = would_add = no_pc_anlz = cues_unknown = cues_kept = 0
        stick_root = Path(self.engine.usb_root)
        for t in tracks:
            tid = str(t["id"])
            row = matched.get(tid)
            if row is None:
                not_on_stick += 1
                dest = planned.get(tid)
                if dest and (stick_root / dest.lstrip("/")).exists():
                    would_add += 1
                continue
            entry = base_tracks.get(tid, {})
            usn, pc_time = self._pc_row(tid) if read_pc_rows else (None, None)
            pc_anlz = stick_anlz = None
            cues = track_cues(t)
            if need_anlz:
                pc_anlz = load_anlz(pc_anlz_candidates(t, self.source), entry.get("pc_anlz"), cues)
                on_stick = None
                if row.anlz_dat and (pc_anlz is not None or not cues.known):
                    on_stick = load_anlz(
                        [stick_root / row.anlz_dat.lstrip("/")], entry.get("stick_anlz")
                    )
                if pc_anlz is not None:
                    stick_anlz = on_stick
                if not cues.known:
                    cues_unknown += 1
                    cues_kept += on_stick is not None and any(
                        on_stick.digests[c] not in no_cues[c] for c in CUE_CATEGORIES
                    )
            pc_values = _track_row_values(t)
            stick_values = dict(row.values)
            if pc_anlz is not None:
                pc_values.update(anlz_values(pc_anlz.digests, bpm_x100(t.get("bpm"))))
                stick_values.update(
                    anlz_values(stick_anlz.digests if stick_anlz else EMPTY_DIGESTS, row.bpm)
                )
            if not cues.known:
                for cat in CUE_CATEGORIES:
                    pc_values.pop(cat, None)
            tp = TrackPlan(
                pc_id=tid,
                title=t.get("title") or row.title,
                track=t,
                planned=planned.get(tid, ""),
                row=row,
                pc_values=pc_values,
                stick_values=stick_values,
                base_entry=entry,
                usn=usn,
                pc_time=pc_time,
                pc_anlz=pc_anlz,
                stick_anlz=stick_anlz,
                writer=writer_digest(t, pc_anlz.sig if pc_anlz else ""),
            )
            for cat in active:
                if cat in ANLZ_CATEGORIES:
                    if pc_anlz is None:
                        no_pc_anlz += 1
                        continue
                    if cat in CUE_CATEGORIES and not cues.known:
                        continue  # no decision: the stick keeps its cues (`kept_anlz`)
                    if stick_anlz is None:
                        tp.decisions[cat] = Decision(TO_STICK, reason="stick_missing", winner="pc")
                        continue
                    if (
                        cat in CUE_CATEGORIES
                        and opts.mode != MODE_MANUAL
                        and cat not in tp.base_values
                        and stick_anlz.digests[cat] in no_cues[cat]
                        and pc_values[cat] != stick_values[cat]
                    ):
                        # Sticks from before the cue export have empty lists: nothing
                        # on them to lose, so no conflict.
                        tp.decisions[cat] = Decision(TO_STICK, reason="stick_empty", winner="pc")
                        continue
                    pc_newer: bool | None = (
                        _cues_newer(cues, pc_anlz, stick_anlz)
                        if cat in CUE_CATEGORIES
                        else pc_anlz.mtime > stick_anlz.mtime
                    )
                else:
                    pc_newer = None if pc_time is None else pc_time > stick_time
                tp.decisions[cat] = decide(
                    opts,
                    cat,
                    pc_values.get(cat),
                    stick_values.get(cat),
                    tp.base_values.get(cat),
                    cat in tp.base_values,
                    pc_newer,
                )
            plans.append(tp)
        if no_pc_anlz:
            logger.info("usb_metadata_sync: %d cue/grid value(s) without PC analysis", no_pc_anlz)

        if cues_unknown:
            logger.warning(
                "usb_metadata_sync: cues of %d track(s) could not be loaded or confirmed by the library, "
                "the stick keeps theirs",
                cues_unknown,
            )

        claimed = {tp.row.id for tp in plans}
        plan = Plan(
            options=opts,
            tracks=plans,
            not_on_stick=not_on_stick,
            stick_rows_left_out=sum(1 for r in rows if r.id not in claimed),
            would_add=would_add,
            baseline_state=base_state,
            playlists_sig=playlists_signature(
                self.source, list(self.profile.get("sync_playlists") or [])
            ),
            skipped=skipped,
            legacy_stale=bool(baseline.get("legacy_stale")),
            stick_files=files,
            legacy_expected=legacy_expected,
            legacy_dropped=legacy_dropped,
            base_legacy=dict(baseline.get("legacy") or {}),
            stick_time=stick_time,
            cues_unknown=cues_unknown,
            cues_kept=cues_kept,
        )
        plan.rewrite_reasons = self._rewrite_reasons(plan, baseline, base_tracks)
        return plan

    @staticmethod
    def _rewrite_reasons(plan: Plan, baseline: dict, base_tracks: dict) -> list[str]:
        """Why the stick files need a rebuild; [] = they already hold the right values.

        Judged by everything the writers emit: the six categories (decisions), each
        track's other fields + PC analysis files (`writer_digest`, `rb_local_usn`),
        the playlists, the legacy files as the last write left them, and the format
        rekordbox.xml was written in.
        """
        if not plan.options.writes_stick:
            return []
        reasons: list[str] = []
        if plan.count(TO_STICK):
            reasons.append("values for the stick")
        if plan.count(TO_PC):
            reasons.append("stick values taken into the library: export.pdb / rekordbox.xml follow")
        if not baseline:
            reasons.append(f"no baseline ({plan.baseline_state})")
            return reasons
        if LEGACY_XML in plan.legacy_expected and _xml_format(baseline) < XML_FORMAT:
            reasons.append("rekordbox.xml written by an older version of this app")
        changed = sum(
            1
            for tp in plan.tracks
            if tp.pc_id in base_tracks and _library_moved(tp, base_tracks[tp.pc_id])
        )
        if changed:
            reasons.append(f"{changed} track(s) changed in the library since the last stick write")
        alike = plan.alike()
        if alike:
            reasons.append(f"{alike} value(s) changed alike on both sides since the last sync")
        if any(tp.pc_id not in base_tracks for tp in plan.tracks):
            reasons.append("tracks without a baseline entry")
        if plan.stick_rows_left_out:
            reasons.append(f"{plan.stick_rows_left_out} stick row(s) no longer in the sync")
        if plan.would_add:
            reasons.append(f"{plan.would_add} track(s) on the stick but not in its database")
        if baseline.get("playlists") != plan.playlists_sig:
            reasons.append("playlists changed")
        if plan.legacy_stale:
            reasons.append("export.pdb / rekordbox.xml behind the values USB is Main took over")
        for name in plan.legacy_expected:
            sig = plan.stick_files.get(name)
            if sig is None:
                reasons.append(f"{Path(name).name} missing on the stick")
            elif plan.base_legacy.get(name) != sig:
                reasons.append(f"{Path(name).name} not as the last stick write left it")
        for name in plan.legacy_dropped:
            if plan.stick_files.get(name) is not None:
                reasons.append(f"{Path(name).name} on the stick, but switched off in the settings")
        return reasons

    # ── writing ──────────────────────────────────────────────────────────

    def _snapshot(self) -> list[str]:
        """master.db snapshot set before the first write; [] without a master.db file."""
        path = getattr(self.library, "live_db_path", None)
        if not path or not Path(path).is_file():
            return []
        from . import phrase_db_writer as snapshots
        from .database import db_lock

        with db_lock():
            created = snapshots.backup_master_db(str(path), marker=BACKUP_MARKER)
            snapshots.prune_backup_sets(str(path), marker=BACKUP_MARKER, keep=BACKUP_KEEP)
        return [Path(c).name for c in created]

    def _write_pc(self, plan: Plan) -> tuple[int, list[str]]:
        """Stick values into master.db, rows written before a failure set back.

        Raises RekordboxRunningError (nothing written) or LibraryWriteError.
        """
        from .database import db_lock

        updates, before = plan.pc_updates()
        if not updates:
            return 0, []
        if getattr(self.library, "mode", None) != "live":
            raise LibraryWriteError("stick -> PC needs a live Rekordbox library")
        if _rekordbox_running():
            raise RekordboxRunningError(
                "Rekordbox is running. Close it before syncing stick metadata into the library."
            )
        backups = self._snapshot()
        written: list[str] = []
        with db_lock():
            for tid, fields in updates.items():
                try:
                    self.library.update_tracks_metadata([tid], fields)
                except Exception as exc:  # rbox / facade raise their own types
                    unrestored = self._set_back(written, before)
                    logger.error(
                        "op=mdsync_pc_write tid=%s written=%d unrestored=%s err=%s",
                        tid,
                        len(written),
                        unrestored,
                        exc,
                    )
                    raise LibraryWriteError(
                        f"writing track {tid} failed ({exc}); "
                        f"{len(written) - len(unrestored)} row(s) set back"
                        + (f", NOT set back: {', '.join(unrestored)}" if unrestored else "")
                        + (f"; snapshot {backups[0]}" if backups else "")
                    ) from exc
                written.append(tid)
        logger.info("op=mdsync_pc_write rows=%d backup=%s", len(written), bool(backups))
        return len(written), backups

    def _set_back(self, written: list[str], before: dict[str, dict[str, Any]]) -> list[str]:
        """Old values back into the rows written so far; returns the ids that failed."""
        failed = []
        for tid in reversed(written):
            try:
                self.library.update_tracks_metadata([tid], before[tid])
            except Exception as exc:  # same: no common base type
                logger.error("op=mdsync_setback tid=%s err=%s", tid, exc)
                failed.append(tid)
        return failed

    def _plan_and_pull(self) -> tuple[Plan, int, list[str]]:
        """Plan, then the stick -> PC writes, under the stick's sync lock.

        Raises PlanError, RekordboxRunningError, LibraryWriteError, or the lock's
        plain Exception when another sync holds the stick.
        """
        from .usb_manager import locked_sync

        with locked_sync(Path(self.engine.usb_root)):
            try:
                plan = self.build_plan()
            except Exception as exc:  # rbox / file system: no common base type
                logger.error("usb_metadata_sync: plan failed: %s", exc, exc_info=True)
                raise PlanError(str(exc)) from exc
            if self.options.dry_run:
                return plan, 0, []
            self.engine.check_stick()  # the plan takes a while; its values go to master.db
            rows, backups = self._write_pc(plan)
            return plan, rows, backups

    def _rewrite(self, library_types: list[str], plan: Plan | None) -> Generator[dict, None, bool]:
        """Both stick writers, no audio copied, with the plan's overlay + ANLZ keep.

        A failing writer's error is the last event yielded; `self.writer_error` keeps it,
        `self.writer_warnings` the warnings of both writers.
        """
        eng = self.engine
        playlist_ids = list(self.profile.get("sync_playlists") or [])
        eng.copy_new_audio = False
        eng.not_on_stick = 0
        eng.metadata_overlay = plan.overlay() if plan else {}
        eng.anlz_keep = plan.anlz_keep() if plan else {}
        if plan is None:  # else `_match` did it
            ids = {str(t["id"]) for t in self._sync_set()}
            eng.settle_track_names(self.source.iter_tracks(), planned=ids)
        waiting = eng.track_names.stay(
            {tp.pc_id: tp.row.path for tp in plan.tracks} if plan else None
        )
        if waiting:
            logger.info("op=mdsync_same_name waiting_for_own_file=%d", waiting)
        last: dict = {}
        try:
            run = (
                eng.sync_playlists(self.profile, playlist_ids, library_types)
                if playlist_ids
                else eng.sync_collection(self.profile, library_types)
            )
            for event in run:
                last = event
                self.writer_warnings = list(event.get("warnings") or [])
                if event.get("stage") != "complete":
                    yield event
        finally:
            eng.copy_new_audio = True
            eng.metadata_overlay = {}
            eng.anlz_keep = {}
        if not last:
            last = _error("The stick writers reported nothing.")
            yield last
        self.writer_error = (
            "" if last.get("stage") == "complete" else str(last.get("message") or "")
        )
        return last.get("stage") == "complete"

    def _new_baseline(
        self,
        plan: Plan,
        rewritten: bool,
        seeded: bool = False,
        before: dict[str, str | None] | None = None,
    ) -> tuple[dict[str, Any], list[str], int]:
        """`(baseline, values that missed their target, kept tags that differ)` after the writes.

        `rewritten`: this run rebuilt the stick files (rows are read back and checked).
        `seeded`: a normal sync / full rewrite just wrote every row from the library
        and the plan was made afterwards. Either way the stick now holds the library's
        other fields (writer digest, usn); a run that wrote no stick file carries the
        old ones, so a later stick write still sees what changed meanwhile.

        A row the writer left as it was (`engine.rows_left`) is still there, but holds
        the values of the sync before: it counts as missed, whatever it compares to.
        """
        wrote = rewritten or seeded
        stick_root = Path(self.engine.usb_root)
        rows_by_id: dict[str, StickRow] = {tp.pc_id: tp.row for tp in plan.tracks}
        if rewritten:
            rows_by_id = match_rows(
                [tp.track for tp in plan.tracks],
                read_stick_rows(Path(self.engine.usb_db_path)),
                {tp.pc_id: tp.planned for tp in plan.tracks},
                {tp.pc_id: tp.row.path for tp in plan.tracks},
            )
        tracks_out: dict[str, Any] = {}
        missed: list[str] = []
        kept_drift = 0
        for tp in plan.tracks:
            row = rows_by_id.get(tp.pc_id)
            if row is None or (rewritten and tp.pc_id in self.engine.rows_left):
                missed.append(f"{tp.pc_id}:row")
                continue
            values: dict[str, Any] = {}
            for cat in CATEGORIES:
                pc, stick = tp.pc_values.get(cat), tp.stick_values.get(cat)
                d = tp.decisions.get(cat)
                if d is not None and d.direction != KEEP_STICK:
                    values[cat] = tp.final_value(cat)
                elif pc is not None and pc == stick:
                    values[cat] = pc
                elif cat in tp.base_values:
                    # Not synced, or kept on the stick: the old agreed value stays, so a
                    # change on either side keeps counting as one. None yet: none.
                    values[cat] = tp.base_values[cat]
            if rewritten:
                missed += [
                    f"{tp.pc_id}:{cat}"
                    for cat in ROW_CATEGORIES
                    if row.values[cat] != tp.stick_target(cat)
                ]
            entry: dict[str, Any] = {"path": row.path, "values": values}
            if wrote:
                if tp.writer:  # "" = unknown (`seed`): the next stick-writing run rewrites
                    entry["writer"] = tp.writer
                usn = None if seeded else self._pc_row(tp.pc_id)[0]
                if usn is not None:
                    entry["usn"] = usn
            else:
                entry.update({k: tp.base_entry[k] for k in ("writer", "usn") if k in tp.base_entry})
            if tp.pc_anlz is not None:
                entry["pc_anlz"] = tp.pc_anlz.cache()
            elif "pc_anlz" in tp.base_entry:
                entry["pc_anlz"] = tp.base_entry["pc_anlz"]
            stick_side = tp.stick_anlz
            if rewritten:
                stick_side = (
                    load_anlz([stick_root / row.anlz_dat.lstrip("/")]) if row.anlz_dat else None
                )
                if tp.pc_anlz is not None:
                    kept = set(tp.kept_anlz())
                    got = anlz_values(stick_side.digests, row.bpm) if stick_side else {}
                    for cat in ANLZ_CATEGORIES:
                        if got.get(cat) == tp.stick_target(cat):
                            continue
                        if cat in kept:
                            kept_drift += 1  # tag set of the new file differs; logged only
                        else:
                            missed.append(f"{tp.pc_id}:{cat}")
            if stick_side is not None:
                entry["stick_anlz"] = stick_side.cache()
            elif not rewritten and "stick_anlz" in tp.base_entry:
                entry["stick_anlz"] = tp.base_entry["stick_anlz"]
            tracks_out[tp.pc_id] = entry
        after = stick_file_sigs(Path(self.engine.usb_pioneer))
        if wrote:
            # Only the legacy files this run really rewrote: one left as it was (a PDB
            # write that failed, types without the legacy XML) makes the next run rewrite.
            old = plan.stick_files if before is None else before
            legacy = {
                name: sig
                for name in plan.legacy_expected
                if (sig := after.get(name)) is not None and sig != old.get(name)
            }
        else:
            legacy = dict(plan.base_legacy)
        # Read again: the plan does not carry it. A normal sync removed the file before.
        xml_format = _xml_format(load_baseline(self.baseline_path, self.library_id)[0])
        if wrote and LEGACY_XML in legacy:
            xml_format = max(xml_format, XML_FORMAT)
        data: dict[str, Any] = {
            "version": BASELINE_VERSION,
            "library": self.library_id,
            "saved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "playlists": plan.playlists_sig,
            "tracks": tracks_out,
            # A rewrite rebuilds export.pdb / rekordbox.xml too; a pull without one (or a
            # value both sides changed alike) leaves them behind exportLibrary.db until
            # the next run that writes the stick.
            "legacy_stale": not wrote
            and (bool(plan.count(TO_PC)) or plan.legacy_stale or bool(plan.alike())),
            "legacy": legacy,
            # The database as this run left it, and when something else last wrote it:
            # while the file stays like this, the stick side has no newer edit.
            "stick_db": {
                "sig": after.get(STICK_DB),
                "edited_at": 0.0 if seeded else plan.stick_time,
            },
        }
        if xml_format:  # an old baseline stays as it is, else a run without changes writes it
            data["xml_format"] = xml_format
        return data, missed, kept_drift

    def seed(self, before: WriteStart) -> bool:
        """Baseline after a sync that wrote every row from the library (a normal sync,
        the full rewrite): the values both sides hold now. A value that still differs
        (a track a writer skipped, an edit made while the writers ran) gets none.
        `before` = that sync's start; nothing is recorded when it did not write
        exportLibrary.db.

        The writer digest takes the library's fields as the writers started: an edit
        made since counts as a change on the next run (worst case one rewrite too many);
        a track the snapshot lacks gets none, nor does one whose row the writer left as
        it was (`engine.rows_left`): the next run that writes the stick tries it again.
        The PC analysis files count as they are now — the writers' analysis fallback
        creates some during the sync.

        Raises what the plan raises (rbox, file system). Returns whether it wrote.
        """
        after = stick_file_sigs(Path(self.engine.usb_pioneer))
        if after[STICK_DB] is None or after[STICK_DB] == before.files.get(STICK_DB):
            return False
        plan = self.build_plan(SyncOptions(categories=frozenset()), read_pc_rows=False)
        started = before.fields or {}
        for tp in plan.tracks:
            fields = None if tp.pc_id in self.engine.rows_left else started.get(tp.pc_id)
            sig = tp.pc_anlz.sig if tp.pc_anlz else ""
            tp.writer = "" if fields is None else writer_digest(tp.track, sig, fields)
        baseline, _missed, _drift = self._new_baseline(
            plan, False, seeded=True, before=before.files
        )
        written = save_baseline(self.baseline_path, baseline)
        logger.info("usb_metadata_sync: baseline recorded for %d track(s)", len(plan.tracks))
        return written

    def _remember_options(self) -> None:
        """The panel's choice, kept in the stick's profile (`metadata_sync`)."""
        device_id = self.profile.get("device_id")
        wanted = self.options.to_dict()
        if not device_id or self.profile.get("metadata_sync") == wanted:
            return
        from .usb_manager import UsbProfileManager

        try:
            UsbProfileManager.save_profile({"device_id": device_id, "metadata_sync": wanted})
            self.profile["metadata_sync"] = wanted
        except OSError as exc:
            logger.warning("usb_metadata_sync: options not saved in the profile (%s)", exc)

    def _full_rewrite(self, library_types: list[str], why: str) -> Generator[dict, None, None]:
        """PC is Main with every category, no plan: all rows from the library, no audio copied.

        For a stick whose exportLibrary.db is missing or unreadable — the writers
        rebuild it from the template anyway. The old baseline goes: it no longer holds;
        a fresh one is recorded from the rebuilt stick (`seed`).
        """
        from .usb_manager import locked_sync

        logger.warning("usb_metadata_sync: full rewrite without a plan (%s)", why)
        self.engine.check_stick()
        try:
            self.baseline_path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("usb_metadata_sync: baseline not removed (%s)", exc)
        before = WriteStart.take(Path(self.engine.usb_pioneer), lambda: self.source.iter_tracks())
        ok = yield from self._rewrite(library_types, None)
        if not ok:
            return
        self.engine.check_stick()
        try:
            with locked_sync(Path(self.engine.usb_root)):
                self.seed(before)
        except Exception as exc:  # sync lock / rbox / file system: no common base type
            logger.warning("usb_metadata_sync: no baseline after the full rewrite (%s)", exc)
        self._remember_options()
        left_out = self.engine.not_on_stick
        tail = (
            f" {left_out} track(s) not on the stick left out (no audio copied)." if left_out else ""
        )
        yield {
            "stage": "complete",
            "message": f"Metadata written to exportLibrary.db, export.pdb and rekordbox.xml.{tail}",
            "progress": 100,
            "not_on_stick": left_out,
        }

    # ── entry ────────────────────────────────────────────────────────────

    def run(self, library_types: list[str]) -> Generator[dict, None, None]:
        from .usb_manager import StickSwappedError

        opts = self.options
        eng = self.engine
        self.library_types = list(library_types)
        if not Path(eng.usb_db_path).exists():
            if not (Path(eng.usb_pioneer) / "rekordbox.xml").exists():
                yield _error("No export on this stick yet. Run a normal sync first.")
            elif opts.is_default and not opts.dry_run:
                yield from self._full_rewrite(library_types, "no exportLibrary.db on the stick")
            else:
                yield _error(
                    "This stick has no exportLibrary.db (rekordbox.xml only). Smart mode, "
                    "USB is Main, the category choice and the preview need it: run a normal "
                    "sync first."
                )
            return
        if not opts.is_default and getattr(self.library, "mode", None) != "live":
            yield _error(
                "Smart mode, USB is Main and the category choice need a live Rekordbox "
                "library. In XML mode only 'PC is Main' with every category works.",
                CODE_NEEDS_LIVE,
            )
            return

        yield {"stage": "preparing", "message": "Comparing library and stick…", "progress": 2}
        try:
            plan, pc_rows, backups = self._plan_and_pull()
        except PlanError as exc:
            if opts.is_default and not opts.dry_run:
                yield from self._full_rewrite(library_types, f"stick database unreadable: {exc}")
            else:
                yield _error(f"Reading the stick or the library failed: {exc}")
            return
        except RekordboxRunningError as exc:
            yield _error(str(exc), CODE_REKORDBOX_RUNNING)
            return
        except LibraryWriteError as exc:
            yield _error(f"Library write failed: {exc}")
            return
        except Exception as exc:  # locked_sync raises a plain Exception: another sync runs
            yield _error(str(exc))
            return

        self.writer_warnings = plan.cue_warnings  # a rewrite replaces it by the writers' own
        summary = plan.summary()
        logger.info(
            "op=mdsync_plan mode=%s main=%s cats=%s matched=%d to_stick=%s to_pc=%s keep=%s "
            "conflicts=%d rewrite=%s dry_run=%s",
            opts.mode,
            opts.main,
            ",".join(opts.active_categories()),
            len(plan.tracks),
            summary["to_stick"],
            summary["to_pc"],
            summary["kept_on_stick"],
            summary["conflicts"],
            summary["rewrite_reasons"],
            opts.dry_run,
        )
        if opts.dry_run:
            yield {
                "stage": "complete",
                "message": self._message(plan, summary, preview=True),
                "progress": 100,
                "plan": summary,
                "not_on_stick": plan.not_on_stick,
            }
            return
        if pc_rows:
            yield {
                "stage": "library",
                "message": f"{pc_rows} track(s) updated in the library",
                "progress": 20,
            }

        rewritten = False
        if opts.writes_stick and plan.rewrite_reasons:
            ok = yield from self._rewrite(library_types, plan)
            if not ok:
                if pc_rows:  # the caller shows the last event only: say what did land
                    yield _error(
                        f"{pc_rows} track(s) updated in the library (snapshot taken), but the "
                        f"stick was not rewritten: {self.writer_error or 'stick writers failed'}"
                    )
                return
            rewritten = True

        try:
            baseline, missed, kept_drift = self._new_baseline(plan, rewritten)
        except Exception as exc:  # rbox read-back: no common base type
            logger.error("usb_metadata_sync: read-back failed: %s", exc, exc_info=True)
            yield _error(f"Written, but reading the stick back failed: {exc}")
            return
        if kept_drift:
            logger.warning("usb_metadata_sync: %d kept cue/grid tag set(s) differ", kept_drift)
        if missed:
            logger.error("usb_metadata_sync: values missed on the stick: %s", missed[:20])
            why, again = "", "the sync again"
            if rewritten and eng.rows_left:
                why = (
                    f" {len(eng.rows_left)} track(s) keep the values of the last sync: "
                    f"{left_reasons(eng.rows_left)}."
                )
                again = "a normal sync"
            yield _error(
                f"Sync incomplete: {len(missed)} value(s) did not land on the stick "
                f"(e.g. {', '.join(missed[:3])}).{why} Baseline not updated; run {again}."
            )
            return
        try:
            eng.check_stick()
        except StickSwappedError as exc:
            if not pc_rows:
                raise
            yield _error(
                f"{pc_rows} track(s) updated in the library (snapshot taken), but the sync "
                f"was not finished: {exc}"
            )
            return
        try:
            baseline_written = save_baseline(self.baseline_path, baseline)
        except OSError as exc:
            logger.warning("usb_metadata_sync: baseline not written (%s)", exc)
            baseline_written = False
        self._remember_options()
        yield {
            "stage": "complete",
            "message": self._message(
                plan, summary, rewritten=rewritten, pc_rows=pc_rows, stale=baseline["legacy_stale"]
            ),
            "progress": 100,
            "plan": summary,
            "written": {
                "library_rows": pc_rows,
                "stick_files": rewritten,
                "baseline": baseline_written,
                "backup": backups,
            },
            "not_on_stick": plan.not_on_stick,
        }

    @staticmethod
    def _message(
        plan: Plan,
        summary: dict[str, Any],
        preview: bool = False,
        rewritten: bool = False,
        pc_rows: int = 0,
        stale: bool = False,
    ) -> str:
        to_stick = _total(summary["to_stick"])
        to_pc = _total(summary["to_pc"])
        kept = summary["kept_on_stick"]
        kept_cues = sum(n for cat, n in kept.items() if cat in ANLZ_CATEGORIES)
        # A row value is only kept on the stick when no baseline says who changed it.
        left = sum(n for cat, n in kept.items() if cat in ROW_CATEGORIES)
        parts: list[str] = []
        if to_stick:
            parts.append(f"{to_stick} value(s) to the stick")
        if to_pc:
            parts.append(f"{to_pc} into the library")
        if kept_cues:
            parts.append(f"{kept_cues} cue/grid change(s) on the stick kept there (not pulled)")
        if summary["conflicts"] - left:
            parts.append(f"{summary['conflicts'] - left} conflict(s), newer side won")
        if left:
            parts.append(
                f"{left} value(s) differ with no earlier sync to tell which side changed them:"
                " left as they are on both sides (PC is Main / USB is Main settles them)"
            )
        changes = "; ".join(parts) if parts else "library and stick agree"
        tail = ""
        if plan.not_on_stick:
            tail = f" {plan.not_on_stick} track(s) not on the stick left out (no audio copied)."
        n = len(plan.tracks)
        if preview:
            files = " Stick files would be rewritten." if summary["rewrite"] else ""
            return f"Preview ({n} tracks): {changes}.{files}{tail}"
        written = []
        if pc_rows:
            written.append(f"master.db ({pc_rows} track(s))")
        if rewritten:
            written.append("exportLibrary.db, export.pdb and rekordbox.xml")
        if stale and pc_rows:
            tail += (
                " export.pdb and rekordbox.xml on the stick follow with the next PC is Main"
                " or Smart sync."
            )
        if not written:
            return f"Nothing to write ({n} tracks): {changes}.{tail}"
        return f"Metadata synced ({n} tracks): {changes}. Written: {', '.join(written)}.{tail}"
