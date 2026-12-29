# Research & Implementation Pipeline — INDEX

Live dashboard. Each entry mirrors a file under `docs/research/{research,implement,archived}/`. Update on every `git mv`.

Format per line:
`<state>_<slug>.md — one-line hook (YYYY-MM-DD)`

The approval gate (`approvalgate_`) waits on the user — see "The One Gate" in `README.md`.

If this index drifts from the file system, the file system wins — re-derive with `ls docs/research/*/` or `python scripts/pipeline_status.py`.

---

## research/

### idea
_(none)_

### drafting
- [drafting_performance-overhaul.md](research/drafting_performance-overhaul.md) — Speed & efficiency overhaul; Stage-1 pre-filled from 9-agent perf investigation (48 hotspots: no list virtualization, unpaginated `/api/library/tracks`, unmemoized always-mounted views, blocking USB export+scan, event-loop waveform, 30s blocking startup); 16 OQs + 8-agent research plan queued for research-explore (2026-06-09). 3 backend quick wins shipped outside pipeline on `claude/perf-backend-quickwins` (mappings cache, import-dedup resolve memo, `/api/library/tracks?light=true`) — see Lifecycle (2026-10-11)

### exploring
- [exploring_mobile-companion-ranking-app.md](research/exploring_mobile-companion-ranking-app.md) — Mobile companion (PWA M1); wave-2 GAPS narrowed (CORS para corrected, 3/3 stale main.py refs refreshed+PASS, Phase-2 prereq now past GATE A); remaining blocker = OQ14+OQ7 user sign-off only; stays exploring_ (2026-05-29)
- [exploring_linux-dj-workflow.md](research/exploring_linux-dj-workflow.md) — Linux end-to-end DJ workflow — SoundCloud → analysis → CDJ-3000 USB without Rekordbox; gap analysis 2026-05-13 (Win32-only USB detection, drive-letter paths, sidecar name case, no non-Windows Rekordbox path). Ported from `claude/quirky-jepsen-9bb229@a675ab9` (2026-10-11)
- [exploring_tooling-pnpm-migration.md](research/exploring_tooling-pnpm-migration.md) — von npm auf pnpm 11.x wechseln; npm-touchpoint inventory + Options, leaning Option A (workspace); hard gate Q2 = real `pnpm install` + frontend build proof. Ported from `claude/clever-moser-b881be@2a5e0d4` (2026-10-11)
- [exploring_soundcloud-collection-sync.md](research/exploring_soundcloud-collection-sync.md) — SoundCloud Collection Sync: likes + playlists mirrored into Rekordbox, incremental download, SC genre/`tag_list` routed into the user's Genres smart-list tree; follow-up carved out of `accepted_library-artist-hub` (`collection_kind`). Stage 1 interactive + Idea-Verifier PASS; wave-1 codebase surface banked (half-built `SoundCloudSyncEngine` to absorb, likes capped at 500 on a deprecated endpoint, `tag_list` dropped, live mode already parses RB smart-list rules); 17 OQs (3 empirical, owner machine), 5-agent plan → ready for `research-explore` (2026-09-16)
### evaluated
- [evaluated_library-format-converter.md](research/evaluated_library-format-converter.md) — Library-wide format converter; wave 2 closed all 3 blockers (proof script `fdb461c`, AAC priming empirical A/B sample-identical, path-write via direct rbox `update_content`), 6 adversarial concerns addressed/carried-forward, citation MIXED non-load-bearing, V-PASS round 2, 3 options (A/B/C) + Recommendation = Option A (full engine, sister-doc unblocks) with 4 commit-blockers for draftplan_. **Code shipped in `2fc2720`, `4dbe461`, `408452b` (on `main`; MP3 320k-CBR fix `2572f8a` on PR #58); awaiting owner sign-off -> archived/implemented_** (2026-10-11)
- [evaluated_soundcloud-persistent-login.md](research/evaluated_soundcloud-persistent-login.md) — Persistent SoundCloud login; Recommendation = Option A (backend-owned silent refresh), built as artist-hub T-19 (`app/soundcloud_auth.py`). **Code shipped in `cb414fa`, `52771e9` (PR #58, not yet on `main`); awaiting owner sign-off -> archived/implemented_** (2026-10-11)
- [evaluated_waveform-overhaul.md](research/evaluated_waveform-overhaul.md) — Waveform Overhaul: display styles × fixed palettes, 3 → 4/6 bands. Recommendation = Option B (one renderer, 3 bands from Rekordbox `PWV7`, Ranking + track editor); N bands = Option C after a mockup. Waits for the track-editor PRs + full-mode removal

### parked
_(none)_

---

## implement/

### draftplan
_(none)_

### review
_(none)_

### approvalgate ⛔ THE GATE
- [approvalgate_toast-notification-ux.md](implement/approvalgate_toast-notification-ux.md) — ⛔ **AWAITING /approve** — One toast host: equal messages merge into one box with a counter, 3 visible, top right, errors with details; then silent failures, "could not load" lines, job end in the import bar, undo. Task 1 alone solves the idea; mockup `mockups/toast-notification-ux.html` (2026-12-26)
- [approvalgate_metadata-genre-normalization.md](implement/approvalgate_metadata-genre-normalization.md) — ⛔ **AWAITING /approve** — Clean up genre names: report of spelling variants / synonyms / own names, user-picked merges, undo per run. Reuses bundled genre atlas + Name Fixer engine, no new dependency; library split not measured yet = Task 1 (2026-12-26)
- [approvalgate_own-rekordbox-db-layer.md](implement/approvalgate_own-rekordbox-db-layer.md) — ⛔ **AWAITING /approve** — Own Rekordbox DB layer instead of rbox ("Airbox"): in-repo Python package `app/rbdb/` on `sqlcipher3` for `master.db` (RB 6/7) + stick `exportLibrary.db` built from schema; parity with today's 36 + 42 rbox methods, then the writes rbox lacks (delete, My Tags, cues, smart-list update, history, play count); tri-state backend switch (stored `auto`, flips in code) + verified backup per write session (5 newest + 8 weekly + pinned pre-rbdb baseline) + read / write parity + owner Rekordbox checks before any default flips; 20 tasks, XL, risk medium; gate decisions D0 scope (B full replacement, answers `eigene-db-schicht-umfang`), D1 `sqlcipher3` 0.6.5, D2 in-repo, D3 two keys out of the repo, D4 ~7 owner sessions offline, D5 drop `rbox-upgrade`; Plan-Reviewer round 3 PASS, PR #142 review round 1 fixed (2026-12-17)
- [approvalgate_sound-component-sorting.md](implement/approvalgate_sound-component-sorting.md) — ⛔ **AWAITING /approve** (revision 5.1) — Sort by sound components; user judged plan 4.1 good and asked for more features from the collected data → rework D + E: ≈ 16 more values (kick pitch, off-beat / rolling bass, one-note bass, big drop, longest stretch without the main part, bars after the last drop, …), 3 more kinds (Kick, Groove, Klang gesamt), 4 filters incl. mix partner, ≤ 33 ms extra per track, no new dependency; 8 gate decisions confirmed at defaults 2026-11-22; Plan-Reviewer PASS round 7 (2026-11-22)
- [approvalgate_recording-booth.md](implement/approvalgate_recording-booth.md) — ⛔ **AWAITING /approve** (re-planned) — DJ-set recorder; **lead model now DDJ-GRV6** (4-channel / STEMS-native / GROOVE CIRCUIT + Sound-Color/Beat-FX + 4 decks) after gate-reject 2026-06-02. Plan re-scoped: GRV6 outline + full control map (stem-ISO/drum/FX), spike 1c extended (EQ + stem-ISO/sound-color/GROOVE-CIRCUIT on-the-wire), 4-deck timeline, 4-channel meters; mockup rebuilt 4-channel GRV6; 16 tasks (3 spikes + 10 core + 3 video); capture unchanged (class-MIDI → `midir`); live track-id unmet (PDL=Export-only) → post-hoc reconcile (2026-06-02)

### rework
_(none)_

### accepted
- [accepted_downloader-unified-multi-source.md](implement/accepted_downloader-unified-multi-source.md) — Unified multi-source downloader: owner sign-off granted; integrated with parallel research (matching delegated to `external_track_match`, auth via `require_session`, `quality_engine` reuse). Ready for `inprogress_` (2026-05-21)

### inprogress
- [inprogress_library-quality-upgrade-finder.md](implement/inprogress_library-quality-upgrade-finder.md) — Better file for a C/D track: folder scan, candidates measured by the quality audit, accept/reject (T-10, backend done, no UI yet); measuring T-3..T-9 = `quality-tiers-audit`; swap (T-11) and librosa bump (T-1) open; branch `feat/quality-upgrade-candidates` (2026-12-26)
- [inprogress_recommender-rules-baseline.md](implement/inprogress_recommender-rules-baseline.md) — Teil 1 ranking baseline, local mode: `GET /api/recommend/local` on `feat/recommend-local-rules`; open: T-2 `pytest-benchmark` (user), T-6 SoundCloud route (2026-12-26)
- [inprogress_import-panel-convert-backup.md](implement/inprogress_import-panel-convert-backup.md) — Import panel: 'Convert on import' (target / bitrate / sample rate) + 'Backup originals' wired to both import routes, conversion through the Format-Converter helpers before the import, originals into a configurable backup folder (`import_backup_dir`, default `~/Music/LMS Import Originals`), quality numbers only for existing files; approved in chat by the user 2026-12-17 (decision `import-panel-einstellungen`, option A); branch `feat/import-panel-convert-backup`; T1-T4 done, API proof on the library copy (14 imports, 11 originals sha256-identical), UI check open. **Still `inprogress_` — promotion needs owner sign-off** (2026-12-22)
- [inprogress_smart-playlists-rekordbox-format.md](implement/inprogress_smart-playlists-rekordbox-format.md) — approved by the user 2026-12-26, Task 1 (rule model + codec) merged with PR #177, Task 12 (owner sandbox helper) with PR #185, Task 2 (one evaluator) with PR #199, Task 9 (frontend rule model) on `feat/smart-list-model-js` — Smart playlists in Rekordbox's own format: app lists become real Rekordbox intelligent playlists (rbox, Attribute 4 + SmartList XML; rule `Id="0"` + new internal ID per edit until `own-rekordbox-db-layer` T12, then in place), Rekordbox lists editable with their "Update automatically" box kept, every export evaluates at export time (stick = static playlist, as Rekordbox), editor with all 23 Rekordbox properties; 12 tasks, 5 gate decisions (defaults listed), owner checks in a sandbox (Step 8.0, PC offline, ≈ 2–3 h) gate the write PRs; Plan-Reviewer PASS round 2, PR #140 review round 1 fixed; mockup [`smart-playlists-rekordbox-format.html`](mockups/smart-playlists-rekordbox-format.html) (2026-12-17)
- [inprogress_library-duplicate-fingerprint.md](implement/inprogress_library-duplicate-fingerprint.md) — Duplicate finder: transcoding-robust sub-band hash fingerprint (MP3/AAC/trim), per-file cache, cancellable scan with progress, exact / other-encode / possible classes; built autonomously on branch `feat/duplicate-finder-fingerprint` (2026-12-02), PC-proven, PR #138 (2026-12-10). **Still `inprogress_` — promotion needs owner sign-off**; live merge waits on decision 5
- [inprogress_library-extended-remix-finder.md](implement/inprogress_library-extended-remix-finder.md) — Extended/Club/Long-version finder: own library first, then SoundCloud (read-only search); backend + routes built on `feat/extended-remix-finder`, scores not calibrated (gold set = user), no UI yet (2026-12-26)
- [inprogress_usb-metadata-sync-modes.md](implement/inprogress_usb-metadata-sync-modes.md) — USB metadata sync modes: smart (side that changed since the last sync wins, conflicts newest-wins), manual PC is Main / USB is Main (stick -> `master.db`), category choice (ratings / colour / comment / hot cues / memory cues / beat grids); approved in chat by the user 2026-12-01 (decision point 7); branch `feat/metadata-sync-modes`; T1-T7 done, PC test 171/171 + UI check, PC re-proof after the PR #141 review on the library copy. **Still `inprogress_` — promotion needs owner sign-off** (2026-12-23)
- [inprogress_xml-cleaner-clean-copy.md](implement/inprogress_xml-cleaner-clean-copy.md) — XML Cleaner: defect report of a Rekordbox XML, fix preview, clean copy next to the original (original + library untouched); approved in chat by the user 2026-12-17; branch `feat/xml-cleaner-clean-copy` (2026-12-19)
- [inprogress_tools-nav-and-label-button.md](implement/inprogress_tools-nav-and-label-button.md) — Smart Rename + Batch Comment as Utilities tabs (`util-rename` / `util-comments`), label-playlist button back in the playlist sidebar header; approved in chat by the user 2026-12-01 (decision points 3 + 6); branch `feat/tools-nav-label-button`; T1-T3 done, PC-tested on a library copy (API + UI); review fixes 2026-12-10 (Library view + Artist Hub reload, too-long preview). **Still `inprogress_` — promotion needs owner sign-off** (2026-12-10)
- [inprogress_download-format-setting.md](implement/inprogress_download-format-setting.md) — AIFF default + 6-target dropdown (Option A); Tasks 1-4 done on `feat/download-format-setting` (PR #128), PC-tested (4 real downloads + UI). **Still `inprogress_` — promotion needs owner sign-off** (2026-12-01)
- [inprogress_usb-onelibrary-track-limit.md](implement/inprogress_usb-onelibrary-track-limit.md) — lift 16-track USB export cap (B9); approved 2026-11-22 (Option A, rbox 0.3.1 bump = follow-up); merged to `main` via PR #88 (2026-11-22). **Still `inprogress_` — promotion needs owner sign-off**; real CDJ-3000 check open
- [inprogress_external-track-match-unified-module.md](implement/inprogress_external-track-match-unified-module.md) — **CRITICAL PATH**: sister-doc prereq for 3 other features (remix-detector, extended-remix-finder, quality-upgrade-finder). **Module T-3..T-9 SHIPPED** (`app/external_track_match.py` — parse_version_tag/extract_title_stem/fuzzy/fingerprint); T-1 corpus scaffold + T-10 SC delegate (`LocalTrackIndex` moved in, 10 s veto kept) + T-11/T-12 on `feat/external-track-match-delegate`; only T-2 (owner labels >= 200 titles) open (2026-12-01)
- [inprogress_analysis-remix-detector.md](implement/inprogress_analysis-remix-detector.md) — Variant detector M1/M2/M3; sidecar `variants.db`. **T-2 schema + T-3 detector SHIPPED** (classify/cluster/canonical-pick, consumes external_track_match, 15 tests green); T-1 corpus + T-4 routes + T-5 hook/CLI `[ ]` (2026-05-30)
- [inprogress_analysis-underground-mainstream-classifier.md](implement/inprogress_analysis-underground-mainstream-classifier.md) — 2D-Display + SC 0.80/Spotify 0.20 aggregate; ECDF carve-out; **T1-T3 `app/popularity_engine.py` SHIPPED** (sidecar store + migrate framework + CRUD, 10 tests green); T4+ `[ ]` for `research-implement` routine (2026-05-29)
- [inprogress_recommender-taste-llm-audio.md](implement/inprogress_recommender-taste-llm-audio.md) — Taste-aware recommender (Teil 2); M1 Option-A centroid / M2 embedding-benchmark / M3 LLM-explain; **T1 `app/db_taste.py` SHIPPED** (sidecar taste-vector store, 7 tests green); T2+ blocked on sister vector + Teil-1 plays (2026-05-29)
- [inprogress_library-artist-hub.md](implement/inprogress_library-artist-hub.md) — Artist Hub (approved 2026-09-04), built on `feat/artist-hub`. **Task queue CLOSED 2026-09-09** — M1 (`1cea04a` store/registry/hub, `0111e4c` All-artists tab, `61ab0d0` merge to master.db+tags + Rekordbox `Artists` folder), M2 (`5599b39` SC catalogue/split/batch download), M2b (`cb414fa` + `52771e9` T-19 persistent login, T-20 name-driven remix-aware identity), M3 (`727abca` T-11 By-Artist retirement, T-11b USB relocation, T-16 discovery, T-17 idle signal + background sync), T-18 doc sync (`ac6533e` + FILE_MAP/CHANGELOG/architecture). Each run adversarially verified by execution; four verify findings fixed pre-commit, two of them able to destroy audio on the stick. **Still `inprogress_` — promotion to `implemented_` needs owner sign-off.** Open gaps: the background-sync call budget is per pass, not per day (re-verified 2026-09-21 — fresh `CallBudget` per pass, no daily cap); the owner must log in to SoundCloud once for a refresh token to exist. **M4 re-opened 2026-09-26** (owner refinement: local attribution incl. remix credits + manual assign/exclude, social links from SC profile + MusicBrainz, links open in the desktop app) — T-21..T-27 done. **M5 added 2026-09-26** (owner refinement 2: download recognizer — known artist, linked song, correct names at download) — T-28..T-32 done (`b4d7da3`..`b0089b0` + doc sync). Branch `claude/loving-goodall-90uf7w`, PR #58 (2026-09-26)
- [inprogress_metadata-name-fixer.md](implement/inprogress_metadata-name-fixer.md) — Artist/title normaliser; T1/T4/T5 on main; **T2/T6/T7/T8 (scan/apply/revert routes + Utilities → Name Fixer UI) + T3 PC parts on `feat/metadata-fixer-m0-m1`**, PC-tested on the library copy; open: T3 hardware/Rekordbox parts, T9/T10 (dep-gated), T7 LLM-suggest (2026-12-01)
- [inprogress_security-mobile-paired-tokens-phase2.md](implement/inprogress_security-mobile-paired-tokens-phase2.md) — Per-device QR pairing (Option A); **T1–T3 SHIPPED** (`auth_db` hashed store, `pairing_store` one-shot codes, `require_session` dual-acceptance; 31 tests green); T4–T7 (routes/Tauri/UI) `[ ]` for `research-implement` routine (2026-05-29)
- [inprogress_quality-tiers-audit.md](implement/inprogress_quality-tiers-audit.md) — Quality audit A-D: spectral scan (resumable, own store `quality_audit.db`), tier = worse of paper + spectrum, flags converted/inflated/check, override, spectrogram, re-format plan; built autonomously on `feat/quality-audit-spectral` (2026-12-02)
- [inprogress_db-write-lock-retrofit.md](implement/inprogress_db-write-lock-retrofit.md) — `_db_write_lock` on every writer: wrapped per class by method name instead of a hand-kept list + AST guard over all rbox write calls. Built 2026-12-24 (Option B confirmed by the user 2026-05-29); open: user sign-off for `archived/` (2026-12-24)
- [inprogress_recommender-similar-tracks.md](implement/inprogress_recommender-similar-tracks.md) — LOCAL-ONLY similar-tracks; 4 named slice BLOBs; GATE C PASSED 2026-05-29; T-1..T-3 built (vectors, store, analysis hook), T-4..T-12 open (2026-12-26)

### blocked
_(none)_

---

## archived/

### implemented
- [implemented_security-api-auth-hardening_2026-05-17.md](archived/implemented_security-api-auth-hardening_2026-05-17.md) — **PRIORITY-1** Phase-1 Bearer auth (84/85 mutation routes gated; SHUTDOWN_TOKEN deleted; Tauri stdout+file token handoff; 219+ tests pass). Phase 2 (paired-device tokens + QR pairing) carved out as future doc. (2026-05-17)
- [implemented_security-secrets-compare-digest-codebase-audit_2026-05-17.md](archived/implemented_security-secrets-compare-digest-codebase-audit_2026-05-17.md) — safe_compare helper + require_session refactor; 5 fragility cases covered (commit 8498937, 52+ tests). (2026-05-17)
- [implemented_security-rate-limit-design_2026-05-17.md](archived/implemented_security-rate-limit-design_2026-05-17.md) — Custom token-bucket (180 LoC) + @rate_limit on shutdown/restart/sc-auth-token (steady=5/min, burst=10, key_mode=both); 253+ tests pass. (2026-05-17)
- [implemented_security-pydantic-extra-allow-blob-write_2026-05-18.md](archived/implemented_security-pydantic-extra-allow-blob-write_2026-05-18.md) — SetReq caps (8KB/64/256/256KB) + @model_validator + SettingsManager._sanitize_loaded; 21 new tests; 285+ pass (2026-05-18)
- [implemented_security-error-handler-exc-info-leak_2026-05-18.md](archived/implemented_security-error-handler-exc-info-leak_2026-05-18.md) — RedactingFormatter + safe_error_message_str helpers; widened path list (EXPORT_DIR/MUSIC_DIR/TEMP_DIR); 4 redaction tests; 285+ pass (2026-05-18)
- [implemented_security-api-file-reveal-sandbox_2026-05-18.md](archived/implemented_security-api-file-reveal-sandbox_2026-05-18.md) — /api/file/reveal sandboxed via validate_audio_path; 7 platform+sandbox tests; 285+ pass (2026-05-18)
- [implemented_security-cors-allow-credentials-tightening_2026-05-18.md](archived/implemented_security-cors-allow-credentials-tightening_2026-05-18.md) — CORS wildcards→explicit lists (Phase A) + bearer-only rule + Phase B (allow_credentials=False, sentinel cookie deleted, withCredentials=false) both SHIPPED; 285+ pass (2026-05-18, Phase B 2026-05-19)

### superseded
- [superseded_api-route-auth-model_2026-05-21.md](archived/superseded_api-route-auth-model_2026-05-21.md) — Route-auth gap (spun off from downloader OQ-A); superseded by the shipped security-api-auth-hardening (`app/auth.py` + `require_session`) (2026-05-21)

### abandoned
_(none)_

---

## How to update

When a doc changes state:
1. After `git mv` (or `mv` for new files), move its line to the new section
2. Update the date at the end of the line
3. If the file moved across stages (e.g. `research/` → `implement/`), also update the markdown link path

Work-state → work-state moves are done by routines. Approval-gate → work-state moves are done by the user (`/approve`, `/reject`). `/pipeline` shows the live state without reading this file.
