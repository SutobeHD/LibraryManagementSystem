# app/ INDEX — Python Backend

> Module and endpoint map for the FastAPI backend. Update when adding/removing endpoints or modules.
> Last updated: 2026-09-26

---

## Entry Point & Server Config (`app/main.py`)

FastAPI app (~7500 lines). Security: CORS locked to localhost, `validate_audio_path()` enforces `ALLOWED_AUDIO_ROOTS` sandbox on all file I/O. **Phase-1 Bearer-token auth** (commits `1c7d410..f90f5f8` + `8498937`): every mutation route (POST/PUT/PATCH/DELETE) carries `dependencies=[Depends(require_session)]` from `app/auth.py`. Token is self-generated at sidecar boot (`secrets.token_urlsafe(32)`), printed once as `LMS_TOKEN=<value>` on stdout (captured + scrubbed by Tauri Rust supervisor), and persisted to `%APPDATA%/MusicLibraryManager/.session-token` for the browser-dev fallback. Clients must send `Authorization: Bearer <token>` on every gated request — see `app/auth.py:require_session`. 110/112 mutation routes gated (measured 2026-09-26); the two intentional exceptions are `POST /api/system/heartbeat` (unauth healthcheck, alongside the read-only `GET /api/system/health`) and `POST /api/artists/merge/preview`, which is a POST only because the group can be a long list of names and writes nothing at all. **Phase-1 rate-limit** (`app/rate_limit.py`, commit `e78fb24`): 4 routes (shutdown / restart / sc-auth-token / sc-refresh) additionally carry `@rate_limit(steady=5.0, burst=10, key_mode="both")`.

Marker convention in the route tables below:
- `[AUTH]` — requires `Authorization: Bearer <SESSION_TOKEN>`. Missing/wrong → 401.
- `[RL]` — gated by `@rate_limit` in addition to `[AUTH]`. Excess → 429 with `Retry-After` header.
- `[RB]` — writes the live master.db: in live mode 409 `Rekordbox is running. Close it before <action>.` while a Rekordbox process runs (`_reject_while_rekordbox_runs`, first statement of the handler; fails open when the scan fails). XML mode never scans. Older guarded routes (artist merge/projection, batch-comment, analyze-full/batch, download-names) say so in their row.
- Unmarked rows are open (read-only or heartbeat).

### Library Endpoints
| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/library/tracks` | All tracks with full metadata (XML or live DB depending on mode; `hide_streaming` applied). Query `light: bool = false` — `true` drops `beatGrid`, `Cues`, `positionMarks`, `phrases` from each item (copies via `_light_track`, never mutates the cached dicts USB export / `save_xml` read). Plain array either way, no pagination. Every frontend list view requests light via `fetchLibraryTracks()` (`api/api.js`). A failed read = 500 with the reason; `[]` only without an open library or during a load (`_failed_list`) |
| GET | `/api/playlist/{pid}/tracks` | Tracks in a specific playlist (+ `id`, `ArtistName`, `filename`). Light by default: `light: bool = true` drops `beatGrid`, `Cues`, `positionMarks`, `phrases` (`_light_track`); `light=false` = full rows. Encoded in the threadpool. Unknown id = 404, failed read = 500 with the reason (`db.read_playlist_tracks`); without an open library or during a load `[]`. Same light default for smart evaluate, artist/label/album tracks and artist local-tracks (`_track_list_response`) |
| GET | `/api/track/{tid}` | Single track full detail |
| GET | `/api/track/{tid}/cues` | Hot cues + memory cues for a track |
| GET | `/api/track/{tid}/beatgrid` | Beatgrid data for a track |
| POST | `/api/track/{tid}` `[AUTH]` `[RB]` | Update track metadata fields. Body `TrackUpdateReq {Rating?, ColorID?, Comment?, Genre?}` with `extra="forbid"`: any other key → 422 (was dropped, 200). A value the backend refuses (`app.track_fields.TrackFieldError`, e.g. live `Rating` 9) → 400 naming it; unknown id → 404 `Unknown track id(s): …` (`UnknownTrackIds`, was 500); a failed write → 500 (live: row restored). → `{status, file_tags}`: best-effort write into the audio file via `_file_tag_writeback` (`write_tags_to_files`, default true; `written` / `failed` / `skipped` / `error`). Only fields a file tag stores (`audio_tags.tag_fields`): ColorID alone or a streaming track → `skipped`, file untouched. Existing pictures stay (no cover re-embed). Per file the tag write follows the library-write order (`audio_tags.FileWriteLocks`, taken before `db_lock` is released) |
| DELETE | `/api/track/{tid}` `[AUTH]` `[RB]` | Delete a track |
| POST | `/api/track/cues/save` `[AUTH]` | Save cue points for a track |
| POST | `/api/track/grid/save` `[AUTH]` | Save beatgrid for a track |
| PATCH | `/api/tracks/batch` `[AUTH]` `[RB]` | Batch update metadata on multiple tracks. Body `BatchReq {track_ids, updates}` → `{status: "success", file_tags: {track_id: written\|failed\|skipped\|error}}` (same write-back into the audio file as `POST /api/track/{tid}`, per track; was never written). All or nothing, checked before the first write: 400 (`detail` names the field / value, e.g. `live library cannot write field(s): BPM, Key`) when a key is outside `db.writable_track_fields()` or a value has the wrong type / range; 404 `Unknown track id(s): …` for every id the library lacks (was 500 with the valid rows already written, live). 500 when the write fails: live rbox error partway (`TrackWriteFailed`; rows already written restored from snapshots, `detail` names any it could not restore), XML save failed (memory rolled back). A refused batch touches no file |
| GET | `/api/artists` | All artists (normalized) |
| GET | `/api/artist/{aid}/tracks` | Tracks by artist. Light unless `light=false` |
| GET | `/api/artists/hub` | Artist Hub: favourite artists + Tier-1 backlog (`artists.db` sidecar, no network calls) |
| GET | `/api/artists/browse` | Artist Hub: whole artist list, paged/searchable/sortable (`q`, `limit`≤500, `offset`, `sort=name\|tracks`), each row flagged `is_favourite` |
| POST | `/api/artists/favourites` `[AUTH]` | Favourite an artist by `collection_id` or by raw library `name` |
| DELETE | `/api/artists/favourites/{collection_id}` `[AUTH]` | Un-favourite an artist (idempotent; aliases + links survive) |
| POST | `/api/artists/{collection_id}/sync-mode` `[AUTH]` | Set per-artist catalogue sync mode: `auto` / `review` / `off` |
| GET | `/api/artists/merge/candidates` | Duplicate-spelling groups (case / whitespace / `.-_` / apostrophes / `&`↔`and`), biggest first. Pure read |
| POST | `/api/artists/merge/preview` | Cost one group without touching it: tracks, files, orphans, USB folders. POST for payload size only — writes nothing, no session |
| POST | `/api/artists/merge/apply` `[AUTH]` | Repoint a group onto one canonical artist. Body `{names[], canonical, write_tags?, verify_bytes?, delete_orphans?}` → job id; 409 while another artist-hub job runs or Rekordbox is open |
| POST | `/api/artists/merge/revert/{run_id}` `[AUTH]` | Replay one merge run's journal in reverse → job id. 404 unknown run, 400 if the run is a metadata-fixer run |
| GET | `/api/artists/merge/runs` | Artist-merge runs newest first (fixer runs in the shared undo log filtered out), `note` pre-parsed |
| POST | `/api/artists/projection/sync` `[AUTH]` | Mirror favourites into Rekordbox as the `Artists` folder → job id. `{dry_run}` writes nothing and is allowed while Rekordbox is open; a real run 409s |
| GET | `/api/artists/projection/status` | Folder + per-artist projection state; renders before the library loads |
| GET | `/api/artists/jobs/{job_id}` | Poll one artist-hub job (`kind`, `status`, `total/done/percent/eta_seconds/cancel_requested`, `result`, `error`) |
| GET | `/api/artists/{collection_id}/catalogue` `[AUTH]` | Artist Hub: the artist's SoundCloud catalogue in six **role** buckets (`their_tracks` / `their_remixes` / `remixed_by_others` / `featured` / `uncertain` / `mixes_and_sets`) + `in_library`, `role_counts`, `linked`, `from_cache`, `truncated` and `stop_reason` — which cap actually stopped the fetch, so a caller can tell a cut worth retrying from a ceiling a refetch cannot move instead of guessing from `truncated` alone: `budget` (the shared `CallBudget` ran out mid-walk), `max_tracks` (more tracks came back than the `MAX_CATALOGUE_TRACKS`=2000 cache ceiling holds — applied after the fetch, so it outranks whatever stopped the fetcher), `max_pages` / `max_items` (the fetcher's own caps), empty (nothing stopped it — also what a cache entry written before the key existed reports, named as unknown rather than guessed as the retryable one). Three sources under ONE `CallBudget`, in budget order: own uploads → search by canonical name + every alias → reposts; `sources` reports `ok`/`failed`/`skipped_budget`/`skipped_track_cap`/`not_queried` per source (only `ok` entitles a caller to say nothing is missing; of the two skips only `skipped_budget` says a later run could do better — `skipped_track_cap` means the per-artist ceiling is full and a fresh budget would skip again), with `search_queries_run` / `search_queries_skipped`. Roles come from `app/artist_store/identity.py` (name-driven, remix-aware; uploader URN = the only path to `high`), and every classified track is persisted to `track_identity`. Ownership per row (`in_library` / `local_track_id` / `match_score` / `match_method`) checks the download registry first: a track this app downloaded and imported is owned by identity — `match_method: "downloaded"`, score 1.0, via `_downloaded_local_ids` → `download_registry.local_track_ids` (one bulk read) — while its local id is still in the library, however far the recognizer renamed it; then ISRC, then title. Linking stays manual: an **unlinked** artist is still catalogued by name and the payload carries `link_missing: true` + `link_state`. Carries `truncated` + `stop_reason` (`max_tracks` = the 2000-track cache ceiling, `budget` = the call cap ran out). `?refresh=true` forces past the 6 h TTL cache, at most once per `ARTIST_CATALOGUE_REFRESH_COOLDOWN_S` (60 s) per artist — inside that window the read degrades to the cache instead of spending a second live fetch. Session-gated: a cold read fetches on the user's OAuth token and writes `catalogue_cache` + `track_identity` A refresh that actually fetched also records what it measured in `sync_state`: a complete catalogue clears a stale `partial:` marker, a non-budget truncation writes `capped: <cause>`, and a budget-cut fetch writes nothing so the background pass's consecutive-attempt counter stays intact. Discriminated on `status`: `ok` carries the buckets; `not_linked` / `not_connected` / `artist_gone` carry a `detail` and **no bucket keys**. Fetched on selection only |
| POST | `/api/artists/{collection_id}/link` `[AUTH]` | Bind an artist to a SoundCloud account. Body `{url_or_permalink}` → resolved through `/resolve`; stores URN + permalink + name-match `confidence` against the store's stable `collection_id` (never the artist name, so a merge cannot orphan it). 400 without a token, 404 when the URL resolves to nothing or to a non-user |
| DELETE | `/api/artists/{collection_id}/link` `[AUTH]` | Unbind. Idempotent; collection, aliases, favourite state and the cached catalogue survive |
| POST | `/api/artists/{collection_id}/tracks/{sc_urn}/role` `[AUTH]` | Pin one catalogue track's role by hand — the manual half of identification. Body `{role}` (`primary` / `remixer` / `remixed_by_other` / `featured` / `uncertain`, or `null` to unpin). Stored as `user_override` in `track_identity` and **wins over the classifier on every later read**; the classifier's own verdict stays visible in `classifier_role`. 400 unknown role, 404 when the track has no identity row yet (open the catalogue first — no invented rows) |
| GET | `/api/artists/{collection_id}/identities` | The local artist→track identity table: `sc_urn`, `isrc`, `title`, `uploader_urn`, `role`, `confidence`, `user_override`, `first_seen`/`last_seen`. Read-only, no SoundCloud call, no ownership verdict |
| GET | `/api/artists/{collection_id}/links` | Artist Hub: where the artist lives online — stored profile links in display order (`links.SERVICES` order, then source rank), `hidden_count` (hidden links counted, never listed), `last_fetch` (`fetched_at` + per-source status of the last Find-links click; `null` before the first) and `musicbrainz` (binding: `mbid`, `url`, `anchored`). No network, no session gate. 404 unknown collection |
| POST | `/api/artists/{collection_id}/links/refresh` `[AUTH]` | Find links — user-initiated only (the click, or right after the user linked an account). Body `{musicbrainz?: bool = true}` (`false` = SoundCloud only). SoundCloud read only for a **linked** account (`GET /users/{urn}` + `/web-profiles`, bio parsed for known-service URLs / `IG: @name` handles) within `links.LINKS_CALL_BUDGET` (3); no linked account ⇒ the links an earlier binding contributed are dropped. MusicBrainz via the linked SC URL (anchored) or a user-confirmed MBID. Answers the `/links` payload + `sources` (`soundcloud`: `ok`/`not_linked`/`not_connected`/`not_found`/`failed`/`skipped_budget`; `musicbrainz`: `ok`/`no_match`/`needs_confirmation`/`ambiguous`/`not_found`/`failed`/`not_queried`), `musicbrainz_candidates` (a name match only **offers** — score ≥ 90 plus a spelling that folds to ours; binds nothing), `musicbrainz_detail`, `changes` (`added`/`updated`/`removed`), `calls_used`. A source that did not answer keeps every link it gave before — only `ok` entitles "no links". Expired / unrenewable SC login = `not_connected`, not an error; the token never enters the payload or a log |
| POST | `/api/artists/{collection_id}/links` `[AUTH]` | Add a profile link by hand. Body `{url}` (≤ 2048). Same `links.classify_url` gate as fetched URLs — http(s) only, no credentials, no IP / single-label / local hosts (`*.localhost`, LAN suffixes, wildcard-IP DNS), default ports, stored canonical — so a pasted `javascript:` string is a 400, never a row. A manual link outranks every fetched source and no refresh rewrites it; re-adding a hidden link un-hides it. → `{link}` |
| POST | `/api/artists/{collection_id}/links/remove` `[AUTH]` | Take one link off by `{url_key}`: manual link **deleted**, fetched link **hidden** — the hide lives in the row and outlasts every refresh (a delete would only last until the next fetch). → `{outcome: "deleted"\|"hidden"}`; 404 unknown `url_key` |
| POST | `/api/artists/{collection_id}/links/restore` `[AUTH]` | Un-hide every link the user took off this artist. Idempotent → `{restored: N}` |
| POST | `/api/artists/{collection_id}/links/musicbrainz` `[AUTH]` | Bind the MusicBrainz artist the user picked from `musicbrainz_candidates` — the only way a name match becomes a binding. Body `{mbid}` (400 if not an MBID). Runs the refresh in the same click and answers with its payload. A confirmed pick is never second-guessed by a later refresh |
| DELETE | `/api/artists/{collection_id}/links/musicbrainz` `[AUTH]` | Unbind MusicBrainz ("not this artist"); its links leave **now**, not at the next refresh. Hidden links stay hidden. Idempotent → `{removed}` + the `/links` payload. While the linked SC URL maps to exactly one MB artist the next refresh re-anchors from it — unbinding is for a wrong pick |
| GET | `/api/artists/{collection_id}/soundcloud/candidates` `[AUTH]` | "Which SoundCloud account is theirs?" — ONE `sc_api.search_users` call on the canonical name (`ARTIST_SC_CANDIDATES_CALL_BUDGET` = 2), ranked by `links.rank_soundcloud_accounts`: `match` = `exact` / `close` (same after dropping punctuation + spaces) / `weak`, more followers first within a tier, top 5. Suggestions only, writes nothing — the bind stays the user's click on `POST …/link`. Session-gated although a GET: the search runs live on the user's OAuth token. 400 no name / not connected, 401 `auth_expired`, 429 rate-limited |
| GET | `/api/artists/{collection_id}/local-tracks` | The artist page's local half (`artist_store.attribution.local_tracks`): every library track credited to them + `artist_role` (`role`/`confidence`/`source`/`detail`) — Artist field across every alias spelling, then Remixer field + title credits (`(X Remix)`, `feat. X`, `X - Title`), then the user's assign / exclude rows (later layers win). Plus `counts` (per role + `manual` + `total`), `excluded` (with `would_be`), `assigned_missing` (manual rows whose track left the library or whose id now names another recording — `reason: gone\|replaced`), `library_names`, `stored`. Read-only, no network, no session gate. **No `_artist_collection_or_404`**: hub/browse ids for library spellings nothing has stored yet must still list tracks — 404 only when neither the store nor the loaded library knows the id. No library ⇒ `library_loaded: false` ("not loaded", never "has no tracks"). Track rows light unless `light=false` |
| GET | `/api/artists/{collection_id}/local-tracks/candidates` | Library search behind "Add tracks": case-insensitive substring (plus `fold_key` form) over Title / Artist / Remixer; `q`, `limit` (default 50, cap 200). Each hit carries this artist's current `artist_role` (null = not theirs) and `excluded`. Blank query ⇒ nothing (a search box, not a browser). 404 like the page. Registered before `…/local-tracks/{track_id}` (Starlette serves the first match). Read-only |
| POST | `/api/artists/{collection_id}/local-tracks/{track_id}` `[AUTH]` | Correct one track's attribution. Body `{action: "assign"\|"exclude"\|"clear", role?, name?}` — `exclude` beats every automatic match, `assign` adds any library track under `role` (default `primary`; `uncertain` is not assignable), `clear` hands it back to the automatic layers (needs no loaded library). Keyed by library content id (never `art_{i}`) with a title/artist snapshot. `name` stores a library-only artist on the first write — only a name that derives exactly this id. → `{track, counts, excluded_count, action}`; `track` is the light row (`_light_track`) unless `light=false`. 404 unknown collection (no deriving `name`) / track not in the loaded library, 409 library not loaded, 400 unknown role, 422 unknown action. Writes the `artists.db` sidecar alone under its own lock — never `master.db`, no `db_lock` |
| POST | `/api/artists/{collection_id}/download-missing` `[AUTH]` | Queue missing tracks through the existing SC downloader → job id. Body `{sc_ids[]}` **or** `{auto_queue: true}`, never both: auto-queue may only pick tracks the identity layer marked `auto_queue_allowed` (role `primary`/`remixer` at `high`/`medium`) that the diff proved missing — a review-bucket row (`remixed_by_others` / `featured` / `uncertain`) or an excluded mix has to be named. Reads the catalogue cache only (no metadata calls of its own), refuses more than `ARTIST_DOWNLOAD_MAX_TRACKS` per run instead of trimming, 409 while a batch is in flight or the catalogue is not fetched. |
| GET | `/api/artists/download/status` | Poll one batch download by `job_id` (`total/done/percent/eta_seconds/cancel_requested`, `succeeded/skipped/failed`, `errors[]`, `call_cap`). Same envelope as `/api/phrase/batch/status` |
| GET | `/api/artists/discover` `[AUTH]` | Artist Hub: artists you do **not** own yet, seeded from your favourites. Two tiers under ONE `CallBudget` (`discovery.DEFAULT_DISCOVERY_BUDGET`): `GET /users/{urn}/related` once per **linked** favourite — at most **one hop**, never a hop on a result — plus a zero-call uploader co-occurrence pass over catalogues already cached in the sidecar. Never a bare list: `sources` reports `ok`/`failed`/`skipped_budget`/`not_queried` (related) and `ok`/`no_data` (co-occurrence), `sources_detail` names the seeds that were queried / failed / skipped / are unlinked, and `excluded_against` says what the "you do not have this yet" filter was actually checked against — an empty `suggestions` with a non-`ok` source means "we could not look", never "nothing found". Signed out is not an error (related = `not_queried`, `soundcloud.connected: false`, the offline tier still answers). `limit` is capped at 4× the default. Session-gated: the related tier has no cache and hops live on the user's OAuth token |
| GET | `/api/artists/sync/status` | Artist Hub: may a background pass run right now, and what did the last one do. `enabled` = the `artist_background_sync` setting (default **off**), `running` = a pass is in flight, `idle`/`reason`/`probes` = the composed idle signal from `app/artist_store/sync.py` (library load, job locks, phrase batch, artist jobs, duplicate scan, SC downloads, local imports, plus the `analyze_batch` counter registered by `app/main.py`), `stale_ignored` = tracker entries dropped as abandoned, `unobservable` = load paths nothing can see (the route drops entries a probe now covers), `last_run` = the stored run record or `null`, `artists[]` = per-favourite `mode` / `last_sync_at` / `last_error` (`null` = never synced, never printed as a date). `last_error` is the only per-artist status column the schema has, so the background pass also parks two **non-failure** markers in it: `partial: #<n> <cause>` (budget cut it short, refetched first next pass) and `capped: <cause>` (a permanent ceiling, not retried). The Hub renders those "(partial)" / "(capped)" and only a bare error text as "(failed)" — prefixes mirrored in `frontend/src/components/artistHub/discoveryCopy.js`. Read-only, no session gate |
| POST | `/api/artists/sync/run` `[AUTH]` | Artist Hub: run one background pass now → the run record (`artists_synced`, `artists_partial`, `artists_skipped`, `reason_stopped`, `calls_used`/`call_budget`, `downloads_queued` — always 0 —, `errors[]`, `results[]`). Refreshes the catalogue of every favourite whose mode is `auto`/`review` — budget-cut refreshes first, then oldest-last-synced — through `_artist_catalogue_view(..., budget=)` so the whole run shares ONE cap (20 artists / 60 calls). Each `results[]` row carries a `status`: `ok` · `fresh` (inside the 6 h TTL, no call spent) · `partial` · `capped` · `error` · or a typed catalogue state. **`partial` vs `capped`** is decided by the measurement, never by guesswork: `partial` when the catalogue's `stop_reason` is `budget` **or** the shared budget is already exhausted — calls were spent, the thin payload has already overwritten the cached one, and a later pass can do better, so it counts under `artists_partial` (never `artists_synced`), writes a `partial: #<n> <cause>` marker into `sync_state.last_error` and sorts first on the next pass while its consecutive-cut count stays below `MAX_CONSECUTIVE_PARTIALS` (2) — cut short twice in a row and it rejoins the normal TTL order. `capped` = any other truncation (the 2000-track ceiling, the fetcher's page/item caps): permanent, so it writes a `capped: <cause>` marker, is **not** retried first and **does** count as a finished sync — the refresh is as complete as this artist's catalogue can be. It **never downloads and never queues**. `{force: true}` runs with the opt-in setting off but does **not** bypass the idle check — a busy app answers 200 with `reason_stopped: "busy:<probe>"`, which is an answer, not an error. 409 while a pass is already running |
| GET | `/api/genres` | All genres |
| GET | `/api/genre-atlas/suggest` | Read-only genre-atlas candidates for free text (title/artist/genre/comment/label/soundcloud, bpm, limit) |
| GET | `/api/track/{tid}/genre-suggestions` | Read-only genre-atlas candidates for one library track, plus `library_genre` spelling per candidate; 404 if the track is missing |
| GET | `/api/labels` | All labels |
| GET | `/api/albums` | All albums |
| GET | `/api/label/{aid}/tracks` | Tracks by label. Light unless `light=false` |
| GET | `/api/album/{aid}/tracks` | Tracks by album. Light unless `light=false` |
| GET | `/api/artwork` | Serve artwork image for a track (path param) |

### Playlist Endpoints
| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/playlists/tree` | Full playlist tree (nested folders + playlists) |
| POST | `/api/playlists/create` `[AUTH]` `[RB]` | Create playlist (`type` "1") or folder ("0"). → `{status: "success", id: "<playlist id>"}` (was the whole node dict); 500 when the backend created nothing (was `success` + `id: null`); 409 while the XML library file is not open (`LibraryNotOpen`) |
| POST | `/api/playlists/rename` `[AUTH]` `[RB]` | Rename playlist |
| POST | `/api/playlists/move` `[AUTH]` `[RB]` | Move playlist in tree |
| POST | `/api/playlists/delete` `[AUTH]` `[RB]` | Delete playlist |
| POST | `/api/playlists/add-track` `[AUTH]` `[RB]` | Add track to playlist |
| POST | `/api/playlists/remove-track` `[AUTH]` `[RB]` | Remove track from playlist |
| POST | `/api/playlists/reorder` `[AUTH]` `[RB]` | Reorder tracks within playlist |
| POST | `/api/playlists/smart/create` `[AUTH]` `[RB]` | Create smart-playlist with rules |
| POST | `/api/playlists/smart/update` `[AUTH]` | Update smart-playlist rules |
| GET | `/api/playlists/smart/{pid}/evaluate` | Re-evaluate smart-playlist against current library. Light unless `light=false` |
| POST | `/api/playlists/folder/create` `[AUTH]` `[RB]` | Create folder node in playlist tree |

### Audio Endpoints
| Method | Path | Description |
|--------|------|-------------|
| GET, HEAD | `/api/stream` | Stream audio file (sandboxed, query param `path`). Range per RFC 7233 via `_byte_range_response` (`playable_audio.parse_range`): one range `a-b` / `a-` / `-n` → 206 (`-n` past the size = whole file); no, malformed or multi-range header → 200 whole file (no multipart); unsatisfiable → 416 `Content-Range: bytes */size`. HEAD: same status + headers (Content-Length, Accept-Ranges), no body, no file read. AIFF goes out as WAV computed on the fly (`app/playable_audio.py`; Chromium/WebView2 decode no AIFF), 415 for encodings it cannot serve. Content-Type: mp3 `audio/mpeg`, flac `audio/flac`, m4a `audio/mp4`, wav `audio/wav`, ogg `audio/ogg` |
| GET, HEAD | `/api/audio/stream` | Identical response to `/api/stream` (shared `_audio_stream_response`; handler `stream_audio_file`; used by `DawEngine.js`). Was a plain `FileResponse` until 2026-11 (Starlette 0.35 ignores Range → 200 + whole body) |
| GET | `/api/audio/waveform` | Multiband waveform data (`pps` >= 1, points-per-second); computed off-loop, disk-cached per (file mtime+size, pps) |
| POST | `/api/audio/analyze` `[AUTH]` | Start async analysis → returns `{ task_id }`. Body `{ file_path, depth? }` — `depth` = `rekordbox` \| `high` \| null (null → stored `analysis_depth` setting; the old `mode` speed/accuracy knob and its 120 s cap are gone, a legacy `mode` key is ignored); `file_path` goes through `validate_audio_path` (400 bad path/extension, 404 missing, 403 outside `ALLOWED_AUDIO_ROOTS`) |
| GET | `/api/audio/analyze/{task_id}` | Poll analysis result: `{ status, bpm, key, confidence }` |
| POST | `/api/audio/slice` `[AUTH]` | Slice audio file at beat positions |
| POST | `/api/audio/render` `[AUTH]` | Render audio with FFmpeg (format conversion, export) |
| POST | `/api/audio/import` `[AUTH]` `[RB]` | Import a local audio file into the library. Optional form field `convert` = JSON of `ImportConvertOptions` (`target`, `bitrate_kbps` 32-320, `sample_rate`, `backup_originals`): the upload is converted first (`app/import_convert.py`), the row is the new file |
| POST | `/api/track/{tid}/analyze` `[AUTH]` | Full analysis pipeline on single track. Optional body `{ depth? }` (`rekordbox` \| `high`; null → stored setting) |
| POST | `/api/track/{tid}/analyze-full` `[AUTH]` | Analyze + write ANLZ files + update master.db in one call. Body: `{ force: bool, depth?: 'rekordbox'|'high' }` (depth null → stored `analysis_depth`; resolved once per request before the single-flight claim). 409 when not in live mode / live library not loaded (`db.get_analysis_writer()` is None) or when Rekordbox is running. Writer errors map by `reason` (`_ANALYZE_FULL_ERRORS`): `track_not_found` → 404, `no_anlz_path` / `audio_missing` → 409, anything else → 500; fixed `detail` strings, never the writer's `error` text (can hold an absolute path). Single-flight with `analyze-batch` (`_analysis_db_run_lock`): 409 while either runs. Before 2026-10 it answered 400 in every mode (`hasattr` probe on the facade). Ok body `data` = `_public_analysis_result`: no file paths, `anlz_paths` → `anlz_files` (kinds written, e.g. `["dat", "ext"]`) |
| POST | `/api/library/analyze-batch` `[AUTH]` | Batch analyze multiple tracks; NDJSON streaming progress. Body: `{ track_ids: [int], force: bool, depth?: 'rekordbox'|'high' }` (depth resolved once per batch). Same 409 gates as `analyze-full`, incl. the shared single-flight slot; the stream's `finally` or the response's `BackgroundTask` frees it (whichever first), so a stream that never starts cannot leak it. One line per track via `_public_analysis_result`: `track_id`, `index`, `total`, `analyzed`/`skipped`/`errors` counters, `status`, `reason`, results (`bpm`, `key`, `camelot`, …), `anlz_files`; no file paths — an error's text is the fixed per-`reason` detail of `analyze-full` |
| GET | `/api/library/analyze-status` | Report analysis engine capabilities + count of unanalyzed tracks |

### Project (DAW / RBEP) Endpoints
| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/projects` | List `.rbep` project files |
| POST | `/api/projects/save` `[AUTH]` | Save non-destructive edit project to `.rbep` |
| GET | `/api/projects/{name}` | Load and parse a specific `.rbep` project |
| GET | `/api/projects/rbep/list` | List available `.rbep` files (`%APPDATA%/MusicLibraryManager/edit-projects` + legacy `archive/data/prj`, read-only) |
| GET | `/api/projects/rbep/{name}` | Get parsed content of a `.rbep` project |
| GET | `/api/projects/rbep/{name}/raw` | The `.rbep` file as written (DAW browser opens a listed project); 404 outside the project folder |
| POST | `/api/projects/rbep/{name}` `[AUTH]` | DAW Save: `{content, overwrite}` -> `<name>.rbep` in the project folder, text as sent; 409 when `overwrite` is false and the name is listed, 400 for a name no file may have |

### Library Management Endpoints
| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/library/status` | Library load state, mode (XML/live), path; `loading` = a (re)load runs, `tracks` is a partial count |
| GET | `/api/library/quality-stats` | Lossless/lossy track counts of the loaded library (`quality_audit.probe.is_lossy_file` for the extensions in `library_format_swap.LIBRARY_AUDIO_EXTS`; `.m4a` / `.mp4` / `.wav` / `.ogg` by the codec inside, unreadable = lossy, `.wav` = lossless); a lossless file that was made from a lossy one counts as lossy (`quality_audit.scanner.library_origins`; its new records get their digest after the response, `origins.pin`). Counts only rows whose file exists on disk. Returns `{lossless, lossy, total, missing}`, `total = lossless + lossy`, `missing` = rows with a path but no file; streaming entries and unknown extensions (e.g. `.wma`) count as neither. Zeros when no library is loaded. Called by `ImportView` |
| GET | `/api/library/format-swap/file-type-repair` `[AUTH]` | AIFF rows with the old FileType 6 (`app/filetype_repair.py`): `{available, to_repair, already_right, samples, other_mismatches, other_samples, last_batch, job}`; XML mode `{available: false}` |
| GET | `/api/library/format-swap/file-type-repair/job` `[AUTH]` | Progress of the running repair / undo or the result of the last one |
| POST | `/api/library/format-swap/file-type-repair` `[AUTH]` `[RB]` | Start the repair 6 -> 12 as a background job, body `{limit?}` (>= 1). 409: Rekordbox open, XML library, nothing to repair, another run; 500 when snapshot or undo list fails, nothing written |
| POST | `/api/library/format-swap/file-type-repair/{batch_id}/undo` `[AUTH]` `[RB]` | Start setting one batch back to 6, only rows still on 12. 404 unknown batch, 409 already undone |
| POST | `/api/library/mode` `[AUTH]` | Switch between XML and live (SQLite) mode |
| POST | `/api/library/load` `[AUTH]` | Load or reload the library under `db_lock`: master.db in live mode, else `path` or the open XML. A file that fails halfway leaves the open library as it was; an XML that does not load answers `status: "error"` with `reason` (`missing` / `unreadable`), `message` and `file` |
| POST | `/api/library/unload` `[AUTH]` | Unload current library |
| POST | `/api/library/new` `[AUTH]` | Create a new empty library. Body `{path?, replace?}`. 409 `reason: "file_exists"` for a file with content unless `replace`; then the old file is kept as a dated copy first (`backup`) |
| GET | `/api/library/notices` `[AUTH]` | What the background save did to the XML file: replaced from outside (`external_change`, with `copy`) or not saved (`save_failed`). `?after=<id>` returns newer ones only |
| POST | `/api/library/sync` `[AUTH]` | Persist current state (XML mode writes rekordbox.xml; live mode is a no-op). `status: "error"` when nothing was written, also while the file is not open |
| POST | `/api/library/smart-playlists` `[AUTH]` `[RB]` | Generate smart playlists from rules |
| POST | `/api/library/scan-folder` `[AUTH]` `[RB]` | Background scan of a directory; auto-imports audio files not yet in library. Body: `{ path: str }`. Dedup per file against the live `db.tracks` via `_is_known_audio_path`; `resolve()` memoised in `_resolve_cached`, cleared at batch start |
| POST | `/api/library/import-paths` `[AUTH]` `[RB]` | Bulk-import a list of explicit file paths (files or folders). Optional `convert` block (same fields as `/api/audio/import`): per file convert -> import -> original into the backup folder; 409 when the target has no encoder or the Rekordbox library cannot hold it; a refused backup folder answers like an export folder (403 / 409 / 422). Same dedup as scan-folder: live `db.tracks` per file (a track another writer adds mid-batch is skipped, not re-imported), memo cleared at batch start. With `convert` a source is also skipped when the library holds the file made of it earlier (record source -> converted file, `import_convert.converted_before`, never by name). Originals in a backup folder are left out unless that folder itself is dropped |
| POST | `/api/library/clean-titles` `[AUTH]` `[RB]` | Clean track title strings (remove tags, fix encoding) |
| GET | `/api/library/folder-watcher/status` | Report active folder-watcher state |
| POST | `/api/library/folder-watcher/add` `[AUTH]` | Register a folder for auto-watch + auto-import |
| POST | `/api/library/folder-watcher/remove` `[AUTH]` | Stop watching a folder |
| GET | `/api/import/tasks` | List pending/completed import tasks. Converted files: stage `Converting`, fields `converted_path`, `backup_path`, `note` |
| GET | `/api/import/options` `[AUTH]` | Import panel: convert targets with `available` + `reason` (no encoder / not possible in the Rekordbox library), sample rates per target, backup folder + `backup_dir_problem` |
| POST | `/api/import/backup-dir` `[AUTH]` | Set the folder for originals of converted imports (`{path}`, empty = default `~/Music/LMS Import Originals`). Validated like export folders; returns the same payload as `/api/import/options` |
| POST | `/api/import/tasks/clear` `[AUTH]` | Clear completed import tasks |
| POST | `/api/debug/load_xml` `[AUTH]` | Debug endpoint: reload XML from disk |

### Rekordbox XML Endpoints
| Method | Path | Description |
|--------|------|-------------|
| POST | `/api/xml/import` `[AUTH]` | Load an uploaded Rekordbox XML as the XML library (multipart `file`). 409 in live mode, 400 with the reason for an unreadable or cut-off file; the previous file is kept as `rekordbox.backup-<stamp>.xml` |
| POST | `/api/xml/clean/scan` `[AUTH]` | XML Cleaner: check a file on this computer. Body `{path, audio=true}`: absolute local `.xml` path (network paths refused). Returns a job; its `result` holds the counts per kind |
| POST | `/api/xml/clean/upload` `[AUTH]` | Same check for an uploaded file (multipart `file`, `audio`); its clean copy goes to the export folder |
| GET | `/api/xml/clean/jobs/{id}` `[AUTH]` | `{status, stage: read\|files\|audio\|write\|check, percent, error, result}` of the one scan or write job |
| POST | `/api/xml/clean/jobs/{id}/cancel` `[AUTH]` | Stop it; a half-written copy is deleted |
| GET | `/api/xml/clean/scans/{id}/items` `[AUTH]` | One page of findings (`kind`, `offset`, `limit`): before, after, note, twin members |
| POST | `/api/xml/clean/scans/{id}/preview` `[AUTH]` | Numbers of the copy for `{fixes: {kind: {exclude: [row], keep: {row: track}}}}`; writes nothing |
| POST | `/api/xml/clean/scans/{id}/write` `[AUTH]` | Write `<name>-clean.xml` with those fixes as a job; never overwrites, never touches the original or the open library |
| DELETE | `/api/xml/clean/scans/{id}` `[AUTH]` | Forget the scan and its staged upload |
| POST | `/api/rekordbox/export` `[AUTH]` | Export tracks to Rekordbox-compatible XML. Body `RbxSyncReq {track_ids?, filename?, playlist_id?, playlist_name?, whole_library?}`: `whole_library` = every track plus the whole folder/playlist tree (smart playlists as plain lists); `playlist_id` = one library playlist, or a folder with its subtree as nested `NODE Type="0" Count`, tracks in playlist-view order; `track_ids` + `playlist_name` = those tracks as one playlist (`NODE Type="1" KeyType="0" Entries`); `track_ids` alone = PLAYLISTS holds ROOT only (`Count="0"`). `playlist_name` also renames a `playlist_id` export. Streaming tracks (`soundcloud:`/`spotify:`/`tidal:`/`beatport:`/`http(s):`) are left out of COLLECTION and playlists. `filename` reduced to its basename, `.xml` appended when missing, default `rekordbox_export.xml`, must resolve inside `EXPORT_DIR` (`_rbx_export_path`) → `{status, message, path, exported, skipped_streaming, playlist, playlists}` (`playlists` = count without folders). 400 on an unusable name (`..`, `?<>|:`, control chars), on more than one of `whole_library` / `playlist_id` / `track_ids`, or when no exportable track is left (none known / all streaming); 404 for an unknown `playlist_id` |
| POST | `/api/rekordbox/import` `[AUTH]` `[RB]` | Add/update tracks from a Rekordbox XML export, matched by normalised path; writes only fields the active library stores and only changed ones (`details`: added/updated/unchanged/errors/not_written). `status` success/partial/error. 404 when `xml_path` does not exist |
| POST | `/api/file/write` `[AUTH]` | Write raw XML content to a file (sandboxed) |
| POST | `/api/file/reveal` `[AUTH]` | Open OS file-manager at the given sandboxed path |

### Extended Finder Endpoints (`app/extended_finder/routes.py`)
| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/extended/candidates` | Tracks with a longer version: own library first, then stored SoundCloud hits, each with source, length difference, reason, band (`track_id`, `band`, `include_dismissed`, `limit`, `offset`). Never goes online |
| POST | `/api/extended/scan` `[AUTH]` | Background SoundCloud search for `track_ids` or all tracks that look short; max. 300 searches per run, cached; 409 while one runs |
| GET | `/api/extended/jobs/{job_id}` | Progress of the last search, with a note when SoundCloud could not be asked |
| POST | `/api/extended/stop` `[AUTH]` | End the running search |
| POST | `/api/extended/dismiss` `[AUTH]` | Hide one hit (`undo: true` takes it back) |
| POST | `/api/extended/accept` `[AUTH]` | Mark one hit as wanted; no download |

### Insights Endpoints
| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/insights/low_quality` | Tracks below the bitrate threshold (setting `insights_bitrate_threshold`, 320). A file made from a lossy one counts with that original's bitrate: always for an MP3, for another codec only in tier C/D (AAC below 186 kbps); an AIFF from AAC 256 is not listed (`quality_audit.origins.limiting_kbps` over `scanner.library_origins`: the audio decides, so a renamed file keeps its original and a replaced one loses it). An `.m4a`/`.mp4`/`.aac` counts with file size * 8 / length (embedded cover included), listed only in tier C/D (below 186 kbps) and below the threshold; from 500 kbps it is ALAC and stays out; the returned `Bitrate` is that rate, not the cached one |
| GET | `/api/insights/no_artwork` | Tracks missing embedded artwork |
| GET | `/api/insights/lost` | Tracks whose file paths no longer exist on disk |

### Upgrade Finder Endpoints (`app/quality_audit/upgrade_routes.py`)
Better files for C/D tracks from a folder. Records decisions only: no audio file and no Rekordbox database changes.

| Method | Path | Description |
|--------|------|-------------|
| POST | `/api/quality/upgrades/scan` `[AUTH]` | Start the background search. Body `{folder, track_ids?, workers?}`; folder absolute and inside `ALLOWED_AUDIO_ROOTS` (400 / 403 / 404), 409 while one runs, 503 without a library |
| POST | `/api/quality/upgrades/stop` `[AUTH]` | Stop it; what was found stays |
| GET | `/api/quality/upgrades/status` `[AUTH]` | State, phase, `done`/`total` and counters (`files`, `targets`, `pairs`, `upgrade`, `doubtful`, `not_better`, `other_length`, ...) |
| GET | `/api/quality/upgrades` `[AUTH]` | Findings, worst tracks first. `verdict` = `upgrade` (default) / `doubtful` / `all`, `state` = `open` / `accepted` / `rejected`, `track_id`, `limit`, `offset`; per row `exists`, `changed`, `track_changed` |
| POST | `/api/quality/upgrades/{id}/decision` `[AUTH]` | `{decision: accept / reject / reopen}`; accept answers 409 when the file is gone or changed |

### Tools Endpoints
| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/tools/duplicates` | Find duplicate tracks (title + artist matching) |
| POST | `/api/tools/duplicates/merge` `[AUTH]` `[RB]` | Merge a set of duplicate tracks (XML only: deletes rows; live → 409) |
| POST | `/api/tools/duplicates/merge-all` `[AUTH]` `[RB]` | Auto-merge all detected duplicates (XML only, live → 409) |
| POST | `/api/tools/rename` `[AUTH]` | Rename tracks (not supported in XML-only mode) |
| POST | `/api/tools/batch-comment` `[AUTH]` | Batch update comments on multiple tracks. Body `{source_id: "LIB"\|playlist_id, action: remove\|replace\|append\|set, find?, replace?}` → `{status, count}`. Runs `batch_worker.apply_batch_comment` in-process on the live library's rbox connection (`db.active_db.db`), each track's re-read + `update_content` under `db_lock()` (per track, not per run), and refreshes the cached `Comment` of every changed track; 409 outside live mode or while Rekordbox runs, 422 for any other `action` (`Literal`), 404 for a `source_id` that is neither `LIB` nor a playlist (`UnknownPlaylistError`); elapsed time logged on every exit. Plain `def` (threadpool), off the event loop. Was hard-wired to `%APPDATA%/Pioneer/rekordbox[6]/master.db`, then a `[sys.executable, batch_worker.py]` subprocess — in the frozen build that booted a second sidecar (fresh `LMS_TOKEN=` logged, token file overwritten) |
| POST | `/api/metadata/merge` `[AUTH]` | Merge metadata from one track into another |
| GET | `/api/metadata-fixer/scan` `[AUTH]` | Metadata fixer: every malformed artist/title finding of the loaded library (`detector` rules 1/2/4/5/6/7/8, `?rules=4,7` filters). → `{scan_id, tracks_scanned, tracks_with_matches, elapsed_ms, rules[{rule_id,name,active,count}], matches[{key, track_id, rule_id, rule_name, applicable, preselect, note, title, artist, before, suggested}], review_gate_tracks, write_tags}`. Pure read: no `master.db` write, no undo-log row. 400 before the library loads |
| GET | `/api/metadata-fixer/scan.csv` `[AUTH]` | Same scan as CSV attachment, one line per changed field; UTF-8 BOM, formula-lead cells (`= + - @`) prefixed with `'` |
| POST | `/api/metadata-fixer/apply` `[AUTH]` `[RB]` | Write reviewed findings. Body `{items[{track_id, rule_id, before}], reviewed?}` → `{job_id, total, tracks, skipped, write_tags}`. `before` = the values the scan showed: a row changed since is skipped (`changed_since_scan`), re-checked again inside `db_lock` per write against `master.db` (raw column, artist resolved by id; an edit made in Rekordbox counts as `stats.stale`). `skipped` is repeated in the job result (same list). Several findings of one track are composed in catalogue order. > 50 tracks need `reviewed` == track count (400 otherwise). 409: Rekordbox open, another fixer or artist-hub job running, nothing left to apply. Tags follow `write_tags_to_files`. Journalled in `metadata_fixer_log.db` (`note.kind = metadata_fixer`) |
| POST | `/api/metadata-fixer/revert` `[AUTH]` `[RB]` | Replay one fixer run in reverse. Body `{run_id}` → job id. Raw `DjmdContent` column restore (`title` / `artist_id`); a field whose `master.db` column no longer holds the run's journalled post-image (edited since, in the app or in Rekordbox) is left alone (`stats.conflicts`, once per field — older stacked fixes of it wait, as behind a refused write). Re-tagged files: byte-exact from the tag-write backup only if the app had not written the file before the run (`files_exact`), else the old values are re-written into the tags (`files_rewritten`; FLAC/OGG bytes then differ). An artist row an Artist fix created stays, unreferenced. Anything left keeps the run `revert_partial`; a second revert retries it. 404 unknown run, 400 for an artist-merge run |
| GET | `/api/metadata-fixer/runs` `[AUTH]` | Fixer runs newest first: `{run_id, created_at, status, rule_ids, changes, pending, tracks, write_tags}`. Artist merges filtered out. Never creates the log file |
| GET | `/api/metadata-fixer/jobs/{job_id}` `[AUTH]` | Poll one apply / revert job: `{kind, status running\|done\|error, total, done, percent, result, error}`. 404 unknown (records are in memory) |

### SoundCloud Endpoints
| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/soundcloud/playlists` | Fetch SC playlists for authenticated user |
| GET | `/api/soundcloud/me` | Get authenticated SC user profile (401 `auth_expired`, 429 on an SC rate limit) |
| POST | `/api/soundcloud/auth-token` `[AUTH]` `[RL]` | Store the SC OAuth credentials (called after the Tauri OAuth flow). Body `{token, refresh_token?, expires_in?}` — `expires_in` 60..86400. Persists through `app/soundcloud_auth.py:store_tokens`; empty `token` = logout (`clear_tokens`). Returns `{status, persistent, refreshable}` — never any token material. Rate-limited: 5 req/min steady, burst 10, `key_mode="both"`. |
| POST | `/api/soundcloud/refresh` `[AUTH]` `[RL]` | Renew the stored access token from the stored refresh token (`soundcloud_auth.refresh`, single-flight, stale-token guarded). `200 {status: "refreshed"}` · `401 {status: "expired"}` on `AuthExpiredError` (keyring already cleared → user must sign in) · `503 {status: "unavailable"}` on `TransientRefreshError` (SoundCloud unreachable, stored login kept). Returns no token. The axios 401 interceptor calls this **before** falling back to the interactive Tauri login, so browser-dev renews too. |
| GET | `/api/soundcloud/auth-status` | Local keyring probe — `{authenticated, refreshable, source: "oauth"\|"legacy"\|null, expires_in_s}` without any network round-trip. `refreshable` is the only flag that entitles the UI to say the session renews itself; `expires_in_s` is clamped at 0 and `null` for a legacy session that carries no expiry. UI uses this on mount instead of `/me` to avoid the 100-500 ms SC round-trip and the `sc:auth-expired` interceptor noise. |
| GET | `/api/soundcloud/settings` | Get SC-specific settings (target folder, etc.) |
| PUT | `/api/soundcloud/settings` `[AUTH]` | Update SC settings |
| POST | `/api/soundcloud/preview-matches` `[AUTH]` | Preview library matches for SC playlist tracks (dry run) |
| POST | `/api/soundcloud/sync` `[AUTH]` `[RB]` | Run SC playlist sync (match + mark); `SC_<title>` is created only once a track matched |
| POST | `/api/soundcloud/sync-all` `[AUTH]` `[RB]` | Sync all SC playlists at once |
| POST | `/api/soundcloud/merge` `[AUTH]` `[RB]` | Merge SC playlist into local playlist |
| POST | `/api/soundcloud/download` `[AUTH]` | Start legal download: body `ScDownloadRequest`. Accepts URL or pre-resolved track data. Rejects if `downloadable=false`. Uses official SC API only. Returns `{task_id}`. |
| POST | `/api/soundcloud/download-playlist` `[AUTH]` | Bulk-download every track in an SC playlist: one `download_track` task per track. `already_downloaded` = tasks the dedup gate skipped (`duplicate: true`, Skipped/Linked); an import retry or a new download of a registry row counts as started. The UI asks "Erneut downloaden?" only when every queued track was such a skip. `force: true` deletes the registry rows first (`force_reset`). → `{queued, already_downloaded, skipped, force_reset, task_ids, message}` |
| GET | `/api/soundcloud/tasks` | List all active download tasks. Every task carries `url` (SoundCloud permalink, `''` when unknown): row label + right-click menu of the SoundCloud view, the Import Manager's 'Auf SoundCloud öffnen' |
| GET | `/api/soundcloud/task/{task_id}` | Poll status of a download task. SC tasks carry `format_source` / `format_target` / `format_result` (download-format badge); end states incl. `Import Failed` (file on disk, library import failed — the next download request of the track imports it, task `import_retry: true`) |
| POST | `/api/soundcloud/downloads/{sc_track_id}/names` `[AUTH]` | Rename a track this app downloaded — the Download Manager's "Übernehmen" (a recognizer `suggestion`) / "Rückgängig" (same call with `recognition.artist` / `title` — the names the downloader tagged, so a HIGH correction beside the suggestion survives the undo; never the `raw_*` SoundCloud names). Body `DownloadNamesReq {artist, title}`: both required, stripped, 1..512 chars, control chars / line breaks → 422. Keyed by the numeric SC id (else 400); the registry maps it to the imported track. 404 not a download this app made / the track left the library · 409 import pending or failed (no usable `local_track_id`, incl. the historical tuple-string ids) · 409 library not loaded · 409 Rekordbox running (live mode) · 409 the library id now names **another file** than the registry downloaded (Threat T16) · 500 library write failed. Diff + write under ONE `db_lock()` hold, only differing fields reach the library (`update_tracks_metadata`); then the file gets the FULL Artist + Title on every call, `no_change` included, on `POST /api/track/{tid}`'s rules (`write_tags_to_files`, cover kept; `file_tags` = `written` / `skipped` / `failed` / `error` — a tag failure never fails the request, it makes `status: "partial"` (200), and calling again repairs the file), a changed Artist rebuilds the artist list (`db.refresh_metadata()` — the hub and the next download's recognizer read that cache; a refresh error is logged, never fatal), `download_registry.set_names` and `sc_downloader.note_names` (every task of the track, `recognition.applied`). `no_change` leaves the library alone but still updates registry + tasks, so the card stops offering the names. → `{status: "ok"\|"no_change"\|"partial", sc_track_id, local_track_id, artist, title, fields, file_tags}`. Tests: `tests/test_download_names_route.py` |
| GET | `/api/soundcloud/history` | Paginated analysis history log. Params: `limit`, `offset`, `status`, `device_id`, `search`, `this_device_only` |
| GET | `/api/soundcloud/history/stats` | Aggregate stats: total/analyzed/failed counts, device count, date range |
| GET | `/api/soundcloud/check/{sc_track_id}` | O(1) dedup check — returns `{already_downloaded: bool}` |
| DELETE | `/api/soundcloud/history/{sc_track_id}` `[AUTH]` | Remove registry entry (to allow re-download). Does NOT delete the file. |
| POST | `/api/artist/soundcloud` `[AUTH]` | **Legacy** name-keyed bind, kept working: resolves `artist_name` to a stable `collection_id` and delegates to `POST /api/artists/{collection_id}/link`. Used to return a fake `{"status":"saved"}` with its storage call commented out. New callers use the `/api/artists/…/link` pair |

### USB Sync Endpoints
| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/usb/devices` | Scan drives for Rekordbox USB libraries |
| GET | `/api/usb/profiles` | List all sync profiles |
| POST | `/api/usb/profiles` `[AUTH]` | Save/update a sync profile |
| DELETE | `/api/usb/profiles/{device_id}` `[AUTH]` | Delete a sync profile |
| POST | `/api/usb/profiles/prune` `[AUTH]` | Drop sync profiles for devices no longer present |
| GET | `/api/usb/{device_id}/contents` | List tracks/playlists on USB device. Empty when it is not connected; 409 when two connected sticks have this id |
| GET | `/api/usb/diff/{device_id}` | Calculate diff: what would change in a sync |
| POST | `/api/usb/sync` `[AUTH]` | Run USB sync for specific playlists (long-running, no timeout — can take minutes for large libraries). `sync_type=metadata` (`app/usb_metadata_sync.py`): no audio copied, tracks of the profile's `sync_playlists` whose file is on the stick (`not_on_stick` counted). Optional `metadata_mode` `smart`\|`manual` (default manual), `metadata_main` `pc`\|`usb` (default pc), `metadata_categories` (`ratings`, `color`, `tags`, `hot_cues`, `memory_cues`, `beat_grids`; `play_counts` accepted + ignored; default all), `dry_run`. Defaults = PC -> stick, every category. Plan per track + category vs baseline `PIONEER/.lms-metadata-sync.json`; nothing differs -> nothing written. USB is Main / smart may write `Rating` / `ColorID` / `Comment` into `master.db` (live only, `.mdsyncbak-` snapshot, `db_lock`). `result.plan` = counts `to_stick` / `to_pc` / `kept_on_stick`, `conflicts` + `conflict_details`; `result.written`. 400 unknown option, 409 Rekordbox running and the plan writes `master.db` (nothing written) |
| POST | `/api/usb/sync/all` `[AUTH]` | Sync every connected stick with a profile. Each one is looked up by its id right before its turn; absent or two with one id → `error` event `"<label>: <text>"`, the others go on |
| POST | `/api/usb/eject` `[AUTH]` | Eject a USB device. With `device_id`: only that stick, 409 when it is absent, there twice, or not on the confirmed `drive` |
| POST | `/api/usb/reset` `[AUTH]` | Reset USB library to factory state |
| POST | `/api/usb/initialize` `[AUTH]` | Initialize a drive as a Rekordbox USB |
| POST | `/api/usb/rename` `[AUTH]` | Rename a USB device profile |
| GET | `/api/usb/settings` | Get USB sync global settings |
| POST | `/api/usb/settings` `[AUTH]` | Update USB sync global settings |
| POST | `/api/usb/history` `[AUTH]` | Sessions a player recorded on the stick, tracks in play order: `{sessions: [{name, date, sources, tracks: [{seq, path, title}]}], warnings}` (`app/usb_play_history.py`). Reads only; 404 without exportLibrary.db and export.pdb; optional `device_id`: 409 when `drive` is another stick |
| GET | `/api/usb/mysettings/schema` | Hardware-settings field schema (dropdowns/enums) |
| GET | `/api/usb/mysettings/{device_id}` | Read CDJ/DJM settings from a USB device |
| POST | `/api/usb/mysettings` `[AUTH]` | Write CDJ/DJM settings to a USB device: patches a valid file byte by byte; 422 for an unknown file/key/value (nothing written), 500 when a file fails |
| POST | `/api/usb/format/preview` `[AUTH]` | Dry-run preview of a USB format operation |
| POST | `/api/usb/format/confirm` `[AUTH]` | Execute a USB format operation |

### System Endpoints
| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/settings` | Load user settings (JSON) |
| POST | `/api/settings` `[AUTH]` | Save user settings. Strict types + size caps via `SetReq._enforce_caps` (8 KB/value, 64 dict-keys, 64-char key, 256 list-items, 1024-char path, 256 KB total). Cap violation → 422 + WARNING log `[settings] POST rejected: keys=N bytes=N offending=K reason=R` (value never logged). `sc_download_format`: `aiff` (default) | `alac` | `flac` | `wav` | `mp3` | `original` | `auto` (old name of `original`); anything else → 422. Artist-Hub key: `artist_background_sync` (bool, default `false`) — the single opt-in for the idle catalogue refresh, read back by `artist_store.sync.background_sync_enabled()`. |
| GET | `/api/system/health` | Unauth'd liveness probe: `{"status":"ok","library_loaded":bool}`. No auth by design — polled before a token exists (`.claude/launch.json` readiness, `/dev-full`, `e2e-tester`). Always 200 while the process serves; readiness rides in `library_loaded`. Not rate-limited (loopback is whitelisted in `make_key`, and a bucket would 429 the boot poll). `response_model` pins the field set so nothing can leak. |
| POST | `/api/system/heartbeat` | Keep-alive ping; the UI no longer calls it. **Intentional Phase-1 exception** — the only unauth'd mutation endpoint. No body, no token leak (the old `SHUTDOWN_TOKEN` scheme was deleted in commit `7dfdef5`). |
| POST | `/api/system/shutdown` `[AUTH]` `[RL]` | Graceful server shutdown. Rate-limited: 5 req/min steady, burst 10, `key_mode="both"` (per-IP + per-bearer). |
| POST | `/api/system/restart` `[AUTH]` `[RL]` | Restart the backend process. Rate-limited: 5 req/min steady, burst 10, `key_mode="both"`. |
| POST | `/api/system/select_db` `[AUTH]` | Open file dialog to select Rekordbox DB |

---

## Core Config (`app/config.py`)

| Variable | Value | Description |
|----------|-------|-------------|
| `REKORDBOX_ROOT` | `%APPDATA%/Pioneer/rekordbox` | Pioneer Rekordbox database directory |
| `DB_FILENAME` | `master.db` | Rekordbox SQLite database filename |
| `FFMPEG_BIN` | `ffmpeg` | FFmpeg binary (must be in PATH) |
| `EXPORT_DIR` | `./exports` | Audio export output |
| `LOG_DIR` | `./logs` | Application log files |
| `TEMP_DIR` | `./temp_uploads` | Temporary file processing |
| `MUSIC_DIR` | `./music` | Default music library root |
| `DB_KEY` | env: `REKORDBOX_DB_KEY` | Rekordbox SQLite encryption key |

App data folder (`app/data_dir.py`, the only module that asks `platformdirs`): `app_data_dir(prefer_appdata=False)` and `app_cache_dir()`. `LMS_DATA_DIR` moves both; a value that is no usable absolute folder raises `DataDirError` at start. Which files: `docs/e2e-testing.md`, "Backend on a copy of the library".

`validate_audio_path(path_str)` in `main.py` — validates any file path against `ALLOWED_AUDIO_ROOTS` before I/O. Raises `ValueError` on sandbox violation.

---

## Business Logic Modules (`app/services.py`)

All classes are instantiated on import; most methods are instance methods unless noted.

| Class | Key Methods | Purpose |
|-------|------------|---------|
| `SystemGuard` | `is_rekordbox_running() → bool` | Check if Rekordbox process is running before writes |
| `AudioEngine` | `convert(src, dst, format)`, `render(params)`, `slice(path, positions)` | FFmpeg wrapper — format conversion, render exports, slice at beat positions |
| `FileManager` | `copy(src, dst)`, `delete(path)`, `compress(path)` | File I/O operations (copy/delete/compress) |
| `LibraryTools` | `extract_metadata(path)`, `batch_update(ids, fields)` | Track metadata extraction, batch metadata operations |
| `SettingsManager` | `load() → dict`, `save(settings)` | User preferences persistence (JSON file) |
| `MetadataManager` | `read(path)`, `write(path, fields)` | Read/write embedded audio metadata tags |
| `BeatAnalyzer` | `analyze(path) → {bpm, key, confidence}` | BPM/key analysis wrapper (delegates to `AnalysisEngine`) |
| `ImportManager` | `import_file(path)`, `import_url(url)` | Import tracks from filesystem or URL into library |
| `ProjectManager` | `save(name, state)`, `load(name) → state`, `list() → [names]`, `delete(name)` | `.rbep` non-destructive edit project CRUD |

---

## Database Modules

### `app/database.py` — `RekordboxXMLDB`
XML-based library (default mode). In-memory dict cache for fast lookups. Also contains `RekordboxDB` for direct SQLite via rbox.

**Concurrency**: the module-level `_db_write_lock` (a `threading.RLock`) serialises every mutating method on `RekordboxDB` against concurrent FastAPI request threads. Each mutation is wrapped at module load via a `@_serialised` decorator pass over `RekordboxDB` (see the loop just above `db = RekordboxDB()`). Routes that need to chain several mutations atomically should use the `db_lock()` context manager (exposed from this module) instead of calling individual methods in sequence — RLock is reentrant so nested acquires from within an already-wrapped method are safe.

| Method | Returns | Description |
|--------|---------|-------------|
| `load_xml(path)` | None | Parse XML into memory cache |
| `get_tracks(filters?)` | `[Track]` | All tracks, optionally filtered |
| `get_playlists()` | `[Playlist]` | All playlists with track ID lists |
| `get_playlist_tracks(pid)` | `[Track]` | Tracks in a specific playlist; `[]` for an unknown id |
| `read_playlist_tracks(pid)` | `[Track]` | The same rows, but an unknown id raises `PlaylistNotFound` and an error goes through. Also on `LiveRekordboxDB` (its `get_playlist_tracks` turns every error into `[]`) and the `RekordboxDB` facade. For callers that must not take a failed read for an empty list |
| `get_track_details(tid)` | `Track` | Single track by ID |
| `get_all_labels()` / `get_all_albums()` | `[str]` | Label/album lists for filtering |
| `get_tracks_by_artist/label/album(id)` | `[Track]` | Filter tracks by grouping |
| `add_track(track_data)` | `str` (new ID) | Add track to XML library. Raises `LibraryNotOpen` while the library file exists but is not loaded (first load failed, not loaded yet, unloaded); so do new playlists and the MyTag writers. Unhandled in a route: 409 with the reason |
| `delete_track(tid)` | `bool` | Remove track from XML |
| `save_xml()` | `bool` | Write current state back to the XML file — every track's `Rating` (was dropped on every save) and the app's own `ColorID` included. Atomic: written to `<file>.tmp`, then `os.replace` onto the library file (3 tries, 50 ms apart, for a scanner holding it open); a read-only library file is refused, not swapped out, and so is a file that exists but was never loaded. False on any failure, with the old file intact (was: written in place, so a value ElementTree could not serialise left it truncated) |
| `save_track_cues(tid, cues)` | `bool` | Persist cue points |
| `save_track_beatgrid(tid, grid)` | `bool` | Persist beatgrid |
| `get_track_cues(tid)` | `[Cue]` | Read stored cues |
| `get_track_beatgrid(tid)` | `[Beat]` | Read stored beatgrid |
| `writable_track_fields()` | `frozenset[str]` | Field keys `update_tracks_metadata` accepts in the active mode: `app.track_fields.LIVE_WRITABLE_FIELDS` / `XML_WRITABLE_FIELDS` |
| `update_tracks_metadata(ids, fields)` | `bool` | Batch metadata update. Raises `TrackFieldError` (a `ValueError`) before touching any track for a key outside `writable_track_fields()` or a bad value (`app.track_fields.normalise_track_updates`). XML mode: False with nothing changed when any id is unknown; otherwise applies, then returns `save_xml()`'s result — on False the touched keys are restored in memory, so memory matches the file (was: True even when the save failed) |
| `get_analysis_writer()` | `AnalysisDBWriter \| None` | Facade: live backend's writer in live mode with a loaded library, else None. Not `_serialised` (writes nothing); the writer holds `db_lock` around its own `master.db` write |

### `app/live_database.py` — `LiveRekordboxDB`
Direct SQLite access (live mode). Thread-safe via locks. Auto-backup on write.

| Method | Description |
|--------|-------------|
| `get_tracks()` | Query `master.db` directly |
| `update_track_metadata(tid, updates)` | Write to SQLite (**requires Rekordbox to be closed**): `Title` / `Comment` / `Rating` / `ColorID` as direct fields via `update_content(item)`, `Artist` / `Genre` / `Album` via rbox's `update_content_artist\|genre\|album`; mirrors each into the in-memory cache. `Title` since 2026-09-26 (download names route). Any other key (`BPM`, `Key`, `Label`, a typo like `ArtistName`) raises `UnsupportedTrackFields`, a wrong type / range (`None`, `Rating` outside 0-5, `ColorID` outside 0-8, a float) `InvalidTrackFieldValue` — both `app.track_fields.TrackFieldError`, raised before the row is read (was: True with nothing written) |
| `get_analysis_writer()` | Lazy-create and return `AnalysisDBWriter` instance bound to this DB |
| `get_unanalyzed_track_ids()` | Return list of track IDs with BPM=0 (not yet analyzed) |
| `_load_cues()` | Hot + memory cues into `track["Cues"]`: `djmdCue` via `get_cues()` (rbox `DjmdCue.kind` / `.comment` — a wrong attribute name returns the getattr default silently, pinned by `tests/test_live_cue_loading.py`), falling back to the `djmdContentCue` JSON mirror when that batch read fails. Each cue: `ID, Kind, Num, Type, InMsec, OutMsec, Comment, Color, ColorTableIndex, ActiveLoop` |
| `_load_beatgrids_from_anlz()` | Batch-loads PQTZ beatgrids via `SafeAnlzParser.load_all_beatgrids` (subprocess-isolated, bisecting). Runs on a daemon thread spawned by `_start_beatgrid_background_load` after `loaded=True` so a slow / panicking rbox call cannot block library init |
| `_start_beatgrid_background_load()` | Spawns the `anlz-beatgrid-loader` daemon thread that runs `_load_beatgrids_from_anlz` out of band |

### `app/anlz_safe.py` — `SafeAnlzParser`
Process-isolated wrapper around `rbox.MasterDb` + `rbox.Anlz`. Defends
against known panics in `rbox` 0.1.5 (`masterdb/database.rs:1162`
`unwrap()` on `None`) that abort the whole Python process on malformed
ANLZ rows. The panic site is in `MasterDb` itself, so even a plain
`get_content_anlz_paths(tid)` call can crash the backend — the
subprocess therefore handles **the entire iteration**, not just
`rbox.Anlz()`.

| Layer | Purpose |
|-------|---------|
| `_validate_anlz_header(path)` | Fast pre-check: file size ≥ 28 bytes + `PMAI` magic. Rejects truncated / non-ANLZ files before rbox sees them. |
| `ProcessPoolExecutor(max_workers=1)` | All rbox calls run in a subprocess. A panic kills only the worker; parent respawns it (`BrokenExecutor` handler). |
| Batch + bisect | `load_all_beatgrids` chunks tracks (default 500/chunk). On worker crash the chunk is bisected to identify and blacklist the offending track id (~log₂N restarts). |
| `_bad_ids` cache | Track ids that panic / time out / fail header check are skipped for the rest of the session. |
| `PER_CHUNK_TIMEOUT_S = 60.0` | Hung worker is killed and respawned; that chunk is dropped (no bisect — bisecting a hang would just hang again). |
| `MAX_PANICS_PER_RUN = 32` | Hard ceiling on subprocess restarts to protect against pathological DBs where every other row panics. |

| Method | Returns | Description |
|--------|---------|-------------|
| `load_all_beatgrids(db_path, track_ids, chunk_size=500)` | `dict[str, list[dict]]` | Batch-load PQTZ for every requested track id. Worker opens its own MasterDb. Used by `LiveRekordboxDB._load_beatgrids_from_anlz`. |
| `parse_pqtz(track_id, dat_path)` | `list[dict] \| None` | Single-file PQTZ extract for ad-hoc lookups; `None` on any failure. |
| `stats` | `dict` | `{bad_ids, panics, worker_alive}` for diagnostics. |
| `shutdown()` | None | Tear down the worker (idempotent). |

**Load flow**: `LiveRekordboxDB.load()` finishes synchronous init
(metadata, tracks, playlists, cues), marks `loaded=True`, and **then**
spawns a daemon thread (`_start_beatgrid_background_load`) that calls
`_load_beatgrids_from_anlz` → `SafeAnlzParser.load_all_beatgrids`. The
UI sees tracks immediately; beatgrids fill in within seconds without
ever blocking the load path.

---

## Analysis Engine (`app/analysis_engine.py`) — `AnalysisEngine`

Async DSP pipeline using `ProcessPoolExecutor`. All class methods (no instance needed).

| Method | Returns | Description |
|--------|---------|-------------|
| `AnalysisEngine.submit(task_id, file_path)` | `{ task_id, status: "pending" }` | Queue a track for analysis in background pool |
| `AnalysisEngine.get_status(task_id)` | `{ status, bpm, key, confidence, beatgrid }` | Poll task result. status: `pending|done|error` |
| `AnalysisEngine.analyze_sync(file_path)` | `{ bpm, key, confidence, beatgrid, anlz }` | Synchronous analysis (blocks; use for scripting only) |
| `run_full_analysis(file_path)` | full result dict | Top-level free function — single call returns everything needed for ANLZ writing |

Algorithms: madmom RNN beat tracking (librosa fallback), essentia KeyExtractor (K-S/Temperley ensemble fallback), 3-band Butterworth crossover (200Hz/2500Hz) for waveform generation.

Waveform outputs: PWAV (400 mono preview), PWV2 (100 tiny), PWV3 (detail@150fps), PWV4 (1200×6 color preview), PWV5 (color detail u16), PWV6 (1200×[lo,mi,hi] 3-band preview), PWV7 (N×[lo,mi,hi] 3-band detail@150fps).

---

## ANLZ Writer (`app/anlz_writer.py`)

Writes Rekordbox-compatible binary ANLZ files (.DAT, .EXT, .2EX). All output is validated by rbox.

| Function | Description |
|----------|-------------|
| `write_anlz_files(anlz_dir, track_path, analysis_result)` | Main entry point — writes all 3 files from `run_full_analysis()` output, all swapped in together (temp file + `os.replace`) or none. Existing files go to `.bak-YYYYmmdd-HHMMSS[-NNNNNN]` first (oldest + newest 3 are kept); no backup = no write. Returns `{"dat": path, "ext": path, "2ex": path}`; raises `AnlzBackupError` / `OSError` with the old files intact |
| `build_dat(track_path, beats, pvbr, pwav, pwv2)` | Build .DAT bytes: PPTH + PVBR + PQTZ + PWAV + PWV2 + PCOB×2 |
| `build_ext(track_path, beats, pwv3, pwv5, pwv4)` | Build .EXT bytes: PPTH + PWV3 + PCOB×2 + PCO2×2 + PWV5 + PWV4 |
| `build_2ex(track_path, pwv7, pwv6)` | Build .2EX bytes: PPTH + PWV7 + PWV6 + PWVC |

**Tag formats** (all big-endian, rbox-validated):
- PQTZ entries: `[beat_number(u16), tempo×100(u16), time_ms(u32)]`
- PCOB: 24-byte header with `0xFFFFFFFF` sentinel
- PCO2: `list_type` is u32 (not u16)
- PWV5: header field +20 must be `0x00960305`
- PWV6: hdr_len=20, `entry_size(u32)=3` before `entry_count`
- PWV7: hdr_len=24, `entry_size(u32)=3`, data is `[lo, mid, hi]` per entry

---

## ANLZ Memory-Cue Patcher (`app/anlz_cue_patch.py`)

Non-destructive in-place patch of an **existing** ANLZ. Walks the flat PMAI tag chain and replaces ONLY the memory-cue (`cue_type == 0`) PCOB/PCO2 tags; every other tag (PQTZ beat grid, PWAV/PWV* waveforms, hot-cue PCOB, PSSI) is carried through byte-for-byte, then the PMAI file length is recomputed. Reuses `anlz_writer`'s `_build_pcob`/`_build_pco2`/`_build_file_header`/backup helpers so output is byte-identical to the analysis pipeline. Idempotent across re-runs.

| Function | Signature | Notes |
|----------|-----------|-------|
| `patch_memory_cues` | `(anlz_dir, memory_cues, *, backup=True) -> dict` | Replace memory cues in the dir's `.DAT` (+ `.EXT` if present). Returns `{dat, ext, backups, base}`. Raises `FileNotFoundError` if no `.DAT` (track not analysed), `AnlzBackupError` / `OSError` with both files unchanged when the backup or the write fails |
| `read_beats_from_anlz` | `(anlz_dir) -> list[float]` | Read beat timestamps (s) from the `.DAT` PQTZ tag — rbox MasterDb has no beat-grid getter. `[]` if no `.DAT`/PQTZ |
| `_walk_tags` | `(data) -> (tags, end)` | Walk the tag chain past the PMAI header; stops (not raises) on a malformed length so the remainder is carried verbatim |
| `_patched_bytes` | `(path, memory_cues, include_pco2) -> bytes \| None` | New content of one `.DAT`/`.EXT`; `include_pco2=True` for `.EXT` only. Appends a memory PCOB/PCO2 if the file lacks one; `None` = not a PMAI file |

---

## ANLZ USB Export (`app/anlz_usb_export.py`)

Readies one track's ANLZ trio for the stick the way Rekordbox's own export does: PPTH := stick audio path (`/Contents/...`), plain PSSI XOR-masked (rekordcrate/rbox key), every other tag + the PMAI header (except `len_file`) byte-for-byte. Cue lists ride through unchanged. Used by `OneLibraryUsbWriter._generate_or_copy_anlz_for` (source order: `.lms_anlz` sidecar, then a fresh analysis).

| Function | Signature | Notes |
|----------|-----------|-------|
| `export_trio` | `(src_dat, dst_dir, usb_audio_path) -> list[str]` | Reads exactly `<stem>.DAT/.EXT/.2EX` (never `.bak-*`), all-or-nothing validation. Stages `.part` files, then `os.replace`, then deletes other `ANLZ*` in `dst_dir` (case-insensitive keep list). `[]` = source missing/invalid (try next source); raises `UsbWriteError` when the stick cannot be written |
| `is_complete_anlz` | `(data) -> bool` | `PMAI` magic, header len 28, `len_file == size`, tag chain ends exactly at EOF |
| `to_usb_bytes` | `(data, usb_audio_path) -> bytes` | The transform; empty `usb_audio_path` keeps the source PPTH |
| `mask_pssi` | `(tag) -> bytes` | No-op unless mood is a plain 1..3, so an exported tag is never masked twice |
| `UsbWriteError` | `Exception` (not `OSError`) | Stick-side failure; a broad `except OSError` must not mistake it for a bad source |

---

## Analysis-to-DB Orchestrator (`app/analysis_db_writer.py`) — `AnalysisDBWriter`

Ties analysis → ANLZ files → master.db in a single pipeline. **Requires live DB mode and Rekordbox closed.** Writes ANLZ only into the dir of the AnalysisDataPath master.db already records (`anlz_safe.resolve_anlz_dir`, never rbox's aborting `get_content_anlz_paths`); a track with none is refused (`no_anlz_path`) before any DSP — it never invents a share path or writes `analysis_data_path`. No `.DAT` written → no master.db write (`anlz_write_failed`), so `analysed` is never set without a grid on disk. DSP (`run_full_analysis`) runs in `AnalysisEngine`'s process pool (900 s per-track ceiling), never in the sidecar; a `BrokenProcessPool` drops the pool so the next track gets a fresh one.

| Method | Description |
|--------|-------------|
| `analyze_and_save(track_id, force=False)` | Full pipeline for single track: analyze → write ANLZ → update BPM/key/analysed in master.db. `status: error` results carry `reason`: `track_not_found` / `no_anlz_path` / `audio_missing` / `analysis_failed` / `anlz_write_failed` |
| `analyze_batch(track_ids, force=False)` | Generator — yields `{track_id, status, progress, bpm, key, error}` dicts as each track completes |
| `get_unanalyzed_tracks()` | Returns list of track dicts with `bpm=0` or missing ANLZ files |

---

## SoundCloud (`app/soundcloud_api.py`)

| Class / Exception | Purpose |
|------------------|---------|
| `SoundCloudPlaylistAPI` | SC unofficial v2 API client: `fetch_playlists(token)`, `fetch_likes(token)`, `get_me(token)`. Handles dynamic `client_id` scraping, Cloudflare fallback, exponential backoff on 429, full pagination |
| `SoundCloudSyncEngine` | `match_to_library(sc_tracks, local_tracks) → [MatchResult]` — fuzzy title/artist matching (jaro-winkler), duration tiebreaker, confidence scoring |
| `AuthExpiredError` | Raised when the SC token is expired → the backend refreshes silently (`soundcloud_auth`); only a rejected refresh token reaches the frontend as a re-auth prompt |
| `RateLimitError` | Raised on 429 → includes `retry_after` seconds |

Artist-profile calls (module-level, 2026-09-26) — each spends one `CallBudget` call, returns untrusted remote text (`app/artist_store/links.py:classify_url` validates every URL) and links nothing: `get_user(urn, token, *, budget)` → `SC_PROFILE_FIELDS` dict (adds `permalink`, `full_name`, `city`, `country`, `description` = bio, `website`, `website_title`), `None` on 404 **or** a spent budget (`budget.exhausted` tells them apart); `get_user_web_profiles(urn, token, *, budget)` → `SCResultList` of `{service, title, url, username}` (404 = empty, `stop_reason="not_found"`); `search_users(query, token, *, limit≤SC_USER_SEARCH_LIMIT (20), budget)` → one page of profiles, blank query = no call.

---

## SoundCloud token store (`app/soundcloud_auth.py`)

Owns the SC OAuth lifecycle: one atomic keyring blob (`sc_oauth`) plus the legacy bare-token mirror (`sc_token`), and a single-flight refresh. SoundCloud rotates the refresh token on every use, so every renewal serialises through a module-private lock. No token, refresh token or client secret is ever logged — at any level, redacted or not.

| Symbol | Returns | Description |
|--------|---------|-------------|
| `store_tokens(access, refresh=None, expires_in=None, *, scope=None)` | `StoreResult(tokens, persistent)` | Blob first, legacy mirror second. `persistent=False` → the keyring refused the blob; the session survives in the legacy key but cannot renew itself. |
| `clear_tokens()` | None | Logout: drops blob + legacy key. |
| `load_tokens()` | `ScTokens \| None` | The blob, validated on read. Corrupt / partial → `None` (reads as signed out). |
| `token_status()` | `dict` | `{authenticated, refreshable, source, expires_at, remaining_ttl_s}` — no token material. Backs `GET /api/soundcloud/auth-status`. |
| `get_access_token(*, min_ttl_s=120)` | `str \| None` | A token good for ≥ `min_ttl_s`, refreshing behind the call. Raises `AuthExpiredError` (refresh rejected, keys cleared) or `TransientRefreshError` (expired + endpoint unreachable). |
| `refresh(*, min_ttl_s=120, stale_token=None, force=False)` | `str` | Single-flight refresh grant against `secure.soundcloud.com/oauth/token`. `stale_token` = the token a server just rejected; if the store already holds a different one, another caller won the race and its token is returned without a POST. |
| `with_fresh_token(fn, *, min_ttl_s=120)` | `T` | `fn(token)`; on `AuthExpiredError` refresh once and retry once. The reactive backstop for long downloads. |
| `TransientRefreshError` | exception | Refresh could not run now (network / 5xx / 429 / malformed / missing client credentials). Stored tokens untouched → 503, never 401. |

Every `keyring.get_password(KEYRING_SERVICE, KEYRING_SC_TOKEN)` reader in `app/main.py` now goes through `_sc_access_token()` (routes: 401/503) or `_artist_sc_token()` (artist hub: typed states).

---

## Download Registry (`app/download_registry.py`)

SQLite-based deduplication + analysis history log. DB at `{MUSIC_DIR}/download_registry.db`.

| Function | Returns | Description |
|----------|---------|-------------|
| `init_registry()` | None | Create schema (call once on startup) |
| `is_already_downloaded(sc_track_id)` | bool | O(1) dedup check by SC track ID |
| `find_by_hash(sha256)` | `dict \| None` | Content-based dedup by SHA-256 |
| `get_record(sc_track_id)` | `dict \| None` | Full registry row for one SC track (the names route reads `local_track_id` + `file_path` from it) |
| `local_track_ids(sc_track_ids)` | `dict[str, str]` | Bulk `sc_track_id` → library id for the artist catalogue's "downloaded" match. One connection, `IN (...)` chunks of 500 (under SQLite's 999-parameter ceiling), values always bound. **Never creates the registry file** (nothing downloaded = nothing linked); rows not imported yet + the historical mangled tuple-string ids left out; `{}` on `sqlite3.Error` |
| `register_download(**kwargs)` | bool | UPSERT download record (idempotent) |
| `update_analysis(**kwargs)` | bool | Store BPM/key results, mark 'analyzed' |
| `set_names(sc_track_id, *, title, artist)` | bool | Registry row follows the recognized names after a download (`_do_download` step 5 — the `register_download` upsert never updates names) and an applied / undone recognizer suggestion (history search + duplicate notice read these). True when the row existed; False + logged on `sqlite3.Error` |
| `mark_failed(sc_track_id, error)` | None | Mark as permanently failed |
| `delete_entry(sc_track_id)` | bool | Remove entry (allows re-download) |
| `get_history(**filters)` | `[dict]` | Paginated history, newest-first |
| `get_stats()` | dict | Aggregate counts + date range |
| `get_current_device_id()` | str | Stable UUID for this machine |
| `compute_sha256(path)` | `str \| None` | Stream-hash a file for content dedup |

Device ID: stored as `{MUSIC_DIR}/.rb_device_id`. Not hardware-tied.

---

## SoundCloud Downloader (`app/soundcloud_downloader.py`)

Dedup-aware downloader with two-stage acquisition — same legal surface as the
SC web player itself.

**Acquisition order:**
1. **Official `/tracks/{id}/download`** (preferred) — used when `downloadable=True`,
   returns the creator's original upload.
2. **Fallback: v2 `media.transcodings[]`** — signed CDN stream same as web-player:
   - `progressive` → direct HTTP stream (MP3)
   - `hls` → ffmpeg `-c copy` mux to `.m4a` (no re-encode)

**Legal boundaries** (enforced in `_resolve_stream_via_transcodings`):
- Skip `snipped: true` transcodings (= 30s paywall previews)
- Skip on 401/403 from transcoding-signing (no access)
- Skip when `transcodings[]` empty (private/removed)
- Only use `hq` (Go+) when SC itself returns it — never probe for paid quality
- HLS mux uses `-c copy` (repack only, no re-encode, no DRM touched)

**Download flow:**
1. Dedup gate (`_dedup_record`): a registry row (not `failed`) → no download, task `Skipped`/`Linked` with `duplicate: true` (links into `SC_<title>`). Exception, a download that never reached the library (`import_failed`, or `analyzed` without library id): file still there → `_retry_import` (analyse + import, task `import_retry: true`), file gone → downloaded anew
2. Register as 'downloading' in registry (blocks parallel duplicates)
3. Resolve source URL (official → transcodings fallback)
4. Download by protocol (progressive=`_stream_file_to_temp`, hls=`_download_hls_to_temp`)
5. Move to `SoundCloud/{Artist}/{Title}.ext`
   - then optional AIFF conversion, then **tag** (`_tag_download`, code step 3b): v2 metadata → `_recognize_download` → `artist_store/recognizer.recognize` decides Artist/Title → `_apply_sc_metadata(..., artist=, title=)` writes tags + cover. The task gets `artist` / `title` / `recognition`; the step-7 registry row stores the recognized names (`download_registry.set_names` after the upsert, which never updates names on the 'downloading' row). Folder + filename keep SC's raw names (built before recognition). A recognizer failure never costs the download (Threat T19) — the tags then say what SoundCloud says.
6. SHA-256 hash → content dedup check
7. Register as 'downloaded'
8. Background thread: analyze (BPM/key) → import → auto-sort into SC playlist

| Method / Function | Description |
|-------------------|-------------|
| `download_track(**kwargs)` | Start download; returns task_id immediately |
| `get_task_status(task_id)` | Returns task dict or None |
| `note_names(sc_track_id, *, artist, title)` | After the user applied / undid a recognizer suggestion: sets `artist` / `title` on every task of that SC track and **replaces** `recognition` with `applied: {artist, title}` added — never mutates it, because `GET /api/soundcloud/tasks` serialises task dicts outside the lock. Returns tasks touched |
| `_tag_download(task_id, final_path, sc_track_id, auth_token, sc_playlist_title)` | Step 3b: fetch v2 metadata, recognize, write the task's `recognition`, tag the file. Returns the `Recognition` or `None` (no metadata / recognizer failed) |
| `_recognize_download(sc_meta)` | `recognizer.recognize(sc_meta, db if loaded else None)`; never raises — any exception is a warning + `None` (Threat T19) |
| `_apply_sc_metadata(file_path, sc_meta, sc_playlist_title, *, artist=None, title=None)` | Tags + cover via `audio_tags.write_tags`; `artist` / `title` = the recognizer's names when it ran, else SC's own fields as before |
| `cleanup_processes()` | atexit hook (no-op; no subprocesses held) |
| `_resolve_official_download_url(id, token)` | v1 `/tracks/{id}/download` resolver |
| `_resolve_stream_via_transcodings(id, token)` | v2 transcodings[] resolver with legal gates |
| `_stream_file_to_temp(url, token)` | Progressive HTTP download to temp |
| `_download_hls_to_temp(m3u8, token, mime)` | HLS segment download + ffmpeg `-c copy` mux |

---

## USB Manager (`app/usb_manager.py`)

| Class | Key Methods | Purpose |
|-------|------------|---------|
| `UsbDetector` | `scan() → [Device]`, `is_rekordbox_usb(drive)`, `initialize_usb(drive)` | Detect and validate Rekordbox USB drives, initialize new drives |
| `UsbProfileManager` | `get_profiles()`, `get_profile(id)`, `save_profile(p)`, `delete_profile(id)`, `get_settings()`, `save_settings(s)`, `get_usb_contents(id)` | Persistent sync profile CRUD (which playlists → which drive) |
| `UsbSyncEngine` | `calculate_diff()`, `sync_collection(profile)`, `sync_playlists(profile, ids)`, `sync_metadata(profile)`, `_sync_library_legacy(profile, ids)` | Incremental sync with lock-file concurrency, diff calculation, XML export w/ control-char sanitization |

**`UsbSyncEngine` notes**:
- Drive letter normalization: bare `"E:"` → `"E:\\"` to ensure absolute paths in file URLs
- XML safety: `_xml_safe()` strips ASCII control chars (0x00-0x1F except tab/LF/CR) from Rekordbox metadata before writing — prevents ElementTree from writing unparseable XML
- Filename safety: `_clean_filename()` strips trailing dots/spaces and rejects Windows reserved names (CON/PRN/AUX/NUL/COM1-9/LPT1-9). Without this, Windows silently drops trailing dots at mkdir time and later writes to the requested path fail with ENOENT.
- Copy-error classification: only real disconnects — `winerror` in `(21, 31, 1167, 3)` OR `self.usb_root.exists()` returning False — abort the batch. Plain ENOENT on a single bad path is logged and skipped so one bad track doesn't kill a 3000-track sync.
- Uses file lock (`.rbep_sync_lock`) to prevent concurrent syncs
- Stick guard: callers set `expected_stick` (the profile); `check_stick()` reads the volume serial before each writing stage, before each track of the OneLibrary writer (`writer.check_stick`, set by the engine; also when the open database fails for every track) and every 5 copies of the XML writer, and ends the sync with an `error` event when another stick, or none, is on the drive. Not for folder sticks or engines without `expected_stick`
- All sync methods are generators: yield `{ stage, message, progress }` events; `stage="complete"` or `stage="error"` on finish

---

## Other Modules

| Module | Class / Function | Purpose |
|--------|-----------------|---------|
| `app/rbep_parser.py` | `RbepSerializer` | Parse + serialize `.rbep` XML: volume envelopes, hot cues, memory cues, beatgrids, tempo maps. Entry points: `parse_project(path)`, `serialize(state, path)` |
| `app/rekordbox_export.py` | `export_track_to_xml(analysis_result)` | Convert `AnalysisEngine` output → Rekordbox XML `TRACK` element with `TEMPO` nodes and `POSITION_MARK` cues |
| `app/rekordbox_bridge.py` | `export_selection(track_ids, dest_path)`, `import_xml(src_path)` | High-level bridge: export selected tracks → XML; import from XML |
| `app/xml_generator.py` | `RekordboxXML` | Generate valid `DJ_PLAYLISTS` XML: `add_track(track)`, `add_playlist(name, tracks)`, `write(path)` |
| `app/sidecar.py` | `SidecarStorage` | Persist artist metadata (SC links, custom fields) in `app_data.json`. Methods: `get(artist_id)`, `set(artist_id, data)` |
| `app/batch_worker.py` | `apply_batch_comment(master_db, source_id, action, find, replace) -> int`, `compute_new_comment(...)` | Batch comment edit over `LIB` or one playlist on an open rbox `MasterDb`; called in-process by `POST /api/tools/batch-comment` (no CLI any more) |
| `app/metadata_fixer/detector.py` | `scan(tracks, rule_ids)`, `compose(track, rule_ids)`, `rules()`, `ACTIVE_RULE_IDS` | Read-only artist/title malformation rules 1/2/4/5/6/7/8 (2 flags only; 6 NFC-only rewrites not preselected). `compose` stacks several fixes of one field in catalogue order |
| `app/metadata_fixer/applier.py` | `apply_fixes(db, fixes, …)`, `revert_run(db, run_id, …)`, `FixRequest`, `RunStats` | Journalled writes: pre-image (cached fields + raw `DjmdContent`) under `db_lock` before the write, post-image (`after_json`) after it, `expect_before` stale guard against `master.db` (not the cache), tag mirror + SHA-1; revert = raw column restore, conflict guard against the post-image, file back byte-exact from `tag_backups` when a copy has the run's pre-image hash, else old tag values re-written |
| `app/metadata_fixer/service.py` | `scan_report`, `report_csv`, `plan_fixes`, `run_apply`, `run_revert`, `list_runs`, `JOBS` | Route-facing half of the fixer: report + CSV, reviewed selection → `FixRequest`s, fixer-run listing (note kind), single-flight thread job runner |
| `app/metadata_fixer/schema.py` | `init_db`, `db_exists`, `create_run`, `record_mutation`, `get_mutations` | `metadata_fixer_log.db` undo log (shared with the artist merge), `%LOCALAPPDATA%/MusicLibraryManager` |

---

## Response Envelope (all endpoints)

```python
# Success
{"status": "ok", "data": ...}

# Error
{"status": "error", "message": "Human-readable description", "code": "ERROR_CODE"}
```

**Error codes**:
| Code | Meaning |
|------|---------|
| `REKORDBOX_RUNNING` | Can't write — Rekordbox is open |
| `PATH_SANDBOX_VIOLATION` | Path outside `ALLOWED_AUDIO_ROOTS` |
| `AUTH_EXPIRED` | SoundCloud auth token expired |
| `RATE_LIMITED` | SC API rate limit (429) |
| `FILE_NOT_FOUND` | Audio file missing from disk |
| `ANALYSIS_PENDING` | Task still running |
| `ANALYSIS_FAILED` | Analysis task failed |
| `USB_LOCKED` | Another sync is in progress |


---

## USB Play-Count Sync (`app/playcount_sync.py`)

New module for three-way play-count diffing between PC and USB.

| Function | Signature | Notes |
|----------|-----------|-------|
| `load_usb_sync_meta` | `(usb_root: str) -> dict` | Reads `PIONEER/RB_EDITOR_SYNC.json` |
| `save_usb_sync_meta` | `(usb_root: str, meta: dict) -> None` | Atomic write via .tmp |
| `diff_playcounts` | `(pc_tracks, usb_tracks, last_sync_ts) -> dict` | Returns `{auto, conflicts}` |
| `resolve_playcounts` | `(resolutions, pc_db_path: str \| None, usb_xml_path) -> dict` | Commits to DB (skipped when `pc_db_path` is None) + XML |
| `read_usb_xml_playcounts` | `(usb_xml_path: str) -> list[dict]` | Parses Rekordbox XML |

**API endpoints added to `app/main.py`**:
| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/usb/playcount/diff` | Plays since the last sync from the stick's history (`source: "history"`: `auto` rows with `pc_count`, `new_plays`, `resolved_count`; `history` = sessions, `unmatched`; `can_apply`, `warnings`); without a session the three-way diff with the stick XML (`source: "xml"`), else `"none"`. Optional `device_id`: 409 when `usb_root` is another stick; 400 when `usb_xml_path` is not under `usb_root` |
| POST | `/api/usb/playcount/resolve` `[AUTH]` `[RB]` | `history: true` → reads the stick's history again and adds the new plays to master.db (`new_plays` in the result; 409 without a live library). Otherwise commit resolved play counts: live mode → the live library's master.db (`_live_master_db_path`) under `db_lock()`, then the USB XML. XML library → USB XML only, `pc_db_skipped: true`. Writes `dj_play_count` via `update_content` (no last-played column in master.db) and updates the library cache. Returns `{committed (master.db tracks), usb_updated (USB XML tracks), pc_db_skipped, pc_counts, errors}` Same `device_id` and `usb_xml_path` checks as the diff, before anything is read or written |

---

## Phrase & Auto-Cue Generator (`app/phrase_generator.py`)

Writes phrase markers as Rekordbox **MEMORY cues** (not hot cues) — unlimited, separate from the 8 hot-cue slots. Commit is **non-destructive**: only the memory-cue tags in the track's existing ANLZ are replaced via `app/anlz_cue_patch.py` (beat grid + waveform + hot cues preserved).

| Function | Signature | Notes |
|----------|-----------|-------|
| `extract_beats_from_db` | `(track_id: int, db_path: str) -> list[float]` | Beats (s) from the track's ANLZ PQTZ via `resolve_anlz_dir` + `read_beats_from_anlz` (rbox has no `get_beat_grid`); `db_path` only locates the ANLZ dir; `[]` on any failure |
| `detect_first_downbeat` | `(audio_path: str, beats: list[float]) -> float` | librosa low-band energy; falls back to `beats[0]` |
| `generate_phrase_cues` | `(beats, phrase_length=16) -> list[dict]` | `phrase_start` / `bar_start` cue dicts |
| `phrase_cues_to_memory_dicts` | `(cues, include_bar_markers=False) -> list[dict]` | Map cues → `anlz_writer` memory-cue dicts; bar markers off by default |
| `resolve_anlz_dir` | `(track_id: int, db_path: str) -> str \| None` | Find track's existing ANLZ dir via rbox; `None` if not analysed |
| `commit_phrase_cues` | `(track_id, cues, db_path, *, include_bar_markers=False) -> dict` | Write phrase markers as MEMORY cues into existing ANLZ via `patch_memory_cues`. Returns `{written, anlz_dir/dat/ext, backups, base}`. Raises `PhraseNotAnalysedError` if no ANLZ |

Exception: `PhraseNotAnalysedError(RuntimeError)` — track has no ANLZ files to patch. (The old broken `commit_cues_to_db`, which called a non-existent rbox `set_hot_cues`, is removed.)

**API endpoints added to `app/main.py`** (PHRASE section):
| Method | Path | Description |
|--------|------|-------------|
| POST | `/api/phrase/generate` `[AUTH]` | Generate phrase cues from beat grid. Reads the live library's `master.db` (`_live_master_db_path()` = `db.live_db_path`); 409 outside live mode |
| POST | `/api/phrase/commit` `[AUTH]` | Write phrase markers as MEMORY cues into the track's existing ANLZ (non-destructive). ANLZ located via the live library's `master.db`; 409 outside live mode, 422 only for a track with no ANLZ. Was hard-wired to `%APPDATA%/Pioneer/rekordbox/master.db` (wrong for XML mode, rekordbox6 installs and the standalone db) |
| POST | `/api/phrase/batch/start` `[AUTH]` | Start a background phrase-cue batch over a scope. Body `{scope:{kind:"single"\|"playlist"\|"selection"\|"collection", track_id?, playlist_id?, track_ids?}, phrase_length?, align_downbeat?, include_bar_markers?}`. Returns `{job_id, total}`. 409 if a batch already runs or outside live mode, 400 on empty/invalid scope. Single-flight via `_phrase_batch_lock` (asyncio.Lock) |
| GET | `/api/phrase/batch/status?job_id=` | Poll job: `{status, total, done, percent, eta_seconds, succeeded, skipped, failed, current_track, errors[]}` |
| POST | `/api/phrase/batch/cancel` `[AUTH]` | Cooperative cancel of a running batch by `job_id` |

Batch internals (module-level in `main.py`): `_phrase_jobs` (in-memory job store), `_phrase_batch_lock` (single-flight asyncio.Lock, acquired in `start`, released in `_run_phrase_batch` finally), `resolve_track_scope(scope)` → de-duped `[{id,title,path}]`, `_run_phrase_batch` background worker (blocking generator calls run in the default executor).

---

## Acoustic Duplicate Finder (in `app/main.py`)

Background scan job (`app/duplicate_scan.py`): cached fingerprints (`app/audio_fingerprint.py`, ffmpeg decode on a thread pool), match classes, cancellable.

**API endpoints added to `app/main.py`**:
| Method | Path | Description |
|--------|------|-------------|
| POST | `/api/duplicates/scan` `[AUTH]` | Start a background scan (asyncio task → `duplicate_scan.run_scan`), returns `{job_id, total}` at once. One scan at a time: 409 while another runs, checked before the path check (no path is stat'ed) and again after it. Path check (resolve + is_file per path, `_valid_scan_paths`) runs in a worker thread: the UI sends every library path. The best copy of a group (`match_class: reference`) ranks a file made from a lossy one by that original, not as lossless (`_dup_lossy_origins`). 400 empty list / no existing file |
| POST | `/api/duplicates/cancel` `[AUTH]` | Cancel a running scan by `job_id`: running ffmpeg decodes are killed, fingerprints finished so far stay cached (the next scan resumes). → `{cancelled, status}`; 404 unknown job |
| GET | `/api/duplicates/latest` | Newest scan, running or finished, so the view re-attaches after a page change → `{job_id, last_done_job_id, ...job}` or `null`. `last_done_job_id`: the last scan with a result while the newest has none (running, cancelled, error), else `null`; pruning never drops that job |
| GET | `/api/duplicates/results` | Poll scan status/results |
| POST | `/api/duplicates/merge` `[AUTH]` `[RB]` | Merge by path `{keep_path, remove_paths, merge_play_counts}`. XML: duplicates leave the library (`app/duplicate_merge.py`). Live: nothing is deleted - playlist entries + plays go to the kept track, the duplicate gets `[Duplicate]` in front of its comment (`app/duplicate_live_merge.py`: undo record + `master.db.dupmergebak-*` first, writes taken back on failure) → adds `{run_id, marked, entries_dropped, plays_added, duplicates[].stays}`; 409 for an already merged track or while Rekordbox runs |
| POST | `/api/duplicates/merge/preview` `[AUTH]` | Live library: what that merge would move and what stays on the duplicates (My Tags, cues, rating, colour, history, smart playlists); writes nothing |
| GET | `/api/duplicates/merges` | `{mode, merges}`: library mode + live merges that can still be undone (from `metadata_fixer_log.db`, run kind `duplicate_merge`) |
| POST | `/api/duplicates/merge/undo` `[AUTH]` `[RB]` | Undo one live merge `{run_id, skip_changed}`. 409 `{message, conflicts, can_skip}` when rows changed since; `skip_changed` undoes the rest |

---

## MyTags Endpoints

Per-track tag taxonomy (orthogonal to genres). Stored in `master.db.djmdMyTag` + `djmdSongMyTag`.

| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/mytags` | List all tag definitions |
| POST | `/api/mytags` `[AUTH]` `[RB]` | Create new tag definition |
| DELETE | `/api/mytags/{tag_id}` `[AUTH]` `[RB]` | Delete tag definition + cascade unlink |
| GET | `/api/track/{tid}/mytags` | Tags applied to a single track |
| POST | `/api/track/{tid}/mytags` `[AUTH]` `[RB]` | Replace the tag set on a track |

---

## Insights Endpoints

| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/insights/low_quality` | Tracks below the bitrate threshold (setting `insights_bitrate_threshold`, 320). A file made from a lossy one counts with that original's bitrate: always for an MP3, for another codec only in tier C/D (AAC below 186 kbps); an AIFF from AAC 256 is not listed (`quality_audit.origins.limiting_kbps` over `scanner.library_origins`: the audio decides, so a renamed file keeps its original and a replaced one loses it). An `.m4a`/`.mp4`/`.aac` counts with file size * 8 / length (embedded cover included), listed only in tier C/D (below 186 kbps) and below the threshold; from 500 kbps it is ALAC and stays out; the returned `Bitrate` is that rate, not the cached one |
| GET | `/api/insights/no_artwork` | Tracks missing embedded artwork |
| GET | `/api/insights/lost` | Tracks whose file paths no longer exist on disk |

---

## Recommender (`app/recommender.py`, `app/recommender_routes.py`)

| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/recommend/local` | Library tracks that mix after `track_id`, best first. Session token needed. `limit` 1-50 (20), `bpm_tol` 0.01-0.15 (0.06), `key_strict`, `weights_preset` `key_first` / `bpm_first`, `log_events`. 404 unknown seed, 422 seed without BPM or key |

- Score = weighted sum of key (Camelot table), BPM (bell curve, 0 beyond 1.5 x `bpm_tol`), genre, shared MyTags and energy. Energy has no data source yet and counts 0. Half and double tempo do not match.
- A row needs two rules that contribute at least 0.05; each is one line in `reasons`. Ties: smaller BPM difference, then track id.
- `key_strict` is no filter: only the same key scores; other keys can still appear through BPM + genre or tags.
- Left out: the seed and its copies with the same title and artist. Other recordings with several copies are listed once, as the best placed copy. Streaming tracks follow `hide_streaming`.
- One line per answer goes to `recommendations.log.jsonl` in the user data folder; at 100 MB it is renamed to `.jsonl.1`.
- Speed: `python scripts/dev/recommender_bench.py [tracks] [seeds]`.

---

## Authentication (`app/auth.py`)

Phase-1 Bearer-token gate for every mutation route. Token rotates only on sidecar process restart.

| Symbol | Returns | Description |
|--------|---------|-------------|
| `SESSION_TOKEN` | `str` | Boot-time token (`secrets.token_urlsafe(32)`). Empty in worker subprocesses (rate-limit pool, anlz worker) — only the main process generates + emits the banner. |
| `require_session(authorization)` | `None` | FastAPI dependency. Parses `Authorization: Bearer <token>`, compares against `SESSION_TOKEN` via `safe_compare`. Raises `HTTPException(401, "Unauthorized")` on any failure (missing header, wrong scheme, length mismatch, value mismatch). **Never logs the token at any level.** |
| `_token_file_path()` | `Path` | `.session-token` in `app_data_dir()` (`app/data_dir.py`). Browser-dev path reads from this; Tauri reads from stdout instead. |
| `_write_token_file(token)` | `Path` | Persist token to user-data dir; best-effort `chmod 0o600` on POSIX. |
| `_emit_boot_banner(token)` | `None` | Write `LMS_TOKEN=<value>\n` to stdout once at import time. Tauri Rust supervisor's stdout reader matches the prefix, stores the value in a `Mutex<String>`, and drops the line from the forwarded log stream. |

Wire-protocol: every mutation route declares `dependencies=[Depends(require_session)]`. The frontend's axios interceptor (`frontend/src/api/api.js`) blocks on a bootstrap promise that fetches the token via Tauri IPC (`get_session_token`) or the Vite dev-middleware (`GET /dev-token`), then attaches `Authorization: Bearer <token>` to every request.

---

## Constant-Time Compare (`app/security_compare.py`)

Hardened wrapper around `secrets.compare_digest` for token / HMAC equality.

| Symbol | Returns | Description |
|--------|---------|-------------|
| `safe_compare(presented, expected)` | `bool` | Constant-time equality. Returns `False` (never raises) for non-`(str\|bytes)` inputs, non-ASCII `str`, mixed `str`/`bytes`, length mismatch — the five fragility cases from the codebase audit (see `docs/research/research/evaluated_security-secrets-compare-digest-codebase-audit.md`). Trust direction is part of the public contract: `presented` is untrusted (request-side), `expected` is canonical (server-side). |

---

## Rate Limiting (`app/rate_limit.py`)

Phase-1 deliverable from `docs/research/research/evaluated_security-rate-limit-design.md`. Module shipped and applied to the 3 HIGH-tier routes per the Recommendation block, plus `POST /api/soundcloud/refresh`.

| Symbol | Returns | Description |
|--------|---------|-------------|
| `TokenBucket(steady_per_min, burst)` | instance | Single-key bucket with monotonic-clock refill. `take()` → `(allowed, retry_after_s)`. |
| `BucketStore` | instance | Process-wide TTL'd dict keyed by `make_key()` output. Lazy purge (60s sweep interval, 600s idle TTL). RLock-guarded mutation. |
| `make_key(request, mode)` | `str` | Derive bucket-key from request. Loopback IPs (`127.0.0.1`, `::1`) short-circuit to `"__whitelist__"` sentinel — Phase-1 sidecar binds to loopback so every real request bypasses the limiter today. `mode` ∈ `{"ip", "bearer", "both"}`. |
| `rate_limit(steady, burst, key_mode)` | decorator | Wraps an async FastAPI handler with a per-key gate. On miss raises `HTTPException(429, {"error": "rate_limited", "retry_after_s": int})` plus a `Retry-After` header. |
| `_store` | `BucketStore` | Module-level singleton; exposed for tests to reset between cases. |

**Currently applied to** (all `steady=5.0, burst=10, key_mode="both"`):
- `POST /api/system/shutdown`
- `POST /api/system/restart`
- `POST /api/soundcloud/auth-token`
- `POST /api/soundcloud/refresh`

Decorator order: `@app.post(...)` outermost → `@rate_limit(...)` inner → `Depends(require_session)` via `dependencies=` kwarg on the `@app.post`, so `require_session` raises 401 before the bucket is decremented (verified by `tests/test_rate_limit.py::test_auth_before_ratelimit`). Remaining MEDIUM/LOW-tier wiring is Phase-2 work.

---

## Artist Web Links (`app/artist_store/links.py`)

Where an artist lives online (owner refinement 2026-09-26). Backs the `/api/artists/{collection_id}/links*` + `/soundcloud/candidates` routes. Source precedence `schema.LINK_SOURCE_RANK`: `manual` 4 > `soundcloud_profile` 3 > `musicbrainz` 2 > `soundcloud_bio` 1 (bio = LOW confidence, the rest HIGH). Credentials never live here — the caller passes a resolved SC token; MusicBrainz needs none. Tests: `tests/test_artist_links.py`, `tests/test_artist_links_routes.py`.

| Symbol | Returns | Description |
|--------|---------|-------------|
| `classify_url(raw, *, allow_website=False, title=None)` | `LinkCandidate \| None` | **The one gate** from untrusted text to a storable link: http(s) only, no credentials, no IP / single-label hosts, no local name (`_is_local_name`: `*.localhost`, `.local` `.lan` `.home.arpa` `.internal` `.localdomain`, `fritz.box`, wildcard-IP DNS like `127.0.0.1.nip.io` — mirrored in `openExternal.js`), default ports, ≤ `MAX_URL_LENGTH` (2048), no whitespace / control chars. Known service = exact host-suffix match against `SERVICES` (21 entries; `notinstagram.com` matches nothing) and must be a *profile* path; canonical URL rebuilt (tracking params + fragments dropped); `url_key = <service>:<identity>`. Anything else is a generic `website`, accepted only with `allow_website`. |
| `extract_bio_links(text)` | `list[LinkCandidate]` | Known-service URLs (with or without scheme) + `IG / TikTok / X: @name` handles in free bio text. Never a generic website — a bio homepage is as likely the label's. |
| `from_soundcloud_profile(profile, web_profiles)` / `from_musicbrainz(relations)` | `list[LinkCandidate]` | Source extractors. MB: ended relations dropped; a generic site only for `official homepage` (drops VIAF / WorldCat / LoC catalogue links). |
| `refresh(collection_id, *, names, sc_urn, sc_permalink, token, budget, use_musicbrainz, …)` | `dict` | One Find-links pass. SC: linked account only, `LINKS_CALL_BUDGET` (3). MB (`_refresh_musicbrainz`): anchored binding re-derived from the linked SC URL every time and dropped once it no longer maps to exactly one artist; a confirmed binding is never second-guessed; no binding → name-search candidates, binds nothing. Folds through `best_per_key` (strongest source per `url_key`) + `schema.merge_fetched_web_links` (only sources that answered may drop their stale rows), records `link_fetch`. Returns `list_links` + `sources` + `musicbrainz_candidates` + `changes` + `calls_used`. |
| `list_links(collection_id)` | `dict` | Stored links sorted by service order then source rank, `hidden_count`, `last_fetch`, `musicbrainz` binding. No network. |
| `add_manual_link` / `remove_link` / `restore_hidden` | `dict` / `str \| None` / `int` | Manual add (`ValueError` → 400); remove → `deleted` (manual) / `hidden` (fetched) / `None`; un-hide all. |
| `musicbrainz_candidates(names, mb)` | `list[dict]` | One `search_artists` on the canonical name; keeps hits with score ≥ `MB_CANDIDATE_MIN_SCORE` (90) whose name or alias `fold_key`s to one of ours; max `MB_CANDIDATE_LIMIT` (3). |
| `confirm_musicbrainz(cid, mbid)` / `drop_musicbrainz(cid)` | `dict` / `bool` | Bind the user's pick (`MB_CONFIRMED_CONFIDENCE` 0.9 vs anchored 1.0) / unbind and remove its links immediately. |
| `rank_soundcloud_accounts(users, names, limit=5)` | `list[dict]` | `exact` (display name / full name / permalink folds to a spelling) → `close` (same minus punctuation + spaces) → `weak`; followers desc within a tier. Ranking only. |

---

## Artist Local Attribution (`app/artist_store/attribution.py`)

Which library tracks belong to an artist, and as what (owner refinement 2026-09-26). Three layers, later wins: (1) **Artist field** — exactly the registry grouping (`db.get_tracks_by_artist` over every alias spelling), role refined inside it (`featured` / `remixed_by_other` / `remixer`); (2) **credits** — Remixer field (`remixer`, HIGH), `(X Remix)` / `X Remix` tail, `feat. X`, `X - Title` prefix (MEDIUM), via `identity`'s parser + `merge.fold_key`, never edit distance; (3) **manual** `track_assignments`. Pure apart from sidecar reads — no network, no `master.db` writes. Tests: `tests/test_artist_attribution.py`, `tests/test_artist_local_tracks_routes.py`.

| Symbol | Returns | Description |
|--------|---------|-------------|
| `local_tracks(db, collection_id, kind)` | `dict \| None` | Page payload: `tracks[]` (each + `artist_role`), `counts`, `excluded`, `assigned_missing`, `library_names`, `stored`, `library_loaded`. `None` = neither store nor library knows the id. |
| `membership(db, collection_ids, kind)` | `dict[str, list[str]]` | `collection_id` → ordered track ids, same three layers. `projection._artist_track_ids` delegates here, so a Rekordbox playlist never disagrees with the artist page. |
| `set_assignment(db, collection_id, track, *, action, role, name, kind)` | `dict` | Assign / exclude / clear one track → its new state. Raises `UnknownCollection` (`KeyError`), `TrackNotInLibrary` (`LookupError`), `LibraryNotLoaded` (`RuntimeError`), `ValueError` — own types so a stray `KeyError` can never pass for "not found". A library-only collection is created on first write only from a `name` that derives exactly this id (`_ensure_collection`). |
| `search_candidates(db, collection_id, query, limit)` | `dict \| None` | "Add tracks" search; `DEFAULT_CANDIDATE_LIMIT` 50, `MAX_CANDIDATE_LIMIT` 200. |
| `_same_recording(row, track)` | `bool` | Threat T16: content ids come back on a different recording after a reload. Title (not artist — a merge rewrites that) is the witness, whole-word containment either way. A failed witness lists the manual row under `assigned_missing` (`replaced`), never re-points it. |

---

## Artist Download Recognizer (`app/artist_store/recognizer.py`)

Who a SoundCloud download is by, and the names its file gets (owner refinement 2026-09-26 (2)). Called by `soundcloud_downloader._tag_download` between metadata fetch and tag write, so a file enters the library under the artist's own name. The user's half — apply / undo a suggestion — is `POST /api/soundcloud/downloads/{sc_track_id}/names`; the Download Manager renders the answer (`frontend/src/components/downloads/RecognitionPanel.jsx`). Pure apart from `artists.db` reads — no network, no writes. Tests: `tests/test_artist_recognizer.py`, `tests/test_soundcloud_download_recognition.py`.

| Symbol | Returns | Description |
|--------|---------|-------------|
| `recognize(sc_meta, db=None, *, kind=KIND_ARTIST)` | `Recognition` | `sc_meta` = the v2 track payload (`user`, `publisher_metadata`, `title`); `db` = loaded library or `None` (then only the store vouches). Raw names: `publisher_metadata.artist` → uploader → `Unknown Artist`; `release_title` → `title`. Corrections, in order: `title_repeats_artist` (title prefix = the credited artist → prefix dropped, human spelling kept over a handle), `known_artist_prefix` (uploader upload whose `X - Title` prefix names a known artist), `bound_account` (uploader URN bound to a collection), `known_spelling` (the hub's canonical spelling — store name, else the library's). A version phrase on either side of the dash is never a credit. `Unknown Artist` is never looked up. Logs `op=download_recognize` without names. |
| `Recognition` | frozen dataclass | `raw_artist`, `raw_title`, `artist`, `title`, `corrections`, `credits`, `suggestion`; `changed` property; `as_dict()` = the task's `recognition` payload (`note_names` later adds `applied`). |
| `Suggestion(artist, title, reason)` | frozen dataclass | An `Artist - Title` split of an uploader upload whose prefix nobody knows (`unknown_artist_prefix`) — **shown, never written** (Threat T18). Credits then describe the suggested reading. |
| `Credit` | frozen dataclass | One per credited name: `role` relative to that artist (`primary`, or `remixed_by_other` when a remixer is named / `remixer` / `featured`), `known`, `collection_id`, `canonical`, `stored`, `favourite`, `library_tracks`. De-duplicated per collection (or `fold_key` for unknowns). |
| `_Lookup(db, kind)` | class | Name → known artist from ONE `registry.known_artists` pass. Tiers exact → casefold → `merge.fold_key`, stops at the first tier that hits; two collections behind one key = ambiguous = unknown. |
| `registry.known_artists(db=None, kind=KIND_ARTIST)` | `list[dict]` | Every artist the hub knows once each (stored or library-only): `{collection_id, name, stored, favourite, library_tracks, spellings}` — display name + store aliases + library spellings, grouped exactly as the hub groups them. One store snapshot + one library pass; read-only. |
| `schema.collection_for_remote(provider, remote_id)` | `str \| None` | The one collection bound to a provider account; `None` when none **or two** are bound. |

---

## MusicBrainz Client (`app/musicbrainz_client.py`)

The one `/ws/2` JSON client — every feature asking MusicBrainz goes through it (the rate limit is per IP, not per feature). **1 req/s**: a process-wide lock spaces every request ≥ `MIN_INTERVAL_S` (1.1 s) after the previous one, sleeping inside the lock so two threads never fire in the same second. Mandatory `USER_AGENT` = app + repo URL, never the user. One retry on 503 honouring `Retry-After` (≤ `MAX_RETRY_AFTER_S` 5 s), `TIMEOUT_S` 10, honours the app's `http_proxy` setting. Sync `requests` by design (callers are `def` routes → threadpool). Returns untrusted dicts — URL validation is `links.py`'s job. Tests: `tests/test_musicbrainz_client.py`.

| Symbol | Returns | Description |
|--------|---------|-------------|
| `artists_for_url(resource)` | `list[dict]` | `/url?resource=…&inc=artist-rels` — the anchored lookup. Several results = MB ties the URL to several artists; the caller treats that as ambiguous, never picks one. |
| `artist_with_urls(mbid)` | `dict \| None` | `/artist/<mbid>?inc=url-rels` → summary + `relations[{type, url, ended}]`. `ValueError` for a non-MBID (it is interpolated into the path); `None` on 404. |
| `search_artists(name, limit=5)` | `list[dict]` | Lucene-escaped phrase over `artist:` OR `alias:`, ≤ `MAX_SEARCH_LIMIT` (25), score desc. Candidates only — nothing binds on a name. |
| `is_mbid(value)` | `bool` | UUID-shape check. |
| `MusicBrainzError` / `MusicBrainzUnavailable` | exception | 4xx / non-JSON vs network / 5xx / still-503-after-retry. A 404 is `None`, not an error. |
