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
- **Active — perf + lock constraints:** [drafting_performance-overhaul](drafting_performance-overhaul.md) (no pagination, blocking jobs) and [exploring_db-write-lock-retrofit](exploring_db-write-lock-retrofit.md) (the `active_db` fallback branches at `app/soundcloud_api.py:719-720` and `app/soundcloud_downloader.py:1572-1576` are the pattern *not* to copy).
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

## Research Verification

### 2026-12-02 — PASS
- Coverage: 17 / 17 OQs carry ≥ 1 Finding. Resolved: OQ1-6, 8-15. Partly, with runtime fallback + owner probe: OQ7 (`Genres` subtree), OQ16 (Rekordbox side), OQ17 (corpus); likes order (OQ6) → full walk by default.
- Internal consistency: 2026-11-30 OQ8 "nothing to reuse" superseded (atlas); OQ11 refined by the executed false-owned case; drift to `2c7bec1` mapped.
- Citation quality: round 2 PASS.
- Adversarial (9): 7 resolved by Findings / defaults (length veto, `SC_`-only adoption + remove-only-ours, 6 h interval + daily ledger, fill-only-empty + undo log, library-first resolver order, no `sc_playlist_title`, paged playlist tracks); 2 carried as acknowledged risks with plan tests (`Genres` subtree carrier, Rekordbox mid-run race).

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

## Recommendation

**Option A**, three milestones: M1 mirror + delta download (tasks 1-9), M2 background refresh (10), M3 genre routing + backfill (11-15), docs (16). Blocks commit: length veto before any delta download; `SC_`-only adoption + remove-only-ours before the first projection; owner probes (`Genres` dump, corpus, live rate headers) before M3 goes live — routing ships with a runtime preview, so "lands in 0 lists" shows instead of hiding. Owner decisions at the gate: background downloads (default off), liked playlists (opt-in), removal (drop from mirror only), Genre fill (empty / raw-SC only). OQ map: 1, 6, 15 → web block; 2-5, 10, 13 → 2026-11-30 + drift block; 7, 16, 17 → owner probes; 8, 9 → atlas; 11 → diff experiment; 12, 14 → 2026-11-30 OQ11 + 12.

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

- Code: `app/soundcloud_api.py:588-800` (sync engine), `app/soundcloud_downloader.py:1089-1151` (dedup gate), `app/live_database.py:406-461,785-917` (smart-list read), `frontend/src/components/SoundCloudSyncView.jsx`
- External docs: https://github.com/soundcloud/api (OpenAPI `openapi/api.yaml`), https://developers.soundcloud.com/docs/api/rate-limits, https://github.com/scdl-org/scdl
- Related research: library-artist-hub, downloader-unified-multi-source, download-format-setting, soundcloud-persistent-login, external-track-match-unified-module
- Supersedes: none
- Superseded by: none
