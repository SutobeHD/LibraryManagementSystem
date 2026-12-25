---
slug: db-write-lock-retrofit
title: Close _db_write_lock coverage gaps on master.db write methods
owner: tb
created: 2026-05-19
last_updated: 2026-12-24
tags: [backend, concurrency, rbox, security, follow-up]
related: [security-api-auth-hardening]
ai_tasks: false
---

# Close _db_write_lock coverage gaps on master.db write methods

## Lifecycle

- 2026-05-19 — `research/idea_` — scaffolded from auth-hardening adjacent finding (metadata-name-fixer Constraints)
- 2026-05-19 — `research/idea_` — deep exploration toward exploring_-ready (empirical audit)
- 2026-05-28 — `research/drafting_` — Stage 1 worker formally complete (Prior Art + Research Plan retrofitted to match current template; content was already at exploring_ depth)
- 2026-05-28 — `research/ideagate_` — Stage 1 verifier PASS, awaiting GATE A
- 2026-05-29 — `research/exploring_` — GATE A PASSED by user; Option B (auto-wrap, prefix-matched) committed in Recommendation; advanced for Stage 2 wave-2 verifier
- 2026-05-29 — `research/exploring_` — wave-2 verification: citation refresh (5 stale line-anchors fixed) + Adversarial + Research Verifier → **GAPS**. Found THIRD gap class: `AnalysisDBWriter` rbox-direct `master.db` write (`update_content`/`update_content_key`) uncovered by any class decorator; OQ5 drift guard circular. Stays `exploring_` for wave-2 round 2.
- 2026-10-11 — `research/exploring_` — re-audit vs PR #58: third gap class closed by callsite lock (`b018005` `AnalysisDBWriter._update_db`), batch comment per-track `db_lock` (`dc81255`); facade `_serialised` loop (`3964e50`, 2026-05-11) predates this doc, still a hand list (26 names). Still open: mytag routes unlocked (gap 2), format-swap row read outside lock (`library_format_swap.py:1147`), play-count resolve unlocked + hand-built path (`playcount_sync.py:362`), drift guard circular. Stays `exploring_`.
- 2026-12-17 — `research/exploring_` — re-audit vs main `0f23d72` (`fix/analysis-writer-db-lock`): every `master.db` writer in `app/` under `db_lock`; gap 2 + format-swap read closed. Race test `tests/test_db_lock_concurrency.py` (real rbox on a library copy). Open: drift guard + hand list. Stays `exploring_`.
- 2026-12-19 — `research/exploring_` — correction to the 2026-12-17 audit: `POST /api/library/load` was not harmless (XML load + edit = half library on disk). Now under `db_lock`, race-tested. Stays `exploring_`.
- 2026-12-24 — `implement/inprogress_` — built autonomously on the user's instruction 2026-12-24 ("weiterarbeiten an der Roadmap, alles was du ohne mich machen kannst, aus jeder Phase"); Option B as confirmed by the user 2026-05-29, no approval gate passed

## AI Tasks

<!--
Opt-in queue for remote AI routines. Activate by setting `ai_tasks: true` in frontmatter.
Each item: 1 concrete sub-task. Routine processes 1/run, ticks done, commits via PR.
-->

- [ ] _(none yet — flag stays false until Open Questions firm up)_

---

## Problem

> **2026-05-19 audit overturned the scaffold premise.** `_serialised` IS applied — `setattr` loop at `database.py:1076-1086` wraps 21 `RekordboxDB` methods. Scaffold's "0 applications / dead decorator / false docstring / `update_tracks_metadata` unprotected" findings all wrong. Real, smaller problem below.

`_serialised` (`app/database.py:43-53`) wraps mutating `RekordboxDB` methods via a `setattr` loop — but the loop is a **hand-maintained name list** (`database.py:1077-1084`). The list drifts. AST enumeration of `RekordboxDB` finds **1 mutator missing**: `ensure_standalone_master_db` (`database.py:728`) — calls `rbox.OneLibrary.create()`, writes `master.db`, unwrapped. Low live-race risk (one-shot, `if path.exists(): return` guard) but a real coverage hole and proof the list-maintenance pattern fails silently.

The structural defect is the **list itself**: any future `RekordboxDB` mutator added without editing `database.py:1077-1084` is a silent unprotected writer. Concurrent writes corrupt because `LiveRekordboxDB` opens a **per-thread** `rbox.MasterDb` handle (`live_database.py:21,35` — `threading.local()`): multiple FastAPI request threads = multiple independent rbox/SQLite handles on one file. The lock is the only serialisation. rbox 0.1.7 panics on concurrent writes (`coding-rules.md`). Cost of inaction: a missed mutator → silent corruption + sidecar crash, risk rising once Phase-2 mobile-companion adds concurrent edit load.

**Second, bigger hole — the facade is NOT the sole chokepoint.** Routes `POST /api/mytags`, `DELETE /api/mytags/{id}`, `POST /api/track/{tid}/mytags` call `_require_live_db().create_mytag / delete_mytag / set_track_mytags` (`main.py:975,986,1002`) — they reach `LiveRekordboxDB` **directly**, bypassing `RekordboxDB` and therefore its `_serialised` wrapping entirely. `LiveRekordboxDB.create_mytag/delete_mytag/set_track_mytags` (`live_database.py:925,937,949`) write `master.db` **with no lock at all**. Any retrofit must wrap `LiveRekordboxDB` mutators too, or `_require_live_db()` stays a permanent unprotected write path.

> **Adjacent bug, NOT lock-scope** (separate fix): routes `POST /api/track/cues/save`, `/api/track/grid/save` (`main.py:1011,1014`) call `db.save_track_cues` / `db.save_track_beatgrid` — **neither method exists on the `RekordboxDB` facade** (no `__getattr__`). These two routes `AttributeError` at runtime. Out of scope here; flagged for its own task. (The mytag routes are *not* broken — they call `_require_live_db()`, see above.)

## Goals / Non-goals

**Goals**
- Every mutating method on **both** `RekordboxDB` and `LiveRekordboxDB` serialised. Metric: a test introspects mutators of both classes, asserts each carries `_serialised` (`func.__wrapped__` present) — count of unwrapped mutators = 0. Closes `ensure_standalone_master_db` (facade) + the 3 `LiveRekordboxDB` mytag writers reached via `_require_live_db()`.
- Coverage cannot silently drift. Metric: adding a new mutating method to either class without protection fails CI (the introspection test above).
- Zero behavior change for read paths. Metric: all `get_*`/`list_*` methods + property accessors stay unwrapped; existing `pytest tests/` green, no new failures.
- Concurrent writers proven to serialise. Metric: N-thread (N=8) concurrent-write harness completes with 0 rbox panics + 0 sqlite `database is locked`; with the lock monkeypatched to a no-op the same harness fails (negative control).

**Non-goals**
- Not redesigning rbox isolation (`anlz_safe.py` ProcessPoolExecutor stays).
- Not adding row-level locking — RLock around `master.db` writers, full stop.
- `RekordboxXMLDB` mutators — only wrapped if trivially covered. XML mode (`save_xml` to a file) is single-process, lower concurrent-write risk than the live `rbox.MasterDb`; in-scope only if the chosen mechanism (Option B prefix-match) sweeps it for free. Confirm at draftplan.
- Not blocking on Phase-2 mobile-companion landing — prereq for it, not coupled.
- Not converting `LiveRekordboxDB` per-thread connections to a shared pool — separate, larger concern (see PARKED note after Open Questions).
- Not fixing the broken `save_track_cues` / `save_track_beatgrid` routes (non-existent facade methods) — separate bug, own task.

## Constraints

_(all re-verified 2026-05-19 this session)_

- `_db_write_lock = threading.RLock()` at `app/database.py:22`. Reentrant — nested mutating calls (e.g. `update_track_comment` → `update_tracks_metadata`) don't self-deadlock.
- `db_lock()` ctx-manager at `app/database.py:25-40` — public multi-step-transaction helper. **0 callsites** (`grep db_lock app/main.py` → none) — not a bug; intended for atomic multi-mutation, none coded yet.
- `_serialised` decorator at `app/database.py:43-53` — **IS applied**. `setattr` loop `database.py:1076-1086` wraps 21 methods. Mechanism: `setattr(RekordboxDB, name, _serialised(getattr(RekordboxDB, name)))`. Not `@`-syntax, so a `@_serialised` grep misses it (false negative).
- Coverage gap: AST-enumerated `RekordboxDB` mutators vs 21-name loop list → **1 missing: `ensure_standalone_master_db`** (`database.py:728`, `rbox.OneLibrary.create()` writer). All other facade mutators (`update_*`, `add_*`, `delete_*`, `create_*`, `move_*`, `rename_*`, `reorder_*`, `set_mode`, `load/unload_library`, `refresh_metadata`, `save`) are in the list.
- `RekordboxDB` facade has **no** `create_mytag`/`delete_mytag`/`set_track_mytags`/`save_track_cues`/`save_track_beatgrid` methods (verified AST). `create_mytag`/`delete_mytag`/`set_track_mytags` exist on `RekordboxXMLDB` (`database.py:567,574,587`) + `LiveRekordboxDB` (`live_database.py:925,937,949`) — and the mytag routes reach them via `_require_live_db()`, so those are real (unwrapped) write paths, not broken routes. `save_track_cues`/`save_track_beatgrid` exist on **no** class — routes `main.py:1011,1014` call `db.<that>` on the facade (no `__getattr__`) → runtime `AttributeError`; that pair is the adjacent broken-route bug, not a lock gap.
- `app/main.py` — 85 mutating routes (POST/PUT/PATCH/DELETE), `grep -c '@app.(post|put|patch|delete)'` → 85, confirmed. Routes don't need the lock directly: protection lives on `RekordboxDB` methods.
- Route decorator pattern (FYI, not load-bearing here): `@app.post(path, dependencies=[Depends(require_session)])` — auth is a decorator kwarg, `@rate_limit` a separate stacked decorator (`main.py:2185,2192,3159`). Confirms a route-level lock would have to stack here — rejected anyway (OQ2).
- `LiveRekordboxDB` opens `rbox.MasterDb` per thread via `threading.local()` (`live_database.py:21,35`). Concurrent threads = concurrent independent handles on one file — root cause of the race.
- `app/anlz_safe.py` ProcessPoolExecutor — **read-only**: iterates `get_content_anlz_paths` + reads `rbox.Anlz` beatgrids, never writes (module docstring `anlz_safe.py:1-40` confirms). `threading.RLock` doesn't cross the process boundary — irrelevant here since parser doesn't write.
- rbox 0.1.7 panics on concurrent writes (CLAUDE.md `coding-rules.md` "Backend concurrency"). Same crate, same `unwrap()`-on-abort failure mode as the read-path panic `anlz_safe.py` quarantines.
- Phase-1 `require_session` on every mutation route; Phase-2 `@rate_limit` on 3 routes (archived `implemented_security-api-auth-hardening_2026-05-17.md`).

## Open Questions

1. **Insertion point** — RESOLVED. Not route-level. The `setattr` loop already establishes method-level wrapping as the project's chosen pattern. Fix is: make that wrapping drift-proof. Route-level (`Depends`/middleware) rejected — see OQ2 + Option B.
2. **Method-level vs route-level** — RESOLVED. Method-level. Route-level over-locks: it would serialise read-only routes (e.g. `POST /api/file/reveal`, analysis-only POSTs) that never touch `master.db`, and a `Depends`-held lock spans the whole request incl. JSON parse + slow I/O. Method-level scopes the lock to the actual DB call. Caveat: `RekordboxDB` is *not* a single chokepoint — `_require_live_db()` (`main.py:949`) returns `LiveRekordboxDB` directly, so wrapping must hit `LiveRekordboxDB` mutators too (see Findings "Second gap class" + Recommendation gate 1/3).
3. **Backwards-compat — any writer needs lock-free access?** — RESOLVED (low risk). The only newly-wrapped method is `ensure_standalone_master_db` — a one-shot startup init, no background-task spawn, no streaming. `refresh_metadata` (the one long-running mutator) is already wrapped today with no reported deadlock, so RLock-around-long-call is already tolerated by the codebase. Auto-wrap (Option B) doesn't change which methods are wrapped beyond adding the gap — re-confirm at draftplan that the prefix set captures exactly the intended 22.
4. **Phase ordering vs `require_session`/`@rate_limit`** — RESOLVED. Non-issue. Lock is on `RekordboxDB` methods, not a route decorator — it does not stack with `require_session`/`@rate_limit` at all. No 429-vs-queue-depth ordering question: rate-limit rejects at the route boundary long before the DB method runs.
5. **Test strategy** — RESOLVED (location + shape). New file `tests/test_concurrency.py`. Two tests: (a) **introspection** — enumerate mutators of `RekordboxDB` *and* `LiveRekordboxDB` by name prefix, assert each wrapped (`func.__wrapped__` present) — deterministic, no flakiness, the drift guard; (b) **concurrent harness** — 8 threads each call a wrapped mutator on a temp `master.db`, assert 0 exceptions. Negative control (monkeypatch lock to a no-op) should fail. Flakiness risk only in (b) — keep it `@pytest.mark.slow`, (a) is the CI gate.
6. **rbox ProcessPoolExecutor interaction** — RESOLVED. `anlz_safe.py` is read-only (verified `anlz_safe.py:1-40` docstring + grep: only `get_content_anlz_paths` reads + `rbox.Anlz` beatgrid reads). Parser never writes `master.db`, so the threading-only lock not crossing the process boundary is irrelevant. No action.

> PARKED (out of scope, future doc): `LiveRekordboxDB` per-thread `rbox.MasterDb` handles (`live_database.py:21,35`) are the structural reason a single missed lock corrupts. A shared single connection + lock would be defence-in-depth. Trigger: if gap-closing proves insufficient under the OQ5 harness, or Phase-2 mobile load. Larger refactor — own topic.

## Idea Verification

Stage 1 Verifier. Dated entries, append-only.

### 2026-05-28 — PASS
- **Intent**: scaffold premise (every method unprotected) overturned by 2026-05-19 audit; real scope (1 RekordboxDB miss + 3 LiveRekordboxDB bypasses + drift-proofing) fully consistent with the auth-hardening adjacent-finding from which it was carved. No scope-creep: PARKED note keeps per-thread-handle refactor out, "Adjacent bug" note keeps the save_track_cues AttributeError out.
- **Prior-art**: 2 carve-out anchors cited verbatim — `security-api-auth-hardening` (parent), `metadata-name-fixer` (sibling). No duplication.
- **Plan**: all 6 OQs RESOLVED inline (audit produced answers), Options Considered + Recommendation already drafted with explicit draftplan-gate conditions (prefix-set finalise, harness flakiness, XMLDB inclusion, Option B-vs-C). User GATE A is the next blocker — content is exploring_-ready.

---

> ⛔ GATE A — user `/gate-pass` (→ `exploring_`) or `/gate-reject` (→ `drafting_`).
> Note: the empirical audit + Options + Recommendation already cover most of Stage 2's deliverables. GATE A pass is expected to advance straight through exploring_ verifier on the first cycle.

## Findings / Investigation

### 2026-05-19 — empirical lock-acquisition grep (scaffold, SUPERSEDED)
- Scaffold claimed `@_serialised` 0 applications + docstring false. **Both wrong** — see audit below. Kept for trail.
- Surfaced in `exploring_metadata-name-fixer.md` Constraints (2026-05-15) as adjacent risk during M0 audit. Carved out here.

### 2026-05-19 — full empirical audit (this session)
- **`_serialised` IS applied.** `setattr` loop `database.py:1076-1086` wraps 21 mutating `RekordboxDB` methods. A `@_serialised`-syntax grep returns 0 because the loop uses `setattr`, not decorator syntax — the scaffold grep was a false negative.
- **Docstring `database.py:36-37` is TRUE**, not false. "Individual mutating methods are already wrapped" — correct for the 21 in the loop. No docstring repair needed.
- **`update_tracks_metadata` IS protected** — name present in loop list (`database.py:1082`), wrapped at line 1085. Scaffold's "unprotected" claim wrong.
- **Real bug: the hand list drifts.** AST enumeration of `RekordboxDB` mutators vs the 21-name loop list → exactly **1 unprotected: `ensure_standalone_master_db`** (`database.py:728`). It calls `rbox.OneLibrary.create()` (`database.py:738`) — a genuine `master.db` write. Guarded by `if self.live_db_path.exists(): return True`, so one-shot at startup — low live-race probability, but a real coverage hole and a demonstration the list silently fell out of sync.
- **Second gap class — `_require_live_db()` bypasses the facade.** `main.py:949` `_require_live_db()` returns the `LiveRekordboxDB` instance directly. Routes `POST /api/mytags` (`main.py:975`), `DELETE /api/mytags/{id}` (`986`), `POST /api/track/{tid}/mytags` (`1002`) call `_require_live_db().create_mytag/delete_mytag/set_track_mytags` — these `LiveRekordboxDB` methods (`live_database.py:925,937,949`) write `master.db` and are **never `_serialised`** (the wrap loop targets `RekordboxDB` only). 3 unprotected concurrent write paths. The "facade is sole chokepoint" assumption is false — retrofit must wrap `LiveRekordboxDB` mutators too.
- **`db.save_track_cues`/`db.save_track_beatgrid` are an `AttributeError`, not a lock gap.** Those names exist on no class (AST-verified across `database.py` + `live_database.py`); the `RekordboxDB` facade has no `__getattr__`. Routes `main.py:1011,1014` crash at runtime — separate broken-route bug, "Adjacent bug" note in Problem, out of scope. (Earlier draft of this audit wrongly lumped mytags in with these — corrected: mytags route via `_require_live_db()` and DO reach live methods.)
- **Root cause of races:** `LiveRekordboxDB.db` property (`live_database.py:30-36`) lazily opens a `rbox.MasterDb` per thread (`threading.local()`, line 21). Multiple request threads = multiple independent rbox handles on one `master.db`. The lock is the *only* serialisation — any unwrapped mutator = an unserialised concurrent writer.
- **rbox concurrent-write panic — evidence chain:** `anlz_safe.py:6-16` documents rbox aborting the whole process via `Option::unwrap()` on `None` (Windows exit `0xC0000409`) — that's the *read* path. `coding-rules.md` "Backend concurrency" states the same crate panics on concurrent *writes*. No in-repo reproducer captured yet (the panic aborts before a traceback) — OQ5 harness is the planned reproducer.
- **ProcessPool boundary:** `anlz_safe.py` worker is read-only (docstring `anlz_safe.py:20-39` + grep: `get_content_anlz_paths` reads, `rbox.Anlz` reads). Lock not crossing the process boundary is moot — no write to serialise there.
- **`db_lock()` 0 callsites** — not dead code; it's the multi-step-transaction helper, simply unused so far. Leave as-is.

### 2026-05-29 — wave-2 verification (line-ref refresh + THIRD gap class)
- **Line-ref refresh** (code shifted down since 2026-05-19 audit; every symbol + claim unchanged, anchors corrected, all re-Read this session):
  - `_require_live_db()` → `main.py:1053` (was 949); returns `db.active_db` (`main.py:1057`), which is the `LiveRekordboxDB` instance in live mode.
  - mytag route calls → `main.py:1079` (create), `1090` (delete), `1106` (set); routes `@1073 / 1087 / 1103`.
  - `LiveRekordboxDB` mytag defs → `live_database.py:1025 / 1037 / 1049` (was 925/937/949).
  - per-thread handle → `live_database.py:27` (`threading.local()`), `41` (`rbox.MasterDb(...)`), `36-37` (`db` property).
  - broken cue/grid routes → `main.py:1116 / 1121` call `db.save_track_cues / save_track_beatgrid`; still absent on every class → `AttributeError` stands (separate task).
- **THIRD gap class — `AnalysisDBWriter` writes `master.db` OUTSIDE both facades.** `LiveRekordboxDB.get_analysis_writer()` (`live_database.py:1128`) returns `AnalysisDBWriter`. `AnalysisDBWriter._update_db` (`analysis_db_writer.py:223-264`, called from `analyze_and_save` at `:134`) writes `djmdContent` via `self.live_db.db.update_content(item)` (`:245`) + `self.live_db.db.update_content_key(...)` (`:255`) — direct `rbox.MasterDb` calls on the per-thread handle, **no `_db_write_lock`**. These are methods on the rbox handle, NOT on `RekordboxDB`/`LiveRekordboxDB`, so **no class-level wrapping (Option A/B/C) can ever cover them** — and `get_analysis_writer` is `get_`-prefixed, explicitly excluded by Option B's allowlist. Goal-1 metric ("unwrapped mutators = 0" by class introspection) reports green while this path stays unprotected = false pass. The DB write runs **in-process** (the `ProcessPoolExecutor` at `analysis_db_writer.py:64` parallelises analysis, not the write), so an RLock CAN serialise it — but only if the retrofit locks `analyze_and_save`/`_update_db` at the callsite, not via a decorator on the two DB classes.
- Confidence: high (every claim re-Read this session at the cited line).

### 2026-10-11 — re-audit vs branch `claude/loving-goodall-90uf7w` (PR #58)
- **Third gap class CLOSED by callsite lock** (Research-Verification item 1, first branch): `b018005` — `AnalysisDBWriter._update_db` (`analysis_db_writer.py:251-302`) holds `db_lock()` (`:266`) from re-read `get_content_by_id` (`:267`) through `update_content` (`:282`) + `update_content_key` (`:293`). DSP + ANLZ writes stay outside; analysis runs single-flight (`42632e5`), so two runs never race the same ANLZ files.
- **Batch comment CLOSED**: `dc81255` — `batch_worker.apply_batch_comment` (`batch_worker.py:45`) takes `db_lock()` per track (`:86`) around re-read + whole-row `update_content` (`:96`) + cache callback. Runs in-process since `c22f5b2` (was a subprocess = second sidecar, no lock possible).
- **Facade `_serialised` predates this doc**: `3964e50` (2026-05-11) added `_db_write_lock` + `_serialised` + the `setattr` loop. Still a hand list — now 26 names (`database.py:1402-1430`; added since the 21-name audit: `save_track_cues` + `save_track_beatgrid` in `4a206e7`, `update_content` + `create_artist` + `delete_artist` in the artist-hub merge `61ab0d0`). Option B `@serialise_mutators` NOT built; no `tests/test_concurrency.py`.
- **Other writers already on `db_lock()`**: `metadata_fixer/applier.py:110,137`, `artist_store/merge.py:1034-1465` (re-read inside lock), `phrase_db_writer.py:177,317` (snapshot + write one hold), `library_format_swap.py:1040,1154,1406`, download names route `main.py:6113`.
- **Adjacent bug resolved** (`4a206e7`, 2026-08-22): `save_track_cues` / `save_track_beatgrid` now exist on `RekordboxDB` (`database.py:1370,1383`, JSON sidecar writes, not `master.db`) and are in the wrap list → routes `main.py:2992,2997` no longer `AttributeError`.
- **Remaining gaps (verified 2026-10-11):**
  1. **Gap 2 OPEN** — mytag routes `main.py:2955,2966,2982` → `_require_live_db()` (`main.py:2929-2933`, returns `db.active_db`) → `LiveRekordboxDB.create_mytag/delete_mytag/set_track_mytags` (`live_database.py:1129,1141,1153`) via `_try_call` on the rbox handle. No lock. XML mode: same routes reach `RekordboxXMLDB` mytag writers, also unlocked.
  2. **Gap 1 transitively covered** — `ensure_standalone_master_db` (`database.py:781`, `rbox.OneLibrary.create` `:792`) still absent from the loop list; sole caller `set_mode` (`:867`) is wrapped. Covered today by call shape, not by the list.
  3. **NEW — format-swap read outside lock**: `library_format_swap.py:1147` reads the row (`get_content_by_id`) before `with db_lock()` (`:1154`); whole-row `update_content(c)` (`:1159`) inside. Concurrent comment/rating/artist edit between read and lock is clobbered — same race `b018005` closed for analysis. Window = a few field assignments + one `stat`.
  4. **NEW — play-count resolve unlocked**: `playcount_sync.resolve_playcounts` (`playcount_sync.py:287`) opens its own `rbox.MasterDb` (`:362`) and calls `set_play_count` / `set_last_played` (`:370,372`), no `db_lock`. Route `POST /api/usb/playcount/resolve` (`main.py:6850`) hand-builds `%APPDATA%/Pioneer/rekordbox/<DB_FILENAME>` regardless of `db.mode` — same mis-target class `68769ed` / `79646c5` fixed for phrase cues + batch comment. **CLOSED 2026-11-23** (`fix/api-route-hygiene`): route guarded (`_reject_while_rekordbox_runs`), path from `_live_master_db_path` (XML mode: PC side skipped, USB XML only), write loop inside `db_lock()`.
  5. Minor — `soundcloud_api.py:1745-1746` fallback `self.db.active_db.add_track_to_playlist` bypasses the facade; dead while `RekordboxDB.add_track_to_playlist` exists (`:1742` branch wins).
  6. **Drift guard still circular** — `tests/test_database.py:64-87` parametrises a hand list of 20 names (not even the 26 in the loop); `tests/test_cue_beatgrid_persistence.py:124` pins the two savers. No AST / write-detection enumeration, no `LiveRekordboxDB` coverage.
- Grep basis: `update_content*`, `create_*`, `delete_*`, `set_*`, `commit()`, `MasterDb(`, `Rekordbox6Database(` across `app/`. Out of scope (not `master.db`): `usb_one_library.py` (USB `exportLibrary.db`), `templates/build_template.py` (template build tool), sidecar SQLite stores (`artists.db`, `auth.db`, registry, variants, popularity, metadata-fixer journal).

### 2026-12-17 — re-audit vs main `0f23d72` (branch `fix/analysis-writer-db-lock`)
- Same grep basis + `move_playlist_song`, `_try_call`, `sqlite3.connect`. Every `master.db` writer holds `db_lock` / `_db_write_lock`:

| Writer | Where | Lock |
|---|---|---|
| Facade mutators (26-name `setattr` list) | `database.py` `_serialised` | yes |
| `ensure_standalone_master_db` (`rbox.OneLibrary.create`) | `database.py:999` | yes, only caller `set_mode` wrapped |
| `AnalysisDBWriter._update_db` | `analysis_db_writer.py:422` | yes (`b018005`) |
| Live import columns / `attach_import_anlz` / `update_track_path` / `update_tracks_metadata` | `live_database.py:1168,1259,1313,1432` | yes, own `db_lock` |
| Live MyTag writers (routes via `_require_live_db()`) | `live_database.py:1555,1570,1612` | yes (`d15ff75`) — gap 2 closed |
| Live `add_track` + playlist writers | `live_database.py` | yes, facade lock only |
| Batch comment | `batch_worker.py:86` | yes, per track |
| Format swap execute / rollback / snapshot | `library_format_swap.py:1556,1930,1402` | yes; row read inside since `5748839` — gap 3 closed |
| Metadata fixer apply / revert | `metadata_fixer/applier.py:364,493,567` | yes |
| Artist merge | `artist_store/merge.py:1142,1195,1326,1501,1569` | yes |
| Artist projection | facade | yes |
| Play-count resolve (own `rbox.MasterDb`) | `playcount_sync.py:328` | yes (`734c329`) |
| Phrase cues (pyrekordbox) + `restore_master_db` | `phrase_db_writer.py:375,235` | yes |
| Stick -> PC metadata sync + snapshot | `usb_metadata_sync.py:1182,1205` | yes |
| Route multi-steps (XML swap, track edit, dup merges, download names, label playlists) | `main.py:1143,3586,6307,6348,7008,8706`, `services.py:756` | yes |

- Read-only / not `master.db`: `anlz_safe` worker, `phrase_generator._open_master_db`, `usb_manager._open_local_db`, USB history route (`exportLibrary.db`), `usb_one_library`, `templates/build_template.py`, sidecar SQLite stores. `soundcloud_*` `active_db.add_track_to_playlist` fallback dead (facade branch wins).
- `POST /api/library/load` calls `db.active_db.load()` past the facade lock: reload only, no `master.db` write. **Wrong, see 2026-12-19.**
- Lock order: `_engine_lock -> db_lock` (format swap), `db_lock -> FileWriteLocks` (track edit, fixer), `db_lock -> _flush_cv` (XML). No reverse nesting found.
- Race test `tests/test_db_lock_concurrency.py`: analysis write vs facade comment edit on one row, analysis write held until the edit blocks. Real rbox on a 5042-track copy: edit waits, both values land, holds 318 / 413 ms. `db_lock` as no-op: comment clobbered — lock load-bearing.
- Still open (this doc): hand list drifts by design, live playlist writers rely on facade lock only, no AST drift guard.

### 2026-12-19 — correction: the library load route (branch `fix/analysis-writer-db-lock`)
- `POST /api/library/load` called `active_db.load()` / `xml_db.load_xml()` past the facade lock. Not harmless:
  - XML mode: an edit during the load saves the half-filled `tracks` over the file. 5000 tracks, race not forced: 4/16 runs left 139-169 tracks on disk, 12/16 lost the edit.
  - Live mode: an edit after `get_contents()` lands in `master.db`, the cache shows the old value.
- Fixed: `db.load_library` under `db_lock`. 30/30 runs intact.
- Grep `(xml_db|active_db|live_db).<method>(` + container assignments outside the backends: no other load past the facade. Direct backend writers left: the MyTag routes (live: own `db_lock`).
- For Option B: a cache refill counts as a writer. `RekordboxXMLDB` needs the decorator too; Non-goals premise "XML mode: lower risk" does not hold.
- XML-mode MyTag writers (`RekordboxXMLDB.create_mytag` / `delete_mytag` / `set_track_mytags`): no lock, memory only, never saved. Registry `mytag-management`.
- Race harness now holds the racing thread after its row read, not at its write: catches a read ahead of the lock. Added live reload + XML load vs edit.

## Adversarial Findings

### 2026-05-29 — devil's-advocate pass on Option B
- **Coverage claim false on arrival.** The `AnalysisDBWriter` write path (Findings 2026-05-29) is an unprotected `master.db` writer reached via `get_analysis_writer` (`live_database.py:1128`), excluded by the `get_` prefix and not a method on either wrapped class. Higher concurrent-write volume than the mytag routes (runs per analysed track). Refs Goal 1, Recommendation 2026-05-29.
- **Drift guard is circular.** OQ5 introspection test (a) shares the prefix set with the `@serialise_mutators` decorator. A mutator named off-prefix (a future `commit`/`flush`/`import_*`, or the rbox-direct writes above) passes BOTH test and decorator. The guard catches only a known-prefix method that lost its `@` — not the real drift class (new name shape). Refs OQ5 (2026-05-19), Option B failure-mode.
- **`vars(cls)` excludes inherited.** `RekordboxDB` / `LiveRekordboxDB` / `RekordboxXMLDB` are independent (no shared base — `database.py:55`, `live_database.py:24`), so no double-wrap; but `RekordboxXMLDB` (gate-condition 3) is a genuine third surface needing its own `@`, not "free". Refs Recommendation gate 3.
- **RLock reentrancy is thread-local only.** `LiveRekordboxDB.load()` (`live_database.py:44`) spawns a daemon beatgrid-loader thread (`_start_beatgrid_background_load` at `:94`). A wrapped mutator that offloads work to another thread which then calls a wrapped mutator would NOT reenter (different thread) → deadlock. Currently read-only so latent, but OQ3's "RLock makes nesting safe" is unqualified. Refs OQ3 (2026-05-19).

## Citation Quality

### 2026-05-29 — PASS-with-refresh
- PASS (line-accurate, verified): `database.py:22, 25-40, 43-53, 728, 738, 1076-1086` (loop = exactly 21 names; `ensure_standalone_master_db` genuinely absent), `database.py:36-37` docstring accurate, `anlz_safe.py:1-40` read-only, `grep -cE '@app\.(post|put|patch|delete)' app/main.py` = 85, no `__getattr__` on `RekordboxDB`.
- FAIL→refreshed (stale line only — symbol + claim correct): the 5 `main.py` / `live_database.py` refs, corrected in Findings 2026-05-29 (`_require_live_db`, mytag routes, live mytag defs, per-thread handle, cue/grid routes). Code shifted ~62-104 lines (main.py) / ~100-124 (live_database.py). No substantive claim was false.
- Verdict: all claims substantively accurate; anchors refreshed.

## Research Verification

### 2026-05-29 — GAPS
- OQ1–OQ6 each have ≥1 Finding: yes. Citation Quality: PASS (after refresh).
- **GAP (blocking):** the `AnalysisDBWriter` direct-rbox write path (Findings + Adversarial 2026-05-29) is a real unprotected `master.db` writer that the chosen Option B (class-level prefix decorator) structurally cannot cover — the writes are `rbox.MasterDb` calls (`update_content` / `update_content_key`), not methods on `RekordboxDB`/`LiveRekordboxDB`. Goal-1 metric would green while this path stays unprotected.
- **GAP (design):** OQ5 drift guard is circular (shares prefix set with the decorator) — cannot catch off-prefix mutators.
- Required before `evaluated_`: (1) decide scope — wrap `AnalysisDBWriter.analyze_and_save`/`_update_db` explicitly at the callsite (lock acquire, not class decorator), or PARK analysis-write serialisation as its own doc; (2) redesign the drift guard to enumerate writers by AST / actual-write detection, not by the same prefix set the decorator uses; (3) re-state Goal 1 so the metric cannot green-light an uncovered rbox-direct writer.
- Verdict: **GAPS** — doc stays `exploring_`. Next explore wave (or user) resolves the 3 items above.

## Options Considered

> Audit found two gap classes: (1) `RekordboxDB` hand list missing `ensure_standalone_master_db`; (2) `LiveRekordboxDB` mytag mutators reached directly via `_require_live_db()`, never wrapped. Both must be closed. Options compare *how to wrap both classes and stop drift*. The old "per-route `with db_lock()`" idea is dropped — over-locks read-only routes, duplicates method-level protection.

### Option A — extend the hand-maintained name list(s)
- Sketch: add `"ensure_standalone_master_db"` to the `RekordboxDB` `setattr` loop `database.py:1077-1084`; add a second `setattr` loop for `LiveRekordboxDB` covering `create_mytag`, `delete_mytag`, `set_track_mytags` (+ any other live mutators an audit finds).
- Impl cost: ~1 LoC + a new ~6-line loop block; one file.
- Blast radius: minimal — two loop lists.
- Failure mode: **lists still drift.** Now *two* lists to forget. Fixes today's symptom, not the cause.
- Effort: XS. Risk: low correctness now, high recurrence (doubled — two lists).

### Option B — auto-wrap via shared class decorator (prefix-matched)
- Sketch: one reusable `@serialise_mutators` class decorator that iterates `vars(cls)`, wrapping every plain method whose name matches a mutator-prefix allowlist (`set_`, `load_`, `unload_`, `create_`, `delete_`, `remove_`, `add_`, `update_`, `move_`, `rename_`, `reorder_`, `refresh_`, `save`, `ensure_`) and is not a `property`/dunder/`get_*`/`list_*`. Apply to **`RekordboxDB` and `LiveRekordboxDB`** (and `RekordboxXMLDB` if free). Same `_serialised` wrapper, applied by pattern.
- Impl cost: ~20-25 LoC (decorator fn + prefix tuple) — applies to N classes by one `@` line each; deletes the 9-line `RekordboxDB` name list. Net-neutral-ish diff, `database.py` + `live_database.py`.
- Blast radius: `database.py` + `live_database.py`; zero `main.py` churn. Picks up `ensure_standalone_master_db` + the 3 live mytag mutators automatically.
- Failure mode: a future mutator named off-pattern (e.g. `import_library`, `purge_orphans`) escapes the prefix set. Rarer than forgetting a list entry; with the prefix set as *single source of truth* shared with the OQ5 introspection test, a known-mutator miss fails CI. A genuinely new prefix needs one obvious human edit, not a silent omission.
- Effort: S. Risk: low — the prefix allowlist is the only judgement call. Scales cleanly to the 2nd/3rd class (the decisive edge over A/C now that two classes are in scope).

### Option C — explicit `@_serialised` decorator at each method definition
- Sketch: delete the `RekordboxDB` `setattr` loop; put `@_serialised` directly above each mutator `def` — 22 in `RekordboxDB`, plus the live mutators in `LiveRekordboxDB`. `_serialised` is defined above `RekordboxDB`; for `live_database.py` it must be imported (cross-module) or duplicated — minor friction.
- Impl cost: ~22 + ~N decorator lines across two files; ~40+-line diff.
- Blast radius: `database.py` + `live_database.py`, touches every mutator def site.
- Failure mode: same drift class as Option A — a new mutator needs the author to remember `@_serialised`. Locally visible at the `def` (reviewer sees siblings decorated). Most readable; weakest drift-proofing on its own; the cross-module `_serialised` import is mild ugliness.
- Effort: M. Risk: low correctness, medium recurrence (better than A — visible at def site).

### Common to all: OQ5 introspection test
Whichever option ships, `tests/test_concurrency.py` test (a) is the actual drift guard — it fails CI when a known mutator is unprotected. Options differ in how *self-evident* coverage is to a human reader; the test is what makes coverage *enforced*.

## Recommendation

**Option B (auto-wrap, prefix-matched) + OQ5 introspection test.** **CONFIRMED 2026-05-29 by user.** Two reasons B wins decisively: (1) drift is the real defect — the audit proved the hand list silently fell behind, and a list will do so again; (2) the audit found a *second* class needing wrapping (`LiveRekordboxDB` via `_require_live_db()`). A and C both scale by repetition (a 2nd loop list / a 2nd batch of `@` decorators + a cross-module import); B's one prefix-matched decorator applies to N classes by one `@` line each. B removes the drifting artefact instead of duplicating it.

Diff spans `database.py` + `live_database.py`: one `@serialise_mutators` decorator, applied to `RekordboxDB` + `LiveRekordboxDB`; `ensure_standalone_master_db` + the 3 live mytag writers get covered automatically by prefix; delete the old `setattr` loop; add `tests/test_concurrency.py`. No `main.py` churn, no route changes. Docstring `database.py:36-37` is already accurate — no doc repair (scaffold was wrong about that).

**Option C status:** DEFERRED. Reviewers who would prefer explicit `@_serialised` per def-site can request it at PR review — code-review-checklist convention covers visibility, the CI introspection test covers correctness either way. If review pushback ever appears at draftplan_ time, switch is mechanical (delete `@serialise_mutators` lines, scatter `@_serialised` to each def — same test pinning behaviour).

**Scope split:** the broken `save_track_cues`/`save_track_beatgrid` routes (`AttributeError` — non-existent facade methods) are a *separate* bug — own task, do not bundle into this draftplan.

**Draftplan gate conditions:**
1. Prefix allowlist finalised against a full mutator enumeration of **both** `RekordboxDB` (22) and `LiveRekordboxDB` — agree the exact prefix tuple, confirm it captures every intended mutator and excludes every `get_*`/`list_*`/property.
2. OQ5 harness flakiness assessed — confirm test (b) (8-thread write) is stable enough for `@pytest.mark.slow`, or ship test (a) introspection-only as the CI gate.
3. Decide on `RekordboxXMLDB` — wrap it too (free if the prefix decorator is applied), or leave it (XML mode is single-process file-write, lower risk). Lean: wrap, it's one `@` line.
4. User sign-off on Option B vs C (implicit-but-tested vs explicit-but-larger-diff).

---

## Implementation Plan

Option B, minus what `main` closed in the meantime (callsite locks, see 2026-12-17 / 2026-12-19):

- `serialise_mutators` + prefix tuple in `app/database.py`; on `RekordboxDB`, `RekordboxXMLDB`, `LiveRekordboxDB`, applied at the file end where the name list was (no conflict with the open PRs #151, #152). `_invalidates_tracks` keeps its 8 names: cache, not lock.
- Drift guard on the AST, name-independent.

No separate `app/_db_lock.py` (U6R4p had one): 6 test files patch or probe `app.database._db_write_lock`; `LiveRekordboxDB` is wrapped from `database.py`, which imports it anyway.

## Review

_(empty — fill at `review_`)_

## Implementation Log

- 2026-12-24 — built. Guard run against the old name list: 15 findings, 14 of them in `LiveRekordboxDB` (track add, metadata edit, all playlist writers) — safe only as long as everyone went through the facade. After: 0.
- Gate conditions: (1) prefixes checked against every public method of the three classes, `attach_import_anlz` stays outside on purpose (locks only its row write); (2) harness exists since 2026-12-17 (`tests/test_db_lock_concurrency.py`, race forced, not timed); (3) `RekordboxXMLDB` wrapped; (4) Option B = user, 2026-05-29.
- Guard: `tests/test_master_db_lock_guard.py`. Write list compared with the installed rbox, so an rbox bump with a new writer fails until it is listed. Negative cases: lock released before the write, one unlocked caller of a helper, helper handed to a pool, raw rbox handle.
- Limit: sees calls by name. A writer built from strings or raw SQL on `master.db` is not seen (none exists).

---

## Decision / Outcome

_(empty — fill at `archived/`)_

## Links

- Code: `app/database.py:22` (`_db_write_lock`), `app/database.py:25-40` (`db_lock()` — 0 callsites, multi-step helper), `app/database.py:43-53` (`_serialised`), `app/database.py:1076-1086` (`setattr` wrap loop — 21 names, the artefact that drifts), `app/database.py:728-743` (`ensure_standalone_master_db` — unwrapped `RekordboxDB` mutator, gap 1).
- Gap 2 — facade bypass: `app/main.py:949` (`_require_live_db()`), `app/main.py:975,986,1002` (mytag routes), `app/live_database.py:925,937,949` (`create_mytag`/`delete_mytag`/`set_track_mytags` — `LiveRekordboxDB` writers, unwrapped). `app/live_database.py:21,35` (per-thread `rbox.MasterDb` — race root cause).
- `app/anlz_safe.py:1-40` (read-only ProcessPool — no write to serialise).
- Adjacent bug (separate task): `app/main.py:1011,1014` call `db.save_track_cues`/`db.save_track_beatgrid` — methods absent from `RekordboxDB` facade (no `__getattr__`) → runtime `AttributeError`.
- Rules: `.claude/rules/coding-rules.md` "Backend concurrency".
- Related research: `security-api-auth-hardening` (archived 2026-05-17, carved this out), `metadata-name-fixer` (Constraints surface, 2026-05-15).
