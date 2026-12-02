# ARCHITECTURE.md — LibraryManagementSystem

> Quick-reference architecture map. Read `docs/FILE_MAP.md` first for file-level navigation, then this file for data flows and system design.
> Last updated: 2026-04-06

---

## System Overview

Three-tier desktop application built with Tauri 2.x:

```
┌─────────────────────────────────────────────────────────────────┐
│                    Tauri Desktop Window                          │
│  ┌──────────────────────────────┐  ┌──────────────────────────┐ │
│  │   React Frontend (Vite)      │  │   Rust Audio Engine       │ │
│  │   localhost:5173             │  │   (CPAL + Symphonia)      │ │
│  │                              │  │                           │ │
│  │  ← HTTP/REST → FastAPI       │  │  ← Tauri IPC commands →   │ │
│  └──────────────────────────────┘  └──────────────────────────┘ │
│                    ↓ HTTP (localhost only)                        │
│  ┌──────────────────────────────────────────────────────────────┐│
│  │           Python FastAPI Backend (Uvicorn)                    ││
│  │           localhost:8000                                      ││
│  └──────────────────────────────────────────────────────────────┘│
└─────────────────────────────────────────────────────────────────┘
```

---

## Directory Map

```
RB_Editor_Pro/
├── frontend/               # React + TypeScript frontend (Vite 7.x)
│   └── src/
│       ├── api/            # Axios HTTP client
│       ├── audio/          # DAW state machine + audio logic
│       ├── components/     # Reusable UI components (TODO: move views here)
│       ├── daw/            # DAW editor view (main editor)
│       ├── editor/         # Non-destructive editor components
│       └── *.jsx           # Top-level views (lazy-loaded tabs)
│
├── app/                    # Python FastAPI backend
│   ├── main.py             # FastAPI app, all route definitions (50+ routes)
│   ├── config.py           # Paths: Rekordbox root, dirs, FFmpeg
│   ├── services.py         # Core business logic classes
│   ├── database.py         # RekordboxXMLDB — XML-based library
│   ├── live_database.py    # LiveRekordboxDB — SQLite direct access
│   ├── audio_analyzer.py   # Async BPM/key analysis (librosa)
│   ├── analysis_engine.py  # Advanced frequency/beatgrid detection
│   ├── soundcloud_api.py   # SC unofficial API + sync engine
│   ├── soundcloud_downloader.py  # Track download + metadata
│   ├── usb_manager.py      # USB detection, sync engine, profiles
│   ├── rekordbox_export.py # Export to Rekordbox XML format
│   ├── rekordbox_bridge.py # Import/export bridge
│   ├── rbep_parser.py      # Parse/serialize .rbep project files
│   ├── xml_generator.py    # Generate DJ_PLAYLISTS XML
│   ├── batch_worker.py     # Batch comment edits (in-process)
│   └── sidecar.py          # Backend process management
│
├── src-tauri/              # Rust + Tauri desktop wrapper
│   └── src/
│       ├── main.rs         # App init, splashscreen, OAuth commands
│       ├── soundcloud_client.rs  # OAuth PKCE flow + callback server
│       └── audio/
│           ├── mod.rs      # Module exports
│           ├── engine.rs   # AudioEngine — file loading (Symphonia)
│           ├── playback.rs # PlaybackEngine — CPAL output
│           ├── commands.rs # Tauri IPC commands (load_audio, get_3band_waveform)
│           ├── analysis.rs # FFT waveform + BPM/key detection (RustFFT)
│           ├── export.rs   # Render audio to WAV/MP3
│           └── metadata.rs # ID3/FLAC/ALAC tag r/w (lofty)
│
├── .claude/
│   ├── agents/             # AI agent definitions (director, frontend, backend, rust, qa)
│   └── docs/               # Central index and architecture docs
│       ├── architecture.md # This file — system overview and data flows
│       ├── frontend-index.md # React component and module index
│       ├── backend-index.md  # FastAPI endpoint and module index
│       └── rust-index.md     # Rust/Tauri command and module index
│
├── docs/
│   ├── PROJECT_OVERVIEW.md
│   ├── FILE_MAP.md            # master file navigation
│   ├── architecture.md        # this file
│   ├── {frontend,backend,rust}-index.md  # symbol/endpoint indexes
│   └── research/              # open research topics, persistent across chats
│       ├── README.md          # how the research-log system works
│       ├── _TEMPLATE.md       # copy to start a new topic
│       ├── _INDEX.md          # living list of topics + status
│       └── <slug>.md          # one file per topic
├── scripts/                # Dev/build utility scripts
├── CLAUDE.md               # Claude Code configuration (this project's AI guide)
├── PROJECT_WIKI.md         # Detailed feature documentation
├── package.json            # Root: npm run dev:full, tauri commands
├── requirements.txt        # Python deps (FastAPI, librosa, sqlalchemy, keyring)
└── docker-compose.yml      # Local dev containers (backend + postgres)
```

---

## Key Data Flows

### 1. Library Loading
```
User opens app
  → Frontend: GET /api/library/tracks?light=true  (fetchLibraryTracks — no beatGrid/Cues/positionMarks/phrases)
  → app/database.py: RekordboxXMLDB.get_tracks()
    → Parse Pioneer Rekordbox XML (or SQLite in Live Mode)
  → Returns: [{id, title, artist, bpm, key, path, ...}]
  → Frontend: TrackTable.jsx renders sortable list
  → Editors (DAW useTrackLoader, WaveformEditor): GET /api/track/{id}/beatgrid for the one loaded track
    → db.get_track_beatgrid: sidecar override, else the track's loaded beatGrid (ANLZ / XML TEMPO)
```

### 2. Audio Playback (Native)
```
User clicks track
  → Frontend: invoke('load_audio', {path})    [Tauri IPC]
  → src-tauri/audio/commands.rs: load_audio()
  → engine.rs: AudioEngine::load() — memory-mapped file
  → playback.rs: PlaybackEngine::play() — CPAL output stream
  → Emits progress events back to Frontend
```

### 3. Waveform Analysis
```
Track loaded
  → Frontend: invoke('get_3band_waveform', {path})
  → src-tauri/audio/analysis.rs: RustFFT computation
  → Returns: {low[], mid[], high[], peaks[]}    (3-band frequency data)
  → Frontend: DawTimeline.jsx / TimelineCanvas.jsx renders waveform
```

### 4. BPM/Key Analysis (Background)
```
Track imported
  → Frontend: POST /api/audio/analyze {path}
  → app/audio_analyzer.py: AudioAnalyzer.analyze_track()  (analyze_sync() for blocking callers)
    → ProcessPoolExecutor → analysis_engine.detect_beats()
      → madmom RNN beat tracking (primary; needs the py3.10+ compat shim)
        with librosa.beat.beat_track() octave/onset fallback
  → Frontend polls GET /api/audio/analyze/{task_id}
  → Result stored, displayed in TrackTable
```

### 5. Non-Destructive Editing (DAW)
```
User edits cues/beatgrid/envelope
  → DawState.js: dawReducer() — pure state update
  → DawTimeline.jsx: canvas re-renders (no file write)
  → User saves → POST /api/projects/save
  → app/services.py: ProjectManager.save()
    → rbep_parser.py: RbepSerializer — writes .rbep overlay file
  → Source audio file NEVER modified
```

### 6. SoundCloud Sync
```
User clicks "Connect SoundCloud"
  → Frontend: invoke('login_to_soundcloud')    [Tauri IPC]
  → src-tauri/main.rs: login_to_soundcloud()
  → soundcloud_client.rs: PKCE OAuth flow
    → get_auth_url()
    → bind_callback_listener() → one-shot local HTTP server (bound first)
    → consent page per settings.json sc_auth_mode:
        'gui' (default) → in-app 'sc-oauth' WebviewWindow
        'browser'       → open::that() → OS default browser
    → accept_callback() → blocks for ?code=..., closes the in-app window
    → exchange_code_for_token() → returns token string
  → Frontend receives token → POST /api/soundcloud/auth-token
  → app/main.py stores token in session

User loads SC playlists
  → Frontend: GET /api/soundcloud/playlists
  → app/soundcloud_api.py: SoundCloudPlaylistAPI.fetch_playlists()

User previews matches
  → Frontend: POST /api/soundcloud/preview-matches
  → SoundCloudSyncEngine.match_to_library() → fuzzy title/artist matching
  → Matches shown in SoundCloudSyncView.jsx inspector panel

User confirms sync + download
  → POST /api/soundcloud/sync (marks matches in library)
  → POST /api/soundcloud/download (triggers yt-dlp download per track)
  → Frontend polls GET /api/soundcloud/task/{task_id} for progress

Every download, tagging step (artist hub T-29, 2026-09-26)
  → soundcloud_downloader._tag_download(): _fetch_sc_metadata() (v2 payload)
  → _recognize_download() → artist_store/recognizer.recognize(sc_meta, db|None)
      credited artist: publisher_metadata.artist > "X - Title" prefix > uploader
      known? registry.known_artists() (store + aliases + favourites + library
        spellings) exact → case → fold_key, ambiguous = unknown; the uploader's
        account bound to a collection (schema.collection_for_remote)
      HIGH only → artist/title changed; unknown prefix → suggestion, not applied
      never raises — failure = SoundCloud's names, download continues
  → _apply_sc_metadata(..., artist=, title=) → audio_tags.write_tags
  → task["recognition"] (credits, corrections, suggestion) → Download Manager
    RecognitionPanel; registry row keeps the tagged names
  → "Übernehmen"/"Rückgängig": POST /api/soundcloud/downloads/{sc_id}/names
    (only a registry-linked local track; db_lock + file tags)
  → artist catalogue: download_registry.local_track_ids() → match "downloaded"
    (a track fetched from "missing" is owned by identity, not title similarity)
```

### 7. USB Sync
```
User clicks sync to USB
  → Frontend: GET /api/usb/devices
  → app/usb_manager.py: UsbDetector.scan_drives()
  → User selects drive + playlists
  → POST /api/usb/sync {drive, playlists, profile}
  → UsbSyncEngine.sync_collection() / sync_playlists()
    → Lock file prevents concurrent syncs
    → Incremental diff — only copies changed tracks
    → Updates USB Rekordbox library DB
  → Progress streamed back via SSE or polling
```

The library DB (``master.db``) is not backed up by this app — Rekordbox
itself maintains versioned copies in its install directory. If a user
needs to revert in-app edits, they restore from Rekordbox.

### 9. Artist Hub (landed 2026-09-09, `feat/artist-hub`)
```
Library load
  → db.artists (names already normalised + metadata_mappings applied)
  → app/artist_store/registry.py: resolve_library_artists()
    → artists.db  (SIDECAR, platformdirs — never master.db)
       collections · aliases · sc_binding · sync_state · playlist id-map · catalogue cache

Favourite an artist
  → POST /api/artists/favourites  → sidecar row  (DELETE .../{collection_id} to undo)

Merge duplicate spellings
  → GET  /api/artists/merge/candidates   (fold_key groups — deterministic, no fuzzy)
  → POST /api/artists/merge/preview      (writes NOTHING)
  → POST /api/artists/merge/apply
    → RekordboxDB facade (holds _db_write_lock) → update_content(item)
    → audio_tags.write_tags() on every affected file
    → metadata-fixer undo log, one run_id  → POST /api/artists/merge/revert/{run_id}

An artist's local tracks (owner refinement 2026-09-26)
  → GET  /api/artists/{id}/local-tracks
    → artist_store/attribution.py: ONE answer, three layers
       1. Artist field — db.get_tracks_by_artist over every alias spelling
          (the registry grouping — the old set, unchanged)
       2. credits — Remixer field, "(X Remix)" / "X Remix" / "feat. X" / "X - Title"
          in the title, parsed by identity.parse_credit (fold_key, no fuzzy)
       3. manual — track_assignments (assign under a role / exclude), keyed by
          the library content id, snapshot title+artist for vanished tracks
  → POST /api/artists/{id}/local-tracks/{track}   assign | exclude | clear
  → GET  /api/artists/{id}/local-tracks/candidates?q=   "Add tracks" search

Project into Rekordbox
  → POST /api/artists/projection/sync
    → refuses when masterPlaylists6.xml is absent (rbox skips it silently,
      and the playlists would vanish on the next Rekordbox restart)
    → flat "Artists" folder, one playlist per favourite
    → membership = attribution.membership() — the same set the artist page lists
      (remix credits in, exclusions out)
    → diff-in-place: unchanged artist = zero master.db writes

Where the artist lives online (owner refinement 2026-09-26)
  → GET  /api/artists/{id}/links            stored links, no network
  → POST /api/artists/{id}/links/refresh    user-initiated only
    → SoundCloud: GET /users/{urn} + /users/{urn}/web-profiles (2 calls, own
      CallBudget) + URLs/handles in the bio (known services only, LOW)
    → app/musicbrainz_client.py (1 req/s per process, named UA):
      /url?resource=<linked SC URL> → exactly one artist = anchored binding;
      otherwise a name search yields CANDIDATES the user confirms
      (POST …/links/musicbrainz) — never an automatic binding
    → artist_store/links.py:classify_url on every URL, precedence
      manual > SC profile > MusicBrainz > bio, hidden stays hidden,
      a source that failed keeps its old rows
  → frontend utils/openExternal.js → Tauri shell `open` (capability
    shell:allow-open, default http(s)/mailto/tel scope) / window.open in the browser

SoundCloud catalogue (manual link)
  → app/soundcloud_auth.py: get_access_token()  ← keyring blob, silent refresh
  → soundcloud_api: uploads ∪ search(name+aliases) ∪ reposts, one CallBudget
  → artist_store/identity.py: role + confidence per track (name-based, remix-aware)
  → artist_store/catalogue.py: diff vs library behind the derivation gate
  → cached in the sidecar (the FETCH is cached, never the diff)

Discover / background sync
  → GET  /api/artists/discover      one /related hop per linked favourite
                                    + zero-call co-occurrence over the cache
  → GET  /api/artists/sync/status   artist_store/sync.py: is_idle() — composed
                                    from every existing tracker, fails closed
  → POST /api/artists/sync/run      refreshes auto/review favourites, shared
                                    CallBudget, never downloads

USB export after a merge
  → OneLibraryUsbWriter.sync() Stage 1b: artist-folder rename MOVES the file
    (two-step on Windows for a case-only change) instead of re-copying,
    gated on a content fingerprint (size + the whole file up to 128 KiB, above
    that both 64 KiB edges) on both the move and the delete branch —
    unreadable file = unproven = skipped
```

Rollback for the whole feature is ``rm artists.db``: no library data lives
in the sidecar. What a merge wrote into ``master.db`` and the audio tags is
undone by Revert, not by deleting the sidecar.

### 10. Variant Detector (M1 title-only, `feat/variant-detector-m1`)
```
Whole-library scan (Library → Versions strip "Scan library", or the CLI)
  → POST /api/variants/scan {full: true}   → job_id, poll GET /api/variants/scan/{job_id}
  | scripts/scan_variants.py --master-db <copy>   (rbox read-only, same result)
    → db.get_all_tracks()   (already-loaded rows; no rbox call in the module)
    → variant_detector.cluster_by_root
       label  = external_track_match.parse_version_tag(title)   (untagged = original)
       root   = external_track_match.extract_title_stem(title)
       group by root: same primary artist 0.75 (auto-group), other artist 0.55 (suggestion)
       canonical = user pin > original/unsuffixed > earliest year > shortest title > lowest id
    → variants.db  (SIDECAR, MUSIC_DIR — own _variants_db_write_lock, never master.db)
       title-regex rows replaced in one transaction; user-pin rows survive

Import of one track
  → ImportManager.process_import → db.add_track → variant_detector.schedule_import_hook
    → one-worker thread pool, off the import thread; never raises, never delays
    → rescan_tracks([new id]) → only the clusters the new title touches

Click a track in the Library
  → MetadataView.handleSelectTrack → VariantClusterPanel
  → GET /api/variants/{track_id} → cluster + library title/artist/BPM/key/length
  → pin as original → POST /api/variants/{track_id}/pin-canonical → cluster rebuilt
```

Rollback = delete ``variants.db`` (next scan rebuilds it from the library). M2
(Rust fingerprint clusters) and M3 (AcoustID / MusicBrainz) are not built yet.


---

## Security Architecture

| Layer | Mechanism |
|-------|-----------|
| API auth | `Authorization: Bearer <token>` on all 84 mutation routes (`require_session` dep in `app/auth.py`). Heartbeat ungated. Phase-1 details below. |
| CORS | Locked to `localhost` + `tauri://localhost` origins only |
| File access | `ALLOWED_AUDIO_ROOTS` sandbox — all paths validated via `Path.is_relative_to(resolved_root)` before I/O |
| Secrets | SoundCloud tokens stored in OS keyring; sidecar session token in `%APPDATA%/MusicLibraryManager/.session-token` (user-data dir, never in repo) |
| Client ID | SC client ID scraped dynamically or from `.env` |
| Tauri | `capabilities/main.json` — minimal permission grants; sidecar stdout reader captures + scrubs `LMS_TOKEN=` banner before log-forwarding |
| SQL | SQLAlchemy ORM or parameterized queries — no string interpolation |

### 8. Bearer Auth Bootstrap (Phase 1 — landed 2026-05-17)

Source of truth: `app/auth.py`. Draftplan: `docs/research/implement/draftplan_security-api-auth-hardening.md`.

```
[Python sidecar boot]
  app/auth.py at import time:
    SESSION_TOKEN = secrets.token_urlsafe(32)
    sys.stdout.write("LMS_TOKEN=<value>\n")           ← first stdout line
    %APPDATA%/MusicLibraryManager/.session-token      ← persisted (user-data dir)
        │
        ├── Tauri prod (shell.sidecar(SIDECAR_NAME = "RB_Backend"))
        │     src-tauri/src/main.rs:472 CommandEvent::Stdout
        │     → capture_token_line() strips "LMS_TOKEN=" prefix
        │     → stores in tauri::State<SessionToken> (Arc<Mutex<String>>)
        │     → DROPS the line (never forwarded to log::info!)
        │
        ├── Tauri dev (spawn_dev_backend → spawn_child)
        │     src-tauri/src/main.rs:138 same logic on BufReader::lines()
        │
        └── Browser dev (`npm run dev:full`)
              frontend/vite.config.js dev-middleware
              → on vite startup: reads %APPDATA%/.../.session-token
              → re-exposes content at GET /dev-token

[React frontend bootstrap]
  frontend/src/api/api.js (top-level bootstrap promise):
    if (window.__TAURI_INTERNALS__) {
        token = await invoke('get_session_token')  ← retry loop on "token-not-ready"
    } else {
        token = await fetch('/dev-token').text()
    }
    setSessionToken(token)
    [if both fail → toast + authStore._authBootstrapFailed = true]

[Every HTTP request thereafter]
  axios interceptor:
    config.headers['Authorization'] = `Bearer ${getSessionToken()}`
        │
        ▼
  FastAPI route with dependencies=[Depends(require_session)]:
    app/auth.py require_session():
        split scheme on whitespace, lowercase compare to "bearer"
        strip + reject empty / control-char / wrong-length
        secrets.compare_digest(candidate, SESSION_TOKEN)
        on mismatch: HTTPException(401, "Unauthorized")
```

**Token rotation:** only on sidecar process restart. Tauri spawns one sidecar per app lifetime; force-rotate = `POST /api/system/restart`. Phase 2 paired-device tokens have separate per-device lifecycle.

---

## Performance Characteristics

| Operation | Mechanism | Latency |
|-----------|-----------|---------|
| Library load (10k tracks) | In-memory XML cache | ~200ms first load, <5ms cached |
| Waveform render | Rust FFT (RustFFT) | ~50ms for 5min track |
| BPM analysis | Python ProcessPool (librosa) | ~2-8s per track (background) |
| Audio playback start | Memory-mapped file + CPAL | <50ms |
| USB sync (1000 tracks) | Incremental diff | minutes (I/O bound) |
| Backup commit | Compressed JSON diff | <500ms for typical change |

---

## External Dependencies (Key)

| Tool | Purpose | Location |
|------|---------|----------|
| FFmpeg | Audio conversion, export | `app/config.py` → binary path |
| Pioneer Rekordbox | Library database (read/write) | `REKORDBOX_ROOT` in config |
| SoundCloud API (v2) | Unofficial API, no official SDK | `app/soundcloud_api.py` |
| librosa | Audio analysis (BPM, key) | Python, runs in ProcessPool |
| CPAL | Cross-platform audio output | Rust crate |
| Symphonia | Audio decoding (MP3, FLAC, WAV) | Rust crate |
| RustFFT | FFT computation for waveform | Rust crate |
| lofty | Audio metadata (ID3, FLAC tags) | Rust crate |
