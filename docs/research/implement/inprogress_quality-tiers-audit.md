---
slug: quality-tiers-audit
title: Quality audit A-D - spectral measurement, flags, override, spectrogram, re-format plan
owner: agent qtiers
created: 2026-12-02
last_updated: 2026-12-02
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

## Original Idea (verbatim — never edit)

"Ehrliche Qualitätskarte (Papier- + Spektral-Rating, schlechteres gewinnt) als Basis für das große Re-Format." (from the feature registry; no user wording on file)

---

## Prior Art

- **Registry:** `quality-tiers-audit` (partial) — paper-only count 2026-10-24 (A 301 / B 4240 / C 35 / D 126), tiers + thresholds user-confirmed (memory "Quality Tiers").
- **Dev scripts on `main`:** `scripts/dev/scan_audio_quality.py` + `rescan_unreadable.py` — ffprobe-only bucket scan, no spectrum, no tiers. Kept; "retry unreadable" idea ported as `retry_failed` scan.
- **Active research:** [accepted_library-quality-upgrade-finder](accepted_library-quality-upgrade-finder.md) — plans `app/quality_engine.py` (`POST /api/quality/probe`, librosa, "highest bin > -60 dBFS" cutoff). Not built. This doc delivers the measurement it needs; upgrade-finder consumes the store instead of re-measuring (registry note).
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
- Measurement: one full ffmpeg decode → loudness-gated mean-dB STFT profile (bounded memory) → highest lowpass step into a flat floor = encoder edge; cutoff = highest bin 10 dB above that floor (keeps LAME's attenuated sfb21 band as content). No step → highest bin within 60 dB of peak (user "-60 dB" rule) or 10 dB above top-band floor.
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
- **T1 path injection:** no path parameter anywhere → N/A. **T2 resource exhaustion:** one scan at a time (409), workers ≤ 4, spectrogram renders ≤ 2 concurrent, decode timeout 600 s, stderr capped 64 kB. **T3 audio write:** ffmpeg writes only to `pipe:1`; tests + PC fingerprints.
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
