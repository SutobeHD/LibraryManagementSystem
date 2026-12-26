---
slug: library-duplicate-fingerprint
title: Duplicate finder - transcoding-robust audio fingerprint, cached + cancellable scan, match classes
owner: claude (dupfp agent)
created: 2026-12-02
last_updated: 2026-12-19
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
- 2026-12-09 — implement/inprogress_ — PC proof complete incl. UI; registry `getestet`; stays inprogress_ until owner sign-off (live merge waits on decision 5)
- 2026-12-10 — implement/inprogress_ — PR #138 open (`feat/duplicate-finder-fingerprint`); full suite at `1a5feeb` 3593 passed / 2 skipped; stays inprogress_ until owner sign-off
- 2026-12-12 — implement/inprogress_ — PR #138 review fixes (no-duplicate scan, cached I/O failures, reference ranking, merge of "possible" groups) + UI proof; stays inprogress_ until owner sign-off
- 2026-12-16 — implement/inprogress_ — PR #138 review: reference pool needs a copy (2-s band let another edit win, 'bass go'); stays inprogress_ until owner sign-off
- 2026-12-17 — implement/inprogress_ — PR #138 review: an edit with its own copy won the reference again; pool split into copy families; stays inprogress_ until owner sign-off
- 2026-12-17 — implement/inprogress_ — PR #138 review: a lossy-only edit family beat a lossless original; families ranked lossless first, then length; stays inprogress_ until owner sign-off
- 2026-12-19 — implement/inprogress_ — live merge without delete (user decision 2026-12-17, `live-duplikat-merge`): T8-T11 on `feat/duplicate-live-merge`; stays inprogress_ until owner sign-off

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
- Deleting library rows in the live library. Decided 2026-12-17: live merge without delete (entries + plays to the kept track, duplicate marked, undo) -> T8-T11. Real delete = own DB layer (`rbox-upgrade`).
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

### 2026-12-02 — controlled set through the app scan (FP_VERSION 2)
- 30 copies under `tmp/dupset/` (set above + `A6` AAC 256 of the AIFF). `duplicate_scan.run_scan`, fresh cache: cold 1.63 s, warm 0.32 s, groups identical.
- 22/22 named cases right. exact: same file twice, retag, AIFF/WAV, AIFF/FLAC (conf 1.0). encode: MP3 320 (BER 0.005), MP3 128 (0.029), 320->128 (0.029), AAC 256 (0.026 / 0.027), gain -3 dB (0.000), 48k->44.1k (0.000), m4a->MP3 (0.005). partial: 20 s trim start (+19.99 s, 0.036), trim end MP3 320 (0.005), trim start MP3 128 (+19.99 s, 0.048), 60-90 s cut (0.157, conf 0.686).
- All pairs: related 42/42 in one group; unrelated 0/393 grouped (2 other-mix + 2 other-song same-title pairs apart).
- **Confidence:** high

### 2026-12-02 — whole library (copy, 5042 rows, 4910 readable files)
- Cold 209.5 s server (fingerprints 203 s, 8 workers, ffmpeg max 8); warm 6.9 s (fingerprints 0.8 s, match 5.9 s). Old MD5 scan: 81 s every time, no cache.
- 323 groups: 22 exact, 267 encode, 34 partial; 703 files. Warm == cold.
- Candidate index recall vs brute force over same-length pairs: 380/380 encode-level pairs (35.5 s brute force vs 1.3 s index).
- Old MD5 groups: 51/51 inside one new group.
- Cancel at 801/4910: done in 0.064 s, 0 ffmpeg left, 801 prints cached and reused by the next scan.
- Event-loop lag (50 ms probe) max 144 ms during fingerprinting (old: 2.4 s).
- **Confidence:** high

### 2026-12-02 — 30 hand-checked library groups
- Sample: 6 exact random, 6 lowest + 6 random encode, 6 lowest + 6 random partial. Check: tags/length + second 120 s window from 150 s, aligned independently.
- exact 6/6 right (BER 0 both windows). encode 12/12 right: lowest conf 0.774 (BER 0.113, POP THAT AIFF vs MP3), second window 0.02-0.18. No encode pair between BER 0.113 and the 0.20 limit.
- partial 11/12 share real audio, mostly not copies to merge: 5 extended vs original edit, 2 DJ-recording groups (a recording with 5 other recordings + `Applause.mp3`; 56-s recording vs the full song), 1 mashup containing the original, 1 test clip cut from a track, 1 120-s preview, 1 other edit. Copies: only preview + test clip.
- 1 false positive: `Rill - Onyx` vs `Rill - Adou`, conf 0.204 (BER 0.287, 29 s overlap), second window 0.363 at another offset. Same producer, shared material (see null set below: far under any unrelated pair). Shown as "possible", lowest confidence of all groups.
- **Confidence:** medium (no listening test; second window is a proxy)

### 2026-12-02 — null set: unrelated same-genre pairs
- 80 tracks from 5 hard-dance folders (hard techno 160, schranz, hardtrance bounce), every pair aligned over all offsets (>= 20 s overlap): 3160 pairs in 27 s.
- 3146 unrelated pairs: best-offset BER min 0.415, p1 0.448, median 0.484. Short overlaps (20-30 s, n=2325) min 0.419. Partial limit 0.30 sits far below -> no tightening needed; Rill pair (0.287) shares real material.
- Missed by design: `Massive Attack` vs its `REG 2024 HARDER RE-EDIT` (0.483): tempo-changed versions do not align (remix-detector scope).
- **Confidence:** high

### 2026-12-09 — UI in the Browser pane (own library copy, live mode)
- Warm scan: click -> group list 8.8 s (server 5.8 s). Chips All 323 / Exact 22 / Other encode 267 / Possible 34; cards show class, confidence, length, offset.
- 400 cache rows dropped: progress "Fingerprinting audio… 4518/4910, 4510 from cache". Cancel at 4670: backend 0.04 s, UI note 1 s, 0 ffmpeg left, 161 new prints kept. Rescan reads 239 files, 16.6 s; groups identical to the 2026-12-02 run (323/323 signatures incl. class, confidence, offset).
- Cancel in the match phase: 0.22 s (waits for the 1.6 s candidate index).
- Leave + return: last result in 0.4 s, no toast; running scan re-attached in 0.1 s. Scan started via API + UI click -> 409 -> "already running" toast + progress.
- Bug: "Auto (best quality)" sorted by the library bitrate. master.db holds the PCM rate (1536/1411) for all 861 AAC `.m4a` (real median 269 kbps) and 0 for all 165 FLAC -> 144/323 groups pre-selected another master than the reference, 23 kept the lossy copy. Fix `bb16ee8`: default master = reference member; UI 323/323 KEEP = reference.
- Merge unchanged: 409 toast, copy master.db sha256 unchanged; real sources 14/14 unchanged. View has no audio element.
- **Confidence:** high

### 2026-12-10 — decode hung before ffmpeg started
- PATH `ffmpeg` = MSIX app-execution alias (Lexicon, `WindowsApps`). Since 2026-12-09 23:51 `CreateProcess` on it blocks: `Popen` never returns, decode timeout never starts, Cancel finds no process to kill.
- Before fix: job stayed "running" after Cancel (repro: still running 3 s after cancel) -> every later scan 409 until restart.
- Fix `1a5feeb`, proven against the real hung alias: Cancel -> "cancelled" in 0.08 s; no Cancel -> scan error after 90.1 s ("the decoder did not finish within 90 s ... check the ffmpeg path in the settings"). Blocked thread stays until restart.
- **Confidence:** high

### 2026-12-11 — PR #138 review: reference + merge of "possible" groups
- Reference key was (lossless, rounded length, kbps): 56-s WAV recording holding 40 s of a 184-s MP3 song = reference (#317), 162-s AIFF edit over the 331-s original MP3 (#310); MP3 128 with 0.6 s more lead-in over MP3 320.
- Now per split step: full length = within 2 s (`ENCODE_MAX_DUR_DIFF_S`) of the longest remaining member; then lossless, then real kbps (2026-12-16: only full-length files with a copy + their copies; 2026-12-17: one copy family of them, one with a lossless file first, then the one of the longest file). Real prints (4910): 323 groups, classes 22/267/34 unchanged, 322/323 member sets identical, #311 reference = 291-s m4a (178-s remix drops out: matched only the old reference). References: 4 changed as meant (#317, #310, 2 by kbps inside the 2-s band). First count said 5: the fifth ('bass go') was a regression, one member went encode -> partial (see 2026-12-16).
- Long recordings stay references of the tracks they contain (WAV recordings already were: lossless + longest).
- Merge: partial groups got the one-click merge of exact copies (every member but the KEEP removed, no confirm). Now per-card "Remove" tick: copies pre-ticked only when the KEEP is the reference or a copy of it, partial members never; merge always confirms with the list.
- **Confidence:** high

### 2026-12-12 — UI proof of the review fixes (Browser pane, own library copy, live)
- Warm scan 4910 cached: 323 groups, chips 22 / 267 / 34 (unchanged).
- #317: KEEP = reference = 184-s song (was the 56-s recording); recording "Stays", Merge disabled. Tick -> confirm "Remove 1 track from the library?" lists `POSSIBLE MATCH 46%, 0:56, offset +9.9 s` + possible-match warning. Cancel -> no request.
- #319 (7 tracks): KEEP 343-s recording, all 6 possible members stay, Merge disabled (old: one click removed 6 incl. `Applause.mp3`).
- Mixed group (FLAC ref, MP3 encode, 75-s test clip): MP3 pre-ticked, clip stays. KEEP = MP3 -> FLAC pre-ticked; KEEP = clip -> nothing ticked, Merge disabled. Confirm -> exactly 1 XHR, 1 path -> live 409 toast.
- No-duplicate scan over 3 unrelated real files: status done, 0 groups; view shows "No duplicates found".
- Copy master.db + 5 real files: size / mtime / sha256 unchanged.
- **Confidence:** high

### 2026-12-16 — PR #138 review: 2-s band let another edit be the reference
- Group 'bass go': original AIFF 305.07 s (1535.997 kbps), its MP3 320 305.08 s (encode 0.945, BER 0.028), Luzius Schranz edit AIFF 303.55 s (1536.027 kbps, partial 0.548). Length band = all 3 full length; edit won on tag bytes -> reference. Original + MP3 only partial (0.548 / 0.542): auto KEEP = other artist's edit, MP3 copy not pre-ticked when the original is kept.
- Fix `9353b90`: pool = full-length files with an exact/encode copy + those copies; all full-length files only when none has a copy. Then lossless, then kbps.
- Real prints (4910): vs `e1afe0d` only 'bass go' changes (original = reference, MP3 encode 0.945, edit partial 0.548 = pre-`502b5c6` state). Dump byte-identical to the reviewer's variant (band = longest + its copies). Vs pre-`502b5c6`: 4 references changed + #311 member set.
- Synthetic (edit = first half of the song + other music): MP3 longest / edit longest / original > 2 s below the edit. New rule 3/3; reviewer's variant 1/3 (edit longest -> edit stays reference); has-a-copy filter without the copies 2/3 (original outside the band -> MP3 reference, lossless original pre-ticked); `e1afe0d` 0/3.
- UI (Browser pane, own library copy, live): warm scan 4909/4910 from cache, 323 groups in 6.2 s. 'Bass Go': KEEP = reference = original AIFF 5:05; MP3 320 "Other encode 95%" pre-ticked; Schranz edit 5:04 "Possible 55%" stays. Merge not clicked. Copy master.db + 3 real files: size / mtime / sha256 unchanged.
- Cost: `9353b90` searched the copies of every full-length file on every pick -> cubic in a big component of one length (1000-file chain 15 s vs 0.34 s before; 3.2 M relation lookups at 300 files). `f240972` caches each file's copies once per component (members only leave). Real prints: groups byte-identical, classify calls 514 = 514; 12 synthetic big components identical; 1000-file chain 0.37 s. Real library: largest component 9.
- **Confidence:** high

### 2026-12-17 — PR #138 review: an edit with its own copy
- Gap in `9353b90`: pool = every full-length file with a copy + those copies. Edit with a copy of its own -> both copy families in the pool -> lossless / kbps (tag bytes) decide again.
- Probe ('bass go' shape + `bass go (edit).mp3`, noisy copy of the edit, 303.56 s) at `2d868b8`: reference = edit AIFF, edit MP3 encode 0.921, original AIFF partial 0.505, original MP3 partial 0.463 = the reported failure. Exact retag copy of the edit instead of the MP3: same.
- Fix `b25596d`: union-find over the found x -> copies edges = copy families; only the family holding the longest pool file counts (tie: lowest index), then lossless, then kbps. = reviewer's variant G.
- Real prints (4910): groups byte-identical to `2d868b8` (323, 22/267/34, dump sha256 equal); shape absent from the library.
- Synthetic: 5 cases (3 old + edit with its MP3 + edit with an exact copy) pass; the 2 new ones fail on `2d868b8`. 1000-file chain 0.64 s, 1179499 relation lookups (`2d868b8` 0.69 s, 1179400).
- Open: edit family holds the longest file (edit or its copy longest) -> edit stays reference, original + its copy partial, copy not pre-ticked. Length cannot tell original from edit -> registry todo. Not the same on `2d868b8` (corrected in the next review): there lossless, then kbps over both families decided (2 AIFFs: tag bytes; lossy-only edit: the lossless original won).
- **Confidence:** high

### 2026-12-17 — PR #138 review: lossy-only edit family beat a lossless original
- Gap in `b25596d`: family of the longest file first, quality only inside it -> "lossless first" lost between families. Edit up to 2 s longer, only MP3s, with a copy of its own -> edit's lossy MP3 = reference.
- Probe (song/edit helpers of the tests; original AIFF 303.6 s + MP3 320 303.61 s; edit 305.08 s), reference per version:

| Shape | `2d868b8` | `b25596d` | `bc50159` |
|---|---|---|---|
| Edit MP3 + exact copy | orig AIFF | edit MP3 (orig AIFF partial 0.462, MP3 0.448) | orig AIFF |
| Edit MP3 320 + MP3 128 | orig AIFF | edit MP3 320 | orig AIFF |
| 2 AIFF families, edit +1200 B tags | edit AIFF | edit AIFF | edit AIFF |
| 2 AIFF families, orig +2000 B tags | orig AIFF | edit AIFF | edit AIFF |
| Orig only MP3s (longer), edit AIFF + MP3 | edit AIFF | orig MP3 320 | edit AIFF |

- Fix `bc50159` (= reviewer's variant, tie as `b25596d`): families ranked by (has a lossless file, longest file, lowest index of it), then lossless, then kbps inside. = `b25596d` when both or neither family is lossless, = `2d868b8` when only one is.
- Trade-off (last row): lossless edit with a copy beats a longer lossy-only original with copies. Lossless first keeps the auto KEEP the best file; wrong family = conservative (only the KEEP family's copies pre-ticked).
- Real prints (4910 cache copy): groups byte-identical to `50ea469` and `2d868b8` (323, 22/267/34, 702 files, dump sha256 `068ea947`).
- Synthetic: 2 new cases (edit MP3 + exact copy, edit MP3 320 + 128) fail on `50ea469`, pass now; 5 'bass go' cases pass on both. 1000-file chain: 1179499 relation lookups, groups identical, 0.41 s (`50ea469` 0.51 s).
- Real audio (tmp/ copy of a real AIFF, 373.05 s, + MP3 320; edit = its first 60 s + another track, 374.6 s, as MP3 320 + retagged copy + MP3 128): classes original MP3 encode 0.991, edit copy exact, edit 128 encode 0.934, original <-> edit partial 0.46-0.49. Reference: `50ea469` edit MP3; `bc50159` / `2d868b8` original AIFF.
- UI (Browser pane, own library copy, live; scan via API over those 5 files): `50ea469` KEEP = edit MP3, exact copy + MP3 128 pre-ticked, original AIFF + MP3 "Possible 49%" stay. `bc50159` KEEP = original AIFF 6:13, MP3 "Other encode 99%" pre-ticked, 3 edit MP3s "Possible" stay ("1 track(s) will be removed, 3 stay"). No console errors. Merge not clicked; 2 real source AIFFs unchanged (size / mtime / sha256).
- Full suite at `bc50159`: 3990 passed, 16 skipped, 1 xfailed, 0 failed (360 s).
- Open (star split, also on `2d868b8`): the other family hangs as partial on the reference -> its own copy pair is lost. Its copy is not pre-ticked; a copy that does not match the reference sits in no group (synthetic noisy edit MP3 128; the real 128 encode above still matched, partial 0.46). Fix = one group per copy family -> design decision, registry todo.
- **Confidence:** high

### 2026-12-19 — live merge: what rbox 0.1.7 writes (scratch copy, row by row)
- Every call commits; no transaction over several calls -> a merge = list of small writes, each read back, taken back in reverse on failure.
- `create_playlist_song(pid, cid, n)`: n = 1..len+1, followers +1, double entries allowed, new row ID + UUID. Folder / smart list = "Invalid parent ID".
- `delete_playlist_song(row)`: hard delete, followers -1. `delete_playlist_songs` not atomic (first rows gone before an unknown ID raises) -> unused.
- `update_content`: only set columns + `rb_local_usn` + `updated_at`; `None` = column untouched -> NULL comes back as '' / 0.
- Marker = comment prefix `[Duplicate] `, no colour: the user's 8 colour labels have own names, 2 of 38 smart lists filter on colour, none on comment / plays. 3330 comments end in the `/* My Tag */` block -> old text stays untouched behind the marker.
- 1844 entries sit on playlist folders, 20 on deleted playlists: rbox cannot write them, they stay (`stays.playlist_folders`).
- **Confidence:** high

### 2026-12-19 — live merge: proof on a library copy (5042 tracks, 323 groups)
- 5 real groups through the API, 20 tables dumped before / merged / undone (pyrekordbox 0.4.4 reader):

| Group | Entries moved / dropped | Plays | Duplicate |
|---|---|---|---|
| duplicate + kept track in one playlist | 1 / 1 | 1 + 1 = 2 | marked |
| plays on both | 1 / 0 | 1 + 1 = 2 | marked |
| comment with My Tag block | 9 / 0 | 0 + 2 = 2 | marker in front, text unchanged |
| two duplicates | 9 / 0 | 0 + 3 = 3 | both marked |
| no comment | 1 / 0 | 1 + 0 | `[Duplicate]` |

- Merged: only `djmdSongPlaylist` (21 new, 22 gone, 17 playlists, TrackNo without gaps) and `djmdContent` (6 comments, 4 play counts) differ; no row deleted.
- Undone: all playlists as before (TrackNo + track), no content row differs. Not restored: row IDs of the 22 re-created entries, `rb_local_usn` / `updated_at`.
- 0.5-4.6 s per merge (rbox ~0.2 s per write). 8 real audio files: size, mtime, sha256 unchanged.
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

Option B. HK hash + offset search finds 36/36 related controlled pairs incl. every trim (Rust port 25/36, all trims missed), runs in the sidecar (browser dev mode too), caches per file, cancels. Rust fingerprint stays unused.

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

- [x] T1 lab: HK hash vs Rust port on controlled set, pick parameters
- [x] T2 `app/audio_fingerprint.py` + tests
- [x] T3 `app/duplicate_scan.py` cache + candidates + classes + tests
- [x] T4 scan job: cancel, progress, off loop; routes in `app/main.py`
- [x] T5 DuplicateView classes / progress / Cancel
- [x] T6 PC proof: controlled set, whole library cold/warm, 30 groups, cancel, UI
- [x] T7 registry, CHANGELOG, maps, PR
- [x] T8 live merge without delete: `app/duplicate_live_merge.py` (plan, undo record, snapshot, compensated writes), live branch of `POST /api/duplicates/merge`
- [x] T9 undo: `POST /api/duplicates/merge/undo`, `GET /api/duplicates/merges`, `POST /api/duplicates/merge/preview` (what moves, what stays)
- [x] T10 DuplicateView live mode: dialog, merged state, Undo merge
- [x] T11 PC proof: 5 real groups on a copy, tables before / merged / undone, rbox + pyrekordbox open (through the API; UI check still open)
- [ ] T12 delete the duplicate row itself: own DB layer (`rbox-upgrade`)

## Implementation Log

- 2026-12-02 — `fda3fb6` backend: `app/audio_fingerprint.py` (HK hash, BER, FFT offset search), `app/duplicate_scan.py` (cache, value-sampled inverted index, classes, groups, job runner); routes scan (409 while running) / cancel / latest. Merge untouched.
- 2026-12-02 — `558f40d` frontend: DuplicateView class badges + filter chips, confidence, length/offset per card, phase progress, Cancel, re-attach via `/latest`.
- 2026-12-02 — `bcbf600` hop 256 -> 128 (`FP_VERSION` 2) against encoder delay; same-length pairs decided within +-2 s first; components split, no chains.
- 2026-12-02 — `1f3ab93` scan task ending without a final status (cancelled task, test fake) no longer leaves the job "running" -> 409 forever. PR #134's `test_duplicate_scan_offloop.py` green on this branch.
- 2026-12-02 — `f72c43e` duplicate handlers import `app.duplicate_scan` lazily: sidecar boot no longer loads numpy (`test_librosa_lazy_import`).
- 2026-12-09 — `bb16ee8` DuplicateView default master = scan reference (`frontend/src/utils/duplicateMaster.js` + node:test), not the library bitrate.
- 2026-12-10 — `1a5feeb` workers wait on each decode in 0.25 s steps: Cancel ends the scan even when `Popen` never returns; a decode still open after 90 s fails the scan with a hint to the ffmpeg path setting. 2 regression tests.
- 2026-12-10 — `e0f7945` scan of a library without duplicates ended in status "error" (`maximum.reduceat` IndexError on empty key arrays): now "done", 0 groups. Regression: no-duplicate prints, run_scan, route.
- 2026-12-10 — `8b5608d` ffmpeg open/read failures (file gone, locked: exit 4294967294 / 254, never negative) and failures of files changed since the index stat are transient: no permanent "unreadable" cache row.
- 2026-12-11 — `502b5c6` reference = best copy among the full-length members (2-s band), then lossless, then kbps; 2 regression tests.
- 2026-12-11 — `89f2b9f` DuplicateView: per-card "Remove" tick, possible matches never pre-ticked, merge confirm lists class / length / offset; node:test for the remove list.
- 2026-12-16 — `9353b90` reference pool = full-length files with an exact/encode copy + those copies: another edit within 2 s without a copy of its own no longer the reference ('bass go'); 3 regression cases.
- 2026-12-16 — `f240972` copies of a file found once per component, not per pick (cubic -> quadratic in a big component); test caps relation lookups of a 300-file chain at 2 n².
- 2026-12-17 — `b25596d` pool split into copy families, only the family of the longest pool file counts: an edit with its own copy (MP3 / exact) no longer the reference; 2 regression cases. Edit family holding the longest file: still the edit (registry todo).
- 2026-12-17 — `bc50159` copy families ranked by a lossless file first, then the longest file: a longer lossy-only edit family no longer beats the lossless original with its copy; 2 regression cases.
- 2026-12-19 — `c2e44c0` + `769b731` live merge: writes `_PlaylistStep` / `_ContentWrite` (read back, reversible); undo record in the shared log (`metadata_fixer_log.db`, run kind `duplicate_merge`, per library) and `master.db.dupmergebak-*` (first merge per session, 3 sets kept) before the first write; a failure at any of the 11 writes of the test merge leaves the library as it was. `/api/tools/duplicates/*` stay 409 in live mode (they delete).
- 2026-12-19 — `fce672e` DuplicateView live mode: "Merge" ticks, dialog from the preview, merged box with Undo merge (also after rescan / restart), conflicts listed before a partial undo.

## Decision / Outcome

- [ ] owner sign-off -> `archived/implemented_`
