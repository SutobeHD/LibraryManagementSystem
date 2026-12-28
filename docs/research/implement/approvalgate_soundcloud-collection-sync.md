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
- 2026-12-28 — `implement/draftplan_` — plan revision 3: 20 tasks in 3 parts, checked against `main` `0af659d1`; listing / queue / matching half dropped (built on pushed branches); every reason of round 1 answered under its number
- 2026-12-28 — `implement/review_` — revision 3 handed to review round 2
- 2026-12-28 — `implement/approvalgate_` — plan reviewed (P+T+M+B+X+V, round 2 = self-review) + mockup/summary ready, awaiting approval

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
- **Likes complete.** Whole Likes collection, not the first 500. **Metric:** members stored == items SoundCloud lists in a complete walk; members not in the mirror are each reported with a reason (missing, preview only, blocked).
- **Removal policy (derived — not in the Original Idea; a mirror needs one rule or it silently diverges).** Unliked / removed-from-playlist → configurable; default = **report only**, opt-in = also leave the mirror playlist; file + library row stay in both. **Metric:** 0 audio files deleted in any mode.
- **Genre routing (sub-genre half deferred).** SC `genre` + `tag_list` → a Genre name the library **already has** → written only into an **empty** Genre, so the track lands in the `Genres` lists that key on Genre. Measured: 8 of 26 intelligent lists fill that way, 18 need a MyTag (no writer today), 45 static lists are not reachable by a field. Sub-genre has no field → waits for the MyTag writer of [own-rekordbox-db-layer](approvalgate_own-rekordbox-db-layer.md) (not approved). **Metric:** 0 filled Genres changed; 0 new Genre names; hit rate measured by the owner probe first (go rule in Step 15). The old "≥ 90 %" had no basis.
- **Taxonomy learned, not typed.** Vocabulary = Genre names in the library, no typed rule table; aliases only for what the user confirms. **Metric:** report names every node under `Genres` as "reachable by Genre", "needs MyTag" or "static"; none left out.
- **Same sync UX as Artist Hub.** Per-collection mode Auto / Review / Off, per-collection Update button, idle background sync — one job pattern, one Settings surface, one sidecar. **Metric:** no second scheduler / job store.
- **Absorb the half-built sync.** `SoundCloudSyncEngine`, the five SC sync routes and `SoundCloudSyncView.jsx` become the mirror, not a parallel path. **Metric:** one writer per SC playlist.

**Non-goals** (deliberately out of scope)
- Two-way sync — local edits never write SC likes / playlists. SC is a read-only source.
- Other users' collections, the following feed, reposts beyond the own account + explicitly liked playlists. No crawl.
- Non-`playable` tracks (preview / blocked), `snipped` bypass, DRM — the downloader's LEGAL BOUNDARIES stay untouched.
- Writing Rekordbox **smart-list rules** (`djmdPlaylist.SmartList`). v1 reads them, never writes them.
- Artist catalogue diff / discovery (artist-hub); one-shot playlist-URL download + multi-source resolution (downloader-unified); token refresh (persistent-login).
- Retro-tagging tracks that did not come from SoundCloud. (SC-origin backfill = OQ10, derived, not in the idea.)
- Liked playlists of others in v1 (derived; later, opt-in). Editing SC playlists from the app = registry entry `sc-playlist-write`, other work.
- New download backend, new scheduler dependency.

## Constraints

Bullets **Client**, **playlists**, **Concurrency**, **Perf**, **Runtime**, **Legal** rewritten 2026-12-28 (`origin/main` `0af659d1`). Other bullets: refs of 2026-09-15, content still true unless a later Finding says otherwise.

- **SC public API (OpenAPI spec, `github.com/soundcloud/api` → `openapi/api.yaml`):** `GET /me/likes/tracks` (`limit` ≤ 200, `linked_partitioning`, `access_explicit`), `GET /me/likes/playlists`, `GET /users/{urn}/likes/{tracks,playlists}` (`access` filter), `GET /me/playlists?show_tracks` (≤ 200), `GET /playlists/{urn}` + `/playlists/{urn}/tracks` (`secret_token`, `access`, `linked_partitioning`) — none deprecated. Track schema carries `genre`, `tag_list` ("space-separated, multi-word tags double-quoted", machine tags `ns:key=value`), `label_name`, `bpm`, `key_signature`, `created_at`, `access` (`playable|preview|blocked`), `urn`. Playlist carries `tracks`, `track_count`, `last_modified`, `urn`, `sharing`. **`isrc` and `label_name` are on it too. `release_date` and `publisher_metadata` are not** — today they come from api-v2 `/tracks/{id}` (`app/soundcloud_downloader.py:117`, `_fetch_sc_metadata` `:820`, `:908`, `:915`). Rate limits: Findings 2026-12-28 (~100 requests / min, likes 500 / 24 h, streams 1,500 / 24 h).
- **Client:** one pager with foreign-`next_href` guard `_sc_paginate` (`app/soundcloud_api.py:634-717`), 429 wait cut to 300 s (`:428`), `Retry-After` read only when present; `X-Ratelimit-*` read nowhere (`_sc_get` `:516-631`). `get_likes` caps at 500 (`:949`), `_unwrap_track` drops `liked_at` (`:1039`), `get_full_playlist_tracks` returns `[]` on a failed fetch (`:993`) → failed = empty. First and last fixed on `feat/sc-sync-missing-tracks`, not on `main`.
- **Data shape — playlists:** `find_or_create_playlist` (`app/soundcloud_api.py:1743`) matches by **name only**, no id-map → a renamed list forks. Prefix `SC_` fixed; folder = `sc_sync_folder_id` (`app/services.py:984`). `sync_playlist` (`:1779`) only adds. `remove_track_from_playlist` works (`app/live_database.py:1872-1891`).
- **Data shape — registry:** `download_history` = one row per `sc_track_id` (`UNIQUE`, `app/download_registry.py:94`) with a single `sc_playlist_title` (`:81`) and `local_track_id` (`:93`) → cannot express multi-playlist membership or "removed since"; it stays the download ledger, membership goes to a sidecar (artist-hub pattern: WAL + module-private lock, never `_db_write_lock`).
- **Data shape — genre:** Genre is a relationship field written via `update_content_genre` (`app/live_database.py:1073-1077`) on a **second** write after `create_content(path)` (`:930`, `:938-946`). SC `genre` already reaches `djmdGenre` today: file tag `TCON` (`app/soundcloud_downloader.py:924`) → re-read on import (`app/services.py:1325`, `:1333`, `:1354`, `:1372`). `tag_list` never written. **No sub-genre field** in Rekordbox / rbox; carriers today: `Comment` (DB `app/live_database.py:1014`, file `COMM`), `MyTag` (write API **unverified** — `_try_call` probes method names, `app/live_database.py:1090-1210`, `:1106`), `ColorID` / `Rating` (`:1017-1050`). Grouping has no writer (`app/audio_tags.py:33-56`; `app/live_database.py:845` maps `grouping` → `ColorID`). HTTP write surface = `TrackUpdateReq` Rating / ColorID / Comment / Genre (`app/main.py:345-351`, route `:1183`, batch `:1218`).
- **Smart lists:** live mode reads + evaluates RB smart-list XML — `_load_playlists` (`app/live_database.py:406-461`, raw XML kept as `smart_list` `:456`), `_parse_smart_rules` (`:785-806`), `_check_condition` (`:824-917`; fields artist / title / album / genre / label / bpm / rating / comment / key / myTag / grouping / duration `:834-847`; BPM stored ×100 `:900-901`; unmapped PropertyName → `False` `:850-852`). Writing RB smart lists exists for XML mode only (`app/database.py:560-577`); live fallback keeps criteria in memory (`:1009-1028`). Second, numeric-id engine `app/smart_playlist_engine.py:48-64` is *not* the live one. Chip vocabulary `frontend/src/components/RankingView.jsx:9-14` → `Comment` (`:483-495`).
- **Tag write:** `app/audio_tags.py` handles genre / comment / rating / year / bpm / key for MP3 / FLAC / M4A / OGG / AIFF / WAV (`:33-56`, dispatch `:312-324`, AIFF `:243-309`); no grouping / TXXX / ISRC. `_apply_sc_metadata` (`app/soundcloud_downloader.py:885-950`) sets **Album = `publisher_metadata.album_title`, falling back to the SC playlist title** (`:912`) and **Comment = permalink** — routing chips must not clobber that comment, and downloader-unified D6 puts source URLs there too.
- **Concurrency:** `master.db` writes under `db_lock()`; `_artist_job_lock` (`app/main.py:1782`) = short writes, `_artist_download_lock` (`:2129`) = long downloads, kept apart on purpose; sidecar + registry = own WAL connection, never `_db_write_lock`. **"Writes only run with Rekordbox closed" is not a rule of the whole app** → table in Findings 2026-12-28 join. Members key on SC id + `local_track_id`, never on a path.
- **Perf / capacity:** owned check through `catalogue.diff` (`app/artist_store/catalogue.py:709`), at most 400 title candidates per track (`:117`); 0.6-1.8 s for 3,000 × 5,075 (Findings 2026-12-28 join). Sync view has no list virtualisation.
- **Runtime:** scheduler + idle probe + job store exist for artists (`app/main.py:3258-3426`) → shared. Download tasks live in memory only (`app/soundcloud_downloader.py` `tasks`).
- **Auth / secrets:** all mutation routes `require_session`; token in keyring, `AuthExpiredError` → 401 `auth_expired` (`app/main.py:4399-4401`); unattended sync depends on `evaluated_soundcloud-persistent-login`. Never log token, never log a playlist `secret_token` URL.
- **Legal / ToU:** own-account likes + playlists = legitimately accessible User Content; persistent local audio = the risk the single-track downloader already accepts (module docstring LEGAL BOUNDARIES, `app/soundcloud_downloader.py`); `access == playable` only; no cross-user aggregation; per-run call cap. (`aggressive_mode` is gone from the code since `e426cecd`.)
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

**Status 2026-12-28** (answers in Findings 2026-12-28; newer wins):
- **Answered:** 1 own + Likes. 4 artist-hub sidecar, id from the SC id. 6 `last_modified` + `liked_at`, 46 / 16 / 2 calls. 7 Genre field; MyTag no writer. 8 exact name → alias → atlas proposal. 9 review list. 10 yes, opt-in, empty Genre only. 11 `catalogue.diff` + 10 s veto. 12 shared scheduler + job store. 13 fallback off for collections. 14 cache already gone from `main`. 15 public API.
- **Owner's word at the gate:** 2 + 3 names, 5 removal, 12 background downloads, 10 Genre.
- **Deferred, with a step:** 16 Rekordbox restart → TP-34, owner. 17 genre values on real likes → probe, Step 15, decides M3.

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

### 2026-12-28 — join: what counts, code state, owned-map timing

Code = `origin/main` @ `0af659d1`. No SC call, no write.

**1. Superseded statements (entries stay as written)**
| Old statement | Now |
|---|---|
| Comment chips as second carrier (2026-11-30, 2026-12-02 OQ8) | 0 of 26 lists use Comment → chips dropped |
| "No like timestamp" (2026-11-30, 2026-12-02 OQ6) | `liked_at` since 2026-12-02 |
| `allow_aggressive` as resolver switch (2026-12-02) | removed, `e426cecd` |
| "Writes only run with Rekordbox closed" (2026-11-30, 2026-12-02 OQ16) | depends on the path, table below |
| Genre control "title + artist alone" = good proof | 8 right, 157 other, 1,428 nothing (of 1,593); better figures need BPM + uploader link |
| Default removal = drop from mirror (2026-11-30) | report only |
| OQ2 "plain titles once a list is known by SC id" (2026-12-28 part 2) | new playlist mirrors = `SC_<title>` (D3, Step 7); plain titles only if the owner picks them at approval |
| "No branch": `feat/sc-sync-missing-tracks` (2026-12-26, 2026-12-28 part 2), `fix/sc-match-decorated-titles` (2026-12-26) | both pushed: `3e70ea12`, `f0ca71c9` |

**2. Who checks for Rekordbox before a library write**
| Path | Check |
|---|---|
| Metadata fixer, MyTags, track edits, delete, rename, playlist changes, convert, import routes, duplicate merges, play counts, SC `/sync` `/sync-all` `/merge` | `_reject_while_rekordbox_runs` (`app/main.py:6966`): 409, live mode only |
| Artist merge, revert, projection | `_is_rekordbox_running` in the route (`:1940`, `:2007`, `:2059`) + again in the module (`app/artist_store/merge.py:241-260`, `projection.py:97-101`) |
| Format swap, phrase cues, USB metadata sync | own re-check in the module |
| **SC download → import → playlist add** (`/download` `:7031`, `/download-playlist` `:7126`, `app/soundcloud_downloader.py:1941`, `:1985`) | **none** |
- Check = process name, fails open (`:6945`). → Step 1.

**3. Owned map (`catalogue.diff`), 3,000 SC rows × 5,075 local, invented data, 5 runs, this PC, 2 threads**
| Case | min / median / max |
|---|---|
| typical names (1,400 artists, 144 title words) | 0.50 / 0.61 / 0.74 s |
| same, 1,300 registry hits | 0.41 / 0.51 / 0.56 s |
| dense names (120 artists, 25 title words, near the 400 cap) | 1.75 / 1.82 / 2.13 s |
| 20 new rows only | 0.05-0.11 s |
- Peak 4.3 MB (`tracemalloc`). Reviewer's probe: 2.8-3.7 s on 5,042 rows, method not recorded, not reproduced → budget 5 s.

**4. File names (`_sanitize_name`, `app/soundcloud_downloader.py:168-186`, executed):** `..` → `Unknown`, `CON` → `_CON`, `con.txt` → `_con.txt`, `a/../b` → `a_.._b`, `../../x` → `x`, `C:\x` → `C__x`, NUL + newline → `_`. No test covers it.

**5. Import timing:** `on_complete(…, True, path)` at "Downloaded" (`:1703-1704`) → analysis (`:1773`) → import (`:1822`) → `local_track_id` (`:1835-1840`) → "Completed" (`:1864`).

**6. Is it built already?** No. On pushed branches, none on `main`: complete listing + missing list, download queue, better title matching, typed errors. That is the listing / queue half → taken out of the plan. Not built anywhere: memory by SC id, modes, auto run, removal, genre.

**Not checked:** SC answers live (order of likes, headers, genre values); Rekordbox restart; owned map on real SC rows.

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
  - sidecar, next version: `collection_members` + listing state + call count; ids from the SC id; kinds `playlist` / `likes`. (Sketch updated 2026-12-28.)
  - listing through `_sc_paginate` (likes uncapped, `last_modified` short-circuit, `X-Ratelimit` stop); owned = `catalogue.diff` + 10 s length veto.
  - projection made kind-aware: parent = `sc_sync_folder_id`, adopt stored id / `SC_` names only, remove only ledger rows.
  - Update = capped downloads through the shared queue, wait for the import, then projection; background look joins the artist scheduler.
  - routing at download: exact library name → alias → review list (atlas proposes only); writes to owned tracks undo-logged.
- Pros: one store, one scheduler, one job pattern (Goal 7); id-map survives renames; reuses shipped projection / catalogue / atlas / undo log; legacy `/sync` becomes a wrapper → one writer per SC playlist.
- Cons: largest change; projection refactor touches the shipped artist path (regression risk); false-owned unless the veto lands first (Adversarial 2026-12-02); adoption hijack if the name rule slips (Adversarial 2026-12-02); new daily call ledger (Adversarial 2026-12-02).
- Effort: L (20 PR-sized tasks; M1 = 12, useful alone).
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

**Option A** in three parts, each useful alone (rewritten 2026-12-28):
- **M1** mirror, only new tracks, background look (Steps 1-12). **M2** removal (13-14). **M3** genre (15-20).
- **Blocks M1:** the four pushed SC branches on `main` (Steps 4-12); Rekordbox check before the download import (Step 1); length veto before the first delta download.
- **Blocks M3:** owner probe. < 20 % hits → M3 dropped.
- Not D: 18 of 26 lists need a MyTag, no writer. Not E: manual work is the complaint. Not C: genre stays here as M3, conditional.
- OQ map: `## Open Questions` status block.

---

> ↓ Stage 3 — `implement/draftplan_`. `research-plan` fills Implementation Plan + Task Queue via 5 agents (Planner, Threat-Modeller, Migration, Perf-Budget, Test-Plan). Reviewer fills Review. On Review PASS, the Mockup+Summary-Agent fills `## Approval Summary` + `## Mockup`, then advances to `approvalgate_`.

## Implementation Plan

Option A (Recommendation). **Revision 3, 2026-12-28.** Line refs = `origin/main` `0af659d1`. (`fd987cf5`, merged later the same day, adds 4 lines at `app/main.py:425`: refs into that file + 4; the other files are the same.) Owner defaults, changeable at the gate:
- **D1** background run only looks; downloads and `master.db` writes need a click (opt-in switch, off).
- **D2** own playlists + Likes. Liked playlists later (OQ1), no reposts.
- **D3** mirrors live in the existing SC sync folder. Lists that exist are adopted under their name. New playlist mirrors = `SC_<title>` (an own list of the same title stays separate); new Likes list = `Likes` (word of `## Original Idea`).
- **D4** removed on SC → report only; opt-in: also leave the mirror list. Files + library rows stay in every mode.
- **D5** Genre only into an **empty** Genre. Filled Genre never touched.
- **D6** no playlist-title Album fallback for collection downloads.

### Goal coverage
| Goal | Steps | Proof |
|---|---|---|
| 1 Mirror, one list per collection | 2, 6, 7, 9 | TP-02, TP-10, TP-11, TP-13 |
| 2 Only the new track is loaded | 4, 5, 6, 8 | TP-06, TP-08, TP-14 |
| 3 Likes complete | 4 | TP-05, TP-06 |
| 4 Removal (derived) | 13, 14 | TP-24, TP-25 |
| 5 Genre routing (sub-genre half deferred: needs a MyTag writer) | 15-19 | TP-27 … TP-32, TP-34 |
| 6 Taxonomy learned: report says per `Genres` node "reachable / needs MyTag / static" | 17 | TP-31 |
| 7 Same UX as artist hub, one scheduler + job store | 8, 9, 11, 12 | TP-15, TP-20, TP-22 |
| 8 One writer per SC list | 7, 10 | TP-12, TP-17, TP-18 |

Derived, not in `## Original Idea`: removal rule, backfill (OQ10).

### Built or in flight — not planned again
- **On `main`:** paged listing with foreign-`next_href` guard `app/soundcloud_api.py:634-717`; 429 wait ≤ 300 s `:428`; owned check registry → ISRC → title `app/artist_store/catalogue.py:709`; projection with id-map `app/artist_store/projection.py:416`; scheduler + idle probe `app/main.py:3394-3426`; genre candidates `app/genre_atlas.py:196`; undo log with `kind` note `app/metadata_fixer/applier.py:411-436`; import retry without a new download `app/soundcloud_downloader.py:1898`.
- **Pushed branches of other work, not on `main` (checked 2026-12-28)** — this plan starts after them:
  - `feat/sc-sync-missing-tracks` `3e70ea12`: failed fetch ≠ empty list (`PlaylistFetchError`), all likes, "missing" list. Needed by Steps 4, 10.
  - `fix/sc-playlist-download-queue` `c17894f9`: 3 downloads + 1 analysis at a time, library track linked instead of loaded, SC order. Needed by Step 8.
  - `fix/sc-match-decorated-titles` `f0ca71c9`: titles with label / "(Free DL)" additions. Needed by Step 5.
  - `fix/sc-download-errors-and-hosts` `a6e9c444`: typed download errors, host allowlist. Needed by Step 8.
- Missing everywhere: memory by SC id, mode + Update per collection, auto run, removal, genre routing, Rekordbox check before the download import.

### Scope
- **In:** M1 mirror + delta download + background look (Steps 1-12). M2 removal (13, 14). M3 genre (15-20), only if the probe of Step 15 says it pays.
- **Out:** two-way sync; Rekordbox smart-list rules; MyTag writes (rbox 0.1.7 has no writer, note `app/live_database.py:1612-1615`); Comment chips (0 of 26 lists use Comment); the 45 static lists; liked playlists, reposts, feed, other users; tracks not from SC; full re-ordering of a mirror; deleting `SoundCloudSyncEngine` (Match Inspector + merge use it).

### Step-by-step

**M1 — mirror, only new tracks, background look**
1. **Rekordbox check before the download import** (`app/soundcloud_downloader.py`). Today none: `_trigger_analysis_async` `:1773` → `_auto_import` `:1941` → `_auto_add_to_playlist` `:1985` write `master.db` unchecked. New: live library + Rekordbox open → no import, registry row `import_failed` with reason "waiting for Rekordbox" (**no new status**: the dedup gate retries only `import_failed` / `analyzed`, `:1274`, so a new word would lock the track out after a rollback), task text "Waiting for Rekordbox to close", file stays. Retry through `_retry_import` `:1898`: next Update, same download again, 15-min poll. XML mode: no check. Also covers single downloads.
2. **Sidecar tables** (`app/artist_store/schema.py`). Next free version (today 3, `:42`), additive step in `_MIGRATIONS` `:283`; every table `CREATE TABLE IF NOT EXISTS`, re-run on open. Kinds `playlist` `p`, `likes` `k` in `_KIND_PREFIX` `:71`; new `collection_id_for_remote(kind, sc_id)`: id from the SC id, not from the name (`:96-110` folds the name → a rename would fork).
   - `collection_members(collection_id, sc_id, position, title, uploader, duration_ms, genre, tag_list, access, liked_at, first_seen, last_seen, removed_at, local_track_id, origin)`, PK `(collection_id, sc_id)`, `origin` = `sync` | `adopted` | null. No stream or secret URL.
   - `collection_listing(collection_id PK, last_modified, track_count, newest_liked_at, complete, listed_at, full_walk_at, gone_at)`.
   - `call_ledger(day, bucket, calls)`.
   - unique index on `projection.rb_playlist_id` for non-null values → two collections never share one list. Existing doubles: step logs them, index left out, engine check stays.
   - M3 tables (`genre_aliases`, `genre_queue`) come with Step 16, own version.
3. **Paced calls** (`app/soundcloud_api.py`). `CallBudget` `:294` gets `min_interval_s` + `stop_on_headers`, both off by default → artist hub + downloader unchanged. Collections: 0.7 s between calls, across all walks (≤ 86 / min of ~100). With `stop_on_headers`: `X-Ratelimit-Remaining: 0` → the answer is used, the **next** call raises `RateLimitError(reset_at)`; a 429 with a wait > 300 s stops, no retry (`_rate_limit_wait` cuts to 300 s). `Retry-After` is read only if sent.
4. **Listing** (`app/soundcloud_api.py`): `list_own_playlists`, `list_likes`, `playlist_members`, all on `_sc_paginate`, failed fetch raises. Playlist: skip when `last_modified` + `track_count` are unchanged. Likes: newest first; stop after the first page that reaches known rows. Runtime order check: `liked_at` present and never rising within the walk; else full walk. Full walk at most once per 24 h (finds unlikes) or by click.
5. **Owned check options** (`app/artist_store/catalogue.py`): `diff(…, length_tolerance_s=None, require_public=True)`. Tolerance 10 s vetoes every title candidate, unknown length never vetoes; registry + ISRC hits not vetoed. `require_public=False` drops `sharing == public` (`:504`) for own lists. Defaults = today's behaviour.
6. **Engine** (`app/artist_store/collections.py`, new): `register`, `refresh(cid)`, `owned_map(cid)`, `report(cid)` = new / owned / missing playable / preview only / removed. Only members without a valid `local_track_id` are compared again; whole compare after a library change. Runs in a worker thread, never writes `master.db`.
7. **Mirror, adds only** (`app/artist_store/projection.py`): `sync_collections(…, dry_run)` beside `sync` `:416`, same guards (`_guard_rekordbox` `:97`, `_require_playlist_xml` `:117`).
   - Find: stored id → `SC_<title>` (Likes: `SC_❤️ Liked Tracks`, `Likes` only if this app made it) → create. A list bound to another collection or found twice is never taken; second collection of one title = `SC_<title> (2)`.
   - Rename on SC: list keeps its name, report says "renamed on SoundCloud".
   - Adoption marks rows that match a member as `adopted`; rows without a member = "yours", never touched.
   - Adds owned members in SC order behind the existing rows. 0 owned → no list. Rekordbox re-checked before each collection.
8. **Update job** (`app/sc_collection_jobs.py`, new; `app/main.py` wiring only). Phases: refresh → download → wait → mirror.
   - Download phase holds `_artist_download_lock` `:2129`, **not** `_artist_job_lock` `:1782` → artist merge stays usable.
   - Wait: `on_complete` fires at "Downloaded" (`app/soundcloud_downloader.py:1703-1704`), before the import knows the track. So poll `get_task_status` `:2060` until "Completed" / "Linked" / "Skipped" / failed / "waiting for Rekordbox"; no progress for 900 s → counted as failed.
   - Mirror phase takes `_artist_job_lock` only for the write; busy > 10 min → "list pending", next Update finishes.
   - Cap 100 tracks per run, rest reported ("100 of 1,203, run again"). Deliberate difference: artist batch refuses > 100 (`app/main.py:2120`), here the backlog is normal.
   - Job record in the existing artist job store.
9. **Routes** (`app/main.py`): list, refresh, mode, update, update-all, job, background status → `## API / UX Surface`. Update refuses with 409 when Rekordbox is open; dry run allowed.
10. **One writer per list** (`app/main.py`, `app/soundcloud_downloader.py`): `/sync` `app/main.py:7709`, `/sync-all` `:7807` → refresh + mirror for registered collections, answer keys kept. `/download-playlist` `:7126` → Update job. `/merge` `:7850`: 409 when target or an original to delete is a mirror. No `masterPlaylists6.xml` / XML library: old by-name sync stays as it is, no mirror, clear message.
11. **UI M1** (`frontend/src/components/SoundCloudSyncView.jsx` + `frontend/src/components/soundcloud/`): card = mode, status line, **Update** (replaces Sync + Download), Inspect. Header **Update all**. Review mode → dry run → window with the list → confirm. Likes card: one page + stored total.
12. **Background look** (`app/main.py` scheduler `:3394`, `app/services.py:984-992`, `SetReq` `app/main.py:510-555`, `SettingsView.jsx:106-110`, `SettingsNetwork.jsx:73-88`). After the artist pass, same idle probe + run lock. Mode ≠ Off, last look ≥ 6 h. ≤ 60 calls per pass, rest next pass; likes ≤ 100 calls / day. Stops: `not_connected` (login expired, as artist pass `app/artist_store/sync.py:112`), `rate_limited`, `budget`. D1 switch on → Auto collections also Update, ≤ 25 downloads per pass.

**M2 — removal**
13. **Guarded removal** (`collections.py`, `projection.py`). Setting `sc_collection_removal` = `report` (default) | `drop`. Row leaves the mirror only if: fetch complete (no error, not cut, count = `track_count`; likes: full walk ended), `origin = sync`, member `removed_at` set. Adopted rows: only after a tick in the review window. > 25 rows or > 20 % of a list at once → always ask. `blocked` / `preview` ≠ removed. Playlist deleted on SC (404 or gone from a complete listing) → list kept, mode Off, card says "deleted on SoundCloud". Uses `remove_track_from_playlist` `app/live_database.py:1872`.
14. **UI M2**: "Removed on SoundCloud" part in the review window with ticks for adopted rows; setting next to the background switch.

**M3 — genre, conditional**
15. **Probe, run by the owner** (`scripts/dev/sc_collection_probe.py`, new): own login, GET only. Likes: share with `genre` / `tag_list`, share that hits an existing Genre name, order by `liked_at`, header values. **Go rule:** < 20 % of the likes without local Genre get a hit → M3 is dropped, M1 + M2 stay.
16. **Resolver** (`app/sc_genre_routing.py`, new + tables): `genre`, then each tag: exact library name (`normalize_key` `app/genre_atlas.py:58`, `library_spelling` `:438`) → user alias → atlas `suggest` `:196` = proposal in the review list only. No hit → list, Genre stays empty. Input cleaned: control chars out, ≤ 64 chars, ≤ 30 tags. User strings: same cleaning, alias target must be an existing Genre, ≤ 2,000 aliases, list ≤ 5,000 entries.
17. **Reach report + routes** (`app/main.py`, resolver): per node under the chosen Genre folder: Genre-reachable (with names), needs MyTag, static. Preview: track → Genre → lists it lands in, evaluated with `_apply_smart_rules` `app/live_database.py:961` on a copy of the row. Adds the two M3 settings `sc_genre_routing` (off), `sc_genre_folder_id` (`SetReq`, `app/services.py`).
18. **Download hook** (`app/soundcloud_downloader.py` `_apply_sc_metadata` `:998`): collection downloads write the resolved Genre instead of the raw one `:1041`; no Album from the playlist title `:1029`. Single downloads unchanged.
19. **UI M3** (`GenreRoutingPanel.jsx`): folder, review list, aliases, reach report, backfill with run list + Undo.
20. **Backfill** (`app/sc_genre_routing.py`): SC tracks with empty Genre (1,698 on the copy) → one paced call each, ≤ 100 calls per min, at least 17 min; resumable. Dry run first. Write via `apply_fixes(…, note=json.dumps({"kind": "sc_genre_backfill"}))`. The fixer screen hides foreign kinds (`is_fixer_run` `app/metadata_fixer/service.py:278`) → own list + revert route, `revert_run` `app/metadata_fixer/applier.py:608` behind a check of the kind.

Docs (indexes, maps, `docs/architecture.md`, changelog fragment, registry) go with each task.

### Files touched
- `app/artist_store/schema.py`, `catalogue.py`, `projection.py` — edit; `app/artist_store/collections.py` — new.
- `app/sc_collection_jobs.py`, `app/sc_genre_routing.py` — new.
- `app/soundcloud_api.py`, `app/soundcloud_downloader.py` — edit.
- `app/main.py` — edit (hub: routes, `SetReq` fields, scheduler hook); `app/services.py` — edit (setting defaults).
- `frontend/src/components/SoundCloudSyncView.jsx`, `SettingsView.jsx`, `settings/SettingsNetwork.jsx` — edit.
- `frontend/src/components/soundcloud/CollectionControls.jsx`, `collectionStatus.js`, `UpdateReviewModal.jsx`, `GenreRoutingPanel.jsx` — new.
- `scripts/dev/sc_collection_probe.py` — new.
- `tests/test_sc_collections.py`, `test_sc_collection_projection.py`, `test_sc_collection_routes.py`, `test_sc_collection_background.py`, `test_sc_genre_routing.py`, `test_sc_import_guard.py`, `frontend/src/components/soundcloud/collectionStatus.test.js` — new.
- `tests/test_artist_store_schema.py`, `test_artist_catalogue.py`, `test_artist_projection.py`, `test_soundcloud_api.py`, `test_soundcloud_downloader_security.py`, `test_sc_playlist_sync.py` — edit.
- **Not touched:** `app/usb_pdb.py`, `app/usb_one_library.py`, `requirements.txt`, `package.json`, `src-tauri/`.

### Testing
- Units against fakes (pager, `db`, downloader); no network, no real `master.db`. Routes via `httpx.ASGITransport`. UI on a library copy. Rows → `## Test Plan`.

### Risks & rollback
- Shared projection regresses the artist path → new function beside `sync`, artist tests rerun (TP-12).
- False "owned" → track never loaded: veto (Step 5) lands before the engine; report shows the matched local track.
- Branches of other work change before they land → Steps 4, 5, 8, 10 re-check their refs first. Steps 2, 3 need none of them; Step 1 changes the same downloader functions as the queue branch → after it, or earlier only if that branch stalls.
- Rekordbox opened mid-run: re-check per collection + before each import; process check, no lock → small window stays.
- Login expired → background stops, card says "sign in again"; nothing is marked removed.
- M3 not worth it → go rule of Step 15.
- **Rollback:** switches off (default) → revert the task PRs. Tables stay unused; older code leaves a newer file alone (`app/artist_store/schema.py:303-310`). Clean removal = one transaction: delete the `playlist` / `likes` rows from `collections`, drop the new tables + the index **and** set the version back to the one before; without the version step re-installed code would skip its migration. Mirror lists stay normal Rekordbox lists. Backfill → Undo in the panel.

## Threat Model

### Assets
- SC token (keyring), session token, the account's standing with SoundCloud.
- `master.db`, own playlists, hand-set Genre values; audio files + paths; `artists.db`.

### Trust boundaries
- SC answers (titles, genre, tags, `next_href`) → backend: untrusted.
- UI → mutation routes: `require_session`. User strings (aliases, answers) → Genre.
- Backend → `master.db`: Rekordbox may hold it.

### Threats (STRIDE-light)
| ID | Threat | Mitigation in plan | Test covers |
|---|---|---|---|
| T1 | Off-domain `next_href` gets the token | all listings through `_sc_paginate` guard (Step 4) | TP-05 |
| T2 | SC strings: control chars, huge values → Genre | cleaning + caps; only existing Genre names written (Step 16) | TP-28 |
| T3 | User alias / answer strings, unbounded | same cleaning, target must exist, row caps (Step 16) | TP-28 |
| T4 | Write while Rekordbox is open, incl. the download import | import check (Step 1), 409, re-check per collection (Steps 7, 9) | TP-01, TP-13, TP-16 |
| T5 | Adoption takes a user's list; removal strips own rows | stored id / `SC_` name only; `origin` rule (Steps 7, 13) | TP-10, TP-24 |
| T6 | False "owned" | 10 s veto (Step 5) | TP-08 |
| T7 | Likes limit (500 / 24 h) burnt for the day | likes incremental, 100 / day, header stop (Steps 3, 4, 12) | TP-04, TP-06, TP-22 |
| T8 | ~100 calls / min shared by all SC features | 0.7 s pace over all walks (Step 3) | TP-04 |
| T9 | Failed or cut fetch read as "all removed" | complete-fetch rule + brake (Step 13) | TP-24 |
| T10 | Two writers per list: merge, old sync, same titles | 409 / delegation / unique binding (Steps 2, 7, 10) | TP-02, TP-11, TP-17, TP-18 |
| T11 | Path tricks via SC titles | `_sanitize_name` `app/soundcloud_downloader.py:168-186` unchanged, now tested: `..`, `CON`, `/`, `\`, NUL | TP-03 |
| T12 | Mutation route without session | sweep over all new routes (Steps 9, 17, 20) | TP-15 |
| T13 | Token or `secret_token` URL in logs / tables | ids + counts only, no URL column (Step 2, Telemetry) | TP-09 |
| T14 | Genre overwritten without undo; foreign undo run reverted | empty only, journal, kind check (Steps 16, 20) | TP-29, TP-33 |

### Residual risk
- Rekordbox check = process name, fails open (`app/main.py:6945`). Limits come from docs, not measured. Background download = owner opt-in.

## Migration Path

### Before → After
- `artists.db` v3 → next version: + `collection_members`, `collection_listing`, `call_ledger`, one index. M3: + `genre_aliases`, `genre_queue`, one version later.
- `settings.json`: + `sc_collection_background_sync` (false), `sc_collection_background_download` (false), `sc_collection_removal` ("report"); M3 + `sc_genre_routing` (false), `sc_genre_folder_id` ("").
- Registry (`download_history`): unchanged, no new column, no new status.
- Rekordbox: `SC_*` lists adopted at the first Update, no rename, no second list.

### Backfill / forward-compat
- No script; additive step at first open. Collections appear at the first refresh.
- Old code + new file: warns, leaves it alone; artist queries filter by kind (`app/artist_store/schema.py:437`, `:707`).
- Old code + waiting import: row is a plain `import_failed` → the same download again imports it.
- Rollback: see Risks & rollback (drop **and** version step in one transaction; never delete `artists.db`, it holds the favourites).

### User-visible behavior during migration
- No downtime. Every card "not synced yet", mode Review. USB export bytes unchanged.

## Performance Budget

| Path | Budget | Measured today | Source |
|---|---|---|---|
| Cold look, 30 playlists + 3,000 likes | ≤ 46 calls, ≤ 40 s | — (counted) | Findings 2026-12-28; TP-05 |
| Cold look, 106 playlists + 3,000 likes (worst) | ≤ 123 calls (2 + 15 + 106), ≤ 95 s at 0.7 s pace; background: 3 passes | today 1 call per playlist | TP-05 |
| Warm look, nothing changed | ≤ 3 calls (2 playlist pages + 1 likes page) | — | TP-06 |
| Daily full likes walk | 15 calls / 24 h | — | TP-06 |
| Owned map, 3,000 × 5,075, all rows | ≤ 5 s in a worker thread, ≤ 50 MB | 0.6 s (typical names), 1.8 s (dense names), 2.8-3.7 s (reviewer's data) | Findings 2026-12-28 join; TP-09 |
| Owned map, 20 new rows | ≤ 300 ms | 0.06-0.11 s | same; TP-09 |
| Mirror, unchanged list | 0 writes, ≤ 200 ms | artist path: 0 writes | TP-10 |
| Update, 200 tracks + 1 new | 1 download, ≤ 3 calls before it, list + 1 | today: lists all again | TP-14 |
| Analyses at once during Update | 1 (queue branch) | on `main`: one thread per download, no limit | TP-14 |
| Genre decision | p95 ≤ 5 ms | — | TP-29 |
| Preview, 100 tracks × 38 lists | ≤ 500 ms | — | TP-31 |
| Backfill, 1,698 tracks | ≥ 17 min, ≤ 100 calls / min, resumable | — (counted) | TP-33 |

### Worst-case scenario
- First Update all: 106 playlists, 3,000 likes, > 1,000 missing. Look ≈ 95 s; 100 downloads per run, streams limit 1,500 / 24 h → about 7 runs a day, if one download needs 2 stream calls (estimate).
- If exceeded: run stops with a reset time, state kept, next run goes on. Merge + artist lists stay usable meanwhile.

## API / UX Surface

### Backend (FastAPI)
All POST / PUT / DELETE: `require_session`.
- `GET /api/soundcloud/collections` — kind, title, mode, counts, last look, last error, list id.
- `POST /api/soundcloud/collections/refresh` `{ids?, full_likes?}` — job; no `master.db` write.
- `POST /api/soundcloud/collections/{cid}/mode` `{mode: auto|review|off}`.
- `POST /api/soundcloud/collections/{cid}/update` `{dry_run, remove_adopted?: [sc_id]}` → job. 409: Rekordbox open (not for dry run), download job running.
- `POST /api/soundcloud/collections/update-all` `{dry_run, confirmed: [cid]}` — Auto runs; Review runs only if listed in `confirmed`, else `skipped: "needs_review"`; Off never.
- `GET /api/soundcloud/collections/jobs/{job_id}` — phase, done / total, failed, waiting, list adds, remainder.
- `GET /api/soundcloud/collections/sync/status` — on / running / idle reason / stop reason / calls today.
- M3: `GET|PUT /api/soundcloud/genre/aliases`, `GET /api/soundcloud/genre/queue`, `POST /api/soundcloud/genre/queue/resolve`, `GET /api/soundcloud/genre/reach`, `POST /api/soundcloud/genre/preview`, `POST /api/soundcloud/genre/backfill` `{dry_run}`, `GET /api/soundcloud/genre/backfill/runs`, `POST /api/soundcloud/genre/backfill/runs/{run_id}/revert` (404 for a run of another kind, 409 Rekordbox open).
- Changed: `/sync`, `/sync-all` (registered → mirror; answer keys kept; no `masterPlaylists6.xml` → old path + `mirror: false`), `/download-playlist` (+ `job_id`), `/merge` (409 on a mirror), `/playlists` (+ `collection_id`, `mode`, stored likes total).
- Settings: typed `SetReq` fields for each new key (`app/main.py:510`), values checked; `/api/soundcloud/settings` unchanged.

### Frontend (React)
- `CollectionControls.jsx`: mode, status line, Update. `collectionStatus.js`: text of the status line. `UpdateReviewModal.jsx`: to load / already there / removed; confirm list for Update all. `GenreRoutingPanel.jsx`: M3.
- `SoundCloudSyncView.jsx`: cards, Update all, background badge. `SettingsNetwork.jsx`: 2 switches + removal choice; defaults in `SettingsView.jsx:106-110`.
- Calls via `frontend/src/api/api.js`, messages `useToast()`, questions via the confirm dialog.

### Tauri (Rust commands)
- None.

### CLI / sidecar logs
- Markers → `## Telemetry`. Probe script prints JSON counts, no titles, no token.

## Telemetry

- `op=sc_collection_refresh cid=%s kind=%s new=%d removed=%d calls=%d full=%s`
- `op=sc_collection_update cid=%s downloads=%d linked=%d waiting=%d failed=%d added=%d elapsed=%.1f`
- `op=sc_collection_bg collections=%d calls=%d stop=%s`
- `op=sc_rate_stop bucket=%s reset_at=%s`
- `op=sc_import_waiting sc_id=%s`
- `op=sc_genre_backfill run=%s planned=%d applied=%d dry_run=%s`
- User-visible: status line, Update message, background badge, review count. Never logged: token, `secret_token` URL, titles.

## Test Plan

| ID | Layer | Test file | Case | Covers (Threat / OQ / Step) |
|---|---|---|---|---|
| TP-01 | py | `tests/test_sc_import_guard.py` | live + Rekordbox open → no import, no list write, row `import_failed` + reason, file kept; closed → retry imports without download; XML mode → no process scan | Step 1, T4 |
| TP-02 | py | `tests/test_artist_store_schema.py` | old file → new tables, artist rows + favourites same; id from SC id survives a rename; one list for two collections refused; doubles in an old file → logged, no crash; drop + version step → next open migrates again | Step 2, T10, OQ4, Migration, Rollback |
| TP-03 | py | `tests/test_soundcloud_downloader_security.py` | `_sanitize_name` + `_build_save_path`: `..`, `CON`, `con.txt`, `a/../b`, `C:\x`, NUL → path stays below the SC folder | T11 |
| TP-04 | py | `tests/test_soundcloud_api.py` | two walks in a row keep 0.7 s (fake clock); `Remaining: 0` → answer used, next call stops; 429 with 3,600 s → stop, no sleep; without the options artist calls behave as today | Step 3, T7, T8 |
| TP-05 | py | `tests/test_soundcloud_api.py` | 3,001 likes complete; 106 + 3,000 ≤ 123 calls; foreign `next_href` stops, token not sent; failed page raises, never `[]` | Step 4, T1, OQ1, Perf 1-2 |
| TP-06 | py | `tests/test_soundcloud_api.py` | unchanged → ≤ 3 calls; 1 new like → 1 page; rising or missing `liked_at` → full walk; second full walk < 24 h refused unless clicked | Step 4, T7, OQ6, Perf 3-4 |
| TP-07 | py | `tests/test_sc_collections.py` | register: own playlists + Likes, mode Review; preview / blocked kept as "not loadable"; private own track counted | Step 6, OQ1 |
| TP-08 | py | `tests/test_artist_catalogue.py` | the 6 executed cases of 2026-12-02 with 10 s veto; unknown length no veto; ISRC hit no veto; defaults = artist behaviour | Step 5, T6, OQ11 |
| TP-09 | perf | `tests/test_sc_collections.py` (`slow`) | 3,000 × 5,075: ≤ 5 s, ≤ 50 MB; 20 new ≤ 300 ms; log of a full run has no token / `secret_token` | Step 6, T13, Perf 5-6 |
| TP-10 | py | `tests/test_sc_collection_projection.py` | own list `Underground` never taken, `SC_Underground` adopted; `SC_❤️ Liked Tracks` adopted; fresh → `Likes`; user's own `Likes` not taken; 2nd run 0 writes ≤ 200 ms; 0 owned → no list | Step 7, T5, OQ2, OQ3, Perf 7 |
| TP-11 | py | same | two SC lists of one title → two lists; SC rename → name kept + reported; own rows untouched; order = SC order | Step 7, T10 |
| TP-12 | py | `tests/test_artist_projection.py` rerun + new row | artist sync + report keys same with collection rows present | Step 7, Goal 7 |
| TP-13 | py | `tests/test_sc_collection_projection.py` | Rekordbox opens at list 2 → list 1 written, 2 not, `aborted`; dry run with Rekordbox open works, 0 writes | Step 7, T4 |
| TP-14 | integration | `tests/test_sc_collection_routes.py` | fake downloader calls `on_complete` early, import later → list + 1 in the **same** run; 1 new of 200 → 1 download; no Album from the title; max 1 analysis; 103 missing → 100 + remainder 3; stuck track → failed after the limit | Step 8, OQ13, Perf 8-9 |
| TP-15 | py | same | every new POST / PUT without session → 401; job record in the artist job store; merge possible during the download phase | Steps 8, 9, 17, 20, T12 |
| TP-16 | py | same | Update + Rekordbox open → 409, dry run → 200; second Update → 409; update-all: Auto runs, Review without `confirmed` skipped, Off never | Step 9, T4 |
| TP-17 | py | `tests/test_sc_playlist_sync.py` | `/sync`, `/sync-all` keep keys, write the bound list, no second `SC_`; no `masterPlaylists6.xml` → old path, `mirror: false`; `/download-playlist` → job | Step 10, T10 |
| TP-18 | py | same | `/merge` into or deleting a mirror → 409, nothing changed; other merges as today | Step 10, T10 |
| TP-19 | js | `collectionStatus.test.js` | new / removed / never / failed / sign in again / limited until / waiting for Rekordbox / deleted on SoundCloud | Step 11 |
| TP-20 | e2e | library copy, UI agent | cards, Update, review window, Update all with confirm; Likes card costs 1 page and shows the stored total; 0 console errors | Step 11, Goal 7 |
| TP-21 | py | `tests/test_sc_collection_routes.py` | settings: 3 new keys typed, bad value 422, old file without them → defaults | Step 12 |
| TP-22 | py | `tests/test_sc_collection_background.py` | off = 0 calls; < 6 h = 0 calls; 60 per pass, rest next pass; likes 100 / day; expired login → `not_connected`, 0 marks; D1 off → 0 downloads + 0 writes; on → Auto only, ≤ 25 | Step 12, T7, OQ12 |
| TP-23 | owner-run | library copy + Rekordbox | after Update: lists visible, order right, nothing doubled | Goal 1 |
| TP-24 | py | `tests/test_sc_collections.py` + `…_projection.py` | failed / cut fetch → 0 removals; `report` → 0 writes; `drop` → only `sync` rows; adopted only when ticked; 30 rows at once → asks; file + library row stay; blocked ≠ removed; deleted playlist → list kept, mode Off | Step 13, T5, T9, OQ5 |
| TP-25 | e2e | library copy, UI agent | removed part, ticks, setting | Step 14 |
| TP-26 | js | `collectionStatus.test.js` | removal texts | Step 14 |
| TP-27 | owner-run | `scripts/dev/sc_collection_probe.py` | hit rate, order, headers recorded; go / no-go noted | Step 15, OQ6, OQ17 |
| TP-28 | py | `tests/test_sc_genre_routing.py` | tag splitting, control chars, 64 / 30 caps; alias to an unknown Genre refused; row caps | Step 16, T2, T3, OQ8 |
| TP-29 | py | same | exact > alias > proposal only; unknown → list, Genre empty; filled Genre never changed; p95 ≤ 5 ms | Step 16, T14, OQ8, OQ9, Perf 10 |
| TP-30 | py | `tests/test_soundcloud_api.py` | collection download writes resolved Genre; Comment kept; single download as today | Step 18, OQ13 |
| TP-31 | py | `tests/test_sc_genre_routing.py` | tree fixture: Genre list, MyTag list, static list → right class; "0 lists" shown; 100 × 38 ≤ 500 ms; settings: both M3 keys typed, bad value 422, old file without them → defaults | Step 17, Goal 6, OQ7, Perf 11 |
| TP-32 | e2e | library copy, UI agent | panel: list, aliases, reach, backfill dry run, Undo | Step 19 |
| TP-33 | py | `tests/test_sc_genre_routing.py` | dry run 0 writes; apply → journal with kind; run listed here, not in the fixer; revert restores; foreign run → 404; stop + resume; ≤ 100 calls / min (fake clock) | Step 20, T14, OQ10, Perf 12 |
| TP-34 | owner-run | library copy + Rekordbox restart | routed track appears in its `Genres` list | OQ16, Goal 5 |

## Task Queue

<!--
Small, individually-committable implementation tasks. Written by research-plan (Stage 3),
approved by the user at the Approval Gate. research-implement works ONE task per branch:
routine/<slug>-task-<N>. 1 task = 1 feature = 1 PR. Tick - [x] when the PR is merged.
Keep tasks small — a task too big to review in one PR must be split.
Each task should map back to a Step in ## Implementation Plan and have ≥1 row in ## Test Plan.
-->

Task number = step number.

**M1 — mirror + only new tracks + background look**
- [ ] **T-1:** Rekordbox check before the download import — TP-01, TP-03
- [ ] **T-2:** sidecar tables, ids from the SC id, unique binding — TP-02
- [ ] **T-3:** paced calls + opt-in header stop + call ledger — TP-04
- [ ] **T-4:** listing: own playlists, incremental likes — TP-05, TP-06
- [ ] **T-5:** owned check: length veto, private own tracks — TP-08
- [ ] **T-6:** engine: register, refresh, report — TP-07, TP-09
- [ ] **T-7:** mirror projection, adds only — TP-10 … TP-13
- [ ] **T-8:** Update job: download, wait for the import, short write lock — TP-14
- [ ] **T-9:** collection routes — TP-15, TP-16
- [ ] **T-10:** old sync, download-playlist and merge routes — TP-17, TP-18
- [ ] **T-11:** UI M1 — TP-19, TP-20, TP-23
- [ ] **T-12:** background look + settings — TP-21, TP-22

**M2 — removal**
- [ ] **T-13:** guarded removal, report by default — TP-24
- [ ] **T-14:** UI M2 — TP-25, TP-26

**M3 — genre, only after a "go" of T-15**
- [ ] **T-15:** read-only probe, owner runs it once — TP-27
- [ ] **T-16:** resolver + aliases + review list — TP-28, TP-29
- [ ] **T-17:** reach report, preview, genre routes — TP-31
- [ ] **T-18:** download hook — TP-30, TP-34
- [ ] **T-19:** genre panel — TP-32
- [ ] **T-20:** backfill with run list + undo — TP-33

Order: T-2, T-3 now; T-1 right after the queue branch; T-4 … T-12 in order, after the four branches are on `main`; T-13, T-14 after two weeks of M1 reports; T-15 any time; T-16 … T-20 in order.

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
   - **Revision 3:** `### Goal coverage` table; Goal 6 = report per `Genres` node, Step 17, TP-31.
2. **Goals 1 + 2 — mirror add rests on a callback that fires too early.** `on_complete(…, True, path)` fires at "Downloaded" (`app/soundcloud_downloader.py:1509`); analysis + import run afterwards in a per-track thread (`:1513`, `:1575`, `_auto_import` `:1624`, `update_analysis(local_track_id)` `:1636`, "Completed" `:1658`). Step 7 maps `on_complete` → `local_track_id` → mirror add: the id does not exist yet, so the new track misses the mirror in the same run (TP-06 metric "mirror +1" unreachable) and sequential downloads still overlap analyses.
   - **Revision 3:** Step 8 waits for the end state of each task, not for `on_complete`; TP-14 needs list + 1 in the same run. One analysis at a time comes with the queue branch.
3. **Goal 8 — two writers left.** `/api/soundcloud/merge` creates / fills `SC_<merged_name>` by name and can delete the originals (`app/main.py:7315-7360`) — may hit an id-mapped mirror. Two collections with the same title (own vs liked, or two own playlists) both claim `SC_<title>`; nothing stops two collections binding one Rekordbox playlist.
   - **Revision 3:** one list per collection by unique index (Step 2); second same title → `SC_<title> (2)` (Step 7); `/merge` 409 on a mirror (Step 10); TP-02, TP-11, TP-18.
4. **OQ6 stale.** SoundCloud added `liked_at` to likes list items on 2026-12-02, after the explore fetch (release note https://github.com/soundcloud/api/releases, spec commit https://github.com/soundcloud/api/commit/1432861930178d0578f6a8952bb4905f716278dc). Likes refresh can be incremental with a runtime order check instead of a full walk every 6 h; the T-1 order probe becomes partly redundant.
   - **Revision 3:** Step 4: likes newest first by `liked_at`, order checked at runtime, full walk at most daily; TP-06. Probe keeps only the live check (Step 15).
5. **Threats.** T11's test is a rerun of `tests/test_soundcloud_downloader_security.py`, which has no file-name case (host allowlist, size cap, token routing only; `_sanitize_name` `app/soundcloud_downloader.py:168-186` untested for `..`, `CON`, `/`). Not modelled: user-typed rule / queue strings (no caps; T2 covers SoundCloud strings only); merge-route writes (reason 3); the shared ~100 requests / minute budget (T6 covers the daily likes bucket only).
   - **Revision 3:** T11 has a real file-name test (TP-03; behaviour executed, Findings join 4); T3 user strings; T8 shared 100 / min; T10 merge route.
6. **Migration + rollback.** "Backfill runs → `revert_run`" has no route or UI; `apply_fixes` opens runs without a note (`app/metadata_fixer/applier.py:157`) while the shared undo log is told apart by a JSON `kind` note (`app/artist_store/merge.py:1287-1300`) → a backfill run cannot be found or reverted from any screen. The `DROP TABLE` recipe leaves `schema_version = 4` → re-installed v4 code would skip its migration and hit missing tables.
   - **Revision 3:** backfill has kind note, run list, revert route + Undo (Steps 19, 20, TP-33); rollback = drop tables **and** version step in one transaction (Risks & rollback, TP-02).
7. **Performance.** (a) "Cold refresh ≤ 20 calls" assumes complete inline playlist tracks; today every playlist costs one call (`sync-all` ≈ 110, registry `sc-playlist-sync`), inline completeness unproven (`app/soundcloud_api.py:999` "not just the 20-track preview") → worst case 2 + 15 + 106 = 123. (b) Pacing: only pages of one walk sleep 0.3 s (`app/soundcloud_api.py:213`, `:719`); SoundCloud shares ~100 requests / minute per app → 123 unpaced calls trip a 429 for every SC feature. (c) Owned map "p95 ≤ 2 s" — the reviewer's probe measured 2.8-3.7 s for one full `catalogue.diff` over 3,000 SC rows × 5,042 synthetic local tracks (method + numbers → Findings in the rework). (d) Analysis overlap (reason 2) has no budget.
   - **Revision 3:** 123 calls is the stated worst case; 0.7 s pace across all walks (Step 3); owned map measured again, budget 5 s cold / 300 ms new rows (Findings join 3); 1 analysis at a time.
8. **API / UX.** Missing: backfill run list + revert routes; Update-all confirm contract (which Review collections the user confirmed); merge-route change; legacy `/sync` + `/sync-all` now refuse without `masterPlaylists6.xml` (projection `_require_playlist_xml`, `app/artist_store/projection.py:117-138`) — a visible behaviour change in XML / no-Rekordbox setups; typed `SetReq` fields (`app/main.py:473-515`) + `SettingsView.jsx` defaults (`:101-107`) for the four new keys are absent from Files touched.
   - **Revision 3:** all in `## API / UX Surface`: backfill runs + revert, `confirmed` ids for Update all, `/merge`, old sync without `masterPlaylists6.xml`, `SetReq` + `SettingsView.jsx`.
9. **Test Plan.** Revision-2 behaviours have no row: dry run allowed with Rekordbox open (TP-13 tests only the 409s), `download-playlist` delegation, Likes card = one page + ledger total, Update all by mode, rename report, fresh-library `SC_Likes`. Plus the rows reasons 1-8 need.
   - **Revision 3:** rows added: TP-13 / TP-16 dry run, TP-17 delegation, TP-20 Likes card, TP-16 Update all by mode, TP-11 rename, TP-10 fresh `Likes`; coverage checked by script in round 2.
10. **Task Queue.** With reasons 2, 4 and 7 fixed, T-3 (client pacing + header stop + listing + likes head check) and T-7 (job runner + import wait + lock split + three routes) are no longer one-PR sized → split. T-15 gains the revert route.
   - **Revision 3:** 20 tasks, 1 step = 1 task; T-3 → T-3 + T-4, T-7 → T-8 + T-9 + T-10; revert in T-20.
11. **Risk mitigations.** (a) Step 7 holds `_artist_job_lock` (master.db writers, `app/main.py:1552`) for up to 100 downloads × 900 s timeout (`:1896`) → artist merge / projection blocked for hours; the artist hub keeps downloads on `_artist_download_lock` on purpose (`:1897-1900`). (b) Step 3 changes `_sc_get` for every caller and raises on a valid 200 with `Remaining: 0` → artist hub + downloader regress; make it opt-in. (c) Background pass on an expired login: no stop rule stated (artist pass stops with `not_connected`, `app/artist_store/sync.py:112`). (d) Update trims to 100 and reports the rest while the artist batch refuses > 100 (`app/main.py:2967-2980`) — deviation not stated. (e) Playlist deleted on SoundCloud: mirror fate unstated. (f) Adopted legacy `SC_` rows never count as "added by the sync" → removals on SoundCloud never leave an adopted mirror.
   - **Revision 3:** (a) download lock for downloads, write lock only for the list (Step 8); (b) header stop opt-in (Step 3); (c) `not_connected` (Step 12); (d) cap difference stated (Step 8); (e) + (f) Step 13: list kept + mode Off; adopted rows removable after a tick.

Non-blocking: label liked playlists + backfill as derived in the goal table; ledger keeps only what diff, routing and report need (no stream URLs).
- **Revision 3:** both done (Goal coverage, Step 2).

Unticked boxes above → answered by: goals 1, 2, 3; open questions 4 + status block; threat tests 5; migration + rollback 6; performance 7; API / UX 8; test plan 9; task sizing 10; risk mitigations 11; rollback path 6.

### 2026-12-28 — round 2 (plan revision 3) — PASS
- [x] Plan addresses all goals (sub-genre half named as deferred, with the reason)
- [x] Plan matches `## Original Idea` — no scope-creep (removal + backfill labelled derived)
- [x] Open questions answered or deferred
- [x] Prior Art referenced — no duplicated past work
- [x] Threat Model present + each threat has a test
- [x] Migration Path present + rollback documented
- [x] Performance Budget set + worst-case scenario documented
- [x] API / UX Surface enumerated for every layer touched
- [x] Telemetry defined for shipped behavior
- [x] Test Plan covers every Threat + every Step + every Perf row
- [x] Task Queue items are small + independently committable + reference Steps + Tests
- [x] Dependencies audited — no new libs
- [x] Risk mitigations defined
- [x] Rollback path clear
- [x] Affected docs identified

**Self-review: same worker wrote the plan and checked it. No second reader yet.**
- **By script:** 20 / 20 steps, 14 / 14 threats, 12 / 12 perf rows have a test row; 34 / 34 test rows belong to a task; OQ14 + OQ15 have none (answered, nothing to build). Every `file:line` of the plan printed from `0af659d1` and compared with its sentence.
- **Found and fixed in this round:**
  1. A new registry status for "waiting for Rekordbox" would lock the track out after a rollback (`app/soundcloud_downloader.py:1274` retries two words only) → uses `import_failed`.
  2. T-1 and the queue branch change the same functions → order changed.
  3. Rollback left `playlist` / `likes` rows in `collections` → deleted in the same transaction.
- **Not checked:** no code run for the plan except the owned-map timing + the file-name probe; the four branches were read, not tested together.

## Approval Summary

Your SoundCloud Likes and own playlists become Rekordbox playlists that keep themselves up to date. Only tracks you do not have yet are loaded.

- **What you'll notice:** one "Update" button per collection and one for all; a line that says what is new; a review list if you want one; an optional look every 6 hours.
- **Not included:** subgenres. 18 of your 26 smart genre lists need a MyTag, which the app cannot write yet. 8 can be filled by genre.
- **Risks:** a wrong match could skip a track, so length is checked too. SoundCloud limits requests, so the first run takes longer.
- **Scope:** 20 small tasks in three parts, large effort, medium risk. Four open SoundCloud branches come first.
- **Undo:** switch it off. Playlists and files stay.

**Your decisions (recommendation first):**
1. **Names:** keep "SC_…" for playlists, new Likes list called "Likes". Or plain titles.
2. **Removed on SoundCloud:** only report it. Or take it out of the playlist. Files always stay.
3. **Background:** only look. Or also load.
4. **Genres:** fill empty ones only, and only build this if one test read with your login shows enough hits. Or leave genres out.

## Mockup

### UI — mockup file
- `docs/research/mockups/soundcloud-collection-sync.html` — four screens: collection list with status, mode and Update; review list before an update; three settings; genre panel (last part). Static page, nothing clickable.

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

- Code (`0af659d1`): `app/soundcloud_api.py:1683` (sync engine), `app/soundcloud_downloader.py:1291` (dedup gate), `app/live_database.py:937`, `:961` (smart-list read), `app/artist_store/` (store, catalogue, projection), `frontend/src/components/SoundCloudSyncView.jsx`
- External docs: https://github.com/soundcloud/api (OpenAPI `openapi/api.yaml`), https://developers.soundcloud.com/docs/api/rate-limits, https://github.com/soundcloud/api/releases, https://github.com/scdl-org/scdl
- Related research: library-artist-hub, downloader-unified-multi-source, download-format-setting, soundcloud-persistent-login, external-track-match-unified-module
- Supersedes: none
- Superseded by: none
