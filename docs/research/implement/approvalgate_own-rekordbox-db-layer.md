---
slug: own-rekordbox-db-layer
title: Own Rekordbox DB layer — replace rbox with in-house master.db + OneLibrary code
owner: tb
created: 2026-12-02
last_updated: 2026-12-17
tags: [rekordbox, master-db, onelibrary, sqlcipher, dependencies, rbox]
related: [usb-onelibrary-track-limit, library-artist-hub, db-write-lock-retrofit, soundcloud-collection-sync, library-format-converter, smart-playlists-rekordbox-format, metadata-name-fixer]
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
- 2026-12-02 — `research/exploring_` — explore phase 1 done (tiered codebase+web+synthesis × 12 OQs)
- 2026-12-02 — `research/evaluated_` — research verified (adversarial 9 concerns + citation FAIL→re-research→PASS + research-verifier PASS), recommendation = Option A (own in-repo Python layer on `sqlcipher3`)
- 2026-12-02 — `implement/draftplan_` — planning started (Planner → Threat + Migration + Perf → Test-Plan → Task Queue)
- 2026-12-02 — `implement/review_` — Phase 1-4 applied (P + T + M + B + X + Q: 17 steps, TM1-TM15, R1-R75, 18 tasks); Plan-Reviewer round 1
- 2026-12-02 — `implement/rework_` — Plan-Reviewer round 1 REWORK (9 reasons): goals + open questions (gaps 11-13), prior art (backup relation), threat model (cloud sync, restore input), API surface (settings replace + load repair), test plan (usb/history, validate_real_world, restore), task queue (T9 split, T17 deps), dependencies (Schicht-A entry), risks (unknown-schema fallback, POSIX parity-read)
- 2026-12-02 — `implement/review_` — plan revision 2 (P + T + M + B + X + Q re-run on the 9 round-1 reasons + 3 notes + 3 own finds: 17 steps with Step 9 → 9a / 9b / 9c, TM1-TM17, R1-R92, 20 tasks); Plan-Reviewer round 2
- 2026-12-16 — `implement/rework_` — Plan-Reviewer round 2 REWORK (5 reasons, checked against `main` `3a3d804`, 127 commits past the plan's base `2c7bec1`): goals + test plan (parity census missed 4 string-dispatched reads + new facade `get_artist_by_id`), task queue (format-converter rollback reworked on `main` → Step 9b restore claims obsolete; 21 of 91 plan refs moved / changed), task queue (test census 24 gated files), open questions + affected docs (open user decision `eigene-db-schicht-umfang` in `docs/features/_decisions.toml` not mapped), prior art (smart-list write contract of `smart-playlists-rekordbox-format`, PR #140)
- 2026-12-16 — `implement/review_` — plan revision 3 (P + T + M + B + X + Q re-run on the 5 round-2 reasons + 3 notes; refs re-pinned to `main` `3a3d804`; D0 scope decision mapped to `eigene-db-schicht-umfang`; 36-method parity census; smart-list contract for PR #140; 17 steps, TM1-TM17, R1-R96, 20 tasks); Plan-Reviewer round 3
- 2026-12-17 — `implement/approvalgate_` — plan reviewed (P+T+M+B+X+V) + mockup/summary ready, awaiting approval: Plan-Reviewer round 3 PASS against `main` `605c9ac` + open PRs (15 / 15 boxes, 10 non-blocking task notes N1-N10); Approval Summary + backend example (key setup, read-parity run, status fields, one write's master.db footprint, restore, stick)
- 2026-12-17 — `implement/approvalgate_` — PR #142 review round 1 (1 blocker + 3 major, all fixed — `## Review`): backend + stick-writer switches tri-state (stored `auto`, flips = code constants → reach installs that saved settings, R97); backups = 5 newest + 1 per week for 8 weeks + pinned pre-rbdb baseline, disk cost stated (Step 8, R98, PF7); special playlists 100000 / 200000 patched like any node when their XML node exists (Step 6, R38); Approval Summary risks, two keys + source, 7 owner sessions, rollback after T17; merged `main` `ace4f53` (PR #140 landed); still awaiting approval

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
- **Active research:** [inprogress_library-artist-hub](../implement/inprogress_library-artist-hub.md) waves 4+5 (`:266-300`) = rbox Rust-source audit + empirical master.db write table (USN +2 per playlist create, `set_*_id` no bump, `delete_artist` nulls FKs) → reuse as test oracle. [inprogress_db-write-lock-retrofit](inprogress_db-write-lock-retrofit.md) → own layer keeps `db_lock`; shares `app/database.py`. [exploring_soundcloud-collection-sync](../research/exploring_soundcloud-collection-sync.md) OQ7 needs MyTag writes rbox lacks → dependent. [evaluated_library-format-converter](../research/evaluated_library-format-converter.md) path write via rbox `update_content` → dependent. [inprogress_metadata-name-fixer](../implement/inprogress_metadata-name-fixer.md) (T5 on `main`) apply / revert through the facade (`get_content_by_id`, `update_content`, `get_artist_by_id`) → dependent, contract unchanged. **`inprogress_smart-playlists-rekordbox-format`** (PR #140 — https://github.com/SutobeHD/LibraryManagementSystem/pull/140 — on `main` since 2026-12-17 `ace4f53`, approved 2026-12-26, Task 1 in progress) → consumer: its Option C creates smart lists on rbox now and switches edit to an in-place update "when T12 lands"; its facts fix the contract of Steps 6 + 12 (SmartList root `Id` = playlist ID as signed int32, 38 / 38 real lists; rbox writes the rule before the ID exists).
- **Registry:** `rbox-upgrade` (0.1.7 → 0.3.x bump, idea) = same dependency, opposite direction → **overlap — if this doc is approved, `rbox-upgrade` becomes redundant (review → `dropped`)**. `pyrekordbox-upgrade` (PR #26), `phrase-db-writer` (pyrekordbox write spike, unwired), `anlz-parser-simplify` → neighbours.
- **User decisions (`docs/features/_decisions.toml` on `main`):** `eigener-rbox-ersatz` (answered 2026-12-01): "Eigenen Ersatz für rbox schreiben ('Airbox'), damit wir nicht abhängig sind und selbst weiterentwickeln können; eigenes Repo optional." `eigene-db-schicht-umfang` (open since 2026-12-01, feature `rbox-upgrade`): scope A only the missing writes, reads stay on rbox · B full replacement · C own repo as a library; recorded recommendation "A zuerst" (pre-research) → answered at this gate (D0). `live-duplikat-merge` (open): real duplicate merge with delete waits for this layer (T11) → follow-up.
- **Shipped backup code (reused, not duplicated — Step 8):** backup-set family `app/phrase_db_writer.py:105-251` (set = `master.db` + `-wal` + `masterPlaylists6.xml` beside the db, stamp `%Y%m%d-%H%M%S-%f`, prune, restore one set; markers `.phrasebak-`, `.mergebak-` — artist merge `app/artist_store/merge.py:186-190`); format swap `_backup_master_db` `app/library_format_swap.py:789-813` (db + `-wal` + `-shm` → `%APPDATA%/MusicLibraryManager/format-swap-backups/<ts>/` + README, no XML) = **manual emergency backup only** since PR #127 — the rollback undoes a batch per track with `update_content` and never copies the snapshot back (`:1802-1825`); registry `rekordbox-write-backups`: "no general master.db backup — each feature backs up for itself" (`docs/features/rekordbox.toml:65`). No in-app file-level restore exists on `main` (artist-merge revert replays its journal, `app/artist_store/merge.py:1512-1540`). Rev 2: family code moves into `app/rbdb/backup.py`, rbdb session sets = one more family marker `.rbdbbak-`; format-swap snapshot unchanged (fold-in = follow-up).
- **Superseded / abandoned:** none.
- **External precedent:** pyrekordbox (MIT, Python/SQLAlchemy, write support, 0.5.0 2026-10-14), rbox (GPL-3.0-only, Rust/PyO3, 0.3.2 2026-11-28), rekord-ripper (Rust crate, USN read/write), go-rekordbox (MIT, Go, schema 6000), rbxport (exportLibrary.db from schema; facts in `docs/reference/rbxport/export.md`), Deep Symmetry crate-digger (Java, export.pdb/ANLZ only — not master.db). URLs in `## Findings`.

## Problem

"Airbox" (voice input) = `rbox`. Every `master.db` + stick-DB access runs through rbox 0.1.7: third-party, one maintainer, compiled wheel, GPL-3.0-only. App calls 36 of 145 `MasterDb` methods (11 modules; 4 of them by string dispatch, re-counted 2026-12-16 — OQ1 supersede) + 42 `OneLibrary` methods (4 modules). Gaps force workarounds (template DB, half-row trick, process quarantine, WAL hack) and block features (live delete, MyTag/cue/smart-list writes). We cannot fix it ourselves.

## Goals / Non-goals

**Goals**
- G1 — own code reads + writes Rekordbox `master.db` (RB 6.x + 7.x, SQLCipher): every operation the app does today.
- G2 — own writer for stick `exportLibrary.db` (OneLibrary), built from schema: no template, no slot cap, no WAL hack.
- G3 — layer supports what rbox cannot: content delete, MyTag write, cue write, smart-list update, history rows (`djmdHistory`; stick `history` with parent `0`, gap 12), play count (`set_play_count`; stick `djPlayCount`, gap 11), full 64-bit integer columns (gap 13).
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
- **Concurrency:** every `master.db` writer under `_db_write_lock` / `db_lock()` (`app/database.py:26`, `:80`); facade auto-wraps mutators via `_serialised` (`:97`, `:1755`). Live backend opens one rbox handle per thread (`app/live_database.py:51-57`).
- **Data shape — master.db:** SQLCipher 4, one constant key for all installs (pyrekordbox format doc). Playlist tree mirrored in `masterPlaylists6.xml`; missing XML node → playlist gone after RB restart (`app/artist_store/projection.py:18-21`, `app/main.py:1986-1992`). USN counter `agentRegistry.localUpdateCount` (`scripts/validate_real_world.py:98`).
- **Data shape — exportLibrary.db:** SQLCipher 4, own constant key; journal must end `DELETE` / no `-wal` or RB flags the stick corrupted (`app/usb_one_library.py:1224-1236`, `docs/reference/rbxport/export.md:205-208`). export.pdb byte invariants untouched (`coding-rules.md` "Pioneer USB export").
- **Write guard:** writes refused while Rekordbox runs; today via `rbox.is_rekordbox_running()` (`app/main.py:6628-6638`, `app/artist_store/merge.py:253`, `app/phrase_db_writer.py:99`); psutil twin exists (`app/services.py:152-163`).
- **Schicht-A pinning:** `rbox==0.1.7`, `pyrekordbox==0.1.7` (`requirements.txt:34-35`); `sqlalchemy==2.0.49` (`:24`) already clashes with pyrekordbox 0.1.7's `sqlalchemy~=1.4.0` (its dist-info METADATA); `psutil==5.9.8` (`:21`). No SQLCipher binding in `.venv` (`inprogress_usb-onelibrary-track-limit.md:68`). New dep = user decision (`.claude/rules/agentic-mode.md` "Confirm first").
- **CI:** Linux; installs `requirements.txt` minus madmom/essentia/pyrekordbox (`.github/workflows/ci.yml:41-43`). Rekordbox itself cannot run there.
- **Perf / capacity:** library 4719 tracks (`app/anlz_safe.py:146-152`); full content read today one batch; layer must not be slower than rbox on load.
- **Legal (record only — user 2026-12-01: not a criterion now):** rbox GPL-3.0-only (`.venv/Lib/site-packages/rbox/__init__.py:3`), app MIT (`package.json:27`, `docs/reference/rbxport/README.md:5`), pyrekordbox MIT. Key = published constant in several OSS projects.
- **Data safety:** tests never touch the real library; copies only. Agents may not copy `master.db` (permission-blocked 2026-12-02) → Rekordbox-side checks are owner-run.

## Dependencies

| Dep | Kind | Version | License | Schicht-A audit needed? | Why |
|---|---|---|---|---|---|
| `sqlcipher3` (candidate A — picked, OQ8) | py, native wheel | 0.6.5 (2026-11-05) | Zlib — from the GitHub `LICENSE` (API `spdx_id` `Zlib`); PyPI metadata has **no** licence field or classifier | yes — **user decision** (D1); audit below | DB-API 2 binding, SQLCipher built in; cp311 `win_amd64` + `manylinux_2_28_x86_64` wheels |
| `sqlcipher3-wheels` (candidate B — rejected) | py, native wheel | 0.5.7 (2026-01-07) | PyPI licence text "zlib/libpng" | n/a (rejected) | fork of the above; what pyrekordbox ≥ 0.4 depends on; same import name `sqlcipher3` → never install both |
| `apsw-sqlite3mc` (candidate C — rejected) | py, native wheel | 3.54.1.0 (2026-11-16) | APSW licence (zlib-style, or any OSI licence) — GitHub `LICENSE`; PyPI says "OSI Approved" | n/a (rejected) | SQLite3MultipleCiphers with SQLCipher-4 scheme; APSW API, not DB-API |
| `rbox` | py | 0.1.7 → removed | GPL-3.0-only | no (removal) | leaves `requirements.txt` in the last task |
| `pyrekordbox` | py | 0.1.7 (unchanged) | MIT | no | stays for ANLZ reader + MySetting structs |

Exactly one binding gets picked (OQ8). No cargo / npm dep.

**Schicht-A audit — `sqlcipher3==0.6.5` (2026-12-02, agent res-owndb; re-run in the T1 PR):**
- Provenance: PyPI https://pypi.org/project/sqlcipher3/0.6.5/ → repo https://github.com/coleifer/sqlcipher3 (Zlib, not archived, pushed 2026-11-23, 0 open issues). Wheels built by the repo's own GitHub Actions (`cibuildwheel` on tag push, `.github/workflows/wheels.yaml` at tag `0.6.5`), uploaded with an API token — no trusted-publisher attestation.
- Bundled native code at tag `0.6.5`: SQLCipher **4.20.0 community** (`vendor/sqlite3.c` `CIPHER_VERSION_NUMBER`) on SQLite **3.54.1** (`vendor/sqlite3.h` `SQLITE_VERSION`); OpenSSL **3.6.0** via Conan (`conanfile.py`). Compile flags (`vendor/update`) include `SQLITE_DEFAULT_FOREIGN_KEYS=1` → layer sets `PRAGMA foreign_keys` explicitly (Step 1).
- Advisories: OSV query (PyPI ecosystem) 2026-12-02 → 0 for `sqlcipher3`, `sqlcipher3-wheels`, `pysqlcipher3`. NVD check of SQLite 3.54.1 / SQLCipher 4.20.0 / OpenSSL 3.6.0 goes into the T1 PR body.
- Pin + digests (PyPI JSON): `cp311-cp311-win_amd64.whl` 2 570 203 B sha256 `698d58f9ea5d5208bb06ee542678f3aa7921078b3bee8783f7c3fb861910eca6`; `cp311-cp311-manylinux_2_28_x86_64.whl` 7 150 964 B sha256 `140370061e5099d3aa659c6c8cba3e672240abb4b2dd296f85403cefa211c4a1`. T1 checks the installed wheel against these.
- Runtime check: R12 (`PRAGMA cipher_version` = 4.x, no `sqlcipher3-wheels` distribution).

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

### 2026-12-02 — OQ1: rbox call surface = parity target
- **Codebase:** MasterDb opened per thread `app/live_database.py:51-57`; extra opens `app/anlz_safe.py:162`, `app/playcount_sync.py:329`, `app/phrase_generator.py:326`, `app/usb_manager.py:1404`, `:1938`; facade raw handle `app/database.py:1553-1560`. Handle-level census (regex over handle names, 11 modules): **32 MasterDb methods** — 16 writes (`create_artist create_content create_playlist create_playlist_folder create_playlist_song delete_artist delete_playlist delete_playlist_song move_playlist move_playlist_song rename_playlist update_content update_content_{album,artist,genre,key}`), 16 reads (`get_contents`, `get_content_by_id`, `get_cues`, `get_content_cues`, `get_my_tags`, `get_my_tag_contents`, 6 playlist getters, `get_keys`, `get_artist_by_name`, `playlist_xml_path`, `share_directory`). **42 OneLibrary methods** in `app/usb_one_library.py:888`, `app/templates/build_template.py:65`, `app/usb_manager.py:597`, `:913`, `:1359`, `app/main.py:3740`. Helper `rbox.is_rekordbox_running` at `app/main.py:6431`, `app/artist_store/merge.py:253`, `app/artist_store/projection.py:91`, `app/phrase_db_writer.py:99`. ANLZ: `rbox.Anlz` only in excluded dev file `app/analysis_inspector.py:33`; path lookup pure Python (`app/anlz_safe.py:138-159`); grids via pyrekordbox (`:246-252`).
- **Web:** installed stub: `PyMasterDb` 145 public methods, `PyOneLibrary` 138 (`.venv/Lib/site-packages/rbox/_rbox.pyi:1924`, `:3138`).
- **Synthesis:** parity target = 32 + 42 methods + 1 helper. ANLZ already off rbox. Census script reruns per task; `import rbox` count must reach 0.
- **Confidence:** high.

### 2026-12-02 — OQ2: gap ledger (what rbox costs us)
- **Codebase:** (1) `create_content` half rows / `NewContent` unconstructible → template + half-row repair (`app/usb_one_library.py:810-829`, `:1298-1312`, `app/templates/build_template.py:17-27`). (2) `OneLibrary.create` FK-broken → standalone `master.db` is the wrong format (`app/database.py:999-1015`, `docs/features/rekordbox.toml:81`). (3) no content delete → live delete + duplicate merge answer 409 (`app/live_database.py:1289-1295`, `app/main.py:3534-3540`, `docs/features/library.toml:47`, `:253`). (4) no MyTag write (`app/live_database.py:1533-1596`, `library.toml:187`). (5) no cue write → phrase writer unwired (`app/phrase_db_writer.py:4-29`). (6) no smart-list update → SC-side overlay (`app/database.py:1304-1312`, `library.toml:105`). (7) `get_cues` all-or-nothing on one NULL (`app/live_database.py:373-380`). (8) `unwrap()` aborts the process (`app/anlz_safe.py:6-16`, `:142-148`). (9) `update_content_artist` / `set_*_id` skip USN (`app/database.py:1542-1546`). (10) no `close()` → WAL hack (`app/usb_one_library.py:1224-1244`) + rollback over open handles = "hmac check failed" until restart (`library.toml:329`). (11) no play-count field on stick (`app/playcount_sync.py:309-312`, `docs/features/usb.toml:200`). (12) `create_history` parent-id error (`usb.toml:198`). (13) `Analysed` as C long → OverflowError (`app/analysis_db_writer.py:35-38`). (14) XML update silently skipped (`app/artist_store/projection.py:117-138`).
- **Web:** rbox master (0.3.2, 2026-11-28): still no `delete_content`, no cue / MyTag / history / property writer, no smart-list update; `strip_prefix("/").unwrap()` (`database.rs:1411`), `parent().unwrap()` (`:1444`) remain — https://github.com/dylanljones/rbox/blob/master/crates/rbox-masterdb/src/database.rs. 0.3.x: `NewContent` constructible, failed INSERT rolled back, `OneLibrary(path)` takes a directory (`docs/research/implement/inprogress_usb-onelibrary-track-limit.md:59-64`).
- **Synthesis:** 14 gaps: 5 block features (delete, MyTag, cue, smart list, stick play count), 9 cost workaround code + tests. Bump to 0.3.x fixes (1) partly + (10); (3)-(6), (8) stay.
- **Confidence:** high.

### 2026-12-02 — OQ3: SQLCipher + key for master.db (RB 6.x / 7.x)
- **Codebase:** no binding in `.venv` (`inprogress_usb-onelibrary-track-limit.md:68`); `app/phrase_db_writer.py:26-29` names "SQLCipher DBAPI + key" as the blocker; live mode works only because rbox carries key + cipher inside.
- **Web:** master.db = SQLCipher 4, "all databases are encrypted with the same key" — https://pyrekordbox.readthedocs.io/en/latest/formats/db6.html. pyrekordbox opens `sqlite+pysqlcipher://:{key}@/{path}` (only `PRAGMA key`, SQLCipher-4 defaults), key = `deobfuscate(BLOB)`, sanity prefix `402fd` — https://github.com/dylanljones/pyrekordbox/blob/master/pyrekordbox/masterdb/database.py#L118-L186. rekord-ripper: same constants "for rekordbox 6.x and 7.x", env override `REKORDBOX_KEY`, validates with `SELECT count(*) FROM sqlite_master` because a wrong key still "succeeds" — https://docs.rs/crate/rekord-ripper/0.1.0/source/src/db.rs. go-rekordbox: schema 6000, read-tested RB 7.2.4, 7.2.13 same schema version — https://github.com/dvcrn/go-rekordbox.
- **Synthesis:** yes — plain SQLCipher-4 binding + constant key opens RB 6.x/7.x `master.db` (3 independent implementations agree). Own obfuscated constant + config/env override + validation read. pyrekordbox logs the key at DEBUG (`database.py:157`) → our layer never logs it.
- **Confidence:** high up to RB 7.2.13; key rotation = risk (Adversarial).

### 2026-12-02 — OQ4: write invariants the layer must keep
- **Codebase:** wave 5: playlist / folder / song create = USN +2 each, `update_content` bumps `rb_local_usn` + `updated_at`, XML ids hex (`docs/research/implement/inprogress_library-artist-hub.md:287`, `:292`, `:294`). Diff harness: bookkeeping = `updated_at`, `rb_local_usn`; counter = `agentRegistry.localUpdateCount` (`int_1`, `updated_at`) (`scripts/validate_real_world.py:86-98`).
- **Web:** schema dump: 46 tables, IDs `VARCHAR(255)`, **0 FOREIGN KEYs, 0 triggers**, 282 indexes; common columns `UUID, rb_data_status, rb_local_data_status, rb_local_deleted, rb_local_synced, usn, rb_local_usn, created_at NOT NULL, updated_at NOT NULL`; `djmdProperty(DBID, DBVersion, BaseDBDrive, CurrentDBDrive, DeviceID, Reserved1-5)` — https://github.com/dylanljones/rbox/blob/master/crates/rbox-masterdb/src/schema.sql. pyrekordbox: USN +1 per tracked create/update/delete, moved batch shares one USN (`registry.py#L313-L349`); IDs random 28-bit ≥ 100, checked unused (`database.py#L783-L803`); content insert fills `UUID` v4, `MasterDBID` (from `djmdDevice`), `MasterSongID = ID`, `rb_file_id`, `ContentLink`, `DeviceID`, `FileType`, `DateCreated`, `StockDate`, `HotCueAutoLoad` (`database.py#L1918-L1980`); XML NODE `Id` hex, `ParentId` hex / `0`, `Attribute` 0/1/4, `Timestamp` ms, `Lib_Type` 0, `CheckType` 0 (`aux_files.py#L29-L37`); commit refuses while RB runs + syncs XML timestamps (`database.py#L432-L466`). Links under https://github.com/dylanljones/pyrekordbox/blob/master/pyrekordbox/masterdb/. Issues #149 (special playlists 100000/200000 not in XML), #168 (`updated_at` format/timezone must match RB).
- **Synthesis:** 8 rules: one transaction per op; global counter += n, each touched row `rb_local_usn` = its step; RB timestamp format; random unused 28-bit string IDs + UUID v4; referential cleanup by hand (no FK); XML node per playlist mutation; `DBVersion` allowlist; refuse while RB runs.
- **Confidence:** medium-high (RB's own delete semantics unknown → OQ5).

### 2026-12-02 — OQ5: how Rekordbox reacts to foreign writes
- **Codebase:** missing XML node → playlist gone after RB restart (`app/artist_store/projection.py:18-21`; guard `app/main.py:1820-1826`). Writes blocked while RB runs (`app/main.py:6424-6444`); "Rekordbox MUST be closed — it locks master.db" (`app/phrase_db_writer.py:44-46`). Artist-hub's "open Rekordbox against the copy" check (`inprogress_library-artist-hub.md:262`) never ran — no row 5 in the wave-5 table (`:283-294`). No repo record of RB repairing or rejecting a DB after app writes.
- **Web:** pyrekordbox `commit()` raises while RB runs (`database.py#L432-L437`); rekord-ripper's override flag `--i-know-rekordbox-is-open-and-may-corrupt-my-data` (docs.rs link above). pyrekordbox issues show **silent** damage, not repair prompts: #149, #169 (wrong call deleted a track from the library), #209 (move skipped USN), #225 (partial state) — https://github.com/dylanljones/pyrekordbox/issues/169, /209, /225. Pioneer forum snippet: RB keeps 3 automatic backups, one per launch (https://forums.pioneerdj.com/hc/en-us/articles/115005245643 — page returns 403, search snippet only). RB 7.2.12 withdrawn for broken USB export — https://rekordbox.com/en/2026/03/important-notice-regarding-rekordbox-v7212/.
- **Synthesis:** known failure modes are silent (vanishing playlists, unsynced rows, data loss). Must be measured by the owner on a copy: (a) RB delete semantics (hard delete vs `rb_local_deleted`), (b) RB view of new MyTag links / cues / deleted content, (c) whether RB rewrites USN or XML on start → Test Plan "RB-diff" rows.
- **Confidence:** medium (no first-hand observation yet).

### 2026-12-02 — OQ6: stick exportLibrary.db — own writer from schema
- **Codebase:** template with 16 slots mutated via `update_content` (`app/usb_one_library.py:810-829`), half-row growth (`:1298-1312`), WAL hack (`:1224-1244`); template = real stick export, seed rows kept (`app/templates/build_template.py:1-27`; `app/templates/exportLibrary_template.db` 127 KB, encrypted); gap table: rating ×51 vs 0..5, stale placeholder columns, WAL vs DELETE, `myTagMasterDBID` (`docs/reference/rbxport/export.md:457-460`, `:474`).
- **Web:** rbxport builds from schema: SQLCipher 4, 22 tables, `journal_mode=DELETE`, `synchronous=EXTRA`, temp file → one transaction → rename → fsync, `dbVersion "1000"`, seed `menuItem/category/sort` (`docs/reference/rbxport/export.md:201-216`; source https://github.com/chrisle/rbxport). pyrekordbox OneLibrary: own constant key (prefix `r8gd`), row add/delete on an existing DB, **no create-from-schema** — https://github.com/dylanljones/pyrekordbox/blob/master/pyrekordbox/onelibrary/database.py#L104-L122. Sticks carry two formats: CDJ-3000X / OPUS-QUAD / OMNIS-DUO / XDJ-AZ read OneLibrary only; CDJ-3000 / XDJ-XZ read Device Library only — https://weraveyou.com/2026/03/alphatheta-adresses-recent-rekordbox-playlist-compatibility-issues/.
- **Synthesis:** own writer from schema: DDL + seed rows extracted once from our real-export template into a plain SQL fixture (no rbxport code), fresh DB per sync in a temp file, `journal_mode=DELETE`, atomic rename. Removes slot cap, half-row trick, WAL hack, ×51 rating. export.pdb writer stays (CDJ-3000).
- **Confidence:** high (facts); medium on seed-row completeness until a stick test.

### 2026-12-02 — OQ7: language — Python vs Rust
- **Codebase:** "HTTP / orchestration / DB → Python", realtime audio → Rust (`.claude/rules/coding-rules.md:21-22`); sidecar owns `db_lock` (`coding-rules.md:28`); `src-tauri/Cargo.toml` has no SQLite crate; no PyO3 / maturin build in the repo.
- **Web:** Rust route = rusqlite `bundled-sqlcipher` / `bundled-sqlcipher-vendored-openssl` (https://docs.rs/crate/rusqlite/latest/features) + PyO3 wheel — the shape of rbox itself (https://pypi.org/project/rbox/).
- **Synthesis:** Python. Rust either lands in the Tauri process (wrong side: sidecar owns DB + lock) or needs a maturin chain we don't run — and recreates the compiled black box the idea wants gone.
- **Confidence:** high.

### 2026-12-02 — OQ8: SQLCipher binding (Windows py3.11 + Linux CI + PyInstaller)
- **Codebase:** native wheels already pinned (numpy, scipy, rbox); CI pip-installs `requirements.txt` on Linux (`.github/workflows/ci.yml:41-43`); PyInstaller bundles imported packages (`backend.spec:90-94`).
- **Web (PyPI JSON, 2026-12-02):** `sqlcipher3` 0.6.5 (2026-11-05), self-contained since 0.6.2 ("requires no external dependencies"), cp311 `win_amd64` + `manylinux_2_28_x86_64`, Zlib, upstream pushed 2026-11-23 — https://pypi.org/project/sqlcipher3/. `sqlcipher3-wheels` 0.5.7 (2026-01-07), unofficial fork, same import name, what pyrekordbox ≥ 0.4 requires — https://pypi.org/project/sqlcipher3-wheels/. `apsw-sqlite3mc` 3.54.1.0, cp311 win wheel, SQLCipher-4 scheme via `cipher=sqlcipher`, `legacy=4` — https://pypi.org/project/apsw-sqlite3mc/, https://utelle.github.io/SQLite3MultipleCiphers/docs/ciphers/cipher_sqlcipher/. `pysqlcipher3` 1.2.0 sdist only (2023) — https://pypi.org/project/pysqlcipher3/.
- **Synthesis:** `sqlcipher3` (official, DB-API 2 like stdlib `sqlite3`, wheels for all targets). Own AES page codec rejected (re-implements SQLite's pager). Never install `sqlcipher3-wheels` next to it (same package dir) → couples with `pyrekordbox-upgrade`.
- **Confidence:** high on wheels; PyInstaller bundle unverified → Test Plan.

### 2026-12-02 — OQ9: test strategy without Rekordbox in CI
- **Codebase:** `scripts/validate_real_world.py` already does copy → write → whole-DB snapshot diff with a bookkeeping allowlist (`:79-98`, `diff_table` `:250`, `judge_db_diff` `:267`, `snapshot_tables` `:568`, `run_db_write` `:619`); helpers unit-tested (`tests/test_validate_real_world.py`); empirical probe pattern `scripts/dev/rbox_artist_merge_probe.py:15`; real-export fixture gate `tests/test_pdb_structure.py`.
- **Web:** pyrekordbox tests against real RB 5.8.6 / 6.7.7 / 7.0.9 databases (https://pypi.org/project/pyrekordbox/); rbox ships a `rbox-testing` crate (https://github.com/dylanljones/rbox/tree/master/crates).
- **Synthesis:** 4 layers — L1 unit tests on a synthetic encrypted fixture built from the schema DDL (CI); L2 shadow read parity rbox vs layer on a library copy, all tables, row by row; L3 write parity: same op via rbox and via layer on two copies → diff, only bookkeeping values may differ; L4 RB-diff + acceptance: owner does the op in Rekordbox on copy A, app on copy B; checklist "opens without repair" (starts, track count, playlists survive 2 restarts, no prompts).
- **Confidence:** medium-high (L4 needs the owner).

### 2026-12-02 — OQ10: separate repo vs in-repo package
- **Codebase:** internal packages already exist (`app/artist_store/`, `app/metadata_fixer/`); maps + registry track paths (`scripts/regen_maps.py`, `docs/features/*.toml`); one CI workflow (`.github/workflows/ci.yml`).
- **Web:** split later via `git subtree split --prefix` — https://github.com/git/git/blob/master/contrib/subtree/git-subtree.adoc.
- **Synthesis:** in-repo package `app/rbdb/` with a hard boundary (no `app.*` imports, own tests, own README). One PR = code + tests + CI; no cross-repo version pins. Extraction to its own repo / PyPI package stays a one-command step — user's call ("musst du nicht").
- **Confidence:** high (decision); preference open.

### 2026-12-02 — OQ11: migration path off rbox
- **Codebase:** seams: `LiveRekordboxDB.db` (`app/live_database.py:51-57`), facade passthroughs (`app/database.py:1553-1614`), per-module opens (OQ1 list), OneLibrary confined to `app/usb_one_library.py` + reads in `app/usb_manager.py` + `app/main.py:3740`.
- **Web:** — (codebase question).
- **Synthesis:** phases: P0 binding + key + open + schema fingerprint (read-only); P1 shadow reads behind a setting; P2 switch reads; P3 existing writes with bookkeeping (playlists + XML → content updates → artists → imports); P4 new writes (delete, MyTag, cue, smart list, history, play count); P5 OneLibrary writer from schema; P6 remove rbox (`is_rekordbox_running` → psutil, PyInstaller check). Setting `rekordbox_db_backend = rbox | own` makes each phase revertible until P6. ~13 PRs, each S–M; total XL.
- **Confidence:** medium (effort estimate).

### 2026-12-02 — OQ12: prior-art reuse; is adopting pyrekordbox cheaper?
- **Codebase:** pyrekordbox used for ANLZ (`app/anlz_safe.py:240-252`) + MySetting (`app/usb_mysettings.py:51-57`); pinned 0.1.7 needs `sqlalchemy~=1.4.0` (dist-info METADATA) vs pinned `sqlalchemy==2.0.49` (`requirements.txt:24`) → its DB API unusable as installed. rbxport harvested under "facts only" (`docs/reference/rbxport/README.md:5`).
- **Web:** pyrekordbox 0.5.0 (MIT, 2026-10-14, py ≥ 3.11; deps sqlalchemy ≥ 2, sqlcipher3-wheels, numpy, construct, psutil, bidict, dateutil): add/delete tracks, playlists + XML, USN autoincrement, RB 5/6/7 tested — https://pypi.org/project/pyrekordbox/, https://pyrekordbox.readthedocs.io/en/stable/development/changes.html. 0.3.2–0.4.x pulled `frida-tools` (PyPI JSON). Registry buffer = **class attribute** shared by all instances (`registry.py#L40-L42`); key logged at DEBUG; data-loss bugs #169, #225. Same maintainer as rbox (github.com/dylanljones). go-rekordbox MIT; crate-digger = export/ANLZ only, Java — https://github.com/Deep-Symmetry/crate-digger.
- **Synthesis:** facts from all; MIT code (pyrekordbox models / registry logic) adaptable with attribution; GPL code never. Adopting pyrekordbox 0.5 = cheaper (M vs XL) but keeps a one-maintainer dependency + ORM weight + shared state; misses "komplett selber" → Option B.
- **Confidence:** high.

### 2026-12-02 — OQ4 (supersedes 2026-12-02 OQ4 following citation failure)
- **Codebase:** as before; harness range corrected: `BOOKKEEPING_COLUMNS = {updated_at, rb_local_usn}` → `USN_COUNTER = agentRegistry.localUpdateCount (int_1, updated_at)` = `scripts/validate_real_world.py:83-98` (old entry cited `:86-98`, missing `:83`).
- **Web:** unchanged; rbox links now point at the default branch `main` (`master` redirects): https://github.com/dylanljones/rbox/blob/main/crates/rbox-masterdb/src/schema.sql.
- **Synthesis:** unchanged — 8 rules. Plus one from OQ5 (below): deletes hard-delete the row **and** its rows in 13 `ContentID` tables, counter bumped.
- **Confidence:** medium-high.

### 2026-12-02 — OQ5 (supersedes 2026-12-02 OQ5 following citation failure; deepened)
- **Codebase:** as before (XML guard, write guard, artist-hub check 5 never ran). `rb_local_deleted` semantics marked unknown in our own audit (`docs/research/implement/inprogress_library-artist-hub.md:277`).
- **Web:** corrected: the Pioneer page loads (redirect to "How to create a cloud database for rekordbox (beta)"); its "creates a backup every time you launch … keeps 3 copies" sentence sits in a **rekordbox 5** guide (`datafile.edb`) → not evidence for RB 6/7 `master.db`; the same guide reports RB deleting the database folder after a location change — https://forums.pioneerdj.com/hc/en-us/articles/115005245643-How-to-create-a-cloud-database-for-rekordbox-beta. New: rekordbox-library-fixer writes `master.db` directly (dedupe, relocate, dead-entry removal), Rekordbox closed, verified backup, counter bumped "so it notices the change on next launch"; its writer notes **"marking `rb_local_deleted` left the tracks visible in rekordbox"** → hard delete of `djmdContent` + rows in 13 `ContentID` tables (`contentActiveCensor, contentCue, contentFile, djmdActiveCensor, djmdCue, djmdMixerParam, djmdSongHistory, djmdSongHotCueBanklist, djmdSongMyTag, djmdSongPlaylist, djmdSongRelatedTracks, djmdSongSampler, djmdSongTagList`) — https://github.com/koraysels/rekordbox-library-fixer/blob/main/src/main/rekordboxDbWriter.ts#L69-L129, README https://github.com/koraysels/rekordbox-library-fixer. Custom licence → facts only.
- **Synthesis:** a third-party tool proves RB 6/7 accepts external hard deletes + relocations when RB is closed and the counter moves; tombstones don't hide tracks. Still unmeasured by us: RB's own delete footprint (does RB itself hard-delete? clean all 13 tables?), RB view of new MyTag links / cues → owner RB-diff rows stay.
- **Confidence:** medium.

### 2026-12-16 — OQ1 (supersedes 2026-12-02 OQ1 following Plan-Reviewer round 2 census re-run)
- **Codebase (`2c7bec1` and `main` `3a3d804`):** the handle regex missed string dispatch: `_NameLookup(db, bulk, single)` (`app/usb_manager.py:1159-1193`) calls `get_artists` + `get_artist_by_id` (`:1422`, `:1991`) and `get_albums` + `get_album_by_id` (`:1992`) on a MasterDb handle; bulk failure → per-id fallback, per-id failure → `""` (`:1178-1180`, `:1189-1192`). `main` adds facade passthrough `get_artist_by_id` (`app/database.py:1593-1599`) for `app/metadata_fixer/applier.py` (facade caller: `get_content_by_id` `:242`, `get_artist_by_id` `:279`, `update_content` + revert `:497`, `:560-575`). `get_content_anlz_paths` appears only in `app/anlz_safe.py` docstrings (`:13`, `:142`) → not a call. Unchanged on `main`: 16 writes, 42 OneLibrary methods, 18 `import rbox` lines in 13 `app/` files + 5 in 4 `scripts/` files (2 top-level: `app/analysis_inspector.py:2`, `scripts/dev/safe_format_swap.py:45`).
- **Web:** stub `PyMasterDb.get_artists` / `get_artist_by_id` / `get_albums` / `get_album_by_id` (`.venv/Lib/site-packages/rbox/_rbox.pyi:2003`, `:2007`, `:2037`, `:2041`).
- **Synthesis:** parity target = **36 MasterDb methods** (16 writes + 20 reads) + 42 OneLibrary + 1 helper. Census = handle-call regex **plus** string-literal scan of method names; re-run at every task start (`main` keeps adding callers — `metadata_fixer` since 2026-12-02).
- **Confidence:** high.

## Adversarial Findings

### 2026-12-02
- **A1 — Weak assumption (OQ3):** key stays constant. AlphaTheta can rotate it in any update; rekord-ripper calls it possibly "stale", rekordbox-library-fixer asks users to paste a new one. Without rbox there is no fallback → layer dead until patched. Carry: config/env override + validation read + clear error.
- **A2 — Weak assumption (OQ4):** "8 rules" complete. 0 FK / 0 triggers → RB's integrity rules live in its binary; unknown ones (`TrackNo` density, `contentCue`/`contentFile` mirrors, cloud flags) show only when RB misbehaves. Carry: RB-diff per write op before it is enabled.
- **A3 — Failure mode (OQ5):** damage is silent (vanished playlists, sync conflicts), invisible to CI, noticed weeks later. pyrekordbox still shipped #169 / #209 / #225 after years. Carry: verified backup set (db + wal + XML) per write session, parity diff gate, op log.
- **A4 — Failure mode (OQ6):** stick DB from schema with a wrong seed row / `property` breaks browsing on OneLibrary-only players; even RB 7.2.12 broke sticks. Hardware tests deferred. Carry: template path stays as fallback until a stick check passes.
- **A5 — Counter-example (OQ5, OQ12):** fixer's tombstone delete failed (tracks stayed visible) → G3 delete must copy measured RB behaviour, not guesses.
- **A6 — Weak assumption (OQ8):** `sqlcipher3` + a later pyrekordbox ≥ 0.4 (`sqlcipher3-wheels`) clash on import name → pins pyrekordbox ≤ 0.3 or forces one shared binding.
- **A7 — Effort (OQ11):** the 11 touched modules hold 13,847 lines; `app/live_database.py` alone 60 rbox/db call lines; `app/usb_one_library.py` 2,063 lines. Two backends during migration double the test matrix. XL is a floor.
- **A8 — Weak assumption (OQ9):** "owner tests a copy" — RB opens `%APPDATA%/Pioneer/rekordbox/master.db`; testing a copy means swapping the real folder, and an RB-5 guide reports RB wiping the folder after a location change. Carry: scripted, verified full-folder backup + swap + restore, or a second Windows account.
- **A9 — Legal (record only):** shipping the key = circumvention risk in some jurisdictions. Fixer injects it at build time, never in the repo — pattern to copy.

## Citation Quality

### 2026-12-02 — FAIL (2 of 122)
- Method: script resolved every `file:line` (exists + range) and fetched every URL; load-bearing refs re-read for meaning; upstream lines re-checked on current branches via `gh api`.
- PASS: OQ1, OQ2, OQ3, OQ6–OQ12 — all refs + URLs verified (3 GitHub 503s were transient, 200 on retry; rbox `blob/master` redirects to `main`).
- FAIL: OQ4 — `scripts/validate_real_world.py:86-98` misses `BOOKKEEPING_COLUMNS` at `:83`.
- FAIL: OQ5 — Pioneer page claimed "403, snippet only"; it loads, and the backup sentence describes rekordbox 5 (`datafile.edb`), not RB 6/7.
- Action: OQ4 + OQ5 re-researched, superseding entries appended.

### 2026-12-02 — PASS (re-check after supersede)
- OQ4 `:83-98` covers both constants. OQ5 Pioneer URL = final URL, claim re-scoped to RB 5; fixer writer `#L69-L129` holds `CONTENT_TABLES` (`:69`) + the "marking `rb_local_deleted` left the tracks visible" note (`:91`) on `main`.

---

> ↓ Stage 2 phase 2 (autonomous; no user gate) — `research-explore` deepens findings, runs Adversarial + Citation verifiers, then the Research-Verifier gates the whole body before Options-Synthesis advances the doc to `evaluated_`.

## Research Verification

### 2026-12-02 — PASS
- Coverage: 12/12 OQs answered (OQ4 + OQ5 via superseding entries). Low/medium items (OQ5 RB footprint, OQ11 effort) carried as owner-measured test rows + phased plan, not open questions.
- Consistency: OQ1 counts = Problem; OQ8 pick = Dependencies candidate A; OQ6 stick writer = absorbed usb-onelibrary Option B; OQ7 Python = stack rule.
- Citation quality: FAIL → re-research → PASS (see above).
- Adversarial: A1 key override, A2 RB-diff gate, A3 backups + diff gate, A4 template fallback, A5 measured delete, A6 binding coupling to `pyrekordbox-upgrade`, A7 phased + backend switch, A8 scripted swap/restore, A9 key not in repo → all carried into Options / Recommendation.

## Options Considered

### Option A — own in-repo Python layer `app/rbdb/` on `sqlcipher3`
- Sketch: package with hard boundary: `connection` (key, open, validate, close, schema fingerprint), `bookkeeping` (USN, timestamps, IDs, UUID), `playlist_xml`, typed row dataclasses + per-table ops (content, playlists, MyTags, cues, history, artist/album/genre/key/label), `onelib` stick writer from a schema fixture; adapter behind `LiveRekordboxDB` with setting `rekordbox_db_backend = rbox | own` until rbox leaves.
- Pros: full control, every gap closable (OQ2); no compiled black box; plain SQL under `db_lock`, explicit connection lifecycle (fixes rollback-over-open-handles); MIT, Python stack (OQ7); stick writer loses slot cap + WAL hack (OQ6).
- Cons (Adversarial 2026-12-02): XL (A7); every RB rule ours to get right, silent damage possible (A2, A3); new native dep; key rotation (A1); RB-side proof needs the owner (A8).
- Effort: XL (~14 PRs, each S–M). Risk: medium-high → medium with switch + parity diff + backups.
- Prior-art match: `usb-onelibrary-track-limit` Option B (stick); `library-artist-hub` waves 4–5 (oracle).

### Option B — adopt pyrekordbox 0.5 for master.db, own stick writer
- Sketch: bump `pyrekordbox` 0.1.7 → 0.5.0 (+ `sqlcipher3-wheels`); route live reads/writes through its ORM; stick writer still own from schema (pyrekordbox cannot create one).
- Pros: M–L; writes + USN + XML exist and are community-tested on RB 5/6/7 (OQ12); MIT → forkable later; also unblocks `phrase-db-writer`.
- Cons (Adversarial 2026-12-02): still a one-maintainer dependency (same maintainer as rbox); class-level registry buffer not thread-safe, key logged at DEBUG, data-loss bug history (A3); dependency churn (`frida-tools` in 0.3.2–0.4.x); misses "komplett selber"; binding choice forced (A6).
- Effort: M–L. Risk: medium.
- Prior-art match: `pyrekordbox-upgrade` (registry), `phrase-db-writer` spike.

### Option C — bump rbox 0.1.7 → 0.3.x (registry `rbox-upgrade`)
- Sketch: as in the registry todo list; keep template writer.
- Pros: S–M; `NewContent` + `insert_content`, close methods.
- Cons (Adversarial 2026-12-02): delete / MyTag / cue / smart-list / history writes still absent upstream (OQ2); `unwrap()` aborts stay; key rotation breaks it too and the fix waits on an upstream release (A1); `set_*_id` already writes without USN — silent-damage class exists today (A3); GPL-3.0-only, compiled — the dependency the idea wants gone.
- Effort: S–M. Risk: low-medium, gaps unsolved.
- Prior-art match: `rbox-upgrade`.

### Option D — fork rbox (Rust) and maintain the fork
- Sketch: fork dylanljones/rbox, add missing writers, publish own wheels via maturin.
- Pros: starts from 600+ commits of working Rust.
- Cons (Adversarial 2026-12-02): Rust + PyO3 + maturin chain we don't run (OQ7); breaks "DB → Python"; GPL-3.0-only copyleft on an MIT app (record only); same opaque binary for the Python team; key + RB rules still ours (A1, A2); effort of owning 600+ commits (A7).
- Effort: L–XL. Risk: high.
- Prior-art match: novel.

## Recommendation

Option A. Matches the idea (own code, own further development) at the cost of XL effort, made safe by a backend switch, a parity diff harness and owner RB-diff runs. Stick writer (P5) can start early — independent of master.db work.

Commit blockers (user): (1) new dependency `sqlcipher3` 0.6.5 (Schicht-A audit); (2) in-repo package (default) vs own repo; (3) key policy — obfuscated constant in code vs build-time injection (A9); (4) owner time for RB-diff + "opens without repair" runs on a swapped library copy (A8).

OQ → Finding: OQ1–OQ12 each answered by the same-numbered Finding (OQ4 + OQ5 by their superseding entries).

---

> ↓ Stage 3 — `implement/draftplan_`. `research-plan` fills Implementation Plan + Task Queue via 5 agents (Planner, Threat-Modeller, Migration, Perf-Budget, Test-Plan). Reviewer fills Review. On Review PASS, the Mockup+Summary-Agent fills `## Approval Summary` + `## Mockup`, then advances to `approvalgate_`.

## Implementation Plan

**Revision 3.1 (2026-12-17)** — PR #142 review round 1 (1 blocker + 3 major, `## Review`), fixer pass: Steps 2, 4, 6, 8, 9a, 9c, 10, 14, 17, D3, D4, Risks, Threat Model (TM2, TM14, TM15), Migration Path, API surface, Telemetry, PF7, R38, R41, R44, R46, R74, R76 reworked; R97 + R98 added; T1, T8, T9a, T10, T14b, T17 updated. New code refs pinned to `3a3d804` like the rest (re-checked on `ace4f53`: same lines + 4 in `app/main.py` ≥ `:474`, N3).

**Revision 3 (2026-12-16)** — rework of revision 2 after Plan-Reviewer round 2 (5 reasons + 3 notes, `## Review`), checked against `main` `3a3d804`. Agent res-owndb re-ran the research-plan roles in sequence (no sub-agents): P → T + M + B → X → P (Task Queue). **Ref pinning:** every `file:line` from `## Prior Art` to `## Task Queue` (except `## Findings` … `## Recommendation`, dated 2026-12-02 = historical at `2c7bec1`) points at `main` `3a3d804`; each moved block re-found by exact text (drift script), the 4 changed blocks re-read.

**Revision 2 (2026-12-02)** — rework of revision 1 (first plan from `## Recommendation`, Option A) after Plan-Reviewer round 1 (9 reasons + 3 notes, `## Review`). Agent res-owndb re-ran the research-plan roles in sequence (no sub-agents): Planner pass 1 (P) → Threat-Modeller (T) + Migration (M) + Perf-Budget (B) → Test-Plan (X) → Planner pass 2 (Task Queue). Every role addressed the reasons for its section. Codebase line refs re-checked on `1f0cdc1` (code = `2c7bec1`, `main` unchanged since).

#### Rework resolution (round 2 → revision 3)
| # | Round-2 reason | Resolution | Where |
|---|---|---|---|
| 1 | parity census missed `_NameLookup` string dispatch (`get_artists`, `get_artist_by_id`, `get_albums`, `get_album_by_id`) + `main`'s facade `get_artist_by_id` / `metadata_fixer` caller | census = handle regex + string-literal scan, re-run at each task start; parity target 36 MasterDb methods (20 reads); USB name lookup + metadata-fixer snapshot / revert tested on the rbdb fixture | OQ1 supersede, Problem, Step 3, Step 9b, R21, R93, R94, T3, T9b |
| 2 | refs pinned to `2c7bec1`; format-converter rollback reworked on `main` (per-track `update_content`, snapshot never copied back), artist-merge revert = journal replay → no in-app file restore | refs re-pinned to `main` `3a3d804`; `close_all()` runs on unload / mode switch / shutdown + owner restore only, a future in-app file restore must call it (helper `restore_master_db` keeps the guard); gap 10 trace + Prior Art + Out list + Files touched updated | Prior Art, Gap trace, Step 9b, Files touched, R47, R89 |
| 3 | test census stale | `main`: 24 `importorskip("rbox")` files (8 `rbox.OneLibrary(` oracles; new `tests/test_soundcloud_downloader.py`), 37 more files mention rbox (6 fake-module, rbox-shaped fake handles, guard patches, docstrings); exact list = `rbdb_tool.py census --tests` at T15 start | Own finds, Step 15, Files touched, R68, R69, T15 |
| 4 | open user decision `eigene-db-schicht-umfang` unmapped | gate decision **D0** = that entry (A / B / C), plan = B; why not "A zuerst"; what A-first would change; answer path in T1 (`docs/features/_decisions.toml`) | Prior Art, Gate decisions, Affected docs, T1 |
| 5 | smart-list contract of `smart-playlists-rekordbox-format` (PR #140) missing | `create_playlist_node` (rbox signature) in T6: ID drawn first, SmartList root `Id` = ID as signed int32; `update_smart_list` in place (ID, UUID, parent, seq kept; root `Id` forced; XML node Timestamp only) in T12; census picks up the consumer's `create_playlist_node` calls | Prior Art, Steps 6, 12, R95, R96, T6, T12 |
| n1 | R40 / R17 / R67 lack TM back-reference | Covers columns name TM3 / TM8 / TM9 | Test Plan |
| n2 | which tree refs point at | stated above (ref pinning) | header |
| n3 | census drifts while the migration runs | per-task census rule + R21 on the live method set | Step 3, Risks |

#### Rework resolution (round 1 → revision 2)
| # | Round-1 reason | Resolution | Where |
|---|---|---|---|
| 1 | gaps 11-13 untraced; G3 play count = master.db only | gap trace table (all 14 gaps → step / test / out); builder writes `djPlayCount` + `history` with parent `0`; INTEGER columns full 64-bit | G3, Gap trace, Steps 3, 14, R83, R84, R92 |
| 2 | settings replace + strict `Literal` → every UI save 422s on a bad stored value | keys declared `Literal[…] \| None = None` (null = default, like `analysis_depth`); `SettingsManager.load()` repairs invalid / null values to the default + WARNING | Step 9a, API surface, TM15, R76 |
| 3 | no threat for an online Rekordbox with Cloud Library Sync during sandbox / RB-diff | TM16: sandbox runs offline only (tool checks adapters before + during), Pioneer folders fingerprinted outside the swap, restore before reconnecting | Step 10, TM16, R81, R82 |
| 4 | test gaps: `/api/usb/history`, `validate_real_world` raw snapshot, `restore <stamp>` input | route smoke on a builder stick; snapshot test on the rbdb fixture; restore takes `<family> <stamp>`, both allowlisted, no path argument | Steps 8, 16, TM14, R78-R80 |
| 5 | T9 too big; T17 needlessly after T11 / T12 | T9 → T9a (switch + settings + status), T9b (open sites + closable handle), T9c (release key injection); T17 dep = T10, T13-T16 | Task Queue |
| 6 | unknown schema: `own` read-only while a missing key falls back | until T17, unknown schema falls back to rbox like a missing / wrong key; after T17 read-only | Step 9a, Risks, R77 |
| 7 | Schicht-A entry incomplete | provenance, licence source, bundled SQLCipher / SQLite / OpenSSL versions, OSV result, wheel digests | Dependencies |
| 8 | third `master.db` backup path unexplained | no third path: family code moves into `app/rbdb/backup.py`, rbdb = family `.rbdbbak-`; phrase / merge callers unchanged; format-swap backup = follow-up | Prior Art, Step 8, R41-R43, R88 |
| 9 | parity-read: two engines on one file, Windows-only safe | every tool opens one engine per file: parity-read / parity-write work on separate copies A / B; rbox opens builder output only after rbdb closed it | Steps 4, 8, R86, R61 |
| n1 | key prompt | `key set` reads via `getpass` / stdin pipe only; a value in argv is refused | Step 4, R87 |
| n2 | `cipher_compatibility` order | `PRAGMA key` → `PRAGMA cipher_compatibility = 4` → anything else | Step 1 |
| n3 | backup keyed like the source | sets are byte copies of the encrypted files (same key by construction); verify opens a temp copy with the same key + compatibility | Step 8 |
| F1 | (own find) rev 1 close-on-unload unreachable: per-thread handles opened with `check_same_thread=True` cannot be closed from another thread (`ProgrammingError`, verified py 3.11.15) and FastAPI sync routes run on reused pool threads | rbdb live access = one shared handle per file + internal lock, `close_all()` | Steps 3, 9b, TM8, TM12, R4, R47, R89 |
| F2 | (own find) binding compiled with `SQLITE_DEFAULT_FOREIGN_KEYS=1` | `foreign_keys` set explicitly; builder checks `foreign_key_check` | Steps 1, 14, R90 |
| F3 | (own find) stick DB = external media read by the app | reader hardening: `mode=ro`, `query_only`, `trusted_schema = OFF` | Step 13, TM17, R85 |

**Own finds during planning (FIND pass — not in `## Findings`; rev 2 verified on `2c7bec1`, rev 3 re-verified on `main` `3a3d804`):**
- 24 test files gate on `pytest.importorskip("rbox")` on `main` (13 with the reason "pyrekordbox not installed on this platform", 2 with "app.main needs rbox" — `tests/test_soundcloud_downloader.py`, new since `2c7bec1` —, 10 without a reason); 8 of them read the stick through `rbox.OneLibrary(...)` as test oracle (e.g. `tests/test_onelibrary_track_limit.py:19`, `:94`, `tests/test_usb_export_fields.py:22`, `:86`). 37 more test files mention rbox without the gate (census 2026-12-16): 6 inject a fake `rbox` module (e.g. `tests/test_usb_lookup_batching.py`, `tests/test_usb_relocate.py`, `tests/test_rekordbox_running_guard.py`), others carry rbox-shaped fake handles (e.g. `tests/test_live_playlist_b11.py`, `tests/test_library_format_swap.py`, `tests/test_metadata_fixer_applier.py`), patch the rbox-based guard (e.g. `tests/test_track_delete_routes.py`) or name rbox in docstrings only; rev 2's split (14 fake / 8 guard) came from a different pattern set → `rbdb_tool.py census --tests` prints the exact edit list at T15 start. Removing rbox without touching them → the first group skips silently (CI stays green), the others patch a module nobody imports → Step 15 runs **before** removal.
- `backend.spec` bundles one data file only (`app/data/genre_atlas.json`, `:158`); no `app/templates/` entry, Tauri has no `resources` → the packaged sidecar most likely ships **without** `exportLibrary_template.db` (`app/usb_one_library.py:794`) — unverified, no frozen build run. Own stick schema lives in `.py` modules → bundled by `collect_submodules('app')` (`backend.spec:155`).
- psutil twin `SystemGuard.is_rekordbox_running` matches any name containing "rekordbox" (`app/services.py:152-163`) and its test asserts `RekordboxAgent.exe` counts as running (`tests/test_services.py:310-319`); rbox (live guard today, `app/main.py:6628-6638`) and pyrekordbox match the main process only — https://github.com/dylanljones/rbox/blob/main/crates/rbox-core/src/process.rs (GPL → fact only), https://github.com/dylanljones/pyrekordbox/blob/master/pyrekordbox/utils.py#L50-L114. Own guard copies the rbox rule, not the twin.
- `app/config.py:12` `DB_KEY = os.getenv("REKORDBOX_DB_KEY", "")` has no reader (dead) → env name reused for the key override.
- pyrekordbox `datetime_to_str` drops the seconds when microsecond = 0: `2025-04-12 19:11 +00:00` (re-run locally 2026-12-02; source https://github.com/dylanljones/pyrekordbox/blob/master/pyrekordbox/masterdb/models.py#L120-L126). RB format = `YYYY-MM-DD HH:MM:SS.SSS +00:00` (`models.py#L152-L168`) → own formatter writes ms explicitly (R8).
- pyrekordbox ID rules (MIT, facts): `djmdSongPlaylist.ID` = `uuid4` string, content / playlist / artist / album / genre / label = random 28-bit ≥ 100, unused; content insert takes `ContentLink` from `djmdMenuItems(Name='TRACK').rb_local_usn` — https://github.com/dylanljones/pyrekordbox/blob/master/pyrekordbox/masterdb/database.py#L783-L803, `#L855-L868`, `#L1954-L1990`.
- go-rekordbox `db/schema.sql` (MIT, schema 6000, RB 7.2.4 / 7.2.13) has the same 46 tables + 282 indexes as rbox `schema.sql` (counted 2026-12-02) → MIT source for CI fixture DDL — https://github.com/dvcrn/go-rekordbox/blob/main/db/schema.sql.
- Two SQLite copies (rbox's + `sqlcipher3`'s) in one process must never open the **same** file read-write: on POSIX one copy's `close()` drops the other's locks — https://www.sqlite.org/howtocorrupt.html §2.3. Windows uses per-handle locks; CI is Linux → the factory opens a file with exactly one engine (Step 9b) and the parity tools work on separate copies (Steps 4, 8).
- Registry: "no general master.db backup — each feature backs up for itself" (`docs/features/rekordbox.toml:65`); the format-converter rollback once copied its snapshot over open connections and failed on `-shm` (PC 2026-11-28); since PR #127 it undoes a batch per track with `update_content` and the snapshot is a manual emergency backup only (`app/library_format_swap.py:789-813`, `:1802-1825`) → no in-app file-level restore exists on `main`. Rev 2 Step 8 reuses the shipped backup-set family (`app/phrase_db_writer.py:105-251`) instead of a SQLCipher-backup-API path; CLI restore only with app + Rekordbox closed; any future in-app file restore closes rbdb handles first (Step 9b).
- `SetReq` (`app/main.py:474-478`, `extra=allow`, `strict`) + `POST /api/settings` writes `model_dump()` + extras over the whole file (`:5461-5468`); the Settings view posts back the whole GET payload (`frontend/src/components/SettingsView.jsx:136-170`; `WaveformEditor.jsx:178-179` posts `{...curr.data, waveform_visual_mode}`) → a stored value outside a strict `Literal` blocks every save unless load repairs it (pattern `app/services.py:964-968`); and since `load()` = `{**DEFAULT, **stored}` (`:963`) feeds that GET, the first save freezes the then-current default into settings.json — a later `DEFAULT` change never reaches that install (PR #142 review 1 → tri-state `auto`, Step 9a).
- Stick gaps re-checked: rbox OneLibrary `Content` has no play-count field (`.venv/Lib/site-packages/rbox/_rbox.pyi:2640-2732`) while the stick schema has `djPlayCount` (`docs/reference/rbxport/export.md:213`); export.pdb rows read `getattr(c, "play_count", 0)` (`app/usb_one_library.py:1637`) → always 0. rbox's own stub documents history `parent_id` `0` = top level (`.venv/Lib/site-packages/rbox/_rbox.pyi:2899-2900`), yet `create_history` fails with "Invalid parent ID: 0" (`docs/features/usb.toml:198`). `REKORDBOX_ANALYSED = 105` is Rekordbox's own value (`app/analysis_db_writer.py:34-37`) — the C-long overflow is rbox's, not the data's.
- Both published keys are 64 characters and match the Step 1 allowlist (master hex, OneLibrary alphanumeric; checked 2026-12-02 from pyrekordbox's MIT blobs, values not recorded).

### Scope
- **In:** package `app/rbdb/` (connection, key chain, schema + fingerprint, rows, reads, bookkeeping, writes at parity with the 16 census writes, new writes G3, `masterPlaylists6.xml`, backup-set family (moved, + session family), guard, OneLibrary reader + builder from schema incl. `djPlayCount` + history rows); app-side backend switch; call-site migration (18 `import rbox` sites in `app/`, 5 in `scripts/`); test-gate migration; owner CLI `scripts/rbdb_tool.py` (key, schema capture, census, read / write parity, RB sandbox, RB-diff, restore, OneLibrary extraction); rbox removal + packaging + docs.
- **Out (follow-ups the layer enables — registry `idea` / `todo` in T17, not built here):** live track delete + duplicate merge routes (409 today, `app/main.py:3690-3714`; user decision `live-duplikat-merge` option B waits for T11); MyTag editor; cue write-back from the editor; smart-list editor; `phrase-db-writer` on rbdb; stick history carry-over — read the old stick history before a rebuild, write it back with the Step 14 history rows (lost on every sync today, `docs/features/usb.toml:198`); CDJ plays from stick history into the play-count diff (`usb.toml:197`); stick rating 0..5 + `myTagMasterDBID` (`docs/reference/rbxport/export.md:458`, `:474`); format-swap emergency snapshot folded into the backup-set family (snapshots are never pruned today — registry `format-converter` todo); standalone `master.db` from nothing; pyrekordbox removal (ANLZ / MySetting); own git repo / PyPI package (D2).

#### Gap trace (OQ2 ledger → plan)
| Gap | Closed by | Test | Left for a follow-up |
|---|---|---|---|
| 1 `create_content` half rows / template | Steps 7, 14 | R33, R64 | — |
| 2 `OneLibrary.create` → wrong standalone format | Step 16 refuses with a clear log line | R72 | standalone `master.db` from nothing (Out) |
| 3 no content delete | Step 11 layer API | R53, R55 | delete + merge routes (Out) |
| 4 no MyTag write | Step 11 layer API | R54, R55 | MyTag editor (Out) |
| 5 no cue write | Step 12 layer API | R56, R59 | editor write-back, `phrase-db-writer` on rbdb (Out) |
| 6 no smart-list update | Step 12 layer API | R57, R59 | smart-list editor (Out) |
| 7 `get_cues` all-or-nothing | Step 3 per-row decode | R18 | — |
| 8 `unwrap()` aborts | Step 3 (Python exceptions, empty-path helpers) | R18, R19 | — |
| 9 `update_content_<fk>` / `set_*_id` skip USN | Step 5 (deliberate deviation) | R31, R39 | — |
| 10 no `close()` → WAL hack + restore over open handles | Steps 9b (shared closable handle; `close_all()` before any file-level restore), 14 (no WAL hack) | R47, R62, R89 | — (format-converter rollback restores no files since PR #127) |
| 11 no stick play count | Step 12 `set_play_count` (master.db); Step 14 builder writes `djPlayCount` + export.pdb mapping reads it | R58, R83, R92 | CDJ plays from stick history (Out) |
| 12 stick `create_history` "Invalid parent ID: 0" | Step 14 builder `add_history` (parent `0` = top level) + `add_history_content`; reader reads them | R83, R78 | carry-over across syncs (Out) |
| 13 `Analysed` as C long → OverflowError | Step 3 INTEGER = Python `int`, 64-bit both ways; `REKORDBOX_ANALYSED = 105` stays (Rekordbox's own value) | R84 | — |
| 14 XML update silently skipped | Step 6 (XML per mutation, drift flag, missing XML → refuse) | R35-R37 | — |
- **Deliberate deviations from rbox** (allowlisted in parity, Step 8): `update_content_{album,artist,genre,key}` bump `rb_local_usn` (rbox leaves it stale, gap 9); `update_content` writes dirty columns only (rbox writes the whole row, `app/database.py:1572-1577`); `delete_artist` refuses while any content row references it (rbox NULLs 5 FK columns without USN, `app/database.py:1609-1616`).

#### Goal coverage
| Goal | Delivered by | Not delivered here |
|---|---|---|
| G1 own master.db read + write, RB 6.x / 7.x | Steps 1-10 | schemas not in the fingerprint allowlist: rbox fallback until T17, read-only after (one-line PR adds them) |
| G2 stick writer from schema | Steps 13-14 | value fixes (rating ×51, `myTagMasterDBID`), history carry-over wiring |
| G3 writes rbox lacks | Steps 11-12 (master.db) + Step 14 (stick `djPlayCount`, history rows) + Step 3 (64-bit ints) — layer API + tests + RB-diff | route / UI wiring (follow-ups) |
| G4 RB bookkeeping | Steps 5-6 (USN, timestamps, IDs, UUIDs, XML) | Cloud Library Sync |
| G5 proof harness | Steps 4, 8, 10, 14, 17 (L1 CI, L2 read parity, L3 write parity, L4 RB-diff + "opens without repair", stick + frozen smoke) | CDJ hardware (deferred, `project_hardware_tests_deferred`) |
| G6 rbox out, layer ours | Steps 15-17; in-repo package with hard boundary (D2) | own repo (D2 alternative) |

### Gate decisions (user)
- **D0 — scope** = open entry `eigene-db-schicht-umfang` in `docs/features/_decisions.toml` (`main`, since 2026-12-01; this gate answers it):
  - **B — full replacement (this plan, default).** Reads, existing writes, new writes, stick writer; rbox leaves. Matches the idea ("gar nicht von Airbox abhängig") and the answered entry `eigener-rbox-ersatz` ("damit wir nicht abhängig sind und selbst weiterentwickeln können"). New writes (MyTag, delete, cues, smart-list update, history, play count) land with T11 / T12 after the switch (T10) — PRs 13-14 of 20.
  - **A — only the missing writes, reads stay on rbox** (the entry's pre-research recommendation "A zuerst"): not planned. It still needs T1-T3, T5, T6, T8 + RB-diff (most of the core), keeps rbox and its read defects (gaps 7, 8, 10) and needs a second SQLite engine on the same open `master.db` — safe on Windows only (per-handle locks), unsafe on POSIX (one copy's `close()` drops the other's locks, howtocorrupt §2.3) and contrary to Step 9b's one-engine-per-file rule. "A first" would reorder to T1-T3, T5, T6, T8 → a new Windows-only write-handle task → T11 / T12: 9 PRs instead of 14 before the new writes, and no read-parity (T4) or acceptance (T10) owner session first; pick it with `/reject "scope A first"` → rework.
  - **C — own repo as a library** = D2's alternative; C now → `/reject "scope C"` → rework (repo, CI, version pin); C later = one command (D2).
  - Answer path: the T1 PR sets the entry to `status = "beantwortet"`, `antwort` = your gate answer, `datum`, `feature = "own-rekordbox-db-layer"` (the file wants the answer in the first implementation commit).
- **D1 — new dependency** `sqlcipher3==0.6.5` (Zlib; official; cp311 `win_amd64` + `manylinux_2_28_x86_64`, PyPI JSON 2026-12-02, still latest 2026-12-16). Default: yes. Rejected: `sqlcipher3-wheels` (fork, same import dir), `apsw-sqlite3mc` (no DB-API), own AES pager.
- **D2 — where the code lives:** in-repo `app/rbdb/` with hard boundary (default) vs own git repo now. Later split = `git subtree split --prefix app/rbdb`.
- **D3 — key policy:** **two keys** — `master.db` (library) and the stick's `exportLibrary.db` (OneLibrary). Both = public constants that pyrekordbox (MIT) ships obfuscated: `BLOB` in https://github.com/dylanljones/pyrekordbox/blob/master/pyrekordbox/masterdb/database.py#L41 and `…/pyrekordbox/onelibrary/database.py#L30`, decoded by `…/pyrekordbox/utils.py#L192-L197` (`deobfuscate`: base85 → XOR with `BLOB_KEY` → zlib, stdlib only; checked 2026-12-17, values not recorded); the pinned pyrekordbox 0.1.7 in `.venv` has neither. How you get them (once): the `app/rbdb/README.md` owner runbook (T1) holds the stdlib decode recipe over those published constants (no install, nothing into `.venv`), output piped into `rbdb_tool.py key set master|onelib --db <copy>`, which opens the given library copy / stick `exportLibrary.db` with it before saving (wrong value → refused, nothing stored). (a) default — no key in the repo: env `REKORDBOX_DB_KEY` / `REKORDBOX_ONELIB_KEY`, else the per-user key file `key set` fills, else a git-ignored module the release workflow writes from two repo secrets of the same names (you add both once: GitHub → Settings → Secrets → Actions; task T9c); (b) obfuscated constant in code (pyrekordbox style, simplest; no key setup; legal record A9; T9c dropped).
- **D4 — owner time + sandbox:** ~7 sessions of 30-60 min — T4 read parity, T8 write parity, T10 RB-diff + acceptance, T11 delete + MyTag RB-diff (R55), T12 cues + smart list + history RB-diff (R59; T11 + T12 share one session when both PRs are ready → 6), T14b stick check in Rekordbox, T17 frozen build smoke; plus a short key-only run for T13 (`onelib-extract`, no Rekordbox). Sandbox: env-override probe, else scripted swap with verified backup (default) vs a second Windows account. Every sandbox run with the PC offline (Cloud Library Sync could carry test changes into your real library — TM16).
- **D5 — registry:** `rbox-upgrade` → `dropped` (reason: superseded) when T17 merges. Default: yes.

### Step-by-step
1. **Binding, key, connection (read-only).** `requirements.txt` + `sqlcipher3==0.6.5` (D1); `pyproject.toml` mypy override `sqlcipher3.*`; `backend.spec` presence check like `REQUIRED_PKGS` (`:55-87`). Package boundary: stdlib + `sqlcipher3` + `psutil` only, no `app.*` import. `app/rbdb/keys.py`: `resolve_key("master" | "onelib")` chain env → key file `%APPDATA%/MusicLibraryManager/rbdb-keys.json` → `app/rbdb/_injected_keys.py` (git-ignored) [→ D3 (b) constant]; missing → `KeyMissingError` naming the chain, never a value; `Secret` wrapper, `repr` = `<secret>`; format allowlist `^[0-9A-Za-z]{16,128}$` before the key enters the `PRAGMA` literal (both published keys pass: 64 chars). `app/rbdb/connection.py`: `open_db(path, key, mode="ro" | "rw")` = `sqlcipher3.dbapi2.connect(<file URI, percent-encoded, mode=ro/rw>, uri=True, timeout=5.0, isolation_level=None, check_same_thread=False)` wrapped in `Connection`, every call under one `RLock` (a shared handle may serve several threads and must be closable from any of them — F1); fixed order: `PRAGMA key` → `PRAGMA cipher_compatibility = 4` → validation `SELECT count(*) FROM sqlite_master` (wrong key = "file is not a database" → `WrongKeyError` raised `from None`, no SQL text) → `PRAGMA foreign_keys` set explicitly (`OFF` on `master.db`, which has no FK; the binding's compiled default is `ON` — F2) → `busy_timeout = 5000`; journal mode read + logged, never changed on `master.db`; `close()` idempotent under the lock, any later call → `RbdbClosedError`; context manager. `app/rbdb/timefmt.py`: `format_rb(dt)` → UTC `YYYY-MM-DD HH:MM:SS.mmm +00:00` via `strftime` + explicit ms; `parse_rb` accepts `+HH:MM`, `Z`, trailing `(… Time)` (pyrekordbox `models.py#L129-L149` shapes), unknown → raw string. `app/rbdb/guard.py`: `rekordbox_running()` = psutil, name stem == `rekordbox` case-insensitive (rbox rule); `rekordbox_agent_running()` for telemetry only. `app/rbdb/errors.py`: `RbdbError` → `KeyMissingError`, `WrongKeyError`, `SchemaUnknownError`, `RekordboxRunningError`, `WriteRefusedError`, `ReferencedRowError`, `RbdbClosedError`. Dead `app/config.py:12` removed.
2. **Master schema + CI fixture + codegen.** `app/rbdb/schema/master_ddl.py` = DDL of schema 6000 as string constants from go-rekordbox `db/schema.sql` (MIT header with attribution). `scripts/rbdb_tool.py codegen` generates `app/rbdb/schema/tables.py` — one static class per table (mypy-visible typed attributes; `scripts/check_attr_defined.py` then flags any caller using a field that does not exist) with SQL column ↔ attr map (attr names = rbox public field names, camel → snake + override map, checked against the installed `_rbox.pyi` while rbox exists), PK, ID scheme (`rand28` / `uuid4`), bookkeeping columns. `tables.py` = the only identifier allowlist. `app/rbdb/schema/fingerprints.py`: `fingerprint(conn)` = `djmdProperty.DBVersion` + sha256 over sorted `(table, column, type)`; `KNOWN_MASTER_SCHEMAS` seeded with the 6000 DDL digest; unknown → open read-only, writes raise `SchemaUnknownError`. `tests/rbdb_fixture.py`: `make_master_db(tmp_path)` builds an encrypted DB from the DDL with a **random test key** (CI never sees the real key) + seed rows (`agentRegistry` `localUpdateCount`, `djmdProperty` 6000, `djmdDevice`, `djmdMenuItems` TRACK, 5 contents, 2 artists, playlist tree + songs, 3 cues incl. NULL columns, 2 MyTags, 1 tombstone row, 1 smart list — Attribute 4, ID `3000000000`, rule root `Id` deliberately wrong, special playlists 100000 (no XML node) + 200000 (XML node `Id="30D40"`, as in the owner's library)) + matching `masterPlaylists6.xml` + `share/`.
3. **Rows + read API (parity reads).** `app/rbdb/rows.py` `Row` base = rbox `_RustMutableMapping` protocol (`__getitem__`, `__setitem__`, `__contains__`, `__iter__`, `__len__`, `keys`, `values`, `items`, `get`, `update`, `to_dict` — `.venv/Lib/site-packages/rbox/_rbox.pyi:57-103`) + attribute access + dirty-set. Decode per column type; INTEGER = Python `int`, full 64-bit both ways — no C-long narrowing (gap 13); RB timestamp → `datetime` as rbox does; a row that fails decode is logged (`op=rbdb_row_skip`) and skipped — never the whole call (gap 7). `app/rbdb/masterdb.py` `MasterDb(path, key=None, mode="ro")` = one `Connection` per instance, safe to share across threads (F1): the 20 census reads with rbox names + shapes (16 of OQ1 + the string-dispatched `get_artists`, `get_artist_by_id`, `get_albums`, `get_album_by_id` of `_NameLookup`, `app/usb_manager.py:1159-1193` — OQ1 supersede 2026-12-16), `get_<table>()` for every table, `get_local_usn()`; `share_directory()` / `playlist_xml_path()` = `<db dir>/share` / `<db dir>/masterPlaylists6.xml` when present (rbox rule `database.rs#L103-L131`); `get_contents` returns tombstoned rows too (rbox `DjmdContent::all`); `get_playlist_tree` same node shape as `PyDjmdPlaylistTreeNode` (`.venv/Lib/site-packages/rbox/_rbox.pyi:1905`); ANLZ path helpers return None on empty paths (gap 8). Census test pins the 36 MasterDb method names (16 writes + 20 reads). **Census rule:** `rbdb_tool.py census` = handle-call regex **plus** string-literal scan of every `PyMasterDb` / `PyOneLibrary` method name over `app/` + `scripts/`; every task PR re-runs it on its base and adds any method `main` gained since (e.g. `create_playlist_node` once `smart-playlists-rekordbox-format` lands) to its own scope before merge.
4. **Owner CLI + read parity (L2).** `scripts/rbdb_tool.py` (argparse; stdlib + `app.rbdb`, rbox only while installed): `key set|check master|onelib --db <copy>` (decode recipe for the two published values in `app/rbdb/README.md`, D3; key via `getpass` or a stdin pipe only — a key in argv is refused, it would land in shell history; validated against a given copy, written to the key file, never echoed), `schema` (DDL + DBVersion + digest of a copy → `tmp/rbdb/schema_<DBVersion>.json`, no rows), `census [--tests]` (counts `import rbox` sites in `app/` + `scripts/`; with `--tests` the test files that gate on, fake or patch rbox; 0 at Step 17), `parity-read --db <copy>` (makes two working copies A + B of the given copy; rbox opens A, rbdb opens B read-only — one engine per file, never two on one file: rbox opens read-write, and on POSIX one engine's `close()` drops the other engine's locks, https://www.sqlite.org/howtocorrupt.html §2.3; compares every census read + every table row by row via `to_dict()`, datetimes normalised to UTC ms; times both). Copy handling reuses `scripts/validate_real_world.py` patterns (`copy_library` `:553`, `file_fingerprint` `:542`, `is_within` `:242`, `APPDATA` sandbox `:635-639`): real `master.db` fingerprinted before / after, refuses while Rekordbox runs. Reports → `tmp/rbdb/*.json` (git-ignored), only table names, row ids, column names, counts, timings. Exit 0 PASS / 1 diff / 2 refused.
5. **Bookkeeping core + content / artist writes.** `app/rbdb/bookkeeping.py` `WriteSession(conn)`: refuses on `rekordbox_running()` at enter **and** right before commit (pyrekordbox pattern `database.py#L432-L437`), on unknown schema, on read-only handle, without a session backup (Step 8); `BEGIN IMMEDIATE`; USN from `agentRegistry` `registry_id='localUpdateCount'` `int_1`, +1 per tracked change (counts copied from rbox: wave-5 table, playlist create +2), each touched row gets `rb_local_usn` + `updated_at`, inserts also `created_at`, `UUID` v4, ID per scheme; counter + its `updated_at` written once at commit; rollback on any exception; one transaction per public op. `app/rbdb/ids.py`: `rand28` = `secrets` 28-bit ≥ 100, unused, ≤ 1000 tries; `uuid4` for `djmdSongPlaylist`; `rb_file_id` same as `rand28`. `app/rbdb/write_content.py` (rbox names): `update_content(row)` dirty columns + bookkeeping; `update_content_{album,artist,genre,key}(id, name)` get-or-create by exact name + FK + USN bump; `create_artist(name)`; `delete_artist(id)` → `ReferencedRowError` while referenced. App side keeps `db_lock` for every write (facade `_serialised` `app/database.py:1727-1755`; `playcount_sync` holds it `:327-329`). Lock order fixed: app `db_lock` → rbdb connection lock; rbdb never calls back into the app → no inversion.
6. **Playlist writes + `masterPlaylists6.xml`.** `app/rbdb/write_playlists.py` (rbox names): `create_playlist`, `create_playlist_folder`, `create_playlist_song`, `delete_playlist` (children + songs), `delete_playlist_song`, `move_playlist`, `move_playlist_song`, `rename_playlist`, plus `create_playlist_node(name, attribute, parent_id=None, seq=None, image_path=None, smart_list=None)` with rbox's signature (`.venv/Lib/site-packages/rbox/_rbox.pyi:2361-2371`) — the call the smart-list consumer (`smart-playlists-rekordbox-format`, PR #140) makes on rbox today; rbdb draws the ID **before** it writes anything, so a `smart_list` (attribute 4) gets its root `Id` = the new ID as signed int32 (`ID - 2**32` when `ID >= 2**31`; Rekordbox's own lists: 38 / 38, consumer doc OQ1) — rbox cannot (it writes the rule before the ID exists, consumer OQ7); `seq` semantics as the live backend relies on them (`app/live_database.py:1666` `_seq_value_for`, `:1793-1797` song-row-id delete). `app/rbdb/playlist_xml.py`: parse, patch one NODE per mutation (`Id` hex, `ParentId` hex / `0`, `Attribute` 0 / 1 / 4, `Timestamp` ms, `Lib_Type` 0, `CheckType` 0 — pyrekordbox `aux_files.py#L29-L37`), keep unknown attributes + order, write `masterPlaylists6.xml.rbdb-tmp` → DB commit → `os.replace`; commit fails → tmp deleted, XML untouched; replace fails after commit → `op=rbdb_xml_drift` + drift flag; `xml_drift()` (DB playlists vs XML nodes) at open logs counts only, no auto-repair; special playlists 100000 (Cloud Library Sync) / 200000 (CUE Analysis Playlist) — pyrekordbox `SPECIAL_PLAYLIST_IDS` (`database.py#L36-L39`): rbdb never creates or requires their XML node and `xml_drift()` ignores only their **absence**; a node that exists is patched (`Timestamp`) / removed on delete like any other node — the owner's XML has one (`<NODE Id="30D40" ParentId="0" Attribute="0" …/>` = 200000, header `PRODUCT Version="7.2.10"`, real file + library copy 2026-12-17), pyrekordbox #149 = 100000 missing on RB 7.0.9 only, and pyrekordbox's commit loop skips just the missing-node warning while still updating an existing node (`database.py#L444-L466`; delete removes every node of the subtree, `#L1422-L1425`; master `644f126`); XML missing → playlist writes refused (today's guards `app/main.py:1986-1992`, `app/artist_store/projection.py:117-140`).
7. **`create_content` (track import).** Insert with the pyrekordbox field set (`database.py#L1954-L1990`): `ID` `rand28`, `UUID`, `rb_file_id`, `MasterSongID = ID`, `MasterDBID` + `DeviceID` from `djmdDevice`, `ContentLink` from `djmdMenuItems` TRACK, `FileNameL`, `FileSize`, `FileType` (enum `models.py#L177-L192`), POSIX `FolderPath`, `DateCreated` + `StockDate` today, `HotCueAutoLoad = 'on'`; duplicate path → `WriteRefusedError`. Caller `app/live_database.py:1065` unchanged. RB-diff "import" row gates the default flip (Step 10).
8. **Write parity (L3) + backup-set family (moved, not a third path).** `rbdb_tool.py parity-write --db <copy> --ops <ops.json>`: copies A / B, same op list via rbox on A and rbdb on B (one engine per copy; every census write with the live backend's argument shapes + `create_content` of 2 fixture files); diff of all 46 tables through raw SQL (also `djmdCue`, which rbox cannot list — `scripts/validate_real_world.py:568-575`) + XML; IDs / UUIDs mapped by natural key (name, path, (playlist, content)), USN + timestamps compared as order, not value; the 3 deliberate deviations allowlisted; anything else → exit 1. **Backups:** `app/rbdb/backup.py` receives the shipped family code from `app/phrase_db_writer.py:105-251` (`_unique_stamp`, `_snapshot_sources`, `backup_master_db`, `_backup_target`, `_backup_sets`, `_newest_backup_set`, `prune_backup_sets`, `restore_master_db`) — stdlib only; `restore_master_db` takes the caller's lock as an argument and checks `rbdb.guard`. `app/phrase_db_writer.py` keeps the same names as thin wrappers that pass `db_lock` → `.phrasebak-` / `.mergebak-` callers (`app/artist_store/merge.py:186-190`) and `tests/test_phrase_db_writer.py:408-655` unchanged. rbdb session family `.rbdbbak-` (same set: `master.db` + `-wal` + `masterPlaylists6.xml`, beside the db): `WriteSession` takes one before the first write of a session (sidecar start, or > 30 min since the last write) under `db_lock` (no in-process writer; Rekordbox closed); verified on a temp copy of the set opened with the same key + `cipher_compatibility = 4` (byte copies of the encrypted files → same key by construction) + `PRAGMA quick_check`; no verified set → `WriteRefusedError`. **Retention spread over time** (A3: damage surfaces weeks later; "newest 5" alone = 1-3 days of daily use, every sidecar start or 30-min pause opens a session): new `prune_spread_sets(db_path, *, marker, newest=5, weekly=8)` keeps the 5 newest + the oldest set of each of the last 8 ISO weeks (≤ 13 sets; age from the stamp, never mtime), own family only — the shipped `prune_backup_sets(…, keep=N)` (`app/phrase_db_writer.py:179`) stays for `.phrasebak-` / `.mergebak-`. **Pinned baseline:** the first-ever rbdb write session on a `master.db` (no `.rbdbbase-` set beside it) stores its verified set as family `.rbdbbase-` = the library before any rbdb write; no tool prunes it; you delete it by hand, earliest 8 weeks after T17 (registry note in T17). **Disk:** ≤ 14 sets ≈ 14 × (`master.db` + `-wal`) — owner PC 2026-12-17: 50.4 MB + 4.4 MB → ≈ 0.8 GB; PF7 ceiling (300 MB db) → ≈ 4.2 GB. Rekordbox's own dated `master.backup.<YYYYMMDD>.db` copies (5 on the owner PC: 2026-11-29 … 2026-12-06) roll over within days too → no substitute. Format-swap `_backup_master_db` (`app/library_format_swap.py:644-656`) unchanged (fold-in = Out). Registry note `docs/features/rekordbox.toml:65` updated in T8. Owner restore = `rbdb_tool.py restore <family> <stamp>`: `family` ∈ {`rbdbbak`, `rbdbbase`, `phrasebak`, `mergebak`}, `stamp` must match `^\d{8}-\d{6}-\d{6}$`; set members found by glob beside the configured `master.db` — no path argument exists; refuses while Rekordbox runs or `GET /api/system/health` answers on :8000; set must hold `master.db` and pass `quick_check`; current files saved first as a `.prerestore-` set (same family code); then the family restore (sidecars removed, set copied in).
9. **Backend switch + `app/` open sites** — three tasks (T9a / T9b / T9c).
   - **9a — switch, settings, status.** `app/rekordbox_backend.py` (app side, may import `app.services`): `open_master_db(path)` → rbox `MasterDb` (per-thread handles, as today) or one shared `rbdb.MasterDb` per path (cache) by `active_backend()`. **Tri-state switch** (PR #142 review 1): setting `rekordbox_db_backend` ∈ `auto` | `rbox` | `own`, stored default `"auto"` in `SettingsManager.DEFAULT` (`app/services.py:860-883`); `active_backend()` resolves once per process (N6): env `LMS_RB_BACKEND` (`rbox` / `own`) → stored `rbox` / `own` (explicit pin = hand-edited settings.json) → `auto` = code constant `AUTO_DB_BACKEND` in `app/rekordbox_backend.py` (`"rbox"` here; T10 flips it to `"own"`). Why not a plain default value: `SettingsManager.load()` returns `{**DEFAULT, **stored}` (`app/services.py:963`), `GET /api/settings` hands that merged dict out (`app/main.py:5454-5458`), both UI writers post it back whole (`frontend/src/components/SettingsView.jsx:136-170`; `frontend/src/components/WaveformEditor.jsx:178-179` = `{...curr.data, waveform_visual_mode}`) and `save_s` persists `model_dump()` + extras over the whole file (`app/main.py:5461-5468`) → a resolved default lands in settings.json on the first save and outranks every later default flip (the live app would first touch rbdb at T17, together with the removal of rbox + fallback). With `auto` stored, the round trip keeps `auto`, a flip = one constant, only an explicit choice pins (R97). `GET /api/settings` returns the stored value (`auto` unless pinned), never the resolved one; resolved = `active_backend()` + `GET /api/library/status` `db_backend`. Consumers check `active_backend() == "own"`, never the stored setting (`smart-playlists-rekordbox-format` Step 3 own path, its line updated with this fix). `SetReq` (`app/main.py:474`) declares `rekordbox_db_backend: Literal["auto","rbox","own"] | None = None` — strict on POST (422), `null` = `auto` (Step 14 adds `usb_onelib_writer: Literal["auto","template","schema"] | None = None` the same way, so the stick path does not wait for 9a; the shared resolver + repair helper land with whichever task merges first). `SettingsManager.load()` repairs a null or invalid stored value to `auto` + `op=settings_repair key=<k> reason=invalid|null` WARNING (pattern `app/services.py:964-968`), so a hand-edited typo never blocks a save. Fallback until Step 17: `own` + `KeyMissingError` / `WrongKeyError` / unknown schema fingerprint → rbox + WARNING (`op=rbdb_backend … source=fallback reason=key_missing|wrong_key|schema_unknown`) = today's behaviour, never a read-only library mid-migration; after Step 17: key problems → live mode refuses with a clear message, unknown schema → read-only. `GET /api/library/status` (`app/main.py:4688-4699`) gains `db_backend` (`rbox` / `own`) + `db_backend_state` (`ok`, `fallback_key_missing`, `fallback_wrong_key`, `fallback_schema_unknown`; after T17 `key_missing`, `wrong_key`, `read_only_schema_unknown`) from cached state — no DB access per call.
   - **9b — open sites + closable handle.** Sites: `LiveRekordboxDB.db` (`app/live_database.py:51-57`; thread-local kept for rbox only), `resolve_anlz_paths` (`app/anlz_safe.py:160-162`), `app/playcount_sync.py:321-329`, `_open_master_db` (`app/phrase_generator.py:318-330`), `_open_local_db` (`app/usb_manager.py:1401-1407`) + legacy XML export (`app/usb_manager.py:1936-1938`). One engine per file per process. `close_all()` (under `db_lock`) closes every rbdb handle — on library unload / mode switch / sidecar shutdown; `app/rbdb/backup.restore_master_db` calls it first when it runs in-process (no in-app caller on `main`: format-converter rollback = per-track `update_content` since PR #127, artist-merge revert = journal replay `app/artist_store/merge.py:1512-1540`; any future in-app file restore goes through it) → the "restore over open handles" failure class (gap 10) cannot come back on `own`; the next access reopens; a caller holding a stale handle gets `RbdbClosedError`, no abort. Facade callers that hold no handle of their own run unchanged on the switched handle: `app/library_format_swap.py` (`self.live_db.db`, `:1417`, `:1865`), `app/batch_worker.py`, `app/analysis_db_writer.py`, `app/metadata_fixer/applier.py` (facade `get_content_by_id` / `update_content` / `get_artist_by_id`, `app/database.py:1553-1622`) — R48, R94 + `scripts/check_attr_defined.py` cover their attribute use.
   - **9c — release key injection (only with D3 a).** `.github/workflows/release.yml`: a step before `pyinstaller --clean backend.spec` (`:82`) writes `app/rbdb/_injected_keys.py` from the repo secrets `REKORDBOX_DB_KEY` + `REKORDBOX_ONELIB_KEY` (owner adds both once, D3); the module is git-ignored (T1) and optional (the key chain skips it when absent). CI (`ci.yml`) never sees the secrets; tests use random test keys.
10. **RB sandbox + acceptance (L4) + default flip.** **Offline only (TM16):** Cloud Library Sync carries Collection / playlist deletions to every synced device (https://www.rekordbox.com/en/support/faq/library-sync-6/), so a test copy opened online could push test changes into the cloud and from there into the real library. Every `sandbox` run refuses unless all non-loopback network adapters are down (`psutil.net_if_stats`), re-checks every 10 s while Rekordbox runs (an adapter comes up → run marked invalid, owner told to stay offline until restore), and fingerprints the `%APPDATA%\Pioneer` and `%LOCALAPPDATA%\Pioneer` trees (names, sizes, mtimes) before / after — a change outside the sandbox / swapped folder (e.g. a queued sync job) is reported and fails the run; the real folder is restored before the network comes back; Rekordbox refusing to start offline = run stops, no online fallback. `rbdb_tool.py sandbox probe`: starts `rekordbox.exe` with `APPDATA` / `LOCALAPPDATA` pointed at a sandbox holding the copy; PASS when the sandbox `master.db` changes and the real one stays byte-equal → no swap needed. Else `sandbox swap|restore`: refuse while Rekordbox runs; full copy of `%APPDATA%\Pioneer\rekordbox` to `…\rbdb-sandbox\real-<stamp>\` + sha256 manifest, verified before the test copy goes in; restore verifies again; the real-folder backup is never deleted by the tool (A8). `rbdb_tool.py rb-diff A B`: you do op X in Rekordbox on copy A, the app does op X on copy B → tables / columns Rekordbox touched that we did not, and the reverse (normalised as Step 8). Acceptance per write family (playlists, content edits, import, artists): rb-diff clean or explained; B opens in Rekordbox without repair prompt; track count, edited fields, playlists still there after 2 Rekordbox restarts; app reloads B. All PASS → `AUTO_DB_BACKEND = "own"` (one-line PR): every install with the stored `auto` follows on its next start, an explicit `rbox` pin stays (R97). Observe once: does `rekordboxAgent` alone change `master.db` while Rekordbox is closed (10 min, fingerprint)? Yes → guard also refuses on the agent (plan revision).
11. **New writes I — content delete + MyTag (G3).** `app/rbdb/write_extras.py`: `delete_content(ids)` hard-deletes `djmdContent` + rows of the 13 `ContentID` tables (rekordbox-library-fixer `rekordboxDbWriter.ts#L69-L129`), one USN per content; RB-diff vs Rekordbox's own delete (A5) — copy whatever else Rekordbox touches. MyTag: `create_my_tag(name, parent_id)`, `add_my_tag_to_content`, `remove_my_tag_from_content`, `delete_my_tag` (`djmdMyTag`, `djmdSongMyTag`). Layer only; routes unchanged.
12. **New writes II — cues, smart list, history, play count.** `create_cue` / `update_cue` / `delete_cue` (`djmdCue`; `contentCue` mirror only if RB-diff shows Rekordbox writes it, A2); `update_smart_list(playlist_id, smart_list_xml)` **in place** — the contract `smart-playlists-rekordbox-format` (PR #140) switches to: `djmdPlaylist.SmartList` replaced, `ID`, `UUID`, `ParentID`, `Seq`, `Attribute` 4 unchanged, root `Id` forced to the playlist ID as signed int32 (a mismatching caller value is overwritten + `op=rbdb_smartlist_id_fixed`), `rb_local_usn` + `updated_at` + counter, `masterPlaylists6.xml` node `Timestamp` only (no node added / removed); not attribute 4 → `WriteRefusedError`; `create_history`, `add_history_song` (`djmdHistory`, `djmdSongHistory`); `set_play_count(content_id, n)` replaces the get + `dj_play_count` + `update_content` sequence (`app/playcount_sync.py:332-337`). Each family: tests + RB-diff before any route uses it.
13. **OneLibrary schema extraction + reader.** `rbdb_tool.py onelib-extract` (local, needs the onelib key): opens `app/templates/exportLibrary_template.db` read-only, generates `app/rbdb/onelib/ddl.py` = DDL of every table + seed rows of the non-user tables (`menuItem`, `category`, `sort`, `property`, … as found) as Python constants — no data file. `app/rbdb/onelib/reader.py` `OneLibraryReader(path)`: the reads of `app/usb_manager.py:597`, `:913`, `:1359`, `app/usb_play_history.py` `_read_one_library` and the test oracles, rbox row names + the columns rbox lacks (`dj_play_count`). Stick DBs are external media (written by players and other tools — F3): reader opens `mode=ro`, `PRAGMA query_only = ON`, `PRAGMA trusted_schema = OFF`, reads only tables / columns listed in `onelib/ddl.py`.
14. **OneLibrary builder + USB integration (G2).** `app/rbdb/onelib/writer.py` `OneLibraryBuilder(target_dir, key)`: build in a local temp dir (`PRAGMA key`, `cipher_compatibility = 4`, `journal_mode = DELETE`, `synchronous = EXTRA` — `docs/reference/rbxport/export.md:205-208`), DDL + seed, append-only `add_artist` / `add_album` / `add_genre` / `add_key` / `add_label` / `add_image` / `add_content` / `add_playlist` / `add_folder` / `add_playlist_content` / `add_my_tag` / `add_history(name, attribute, parent_id=0, seq)` (parent `0` = top level — the case rbox rejects, gap 12) / `add_history_content` / `set_property`, IDs from 1, `PRAGMA foreign_keys = ON` + parents inserted before children, one transaction; `PRAGMA foreign_key_check` must come back empty (F2); close → sequential copy to `PIONEER/rekordbox/exportLibrary.db.rbdb-tmp` on the stick → fsync → `os.replace` → reopen check (`PRAGMA integrity_check`, row counts) → no `-wal` / `-shm` / `-journal` left. `app/usb_one_library.py`: setting `usb_onelib_writer` ∈ `auto` | `template` | `schema` — same tri-state as Step 9a (stored default `"auto"` in `SettingsManager.DEFAULT`, `SetReq` `Literal["auto","template","schema"] | None`, load repair to `auto`, GET returns the stored value); `auto` = code constant `AUTO_ONELIB_WRITER` in `app/usb_one_library.py` (`"template"` until the stick check passes) — schema path feeds the builder the row dicts the template path computes today (those values unchanged; rating ×51 stays); columns the template path never set get the library value or the schema default (template placeholder leftovers gone, gap table #7) — incl. `djPlayCount` = master.db `DJPlayCount` (gap 11); export.pdb track rows read it back as `dj_play_count` (today `getattr(c, "play_count", 0)` = always 0, `:1637`); no slot cap, no `_grow_slots` / `_new_slot`, no WAL hack (`:1224-1246`). Owner stick check (PC only): 40 tracks + 3 playlists → Rekordbox device view shows tracks, playlists, artwork, cues, play counts; then `AUTO_ONELIB_WRITER = "schema"` (one-line commit; stored `auto` follows, an explicit `template` pin stays — R97).
15. **Test-gate migration.** The 24 `importorskip("rbox")` files (`main` `3a3d804`) gate on what they need (nothing / `pyrekordbox` / `sqlcipher3`; the 2 "app.main needs rbox" gates go away — `app/main.py` imports rbox lazily only); the 8 stick tests read via `OneLibraryReader`; `tests/test_live_cue_loading.py:160` uses the rbdb fixture; the fake-`rbox` module / rbox-shaped handle / guard-patch files (list from `rbdb_tool.py census --tests` at T15 start; 37 non-gated files mention rbox on 2026-12-16) patch the seams that exist after Step 9b (`app.rekordbox_backend.open_master_db`, `app.rbdb.guard.rekordbox_running`, `OneLibraryReader`); `rbdb_tool.py census --tests` = 0 rbox references left (boundary asserts that list `"rbox"` as a forbidden import stay). PR body lists `pytest -rs` skip reasons before / after (no new skip).
16. **Remaining call sites.** Guard: `app/main.py:6628-6638`, `app/artist_store/merge.py:249-253`, `app/artist_store/projection.py:87-91`, `app/phrase_db_writer.py:95-99` → `app.rbdb.guard`. OneLibrary reads: `app/usb_manager.py:595-597`, `:911-913`, `:1357-1359`, `app/usb_play_history.py` `_read_one_library` (the reader behind `POST /api/usb/history` and the play count sync since PR #159; keep its response shape, R78) → reader. Scripts: `scripts/validate_real_world.py:368`, `:626` (`run_db_write` opens `rbdb.MasterDb`; `snapshot_tables` `:568-607` is duck-typed over `get_<table>` and stays — `djmdCue` no longer lands in `skipped`, R79), `scripts/compare_rekordbox.py:385`, `scripts/dev/safe_format_swap.py:45`; delete `scripts/dev/rbox_artist_merge_probe.py` (rbox-only; results kept in `inprogress_library-artist-hub.md`). `ensure_standalone_master_db` (`app/database.py:999-1016`, builds the wrong format today) → returns False + `op=rbdb_standalone_unsupported`.
17. **Remove rbox + packaging + docs.** `requirements.txt` drops `rbox==0.1.7` + its comment block (`:26-33`); delete `app/templates/exportLibrary_template.db`, `app/templates/build_template.py`, template / half-row / WAL code in `app/usb_one_library.py`, the fallback in `app/rekordbox_backend.py`, settings `rekordbox_db_backend` + `usb_onelib_writer` (→ `_LEGACY_KEYS` `app/services.py:894`; a stored `rbox` / `template` pin → WARNING `op=settings_repair key=<k> reason=retired_pin`, the pinned path is gone; `auto` drops silently); `app/analysis_inspector.py` (excluded dev file, `import rbox` `:2`) → `scripts/dev/`; `pyproject.toml` drops `rbox.*`; `.gitignore` keeps `app/rbdb/_injected_keys.py`. Owner frozen smoke: `npm run tauri build` → live library opens on rbdb, stick export works. Docs (Affected docs below). Registry: `own-rekordbox-db-layer` → `shipped`; `rbox-upgrade` → `dropped` (D5); follow-up `idea` entries from Scope → Out; `notes` on `own-rekordbox-db-layer`: delete the `.rbdbbase-` baseline set by hand, earliest 8 weeks after T17 (Step 8). `rbdb_tool.py census` = 0.

### Files touched
| Path | Role | Why |
|---|---|---|
| `app/rbdb/__init__.py` | new | public API: `MasterDb`, `open_db`, `OneLibraryReader`, `OneLibraryBuilder`, errors, `rekordbox_running` |
| `app/rbdb/README.md` | new | boundary rules, extraction recipe (D2), key decode recipe (D3), owner runbook (L2-L4) |
| `app/rbdb/errors.py`, `keys.py`, `connection.py`, `timefmt.py`, `guard.py` | new | Step 1 |
| `app/rbdb/schema/__init__.py`, `master_ddl.py`, `tables.py` (generated), `fingerprints.py` | new | Step 2 |
| `app/rbdb/rows.py`, `app/rbdb/masterdb.py` | new | Step 3 |
| `app/rbdb/bookkeeping.py`, `ids.py`, `write_content.py` | new | Step 5 (+ Step 7 in `write_content.py`) |
| `app/rbdb/write_playlists.py`, `playlist_xml.py` | new | Step 6 |
| `app/rbdb/backup.py` | new (code moved from `app/phrase_db_writer.py:105-251`) | Step 8 — one backup-set implementation, + `.rbdbbak-` (spread retention) + `.rbdbbase-` (pinned baseline) families |
| `app/rbdb/write_extras.py` | new | Steps 11-12 |
| `app/rbdb/onelib/__init__.py`, `ddl.py` (generated), `reader.py`, `writer.py` | new | Steps 13-14 |
| `app/rekordbox_backend.py` | new | Steps 9a (tri-state switch: `active_backend()`, `AUTO_DB_BACKEND`; fallback, status), 9b (`close_all`) |
| `scripts/rbdb_tool.py` | new | owner CLI, Steps 2, 4, 8, 10, 13 |
| `tests/rbdb_fixture.py` + 17 `tests/test_rbdb_*.py` + `tests/test_rekordbox_backend.py` + `tests/test_usb_history_route.py` | new | Test Plan |
| `tests/test_services.py`, `tests/test_validate_real_world.py`, `tests/test_usb_export_fields.py`, `tests/test_metadata_fixer_applier.py` | edit (new cases) | R76, R79, R92, R94 |
| `tests/test_phrase_db_writer.py` | unchanged — must stay green | R88 (backup move) |
| `requirements.txt`, `pyproject.toml`, `backend.spec`, `.gitignore` | edit | Steps 1, 17 |
| `.github/workflows/release.yml` | edit | Step 9c key injection (only with D3 a) |
| `app/config.py` | edit | Step 1 dead `DB_KEY` |
| `app/live_database.py`, `app/anlz_safe.py`, `app/phrase_generator.py` | edit | Step 9b open sites |
| `app/playcount_sync.py` | edit | Steps 9b, 12 |
| `app/usb_manager.py` | edit | Steps 9b, 16 |
| `app/database.py` | edit | Steps 9b (`close_all` on unload), 16 (standalone) |
| `app/main.py` | edit | Steps 9a (status fields, `SetReq` backend key), 14 (`SetReq` writer key), 16 (guard, `/api/usb/history`) |
| `app/services.py` | edit | Steps 9a + 14 (`auto` defaults + load repair), 17 (retired keys, pin WARNING) |
| `app/phrase_db_writer.py` | edit | Step 8 (thin wrappers over `app/rbdb/backup.py`), Step 16 guard |
| `app/artist_store/merge.py` | edit | Step 16 guard |
| `app/artist_store/projection.py` | edit | Step 16 guard |
| `app/usb_one_library.py` | edit | Steps 14 (schema path + `AUTO_ONELIB_WRITER`, `dj_play_count` → export.pdb), 17 |
| `app/analysis_inspector.py` | move | Step 17 → `scripts/dev/` |
| `scripts/validate_real_world.py`, `scripts/compare_rekordbox.py`, `scripts/dev/safe_format_swap.py` | edit | Step 16 |
| 24 test files with `importorskip("rbox")` (8 also rbox oracle reads) + the non-gated fake-`rbox` / rbox-shaped-handle / guard-patch files (`main` 2026-12-16: 37 non-gated files mention rbox, docstring-only ones stay; e.g. `tests/test_rekordbox_running_guard.py`, `tests/test_playcount_sync.py`, `tests/test_track_delete_routes.py`, `tests/test_library_format_swap.py`) | edit | Steps 15, 16 |
| `tests/test_onelibrary_wal_flush.py`, `tests/test_onelibrary_template_refs.py` | delete → replaced by R62-R65 | Step 17 (template + WAL hack gone) |
| `app/templates/exportLibrary_template.db`, `app/templates/build_template.py`, `scripts/dev/rbox_artist_merge_probe.py` | delete | Steps 16-17 |
| docs (see Affected docs) | edit | Step 17 + per-task map / index rows |

### Testing
High-level (concrete rows in `## Test Plan`):
- **L1 CI** — synthetic encrypted fixtures with a random key: every module, bookkeeping per write, XML, backup, builder, boundary + census, codegen up to date; `scripts/check_attr_defined.py` = 0 after the switch.
- **L2 owner** — `parity-read` on a library copy (Step 4).
- **L3 owner** — `parity-write` on two copies (Step 8).
- **L4 owner** — RB-diff + "opens without repair" per write family (Steps 10-12, PC offline), stick in Rekordbox device view (Step 14), frozen build smoke (Step 17).
- **Perf** — `tests/test_rbdb_perf.py` on 5000 synthetic rows, timing asserts only with `LMS_PERF=1`; owner timings in parity reports.

### Risks & rollback
- Silent damage (A2, A3), possibly noticed weeks later → verified backup set before the first write of each session, kept 5 newest + 1 per week for 8 weeks, plus the pinned pre-rbdb baseline (Step 8) → a clean set still exists weeks later (restoring it also undoes later changes); parity + RB-diff gates; default flips only after acceptance. Rollback: `rekordbox_db_backend = rbox` pin (settings.json or `LMS_RB_BACKEND`) until T17; library: `rbdb_tool.py restore rbdbbak|rbdbbase <stamp>`.
- Key rotation (A1) → env / key file update without a release; until T17 falls back to rbox; after T17 live mode refuses with a clear message, XML mode keeps working.
- New Rekordbox schema (DBVersion change) → until T17 falls back to rbox like a key problem (today's behaviour, no half-working library mid-migration); after T17 read-only until its fingerprint is added (one-line PR + parity-read).
- `rekordboxAgent` writes while Rekordbox is closed (unknown) → Step 10 observation.
- Two SQLite engines on one file (POSIX lock loss, howtocorrupt §2.3) → never: the factory opens a file with one engine; `parity-read` / `parity-write` work on separate copies A / B; rbox reads builder output only after rbdb closed it (R61, R86).
- Cloud Library Sync during owner runs (TM16) → offline-only sandbox, adapter check before + during, Pioneer-tree fingerprints, restore before reconnecting.
- Stale handle after `close_all()` → `RbdbClosedError` in that caller, no abort; property path reopens.
- Silent test skips → Step 15 before Step 17, skip list in the PR body, R68.
- Template not bundled today (pre-existing, unverified) → builder needs no data file.
- Effort (A7) → 20 PRs, each revertible; after T10 existing features run on rbdb even if T11-T14 lag (stored `auto` follows the T10 flip on every install, R97).
- Default flip blocked by a saved settings.json (PR #142 review 1: a resolved default written back by the Settings GET → POST round trip would outrank the flip) → tri-state `auto` stored, flips are code constants, only explicit pins stick (Steps 9a, 10, 14; R97).
- Binding coupling (A6) → R12 fails if `sqlcipher3-wheels` is installed; registry note on `pyrekordbox-upgrade`.
- Backup disk use → ≤ 13 `.rbdbbak-` sets (5 newest + ≤ 8 weekly) + 1 pinned `.rbdbbase-` beside `master.db` ≈ 14 × (`master.db` + `-wal`): owner PC 2026-12-17 ≈ 0.8 GB (50.4 MB db + 4.4 MB wal), PF7 ceiling ≈ 4.2 GB; next to the merge (5) and phrase sets; each family prunes only itself; baseline deleted by hand ≥ 8 weeks after T17.
- Census drift while the migration runs (`main` added `metadata_fixer` facade calls between rev 2 and rev 3; PR #140 will add `create_playlist_node`) → per-task census rule (Step 3) + R21 pinned to the live method set; a method missing in rbdb fails R21 before merge, not silently in a route.
- Smart lists written by rbox before T12 carry a rule `Id` ≠ ID (consumer doc OQ7) → `update_smart_list` forces `Id` = ID on the first in-place edit (R96); whether Rekordbox reads `Id` stays an owner check of the consumer doc.

### Affected docs
- Per task: `python scripts/regen_maps.py` (MAP / MAP_L2), `docs/FILE_MAP.md` rows for new files, registry paths.
- T8: registry `rekordbox-write-backups` note (`docs/features/rekordbox.toml:65`): `.rbdbbak-` session sets = general net before every rbdb write session (5 newest + 1 per week for 8 weeks) + one pinned `.rbdbbase-` set from before the first rbdb write; family code in `app/rbdb/backup.py`.
- T1: `docs/features/_decisions.toml` — entry `eigene-db-schicht-umfang` answered with the gate answer (D0: `status = "beantwortet"`, `antwort`, `datum`, `feature = "own-rekordbox-db-layer"`); `feature_map.py --check` validates the file.
- T9a: `docs/backend-index.md` (`/api/library/status` fields, `POST /api/settings` keys + load repair), `docs/architecture.md` (DB access flow).
- T11: `docs/features/_decisions.toml` `live-duplikat-merge` — note that option B (merge with delete) is now possible (the answer stays yours); registry `duplicate-finder` todo.
- T12: registry `smart-playlists` note — in-place `update_smart_list` available (consumer `smart-playlists-rekordbox-format` switches its seam).
- T17: `.claude/rules/coding-rules.md` ("rbox version quirks" → "Rekordbox DB layer invariants"; rbox line under "Backend concurrency"), `docs/architecture.md`, `docs/FILE_MAP.md` (15 rbox mentions), `docs/backend-index.md` (20), `docs/SECURITY.md` (new dep, key handling, backups), `.claude/agents/{audio-stack-reviewer,route-architect,test-runner}.md`, `.claude/commands/{route-add,test-py}.md`, `requirements.txt` comments, `CHANGELOG.md`, registry (`rekordbox.toml`, `usb.toml`, `library.toml` todos that name rbox).

## Threat Model

Threat-Modeller pass 2026-12-02 (revision 2: + TM16 Cloud Library Sync, + TM17 stick DB as external input, TM8 / TM12 / TM14 / TM15 reworked); revision 3 (2026-12-16): no new surface — TM3 adds the smart-list `Id` rule; TM14 unchanged (no in-app file restore on `main` keeps restore CLI-only); revision 3.1 (2026-12-17, PR #142 review): TM2 + R38 (existing special-playlist XML nodes), TM14 + R98 (spread retention, pinned baseline), TM15 repair target `auto`. Applicable: `master.db` writes, secrets (DB keys), filesystem (backups, restore, Rekordbox folder swap, stick reads + writes), new native dependency, settings shape. No new route; one open GET gains two fields; `POST /api/settings` gains two keys.

### Assets
- `master.db` + `masterPlaylists6.xml` = the whole Rekordbox library (cues, playlists, history, play counts); Rekordbox damage is silent (OQ5).
- Master + OneLibrary keys — public constants, but repo / log exposure = legal record (A9) + D3.
- The real `%APPDATA%\Pioneer\rekordbox` folder (sandbox swap tool) and the cloud copy of the library (Cloud Library Sync, other devices of the account).
- Stick `exportLibrary.db` — what players read.
- Backup sets beside `master.db` (`.rbdbbak-`, `.rbdbbase-`, `.mergebak-`, `.phrasebak-`, `.prerestore-`) = full library copies.
- Attacker / failure goals: corrupt the library unnoticed; leak key, titles, paths; abort or lock the sidecar; SQL via identifiers; swapped native wheel; test changes escaping into the real or cloud library.

### Trust boundaries
- Sidecar ↔ `master.db`: semi-trusted file (Rekordbox-written; foreign schema, corrupt or same-user-tampered possible).
- Sidecar ↔ Rekordbox process: concurrent writer, no lock protocol — process check only.
- Rekordbox ↔ cloud: Cloud Library Sync pushes Collection / playlist changes to every synced device (owner runs must stay offline).
- Sidecar ↔ stick `exportLibrary.db`: external media, written by players and other tools.
- Facade callers ↔ rbdb: trusted code, untrusted values (names, paths from UI / tags) → parameters only.
- Owner CLI ↔ real Rekordbox folder: high-impact file operations.
- PyPI ↔ build: native wheel.
- `tmp/rbdb/` reports ↔ git: git-ignored, never committed.

### Threats (STRIDE-light)
| ID | Threat | Mitigation in plan | Test covers |
|---|---|---|---|
| TM1 | T: write while Rekordbox runs → Rekordbox overwrites / corrupts rows | Step 5 guard at session enter + before commit; Step 1 main-process rule; Step 10 agent observation | R10, R27, R52, R71 |
| TM2 | T: torn op — DB committed, XML not (or reverse) → playlist gone after Rekordbox restart | Step 6 tmp → commit → replace, drift check, XML missing → refuse; existing special-playlist nodes patched / removed like any other (Step 6) | R36, R37, R38 |
| TM3 | T: wrong bookkeeping (USN, `updated_at`, IDs, UUIDs, smart-list root `Id`) → Rekordbox ignores or conflicts silently | Step 5 `WriteSession` is the only write path; Steps 8 + 10 parity and RB-diff before the default flip; Steps 6 + 12 write the SmartList root `Id` = ID as signed int32 | R25, R26, R40, R51, R95, R96 |
| TM4 | I: key leak via logs, exception text, `repr`, shell history, git | Step 1 `Secret`, `from None`, no logging; Step 4 key never from argv; key file outside the repo; `_injected_keys.py` git-ignored (Step 9c) | R2, R6, R87, R91 |
| TM5 | T/E: SQL injection via identifier interpolation or the `PRAGMA key` literal | Step 2 `tables.py` allowlist, values parameterised; Step 1 key regex | R7, R15 |
| TM6 | D/T: wrong key, unknown schema, corrupt DB → crash or garbage write | Step 1 validation read; Step 2 fingerprint allowlist; Step 9a rbox fallback until T17, read-only after; typed errors | R2, R14, R77 |
| TM7 | T: stale full-row write clobbers a newer edit | Step 5 dirty-column update | R30 |
| TM8 | D: process abort (rbox `unwrap()`), cross-thread misuse of a handle, use after close | Python exceptions only; one lock per connection (shared handle, Steps 1 + 3); per-row decode; `RbdbClosedError` | R4, R17, R18 |
| TM9 | T: torn stick DB / WAL leftover / broken references → stick flagged corrupted | Step 14 temp build + `os.replace` + `journal_mode=DELETE` + reopen check + `foreign_key_check`; template default until the stick check | R62, R63, R67, R90 |
| TM10 | T/D: sandbox swap loses the real Rekordbox folder (A8) | Step 10 probe first; refuse while Rekordbox runs; sha256 manifest before + after; never auto-delete | R49, R50 |
| TM11 | I: parity / RB-diff reports leak titles or paths into git | Step 4 reports under git-ignored `tmp/rbdb/`, ids + column names + counts only | R22 |
| TM12 | T: concurrent in-process writers (live handles, play count, phrase writer) | `db_lock` → connection lock (fixed order, Step 5) + `BEGIN IMMEDIATE` + `busy_timeout`; one engine per file | R4, R29, R48 |
| TM13 | T/E: supply chain — swapped wheel, wrong fork | `==0.6.5` pin, wheel sha256 recorded (Dependencies) and checked in T1, never `sqlcipher3-wheels`, cipher version check | R12 |
| TM14 | I/T: backups hold library copies; restore overwrites the live DB; restore input names a foreign path | sets beside `master.db` (same ACL as the db); restore CLI-only with app + Rekordbox closed; `family` + `stamp` allowlisted, no path argument; `quick_check` before copy-in; `.prerestore-` set first; spread retention + pinned baseline keep a clean set for damage found weeks later (Step 8) | R41, R43, R80, R98 |
| TM15 | T/D: unexpected backend values via `POST /api/settings`; a bad stored value blocking every save | `require_session` (unchanged) + strict `Literal \| None` → 422; `SettingsManager.load()` repairs invalid / null to `auto` (Step 9a) | R46, R76 |
| TM16 | T/I: Cloud Library Sync — Rekordbox online during sandbox / RB-diff pushes test-copy changes (deletes, renames) to the cloud, to other devices and back into the real library | Step 10 offline only: adapters down before + during, Pioneer-tree fingerprints outside the swap, restore before reconnecting; D4 | R81, R82 |
| TM17 | T/E: crafted or damaged stick `exportLibrary.db` (players, other tools) read by `/api/usb/history` and the USB sync | Step 13 reader `mode=ro`, `query_only`, `trusted_schema = OFF`, allowlisted tables / columns, typed errors | R78, R85 |

### Residual risk
- Rekordbox's own integrity rules are undocumented (A2): RB-diff covers measured ops, never all. Same-user malware can edit `master.db` or read the key file — as today (rbox carries the key in its binary; the key is public). Accepted: local-first, personal use.
- Normal live use with Cloud Library Sync on: app writes sync like Rekordbox's own once bookkeeping matches (TM3); a bookkeeping error could spread to the cloud copy before anyone notices → why defaults flip only after RB-diff + acceptance, and every session starts with a verified backup set, kept back to 8 weeks + the pre-rbdb baseline (Step 8).

## Migration Path

Migration-Path pass 2026-12-02 (revision 2: settings load repair, schema fallback, backup family, stick play count + history); revision 3 (2026-12-16): unchanged shape — smart lists edited in place keep their ID (stick sync profiles that store playlist ids keep working), rbox-written rule `Id` corrected on first edit; revision 3.1 (2026-12-17, PR #142 review): settings switches tri-state (`auto` stored, flips in code), backup retention 5 newest + 8 weekly + pinned baseline. Applicable: `master.db` write semantics, settings shape, new on-disk files, USB export bytes, test gates, removed template.

### Before → After
- **Data shape today:** rbox writes `master.db` (whole-row updates, stale USN on `update_content_<fk>`, FK-nulling `delete_artist`); stick DB = copy of a 16-slot template mutated in place, WAL hack, columns the sync never sets keep template values (rbxport gap #7, `docs/reference/rbxport/export.md:459` — partly fixed since: file type, sample rate, bit depth come from the file, `app/usb_one_library.py:80-98`, `:1086-1091`); settings without backend keys.
- **Data shape after:** no DDL change in `master.db` — rbdb writes the same columns in the same formats; deliberate deviations (Scope) + new writes (Steps 11-12) only after RB-diff. settings.json: `rekordbox_db_backend` + `usb_onelib_writer` stored as `auto` (default) unless the owner pins a value; `auto` resolves in code — rbox → own at T10 (`AUTO_DB_BACKEND`), template → schema at T14b (`AUTO_ONELIB_WRITER`); the Settings GET → POST round trip keeps `auto`, so both flips reach installs that saved settings before (R97); both keys retired T17; a null / invalid stored value is repaired to `auto` on load (WARNING), never written back as an error. New files: key file `%APPDATA%/MusicLibraryManager/rbdb-keys.json` (D3 a), backup sets `master.db.rbdbbak-<stamp>` (+ `-wal`, XML) beside `master.db` (≤ 13: 5 newest + ≤ 8 weekly) + one pinned `master.db.rbdbbase-<stamp>` set from before the first rbdb write (kept ≥ 8 weeks past T17, deleted by hand) — ≈ 14 × (db + wal), owner PC ≈ 0.8 GB; same naming as the shipped `.mergebak-` / `.phrasebak-` sets, which stay restorable; dev reports `tmp/rbdb/`. Stick: `exportLibrary.db` built from schema each sync (as the template copy was), every content column set explicitly (library value or schema default — no template leftovers; `djPlayCount` now the library's play count instead of 0), `journal_mode=DELETE`, no `-wal`; export.pdb track rows read those values back (`app/usb_one_library.py:1625-1637`) → leftover template values vanish there too and `play_count` carries the library value; PDB byte layout unchanged (`tests/test_pdb_structure.py`).
- **Existing-data handling:** none to migrate — rbdb reads existing libraries as they are; existing backup sets keep their names and restore paths; next stick sync rebuilds the stick DB (as today).

### Backfill / forward-compat
- Migration script: none (no schema change); new setting keys come from `SettingsManager.DEFAULT` (`auto`) via the load merge (`app/services.py:953-963`) and the load repair (`:964-968` pattern).
- Old client reads new data: yes — rbox builds read rbdb-written rows (same schema; parity-tested); old builds ignore the new setting keys (`SetReq` `extra=allow`); sticks from the schema builder read by rbox-based readers (same schema, R61 cross-check while rbox exists); old `phrase_db_writer` names still restore every family set (wrappers, R88).
- Rollback: T1-T8 → code revert, nothing user-visible (default `rbox`; backup functions back in `app/phrase_db_writer.py` by the revert). T9a-T16 → pin `rekordbox_db_backend = rbox` / `usb_onelib_writer = template` in settings.json (or `LMS_RB_BACKEND=rbox`) + restart — the pin survives every Settings save (GET returns the stored value); library → `python scripts/rbdb_tool.py restore rbdbbak|rbdbbase <stamp>` (app + Rekordbox closed; current files kept as a `.prerestore-` set; restoring an older set also undoes the changes made after it). Unknown schema or key problem before T17 → automatic fallback to rbox (no action). T17 → `git revert <T17 merge>` + `pip install -r requirements.txt` (rbox 0.1.7 back by the revert) + the same pins (`AUTO_DB_BACKEND` / `AUTO_ONELIB_WRITER` stay `own` / `schema` from T10 / T14b) → template + rbox path back.

### User-visible behavior during migration
- Nothing changes until a default flips; the app starts as before. `own` with a missing / wrong key or an unknown Rekordbox schema → falls back to rbox + WARNING (until T17); after T17 a key problem → live mode refuses with "Rekordbox database key missing or wrong", XML mode works; unknown schema → library read-only with a clear message. A hand-edited bad backend value in settings.json → `auto` used, Settings save keeps working. A default flip (T10, T14b) reaches every install whose settings.json holds `auto` — also after Settings saves; an explicit pin stays. First write per session: backup pause ≤ 8 s (copy ≤ 3 s + verify ≤ 5 s, Perf PF7). Stick export: same UI; more than 16 tracks no longer needs slot growth; the stick database carries the library's play counts (what a player shows = hardware test, deferred).

## Performance Budget

Perf-Budget pass 2026-12-02 (revision 2: PF7 = family set + verify, PF9 shared handle; revision 3: PF3 adds the bulk name lookups of the USB sync; revision 3.1: PF7 set count + disk for the spread retention). No rbox timings exist in the repo (searched `docs/`, `app/`, `CHANGELOG.md`) → relative budgets measured side by side by `parity-read`; absolute numbers marked "(estimate)".

| Path | Budget | Measured today | Source |
|---|---|---|---|
| PF1 open `master.db` (key derivation + validate + fingerprint) | p95 ≤ 400 ms per connection / ≤ 20 MB | untested; SQLCipher 4 PBKDF2-HMAC-SHA512 256 000 iterations per open (default) → 100-300 ms (estimate) | `tests/test_rbdb_perf.py`, R24 report |
| PF2 `get_contents` (4719 tracks) | ≤ 1.2 × rbox on the same copy; p95 ≤ 1.5 s / ≤ 150 MB peak | untested | R24 report |
| PF3 `get_cues` + playlist tree + MyTags + `get_artists` / `get_albums` (USB sync name lookup) | ≤ 1.2 × rbox | untested | R24 report |
| PF4 single write (`update_content` + USN) | p95 ≤ 50 ms warm, backup excluded | untested | perf test on fixture |
| PF5 playlist op incl. XML rewrite (1000 nodes) | p95 ≤ 150 ms | untested; owner XML size unknown | perf test + R40 timings |
| PF6 batch: 500 songs into one playlist | ≤ 2 s, one transaction, one XML write | untested | perf test |
| PF7 first-write backup set (≤ 300 MB `master.db`) | copy ≤ 3 s + verify (temp copy + `quick_check`) ≤ 5 s, once per session; ≤ 13 `.rbdbbak-` sets (5 newest + ≤ 8 weekly) + 1 `.rbdbbase-`; disk ≤ 14 × (db + wal) | untested (`backup_master_db` copy2 pattern unmeasured); size: owner `master.db` 50.4 MB + `-wal` 4.4 MB (2026-12-17) → ≈ 0.8 GB | R41, R98 + owner timing in T8 |
| PF8 stick DB build (5000 tracks, 300 playlists) | ≤ 15 s local build + copy / ≤ 200 MB | untested (template path grows slots one by one) | perf test + R67 timing |
| PF9 shared handle: a route read while the library load runs `get_contents` | waits ≤ PF2 (one lock per connection); single small read p95 ≤ 20 ms when idle | untested (rbox: per-thread handles, parallel) | perf test (2 threads) + R24 timings |

### Worst-case scenario
- Input shape: 50 000 tracks (10 ×), 5000 playlists, `masterPlaylists6.xml` 5 MB, `master.db` 1 GB, stick on USB 2 / FAT32.
- Expected impact (estimates): full read 5-10 s (load runs in a background thread already) — other DB reads wait behind it on the shared handle (PF9); XML rewrite 0.5-1 s per playlist op; backup set copy 3-10 s + verify up to 15 s once per session; stick build ~60 s locally + copy at USB speed.
- Mitigation if exceeded: batch APIs (one transaction + one XML write per op batch); backup once per session, not per op; build the stick DB on the local disk, copy once; if PF1 > 400 ms → reuse the derived raw key (`PRAGMA key = "x'<key><salt>'"`, derived once with stdlib `hashlib.pbkdf2_hmac`) for further connections; if PF9 hurts → the library load reads in pages (lock released between pages) or gets its own read-only rbdb handle (still one engine per file); if verify > 5 s → verify right after the backup in a background thread and refuse the *next* write until it passed.

## API / UX Surface

### Backend (FastAPI)
- New routes: none.
- Changed routes:
  - `GET /api/library/status` (`app/main.py:4688`, open GET) — **changed**: + `db_backend` (`"rbox"` / `"own"`), + `db_backend_state` (until T17: `ok` / `fallback_key_missing` / `fallback_wrong_key` / `fallback_schema_unknown`; after T17: `ok` / `key_missing` / `wrong_key` / `read_only_schema_unknown`) from cached state, no DB access per call; no key, no new path (R45).
  - `POST /api/settings` (`app/main.py:5461`) — **changed**: `SetReq` declares `rekordbox_db_backend: Literal["auto","rbox","own"] | None = None` and `usb_onelib_writer: Literal["auto","template","schema"] | None = None` (strict → 422 on any other value, `null` = `auto`, `require_session` unchanged, R46). The route replaces the whole file with `model_dump()` + extras and both UI writers post back the whole GET payload → **`GET /api/settings` (via `SettingsManager.load()`) returns the stored value — `auto` unless pinned, never the resolved backend — and never an invalid one**: null / invalid stored values are repaired to `auto` + WARNING, so one hand-edited typo cannot 422 every later save (R76), and the round trip never freezes today's resolved value into settings.json (R97). Resolved backend = `GET /api/library/status` `db_backend`. Both keys retired in T17 (`_LEGACY_KEYS`).
  - `POST /api/usb/history` (`app/main.py:3888`) — **changed** internally (`app/usb_play_history.py` `_read_one_library` on the rbdb reader, hardened open), response shape as since PR #159: `{"sessions": [{"name", "date", "sources", "tracks": [{"seq", "path", "title"}]}], "warnings": []}`, 404 only without `exportLibrary.db` and `export.pdb` (R78).
  - Every other route: unchanged contract (Non-goal); live routes now run on rbdb after T10.

### Frontend (React)
- None. No new screen, no Settings control — the migration switch lives in settings.json / env and goes away in T17.

### Tauri (Rust commands)
- None — `master.db` stays in the Python sidecar (OQ7).

### CLI / sidecar logs
- No new stdout markers (`LMS_TOKEN=` untouched).
- **New** owner CLI `scripts/rbdb_tool.py`: `key set|check` (key via `getpass` / stdin only), `schema`, `codegen`, `census [--tests]`, `parity-read`, `parity-write` (both on copies A / B), `restore <family> <stamp>` (no path argument), `sandbox probe|swap|restore` (offline only), `rb-diff`, `onelib-extract`; exit 0 PASS / 1 diff / 2 refused.
- **Changed** release workflow (`.github/workflows/release.yml`, T9c, only with D3 a): writes the git-ignored key module before the sidecar build.
- New log markers — see `## Telemetry`.

## Telemetry

- Log markers (never the key, never titles; INFO unless noted):
  - `op=rbdb_open mode=ro|rw db_version=<n> schema_known=<bool> journal=<mode> elapsed_ms=<n>`
  - `op=rbdb_write kind=<method> rows=<n> usn=<from>-<to> elapsed_ms=<n>`
  - `op=rbdb_refused kind=<method> reason=rekordbox_running|schema_unknown|xml_missing|referenced|read_only|no_backup|closed` (WARNING)
  - `op=rbdb_xml_drift db_only=<n> xml_only=<n>` (WARNING)
  - `op=rbdb_smartlist_id_fixed playlist_id=<id>` (INFO; caller's rule `Id` ≠ ID, overwritten)
  - `op=rbdb_backup family=rbdbbak|rbdbbase bytes=<n> kept=<n> weekly=<n> copy_ms=<n> verify_ms=<n> ok=<bool>`
  - `op=rbdb_row_skip table=<t> id=<id> err=<type>` (WARNING, first per table per open)
  - `op=rbdb_backend backend=rbox|own source=env|pin|auto|fallback reason=key_missing|wrong_key|schema_unknown` (WARNING when `fallback`)
  - `op=rbdb_close_all handles=<n> reason=unload|restore`
  - `op=settings_repair key=<k> reason=invalid|null|retired_pin` (WARNING; value not logged)
  - `op=onelib_build tracks=<n> playlists=<n> histories=<n> bytes=<n> elapsed_ms=<n> wal_left=<bool> fk_violations=<n>`
  - `rbdb_tool.py sandbox`: `op=sandbox_offline_check adapters_up=<n>` + `op=sandbox_outside_change paths=<n>` (CLI log, `tmp/rbdb/`)
- Counters / timing: per-op `elapsed_ms`; parity + RB-diff reports in `tmp/rbdb/`.
- Health surface: `GET /api/library/status` `db_backend` + `db_backend_state` — not `/api/system/health` (field-pinned, open by design, `app/main.py:3657-3663`).
- User-visible: existing 409 / error texts ("Rekordbox is running…"), plus "Rekordbox database key missing or wrong" when live mode cannot open.

## Test Plan

Test-Plan pass 2026-12-02 (revision 2: R4, R41-R47, R61 reworked; R76-R92 added for the round-1 reasons, TM16, TM17 and own finds); revision 3 (2026-12-16): R21, R47, R68, R89 reworked, R17 / R40 / R67 back-references, R93-R96 added for round-2 reasons 1 + 5; revision 3.1 (2026-12-17, PR #142 review): R38, R41, R44, R46, R74, R76 reworked, R97 (default flip reaches saved settings) + R98 (pinned baseline + spread retention) added. `owner` rows run on the owner PC against library copies (agents may not copy `master.db`); their results go into `## Implementation Log` as counts only. Timing asserts in `tests/test_rbdb_perf.py` run only with `LMS_PERF=1` (CI runs `pytest tests/` unfiltered, `.github/workflows/ci.yml:64`); the functional part always runs. Tests that need the real keys skip without `REKORDBOX_DB_KEY` / `REKORDBOX_ONELIB_KEY`.

| ID | Layer | Test file | Case | Covers (Threat / OQ / Step) |
|---|---|---|---|---|
| R1 | py | `tests/test_rbdb_connection.py::test_open_ro_rw_validate_close` | fixture opens ro + rw with the test key; after `close()` the file can be renamed | Step 1, OQ3 |
| R2 | py | `tests/test_rbdb_connection.py::test_wrong_key_typed_error_no_secret` | wrong key → `WrongKeyError`; message has no key, no `PRAGMA` | TM4, TM6 |
| R3 | py | `tests/test_rbdb_connection.py::test_uri_path_with_space_hash_percent` | path with ` `, `#`, `%` opens | Step 1 |
| R4 | py | `tests/test_rbdb_connection.py::test_shared_handle_threads_and_use_after_close` | one handle, 3 threads (2 read loops + 1 write) → no `ProgrammingError`, counter consistent; `close()` from a fourth thread works; any later call → `RbdbClosedError`, process alive | TM8, TM12, Step 1, F1 |
| R5 | py | `tests/test_rbdb_keys.py::test_chain_order_env_file_injected` | resolution order; `KeyMissingError` names sources only | Step 1, D3 |
| R6 | py | `tests/test_rbdb_keys.py::test_key_never_logged_or_repr` | caplog DEBUG over open / wrong key / write; `repr` masked | TM4 |
| R7 | py | `tests/test_rbdb_keys.py::test_key_allowlist_rejects_quote_and_semicolon` | rejected before any SQL | TM5 |
| R8 | py | `tests/test_rbdb_timefmt.py::test_format_utc_ms_incl_microsecond_zero` | µs 0 → `.000`; local tz → UTC | Step 1, OQ4 |
| R9 | py | `tests/test_rbdb_timefmt.py::test_parse_variants_never_raise` | `+00:00`, `Z`, `-05:00 (Central Daylight Time)`, garbage → raw | Step 1 |
| R10 | py | `tests/test_rbdb_guard.py::test_main_process_only` | `rekordbox.exe` / `Rekordbox.exe` → True; `rekordboxAgent.exe` alone → False; `None` names skipped | TM1, Step 1 |
| R11 | py | `tests/test_rbdb_boundary.py::test_rbdb_imports_stdlib_sqlcipher3_psutil_only` | AST scan of `app/rbdb/` | Step 1, D2, OQ7, OQ10 |
| R12 | py | `tests/test_rbdb_boundary.py::test_binding_official_sqlcipher4` | no `sqlcipher3-wheels` distribution; `PRAGMA cipher_version` 4.x | TM13, OQ8 |
| R13 | py | `tests/test_rbdb_schema.py::test_fixture_46_tables_282_indexes_mit_header` | DDL module builds the fixture; attribution header present | Step 2, OQ12 |
| R14 | py | `tests/test_rbdb_schema.py::test_unknown_fingerprint_reads_ok_writes_refused` | altered column → `SchemaUnknownError` on write | TM6, Step 2 |
| R15 | py | `tests/test_rbdb_schema.py::test_identifier_allowlist` | unknown table / column name → rejected | TM5 |
| R16 | py | `tests/test_rbdb_schema.py::test_codegen_up_to_date_and_rbox_names` | regenerated `tables.py` == committed; attr names match `_rbox.pyi` fields (skips once rbox is gone) | Step 2, OQ1 |
| R17 | py | `tests/test_rbdb_reads.py::test_row_mapping_protocol_like_rbox` | `to_dict`, `get`, `update`, attr access, `commnt`, `dj_play_count` | Step 3, OQ1, TM8 |
| R18 | py | `tests/test_rbdb_reads.py::test_get_cues_skips_bad_row_only` | one undecodable cue → others returned, `op=rbdb_row_skip` | Step 3, TM8, OQ2 |
| R19 | py | `tests/test_rbdb_reads.py::test_share_and_xml_path_rbox_rule` | present / absent | Step 3 |
| R20 | py | `tests/test_rbdb_reads.py::test_tombstones_listed_and_tree_shape` | `rb_local_deleted=1` row returned; tree node fields | Step 3 |
| R21 | py | `tests/test_rbdb_census.py::test_parity_methods_present` | method set = live census (handle calls + string-literal names over `app/` + `scripts/`, not a frozen list; 36 MasterDb names on `main` 2026-12-16) ⊆ `MasterDb`; OneLibrary names used by app ⊆ reader ∪ builder; a name added to `app/` without an rbdb method fails | Steps 3, 13, 14, OQ1 |
| R22 | py | `tests/test_rbdb_tool.py::test_reports_ids_and_counts_only` | report key allowlist; no fixture title / path strings | TM11, Step 4 |
| R23 | py | `tests/test_rbdb_tool.py::test_parity_read_flags_injected_diff` | one changed cell → exit 1 | Step 4 |
| R24 | owner | `scripts/rbdb_tool.py parity-read` on a library copy | 0 diffs, all tables; timings rbox vs rbdb; schema capture → fingerprint PR | Step 4, OQ3, OQ9, PF1-PF3 |
| R25 | py | `tests/test_rbdb_bookkeeping.py::test_usn_counter_row_usn_timestamps` | n ops → counter + n, rows stamped, RB format | Step 5, TM3, OQ4 |
| R26 | py | `tests/test_rbdb_bookkeeping.py::test_error_mid_op_rolls_back` | counter + rows unchanged | TM3 |
| R27 | py | `tests/test_rbdb_bookkeeping.py::test_refuse_rekordbox_at_enter_and_commit` | decoy process appears before commit → nothing written | TM1 |
| R28 | py | `tests/test_rbdb_bookkeeping.py::test_id_schemes` | `rand28` ≥ 100 unused; `uuid4` for song-playlist rows | Step 5 |
| R29 | py | `tests/test_rbdb_bookkeeping.py::test_two_threads_serialised` | counter consistent, no `database is locked` | TM12 |
| R30 | py | `tests/test_rbdb_write_content.py::test_dirty_columns_only` | concurrent change to another column survives | TM7, Step 5 |
| R31 | py | `tests/test_rbdb_write_content.py::test_fk_by_name_get_or_create_bumps_usn` | album / artist / genre / key | Step 5, OQ2 |
| R32 | py | `tests/test_rbdb_write_content.py::test_delete_artist_refused_while_referenced` | | Step 5 |
| R33 | py | `tests/test_rbdb_write_content.py::test_create_content_field_set` | ID, UUID, `rb_file_id`, `MasterSongID`, device ids, `ContentLink`, `FileType`, dates, `HotCueAutoLoad`; duplicate path refused | Step 7, OQ4, OQ12 |
| R34 | py | `tests/test_rbdb_write_playlists.py::test_live_backend_call_patterns` | create / folder / add / move / remove / rename / delete with `app/live_database.py` argument shapes | Step 6 |
| R35 | py | `tests/test_rbdb_playlist_xml.py::test_node_fields_unknown_attrs_kept` | hex ids, Attribute, ms Timestamp | Step 6, OQ4 |
| R36 | py | `tests/test_rbdb_playlist_xml.py::test_commit_fail_and_replace_fail` | commit fails → XML untouched; replace fails → drift logged + flagged | TM2 |
| R37 | py | `tests/test_rbdb_playlist_xml.py::test_xml_missing_refuses` | | TM2, OQ5 |
| R38 | py | `tests/test_rbdb_playlist_xml.py::test_special_playlist_nodes_optional` | node absent (100000 on the fixture) → no node created, no warning, not counted by `xml_drift()`; node present (200000 `Id="30D40"`, as in the owner's XML) → its `Timestamp` patched when the row changes, node removed when the playlist is deleted, `xml_drift()` = 0 | Step 6, TM2 |
| R39 | py | `tests/test_rbdb_tool.py::test_parity_write_allowlist` | 3 deviations pass, any other diff fails | Step 8 |
| R40 | owner | `scripts/rbdb_tool.py parity-write` on two copies | 0 unexplained diffs; timings | Step 8, OQ9, PF5, TM3 |
| R41 | py | `tests/test_rbdb_backup.py::test_session_set_once_verified_family_cap` | `.rbdbbak-` set (db + `-wal` + XML) once per session; verify on a temp copy with the fixture key + `quick_check`; `.mergebak-` / `.phrasebak-` sets untouched by the prune (retention + baseline → R98) | Step 8, TM14, PF7 |
| R42 | py | `tests/test_rbdb_backup.py::test_no_backup_no_write` | unwritable dir or failing verify → `WriteRefusedError`, DB unchanged | Step 8 |
| R43 | py | `tests/test_rbdb_backup.py::test_restore_refuses_when_app_up_or_set_bad_keeps_prerestore` | health port answering → refused; decoy Rekordbox → refused; set without `master.db` or failing `quick_check` → refused; success → `.prerestore-` set exists, sidecars removed | TM14, Migration rollback |
| R44 | py | `tests/test_rekordbox_backend.py::test_resolution_setting_env_default_fallback` | stored `auto` → `AUTO_DB_BACKEND` (`rbox` until T10); stored `rbox` / `own` pin wins over `auto`; env wins over both; `own` + missing / wrong key → rbox + WARNING `source=fallback`; resolved once per process (N6) | Step 9a, Migration |
| R45 | py | `tests/test_rekordbox_backend.py::test_library_status_backend_fields` | route smoke; `db_backend` + every `db_backend_state` value reachable; no DB open per call | API, Step 9a |
| R46 | py | `tests/test_rekordbox_backend.py::test_settings_unknown_backend_422` | `POST /api/settings` with `"rekordbox_db_backend": "x"` → 422; `"auto"` / `null` → 200 (stored `auto`); no token → 401 | TM15, API, Step 9a |
| R47 | py | `tests/test_rekordbox_backend.py::test_unload_closes_handles` | handles opened from 3 worker threads; mode switch / unload / shutdown → `close_all()` → file renamable (Windows) / no open fd (POSIX); next access reopens | Step 9b, OQ2, gap 10 |
| R48 | py | `tests/test_rekordbox_backend.py::test_live_backend_on_rbdb_fixture` | `LiveRekordboxDB` on the fixture with `own`: load, playlists, cue read, metadata edit, playlist add; `scripts/check_attr_defined.py` = 0 | Step 9b, TM12 |
| R49 | owner | `scripts/rbdb_tool.py sandbox probe` (+ `swap` / `restore` if needed) | real folder byte-equal afterwards | Step 10, TM10, A8 |
| R50 | py | `tests/test_rbdb_tool.py::test_swap_refuses_and_verifies_manifest` | tmp dirs; decoy process → refused; tampered backup → restore refused | TM10 |
| R51 | owner | RB-diff + "opens without repair" — playlists, content edits, import, artists | checklist PASS → `AUTO_DB_BACKEND = "own"` (T10) | Step 10, TM3, OQ5 |
| R52 | owner | `rekordboxAgent` alone for 10 min | `master.db` fingerprint unchanged | Step 10, TM1 |
| R53 | py | `tests/test_rbdb_write_extras.py::test_delete_content_13_tables_usn` | | Step 11, OQ5 |
| R54 | py | `tests/test_rbdb_write_extras.py::test_mytag_create_link_unlink_delete` | | Step 11 |
| R55 | owner | RB-diff delete + MyTag | Rekordbox shows the same state | Step 11, A5 |
| R56 | py | `tests/test_rbdb_write_extras.py::test_cue_crud` | | Step 12 |
| R57 | py | `tests/test_rbdb_write_extras.py::test_smart_list_update_xml_timestamp` | | Step 12 |
| R58 | py | `tests/test_rbdb_write_extras.py::test_history_rows_and_play_count` | | Step 12 |
| R59 | owner | RB-diff cues + smart list + history | | Step 12, A2 |
| R60 | py | `tests/test_rbdb_onelib.py::test_extracted_ddl_equals_template` | real onelib key only | Step 13 |
| R61 | py | `tests/test_rbdb_onelib.py::test_reader_reads_builder_output` | test key; with the real key a copy of the builder output is also opened by rbox (after rbdb closed it, one engine per file) while rbox is installed | Step 13, Migration |
| R62 | py | `tests/test_rbdb_onelib.py::test_build_atomic_delete_journal_integrity` | no `-wal` / `-shm` / `-journal`; `integrity_check` ok | Step 14, TM9, OQ6 |
| R63 | py | `tests/test_rbdb_onelib.py::test_failure_before_replace_keeps_old_db` | old file byte-equal | TM9 |
| R64 | py | `tests/test_rbdb_onelib.py::test_500_tracks_no_slot_cap` | | Step 14, OQ2 |
| R65 | py | `tests/test_rbdb_onelib.py::test_every_content_column_set` | no placeholder / NULL where the library has a value | Migration (USB bytes) |
| R66 | py | `tests/test_usb_export_fields.py`, `tests/test_usb_resync.py`, `tests/test_pdb_structure.py` green with `usb_onelib_writer=schema` | | Step 14, Migration |
| R67 | owner | stick check: 40 tracks + 3 playlists → Rekordbox device view; timing | | Step 14, A4, PF8, TM9 |
| R68 | py | `tests/test_rbdb_boundary.py::test_no_importorskip_rbox` | no `importorskip("rbox"` left in `tests/` (24 on `main` 2026-12-16, incl. the 2 "app.main needs rbox" gates) | Step 15 |
| R69 | CI | T15 PR body: `pytest -rs` skip reasons before / after | no new skip | Step 15 |
| R70 | py | `tests/test_rbdb_census.py::test_no_import_rbox` | `app/` + `scripts/` (enabled in T17) | Steps 16-17, G6, OQ11 |
| R71 | py | `tests/test_rekordbox_running_guard.py` on `app.rbdb.guard` | protected routes still 409 | Step 16, TM1 |
| R72 | py | `tests/test_database.py::test_standalone_master_db_refused` | | Step 16 |
| R73 | owner | frozen smoke: `npm run tauri build` → live library on rbdb + stick export | | Step 17, OQ8 |
| R74 | py | `tests/test_services.py::test_retired_backend_keys_dropped` | both keys dropped on load; stored `auto` → silent; stored `rbox` / `template` pin → WARNING `reason=retired_pin` | Step 17, Migration |
| R75 | perf | `tests/test_rbdb_perf.py` (`LMS_PERF=1`) | PF1, PF2, PF4, PF5, PF6, PF8, PF9 budgets on 5000 synthetic rows | Perf |
| R76 | py | `tests/test_services.py::test_settings_invalid_backend_repaired_on_load` | settings.json with `"rekordbox_db_backend": "owm"` / `null` → `GET /api/settings` returns `auto` + `op=settings_repair`; `POST` of that GET payload → 200 (no 422); same case for `usb_onelib_writer` (added with T14b) | TM15, Steps 9a + 14, API |
| R77 | py | `tests/test_rekordbox_backend.py::test_unknown_schema_falls_back_to_rbox` | fixture with an altered column + `own` → rbox handle (stubbed) + WARNING `reason=schema_unknown`, state `fallback_schema_unknown`; with the T17 flag → read-only `rbdb`, writes refused | TM6, Step 9a |
| R78 | py | `tests/test_usb_history_route.py::test_history_route_on_builder_stick` | builder-made stick (test key) with 1 history (parent `0`) + 2 entries → `POST /api/usb/history` 200, keys `sessions[].name/date/sources[]/tracks[].seq/path/title` + `warnings[]` as today (`app/usb_play_history.py`); neither `exportLibrary.db` nor `export.pdb` → 404, only `export.pdb` → 200; no token → 401 | Step 16, API, TM17, gap 12 |
| R79 | py | `tests/test_validate_real_world.py::test_snapshot_tables_on_rbdb_fixture` | `snapshot_tables(rbdb.MasterDb(fixture))` → all 46 tables, `skipped == {}` (cue rows with NULL columns included), membership tables walked | Step 16 |
| R80 | py | `tests/test_rbdb_tool.py::test_restore_family_and_stamp_validated` | unknown family, stamp with `..`, `/`, `\`, drive letter or wrong shape → exit 2 before any file op; valid stamp without a set → exit 2 | TM14, Step 8 |
| R81 | py | `tests/test_rbdb_tool.py::test_sandbox_refuses_online_and_flags_outside_writes` | stubbed `psutil.net_if_stats` with an adapter up → exit 2; adapter comes up mid-run → run marked invalid; tmp Pioneer tree changed outside the sandbox → reported, exit 1 | TM16, Step 10 |
| R82 | owner | offline sandbox run (part of every R49 / R51 / R55 / R59 / R67 session) | adapters down the whole run; Pioneer trees unchanged outside the sandbox / swapped folder; real folder restored before reconnecting | TM16, D4 |
| R83 | py | `tests/test_rbdb_onelib.py::test_play_count_and_history_parent_zero` | builder writes `djPlayCount` from the row dict; `add_history(parent_id=0)` + `add_history_content` → reader returns them | Step 14, gaps 11 + 12 |
| R84 | py | `tests/test_rbdb_write_content.py::test_integer_columns_full_int64` | `Analysed` = `0xFFFFFFFF`, a column = `2**40` → write + read back equal; `105` unchanged | Step 3, gap 13 |
| R85 | py | `tests/test_rbdb_onelib.py::test_reader_hardening` | reader connection: `query_only = 1`, `trusted_schema = 0`, opened `mode=ro`; a write attempt raises; a table outside `ddl.py` is not read | TM17, Step 13 |
| R86 | py | `tests/test_rbdb_tool.py::test_parity_tools_one_engine_per_file` | `parity-read` / `parity-write` with stubbed engines → rbox and rbdb never receive the same path | Step 4, Step 8, round-1 reason 9 |
| R87 | py | `tests/test_rbdb_tool.py::test_key_set_never_from_argv` | `key set <value>` → exit 2, value not echoed; stdin pipe path stores the key file; `getpass` used on a TTY | TM4, Step 4 |
| R88 | py | `tests/test_phrase_db_writer.py` (existing backup tests `:408-655`) | green unchanged after the move to `app/rbdb/backup.py` | Step 8, round-1 reason 8 |
| R89 | py | `tests/test_rekordbox_backend.py::test_close_all_then_restore_then_read` | open shared handle; `app.rbdb.backup.restore_master_db` run in-process (no app caller on `main`; guard for future ones) calls `close_all()` → set copied in → next read sees restored rows, no "hmac check failed" | Step 9b, gap 10 |
| R90 | py | `tests/test_rbdb_onelib.py::test_foreign_key_check_empty` | builder output (test key) `PRAGMA foreign_key_check` empty; with the real onelib key the template's own check result recorded for comparison | Step 14, TM9, F2 |
| R91 | py | `tests/test_rbdb_keys.py::test_injected_module_optional_and_ignored` | chain works without `_injected_keys.py`; `git check-ignore app/rbdb/_injected_keys.py` true | Step 9c, TM4 |
| R92 | py | `tests/test_usb_export_fields.py::test_play_count_reaches_stick_with_schema_writer` | `usb_onelib_writer=schema` → `exportLibrary.db` `djPlayCount` and export.pdb `play_count` = library value | Step 14, gap 11 |
| R93 | py | `tests/test_rbdb_reads.py::test_name_lookup_on_rbdb` | `app.usb_manager._NameLookup(rbdb.MasterDb(fixture), "get_artists", "get_artist_by_id")` and the album pair → fixture names; bulk getter forced to raise → per-id fallback still returns names; unknown id → `""` | Step 3, OQ1, round-2 reason 1 |
| R94 | py | `tests/test_metadata_fixer_applier.py::test_snapshot_and_revert_on_rbdb_fixture` | facade on an `own` fixture library: `_content_snapshot` keys = rbox field names; apply one fix → revert restores the column (`_restore_column`), `rb_local_usn` bumped; `get_artist_by_id` passthrough returns the row | Step 9b, OQ1, round-2 reason 1 |
| R95 | py | `tests/test_rbdb_write_playlists.py::test_create_playlist_node_smart_list_id` | `create_playlist_node(name, 4, parent, seq, None, rule)` → row Attribute 4, rule root `Id` = new ID (signed int32), XML node `Attribute="4"`, USN as rbox's create; `smart_list` with attribute ≠ 4 → `WriteRefusedError` | Step 6, TM3, round-2 reason 5 |
| R96 | py | `tests/test_rbdb_write_extras.py::test_update_smart_list_in_place` | fixture list with ID `3000000000` (≥ 2³¹) and a wrong rule `Id` → update keeps `ID`, `UUID`, `ParentID`, `Seq`; root `Id` = `-1294967296`; `op=rbdb_smartlist_id_fixed`; USN + `updated_at` bumped; XML: only that node's `Timestamp` changes; Attribute ≠ 4 → `WriteRefusedError` | Step 12, TM3, round-2 reason 5 |
| R97 | py | `tests/test_rekordbox_backend.py::test_default_flip_reaches_saved_settings` | no settings.json → `GET /api/settings` → `POST` of that whole payload (the `SettingsView` / `WaveformEditor` shape) → stored `"rekordbox_db_backend": "auto"`; `AUTO_DB_BACKEND` monkeypatched `rbox` → `own` (= the T10 flip) → fresh resolution = `own`, `GET /api/settings` still `auto`; a stored explicit `rbox` round-tripped the same way stays `rbox` after the flip; same case for `usb_onelib_writer` / `AUTO_ONELIB_WRITER` `template` → `schema` (added with T14b) | Steps 9a, 10, 14, Migration, PR #142 review 1 |
| R98 | py | `tests/test_rbdb_backup.py::test_baseline_pinned_and_spread_retention` | first-ever write on a fixture `master.db` → one verified `.rbdbbase-` set, no `.rbdbbak-`; later sessions never add a second baseline; 30 `.rbdbbak-` sets with stamps over 10 weeks → kept = 5 newest + oldest of each of the last 8 ISO weeks (exact list), set age from the stamp (mtimes shuffled); every prune leaves the baseline; `restore rbdbbase <stamp>` accepted | Step 8, A3, TM14, PF7, PR #142 review 2 |

OQ → tests: OQ1 R16, R17, R21, R93, R94 · OQ2 R18, R31, R47, R64, R83, R84, R89 · OQ3 R1, R24 · OQ4 R8, R25, R33, R35 · OQ5 R37, R51, R53, R55, R98 · OQ6 R62, R83, R90 · OQ7 R11 · OQ8 R12, R73 · OQ9 R24, R40, R51, R82 · OQ10 R11 · OQ11 R44, R69, R70, R77, R97 · OQ12 R13, R33.

## Task Queue

<!--
Small, individually-committable implementation tasks. Written by research-plan (Stage 3),
approved by the user at the Approval Gate. research-implement works ONE task per branch:
routine/<slug>-task-<N>. 1 task = 1 feature = 1 PR. Tick - [x] when the PR is merged.
Keep tasks small — a task too big to review in one PR must be split.
Each task should map back to a Step in ## Implementation Plan and have ≥1 row in ## Test Plan.
-->

Each line: `(size · Step · Tests)` → **DoD** + **dep**. Every task: own tests green, `python scripts/regen_maps.py` + FILE_MAP rows for its files, `feature_map --check` green. **local** = needs the owner PC (keys or library copy); remote routines skip it.

- [ ] **T1** `sqlcipher3==0.6.5` + `app/rbdb` errors / keys / connection / timefmt / guard + boundary tests; `pyproject.toml`, `backend.spec`, `.gitignore` (+ `app/rbdb/_injected_keys.py`), `app/rbdb/README.md` (boundary rules + key decode recipe, D3), dead `app/config.py:12`; registry `own-rekordbox-db-layer` → `in_progress`; `docs/features/_decisions.toml` `eigene-db-schicht-umfang` answered (D0) — (M · Step 1 · R1-R12) — DoD: CI green on Linux wheel + local Windows run; installed wheel sha256 = Dependencies digests; NVD check of SQLite 3.54.1 / SQLCipher 4.20.0 / OpenSSL 3.6.0 in PR body. dep: D1, D3.
- [ ] **T2** schema DDL module + `codegen` → `tables.py` + fingerprints + `tests/rbdb_fixture.py` — (M · Step 2 · R13-R16) — DoD: fixture builds in CI. dep: T1.
- [ ] **T3** rows + 20 census reads (incl. `_NameLookup`'s 4) + `get_<table>` + shared-handle lock + census rule (`rbdb_tool.py census` string scan) — (M · Step 3 · R17-R21, R93, R4 shared part) — dep: T2.
- [ ] **T4** `rbdb_tool.py` `key` / `schema` / `census [--tests]` / `parity-read` (copies A / B) + owner run #1 — (M · Step 4 · R22-R24, R86 read part, R87) — DoD: R24 PASS, owner fingerprint added to `KNOWN_MASTER_SCHEMAS`. dep: T3, **local**.
- [ ] **T5** `WriteSession` + USN + ids + content / artist writes — (M · Step 5 · R25-R32, R84) — dep: T3.
- [ ] **T6** playlist writes (+ `create_playlist_node` with smart-list root `Id`) + `playlist_xml.py` — (M · Step 6 · R34-R38, R95) — dep: T5.
- [ ] **T7** `create_content` — (S · Step 7 · R33) — dep: T5.
- [ ] **T8** backup-set family moved to `app/rbdb/backup.py` (+ `phrase_db_writer` wrappers, `.rbdbbak-` session sets with spread retention, pinned `.rbdbbase-` baseline, verify) + `restore <family> <stamp>` + `parity-write` (copies A / B) + owner run #2; registry note `rekordbox.toml:65` — (M · Step 8 · R39-R43, R80, R86 write part, R88, R98) — DoD: R40 PASS; `tests/test_phrase_db_writer.py` unchanged + green. dep: T6, T7, **local**.
- [ ] **T9a** `app/rekordbox_backend.py` switch + fallback (key missing / wrong key / unknown schema → rbox) + tri-state settings key (`DEFAULT` `auto`, `SetReq` `Literal["auto","rbox","own"] | None`, load repair, `active_backend()` + `AUTO_DB_BACKEND`) + `GET /api/library/status` fields; no call site moved yet — (M · Step 9a · R44-R46, R76, R77, R97) — DoD: `AUTO_DB_BACKEND = "rbox"`; R97 green; backend-index rows. dep: T8.
- [ ] **T9b** 6 open sites on the switch + `close_all()` (unload / mode switch / shutdown; `restore_master_db` guard) + facade callers on the switched handle (format swap, batch worker, analysis writer, metadata fixer) — (M · Step 9b · R47, R48, R89, R94) — DoD: `check_attr_defined.py` = 0; PF9 timing in PR body. dep: T9a.
- [ ] **T9c** release workflow writes `app/rbdb/_injected_keys.py` from secrets (only with D3 a) — (S · Step 9c · R91) — dep: T1.
- [ ] **T10** `sandbox` (offline check, Pioneer-tree fingerprints) + `rb-diff` + owner acceptance → `AUTO_DB_BACKEND = "own"` (stored `auto` follows, R97) — (M · Step 10 · R49-R52, R81, R82) — DoD: R49-R52 + R82 PASS logged. dep: T9b, **local**.
- [ ] **T11** `delete_content` + MyTag writes + RB-diff — (M · Step 11 · R53-R55) — dep: T10, **local** for R55.
- [ ] **T12** cues + in-place `update_smart_list` (contract of `smart-playlists-rekordbox-format`) + history + `set_play_count` + RB-diff — (M · Step 12 · R56-R59, R96) — dep: T10, **local** for R59.
- [ ] **T13** `onelib-extract` → `onelib/ddl.py` + hardened `OneLibraryReader` — (M · Step 13 · R60-R61, R85) — dep: T2, **local** (onelib key).
- [ ] **T14a** `OneLibraryBuilder` (temp build, FK order + check, history rows, `djPlayCount`, copy, replace, verify) — (M · Step 14 · R62-R65, R83, R90) — dep: T13.
- [ ] **T14b** `usb_one_library.py` schema path behind `usb_onelib_writer` (tri-state setting key `auto` + load repair + `AUTO_ONELIB_WRITER`, + export.pdb `dj_play_count` mapping) + owner stick check → `AUTO_ONELIB_WRITER = "schema"` — (M · Step 14 · R66-R67, R76 + R97 `usb_onelib_writer` cases, R92) — dep: T14a, **local**.
- [ ] **T15** test-gate migration (24 gated files on `main` 2026-12-16, 8 oracle reads, non-gated fake / guard-patch files from `census --tests`) — (M · Step 15 · R68-R69) — DoD: `census --tests` = 0. dep: T9b (seams), T13 (reader).
- [ ] **T16** guard ×4, OneLibrary reads ×4 (incl. `/api/usb/history`), scripts ×3 (`validate_real_world` snapshot on rbdb), dev probe deleted, standalone refused — (M · Step 16 · R71-R72, R78, R79) — dep: T9b, T13, T14a (builder stick for R78).
- [ ] **T17** remove rbox, template, half-row + WAL code, fallback, retired keys (pin WARNING); frozen smoke; docs + registry (+ note: delete the `.rbdbbase-` baseline by hand ≥ 8 weeks later) — (M · Step 17 · R70, R73-R74) — DoD: `rbdb_tool.py census` = 0; R73 PASS. dep: T10, T13, T14b, T15, T16 (not T11 / T12 — new writes are independent of the removal), **local** for R73.

20 tasks. Perf row R75 grows with the tasks: T1 (PF1), T3 (PF2), T5 (PF4), T6 (PF5, PF6), T9b (PF9), T14a (PF8).

## Review

Stage 3 Reviewer-Agent (`review_`). Unchecked box or rework reason → `rework_`.

### 2026-12-02 — round 1 (plan revision 1) — REWORK
Plan-Reviewer pass by agent res-owndb (no sub-agents): checklist worked top to bottom against `## Original Idea`, Goals, all plan sections, `## Findings` OQ2 gap ledger, and the code (`app/main.py:5295-5302`, `app/services.py:953-967`, `frontend/src/components/SettingsView.jsx:134-168`, `app/analysis_db_writer.py:34-37`, PyPI JSON + GitHub licence + OSV for `sqlcipher3`).

- [ ] Plan addresses all goals
- [x] Plan matches `## Original Idea` — no scope-creep
- [ ] Open questions answered or deferred
- [ ] Prior Art referenced — no duplicated past work
- [ ] Threat Model present + each threat has a test (or N/A justified)
- [x] Migration Path present + rollback documented (or N/A justified)
- [x] Performance Budget set + worst-case scenario documented (or N/A justified)
- [ ] API / UX Surface enumerated for every layer touched
- [x] Telemetry defined for shipped behavior (or N/A justified)
- [ ] Test Plan covers every Threat + every Step + every Perf row
- [ ] Task Queue items are small + independently committable + reference Steps + Tests
- [ ] Dependencies audited — new libs have Schicht-A entries
- [ ] Risk mitigations defined
- [x] Rollback path clear
- [x] Affected docs identified (`architecture.md`, `FILE_MAP.md`, indexes, `CHANGELOG.md`)

**Rework reasons:**
1. Gap ledger not fully traced (goals, open questions): OQ2 gaps 11 (no `djPlayCount` on the stick), 12 (`create_history` "Invalid parent ID: 0" on the stick) and 13 (`Analysed` as C long, worked around with 105 at `app/analysis_db_writer.py:34-37`) appear in no step, Out line or test; G3 names "play count" but only the `master.db` helper is planned.
2. Settings semantics missing (API surface): `POST /api/settings` replaces the whole file with `model_dump()` + extras (`app/main.py:5295-5302`); the UI round-trips the GET payload (`SettingsView.jsx:134-168`), so a stored value that fails the strict `Literal` (hand-edited typo) would 422 **every** Settings save. Step 9 needs load-time repair of invalid values (pattern `app/services.py:964-967`) and the surface entry must say so.
3. Threat missing: a Rekordbox instance that is online with Cloud Library Sync during sandbox / RB-diff runs can push test-copy changes (deletes, renames) into the cloud library and from there into the real one. No threat, mitigation or test.
4. Test gaps: `POST /api/usb/history` changes internally (Step 16) with no route smoke test; the raw-table snapshot in `scripts/validate_real_world.py` (Step 16) has no test; `rbdb_tool.py restore <stamp>` takes a path-like argument with no validation or test (TM14).
5. Task sizing / order: T9 bundles factory + settings + status fields + release key injection + 6 open sites + handle closing → too big for one review; T17 depends on T11 / T12 although removing rbox needs neither.
6. Risk: during migration an unknown schema leaves `own` read-only with failing writes, while a missing key falls back to rbox → inconsistent; unknown schema should fall back to rbox too until T17.
7. Schicht-A entry incomplete: PyPI metadata of `sqlcipher3` carries no licence (Zlib comes from the GitHub repo), no advisory check recorded, bundled SQLCipher / SQLite versions not recorded.
8. Duplicated past work not addressed: Step 8 adds a third `master.db` backup path next to `_backup_master_db` (`app/library_format_swap.py:644-656`) and the artist-merge `.mergebak` sets (`docs/features/rekordbox.toml:65`) without saying how they relate.
9. Risk: `parity-read` opens the same copy with rbox (read-write pool) and rbdb in one process — safe on Windows only (https://www.sqlite.org/howtocorrupt.html §2.3); the plan says "read-only" without naming the platform limit.

Non-blocking notes for the revision: key prompt via `getpass` (never argv / shell history); `PRAGMA cipher_compatibility` right after `PRAGMA key`, before the first read; backup destination keyed with the same key + compatibility.

### 2026-12-16 — round 2 (plan revision 2) — REWORK
Plan-Reviewer pass by agent res-owndb (no sub-agents). Revision 2 checked against `## Original Idea`, Goals, every plan section **and** today's `main` (`3a3d804`, 127 commits past the plan's code base `2c7bec1`; branch merges into `main` without conflict, `git merge-tree`). Method (scripts in the agent scratchpad, outputs summarised here): rbox census on both trees (handle calls + string-literal method names over `app/` + `scripts/`, `.venv/Lib/site-packages/rbox/_rbox.pyi` method lists); test census (`importorskip("rbox")`, `rbox.OneLibrary(` oracles, fakes, guard patches); drift check of all 91 `file:line` refs in Implementation Plan → Task Queue (cited block re-found in `main`); coverage script (TM → tests, Step / PF / OQ → Test-Plan rows, task → test refs); PyPI JSON + OSV + `gh api` freshness of `sqlcipher3`, `rbox`, `pyrekordbox`; `docs/features/_decisions.toml` + open research PRs on `main`.

- [ ] Plan addresses all goals
- [x] Plan matches `## Original Idea` — no scope-creep
- [ ] Open questions answered or deferred
- [ ] Prior Art referenced — no duplicated past work
- [x] Threat Model present + each threat has a test (or N/A justified) — TM1-TM17 → existing R rows (script)
- [x] Migration Path present + rollback documented (or N/A justified)
- [x] Performance Budget set + worst-case scenario documented (or N/A justified)
- [x] API / UX Surface enumerated for every layer touched — `SetReq` (`extra=allow`, `strict`) + whole-file `POST /api/settings` + `GET /api/library/status` unchanged on `main` (lines moved, reason 2)
- [x] Telemetry defined for shipped behavior (or N/A justified)
- [ ] Test Plan covers every Threat + every Step + every Perf row
- [ ] Task Queue items are small + independently committable + reference Steps + Tests
- [x] Dependencies audited — new libs have Schicht-A entries — re-check 2026-12-16: `sqlcipher3` 0.6.5, `sqlcipher3-wheels` 0.5.7, `rbox` 0.3.2, `pyrekordbox` 0.5.0 still latest (PyPI JSON); OSV 0 for `sqlcipher3` / `sqlcipher3-wheels` / `pysqlcipher3`; rbox `main` no functional commit since 2026-11-28 (`gh api`, only a pre-commit bump 2026-12-14)
- [x] Risk mitigations defined
- [x] Rollback path clear
- [ ] Affected docs identified (`architecture.md`, `FILE_MAP.md`, indexes, `CHANGELOG.md`)

**Rework reasons:**
1. Parity surface incomplete (goals G1, test plan): `_NameLookup` (`app/usb_manager.py:1159-1193`) dispatches by string — `get_artists` + `get_artist_by_id` (`:1422`, `:1991`), `get_albums` + `get_album_by_id` (`:1992`) — present already at `2c7bec1`, missed by the OQ1 handle regex → parity surface 36 MasterDb methods (16 writes + 20 reads), not 32. rbdb without them → USB sync + XML export artist / album names silently `""` (`_NameLookup` swallows the error, `:1178-1180`). `main` adds facade passthrough `get_artist_by_id` (`app/database.py:1593-1599`) for a new facade caller, `app/metadata_fixer/applier.py` (`get_content_by_id`, `update_content`, `get_artist_by_id`; revert rewrites one column from a raw-row snapshot, `:497`, `:560-575`). Step 3, R21, Problem count, census rule.
2. Plan pinned to `2c7bec1`; 21 of 91 plan refs moved (17) or changed (4) on `main`. Load-bearing change: the format-converter rollback no longer copies the snapshot back — per-track `update_content`, snapshot = manual emergency backup (`app/library_format_swap.py:789-813`, `:1802-1825`; registry format-converter notes, PR #127) — and the artist-merge revert replays its journal (`app/artist_store/merge.py:1512-1540`). No in-app file-level restore exists on `main` → Step 9b's `close_all()` "before rollback copies" sites, gap 10's "restore over open handles", the Prior-Art backup paragraph, the Out item "format-swap rollback todo" and two Files-touched rows are stale.
3. Test census stale (task queue T15): `main` has 24 `importorskip("rbox")` files (new: `tests/test_soundcloud_downloader.py`, 2 tests gated "app.main needs rbox"), 8 of them `rbox.OneLibrary(` oracles; 37 more test files mention rbox (fake module 6, rbox-shaped fake handles incl. `tests/test_library_format_swap.py` + `tests/test_metadata_fixer_applier.py`, guard patches, docstrings). Step 15 / T15 / Files touched name rev-2 counts that no longer hold.
4. Open user decision not mapped (open questions, gate decisions, affected docs): `docs/features/_decisions.toml` on `main` holds `eigene-db-schicht-umfang` (open since 2026-12-01): A = only the missing writes (MyTags, track delete, smart-list update), reads stay on rbox · B = full replacement · C = own repo as a library; recorded recommendation "A zuerst". The plan is B (+ C as a later split) without naming the entry, without saying why it departs from "A zuerst", and without an answer path (the file wants the answer in the first implementation commit). Prior Art also misses `live-duplikat-merge` (open; real merge with delete waits for this layer) and the answered `eigener-rbox-ersatz` (the user's own words: "damit wir nicht abhängig sind").
5. Cross-doc contract missing (prior art, Step 12, test plan): `smart-playlists-rekordbox-format` (`approvalgate_`, PR #140) consumes T6 + T12 — its Option C switches to an in-place `update_smart_list` "when T12 lands". Its OQ1 / OQ7 facts: SmartList root `Id` = playlist ID as **signed int32** (38 / 38 real lists, 18 = ID − 2³²); rbox writes the rule XML before the ID exists (`Id` ≠ ID). Step 12 has no `Id` rule, no create-with-rule path (`create_playlist_node`), no in-place guarantee (ID, UUID, parent, seq kept), no test → two docs would define the smart-list write differently.

Non-blocking notes for the revision: R40 / R17 / R67 "Covers" lack their TM3 / TM8 / TM9 back-reference; state which tree each ref section is pinned to (Findings stay historical at `2c7bec1`); the census must be re-run at each task start because `main` keeps adding rbox callers (`metadata_fixer` did since 2026-12-02).

### 2026-12-17 — round 3 (plan revision 3) — PASS
Plan-Reviewer pass by agent res-owndb (no sub-agents; same agent wrote rev 3 → independence = scripted checks + re-derivation from the trees, not from the plan text). Checked against `## Original Idea`, Goals, every plan section, the pin `main` `3a3d804` **and** today's `main` `605c9ac` (25 commits later, all PR #139 quality audit) + open PRs. Method (scripts in the agent scratchpad, outputs summarised):
- Range check: every `file:line` from `## Prior Art` to `## Task Queue` (Findings … Recommendation excluded, historical) at `3a3d804` → 345 refs, 0 missing / out of range; cited text of all 120 unique refs printed + read.
- Drift `3a3d804` → `605c9ac`: 95 plan refs → 80 same, 13 moved (all `app/main.py` ≥ `:474`, +4 lines: quality router include at `:389`), 0 changed; only cited file touched = `app/main.py`.
- rbox census on `605c9ac` (handle calls + string literals vs `_rbox.pyi`): MasterDb / OneLibrary method set unchanged vs pin (36 / 42); `import rbox` 19 lines in 14 `app/` files (+1 vs pin: `app/quality_audit/routes.py:87`).
- Test census on both trees: 24 gated files (13 "pyrekordbox" reason, 1 "app.main needs rbox" with 2 gates, 10 without), 8 oracle files, 37 non-gated files mention rbox → unchanged.
- Coverage script: 96 R rows, no numbering gap; TM1-TM17 each ≥ 1 test that names the TM back; Steps 1-17 (incl. 9a-9c), PF1-PF9, OQ1-OQ12 covered; every task cites existing rows; every row cited by a task.
- External (2026-12-17): PyPI JSON — `sqlcipher3` 0.6.5 still latest, both cp311 wheel sizes + sha256 = Dependencies digests; `rbox` 0.3.2, `pyrekordbox` 0.5.0, `sqlcipher3-wheels` 0.5.7 unchanged; OSV 0 for `sqlcipher3` / `sqlcipher3-wheels` / `pysqlcipher3`; `gh api`: no rbox / pyrekordbox / sqlcipher3 commit after 2026-11-28 / 2026-11-20 / 2026-11-23.
- `docs/features/_decisions.toml` on `605c9ac`; diffs of open PRs #125, #130, #133, #134, #137, #138, #140, #141 grepped for rbox use.

- [x] Plan addresses all goals — G1-G6 → Goal coverage; 36-method parity set verified on pin + `605c9ac`
- [x] Plan matches `## Original Idea` — no scope-creep — D0 B = "gar nicht von Airbox abhängig"; D2 keeps "neues Git … musst du nicht" optional; new writes = the entry's own option-A list
- [x] Open questions answered or deferred — OQ1-OQ12 answered; D0-D5 explicit; `eigene-db-schicht-umfang` text on `605c9ac` = D0 (options A / B / C, "A zuerst", `offen`, 2026-12-01, `rbox-upgrade`); answer path = file rule "im selben Commit wie die Umsetzung" → T1
- [x] Prior Art referenced — no duplicated past work — backup family reused, format-swap snapshot + merge revert facts re-read at pin (`app/library_format_swap.py:789-813`, `:1802-1825`, `app/artist_store/merge.py:1512-1540`); PR #140 still open (`approvalgate_`, updated 2026-12-15), contract carried; PR #141 = consumer, no conflict (N4)
- [x] Threat Model present + each threat has a test (or N/A justified) — script
- [x] Migration Path present + rollback documented (or N/A justified)
- [x] Performance Budget set + worst-case scenario documented (or N/A justified)
- [x] API / UX Surface enumerated for every layer touched — `SetReq`, whole-file `POST /api/settings`, open `GET /api/library/status`, `POST /api/usb/history`, `HealthResponse` read at pin (+4 lines on `605c9ac`)
- [x] Telemetry defined for shipped behavior (or N/A justified)
- [x] Test Plan covers every Threat + every Step + every Perf row — script; R96 value checked (3 000 000 000 − 2³² = −1 294 967 296)
- [x] Task Queue items are small + independently committable + reference Steps + Tests — 20 tasks S / M; one missing dep arrow (N5)
- [x] Dependencies audited — new libs have Schicht-A entries — re-verified 2026-12-17 (above)
- [x] Risk mitigations defined — two notes for T9a / T10 (N6, N7)
- [x] Rollback path clear
- [x] Affected docs identified (`architecture.md`, `FILE_MAP.md`, indexes, `CHANGELOG.md`)

**Round-2 reasons — resolution verified:** (1) `_NameLookup` + facade `get_artist_by_id` + applier refs read at pin (`app/usb_manager.py:1159-1193`, `:1422`, `:1991-1992`, `app/database.py:1593-1599`, `app/metadata_fixer/applier.py:242`, `:279`, `:497`, `:560`); Step 3, R21, R93, R94, T3, T9b carry them. (2) re-pin holds (345 / 345 in range); no in-app file restore on pin or `605c9ac`; one stale ref left (N1). (3) 24 / 8 / 37 on both trees. (4) D0 mapped, text matches. (5) `create_playlist_node` signature = stub `_rbox.pyi:2361-2371`; R95 / R96 encode the signed-int32 rule.

**Non-blocking notes — binding for the named task (no plan change needed for the gate):**
- N1 (T8): Step 8 cites `_backup_master_db` at `app/library_format_swap.py:644-656` = `2c7bec1` lines; at the pin it is `:789-813` (as Prior Art says). Claim "unchanged" holds.
- N2 (T5, T17): two bare refs resolve to the wrong file by the doc's own rule — Step 5 "`playcount_sync` holds it `:327-329`" = `app/playcount_sync.py:327-329`; own finds "(`app/data/genre_atlas.json`, `:158`)" = `backend.spec:158`.
- N3 (T9a, T16): on `605c9ac` the 13 `app/main.py` refs ≥ `:474` sit 4 lines lower (`SetReq` `:478`, `/api/usb/history` `:3892`, `/api/library/status` `:4692`, `POST /api/settings` `:5465`, guard `:6632-6642`); new guard caller `app/quality_audit/routes.py:81-94` (lazy `import rbox`, cached `rekordbox_running` status field; its tests patch `routes._rekordbox_running`) = 5th guard site for Step 16 — census + R70 catch it.
- N4 (T8, T13, T15, T16): open PR #141 (metadata sync modes, mergeable) adds `read_stick_rows` in `app/usb_metadata_sync.py` (`rbox.OneLibrary` → `get_contents`; fields `id`, `path`, `file_name`, `title`, `rating`, `color_id`, `dj_comment`, `analysis_data_file_path`) → reader must serve them; a 6th guard site; a backup family `.mdsyncbak-` via `phrase_db_writer.backup_master_db(marker=…)` / `prune_backup_sets(marker=…)` → T8 wrappers keep `marker=`, and the `restore` family allowlist = every marker on `main` at T8 start; one more gated test file with oracle reads + fake module (PR #137 adds one more gated file). Its registry todos (stick → PC cues, play counts to the stick) are consumers of T12 / T14 — no contract conflict (unlike #140).
- N5 (T8, T10): rbdb refuses writes on an unknown schema (R14). If the owner's `master.db` digest ≠ the seeded 6000 DDL digest, T8's R40 and T10's acceptance need T4's fingerprint PR first → T8 `dep: T4` (T10 inherits). Fail-safe meanwhile.
- N6 (T9a): resolve `rekordbox_db_backend` once per process (first open / library load); a change takes effect after restart, as the rollback line says. A hand-edited settings.json mid-run must never open rbdb on a file rbox handles still hold (one engine per file). Add that case to R44.
- N7 (T10): Hyper-V / WSL `vEthernet` and VPN adapters report "up" while offline → judge adapters that carry a default gateway, or an owner-confirmed ignore list; stays fail-closed (R81).
- N8 (T15): DoD "`census --tests` = 0" collides with R16 + R61, which use rbox as an oracle while it is installed (gone in T17) → exempt them like the boundary asserts.
- N9 (T17): retire the two `SetReq` fields with the keys (`app/main.py` row in Files touched lacks Step 17); R74 stays the test.
- N10 (Dependencies): rejected `apsw-sqlite3mc` now 3.54.1.1 (2026-12-11) — no effect.

### 2026-12-17 — PR #142 review round 1 — 1 blocker + 3 major, all fixed (fixer pass, run explicitly)
Each finding re-checked against code + data before fixing; all four hold.
1. **Blocker — default flips never reach a saved settings.json** (Steps 9a / 10 / 14, Migration): verified on `3a3d804` + `ace4f53` — `SettingsManager.load()` = `{**DEFAULT, **stored}` (`app/services.py:963`), `GET /api/settings` returns it (`app/main.py:5454-5458`), `SettingsView.jsx:136-170` + `WaveformEditor.jsx:178-179` post it back whole, `save_s` persists `model_dump()` (`:5461-5468`) → after T9a the first save writes `rbox` (T14b: `template`), which outranks the T10 / T14b default change; load repair touched only null / invalid. Effect: live app first on rbdb at T17 (rbox + fallback gone the same moment); PR #140's in-place path (keyed on the stored `own`) never on. → tri-state: stored `auto` default, `active_backend()` = env → explicit pin → code constant `AUTO_DB_BACKEND` / `AUTO_ONELIB_WRITER`; flip = one constant; GET returns the stored value; consumers check `active_backend()` (consumer doc Step 3 line updated in the same PR); R97 round trip; R44 / R46 / R74 / R76 reworked; Risks, Migration (incl. T17 revert needs the pins), API, Telemetry, T9a / T10 / T14b / T17.
2. **Major — backup retention shorter than the failure it covers** (Step 8, A3): "newest 5", new set per sidecar start / 30-min pause → ~1-3 days; A3 = damage noticed weeks later; no pre-rbdb baseline. Rekordbox's own `master.backup.<YYYYMMDD>.db` (5 on the owner PC, 2026-11-29 … 2026-12-06) also rolls over within days. → `prune_spread_sets` (5 newest + oldest per ISO week × 8), pinned `.rbdbbase-` baseline from before the first rbdb write (no tool prunes it; deleted by hand ≥ 8 weeks after T17), restore family `rbdbbase`; disk ≈ 14 × (db + wal) = ≈ 0.8 GB on the owner PC (50.4 MB + 4.4 MB), ≈ 4.2 GB at the PF7 ceiling — Step 8, R41, R98, PF7, TM14, Risks, Migration, Summary, mockup.
3. **Major — special-playlist rule wrong for the owner's library** (Step 6, R38): owner `masterPlaylists6.xml` (header 7.2.10; real file + library copy, read-only grep 2026-12-17) holds `<NODE Id="30D40" ParentId="0" Attribute="0" …/>` = 200000, no node for 100000; pyrekordbox #149 = 100000 missing on RB 7.0.9; pyrekordbox's commit skips only the missing-node warning and still updates an existing node, delete removes it (`database.py#L36-L39`, `#L444-L466`, `#L1422-L1425`, master `644f126`). → never create / require their node, `xml_drift()` ignores only absence, an existing node patched / removed like any other; R38 rewritten, fixture seeds both cases, TM2 → R38.
4. **Major — Approval Summary incomplete + over cap** (253 words): no plain risks; new writes read as delivered features; "about 5 test sessions" vs 7 local owner sessions (T4, T8, T10, T11 / R55, T12 / R59, T14b, T17); rollback only until the last task; "you paste it once" hid two keys, the release secrets and the key source. → rewritten (203 words; 213 by `wc -w` with bullet marks + `·`): Risks bullet (late damage + restore cost, Cloud Library Sync spread, post-T17 key / layout change stops live mode or leaves it read-only until patched), backup disk use under "notice", new writes = under the hood with buttons later, ~7 sessions, rollback after T17 = code revert + reinstall rbox, two keys from pyrekordbox's published source + two GitHub secrets; D3 names source + recipe + secrets, D4 lists the 7 sessions (6 if T11 + T12 share one).
- Also fixed (not raised): `_INDEX.md` had lost its `### evaluated` heading (glued onto the previous entry) and two blank lines → restored in the `main` merge; Prior Art PR #140 state (on `main` since `ace4f53`); Findings settings line gains the frozen-default effect; Steps 4 / 9c + T1 name both keys, the README decode recipe and the two secret names.
- Noted, not changed: consumer `smart-playlists-rekordbox-format` keeps its own `.smartbak-` sets at newest 5 (its Step 3 guard (c), `prune_backup_sets(…, keep=5)`) — that plan's call; once its own path runs on rbdb, those writes sit inside rbdb write sessions → covered by `.rbdbbak-` spread + baseline.

## Approval Summary

- **What it does:** Our own code replaces `rbox` for your Rekordbox library and stick database and adds what rbox lacks (track delete, My Tags, cues, smart lists, history, play counts), under the hood only; buttons come later as separate features.
- **What you'll notice:** nothing until it matched rbox on a library copy Rekordbox opened cleanly; then a short pause per session for a checked copy (5 newest, 8 weekly, one from before the first change; about 0.8 GB). Sticks get play counts.
- **Risks:** damage may surface weeks later (restoring an old copy undoes later changes); a bookkeeping error could reach your other devices via Cloud Library Sync; after the last task, a Rekordbox key or layout change stops live mode or makes it read-only until patched.
- **Defaults you accept:** full replacement; dependency `sqlcipher3`; code in this repo; two public keys (library, stick) outside the repo, copied once from the open-source pyrekordbox, plus two GitHub secrets for releases; ~7 test sessions of 30–60 min, Rekordbox ones offline; `rbox-upgrade` dropped.
- **Scope:** ~130 files · 20 tasks · effort XL · risk medium.
- **Rollback:** one setting plus a restart; after the last task, also a code revert and reinstalling rbox. Saved copies restore with one command.
- **Mockup:** `## Mockup`.

## Mockup

### Backend — concrete example
What you see during the switch-over (numbers illustrative except the 4719 tracks and the backup set size = your `master.db` + `-wal` + XML on 2026-12-16; reports never contain titles or paths of your tracks).

```text
# 1) One-time key setup (default D3): two keys, each typed or piped once, never a command-line argument
#    (values = pyrekordbox's published constants, decoded with the recipe in app/rbdb/README.md)
> python scripts/rbdb_tool.py key set master --db "D:\rb-copy\master.db"
Rekordbox master.db key (input hidden):
key ok (opens the copy, 46 tables) -> saved to %APPDATA%\MusicLibraryManager\rbdb-keys.json     exit 0
> python scripts/rbdb_tool.py key set onelib --db "D:\stick-copy\PIONEER\rekordbox\exportLibrary.db"
key ok (opens the stick database, 22 tables) -> saved                                            exit 0
# release builds: the same two values once as GitHub repo secrets REKORDBOX_DB_KEY / REKORDBOX_ONELIB_KEY

# 2) Test session 1 (T4): read parity on two copies of a library copy
> python scripts/rbdb_tool.py parity-read --db "D:\rb-copy\master.db"
real master.db fingerprint unchanged; Rekordbox not running
copies: A (rbox) + B (rbdb) under tmp\rbdb\parity-20261218-101500\
schema: DBVersion 6000, digest 3f1c…a9, known = yes
read                          rows   diffs  rbox ms  rbdb ms
get_contents                  4719       0      910      820
get_cues                     11873       0      240      205
get_playlist_tree              612       0       35       30
get_artists / get_albums  1874/2311      0       60       48
... 36 census reads, then all 46 tables row by row
RESULT  PASS  (0 diffs)   report: tmp\rbdb\parity-read-20261218-101500.json   exit 0

# 3) GET /api/library/status — two new fields, everything else unchanged
before: {"loaded": true, "mode": "live", "path": "C:\\Users\\<you>\\AppData\\Roaming\\Pioneer\\rekordbox\\master.db",
         "tracks": 4719, "playlists": 612, "loading_current_item": "Idle"}
after:  {...same..., "db_backend": "own",  "db_backend_state": "ok"}
no key: {...same..., "db_backend": "rbox", "db_backend_state": "fallback_key_missing"}   # until the last task
GET /api/settings keeps the stored choice: {..., "rekordbox_db_backend": "auto", "usb_onelib_writer": "auto"}
        # "auto" = the code decides (rbox -> own at T10); a Settings save keeps "auto"; "rbox" only if you pin it in settings.json

# 4) One playlist create on the new layer — what lands in master.db
sidecar log
  INFO op=rbdb_backup family=rbdbbak bytes=54874355 kept=7 weekly=2 copy_ms=410 verify_ms=980 ok=True
  INFO op=rbdb_write kind=create_playlist rows=1 usn=48211-48212 elapsed_ms=38
djmdPlaylist      + ID=184486657 UUID=6f1d…  Name="Warm-up"  ParentID="root"  Attribute=0  Seq=14
                    rb_local_usn=48212  created_at = updated_at = "2026-12-18 10:21:07.412 +00:00"
agentRegistry     localUpdateCount int_1  48210 -> 48212
masterPlaylists6.xml
                  + <NODE Id="AFF0B01" ParentId="0" Attribute="0" Timestamp="1797589267412" Lib_Type="0" CheckType="0"/>
beside master.db  + master.db.rbdbbak-20261218-102105-113402 (+ -wal, masterPlaylists6.xml)
                  kept: 5 newest + oldest of each of the last 8 weeks (<= 13 sets)
                  + master.db.rbdbbase-20261204-191503-220817 = before the first rbdb write ever, never pruned
                  disk: about 14 x 55 MB = 0.8 GB at most

# 5) Undo a session (app + Rekordbox closed)
> python scripts/rbdb_tool.py restore rbdbbak 20261218-102105-113402
checks: Rekordbox not running, app not answering on :8000, set complete, quick_check ok
current files saved as master.db.prerestore-20261218-110233-501877
restored 3 files     exit 0
# back to before the first rbdb write: restore rbdbbase 20261204-191503-220817 (undoes every later change)

# 6) USB stick after a sync with the schema writer (T14b)
PIONEER/rekordbox/exportLibrary.db   built fresh from the schema — no 16-slot template, no -wal / -shm left
  content rows 412, djPlayCount = library play count (today: 0), journal_mode DELETE
PIONEER/rekordbox/export.pdb         byte layout unchanged; play_count column now = library play count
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
