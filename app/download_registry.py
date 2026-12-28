"""
Download Registry — SQLite-based deduplication & analysis history log.

Architecture:
  - sc_track_id (TEXT, UNIQUE): Primary dedup key. O(1) B-tree index lookup.
  - sha256_hash (TEXT, INDEXED): Content-based dedup catches re-uploads with new IDs.
  - device_id (TEXT): Stable UUID per machine — enables multi-device history aggregation.
  - status flow: downloading → downloaded → analyzing → analyzed | import_failed | failed
  - startup (init_registry) frees rows a dead run of this device left in flight

Legal note:
  This registry only records tracks that were explicitly marked 'downloadable: true'
  by their creator on the SoundCloud API. Downloads of non-downloadable tracks are
  rejected before any network request is made. All downloads use the official SC API
  download endpoint, which matches SoundCloud's Terms of Service:
    "You may only download Content if a download button or link is displayed
     by SoundCloud for that Content."
"""

import hashlib
import logging
import sqlite3
import uuid
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# Lazy-initialized — resolved after config module is loaded
_REGISTRY_DB: Path | None = None


def _registry_path() -> Path:
    global _REGISTRY_DB
    if _REGISTRY_DB is None:
        from .config import MUSIC_DIR

        MUSIC_DIR.mkdir(parents=True, exist_ok=True)
        _REGISTRY_DB = MUSIC_DIR / "download_registry.db"
    return _REGISTRY_DB


@contextmanager
def _conn() -> Iterator[sqlite3.Connection]:
    """WAL-mode connection with Row factory. Commits on clean exit, rolls back on
    error, and ALWAYS closes — a plain `sqlite3.connect` used as a context manager
    commits the transaction but never closes the handle, leaking a connection (and
    a WAL file handle) on every call under bulk-download load."""
    c = sqlite3.connect(str(_registry_path()), check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")  # safe concurrent reads while writing
    c.execute("PRAGMA synchronous=NORMAL")  # balance durability vs. speed
    try:
        yield c
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()


# ── Schema ────────────────────────────────────────────────────────────────────


def init_registry() -> None:
    """Create the schema if missing, then free what a dead run left in flight.

    Startup only: ``recover_interrupted`` would also free the rows of downloads that
    are running. Safe to call more than once before the first download starts.
    """
    try:
        with _conn() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS download_history (
                    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
                    sc_track_id         TEXT    NOT NULL,
                    sha256_hash         TEXT,
                    title               TEXT    NOT NULL DEFAULT '',
                    artist              TEXT    NOT NULL DEFAULT '',
                    duration_ms         INTEGER DEFAULT 0,
                    sc_permalink_url    TEXT    DEFAULT '',
                    sc_playlist_title   TEXT,
                    file_path           TEXT,
                    file_format         TEXT,
                    file_size_bytes     INTEGER,
                    bpm                 REAL,
                    key_str             TEXT,
                    analysis_confidence REAL,
                    downloaded_at       TEXT    NOT NULL,
                    analyzed_at         TEXT,
                    status              TEXT    NOT NULL DEFAULT 'downloading',
                    error_message       TEXT,
                    device_id           TEXT    NOT NULL DEFAULT '',
                    local_track_id      TEXT,
                    UNIQUE(sc_track_id)
                );

                -- Primary dedup index: O(1) lookup by SC track ID
                CREATE INDEX IF NOT EXISTS idx_reg_sc_id
                    ON download_history(sc_track_id);

                -- Content dedup: catch re-uploads under new IDs
                CREATE INDEX IF NOT EXISTS idx_reg_sha256
                    ON download_history(sha256_hash)
                    WHERE sha256_hash IS NOT NULL;

                -- Dashboard queries
                CREATE INDEX IF NOT EXISTS idx_reg_status
                    ON download_history(status);
                CREATE INDEX IF NOT EXISTS idx_reg_dl_at
                    ON download_history(downloaded_at DESC);
                CREATE INDEX IF NOT EXISTS idx_reg_device
                    ON download_history(device_id);
            """)
        logger.info("[Registry] Initialized at %s", _registry_path())
    except sqlite3.Error as exc:
        logger.error("[Registry] Schema init failed: %s", exc)
        return
    recover_interrupted()


_CUT_OFF_IMPORT = (
    "Analyse/Import durch Neustart unterbrochen — Datei liegt bereit, "
    "erneuter Download importiert sie."
)
_CUT_OFF_DOWNLOAD = "Download durch Neustart unterbrochen — erneuter Download lädt ihn neu."


def recover_interrupted() -> dict[str, int]:
    """Free the rows a dead run of this device left in flight. Startup only.

    Download and analysis/import run in daemon threads, so closing the app or a backend
    restart mid-way leaves 'downloading', 'downloaded' or 'analyzing' behind, and the
    dedup gate would skip the track for good. Before the first download of a process
    no such row can be running:
      - 'downloaded' / 'analyzing' without a library id -> 'import_failed': the next
        request imports the file (or downloads the track again when the file is gone);
      - 'downloading' -> 'failed': the next request downloads it again.
    Rows of other devices sharing the registry are left alone: theirs may be running.
    Returns how many rows went to each status.
    """
    device = _device_id()
    try:
        with _conn() as db:
            to_import = db.execute(
                """
                UPDATE download_history SET status = 'import_failed', error_message = ?
                WHERE device_id = ? AND status IN ('downloaded', 'analyzing')
                  AND COALESCE(TRIM(local_track_id), '') = ''
                """,
                (_CUT_OFF_IMPORT, device),
            ).rowcount
            to_download = db.execute(
                "UPDATE download_history SET status = 'failed', error_message = ? "
                "WHERE device_id = ? AND status = 'downloading'",
                (_CUT_OFF_DOWNLOAD, device),
            ).rowcount
    except sqlite3.Error as exc:
        logger.error("[Registry] recover_interrupted failed: %s", exc)
        return {"import_failed": 0, "failed": 0}
    freed = {"import_failed": to_import, "failed": to_download}
    if to_import or to_download:
        logger.warning("[Registry] Freed rows a dead run left in flight: %s", freed)
    return freed


# ── Device ID ─────────────────────────────────────────────────────────────────


def _device_id() -> str:
    """
    Stable per-device UUID. Persisted as a plaintext file next to the registry DB.
    NOT tied to hardware (avoids permission/privacy issues on shared Windows machines).
    Generated once, then reused across all sessions.
    """
    id_file = _registry_path().parent / ".rb_device_id"
    if id_file.exists():
        try:
            did = id_file.read_text(encoding="utf-8").strip()
            if did:
                return did
        except OSError:
            pass
    new_id = str(uuid.uuid4())
    try:
        id_file.write_text(new_id, encoding="utf-8")
        logger.info("[Registry] New device_id generated: %s", new_id)
    except OSError as exc:
        logger.warning("[Registry] Could not persist device_id to %s: %s", id_file, exc)
    return new_id


def get_current_device_id() -> str:
    """Expose device ID so the frontend can filter history to this device."""
    return _device_id()


# ── Deduplication ─────────────────────────────────────────────────────────────


def get_record(sc_track_id: str) -> dict | None:
    """Return full DB row for a SoundCloud track ID, or None if not present."""
    if not sc_track_id:
        return None
    try:
        with _conn() as db:
            row = db.execute(
                "SELECT * FROM download_history WHERE sc_track_id = ? LIMIT 1", (str(sc_track_id),)
            ).fetchone()
        return dict(row) if row else None
    except sqlite3.Error as exc:
        logger.error("[Registry] get_record failed: %s", exc)
        return None


#: Ids per ``IN (...)`` query — under SQLite's historic 999-parameter ceiling.
_LOOKUP_CHUNK = 500


def local_track_ids(sc_track_ids: Iterable[str]) -> dict[str, str]:
    """``sc_track_id`` -> the library id this app imported it as, for the given ids.

    Bulk read behind the artist catalogue's "downloaded" match: one connection, one
    query per chunk. Rows not imported yet, and ids an old build stored mangled (the
    historical tuple-string bug), are left out — the caller then falls back to its
    title match. An unreadable registry answers ``{}``.
    """
    wanted = sorted({str(i) for i in sc_track_ids if i})
    out: dict[str, str] = {}
    # A read must not create the file: nothing downloaded yet means nothing linked.
    if not wanted or not _registry_path().exists():
        return out
    try:
        with _conn() as db:
            for start in range(0, len(wanted), _LOOKUP_CHUNK):
                chunk = wanted[start : start + _LOOKUP_CHUNK]
                # Only "?" placeholders are joined in; every value is bound.
                sql = (
                    "SELECT sc_track_id, local_track_id FROM download_history "
                    "WHERE sc_track_id IN (" + ",".join("?" * len(chunk)) + ")"
                )
                for row in db.execute(sql, chunk).fetchall():
                    local = str(row["local_track_id"] or "").strip()
                    if local.isalnum():
                        out[str(row["sc_track_id"])] = local
    except sqlite3.Error as exc:
        logger.error("[Registry] local_track_ids failed: %s", exc)
        return {}
    return out


def sc_track_id_for(local_track_id: str) -> str | None:
    """The SoundCloud id a library track was downloaded from; None when not known.

    Reverse of :func:`local_track_ids`, with the same rules: a read never creates the
    file, and an unreadable registry answers None.
    """
    if not local_track_id or not _registry_path().exists():
        return None
    try:
        with _conn() as db:
            row = db.execute(
                "SELECT sc_track_id FROM download_history WHERE local_track_id = ? "
                "ORDER BY id DESC LIMIT 1",
                (str(local_track_id),),
            ).fetchone()
    except sqlite3.Error as exc:
        logger.error("[Registry] sc_track_id_for failed: %s", exc)
        return None
    return str(row["sc_track_id"]) if row else None


def is_already_downloaded(sc_track_id: str) -> bool:
    """
    O(1) dedup check by SoundCloud track ID.

    Returns True if the track was already successfully downloaded or is
    currently being downloaded (status not 'failed').
    Always returns False on DB errors (fail-open: better to retry than block).
    """
    if not sc_track_id:
        return False
    try:
        with _conn() as db:
            row = db.execute(
                "SELECT status FROM download_history WHERE sc_track_id = ? LIMIT 1",
                (str(sc_track_id),),
            ).fetchone()
        if row and row["status"] not in ("failed",):
            logger.debug("[Registry] Dedup hit: sc_id=%s (status=%s)", sc_track_id, row["status"])
            return True
    except sqlite3.Error as exc:
        logger.error("[Registry] is_already_downloaded query failed: %s", exc)
    return False


def find_by_hash(sha256: str) -> dict | None:
    """
    Content-based dedup. Returns the existing record dict if a file with the
    same SHA-256 hash already exists — even if it has a different sc_track_id
    (handles artist re-uploads under new track IDs).
    Returns None if not found or on DB error.
    """
    if not sha256:
        return None
    try:
        with _conn() as db:
            row = db.execute(
                "SELECT * FROM download_history WHERE sha256_hash = ? LIMIT 1", (sha256,)
            ).fetchone()
        return dict(row) if row else None
    except sqlite3.Error as exc:
        logger.error("[Registry] find_by_hash query failed: %s", exc)
    return None


# ── Write operations ───────────────────────────────────────────────────────────


def register_download(
    *,
    sc_track_id: str,
    title: str,
    artist: str,
    duration_ms: int = 0,
    sc_permalink_url: str = "",
    sc_playlist_title: str | None = None,
    file_path: Path | None = None,
    file_format: str | None = None,
    file_size_bytes: int | None = None,
    sha256_hash: str | None = None,
    status: str = "downloaded",
    error_message: str | None = None,
) -> bool:
    """
    Insert or update a download record. Idempotent (UPSERT on sc_track_id).

    Status lifecycle:
      'downloading'  → download in progress (registered immediately to block parallel duplicates)
      'downloaded'   → file on disk, not yet analyzed
      'analyzing'    → BPM/key analysis in progress
      'analyzed'     → full pipeline complete
      'import_failed'→ file on disk, library import failed; the next download request
                       for the track imports that file (soundcloud_downloader)
      'failed'       → download failed; the next request for the track downloads it again
    """
    now = datetime.now(timezone.utc).isoformat()
    try:
        with _conn() as db:
            db.execute(
                """
                INSERT INTO download_history
                    (sc_track_id, title, artist, duration_ms, sc_permalink_url,
                     sc_playlist_title, file_path, file_format, file_size_bytes,
                     sha256_hash, downloaded_at, status, error_message, device_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(sc_track_id) DO UPDATE SET
                    file_path        = COALESCE(excluded.file_path,        file_path),
                    file_format      = COALESCE(excluded.file_format,      file_format),
                    file_size_bytes  = COALESCE(excluded.file_size_bytes,  file_size_bytes),
                    sha256_hash      = COALESCE(excluded.sha256_hash,      sha256_hash),
                    status           = excluded.status,
                    error_message    = excluded.error_message
                """,
                (
                    str(sc_track_id),
                    title,
                    artist,
                    duration_ms,
                    sc_permalink_url,
                    sc_playlist_title,
                    str(file_path) if file_path else None,
                    file_format,
                    file_size_bytes,
                    sha256_hash,
                    now,
                    status,
                    error_message,
                    _device_id(),
                ),
            )
        logger.info("[Registry] Registered: sc_id=%s status=%s", sc_track_id, status)
        return True
    except sqlite3.Error as exc:
        logger.error("[Registry] register_download failed (sc_id=%s): %s", sc_track_id, exc)
        return False


def update_analysis(
    *,
    sc_track_id: str,
    bpm: float | None = None,
    key_str: str | None = None,
    confidence: float | None = None,
    local_track_id: str | None = None,
) -> bool:
    """Store DSP analysis results and mark the record as 'analyzed'."""
    now = datetime.now(timezone.utc).isoformat()
    try:
        with _conn() as db:
            db.execute(
                """
                UPDATE download_history
                SET bpm=?, key_str=?, analysis_confidence=?, analyzed_at=?,
                    status='analyzed', local_track_id=?
                WHERE sc_track_id=?
                """,
                (bpm, key_str, confidence, now, local_track_id, str(sc_track_id)),
            )
        logger.info(
            "[Registry] Analysis saved: sc_id=%s bpm=%.1f key=%s",
            sc_track_id,
            bpm or 0,
            key_str or "?",
        )
        return True
    except sqlite3.Error as exc:
        logger.error("[Registry] update_analysis failed (sc_id=%s): %s", sc_track_id, exc)
        return False


def set_names(sc_track_id: str, *, title: str, artist: str) -> bool:
    """Store the names a download carries now, after the user applied or undid a suggestion.

    Library row and file tags already hold them (artist hub T-31); history search and the
    duplicate notice read these. True when the row was there to update.
    """
    try:
        with _conn() as db:
            updated = db.execute(
                "UPDATE download_history SET title=?, artist=? WHERE sc_track_id=?",
                (title, artist, str(sc_track_id)),
            ).rowcount
    except sqlite3.Error as exc:
        logger.error("[Registry] set_names failed (sc_id=%s): %s", sc_track_id, exc)
        return False
    return updated > 0


def mark_failed(sc_track_id: str, error: str) -> None:
    """Mark a download as permanently failed."""
    try:
        with _conn() as db:
            db.execute(
                "UPDATE download_history SET status='failed', error_message=? WHERE sc_track_id=?",
                (error[:500], str(sc_track_id)),
            )
        logger.warning("[Registry] Marked failed: sc_id=%s error=%s", sc_track_id, error[:120])
    except sqlite3.Error as exc:
        logger.error("[Registry] mark_failed query failed: %s", exc)


def delete_entry(sc_track_id: str) -> bool:
    """
    Remove a registry entry (e.g. to allow re-download of a failed track).
    Does NOT delete the file from disk.
    """
    try:
        with _conn() as db:
            db.execute("DELETE FROM download_history WHERE sc_track_id=?", (str(sc_track_id),))
        logger.info("[Registry] Deleted entry: sc_id=%s", sc_track_id)
        return True
    except sqlite3.Error as exc:
        logger.error("[Registry] delete_entry failed (sc_id=%s): %s", sc_track_id, exc)
        return False


# ── Query operations ───────────────────────────────────────────────────────────


def get_history(
    *,
    limit: int = 100,
    offset: int = 0,
    status: str | None = None,
    device_id: str | None = None,
    search: str | None = None,
) -> list[dict]:
    """
    Paginated history log, newest-first.

    Filters:
      status     — exact match ('analyzed', 'downloaded', 'failed', etc.)
      device_id  — filter to a specific device (pass get_current_device_id() for this device)
      search     — substring match on title or artist (case-insensitive)
    """
    clauses: list[str] = []
    params: list[Any] = []

    if status:
        clauses.append("status = ?")
        params.append(status)
    if device_id:
        clauses.append("device_id = ?")
        params.append(device_id)
    if search:
        like = f"%{search}%"
        clauses.append("(title LIKE ? OR artist LIKE ?)")
        params.extend([like, like])

    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    try:
        with _conn() as db:
            rows = db.execute(
                f"""
                SELECT * FROM download_history
                {where}
                ORDER BY downloaded_at DESC
                LIMIT ? OFFSET ?
                """,
                (*params, limit, offset),
            ).fetchall()
        return [dict(r) for r in rows]
    except sqlite3.Error as exc:
        logger.error("[Registry] get_history failed: %s", exc)
        return []


def get_stats() -> dict:
    """Aggregate statistics for the history dashboard widget."""
    try:
        with _conn() as db:
            row = db.execute("""
                SELECT
                    COUNT(*)                                              AS total,
                    SUM(CASE WHEN status='analyzed'   THEN 1 ELSE 0 END) AS analyzed,
                    SUM(CASE WHEN status='downloaded' THEN 1 ELSE 0 END) AS downloaded_only,
                    SUM(CASE WHEN status='analyzing'  THEN 1 ELSE 0 END) AS analyzing,
                    SUM(CASE WHEN status='failed'     THEN 1 ELSE 0 END) AS failed,
                    COUNT(DISTINCT device_id)                             AS devices,
                    MIN(downloaded_at)                                    AS first_download,
                    MAX(downloaded_at)                                    AS last_download
                FROM download_history
            """).fetchone()
        return dict(row) if row else {}
    except sqlite3.Error as exc:
        logger.error("[Registry] get_stats failed: %s", exc)
        return {}


# ── File hashing ──────────────────────────────────────────────────────────────


def compute_sha256(path: Path, chunk_size: int = 65_536) -> str | None:
    """
    Stream-hash a file with SHA-256. Returns hex digest or None on I/O error.
    chunk_size=65536 balances memory use and speed for audio files (30–500 MB).
    """
    try:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            while chunk := fh.read(chunk_size):
                h.update(chunk)
        return h.hexdigest()
    except OSError as exc:
        logger.error("[Registry] compute_sha256 failed for %s: %s", path, exc)
        return None
