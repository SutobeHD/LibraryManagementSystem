---
slug: own-rekordbox-db-layer
title: Own Rekordbox DB layer — replace rbox with in-house master.db + OneLibrary code
owner: tb
created: 2026-12-02
last_updated: 2026-12-02
tags: [rekordbox, master-db, onelibrary, sqlcipher, dependencies, rbox]
related: [usb-onelibrary-track-limit, library-artist-hub, db-write-lock-retrofit, soundcloud-collection-sync, library-format-converter]
supersedes: []
superseded_by: []
---

# Own Rekordbox DB layer — replace rbox with in-house master.db + OneLibrary code

> **Caveman+ style.** Fragments, bullets. Drop articles/filler/hedges. No prose paragraphs.
> Word caps are **soft** — recommendations, not hard blocks. Exceed when topic complexity demands; routines may flag excess length but never truncate facts.
> State = folder + filename prefix (not frontmatter). Lifecycle = audit trail. See `../README.md`.
> Routines advance this doc **autonomously** by state. **One** user gate: `approvalgate_` — read `## Approval Summary` + `## Mockup`, then `/approve` or `/reject`. After approval you test the finished branch locally and merge it yourself.
> Section ownership: each `> ↓ Stage X — <agent>: …` marker names the agent that fills the section. Don't write into a section before its stage.

## Lifecycle

- 2026-12-02 — `research/idea_` — created from template; Original Idea = user chat 2026-12-01 (verbatim)
- 2026-12-02 — `research/drafting_` — handed to Stage 1 (agent res-owndb runs the research-draft routine interactively; remote routines dead)
- 2026-12-02 — `research/exploring_` — drafted (scout+prior-art+risk-surface+worker+verifier; verifier FAIL r1 → fixed → PASS r2), ready for explore

## Original Idea (verbatim — never edit)

<!--
Written ONCE by the user. 1–3 sentences, raw. NEVER edited after — not by routines, not by the user.
Every verifier (Stage 1 idea-check, Stage 2 research-check, Stage 3 plan-review, Stage 4 doc-sync) checks
its work against this block. It is the anchor against scope-creep and misreading.
-->

Wenn wir jetzt von Thema so Abhängigkeiten reden, wie zum Beispiel Airbox, kannst du nicht sowas komplett selber auch für uns schreiben? Dass wir gar nicht von Airbox abhängig sind, sondern das eben auch komplett selber weiterentwickeln können, wenn wir wollen. Quasi, du könntest dafür ein neues Git dann aufmachen, aber musst du nicht.

---

> ↓ Stage 1 — `drafting_`. `research-draft` fills Problem → Research Plan via 4 agents (Scout, Prior-Art, Risk-Surface, Worker). Verifier fills Idea Verification.

## Prior Art

- **Shipped:** no archived doc on the DB layer. Shipped-in-code workarounds around rbox: [inprogress_usb-onelibrary-track-limit](../implement/inprogress_usb-onelibrary-track-limit.md) (merged PR #88) grows the 16-slot template; its Option B "build `exportLibrary.db` from schema (rbxport way)" was named the long-term target (`:78-83`, `:96`) → **absorbed here** (OQ6).
- **Active research:** [inprogress_library-artist-hub](../implement/inprogress_library-artist-hub.md) waves 4+5 (`:266-300`) = rbox Rust-source audit + empirical master.db write table (USN +2 per playlist create, `set_*_id` no bump, `delete_artist` nulls FKs) → reuse as test oracle. [exploring_db-write-lock-retrofit](../research/exploring_db-write-lock-retrofit.md) → own layer keeps `db_lock`; shares `app/database.py`. [exploring_soundcloud-collection-sync](../research/exploring_soundcloud-collection-sync.md) OQ7 needs MyTag writes rbox lacks → dependent. [evaluated_library-format-converter](../research/evaluated_library-format-converter.md) path write via rbox `update_content` → dependent.
- **Registry:** `rbox-upgrade` (0.1.7 → 0.3.x bump, idea) = same dependency, opposite direction → **overlap — if this doc is approved, `rbox-upgrade` becomes redundant (review → `dropped`)**. `pyrekordbox-upgrade` (PR #26), `phrase-db-writer` (pyrekordbox write spike, unwired), `anlz-parser-simplify` → neighbours.
- **Superseded / abandoned:** none.
- **External precedent:** pyrekordbox (MIT, Python/SQLAlchemy, write support, 0.5.0 2026-10-14), rbox (GPL-3.0-only, Rust/PyO3, 0.3.2 2026-11-28), rekord-ripper (Rust crate, USN read/write), go-rekordbox (MIT, Go, schema 6000), rbxport (exportLibrary.db from schema; facts in `docs/reference/rbxport/export.md`), Deep Symmetry crate-digger (Java, export.pdb/ANLZ only — not master.db). URLs in `## Findings`.

## Problem

"Airbox" (voice input) = `rbox`. Every `master.db` + stick-DB access runs through rbox 0.1.7: third-party, one maintainer, compiled wheel, GPL-3.0-only. App calls 32 of 145 `MasterDb` methods (11 modules) + 42 `OneLibrary` methods (4 modules). Gaps force workarounds (template DB, half-row trick, process quarantine, WAL hack) and block features (live delete, MyTag/cue/smart-list writes). We cannot fix it ourselves.

## Goals / Non-goals

**Goals**
- G1 — own code reads + writes Rekordbox `master.db` (RB 6.x + 7.x, SQLCipher): every operation the app does today.
- G2 — own writer for stick `exportLibrary.db` (OneLibrary), built from schema: no template, no slot cap, no WAL hack.
- G3 — layer supports what rbox cannot: content delete, MyTag write, cue write, smart-list update, history rows, play count.
- G4 — Rekordbox-correct bookkeeping: USN, `updated_at`, IDs/UUIDs, `masterPlaylists6.xml`.
- G5 — proof harness: parity vs today + "Rekordbox opens the library without repair".
- G6 — `rbox` leaves `requirements.txt`; layer is ours to develop further (repo vs package decided, OQ10).

**Non-goals**
- ANLZ read/write (own `anlz_writer.py` + pyrekordbox reader; `anlz-parser-simplify`), `export.pdb` (own `usb_pdb.py`), MySetting files — not rbox-bound today.
- pyrekordbox replacement: MIT pure Python, used for ANLZ + MySetting only, forkable any time → separate idea if wanted.
- New UI on top of the unlocked writes (live track delete, MyTag editor, smart-list editor) — own features after the layer lands.
- Rekordbox Cloud Library Sync logic; creating `master.db` from nothing (standalone) — follow-up.
- Changing facade/route contracts (`RekordboxDB`, `/api/*`).

## Constraints

- **Stack boundary:** HTTP / orchestration / DB → Python (`.claude/rules/coding-rules.md:22`). Backend sidecar owns `master.db`.
- **SQL hygiene:** parameterised only; interpolated identifiers checked against a hardcoded allowlist (`coding-rules.md:37`). Type hints + mypy clean for new code.
- **Concurrency:** every `master.db` writer under `_db_write_lock` / `db_lock()` (`app/database.py:26`, `:80`); facade auto-wraps mutators via `_serialised` (`:97`, `:1747`). Live backend opens one rbox handle per thread (`app/live_database.py:51-57`).
- **Data shape — master.db:** SQLCipher 4, one constant key for all installs (pyrekordbox format doc). Playlist tree mirrored in `masterPlaylists6.xml`; missing XML node → playlist gone after RB restart (`app/artist_store/projection.py:18-21`, `app/main.py:1820-1826`). USN counter `agentRegistry.localUpdateCount` (`scripts/validate_real_world.py:98`).
- **Data shape — exportLibrary.db:** SQLCipher 4, own constant key; journal must end `DELETE` / no `-wal` or RB flags the stick corrupted (`app/usb_one_library.py:1224-1236`, `docs/reference/rbxport/export.md:205-208`). export.pdb byte invariants untouched (`coding-rules.md` "Pioneer USB export").
- **Write guard:** writes refused while Rekordbox runs; today via `rbox.is_rekordbox_running()` (`app/main.py:6424-6434`, `app/artist_store/merge.py:253`, `app/phrase_db_writer.py:99`); psutil twin exists (`app/services.py:152-163`).
- **Schicht-A pinning:** `rbox==0.1.7`, `pyrekordbox==0.1.7` (`requirements.txt:34-35`); `sqlalchemy==2.0.49` (`:24`) already clashes with pyrekordbox 0.1.7's `sqlalchemy~=1.4.0` (its dist-info METADATA); `psutil==5.9.8` (`:21`). No SQLCipher binding in `.venv` (`inprogress_usb-onelibrary-track-limit.md:68`). New dep = user decision (`.claude/rules/agentic-mode.md` "Confirm first").
- **CI:** Linux; installs `requirements.txt` minus madmom/essentia/pyrekordbox (`.github/workflows/ci.yml:41-43`). Rekordbox itself cannot run there.
- **Perf / capacity:** library 4719 tracks (`app/anlz_safe.py:146-152`); full content read today one batch; layer must not be slower than rbox on load.
- **Legal (record only — user 2026-12-01: not a criterion now):** rbox GPL-3.0-only (`.venv/.../rbox/__init__.py:3`), app MIT (`package.json:27`, `docs/reference/rbxport/README.md:5`), pyrekordbox MIT. Key = published constant in several OSS projects.
- **Data safety:** tests never touch the real library; copies only. Agents may not copy `master.db` (permission-blocked 2026-12-02) → Rekordbox-side checks are owner-run.

## Dependencies

| Dep | Kind | Version | License | Schicht-A audit needed? | Why |
|---|---|---|---|---|---|
| `sqlcipher3` (candidate A) | py, native wheel | 0.6.5 (2026-11-05) | Zlib | yes — **user decision** | DB-API binding with statically linked SQLCipher; cp311 win_amd64 + manylinux wheels |
| `sqlcipher3-wheels` (candidate B) | py, native wheel | 0.5.7 (2026-01-07) | Zlib | yes — **user decision** | fork of the above; what pyrekordbox ≥ 0.4 depends on; same import name `sqlcipher3` → never install both |
| `apsw-sqlite3mc` (candidate C) | py, native wheel | 3.54.1.0 (2026-11-16) | OSI (zlib-style, verify) | yes — **user decision** | SQLite3MultipleCiphers with SQLCipher-4 scheme; APSW API, not DB-API |
| `rbox` | py | 0.1.7 → removed | GPL-3.0-only | no (removal) | leaves `requirements.txt` in the last task |
| `pyrekordbox` | py | 0.1.7 (unchanged) | MIT | no | stays for ANLZ reader + MySetting structs |

Exactly one binding gets picked (OQ8). No cargo / npm dep.

## Open Questions

1. Which rbox APIs (MasterDb / OneLibrary / Anlz / helpers) does the app call, from which modules — exact parity surface?
2. Which rbox bugs + gaps cost workarounds or block features — list with cost; fixed upstream in 0.3.x?
3. Do a plain SQLCipher-4 binding + the known constant key open and write `master.db` of RB 6.x and 7.x — yes/no; which pragmas; key source (own constant vs pyrekordbox vs env override)?
4. Which write invariants must own code keep — USN / `agentRegistry`, `rb_local_usn`, `updated_at` format, ID + UUID generation, `djmdContent` insert fields, `masterPlaylists6.xml`, `djmdProperty.DBVersion`?
5. How does Rekordbox react to foreign writes (while running, missing XML node, missing USN bump, deleted rows) — what is documented vs must be measured on the owner machine?
6. Stick `exportLibrary.db`: own writer from schema vs keep mutating the template — DDL + seed-row source, key, journal mode?
7. Layer language: Python vs Rust?
8. SQLCipher binding for Windows py3.11 + Linux CI + PyInstaller: `sqlcipher3` vs `sqlcipher3-wheels` vs `apsw-sqlite3mc` vs own AES?
9. Test strategy: how to prove parity and "Rekordbox opens without repair" with no Rekordbox in CI?
10. Separate git repo vs in-repo package?
11. Migration off rbox: order, effort, risk, rollback per step?
12. Prior-art reuse: what to take from pyrekordbox (MIT), rbox (GPL), rekord-ripper, go-rekordbox, rbxport, Deep Symmetry — facts or code? Is adopting pyrekordbox 0.5 cheaper than own code?

## Research Plan

- Agent 1 (codebase + web): OQ1 + OQ2 — rbox call census, gap ledger from registry todos + workaround code, rbox master source: gaps still open?
- Agent 2 (codebase + web): OQ3 + OQ8 — SQLCipher params + key provenance (pyrekordbox / rbox / rekord-ripper), binding wheels on PyPI, PyInstaller fit.
- Agent 3 (codebase + web): OQ4 + OQ5 — bookkeeping rules from pyrekordbox + rbox source and our wave-5 numbers; Rekordbox reaction evidence (issues, vendor notes).
- Agent 4 (codebase + web): OQ6 — template + `build_template.py`, rbxport facts, pyrekordbox OneLibrary models + key.
- Agent 5 (codebase + web): OQ7 + OQ10 + OQ11 — stack rules, facade seams, migration order + effort.
- Agent 6 (codebase + web): OQ9 + OQ12 — existing validators (`scripts/validate_real_world.py`), prior-art reuse, licence record, pyrekordbox-adoption comparison.

## Idea Verification

### 2026-12-02 — FAIL (round 1)
- Intent: core matches (own code instead of rbox, develop further, repo optional → OQ10). Defect: Problem said "55 of 145 MasterDb methods" — name-match also counted OneLibrary calls + docstring hits → parity surface overstated, Stage 2 effort mis-sized.
- Prior art: OK. Tractability: OK (12 OQs → 6 agents, none orphaned).

### 2026-12-02 — PASS (round 2)
- Intent: Problem re-counted on rbox handles only (32 MasterDb / 42 OneLibrary methods). Goals G1–G6 map to the idea's two asks (no rbox dependency, own further development); G3 limited to layer capability, UI work excluded; pyrekordbox scoped out with reason.
- Prior art: `rbox-upgrade` overlap flagged; usb-onelibrary Option B absorbed; artist-hub waves reused as oracle.
- Tractability: OQ1-2 → A1, 3+8 → A2, 4+5 → A3, 6 → A4, 7+10+11 → A5, 9+12 → A6. Each OQ yes/no or X-vs-Y.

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
