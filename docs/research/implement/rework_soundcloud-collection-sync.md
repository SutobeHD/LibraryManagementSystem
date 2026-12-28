---
slug: soundcloud-collection-sync
title: SoundCloud Collection Sync — likes + playlists mirrored into Rekordbox, incremental download, genre/sub-genre routing into the Genres tree
owner: tb
created: 2026-09-15
last_updated: 2026-12-02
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
- 2026-11-30 — `research/exploring_` — explore phase 1 done (tiered codebase + web + synthesis × 17 OQs; drift re-scan vs `main` `b3eb82f`, artist hub merged since wave 1; master.db not read — deny-listed for agents, 4 empirical checks stay owner-run)
- 2026-12-02 — `research/exploring_` — explore phase 2: drift to `main` `2c7bec1` (PR #123 merged), 2 executed experiments (`catalogue.diff` on collection input, `genre_atlas` on SC genre + tags), web re-verified with URLs; Adversarial 9 concerns; Citation FAIL (round 1, web URLs) → PASS (round 2); Research-Verifier PASS
- 2026-12-02 — `research/evaluated_` — research verified (adversarial + citation PASS), recommendation written (Option A, 3 milestones)
- 2026-12-02 — `implement/draftplan_` — planning started; Implementation Plan + API / UX Surface + Telemetry (P), Threat Model (T), Migration Path (M), Performance Budget (B), Test Plan (X, 30 rows), Task Queue (16 tasks) written; refs pinned to `main` `2c7bec1`
- 2026-12-02 — `implement/draftplan_` — planner pass 2 (plan revision 2): Likes card reads one page + ledger total (no full walk per view load), SC rename keeps the mirror name, fresh library gets `SC_Likes`, Update job in the artist job store, dry run allowed with Rekordbox open, Update all by mode
- 2026-12-02 — `implement/review_` — plan complete (P + T + M + B + X + Q, revision 2), handed to the Plan-Reviewer
- 2026-12-02 — `implement/rework_` — Plan-Reviewer round 1 REWORK (11 reasons; unticked: goals, open questions, threat tests, migration + rollback, performance, API / UX, test plan, task sizing, risk mitigations): import finishes after `on_complete`, downloads hold the master.db job lock, no request pacing vs ~100 / min, cold-refresh + owned-map budgets unmeasured, `liked_at` released 2026-12-02, backfill not revertable from the UI, merge route + same-title mirrors = second writers
- 2026-12-26 — `research/exploring_` — codebase refresh against `origin/main` @ `ffcd4aa` (part 1 of Stage 2); run stopped early, open rest listed at the end of that finding
- 2026-12-28 — `research/evaluated_` — part 2: `Genres` tree + SC-origin tracks measured on a library copy, API limits re-read, OQs answered (owner taste as recommendation); OQ16 half open, OQ17 not measurable without an SC read. Recommendation = Option A
- 2026-12-28 — `research/evaluated_` — review corrections in place: `liked_at` exists on likes items (OQ6 re-derived), field list, 429 behaviour, unguarded download import, inputs of the genre control. Second version of this document found: pushed branch `docs/research-sc-collection-sync` holds the same slug as `implement/rework_` (see "Work of others"); which one continues = open decision
- 2026-12-28 — `implement/rework_` — joined: this plan (`docs/research-sc-collection-sync`, 2026-12-02) and the second research version (`docs/explore-soundcloud-collection-sync`, 2026-12-26 / 28) are one document again. Plan = backbone; findings of both kept, the newer measured ones win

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

- **Active — parent, this doc is its declared follow-up:** [inprogress_library-artist-hub](inprogress_library-artist-hub.md) — approved 2026-09-04. Ships the pieces this doc must **reuse, not rebuild**: sidecar store with a generic `collection_kind` (`collections` / `sync_state` / `projection` / `catalogue_cache` tables, Step 3), adopt-or-create + diff-in-place Rekordbox projection engine (Step 6), `_sc_get` hardening + shared paginator (T-12), per-collection mode Auto / Review / Off + Update button + idle background sync (T-17), the `remove_track_from_playlist` arity fix (T-1). Its Non-goal *"label / genre / setlist folder projection … follow-up doc"* is exactly this doc. **Boundary:** artist-hub = per-**artist** catalogue diff + merge; this doc = per-**collection** (playlist / likes) mirror + genre routing. **Dependency:** M1 T-1, T-3, T-7 and M2 T-12 land first; this doc adds kinds `playlist` + `likes` to the same store.
- **Active — sibling, absorbs the one-shot half:** [accepted_downloader-unified-multi-source](accepted_downloader-unified-multi-source.md) — Q5-b "playlist-batch download over a playlist URL" (one-shot, no state), D5 genre-sync canonical table + `genre_mappings` + novel-genre dialog (`app/downloader/genre_sync.py`, Phase 4), sub-genres kept in a separate `subgenres` column rather than the ID3 genre field, provenance URLs into `COMMENT` (D6). **Boundary:** it downloads a URL once; this doc keeps a collection in sync over time and routes `tag_list`, which D5 never sees. **Reuse:** D5 table as the genre half of the rule engine (OQ8); D6 comment format must coexist with routing chips (OQ7).
- **Active — tag-write path:** [inprogress_download-format-setting](inprogress_download-format-setting.md) — AIFF default + `-map_metadata 0` + mutagen overlay. Every field this doc writes into a file rides that path.
- **Active — soft prereq:** [evaluated_soundcloud-persistent-login](../research/evaluated_soundcloud-persistent-login.md) — unattended background sync dies on token expiry without silent refresh (same dependency artist-hub carries).
- **Active — shared matcher:** [inprogress_external-track-match-unified-module](inprogress_external-track-match-unified-module.md) — "do I already own this SC track?" must use it; the sync engine's private `SequenceMatcher ≥ 0.65` (`app/soundcloud_api.py:604-625`) is a third copy of the same rule.
- **Active — perf + lock constraints:** [drafting_performance-overhaul](../research/drafting_performance-overhaul.md) (no pagination, blocking jobs) and [inprogress_db-write-lock-retrofit](inprogress_db-write-lock-retrofit.md) (the `active_db` fallback branches at `app/soundcloud_api.py:719-720` and `app/soundcloud_downloader.py:1572-1576` are the pattern *not* to copy).
- **Shipped — hard constraint:** [implemented_security-api-auth-hardening](../archived/implemented_security-api-auth-hardening_2026-05-17.md) — every mutation route behind `require_session`; all SC routes already are (`docs/backend-index.md:128-149`).
- **In-code prior art — the feature is half-built:** `SoundCloudSyncEngine` (`app/soundcloud_api.py:588-800`) creates `SC_<title>` playlists in `sc_sync_folder_id` and adds fuzzy-matched local tracks; routes `POST /api/soundcloud/{sync,sync-all,preview-matches,merge,download-playlist}` (`app/main.py:4364-4509`, `:3990-4071`); UI `frontend/src/components/SoundCloudSyncView.jsx`; download-side dedup gate skips already-downloaded tracks **and still links them** to the `SC_` playlist (`app/soundcloud_downloader.py:1089-1151`). What is missing = the whole "kept in sync" half: persisted collection state, automatic re-run, likes beyond 500, removal handling, genre/tag routing (`tag_list` dropped at `app/soundcloud_api.py:347-356`), user-tree placement (`SC_` prefix, name-only lookup `:634-637`). **Absorb, never run beside it** — two writers per SC playlist is the artist-hub double-writer risk again.
- **In-code prior art — taxonomy already exists twice:** chip vocabulary Genre / Subgenre / Components / Type hard-coded in `frontend/src/components/RankingView.jsx:9-14`, written into the free-text `Comment` (`:483-495`); live mode already **parses + evaluates** Rekordbox smart-list rules (`app/live_database.py:406-461`, `:785-917`). The user's `Genres` tree (screenshot 2026-09-15: `Raw / 4-5 / 130·140·150·160`, `Hypnotic`, `Clean Beat`, `Techno`, … as smart lists) is therefore readable by the app → the routing target can be **derived**, not typed.
- **External precedent:** `scdl` (github.com/scdl-org/scdl, GPL-2.0, maintenance inactive) — `-f` likes, `-p` playlists, `--download-archive` "skip already-downloaded", `--sync [file]` "compares an archive file to a playlist and downloads/removes any changed tracks" = the incremental-ledger idea in CLI form; writes Title/Artist/Album/Artwork tags only, no genre routing. Rekordbox itself streams SoundCloud Go+ playlists/likes in-app (streaming-only, no local files, no tag write) — cite in explore.
- **Shipped — genre resolver (added 2026-12-02, explore phase 2; missed in Stage 1):** registry `genre-atlas-hints` (`partial`, getestet 2026-11-07) — `app/genre_atlas.py`: explainable genre candidates from genre / tags / SC uploader scene / BPM + `library_spelling()` to the user's own Genre spelling; read-only today, registry todo "Vorschläge im Download-Manager zeigen". **Reuse:** resolver step of the routing (OQ8) instead of a new vocabulary; D5 `genre_sync` stays unmerged.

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
- **Legal / ToU:** own-account likes + playlists = legitimately accessible User Content; persistent local audio = the risk the single-track downloader already accepts (module docstring LEGAL BOUNDARIES, `app/soundcloud_downloader.py`); `access == playable` only; no cross-user aggregation; per-run call cap + `aggressive_mode` not inherited (artist-hub T6).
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

### 2026-11-30 — explore phase 1: drift re-scan + per-OQ research (codebase vs `main` `b3eb82f`, web)

**Drift since wave 1** — artist hub M1–M5 landed on `main` (registry `artist-hub`: code on `main` since `9809a7d`). Several `## Constraints` lines are stale; current truth:
- `@lru_cache` gone — no response cache in the client (`app/soundcloud_api.py:17-25`); no-op `.cache_clear()` shim (`:733-742`) still called by `/api/soundcloud/playlists` (`app/main.py:7056-7057`).
- `get_likes` now `/users/{urn}/likes/tracks` + `linked_partitioning` through the shared `_sc_paginate` (`app/soundcloud_api.py:950-993`, walk `:637-720`); still `max_tracks=500` (`:952`); `track_count` = loaded count (`:985`; registry todo `docs/features/soundcloud.toml:72`).
- O(N·M) scan fixed: `_LocalTrackIndex` bit-parallel LCS bound, same answers as brute force, built once per engine (`app/soundcloud_api.py:1707-1859`, `:1879-1896`). Threshold still 0.65 (`:1674`).
- `remove_track_from_playlist` fixed (row-id delete, `app/live_database.py:1793-1812`); `reorder_playlist_track` exists (`:1881`).
- Sidecar exists: `app/artist_store/schema.py` v3 (`:43`), generic `kind` (`:11-13`).
- MyTag: rbox 0.1.7 has **no** writer, measured 2026-11-28 (`app/live_database.py:1533-1535`).
- Smart-list evaluator rewritten 2026-11-28 to Rekordbox operator codes (`app/live_database.py:946-1052`); 38/38 owner lists match an independent count (`docs/features/library.toml:109`).

#### OQ1 + OQ6 + OQ15 — listing endpoints, change detection, field matrix
- **Codebase:** playlists via `/users/{urn}/playlists` (`app/soundcloud_api.py:912`); returned dict drops `last_modified` / `urn` (`:927-938`). Full track list = ONE `GET /playlists/{id}?representation=full` (`:1003-1008`), no pagination. `_normalize_track` keeps 8 keys, drops `genre` / `tag_list` / `access` / `isrc` / `label_name` (`:832-841`); artist-hub `normalize_catalogue_track` keeps them all (`:1075-1118`, contract `SC_TRACK_FIELDS` `:236-253`). Downloader still calls v2 `/tracks/{id}` per download for tags (`app/soundcloud_downloader.py:899-939`). Owner account: 106 playlists in 2 pages, likes cut at 500 in 3 pages (`docs/features/soundcloud.toml:73`).
- **Web (OpenAPI `openapi/api.yaml`):** `/me/likes/tracks` `limit` ≤ 200 (default 50), `access` default `playable,preview,blocked`, items = bare Track (no like timestamp), not deprecated. `/users/{urn}/likes/tracks` `access` default `playable,preview`. `/me/likes/playlists` exists (`limit`, `linked_partitioning`). `/playlists/{urn}` returns `tracks` inline, no `next_href`; `/playlists/{urn}/tracks` paginates via `linked_partitioning`. Public Track: `genre`, `tag_list`, `bpm`, `key_signature`, `label_name`, `isrc`, `release_year/month/day`, `metadata_artist`, `access` (`playable|preview|blocked`), `urn`; no `publisher_metadata`. Playlist: `last_modified`, `track_count`, `playlist_type`. Likes order: undocumented (API guide). Playlists capped at 500 tracks; older larger ones were split into private `… - part X` lists (Help Center "Playlist Limits", search snippet only).
- **Web (rate limits, fetched 2026-11-30):** limits per `client_id`; ~100 req/min shared budget; **listing likes 500 / 24 h**; streams 1,500 / 24 h; `/download` 10 / min; 429 body no longer carries `errors[].meta.reset_time`, `X-Ratelimit-Reset` header is authoritative, `Retry-After` when present. SC's own LLM-context page still says 15,000 streams / 24 h and "no global aggregate limit" → SC docs contradict each other.
- **Synthesis:** OQ15 field matrix — the public listing carries everything routing needs (`genre`, `tag_list`, `bpm`, `isrc`, `label_name`, `access`, `release_*`); v2 only for `publisher_metadata` (album / release title) + transcodings, per download. Listing pass normalises through `normalize_catalogue_track`. OQ6 change detection — playlists: `last_modified` + `track_count` short-circuit, re-fetch tracks only for changed playlists (1 call each, ≤ 500 inline); likes: no `last_modified`, order unproven → full walk (3,000 likes = 15 calls) inside the 500 / 24 h likes cap; newest-first early stop only after an owner probe proves the order. `_rate_limit_wait` reads `Retry-After` + body only, never `X-Ratelimit-*` (`app/soundcloud_api.py:431-466`) → a 24 h window looks like a 3-retry blind backoff, then `RateLimitError`; a background job must read `X-Ratelimit-Remaining/Reset` and stop, not sleep. OQ1 — liked playlists reachable (`/me/likes/playlists`); reposts stay out (Non-goal); taste call → Approval Summary.
- **Confidence:** high (codebase); medium (web — two SC pages disagree on limits, likes order untested).

#### OQ2 + OQ3 + OQ4 + OQ5 — store, placement, Likes shape, removal
- **Codebase:** `collections.kind` generic (`app/artist_store/schema.py:135-144`); id = sha256(kind + folded **name**) (`:96-111`) → an SC playlist rename would fork a name-keyed id. `links(collection_id, provider, remote_id)` (`:152-159`) + `collection_for_remote()` (`:589`) = URN lookup. `track_identity(collection_id, sc_urn, first_seen, last_seen, …)` (`:207-223`) = per-collection membership precedent; migrations additive only (`:282-287`). `_KIND_PREFIX` has no playlist / likes; fallback `kind[:1]` (`:111`) gives `likes` the label prefix `l_`. Projection: one **root** folder per kind by name (`app/artist_store/projection.py:42-47`, `_resolve_folder` `:239-297`, `create_folder(name, "ROOT")` `:289`); stored id first (`:247-262`); `_diff` removes non-desired + duplicate rows, ignores order (`:182-198`); membership hard-wired to `attribution.membership` (`:171-179`); refuses without `masterPlaylists6.xml` (`:117-138`); Rekordbox guard (`:79-101`). `FOLDER_NAMES["genre"] = "Genres"` (`:45`) = the owner's own `Genres` folder name → a genre-kind projection would adopt it by name and `_diff` would strip user-added tracks. Registry: `UNIQUE(sc_track_id)` + one `sc_playlist_title` (`app/download_registry.py:81`, `:94`); bulk `local_track_ids()` (`:172-201`). Live mode has no content delete at all (`app/live_database.py:1289-1297`).
- **Web:** scdl `--sync` archive diff = precedent (wave 1). No primary source on folder naming — owner taste.
- **Synthesis:** OQ4 → schema step v3 → v4: `collection_members(collection_id, sc_urn, position, first_seen, last_seen, removed_at, local_track_id, access)` PK `(collection_id, sc_urn)`; collection id from the SC **URN** (`collection_id_for(urn, kind)`), title kept in `canonical_name`, refreshed per sync; explicit prefixes `playlist → p`, `likes → k`; registry stays the download ledger. OQ2 / OQ3 → projection needs a parent **folder id** (not a root name) + a membership provider per kind (refactor of `projection.sync()`); default parent = the existing `sc_sync_folder_id` picker (`app/main.py:7007-7034`); existing `SC_<title>` playlists adopted by name once, then by id. OQ5 → removal = `_diff` drops the row from the mirror playlist only; files + library rows untouchable (no delete path); `removed_at` kept for a "removed on SoundCloud" list.
- **Confidence:** high (codebase); names / folder / Likes shape = owner taste.

#### OQ7 + OQ16 — sub-genre carrier, Rekordbox re-evaluation, USB carry
- **Codebase:** conditions copied from the owner's 38 intelligent lists (`tests/test_rekordbox_smart_list_rules.py:1-10`): `genre` contains / not contains / starts / ends (`:83-91`), `genre` is "" = 'Kein Genre' (`:105-107`), `bpm` ×100 ranges (`:94-98`), `rating` 4–5 (`:116`), `grouping` colour (`:117`), `myTag` contains (`:120-124`), `artist` is (`:78-80`); no `comments` condition among the copied ones. 2,579 / 5,042 tracks have no Genre (`docs/features/library.toml:109`); Label on 389 / 5,042 (`:126`). Writers: Genre via `update_content_genre` (`app/live_database.py:1387-1391`), Comment `commnt` (`:1349-1351`), batch all-or-nothing with restore (`:1418-1468`); MyTag unwritable (`:1533-1535`). App vocabulary: Ranking chips Genre > Sub-genre, written as comma tokens into Comment (`frontend/src/config/tagTaxonomy.js:1-14`, whole-token match `:55-56`). USB: genre table + track `genre_id` + comment string already in the PDB (`app/usb_pdb.py:500-513`, `:536`, `:625`) and OneLibrary (`app/usb_one_library.py:1035`, `:1069`) → no byte change; `usb_pdb.py` invariants untouched.
- **Web:** no Pioneer primary source on intelligent-list refresh found; the 7.2.18 manual PDF (cdn.rekordbox.com) is not text-extractable here (no PDF lib, no new deps). Pioneer forum (search snippet): Rekordbox stores only the criteria and evaluates on selection.
- **Synthesis:** carrier = **Genre field** for genre routing — the owner's lists key on it, it is writable, it reaches the stick. Sub-genre has no Rekordbox field; two writable carriers: (a) the Genre string itself (`Raw Techno` satisfies `genre contains Techno` and `starts with raw`), (b) a Comment chip token (app taxonomy). MyTag out (rbox 0.1.7). The exact rules of the `Genres` subtree were NOT read → owner-run dump stays; the seed must read rules at runtime (`_parse_smart_rules`, `app/live_database.py:907-929`). Static playlists under `Genres`: field writes cannot reach them → opt-in add-only membership rule or Non-goal. Re-evaluation: writes only run with Rekordbox closed (`_reject_while_rekordbox_runs`, `app/main.py:7143`); criteria-only storage makes field-driven membership plausible on next start — unverified → owner check on a copy.
- **Confidence:** medium (fixtures are a subset of the owner's rules; refresh unverified).

#### OQ8 + OQ9 + OQ10 + OQ13 + OQ17 — rule engine, novel terms, backfill, Album, corpus
- **Codebase:** downloader writes SC `genre` verbatim (`app/soundcloud_downloader.py:1024`), Comment = permalink (`:1026`), Album = `publisher_metadata.album_title` else playlist title (`:1012`); `tag_list` only carried by `normalize_catalogue_track` (`app/soundcloud_api.py:1109`), written nowhere. D5 `genre_sync` + `genre_mappings` exist only on the stale branch `claude/dreamy-taussig-5d11c4` (registry `unified-downloader` = `unmerged`; no `app/downloader/` on `main`). Five genre sites in flight (genre-normalization, ranking-genre-tree, genre-atlas, genre-definition-schema, unified-downloader) — registry note on `genre-normalization`: align before new genre work.
- **Web:** `tag_list` = space-separated, multi-word tags double-quoted (yt-dlp `_TAGS_RE = r'"([^"]+)"|([^ ]+)'` + test "tags with spaces (e.g. "Uplifting Trance")"); GET track responses drop machine tags since 2026-10-28 (API releases). `shlex.split` would choke on apostrophes → regex tokenizer.
- **Synthesis:** OQ8 → sibling sidecar table `routing_rules(source ∈ {genre, tag}, token_folded, target ∈ {genre, comment_token}, value, origin ∈ {seed, user}, enabled)`; D5 is not on `main`, nothing to reuse today. Seed from (i) the owner's `genre` / `comments` text conditions (runtime parse), (ii) the chip vocabulary (JS-only today → needs a backend copy), (iii) the user's existing Genre values. OQ9 → per-run Review queue for novel tokens, never a blocking dialog; Auto writes only rule-known values. OQ10 → backfill opt-in one-shot; 0 extra calls for tracks that sit in a synced collection (listing already carries genre + tag_list), else 1 public `/tracks/{urn}` call each. OQ13 → playlist-title Album fallback is arbitrary for a track in 3 playlists (first download wins) → drop it for collection downloads (Album only from `album_title`). OQ17 → corpus not measured (needs the live token; not used) → owner probe; the ≥ 90 % hit-rate metric is unproven.
- **Confidence:** medium.

#### OQ11 + OQ12 — matcher, job
- **Codebase:** sync engine = title / artist only, 0.65 + exact-title short-circuit (`app/soundcloud_api.py:1828-1859`), no duration / ISRC / registry check. Artist-hub `catalogue.diff` = registry-downloaded → ISRC → derivation gate + token overlap → fuzzy ≥ 0.90 (`app/artist_store/catalogue.py:709-769`, threshold `:102`). Open PR #123 (`fix/sc-sync-pc-test`) measured the 0.65 engine on 3 owner playlists — 2 / 47 false positives, recall 45 / 69 — and adds a 10 s duration veto + sync dedupe. Job: artist pass `run_sync` under one `CallBudget(60)` (`app/artist_store/sync.py:74`, `:599-705`), idle probes fail closed (`:304-338`), never downloads (`:25-29`, `:452-453`); scheduler loop + run lock (`app/main.py:3013`, `:3141-3173`). Budget is per pass, no daily cap (`docs/research/implement/inprogress_library-artist-hub.md:654`).
- **Synthesis:** OQ11 → one rule: `catalogue.diff` for "already owned"; the 0.65 engine survives only behind the legacy Inspector until absorbed. OQ12 → one scheduler, kind-aware pass: artist + collection kinds share run lock, idle signal, call budget and a new **daily** call ledger (`store_meta`), likes calls in their own 500 / 24 h bucket. Download policy differs: artist pass never downloads (owner ToU decision 2026-09-04); collection Auto would download new tracks — the Original Idea asks for it → owner decision at the gate.
- **Confidence:** high (codebase); PR #123 numbers from its test log (open PR).

**Still unverified (owner-run):** exact `Genres` subtree rules (OQ7 — master.db deny-listed for agents); likes order of `/me/likes/tracks` (OQ6); Rekordbox intelligent-list refresh after an rbox field write (OQ16); SC `genre` / `tag_list` distribution on the owner's likes (OQ17); which SC rate-limit page is live (read `X-Ratelimit-*` on one call).

### 2026-12-02 — explore phase 2: drift to `main` `2c7bec1` + PC-test facts (line refs for the plan)

- **Codebase (diff `b3eb82f..2c7bec1`):** PR #123 (`fix/sc-sync-pc-test`) merged — the 2026-11-30 OQ11 "open PR" is now `main`:
  - 10 s length veto `_LENGTH_TOLERANCE_S` (`app/soundcloud_api.py:1705`), `best_match(…, sc_seconds)`; unknown length never vetoes (`tests/test_sc_playlist_sync.py:98-103`).
  - find-or-create under `_FIND_OR_CREATE_LOCK` (`:1900`, `:1961-1969`); lookup still name-only over the whole tree (`:1974-1977`).
  - add loop adds repeat SC entries of one local track once, failed add = error (`:2053-2074`); `active_db` fallback still there (`:2062-2064`).
  - `/sync` runs the engine off the loop (`app/main.py:7200-7202`), `/sync-all` likewise (route `:7272`).
  - downloader re-link skips a track already in `SC_<title>` (`app/soundcloud_downloader.py:1727-1739`).
- **Refs @ `2c7bec1`** (`app/artist_store/*`, `app/live_database.py`, `app/download_registry.py`, `app/usb_*.py`, `app/genre_atlas.py` unchanged since `b3eb82f`): `SC_TRACK_FIELDS` `app/soundcloud_api.py:237`, `_rate_limit_wait` `:432`, `_sc_paginate` `:638`, `_normalize_track` `:809`, `get_playlists` `:898` (`/users/{urn}/playlists` `:913`), `get_likes` `:953` (`max_tracks=500`; title `❤️ Liked Tracks` `:985`), `representation=full` `:1004`, `normalize_catalogue_track` `:1076`. `app/main.py`: `download-playlist` `:6597`, SC `settings` `:7049` / `:7065`, `playlists` `:7075`, `sync` `:7174`, `preview-matches` `:7226`, `sync-all` `:7272`, `merge` `:7315`; artist `sync-mode` `:1525`, `_artist_job_lock` `:1552`, `projection/sync` `:1810`, `ARTIST_DOWNLOAD_MAX_TRACKS = 100` `:1891`, `_run_artist_download` `:2809` (sequential on purpose `:2823-2824`; no `sc_playlist_title` `:2870-2880`), `download-missing` `:2933`, poll 15 min `:3031`, run lock `:3035`, scheduler `:3163`, `_update_tracks_then_tags` `:3405`, `_is_rekordbox_running` `:6424`, `_reject_while_rekordbox_runs` `:6437`.
- **PC-test facts** (registry notes `sc-playlist-sync` + `sc-playlist-download`, `docs/features/soundcloud.toml` @ `2c7bec1`; real account, library copy 5,042 tracks, 2026-11-29/30):
  - owner library already holds `SC_❤️ Liked Tracks` (today's Likes mirror name) with one track 3×; sync never cleans old duplicates.
  - 0.65 engine, 3 playlists: 47 matches / 2 wrong; 22 of 24 misses were in the library → recall 65 %; label-style titles (`Artist - Title [KAT001]`, `(Free DL)`) = main loss.
  - `sync-all` ≈ 110 calls; creates `SC_<title>` even with 0 hits.
  - `download-playlist` re-downloads tracks the library already holds (registry-only dedup) → second library row; mirror order = download completion order; one thread per track, no cap (`app/soundcloud_downloader.py:1323`).
- **Synthesis:** Goal 2 owned-check needs the library match, not only the registry (duplicate rows proven). Collection downloads take the artist batch shape: sequential, cap 100, `allow_aggressive=False`, no `sc_playlist_title` → no legacy `SC_` auto-add beside the mirror, no playlist-title Album fallback (OQ13 solved by construction). Likes mirror = adopt `SC_❤️ Liked Tracks`.
- **Confidence:** high (diff read at `2c7bec1`; registry numbers measured by the PC test).

### 2026-12-02 — OQ11 deepened: `catalogue.diff` on collection-shaped input (executed)

- **Codebase:** `catalogue.diff` blocks candidates by uploader + first stem token (`app/artist_store/catalogue.py:590-641`), gates derivation + token overlap (`:682-706`), scores via `_pair_score` → `fuzzy_match_with_score` (`:665-679`), which returns 1.0 on an equal normalised title **without looking at the artist** (`app/external_track_match.py:363-364`). No length check in `diff` (`:709-769`). `is_playable` also requires `sharing == "public"` (`:494-505`) → a private track inside an own playlist reads "not playable".
- **Experiment** (`catalogue.diff` on `main` code; 7 local rows shaped like `tests/test_sc_playlist_sync.py:71-76` + the registry recall note; 6 SC rows; no DB, no network):

  | SC title (uploader, length) | owned as | verdict |
  |---|---|---|
  | `Hollow` (bsquared, 268 s) | P.E.A.R.L. `Hollow` (352 s), 1.0 | wrong member |
  | `Hollow` (unknown uploader, 199 s) | P.E.A.R.L. `Hollow`, 1.0 | **false owned** → never downloaded |
  | `ÆSIR` (Viruks) | `Viruks - ÆSIR`, 1.0 | right (0.65 engine needed length) |
  | `Krozt - Nachtfahrt [UNSR-033]` (label upload) | `Nachtfahrt` by `Krozt, UNSR-033`, 1.0 | right (0.65 engine misses) |
  | `Tunnel Vision (Free DL)` | right, 1.0 | right |
  | `Overdrive (Someone Remix)` | — | right (missing) |

- **Synthesis (refines 2026-11-30 OQ11):** `catalogue.diff` fixes PR #123's recall loss (label titles, `(Free DL)`), but its artist-blind exact-title path makes another artist's same-title track "owned" — fatal for Goal 2 (skips a track the user lacks). Collection rule: `catalogue.diff` + the 10 s length veto on every candidate incl. the exact-title path (opt-in parameter; artist hub unchanged) + `access == playable` without the public-sharing clause for own collections. Benchmark = PR #123's 71 hand-labelled SC tracks (owner corpus, not in repo) → owner-run.
- **Confidence:** high (executed against `main` code).

### 2026-12-02 — OQ8 + OQ9 deepened: `genre_atlas` as resolver for SC genre + `tag_list` (executed; supersedes the 2026-11-30 OQ8 line "D5 is not on `main`, nothing to reuse today")

- **Codebase:** missed in phase 1 — `app/genre_atlas.py` is on `main` (registry `genre-atlas-hints`, `docs/features/metadata.toml:143-155`): explainable `suggest(title, artist, genre, comment, label, soundcloud, bpm)` → ranked candidates with reasons (`app/genre_atlas.py:161-200`), SC uploader scenes (`:195-200`), canonical key shared with genre-normalization (`:52-62`), `library_spelling()` → the user's own Genre spelling (`:350-367`); routes `/api/genre-atlas/suggest` + `/api/track/{tid}/genre-suggestions` (`app/main.py:1242`, `:1273` @ `2c7bec1`); UI `frontend/src/components/GenreSuggestions.jsx`. Scenes know 25 of 1,601 library SC uploaders (`docs/features/metadata.toml:155`).
- **Experiment** (atlas snapshot 301 genres / 29 tags / 116 scenes; `tag_list` split with the yt-dlp regex, fed as `comment`; library spellings `Techno, Hard Techno, Raw Techno, Hypnotic Techno, Trance, Acid, Groove`):

  | SC genre + tags | top candidates → library spelling |
  |---|---|
  | `Hard Techno` + raw, industrial, "hard techno", schranz | Hard Techno 8.9 → `Hard Techno`; Schranz 4.9 → none |
  | `Techno` + "hypnotic techno", deep, hypnotic | Hypnotic Techno 5.0 → `Hypnotic Techno`; Techno 3.8 |
  | `Trance` + uplifting, psytrance | Trance Techno 3.1, Psytrance 2.5 — **`Trance` not in top 4** |
  | (empty) + "acid techno", 303, acid | Acid Techno 7.5 → `Acid` |
  | `Electronic` | Electronic 3.0 → none (novel) |

- **Synthesis (OQ8 / OQ9):** resolver order per track: (1) user rule table (incl. answered Review-queue terms) → (2) raw SC `genre` that already exists as a library spelling (canonical key) → (3) top atlas candidate with a `library_spelling` → (4) none → Genre untouched, term into a per-run Review queue (never a dialog; Auto never blocks). Step 2 before the atlas fixes the `Trance` miss. Only the user's existing spellings get written → no invented vocabulary (D5 rule). Sub-genre: atlas names are compound Genre strings (`Hypnotic Techno`, `Acid Techno`) → reach `genre contains Techno` lists; Comment chips stay opt-in (no `comments` condition among the copied rules, `tests/test_rekordbox_smart_list_rules.py:76-124`). Rule table shrinks to user overrides + queue answers.
- **Confidence:** medium-high (executed; 5-case sample; owner corpus OQ17 unmeasured).

### 2026-12-02 — OQ16 deepened: who re-evaluates intelligent lists after a Genre write

- **Codebase:** the app's own USB export evaluates intelligent lists at export time: live source calls `get_playlist_tracks(pid)` per playlist (`app/library_source.py:149-164`) → type `4` → `_get_smart_playlist_tracks(xml)` (`app/live_database.py:867-871`) over the in-memory rows (`:887-905`) that a Genre write updates in place (`:1387-1391`) → OneLibrary links type `1` + `4` playlists as plain track lists (`app/usb_one_library.py:2026-2030`). A routed Genre reaches the stick through the app's export with no Rekordbox restart.
- **Web:** Rekordbox refreshes intelligent playlists on launch and on manual refresh ([We Are Crossfader — five library management tips](https://wearecrossfader.co.uk/blog/five-library-management-tips-in-rekordbox), secondary). Rekordbox's own USB export writes intelligent lists as regular playlists (Pioneer community thread https://forums.pioneerdj.com/hc/es/community/posts/9974455744921/comments/9981789996697 — 403 to fetch, search snippet only). No Pioneer primary source found.
- **Synthesis:** app export = immediate; Rekordbox UI = next launch (writes only run with Rekordbox closed anyway, `app/main.py:6437` @ `2c7bec1`) → field-driven membership needs no refresh hook. Owner check on a library copy confirms the Rekordbox side.
- **Confidence:** high (app path); low-medium (Rekordbox side, secondary web).

### 2026-12-02 — OQ1 + OQ6 + OQ15 web re-verified with URLs (supersedes the 2026-11-30 OQ1+6+15 "Web" lines following citation failure: no URLs)

- **Web (fetched 2026-12-02):**
  - OpenAPI spec https://raw.githubusercontent.com/soundcloud/api/master/openapi/api.yaml — `/me/likes/tracks`: `limit` 1–200 (default 50), `access` default `playable,preview,blocked`, item = bare Track (no like timestamp), not deprecated; `/users/{user_urn}/likes/tracks`: `access` default `playable,preview`; `/me/likes/playlists` (`limit`, `linked_partitioning`); `/playlists/{urn}`: inline `tracks` (`show_tracks` default true), no `next_href`; `/playlists/{urn}/tracks`: paged (`linked_partitioning`, `access`, no `limit`). Track: `genre`, `tag_list`, `bpm`, `key_signature`, `label_name`, `isrc`, `release_year/month/day`, `metadata_artist`, `access` (`playable|preview|blocked`), `urn`; no `publisher_metadata`. Playlist: `last_modified`, `track_count`, `playlist_type`. Likes order: not stated.
  - API guide https://developers.soundcloud.com/docs/api/guide — collections 50 default / 200 max, `linked_partitioning` + `next_href`; likes listing + order not documented.
  - Rate limits https://developers.soundcloud.com/docs/api/rate-limits — per `client_id`; ~100 req/min shared; streams 1,500 / 24 h; search 3,000 / h; `/download` 10 / min; "liking, unliking, and listing likes" 500 requests / 24 h; `X-Ratelimit-Limit/Remaining/Reset` (reset = Unix seconds); 429 → `Retry-After` when present; `errors[].meta.reset_time` body no longer returned.
  - LLM context https://developers.soundcloud.com/docs/llm-context — "15,000 play-stream requests per 24h per `client_id`; no global aggregate limit currently enforced" → contradicts the rate-limits page.
  - API releases https://github.com/soundcloud/api/releases (2026-10-28) — "GET track responses no longer include machine tags in `tag_list`; only user-visible tags are returned."
  - Playlists capped at 500 tracks, older larger ones split — Help Center https://help.soundcloud.com/hc/en-us/articles/360005673974-Playlist-Limits (403 to fetch; search snippet only).
  - yt-dlp https://raw.githubusercontent.com/yt-dlp/yt-dlp/master/yt_dlp/extractor/soundcloud.py — `_TAGS_RE = re.compile(r'"([^"]+)"|([^ ]+)')`; set test expects tags `['Drum & Bass', 'Alternative', 'Ambient']` (the 2026-11-30 example "Uplifting Trance" is not in that file — corrected).
- **Synthesis (call budget):** the likes bucket counts requests: 3,000 likes = 15 calls per full walk. The artist pass polls every 15 min (`app/main.py:3031` @ `2c7bec1`); a likes walk per poll = 1,440 calls/day ≫ 500 → collection refresh needs its own minimum interval: 6 h (= artist `MIN_RESYNC_INTERVAL_S` = `CACHE_TTL_S`, `app/artist_store/sync.py:82`, `app/artist_store/catalogue.py:93`) → 4 walks = 60 calls/day for 3,000 likes. Playlists: 2 listing calls (106 playlists) + 1 per playlist whose `last_modified` / `track_count` changed; page `/playlists/{urn}/tracks` when the inline list is shorter than `track_count`. `_rate_limit_wait` never reads `X-Ratelimit-*` (`app/soundcloud_api.py:432-467` @ `2c7bec1`) → background stop rule: `Remaining == 0` → stop until `Reset`, record in a daily ledger.
- **Confidence:** high (spec + rate page fetched); medium (limits in practice — two SC pages disagree; owner probe reads live headers).

### 2026-12-02 — OQ7 + OQ17: owner-run (no new data; probe spec for the plan)

- master.db stays deny-listed for agents; agents do not use the SC token. Plan ships two read-only owner probes: (a) dump every node under the owner's `Genres` folder — smart vs static, each condition `PropertyName / Operator / ValueLeft` — through `_parse_smart_rules` (`app/live_database.py:907-929`) on a library copy; (b) owner-likes corpus: `genre` / `tag_list` top-50, % empty, % multi-word, live `X-Ratelimit-*` headers, first-page like order vs the SC web UI.
- Hint: the owner's reference stick holds genre id 1 = `Raw` (`app/usb_pdb.py:503-505`) → sub-genre words already live in the Genre field.
- **Confidence:** low until the probes run (carried as acknowledged risk).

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

Code = `origin/main` @ `f810c26d`. Data = read-only library copy, 5075 tracks. No SC call made.

**1. The `Genres` tree (OQ7)**
- 85 nodes: 45 static lists, 26 intelligent, 14 folders.
- Fields in the 26 rules: MyTag in 19, Genre 13, Rating 10, BPM 7, **Comment 0**. Comment 0 in all 38 intelligent lists of the library.
- 8 of 26 lists fill from Genre (+ BPM / Rating) alone; 2161 tracks today. 18 need a MyTag.
- rbox 0.1.7 has no MyTag writer (`app/live_database.py:1612-1614`). A writer is phase P4 of [own-rekordbox-db-layer](approvalgate_own-rekordbox-db-layer.md), not approved.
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
- → Order: exact library name → user alias → atlas. Alias map = the one of [metadata-genre-normalization](approvalgate_metadata-genre-normalization.md) (not approved). Atlas hits go to review, never straight into the field.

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

**Second version of this document — solved 2026-12-28:** both versions are joined here (`docs/research-sc-collection-sync` stays on origin as it is). Taken over from there and re-read: `liked_at`, `/download` 10 / min, `X-Ratelimit-*` stop, pacing, 6 h interval. Its plan-review reasons are answered in plan revision 3, with refs of today's `main`.

**Not checked:** SC `genre` / `tag_list` on the user's likes (OQ17: original values are not in the copy; needs an SC read with the user's login); real order of likes; whether `last_modified` moves on every track change; Rekordbox restart.
- **Confidence:** high for counts and code; medium for limits (docs, not measured); low for the genre hit rate.

## Adversarial Findings

### 2026-12-02

- **Weak assumption (Findings 2026-11-30 OQ11):** "one rule: `catalogue.diff`" — executed 2026-12-02: same title by another artist = owned; delta download then skips a track the user lacks. Length veto on the exact-title path required.
- **Failure mode (Findings 2026-11-30 OQ2-5):** name adoption inside the user's folder — a plain-titled mirror adopts a user-curated playlist of that name, `_diff` (`app/artist_store/projection.py:182-198`) strips the user's own rows. Adopt stored id or `SC_`-prefixed names only; remove only rows the ledger added.
- **Failure mode (Findings 2026-12-02 OQ1/6/15):** artist poll cadence on likes = 1,440 calls/day vs 500 / 24 h → day-long 429 for every SC feature incl. artist hub.
- **Weak assumption (Findings 2026-11-30 OQ7):** carrier = Genre rests on 38 copied fixture rules, not the `Genres` subtree; MyTag or static lists there → routing reaches 0 lists while tag writes "succeed".
- **Failure mode (Constraints "Data shape — genre"):** Genre writes on already-owned tracks clobber curated genres, move tracks between existing smart lists unnoticed.
- **Counter-example (Findings 2026-12-02 OQ8):** atlas ranks `Trance` below `Trance Techno` → atlas-first routing misfiles plain genres.
- **Failure mode (Findings 2026-12-02 drift):** collection downloads passing `sc_playlist_title` re-create `SC_<title>` by name beside the mirror → two writers.
- **Missing constraint (Constraints "Runtime"):** Rekordbox guard = process-name check, not a lock; background writes race a mid-run Rekordbox start.
- **Weak assumption (Findings 2026-11-30 OQ1+6+15):** `/playlists/{urn}` inline list complete up to 500 tracks — unverified.

### 2026-12-28
- **Failure mode:** fetch error or cut-off list read as "all removed" → mirror emptied. `get_full_playlist_tracks` returns `[]` on error today.
- **Failure mode:** user adds a track to the mirror by hand; removal takes it out. Only ledger entries may go.
- **Weak assumption:** SC `genre` is useful. Unmeasured; uploader text, maybe mostly empty.
- **Weak assumption:** `last_modified` moves on every change. Undocumented → periodic full compare.
- **Counter-example:** routing serves 8 of 26 lists. Users of the other 18 see no gain.
- **Dependency:** alias map and MyTag writer both wait for approval.
- **Scope risk:** three parallel branches change the same sync code. Start after they land.

## Citation Quality

### 2026-12-02 — FAIL (round 1)
- PASS: every `file:line` in the 2026-11-30 block re-read at `b3eb82f` (the commit it names), ~70 refs — symbol + behaviour match (e.g. `app/artist_store/projection.py:45` `"genre": "Genres"`, `app/soundcloud_api.py:952` `max_tracks=500`, `docs/features/library.toml:126` "389 von 5042", `app/artist_store/sync.py:452-453` `downloads_queued` always 0).
- NIT: `_KIND_PREFIX` dict is `app/artist_store/schema.py:72`; cited `:111` is its `kind[:1]` fallback — claim holds.
- FAIL: 2026-11-30 OQ1+6+15 / OQ7+16 / OQ8 web lines name pages without URLs (OpenAPI, API guide, rate limits, LLM context, API releases, Help Center, Pioneer forum); yt-dlp example "Uplifting Trance" not in the extractor.
- STALE: wave 1 (2026-09-15) refs pinned to that day's `main` (sync engine `app/soundcloud_api.py:588-800` is now `:1903+`); superseded by the 2026-11-30 drift block + 2026-12-02 refs @ `2c7bec1`; not load-bearing.
- Action: web lines re-researched → 2026-12-02 OQ1+6+15 block (supersedes; URLs fetched).

### 2026-12-02 — PASS (round 2)
- 2026-12-02 web block: 7 URLs fetched, each claim present on the page; Help Center + Pioneer thread answer 403 → marked snippet-only, not load-bearing.
- 2026-12-02 codebase blocks: refs @ `2c7bec1` read from `git archive origin/main`; unchanged files read in place; both experiments re-run clean.

---

> ↓ Stage 2 phase 2 (autonomous; no user gate) — `research-explore` deepens findings, runs Adversarial + Citation verifiers, then the Research-Verifier gates the whole body before Options-Synthesis advances the doc to `evaluated_`.

### 2026-12-28 — PASS
- PASS after correction: every `file:line` of the 2026-12-28 entry opened on `f810c26d`. First pass was wrong on the spec URL (said "no liked-at date", ISRC only in v2); spec, rate-limit page and release notes fetched again the same day, lines corrected.
- PASS with drift: 2026-12-26 entry; `app/main.py` lines moved by about +26 (now `:7729`, `:7826` for the guard).
- Outdated, kept as history: line numbers of 2026-09-15 in Constraints, Prior Art, wave 1.

---

> ↓ Stage 2 phase 2 (autonomous; no user gate) — `research-explore` deepens findings, runs Adversarial + Citation verifiers, then the Research-Verifier gates the whole body before Options-Synthesis advances the doc to `evaluated_`.

## Research Verification

### 2026-12-02 — PASS
- Coverage: 17 / 17 OQs carry ≥ 1 Finding. Resolved: OQ1-6, 8-15. Partly, with runtime fallback + owner probe: OQ7 (`Genres` subtree), OQ16 (Rekordbox side), OQ17 (corpus); likes order (OQ6) → full walk by default.
- Internal consistency: 2026-11-30 OQ8 "nothing to reuse" superseded (atlas); OQ11 refined by the executed false-owned case; drift to `2c7bec1` mapped.
- Citation quality: round 2 PASS.
- Adversarial (9): 7 resolved by Findings / defaults (length veto, `SC_`-only adoption + remove-only-ours, 6 h interval + daily ledger, fill-only-empty + undo log, library-first resolver order, no `sc_playlist_title`, paged playlist tracks); 2 carried as acknowledged risks with plan tests (`Genres` subtree carrier, Rekordbox mid-run race).

### 2026-12-28 — PASS
- Coverage: OQ1-10, 13, 15 → 2026-12-28; OQ11, 12, 14 → 2026-12-26. OQ16 half, OQ17 open: neither blocks the mirror, OQ17 blocks the genre phase only.
- Consistency: sub-genre goal is wider than what is writable → Options split mirror and genre. Rate limits in Constraints superseded.
- Citations: PASS after correction (spec: `liked_at`, `isrc`).
- OQ6: additions incremental with order check, removals by full walk. Order of likes stays open; the check makes it harmless.
- Adversarial: empty fetch, hand-added tracks = guards in Option A; genre value = dry-run report before any write; order = commit blocker.
- Same agent wrote and verified; a separate review then found the errors corrected above.

## Options Considered

### Option A — Collection kinds in the artist-hub store; legacy sync absorbed
- Sketch:
  - sidecar v4: `collection_members` ledger + `routing_rules` + `routing_queue`; URN-keyed ids; kinds `playlist` / `likes` / `liked_playlist`.
  - listing through `_sc_paginate` (likes uncapped, `last_modified` short-circuit, `X-Ratelimit` stop); owned = `catalogue.diff` + 10 s length veto.
  - projection made kind-aware: parent = `sc_sync_folder_id`, adopt stored id / `SC_` names only, remove only ledger rows.
  - Update = sequential capped downloads (artist batch shape) + projection; background refresh joins the artist scheduler.
  - routing at download: rules → library spelling → atlas → Review queue; writes to owned tracks undo-logged.
- Pros: one store, one scheduler, one job pattern (Goal 7); id-map survives renames; reuses shipped projection / catalogue / atlas / undo log; legacy `/sync` becomes a wrapper → one writer per SC playlist.
- Cons: largest change; projection refactor touches the shipped artist path (regression risk); false-owned unless the veto lands first (Adversarial 2026-12-02); adoption hijack if the name rule slips (Adversarial 2026-12-02); new daily call ledger (Adversarial 2026-12-02).
- Effort: L (16 PR-sized tasks).
- Risk: medium.
- Prior-art match: `library-artist-hub` (+ `genre-atlas-hints`).

### Option B — Harden the legacy `SoundCloudSyncEngine` in place
- Sketch:
  - membership table beside the download registry; likes uncapped.
  - remove-on-resync in `sync_playlist`; name-keyed `SC_` playlists stay.
  - routing inside `_apply_sc_metadata`; manual buttons only, no background.
- Pros: smallest diff to today's UI; no artist-hub coupling.
- Cons: second store + second sync pattern beside the artist hub (breaks Goal 7); name-keyed playlists fork on rename; 0.65 matcher keeps 65 % recall (Adversarial 2026-12-02 counter-example shows `catalogue.diff` is needed anyway); "kept in sync" stays manual; artist-poll budget clash unsolved (Adversarial 2026-12-02).
- Effort: M.
- Risk: medium (silent divergence).
- Prior-art match: novel (extends in-code prior art only).

### Option C — Option A split: mirror now, genre routing as its own follow-up doc
- Sketch:
  - ship A's mirror + delta download + background (tasks 1-10).
  - carve routing into a new `soundcloud-genre-routing` research doc.
- Pros: smaller first approval; routing waits for owner probes (OQ7 / OQ17) + genre-normalization alignment (five genre sites in flight).
- Cons: drops half the Original Idea ("Genre und Subgenre … automatisch") from this gate; second gate later; the carrier risk (Adversarial 2026-12-02) is only deferred.
- Effort: M now + M later.
- Risk: low-medium.
- Prior-art match: `library-artist-hub`.

### Option D — full routing incl. MyTag in one go
- Sketch: as A, plus MyTag write for the 18 tag lists.
- Pros: serves the whole idea.
- Cons: waits for the own DB layer, not approved (Adversarial 2026-12-28); new writer on `master.db`.
- Effort: XL
- Risk: high
- Prior-art match: own-rekordbox-db-layer

### Option E — stay manual
- Sketch: only land the three parallel branches; sync + download stay buttons.
- Pros: no new code here.
- Cons: no memory, no auto run, no removal, no genre; those branches still have to land (Adversarial 2026-12-28).
- Effort: S
- Risk: low
- Prior-art match: downloader-unified-multi-source

## Recommendation

**Option A**, three milestones: M1 mirror + delta download (tasks 1-9), M2 background refresh (10), M3 genre routing + backfill (11-15), docs (16). Blocks commit: length veto before any delta download; `SC_`-only adoption + remove-only-ours before the first projection; owner probes (`Genres` dump, corpus, live rate headers) before M3 goes live — routing ships with a runtime preview, so "lands in 0 lists" shows instead of hiding. Owner decisions at the gate: background downloads (default off), liked playlists (opt-in), removal (drop from mirror only), Genre fill (empty / raw-SC only). OQ map: 1, 6, 15 → web block; 2-5, 10, 13 → 2026-11-30 + drift block; 7, 16, 17 → owner probes; 8, 9 → atlas; 11 → diff experiment; 12, 14 → 2026-11-30 OQ11 + 12.

---

> ↓ Stage 3 — `implement/draftplan_`. `research-plan` fills Implementation Plan + Task Queue via 5 agents (Planner, Threat-Modeller, Migration, Perf-Budget, Test-Plan). Reviewer fills Review. On Review PASS, the Mockup+Summary-Agent fills `## Approval Summary` + `## Mockup`, then advances to `approvalgate_`.

## Implementation Plan

Option A (Recommendation). Line refs = `main` `2c7bec1`. Owner defaults (changeable at the gate): **D1** background never downloads / never writes `master.db` (opt-in switch); **D2** liked playlists listed, mode Off; **D3** mirrors live in the existing SC sync folder, keep the `SC_` prefix, adopt existing `SC_<title>` + `SC_❤️ Liked Tracks` (the owner's Likes mirror; a fresh library gets `SC_Likes`); **D4** removed on SC → dropped from the mirror only (rows the sync added; files + library rows stay); **D5** routed Genre only fills an empty Genre or replaces the untouched raw SC genre; **D6** no playlist-title Album fallback for collection downloads.

### Scope
- **In:**
  - collection kinds `playlist` (own), `likes`, `liked_playlist` (opt-in) in the artist-hub sidecar (`artists.db` v4).
  - listing: own playlists, all likes (no 500 cap), liked playlists; `last_modified` short-circuit; `X-Ratelimit-*` stop; daily call ledger.
  - ledger diff per collection (new / removed / kept, SC position) + owned check (`catalogue.diff` + 10 s length veto).
  - mirror playlists: adopt stored id → `SC_<title>` name once → create; remove only rows the sync added; new rows appended in SC order; no empty mirror.
  - **Update** (one collection / all): sequential capped downloads of missing playable tracks (artist batch shape) + mirror projection. Review mode = dry-run diff + confirm; Auto = direct.
  - per-collection mode Auto / Review / Off; idle background **refresh** (listing + ledger + badges).
  - genre routing for new downloads: rules → library spelling → genre atlas → Review queue; preview against the owner's lists under a chosen Genre folder; opt-in backfill (dry run, undo-logged).
  - absorb legacy: card **Sync** + **Download** → **Update**; `/sync`, `/sync-all`, `download-playlist` delegate → one writer per SC playlist.
  - two read-only owner probes (`scripts/dev/`).
- **Out:**
  - two-way sync; writing Rekordbox smart-list rules; MyTag writes (rbox 0.1.7 has none).
  - static playlists under `Genres` (preview flags them "not reachable by Genre"; adding to them = follow-up).
  - reposts, following feed, other users' collections beyond explicitly liked playlists.
  - Genre writes on tracks that did not come from SoundCloud; routing of already-owned matched tracks outside the opt-in backfill.
  - full mirror re-ordering (append-in-order only); deleting `SoundCloudSyncEngine` (Match Inspector + merge still use it).

### Step-by-step
1. **Owner probes** — `scripts/dev/genres_rules_dump.py` (library copy → every node under the folder named `Genres`: smart / static, conditions via `_parse_smart_rules`, `app/live_database.py:907-929`) + `scripts/dev/sc_collection_probe.py` (token from keyring, read-only GETs: likes corpus `genre` / `tag_list` top-50, % empty, % multi-word; live `X-Ratelimit-*`; first likes page order vs SC web). JSON + summary into `## Implementation Log`. M3 routing ships only after (1) ran once.
2. **Schema v4** (`app/artist_store/schema.py`): `SCHEMA_VERSION = 4`, additive `_MIGRATIONS[3]`; `_KIND_PREFIX` += `playlist: "p"`, `likes: "k"`, `liked_playlist: "q"` (never the label `l_`); `collection_id_for_remote(kind, key)` = sha256(kind + SC URN) — titles change, URNs don't; likes link key `soundcloud:users:<id>:likes` so `collection_for_remote` (`:589-599`) never sees two rows for one user URN. Tables:
   - `collection_members(collection_id, sc_urn, position, title, uploader, duration_ms, genre, tag_list, access, first_seen, last_seen, removed_at, local_track_id, projected)` PK `(collection_id, sc_urn)`.
   - `collection_listing(collection_id PK, remote_urn, last_modified, track_count, playlist_type, listed_at, truncated)`.
   - `routing_rules(id, source, token_key, target_genre, chips, origin, enabled, created_at)`; `routing_queue(token_key PK, raw, source, seen_count, example_sc_urn, first_seen, last_seen, resolved_at)`.
   - `call_ledger(day, bucket, calls)` PK `(day, bucket)`; buckets `general`, `likes`, `stream`.
3. **Listing client** (`app/soundcloud_api.py`): `list_own_playlists`, `list_likes` (`/me/likes/tracks`, `access=playable,preview,blocked`, uncapped), `list_liked_playlists` (`/me/likes/playlists`), `playlist_tracks(urn, expected)` (inline when `len == track_count`, else paged `/playlists/{urn}/tracks`); all via `_sc_paginate` (`:638`, foreign-`next_href` guard) + `normalize_catalogue_track` (`:1076`), all take a `CallBudget`; `_sc_get` / `_rate_limit_wait` (`:432`) read `X-Ratelimit-Remaining/Reset` → `RateLimitError(reset_at)` at `Remaining == 0` (no blind sleep). `/api/soundcloud/playlists` keeps one likes page as card preview and reports the true likes count from the ledger (last full walk) — a view load never walks all likes (likes bucket).
4. **Matcher veto** (`app/artist_store/catalogue.py`): `diff(…, length_tolerance_s=None, require_public=True)`; with a tolerance every candidate incl. the exact-title path is skipped when local `TotalTime` and SC `duration_ms` differ by more than it (unknown length never vetoes, PR #123 rule); `require_public=False` drops the `sharing == public` clause of `is_playable` (`:494-505`) for own collections. Artist-hub callers keep the defaults.
5. **Collection engine** (`app/artist_store/collections.py`, new): `register_from_listing()` (upsert collections + links by URN; mode default Review for own playlists + Likes, Off for liked playlists); `refresh(cid, token, budget)` (`last_modified` + `track_count` short-circuit → member diff → `removed_at` marks); `owned_map(cid, db)` = `catalogue.diff(local, members, length_tolerance_s=10, require_public=False, downloaded=download_registry.local_track_ids(...))`; report `{new, removed, owned, missing_playable, preview_only}`. Sidecar + HTTP only, never `master.db`.
6. **Kind-aware projection** (`app/artist_store/projection.py`): keep `sync()` for artists; add `sync_collections(db, collection_ids, parent_folder_id, dry_run)` reusing `_require_playlist_xml` (`:117-138`), `_guard_rekordbox` (`:97-101`), id-map (`schema.set_projection`). Adoption order: stored id → playlist named exactly `SC_<title>` (likes: `SC_❤️ Liked Tracks`, then `SC_Likes`; inside the parent first, else tree order; duplicates reported, never deleted) → create `SC_<title>` (likes: `SC_Likes`) in the parent. SC rename: id-map holds, mirror name unchanged, report says "renamed on SoundCloud". Desired = owned members in SC position. Remove = rows whose member is `projected` and now removed / not owned + surplus copies of a wanted track (self-heals the 3× Likes entry); rows the sync never added stay (reported "kept, not on SoundCloud"). No mirror for 0 owned tracks. Re-check Rekordbox before each collection's first write.
7. **Update job** (`app/main.py`): `POST /api/soundcloud/collections/{cid}/update` + `/update-all` (`dry_run` flag) → refresh → `missing_playable` downloaded one by one through `sc_downloader.download_track` (pattern `_run_artist_download`, `:2809-2880`: `allow_aggressive=False`, **no** `sc_playlist_title`, `on_complete` → `collection_members.local_track_id`), cap 100 / run → `sync_collections`. Job record in the existing `_artist_jobs` store via `_start_artist_job` (`:1637`), single-flight on `_artist_job_lock` (`:1552`) — no second job store; 409 when a job runs, or when Rekordbox runs (`_is_rekordbox_running`, `:6424`) and `dry_run` is false (a dry run writes nothing and is allowed, like artist projection); job status `GET /api/soundcloud/collections/jobs/{job_id}`. Registry ids = numeric part of the SC URN (`download_registry` keys).
8. **Collections routes + legacy absorption** (`app/main.py`): `GET /api/soundcloud/collections`, `POST /api/soundcloud/collections/refresh`, `POST /api/soundcloud/collections/{cid}/mode`; `/api/soundcloud/sync` (`:7174`) + `/sync-all` (`:7272`) delegate to `refresh` + `sync_collections` (owned only, no downloads), response keys kept (`added`, `matched`, `unmatched`, `already_synced`, `errors`); `download-playlist` (`:6597`) for a registered collection starts an Update job (response + `job_id`).
9. **Frontend M1** (`frontend/src/components/SoundCloudSyncView.jsx` + new `frontend/src/components/soundcloud/CollectionControls.jsx`, `collectionStatus.js`, `UpdateReviewModal.jsx`): card = mode select + status line (`+3 new · 1 removed · synced 2 h ago`) + **Update** (replaces Sync + Download) + Inspect; header **Update all** (replaces "Alle Synchronisieren"); Likes card true count; collapsed "Liked playlists" section; Review mode → dry run → modal (to download / already owned / removed) → confirm; Update all = Auto collections apply, Review collections listed in one confirm modal, Off skipped. axios via `api`; toasts; no `confirm()`.
10. **Background refresh** (`app/artist_store/collections.py`, `app/main.py` scheduler `:3163`, `app/services.py`, `frontend/src/components/settings/SettingsNetwork.jsx`): settings `sc_collection_background_sync` (off), `sc_collection_background_download` (off = D1); after the artist pass, under `_artist_sync_run_lock` (`:3035`) + idle probes, refresh collections whose mode ≠ Off and last refresh ≥ 6 h ago; daily ledger caps likes ≤ 450, general ≤ 2,000 calls; stop on `X-Ratelimit` / cap; with D1 on, Auto collections also run Update (≤ 25 downloads / pass, Rekordbox re-check). `GET /api/soundcloud/collections/sync/status`.
11. **Routing engine** (`app/sc_genre_routing.py`, new): tokenizer (yt-dlp `"…"|\S+` regex, NFKC, control chars stripped, token ≤ 64 chars, ≤ 30 tokens); resolver: user rule → raw SC genre as an existing library spelling (`genre_atlas.normalize_key`) → top `genre_atlas.suggest()` candidate with `library_spelling()` (`app/genre_atlas.py:161`, `:350-367`) → none = queue the terms; fill policy D5; optional Comment chips (`sc_routing_chips`, off): append comma tokens after the permalink, never remove text, Comment ≤ 512 chars. Returns `RoutingDecision(genre, chips, source, reason)`.
12. **Downloader hook** (`app/soundcloud_downloader.py`): `download_track(…, routing=None)` → `_apply_sc_metadata` (`:981`) writes `routing.genre` (+ chips) instead of the raw SC genre; Album only from `publisher_metadata.album_title` when no `sc_playlist_title` (true for collection downloads). Single-track path unchanged.
13. **Routing routes + preview** (`app/main.py`): `GET`/`PUT /api/soundcloud/routing/rules`, `GET /api/soundcloud/routing/queue`, `POST /api/soundcloud/routing/queue/resolve` (term → genre | ignore), `POST /api/soundcloud/routing/preview` (collection or SC URNs → routed genre + "lands in" names: owner lists under `sc_genre_folder_id`, evaluated with `_apply_smart_rules` on a copy of the row; static lists flagged; "0 lists" explicit); setting `sc_genre_folder_id` (default: the one folder named `Genres`).
14. **Frontend M3** (`frontend/src/components/soundcloud/GenreRoutingPanel.jsx`, new; opened from the SC view toolbar): Genre-folder picker, Review queue (term, seen, example, atlas suggestions, map / ignore), rules table, preview of the last Update (track → genre → lands in), backfill button (dry run → confirm).
15. **Backfill** (`app/sc_genre_routing.py` + `POST /api/soundcloud/routing/backfill`, `dry_run` default true): SC-origin library tracks (registry `local_track_id`) that sit in a registered collection → decision from ledger `genre` / `tag_list` (0 calls); others 1 public `/tracks/{urn}` call each, budgeted. Apply = `metadata_fixer.applier.apply_fixes` (journalled; `revert_run` undoes) + file tags per `write_tags_to_files`; 409 while Rekordbox runs.
16. **Doc sync**: `docs/backend-index.md`, `docs/frontend-index.md`, `docs/FILE_MAP.md`, `python scripts/regen_maps.py`, `docs/architecture.md` (collection-sync flow), `CHANGELOG.md`, registry `sc-collection-sync` (paths, status) + `sc-playlist-sync` note.

### Files touched
Path + role (read / edit / new):
- `app/artist_store/schema.py` — edit — v4 tables, kind prefixes, URN ids, ledger helpers.
- `app/artist_store/collections.py` — new — listing → ledger diff → owned map; background pass.
- `app/artist_store/catalogue.py` — edit — opt-in length veto + public-sharing switch in `diff`.
- `app/artist_store/projection.py` — edit — `sync_collections` (parent folder, adoption, remove-only-ours).
- `app/soundcloud_api.py` — edit — listing helpers, `X-Ratelimit-*`, uncapped likes.
- `app/soundcloud_downloader.py` — edit — `routing` param into `_apply_sc_metadata`.
- `app/sc_genre_routing.py` — new — tokenizer, resolver, fill policy, preview, backfill.
- `app/main.py` — edit (hub, additive) — collection + routing routes, scheduler hook, legacy delegation.
- `app/services.py` — edit (hub, 4 setting defaults) — `sc_genre_folder_id`, `sc_collection_background_sync`, `sc_collection_background_download`, `sc_routing_chips`.
- `frontend/src/components/SoundCloudSyncView.jsx` — edit — cards, header, liked section, panel mount.
- `frontend/src/components/soundcloud/CollectionControls.jsx`, `collectionStatus.js`, `UpdateReviewModal.jsx`, `GenreRoutingPanel.jsx` — new — keep the view file from growing.
- `frontend/src/components/settings/SettingsNetwork.jsx` — edit — two toggles under "SoundCloud Sync".
- `scripts/dev/genres_rules_dump.py`, `scripts/dev/sc_collection_probe.py` — new — owner probes.
- `tests/test_sc_collections.py`, `tests/test_sc_collection_projection.py`, `tests/test_sc_collection_routes.py`, `tests/test_sc_collection_background.py`, `tests/test_sc_genre_routing.py`, `frontend/src/components/soundcloud/collectionStatus.test.js` — new.
- `tests/test_artist_store_schema.py`, `tests/test_artist_catalogue.py`, `tests/test_artist_projection.py`, `tests/test_soundcloud_api.py`, `tests/test_sc_playlist_sync.py` — edit.
- docs: `docs/backend-index.md`, `docs/frontend-index.md`, `docs/FILE_MAP.md`, `docs/MAP.md`, `docs/MAP_L2.md`, `docs/architecture.md`, `CHANGELOG.md`, `docs/features/soundcloud.toml` — edit.
- read only: `app/genre_atlas.py`, `app/metadata_fixer/applier.py`, `app/download_registry.py`, `app/live_database.py`, `app/external_track_match.py`. **Not touched:** `app/usb_pdb.py`, `app/usb_one_library.py` (genre + comment already exported; no byte change), `requirements.txt`, `package.json`.

### Testing
High-level (see `## Test Plan` for concrete rows):
- unit per module against fakes (fake SC pager, fake `db` facade, fake downloader); no network, no real `master.db`.
- route tests via `httpx.ASGITransport` (auth 401, 409 guards, job lifecycle).
- executed experiment cases (2026-12-02 Findings) become regression rows (veto, resolver order).
- perf rows on synthetic 5,042 × 3,000 data (`slow` marker).
- frontend node:test for the status formatter + Browser-pane e2e on `npm run dev:full` against a library copy.
- owner-run: probes, Rekordbox refresh check, one real Update on a library copy.

### Risks & rollback
- Projection refactor regresses the artist path → artist tests rerun unchanged, report keys identical (TP-28).
- False owned → veto lands (T-4) before the engine uses `diff` (T-5).
- SC 429 lockout → 6 h interval + ledger caps + header stop; background off by default.
- Curated Genre clobbered → fill policy D5; backfill journalled + revertable.
- Rekordbox opened mid-run → per-collection re-check, abort report; rbox commits per call (no half-written row).
- Rollback: background switches off (default) → revert the task PRs; v4 tables stay inert (v3 code leaves a newer DB alone, `app/artist_store/schema.py:290-297`); mirror playlists stay ordinary Rekordbox playlists (delete in Rekordbox if unwanted); backfill runs revert via `revert_run`.

## Threat Model

### Assets
- SC OAuth token (keyring) + session token; account standing with SoundCloud (rate limits, ToU).
- `master.db` integrity; the user's own playlists + curated Genre values.
- audio files (never deleted / overwritten) + download paths.
- `artists.db` sidecar (modes, ledger, routing rules).

### Trust boundaries
- SoundCloud JSON → backend: titles, `genre`, `tag_list`, `next_href`, permalinks are untrusted.
- UI → mutation routes: Bearer `require_session`.
- backend → `master.db`: Rekordbox may hold it; rbox enforces no playlist uniqueness.
- rule-table + queue answers (user strings) → Genre / Comment writes.

### Threats (STRIDE-light)
| ID | Threat | Mitigation in plan | Test covers |
|---|---|---|---|
| T1 | Info disclosure: off-domain `next_href` receives the OAuth header | every listing helper pages through `_sc_paginate` foreign-host guard (Step 3) | TP-03 |
| T2 | Tampering: SC `genre` / `tag_list` / title smuggles control chars, huge or comma-splitting strings into Genre / Comment | tokenizer sanitises + caps; only library spellings or rule targets get written (Step 11) | TP-17 |
| T3 | Tampering: write while Rekordbox holds `master.db` | 409 before a job; re-check per collection before its first write; abort report (Steps 6, 7, 10) | TP-10, TP-13 |
| T4 | Tampering: adoption takes over a user playlist; removal strips user rows | adopt stored id / exact `SC_` names only; remove only `projected` ledger rows (Step 6) | TP-08, TP-09 |
| T5 | Integrity: false "owned" → track never downloaded / wrong member | 10 s length veto on every candidate (Step 4) | TP-05 |
| T6 | DoS: background pass burns the likes bucket (500 / 24 h) → day-long 429 for every SC feature | 6 h interval, daily ledger caps, `X-Ratelimit` stop, background off by default (Steps 3, 10) | TP-04, TP-14 |
| T7 | Elevation: new mutation route without `require_session` | every new POST / PUT gated; route sweep test (Steps 7, 8, 13, 15) | TP-12 |
| T8 | Info disclosure: token or playlist `secret_token` URL in logs | `_log_url` redaction; markers carry ids + counts only (Telemetry) | TP-15 |
| T9 | Repudiation / data loss: Genre writes clobber curated values without undo | fill policy D5; backfill dry run first, journalled via metadata-fixer undo log (Steps 11, 15) | TP-18, TP-22 |
| T10 | Tampering: two writers per SC playlist (legacy `SC_` auto-add + mirror) | collection path never passes `sc_playlist_title`; legacy routes delegate (Steps 7, 8, 12) | TP-11, TP-16 |
| T11 | Tampering: path traversal via SC titles in file names | downloader path code untouched (`_build_save_path` + `validate_audio_path`) | TP-21 |

### Residual risk
- Rekordbox guard = process-name check, not a lock: Rekordbox opened between check and write still races; per-collection re-check narrows the window, rbox commits per call. SC's own pages disagree on limits — ledger caps are conservative, live headers win. Background downloads stay an owner opt-in (ToU).

## Migration Path

### Before → After
- Data shape today: `artists.db` v3 (artist kind only); `settings.json` SC keys `sc_sync_folder_id`, `sc_auth_mode`, `sc_download_format` (`app/services.py:875-877`); Rekordbox holds name-keyed `SC_<title>` playlists + `SC_❤️ Liked Tracks` (duplicates possible); `download_history` one row per `sc_track_id`.
- Data shape after: `artists.db` v4 = v3 + `collection_members`, `collection_listing`, `routing_rules`, `routing_queue`, `call_ledger`; `collections` rows of kinds `playlist` / `likes` / `liked_playlist` (`p_` / `k_` / `q_` ids); `settings.json` + `sc_genre_folder_id`, `sc_collection_background_sync` (false), `sc_collection_background_download` (false), `sc_routing_chips` (false); existing `SC_*` playlists adopted into `projection` (no rename, no re-create); `download_history` unchanged.
- Existing-data handling: in-place additive step `_MIGRATIONS[3]` on first open; collections registered lazily at the first listing refresh; legacy `SC_*` adopted at the first Update (dry run lists "adopted N").

### Backfill / forward-compat
- Migration script: none — schema-additive step in `app/artist_store/schema.py`.
- Old client reads new data: yes — v3 code meets a newer file, logs it and leaves it alone (`migrate()` guard, `app/artist_store/schema.py:290-297`); artist tables unchanged and every artist query filters by `kind` (`list_collections` / `list_favourites` default `artist`, `:438-444`, `:708`) → artist hub unaffected, collection rows ignored.
- Rollback: revert the task PRs; v4 tables stay inert (or `DROP TABLE` the five new tables — artist data untouched; never `rm artists.db`, it holds artist favourites). Mirror playlists remain ordinary Rekordbox playlists. Genre: backfill runs → `revert_run`; routed Genre on new downloads is per-file and visible in the Update report.

### User-visible behavior during migration
- No downtime: five `CREATE TABLE IF NOT EXISTS` at first open. SC view shows every collection as "not synced yet", mode Review (liked playlists Off); first Update reports adopted `SC_*` playlists. USB export bytes unchanged (`app/usb_pdb.py` untouched).

## Performance Budget

| Path | Budget | Measured today | Source |
|---|---|---|---|
| Listing refresh, cold: 106 playlists + 3,000 likes | ≤ 20 SC calls, ≤ 20 s wall (0.3 s page sleep) | 106 playlists + 500 likes = 8 calls, 2.9-3.1 s | registry notes `sc-playlist-sync` / `sc-api-client` (PC test 2026-11-28/29); TP-03 |
| Listing refresh, warm (nothing changed) | ≤ 17 calls (2 playlist pages + 15 likes pages), 0 per-playlist calls | — | TP-07 |
| Ledger diff + owned map, 3,000 SC × 5,042 local | p95 ≤ 2 s, peak ≤ 150 MB | untested at this size (`_LocalIndex` caps 400 candidates / track) | TP-23 |
| Mirror projection, unchanged collection | 0 `master.db` writes, ≤ 200 ms | artist projection: 0 writes when unchanged | TP-09 |
| Update, 200-track playlist + 1 new track | exactly 1 download, ≤ 2 listing calls, 1 mirror add | today: re-lists, re-downloads library-owned tracks | TP-06 |
| Background pass | ≤ 60 calls / pass; likes ≤ 4 walks / day, hard cap 450 likes calls / day | artist pass 60 calls, no daily cap | TP-14 |
| Routing decision per track | p95 ≤ 5 ms (spellings + atlas cached per run) | untested | TP-19 |
| Routing preview, 100 tracks × 38 lists | ≤ 500 ms | evaluator 38 / 38 lists correct, time not recorded | TP-20 |
| Backfill dry run, 1,000 ledger tracks | ≤ 10 s, 0 SC calls | — | TP-22 |

### Worst-case scenario
- Input shape: first Update all — 3,000 likes (1,000+ not owned), 106 playlists, 5,042 local tracks.
- Expected impact: listing ≈ 20 calls; downloads capped at 100 / run, one at a time (download + analysis each), ≈ 2 SC calls per download → stream bucket (1,500 / 24 h) allows ≈ 7 runs / day; UI shows "100 of 1,203 downloaded — run Update again".
- Mitigation if exceeded: per-run cap + daily ledger stop + `X-Ratelimit` stop; report carries the remainder; owner may raise the cap in a later setting (not v1).

## API / UX Surface

### Backend (FastAPI)
- New `GET /api/soundcloud/collections` — read-only, no session (like `/api/artists/sync/status`) — collections + kind, title, mode, counts (new / removed / owned / missing), last refresh, last error, mirror id.
- New `POST /api/soundcloud/collections/refresh` — `require_session` — listing + ledger only (no downloads, no `master.db`); budgeted; 400 not connected, 429 with `reset_at`.
- New `POST /api/soundcloud/collections/{cid}/mode` — `require_session` — `{mode: auto|review|off}`.
- New `POST /api/soundcloud/collections/{cid}/update`, `POST /api/soundcloud/collections/update-all` — `require_session` — `{dry_run}` → job id; single-flight `_artist_job_lock`; 409 Rekordbox running / job running; cap 100 downloads.
- New `GET /api/soundcloud/collections/jobs/{job_id}` — job record (status, done / total, downloads, mirror adds / removes, errors).
- New `GET /api/soundcloud/collections/sync/status` — background: enabled, running, idle reason, last pass, calls today per bucket.
- New `GET /api/soundcloud/routing/rules`, `PUT /api/soundcloud/routing/rules` (`require_session`), `GET /api/soundcloud/routing/queue`, `POST /api/soundcloud/routing/queue/resolve` (`require_session`), `POST /api/soundcloud/routing/preview` (`require_session`, read-only compute), `POST /api/soundcloud/routing/backfill` (`require_session`, `dry_run` default true, 409 Rekordbox running).
- Changed `POST /api/soundcloud/sync`, `POST /api/soundcloud/sync-all` — delegate to the collection engine (owned tracks only); response keys kept + `collection_id`.
- Changed `POST /api/soundcloud/download-playlist` — registered collection → Update job, response + `job_id`; unregistered payload path unchanged.
- Changed `GET /api/soundcloud/playlists` — playlists + `urn`, `last_modified`, `collection_id`, `mode`; Likes `track_count` = true total.
- Changed `GET` / `PUT /api/soundcloud/settings` — + `sc_genre_folder_id`, `sc_collection_background_sync`, `sc_collection_background_download`, `sc_routing_chips`; PUT updates only the keys sent.

### Frontend (React)
- New `frontend/src/components/soundcloud/CollectionControls.jsx` — mode select + status line + Update button per card.
- New `frontend/src/components/soundcloud/collectionStatus.js` — pure status-line formatter (node:test).
- New `frontend/src/components/soundcloud/UpdateReviewModal.jsx` — Review-mode confirm: to download / already in library / removed on SoundCloud / genre per new track.
- New `frontend/src/components/soundcloud/GenreRoutingPanel.jsx` — Genre-folder picker, Review queue, rules, preview, backfill.
- Changed `frontend/src/components/SoundCloudSyncView.jsx` — header Update all + background badge; cards use CollectionControls (Sync + Download replaced by Update); Likes true count; collapsed "Liked playlists"; toolbar button "Genre routing" with queue count.
- Changed `frontend/src/components/settings/SettingsNetwork.jsx` — "SoundCloud Sync": "Keep collections up to date while idle", "Also download new tracks in the background (Auto collections)".
- IPC: axios `api` default export (existing pattern in the SC view); no new `invoke()`.

### Tauri (Rust commands)
- None — no Rust change.

### CLI / sidecar logs
- No new stdout markers. New log markers → `## Telemetry`.

## Telemetry

- Log markers:
  - `op=sc_collection_refresh cid=%s kind=%s new=%d removed=%d calls=%d short_circuit=%s`
  - `op=sc_collection_update cid=%s downloads=%d skipped=%d failed=%d added=%d removed=%d adopted=%s elapsed=%.1f`
  - `op=sc_collection_bg collections=%d calls=%d stop=%s`
  - `op=sc_rate_stop bucket=%s reset_at=%s`
  - `op=sc_genre_queue token=%s seen=%d`, `op=sc_genre_backfill run=%s planned=%d applied=%d dry_run=%s`
- Counters: per-run report (new / removed / downloads / mirror adds + removes / routed / queued); `call_ledger` per day + bucket.
- Health: `GET /api/soundcloud/collections/sync/status`.
- User-visible: card status line, Update toast ("3 downloaded · 1 removed"), background badge in the header, Review-queue count.
- Never logged: token, `secret_token` URLs (`_log_url`).

## Test Plan

| ID | Layer | Test file | Case | Covers (Threat / OQ / Step) |
|---|---|---|---|---|
| TP-01 | py | `tests/test_artist_store_schema.py::test_v3_to_v4_adds_collection_tables` | v3 file → v4: 5 tables present, artist rows + favourites untouched; newer-file guard still logs + leaves alone | Step 2, Migration |
| TP-02 | py | `tests/test_artist_store_schema.py::test_collection_ids_are_urn_keyed` | title rename keeps the id; prefixes `p_` / `k_` / `q_`, never `l_`; likes link key never collides with an artist bound to the same user URN | Step 2, OQ4 |
| TP-03 | py | `tests/test_soundcloud_api.py::test_collection_listing_walks_all_and_guards_next_href` | fake pager: 3,001 likes walked fully (no 500 cap), liked playlists listed, fields `genre / tag_list / access / isrc` kept; cold refresh 106 + 3,000 ≤ 20 calls; two listings = two HTTP walks (no cache); off-domain `next_href` stops without the OAuth header | Step 3, T1, OQ1, OQ6, OQ14, OQ15, Perf 1 |
| TP-04 | py | `tests/test_soundcloud_api.py::test_ratelimit_remaining_zero_raises_with_reset` | `X-Ratelimit-Remaining: 0` → `RateLimitError(reset_at)` without sleeping; ledger counts the call | Step 3, T6, OQ15 |
| TP-05 | py | `tests/test_artist_catalogue.py::test_collection_diff_length_veto` | the 6 executed cases (2026-12-02): `Hollow` 268 s → bsquared row; `Hollow` 199 s → missing; `ÆSIR`, label upload, `(Free DL)` owned; remix missing; defaults keep artist behaviour | Step 4, T5, OQ11 |
| TP-06 | integration | `tests/test_sc_collections.py::test_one_new_track_one_download` | 200-track playlist, 1 new SC track → exactly 1 download, ≤ 2 listing calls, mirror +1; 2nd run 0 downloads, 0 writes | Steps 5, 7, Goal 2, Perf 5 |
| TP-07 | py | `tests/test_sc_collections.py::test_short_circuit_and_removed_marks` | unchanged `last_modified` + `track_count` → 0 track calls; removed SC track → `removed_at`, library row + file untouched | Step 5, OQ5, OQ6, Perf 2 |
| TP-08 | py | `tests/test_sc_collection_projection.py::test_adoption_stored_id_then_sc_name_only` | user playlist `Underground` never adopted; `SC_Underground` adopted; Likes adopts `SC_❤️ Liked Tracks`; new mirror created under `sc_sync_folder_id`; 0 owned → no mirror | Step 6, T4, OQ2, OQ3 |
| TP-09 | py | `tests/test_sc_collection_projection.py::test_removes_only_ledger_rows_idempotent` | user-added row survives; removed-on-SC row dropped; 3× duplicate → 1; new rows in SC order; unchanged 2nd run = 0 writes, ≤ 200 ms | Step 6, T4, OQ5, Perf 4 |
| TP-10 | py | `tests/test_sc_collection_projection.py::test_rekordbox_running_aborts_before_first_write` | guard true at collection 2 → collection 1 written, 2 not, report `aborted` | Step 6, T3 |
| TP-11 | integration | `tests/test_sc_collection_routes.py::test_update_downloads_sequentially_without_playlist_title` | fake downloader: one at a time, cap 100, `allow_aggressive=False`, `sc_playlist_title=None`, `routing` passed; `on_complete` → member `local_track_id` → mirror add | Step 7, T10, OQ13 |
| TP-12 | py | `tests/test_sc_collection_routes.py::test_mutation_routes_require_session` | every new POST / PUT → 401 without Bearer | Steps 7, 8, 13, 15, T7 |
| TP-13 | py | `tests/test_sc_collection_routes.py::test_update_409_rekordbox_or_job_running` | both 409 paths; no job, no download | Step 7, T3 |
| TP-14 | py | `tests/test_sc_collection_background.py::test_refresh_interval_ledger_and_no_downloads` | two passes < 6 h → 2nd 0 calls; likes cap 450 / day honoured; defaults → 0 downloads, 0 `master.db` writes; D1 on → Update for Auto only, ≤ 25 downloads | Step 10, T6, OQ12, Perf 6 |
| TP-15 | py | `tests/test_sc_collections.py::test_logs_never_carry_token_or_secret_token` | caplog over refresh + update + rate stop: no token, no `secret_token` | Telemetry, T8 |
| TP-16 | py | `tests/test_sc_playlist_sync.py::test_legacy_sync_delegates_to_collection_engine` | `/sync` + `/sync-all` keep response keys; no name-keyed `SC_` create beside the mirror | Step 8, T10, Goal 7 |
| TP-17 | py | `tests/test_sc_genre_routing.py::test_tokenizer_sanitises_and_caps` | quoted multi-word, apostrophes, control chars stripped, 64-char token cap, 30-token cap | Step 11, T2, OQ8 |
| TP-18 | py | `tests/test_sc_genre_routing.py::test_resolver_order_and_fill_policy` | rule > library spelling (`Trance`) > atlas (`Hypnotic Techno`) > queue (`Electronic`); curated Genre never overwritten; untouched raw SC genre replaced; chips appended after the permalink only when on | Step 11, T9, OQ8, OQ9 |
| TP-19 | perf | `tests/test_sc_genre_routing.py::test_decision_latency_budget` | 1,000 decisions, p95 ≤ 5 ms | Perf 7 |
| TP-20 | py | `tests/test_sc_genre_routing.py::test_preview_lands_in_owner_lists` | fixture XML from `tests/test_rekordbox_smart_list_rules.py` under a `Genres` folder: `Raw Techno` lands in contains-Techno + starts-raw lists; static list flagged; "0 lists" reported; 100 × 38 ≤ 500 ms | Step 13, OQ7, OQ16, Perf 8 |
| TP-21 | py | `tests/test_soundcloud_api.py::test_apply_sc_metadata_routing_and_album` + rerun `tests/test_soundcloud_downloader_security.py` | routed Genre in tags; permalink Comment kept; Album only from `album_title`; path security unchanged | Step 12, T11, OQ13 |
| TP-22 | py | `tests/test_sc_genre_routing.py::test_backfill_dry_run_apply_revert` | dry run 0 writes, 0 SC calls for ledger tracks; apply journals; `revert_run` restores; 409 Rekordbox running; 1,000 tracks ≤ 10 s | Step 15, T9, OQ10, Perf 9 |
| TP-23 | perf | `tests/test_sc_collections.py::test_owned_map_perf_3000_by_5042` (`slow`) | synthetic library: p95 ≤ 2 s, peak ≤ 150 MB (tracemalloc) | Step 5, Perf 3 |
| TP-24 | js | `frontend/src/components/soundcloud/collectionStatus.test.js` | status strings: new / removed / never synced / error / review pending / rate-limited until | Steps 9, 14 |
| TP-25 | e2e | Browser pane on `npm run dev:full`, library copy | cards: mode + status; Update on a playlist with 1 new like → 1 download, mirror +1; Review modal; routing panel queue + preview; Settings toggles; 0 console errors | Steps 9, 14, Goal 1-2 metrics |
| TP-26 | owner-run | `scripts/dev/genres_rules_dump.py`, `scripts/dev/sc_collection_probe.py` | dump + corpus + live headers + like order recorded; routing hit rate on 100 owner likes (Goal 5: ≥ 90 % in an intended list) | Step 1, OQ6, OQ7, OQ17 |
| TP-27 | owner-run | library copy + Rekordbox | after an Update with routing: Rekordbox restart → routed tracks in the Genres lists; app USB export of a Genres list contains them | OQ16 |
| TP-28 | py | rerun `tests/test_artist_projection.py` + `tests/test_artist_store_schema.py::test_v4_file_keeps_artist_paths` | artist projection behaviour + report keys unchanged; artist queries ignore collection kinds | Step 6, Migration forward-compat |
| TP-29 | py | `tests/test_sc_collection_routes.py::test_routes_smoke` | GET collections, mode POST, refresh, jobs GET, sync status, rules GET / PUT, queue GET / resolve, preview, settings GET / PUT new keys (partial PUT keeps others) | Steps 8, 10, 13, API surface |
| TP-30 | ci | `python scripts/regen_maps.py --check`, `python scripts/feature_map.py --check` | maps + registry in sync after doc sync | Step 16 |

## Task Queue

<!--
Small, individually-committable implementation tasks. Written by research-plan (Stage 3),
approved by the user at the Approval Gate. research-implement works ONE task per branch:
routine/<slug>-task-<N>. 1 task = 1 feature = 1 PR. Tick - [x] when the PR is merged.
Keep tasks small — a task too big to review in one PR must be split.
Each task should map back to a Step in ## Implementation Plan and have ≥1 row in ## Test Plan.
-->

**M1 — mirror + delta download**
- [ ] **T-1:** owner probes `scripts/dev/genres_rules_dump.py` + `scripts/dev/sc_collection_probe.py` (read-only; owner runs once, results into `## Implementation Log`) — Step 1 — TP-26
- [ ] **T-2:** `artists.db` v4: collection tables, URN-keyed ids, kind prefixes, likes link key, call ledger — Step 2 — TP-01, TP-02, TP-28 (schema half)
- [ ] **T-3:** SC listing helpers (own playlists, uncapped likes, liked playlists, paged playlist tracks) + `X-Ratelimit-*` stop — Step 3 — TP-03, TP-04
- [ ] **T-4:** `catalogue.diff` opt-in length veto + public-sharing switch — Step 4 — TP-05
- [ ] **T-5:** collection engine: register, refresh, ledger diff, owned map — Step 5 — TP-06 (engine half), TP-07, TP-15, TP-23
- [ ] **T-6:** kind-aware projection `sync_collections`: parent folder, `SC_`-only adoption, remove-only-ours, SC order — Step 6 — TP-08, TP-09, TP-10, TP-28
- [ ] **T-7:** Update job + routes (one / all / job status), sequential capped downloads — Step 7 — TP-06, TP-11, TP-12, TP-13
- [ ] **T-8:** collections list / refresh / mode routes; legacy `/sync`, `/sync-all`, `download-playlist` delegate; true likes count — Step 8 — TP-16, TP-29 (collections half)
- [ ] **T-9:** frontend M1: CollectionControls, status formatter, Update all, liked-playlists section, Review modal — Step 9 — TP-24, TP-25 (M1 half)

**M2 — background refresh**
- [ ] **T-10:** background collection pass (6 h interval, daily ledger, header stop, D1 switch) + status route + Settings toggles — Step 10 — TP-14, TP-29 (status half)

**M3 — genre routing**
- [ ] **T-11:** routing engine: tokenizer, resolver (rules → spelling → atlas → queue), fill policy, chips — Step 11 — TP-17, TP-18, TP-19
- [ ] **T-12:** downloader `routing` hook; no playlist-title Album for collection downloads — Step 12 — TP-21
- [ ] **T-13:** routing routes: rules, queue, preview with Genre-folder evaluation, settings keys — Step 13 — TP-20, TP-29 (routing half)
- [ ] **T-14:** frontend M3: GenreRoutingPanel (folder picker, queue, rules, preview) — Step 14 — TP-24, TP-25 (M3 half)
- [ ] **T-15:** backfill: dry run, undo-logged apply, revert, panel button — Step 15 — TP-22
- [ ] **T-16:** doc sync (indexes, FILE_MAP, MAP regen, architecture flow, CHANGELOG, registry) — Step 16 — TP-30

Order: T-2 → T-3 / T-4 (parallel) → T-5 → T-6 → T-7 → T-8 → T-9 → T-10; T-11 → T-12 → T-13 → T-14 → T-15 after T-5; T-1 any time before T-13 goes live; T-16 last. TP-27 = owner check after T-12.

## Review

Stage 3 Reviewer-Agent (`review_`). Unchecked box or rework reason → `rework_`.

### 2026-12-02 — round 1 (plan revision 2) — REWORK
- [ ] Plan addresses all goals
- [x] Plan matches `## Original Idea` — no scope-creep
- [ ] Open questions answered or deferred
- [x] Prior Art referenced — no duplicated past work
- [ ] Threat Model present + each threat has a test (or N/A justified)
- [ ] Migration Path present + rollback documented (or N/A justified)
- [ ] Performance Budget set + worst-case scenario documented (or N/A justified)
- [ ] API / UX Surface enumerated for every layer touched
- [x] Telemetry defined for shipped behavior (or N/A justified)
- [ ] Test Plan covers every Threat + every Step + every Perf row
- [ ] Task Queue items are small + independently committable + reference Steps + Tests
- [x] Dependencies audited — new libs have Schicht-A entries
- [ ] Risk mitigations defined
- [ ] Rollback path clear
- [x] Affected docs identified (`architecture.md`, `FILE_MAP.md`, indexes, `CHANGELOG.md`)

Checked by execution, not by reading only: every plan line ref re-read in a `git archive` of `main` `2c7bec1` (45 refs; 1 nit: the newer-file guard is `app/artist_store/schema.py:303-310`, `:290` is `migrate()`'s first line); the tests the plan reruns pass there (`test_artist_projection`, `test_soundcloud_downloader_security`, `test_rekordbox_smart_list_rules`, `test_sc_playlist_sync`, `test_artist_catalogue`, `test_artist_store_schema`, `test_metadata_fixer_applier`, `test_genre_atlas`: 295 passed, 5.2 s); one perf probe run (`catalogue.diff` at 3,000 × 5,042); SC spec + release notes re-read.

**Rework reasons:**
1. **Goals — Goal 6 metric dropped silently.** "First-run seed covers every playlist under `Genres` with ≥ 1 rule" has no step or test since the rule table became library spellings + atlas (Findings 2026-12-02 OQ8). Need a reachability report per `Genres` node + a goal-coverage table.
2. **Goals 1 + 2 — mirror add rests on a callback that fires too early.** `on_complete(…, True, path)` fires at "Downloaded" (`app/soundcloud_downloader.py:1509`); analysis + import run afterwards in a per-track thread (`:1513`, `:1575`, `_auto_import` `:1624`, `update_analysis(local_track_id)` `:1636`, "Completed" `:1658`). Step 7 maps `on_complete` → `local_track_id` → mirror add: the id does not exist yet, so the new track misses the mirror in the same run (TP-06 metric "mirror +1" unreachable) and sequential downloads still overlap analyses.
3. **Goal 8 — two writers left.** `/api/soundcloud/merge` creates / fills `SC_<merged_name>` by name and can delete the originals (`app/main.py:7315-7360`) — may hit an id-mapped mirror. Two collections with the same title (own vs liked, or two own playlists) both claim `SC_<title>`; nothing stops two collections binding one Rekordbox playlist.
4. **OQ6 stale.** SoundCloud added `liked_at` to likes list items on 2026-12-02, after the explore fetch (release note https://github.com/soundcloud/api/releases, spec commit https://github.com/soundcloud/api/commit/1432861930178d0578f6a8952bb4905f716278dc). Likes refresh can be incremental with a runtime order check instead of a full walk every 6 h; the T-1 order probe becomes partly redundant.
5. **Threats.** T11's test is a rerun of `tests/test_soundcloud_downloader_security.py`, which has no file-name case (host allowlist, size cap, token routing only; `_sanitize_name` `app/soundcloud_downloader.py:168-186` untested for `..`, `CON`, `/`). Not modelled: user-typed rule / queue strings (no caps; T2 covers SoundCloud strings only); merge-route writes (reason 3); the shared ~100 requests / minute budget (T6 covers the daily likes bucket only).
6. **Migration + rollback.** "Backfill runs → `revert_run`" has no route or UI; `apply_fixes` opens runs without a note (`app/metadata_fixer/applier.py:157`) while the shared undo log is told apart by a JSON `kind` note (`app/artist_store/merge.py:1287-1300`) → a backfill run cannot be found or reverted from any screen. The `DROP TABLE` recipe leaves `schema_version = 4` → re-installed v4 code would skip its migration and hit missing tables.
7. **Performance.** (a) "Cold refresh ≤ 20 calls" assumes complete inline playlist tracks; today every playlist costs one call (`sync-all` ≈ 110, registry `sc-playlist-sync`), inline completeness unproven (`app/soundcloud_api.py:999` "not just the 20-track preview") → worst case 2 + 15 + 106 = 123. (b) Pacing: only pages of one walk sleep 0.3 s (`app/soundcloud_api.py:213`, `:719`); SoundCloud shares ~100 requests / minute per app → 123 unpaced calls trip a 429 for every SC feature. (c) Owned map "p95 ≤ 2 s" — the reviewer's probe measured 2.8-3.7 s for one full `catalogue.diff` over 3,000 SC rows × 5,042 synthetic local tracks (method + numbers → Findings in the rework). (d) Analysis overlap (reason 2) has no budget.
8. **API / UX.** Missing: backfill run list + revert routes; Update-all confirm contract (which Review collections the user confirmed); merge-route change; legacy `/sync` + `/sync-all` now refuse without `masterPlaylists6.xml` (projection `_require_playlist_xml`, `app/artist_store/projection.py:117-138`) — a visible behaviour change in XML / no-Rekordbox setups; typed `SetReq` fields (`app/main.py:473-515`) + `SettingsView.jsx` defaults (`:101-107`) for the four new keys are absent from Files touched.
9. **Test Plan.** Revision-2 behaviours have no row: dry run allowed with Rekordbox open (TP-13 tests only the 409s), `download-playlist` delegation, Likes card = one page + ledger total, Update all by mode, rename report, fresh-library `SC_Likes`. Plus the rows reasons 1-8 need.
10. **Task Queue.** With reasons 2, 4 and 7 fixed, T-3 (client pacing + header stop + listing + likes head check) and T-7 (job runner + import wait + lock split + three routes) are no longer one-PR sized → split. T-15 gains the revert route.
11. **Risk mitigations.** (a) Step 7 holds `_artist_job_lock` (master.db writers, `app/main.py:1552`) for up to 100 downloads × 900 s timeout (`:1896`) → artist merge / projection blocked for hours; the artist hub keeps downloads on `_artist_download_lock` on purpose (`:1897-1900`). (b) Step 3 changes `_sc_get` for every caller and raises on a valid 200 with `Remaining: 0` → artist hub + downloader regress; make it opt-in. (c) Background pass on an expired login: no stop rule stated (artist pass stops with `not_connected`, `app/artist_store/sync.py:112`). (d) Update trims to 100 and reports the rest while the artist batch refuses > 100 (`app/main.py:2967-2980`) — deviation not stated. (e) Playlist deleted on SoundCloud: mirror fate unstated. (f) Adopted legacy `SC_` rows never count as "added by the sync" → removals on SoundCloud never leave an adopted mirror.

Non-blocking: label liked playlists + backfill as derived in the goal table; ledger keeps only what diff, routing and report need (no stream URLs).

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

- Code: `app/soundcloud_api.py:588-800` (sync engine), `app/soundcloud_downloader.py:1089-1151` (dedup gate), `app/live_database.py:406-461,785-917` (smart-list read), `frontend/src/components/SoundCloudSyncView.jsx`
- External docs: https://github.com/soundcloud/api (OpenAPI `openapi/api.yaml`), https://developers.soundcloud.com/docs/api/rate-limits, https://github.com/scdl-org/scdl
- Related research: library-artist-hub, downloader-unified-multi-source, download-format-setting, soundcloud-persistent-login, external-track-match-unified-module
- Supersedes: none
- Superseded by: none
