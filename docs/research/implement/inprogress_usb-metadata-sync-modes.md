---
slug: usb-metadata-sync-modes
title: USB metadata sync modes - smart / manual, USB is Main, category choice
owner: claude
created: 2026-12-11
last_updated: 2026-12-23
tags: [usb, metadata, sync, master.db, onelibrary, anlz]
related: []
supersedes: []
superseded_by: []
---

# USB metadata sync modes - smart / manual, USB is Main, category choice

> Caveman+. Light research-first: one product decision, approved in chat, no plan stages. Only sections that carry facts.

## Lifecycle

- 2026-12-11 — `implement/inprogress_` — created directly in inprogress_; approved in chat by the user 2026-12-01 (decision list point 7); built on `feat/metadata-sync-modes`
- 2026-12-16 — `implement/inprogress_` — T3 + T4 done: route options, panel, PC test on the library copy (171/171), UI check; stays inprogress_ until the user signs off graduation
- 2026-12-17 — `implement/inprogress_` — PR #141 review: 4 findings confirmed + fixed (T5); PC re-proof of the failing sequences open (T6), registry back to `testen`
- 2026-12-17 — `implement/inprogress_` — PR #141 review round 2: seed race confirmed + fixed (T7); T6 still open
- 2026-12-17 — `implement/inprogress_` — PR #141 review round 3: T6 + registry todo also cover the round-2 mid-sync edit; T6 still open
- 2026-12-23 — `implement/inprogress_` — T6 done: PC re-proof, every step passed, no code fix; registry `getestet`; stays inprogress_ until the user signs off graduation

## Original Idea (verbatim — never edit)

User in chat, 2026-12-01, answering the open-decision list:

"Siebtens. Ja. Siebtens bitte machen."

Context (not the user's words): point 7 = metadata sync modes of the USB view (smart / manual, "USB is Main" = stick -> PC, category choice). The panel shows them disabled since PR #119.

## Prior Art

- Registry `usb-metadata-sync`: PR #119 (`fix/usb-extras-pc-test`) made PC -> stick correct (both writers, `copy_new_audio=False`, 15/15 fields, 0 audio copied). Todo: modes + categories not built.
- Registry `usb-playcount-sync`: own panel, own three-way diff of play counts (`app/playcount_sync.py`). Play counts stay there.
- Registry `rekordbox-cue-beatgrid-write` (Idee): no cue / grid write into `master.db` + local ANLZ yet.
- Registry `usb-onelibrary-export`: every sync rebuilds `exportLibrary.db` from the template; `export.pdb` mirrors it.

## Problem

- Panel promises smart / manual, "USB is Main", category choice; all disabled. Button always = PC -> stick, every field.
- Stick-side edits (CDJ, Rekordbox on another PC) are overwritten by the next sync, never reach the library.

## Findings

### 2026-12-11 — codebase
- Stick truth = `exportLibrary.db` via `rbox.OneLibrary` (`usb_manager._usb_library`). `Content` has `rating` 0..5, `color_id` 0..8, `dj_comment`, `path`, `file_name`, `analysis_data_file_path`; no per-row change time, no play count.
- `master.db` side: cache `Rating` 0..5, `ColorID` 0..8, `Comment` (`live_database._load_tracks`); writes via `db.update_tracks_metadata` (allowlist `Rating`/`ColorID`/`Comment`, `track_fields.py`). `DjmdContent.updated_at` tz-aware UTC, `rb_local_usn` bumped per write.
- rbox 0.1.7 `MasterDb` has no cue writer (`_rbox.pyi`: no `create_cue`/`update_cue`) -> hot cues / memory cues / beat grid cannot go stick -> PC.
- Stick ANLZ: PQTZ/PQT2 (grid), PCOB/PCO2 type 1 (hot), type 0 (memory) ride byte-for-byte from the PC file (`anlz_usb_export` docstring) -> section digests comparable PC vs stick.
- `export.pdb` built from the freshly written OneLibrary rows (`_write_pdb_from_db`) -> overlay on the writer's track dicts reaches both DBs. Legacy `rekordbox.xml` reads `master.db` itself (`_sync_library_legacy`) -> needs its own overlay (Rating, Comments; no Colour written there today).
- Stick paths deterministic: `_raw_dest_path(artist, title, file name)`; rows also carry the PC file name (`file_name`).
- Precedent for LMS files on the stick: `PIONEER/Artwork/.lms-artwork.json`. Precedent for `master.db` snapshot sets: `phrase_db_writer.backup_master_db(marker=...)` (artist merge uses `.mergebak-`, keep 5).
- XML mode: XML Rating raw 0..255 vs stick 0..5 -> stick -> PC and smart need live mode.

### 2026-12-16 — PC test (library copy, 40-track folder stick)
- rbox 0.1.7 refuses every `master.db` write while Rekordbox.exe runs (`MasterDbError: Rekordbox is running`), even on a copy -> app guard (409) matches rbox; test process enabled `set_unsafe_writes` on the copy handle only.
- USB is Main writes no stick file -> `export.pdb` / `rekordbox.xml` lagged `exportLibrary.db` for good (next PC is Main saw library == stick). Fix: baseline `legacy_stale`, next stick-writing run rebuilds.
- `GET /api/usb/{id}/contents` leaked the OneLibrary handle (closure cycle, freed by GC on another thread, pyo3 refuses) -> next sync WinError 32. Fix: release in `finally`.
- Stick write failing after a library write showed only the writer error -> last event now names the library rows written.
- Stick `rekordbox.xml` Rating = 0..5, Rekordbox XML scale 0/51/../255 -> pre-existing, registry todo.

### 2026-12-17 — PR #141 review (4 findings, all reproduced on the PR head)
- Default run (PC is Main, all categories) skipped the stick rewrite unless a category value or `rb_local_usn` moved. Artist / genre / album edits bump no usn (`update_content_artist`); XML mode has none; missing `export.pdb` / `rekordbox.xml` not a reason. Fix: per-track `writer_digest` (every field the writers emit + PC ANLZ sig) + legacy file sigs in the baseline.
- Smart pulled old stick values: no-baseline "newer" = `updated_at` vs `exportLibrary.db` mtime, and the app rewrites that file itself (normal sync, PC is Main subset); normal sync deleted the baseline. Repro: colour edit -> PC is Main ratings only -> smart wrote the stick's old colour into `master.db`. Fix: normal sync / full rewrite seed the baseline; baseline keeps `stick_db` sig + `edited_at` -> unchanged file = no stick-side edit; no baseline -> never pull (KEEP_STICK conflict).
- Beat grid category ignored BPM: overlay carried rating / colour / comment only -> stick BPM always replaced. Fix: grid value = PQTZ digest + row `bpmx100`; kept / unticked grid keeps stick BPM in all three files.
- Registry `getestet` overstated: PC proof never ran these sequences -> `testen` until T6.

### 2026-12-17 — PR #141 review round 2 (1 finding, reproduced)
- Seed after a normal sync / full rewrite took `writer_digest` from the library at seed time. Writers take their track list at start (`OneLibraryUsbWriter.sync`: `list(source.iter_tracks())`); an audio-copying sync runs minutes. Edit meanwhile (UI, artist merge, metadata fixer) recorded as on the stick -> next default run "Nothing to write", stick stale until the track changes again. Repro: genre edit after the OneLibrary writer -> "Nothing to write (6 tracks)", stick row still `Techno`.
- Fix: `WriteStart` = stick file sigs + `writer_fields` per track, taken before the writers (`_reset_metadata_baseline`, `_full_rewrite`); seed digests those fields. Track missing from the snapshot -> no `writer` -> next stick-writing run rewrites. Worst case one rewrite too many.
- PC ANLZ sig stays seed-time: the writers' analysis fallback (`_anlz_sources` -> `write_companion_anlz`) creates sidecars mid-sync; a pre-sync sig would force a rewrite after every sync that analysed tracks. Cue / grid edits mid-sync still caught: category values compare both sides.

### 2026-12-23 — PC re-proof (T6)

Library copy (5075 tracks), folder sticks, playlist of 24 tracks (393 MB). Syncs through `POST /api/usb/sync`, edits through `PATCH /api/tracks/batch`; after each step a separate process read `master.db` (copy), `exportLibrary.db`, `export.pdb`, `rekordbox.xml`, baseline, sha256 of the stick files. "Quiet" = next run says `Nothing to write`, 0 stick files changed. Rekordbox was open on the PC: all steps, `PATCH` edits included, ran with rbox's process check switched off (library copy only); only the 409 step used the real check.

| Step | Expected | Found |
|---|---|---|
| Normal sync | baseline written, both sides equal | baseline 24, rows 24/24/24, 0 differences; PC is Main + Smart quiet |
| Genre + artist edit, `export.pdb` deleted -> PC is Main | all three files written | written, both edits in both DBs, renamed path exists; quiet |
| Colour + rating edit -> PC is Main, ratings only | rating on stick, colour not | rating 1/1, stick colour 0, library 5 |
| ... then Smart | pulls nothing, pushes colour | into library 0, to stick colour 1, 5/5/5 |
| Stick BPM 160 -> 163 -> Smart | stick keeps it, library unchanged | 16300 kept (`export.pdb` only after next rewrite), library 16000; PC is Main restores 160 |
| Stick rating + colour changed, other PC rating changed, baseline deleted -> Smart | no pull, UI says why | into library 0, message `2 value(s) differ with no earlier sync ...`, PC edit pushed, baseline 24 back; PC is Main settles |
| Genre edit during audio copy of a normal sync (3 runs, after 6/6/22 files) -> PC is Main | stale stick rewritten | `exportLibrary.db` + `export.pdb` rewritten (`1 track(s) changed in the library since the last stick write`); quiet |
| Both sides changed -> preview, Smart | preview writes nothing, newer side wins, UI says so | 3 conflicts; stick newer -> `master.db`, PC newer -> stick; message + `conflict_details` name the winner; quiet |
| Rekordbox running (real process check) -> USB is Main / Smart pull / `PATCH` edit | 409, nothing written | 409 all three, nothing written |
| USB is Main (process check off, copy) | row values into library, cues/grid not | 4 values / 2 tracks, cue/grid categories reported as skipped, stick unchanged except baseline; next Smart rebuilds `export.pdb`, then quiet |
| Stick of the version before PR #141 (no baseline) -> Smart | no pull, stick value kept | into library 0, newer PC rating pushed, baseline 24; PC is Main settles |
| Play history (3 lists, 24 plays) through Smart, PC is Main, Smart pull, normal sync | unchanged | lists, order, play counts identical 4/4 |
| Hot cues (synthetic, library has practically none) | PC -> stick yes, stick -> PC no | pushed 1; stick change kept 1, into library 0; PC is Main restores |
| Audio | untouched | 24/24 sha256 = source on 3 sticks |

- Not covered: stick -> PC with Rekordbox really closed, real USB drive / CDJ, XML mode, memory cues + grid tags individually (2026-12-16 run had them).
- XML mode, found in the review of PR #158 (4-track `rekordbox.xml`, older than this PR, registry todo): the raw XML rating (0/51/../255) is clamped with `min(5, ...)`, so every rated track gets 5 stars on the stick and changes between non-zero ratings compare as equal. Needs /51; the track table saves 1-5 in XML mode too, so that has to change with it.
- New gaps (registry todo): stick `rekordbox.xml` has no Genre in live mode (0 of 24); stick BPM kept by Smart reaches `export.pdb` only with the next rewrite.

## Recommendation

- Plan first, write second: `app/usb_metadata_sync.py` builds a per-track, per-category plan from PC values, stick values (`exportLibrary.db` + stick ANLZ) and a baseline (last agreed values, `PIONEER/.lms-metadata-sync.json`).
- Modes:
  - Manual, PC is Main: ticked categories PC -> stick; unticked keep the stick's value (row overlay, ANLZ section kept).
  - Manual, USB is Main: ticked row categories stick -> `master.db`; stick untouched. ANLZ categories not offered (no cue writer).
  - Smart: per category, side that changed since the baseline wins; both changed = conflict, newer wins (`updated_at` of the row vs last stick write by something other than LMS; ANLZ file mtimes). No baseline + values differ = conflict: library newer -> to the stick, else both keep their value (never pulled). Stick-side ANLZ change never pulled: kept on the stick, reported. BPM belongs to the beat grid.
  - Normal sync (and the full rewrite) seed the baseline from the freshly written stick; writer digest from the library as the writers started (`WriteStart`).
- Categories: ratings, colour, comment (`tags`), hot cues, memory cues, beat grids. Play counts stay in the Play Count panel.
- No change anywhere -> no write at all (stick files + `master.db` untouched). Dry run = preview.
- Stick -> PC write: live mode only, 409 / error while Rekordbox runs, `master.db` snapshot set `.mdsyncbak-` (keep 5) before the first write, all writes in one `db_lock()`, failed write -> rows written so far set back.

## Implementation Plan

### Files touched
- `app/usb_metadata_sync.py` — new — options, stick / PC readers, baseline, plan, apply
- `app/usb_manager.py` — edit — `sync_metadata(options)` delegates; overlay for both writers; ANLZ keep handed to the OneLibrary writer
- `app/usb_one_library.py` — edit — writer keeps listed ANLZ sections from the old stick file; exposes `last_content_ids`
- `app/main.py` — edit (hub, minimal) — `UsbSyncReq` metadata options + `dry_run`; Rekordbox guard for modes that write `master.db`
- `frontend/src/components/usb/MetadataSyncPanel.jsx` — rewrite of the controls — modes, main source, categories, Preview + Sync, plan result + conflicts
- `tests/test_usb_metadata_sync_modes.py` — new — decisions, ANLZ section merge, end-to-end on a template stick with a fake library facade

### Testing
- pytest: decision table (all modes x changed sides x baseline), ANLZ keep merge, end-to-end: each mode, each category alone, conflict, second run writes nothing, no audio copied.
- PC test on own library copy (APPDATA sandbox), 40-track folder stick (`White girl Remix FLAC`): each mode, each category alone, conflict, fresh-process read-back of `master.db` + `exportLibrary.db` + `export.pdb` + `rekordbox.xml`, second run no-op, audio sha256 + mtime unchanged.
- UI in the Browser pane on the copy: Preview + Sync per mode.

## Task Queue

- [x] T1 `app/usb_metadata_sync.py`: options, readers, baseline, plan + decisions — tests: decision table
- [x] T2 Apply: `master.db` write (guard, snapshot, lock, set-back), stick rewrite with overlays + ANLZ keep, baseline save, no-op skip — tests: end-to-end template stick
- [x] T3 Route options + `dry_run` (`app/main.py`), panel controls + result view
- [x] T4 PC test on the library copy (API + read-back + UI) + registry + CHANGELOG + maps
- [x] T5 PR #141 review fixes: writer digest + legacy file state, baseline seeded by normal sync, stick-edit time, no pull without baseline, BPM with the grid — tests: 4 regression tests in `tests/test_usb_metadata_sync_modes.py`
- [x] T6 PC re-proof on the library copy: the four review sequences + the round-2 mid-sync edit (genre edit after the OneLibrary writer took its track list -> next PC is Main run rewrites, the run after 'Nothing to write') (registry todo), then registry `getestet`
- [x] T7 PR #141 review round 2: seed digests the library as the writers started (`WriteStart`) — test: `test_a_library_edit_while_the_writers_run_is_no_stick_value` (normal sync + full rewrite)
