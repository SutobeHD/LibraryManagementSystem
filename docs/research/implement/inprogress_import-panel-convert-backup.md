---
slug: import-panel-convert-backup
title: Import panel - convert on import + backup originals wired to the import routes
owner: claude
created: 2026-12-17
last_updated: 2026-12-22
tags: [import, format-converter, backend, frontend, settings]
related: [library-format-converter, download-format-setting, quality-tiers-audit]
supersedes: []
superseded_by: []
---

# Import panel - convert on import + backup originals wired to the import routes

> Caveman+. Light research-first: one product decision, answered in chat, no plan stages. Only sections that carry facts.

## Lifecycle

- 2026-12-17 — `implement/inprogress_` — created directly in inprogress_; approved in chat by the user 2026-12-17 (decision `import-panel-einstellungen`, option A); built on `feat/import-panel-convert-backup`

## Original Idea (verbatim — never edit)

User in chat, 2026-12-17 (question dialog):

Question: "Import-Panel: Die Schalter 'Convert on import' und 'Backup originals' bewirken heute nichts. Zielformat, Bitrate und Backup gehen nie ans Backend, und der Backup-Pfad ist fest einprogrammiert. Was soll passieren?"

Answer: "Anbinden (Empfohlen): An die Import-Route anbinden, die Konvertierung laeuft ueber den Format-Converter. Bis das fertig ist, sind die Schalter ausgeblendet."

## Prior Art

- Registry `import-quality-panel` (`docs/features/library.toml`): PC test 2026-11-28 - convert on, target MP3, backup off -> zero requests; backup path `~/Music/RB_Backups/originals/` hard-coded; numbers count rows without a file (8 lossless + 12 lossy missing).
- `app/library_format_swap.py` = the one converter (ffmpeg command, 24-bit PCM, lossy-FLAC s16, MP3 CBR cap, cover via mutagen, work file + rename, decode preflight `_check_output`). Engine works on existing master.db rows (live mode only).
- `download-format-setting` (PR #128): 6-target dropdown, AIFF default, ALAC as Rekordbox-native alternative.
- Memory rule: MP3 max 320 CBR, never inflate a lossy source.

## Problem

- Panel state (`targetFormat`, `bitrate`, `sampleRate`, `backupOriginals`) never leaves `ImportView.jsx`. Both import routes (`/api/audio/import` upload, `/api/library/import-paths` Tauri drop + folder picker) run `ImportManager.process_import(original)` unconverted.
- Backup path is a string literal; no setting, no backend.
- Quality numbers by extension, also for rows whose file is gone.

## Findings

### 2026-12-17 — codebase
- Browser drop / Browse Files -> `POST /api/audio/import` (multipart, one file per request, copy into `MUSIC_DIR`, async worker `_run_import_analysis`). Tauri drop + Browse Folder -> `POST /api/library/import-paths` (JSON, in place, worker `_process_one`). Both end in `ImportManager.process_import(path)` -> row from the file at `path` (`create_content` + tags + analysis).
- Converter helpers usable per file without the engine: `_probe_sample_rate`, `_run_ffmpeg_convert(src, dst, rate, target)` (kbps cap, 24-bit codec, FLAC s16, cover), `_check_output(src, out)` (decoded samples + header length vs source). `_check_output` rejects any sample-rate change -> resample needs a duration compare.
- Engine `execute()` converts AFTER a row exists: needs live mode, writes a ~50 MB master.db snapshot per batch, keeps old BitRate/SampleRate in the row (fconv todo), analysis ran on the pre-conversion file.
- `TestEngineConstructor.test_rejects_unknown_target` pins `ogg` as an unknown engine target.
- Encoders on this PC (resolver, MIXO ffmpeg-static): aac, alac, libmp3lame, libvorbis, libopus, wmav2, flac, pcm_s16le/s24be/s24le; smoke encode of a 3 s sine to all five extras decodes. PATH ffmpeg = pcm_s16le only.
- `_validate_export_dir` (`app/main.py`): local drive, not protected (Rekordbox dir, app data, Windows dirs), not inside a watched scan folder (else folder watcher re-imports). Same policy fits the backup folder.
- `tests/test_library_quality_stats.py` counts names that do not exist on disk.

## Recommendation

- Convert BEFORE import, per file: original -> converter helpers -> preflight -> `process_import(converted)`. Row = real values of the new file; analysis on the final file; XML + live mode; no master.db snapshot.
- Targets: converter's AIFF / FLAC / WAV / MP3 first (standard), extras ALAC / AAC (M4A) / OGG / Opus / WMA as encode-only entries next to `TARGET_CONFIG` (engine keeps its 4). Unavailable encoder -> option disabled with reason.
- Lossy bitrate = panel choice, max 320; lossy source never above its own rate (MP3 snapped to CBR steps). Sample rate: Original or 44.1 / 48 / 96 kHz, limited per target (MP3 / WMA <= 48 kHz, Opus 48 kHz).
- Same format already (rate kept, bitrate not lower) -> imported as is, nothing moved, row says so.
- Order: convert to work file -> preflight -> rename -> import -> original handled. Failure anywhere before import end -> converted file removed, original untouched.
- Backup on -> original moved to `<backup folder>/<YYYY-MM-DD>/<name>` (rename, cross-drive copy + sha256 check) + one line in `import-originals.jsonl` (original / backup / converted path, sha256, source codec / kbps / rate, target). Move fails -> original stays, row says where. Backup off -> user's original stays where it is; only the app's own upload copy goes.
- Live library + format rbox cannot hold (`.ogg` `.opus` `.wma` `.aac` `.alac`) -> refused with a message; as convert target disabled with reason, as convert source fine.
- Backup folder = setting `import_backup_dir`, empty = default `~/Music/LMS Import Originals` (user's music library folder, visible). Validated like export dirs (`_validate_export_dir`), shown + changeable in the panel.
- Quality stats count only rows whose file exists; response gains `missing`.

## Implementation Plan

### Files touched
- `app/library_format_swap.py` — edit — encode-only extra targets, lossy kbps cap for every lossy target, `max_kbps` in `_run_ffmpeg_convert`, resample-aware `_check_output`
- `app/import_convert.py` — new — options model, per-file convert + tag carry-over + backup + manifest, backup-dir default
- `app/live_database.py` / `app/database.py` — edit — `import_refusal`, BitRate / SampleRate / BitDepth of new rows
- `app/audio_tags.py`, `app/usb_artwork.py` — edit — WMA read keys, embedded covers of AIFF / WAV
- `app/main.py` — edit — both import routes take `convert`; `GET /api/import/options`, `POST /api/import/backup-dir`; quality-stats counts existing files
- `app/services.py` — edit — settings default `import_backup_dir`
- `frontend/src/components/ImportView.jsx` — edit — send options, targets from backend, backup folder row
- `tests/test_import_convert.py` — new; `tests/test_library_quality_stats.py` — edit

### Testing
- pytest: kbps / rate rules, convert + preflight on real ffmpeg (skip without encoder), backup move byte-identical + manifest, backup off keeps the original, failures keep the original, routes pass options, backup-dir validation, quality stats.
- PC proof (library copy, files under tmp/): 5 files convert on (AIFF -> MP3 320, FLAC -> AIFF) + backup on; convert off -> nothing converted; rows read back fresh; sha256 of backups.
- UI: Browser pane, one screenshot.

## Task Queue

- [x] T1 Converter extensions (extra targets, kbps cap, resample-aware preflight) + `app/import_convert.py` + tests
- [x] T2 Routes: `convert` on both import routes, import options + backup-dir routes, settings default, quality stats only existing files + tests
- [x] T3 Import panel: options to the backend, targets from `/api/import/options`, backup folder row
- [x] T4 PC proof on the library copy (API) + registry + changelog fragment
- [ ] T5 UI check on the library copy (handed to the UI checker with the PR)

## Implementation Log

- 2026-12-17 T1+T2 `7658e34` quality-stats only existing files (+ `missing`); `2136b80` convert on import (`app/import_convert.py`, converter extras ALAC/AAC/OGG/Opus/WMA encode-only, `_lossy_kbps_for`, resample-aware `_check_output`, both routes + `GET /api/import/options` + `POST /api/import/backup-dir`). 79 tests green (8 real-ffmpeg need `LMS_FFMPEG_FULL` - test sandbox hides `%LOCALAPPDATA%`).
- 2026-12-17 T3 panel: targets + availability from `/api/import/options` (standard first, "More formats" optgroup, not-in-Rekordbox marked), bitrate only for lossy, rates per target, `convert` sent on upload (form field) + import-paths (body) only when on; backup folder row (Change / Browse / Default); row stage `Converting`; banner `Converting` active; quality card shows `missing`.
- 2026-12-18 review fixes `f057eda`, `4c9b838`: backup off never deletes the original; free target names; 2 encode slots; one backup folder per day; encoder limits; formats that kill the backend (rbox) refused; audio columns of new rows filled.
- 2026-12-19 `31f48e1` folder watcher skips files under conversion (was 3 rows for 1 file); `dd6eb7b` `FileSize` follows the tag write.
- 2026-12-19 T4 API proof, library copy live, 5042 rows: 14 imports, rows show codec / kbps / rate / depth of the new file; 11 backed-up originals sha256-identical; 5042 old rows unchanged; 15 real source files same hash; quality-stats 4930 -> 4910 + 20 missing.
- 2026-12-19 `f5cd9fe`, `e1bc2c4`, `9671a8a`: full paths for converted uploads, task menu on the new file, rows reach Done, options reload per visit. Unit tests only, no UI run.
- 2026-12-22 main `b7bb516` merged.
- 2026-12-23 main `d7f2c49` merged (`1d9cf1c`), full pytest 4270 passed, 299 node tests; PR #151 opened. UI check still open.

## Known gaps

- Converted imports not in the origins table of PR #148 -> AIFF made from MP3 counts as lossless.
- Backup off + watched folder -> original imported on next start.
- OGG / Opus / WMA targets: no cover; WMA no comment.
