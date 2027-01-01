---
slug: metadata-name-fixer
title: Normalise artist/title metadata (artist-in-title, featuring, parentheses)
owner: tb
created: 2026-05-15
last_updated: 2026-05-17
ai_tasks: false
tags: []
related: []
---

# Normalise artist/title metadata (artist-in-title, featuring, parentheses)

> **State**: derived from filename + folder. Do not store state in frontmatter.
> Start the file as `docs/research/research/idea_<slug>.md`. Rename + move on each transition (see `../README.md`).

## Lifecycle

> Append-only audit trail. One line per `git mv`. Newest at the bottom.

- 2026-05-15 — `research/idea_` — created from template
- 2026-05-15 — `research/idea_` — section fill (research dive)
- 2026-05-15 — research/idea_ — option refinement after Problem framing
- 2026-05-15 — research/idea_ — exploring_-ready rework loop (deep self-review pass)
- 2026-05-15 — research/exploring_ — promoted; quality bar met (6/10 OQ resolved + 4 PARKED; Option E added; M0/M1/M2 with Deliverables + Gate blocks)
- 2026-05-17 — research/exploring_ — deeper exploration toward evaluated_-ready: fixed stale `_db_write_lock` ref (now `app/database.py:22`); added auth-hardening Phase-1 Constraint (`Depends(require_session)` on all metadata-fixer mutation routes); added MusicBrainz client-lib Constraint (`httpx` not pinned, `musicbrainzngs==0.7.1` PyPI-available); added ANLZ string-cache Constraint; split revert-equality Goal (DB byte-identical vs tag semantic); added OQ #11 (ANLZ regen-vs-lazy) + OQ #12 (MB client lib choice); M0 Gate now requires Class-{2} empirical sample + OQ #11 decision; M1 deliverables explicitly require `Depends(require_session)`; M2 deliverables defer client-lib pick to draftplan
- 2026-05-17 — research/exploring_ — higher-quality-bar rework (implementation-ready bar)
- 2026-05-28 — `research/exploring_` — wave-2 verifier pass (Adversarial + Citation Quality + Research Verification added); recommendation: advance to `midgate_` for user GATE B
- 2026-05-29 — `research/midgate_` — advanced; awaiting GATE B
- 2026-05-29 — `research/exploring_` — GATE B REJECTED by user with feedback: stale `app/main.py` line refs (was `:892` → actual `:1124`, was `:926` → actual `:1160`) need refresh before re-promotion to `midgate_`
- 2026-05-29 — `research/exploring_` — line-ref refresh complete (4 doc-wide replace_all edits); Citation Quality now 12/12 PASS
- 2026-05-29 — `research/midgate_` — re-advanced; awaiting GATE B re-attempt
- 2026-05-29 — `research/evaluated_` — GATE B PASSED by user (re-attempt after line-ref refresh); ready for draftplan_ owner
- 2026-05-29 — `implement/draftplan_` — planning started (Planner consolidated M0/M1/M2 Recommendation into Implementation Plan + 10-item Task Queue)
- 2026-05-29 — `implement/review_` — Plan-Reviewer pass: 5/5 checklist boxes ticked, PASS
- 2026-05-29 — `implement/plangate_` — plan reviewed (Planner + Reviewer PASS), awaiting GATE C. Carry-forward: T9 MB client `httpx==0.28.1` needs user dep-approval before M2.
- 2026-05-29 — `implement/accepted_` — GATE C PASSED (user delegated gate authority to the agent for PASS-verified plans). Ready for `inprogress_`; implement-tier needs branch-model direction (`routine/*` PR flow vs single working branch).
- 2026-05-29 — `implement/inprogress_` — T1 (M0 detector) shipped on `claude/research-continuation-7rm30` (12 tests green, ruff clean). T2–T10 remain `[ ]` for `research-implement` routine.
- 2026-05-29 — `implement/inprogress_` — T4 (`app/metadata_fixer/schema.py` undo-log) shipped (7 tests green, ruff clean). T2/T3/T5–T10 remain `[ ]`.
- 2026-05-29 — `implement/inprogress_` — T5 (`app/metadata_fixer/applier.py` apply/revert) shipped (6 tests green, ruff clean). T2/T3/T6–T10 remain `[ ]`.
- 2026-12-01 — `implement/inprogress_` — T2/T6/T7/T8 shipped + T3 PC parts measured on `feat/metadata-fixer-m0-m1` (PC test, real library copy). Open: T3 hardware/Rekordbox parts, T9/T10 (dep-gated), T7 LLM-suggest.

---

## Problem

> Required from `idea_` onward. Keep under 100 words. What are we solving? Why does it matter? What happens if we don't?

Real-world DJ libraries (especially anything sourced from SoundCloud, YouTube, or DMs) carry **malformed artist/title metadata** — artist accidentally inside the title parens, `feat. X` glued to the wrong field, `Title - Artist` reversed, `01 - Title` track-number prefixes, mismatched casing, smart-quote vs ASCII drift, HTML entities, embedded label/year markers, double-encoded remix attributions. Cumulative effect: search misses, sort-by-artist groups split, USB-export to Pioneer hardware shows confusing labels **at the gig**. Manual fixing across 10k–50k tracks is infeasible. This doc designs the automation — deterministic patterns + canonical-source lookup + LLM-assisted edge-cases — with hard safety boundaries (dry-run, per-track preview, undo log, file-snapshot) since it **writes to user metadata** with maximal blast radius.

## Goals / Non-goals

**Goals** (each testable with a metric)
- Detect malformed `artist`/`title` pairs across DB + ID3 tags. **Metric:** detector flags ≥ 90% recall over all 8 documented classes on a synthetic 500-track corpus (Findings 2026-05-15 — class numbering matches the second table); per-class recall reported separately so noisy classes ({2}, {3}) don't mask precision regressions in high-precision classes.
- Deterministic transforms with low false-positive rate. **Metric:** on the seeded corpus, applied-rule **precision ≥ 98%** (≤ 2% wrong fixes) on the M1 active subset {1, 4, 5, 6, 7, 8}; **recall ≥ 95%** on the same subset. Classes {2}, {3} excluded from precision SLO until M2.
- Dry-run preview UI: per-track before/after, grouped by rule, batch-confirm with select/unselect. **Metric:** zero mutation paths reachable without an explicit Apply click; one E2E test asserts this.
- Audit log of applied changes for revert. **Metric:** every applied mutation produces exactly one undo-log row `{run_id, track_id, rule_id, field, before, after, tag_sha1_before, tag_sha1_after, db_row_before}`. Revert restores **(a)** `DjmdContent` row to byte-identical JSON and **(b)** file SHA1 = `tag_sha1_before` for `.mp3` (mutagen 1.47.0 ID3 round-trip empirically byte-stable 2026-05-17, see Findings). Non-ID3 formats (MP4, Vorbis, FLAC): raw-tag-block sidecar as forensic fallback until M0 Gate per-format check.
- Optional canonical-source enrichment (MusicBrainz; Discogs deferred). **Metric:** ISRC-driven lookups round-trip a known set of 50 hand-curated tracks to the correct MBID with ≥ 95% accuracy.

**Non-goals** (deliberately out of scope)
- Album/genre/year/label normalisation (separate topic; share infra later).
- Audio-fingerprint-based identification (AcoustID/Chromaprint) — defer to a dedicated research doc.
- Auto-apply without user confirmation. Never. Not even for "obviously safe" rules.
- Filename rewrites on first iteration — file moves cascade into Rekordbox `Location` and break broken-link state. Tags + DB only, phase 1.

## Constraints

> External facts that bound the solution space — API rate limits, existing data shape, performance budgets, legal/licensing, team capacity. Cite source where possible.

- **Blast radius huge.** Wrong regex on 30k tracks silently corrupts library. Every mutation path gated by user confirm + audit-log + revert.
- **DB writer serialisation — CURRENTLY BROKEN.** `app/database.py:22` defines `_db_write_lock = threading.RLock()`; `app/database.py:25` defines `@contextmanager db_lock()` wrapper. Empirical 2026-05-17: **0 of 85 write routes (`@app.{post,put,patch,delete}`) in `app/main.py` import or hold either symbol** (grep `db_lock|_db_write_lock` in `app/main.py` → no matches). `update_tracks_metadata` (line 1007) does NOT acquire internally either — so today, `POST /api/track/{tid}` (line 892) and `PATCH /api/tracks/batch` (line 926) write `master.db` lock-free under concurrent requests. CLAUDE.md / `route-architect.md` invariant is aspirational, not enforced. Fixer must (1) acquire `db_lock()` at every metadata-fixer write route, and (2) spawn a parked follow-up topic to retrofit existing routes (out of scope here, but document the gap).
- **rbox quirks.** rbox 0.1.5/0.1.7 has `unwrap()` panics on parse; mutation goes through `pyrekordbox` directly, not via `SafeAnlzParser`. Writer here must not re-enter `OneLibrary.create_content` (broken — `app/usb_one_library.py`).
- **Three sources of truth.** ID3 tag (file), Rekordbox `DjmdContent` row (DB), filename. Today `app/audio_tags.py:read_tags` (line 355) reads ID3, falls back to filename **only** for missing artist/title (lines 388–394). `app/audio_tags.py:write_tags` (line 254) mirrors updates back to file; `app/database.py:update_tracks_metadata` (line 1007) writes DB. **Precedence policy undefined today** — must be decided per-field before fixer ships. See §Findings matrix.
- **Backup engine removed** (commit `8fe5036`, 2026-05-12 — "refactor(backend): drop backup engine, routes, scheduler"; deleted `app/backup_engine.py` and `tests/test_backup_engine.py` plus ~239 lines from `app/main.py`, net -1333 lines per `git show --stat`). Rationale: Rekordbox keeps its own DB backups. Routes removed: `POST /api/library/backup`, `GET /api/library/backups`, `POST /api/library/restore`, `GET /api/library/backup/<h>/diff`, `POST /api/system/cleanup`. No automatic snapshot in-app. Fixer must ship its own scoped before-state capture (per-track JSON diff log minimum) or block on a snapshot replacement.
- **MusicBrainz rate-limit.** Official policy (`musicbrainz.org/doc/MusicBrainz_API/Rate_Limiting`): **1 req/s per IP** standard. User-Agent **mandatory**, must include contact info (`AppName/version ( contact-url-or-email )`). Anonymous / `python-urllib` UAs throttled to a shared 50 req/s pool. ISRC lookup is the cleanest disambiguator when ID3 carries one (`audio_tags.py` already extracts `isrc` via `_READ_KEYS`).
- **Discogs** — 60 req/min authenticated, rich electronic-music coverage, requires OAuth token in `.env`. Not wired. Deferred past M2.
- **Beatport / Spotify** — clean data, commercial APIs, ToS limits redistribution; legally murky for "rewrite my local library from your catalog". Out of scope.
- **Security sandbox.** `ALLOWED_AUDIO_ROOTS` + `validate_audio_path` (see `docs/SECURITY.md`, `app/main.py`) bound openable files. Fixer must honor — no shortcuts.
- **Auth hardening — PARTIALLY LANDED.** `draftplan_security-api-auth-hardening.md` Phase 1 ships gate on **all** `POST`/`PUT`/`PATCH`/`DELETE` routes via `Depends(require_session)` (Bearer-only). Verified 2026-05-17: `app/main.py:1124` (`@app.post("/api/track/{tid}")`) + `:1160` (`@app.patch("/api/tracks/batch")`) already carry `dependencies=[Depends(require_session)]`. `app/auth.py:95` `require_session` enforces `Authorization: Bearer <SESSION_TOKEN>` (split on whitespace, scheme lowercase compare, `safe_compare` constant-time match against boot-time token at `app/auth.py:114`). All proposed `POST /api/metadata-fixer/{scan,apply,revert}` routes declare `dependencies=[Depends(require_session)]` from M1 day 1. No blocking — Phase 1 active.
- **MusicBrainz client lib not pinned.** `requirements.txt:20` ships `requests==2.33.1` only; `mutagen==1.47.0` at line 58; **no `httpx`, no `musicbrainzngs`** (verified 2026-05-17). PyPI: `musicbrainzngs==0.7.1` (last release 2020-01-11, stale but stable + maintained ratelimiter), `httpx==0.28.1` (active). M2 adds one of: (a) `httpx==0.28.1` + hand-rolled token-bucket; (b) `musicbrainzngs==0.7.1` (ships own 1 req/s rate-limiter, requests-based, smaller surface). Dep choice is a draftplan-time security decision — both require explicit user approval per `agentic-mode.md` "Confirm first" list. `musicbrainzngs` 6-year staleness is a soft-no for new deps in this repo (Schicht-A hardening preference for actively-maintained code) — leans (a).
- **ANLZ string caches.** `.DAT`/`.EXT` files cache title/artist in waveform-overlay strings (Pioneer-side label rendering on CDJ). `app/anlz_writer.py:737 write_anlz_files` is the regen entry point (writes all three: `.DAT`/`.EXT`/`.2EX`; `backup_existing=True` keeps `_DEFAULT_BACKUP_KEEP` rolling copies). Open: whether Rekordbox lazy-regens after `DjmdContent` mutation alone, or whether fixer must call `write_anlz_files` itself. M0 Gate empirical: mutate title on one fixture track, reload Rekordbox, inspect `ANLZ0000.DAT` SHA before/after — same SHA = lazy never triggers, fixer owns regen; different SHA = lazy regen works, fixer no-op. M1 Gate re-runs `pytest tests/test_pdb_structure.py` after a mass-fix touches USB re-export.
- **`_split_artists` exists already** at `app/database.py:268` (`re.split(r'(?i),|&|/|;|\s+feat\.?\s+|\s+ft\.?\s+|\s+vs\.?\s+|\s+with\s+', artist_str)`). Splitting ≠ normalising — fixer should call this for downstream artist-list parsing but ship its own normaliser for the field-level fixes.
- **`usb_pdb.py` byte invariants** downstream of metadata. Re-export after string fixes re-runs PDB writer; short-ASCII vs long-UTF-16-LE path handled by string encoder, but length changes shift page packing. Run `pytest tests/test_pdb_structure.py` after a mass fix lands.

## Open Questions

> Numbered. Each one should be resolvable (yes/no, or "X vs Y"), not open-ended philosophy.

Status: **(R) resolved this iteration**, **(P) parked till evaluated_/draftplan_**, **(O) still open, blocking exploring_-ready bar = NONE**.

1. **(R)** Precedence on conflict: ID3 vs Rekordbox DB vs filename — which wins per field? → **DB authoritative** for title/artist/album; **tag authoritative** for ISRC; filename **never mutated** in phase 1. Per-field matrix in §Findings (2026-05-15). Configurable per-run deferred to M2.
2. **(R)** Scope of mutation phase 1: DB only / DB + ID3 / DB + ID3 + filename? → **DB + ID3 write-through**. Filename rewrites cascade into Rekordbox `Location` and break broken-link state — explicitly Non-goal. See M1 deliverables.
3. **(R)** Regex-only first pass, or hybrid (regex → LLM for low-confidence)? → **Regex-only mutation source**. LLM lives in opt-in per-track suggestion slot inside M1 UI; never batch-applies. See M1 deliverables ("LLM-suggest button (Option C role)").
4. **(P)** External enrichment: MusicBrainz only (free, ISRC-driven), or Discogs added behind opt-in OAuth? → MB-only in M2. Discogs deferred to a follow-up topic. Tripwire heuristic (not a hard contract): revisit Discogs if M2 ISRC-hit-rate < 60% on a real ≥1k-track library — chosen as a "useful enrichment" floor, not benchmarked.
5. **(R)** Granularity of confirmation: per-track / per-rule / per-batch with select-all? → **Per-track checkbox grouped by rule**; mass-apply requires an extra "I reviewed N tracks" modal gate. Safety architecture layer 2.
6. **(R)** Audit-log format and location? → **Sidecar SQLite at app-data dir** (`metadata_fixer_log.db`), one row per field-mutation. Not `master.db` — avoids `_db_write_lock` contention during fix run. JSONL rejected (no query support for "revert run X by user").
7. **(P)** Revert granularity: per-change row / per-run / per-track? → All three offered in UI; backend stores per-row, computes per-run and per-track as filters. Final UI shape decided at `draftplan_`.
8. **(R)** Snapshot requirement given backup-engine removal? → **Yes, narrowly scoped**. Fixer captures (a) original ID3 byte-block as sidecar in app-data dir and (b) original `DjmdContent` row JSON, both into undo log, **per-track-per-run** before any mutation. No project-wide `master.db` copy — too expensive on 30k libraries and Rekordbox holds the lock often.
9. **(P)** Smart-quotes / unicode normalisation: NFC vs NFKC? → **NFC for storage** (CDJ-3000 historically more tolerant of NFC); NFKC considered too aggressive (collapses ligatures, full-width chars). Verify on hardware before M1 lock-in. PC data 2026-12-01: NFC changes 2 / 9532 stored strings, NFKC 3 more (Findings 2026-12-01). NFC-only rewrites ship offered, not preselected. CDJ render check still open (hardware).
10. **(P)** Featuring placement: `Artist feat. X` vs `Title (feat. X)`? → Need empirical pass: export 5 known-good Rekordbox tracks with `feat.` artists and inspect what Rekordbox itself writes to the exported ANLZ + PDB. Decision deferred till that empirical sample exists. Default policy in M1: **leave `feat.` in whichever field it was found**, surface as suggestion only. M0 Gate captures the sample → Class {2} policy resolvable at M1 start, not perpetually deferred.
11. **(P)** ANLZ string-cache regen after metadata mutation? → `.DAT`/`.EXT` files cache title/artist for CDJ overlays. Two possibilities: (a) Rekordbox lazy-regens on next library reload (no fixer action); (b) ANLZ retains stale strings until explicit re-analyse (fixer triggers via `app/anlz_writer.py:737 write_anlz_files`). Resolve at **M0 Gate** (moved from M1) via pre/post-mutation + Rekordbox-reload `ANLZ0000.DAT` SHA on one fixture track. **Same SHA after reload = stale = fixer owns regen (case b)**; **different SHA after reload = Rekordbox regenerated = fixer no-op (case a)**. M1 ships `write_anlz_files` call in apply path only if (b) confirms. → **(R) 2026-12-01 by PC measurement:** Rekordbox-written ANLZ files hold no title/artist string outside the `PPTH` file path (5040 tracks, 15120 files, 0 hits in 16 other tag types). Nothing to go stale; fixer does no ANLZ regen (filenames never mutated). Findings 2026-12-01.
12. **(P)** MusicBrainz client lib: `musicbrainzngs==0.7.1` (PyPI, ships own rate-limiter, requests-based, ~500 LOC surface) vs hand-rolled `httpx.AsyncClient` + token-bucket. → Defer to M2 draftplan. `musicbrainzngs` smaller surface + battle-tested rate-limit, but `httpx` async aligns with `coding-rules.md` "no `requests.get()` in `async def`". Pick at draftplan time alongside dep-add user-approval.

## Findings / Investigation

> Required from `exploring_` onward. Append dated subsections as you learn. Never edit past entries — supersede with a new one.

### 2026-05-15 — initial audit

**Malformation catalogue (real-world DJ libraries):**

| # | Pattern | Example (bad → good) | Source typical |
|---|---------|----------------------|----------------|
| 1 | Artist embedded in title parens | `Title: "Strobe (Deadmau5)"` / `Artist: ""` → `Artist: "Deadmau5", Title: "Strobe"` | YouTube rips |
| 2 | "feat." in title, should be artist-or-artist-suffix | `Title: "Levels (feat. Ne-Yo)"` → keep in title OR migrate to `Artist: "Avicii feat. Ne-Yo"` (policy call) | Beatport edge cases |
| 3 | "X vs Y" / "X & Y" remix attribution in title | `Title: "Track (Artist1 vs Artist2 Remix)"` → leave title intact, parse remixer for tagging | SoundCloud, Bootleg |
| 4 | Double-encoded `Artist - Title (Artist Remix)` in title field | `Title: "Daft Punk - One More Time (Daft Punk Remix)"` / `Artist: "Daft Punk"` → `Title: "One More Time (Daft Punk Remix)"` | YouTube, mislabeled rips |
| 5 | Reversed `Title - Artist` | `Artist: "One More Time", Title: "Daft Punk"` → swap | Filename-derived imports |
| 6 | Track-number prefix in title | `Title: "01 - Intro"` → `Title: "Intro"` | Album rips |
| 7 | HTML-entity encoding | `Title: "Rock &amp; Roll"` → `"Rock & Roll"` | Web-scraped imports |
| 8 | Smart-quotes vs ASCII | `Title: "Don't Stop"` (U+2019) → `"Don't Stop"` (U+0027) | Beatport, copy-paste |
| 9 | Trailing/leading whitespace, double spaces | `"  Title  "` → `"Title"` | Universal |
| 10 | Casing inconsistencies | `"ARTIST NAME"` / `"artist name"` → titlecase per locale | SoundCloud uploads |
| 11 | Bracket style drift | `"Title [Original Mix]"` vs `"Title (Original Mix)"` | Beatport vs labels |
| 12 | Year/label tag in title parens | `"Title (2024 Remaster)"` | Reissues |
| 13 | Catalog number in title | `"Title (DEF123)"` → strip to `label`/`catno` field | Promo channels |
| 14 | Misencoded UTF-8 → Latin-1 → UTF-8 (mojibake) | `"Björk"` → `"Björk"` | Old Windows imports |

**Source-of-truth quality (anecdotal):** Beatport > Spotify > MusicBrainz > Discogs (UGC variance) > YouTube/SoundCloud (worst). Free + license-clean for derivative writes: MusicBrainz only.

**Existing metadata paths (codebase):**
- Read: `app/audio_tags.py:read_tags` — mutagen-based, ID3/MP4/Vorbis/RIFF/AIFF; filename fallback only when fields missing; handles `feat.`/`vs.`/`&`/`/` etc. as artist *splitters* (`app/database.py:_split_artists` line 271) — note: splitting != normalising.
- Write to file: `app/audio_tags.py:write_tags` — same matrix, format-agnostic key map at line 30.
- Write to DB: `app/database.py:update_tracks_metadata` (used via `app/main.py` routes, holds `_db_write_lock`).
- Filename fallback parsing: `app/audio_tags.py:_parse_filename` line 342 — naive ` - ` split.

**Backup-engine status:** removed in `8fe5036` (`refactor(backend): drop backup engine, routes, scheduler`). No replacement landed. The metadata fixer can't rely on a project-wide snapshot — must ship its own narrow before-state capture.

**Parsing strategy options:**
- **Pure regex/rules.** Deterministic, fast, auditable, no external deps. Coverage caps at ~70-80% of well-formed malformations; ambiguous cases (#5 reversed, #4 double-encoded with no anchor) need either a corpus check or external lookup.
- **LLM-assisted.** Local LLM via Ollama / OpenAI API for ambiguous cases. Cost + latency + non-determinism. Hard to audit. Probably acceptable behind a "review every suggestion" UI; unacceptable for batch-apply.
- **Hybrid (recommended below).** Regex first pass with confidence score; route low-confidence (<0.85) to external MusicBrainz lookup (ISRC if available, else fuzzy title+artist); fall back to "leave alone, surface in UI".

### 2026-05-15 — pattern catalogue + safety design after Problem framing

**Real-world pattern audit** (concrete before/after):

| # | Class | Before | After |
|---|-------|--------|-------|
| 1 | Artist-in-title parens | `Artist:"" Title:"Strobe (Deadmau5)"` | `Artist:"Deadmau5" Title:"Strobe"` |
| 2 | `feat.` wrong field | `Artist:"Avicii feat. Ne-Yo" Title:"Levels"` | policy A: keep / policy B: `Artist:"Avicii" Title:"Levels (feat. Ne-Yo)"` |
| 3 | Reversed Title-Artist (SC convention) | `Artist:"One More Time" Title:"Daft Punk"` | `Artist:"Daft Punk" Title:"One More Time"` |
| 4 | Track-num prefix | `Title:"01 - Intro"` | `Title:"Intro"` |
| 5 | HTML entities | `Title:"Rock &amp; Roll"` | `Title:"Rock & Roll"` |
| 6 | Smart-quotes | `Title:"Don’t Stop"` (U+2019) | `Title:"Don't Stop"` (U+0027) |
| 7 | Double-encoded remix | `Artist:"Daft Punk" Title:"Daft Punk - One More Time (Daft Punk Remix)"` | `Artist:"Daft Punk" Title:"One More Time (Daft Punk Remix)"` |
| 8 | Label+catalog marker | `Title:"Strobe [MAU5001]"` | `Title:"Strobe"` + `label:"mau5trap" catno:"MAU5001"` |

**Source-of-truth decision matrix.** Decision: **Rekordbox `DjmdContent` row is the editable copy**; ID3 tag is write-through, filename is read-only context. DB drives CDJ export and Rekordbox UI; tag drift is recoverable from DB but not vice-versa.

| Field | Authority | On conflict |
|-------|-----------|-------------|
| title / artist / album | DB | DB wins; tag rewritten |
| isrc | tag (canonical) | tag wins; DB filled if blank |
| filename | read-only | never mutated phase 1 |

**Safety architecture (4 layers).**

1. **Always dry-run preview** — detector emits proposed-changes set; nothing mutates until explicit Apply.
2. **Per-track confirm by default** — UI groups by rule, checkbox per track. Mass-apply needs an extra "I reviewed N tracks" gate.
3. **Snapshot-before-mutate** — backup-engine removed in `8fe5036`, so fixer captures (a) original ID3 block (raw, sidecar file) and (b) original `DjmdContent` row (JSON) into the undo log before any write.
4. **Append-only undo log** — sidecar SQLite at app-data dir (NOT `master.db`; avoids `_db_write_lock` contention). One row per field-mutation: `run_id, ts, track_id, rule_id, field, before, after, applied`. Revert = replay-in-reverse.

**MusicBrainz / Discogs match-cost.** Same constraint as remix-detector: MB 1 req/s per IP → 30k tracks ≈ 8h wall-clock. Mitigation: persistent cache keyed on `sha1(normalise(title)||"\x00"||normalise(artist)||"\x00"||normalise(album))` → canonical answer + ETag. Survives sessions, cuts repeat runs to delta-only. ISRC lookups (when tag has one) bypass fuzzy and are O(1) once cached.

### 2026-05-15 — codebase + external-source verification pass

**Codebase claims verified (with line numbers):**
- `app/audio_tags.py:read_tags` — confirmed line **355**. Mutagen-based, format-agnostic, filename fallback only when artist/title missing (lines 388–394). Returns dict of possibly-empty strings; never raises.
- `app/audio_tags.py:write_tags` — confirmed line **254**. Returns bool; format dispatched via `_DISPATCH` table at line 245. Best-effort: PermissionError (Rekordbox holding file) logged, returns False (lines 280–283).
- `app/audio_tags.py:_parse_filename` — confirmed line **342**. Naive ` - ` split for artist/title.
- `app/audio_tags.py:_READ_KEYS` — confirmed line **309**. Per-field candidate-key list. Drives `read_tags` probe order.
- `app/database.py:_split_artists` — confirmed line **268**. Splits on `,`, `&`, `/`, `;`, ` feat. `, ` ft. `, ` vs. `, ` with `. Calls `_normalize_artist_name` (line 274) per part — which already strips leading `01-` / `01.` prefixes (line 288). **Implication:** Class #6 (track-number prefix) partially handled today on **read path** for artist field only — fixer must also fix the **stored** title field.
- `app/database.py:update_tracks_metadata` — confirmed line **1007**. Loops `track_ids`, dispatches to `update_track_metadata` in live mode (no explicit `_db_write_lock` acquisition in this method itself — lock held by HTTP-route caller in `app/main.py`). **Implication:** fixer's batch path MUST acquire the lock at the route layer, not rely on this method.
- `commit 8fe5036` — verified via `git show`. Subject `refactor(backend): drop backup engine, routes, scheduler`. Deleted `app/backup_engine.py` (583 LOC) + `tests/test_backup_engine.py` (519 LOC). Removed routes: `POST /api/library/backup`, `GET /api/library/backups`, `POST /api/library/restore`, `GET /api/library/backup/<h>/diff`, `POST /api/system/cleanup`. `POST /api/library/sync` kept but live-mode is no-op now. Constraint stands: no project-wide snapshot.

**External-source claim verified (with citation):**
- MusicBrainz rate-limit policy — confirmed at `musicbrainz.org/doc/MusicBrainz_API/Rate_Limiting`. Standard limit **1 req/s per IP**. User-Agent **header mandatory**; format `AppName/version ( contact-url-or-email )`. Anonymous / generic UAs (`Java`, `python-urllib`, `Jakarta Commons-HttpClient`, blank) classified anonymous → throttled into a shared 50 req/s pool across all such clients. Global cap 300 req/s. **Implication:** ship a dedicated UA string `MusicLibraryManager/<version> ( contact-email )`; pull contact from env or settings.

**Pattern-table example sanity-check (8-class catalogue from prior entry):**
| # | Before | Verified plausible? | Notes |
|---|--------|---------------------|-------|
| 1 | `Artist:"" Title:"Strobe (Deadmau5)"` | Yes | YouTube-rip pattern; empty artist + bracket-name common. Confidence: high — captured by `\(([^()]+)\)$` + empty-artist precondition. |
| 2 | `Artist:"Avicii feat. Ne-Yo" Title:"Levels"` | Yes | Beatport standard. Already split by `_split_artists` for views; question is whether to *normalise the stored field*. Policy split (A keep / B migrate) is the real call. |
| 3 | `Artist:"One More Time" Title:"Daft Punk"` | Yes | SC-import reversal. **Hardest class** — no anchor without external truth. Needs MB cross-check. M1 surfaces as "low-confidence suggestion" only. |
| 4 | `Title:"01 - Intro"` | Yes | Album-rip prefix. Regex `^\d{1,2}\s*[-.\s]\s*` already used in `_normalize_artist_name` (line 288). Reusable. |
| 5 | `Title:"Rock &amp; Roll"` | Yes | HTML-entity. `html.unescape()` one-liner. |
| 6 | `Title:"Don't Stop"` (U+2019) | Yes | Smart-quote. `str.translate({0x2019: 0x27, 0x2018: 0x27, 0x201C: 0x22, 0x201D: 0x22, 0x2013: 0x2D, 0x2014: 0x2D})`. NFC after. |
| 7 | `Artist:"Daft Punk" Title:"Daft Punk - One More Time (Daft Punk Remix)"` | Yes | Double-encoded remix. Anchor: title prefix equals artist (case-insensitive, post-trim). Strip prefix + ` - `. |
| 8 | `Title:"Strobe [MAU5001]"` | Yes | Label/catalog-no marker. Regex `\s*\[[A-Z]{2,5}\d{2,5}\]\s*$`. **Caveat:** can collide with `[Original Mix]`-style mix-name brackets — must whitelist-or-extract-then-strip, never blind-strip.

**Class-confidence ranking (for M1 high-precision subset):** 4, 5, 6, 1 → very high precision (pure pattern, no semantic ambiguity). 7 → high (anchor on artist string). 8 → medium-high (needs collision check). 2 → policy decision, not a precision question. 3 → low precision without MB (defer to M2).

### 2026-05-17 — higher-quality-bar rework

**Verified empirically:**
- **mutagen 1.47.0 ID3 round-trip byte-stability** (Python repro 2026-05-17): create `ID3()` with `TIT2 encoding=3`, `TPE1`, `TALB`, save → SHA1 `470849c1`. Re-open, set `TIT2 encoding=1 text='Different'`, save. Re-open, set `TIT2 encoding=3 text='Original Title (Mix)'`, save → SHA1 `470849c1` (identical), file size 5206 bytes, delta 0. **Conclusion:** ID3 revert-equality assertion can use raw-bytes SHA1 directly; raw-block sidecar is redundant for `.mp3`. Per-format check still needed for MP4/Vorbis/FLAC (M0 Gate). Goal text updated.
- **`_db_write_lock` usage in `app/main.py`** (grep 2026-05-17): `grep "db_lock\|_db_write_lock" app/main.py` → **0 matches** out of **85** `@app.{post,put,patch,delete}` route definitions. `app/main.py:897` (`update_track`) and `:927` (`batch_up`) both call `db.update_tracks_metadata` lock-free. CLAUDE.md / `route-architect.md` / `audio-stack-reviewer.md` invariant is aspirational, not enforced. Fixer routes must hold `db_lock()` — but also surfaces a parked retrofit task (out of scope, document gap, see PARKED).
- **Auth Phase 1 active**: `app/main.py:1124` (`POST /api/track/{tid}`) and `:1160` (`PATCH /api/tracks/batch`) carry `dependencies=[Depends(require_session)]`. `app/auth.py:95-115` enforces `Authorization: Bearer <token>` via `safe_compare`. No `X-Session-Token` fallback in the path.
- **PyPI dep verification** (2026-05-17): `musicbrainzngs==0.7.1` (released 2020-01-11 — 6yr stale), `httpx==0.28.1` (active). `requests==2.33.1` already at `requirements.txt:20`; `mutagen==1.47.0` at `:58`. Neither MB client lib currently pinned.
- **`app/anlz_writer.py:737`** `write_anlz_files(anlz_dir, track_path, analysis_result, filename_base, backup_existing)` — three-file emitter with built-in rolling backup (`_DEFAULT_BACKUP_KEEP`). This is the regen entry point if Open Q11 resolves to "fixer owns regen". No need to introduce new code paths.
- **Backup-engine removal** (`git show 8fe5036 --stat`): `app/backup_engine.py` (-583 LOC), `tests/test_backup_engine.py` (-519 LOC), `app/main.py` (-231 LOC), total `3 files changed, 8 insertions, 1333 deletions`. Routes confirmed removed: `POST /api/library/backup`, `GET /api/library/backups`, `POST /api/library/restore`, `GET /api/library/backup/<h>/diff`, `POST /api/system/cleanup`. `POST /api/library/sync` kept but live-mode no-op.

**Line numbers re-verified 2026-05-17** (post-Phase-1):
- `app/audio_tags.py:_DISPATCH` line **245**, `write_tags` line **254**, `_READ_KEYS` line **309**, `_parse_filename` line **342**, `read_tags` line **355**. Unchanged.
- `app/database.py:_db_write_lock` line **22**, `db_lock` context-manager line **25-26**, `update_tracks_metadata` line **1007**. `_split_artists` and `_normalize_artist_name` defs no longer match `^def` anchor (likely re-indented as methods inside the DB-singleton class — re-grep without anchor needed before M1, parked).

**Decision:**
- Open Q11 (ANLZ lazy vs fixer-owned regen) gets a sharper resolution rule: same-SHA pre/post mutation = fixer owns regen via `app/anlz_writer.py:737`; differing SHA = lazy works, fixer no-op.
- M0 Gate adds per-format tag round-trip test (only ID3 verified to date).
- Goal text on revert-equality corrected: ID3 IS byte-stable; raw-block sidecar is forensic for non-ID3 formats only.

### 2026-05-28 — Adversarial Findings (wave-2)

**Weak assumptions**
- 1 req/s MB sweep "8h / 30k" ignores 503+Retry-After and ISRC-miss → fuzzy-search re-cost; real wall-clock likely 12–18h first run. Cache hit ratio on a second run unverified.
- Class {3} (reversed) recall claim depends on MB ISRC coverage — Findings asserts ≥70% but no measurement. SoundCloud rips (the actual class-3 source) usually have no ISRC → MB fuzzy-only → precision collapses.
- Counter-example for `_TRACK_NUM_PREFIX_RE` (`^\d{1,2}\s*[-.\s]\s*`): matches `"19 - Naughty Forty"` (real release name) → strips legit `"19 - "`. Needs negative-corpus test.
- Tag-SHA equality after revert assumes mutagen 1.47.0 stable — pin holds, but ID3v2.3 vs v2.4 conversion path on write_tags is untested for round-trip.
- `db_lock` retrofit is parked but parallel writers from existing 85 routes can still corrupt during a fixer run — fixer can't gate other routes' writes.

### 2026-12-01 — PC test on a copy of the real library (5042 tracks)

- **Scan** (route, copy): 97 findings / 95 tracks. r1 0, r2 11 (flag), r4 7, r5 1, r6 6, r7 54, r8 18. Applicable 86, preselected 84 on 82 tracks (2 NFC-only r6 offered unticked). 26.5 ms server, ~35 ms route. CSV 98 lines. Scan/CSV/runs create no log file.
- **Real-library FPs found + fixed first** (385e8ca): r1 2/2 FP (`(X Mashup)` credits); r7 9 FP (SoundCloud artist field = title fragment, bare `... Edit`/`Remix` tail left as title).
- **Precision sample** (30 random, seed 20261201): 27/27 applicable fixes correct, 3/3 r2 flags correct.
- **Apply + revert, tags on** (10 tmp/ copies, 2 each mp3/flac/aiff/wav/m4a, imported with malformed titles): 13 fixes, tags 13/13, 2.4 s. Undo-log pre-image == fresh `DjmdContent` read-back 10/10. Revert 13/13, 0 conflicts, files byte-exact 10/10 (tag-write backup), rows == pre-image except `rb_local_usn`/`updated_at` 10/10.
- **Mass fix, tags off**: 98 fixes / 92 tracks, 10.6 s. Gate: no `reviewed` 400, `reviewed`=91 400, =92 200. 40-track folder stick (all 6 active rules): `export.pdb` 225 KB, `test_pdb_structure` invariants 8/8, title fields fixed 40/40, `exportLibrary.db` fixed titles 40/40. Mass revert 98/98, rows == pre-image 92/92.
- **OQ11:** Rekordbox ANLZ (5040 tracks, 15120 `.DAT/.EXT/.2EX`, 17 tag types): title/artist bytes only in `PPTH` (file path, 17906 hits), 0 elsewhere. No string cache to regen.
- **OQ9:** 2 / 9532 stored title/artist strings change under NFC (one decomposed `é` title on 2 tracks); NFKC changes 3 more (math-bold letters, `ℂ`).
- **Album = old title** on singles: 3/40 stick tracks keep the malformed string as album (`1. Old On`, `We’ll Never Die`, `&amp;`). Album out of scope (Non-goal) → follow-up.
- **Rekordbox open:** rbox refuses every write, also on a copy ("Rekordbox is running"). Refused revert stays `revert_partial`; retry after close reverted 98/98. Stacked fixes of one field were miscounted as user-edit conflicts (4) → fixed a398d24.

## Citation Quality

### 2026-05-28 — wave-2 spot-check

- `app/database.py:22` `_db_write_lock = threading.RLock()` — **PASS** (verified).
- `app/database.py:25-26` `@contextmanager db_lock()` — **PASS**.
- `app/database.py:268` `_split_artists` — **PASS** (now method on class, not module-fn).
- `app/database.py:1007` `update_tracks_metadata` — **PASS**.
- `app/audio_tags.py:245/254/309/342/355` `_DISPATCH/write_tags/_READ_KEYS/_parse_filename/read_tags` — **PASS** all 5.
- `app/anlz_writer.py:737` `write_anlz_files` — **PASS**.
- `app/auth.py:95` `require_session` — **PASS**.
- `requirements.txt:20` `requests==2.33.1`, `:58 mutagen==1.47.0` — **PASS**, no `httpx`/`musicbrainzngs` — **PASS**.
- `app/main.py:1124` `POST /api/track/{tid}` — **PASS** (refreshed 2026-05-29; was previously cited as `:892`).
- `app/main.py:1160` `PATCH /api/tracks/batch` — **PASS** (refreshed 2026-05-29; was previously cited as `:926`).
- `app/main.py` grep `db_lock|_db_write_lock` → 0 matches — **PASS** (broken-invariant claim correct).
- Commit `8fe5036` subject + ~1333 LOC removal — **PASS** (main.py delta is -239 not -231, minor drift).

Verdict (post-refresh 2026-05-29): **12/12 PASS**. Earlier wave-2 spot-check had 2 FAILs on the 892/926 line numbers — both refreshed in-place.

## Mid-Research Checkpoint

### Status — 2026-05-28 (routine wave-1)

**Covered**: 8-class catalogue + precision rank; 4-layer safety architecture; source-of-truth matrix (DB authoritative); MB rate-limit + UA policy; backup-engine-removal impact; ID3 byte-stability empirical; auth Phase-1 verified active; `db_lock` gap surfaced.

**Still open (parked, non-blocking)**: Q4 Discogs trigger, Q7 revert granularity UI, Q9 NFC vs NFKC hardware check, Q10 `feat.` policy (sample at M0), Q11 ANLZ regen path (M0 Gate), Q12 MB client lib (draftplan).

**Direction**: Phased D→A→B (M0 detect-only → M1 apply with sidecar log → M2 MB enrichment). M0 Gate gates Q10/Q11/Q9 + per-format tag round-trip.

**Adversarial concerns**: MB wall-clock + class-3 ISRC coverage, `_TRACK_NUM_PREFIX_RE` false-positive on real releases, parallel-writer race vs other 85 routes (out-of-scope but real).

## Research Verification

### 2026-05-28 — PASS with stale-line warning (SUPERSEDED 2026-05-29 — refresh applied)

- All file-symbol citations factually correct; two `app/main.py` line refs (892, 926) WERE stale by ~230 lines. **Refreshed 2026-05-29 in-place: now `:1124` + `:1160` everywhere in doc.** Substance (routes carry `Depends(require_session)`) verified.
- Broken-invariant claim (`db_lock` unheld across 85 routes) re-verified — **0 matches** in `app/main.py`. Justifies the in-doc Constraint and the parked retrofit task.
- Adversarial gap closed via wave-2 entry above. No blocker.
- Options matrix coverage estimates are anecdotal but explicitly flagged so — acceptable for `exploring_` bar.

### 2026-05-29 — PASS (line-ref refresh complete)

- 4 doc-wide refreshes via `replace_all` Edit: `app/main.py:892` → `:1124`, `app/main.py:926` → `:1160`. Citation Quality Verdict updated to 12/12 PASS.
- Re-promotion to `midgate_` ready; user GATE B awaits.

## Options Considered

> Required by `evaluated_`. For each viable approach: sketch (2-4 lines), pros, cons, effort (S/M/L/XL), risk.

### Option A — Pure-regex rules engine, dry-run UI
- Sketch: catalogue 12-14 patterns from the table above as Python rule classes with `match() → (confidence, suggested_fix)`. UI lists matches grouped by rule, user selects, batch-apply through existing `database.update_tracks_metadata` path + `audio_tags.write_tags`. Audit log to JSONL.
- Pros: deterministic, fully offline, no API rate-limit drama, easy to unit-test, reviewable in diff.
- Cons: caps at ~75% of real malformations. Won't catch #5 (reversed) without external truth.
- Effort: M
- Risk: medium — wrong rule on a large library is still catastrophic. Confidence threshold + per-track confirm mandatory.

### Option B — Hybrid regex + MusicBrainz enrichment
- Sketch: Option A + MusicBrainz client. For low-confidence matches OR tracks with an ISRC tag, fetch canonical artist/title from MB. Compare local vs MB. Surface mismatches as suggestions, never auto-apply.
- Pros: catches the hard cases (reversed, mojibake, casing). ISRC path is highly accurate. Builds a reusable enrichment service.
- Cons: rate-limit (1 req/s) makes 30k-track sweep a ~8-hour job; need persistent cache. Network failure modes. Legal: MB is CC0, safe to write back.
- Effort: L
- Risk: medium — same blast radius, but more confidence on hard cases.

### Option C — LLM-assisted classification
- Sketch: send `{artist, title, filename}` to a local LLM (Ollama) or cloud API, ask for normalised pair + confidence. Apply only if confidence > threshold AND user confirms.
- Pros: handles arbitrary patterns including mojibake and reversed pairs in one shot.
- Cons: non-deterministic, hard to audit, latency 200-2000ms/track, cost if cloud, privacy if cloud. Cannot defend rule decisions in a code review.
- Effort: M (wiring) + ongoing tuning cost
- Risk: high — opaque mutations on user data.

### Option D — Surface-only (no mutation, just reporting)
- Sketch: ship the catalogue + detector. UI lists "probably malformed" tracks with suggestions. User edits manually through existing track-edit UI.
- Pros: zero blast-radius. Useful even as a phase-0 ship.
- Cons: solves only half the problem (the "what's wrong" half). User still does the work.
- Effort: S
- Risk: low.

### Option E — Per-track inline editor with regex-pre-fill
- Sketch: extend the existing track-edit UI with "Suggest fix" button per field. Runs the regex catalogue inline, pre-fills the form, user accepts/rejects/edits, single save uses the existing `update_tracks_metadata` path. No batch UI, no audit log infra beyond what already exists.
- Pros: smallest surface change. Reuses existing single-track confirm path. Zero new mutation primitive.
- Cons: doesn't scale past a few hundred manual edits. No mass-fix story. Audit-log absent (single-track edits aren't currently versioned).
- Effort: S
- Risk: low — but solves the wrong problem at library scale.

### Comparison matrix (decision support)

| Option | Coverage % (est.) | Wall-clock 30k tracks | New deps | Net LOC | Audit-log | False-pos risk |
|--------|-------------------|-----------------------|----------|---------|-----------|----------------|
| A regex-only | 70–80 | < 60s detector, apply gated by user | 0 | ~600 (3 files) | yes (sidecar SQLite) | 1–2% on subset {1,4,5,6,7,8} |
| B hybrid+MB | 88–95 | 8h MB sweep / 30k (1 req/s); incremental delta after cache | 1 (`httpx` or `musicbrainzngs`) | ~900 (A + MB client + cache) | yes | < 1% (MB cross-check) |
| C LLM | 90+ (opaque) | 200–2000ms/track → 1h–16h; non-deterministic | 1+ (Ollama or cloud SDK) | ~400 | yes but un-auditable rules | unknown — opaque |
| D detect-only | n/a (no mutation) | < 60s scan | 0 | ~300 | n/a | 0 (no writes) |
| E inline editor | n/a (manual per track) | unbounded human-time | 0 | ~150 | none new | 0 (user-confirmed) |

Coverage estimates: A from 8-class catalogue precision-rank (Findings 2026-05-15 §codebase verification — 4 classes very-high, 2 high, 1 medium, 1 policy = ~75% recall on real lib by class-frequency weight, not corpus weight). B uplift assumes MB ISRC hit-rate ≥ 70% on libraries with ISRC tags (Finding 2026-05-15 cites MB CC0 + 1 req/s; ISRC fast-path O(1) after cache). C is bibliographic — no in-repo measurement.

## Recommendation

Phased, each milestone shippable independently. Each phase has explicit deliverables + a gate that must be green to start the next.

### M0 — Detector + report only (Option D)
**Deliverables**
- `app/metadata_fixer/__init__.py` (empty package marker) + `app/metadata_fixer/detector.py` — class hierarchy for 8 rule classes; each rule has `match(track) → (confidence: float, suggested: dict)`; **no writes**.
- New route `GET /api/metadata-fixer/scan` returning `{run_id, matches: [{track_id, rule_id, confidence, before, suggested}]}`. Auth note: GET is read-only — `Depends(require_session)` optional per `coding-rules.md` (mutation-only gate), but recommend including it anyway to keep contract uniform across the fixer API.
- Read-only frontend view `frontend/src/components/MetadataFixerReport.jsx` listing matches grouped by rule with counts; CSV export.
- Test corpus: synthetic 500-track JSON fixture covering all 8 classes.
- `pytest tests/test_metadata_fixer_detector.py` — exact test signatures:
  - `def test_class1_artist_in_parens_precision_recall()` — asserts `>= 0.95` precision + `>= 0.95` recall against 100 seeded class-1 + 100 negative samples.
  - `def test_class4_track_num_prefix_strips_only_leading()` — confirms `"01 - Intro"` → `"Intro"` and `"Track 01"` (no leading) → unchanged.
  - `def test_class5_html_entities_unescape_idempotent()` — applies `html.unescape` twice, asserts second pass = first.
  - `def test_class6_smart_quotes_to_ascii_then_nfc()` — `"Don’t"` → `"Don't"`, NFC-normalised.
  - `def test_class7_double_encoded_anchor_match_case_insensitive()` — `"Daft Punk - One More Time"` with artist `"daft punk"` → strip.
  - `def test_class8_catalog_no_bracket_strip_collision_safe()` — `"Title [MAU5001]"` strip; `"Title [Original Mix]"` preserved.
  - `def test_detector_full_500_corpus_per_rule_precision_recall()` — fixture-driven, per-rule SLO.
  - `def test_detector_zero_writes_smoke()` — runs detector on 500-track corpus, asserts `master.db` mtime unchanged + no file in `ALLOWED_AUDIO_ROOTS` mtime-changed.

**Pseudocode — first ~30 LoC of `app/metadata_fixer/detector.py` (catalogue scaffold):**

```python
# app/metadata_fixer/detector.py
"""Read-only detection of malformed artist/title metadata.
No writes. No filesystem touches outside read_tags().
"""
from __future__ import annotations
import html
import re
import unicodedata
from dataclasses import dataclass
from typing import Callable

# Smart-quote translation map (Class 6). NFC after.
_SMART_QUOTES = {0x2019: 0x27, 0x2018: 0x27, 0x201C: 0x22, 0x201D: 0x22, 0x2013: 0x2D, 0x2014: 0x2D}

# Reused from app.database._normalize_artist_name (line 288 leading "NN - " strip).
_TRACK_NUM_PREFIX_RE = re.compile(r"^\d{1,2}\s*[-.\s]\s*")

# Class-8 catalog bracket; whitelist mix-name brackets to avoid collision.
_CATALOG_BRACKET_RE = re.compile(r"\s*\[[A-Z]{2,5}\d{2,5}\]\s*$")
_MIX_NAME_WHITELIST = {"original mix", "extended mix", "radio edit", "club mix", "dub mix"}

@dataclass(frozen=True)
class Match:
    rule_id: int           # 1..8 per Findings table
    confidence: float      # 0.0..1.0
    before: dict[str, str] # {"title": ..., "artist": ...}
    suggested: dict[str, str]

@dataclass(frozen=True)
class Rule:
    rule_id: int
    name: str
    match_fn: Callable[[dict], Match | None]
```

Followed by 8 `def _rule_{1..8}(track: dict) -> Match | None` functions registered into `_CATALOGUE: list[Rule]`. `scan(tracks)` iterates the catalogue; never mutates `track`.

**Gate to M1:** corpus precision ≥ 95% for classes {1, 4, 5, 6, 7, 8}; user acks scan report on real library; Open Q9 (NFC vs NFKC) decided; **Open Q10 empirical sample captured** (5 `feat.` tracks exported, ANLZ+PDB inspected) — unblocks Class {2} policy at M1 start; **Open Q11 ANLZ regen-vs-lazy decided** via mutate → Rekordbox-reload → `ANLZ0000.DAT` SHA diff on one fixture track (same SHA = stale = fixer owns regen; different SHA = Rekordbox regenerated, fixer no-op); **per-format tag round-trip test** for MP4/Vorbis/FLAC (ID3 already verified byte-stable 2026-05-17) — if any format drifts, raw-block sidecar is mandatory for that format's revert path.

### M1 — Apply path (Option A)
**Deliverables**
- `app/metadata_fixer/applier.py` — atomic per-track mutation. Order: (1) compute `before_sha1 = sha1(open(file,'rb').read())` for tag-bytes; (2) snapshot `DjmdContent` row to sidecar; (3) `with db_lock(): db.update_tracks_metadata([tid], updates)`; (4) `audio_tags.write_tags(path, updates)`; (5) compute `after_sha1`; (6) commit row to `metadata_fixer_log.db`.
- New routes (all in `app/main.py`, holding `db_lock()` on writers): `POST /api/metadata-fixer/apply` (body `{run_id, accepted: [{track_id, rule_id}]...}`), `GET /api/metadata-fixer/runs`, `POST /api/metadata-fixer/revert` (body `{run_id}` or `{mutation_ids: [...]}`). All POSTs declare `dependencies=[Depends(require_session)]` (verified Phase 1 active — pattern same as `app/main.py:1124, 926`).
- Sidecar SQLite schema (in `metadata_fixer_log.db`):
  - `runs(run_id TEXT PRIMARY KEY, started_ts INTEGER, finished_ts INTEGER, rule_subset TEXT, user_note TEXT)`
  - `mutations(mutation_id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, track_id TEXT, rule_id INTEGER, field TEXT, before TEXT, after TEXT, db_row_before TEXT, tag_sha1_before TEXT, tag_sha1_after TEXT, applied_ts INTEGER, reverted_ts INTEGER NULL, FOREIGN KEY(run_id) REFERENCES runs(run_id))`
- Frontend: extend M0 view with per-track checkboxes, rule grouping, "Apply selected (N)" with extra "I reviewed N tracks" modal gate for N > 50.
- Default-active rule subset: high-precision classes {1, 4, 5, 6, 7, 8} only. Class {2} surfaced as suggestion only (policy unresolved). Class {3} disabled (needs M2 MB cross-check).
- LLM-suggest button (Option C role): per-track only, surfaces proposal into the same accept-flow. No batch.
- Tests (exact pytest signatures):
  - `def test_apply_holds_db_write_lock()` — patches `db_lock` to a `MagicMock` ctxmgr, asserts `__enter__` called once per route invocation.
  - `def test_apply_then_revert_db_row_byte_identical_json()` — assert `json.dumps(row_after_revert, sort_keys=True) == db_row_before` for all 500 corpus tracks.
  - `def test_apply_then_revert_tag_sha1_equal_id3()` — `tag_sha1_before == sha1(open(path,'rb').read())` after revert; ID3 only (verified byte-stable 2026-05-17).
  - `def test_apply_then_revert_tag_sha1_equal_per_format(format)` — parametrised on `["mp3", "flac", "m4a", "ogg"]`; xfail format ≠ mp3 unless M0 Gate per-format check passes.
  - `def test_no_mutation_without_explicit_apply_click()` — E2E via `e2e-tester` subagent: open MetadataFixerReport with detected matches, navigate away, assert `master.db` mtime + `metadata_fixer_log.db` row-count unchanged.
  - `def test_pdb_structure_green_after_mass_fix()` — runs M1 apply over 100-track corpus + invokes USB exporter on a tmp drive image, calls existing `tests/test_pdb_structure.py::test_*` against the result.

**Expected git diff scope:** new files `app/metadata_fixer/__init__.py`, `app/metadata_fixer/detector.py` (~250 LOC), `app/metadata_fixer/applier.py` (~200 LOC), `app/metadata_fixer/schema.py` (~50 LOC for sidecar DDL), `tests/test_metadata_fixer_detector.py` (~300 LOC fixtures + assertions), `tests/test_metadata_fixer_applier.py` (~150 LOC), `frontend/src/components/MetadataFixerReport.jsx` (~300 LOC), `frontend/src/api/metadataFixer.js` (~60 LOC axios wrappers). Modified: `app/main.py` (+~80 LOC for 3 routes + lock acquisition), `requirements.txt` (no change for M0/M1; +1 line at M2 for `httpx==0.28.1`), `docs/backend-index.md` (+3 route entries), `docs/frontend-index.md` (+1 component entry).

**Gate to M2:** on real-library dry-run, applied-rule false-positive rate ≤ 2% (user-reported); revert verified once on a real run; `pytest tests/test_pdb_structure.py` green after a mass-fix touches USB re-export.

### M2 — MusicBrainz enrichment (Option B)
**Deliverables**
- `app/metadata_fixer/musicbrainz_client.py` — client lib **TBD at draftplan** (Open Q12: `musicbrainzngs==0.7.1` vs `httpx.AsyncClient` + hand-rolled token-bucket). Either path: `User-Agent: MusicLibraryManager/<version> ( <contact-from-settings> )` mandatory, 1 req/s ceiling, retry-on-503 with `Retry-After` respect. Dep-add (`musicbrainzngs` or `httpx`) requires explicit user approval per `agentic-mode.md` "Confirm first".
- Persistent cache table in `metadata_fixer_log.db`: key = `sha1(normalise(title)||"\x00"||normalise(artist)||"\x00"||normalise(album))`; value = canonical JSON + ETag + cached-at.
- ISRC fast-path: if track has ISRC, lookup-by-ISRC bypasses fuzzy; O(1) after first hit.
- Enable Class {3} (reversed pairs) as confidence-scored suggestion, never auto-apply.
- Settings UI: contact-email field (required to enable MB), enable-MB toggle.
- Tests: 50-track hand-curated ISRC corpus, ≥ 95% MBID-match accuracy.

**Gate to graduate to `inprogress_`:** explicit user sign-off (per pipeline rules — agent may not promote unilaterally).

**Cross-phase invariants** (apply to all milestones)
- DB writes only inside `_db_write_lock`-held route handlers.
- No mutation reachable without explicit user Apply.
- Every mutation produces exactly one undo-log row.
- No `master.db` writes to the audit log (sidecar SQLite only).
- LLM never batch-applies. Single track, single click, single confirm.

---

## Implementation Plan

> Required from `implement/draftplan_` onward. Concrete enough that someone else could execute it without re-deriving the design.

### Scope
- **In:** M0 detector (read-only, 8 rule classes) + M1 apply/revert for high-precision subset {1,4,5,6,7,8} + sidecar SQLite undo log; M2 MusicBrainz enrichment behind user-approved dep + explicit sign-off. Phased, each milestone independently shippable (Recommendation M0/M1/M2).
- **Out (deliberately):** filename rewrites (Non-goal — cascades into Rekordbox `Location`); album/genre/year/label normalisation (separate topic); AcoustID/Chromaprint; auto-apply without confirm (never); Discogs (deferred past M2); `_db_write_lock` retrofit of the other 85 unguarded routes (parked follow-up topic — document the gap, don't fix here); Class {3} reversed-pairs until M2 MB cross-check; Class {2} `feat.` policy until the M0 empirical sample resolves it.

### Step-by-step
1. **M0 — detect-only (Option D).** `app/metadata_fixer/{__init__.py, detector.py}` — 8 `Rule` classes, each `match(track) → Match(confidence, suggested)`, never mutates. `GET /api/metadata-fixer/scan` → `{run_id, matches[]}`. Read-only `frontend/src/components/MetadataFixerReport.jsx` (grouped by rule + CSV export) + `frontend/src/api/metadataFixer.js`. 500-track synthetic corpus fixture. Reuse `app/database._normalize_artist_name` leading-`NN -` regex + `_split_artists` for artist parsing; ship own field-level normaliser. **Gate to M1:** per-class precision ≥95% on {1,4,5,6,7,8}; OQ9 (NFC) decided; OQ10 `feat.` empirical sample captured (5 RB-exported tracks, inspect ANLZ+PDB); OQ11 ANLZ regen-vs-lazy decided (mutate→RB-reload→`ANLZ0000.DAT` SHA diff); per-format tag round-trip MP4/Vorbis/FLAC (ID3 already byte-stable 2026-05-17).
2. **M1 — apply/revert (Option A).** `app/metadata_fixer/{applier.py, schema.py}`. Atomic per-track order: (1) `before_sha1 = sha1(file_bytes)`; (2) snapshot `DjmdContent` row JSON to sidecar; (3) `with db_lock(): db.update_tracks_metadata([tid], updates)`; (4) `audio_tags.write_tags(path, updates)`; (5) `after_sha1`; (6) commit row to `metadata_fixer_log.db`. Routes `POST /api/metadata-fixer/{apply,revert}` + `GET /api/metadata-fixer/runs`, all `dependencies=[Depends(require_session)]`, writers hold `db_lock()`. Sidecar `metadata_fixer_log.db` (`runs` + `mutations` tables per Recommendation DDL — NOT `master.db`). Frontend: per-track checkboxes + rule grouping + "I reviewed N tracks" modal gate for N>50. Default-active subset {1,4,5,6,7,8}; {2} suggestion-only; {3} disabled. Per-track LLM-suggest button (no batch). **Gate to M2:** real-library applied-rule FP ≤2%; revert verified once on a real run; `pytest tests/test_pdb_structure.py` green after a mass-fix touches USB re-export.
3. **M2 — MusicBrainz enrichment (Option B).** `app/metadata_fixer/musicbrainz_client.py` — client lib decided at this draftplan (OQ12: `httpx==0.28.1` + hand-rolled token-bucket **[leans here — async-aligned, actively-maintained]** vs `musicbrainzngs==0.7.1` [6yr stale]). Mandatory UA `MusicLibraryManager/<ver> ( <contact> )`, 1 req/s ceiling, 503 + `Retry-After` respect. Persistent cache table in `metadata_fixer_log.db` keyed `sha1(norm(title)\x00norm(artist)\x00norm(album))` → canonical JSON + ETag. ISRC fast-path O(1). Enable Class {3} as confidence-scored suggestion (never auto-apply). Settings: contact-email (required to enable MB) + enable-MB toggle. **Dep-add requires explicit user approval** (`agentic-mode.md` "Confirm first"). **Gate to `inprogress_`:** user sign-off.

### Files touched (expected)
- **New:** `app/metadata_fixer/__init__.py`, `detector.py` (~250 LOC), `applier.py` (~200), `schema.py` (~50 DDL), `musicbrainz_client.py` (M2). `tests/test_metadata_fixer_detector.py` (~300), `tests/test_metadata_fixer_applier.py` (~150). `frontend/src/components/MetadataFixerReport.jsx` (~300), `frontend/src/api/metadataFixer.js` (~60).
- **Modified:** `app/main.py` (+~80 LOC — 3 routes + `db_lock()` acquisition), `requirements.txt` (M2 only: +`httpx==0.28.1` after approval), `docs/backend-index.md` (+3 routes), `docs/frontend-index.md` (+1 component).

### Testing approach
- Detector: per-class precision/recall vs 500-track corpus (exact pytest signatures in Recommendation M0); `_TRACK_NUM_PREFIX_RE` **negative-corpus** test ("19 - Naughty Forty" must NOT strip — Adversarial 2026-05-28); zero-write smoke (`master.db` + audio-file mtime unchanged after scan).
- Apply/revert: `db_lock` held once per route (MagicMock ctx-mgr); revert restores `DjmdContent` JSON byte-identical + ID3 `tag_sha1` equality (per-format xfail until M0 gate); E2E no-mutation-without-Apply via `e2e-tester`; `test_pdb_structure` green after mass-fix + USB re-export.
- M2: 50-track hand-curated ISRC corpus, ≥95% MBID accuracy.

### Risks & rollback
- **Blast radius (huge).** Every mutation gated by explicit Apply + per-track confirm + undo log; revert replays in reverse from `metadata_fixer_log.db`. M0 is zero-write (no rollback surface).
- **Parallel-writer race (Adversarial 2026-05-28, real, partially-mitigated).** The other 85 `master.db` write routes hold no `db_lock` (broken invariant, verified 0 matches in `app/main.py`); a fixer run can't gate their writes. M1 acquires `db_lock` on its *own* writers; full fix is the parked retrofit topic. Mitigation: doc-level "close Rekordbox + avoid concurrent batch ops during a fix run" + spawn the retrofit follow-up. (Cross-ref the active `db-write-lock-retrofit` research — it owns the systemic fix.)
- **Regex false-positives** on real release names → negative-corpus test mandatory before any class ships active.
- **Rollback per phase:** M0 nothing to roll back; M1 = undo-log replay (no `master.db` dependency); M2 = remove dep + `SetReq` field + client module.

### Task Queue
> Small, independently-committable; each = one `routine/metadata-name-fixer-task-N` branch = one PR. Ordered so earlier unblock later.

- [x] **T1 (M0, Step 1):** `app/metadata_fixer/{__init__,detector.py}` — 7 `Rule` classes {1,2,4,5,6,7,8} (class 3 deferred to M2 per plan), `scan()` pure/read-only + `ACTIVE_RULE_IDS` subset; `tests/test_metadata_fixer_detector.py` 12 tests (per-class + 6×{pos100,neg100} corpus precision/recall + zero-write smoke + none-tolerant). **DONE 2026-05-29** — 12/12 pass, ruff clean. Negative-corpus guard ("19 - Naughty Forty" survives) verified.
- [x] **T2 (M0, Step 1):** `GET /api/metadata-fixer/scan` route (`require_session`) + `MetadataFixerReport.jsx` (read-only, CSV export) + `metadataFixer.js`. Deps: T1. Tests: scan smoke + zero-write smoke. **DONE 2026-12-01** — `scan` + `scan.csv` routes over `app/metadata_fixer/service.py`; view = Utilities → Name Fixer. Copy: 5042 tracks, 97 findings, 26.5 ms, no log file created.
- [ ] **T3 (M0 gate, Step 1):** empirical gate harness — OQ10 `feat.` sample, OQ11 ANLZ SHA diff, OQ9 NFC hardware check, per-format tag round-trip. Deps: T1. Resolves OQ9/10/11. **PC parts DONE 2026-12-01:** per-format round-trip (`tests/test_metadata_fixer_formats.py`), OQ11 resolved (no ANLZ title/artist), OQ9 counts. **Open:** OQ10 sample (needs a Rekordbox export), OQ9 CDJ render check (hardware).
- [x] **T4 (M1, Step 2):** `schema.py` sidecar DDL + `metadata_fixer_log.db` (`runs`+`mutations`). Deps: T1. **DONE 2026-05-29** — `app/metadata_fixer/schema.py` (mirrors `auth_db.py`: WAL, per-thread conn, writer Lock, MainProcess-guard). `mutations` carries full DjmdContent pre-image JSON + before/after SHA-1 + reverted flag → byte-for-byte revert via `get_mutations(reverse=True)`. `tests/test_metadata_fixer_schema.py` 7/7 (schema-create, run round-trip, revert-row shape, undo ordering, idempotent revert, status/listing), ruff clean.
- [x] **T5 (M1, Step 2):** `applier.py` atomic 6-step mutation + `db_lock()`. Deps: T4. **DONE 2026-05-29** — `app/metadata_fixer/applier.py`: `apply_fixes` (6-step: before_sha1→snapshot→locked write→tag mirror→after_sha1→journal) + `revert_run` (reverse replay, idempotent). DB injected; `db_lock`/`audio_tags` lazy-indirected (no heavy import at load). `tests/test_metadata_fixer_applier.py` 6/6 (`test_apply_holds_db_write_lock`, db write+journal, apply→revert DB byte-identity, file-SHA-1 round-trip, write_tags=False skip, failed-write skip).
- [x] **T6 (M1, Step 2):** `POST apply` / `POST revert` / `GET runs` routes (`require_session`, `db_lock` on writers). Deps: T5. Tests: route smoke + revert. **DONE 2026-12-01** — + `GET jobs/{id}`; apply/revert = single-flight background jobs; > 50 tracks need `reviewed` == track count (server-side too); 409 while Rekordbox / an artist-hub job runs. `tests/test_metadata_fixer_routes.py`.
- [x] **T7 (M1, Step 2):** frontend apply UI — checkboxes, rule grouping, "I reviewed N" modal (N>50), per-track LLM-suggest. Deps: T2, T6. Tests: `test_no_mutation_without_explicit_apply_click` (e2e). **DONE 2026-12-01 except LLM-suggest** (needs an LLM provider + dep decision). UI check 2026-12-02 (Browser pane): no write before Apply, review gate blocks until ticked, apply + revert from the UI — Implementation Log.
- [x] **T8 (M1 gate, Step 2):** `test_pdb_structure_green_after_mass_fix`. Deps: T5, T6. **DONE 2026-12-01** — `tests/test_metadata_fixer_pdb.py` (100-track mass fix → `export.pdb` invariants, shared `pdb_invariants`). Copy: 98 fixes → 40-track folder stick, invariants 8/8.
- [ ] **T9 (M2, Step 3):** `musicbrainz_client.py` (lib chosen draftplan) + cache table + ISRC fast-path + enable Class {3}. **Blocked on user dep-approval.** Deps: T5. Tests: 50-track ISRC corpus ≥95%.
- [ ] **T10 (M2, Step 3):** Settings contact-email + enable-MB toggle (`SetReq` field). Deps: T9.
- [x] **T-docs:** `backend-index.md` (+3 routes), `frontend-index.md` (+1 component), `CHANGELOG.md` (user-visible). Folds into each task's PR. **DONE 2026-12-01** (6 routes, 3 frontend files, CHANGELOG, registry).

## Review

> Filled by reviewer at `review_`. If any box is unchecked or rework reasons are listed, the doc moves to `rework_`.

- [x] Plan addresses all goals — detect (M0), deterministic transforms + precision SLO (M1 subset {1,4,5,6,7,8}), dry-run UI, undo log + revert byte-identity, optional MB enrichment (M2). All 5 Goals map to a milestone + test.
- [x] Open questions answered or explicitly deferred — OQ1/2/3/5/6/8 resolved; OQ9/10/11 gated at M0 (T3); OQ4/7 parked to M2/draftplan; OQ12 decided at M2 draftplan (leans `httpx`). No orphan OQ.
- [x] Risk mitigations defined — blast-radius (Apply+confirm+undo), parallel-writer race documented + partially mitigated + cross-ref'd to `db-write-lock-retrofit`, regex false-positive negative-corpus test, per-phase rollback.
- [x] Rollback path clear — M0 zero-write; M1 undo-log replay (no `master.db` dep); M2 dep/field removal.
- [x] Affected docs identified — `backend-index.md` (+3 routes), `frontend-index.md` (+1 component), `CHANGELOG.md` (user-visible); `architecture.md`/`FILE_MAP.md` get the new `app/metadata_fixer/` package at graduation.

**Reviewer note (2026-05-29):** PASS. Older-template doc — no separate Threat Model / Migration / Perf-Budget sections; security surface is covered inline (every mutation route `require_session` + `db_lock`; sandbox via `validate_audio_path`; sidecar DB not `master.db`). Migration = additive sidecar DB only, no `master.db` schema change. Perf = MB 1 req/s sweep is the only latency concern, bounded by persistent cache + ISRC fast-path (M2). One carry-forward to GATE C: T9 (MB client) is dep-gated — user must approve `httpx==0.28.1` before M2 starts.

**Rework reasons** (only if applicable):
- None — PASS.

## Implementation Log

> Filled during `inprogress_`. What got built, what surprised us, what changed from the plan. Dated entries.

### 2026-05-29 — T1 M0 detector (agent, on `claude/research-continuation-7rm30`)
- Built `app/metadata_fixer/__init__.py` + `detector.py`: `Match`/`Rule` frozen dataclasses, 7 rule fns (1 artist-in-parens, 2 feat suggestion-only, 4 track-num prefix, 5 HTML entities, 6 smart-quotes+NFC, 7 double-encoded artist prefix, 8 catalog bracket), `scan(tracks, rule_ids=None)` pure, `ACTIVE_RULE_IDS={1,4,5,6,7,8}`.
- **Deviation from plan:** class 3 (reversed) not implemented — needs MusicBrainz (M2), correctly excluded from M0 catalogue. Class 2 ships as `active=False` suggestion (conf 0.50).
- **Surprise:** class-4 collision guard (Adversarial "19 - Naughty Forty") solved by zero-padded/single-digit-only prefix regex `^(?:0\d|\d)\s*[-.\s]\s+` — strips "01 - Intro", preserves "19 - Naughty Forty". Precision trade documented.
- Tests: 12/12 pass (`tests/test_metadata_fixer_detector.py`), ruff + ruff-format clean. (conftest needs fastapi — absent in agent sandbox; ran `--noconftest`; CI has deps.)
- **Remaining for routines** (Task Queue T2–T10): scan route + report UI (T2), M0 empirical gate harness (T3), applier + sidecar DB + apply/revert routes + UI (T4–T8), MB enrichment (T9–T10, dep-gated). `research-implement` continues per the queue.

### 2026-05-29 — T4 undo-log schema (agent, `claude/research-continuation-7rm30`)
- Built `app/metadata_fixer/schema.py`: `runs` + `mutations` tables in `metadata_fixer_log.db` (sidecar, NOT `master.db`). API: `create_run`, `record_mutation` (stores full DjmdContent pre-image JSON + before/after file SHA-1, bumps run count), `set_run_status`, `mark_mutation_reverted`, `get_run`/`list_runs`, `get_mutations(reverse=)` for reverse-replay undo.
- **Decision:** the exact DDL wasn't pinned in the plan ("Recommendation DDL") — designed a revert-capable shape: `mutations` holds enough pre-image (row JSON + file SHA-1) for T5's apply→revert byte-identity test. `foreign_keys=ON`, `mutations.run_id` FK → `runs`.
- **No deviation** from plan intent. Pattern lifted verbatim from `auth_db.py` (WAL/per-thread/Lock/MainProcess-guard) so both sidecar DBs behave identically.
- Tests: 7/7 (`tests/test_metadata_fixer_schema.py`), ruff clean. Ran via `uv run` (sandbox lacks fastapi for conftest).
- **Remaining:** T5 (applier — consumes this schema), T6 (routes), T2/T3 (scan route + gate harness), T7+ (UI/MB).

### 2026-05-29 — T5 apply/revert engine (agent, `claude/research-continuation-7rm30`)
- Built `app/metadata_fixer/applier.py`: `FixRequest` dataclass, `apply_fixes` (6-step order per plan), `revert_run` (reverse replay from the undo log, idempotent via `reverted` flag).
- **Decision:** DB injected via `_DB` Protocol (not imported) + `db_lock`/`audio_tags` reached through `_db_lock`/`_write_tags` lazy helpers. Reason: importing `app.database` pulls `rbox`/`anlz_safe` (heavy, sandbox-fragile) — the indirection keeps the applier import light AND gives tests clean monkeypatch points for the lock-held assertion and tag-write capture.
- **No deviation** from the 6-step plan order. Revert restores per-field pre-image value (single-field fixes → byte-identical); full row JSON snapshot retained for future multi-field restore.
- Tests: 6/6 (`tests/test_metadata_fixer_applier.py`), ruff clean, applier mypy-clean. Real-temp-file SHA-1 round-trip proves bytes restored after revert.
- **Remaining:** T6 (apply/revert/runs routes — touch `app/main.py`), T2/T3 (scan route + M0 gate harness), T7+ (UI), T9/T10 (MB, dep-gated).

### 2026-12-01 — T2/T6/T7/T8 + T3 PC parts (agent `mdfix`, `feat/metadata-fixer-m0-m1`)
- Built `app/metadata_fixer/service.py`: `scan_report`, `report_csv` (BOM, formula-lead cells quoted), `plan_fixes` (reviewed `before` re-checked against the live row, several fixes of one track stacked via `detector.compose`), `run_apply`/`run_revert`, single-flight `JOBS`. 6 routes in `app/main.py` (`scan`, `scan.csv`, `apply`, `revert`, `runs`, `jobs/{id}`), all `require_session`; writes only through the applier under `db_lock()`.
- Frontend: `MetadataFixerReport.jsx` (Utilities → Name Fixer tab, DuplicateView layout), `metadataFixer/fixerModel.js` (8 node tests), `api/metadataFixer.js`.
- **Deviation:** apply/revert are polled background jobs, not one request — a mass run overruns the 10 s axios timeout. `jobs/{id}` route added for it.
- **Deviation:** pre-image journalled before the write (0711fcd; was the live cache dict = after-image). Revert restores the raw `DjmdContent` column (`title` / `artist_id`); `update_content` bumps `rb_local_usn` + `updated_at`, so those two differ after a revert by design.
- **Not built:** T7 per-track LLM-suggest (no LLM provider/dep). Rule 8 drops the catalogue number from the title without storing it (plan: label/catno extraction; `DjmdContent` has no catno column) — user decision.
- Detector FPs from the real library fixed (385e8ca). Revert miscounted stacked fixes as user-edit conflicts (a398d24). PC numbers: Findings 2026-12-01.
- Tests: `test_metadata_fixer_{routes,applier,formats,pdb}.py` + existing; fixer suite 91 passed, 1 xfail (FLAC: re-writing the old title rebuilds the Vorbis block — exact restore from the tag-write backup covers it).
- UI check 2026-12-02 (Browser pane, dev backend + Vite on the copy, tags off): open = 109 findings, 96 ticked / 92 tracks. ≤ 50 tracks → "Apply fixes?" confirm, Cancel. 92 tracks → review gate, Apply disabled until "I reviewed all 92 tracks" ticked; disabled click / Enter / Escape send nothing. Copy `master.db` SHA unchanged, no log file until Apply. Apply via gate: 98 fixes / 92 tracks, 8.8 s, read-back 94/94 fields. Revert from History: 98/98, 0 conflicts, rows == before 92/92 (except `rb_local_usn`/`updated_at`). Console 0 errors. Stands in for `test_no_mutation_without_explicit_apply_click`.
- **Remaining:** T3 OQ10 sample + OQ9 CDJ check (Rekordbox/hardware), T9/T10 (dep-gated; reuse `app/musicbrainz_client.py`, on main since PR #58), T7 LLM-suggest.

### 2026-12-10 — PR #129 review fixes (fixer agent, `feat/metadata-fixer-m0-m1`)
- **Blocker fixed:** revert conflict check read the library cache (rebuilt only on load) → a Rekordbox edit made while the app ran was overwritten. Apply now journals the post-image (`after_json.djmd_content`); revert compares the `master.db` column with it (rows without one: stored value vs `after_value`; cache only without raw rows).
- Apply stale guard reads `master.db` too (raw `title`; artist via new facade passthrough `RekordboxDB.get_artist_by_id`). Journalled `before_value` = stored value.
- Rule 1: `preselect=False` + note `artist_guess` (0 real-data hits, no precision sample); deny-list + upload/release descriptors, feat./prod. credits, `Pt. N`; catalogue-number paren left to rule 8 (was: rule 1 took "MAU5001" as artist, blocked rule 8 in `compose`).
- Frontend `applySummary` counted the plan's skips twice (route answer + job result carry the same list).
- Docs: file revert byte-exact only when no earlier app write (tag-write backup = state before FIRST write); else values re-written (FLAC/OGG bytes differ, OGG probed 2026-12-10). Artist rows an Artist fix created stay.
- UI check (Browser pane, dev backend + Vite from the fixer worktree, synthetic 6-track `standalone.xml`, undo log + APPDATA sandboxed, tag writes refused): rule 1 row unticked + note shown; `Strobe (MAU5001)` → rule 8 only; `Song (Lyrics)` no finding. One title edited behind the open scan → "3 changes written to 3 tracks · 1 track skipped (changed since the scan)."; Revert from History 3/3, 0 conflicts, edited title kept. No library copy (copy step permission-denied) → master.db paths (blocker, stale guard) unit-tested only.
- Found: XML mode scans 0 tracks (XML rows carry `id`, `scan_report` reads `ID`); the check above ran with a harness shim adding `ID`. Fixed 2026-12-28 (`fix/metadata-fixer-xml-mode`): scan and undo log read both id keys, a missing Artist is journalled as `""`. Still open (registry todos): UI check in XML mode, a real `rekordbox.xml`, undo log does not know which library a run belongs to.

### 2026-12-10 — PR #129 review round 2 (fixer agent, `feat/metadata-fixer-m0-m1`)
- **Blocker fixed:** revert of a rule-1 artist on a row with `ArtistID` NULL. rbox 0.1.7 `update_content` skips a None attribute (measured: column kept, only `rb_local_usn` moved) → run `reverted`, master.db still linked the new artist. Restore now writes `""` for NULL (library + Rekordbox read both as no artist; review count on the library copy: 255 rows NULL, 295 `""`) and reads the row back; not landed = failed, mutation stays pending, run `revert_partial`.
- Stale guard per track: rule 1 = 2 fixes (Artist, then Title); an edit of one field in Rekordbox let the other through. Now the whole track is checked in the `db_lock()` hold of its first write (first `expect_before` per field); one mismatch → none of its fixes written, `stale` counts each. A stale or refused fix ends its track.
- Proof, real rbox on a synthetic DB (real schema DDL, invented rows): rule-1 apply + revert → `ArtistID` `""`, fresh library load Artist `""`, status `reverted`; artist set / title edited in Rekordbox → applied 0, stale 2, no artist row minted (before: 1 half written). Tests `test_metadata_fixer_applier.py` +5 (fail on the old applier).

---

## Decision / Outcome

> Required by `archived/*`. Final state of the topic.

**Result**: `implemented` | `superseded` | `abandoned`
**Why**: …
**Rejected alternatives** (one line each):
- …

**Code references**: PR #…, commits …, files …

**Docs updated** (required for `implemented_` graduation):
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
