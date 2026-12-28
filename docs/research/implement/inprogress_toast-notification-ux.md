---
slug: toast-notification-ux
title: Toast-Notification UX — Limit, Position & Styling
owner: tb
created: 2026-06-09
last_updated: 2026-12-28
tags: [frontend, ux, notifications]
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
- 2026-12-26 — `research/evaluated_` — six findings (store measured in Node, 11 silent user actions, 12 long jobs, sources fetched); Recommendation = Option B, one host on react-hot-toast, no job centre
- 2026-12-26 — `implement/draftplan_` — plan written: rule set, 8 steps, 6 tasks; task 1 alone covers the Original Idea
- 2026-12-26 — `implement/review_` — self-review PASS (no separate reviewer agent)
- 2026-12-26 — `implement/approvalgate_` — Approval Summary + mockup ready; five decisions for the user
- 2026-12-26 — `implement/approvalgate_` — corrected after the review of PR #187: requests without any catch searched too (+2 silent clicks), pinned boxes defined and measured with 40 errors + same-tick bursts, artist links off the undo list; state unchanged
- 2026-12-28 — `implement/accepted_` — approved by the user (button in chat): all six tasks, one after the other, with the recommended answers
- 2026-12-28 — `implement/inprogress_` — build started, Task 1 on `feat/toast-host`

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
| collapse + cap 8, 40 different **non-error** messages, one by one | sticky error survives, 8 entries |

Second run, with a host: react-hot-toast 2.6.0 + React 18.3.1 concurrent root in Node, `useToaster()` + cap 8 in an effect, sticky box (`duration: Infinity`) first, then 40 different messages:

| 40 messages | first rule ("oldest error without button goes") | rule below (pinned + re-add) |
|---|---|---|
| errors, one by one | sticky **gone** | kept |
| errors with details, one by one | **gone** | kept |
| success, one by one | kept | kept |
| errors / errors with details / success, all in one tick | **gone** | kept |

- Always 8 entries afterwards; up to 20 inside the tick. One tick = store cuts at 20 before the host effect runs → no cap in the host can help, only a re-add.
- A loading box survives one by one, not a one-tick burst.
- Two limits left with the new rule: sticky box created in the same tick as the burst → gone (host never saw it); sticky box dismissed in the same tick as the burst → comes back once.

- **Codebase:** the "Backend stopped" box is such a sticky error with a button (`frontend/src/hooks/useBackendLifecycle.jsx:75`) → a flood can remove it. Its button sits inside a JSX message function → a host cannot see it; `duration: Infinity` it can see.
- Calls with `duration: Infinity` today: three, all meant to stay: that box, `frontend/src/api/api.js:110` (bootstrap failed), `:396` (session expired). No call uses `toast.remove`; all close with `toast.dismiss`.
- Extra fields on a toast (`level`, `details`) reach the renderer unchanged (measured).
- **Synthesis:** "endless" = 20 today (own host: really no limit). One host component can fix all calls at once.
- **Confidence:** high for the store and the cap rule; look in the window untested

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

Handlers alone miss requests with **no** catch → second AST pass: `.then` chains without catch (15) and `await` outside a try (167; dialogs left out, the rest judged by name, unclear ones read with their caller). Two real ones, both frequent clicks: the last two rows of A. The other chains: API wrappers, clean-up, or a catch inside.

**A — user clicked, failure is not shown (code read, 11 places):**

| Place | What the user sees |
|---|---|
| `frontend/src/main.jsx:865` switch to XML mode | click does nothing |
| `frontend/src/main.jsx:851` choose library mode | loading screen closes, no reason |
| `frontend/src/main.jsx:1000` unload library (after a confirm) | nothing |
| `UsbView.jsx:105` search for USB devices | looks like "no stick" |
| `XmlCleanView.jsx:393` cancel job | nothing |
| `ImportView.jsx:333` read a dropped folder | falls back to loose files |
| `editor/useEditorRegions.js:238` save beat grid | neither success nor failure shown |
| `WaveformEditor.jsx:181` mode switch | mode changes, but is not saved and nothing says so |
| `frontend/src/main.jsx:1335` any uncaught error | console only |
| `PlaylistBrowser.jsx:337` open a playlist | no catch, `setLoading(false)` only on success → "Loading tracks..." stays until another load ends |
| `MetadataView.jsx:77` click a label / album | no catch → tracks of the previous item stay under the new name |

The two editor rows: listed only, other branches own them. The last two rows are lists → retry line (task 3), not a toast; the uncaught-error row does not cover them (out of scope).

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
| Duplicate scan | view; picked up again on return (`DuplicateView.jsx:790`) | no message, also not on return (results are shown) |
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
- **Codebase:** four backend routes undo one action: `app/main.py:1618` metadata fixer, `:1982` artist merge, `:4568` format swap, `:9154` duplicate merge.
- Not one of them: `:2763` artist links restore brings back **every** link hidden for the artist, not the last one → no undo button (a single-link restore = new backend route, out of scope).
- None for delete track / playlist, rename files, batch comment → confirm dialog stays the guard.
- **Synthesis:** undo button only on those four.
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
- Undo: only on the four actions with a backend undo.
- Group B: inline retry line, not toasts.
- Nothing blocks step 1. `UsbView.jsx` is changed by `origin/fix/usb-stick-identity`, `ImportProgressBanner.jsx` by `origin/fix/sc-playlist-download-queue`, `main.jsx` by PR 173 + 174 → tasks 2-4 after those merges.
- USB sync all / 10 s: belongs to the USB branches; reported, not planned here.

---

> ↓ Stage 3 — `implement/draftplan_`. `research-plan` fills Implementation Plan + Task Queue via 5 agents (Planner, Threat-Modeller, Migration, Perf-Budget, Test-Plan). Reviewer fills Review. On Review PASS, the Mockup+Summary-Agent fills `## Approval Summary` + `## Mockup`, then advances to `approvalgate_`.

## Implementation Plan

### Scope
- **In:** one host + rule set (task 1); error details + the silent user actions (2); retry line for lists (3); job end in the import banner (4); undo buttons (5); one language (6).
- **Out:** track editor + waveform files, USB sync all 10 s limit, new backend routes, message history, uncaught-error toast.

### Rule set
| Level | Colour | Stays | Use |
|---|---|---|---|
| success | `--ok` | 3 s | done, nothing to do |
| info | `--info` | 5 s | something started / nothing to do |
| warning | `--amber` | 8 s | done with exceptions |
| error, plain | `--bad` | 8 s | user can fix it now |
| error with details or button | `--bad` | until closed | server / file error, retry, restart |
| loading | spinner | until resolved, same id | work ≤ 1 min; longer → banner |

- Explicit `duration` at a call wins.
- Position: top right, 48 px from the top (40 px bar + 8), 12 px from the right; newest on top; width 360 px.
- Equal = same level + same plain text, still visible → one box, "× N", time restarts. Boxes with own `id` keep today's update behaviour, never merged.
- Visible 3; open errors + loading first; rest behind "N more" (click = show all).
- **Pinned** = the call itself sets `duration: Infinity` and is not a loading box. The host reads that field; no change at the three calls (F2). Never pushed out, closed only by X or `toast.dismiss`.
- "Until closed" for errors with details or button comes from the host's own timer, not from `duration: Infinity` → such a box is not pinned (else 40 of them block the cap).
- Store cap 8, over it goes, oldest first: success / info / warning → plain error → error with details or button. Never pinned, never loading. With 8 more important boxes open, a new message can itself be the one to go.
- Burst above 20 in one tick: the store cuts before the host runs. Host remembers pinned boxes; one that is missing without a dismiss is added again (same id, same content). Loading boxes are not re-added (a finished one would spin forever); their "done" then shows as a new box.
- Hover or keyboard focus pauses the time. Every box has a close X.
- Undo only with a real backend undo; then 10 s.
- Role: `status`; errors `alert`.

### Step-by-step
1. `toastRules.js`: pure `collapse`, `isPinned`, `capStore`, `lostPinned`, `splitVisible`, `durationFor` + node tests.
2. `ToastHost.jsx` on `useToaster()`; replaces `<Toaster>` in `main.jsx`; times + limits in `constants.js`.
3. `ToastContext.jsx`: keep `useToast()` + `addToast(message, type, duration)`; forward to react-hot-toast; add `warning`; drop own host + state.
4. `notifyError(title, err)`: short line + fold-out (time, method + path without query, status, detail) + copy. Use it in `main.jsx` (3 places), `UsbView`, `XmlCleanView`, `ImportView`.
5. `LoadFailed.jsx`: inline "Could not load … [Retry]"; into the group B views + the two list clicks of group A. `PlaylistBrowser.jsx:337`: also `setLoading(false)` on failure; `MetadataView.jsx:77`: also clear the old tracks.
6. `jobEnd.js` + `ImportProgressBanner`: running line as today, then end line "12 imported, 2 failed" until closed. Pollers of format converter, phrase batch, duplicate scan, quality scan, metadata fixer, XML cleaner move above the views.
7. Undo button for the four routes of F6.
8. Texts in the chosen language.

### Files touched
- `frontend/src/utils/toastRules.js` + `toastRules.test.js` — new — rules
- `frontend/src/components/ToastHost.jsx` — new — display
- `frontend/src/components/ToastContext.jsx` — edit — forward
- `frontend/src/main.jsx` — edit — host swap (task 1), 3 catches (task 2)
- `frontend/src/config/constants.js` — edit — times, limits
- `frontend/src/utils/notifyError.js` + test — new — task 2
- `frontend/src/components/UsbView.jsx`, `XmlCleanView.jsx`, `ImportView.jsx` — edit — task 2
- `frontend/src/components/LoadFailed.jsx` — new — task 3, plus ~15 views incl. `PlaylistBrowser.jsx`, `MetadataView.jsx` (some rows of group B still to be read)
- `frontend/src/utils/jobEnd.js` + test — new; `ImportProgressBanner.jsx` + six views / hooks — edit — task 4

### Testing
- Rules in `node:test`; look, hover, keyboard, window buttons on the PC.

### Risks & rollback
- Hidden view-header button for some seconds → PC check in Library, USB, SoundCloud; 360 px, X.
- `main.jsx` also changed by PR 173 / 174 → smallest edit, merge main first.
- Rollback: revert the task's PR; no data, no settings changed.

## Threat Model

Small surface: error details show server answers.

### Assets
- session token, SoundCloud token

### Trust boundaries
- backend / remote error text → screen + clipboard

### Threats (STRIDE-light)
| ID | Threat | Mitigation in plan | Test covers |
|---|---|---|---|
| T1 | token in details or clipboard (axios error carries headers) | step 4: fixed list of fields, never `config` / `headers`; path without query | T6 |
| T2 | HTML in an error text | React text nodes only | T6 |

### Residual risk
- Backend detail may contain a local file path; own PC, wanted for diagnosis.

## Migration Path

**N/A — no migration.** No settings, no stored data. `useToast()` and `toast.*` calls stay valid.

## Performance Budget

| Path | Budget | Measured today | Source |
|---|---|---|---|
| Re-render of `App` / track list per toast | 0 | not measured; `useToast` value is memoised (`ToastContext.jsx:35-41`) | T8 |
| Store entries | ≤ 8 after the host ran (≤ 20 inside one tick) | 20 (hot), no limit (own) | F2 |

### Worst-case scenario
- Input: backend down, 40 different errors in a burst.
- Impact: 3 boxes + "N more"; the "Backend stopped" box stays (measured one by one and in one tick, F2).
- Mitigation if exceeded: group B never uses toasts.

## API / UX Surface

### Backend (FastAPI)
- none

### Frontend (React)
- New: `ToastHost`, `toastRules`, `notifyError`, `LoadFailed`, `jobEnd`.
- Changed: `ToastContext` (+ `warning`), `ImportProgressBanner` (end line), views of tasks 2-5.
- Call options new: `level`, `details`, `action`.

### Tauri (Rust commands)
- none

### CLI / sidecar logs
- none

## Telemetry

- Existing console / log lines at each catch stay.
- `notifyError` logs once per shown error (title + status).
- No counters sent anywhere.

## Test Plan

| ID | Layer | Test file | Case | Covers (Threat / OQ / Step) |
|---|---|---|---|---|
| T1 | js | `frontend/src/utils/toastRules.test.js` | 25 equal texts → 1 entry, count 25; other level or own id not merged | Step 1, OQ 1 |
| T2 | js | same | 40 different texts, once success, once plain errors, once errors with details → 8 entries, pinned + loading kept. Through a mounted host: the same 40 in one tick → 8 entries, pinned box back; dismissed pinned box stays away when no burst runs | Step 1, Perf 2 |
| T3 | js | same | 3 visible, errors first, "N more" = rest | Step 1 |
| T4 | js | same | time per level; explicit duration wins; button → no end | Step 1 |
| T5 | js | `frontend/src/components/toastContext.test.js` | `addToast(text, type, ms)` forwards level + time; `warning` exists | Step 3 |
| T6 | js | `frontend/src/utils/notifyError.test.js` | details without headers, token, query; HTML stays text | Step 4, T1, T2 |
| T7 | js | `frontend/src/utils/jobEnd.test.js` | running → done / partly failed / failed / lost job | Step 6 |
| T8 | PC | manual | "Profile saved" × 25; window buttons free; hover + Tab pause; no list re-render (React profiler) | Step 2, Perf 1 |
| T9 | PC | manual | six silent actions with stopped backend show an error; lists show retry, also after opening a playlist (no endless spinner) and a label (no old tracks) | Step 4, 5 |
| T10 | PC | manual | start converter, leave the view → end line appears; undo works on a library copy; no mixed language | Step 6, 7, 8 |

## Task Queue

- [x] Task 1 (first step): one toast host with merge, limit, times, top right; `useToast` forwards — covers Step 1, 2, 3, tests T1, T2, T3, T4, T5; T8 partly: window buttons + profiler open
- [x] Task 2: error details + the six silent user actions outside the editor — covers Step 4, tests T6, T9
- [ ] Task 3: "Could not load — Retry" in lists, incl. open playlist + click label / album (no catch today) — covers Step 5, tests T9
- [ ] Task 4: job end in the import banner (split per job source if the PR grows) — covers Step 6, tests T7, T10
- [ ] Task 5: undo button on the four undoable actions — covers Step 7, tests T10
- [ ] Task 6: one language for all messages — covers Step 8, tests T10

## Review

Self-review 2026-12-26 by the worker that wrote the plan; no separate reviewer agent ran.

- [x] Plan addresses all goals
- [x] Plan matches `## Original Idea` — tasks 2-6 go beyond it (asked for in the task of 2026-12-26), each can be dropped alone
- [x] Open questions answered or deferred
- [x] Prior Art referenced — no duplicated past work
- [x] Threat Model present + each threat has a test (or N/A justified)
- [x] Migration Path present + rollback documented (or N/A justified)
- [x] Performance Budget set + worst-case scenario documented (or N/A justified)
- [x] API / UX Surface enumerated for every layer touched
- [x] Telemetry defined for shipped behavior (or N/A justified)
- [x] Test Plan covers every Threat + every Step + every Perf row
- [x] Task Queue items are small + independently committable + reference Steps + Tests (task 4 = largest, split allowed)
- [x] Dependencies audited — no new libs
- [x] Risk mitigations defined
- [x] Rollback path clear
- [x] Affected docs identified: `docs/features/shell.toml`, maps, `changelog.d/`

**Rework reasons:**
- none

## Approval Summary

- **What it does:** all short messages come from one place with one look and fixed rules. Clicking "Save" 25 times gives one box with "× 25" instead of 20 boxes.
- **What you'll notice:**
  - Messages sit top right under the window buttons, square, at most three at once.
  - Errors stay longer; serious ones stay until you close them and can show and copy details.
  - Later steps: failed clicks no longer stay silent, a list that failed to load says so, long jobs tell you how they ended even if you left the page, undo where the app can really undo.
- **Your decisions (recommendation):**
  1. Corner: top right (yes) or bottom right.
  2. Errors: 8 seconds, serious ones until closed (yes).
  3. Separate job centre: no, extend the import bar.
  4. Language: English everywhere (yes) or German.
  5. How far: task 1 only, or all six (all, one by one).
- **Decided by the user on 2026-12-28:** top right; errors 8 seconds, serious ones until closed; no separate job centre; English everywhere; all six tasks, one by one.
- **What can go wrong:** a box can cover a button at the top right for some seconds.
- **Scope:** first step about 6 files, small, low risk. All six tasks: about 30 files, medium.
- **Rollback:** each step is undone on its own; no data is changed.
- **Mockup:** see `## Mockup` below.

## Mockup

### UI — mockup file
- [`docs/research/mockups/toast-notification-ux.html`](../mockups/toast-notification-ux.html) — today vs new, the five levels, stack of three with "N more", error with fold-out details, list that failed to load, import bar with end line; a small try-out area (click = message, corner top / bottom right). Texts in English. Not opened in a browser by the author.

---

> ⛔ APPROVAL GATE — user `/approve` (→ `accepted_`) or `/reject "<reason>"` (→ `rework_`). The single sign-off: read `## Approval Summary` + `## Mockup`. After approval, nothing is re-researched.
> ↓ Stage 4 — `inprogress_`. `research-implement` builds each Task Queue item via 5 agents (Approach-Probe, Code, Standard-Review, Security-Review, Test-Coverage-Review, Doc-Sync) on a `routine/*` branch. You test + merge the branch yourself.

## PR Log

Stage 4. One row per task PR. `research-implement` appends; user notes merge after local testing.

| Task | Branch | PR | CI | Std Rev | Sec Rev | Test Cov | Doc Sync | Merged |
|---|---|---|---|---|---|---|---|---|
| 1 | `feat/toast-host` | not open yet | – | – | – | – | – | – |
| 2 | `feat/toast-error-details` | not open yet | – | – | – | – | – | – |
| … | `routine/<slug>-task-N` | #… | pass/fail | pass/fail | pass/fail | pass/fail | pass/fail | YYYY-MM-DD |

## Implementation Log

Stage 4 Code-Agent + Approach-Probe. Dated entries. What built / surprised / changed-from-plan.

### 2026-12-28 — Implementation (task 1)
- Built: `ToastHost.jsx` (display), `hooks/useToastStack.js` (store), `utils/toastRules.js` (pure rules), `utils/appToast.js` (what `useToast()` returns). No call site changed.
- Proof: 24 node:test, incl. the real store through the mounted hook in StrictMode with a fake clock; 7 deliberately broken rules each fail them. Host rendered to HTML once by hand: 3 boxes, count 5, "3 more", validation error without the request input.
- Seen in a browser pane, 1024 and 360 px wide (T8 partly): counting, three boxes + "2 more", success gone after 3.1 s, plain error after 8.1 s, hover and Tab hold a box, X closes, long text wraps, console clean.
- Not checked: rest of T8 — window buttons of the desktop app stay free, no list re-render (profiler).
- The first click on X left the box in place once. Likely, not proven: the fade moved the box by 10 px while the button is 18 px high. Now opacity only (`toast-in`), hit area 24 px. The old class also gave all other `animate-fade-in` elements that movement (last `@keyframes fadeIn` in the CSS wins); gone too.
- react-hot-toast carries over two things, corrected in `amend` (`toastRules.js`): the old `duration` on an update by id (ended or pinned the next box), and the whole pause for a box that came during it.
- Deviation from plan:
  - Host mounted inside `ToastProvider`, not in `main.jsx` → `main.jsx` only loses the old `<Toaster>`.
  - T5 = `utils/appToast.test.js`; node cannot load `.jsx`.
  - Boxes without end come before other errors in the visible three.
  - `TOAST_DURATION_LONG_MS` 5 → 8 s; long errors would leave before plain ones otherwise.
  - Boxes with a button are never merged (which action would run?).
  - FastAPI 422 lists show as text (`msg` only).
  - Enter / Space on a toast button does not reach an open dialog (Enter there = confirm).
- Limits: > 20 equal messages inside one tick count at most 20 (library cut runs first); time of hidden boxes runs on; `details` / `action` obey the rules but are not drawn yet (task 2, 5); no exit animation.

### YYYY-MM-DD — Approach Probe (task N)
- Sketches considered: A (…), B (…), C (…)
- Selected: <letter> — why
- Rejected: … — why

### YYYY-MM-DD — Implementation
- Built: …
- Surprised: …
- Deviation from plan: …

---

### 2026-12-28 — Implementation (task 2)
- Built: `utils/notifyError.js` (`notifyError`, `errorCause`, `errorDetails`, `redact`); `ToastHost.jsx` draws `details` with a copy button.
- Silent actions now with message: library mode, XML mode, unload (`main.jsx`), USB scan, XML cleaner cancel, dropped folder, remove watch folder (found in addition).
- Raw axios texts in toasts moved: 11 components + helpers of Artist Hub, Name Fixer, XML library, backend restart.
- Proof: 16 node:test (T6); old components → the source test names them, `redact` off → 3 tests red (1 of them the source test, for another reason: components were reset at that moment). Host with details rendered to HTML: markup from the backend stays text.
- Not checked: T9 (no browser run by the author), copy button in the Tauri window.
- Deviation from plan:
  - Empty 500 = "backend does not answer": the Vite proxy answers that for a dead backend; ours always sends a body.
  - Details also show `error_type` (class name), else an unexpected 500 says nothing.
  - Folders are cut from file paths, file name stays.
  - `POST /api/library/mode` from the start screen: timeout 10 s → 5 min; the call loads the library, and a slow load would now show a false error. Answer `status: "error"` counts as failure.
  - Shared helpers (Artist Hub, Name Fixer, XML library, restart) give the plain cause without fold-out: smaller edit.
  - Dropped folder: the walk swallowed read errors itself; now counted and shown.
  - Titles keep their language until task 6; causes are English.
- After review: `POST /api/library/mode` returns `loaded`; a failed open shows a message and returns to the start screen, a folder that could not be removed stays listed. Raw axios text also gone from play counts, insights, USB settings and import rows.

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

- Code: `frontend/src/main.jsx:1347`, `frontend/src/components/ToastContext.jsx`, `frontend/src/components/ImportProgressBanner.jsx`
- External docs: see Findings F3
- Related research: drafting_performance-overhaul
- Supersedes: none
- Superseded by: none
