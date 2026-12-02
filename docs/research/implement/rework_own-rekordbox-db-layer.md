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
- 2026-12-02 — `research/exploring_` — explore phase 1 done (tiered codebase+web+synthesis × 12 OQs)
- 2026-12-02 — `research/evaluated_` — research verified (adversarial 9 concerns + citation FAIL→re-research→PASS + research-verifier PASS), recommendation = Option A (own in-repo Python layer on `sqlcipher3`)
- 2026-12-02 — `implement/draftplan_` — planning started (Planner → Threat + Migration + Perf → Test-Plan → Task Queue)
- 2026-12-02 — `implement/review_` — Phase 1-4 applied (P + T + M + B + X + Q: 17 steps, TM1-TM15, R1-R75, 18 tasks); Plan-Reviewer round 1
- 2026-12-02 — `implement/rework_` — Plan-Reviewer round 1 REWORK (9 reasons): goals + open questions (gaps 11-13), prior art (backup relation), threat model (cloud sync, restore input), API surface (settings replace + load repair), test plan (usb/history, validate_real_world, restore), task queue (T9 split, T17 deps), dependencies (Schicht-A entry), risks (unknown-schema fallback, POSIX parity-read)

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

**Revision 1 (2026-12-02)** — first plan from `## Recommendation` (Option A). Agent res-owndb ran the research-plan roles in sequence (no sub-agents): Planner pass 1 (P) → Threat-Modeller (T) + Migration (M) + Perf-Budget (B) → Test-Plan (X) → Planner pass 2 (Task Queue). Codebase line refs re-checked on `2c7bec1`.

**Own finds during planning (FIND pass — not in `## Findings`, each verified on `2c7bec1`):**
- 23 test files gate on `pytest.importorskip("rbox")` (13 of them with the reason "pyrekordbox not installed"); 8 of them read the stick through `rbox.OneLibrary(...)` as test oracle (e.g. `tests/test_onelibrary_track_limit.py:19`, `:94`, `tests/test_usb_export_fields.py:22`, `:86`). 12 more inject or patch a fake `rbox` module (62 hits, e.g. `tests/test_usb_lookup_batching.py`, `tests/test_live_playlist_b11.py`, `tests/test_rekordbox_running_guard.py`). Removing rbox without touching them → the first group skips silently (CI stays green), the second patches a module nobody imports → Step 15 runs **before** removal.
- `backend.spec` bundles one data file only (`app/data/genre_atlas.json`, `:158`); no `app/templates/` entry, Tauri has no `resources` → the packaged sidecar most likely ships **without** `exportLibrary_template.db` (`app/usb_one_library.py:794`) — unverified, no frozen build run. Own stick schema lives in `.py` modules → bundled by `collect_submodules('app')` (`backend.spec:155`).
- psutil twin `SystemGuard.is_rekordbox_running` matches any name containing "rekordbox" (`app/services.py:152-163`) and its test asserts `RekordboxAgent.exe` counts as running (`tests/test_services.py:310-319`); rbox (live guard today, `app/main.py:6424-6434`) and pyrekordbox match the main process only — https://github.com/dylanljones/rbox/blob/main/crates/rbox-core/src/process.rs (GPL → fact only), https://github.com/dylanljones/pyrekordbox/blob/master/pyrekordbox/utils.py#L50-L114. Own guard copies the rbox rule, not the twin.
- `app/config.py:12` `DB_KEY = os.getenv("REKORDBOX_DB_KEY", "")` has no reader (dead) → env name reused for the key override.
- pyrekordbox `datetime_to_str` drops the seconds when microsecond = 0: `2025-04-12 19:11 +00:00` (re-run locally 2026-12-02; source https://github.com/dylanljones/pyrekordbox/blob/master/pyrekordbox/masterdb/models.py#L120-L126). RB format = `YYYY-MM-DD HH:MM:SS.SSS +00:00` (`models.py#L152-L168`) → own formatter writes ms explicitly (R8).
- pyrekordbox ID rules (MIT, facts): `djmdSongPlaylist.ID` = `uuid4` string, content / playlist / artist / album / genre / label = random 28-bit ≥ 100, unused; content insert takes `ContentLink` from `djmdMenuItems(Name='TRACK').rb_local_usn` — https://github.com/dylanljones/pyrekordbox/blob/master/pyrekordbox/masterdb/database.py#L783-L803, `#L855-L868`, `#L1954-L1990`.
- go-rekordbox `db/schema.sql` (MIT, schema 6000, RB 7.2.4 / 7.2.13) has the same 46 tables + 282 indexes as rbox `schema.sql` (counted 2026-12-02) → MIT source for CI fixture DDL — https://github.com/dvcrn/go-rekordbox/blob/main/db/schema.sql.
- Two SQLite copies (rbox's + `sqlcipher3`'s) in one process must never open the **same** file read-write: on POSIX one copy's `close()` drops the other's locks — https://www.sqlite.org/howtocorrupt.html §2.3. Windows uses per-handle locks; CI is Linux → factory opens a file with exactly one engine (Step 9).
- Registry: "no general master.db backup — each feature backs up for itself" (`docs/features/rekordbox.toml:65`); format-converter rollback copied a snapshot over open connections and failed on `-shm` (`docs/features/library.toml:329`) → Step 8 backup via SQLCipher backup API, restore only with app + RB closed.

### Scope
- **In:** package `app/rbdb/` (connection, key chain, schema + fingerprint, rows, reads, bookkeeping, writes at parity with the 16 census writes, new writes G3, `masterPlaylists6.xml`, per-session backup, guard, OneLibrary reader + builder from schema); app-side backend switch; call-site migration (18 `import rbox` sites in `app/`, 5 in `scripts/`); test-gate migration; owner CLI `scripts/rbdb_tool.py` (key, schema capture, census, read / write parity, RB sandbox, RB-diff, restore, OneLibrary extraction); rbox removal + packaging + docs.
- **Out (follow-ups the layer enables — registry `idea` / `todo` in T17, not built here):** live track delete + duplicate merge routes (409 today, `app/main.py:3524-3548`); MyTag editor; cue write-back from the editor; smart-list editor; `phrase-db-writer` on rbdb; stick history carry-over (lost on every sync, `docs/features/usb.toml:198`); stick rating 0..5 + `myTagMasterDBID` (`docs/reference/rbxport/export.md:458`, `:474`); standalone `master.db` from nothing; pyrekordbox removal (ANLZ / MySetting); own git repo / PyPI package (D2).
- **Deliberate deviations from rbox** (allowlisted in parity, Step 8): `update_content_{album,artist,genre,key}` bump `rb_local_usn` (rbox leaves it stale, gap 9); `update_content` writes dirty columns only (rbox writes the whole row, `app/database.py:1572-1577`); `delete_artist` refuses while any content row references it (rbox NULLs 5 FK columns without USN, `app/database.py:1601-1608`).

#### Goal coverage
| Goal | Delivered by | Not delivered here |
|---|---|---|
| G1 own master.db read + write, RB 6.x / 7.x | Steps 1-10 | schemas not in the fingerprint allowlist open read-only until added (one-line PR) |
| G2 stick writer from schema | Steps 13-14 | value fixes (rating ×51, `myTagMasterDBID`), history carry-over |
| G3 writes rbox lacks | Steps 11-12 — layer API + tests + RB-diff | route / UI wiring (follow-ups) |
| G4 RB bookkeeping | Steps 5-6 (USN, timestamps, IDs, UUIDs, XML) | Cloud Library Sync |
| G5 proof harness | Steps 4, 8, 10, 14, 17 (L1 CI, L2 read parity, L3 write parity, L4 RB-diff + "opens without repair", stick + frozen smoke) | CDJ hardware (deferred, `project_hardware_tests_deferred`) |
| G6 rbox out, layer ours | Steps 15-17; in-repo package with hard boundary (D2) | own repo (D2 alternative) |

### Gate decisions (user)
- **D1 — new dependency** `sqlcipher3==0.6.5` (Zlib; official; cp311 `win_amd64` + `manylinux_2_28_x86_64`, PyPI JSON 2026-12-02). Default: yes. Rejected: `sqlcipher3-wheels` (fork, same import dir), `apsw-sqlite3mc` (no DB-API), own AES pager.
- **D2 — where the code lives:** in-repo `app/rbdb/` with hard boundary (default) vs own git repo now. Later split = `git subtree split --prefix app/rbdb`.
- **D3 — key policy:** (a) default — no key in the repo: env `REKORDBOX_DB_KEY` / `REKORDBOX_ONELIB_KEY`, else a per-user key file you fill once (`rbdb_tool.py key set`, you paste the key), else a git-ignored module the release workflow writes from repo secrets; (b) obfuscated constant in code (pyrekordbox style, simplest; legal record A9).
- **D4 — owner time + sandbox:** ~5 sessions of 30-60 min (read parity, write parity, RB-diff + acceptance, stick check in Rekordbox, frozen build smoke). Sandbox: env-override probe, else scripted swap with verified backup (default) vs a second Windows account.
- **D5 — registry:** `rbox-upgrade` → `dropped` (reason: superseded) when T17 merges. Default: yes.

### Step-by-step
1. **Binding, key, connection (read-only).** `requirements.txt` + `sqlcipher3==0.6.5` (D1); `pyproject.toml` mypy override `sqlcipher3.*`; `backend.spec` presence check like `REQUIRED_PKGS` (`:55-87`). Package boundary: stdlib + `sqlcipher3` + `psutil` only, no `app.*` import. `app/rbdb/keys.py`: `resolve_key("master" | "onelib")` chain env → key file `%APPDATA%/MusicLibraryManager/rbdb-keys.json` → `app/rbdb/_injected_keys.py` (git-ignored) [→ D3 (b) constant]; missing → `KeyMissingError` naming the chain, never a value; `Secret` wrapper, `repr` = `<secret>`; format allowlist `^[0-9A-Za-z]{16,128}$` before the key enters the `PRAGMA` literal. `app/rbdb/connection.py`: `open_db(path, key, mode="ro" | "rw")` = `sqlcipher3.dbapi2.connect(<file URI, percent-encoded, mode=ro/rw>, uri=True, timeout=5.0, isolation_level=None, check_same_thread=True)`; `PRAGMA key` first, then `PRAGMA cipher_compatibility = 4`, validation `SELECT count(*) FROM sqlite_master` (wrong key = "file is not a database" → `WrongKeyError` raised `from None`, no SQL text), `busy_timeout = 5000`, journal mode read + logged, never changed on `master.db`; explicit `close()` + context manager. `app/rbdb/timefmt.py`: `format_rb(dt)` → UTC `YYYY-MM-DD HH:MM:SS.mmm +00:00` via `strftime` + explicit ms; `parse_rb` accepts `+HH:MM`, `Z`, trailing `(… Time)` (pyrekordbox `models.py#L129-L149` shapes), unknown → raw string. `app/rbdb/guard.py`: `rekordbox_running()` = psutil, name stem == `rekordbox` case-insensitive (rbox rule); `rekordbox_agent_running()` for telemetry only. `app/rbdb/errors.py`: `RbdbError` → `KeyMissingError`, `WrongKeyError`, `SchemaUnknownError`, `RekordboxRunningError`, `WriteRefusedError`, `ReferencedRowError`. Dead `app/config.py:12` removed.
2. **Master schema + CI fixture + codegen.** `app/rbdb/schema/master_ddl.py` = DDL of schema 6000 as string constants from go-rekordbox `db/schema.sql` (MIT header with attribution). `scripts/rbdb_tool.py codegen` generates `app/rbdb/schema/tables.py` — one static class per table (mypy-visible typed attributes; `scripts/check_attr_defined.py` then flags any caller using a field that does not exist) with SQL column ↔ attr map (attr names = rbox public field names, camel → snake + override map, checked against the installed `_rbox.pyi` while rbox exists), PK, ID scheme (`rand28` / `uuid4`), bookkeeping columns. `tables.py` = the only identifier allowlist. `app/rbdb/schema/fingerprints.py`: `fingerprint(conn)` = `djmdProperty.DBVersion` + sha256 over sorted `(table, column, type)`; `KNOWN_MASTER_SCHEMAS` seeded with the 6000 DDL digest; unknown → open read-only, writes raise `SchemaUnknownError`. `tests/rbdb_fixture.py`: `make_master_db(tmp_path)` builds an encrypted DB from the DDL with a **random test key** (CI never sees the real key) + seed rows (`agentRegistry` `localUpdateCount`, `djmdProperty` 6000, `djmdDevice`, `djmdMenuItems` TRACK, 5 contents, 2 artists, playlist tree + songs, 3 cues incl. NULL columns, 2 MyTags, 1 tombstone row) + matching `masterPlaylists6.xml` + `share/`.
3. **Rows + read API (parity reads).** `app/rbdb/rows.py` `Row` base = rbox `_RustMutableMapping` protocol (`__getitem__`, `__setitem__`, `__contains__`, `__iter__`, `__len__`, `keys`, `values`, `items`, `get`, `update`, `to_dict` — `.venv/Lib/site-packages/rbox/_rbox.pyi:57-103`) + attribute access + dirty-set. Decode per column type; RB timestamp → `datetime` as rbox does; a row that fails decode is logged (`op=rbdb_row_skip`) and skipped — never the whole call (gap 7). `app/rbdb/masterdb.py` `MasterDb(path, key=None, mode="ro")`: the 16 census reads with rbox names + shapes, `get_<table>()` for every table, `get_local_usn()`; `share_directory()` / `playlist_xml_path()` = `<db dir>/share` / `<db dir>/masterPlaylists6.xml` when present (rbox rule `database.rs#L103-L131`); `get_contents` returns tombstoned rows too (rbox `DjmdContent::all`); `get_playlist_tree` same node shape as `PyDjmdPlaylistTreeNode` (`.venv/Lib/site-packages/rbox/_rbox.pyi:1905`); ANLZ path helpers return None on empty paths (gap 8). Census test pins the 32 MasterDb method names of OQ1.
4. **Owner CLI + read parity (L2).** `scripts/rbdb_tool.py` (argparse; stdlib + `app.rbdb`, rbox only while installed): `key set|check` (key via prompt / stdin, validated against a given copy, written to the key file, never echoed), `schema` (DDL + DBVersion + digest of a copy → `tmp/rbdb/schema_<DBVersion>.json`, no rows), `census` (counts `import rbox` sites; 0 at Step 17), `parity-read --db <copy>` (opens the copy **read-only** with rbox and rbdb, compares every census read + every table row by row via `to_dict()`, datetimes normalised to UTC ms; times both). Copy handling reuses `scripts/validate_real_world.py` patterns (`copy_library` `:553`, `file_fingerprint` `:542`, `is_within` `:242`, `APPDATA` sandbox `:635-639`): real `master.db` fingerprinted before / after, refuses while Rekordbox runs. Reports → `tmp/rbdb/*.json` (git-ignored), only table names, row ids, column names, counts, timings. Exit 0 PASS / 1 diff / 2 refused.
5. **Bookkeeping core + content / artist writes.** `app/rbdb/bookkeeping.py` `WriteSession(conn)`: refuses on `rekordbox_running()` at enter **and** right before commit (pyrekordbox pattern `database.py#L432-L437`), on unknown schema, on read-only handle, without a session backup (Step 8); `BEGIN IMMEDIATE`; USN from `agentRegistry` `registry_id='localUpdateCount'` `int_1`, +1 per tracked change (counts copied from rbox: wave-5 table, playlist create +2), each touched row gets `rb_local_usn` + `updated_at`, inserts also `created_at`, `UUID` v4, ID per scheme; counter + its `updated_at` written once at commit; rollback on any exception; one transaction per public op. `app/rbdb/ids.py`: `rand28` = `secrets` 28-bit ≥ 100, unused, ≤ 1000 tries; `uuid4` for `djmdSongPlaylist`; `rb_file_id` same as `rand28`. `app/rbdb/write_content.py` (rbox names): `update_content(row)` dirty columns + bookkeeping; `update_content_{album,artist,genre,key}(id, name)` get-or-create by exact name + FK + USN bump; `create_artist(name)`; `delete_artist(id)` → `ReferencedRowError` while referenced. App side keeps `db_lock` for every write (facade `_serialised` `app/database.py:1719-1747`; `playcount_sync` holds it `:327-329`).
6. **Playlist writes + `masterPlaylists6.xml`.** `app/rbdb/write_playlists.py` (rbox names): `create_playlist`, `create_playlist_folder`, `create_playlist_song`, `delete_playlist` (children + songs), `delete_playlist_song`, `move_playlist`, `move_playlist_song`, `rename_playlist`; `seq` semantics as the live backend relies on them (`app/live_database.py:1666` `_seq_value_for`, `:1793-1797` song-row-id delete). `app/rbdb/playlist_xml.py`: parse, patch one NODE per mutation (`Id` hex, `ParentId` hex / `0`, `Attribute` 0 / 1 / 4, `Timestamp` ms, `Lib_Type` 0, `CheckType` 0 — pyrekordbox `aux_files.py#L29-L37`), keep unknown attributes + order, write `masterPlaylists6.xml.rbdb-tmp` → DB commit → `os.replace`; commit fails → tmp deleted, XML untouched; replace fails after commit → `op=rbdb_xml_drift` + drift flag; `xml_drift()` (DB playlists vs XML nodes) at open logs counts only, no auto-repair; special playlists 100000 / 200000 never in XML (pyrekordbox #149); XML missing → playlist writes refused (today's guards `app/main.py:1820-1826`, `app/artist_store/projection.py:117-140`).
7. **`create_content` (track import).** Insert with the pyrekordbox field set (`database.py#L1954-L1990`): `ID` `rand28`, `UUID`, `rb_file_id`, `MasterSongID = ID`, `MasterDBID` + `DeviceID` from `djmdDevice`, `ContentLink` from `djmdMenuItems` TRACK, `FileNameL`, `FileSize`, `FileType` (enum `models.py#L177-L192`), POSIX `FolderPath`, `DateCreated` + `StockDate` today, `HotCueAutoLoad = 'on'`; duplicate path → `WriteRefusedError`. Caller `app/live_database.py:1065` unchanged. RB-diff "import" row gates the default flip (Step 10).
8. **Write parity (L3) + per-session backup.** `rbdb_tool.py parity-write --db <copy> --ops <ops.json>`: copies A / B, same op list via rbox on A and rbdb on B (every census write with the live backend's argument shapes + `create_content` of 2 fixture files); diff of all 46 tables through raw SQL (also `djmdCue`, which rbox cannot list — `scripts/validate_real_world.py:568-575`) + XML; IDs / UUIDs mapped by natural key (name, path, (playlist, content)), USN + timestamps compared as order, not value; the 3 deliberate deviations allowlisted; anything else → exit 1. `app/rbdb/backup.py`: before the first write of a session (sidecar start, or > 30 min since the last write) → SQLCipher backup API (`Connection.backup`) to `%LOCALAPPDATA%/MusicLibraryManager/rbdb-backups/<UTC stamp>/master.db` + copy of `masterPlaylists6.xml` + `manifest.json` (sha256, size, source mtime, DBVersion); `PRAGMA quick_check` on the copy; newest 5 kept, new never pruned (pattern `app/tag_backups.py`); no backup → no write. `restore(stamp)` only via `rbdb_tool.py restore`: refuses while Rekordbox runs or `GET /api/system/health` answers on :8000; verifies sha256; moves current `master.db` / `-wal` / `-shm` + XML to `…/pre-restore-<stamp>/`; copies the backup in.
9. **Backend switch + `app/` open sites.** `app/rekordbox_backend.py` (app side, may import `app.services`): `open_master_db(path)` → rbox `MasterDb` or `rbdb.MasterDb` by setting `rekordbox_db_backend` (`"rbox"` default here) in `SettingsManager.DEFAULT` (`app/services.py:860-883`) + strict `Literal` in `SetReq` (`app/main.py:473`), env override `LMS_RB_BACKEND`; until Step 17 `own` + `KeyMissingError` / `WrongKeyError` → falls back to rbox with a WARNING; one engine per file per process. Sites: `LiveRekordboxDB.db` (`app/live_database.py:51-57`), `resolve_anlz_paths` (`app/anlz_safe.py:160-162`), `app/playcount_sync.py:321-329`, `_open_master_db` (`app/phrase_generator.py:318-330`), `_open_local_db` (`app/usb_manager.py:1401-1407`) + legacy XML export (`app/usb_manager.py:1936-1938`). Library unload / mode switch closes thread-local handles (`close()`). `GET /api/library/status` (`app/main.py:4522-4533`) gains `db_backend` + `db_backend_state`. `.github/workflows/release.yml` writes `app/rbdb/_injected_keys.py` from secrets before the sidecar build (D3 a).
10. **RB sandbox + acceptance (L4) + default flip.** `rbdb_tool.py sandbox probe`: starts `rekordbox.exe` with `APPDATA` / `LOCALAPPDATA` pointed at a sandbox holding the copy; PASS when the sandbox `master.db` changes and the real one stays byte-equal → no swap needed. Else `sandbox swap|restore`: refuse while Rekordbox runs; full copy of `%APPDATA%\Pioneer\rekordbox` to `…\rbdb-sandbox\real-<stamp>\` + sha256 manifest, verified before the test copy goes in; restore verifies again; the real-folder backup is never deleted by the tool (A8). `rbdb_tool.py rb-diff A B`: you do op X in Rekordbox on copy A, the app does op X on copy B → tables / columns Rekordbox touched that we did not, and the reverse (normalised as Step 8). Acceptance per write family (playlists, content edits, import, artists): rb-diff clean or explained; B opens in Rekordbox without repair prompt; track count, edited fields, playlists still there after 2 Rekordbox restarts; app reloads B. All PASS → default `rekordbox_db_backend` = `own` (one-line PR). Observe once: does `rekordboxAgent` alone change `master.db` while Rekordbox is closed (10 min, fingerprint)? Yes → guard also refuses on the agent (plan revision).
11. **New writes I — content delete + MyTag (G3).** `app/rbdb/write_extras.py`: `delete_content(ids)` hard-deletes `djmdContent` + rows of the 13 `ContentID` tables (rekordbox-library-fixer `rekordboxDbWriter.ts#L69-L129`), one USN per content; RB-diff vs Rekordbox's own delete (A5) — copy whatever else Rekordbox touches. MyTag: `create_my_tag(name, parent_id)`, `add_my_tag_to_content`, `remove_my_tag_from_content`, `delete_my_tag` (`djmdMyTag`, `djmdSongMyTag`). Layer only; routes unchanged.
12. **New writes II — cues, smart list, history, play count.** `create_cue` / `update_cue` / `delete_cue` (`djmdCue`; `contentCue` mirror only if RB-diff shows Rekordbox writes it, A2); `update_smart_list(playlist_id, smart_list_xml)` (`djmdPlaylist.SmartList`, `Attribute` 4, XML Timestamp); `create_history`, `add_history_song` (`djmdHistory`, `djmdSongHistory`); `set_play_count(content_id, n)` replaces the get + `dj_play_count` + `update_content` sequence (`app/playcount_sync.py:332-337`). Each family: tests + RB-diff before any route uses it.
13. **OneLibrary schema extraction + reader.** `rbdb_tool.py onelib-extract` (local, needs the onelib key): opens `app/templates/exportLibrary_template.db` read-only, generates `app/rbdb/onelib/ddl.py` = DDL of every table + seed rows of the non-user tables (`menuItem`, `category`, `sort`, `property`, … as found) as Python constants — no data file. `app/rbdb/onelib/reader.py` `OneLibraryReader(path)`: the reads of `app/usb_manager.py:597`, `:913`, `:1359`, `app/main.py:3740` and the test oracles, rbox row names.
14. **OneLibrary builder + USB integration (G2).** `app/rbdb/onelib/writer.py` `OneLibraryBuilder(target_dir, key)`: build in a local temp dir (`PRAGMA key`, `cipher_compatibility = 4`, `journal_mode = DELETE`, `synchronous = EXTRA` — `docs/reference/rbxport/export.md:205-208`), DDL + seed, append-only `add_artist` / `add_album` / `add_genre` / `add_key` / `add_label` / `add_image` / `add_content` / `add_playlist` / `add_folder` / `add_playlist_content` / `add_my_tag` / `set_property`, IDs from 1, one transaction, close → sequential copy to `PIONEER/rekordbox/exportLibrary.db.rbdb-tmp` on the stick → fsync → `os.replace` → reopen check (`PRAGMA integrity_check`, row counts) → no `-wal` / `-shm` / `-journal` left. `app/usb_one_library.py`: setting `usb_onelib_writer` (`"template"` default until the stick check passes) — schema path feeds the builder the row dicts the template path computes today (values unchanged; rating ×51 stays), sets every content column explicitly (template placeholder leftovers gone, gap table #7), no slot cap, no `_grow_slots` / `_new_slot`, no WAL hack (`:1224-1246`). Owner stick check (PC only): 40 tracks + 3 playlists → Rekordbox device view shows tracks, playlists, artwork, cues; then default `schema`.
15. **Test-gate migration.** The 23 `importorskip("rbox")` files gate on what they need (nothing / `pyrekordbox` / `sqlcipher3`); the 8 stick tests read via `OneLibraryReader`; `tests/test_live_cue_loading.py:160` uses the rbdb fixture; the 12 fake-`rbox` files patch the seams that exist after Step 9 (`app.rekordbox_backend.open_master_db`, `app.rbdb.guard.rekordbox_running`, `OneLibraryReader`). PR body lists `pytest -rs` skip reasons before / after (no new skip).
16. **Remaining call sites.** Guard: `app/main.py:6424-6434`, `app/artist_store/merge.py:249-253`, `app/artist_store/projection.py:87-91`, `app/phrase_db_writer.py:95-99` → `app.rbdb.guard`. OneLibrary reads: `app/usb_manager.py:595-597`, `:911-913`, `:1357-1359`, `app/main.py:3732-3740` → reader. Scripts: `scripts/validate_real_world.py:368`, `:626` (snapshot via rbdb raw tables), `scripts/compare_rekordbox.py:385`, `scripts/dev/safe_format_swap.py:45`; delete `scripts/dev/rbox_artist_merge_probe.py` (rbox-only; results kept in `inprogress_library-artist-hub.md`). `ensure_standalone_master_db` (`app/database.py:999-1016`, builds the wrong format today) → returns False + `op=rbdb_standalone_unsupported`.
17. **Remove rbox + packaging + docs.** `requirements.txt` drops `rbox==0.1.7` + its comment block (`:26-33`); delete `app/templates/exportLibrary_template.db`, `app/templates/build_template.py`, template / half-row / WAL code in `app/usb_one_library.py`, the fallback in `app/rekordbox_backend.py`, settings `rekordbox_db_backend` + `usb_onelib_writer` (→ `_LEGACY_KEYS` `app/services.py:894`); `app/analysis_inspector.py` (excluded dev file, `import rbox` `:2`) → `scripts/dev/`; `pyproject.toml` drops `rbox.*`; `.gitignore` keeps `app/rbdb/_injected_keys.py`. Owner frozen smoke: `npm run tauri build` → live library opens on rbdb, stick export works. Docs (Affected docs below). Registry: `own-rekordbox-db-layer` → `shipped`; `rbox-upgrade` → `dropped` (D5); follow-up `idea` entries from Scope → Out. `rbdb_tool.py census` = 0.

### Files touched
| Path | Role | Why |
|---|---|---|
| `app/rbdb/__init__.py` | new | public API: `MasterDb`, `open_db`, `OneLibraryReader`, `OneLibraryBuilder`, errors, `rekordbox_running` |
| `app/rbdb/README.md` | new | boundary rules, extraction recipe (D2), owner runbook (L2-L4) |
| `app/rbdb/errors.py`, `keys.py`, `connection.py`, `timefmt.py`, `guard.py` | new | Step 1 |
| `app/rbdb/schema/__init__.py`, `master_ddl.py`, `tables.py` (generated), `fingerprints.py` | new | Step 2 |
| `app/rbdb/rows.py`, `app/rbdb/masterdb.py` | new | Step 3 |
| `app/rbdb/bookkeeping.py`, `ids.py`, `write_content.py` | new | Step 5 (+ Step 7 in `write_content.py`) |
| `app/rbdb/write_playlists.py`, `playlist_xml.py` | new | Step 6 |
| `app/rbdb/backup.py` | new | Step 8 |
| `app/rbdb/write_extras.py` | new | Steps 11-12 |
| `app/rbdb/onelib/__init__.py`, `ddl.py` (generated), `reader.py`, `writer.py` | new | Steps 13-14 |
| `app/rekordbox_backend.py` | new | Step 9 switch (app side) |
| `scripts/rbdb_tool.py` | new | owner CLI, Steps 2, 4, 8, 10, 13 |
| `tests/rbdb_fixture.py` + 17 `tests/test_rbdb_*.py` + `tests/test_rekordbox_backend.py` | new | Test Plan |
| `requirements.txt`, `pyproject.toml`, `backend.spec`, `.gitignore` | edit | Steps 1, 17 |
| `.github/workflows/release.yml` | edit | Step 9 key injection (D3 a) |
| `app/config.py` | edit | Step 1 dead `DB_KEY` |
| `app/live_database.py`, `app/anlz_safe.py`, `app/phrase_generator.py` | edit | Step 9 open sites |
| `app/playcount_sync.py` | edit | Steps 9, 12 |
| `app/usb_manager.py` | edit | Steps 9, 16 |
| `app/database.py` | edit | Steps 9 (close on unload), 16 (standalone) |
| `app/main.py` | edit | Steps 9 (status field, `SetReq`), 16 (guard, `/api/usb/history`) |
| `app/services.py` | edit | Steps 9 (defaults), 17 (retired keys) |
| `app/artist_store/merge.py`, `app/artist_store/projection.py`, `app/phrase_db_writer.py` | edit | Step 16 guard |
| `app/usb_one_library.py` | edit | Steps 14, 17 |
| `app/analysis_inspector.py` | move | Step 17 → `scripts/dev/` |
| `scripts/validate_real_world.py`, `scripts/compare_rekordbox.py`, `scripts/dev/safe_format_swap.py` | edit | Step 16 |
| 23 test files with `importorskip("rbox")` (8 also rbox oracle reads) + 12 fake-`rbox` test files (incl. `tests/test_rekordbox_running_guard.py`, `tests/test_playcount_sync.py`) | edit | Steps 15, 16 |
| `tests/test_onelibrary_wal_flush.py`, `tests/test_onelibrary_template_refs.py` | delete → replaced by R62-R65 | Step 17 (template + WAL hack gone) |
| `app/templates/exportLibrary_template.db`, `app/templates/build_template.py`, `scripts/dev/rbox_artist_merge_probe.py` | delete | Steps 16-17 |
| docs (see Affected docs) | edit | Step 17 + per-task map / index rows |

### Testing
High-level (concrete rows in `## Test Plan`):
- **L1 CI** — synthetic encrypted fixtures with a random key: every module, bookkeeping per write, XML, backup, builder, boundary + census, codegen up to date; `scripts/check_attr_defined.py` = 0 after the switch.
- **L2 owner** — `parity-read` on a library copy (Step 4).
- **L3 owner** — `parity-write` on two copies (Step 8).
- **L4 owner** — RB-diff + "opens without repair" per write family (Steps 10-12), stick in Rekordbox device view (Step 14), frozen build smoke (Step 17).
- **Perf** — `tests/test_rbdb_perf.py` on 5000 synthetic rows, timing asserts only with `LMS_PERF=1`; owner timings in parity reports.

### Risks & rollback
- Silent damage (A2, A3) → backup before the first write of each session, parity + RB-diff gates, default flips only after acceptance. Rollback: `rekordbox_db_backend = rbox` (settings.json or `LMS_RB_BACKEND`) until T17; library: `rbdb_tool.py restore <stamp>`.
- Key rotation (A1) → env / key file update without a release; until T17 falls back to rbox; after T17 live mode refuses with a clear message, XML mode keeps working.
- New Rekordbox schema (DBVersion change) → read-only until its fingerprint is added (one-line PR + parity-read).
- `rekordboxAgent` writes while Rekordbox is closed (unknown) → Step 10 observation.
- Two SQLite engines on one file (POSIX) → factory opens a file with one engine; parity-read opens read-only.
- Silent test skips → Step 15 before Step 17, skip list in the PR body, R68.
- Template not bundled today (pre-existing, unverified) → builder needs no data file.
- Effort (A7) → 18 PRs, each revertible; after T10 existing features run on rbdb even if T11-T14 lag.
- Binding coupling (A6) → R12 fails if `sqlcipher3-wheels` is installed; registry note on `pyrekordbox-upgrade`.

### Affected docs
- Per task: `python scripts/regen_maps.py` (MAP / MAP_L2), `docs/FILE_MAP.md` rows for new files, registry paths.
- T9: `docs/backend-index.md` (`/api/library/status` fields), `docs/architecture.md` (DB access flow).
- T17: `.claude/rules/coding-rules.md` ("rbox version quirks" → "Rekordbox DB layer invariants"; rbox line under "Backend concurrency"), `docs/architecture.md`, `docs/FILE_MAP.md` (15 rbox mentions), `docs/backend-index.md` (20), `docs/SECURITY.md` (new dep, key handling, backups), `.claude/agents/{audio-stack-reviewer,route-architect,test-runner}.md`, `.claude/commands/{route-add,test-py}.md`, `requirements.txt` comments, `CHANGELOG.md`, registry (`rekordbox.toml`, `usb.toml`, `library.toml` todos that name rbox).

## Threat Model

Threat-Modeller pass 2026-12-02. Applicable: `master.db` writes, secrets (DB keys), filesystem (backups, restore, Rekordbox folder swap, stick writes), new native dependency, settings shape. No new route; one open GET gains two fields.

### Assets
- `master.db` + `masterPlaylists6.xml` = the whole Rekordbox library (cues, playlists, history, play counts); Rekordbox damage is silent (OQ5).
- Master + OneLibrary keys — public constants, but repo / log exposure = legal record (A9) + D3.
- The real `%APPDATA%\Pioneer\rekordbox` folder (sandbox swap tool).
- Stick `exportLibrary.db` — what players read.
- Backups under `rbdb-backups/` = full library copies.
- Attacker / failure goals: corrupt the library unnoticed; leak key, titles, paths; abort or lock the sidecar; SQL via identifiers; swapped native wheel.

### Trust boundaries
- Sidecar ↔ `master.db`: semi-trusted file (Rekordbox-written; foreign schema, corrupt or same-user-tampered possible).
- Sidecar ↔ Rekordbox process: concurrent writer, no lock protocol — process check only.
- Facade callers ↔ rbdb: trusted code, untrusted values (names, paths from UI / tags) → parameters only.
- Owner CLI ↔ real Rekordbox folder: high-impact file operations.
- PyPI ↔ build: native wheel.
- `tmp/rbdb/` reports ↔ git: git-ignored, never committed.

### Threats (STRIDE-light)
| ID | Threat | Mitigation in plan | Test covers |
|---|---|---|---|
| TM1 | T: write while Rekordbox runs → Rekordbox overwrites / corrupts rows | Step 5 guard at session enter + before commit; Step 1 main-process rule; Step 10 agent observation | R10, R27, R52, R71 |
| TM2 | T: torn op — DB committed, XML not (or reverse) → playlist gone after Rekordbox restart | Step 6 tmp → commit → replace, drift check, XML missing → refuse | R36, R37 |
| TM3 | T: wrong bookkeeping (USN, `updated_at`, IDs, UUIDs) → Rekordbox ignores or conflicts silently | Step 5 `WriteSession` is the only write path; Steps 8 + 10 parity and RB-diff before the default flip | R25, R26, R40, R51 |
| TM4 | I: key leak via logs, exception text, `repr`, git | Step 1 `Secret`, `from None`, no logging; key file outside the repo; `_injected_keys.py` git-ignored | R2, R6 |
| TM5 | T/E: SQL injection via identifier interpolation or the `PRAGMA key` literal | Step 2 `tables.py` allowlist, values parameterised; Step 1 key regex | R7, R15 |
| TM6 | D/T: wrong key, unknown schema, corrupt DB → crash or garbage write | Step 1 validation read; Step 2 fingerprint allowlist → read-only; typed errors | R2, R14 |
| TM7 | T: stale full-row write clobbers a newer edit | Step 5 dirty-column update | R30 |
| TM8 | D: process abort (rbox `unwrap()`, wrong-thread handle) | Python exceptions only; `check_same_thread=True`; per-row decode | R4, R17 |
| TM9 | T: torn stick DB / WAL leftover → stick flagged corrupted | Step 14 temp build + `os.replace` + `journal_mode=DELETE` + reopen check; template default until the stick check | R62, R63, R67 |
| TM10 | T/D: sandbox swap loses the real Rekordbox folder (A8) | Step 10 probe first; refuse while Rekordbox runs; sha256 manifest before + after; never auto-delete | R49, R50 |
| TM11 | I: parity / RB-diff reports leak titles or paths into git | Step 4 reports under git-ignored `tmp/rbdb/`, ids + column names + counts only | R22 |
| TM12 | T: concurrent in-process writers (live handles, play count, phrase writer) | `db_lock` + `BEGIN IMMEDIATE` + `busy_timeout`; one engine per file | R29, R48 |
| TM13 | T/E: supply chain — swapped wheel, wrong fork | `==0.6.5` pin, wheel sha256 in the T1 PR body, never `sqlcipher3-wheels`, cipher version check | R12 |
| TM14 | I/T: backups hold library copies; restore overwrites the live DB | per-user app-data dir; restore CLI-only with app + Rekordbox closed, sha256 verify, pre-restore copy | R41, R43 |
| TM15 | T: unexpected backend values via `POST /api/settings` | `require_session` (unchanged) + strict `Literal` → 422 | R46 |

### Residual risk
- Rekordbox's own integrity rules are undocumented (A2): RB-diff covers measured ops, never all. Same-user malware can edit `master.db` or read the key file — as today (rbox carries the key in its binary; the key is public). Accepted: local-first, personal use.

## Migration Path

Migration-Path pass 2026-12-02. Applicable: `master.db` write semantics, settings shape, new on-disk files, USB export bytes, test gates, removed template.

### Before → After
- **Data shape today:** rbox writes `master.db` (whole-row updates, stale USN on `update_content_<fk>`, FK-nulling `delete_artist`); stick DB = copy of a 16-slot template mutated in place, WAL hack, columns the sync never sets keep template values (rbxport gap #7, `docs/reference/rbxport/export.md:459` — partly fixed since: file type, sample rate, bit depth come from the file, `app/usb_one_library.py:80-98`, `:1086-1091`); settings without backend keys.
- **Data shape after:** no DDL change in `master.db` — rbdb writes the same columns in the same formats; deliberate deviations (Scope) + new writes (Steps 11-12) only after RB-diff. settings.json: `rekordbox_db_backend` (`rbox` → `own` at T10, retired T17), `usb_onelib_writer` (`template` → `schema` at T14b, retired T17). New files: key file `%APPDATA%/MusicLibraryManager/rbdb-keys.json` (D3 a), backups `%LOCALAPPDATA%/MusicLibraryManager/rbdb-backups/` (≤ 5 sets), dev reports `tmp/rbdb/`. Stick: `exportLibrary.db` built from schema each sync (as the template copy was), every content column set explicitly (library value or schema default — no template leftovers), `journal_mode=DELETE`, no `-wal`; export.pdb track rows read those values back (`app/usb_one_library.py:1625-1636`) → leftover template values vanish there too; PDB byte layout unchanged (`tests/test_pdb_structure.py`).
- **Existing-data handling:** none to migrate — rbdb reads existing libraries as they are; next stick sync rebuilds the stick DB (as today).

### Backfill / forward-compat
- Migration script: none (no schema change); new setting keys come from `SettingsManager.DEFAULT` via the load merge (`app/services.py:953-963`).
- Old client reads new data: yes — rbox builds read rbdb-written rows (same schema; parity-tested); old builds ignore the new setting keys (`SetReq` `extra=allow`); sticks from the schema builder read by rbox-based readers (same schema, R61 cross-check while rbox exists).
- Rollback: T1-T8 → code revert, nothing user-visible (default `rbox`). T9-T16 → `rekordbox_db_backend = rbox` / `usb_onelib_writer = template` in settings.json (or `LMS_RB_BACKEND=rbox`) + restart; library → `python scripts/rbdb_tool.py restore <stamp>` (app + Rekordbox closed). T17 → `git revert <T17 merge>` + `pip install rbox==0.1.7` → template + rbox path back.

### User-visible behavior during migration
- Nothing changes until a default flips; the app starts as before. `own` with a missing / wrong key → falls back to rbox + WARNING (until T17); after T17 live mode refuses with "Rekordbox database key missing or wrong", XML mode works. First write per session: ≤ 3 s backup pause (Perf). Stick export: same UI; more than 16 tracks no longer needs slot growth.

## Performance Budget

Perf-Budget pass 2026-12-02. No rbox timings exist in the repo (searched `docs/`, `app/`, `CHANGELOG.md`) → relative budgets measured side by side by `parity-read`; absolute numbers marked "(estimate)".

| Path | Budget | Measured today | Source |
|---|---|---|---|
| PF1 open `master.db` (key derivation + validate + fingerprint) | p95 ≤ 400 ms per connection / ≤ 20 MB | untested; SQLCipher 4 PBKDF2-HMAC-SHA512 256 000 iterations per open (default) → 100-300 ms (estimate) | `tests/test_rbdb_perf.py`, R24 report |
| PF2 `get_contents` (4719 tracks) | ≤ 1.2 × rbox on the same copy; p95 ≤ 1.5 s / ≤ 150 MB peak | untested | R24 report |
| PF3 `get_cues` + playlist tree + MyTags | ≤ 1.2 × rbox | untested | R24 report |
| PF4 single write (`update_content` + USN) | p95 ≤ 50 ms warm, backup excluded | untested | perf test on fixture |
| PF5 playlist op incl. XML rewrite (1000 nodes) | p95 ≤ 150 ms | untested; owner XML size unknown | perf test + R40 timings |
| PF6 batch: 500 songs into one playlist | ≤ 2 s, one transaction, one XML write | untested | perf test |
| PF7 first-write backup (≤ 300 MB `master.db`) | ≤ 3 s; ≤ 5 sets on disk | untested (`_backup_master_db` copy2 pattern unmeasured) | R41 + owner timing in T8 |
| PF8 stick DB build (5000 tracks, 300 playlists) | ≤ 15 s local build + copy / ≤ 200 MB | untested (template path grows slots one by one) | perf test + R67 timing |

### Worst-case scenario
- Input shape: 50 000 tracks (10 ×), 5000 playlists, `masterPlaylists6.xml` 5 MB, `master.db` 1 GB, stick on USB 2 / FAT32.
- Expected impact (estimates): full read 5-10 s (load runs in a background thread already); XML rewrite 0.5-1 s per playlist op; backup 3-10 s once per session; stick build ~60 s locally + copy at USB speed.
- Mitigation if exceeded: batch APIs (one transaction + one XML write per op batch); backup once per session, not per op; build the stick DB on the local disk, copy once; if PF1 > 400 ms → reuse the derived raw key (`PRAGMA key = "x'<key><salt>'"`, derived once with stdlib `hashlib.pbkdf2_hmac`) for further connections; thread-local handles as today.

## API / UX Surface

### Backend (FastAPI)
- New routes: none.
- Changed routes:
  - `GET /api/library/status` (`app/main.py:4522`, open GET) — **changed**: + `db_backend` (`"rbox"` / `"own"`), + `db_backend_state` (`ok` / `read_only` / `key_missing` / `wrong_key` / `schema_unknown`); no key, no new path.
  - `POST /api/settings` — **changed**: accepts `rekordbox_db_backend: Literal["rbox","own"]` and `usb_onelib_writer: Literal["template","schema"]` (strict, `require_session` unchanged); both retired in T17.
  - `POST /api/usb/history` (`app/main.py:3722`) — **changed** internally (rbdb reader), response unchanged.
  - Every other route: unchanged contract (Non-goal); live routes now run on rbdb after T10.

### Frontend (React)
- None. No new screen, no Settings control — the migration switch lives in settings.json / env and goes away in T17.

### Tauri (Rust commands)
- None — `master.db` stays in the Python sidecar (OQ7).

### CLI / sidecar logs
- No new stdout markers (`LMS_TOKEN=` untouched).
- **New** owner CLI `scripts/rbdb_tool.py`: `key set|check`, `schema`, `codegen`, `census`, `parity-read`, `parity-write`, `restore`, `sandbox probe|swap|restore`, `rb-diff`, `onelib-extract`; exit 0 PASS / 1 diff / 2 refused.
- New log markers — see `## Telemetry`.

## Telemetry

- Log markers (never the key, never titles; INFO unless noted):
  - `op=rbdb_open mode=ro|rw db_version=<n> schema_known=<bool> journal=<mode> elapsed_ms=<n>`
  - `op=rbdb_write kind=<method> rows=<n> usn=<from>-<to> elapsed_ms=<n>`
  - `op=rbdb_refused kind=<method> reason=rekordbox_running|schema_unknown|xml_missing|referenced|read_only|no_backup` (WARNING)
  - `op=rbdb_xml_drift db_only=<n> xml_only=<n>` (WARNING)
  - `op=rbdb_backup bytes=<n> kept=<n> elapsed_ms=<n>`
  - `op=rbdb_row_skip table=<t> id=<id> err=<type>` (WARNING, first per table per open)
  - `op=rbdb_backend backend=rbox|own source=setting|env|default|fallback reason=<r>`
  - `op=onelib_build tracks=<n> playlists=<n> bytes=<n> elapsed_ms=<n> wal_left=<bool>`
- Counters / timing: per-op `elapsed_ms`; parity + RB-diff reports in `tmp/rbdb/`.
- Health surface: `GET /api/library/status` `db_backend` + `db_backend_state` — not `/api/system/health` (field-pinned, open by design, `app/main.py:3491-3497`).
- User-visible: existing 409 / error texts ("Rekordbox is running…"), plus "Rekordbox database key missing or wrong" when live mode cannot open.

## Test Plan

Test-Plan pass 2026-12-02. `owner` rows run on the owner PC against library copies (agents may not copy `master.db`); their results go into `## Implementation Log` as counts only. Timing asserts in `tests/test_rbdb_perf.py` run only with `LMS_PERF=1` (CI runs `pytest tests/` unfiltered, `.github/workflows/ci.yml:64`); the functional part always runs. Tests that need the real keys skip without `REKORDBOX_DB_KEY` / `REKORDBOX_ONELIB_KEY`.

| ID | Layer | Test file | Case | Covers (Threat / OQ / Step) |
|---|---|---|---|---|
| R1 | py | `tests/test_rbdb_connection.py::test_open_ro_rw_validate_close` | fixture opens ro + rw with the test key; after `close()` the file can be renamed | Step 1, OQ3 |
| R2 | py | `tests/test_rbdb_connection.py::test_wrong_key_typed_error_no_secret` | wrong key → `WrongKeyError`; message has no key, no `PRAGMA` | TM4, TM6 |
| R3 | py | `tests/test_rbdb_connection.py::test_uri_path_with_space_hash_percent` | path with ` `, `#`, `%` opens | Step 1 |
| R4 | py | `tests/test_rbdb_connection.py::test_other_thread_raises_not_aborts` | handle used from another thread → `ProgrammingError`, process alive | TM8 |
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
| R17 | py | `tests/test_rbdb_reads.py::test_row_mapping_protocol_like_rbox` | `to_dict`, `get`, `update`, attr access, `commnt`, `dj_play_count` | Step 3, OQ1 |
| R18 | py | `tests/test_rbdb_reads.py::test_get_cues_skips_bad_row_only` | one undecodable cue → others returned, `op=rbdb_row_skip` | Step 3, TM8, OQ2 |
| R19 | py | `tests/test_rbdb_reads.py::test_share_and_xml_path_rbox_rule` | present / absent | Step 3 |
| R20 | py | `tests/test_rbdb_reads.py::test_tombstones_listed_and_tree_shape` | `rb_local_deleted=1` row returned; tree node fields | Step 3 |
| R21 | py | `tests/test_rbdb_census.py::test_parity_methods_present` | 32 MasterDb names ⊆ `MasterDb`; OneLibrary names used by app ⊆ reader ∪ builder | Steps 3, 13, 14, OQ1 |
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
| R38 | py | `tests/test_rbdb_playlist_xml.py::test_special_playlists_skipped` | 100000 / 200000 | Step 6 |
| R39 | py | `tests/test_rbdb_tool.py::test_parity_write_allowlist` | 3 deviations pass, any other diff fails | Step 8 |
| R40 | owner | `scripts/rbdb_tool.py parity-write` on two copies | 0 unexplained diffs; timings | Step 8, OQ9, PF5 |
| R41 | py | `tests/test_rbdb_backup.py::test_once_per_session_manifest_cap` | sha256 manifest, `quick_check`, 5 kept, new never pruned | Step 8, TM14, PF7 |
| R42 | py | `tests/test_rbdb_backup.py::test_no_backup_no_write` | unwritable backup dir → `WriteRefusedError` | Step 8 |
| R43 | py | `tests/test_rbdb_backup.py::test_restore_refuses_when_app_up_verifies_keeps_pre_restore` | health port answering → refused; sha256 mismatch → refused | TM14, Migration rollback |
| R44 | py | `tests/test_rekordbox_backend.py::test_resolution_setting_env_default_fallback` | default `rbox`; env wins; `own` + missing key → rbox + WARNING | Step 9, Migration |
| R45 | py | `tests/test_rekordbox_backend.py::test_library_status_backend_fields` | route smoke, field values | API |
| R46 | py | `tests/test_rekordbox_backend.py::test_settings_unknown_backend_422` | strict `Literal`; no token → 401 | TM15, API |
| R47 | py | `tests/test_rekordbox_backend.py::test_unload_closes_handles` | mode switch → file renamable | Step 9, OQ2 |
| R48 | py | `tests/test_rekordbox_backend.py::test_live_backend_on_rbdb_fixture` | `LiveRekordboxDB` on the fixture with `own`: load, playlists, cue read, metadata edit, playlist add; `scripts/check_attr_defined.py` = 0 | Step 9, TM12 |
| R49 | owner | `scripts/rbdb_tool.py sandbox probe` (+ `swap` / `restore` if needed) | real folder byte-equal afterwards | Step 10, TM10, A8 |
| R50 | py | `tests/test_rbdb_tool.py::test_swap_refuses_and_verifies_manifest` | tmp dirs; decoy process → refused; tampered backup → restore refused | TM10 |
| R51 | owner | RB-diff + "opens without repair" — playlists, content edits, import, artists | checklist PASS → default `own` | Step 10, TM3, OQ5 |
| R52 | owner | `rekordboxAgent` alone for 10 min | `master.db` fingerprint unchanged | Step 10, TM1 |
| R53 | py | `tests/test_rbdb_write_extras.py::test_delete_content_13_tables_usn` | | Step 11, OQ5 |
| R54 | py | `tests/test_rbdb_write_extras.py::test_mytag_create_link_unlink_delete` | | Step 11 |
| R55 | owner | RB-diff delete + MyTag | Rekordbox shows the same state | Step 11, A5 |
| R56 | py | `tests/test_rbdb_write_extras.py::test_cue_crud` | | Step 12 |
| R57 | py | `tests/test_rbdb_write_extras.py::test_smart_list_update_xml_timestamp` | | Step 12 |
| R58 | py | `tests/test_rbdb_write_extras.py::test_history_rows_and_play_count` | | Step 12 |
| R59 | owner | RB-diff cues + smart list + history | | Step 12, A2 |
| R60 | py | `tests/test_rbdb_onelib.py::test_extracted_ddl_equals_template` | real onelib key only | Step 13 |
| R61 | py | `tests/test_rbdb_onelib.py::test_reader_reads_builder_output` | test key; with the real key also opened by rbox while installed | Step 13, Migration |
| R62 | py | `tests/test_rbdb_onelib.py::test_build_atomic_delete_journal_integrity` | no `-wal` / `-shm` / `-journal`; `integrity_check` ok | Step 14, TM9, OQ6 |
| R63 | py | `tests/test_rbdb_onelib.py::test_failure_before_replace_keeps_old_db` | old file byte-equal | TM9 |
| R64 | py | `tests/test_rbdb_onelib.py::test_500_tracks_no_slot_cap` | | Step 14, OQ2 |
| R65 | py | `tests/test_rbdb_onelib.py::test_every_content_column_set` | no placeholder / NULL where the library has a value | Migration (USB bytes) |
| R66 | py | `tests/test_usb_export_fields.py`, `tests/test_usb_resync.py`, `tests/test_pdb_structure.py` green with `usb_onelib_writer=schema` | | Step 14, Migration |
| R67 | owner | stick check: 40 tracks + 3 playlists → Rekordbox device view; timing | | Step 14, A4, PF8 |
| R68 | py | `tests/test_rbdb_boundary.py::test_no_importorskip_rbox` | | Step 15 |
| R69 | CI | T15 PR body: `pytest -rs` skip reasons before / after | no new skip | Step 15 |
| R70 | py | `tests/test_rbdb_census.py::test_no_import_rbox` | `app/` + `scripts/` (enabled in T17) | Steps 16-17, G6, OQ11 |
| R71 | py | `tests/test_rekordbox_running_guard.py` on `app.rbdb.guard` | protected routes still 409 | Step 16, TM1 |
| R72 | py | `tests/test_database.py::test_standalone_master_db_refused` | | Step 16 |
| R73 | owner | frozen smoke: `npm run tauri build` → live library on rbdb + stick export | | Step 17, OQ8 |
| R74 | py | `tests/test_services.py::test_retired_backend_keys_dropped` | | Step 17, Migration |
| R75 | perf | `tests/test_rbdb_perf.py` (`LMS_PERF=1`) | PF1, PF2, PF4, PF5, PF6, PF8 budgets on 5000 synthetic rows | Perf |

OQ → tests: OQ1 R16, R17, R21 · OQ2 R18, R31, R47, R64 · OQ3 R1, R24 · OQ4 R8, R25, R33, R35 · OQ5 R37, R51, R53, R55 · OQ6 R62 · OQ7 R11 · OQ8 R12, R73 · OQ9 R24, R40, R51 · OQ10 R11 · OQ11 R44, R69, R70 · OQ12 R13, R33.

## Task Queue

<!--
Small, individually-committable implementation tasks. Written by research-plan (Stage 3),
approved by the user at the Approval Gate. research-implement works ONE task per branch:
routine/<slug>-task-<N>. 1 task = 1 feature = 1 PR. Tick - [x] when the PR is merged.
Keep tasks small — a task too big to review in one PR must be split.
Each task should map back to a Step in ## Implementation Plan and have ≥1 row in ## Test Plan.
-->

Each line: `(size · Step · Tests)` → **DoD** + **dep**. Every task: own tests green, `python scripts/regen_maps.py` + FILE_MAP rows for its files, `feature_map --check` green. **local** = needs the owner PC (keys or library copy); remote routines skip it.

- [ ] **T1** `sqlcipher3==0.6.5` + `app/rbdb` errors / keys / connection / timefmt / guard + boundary tests; `pyproject.toml`, `backend.spec`, `.gitignore`, dead `app/config.py:12`; registry `own-rekordbox-db-layer` → `in_progress` — (M · Step 1 · R1-R12) — DoD: CI green on Linux wheel + local Windows run; wheel sha256 in PR body. dep: D1, D3.
- [ ] **T2** schema DDL module + `codegen` → `tables.py` + fingerprints + `tests/rbdb_fixture.py` — (M · Step 2 · R13-R16) — DoD: fixture builds in CI. dep: T1.
- [ ] **T3** rows + census reads + `get_<table>` — (M · Step 3 · R17-R21) — dep: T2.
- [ ] **T4** `rbdb_tool.py` `key` / `schema` / `census` / `parity-read` + owner run #1 — (M · Step 4 · R22-R24) — DoD: R24 PASS, owner fingerprint added to `KNOWN_MASTER_SCHEMAS`. dep: T3, **local**.
- [ ] **T5** `WriteSession` + USN + ids + content / artist writes — (M · Step 5 · R25-R32) — dep: T3.
- [ ] **T6** playlist writes + `playlist_xml.py` — (M · Step 6 · R34-R38) — dep: T5.
- [ ] **T7** `create_content` — (S · Step 7 · R33) — dep: T5.
- [ ] **T8** `backup.py` + `restore` + `parity-write` + owner run #2 — (M · Step 8 · R39-R43) — DoD: R40 PASS. dep: T6, T7, **local**.
- [ ] **T9** backend switch + 6 open sites + close on unload + status fields + `SetReq` + release key injection — (M · Step 9 · R44-R48) — DoD: default stays `rbox`; `check_attr_defined.py` = 0. dep: T8.
- [ ] **T10** `sandbox` + `rb-diff` + owner acceptance → default `own` — (S · Step 10 · R49-R52) — DoD: R49-R52 PASS logged. dep: T9, **local**.
- [ ] **T11** `delete_content` + MyTag writes + RB-diff — (M · Step 11 · R53-R55) — dep: T10, **local** for R55.
- [ ] **T12** cues + smart list + history + `set_play_count` + RB-diff — (M · Step 12 · R56-R59) — dep: T10, **local** for R59.
- [ ] **T13** `onelib-extract` → `onelib/ddl.py` + `OneLibraryReader` — (M · Step 13 · R60-R61) — dep: T2, **local** (onelib key).
- [ ] **T14a** `OneLibraryBuilder` (temp build, copy, replace, verify) — (M · Step 14 · R62-R65) — dep: T13.
- [ ] **T14b** `usb_one_library.py` schema path behind `usb_onelib_writer` + owner stick check → default `schema` — (M · Step 14 · R66-R67) — dep: T14a, **local**.
- [ ] **T15** test-gate migration (23 gated files, 8 oracle reads, 12 fake-`rbox` files) — (M · Step 15 · R68-R69) — dep: T9 (seams), T13 (reader).
- [ ] **T16** guard ×4, OneLibrary reads ×4, scripts ×3, dev probe deleted, standalone refused — (M · Step 16 · R71-R72) — dep: T9, T13.
- [ ] **T17** remove rbox, template, half-row + WAL code, fallback, retired keys; frozen smoke; docs + registry — (M · Step 17 · R70, R73-R74) — DoD: `rbdb_tool.py census` = 0; R73 PASS. dep: T10-T16, **local** for R73.

Perf row R75 grows with the tasks: T1 (PF1), T3 (PF2), T5 (PF4), T6 (PF5, PF6), T14a (PF8).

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
