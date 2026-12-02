---
slug: smart-playlists-rekordbox-format
title: Smart playlists stored exactly like Rekordbox — SmartList in master.db, static on the USB stick
owner: tb
created: 2026-12-02
last_updated: 2026-12-02
tags: []
related: []
supersedes: []
superseded_by: []
---

# Smart playlists stored exactly like Rekordbox — SmartList in master.db, static on the USB stick

> **Caveman+ style.** Fragments, bullets. Drop articles/filler/hedges. No prose paragraphs.
> Word caps are **soft** — recommendations, not hard blocks. Exceed when topic complexity demands; routines may flag excess length but never truncate facts.
> State = folder + filename prefix (not frontmatter). Lifecycle = audit trail. See `../README.md`.
> Routines advance this doc **autonomously** by state. **One** user gate: `approvalgate_` — read `## Approval Summary` + `## Mockup`, then `/approve` or `/reject`. After approval you test the finished branch locally and merge it yourself.
> Section ownership: each `> ↓ Stage X — <agent>: …` marker names the agent that fills the section. Don't write into a section before its stage.

## Lifecycle

- 2026-12-02 — `research/idea_` — created from template; Original Idea = user chat 2026-12-01 (verbatim)
- 2026-12-02 — `research/drafting_` — handed to Stage 1 (agent res-smartlists runs the research-draft routine interactively; remote routines dead)
- 2026-12-02 — `research/exploring_` — drafted (scout 24 refs + prior-art 7 docs + risk-surface 10 constraints + worker + verifier; verifier FAIL r1 → fixed → PASS r2), ready for explore

## Original Idea (verbatim — never edit)

<!--
Written ONCE by the user. 1–3 sentences, raw. NEVER edited after — not by routines, not by the user.
Every verifier (Stage 1 idea-check, Stage 2 research-check, Stage 3 plan-review, Stage 4 doc-sync) checks
its work against this block. It is the anchor against scope-creep and misreading.
-->

ich möchte sie genauso wie Recordbox sie speichert auch speichern. Da musst du dich vielleicht noch ein bisschen informieren. Also was ich zum Beispiel weiß, ist, dass auf USB-Sticks keine intelligenten Playlisten möglich sind. Also die werden ja dann da statisch exportiert. Deswegen weiß ich gar nicht, wie das vermerkt wird. Schau das dir vielleicht im Internet.

---

> ↓ Stage 1 — `drafting_`. `research-draft` fills Problem → Research Plan via 4 agents (Scout, Prior-Art, Risk-Surface, Worker). Verifier fills Idea Verification.

## Prior Art

- **Shipped (no archived doc):** PR #115 (`1b0b608`, `74a7c23`) — live evaluator reads Rekordbox rule codes (38/38 lists = independent count), app lists kept in RAM overlay, editing a Rekordbox list → 409. Gaps listed as registry todos (`docs/features/library.toml:104-108`) = this idea's ground.
- **Active research:** [exploring_soundcloud-collection-sync](exploring_soundcloud-collection-sync.md) reads RB smart lists for genre routing, writing rules = its non-goal (`:74`) → neighbour, no conflict. `own-rekordbox-db-layer` (`evaluated_`, branch `docs/research-own-rekordbox-db-layer` only) lists "no smart-list update" as rbox gap (6) + goal G3 → **dependency for the update path, not redundant** (it builds the layer, this doc the feature). [inprogress_library-artist-hub](../implement/inprogress_library-artist-hub.md) waves 4–5: rbox playlist create = USN +2, `masterPlaylists6.xml` ids hex, XML update skipped when file missing (`:271`, `:274`, `:294`) → reuse as facts. [inprogress_usb-onelibrary-track-limit](../implement/inprogress_usb-onelibrary-track-limit.md) → same USB writer, neighbour.
- **Registry:** `rbox-upgrade` (idea) → touches the same read path (see OQ8).
- **Neighbour:** [evaluated_metadata-genre-normalization](evaluated_metadata-genre-normalization.md) — genre rewrites change which tracks genre rules match; same case-sensitivity question (`:68`) as OQ9 → no conflict, cross-link.
- **Superseded / abandoned:** none.
- **External precedent:** Lexicon → Syndicate import flattens smartlists to static playlists, rules lost (`docs/reference/syndicate/library-export.md:45-46`); rbxport notes on Rekordbox's stick sync record (`docs/reference/rbxport/export.md:322`). Rekordbox / pyrekordbox / rbox / Deep Symmetry sources → Stage 2.

## Problem

App smart lists use an own format (field ids 1–15, operators 0–8: `app/smart_playlist_engine.py:13-35`), not Rekordbox's. Live mode keeps them only in RAM → after restart an empty normal playlist (`docs/features/library.toml:109`). Rekordbox intelligent lists are read-only in the app (409). USB export reads the live backend past the RAM overlay (`app/library_source.py:149-164`, `:225-229`) → app lists likely leave empty (OQ5).

## Goals / Non-goals

**Goals**
- G1 — Live mode: an app smart list is stored exactly like a Rekordbox intelligent list — `djmdPlaylist` row with `Attribute = 4` + `SmartList` XML in Rekordbox's grammar, matching `masterPlaylists6.xml` node, no `djmdSongPlaylist` rows. Survives a restart; Rekordbox shows and evaluates it.
- G2 — One rule model = Rekordbox's (PropertyName / Operator / ValueUnit / LogicalOperator). Every editor field + operator mapped; Rekordbox items the user's lists use (myTag, colour, …) editable; app-only items (Bitrate, …) resolved.
- G3 — Rekordbox intelligent lists open in the app editor with their rules and save back to `master.db` (derived from G1: same format → same object).
- G4 — USB: every smart list (Rekordbox-made + app-made) lands on the stick as a static playlist holding the tracks that match at export time, as Rekordbox does; a later sync refreshes it; no export path writes it empty.
- G5 — Documented answer to the idea's question: where and how Rekordbox records intelligent lists (`master.db`, `masterPlaylists6.xml`, rekordbox.xml, stick files).

**Non-goals**
- Building the own `master.db` write layer (→ `own-rekordbox-db-layer`); this doc only consumes it.
- Rule features Rekordbox lacks (nested AND/OR groups, new properties) — format fidelity first.
- Emulating Rekordbox's Sync Manager on the stick (`playlists3.sync`) — answered as fact (G5), not built.
- CDJ hardware tests — deferred by the user (2026-11-22).

## Constraints

- **Data shape — master.db:** intelligent list = `djmdPlaylist.Attribute 4` + `SmartList` TEXT (`.venv/.../rbox/_rbox.pyi:1390-1395`); app maps attribute 4 → Type `"4"` and keeps the raw XML (`app/live_database.py:523-571`). Library copy: 38 lists (`docs/features/library.toml:109`); rule strings copied into `tests/test_rekordbox_smart_list_rules.py:1-8`.
- **Data shape — playlist XML:** Rekordbox mirrors the tree in `masterPlaylists6.xml`; rbox skips that update silently when the file is not beside the db (`docs/research/implement/inprogress_library-artist-hub.md:274`); app checks before projections (`app/main.py:1820-1826`).
- **Data shape — USB:** export.pdb byte invariants fixed (`.claude/rules/coding-rules.md` "Pioneer USB export"); OneLibrary writer turns every non-folder into a plain playlist + links (`app/usb_one_library.py:2012-2063`).
- **Schicht-A pinning:** `rbox==0.1.7`, `pyrekordbox==0.1.7` (`requirements.txt:34-35`). rbox write API: `create_playlist_node(name, attribute, parent_id, seq, image_path, smart_list)` (`_rbox.pyi:2361-2371`); no playlist update method in the stub.
- **Concurrency:** facade `create_smart_playlist` / `update_smart_playlist` run under `db_lock` (`app/database.py:1719-1747`, `:1732-1733`); writes refused while Rekordbox runs (`app/main.py:6437-6445`) — create calls it (`:3681`), update does not (`:3695-3705`).
- **Security:** both smart routes behind `require_session` (`app/main.py:3679`, `:3695`); rule values are user text → XML-escaped, never SQL.
- **Perf / capacity:** evaluation = full scan per list, 5042 tracks; a 2579-track list answer needed light rows (`app/main.py:1323-1330`).
- **Legal (record only — user 2026-12-01: not a criterion now):** rbox GPL-3.0-only, pyrekordbox MIT, rbxport GPL-2.0-or-later → facts only, no code (`docs/reference/rbxport/export.md:8`).
- **Data safety:** agents may not read or copy `master.db` (permission deny `Read(**/master.db)`, `.claude/settings.json:141`); Rekordbox-side checks are owner-run on a copy.

## Dependencies

**None — uses existing stack only.** Create path = rbox 0.1.7 (installed). Update path either reuses rbox or waits for `own-rekordbox-db-layer` (its own dependency decision: `sqlcipher3`) — OQ8.

## Open Questions

1. How does Rekordbox store an intelligent list in `master.db` — row fields, XML grammar (root attributes, `Id` rule), every PropertyName, operator code, `ValueUnit`, value encoding (BPM, rating, dates, colour, My Tag)?
2. Does `masterPlaylists6.xml` hold the rules, or only a node with `Attribute="4"` — and must a new smart list add that node (yes/no)?
3. How does an intelligent list appear in Rekordbox's XML export (`rekordbox.xml`): Type `1` + tracks, Type `4`, or left out?
4. What does Rekordbox write to a USB stick for an intelligent list (export.pdb, exportLibrary.db, sync record) — static snapshot or rules; where is the "intelligent" origin recorded; when is it refreshed?
5. Where does the app diverge from Rekordbox today — per path: live Rekordbox lists, app lists (create / edit / evaluate / restart / duplicate), XML mode, USB OneLibrary + export.pdb, USB rekordbox.xml, sync diff?
6. Editor ↔ Rekordbox: which PropertyName / Operator / ValueUnit / value encoding per editor field, operator and unit; which app items have no Rekordbox twin; which items of the user's 38 lists does the editor lack?
7. Create: does rbox 0.1.7 `create_playlist_node(attribute=4, smart_list=xml)` give a Rekordbox-identical row + XML node + USN (yes/no) — and how is the XML `Id` set when rbox picks the ID inside the insert?
8. Update: delete + recreate via rbox vs own SQLCipher layer (`own-rekordbox-db-layer`) vs pyrekordbox ≥ 0.4 vs rbox 0.3.x — which keeps identity (ID, UUID, position, stick sync tick) and at what cost?
9. Evaluation: are the app evaluator's semantics (case-insensitive `is`, empty = 0, day/month units, key names) Rekordbox's own — yes/no per point — so the stick snapshot equals Rekordbox's?
10. XML (standalone) mode: keep the app's Type `4` extension with Rekordbox codes, or spec-only Type `1` + rules elsewhere?
11. Which guards must every smart-list write pass (db_lock, Rekordbox closed, `masterPlaylists6.xml` present, backup) — which are missing today?

## Research Plan

- Agent 1 (codebase + web): OQ1 + OQ2 — PR #115 dump of the 38 lists + `masterPlaylists6.xml` copy; pyrekordbox `smartlist.py`, rbox `smart_list.rs`, Rekordbox 7 manual.
- Agent 2 (codebase + web): OQ3 + OQ4 + OQ10 — Rekordbox XML spec, Deep Symmetry export analysis, rbxport notes, pyrekordbox OneLibrary model; app XML + USB writers.
- Agent 3 (codebase): OQ5 + OQ11 — every smart-list path in backend, frontend, USB; probes without `master.db`.
- Agent 4 (codebase + web): OQ6 + OQ9 — editor ↔ Rekordbox table; evaluator vs pyrekordbox / rbox semantics; PR #115 numbers.
- Agent 5 (codebase + web): OQ7 + OQ8 — rbox 0.1.7 + 0.3.2 source, `own-rekordbox-db-layer`, pyrekordbox write path.

## Idea Verification

### 2026-12-02 — FAIL (round 1)
- Intent: OK — G1 = "genauso wie Rekordbox speichern", G4 = "statisch exportiert", G5 = "wie das vermerkt wird"; G3 labelled derived (same format ⇒ same object). Defect: Problem says USB path "unclear" — state the code fact.
- Prior art: misses `evaluated_metadata-genre-normalization` (genre rewrites change what genre rules match; same case question as OQ9).
- Tractability: OK (11 OQs → 5 agents). Defect: data-safety constraint lacks `file:line`.

### 2026-12-02 — PASS (round 2)
- Intent: Problem now names the code fact (USB reads the live backend past the RAM overlay). G1–G5 trace to the idea's three asks; G3 kept as derived; Sync-Manager emulation stays a non-goal (idea asks how it is recorded, not to rebuild it).
- Prior art: genre-normalization added as neighbour; `own-rekordbox-db-layer` = dependency; no duplicate topic.
- Tractability: OQ1+2 → A1, 3+4+10 → A2, 5+11 → A3, 6+9 → A4, 7+8 → A5; each yes/no or X-vs-Y; none orphaned.

---

> ↓ Stage 2 — `exploring_` (autonomous; no user gate). On Idea-Verifier PASS, `research-draft` advances `drafting_` → `exploring_` directly. `research-explore` runs parallel tiered agents (codebase + web + synthesis per OQ), an Adversarial agent, a Citation-Quality verifier, and a Research-Verifier — one autonomous pass to `evaluated_`.

## Findings / Investigation

Stage 2 Synthesis-Agents (one per OQ). Dated subsections, append-only. ≤150 words each (soft). Never edit past entries — supersede.

### YYYY-MM-DD — <label>
- **Codebase:** … (`file:line` refs required)
- **Web:** … (cited URLs required)
- **Synthesis:** …
- **Confidence:** high / medium / low

## Adversarial Findings

Stage 2 Adversarial-Agent (phase 2). Devil's-advocate — what could go wrong, what assumptions are weak, what dependencies betray us. ≤120 words. Append-only.

### YYYY-MM-DD
- **Weak assumption:** …
- **Failure mode:** …
- **Counter-example:** …

If none survive scrutiny: **"No surviving objections — proceed with caution flags above."**

## Citation Quality

Stage 2 Citation-Verifier (phase 2). Checks every `file:line` ref + URL in `## Findings` exists + says what the Finding claims. PASS / FAIL list. ≤80 words.

### YYYY-MM-DD — <PASS|FAIL>
- PASS: Findings 1, 2, 4 — citations verified
- FAIL: Finding 3 — `app/main.py:123` no such symbol, replace or remove

---

> ↓ Stage 2 phase 2 (autonomous; no user gate) — `research-explore` deepens findings, runs Adversarial + Citation verifiers, then the Research-Verifier gates the whole body before Options-Synthesis advances the doc to `evaluated_`.

## Research Verification

Stage 2 wave-2 verifier over whole research body. ≤120 words. PASS → `evaluated_`; gaps → more Findings.

### YYYY-MM-DD — <PASS|GAPS>
- Coverage of Open Questions: …
- Internal consistency: …
- Citation quality (cross-ref `## Citation Quality`): …
- Adversarial concerns addressed: …

## Options Considered

Stage 2 Synthesis-Agent (phase 2 PASS). Per option: sketch ≤5 bullets, pros, cons, S/M/L/XL, risk, prior-art match.

### Option A — <name>
- Sketch:
- Pros:
- Cons:
- Effort:
- Risk:
- Prior-art match: <slug or "novel">

### Option B — <name>
- Sketch:
- Pros:
- Cons:
- Effort:
- Risk:
- Prior-art match: <slug or "novel">

## Recommendation

Stage 2 Synthesis-Agent (phase 2 PASS). ≤120 words. Which option + what blocks commit + which OQ each Finding answers.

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
