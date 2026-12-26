---
slug: toast-notification-ux
title: Toast-Notification UX — Limit, Position & Styling
owner: tb
created: 2026-06-09
last_updated: 2026-12-26
tags: []
related: []
supersedes: []
superseded_by: []
---

# Toast-Notification UX — Limit, Position & Styling

> **Caveman+ style.** Fragments, bullets. Drop articles/filler/hedges. No prose paragraphs.
> Word caps are **soft** — recommendations, not hard blocks. Exceed when topic complexity demands; routines may flag excess length but never truncate facts.
> State = folder + filename prefix (not frontmatter). Lifecycle = audit trail. See `../README.md`.
> Routines advance this doc **autonomously** by state. **One** user gate: `approvalgate_` — read `## Approval Summary` + `## Mockup`, then `/approve` or `/reject`. After approval you test the finished branch locally and merge it yourself.
> Section ownership: each `> ↓ Stage X — <agent>: …` marker names the agent that fills the section. Don't write into a section before its stage.

## Lifecycle

- 2026-06-09 — `research/idea_` — created from template
- 2026-06-09 — `research/drafting_` — promoted; Original Idea user-reviewed, ready for `research-draft` (Scout + Prior-Art + Risk-Surface + Worker → Verifier)
- 2026-10-11 — `research/drafting_` — ported from `origin/claude/intelligent-volhard-08ac03@a74fada` on 2026-10-11 (branch never merged, doc existed only there). Content verbatim; state unchanged — Stage 1 sections still template, no Idea Verification yet.
- 2026-12-26 — `research/exploring_` — Stage 1 filled from a count over 181 frontend files at `origin/main` ccf09a5 (346 toast calls, 324 catch handlers); idea check PASS
- 2026-12-26 — `research/evaluated_` — six findings (store measured in Node, 9 silent user actions, 12 long jobs, sources fetched); Recommendation = Option B, one host on react-hot-toast, no job centre

## Original Idea (verbatim — never edit)

<!--
Written ONCE by the user. 1–3 sentences, raw. NEVER edited after — not by routines, not by the user.
Every verifier (Stage 1 idea-check, Stage 2 research-check, Stage 3 plan-review, Stage 4 doc-sync) checks
its work against this block. It is the anchor against scope-creep and misreading.
-->

Toast-Notifications überarbeiten. Problem: gleicher Button mehrfach geklickt erzeugt unendlich viele gestapelte Meldungen (siehe "Profile saved"-Spam im Screenshot). Gewünscht: (1) Limit auf gleichzeitig sichtbare Meldungen — Stacking begrenzen bzw. identische Meldung dedupen/zusammenfassen statt neu stapeln; (2) Position von oben-mitte nach oben-rechts verschieben; (3) Styling an den Rest der App angleichen — eckiger (weniger rund) und farblich konsistent statt der aktuellen grünen runden Pille.

---

> ↓ Stage 1 — `drafting_`. `research-draft` fills Problem → Research Plan via 4 agents (Scout, Prior-Art, Risk-Surface, Worker). Verifier fills Idea Verification.

## Prior Art

- **Shipped:** design commit `69a80d4` already made the react-hot-toast box square and panel-coloured (`frontend/src/main.jsx:1352-1360`) → part 3 of the idea is half done.
- **Shipped:** `useLibraryNotices` = good pattern: fixed id per notice + long duration (`frontend/src/hooks/useLibraryNotices.js`, `frontend/src/config/constants.js:242`).
- **Shipped:** `ImportProgressBanner` on every screen = seed of a job display (`frontend/src/components/ImportProgressBanner.jsx`).
- **Active research:** [drafting_performance-overhaul](../research/drafting_performance-overhaul.md) — no conflict; toasts must not re-render the lists.
- **Superseded / abandoned:** none found.
- **External precedent:** sonner, Carbon, React Spectrum, NN/G, WCAG 2.2 → see Findings. rekordbox / serato / traktor behaviour: not checked, no source.

## Problem

- Same button N times → N boxes, up to 20 stacked. "Profile saved" still does it (`frontend/src/components/UsbView.jsx:175`).
- Two toast systems, two corners, two looks, different times.
- Errors gone after 3-4 s; no details, no copy.
- Some failures show nothing; some long jobs end without a word.
- Not doing it: user repeats clicks, misses failures, trusts empty lists.

## Goals / Non-goals

**Goals**
- G1 identical message = one box with a counter; hard limit on visible boxes (idea 1)
- G2 one place: top right, below the window buttons (idea 2)
- G3 one look: square, app colours (idea 3)
- G4 one rule set: duration per level, error details, undo, job end
- G5 list of silent failures + jobs without visible end, sorted by harm

**Non-goals**
- OS notifications, sound
- history / inbox of old messages
- track editor + waveform messages (own branches: `feat/track-editor-page`)
- new toast library
- backend error texts themselves

## Constraints

- **Library version:** `react-hot-toast` 2.6.0 stays; limit of 20 is hard-coded in its store and no `<Toaster>` prop reaches it (source read; types `dist/index.d.ts:41` list none).
- **Window buttons:** frameless window, bar `h-10` = 40 px with min / max / close top right (`frontend/src/main.jsx:352`, `:377`) → top-right boxes must start below it.
- **Layers:** confirm dialog `z-[300]` (`frontend/src/components/ConfirmModal.jsx:90`), import banner `z-[80]`, toasts 9999.
- **Call sites:** 346 toast calls in 50 files → rules must work without touching each call.
- **Render cost:** toast state must stay out of `App`; an earlier version re-rendered the whole TrackTable twice per toast (`frontend/src/components/ToastContext.jsx:36-37`).
- **Accessibility:** WCAG 2.2 SC 2.2.1 (time limits) + 4.1.3 (status messages).
- **master.db / ANLZ / USB / locks:** not touched.

## Dependencies

**None — uses existing stack only.** (`react-hot-toast` 2.6.0, `lucide-react`.)

## Open Questions

1. Is the pile-up limited today, and does an important message survive a flood? (measure)
2. Can one rule set reach all 346 calls without editing them?
3. Which durations / stack size do sources and other libraries use?
4. Which failures are silent, and which of them hurt?
5. Which long jobs end invisibly; does that need a job centre?
6. Where does an undo button have a real backend undo behind it?

## Research Plan

- Codebase: AST count over `frontend/src` (toast calls, dialogs, catch handlers, mutations, intervals); read every silent catch around a user action.
- Codebase: read each long job from start to end message, also with the view closed.
- Measurement: react-hot-toast 2.6.0 store in Node: 25 repeats with / without id, sticky error + flood, prototype of the collapse rule.
- Web: WCAG understanding pages, NN/G, Carbon, React Spectrum, sonner source, react-hot-toast docs.

## Idea Verification

### 2026-12-26 — PASS
- Checked by the same worker that wrote the draft, not by a separate agent.
- Idea 1 + 2 open in today's code. Idea 3: main box already square; second host still rounded + green tint (`ToastContext.jsx:49-51`).
- Rule set, silent failures, job end = extension asked for in the 2026-12-26 task, not in the Original Idea → kept as separate, optional tasks.

---

> ↓ Stage 2 — `exploring_` (autonomous; no user gate). On Idea-Verifier PASS, `research-draft` advances `drafting_` → `exploring_` directly. `research-explore` runs parallel tiered agents (codebase + web + synthesis per OQ), an Adversarial agent, a Citation-Quality verifier, and a Research-Verifier — one autonomous pass to `evaluated_`.

## Findings / Investigation

Paths without a folder: `frontend/src/components/`. Code state `origin/main` ccf09a5. Counts from an AST script over 181 non-test `.js/.jsx` files (script not in the repo).

### 2026-12-26 — F1 inventory: messages + dialogs
- **Codebase:** 346 toast calls in 50 files. react-hot-toast: 267 calls / 41 files (error 159, success 79, plain 15, dismiss 8, loading 6). Own `useToast`: 79 / 9 (error 42, success 25, info 8, warning 2, addToast 2). No file uses both.
- Only 20 calls carry an `id`, 17 a duration. 145 are fixed texts. About 44 contain German words (word-list guess, not exact).
- Most calls: PlaylistBrowser 34, UsbView 27, SoundCloudSyncView 24, ArtistHubView 20, FormatConverterView 20.
- Dialogs: 29 `confirmModal` in 19 files, 11 `promptModal` in 9 files. `window.alert / confirm / prompt`: 0 left.
- Two hosts: top-center, 3 s / errors 4 s (`frontend/src/main.jsx:1347-1364`); bottom-right, 3 s for everything incl. errors (`ToastContext.jsx:25`, `:45`). Own host: no limit, no hover pause, no `role`.
- `toast.warning` does not exist in the own system; both callers fall back to info (`FormatConverterView.jsx:108`, `:226`).
- **Synthesis:** two looks, no warning level, almost nothing deduped.
- **Confidence:** high (German share: low)

### 2026-12-26 — F2 pile-up, measured (OQ 1)
react-hot-toast 2.6.0 store driven in Node (no browser):

| Case | Result |
|---|---|
| 25 × same text, no id (today) | 20 boxes |
| 25 × same text, same id | 1 box, timer restarts |
| sticky error, then 20 other messages | error **gone** |
| loading box, then 20 other messages | gone; its later "done" shows as a new box |
| prototype collapse rule, 25 × same text | 1 box, counter 25; sticky error survives |
| collapse + cap 8, 40 different messages | sticky error survives, 8 entries |

- **Codebase:** the "Backend stopped" box is such a sticky error with a button (`frontend/src/hooks/useBackendLifecycle.jsx:75`) → a flood can remove it.
- Extra fields on a toast (`level`, `details`) reach the renderer unchanged (measured).
- **Synthesis:** "endless" = 20 today (own host: really no limit). One host component can fix all calls at once.
- **Confidence:** high for the store; look in the window untested

### 2026-12-26 — F3 what others do (OQ 3)
- **Web:** react-hot-toast docs: defaults success 2 s, error 4 s, loading endless; duplicates → fixed id. <https://react-hot-toast.com/docs/toast>
- sonner: 3 visible, 4 s. `VISIBLE_TOASTS_AMOUNT`, `TOAST_LIFETIME` in <https://github.com/emilkowalski/sonner/blob/main/src/index.tsx>
- React Spectrum S2: minimum 5 s; with a button no auto-close; timer pauses on hover / focus. `packages/dev/s2-docs/pages/s2/Toast.mdx` in <https://github.com/adobe/react-spectrum>
- Carbon: stays by default, may close after 5 s; content must be reachable elsewhere. <https://carbondesignsystem.com/components/notification/usage/>
- NN/G: toast fits passive news, "a bad way to implement an error message". <https://www.nngroup.com/articles/indicators-validations-notifications/>
- Material: snackbar may carry undo or retry. <https://github.com/material-components/material-components-android/blob/master/docs/components/Snackbar.md>
- WCAG 2.2.1: reader can switch off / adjust / extend a time limit; 4.1.3: status needs a role. <https://www.w3.org/WAI/WCAG22/Understanding/timing-adjustable.html>, <https://www.w3.org/WAI/WCAG22/Understanding/status-messages.html>
- **Synthesis:** 3 visible, ≥ 5 s for anything that matters, box with a button stays.
- **Confidence:** high (pages fetched 2026-12-26)

### 2026-12-26 — F4 silent failures (OQ 4)
324 catch handlers: toast 139, console only 77, text in the view 42, other call 21, empty 18, rethrow 15, fallback value 9, other 3.

**A — user clicked, nothing happens (code read, 9 places):**

| Place | What the user sees |
|---|---|
| `frontend/src/main.jsx:865` switch to XML mode | click does nothing |
| `frontend/src/main.jsx:851` choose library mode | loading screen closes, no reason |
| `frontend/src/main.jsx:1000` unload library (after a confirm) | nothing |
| `UsbView.jsx:105` search for USB devices | looks like "no stick" |
| `XmlCleanView.jsx:393` cancel job | nothing |
| `ImportView.jsx:333` read a dropped folder | falls back to loose files |
| `editor/useEditorRegions.js:238` save beat grid | neither success nor failure shown |
| `WaveformEditor.jsx:181` mode switch | nothing |
| `frontend/src/main.jsx:1335` any uncaught error | console only |

The two editor rows: listed only, other branches own them.

**B — list fails to load, looks like an empty list.** Read: `LibraryView.jsx:13`; `PlaylistBrowser.jsx:284`, `:292`, `:314`; `UsbView.jsx:77`, `:87`, `:116`; `settings/SettingsUsb.jsx:42`; `settings/SettingsLibrary.jsx:28`, `:41`; `ToolsView.jsx:59`; `SoundCloudSyncView.jsx:361`; `MetadataFixerReport.jsx:280`; `FormatConverterView.jsx:189`, `:210`; `RankingView.jsx:220`, `:238`, `:255`. From the count only, not read: `RankingView.jsx:287`, `:425`; `format-swap/ScopeBucketPicker.jsx` (5); `settings/SettingsExport.jsx:39`; `settings/SettingsAudio.jsx:20`; `editor/EditorBrowser.jsx:22`; `QualityAuditView.jsx:197`; `WaveformEditor.jsx:167`, `:229`.

**C — rightly silent:** theme / localStorage, pointer capture, blob clean-up, window buttons, heartbeat, waveform fallbacks.

- **Confidence:** high for A, medium for B; read, not provoked in the running app

### 2026-12-26 — F5 long jobs (OQ 5)
Views outside `KEEP_ALIVE_VIEWS` (`frontend/src/main.jsx:256`) unmount on leaving; their pollers and end messages stop too.

| Job | While running | End, view closed |
|---|---|---|
| Import, SoundCloud download | banner on every screen | banner just vanishes, also with failures (`ImportProgressBanner.jsx:66-69`) |
| Format converter / copies | view only | **no message** (`FormatConverterView.jsx:205-235`) |
| Phrase batch | view only | **no message**, not picked up again (`usePhraseBatch.js:64`, `:116`) |
| Duplicate scan | view; picked up again on return (`DuplicateView.jsx:790`) | no message until return |
| Quality scan | view | no end message even in the view (`QualityAuditView.jsx:209`) |
| Metadata fixer | view | **no message** (`frontend/src/api/metadataFixer.js:63`) |
| Artist merge / missing tracks | view (kept alive) | message comes; lost only if its component is closed, not checked (`artistHub/artistHubApi.js:120`, `artistHub/artistCatalogueApi.js:139`) |
| XML cleaner | view | **no message** (`XmlCleanView.jsx:288`) |
| USB sync | bar stays at "Preparing…", one long request (`UsbView.jsx:213-224`) | toast comes |
| USB sync all | same, but default 10 s limit (`UsbView.jsx:247`, `frontend/src/api/api.js:30`) | "Sync all failed" after 10 s although the backend goes on |
| Label playlists | start toast 3 s, then nothing until the end (`PlaylistBrowser.jsx:348`) | toast comes; the registry notes 33-40 s |
| Full track analysis | loading box → done / failed (`TrackTable.jsx:844-862`) | toast comes — the good pattern |

- **Synthesis:** job state lives in views. Missing = one end message, not a big centre.
- **Confidence:** high from code, not run

### 2026-12-26 — F6 undo (OQ 6)
- **Codebase:** five backend undo routes: `app/main.py:1618` metadata fixer, `:1982` artist merge, `:2763` artist links, `:4568` format swap, `:9154` duplicate merge.
- None for delete track / playlist, rename files, batch comment → confirm dialog stays the guard.
- **Synthesis:** undo button only on those five.
- **Confidence:** high that the routes exist; no other undo searched outside `app/`

## Adversarial Findings

### 2026-12-26
- **Weak assumption:** same text = same event. Three deletes with one text → "× 3". Acceptable: count stays visible.
- **Weak assumption:** texts with a name or number differ → not merged; the visible limit catches those.
- **Failure mode:** top right covers buttons in view headers for some seconds. Mitigation: narrow box, close X, click-through gaps.
- **Failure mode:** errors stay longer → screen fills. Mitigation: 3 visible + "N more".
- **Failure mode:** group B as toasts = error flood when the backend is down. → inline "could not load — retry", no toast.
- **Failure mode:** a toast for every uncaught error may be noise; frequency unknown → log first, not in the plan.
- **Counter-example:** NN/G against errors in toasts → form errors belong at the field; not changed here.

## Citation Quality

### 2026-12-26 — PASS
- Self-check, no separate agent. Every `file:line` in Findings resolved by script against ccf09a5; group A, the jobs table and the undo routes read in code.
- Group B "from the count only" marked as not read.
- URLs fetched 2026-12-26, quoted passages found in the page or source. m3.material.io not read; the Android component doc used instead.

---

> ↓ Stage 2 phase 2 (autonomous; no user gate) — `research-explore` deepens findings, runs Adversarial + Citation verifiers, then the Research-Verifier gates the whole body before Options-Synthesis advances the doc to `evaluated_`.

## Research Verification

### 2026-12-26 — PASS
- Coverage: OQ 1 F2, OQ 2 F2, OQ 3 F3, OQ 4 F4, OQ 5 F5, OQ 6 F6.
- Consistency: "endless stacking" = 20 in one host, unlimited in the other.
- Adversarial: each point has a rule in the plan or is left out on purpose.
- Limits: nothing provoked in the running app; self-verified.

## Options Considered

### Option A — only settings + ids
- Sketch: `position="top-right"`, offset, an `id` at the ~10 worst calls; own host stays.
- Pros: a few lines.
- Cons: two systems stay; new calls pile up again; no limit; sticky errors still pushed out.
- Effort: S
- Risk: low
- Prior-art match: react-hot-toast docs (fixed id)

### Option B — one own host on top of react-hot-toast
- Sketch: `ToastHost` replaces `<Toaster>`; pure rules file (merge, cap, visible 3, times per level); `useToast` forwards to it; own host deleted.
- Pros: all 346 calls covered without edits; no new dependency; rules testable in Node; warning level + details possible.
- Cons: own render code (~150 lines, estimate).
- Effort: S for the host, M with all follow-ups
- Risk: low
- Prior-art match: novel here; collapse + cap measured (F2)

### Option C — switch to sonner
- Sketch: new library, 41 import lines + own system changed.
- Pros: stack of 3 built in.
- Cons: new dependency + audit; merging equal texts not checked there; no gain over B seen.
- Effort: M
- Risk: medium
- Prior-art match: external

### Option D — B plus a full job centre
- Sketch: new panel with all jobs, history, backend job list.
- Pros: everything in one place.
- Cons: at least 8 job sources with own formats, no common backend list; large for a missing end message.
- Effort: L
- Risk: medium
- Prior-art match: `ImportProgressBanner`

## Recommendation

- **Option B**, in small steps; step 1 alone solves the Original Idea.
- Job centre: **no**. Instead the existing import banner learns to say how a job ended, and jobs report to it (task 4).
- Undo: only on the five actions with a backend undo.
- Group B: inline retry line, not toasts.
- Nothing blocks step 1. `UsbView.jsx` is changed by `origin/fix/usb-stick-identity`, `ImportProgressBanner.jsx` by `origin/fix/sc-playlist-download-queue`, `main.jsx` by PR 173 + 174 → tasks 2-4 after those merges.
- USB sync all / 10 s: belongs to the USB branches; reported, not planned here.

---

> ↓ Stage 3 — `implement/draftplan_`. `research-plan` fills Implementation Plan + Task Queue via 5 agents (Planner, Threat-Modeller, Migration, Perf-Budget, Test-Plan). Reviewer fills Review. On Review PASS, the Mockup+Summary-Agent fills `## Approval Summary` + `## Mockup`, then advances to `approvalgate_`.

## Implementation Plan

Stage 3 Planner-Agent. Concrete enough that someone else executes without re-deriving.

### Scope
- **In:** …
- **Out:** …

### Step-by-step
1. …

### Files touched
Path + role (read / edit / new):
- `<path>` — <role> — <why>

### Testing
High-level (see `## Test Plan` for concrete pytest/cargo cases):
- …

### Risks & rollback
- …

## Threat Model

Stage 3 Threat-Modeller-Agent. Required when feature touches: auth, `require_session`, filesystem (paths in / out), `master.db` writes, network, secrets, user-supplied paths. Otherwise: **"N/A — no security surface."**

### Assets
- … (data, secrets, attacker goal)

### Trust boundaries
- … (which layer trusts which input)

### Threats (STRIDE-light)
| ID | Threat | Mitigation in plan | Test covers |
|---|---|---|---|
| T1 | … | step N / file X | test_… |

### Residual risk
- ≤60 words — what cannot be eliminated, why acceptable.

## Migration Path

Stage 3 Migration-Path-Agent. Required when feature changes: DB schema, file layout, settings/config shape, IPC contract, on-disk caches, USB export bytes. Otherwise: **"N/A — no migration."**

### Before → After
- Data shape today: …
- Data shape after: …
- Existing-data handling: in-place migrate / lazy on read / one-shot backfill

### Backfill / forward-compat
- Migration script: `<file>` (or "no script — schema-additive")
- Old client reads new data: yes/no — how degraded
- Rollback: restore via `<backup>` / re-run reverse migration `<file>`

### User-visible behavior during migration
- … (downtime, progress UI, can app start before complete?)

## Performance Budget

Stage 3 Perf-Budget-Agent. Numbers, not "fast". If feature has no perceptible runtime cost: **"N/A — analysis-only / one-shot."**

| Path | Budget | Measured today | Source |
|---|---|---|---|
| <e.g. POST /api/duplicates/scan> | p95 ≤ 800ms / 50MB peak | … | `tests/perf/…` or "untested" |

### Worst-case scenario
- Input shape: <e.g. 50k tracks, 200 dupes>
- Expected impact: …
- Mitigation if exceeded: …

## API / UX Surface

Stage 3 Planner-Agent. What is added / changed at every layer the user / frontend touches.

### Backend (FastAPI)
- New routes: `<METHOD> <path>` — auth: `require_session`? rate-limited? lock?
- Changed routes: `<METHOD> <path>` — what changed in request/response shape

### Frontend (React)
- New components / hooks / IPC calls (axios + invoke):
- Changed components: …

### Tauri (Rust commands)
- New `#[tauri::command]`s: …
- Changed signatures: …

### CLI / sidecar logs
- New stdout markers (e.g. `LMS_TOKEN=`-style): …

## Telemetry

Stage 3 Planner-Agent. How we know it works after ship. ≤80 words. Otherwise: **"N/A — no runtime behavior to observe."**

- Log markers (`logger.info("op=… …")`): …
- Counters / timing: …
- Health-endpoint surface: …
- User-visible status (toast, statusline, dashboard tile): …

## Test Plan

Stage 3 Test-Plan-Agent. Concrete test cases, one row per. Must cover Threat Model + Migration + Perf budgets.

| ID | Layer | Test file | Case | Covers (Threat / OQ / Step) |
|---|---|---|---|---|
| T1 | py | `tests/test_<area>.py::test_<case>` | … | Threat T1 |
| T2 | rust | `src-tauri/src/audio/.../tests` | … | Step 3 |
| T3 | js | `frontend/src/**/*.test.js` | … | OQ 2 |
| T4 | integration | `tests/test_<integration>.py` | end-to-end happy path | full flow |
| T5 | perf | `tests/perf/<file>.py` (new) | p95 budget vs target | Perf table row N |

## Task Queue

<!--
Small, individually-committable implementation tasks. Written by research-plan (Stage 3),
approved by the user at the Approval Gate. research-implement works ONE task per branch:
routine/<slug>-task-<N>. 1 task = 1 feature = 1 PR. Tick - [x] when the PR is merged.
Keep tasks small — a task too big to review in one PR must be split.
Each task should map back to a Step in ## Implementation Plan and have ≥1 row in ## Test Plan.
-->

- [ ] <task — small, single-purpose, independently testable> — covers Step N, tests T<m>, T<n>

## Review

Stage 3 Reviewer-Agent (`review_`). Unchecked box or rework reason → `rework_`.

- [ ] Plan addresses all goals
- [ ] Plan matches `## Original Idea` — no scope-creep
- [ ] Open questions answered or deferred
- [ ] Prior Art referenced — no duplicated past work
- [ ] Threat Model present + each threat has a test (or N/A justified)
- [ ] Migration Path present + rollback documented (or N/A justified)
- [ ] Performance Budget set + worst-case scenario documented (or N/A justified)
- [ ] API / UX Surface enumerated for every layer touched
- [ ] Telemetry defined for shipped behavior (or N/A justified)
- [ ] Test Plan covers every Threat + every Step + every Perf row
- [ ] Task Queue items are small + independently committable + reference Steps + Tests
- [ ] Dependencies audited — new libs have Schicht-A entries
- [ ] Risk mitigations defined
- [ ] Rollback path clear
- [ ] Affected docs identified (`architecture.md`, `FILE_MAP.md`, indexes, `CHANGELOG.md`)

**Rework reasons:**
- …

## Approval Summary

Stage 3 Mockup+Summary-Agent (after Plan-Reviewer PASS). **Plain user-facing English — NOT Caveman.** This block is what the user reads to decide yes/no. ≤200 words. No `file:line` jargon — describe effects, not internals.

- **What it does:** 1–2 sentences, plain language. What the feature gives the user.
- **What you'll notice:** bullet list of user-visible effects (new button, faster scan, new export option, …).
- **Scope:** N files touched · N tasks · effort S/M/L · risk low/med/high.
- **Rollback:** one line — how it's undone if you dislike it after merge.
- **Mockup:** see `## Mockup` below.

## Mockup

Stage 3 Mockup+Summary-Agent. Adaptive to feature type — decide from `## API / UX Surface`:

- **UI feature** (has frontend components): write a self-contained static wireframe to `docs/research/mockups/<slug>.html` (inline CSS, no build step, no external assets — open in a browser locally). Fill the **UI** block below. Leave the **Backend** block empty/removed.
- **Backend / DSP / USB / DB feature** (no visible UI): fill the **Backend** block with a concrete example — sample API request/response, CLI/log output, or before→after data (metadata tags, USB tree, DB rows). Show the shape the user will actually see. Leave the **UI** block empty/removed.

### UI — mockup file
- `docs/research/mockups/<slug>.html` — <one-line layout + key-interaction description>

### Backend — concrete example
```text
<sample response / CLI output / before→after — the user-visible shape>
```

---

> ⛔ APPROVAL GATE — user `/approve` (→ `accepted_`) or `/reject "<reason>"` (→ `rework_`). The single sign-off: read `## Approval Summary` + `## Mockup`. After approval, nothing is re-researched.
> ↓ Stage 4 — `inprogress_`. `research-implement` builds each Task Queue item via 5 agents (Approach-Probe, Code, Standard-Review, Security-Review, Test-Coverage-Review, Doc-Sync) on a `routine/*` branch. You test + merge the branch yourself.

## PR Log

Stage 4. One row per task PR. `research-implement` appends; user notes merge after local testing.

| Task | Branch | PR | CI | Std Rev | Sec Rev | Test Cov | Doc Sync | Merged |
|---|---|---|---|---|---|---|---|---|
| … | `routine/<slug>-task-N` | #… | pass/fail | pass/fail | pass/fail | pass/fail | pass/fail | YYYY-MM-DD |

## Implementation Log

Stage 4 Code-Agent + Approach-Probe. Dated entries. What built / surprised / changed-from-plan.

### YYYY-MM-DD — Approach Probe (task N)
- Sketches considered: A (…), B (…), C (…)
- Selected: <letter> — why
- Rejected: … — why

### YYYY-MM-DD — Implementation
- Built: …
- Surprised: …
- Deviation from plan: …

---

## Decision / Outcome

Required by `archived/*`. Stage 4 Doc-Sync-Agent populates the checklist; user signs off after testing the branch locally + merging.

**Result**: implemented | superseded | abandoned
**Why**: …
**Rejected alternatives:**
- …

**Code references**: PR #…, commits …, files …

**Performance achieved** (vs `## Performance Budget`):
- <path> — measured p95 / peak — pass/fail

**Telemetry confirmed live**:
- <marker> visible in <logs / dashboard / health endpoint>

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
- Supersedes: <slug or none>
- Superseded by: <slug or none>
