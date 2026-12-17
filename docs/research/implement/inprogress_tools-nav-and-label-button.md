---
slug: tools-nav-and-label-button
title: Smart Rename + Batch Comment as Utilities tabs; label-playlist button back
owner: claude
created: 2026-12-01
last_updated: 2026-12-10
tags: [frontend, utilities, playlists, labels, metadata]
related: []
supersedes: []
superseded_by: []
---

# Smart Rename + Batch Comment as Utilities tabs; label-playlist button back

> Caveman+. Light research-first: two small UI decisions, approved in chat, no plan stages. Only sections that carry facts.

## Lifecycle

- 2026-12-01 — `implement/inprogress_` — created directly in inprogress_; approved in chat by the user 2026-12-01 (decision list points 3 + 6); built on `feat/tools-nav-label-button`

## Original Idea (verbatim — never edit)

User in chat, 2026-12-01, answering the open-decision list:

"Drittens. Ja. Das sollte mit aufgenommen werden. ... Sechstens. Ja, ich glaube, ein Knopf."

Context (not the user's words): point 3 = Tools view (Smart Rename, Batch Comment) into the navigation; point 6 = a button for the auto label playlists (`POST /api/library/smart-playlists`).

## Prior Art

- Registry `batch-rename-comment` (`docs/features/metadata.toml`): backend fixed + PC-tested 2026-11-28; todo "ToolsView in die Navigation hängen - ohne UI kein getestet".
- Registry `auto-label-playlists` (`docs/features/library.toml`): route idempotent since 2026-11-28; todo "UI-Button fehlt seit aad67cd".
- `FormatConverterView.jsx` = sibling Utilities tool page (header, warning card, scope card, preview card) — layout reused.

## Problem

- `ToolsView.jsx` lazy-imported in `main.jsx`, never rendered → `/api/tools/rename` + `/api/tools/batch-comment` unreachable.
- `handleSmartPlaylists` (`PlaylistBrowser.jsx`) has no caller since `aad67cd` → label playlists API-only.

## Findings

### 2026-12-01 — codebase
- Utilities workspace = flat `util-<mode>` tabs (`main.jsx` `buildWorkspaces` + `TAB_WORKSPACE`); `UtilitiesView` maps `mode` → tool view or Library-Health list. No sub-tabs by design.
- `ToolsView` carried own tab bar (Duplicates / Rename / Comments). Its duplicate manager = older copy of `DuplicateView` (`util-duplicates`).
- Before `aad67cd` (2026-03-11) sidebar header of `PlaylistBrowser` = Refresh / New Playlist / New Folder / "Generate Smart Playlists". Redesign dropped the 4th.
- `ToolsView` bugs: scope dropdown read `n.children`, tree carries `Children` → playlists inside folders missing; LIB batch comment ~6 min (5072 rows, PC test 2026-11-28) vs axios 10 s default → UI "failed" while backend wrote on; rename always whole library; preview counted streaming rows (`soundcloud:tracks:N`) as renames, backend answers "file not found".
- Route `/api/library/smart-playlists` answers `labels_created/updated/unchanged`, `labels_failed`, `tracks_added`, `legacy_by_artist`, `ok` (`app/services.py` `_generate_label_playlists`). `ok=false` without `labels_failed` = folder `Auto Playlists` not creatable.
- `ToastContext` id = `Date.now()` → two toasts in one ms share the id (one dismiss removes both).

## Recommendation

- (a) Two flat Utilities tabs `util-rename` "Smart Rename", `util-comments` "Batch Comment" → `UtilitiesView` → `ToolsView tool=…`. Layout of `FormatConverterView`; inner tab bar + duplicate copy dropped (`DuplicateView` owns duplicates).
- Rename: scope select (library / playlist) like Batch Comment; live preview from scope rows; only rows whose name changes are sent; streaming rows + empty names shown as skipped.
- Both requests `timeout: 0`.
- (b) Tag button back in the `PlaylistBrowser` sidebar header next to New Folder (old place; result appears in that tree). One toast: new / updated (+tracks) / unchanged / failed.
- No backend change.

## Implementation Plan

### Files touched
- `frontend/src/main.jsx` — edit — 2 Utilities tabs + `TAB_WORKSPACE`, dead `ToolsView` lazy import out
- `frontend/src/components/UtilitiesView.jsx` — edit — route `rename` / `comments`
- `frontend/src/components/ToolsView.jsx` — rewrite — one tool per tab, scope, preview, timeouts
- `frontend/src/utils/renamePattern.js` + `renamePattern.test.js` — edit — `renamePreviewRow` (rename / keep / empty / stream)
- `frontend/src/components/PlaylistBrowser.jsx` — edit — label button + count toast
- `frontend/src/config/constants.js` — edit — `RENAME_PREVIEW_ROWS`, `LIBRARY_TOOL_TIMEOUT_MS`, `LABEL_PLAYLISTS_TOAST_MS`

### Testing
- node:test `renamePattern.test.js` — preview row status + extension rule.
- PC test on own library copy (APPDATA sandbox), Browser pane: rename preview → apply on 3 copied files under `tmp/`; batch comment on 3 tracks; label playlists twice (2nd run changes nothing); fingerprints of real files before/after.

## Task Queue

- [x] T1 Utilities tabs `util-rename` / `util-comments`; ToolsView one tool per tab (scope, preview rows, timeouts) — tests: `renamePattern.test.js` — `50fad48`
- [x] T2 Label-playlist button in the playlist sidebar header + count toast — `97eccd8`, timeout fix `faecca0`
- [x] T3 PC test on the library copy (UI + read-back) + registry (`batch-rename-comment`, `auto-label-playlists`) + CHANGELOG — CHANGELOG `4eca724`, registry + log with this doc

## Implementation Log

### 2026-12-01 — Implementation
- Built: T1 + T2 as planned. Rename preview row logic in `utils/renamePattern.js` (`renamePreviewRow`), toast text in `utils/labelPlaylists.js` (`labelPlaylistsSummary`), both node:test-covered (13 cases).
- Surprised: label run 1 on the library copy took 39.5 s (388 tracks, one rbox write per song, USN +786) → 10 s axios default would have said "failed". `LABEL_PLAYLISTS_TIMEOUT_MS = 0` + start toast.
- Surprised: `regen_maps.py` JS parser never closes a one-line `/** … */` block → next export lost from `MAP_L2.md` (`buildRenameName` was missing). Worked around with a multi-line JSDoc; parser not touched.
- Deviation from plan: none.

### 2026-12-01 — PC test (API, in-process, own library copy, 5045 rows)
- Set: 3 copies of real MP3s under `tmp/navtools_audio`, 3 rows + playlist `NAVTOOLS TEST` in the copy's `master.db`.
- Rename (`%Artist% - %Title% [%BPM%]`): preview = result 3/3; fresh rbox read: the 3 rows point at the new existing files, no other row and no playlist changed.
- Batch comment append on the playlist: 3 changed, exactly those rows; remove: all 5045 rows equal the pre-append read.
- Labels (second master.db-only copy): run 1 39.5 s, 3 new (Mutual Rytm 258, techlab.bp 105, Pure Echo 25 = exactly the label's tracks) + folders `Auto Playlists` › `By Label`; run 2 0.1 s, 3 unchanged, no playlist / row change, USN unchanged.

### 2026-12-02 — PC test (UI, Browser pane, own library copy)
- Backend live on the copy (status path = `tmp/kl/appdata`), `write_tags_to_files=false`; fresh rbox read before = state after the API test.
- Utilities nav: `Smart Rename` + `Batch Comment` between Converter and Low Quality. Scope list 223 entries incl. playlists in folders.
- Rename: library preview 5045 = 4930 rename / 3 keep / 112 no local file (not applied). `NAVTOOLS TEST` + `%Artist% - %Title%`: preview 3, confirm names scope + pattern, toast "Renamed 3 file(s)", result list = preview. Fresh read: exactly the 3 rows → new existing files, old names gone, 0 other rows, 0 playlists.
- Batch comment: append `NAVTOOLS-UI` on `NAVTOOLS TEST` → 3 rows; remove → all 5045 rows equal the pre-append read.
- Labels (main copy): run 1 33.3 s, button disabled meanwhile, toast "3 new, 0 updated (+0 tracks), 0 unchanged, 0 failed"; fresh read: `Auto Playlists` › `By Label` + 3 playlists = exact label tracks, 0 rows changed. Run 2 0.1 s, "0 new, 0 updated (+0 tracks), 3 unchanged, 0 failed", no playlist / row change, USN same.
- Real files: 10/10 unchanged (size + mtime_ns + sha256). Real `master.db` mtime moved at 00:42:59 together with `automixPlaylist6.xml` / `master.backup.db` = the user's Rekordbox exit, before this backend started (00:49).
- Open (registry todos): rename deletes `/` in artists (`Volker RosinNoiseflow`); rename scope starts on the whole library; no progress for long runs; label run holds `db_lock` 33-40 s.

### 2026-12-10 — Review fixes (PR #135)
- Library view stale: kept mounted (`KEEP_ALIVE_VIEWS`), `PlaylistBrowser` read the Collection only on load / Clean Titles / delete; sidebar Refresh = tree only → renamed rows kept the old path ("Cannot play", editor load fails) until restart; comments stale too. Fix: `utils/libraryEvents.js` (`lms:library-tracks-changed`); ToolsView announces after rename with successes / comment edit with changes; PlaylistBrowser re-reads Collection + open playlist (search kept, late answer for a left playlist dropped). `MetadataView` label/album lists + `DawBrowser` not wired (other branches) → registry todo.
- Preview overstated: `stream` bucket read "without a local file"; too-long names counted as renames. Copy 5042 rows, default pattern: preview 4930 rename / 112 stream; backend sim (stat only) 4908 ok / 20 file not found / 2 too long. Fix: status `too_long` (name > 255 / path > 259, code points, after `keep`), label "streaming (no file)"; preview now 4928 / 2 too long / 112. Missing files stay invisible to the preview → registry todo.
- Tests: `renamePattern.test.js` (boundaries, code points, keep-before-length), `libraryEvents.test.js`, pytest `test_path_limit_boundary_matches_the_preview`. Frontend node suite 219/219; full pytest 3608 passed, 3 skipped.
- UI (Browser pane, own copy 5044 rows incl. 2 copies under `tmp/navtools_r8_audio`): library preview 4930 / 2 too long / 112 streaming; 260-char pattern → 2 rows "(name too long, skipped)", button disabled. Rename on `NAVTOOLS R8` → 2; reload requests fired without a click; playlist + Collection rows play (muted) from the new path. Comment append / remove → 2 each, reload answer carries the comment. Fresh rbox read: 2 rows → new existing files, 0 of 5042 other rows changed; real originals 2/2 unchanged.

### 2026-12-10 — Review fixes, round 2 (PR #135)
- Gap list incomplete: 3 more kept holders of pre-rename rows. `ArtistHubView` (kept alive, `artists`): open artist's `local` re-read only on select / assign / merge / library reload → Local Tracks Play streams old path. `RankingView` (kept alive): `queue` loaded once per source pick → `WaveformEditor` streams old `fullTrack.path`; Save & Next posts the stale `Comment` → undoes a batch comment for that track. `main.jsx` `activeTrack` / `playerTrack`: row selected before the rename → editor opened from nav loads old path (`daw/useTrackLoader.js`), Player bar streams it.
- Fix: `ArtistHubView` listens (`reloadOnLibraryTracksChanged`, quiet `loadLocal` of the open artist). No active branch on the file (only stale `feat/hub-polish`).
- Not fixed → registry todo: `RankingView` (ranking-mode active on `feat/artist-hub`); `activeTrack` / `playerTrack` (hub file; reload must not drop loaded editor edits = design decision).
- Tests: `libraryEvents.test.js` +2 (open item re-read per announcement until stop; nothing while none open). Frontend node suite 225/225.
- UI (Browser pane, own copy 5044 rows incl. 2 copies under `tmp/navtools_r8b_audio`, artist `Fixer R8b` open): rename on `NAVTOOLS R8B` → 2; `GET /api/artists/<id>/local-tracks` fired right after without a click, answer = new paths; row 1 plays (muted) from the new path (stream 206, `readyState` 4). Comment append / remove → 2 each, reload answer carries `R8B-UI` / `''`. Artist page closed: append + remove → 0 reloads. Fresh rbox read: 2 rows → new existing files, comments empty, 0 of 5042 other rows changed; real originals 2/2 unchanged.
