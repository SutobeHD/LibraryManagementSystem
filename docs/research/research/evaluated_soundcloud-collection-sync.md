---
slug: soundcloud-collection-sync
title: SoundCloud Collection Sync — likes + playlists mirrored into Rekordbox, incremental download, genre/sub-genre routing into the Genres tree
owner: tb
created: 2026-09-15
last_updated: 2026-12-28
tags: []
related: []
supersedes: []
superseded_by: []
---

# SoundCloud Collection Sync — likes + playlists mirrored into Rekordbox, incremental download, genre/sub-genre routing into the Genres tree

> **Caveman+ style.** Fragments, bullets. Drop articles/filler/hedges. No prose paragraphs.
> Word caps are **soft** — recommendations, not hard blocks. Exceed when topic complexity demands; routines may flag excess length but never truncate facts.
> State = folder + filename prefix (not frontmatter). Lifecycle = audit trail. See `../README.md`.
> Routines advance this doc **autonomously** by state. **One** user gate: `approvalgate_` — read `## Approval Summary` + `## Mockup`, then `/approve` or `/reject`. After approval you test the finished branch locally and merge it yourself.
> Section ownership: each `> ↓ Stage X — <agent>: …` marker names the agent that fills the section. Don't write into a section before its stage.

## Lifecycle

- 2026-09-15 — `research/idea_` — created from template (user idea from a voice note, interactive session; `## Original Idea` transcribed from the German voice message — user's own words, condensed)
- 2026-09-15 — `research/drafting_` — Stage 1 filled interactively (2 read-only codebase scans + verification reads + SoundCloud OpenAPI spec; Prior Art, Problem, Goals / Non-goals, Constraints, Dependencies, 17 OQs, 5-agent Research Plan). Wave-1 codebase surface already banked in `## Findings`
- 2026-09-16 — `research/exploring_` — Idea-Verifier PASS (4 defects fixed in place: derived-goal label, static-playlist classification in OQ7, 2 citation corrections, download-folder migration note); promoted. Ready for `research-explore`
- 2026-12-26 — `research/exploring_` — codebase refresh against `origin/main` @ `ffcd4aa` (part 1 of Stage 2); run stopped early, open rest listed at the end of that finding
- 2026-12-28 — `research/evaluated_` — part 2: `Genres` tree + SC-origin tracks measured on a library copy, API limits re-read, OQs answered (owner taste as recommendation); OQ16 half open, OQ17 not measurable without an SC read. Recommendation = Option A
- 2026-12-28 — `research/evaluated_` — review corrections in place: `liked_at` exists on likes items (OQ6 re-derived), field list, 429 behaviour, unguarded download import, inputs of the genre control. Second version of this document found: pushed branch `docs/research-sc-collection-sync` holds the same slug as `implement/rework_` (see "Work of others"); which one continues = open decision

## Original Idea (verbatim — never edit)

<!--
Written ONCE by the user. 1–3 sentences, raw. NEVER edited after — not by routines, not by the user.
Every verifier (Stage 1 idea-check, Stage 2 research-check, Stage 3 plan-review, Stage 4 doc-sync) checks
its work against this block. It is the anchor against scope-creep and misreading.
-->

Mein Rekordbox-Library-System (Ordner wie Playlists, Artists, Genres …) hat ein paar Parallelen zu SoundCloud: Man könnte eine Playlist „Likes" hinzufügen und die mit den SoundCloud-Likes synchronisieren, und die Playlists mit den SoundCloud-Playlists synchronisieren, sodass die alle lokal runtergeladen sind — und wenn ein neuer Track dazukommt, wird nur der neue runtergeladen, nicht alle. Außerdem fände ich es schön, wenn man die SoundCloud-Genre-Sachen beim Download mitnimmt und den Tracks automatisch Genre und Subgenre gibt, sodass sie z. B. automatisch in die Genre-Playlists eingeordnet werden. Das ist sehr ähnlich zum Artist-Sync, den ich schon woanders am Plan habe — vielleicht als Erweiterung dazu.

---

> ↓ Stage 1 — `drafting_`. `research-draft` fills Problem → Research Plan via 4 agents (Scout, Prior-Art, Risk-Surface, Worker). Verifier fills Idea Verification.

## Prior Art

- **Active — parent, this doc is its declared follow-up:** [accepted_library-artist-hub](../implement/accepted_library-artist-hub.md) — approved 2026-09-04. Ships the pieces this doc must **reuse, not rebuild**: sidecar store with a generic `collection_kind` (`collections` / `sync_state` / `projection` / `catalogue_cache` tables, Step 3), adopt-or-create + diff-in-place Rekordbox projection engine (Step 6), `_sc_get` hardening + shared paginator (T-12), per-collection mode Auto / Review / Off + Update button + idle background sync (T-17), the `remove_track_from_playlist` arity fix (T-1). Its Non-goal *"label / genre / setlist folder projection … follow-up doc"* is exactly this doc. **Boundary:** artist-hub = per-**artist** catalogue diff + merge; this doc = per-**collection** (playlist / likes) mirror + genre routing. **Dependency:** M1 T-1, T-3, T-7 and M2 T-12 land first; this doc adds kinds `playlist` + `likes` to the same store.
- **Active — sibling, absorbs the one-shot half:** [accepted_downloader-unified-multi-source](../implement/accepted_downloader-unified-multi-source.md) — Q5-b "playlist-batch download over a playlist URL" (one-shot, no state), D5 genre-sync canonical table + `genre_mappings` + novel-genre dialog (`app/downloader/genre_sync.py`, Phase 4), sub-genres kept in a separate `subgenres` column rather than the ID3 genre field, provenance URLs into `COMMENT` (D6). **Boundary:** it downloads a URL once; this doc keeps a collection in sync over time and routes `tag_list`, which D5 never sees. **Reuse:** D5 table as the genre half of the rule engine (OQ8); D6 comment format must coexist with routing chips (OQ7).
- **Active — tag-write path:** [accepted_download-format-setting](../implement/accepted_download-format-setting.md) — AIFF default + `-map_metadata 0` + mutagen overlay. Every field this doc writes into a file rides that path.
- **Active — soft prereq:** [evaluated_soundcloud-persistent-login](evaluated_soundcloud-persistent-login.md) — unattended background sync dies on token expiry without silent refresh (same dependency artist-hub carries).
- **Active — shared matcher:** [inprogress_external-track-match-unified-module](../implement/inprogress_external-track-match-unified-module.md) — "do I already own this SC track?" must use it; the sync engine's private `SequenceMatcher ≥ 0.65` (`app/soundcloud_api.py:604-625`) is a third copy of the same rule.
- **Active — perf + lock constraints:** [drafting_performance-overhaul](drafting_performance-overhaul.md) (no pagination, blocking jobs) and [inprogress_db-write-lock-retrofit](../implement/inprogress_db-write-lock-retrofit.md) (the `active_db` fallback branches at `app/soundcloud_api.py:719-720` and `app/soundcloud_downloader.py:1572-1576` are the pattern *not* to copy).
- **Shipped — hard constraint:** [implemented_security-api-auth-hardening](../archived/implemented_security-api-auth-hardening_2026-05-17.md) — every mutation route behind `require_session`; all SC routes already are (`docs/backend-index.md:128-149`).
- **In-code prior art — the feature is half-built:** `SoundCloudSyncEngine` (`app/soundcloud_api.py:588-800`) creates `SC_<title>` playlists in `sc_sync_folder_id` and adds fuzzy-matched local tracks; routes `POST /api/soundcloud/{sync,sync-all,preview-matches,merge,download-playlist}` (`app/main.py:4364-4509`, `:3990-4071`); UI `frontend/src/components/SoundCloudSyncView.jsx`; download-side dedup gate skips already-downloaded tracks **and still links them** to the `SC_` playlist (`app/soundcloud_downloader.py:1089-1151`). What is missing = the whole "kept in sync" half: persisted collection state, automatic re-run, likes beyond 500, removal handling, genre/tag routing (`tag_list` dropped at `app/soundcloud_api.py:347-356`), user-tree placement (`SC_` prefix, name-only lookup `:634-637`). **Absorb, never run beside it** — two writers per SC playlist is the artist-hub double-writer risk again.
- **In-code prior art — taxonomy already exists twice:** chip vocabulary Genre / Subgenre / Components / Type hard-coded in `frontend/src/components/RankingView.jsx:9-14`, written into the free-text `Comment` (`:483-495`); live mode already **parses + evaluates** Rekordbox smart-list rules (`app/live_database.py:406-461`, `:785-917`). The user's `Genres` tree (screenshot 2026-09-15: `Raw / 4-5 / 130·140·150·160`, `Hypnotic`, `Clean Beat`, `Techno`, … as smart lists) is therefore readable by the app → the routing target can be **derived**, not typed.
- **External precedent:** `scdl` (github.com/scdl-org/scdl, GPL-2.0, maintenance inactive) — `-f` likes, `-p` playlists, `--download-archive` "skip already-downloaded", `--sync [file]` "compares an archive file to a playlist and downloads/removes any changed tracks" = the incremental-ledger idea in CLI form; writes Title/Artist/Album/Artwork tags only, no genre routing. Rekordbox itself streams SoundCloud Go+ playlists/likes in-app (streaming-only, no local files, no tag write) — cite in explore.

## Problem

SC likes + playlists reach the library only through manual, stateless runs: "Sync" = match-only into `SC_` playlists, "Download playlist" = re-list everything, registry gate skips the owned. No persisted collection state, no automatic re-run, likes capped at 500, removals never propagate, `SC_` names ignore the user's `Libary/Playlists` tree. SC `genre` lands as a bare Genre string, `tag_list` is thrown away, chips stay manual → new tracks pile up outside the `Genres` smart lists. Cost: manual re-download rituals, untagged inbox, likes > 500 invisible.

## Goals / Non-goals

**Goals**
- **Collection mirror.** Each chosen SC collection (own playlist, Likes; liked playlists = OQ1) ↔ exactly one local Rekordbox playlist, adopt-or-create inside the user's chosen folder, kept in sync by re-runs. **Metric:** 2nd run creates 0 playlists + 0 dupe entries; a track liked on SC shows in the local `Likes` playlist after the next sync.
- **Delta-only download.** Only tracks not already owned (registry `sc_track_id` → content hash → library match) are fetched. **Metric:** 200-track playlist + 1 new track → exactly 1 download and ≤ 2 listing calls.
- **Likes complete.** Whole Likes collection, not the first 500. **Metric:** mirrored count == SC `track_count` minus non-`playable` + dead.
- **Removal policy (derived — not in the Original Idea; a mirror needs one rule or it silently diverges).** Unliked / removed-from-playlist → configurable (default: drop from the mirror playlist, keep file + library row); final shape = OQ5. **Metric:** 0 audio files deleted in any mode.
- **Genre + sub-genre routing.** SC `genre` + `tag_list` (+ `bpm` when present) → user's own vocabulary via an editable rule table → written to the fields the `Genres` smart lists key on (carrier = OQ7: Genre field / Comment chips / MyTag). Static playlists inside the `Genres` tree (screenshot: `Hardtechno`) are not reachable by field writes — smart-vs-static classification + what to do with static ones = OQ7. **Metric:** ≥ 90 % of a seeded 100-track corpus lands in the intended smart list with 0 manual tagging; 0 silently invented vocabulary (novel terms queue for review — D5 rule).
- **Taxonomy learned, not typed.** Rule table seeded from the user's existing smart-list rules (live-mode parser) + the chip vocabulary. **Metric:** first-run seed covers every playlist under `Genres` with ≥ 1 rule.
- **Same sync UX as Artist Hub.** Per-collection mode Auto / Review / Off, per-collection Update button, idle background sync — one job pattern, one Settings surface, one sidecar. **Metric:** no second scheduler / job store.
- **Absorb the half-built sync.** `SoundCloudSyncEngine`, the five SC sync routes and `SoundCloudSyncView.jsx` become the mirror, not a parallel path. **Metric:** one writer per SC playlist.

**Non-goals** (deliberately out of scope)
- Two-way sync — local edits never write SC likes / playlists. SC is a read-only source.
- Other users' collections, the following feed, reposts beyond the own account + explicitly liked playlists. No crawl.
- Non-`playable` tracks (preview / blocked), `snipped` bypass, DRM — the downloader's LEGAL BOUNDARIES stay untouched.
- Writing Rekordbox **smart-list rules** (`djmdPlaylist.SmartList`). v1 reads them, never writes them.
- Artist catalogue diff / discovery (artist-hub); one-shot playlist-URL download + multi-source resolution (downloader-unified); token refresh (persistent-login).
- Retro-tagging tracks that did not come from SoundCloud. (SC-origin backfill = OQ10.)
- New download backend, new scheduler dependency.

## Constraints

- **SC public API (OpenAPI spec, `github.com/soundcloud/api` → `openapi/api.yaml`):** `GET /me/likes/tracks` (`limit` ≤ 200, `linked_partitioning`, `access_explicit`), `GET /me/likes/playlists`, `GET /users/{urn}/likes/{tracks,playlists}` (`access` filter), `GET /me/playlists?show_tracks` (≤ 200), `GET /playlists/{urn}` + `/playlists/{urn}/tracks` (`secret_token`, `access`, `linked_partitioning`) — none deprecated. Track schema carries `genre`, `tag_list` ("space-separated, multi-word tags double-quoted", machine tags `ns:key=value`), `label_name`, `bpm`, `key_signature`, `created_at`, `access` (`playable|preview|blocked`), `urn`. Playlist carries `tracks`, `track_count`, `last_modified`, `urn`, `sharing`. **`release_date` and `publisher_metadata` are not on the public Track schema** — today they come from api-v2 `/tracks/{id}` (`app/soundcloud_downloader.py:117`, `_fetch_sc_metadata` `:820`, `:908`, `:915`). Rate limits: metadata endpoints unthrottled, stream 15 000 / 24 h (artist-hub wave 2); pager spacing 0.3 s (`app/soundcloud_api.py:524`).
- **Client drift:** `get_likes` hits deprecated `/users/{id}/favorites` with `offset` (`app/soundcloud_api.py:487-488`), caps at 500 (`:477`), `@lru_cache(maxsize=32)` keyed on the token (`:476`) → a long-running sidecar never sees a new like; `get_playlists` same cache (`:403`). `_normalize_track` keeps only id / title / artist / duration / permalink / artwork / downloadable / download_url (`:347-356`) — `genre`, `tag_list`, `label_name`, `bpm`, `access` dropped. `SC_API_BASE` is the public host (`:140`); the downloader mixes in v2 (`app/soundcloud_downloader.py:117`).
- **Data shape — playlists:** `find_or_create_playlist` matches by **name only** across the whole tree (`app/soundcloud_api.py:634-637`), no parent check, no id-map → a renamed / moved / duplicated playlist silently forks (rbox enforces no uniqueness — artist-hub wave 5). Prefix `SC_` hard-coded (`:591`); target folder = `sc_sync_folder_id` (`app/services.py:789`, read at `:641`). `sync_playlist` only adds, never removes (`:701-725`); removal needs `remove_track_from_playlist` (`app/live_database.py:1348-1357`), broken until artist-hub T-1 fixes the two-arg `delete_playlist_song` call (`:1353`).
- **Data shape — registry:** `download_history` = one row per `sc_track_id` (`UNIQUE`, `app/download_registry.py:94`) with a single `sc_playlist_title` (`:81`) and `local_track_id` (`:93`) → cannot express multi-playlist membership or "removed since"; it stays the download ledger, membership goes to a sidecar (artist-hub pattern: WAL + module-private lock, never `_db_write_lock`).
- **Data shape — genre:** Genre is a relationship field written via `update_content_genre` (`app/live_database.py:1073-1077`) on a **second** write after `create_content(path)` (`:930`, `:938-946`). SC `genre` already reaches `djmdGenre` today: file tag `TCON` (`app/soundcloud_downloader.py:924`) → re-read on import (`app/services.py:1325`, `:1333`, `:1354`, `:1372`). `tag_list` never written. **No sub-genre field** in Rekordbox / rbox; carriers today: `Comment` (DB `app/live_database.py:1014`, file `COMM`), `MyTag` (write API **unverified** — `_try_call` probes method names, `app/live_database.py:1090-1210`, `:1106`), `ColorID` / `Rating` (`:1017-1050`). Grouping has no writer (`app/audio_tags.py:33-56`; `app/live_database.py:845` maps `grouping` → `ColorID`). HTTP write surface = `TrackUpdateReq` Rating / ColorID / Comment / Genre (`app/main.py:345-351`, route `:1183`, batch `:1218`).
- **Smart lists:** live mode reads + evaluates RB smart-list XML — `_load_playlists` (`app/live_database.py:406-461`, raw XML kept as `smart_list` `:456`), `_parse_smart_rules` (`:785-806`), `_check_condition` (`:824-917`; fields artist / title / album / genre / label / bpm / rating / comment / key / myTag / grouping / duration `:834-847`; BPM stored ×100 `:900-901`; unmapped PropertyName → `False` `:850-852`). Writing RB smart lists exists for XML mode only (`app/database.py:560-577`); live fallback keeps criteria in memory (`:1009-1028`). Second, numeric-id engine `app/smart_playlist_engine.py:48-64` is *not* the live one. Chip vocabulary `frontend/src/components/RankingView.jsx:9-14` → `Comment` (`:483-495`).
- **Tag write:** `app/audio_tags.py` handles genre / comment / rating / year / bpm / key for MP3 / FLAC / M4A / OGG / AIFF / WAV (`:33-56`, dispatch `:312-324`, AIFF `:243-309`); no grouping / TXXX / ISRC. `_apply_sc_metadata` (`app/soundcloud_downloader.py:885-950`) sets **Album = `publisher_metadata.album_title`, falling back to the SC playlist title** (`:912`) and **Comment = permalink** — routing chips must not clobber that comment, and downloader-unified D6 puts source URLs there too.
- **Concurrency invariants:** `_sync_lock` → 409 on double start (`app/main.py:4368-4369`); every `master.db` write through the facade under `db_lock()` (`app/database.py`); the dead `active_db` fallbacks (`app/soundcloud_api.py:719-720`, `app/soundcloud_downloader.py:1572-1576`) must not be copied; registry = own WAL connection, never `_db_write_lock`; downloads land under `MUSIC_DIR/SoundCloud/<artist>/` via `_build_save_path` + `validate_audio_path` (`app/soundcloud_downloader.py:175`). Sibling downloader-unified Q6-b / D7 migrates that layout to `MUSIC_DIR/<artist>/` — the ledger keys on `sc_urn` + `local_track_id`, never on a path.
- **Perf / capacity:** `_fuzzy_match_with_score` scans every local track per SC track (`app/soundcloud_api.py:611-625`) → 3 000 likes × 10 000 tracks = 3·10⁷ `SequenceMatcher` ratios per run; must index by normalised title or delegate to `external_track_match`. `self.db.tracks` is the whole in-memory dict. No list virtualisation in the sync view (`drafting_performance-overhaul`).
- **Runtime:** no scheduler, no persistent job table, no idle signal; download tasks in-memory (`SoundCloudDownloader.tasks`, `app/soundcloud_downloader.py:1597-1600`) — same gap as artist-hub OQ9 / T-17. Existing precedent for a persisted `last_sync_ts`: USB play-count sync (`app/playcount_sync.py`).
- **Auth / secrets:** all mutation routes `require_session`; token in keyring, `AuthExpiredError` → 401 `auth_expired` (`app/main.py:4399-4401`); unattended sync depends on `evaluated_soundcloud-persistent-login`. Never log token, never log a playlist `secret_token` URL.
- **Legal / ToU:** own-account likes + playlists = legitimately accessible User Content; persistent local audio = the risk the single-track downloader already accepts (module docstring LEGAL BOUNDARIES, `app/soundcloud_downloader.py`); `access == playable` only; no cross-user aggregation; per-run call cap (artist-hub T6).
- **Schicht-A pinning:** `rbox==0.1.7` (`requirements.txt:34`), `mutagen==1.47.0`, `keyring==25.7.0`, `requests==2.33.1` already pinned + used by SC code. No new deps. rbox wheel is Windows-only — empirical rbox checks run on the owner's machine (artist-hub wave-5 pattern, `scripts/dev/rbox_artist_merge_probe.py`).
- **Frontend:** home = `frontend/src/components/SoundCloudSyncView.jsx` (calls at `:313`, `:451-460`, `:490-492`, `:533`, `:567`, `:670`); no react-router; `react-hot-toast` + `confirmModal()`; `SmartPlaylistEditor.jsx` `FIELDS` must stay in sync with `_FIELD_MAP`.

## Dependencies

**None — uses existing stack only.**

- SC listing rides the artist-hub-hardened `_sc_get` pager + keyring token; public-API paths only need the OAuth token already stored.
- Membership ledger + rule table = tables in the artist-hub sidecar (stdlib `sqlite3`, versioned runner from `app/variant_schema.py:59-90`).
- Download reuses `app/soundcloud_downloader.py`; matching `app/external_track_match.py`; tag write `app/audio_tags.py`; smart-list reading `app/live_database.py`.
- Background sync shares artist-hub's `BackgroundTasks` + thread job — explicitly no APScheduler.

## Open Questions

1. **Collection scope.** Own playlists + Likes only, or also liked playlists (`/me/likes/playlists`) and reposts? Owner taste + ToU envelope. Resolvable: X vs Y.
2. **Tree placement.** Adopt the user's folder via `sc_sync_folder_id` (`Libary/Playlists`) vs an app-owned `SoundCloud` folder (artist-hub `Artists` shape)? Keep the `SC_` prefix or plain titles? Owner.
3. **Likes shape.** One playlist `Likes` (where — `Libary/Playlists/Likes`?) or a folder? Owner.
4. **Ledger DDL.** Extend the artist-hub sidecar (`collections.kind ∈ {artist, playlist, likes}` + new `members(collection_id, sc_urn, first_seen, last_seen, removed_at, local_track_id)`) vs the registry (`UNIQUE(sc_track_id)` blocks multi-membership). Resolvable: one DDL.
5. **Removal semantics.** Removed on SC → drop from mirror playlist / keep / move to a `SC removed` list? Same rule for unlike and playlist-removal? Owner default; files never deleted.
6. **Change detection.** Full re-list per run (200/page) vs playlist `last_modified` short-circuit vs likes newest-first early stop — call count per run for 30 playlists + 3 000 likes. Measurable.
7. **⛔ Empirical — sub-genre carrier.** Which fields / values do the owner's `Genres` smart lists key on (Comment chips? Genre? MyTag? Rating 4-5 + BPM buckets)? Dump the rules from a `master.db` copy via `_parse_smart_rules`. Decides Genre-field vs Comment vs MyTag writes. Plus: does rbox 0.1.7 expose any working MyTag write (`_try_call` probes, `app/live_database.py:1106`)? Also classify every node under `Genres`: smart list (a field write reaches it) vs static playlist (`Hardtechno`, `Deeptechno` — needs a direct membership write, or an explicit non-goal).
8. **Rule engine.** Reuse D5 canonical table + `genre_mappings` (1 string → 1 canonical) or a sibling many-tokens → many-targets table? Seeding from smart-list rules + chip vocabulary. Resolvable: schema + a 20-track worked example.
9. **Novel-term UX.** D5 per-term dialog vs per-run Review queue; Auto mode must never block on a dialog. X vs Y.
10. **Backfill.** Apply routing to already-downloaded SC tracks (registry rows) — opt-in one-shot, one metadata call per track? yes/no + cost.
11. **Match rule.** Private `SequenceMatcher ≥ 0.65` (`app/soundcloud_api.py:621`) vs `external_track_match` at the artist-hub-tuned threshold — one shared rule? Plus the O(N·M) fix (normalised-title index). Resolvable: threshold + benchmark.
12. **Job sharing.** One background job for artist + collection kinds (artist-hub T-17 idle signal, call cap) vs separate? Design.
13. **Album-tag fallback.** Album = `publisher_metadata.album_title`, else the SC playlist title (`app/soundcloud_downloader.py:912`): keep / drop / move the fallback? A track in 3 playlists gets which? Owner.
14. **Token-keyed caches.** Remove `@lru_cache` on `get_playlists` / `get_likes` (`:403`, `:476`) — artist-hub T-12 — or TTL cache in the sidecar? Decision.
15. **Public API vs api-v2.** Which listing / metadata fields need v2 (`release_date`, `publisher_metadata`, transcodings) vs public (`genre`, `tag_list`, `access`, `last_modified`)? Resolvable: field matrix.
16. **Empirical — Rekordbox re-evaluation.** Do RB smart lists reflect rbox-written Genre / Comment changes without a restart? Does the USB PDB carry Genre + Comment so the CDJ shows them? Resolvable: test on a library copy + `pytest tests/test_pdb_structure.py`.
17. **Empirical — corpus reality.** Distribution of SC `genre` / `tag_list` on the owner's own likes (top-N, % empty, % multi-word) — sets the seed rules and the expected hit rate. Owner-run script with the token.

## Research Plan

- Agent 1 (empirical on a `master.db` copy + codebase): OQ7 + OQ16 — dump the `Genres` smart-list rules via `_parse_smart_rules`, map field / value → playlist; rbox MyTag write probe; RB re-evaluation; PDB genre / comment carry-through. Owner-approved copy, `scripts/dev/` probe like `rbox_artist_merge_probe.py`, shipped with a no-data fallback (synthetic smart-list XML) so explore never blocks on user data; OQ17 likewise owner-run + optional.
- Agent 2 (web + codebase): OQ1, OQ6, OQ14, OQ15 — public-API likes / playlists endpoints, ordering, `last_modified`, `access`, field matrix public vs v2, cache removal, call budget per run.
- Agent 3 (codebase): OQ2, OQ3, OQ4, OQ5 — sidecar DDL extending artist-hub `collections`, placement / adoption rules, removal semantics, how `SoundCloudSyncEngine` + the five routes + `SoundCloudSyncView.jsx` are absorbed.
- Agent 4 (codebase + web + owner corpus): OQ8, OQ9, OQ10, OQ13, OQ17 — rule engine vs D5, `tag_list` tokenizer, novel-term queue, backfill cost, Album-tag hijack.
- Agent 5 (codebase): OQ11, OQ12 — shared matcher + threshold, O(N·M) fix, one background job for both kinds.

## Idea Verification

### 2026-09-15 — PASS

- **Intent fidelity:** every ask in `## Original Idea` maps to a Goal — Likes + playlists mirror → Goals 1 + 3; "only the new track" → Goal 2 (metric: exactly 1 download); SC genre taken along at download → auto Genre + Sub-genre → Goal 5 (+ Goal 6 seed); "extension of the Artist-Sync" → Prior Art parent + Goal 7. No dropped intent. Defect fixed: "Removal policy" was never asked — now labelled derived, final shape parked in OQ5. Defect fixed: static playlists inside `Genres` (`Hardtechno`) are unreachable by field writes — smart-vs-static classification added to Goal 5 + OQ7.
- **Prior-art handling:** parent / sibling / prereq boundaries confirmed against artist-hub (Non-goal quote, Steps 3 + 6, T-1 / T-3 / T-7 / T-12 / T-17) and downloader-unified (Q5-b, D5, `subgenres` column, D6). Defect fixed: downloader-unified Q6-b / D7 moves the download folder to `MUSIC_DIR/<artist>/` — noted in Constraints; the ledger never keys on a path.
- **Citations:** 21 spot-checked OK. Two corrected in place: `app/live_database.py:1342` is `add_track_to_playlist` — `remove_track_from_playlist` is `:1348-1357` (two-arg call `:1353`; drift inherited from artist-hub Step 1); `app/soundcloud_downloader.py:912` sets Album = `publisher_metadata.album_title` **or** the playlist title — wording softened everywhere.
- **Research Plan tractability:** 17 / 17 OQs covered, no orphans (A1 {7, 16}, A2 {1, 6, 14, 15}, A3 {2–5}, A4 {8, 9, 10, 13, 17}, A5 {11, 12}); each names its resolution form. Caveat carried into the plan: OQ7 / OQ16 / OQ17 need the owner's machine — probes ship with a no-data fallback, never block.

---

> ↓ Stage 2 — `exploring_` (autonomous; no user gate). On Idea-Verifier PASS, `research-draft` advances `drafting_` → `exploring_` directly. `research-explore` runs parallel tiered agents (codebase + web + synthesis per OQ), an Adversarial agent, a Citation-Quality verifier, and a Research-Verifier — one autonomous pass to `evaluated_`.

## Findings / Investigation

### 2026-09-15 — wave 1: codebase surface scan (read-only)

Two parallel read-only scans (SoundCloud / download pipeline; Rekordbox genre / MyTag / smart-list surface) + verification reads of every load-bearing site. Distilled into `## Constraints` + `## Prior Art`; load-bearing results:

- **The feature is half-built and stateless.** `SoundCloudSyncEngine` (`app/soundcloud_api.py:588-800`): `SC_` prefix `:591`, name-only playlist lookup `:634-637`, `sc_sync_folder_id` `:641`, per-run "already in playlist" skip `:691-697`, add-only loop `:701-725`, dead `active_db` fallback `:719-720`, `preview_matches` dry-run `:737-800`. Routes: `sync` (`app/main.py:4364-4404`, `ScSyncReq.playlist_ids + include_likes` `:4360-4361`, `_sync_lock` 409 `:4368`), `preview-matches` `:4412-4455`, `sync-all` `:4458-4490`, `merge` `:4493-4509`, `download-playlist` `:3990-4071` (`is_likes` → `get_likes` `:4005-4007`, `force` wipes registry rows `:4041-4046`, per-track `download_track(..., sc_playlist_title=)` `:4049-4058`). UI `frontend/src/components/SoundCloudSyncView.jsx` (`:313`, `:451-460`, `:490-492`, `:533`, `:567`).
- **Delta download already exists in crude form.** Dedup gate `app/soundcloud_downloader.py:1089-1151`: `registry.is_already_downloaded` → skip the download, **still** link the local track into the `SC_` playlist via `_auto_add_to_playlist` (`:1119-1124`, `:1557-1593`), task status `Linked` / `Skipped` (`:1133`). So "only the new track" today = re-run "Download playlist"; what is missing is the automatic trigger, persisted state, removal, and >500 likes.
- **Likes are capped, deprecated, and cached.** `get_likes` (`app/soundcloud_api.py:476-538`): `@lru_cache` on the token `:476`, `max_tracks=500` `:477`, deprecated `/users/{id}/favorites` + `offset` `:487-488`, synthetic playlist `{"id": "likes", "is_likes": True}` `:527-538`. Public replacement `GET /me/likes/tracks` (≤ 200 / page, `linked_partitioning`) is spec'd and not deprecated.
- **Genre already flows, tags do not.** `_normalize_track` drops `genre` / `tag_list` (`:347-356`); the downloader fetches v2 `/tracks/{id}` separately (`_fetch_sc_metadata` `:820`) and writes `genre` → `TCON` (`:924`), Album = `publisher_metadata.album_title` else playlist title (`:912`), Comment = permalink; import re-reads the tag (`app/services.py:1325-1372`) → `update_content_genre` (`app/live_database.py:1073-1077`). `tag_list` is read nowhere.
- **Sub-genre has no field; the app can read the smart lists that would consume it.** Carriers: `Comment` (chips `frontend/src/components/RankingView.jsx:9-14`, DB write `app/live_database.py:1014`), `MyTag` (loader `:159-186`, writer speculative `:1090-1210`), `ColorID` / `Rating` (`:1017-1050`). Smart-list XML parsed + evaluated in live mode (`:406-461`, `:785-917`, field map `:834-847`, BPM ×100 `:900-901`); RB smart lists written in XML mode only (`app/database.py:560-577`). `generate_smart_playlists` has By-Artist / By-Label branches, no By-Genre (`app/services.py:674-743`). `MetadataManager` seeds `artists | labels | albums` only (`:899`, `:911`), `genres` creatable on demand (`:918-923`; `tests/test_services.py:129-130`).
- **Registry cannot hold membership.** `download_history` `UNIQUE(sc_track_id)` + single `sc_playlist_title` (`app/download_registry.py:81`, `:94`), `local_track_id` `:93`.
- **Matching is O(N·M) and private.** `_fuzzy_match_with_score` (`app/soundcloud_api.py:604-625`): exact normalised-title short-circuit `:617-618`, else `SequenceMatcher ≥ 0.65` over every local track `:620-623`.
- **Settings surface exists.** `sc_sync_folder_id`, `sc_auth_mode`, `sc_download_format` (`app/services.py:789-791`); SC-scoped routes `/api/soundcloud/settings` (`docs/backend-index.md:135-136`).
- **Web (spec):** SoundCloud OpenAPI `api.yaml` — `/me/likes/tracks`, `/me/likes/playlists`, `/me/playlists`, `/playlists/{urn}/tracks`, `limit` ≤ 200, `linked_partitioning`; Track `genre` / `tag_list` / `label_name` / `bpm` / `key_signature` / `access`; Playlist `last_modified` / `track_count`; `tag_list` = space-separated, multi-word quoted. `release_date` + `publisher_metadata` absent from the public Track schema. `scdl --sync` / `--download-archive` = archive-file precedent for the ledger.
- **Confidence:** high for repo `file:line` (verified by direct reads on 2026-09-15); medium for the spec extract (fetched raw `api.yaml`, not diffed against the live API).

**Unverified (no user data, no live token, Linux container without the Windows-only rbox wheel):** the owner's actual `Genres` smart-list rules (OQ7); whether rbox 0.1.7 has any MyTag write method (OQ7); RB re-evaluation of rbox-written fields (OQ16); the SC `genre` / `tag_list` distribution on the owner's likes (OQ17); live payload shape of `/me/likes/tracks` ordering (OQ6).

### 2026-12-26 — codebase refresh against `origin/main` @ `ffcd4aa` (part 1, run stopped early)

Line numbers in `## Constraints`, `## Prior Art` and wave 1 are from 2026-09-15 and have drifted; this entry supersedes them where both name the same code. Codebase only: no web source, no SC call, no measurement in this part.

**Solved since wave 1**
- Match rule (OQ11): one shared rule. Sync engine answers through the index in `app/external_track_match.py:447` (`app/soundcloud_api.py:1727-1741`), incl. length veto. No private copy left; index built once per run (`:1695-1714`).
- Likes endpoint: `/users/{urn}/likes/tracks` instead of deprecated `/favorites` (`app/soundcloud_api.py:949-969`). Cap still 500 by default, `_truncated` thrown away.
- `remove_track_from_playlist` passes the row id now (`app/live_database.py:1872-1891`) -> removal is technically possible.
- Artist-hub store is on main: `collections.kind`, `sync_state`, `projection` (`app/artist_store/schema.py:136-170`), idle report (`app/artist_store/sync.py:304`), poll loop with opt-in setting, default off (`app/main.py:3389`, `app/services.py:992`).
- Double creation of one `SC_<title>` closed by a lock (`app/soundcloud_api.py:1680`, `:1743-1751`).

**OQ answers from code**
- **OQ4 (ledger):** extend the artist-hub store; registry stays the download ledger (`UNIQUE(sc_track_id)`, `app/download_registry.py:99`). Trap: `collection_id_for` hashes kind + *name* (`app/artist_store/schema.py:96-111`) -> two SC playlists with one title become one collection, a rename on SC makes a new one. Playlist kinds need an id from the SC id. A `members` table is still missing.
- **OQ7, MyTag half:** no. rbox 0.1.7 `MasterDb` has only MyTag readers; confirmed 2026-12-26 by listing its methods, matches `app/live_database.py:1612-1615`. MyTag is out as automatic carrier; Genre or Comment remain.
- **OQ12 (job):** hook into the existing idle poll, no second scheduler. Library writes also need the Rekordbox-closed guard that `/sync` has (`app/main.py:7705`); an unattended run must skip while Rekordbox runs.
- **OQ14 (caches):** done. The token-keyed `lru_cache` is gone; `cache_clear` is a no-op shim (`app/soundcloud_api.py:730-740`) that `/playlists` still calls (`app/main.py:7614-7615`). Every listing is a fresh fetch.

**Still true**
- Playlist found by name only, `SC_` prefix fixed (`app/soundcloud_api.py:1686`, `:1753-1759`).
- Sync only adds, order = append (`app/soundcloud_api.py:1846-1867`).
- `_normalize_track` drops `genre` + `tag_list` (`app/soundcloud_api.py:805-836`); the artist-catalogue path keeps both (`:1105-1106`). Album falls back to the playlist title (`app/soundcloud_downloader.py:1029`).

**Safe direction (SC -> library), new blocker for OQ5**
- `get_full_playlist_tracks` turns every error except an expired login into `[]` (`app/soundcloud_api.py:1007-1014`). Harmless while sync only adds. With removal it would empty the local mirror on one network error. Removal needs: complete fetch proven (no error, not truncated), only entries the sync itself added, never files or library rows.

**In work elsewhere, do not plan again** (task sheets of a parallel round, not on main)
- Missing titles in the sync result, all likes for sync, honest fetch errors: `feat/sc-sync-missing-tracks` (no branch on origin yet).
- Decorated titles: `fix/sc-match-decorated-titles` (no branch on origin yet).
- Download limits, strict "already in the library" check, SC order: `fix/sc-playlist-download-queue` (branch exists, no PR seen).

**Left for the user after that work:** automatic re-run, known-collection memory, removal, choice of folder + name, genre routing.

**Open:** OQ1-3, 13 (owner taste, recommendation missing); OQ5 default; OQ6 + OQ15 (web + call count); OQ7 smart-list half (dump of the `Genres` rules from the library copy); OQ8-10; OQ16; OQ17 (`genre` part measurable on SC-origin tracks of the copy, `tag_list` only with SC reads). Then Adversarial, Citation, Verification, Options, Recommendation -> `evaluated_`.
- **Confidence:** high for the code statements (read directly); the parallel branches are known from their task sheets and a file list, not reviewed.

### 2026-12-28 — measurements, API limits, answers (part 2)

Code = `origin/main` @ `ee188da3`. Data = read-only library copy, 5075 tracks. No SC call made.

**1. The `Genres` tree (OQ7)**
- 85 nodes: 45 static lists, 26 intelligent, 14 folders.
- Fields in the 26 rules: MyTag in 19, Genre 13, Rating 10, BPM 7, **Comment 0**. Comment 0 in all 38 intelligent lists of the library.
- 8 of 26 lists fill from Genre (+ BPM / Rating) alone; 2161 tracks today. 18 need a MyTag.
- rbox 0.1.7 has no MyTag writer (`app/live_database.py:1612-1614`). A writer is phase P4 of [own-rekordbox-db-layer](../implement/approvalgate_own-rekordbox-db-layer.md), not approved.
- → Carrier = Genre. Comment chips reach no list. The sub-genre half of the routing goal cannot be met before a MyTag writer exists. The 45 static lists: propose as non-goal.

**2. SC-origin tracks (OQ10)**
- 3298 of 5075 (Comment holds a soundcloud.com link, or path under `SoundCloud/`). 1698 (51 %) have no Genre. 1688 sit in none of the 26 lists.
- 12 distinct Genre values incl. empty, all from the user's own vocabulary (top: Raw 672, Trance 264, Hard Techno 249). Looks hand-set (inferred) → never overwrite a filled Genre.
- 3279 files read: 1530 genre tags, all equal to the DB value. 19 files missing.
- Backfill = one metadata call per empty track → 1698 calls, ≥ 17 min at 100 / min. Opt-in, dry run first.

**3. Rule engine (OQ8)**
- Reuse `suggest()` + `library_spelling()` (`app/genre_atlas.py:196`, `:438`). No second table.
- Control: SC-origin tracks with a Genre, Genre hidden from the engine. Base = 3298 - 1698 = 1600, minus 7 tracks whose Genre is a one-off (Blues 2, Electro 2, Tekno, Porn Groove, Bounce) = 1593; with them the right count stays the same.
  - Title + artist + BPM + uploader link: right in **13** (< 1 %), 816 only a BPM guess, 558 nothing, 206 another name.
  - Title + artist alone: 8 right, 157 another name, 1428 nothing.
  - Whole Comment too, as the route `track_genre_suggestions` does (`app/main.py:1328`): 36 right, 1217 another name.
  - Limit of the control: `Raw` + `Groove` (844 of the 1593) are no atlas names, so they can never count as right.
- → Title, artist, BPM, uploader are no source. A write needs the real SC `genre` / `tag_list`.
- 20 example terms: 11 usable, 4 wrong, 4 no library name for the first hit, 1 nothing. Wrong: `Raw`, `Raw Techno`, `Groove`, `Hard Trance`. `Raw` is the user's largest SC genre.
- → Order: exact library name → user alias → atlas. Alias map = the one of [metadata-genre-normalization](../implement/approvalgate_metadata-genre-normalization.md) (not approved). Atlas hits go to review, never straight into the field.

**4. API limits (OQ6, OQ15)** — supersedes the rate-limit line in `## Constraints`
- [Rate-limit page](https://developers.soundcloud.com/docs/api/rate-limits), read 2026-12-28: ~100 requests / min per application; likes incl. listing 500 / 24 h; streams 1500 / 24 h; `/download` 10 / min; 429 carries `Retry-After` "when present"; `X-Ratelimit-Limit` / `-Remaining` / `-Reset` (Unix seconds) name the limit that applied; the `reset_time` body is gone.
- Code reads `Retry-After` first (`app/soundcloud_api.py:428-440`), never `X-Ratelimit-*`. Works for the per-minute limit. For the 24-hour likes limit the wait is cut to 300 s (`SC_MAX_BACKOFF_SECONDS`, `:220`, `:438`) → retried too early instead of stopped. Background run needs a stop rule: long `Retry-After` or `X-Ratelimit-Remaining: 0` → stop until reset. Comment there still calls the header undocumented (`:8-9`, `:431`).
- 30 playlists + 3000 likes, 200 / page: full run = 1 + 30 + 15 = 46 calls. With `last_modified` + `track_count` compare, unchanged = 1 + 15 = 16; with the incremental likes refresh below = 1 + 1 = 2.
- 46 assumes one call returns a whole playlist (unproven). ~100 playlists in one full run break the minute budget, and only pages of one walk are spaced (0.3 s, `:209`) → pace the calls across playlists too.
- Likes: full walk = 15 of 500 calls per 24 h, shared by all users of one client id. Idle poll runs far more often → own minimum refresh interval 6 h (= `MIN_RESYNC_INTERVAL_S`, `app/artist_store/sync.py:82`) → at most 60 calls a day.
- [Spec](https://raw.githubusercontent.com/soundcloud/api/master/openapi/api.yaml): likes items carry `liked_at` (`LikesTracks` → `TrackWithLikedAt`), only on the logged-in user's own likes. [Release notes](https://github.com/soundcloud/api/releases): format `yyyy/MM/dd HH:mm:ss +0000`, UTC. List order still undocumented.
- → **OQ6:** additions = incremental refresh. Read from page 1; stop at the newest known `liked_at` only while the dates read so far fall strictly page over page; order broken or date missing → full walk. Removals: only a complete full walk proves them, `liked_at` cannot.
- **OQ15:** public Track has `genre`, `tag_list`, `bpm`, `access`, `isrc`, `label_name`, `metadata_artist`, `release_year`; public playlist has `last_modified`, `track_count`. Only `publisher_metadata` (album title) + transcodings need v2 → listing on public API. `tag_list` no longer returns machine tags (release notes).

**5. Stick (OQ16, half)**
- Genre + Comment are written to both stick databases: `app/usb_pdb.py:500`, `:536`, `:625`; `app/usb_one_library.py:1224`, `:1271`, `:1301`. Read in code, not on a CDJ.
- The SC sync routes refuse while Rekordbox runs (guard `app/main.py:6979`, used `:7729`, `:7826`) → no live re-evaluation needed for them.
- The SC download is not guarded in app code: routes `app/main.py:7044`, `:7139`; import + playlist add `app/soundcloud_downloader.py:1822`, `:1941`, `:1995-2020`. Whether rbox itself refuses the write: not tested. → M1 needs the check before the import. That Rekordbox refills the lists on the next start: not checked.

**6. Recommendations where the owner decides**
- **OQ1:** own playlists + Likes. Liked playlists later, opt-in. No reposts.
- **OQ2:** user's folder via `sc_sync_folder_id` (`app/services.py:984`). Plain titles once a list is known by SC id; existing `SC_` lists adopted, not doubled (3 exist).
- **OQ3:** one playlist `Likes`.
- **OQ4:** artist-hub store, collection id from the SC id, new `members` table (see 2026-12-26).
- **OQ5:** remove from the mirror list only; same rule for unlike and playlist removal; guards from 2026-12-26. Default until proven: report only.
- **OQ9:** review list per run, no dialog.
- **OQ13:** drop the playlist-title fallback (`app/soundcloud_downloader.py:1029`) for mirrored lists: one track, several lists, no right answer.

**Work of others, state today:** `fix/sc-playlist-download-queue` pushed, no PR. `fix/sc-match-decorated-titles` pushed, no PR. `feat/sc-sync-missing-tracks` no branch. `fix/sc-failed-status-order` merged (PR 169). None covers memory, removal, auto run or genre.

**Second version of this document:** branch `docs/research-sc-collection-sync` (pushed, last commit `33bd305e`, 2026-12-02, not on main) took the same slug through `evaluated_`, `draftplan_`, `review_` to `implement/rework_soundcloud-collection-sync.md`: 757 lines, full plan + task queue, plan review = REWORK with 11 reasons. Found only after this entry was written.
- Both branches replace the same `exploring_` file and edit `_INDEX.md` → conflict on merge. Which one continues: decision of the main chat, open.
- Only here: counts of the `Genres` tree, SC-origin counts, genre control on library tracks, state of the code on `ee188da3`.
- Taken over from there, re-read today: `liked_at`, `/download` 10 / min, `X-Ratelimit-*` stop, pacing, 6 h interval.
- From its plan review, line numbers of `2c7bec1`, not re-checked here: `on_complete` fires before the import has a `local_track_id`; downloads must not hold the `master.db` job lock; `/api/soundcloud/merge` also writes `SC_` lists by name; two collections with one title must not share one list.

**Not checked:** SC `genre` / `tag_list` on the user's likes (OQ17: original values are not in the copy; needs an SC read with the user's login); real order of likes; whether `last_modified` moves on every track change; Rekordbox restart.
- **Confidence:** high for counts and code; medium for limits (docs, not measured); low for the genre hit rate.

## Adversarial Findings

Stage 2 Adversarial-Agent (phase 2). Devil's-advocate — what could go wrong, what assumptions are weak, what dependencies betray us. ≤120 words. Append-only.

### 2026-12-28
- **Failure mode:** fetch error or cut-off list read as "all removed" → mirror emptied. `get_full_playlist_tracks` returns `[]` on error today.
- **Failure mode:** user adds a track to the mirror by hand; removal takes it out. Only ledger entries may go.
- **Weak assumption:** SC `genre` is useful. Unmeasured; uploader text, maybe mostly empty.
- **Weak assumption:** `last_modified` moves on every change. Undocumented → periodic full compare.
- **Counter-example:** routing serves 8 of 26 lists. Users of the other 18 see no gain.
- **Dependency:** alias map and MyTag writer both wait for approval.
- **Scope risk:** three parallel branches change the same sync code. Start after they land.

## Citation Quality

Stage 2 Citation-Verifier (phase 2). Checks every `file:line` ref + URL in `## Findings` exists + says what the Finding claims. PASS / FAIL list. ≤80 words.

### 2026-12-28 — PASS
- PASS after correction: every `file:line` of the 2026-12-28 entry opened on `ee188da3`. First pass was wrong on the spec URL (said "no liked-at date", ISRC only in v2); spec, rate-limit page and release notes fetched again the same day, lines corrected.
- PASS with drift: 2026-12-26 entry; `app/main.py` lines moved by about +26 (now `:7729`, `:7826` for the guard).
- Outdated, kept as history: line numbers of 2026-09-15 in Constraints, Prior Art, wave 1.

---

> ↓ Stage 2 phase 2 (autonomous; no user gate) — `research-explore` deepens findings, runs Adversarial + Citation verifiers, then the Research-Verifier gates the whole body before Options-Synthesis advances the doc to `evaluated_`.

## Research Verification

Stage 2 wave-2 verifier over whole research body. ≤120 words. PASS → `evaluated_`; gaps → more Findings.

### 2026-12-28 — PASS
- Coverage: OQ1-10, 13, 15 → 2026-12-28; OQ11, 12, 14 → 2026-12-26. OQ16 half, OQ17 open: neither blocks the mirror, OQ17 blocks the genre phase only.
- Consistency: sub-genre goal is wider than what is writable → Options split mirror and genre. Rate limits in Constraints superseded.
- Citations: PASS after correction (spec: `liked_at`, `isrc`).
- OQ6: additions incremental with order check, removals by full walk. Order of likes stays open; the check makes it harmless.
- Adversarial: empty fetch, hand-added tracks = guards in Option A; genre value = dry-run report before any write; order = commit blocker.
- Same agent wrote and verified; a separate review then found the errors corrected above.

## Options Considered

Stage 2 Synthesis-Agent (phase 2 PASS). Per option: sketch ≤5 bullets, pros, cons, S/M/L/XL, risk, prior-art match.

### Option A — mirror first, Genre later, in phases
- Sketch:
  - M1: known collections by SC id + `members` table in the artist-hub store; all likes; adds only; hook in the existing idle poll.
    - Must have: download import checks that Rekordbox is closed; stop rule for the 24-hour likes limit; calls paced across playlists; refresh at most every 6 h; likes incremental by `liked_at` with order check.
  - M2: removal from the mirror list, guarded, report-only by default.
  - M3: genre report (read only) → review → write into empty Genre fields.
- Pros: "only the new track" + auto run come first and need no open approval; each phase usable alone; no file or row deleted.
- Cons: Genre reaches 8 of 26 lists (Adversarial 2026-12-28); M3 may turn out not worth it once the report shows real SC values.
- Effort: L (M1 M, M2 S, M3 M)
- Risk: medium (M2), low otherwise
- Prior-art match: library-artist-hub

### Option B — full routing incl. MyTag in one go
- Sketch: as A, plus MyTag write for the 18 tag lists.
- Pros: serves the whole idea.
- Cons: waits for the own DB layer, not approved (Adversarial 2026-12-28); new writer on `master.db`.
- Effort: XL
- Risk: high
- Prior-art match: own-rekordbox-db-layer

### Option C — stay manual
- Sketch: only land the three parallel branches; sync + download stay buttons.
- Pros: no new code here.
- Cons: no memory, no auto run, no removal, no genre; those branches still have to land (Adversarial 2026-12-28).
- Effort: S
- Risk: low
- Prior-art match: downloader-unified-multi-source

## Recommendation

Stage 2 Synthesis-Agent (phase 2 PASS). ≤120 words. Which option + what blocks commit + which OQ each Finding answers.

**Option A.** SC → library is the safe direction; nothing is ever written to SC.

- First: main chat decides whether this document or `rework_` on `docs/research-sc-collection-sync` continues; its plan already covers most of M1-M3.
- Commit blockers: owner picks OQ1, 2, 3, 5, 13 (recommendations in 2026-12-28, 6); parallel SC branches landed; fetch errors told apart from "empty" before M2.
- M3 gate: one read-only SC run with the user's login for OQ17. Low hit rate → drop M3, keep M1 + M2.
- Later: MyTag routing once the own DB layer is approved.
- Goals to change in the plan: sub-genre routing → Genre only; 45 static lists → non-goal.
- Finding → OQ: 1 → 7; 2 → 10; 3 → 8; 4 → 6, 15; 5 → 16; 6 → 1-5, 9, 13; 2026-12-26 → 4, 11, 12, 14.

---

> ↓ Stage 3 — `implement/draftplan_`. `research-plan` fills Implementation Plan + Task Queue via 5 agents (Planner, Threat-Modeller, Migration, Perf-Budget, Test-Plan). Reviewer fills Review. On Review PASS, the Mockup+Summary-Agent fills `## Approval Summary` + `## Mockup`, then advances to `approvalgate_`.

## Implementation Plan

Stage 3 Planner-Agent. Concrete enough that someone else executes without re-deriving.

### Scope
- **In:** …
- **Out:** …

### Step-by-step
1. …

### Files touched
Path + role (read / edit / new):
- `<path>` — <role> — <why>

### Testing
High-level (see `## Test Plan` for concrete pytest/cargo cases):
- …

### Risks & rollback
- …

## Threat Model

Stage 3 Threat-Modeller-Agent. Required when feature touches: auth, `require_session`, filesystem (paths in / out), `master.db` writes, network, secrets, user-supplied paths. Otherwise: **"N/A — no security surface."**

### Assets
- … (data, secrets, attacker goal)

### Trust boundaries
- … (which layer trusts which input)

### Threats (STRIDE-light)
| ID | Threat | Mitigation in plan | Test covers |
|---|---|---|---|
| T1 | … | step N / file X | test_… |

### Residual risk
- ≤60 words — what cannot be eliminated, why acceptable.

## Migration Path

Stage 3 Migration-Path-Agent. Required when feature changes: DB schema, file layout, settings/config shape, IPC contract, on-disk caches, USB export bytes. Otherwise: **"N/A — no migration."**

### Before → After
- Data shape today: …
- Data shape after: …
- Existing-data handling: in-place migrate / lazy on read / one-shot backfill

### Backfill / forward-compat
- Migration script: `<file>` (or "no script — schema-additive")
- Old client reads new data: yes/no — how degraded
- Rollback: restore via `<backup>` / re-run reverse migration `<file>`

### User-visible behavior during migration
- … (downtime, progress UI, can app start before complete?)

## Performance Budget

Stage 3 Perf-Budget-Agent. Numbers, not "fast". If feature has no perceptible runtime cost: **"N/A — analysis-only / one-shot."**

| Path | Budget | Measured today | Source |
|---|---|---|---|
| <e.g. POST /api/duplicates/scan> | p95 ≤ 800ms / 50MB peak | … | `tests/perf/…` or "untested" |

### Worst-case scenario
- Input shape: <e.g. 50k tracks, 200 dupes>
- Expected impact: …
- Mitigation if exceeded: …

## API / UX Surface

Stage 3 Planner-Agent. What is added / changed at every layer the user / frontend touches.

### Backend (FastAPI)
- New routes: `<METHOD> <path>` — auth: `require_session`? rate-limited? lock?
- Changed routes: `<METHOD> <path>` — what changed in request/response shape

### Frontend (React)
- New components / hooks / IPC calls (axios + invoke):
- Changed components: …

### Tauri (Rust commands)
- New `#[tauri::command]`s: …
- Changed signatures: …

### CLI / sidecar logs
- New stdout markers (e.g. `LMS_TOKEN=`-style): …

## Telemetry

Stage 3 Planner-Agent. How we know it works after ship. ≤80 words. Otherwise: **"N/A — no runtime behavior to observe."**

- Log markers (`logger.info("op=… …")`): …
- Counters / timing: …
- Health-endpoint surface: …
- User-visible status (toast, statusline, dashboard tile): …

## Test Plan

Stage 3 Test-Plan-Agent. Concrete test cases, one row per. Must cover Threat Model + Migration + Perf budgets.

| ID | Layer | Test file | Case | Covers (Threat / OQ / Step) |
|---|---|---|---|---|
| T1 | py | `tests/test_<area>.py::test_<case>` | … | Threat T1 |
| T2 | rust | `src-tauri/src/audio/.../tests` | … | Step 3 |
| T3 | js | `frontend/src/**/*.test.js` | … | OQ 2 |
| T4 | integration | `tests/test_<integration>.py` | end-to-end happy path | full flow |
| T5 | perf | `tests/perf/<file>.py` (new) | p95 budget vs target | Perf table row N |

## Task Queue

<!--
Small, individually-committable implementation tasks. Written by research-plan (Stage 3),
approved by the user at the Approval Gate. research-implement works ONE task per branch:
routine/<slug>-task-<N>. 1 task = 1 feature = 1 PR. Tick - [x] when the PR is merged.
Keep tasks small — a task too big to review in one PR must be split.
Each task should map back to a Step in ## Implementation Plan and have ≥1 row in ## Test Plan.
-->

- [ ] <task — small, single-purpose, independently testable> — covers Step N, tests T<m>, T<n>

## Review

Stage 3 Reviewer-Agent (`review_`). Unchecked box or rework reason → `rework_`.

- [ ] Plan addresses all goals
- [ ] Plan matches `## Original Idea` — no scope-creep
- [ ] Open questions answered or deferred
- [ ] Prior Art referenced — no duplicated past work
- [ ] Threat Model present + each threat has a test (or N/A justified)
- [ ] Migration Path present + rollback documented (or N/A justified)
- [ ] Performance Budget set + worst-case scenario documented (or N/A justified)
- [ ] API / UX Surface enumerated for every layer touched
- [ ] Telemetry defined for shipped behavior (or N/A justified)
- [ ] Test Plan covers every Threat + every Step + every Perf row
- [ ] Task Queue items are small + independently committable + reference Steps + Tests
- [ ] Dependencies audited — new libs have Schicht-A entries
- [ ] Risk mitigations defined
- [ ] Rollback path clear
- [ ] Affected docs identified (`architecture.md`, `FILE_MAP.md`, indexes, `CHANGELOG.md`)

**Rework reasons:**
- …

## Approval Summary

Stage 3 Mockup+Summary-Agent (after Plan-Reviewer PASS). **Plain user-facing English — NOT Caveman.** This block is what the user reads to decide yes/no. ≤200 words. No `file:line` jargon — describe effects, not internals.

- **What it does:** 1–2 sentences, plain language. What the feature gives the user.
- **What you'll notice:** bullet list of user-visible effects (new button, faster scan, new export option, …).
- **Scope:** N files touched · N tasks · effort S/M/L · risk low/med/high.
- **Rollback:** one line — how it's undone if you dislike it after merge.
- **Mockup:** see `## Mockup` below.

## Mockup

Stage 3 Mockup+Summary-Agent. Adaptive to feature type — decide from `## API / UX Surface`:

- **UI feature** (has frontend components): write a self-contained static wireframe to `docs/research/mockups/<slug>.html` (inline CSS, no build step, no external assets — open in a browser locally). Fill the **UI** block below. Leave the **Backend** block empty/removed.
- **Backend / DSP / USB / DB feature** (no visible UI): fill the **Backend** block with a concrete example — sample API request/response, CLI/log output, or before→after data (metadata tags, USB tree, DB rows). Show the shape the user will actually see. Leave the **UI** block empty/removed.

### UI — mockup file
- `docs/research/mockups/<slug>.html` — <one-line layout + key-interaction description>

### Backend — concrete example
```text
<sample response / CLI output / before→after — the user-visible shape>
```

---

> ⛔ APPROVAL GATE — user `/approve` (→ `accepted_`) or `/reject "<reason>"` (→ `rework_`). The single sign-off: read `## Approval Summary` + `## Mockup`. After approval, nothing is re-researched.
> ↓ Stage 4 — `inprogress_`. `research-implement` builds each Task Queue item via 5 agents (Approach-Probe, Code, Standard-Review, Security-Review, Test-Coverage-Review, Doc-Sync) on a `routine/*` branch. You test + merge the branch yourself.

## PR Log

Stage 4. One row per task PR. `research-implement` appends; user notes merge after local testing.

| Task | Branch | PR | CI | Std Rev | Sec Rev | Test Cov | Doc Sync | Merged |
|---|---|---|---|---|---|---|---|---|
| … | `routine/<slug>-task-N` | #… | pass/fail | pass/fail | pass/fail | pass/fail | pass/fail | YYYY-MM-DD |

## Implementation Log

Stage 4 Code-Agent + Approach-Probe. Dated entries. What built / surprised / changed-from-plan.

### YYYY-MM-DD — Approach Probe (task N)
- Sketches considered: A (…), B (…), C (…)
- Selected: <letter> — why
- Rejected: … — why

### YYYY-MM-DD — Implementation
- Built: …
- Surprised: …
- Deviation from plan: …

---

## Decision / Outcome

Required by `archived/*`. Stage 4 Doc-Sync-Agent populates the checklist; user signs off after testing the branch locally + merging.

**Result**: implemented | superseded | abandoned
**Why**: …
**Rejected alternatives:**
- …

**Code references**: PR #…, commits …, files …

**Performance achieved** (vs `## Performance Budget`):
- <path> — measured p95 / peak — pass/fail

**Telemetry confirmed live**:
- <marker> visible in <logs / dashboard / health endpoint>

**Docs updated** (required for `implemented_`):
- [ ] `docs/architecture.md`
- [ ] `docs/FILE_MAP.md`
- [ ] `docs/backend-index.md` (if backend changed)
- [ ] `docs/frontend-index.md` (if frontend changed)
- [ ] `docs/rust-index.md` (if Rust/Tauri changed)
- [ ] `CHANGELOG.md` (if user-visible)

## Links

- Code: `app/soundcloud_api.py:1683` (sync engine), `app/artist_store/schema.py` (store), `app/genre_atlas.py:196` (genre suggestions), `app/live_database.py:937-1006` (smart-list read), `frontend/src/components/SoundCloudSyncView.jsx`
- External docs: https://github.com/soundcloud/api (OpenAPI `openapi/api.yaml`), https://developers.soundcloud.com/docs/api/rate-limits, https://github.com/scdl-org/scdl
- Related research: library-artist-hub, downloader-unified-multi-source, download-format-setting, soundcloud-persistent-login, external-track-match-unified-module
- Supersedes: none
- Superseded by: none
