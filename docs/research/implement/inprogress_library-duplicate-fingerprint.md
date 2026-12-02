---
slug: library-duplicate-fingerprint
title: Duplicate finder - transcoding-robust audio fingerprint, cached + cancellable scan, match classes
owner: claude (dupfp agent)
created: 2026-12-02
last_updated: 2026-12-02
tags: [duplicates, fingerprint, library, performance]
related: [analysis-remix-detector, external-track-match-unified-module]
supersedes: []
superseded_by: []
---

# Duplicate finder - transcoding-robust audio fingerprint, cached + cancellable scan, match classes

> **Caveman+ style.** Light pipeline version: built autonomously on the user's instruction, no approval gate passed.
> State = folder + filename prefix. Never moved to `implemented_` without owner sign-off.

## Lifecycle

- 2026-12-02 — implement/inprogress_ — created; built autonomously on the user's instruction 2026-12-02: 'continue finish 0.1 ... dann geh zu 0.2 weiter und mach da weiter, was du selber machen kannst'

## Original Idea (verbatim — never edit)

> "Scan, Gruppen, Master wählen, Playcounts mergen."

(from the feature registry; no user wording on file)

---

## Prior Art

- **Shipped (main):** `POST /api/duplicates/scan` + `DuplicateView.jsx`. Fingerprint = `fingerprint_pcm_md5` (`app/audio_analyzer.py`): MD5 over first 30 s of 11025 Hz mono PCM. Only byte-identical decodes group.
- **PR #120 PC test (2026-11-28):** controlled set missed MP3-from-AIFF, 320->128 re-encode, 20-s trim. Whole library 4922 paths 81 s, 56 groups, loop lag up to 2.4 s, no cancel.
- **Rust:** `src-tauri/src/audio/fingerprint.rs` (Chromaprint-like, never called; needs a Tauri window, sidecar cannot call it).
- **Sister docs:** `inprogress_analysis-remix-detector` (variant clustering, M2 plans Rust-FP ingest), `inprogress_external-track-match-unified-module` (`fpcalc` PATH-detect for AcoustID). Neither owns local duplicate detection; this doc does not touch their code.

## Problem

MD5-of-PCM fingerprint misses every lossy copy (MP3 of an AIFF, 128k re-encode, AAC) and every trimmed copy. Scan recomputes everything (81 s), cannot be cancelled, runs on after leaving the page. UI shows one "% match" that is always 100 %.

## Goals / Non-goals

**Goals**
- Fingerprint robust to transcoding (lossless <-> MP3 320/128 <-> AAC) and trims (time-offset search).
- Cache per file (path + size + mtime).
- Scan off the event loop, progress, cancel.
- Classes: `exact` / `same recording, other encode` / `possible (trimmed/edit)`, each with confidence.
- DuplicateView: classes, progress, Cancel.

**Non-goals**
- Merge behaviour. Live merge waits on user decision 5 (merge without delete vs own DB layer).
- Remix / variant detection (remix-detector doc), AcoustID lookups (external-track-match doc).
- New dependency (numpy, scipy, soundfile, librosa, ffmpeg resolver only).

## Constraints

- No new deps (user brief 2026-12-02). Licences recorded only.
- Sidecar cannot invoke Tauri commands (`fingerprint.rs` `fingerprint_batch` needs `tauri::Window`).
- Library ~5000 tracks (copy: 5042 rows, 4922 readable paths); target 30k.
- Hub file `app/main.py`: smallest edits; logic in new modules.
- `app/audio_analyzer.py` belongs to analysis-* work: untouched.

## Dependencies

None — uses existing stack only (numpy, scipy, PATH ffmpeg for decode).

## Findings / Investigation

### 2026-12-02 — HK hash vs Rust fingerprint (controlled set)
- **Set:** 29 files under `tmp/dupset/` (copies; real sources sha256-unchanged): AIFF + WAV/FLAC of it, MP3 320/128, 320->128, AAC 256, trims 20 s start/end (+128k), cut 60-90 s, gain -3 dB, 44.1k resample, m4a->mp3, same file twice, retagged copy, 4 same-title pairs (2 other mix, 2 other song). 36 related pairs, 370 unrelated.
- **Rust port** (`src-tauri/src/audio/fingerprint.rs` faithful numpy port: nearest-neighbour 11025 Hz, 32 Goertzel bins, no offset search): 25/36 at sim >= 0.85, 0 FP. Misses all 20-s trims (sim 0.487 = random) and cut edit (0.66). Not callable from the sidecar anyway (`tauri::Window`).
- **HK + FFT offset search** (2048/256): 36/36 at BER <= 0.20, 0 FP; unrelated minimum 0.469; trims found at +20.02 s.
- **Synthesis:** HK in the sidecar. Rust stays unused (remix-detector M2 owns it).
- **Confidence:** high

### 2026-12-02 — encoder delay vs hop (library run 1)
- First whole-library run (hop 256): same-length AIFF/MP3 pairs BER 0.10-0.17; loop techno aligned 3.6-8.6 s off -> shown as "possible".
- PCM cross-correlation: lossy copies lag 13-25 ms (LAME 1105 samples @44.1k). Half a 46.4 ms hop = worst case.
- Hop 128 (23.2 ms): same pairs BER 0.005-0.10 at offset +-0.02 s; unrelated min 0.468; hash 38 ms/file (was 20). N_FFT 4096/hop 256 weaker (unrelated min 0.434).
- Fix: `HOP = 128`, `FP_VERSION = 2`; same-length pairs decided on best alignment within +-2 s first.
- **Confidence:** high

### 2026-12-02 — chained groups (library run 1)
- Union-find glued unrelated songs via DJ-set recordings (`REC-2026-02-2x.wav`): one group of 9 with Lady Gaga + Big Time Rush members at BER 1.0.
- Fix: split each component into reference + direct matches; leftovers group among themselves.
- **Confidence:** high

## Options Considered

### Option A — wire the Rust fingerprint
- Frontend calls `fingerprint_batch`, posts vectors to backend.
- Cons: Tauri only (browser dev mode has none), no cache, no cancel, no offset search, nearest-neighbour resample without anti-alias filter, single Goertzel bin per band. Evaluated on the controlled set (see Findings).

### Option B — Python sub-band energy-difference hash (Haitsma-Kalker style) in the sidecar
- ffmpeg decode to fixed-rate mono, STFT, log-spaced band energies, 32-bit words; BER compare with offset search.
- Inverted index on words for candidates, BER verify, union-find groups.

### Option C — Chromaprint `fpcalc`
- Not in the stack (PATH-detect only on this PC); new system dependency. Rejected.

## Recommendation

Option B — evaluation numbers in `## Findings` / `## Implementation Log`.

## Implementation Plan

### Scope
- New `app/audio_fingerprint.py` (decode + hash + compare), `app/duplicate_scan.py` (cache, candidates, classes, groups, job runner).
- `app/main.py`: scan route uses the new runner; cancel + latest routes.
- `DuplicateView.jsx`: classes, confidence, progress phases, Cancel, re-attach to a running scan.

### Files touched
- new: `app/audio_fingerprint.py`, `app/duplicate_scan.py`, `tests/test_audio_fingerprint.py`, `tests/test_duplicate_scan.py`
- edit: `app/main.py` (duplicate section only), `frontend/src/components/DuplicateView.jsx`, `tests/test_duplicate_grouping.py`

### Testing
- Unit: hash invariance (gain, small shift), offset search on trimmed signal, classifier, cache invalidation, cancel.
- PC: controlled set 12+ cases on copies under `tmp/`, whole library cold/warm, 30 hand-checked groups, cancel mid-scan, UI in Browser pane.

### Risks & rollback
- False positives on very similar productions (dub vs vocal mix) -> shown as "possible", never auto-merged.
- Cache file in `%APPDATA%/MusicLibraryManager/fingerprints.db`; delete = full rescan. Rollback = revert branch.

## Task Queue

- [ ] T1 lab: HK hash vs Rust port on controlled set, pick parameters
- [ ] T2 `app/audio_fingerprint.py` + tests
- [ ] T3 `app/duplicate_scan.py` cache + candidates + classes + tests
- [ ] T4 scan job: cancel, progress, off loop; routes in `app/main.py`
- [ ] T5 DuplicateView classes / progress / Cancel
- [ ] T6 PC proof: controlled set, whole library cold/warm, 30 groups, cancel, UI
- [ ] T7 registry, CHANGELOG, maps, PR

## Implementation Log

## Decision / Outcome

- [ ] owner sign-off -> `archived/implemented_`
