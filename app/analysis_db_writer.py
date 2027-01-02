"""
LibraryManagementSystem -- Analysis-to-Database Writer
=============================================
Orchestrates writing analysis results into the Rekordbox live database:
  1. Runs AnalysisEngine on a track
  2. Writes ANLZ binary files (.DAT, .EXT, .2EX) via anlz_writer
  3. Updates djmdContent fields (BPM, key, analysed flag) via rbox

This replaces the need for Rekordbox to analyze tracks — our analysis
is injected directly, and Rekordbox will read it as if it analyzed the track itself.
"""

import enum
import logging
import os
import re
import time
from collections.abc import Generator, Iterable
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

from .analysis_cache import DEFAULT_DEPTH
from .analysis_pool import result_when_run

logger = logging.getLogger(__name__)

#: File stem the writer uses inside a track's ANLZ dir (``ANLZ0000.DAT`` / ``.EXT`` / ``.2EX``).
_ANLZ_BASE = "ANLZ0000"

#: How long one track's analysis may run in the worker pool before the writer stops
#: waiting and reports ``analysis_failed``. A long DJ mix legitimately takes minutes.
_ANALYSIS_TIMEOUT_S = 900.0

#: ``djmdContent.Analysed`` for a fully analysed track: the value Rekordbox itself writes
#: (4905 of 4906 rows of a real library, 2026-11-14). rbox maps the column to a C long,
#: so the old 0xFFFFFFFF raised OverflowError on assignment and killed the whole write.
REKORDBOX_ANALYSED = 105

#: Pitch classes as Rekordbox's own analysis names them in ``djmdKey.ScaleName``: flats,
#: except F#. All twelve minor names (Dbm, Ebm, F#m, Abm, Bbm, ...) appear verbatim in a
#: real library. ``update_content_key`` reuses a row by exact name and creates a new one
#: for any other spelling, so "A minor" would add a key Rekordbox never uses.
_REKORDBOX_PITCH_NAMES = ("C", "Db", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B")

#: A ``djmdKey`` name in Camelot notation ("alphanumeric" in Rekordbox's preferences).
_CAMELOT_NAME = re.compile(r"(1[0-2]|[1-9])[AB]")

#: Camelot code per ``analysis_engine`` key id, in id order: 1-12 major C..B, then
#: 13-24 minor C..B. Must stay equal to the engine's ``_CAMELOT_MAP`` (test-enforced).
_CAMELOT_BY_KEY_ID = (
    "8B", "3B", "10B", "5B", "12B", "7B", "2B", "9B", "4B", "11B", "6B", "1B",
    "5A", "12A", "7A", "2A", "9A", "4A", "11A", "6A", "1A", "8A", "3A", "10A",
)  # fmt: skip


class AnalysisDbUpdateError(RuntimeError):
    """master.db refused the analysis write (row missing, rbox error, bad value).

    ``bpm_written``: the row update (BPM + analysed) landed before a later part
    (the key) failed, so master.db already holds the new BPM.
    """

    def __init__(self, message: str, *, bpm_written: bool = False) -> None:
        super().__init__(message)
        self.bpm_written = bpm_written


def rekordbox_key_name(key_id: Any) -> str | None:
    """Rekordbox key name for an ``analysis_engine`` key id (1-12 major, 13-24 minor)."""
    if not isinstance(key_id, int) or isinstance(key_id, bool) or not 1 <= key_id <= 24:
        return None
    root = _REKORDBOX_PITCH_NAMES[(key_id - 1) % 12]
    return root if key_id <= 12 else f"{root}m"


class KeyNotation(str, enum.Enum):
    """How a Rekordbox library spells the key names in ``djmdKey``."""

    CLASSIC = "classic"  # "Am", "Dbm", "F#": Rekordbox's default
    CAMELOT = "camelot"  # "8A", "12A", "2B"


def library_key_notation(key_names: Iterable[str | None]) -> KeyNotation:
    """The notation most keyed tracks of a library use; tie or no keyed track = classic.

    ``key_names``: one ``djmdKey`` name per track, ``None`` / ``""`` for a track without
    a key. The vote is over tracks, not over ``djmdKey`` rows: a library that holds
    the 24 rows of both notations would tie there, although 4900 of its 5000 tracks
    are Camelot.
    """
    camelot = classic = 0
    for name in key_names:
        text = (name or "").strip()
        if not text:
            continue
        if _CAMELOT_NAME.fullmatch(text):
            camelot += 1
        else:
            classic += 1
    return KeyNotation.CAMELOT if camelot > classic else KeyNotation.CLASSIC


def library_key_name(key_id: Any, notation: KeyNotation, camelot: Any = None) -> str | None:
    """The ``djmdKey`` name to write for a detected key, in the library's own notation.

    Rekordbox sorts and filters its key column by that text, so a "Dm" written into a
    library of "7A" rows (same key, other notation) breaks both for the track.

    ``camelot`` is the code the analysis carries next to ``key_id``. It is written only
    when it is the code of exactly that key; a missing, malformed or contradicting
    code falls back to the classic name, which depends on ``key_id`` alone. None for a
    ``key_id`` that names no key (nothing to write).
    """
    classic = rekordbox_key_name(key_id)
    if classic is None or notation is not KeyNotation.CAMELOT:
        return classic
    code = _CAMELOT_BY_KEY_ID[key_id - 1]
    return code if camelot == code else classic


def detect_library_key_notation(master_db: Any) -> KeyNotation:
    """``library_key_notation`` over every content row of an open ``rbox.MasterDb``.

    Two full-table reads (``get_keys``, ``get_contents``): callers cache the answer.
    """
    names = {row.id: row.name for row in master_db.get_keys()}
    return library_key_notation(names.get(item.key_id) for item in master_db.get_contents())


def rekordbox_anlz_rel_path(content_uuid: str | None) -> str | None:
    """The ``AnalysisDataPath`` Rekordbox records for a content row, from its uuid.

    ``/PIONEER/USBANLZ/<uuid[:3]>/<uuid[3:]>/ANLZ0000.DAT`` (relative to the share dir).
    4897 of 4905 analysed rows of a real library follow it exactly (2026-11-14); the
    other 8 are Rekordbox re-analyses (``ANLZ0001``) or relocated files.
    """
    u = (content_uuid or "").strip()
    if len(u) < 4 or any(c in u for c in "/\\:") or ".." in u:
        return None
    return f"/PIONEER/USBANLZ/{u[:3]}/{u[3:]}/{_ANLZ_BASE}.DAT"


class AnalysisDBWriter:
    """
    Writes analysis results into the Rekordbox live database.

    Usage:
        writer = AnalysisDBWriter(live_db)
        result = writer.analyze_and_save(track_id)
        # or batch:
        for progress in writer.analyze_batch(track_ids):
            print(progress)
    """

    def __init__(self, live_db: Any) -> None:
        """
        Args:
            live_db: LiveRekordboxDB instance (must be loaded and connected)
        """
        self.live_db = live_db
        self._executor: ProcessPoolExecutor | None = None
        self._key_notation: KeyNotation | None = None

    def key_notation(self) -> KeyNotation:
        """The notation the library's keys are in, detected once per writer and cached.

        Read from master.db through rbox, not from ``live_db.tracks``: that cache can be
        partial. A failed read answers classic (Rekordbox's default) and is not cached,
        so the next write tries again.
        """
        if self._key_notation is None:
            try:
                self._key_notation = detect_library_key_notation(self.live_db.db)
            except Exception as e:  # rbox raises its own error types
                logger.warning("op=detect_key_notation failed, writing classic names: %s", e)
                return KeyNotation.CLASSIC
            logger.info("op=detect_key_notation notation=%s", self._key_notation.value)
        return self._key_notation

    def forget_key_notation(self) -> None:
        """Drop the cached notation: the library was reloaded and may have changed."""
        self._key_notation = None

    def _get_executor(self) -> ProcessPoolExecutor:
        if self._executor is None:
            cores = max(1, (os.cpu_count() or 2) - 1)
            self._executor = ProcessPoolExecutor(max_workers=cores)
        return self._executor

    def shutdown(self):
        if self._executor:
            self._executor.shutdown(wait=False)
            self._executor = None

    def analyze_and_save(
        self,
        track_id: str,
        force: bool = False,
        depth: str = DEFAULT_DEPTH,
    ) -> dict[str, Any]:
        """
        Full pipeline: analyze a track and write results to Rekordbox DB + ANLZ files.

        Args:
            track_id: djmdContent ID
            force: If True, re-analyze even if track is already analyzed
            depth: "rekordbox" | "high" — resolved once by the caller in the main
                process (never read from settings.json inside the worker)

        Returns:
            Dict with analysis results and write status. An ``error`` result
            carries a ``reason`` (``track_not_found`` / ``no_anlz_path`` /
            ``audio_missing`` / ``analysis_failed`` / ``anlz_write_failed`` /
            ``db_update_failed``) so callers can map it without parsing ``error``,
            which may hold an absolute file path.
        """

        # 1. Validate track exists
        track = self.live_db.tracks.get(str(track_id))
        if not track:
            return {
                "status": "error",
                "reason": "track_not_found",
                "error": f"Track {track_id} not found",
            }

        # 2. Where this track's ANLZ files live: only the AnalysisDataPath recorded in
        # master.db counts, file name included (a Rekordbox re-analysis records
        # ANLZ0001.DAT). Files in a dir we picked ourselves would be linked to no
        # row, while the row still claimed "analysed" — Rekordbox then shows a BPM
        # with no grid or waveform and never re-analyses the track. A track without a
        # path is refused before any DSP runs; LMS imports record one at import time
        # (``LiveRekordboxDB.attach_import_anlz``).
        recorded_dat = self._recorded_anlz_dat(track_id)
        if recorded_dat is None:
            return {
                "status": "error",
                "reason": "no_anlz_path",
                "error": (
                    f"Track {track_id} has no AnalysisDataPath in master.db. "
                    "Analyse it once in Rekordbox first."
                ),
            }

        # 3. Check if already analyzed (skip unless forced)
        if not force:
            existing_bpm = track.get("BPM", 0)
            if existing_bpm and existing_bpm > 0 and recorded_dat.is_file():
                logger.info(
                    f"Track {track_id} already analyzed (BPM={existing_bpm}), skipping. Use force=True to re-analyze."
                )
                return {
                    "status": "skipped",
                    "reason": "already_analyzed",
                    "bpm": existing_bpm,
                }

        # 4. Get audio file path
        file_path = track.get("path", "")
        if not file_path or not os.path.exists(file_path):
            return {
                "status": "error",
                "reason": "audio_missing",
                "error": f"Audio file not found: {file_path}",
            }

        logger.info(f"Starting analysis for track {track_id}: {os.path.basename(file_path)}")
        start_time = time.time()

        # 5. Run analysis
        try:
            analysis = self._run_analysis(file_path, depth)
        except Exception as e:
            logger.error(f"Analysis failed for track {track_id}: {e}")
            return {
                "status": "error",
                "reason": "analysis_failed",
                "error": f"Analysis failed: {e}",
            }

        if analysis.get("status") == "error":
            return {
                "status": "error",
                "reason": "analysis_failed",
                "error": analysis.get("error", "Unknown analysis error"),
            }

        elapsed_analysis = time.time() - start_time
        logger.info(
            f"Analysis complete for {track_id}: BPM={analysis['bpm']}, Key={analysis['key']} ({elapsed_analysis:.1f}s)"
        )

        # 6. Write ANLZ binary files. Without a .DAT (beat grid) master.db must not say
        # "analysed"; write_anlz_files leaves out a file it could not build.
        anlz_paths = self._write_anlz(track_id, file_path, analysis, recorded_dat)
        if "dat" not in anlz_paths:
            return {
                "status": "error",
                "reason": "anlz_write_failed",
                "error": f"Writing ANLZ files for track {track_id} failed",
            }

        # 7. Update database. A refused write is an error, not "ok": the ANLZ files are
        # new but master.db still holds the old values. The cache follows master.db:
        # only a BPM that did land (the key write failed after it) reaches it.
        try:
            db_updated = self._update_db(track_id, analysis)
        except AnalysisDbUpdateError as e:
            logger.error(f"DB update failed for track {track_id}: {e}")
            if e.bpm_written:
                track["BPM"] = analysis["bpm"]
            return {
                "status": "error",
                "reason": "db_update_failed",
                "error": f"master.db update failed for track {track_id}: {e}",
                "anlz_paths": anlz_paths,
            }

        # 8. Update in-memory cache
        self._update_cache(track_id, analysis)

        elapsed_total = time.time() - start_time
        logger.info(f"Track {track_id} analysis + write complete in {elapsed_total:.1f}s")

        return {
            "status": "ok",
            "track_id": track_id,
            "bpm": analysis["bpm"],
            "key": analysis["key"],
            "camelot": analysis["camelot"],
            # The track's key as the library now spells it, for the row on screen.
            "library_key": track.get("Key", ""),
            "key_id": analysis.get("key_id", 0),
            "duration": analysis["duration"],
            "lufs": analysis.get("lufs", -100),
            "beat_count": analysis.get("beat_count", 0),
            "phrase_count": len(analysis.get("phrases", [])),
            "beat_method": analysis.get("beat_method", ""),
            "key_method": analysis.get("key_method", ""),
            "anlz_paths": anlz_paths,
            "db_updated": db_updated,
            "elapsed": round(elapsed_total, 2),
        }

    def _run_analysis(self, file_path: str, depth: str = DEFAULT_DEPTH) -> dict[str, Any]:
        """Run the full analysis pipeline on one file in ``AnalysisEngine``'s worker pool.

        Never in the calling (sidecar) process: librosa / madmom hold the GIL and
        hundreds of MB for seconds to minutes per track, and a native crash in that
        stack would take playback and every open request down with it.
        """
        from .analysis_engine import AnalysisEngine, run_full_analysis

        pool = AnalysisEngine.get_executor()
        future = pool.submit(run_full_analysis, file_path, depth=depth)
        # The clock starts when a worker takes the track: two workers serve the whole app,
        # so waiting in line alone must not fail it. A worker that dies mid-track raises
        # BrokenProcessPool here; the pool replaces itself for the batch's next track.
        return result_when_run(pool, future, _ANALYSIS_TIMEOUT_S)

    def _write_anlz(
        self, track_id: str, file_path: str, analysis: dict[str, Any], recorded_dat: Path
    ) -> dict[str, str]:
        """Write the ANLZ trio under the recorded ``.DAT``'s dir and name; ``{}`` on failure."""
        try:
            from .anlz_writer import write_anlz_files

            # The path is recorded but Rekordbox creates the dir lazily.
            recorded_dat.parent.mkdir(parents=True, exist_ok=True)
            return write_anlz_files(
                anlz_dir=str(recorded_dat.parent),
                track_path=file_path,
                analysis_result=analysis,
                filename_base=recorded_dat.stem,
            )
        except Exception as e:
            logger.error(f"Failed to write ANLZ files for track {track_id}: {e}")
            return {}

    def _recorded_anlz_dat(self, track_id: str) -> Path | None:
        """The ``.DAT`` path master.db records for the track (may not exist yet), or None.

        Not via ``get_content_anlz_paths`` / ``get_content_anlz_dir``: both
        ``unwrap()`` on an empty AnalysisDataPath and abort the process (see
        ``app/anlz_safe.py``). A track with a tag BPM that Rekordbox never analysed
        is exactly that row, and no ``except`` can catch the abort.
        """
        from .anlz_safe import resolve_anlz_dat

        dat = resolve_anlz_dat(self.live_db.db, str(track_id))
        return Path(dat) if dat else None

    def _has_anlz_dat(self, track_id: str) -> bool:
        """True when the ``.DAT`` master.db records for the track is on disk."""
        dat = self._recorded_anlz_dat(track_id)
        return dat is not None and dat.is_file()

    def _update_db(self, track_id: str, analysis: dict[str, Any]) -> bool:
        """
        Update djmdContent fields in master.db via rbox. True once every field landed.

        Updates: bpm, key, analysed flag. Never ``analysis_data_path``: the
        caller only gets here for a track whose path master.db already records
        and whose ANLZ files were just written there. The key goes in under the
        name the library's notation uses for it (``library_key_name``).

        Holds ``db_lock`` from the re-read to the last write: ``update_content``
        writes the whole row, so a row read outside the lock would clobber a
        concurrent comment / rating / artist edit.

        Raises ``AnalysisDbUpdateError`` when any part is refused (missing row, rbox
        error, a value rbox cannot store); the caller turns that into an error result.
        """
        from .database import db_lock

        # Outside the lock: a library-wide read (first call only) must not hold up writers.
        notation = self.key_notation()
        row_written = False
        try:
            with db_lock():
                item = self.live_db.db.get_content_by_id(str(track_id))
                if not item:
                    raise AnalysisDbUpdateError(f"content {track_id} not found in master.db")

                bpm_int = round(analysis["bpm"] * 100)  # master.db stores centi-BPM
                item.bpm = bpm_int
                item.analysed = REKORDBOX_ANALYSED
                self.live_db.db.update_content(item)
                row_written = True
                logger.info(
                    f"Updated djmdContent for {track_id}: bpm={bpm_int}, "
                    f"analysed={REKORDBOX_ANALYSED}"
                )

                key_name = library_key_name(
                    analysis.get("key_id", 0), notation, analysis.get("camelot")
                )
                if key_name:
                    self.live_db.db.update_content_key(str(track_id), key_name)
                    logger.info(f"Updated key for {track_id}: {key_name}")
        except AnalysisDbUpdateError:
            raise
        except Exception as e:  # rbox raises its own error types plus OverflowError/TypeError
            raise AnalysisDbUpdateError(f"{type(e).__name__}: {e}", bpm_written=row_written) from e
        return True

    def _update_cache(self, track_id: str, analysis: dict[str, Any]):
        """Mirror the master.db write in the in-memory track cache.

        The key gets the name ``_update_db`` wrote (the library's notation). An analysis
        without a key wrote none, so the track keeps the one it has.
        """
        tid = str(track_id)
        if tid not in self.live_db.tracks:
            return

        track = self.live_db.tracks[tid]
        track["BPM"] = analysis["bpm"]
        key_name = library_key_name(
            analysis.get("key_id", 0), self.key_notation(), analysis.get("camelot")
        )
        if key_name:
            track["Key"] = key_name

        # Store beatgrid in cache for frontend use
        beats = analysis.get("beats", [])
        if beats:
            track["beatGrid"] = [
                {
                    "time": b["time_ms"] / 1000.0,
                    "bpm": b["tempo"] / 100.0,
                    "beat": b["beat_number"],
                }
                for b in beats
            ]

        logger.debug(f"Cache updated for track {tid}: BPM={track['BPM']}, Key={track.get('Key')}")

    @staticmethod
    def _key_id_to_name(key_id: Any) -> str | None:
        """Rekordbox key name ("Am", "F#", "Dbm") for an engine key id, else None."""
        return rekordbox_key_name(key_id)

    # -----------------------------------------------------------------------
    # Batch analysis
    # -----------------------------------------------------------------------

    def analyze_batch(
        self,
        track_ids: list[str],
        force: bool = False,
        depth: str = DEFAULT_DEPTH,
    ) -> Generator[dict[str, Any], None, None]:
        """
        Analyze multiple tracks sequentially, yielding progress after each.

        ``depth`` is resolved once per batch by the caller and applied to every track.

        Yields:
            Dict with: {track_id, index, total, status, bpm, key, ...}
        """
        total = len(track_ids)
        logger.info(f"Starting batch analysis: {total} tracks (force={force}, depth={depth})")

        analyzed = 0
        skipped = 0
        errors = 0

        for i, tid in enumerate(track_ids):
            try:
                result = self.analyze_and_save(tid, force=force, depth=depth)
                status = result.get("status", "error")

                if status == "ok":
                    analyzed += 1
                elif status == "skipped":
                    skipped += 1
                else:
                    errors += 1

                yield {
                    "track_id": tid,
                    "index": i + 1,
                    "total": total,
                    "analyzed": analyzed,
                    "skipped": skipped,
                    "errors": errors,
                    **result,
                }
            except Exception as e:
                errors += 1
                logger.error(f"Batch analysis error for {tid}: {e}")
                yield {
                    "track_id": tid,
                    "index": i + 1,
                    "total": total,
                    "analyzed": analyzed,
                    "skipped": skipped,
                    "errors": errors,
                    "status": "error",
                    "error": str(e),
                }

        logger.info(
            f"Batch analysis complete: {analyzed} analyzed, {skipped} skipped, {errors} errors"
        )

    def get_unanalyzed_tracks(self) -> list[str]:
        """
        Find tracks in the library that have no analysis data (BPM=0 or no ANLZ files).

        Returns:
            List of track IDs that need analysis
        """
        unanalyzed = []
        for tid, track in list(self.live_db.tracks.items()):
            bpm = track.get("BPM", 0)
            if not bpm or bpm <= 0 or not self._has_anlz_dat(tid):
                unanalyzed.append(tid)

        logger.info(f"Found {len(unanalyzed)} unanalyzed tracks out of {len(self.live_db.tracks)}")
        return unanalyzed
