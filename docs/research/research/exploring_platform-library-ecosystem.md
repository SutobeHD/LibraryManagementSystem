---
slug: platform-library-ecosystem
title: LMS ecosystem — open library format + app family (manager, DJ, player, mobile streaming, OSS streaming DJ)
owner: tb
created: 2026-12-01
last_updated: 2026-12-02
tags: []
related: []
supersedes: []
superseded_by: []
---

# LMS ecosystem — open library format + app family (manager, DJ, player, mobile streaming, OSS streaming DJ)

> **Caveman+ style.** Fragments, bullets. Drop articles/filler/hedges. No prose paragraphs.
> Word caps are **soft** — recommendations, not hard blocks. Exceed when topic complexity demands; routines may flag excess length but never truncate facts.
> State = folder + filename prefix (not frontmatter). Lifecycle = audit trail. See `../README.md`.
> Routines advance this doc **autonomously** by state. **One** user gate: `approvalgate_` — read `## Approval Summary` + `## Mockup`, then `/approve` or `/reject`. After approval you test the finished branch locally and merge it yourself.
> Section ownership: each `> ↓ Stage X — <agent>: …` marker names the agent that fills the section. Don't write into a section before its stage.

## Lifecycle

- 2026-12-01 — `research/idea_` — created from template; Original Idea = user chat message verbatim
- 2026-12-01 — `research/idea_` — user clarification 1 (multi-device model) recorded in `## Goals / Non-goals`; planning interactive with user
- 2026-12-01 — `research/idea_` — user clarification 2 (editing on phone) recorded in `## Goals / Non-goals`
- 2026-12-01 — `research/idea_` — user clarification 3 (remote reach later, offline audio at reduced quality) recorded in `## Goals / Non-goals`
- 2026-12-02 — `research/drafting_` — user said "continue" with 5 decisions still open; Stage 1 drafted interactively (scout + prior-art + risk-surface agents, worker = interactive agent with chat context), open decisions carried as OQs with working defaults
- 2026-12-02 — `research/exploring_` — drafted (scout+prior-art+risk-surface+worker+verifier), Idea-Verifier PASS round 1 (nits applied), ready for explore; 22 OQs (8 user decisions with defaults), 7-agent plan
- 2026-12-02 — `research/exploring_` — Prior Art amended: 2 parallel branches (own-rekordbox-db-layer, library-duplicate-fingerprint) surfaced by feature-map session digest

## Original Idea (verbatim — never edit)

<!--
Written ONCE by the user. 1–3 sentences, raw. NEVER edited after — not by routines, not by the user.
Every verifier (Stage 1 idea-check, Stage 2 research-check, Stage 3 plan-review, Stage 4 doc-sync) checks
its work against this block. It is the anchor against scope-creep and misreading.
-->

Yo plane mit mir ein Eco System Um das lms Rum. Es soll ein libary system geben aka ein libary Format welches von einer Reihe an Apps genutzt werden kann. Da denke ich an Apps wie einen libarymanager, dann eine DJ App, dann eine normale Player libary App, mobile streaming, Open source streaming DJ app

---

> ↓ Stage 1 — `drafting_`. `research-draft` fills Problem → Research Plan via 4 agents (Scout, Prior-Art, Risk-Surface, Worker). Verifier fills Idea Verification.

## Prior Art

- **Active research — CONFLICT:** [exploring_mobile-companion-ranking-app](exploring_mobile-companion-ranking-app.md) — PWA thin client, hard-online, needs running main app (Problem L37); non-goals exclude audio, offline sync, multi-writer (L52-58); OQ8 LWW (L99). Contradicts phone-as-writer-peer. Reusable: QR pairing (OQ4 L95), Tailscale Funnel off-LAN (L94), Capacitor M2 (L584).
- **Active research — CONFLICT:** [inprogress_security-mobile-paired-tokens-phase2](../implement/inprogress_security-mobile-paired-tokens-phase2.md) — server-issued bearer tokens, hashed in `auth.db`; T1-T3 shipped, T4-T7 open (L335-342). Trust one-way desktop→phone vs. mutual peer keys. Lessons: hash at rest, revoke by flag (L153), throttle `last_seen` (L226).
- **Shipped — CONFLICT:** [implemented_security-api-auth-hardening](../archived/implemented_security-api-auth-hardening_2026-05-17.md) — "single human, single host", loopback default (L58, L63); mTLS rejected as overkill (L301-303). P2P transport reopens threat model.
- **Shipped — OVERLAP:** [implemented_security-cors-allow-credentials-tightening](../archived/implemented_security-cors-allow-credentials-tightening_2026-05-18.md) — bearer-only, no auth cookies (L77). Binds any new HTTP surface.
- **Active research — OVERLAP:** [exploring_db-write-lock-retrofit](exploring_db-write-lock-retrofit.md) — rbox panics on concurrent writes, hand-kept writer lists drift (L35-41). Sync-apply into `master.db` needs one proven writer.
- **Active research — OVERLAP:** [evaluated_library-format-converter](evaluated_library-format-converter.md) — AAC priming 2112 samples ≈ 48 ms (L143), tolerance ≤2 samples (L171), one fixture only (L216). Direct input for transcode cue alignment.
- **Active research — OVERLAP (same direction):** [exploring_linux-dj-workflow](exploring_linux-dj-workflow.md) — product promise "no Rekordbox, local-first" (L30). Same direction as own-format-as-truth.
- **Active research — ORTHOGONAL (perf input):** [drafting_performance-overhaul](drafting_performance-overhaul.md) — unpaginated 78 MB track list; sizes first full sync.
- **In progress — OVERLAP:** [inprogress_usb-onelibrary-track-limit](../implement/inprogress_usb-onelibrary-track-limit.md) — OneLibrary built rbxport-style; may retire the rbox template quirk cited in Constraints. OneLibrary stays export target.
- **In progress — OVERLAP:** [inprogress_external-track-match-unified-module](../implement/inprogress_external-track-match-unified-module.md) — shared fingerprint/matching module (`app/external_track_match.py`); input for OQ10 track identity.
- **Parallel branch — OVERLAP:** `evaluated_own-rekordbox-db-layer` (branch `docs/research-own-rekordbox-db-layer`, 2026-12-02, not on `main`) — own reader/writer for `master.db` + OneLibrary replacing rbox (GPL-3.0-only, 0.1.7). Recommendation Option A, XL. Becomes the Rekordbox/OneLibrary adapter if OQ1 = replace; makes OQ15 bidirectional sync feasible without rbox quirks. Records user 2026-12-01: licence not a criterion now (input for OQ2).
- **Parallel branch — OVERLAP:** `inprogress_library-duplicate-fingerprint` (branch `feat/duplicate-finder-fingerprint`, 2026-12-02) — transcoding-robust duplicate fingerprint + cached scan. Input for OQ10 identity and for linking transcodes (OQ18) to originals.
- **Feature map — CONFLICT:** `standalone-library-mode` (`docs/features/rekordbox.toml`) — `save_xml` drops PlayCount/Year/… → XML mode unfit as lossless interchange truth. `docker-deploy` (`docs/features/platform.toml`) binds 127.0.0.1, HANDOVER says delete — ORTHOGONAL until sync node.
- **External precedent:** rbxport `docs/reference/rbxport/export.md` (facts only, GPL) — file revisions + BLAKE3 (§7.2), stable IDs + keep other writers' rows (§7.4), journal publish (§7.7), Rekordbox never merges device edits back (§6). Syndicate `docs/reference/syndicate/library-export.md` — SQLite + per-track sidecar (§4), restore replaces not merges (§5). OneLibrary (AlphaTheta + Algoriddim + NI, 2025) = cross-vendor device format, vendor-controlled — export target. Engine Library via libdjinterop (LGPL, beta). Mixxx (GPL, SQLite library). OpenSubsonic (open streaming API, many clients). iroh 1.x (P2P QUIC, relay fallback). Name collision: "LMS" = Lightweight Music Server (epoupon/lms).

## Problem

- No own library format. Truth = Rekordbox `master.db` (live) or `rekordbox.xml` (standalone) + ~10 scattered sidecar stores. Track ID = Rekordbox content ID.
- → Every future app (DJ, player, mobile, OSS DJ) would depend on Rekordbox + one PC. No multi-device, no backup, no phone editing.
- Cost of not doing: ecosystem impossible; LMS stays a Rekordbox satellite.

## Goals / Non-goals

**Goals**
- One library format, shared by an app family: library manager (LMS), DJ app, player app, mobile streaming, OSS streaming DJ app (Original Idea).
- Multi-device via installed app instances — every install = peer with own replica. Which apps: open. Plain minimal client must suffice as peer (user 2026-12-01).
- Purpose of multi-device: (a) backups on several devices, (b) sync between devices (user 2026-12-01).
- Editing on phone too (user 2026-12-01) — every peer is a writer; multi-writer conflict handling mandatory, no "only PC edits" shortcut.
- Reachable on the road eventually (user 2026-12-01) — home LAN first, remote = later phase; protocol must treat remote as just another transport.
- Phone holds audio offline, not always in full original quality (user 2026-12-01) — per-device/playlist quality profiles, transcodes tied to original track identity.
- No central server, no cloud (project principle: local-first). Streaming = optional peer capability, not the sync backbone.

**Non-goals**
- Live SQLite file shared via file-sync tools (Syncthing/Dropbox) — corruption/conflict risk; sync must go through format-aware protocol.
- Replacing OneLibrary — stays USB export target, not master format.
- Cloud storage / accounts / subscription (`CLAUDE.md:25`).
- Building any app in this doc — scope = format, sync model, architecture, phasing. Apps get own docs.
- Streaming-service integration (Beatport/Tidal/SC streaming) — unless OQ6 decides otherwise.

## Constraints

- **Local-first:** no cloud, no subscription (`CLAUDE.md:25`). Public third-party relays at most opt-in; default LAN-only or self-hosted relay.
- **Stack boundary:** DB/HTTP → Python, realtime DSP → Rust (`.claude/rules/coding-rules.md:21-24`). Rust core SDK owning the DB = explicit rule exception (OQ8). Sidecar = bundled Python (`CLAUDE.md:36`) → inference: no Python sidecar on iOS/Android, phone needs non-Python core.
- **Schicht-A pinning:** Python exact `==` (`coding-rules.md:7`); 26 pinned incl. `rbox==0.1.7`, `pyrekordbox==0.1.7` (`requirements.txt:34-35`). Rust: `Cargo.lock` committed (`coding-rules.md:9`); `tokio` present (`src-tauri/Cargo.toml:18`); no `rusqlite`/`sqlx`/`pyo3`/`iroh`. New deps → slopsquatting check (`docs/SECURITY.md:47`) + `cargo audit` (`SECURITY.md:21`).
- **master.db writes:** `_db_write_lock` RLock (`app/database.py:26`) + `db_lock()` (`database.py:80`) around every rbox write (`coding-rules.md:28`). Rekordbox adapter applying synced ops falls under it.
- **rbox 0.1.7 quirks:** `OneLibrary.create`/`create_content` broken → template DB (`app/usb_one_library.py:794,812-815`); `unwrap()` panics kill process (`app/anlz_safe.py:6-16`) → `SafeAnlzParser` pool `max_workers=1` (`anlz_safe.py:323,346`).
- **Track identity today:** `str(item.id)` = master.db content ID (`app/live_database.py:268`); analysis cache keyed md5(path) / md5(first+last MB) (`app/analysis_cache.py:170,424`); `fingerprint_pcm_md5` = 30 s decoded-PCM dup fingerprint, not identity (`app/audio_analyzer.py:63`); Chromaprint via `fpcalc` (`app/external_track_match.py:99`); Rust fingerprint (`src-tauri/src/audio/fingerprint.rs:324`). No tag-independent full-audio hash exists.
- **Scattered stores:** `artists.db` + `auth.db` in user-data dir (`app/artist_store/schema.py:40-41`, `app/auth_db.py:40-53`); `./music/variants.db` (`app/variant_detector.py:55`); `./music/download_registry.db` (`app/download_registry.py:41`); `~/.cache/rb_editor_pro/popularity/popularity.sqlite` (`app/popularity_engine.py:37-38`); `app_data/track_vectors.db` (`app/db_taste.py:42-44`); analysis cache (`app/analysis_cache.py:81,314`); ANLZ sidecar (`app/anlz_sidecar.py:30-39`); cue/beatgrid override JSON (`app/database.py:1634,1639`). Migration must fold or map these.
- **Path sandbox:** `validate_audio_path` + `ALLOWED_AUDIO_ROOTS` (`app/main.py:266-304`); extension allowlist lacks `.opus`/`.aac` (`main.py:253-263`). Blob store + transcodes need allowlisted roots/extensions.
- **Auth:** bearer header only, never logged, no cookie auth (`app/auth.py:14-19,116-140`, `coding-rules.md:15-17`); paired device tokens sha256-hashed (`app/auth_db.py:61`); CORS `allow_credentials=False`, localhost allowlist (`main.py:322-337`). OpenSubsonic `t`/`s`/`u` query-string auth clashes with header-only rule (`SECURITY.md:153`).
- **Network exposure:** sidecar binds `127.0.0.1` only (`main.py:8472`, `SECURITY.md:127`); stream routes have no `require_session` (`main.py:971,3279`; `SECURITY.md:161`); IP allowlist / rate limit / mTLS deferred (`SECURITY.md:176-185`). Peer transport = new attack surface.
- **USB export:** adapters keep PDB/ANLZ byte invariants, `tests/test_pdb_structure.py` green (`coding-rules.md:64-77`).
- **Legal:** rbxport GPL-2.0-or-later vs our MIT → facts only (`docs/reference/rbxport/README.md:5`). Mixxx GPL → adapter/process boundary only. Open-source scope = user decision (OQ2).
- **Perf:** unpaginated track list 78 MB (performance-overhaul) → first full sync + op-log growth must be budgeted.

## Dependencies

| Dep | Kind | Version | License | Schicht-A audit needed? | Why |
|---|---|---|---|---|---|
| iroh | cargo | 1.x (1.0.3 latest seen) | MIT/Apache-2.0 (verify) | yes — high | P2P QUIC, hole punching, relay fallback; large network tree (quinn, rustls, DNS); network-exposed |
| iroh-blobs | cargo | 0.x, locked to iroh | MIT/Apache-2.0 (verify) | yes — high | BLAKE3 content-addressed audio/blob transfer, resumable |
| rusqlite (bundled) | cargo | latest stable | MIT + SQLite PD | yes — low | Rust core reads/writes `library.db` |
| pyo3 + maturin | cargo + pip | latest stable | MIT/Apache-2.0 | yes — med | Python sidecar calls Rust core; wheel per platform; PyInstaller change (rbox already PyO3) |
| uniffi | cargo | latest stable | MPL-2.0 | yes — med | Kotlin/Swift bindings if native mobile instead of Tauri mobile |
| Tauri 2 mobile targets | toolchain | Tauri 2.x | MIT/Apache-2.0 | yes — high | iOS/Android build (NDK/Xcode), new capabilities, no Python sidecar on phone |
| Opus/AAC encoder | system ffmpeg (exists) or libopus crate | — | LGPL/GPL (ffmpeg) / BSD-3 (libopus) | yes — med | Transcodes; desktop ffmpeg suffices if phone never encodes |
| mdns-sd | cargo | latest stable | MIT/Apache-2.0 | yes — low | LAN discovery; may be redundant with iroh local discovery |
| Automerge (alternative) | cargo | 0.x/1.x | MIT | yes — med | Only if OQ10 picks CRDT library over own op-log |

## Open Questions

User decisions (working default in brackets — research proceeds on default, user may overturn):

1. Source of truth: own format replaces `master.db` (Rekordbox = import/export adapter) vs. overlay on top of `master.db`? [replace]
2. Open-source scope: spec + SDK only vs. everything vs. spec + OSS DJ app? [spec + SDK permissive (MIT/Apache-2.0); apps decided per app]
3. Phone edit scope v1: metadata/tags/playlists/ratings only vs. also cues/beatgrid? [metadata first; format carries cues/grid from day 1]
4. Mobile-companion PWA: keep as stopgap vs. fold into phone peer app? [fold — PWA cannot be a peer; reuse QR pairing + ranking UX]
5. Timing: spec work before 1.0 vs. after? [research now, docs-only; roadmap stays `later` until user moves it]
6. OSS DJ app "streaming": from own peers vs. from streaming services? [own peers]
7. DJ apps: two separate apps (desktop DJ + OSS streaming DJ, per Original Idea) vs. merged into one? Own build vs. Mixxx adapter? [two apps sharing one engine/core; evaluate Mixxx adapter for the OSS one]
8. Stack-boundary exception: Rust core owns `library.db` (rule says DB → Python) — accept? [accept for the format core; Python keeps HTTP/orchestration]

Technical:

9. Container: single SQLite + content-addressed blob dir (`*.lmslib/`) vs. SQLite-only (blobs inline)?
10. Track identity: UUID + audio-payload hash — full-decode PCM hash vs. container-frame hash (tags excluded)? Pick the one ≤1 s/track on 10k library and stable across tag edits.
11. Sync engine: own op-log (HLC, field-LWW, set/list CRDT, tombstones) vs. Automerge vs. cr-sqlite?
12. Transport: iroh 1.x vs. Syncthing BEP vs. plain HTTPS + mDNS?
13. Remote relay: self-hosted vs. opt-in public iroh relays vs. Tailscale — which satisfies local-first?
14. Core SDK language: Rust (PyO3 sidecar, Tauri 2 mobile / uniffi) vs. Python reference + per-app reimplementation?
15. Rekordbox adapter: continuous bidirectional `master.db` sync under `_db_write_lock` vs. explicit import/export only?
16. Device trust: extend `auth_db`/`pairing_store` with mutual peer keypairs vs. new key store? Revocation: propagate as signed op in the log (yes/no)?
17. Backup retention defaults: op-log ≥ 90 days + audio trash 30 days on backup node — sufficient vs. needs snapshots on top (yes/no)?
18. Transcodes: AAC vs. Opus as phone default (must play natively on iOS + Android); encoder delay stored per transcode — cue/grid compensation within ≤2 samples (yes/no)?
19. OpenSubsonic: accept query-string auth (API-key extension, LAN-only) vs. own API only?
20. Migration: map master.db content IDs + fold ~10 sidecar stores into bundle losslessly — feasible in one pass (yes/no)?
21. Vendor adapters v1: which of OneLibrary / legacy PDB / Rekordbox XML / Engine / Traktor NML / M3U?
22. Perf budget: first full sync of 50k-track metadata ≤ 5 min on LAN + op-log ≤ 100 MB/year on phone — achievable (yes/no)?

## Research Plan

- Agent A — format + identity + migration (OQ 9, 10, 20): codebase = sidecar stores, fingerprint code, ID usage, `external_track_match`; web = Engine/Mixxx/OneLibrary schemas, rbxport/Syndicate facts, audio-payload hashing.
- Agent B — sync engine + backup + perf (OQ 11, 17, 22): codebase = `usb-playcount-sync`, `db_lock`; web = Automerge, cr-sqlite status, HLC/op-log designs.
- Agent C — transport + trust + remote + exposure (OQ 12, 13, 16, 19): codebase = `auth.py`, `auth_db.py`, `pairing_store.py`, `SECURITY.md`; web = iroh 1.x + self-hosted relay, Syncthing BEP, OpenSubsonic auth.
- Agent D — core SDK + platforms (OQ 3, 4, 8, 14): codebase = `src-tauri/`, `backend.spec`; web = Tauri 2 mobile maturity, uniffi, PyO3 packaging.
- Agent E — Rekordbox/vendor adapters (OQ 1, 15, 21): codebase = `library_source.py`, `live_database.py`, `usb_one_library.py`; web = OneLibrary partner status, libdjinterop.
- Agent F — transcodes (OQ 18): codebase = `library_format_swap.py`, `playable_audio.py`, priming findings; web = Opus/AAC iOS/Android, encoder-delay metadata.
- Agent G — user decision briefs (OQ 2, 5, 6, 7): license compat (MIT core vs. GPL Mixxx), Mixxx adapter feasibility; one-page pro/con each.

## Idea Verification

### 2026-12-02 — PASS
- Intent: all 5 apps in Goals + Problem; 4 user clarifications recorded; non-goals keep doc to planning. Prior art: 8 links resolve, sampled `file:line` accurate, 3 CONFLICT labels justified. Plan: A-G cover all OQs, none orphaned.
- Nits applied same day: OQ7 default = two DJ apps (per Original Idea); stack-boundary moved to user OQ8; OQ16/17/22 given thresholds; OQ19 single owner (Agent C); Prior Art + usb-onelibrary-track-limit + external-track-match, OVERLAP/ORTHOGONAL labels, full reference paths; CLAUDE.md:36 claim marked as inference. Soft caps exceeded (Prior Art ~330 w, Plan ~140 w) — accepted for breadth.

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
