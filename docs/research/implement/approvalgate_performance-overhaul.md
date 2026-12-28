---
slug: performance-overhaul
title: Speed & efficiency overhaul — eliminate perceptible app slowness
owner: tb
created: 2026-06-09
last_updated: 2026-12-28
tags: []
related: []
supersedes: []
superseded_by: []
---

# Speed & efficiency overhaul — eliminate perceptible app slowness

> **Caveman+ style.** Fragments, bullets. Drop articles/filler/hedges. No prose paragraphs.
> Word caps are **soft** — recommendations, not hard blocks. Exceed when topic complexity demands; routines may flag excess length but never truncate facts.
> State = folder + filename prefix (not frontmatter). Lifecycle = audit trail. See `../README.md`.
> Routines advance this doc **autonomously** by state. **One** user gate: `approvalgate_` — read `## Approval Summary` + `## Mockup`, then `/approve` or `/reject`. After approval you test the finished branch locally and merge it yourself.
> Section ownership: each `> ↓ Stage X — <agent>: …` marker names the agent that fills the section. Don't write into a section before its stage.

## Lifecycle

- 2026-06-09 — `research/idea_` — created from template
- 2026-06-09 — `research/drafting_` — promoted; Stage-1 (Prior Art→Research Plan) pre-filled from 9-agent codebase perf investigation (48 hotspots, file:line evidence). Idea Verification left for the research-draft Verifier.
- 2026-10-11 — note only, state unchanged (no transition). 3 backend quick wins shipped outside pipeline as single-file fixes, branch `claude/perf-backend-quickwins` (stacked on PR #58; reworked from unmerged `claude/pensive-wiles-74ad65`):
  - `7b8f52c` — `MetadataManager` mappings cached (`app/services.py`): `metadata_mappings.json` was re-read per `get_mapped_name` = per track in artist/label lists + drill-downs. Same class as OQ13 (per-access JSON re-read). Hand edits seen ≤2 s (mtime+size), atomic save, cache swapped only after write.
  - `4a1592c` — import dedup (`app/main.py` scan-folder / import-paths / folder watcher): `resolve()` memoised, cleared per batch. 30 files × 2,000 tracks: ~75k → ~2k resolves, ~12 s → ~0.4 s. Live `db.tracks` kept per file — pensive-wiles `0c3630a` per-batch snapshot rejected (re-imports track a concurrent writer adds).
  - `6115d74` — OQ6 projection half (Agent 3): `GET /api/library/tracks?light=true` drops beatGrid/Cues/positionMarks/phrases. `dict(t)`+`pop`, cached dicts untouched (USB export + `save_xml` read them). No pagination. No caller yet — default response unchanged.
  - Still open, untouched: OQ3/OQ4 (virtualisation), OQ5 (client cache) — frontend ports need owner decision; OQ13 (`hide_streaming` re-read per `db.tracks` access); OQ12 (non-blocking startup).
- 2026-11-08 — `research/drafting_` — note only, state unchanged (pipeline inactive since 2026-06). 17 hotspots fixed outside the pipeline: 11 PRs (#62–#73) merged into the PR #60 integration branch `claude/dreamy-planck-w7771v`. Done: TrackTable windowing (hand-rolled, 0 deps), lazy-mount views + shared task poller, DAW playhead store, Ranking 1 decode/track, waveform off-loop + cache, stream generators sync, librosa/numpy lazy at boot, duplicate scan parallel + O(n), `hide_streaming` cache + coalesced XML saves, SC fuzzy index (486×), USB lookup batching, Cargo release profile. Open (OQ): 6 pagination/GZip, 9 USB sync SSE + parallel export, 12 non-blocking startup + 2-s splash, 16 baselines. Registry: `docs/features/platform.toml` Performance group.
- 2026-12-28 — `research/exploring_` — idea check PASS; all 16 questions re-checked on `origin/main` b992b239 and measured on a library copy (5,075 tracks). Line refs in Prior Art → Research Plan are from June: valid ones are in Findings
- 2026-12-28 — `research/evaluated_` — research check PASS; Recommendation = Option B (skip the repeated load + compact beat grids). Pages, GZip, client cache, early listen and splash dropped by measurement; USB progress split off
- 2026-12-28 — `implement/draftplan_` — plan written: 2 tasks (skip the repeated load; compact beat grids). Two spots of Findings re-checked for it: `jsonable_encoder` fails on an unregistered grid type (tried on the installed FastAPI 0.109.0)
- 2026-12-28 — `implement/review_` — self-review PASS (no separate reviewer agent)
- 2026-12-28 — `implement/approvalgate_` — Approval Summary + backend example filled, question added to `docs/features/_decisions.toml`; waiting for the user
- 2026-12-28 — note only, state unchanged. Review found: stamp in step 1 as first planned would not skip the second load (empty `-wal` from our own open). Re-measured, Finding 3 + step 1 + T2 / T2b corrected; beat count corrected

## Original Idea (verbatim — never edit)

<!--
Written ONCE by the user. 1–3 sentences, raw. NEVER edited after — not by routines, not by the user.
Every verifier (Stage 1 idea-check, Stage 2 research-check, Stage 3 plan-review, Stage 4 doc-sync) checks
its work against this block. It is the anchor against scope-creep and misreading.
-->

App feels slow in several places — want a speed & efficiency overhaul so it feels fast everywhere. Concretely slow today: the USB section; scrolling in the library (partially); switching tabs; and expanding playlists — clicking a playlist (e.g. in library mode) so it expands and shows more is slow. More things go in the same direction; goal = find and fix the perceptible slowness across the whole app (frontend, Python sidecar, audio, USB export).

---

> ↓ Stage 1 — `drafting_`. `research-draft` fills Problem → Research Plan via 4 agents (Scout, Prior-Art, Risk-Surface, Worker). Verifier fills Idea Verification.

## Prior Art

**Internal:** None — greenfield perf work. No perf research doc in `docs/research/{research,implement,archived}` (only security + feature docs). This `performance-overhaul` doc is the first.

**Prior-art patterns already in repo (reuse, don't reinvent):**
- `useMemo`/`useCallback`/`React.memo` used in 51 files (262 occ) — but **zero** on top-level views or `TrackTable` rows.
- Canvas waveform LOD + rAF + OffscreenCanvas bitmap cache (`frontend/src/components/daw/timeline/useTimelineRender.js`) — correct perf model, leave it.
- Server in-memory track cache (`app/live_database.py:178 self.tracks`); background threaded beatgrid/cue loaders (`live_database.py:85-112`); `SafeAnlzParser` ProcessPoolExecutor isolation.
- axios `AbortController`/`cancellableGet` helpers exist (`frontend/src/api/api.js:286-303`) — largely unused.

**External precedent (big-library scroll + USB export):**
- Rekordbox/Serato/Traktor all virtualize/window the track list — only visible rows in DOM; never render N-thousand rows at once.
- Serato/Rekordbox export USB with streamed per-file progress (live bar + file count), not one opaque blocking call.
- Rekordbox caches device/library scan; doesn't re-decrypt the export DB on every passive view.

## Problem

App feels slow across USB section, library scroll, tab switching, and playlist expand. Root causes: zero list virtualization (whole library → DOM), unpaginated `/api/library/tracks`, all heavy views kept mounted + unmemoized (re-render forest on any state change), USB export = one blocking request discarding all progress, USB scan/diff = N+1 + O(n²) + repeated PowerShell/rbox opens, waveform decode on the event loop, 30s blocking sidecar startup. Cost-of-not-doing: unusable at multi-thousand-track scale, daily friction.

## Goals / Non-goals

**Goals**
- Library/Collection scroll stays ~60fps at 20k tracks (only visible rows mounted)
- Tab switch feels instant — active subtree re-render <100ms, no full view-forest re-render
- Playlist expand <150ms perceived; cached revisits near-instant
- USB "Sync Now" shows real streamed progress (per-file %), no fake 0%→100% bar
- USB view open / device select <500ms (cached bus-types + track-count, no rbox open on passive scan)
- USB "Preview changes" (diff) returns within axios timeout on multi-thousand-track libs
- Track-select / waveform never blocks the FastAPI event loop or other requests
- App cold-start serves the sidecar immediately (library load backgrounded, status=`loading`); no fixed 2s splash delay
- No constant idle CPU/network — gate ImportProgressBanner 1.5s double-poll on active tasks
- First library open fetches once, not twice

**Non-goals**
- No audio-engine (Rust cpal/symphonia/rubato) rewrite
- No new heavy frontend dep without explicit Schicht-A audit + user sign-off (react-window / @tanstack/react-query are decisions, not assumptions)
- Not a visual redesign — same layout, columns, interactions
- No `master.db` / ANLZ / USB PDB schema or byte-layout change
- No change to `_db_write_lock` serialization or `SafeAnlzParser` single-worker quarantine
- No new auth/transport model — streaming sync stays behind `require_session`
- Not a switch from XML to live mode (or vice versa) — both modes must benefit
- No backend framework swap (stays FastAPI on 8000)

## Constraints

Stage 1 Worker + Risk-Surface-Agent. External facts bounding solution.

- **External APIs / rate limits:** None on hot paths — local-first, no cloud calls in scroll/expand/tab/USB-view flows. SoundCloud/import polling is the only background network (`frontend/src/components/ImportProgressBanner.jsx:37`, 1.5s).
- **Data shape (`master.db`, ANLZ, USB PDB):** USB PDB byte layout in `app/usb_pdb.py` byte-verified vs real Pioneer F: drive — fixes must NOT touch flag/offset/page invariants (data-page flag `0x34`, descriptor `empty_candidate`, index-page heap). Per-track dict carries ~25 fields incl. `beatGrid`+`positionMarks` (`app/database.py:137,153` / `live_database.py:189-224`) the list view never uses — candidate to strip from list projection, fetch on demand via `/api/track/{tid}/beatgrid`.
- **Schicht-A pinning / library version:** `requirements.txt` all `==X.Y.Z`; frontend lockfile canonical (`npm ci` in CI, `npm run lint:lockfile`). Current frontend stack: react 18.3.1, axios 1.16.0, wavesurfer 7.12.6 — **no** virtualization/query lib (`frontend/package.json`). Any new perf dep = security decision + user sign-off.
- **Perf / capacity:** Cost scales with track count (folder comment mentions 3322 — `app/usb_manager.py:1525`). Unpaginated `/api/library/tracks` returns full library (`app/main.py:861`); default axios timeout 10s (`frontend/src/api/api.js:24`) — diff/contents can exceed it on large libs.
- **Legal / compliance:** None new — local desktop app, no PII, no new data flows.
- **Concurrency invariants:** `_db_write_lock` (RLock, `app/database.py:22`) serializes ALL `master.db` writers — sync write path + inline rating/color PATCH must keep acquiring it; no parallel DB writes. `validate_audio_path` sandbox (`app/main.py:186`) + `/api/artwork` dir jail (`main.py:1886-1908`) gate FS — any artwork caching/offload must preserve jail + extension allowlist. `SafeAnlzParser` ProcessPoolExecutor `max_workers=1` (`app/anlz_safe.py:232`) quarantines rbox `unwrap()` panics — cannot widen pool, cannot call rbox concurrently from main process. Streaming/WebSocket replacement of `/api/usb/sync` must stay behind `Depends(require_session)`.

## Dependencies

Prefer existing stack. Most fixes need **no** new dep — virtualization/debounce can be hand-rolled, GZip is stdlib-backed, cache headers ship with starlette. New libs below are plan-time options for the Schicht-A decision only.

| Dep | Kind | Version | License | Schicht-A audit needed? | Why |
|---|---|---|---|---|---|
| react-window | npm | latest pinned | MIT | yes | Table-row virtualization for `TrackTable` — cleaner than hand-rolled, but new dep |
| @tanstack/react-virtual | npm | latest pinned | MIT | yes | Alt virtualization (headless, div/grid rows) — fits sticky-thead refactor |
| @tanstack/react-query | npm | latest pinned | MIT | yes | Shared track cache + request dedup across views — alt to module-level Map |
| swr | npm | latest pinned | MIT | yes | Lighter alt to react-query for response cache/dedup |
| GZipMiddleware (starlette) | py | bundled w/ FastAPI | BSD | no | Compress oversized JSON — already in tree, no `requirements.txt` change |
| Hand-rolled windowing hook + debounce | n/a | n/a | n/a | no | Zero-dep path: small `useVirtualRows` + debounce util in `frontend/src/utils/` |

If plan picks the hand-rolled + stdlib path: **None — uses existing stack only.**

## Open Questions

Stage 1 Worker. Numbered. Each resolvable (yes/no or X vs Y). Each becomes a parallel research agent in Stage 2.

1. What is the user's real library size (track count in `master.db`)? Folder comment mentions 3322 — confirm; severity of every N+1/O(n²)/unvirtualized-render scales with it.
2. Is the perceived slowness dominated by the React re-render cascade (main-thread CPU) or by sidecar network re-fetch? Profiler trace vs Network timing on one tab switch to disambiguate.
3. Virtualization approach: keep `<table>`+sticky-`<thead>` and window `<tbody>` rows (react-window) vs swap to div/grid rows (@tanstack/react-virtual) vs hand-rolled windowing hook — which preserves `TrackTable`'s 4-caller props API (columns, customColumns, onReorder drag/drop, onSortedTracksChange)?
4. New dep (react-window / @tanstack/*) vs hand-rolled windowing — does a zero-dep hook meet the Schicht-A "prefer existing stack" bias acceptably, or is the audited lib worth the sign-off?
5. Add a shared client cache/dedup layer (react-query/swr vs module-level Map keyed by endpoint) so tab revisits + repeated playlist clicks serve cached data — which fits the axios-via-`api.js` mandate with least churn?
6. Should `/api/library/tracks` gain server-side pagination + search params + a slim list projection (strip beatGrid/positionMarks), or is stripping the projection alone enough once the frontend virtualizes? (DawBrowser already sends `limit:200`, ignored — `app/main.py:861`.)
7. Is the USB export bottleneck the OneLibrary writer or the legacy XML `_copy_file_stream` serial loop — does the 16-slot OneLibrary template cap (`usb_one_library.py:130-133`) mean most tracks only flow through the legacy path? Determines what to parallelize.
8. Can the per-track export copy+ANLZ+artwork loop be offloaded to a thread pool, and can the redundant second full-library pass (both library_one+library_legacy forced at `main.py:2583`) be skipped when both target the same Contents dir — without violating `_db_write_lock` / `SafeAnlzParser` quarantine?
9. Replace blocking POST `/api/usb/sync` with StreamingResponse/SSE vs WebSocket to stream real progress to `syncProgress` (`main.py:2567`, `UsbView.jsx:185`) — which keeps `require_session` auth simplest and survives minutes-long exports?
10. Can USB scan cost be cut: cache bus-types + per-drive track_count across scans (longer TTL, invalidate on sync) and stop opening the rbox export DB on every passive `_probe_drive` (`usb_manager.py:343-356`) — and share one scan across get_usb_contents / profile / devices instead of re-scanning per user step?
11. Move the waveform endpoint off the event loop (`loop.run_in_executor`, mirroring `/api/track/{tid}/analyze` at `main.py:1008`) and memoize via AnalysisCache keyed on (path,mtime,size,pps) — does this fully remove the global event-loop stall on track select (`main.py:731` / `services.py:439`)?
12. Make sidecar startup non-blocking — background `db.load_library` + report status=`loading` (pattern already used for beatgrids) instead of the 30s blocking `asyncio.wait_for` (`app/main.py:2337`)? And drop the fixed 2s splash `setTimeout` for an on-mount `close_splashscreen` (`frontend/src/main.jsx:774`)?
13. Cache the hide_streaming setting in memory (invalidate on settings save) so `db.tracks` stops doing a per-access disk read + JSON parse (`database.py:756` / `services.py:706`) — confirm this is the single-spot systemic win across most read endpoints?
14. Unify `main.jsx` render strategy: should heavy stateful views be `React.memo`'d + keep-mounted consistently (vs the current mix of hidden-div keep-mounted at `main.jsx:894-946` and unmount-on-switch at `948-961`), and which views are cheap enough to leave conditionally rendered?
15. Add Cache-Control/ETag to `/api/artwork` (`main.py:1913`) + offload its blocking file read off the event loop — does header caching alone remove the per-row artwork re-fetch storm once rows are virtualized?
16. How to set baselines: which measurement method (React Profiler flamegraph, Chrome/WebView2 performance trace, backend timing logs, a `tests/perf/` harness) gives reproducible before/after numbers per hotspot — and is jank meaningfully worse under Tauri WebView2 vs browser dev?

## Research Plan

Stage 1 Worker. Which aspects Stage 2 researches in parallel — one bullet per agent.

- Agent 1 (codebase + web): TrackTable virtualization — measure unvirtualized render cost at scale (`TrackTable.jsx:170`, 4 callers' props API); compare react-window vs @tanstack/react-virtual vs hand-rolled windowing for a sticky-thead `<table>`; web: best-practice big-list windowing in React 18 + how rekordbox/serato window track lists.
- Agent 2 (codebase + web): React render-cascade — top-level views unmemoized + kept mounted (`main.jsx:894-961`), unmemoized allPlaylists (`PlaylistBrowser.jsx:181`), inline handler props, onSortedTracksChange round-trip; quantify re-render fan-out; web: React.memo/useCallback patterns + keep-mounted-vs-unmount tradeoffs.
- Agent 3 (codebase + web): Backend list payload — paginate + project `/api/library/tracks` (strip beatGrid/positionMarks, `main.py:861` / `database.py:137,153`), add GZipMiddleware + artwork Cache-Control/ETag (`main.py:1913`); web: FastAPI pagination + starlette compression/cache-header patterns.
- Agent 4 (codebase + web): Client data cache — dedup the PlaylistBrowser double mount-fetch (`PlaylistBrowser.jsx:209,216`), drop cache-buster (`:234`), shared track cache keyed by endpoint/playlist-id; web: react-query vs swr vs module-Map, and Schicht-A cost of each new dep.
- Agent 5 (codebase + web): USB export streaming + parallel copy — StreamingResponse/SSE vs WebSocket for `/api/usb/sync` (`main.py:2567`, `UsbView.jsx:185`), thread-pool the per-track copy/ANLZ/artwork loop (`usb_one_library.py:257-347`, `usb_manager.py:1496-1567`), skip redundant double library pass — respecting `_db_write_lock` + `SafeAnlzParser`; web: how DJ tools stream USB-export progress.
- Agent 6 (codebase + web): USB scan/diff/contents caching — cache bus-types + per-drive track_count, stop rbox open on passive scan (`usb_manager.py:182-201,343-356`), batch artist N+1 + index diff matcher O(n) (`usb_manager.py:1006,1082-1091`), cache contents by exportLibrary.db mtime; web: SQLCipher/pyrekordbox read-cost mitigation.
- Agent 7 (codebase + web): Event-loop + sidecar startup — offload waveform via run_in_executor + AnalysisCache memoize (`main.py:731`/`services.py:439`), background db.load_library + status=`loading` (`main.py:2337`), cache hide_streaming setting (`database.py:756`/`services.py:706`), drop fixed 2s splash (`main.jsx:774`); web: FastAPI sync-CPU offloading + non-blocking startup patterns.
- Agent 8 (codebase + web): Measurement + baselines — pick reproducible profiling per hotspot (React Profiler, Chrome/WebView2 trace, backend timing logs, `tests/perf/` harness), confirm idle polling (ImportProgressBanner 1.5s `ImportProgressBanner.jsx:37`, 1s library-status, 5s heartbeat) quiesces post-load; web: React/Tauri-WebView2 perf profiling methodology + jank metrics.

## Idea Verification

### 2026-12-28 — PASS
- Goals + questions stay inside the Original Idea (slow USB, scroll, tabs, playlist expand, whole app). Scroll, tabs and expand shipped since (Findings 1). Left: start, memory, USB. Single worker, no separate verifier agent.

---

> ↓ Stage 2 — `exploring_` (autonomous; no user gate). On Idea-Verifier PASS, `research-draft` advances `drafting_` → `exploring_` directly. `research-explore` runs parallel tiered agents (codebase + web + synthesis per OQ), an Adversarial agent, a Citation-Quality verifier, and a Research-Verifier — one autonomous pass to `evaluated_`.

## Findings / Investigation

One worker, no parallel agents. Line refs = `origin/main` b992b239.

**Method (OQ16).** Own backend (`python -m uvicorn app.main:app`, port 8057, hidden) on a copy of the library: 5,075 tracks, 226 normal + 38 smart playlists; own data, temp and home folders. A script sends the calls of the UI's boot into Rekordbox Live, waits for the beat grids, then times each GET route 3x. Three runs, median (a first, cold run is left out: 8.4 s health, 9.7 s data). PC shared with other jobs = **measured under load**, absolute times too high. Own port instead of the shared UI test server, which belongs to the UI checker. No browser: render time not measured here. No stick: no `/api/usb/*` call.

### 2026-12-28 — 1: what already shipped (OQ2, 3, 4, 11, 13, 14)
- **Codebase:** windowed table, no new dep (`frontend/src/components/TrackTable.jsx:394`); `hide_streaming` re-read only on file change (`app/database.py:1250`); waveform cache + off-loop (`app/main.py:1023`, `:1062`); views mount on first visit (`frontend/src/main.jsx:811`).
- **Measured earlier** (registry, browser test 2026-12-02, 5,042 tracks): 35–48 rows in the DOM, 0 long tasks on scroll, idle 2 requests / 10 s.
- **Synthesis:** four of the five complaints in the Original Idea are closed; not re-measured today. OQ2: re-render was the main cost then.
- **Confidence:** high (code), medium (numbers from another day)

### 2026-12-28 — 2: start time (OQ1, 12)
| Step, seconds after process start | run 2 / 3 / 4 | median |
|---|---|---|
| Health route answers | 7.77 / 6.90 / 7.76 | **7.8** |
| `POST /api/library/mode` = second full load | 0.73 / 0.70 / 0.61 | **0.7** |
| Status + playlist tree + light track list | 0.11 / 0.10 / 0.08 | **0.1** |
| List data in the client | 8.92 / 8.03 / 8.76 | **8.8** |
| All beat grids in memory | 91.1 / 80.6 / 78.7 | **80.6** |

- **Inside the 7.8 s:** Python process start 1.5–3.1 s before the first line of code runs (bare `python -c`, 4 runs: PC, not our code); imports of `app/main.py:1-185` 2.0–2.9 s, no single module dominates once warm; first library load 0.7–1.0 s; folder watcher + poller ~0.45 s.
- **Codebase:** server listens only after the load (`app/main.py:213-217` → `:5927`). The load already runs in a thread.
- **Web:** Starlette "will not start serving any incoming requests until the lifespan has been run" (<https://www.starlette.io/lifespan/>).
- **Splash:** fixed 2 s (`frontend/src/main.jsx:1043`) ends long before the backend answers: not a bottleneck.
- **Synthesis:** listening before the load shows health ~1.4 s earlier, the list hardly earlier. Not worth the new half-loaded states. The second load is pure waste.
- **Confidence:** high; release `.exe` not measured. Its one-file form unpacks for about 8 s by our own note (`src-tauri/src/main.rs:64`); PyInstaller calls one-file "a little slower to start" than one-folder (<https://pyinstaller.org/en/stable/operating-mode.html>).

### 2026-12-28 — 3: second load + second grid pass
- **Codebase:** boot loads once in `app/main.py:5927`. The UI then posts the remembered mode (`frontend/src/main.jsx:848`), and `set_lib_mode` always loads again (`app/main.py:4817`). Each load asks for one full grid pass (`app/live_database.py:127`); a load during a pass forces a second pass (`:149`).
- **Measured:** pass 1 = 40.3 / 36.8 / 36.7 s, pass 2 = 43.3 / 37.3 / 35.1 s. Half of the ~74 s of file reading at each start repeats the other half. During the passes health answers in 1.7 ms (p50) but stalls up to 374–405 ms.
- **Measured (corrected 2026-12-28, copy without a `-wal`, no Rekordbox running):** `master.db` keeps size and time stamp through both loads. The `-wal` does not: missing before load 1, 0 bytes with a new time after it (our own open creates it, it stays while the connection is open), unchanged by load 2. Raw stamp taken before load 1 → "changed" → would reload. Missing and 0 bytes counted as the same state → "unchanged" after load 1 and 2. A playlist added by a second process → `-wal` 49,472 bytes, `master.db` untouched → "changed". So: usable "nothing changed" test only with that rule.
- **Who waits for grids:** XML export to Rekordbox (`app/rekordbox_bridge.py:194`), track-edit undo (`app/track_edits/routes.py:106`), grid in the editor. USB writers do not read these grids (no use of `beats` / `beatGrid` in `app/usb*.py`).
- **Confidence:** high

### 2026-12-28 — 4: memory
- **Measured:** server 72 MB with the library loaded, **1,183 MB** after the grids (3 runs: 1183 / 1182 / 1183); peak of all its processes 2.29 GB.
- **Codebase:** one Python dict with three numbers per beat (`app/anlz_safe.py:286-288`), kept for every track (`app/live_database.py:497-545`), ~3.9 million beats (3,891,094 in the grid files of 5,071 tracks).
- **Synthesis:** 240 bytes per beat as a dict, 7–9 bytes in typed arrays; Python docs: `array` "can compactly represent an array of basic values" (<https://docs.python.org/3/library/array.html>).
- **Prototype on 1,500 real tracks (1.18 M beats):** converting per block of 500 tracks gives back exactly the same values, +0.6 s including the check; +125 MB, nearly all of it freed memory Python keeps from one block, so it should not grow with the library. Longest grid (18,173 beats) reads back in 3.7 ms.
- **On demand instead:** first read 4.9 s (worker start), then ~340 ms per call + ~6 ms per track.
- **Confidence:** high for today, medium for the end value (not measured on all tracks)

### 2026-12-28 — 5: routes + payload (OQ6)
Ten slowest GET routes, ms. "First" = first call after start, "later" = median of the others:

| Route | First | Later | kB |
|---|---|---|---|
| `/api/library/quality-stats` | 1374 | 504 | 0.1 |
| `/api/quality/report` | 1164 | 10 | 86 |
| `/api/import/options` | 1055 | 10 | 2 |
| `/api/artists/hub` | 30 | 68 | 5 |
| `/api/playlist/{largest smart list}/tracks` | 63 | 64 | 2,583 |
| `/api/library/tracks?light=true` | 58 | 61 | 3,329 |
| `/api/insights/lost` | 55 | 53 | 2,890 |
| `/api/albums` | 52 | 48 | 588 |
| `/api/artists` | 47 | 46 | 559 |
| `/api/artist/{largest}/tracks` | 33 | 33 | 82 |

- **Start page itself:** status 2 ms, tree 8 ms (65 kB), light list 54–71 ms. `JSON.parse` of the list 9 ms (Node). Largest normal playlist 7 ms.
- The three slow ones belong to Import and the quality audit, not to the start page (`frontend/src/components/ImportView.jsx:180`, `:195`): file check per track (`app/main.py:4773`).
- **GZip:** 3.3 MB → 516 kB costs 33 ms of CPU to save a local copy that takes less. Starlette has it built in (<https://www.starlette.io/middleware/>).
- **Synthesis:** neither pages nor GZip pay on this PC. Both drop out. Full list (150 MB, 3.2–3.6 s) has no caller in the UI.
- **Confidence:** high

### 2026-12-28 — 6: playlist cache, covers, bundle (OQ5, 15)
- **Playlist click:** no client cache, cache-buster in the URL (`frontend/src/components/PlaylistBrowser.jsx:341`); costs 7–64 ms on the server. A cache would add stale lists for no visible gain: drop.
- **Covers:** `/api/artwork` (`app/main.py:5327`) sends an ETag, no `Cache-Control`; 45 covers one after another 289 ms / 5.6 MB. Without the header browsers may still cache by their own rule (<https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Cache-Control>). Whether WebView2 asks again: not checked.
- **Bundle (kB raw / gzip):** main 318/108, CSS 107/18, DjEditDaw 110/34, RankingView 96/30, ArtistHubView 83/24, UsbView 68/18, wavesurfer 40/12, MetadataView 38/12, SettingsView 37/11, FormatConverterView 30/8, SoundCloudSyncView 27/7, DuplicateView 26/8, QualityAuditView 22/6, TrackTable 21/8, others ≤ 20. Read from local disk, views load on first visit: no action.
- **Confidence:** high; browser cache behaviour low

### 2026-12-28 — 7: USB (OQ7, 8, 9, 10) — read only, nothing measured
- **OQ7:** the 16-slot cap is gone: slots grow (`app/usb_one_library.py:923`). Both writers place audio in `/Contents`.
- **OQ8:** second pass always runs (`app/main.py:6258`) but skips files of equal size (`app/usb_manager.py:1912`); its cost is one size check per file. Parallel copy: gain on a stick unknown, may even be slower. Needs a stick.
- **OQ9:** sync is one blocking POST (`app/main.py:6231`) that collects events and returns the last. The bar shows "Preparing…" until the end (`frontend/src/components/UsbView.jsx:211`). `EventSource` has no option for request headers (<https://developer.mozilla.org/en-US/docs/Web/API/EventSource/EventSource>), our login needs one: use the existing task poll or a streamed `fetch`, not `EventSource`, not WebSocket.
- **OQ10:** partly done: shared 3-s cache + lock (`app/usb_manager.py:467-487`), no PowerShell per scan (`:506`). Still opens the stick database at each real scan (`:602`).
- **Confidence:** medium

## Adversarial Findings

### 2026-12-28
- **Weak assumption:** "file unchanged = library unchanged". In-memory edits that never reach `master.db` survive a skipped reload. Harmless at start; the mode switch in Settings must keep a real reload.
- **Failure mode:** Rekordbox writes between load and check → stamp differs → full reload as today. Stamp must be taken **before** reading, else a write during the load is missed.
- **Failure mode:** our own open creates an empty `-wal` after the stamp → every first check says "changed", step 1 gains nothing. Missing and 0-byte `-wal` must count as the same state (Finding 3).
- **Failure mode:** code that expects a real `list` for a grid (`json`, `isinstance`). Known: `app/main.py:1357`, `:3457`, `app/track_fields.py:188` (incoming only). `save_xml` handles the XML library, which stays as it is.
- **Counter-example:** 0.7 s of 8.8 s is hard to feel. True: the gain is memory and background work, not a fast start. Summary must say so.

## Citation Quality

### 2026-12-28 — PASS
- All `file:line` refs in Findings opened at b992b239 by the same worker.
- URLs fetched 2026-12-28; quotes taken from the pages.
- Not verifiable here: numbers of 2026-12-02 (taken from the registry), "about 8 s" unpack time (code comment).

---

> ↓ Stage 2 phase 2 (autonomous; no user gate) — `research-explore` deepens findings, runs Adversarial + Citation verifiers, then the Research-Verifier gates the whole body before Options-Synthesis advances the doc to `evaluated_`.

## Research Verification

### 2026-12-28 — PASS
- Coverage: OQ1–6, 11–16 answered; OQ7, 9, 10 answered by reading; OQ8 second pass answered, parallel copy **deferred** (needs a stick).
- Internal consistency: ok. Three largest causes: (1) process start + imports + load before listening, `app/main.py:5927`; (2) second load + second grid pass, `app/main.py:4817`, `app/live_database.py:149`; (3) one dict per beat, `app/anlz_safe.py:286`.
- Adversarial concerns: both failure modes became plan steps + tests.
- Limits: one PC under load, no browser, no release build, no stick. Self-check, no separate verifier agent.

## Options Considered

### Option A — skip the repeated load only
- Sketch: `POST /api/library/mode` at boot keeps the loaded library when mode and `master.db` stamp are the same
- Pros: −0.7 s, −37 s background work, grids ready after ~44 s instead of ~81 s; few lines
- Cons: still 1.1 GB for grids
- Effort: S
- Risk: low
- Prior-art match: novel

### Option B — A + compact grids
- Sketch: A, plus typed arrays behind the same read interface, filled in blocks of 500 tracks
- Pros: ~1 GB less memory expected; readers keep working with `beat["time"]`
- Cons: new small type; grids arrive ~4 s later (one extra worker call per block)
- Effort: S–M
- Risk: low–medium (export to Rekordbox reads the grids)
- Prior-art match: novel

### Option C — A + read grids on demand
- Sketch: no full pass; read a track's grid when needed
- Pros: no 37 s pass, almost no memory
- Cons: first grid 4.9 s after start, then ~0.35 s; an export waits for all its grids; every reader changes, some hold the write lock
- Effort: M–L
- Risk: medium
- Prior-art match: novel

### Option D — listen before the library is loaded
- Sketch: start the load in the background, status `loading`
- Pros: health ~1.4 s earlier
- Cons: list not faster; every route must handle a half-loaded library
- Effort: M
- Risk: medium
- Prior-art match: grid loader

## Recommendation

**Option B, in two separate steps: A first, then compact grids.** Findings 3 + 4.

- C only if B misses its memory target. D rejected (Finding 2).
- Dropped by measurement: pages + GZip (Finding 5), client cache + bundle work (Finding 6), 2-s splash (Finding 2).
- Split off: progress display during USB sync (Finding 7, OQ9) and parallel copy (OQ8). Both need a stick to measure → stay `todo` of the registry entry, own plan.
- Hint for the release-build work: one-file → one-folder is probably the largest start gain in the installed app. Not measured, not planned here.
- Blocks commit: nothing. No reserved file needed (`app/anlz_safe.py`, `app/database.py` stay untouched).

---

> ↓ Stage 3 — `implement/draftplan_`. `research-plan` fills Implementation Plan + Task Queue via 5 agents (Planner, Threat-Modeller, Migration, Perf-Budget, Test-Plan). Reviewer fills Review. On Review PASS, the Mockup+Summary-Agent fills `## Approval Summary` + `## Mockup`, then advances to `approvalgate_`.

## Implementation Plan

Recommendation = Option B. Two steps, two PRs, either one works alone.

### Scope
- **In:** repeated library load at start; memory of beat grids
- **Out:** USB progress + parallel copy (need a stick), one-file sidecar, pages, GZip, client cache, splash, covers, XML-library grids

### Step-by-step
1. **Skip the repeated load.**
   - `LiveRekordboxDB.load()` (`app/live_database.py:74`): take a stamp **before** reading — path + size + `mtime_ns` of `master.db` and `master.db-wal`. `-wal` missing **or 0 bytes** = `None`, its time ignored: our own open creates an empty one (Finding 3). Store it only when the load succeeded. New method `is_current() -> bool` = loaded and stamp unchanged.
   - `DBModeReq` (`app/main.py:755`): new field `reload: bool = True`. `set_lib_mode` (`:4807`) skips `db.load_library()` only if `reload` is false, mode was `live` before and after, and `is_current()`. Settings remembered as today. Log line says which way it went.
   - `frontend/src/main.jsx:848` sends `reload: false`. Settings switch (`frontend/src/components/settings/SettingsLibrary.jsx:49`) and XML call (`main.jsx:866`) unchanged = real reload.
2. **Compact beat grids.**
   - New `app/beat_grid.py`: `BeatGrid(Sequence)` with `array("I")` ms, `array("H")` BPM × 100, `array("B")` beat number. Index / iterate → dict `time`, `bpm`, `beat` as today; slice → list; `==` with a list works. A value that does not fit (negative, too large, not exact after the round trip) → keep the plain list for that track, log at debug.
   - Register it for JSON: `ENCODERS_BY_TYPE[BeatGrid] = list`. Without it FastAPI's encoder raises `ValueError` (tried); with it `_json_default` (`app/main.py:1357`) works unchanged.
   - `_load_beatgrids_from_anlz` (`app/live_database.py:497`): one parser, loop over blocks of 500 ids, convert each block, drop it, next. `failed_ids` = union over blocks (parser clears its skip list per call, `app/anlz_safe.py:423`). A block that crashes marks its own ids as failed, the rest goes on.
   - Audit every reader (list below). Expected change: none.

### Files touched
- `app/live_database.py` — edit — stamp, `is_current()`, block loop
- `app/main.py` — edit — request field + skip (hub file, ~8 lines)
- `frontend/src/main.jsx` — edit — one argument
- `app/beat_grid.py` — new — grid type
- `tests/test_library_mode_reload.py`, `tests/test_beat_grid.py` — new
- Readers to check, no edit expected: `app/database.py:1942`, `app/library_source.py:128`, `:220`, `app/rekordbox_bridge.py:111`, `:192`, `app/track_edits/routes.py:108`, `app/xml_generator.py:214`

### Testing
- Synthetic grids + fake parser in CI (no rbox needed). Before merge: same measuring run as Findings on a library copy, 3x, before / after.

### Risks & rollback
- Stale library after a missed change → stamp taken before the read, covers a `-wal` with content; every doubt = full load as today
- Export to Rekordbox with wrong beats → round-trip test + byte-equal XML test
- `app/anlz_safe.py`, `app/database.py` stay untouched. If the own Rekordbox layer (`approvalgate_own-rekordbox-db-layer`) later replaces the reader, step 2 still holds: it only stores results
- Rollback: revert the PR; no stored data changes

## Threat Model

**N/A — no security surface.** No new route, path, secret or `master.db` write. `POST /api/library/mode` keeps `require_session`; the new field is a boolean and can only skip a read. File stamps are read from the path already configured.

## Migration Path

**N/A — no migration.** Grids live in memory only. No file, setting, database or USB byte changes. Old frontend + new backend: field missing → reload as today.

## Performance Budget

Library copy, 5,075 tracks, median of 3, shared PC under load. Targets compare before / after on the same day.

| Path | Budget | Measured today | Source |
|---|---|---|---|
| Boot call `POST /api/library/mode` | ≤ 50 ms | 700 ms | Finding 2 |
| List data in the client | ≥ 0.5 s earlier | 8.8 s | Finding 2 |
| All beat grids ready | ≤ 55 s | 80.6 s | Finding 2 |
| Server memory at rest | ≤ 400 MB | 1,183 MB | Finding 4 |
| Longest health stall during grid load | ≤ today | 374–405 ms | Finding 3 |
| Longest grid as JSON | ≤ 50 ms | not measured alone; read back 3.7 ms (prototype) | Finding 4 |

### Worst-case scenario
- Input shape: 50,000 tracks, ~37 M beats (scaled, not measured)
- Expected impact: ~0.3 GB for grids instead of ~9 GB; grid pass ~6 min in the background, as today per pass
- Mitigation if exceeded: Option C (read on demand)

## API / UX Surface

### Backend (FastAPI)
- New routes: none
- Changed: `POST /api/library/mode` — optional `reload` (default true); response unchanged. `require_session` stays

### Frontend (React)
- `frontend/src/main.jsx:848` sends `reload: false`. No visible change

### Tauri (Rust commands)
- none

### CLI / sidecar logs
- See Telemetry

## Telemetry

- `Library already current (live), reload skipped` — once per start when step 1 works
- `Beatgrid loader done in …` stays, gains bytes used by the grids; must appear **once** per start, not twice
- No new counter, health field or user message

## Test Plan

| ID | Layer | Test file | Case | Covers |
|---|---|---|---|---|
| T1 | py | `tests/test_library_mode_reload.py` | same mode, same stamp, `reload=false` → `load` not called, answer unchanged | Step 1 |
| T2 | py | same | `master.db` changed; `-wal` with content appeared / changed / vanished → load called | Step 1, Adversarial |
| T2b | py | same | folder without `-wal`; fake load creates an empty `-wal` that stays → `reload=false` → `load` not called; same when the empty `-wal` vanishes again | Step 1, Finding 3 |
| T3 | py | same | file changes **during** load → next call loads again | Step 1, Adversarial |
| T4 | py | same | field missing, mode changed, XML mode, earlier load failed → load called | Step 1, old client |
| T5 | py | `tests/test_beat_grid.py` | round trip equal; length, index, slice, truth value, `==` | Step 2 |
| T6 | py | same | negative / too large / inexact value → plain list kept | Step 2 |
| T7 | py | same | both JSON ways (`jsonable_encoder`, `_encode_track_list`) give the bytes a list gives | Step 2 |
| T8 | py | same | XML export with grid type = XML with list, byte for byte | Step 2, export risk |
| T9 | py | same | block loop: ids failed in block 1 stay failed after block 2; crash of one block keeps the others | Step 2 |
| T10 | py | `tests/test_export_waits_for_beatgrids.py`, `tests/test_track_edits.py`, `tests/test_cue_beatgrid_persistence.py` | existing, unchanged, green | Step 2 |
| T11 | perf | measuring run on a library copy, by hand, 3x | all rows of Performance Budget | Budget |
| T12 | UI | separate UI check | start in Live, page reload, switch in Settings, grid in the editor | Steps 1 + 2 |

## Task Queue

<!--
Small, individually-committable implementation tasks. Written by research-plan (Stage 3),
approved by the user at the Approval Gate. research-implement works ONE task per branch:
routine/<slug>-task-<N>. 1 task = 1 feature = 1 PR. Tick - [x] when the PR is merged.
Keep tasks small — a task too big to review in one PR must be split.
Each task should map back to a Step in ## Implementation Plan and have ≥1 row in ## Test Plan.
-->

- [ ] Skip the repeated library load at start when `master.db` is unchanged — covers Step 1, tests T1–T4, T11, T12
- [ ] Keep beat grids in compact form, loaded in blocks — covers Step 2, tests T5–T12

## Review

Stage 3 Reviewer-Agent (`review_`). Unchecked box or rework reason → `rework_`.

- [x] Plan addresses all goals — remaining, measurable ones; USB goals deferred, see below
- [x] Plan matches `## Original Idea` — no scope-creep
- [x] Open questions answered or deferred
- [x] Prior Art referenced — no duplicated past work
- [x] Threat Model present + each threat has a test (or N/A justified)
- [x] Migration Path present + rollback documented (or N/A justified)
- [x] Performance Budget set + worst-case scenario documented (or N/A justified)
- [x] API / UX Surface enumerated for every layer touched
- [x] Telemetry defined for shipped behavior (or N/A justified)
- [x] Test Plan covers every Threat + every Step + every Perf row
- [x] Task Queue items are small + independently committable + reference Steps + Tests
- [x] Dependencies audited — new libs have Schicht-A entries
- [x] Risk mitigations defined
- [x] Rollback path clear
- [x] Affected docs identified (`architecture.md`, `FILE_MAP.md`, indexes, `CHANGELOG.md`)

**Rework reasons:**
- none. Self-review by the planning agent, no second reader. Goals of the Original Idea on USB speed are **not** covered here: split off, need a stick (registry `todo`).

## Approval Summary

- **What it does:** The app stops loading your library twice at every start, and it keeps beat grids in memory in a much smaller form.
- **What you'll notice:**
  - The app should need about 0.3–0.4 GB of memory instead of 1.2 GB (5,075 tracks).
  - Beat grids are complete after roughly 50 seconds instead of 80. Until then an export to Rekordbox has to wait.
  - The track list appears about 0.7 seconds earlier. The start still takes several seconds: most of it is the program starting up.
  - Nothing looks different.
- **What can go wrong:** If Rekordbox changes something at the very moment the app starts, the app must notice and load again. A mistake there would show an old list until the next restart. A mistake in the beat grids could reach an export to Rekordbox. Both get their own tests.
- **Not included:** progress display and faster copying for USB sync. Both must first be measured with a real stick.
- **Your decision:** build it or not. Recommendation: build it.
- **Scope:** 6 files · 2 tasks · effort S–M · risk low to medium.
- **Rollback:** undo the change; no saved data is touched.
- **Mockup:** see `## Mockup` below.

## Mockup

No visible UI.

### Backend — concrete example
"After" numbers are targets from the Performance Budget, not measurements.
```text
Start with 5,075 tracks          today (measured)     after (target)
library loaded                   twice                once
beat grid passes                 2 x ~37 s            1 x ~40 s
beat grids complete after        81 s                 55 s or less
server memory at rest            1,183 MB             400 MB or less

Log at start, after:
  LIVE LOAD COMPLETE: 5075 tracks, 338 playlists
  Library already current (live), reload skipped
  Beatgrid loader done in 40.1s: scanned=5075 linked=... grids=30 MB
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

- Code: `app/live_database.py:74`, `:497`; `app/main.py:4807`; `app/anlz_safe.py:286`; `frontend/src/main.jsx:848`
- External docs: URLs in Findings
- Related research: `own-rekordbox-db-layer` (may replace the grid reader), `toast-notification-ux`, `library-artist-hub`
- Supersedes: none
- Superseded by: none
