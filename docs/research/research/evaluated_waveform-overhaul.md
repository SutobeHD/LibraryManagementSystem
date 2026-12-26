---
slug: waveform-overhaul
title: Waveform Overhaul — display types, multi-band rendering, color presets
owner: tb
created: 2026-05-20
last_updated: 2026-12-26
tags: []
related: []
---

# Waveform Overhaul — display types, multi-band rendering, color presets

> **Caveman style.** Fragments, bullets. Drop articles/filler/hedges. No prose paragraphs. Respect per-section caps below.
> State = folder + filename prefix (not frontmatter). Lifecycle = audit trail. See `../README.md`.
> Routines advance this doc by state. 4 user gates: A `ideagate_`, B `midgate_`, C `plangate_`, D PR-merge.

## Lifecycle

- 2026-05-20 — `research/idea_` — created from template
- 2026-05-20 — `research/drafting_` — Stage 1: idea worked up — Problem → Research Plan
- 2026-05-20 — `research/ideagate_` — drafted + idea-verified, awaiting GATE A
- 2026-10-11 — `research/exploring_` — ported from `origin/claude/keen-galileo-61576d@d124ef4` on 2026-10-11 (branch never merged, doc existed only there). Legacy `ideagate_` retired by the 2026-05-31 single-gate migration; Idea Verification 2026-05-20 = PASS, so mapped to the post-Stage-1 state `exploring_` (README: `drafting_` + Idea-Verifier PASS → `exploring_`). Body verbatim — its GATE A/B/C markers are legacy template, not open gates; Findings still empty.
- 2026-12-26 — `research/exploring_` — Stage 2: 8 Findings against `main` 5f11c89 + PR #173, measured on the library copy; Adversarial, Citation, Verification added
- 2026-12-26 — `research/evaluated_` — verifier PASS; Recommendation = Option B (3 bands, one renderer, palettes), N bands as Option C on top
- 2026-12-26 — `research/evaluated_` — review of PR #189: Findings 1, 2, 4, 5, 8, Options and Adversarial corrected in place before merge (mode button in Ranking, disk cache of the route, mp3 offset); Finding 9 added (re-measurement, cause of the mp3 offset). Recommendation unchanged

## Original Idea (verbatim — never edit)

<!--
Written ONCE by the user. 1–3 sentences, raw. NEVER edited after — not by routines, not by the user.
Every verifier (Stage 1 idea-check, Stage 2 research-check, Stage 3 plan-review) checks its work
against this block. It is the anchor against scope-creep and misreading.
-->

More waveform display types — distinct rendering styles/kinds, not just recolors — each offering several fixed, consistent color palettes to pick from. Support configurable frequency-band counts beyond today's 3-band split (e.g. 6-band) with user-adjustable color thresholds, but always ship sensible presets as defaults. Inspiration: deadmau5's in-development DJ software (https://www.youtube.com/watch?v=A2lwxhFPPDI).

---

> ↓ Stage 1 — `drafting_`. `research-draft` fills Problem → Research Plan. Agent 2 fills Idea Verification.

## Problem

One render style only (wavesurfer.js bar) + 4 color modes (blue / rgb / 3band / custom). Band count hardcoded 3; split thresholds hardcoded 200/2500 Hz; some band colors hardcoded despite a settings UI. No named palette presets. DJs want richer, finer waveform reading. Competitors (Rekordbox, Serato, deadmau5's tool) ship more styles + bands.

## Goals / Non-goals

**Goals**
- Multiple waveform render styles/types — selectable, not just recolors.
- Per style: several fixed, named color palettes — consistent set.
- Configurable band count beyond 3 (e.g. 6-band).
- User-adjustable per-band frequency thresholds.
- Every option always has a sensible preset/default — never unconfigured.

**Non-goals**
- Realtime / audio-reactive live visuals — offline track waveform only.
- Changing CDJ export waveform formats (pwv2/3/5/6/7 — Pioneer byte-locked).
- Backend analysis-pipeline rearchitecture beyond band-split generalization.
- Beat-grid / cue / phrase overlays — separate features.

## Constraints

> 2026-12-26: code refs below are from May and partly wrong today. Finding 1 supersedes them.

- wavesurfer.js **7.12.6**. Current multi-band = one slave WaveSurfer instance + one filtered-audio Blob per band (`frontend/src/components/waveform/useMultibandLayers.js`). N bands → N instances + N Blobs → memory + CPU scale with N. `frontend/package.json:26`.
- Backend band split: 4th-order Butterworth, **hardcoded 200 / 2500 Hz**, RMS @ 150 fps. `app/analysis_engine.py:879-915`.
- API `/api/audio/waveform` returns `rgb_low/mid/high` float arrays + `pwv7`. `app/main.py:663`.
- CDJ export formats `pwv2/3/5/6/7` byte-locked to Pioneer hardware — 3-band fixed there. Extra bands are **frontend-display-only**, cannot feed CDJ export. `app/analysis_engine.py`.
- Existing settings: `waveform_visual_mode`, `waveform_color_low/mid/high`. `frontend/src/components/settings/SettingsAppearance.jsx:15-54`.
- Band colors partly hardcoded despite the settings UI: `useMultibandLayers.js:54-56`, `frontend/src/components/shared/WaveformMiniCanvas.jsx:32-46`.
- 4 render contexts share renderers — main editor, overview strip, ranking view, track-table thumbnail. New styles must work (or degrade) across all.

## Prior Art

- **Shipped:** CDJ encoding fixes, `../../reference/rbxport/waveform.md` §8.1 rows 1-13 (tag layout, colours, geometry in §2-§5, input for this doc in §9).
- **Active:** PR #173 track-editor page; full-mode removal decided (`docs/features/_decisions.toml:230`). Neither builds band colours.
- **External:** rekordbox BLUE/RGB/3Band; Mixxx 7 types, 3 bands; Traktor 4 fixed schemes. Sources in Finding 6.
- **Confidence:** high (code), medium (external, partly archived pages)

## Dependencies

None new. wavesurfer.js 7.12.6 (`frontend/package.json:25`), numpy, scipy are in the project.

## Open Questions

1. Which waveform render styles are feasible with wavesurfer.js 7.12.6 — custom-renderer API vs. replacing it with a custom canvas renderer? Enumerate feasible styles (bars, filled outline, mirror, dots/spectrum, stereo-split) + integration cost each.
2. Can the band split generalize 3 → N (e.g. 6) end-to-end — backend Butterworth bank + frontend render — without breaking `pwv7`? What is the sane max N (perf + perceptual)?
3. Frequency thresholds — expose as user-editable? What default band-edge sets for 3 / 4 / 6 / N bands are perceptually sound (octave / mel / Rekordbox-like)?
4. Color-palette model — how to structure named, fixed, consistent palettes per render style with an always-present default? Data schema + which presets to ship.
5. How do competitors (Rekordbox, Serato, Traktor, deadmau5's tool) present waveform render styles + multi-band visualization — what is the table-stakes set?

## Research Plan

- Agent 1 — Render styles: wavesurfer 7.12.6 custom-renderer vs custom-canvas; feasible style list + integration cost.
- Agent 2 — N-band feasibility: backend 3→N Butterworth split, frontend N-band render, sane max N, perf, `pwv7` impact.
- Agent 3 — Frequency thresholds: perceptually-sound default band-edge sets (3/4/6/N); editable or fixed.
- Agent 4 — Palette/preset model: data schema, named palettes per style, always-a-default rule, preset ship-list.
- Agent 5 — Competitor UX: Rekordbox / Serato / Traktor / deadmau5 waveform render styles + band visualization.

## Idea Verification

### 2026-05-20 — PASS
- Draft faithfully serves all idea elements: render styles (not recolors), fixed per-style palettes, N-band beyond 3, user-adjustable thresholds, always-present presets, deadmau5 inspiration. Non-goals fence scope; Open Questions resolvable; Research Plan covers them 1:1.

---

> ⛔ GATE A — user `/gate-pass` (→ `exploring_`) or `/gate-reject` (→ `drafting_`).
> ↓ Stage 2 — `exploring_`. `research-explore` runs parallel agents, fills Findings.

## Findings / Investigation

Dated subsections, append-only. ≤150 words each (current template cap). Never edit past entries — supersede.
Code refs = `main` 5f11c89. PR #173 refs = `origin/feat/track-editor-page` d3bc5be. Not merged at time of writing.

### 2026-12-26 — 1. What the code looks like today (supersedes Constraints)
- CDJ writer: 200/2000 Hz, 2nd order (`app/analysis_engine.py:1398-1400`), not 200/2500.
- API `/api/audio/waveform` (`app/main.py:1058`): own split 250/2500 Hz, 3rd order, RMS (`app/services.py:634-702`). Returns `low/mid/high`, no `pwv7`.
- DAW: 400/2000 Hz (`frontend/src/utils/AudioBandAnalyzer.js:19-24`). Rust: 250/4000 Hz (`src-tauri/src/audio/analysis.rs:8-11`). Four splits, four pictures of one track.
- No Blob per band anymore. Slaves draw precomputed peaks, but still 3 extra WaveSurfer instances + RAF sync (`useMultibandLayers.js:115-186`).
- Colours hardcoded (`useMultibandLayers.js:7-18`). No entry for `custom` → plain wave (`:95-99`). `waveform_color_*` read only by the settings page.
- `custom` = value the "take over Rekordbox colours" button sets (`SettingsAppearance.jsx:25-31`). Button therefore turns band colours off. Bug.
- Second half: mode button in Ranking cycles only blue/rgb/3band and saves (`WaveformEditor.jsx:174-185`). One click overwrites a stored `custom` with `blue`; the button never gets back to it.
- **Confidence:** high (read)

### 2026-12-26 — 2. What the track editor (PR #173) and the full-mode removal settle
- Settled: where zoom, cues, loops, grid live = editor page. Not part of this doc.
- Settled: render contexts. Ranking (`RankingView.jsx:622-629`) and track editor. Studio after 1.0. Track-table thumbnail never existed; `WaveformMiniCanvas` only used by Studio overview.
- Consequence: removal takes the mode button of the full toolbar (`WaveformControls.jsx:162-164,194`), which no view renders. Ranking keeps its own (`WaveformSimpleView.jsx:46-52`) = natural place for the style picker. Only the track editor has none.
- Not settled: OQ 1-5. Editor draws one colour (`TrackWaveform.jsx:334`, `visualMode="plain"`), reads no waveform setting. It is a second consumer without bands.
- New constraint: cues have colours. Editor cursor is white because cyan = hot cue B. Palettes must not hide markers.
- `useMultibandLayers.js` + `WaveformCanvas.jsx` stay after the removal, so the base for a renderer stays.
- **Confidence:** high for PR #173 (read); medium for the removal (planned, no branch yet)

### 2026-12-26 — 3. OQ1: render styles
- wavesurfer 7.12.6 can draw N bands in ONE instance: peaks array = N channels, `splitChannels[i]` gives each own colour, `overlay: true` stacks them ([renderer.ts](https://raw.githubusercontent.com/katspaugh/wavesurfer.js/7.12.6/src/renderer.ts) `render`, `renderChannel`). Replaces slaves + sync loop.
- `renderFunction(channelData, ctx)` = free drawing, but gets no column offset, and only 2 channels without `splitChannels`. Colour mixed from 3 bands per column (RGB, 3Band combination colours) therefore needs an own canvas.
- Cost per style (estimate): S = filled, bars, mirrored/bottom, overlaid bands (options only). M = outline, stacked, RGB mix, 3Band combination. L = dots/spectrum (needs FFT data). Stereo split S, but needs stereo peaks and doubles height.
- Own canvas for everything: possible, `daw/timeline/useTimelineRender.js` does it (1360 lines, shared with Studio features). Not needed for S/M styles.
- **Confidence:** high (source read); effort = estimate; overlay not run in the app

### 2026-12-26 — 4. OQ2: N bands, sane maximum
- Rekordbox data first: 5074 of 5075 library tracks have a `.2EX` file; 5123 of 5125 `PWV7` tags non-empty. Reading: 0.7 ms, 128 kB. `generate_multiband_waveform` on same 10 tracks: 1.1 s, 2.6 MB JSON (both at 150/s, medians). 3 bands need no audio decode.
- 1.1 s = first open only: route has a disk cache per file, mtime, size, pps (`app/main.py:1013-1040`).
- N > 3 needs own DSP. Filter bank, 5 min audio, no decode: 3 = 0.36 s, 6 = 0.74 s, 8 = 0.94 s, 12 = 1.54 s.
- Gain shrinks: independent information (participation ratio) 2.3 / 2.8 / 3.2 / 3.4 / 4.1 for 3 / 4 / 6 / 8 / 12 bands. Neighbour correlation 0.35 → 0.57 (6) → 0.65 (12).
- Sane maximum: 6 offered, 8 hard limit.
- `pwv7` safe if N-band output is separate, display-only. Writer untouched.
- **Confidence:** high for coverage; medium for N (10 tracks, statistics, no viewer test)

### 2026-12-26 — 5. OQ3: thresholds
- 3 bands: 200/2000 Hz, fixed. Peak envelope with these edges vs Rekordbox `PWV7`: r = 0.93 / 0.88 / 0.86 (low/mid/high, median of 10 tracks). Route's 250/2500: 0.94 / 0.87 / 0.87. Both follow Rekordbox; one split is enough.
- With `PWV7` as source, 3-band edges cannot be edited (Rekordbox baked them in).
- Defaults proposed: 4 = 120/500/3000; 6 = 60/150/400/1500/6000 (sub, kick, low-mid, mid, presence, air). Check: each of the 6 bands leads in 9-23 % of columns, none dead. Repeat: Finding 9.
- 8 = 60/120/250/500/1500/4000/9000: top three bands lead 6-7 % each. Little to see.
- Editable: only for 4/6 bands, ascending edges, 20 Hz-20 kHz, always "back to preset". Edge change = recompute, about 1-2 s per track, new cache key.
- **Confidence:** medium (own choice, tested on 10 tracks; no perceptual standard checked)

### 2026-12-26 — 6. OQ5: competitors
- rekordbox: BLUE, RGB, 3Band, depending on player model ([FAQ v7](https://rekordbox.com/en/support/faq/v7/#faq-q700013)). 3 bands fixed in the file format ([djl-analysis](https://djl-analysis.deepsymmetry.org/rekordbox-export-analysis/anlz.html)). Its text gives byte order mid/high/low; our measurement gives low/mid/high.
- Mixxx 2.5: Simple, Filtered, HSV, RGB, L/R RGB, Stacked, Textured ([enum](https://raw.githubusercontent.com/mixxxdj/mixxx/2.5/src/waveform/widgets/waveformwidgettype.h)); 3 bands, 600/4000 Hz ([analyzer](https://raw.githubusercontent.com/mixxxdj/mixxx/2.5/src/analyzer/analyzerwaveform.cpp)).
- Traktor Pro: four fixed schemes Ultraviolet, Infrared, X-Ray, Spectrum ([manual, archived 2024](https://web.archive.org/web/20240212135457/https://www.native-instruments.com/ni-tech-manuals/traktor-pro-manual/en/preferences.html)).
- Table stakes = single colour + RGB + 3Band, fixed palettes. None of these sources mentions more than 3 bands or editable edges: extra, not a gap.
- Not checkable: Serato, VirtualDJ (403/404). deadmau5 video `A2lwxhFPPDI`: title/description only, 89 min, transcript came back empty. His look stays unknown.
- **Confidence:** medium

### 2026-12-26 — 7. OQ4: palette model
- Two tables in the frontend, data only: `STYLES` (id, bands allowed, geometry, default palette) and `PALETTES` (id, name, one colour per band, optional mix colours). Setting stores ids, never loose hex values.
- Always a default: unknown id → default of the style. Needed: today `custom` falls into nothing (Finding 1).
- Ship: Blue `#0055E1`→`#F5EBD7`; 3Band `#0055E1/#FFA600/#FFFFFF` + 4 mix colours (`rbxport/waveform.md` §5.1); RGB red/green/blue; one 6-colour ramp only with 6 bands.
- N > 3: one colour per band, no mix colours (2^N-1 = 63 for 6).
- Settings today: `Literal["blue","rgb","3band","custom"]` (`app/main.py:519`), 3 hex fields (`:532-534`). `custom` = keep as "own colours", make it work with the 3 fields. Old values stay valid, no migration.
- **Confidence:** high (code); palette taste = user decision

### 2026-12-26 — 8. Time offset: Rekordbox `PWV7` vs decoded audio
- Method: low band (< 200 Hz) of the decoded file shifted against `PWV7` low, 1.7 ms steps, ±100 ms, best correlation. 24 local tracks, r = 0.84-0.97.
- wav, flac, aiff, m4a (18 tracks): 0-10 ms. Below two `PWV7` columns (6.7 ms each).
- mp3: differs per file, 0 to 52 ms, `PWV7` later. First sample (6): 28-32 ms on 4, 5-8 ms on 2. Review sample (10): 28-32 ms on 8, 2 and 52 ms on one each. Cause: Finding 9.
- Effect: at 100 px/s up to 5 px. In the editor at high zoom the bands would sit beside the beat grid line.
- Rule for the renderer: mp3 offset per file, never one constant.
- Not measured: the browser's own decoder (needs the app).
- **Confidence:** high for the shift in librosa; low for the browser

### 2026-12-26 — 9. Re-measurement in the review (random tracks, first 150 s)
- mp3 offset has a known cause and a helper: `mp3_lead_in_s` (`app/analysis_engine.py:1486`) reads it from the Xing/LAME header: 0 / 25 / 51 ms. 16 mp3 analysed by Rekordbox: 0 ms (7), 22-24 (4), 50-52 (5); helper right within 3 ms on all 16, r >= 0.97. 12 wav/flac/aiff/m4a: 0-4 ms.
- Exception: 5 mp3 with a `C:` path in the ANLZ (July, probably our writer before `1a6fc76`) sit at 0 ms, helper says 23-25.
- Edges vs `PWV7` (10 tracks): 200/2000 = 0.92 / 0.88 / 0.89; with the writer's release factors 0.99 / 0.97 / 0.94.
- 6 bands lead in 12-22 % (scaled by mean) or 9-29 % (by 99th percentile) of columns. Depends on scaling; none dead.
- Filter bank 3 / 6 / 8 / 12 bands: 0.28 / 0.54 / 0.75 / 1.14 s. Same order as Finding 4.
- **Confidence:** high; browser decoder still open

## Mid-Research Checkpoint

2026-12-26: legacy section. The pipeline has no user gate here anymore (`../README.md`, `../_TEMPLATE.md`). Both waves done in one pass.

---

> ⛔ GATE B — user `/gate-pass` (→ `exploring_` wave 2) or `/gate-reject` (→ `exploring_` + feedback).
> ↓ Stage 2 wave 2 — `research-explore` deepens research, runs the research verifier.

## Adversarial Findings

### 2026-12-26
- **Weak assumption:** `PWV7` exists because Rekordbox analysed the track. New downloads have none → route must stay as fallback.
- **Failure mode:** fallback and `PWV7` look different (RMS vs peak, other scaling). Fallback needs the writer's envelope.
- **Failure mode:** mp3 bands sit 0 to 52 ms beside the audio, different per file (Finding 8). Matters in the editor at high zoom, not in Ranking. Browser decoder may differ again.
- **Counter-example:** 6 bands add 40 % information over 3 by statistics; thin layers may still be unreadable. Only a mockup shows that.
- **Weak assumption:** `splitChannels` overlay is read from source, not run. N canvases per tile = more memory than one mixed canvas.
- **Scope risk:** touches files the track-editor PRs change. Start after they land.

## Citation Quality

### 2026-12-26 — PASS
- `file:line`: opened on `main` 5f11c89 and on PR #173 d3bc5be. No missing symbol.
- URLs: fetched 2026-12-26, wording checked. wavesurfer and Mixxx = source at tag/branch; Traktor = archive copy of 2024.
- Not cited because not reachable: Serato, VirtualDJ, mixxx#12326, video content.

## Research Verification

Stage 2 verifier over the whole research body. ≤120 words. PASS → `evaluated_`; gaps → more Findings.

### 2026-12-26 — PASS
- Coverage: OQ1 → Finding 3; OQ2 → 4; OQ3 → 5; OQ4 → 7; OQ5 → 6 (Serato, video open, not blocking).
- Consistency: Finding 1 replaces the old Constraints; 4 and 5 use the same 10 tracks.
- Citations: PASS.
- Adversarial: fallback look and mp3 offset = tests in the plan; readability of 6 bands = mockup before the user decides; order = commit blocker.
- Same agent wrote and verified. No second reader.
- Method: script over all ANLZ files of a library copy (5075 tracks, read only); 10 local tracks (2 each mp3, m4a, flac, wav, aiff) for speed and bands, 24 for the offset; audio only read.

## Options Considered

### Option A — repair only
- Sketch: `custom` uses the 3 colour fields; Ranking + editor read the same setting; 3 slaves stay.
- Pros: fixes the dead setting; smallest change.
- Cons: no new styles, idea not served; 1.1 s wait on first open (later opens: disk cache) and sync loop stay; editor would get 3 slaves too.
- Effort: S
- Risk: low
- Prior-art match: rekordbox colour choice

### Option B — one renderer, 3 bands, styles × palettes
- Sketch:
  - `PWV7` from the ANLZ file, route with the writer's 200/2000 split as fallback, compact bytes.
  - One WaveSurfer instance: `splitChannels` overlay; own canvas only for mixed colours.
  - Styles: single colour, RGB, 3Band overlaid, 3Band stacked, bars. Palette table with defaults. `custom` works.
  - Ranking + track editor; picker in Settings and at the waveform.
- Pros: serves "more display types + fixed palettes"; no decode on first open of analysed tracks; 128 kB instead of 2.6 MB on every open; removes slaves.
- Cons: fallback look and time offset need tests (Adversarial 2026-12-26); waits for the editor PRs.
- Effort: M (3-4 PRs)
- Risk: medium
- Prior-art match: rekordbox 3Band, Mixxx types

### Option C — B plus 4/6 bands and editable edges
- Sketch: separate display-only filter bank + cache; presets 4/6; edge editor with reset.
- Pros: serves the whole idea; no competitor checked has it.
- Cons: readability unproven (Adversarial 2026-12-26); 1-2 s per track and edge change; one more split to maintain.
- Effort: +M on B
- Risk: medium
- Prior-art match: novel

### Option D — own canvas renderer instead of wavesurfer
- Sketch: port the Studio timeline renderer to all views.
- Pros: full control, mixed colours everywhere.
- Cons: rewrites playback, seek, zoom that PR #173 just built; Studio is after 1.0.
- Effort: XL
- Risk: high
- Prior-art match: `useTimelineRender.js`

## Recommendation

**Option B**, Option C later and only if a 6-band mockup convinces the user. Option A's `custom` repair can go first as an own small PR.

Blocks commit: (1) track-editor PRs + full-mode removal on `main`; (2) mp3 offset (Findings 8, 9) checked against the browser decoder; (3) user picks styles from a mockup.

User decides: which styles (proposal: single colour, RGB, 3Band overlaid, stacked, bars); 6 bands yes/no (proposal: mockup first); before or after 1.0 (proposal: after, repair before).

OQ1 → Finding 3, OQ2 → 4, OQ3 → 5, OQ4 → 7, OQ5 → 6; editor impact → 2, 8.

---

> ↓ Stage 3 — `implement/draftplan_`. `research-plan` fills Implementation Plan + Task Queue. Agent B fills Review.

## Implementation Plan

Required from `implement/draftplan_`. Concrete enough that someone else executes without re-deriving.

### Scope
- **In:** …
- **Out:** …

### Step-by-step
1. …

### Files touched
- …

### Testing
- …

### Risks & rollback
- …

## Task Queue

<!--
Small, individually-committable implementation tasks. Written by research-plan (Stage 3),
approved by the user at GATE C. research-implement works ONE task per branch:
routine/<slug>-task-<N>. 1 task = 1 feature = 1 PR. Tick - [x] when the PR is merged.
Keep tasks small — a task too big to review in one PR must be split.
-->

- [ ] <task — small, single-purpose, independently testable>

## Review

Filled at `review_` by `research-plan` Agent B. Unchecked box or rework reason → `rework_`.

- [ ] Plan addresses all goals
- [ ] Plan matches `## Original Idea` — no scope-creep
- [ ] Open questions answered or deferred
- [ ] Task Queue items are small + independently committable
- [ ] Risk mitigations defined
- [ ] Rollback path clear
- [ ] Affected docs identified (`architecture.md`, `FILE_MAP.md`, indexes, `CHANGELOG.md`)

**Rework reasons:**
- …

---

> ⛔ GATE C — user `/gate-pass` (→ `accepted_`) or `/gate-reject` (→ `rework_`).
> ↓ Stage 4 — `inprogress_`. `research-implement` builds each Task Queue item on a `routine/*` branch.

## PR Log

Stage 4. One row per task PR. `research-implement` appends; user notes the merge (GATE D).

| Task | Branch | PR | CI | Review | Merged |
|---|---|---|---|---|---|
| … | `routine/<slug>-task-N` | #… | pass/fail | pass/fail | YYYY-MM-DD |

## Implementation Log

Filled during `inprogress_`. Dated entries. What built / surprised / changed-from-plan.

### YYYY-MM-DD
- …

---

## Decision / Outcome

Required by `archived/*`.

**Result**: implemented | superseded | abandoned
**Why**: …
**Rejected alternatives:**
- …

**Code references**: PR #…, commits …, files …

**Docs updated** (required for `implemented_`):
- [ ] `docs/architecture.md`
- [ ] `docs/FILE_MAP.md`
- [ ] `docs/backend-index.md` (if backend changed)
- [ ] `docs/frontend-index.md` (if frontend changed)
- [ ] `docs/rust-index.md` (if Rust/Tauri changed)
- [ ] `CHANGELOG.md` (if user-visible)

## Links

- Code: <file:line or PR>
- External docs: <url>
- Related research: <slugs>
