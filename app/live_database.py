import json
import logging
import os
import re
import threading
import time
import xml.etree.ElementTree as ET
from collections import defaultdict
from collections.abc import Mapping
from datetime import date, datetime, timezone
from pathlib import Path
from types import MappingProxyType
from typing import Any, ClassVar

# rbox (pyrekordbox) is not pip-installable on the Linux CI runner. Soft-import
# so app.main collection survives its absence; every rbox call sits inside a
# method body, never at module scope.
try:
    import rbox
except ImportError:
    rbox = None

from .anlz_safe import SafeAnlzParser
from .track_fields import TrackWriteFailed, UnknownTrackIds, normalise_track_updates

logger = logging.getLogger(__name__)

_MISSING = object()


class PlaylistEntryChanged(LookupError):
    """The playlist position a caller named does not hold the track it named."""


def playlist_entry_place(shown: list[int], index: int, target: int = 0) -> tuple[int, int]:
    """Translate positions among the listed playlist entries into places of the full list.

    ``shown`` holds the place of every listed entry in the full list (entries whose track
    left the library or is hidden are missing there). Returns the place of entry ``index``
    and the place it goes to, counted without the entry itself, so that it is then listed
    at ``target`` (clamped).
    """
    if not 0 <= index < len(shown):
        raise PlaylistEntryChanged(f"no playlist entry at position {index}")
    place = shown[index]
    others = shown[:index] + shown[index + 1 :]
    target = max(0, min(target, len(others)))
    if target == index:
        return place, place
    after = target == len(others)
    anchor = others[-1] if after else others[target]
    return place, anchor - (anchor > place) + after


# File types rbox 0.1.7 knows. ``create_content`` with any other one (.ogg, .opus, .wma,
# .aac, .alac) is a Rust panic that ends the whole backend process, not an exception
# (measured 2026-12-18).
_RBOX_FILE_TYPES = frozenset({".mp3", ".m4a", ".mp4", ".flac", ".wav", ".aif", ".aiff"})

# How long a grid writer (XML export) waits for the background beat-grid loader
# before it gives up. Measured 2026-11-25 on a 5041-track library copy: 27 s.
BEATGRID_WAIT_TIMEOUT_S = 90.0


class LiveRekordboxDB:
    # What the last load could not read. Without it a failed read looks like a track
    # that has no cues / no grid (app/track_edits must not save over that).
    # Class-level defaults: tests build this with __new__, skipping __init__.
    cue_source: str | None = None  # CUE_SOURCE_*, None = never loaded
    cue_failed_ids: frozenset[str] = frozenset()  # mirror rows that do not parse
    cue_mirror_ids: frozenset[str] = frozenset()  # tracks whose mirror row was read
    # Track id -> newest cue edit (epoch s), a deletion included; none known: no entry.
    # Read-only default, `_load_cues` sets a fresh dict.
    cue_times: Mapping[str, float] = MappingProxyType({})
    grid_failed_ids: frozenset[str] = frozenset()
    # MyTag groups (SubGenre, ...) are rows of the same table as the tags inside them.
    mytag_group_ids: frozenset[str] = frozenset()
    mytag_groups: Mapping[str, str] = MappingProxyType({})  # tag id -> name of its group
    CUE_SOURCE_DJMD = "djmdCue"
    CUE_SOURCE_MIRROR = "mirror"
    CUE_SOURCE_FAILED = "failed"

    def __init__(self, db_path: str):
        self.db_path = Path(db_path)
        self._local = threading.local()
        self.tracks = {}
        self.playlists = []
        self.playlists_tracks = defaultdict(list)
        self.artists = []
        self.genres = []
        self.loaded = False
        self.loading_status = "Idle"
        # Beat-grid passes requested by loads vs. passes finished; see
        # _start_beatgrid_background_load and wait_for_beatgrids.
        self._grid_cv = threading.Condition()
        self._grid_requested = 0
        self._grid_done = 0
        self._beatgrid_thread: threading.Thread | None = None

    @property
    def db(self):
        """Thread-safe access to the database connection."""
        if not hasattr(self._local, "conn") or self._local.conn is None:
            logger.debug(f"Opening fresh connection for thread {threading.get_ident()}")
            self._local.conn = rbox.MasterDb(str(self.db_path))
        return self._local.conn

    def load(self) -> bool:
        """Loads the library from the live master.db.

        Beatgrid loading is dispatched to a background thread because
        it goes through subprocess-isolated rbox calls (see
        `app.anlz_safe`) and a buggy DB row could otherwise stall the
        library load. Tracks become visible in the UI immediately;
        beatgrids fill in when the worker finishes (27 s for 5041 tracks).
        Code that writes grids to a file calls `wait_for_beatgrids` first.
        """
        try:
            logger.info("Opening Live Database...")
            # Trigger connection on main thread
            _ = self.db
            logger.info(f"Successfully opened live database at {self.db_path}")

            # A reload can follow a re-analysis in Rekordbox under another key notation.
            self.get_analysis_writer().forget_key_notation()

            # Pre-load metadata maps for performance
            self._load_metadata_maps()

            # Load MyTags
            self._load_mytags()

            # 1. Load Tracks (Content)
            self._load_tracks()

            # 2. Load Playlists
            self._load_playlists()
            self._load_playlist_tracks()

            # 3. Load Cues (Hot Cues & Memory Cues)
            self._load_cues()

            # 4. Finalize metadata for UI (ID/path normalization, etc.)
            self._finalize_ui_metadata()

            self.loaded = True
            self.loading_status = "Idle"
            logger.info(
                f"LIVE LOAD COMPLETE: {len(self.tracks)} tracks, {len(self.playlists)} playlists"
            )

            # 5. Beatgrids — kick off in background so a slow / panicking
            # rbox call cannot delay or break the foreground init path.
            self._start_beatgrid_background_load()

            return True
        except Exception as e:
            logger.error(f"Failed to load live database: {e}", exc_info=True)
            return False

    def _start_beatgrid_background_load(self) -> None:
        """Populate ANLZ beatgrids for the current track dict on a daemon thread.

        Every call requests one pass. A call while a pass runs only adds the
        request: that pass read the previous track dict, so the thread runs once
        more before ``wait_for_beatgrids`` reports the grids loaded.
        """
        with self._grid_cv:
            if self._beatgrid_thread is not None:
                self._grid_requested += 1
                logger.debug("Beatgrid loader already running; it re-runs for this load")
                return
            thread = threading.Thread(
                target=self._run_beatgrid_passes,
                name="anlz-beatgrid-loader",
                daemon=True,
            )
            thread.start()
            self._grid_requested += 1
            self._beatgrid_thread = thread
        logger.info("ANLZ beatgrid loader running in background")

    def _run_beatgrid_passes(self) -> None:
        while True:
            with self._grid_cv:
                target = self._grid_requested
            try:
                self._load_beatgrids_from_anlz()
            except Exception as e:
                logger.error("Background beatgrid loader crashed: %s", e, exc_info=True)
            with self._grid_cv:
                self._grid_done = target
                self._grid_cv.notify_all()
                if self._grid_requested == target:
                    self._beatgrid_thread = None
                    return

    def wait_for_beatgrids(self, timeout: float | None = None) -> bool:
        """Block until the latest load's beat grids are in ``tracks``; False on timeout.

        ``load()`` returns before the grids: they arrive from the background
        loader, ~30 s later on a 5000-track library. Until then every track has
        no ``beatGrid``, so a writer that does not wait writes files without grids.
        ``timeout`` None = ``BEATGRID_WAIT_TIMEOUT_S``.
        """
        cv = getattr(self, "_grid_cv", None)
        if cv is None:  # built without __init__
            return True
        limit = BEATGRID_WAIT_TIMEOUT_S if timeout is None else timeout
        with cv:
            return cv.wait_for(lambda: self._grid_done >= self._grid_requested, limit)

    def _load_metadata_maps(self):
        """Creates ID -> Name maps for joined tables."""
        logger.info("Caching metadata maps (artists, genres, etc.)...")

        def _safe_map(name, accessor):
            # One rbox accessor raising must not abort the whole library load
            # (it propagates to load()'s except → zero tracks). Degrade to {}.
            try:
                return {row.id: row.name for row in accessor()}
            except Exception as exc:
                logger.warning("metadata map %s failed, using empty: %s", name, exc)
                return {}

        self.artist_map = _safe_map("artists", self.db.get_artists)
        self.genre_map = _safe_map("genres", self.db.get_genres)
        self.album_map = _safe_map("albums", self.db.get_albums)
        self.label_map = _safe_map("labels", self.db.get_labels)
        self.key_map = _safe_map("keys", self.db.get_keys)

        # Extended metadata maps with graceful fallback. rbox versions older
        # than 0.1.5 don't expose composer/remixer/lyricist accessors at all,
        # so AttributeError + any rbox-internal error is silenced — log only.
        self.composer_map = {}
        try:
            self.composer_map = {c.id: c.name for c in self.db.get_composers()}
        except Exception as e:
            logger.debug("live_database: composer map unavailable (%s)", e)

        self.remixer_map = {}
        try:
            self.remixer_map = {r.id: r.name for r in self.db.get_remixers()}
        except Exception as e:
            logger.debug("live_database: remixer map unavailable (%s)", e)

        self.lyricist_map = {}
        try:
            self.lyricist_map = {l.id: l.name for l in self.db.get_lyricists()}
        except Exception as e:
            logger.debug("live_database: lyricist map unavailable (%s)", e)

        logger.info(
            f"Metadata maps cached. Artists: {len(self.artist_map)}, Genres: {len(self.genre_map)}"
        )

    def _load_mytags(self):
        self.tag_id_to_name = {}
        self.track_to_tags = defaultdict(list)
        self.track_to_tag_ids = defaultdict(list)
        self.mytag_group_ids = frozenset()
        self.mytag_groups = {}
        try:
            raw_tags = self.db.get_my_tags()
            # attribute 1 = MyTagType.Folder: a group, never on a track itself.
            group_names = {
                str(t.id): t.name for t in raw_tags if int(getattr(t, "attribute", 0) or 0) == 1
            }
            self.mytag_group_ids = frozenset(group_names)
            for t in raw_tags:
                tid = str(t.id) if hasattr(t, "id") else None
                name = getattr(t, "name", "Unknown")
                if not tid:
                    continue
                self.tag_id_to_name[tid] = name
                parent = str(getattr(t, "parent_id", ""))
                if parent in group_names:
                    self.mytag_groups[tid] = group_names[parent]

                # Fetch contents for this specific tag
                try:
                    tag_contents = self.db.get_my_tag_contents(tid)
                    for content in tag_contents:
                        cid = str(content.id)
                        if tid in self.track_to_tag_ids[cid]:
                            continue  # master.db links some tracks to a tag twice
                        self.track_to_tags[cid].append(name)
                        self.track_to_tag_ids[cid].append(tid)
                except Exception as tag_err:
                    logger.warning(f"Failed to fetch contents for tag {name} ({tid}): {tag_err}")

            logger.info(
                f"MyTags loaded. Definitions: {len(self.tag_id_to_name)}, Mappings (tracks): {len(self.track_to_tag_ids)}"
            )
        except Exception as e:
            logger.error(f"Failed to load MyTags: {e}")

    _ISO_DATE_PREFIX = re.compile(r"^\d{4}-\d{2}-\d{2}")

    @classmethod
    def _stock_date(cls, item: Any) -> str:
        """Date added as ``YYYY-MM-DD``, or "" when the row carries no date at all.

        Rekordbox leaves ``stock_date`` NULL on some imports, while ``created_at``
        (NOT NULL in djmdContent) still holds the day the track entered the library.
        """
        stock = getattr(item, "stock_date", None)
        if stock is not None and str(stock).strip():
            return str(stock).strip()
        created = getattr(item, "created_at", None)
        if isinstance(created, datetime):
            if created.tzinfo is not None:
                created = created.astimezone()
            return created.strftime("%Y-%m-%d")
        if isinstance(created, date):
            return created.isoformat()
        if isinstance(created, str):
            match = cls._ISO_DATE_PREFIX.match(created.strip())
            if match:
                return match.group(0)
        return ""

    def _load_tracks(self):
        self.tracks = {}
        content_items = self.db.get_contents()
        for item in content_items:
            tid = str(item.id)
            # Map IDs to names using our pre-loaded maps
            artist = self.artist_map.get(item.artist_id, "")
            album = self.album_map.get(item.album_id, "")
            genre = self.genre_map.get(item.genre_id, "")
            label = self.label_map.get(item.label_id, "")
            key = self.key_map.get(item.key_id, "")

            self.tracks[tid] = {
                "ID": tid,
                "Title": getattr(item, "title", ""),
                "Artist": artist,
                "Album": album,
                "BPM": float(getattr(item, "bpm", 0) or 0) / 100.0
                if getattr(item, "bpm", 0)
                else 0.0,
                "Rating": int(getattr(item, "rating", 0) or 0),
                "ColorID": int(getattr(item, "color_id", 0) or 0),
                "Comment": getattr(item, "commnt", ""),
                "MyTag": ", ".join(self.track_to_tags.get(tid, [])),
                "path": getattr(item, "folder_path", ""),
                "Key": key,
                "Genre": genre,
                "Label": label,
                "TagIDs": self.track_to_tag_ids.get(tid, []),  # NEU: For smart filtering
                "TotalTime": float(getattr(item, "length", 0) or 0),
                "Artwork": getattr(item, "image_path", getattr(item, "image_file_path", "")),
                "Bitrate": int(getattr(item, "bit_rate", 0) or 0),
                "PlayCount": int(getattr(item, "dj_play_count", 0) or 0),
                "Composer": self.composer_map.get(getattr(item, "composer_id", None), "")
                if hasattr(item, "composer_id")
                else "",
                "Remixer": self.remixer_map.get(getattr(item, "remixer_id", None), "")
                if hasattr(item, "remixer_id")
                else "",
                "Lyricist": self.lyricist_map.get(getattr(item, "lyricist_id", None), "")
                if hasattr(item, "lyricist_id")
                else "",
                "Subtitle": getattr(item, "subtitle", ""),
                "ReleaseYear": int(getattr(item, "release_year", 0) or 0),
                "StockDate": self._stock_date(item),
                "SampleRate": int(getattr(item, "sample_rate", 0) or 0),
                "ISRC": getattr(item, "isrc", ""),
            }

    # Rekordbox POSITION_MARK convention, shared by xml_generator.py and
    # TimelineCanvas.jsx — Num -1 is a memory cue, 0-7 are hot cues A-H.
    # djmdCue.Kind: 0 = memory cue, hot cues A-H = 1, 2, 3, 5, 6, 7, 8, 9 (no 4).
    # Measured on a 5041-track library: Kind values 0-3 and 5-9 only, and a track
    # with all eight hot cues carries exactly 1, 2, 3, 5, 6, 7, 8, 9. Kind - 1 put
    # D-G one pad late and H on a ninth pad that does not exist.
    MEMORY_CUE_NUM = -1
    HOT_CUE_NUM_BY_KIND = {1: 0, 2: 1, 3: 2, 5: 3, 6: 4, 7: 5, 8: 6, 9: 7}
    CUE_TYPE_LOOP = 4
    CUE_TYPE_MARKER = 0

    @staticmethod
    def _opt_int(value: Any) -> int | None:
        try:
            return None if value is None else int(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _cue_dict(
        ident,
        kind,
        in_msec,
        out_msec,
        comment,
        color=None,
        color_table_index=None,
        active_loop=None,
    ) -> dict:
        """One cue in the shape every consumer reads.

        Color / ColorTableIndex / ActiveLoop are the raw djmdCue values (None
        when the source row lacks them); nothing interprets them yet. A Kind
        outside ``HOT_CUE_NUM_BY_KIND`` stays a memory cue: its position survives,
        no pad is guessed.
        """
        kind = int(kind or 0)
        out_msec = int(out_msec or -1)
        return {
            "ID": str(ident or ""),
            "Kind": kind,  # raw Rekordbox value, never clamped
            "Num": LiveRekordboxDB.HOT_CUE_NUM_BY_KIND.get(kind, LiveRekordboxDB.MEMORY_CUE_NUM),
            "Type": (
                LiveRekordboxDB.CUE_TYPE_LOOP if out_msec > 0 else LiveRekordboxDB.CUE_TYPE_MARKER
            ),
            "InMsec": int(in_msec or 0),
            "OutMsec": out_msec,
            "Comment": comment or "",
            "Color": LiveRekordboxDB._opt_int(color),
            "ColorTableIndex": LiveRekordboxDB._opt_int(color_table_index),
            "ActiveLoop": LiveRekordboxDB._opt_int(active_loop),
        }

    def _attach_cue(self, content_id, cue: dict) -> bool:
        track = self.tracks.get(str(content_id))
        if track is None:
            return False
        track.setdefault("Cues", []).append(cue)
        return True

    def _load_cues(self):
        """Load hot cues and memory points for every track.

        Two sources, because the authoritative one is not always readable:

        1. ``djmdCue`` via ``rbox.get_cues()``. Complete, but the call is
           all-or-nothing — a single row with a NULL in a non-null column
           fails the whole batch ("Diesel error: Unexpected null for
           non-null column"), which is the state of this developer's
           library and left every track cue-less.
        2. ``djmdContentCue``: Rekordbox's own JSON mirror of the same
           rows, read per track, immune to that failure.

        The mirror can lag: a djmdCue row that was never mirrored is
        invisible here and its track silently loads no cues. Measured on
        the 4719-track dev library: djmdCue 875 cues, mirror 852 — one
        track short. Hence the warning rather than a quiet fallback.
        """
        logger.info("Loading Cues (Hot Cues & Memory Points)...")
        self.cue_source = self.CUE_SOURCE_FAILED
        self.cue_failed_ids = frozenset()
        self.cue_mirror_ids = frozenset()
        self.cue_times = {}

        try:
            count = self._load_cues_from_djmd()
            source = "djmdCue"
            self.cue_source = self.CUE_SOURCE_DJMD
            self._load_mirror_times()
        except Exception as exc:
            logger.warning(
                "djmdCue unreadable (%s: %s) — falling back to the djmdContentCue "
                "mirror; tracks whose mirror row was never written load NO cues",
                type(exc).__name__,
                exc,
            )
            try:
                count = self._load_cues_from_content_cue()
                source = "djmdContentCue mirror"
                self.cue_source = self.CUE_SOURCE_MIRROR
            except Exception as exc2:
                logger.error("Cue load failed on both sources: %s: %s", type(exc2).__name__, exc2)
                return

        logger.info("Loaded %d cues across library (source: %s).", count, source)

    def _note_cue_time(self, content_id: Any, value: Any) -> None:
        """Keep the newest `updated_at` (rbox: datetime, mirror JSON: ISO text) of a track's cues."""
        if isinstance(value, str):
            try:
                value = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                return
        if not isinstance(value, datetime):
            return
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        tid = str(content_id)
        self.cue_times[tid] = max(self.cue_times.get(tid, 0.0), value.timestamp())

    def _load_mirror_times(self) -> None:
        """Edit times of the mirror rows: a deleted cue leaves no djmdCue row to date it."""
        try:
            for row in self.db.get_content_cues():
                self._note_cue_time(
                    getattr(row, "content_id", ""), getattr(row, "updated_at", None)
                )
        except Exception as exc:  # rbox raises its own types; the cues themselves are loaded
            logger.warning("Cue mirror times unreadable: %s: %s", type(exc).__name__, exc)

    def _load_cues_from_djmd(self) -> int:
        """Authoritative path: one batch read of djmdCue.

        Attribute names are rbox 0.1.7's `DjmdCue` fields (`kind`, `comment`;
        pinned by test_djmd_cue_attr_names_match_rbox). A wrong name does not
        raise — the getattr default wins silently and every hot cue loads as a
        nameless memory cue (Kind 0).
        """
        if not hasattr(self.db, "get_cues"):
            raise AttributeError("rbox.MasterDb has no get_cues")

        count = 0
        for cue in self.db.get_cues():
            cid = getattr(cue, "content_id", None)
            if cid is None:
                continue
            entry = self._cue_dict(
                getattr(cue, "id", ""),
                getattr(cue, "kind", 0),
                getattr(cue, "in_msec", 0),
                getattr(cue, "out_msec", -1),
                getattr(cue, "comment", ""),
                color=getattr(cue, "color", None),
                color_table_index=getattr(cue, "color_table_index", None),
                active_loop=getattr(cue, "active_loop", None),
            )
            count += self._attach_cue(cid, entry)
            self._note_cue_time(cid, getattr(cue, "updated_at", None))
        return count

    def _load_cues_from_content_cue(self) -> int:
        """Fallback: Rekordbox's per-track JSON mirror of djmdCue."""
        count = 0
        failed: set[str] = set()
        seen: set[str] = set()
        for row in self.db.get_content_cues():
            self._note_cue_time(getattr(row, "content_id", ""), getattr(row, "updated_at", None))
            blob = getattr(row, "cues", None)
            if not blob:
                continue
            try:
                entries = json.loads(blob)
            except (ValueError, TypeError) as exc:
                logger.debug("contentCue row %s unparsable: %s", getattr(row, "id", "?"), exc)
                failed.add(str(getattr(row, "content_id", "")))
                continue
            if not isinstance(entries, list):
                failed.add(str(getattr(row, "content_id", "")))
                continue
            seen.add(str(getattr(row, "content_id", "")))
            for e in entries:
                if not isinstance(e, dict):
                    failed.add(str(getattr(row, "content_id", "")))
                    continue
                entry = self._cue_dict(
                    e.get("ID"),
                    e.get("Kind"),
                    e.get("InMsec"),
                    e.get("OutMsec"),
                    e.get("Comment"),
                    color=e.get("Color"),
                    color_table_index=e.get("ColorTableIndex"),
                    active_loop=e.get("ActiveLoop"),
                )
                cid = e.get("ContentID") or getattr(row, "content_id", "")
                count += self._attach_cue(cid, entry)
                self._note_cue_time(cid, e.get("updated_at"))
        self.cue_failed_ids = frozenset(failed)
        self.cue_mirror_ids = frozenset(seen)
        return count

    def _load_beatgrids_from_anlz(self):
        """Loads high-precision beatgrid (PQTZ) from local Rekordbox ANLZ files.

        Runs the entire iteration in a subprocess worker via
        `SafeAnlzParser.load_all_beatgrids` so panics in `rbox`
        (`masterdb/database.rs:1162` unwrap on None) only kill the
        worker and not the FastAPI backend. Bisects on panic to
        identify the offending track id and blacklist it.

        Designed to run on a background thread (see
        `_start_beatgrid_background_load`); writes only to existing
        `self.tracks[tid]` dict entries (single-key add), which is safe
        under the GIL even with concurrent readers.
        """
        track_ids = list(self.tracks.keys())
        if not track_ids:
            logger.info("Beatgrid loader: no tracks to scan")
            return

        logger.info(
            "Beatgrid loader: scanning %d tracks (subprocess-isolated)...",
            len(track_ids),
        )
        # All failed until the batch says otherwise, so a crash below cannot pass for
        # "no grid". Only read once wait_for_beatgrids() is True.
        self.grid_failed_ids = frozenset(track_ids)
        failed: frozenset[str] = self.grid_failed_ids
        parser = SafeAnlzParser()
        start = time.monotonic()
        try:
            beatgrids = parser.load_all_beatgrids(str(self.db_path), track_ids)
            failed = frozenset(getattr(parser, "failed_ids", ()))
        except Exception as e:
            logger.error("ANLZ batch loader failed: %s", e, exc_info=True)
            beatgrids = {}
        finally:
            parser.shutdown()

        applied = 0
        for tid, entries in beatgrids.items():
            track = self.tracks.get(tid)
            if track is not None and entries:
                track["beatGrid"] = entries
                applied += 1
        self.grid_failed_ids = failed

        elapsed = time.monotonic() - start
        logger.info(
            "Beatgrid loader done in %.2fs: scanned=%d linked=%d skipped=%d panics=%d",
            elapsed,
            len(track_ids),
            applied,
            parser.stats["bad_ids"],
            parser.stats["panics"],
        )

    # Rbox Attribute values:  0 = normal playlist, 1 = folder, 4 = intelligent playlist
    # Frontend Type values:   "0" = folder, "1" = normal playlist, "4" = intelligent playlist
    # We must remap 0↔1 to match what PlaylistNode expects.
    ATTR_TO_TYPE: ClassVar[dict[int, str]] = {0: "1", 1: "0", 4: "4"}

    def _playlist_node(self, pl) -> dict:
        """Normalise one rbox DjmdPlaylist row into the dict shape the frontend expects."""
        # rbox 0.1.7+ exposes `attribute` as a `builtins.PlaylistType` enum
        # object that is NOT hashable, so `ATTR_TO_TYPE.get(attr, "1")`
        # raised TypeError on every load. Coerce to int via explicit
        # value/int casting.
        raw_attr = getattr(pl, "attribute", 0)
        try:
            attr = int(getattr(raw_attr, "value", raw_attr))
        except (TypeError, ValueError):
            attr = 0
        pl_type = self.ATTR_TO_TYPE.get(attr, "1")  # default to playlist

        parent_id = str(pl.parent_id) if pl.parent_id else "ROOT"
        if parent_id.lower() == "root":
            parent_id = "ROOT"

        # pyrekordbox may expose smart playlist XML as 'SmartList', 'smart_list', or
        # via a raw attribute — try all known names so intelligent playlists aren't empty.
        smart_list_xml = None
        if pl_type == "4":
            for attr_name in ("SmartList", "smart_list", "smartList", "criteria"):
                val = getattr(pl, attr_name, None)
                if val:
                    smart_list_xml = val
                    break
            if smart_list_xml is None:
                logger.debug(
                    f"Intelligent playlist '{pl.name}' has no smart_list XML. "
                    f"Available attrs: {[a for a in dir(pl) if not a.startswith('_')]}"
                )

        return {
            "ID": str(pl.id),
            "Name": pl.name,
            "ParentID": parent_id,
            "Type": pl_type,
            "Seq": pl.seq,
            # rbox mints a fresh uuid on every create, so this is NOT a re-run
            # key. It is a second identity: a stored playlist ID whose UUID has
            # changed points at a different playlist than the one we projected.
            "UUID": getattr(pl, "uuid", None),
            "smart_list": smart_list_xml,
        }

    def _load_playlists(self):
        self.playlists = []
        raw_playlists = self.db.get_playlists()

        for pl in raw_playlists:
            # Update status for frontend feedback
            self.loading_status = f"Loading: {pl.name}"
            self.playlists.append(self._playlist_node(pl))

        # Ensure playlists are sorted by Seq for baseline
        self.playlists.sort(key=lambda x: x.get("Seq", 0))

    def _load_playlist_tracks(self):
        """Batch-load all playlist contents using rbox's native methods."""
        logger.info("Caching all playlist tracks via rbox...")
        try:
            self.playlists_tracks.clear()
            playlists = self.db.get_playlists()
            count = 0
            for pl in playlists:
                pid = str(pl.id)
                # Correct method is db.get_playlist_songs(playlist_id)
                try:
                    songs = self.db.get_playlist_songs(pl.id)
                    for s in songs:
                        # s is usually djmdSongPlaylist entry, which has content_id
                        if hasattr(s, "content_id"):
                            self.playlists_tracks[pid].append(str(s.content_id))
                            count += 1
                except Exception as e:
                    logger.warning(
                        "live_database: get_playlist_songs(%s) failed — skipping (%s)",
                        pid,
                        e,
                    )
                    continue

            logger.info(f"Loaded {count} playlist track mappings via rbox.")
        except Exception as e:
            logger.error(f"Failed to load playlist tracks via rbox: {e}")

    def _finalize_ui_metadata(self):
        artist_counts = defaultdict(int)
        genre_counts = defaultdict(int)
        artist_artworks = {}
        for t in self.tracks.values():
            if t.get("Artist"):
                track_artists = self._split_artists(t["Artist"])
                for artist in track_artists:
                    artist_counts[artist] += 1
                    # Capture first available artwork for this artist
                    if artist not in artist_artworks and t.get("Artwork"):
                        artist_artworks[artist] = t["Artwork"]

            if t.get("Genre"):
                genre_counts[t["Genre"]] += 1

        self.artists = []
        threshold = 0
        try:
            from .services import SettingsManager

            threshold = SettingsManager.load().get("artist_view_threshold", 0)
        except (OSError, ValueError, KeyError, AttributeError) as e:
            logger.warning(
                "live_database: failed to load artist_view_threshold — using 0 (%s)",
                e,
            )

        for i, (name, count) in enumerate(sorted(artist_counts.items())):
            if count >= threshold:
                self.artists.append(
                    {
                        "id": f"art_{i}",
                        "name": name,
                        "track_count": count,
                        "Artwork": artist_artworks.get(name, ""),
                    }
                )
        self.genres = [
            {"id": f"gen_{i}", "name": name, "track_count": count}
            for i, (name, count) in enumerate(sorted(genre_counts.items()))
        ]

    def get_all_labels(self) -> list[dict[str, Any]]:
        label_counts = defaultdict(int)
        label_artworks = {}
        for t in self.tracks.values():
            label = t.get("Label")
            if label:
                normalized = self._normalize_artist_name(
                    label
                )  # Use same normalization for simplicity
                label_counts[normalized] += 1
                if normalized not in label_artworks and t.get("Artwork"):
                    label_artworks[normalized] = t["Artwork"]

        return [
            {
                "id": f"lbl_{i}",
                "name": name,
                "track_count": count,
                "Artwork": label_artworks.get(name, ""),
            }
            for i, (name, count) in enumerate(sorted(label_counts.items()))
            if count >= 0  # Respect threshold?
        ]

    def get_all_albums(self) -> list[dict[str, Any]]:
        album_counts = defaultdict(int)
        album_artworks = {}
        for t in self.tracks.values():
            album = t.get("Album")
            if album:
                album_counts[album] += 1
                if album not in album_artworks and t.get("Artwork"):
                    album_artworks[album] = t["Artwork"]

        return [
            {
                "id": f"alb_{i}",
                "name": name,
                "track_count": count,
                "Artwork": album_artworks.get(name, ""),
            }
            for i, (name, count) in enumerate(sorted(album_counts.items()))
        ]

    def _split_artists(self, artist_str):
        if not artist_str:
            return []
        # Split by common separators: , & / ; feat. ft. vs. with
        # Case insensitive regex for feat/ft/vs/with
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
                "live_database: artist-name mapping failed for %r (%s)",
                name,
                e,
            )

        # 1. Strip leading numbers like "01 ", "1. ", "02-", "1 "
        name = re.sub(r"^\d{1,2}[\s.-]+", "", name)

        # 2. Strip common prefixes (case insensitive) - anywhere near the start
        name = re.sub(r"(?i)^.*(supported by|premiere:?|exclusive:?|dj\s+)\s*", "", name)

        # 3. Strip common suffixes (case insensitive)
        # Avoid stripping if it's part of the name (e.g. "The Edit"), so we use boundaries or specific patterns
        name = re.sub(
            r"(?i)\s+(re-?edit|edit|r[em]+ix|rework|bootleg|flip|cut|vip)\s*.*$", "", name
        )

        return name.strip()

    def get_all_tracks(self) -> list[dict[str, Any]]:
        return list(self.tracks.values())

    def get_tracks_by_artist(self, aid: str) -> list[dict[str, Any]]:
        # find artist name by id
        artist_name = next((a["name"] for a in self.artists if a["id"] == aid), None)
        if not artist_name:
            return []
        return [
            t
            for t in self.tracks.values()
            if artist_name in self._split_artists(t.get("Artist", ""))
        ]

    def get_tracks_by_label(self, aid: str) -> list[dict[str, Any]]:
        label_name = next((l["name"] for l in self.get_all_labels() if l["id"] == aid), None)
        if not label_name:
            return []
        return [
            t
            for t in self.tracks.values()
            if self._normalize_artist_name(t.get("Label", "")) == label_name
        ]

    def get_tracks_by_album(self, aid: str) -> list[dict[str, Any]]:
        album_name = next((a["name"] for a in self.get_all_albums() if a["id"] == aid), None)
        if not album_name:
            return []
        return [t for t in self.tracks.values() if t.get("Album") == album_name]

    def get_playlist_tree(self) -> list[dict[str, Any]]:
        if not self.playlists:
            return []

        # 1. Map all nodes
        node_map = {r["ID"]: {**r, "Children": []} for r in self.playlists}
        tree = []

        # 2. Build Tree
        for r in self.playlists:
            pid = r["ParentID"]
            if pid in node_map:
                node_map[pid]["Children"].append(node_map[r["ID"]])
            elif str(pid).upper() == "ROOT":
                tree.append(node_map[r["ID"]])

        # 3. Sort nodes by Seq
        for node in node_map.values():
            if node["Children"]:
                node["Children"].sort(key=lambda x: x.get("Seq", 0))
        tree.sort(key=lambda x: x.get("Seq", 0))

        # 4. Log initial tree state
        logger.info(f"Tree built. Root nodes: {len(tree)}")
        if len(tree) == 1:
            root = tree[0]
            logger.info(
                f"Single root detected: Name='{root['Name']}', Type='{root.get('Type')}', Children={len(root['Children'])}"
            )

            # Smart Unwrap: Hoist children if root is a generic container
            # (root.get("Name") may be None for an unnamed playlist → guard .lower)
            if (root.get("Name") or "").lower() in ["root", "library", "collection", "playlists"]:
                if root["Children"]:
                    logger.info(f"Hoisting children of generic root: {root['Name']}")
                    return root["Children"]

        return tree

    def get_playlist_tracks(self, pid: str) -> list[dict[str, Any]]:
        try:
            # Pre-calculate parent-child mapping for speed
            parent_to_children = defaultdict(list)
            for p in self.playlists:
                p_pid = str(p["ParentID"])
                parent_to_children[p_pid].append(p)

            # Check if it's a folder (Type 0 OR has children)
            node = next((p for p in self.playlists if str(p["ID"]) == str(pid)), None)

            is_folder = False
            if (node and str(node.get("Type")) == "0") or str(pid) in parent_to_children:
                is_folder = True

            # Recursive collection for Folders
            if is_folder:
                logger.info(
                    f"Recursively fetching tracks for folder: {node['Name'] if node else pid}"
                )

                # 1. Collect all node IDs in the tree (including self)
                all_node_ids = [str(pid)]
                queue = [str(pid)]
                while queue:
                    current_pid = queue.pop(0)
                    for child in parent_to_children.get(current_pid, []):
                        child_id = str(child["ID"])
                        all_node_ids.append(child_id)
                        # If it has children, explore it too
                        if child_id in parent_to_children:
                            queue.append(child_id)

                # 2. Fetch tracks for ALL nodes in the set
                all_tracks = {}  # Use dict to deduplicate by ID
                for nid in all_node_ids:
                    cids = self.playlists_tracks.get(nid, [])
                    for cid in cids:
                        if cid in self.tracks:
                            all_tracks[cid] = self.tracks[cid]

                logger.info(f"Total tracks collected from folder {pid}: {len(all_tracks)}")
                return list(all_tracks.values())

            # 3. Intelligent Playlist (Type 4)
            if str(node.get("Type")) == "4":
                xml_rules = node.get("smart_list")
                logger.info(f"Generating dynamic content for Intelligent Playlist: {node['Name']}")
                return self._get_smart_playlist_tracks(xml_rules)

            # 4. Regular Playlist
            cids = self.playlists_tracks.get(str(pid), [])
            if not cids:
                return []

            # Preserve order from items
            result = [self.tracks[cid] for cid in cids if cid in self.tracks]

            logger.info(f"Found {len(result)} tracks for playlist {pid} from cache")
            return result
        except Exception as e:
            logger.error(f"Failed to get tracks for playlist {pid}: {e}")
            return []

    def _get_smart_playlist_tracks(self, xml_rules):
        """Filters the entire library based on Intelligent Playlist rules."""
        if not xml_rules:
            logger.warning("_get_smart_playlist_tracks: No xml_rules provided")
            return []

        rules = self._parse_smart_rules(xml_rules)
        if not rules:
            logger.warning("_get_smart_playlist_tracks: Failed to parse rules")
            return []

        logger.debug(f"Filtering with rules: {rules}")
        filtered = []
        for _tid, track in self.tracks.items():
            if self._apply_smart_rules(track, rules):
                filtered.append(track)

        logger.debug(f"Dynamic filter complete. Found {len(filtered)} matches.")
        return filtered

    def _parse_smart_rules(self, xml_str):
        try:
            root = ET.fromstring(xml_str)
            logical_op = int(root.get("LogicalOperator", "1"))
            conditions = []
            for cond in root.findall("CONDITION"):
                # Rekordbox uses PropertyName, not RuleId in some versions/XML formats
                rule_id = cond.get("PropertyName") or cond.get("RuleId")
                conditions.append(
                    {
                        "RuleId": rule_id,
                        "Operator": int(cond.get("Operator", "1")),
                        "ValueLeft": cond.get("ValueLeft"),
                        "ValueRight": cond.get("ValueRight"),
                        "ValueUnit": cond.get("ValueUnit"),
                    }
                )
            res = {"op": logical_op, "conditions": conditions}
            # logger.info(f"Parsed smart rules: {res}")
            return res
        except Exception as e:
            logger.error(f"Error parsing smart list XML: {e}")
            return None

    def _apply_smart_rules(self, track, rules):
        logical_op = rules["op"]
        conditions = rules["conditions"]

        if not conditions:
            return True

        # logger.debug(f"Applying rules to track: {track.get('Title')}")

        # LogicalOperator 1 = all conditions, 2 = any (Rekordbox)
        if logical_op == 1:
            return all(self._check_condition(track, cond) for cond in conditions)
        else:
            return any(self._check_condition(track, cond) for cond in conditions)

    # Rekordbox intelligent-list rules (djmdPlaylist.SmartList, <CONDITION Operator=...>).
    # Operator codes as Rekordbox writes them (same table as pyrekordbox db6/smartlist.py):
    # 1 is, 2 is not, 3 greater, 4 less, 5 in range, 6 in the last, 7 not in the last,
    # 8 contains, 9 does not contain, 10 starts with, 11 ends with. myTag uses 8 / 9.
    # Measured 2026-11-28 on a 5041-track library: the older table here (1 = contains,
    # 3 = equals, 4 = not equals) got 13 of its 38 intelligent lists wrong.
    SMART_PROPERTIES: ClassVar[dict[str, tuple[str, str]]] = {
        "artist": ("Artist", "text"),
        "album": ("Album", "text"),
        "genre": ("Genre", "text"),
        "label": ("Label", "text"),
        "key": ("Key", "text"),
        "name": ("Title", "text"),
        "comments": ("Comment", "text"),
        "remixedBy": ("Remixer", "text"),
        "producer": ("Composer", "text"),
        "fileName": ("path", "file"),
        "bpm": ("BPM", "bpm"),
        "rating": ("Rating", "number"),
        "grouping": ("ColorID", "number"),  # Rekordbox colour label
        "duration": ("TotalTime", "number"),  # seconds
        "counter": ("PlayCount", "number"),
        "year": ("ReleaseYear", "number"),
        "stockDate": ("StockDate", "date"),
        "myTag": ("TagIDs", "tag"),
        "title": ("Title", "text"),  # spellings older app code wrote
        "comment": ("Comment", "text"),
    }
    _SMART_UNIT_DAYS: ClassVar[dict[str, int]] = {"day": 1, "week": 7, "month": 30, "year": 365}

    def _check_condition(self, track, cond):
        prop = self.SMART_PROPERTIES.get(cond["RuleId"])
        if not prop:
            logger.debug("_check_condition: unknown rule_id=%r — skipped", cond["RuleId"])
            return False
        field, kind = prop
        op = cond["Operator"]
        val_l = cond["ValueLeft"] or ""
        val_r = cond["ValueRight"] or ""
        value = track.get(field)

        if kind == "tag":
            # SmartList XML carries large ids as signed 32-bit ("-315944554"); rbox
            # hands out the unsigned form ("3979022742"). Same bit pattern.
            try:
                n = int(val_l)
                tag = str(n & 0xFFFFFFFF) if n < 0 else str(n)
            except ValueError:
                tag = val_l
            has = tag in (value or [])
            return has if op == 8 else (not has if op == 9 else False)

        if kind in ("text", "file"):
            text = str(value or "")
            if kind == "file":
                text = Path(text.replace("\\", "/")).name
            text, needle = text.casefold(), val_l.casefold()
            if op == 1:
                return text == needle
            if op == 2:
                return text != needle
            if op == 8:
                return needle in text
            if op == 9:
                return needle not in text
            if op == 10:
                return text.startswith(needle)
            if op == 11:
                return text.endswith(needle)
            return False

        if kind == "date":
            day = str(value or "")[:10]
            if not day:
                return False
            if op in (6, 7):
                days = self._SMART_UNIT_DAYS.get(str(cond.get("ValueUnit") or "").lower())
                try:
                    cutoff = date.fromordinal(date.today().toordinal() - int(val_l) * days)
                except (TypeError, ValueError):
                    return False
                return (day >= cutoff.isoformat()) if op == 6 else (day < cutoff.isoformat())
            left, right = val_l[:10], val_r[:10]
            return {
                1: day == left,
                2: day != left,
                3: day > left,
                4: day < left,
                5: left <= day <= right,
            }.get(op, False)

        # Numbers. An empty value counts as 0 ("rating is <empty>" = no stars).
        try:
            num = float(value or 0)
            left = float(val_l or 0)
            right = float(val_r or 0)
        except (TypeError, ValueError):
            return False
        if kind == "bpm":
            num = round(num * 100)  # rules store BPM x 100
        return {
            1: num == left,
            2: num != left,
            3: num > left,
            4: num < left,
            5: left <= num <= right,
        }.get(op, False)

    def get_track_details(self, tid: str) -> dict[str, Any] | None:
        return self.tracks.get(tid)

    @staticmethod
    def import_refusal(path: str | Path) -> str | None:
        """Why a file cannot become a row of the Rekordbox library, None when it can."""
        suffix = Path(path).suffix.lower()
        if suffix in _RBOX_FILE_TYPES:
            return None
        return (
            f"The Rekordbox library cannot hold {suffix or 'such'} files. Switch on "
            "'Convert on import' in the import panel, for example to AIFF."
        )

    def add_track(self, track_data: dict[str, Any]) -> str | None:
        path = track_data.get("path")
        if not path:
            raise ValueError("Track path missing")
        refusal = self.import_refusal(path)
        if refusal:
            raise ValueError(refusal)

        try:
            # 1. Create content entry in master.db
            logger.info(f"Creating content entry in master.db for: {path}")
            item = self.db.create_content(path)
            tid = str(item.id)

            # 2. Text metadata. BPM, length and key are not user-editable fields
            # (update_track_metadata refuses them), so step 2b writes them directly.
            updates = {
                k: track_data[k]
                for k in ("Title", "Artist", "Album", "Genre", "Comment")
                if track_data.get(k) is not None
            }

            if updates:
                self.update_track_metadata(tid, updates)

            # 2b. The analysis columns Rekordbox, the track list and the USB export read.
            # Without them an imported track showed BPM 0 after a reload and reached
            # the stick with bpmx100 = 0 and length = 0.
            written = self._write_import_analysis_columns(tid, track_data)

            # 3. Cache the new track locally, with what master.db really holds
            self.tracks[tid] = {
                "ID": tid,
                "Title": track_data.get("Title", ""),
                "Artist": track_data.get("Artist", ""),
                "Album": track_data.get("Album", ""),
                "BPM": written.get("BPM", 0.0),
                "Key": written.get("Key", ""),
                "Bitrate": written.get("Bitrate", 0),
                "SampleRate": written.get("SampleRate", 0),
                "path": path,
                "TotalTime": written.get("TotalTime", 0.0),
                "beatGrid": track_data.get("beatGrid", []),
                "Comment": track_data.get("Comment", ""),
                "Artwork": track_data.get("Artwork", ""),
            }

            return tid
        except Exception as e:
            error_msg = str(e)
            if "Path is not unique" in error_msg:
                logger.warning(f"Duplicate track path: {path}")
                raise ValueError(f"Track already exists in Rekordbox: {os.path.basename(path)}")

            logger.error(f"Failed to add track to live DB: {e}")
            raise e

    @staticmethod
    def _import_key_id(track_data: dict[str, Any]) -> int | None:
        """Engine key id (1-12 major, 13-24 minor) for an import's analysis, else None."""
        from .analysis_db_writer import rekordbox_key_name

        key_id = track_data.get("KeyID")
        if rekordbox_key_name(key_id):
            return key_id
        # Fallback: the engine's short key ("C#m", "A"), sharps as the engine spells them.
        m = re.fullmatch(r"([A-G])(#?)(m?)", str(track_data.get("Key") or "").strip())
        if not m:
            return None
        pitch = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
        root = m.group(1) + m.group(2)
        if root not in pitch:  # "E#", "B#"
            return None
        return pitch.index(root) + 1 + (12 if m.group(3) else 0)

    def _import_key_name(self, track_data: dict[str, Any]) -> str | None:
        """Key name for an import's analysis as the library spells it ("Am" or "8A"), else None.

        Notation and name come from the analysis writer (``library_key_name``), so an
        import and a later re-analysis store the same text for the same key.
        """
        from .analysis_db_writer import library_key_name

        key_id = self._import_key_id(track_data)
        if key_id is None:
            return None
        notation = self.get_analysis_writer().key_notation()
        return library_key_name(key_id, notation, track_data.get("Camelot"))

    def _write_import_analysis_columns(
        self, tid: str, track_data: dict[str, Any]
    ) -> dict[str, Any]:
        """Write BPM (centi-BPM), length (whole seconds), FileType, BitRate, SampleRate,
        BitDepth and key into a new row; rbox ``create_content`` leaves all of them empty.

        Returns the values that landed as cache fields (``BPM``, ``TotalTime``, ``Key``,
        ``Bitrate``, ``SampleRate``); a refused write is logged and leaves them out, so the
        cache never shows a BPM master.db does not hold. ``analysed`` /
        ``AnalysisDataPath`` stay untouched here: they belong to ANLZ files, which
        ``attach_import_anlz`` writes.

        FileType comes from the file's extension (``library_format_swap.file_type_for``):
        rbox ``create_content`` leaves 0 for an mp3, where Rekordbox writes 1. Never
        from other library rows: some still carry an old wrong code (AIFF = 6).
        """
        from .database import db_lock
        from .library_format_swap import file_type_for

        try:
            bpm = float(track_data.get("BPM") or 0)
            length = float(track_data.get("TotalTime") or 0)
        except (TypeError, ValueError):
            bpm, length = 0.0, 0.0
        key_name = self._import_key_name(track_data)
        file_type = file_type_for(str(track_data.get("path") or ""))
        audio: dict[str, int] = {}
        for field, column in (
            ("Bitrate", "bit_rate"),
            ("SampleRate", "sample_rate"),
            ("BitDepth", "bit_depth"),
        ):
            try:
                audio[column] = int(track_data.get(field) or 0)
            except (TypeError, ValueError):
                audio[column] = 0

        out: dict[str, Any] = {}
        try:
            with db_lock():
                item = self.db.get_content_by_id(tid)
                if item is None:
                    raise LookupError(f"content {tid} vanished after create_content")
                if bpm > 0:
                    item.bpm = round(bpm * 100)
                if length > 0:
                    item.length = max(1, round(length))
                if file_type:
                    item.file_type = file_type
                for column, value in audio.items():
                    if value:
                        setattr(item, column, value)
                if bpm > 0 or length > 0 or file_type or any(audio.values()):
                    self.db.update_content(item)
                    out["Bitrate"], out["SampleRate"] = audio["bit_rate"], audio["sample_rate"]
                    if bpm > 0:
                        out["BPM"] = round(bpm * 100) / 100.0
                    if length > 0:
                        out["TotalTime"] = float(max(1, round(length)))
                if key_name:
                    self.db.update_content_key(tid, key_name)
                    out["Key"] = key_name
        except Exception as e:  # rbox raises its own error types
            logger.error(
                "op=import_analysis_columns tid=%s bpm=%s length=%s file_type=%s key=%s err=%s",
                tid,
                bpm,
                length,
                file_type,
                key_name,
                e,
            )
        else:
            logger.info(
                "op=import_analysis_columns tid=%s bpm=%s length=%s file_type=%s key=%s",
                tid,
                out.get("BPM"),
                out.get("TotalTime"),
                file_type,
                out.get("Key"),
            )
        return out

    def refresh_file_size(self, tid: str, path: str | Path) -> None:
        """Set the row's FileSize to what ``path`` has now. rbox reads the size in
        ``create_content``; the import writes BPM and key into the file's tags after that."""
        from .database import db_lock

        try:
            size = Path(path).stat().st_size
            with db_lock():
                item = self.db.get_content_by_id(str(tid))
                if item is not None and item.file_size != size:
                    item.file_size = size
                    self.db.update_content(item)
        except Exception as e:  # rbox raises its own error types
            logger.warning("op=refresh_file_size tid=%s err=%s", tid, e)

    def attach_import_anlz(self, tid: str, analysis_result: dict[str, Any]) -> str | None:
        """Write a new track's ANLZ trio into Rekordbox's share and record it in master.db.

        The dir is the one Rekordbox itself uses for the row's uuid
        (``analysis_db_writer.rekordbox_anlz_rel_path``), so Rekordbox, ``analyze-full``
        and the USB export find the files the same way as for a track Rekordbox
        analysed. Sets ``AnalysisDataPath`` and ``analysed`` only once the ``.DAT`` is
        on disk. A row that already records a path is left alone.

        Returns the recorded ``AnalysisDataPath`` or None (nothing written).
        """
        from .analysis_db_writer import REKORDBOX_ANALYSED, rekordbox_anlz_rel_path
        from .anlz_writer import write_anlz_files
        from .database import db_lock

        tid = str(tid)
        try:
            item = self.db.get_content_by_id(tid)
        except Exception as e:  # rbox raises its own error types
            logger.error("op=attach_import_anlz tid=%s read failed: %s", tid, e)
            return None
        if item is None or getattr(item, "analysis_data_path", None):
            return None
        rel = rekordbox_anlz_rel_path(getattr(item, "uuid", None))
        share = self.db.share_directory()
        if not rel or not share:
            logger.warning("op=attach_import_anlz tid=%s no uuid or share dir", tid)
            return None
        share_root = Path(share).resolve()
        anlz_dir = (share_root / rel.lstrip("/")).parent
        if not anlz_dir.is_relative_to(share_root):
            logger.error("op=attach_import_anlz tid=%s dir escapes the share", tid)
            return None

        try:
            anlz_dir.mkdir(parents=True, exist_ok=True)
            paths = write_anlz_files(
                anlz_dir=str(anlz_dir),
                track_path=str(getattr(item, "folder_path", "") or ""),
                analysis_result=analysis_result,
                filename_base="ANLZ0000",
            )
        except Exception as e:  # anlz_writer raises from struct / numpy / OSError
            logger.error("op=attach_import_anlz tid=%s ANLZ write failed: %s", tid, e)
            self._discard_anlz(anlz_dir, {})  # only the dirs, if they are empty
            return None
        if "dat" not in paths:
            logger.error("op=attach_import_anlz tid=%s no .DAT written", tid)
            self._discard_anlz(anlz_dir, paths)
            return None

        try:
            with db_lock():
                item = self.db.get_content_by_id(tid)
                if item is None or getattr(item, "analysis_data_path", None):
                    # Gone, or recorded by someone else meanwhile: leave the row alone.
                    self._discard_anlz(anlz_dir, paths)
                    return None
                item.analysis_data_path = rel
                item.analysed = REKORDBOX_ANALYSED
                self.db.update_content(item)
        except Exception as e:  # rbox raises its own error types
            logger.error("op=attach_import_anlz tid=%s master.db write failed: %s", tid, e)
            self._discard_anlz(anlz_dir, paths)
            return None
        logger.info("op=attach_import_anlz tid=%s path=%s", tid, rel)
        return rel

    @staticmethod
    def _discard_anlz(anlz_dir: Path, paths: dict[str, str]) -> None:
        """Remove ANLZ files this import just wrote that no master.db row points to."""
        for f in paths.values():
            try:
                Path(f).unlink(missing_ok=True)
            except OSError as e:
                logger.warning("op=attach_import_anlz unlink %s failed: %s", f, e)
        for d in (anlz_dir, anlz_dir.parent):  # rmdir only succeeds on an empty dir
            try:
                d.rmdir()
            except OSError:
                break

    def delete_track(self, tid: str) -> bool:
        """Always False: rbox 0.1.7 cannot delete a djmdContent row.

        The old version removed the track from the in-memory cache and the playlists
        (and crashed on string entries there), so the UI showed it gone until the
        next reload. The routes now answer 409 in live mode before reaching this.
        """
        logger.warning("op=delete_track tid=%s refused: live library has no content delete", tid)
        return False

    def update_track_comment(self, tid: str, comment: str) -> bool:
        return self.update_track_metadata(tid, {"Comment": comment})

    def update_track_path(self, tid: str, new_path: str) -> bool:
        """Point a row at its renamed file: ``FolderPath`` (full path) + ``FileNameL``.

        Same two columns ``library_format_swap`` writes when it relinks a row, the path
        with forward slashes as Rekordbox stores it. False (cache untouched) when the row
        is unknown or the write fails.
        """
        from .database import db_lock

        tid = str(tid)
        target = Path(new_path)
        try:
            with db_lock():
                item = self.db.get_content_by_id(tid)
                if item is None:
                    logger.warning("op=update_track_path tid=%s unknown row", tid)
                    return False
                item.folder_path = target.as_posix()
                item.file_name_l = target.name
                self.db.update_content(item)
        except Exception as e:  # rbox raises its own MasterDbError (no common base)
            logger.error("op=update_track_path tid=%s write failed: %s", tid, e)
            return False
        if tid in self.tracks:
            self.tracks[tid]["path"] = target.as_posix()
        return True

    def update_track_metadata(self, tid: str, updates: dict[str, Any]) -> bool:
        """Write ``updates`` to one master.db row. True once every field landed.

        Raises ``UnsupportedTrackFields`` for a key outside ``LIVE_WRITABLE_FIELDS`` and
        ``InvalidTrackFieldValue`` for a wrong type or range (``app.track_fields``), both
        before the row is even read, so a refused update leaves it untouched.
        """
        updates = normalise_track_updates(updates, "live")
        try:
            tid = str(tid)
            logger.info(f"Updating metadata for track ID: '{tid}'")
            item = self.db.get_content_by_id(tid)
            if not item:
                logger.error(f"Track {tid} not found in DB")
                raise UnknownTrackIds([tid])

            changed = False
            # 1. Direct fields
            if "Title" in updates:
                item.title = str(updates["Title"])
                changed = True
            if "Comment" in updates:
                item.commnt = str(updates["Comment"])
                changed = True
            if "Rating" in updates:
                item.rating = updates["Rating"]
                changed = True
            if "ColorID" in updates:
                try:
                    item.color_id = updates["ColorID"]
                except TypeError:
                    # rbox 0.1.7 types DjmdContent.color_id as Optional[str] (_rbox.pyi);
                    # PyO3 raises TypeError for an int. master.db stores it as INTEGER.
                    item.color_id = str(updates["ColorID"])
                changed = True

            if changed:
                logger.info(f"Applying direct field updates for track {tid}...")
                self.db.update_content(item)
                logger.info(f"DB update_content successful for {tid}")

                # Update in-memory cache
                if tid in self.tracks:
                    if "Title" in updates:
                        self.tracks[tid]["Title"] = str(updates["Title"])
                    if "Comment" in updates:
                        self.tracks[tid]["Comment"] = updates["Comment"]
                    if "Rating" in updates:
                        self.tracks[tid]["Rating"] = updates["Rating"]
                    if "ColorID" in updates:
                        self.tracks[tid]["ColorID"] = updates["ColorID"]
                logger.info(f"Cache updated for {tid}")

            # 2. Relationship fields (rbox handles joins/inserts)
            if "Artist" in updates:
                logger.info(f"Updating Artist for {tid}...")
                self.db.update_content_artist(str(tid), updates["Artist"])
                if tid in self.tracks:
                    self.tracks[tid]["Artist"] = updates["Artist"]
            if "Genre" in updates:
                logger.info(f"Updating Genre for {tid}...")
                self.db.update_content_genre(str(tid), updates["Genre"])
                if tid in self.tracks:
                    self.tracks[tid]["Genre"] = updates["Genre"]
            if "Album" in updates:
                logger.info(f"Updating Album for {tid}...")
                self.db.update_content_album(str(tid), updates["Album"])
                if tid in self.tracks:
                    self.tracks[tid]["Album"] = updates["Album"]

            logger.info(f"Update sequence complete for {tid}")
            return True
        except Exception as e:
            logger.error(f"Failed to update track metadata {tid}: {e}")
            raise e

    # The master.db column each user-editable field lands in. Artist / Genre / Album are
    # the row's foreign key, which update_content_artist & co. repoint; a restore sets
    # the old id back. An artist / genre / album row such a call created stays behind,
    # unreferenced.
    _RESTORE_COLUMNS: ClassVar[dict[str, str]] = {
        "Title": "title",
        "Comment": "commnt",
        "Rating": "rating",
        "ColorID": "color_id",
        "Artist": "artist_id",
        "Genre": "genre_id",
        "Album": "album_id",
    }

    def update_tracks_metadata(self, track_ids: list[str], updates: dict[str, Any]) -> bool:
        """Write ``updates`` to every row in ``track_ids``, all or nothing. True when done.

        Refuses before the first write: ``TrackFieldError`` for a field or value
        (``app.track_fields``), ``UnknownTrackIds`` naming every id master.db lacks.
        rbox commits each call on its own, so a write that fails partway (rbox error)
        writes the rows this call touched back from snapshots read before its first
        write, then raises ``TrackWriteFailed``.
        """
        from .database import db_lock

        updates = normalise_track_updates(updates, "live")
        ids = list(dict.fromkeys(str(t) for t in track_ids))
        columns = [self._RESTORE_COLUMNS[k] for k in updates]
        with db_lock():
            snapshots: dict[str, dict[str, Any]] = {}
            cached_before: dict[str, dict[str, Any]] = {}
            unknown: list[str] = []
            for tid in ids:
                item = self.db.get_content_by_id(tid)
                if item is None:
                    unknown.append(tid)
                    continue
                snapshots[tid] = {col: getattr(item, col, None) for col in columns}
                cached = self.tracks.get(tid)
                if cached is not None:
                    cached_before[tid] = {k: cached.get(k, _MISSING) for k in updates}
            if unknown:
                logger.warning("op=update_tracks_metadata unknown ids=%s", unknown[:10])
                raise UnknownTrackIds(unknown)
            if not updates:
                return True

            touched: list[str] = []
            for tid in ids:
                touched.append(tid)
                try:
                    self.update_track_metadata(tid, updates)
                except Exception as e:  # rbox raises its own error types
                    restored, unrestored = self._restore_rows(touched, snapshots, cached_before)
                    logger.error(
                        "op=update_tracks_metadata failed tid=%s fields=%s restored=%d "
                        "unrestored=%s err=%s",
                        tid,
                        ",".join(updates),
                        len(restored),
                        unrestored,
                        e,
                    )
                    raise TrackWriteFailed(tid, e, restored, unrestored) from e
        return True

    def _restore_rows(
        self,
        tids: list[str],
        snapshots: dict[str, dict[str, Any]],
        cached_before: dict[str, dict[str, Any]],
    ) -> tuple[list[str], list[str]]:
        """Write each row's snapshot back, newest first. Returns ``(restored, unrestored)``.

        The cache follows a row only once master.db holds the old values again.
        """
        restored: list[str] = []
        unrestored: list[str] = []
        for tid in reversed(tids):
            try:
                item = self.db.get_content_by_id(tid)
                if item is None:
                    raise LookupError(f"content {tid} vanished")
                for col, value in snapshots[tid].items():
                    setattr(item, col, value)
                self.db.update_content(item)
            except Exception as e:  # rbox raises its own error types
                logger.error("op=update_tracks_metadata restore tid=%s err=%s", tid, e)
                unrestored.append(tid)
                continue
            restored.append(tid)
            cached = self.tracks.get(tid)
            if cached is not None:
                for key, value in cached_before.get(tid, {}).items():
                    if value is _MISSING:
                        cached.pop(key, None)
                    else:
                        cached[key] = value
        return restored, unrestored

    # ── MyTag (Pioneer "My Tag") read/write ────────────────────────────────
    # rbox's wheel API for MyTag write hasn't been used elsewhere in this
    # codebase, so version-to-version method names may differ. We probe a
    # set of plausible names and surface a clear error if none of them work.
    # Reads use the snapshot loaded by `_load_mytags()` (no extra DB hit).

    def list_mytags(self) -> list[dict[str, Any]]:
        """Return the MyTags as [{id, name, group}, …], without the groups themselves.

        ``group`` is the name of the group a tag sits in, None without one: two groups
        can hold a tag of the same name.
        """
        return [
            {"id": tid, "name": name, "group": self.mytag_groups.get(tid)}
            for tid, name in self.tag_id_to_name.items()
            if tid not in self.mytag_group_ids
        ]

    def get_track_mytags(self, tid: str) -> list[dict[str, Any]]:
        """Return MyTag IDs assigned to the given track."""
        tid = str(tid)
        ids = list(self.track_to_tag_ids.get(tid, []))
        return [{"id": i, "name": self.tag_id_to_name.get(i, "?")} for i in ids]

    def _try_call(self, names, *args, **kwargs):
        """Call the first method on self.db that exists. Return (ok, result, last_err)."""
        last = None
        for name in names:
            fn = getattr(self.db, name, None)
            if callable(fn):
                try:
                    return True, fn(*args, **kwargs), None
                except Exception as exc:
                    last = exc
                    logger.warning("rbox.%s(%s) raised: %s", name, args, exc)
        return False, None, last

    # rbox 0.1.7's MasterDb reads MyTags (get_my_tag*) but has no writer for them,
    # so every write below raises today (measured 2026-11-28). The name probes keep
    # a later rbox with a writer working; the cache changes only for what was written.
    _MYTAG_ADD = (
        "add_to_my_tag",
        "add_song_to_my_tag",
        "create_my_tag_song",
        "add_content_to_my_tag",
        "add_my_tag_song",
    )
    _MYTAG_REMOVE = (
        "remove_from_my_tag",
        "delete_my_tag_song",
        "delete_song_from_my_tag",
        "remove_content_from_my_tag",
        "remove_my_tag_song",
    )

    def create_mytag(self, name: str) -> str:
        """Create a new MyTag definition. Returns the new tag id."""
        from .database import db_lock

        with db_lock():
            ok, result, err = self._try_call(
                ["create_my_tag", "add_my_tag", "create_mytag", "add_mytag"],
                name,
            )
            if not ok:
                raise RuntimeError(f"rbox cannot write MyTags ({err or 'no create method'})")
            new_id = str(getattr(result, "id", result))
            self.tag_id_to_name[new_id] = name
        return new_id

    def delete_mytag(self, tag_id: str) -> bool:
        from .database import db_lock

        tag_id = str(tag_id)
        with db_lock():
            ok, _, err = self._try_call(["delete_my_tag", "remove_my_tag", "delete_mytag"], tag_id)
            if not ok:
                raise RuntimeError(f"rbox cannot write MyTags ({err or 'no delete method'})")
            self.tag_id_to_name.pop(tag_id, None)
            for cid, ids in list(self.track_to_tag_ids.items()):
                if tag_id in ids:
                    self._set_track_tag_cache(cid, [i for i in ids if i != tag_id])
        return True

    def _set_track_tag_cache(self, tid: str, ids: list[str]) -> None:
        """Point every cached view of one track's MyTags (smart lists read TagIDs) at ``ids``."""
        self.track_to_tag_ids[tid] = ids
        self.track_to_tags[tid] = [self.tag_id_to_name.get(i, "?") for i in ids]
        track = self.tracks.get(tid)
        if track is not None:
            track["TagIDs"] = ids
            track["MyTag"] = ", ".join(self.track_to_tags[tid])

    def _tag_song_call(self, names: tuple[str, ...], tag_id: str, tid: str) -> str | None:
        """Run one add/remove probe in either argument order. None on success, else the error."""
        ok, _, err = self._try_call(list(names), tag_id, tid)
        if not ok:
            ok, _, err = self._try_call(list(names), tid, tag_id)
        if ok:
            return None
        return str(err) if err else "rbox has no MyTag write method"

    def set_track_mytags(self, tid: str, tag_ids: list) -> dict:
        """Replace the set of MyTags on a track.

        Raises when any change was not written; the cache then holds exactly what
        was. (It used to answer success with an ``errors`` list and drop the tags it
        had failed to remove from the cache, so the view no longer matched master.db.)
        ``ValueError``, with nothing written, when a new id is a MyTag group.
        """
        from .database import db_lock

        tid = str(tid)
        wanted = {str(x) for x in tag_ids}
        added: list[str] = []
        removed: list[str] = []
        errors: list[dict[str, str]] = []
        with db_lock():
            before = list(self.track_to_tag_ids.get(tid, []))
            current = set(before)
            groups = sorted((wanted - current) & self.mytag_group_ids)
            if groups:
                names = ", ".join(self.tag_id_to_name.get(g, g) for g in groups)
                raise ValueError(f"{names} is a MyTag group. Only the tags in it can be assigned.")
            for tag_id in sorted(wanted - current):
                err = self._tag_song_call(self._MYTAG_ADD, tag_id, tid)
                if err is None:
                    added.append(tag_id)
                else:
                    errors.append({"tag_id": tag_id, "error": err})
            for tag_id in sorted(current - wanted):
                err = self._tag_song_call(self._MYTAG_REMOVE, tag_id, tid)
                if err is None:
                    removed.append(tag_id)
                else:
                    errors.append({"tag_id": tag_id, "error": err})
            if added or removed:
                kept = [i for i in before if i not in removed]
                self._set_track_tag_cache(tid, kept + added)
        if errors:
            raise RuntimeError(
                f"{len(errors)} MyTag change(s) not written "
                f"({len(added)} added, {len(removed)} removed): {errors[0]['error']}"
            )
        return {"added": added, "removed": removed, "errors": []}

    def get_analysis_writer(self):
        """
        Returns an AnalysisDBWriter instance bound to this database.
        Used for analyzing tracks and writing results back to master.db + ANLZ files.
        """
        from .analysis_db_writer import AnalysisDBWriter

        if not hasattr(self, "_analysis_writer") or self._analysis_writer is None:
            self._analysis_writer = AnalysisDBWriter(self)
        return self._analysis_writer

    def get_unanalyzed_track_ids(self) -> list:
        """Returns list of track IDs that have BPM=0 or no beatgrid."""
        return [tid for tid, t in self.tracks.items() if not t.get("BPM") or t["BPM"] <= 0]

    def rename_playlist(self, pid, new_name):
        try:
            self.db.rename_playlist(str(pid), new_name)
            # Update cache
            for p in self.playlists:
                if p["ID"] == str(pid):
                    p["Name"] = new_name
                    break
            return True
        except Exception as e:
            logger.error(f"Failed to rename playlist {pid}: {e}")
            return False

    @staticmethod
    def _seq_value_for(
        order: list[Any], moving: Any, target: Any, after: bool, attr: str = "seq"
    ) -> int:
        """The ``seq`` that puts ``moving`` right before / after ``target`` in ``order``.

        rbox's ``move_playlist`` / ``move_playlist_song`` take a seq VALUE, not a list
        position, and shift the rows between the old and the new value by one (verified
        on a master.db copy, 2026-11-14). Real libraries carry gaps and duplicates in
        those values, so a list index is not a seq. rbox refuses a value above the row
        count, hence the clamp.
        """
        old, t = int(getattr(moving, attr) or 0), int(getattr(target, attr) or 0)
        if after:
            new = t if old < t else t + 1
        else:
            new = t - 1 if old < t else t
        return max(1, min(new, len(order)))

    def _refresh_playlist_nodes(self) -> None:
        """Rebuild the playlist-tree cache from master.db (parents and seqs after a move)."""
        self.playlists = sorted(
            (self._playlist_node(pl) for pl in self.db.get_playlists()),
            key=lambda x: x.get("Seq", 0),
        )

    def move_playlist(self, pid, new_parent_id, target_id=None, position=None):
        """Move a playlist / folder into a parent, optionally right before/after a sibling.

        ``position`` "inside" drops it at the end of folder ``target_id``; "before" /
        "after" place it next to ``target_id`` in that node's parent; otherwise it goes
        to the end of ``new_parent_id``. ROOT is passed to rbox as "root": its
        ``parent_id=None`` means "keep the current parent", which is why moving back to
        ROOT never worked.
        """
        pid = str(pid)
        try:
            target = None
            if position == "inside" and target_id:
                parent = str(target_id)
            elif target_id and position in ("before", "after"):
                target = next((p for p in self.playlists if p["ID"] == str(target_id)), None)
                parent = str(target["ParentID"]) if target else str(new_parent_id or "ROOT")
            else:
                parent = str(new_parent_id or "ROOT")
            parent_arg = "root" if parent.upper() == "ROOT" else parent
            if parent_arg == pid:
                raise ValueError("a playlist cannot be moved into itself")

            current = next((p for p in self.playlists if p["ID"] == pid), None)
            current_parent = str(current["ParentID"]) if current else None
            if current_parent is None or current_parent.upper() != parent.upper():
                # seq=None appends: an explicit seq is checked against the OLD parent's
                # count, so it fails for an empty folder ("Invalid sequence number: 0").
                self.db.move_playlist(pid, seq=None, parent_id=parent_arg)

            if target is not None and target["ID"] != pid:
                order = sorted(
                    self.db.get_playlist_children(parent_arg), key=lambda r: int(r.seq or 0)
                )
                me = next((r for r in order if str(r.id) == pid), None)
                tgt = next((r for r in order if str(r.id) == target["ID"]), None)
                if me is not None and tgt is not None:
                    seq = self._seq_value_for(order, me, tgt, after=position == "after")
                    if seq != int(me.seq or 0):
                        self.db.move_playlist(pid, seq=seq)

            logger.info(
                "op=move_playlist pid=%s parent=%s target=%s position=%s",
                pid,
                parent_arg,
                target_id,
                position,
            )
            self._refresh_playlist_nodes()
            return True
        except Exception as e:
            logger.error(f"Failed to move playlist {pid}: {e}")
            return False

    def delete_playlist(self, pid):
        try:
            self.db.delete_playlist(str(pid))
            # Update cache
            self.playlists = [p for p in self.playlists if p["ID"] != str(pid)]
            return True
        except Exception as e:
            logger.error(f"Failed to delete playlist {pid}: {e}")
            return False

    def create_playlist(self, name, parent_id="ROOT", is_folder=False):
        try:
            target_parent = None if str(parent_id).upper() == "ROOT" else str(parent_id)
            if is_folder:
                new_pl = self.db.create_playlist_folder(name, target_parent)
            else:
                new_pl = self.db.create_playlist(name, target_parent)

            node_data = self._playlist_node(new_pl)
            if getattr(new_pl, "attribute", None) is None:
                # rbox normally echoes the attribute back on the created row; if a
                # future version stops, trust what the caller asked for rather than
                # silently filing a new folder as a playlist.
                node_data["Type"] = "0" if is_folder else "1"
            self.playlists.append(node_data)
            return node_data
        except Exception as e:
            logger.error(f"Failed to create playlist {name}: {e}")
            return None

    def _refresh_playlist_tracks(self, pid: str) -> None:
        """Re-read one playlist's track order into ``playlists_tracks``.

        ``get_playlist_tracks`` serves from that cache; without this an added track
        stayed invisible until the next library load.
        """
        self.playlists_tracks[str(pid)] = self.get_playlist_track_ids(pid)

    def add_track_to_playlist(self, pid, tid):
        try:
            # rbox uses create_playlist_song(playlist_id, track_id)
            self.db.create_playlist_song(str(pid), str(tid))
            self._refresh_playlist_tracks(pid)
            return True
        except Exception as e:
            logger.error(f"Failed to add track {tid} to playlist {pid}: {e}")
            return False

    def _playlist_song_place(
        self, pid: str, tid: str, songs: list[Any], index: int, target: int = 0
    ) -> tuple[int, int]:
        """Place in ``songs`` of the entry ``get_playlist_tracks`` lists at ``index``.

        Second value: where it goes for ``target``, see ``playlist_entry_place``. Raises
        ``PlaylistEntryChanged`` when another track is listed there, or for a folder (one list
        without doubles of its own rows and those of its playlists) or an intelligent list,
        where a listed row is no position.
        """
        node = next((p for p in self.playlists if str(p["ID"]) == pid), None)
        shown: list[int] = []
        if (
            node is not None
            and str(node.get("Type")) not in ("0", "4")
            and not any(str(p["ParentID"]) == pid for p in self.playlists)
        ):
            shown = [i for i, r in enumerate(songs) if str(r.content_id) in self.tracks]
        try:
            place, goal = playlist_entry_place(shown, index, target)
            if str(songs[place].content_id) != tid:
                raise PlaylistEntryChanged(f"position {index} holds another track than {tid}")
        except PlaylistEntryChanged:
            # The view may have been served from a stale cache: its reload must help.
            self._refresh_playlist_tracks(pid)
            raise
        return place, goal

    def remove_track_from_playlist(self, pid, tid, index: int | None = None):
        """Remove one entry of a track: the first, or the one listed at 0-based ``index``.

        Raises ``PlaylistEntryChanged`` when ``index`` does not hold that track.
        """
        # rbox's delete_playlist_song takes the DjmdSongPlaylist row id — NOT
        # (playlist_id, track_id). Passing two args raises TypeError on every
        # call, which is how this silently never worked. Verified against
        # rbox 0.1.7 `_rbox.pyi:2422` and empirically in
        # scripts/dev/rbox_artist_merge_probe.py.
        try:
            songs = list(self.db.get_playlist_songs(str(pid)))
            if index is None:
                row = next((r for r in songs if str(r.content_id) == str(tid)), None)
            else:
                row = songs[self._playlist_song_place(str(pid), str(tid), songs, index)[0]]
            if row is None:
                logger.warning("track %s is not in playlist %s — nothing to remove", tid, pid)
                return False
            self.db.delete_playlist_song(str(row.id))
            self._refresh_playlist_tracks(pid)
            return True
        except PlaylistEntryChanged:
            raise
        except Exception as e:
            logger.error(f"Failed to remove track {tid} from playlist {pid}: {e}")
            return False

    def get_playlist_children(self, parent_id="ROOT"):
        """Direct children of a playlist folder, straight from the DB."""
        try:
            target = "root" if str(parent_id).upper() == "ROOT" else str(parent_id)
            return [self._playlist_node(pl) for pl in self.db.get_playlist_children(target)]
        except Exception as e:
            logger.error(f"Failed to list children of playlist {parent_id}: {e}")
            return []

    def get_playlist_by_id(self, pid):
        """One playlist/folder node by id, straight from the DB — None when it is gone.

        The projection's id-map verification: a stored id that no longer resolves
        means the user deleted the node inside Rekordbox.
        """
        try:
            pl = self.db.get_playlist_by_id(str(pid))
            return self._playlist_node(pl) if pl is not None else None
        except Exception as e:
            logger.error(f"Failed to look up playlist {pid}: {e}")
            return None

    def get_playlist_track_ids(self, pid):
        """Content ids currently linked to a playlist, read fresh (not from the cache).

        `playlists_tracks` is only filled at library load and no mutator maintains it,
        so a caller that diffs playlist membership must not read it — it would re-add
        every track it just added.
        """
        try:
            return [
                str(s.content_id)
                for s in self.db.get_playlist_songs(str(pid))
                if hasattr(s, "content_id")
            ]
        except Exception as e:
            logger.error(f"Failed to list songs of playlist {pid}: {e}")
            return []

    def playlist_xml_path(self):
        """Path to Rekordbox's masterPlaylists6.xml, or None when rbox found none.

        None means rbox opened master.db without the XML beside it and will silently
        skip the XML update on every playlist create — playlists written in that state
        disappear from Rekordbox on its next restart.
        """
        try:
            path = self.db.playlist_xml_path()
            return str(path) if path else None
        except Exception as e:
            logger.error(f"Failed to read playlist XML path: {e}")
            return None

    def get_playlist_by_path(self, path):
        """Resolve a folder/playlist path like ["Artists", "Boys Noize"].

        Returns the FIRST match — `djmdPlaylist` has no uniqueness constraint on
        (Name, ParentID), so same-named siblings are legal and indistinguishable
        here. Callers that need a stable handle must keep the returned ID.
        """
        try:
            pl = self.db.get_playlist_by_path([str(p) for p in path])
            return self._playlist_node(pl) if pl is not None else None
        except Exception as e:
            logger.error(f"Failed to resolve playlist path {path}: {e}")
            return None

    def reorder_playlist_track(
        self, pid: str, track_id: str, new_index: int, from_index: int | None = None
    ) -> bool:
        """Move a track to 0-based position ``new_index`` of the playlist (clamped).

        Same contract as the XML backend: the first entry of the track moves, or the one
        listed at ``from_index`` (``PlaylistEntryChanged`` when that is another track). Used
        to be remove + add, which always put the track at the end and still answered success.
        """
        try:
            songs = sorted(self.db.get_playlist_songs(str(pid)), key=lambda r: int(r.track_no or 0))
            if from_index is None:
                me = next((r for r in songs if str(r.content_id) == str(track_id)), None)
            else:
                place, new_index = self._playlist_song_place(
                    str(pid), str(track_id), songs, from_index, new_index
                )
                if new_index == place:
                    return True
                me = songs[place]
            if me is None:
                logger.warning("track %s is not in playlist %s — nothing to reorder", track_id, pid)
                return False
            others = [r for r in songs if r is not me]
            idx = max(0, min(int(new_index), len(others)))
            if others:
                after = idx == len(others)
                anchor = others[-1] if after else others[idx]
                seq = self._seq_value_for(songs, me, anchor, after=after, attr="track_no")
                if seq != int(me.track_no or 0):
                    self.db.move_playlist_song(str(me.id), seq)
            self._refresh_playlist_tracks(pid)
            return True
        except PlaylistEntryChanged:
            raise
        except Exception as e:
            logger.error(f"Failed to reorder playlist track: {e}")
            return False
