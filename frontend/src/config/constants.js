// Frontend-wide constants. Centralised so a magic number doesn't drift
// between the place that sets it and the place that depends on it.
//
// All durations are milliseconds unless the name says otherwise.

// How often Settings > Library re-reads the folder-watcher status. The name is
// from the UI's old heartbeat ping (POST /api/system/heartbeat): nothing read
// it, so the UI no longer sends it.
export const HEARTBEAT_INTERVAL_MS = 5000;

// Polling cadence for the library load-status check while a load runs: the
// overlay should clear the moment the DB lands. Without a load (it failed, or
// XML mode waits for a file) the slow one is enough. See utils/libraryStatusPoll.js.
export const LIBRARY_STATUS_INTERVAL_MS = 1000;
export const LIBRARY_STATUS_IDLE_INTERVAL_MS = 5000;

// Waiting for the backend to answer (boot read of the remembered mode, restart
// without the desktop supervisor): how often we ask, and for how long. Same
// budget as the Rust side (BACKEND_START_TIMEOUT in src-tauri/src/main.rs).
export const BACKEND_WAIT_POLL_MS = 500;
export const BACKEND_WAIT_TIMEOUT_MS = 90_000;
// Axios timeout of one /api/system/health probe during that wait.
export const BACKEND_HEALTH_TIMEOUT_MS = 2000;
// How long the start screen waits before it offers "Choose a mode" as a way out.
// A normal desktop start has the backend up in 6.7-9.2 s.
export const BOOT_ESCAPE_DELAY_MS = 10_000;

// Server-side audio render (/api/audio/render): the request itself has no timeout, see
// utils/renderRequest.js. After this long the dialog says that it is still working.
export const RENDER_SLOW_NOTICE_MS = 30_000;
// Axios timeout for fetching the finished file from /exports.
export const RENDER_DOWNLOAD_TIMEOUT_MS = 180_000;

// Toast time for "file saved, but not in the library: <reason>" - longer than the
// default because the reason has to be read.
export const LIBRARY_NOTE_TOAST_MS = 10000;

// Delay before we revoke a generated blob: URL after triggering a download.
// Browsers occasionally fetch the same URL twice (preview + download), so
// holding it for a few seconds avoids a "Network error" on the second hit.
export const BLOB_URL_REVOKE_DELAY_MS = 5000;

// Duration for long-form error toasts that the user needs time to read
// (full failure paths in DAW / export). The react-hot-toast default is
// 4 s — bumped to 5 s here so a multi-line message has reading room.
export const TOAST_DURATION_LONG_MS = 5000;

// Axios timeout for the synchronous audio-import endpoint
// (/api/audio/import → full analysis pipeline: copy + decode + BPM +
// key + ANLZ write). Large WAV files (>30 MB) routinely take 30–60 s.
// `0` disables the timeout completely — we trust the backend to either
// finish or return an explicit error.
//
// Kept for backwards-compat: as of the async-import refactor the endpoint
// returns 202-style {task_id} immediately and the frontend polls
// /api/import/tasks, so the timeout is no longer load-bearing.
export const AUDIO_IMPORT_TIMEOUT_MS = 0;

// Poll cadence for /api/import/tasks while one or more uploaded files are
// still being analysed in the background. 1 s feels live without spamming
// the backend; the import_tracker snapshot is cheap (in-memory dict copy).
export const IMPORT_TASK_POLL_INTERVAL_MS = 1000;
// So many answers in a row without a task, and its row stops waiting: the
// tracker forgets everything at a restart and keeps only the last 500 tasks.
export const IMPORT_TASK_LOST_AFTER_POLLS = 5;

// Import panel "Convert on import" defaults: AIFF (CDJ-native lossless, the
// download default too) and 320 kbps for lossy targets (MP3 ceiling; a lossy
// source is never encoded above its own rate - the backend caps it).
export const IMPORT_CONVERT_DEFAULT_TARGET = 'aiff';
export const IMPORT_CONVERT_DEFAULT_KBPS = 320;

// AIFF type code repair (Format Converter): tracks of a trial run, and the axios timeout
// of a start request. The server backs up the Rekordbox database before it answers.
export const FILE_TYPE_REPAIR_TRIAL_COUNT = 3;
export const FILE_TYPE_REPAIR_START_TIMEOUT_MS = 60_000;
// Measured on a library copy with the app in use meanwhile: 2868 tracks took 699 s.
export const FILE_TYPE_REPAIR_SECONDS_PER_TRACK = 0.244;

// Axios timeout for sending a Rekordbox XML (/api/xml/import: upload + load;
// /api/xml/clean/upload: upload only). A whole-library export (4960 tracks with beat grids, 265 MB)
// took 36-38 s on the PC; the 10 s default reported a failure while the backend
// went on and loaded the file.
export const XML_IMPORT_TIMEOUT_MS = 300_000;

// Track list and playlist tree of the open library (utils/loadRetry.js). While the backend
// reads beat grids after a start (up to 145 s with 5075 tracks) the 10 s default ran out and
// the views stayed empty; three tries of 30 s bridge about 95 s before a view reports it.
export const LIBRARY_LIST_TIMEOUT_MS = 30_000;
export const LIBRARY_LIST_ATTEMPTS = 3;
export const LIBRARY_LIST_RETRY_DELAY_MS = 3000;

// XML Cleaner: poll cadence of the scan / write job (a 265 MB library reads in
// 6 s), polls that may fail in a row before the view gives up, wait after a
// click before the numbers of the copy are asked again, rows per page.
export const XML_CLEAN_POLL_MS = 400;
export const XML_CLEAN_MAX_POLL_FAILURES = 5;
export const XML_CLEAN_PREVIEW_DELAY_MS = 250;
export const XML_CLEAN_PAGE_SIZE = 100;

// Poll cadence for a running artist-merge job (POST /api/artists/merge/apply →
// job_id, then GET /api/artists/merge/status). Slower than the import poll: a
// merge chunk is 200 rows and the progress numbers only move per chunk.
export const ARTIST_MERGE_POLL_INTERVAL_MS = 1500;

// Consecutive failed status polls tolerated before the dialog stops waiting and
// tells the user it lost the job. A single dropped request is normal while the
// backend holds the DB write lock; five in a row is not.
export const ARTIST_MERGE_MAX_POLL_FAILURES = 5;

// Axios timeout for the long artist-hub mutations (merge apply, merge revert,
// projection sync). `0` disables it: these run under the master.db write lock
// for as long as the library needs, and the default 10 s would abort the request
// while the backend keeps writing — the worst possible outcome.
export const ARTIST_LONG_OP_TIMEOUT_MS = 0;

// Axios timeout for the artist catalogue read (GET /api/artists/{id}/catalogue).
// A cold fetch walks SoundCloud page by page with a spacing sleep between pages, so
// the 10 s default aborts the request while the backend is still legitimately
// working. `0` disables the client-side abort; the backend owns the call budget.
export const ARTIST_CATALOGUE_TIMEOUT_MS = 0;

// Poll cadence for a running artist batch download (POST /api/artists/{id}/
// download-missing → job_id, then GET /api/artists/download/status). The job steps
// once per finished track, so anything faster only re-reads the same numbers.
export const ARTIST_DOWNLOAD_POLL_INTERVAL_MS = 1500;

// Consecutive failed download-status polls tolerated before the view stops waiting
// and says it lost the job. Same reasoning as the merge poll's threshold.
export const ARTIST_DOWNLOAD_MAX_POLL_FAILURES = 5;

// Poll cadence for a running duplicate scan (POST /api/duplicates/scan → job_id, then
// GET /api/duplicates/results). A cold scan fingerprints ~25-60 files/s, so 1 s keeps
// the counter live; the status read is an in-memory dict.
export const DUPLICATE_SCAN_POLL_INTERVAL_MS = 1000;

// Consecutive failed duplicate-scan polls tolerated before the view says it lost the
// scan (backend restarted). Same reasoning as the merge poll's threshold.
export const DUPLICATE_SCAN_MAX_POLL_FAILURES = 5;

// Tracks the duplicate-merge confirm dialog lists by name before "…and N more".
// A DJ-recording group can hold 20+ tracks; the dialog has no scroll area.
export const DUPLICATE_MERGE_CONFIRM_MAX_ROWS = 12;

// Rows one catalogue bucket renders before the "show more" button. These lists are
// plain DOM (no virtualisation), and a 500-track bucket would jank the panel.
export const ARTIST_CATALOGUE_PAGE_SIZE = 50;

// Minimum tracks a label needs before POST /api/library/smart-playlists writes a
// playlist for it. Artist playlists are NOT generated by that route any more —
// the Artist Hub projection owns the "Artists" folder.
export const SMART_PLAYLIST_LABEL_THRESHOLD = 3;

// The label-playlist toast carries four counts; the 3 s default is too short to read them.
export const LABEL_PLAYLISTS_TOAST_MS = 6000;

// Axios timeout for POST /api/library/smart-playlists. The first run on a 5045-track
// library (3 labels, 388 tracks) took 39.5 s (PC test 2026-12-01), so the 10 s default
// reported "failed" while the backend went on creating them. `0` disables the client abort.
export const LABEL_PLAYLISTS_TIMEOUT_MS = 0;

// Before/after pairs the "Clean" confirm dialog lists before it writes any title.
export const CLEAN_TITLES_PREVIEW_ROWS = 8;

// Rows the Smart Rename preview and its result list show before "… and N more".
export const RENAME_PREVIEW_ROWS = 50;

// Axios timeout for POST /api/tools/rename and /api/tools/batch-comment. Both work the
// whole scope in one request: a library-wide comment edit took ~6 min for 5072 rows
// (PC test 2026-11-28), so the 10 s default said "failed" while the backend went on
// writing. `0` disables the client abort.
export const LIBRARY_TOOL_TIMEOUT_MS = 0;

// Axios timeout for POST /api/library/format-swap/rollback. The route answers when the last
// track of the batch is back; with the 10 s default a large batch was reported as failed, and
// the other views read their rows, while the backend went on. `0` disables the client abort.
export const FORMAT_SWAP_ROLLBACK_TIMEOUT_MS = 0;

// Axios timeout for GET /api/artists/discover. One `/related` call per linked
// favourite, spaced by the client's own sleep, so the 10 s default would abort a
// legitimate run. `0` disables the client abort — the backend's CallBudget is the cap.
export const ARTIST_DISCOVER_TIMEOUT_MS = 0;

// Axios timeout for POST /api/artists/sync/run. A pass walks up to 20 favourites
// under one 60-call budget; same reasoning as the discover timeout.
export const ARTIST_SYNC_RUN_TIMEOUT_MS = 0;

// Poll cadence for GET /api/artists/sync/status while the Artists tab is open. The
// answer is a probe sweep plus one sidecar read — cheap, but it only changes when a
// job starts or ends, so a slow poll is enough to keep the idle line honest.
export const ARTIST_SYNC_STATUS_POLL_MS = 20000;

// Axios timeout for the artist-links refresh (POST /api/artists/{id}/links/refresh and
// the MusicBrainz confirm). Two SoundCloud calls plus up to three MusicBrainz calls, and
// MusicBrainz allows one request per second per address — the 10 s default can abort a
// refresh that is simply waiting its turn. `0` disables the client abort.
export const ARTIST_LINKS_TIMEOUT_MS = 0;

// Debounce for the "Add tracks" library search in the artist view and the app-wide
// "Artist zuordnen…" artist search — one request per pause in typing, not per key.
export const ARTIST_ASSIGN_SEARCH_DEBOUNCE_MS = 250;

// Results the "Add tracks" search asks for. The backend caps it at 200; 50 is what a
// person scans before refining the query.
export const ARTIST_ASSIGN_SEARCH_LIMIT = 50;

// Artists the app-wide "Artist zuordnen…" picker lists per search.
export const ARTIST_ASSIGN_PICKER_LIMIT = 20;

// Suggestions requested from GET /api/artists/discover. Matches the backend's own
// DEFAULT_SUGGESTION_LIMIT — the panel is a shortlist, not a directory.
export const ARTIST_DISCOVER_LIMIT = 25;

// Quality audit A-D (QualityAuditView): scan-status poll while a scan runs, report
// refresh during the scan, rows per page, and the spectrogram request timeout - the
// backend decodes the whole file for it (a 2-hour mix takes ~30 s).
export const QUALITY_STATUS_POLL_MS = 1500;
export const QUALITY_REPORT_REFRESH_MS = 10_000;
export const QUALITY_PAGE_SIZE = 300;
export const QUALITY_SPECTROGRAM_TIMEOUT_MS = 120_000;
// Most rows GET /api/quality/report serves per request (PAGE_MAX in
// app/quality_audit/routes.py, 422 above it): longer lists load page by page.
export const QUALITY_PAGE_MAX = 2000;

// Headroom over the backend's own SoundCloud call (SC_REFRESH_TIMEOUT_S = 15 s in
// app/soundcloud_auth.py), not a guarantee: `requests` applies that 15 s per phase
// (connect + read) and `_refresh_lock` serialises concurrent callers, so a slow
// SoundCloud can still outlast any value we pick here. Raising it further only makes
// the user wait longer for the same verdict — the classification in api.js /
// scRefreshClassification.js therefore keys
// on the `auth_expired` marker, and a client abort (no response) reads as transient.
export const SC_REFRESH_TIMEOUT_MS = 20_000;

// Analysis depth levels — settings key `analysis_depth`, request field `depth` on the
// analysis routes. `rekordbox` = what Rekordbox itself computes; `high` adds the
// Stage-E measurements (docs/LIBRARY_ANALYSIS_HANDOVER.md §3.6, decision B5).
export const ANALYSIS_DEPTHS = ['rekordbox', 'high'];
export const ANALYSIS_DEPTH_DEFAULT = 'rekordbox';

// Axios timeout for POST /api/track/{id}/analyze-full. One track takes 35-50 s
// (handover §3.5.1), so the 10 s default aborts the request while the backend keeps
// analysing and writing. `0` disables the client abort.
export const ANALYZE_FULL_TIMEOUT_MS = 0;

// TrackTable: width reserved for each %-width text column (Title/Artist/Album)
// when computing the table's min width, so they never collapse to 0 px.
export const TRACK_TABLE_TEXT_COL_MIN_PX = 160;

// Metadata fixer (Utilities → Name Fixer): apply / revert job polling. A run of a few
// hundred title writes finishes in seconds, so the poll is tighter than the merge's.
export const METADATA_FIXER_POLL_INTERVAL_MS = 750;
export const METADATA_FIXER_MAX_POLL_FAILURES = 5;

// "I reviewed N tracks" confirmation above this many tracks. The scan report carries
// the backend's own value (`review_gate_tracks`); this is the fallback only.
export const METADATA_FIXER_REVIEW_GATE_TRACKS = 50;

// Axios timeout for the USB metadata sync (POST /api/usb/sync sync_type=metadata). It
// plans over every track of the stick, then rewrites both stick databases; a large
// stick takes minutes. `0` disables the client abort.
export const USB_METADATA_SYNC_TIMEOUT_MS = 0;

// Axios timeouts for calls that first scan every drive for the picked stick (up to 4 s,
// twice when a scan is already running) and then work on it. Reading: sync preview and
// CDJ/DJM settings. Writing (reset, settings save): `0`, no client abort, because the
// backend goes on after one and the UI would report a failure for a finished delete.
export const USB_STICK_READ_TIMEOUT_MS = 60_000;
export const USB_STICK_WRITE_TIMEOUT_MS = 0;

// How long the toast of a USB sync stays that failed or ended with warnings (lost play
// history, skipped tracks): the text is too long for the default 3 s.
export const USB_SYNC_NOTICE_TOAST_MS = 12_000;

// Conflict rows the metadata sync result lists before "+ N more".
export const METADATA_SYNC_CONFLICT_ROWS = 20;

// Track-Editor page: zoom steps of the wave (px per second) and how often it asks
// again while the backend still loads a track's cues or beatgrid.
export const TRACK_EDITOR_ZOOM_STEPS = [10, 25, 50, 100, 200, 400, 800];
export const TRACK_EDITOR_ZOOM_DEFAULT = 50;
export const TRACK_EDITOR_POLL_MS = 3000;
// Saving of its cue edits: pause before each automatic retry (the last one repeats), and
// how long closing the app waits for edits that are not saved yet.
export const TRACK_EDITOR_RETRY_MS = [2_000, 4_000, 8_000, 15_000, 30_000];
export const TRACK_EDITOR_CLOSE_FLUSH_MS = 2_000;

// XML library: poll of GET /api/library/notices (file replaced by another program,
// save failed), how long such a toast stays, and the last notice shown in this window.
export const LIBRARY_NOTICES_INTERVAL_MS = 5000;
export const LIBRARY_NOTICE_TOAST_MS = 30_000;
export const LIBRARY_NOTICE_SEEN_KEY = 'lms.libraryNoticeSeen';

// Missing tracks one SoundCloud sync result row lists before "+N weitere". The list
// scrolls; the likes alone can miss thousands, and these rows are plain DOM.
export const SYNC_MISSING_MAX_ROWS = 200;

// How long a dragged track has to be held over a closed folder of the playlist tree
// until the folder opens.
export const FOLDER_OPEN_HOLD_MS = 700;

// Matches the match inspector renders before "+N weitere"; its filter searches all of them.
export const MATCH_INSPECTOR_MAX_ROWS = 200;

// Axios timeout for SoundCloud sync, sync-all, merge and the match preview. They page
// through every playlist and all likes, and wait out rate limits. `0` disables the
// client-side abort: with the 10 s default the UI reported a failure from about 2000
// likes on while the backend went on and wrote the playlists.
export const SC_SYNC_TIMEOUT_MS = 0;
