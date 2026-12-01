---
slug: tools-nav-and-label-button
title: Smart Rename + Batch Comment as Utilities tabs; label-playlist button back
owner: claude
created: 2026-12-01
last_updated: 2026-12-01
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

- [ ] T1 Utilities tabs `util-rename` / `util-comments`; ToolsView one tool per tab (scope, preview rows, timeouts) — tests: `renamePattern.test.js`
- [ ] T2 Label-playlist button in the playlist sidebar header + count toast
- [ ] T3 PC test on the library copy (UI + read-back) + registry (`batch-rename-comment`, `auto-label-playlists`) + CHANGELOG

## Implementation Log
