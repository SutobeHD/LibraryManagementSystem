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
