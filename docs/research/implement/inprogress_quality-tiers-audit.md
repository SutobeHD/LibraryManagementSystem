---
slug: quality-tiers-audit
title: Quality audit A-D - spectral measurement, flags, override, spectrogram, re-format plan
owner: agent qtiers
created: 2026-12-02
last_updated: 2026-12-17
tags: [quality, spectral, tiers, library-health]
related: [library-quality-upgrade-finder]
supersedes: []
superseded_by: []
---

# Quality audit A-D - spectral measurement, flags, override, spectrogram, re-format plan

> **Caveman+ style.** Light pipeline pass (brief 2026-12-02): research-first rule, built autonomously, no approval gate passed.
> State = folder + filename prefix. Never moved to `implemented_` by an agent.

## Lifecycle

- 2026-12-02 — `implement/inprogress_` — created; built autonomously on the user's instruction 2026-12-02: 'continue finish 0.1 ... dann geh zu 0.2 weiter und mach da weiter, was du selber machen kannst'
- 2026-12-09 — `implement/inprogress_` — resumed: scan stop race + numpy-at-boot fixed, user decision A1 (2026-11-08) applied to the spectral tier
- 2026-12-10 — `implement/inprogress_` — PR #139 review fixes: stalled decode vs stop/timeout, override after tag write, report paging past 2000 rows
- 2026-12-11 — `implement/inprogress_` — PR #139 review re-check: 3 fixes confirmed, stop/timeout no longer wait for a wrapper child holding the pipes
- 2026-12-16 — `implement/inprogress_` — PR #139 review round 3: ffprobe timeout no longer held by a wrapper child; a decoder left running by a stop gets a closed pipe and ends
- 2026-12-17 — `implement/inprogress_` — PR #139 review round 4 (PR already merged, fixes need a follow-up PR): measurement + override follow a renamed / relinked file; a mutagen error no longer costs the measurement

## Original Idea (verbatim — never edit)

"Ehrliche Qualitätskarte (Papier- + Spektral-Rating, schlechteres gewinnt) als Basis für das große Re-Format." (from the feature registry; no user wording on file)

---

## Prior Art

- **Registry:** `quality-tiers-audit` (partial) — paper-only count 2026-10-24 (A 301 / B 4240 / C 35 / D 126), tiers + thresholds user-confirmed (memory "Quality Tiers").
- **Dev scripts on `main`:** `scripts/dev/scan_audio_quality.py` + `rescan_unreadable.py` — ffprobe-only bucket scan, no spectrum, no tiers. Kept; "retry unreadable" idea ported as `retry_failed` scan.
- **Active research:** [inprogress_library-quality-upgrade-finder](inprogress_library-quality-upgrade-finder.md) — plans `app/quality_engine.py` (`POST /api/quality/probe`, librosa, "highest bin > -60 dBFS" cutoff). Not built. This doc delivers the measurement it needs; upgrade-finder consumes the store instead of re-measuring (registry note).
- **External precedent:** Spek / Fakin' The Funk / LAC — spectrogram + lowpass-shelf reading by eye. Same signal, automated.

## Problem

60 % of the library is AIFF converted from AAC; 165 FLAC + 200 WAV of unknown origin. Bitrate alone calls them lossless. No measured quality, no fake detection, no list of what to replace before the big re-format.

## Goals / Non-goals

**Goals**
- Spectral measurement for every file track: cutoff, lowpass step (hard edge), clipping, dual-mono, truncation, decode errors.
- Tier per track = worse of paper + spectrum; defects force D. User thresholds only.
- Flags `converted` / `inflated` / `check` (+ info flags `upsampled`, `clipped`, `defect`, `override`).
- Per-track override, spectrogram PNG on demand.
- Report view (counts per tier, lists filtered by tier + flag) in the Utilities workspace.
- Re-format plan: per C/D track `upgrade` / `keep` + reason. List only.

**Non-goals**
- Swapping / downloading files (quality-upgrade-finder, format-converter).
- Writing master.db, tags, ANLZ or audio.
- Auto-start scan at boot (resource-mode decision pending, see todo).

## Constraints

- **Read-only on audio:** every file opened by ffprobe / ffmpeg decode only. Writes = own store `quality_audit.db` (platformdirs user-data dir, beside `auth.db`), never `master.db` → `db_lock()` / Rekordbox guard not needed; Rekordbox-running reported (locked files fail → `retry_failed`).
- **ffmpeg:** PATH ffmpeg decode-only, only `pcm_s16le` encoder → decode to s16le pipe (`app/ffmpeg_resolver.py`). Hi-res capped 192 kHz.
- **No new deps:** numpy, scipy, Pillow, mutagen, platformdirs (`requirements.txt`).
- **Background:** ffmpeg BELOW_NORMAL priority + no console window on Windows; 2 workers default (memory "cap workers at 2").
- **Routes take track IDs, not paths** → no path injection (upgrade-finder Q: `validate_audio_path(allow_db_match=False)` concern does not arise).

## Dependencies

None — uses existing stack only.

## Recommendation

Own package `app/quality_audit/` (feature owner = quality-tiers-audit), APIRouter mounted with 2 lines in `app/main.py`.
- Measurement: one full ffmpeg decode → loudness-gated mean-dB STFT profile (bounded memory) → highest lowpass step into a flat floor = encoder edge; cutoff = highest bin 10 dB above that floor (keeps LAME's attenuated sfb21 band as content). No step → highest bin within 60 dB of peak (user "-60 dB" rule) or 10 dB above top-band floor. Tier only from a hard step (user decision A1, 2026-11-08): no hard edge → A at/above the A line, else not rated + `check`.
- Calibrated on real-track encodes (LAME CBR 128-320, V0/V2, AAC 128-256, FLAC-from-MP3-128): every encode lands in its user tier (table in Implementation Log).
- Store keyed by normalised path + (size, mtime_ns): resume = skip current rows; changed file = stale; profile blob kept → threshold changes re-analyse without re-decode (`ANALYSIS_VERSION`).

## Implementation Plan

### Scope
- **In:** package (spectrum, probe, tiers, store, scanner, spectrogram, routes), tests, `QualityAuditView` + nav tab, registry + docs.
- **Out:** swap/download, auto-start, CSV export.

### Step-by-step
1. `spectrum.py` — streaming accumulator (gated profile, clip runs, mid/side) + `analyse_profile`.
2. `probe.py` — ffprobe, LAME header, lossy original beside converted file (`<stem><ext>.backup-<ts>`), s16le decode with stop/timeout.
3. `tiers.py` — paper / provisional paper (Rekordbox fields + size, no probe) / spectral / judge (flags, defects, override) / plan action.
4. `store.py` — SQLite (WAL) measurements + overrides + meta; `LMS_QUALITY_DB` override for tests / PC runs.
5. `scanner.py` — `QualityScanner` (threads, stop, resume), report + filters + plan, failed-track retry.
6. `spectrogram.py` — streamed column STFT → PNG with tier lines + cutoff.
7. `routes.py` — `/api/quality/{report,plan,status,scan,stop,track/{id},track/{id}/override,track/{id}/spectrogram.png}`.
8. Frontend `QualityAuditView.jsx` + `api/quality.js` + nav tab `quality-audit` (Utilities).
9. PC proof on library copy, registry, maps, CHANGELOG, PR.

### Files touched
- `app/quality_audit/*.py` — new
- `app/main.py` — edit (2 lines: include router)
- `tests/test_quality_audit.py` — new
- `frontend/src/components/QualityAuditView.jsx`, `frontend/src/api/quality.js` — new
- `frontend/src/main.jsx` — edit (lazy import, nav item, workspace map, render)
- `docs/features/library.toml`, maps, `CHANGELOG.md`, `_INDEX.md` — edit

## Threat Model

- **Assets:** user audio (must stay untouched), own store.
- **Boundary:** routes accept track IDs from the loaded library only; mutations (`scan`, `stop`, `override`) behind `require_session`; GET report / spectrogram unauthenticated like other library GETs.
- **T1 path injection:** no path parameter anywhere → N/A. **T2 resource exhaustion:** one scan at a time (409), workers ≤ 4, spectrogram renders ≤ 2 concurrent, decode timeout 600 s and Stop both enforced while ffmpeg writes nothing (pipe read in its own thread, checked every 0.25 s, kill + ≤ 5 s reap, pipe readers not awaited after a kill (a shim's / wrapper's child may still hold the pipes); a timed-out decode is a tool failure, not stored); ffprobe 30 s timeout holds with a wrapper child too (Popen + `communicate`, pipes get 0.25 s after the kill); the decode's pipe reader closes stdout when it ends, so a decoder child that outlived the kill fails its next write and exits; stderr capped 64 kB, report page ≤ 2000 rows (UI pages by offset). Not covered: a `CreateProcess` that itself hangs (before the decode starts); a child of a killed ffmpeg / ffprobe (shim / .cmd wrapper) that stalls without writing (hung share) keeps running and keeps its file open until it writes or ends — no process-tree kill / Job object (app-wide). **T3 audio write:** ffmpeg writes only to `pipe:1`; tests + PC fingerprints.
- **Residual:** a GET spectrogram decodes a whole file (CPU) — bounded by the 2-slot semaphore + LRU cache.

## Migration Path

New DB `quality_audit.db` (schema v1, additive). No existing data touched. Rollback: delete the file.

## Performance Budget

| Path | Budget | Measured | Source |
|---|---|---|---|
| scan per track (decode + profile) | ≤ 2 s / track / worker | mean 0.78 s, median 0.72, p95 1.11, max 6.72 (2 workers: 0.39 s wall / track) | PC proof, 285 tracks |
| `GET /api/quality/report` (5042 tracks) | ≤ 2 s cold, cached 30 s | 2.6 s cold (first build after boot), filtered page from cache < 0.01 s, summary build 266 ms | PC proof — cold over budget, once per 30 s |
| spectrogram PNG | ≤ 3 s | 0.44-1.51 s full tracks (21 renders) | PC proof |

## API / UX Surface

### Backend (FastAPI)
- `GET /api/quality/report?tier&flag&action&measured&q&limit&offset` — summary + page.
- `GET /api/quality/plan` — C/D rows with action.
- `GET /api/quality/status` — scan progress, ETA, `rekordbox_running`.
- `POST /api/quality/scan {track_ids?, rescan?, retry_failed?, workers?}` — `require_session`, 409 when busy.
- `POST /api/quality/stop` — `require_session`.
- `GET /api/quality/track/{id}` — detail incl. raw measurement.
- `POST /api/quality/track/{id}/override {tier|null, note}` — `require_session`.
- `GET /api/quality/track/{id}/spectrogram.png`.

### Frontend (React)
- `QualityAuditView` (Utilities → "Quality A-D"): tier cards, paper x spectrum matrix, flag chips, track list, detail drawer (spectrogram + override), plan tab, scan controls.

## Test Plan

| ID | Layer | Test | Case |
|---|---|---|---|
| T1 | py | `tests/test_quality_audit.py` | synthetic lowpass 16/18/19.6 kHz → D/C/B; full band → A; silence; clip + dual mono |
| T2 | py | same | paper tiers (MP3/AAC/Opus thresholds, LAME V0, source sibling, mono, 22 kHz) |
| T3 | py | same | flags: fake lossless, known original, inflated MP3, boundary check, natural roll-off, truncated, override |
| T4 | py | same | store round trip; scan stop + resume without re-measure; stale file |
| T5 | py | same | routes: scan/report/override/plan, 401 without session |
| T6 | py | same | ffmpeg decode + spectrogram PNG (skip without ffmpeg) |
| T7 | PC | library copy | 300-track stratified sample, 20 hand-checked flags, stop/resume, UI |
| T8 | py + node | `tests/test_quality_audit.py`, `frontend/src/api/qualityPages.test.js` | decoder that writes nothing → timeout + stop return at once, scan stops; same while a child of the killed decoder holds the pipes; override after tag write (stale); report paged past PAGE_MAX |
| T9 | py | `tests/test_quality_audit.py` | ffprobe timeout returns while a child of the killed ffprobe holds the pipes; decoder child that keeps writing after a stop gets a closed pipe and exits; missing ffprobe binary → `ffprobe-missing` |

## Task Queue

- [x] T-1 spectrum + probe + tiers + store + scanner — Steps 1-5, tests T1-T4
- [x] T-2 spectrogram + routes + main.py include — Steps 6-7, tests T5-T6
- [x] T-3 QualityAuditView + nav tab — Step 8
- [x] T-4 PC proof + registry + docs + PR — Step 9, T7

## Implementation Log

### 2026-12-02 — Calibration (real-track encodes in `tmp/qt/cal`, 90 s excerpts)
- 3 spectrally-A sources (WAV/FLAC), encoded with ffmpeg-static LAME / native AAC.
- Measured cutoff (kHz) → tier: MP3 128 16.2-16.6 → D; 160 17.1-17.5 → C; 192 18.6-18.9 → C; 224 19.4-19.7 → B (paper C wins); 256 19.3-19.7 → B; 320 20.1-20.4 → B; V0 > 21 (no step) → paper B; V2 18.2-18.8 → C; AAC 128 17.3-18.0 → C; 192 19.3-21.1 → B; 256 21.6-21.9 (no step) → paper B.
- FLAC from MP3 128 → cutoff 16.2-16.6, hard edge → D + `converted` + `inflated`.
- AIFF from native-AAC 256 → full band, undetectable by spectrum (no lowpass) → caught only via the `.m4a.backup-*` sibling (paper B).
- Deviation: first cutoff rule (-6 dB below pre-step plateau) put real 160k encodes at 16.2 kHz (D, false `inflated`) — LAME sfb21 partial band. Switched to floor + 10 dB.

### 2026-12-02 — PC proof (library copy, app route in-process, store in `tmp/qt/proof2`)
- Library copy 5042 tracks: 4930 files, 112 streams (no tier). Provisional paper (Rekordbox fields + size, no probe): A 369 / B 4433 / C 44 / D 84 — user count 2026-10-24: A 301 / B 4240 / C 35 / D 126.
- Stratified sample 300 (provisional paper A 70 / B 130 / C 40 / D 60; .mp3 72, .m4a 69, .wav 40, .aiff 89, .flac 30) via `POST /api/quality/scan`: 285 measured, 15 files missing, 0 failed. Time per track 0.78 s mean / 0.72 median / 1.11 p95 / 6.72 max per worker; 2 workers → 0.39 s wall per track (111 s for 300).
- Sample final A 31 / B 147 / C 23 / D 99. Of 70 paper-A: 31 stay A, 27 B, 6 C, 6 D. Of 130 paper-B: 115 B, 13 C, 2 D. Of 40 paper-C: 35 D.
- Flags in sample: converted 109, inflated 74, check 28, clipped 2, defect 15 (all missing). Plan: 119 upgrade, 3 keep.
- Fakes (`tmp/qt/proof2/fakes`): FLAC → MP3 128 → FLAC = D + `converted` + `inflated` (cutoff 16.6 kHz). AIFF from AAC 256 = A — undetectable by spectrum (AAC 256 keeps the source's 21.1 kHz band); with its `.m4a.backup-*` sibling = B + `converted`.
- 21 flags by hand (spectrogram + origin hint: `.backup` sibling, "16.10 FLAC" copy folder, SoundCloud / YouTube comment, LAME tag): 19 match the rules. 2 lossless files with natural roll-off (#13 SpotiFLAC FLAC, #14 FL Studio WAV) show full-band highs in loud parts → B too strict, both carry `check` → override. Todo: stationarity per loudness bucket.
- Stop at 10/40 → `stopped`, 10 stored; resume → 30 jobs, 0 re-measured. Override set + clear ok; mutations 401 without session.
- 285 sample files (size + mtime) + 8 sha256 unchanged after the run.
- Hand check found overlapping spectrogram labels (21.1 kHz cutoff vs 20.5 kHz A line) → `layout_labels` (011cac5).

### 2026-12-09 — resume: stop race, boot import, decision A1
- Stop race: last-out check asked `is_alive()` of the other workers; probe 99/200 stops stuck in `stopping`. → `_active` counter (1cabde9); test stops 4 workers mid-decode ×40.
- `import app.main` loaded numpy/scipy through the router → `test_librosa_lazy_import` red (full suite 2026-12-07: 1 failed / 3587 passed). → spectrum + spectrogram import on first use (741c8fa).
- Decision A1 (`docs/LIBRARY_ANALYSIS_HANDOVER.md` §5: tier only from a hard edge, no edge → no D, `prüfen`) was not applied: every cutoff rated. → no hard edge: A at/above the A line, else no spectral tier + `check` when the roll-off sits below the paper tier (2addcc9). `keep` has no case left.
- Same store re-judged, no re-decode (`tmp/qt/recompute_a1.py`): sample A 31/B 147/C 23/D 99 → A 42/B 139/C 22/D 97 (B→A 8, C→A 1, D→A 2). Hand check 21/21 match now (#13 FLAC, #14 WAV → A + `check`). Library, 3374 of 4930 files measured (rest provisional paper): A 159/B 4428/C 115/D 228 → A 213/B 4396/C 100/D 221.
- Gap: A1 digital-zero clause (floor < -100 dB rel without hard edge → tier) not mapped. s16 decode: ~11 no-step + a few soft-step rows sit on the rounding floor, all AIFF with a known AAC original; 3+ would drop to C/D. Todo.
- Env: since 2026-12-09 23:48 PATH `ffmpeg`/`ffprobe` (WindowsApps aliases of the Lexicon 1.9.9.0 package) hang in CreateProcess for every agent. Whole-library scan stopped at 3374/4930; ffmpeg-backed tests + UI re-check not run in this resume.

### 2026-12-10 — resume: whole library, tool failures, UI re-check
- PATH ffmpeg starts again. `tests/test_quality_audit.py` 40/40 incl. both ffmpeg tests; full suite 2026-12-09: 3590 passed / 5 skipped.
- Whole library, new process, same store (`tmp/qt/proof_full.py`): 1556 jobs = 4930 − 3374, 0 earlier rows re-measured. 1536 measured, 20 missing, 0 failed; 635 s → 0.41 s wall/track (2 workers). All 4916 rows: 0.89 mean / 0.80 median / 1.56 p95 / 15.5 max s per track per worker. Report cold 0.9 s.
- Result A 213 / B 4011 / C 447 / D 259 (paper A 366 / B 4381 / C 45 / D 138; user count 2026-10-24 A 301 / B 4240 / C 35 / D 126).
- 58 of the D rows = environment, not files: 56 ffprobe rc 0xC0000142 (process never started) → "undecodable", 2 decodes rc 0x40010004 (ended from outside) → "truncated"; all from the killed 2026-12-07 run. → `ToolFailure`: tool failures are not stored, the job counts `failed`, the next scan measures again (c6eb824, 4 tests). Copy proof: ffprobe pointed at a missing binary → 6/6 failed, 0 stored; tool back → 6/6 measured.
- UI re-check (store copy `tmp/qt/proof3_ui`, port lock): cards + matrix = API, D + Converted filter 43 = API, spectrogram PNG 1088×480, override set/clear, plan header `D: 259 upgrade · C: 447 upgrade` (no keep), Retry unreadable stopped at 6/76 → resumed 70 → finished, 0 failed. After the retry: A 213 / B 4069 / C 447 / D 201, defect 22 (20 missing, 2 mono), plan 648 upgrade. No console errors, no audio element.
- 60 real files (size + mtime) + 6 sha256 unchanged.
- Open: a CreateProcess that hangs (2026-12-09) blocks its worker before any timeout applies; stop then waits for it.

### 2026-12-10 — PR #139 review fixes
- Decode stall: stop flag + timeout checked only between blocking pipe reads. Silent child (writes nothing): timeout 1 s → returned after 8.4 s, `timed_out=False`; stop at 0.5 s → 8.1 s, `stopped=False`, rc 0 → would store "decodes to no audio" (D). Hung share / dying disk → scan stuck in `stopping`, new scans 409, spectrogram slot held. → pipe read in own thread, bounded queue (4 chunks), poll 0.25 s, kill + ≤ 5 s reap; after: 1.5 s / 0.5 s. Timeout = `ToolFailure` (not stored, next scan measures again); spectrogram timeout = error, no cached partial picture (be7ac0d). A/B 12 real files: identical profile + duration + rc, 0.72 vs 0.77 s mean.
- Override: applied only while (size, mtime_ns) matched the stored signature; tag writes (default on) dropped it silently. → applies by path key; `override.stale` + detail hint; setting the tier again confirms it (5dd1ea4).
- Paging: "Show more" grew `limit` past `PAGE_MAX` 2000 → 422 from 2100 rows on. → offset pages ≤ `QUALITY_PAGE_MAX` (= `PAGE_MAX`, a test reads both), rows deduped by id, newest load wins (21ca7c3).
- UI re-check (own library copy, empty store `tmp/qt/ui`, port lock): unfiltered list paged to 4930/4930 (every request ≤ 2000 rows, all 200, no error toast); filter change resets to 300. Override C → stored signature aged in the store → detail shows tier C + stale hint, Override filter 1 row; C again → hint gone; cleared → B, 0 overrides. Scan, 2 workers: Stop at 53/4930 → `stopped` < 0.4 s, 45 stored, 0 failed; resume 4885 jobs (stored rows skipped), Stop again 0.34 s. No console errors, no audio element. Real music folder: 15610 files (size + mtime) unchanged.
- Tests: `tests/test_quality_audit.py` 49 passed, node `qualityPages.test.js` 6 (plain node suites 214 passed); full suite 3741 passed / 13 skipped.
- Still open: a `CreateProcess` that itself hangs blocks before the reader thread starts.

### 2026-12-11 — PR #139 review re-check
- Review items re-checked on head 25ad852 (fixes be7ac0d / 5dd1ea4 / 21ca7c3). Pre-fix probe + scanner (ca53ed7): 4 review tests fail (decode timeout + stop, timeout stored as D, scan stop, override after tag write); head: 49/49 green, node paging test 6/6.
- Gap left: reviewer repro with a `.cmd` decoder (waits, writes nothing). Its child (`ping`) inherits the pipes and outlives the kill → decode waited `KILL_WAIT_S` per pipe reader: stop at 1 s → 11.05 s, timeout 2 s → 12.11 s. Same expected for a shim whose real ffmpeg runs as its child (not measured). → readers awaited only `POLL_S` after a kill (output is discarded anyway): 2.05 s / 2.56 s; Python child 1.20 s / 2.17 s. Test: decoder child spawns a pipe-holding grandchild; stop returns < 2.5 s (6.2 s before).
- Not changed: `ffprobe-timeout` stays a stored file error (deliberate, `Retry unreadable` re-measures; review said optional). The killed decoder's own child (shim / wrapper) is not killed: process-tree kill is app-wide, not quality-only.

### 2026-12-16 — PR #139 review round 3: ffprobe wrapper child, decoder left running
- ffprobe: `subprocess.run(timeout=30)` kills only the direct process, then (Windows) calls `communicate()` without a limit → waits until every pipe handle closes. Behind a shim / `.cmd` wrapper the real ffprobe is the killed process's child and holds them. Repro (9027c65): `.cmd` ffprobe, child lives 20 s, timeout 2 s → 20.12 s. ffprobe runs before every decode + inside a spectrogram slot → stop stays `stopping` (new scans 409), slot stays taken. → `_run_ffprobe`: Popen + `communicate(timeout)`; on timeout kill, pipes get `POLL_S`, readers on a child's pipe left behind, reap ≤ `KILL_WAIT_S` (7fc6b2b): 2.28 s. Test: grandchild holds the pipes, timeout 2 s → < 4.5 s (12.3 s before).
- Correction: round-2 rejection reason "ffprobe has its own 30 s timeout, cannot hold Stop long" did not hold on Windows (above). Stored `ffprobe-timeout` stays a file error, unchanged: `test_tool_failure_codes_are_not_file_problems`, `Retry unreadable` re-measures, reason `undecodable (ffprobe-timeout)`.
- Decoder left running: stop / timeout killed the wrapper; the real ffmpeg (its child) kept writing. Reader stopped reading, stdout stayed open (stderr drain thread keeps `proc` alive while the orphan holds stderr) → orphan blocked on the full pipe for good, audio file open. Repro (9027c65): real PATH ffmpeg behind `.cmd` (`ffmpeg %*`), 300 s WAV in scratch, stop after the first chunk → decode 0.81 s, orphan alive at 2/5/10/15 s, `os.rename` WinError 32 each time (format converter / Smart Rename fail on that file until sidecar restart). → reader closes stdout in its `finally` (only user) → orphan's next write fails, it exits (463a68b): no orphan at 2 s, rename OK at 2/5/10/15 s. Test: writer grandchild after a stop → write error + exit < 5 s (never before).
- Gap left (registry todo): a child that stalls without writing (hung share) keeps running + its file open until it writes or ends. Needs process-tree kill / Job object — app-wide, every ffmpeg call.
- Real files, read-only: A/B old vs new probe on 14 files (3 each AIFF / FLAC / M4A / MP3, 2 WAV): ffprobe facts + decode profile / duration / rc / stats identical, 5.35 vs 4.91 s total. `measure_file` ×3 + spectrogram PNG (1 file) OK. 17 files size + mtime + sha256 unchanged.
- Tests: `tests/test_quality_audit.py` 52 passed (2 new, both red before the fix), 5 repeat runs of the subprocess tests green; full suite on Windows (head 463a68b): 3842 passed / 15 skipped / 1 xfailed.

### 2026-12-17 — PR #139 review round 4: renamed files, mutagen errors
- PR #139 merged 2026-12-15 before this round → fixes on `feat/quality-audit-spectral` (75e4c5b, e4a97a6) need a follow-up PR into `main`.
- Path-only keys: Smart Rename (`os.rename` + `update_track_path`, size + mtime kept), Rekordbox relocate, format-converter relink → new path key → measurement missing (re-measured, old row orphaned; whole-library rename = whole ~35 min scan), override silently gone. Repro (real ffprobe/ffmpeg, synthetic 320k MP3, override C, `os.rename` + path update): measured False, tier B, no override, resume `['1']`, 1 + 1 orphan rows. → store schema 2: `track_id` on `measurements` + `overrides` (ALTER on open). `scanner.adopt_moved(tracks)` before report / scan jobs / retry ids / detail / override: a row whose path no track uses and whose file is gone moves to a track without a row — by track ID, else by a (size, mtime_ns) exactly one such row and one track share; rows at a library path without ID get it stamped. Override keeps its stored signature → `stale` only when the file differs (conversion). After: measured True, tier C, override not stale, resume `[]`, 0 orphans (e4a97a6).
- Guards (tests): row whose file is still there never moves (track removed from library, copy of its file added); two rows of one signature without ID → no move; relink to another file → moved by ID, stale, re-measured.
- Real data, read-only: library copy (5042 tracks, 4930 files) + copy of PC-run store `tmp/qt/proof2` (4916 rows, schema 1): migrated, 4910 IDs stamped, 6 rows without a track (files present) untouched, 0 moved; report summary + rows hash identical old vs new code; first pass 214 ms, then 33 ms. Synthetic 5000 files: whole-library rename → 5000 rows + 500 overrides moved in 1.2 s (one report), next pass 20 ms.
- Mutagen: `mp3_encoder_settings` caught OSError / ValueError only. `MutagenError` (wraps open errors) and `ID3UnsupportedVersionError` (ID3v2.5, also `NotImplementedError`) escaped `measure_file` → scan `failed`, nothing stored, `Retry unreadable` empty, every resume re-schedules. Repro (real tools, 320k MP3 + ID3v2.5 header): measured 1 / failed 1, last_error `ID3UnsupportedVersionError`, resume `['1']`. → catch `mutagen.MutagenError` + OSError / ValueError, LAME preset optional (75e4c5b): measured 2 / failed 0, resume `[]`.
- Gap left (registry todo): path reuse — track B renamed onto track A's old file name before any pass → B shows A's override (stale), A loses it.
- Tests: `tests/test_quality_audit.py` 56 passed (4 new, all red before their fix); full suite on Windows (e4a97a6): 3928 passed / 16 skipped / 1 xfailed. Not checked in the UI (API + store level only; response shapes unchanged).
