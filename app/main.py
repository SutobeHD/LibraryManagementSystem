import asyncio
import functools
import json
import logging
import multiprocessing as _mp
import os
import re
import secrets
import shutil
import sqlite3
import sys
import threading
import time
import traceback
import unicodedata
import urllib.parse
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path, PureWindowsPath
from typing import Any, BinaryIO

import uvicorn
from fastapi import (
    BackgroundTasks,
    Body,
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.encoders import jsonable_encoder
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.analysis_cache import get_waveform_cache
from app.auth import require_session
from app.rate_limit import rate_limit

# EC9: Load .env file so SOUNDCLOUD_CLIENT_ID etc. are available as env-vars.
# python-dotenv is a soft dependency; if missing we fall back to os.environ silently.
try:
    from dotenv import load_dotenv

    load_dotenv(dotenv_path=Path(__file__).resolve().parent.parent / ".env", override=False)
    # Dev launcher (scripts/run-backend.mjs) names the main checkout's file when this
    # code runs from a git worktree, which has none of its own.
    _extra_env_file = os.environ.get("LMS_ENV_FILE")
    if _extra_env_file and Path(_extra_env_file).is_file():
        load_dotenv(dotenv_path=_extra_env_file, override=False)
except ImportError:
    pass  # dotenv not installed — rely on shell environment variables

# EC7/EC13: keyring provides OS-level credential storage for the SC OAuth token.
# This avoids storing the secret in plaintext in settings.json or cookies.
try:
    import keyring
except ImportError:
    # Fallback shim so the rest of main.py doesn't crash on import if keyring
    # is not yet installed.  On first run the user will get a clear 503 error
    # instead of a silent startup crash.
    class _KeyringShim:
        """No-op shim when the `keyring` package is unavailable."""

        _store: dict = {}

        def get_password(self, service, username):
            return self._store.get(f"{service}:{username}")

        def set_password(self, service, username, value):
            self._store[f"{service}:{username}"] = value

        def delete_password(self, service, username):
            self._store.pop(f"{service}:{username}", None)

    keyring = _KeyringShim()
    logging.getLogger("APP_MAIN").warning(
        "[WARN] `keyring` package not installed. SC tokens will be stored in-memory only "
        "and lost on restart. Run: pip install keyring"
    )

# OS-keyring service identifier — must be a single source of truth so that
# token reads and writes line up across every route. Was previously hard-
# coded as `"library_management_system"` at 10 call sites.
KEYRING_SERVICE = "library_management_system"
# Keyring entry name for the SoundCloud OAuth bearer token.
KEYRING_SC_TOKEN = "sc_token"

from . import (
    analysis_pool,
    audio_tags,
    download_registry,
    duplicate_live_merge,
    folder_watcher,
    import_convert,
    playable_audio,
    terminate_worker_processes,
    timeline_render,
)
from . import soundcloud_api as sc_api
from . import soundcloud_auth as sc_auth
from .artist_store import attribution as artist_attribution
from .artist_store import catalogue as artist_catalogue
from .artist_store import discovery as artist_discovery
from .artist_store import identity as artist_identity
from .artist_store import links as artist_links
from .artist_store import merge as artist_merge
from .artist_store import projection as artist_projection
from .artist_store import registry as artist_registry
from .artist_store import schema as artist_schema
from .artist_store import sync as artist_sync
from .audio_analyzer import LIBROSA_AVAILABLE, AudioAnalyzer, fingerprint_pcm_md5
from .config import EXPORT_DIR, LOG_DIR, MUSIC_DIR, TEMP_DIR
from .database import (
    _STREAMING_PREFIXES,
    LibraryNotOpen,
    PlaylistEntryChanged,
    PlaylistNotFound,
    db,
    db_lock,
    place_drop_mark,
)
from .duplicate_merge import merge_tracks
from .duplicate_merge import track_id as merge_track_id
from .genre_atlas import get_atlas, library_spelling
from .library_artwork import COVERS_DIR, ArtworkPathError, resolve_artwork_path
from .library_files import LibraryFileExists, notices_after
from .metadata_fixer import schema as fixer_log
from .metadata_fixer import service as fixer_service
from .phrase_generator import (
    BEATS_PER_BAR,
    PhraseNotAnalysedError,
    commit_phrase_cues,
    detect_first_downbeat,
    extract_beats_from_db,
    generate_phrase_cues,
    resolve_anlz_dirs,
)
from .playcount_sync import (
    diff_playcounts,
    load_usb_sync_meta,
    read_usb_xml_playcounts,
    resolve_playcounts,
    save_usb_sync_meta,
)
from .rbep_parser import find_project as rbep_find_project
from .rbep_parser import list_projects as rbep_list_projects
from .rbep_parser import parse_project as rbep_parse_project
from .rbep_parser import save_project as rbep_save_project
from .rekordbox_bridge import BeatgridsLoadingError, PlaylistNotFoundError, RekordboxBridge
from .sc_library_link import LibraryIndex
from .services import (
    AudioEngine,
    BeatAnalyzer,
    ImportManager,
    LibraryTools,
    ProjectManager,
    SettingsManager,
)
from .soundcloud_api import (
    SC_LIKES_PLAYLIST,
    AuthExpiredError,
    NotFoundError,
    PlaylistFetchError,
    RateLimitError,
    SoundCloudPlaylistAPI,
    SoundCloudSyncEngine,
    playlist_fetch_error,
)
from .soundcloud_downloader import sc_downloader
from .track_fields import (
    TrackFieldError,
    TrackWriteFailed,
    UnknownTrackIds,
    normalise_track_updates,
)
from .usb_manager import (
    DuplicateStickIdError,
    StickNotConnectedError,
    UsbActions,
    UsbDetector,
    UsbProfileManager,
    UsbSyncEngine,
    refuse_reason_for_format,
)
from .usb_play_history import (
    PlayHistoryError,
    add_new_plays,
    is_root_of,
    library_tracks,
    new_plays,
    read_stick_plays,
    stick_root,
)
from .xml_upload import InvalidLibraryXml, replace_library_xml

# Per-operation lock — prevents race conditions on concurrent sync requests (Criterion 10)
_sync_lock = asyncio.Lock()

# CONFIG LOGGING
# Pre-set RedactingFormatter on each handler BEFORE basicConfig so the
# `if h.formatter is None` guard (CPython 3.13 Lib/logging/__init__.py L110)
# leaves our scrubbing formatter intact. Same instance on both handlers
# guarantees the exc_text cache is scrubbed before any handler emits,
# regardless of callHandlers iteration order.
from .logging_utils import RedactingFormatter, safe_error_message_str

_log_formatter = RedactingFormatter(fmt="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
_log_file_handler = logging.FileHandler(LOG_DIR / "app.log", encoding="utf-8")
_log_file_handler.setFormatter(_log_formatter)
_log_stream_handler = logging.StreamHandler(sys.stdout)
_log_stream_handler.setFormatter(_log_formatter)
logging.basicConfig(level=logging.INFO, handlers=[_log_file_handler, _log_stream_handler])
logger = logging.getLogger("APP_MAIN")

APP_DIR = os.path.dirname(os.path.abspath(__file__))


@asynccontextmanager
async def _lifespan(app: FastAPI):
    """Startup/shutdown hooks.

    `@app.on_event` is deprecated in FastAPI and warns on every boot; the
    bodies live further down the module (`_on_startup` / `_on_shutdown`),
    which is fine because this only calls them at runtime.
    """
    await _on_startup()
    try:
        yield
    finally:
        await _on_shutdown()


app = FastAPI(title="Music Library Manager", lifespan=_lifespan)

# --- SECURITY: Allowed audio directories for streaming/processing ---
# Users can only stream/process audio from these root directories.
ALLOWED_AUDIO_ROOTS: list[Path] = []


def _init_allowed_roots():
    """Populate allowed audio roots from common music locations and settings."""
    roots = [
        Path(os.path.expanduser("~/Music")),
        Path(EXPORT_DIR).resolve(),
        Path(MUSIC_DIR).resolve(),
        Path(TEMP_DIR).resolve(),
    ]
    # Add Rekordbox database root if available
    rb_root = Path(os.environ.get("APPDATA", "")) / "Pioneer" / "rekordbox"
    if rb_root.exists():
        roots.append(rb_root.resolve())
    # Add common drive letters on Windows
    for drive in ["C:", "D:", "E:", "F:", "G:", "H:"]:
        music_path = Path(drive + os.sep) / "Music"
        if music_path.exists():
            roots.append(music_path.resolve())
        dj_path = Path(drive + os.sep) / "DJ Music"
        if dj_path.exists():
            roots.append(dj_path.resolve())
    ALLOWED_AUDIO_ROOTS.extend(roots)
    if _mp.current_process().name == "MainProcess":
        logger.info("Allowed audio roots: %s", _describe_roots(ALLOWED_AUDIO_ROOTS))


def _describe_roots(roots: list[Path]) -> str:
    """Roots for the boot log, user-specific prefixes as ``[...]``.

    The old line logged ``str(list)``: the list repr doubles every backslash, so the
    log formatter's prefix scrub never matched and full user paths reached app.log.
    """
    return ", ".join(safe_error_message_str(str(r)) for r in roots)


_init_allowed_roots()

ALLOWED_AUDIO_EXTENSIONS = {
    ".mp3",
    ".wav",
    ".aiff",
    ".aif",
    ".flac",
    ".m4a",
    ".ogg",
    ".wma",
    ".alac",
}


def validate_audio_path(path_str: str) -> Path:
    """
    Security: Validates that a file path is a real audio file within allowed directories.
    Prevents path traversal and arbitrary file read attacks.
    """
    try:
        file_path = Path(path_str).resolve()
    except (ValueError, OSError):
        raise HTTPException(status_code=400, detail="Invalid file path")

    # Check extension
    if file_path.suffix.lower() not in ALLOWED_AUDIO_EXTENSIONS:
        raise HTTPException(status_code=400, detail="File type not allowed")

    # Check file exists
    if not file_path.exists() or not file_path.is_file():
        raise HTTPException(status_code=404, detail="File not found")

    # Check that the file is within an allowed directory.
    # Uses Path.is_relative_to (proper path-segment match) instead of
    # str.startswith (which incorrectly accepted "/foo/barX" as inside "/foo/bar").
    # Required by .claude/rules/coding-rules.md (Secrets & paths section).
    is_allowed = any(file_path.is_relative_to(root) for root in ALLOWED_AUDIO_ROOTS)
    # Also allow paths from the database (track paths stored in library).
    # Exact-match only — NOT a prefix check — so this is not a sandbox escape
    # as long as db.tracks remains user-trusted (populated from Rekordbox import).
    # TODO(security-api-auth-hardening): revisit during Phase 1 — prefer adding
    # the parent dirs of imported tracks to ALLOWED_AUDIO_ROOTS at import time.
    if not is_allowed:
        known_paths = (
            {t.get("path", "") for t in db.tracks.values()} if hasattr(db, "tracks") else set()
        )
        if str(file_path) not in known_paths and path_str not in known_paths:
            logger.warning(f"SECURITY: Blocked access to path outside allowed roots: {file_path}")
            raise HTTPException(
                status_code=403, detail="Access denied: path outside allowed directories"
            )

    return file_path


def safe_error_message(e: Exception) -> str:
    """Sanitize error messages to avoid leaking internal paths or system info.

    Delegates to `safe_error_message_str` in `app/logging_utils.py` so the
    widened path list (incl. `EXPORT_DIR`/`MUSIC_DIR`/`TEMP_DIR`) is shared
    with the log-write-time `RedactingFormatter`.
    """
    return safe_error_message_str(str(e))


# --- SECURITY: CORS locked to localhost only ---
# Tauri 2 webview origins: `tauri://localhost` (macOS/Linux),
# `http://tauri.localhost` (Windows default, `useHttpsScheme` false — the
# installed app is locked out without it), `https://tauri.localhost`
# (Windows with `useHttpsScheme: true`).
CORS_ALLOWED_ORIGINS: tuple[str, ...] = (
    "http://localhost:1420",
    "http://127.0.0.1:1420",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:8000",
    "http://127.0.0.1:8000",
    "tauri://localhost",
    "http://tauri.localhost",
    "https://tauri.localhost",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=list(CORS_ALLOWED_ORIGINS),
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "X-Session-Token", "Authorization"],
)

from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    """
    EC4/EC10: Surface Pydantic 422 validation errors with field-level detail.
    FastAPI normally returns 422 for these, but they were previously swallowed by the
    global Exception handler into a generic 500.  This handler logs the exact field
    errors so payload mismatches are immediately visible in the backend logs,
    and returns them to the client in a structured way.
    """
    errors = exc.errors()
    logger.warning(
        f"[VALIDATION] {request.method} {request.url.path} — "
        f"{len(errors)} validation error(s): "
        + "; ".join(f"{e['loc']} → {e['msg']}" for e in errors)
    )
    return JSONResponse(
        status_code=422,
        content={
            "detail": "Request validation failed",
            "errors": [
                {"field": list(e["loc"]), "message": e["msg"], "type": e["type"]} for e in errors
            ],
        },
    )


@app.exception_handler(LibraryNotOpen)
async def library_not_open_handler(request: Request, exc: LibraryNotOpen) -> JSONResponse:
    """A new playlist or track while the XML library file is not open: 409 with the reason."""
    logger.warning("%s %s refused: %s", request.method, request.url.path, exc)
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    """SECURITY: Catch all unhandled exceptions to prevent hard crashes and data leaks."""
    logger.error(f"Unhandled Exception on {request.method} {request.url}: {exc}", exc_info=True)
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error occurred.", "error_type": type(exc).__name__},
    )


app.mount("/exports", StaticFiles(directory=EXPORT_DIR), name="exports")

# Artwork Mount (COVERS_DIR: app/library_artwork.py)
COVERS_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/api/artwork", StaticFiles(directory=COVERS_DIR), name="artwork")

from .quality_audit.routes import router as quality_router  # noqa: E402
from .quality_audit.upgrade_routes import router as quality_upgrades_router  # noqa: E402
from .recommender_routes import router as recommender_router  # noqa: E402
from .xml_cleaner.routes import router as xml_cleaner_router  # noqa: E402

app.include_router(quality_router)
app.include_router(quality_upgrades_router)
app.include_router(recommender_router)
app.include_router(xml_cleaner_router)

from .track_edits.routes import router as track_edits_router  # noqa: E402

app.include_router(track_edits_router)

from .extended_finder.routes import router as extended_router  # noqa: E402

app.include_router(extended_router)


# --- DATA MODELS ---
class FileWriteReq(BaseModel):
    path: str
    content: str


class ExportRequest(BaseModel):
    source_path: str
    filename: str
    cuts: list[timeline_render.RenderCut]
    output_name: str
    fade_in: bool = False
    fade_out: bool = False
    volume: list[timeline_render.VolumeStep] = Field(default_factory=list)


class BatchReq(BaseModel):
    track_ids: list[str]
    updates: dict[str, Any]


class TrackUpdateReq(BaseModel):
    # forbid: an unknown key (e.g. "BPM") was dropped here and the request answered 200.
    model_config = {"extra": "forbid"}

    Rating: int | None = None
    ColorID: int | None = None
    Comment: str | None = None
    Genre: str | None = None


class RenameReq(BaseModel):
    track_ids: list[str]
    pattern: str


class ScReq(BaseModel):
    artist_name: str
    link: str


class CueReq(BaseModel):
    track_id: str
    cues: list[dict]


class GridReq(BaseModel):
    track_id: str
    beat_grid: list[dict]


# Settings-POST hardening — see docs/research/research/evaluated_security-pydantic-extra-allow-blob-write.md
# Imports are local to this block so the format hook's `ruff check --fix` cannot
# strip them as "unused" between successive edits.
import json as _json_caps  # noqa: E402  (kept here to bind the validator's serializer)
from typing import Annotated as _Annotated  # noqa: E402
from typing import Literal as _Literal  # noqa: E402

from pydantic import Field as _Field  # noqa: E402
from pydantic import StringConstraints as _SC  # noqa: E402
from pydantic import field_validator as _fv  # noqa: E402
from pydantic import model_validator as _mv  # noqa: E402

# Cap constants. Numbers picked from measured 619 B baseline + 14-shortcut max;
# ~20-400x headroom on every dimension. See evaluated doc Open Questions 2-4, 8.
MAX_VALUE_BYTES = 8 * 1024
MAX_DICT_KEYS = 64
MAX_KEY_LEN = 64
MAX_LIST_ITEMS = 256
MAX_PATH_LEN = 1024
MAX_TOTAL_BYTES = 256 * 1024


# Reusable Annotated string aliases for SetReq field declarations.
_PathStr = _Annotated[str, _SC(max_length=MAX_PATH_LEN)]
_ShortKey = _Annotated[str, _SC(max_length=MAX_KEY_LEN)]
_ShortVal = _Annotated[str, _SC(max_length=MAX_VALUE_BYTES)]
_HexColor = _Annotated[str, _SC(pattern=r"^#[0-9a-fA-F]{6}$", max_length=7)]


class SetReq(BaseModel):
    # Permissive on key set (frontend may evolve preference keys mid-cycle),
    # but strict on declared types and capped on size to stop blob-write DoS /
    # namespace-pollution vectors. See module-level MAX_* constants above.
    model_config = {"extra": "allow", "strict": True}

    default_export_format: _PathStr = "wav"
    default_export_dir: _PathStr = (
        ""  # User-selectable default folder for audio exports; empty = backend EXPORT_DIR
    )
    ffmpeg_path: _PathStr = ""  # Full-build FFmpeg override; empty = auto-detect (ffmpeg_resolver)
    theme: _PathStr = "dark"
    auto_snap: bool = True
    db_path: _PathStr = ""
    artist_view_threshold: int = _Field(default=0, ge=0)
    waveform_visual_mode: _Literal["blue", "rgb", "3band", "custom"] = "blue"
    hide_streaming: bool = False
    remember_lib_mode: bool = False
    last_lib_mode: _PathStr = "xml"
    ranking_filter_mode: _Literal["all", "unrated", "untagged"] = "all"
    insights_playcount_threshold: int = _Field(default=0, ge=0)
    insights_bitrate_threshold: int = _Field(default=320, ge=0)
    soundcloud_auth_token: _PathStr = ""
    scan_folders: list[_PathStr] = _Field(default_factory=list, max_length=MAX_LIST_ITEMS)

    # Promoted from extras to declared (typed + capped instead of relying
    # purely on the extras walker). See evaluated doc Step 3.
    shortcuts: dict[_ShortKey, _ShortVal] | None = None
    waveform_color_low: _HexColor | None = None
    waveform_color_mid: _HexColor | None = None
    waveform_color_high: _HexColor | None = None
    locale: _Literal["de", "en"] | None = None
    sc_sync_folder_id: _PathStr | None = None
    # SoundCloud download target; "auto" is the old name of "original", still accepted.
    sc_download_format: (
        _Literal["aiff", "alac", "flac", "wav", "mp3", "original", "auto"] | None
    ) = None
    analysis_depth: _Literal["rekordbox", "high"] | None = None
    # Consent surface for the SC OAuth flow: in-app webview window (default)
    # or the OS browser. Consumed by the Tauri command, not the backend.
    sc_auth_mode: _Literal["gui", "browser"] | None = None
    legacy_pdb_stub: bool | None = None
    # Opt-in: refresh favourite artists' SoundCloud catalogues while the app is open and
    # idle. Key name is `artist_store.sync.SETTING_KEY` — renaming it silently disables
    # the scheduler, which reads it back through SettingsManager.load().
    artist_background_sync: bool | None = None

    @_mv(mode="after")
    def _enforce_caps(self) -> "SetReq":
        """Walk declared + extras enforcing per-value / per-dict / per-list /
        total-payload caps. On rejection log a WARNING with key + reason
        (NEVER the value) and raise ValueError -- Pydantic turns it into 422.
        """
        extras = self.model_extra or {}
        keys_total = len(type(self).model_fields) + len(extras)

        def _reject(key: str, reason: str, payload_bytes: int = -1) -> None:
            logger.warning(
                "[settings] POST rejected: keys=%d bytes=%d offending=%s reason=%s",
                keys_total,
                payload_bytes,
                key,
                reason,
            )
            raise ValueError(f"key={key} reason={reason}")

        # 1. Total serialized payload size guard.
        try:
            serialized = _json_caps.dumps(self.model_dump(), separators=(",", ":"), default=str)
        except (TypeError, ValueError) as exc:
            _reject("<payload>", f"unserializable ({exc})")
            return self  # unreachable; _reject raises
        total_bytes = len(serialized.encode("utf-8"))
        if total_bytes > MAX_TOTAL_BYTES:
            _reject("<payload>", f"total>{MAX_TOTAL_BYTES}B", total_bytes)

        def _walk(value: object, depth: int, parent_key: str) -> None:
            if depth > 2:
                _reject(parent_key, "depth>2", total_bytes)
            if isinstance(value, dict):
                if len(value) > MAX_DICT_KEYS:
                    _reject(parent_key, f"dict_keys>{MAX_DICT_KEYS}", total_bytes)
                for k, v in value.items():
                    if not isinstance(k, str) or len(k) > MAX_KEY_LEN:
                        _reject(str(k)[:64], f"key_len>{MAX_KEY_LEN}", total_bytes)
                    _walk(v, depth + 1, f"{parent_key}.{k}" if parent_key else k)
            elif isinstance(value, list):
                if len(value) > MAX_LIST_ITEMS:
                    _reject(parent_key, f"list_items>{MAX_LIST_ITEMS}", total_bytes)
                for i, item in enumerate(value):
                    _walk(item, depth + 1, f"{parent_key}[{i}]")
            else:
                # Leaf: cap serialized length.
                try:
                    leaf = _json_caps.dumps(value, separators=(",", ":"), default=str)
                except (TypeError, ValueError) as exc:
                    _reject(parent_key, f"unserializable_leaf ({exc})", total_bytes)
                    return
                if len(leaf.encode("utf-8")) > MAX_VALUE_BYTES:
                    _reject(parent_key, f"value_bytes>{MAX_VALUE_BYTES}", total_bytes)

        # 2. Walk extras (unknown keys flowing through extra: "allow").
        if len(extras) > MAX_DICT_KEYS:
            _reject("<extras>", f"extras_keys>{MAX_DICT_KEYS}", total_bytes)
        for k, v in extras.items():
            if not isinstance(k, str) or len(k) > MAX_KEY_LEN:
                _reject(str(k)[:64], f"key_len>{MAX_KEY_LEN}", total_bytes)
            _walk(v, depth=1, parent_key=k)

        # 3. Walk declared list/dict fields that field-level constraints
        #    cannot fully express (cross-cutting value-size check).
        if self.shortcuts is not None:
            _walk(self.shortcuts, depth=1, parent_key="shortcuts")
        if self.scan_folders:
            _walk(self.scan_folders, depth=1, parent_key="scan_folders")

        return self


class SmartPlReq(BaseModel):
    """`artist_threshold` is accepted for older clients and ignored — artist
    playlists come from the Artist Hub projection, not from this route."""

    artist_threshold: int = 3
    label_threshold: int = 3


class CleanTitlesReq(BaseModel):
    track_ids: list[str]
    dry_run: bool = False


class CreatePlReq(BaseModel):
    name: str
    parent_id: str = "ROOT"
    type: str = "1"  # 1=Playlist, 0=Folder
    track_ids: list[str] = []


class RenamePlReq(BaseModel):
    pid: str
    name: str


class MovePlReq(BaseModel):
    pid: str
    parent_id: str
    target_id: str | None = None
    position: str | None = "inside"


class DeletePlReq(BaseModel):
    pid: str


class TrackPlReq(BaseModel):
    pid: str
    track_id: str


class AudioImportReq(BaseModel):
    file_path: str
    depth: _Literal["rekordbox", "high"] | None = None


class AudioStatusReq(BaseModel):
    task_id: str


class AnalyzeTrackReq(BaseModel):
    depth: _Literal["rekordbox", "high"] | None = None


class AnalyzeFullReq(BaseModel):
    force: bool = False  # Re-analyze even if already analyzed
    depth: _Literal["rekordbox", "high"] | None = None


class AnalyzeBatchReq(BaseModel):
    track_ids: list[str] | None = None  # None = auto-detect unanalyzed
    force: bool = False
    depth: _Literal["rekordbox", "high"] | None = None


class MergeReq(BaseModel):
    category: str  # "artists", "labels", "albums"
    source_name: str
    target_name: str


class RbxSyncReq(BaseModel):
    """Tracks by id (``playlist_name`` makes them one playlist), one library playlist/folder,
    or the ``whole_library`` with every playlist."""

    track_ids: list[str] = _Field(default_factory=list)
    whole_library: bool = False
    filename: str | None = "rekordbox_export.xml"
    playlist_id: str | None = None
    playlist_name: str | None = None


class RbxImportReq(BaseModel):
    xml_path: str


class PlCreateReq(BaseModel):
    name: str
    parent_id: str = "ROOT"
    type: str = "1"  # 0=Folder, 1=Playlist


class PlRenameReq(BaseModel):
    pid: str
    name: str


class PlDeleteReq(BaseModel):
    pid: str


class PlMoveReq(BaseModel):
    pid: str
    parent_id: str
    target_id: str | None = None
    position: str = "inside"


class PlReorderReq(BaseModel):
    """``from_index`` / ``target_index``: 0-based, in the order GET /api/playlist/{pid}/tracks returns."""

    pid: str
    track_id: str
    target_index: int
    from_index: int | None = None


class PlRemoveTrackReq(BaseModel):
    """``index``: 0-based position in GET /api/playlist/{pid}/tracks; None = the first entry."""

    pid: str
    track_id: str
    index: int | None = None


class ProjectReq(BaseModel):
    name: str
    data: dict[str, Any]


class DBModeReq(BaseModel):
    mode: str  # "xml" or "live"
    load: bool = True  # False: switch only, the caller opens or creates a library next


class ArtistFavouriteReq(BaseModel):
    collection_id: str | None = None  # stable sidecar id; wins when both are given
    name: str | None = None  # raw library name — creates the collection if unseen


class ArtistSyncModeReq(BaseModel):
    mode: str  # "auto" | "review" | "off"


class ArtistMergePreviewReq(BaseModel):
    """One variant group to cost. `names` are raw library spellings, not sidecar ids."""

    names: list[str] = []
    canonical: str | None = None  # None → the engine's suggestion for the group


class ArtistMergeApplyReq(ArtistMergePreviewReq):
    """Same group plus the three effects the confirm dialog has to state up front."""

    write_tags: bool = True
    verify_bytes: bool | None = None  # None → on at/below merge.VERIFY_BYTES_MAX_TRACKS
    delete_orphans: bool = False  # opt-in: hard delete, no tombstone, detaches 5 columns


class ArtistMergeRevertReq(BaseModel):
    write_tags: bool = True  # restore the file tags too, not just the DB rows


class ArtistProjectionSyncReq(BaseModel):
    dry_run: bool = False  # writes nothing at all; allowed while Rekordbox is open


class ArtistLinkReq(BaseModel):
    """Bind an artist to a SoundCloud account. A profile URL or a bare permalink."""

    url_or_permalink: str = ""


class ArtistDownloadMissingReq(BaseModel):
    """What to queue. Explicit ids OR `auto_queue`, never both — see the route docstring."""

    sc_ids: list[str] = []
    auto_queue: bool = False


class ArtistTrackRoleReq(BaseModel):
    """Pin one catalogue track's role for one artist. `null` clears the pin."""

    role: str | None = None


class ArtistLinksRefreshReq(BaseModel):
    """One Find-links click. `musicbrainz: false` asks SoundCloud only."""

    musicbrainz: bool = True


class ArtistLinkAddReq(BaseModel):
    """A profile URL the user pasted. Classified before it is stored, never kept raw."""

    url: str = _Field(max_length=artist_links.MAX_URL_LENGTH)


class ArtistLinkRemoveReq(BaseModel):
    """One link to take off, by `url_key`: a manual link is deleted, a fetched one hidden."""

    url_key: str = _Field(max_length=512)


class ArtistMusicBrainzReq(BaseModel):
    """The MusicBrainz artist the user picked out of the refresh's candidates."""

    mbid: str = _Field(max_length=64)


class ArtistTrackAssignReq(BaseModel):
    """One manual correction to an artist's local tracks. `clear` hands the track back.

    `role` is checked by the engine (400), not here, so an unknown role reads as the
    domain refusal it is. `name` lets the first write store an artist the library only
    names — see the route docstring.
    """

    action: _Literal["assign", "exclude", "clear"]
    role: str | None = _Field(default=None, max_length=32)
    name: str | None = _Field(default=None, max_length=512)


class DownloadNamesReq(BaseModel):
    """Artist/Title for a downloaded track: a taken suggestion, or the raw names an undo restores.

    Both required, stripped, 1..512 chars. Control characters and line breaks are refused
    (422): a NUL splits an ID3v2.4 text frame into two values, a newline breaks every
    one-line view of the name.
    """

    model_config = {"str_strip_whitespace": True}

    artist: str = _Field(min_length=1, max_length=512)
    title: str = _Field(min_length=1, max_length=512)

    @_fv("artist", "title")
    @classmethod
    def _one_printable_line(cls, value: str) -> str:
        # Cc = C0/C1 controls incl. NUL and DEL; Zl/Zp = U+2028 / U+2029.
        if any(unicodedata.category(ch) in ("Cc", "Zl", "Zp") for ch in value):
            raise ValueError("control characters and line breaks are not allowed")
        return value


# NOTE: Library auto-load is handled by _on_startup() near the bottom of this file.
# A second startup hook here was causing the DB to load twice (~90s startup).
# Removed — do not add another startup handler here.

# --- ENDPOINTS ---

import contextlib

from fastapi import Request


def _content_disposition_inline(filename: str) -> str:
    """Build an RFC 6266 ``Content-Disposition: inline`` value, latin-1 safe.

    HTTP header values are latin-1 encoded by the ASGI server; a filename with a
    non-latin-1 codepoint (e.g. "ANNĒ …" → U+0112) makes Starlette's
    ``Response.init_headers`` raise ``UnicodeEncodeError`` → 500. Mirror
    Starlette's ``FileResponse``: emit ``filename*=utf-8''…`` for non-ASCII names
    plus an ASCII-stripped ``filename=`` fallback for legacy clients. The
    ``filename=`` token is quoted-string-escaped and control-char-stripped so the
    helper stays injection-safe if reused on DB/user-derived strings (track
    titles, tags) rather than only OS-validated basenames.
    """
    from urllib.parse import quote

    # Drop control / separator chars (header folding, garbled token).
    visible = "".join(c for c in filename if c.isprintable())

    def _quoted(token: str) -> str:
        return token.replace("\\", "\\\\").replace('"', '\\"')

    try:
        visible.encode("ascii")
        return f'inline; filename="{_quoted(visible)}"'
    except UnicodeEncodeError:
        ascii_fallback = visible.encode("ascii", "ignore").decode("ascii") or "audio"
        return f"inline; filename=\"{_quoted(ascii_fallback)}\"; filename*=utf-8''{quote(filename)}"


# Blocking file reads per chunk; sync generators make Starlette iterate them
# in its threadpool instead of on the event loop.
_STREAM_CHUNK_BYTES = 1024 * 1024

#: Content-Type per stored format. AIFF never goes out raw (``playable_audio`` WAV view).
_STREAM_MEDIA_TYPES = {
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".flac": "audio/flac",
    ".m4a": "audio/mp4",
    ".ogg": "audio/ogg",
}


def _read_file_range(file_path: Path, start: int, end: int) -> Iterator[bytes]:
    """Bytes ``start..end`` (inclusive) of ``file_path`` in 1 MiB reads. Blocking.

    Reopened per chunk, like ``playable_audio._read_block``: the browser reads a playing
    track slowly, and a handle held between chunks blocks the tag writer's atomic
    ``os.replace`` (``app/tag_backups.py``) on Windows for as long as it plays.
    """
    pos = start
    while pos <= end:
        with open(file_path, "rb") as f:
            f.seek(pos)
            data = f.read(min(_STREAM_CHUNK_BYTES, end - pos + 1))
        if not data:
            break
        pos += len(data)
        yield data


def _byte_range_response(
    request: Request,
    size: int,
    read_range: Callable[[int, int], Iterator[bytes]],
    media_type: str,
    filename: str,
) -> Response:
    """One RFC 7233 Range answer for every stream route, raw file and WAV view alike.

    Single range only (``a-b``, ``a-``, ``-n``; ``n`` past the size = whole file) -> 206.
    No, malformed or multi-range header -> 200 with the whole file (RFC 7233 lets a
    server ignore Range; no multipart/byteranges). Unsatisfiable -> 416 ``bytes */size``.
    HEAD gets the same status and headers, no body, and reads nothing.
    """
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Disposition": _content_disposition_inline(filename),
        "Cache-Control": "no-cache",
    }
    start, end, status = 0, size - 1, 200
    range_header = request.headers.get("range")
    if range_header:
        try:
            byte_range = playable_audio.parse_range(range_header, size)
        except ValueError as e:
            return Response(
                status_code=416,
                headers={"Content-Range": f"bytes */{size}"},
                content=f"Invalid range: {e}",
            )
        if byte_range is not None:
            start, end = byte_range
            status = 206
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    headers["Content-Length"] = str(end - start + 1)
    if request.method == "HEAD":
        return Response(status_code=status, media_type=media_type, headers=headers)
    return StreamingResponse(
        read_range(start, end), status_code=status, media_type=media_type, headers=headers
    )


async def _audio_stream_response(path: str, request: Request) -> Response:
    """Shared body of ``/api/stream`` and ``/api/audio/stream`` (GET + HEAD).

    AIFF goes out as a virtual WAV (Chromium decodes no AIFF); every other format as stored.
    """
    file_path = validate_audio_path(path)
    if playable_audio.needs_wav_view(file_path):
        try:
            view = await asyncio.to_thread(playable_audio.describe, file_path)
        except playable_audio.WavViewError as e:
            logger.warning("op=wav_view file=%s err=%s", file_path.name, e)
            raise HTTPException(415, "Audio encoding not supported for playback") from e
        return _byte_range_response(
            request,
            view.size,
            lambda start, end: playable_audio.iter_range(view, start, end),
            "audio/wav",
            playable_audio.wav_filename(file_path.name),
        )

    return _byte_range_response(
        request,
        file_path.stat().st_size,
        lambda start, end: _read_file_range(file_path, start, end),
        _STREAM_MEDIA_TYPES.get(file_path.suffix.lower(), "application/octet-stream"),
        file_path.name,
    )


@app.api_route("/api/stream", methods=["GET", "HEAD"])
async def stream_audio(path: str, request: Request):
    """Streams an audio file with HTTP Range support — required for browser seeking."""
    return await _audio_stream_response(path, request)


def _waveform_body(file_path: Path, pps: int) -> bytes:
    """Waveform response JSON for ``file_path`` (blocking: stat, cache I/O, DSP).

    Serialized with JSONResponse's json.dumps settings, so a cached body is
    byte-identical to what returning the dict produced.
    """
    cache = get_waveform_cache()
    st = file_path.stat()
    path_str = str(file_path)
    t0 = time.monotonic()
    body = cache.get(path_str, pps, st)
    if body is not None:
        logger.info(
            "waveform cache HIT pps=%d %.0fms path=%s",
            pps,
            (time.monotonic() - t0) * 1000,
            path_str,
        )
        return body
    data = AudioEngine.generate_multiband_waveform(path_str, pixels_per_second=pps)
    body = json.dumps(
        data, ensure_ascii=False, allow_nan=False, indent=None, separators=(",", ":")
    ).encode("utf-8")
    cache.put(path_str, pps, st, body)
    logger.info(
        "waveform cache MISS pps=%d computed in %.2fs path=%s",
        pps,
        time.monotonic() - t0,
        path_str,
    )
    return body


# (normcase path, pps) -> running computation; concurrent opens of one track
# share it. Entries drop out when the task finishes.
_waveform_inflight: dict[tuple[str, int], asyncio.Task[bytes]] = {}


def _waveform_task_done(key: tuple[str, int], task: asyncio.Task[bytes]) -> None:
    if _waveform_inflight.get(key) is task:
        del _waveform_inflight[key]
    if not task.cancelled():
        task.exception()  # retrieved: every waiter may have disconnected


@app.get("/api/audio/waveform")
async def get_multiband_waveform(path: str, pps: int = Query(50, ge=1)):
    """Returns 3-band waveform data for professional visualization.

    DSP + cache I/O run in a worker thread. Disk cache keyed on
    (file, mtime, size, pps) -> reopening a track skips librosa entirely.
    """
    file_path = validate_audio_path(path)
    key = (os.path.normcase(str(file_path)), pps)
    task = _waveform_inflight.get(key)
    if task is None:
        task = asyncio.create_task(asyncio.to_thread(_waveform_body, file_path, pps))
        _waveform_inflight[key] = task
        task.add_done_callback(functools.partial(_waveform_task_done, key))
    try:
        # shield: a disconnecting client must not cancel a computation that
        # other requests are awaiting.
        body = await asyncio.shield(task)
    except Exception as e:
        logger.error(f"Waveform generation failed: {e}")
        raise HTTPException(500, safe_error_message(e))
    return Response(content=body, media_type="application/json")


class FileRevealReq(BaseModel):
    path: str


@app.post("/api/file/reveal", dependencies=[Depends(require_session)])
def file_reveal(r: FileRevealReq):
    """Open the OS file explorer pointing at the given audio file path.

    SECURITY: the path is sandboxed via ``validate_audio_path`` so any
    authenticated caller can only reveal **audio files** inside
    ``ALLOWED_AUDIO_ROOTS`` (or paths already known to ``db.tracks``).
    See docs/research/research/evaluated_security-api-file-reveal-sandbox.md.
    """
    try:
        p = validate_audio_path(r.path)
        import subprocess
        import sys

        if sys.platform == "win32":
            subprocess.run(["explorer", "/select,", str(p)], check=False)
        elif sys.platform == "darwin":
            subprocess.run(["open", "-R", str(p)], check=False)
        else:
            subprocess.run(["xdg-open", str(p.parent)], check=False)
        return {"status": "success"}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, safe_error_message(e))


_FILE_WRITE_EXTENSIONS = {".rbep", ".json", ".txt", ".cue", ".m3u", ".m3u8"}


@app.post("/api/file/write", dependencies=[Depends(require_session)])
async def file_write(r: FileWriteReq):
    """Writes text content to a file. The DAW saves projects via POST /api/projects/rbep/{name}.

    SECURITY: previously wrote to *any* path on disk ("we trust the path")
    which made every unauthenticated caller a remote-file-write primitive.
    Now constrained to:
      - paths resolving inside ALLOWED_AUDIO_ROOTS, and
      - an allow-list of text-project extensions (.rbep / .json / .txt /
        .cue / .m3u / .m3u8).
    Broader auth rework: docs/research/research/idea_security-api-auth-hardening.md.
    """
    try:
        path = Path(r.path)
        if not path.is_absolute():
            path = Path(APP_DIR).parent / r.path
        try:
            resolved = path.resolve()
        except (ValueError, OSError) as e:
            raise HTTPException(status_code=400, detail=f"Invalid path: {e}")

        if resolved.suffix.lower() not in _FILE_WRITE_EXTENSIONS:
            raise HTTPException(
                status_code=400,
                detail=f"File extension not allowed for write: {resolved.suffix}",
            )

        if not any(resolved.is_relative_to(root) for root in ALLOWED_AUDIO_ROOTS):
            logger.warning(
                "SECURITY: Blocked /api/file/write outside allowed roots: %s",
                resolved,
            )
            raise HTTPException(
                status_code=403,
                detail="Path outside allowed directories",
            )

        resolved.parent.mkdir(parents=True, exist_ok=True)
        # newline="": the content as sent. Text mode on Windows turned every CRLF into CR CR LF.
        with open(resolved, "w", encoding="utf-8", newline="") as f:
            f.write(r.content)

        return {"status": "success", "path": str(resolved)}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"File write error: {e}")
        raise HTTPException(500, safe_error_message(e))


def _replace_and_load_xml(src: BinaryIO, target_path: Path) -> Path | None:
    """Swap the upload in as ``target_path`` and load it (see ``app/xml_upload.py``).

    Under db_lock: once loaded, target_path *is* the library file, so the
    overwrite must not interleave with a save_xml from another thread. Pending
    changes are flushed first: load_xml would otherwise flush them over the upload.
    """
    with db_lock():
        if not db.xml_db.flush():
            raise HTTPException(500, "Could not save the current library; nothing was replaced.")
        backup = replace_library_xml(
            src,
            target_path,
            db.load_library,
            _STREAM_CHUNK_BYTES,
            lambda: db.xml_db.load_error,
        )
        db.replaced_count += 1
        return backup


@app.post("/api/xml/import", dependencies=[Depends(require_session)])
async def import_xml(file: UploadFile = File(...)):
    """Load an uploaded Rekordbox XML as the XML library. Cleans nothing (see xml_cleaner).

    409 in live mode: there it overwrote ``rekordbox.xml`` and reloaded master.db.
    """
    if getattr(db, "mode", None) == "live":
        raise HTTPException(
            409,
            "Loading a Rekordbox XML replaces the XML library and works in XML mode only. "
            "Your Rekordbox library is open.",
        )
    try:
        # SECURITY: Validate file extension
        if not file.filename or not file.filename.lower().endswith(".xml"):
            raise HTTPException(400, "Only XML files are accepted")

        # SECURITY: Fixed target path — no user-controlled filename
        target_path = Path("rekordbox.xml")
        backup = await asyncio.to_thread(_replace_and_load_xml, file.file, target_path)
        _import_waiting_files()

        return {
            "status": "success",
            "message": "XML Uploaded and Scanned",
            "tracks": len(db.tracks),
            "playlists": len(db.playlists),
            "backup": backup.name if backup else None,
        }
    except InvalidLibraryXml as e:
        raise HTTPException(400, str(e)) from e
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"XML Error: {e}")
        raise HTTPException(400, safe_error_message(e))


@app.get("/api/genres")
def get_genres():
    return db.get_all_genres()


# Per-track data no list view reads: full beat grid, cues, XML position marks,
# phrase analysis. The editors fetch these per track.
_LIGHT_DROP_FIELDS = ("beatGrid", "Cues", "positionMarks", "phrases")


def _light_track(t: dict[str, Any]) -> dict[str, Any]:
    # dict(t) is a single C-level copy. The beatgrid loader thread inserts
    # beatGrid into these cached dicts while the boot-time list fetches run;
    # a comprehension over t.items() raises on that size change, and the
    # route's except would turn it into an empty library. The cached dict is
    # never touched: USB export and rekordbox.xml read their grids and cues.
    d = dict(t)
    for k in _LIGHT_DROP_FIELDS:
        d.pop(k, None)
    return d


# Genre-atlas hints: read-only suggestions from app/genre_atlas.py. Nothing here writes; the UI
# saves a picked genre through the normal track update route.
GENRE_HINT_MAX_LEN = 500
GENRE_HINT_MAX_BPM = 400.0
_GenreHintStr = _Annotated[str | None, Query(max_length=GENRE_HINT_MAX_LEN)]
_GenreHintLimit = _Annotated[int, Query(ge=1, le=20)]


def _track_text(track: dict[str, Any], *keys: str) -> str | None:
    """First non-empty value among ``keys`` as a string, else None."""
    for key in keys:
        value = track.get(key)
        if value is not None and str(value).strip():
            return str(value)
    return None


def _track_bpm(track: dict[str, Any]) -> float | None:
    """Track BPM as a float inside (0, GENRE_HINT_MAX_BPM), else None (missing / unparsable)."""
    try:
        bpm = float(track.get("BPM") or 0)
    except (TypeError, ValueError) as e:
        logger.debug("op=track_genre_suggestions bpm_unparsable err=%s", e)
        return None
    return bpm if 0 < bpm < GENRE_HINT_MAX_BPM else None


def _library_genre_names() -> list[str]:
    """Genre names in the active library; accepts ``{id, name}`` rows and plain strings."""
    names: list[str] = []
    for row in db.get_all_genres() or []:
        name = row.get("name") if isinstance(row, dict) else row
        if isinstance(name, str) and name.strip():
            names.append(name)
    return names


def _library_genre_counts(exclude_tid: str) -> dict[str, int]:
    """Tracks per atlas genre in the active library, without the track that is asked about."""
    tracks = list(db.tracks.items())  # snapshot: a reload may swap or grow the dict meanwhile
    return get_atlas().library_counts(
        _track_text(t, "Genre") for tid, t in tracks if str(tid) != str(exclude_tid)
    )


@app.get("/api/genre-atlas/suggest")
def genre_atlas_suggest(
    title: _GenreHintStr = None,
    artist: _GenreHintStr = None,
    genre: _GenreHintStr = None,
    comment: _GenreHintStr = None,
    label: _GenreHintStr = None,
    soundcloud: _GenreHintStr = None,
    bpm: _Annotated[float | None, Query(gt=0, lt=GENRE_HINT_MAX_BPM)] = None,
    limit: _GenreHintLimit = 8,
) -> dict[str, Any]:
    """Ranked genre candidates (with reasons) for free-form track metadata.

    Independent of the library: the text may describe a library track, which must not count.
    """
    result = get_atlas().suggest(
        title=title,
        artist=artist,
        genre=genre,
        comment=comment,
        label=label,
        soundcloud=soundcloud,
        bpm=bpm,
        limit=limit,
    )
    logger.debug(
        "op=genre_atlas_suggest limit=%d candidates=%d bpm_only=%s",
        limit,
        len(result["candidates"]),
        result["bpm_only"],
    )
    return result


@app.get("/api/track/{tid}/genre-suggestions")
def track_genre_suggestions(tid: str, limit: _GenreHintLimit = 8) -> dict[str, Any]:
    """Genre candidates for a library track, each with the library's own spelling if present."""
    track = db.get_track_details(tid)
    if not track:
        raise HTTPException(404, "Track not found")
    current_genre = _track_text(track, "Genre")
    result = get_atlas().suggest(
        title=_track_text(track, "Title"),
        artist=_track_text(track, "Artist", "ArtistName"),
        genre=current_genre,
        comment=_track_text(track, "Comment"),
        label=_track_text(track, "Label"),
        bpm=_track_bpm(track),
        limit=limit,
        library_counts=_library_genre_counts(tid),
    )
    library_genres = _library_genre_names()
    for cand in result["candidates"]:
        cand["library_genre"] = library_spelling(cand, library_genres)
    result["track"] = {"id": tid, "genre": current_genre}
    logger.debug(
        "op=track_genre_suggestions tid=%s candidates=%d library_genres=%d",
        tid,
        len(result["candidates"]),
        len(library_genres),
    )
    return result


def _json_default(o: Any) -> Any:
    """``json.dumps`` fallback for the odd non-JSON value in a track dict (Path, date...)."""
    return jsonable_encoder(o)


def _encode_track_list(tracks: list[dict[str, Any]]) -> bytes:
    """JSON array of ``tracks``, encoded like Starlette's ``JSONResponse``.

    One ``json.dumps`` per track, not one for the list: the C encoder holds the GIL
    for a whole call, and the full list is ~145 MB once the beat grids are loaded.
    Short calls let the event-loop thread run in between.
    """
    parts = [
        json.dumps(
            t, default=_json_default, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        )
        for t in tracks
    ]
    return ("[" + ",".join(parts) + "]").encode("utf-8")


def _track_list_response(tracks: list[dict[str, Any]], light: bool) -> Response:
    """A track list route's answer: light rows unless asked for the full ones.

    Encoded here, in the threadpool: a returned list is serialised on the event loop.
    The 2579-track smart list "Kein Genre" was 78 MB and blocked the backend for 8.8 s.
    """
    rows = [_light_track(t) for t in tracks] if light else tracks
    return Response(content=_encode_track_list(rows), media_type="application/json")


def _failed_list(what: str, error: Exception, loading: bool) -> Response:
    """Answer of a track list route whose read raised ``error``.

    ``[]`` while no library is open or one is being loaded (``loading``: it was when the
    read began), the data is not complete then. Else 404 / 500: an empty list would look
    like a list without tracks.
    """
    if not db.loaded or loading or db.loading:
        return Response(content=b"[]", media_type="application/json")
    if isinstance(error, PlaylistNotFound):
        raise HTTPException(404, "This playlist is not in the library.") from error
    raise HTTPException(
        500, f"The {what} could not be read: {safe_error_message(error)}"
    ) from error


@app.get("/api/library/tracks")
def get_library_tracks(light: bool = False) -> Response:
    """Every track of the loaded library (hide_streaming applied).

    ``light=true`` leaves out beatGrid, Cues, positionMarks and phrases.

    Returns a ready ``Response`` encoded here, in the threadpool. For a returned list
    FastAPI runs ``jsonable_encoder`` and ``json.dumps`` on the event loop; for the full
    list that froze every other request (health, task polls) for ~18 s.

    A failed read answers 500; ``[]`` only without an open library or during a load.
    """
    loading = db.loading
    try:
        tracks = db.get_all_tracks()
        logger.info(f"Returning {len(tracks)} tracks for library view")
        payload = [_light_track(t) for t in tracks] if light else tracks
        return Response(content=_encode_track_list(payload), media_type="application/json")
    except Exception as e:
        logger.error(f"Failed to fetch library tracks: {e}")
        return _failed_list("library", e, loading)


def _health_list_response(tracks: list[dict[str, Any]]) -> Response:
    """Library-Health list: light rows, encoded in the threadpool like /api/library/tracks.

    A returned list of full track dicts was serialised on the event loop: with the beat
    grids loaded, "Lost" (4403 of 5042 tracks) was 130 MB and froze the backend for 19 s.
    """
    return Response(
        content=_encode_track_list([_light_track(t) for t in tracks]),
        media_type="application/json",
    )


@app.get("/api/insights/low_quality")
def get_low_quality_tracks(background_tasks: BackgroundTasks) -> Response:
    """Tracks below the bitrate threshold (setting ``insights_bitrate_threshold``).

    A file converted from an MP3 counts with the MP3's bitrate, one from another lossy
    codec only if that original is tier C or D (AAC below 186 kbps): its row carries the
    real rate of the new file, 1411 for an AIFF made from an MP3 128.

    An AAC file follows the same rule with its rate by size and length (``scanner.aac_file_kbps``),
    and its returned row shows that rate. ALAC in an .m4a (by size) is no low quality.
    """
    from app.quality_audit import origins, scanner, store, tiers

    threshold = 320
    try:
        from .services import SettingsManager

        settings = SettingsManager.load()
        threshold = int(settings.get("insights_bitrate_threshold", 320))
    except Exception as e:
        logger.warning(f"Could not load bitrate threshold from settings: {e}")

    tracks = []
    source = list(db.tracks.values())
    limits = origins.limiting_kbps(scanner.library_origins(source))
    background_tasks.add_task(origins.pin)  # digests for the records just written

    for t in source:
        try:
            br = t.get("Bitrate", t.get("BitRate", 0))
            real = scanner.aac_file_kbps(t)
            if real:
                weak = real < tiers.ALAC_MIN_KBPS and tiers.lossy_tier("aac", real) in ("C", "D")
                br = real if weak else max(real, threshold)
            if limits:
                br = min(int(br), limits.get(store.path_key(t.get("path") or ""), int(br)))
            if int(br) < threshold and int(br) > 0:
                # A copy: smart lists, the XML export and the format swap read the cached value.
                tracks.append({**t, "Bitrate": real} if real else t)
        except (ValueError, TypeError) as e:
            logger.debug(f"Skipping track with invalid bitrate: {t.get('Name', '?')}: {e}")

    return _health_list_response(tracks)


@app.get("/api/insights/no_artwork")
def get_no_artwork_tracks() -> Response:
    try:
        return _health_list_response(db.get_tracks_missing_artwork())
    except Exception as e:
        logger.error(f"Error fetching no-artwork tracks: {e}")
        return _health_list_response([])


@app.get("/api/insights/lost")
def get_lost_tracks() -> Response:
    logger.info("Fetching lost tracks (low play count)...")

    threshold = 0
    try:
        from .services import SettingsManager

        settings = SettingsManager.load()
        threshold = int(settings.get("insights_playcount_threshold", 0))
    except Exception as e:
        logger.warning(f"Could not load playcount threshold from settings: {e}")

    tracks = []
    for t in db.tracks.values():
        try:
            pc = int(t.get("PlayCount", 0))
            if pc <= threshold:
                tracks.append(t)
        except (ValueError, TypeError) as e:
            logger.debug(f"Skipping track with invalid playcount: {t.get('Name', '?')}: {e}")
    return _health_list_response(tracks)


@app.get("/api/labels")
def get_labels():
    return db.get_all_labels()


@app.get("/api/albums")
def get_albums():
    return db.get_all_albums()


@app.post("/api/metadata/merge", dependencies=[Depends(require_session)])
def merge_metadata(r: MergeReq):
    try:
        from .services import MetadataManager

        MetadataManager.add_mapping(r.category, r.source_name, r.target_name)
        db.refresh_metadata()
        return {"status": "success"}
    except Exception as e:
        raise HTTPException(500, str(e))


# --- METADATA FIXER (docs/research/implement/inprogress_metadata-name-fixer.md) -------
#
# scan + CSV are pure reads: no master.db write, no undo-log row. apply / revert run as
# background jobs on the fixer's own single-flight runner; the applier takes db_lock()
# around every master.db write and journals each change in metadata_fixer_log.db (the
# log the artist merge shares — runs are told apart by their note kind, both ways).


class FixerItem(BaseModel):
    track_id: str
    rule_id: int
    before: dict[str, str]  # the values the scan showed; a changed row is skipped


class FixerApplyReq(BaseModel):
    items: list[FixerItem]
    reviewed: int | None = None  # "I reviewed N tracks" — required above the gate


class FixerRevertReq(BaseModel):
    run_id: str


def _fixer_rule_ids(rules: str | None) -> list[int] | None:
    if not rules:
        return None
    try:
        return sorted({int(part) for part in rules.split(",") if part.strip()})
    except ValueError:
        raise HTTPException(400, "rules must be comma-separated rule ids") from None


def _fixer_write_tags() -> bool:
    """Tags follow Settings > "write tags to files", like every other metadata edit."""
    return bool(SettingsManager.load().get("write_tags_to_files", True))


def _fixer_report(rules: str | None) -> dict[str, Any]:
    if not db.loaded:
        raise HTTPException(400, "Library not loaded")
    return fixer_service.scan_report(db.get_all_tracks(), rule_ids=_fixer_rule_ids(rules))


def _fixer_abort() -> Callable[[], bool] | None:
    return _is_rekordbox_running if getattr(db, "mode", None) == "live" else None


@app.get("/api/metadata-fixer/scan", dependencies=[Depends(require_session)])
def metadata_fixer_scan(rules: str | None = None):
    """Every malformed artist/title finding of the loaded library. Writes nothing."""
    return {**_fixer_report(rules), "write_tags": _fixer_write_tags()}


@app.get("/api/metadata-fixer/scan.csv", dependencies=[Depends(require_session)])
def metadata_fixer_scan_csv(rules: str | None = None) -> Response:
    """The scan report as CSV, one line per changed field. Writes nothing."""
    return Response(
        content=fixer_service.report_csv(_fixer_report(rules)),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="metadata-fixer-scan.csv"'},
    )


@app.post("/api/metadata-fixer/apply", dependencies=[Depends(require_session)])
def metadata_fixer_apply(r: FixerApplyReq):
    """Write the reviewed findings. Returns a job id — poll `/api/metadata-fixer/jobs/{id}`.

    Each item names one ticked finding with the `before` values the scan showed; a
    track whose row changed since is skipped. More than `REVIEW_GATE_TRACKS` tracks
    need `reviewed` == that track count (the "I reviewed N tracks" confirmation).
    """
    if not db.loaded:
        raise HTTPException(400, "Library not loaded")
    _reject_while_rekordbox_runs("fixing track names")
    if not r.items:
        raise HTTPException(400, "items must name at least one finding")
    if len(r.items) > fixer_service.MAX_ITEMS:
        raise HTTPException(400, f"At most {fixer_service.MAX_ITEMS} findings per apply")
    tracks = len({item.track_id for item in r.items})
    if tracks > fixer_service.REVIEW_GATE_TRACKS and r.reviewed != tracks:
        raise HTTPException(400, f"Confirm the review of all {tracks} tracks (reviewed={tracks})")
    if _artist_job_lock.locked():
        raise HTTPException(409, "An artist-hub job is running; apply once it has finished")

    plan = fixer_service.plan_fixes(db, [item.model_dump() for item in r.items])
    if not plan.fixes:
        reasons = sorted({s["reason"] for s in plan.skipped})
        raise HTTPException(409, f"Nothing to apply ({', '.join(reasons)}) — scan again")
    write_tags = _fixer_write_tags()
    should_abort = _fixer_abort()

    def _work(progress: Callable[[int, int], None]) -> dict[str, Any]:
        return fixer_service.run_apply(
            db, plan, write_tags=write_tags, should_abort=should_abort, progress=progress
        )

    job_id = fixer_service.JOBS.start("apply", len(plan.fixes), _work)
    if job_id is None:
        raise HTTPException(409, "A metadata-fixer job is already running")
    return {
        "status": "ok",
        "data": {
            "job_id": job_id,
            "total": len(plan.fixes),
            "tracks": plan.tracks_to_change,
            "skipped": plan.skipped,
            "write_tags": write_tags,
        },
    }


@app.post("/api/metadata-fixer/revert", dependencies=[Depends(require_session)])
def metadata_fixer_revert(r: FixerRevertReq):
    """Replay one fixer run in reverse. Returns a job id.

    Only fixer runs: replaying an artist-merge run here would restore the wrong field.
    A field edited after the run is left as it is (counted as a conflict).
    """
    if not db.loaded:
        raise HTTPException(400, "Library not loaded")
    run = None
    if fixer_log.db_exists():
        fixer_log.init_db()
        run = fixer_log.get_run(r.run_id)
    if run is None:
        raise HTTPException(404, f"Unknown metadata-fixer run: {r.run_id}")
    if not fixer_service.is_fixer_run(run):
        raise HTTPException(400, f"Run {r.run_id} is not a metadata-fixer run")
    _reject_while_rekordbox_runs("reverting track names")
    if _artist_job_lock.locked():
        raise HTTPException(409, "An artist-hub job is running; revert once it has finished")
    pending = fixer_service.pending_count(r.run_id)
    write_tags = _fixer_write_tags()
    should_abort = _fixer_abort()

    def _work(progress: Callable[[int, int], None]) -> dict[str, Any]:
        return fixer_service.run_revert(
            db, r.run_id, write_tags=write_tags, should_abort=should_abort, progress=progress
        )

    job_id = fixer_service.JOBS.start("revert", pending, _work)
    if job_id is None:
        raise HTTPException(409, "A metadata-fixer job is already running")
    return {"status": "ok", "data": {"job_id": job_id, "total": pending, "run_id": r.run_id}}


@app.get("/api/metadata-fixer/runs", dependencies=[Depends(require_session)])
def metadata_fixer_runs():
    """Fixer runs, newest first, with change / pending counts. Artist merges left out."""
    runs = fixer_service.list_runs()
    return {"runs": runs, "total": len(runs)}


@app.get("/api/metadata-fixer/jobs/{job_id}", dependencies=[Depends(require_session)])
def metadata_fixer_job(job_id: str):
    """Poll one apply / revert job."""
    job = fixer_service.JOBS.get(job_id)
    if job is None:
        raise HTTPException(404, f"Job not found: {job_id}")
    return {"status": "ok", "data": job}


@app.get("/api/artists")
def get_artists():
    # artists = db.get_all_artists()
    # For XML mode, this might come from cached XML data
    return db.get_all_artists()


@app.get("/api/artist/{aid}/tracks")
def get_artist_tracks(aid: str, light: bool = True) -> Response:
    """``light=false`` adds beatGrid, Cues, positionMarks and phrases."""
    return _track_list_response(db.get_tracks_by_artist(aid) or [], light)


# --- ARTIST HUB (artists.db sidecar) -------------------------------------------------
# Favourites/aliases live in the sidecar, never in master.db. The `art_{i}` ids the
# artist routes above hand out are list positions rebuilt on every library load, so
# nothing here keys on them — the sidecar's own collection_id is the stable handle.


@app.get("/api/artists/hub")
def get_artist_hub(limit: int = artist_registry.DEFAULT_BACKLOG_LIMIT, q: str = ""):
    """Favourite artists + Tier-1 backlog. Pure read, no network calls, no writes.

    `q` filters the backlog server-side, before the limit is applied — filtering only
    the rows already sent would hide every artist ranked below `limit`.
    """
    return artist_registry.hub(db if db.loaded else None, backlog_limit=limit, query=q)


@app.get("/api/artists/browse")
def browse_artists(
    q: str = "",
    limit: int = artist_registry.DEFAULT_BROWSE_LIMIT,
    offset: int = 0,
    sort: str = artist_registry.SORT_NAME,
):
    """Every artist in the library, paged, with favourite state per row. Pure read.

    The hub's suggestion panel is the *backlog* — favourites removed, truncated. This is
    the full list to pick from, so favourites stay in and carry `is_favourite`. Toggling
    goes through the existing POST/DELETE `/api/artists/favourites` routes. Favourite a
    row by `name`, not by `collection_id`: a read derives the id without creating the
    row, so POSTing it back 404s until something has registered the collection. The name
    path resolves to that same id.

    `q` filters and `sort` orders server-side, before `limit`/`offset` — `total` is the
    pre-pagination match count. `limit` is capped at `MAX_BROWSE_LIMIT`; the effective
    paging comes back in the payload.
    """
    return artist_registry.browse(
        db if db.loaded else None, query=q, limit=limit, offset=offset, sort=sort
    )


@app.post("/api/artists/favourites", dependencies=[Depends(require_session)])
def add_artist_favourite(r: ArtistFavouriteReq):
    """Favourite an artist by sidecar id, or by the raw library name a backlog row shows."""
    cid = (r.collection_id or "").strip()
    if cid:
        try:
            added = artist_registry.add_favourite_artist(cid)
        except KeyError:
            raise HTTPException(404, f"Unknown artist collection: {cid}") from None
    else:
        name = (r.name or "").strip()
        if not name:
            raise HTTPException(400, "collection_id or name is required")
        known = artist_schema.resolve_alias(name)
        added = known is None or not artist_schema.is_favourite(str(known["id"]))
        cid = artist_registry.favourite_artist_by_name(name)
    return {"status": "success", "collection_id": cid, "added": added}


@app.delete("/api/artists/favourites/{collection_id}", dependencies=[Depends(require_session)])
def remove_artist_favourite(collection_id: str):
    """Un-favourite. Idempotent — the collection, its aliases and its links survive."""
    removed = artist_registry.remove_favourite_artist(collection_id)
    return {"status": "success", "collection_id": collection_id, "removed": removed}


@app.post("/api/artists/{collection_id}/sync-mode", dependencies=[Depends(require_session)])
def set_artist_sync_mode(collection_id: str, r: ArtistSyncModeReq):
    """Per-artist catalogue sync behaviour: auto / review / off."""
    if artist_schema.get_collection(collection_id) is None:
        raise HTTPException(404, f"Unknown artist collection: {collection_id}")
    try:
        artist_schema.set_sync_mode(collection_id, r.mode)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    return {"status": "success", "collection_id": collection_id, "mode": r.mode}


# --- ARTIST HUB: merge + Rekordbox projection ----------------------------------------
#
# `apply`, `revert` and `projection/sync` are the only master.db writers in this
# feature. They run as background jobs behind ONE single-flight lock: each takes
# `db_lock()` per chunk inside the engine, so letting two of them interleave would put
# two writers on the same content rows. The job record copies the phrase batch's shape
# (`_phrase_jobs`) so the frontend polls one contract, not two.
#
# {job_id: {kind, status, total, done, percent, eta_seconds, cancel_requested,
#           result, error}}
_artist_jobs: dict[str, dict[str, Any]] = {}

# Single-flight guard over every artist-hub write job. Acquired in the start handler so
# the 409 check and the acquire are atomic for the request, released in
# `_run_artist_job`'s finally — the same asymmetry as `_phrase_batch_lock`.
_artist_job_lock = asyncio.Lock()

ARTIST_JOB_MERGE_APPLY = "merge_apply"
ARTIST_JOB_MERGE_REVERT = "merge_revert"
ARTIST_JOB_PROJECTION_SYNC = "projection_sync"

_RB_RUNNING_MERGE = "Rekordbox is running. Close it before merging artists."
_RB_RUNNING_PROJECTION = "Rekordbox is running. Close it before syncing the Artists folder."


def _artist_merge_names(raw: list[str]) -> list[str]:
    """De-duplicated, stripped library spellings — or 400 when the group is empty."""
    names: list[str] = []
    for value in raw:
        name = str(value or "").strip()
        if name and name not in names:
            names.append(name)
    if not names:
        raise HTTPException(400, "names must hold at least one artist spelling")
    return names


def _artist_merge_note(run: Mapping[str, Any]) -> dict[str, Any] | None:
    """A run's note payload when it is an artist merge, else None.

    The undo log is shared with the metadata fixer, so every run this feature hands out
    or reverts is filtered on the kind marker — replaying a fixer run through the merge
    engine would restore the wrong field.
    """
    try:
        payload = json.loads(run.get("note") or "")
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get("kind") != artist_merge.MERGE_RUN_KIND:
        return None
    return payload


def _artist_job_record(kind: str, total: int) -> dict[str, Any]:
    return {
        "kind": kind,
        "status": "running",
        "total": total,
        "done": 0,
        "percent": 0.0,
        "eta_seconds": 0.0,
        "cancel_requested": False,
        "result": None,
        "error": None,
    }


async def _run_artist_job(job_id: str, work: Callable[[], dict[str, Any]]) -> None:
    """Run one artist-hub engine call off the event loop and bank its report.

    `done`/`percent` step 0 → total in one move: `merge.apply`, `merge.revert` and
    `projection.sync` are each a single atomic pass with no progress hook, so a
    per-track counter here would be a fabricated bar. `cancel_requested` is carried for
    shape parity with the phrase batch and nothing sets it — these engines cannot be
    interrupted mid-run; they abort themselves when Rekordbox opens, which surfaces as
    `result.aborted`.
    """
    job = _artist_jobs[job_id]
    loop = asyncio.get_running_loop()
    try:
        job["result"] = await loop.run_in_executor(None, work)
        job["status"] = "done"
        job["done"] = job["total"]
        job["percent"] = 100.0
    except (artist_merge.RekordboxRunningError, artist_projection.RekordboxRunningError) as exc:
        # The handler already 409'd on the process check; landing here means the user
        # opened Rekordbox between the check and the first write.
        logger.warning("[ARTIST] job %s aborted: %s", job_id, exc)
        job["status"] = "error"
        job["error"] = str(exc)
    except Exception as exc:
        logger.error("[ARTIST] job %s crashed: %s", job_id, exc, exc_info=True)
        job["status"] = "error"
        job["error"] = safe_error_message(exc)
    finally:
        # Lock acquired in the start handler; the worker owns its release.
        if _artist_job_lock.locked():
            _artist_job_lock.release()


def _start_artist_job(
    background_tasks: BackgroundTasks,
    kind: str,
    total: int,
    work: Callable[[], dict[str, Any]],
) -> str:
    """Register + schedule a job. The caller must already hold `_artist_job_lock`."""
    job_id = str(uuid.uuid4())
    _artist_jobs[job_id] = _artist_job_record(kind, total)
    logger.info("[ARTIST] job start: job_id=%s kind=%s total=%d", job_id, kind, total)
    background_tasks.add_task(_run_artist_job, job_id, work)
    return job_id


@app.get("/api/artists/jobs/{job_id}")
def artist_job_status(job_id: str):
    """Poll one artist-hub job. Same envelope as `/api/phrase/batch/status`."""
    if job_id not in _artist_jobs:
        raise HTTPException(404, f"Job not found: {job_id}")
    return {"status": "ok", "data": _artist_jobs[job_id]}


@app.get("/api/artists/merge/candidates")
def artist_merge_candidates():
    """Library artist names that fold onto one key, biggest group first. Pure read.

    Deterministic folds only (case, whitespace, `.-_`, apostrophes, `&`/`and`) — never
    fuzzy: a wrong merge is far more expensive than a missed one.
    """
    groups = artist_merge.candidates(db if db.loaded else None)
    return {"candidates": [c.as_dict() for c in groups], "total": len(groups)}


@app.post("/api/artists/merge/preview")
def artist_merge_preview(r: ArtistMergePreviewReq):
    """Exactly what an apply would touch — computed, never performed.

    POST only because the group can be a long list of names; it writes nothing (no
    master.db, no tags, no sidecar) and needs no session.
    """
    if not db.loaded:
        raise HTTPException(400, "Library not loaded")
    names = _artist_merge_names(r.names)
    try:
        # write_tags: what an apply from the hub (no write_tags sent) would do to files.
        return {
            **artist_merge.preview(db, names, r.canonical).as_dict(),
            "write_tags": _merge_writes_tags(True),
        }
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


def _merge_writes_tags(requested: bool) -> bool:
    """A merge touches file tags only when the request asks AND the global switch allows.

    The hub never sends `write_tags`, so the request default (True) used to re-tag the
    audio files even with Settings > "write tags to files" off.
    """
    return bool(requested) and bool(SettingsManager.load().get("write_tags_to_files", True))


@app.post("/api/artists/merge/apply", dependencies=[Depends(require_session)])
async def artist_merge_apply(r: ArtistMergeApplyReq, background_tasks: BackgroundTasks):
    """Repoint a variant group onto one canonical artist. Journalled, revertable.

    Returns a job id immediately — poll `/api/artists/jobs/{job_id}`. One artist-hub
    job at a time (409 while one is in flight), and 409 while Rekordbox holds the
    library. The preview runs here so a group with nothing to absorb, an unknown name
    or an unusable backend fails as a 4xx instead of as a background-job error.
    """
    if not db.loaded:
        raise HTTPException(400, "Library not loaded")
    if _is_rekordbox_running():
        raise HTTPException(409, _RB_RUNNING_MERGE)

    names = _artist_merge_names(r.names)
    try:
        plan = artist_merge.preview(db, names, r.canonical, measure_files=False)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    if not plan.absorbing:
        raise HTTPException(
            400, f"Nothing to merge into {plan.canonical!r} — the group has one spelling"
        )
    if plan.counts_exact and not plan.tracks_to_rewrite:
        raise HTTPException(
            400,
            f"Nothing to merge into {plan.canonical!r} — every track of the other spelling(s) "
            "credits more than this artist and is left unchanged",
        )
    write_tags = _merge_writes_tags(r.write_tags)

    if _artist_job_lock.locked():
        raise HTTPException(409, "An artist-hub job is already running")
    await _artist_job_lock.acquire()

    def _work() -> dict[str, Any]:
        return artist_merge.apply(
            db,
            names,
            r.canonical,
            write_tags=write_tags,
            verify_bytes=r.verify_bytes,
            delete_orphans=r.delete_orphans,
        ).as_dict()

    job_id = _start_artist_job(
        background_tasks, ARTIST_JOB_MERGE_APPLY, plan.tracks_to_rewrite, _work
    )
    return {
        "status": "ok",
        "data": {
            "job_id": job_id,
            "total": plan.tracks_to_rewrite,
            "group_id": plan.group_id,
            "canonical": plan.canonical,
        },
    }


@app.post("/api/artists/merge/revert/{run_id}", dependencies=[Depends(require_session)])
async def artist_merge_revert(
    run_id: str,
    background_tasks: BackgroundTasks,
    r: ArtistMergeRevertReq = ArtistMergeRevertReq(),
):
    """Replay one merge run's journal in reverse. Returns a job id.

    Only artist-merge runs are accepted: the undo log is shared with the metadata
    fixer, and replaying a fixer run here would restore the wrong field.
    """
    if not db.loaded:
        raise HTTPException(400, "Library not loaded")
    fixer_log.init_db()
    run = fixer_log.get_run(run_id)
    if run is None:
        raise HTTPException(404, f"Unknown merge run: {run_id}")
    if _artist_merge_note(run) is None:
        raise HTTPException(400, f"Run {run_id} is not an artist merge")
    if _is_rekordbox_running():
        raise HTTPException(409, _RB_RUNNING_MERGE)

    pending = sum(1 for m in fixer_log.get_mutations(run_id) if not m["reverted"])
    write_tags = _merge_writes_tags(r.write_tags)

    if _artist_job_lock.locked():
        raise HTTPException(409, "An artist-hub job is already running")
    await _artist_job_lock.acquire()

    def _work() -> dict[str, Any]:
        return artist_merge.revert(db, run_id, write_tags=write_tags).as_dict()

    job_id = _start_artist_job(background_tasks, ARTIST_JOB_MERGE_REVERT, pending, _work)
    return {"status": "ok", "data": {"job_id": job_id, "total": pending, "run_id": run_id}}


@app.get("/api/artists/merge/runs")
def artist_merge_runs():
    """Artist-merge runs, newest first — the history the revert button drives.

    Fixer runs in the same log are filtered out; `note` comes back parsed so the UI
    does not have to re-JSON it.
    """
    fixer_log.init_db()
    runs = []
    for run in fixer_log.list_runs():
        note = _artist_merge_note(run)
        if note is not None:
            runs.append({**run, "note": note})
    return {"runs": runs, "total": len(runs)}


@app.post("/api/artists/projection/sync", dependencies=[Depends(require_session)])
async def artist_projection_sync(r: ArtistProjectionSyncReq, background_tasks: BackgroundTasks):
    """Mirror the favourites into Rekordbox as the `Artists` folder. Returns a job id.

    Idempotent: one folder and N playlists however often it runs. `dry_run` writes
    nothing at all — not master.db, not the sidecar — and is allowed while Rekordbox is
    open; a real run is not.
    """
    if not db.loaded:
        raise HTTPException(400, "Library not loaded")
    if artist_projection.playlist_xml_path(db) is None:
        # rbox skips the masterPlaylists6.xml update when the file is not beside
        # master.db, and Rekordbox then drops the playlists on its next restart.
        raise HTTPException(
            400,
            "Rekordbox's masterPlaylists6.xml was not found next to master.db — "
            "playlists written now would vanish on the next Rekordbox restart. "
            "Switch to live mode with a real Rekordbox installation first.",
        )
    if not r.dry_run and _is_rekordbox_running():
        raise HTTPException(409, _RB_RUNNING_PROJECTION)

    total = len(artist_schema.list_favourites(artist_schema.KIND_ARTIST))

    if _artist_job_lock.locked():
        raise HTTPException(409, "An artist-hub job is already running")
    await _artist_job_lock.acquire()

    def _work() -> dict[str, Any]:
        return artist_projection.sync(db, dry_run=r.dry_run)

    job_id = _start_artist_job(background_tasks, ARTIST_JOB_PROJECTION_SYNC, total, _work)
    return {"status": "ok", "data": {"job_id": job_id, "total": total, "dry_run": r.dry_run}}


@app.get("/api/artists/projection/status")
def artist_projection_status():
    """Folder + per-artist projection state. Pure read; renders before the library loads."""
    return artist_projection.status(db if db.loaded else None)


# --- ARTIST HUB: SoundCloud binding, catalogue, batch download -----------------------
#
# ToU guardrails (owner decision, docs/research/implement/inprogress_library-artist-hub.md):
# the catalogue is fetched WHEN THE USER SELECTS AN ARTIST — never speculatively, never
# for an artist nobody bound. Every fetch carries a `CallBudget` (hard per-run cap,
# logged), and the payload lands in the sidecar's TTL cache, not in a permanent mirror.

ARTIST_JOB_DOWNLOAD = "download_missing"

#: Hard per-run call cap for one user-initiated catalogue fetch. 25 pages x 200 items
#: covers a 5000-track artist; anything past that would be a crawl, not a lookup.
ARTIST_CATALOGUE_CALL_BUDGET = sc_api.SC_DEFAULT_CALL_BUDGET

#: Shortest gap between two honoured `refresh=true` reads of the same artist. A forced
#: refresh skips the TTL cache and spends a whole `CallBudget` on the user's OAuth token,
#: so a stuck retry loop in the UI would turn one button into a crawl. Inside the window
#: the read falls back to the cache and answers with the same payload — the session gate
#: stops a foreign caller, this stops an authenticated one.
ARTIST_CATALOGUE_REFRESH_COOLDOWN_S = 60.0

_artist_refresh_lock = threading.Lock()
#: collection_id -> `time.monotonic()` of the last forced refresh that was honoured.
_artist_forced_refresh_at: dict[str, float] = {}


def _claim_forced_refresh(collection_id: str) -> bool:
    """Whether this caller may skip the TTL cache for `collection_id`, stamping the claim."""
    now = time.monotonic()
    with _artist_refresh_lock:
        last = _artist_forced_refresh_at.get(collection_id)
        if last is not None and now - last < ARTIST_CATALOGUE_REFRESH_COOLDOWN_S:
            return False
        _artist_forced_refresh_at[collection_id] = now
        return True


#: Hard per-run cap on one batch-download job. A bigger ask is refused (400) rather than
#: silently trimmed — a truncated queue that looks complete is the failure mode this
#: feature keeps hitting.
ARTIST_DOWNLOAD_MAX_TRACKS = 100

#: Give up waiting on one track. The downloader runs each track in its own daemon thread
#: and signals through `on_complete`; without a ceiling a thread that never calls back
#: would wedge the whole job.
ARTIST_DOWNLOAD_TRACK_TIMEOUT_S = 900.0

# Single-flight guard for the batch download. Deliberately NOT `_artist_job_lock`: that
# one serialises master.db writers (merge / projection) and a download is neither.
_artist_download_lock = asyncio.Lock()

_SC_NOT_CONNECTED = (
    "SoundCloud is not connected. Sign in under SoundCloud, then reload this artist."
)
_SC_SESSION_EXPIRED = "The SoundCloud session expired. Sign in again to refresh the catalogue."
_SC_REFRESH_UNAVAILABLE = (
    "The SoundCloud session needed renewing and SoundCloud could not be reached. "
    "The stored login is untouched — try again once the connection is back."
)


def _artist_sc_token() -> str | None:
    """A token good for the next call, renewed silently. None = no login stored.

    Never logged — not even redacted.

    Raises:
        AuthExpiredError: SoundCloud rejected the stored refresh token; both keyring
            entries are already cleared and the user has to sign in again.
        soundcloud_auth.TransientRefreshError: the token is past its expiry and the
            token endpoint was unreachable. The stored login is kept.
    """
    try:
        return sc_auth.get_access_token()
    except (AuthExpiredError, sc_auth.TransientRefreshError):
        raise
    except Exception as exc:
        logger.warning("[ARTIST] token lookup failed: %s", type(exc).__name__)
        return None


def _sc_access_token() -> str | None:
    """`_artist_sc_token` for the plain SC routes, with the two failures as HTTP codes.

    A rejected refresh is a 401 the frontend answers with a re-login; an unreachable
    token endpoint is a 503, never a 401 — a dropped connection must not throw the
    user at a login button.

    Blocking: a renewal costs one HTTPS round-trip. `async def` handlers call it through
    `asyncio.to_thread`; sync handlers already run in FastAPI's threadpool.
    """
    try:
        return _artist_sc_token()
    except AuthExpiredError:
        raise HTTPException(401, detail="auth_expired") from None
    except sc_auth.TransientRefreshError as exc:
        logger.warning("[SC] token renewal unavailable: %s", exc)
        raise HTTPException(503, detail="sc_refresh_unavailable") from None


def _artist_collection_or_404(collection_id: str) -> dict[str, Any]:
    artist_registry.migrate_legacy_artist_links()
    collection = artist_schema.get_collection(collection_id)
    if collection is None:
        raise HTTPException(404, f"Unknown artist collection: {collection_id}")
    return collection


def _artist_state(status: str, collection_id: str, detail: str, **extra: Any) -> dict[str, Any]:
    """A non-catalogue answer.

    Carries NO bucket keys on purpose: a UI that destructures `their_tracks` gets
    `undefined`, never `[]`. An empty list here would read as "this artist has released
    nothing", which is a claim about data we do not have.
    """
    return {"status": status, "collection_id": collection_id, "detail": detail, **extra}


#: Per-source outcome in the catalogue payload's `sources` map. Only `ok` entitles anyone
#: to speak about absence; every other value means nobody looked at that source.
ARTIST_SOURCE_OK = "ok"
ARTIST_SOURCE_FAILED = "failed"
#: Not queried because the shared call budget was spent — the one skip a later pass on a
#: fresh budget can undo.
ARTIST_SOURCE_SKIPPED_BUDGET = "skipped_budget"
#: Not queried because the per-artist track ceiling (`MAX_CATALOGUE_TRACKS`) was already
#: full. Reported even when the budget is spent too — the ceiling wins, because a fresh
#: budget would skip this source again, and a consumer reading `sources` as a budget
#: signal must not see one here.
ARTIST_SOURCE_SKIPPED_TRACK_CAP = "skipped_track_cap"
ARTIST_SOURCE_NOT_QUERIED = "not_queried"


def _skipped_state(room: int) -> str:
    """Which cap stopped a source, for a caller that already knows one of the two did.

    The ceiling wins when both apply: a later run on a full budget would skip the source
    again, so naming the budget there would promise a retry that changes nothing.
    """
    return ARTIST_SOURCE_SKIPPED_TRACK_CAP if room <= 0 else ARTIST_SOURCE_SKIPPED_BUDGET


def _artist_fetch_sources(
    artist_urn: str,
    auth_token: str,
    names: Sequence[str],
    budget: sc_api.CallBudget,
    state: dict[str, Any],
) -> sc_api.SCResultList:
    """The three catalogue sources under ONE call budget, deduplicated by `sc_id`.

    Order is the priority order, because the budget is spent in it:

    1. **own uploads** — `/users/{urn}/tracks`, the highest-confidence source, skipped
       when nobody has linked an account (search needs no URN).
    2. **search by name** — the canonical name plus every alias. This is where the
       label-, promo- and DJ-uploaded majority of a signed artist's catalogue lives, so
       it outranks reposts for the remaining budget.
    3. **reposts** — `/users/{urn}/reposts/tracks`, the artist's own re-shares.

    Every source writes its outcome into `state` (`ok` / `failed` / `skipped_budget` /
    `skipped_track_cap` / `not_queried`). A source that was not queried must never be
    spoken about as "nothing missing" — that is the whole reason the status travels with
    the payload. The two skips are separate because only the budget one can come out
    differently next run.

    Search and reposts are best-effort: own uploads are the half a linked artist cannot
    do without, so a failure in either degrades to a status rather than sinking the
    catalogue. `AuthExpiredError` is the exception — it kills the session for every
    source, so it propagates.

    The token is a parameter, never a log field: the warnings below carry the artist's
    URN, the number of names and the exception type, and nothing else.
    """
    cap = artist_catalogue.MAX_CATALOGUE_TRACKS
    merged: dict[str, dict] = {}
    truncated = False
    stop_reason = ""
    calls = 0

    def _absorb(rows: Any) -> None:
        nonlocal truncated, stop_reason, calls
        for track in rows:
            sc_id = str(track.get("sc_id") or "")
            if sc_id:
                merged.setdefault(sc_id, track)
        truncated = truncated or bool(getattr(rows, "truncated", False))
        reason = str(getattr(rows, "stop_reason", "") or "")
        # Same rule as `sc_api.search_tracks_many`: the budget outranks whatever came
        # first. First-wins let an early `max_items` from own uploads mask a later
        # `budget` from search, and only the budget one tells a caller that retrying
        # can bring more back.
        if reason and (not stop_reason or reason == artist_sync.BUDGET_STOP_REASON):
            stop_reason = reason
        calls += int(getattr(rows, "calls_used", 0) or 0)

    def _room() -> int:
        return max(0, cap - len(merged))

    if artist_urn:
        # Unguarded on purpose: a 404 here means the linked account is gone and a
        # rate-limit means the run cannot proceed — both are states the route renders,
        # not a partial catalogue.
        own = sc_api.get_user_tracks(artist_urn, auth_token, max_items=cap, budget=budget)
        _absorb(own)
        state["uploads"] = ARTIST_SOURCE_OK

    if names and _room() and not budget.exhausted:
        try:
            found = sc_api.search_tracks_many(
                list(names), auth_token, max_items_per_query=_room(), budget=budget
            )
            _absorb(found)
            state["search_queries_run"] = list(found.queries_run)
            state["search_queries_skipped"] = list(found.queries_skipped)
            state["search"] = (
                ARTIST_SOURCE_SKIPPED_BUDGET if found.queries_skipped else ARTIST_SOURCE_OK
            )
        except AuthExpiredError:
            raise
        except Exception as exc:
            logger.warning("op=artist_catalogue search_failed names=%d err=%s", len(names), exc)
            state["search"] = ARTIST_SOURCE_FAILED
    elif names:
        # Reached when the ceiling filled up or the budget ran out; `_skipped_state` says
        # which, because only one of the two means a later run could do better.
        state["search"] = _skipped_state(_room())

    if artist_urn:
        if not _room() or budget.exhausted:
            state["reposts"] = _skipped_state(_room())
        else:
            try:
                reposts = sc_api.get_user_reposts(
                    artist_urn, auth_token, max_items=_room(), budget=budget
                )
                _absorb(reposts)
                state["reposts"] = ARTIST_SOURCE_OK
            except AuthExpiredError:
                raise
            except sc_api.NotFoundError:
                # The account has no reposts endpoint content — nothing to report, and
                # the source WAS queried.
                state["reposts"] = ARTIST_SOURCE_OK
            except Exception as exc:
                logger.warning(
                    "op=artist_catalogue reposts_failed artist=%s err=%s", artist_urn, exc
                )
                state["reposts"] = ARTIST_SOURCE_FAILED

    return sc_api.SCResultList(
        list(merged.values()),
        truncated=truncated,
        stop_reason=stop_reason,
        calls_used=calls,
    )


def _artist_catalogue_view(
    collection_id: str,
    *,
    refresh: bool,
    allow_fetch: bool,
    budget: sc_api.CallBudget | None = None,
) -> dict[str, Any]:
    """Shared body of the catalogue read — also how the download job learns what a track is.

    Returns either the `status="ok"` catalogue or one of the typed states
    (`not_linked` / `not_connected` / `artist_gone`). `allow_fetch` False means
    cache-only: the download job must not open a second network session behind the
    user's back.

    An artist with **no linked account** is no longer a typed state: identification is
    by name (owner decision 2026-09-08) and search needs no URN, so the catalogue is
    built from the search source alone and the payload carries `link_missing=True`.
    Without any name to search for — which the store cannot produce — it stays
    `not_linked`.

    `budget` lets a caller that sweeps several artists — the background sync — hold ONE
    cap across the whole run instead of handing every artist a fresh one. Omitted, the
    call gets its own `ARTIST_CATALOGUE_CALL_BUDGET`, which is what every interactive
    caller wants.
    """
    _artist_collection_or_404(collection_id)

    link = artist_registry.get_provider_link(collection_id)
    resolved = bool(link and link["resolved"])
    artist_urn = str(link["remote_id"]) if link and resolved else ""
    link_state = "linked" if resolved else ("unresolved" if link else "missing")
    names = artist_registry.artist_names(collection_id)
    if not names and not artist_urn:
        return _artist_state(
            "not_linked",
            collection_id,
            "No SoundCloud account is bound to this artist and there is no name to search "
            "for. Link an account to see their catalogue.",
        )

    token: str | None = None
    if allow_fetch:
        try:
            token = _artist_sc_token()
        except AuthExpiredError:
            return _artist_state("not_connected", collection_id, _SC_SESSION_EXPIRED)
        except sc_auth.TransientRefreshError:
            # Not "signed out": the login is still stored, SoundCloud just could not be
            # reached to renew it. The panel offers Retry, not a sign-in button.
            return _artist_state("not_connected", collection_id, _SC_REFRESH_UNAVAILABLE)
    if budget is None:
        budget = sc_api.CallBudget(limit=ARTIST_CATALOGUE_CALL_BUDGET, label=collection_id)

    fetcher: artist_catalogue.Fetcher | None = None
    # "not_queried" survives a cache hit: nothing was fetched on this pass, so nothing
    # may be asserted about any of the three sources.
    fetch_state: dict[str, Any] = {
        "uploads": ARTIST_SOURCE_NOT_QUERIED,
        "search": ARTIST_SOURCE_NOT_QUERIED,
        "reposts": ARTIST_SOURCE_NOT_QUERIED,
        "search_queries_run": [],
        "search_queries_skipped": [],
    }
    if token:
        # The token is bound as a default so it lives in this call, not in a closure the
        # catalogue module could ever reach — that module must never see credentials.
        def _fetch(urn: str, _token: str = token, _names: tuple[str, ...] = names) -> Any:
            return _artist_fetch_sources(urn, _token, _names, budget, fetch_state)

        fetcher = _fetch

    # Claimed only with a fetcher in hand: a signed-out read cannot spend anything, and
    # burning the window there would leave the first real refresh serving stale cache.
    forced = bool(refresh) and fetcher is not None and _claim_forced_refresh(collection_id)

    try:
        view = artist_catalogue.catalogue(
            collection_id,
            local_tracks=db.tracks if getattr(db, "loaded", False) else None,
            artist_urn=artist_urn,
            artist_names=names,
            fetch=fetcher,
            force_refresh=forced,
            downloaded_lookup=_downloaded_local_ids,
        )
    except artist_catalogue.ArtistNotLinked:
        return _artist_state(
            "not_linked",
            collection_id,
            "No SoundCloud account is bound to this artist and there is no name to search "
            "for. Link an account to see their catalogue.",
        )
    except artist_catalogue.CatalogueUnavailable:
        # No usable cache and no way to fetch: either signed out, or a cache-only read.
        return _artist_state(
            "not_connected",
            collection_id,
            _SC_NOT_CONNECTED
            if allow_fetch
            else "No catalogue has been fetched for this artist yet. Open the artist first.",
        )
    except AuthExpiredError:
        return _artist_state("not_connected", collection_id, _SC_SESSION_EXPIRED)
    except NotFoundError:
        return _artist_state(
            "artist_gone",
            collection_id,
            "SoundCloud no longer serves this account — it may be deleted, private or renamed.",
            permalink=(link or {}).get("permalink", ""),
        )

    logger.info(
        "op=artist_catalogue_budget collection=%s calls=%d cap=%d from_cache=%s "
        "uploads=%s search=%s reposts=%s",
        collection_id,
        budget.used,
        budget.limit,
        view["from_cache"],
        fetch_state["uploads"],
        fetch_state["search"],
        fetch_state["reposts"],
    )
    return {
        "status": "ok",
        "collection_id": collection_id,
        "link": link,
        "link_state": link_state,
        # Identification is by name; the account link only adds the highest-confidence
        # signal. Say when it is absent instead of letting the UI imply a bound artist.
        "link_missing": not resolved,
        "search_names": list(names),
        "calls_used": budget.used,
        "call_budget": budget.limit,
        # Per source: "ok" | "failed" | "skipped_budget" | "skipped_track_cap" |
        # "not_queried". Only "ok" entitles the UI to say nothing is missing from what
        # that source would have supplied; every other value means it was never looked
        # at, and claiming absence would be a fabrication. The two skips are separate
        # because only the budget one says a later run could do better.
        "sources": {
            "uploads": fetch_state["uploads"],
            "search": fetch_state["search"],
            "reposts": fetch_state["reposts"],
        },
        "search_queries_run": list(fetch_state["search_queries_run"]),
        "search_queries_skipped": list(fetch_state["search_queries_skipped"]),
        **view,
    }


def _record_foreground_refresh(collection_id: str, view: dict[str, Any]) -> None:
    """Stamp `sync_state` for a manual refresh that actually fetched.

    The background pass is not the only writer of the catalogue cache — the Hub's Update
    button replaces the same payload. While this path recorded nothing, a `partial:`
    marker outlived the truncation it described and the Hub kept rendering "(partial)"
    over a catalogue that had since come back whole.

    Only what this fetch measured is written: a complete catalogue clears the marker, a
    truncation blamed on a permanent cap writes `capped:` with the cause the fetch
    reported. A budget-cut fetch writes nothing — `partial:` carries the background
    pass's consecutive-attempt counter (`artist_sync.MAX_CONSECUTIVE_PARTIALS`) and a
    foreground refresh is not one of those passes.

    A cache hit (`from_cache`) changed no truth and is left alone — which is what a
    cooldown-denied refresh normally degrades to.
    """
    if view.get("status") != "ok" or view.get("from_cache") is not False:
        return
    truncated = bool(view.get("truncated"))
    stop_reason = str(view.get("stop_reason") or "")
    if truncated and stop_reason == artist_sync.BUDGET_STOP_REASON:
        return
    marker: str | None = None
    if truncated:
        cause = artist_sync.CAUSE_BY_STOP_REASON.get(stop_reason, artist_sync.CAUSE_UNKNOWN)
        marker = artist_sync.CAPPED_PREFIX + cause
    try:
        artist_schema.record_sync(collection_id, error=marker)
    except (sqlite3.Error, OSError) as exc:
        # Bookkeeping, not the answer: the catalogue was fetched either way.
        logger.warning(
            "op=artist_catalogue_refresh_state collection=%s unwritable err=%s",
            collection_id,
            exc,
        )


@app.get("/api/artists/{collection_id}/catalogue", dependencies=[Depends(require_session)])
def artist_catalogue_route(collection_id: str, refresh: bool = False):
    """An artist's SoundCloud catalogue in role buckets, each track flagged owned/missing.

    Fetched on selection, never speculatively. Three sources under one call budget —
    own uploads, then search by canonical name + aliases, then reposts — with a
    per-source status in `sources` so a bucket nobody queried is never reported as
    empty. `refresh=true` forces a live fetch past the TTL cache, at most once per
    `ARTIST_CATALOGUE_REFRESH_COOLDOWN_S` per artist, and records what it measured in
    `sync_state` so the Hub stops showing a marker the new catalogue has outlived.

    Session-gated although it is a GET: a cold cache fetches live on the user's OAuth
    token and writes the result to the sidecar, so it spends quota like a mutation.

    Linking stays manual, but an **unlinked** artist still gets a by-name catalogue:
    `link_missing` is then true and no track can reach `high` confidence through the
    uploader account.

    The answer is a discriminated union on `status`: `ok` carries the buckets, while
    `not_linked` / `not_connected` / `artist_gone` carry a `detail` and **no bucket keys
    at all**, so a missing login can never be rendered as "this artist has released
    nothing".
    """
    try:
        view = _artist_catalogue_view(collection_id, refresh=refresh, allow_fetch=True)
    except RateLimitError as exc:
        raise HTTPException(429, safe_error_message(exc)) from None
    if refresh:
        _record_foreground_refresh(collection_id, view)
    return view


@app.post("/api/artists/{collection_id}/link", dependencies=[Depends(require_session)])
def artist_link_soundcloud(collection_id: str, r: ArtistLinkReq):
    """Bind an artist to a SoundCloud account from a profile URL or a bare permalink.

    Stored against the store's stable `collection_id`, never the artist name, so a merge
    cannot orphan the binding. `confidence` records how well the SoundCloud account name
    agrees with the local spelling — surfaced, never enforced: the bind is the user's call.
    """
    _artist_collection_or_404(collection_id)

    value = (r.url_or_permalink or "").strip()
    if not value:
        raise HTTPException(400, "url_or_permalink is required")

    token = _sc_access_token()
    if not token:
        raise HTTPException(400, _SC_NOT_CONNECTED)

    budget = sc_api.CallBudget(limit=ARTIST_CATALOGUE_CALL_BUDGET, label=collection_id)
    try:
        artist = sc_api.resolve_user(value, token, budget=budget)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    except AuthExpiredError:
        raise HTTPException(401, detail="auth_expired") from None
    except RateLimitError as exc:
        raise HTTPException(429, safe_error_message(exc)) from None

    if artist is None:
        raise HTTPException(
            404,
            f"SoundCloud did not resolve {value!r} to an account "
            "(deleted, private, or not a user profile).",
        )

    confidence = artist_registry.link_confidence(collection_id, artist["username"])
    link = artist_registry.set_provider_link(
        collection_id, artist["urn"], artist["permalink_url"], confidence
    )
    logger.info(
        "op=artist_link_resolved collection=%s urn=%s confidence=%.3f calls=%d",
        collection_id,
        artist["urn"],
        confidence,
        budget.used,
    )
    return {"status": "ok", "collection_id": collection_id, "link": link, "artist": artist}


@app.delete("/api/artists/{collection_id}/link", dependencies=[Depends(require_session)])
def artist_unlink_soundcloud(collection_id: str):
    """Unbind. Idempotent — the collection, its aliases and its favourite state survive."""
    _artist_collection_or_404(collection_id)
    removed = artist_registry.remove_provider_link(collection_id)
    return {"status": "ok", "collection_id": collection_id, "removed": removed}


@app.post(
    "/api/artists/{collection_id}/tracks/{sc_urn}/role",
    dependencies=[Depends(require_session)],
)
def artist_pin_track_role(collection_id: str, sc_urn: str, r: ArtistTrackRoleReq):
    """Pin one catalogue track's role for this artist by hand. `role: null` unpins it.

    The classifier reads a name; the user knows. A pin is stored in `track_identity`
    and **wins over the classifier on every later pass**, so the row stays where the
    user put it. The classifier's own reading is kept beside it and stays visible.

    404 when the track has no identity row yet — the artist's catalogue has to have
    been read once before a row can be pinned, and inventing one would create a
    reference to a track nobody fetched.
    """
    _artist_collection_or_404(collection_id)
    role = r.role
    if role is not None:
        role = str(role).strip()
        if role not in artist_identity.ROLES:
            raise HTTPException(
                400,
                f"unknown role {role!r} — expected one of {', '.join(sorted(artist_identity.ROLES))}",
            )
    if not artist_identity.set_override(collection_id, sc_urn, role):
        raise HTTPException(
            404,
            f"{sc_urn} is not in this artist's identity table — open the artist's catalogue "
            "first, then pin the row.",
        )
    logger.info(
        "op=artist_identity_pin collection=%s track=%s role=%s",
        collection_id,
        sc_urn,
        role or "cleared",
    )
    return {
        "status": "ok",
        "collection_id": collection_id,
        "sc_urn": sc_urn,
        "identity": artist_schema.get_track_identity(collection_id, sc_urn),
    }


@app.get("/api/artists/{collection_id}/identities")
def artist_track_identities(collection_id: str):
    """Everything this artist's `track_identity` table holds — what has been seen and pinned.

    Read-only view of the local artist→track table that fills as the user browses. It
    is not a catalogue: it carries no ownership verdict and no SoundCloud call, only the
    classifier's role/confidence per track plus any `user_override`.
    """
    _artist_collection_or_404(collection_id)
    rows = artist_schema.list_track_identities(collection_id)
    return {
        "status": "ok",
        "collection_id": collection_id,
        "total": len(rows),
        "identities": rows,
    }


def _artist_links_refresh(collection_id: str, *, use_musicbrainz: bool) -> dict[str, Any]:
    """One Find-links pass for a known collection — the refresh route and the MB confirm.

    The token is looked up only when an account is linked, since nothing else could spend
    it, and goes straight into the engine: never logged, never in the payload. An expired
    login or an unreachable renewal is not an error here — SoundCloud reports
    `not_connected` and MusicBrainz, which needs no login, still answers.
    """
    link = artist_registry.get_provider_link(collection_id)
    sc_urn = str(link["remote_id"]) if link and link["resolved"] else ""
    token = ""
    if sc_urn:
        try:
            token = _artist_sc_token() or ""
        except (AuthExpiredError, sc_auth.TransientRefreshError) as exc:
            logger.warning(
                "op=artist_links_refresh collection=%s sc_login=unavailable err=%s",
                collection_id,
                type(exc).__name__,
            )
    result = artist_links.refresh(
        collection_id,
        names=artist_registry.artist_names(collection_id),
        sc_urn=sc_urn,
        sc_permalink=link["permalink"] if link else None,
        token=token,
        use_musicbrainz=use_musicbrainz,
    )
    return {"status": "ok", **result}


@app.get("/api/artists/{collection_id}/links")
def artist_web_links(collection_id: str) -> dict[str, Any]:
    """Where to find this artist: the stored profile links, in display order. No network.

    Read-only, like `/identities` — what the last Find-links click stored plus the user's
    own additions. `last_fetch.sources` says which sources answered that click; hidden
    links are counted in `hidden_count`, never listed.
    """
    _artist_collection_or_404(collection_id)
    return {"status": "ok", **artist_links.list_links(collection_id)}


@app.post("/api/artists/{collection_id}/links/refresh", dependencies=[Depends(require_session)])
def artist_web_links_refresh(
    collection_id: str, r: ArtistLinksRefreshReq = ArtistLinksRefreshReq()
) -> dict[str, Any]:
    """Find links: ask SoundCloud and MusicBrainz once, fold the answers into the store.

    User-initiated only — the Find-links click, or right after the user linked an
    account. `sources` is the honesty contract, as in the catalogue: a source that was
    not reached says so and the links it gave before stay, so an empty strip after a
    failed source never reads as "this artist has no profiles". SoundCloud is asked only
    for a linked account, within `links.LINKS_CALL_BUDGET` calls.

    A MusicBrainz *name* match only fills `musicbrainz_candidates` and binds nothing —
    shared names are the norm in electronic music. The user confirms one through
    `POST …/links/musicbrainz`.
    """
    _artist_collection_or_404(collection_id)
    return _artist_links_refresh(collection_id, use_musicbrainz=r.musicbrainz)


@app.post("/api/artists/{collection_id}/links", dependencies=[Depends(require_session)])
def artist_web_link_add(collection_id: str, r: ArtistLinkAddReq) -> dict[str, Any]:
    """Add a profile link by hand. It outranks every fetched source; no refresh rewrites it.

    The classifier that gates fetched URLs gates this one too — http(s) only, no
    credentials, no IP hosts, stored in canonical form — so a pasted `javascript:` string
    is a 400, never a row. Re-adding a link the user hid brings it back.
    """
    _artist_collection_or_404(collection_id)
    try:
        link = artist_links.add_manual_link(collection_id, r.url)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    return {"status": "ok", "collection_id": collection_id, "link": link}


@app.post("/api/artists/{collection_id}/links/remove", dependencies=[Depends(require_session)])
def artist_web_link_remove(collection_id: str, r: ArtistLinkRemoveReq) -> dict[str, Any]:
    """Take one link off this artist: a manual link is deleted, a fetched one hidden.

    Hidden rather than deleted because the next Find-links click would fetch it straight
    back — the hide lives in the row and outlasts every refresh until `/links/restore`.
    """
    _artist_collection_or_404(collection_id)
    outcome = artist_links.remove_link(collection_id, r.url_key)
    if outcome is None:
        raise HTTPException(404, "This artist has no link with that url_key.")
    return {"status": "ok", "collection_id": collection_id, "outcome": outcome}


@app.post("/api/artists/{collection_id}/links/restore", dependencies=[Depends(require_session)])
def artist_web_links_restore(collection_id: str) -> dict[str, Any]:
    """Un-hide every link the user took off this artist. Idempotent — 0 when none were."""
    _artist_collection_or_404(collection_id)
    restored = artist_links.restore_hidden(collection_id)
    return {"status": "ok", "collection_id": collection_id, "restored": restored}


@app.post("/api/artists/{collection_id}/links/musicbrainz", dependencies=[Depends(require_session)])
def artist_musicbrainz_confirm(collection_id: str, r: ArtistMusicBrainzReq) -> dict[str, Any]:
    """Bind the MusicBrainz artist the user picked, then read its links in the same click.

    The only way a name match becomes a binding: refresh offers candidates, the user
    names one here. A confirmed pick is never second-guessed by a later refresh —
    `DELETE` is how it goes. Answers with the refresh payload, so the strip redraws
    without a second round-trip.
    """
    _artist_collection_or_404(collection_id)
    try:
        artist_links.confirm_musicbrainz(collection_id, r.mbid)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    return _artist_links_refresh(collection_id, use_musicbrainz=True)


@app.delete(
    "/api/artists/{collection_id}/links/musicbrainz", dependencies=[Depends(require_session)]
)
def artist_musicbrainz_drop(collection_id: str) -> dict[str, Any]:
    """Unbind MusicBrainz ("that is not this artist"). Its links leave with it, now.

    Idempotent; hidden links stay hidden. While a linked SoundCloud URL is one MusicBrainz
    itself ties to exactly one artist, the next refresh re-anchors from it — unbinding is
    for a wrong pick, not for muting a correct anchor.
    """
    _artist_collection_or_404(collection_id)
    removed = artist_links.drop_musicbrainz(collection_id)
    return {
        "status": "ok",
        "collection_id": collection_id,
        "removed": removed,
        **artist_links.list_links(collection_id),
    }


#: Call cap for one "which account is theirs?" search. `search_users` spends a single
#: call; the cap is the per-run ToU guardrail every SoundCloud fetch here carries.
ARTIST_SC_CANDIDATES_CALL_BUDGET = 2


@app.get(
    "/api/artists/{collection_id}/soundcloud/candidates",
    dependencies=[Depends(require_session)],
)
def artist_soundcloud_candidates(collection_id: str) -> dict[str, Any]:
    """Which SoundCloud account is theirs? One account search on the canonical name, ranked.

    Suggestions only: display names are not unique, so the bind stays the user's click on
    `POST …/link` and nothing here writes. `match` is `exact` / `close` / `weak`, more
    followers first within a tier.

    Session-gated although it is a GET: the search runs live on the user's OAuth token.
    """
    _artist_collection_or_404(collection_id)
    names = artist_registry.artist_names(collection_id)
    if not names or not names[0].strip():
        raise HTTPException(400, "This artist has no name to search SoundCloud for.")
    token = _sc_access_token()
    if not token:
        raise HTTPException(400, _SC_NOT_CONNECTED)
    budget = sc_api.CallBudget(limit=ARTIST_SC_CANDIDATES_CALL_BUDGET, label=collection_id)
    try:
        users = sc_api.search_users(names[0], token, budget=budget)
    except AuthExpiredError:
        raise HTTPException(401, detail="auth_expired") from None
    except RateLimitError as exc:
        raise HTTPException(429, safe_error_message(exc)) from None
    candidates = artist_links.rank_soundcloud_accounts(users, names)
    logger.info(
        "op=artist_sc_candidates collection=%s found=%d shown=%d calls=%d",
        collection_id,
        len(users),
        len(candidates),
        budget.used,
    )
    return {
        "status": "ok",
        "collection_id": collection_id,
        "query": names[0],
        "candidates": candidates,
    }


@app.get("/api/artists/{collection_id}/local-tracks")
def artist_local_tracks(collection_id: str, light: bool = True) -> dict[str, Any]:
    """The artist page's local half: every library track credited to them, with its role.

    Light rows by default (``_light_track``); ``light=false`` keeps the grids.

    More than the Artist field — the Remixer field and title credits (`(X Remix)`,
    `feat. X`, `X - Title`) count too, and the user's own assign / exclude rows win over
    both. Read-only, no network, no session gate, like `/identities`.

    Deliberately no `_artist_collection_or_404`: the hub and browse hand out ids for
    library spellings nothing has stored yet, and their pages must still list tracks. 404
    only when neither the store nor the loaded library knows the id. Without a library a
    stored artist answers `library_loaded: false` — "not loaded", never "has no tracks".
    """
    payload = artist_attribution.local_tracks(db if db.loaded else None, collection_id)
    if payload is None:
        raise HTTPException(404, f"Unknown artist collection: {collection_id}")
    if light:
        payload["tracks"] = [_light_track(t) for t in payload["tracks"]]
    return {"status": "ok", **payload}


@app.get("/api/artists/{collection_id}/local-tracks/candidates")
def artist_local_track_candidates(
    collection_id: str,
    q: str = "",
    limit: int = artist_attribution.DEFAULT_CANDIDATE_LIMIT,
) -> dict[str, Any]:
    """Library search behind "Add tracks": title / artist / remixer substring, capped.

    Every hit carries this artist's current `artist_role` (null when not theirs) and
    `excluded`, so the picker shows what is already attributed before the user adds it
    twice. A blank query returns nothing — a search box, not a library browser. 404, like
    the page itself, when neither the store nor the loaded library knows the id. Read-only.
    Registered ahead of every `…/local-tracks/{track_id}` route: Starlette serves the first
    match, so a later `GET …/{track_id}` cannot swallow this literal path.
    """
    payload = artist_attribution.search_candidates(
        db if db.loaded else None, collection_id, q, limit
    )
    if payload is None:
        raise HTTPException(404, f"Unknown artist collection: {collection_id}")
    return {"status": "ok", **payload}


@app.post(
    "/api/artists/{collection_id}/local-tracks/{track_id}",
    dependencies=[Depends(require_session)],
)
def artist_local_track_assign(
    collection_id: str, track_id: str, r: ArtistTrackAssignReq, light: bool = True
) -> dict[str, Any]:
    """Correct the automatic attribution for one library track: assign, exclude or clear.

    The answer's ``track`` row is light (``_light_track``) unless ``light=false``: with the
    beat grids loaded a full row is ~30 kB, and the UI reads only its ``artist_role``.

    The automatic layers read names, and a DJ library is full of names that lie; the user
    knows. `exclude` beats every automatic match, `assign` adds any track under the role
    picked (default `primary`), `clear` hands the track back. The row snapshots title and
    artist, so a track that leaves the library — or whose id a reload hands to another
    recording — is listed as `assigned_missing`, never silently re-pointed.

    An artist the hub only knows as a library spelling has no row to hang this off:
    `name` stores it on the first write, and only a name that derives exactly this id is
    taken. Writes the artists.db sidecar alone, under its own lock — never `master.db`,
    so no `db_lock`.
    """
    try:
        result = artist_attribution.set_assignment(
            db if db.loaded else None,
            collection_id,
            track_id,
            action=r.action,
            role=r.role,
            name=r.name,
        )
    except artist_attribution.UnknownCollection:
        raise HTTPException(
            404, f"Unknown artist collection: {collection_id} — send its name so it can be stored."
        ) from None
    except artist_attribution.TrackNotInLibrary:
        raise HTTPException(404, "That track is not in the loaded library.") from None
    except artist_attribution.LibraryNotLoaded as exc:
        raise HTTPException(409, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    if light and result.get("track") is not None:
        result["track"] = _light_track(result["track"])
    return {"status": "ok", **result}


def _sc_numeric_track_id(sc_id: str) -> str | None:
    """`soundcloud:tracks:123` -> `123`. The downloader speaks numeric ids."""
    tail = str(sc_id or "").strip().rsplit(":", 1)[-1]
    return tail if tail.isdigit() else None


def _downloaded_local_ids(sc_ids: Sequence[str]) -> dict[str, str]:
    """`soundcloud:tracks:N` -> the library id this app's downloader imported it as.

    The catalogue's "downloaded" match (artist hub T-30): one bulk registry read, so a
    track fetched from "missing" counts as owned by identity, whatever the recognizer
    renamed on the way in.
    """
    numeric = {sc_id: n for sc_id in sc_ids if (n := _sc_numeric_track_id(sc_id))}
    found = download_registry.local_track_ids(numeric.values())
    return {sc_id: found[n] for sc_id, n in numeric.items() if n in found}


def _artist_download_selection(
    view: Mapping[str, Any],
    sc_ids: list[str],
    auto_queue: bool,
) -> list[dict[str, Any]]:
    """Which catalogue tracks this run may download.

    Two mutually exclusive paths, because they carry different consent:

    * **auto-queue** — the server picks, so it may only ever pick tracks the identity
      layer marked `auto_queue_allowed` (role ∈ {primary, remixer} ∧ confidence ∈
      {high, medium}) AND the diff proved missing. A remix by someone else, a `featured`
      credit or anything in the review bucket is never queued on the user's behalf
      (threat T11).
    * **explicit ids** — the user pointed at rows, so any bucket is fair game, including
      a review-bucket track. Unknown ids are refused rather than skipped, so the count
      the UI showed is the count that runs.
    """
    by_id: dict[str, dict[str, Any]] = {}
    for bucket in artist_catalogue.BUCKET_KEYS:
        for track in view.get(bucket) or []:
            by_id[str(track.get("sc_id"))] = track

    if auto_queue:
        if sc_ids:
            raise HTTPException(
                400,
                "auto_queue picks the tracks itself — send either sc_ids or auto_queue, not both.",
            )
        return [track for track in by_id.values() if track.get("auto_queue_allowed")]

    wanted: list[str] = []
    for raw in sc_ids:
        sc_id = str(raw or "").strip()
        if sc_id and sc_id not in wanted:
            wanted.append(sc_id)
    if not wanted:
        raise HTTPException(400, "sc_ids must hold at least one track id, or set auto_queue")

    unknown = [sc_id for sc_id in wanted if sc_id not in by_id]
    if unknown:
        raise HTTPException(
            400,
            f"{len(unknown)} track id(s) are not in this artist's fetched catalogue: "
            + ", ".join(unknown[:5]),
        )
    return [by_id[sc_id] for sc_id in wanted]


def _artist_download_job_record(total: int, collection_id: str) -> dict[str, Any]:
    return {
        "kind": ARTIST_JOB_DOWNLOAD,
        "collection_id": collection_id,
        "status": "running",
        "total": total,
        "done": 0,
        "percent": 0.0,
        "eta_seconds": 0.0,
        "cancel_requested": False,
        "current_track": None,
        "succeeded": 0,
        "skipped": 0,
        "failed": 0,
        "errors": [],
        "call_cap": ARTIST_DOWNLOAD_MAX_TRACKS,
        "result": None,
        "error": None,
    }


async def _run_artist_download(
    job_id: str,
    tracks: list[dict[str, Any]],
    artist_name: str,
) -> None:
    """Download the selected tracks one at a time through the existing SC downloader.

    Per track it calls `sc_downloader.download_track` — the same entry point the
    single-track path uses, so the host allowlist, the size cap, the snipped / 401 / 403
    gates and the dedupe registry all still apply and none of it is reimplemented here.

    Sequential on purpose: parallel fan-out across an artist's catalogue is exactly the
    bulk-scraper shape the ToU guardrails rule out.
    """
    job = _artist_jobs[job_id]
    loop = asyncio.get_running_loop()
    started = time.monotonic()
    try:
        for index, track in enumerate(tracks):
            if job["cancel_requested"]:
                logger.info("[ARTIST] download %s cancelled at %d/%d", job_id, index, len(tracks))
                job["status"] = "cancelled"
                break

            sc_id = str(track.get("sc_id") or "")
            title = str(track.get("title") or "")
            job["current_track"] = {"sc_id": sc_id, "title": title}

            numeric_id = _sc_numeric_track_id(sc_id)
            if numeric_id is None or not artist_catalogue.is_playable(track):
                job["skipped"] += 1
                job["errors"].append(
                    {
                        "sc_id": sc_id,
                        "title": title,
                        "error": "not downloadable: no numeric id, or SoundCloud grants this "
                        "account only a preview",
                    }
                )
            else:
                finished = threading.Event()
                outcome: dict[str, Any] = {"success": False}

                # Bound as defaults: the callback fires on the downloader's own thread,
                # and closing over the loop variables would let a late callback from a
                # previous track write into this one's result.
                def _on_complete(
                    _task_id: str,
                    success: bool,
                    path: Any,
                    _outcome: dict[str, Any] = outcome,
                    _done: threading.Event = finished,
                ) -> None:
                    _outcome["success"] = bool(success)
                    # The registry gate answers success with no file: nothing was fetched.
                    _outcome["already"] = bool(success) and path is None
                    _done.set()

                sc_downloader.download_track(
                    sc_track_id=numeric_id,
                    sc_permalink_url=str(track.get("permalink_url") or ""),
                    title=title,
                    artist=str(track.get("uploader_name") or artist_name),
                    duration_ms=int(track.get("duration_ms") or 0),
                    downloadable=bool(track.get("downloadable")),
                    get_token=sc_auth.token_for_job,
                    on_complete=_on_complete,
                )
                signalled = await loop.run_in_executor(
                    None, finished.wait, ARTIST_DOWNLOAD_TRACK_TIMEOUT_S
                )
                if not signalled:
                    job["failed"] += 1
                    job["errors"].append({"sc_id": sc_id, "title": title, "error": "timed out"})
                elif outcome.get("already"):
                    job["skipped"] += 1
                    job["errors"].append(
                        {"sc_id": sc_id, "title": title, "error": "already downloaded"}
                    )
                elif outcome["success"]:
                    job["succeeded"] += 1
                else:
                    job["failed"] += 1
                    job["errors"].append(
                        {"sc_id": sc_id, "title": title, "error": "download failed"}
                    )

            job["done"] = index + 1
            job["percent"] = round(100.0 * job["done"] / max(1, job["total"]), 1)
            elapsed = time.monotonic() - started
            remaining = job["total"] - job["done"]
            job["eta_seconds"] = round(elapsed / job["done"] * remaining, 1) if job["done"] else 0.0

        if job["status"] == "running":
            job["status"] = "done"
        job["current_track"] = None
        job["result"] = {
            "succeeded": job["succeeded"],
            "skipped": job["skipped"],
            "failed": job["failed"],
        }
        logger.info(
            "op=artist_download_done job=%s total=%d ok=%d skipped=%d failed=%d cap=%d",
            job_id,
            job["total"],
            job["succeeded"],
            job["skipped"],
            job["failed"],
            ARTIST_DOWNLOAD_MAX_TRACKS,
        )
    except Exception as exc:
        logger.error("[ARTIST] download job %s crashed: %s", job_id, exc, exc_info=True)
        job["status"] = "error"
        job["error"] = safe_error_message(exc)
    finally:
        # Lock acquired in the start handler; the worker owns its release.
        if _artist_download_lock.locked():
            _artist_download_lock.release()


@app.post("/api/artists/{collection_id}/download-missing", dependencies=[Depends(require_session)])
async def artist_download_missing(
    collection_id: str,
    r: ArtistDownloadMissingReq,
    background_tasks: BackgroundTasks,
):
    """Queue an artist's missing tracks through the existing SoundCloud downloader.

    Reads the catalogue **from the sidecar cache only** — the run makes no metadata calls
    of its own, so opening the artist page stays the one place a fetch happens. Returns a
    job id; poll `/api/artists/download/status?job_id=`. One batch at a time (409).

    `auto_queue` picks only tracks the identity layer marked `auto_queue_allowed` — role
    `primary` or `remixer` at `high`/`medium` confidence — that the diff proved missing.
    Anything in a review bucket (`remixed_by_others`, `featured`, `uncertain`) or in the
    excluded mixes has to be named in `sc_ids`.

    The job record carries `cancel_requested` for shape parity with the phrase batch and
    the worker honours it, but **no route sets it yet** — there is deliberately no cancel
    button in the UI contract until one is wired here.
    """
    view = _artist_catalogue_view(collection_id, refresh=False, allow_fetch=False)
    if view["status"] != "ok":
        # Typed state, not an empty success — the UI renders the reason, not a blank list.
        raise HTTPException(409, view["detail"])

    token = await asyncio.to_thread(_sc_access_token)
    if not token:
        raise HTTPException(400, _SC_NOT_CONNECTED)

    selected = _artist_download_selection(view, r.sc_ids, r.auto_queue)
    if not selected:
        raise HTTPException(400, "Nothing to download — every selected track is already owned")
    if len(selected) > ARTIST_DOWNLOAD_MAX_TRACKS:
        logger.warning(
            "op=artist_download_cap collection=%s requested=%d cap=%d result=refused",
            collection_id,
            len(selected),
            ARTIST_DOWNLOAD_MAX_TRACKS,
        )
        raise HTTPException(
            400,
            f"{len(selected)} tracks exceeds the per-run cap of "
            f"{ARTIST_DOWNLOAD_MAX_TRACKS}. Download in smaller batches.",
        )

    if _artist_download_lock.locked():
        raise HTTPException(409, "An artist download is already running")
    await _artist_download_lock.acquire()

    collection = artist_schema.get_collection(collection_id) or {}
    artist_name = str(collection.get("canonical_name") or "")

    job_id = str(uuid.uuid4())
    _artist_jobs[job_id] = _artist_download_job_record(len(selected), collection_id)
    logger.info(
        "op=artist_download_start job=%s collection=%s queued=%d cap=%d auto_queue=%s",
        job_id,
        collection_id,
        len(selected),
        ARTIST_DOWNLOAD_MAX_TRACKS,
        r.auto_queue,
    )
    background_tasks.add_task(_run_artist_download, job_id, selected, artist_name)
    return {
        "status": "ok",
        "data": {
            "job_id": job_id,
            "total": len(selected),
            "collection_id": collection_id,
            "call_cap": ARTIST_DOWNLOAD_MAX_TRACKS,
        },
    }


@app.get("/api/artists/download/status")
def artist_download_status(job_id: str):
    """Poll one batch download. Same envelope as `/api/phrase/batch/status`."""
    job = _artist_jobs.get(job_id)
    if job is None or job.get("kind") != ARTIST_JOB_DOWNLOAD:
        raise HTTPException(404, f"Job not found: {job_id}")
    return {"status": "ok", "data": job}


# --- ARTIST HUB: discovery + background sync (T-16 / T-17) ---------------------------
#
# ToU guardrails, same set as the catalogue read: discovery is user-initiated, seeded
# ONLY from favourited artists, does AT MOST ONE `/related` hop per seed (never a hop on
# a result), spends a hard per-run `CallBudget` that is logged, and caches nothing beyond
# the sidecar's TTL. The background pass refreshes catalogues and queues NOTHING — a
# download stays a button the user presses.

#: How long after boot the idle poll first looks. The library load owns the first
#: minutes of the process; the idle probe would say so anyway, this just saves the wake.
ARTIST_SYNC_STARTUP_DELAY_S = 180.0

#: Gap between idle polls. A pass is cheap when the app is busy (one probe sweep) and
#: capped hard when it is not, so this is about freshness, not throughput.
ARTIST_SYNC_POLL_INTERVAL_S = 15 * 60.0

# Single-flight for the background pass. Deliberately NOT one of the names
# `artist_store.sync._probe_job_locks` watches — a run must not read itself as load.
_artist_sync_run_lock = asyncio.Lock()

_artist_sync_task: asyncio.Task | None = None


class ArtistSyncRunReq(BaseModel):
    """`force` runs the pass with the opt-in setting off. It does NOT bypass idle."""

    force: bool = False


def _artist_idle_report() -> dict[str, Any]:
    """`artist_sync.idle_report()` minus the load paths this module now observes.

    `UNOBSERVABLE_LOAD` is a constant in the sync module, so once `analyze_batch` has a
    registered probe the entry would be a stale claim in the other direction. Anything
    still listed genuinely has no probe.
    """
    report = artist_sync.idle_report()
    covered = set(report.get("probes") or {})
    report["unobservable"] = [
        entry
        for entry in report.get("unobservable") or []
        if str(entry).split(":", 1)[0].strip() not in covered
    ]
    return report


def _artist_sync_states() -> list[dict[str, Any]]:
    """Per-favourite mode + when it was last refreshed. `None` = never, not "now"."""
    rows: list[dict[str, Any]] = []
    for fav in artist_schema.list_favourites():
        cid = str(fav["id"])
        state = artist_schema.get_sync_state(cid) or {}
        rows.append(
            {
                "collection_id": cid,
                "name": fav.get("canonical_name") or "",
                "mode": artist_schema.get_sync_mode(cid),
                "last_sync_at": state.get("last_sync_at") or None,
                "last_error": state.get("last_error") or None,
            }
        )
    return rows


@app.get("/api/artists/discover", dependencies=[Depends(require_session)])
def artist_discover_route(limit: int = artist_discovery.DEFAULT_SUGGESTION_LIMIT):
    """Artists the user does not own yet, seeded from their favourites.

    Never a bare list: the payload carries a state per source (`related` /
    `co_occurrence`), so a source that failed, hit the budget or was never queried says
    exactly that. An empty `suggestions` with `sources.related != "ok"` means "we could
    not look", and the UI must not render it as "nothing found".

    Signed out is not an error — tier 1 reports `not_queried` and the zero-call
    co-occurrence tier still answers. `soundcloud.connected` says which of the two
    happened.

    Session-gated although it is a GET: the related tier has no cache and runs a live
    `/related` hop per seed on the user's OAuth token.
    """
    capped = max(1, min(int(limit), artist_discovery.DEFAULT_SUGGESTION_LIMIT * 4))

    token = ""
    connected = False
    token_detail = ""
    try:
        token = _artist_sc_token() or ""
        connected = bool(token)
        if not connected:
            token_detail = _SC_NOT_CONNECTED
    except AuthExpiredError:
        token_detail = _SC_SESSION_EXPIRED
    except sc_auth.TransientRefreshError:
        token_detail = _SC_REFRESH_UNAVAILABLE

    try:
        payload = artist_discovery.discover(token=token, limit=capped)
    except RateLimitError as exc:
        raise HTTPException(429, safe_error_message(exc)) from None

    return {
        "status": "ok",
        "soundcloud": {"connected": connected, "detail": token_detail},
        **payload,
    }


@app.get("/api/artists/sync/status")
def artist_sync_status():
    """Is a background pass allowed to run right now, and what did the last one do.

    Read-only, no session gate — the panel polls it to explain itself. `enabled` is the
    opt-in setting, `idle`/`reason` is why a pass would run or wait, `last_run` is the
    stored record of the previous pass (`None` when none has ever finished) and
    `running` is true only while a pass is actually in flight.
    """
    return {
        "status": "ok",
        "enabled": artist_sync.background_sync_enabled(),
        "running": _artist_sync_run_lock.locked(),
        **_artist_idle_report(),
        "last_run": artist_sync.last_run(),
        "artists": _artist_sync_states(),
        "poll_interval_s": ARTIST_SYNC_POLL_INTERVAL_S,
    }


@app.post("/api/artists/sync/run", dependencies=[Depends(require_session)])
async def artist_sync_run(r: ArtistSyncRunReq = ArtistSyncRunReq()):
    """Run one background pass now. 409 while one is already in flight.

    `run_sync` is blocking (SQLite + HTTP), so it goes to a thread. It refuses on its
    own when the app is not idle and reports that as `reason_stopped` — a refusal is a
    200 with the reason in it, not an error, because "not now, a download is running" is
    an answer.
    """
    if _artist_sync_run_lock.locked():
        raise HTTPException(409, "An artist background sync is already running")
    await _artist_sync_run_lock.acquire()
    try:
        run = await asyncio.to_thread(artist_sync.run_sync, force=bool(r.force))
    finally:
        _artist_sync_run_lock.release()
    return {"status": "ok", "data": run.as_dict()}


async def _artist_sync_scheduler() -> None:
    """Poll for idle and run a pass when the user opted in. Never runs on its own terms.

    Gated on `artist_sync.SETTING_KEY` (default off) and re-read every wake, so toggling
    the setting takes effect without a restart. The first sleep is what keeps this out of
    startup; the library probe is what keeps it out of a library load.
    """
    await asyncio.sleep(ARTIST_SYNC_STARTUP_DELAY_S)
    while True:
        try:
            if artist_sync.background_sync_enabled() and not _artist_sync_run_lock.locked():
                await _artist_sync_run_lock.acquire()
                try:
                    run = await asyncio.to_thread(artist_sync.run_sync)
                finally:
                    _artist_sync_run_lock.release()
                if (
                    run.artists_synced
                    or run.artists_partial
                    or run.reason_stopped != artist_sync.STOP_COMPLETED
                ):
                    logger.info(
                        "op=artist_sync_scheduler synced=%d partial=%d skipped=%d stop=%s",
                        run.artists_synced,
                        run.artists_partial,
                        run.artists_skipped,
                        run.reason_stopped,
                    )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("op=artist_sync_scheduler err=%s: %s", type(exc).__name__, exc)
        await asyncio.sleep(ARTIST_SYNC_POLL_INTERVAL_S)


@app.get("/api/label/{aid}/tracks")
def get_label_tracks(aid: str, light: bool = True) -> Response:
    """``light=false`` adds beatGrid, Cues, positionMarks and phrases."""
    return _track_list_response(db.get_tracks_by_label(aid) or [], light)


@app.get("/api/album/{aid}/tracks")
def get_album_tracks(aid: str, light: bool = True) -> Response:
    """``light=false`` adds beatGrid, Cues, positionMarks and phrases."""
    return _track_list_response(db.get_tracks_by_album(aid) or [], light)


@app.get("/api/track/{tid}")
def get_track(tid: str):
    track = db.get_track_details(tid)
    if not track:
        raise HTTPException(404, "Track not found")
    # Synthesis ArtistName
    res = dict(track)
    res["ArtistName"] = res.get("Artist") or "Unknown Artist"
    return res


@app.get("/api/track/{tid}/cues")
def get_cues(tid: str):
    return db.get_track_cues(tid)


@app.get("/api/track/{tid}/beatgrid")
def get_beatgrid(tid: str):
    return db.get_track_beatgrid(tid)


@app.post("/api/track/{tid}/analyze", dependencies=[Depends(require_session)])
async def analyze_track(tid: str, req: AnalyzeTrackReq = AnalyzeTrackReq()):
    """Analyzes a track to detect BPM and beat grid if missing from XML"""
    track = db.get_track_details(tid)
    if not track:
        raise HTTPException(404, "Track not found")

    path = track.get("path")
    if not path or not os.path.exists(path):
        raise HTTPException(404, "Audio file not found")

    depth = SettingsManager.analysis_depth(req.depth)
    try:
        # Perform analysis in a separate process pool to avoid blocking the event loop
        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(
            AudioAnalyzer.get_executor(), BeatAnalyzer.analyze, path, depth
        )

        # PERSIST TO DATABASE IN-MEMORY
        track["BPM"] = result["bpm"]
        track["beatGrid"] = result["beats"]
        track["TotalTime"] = result["totalTime"]
        track["dropTime"] = result["dropTime"]

        # Add a "DROP" position mark if not already present
        if db.mode == "xml":
            place_drop_mark(track, result["dropTime"])
        else:
            marks = track.get("positionMarks", [])
            if not any(m.get("name") == "DROP" for m in marks):
                marks.append(
                    {
                        "name": "DROP",
                        "type": 0,
                        "start": result["dropTime"],
                        "num": -1,
                        "red": 255,
                        "green": 0,
                        "blue": 0,
                    }
                )
                track["positionMarks"] = marks

        await asyncio.to_thread(db.save)
        return result
    except Exception as e:
        logger.error(f"Analysis error: {e}")
        raise HTTPException(500, safe_error_message(e))


@app.api_route("/api/audio/stream", methods=["GET", "HEAD"])
async def stream_audio_file(path: str, request: Request):
    """Same response as ``/api/stream``, under the URL DawEngine uses.

    Was a ``FileResponse``, which on Starlette 0.35 ignores Range (200 + whole body).
    """
    return await _audio_stream_response(path, request)


# ── Pioneer "My Tag" (live mode only: the Rekordbox XML has no field for it) ──
def _require_live_db(refusal: str = "This only works in Rekordbox live mode."):
    """The live library. 409 with ``refusal`` in XML mode, which has neither MyTags nor rbox rows."""
    if not hasattr(db.active_db, "list_mytags"):
        raise HTTPException(409, refusal)
    return db.active_db


_MYTAG_LIVE_ONLY = "MyTags can only be saved in Rekordbox live mode."


class MyTagCreateReq(BaseModel):
    name: str


class TrackMyTagsReq(BaseModel):
    tag_ids: list[str] = []


@app.get("/api/mytags")
def list_mytags() -> list[dict[str, Any]]:
    """MyTags as [{id, name, group}], groups themselves left out. [] in XML mode."""
    source = db.active_db
    return source.list_mytags() if hasattr(source, "list_mytags") else []


@app.post("/api/mytags", dependencies=[Depends(require_session)])
def create_mytag(r: MyTagCreateReq):
    name = (r.name or "").strip()
    if not name:
        raise HTTPException(400, "Tag name is required.")
    _reject_while_rekordbox_runs("editing MyTags")
    try:
        new_id = _require_live_db(_MYTAG_LIVE_ONLY).create_mytag(name)
        return {"status": "success", "id": new_id, "name": name}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(500, f"Could not create MyTag: {exc}")


@app.delete("/api/mytags/{tag_id}", dependencies=[Depends(require_session)])
def delete_mytag(tag_id: str):
    _reject_while_rekordbox_runs("editing MyTags")
    try:
        _require_live_db(_MYTAG_LIVE_ONLY).delete_mytag(tag_id)
        return {"status": "success"}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(500, f"Could not delete MyTag: {exc}")


@app.get("/api/track/{tid}/mytags")
def get_track_mytags(tid: str) -> list[dict[str, Any]]:
    """MyTags of one track as [{id, name}]. [] in XML mode."""
    source = db.active_db
    return source.get_track_mytags(tid) if hasattr(source, "get_track_mytags") else []


@app.post("/api/track/{tid}/mytags", dependencies=[Depends(require_session)])
def set_track_mytags(tid: str, r: TrackMyTagsReq):
    _reject_while_rekordbox_runs("editing MyTags")
    try:
        result = _require_live_db(_MYTAG_LIVE_ONLY).set_track_mytags(tid, r.tag_ids)
        return {"status": "success", **result}
    except HTTPException:
        raise
    except ValueError as exc:  # a MyTag group instead of a tag
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(500, f"Could not update MyTags: {exc}")


def _require_library_track(track_id: str) -> None:
    """404 for a track the open library does not have (hidden streaming tracks count)."""
    if db.get_track_details(track_id) is None:
        raise HTTPException(404, "Track not found")


@app.post("/api/track/cues/save", dependencies=[Depends(require_session)])
def save_cues(r: CueReq) -> dict[str, str]:
    """Store the editor's cues of a library track in the app's own override file."""
    _require_library_track(r.track_id)
    if not db.save_track_cues(r.track_id, r.cues):
        raise HTTPException(500, "Could not save the cues.")
    return {"status": "success"}


@app.post("/api/track/grid/save", dependencies=[Depends(require_session)])
def save_grid(r: GridReq) -> dict[str, str]:
    """Store the editor's beat grid of a library track in the app's own override file."""
    _require_library_track(r.track_id)
    if not db.save_track_beatgrid(r.track_id, r.beat_grid):
        raise HTTPException(500, "Could not save the beat grid.")
    return {"status": "success"}


def _tag_file_paths(track_ids: list[str]) -> list[str]:
    """Audio files of ``track_ids`` the tag write-back may touch (no streaming URIs)."""
    paths = []
    for tid in track_ids:
        src = (db.get_track_details(tid) or {}).get("path")
        if src and not str(src).startswith(_STREAMING_PREFIXES):
            paths.append(str(src))
    return paths


# A Rekordbox XML stores one star as 51 (five as 255); file tags take 0-5 stars.
_XML_RATING_STEP = 51


def _file_tag_values(updates: dict[str, Any]) -> dict[str, Any]:
    """``updates`` on the scale of the tag writer: an XML rating above 5 in stars.

    The writer clamps at five stars, so a raw 51 (one star) became five in the file.
    """
    rating = updates.get("Rating")
    if db.mode != "xml" or not isinstance(rating, int) or rating <= 5:
        return updates
    return {**updates, "Rating": round(rating / _XML_RATING_STEP)}


def _file_tag_writeback(track_ids: list[str], updates: dict[str, Any]) -> dict[str, str]:
    """Mirror ``updates`` into each track's audio file tags, after the library write.

    Best effort: a failure here never undoes the library write. Per track "written",
    "failed" (the tag writer refused), "skipped" (nothing written: no field the file
    stores, e.g. ColorID alone; no local file; settings.write_tags_to_files=False,
    default true) or "error". Pictures stay as they are: the edits carry no artwork,
    and re-embedding the library's thumbnail replaced the file's own cover and
    dropped a back cover.
    """
    status = dict.fromkeys(track_ids, "skipped")
    if not audio_tags.tag_fields(updates):
        return status
    try:
        enabled = SettingsManager.load().get("write_tags_to_files", True)
    except Exception as exc:
        logger.warning(f"Tag write-back skipped, settings unreadable: {exc}")
        return dict.fromkeys(track_ids, "error")
    if not enabled:
        return status
    values = _file_tag_values(updates)
    for tid in status:
        try:
            src = (db.get_track_details(tid) or {}).get("path")
            if src and not str(src).startswith(_STREAMING_PREFIXES):
                ok = audio_tags.write_tags(src, values)
                status[tid] = "written" if ok else "failed"
        except Exception as exc:
            logger.warning(f"Tag write-back skipped for {tid}: {exc}")
            status[tid] = "error"
    return status


def _update_tracks_then_tags(
    track_ids: list[str], updates: dict[str, Any]
) -> dict[str, str] | None:
    """Library write, then the file write-back. None when the library answers False.

    Each file's tag-write lock is taken before the master.db lock is released, so two
    edits of one track write its file in the order they wrote the library; the older
    value never lands last. Raises what ``update_tracks_metadata`` raises.
    """
    paths = _tag_file_paths(track_ids) if audio_tags.tag_fields(updates) else []
    file_locks = audio_tags.FileWriteLocks(paths)
    with ExitStack() as held:
        with db_lock():
            if not db.update_tracks_metadata(track_ids, updates):
                return None
            held.enter_context(file_locks)
        return _file_tag_writeback(track_ids, updates)


@app.post("/api/track/{tid}", dependencies=[Depends(require_session)])
def update_track(tid: str, r: TrackUpdateReq):
    """Edit one track. 404 for an unknown id, 400 for a value the backend refuses.

    ``file_tags`` reports the best-effort write-back into the audio file.
    """
    _reject_while_rekordbox_runs("editing tracks")
    updates = {k: v for k, v in r.model_dump().items() if v is not None}
    if not updates:
        return {"status": "no_change"}
    try:
        file_tags = _update_tracks_then_tags([tid], updates)
    except TrackFieldError as e:
        raise HTTPException(400, str(e)) from e
    except UnknownTrackIds as e:
        raise HTTPException(404, str(e)) from e
    except Exception as e:
        logger.error(f"Update failed for {tid}: {e}")
        raise HTTPException(500, f"Update failed: {e!s}")
    if file_tags is None:
        raise HTTPException(500, "Update returned False (unknown error)")
    return {"status": "success", "file_tags": file_tags[tid]}


@app.patch("/api/tracks/batch", dependencies=[Depends(require_session)])
def batch_up(r: BatchReq):
    """Write the same fields to many tracks, all or nothing.

    400 names a field or value the backend refuses, 404 every unknown track id; both
    before the first write. A write that fails partway is a 500 once the tracks
    already written are restored (live mode). ``file_tags`` maps each track id to its
    best-effort write-back into the audio file, as the single-track edit reports it.
    """
    _reject_while_rekordbox_runs("editing tracks")
    track_ids = list(dict.fromkeys(r.track_ids))
    try:
        updates = normalise_track_updates(r.updates, db.mode)
        file_tags = _update_tracks_then_tags(track_ids, updates)
    except TrackFieldError as e:
        raise HTTPException(400, str(e)) from e
    except UnknownTrackIds as e:
        raise HTTPException(404, str(e)) from e
    except TrackWriteFailed as e:
        raise HTTPException(500, str(e)) from e
    except Exception as e:
        logger.error(f"Batch update failed for {len(track_ids)} track(s): {e}")
        raise HTTPException(500, f"Library update failed: {e!s}") from e
    if file_tags is None:
        raise HTTPException(500, "Library update failed for one or more tracks.")
    return {"status": "success", "file_tags": file_tags}


@app.post("/api/system/heartbeat")
def system_heartbeat():
    """Lightweight keep-alive ping.

    Stays unauth'd by design — Tauri / dev-frontend use this to detect
    sidecar boot before the auth handshake completes. The legacy
    ``SHUTDOWN_TOKEN`` leak that lived here was removed when Bearer-token
    auth landed (see ``app/auth.py`` + the
    ``security-api-auth-hardening`` plan).
    """
    global last_heartbeat
    last_heartbeat = time.time()
    return {"status": "alive"}


class HealthResponse(BaseModel):
    """Liveness/readiness payload. Deliberately field-pinned.

    ``response_model`` filters anything not declared here, so a future
    edit cannot leak a path, DB location or token through this
    unauthenticated route.
    """

    status: str
    library_loaded: bool


@app.get("/api/system/health", response_model=HealthResponse)
async def system_health() -> HealthResponse:
    """Unauthenticated liveness probe.

    Unauth'd by design — tooling polls this *before* a Bearer token
    exists (``.claude/launch.json`` readiness check, ``/dev-full``,
    ``e2e-tester``). Same intentional exception as
    ``POST /api/system/heartbeat``.

    Always 200 while the process serves: liveness != readiness. Boot can
    block ~30s on the ANLZ scan, so readiness is reported in the
    ``library_loaded`` field rather than by failing the request — a
    non-200-while-loading would blow the 30s ``readyTimeoutMs``.

    Reads only ``db.loaded``. Deliberately does NOT touch
    ``db.active_db`` — that property lazily constructs
    ``LiveRekordboxDB``, which a probe must never trigger.
    """
    return HealthResponse(status="ok", library_loaded=bool(getattr(db, "loaded", False)))


_LIVE_DELETE_REFUSED = (
    "Deleting tracks from the Rekordbox library is not supported yet. "
    "Remove the track in Rekordbox."
)
_LIVE_MERGE_REFUSED = (
    "This merge removes tracks, which the Rekordbox library does not support. "
    "Merge them in Utilities > Duplicates: the duplicates stay there, marked."
)


def _reject_track_delete_in_live_mode(detail: str = _LIVE_DELETE_REFUSED) -> None:
    """409 in live mode: rbox 0.1.7 has no way to delete a djmdContent row.

    The old live path dropped the track from the in-memory cache only and reported
    success; the track was back after the next restart. ``/api/tools/duplicates/*``
    removed nothing and answered ok. The merge that deletes nothing is
    ``POST /api/duplicates/merge`` (app/duplicate_live_merge.py).
    """
    if getattr(db, "mode", None) == "live":
        raise HTTPException(409, detail)


@app.post("/api/tools/rename", dependencies=[Depends(require_session)])
def ren_t(r: RenameReq):
    """Bulk smart-rename audio files on disk using a token pattern.

    Pattern tokens: %Artist%, %Title%, %BPM%, %Key%. Windows-illegal
    characters are stripped. Returns {"success": [...], "errors": [...]}.
    The library row follows each renamed file (see app/smart_rename.py).
    """
    _reject_while_rekordbox_runs("renaming files")
    try:
        return LibraryTools.smart_rename(r.track_ids, r.pattern)
    except Exception as e:
        logger.error("smart_rename failed: %s", e, exc_info=True)
        return {"success": [], "errors": [str(e)]}


@app.get("/api/playlists/tree")
def get_tree():
    if not db.active_db:
        # Backend is still loading (ANLZ scan in progress) — return empty tree,
        # frontend will retry on next interaction rather than showing a crash.
        logger.warning("get_tree: DB not yet loaded, returning empty tree")
        return []
    tree = db.get_playlist_tree()
    logger.info(f"Fetched playlist tree. Root nodes: {len(tree)}")
    return tree


@app.post("/api/playlists/create", dependencies=[Depends(require_session)])
def create_pl(r: CreatePlReq) -> dict[str, str]:
    """Create a playlist (``type`` "1") or folder ("0"). Answers the new playlist's id.

    Was ``{"status": "success", "id": <whole node dict>}`` even when the live write
    failed and returned None.
    """
    _reject_while_rekordbox_runs("changing playlists")
    node = db.create_playlist(r.name, r.parent_id, r.type == "0", r.track_ids)
    pid = node.get("ID") if isinstance(node, dict) else None
    if not pid:
        raise HTTPException(500, "Could not create the playlist.")
    return {"status": "success", "id": str(pid)}


@app.post("/api/playlists/rename", dependencies=[Depends(require_session)])
def rename_pl(r: RenamePlReq):
    _reject_while_rekordbox_runs("changing playlists")
    return {"status": "success" if db.rename_playlist(r.pid, r.name) else "error"}


@app.post("/api/playlists/move", dependencies=[Depends(require_session)])
def move_pl(r: MovePlReq):
    _reject_while_rekordbox_runs("changing playlists")
    return {
        "status": "success"
        if db.move_playlist(r.pid, r.parent_id, r.target_id, r.position)
        else "error"
    }


@app.post("/api/playlists/delete", dependencies=[Depends(require_session)])
def delete_pl(r: DeletePlReq):
    _reject_while_rekordbox_runs("changing playlists")
    return {"status": "success" if db.delete_playlist(r.pid) else "error"}


@app.post("/api/playlists/add-track", dependencies=[Depends(require_session)])
def add_trk_pl(r: TrackPlReq):
    _reject_while_rekordbox_runs("changing playlists")
    if db.add_track_to_playlist(r.pid, r.track_id):
        return {"status": "success"}
    if not any(str(p.get("ID")) == r.pid for p in db.playlists):
        raise HTTPException(status_code=404, detail="This playlist is no longer in the library.")
    raise HTTPException(status_code=500, detail="The track could not be added to the playlist.")


def _playlist_edit_refused(pid: str, track_id: str, failed: str) -> HTTPException:
    """Why a playlist edit changed nothing: the track is not in there (404) or the write failed."""
    if track_id in db.get_playlist_track_ids(pid):
        return HTTPException(status_code=500, detail=failed)
    return HTTPException(status_code=404, detail="This track is not in the playlist.")


@app.post("/api/playlists/remove-track", dependencies=[Depends(require_session)])
def remove_track_pl(r: PlRemoveTrackReq):
    _reject_while_rekordbox_runs("changing playlists")
    try:
        if db.remove_track_from_playlist(r.pid, r.track_id, index=r.index):
            return {"status": "success"}
        raise _playlist_edit_refused(r.pid, r.track_id, "Failed to remove the track")
    except HTTPException:
        raise
    except PlaylistEntryChanged as e:
        logger.warning("Remove from playlist %s refused: %s", r.pid, e)
        raise HTTPException(409, "The playlist has changed. Reload it and try again.") from e
    except Exception as e:
        logger.error(f"Failed to remove track {r.track_id} from PL {r.pid}: {e}")
        raise HTTPException(status_code=500, detail=safe_error_message(e))


@app.delete("/api/track/{tid}", dependencies=[Depends(require_session)])
def delete_track(tid: str):
    _reject_while_rekordbox_runs("deleting tracks")
    _reject_track_delete_in_live_mode()
    logger.info(f"API Request: Delete track {tid}")
    if db.delete_track(tid):
        return {"status": "success", "tid": tid}
    raise HTTPException(status_code=404, detail="Track not found or could not be deleted")


@app.post("/api/playlists/reorder", dependencies=[Depends(require_session)])
def reorder_pl_track(r: PlReorderReq):
    _reject_while_rekordbox_runs("changing playlists")
    try:
        if db.reorder_playlist_track(r.pid, r.track_id, r.target_index, from_index=r.from_index):
            return {"status": "success"}
        raise _playlist_edit_refused(r.pid, r.track_id, "Failed to reorder")
    except HTTPException:
        raise
    except PlaylistEntryChanged as e:
        logger.warning("Reorder in playlist %s refused: %s", r.pid, e)
        raise HTTPException(409, "The playlist has changed. Reload it and try again.") from e
    except Exception as e:
        logger.error(f"Reorder error: {e}")
        raise HTTPException(500, safe_error_message(e))


# ─── Smart Playlist Endpoints ─────────────────────────────────────────────


class SmartPlaylistCreateReq(BaseModel):
    name: str
    parent_id: str = "ROOT"
    criteria: dict = {}


class SmartPlaylistUpdateReq(BaseModel):
    pid: str
    criteria: dict


@app.post("/api/playlists/smart/create", dependencies=[Depends(require_session)])
def create_smart_pl(r: SmartPlaylistCreateReq):
    _reject_while_rekordbox_runs("changing playlists")
    try:
        node = db.create_smart_playlist(r.name, r.criteria, r.parent_id)
        pid = node.get("ID") if isinstance(node, dict) else None
        if pid:
            return {"status": "success", "id": str(pid)}
        raise HTTPException(400, "create_smart_playlist not supported in current mode")
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Smart playlist create failed: {e}")
        raise HTTPException(500, safe_error_message(e))


@app.post("/api/playlists/smart/update", dependencies=[Depends(require_session)])
def update_smart_pl(r: SmartPlaylistUpdateReq):
    try:
        ok = db.update_smart_playlist(r.pid, r.criteria)
    except Exception as e:
        raise HTTPException(500, safe_error_message(e))
    if not ok:
        raise HTTPException(
            409, "Unknown smart playlist, or a Rekordbox intelligent list: edit those in Rekordbox."
        )
    return {"status": "success"}


@app.get("/api/playlists/smart/{pid}/evaluate")
def evaluate_smart_pl(pid: str, light: bool = True) -> Response:
    """Run smart-playlist criteria → matching tracks, light unless ``light=false``."""
    try:
        return _track_list_response(db.evaluate_smart_playlist(pid) or [], light)
    except Exception as e:
        logger.error(f"Smart eval failed: {e}")
        raise HTTPException(500, safe_error_message(e))


class UsbHistoryReq(BaseModel):
    drive: str  # e.g. "E:\\"
    device_id: str | None = None  # the stick `drive` has to be, else 409


@app.post("/api/usb/history", dependencies=[Depends(require_session)])
def read_usb_history(r: UsbHistoryReq):
    """
    Sessions a player recorded on the stick (exportLibrary.db and export.pdb), with the
    played tracks in order. Reads only; `date` is null when the player stored none.
    """
    root = stick_root(r.drive)
    _require_stick_root(r.device_id, root)
    stick = read_stick_plays(root)
    if not stick.read and not stick.warnings:
        raise HTTPException(404, f"No exportLibrary.db or export.pdb on {root}")
    return {
        "sessions": [
            {
                "name": s.name,
                "date": s.date,
                "sources": list(s.sources),
                "tracks": [
                    {"seq": n, "path": p.path, "title": p.title} for n, p in enumerate(s.plays, 1)
                ],
            }
            for s in stick.sessions
        ],
        "warnings": stick.warnings,
    }


@app.post("/api/playlists/folder/create", dependencies=[Depends(require_session)])
def create_folder_pl(r: CreatePlReq):
    """Convenience: create a folder (Type=0). Equivalent to /create with type='0'."""
    _reject_while_rekordbox_runs("changing playlists")
    try:
        node = (
            db.create_folder(r.name, r.parent_id)
            if hasattr(db, "create_folder")
            else db.create_playlist(r.name, r.parent_id, is_folder=True)
        )
        if node:
            return {
                "status": "success",
                "id": str(node.get("ID") if isinstance(node, dict) else node),
            }
        raise HTTPException(400, "Could not create folder")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, safe_error_message(e))


# --- RESTORED ENDPOINTS ---


@app.get("/api/tools/duplicates")
def get_dupes():
    return LibraryTools.find_duplicates()


class BatchCommentReq(BaseModel):
    source_id: str  # "LIB" or playlist_id
    # Any other value used to run as a no-op and answer 200 "0 updated"; now a 422.
    action: _Literal["remove", "replace", "append", "set"]
    find: str | None = ""
    replace: str | None = ""


@app.post("/api/tools/batch-comment", dependencies=[Depends(require_session)])
def batch_comment(r: BatchCommentReq) -> dict[str, Any]:
    """Apply one comment action to every track of the library (``LIB``) or a playlist.

    Runs in-process on the live library's rbox connection (``db.active_db.db``, one
    per thread). It used to spawn ``[sys.executable, batch_worker.py, ...]``: in the
    frozen build that is the sidecar exe, which ignores argv, so the child booted a
    second backend — printing a fresh ``LMS_TOKEN=`` line that the route then logged,
    overwriting the session-token file, and dying on the taken port 8000.

    ``changes`` lists ``{id, Comment}`` per changed track, so open views follow.

    Plain ``def`` on purpose: FastAPI runs it in the threadpool, off the event loop.
    """
    from .batch_worker import UnknownPlaylistError, apply_batch_comment

    _require_live_master_db("Batch comment editing")
    if _is_rekordbox_running():
        raise HTTPException(409, "Rekordbox is running. Close it before batch-editing comments.")

    # Live mode is guaranteed above, so active_db is the live backend.
    live = db.active_db

    changes: list[dict[str, str]] = []

    def _refresh_cache(tid: str, comment: str) -> None:
        changes.append({"id": tid, "Comment": comment})
        if tid in live.tracks:
            live.tracks[tid]["Comment"] = comment

    logger.info("[BATCH-COMMENT] start: source=%s action=%s", r.source_id, r.action)
    started = time.monotonic()
    outcome = "failed"
    try:
        count = apply_batch_comment(
            live.db, r.source_id, r.action, r.find or "", r.replace or "", on_changed=_refresh_cache
        )
        outcome = f"done, {count} updated"
    except UnknownPlaylistError as e:
        outcome = "unknown playlist"
        raise HTTPException(404, "Playlist not found") from e
    finally:
        logger.info("[BATCH-COMMENT] %s in %.1fs", outcome, time.monotonic() - started)
    return {"status": "success", "count": count, "changes": changes}


@app.post("/api/library/clean-titles", dependencies=[Depends(require_session)])
def clean_titles(r: CleanTitlesReq):
    """Drop the artist from titles that repeat it. ``dry_run`` previews, writes nothing.

    Each change is a normal title edit (master.db, then the file tag when
    ``write_tags_to_files`` is on); ``success`` lists ``{id, old, new, file_tags}``.
    """
    _reject_while_rekordbox_runs("editing tracks")

    def _write(tid: str, title: str) -> str:
        file_tags = _update_tracks_then_tags([tid], {"Title": title})
        if file_tags is None:
            raise RuntimeError("library write returned False")
        return file_tags[tid]

    return LibraryTools.clean_track_titles(r.track_ids, dry_run=r.dry_run, write_title=_write)


# ── Library Format-Swap (Stage-4 of evaluated_library-format-converter) ────


class _FormatSwapScope(BaseModel):
    """Scope selector for /api/library/format-swap/*. One ``kind`` per request.

    Backward-compat note: ``all_m4a`` is kept as a legacy alias of
    ``library_subset`` + ``subset_kind='by_file_type'`` + ``file_type=4`` so
    older API callers + manifest assertions keep working. New callers should
    use ``library_subset``.
    """

    kind: _Literal["track_ids", "playlist", "library_subset", "all_m4a", "path"]
    ids: list[str] | None = None
    playlist_id: int | None = None
    path: str | None = None
    # library_subset extras
    subset_kind: (
        _Literal[
            "all",
            "all_lossy",
            "all_lossless",
            "ranked",
            "unranked",
            "by_color",
            "uncolored",
            "by_mytag",
            "by_file_type",
        ]
        | None
    ) = None
    color_id: int | None = None
    tag_id: int | None = None
    file_type: int | None = None


class FormatSwapDryRunReq(BaseModel):
    target: _Literal["aiff", "flac", "wav", "mp3"] = "aiff"
    scope: _FormatSwapScope
    mode: _Literal["in_place", "export_copies"] = "in_place"
    dest_dir: _PathStr | None = None


class FormatSwapExecuteReq(BaseModel):
    target: _Literal["aiff", "flac", "wav", "mp3"] = "aiff"
    scope: _FormatSwapScope
    trigger: _Literal["user_format_pick", "quality_verdict"] = "user_format_pick"


class FormatSwapExportReq(BaseModel):
    target: _Literal["aiff", "flac", "wav", "mp3"] = "aiff"
    scope: _FormatSwapScope
    dest_dir: _PathStr
    keep_cover: bool = True


class FormatSwapRollbackReq(BaseModel):
    manifest_filename: str


# Local-drive-letter check for export destinations (Windows). UNC paths
# resolve to a '\\\\server\\share' drive and fail this. Import is local to
# the assignment so the format hook can't strip it between edits.
import re as _re_export  # noqa: E402

_re_drive = _re_export.compile(r"^[A-Za-z]:$")


def _validate_export_dir(raw: str) -> Path:
    """Validate + resolve a format-swap export destination directory.

    Sandbox decision (deny-list, not allow-list): an export copy is user data
    going where the user points — any absolute path on a LOCAL drive letter is
    allowed, including removable USB drives and paths outside
    ``ALLOWED_AUDIO_ROOTS``. The write-side risk is corrupting APP/LIBRARY
    state, hence protected-dir refusals. UNC/network shares refused in v1
    (flaky ``disk_usage`` + 600s converts over SMB). Destinations inside a
    watched ``scan_folders`` entry are refused — folder_watcher would
    auto-reimport the exported copies as new library tracks.
    """
    from app import library_format_swap as _lfs

    if not raw or not str(raw).strip():
        raise HTTPException(422, "Export folder missing")
    try:
        expanded = Path(str(raw)).expanduser()
    except (ValueError, OSError) as e:
        raise HTTPException(422, f"Invalid export folder: {e}") from e
    # Absoluteness checked BEFORE resolve() — resolve() anchors relative paths
    # to the sidecar CWD, which would silently accept them.
    if not expanded.is_absolute():
        raise HTTPException(422, "Export folder must be a full path, e.g. D:\\Export")
    try:
        # Junction/symlink escape is validated on the resolved path.
        resolved = expanded.resolve()
    except (ValueError, OSError) as e:
        raise HTTPException(422, f"Invalid export folder: {e}") from e

    protected: list[Path] = [_lfs._rekordbox_dir()]
    appdata = os.environ.get("APPDATA")
    if appdata:
        protected.append(Path(appdata) / "MusicLibraryManager")
    protected.extend(
        [
            Path("C:/Windows"),
            Path("C:/Program Files"),
            Path("C:/Program Files (x86)"),
            Path("C:/ProgramData"),
        ]
    )
    for prot in protected:
        try:
            if resolved.is_relative_to(prot.resolve()):
                logger.warning(
                    "SECURITY: format-swap export dest_dir inside protected dir: %s",
                    resolved,
                )
                raise HTTPException(
                    403,
                    "Export folder is inside a protected folder "
                    "(Rekordbox, this app, Windows, Program Files)",
                )
        except OSError:
            continue

    if os.name == "nt" and not _re_drive.match(resolved.drive):
        raise HTTPException(422, "Export folder must be on a local drive (no network path)")

    try:
        scan_folders = SettingsManager.load().get("scan_folders") or []
    except (OSError, ValueError, AttributeError):
        scan_folders = []
    for sf in scan_folders:
        try:
            sfp = Path(str(sf)).expanduser().resolve()
        except (ValueError, OSError):
            continue
        if resolved.is_relative_to(sfp):
            raise HTTPException(
                409,
                "Export folder is inside a watched scan folder: the copies would be "
                "imported into the library as new tracks. Pick a folder outside your "
                "scan folders.",
            )
    return resolved


def _scope_to_dict(s: _FormatSwapScope) -> dict[str, Any]:
    out: dict[str, Any] = {"kind": s.kind}
    if s.ids is not None:
        out["ids"] = s.ids
    if s.playlist_id is not None:
        out["playlist_id"] = s.playlist_id
    if s.kind == "library_subset":
        if s.subset_kind is None:
            raise HTTPException(422, "scope.subset_kind required for library_subset")
        out["subset_kind"] = s.subset_kind
        if s.subset_kind == "by_color":
            if s.color_id is None or not (0 <= int(s.color_id) <= 8):
                raise HTTPException(422, "subset_kind=by_color requires color_id (0..8)")
            out["color_id"] = int(s.color_id)
        elif s.subset_kind == "by_mytag":
            if s.tag_id is None:
                raise HTTPException(422, "subset_kind=by_mytag requires tag_id")
            out["tag_id"] = int(s.tag_id)
        elif s.subset_kind == "by_file_type":
            if s.file_type is None:
                raise HTTPException(422, "subset_kind=by_file_type requires file_type")
            out["file_type"] = int(s.file_type)
    if s.path is not None:
        # Sandbox user-supplied path roots — must resolve to an allowed dir
        # (or a known track-dir parent in db.tracks). validate_audio_path
        # requires an existing audio file, which a dir-scope doesn't have, so
        # we only confirm parent-of-paths lies under ALLOWED_AUDIO_ROOTS.
        try:
            requested = Path(s.path).resolve()
        except (ValueError, OSError):
            raise HTTPException(status_code=400, detail="Invalid scope.path")
        if not any(requested.is_relative_to(root) for root in ALLOWED_AUDIO_ROOTS):
            # Permit if every existing track under that prefix is db-known.
            known_paths = (
                {t.get("path", "") for t in db.tracks.values()} if hasattr(db, "tracks") else set()
            )
            requested_norm = str(requested).replace("\\", "/").lower()
            if not any(
                str(p).replace("\\", "/").lower().startswith(requested_norm) for p in known_paths
            ):
                logger.warning(
                    "SECURITY: format-swap scope.path outside allowed roots: %s",
                    requested,
                )
                raise HTTPException(
                    status_code=403,
                    detail="scope.path outside allowed directories",
                )
        out["path"] = str(requested)
    return out


@app.post("/api/library/format-swap/dry-run", dependencies=[Depends(require_session)])
def format_swap_dry_run(r: FormatSwapDryRunReq):
    """Preview a format swap without touching disk or master.db.

    Returns: enumerated tracks, source/target MB estimate, drive_free check.
    ``mode='export_copies'`` previews an export into ``dest_dir`` instead
    (disk check against the destination volume, encoder preflight included).
    """
    from app.library_format_swap import FormatSwapEngine

    live = _require_live_db()
    engine = FormatSwapEngine(live, r.target)
    scope_d = _scope_to_dict(r.scope)
    if r.mode == "export_copies":
        if not r.dest_dir or not str(r.dest_dir).strip():
            raise HTTPException(422, "dest_dir required for export_copies")
        dest = _validate_export_dir(r.dest_dir)
        result = engine.export_dry_run(scope_d, dest)
    else:
        result = engine.dry_run(scope_d)
    return {
        "scope": result.scope,
        "target": result.target,
        "tracks": result.tracks,
        "total_source_mb": result.total_source_mb,
        "estimated_target_mb": result.estimated_target_mb,
        "drive_free_mb": result.drive_free_mb,
        "drive_check_pass": result.drive_check_pass,
        "target_file_type": result.target_file_type,
        "warning": result.warning,
        "error": result.error,
        "mode": result.mode,
        "dest_dir": result.dest_dir,
        "copy_only_tracks": result.copy_only_tracks,
        "encoder_available": result.encoder_available,
        "encoder_binary": result.encoder_binary,
        "encoder_reason": result.encoder_reason,
    }


@app.post("/api/library/format-swap/execute", dependencies=[Depends(require_session)])
def format_swap_execute(r: FormatSwapExecuteReq):
    """Start the format swap in a background thread; return ``batch_id`` to
    poll. Frontend polls ``GET /api/library/format-swap/batch/{batch_id}`` for
    batch-level status and ``GET /api/import/progress`` for per-track progress.
    """
    _reject_while_rekordbox_runs("converting tracks")
    from app import ffmpeg_resolver
    from app.library_format_swap import TARGET_CONFIG, FormatSwapEngine, open_batch

    live = _require_live_db()
    engine = FormatSwapEngine(live, r.target)
    scope_d = _scope_to_dict(r.scope)

    # Encoder preflight (cached probe) — turns a 100%-per-track-failure run
    # into one synchronous error before the thread starts.
    resolved = ffmpeg_resolver.resolve_for_encoder(str(TARGET_CONFIG[r.target]["required_encoder"]))
    if not resolved.available:
        raise HTTPException(409, resolved.reason or f"no capable ffmpeg for target {r.target}")

    batch_id = open_batch()

    def _run() -> None:
        try:
            engine.execute(scope_d, batch_id=batch_id)
        except RuntimeError as exc:
            logger.error("format-swap batch %s failed: %s", batch_id, exc)
            # Engine already stored an empty ExecuteResult under batch_id; mark
            # finished so the frontend stops polling.
            from app.library_format_swap import _store_batch, get_batch

            existing = get_batch(batch_id)
            if existing is not None:
                existing.error = str(exc)
                existing.finished = True
                _store_batch(batch_id, existing)
        except Exception as exc:  # rbox/MasterDbError + anything else
            logger.exception("format-swap batch %s crashed", batch_id)
            from app.library_format_swap import _store_batch, get_batch

            existing = get_batch(batch_id)
            if existing is not None:
                existing.error = f"{type(exc).__name__}: {exc}"
                existing.finished = True
                _store_batch(batch_id, existing)

    threading.Thread(target=_run, daemon=True, name=f"format-swap-{batch_id}").start()
    return {
        "batch_id": batch_id,
        "status": "started",
        "target": r.target,
        "trigger": r.trigger,
    }


@app.post("/api/library/format-swap/export", dependencies=[Depends(require_session)])
def format_swap_export(r: FormatSwapExportReq):
    """Start an export-copies batch in a background thread.

    Read-only wrt the library: copies/converts into ``dest_dir``, no source
    rename, no master.db writes, no rollback manifest (an export report lands
    in ``dest_dir`` instead). Poll the same batch endpoint as execute.
    """
    from app import ffmpeg_resolver
    from app.library_format_swap import TARGET_CONFIG, FormatSwapEngine, open_batch

    live = _require_live_db()
    engine = FormatSwapEngine(live, r.target)
    scope_d = _scope_to_dict(r.scope)
    dest = _validate_export_dir(r.dest_dir)

    # Server backstop for the frontend's capabilities-driven target disabling.
    # Whether the scope is all-copy is unknowable cheaply — gate on the
    # encoder; the engine re-checks and all-copy batches skip ffmpeg entirely.
    resolved = ffmpeg_resolver.resolve_for_encoder(str(TARGET_CONFIG[r.target]["required_encoder"]))
    if not resolved.available:
        raise HTTPException(409, resolved.reason or f"no capable ffmpeg for target {r.target}")

    batch_id = open_batch("export_copies")

    def _run() -> None:
        try:
            engine.export_copies(scope_d, dest, batch_id=batch_id, keep_cover=r.keep_cover)
        except RuntimeError as exc:
            logger.error("format-swap export batch %s failed: %s", batch_id, exc)
            from app.library_format_swap import _store_batch, get_batch

            existing = get_batch(batch_id)
            if existing is not None:
                existing.error = str(exc)
                existing.finished = True
                _store_batch(batch_id, existing)
        except Exception as exc:  # rbox/MasterDbError + anything else
            logger.exception("format-swap export batch %s crashed", batch_id)
            from app.library_format_swap import _store_batch, get_batch

            existing = get_batch(batch_id)
            if existing is not None:
                existing.error = f"{type(exc).__name__}: {exc}"
                existing.finished = True
                _store_batch(batch_id, existing)

    threading.Thread(target=_run, daemon=True, name=f"format-swap-export-{batch_id}").start()
    return {
        "batch_id": batch_id,
        "status": "started",
        "target": r.target,
        "mode": "export_copies",
        "dest_dir": str(dest),
    }


class FileTypeRepairReq(BaseModel):
    limit: int | None = _Field(None, ge=1)


@app.get("/api/library/format-swap/file-type-repair", dependencies=[Depends(require_session)])
def file_type_repair_scan():
    """AIFF rows with the old FileType 6, the last repair batch and the running job."""
    from app import filetype_repair

    path = _live_master_db_path()
    if path is None:
        return {"available": False}
    try:
        live = _require_live_db()
        return {
            "available": True,
            **filetype_repair.scan(live),
            "last_batch": filetype_repair.last_batch(live, str(path)),
            "job": filetype_repair.current_job(),
        }
    except HTTPException:
        raise
    except Exception as exc:  # rbox raises its own type
        logger.exception("file-type scan failed: %s", exc)
        raise HTTPException(500, "The library could not be checked for old type codes.") from exc


@app.get("/api/library/format-swap/file-type-repair/job", dependencies=[Depends(require_session)])
def file_type_repair_job():
    """Progress of the running repair or undo, or the result of the last one."""
    from app import filetype_repair

    return {"job": filetype_repair.current_job()}


@app.post("/api/library/format-swap/file-type-repair", dependencies=[Depends(require_session)])
def file_type_repair_start(r: FileTypeRepairReq):
    """Set FileType 12 on the AIFF rows with 6 (the first ``limit``); poll ``.../job``."""
    _reject_while_rekordbox_runs("repairing type codes")
    from app import filetype_repair

    path = _require_live_master_db("The type code repair")
    try:
        return {"job": filetype_repair.start_repair(_require_live_db(), path, r.limit)}
    except filetype_repair.RepairError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


@app.post(
    "/api/library/format-swap/file-type-repair/{batch_id}/undo",
    dependencies=[Depends(require_session)],
)
def file_type_repair_undo(batch_id: str):
    """Set the rows of one repair batch back to their old code; poll ``.../job``."""
    _reject_while_rekordbox_runs("undoing the type code repair")
    from app import filetype_repair

    path = _require_live_master_db("The type code repair")
    try:
        return {"job": filetype_repair.start_undo(_require_live_db(), path, batch_id)}
    except filetype_repair.RepairError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


@app.get("/api/library/format-swap/capabilities", dependencies=[Depends(require_session)])
def format_swap_capabilities(refresh: bool = False):
    """Per-target ffmpeg encoder availability. Session-gated (shells out to
    subprocesses). ``refresh=1`` clears the probe cache first. Never raises —
    probe failures degrade to ``available: false``.
    """
    import subprocess

    from app import ffmpeg_resolver
    from app.library_format_swap import TARGET_CONFIG

    try:
        if refresh:
            ffmpeg_resolver.clear_probe_cache()

        candidates = ffmpeg_resolver.candidate_binaries()
        binaries_probed: list[dict[str, Any]] = []
        for path, source in candidates:
            encoders = ffmpeg_resolver.probe_audio_encoders(path)
            binaries_probed.append(
                {
                    "path": path,
                    "source": source,
                    "ok": encoders is not None,
                    "audio_encoder_count": len(encoders) if encoders else 0,
                }
            )
        # Configured-but-missing settings path never enters candidates — still
        # surface it so the user sees why their override isn't used.
        configured = ffmpeg_resolver.configured_settings_ffmpeg()
        if configured and not Path(configured).exists():
            binaries_probed.append(
                {
                    "path": configured,
                    "source": "settings",
                    "ok": False,
                    "audio_encoder_count": 0,
                    "reason": "configured path not found",
                }
            )

        targets: dict[str, Any] = {}
        any_unavailable = False
        for name, cfg in TARGET_CONFIG.items():
            required = str(cfg["required_encoder"])
            resolved = ffmpeg_resolver.resolve_for_encoder(required)
            if not resolved.available:
                any_unavailable = True
            targets[name] = {
                "available": resolved.available,
                "binary": resolved.binary,
                "source": resolved.source,
                "required_encoder": required,
                "reason": resolved.reason,
            }

        ffprobe_path = ffmpeg_resolver.resolve_ffprobe()
        try:
            pr = subprocess.run([ffprobe_path, "-version"], capture_output=True, timeout=10)
            ffprobe_ok = pr.returncode == 0
        except (subprocess.SubprocessError, OSError):
            ffprobe_ok = False

        return {
            "targets": targets,
            "binaries_probed": binaries_probed,
            "ffprobe": {"path": ffprobe_path, "ok": ffprobe_ok},
            "hint": (
                "Install a full FFmpeg build (winget install Gyan.FFmpeg) or set "
                "'ffmpeg_path' in Settings > Export."
                if any_unavailable
                else None
            ),
        }
    except Exception as exc:  # degrade, never 5xx — capabilities is advisory
        logger.exception("format-swap capabilities failed: %s", exc)
        from app.library_format_swap import TARGET_CONFIG as _tc

        return {
            "targets": {
                name: {
                    "available": False,
                    "binary": None,
                    "source": None,
                    "required_encoder": str(cfg.get("required_encoder", "")),
                    "reason": f"capability probe crashed: {type(exc).__name__}",
                }
                for name, cfg in _tc.items()
            },
            "binaries_probed": [],
            "ffprobe": {"path": "ffprobe", "ok": False},
            "hint": (
                "Install a full FFmpeg build (winget install Gyan.FFmpeg) or set "
                "'ffmpeg_path' in Settings > Export."
            ),
        }


@app.get("/api/library/format-swap/batch/{batch_id}")
def format_swap_batch_status(batch_id: str):
    """Poll a running or finished batch."""
    from app.library_format_swap import get_batch

    result = get_batch(batch_id)
    if result is None:
        raise HTTPException(404, "Unknown batch_id")
    return {
        "batch_id": result.batch_id,
        "manifest_path": result.manifest_path,
        "tracks_planned": result.tracks_planned,
        "tracks_converted": result.tracks_converted,
        "tracks_failed": result.tracks_failed,
        "failures": result.failures,
        "aborted": result.aborted,
        "finished": result.finished,
        "timestamp": result.timestamp,
        "task_ids": result.task_ids,
        "error": result.error,
        "mode": result.mode,
    }


@app.get("/api/library/format-swap/manifests")
def format_swap_list_manifests():
    """List available rollback manifests, newest first."""
    from app.library_format_swap import FormatSwapEngine

    return {"manifests": FormatSwapEngine.list_manifests(db.active_db)}


@app.post("/api/library/format-swap/rollback", dependencies=[Depends(require_session)])
def format_swap_rollback(r: FormatSwapRollbackReq):
    """Restore from a manifest. Synchronous (small operation)."""
    from app.library_format_swap import FormatSwapEngine

    live = _require_live_db()
    # target is irrelevant for rollback, but engine ctor requires one
    engine = FormatSwapEngine(live, "aiff")
    try:
        return engine.rollback(r.manifest_filename)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e)) from e
    except RuntimeError as e:
        raise HTTPException(409, str(e)) from e


# ── Format-swap scope picker helpers (read-only, mirror /api/playlists/tree) ──


@app.get("/api/library/format-swap/playlists")
def format_swap_picker_playlists():
    """Flat user-playlist list for the Playlist bucket dropdown.

    Filters to Type in ('1','4') — normal + smart playlists, drops folders
    (Type='0') and system playlists. Counts come from the live playlists_tracks
    map when available, else 0.
    """
    if not db.active_db:
        return []
    tree = db.get_playlist_tree() or []
    playlists_tracks = getattr(db.active_db, "playlists_tracks", {}) or {}

    out: list[dict[str, Any]] = []

    def walk(nodes: list[dict[str, Any]], parent_id: str = "ROOT") -> None:
        for n in nodes or []:
            t = str(n.get("Type", ""))
            pid = str(n.get("ID", ""))
            if t in ("1", "4"):
                cids = (
                    playlists_tracks.get(pid)
                    or playlists_tracks.get(int(pid) if pid.isdigit() else pid)
                    or []
                )
                out.append(
                    {
                        "id": pid,
                        "name": str(n.get("Name", "")),
                        "type": t,
                        "parent_id": parent_id,
                        "track_count": len(cids) if cids else 0,
                    }
                )
            if n.get("Children"):
                walk(n["Children"], pid)

    walk(tree)
    return out


# Pioneer ColorID semantic labels (None + 8 colours = 9 entries, IDs 0..8).
# Front-end has its own hex palette; backend only ships id/name/count to keep
# label rendering one-sided.
_FORMAT_SWAP_COLOR_LABELS = {
    0: "None",
    1: "Pink",
    2: "Red",
    3: "Orange",
    4: "Yellow",
    5: "Green",
    6: "Aqua",
    7: "Blue",
    8: "Purple",
}


@app.get("/api/library/format-swap/colors")
def format_swap_picker_colors():
    """Pioneer Colors with track counts. Always returns all 9 IDs (0..8)."""
    if not db.active_db:
        return [
            {"color_id": cid, "label": label, "count": 0}
            for cid, label in _FORMAT_SWAP_COLOR_LABELS.items()
        ]
    counts: dict[int, int] = dict.fromkeys(range(9), 0)
    try:
        for t in db.active_db.get_all_tracks():
            try:
                cid = int(t.get("ColorID", 0) or 0)
            except (TypeError, ValueError):
                continue
            if 0 <= cid <= 8:
                counts[cid] += 1
    except (AttributeError, RuntimeError) as e:
        logger.warning("format-swap colors: count failed (%s)", e)
    return [
        {"color_id": cid, "label": _FORMAT_SWAP_COLOR_LABELS[cid], "count": counts[cid]}
        for cid in range(9)
    ]


@app.get("/api/library/format-swap/mytags")
def format_swap_picker_mytags():
    """MyTag list with track counts. Returns [] when MyTag isn't available."""
    if not db.active_db or not hasattr(db.active_db, "list_mytags"):
        return []
    mapping = getattr(db.active_db, "track_to_tag_ids", {}) or {}
    # Reverse-index: tag_id -> count
    counts: dict[str, int] = {}
    for _cid, tag_ids in mapping.items():
        for tid_ in tag_ids or []:
            key = str(tid_)
            counts[key] = counts.get(key, 0) + 1
    out: list[dict[str, Any]] = []
    try:
        for entry in db.active_db.list_mytags():
            tid_str = str(entry.get("id", ""))
            try:
                tag_id_int = int(tid_str)
            except (TypeError, ValueError):
                continue
            out.append(
                {
                    "tag_id": tag_id_int,
                    "name": str(entry.get("name", "")),
                    "count": counts.get(tid_str, 0),
                }
            )
    except (AttributeError, RuntimeError) as e:
        logger.warning("format-swap mytags: list failed (%s)", e)
    return out


@app.get("/api/library/format-swap/subset-counts", dependencies=[Depends(require_session)])
def format_swap_picker_subset_counts(
    subset_kind: str,
    color_id: int | None = None,
    tag_id: int | None = None,
    file_type: int | None = None,
):
    """Cheap pre-dry-run count + total source MB for a library subset.

    Mirrors the validation in ``_scope_to_dict`` so the picker badge sees the
    same 422s as the dry-run endpoint.
    """
    from app.library_format_swap import FormatSwapEngine

    scope: dict[str, Any] = {"kind": "library_subset", "subset_kind": subset_kind}
    if subset_kind == "by_color":
        if color_id is None or not (0 <= int(color_id) <= 8):
            raise HTTPException(422, "subset_kind=by_color requires color_id (0..8)")
        scope["color_id"] = int(color_id)
    elif subset_kind == "by_mytag":
        if tag_id is None:
            raise HTTPException(422, "subset_kind=by_mytag requires tag_id")
        scope["tag_id"] = int(tag_id)
    elif subset_kind == "by_file_type":
        if file_type is None:
            raise HTTPException(422, "subset_kind=by_file_type requires file_type")
        scope["file_type"] = int(file_type)

    live = _require_live_db()
    # target is irrelevant for enumeration-only — pick aiff to satisfy ctor
    engine = FormatSwapEngine(live, "aiff")
    try:
        rows = engine._enumerate_by_subset(scope)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e

    total_bytes = 0
    for c in rows:
        try:
            total_bytes += int(getattr(c, "file_size", 0) or 0)
        except (TypeError, ValueError):
            continue
    return {
        "subset_kind": subset_kind,
        "count": len(rows),
        "total_source_mb": round(total_bytes / 1024 / 1024, 1),
    }


@app.get("/api/library/status")
def get_lib_status() -> dict[str, Any]:
    """State of the open library. ``loading``: a (re)load runs, ``tracks`` is a partial count."""
    loading = db.loading
    status = {
        "loaded": db.loaded,
        "mode": db.mode,
        "path": str(db.xml_path) if db.mode == "xml" else str(db.live_db_path),
        "replaced": db.replaced_count,
        "tracks": len(db.active_db.tracks) if db.active_db else 0,
        "playlists": len(db.active_db.playlists) if db.active_db else 0,
        "loading_current_item": getattr(db.active_db, "loading_status", "Idle")
        if db.active_db
        else "Idle",
    }
    # Asked before and after the count: a load may start or end in between.
    status["loading"] = loading or db.loading
    return status


@app.get("/api/library/quality-stats")
def get_library_quality_stats(background_tasks: BackgroundTasks) -> dict[str, int]:
    """Lossless/lossy track counts of the loaded library.

    Only rows whose file exists count; ``missing`` = rows with a known extension
    whose file is gone. A file made from a lossy one (an AIFF converted from an MP3)
    counts as lossy, ``.m4a`` / ``.mp4`` / ``.wav`` / ``.ogg`` by the codec inside.
    Streaming entries and unknown extensions count as neither.
    """
    from app.library_format_swap import LIBRARY_AUDIO_EXTS
    from app.quality_audit import origins, probe, scanner, store

    lossless = lossy = missing = 0
    if db.loaded:
        tracks = db.get_all_tracks()
        from_lossy = scanner.library_origins(tracks)
        background_tasks.add_task(origins.pin)  # digests for the records just written
        for t in tracks:
            p = str(t.get("path") or t.get("Location") or "")
            if not p or p.startswith(_STREAMING_PREFIXES):
                continue
            if Path(p).suffix.lower() not in LIBRARY_AUDIO_EXTS:
                continue
            if not os.path.isfile(p):
                missing += 1
            elif store.path_key(p) in from_lossy or probe.is_lossy_file(p):
                lossy += 1
            else:
                lossless += 1
    return {"lossless": lossless, "lossy": lossy, "total": lossless + lossy, "missing": missing}


@app.post("/api/library/mode", dependencies=[Depends(require_session)])
def set_lib_mode(r: DBModeReq):
    """Switch between master.db and the XML library and load it (XML: ``rekordbox.xml``).

    ``load`` false loads nothing: a big file takes half a minute, for nothing when another
    one is opened next. An XML library still in memory stays open, bound to its own file.
    ``reason`` + ``message``: the mode is switched, but the XML file was not loaded.
    """
    logger.info(f"Setting library mode to: {r.mode} (load={r.load})")
    with db_lock():
        success = db.set_mode(r.mode)
        if success:  # until the load below starts, `loaded` must not speak of the other library
            db.loaded = db.active_db.loaded
    answer: dict[str, Any] = {}
    if success:
        # Update settings if remember is on
        s = SettingsManager.load()
        if s.get("remember_lib_mode"):
            s["last_lib_mode"] = r.mode
            SettingsManager.save(s)

        if r.load:
            loaded = db.load_library()  # Reload in new mode
            logger.info(f"Library reloaded in {r.mode} mode. Tracks: {len(db.tracks)}")
            if not loaded and r.mode == "xml" and db.xml_db.load_failure:
                failure = _xml_load_failure("rekordbox.xml", *db.xml_db.load_failure)
                answer = {k: failure[k] for k in ("reason", "message")}
            _import_waiting_files()
    return {"status": "success" if success else "error", "mode": db.mode, **answer}


@app.post("/api/library/sync", dependencies=[Depends(require_session)])
def sync_lib():
    """Persist the in-memory library.

    XML mode: writes ``rekordbox.xml`` to disk.
    Live mode: no-op — rbox writes through on every mutation, so there is
    nothing extra to commit.
    """
    if db.mode == "live":
        return {"status": "success", "message": "Live mode — changes auto-saved"}
    success = db.save()
    return {"status": "success" if success else "error"}


class LoadLibReq(BaseModel):
    path: str | None = None


def _xml_load_failure(xml_path: str, reason: str, cause: str) -> dict[str, Any]:
    """Load answer for an XML file: only ``reason`` "missing" means a new one may be created."""
    path = Path(xml_path)
    message = (
        f"There is no library file {path.name}."
        if reason == "missing"
        else f"The library file {path.name} could not be read: {safe_error_message_str(cause)}. "
        "Nothing was changed."
    )
    return {
        "status": "error",
        "reason": reason,
        "message": message,
        "file": str(path.absolute()),
        "tracks": len(db.tracks),
        "path": str(db.xml_db.xml_path),
    }


@app.get("/api/library/notices", dependencies=[Depends(require_session)])
def get_library_notices(after: int = 0) -> dict[str, list[dict[str, Any]]]:
    """What saves of the XML library did unasked (file changed outside, save failed)."""
    return {"notices": notices_after(after)}


@app.post("/api/library/load", dependencies=[Depends(require_session)])
def load_lib(r: LoadLibReq = Body(default=None)):
    """Load or reload the library: master.db in live mode, else ``path`` or the open XML file.

    Under ``db_lock``: a load empties the track cache and refills it. Unlocked, an edit
    saved in between wrote the half-filled library over the XML file; in live mode the
    cache went back to the value from before the edit.
    """
    requested_path = r.path if r else None
    try:
        with db_lock():
            xml_path = None
            if db.mode != "live":
                xml_path = requested_path or str(db.xml_db.xml_path)
            success = db.load_library(xml_path)
            if not success and xml_path and db.xml_db.load_failure:
                return _xml_load_failure(xml_path, *db.xml_db.load_failure)
            _import_waiting_files()
            return {
                "status": "success" if success else "error",
                "message": "Library loaded" if success else "Failed to load library",
                "tracks": len(db.tracks),
                "path": str(db.xml_db.xml_path) if db.mode == "xml" else str(db.live_db_path),
            }
    except Exception as e:
        logger.error(f"Failed to load library: {e}\n{traceback.format_exc()}")
        return {"status": "error", "message": safe_error_message(e)}


@app.post("/api/library/unload", dependencies=[Depends(require_session)])
def unload_lib():
    db.unload_library()
    return {"status": "success", "message": "Library unloaded."}


# --- REKORDBOX SYNC ENDPOINTS ---


_RBX_EXPORT_DEFAULT_NAME = "rekordbox_export.xml"
_ILLEGAL_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _rbx_export_path(filename: str | None) -> Path:
    """``EXPORT_DIR/<basename>.xml`` for a client-chosen name, or 400.

    The name was joined onto ``EXPORT_DIR`` as sent: ``../rekordbox.xml`` overwrote the
    XML library, an absolute path wrote anywhere, ``None`` was a 500. ``PureWindowsPath``
    drops directory parts for both separators and a drive prefix on every OS; the
    resolve + ``is_relative_to`` check (as in ``validate_audio_path``) still catches a
    name that resolves outside ``EXPORT_DIR``.
    """
    raw = (filename or "").strip() or _RBX_EXPORT_DEFAULT_NAME
    name = PureWindowsPath(raw).name.strip()
    if name in ("", ".", "..") or _ILLEGAL_FILENAME_CHARS.search(name):
        raise HTTPException(400, "Invalid export file name.")
    if not name.lower().endswith(".xml"):
        name += ".xml"  # appended, not with_suffix: "Set 21.11.2026" keeps its dots
    root = Path(EXPORT_DIR).resolve()
    target = (root / name).resolve()
    if not target.is_relative_to(root) or target == root:
        raise HTTPException(400, "Invalid export file name.")
    return target


@app.post("/api/rekordbox/export", dependencies=[Depends(require_session)])
def rbx_export(r: RbxSyncReq) -> dict[str, Any]:
    """Write tracks, one playlist/folder with its NODE tree, or the whole library with all
    playlists as Rekordbox XML into ``EXPORT_DIR``.

    Streaming tracks have no file and are left out (``skipped_streaming``). 400 on a bad
    name, on more than one of ``whole_library`` / ``playlist_id`` / ``track_ids``, or when
    nothing exportable is left; 404 for an unknown ``playlist_id``. Right after a live-library load it waits
    for the beat grids (``BEATGRID_WAIT_TIMEOUT_S``), then 503 rather than writing
    tracks without TEMPO.
    """
    output_path = _rbx_export_path(r.filename)
    name = (r.playlist_name or "").strip() or None
    if sum(map(bool, (r.whole_library, r.playlist_id, r.track_ids))) > 1:
        raise HTTPException(400, "Send only one of whole_library, playlist_id and track_ids.")
    try:
        if r.whole_library:
            result = RekordboxBridge.export_library(output_path)
        elif r.playlist_id:
            result = RekordboxBridge.export_playlist(r.playlist_id, output_path, name)
        else:
            result = RekordboxBridge.export_collection(r.track_ids, output_path, name)
    except PlaylistNotFoundError as e:
        raise HTTPException(404, str(e)) from e
    except BeatgridsLoadingError as e:
        raise HTTPException(503, str(e), headers={"Retry-After": "10"}) from e
    except ValueError as e:  # no id resolved to a track, or only streaming tracks
        raise HTTPException(400, str(e)) from e
    except Exception as e:
        logger.error(f"Rekordbox export failed: {e}")
        raise HTTPException(500, safe_error_message(e)) from e
    message = f"Exported {result.exported} tracks to XML."
    if result.skipped_streaming:
        message += f" Skipped {result.skipped_streaming} streaming tracks (no local file)."
    return {
        "status": "success",
        "message": message,
        "path": result.path,
        "exported": result.exported,
        "skipped_streaming": result.skipped_streaming,
        "playlist": result.playlist,
        "playlists": result.playlists,
    }


@app.post("/api/rekordbox/import", dependencies=[Depends(require_session)])
async def rbx_import(r: RbxImportReq):
    """Add/update library tracks from a Rekordbox XML file, matched by path.

    ``status`` is ``success`` only without failed tracks, ``partial`` when some failed,
    ``error`` when all did; ``details.errors`` names each failed track. It said success
    for an import that changed nothing and failed every track.
    """
    await asyncio.to_thread(_reject_while_rekordbox_runs, "importing tracks")
    try:
        if not os.path.exists(r.xml_path):
            raise HTTPException(404, "XML file not found")

        results = RekordboxBridge.import_library(r.xml_path)
        failed = len(results["errors"])
        done = results["added"] + results["updated"] + results["unchanged"]
        message = (
            f"Import complete: {results['added']} added, {results['updated']} updated, "
            f"{results['unchanged']} unchanged"
        )
        if failed:
            message += f", {failed} failed (first: {results['errors'][0]})"
        return {
            "status": "success" if not failed else ("partial" if done else "error"),
            "message": message + ".",
            "details": results,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Rekordbox import failed: {e}")
        raise HTTPException(500, safe_error_message(e))


@app.post("/api/library/smart-playlists", dependencies=[Depends(require_session)])
def gen_smart(r: SmartPlReq):
    """Rebuild the "By Label" auto-playlists.

    Artist playlists are NOT written here any more — the Artist Hub projection
    (`POST /api/artists/projection/sync`) owns the `Artists` folder. The response
    carries `legacy_by_artist` while the retired generator's folder is still in
    the library, so the UI can say so instead of pretending it is gone.
    """
    _reject_while_rekordbox_runs("changing playlists")
    report = LibraryTools.generate_smart_playlists(r.artist_threshold, r.label_threshold)
    return {"status": "success" if report.get("ok") else "error", **report}


class PathRequest(BaseModel):
    """Generic single-path body used by every endpoint that needs to point at
    a filesystem location (scan-folder, folder-watcher add/remove, etc.)."""

    path: str


class ImportPathsReq(BaseModel):
    """Drag-drop import body. `paths` is mixed files + directories; the
    optional `group_into_playlist` + `playlist_name` group every imported
    track into a single playlist (defaults to the dropped folder's name)."""

    paths: list[str]
    group_into_playlist: bool = False
    playlist_name: str | None = None
    # Import panel "Convert on import" (None = import the files as they are).
    convert: import_convert.ImportConvertOptions | None = None


@app.post("/api/library/scan-folder", dependencies=[Depends(require_session)])
async def scan_folder(r: PathRequest):
    """
    Trigger an import scan of a specific directory.
    Walks the folder recursively and imports any audio files not yet in the library.
    Long-running — runs in a background thread via BackgroundTasks.
    """
    await asyncio.to_thread(_reject_while_rekordbox_runs, "importing tracks")
    path_str = r.path.strip()
    if not path_str:
        raise HTTPException(status_code=400, detail="'path' is required.")

    scan_path = Path(path_str)
    if not scan_path.exists() or not scan_path.is_dir():
        raise HTTPException(status_code=404, detail=f"Directory not found: {path_str}")
    _require_open_library()

    from . import import_tracker

    def _scan():
        _resolve_cached.cache_clear()
        imported = 0
        skipped = 0
        for audio_file in scan_path.rglob("*"):
            if not audio_file.is_file() or not folder_watcher.is_importable(
                audio_file, dropped=scan_path
            ):
                continue
            try:
                if _is_known_audio_path(audio_file) or import_convert.converted_in_library(
                    audio_file, _converted_lookup
                ):
                    skipped += 1
                    continue
                result = import_tracker.run(audio_file, "scan-folder", ImportManager.process_import)
                if result:
                    imported += 1
                else:
                    skipped += 1
            except Exception as exc:
                logger.warning("[Scan] Skipped %s: %s", audio_file.name, exc)
                skipped += 1
        logger.info(
            "[Scan] Folder scan complete: path=%s imported=%d skipped=%d",
            path_str,
            imported,
            skipped,
        )

    thread = threading.Thread(target=_scan, daemon=True, name=f"scan-{scan_path.name}")
    thread.start()
    return {"status": "ok", "data": {"message": f"Scanning {path_str} in background…"}}


@app.post("/api/library/import-paths", dependencies=[Depends(require_session)])
async def import_paths(r: ImportPathsReq):
    """
    Import a mixed list of absolute filesystem paths (files OR directories).
    Used by drag-drop in the desktop app, where the OS hands us full paths
    instead of upload-able File blobs. Dedup via _is_known_audio_path.

    Optional body fields:
      group_into_playlist: bool — if true, every audio file (incl. duplicates
                                  already in the library) is gathered into a
                                  single playlist named after the source folder
                                  (or `playlist_name` if given). Each track is in
                                  it before its task ends.
      playlist_name: str        — explicit playlist name override.
    """
    await asyncio.to_thread(_reject_while_rekordbox_runs, "importing tracks")
    _require_open_library()
    raw = r.paths
    if not raw:
        raise HTTPException(status_code=400, detail="'paths' must be a non-empty list")
    job = (
        await asyncio.to_thread(
            import_convert.prepare,
            r.convert,
            SettingsManager.load(),
            _validate_export_dir,
            db.import_refusal,
        )
        if r.convert
        else None
    )

    group_into_playlist = r.group_into_playlist
    explicit_pl_name = (r.playlist_name or "").strip()

    targets: list[Path] = []
    queued_dirs = 0
    queued_files = 0
    for entry in raw:
        if not isinstance(entry, str) or not entry.strip():
            continue
        try:
            p = Path(entry).expanduser()
        except Exception:
            continue
        if not p.exists():
            continue
        if p.is_dir():
            targets.append(p)
            queued_dirs += 1
        elif p.is_file() and p.suffix.lower() in folder_watcher.AUDIO_EXTENSIONS:
            targets.append(p)
            queued_files += 1

    if not targets:
        return {
            "status": "ok",
            "queued_dirs": 0,
            "queued_files": 0,
            "message": "No importable paths.",
        }

    from . import import_tracker

    counters = {"imported": 0, "skipped": 0, "linked": 0}

    # ── Phase 1: enumerate and register tasks UPFRONT ─────────────────────
    queued: list[tuple[Path, str]] = []  # (path, task_id)
    folder_for_pl: Path | None = None
    for t in targets:
        try:
            if t.is_dir():
                if folder_for_pl is None:
                    folder_for_pl = t
                for f in t.rglob("*"):
                    if f.is_file() and folder_watcher.is_importable(f, dropped=t):
                        tid = import_tracker.register(str(f), source="drag-drop")
                        queued.append((f, tid))
            elif t.is_file():
                tid = import_tracker.register(str(t), source="drag-drop")
                queued.append((t, tid))
        except Exception as exc:
            logger.warning("[Drop] Scan failed for %s: %s", t, exc)
    logger.info("[Drop] queued %d files for import (group=%s)", len(queued), group_into_playlist)

    # Determine playlist name once. Empty → fall through to per-file 'Import' default.
    playlist_name = ""
    if group_into_playlist:
        if explicit_pl_name:
            playlist_name = explicit_pl_name
        elif folder_for_pl is not None:
            playlist_name = folder_for_pl.name
    target: dict[str, str] = {}  # {"pid": id} once the playlist is found or created
    members: set[str] = set()  # track ids already in it

    def _find_or_create_playlist() -> str | None:
        """Id of the normal playlist called ``playlist_name``; created when there is none.

        Never a folder or a smart list of that name: entries written there are shown
        nowhere. One at the top level wins over one inside a folder.
        """
        with db_lock():  # a second drop of the same folder must not create it again
            named = [
                p
                for p in db.playlists
                if p.get("Name") == playlist_name and str(p.get("Type")) == "1"
            ]
            top = [p for p in named if str(p.get("ParentID")).upper() == "ROOT"]
            node = next(iter(top or named), None) or db.create_playlist(playlist_name, "ROOT")
        return str(node["ID"]) if node else None

    def _link_to_playlist(local_id: str | None) -> None:
        """Put one track into the playlist of this import. Never fails the import itself."""
        if not local_id or not playlist_name:
            return
        try:
            if "pid" not in target:
                pid = _find_or_create_playlist()
                if pid is None:
                    logger.warning("[Drop] Could not create playlist '%s'", playlist_name)
                    return
                target["pid"] = pid
                members.update(db.get_playlist_track_ids(pid))
            if local_id in members:
                return
            if db.add_track_to_playlist(target["pid"], local_id):
                members.add(local_id)
                counters["linked"] += 1
            else:
                logger.warning("[Drop] Track %s not added to '%s'", local_id, playlist_name)
        except BaseException as exc:  # an rbox (pyo3) panic is no Exception
            logger.warning("[Drop] Adding %s to '%s' failed: %s", local_id, playlist_name, exc)

    def _process_one(f: Path, tid: str) -> None:
        local_id: str | None = None
        known = _known_import_path(f, job)
        if known is not None:
            local_id = _track_id_for_path(known)
            _link_to_playlist(local_id)
            import_tracker.update(
                tid,
                status="Skipped",
                progress=100,
                error="Already in library" + (f" as {known.name}" if known != f else ""),
                local_track_id=local_id,
            )
            counters["skipped"] += 1
            return
        threading.current_thread()._lms_import_tid = tid  # type: ignore[attr-defined]  # deliberate per-thread tag; threading.Thread has no slot for it
        try:
            result = _import_one(f, tid, job, progress=20)
            import_tracker.update(tid, status="Importing", progress=60)
            local_id_raw, analysis = result if isinstance(result, tuple) else (result, {})
            local_id = str(local_id_raw) if local_id_raw else None
            _link_to_playlist(local_id)  # first: the views read the lists again on "Completed"
            import_tracker.update(
                tid,
                status="Completed",
                progress=100,
                local_track_id=local_id,
                bpm=analysis.get("bpm") if isinstance(analysis, dict) else None,
                key=analysis.get("key") if isinstance(analysis, dict) else None,
            )
            counters["imported"] += 1
        except Exception as exc:
            logger.warning("[Drop] Import failed for %s: %s", f, exc)
            import_tracker.update(tid, status="Failed", progress=100, error=str(exc))
            counters["skipped"] += 1
        finally:
            with contextlib.suppress(AttributeError):
                del threading.current_thread()._lms_import_tid  # type: ignore[attr-defined]  # deliberate per-thread tag; threading.Thread has no slot for it

    def _run():
        _resolve_cached.cache_clear()
        for f, tid in queued:
            try:
                _process_one(f, tid)
            except Exception as exc:
                logger.warning("[Drop] worker error for %s: %s", f, exc)
        logger.info(
            "[Drop] import-paths complete: imported=%d skipped=%d linked=%d playlist=%r",
            counters["imported"],
            counters["skipped"],
            counters["linked"],
            playlist_name,
        )

    threading.Thread(target=_run, daemon=True, name="drop-import").start()
    pl_msg = f" → playlist '{playlist_name}'" if (group_into_playlist and playlist_name) else ""
    return {
        "status": "ok",
        "queued_dirs": queued_dirs,
        "queued_files": queued_files,
        "queued_total": len(queued),
        "playlist_name": playlist_name,
        "group_into_playlist": group_into_playlist,
        "message": f"Queued {len(queued)} audio file(s) for import (from {queued_dirs} folder(s), {queued_files} loose file(s)){pl_msg}",
    }


@app.get("/api/import/tasks")
def get_import_tasks():
    """Live status of every local-file import (drag-drop / folder browse)."""
    from . import import_tracker

    return import_tracker.get_all()


@app.post("/api/import/tasks/clear", dependencies=[Depends(require_session)])
def clear_import_tasks():
    """Drop all completed/failed/skipped tasks from the tracker."""
    from . import import_tracker

    return {"removed": import_tracker.clear_finished()}


@app.get("/api/import/options", dependencies=[Depends(require_session)])
def get_import_options() -> dict[str, Any]:
    """Convert-on-import targets (encoder availability, sample rates) + backup folder."""
    return import_convert.options_payload(
        SettingsManager.load(), _validate_export_dir, _format_refusal
    )


class ImportBackupDirReq(BaseModel):
    path: str = ""  # "" = default folder


@app.post("/api/import/backup-dir", dependencies=[Depends(require_session)])
def set_import_backup_dir(r: ImportBackupDirReq) -> dict[str, Any]:
    """Store the 'Backup originals' folder; refused like a bad export folder."""
    value = import_convert.validate_backup_dir(r.path, _validate_export_dir)
    s = SettingsManager.load()
    s[import_convert.SETTINGS_KEY] = value
    SettingsManager.save(s)
    return import_convert.options_payload(s, _validate_export_dir, _format_refusal)


@app.get("/api/artwork")
async def get_artwork(path: str):
    """
    Serves artwork image from absolute path or Rekordbox relative path.

    Path rules (share / covers jail, image types): `library_artwork.resolve_artwork_path`,
    shared with the USB export so the stick shows the same cover.
    """
    try:
        file_path = resolve_artwork_path(path)
    except ArtworkPathError as exc:
        if exc.status == 403:
            logger.warning("SECURITY: Blocked access to non-artwork path: %s", path)
        raise HTTPException(status_code=exc.status, detail=exc.detail) from None
    return FileResponse(file_path)


@app.get("/api/playlist/{pid}/tracks")
def get_ptracks(pid: str, light: bool = True) -> Response:
    """Playlist rows, light unless ``light=false``, encoded off the event loop.

    An unknown id answers 404, a failed read 500; ``[]`` instead of both without an open
    library or during a load.
    """
    loading = db.loading
    try:
        tracks = []
        raw_tracks = db.read_playlist_tracks(pid)
        logger.info(f"Fetching tracks for playlist {pid}. Found: {len(raw_tracks)}")
        for t in raw_tracks:
            d = _light_track(t) if light else dict(t)
            # Ensure lowercase 'id' exists for frontend compatibility
            if "id" not in d and "ID" in d:
                d["id"] = d["ID"]
            # Fix Artist field for frontend
            d["ArtistName"] = d.get("Artist") or "Unknown Artist"
            p = Path(d.get("path", ""))
            d["filename"] = urllib.parse.quote(p.name)
            tracks.append(d)
        return Response(content=_encode_track_list(tracks), media_type="application/json")
    except Exception as e:
        logger.error(f"Failed to fetch tracks for playlist {pid}: {e}")
        return _failed_list("playlist", e, loading)


@app.get("/api/projects")
def list_projects():
    prj_dir = Path("PRJ")
    if not prj_dir.exists():
        return []
    projects = []
    for f in prj_dir.glob("*.prj"):
        projects.append({"name": f.stem, "path": str(f)})
    return projects


@app.post("/api/projects/save", dependencies=[Depends(require_session)])
def save_project(r: ProjectReq):
    try:
        ProjectManager.save_project(r.name, r.data)
        return {"status": "success"}
    except Exception as e:
        raise HTTPException(500, str(e))


@app.get("/api/projects/{name}")
def load_project_endpoint(name: str):
    try:
        data = ProjectManager.load_project(name)
        return data
    except FileNotFoundError:
        raise HTTPException(404, "Project not found")
    except Exception as e:
        logger.error(f"Project load error: {e}")
        raise HTTPException(500, safe_error_message(e))


@app.post("/api/artist/soundcloud", dependencies=[Depends(require_session)])
def set_sc(r: ScReq):
    """Legacy name-keyed bind — kept working, now writing to the real store.

    Superseded by `POST /api/artists/{collection_id}/link`, which is what the hub calls.
    This shim exists because the route used to return a fake `{"status": "saved"}` with
    its storage call commented out; anything still pointing here now resolves the name to
    a stable `collection_id` and takes the same path, so no caller gets a lie back.
    """
    name = (r.artist_name or "").strip()
    if not name:
        raise HTTPException(400, "artist_name is required")
    collection_id = artist_schema.create_collection(name, artist_schema.KIND_ARTIST)
    return artist_link_soundcloud(collection_id, ArtistLinkReq(url_or_permalink=r.link))


class SliceReq(BaseModel):
    source_path: str
    start: float
    end: float


@app.post("/api/audio/slice", dependencies=[Depends(require_session)])
async def slice_endpoint(r: SliceReq):
    try:
        # SECURITY: Validate source path
        validate_audio_path(r.source_path)
        path = await asyncio.to_thread(AudioEngine.slice_audio, r.source_path, r.start, r.end)
        filename = os.path.basename(path)
        return {"filename": filename, "url": f"/exports/{filename}"}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Slice endpoint error: {e}")
        raise HTTPException(500, safe_error_message(e))


@app.post("/api/audio/render", dependencies=[Depends(require_session)])
async def render(r: ExportRequest):
    """Render an edit to ``exports/`` and add the file to the library.

    An existing file is never replaced: ``filename`` is the real name, "Edit (2).mp3" when
    "Edit.mp3" was taken. Cuts with ``timeline_start``, ``duration`` or ``gain``, or a
    ``volume`` list, are mixed on a timeline; without any of them they are joined in order.
    ``track_id`` is null when no library row was written; ``library_note`` then says why.
    The file is there either way.
    """
    await asyncio.to_thread(_reject_while_rekordbox_runs, "exporting edits")

    def _row_refusal() -> str | None:
        if _rekordbox_blocks_writes():
            return "Rekordbox was started during the export."
        return None

    try:
        # SECURITY: Validate source path
        validate_audio_path(r.source_path)
        # SECURITY: every cut may carry its own `src`, which AudioEngine feeds
        # straight to ffmpeg (app/services.py:251 and :281 read
        # `c.get("src", source_path)` behind nothing but os.path.exists).
        # Validating only source_path left the whole sandbox bypassable by
        # putting an arbitrary path in a cut — any readable file could be
        # rendered into an output the caller then downloads.
        cuts = [c.model_dump(exclude_unset=True) for c in r.cuts]
        for cut in cuts:
            cut_src = cut.get("src")
            if cut_src:
                validate_audio_path(str(cut_src))
        try:
            plan = timeline_render.build_plan(
                cuts, [v.model_dump() for v in r.volume], r.source_path
            )
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        # SECURITY: Sanitize output name
        safe_name = Path(r.output_name).name  # Strip any path components
        if not safe_name.endswith((".wav", ".mp3", ".flac")):
            safe_name += ".wav"

        edit = await asyncio.to_thread(
            AudioEngine.render_segment,
            r.source_path,
            cuts,
            safe_name,
            r.fade_in,
            r.fade_out,
            row_refusal=_row_refusal,
            plan=plan,
        )
        name = edit.filename or safe_name
        return {
            "status": "success",
            "track_id": edit.track_id,
            "library_note": safe_error_message_str(edit.library_note)
            if edit.library_note
            else None,
            "filename": name,
            "download_url": f"/exports/{urllib.parse.quote(name)}",
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Render failed: {e}")
        raise HTTPException(500, safe_error_message(e))


def _known_import_path(path: Path, job: import_convert.ImportConvertJob | None) -> Path | None:
    """``path`` when the library has it, else the file an earlier convert on import made
    of this very file (recorded, a shared name is no proof): dropping a folder again must
    not convert the originals left there once more."""
    if _is_known_audio_path(path):
        return path
    if job is None:
        return None
    return import_convert.converted_before(path, job.options.target, _converted_lookup)


def _import_one(
    path: Path, task_id: str, job: import_convert.ImportConvertJob | None, progress: int
) -> Any:
    """``ImportManager.process_import(path)``; converted first when the import panel
    asked for it (``job``). Tracker stages: Converting -> Analyzing."""
    from . import import_tracker

    path = path.absolute()  # an upload sits in "./music": task, note and backup list name files

    def _analyse(p: Path) -> Any:
        import_tracker.update(task_id, status="Analyzing", progress=progress)
        if p == path:
            return ImportManager.process_import(p)
        return ImportManager.process_import(p, tag_backup=False)  # the app's own new file

    if job is None:
        return _analyse(path)
    import_tracker.update(task_id, status="Converting", progress=max(progress - 10, 5))
    conv = import_convert.convert_and_import(path, job, _analyse, _is_known_audio_path)
    import_tracker.update(
        task_id,
        converted_path=str(conv.path) if conv.converted else None,
        backup_path=str(conv.backup) if conv.backup else None,
        note=conv.note or None,
    )
    return conv.imported


def _run_import_analysis(
    dest: Path, track_task_id: str, job: import_convert.ImportConvertJob | None = None
) -> None:
    """Worker: heavy analysis pipeline for one uploaded file. Runs in a daemon
    thread; reports progress + final status into the import_tracker so the
    frontend can pick it up via /api/import/tasks."""
    from . import import_tracker

    threading.current_thread()._lms_import_tid = track_task_id  # type: ignore[attr-defined]  # deliberate per-thread tag; threading.Thread has no slot for it
    try:
        tid, analysis = _import_one(dest, track_task_id, job, progress=30)
        import_tracker.update(
            track_task_id,
            status="Completed",
            progress=100,
            local_track_id=str(tid) if tid else None,
            bpm=(analysis or {}).get("bpm"),
            key=(analysis or {}).get("key"),
            total_time=(analysis or {}).get("totalTime"),
        )
    except Exception as exc:
        logger.error(f"Background import failed for {dest}: {exc}")
        import_tracker.update(track_task_id, status="Failed", progress=100, error=str(exc))
    finally:
        with contextlib.suppress(AttributeError):
            del threading.current_thread()._lms_import_tid  # type: ignore[attr-defined]  # deliberate per-thread tag; threading.Thread has no slot for it


@app.post("/api/audio/import", dependencies=[Depends(require_session)])
def import_audio(
    files: list[UploadFile] = File(...),
    wait: bool = False,
    convert: str | None = Form(None),
):
    """Batch audio upload + analysis + library insertion.

    Default (wait=False, async):
        Validates every file, copies it to MUSIC_DIR, registers a tracker
        task, and spawns a daemon thread to run the analysis pipeline.
        Returns immediately with [{filename, task_id, status: "Queued"}]
        per file. Frontend polls /api/import/tasks for completion.

    Synchronous (wait=true): kept for CLI / test usage — blocks until every
        file has been analysed and returns the full result objects.

    ``convert``: JSON of the import panel's "Convert on import" block
    (``import_convert.ImportConvertOptions``); the uploaded copy is converted first.
    """
    _reject_while_rekordbox_runs("importing tracks")
    _require_open_library()
    from . import import_tracker

    job = None
    if convert:
        try:
            options = import_convert.ImportConvertOptions.model_validate_json(convert)
        except ValueError as e:
            raise HTTPException(422, f"convert: {e}") from e
        job = import_convert.prepare(
            options, SettingsManager.load(), _validate_export_dir, db.import_refusal, upload=True
        )

    results = []
    for file in files:
        track_task_id = None
        try:
            # SECURITY: Validate file extension
            if (
                not file.filename
                or Path(file.filename).suffix.lower() not in ALLOWED_AUDIO_EXTENSIONS
            ):
                results.append(
                    {
                        "filename": file.filename or "unknown",
                        "status": "error",
                        "message": "File type not allowed",
                    }
                )
                continue

            # SECURITY: Use only the basename to prevent path traversal
            safe_filename = Path(file.filename).name
            dest = MUSIC_DIR / safe_filename
            if dest.exists():
                stem = safe_filename.rsplit(".", 1)[0]
                ext = safe_filename.rsplit(".", 1)[-1]
                dest = MUSIC_DIR / f"{stem}_{int(time.time())}.{ext}"

            track_task_id = import_tracker.register(str(dest), source="upload")
            import_tracker.update(track_task_id, status="Uploading", progress=10)

            with open(dest, "wb") as f:
                shutil.copyfileobj(file.file, f)

            import_tracker.update(track_task_id, status="Queued", progress=20)

            if wait:
                # Synchronous path — preserve the legacy response shape so any
                # CLI / test that still expects {id, bpm, totalTime} keeps working.
                threading.current_thread()._lms_import_tid = track_task_id  # type: ignore[attr-defined]  # deliberate per-thread tag; threading.Thread has no slot for it
                try:
                    tid, analysis = _import_one(dest, track_task_id, job, progress=30)
                finally:
                    with contextlib.suppress(AttributeError):
                        del threading.current_thread()._lms_import_tid  # type: ignore[attr-defined]  # deliberate per-thread tag; threading.Thread has no slot for it

                import_tracker.update(
                    track_task_id,
                    status="Completed",
                    progress=100,
                    local_track_id=str(tid) if tid else None,
                    bpm=(analysis or {}).get("bpm"),
                    key=(analysis or {}).get("key"),
                )
                results.append(
                    {
                        "filename": file.filename,
                        "task_id": track_task_id,
                        "status": "success",
                        "id": tid,
                        "bpm": analysis.get("bpm"),
                        "totalTime": analysis.get("totalTime"),
                    }
                )
            else:
                # Async path — kick off the heavy work in a daemon thread and
                # return the task_id so the frontend can poll /api/import/tasks.
                threading.Thread(
                    target=_run_import_analysis,
                    args=(dest, track_task_id, job),
                    daemon=True,
                    name=f"import-{track_task_id}",
                ).start()
                results.append(
                    {
                        "filename": file.filename,
                        "task_id": track_task_id,
                        "status": "Queued",
                    }
                )
        except Exception as e:
            logger.error(f"Import failed for {file.filename}: {e}")
            if track_task_id:
                import_tracker.update(track_task_id, status="Failed", progress=100, error=str(e))
            results.append(
                {
                    "filename": file.filename,
                    "task_id": track_task_id,
                    "status": "error",
                    "message": safe_error_message(e),
                }
            )
    return results


@app.get("/api/settings")
def get_s():
    s = SettingsManager.load()
    s["active_db_path"] = "XML Mode"
    return s


@app.post("/api/settings", dependencies=[Depends(require_session)])
def save_s(s: SetReq):
    # Merge declared fields + any extras the frontend passes through.
    payload = s.model_dump()
    extras = getattr(s, "model_extra", None) or {}
    payload.update(extras)
    SettingsManager.save(payload)
    db.refresh_metadata()

    # Bring the live folder watcher in sync with the saved scan_folders list
    # so toggling a folder in the UI takes effect immediately.
    watcher = folder_watcher.get_watcher()
    if watcher is not None:
        try:
            watcher.reconcile(payload.get("scan_folders") or [])
        except Exception as exc:
            logger.warning("FolderWatcher reconcile failed: %s", exc)

    return {"status": "saved"}


# --- Folder Watcher ---------------------------------------------------------
# Live auto-import: configured via settings.scan_folders. These endpoints let
# the UI inspect / toggle individual folders without a full settings round-trip.


@functools.lru_cache(maxsize=200_000)
def _resolve_cached(p: str) -> str:
    """``str(Path(p).resolve())``, memoised; the raw string if it cannot resolve.

    The dedup helpers below compare one file against every library path, and
    an import batch calls them per file: 30 dropped files over 2,000 tracks
    were ~75k ``resolve()`` calls. ``_scan`` / ``_run`` clear the memo at batch
    start, so each batch sees current on-disk names (a re-plugged drive).
    """
    try:
        return str(Path(p).resolve())
    except (OSError, ValueError, RuntimeError):
        return p


# The helpers read the LIVE db.tracks on every call, never a per-batch
# snapshot: a track another writer adds mid-batch (folder watcher, an
# overlapping scan) must still count as known, or it is imported twice.
def _track_paths_snapshot() -> set[str]:
    """Resolved-path set of every track currently in the library."""
    paths: set[str] = set()
    for t in getattr(db, "tracks", {}).values():
        p = t.get("path") if isinstance(t, dict) else None
        if not p:
            continue
        paths.add(_resolve_cached(str(p)))
    return paths


def _track_id_for_path(path: Path) -> str | None:
    """Return existing track-id for a given filesystem path, or None.

    First match wins when two tracks share a resolved path.
    """
    target = _resolve_cached(str(path))
    for tid, t in getattr(db, "tracks", {}).items():
        p = t.get("path") if isinstance(t, dict) else None
        if p and _resolve_cached(str(p)) == target:
            return str(tid)
    return None


def _is_known_audio_path(path: Path) -> bool:
    return _resolve_cached(str(path)) in _track_paths_snapshot()


def _path_of_track(track_id: str) -> Path | None:
    t = getattr(db, "tracks", {}).get(track_id)
    p = t.get("path") if isinstance(t, dict) else None
    return Path(p) if p else None


_converted_lookup = import_convert.LibraryLookup(path_of=_path_of_track, id_of=_track_id_for_path)


@app.get("/api/library/folder-watcher/status")
def folder_watcher_status():
    watcher = folder_watcher.get_watcher()
    if watcher is None:
        return {"running": False, "folders": [], "pending_imports": 0, "waiting_for_library": 0}
    return watcher.status()


@app.post("/api/library/folder-watcher/add", dependencies=[Depends(require_session)])
def folder_watcher_add(r: PathRequest):
    path = r.path.strip()
    if not path:
        raise HTTPException(status_code=400, detail="'path' is required.")
    if not Path(path).is_dir():
        raise HTTPException(status_code=404, detail=f"Directory not found: {path}")

    cfg = SettingsManager.load()
    folders = list(cfg.get("scan_folders") or [])
    norm = str(Path(path).expanduser().resolve())
    if norm not in folders:
        folders.append(norm)
        cfg["scan_folders"] = folders
        SettingsManager.save(cfg)

    watcher = folder_watcher.get_watcher()
    if watcher is None:
        raise HTTPException(status_code=503, detail="Folder watcher not initialised.")
    ok = watcher.add(norm)
    return {"status": "ok" if ok else "error", "folders": folders}


@app.post("/api/library/folder-watcher/remove", dependencies=[Depends(require_session)])
def folder_watcher_remove(r: PathRequest):
    path = r.path.strip()
    if not path:
        raise HTTPException(status_code=400, detail="'path' is required.")

    norm = str(Path(path).expanduser().resolve())
    cfg = SettingsManager.load()
    folders = [f for f in (cfg.get("scan_folders") or []) if f not in (path, norm)]
    cfg["scan_folders"] = folders
    SettingsManager.save(cfg)

    watcher = folder_watcher.get_watcher()
    if watcher is not None:
        watcher.remove(norm)
        # Also try the raw input in case it was stored unnormalised.
        watcher.remove(path)
    return {"status": "ok", "folders": folders}


# --- GRACEFUL SHUTDOWN ---
_shutdown_event = threading.Event()


def _flush_pending_db_saves() -> None:
    """Write coalesced XML-library saves before an exit that skips atexit.

    os._exit / os.execv bypass atexit, where app.database registers its flush
    of debounced XML writes. No-op on a database.py without coalescing; never
    raises (its lock wait is bounded) so shutdown always proceeds.
    """
    from . import database as _database

    flush = getattr(_database, "flush_pending_saves", None)
    if not callable(flush):
        return
    try:
        if flush() is False:
            logger.warning("Shutdown: some pending library saves could not be written")
    except Exception as exc:
        logger.warning("Shutdown: flushing pending library saves failed: %s", exc)


def _graceful_shutdown():
    """Performs cleanup before shutting down the backend."""
    logger.info("Graceful shutdown initiated...")
    _shutdown_event.set()
    try:
        folder_watcher.shutdown_watcher()
    except Exception as exc:
        logger.warning("FolderWatcher shutdown error: %s", exc)
    # Give time for pending requests to complete
    time.sleep(0.5)
    _flush_pending_db_saves()
    # os._exit skips the executors' teardown: end the pool workers here, or the
    # PyInstaller bootloader finds its temp dir still locked when it cleans up.
    ended = terminate_worker_processes()
    logger.info("Shutdown complete (%d worker process(es) ended).", ended)
    os._exit(0)


def _closed_library_reason() -> str | None:
    """Why no file can be imported into the XML library now (its file is not open), or None."""
    return db.import_refusal("") if getattr(db, "mode", None) == "xml" else None


def _format_refusal(path: str | Path) -> str | None:
    """Why the library can never hold a file like ``path``. A closed library passes."""
    return None if _closed_library_reason() else db.import_refusal(path)


def _require_open_library() -> None:
    """409 before an import starts that could only fail for every file."""
    reason = _closed_library_reason()
    if reason:
        raise LibraryNotOpen(reason)


def _import_waiting_files() -> None:
    """A library was opened: the folder watcher imports what it found before that."""
    watcher = folder_watcher.get_watcher()
    if watcher is not None:
        watcher.library_opened()


def _load_library_at_start() -> None:
    db.load_library()
    _import_waiting_files()  # a load over the time limit ends after the watcher has started


def _start_folder_watcher() -> None:
    """Auto-import audio files dropped into user-configured folders. Each import is a
    task in the import tracker, so the UI shows it and the Library view lists the track."""
    from . import import_refusals, import_tracker

    def _import(path: Path) -> Any:
        return import_tracker.run(path, "watch-folder", ImportManager.process_import)

    def _is_known(path: Path) -> bool:
        # is_converting first: once it says no, the row and the record are written.
        return (
            import_convert.is_converting(path)
            or _is_known_audio_path(path)
            or import_convert.converted_in_library(path, _converted_lookup) is not None
            or import_refusals.still_refused(path, _format_refusal)
        )

    try:
        watcher = folder_watcher.init_watcher(
            import_callback=lambda p: import_refusals.attempt(p, _import, _format_refusal),
            is_known_callback=_is_known,
            library_closed_callback=lambda: _closed_library_reason() is not None,
        )
        cfg = SettingsManager.load()
        scan_folders = cfg.get("scan_folders") or []
        if scan_folders:
            watcher.start(scan_folders)
            logger.info("FolderWatcher started for %d folder(s).", len(scan_folders))
        else:
            logger.info("FolderWatcher initialised — no folders configured.")
    except Exception as e:
        logger.error(f"FolderWatcher startup failed: {e}", exc_info=True)


async def _on_startup():
    logger.info("Backend started. Binding to 127.0.0.1:8000 only.")

    # Initialize download registry (creates SQLite DB if not exists)
    try:
        download_registry.init_registry()
    except Exception as _e:
        logger.error("[startup] download_registry.init_registry() failed: %s", _e)

    # State Recovery: purge orphaned temp files from previous hard crashes
    import glob
    import tempfile

    tmp_base = tempfile.gettempdir()
    for stale_file in glob.glob(str(Path(tmp_base) / "rbpro_sc_*")):
        try:
            os.remove(stale_file)
            logger.info("Purged stale download temp: %s", stale_file)
        except OSError:
            pass

    stale_beats = await asyncio.to_thread(analysis_pool.purge_stale_beat_files)
    stale_slices = await asyncio.to_thread(AudioEngine.purge_stale_slices)
    if stale_beats or stale_slices:
        logger.info("Purged %d beat temp and %d preview slices", stale_beats, stale_slices)

    for stale_file in MUSIC_DIR.glob("*.tmp"):
        with contextlib.suppress(OSError):
            os.remove(stale_file)

    # Req 29: Timeout Handling - Prevent infinite hangs on DB locks during boot
    try:
        logger.info("Auto-loading library with 30s timeout...")
        await asyncio.wait_for(asyncio.to_thread(_load_library_at_start), timeout=30.0)
    except asyncio.TimeoutError:
        logger.error("Library auto-load timed out after 30 seconds (Possible strict DB lock).")
    except Exception as e:
        logger.error(f"Failed to auto-load library on startup: {e}")

    _start_folder_watcher()

    # Artist background sync: a poll loop, not a job. `create_task` returns immediately
    # and the loop sleeps first, so nothing here delays boot; the pass itself is gated on
    # the opt-in setting (default off) and on the idle probes.
    global _artist_sync_task
    try:
        _artist_sync_task = asyncio.create_task(_artist_sync_scheduler())
        logger.info(
            "Artist background-sync poller started (every %.0fs, opt-in: %s).",
            ARTIST_SYNC_POLL_INTERVAL_S,
            artist_sync.SETTING_KEY,
        )
    except RuntimeError as exc:
        logger.warning("Artist background-sync poller not started: %s", exc)


async def _on_shutdown():
    global _artist_sync_task
    task = _artist_sync_task
    _artist_sync_task = None
    if task is not None and not task.done():
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task
    try:
        folder_watcher.shutdown_watcher()
    except Exception as exc:
        logger.warning("FolderWatcher shutdown error: %s", exc)


@app.post("/api/system/shutdown", dependencies=[Depends(require_session)])
@rate_limit(steady=5.0, burst=10, key_mode="both")
async def shutdown(request: Request):
    """Trigger sidecar shutdown. Gated by ``require_session`` Bearer."""
    threading.Thread(target=_graceful_shutdown, daemon=True).start()
    return {"message": "Shutting down..."}


# Set by the desktop app on every backend it starts (src-tauri/src/main.rs SUPERVISED_ENV).
SUPERVISED_ENV = "LMS_SUPERVISED"


def _restart_refusal() -> str | None:
    """Why this process must not re-exec itself; None when ``/api/system/restart`` may.

    A re-exec'd sidecar printed a token the Tauri supervisor never read (401 on every
    call), outlived the app on port 8000 and, frozen, re-entered the PyInstaller temp
    dir its bootloader was deleting (no rbox). The supervisor restarts it instead.
    """
    if os.environ.get(SUPERVISED_ENV):
        return (
            "The desktop app runs this backend. Restart it from the app: "
            "Settings > Network > Restart Backend Service."
        )
    if getattr(sys, "frozen", False):
        return "A standalone sidecar cannot restart itself. Start it again."
    return None


def _reexec_argv(windows: bool = os.name == "nt") -> list[str]:
    """argv that starts this interpreter again the way it was started.

    ``sys.argv[0]`` of ``python -m app.main`` is the file path, and running that file
    loses the package (its relative imports fail). Windows ``os.execv`` joins the
    arguments unquoted, so a path with a space would split.
    """
    import subprocess

    argv = [sys.executable, *sys.orig_argv[1:]]
    return [subprocess.list2cmdline([a]) for a in argv] if windows else argv


@app.post("/api/system/restart", dependencies=[Depends(require_session)])
@rate_limit(steady=5.0, burst=10, key_mode="both")
async def restart(request: Request):
    """Re-exec a dev backend (``python -m app.main``). Gated by ``require_session`` Bearer.

    409 under the desktop app, whose supervisor restarts the sidecar (Tauri command
    ``restart_backend``), and for a frozen sidecar running without one.
    """
    refusal = _restart_refusal()
    if refusal:
        raise HTTPException(status_code=409, detail=refusal)

    def restart_proc():
        logger.info("Restarting backend...")
        time.sleep(0.5)
        _flush_pending_db_saves()
        terminate_worker_processes()
        os.execv(sys.executable, _reexec_argv())

    threading.Thread(target=restart_proc, daemon=True).start()
    return {"message": "Restarting backend..."}


@app.post("/api/system/select_db", dependencies=[Depends(require_session)])
def select_db_dialog():
    return {"path": "XML Mode"}


class NewLibReq(BaseModel):
    path: str | None = None
    replace: bool = False


@app.post("/api/library/new", dependencies=[Depends(require_session)])
def create_new_lib(r: NewLibReq = Body(default=None)):
    """Start an empty XML library. 409 ``file_exists`` for a file with content unless ``replace``.

    With ``replace`` the old file is kept as a dated copy (``backup``) first.
    """
    path = r.path if r else None
    try:
        kept = db.create_new_library(path, replace=bool(r and r.replace))
        _import_waiting_files()
        return {
            "status": "success",
            "message": "New empty library created.",
            "backup": str(kept.absolute()) if kept else None,
            "path": str(db.xml_db.xml_path),
            "mode": db.mode,
        }
    except LibraryFileExists as e:
        logger.warning("POST /api/library/new refused: %s", e)
        return JSONResponse(
            status_code=409,
            content={
                "status": "error",
                "reason": "file_exists",
                "message": str(e),
                "detail": str(e),
                "file": str(e.path.absolute()),
            },
        )
    except Exception as e:
        logger.error(f"Failed to create new library: {e}")
        return {"status": "error", "message": safe_error_message(e)}


@app.post("/api/debug/load_xml", dependencies=[Depends(require_session)])
def debug_load_xml():
    """Debug-only: force-load a hardcoded rekordbox.xml.

    SECURITY: Disabled unless LMS_ENABLE_DEBUG_ROUTES=1 in the environment.
    The route previously shipped in production builds with no gate — see
    docs/research/research/idea_security-api-auth-hardening.md.
    """
    if os.environ.get("LMS_ENABLE_DEBUG_ROUTES", "") != "1":
        raise HTTPException(status_code=404, detail="Not found")
    db.load_xml("rekordbox.xml")
    return {"status": "loaded", "tracks": len(db.tracks), "playlists": len(db.playlists)}


# ─── USB Management API ───────────────────────────────────────────────────────


class UsbProfileReq(BaseModel):
    device_id: str
    label: str | None = None
    drive: str | None = None
    type: str | None = "Collection"  # MainCollection, Collection, PartCollection, SetStick
    sync_mode: str | None = "full"  # full, playlists_only, metadata_only, selective
    sync_playlists: list[str] | None = []
    auto_sync: bool | None = False

    # Per-profile audio export settings (used during sync if conversion is needed)
    audio_format: str | None = "original"  # 'original' | 'mp3' | 'flac' | 'wav' | 'aac'
    audio_bitrate: str | None = "320"  # for lossy formats: '128', '192', '256', '320'
    audio_sample_rate: str | None = "44100"  # '44100' | '48000' | '96000'

    # Library type / sync direction (already used elsewhere — declared here so frontend can update)
    sync_direction: str | None = "pc_main"  # 'pc_main' | 'usb_main'
    sync_mirrored: bool | None = False
    sync_primary: str | None = None
    library_types: list[str] | None = None


class UsbSyncReq(BaseModel):
    device_id: str
    sync_type: str | None = "collection"  # collection, playlists, metadata
    playlist_ids: list[str] | None = []
    # Default to BOTH formats so Rekordbox auto-detects (exportLibrary.db) AND
    # older Rekordbox / manual XML import (rekordbox.xml) both work out of the box.
    library_types: list[str] | None = ["library_one", "library_legacy"]
    # sync_type=metadata only (app/usb_metadata_sync.py); None = PC is Main, every category.
    metadata_mode: str | None = None  # smart | manual
    metadata_main: str | None = None  # pc | usb (manual mode)
    metadata_categories: list[str] | None = None
    dry_run: bool | None = False  # metadata: plan only, nothing written


class UsbEjectReq(BaseModel):
    drive: str
    device_id: str | None = None  # the stick the user confirmed `drive` for


class UsbResetReq(BaseModel):
    device_id: str


class DupMergeReq(BaseModel):
    keep_id: str
    remove_ids: list[str]


@app.get("/api/usb/devices")
def usb_scan_devices():
    """Scan for connected USB devices."""
    return UsbDetector.scan()


@app.get("/api/usb/profiles")
def usb_get_profiles():
    """List all registered USB profiles (connected + disconnected)."""
    return UsbProfileManager.get_profiles()


@app.post("/api/usb/profiles", dependencies=[Depends(require_session)])
def usb_save_profile(r: UsbProfileReq):
    """Create or update a USB device profile.

    Partial update: only the fields the request sets overwrite a stored profile.
    Model defaults fill fields the stored profile lacks; a new profile gets all of them.
    The stored drive stays while the requested one may be an image copy.
    """
    stored = UsbProfileManager.get_profile(r.device_id) or {}
    changes = r.model_dump(exclude_unset=True)
    if "drive" in changes and UsbProfileManager.keeps_stored_drive(stored, changes["drive"]):
        del changes["drive"]
    profile = UsbProfileManager.save_profile({**r.model_dump(), **stored, **changes})
    return {"status": "success", "profile": profile}


@app.delete("/api/usb/profiles/{device_id}", dependencies=[Depends(require_session)])
def usb_delete_profile(device_id: str):
    """Delete a USB device profile."""
    if UsbProfileManager.delete_profile(device_id):
        return {"status": "success"}
    raise HTTPException(404, "Profile not found")


@app.get("/api/usb/{device_id}/contents")
def usb_get_contents(device_id: str):
    """Get the tracks currently existing on the referenced USB stick. 409: its id is not unique."""
    try:
        tracks = UsbProfileManager.get_usb_contents(device_id)
    except DuplicateStickIdError as e:
        raise HTTPException(409, str(e)) from None
    return {"status": "success", "tracks": tracks}


@app.get("/api/usb/diff/{device_id}")
def usb_get_diff(device_id: str):
    """Preview what would change in a sync operation."""
    profile = _get_or_create_profile(device_id)
    if not db.active_db:
        raise HTTPException(400, "No library loaded")
    db_path = getattr(db.active_db, "db_path", None) or getattr(db.active_db, "xml_path", None)
    engine = UsbSyncEngine(str(db_path), profile["drive"], profile.get("filesystem", ""))
    # The UI only runs playlist syncs (the profile's checked playlists), so the preview
    # compares the stick against those, not against the whole library.
    diff = engine.calculate_diff(profile.get("sync_playlists") or None)
    # Add space estimate: ~10MB avg per track to add
    avg_track_size = 10 * 1024 * 1024
    diff["space_estimate"] = diff["tracks"]["to_add"] * avg_track_size
    diff["drive_free"] = profile.get("free_space", 0)
    return diff


def _connected_profile(device_id: str) -> dict:
    """Stored profile on its live drive. 404 unknown profile, 409 stick absent or its id not unique."""
    try:
        profile = UsbProfileManager.resolve_connected(device_id)
    except (StickNotConnectedError, DuplicateStickIdError) as e:
        raise HTTPException(409, str(e)) from None
    if not profile:
        raise HTTPException(404, "Profile not found")
    return profile


def _live_stick(device_id: str) -> tuple[str, str]:
    """(drive, label) of a stick right now, with or without a profile. 409 absent or not unique."""
    if UsbProfileManager.get_profile(device_id):
        found = _connected_profile(device_id)
    else:
        try:
            found = UsbDetector.find_connected(device_id) or {}
        except DuplicateStickIdError as e:
            raise HTTPException(409, str(e)) from None
    label = found.get("label") or device_id
    if not found.get("drive"):
        raise HTTPException(409, str(StickNotConnectedError(label)))
    return found["drive"], label


def _require_stick_root(device_id: str | None, root: Path, xml_path: str = "") -> None:
    """409 unless `root` is where this stick is mounted now; 400 for an XML outside `root`.

    Without a `device_id` only the XML path is checked.
    """
    if device_id:
        drive, label = _live_stick(device_id)
        if not is_root_of(drive, root):
            logger.warning("[USB] %s is on %s, not on %s: refused", device_id, drive, root)
            raise HTTPException(409, str(StickNotConnectedError(label)))
    if xml_path and not Path(xml_path).resolve().is_relative_to(root.resolve()):
        raise HTTPException(400, "The XML file is not on this stick. Nothing was changed.")


def _get_or_create_profile(device_id: str) -> dict:
    """Like `_connected_profile`, but a connected stick without a profile gets one."""
    if UsbProfileManager.get_profile(device_id):
        return _connected_profile(device_id)
    try:
        dev = UsbDetector.find_connected(device_id)
    except DuplicateStickIdError as e:
        raise HTTPException(409, str(e)) from None
    if not dev:
        raise HTTPException(404, "Device not connected — cannot create profile")
    return UsbProfileManager.save_profile(
        {
            "device_id": device_id,
            "label": dev.get("label", "USB Drive"),
            "drive": dev["drive"],
            "filesystem": dev.get("filesystem", ""),
        }
    )


@app.post("/api/usb/sync", dependencies=[Depends(require_session)])
def usb_sync(r: UsbSyncReq):
    """Sync a specific USB device — works in both Live and XML modes.

    sync_type=metadata: 400 for an unknown mode / main / category, 409 while Rekordbox
    runs and the plan would write stick values into master.db (nothing written then).
    """
    metadata_options = None
    if r.sync_type == "metadata":
        from .usb_metadata_sync import OptionsError, SyncOptions

        try:
            metadata_options = SyncOptions.parse(
                r.metadata_mode, r.metadata_main, r.metadata_categories, r.dry_run
            )
        except OptionsError as e:
            raise HTTPException(400, str(e)) from None
    profile = _get_or_create_profile(r.device_id)
    if not db.active_db:
        raise HTTPException(400, "No library loaded")

    # In Live mode pass master.db path, in XML mode pass xml path (legacy engine
    # will fall back to OneLibrary writer which reads from db wrapper directly).
    db_path = getattr(db.active_db, "db_path", None) or getattr(db.active_db, "xml_path", None)
    engine = UsbSyncEngine(str(db_path), profile["drive"], profile.get("filesystem", ""))
    engine.expected_stick = profile
    results = []
    # Always export both formats so Rekordbox + CDJs auto-detect the stick.
    # Legacy callers that passed only one type are upgraded silently — the
    # writers are no-ops when their target file already matches, so this is
    # additive rather than destructive.
    libs = sorted(set((r.library_types or []) + ["library_one", "library_legacy"]))
    logger.info(f"[USB-SYNC] device={r.device_id} type={r.sync_type} libs={libs}")

    if r.sync_type == "collection":
        for event in engine.sync_collection(profile, libs):
            results.append(event)
    elif r.sync_type == "playlists":
        for event in engine.sync_playlists(profile, r.playlist_ids, libs):
            results.append(event)
    elif r.sync_type == "metadata":
        for event in engine.sync_metadata(profile, libs, metadata_options):
            results.append(event)

    last = results[-1] if results else {"stage": "error", "message": "No events"}
    if last.get("code") == "rekordbox_running":
        raise HTTPException(409, last.get("message") or "Rekordbox is running.")
    return {"status": "success" if last.get("stage") == "complete" else "error", "result": last}


@app.post("/api/usb/profiles/prune", dependencies=[Depends(require_session)])
def usb_prune_profiles():
    """Force-collapse duplicate USB profiles for the same physical stick.

    Windows generates a new volume serial after every reformat which makes
    our device_id (md5 of serial) shift. Repeated stick wipes therefore
    pile up zombie profiles in the sidebar. The pruner keeps the most
    recently synced profile per (drive, label) pair and deletes orphan
    siblings that have no playlist history.
    """
    removed = UsbProfileManager.prune_duplicates()
    return {"status": "ok", "removed": removed}


@app.post("/api/usb/sync/all", dependencies=[Depends(require_session)])
def usb_sync_all():
    """Sync all connected USB devices per their profiles."""
    if not db.active_db:
        raise HTTPException(400, "No library loaded")
    db_path = getattr(db.active_db, "db_path", None) or getattr(db.active_db, "xml_path", None)
    results = []
    for event in UsbActions.update_all(str(db_path)):
        results.append(event)
    last = results[-1] if results else {"stage": "complete", "message": "Nothing to sync"}
    status = "success" if last.get("stage") == "complete" else "error"
    return {"status": status, "result": last, "events": results}


@app.post("/api/usb/eject", dependencies=[Depends(require_session)])
def usb_eject(r: UsbEjectReq):
    """Safely eject a USB drive.

    With `device_id`: 409 when that stick is absent, its id is not unique, or it is not on
    the `drive` the user confirmed (Windows gave the letter to another stick meanwhile).
    """
    if not r.device_id:
        return UsbActions.eject(r.drive)
    drive, label = _live_stick(r.device_id)
    if not is_root_of(drive, stick_root(r.drive)):
        logger.warning("[USB] eject: %s is on %s, not on %s", r.device_id, drive, r.drive)
        raise HTTPException(409, str(StickNotConnectedError(label)))
    return UsbActions.eject(drive)


@app.post("/api/usb/reset", dependencies=[Depends(require_session)])
def usb_reset(r: UsbResetReq):
    """Reset a USB device (wipe PIONEER folder)."""
    return UsbActions.reset(_connected_profile(r.device_id))


class UsbInitReq(BaseModel):
    drive: str


@app.post("/api/usb/initialize", dependencies=[Depends(require_session)])
def usb_initialize(r: UsbInitReq):
    """Initialize a new Rekordbox library on a USB drive. 409: nothing is plugged in there."""
    try:
        UsbDetector.initialize_usb(r.drive)
    except StickNotConnectedError as e:
        raise HTTPException(409, str(e)) from None
    except Exception as e:  # OSError of the drive, or a settings file that cannot be built
        logger.exception("Failed to initialize USB %s", r.drive)
        reason = getattr(e, "strerror", None) or str(e) or type(e).__name__
        raise HTTPException(500, f"Failed to initialize library: {reason}") from e
    return {"status": "success", "message": "Library initialized"}


# ─── MYSETTING / DJM SETTINGS — CDJ + DJM player customisation ─────────────
# Bound to a USB profile so the user can configure each stick independently.
# Schema endpoint feeds the frontend dropdowns; the read/write pair persists
# the binary MYSETTING.DAT / MYSETTING2.DAT / DJMMYSETTING.DAT files into
# <USB>/PIONEER/.


class UsbMySettingsReq(BaseModel):
    device_id: str
    values: dict[str, dict[str, str]]  # {"MYSETTING": {"auto_cue": "off", …}}


@app.get("/api/usb/mysettings/schema")
def usb_mysettings_schema():
    """Return the editable-field schema (file → fields → enum options).
    Frontend uses this to render labelled dropdowns without hardcoding."""
    from . import usb_mysettings

    return usb_mysettings.get_schema()


@app.get("/api/usb/mysettings/{device_id}")
def usb_mysettings_read(device_id: str):
    """Read current MYSETTING values from a connected stick. Falls back to
    pyrekordbox factory defaults for any field whose file is missing."""
    from . import usb_mysettings

    drive = _connected_profile(device_id)["drive"]
    return {
        "status": "ok",
        "device_id": device_id,
        "values": usb_mysettings.read_settings(Path(drive)),
    }


@app.post("/api/usb/mysettings", dependencies=[Depends(require_session)])
def usb_mysettings_write(r: UsbMySettingsReq):
    """Persist user-edited MYSETTING values to <USB>/PIONEER/."""
    from . import usb_mysettings

    drive = _connected_profile(r.device_id)["drive"]
    problems = usb_mysettings.invalid_values(Path(drive), r.values)
    if problems:
        raise HTTPException(422, "Not saved: " + "; ".join(problems))
    written = usb_mysettings.write_settings(Path(drive), r.values)
    failed = sorted(set(usb_mysettings.SCHEMA) - set(written))
    if failed:
        raise HTTPException(500, f"Could not write {', '.join(failed)} to the stick (see log)")
    return {"status": "ok", "written": written}


# ─── DESTRUCTIVE: USB FORMAT (FAT32 / exFAT) ─────────────────────────────────
# Two-step protocol so the UI cannot accidentally trigger a format:
#   1. POST /api/usb/format/preview {drive}  → returns drive info + a one-shot
#      token (valid 60s, single-use). The caller MUST display the data.
#   2. POST /api/usb/format/confirm {drive, token, filesystem, label,
#      typed_confirmation}  → wipes the drive. Server verifies the token AND
#      that `typed_confirmation` matches the literal string "FORMAT <DRIVE>".
#
# Rationale: the protocol-level second factor means a misbehaving frontend
# (or a stray click) can't issue a destructive call without first reading the
# preview, and the typed phrase forces an additional human acknowledgement.

_format_tokens: dict[str, dict] = {}  # token → {drive, expires_at, used}
_format_tokens_lock = threading.Lock()
_FORMAT_TOKEN_TTL = 60.0


def _purge_expired_tokens():
    now = time.time()
    with _format_tokens_lock:
        for tok in [t for t, m in _format_tokens.items() if m.get("expires_at", 0) < now]:
            _format_tokens.pop(tok, None)


class UsbFormatPreviewReq(BaseModel):
    drive: str


@app.post("/api/usb/format/preview", dependencies=[Depends(require_session)])
def usb_format_preview(r: UsbFormatPreviewReq):
    """
    Step 1 of the format protocol. Returns drive metadata the UI must display
    in its warning dialog, plus a single-use token to pass to /confirm.
    """
    _purge_expired_tokens()
    drive = r.drive.strip()
    if not drive:
        raise HTTPException(400, "Drive is required.")

    # Cross-platform existence check — accept "E:" / "E:\\" on Windows and
    # block-device paths like "/dev/sdb1" on Linux/macOS.
    drive_path = Path(
        drive if drive.endswith(("\\", "/")) else drive + ("\\" if ":" in drive else "")
    )
    exists = drive_path.exists() or Path(drive).exists()
    if not exists:
        raise HTTPException(404, f"Drive not found: {drive}")

    # Existence was the ONLY check here — a direct call could hand back a
    # format token for the system volume or a network share.
    refusal = refuse_reason_for_format(drive)
    if refusal:
        logger.warning("FORMAT preview refused for drive=%s: %s", drive, refusal)
        raise HTTPException(403, refusal)

    # Pull volume info if we can; non-fatal otherwise.
    info = {"label": "", "filesystem": "Unknown", "total": 0, "free": 0}
    try:
        if hasattr(UsbDetector, "_get_volume_info"):
            info.update(UsbDetector._get_volume_info(drive))
        if hasattr(UsbDetector, "_get_drive_size"):
            info.update(UsbDetector._get_drive_size(drive))
    except Exception as exc:
        logger.warning("Drive probe failed for %s: %s", drive, exc)

    token = secrets.token_urlsafe(24)
    with _format_tokens_lock:
        _format_tokens[token] = {
            "drive": drive,
            "expires_at": time.time() + _FORMAT_TOKEN_TTL,
            "used": False,
        }

    # The exact phrase the user must type in the UI to confirm.
    phrase = f"FORMAT {drive.rstrip(chr(92)).rstrip('/').rstrip(':')}"
    logger.warning("FORMAT preview issued for drive=%s token=%s…", drive, token[:8])
    return {
        "status": "ok",
        "drive": drive,
        "label": info.get("label") or "",
        "filesystem": info.get("filesystem") or "Unknown",
        "total_bytes": int(info.get("total") or 0),
        "free_bytes": int(info.get("free") or 0),
        "confirm_phrase": phrase,
        "token": token,
        "ttl_seconds": int(_FORMAT_TOKEN_TTL),
        "warning": (
            "DESTRUCTIVE: every file on this drive will be permanently erased. "
            "After formatting the stick is re-built as a clean Rekordbox / CDJ "
            "device (PIONEER skeleton + DEVICE.PIONEER marker)."
        ),
    }


class UsbFormatConfirmReq(BaseModel):
    drive: str
    token: str
    filesystem: str = "FAT32"  # "FAT32" or "exFAT"
    label: str = "CDJ"
    typed_confirmation: str = ""  # must match the preview's confirm_phrase


@app.post("/api/usb/format/confirm", dependencies=[Depends(require_session)])
def usb_format_confirm(r: UsbFormatConfirmReq):
    """Step 2: actually format the drive after both confirmations check out."""
    _purge_expired_tokens()
    with _format_tokens_lock:
        meta = _format_tokens.get(r.token)
        if not meta:
            raise HTTPException(
                403, "Invalid or expired confirmation token. Re-open the format dialog."
            )
        if meta.get("used"):
            raise HTTPException(403, "This token has already been used.")
        if meta["drive"] != r.drive:
            raise HTTPException(403, "Token does not match this drive.")

    # Phrase check first — wrong typing should not burn the token, so the user
    # can correct a typo without re-opening the dialog.
    expected = f"FORMAT {r.drive.rstrip(chr(92)).rstrip('/').rstrip(':')}"
    if r.typed_confirmation.strip() != expected:
        raise HTTPException(400, f"Typed confirmation does not match. Expected: {expected}")

    # Phrase OK — burn the token, then run the destructive op.
    with _format_tokens_lock:
        meta = _format_tokens.get(r.token)
        if not meta or meta.get("used"):
            raise HTTPException(403, "Token state changed. Re-open the format dialog.")
        meta["used"] = True

    logger.warning("FORMAT confirmed: drive=%s fs=%s label=%s", r.drive, r.filesystem, r.label)
    res = UsbActions.format_drive(r.drive, label=r.label, filesystem=r.filesystem)
    if res.get("status") != "success":
        raise HTTPException(500, res.get("message") or "Format failed")
    return res


class UsbRenameReq(BaseModel):
    drive: str
    new_label: str


@app.post("/api/usb/rename", dependencies=[Depends(require_session)])
def usb_rename(req: UsbRenameReq):
    """Rename a USB device."""
    res = UsbActions.set_label(req.drive, req.new_label)
    if res["status"] == "error":
        raise HTTPException(500, res["message"])
    return res


@app.get("/api/usb/settings")
def usb_get_settings():
    """Get USB global settings."""
    return UsbProfileManager.get_settings()


class UsbSettingsReq(BaseModel):
    """USB-global settings body. Fields are open-ended (forward-compat
    with whatever `UsbProfileManager.save_settings` accepts) — `extra =
    "allow"` lets the frontend add new keys without bumping this model."""

    model_config = {"extra": "allow"}


@app.post("/api/usb/settings", dependencies=[Depends(require_session)])
def usb_save_settings(r: UsbSettingsReq):
    """Save USB global settings."""
    UsbProfileManager.save_settings(r.model_dump())
    return {"status": "success"}


# ─── Enhanced Duplicate Scanner ───────────────────────────────────────────────


@app.post("/api/tools/duplicates/merge", dependencies=[Depends(require_session)])
def merge_duplicates(r: DupMergeReq):
    """Merge duplicate tracks: keep one, transfer playlist memberships, delete others."""
    _reject_while_rekordbox_runs("merging duplicates")
    _reject_track_delete_in_live_mode(_LIVE_MERGE_REFUSED)
    try:
        if not db.active_db:
            raise HTTPException(400, "No database loaded")
        with db_lock():
            result = merge_tracks(db, r.keep_id, r.remove_ids)
            db.save()
        return {"status": "success", "kept": r.keep_id, "removed": result["removed"]}
    except KeyError as e:
        raise HTTPException(404, f"Track not found: {r.keep_id}") from e
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Merge failed: {e}")
        raise HTTPException(500, safe_error_message(e))


@app.post("/api/tools/duplicates/merge-all", dependencies=[Depends(require_session)])
def merge_all_duplicates():
    """Auto-merge all duplicate groups using best-metadata heuristic."""
    _reject_while_rekordbox_runs("merging duplicates")
    _reject_track_delete_in_live_mode(_LIVE_MERGE_REFUSED)
    try:
        groups = LibraryTools.find_duplicates()
        merged = 0

        for group in groups:
            ids = group.get("ids", [])
            if len(ids) < 2:
                continue

            # Pick the best track (highest rating, then most cue points, then highest bitrate)
            best_id = ids[0]
            best_score = -1

            for tid in ids:
                track = db.tracks.get(tid, {})
                score = (track.get("Rating", 0) or 0) * 100
                score += track.get("Bitrate", 0) or 0
                score += len(str(track.get("CuePath", ""))) * 10
                if score > best_score:
                    best_score = score
                    best_id = tid

            remove_ids = [i for i in ids if i != best_id]
            with db_lock():
                if merge_tracks(db, best_id, remove_ids)["removed"]:
                    merged += 1
        with db_lock():
            db.save()

        return {"status": "success", "groups_merged": merged}
    except Exception as e:
        logger.error(f"Merge all failed: {e}")
        raise HTTPException(500, str(e))


# ─── RBEP Project API ──────────────────────────────────────────────────────────


@app.get("/api/projects/rbep/list")
def rbep_list():
    """List available .rbep project files."""
    return rbep_list_projects()


@app.get("/api/projects/rbep/{name}/raw")
def rbep_raw(name: str) -> FileResponse:
    """A listed project's .rbep as written, for the DAW to open like a picked file."""
    path = rbep_find_project(name)
    if path is None:
        raise HTTPException(404, f"Project '{name}' not found")
    # no-store: with only Last-Modified the browser reused its first copy, so a project
    # reopened after a save came back without the edits just saved.
    return FileResponse(path, media_type="application/xml", headers={"Cache-Control": "no-store"})


@app.get("/api/projects/rbep/{name}")
def rbep_get(name: str):
    """Parse and return a .rbep project by name."""
    project = rbep_parse_project(name)
    if not project:
        raise HTTPException(404, f"Project '{name}' not found")
    return project


class RbepSaveReq(BaseModel):
    content: str
    overwrite: bool = False


@app.post("/api/projects/rbep/{name}", dependencies=[Depends(require_session)])
def rbep_save(name: str, r: RbepSaveReq) -> dict[str, str]:
    """Save a DAW project as <name>.rbep in the project folder /api/projects/rbep/list reads.

    409 when ``overwrite`` is false and a listed project has that name: a project's first
    save never replaces another one. The DAW sends overwrite=true only for its own file.
    """
    try:
        path = rbep_save_project(name, r.content, overwrite=r.overwrite)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except FileExistsError as e:
        raise HTTPException(409, f"Project '{name}' already exists") from e
    except OSError as e:
        logger.error("rbep save failed name=%s err=%s", name, e)
        raise HTTPException(500, safe_error_message(e)) from e
    return {"status": "success", "name": path.stem, "path": str(path)}


# ─── Audio Analysis API ──────────────────────────────────────────────────────────


@app.post("/api/audio/analyze", dependencies=[Depends(require_session)])
def analyze_audio(req: AudioImportReq):
    """Submit an audio file for background analysis at the requested or stored depth."""
    if not LIBROSA_AVAILABLE:
        logger.warning("Librosa not installed. Audio analysis will be mocked.")

    # Same sandbox as the stream routes: 400 bad path/extension, 404 missing, 403 outside roots.
    file_path = validate_audio_path(req.file_path)

    depth = SettingsManager.analysis_depth(req.depth)
    task_id = f"analysis_{secrets.token_hex(8)}"
    return AudioAnalyzer.analyze_track(task_id, str(file_path), depth)


@app.get("/api/audio/analyze/{task_id}")
def get_analysis_status(task_id: str):
    """Check the status/result of a background audio analysis job."""
    status = AudioAnalyzer.get_status(task_id)
    if status["status"] == "not_found":
        raise HTTPException(status_code=404, detail="Task not found")
    return status


# ─── Track Analysis + DB Write API ───────────────────────────────────────────
# These endpoints run our own analysis engine and write results directly
# into the Rekordbox live database (master.db + ANLZ binary files),
# replacing the need for Rekordbox's built-in analysis.


def _live_analysis_writer() -> Any:
    """The live library's analysis writer, or 409 when there is none to write into.

    Both routes used to probe ``hasattr(db, "get_analysis_writer")`` — false on the
    facade, so they answered 400 even in live mode.
    """
    writer = db.get_analysis_writer()
    if writer is None:
        raise HTTPException(
            409,
            "Analysis-to-DB needs a loaded live Rekordbox library. "
            "Switch to live mode and load the library first.",
        )
    return writer


#: Single-flight slot for analyze-full + analyze-batch. Two runs at once (two batches, or
#: a batch plus analyze-full) analyse and write the same tracks' ANLZ files concurrently,
#: and ANLZ writes sit outside ``db_lock``. A ``threading.Lock``, not asyncio: a batch
#: frees it from its stream's ``finally`` (a threadpool thread) or the response's
#: background task, whichever runs first.
_analysis_db_run_lock = threading.Lock()


def _claim_analysis_db_run() -> Callable[[], None]:
    """Take the analysis-to-DB slot or answer 409; returns an idempotent release."""
    if not _analysis_db_run_lock.acquire(blocking=False):
        raise HTTPException(
            409, "An analysis-to-DB run is already in progress. Wait for it to finish."
        )
    released = False
    guard = threading.Lock()

    def release() -> None:
        nonlocal released
        with guard:
            if released:
                return
            released = True
        _analysis_db_run_lock.release()

    return release


#: Writer error ``reason`` -> (status, detail). Fixed details on purpose: the writer's
#: ``error`` text can carry the track's absolute file path or a raw exception message.
#: Any other reason is a 500.
_ANALYZE_FULL_ERRORS: dict[str, tuple[int, str]] = {
    "track_not_found": (404, "Track not found in the live library"),
    "no_anlz_path": (
        409,
        "master.db records no analysis path for this track. Analyse it once in Rekordbox first.",
    ),
    "audio_missing": (409, "The track's audio file is missing on disk"),
    "db_update_failed": (
        500,
        "The analysis files were written, but updating master.db failed. Check logs.",
    ),
}
_ANALYSIS_FAILED_DETAIL = "Analysis failed. Check logs for details."

#: Writer result fields a client may see. Everything else (``anlz_paths``, raw ``error``
#: text, exception messages) can carry absolute user paths and stays in the log.
_PUBLIC_ANALYSIS_FIELDS = frozenset(
    {
        "track_id",
        "index",
        "total",
        "analyzed",
        "skipped",
        "errors",
        "status",
        "reason",
        "bpm",
        "key",
        "camelot",
        "library_key",
        "key_id",
        "duration",
        "lufs",
        "beat_count",
        "phrase_count",
        "beat_method",
        "key_method",
        "db_updated",
        "elapsed",
    }
)


def _public_analysis_result(result: Mapping[str, Any]) -> dict[str, Any]:
    """Writer result / batch progress line without file paths.

    ``anlz_paths`` becomes ``anlz_files`` (the kinds written: ``dat``, ``ext``, ...);
    an error's text is replaced by the fixed detail for its ``reason``.
    """
    public = {k: v for k, v in result.items() if k in _PUBLIC_ANALYSIS_FIELDS}
    anlz_paths = result.get("anlz_paths")
    if isinstance(anlz_paths, Mapping):
        public["anlz_files"] = sorted(str(kind) for kind in anlz_paths)
    if result.get("status") == "error":
        public["error"] = _ANALYZE_FULL_ERRORS.get(
            str(result.get("reason")), (500, _ANALYSIS_FAILED_DETAIL)
        )[1]
    return public


@app.post("/api/track/{tid}/analyze-full", dependencies=[Depends(require_session)])
async def analyze_track_full(tid: str, req: AnalyzeFullReq = AnalyzeFullReq()):
    """
    Analyze a track with our engine and write BPM, key, waveforms, beatgrid
    directly into the Rekordbox live database + ANLZ files.

    Requires live DB mode. Rekordbox must NOT be running. 409 while another
    analysis-to-DB run (this route or analyze-batch) is in flight.
    """
    writer = _live_analysis_writer()

    if _is_rekordbox_running():
        raise HTTPException(409, "Rekordbox is running. Close it before writing analysis data.")

    depth = SettingsManager.analysis_depth(req.depth)
    release = _claim_analysis_db_run()
    try:
        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(None, writer.analyze_and_save, tid, req.force, depth)

        if result.get("status") == "error":
            logger.warning("analyze-full %s refused: %s", tid, result.get("error"))
            status_code, detail = _ANALYZE_FULL_ERRORS.get(
                str(result.get("reason")), (500, _ANALYSIS_FAILED_DETAIL)
            )
            raise HTTPException(status_code, detail)

        return {"status": "ok", "data": _public_analysis_result(result)}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"analyze-full failed for {tid}: {e}", exc_info=True)
        raise HTTPException(500, safe_error_message(e))
    finally:
        release()


#: In-flight `analyze-batch` streams. This route writes analysis into `master.db` and
#: ANLZ for minutes at a time while keeping no job record, so it was the one load path
#: `artist_store.sync` could not see; the probe registered below closes that gap.
_analyze_batch_active = 0
_analyze_batch_count_lock = threading.Lock()


def _analyze_batch_probe() -> str | None:
    return f"analyze_batch:{_analyze_batch_active}" if _analyze_batch_active else None


# Registered at import, not in `_on_startup`: the probe must be live for every caller of
# `artist_sync.is_idle()`, including a process that never ran the lifespan hooks.
artist_sync.register_probe("analyze_batch", _analyze_batch_probe)


@app.post("/api/library/analyze-batch", dependencies=[Depends(require_session)])
async def analyze_batch(req: AnalyzeBatchReq = AnalyzeBatchReq()):
    """
    Batch-analyze tracks and write results to Rekordbox DB + ANLZ.
    If track_ids is None, automatically finds all unanalyzed tracks.

    Returns a streaming response with progress updates (NDJSON, one
    ``_public_analysis_result`` line per track: ids, counters, status, results, no file
    paths). 409 while another analysis-to-DB run (this route or analyze-full) is in flight.
    """
    from starlette.background import BackgroundTask

    writer = _live_analysis_writer()

    if _is_rekordbox_running():
        raise HTTPException(409, "Rekordbox is running. Close it before writing analysis data.")

    track_ids = req.track_ids
    if not track_ids:
        track_ids = db.get_unanalyzed_track_ids()

    if not track_ids:
        return {"status": "ok", "data": {"message": "No tracks to analyze", "total": 0}}

    depth = SettingsManager.analysis_depth(req.depth)
    release = _claim_analysis_db_run()

    def stream_progress() -> Iterator[str]:
        # Sync on purpose: StreamingResponse pulls a sync iterator through the threadpool,
        # so each track's analysis runs off the event loop. As an async generator it ran
        # every analysis on the loop and stalled all other requests for its duration.
        # The counter is incremented inside the generator, not around the response:
        # a stream the client aborts before it starts is never entered, so nothing can
        # leak a permanent "busy" that would disable the artist background sync forever.
        global _analyze_batch_active
        with _analyze_batch_count_lock:
            _analyze_batch_active += 1
        try:
            for progress in writer.analyze_batch(track_ids, force=req.force, depth=depth):
                yield json.dumps(_public_analysis_result(progress)) + "\n"
        finally:
            with _analyze_batch_count_lock:
                _analyze_batch_active -= 1
            release()

    # The background release covers a stream that never started (client gone before
    # the first chunk): its generator is never entered, so its `finally` never runs.
    # Starlette waits out the in-flight track's thread before running it.
    return StreamingResponse(
        stream_progress(),
        media_type="application/x-ndjson",
        headers={"X-Total-Tracks": str(len(track_ids))},
        background=BackgroundTask(release),
    )


@app.get("/api/library/analyze-status")
def get_analyze_capabilities():
    """Report which analysis backends are available and how many tracks need analysis."""
    try:
        from .audio_analyzer import AudioAnalyzer

        caps = AudioAnalyzer.capabilities()
    except Exception:
        caps = {"core": False, "madmom": False, "essentia": False}

    unanalyzed_count = 0
    total_count = 0
    if hasattr(db, "tracks"):
        total_count = len(db.tracks)
        unanalyzed_count = len([t for t in db.tracks.values() if not t.get("BPM") or t["BPM"] <= 0])

    return {
        "status": "ok",
        "data": {
            **caps,
            "total_tracks": total_count,
            "unanalyzed_tracks": unanalyzed_count,
            "analyzed_tracks": total_count - unanalyzed_count,
        },
    }


def _is_rekordbox_running() -> bool:
    """True while a Rekordbox process runs. Fails open: no rbox or a failed scan -> False."""
    try:
        import rbox
    except ImportError:
        return False
    try:
        return bool(rbox.is_rekordbox_running())
    except Exception as e:  # compiled extension: the raised type is not contractual
        logger.warning("is_rekordbox_running() failed err=%s", e)
        return False


def _rekordbox_blocks_writes() -> bool:
    """True while Rekordbox runs on the live library; XML mode never scans processes.

    ``getattr``: test stubs for ``db`` carry no ``mode``.
    """
    return getattr(db, "mode", None) == "live" and _is_rekordbox_running()


def _reject_while_rekordbox_runs(action: str) -> None:
    """409 while Rekordbox runs on the live library; XML mode returns without a process scan.

    Rekordbox keeps master.db open and overwrites or corrupts rows written behind its back.
    Call it first in the handler, outside any ``try``: a catch-all ``except Exception``
    would turn the 409 into a 500.
    """
    if _rekordbox_blocks_writes():
        raise HTTPException(409, f"Rekordbox is running. Close it before {action}.")


def _live_master_db_path() -> Path | None:
    """The ``master.db`` the live library runs on, or None outside live mode.

    Same file the facade opens (``db.live_db_path``: ``Pioneer/rekordbox``, else
    ``Pioneer/rekordbox6``, else the app's standalone copy). Callers used to hard-wire
    ``%APPDATA%/Pioneer/rekordbox/master.db`` regardless of mode, so an XML library, a
    rekordbox6 install or the standalone db hit the wrong file or none at all.
    """
    if getattr(db, "mode", None) != "live":
        return None
    return Path(db.live_db_path)


def _require_live_master_db(feature: str) -> str:
    """``_live_master_db_path()`` as a string, or 409 naming what needs it."""
    path = _live_master_db_path()
    if path is None:
        raise HTTPException(
            409, f"{feature} needs a live Rekordbox library. Switch to live mode first."
        )
    return str(path)


# ─── SoundCloud Download API ──────────────────────────────────────────────────
# NOTE: These endpoints use `keyring` for secure token storage (EC7/EC13).


class ScDownloadRequest(BaseModel):
    """
    Body for POST /api/soundcloud/download.

    Two usage modes:
      A) Pre-resolved (preferred — from SoundCloudSyncView where full track data is available):
           sc_track_id + title + artist + downloadable + (optional) sc_playlist_title
      B) URL-only (from SoundCloudView URL input box):
           url — backend resolves track metadata via /resolve API before downloading.

    `downloadable` is a hint, not a hard gate: when True the downloader prefers
    the official /tracks/{id}/download endpoint (original upload). When False,
    it falls back to the same signed transcodings the SC web player plays for
    the authenticated user. Legal boundaries are enforced inside the downloader
    (see app/soundcloud_downloader.py module docstring): snipped previews,
    401/403 responses, and unavailable tracks are skipped there.
    """

    url: str | None = None  # SC permalink URL (mode B)
    sc_track_id: str | None = None  # SoundCloud track ID (mode A)
    title: str | None = None
    artist: str | None = None
    duration_ms: int = 0
    downloadable: bool = False  # hint for path selection; see class docstring
    sc_playlist_title: str | None = None  # for auto-playlist sort


@app.post("/api/soundcloud/download", dependencies=[Depends(require_session)])
async def soundcloud_download(data: ScDownloadRequest, request: Request):
    """
    Start a SoundCloud track download.

    Acquisition order (chosen by the downloader, not by this endpoint):
      1. Official /tracks/{id}/download — when creator enabled it.
      2. v2 media.transcodings[] stream — same as the SC web player.

    Legal boundaries (enforced in app/soundcloud_downloader.py):
      - Snipped (30s-preview) transcodings are skipped.
      - 401/403 from transcoding-signing is respected (no retry-with-other-path).
      - Go+ (hq) quality is only used when SC itself exposes it for the
        authenticated account — no paywall circumvention.

    Deduplication:
      - Checks the registry by sc_track_id before starting.
      - SHA-256 content check happens after download completes.

    Returns: { task_id: str }
    """
    auth_token = await asyncio.to_thread(_sc_access_token)

    # Write-permission guard
    sc_dir = MUSIC_DIR / "SoundCloud"
    sc_dir.mkdir(parents=True, exist_ok=True)
    if not os.access(str(sc_dir), os.W_OK):
        raise HTTPException(
            status_code=403, detail=f"No write permission for download directory: {sc_dir}."
        )

    sc_track_id = data.sc_track_id
    title = data.title or ""
    artist = data.artist or ""
    downloadable = data.downloadable
    permalink_url = data.url or ""

    # Mode B: URL-only — resolve track metadata from SC API
    if not sc_track_id:
        if not permalink_url:
            raise HTTPException(
                status_code=400, detail="Either 'url' or 'sc_track_id' is required."
            )
        logger.info("[SC-DL API] Resolving URL: %s", permalink_url)
        try:
            track_meta = await asyncio.to_thread(
                SoundCloudPlaylistAPI.resolve_track_from_url,
                permalink_url,
                auth_token,
            )
        except AuthExpiredError:
            raise HTTPException(status_code=401, detail="SoundCloud auth token expired.")
        except Exception as exc:
            logger.error("[SC-DL API] resolve_track_from_url failed: %s", exc)
            raise HTTPException(status_code=502, detail=f"Could not resolve SC URL: {exc}")

        if not track_meta:
            raise HTTPException(
                status_code=400, detail="URL does not point to a valid SoundCloud track."
            )
        sc_track_id = str(track_meta["id"])
        title = title or track_meta.get("title", "")
        artist = artist or track_meta.get("artist", "")
        downloadable = track_meta.get("downloadable", False)
        permalink_url = track_meta.get("permalink_url", permalink_url)
        data = ScDownloadRequest(
            url=permalink_url,
            sc_track_id=sc_track_id,
            title=title,
            artist=artist,
            duration_ms=track_meta.get("duration", 0),
            downloadable=downloadable,
            sc_playlist_title=data.sc_playlist_title,
        )

    task_id = sc_downloader.download_track(
        sc_track_id=sc_track_id,
        sc_permalink_url=permalink_url,
        title=title,
        artist=artist,
        duration_ms=data.duration_ms,
        downloadable=downloadable,
        get_token=sc_auth.token_for_job if auth_token else None,
        sc_playlist_title=data.sc_playlist_title,
    )
    return {"status": "ok", "data": {"task_id": task_id}}


def _sc_http_error(e: Exception) -> HTTPException:
    """The answer of a SoundCloud route that failed: its true reason, 500 if not SC's fault."""
    fetch = playlist_fetch_error(e)
    if fetch is not None:
        return HTTPException(fetch.status_code, str(fetch))
    return HTTPException(500, safe_error_message(e))


class ScDownloadPlaylistReq(BaseModel):
    playlist_id: int
    is_likes: bool = False
    playlist_title: str | None = None  # for auto-playlist-sort folder
    force: bool = False  # if True: wipe registry entries for these tracks → re-download


@app.post("/api/soundcloud/download-playlist", dependencies=[Depends(require_session)])
async def soundcloud_download_playlist(r: ScDownloadPlaylistReq, background_tasks: BackgroundTasks):
    """Enqueue download for every track in a SoundCloud playlist."""
    auth_token = await asyncio.to_thread(_sc_access_token)
    if not auth_token:
        raise HTTPException(400, "SoundCloud auth token not configured")

    # Write-permission guard
    sc_dir = MUSIC_DIR / "SoundCloud"
    sc_dir.mkdir(parents=True, exist_ok=True)
    if not os.access(str(sc_dir), os.W_OK):
        raise HTTPException(403, f"No write permission: {sc_dir}")

    # Fetch full track list
    likes_note = ""
    likes_cut_at = 0  # likes loaded when there are more, for the page's own text
    try:
        if r.is_likes:
            # Capped on purpose: one click must not start thousands of downloads.
            likes = await asyncio.to_thread(SoundCloudPlaylistAPI.get_likes, auth_token)
            sc_tracks = likes.get("tracks", []) if likes else []
            if likes and likes.get("truncated"):
                if not sc_tracks:
                    raise PlaylistFetchError("SoundCloud sent an unreadable answer.")
                likes_cut_at = len(sc_tracks)
                likes_note = f" Only the first {likes_cut_at} likes, there are more on SoundCloud."
        else:
            sc_tracks = await asyncio.to_thread(
                SoundCloudPlaylistAPI.get_full_playlist_tracks,
                r.playlist_id,
                auth_token,
            )
    except AuthExpiredError:
        raise HTTPException(401, "auth_expired")
    except Exception as e:
        logger.error(f"[SC-DL-PL] Failed to fetch tracks: {e}")
        err = playlist_fetch_error(e)
        raise HTTPException(
            err.status_code if err else 502,
            f"Could not fetch playlist tracks: {err or safe_error_message(e)}",
        )

    if not sc_tracks:
        return {
            "status": "success",
            "queued": 0,
            "skipped": 0,
            "task_ids": [],
            "message": "Playlist is empty or all tracks unavailable.",
        }

    task_ids = []
    skipped = 0
    forced_reset = 0
    # Registry hits still get a task (it links the file into SC_<title>) but download
    # nothing; counted apart so the UI stops announcing them as started downloads.
    # Read off the gate's task, not the registry row: the gate retries the import of a
    # row that never reached the library, or downloads it anew when its file is gone.
    # Counted as hits, these made the UI offer a force run beside the work started.
    already = 0
    running = 0  # of these: still being downloaded or imported by an earlier click
    sc_order = [str(t["id"]) for t in sc_tracks if t.get("id")]
    # A forced run downloads what the library has, too.
    library = None if r.force else await asyncio.to_thread(LibraryIndex.from_db, db)
    if library is not None and await asyncio.to_thread(library.prepare, sc_tracks):
        from app.quality_audit import origins

        background_tasks.add_task(origins.pin)  # digests for the records just written
    for t in sc_tracks:
        sc_id = t.get("id")
        title = t.get("title", "")
        artist = t.get("artist", "")
        if not sc_id or not title:
            skipped += 1
            continue

        # Force re-download: wipe the registry row so the gate doesn't skip us, unless
        # the track is being downloaded or imported right now
        if r.force:
            try:
                if download_registry.delete_finished(str(sc_id)):
                    forced_reset += 1
            except Exception as e:
                logger.debug(f"[SC-DL-PL] registry delete failed for {sc_id}: {e}")

        try:
            tid = sc_downloader.download_track(
                sc_track_id=str(sc_id),
                sc_permalink_url=t.get("permalink_url", ""),
                title=title,
                artist=artist,
                duration_ms=t.get("duration", 0),
                downloadable=t.get("downloadable", False),
                get_token=sc_auth.token_for_job,
                sc_playlist_title=r.playlist_title,
                sc_order=sc_order,
                library=library,
            )
            task_ids.append(tid)
            task = sc_downloader.get_task_status(tid) or {}
            already += bool(task.get("duplicate"))
            running += bool(task.get("already_running"))
        except Exception as e:
            logger.warning(f"[SC-DL-PL] Skipped '{title}': {e}")
            skipped += 1

    return {
        "status": "success",
        "queued": len(task_ids),
        "already_downloaded": already,
        "already_running": running,
        "skipped": skipped,
        "force_reset": forced_reset,
        "likes_cut_at": likes_cut_at,
        "task_ids": task_ids,
        "message": (
            f"Queued {len(task_ids) - already} downloads ({already} already downloaded, "
            f"{skipped} skipped, {forced_reset} reset).{likes_note}"
        ),
    }


@app.get("/api/soundcloud/tasks")
async def get_soundcloud_tasks():
    """Poll all active download tasks."""
    return sc_downloader.tasks


@app.get("/api/soundcloud/task/{task_id}")
async def get_soundcloud_task_status(task_id: str):
    """Get status for a specific download task."""
    task = sc_downloader.get_task_status(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    return task


def _same_file(registered: Any, library: Any) -> bool:
    """The registry's downloaded file vs the library track's file; an unknown side passes."""
    a, b = str(registered or "").strip(), str(library or "").strip()
    if not a or not b:
        return True
    return Path(a) == Path(b)


def _download_names_tags(tid: str, track: Mapping[str, Any], names: dict[str, Any]) -> str:
    """Write Artist + Title into the file's tags, on `POST /api/track/{tid}`'s rules.

    Runs after the library write landed, so it cannot fail the request: any error is
    reported as `file_tags` + a warning, never a 500 that reads as "nothing changed".
    """
    try:
        if not SettingsManager.load().get("write_tags_to_files", True):
            return "skipped"
        src = track.get("path")
        if not src:
            return "skipped"
        # No artwork: the file keeps its own pictures. The library's cover is the one
        # saved at import and would overwrite a newer one in the file.
        return "written" if audio_tags.write_tags(src, names) else "failed"
    except Exception as exc:  # best-effort boundary: the library already has the names
        logger.warning("op=download_names tag write failed local=%s err=%s", tid, exc)
        return "error"


@app.post(
    "/api/soundcloud/downloads/{sc_track_id}/names",
    dependencies=[Depends(require_session)],
)
def soundcloud_download_names(sc_track_id: str, r: DownloadNamesReq) -> dict[str, Any]:
    """Rename a downloaded track: library row, file tags, registry row, Download Manager tasks.

    Artist hub T-31, Threat T18. The recognizer writes only HIGH-confidence names itself;
    an uncertain split comes back as `recognition.suggestion` and the user applies it here
    in one click. "Rückgängig" is the same call with `recognition.artist` / `title` — the
    names the downloader tagged, so a HIGH correction (`bound_account`, `known_spelling`)
    beside the suggestion survives the undo; SoundCloud's `raw_*` names would bring back
    a handle the track never carried. Keyed by the SoundCloud id because that is what the
    task knows — the registry maps it to the track the importer created.
    `POST /api/track/{tid}` cannot do this: it has no Title, and registry + tasks would
    keep the old names.

    Only differing fields reach the library. Diff and write share one `db_lock()` hold,
    so a concurrent edit cannot land between them. The file gets the full wanted Artist
    + Title on every call (when tag writing is on), not just the library diff: a tag
    write that failed once — file locked by a player, an AV scan — must be repairable by
    calling again, and the library diff is empty by then. `status` is `partial` (still
    200) when the file kept its old tags, so the card can say so instead of "done".
    `no_change` leaves the library alone but still records the names on the registry row
    and the tasks — the track carries them, so the card must stop offering them. The
    library track must still be the file the registry downloaded: a reload can hand its
    id to another recording (Threat T16), and renaming that one would be silent damage.
    """
    if len(sc_track_id) > 20 or not (sc_track_id.isascii() and sc_track_id.isdigit()):
        raise HTTPException(400, "sc_track_id must be a numeric SoundCloud track id.")
    record = download_registry.get_record(sc_track_id)
    if record is None:
        raise HTTPException(404, "Not a track this app downloaded.")
    # Same rule as the catalogue's "downloaded" match: the historical tuple-string ids
    # an old build stored are never a usable library id.
    tid = str(record.get("local_track_id") or "").strip()
    if not tid.isalnum():
        raise HTTPException(409, "Not in the library yet — the import is still running or failed.")
    if not db.loaded:
        raise HTTPException(409, "Library not loaded.")
    if getattr(db, "mode", "") == "live" and _is_rekordbox_running():
        raise HTTPException(409, "Close Rekordbox first — it holds master.db.")

    wanted = {"Artist": r.artist, "Title": r.title}
    with db_lock():
        track = db.get_track_details(tid)
        if not track:
            raise HTTPException(404, "That track left the library.")
        if not _same_file(record.get("file_path"), track.get("path")):
            raise HTTPException(
                409,
                "The library track under this id is another file now — rename it in the "
                "track editor instead.",
            )
        updates = {k: v for k, v in wanted.items() if str(track.get(k) or "") != v}
        if updates and not db.update_tracks_metadata([tid], updates):
            raise HTTPException(500, "Library update failed.")

    answer: dict[str, Any] = {
        "sc_track_id": sc_track_id,
        "local_track_id": tid,
        "artist": r.artist,
        "title": r.title,
        "fields": list(updates),
    }
    file_tags = _download_names_tags(tid, track, wanted)
    if "Artist" in updates:
        # An applied suggestion is by definition an artist the library did not have:
        # the hub and the next download's recognizer read db.artists, a cache.
        try:
            db.refresh_metadata()
        except Exception as exc:  # the rename landed; a stale list is not a failed request
            logger.warning("op=download_names artist list refresh failed err=%s", exc)
    registry_ok = download_registry.set_names(sc_track_id, title=r.title, artist=r.artist)
    tasks = sc_downloader.note_names(sc_track_id, artist=r.artist, title=r.title)
    logger.info(
        "op=download_names sc_id=%s local=%s fields=%s file_tags=%s registry=%s tasks=%d",
        sc_track_id,
        tid,
        ",".join(updates) or "none",
        file_tags,
        registry_ok,
        tasks,
    )
    if file_tags in ("failed", "error"):
        status = "partial"
    else:
        status = "ok" if updates else "no_change"
    return {"status": status, **answer, "file_tags": file_tags}


# ─── Download History & Deduplication API ────────────────────────────────────


@app.get("/api/soundcloud/history")
async def get_download_history(
    limit: int = 100,
    offset: int = 0,
    status: str | None = None,
    device_id: str | None = None,
    search: str | None = None,
    this_device_only: bool = False,
):
    """
    Paginated analysis history log for all downloaded tracks.

    Query params:
      limit           — page size (max 500)
      offset          — pagination offset
      status          — filter by status: 'analyzed'|'downloaded'|'failed'|...
      device_id       — filter to a specific device UUID
      search          — substring search in title/artist
      this_device_only— shorthand: filter to current device ID
    """
    limit = min(limit, 500)
    effective_device_id = (
        download_registry.get_current_device_id() if this_device_only else device_id
    )
    try:
        rows = download_registry.get_history(
            limit=limit,
            offset=offset,
            status=status,
            device_id=effective_device_id,
            search=search,
        )
        return {"status": "ok", "data": rows}
    except Exception as exc:
        logger.error("[SC History] get_history failed: %s", exc)
        raise HTTPException(status_code=500, detail="Failed to load history.")


@app.get("/api/soundcloud/history/stats")
async def get_download_stats():
    """Aggregate statistics: total downloads, analyzed, failed, device count, date range."""
    try:
        stats = download_registry.get_stats()
        stats["device_id"] = download_registry.get_current_device_id()
        return {"status": "ok", "data": stats}
    except Exception as exc:
        logger.error("[SC History] get_stats failed: %s", exc)
        raise HTTPException(status_code=500, detail="Failed to load stats.")


@app.get("/api/soundcloud/check/{sc_track_id}")
async def check_already_downloaded(sc_track_id: str):
    """
    Fast O(1) deduplication check. Returns whether a track is already in the registry.
    Use before showing a download button in the UI to indicate 'already downloaded' state.
    """
    already = download_registry.is_already_downloaded(sc_track_id)
    return {"status": "ok", "data": {"sc_track_id": sc_track_id, "already_downloaded": already}}


@app.delete("/api/soundcloud/history/{sc_track_id}", dependencies=[Depends(require_session)])
async def delete_history_entry(sc_track_id: str):
    """
    Remove a registry entry to allow re-download (e.g. for failed entries).
    Does NOT delete the file from disk.
    """
    ok = download_registry.delete_entry(sc_track_id)
    if not ok:
        raise HTTPException(status_code=500, detail="Failed to delete registry entry.")
    return {"status": "ok", "data": {"deleted": sc_track_id}}


class ScAuthTokenReq(BaseModel):
    """SoundCloud OAuth handoff from the Tauri login flow.

    `token` empty = logout (every stored credential is dropped). `refresh_token` and
    `expires_in` are optional so an older frontend's single-field body still parses —
    without a refresh token the session simply cannot renew itself, and `auth-status`
    reports that as `refreshable: false` rather than pretending otherwise.
    """

    token: str
    refresh_token: str | None = _Field(default=None, max_length=2048)
    expires_in: int | None = _Field(default=None, ge=60, le=86400)


@app.post("/api/soundcloud/auth-token", dependencies=[Depends(require_session)])
@rate_limit(steady=5.0, burst=10, key_mode="both")
async def set_soundcloud_auth_token(request: Request, r: ScAuthTokenReq):
    """
    EC7/EC13: Persist the SC OAuth credentials in the OS keyring (not in cookies or
    JSON). Frontend detects auth state via 401 responses on subsequent requests, not
    via cookies — bearer-in-header is the only authenticated transport.

    The response never echoes any token material — not the access token, not the
    refresh token. `persistent: false` means the keyring refused the blob, so the
    session lives in the legacy key alone and cannot renew itself silently.
    """
    token = r.token.strip()
    refresh_token = (r.refresh_token or "").strip()

    # EC13: Token format validation.
    # SoundCloud OAuth 2.1 issues JWT access tokens that are typically 400–900+ chars.
    # Upper bound is 2048 to safely accept any standard JWT while blocking clearly
    # malformed payloads (e.g. accidental HTML page bodies > 2 KB).
    if token:
        token_len = len(token)
        is_ascii = token.isascii()
        if not (10 <= token_len <= 2048 and is_ascii):
            # EC10: Log the exact rejection reason so future failures are debuggable.
            reason = (
                f"length={token_len} (must be 10–2048)"
                if not (10 <= token_len <= 2048)
                else "contains non-ASCII characters"
            )
            logger.warning(f"[SC] /api/soundcloud/auth-token rejected: {reason}")
            raise HTTPException(status_code=400, detail=f"Invalid token format: {reason}")

    if refresh_token and not refresh_token.isascii():
        logger.warning("[SC] /api/soundcloud/auth-token rejected: refresh_token not ASCII")
        raise HTTPException(
            status_code=400, detail="Invalid refresh_token format: contains non-ASCII characters"
        )

    if token:
        result = sc_auth.store_tokens(token, refresh_token or None, r.expires_in)
        logger.info(
            "op=sc_auth_token outcome=stored persistent=%s refreshable=%s",
            result.persistent,
            result.tokens.refresh_token is not None,
        )
        return {
            "status": "success",
            "persistent": result.persistent,
            "refreshable": result.tokens.refresh_token is not None,
        }

    # Empty token → clear credentials (logout)
    sc_auth.clear_tokens()
    logger.info("op=sc_auth_token outcome=cleared")
    return {"status": "success", "persistent": False, "refreshable": False}


@app.post("/api/soundcloud/refresh", dependencies=[Depends(require_session)])
@rate_limit(steady=5.0, burst=10, key_mode="both")
async def refresh_soundcloud_token(request: Request):
    """Renew the stored SoundCloud access token from the stored refresh token.

    Backend-owned and single-flight (`soundcloud_auth.refresh`) because SoundCloud
    rotates the refresh token on every use — two parallel refreshes would burn each
    other's token. The stored access token is passed as `stale_token`, so a caller
    that lost the race gets the winner's token back instead of a second POST.

    No token material is ever returned. Outcomes:
      - 200 `{"status": "refreshed"}` — a valid access token is stored.
      - 401 `{"status": "expired"}` — SoundCloud rejected the refresh token, or none
        was stored. The keyring is already cleared; the user must sign in again.
      - 503 `{"status": "unavailable"}` — SoundCloud was unreachable. The stored
        login is untouched; retrying later is the right move.
    """

    def _renew() -> None:
        stored = sc_auth.load_tokens()
        sc_auth.refresh(stale_token=stored.access_token if stored else None)

    try:
        await asyncio.to_thread(_renew)
    except AuthExpiredError:
        return JSONResponse(
            status_code=401, content={"status": "expired", "detail": "auth_expired"}
        )
    except sc_auth.TransientRefreshError as exc:
        return JSONResponse(
            status_code=503,
            content={"status": "unavailable", "detail": safe_error_message(exc)},
        )
    return {"status": "refreshed"}


@app.get("/api/soundcloud/auth-status")
async def get_soundcloud_auth_status() -> dict[str, object]:
    """Local-only probe: what does the OS keyring hold for SoundCloud?

    No token material, no api.soundcloud.com round-trip. The frontend uses this on
    mount to decide "Connect" vs "Signed in" without paying the 100-500 ms /me
    round-trip or tripping the global sc:auth-expired interceptor every render.

    `refreshable` says whether a refresh token is stored — only then may the UI claim
    the session renews itself. `expires_in_s` is the remaining life of the stored
    access token, floored at 0; `null` means unknown (a legacy-key-only session, which
    carries no expiry), never "fresh".

    Unauthenticated to match the other read-only SC GET endpoints.
    """
    try:
        state = sc_auth.token_status()
    except Exception as exc:
        # Keyring backend unavailable (locked session, missing libsecret) —
        # degrade to "not authenticated" so the UI shows the login button
        # instead of a 500 error.
        logger.warning("[SC] auth-status keyring lookup failed: %s", type(exc).__name__)
        state = {"authenticated": False, "refreshable": False, "source": None}
    remaining = state.get("remaining_ttl_s")
    return {
        "status": "ok",
        "data": {
            "authenticated": bool(state["authenticated"]),
            "refreshable": bool(state["refreshable"]),
            "source": state["source"],
            "expires_in_s": max(0, int(remaining)) if remaining is not None else None,
        },
    }


# ─── SoundCloud Playlist Sync API ─────────────────────────────────────────────


class ScSettingsReq(BaseModel):
    sc_sync_folder_id: str | None = None  # Rekordbox playlist ID or None for ROOT


@app.get("/api/soundcloud/settings")
async def get_sc_settings():
    """Return SC-specific settings (sync target folder)."""
    s = SettingsManager.load()
    # Also expose all available local folders for the UI picker
    folders = [
        {"id": pl["ID"], "name": pl["Name"]}
        for pl in (db.playlists or [])
        if str(pl.get("Type")) == "0"  # Type 0 = folder
    ]
    return {
        "sc_sync_folder_id": s.get("sc_sync_folder_id"),
        "available_folders": folders,
    }


@app.put("/api/soundcloud/settings", dependencies=[Depends(require_session)])
async def update_sc_settings(r: ScSettingsReq):
    """Persist SC sync target folder to settings.json."""
    s = SettingsManager.load()
    s["sc_sync_folder_id"] = r.sc_sync_folder_id  # None → ROOT, str → specific folder
    SettingsManager.save(s)
    logger.info(f"[SC] sc_sync_folder_id updated to: {r.sc_sync_folder_id!r}")
    return {"status": "ok", "sc_sync_folder_id": r.sc_sync_folder_id}


@app.get("/api/soundcloud/playlists")
async def get_soundcloud_playlists(request: Request):
    """
    Fetch user playlists + likes + profile from SoundCloud in parallel.

    EC1: Returns empty lists on 0 playlists — never 404.
    EC2: Clears the lru_cache before fetching so a fresh token always hits the SC API.
    EC3: RateLimitError from _sc_get is surfaced as 429.
    ROOT CAUSE FIX: SoundCloud 404s on /me and /users/{id}/playlists (bad client_id
    or invalid token) now raise AuthExpiredError instead of leaking the raw
    "404 Client Error: Not Found" string to the frontend toast.
    """
    auth_token = await asyncio.to_thread(_sc_access_token)

    if not auth_token:
        logger.warning("[SC] /api/soundcloud/playlists: no auth token in keyring — returning 401.")
        raise HTTPException(401, detail="auth_expired")

    # EC2: Invalidate lru_cache so a freshly-rotated token always fetches live data.
    SoundCloudPlaylistAPI.get_playlists.cache_clear()
    SoundCloudPlaylistAPI.get_likes.cache_clear()

    logger.info("[SC] Fetching playlists + user profile from SoundCloud (parallel).")

    import functools
    import time as pytime

    start_time = pytime.time()

    try:
        # asyncio.gather: runs profile + playlists + likes concurrently on the thread pool.
        # This is faster and prevents slow SC servers from stalling the event loop.
        logger.info("[SC] Starting parallel fetch for user profile, playlists, and likes...")

        profile, playlists, likes = await asyncio.gather(
            asyncio.to_thread(SoundCloudPlaylistAPI.get_user_profile, auth_token),
            asyncio.to_thread(functools.partial(SoundCloudPlaylistAPI.get_playlists, auth_token)),
            asyncio.to_thread(functools.partial(SoundCloudPlaylistAPI.get_likes, auth_token)),
        )

        duration = pytime.time() - start_time
        logger.info(
            f"[SC] Parallel fetch completed in {duration:.2f}s. "
            f"Results: user='{profile.get('username')}', "
            f"playlists={len(playlists)}, likes={likes.get('track_count', 0)} tracks."
        )
        return {
            "status": "success",
            "user": profile,
            "playlists": playlists,
            # True: SoundCloud has more playlists than these.
            "playlists_truncated": getattr(playlists, "truncated", False),
            "likes": likes,
        }

    except AuthExpiredError as e:
        logger.warning(f"[SC] Auth expired / invalid token on playlists fetch: {e}")
        raise HTTPException(401, detail="auth_expired")

    except RateLimitError as e:
        logger.warning(f"[SC] Rate limited on playlists fetch: {e}")
        raise HTTPException(429, detail="SoundCloud rate limit hit. Please wait and try again.")

    except Exception as e:
        logger.error(f"[SC] Failed to fetch playlists: {e}", exc_info=True)
        raise _sc_http_error(e) from e


@app.get("/api/soundcloud/me")
async def get_soundcloud_me(request: Request):
    """
    Standalone User Profile endpoint.
    Returns the SC account info (username, avatar) independently of playlists.
    Useful for the account card/header component without re-fetching all playlists.
    """
    auth_token = await asyncio.to_thread(_sc_access_token)
    if not auth_token:
        raise HTTPException(401, detail="auth_expired")

    try:
        import functools

        profile = await asyncio.to_thread(
            functools.partial(SoundCloudPlaylistAPI.get_user_profile, auth_token)
        )
        return {"status": "success", "user": profile}

    except AuthExpiredError as e:
        logger.warning(f"[SC] Auth expired on /me fetch: {e}")
        raise HTTPException(401, detail="auth_expired")

    except RateLimitError as e:
        logger.warning(f"[SC] Rate limited on /me fetch: {e}")
        raise HTTPException(429, detail="SoundCloud rate limit hit. Please wait and try again.")

    except Exception as e:
        logger.error(f"[SC] Failed to fetch user profile: {e}", exc_info=True)
        raise HTTPException(500, safe_error_message(e))


class ScSyncReq(BaseModel):
    playlist_ids: list[int] = []
    include_likes: bool = False


@app.post("/api/soundcloud/sync", dependencies=[Depends(require_session)])
async def sync_soundcloud_playlists(r: ScSyncReq, request: Request):
    """Sync selected SoundCloud playlists. Uses asyncio.Lock to prevent race conditions."""
    # Criterion 10: Race condition guard
    if _sync_lock.locked():
        raise HTTPException(409, "A sync operation is already in progress. Please wait.")

    await asyncio.to_thread(_reject_while_rekordbox_runs, "syncing SoundCloud playlists")

    auth_token = await asyncio.to_thread(_sc_access_token)
    if not auth_token:
        raise HTTPException(400, "SoundCloud auth token not configured")

    if not db.active_db:
        raise HTTPException(400, "No active library loaded")

    async with _sync_lock:
        try:
            engine = SoundCloudSyncEngine(db)
            all_playlists = await asyncio.to_thread(SoundCloudPlaylistAPI.get_playlists, auth_token)
            to_sync = [pl for pl in all_playlists if pl["id"] in r.playlist_ids]

            if r.include_likes:
                to_sync.append(SC_LIKES_PLAYLIST)

            # Off the event loop: one SC fetch per playlist stalled every other request
            # (2.4 s for two playlists in the PC test, minutes for sync-all).
            results = await asyncio.to_thread(engine.sync_all, to_sync, auth_token)

            total_added = sum(res.get("added", 0) for res in results)
            total_matched = sum(res.get("matched", 0) for res in results)
            total_unmatched = sum(res.get("unmatched", 0) for res in results)
            failed = sum(1 for res in results if res.get("errors"))

            return {
                "status": "success",
                "message": f"Synced {len(results)} playlists: {total_added} tracks added, {total_matched} matched, {total_unmatched} not in library"
                + (f", {failed} with errors" if failed else ""),
                "results": results,
            }
        except AuthExpiredError as e:
            logger.warning(f"[SC] Auth expired during sync: {e}")
            raise HTTPException(401, detail="auth_expired")
        except Exception as e:
            logger.error(f"[SC] Sync failed: {e}")
            raise _sc_http_error(e)


class ScPreviewReq(BaseModel):
    playlist_id: int
    is_likes: bool = False


@app.post("/api/soundcloud/preview-matches", dependencies=[Depends(require_session)])
async def preview_soundcloud_matches(r: ScPreviewReq, request: Request):
    """
    Dry-run: returns per-track fuzzy match details for a given SC playlist.
    Does NOT write anything to the database.
    Used by the Inspector Panel in the frontend.
    """
    auth_token = await asyncio.to_thread(_sc_access_token)
    if not auth_token:
        raise HTTPException(401, detail="auth_expired")
    if not db.active_db:
        raise HTTPException(400, "No active library loaded")

    try:
        engine = SoundCloudSyncEngine(db)

        if r.is_likes:
            playlist_data = SC_LIKES_PLAYLIST
        else:
            all_pls = await asyncio.to_thread(SoundCloudPlaylistAPI.get_playlists, auth_token)
            playlist_data = next((pl for pl in all_pls if pl["id"] == r.playlist_id), None)
            if not playlist_data:
                raise HTTPException(404, f"Playlist {r.playlist_id} not found")

        matches = await asyncio.to_thread(engine.preview_matches, playlist_data, auth_token)
        matched = sum(1 for m in matches if m["status"] == "matched")
        unmatched = sum(1 for m in matches if m["status"] == "unmatched")
        dead = sum(1 for m in matches if m["status"] == "dead")

        return {
            "playlist_title": playlist_data.get("title", ""),
            "total": len(matches),
            "truncated": matches.truncated,
            "matched": matched,
            "unmatched": unmatched,
            "dead": dead,
            "matches": matches,
        }
    except HTTPException:
        raise
    except AuthExpiredError:
        raise HTTPException(401, detail="auth_expired")
    except Exception as e:
        logger.error(f"[SC] preview-matches failed: {e}", exc_info=True)
        raise _sc_http_error(e)


@app.post("/api/soundcloud/sync-all", dependencies=[Depends(require_session)])
async def sync_all_soundcloud(request: Request):
    """Sync ALL SoundCloud playlists + likes. Uses asyncio.Lock to prevent race conditions."""
    if _sync_lock.locked():
        raise HTTPException(409, "A sync operation is already in progress. Please wait.")

    await asyncio.to_thread(_reject_while_rekordbox_runs, "syncing SoundCloud playlists")

    auth_token = await asyncio.to_thread(_sc_access_token)
    if not auth_token:
        raise HTTPException(400, "SoundCloud auth token not configured")

    if not db.active_db:
        raise HTTPException(400, "No active library loaded")

    async with _sync_lock:
        try:
            engine = SoundCloudSyncEngine(db)
            all_playlists = await asyncio.to_thread(SoundCloudPlaylistAPI.get_playlists, auth_token)
            truncated = getattr(all_playlists, "truncated", False)
            all_playlists.append(SC_LIKES_PLAYLIST)

            results = await asyncio.to_thread(engine.sync_all, all_playlists, auth_token)
            total_added = sum(res.get("added", 0) for res in results)
            failed = sum(1 for res in results if res.get("errors"))
            return {
                "status": "success",
                "message": f"Synced all {len(results)} playlists: {total_added} tracks added"
                + (f", {failed} with errors" if failed else "")
                + (". The list of playlists from SoundCloud was not complete" if truncated else ""),
                "playlists_truncated": truncated,
                "results": results,
            }
        except AuthExpiredError as e:
            logger.warning(f"[SC] Auth expired during sync-all: {e}")
            raise HTTPException(401, detail="auth_expired")
        except Exception as e:
            logger.error(f"[SC] Sync-all failed: {e}")
            raise _sc_http_error(e)


class ScMergeReq(BaseModel):
    playlist_ids: list[int]
    merged_name: str
    delete_originals: bool = False  # Originals deleted ONLY after full verification


def _sc_playlist_track_ids(pid: str) -> list[str]:
    """Every track id in a local playlist, read fresh. Raises when it cannot be read.

    Not ``db.get_playlist_tracks`` / ``db.get_playlist_track_ids``: they leave out hidden
    streaming tracks or answer a failed read with an empty list, and the merge would take
    both for "nothing to lose".
    """
    backend = db.active_db
    rbox_db = getattr(backend, "db", None)
    if rbox_db is not None:
        return [str(s.content_id) for s in rbox_db.get_playlist_songs(str(pid)) if s.content_id]
    tracks = backend.get_playlist_tracks(str(pid))
    return [str(t.get("ID") or t.get("id") or t.get("TrackID")) for t in tracks]


def _sc_entries_without_track(pid: str) -> int:
    """Entries of a local playlist that name no track of the library. Only XML lists hold any.

    No track, so a merge cannot carry them over; deleting their list would lose them.
    """
    count = getattr(db.active_db, "entries_without_track", None)
    return count(pid) if count else 0


def _sc_merge_originals(sources: list[dict], merged_pid: str) -> tuple[dict[str, str], str | None]:
    """The local lists behind ``sources`` as {id: name}, and why none may be deleted.

    A source that was never synced has none. The merged list is never its own original,
    folders and smart lists are never one.
    """
    originals: dict[str, str] = {}
    for name in dict.fromkeys(f"SC_{pl['title']}" for pl in sources):
        pids = [
            str(p["ID"])
            for p in db.playlists
            if p.get("Name") == name and str(p.get("Type", "1")) not in ("0", "4")
        ]
        if len(pids) > 1:
            return {}, f"There are {len(pids)} local playlists named '{name}' — originals kept."
        if pids and pids[0] != merged_pid:
            originals[pids[0]] = name
    return originals, None


def _sc_carry_over(
    originals: dict[str, str], merged_pid: str, matched_ids: set[str]
) -> tuple[int, str | None]:
    """Append what only the originals hold, then prove on a fresh read that nothing is missing.

    Returns the number of added tracks and why no original may be deleted (None: all may).
    """
    added = 0
    try:
        own_ids = {pid: _sc_playlist_track_ids(pid) for pid in originals}
        present = set(_sc_playlist_track_ids(merged_pid))
        for pid, name in originals.items():
            for tid in own_ids[pid]:
                if tid in present:
                    continue
                if not db.add_track_to_playlist(merged_pid, tid):
                    return added, f"Track {tid} of '{name}' could not be added — originals kept."
                present.add(tid)
                added += 1
        after = set(_sc_playlist_track_ids(merged_pid))
        left_behind = {pid: _sc_entries_without_track(pid) for pid in originals}
    except Exception as e:
        logger.error("op=sc_merge_verify playlist=%s outcome=failed err=%s", merged_pid, e)
        return added, f"Re-read of the playlists failed: {safe_error_message(e)} — originals kept."

    for pid, name in originals.items():
        if missing := set(own_ids[pid]) - after:
            return added, (
                f"Verification FAILED for '{name}': "
                f"{len(missing)} track(s) absent from merged playlist — originals kept."
            )
        if n := left_behind[pid]:
            return added, (
                f"'{name}' has {n} {'entry' if n == 1 else 'entries'} whose track is not in the "
                "library and cannot be merged — originals kept."
            )
    if missing := matched_ids - after:
        return added, (
            f"{len(missing)} matched track(s) absent from merged playlist — originals kept."
        )
    return added, None


# How long a merge holds the write lock in one go, and the gap after it. An add takes about
# 0.3 s in live mode, and a playlist edit that waits gives up after 10 s (api.js) although
# it is still written, so the user repeats it.
_SC_MERGE_HOLD_S = 1.0
_SC_MERGE_GAP_S = 0.05


def _sc_merge_target(merged_name: str) -> dict[str, Any]:
    """The plain playlist to merge into, created when there is none. Caller holds db_lock."""
    named = [pl for pl in db.playlists if pl.get("Name") == merged_name]
    for pl in named:
        if str(pl.get("Type", "1")) not in ("0", "4"):
            return pl
    if named:
        raise HTTPException(409, f"'{merged_name}' is a folder or smart list, choose another name")
    if not hasattr(db, "create_playlist"):
        raise HTTPException(500, "Database does not support create_playlist")
    target = db.create_playlist(merged_name)
    if not target:
        raise HTTPException(500, "Could not create merged playlist")
    return target


def _sc_check_merge_goes_on(library: tuple, merged_pid: str, added: int) -> None:
    """Between two holds of db_lock others may write: 409 when the merge lost its ground."""
    if db.library_mark() != library:
        lost = "The library was changed during the merge"
    elif not any(str(p["ID"]) == merged_pid for p in db.playlists):
        lost = "The merged playlist was deleted during the merge"
    else:
        return
    raise HTTPException(
        409, f"{lost}. It stopped after {added} added track(s), no original was deleted."
    )


def _sc_add_in_groups(library: tuple, merged_pid: str, track_ids: list[str]) -> int:
    """Add what the merged list lacks, letting other writers in between. Returns the count."""
    pending = list(dict.fromkeys(track_ids))
    ours: set[str] = set()
    while pending:
        with db_lock():
            _sc_check_merge_goes_on(library, merged_pid, len(ours))
            # Live mode adds a track that is already there a second time.
            present = set(ours)
            try:
                present.update(_sc_playlist_track_ids(merged_pid))
            except Exception as e:
                logger.warning("op=sc_merge_existing_tracks playlist=%s err=%s", merged_pid, e)
            until = time.monotonic() + _SC_MERGE_HOLD_S
            while pending:
                tid = pending.pop(0)
                if tid not in present:
                    if db.add_track_to_playlist(merged_pid, tid):
                        ours.add(tid)
                    else:
                        logger.warning(f"[SC] add_track_to_playlist failed: tid={tid}")
                if time.monotonic() >= until:
                    break
        time.sleep(_SC_MERGE_GAP_S)
    return len(ours)


def _merge_sc_sources(r: ScMergeReq, sources: list[dict], sc_tracks_of: dict) -> dict[str, Any]:
    """The library side of a merge. Blocking; other writers get in between groups of adds."""
    engine = SoundCloudSyncEngine(db)
    library = db.library_mark()  # before the tracks are read: the matches are ids of this one
    local_tracks = db.tracks if hasattr(db, "tracks") else {}
    matches: list[str] = []
    for pl in sources:
        for sc_track in sc_tracks_of[pl["id"]]:
            matched = engine._fuzzy_match_track(
                sc_track.get("title", ""),
                sc_track.get("artist", ""),
                local_tracks,
                sc_track.get("duration"),
            )
            if matched:
                matches.append(matched)

    merged_name = f"SC_{r.merged_name}"
    with db_lock():
        if db.library_mark() != library:
            raise HTTPException(
                409, "The library was changed during the merge, nothing was merged."
            )
        # ── 1. Resolve or create merged target playlist ────────────────────────
        merged_pid = str(_sc_merge_target(merged_name)["ID"])
        logger.info(
            f"[SC] Merging into '{merged_name}' (pid={merged_pid}), delete_originals={r.delete_originals}"
        )

        # The originals are fixed by id before anything is added.
        originals: dict[str, str] = {}
        skipped_deletion_reason = None
        if r.delete_originals:
            originals, skipped_deletion_reason = _sc_merge_originals(sources, merged_pid)
        only_local: list[str] = []
        try:
            for pid in originals:
                only_local += _sc_playlist_track_ids(pid)
        except Exception as e:  # step 3 reads them again and then keeps the originals
            logger.warning("op=sc_merge_read_originals playlist=%s err=%s", merged_pid, e)

    # ── 2. Add the matched tracks, then what only the originals hold ───────────
    added = _sc_add_in_groups(library, merged_pid, matches + only_local)

    # ── 3. In one hold: carry over the rest, verify, then delete ───────────────
    deleted_playlists: list[str] = []
    if originals:
        with db_lock():
            _sc_check_merge_goes_on(library, merged_pid, added)
            carried, skipped_deletion_reason = _sc_carry_over(originals, merged_pid, set(matches))
            added += carried
            if skipped_deletion_reason is None:
                kept = []
                for pid, name in originals.items():
                    if db.delete_playlist(pid):
                        deleted_playlists.append(name)
                        logger.info(f"[SC] Deleted original: {name}")
                    else:
                        kept.append(name)
                if kept:
                    skipped_deletion_reason = "Could not delete " + ", ".join(
                        f"'{n}'" for n in kept
                    )
    if skipped_deletion_reason:
        logger.error(f"[SC] {skipped_deletion_reason}")

    return {
        "status": "success",
        "message": (
            f"Merged {len(sources)} playlist(s) into '{merged_name}': {added} tracks added"
            + (f". Deleted: {deleted_playlists}" if deleted_playlists else "")
            + (f". ⚠️ {skipped_deletion_reason}" if skipped_deletion_reason else "")
        ),
        "playlist_name": merged_name,
        "tracks_added": added,
        "deleted_playlists": deleted_playlists,
        "skipped_deletion_reason": skipped_deletion_reason,
    }


@app.post("/api/soundcloud/merge", dependencies=[Depends(require_session)])
async def merge_soundcloud_playlists(r: ScMergeReq, request: Request):
    """
    Merge multiple SoundCloud playlists into one local playlist.

    Safety: with delete_originals=True a local SC_<title> list goes only once every track
    of it, also one that is no longer on SoundCloud, is in the merged playlist. An entry
    whose track is not in the library (XML mode) cannot be merged. One failed check keeps
    all of them. Ids SoundCloud did not return come back as
    `missing_playlist_ids`; their local lists stay.
    """
    if _sync_lock.locked():
        raise HTTPException(409, "A sync operation is already in progress. Please wait.")

    await asyncio.to_thread(_reject_while_rekordbox_runs, "merging SoundCloud playlists")

    auth_token = await asyncio.to_thread(_sc_access_token)
    if not auth_token:
        raise HTTPException(400, "SoundCloud auth token not configured")

    if not db.active_db:
        raise HTTPException(400, "No active library loaded")

    async with _sync_lock:
        try:
            # Read every source first: a failed fetch ends the merge here, before the
            # library is touched, so it cannot half-fill the target.
            all_playlists = await asyncio.to_thread(SoundCloudPlaylistAPI.get_playlists, auth_token)
            wanted = {str(i) for i in r.playlist_ids}
            sources = [pl for pl in all_playlists if str(pl["id"]) in wanted]
            if not sources:
                raise HTTPException(
                    404,
                    "None of the selected playlists was found on SoundCloud. Nothing was merged.",
                )
            found = {str(pl["id"]) for pl in sources}
            sc_tracks_of: dict = {}
            for pl in sources:
                sc_tracks_of[pl["id"]] = await asyncio.to_thread(
                    SoundCloudPlaylistAPI.get_full_playlist_tracks,
                    pl["id"],
                    auth_token,
                )
            result = await asyncio.to_thread(_merge_sc_sources, r, sources, sc_tracks_of)
            missing = [i for i in dict.fromkeys(r.playlist_ids) if str(i) not in found]
            return {**result, "missing_playlist_ids": missing}
        except HTTPException:
            raise
        except AuthExpiredError as e:
            logger.warning(f"[SC] Auth expired during merge: {e}")
            raise HTTPException(401, detail="auth_expired") from e
        except Exception as e:
            logger.error(f"[SC] Merge failed: {e}", exc_info=True)
            raise _sc_http_error(e) from e


# ═══════════════════════════════════════════════════════════════════════════════
#  USB PLAY-COUNT SYNC
# ═══════════════════════════════════════════════════════════════════════════════


class PlayCountResolveItem(BaseModel):
    """A single conflict resolution for the play-count sync."""

    track_id: str
    strategy: str  # "take_max" | "take_pc" | "take_usb" | "sum"
    pc_count: int = 0
    usb_count: int = 0
    pc_last_played: float = 0.0
    usb_last_played: float = 0.0


class PlayCountResolveRequest(BaseModel):
    resolutions: list[PlayCountResolveItem] = []
    usb_root: str
    usb_xml_path: str = ""
    device_id: str | None = None  # the stick `usb_root` has to be, else 409
    # Add the new plays of the stick's own history; the server reads them again.
    history: bool = False


@app.get("/api/usb/playcount/diff")
def usb_playcount_diff(usb_root: str, usb_xml_path: str = "", device_id: str | None = None):
    """
    Plays on a USB drive against the play counts of the PC library.

    `source` "history": a player recorded sessions on the stick. `auto` holds one row per
    track played since the last sync (PC count + new plays), `history` the sessions.
    `source` "xml": no session on the stick, but the XML this app writes: the three-way
    diff of both counts. `source` "none": neither.
    With `device_id`: 409 when `usb_root` is not where that stick is mounted now.

    Returns:
      {status, data: {source, auto: [...], conflicts: [...], last_sync_ts, history,
       warnings: [...], can_apply}}
    """
    logger.info("[USB-PC] playcount diff: usb_root=%s xml=%s", usb_root, usb_xml_path)
    if not db.loaded:
        raise HTTPException(status_code=400, detail="Library not loaded")
    root = stick_root(usb_root)
    _require_stick_root(device_id, root, usb_xml_path)
    try:
        stick = read_stick_plays(root)
        live = _live_master_db_path() is not None
        if stick.sessions:
            plays = new_plays(root, db, stick)
            result = {
                "source": "history",
                "auto": list(plays.tracks.values()),
                "conflicts": [],
                "last_sync_ts": plays.last_sync_ts,
                "history": plays.as_diff(),
                "can_apply": live,
            }
        else:
            last_sync_ts = float(load_usb_sync_meta(usb_root).get("last_sync_ts", 0.0))
            usb_tracks = read_usb_xml_playcounts(usb_xml_path) if usb_xml_path else []
            result = {
                **diff_playcounts(library_tracks(db), usb_tracks, last_sync_ts),
                "source": "xml" if usb_tracks else "none",
                "last_sync_ts": last_sync_ts,
                "history": None,
                "can_apply": True,
            }
        return {"status": "ok", "data": {**result, "warnings": stick.warnings}}
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("[USB-PC] playcount diff error: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/usb/playcount/resolve", dependencies=[Depends(require_session)])
async def usb_playcount_resolve(body: PlayCountResolveRequest):
    """
    Commit resolved play counts to the PC database and the USB XML.

    Writes to the live library's master.db via rbox (best-effort, under ``db_lock``) and
    patches the USB XML atomically. Updates the sync metadata timestamp on success.
    Live mode: 409 while Rekordbox runs. XML library: no master.db, so only the USB XML
    is patched and ``pc_db_skipped`` is true.

    ``history: true`` ignores ``resolutions``: the new plays of the stick's history are
    read again and added to master.db (``new_plays`` in the result). On the stick only
    the app's own sync file changes. 409 without a live library.

    With ``device_id``: 409 when ``usb_root`` is not where that stick is mounted now.

    Request body: {resolutions: [...], usb_root, usb_xml_path, device_id, history}
    Returns: {status, data: {committed, usb_updated, pc_db_skipped, errors}}
    """
    _reject_while_rekordbox_runs("syncing play counts")
    if body.history:
        master_db = _require_live_master_db("Counting plays")
    # In a thread: it scans the drives.
    root = stick_root(body.usb_root)
    await asyncio.to_thread(_require_stick_root, body.device_id, root, body.usb_xml_path)
    live_db_path = _live_master_db_path()
    pc_db_path = str(live_db_path) if live_db_path is not None else None
    logger.info(
        "[USB-PC] playcount resolve: %d resolutions, usb_root=%s",
        len(body.resolutions),
        body.usb_root,
    )
    try:
        resolutions_dicts = [r.model_dump() for r in body.resolutions]

        def _resolve() -> dict:
            if body.history:
                return add_new_plays(root, db, master_db)
            return resolve_playcounts(resolutions_dicts, pc_db_path, body.usb_xml_path)

        result = await asyncio.get_event_loop().run_in_executor(None, _resolve)
        # The next diff reads the library cache, not master.db.
        for tid, count in result.get("pc_counts", {}).items():
            if tid in db.tracks:
                db.tracks[tid]["PlayCount"] = count
        if body.history:
            return {"status": "ok", "data": result}

        # Update sync metadata timestamp
        meta = load_usb_sync_meta(body.usb_root)
        meta["last_sync_ts"] = time.time()
        try:
            save_usb_sync_meta(body.usb_root, meta)
        except Exception as meta_exc:
            logger.warning("[USB-PC] could not save sync meta: %s", meta_exc)
            result.setdefault("errors", []).append(f"Sync meta not saved: {meta_exc}")

        return {"status": "ok", "data": result}
    except HTTPException:
        raise
    except PlayHistoryError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except Exception as exc:
        logger.error("[USB-PC] playcount resolve error: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=str(exc))


# ═══════════════════════════════════════════════════════════════════════════════
#  PHRASE & AUTO-CUE GENERATOR
# ═══════════════════════════════════════════════════════════════════════════════


class PhraseGenerateRequest(BaseModel):
    """Request to generate phrase cues for a track."""

    track_id: int
    phrase_length: int | None = 16  # bars
    align_downbeat: bool = False


class PhraseCommitRequest(BaseModel):
    """Request to commit generated cues to the DB."""

    track_id: int
    cues: list[dict[str, Any]]


@app.post("/api/phrase/generate", dependencies=[Depends(require_session)])
async def phrase_generate(body: PhraseGenerateRequest):
    """
    Generate phrase-aligned cue points for a track.

    Uses stored beat grid from the Rekordbox DB.  Falls back to returning
    an empty list if the track has not been analysed.

    Request body: {track_id, phrase_length?, align_downbeat?}
    Returns: {status, data: {cues: [...]}}
    """
    logger.info(
        "[PHRASE] generate: track_id=%d phrase_length=%d",
        body.track_id,
        body.phrase_length or 16,
    )
    try:
        if not db.loaded:
            raise HTTPException(status_code=400, detail="Library not loaded")

        phrase_len = body.phrase_length or 16
        if phrase_len not in (8, 16, 32):
            raise HTTPException(
                status_code=400,
                detail=f"phrase_length must be 8, 16, or 32 — got {phrase_len}",
            )

        db_path = _require_live_master_db("Phrase cues")

        # Extract beats in executor so we don't block the event loop
        beats = await asyncio.get_event_loop().run_in_executor(
            None,
            lambda: extract_beats_from_db(body.track_id, db_path),
        )

        if not beats:
            logger.warning("[PHRASE] no beats for track_id=%d", body.track_id)
            return {
                "status": "ok",
                "data": {"cues": [], "warning": "No beat grid found — analyse track first"},
            }

        # Try to detect downbeat to align the phrase grid
        track_path = ""
        try:
            track_details = db.get_track_details(str(body.track_id))
            track_path = track_details.get("Location") or track_details.get("path") or ""
        except Exception:
            pass

        # Off by default, as in the batch: the grid already starts on Rekordbox's
        # first downbeat, and the loudest-of-8-beats guess can move it off the bar.
        if body.align_downbeat and track_path:
            downbeat_t = await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: detect_first_downbeat(track_path, beats),
            )
            # Trim beats before detected downbeat
            beats = [b for b in beats if b >= downbeat_t - 0.01]

        cues = generate_phrase_cues(beats, phrase_length=phrase_len * BEATS_PER_BAR)
        logger.info("[PHRASE] generated %d cues for track_id=%d", len(cues), body.track_id)
        return {"status": "ok", "data": {"cues": cues}}

    except HTTPException:
        raise
    except Exception as exc:
        logger.error("[PHRASE] generate error: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/phrase/commit", dependencies=[Depends(require_session)])
async def phrase_commit(body: PhraseCommitRequest):
    """
    Write phrase markers as Rekordbox MEMORY cues into the track's ANLZ files.

    Non-destructive: only the memory-cue tags are replaced (beat grid, waveform
    and hot cues are preserved). The track must already be analysed.

    Request body: {track_id, cues}
    Returns: {status, data: {written: int}}
    """
    logger.info("[PHRASE] commit: track_id=%d cues=%d", body.track_id, len(body.cues))
    try:
        if not db.loaded:
            raise HTTPException(status_code=400, detail="Library not loaded")

        db_path = _require_live_master_db("Phrase cues")

        result = await asyncio.get_event_loop().run_in_executor(
            None,
            lambda: commit_phrase_cues(body.track_id, body.cues, db_path),
        )

        written = int(result.get("written", 0))
        logger.info("[PHRASE] committed %d memory cues for track_id=%d", written, body.track_id)
        return {"status": "ok", "data": {"written": written}}

    except PhraseNotAnalysedError as exc:
        logger.warning("[PHRASE] commit skipped (not analysed): %s", exc)
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        logger.error("[PHRASE] commit runtime error: %s", exc)
        raise HTTPException(status_code=503, detail=str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("[PHRASE] commit error: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=str(exc))


# ── Phrase batch (background job over many tracks) ──────────────────────────────

# In-memory job store for background phrase-batch jobs (sibling of _dup_jobs,
# declared in the duplicate-finder section below; kept here so the whole phrase
# batch surface is in one place).
# {job_id: {status, total, done, percent, eta_seconds, current_track,
#           succeeded, skipped, failed, errors, errors_truncated, ...}}
_phrase_jobs: dict[str, dict[str, Any]] = {}

# Single-flight guard: only one phrase batch runs at a time (ANLZ writes are
# serial + heavy). Lock asymmetry is intentional: it is *acquired* in the
# /api/phrase/batch/start handler (so the 409 check + acquire are atomic against
# the request) and *released* in _run_phrase_batch's finally block.
_phrase_batch_lock = asyncio.Lock()

_PHRASE_ERROR_CAP = 200  # max per-track error records kept in a job


class PhraseScope(BaseModel):
    """Selection of tracks a phrase batch should run over."""

    kind: str  # "single" | "playlist" | "selection" | "collection"
    track_id: int | None = None
    playlist_id: str | None = None
    track_ids: list[int] | None = None


class PhraseBatchStartRequest(BaseModel):
    """Start a background phrase-cue batch over a scope of tracks."""

    scope: PhraseScope
    phrase_length: int = 16  # bars
    align_downbeat: bool = False
    include_bar_markers: bool = False


class PhraseBatchCancelRequest(BaseModel):
    """Cancel a running phrase batch by job id."""

    job_id: str


def _phrase_track_fields(t: dict[str, Any]) -> dict[str, Any] | None:
    """Map a library track dict to {id, title, path}.

    Key shapes differ by DB mode (verified against app/live_database.py and
    app/database.py): live mode → ID/Title/path, xml mode → id/Title/path.
    Fallbacks (TrackID/Name/Location) cover older/raw shapes defensively.
    Returns None when no usable integer id can be derived.
    """
    raw_id = t.get("ID") or t.get("id") or t.get("TrackID")
    if raw_id is None:
        return None
    try:
        tid = int(raw_id)
    except (TypeError, ValueError):
        return None
    title = t.get("Title") or t.get("Name") or ""
    path = t.get("path") or t.get("Location") or ""
    return {"id": tid, "title": str(title), "path": str(path)}


def resolve_track_scope(scope: PhraseScope) -> list[dict[str, Any]]:
    """Resolve a PhraseScope to a de-duped list of {id, title, path}.

    Uses the in-process `db` facade. Folder recursion for playlists is handled
    inside db.get_playlist_tracks(). Returns [] when nothing matches.
    """
    raw: list[dict[str, Any]] = []

    if scope.kind == "single":
        if scope.track_id is None:
            raise HTTPException(status_code=400, detail="scope.track_id required for kind=single")
        details = db.get_track_details(str(scope.track_id))
        if details:
            raw = [details]

    elif scope.kind == "playlist":
        if not scope.playlist_id:
            raise HTTPException(
                status_code=400, detail="scope.playlist_id required for kind=playlist"
            )
        raw = db.get_playlist_tracks(scope.playlist_id) or []

    elif scope.kind == "selection":
        if not scope.track_ids:
            raise HTTPException(
                status_code=400, detail="scope.track_ids required for kind=selection"
            )
        wanted = {int(x) for x in scope.track_ids}
        for t in db.get_all_tracks() or []:
            mapped = _phrase_track_fields(t)
            if mapped and mapped["id"] in wanted:
                raw.append(t)

    elif scope.kind == "collection":
        raw = db.get_all_tracks() or []

    else:
        raise HTTPException(status_code=400, detail=f"Unknown scope.kind: {scope.kind!r}")

    # Map + de-dupe by id, preserving first-seen order.
    seen: set[int] = set()
    out: list[dict[str, Any]] = []
    for t in raw:
        mapped = _phrase_track_fields(t)
        if mapped is None or mapped["id"] in seen:
            continue
        seen.add(mapped["id"])
        out.append(mapped)
    return out


def _phrase_append_error(job: dict[str, Any], tid: int, title: str, reason: str) -> None:
    """Append a per-track error record, capped at _PHRASE_ERROR_CAP."""
    errs = job["errors"]
    if len(errs) < _PHRASE_ERROR_CAP:
        errs.append({"track_id": tid, "title": title, "reason": reason})
    else:
        job["errors_truncated"] = True


async def _run_phrase_batch(
    job_id: str,
    scope_tracks: list[dict[str, Any]],
    phrase_length: int,
    align_downbeat: bool,
    include_bar_markers: bool,
) -> None:
    """Background task: generate + commit phrase memory cues over many tracks.

    Mirrors _run_duplicate_scan. Blocking phrase_generator calls run in the
    default executor so the event loop stays free. Releases _phrase_batch_lock
    in finally (lock acquired in the start handler — see lock comment above).
    """
    loop = asyncio.get_event_loop()
    total = len(scope_tracks)
    started = time.monotonic()
    logger.info("[PHRASE] batch %s: %d tracks (len=%d)", job_id, total, phrase_length)

    job = _phrase_jobs[job_id]
    try:
        live_db_path = _live_master_db_path()
        if live_db_path is None:
            # The start route refused this already; the library left live mode since.
            raise RuntimeError("Phrase cues need a live Rekordbox library")
        db_path = str(live_db_path)
        # One master.db open (SQLCipher key derivation ~0.2 s) for the whole
        # batch instead of two per track. Only dir strings cross threads: an
        # rbox handle used from another thread aborts the process.
        anlz_dirs: dict[int, str | None] | None
        try:
            anlz_dirs = await loop.run_in_executor(
                None, lambda: resolve_anlz_dirs([t["id"] for t in scope_tracks], db_path)
            )
        except Exception as exc:
            logger.warning("[PHRASE] batch %s: ANLZ dir prefetch failed — %s", job_id, exc)
            anlz_dirs = None
        for idx, track in enumerate(scope_tracks):
            if job.get("cancel_requested"):
                logger.info("[PHRASE] batch %s cancelled at %d/%d", job_id, idx, total)
                job["status"] = "cancelled"
                break

            tid = track["id"]
            title = track["title"]
            path = track["path"]
            job["current_track"] = {"id": tid, "title": title}

            try:
                beats = await loop.run_in_executor(
                    None, lambda t=tid: extract_beats_from_db(t, db_path, anlz_dirs=anlz_dirs)
                )
                if not beats:
                    job["skipped"] += 1
                    _phrase_append_error(job, tid, title, "no beatgrid")
                    continue

                if align_downbeat and path:
                    downbeat_t = await loop.run_in_executor(
                        None, lambda p=path, b=beats: detect_first_downbeat(p, b)
                    )
                    beats = [b for b in beats if b >= downbeat_t - 0.01]

                cues = generate_phrase_cues(beats, phrase_length=phrase_length * BEATS_PER_BAR)
                if not any(c.get("type") == "phrase_start" for c in cues):
                    job["skipped"] += 1
                    _phrase_append_error(job, tid, title, "no phrase cues")
                    continue

                await loop.run_in_executor(
                    None,
                    lambda t=tid, c=cues: commit_phrase_cues(
                        t,
                        c,
                        db_path,
                        include_bar_markers=include_bar_markers,
                        anlz_dirs=anlz_dirs,
                    ),
                )
                job["succeeded"] += 1

            except PhraseNotAnalysedError:
                job["skipped"] += 1
                _phrase_append_error(job, tid, title, "not analysed")
            except Exception as exc:
                # One bad track must not kill the batch — recorded + continue.
                logger.warning("[PHRASE] batch %s: track %d failed — %s", job_id, tid, exc)
                job["failed"] += 1
                _phrase_append_error(job, tid, title, str(exc))

            # Progress + ETA after each track (success or skip/fail).
            done = idx + 1
            job["done"] = done
            job["percent"] = round(done / total * 100, 1) if total else 100.0
            elapsed = time.monotonic() - started
            job["eta_seconds"] = (
                round(elapsed / done * (total - done), 1) if 0 < done < total else 0.0
            )

        else:
            # for-loop finished without break → not cancelled.
            job["status"] = "done"

        job["current_track"] = None
        logger.info(
            "[PHRASE] batch %s %s: ok=%d skip=%d fail=%d",
            job_id,
            job["status"],
            job["succeeded"],
            job["skipped"],
            job["failed"],
        )

    except Exception as exc:
        logger.error("[PHRASE] batch %s crashed: %s", job_id, exc, exc_info=True)
        job["status"] = "error"
        job["error"] = str(exc)
    finally:
        # Lock acquired in the start handler; worker owns its release.
        if _phrase_batch_lock.locked():
            _phrase_batch_lock.release()


@app.post("/api/phrase/batch/start", dependencies=[Depends(require_session)])
async def phrase_batch_start(body: PhraseBatchStartRequest, background_tasks: BackgroundTasks):
    """
    Start a background phrase-cue batch over a scope of tracks.

    Returns a job_id immediately. Poll /api/phrase/batch/status?job_id=...
    Only one batch runs at a time (409 while one is in flight).

    Request body: {scope, phrase_length?, align_downbeat?, include_bar_markers?}
    Returns: {status, data: {job_id, total}}
    """
    import uuid

    if not db.loaded:
        raise HTTPException(status_code=400, detail="Library not loaded")

    if body.phrase_length not in (8, 16, 32):
        raise HTTPException(
            status_code=400,
            detail=f"phrase_length must be 8, 16, or 32 — got {body.phrase_length}",
        )

    _require_live_master_db("Phrase cues")

    if _phrase_batch_lock.locked():
        raise HTTPException(status_code=409, detail="A phrase batch is already running")

    scope_tracks = resolve_track_scope(body.scope)
    if not scope_tracks:
        raise HTTPException(status_code=400, detail="No tracks matched the requested scope")

    # Acquire here so the 409 check + acquire are atomic for this request;
    # _run_phrase_batch releases it in finally. Never contended on acquire (we
    # just checked .locked()), so this returns immediately.
    await _phrase_batch_lock.acquire()

    job_id = str(uuid.uuid4())
    _phrase_jobs[job_id] = {
        "status": "running",
        "total": len(scope_tracks),
        "done": 0,
        "percent": 0.0,
        "eta_seconds": 0.0,
        "current_track": None,
        "succeeded": 0,
        "skipped": 0,
        "failed": 0,
        "errors": [],
        "errors_truncated": False,
        "cancel_requested": False,
        "scope_kind": body.scope.kind,
    }
    logger.info(
        "[PHRASE] batch start: job_id=%s kind=%s tracks=%d len=%d downbeat=%s bars=%s",
        job_id,
        body.scope.kind,
        len(scope_tracks),
        body.phrase_length,
        body.align_downbeat,
        body.include_bar_markers,
    )

    background_tasks.add_task(
        _run_phrase_batch,
        job_id,
        scope_tracks,
        body.phrase_length,
        body.align_downbeat,
        body.include_bar_markers,
    )
    return {"status": "ok", "data": {"job_id": job_id, "total": len(scope_tracks)}}


@app.get("/api/phrase/batch/status")
async def phrase_batch_status(job_id: str):
    """
    Poll a phrase batch's status.

    Query params: job_id
    Returns: {status, data: <job>}  (404 if unknown job_id)
    """
    if not job_id or job_id not in _phrase_jobs:
        raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")
    return {"status": "ok", "data": _phrase_jobs[job_id]}


@app.post("/api/phrase/batch/cancel", dependencies=[Depends(require_session)])
async def phrase_batch_cancel(body: PhraseBatchCancelRequest):
    """
    Request cancellation of a running phrase batch.

    The worker stops before the next track and sets status=cancelled.
    Request body: {job_id}
    Returns: {status, data: {cancelled: true}}  (404 if unknown job_id)
    """
    if not body.job_id or body.job_id not in _phrase_jobs:
        raise HTTPException(status_code=404, detail=f"Job not found: {body.job_id}")
    _phrase_jobs[body.job_id]["cancel_requested"] = True
    logger.info("[PHRASE] batch cancel requested: job_id=%s", body.job_id)
    return {"status": "ok", "data": {"cancelled": True}}


# ═══════════════════════════════════════════════════════════════════════════════
#  ACOUSTIC DUPLICATE FINDER
# ═══════════════════════════════════════════════════════════════════════════════

# In-memory job store for background fingerprint jobs (app/duplicate_scan.py fills it):
# {job_id: {"status": "running"|"done"|"cancelled"|"error", "phase", "done", "total",
#           "cached", "failed", "groups": [...], "error": str, "start_time", ...}}
_dup_jobs: dict[str, dict[str, Any]] = {}
_DUP_JOBS_KEPT = 5


class DuplicateScanRequest(BaseModel):
    """Start a background duplicate scan over provided track paths."""

    track_paths: list[str]


class DuplicateCancelRequest(BaseModel):
    """Cancel a running duplicate scan by job id."""

    job_id: str


class DuplicateMergeRequest(BaseModel):
    """Merge a set of duplicate tracks into one master."""

    keep_path: str
    remove_paths: list[str]
    merge_play_counts: bool = True


class DuplicateMergeUndoRequest(BaseModel):
    """Undo one live merge; ``skip_changed`` leaves what was edited since as it is."""

    run_id: str
    skip_changed: bool = False


# Name kept: the remix-detector research doc builds on it.
_fingerprint_python_fallback = fingerprint_pcm_md5

# Each worker thread waits on one ffmpeg decode subprocess + numpy/scipy hashing
# (GIL released). Cap leaves cores for the UI and the analysis pool.
_DUP_SCAN_MAX_WORKERS = 8
# One scan at a time: two scans plus AudioAnalyzer's pool would oversubscribe
# the CPU. Created lazily so it binds to the running loop.
_dup_scan_lock: asyncio.Lock | None = None


def _dup_fingerprint_similarity(fp1: Any, fp2: Any) -> float:
    """Hamming similarity for list[int] (Rust), equality for bytes digests."""
    if isinstance(fp1, list) and isinstance(fp2, list):
        length = min(len(fp1), len(fp2))
        if length < 4:
            return 0.0
        diff = sum(bin(x ^ y).count("1") for x, y in zip(fp1[:length], fp2[:length], strict=True))
        return 1.0 - diff / (length * 32)
    if isinstance(fp1, bytes) and isinstance(fp2, bytes):
        return 1.0 if fp1 == fp2 else 0.0
    return 0.0


def _group_pairwise(
    paths: list[str],
    fingerprints: Mapping[str, Any],
    indices: list[int],
    similarity_threshold: float,
) -> list[tuple[int, dict[str, Any]]]:
    """Greedy first-come grouping over ``indices`` (ascending), O(k^2).

    Returns ``(master index, group)`` pairs so callers can merge partitions
    back into input order.
    """
    visited: set[int] = set()
    groups: list[tuple[int, dict[str, Any]]] = []
    for pos, i in enumerate(indices):
        if i in visited:
            continue
        p1 = paths[i]
        fp1 = fingerprints[p1]
        members = [p1]
        sims: list[float] = []
        for j in indices[pos + 1 :]:
            if j in visited:
                continue
            sim = _dup_fingerprint_similarity(fp1, fingerprints[paths[j]])
            if sim >= similarity_threshold:
                members.append(paths[j])
                sims.append(sim)
                visited.add(j)
        if len(members) > 1:
            avg_sim = sum(sims) / len(sims) if sims else 1.0
            groups.append((i, {"master": p1, "members": members, "similarity": round(avg_sim, 3)}))
    return groups


def _group_duplicates(
    fingerprints: dict[str, Any],
    similarity_threshold: float = 0.85,
) -> list[dict[str, Any]]:
    """
    Group paths by fingerprint similarity.

    For Vec<u32> fingerprints (from Rust):  Hamming similarity, pairwise.
    For bytes fingerprints (fallback):       exact equality, one dict pass (O(n)).

    Args:
        fingerprints: {path: fingerprint}  (fingerprint is list[int] or bytes)
        similarity_threshold: Min similarity to consider tracks duplicates.

    Returns:
        List of groups.  Each group: {"master": path, "members": [path, ...], "similarity": float}
        Groups with only 1 member are omitted. Groups are ordered by their
        master's position in ``fingerprints``; members keep input order.
    """
    paths = list(fingerprints)
    if not 0.0 < similarity_threshold <= 1.0:
        # Digest pairs score exactly 0.0 or 1.0, so only a threshold in (0, 1]
        # makes grouping equal to equality classes.
        everything = list(range(len(paths)))
        return [
            g for _, g in _group_pairwise(paths, fingerprints, everything, similarity_threshold)
        ]

    buckets: dict[bytes, list[int]] = {}
    hamming: list[int] = []
    for i, path in enumerate(paths):
        fp = fingerprints[path]
        if isinstance(fp, bytes):
            buckets.setdefault(fp, []).append(i)
        elif isinstance(fp, list):
            hamming.append(i)
        # Any other type scores 0.0 against everything: never grouped.

    groups: list[tuple[int, dict[str, Any]]] = [
        (
            idx[0],
            {"master": paths[idx[0]], "members": [paths[k] for k in idx], "similarity": 1.0},
        )
        for idx in buckets.values()
        if len(idx) > 1
    ]
    groups.extend(_group_pairwise(paths, fingerprints, hamming, similarity_threshold))
    groups.sort(key=lambda g: g[0])
    return [g for _, g in groups]


def _dup_location_key(loc: str) -> str:
    return os.path.normcase(os.path.abspath(loc))


def _dup_location_index(tracks: Sequence[Mapping[str, Any]]) -> dict[str, list[Mapping[str, Any]]]:
    """``{normcase(abspath(location)): [tracks...]}`` in library order."""
    index: dict[str, list[Mapping[str, Any]]] = {}
    for t in tracks:
        loc = t.get("Location") or t.get("path") or ""
        if not loc:
            continue
        try:
            key = _dup_location_key(str(loc))
        except (TypeError, ValueError):
            continue
        index.setdefault(key, []).append(t)
    return index


def _dup_member_info(path: str, index: Mapping[str, list[Mapping[str, Any]]]) -> dict[str, Any]:
    track_meta: dict[str, Any] = {
        "path": path,
        "title": "",
        "artist": "",
        "size_mb": 0.0,
        "format": "",
        "bitrate": 0,
        "play_count": 0,
    }
    try:
        file_path = Path(path)
        if file_path.exists():
            track_meta["size_mb"] = round(file_path.stat().st_size / (1024 * 1024), 2)
            track_meta["format"] = file_path.suffix.lstrip(".").upper()
    except OSError:
        pass

    try:
        matches = index.get(_dup_location_key(path))
        if matches:
            t = matches[0]
            # Library dicts carry Title / Bitrate; Name / BitRate are raw XML attributes.
            track_meta["title"] = t.get("Title") or t.get("Name") or t.get("title") or ""
            track_meta["artist"] = t.get("Artist") or t.get("artist") or ""
            track_meta["bitrate"] = int(
                t.get("Bitrate") or t.get("BitRate") or t.get("bitrate") or 0
            )
            track_meta["play_count"] = int(t.get("PlayCount") or t.get("play_count") or 0)
    except (TypeError, ValueError) as meta_exc:
        logger.debug("[DUP] metadata lookup failed for %s: %s", path, meta_exc)
    return track_meta


def _dup_library_index() -> dict[str, list[Mapping[str, Any]]]:
    if not db.loaded:
        return {}
    try:
        return _dup_location_index(db.get_all_tracks() or [])
    except Exception as exc:
        logger.warning("[DUP] library index failed, groups stay unenriched: %s", exc)
        return {}


def _dup_job_with_current_plays(job: Mapping[str, Any]) -> dict[str, Any]:
    """The job with today's play counts: a merge or its undo changes them after the scan.

    A track that left the library keeps the count of the scan.
    """
    index = _dup_library_index() if job.get("groups") else {}
    if not index:
        return dict(job)

    def current(member: Mapping[str, Any]) -> dict[str, Any]:
        rows = index.get(_dup_location_key(member["path"]))
        if not rows:
            return dict(member)
        return {**member, "play_count": int(rows[0].get("PlayCount") or 0)}

    return {
        **job,
        "groups": [
            {**g, "duplicates": [current(m) for m in g["duplicates"]]} for g in job["groups"]
        ],
    }


def _enrich_duplicate_groups(groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Scan groups -> UI groups: ``members`` become ``duplicates`` with library metadata."""
    index = _dup_library_index() if groups else {}
    return [
        {
            **{k: v for k, v in group.items() if k != "members"},
            "duplicates": [{**_dup_member_info(m["path"], index), **m} for m in group["members"]],
        }
        for group in groups
    ]


def _dup_lossy_origins() -> Mapping[str, Any]:
    """Lossy origins of the library's files: an AIFF from an MP3 is no better copy."""
    from app.quality_audit import origins, scanner

    if not db.loaded:
        return {}
    known = scanner.library_origins(db.get_all_tracks() or [])
    # Digests for the records just written, beside the scan: it opens every file.
    threading.Thread(target=origins.pin, name="origins-pin", daemon=True).start()
    return known


def _dup_scan_worker_count(n_paths: int) -> int:
    cpu = os.cpu_count() or 2
    return max(1, min(cpu - 1, _DUP_SCAN_MAX_WORKERS, n_paths))


def _dup_running_job() -> str | None:
    for job_id, job in _dup_jobs.items():
        if job.get("status") == "running":
            return job_id
    return None


def _last_done_dup_job() -> str | None:
    """The newest scan that has a result: what the view shows after a cancelled or failed one."""
    done = [k for k, j in _dup_jobs.items() if j.get("status") == "done"]
    return max(done, key=lambda k: _dup_jobs[k].get("start_time") or 0, default=None)


def _prune_dup_jobs() -> None:
    """Drop the oldest finished jobs, never the last result: cancelled scans must not push it out."""
    last_done = _last_done_dup_job()
    finished = [k for k, j in _dup_jobs.items() if j.get("status") != "running"]
    for job_id in finished[: max(0, len(finished) - _DUP_JOBS_KEPT)]:
        if job_id != last_done:
            _dup_jobs.pop(job_id, None)


async def _run_duplicate_scan(job_id: str, track_paths: list[str]) -> None:
    """
    Background task: fingerprint all tracks and group duplicates.

    app/duplicate_scan.py does the work (cached sub-band fingerprints, ffmpeg
    decode on a thread pool, matching in a thread) and keeps _dup_jobs[job_id]
    current; cancellable through POST /api/duplicates/cancel. The Rust
    fingerprint needs a Tauri window, so the sidecar never calls it.
    """
    # Imported here: duplicate_scan pulls numpy + scipy, which a sidecar boot must not load.
    from . import duplicate_scan

    global _dup_scan_lock
    logger.info("[DUP] scan job %s: %d tracks", job_id, len(track_paths))
    job = _dup_jobs.setdefault(job_id, {})
    job.update(status="running", phase="queued", groups=[], total=len(track_paths), done=0)
    job.setdefault("start_time", time.time())
    if _dup_scan_lock is None:
        _dup_scan_lock = asyncio.Lock()
    async with _dup_scan_lock:
        await duplicate_scan.run_scan(
            job_id,
            job,
            track_paths,
            workers=_dup_scan_worker_count(len(track_paths)),
            enrich=_enrich_duplicate_groups,
            made_from=_dup_lossy_origins,
        )


def _valid_scan_paths(track_paths: list[str]) -> list[str]:
    valid: list[str] = []
    for p in track_paths:
        try:
            resolved = Path(p).resolve()
            if resolved.is_file():
                valid.append(str(resolved))
        except (OSError, ValueError):
            pass
    return valid


_dup_tasks: set[asyncio.Task[None]] = set()


def _dup_task_done(job_id: str, task: asyncio.Task[None]) -> None:
    """A scan task that ended without a final status must not 409 every later scan."""
    _dup_tasks.discard(task)
    job = _dup_jobs.get(job_id)
    if job is None or job.get("status") != "running":
        return
    if task.cancelled():
        job.update(status="cancelled", phase="cancelled")
    else:
        job.update(status="error", phase="error", error="Scan stopped without a result")
    job.setdefault("finished_time", time.time())
    logger.warning("[DUP] scan job %s ended without a final status", job_id)


@app.post("/api/duplicates/scan", dependencies=[Depends(require_session)])
async def duplicates_scan(body: DuplicateScanRequest):
    """
    Start a background duplicate scan across the provided track paths.

    Returns a job_id immediately.  Poll /api/duplicates/results?job_id=...
    for status and results. One scan at a time: 409 while another runs.

    Request body: {track_paths: [...]}
    Returns: {status, data: {job_id, total}}
    """
    import uuid

    if not isinstance(body.track_paths, list) or len(body.track_paths) == 0:
        raise HTTPException(status_code=400, detail="track_paths must be a non-empty list")
    running = _dup_running_job()
    if running:
        raise HTTPException(
            status_code=409, detail=f"A duplicate scan is already running ({running})"
        )

    # ~5k stat calls: off the event loop.
    valid_paths = await asyncio.to_thread(_valid_scan_paths, body.track_paths)
    if not valid_paths:
        raise HTTPException(status_code=400, detail="No valid, accessible paths in track_paths")
    running = _dup_running_job()
    if running:
        raise HTTPException(
            status_code=409, detail=f"A duplicate scan is already running ({running})"
        )

    job_id = str(uuid.uuid4())
    logger.info("[DUP] scan requested: job_id=%s paths=%d", job_id, len(valid_paths))
    _prune_dup_jobs()
    _dup_jobs[job_id] = {
        "status": "running",
        "phase": "queued",
        "groups": [],
        "total": len(valid_paths),
        "done": 0,
        "start_time": time.time(),
    }
    task = asyncio.create_task(_run_duplicate_scan(job_id, valid_paths))
    _dup_tasks.add(task)
    task.add_done_callback(functools.partial(_dup_task_done, job_id))
    return {"status": "ok", "data": {"job_id": job_id, "total": len(valid_paths)}}


@app.post("/api/duplicates/cancel", dependencies=[Depends(require_session)])
async def duplicates_cancel(body: DuplicateCancelRequest):
    """
    Cancel a running duplicate scan. Running ffmpeg decodes are killed at once;
    fingerprints finished so far stay cached, so the next scan resumes.

    Request body: {job_id}
    Returns: {status, data: {cancelled: bool, status}}  (404 if unknown job_id)
    """
    job = _dup_jobs.get(body.job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job not found: {body.job_id}")
    cancelled = job.get("status") == "running"
    if cancelled:
        from . import duplicate_scan

        # Still queued (no control registered yet): run_scan reads the flag.
        job["cancel_requested"] = True
        duplicate_scan.request_cancel(body.job_id)
    return {"status": "ok", "data": {"cancelled": cancelled, "status": job.get("status")}}


@app.get("/api/duplicates/latest")
async def duplicates_latest():
    """
    The newest duplicate scan (running or finished) so a view can re-attach.

    last_done_job_id: the last scan with a result while the newest one has none
    (running, cancelled, error); null when the newest is done or no result exists.

    Returns: {status, data: {job_id, last_done_job_id, ...job} | null}
    """
    if not _dup_jobs:
        return {"status": "ok", "data": None}
    job_id, job = max(_dup_jobs.items(), key=lambda kv: kv[1].get("start_time") or 0)
    last_done = None if job.get("status") == "done" else _last_done_dup_job()
    job = await asyncio.to_thread(_dup_job_with_current_plays, job)
    return {"status": "ok", "data": {"job_id": job_id, "last_done_job_id": last_done, **job}}


@app.get("/api/duplicates/results")
async def duplicates_results(job_id: str):
    """
    Poll for duplicate scan results.

    Query params: job_id
    Returns:
      While running: {status, data: {status: "running", phase, done, total, cached, failed}}
      On completion: {status, data: {status: "done", groups: [...]}}
        group: {master, match_class, confidence, similarity, duplicates: [
                {path, title, ..., match_class, confidence, ber, offset_s, duration_s}]}
      Cancelled:     {status, data: {status: "cancelled", done, total}}
      On error:      {status, data: {status: "error", error: str}}
    """
    if not job_id or job_id not in _dup_jobs:
        raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")

    job = await asyncio.to_thread(_dup_job_with_current_plays, _dup_jobs[job_id])
    return {"status": "ok", "data": job}


def _dup_merge_ids(body: DuplicateMergeRequest) -> tuple[str, list[str]]:
    """``(kept id, duplicate ids)`` for the request's paths. Caller holds ``db_lock``.

    Every library entry at each path; a second row at the kept track's own path is a
    duplicate too.
    """
    if not body.keep_path:
        raise HTTPException(status_code=400, detail="keep_path is required")
    if not body.remove_paths:
        raise HTTPException(status_code=400, detail="remove_paths must be non-empty")
    if not db.loaded:
        raise HTTPException(status_code=400, detail="Library not loaded")
    index = _dup_location_index(db.get_all_tracks() or [])
    masters = index.get(_dup_location_key(body.keep_path))
    master_id = merge_track_id(masters[0]) if masters else ""
    if not master_id:
        raise HTTPException(status_code=404, detail=f"Master track not found: {body.keep_path}")
    return master_id, [
        merge_track_id(t)
        for path in [body.keep_path, *body.remove_paths]
        for t in index.get(_dup_location_key(path), [])
    ]


def _live_merge_answer(call: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """Run one live merge call; its refusals become 404 / 409, a failed write 500."""
    try:
        return {"status": "ok", "data": call()}
    except duplicate_live_merge.UndoConflict as exc:
        detail = {"message": str(exc), "conflicts": exc.conflicts, "can_skip": exc.can_skip}
        raise HTTPException(409, detail) from exc
    except duplicate_live_merge.MergeError as exc:
        raise HTTPException(409, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except duplicate_live_merge.WriteFailed as exc:
        raise HTTPException(500, str(exc)) from exc


@app.post("/api/duplicates/merge", dependencies=[Depends(require_session)])
def duplicates_merge(body: DuplicateMergeRequest):
    """
    Merge duplicate tracks: keep one master, fold the others into it.

    XML library: the duplicates leave the library. Live library: they stay, marked in
    their comment, and the merge can be undone (app/duplicate_live_merge.py). No audio
    file is deleted or changed in either mode.

    If merge_play_counts is True, the master's play count is set to the sum
    of all merged tracks' play counts.

    Sync handler (FastAPI threadpool): the writes block, and holding the write
    lock must not stall the event loop.

    Request body: {keep_path, remove_paths, merge_play_counts}
    Returns: {status, data: {removed, merged_play_count, playlist_entries_moved}}; live
    adds {run_id, marked, entries_dropped, plays_added, duplicates: [{..., stays}]}
    """
    _reject_while_rekordbox_runs("merging duplicates")
    logger.info(
        "[DUP] merge: keep=%s remove=%d paths merge_pc=%s",
        body.keep_path,
        len(body.remove_paths),
        body.merge_play_counts,
    )
    try:
        # One lock span: the location index is a snapshot, the writes must
        # act on that same library state.
        with db_lock():
            master_id, remove_ids = _dup_merge_ids(body)
            if getattr(db, "mode", None) == "live":
                answer = _live_merge_answer(
                    lambda: duplicate_live_merge.merge(
                        db, master_id, remove_ids, body.merge_play_counts
                    )
                )
                done = answer["data"]
                done.update(
                    removed=0,
                    marked=len(done["duplicates"]),
                    merged_play_count=done["play_count"],
                    playlist_entries_moved=done["entries_moved"],
                )
                return answer
            result = merge_tracks(db, master_id, remove_ids, body.merge_play_counts)
            db.save()

        logger.info(
            "[DUP] merge complete: removed=%d merged_play_count=%d",
            result["removed"],
            result["merged_play_count"],
        )
        return {
            "status": "ok",
            "data": {
                "removed": result["removed"],
                "merged_play_count": result["merged_play_count"],
                "playlist_entries_moved": result["playlist_entries_moved"],
            },
        }

    except HTTPException:
        raise
    except Exception as exc:
        logger.error("[DUP] merge error: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=safe_error_message(exc))


@app.post("/api/duplicates/merge/preview", dependencies=[Depends(require_session)])
def duplicates_merge_preview(body: DuplicateMergeRequest):
    """What a live merge would move and what stays on the duplicates. Writes nothing."""
    with db_lock():
        master_id, remove_ids = _dup_merge_ids(body)
        return _live_merge_answer(
            lambda: duplicate_live_merge.preview(db, master_id, remove_ids, body.merge_play_counts)
        )


@app.get("/api/duplicates/merges")
def duplicates_merges():
    """``{mode, merges}``: the library mode and the live merges that can still be undone."""
    mode = getattr(db, "mode", None)
    if mode != "live" or not db.loaded:
        return {"status": "ok", "data": {"mode": mode, "merges": []}}
    return _live_merge_answer(
        lambda: {"mode": mode, "merges": duplicate_live_merge.list_merges(db)}
    )


@app.post("/api/duplicates/merge/undo", dependencies=[Depends(require_session)])
def duplicates_merge_undo(body: DuplicateMergeUndoRequest):
    """Put playlists, play count and comments back. 409 ``{message, conflicts, can_skip}``
    when something changed since the merge."""
    _reject_while_rekordbox_runs("undoing a merge")
    return _live_merge_answer(lambda: duplicate_live_merge.undo(db, body.run_id, body.skip_changed))


if __name__ == "__main__":
    from .logging_utils import uvicorn_log_config

    uvicorn.run(app, host="127.0.0.1", port=8000, log_config=uvicorn_log_config())
