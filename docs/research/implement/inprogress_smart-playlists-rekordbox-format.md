---
slug: smart-playlists-rekordbox-format
title: Smart playlists stored exactly like Rekordbox — SmartList in master.db, static on the USB stick
owner: tb
created: 2026-12-02
last_updated: 2026-12-29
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
- 2026-12-02 — `research/exploring_` — explore phase 1 done (tiered codebase+web+synthesis × 11 OQs; PR #115 dump re-analysed, 3 probes on stubs)
- 2026-12-02 — `research/evaluated_` — research verified (5 deepened Findings incl. Rekordbox binary + own XML exports; adversarial 8 concerns; citation FAIL 1/73 → superseded → PASS; verifier PASS), Options A–D, Recommendation = C
- 2026-12-02 — `implement/draftplan_` — planning started (Option C; relative links fixed for the new folder)
- 2026-12-12 — `implement/review_` — plan written (P: 9 steps + goal coverage + 5 gate decisions; T: 13 threats; M; B: evaluator measured on 5 042 / 50 000 synthetic tracks; X: T1–T56; Q: 11 tasks), Plan-Reviewer pass next
- 2026-12-12 — `implement/rework_` — Plan-Reviewer round 1 REWORK: open questions (gate decisions 1 + 2), migration rollback, task queue, risk mitigations, rollback path — 8 reasons in `## Review`
- 2026-12-12 — `implement/review_` — rework round 1 applied (8 reasons + 2 consistency fixes: stick attribute in Scope, perf-row citation), Plan-Reviewer round 2 next
- 2026-12-15 — `implement/approvalgate_` — plan reviewed (P+T+M+B+X+V; Plan-Reviewer round 2 PASS 2026-12-12) + mockup/summary ready (K run explicitly: UI wireframe, 5 screens, rendered headless + fact-checked vs Findings, 1 fix — Sync-Manager file sits on the stick), awaiting approval
- 2026-12-17 — `implement/approvalgate_` — PR #140 review round 1 (3 major, all fixed — `## Review`): owner checks get a sandbox (Step 8.0, Task 12, TM14) + real time (≈ 2–3 h); `AutomaticUpdate` = Rekordbox's "Update automatically" box, kept as data (Findings 2026-12-17, Steps 1 / 4b / 5 / 7 / 8b, TM15, T1 / T4 / T7 fixtures); Approval Summary risks + mockup `Id="0"`; still awaiting approval
- 2026-12-17 — `implement/approvalgate_` — cross-doc fix from `own-rekordbox-db-layer` PR #142 review round 1: own layer's backend switch is tri-state (stored `auto`, flip in code) → Step 3 own path keys on the resolved backend `active_backend()`, not the stored setting; no other change; still awaiting approval
- 2026-12-26 — `implement/accepted_` — approved by user (answer "/approve" to `smart-playlists-wie-rekordbox` on the overview page)
- 2026-12-26 — `implement/inprogress_` — build started: Task 1 on `feat/smart-list-rules`
- 2026-12-26 — `implement/inprogress_` — Task 1 merged (PR #177); Task 2 on `feat/smart-list-evaluator`
- 2026-12-29 — `implement/inprogress_` — Task 12 (owner sandbox helper) merged (PR #185)
- 2026-12-29 — `implement/inprogress_` — Task 2 (one evaluator) merged (PR #199); Task 9 (frontend rule model) on `feat/smart-list-model-js`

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
- **Active research:** [exploring_soundcloud-collection-sync](../research/exploring_soundcloud-collection-sync.md) reads RB smart lists for genre routing, writing rules = its non-goal (`:74`) → neighbour, no conflict. `own-rekordbox-db-layer` (`evaluated_`, branch `docs/research-own-rekordbox-db-layer` only) lists "no smart-list update" as rbox gap (6) + goal G3 → **dependency for the update path, not redundant** (it builds the layer, this doc the feature). [inprogress_library-artist-hub](inprogress_library-artist-hub.md) waves 4–5: rbox playlist create = USN +2, `masterPlaylists6.xml` ids hex, XML update skipped when file missing (`:271`, `:274`, `:294`) → reuse as facts. [inprogress_usb-onelibrary-track-limit](inprogress_usb-onelibrary-track-limit.md) → same USB writer, neighbour.
- **Registry:** `rbox-upgrade` (idea) → touches the same read path (see OQ8).
- **Neighbour:** [approvalgate_metadata-genre-normalization](approvalgate_metadata-genre-normalization.md) — genre rewrites change which tracks genre rules match; same case-sensitivity question (`:72`) as OQ9 → no conflict, cross-link.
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

Method: real-library facts come from the PR #115 rbox dump of the library copy (38 lists, 72 conditions, 5042 tracks; scratch files, not in repo — `master.db` itself is permission-blocked for agents) re-analysed 2026-12-02; probes ran on in-memory stubs (no `master.db`). Upstream code cited at pinned tags/commits; GPL code read for facts only.

### 2026-12-02 — OQ1: how Rekordbox stores an intelligent list in master.db
- **Codebase:** loader keeps raw XML per attribute-4 row (`app/live_database.py:545-570`); XML shape in `tests/test_rekordbox_smart_list_rules.py:63-74`. Dump: root always `NODE` with `Id`, `LogicalOperator`, `AutomaticUpdate`; children only `CONDITION` with `PropertyName Operator ValueUnit ValueLeft ValueRight` (72/72). LogicalOperator `1` + AutomaticUpdate `0` on 38/38. `Id` = playlist ID as **signed int32** on 38/38 (20 as-is, 18 = ID − 2³²). 0 `djmdSongPlaylist` rows on all 38. In use: myTag 22, genre 21, rating 13, bpm 8, artist 5, grouping 2, duration 1. Values: BPM ×100 (`14900`), ValueUnit `0` on bpm only; rating stars `0`–`5` or `""`; grouping = colour id; myTag = tag id as signed int32 (5 negative); unused ValueRight = `0` on bpm + numeric rating, `""` elsewhere.
- **Web:** operators 1–11, LogicalOperator 1 all / 2 any, 23 property names + valid operators per property — [pyrekordbox smartlist.py#L29-L126](https://github.com/dylanljones/pyrekordbox/blob/50b4604d98dfd52740aa9e76d80c3a32dfa451ba/pyrekordbox/masterdb/smartlist.py#L29-L126). Rekordbox 7.2.18 manual p. 58–59: same 11 operators, "Match all / any", "Edit the Intelligent Playlist" — [manual](https://cdn.rekordbox.com/files/20260807093645/rekordbox7.2.18_manual_EN.pdf). Real date rule `stockDate` Operator `6` ValueUnit `month` — [pyrekordbox #131](https://github.com/dylanljones/pyrekordbox/issues/131); AutomaticUpdate "seems to always be 0", contents "filled at runtime" — [discussion #110](https://github.com/dylanljones/pyrekordbox/discussions/110). rbox writes `Id` as int32 — [smart_list.rs#L28-L30](https://github.com/dylanljones/rbox/blob/v0.3.2/crates/rbox-masterdb/src/smart_list.rs#L28-L30); pyrekordbox writes ID − 2³² for every ID — [smartlist.py#L197-L199](https://github.com/dylanljones/pyrekordbox/blob/50b4604d98dfd52740aa9e76d80c3a32dfa451ba/pyrekordbox/masterdb/smartlist.py#L197-L199), [#L262-L266](https://github.com/dylanljones/pyrekordbox/blob/50b4604d98dfd52740aa9e76d80c3a32dfa451ba/pyrekordbox/masterdb/smartlist.py#L262-L266).
- **Synthesis:** grammar pinned by real data for 7 properties + stockDate; Rekordbox = rbox's int32 `Id`, not pyrekordbox's. Other 15 names community-sourced; libraries disagree on `fileName`/`filename`, `mixName`/`mix_name`, `myTag`/`mytag` ([smart_list.rs#L199-L210](https://github.com/dylanljones/rbox/blob/v0.3.2/crates/rbox-masterdb/src/smart_list.rs#L199-L210)) — data proves `myTag` → pyrekordbox spelling wins where tested.
- **Confidence:** high (7 used properties, `Id`, codes); medium (unused property names).

### 2026-12-02 — OQ2: masterPlaylists6.xml
- **Codebase:** library copy's file (Rekordbox 7.2.10): 384 `NODE Id(hex) ParentId Attribute Timestamp Lib_Type CheckType`, no names, no rules. All 333 db playlists present, Attribute equal on 333/333 (221×0, 74×1, 38×4); 51 extra stale nodes. Missing XML → rbox skips the update and Rekordbox drops the playlists on restart (`app/main.py:1820-1826`); rbox wrote hex ids on create (`docs/research/implement/inprogress_library-artist-hub.md:294`).
- **Web:** rbox 0.1.7 `insert_playlist` adds a node with the row's `attribute` — [database.rs#L2818-L2833](https://github.com/dylanljones/rbox/blob/v0.1.7/rbox/src/masterdb/database.rs#L2818-L2833); `delete_playlist` removes it — [#L3140-L3157](https://github.com/dylanljones/rbox/blob/v0.1.7/rbox/src/masterdb/database.rs#L3140-L3157). pyrekordbox same — [database.py#L1206-L1208](https://github.com/dylanljones/pyrekordbox/blob/50b4604d98dfd52740aa9e76d80c3a32dfa451ba/pyrekordbox/masterdb/database.py#L1206-L1208).
- **Synthesis:** XML = tree mirror only, rules live in `master.db` alone. A new smart list needs a node `Attribute="4"`; rbox's create path writes it when the file sits beside the db.
- **Confidence:** high.

### 2026-12-02 — OQ3: intelligent lists in rekordbox.xml
- **Codebase:** app XML mode writes `NODE Type="4"` + own `<SmartList LogicalOperator="all" AutomaticUpdate="1"><CONDITION Field="8" …/>` + a TRACK snapshot (`app/database.py:910-951`); probe 2026-12-02 (temp library): written + reloaded in-app OK. USB rekordbox.xml from XML source copies `Type="4"` + TRACKs, no rules (`app/usb_manager.py:2377-2389`).
- **Web:** official format list: NODE `Type` "0" (FOLDER) or "1" (PLAYLIST), `Entries`, `KeyType`, TRACK `Key` — no smart type, no rule element ([xml_format_list.pdf](https://cdn.rekordbox.com/files/20200410160904/xml_format_list.pdf)). Manual p. 253: XML export holds "all playlist information … and all track information in these playlists".
- **Synthesis:** rekordbox.xml cannot carry rules; an intelligent list can only appear as Type `1` with its tracks (inferred, no Rekordbox sample found). App Type `4` = non-spec extension: fine inside the app, undefined for a Rekordbox import.
- **Confidence:** high (spec); medium (Rekordbox's real export — owner check optional).

### 2026-12-02 — OQ4: what Rekordbox writes to a USB stick
- **Codebase:** app OneLibrary writer turns every non-folder into `create_playlist` + `create_playlist_content` links (`app/usb_one_library.py:2012-2063`); export.pdb rows built from those, folder flag only (`:1683-1704`). In-repo rbxport notes: `playlists3.sync` node `Attribute (0 pl/1 folder/4 smart)` (`docs/reference/rbxport/export.md:322`).
- **Web:** export.pdb playlist tree row = parent_id, sort_order, id, raw_is_folder, name; tracks only via entry rows — [Deep Symmetry](https://djl-analysis.deepsymmetry.org/rekordbox-export-analysis/exports.html). OneLibrary `playlist` = playlist_id, sequenceNo, name, image_id, attribute, playlist_id_parent — no rule column — [pyrekordbox onelibrary/models.py#L773-L791](https://github.com/dylanljones/pyrekordbox/blob/50b4604d98dfd52740aa9e76d80c3a32dfa451ba/pyrekordbox/onelibrary/models.py#L773-L791). Sync record: `Attribute` "4 for an intelligent playlist", `Timestamp` = library entries' last change, observed on Rekordbox 7.2.14 — [rbxport usb-export-db.md#L904-L940](https://github.com/chrisle/rbxport/blob/243aa6bd1b1ae8efc9666aeacc52662b6e2c5f13/docs/reference/usb-export-db.md#L904-L940). Manual p. 50: synced playlists exported "in the latest status". Forum reply (page 403, search snippet only): an exported intelligent playlist is no longer intelligent, created as a regular playlist — [Pioneer forum](https://forums.pioneerdj.com/hc/es/community/posts/9974455744921/comments/9981789996697).
- **Synthesis:** on the stick an intelligent list = plain playlist + explicit entries, frozen at export. Its origin lives only in Rekordbox's Sync Manager file (`Attribute="4"`), used to re-export the current matches on the next sync. Players never see rules. Confirms the user's note.
- **Confidence:** high (format); medium (`exportLibrary.db` `playlist.attribute` value Rekordbox writes for such a list — unobserved).

### 2026-12-02 — OQ5: where the app diverges from Rekordbox today
- **Codebase:** (1) two rule formats + two engines: app codes (`app/smart_playlist_engine.py:13-64`) vs Rekordbox codes (`app/live_database.py:887-1052`). (2) live app list = Type-1 rbox playlist + RAM overlay (`app/database.py:1304-1323`), empty normal playlist after restart (`docs/features/library.toml:109`). (3) RB list cannot open in the editor: tree node = raw row with `smart_list` string (`app/live_database.py:789`), editor reads `node.SmartList` (`frontend/src/components/PlaylistBrowser.jsx:993-1000`); save → 409 (`app/main.py:3701-3704`). (4) duplicating an RB list → app list with `{}` = whole library (`PlaylistBrowser.jsx:451-459`). (5) probe: USB source = `LiveLibrarySource` on the live backend (`app/library_source.py:149-164`, `:225-229`) → app list `track_ids []`, RB list = evaluated ids → app lists reach the stick empty. (6) live rekordbox.xml export uses rbox `get_playlist_contents` (`app/usb_manager.py:2172-2191`), which joins `djmdSongPlaylist` ([djmd_playlist.rs#L289-L298](https://github.com/dylanljones/rbox/blob/v0.1.7/rbox/src/masterdb/models/djmd_playlist.rs#L289-L298)) → RB lists exported empty; only smart lists selected → "No tracks found" abort (`app/usb_manager.py:1953-1974`). (7) sync diff counts 0 members for smart lists (`:1469-1477`). (8) XML mode: app codes + non-spec Type 4 (OQ3); rating read raw 0–255 (`app/database.py:302`).
- **Web:** —
- **Synthesis:** 8 divergences, one root: an own rule format stored in RAM instead of Rekordbox's row. G1 alone fixes (2), (5) and half of (3).
- **Confidence:** high (code + probe).

### 2026-12-02 — OQ6: editor ↔ Rekordbox mapping
- **Codebase:** editor fields/operators/units `frontend/src/components/SmartPlaylistEditor.jsx:6-50`, root flags `:82-86`; engine fields `app/smart_playlist_engine.py:48-64`.

  | Editor field (id) | Rekordbox `PropertyName` | Operators | Value |
  |---|---|---|---|
  | Title 1 / Artist 2 / Album 3 / Genre 4 / Comment 5 / Key 12 / Label 15 | `name` / `artist` / `album` / `genre` / `comments` / `key` / `label` | text | text |
  | Play Count 6 / Year 9 / Duration 13 | `counter` / `year` / `duration` | number | int (duration s) |
  | Rating 7 | `rating` | number | stars `0`–`5`, `""` = none |
  | BPM 8 | `bpm` | number | BPM × 100, ValueUnit `0` |
  | Date Added 10 | `stockDate` | date | `YYYY-MM-DD`, or N + `day`/`month` |
  | Colour 14 (engine only) | `grouping` | `1`, `2` | colour id |
  | Bitrate 11 | — none | — | — |
  | — (missing) | `myTag` | `8`, `9` | tag id, signed int32 |
  | — (missing) | `remixedBy`, `producer`, `albumArtist`, `originalArtist`, `dateCreated`, `dateReleased`, `fileName`, `mixName` | per pyrekordbox | — |

  Operators: text app `1/2/5/6/7/8` → RB `1/2/8/9/10/11`; number app `1/2/3/4/0` → RB `1/2/3/4/5`; date app `3` "within last" → `6`, `4` "older than" → `7`, app `0` (relative N–M units ago) → no twin (RB `5` = absolute dates); RB date `1`–`5` (absolute) missing in editor. Units: days → `day`, months → `month`, weeks → no twin. LogicalOperator `all/any` → `1/2`; AutomaticUpdate app `"1"` → RB `"0"`.
- **Web:** valid operators + column per property — [smartlist.py#L101-L153](https://github.com/dylanljones/pyrekordbox/blob/50b4604d98dfd52740aa9e76d80c3a32dfa451ba/pyrekordbox/masterdb/smartlist.py#L101-L153); manual p. 58: "is in the last … days or months".
- **Synthesis:** 23 of 38 user lists use `myTag` or `grouping` → not editable with today's editor. App-only: Bitrate, weeks, relative date range. 1 list cites a My Tag that no longer exists (id 945515545) → editor must keep unknown ids.
- **Confidence:** high (used properties); medium (unused names).

### 2026-12-02 — OQ7: create path with rbox 0.1.7
- **Codebase:** stub `create_playlist_node(name, attribute: int, parent_id, seq, image_path, smart_list)` (`.venv/Lib/site-packages/rbox/_rbox.pyi:2361-2371`); facade today calls `create_playlist` (Type 1) + overlay (`app/database.py:1311-1322`); live create maps the returned row (`app/live_database.py:1755-1770`).
- **Web:** rbox 0.1.7 `create_playlist_node` → `insert_playlist` — [database.rs#L2871-L2889](https://github.com/dylanljones/rbox/blob/v0.1.7/rbox/src/masterdb/database.rs#L2871-L2889); insert draws a random unused ID + UUID v4, USN +2 (+1 when siblings shift), stores `smart_list` verbatim — [djmd_playlist.rs#L601-L632](https://github.com/dylanljones/rbox/blob/v0.1.7/rbox/src/masterdb/models/djmd_playlist.rs#L601-L632); XML node from the row (OQ2). pyrekordbox sets the XML `Id` from the new ID before inserting — [database.py#L1127-L1134](https://github.com/dylanljones/pyrekordbox/blob/50b4604d98dfd52740aa9e76d80c3a32dfa451ba/pyrekordbox/masterdb/database.py#L1127-L1134).
- **Synthesis:** yes for row + XML node + USN. No for `Id`: rbox picks the ID inside the insert, the XML goes in before → `Id` cannot equal the new ID (Rekordbox: 38/38 equal). Whether Rekordbox reads `Id` is unknown; pyrekordbox's own `Id` already differs from Rekordbox's for its 28-bit IDs with no bug report (weak hint it is ignored) → owner check on a copy before default-on.
- **Confidence:** high (code); low (Rekordbox's use of `Id`).

### 2026-12-02 — OQ8: update path
- **Codebase:** stub playlist writers = insert / create / rename / move / delete only, no update (`_rbox.pyi:2357-2403`); app USB profiles store playlist ids (`app/usb_manager.py:1646`); `own-rekordbox-db-layer` lists "no smart-list update" as gap (6), plans it in phase P4 (branch doc, OQ2 + OQ11).
- **Web:** rbox 0.1.7 has a model-level playlist update incl. `smart_list` + USN — [djmd_playlist.rs#L110-L144](https://github.com/dylanljones/rbox/blob/v0.1.7/rbox/src/masterdb/models/djmd_playlist.rs#L110-L144) — but no `MasterDb` method exposes it; 0.3.2 the same. 0.3.2 `get_playlist_contents` evaluates smart lists — [database.rs#L3139-L3154](https://github.com/dylanljones/rbox/blob/v0.3.2/crates/rbox-masterdb/src/database.rs#L3139-L3154) — via serde name `mytag` (real data: `myTag`), prints every condition to stdout, compares `=` case-sensitive — [smart_list.rs#L199-L210, #L437, #L554](https://github.com/dylanljones/rbox/blob/v0.3.2/crates/rbox-masterdb/src/smart_list.rs#L199-L210).
- **Synthesis:** (A) delete + recreate via rbox works today: same parent + seq, new ID + UUID, XML node replaced, USN +3; loses the Sync-Manager tick on sticks and any stored ID (app USB profiles → remap). (B) own layer: in-place UPDATE, ID + `Id` right — waits on `own-rekordbox-db-layer` + its `sqlcipher3` decision. (C) pyrekordbox ≥ 0.4: ORM edit — same dependency churn as that doc's Option B. (D) rbox 0.3.x: no update, and its reader would fail on `myTag` lists → no.
- **Confidence:** high.

### 2026-12-02 — OQ9: evaluator semantics vs Rekordbox
- **Codebase:** `is` compares casefolded (`app/live_database.py:1002-1004`); empty number = 0 (`:1037-1040`); units day 1 / week 7 / month 30 / year 365 days (`:974`). Re-run on the dump with today's code: 31/38 lists equal pyrekordbox 0.4.4; all 7 differences are Operator `1`: case (Mischluft 25 vs 8, klangkuenstler 15 vs 7, Hard Techno 322 vs 312, Trance 291 vs 290, No Schranz 192 vs 182) and empty value (noo rating 3385 vs 14, Kein Genre 2579 vs 2563). Registry records 38/38 vs an independent evaluator (`docs/features/library.toml:109`).
- **Web:** pyrekordbox: SQL `==`, `""` → None — [smartlist.py#L225-L228, #L327-L328](https://github.com/dylanljones/pyrekordbox/blob/50b4604d98dfd52740aa9e76d80c3a32dfa451ba/pyrekordbox/masterdb/smartlist.py#L225-L228); months via relativedelta (`#L350-L352`). rbox: `= '…'`, calendar months — [smart_list.rs#L437, #L510-L517](https://github.com/dylanljones/rbox/blob/v0.3.2/crates/rbox-masterdb/src/smart_list.rs#L510-L517). Manual: `=` lists files that "fully match" (case not stated).
- **Synthesis:** neither library is Rekordbox. Two points decide 7/38 snapshot counts (case, empty) → only Rekordbox's own counts settle them: owner reads 3 numbers in Rekordbox (Mischluft, noo rating, Kein Genre). Month = 30 days drifts from calendar months → align.
- **Confidence:** medium (owner numbers pending).

### 2026-12-02 — OQ10: XML (standalone) mode
- **Codebase:** XML-mode create / update / evaluate (`app/database.py:750-784`) + save (`:910-951`) use app codes; reload path parses `Field` (`:395-403`); rating raw 0–255 (`:302`); XML-mode USB source = saved TRACK snapshot (`app/library_source.py:89-102`).
- **Web:** spec Type 0/1 only (OQ3); Rekordbox reads an XML through its "rekordbox xml" tree (manual p. 82).
- **Synthesis:** keep rules inside the app's own library XML (no Rekordbox twin exists there), but in Rekordbox grammar (`PropertyName`, numeric codes, stars) under the existing `<SmartList>` wrapper, plus the TRACK snapshot so spec readers still see tracks; every XML written for other software (stick rekordbox.xml) gets Type `1`. Old `Field` lists converted on load.
- **Confidence:** medium (how Rekordbox treats Type 4 on import is unknown).

### 2026-12-02 — OQ11: write guards
- **Codebase:** facade smart create/update under `db_lock` (`app/database.py:1732-1733`); Rekordbox-running guard on create (`app/main.py:3681`), missing on update (`:3695-3705`); XML-present check only for artist projections (`app/main.py:1820-1826`); backup set db + wal + XML exists (`app/phrase_db_writer.py:133-148`, restore `:198`).
- **Web:** rbox refuses writes while Rekordbox runs (`assert_write_mode`, [database.rs#L2818-L2821](https://github.com/dylanljones/rbox/blob/v0.1.7/rbox/src/masterdb/database.rs#L2818-L2821)).
- **Synthesis:** every smart-list write: `db_lock` (have), Rekordbox closed (add on update + replace), `masterPlaylists6.xml` present (add), backup set before the first write of a session (reuse helper), XML-escaped values (ElementTree). Delete + recreate must sit in one lock hold.
- **Confidence:** high.

Phase 2 (deepen, 2026-12-02): targets the medium / low points above. Local evidence = read-only reads on the owner PC (installed Rekordbox binaries, Rekordbox-written `rekordbox.xml` exports outside the repo); scan scripts in scratch, not in repo; only structure + counts recorded.

### 2026-12-02 — OQ1 + OQ6 deepened: property names from Rekordbox's own binary (supersedes OQ1 + OQ6 "medium (unused property names)")
- **Codebase:** byte scan of installed `rekordbox.exe` 7.2.10 (library version; bytes 56534352–56534936) and 7.2.20 (bytes 60355360–60355944, XML tag names 60358952–60359120): one table, UI label → `PropertyName`, identical in both. Text: Track Title `name`, Artist `artist`, Album `album`, Genre `genre`, Album artist `albumArtist`, Comments `comments`, Composer `producer`, Mix name `mixName`, Remixer `remixedBy`, Label `label`, Key `key`, Original artist `originalArtist`, File name `fileName`. Number: BPM `bpm`, Time `duration`, Year `year`, DJ play count `counter`, Rating `rating`. Date: Release Date `dateReleased`, Date Added `stockDate`, Date Created `dateCreated`. Plus My Tag `myTag`, Color `grouping`; units `day` / `month`. Bitrate only in the browser column list, not in the smart table. Editor widgets named beside it: min + sec fields (Time), star picker, genre list, My Tag picker. Library folder `smartlist.xml` = Rekordbox-3-era file, empty `<PLAYLISTS/>` → rules not kept there. Live evaluator knows 18/23 (`app/live_database.py:952-973`): missing `albumArtist`, `originalArtist`, `mixName`, `dateReleased`, `dateCreated`; loader has `Subtitle` (= mix name) but no album artist / original artist / release date / created date (`app/live_database.py:277-310`).
- **Web:** pyrekordbox's 23 names = the binary's — [smartlist.py#L48-L71](https://github.com/dylanljones/pyrekordbox/blob/50b4604d98dfd52740aa9e76d80c3a32dfa451ba/pyrekordbox/masterdb/smartlist.py#L48-L71); rbox serde names differ (OQ1).
- **Synthesis:** all 23 names primary-sourced. Non-obvious pairs: Composer → `producer`, Color → `grouping`, Time → `duration`, DJ play count → `counter`, Date Added → `stockDate`. Editor shows Rekordbox's labels; evaluator + loader add the 5 missing properties.
- **Confidence:** high.

### 2026-12-02 — OQ3 + OQ9 deepened: Rekordbox's own rekordbox.xml exports (supersedes OQ3 "medium (Rekordbox's real export)" + OQ9 "owner numbers pending")
- **Codebase:** 10 `DJ_PLAYLISTS` files on the owner PC; 8 carry Rekordbox's own header (double-quoted declaration, CRLF + blank line; Rekordbox 7.2.3 / 7.2.10, 2025-11 → 2026-02), 2 are tool-written (single quotes / LF without blank line) → excluded. All 10: NODE `Type` only `0` / `1`, no `SmartList`, no non-spec child. Lists named like today's intelligent lists (Mischluft, noo rating, ★ … ★★★★★, 2× "Untitled Intelligent List") = Type `1` + `Entries` + TRACK keys. Today's rules of the non-My-Tag lists, run on each export's COLLECTION, vs Rekordbox's snapshot (set-equal, not just count): Mischluft 13 = case-insensitive `is` (exact case: 1) in 3 native exports; noo rating 2090 = `rating ""` as 0 stars AND duration > 120 s strict (≥ → 2096); Service 81 = `grouping 8` = Purple `0x660099`; Bad Quality 133 / 138 = `grouping 4` = Yellow `0xFFFF00`; FunkTribu 9 equal either way.
- **Web:** spec has Type 0 / 1 only (OQ3).
- **Synthesis:** Rekordbox exports an intelligent list to rekordbox.xml as a static Type `1` playlist, snapshot at export. Rekordbox semantics: `is` case-insensitive, empty rating = unrated = 0, `>` strict, colour ids 1–8 = Pink … Purple. App evaluator = Rekordbox on every tested point (`app/live_database.py:1002-1004`, `:1037-1040`); pyrekordbox's 7/38 deltas are pyrekordbox bugs. Still open: `genre ""` NULL vs `""` (Kein Genre; XML shows both as `""`), month arithmetic (no list uses a date rule). Assumes rules unchanged since export — set equality on 6 lists makes chance implausible.
- **Confidence:** high.

### 2026-12-02 — OQ4 (supersedes 2026-12-02 OQ4 following citation failure)
- **Codebase:** as OQ4 above (`app/usb_one_library.py:2012-2063`, `:1683-1704`; `docs/reference/rbxport/export.md:322`).
- **Web:** export.pdb playlist row = parent_id, sort_order, id, raw_is_folder, name (+ unexplained `unknown` at bytes 04–07); tracks only via entry rows — [Deep Symmetry](https://djl-analysis.deepsymmetry.org/rekordbox-export-analysis/exports.html). OneLibrary `playlist` has no rule column — [models.py#L773-L791](https://github.com/dylanljones/pyrekordbox/blob/50b4604d98dfd52740aa9e76d80c3a32dfa451ba/pyrekordbox/onelibrary/models.py#L773-L791). Sync record `Attribute` 4 = intelligent, node `Id` = playlist ID in hex — [rbxport#L904-L940](https://github.com/chrisle/rbxport/blob/243aa6bd1b1ae8efc9666aeacc52662b6e2c5f13/docs/reference/usb-export-db.md#L904-L940). Manual p. 50: synced playlists go to the device "in the latest status". Forum snippet dropped (HTTP 403, unverifiable); no official Pioneer statement found (web search 2026-12-02).
- **Synthesis:** unchanged — stick holds a plain playlist + explicit entries, frozen at export; origin only in the Sync Manager record (`Attribute="4"`, keyed by playlist ID), refreshed by the next sync. Same pattern as Rekordbox's XML export (OQ3 deepened).
- **Confidence:** high (no rules on stick); medium (`exportLibrary.db` `playlist.attribute` value Rekordbox writes for such a list).

### 2026-12-02 — OQ7 + OQ8 deepened: ID choice + own-layer state
- **Codebase:** `NewDjmdPlaylist` = name, attribute, seq, parent_id, image_path, smart_list — no `id` (`.venv/Lib/site-packages/rbox/_rbox.pyi:1397-1411`) → the caller cannot pick the ID; every rbox create (also delete + recreate) writes the rule XML before its ID exists. `own-rekordbox-db-layer` moved on its branch to `implement/rework_` (Plan-Reviewer round 1 REWORK, 9 reasons — `rework_own-rekordbox-db-layer.md:30` on `origin/docs/research-own-rekordbox-db-layer`); its Step 12 = `update_smart_list(playlist_id, smart_list_xml)` (`:354`), task T12 after T10 = backend switch + owner acceptance (`:639-641`), new dependency `sqlcipher3` = user decision D1 (`:336`); Scope-Out names "smart-list editor" as follow-up (`:322`).
- **Web:** rbox 0.1.7 ID = random unused draw inside insert (`generate_id`, [djmd_playlist.rs#L415-L427](https://github.com/dylanljones/rbox/blob/v0.1.7/rbox/src/masterdb/models/djmd_playlist.rs#L415-L427)).
- **Synthesis:** `Id` ≠ ID is inherent to the rbox path → owner check gates it. In-place update (B) = after ≥ 10 PRs of the other doc + its gate decisions → interim path needed if editing is to ship soon.
- **Confidence:** high.

### 2026-12-02 — OQ5 + OQ10 deepened: XML-mode stick path
- **Codebase:** XML-mode stick source reads `playlists_tracks` (`app/library_source.py:89-102`), which `get_playlist_tracks` returns as-is (`app/database.py:419-420`); a new smart list starts `[]` (`:765`), a loaded one = TRACK snapshot of the last save (`:401-402`), edits never refresh it (`:769-775`).
- **Web:** —
- **Synthesis:** divergence (9): XML-mode smart lists reach the stick empty (new) or stale (edited). G4 needs evaluation at export time in both modes.
- **Confidence:** high.

### 2026-12-17 — OQ1 + OQ6 deepened: `AutomaticUpdate` = the dialog's "Update automatically" box (supersedes OQ1 "AutomaticUpdate `0` on 38/38" read as a constant, OQ6 "AutomaticUpdate app `"1"` → RB `"0"`" as a fixed write, and the widget list of "OQ1 + OQ6 deepened")
- **Codebase:** byte scan (PR #140 review, read-only) of installed `rekordbox.exe` 7.3.0 (current; folder dated 2026-12-05, 7.2.x gone): intelligent-playlist dialog cluster = `p4023_checkbox.png` (byte 61531680), `updateToggleButton`, `List Name`, `listNameEditor`, `Match the following condition:`, `all of the` / `any of the`, `following conditions:`, `Condition`, **`Update automatically`** (61531952), `AutoUpdate`, `p4024_checked.png` (61531992); the 23-property table follows at 61532024; rule-XML names `PropertyName` … `CONDITION`, `LogicalOperator`, **`AutomaticUpdate`**, `NODE` at 61534872–61535024. 6.8.4: same widgets (`Update automatically` 32514792), `AutomaticUpdate` 32518664. "OQ1 + OQ6 deepened" listed the dialog's value widgets, not this box. Data: `0` on 38/38 (dump) → box unticked on every user list; `1` never observed. App today: editor sends a constant `AutomaticUpdate: '1'` (`frontend/src/components/SmartPlaylistEditor.jsx:84`, no control), XML mode writes it back (`app/database.py:916`) — refs @ `origin/main` `605c9ac`.
- **Web:** pyrekordbox #110 "seems to always be 0" = observation, no meaning; no Pioneer manual / FAQ text on the box found (web search 2026-12-17).
- **Synthesis:** `AutomaticUpdate` = saved state of the dialog's "Update automatically" box (label, toggle, images and attribute name sit in the same dialog + writer code — inferred, not proven). `0` ≠ frozen list: Rekordbox's own exports of `0` lists equal today's rules on the export's collection (OQ3 + OQ9 deepened). What `1` changes inside Rekordbox + Rekordbox's default for a new list = unknown → owner probe 8b. Plan: value = data — parsed, kept, written back, carried by JSON + editor ("Update automatically" box, Rekordbox's label); `0` only for a new list + converted old app lists (app `1` = constant, no user choice). Evaluation stays live for both values until 8b shows otherwise.
- **Confidence:** high (box exists, value stored per list); low (meaning of `1`, new-list default).

## Adversarial Findings

### 2026-12-02
Adversarial pass run explicitly (no sub-agents): every Finding + Constraint attacked.
- **A1 — Weak assumption, `Id` ignored (OQ7 + "OQ7 + OQ8 deepened", 2026-12-02):** rbox can never write `Id` = ID. If Rekordbox reads `Id` (edit dialog, Cloud Library Sync, Sync Manager), every app-made list misbehaves there. pyrekordbox precedent = silence, not proof. Only an owner check on a sandbox copy settles it.
- **A2 — Failure mode, delete + recreate (OQ8, 2026-12-02):** new ID + UUID per edit → Sync-Manager tick on Rekordbox-made sticks (keyed by ID, OQ4) drops, Cloud Library Sync sees delete + add, app USB profiles keep dead IDs (`app/usb_manager.py:1646`), open UI selection dangles. Crash between delete and create loses the list.
- **A3 — Counter-example risk, semantics (OQ3 + OQ9 deepened):** proof assumes rules unchanged since the Feb 2026 exports; `genre ""` NULL vs `""` and month arithmetic untested; a later Rekordbox may change semantics.
- **A4 — Missing constraint, guard timing (Constraints "Concurrency"):** Rekordbox-running check runs once per request; Rekordbox started mid-write, or `rekordboxAgent` writing while Rekordbox is closed (open observation in `own-rekordbox-db-layer` Step 10), is not covered.
- **A5 — Failure mode, XML mode (OQ10 + "OQ5 + OQ10 deepened"):** stick gets empty / stale lists; Type `4` read back by Rekordbox's "rekordbox xml" tree = undefined; old `Field` rules with Bitrate / weeks have no Rekordbox twin → lossy conversion.
- **A6 — Weak assumption, stick attribute (OQ4 superseding):** value Rekordbox writes to `exportLibrary.db` `playlist.attribute` for an intelligent list unknown; app writes 0. Player effect of 4 unknown; hardware tests deferred.
- **A7 — Dependency betrayal, own layer (OQ8 deepened):** `rework_`, branch-only; T12 after T10 + owner sessions + `sqlcipher3` decision D1. D1 rejected → in-place update never lands → interim path permanent.
- **A8 — Scope risk, editor (OQ6):** 23 properties × per-property operators × 5 encodings (BPM ×100, min:sec, stars, colour id, My Tag int32) = largest UI change; unknown My Tag ids (1 list) must round-trip untouched.

No objection kills the idea; A1 + A7 shape the options, A2–A6 + A8 become plan mitigations or residual risks.

## Citation Quality

### 2026-12-02 — FAIL (1 of 73)
- PASS: OQ1–OQ3, OQ5–OQ11 — all 46 `file:line` refs re-read at `764e71b` (+ `.venv` rbox stub); 26 unique URLs re-fetched at the pinned tag / commit (pyrekordbox `50b4604`, rbox `v0.1.7` + `v0.3.2`, rbxport `243aa6b`) — every line anchor holds; manual pp. 50 / 58 / 59 / 82 / 253 + XML format list re-read; Deep Symmetry page; pyrekordbox #131 (body via `gh`, full XML) + #110.
- FAIL: OQ4 — Pioneer forum comment, HTTP 403, claim unverifiable → OQ4 superseded, forum dropped.
- Gap: OQ8 cited the own-layer doc without `file:line` → added in "OQ7 + OQ8 deepened".

### 2026-12-02 — PASS (re-check after supersede + phase-2 entries)
- Superseding OQ4: 3 URLs + 3 refs re-verified.
- Phase-2 entries: binary offsets re-scanned on both installed versions (same table); export claims re-run per file (set equality per list printed); `app/live_database.py:277-310`, `:952-973`, `:1002-1004`, `:1037-1040`; `app/database.py:401-402`, `:419-420`, `:765`, `:769-775`; `app/library_source.py:89-102`; `_rbox.pyi:1397-1411`; own-layer doc `:30`, `:322`, `:336`, `:354`, `:639-641`; smartlist.py#L48-L71; djmd_playlist.rs#L415-L427 — all PASS.
- Local evidence (binary, exports) is outside the repo → method recorded, rerunnable.

---

> ↓ Stage 2 phase 2 (autonomous; no user gate) — `research-explore` deepens findings, runs Adversarial + Citation verifiers, then the Research-Verifier gates the whole body before Options-Synthesis advances the doc to `evaluated_`.

## Research Verification

### 2026-12-02 — PASS
Research-Verifier pass run explicitly, checked against `## Original Idea` (store like Rekordbox; stick = static; how is it recorded).
- Coverage of Open Questions: OQ1–OQ11 each ≥ 1 Finding; 5 deepened in phase 2 (names, semantics, OQ4 supersede, ID + own layer, XML-mode stick). Idea's 3 asks answered: storage (OQ1, OQ2), stick (OQ4), record of origin (OQ4: only Rekordbox's Sync-Manager file, `Attribute="4"`).
- Internal consistency: OQ9 "owner numbers pending" superseded by Rekordbox's own exports; divergences now 9 (OQ5 + deepened); G1 ← OQ1/2/7, G2 ← OQ6 + names, G3 ← OQ8, G4 ← OQ4/5/9/10, G5 ← OQ1–4. No contradiction left.
- Citation quality: FAIL 1/73 → superseded → PASS.
- Adversarial concerns addressed: A1 → owner check gates default-on; A2 → remap + one lock hold + backup; A4 → re-check before commit; A5 → evaluate at export + Type `1` out + conversion report; A7 → shapes options; A8 → editor split into tasks; A3 + A6 → residual risks (owner-optional checks).
- Owner-only unknowns: `Id` acceptance (A1), `genre ""` NULL count (A3), stick `attribute` (A6).

## Options Considered

### Option A — rbox now, full (edit = delete + recreate, permanent)
- Sketch: one rule model = Rekordbox grammar (G2); live create via rbox `create_playlist_node(attribute=4, smart_list=xml)`; edit (app + Rekordbox lists) = delete + recreate same name / parent / seq in one `db_lock` hold after a backup; one evaluator for both modes; every export path evaluates at export time.
- Pros: all goals now; no new dependency; facts already measured (OQ2, OQ7).
- Cons: identity churn per edit (A2, 2026-12-02); `Id` ≠ ID on every app write (A1, 2026-12-02); no exit to in-place update.
- Effort: L
- Risk: med
- Prior-art match: `inprogress_library-artist-hub` (rbox create / delete + XML facts)

### Option B — wait for the own layer (all writes in place)
- Sketch: keep 409 + RAM overlay; build rule model / editor / export fixes only after `own-rekordbox-db-layer` T6 (playlist writes) + T12 (`update_smart_list`); then create + update in place with correct `Id`.
- Pros: rows identical to Rekordbox's (ID, `Id`, UUID, USN); no churn.
- Cons: G1–G3 wait ≥ 12 PRs + owner sessions + D1 decision (A7, 2026-12-02); restart still empties app lists meanwhile; `Id` question irrelevant only because nothing ships.
- Effort: M here + XL dependency
- Risk: low technical, high schedule
- Prior-art match: `own-rekordbox-db-layer`

### Option C — staged: rbox now behind one store seam, in-place later (recommended)
- Sketch: as A, but all `master.db` smart-list writes go through one seam (`create` / `replace`); `replace` = delete + recreate today, in-place `update_smart_list` once the own layer's T12 is live (setting `rekordbox_db_backend = own`); app references (USB profiles, open selection) remapped on replace; editing a Rekordbox-made list asks once ("gets a new internal ID; re-tick it in Rekordbox's Sync Manager if used there").
- Pros: goals now; churn bounded + removable by a one-line switch later; seam = single test surface.
- Cons: `Id` (A1, 2026-12-02) still gates default-on; churn until own layer (A2); two replace paths to test (A7).
- Effort: L
- Risk: med
- Prior-art match: `own-rekordbox-db-layer` (seam consumer), PR #115 (evaluator)

### Option D — pyrekordbox ≥ 0.4 for updates only
- Sketch: bump pinned pyrekordbox 0.1.7, edit `SmartList` via its ORM.
- Pros: in-place update without waiting.
- Cons: second SQLCipher stack + Schicht-A bump, duplicates the own layer's rejected Option B (A7, 2026-12-02); writes `Id` = ID − 2³² for 28-bit IDs (OQ1) → wrong vs Rekordbox.
- Effort: M
- Risk: high
- Prior-art match: `own-rekordbox-db-layer` (its Option B)

## Recommendation

**Option C.** Rule model, editor, evaluator, export fixes and live create ship on rbox now; edit = replace behind one seam, switched to in-place when `own-rekordbox-db-layer` T12 lands.
Blocks commit: (1) owner check on a sandbox copy — Rekordbox shows, evaluates and edits an rbox-made intelligent list with `Id` ≠ ID across 2 restarts (A1); FAIL → Option B for writes. (2) gate decision — edit = replace (new ID) until the own layer, or Rekordbox-made lists stay read-only until then (A2).
OQ → part: OQ1/2/6 rule model + names; OQ7/8/11 write path + guards; OQ5/9 evaluator + divergences; OQ3/4/10 export + XML mode.

---

> ↓ Stage 3 — `implement/draftplan_`. `research-plan` fills Implementation Plan + Task Queue via 5 agents (Planner, Threat-Modeller, Migration, Perf-Budget, Test-Plan). Reviewer fills Review. On Review PASS, the Mockup+Summary-Agent fills `## Approval Summary` + `## Mockup`, then advances to `approvalgate_`.

## Implementation Plan

Planner pass 2026-12-12 (agent res-smartlists, run explicitly — no sub-agents). Code refs @ `origin/main` `e334cc5` (branch base is older; `app/main.py` moved +222 lines since the Findings were cited).
PR #140 review round 1 (2026-12-17): Step 8.0 owner sandbox + Task 12 + TM14; `automatic_update` kept as data (Steps 1, 4b, 5, 7, 8b; TM15); gate decision 4 time; new refs @ `origin/main` `605c9ac`.

### Scope
- **In:** one rule model in Rekordbox grammar (23 properties, 11 operators, units `day`/`month`, Rekordbox value encodings, `AutomaticUpdate` = "Update automatically" box kept as stored) for live + XML mode; live create = `djmdPlaylist` Attribute 4 + SmartList XML via rbox `create_playlist_node`; edit of app-made **and** Rekordbox-made lists = `replace` behind one store seam (rbox create + delete now; in place via `update_smart_list` once `own-rekordbox-db-layer` T12 is live); one evaluator; every export path evaluates at export time and writes a plain playlist (Type 1; stick attribute 0, or Rekordbox's own value once owner check 8c reads it) — Rekordbox's pattern (OQ3, OQ4); editor with all 23 properties, Rekordbox value widgets, preview before save; XML-mode library files in Rekordbox grammar; write guards (Rekordbox closed, `masterPlaylists6.xml`, backup set); RAM overlay + app field-id engine removed; owner-check sandbox helper `scripts/rb_sandbox.py` (Step 8.0 — Rekordbox runs on a copy or behind a verified full-folder backup, PC offline).
- **Out:** the own `master.db` layer itself (dependency); Sync-Manager emulation on the stick (`playlists3.sync`) — answered as fact (G5); nested AND/OR groups, Bitrate, `week` unit (no Rekordbox twin); CDJ check (hardware phase deferred 2026-11-22); player-side tests of the stick playlist attribute (A6; 8c only copies Rekordbox's value); criteria of app lists made before this change (RAM-only, lost at restart — nothing left to migrate).

#### Goal coverage
| Goal | Steps | Proof (Test Plan) |
|---|---|---|
| G1 live store = Attribute-4 row + SmartList XML + `masterPlaylists6.xml` node, no SongPlaylist rows, survives restart — gaps until own-layer T12: rule `Id="0"` (A1, 8a decides), new ID per edit (A2) | 1, 3, 4a, 8.0, 8a | T1, T4, T15, T25, T50, T59 |
| G2 one rule model = Rekordbox's; every editor field mapped (incl. the "Update automatically" box); app-only items resolved | 1, 2, 7 | T2, T3, T9, T14, T47 |
| G3 Rekordbox-made lists open + save in the editor, Rekordbox's own settings kept (`AutomaticUpdate`, raw rows) | 4a, 4b, 7, 8b | T1, T7, T26, T30, T48, T51 |
| G4 every export path writes today's matches as a plain playlist; next sync refreshes; none empty | 5, 6a, 6b | T38–T46 |
| G5 documented answer "how Rekordbox handles intelligent lists on a stick" | Findings OQ4 + OQ4 superseding entry; Approval Summary | review |

#### Gate decisions (user, at `approvalgate_`)
1. **Edit until the own layer lands** — default: edit = replace (new internal ID, same name / folder / position; USB profiles follow; Rekordbox Sync-Manager tick on Rekordbox-made sticks must be set again; Cloud Library Sync sees delete + add). Alternative: lists last saved by Rekordbox stay read-only until own-layer T12, app-made lists still replace. Discriminator after any restart: SmartList `Id` = the row's signed ID ⇔ last saved by Rekordbox; rows the app writes through rbox carry `Id="0"` (Step 1) — no extra store.
2. **No Rekordbox twin (confirm)** — Bitrate condition, `weeks` unit and relative date range leave the editor; old lists converted (weeks → days × 7), dropped parts named in a report. No alternative keeps the Rekordbox format.
3. **XML-mode library file** — default: smart lists saved as Type 1 + track snapshot + `<SmartList>` rules child (fallback: sidecar file, Step 5). Alternative: keep today's Type 4.
4. **Owner checks 8a / 8b + XML check** — before the two write PRs and the XML-mode PR merge; every session in the Step 8.0 sandbox, PC offline (no internet) the whole session. Default: `scripts/rb_sandbox.py` probes whether Rekordbox follows `APPDATA` / `LOCALAPPDATA` to a copy; if not, it backs up your Rekordbox folder (sha256 manifest, verified), the check runs on it, the script restores and re-verifies it. Alternative: a second Windows account holding only the copy. Time: probe ≈ 30 min once + 3 sessions of 30–60 min (8a, 8b, XML check; own-layer D4 budget) ≈ 2–3 h in total, spread over three merges; optional 8c ≈ 30 min more.
5. **Stick playlist attribute** (A6) — default: copy what Rekordbox itself writes for an exported intelligent list, read off a spare stick in owner check 8c (PC only, no player); until measured, 0 (plain playlist, today's value).

### Step-by-step
1. **Rule model + codec** — new `app/smart_list_rules.py`, stdlib only, no I/O.
   - `PROPERTIES`: 23 names → (Rekordbox label, kind, valid ops). Text ×13 (`name artist album genre albumArtist comments producer mixName remixedBy label key originalArtist fileName`) → 1/2/8/9/10/11; `bpm duration year counter rating` → 1–5; `stockDate dateCreated dateReleased` → 1–7; `myTag` → 8/9; `grouping` → 1/2 (= pyrekordbox `VALID_OPS` = binary table, OQ1 + OQ6 deepened).
   - Dataclasses `SmartCondition(property, operator, unit, left, right, raw)` + `SmartRule(logical 1|2, automatic_update "0"|"1", conditions)`. `automatic_update` = Rekordbox's "Update automatically" box (Findings 2026-12-17): parsed as stored, written back unchanged; `"0"` only for a new list, a converted old app list, or a row without the attribute (every real row has it).
   - `parse(xml)`: refuses `<!DOCTYPE` / `<!ENTITY`, > 64 KiB, > 100 conditions, root ≠ `NODE`/`SmartList`, `AutomaticUpdate` present but ∉ {`0`, `1`} → `SmartListError` (list stays read-only, never rewritten). Unknown `PropertyName` or op invalid for it → kept `raw=True`, serialised back verbatim (A8: unknown My Tag ids, future properties survive an edit).
   - `serialize(rule, list_id)`: hand-written, not ElementTree (its ` />` ≠ Rekordbox's `/>`). Shape of every real row (dump 72/72 + pyrekordbox #131): `<NODE Id="…" LogicalOperator="…" AutomaticUpdate="…">` (rule's `automatic_update`; all 38 real rows `0`) + `<CONDITION PropertyName="…" Operator="…" ValueUnit="…" ValueLeft="…" ValueRight="…"/>`, no declaration. Per-kind defaults as Rekordbox writes them: `bpm` unit `0` + unused right `0`; numeric `rating` unused right `0`; else `""`. Values escaped (`& < > "`). `Id` = signed int32 of `list_id` (`id − 2³²` when ≥ 2³¹), `0` when unknown (rbox create — A1).
   - Codecs: BPM ↔ ×100 int; Time ↔ seconds; rating stars `0`–`5` (0 stars + op 1/2 → `""`, as the user's "noo rating" row); colour id 1–8; My Tag unsigned ↔ signed int32; dates `YYYY-MM-DD`; relative N + `day`/`month`.
   - `to_json` / `from_json`: API shape `{logical, automatic_update, conditions:[{property, operator, unit, left, right, raw}]}` (`from_json(data, automatic_update_default)`: field omitted → the default the route passes — stored value on update, `"0"` on create, Step 4b); validation: property known (or raw, untouched), op valid for property, value format per kind, strings ≤ 1024 chars.
   - `from_app_criteria(dict) → (SmartRule, report)` for old `Field` lists: fields 1–15 → property (OQ6 table); text ops 1/2/5/6/7/8 → 1/2/8/9/10/11; number 1/2/3/4/0 → 1/2/3/4/5; date 3/4 → 6/7; days → `day`, weeks → N × 7 `day`, months → `month`; Bitrate + relative range (date op 0) → dropped, one report line each; XML-mode rating 0–255 → stars (÷ 51); app `AutomaticUpdate` (constant `1`, the old editor has no control for it — `SmartPlaylistEditor.jsx:84`) → `0`.
   - Fixture `tests/fixtures/rekordbox_smart_lists.json` (new folder): the 38 real rule strings, read from `GET /api/playlists/tree` (`smart_list` field) with the backend on the PC-test library copy — no `master.db` read by an agent — + the pyrekordbox #131 sample. Repo is public → text values replaced by neutral placeholders of the same shape (`text-1` …, umlaut / `&` / quote cases kept as synthetic rows); operators, units, numbers, dates, My Tag ids and attribute layout untouched. + synthetic rows with `AutomaticUpdate="1"` (logical `1` and `2`; value never seen in the 38 — a real row from owner probe 8b replaces them, anonymised). Sandbox not reachable for the implementer → fixture starts with the strings already in `tests/test_rekordbox_smart_list_rules.py` + the #131 sample + the synthetic rows; the 38 join when it is (T1 runs on what the fixture holds, never skips).
2. **One evaluator** — `evaluate(rule, tracks, view)` in the same module. Logic = today's `LiveRekordboxDB._check_condition` (`app/live_database.py:976-1052`; semantics Rekordbox-verified, OQ3 + OQ9 deepened: casefold `is`, empty = 0, `>` strict) + 5 missing properties + calendar months (rbox + pyrekordbox both calendar; 30 days drifts, OQ9). `week` / `year` units still read, never written. Track views: live dict (today's keys) and XML dict (rating ÷ 51, `ColorID` int, XML-mode MyTag ids). Live loader (`app/live_database.py:276-311`) adds `AlbumArtist` (album → `album_artist_id` → artist map), `OriginalArtist` (`org_artist_id`), `MixName` (`subtitle`), `ReleaseDate` (`release_date`), `DateCreated` (`date_created`; pyrekordbox maps `created_at` instead — unverified, no user list uses it → residual risk, `## Threat Model`). `_get_smart_playlist_tracks` delegates; `_parse_smart_rules`, `_apply_smart_rules`, `_check_condition`, `SMART_PROPERTIES` removed; old spellings `title`/`comment` stay readable aliases.
3. **Store seam + guards** — new `app/smart_list_store.py`: `create(live, name, parent_id, rule) → node`; `replace(live, pid, rule) → ReplaceResult(new_id, old_id, replaced)`; `edit_mode(live) → "replace" | "in_place"`.
   - Guards in this order, inside the caller's `db_lock` hold (facade wraps both methods, `app/database.py:1727-1755`): (a) Rekordbox closed — re-checked here, right before the write (A4; rbox `assert_write_mode` = second net); (b) `live.playlist_xml_path()` not None, else `SmartListWriteRefused("masterPlaylists6.xml missing — Rekordbox would drop the list on its next start")`; (c) backup set once per session before the first smart-list write: `backup_master_db(path, marker=".smartbak-")` + `prune_backup_sets(…, keep=5)` (`app/phrase_db_writer.py:133`, `:179`).
   - rbox path: create = `create_playlist_node(name, 4, parent, None, None, serialize(rule, 0))`. Replace = read old row (name, parent, seq, image_path; attribute must be 4, else refused) → create new (same name / parent / image, appended) → `delete_playlist(old)` → `move_playlist(new, seq=old_seq)` (seq-value rule `app/live_database.py:1666-1682`). Create before delete → a crash leaves a duplicate, never a loss (A2). Delete / move failure → delete the new row, raise; error names the backup set.
   - own path: resolved backend `own` — `app.rekordbox_backend.active_backend() == "own"` (own-layer Step 9a; never the stored setting, which stays `auto` on most installs) — and the open handle has `update_smart_list` → `update_smart_list(pid, serialize(rule, pid))`; ID kept, `replaced=False`, `Id` = ID.
   - After a replace: `UsbProfileManager.remap_playlist_id(old, new)` (new, `app/usb_manager.py:670-720` area) rewrites `sync_playlists` in every profile (stored ids, `:1646`); count goes to the log.
4. **Live wiring + routes** — two parts, two PRs.
   - **4a live wiring:** `LiveRekordboxDB.create_smart_playlist` / `update_smart_playlist` / `evaluate_smart_playlist` via seam + evaluator; `_playlist_node` (`app/live_database.py:528-571`) adds `SmartRules` = `to_json(parse(smart_list))` for Type 4 (`null` + WARNING on parse error). Facade `create_smart_playlist` / `update_smart_playlist` / `evaluate_smart_playlist` lose the Type-1 + `_smart_overlay` fallback (`app/database.py:1304-1349`); `get_playlist_tracks` loses the overlay branch (`:1227-1234`). Create route converts the old editor's `criteria` (`from_app_criteria`) → real Attribute-4 row. Update route unchanged in 4a: still 409 for every stored smart list — the old editor reads `node.SmartList`, which live nodes never carry, so it would save its default rule over the stored one.
   - **4b routes** (`app/main.py:3834-3881`): create takes `rules` (new) or `criteria` (old shape, converted, report in the response). Update takes `rules` only — `criteria` → 422 "old criteria format" (same clobber reason) — works for app-made **and** Rekordbox-made lists, gains `_reject_while_rekordbox_runs` (missing today), answers `{status, id, old_id, replaced, report}`; unknown pid → 404 (was 409); `SmartListWriteRefused` → 409 + reason. New `POST /api/playlists/smart/preview`. `GET /api/library/status` (`app/main.py:4688`) gains `smart_list_edit`. Pydantic `SmartRulesIn`: 1–100 conditions (Rekordbox's dialog always holds ≥ 1 row), strings ≤ 1024, name 1–255, `automatic_update` `"0"` | `"1"` optional (create: `"0"`; update: omitted → stored value kept, so no client resets Rekordbox's box — TM15). Raw conditions accepted on update only when byte-identical to a raw condition of the stored rule; never on create.
5. **XML (standalone) mode** — `RekordboxXMLDB` (`app/database.py:380-425`, `:750-784`, `:910-951`). Load: Type `4` + `<SmartList>` with `Field` (old app) or `PropertyName`, and Type `1` + `<SmartList>` child (new) → node Type `"4"` + `SmartRules`; old `Field` rules converted (`from_app_criteria`), report logged once per file. Save: `NODE Type="1"` + `Entries` + TRACK snapshot (evaluated at save) + `<SmartList LogicalOperator="…" AutomaticUpdate="…">` child (rule's value; converted old files `0`) with Rekordbox `CONDITION`s → Rekordbox's XML import sees a plain playlist (its own export does the same, OQ3 deepened); the app reads the rules back. Before the first save that rewrites converted rules: copy the library XML to `<file>.smartbak-<stamp>` (keep 3). create / update / evaluate use the shared model + evaluator; `RekordboxXMLDB.get_playlist_tracks` (`:419-420`) evaluates Type-4 rules (snapshot only when the rule cannot be parsed) — same contract as live mode. XML-mode IDs are positional (`{parent}_{i}_{name}`, `:383`) → update edits the in-memory node, no replace, `replaced=False`. Owner check before merge (PC, no hardware, in the Step 8.0 sandbox — pointing Rekordbox's "rekordbox xml" preference at the file changes a Rekordbox setting — lands in the sandbox copy, or is undone by the swap restore): Rekordbox's "rekordbox xml" tree (manual p. 82) shows a saved list as a normal playlist with its tracks, no error. FAIL → rules move to a sidecar `<file>.smartlists.json` keyed by folder path + name; NODE stays plain Type 1.
6. **Export at export time (G4)** — two parts, two PRs.
   - **6a sources + XML writers:** `XmlLibrarySource.iter_playlists` / `get_playlist_track_ids` (`app/library_source.py:89-106`) read members through `get_playlist_tracks` (evaluates Type 4, Step 5) instead of the raw `playlists_tracks` snapshot (divergence 9). `LiveLibrarySource` (`:149-171`) already evaluates via `get_playlist_tracks` — now app lists too. Sources keep `type` as in the tree ("4"); writers decide the output type. Members memoised per source instance (one sync = one `from_db` instance, `app/usb_manager.py:1598`, `:2248`) — the OneLibrary pass asks twice (track pick `app/usb_one_library.py:958`, links `:1975`), each list is evaluated once per sync. XML-source legacy rekordbox.xml (`app/usb_manager.py:2377-2389`) writes NODE `Type="1"` for type "4" entries. OneLibrary + export.pdb: no logic change — plain playlist, attribute 0, links for "1" and "4" (`app/usb_one_library.py:2016-2063`), track pick via `get_playlist_track_ids` (`:958`), PDB rows read those links back (`:1676-1704`); `op=smart_list_export` log added. "Export as Rekordbox" (`app/rekordbox_bridge.py:162-176`) already writes Type 1 + evaluated tracks → test only.
   - **6b live legacy + diff:** live legacy rekordbox.xml (`app/usb_manager.py:1952-1975`, `:2172-2191`) takes members from `from_db(db).get_playlist_track_ids(pid)` instead of rbox `get_playlist_contents` (joins `djmdSongPlaylist` → empty for smart lists, divergence 6) → track filter + NODE entries right; a smart-only pick no longer aborts "No tracks found". Sync diff `_playlist_member_ids` (`:1469-1477`) resolves smart lists through the evaluator (divergence 7).
7. **Editor** — new `frontend/src/utils/smartListModel.js`: 23 properties with Rekordbox labels (binary table: Track Title, Artist, Album, Genre, Album artist, Comments, Composer, Mix name, Remixer, Label, Key, Original artist, File name, BPM, Time, Year, DJ play count, Rating, Release Date, Date Added, Date Created, My Tag, Color), kinds, valid ops with manual p. 58 labels (is, is not, is greater than, is less than, is in the range, is in the last, is not in the last, contains, does not contain, starts with, ends with), codecs (BPM decimal ↔ ×100, min:sec ↔ s, stars, colour 1–8 → name + swatch, My Tag signed ↔ unsigned), `automatic_update` carried as loaded (`"0"` for a new rule), `validateRule`. `SmartPlaylistEditor.jsx` rewritten on it: property select grouped (Text / Numbers / Dates / My Tag & Color), operator select per property, value widget per kind (text, number, BPM, Time min + sec, star picker, 8 colour swatches, My Tag select from `GET /api/mytags` — unknown id shown "Unknown My Tag #id" and kept, date picker for ops 1–5, N + days / months for 6–7, second field for "is in the range"), Match all / any, "Update automatically" checkbox (Rekordbox's label + place in its dialog; state as loaded, off for a new list; hint: Rekordbox setting, saved like Rekordbox saves it — the app always shows today's matches; text refined once 8b records the meaning), raw rows read-only "kept as is", live match count (debounced 300 ms, one request in flight — the older one aborted, `POST /api/playlists/smart/preview` — new lists too), replace note when `smart_list_edit = "replace"`, toasts (no `alert`), constants not magic numbers. `PlaylistBrowser.jsx` (`:475-490`, `:1025-1037`): edit + duplicate read `node.SmartRules` (Rekordbox lists open with their rules; duplicate copies them, never `{}`); after save re-select by returned `id`. `usb/UsbControls.jsx:206`: smart icon tooltip "Exported as a normal playlist with the tracks that match at export time — refreshed on every sync, like Rekordbox".
8. **Owner acceptance (local, PC — not hardware)** — every session in the 8.0 sandbox, PC offline the whole session (Cloud Library Sync must not carry test lists — `own-rekordbox-db-layer` TM16); app makes the backup set; the `ms=` of each write marker is noted (perf rows).
   - **8.0 — Sandbox: how Rekordbox runs on a copy (every session).** Rekordbox opens only `%APPDATA%\Pioneer\rekordbox\master.db`; the PC-test recipe (`APPDATA=<copy>`) redirects the app's sidecar, not Rekordbox; artist-hub's "open Rekordbox against the copy" check never ran (`inprogress_library-artist-hub.md:262`; wave-5 table `:279` has no #5) → no proven way yet. Procedure = `own-rekordbox-db-layer` Step 10 / A8 / D4 / TM10 / TM16 (branch doc `approvalgate_own-rekordbox-db-layer.md` @ `122dc83`: `:255`, `:417`, `:433`, `:547`, `:553`), run by `scripts/rb_sandbox.py` (Task 12; that doc's `rbdb_tool.py sandbox` replaces it if it lands first):
     1. **Offline + closed:** every non-loopback adapter down before and during the session (`psutil.net_if_stats`, re-checked every 10 s while Rekordbox runs; adapter up → session invalid, stay offline until the restore); Rekordbox, its helpers (`rekordboxAgent`, `edb_streamd`, `rbHttpServer`) and the app closed. Rekordbox refuses to start offline → session stops, no online fallback.
     2. **Backup first, every session:** full copy of `%APPDATA%\Pioneer\{rekordbox, rekordbox6, rekordboxAgent}` (db + `share/`, settings, agent storage; ≈ 3.3 GB on the test PC) → `%LOCALAPPDATA%\MusicLibraryManager\rb-sandbox\real-<stamp>\` + sha256 manifest, verified before anything starts; fingerprints (names, sizes, mtimes) of the rest of `%APPDATA%\Pioneer` + `%LOCALAPPDATA%\Pioneer`. The script never deletes a backup.
     3. **Probe (first session):** `rb-sandbox\env\{Roaming,Local}\` = copy of the step-2 folders (refreshed from the backup every session) + marker playlist `LMS SANDBOX <stamp>` written into the copy (rbox; the script refuses the real path); `rekordbox.exe` started with `APPDATA` / `LOCALAPPDATA` = sandbox. Marker visible → owner adds one playlist, closes Rekordbox → PASS when the sandbox `master.db` changed and the real one is sha256-equal: every session then runs Rekordbox + sidecar (`APPDATA`) on the sandbox. Marker missing → Rekordbox opened the real library → close it untouched, restore (4.), FAIL.
     4. **Probe FAIL → swap:** session on the default paths behind the step-2 backup; afterwards `rb_sandbox.py restore` mirrors `real-<stamp>` back (files added in the session removed), re-verifies every sha256, compares the step-2 fingerprints (change outside the backed-up folders → reported, session invalid). Network back only after a verified restore. Never via Rekordbox's own database-location setting (RB-5 guide: folder deleted after a location change — own-layer Findings `:235`).
     5. **Alternative (gate decision 4):** second Windows account holding only the copy (own `%APPDATA%`, no swap); Rekordbox must run there (sign-in / licence per Windows user unverified); same offline rule.
     - After every session `rb_sandbox.py verify`: real folders = manifest (PASS variant untouched, swap restored) → result in the task PR (T59). Time: probe ≈ 30 min once; each session 30–60 min incl. backup + restore (own-layer D4).
   - **8a — before the 4a merge:** app creates "LMS Probe" (BPM > 150 AND Genre is Techno) → Rekordbox shows it under the same parent, track count = app count, Edit dialog shows both rules, survives 2 Rekordbox restarts.
   - **8b — before the 4b merge:** app edits the probe (replace; update route of the Task 5 branch — paste-ready command in its PR, the new editor only comes with Task 10) → same name / parent / position, new rules, count matches. Owner adds a rule in Rekordbox → app reload shows it in the node's `SmartRules` (tree route). **Update automatically** (Findings 2026-12-17): owner makes a new intelligent list in Rekordbox → its stored `AutomaticUpdate` (= Rekordbox's new-list default) read back via the tree route (`smart_list`); ticks the box → `1` read back; app updates the rule without `automatic_update` → still `1`, Rekordbox's dialog still ticked; owner notes what the box changes inside Rekordbox (e.g. a shown list refreshing after a track edit) → meaning + default in a new dated Findings entry, the real `1` row (anonymised) replaces the synthetic fixture rows (T1). Owner reads 3 counts in Rekordbox (Mischluft, noo rating, Kein Genre) = app counts (closes A3 `genre ""`). Date probes "Date Added is in the last 2 months" and "… is not in the last 2 months" → Rekordbox count = app count (closes A3 month arithmetic). Probes deleted.
   - **8c — before the 6a merge (optional, closes A6):** Rekordbox exports one intelligent list to a spare stick → `rbox.OneLibrary` + the export.pdb page reader `_read_pdb` (`tests/test_onelibrary_track_limit.py:128`) report `exportLibrary.db` `playlist.attribute` + the export.pdb playlist row. Value ≠ 0 → `_write_playlists` writes the same value for smart lists (one constant); 0 or not run → unchanged.
   - FAIL on visibility / Edit dialog / restarts → the PR is not merged, doc → `rework_` (Option B: writes wait for own-layer T12).
9. **Cleanup + docs** — delete `app/smart_playlist_engine.py` (converter + its cases moved in Step 1; XML mode moved in Step 5); registry `smart-playlists` todos closed, `smart-playlists-rekordbox-format` → `shipped` / `partial`; `docs/FILE_MAP.md`, `docs/MAP.md` + `MAP_L2.md` (regen), `docs/backend-index.md` (preview route, changed create / update), `docs/frontend-index.md` (editor, model util), `docs/architecture.md` (smart-list flow: rule → master.db / XML → evaluator → views + exports), `CHANGELOG.md`.

### Files touched
Path + role (read / edit / new):
- `app/smart_list_rules.py` — new — model, codec, converter, evaluator (Steps 1, 2).
- `app/smart_list_store.py` — new — write seam, guards, backup, replace, remap (Step 3).
- `app/live_database.py` — edit — loader fields, evaluator delegation, smart create / update, `SmartRules` on nodes (Steps 2, 4a).
- `app/database.py` — edit — facade overlay removed (Step 4a); XML-mode load / save / create / update / evaluate (Step 5).
- `app/main.py` — edit — smart routes, preview route, status field (Steps 4a, 4b). Hub file → check `feature_map.py --active` first.
- `app/library_source.py` — edit — members through `get_playlist_tracks` + per-sync memo (Step 6a).
- `app/usb_manager.py` — edit — `remap_playlist_id` (Step 3); XML-source legacy Type 1 (Step 6a); live legacy members + diff members (Step 6b).
- `app/usb_one_library.py` — edit — `op=smart_list_export` log line; attribute constant only if 8c measures ≠ 0 (Step 6a).
- `app/phrase_db_writer.py` — read — reuse `backup_master_db` / `prune_backup_sets` / `restore_master_db` (Step 3).
- `app/rekordbox_bridge.py` — read — already Type 1 + evaluated tracks (Step 6a, test only).
- `app/smart_playlist_engine.py` — delete (Step 9).
- `frontend/src/utils/smartListModel.js` (+ `smartListModel.test.js`) — new (Step 7).
- `frontend/src/components/SmartPlaylistEditor.jsx` — rewrite (Step 7).
- `frontend/src/components/PlaylistBrowser.jsx` — edit — edit / duplicate / re-select (Step 7). Shared with label playlists.
- `frontend/src/components/usb/UsbControls.jsx` — edit — tooltip (Step 7).
- `tests/fixtures/rekordbox_smart_lists.json` — new (new folder) — 38 rule strings, text values anonymised (Step 1).
- `tests/fixtures/smart_list_parity_counts.json` — new — frozen pre-move counts for T14 (Step 2).
- `tests/test_smart_list_rules.py`, `tests/test_smart_list_eval.py`, `tests/test_smart_list_store.py`, `tests/test_smart_list_routes.py`, `tests/test_smart_list_xml_mode.py`, `tests/test_smart_list_export.py`, `tests/test_smart_list_perf.py` (`slow`) — new (Steps 1–6).
- `tests/test_rekordbox_bridge.py` — edit — smart list as Type 1 (Step 6a).
- `scripts/rb_sandbox.py` — new — owner sandbox helper: `offline-check`, `backup`, `probe`, `restore`, `verify` (stdlib + pinned `psutil`; rbox only for the marker playlist; reuses `scripts/validate_real_world.py` `rekordbox_running` / `file_fingerprint`) (Step 8.0, Task 12).
- `tests/test_rb_sandbox.py` — new — tmp Pioneer trees, stubbed adapters / running check (Step 8.0, Task 12).
- `tests/test_rekordbox_smart_list_rules.py` — keep, unchanged (runs through the delegate); `tests/test_smart_playlist_engine.py` — route / facade cases move to `test_smart_list_routes.py`, file deleted (Step 9).
- `docs/features/library.toml`, `docs/FILE_MAP.md`, `docs/MAP.md`, `docs/MAP_L2.md`, `docs/backend-index.md`, `docs/frontend-index.md`, `docs/architecture.md`, `CHANGELOG.md` — edit (per task + Step 9).

### Testing
High-level (see `## Test Plan` for concrete pytest/cargo cases):
- Golden fidelity: 38 real rule strings + #131 sample → parse → serialize byte-identical; per-kind defaults match Rekordbox rows.
- Evaluator: existing Rekordbox-semantics tests keep passing through the delegate; new properties + calendar months; XML view (rating ÷ 51).
- Store: fake rbox handle records call order (create before delete, move to old seq), refusals, one backup per session, USB-profile remap, rollback on failure, own path when `update_smart_list` exists.
- Routes: 401 without token, 409 per guard, 404 unknown pid, 422 invalid rule, preview writes nothing.
- XML mode: old `Field` file converts + backs up once; saved file = Type 1 + snapshot + `<SmartList>`; reload round-trip.
- Export: every path (OneLibrary, export.pdb rows, live legacy XML, XML-source legacy XML, diff, bridge) carries the evaluated tracks of smart lists, Type 1.
- Frontend: node:test for model codecs + validation; e2e-tester screenshots of the editor (all widget kinds) + console clean.
- Owner checks gate three PRs: 8a (Task 4), 8b (Task 5), XML check (Task 6); 8c optional (Task 7) — all in the Step 8.0 sandbox (Task 12 helper: backup / restore / refusals in CI, real-folder `verify` per session).
- Rekordbox state the app does not edit survives a save: `AutomaticUpdate="1"` fixture rows (T1, T4, T7), update without the field (T30).

### Risks & rollback
- A1 `Id` ≠ ID on rbox writes → owner check 8a gates Task 4 (FAIL → no merge, Option B).
- A2 replace churn (new ID + UUID, Sync-Manager tick lost on Rekordbox-made sticks, Cloud Sync sees delete + add) → create-before-delete, backup set, USB-profile remap, editor note; disappears with the own path (one setting).
- A3 semantics drift → owner check 8b three-count check; T10 + T14 pin every verified point.
- A4 Rekordbox started mid-request → re-check inside the lock + rbox's own refusal.
- A5 XML mode → Type 1 out, conversion report, `.smartbak-` copy before the first rewrite, owner XML check (fallback: sidecar rules file).
- A6 stick `playlist.attribute` → owner check 8c copies Rekordbox's value; not run → 0 stays (residual; player effect = hardware phase).
- A7 own layer may never land → replace path stays valid on its own; switch = one setting.
- A8 editor scope → model util + tests first (own task), UI second; raw rows keep what the editor cannot show.
- Owner checks on the real library by mistake / real Rekordbox folder lost in a swap / test lists into the cloud (TM14) → Step 8.0: offline, verified full-folder backup first, marker playlist, verified restore (Task 12, T57–T59).
- `AutomaticUpdate` meaning unknown (Findings 2026-12-17) → kept as stored, never reset by a save (TM15); 8b records the meaning; evaluation stays live meanwhile.
- Rollback: `git revert` of the task PR. Lists already written stay valid Rekordbox intelligent lists (Rekordbox evaluates them; a reverted app shows them read-only, 409 on edit, as today). `master.db`: paste-ready restore command in `## Migration Path` (app + Rekordbox closed). XML library: copy `<file>.smartbak-<stamp>` back.

## Threat Model

Threat-Modeller pass 2026-12-12 (run explicitly, no sub-agent). Surface: `master.db` writes (rbox), `require_session` mutations, parsing stored rule text, library-XML rewrite + backup files, `usb_profiles.json` rewrite. No network, no secrets, no subprocess, no user-supplied paths. PR #140 review round 1 (2026-12-17) adds the owner-check sandbox (`scripts/rb_sandbox.py` copies / restores the real Rekordbox folders, starts `rekordbox.exe`; owner-run, never in the app) → TM14, and Rekordbox state a save could reset → TM15.

### Assets
- `master.db` + `-wal` + `masterPlaylists6.xml` — the user's Rekordbox library; a bad write = lost playlists or a library Rekordbox refuses.
- Smart-list rules (Rekordbox-made + app-made) — curation work.
- `.smartbak-` backup sets beside `master.db` — full library copies, same folder ACL; XML-mode library file + its `.smartbak-` copies.
- `usb_profiles.json` `sync_playlists` — which lists reach which stick.
- The real `%APPDATA%\Pioneer\{rekordbox, rekordbox6, rekordboxAgent}` folders during owner sessions + the cloud copy of the library (Cloud Library Sync, other devices of the account).
- Session token — never logged (unchanged).
- Attacker goals: write / delete playlists without a token; corrupt `master.db` via crafted rule text; stall the sidecar with hostile XML; make Rekordbox drop lists.

### Trust boundaries
- Local processes / browser pages → FastAPI `127.0.0.1:8000` (`backend_entry.py:25`): POST needs `require_session` (`app/auth.py:116`); GET tree / evaluate stay open (SECURITY.md accepted risk 5 — rule text is already served today as `smart_list`).
- Rule JSON from the client = untrusted → validated into the model, serialised by our own code, never concatenated raw.
- SmartList text in `master.db` = semi-trusted (Rekordbox, rbox, other tools write it) → parsed with caps.
- XML-mode library file = semi-trusted (user-editable).
- rbox handle → `master.db`: one app writer at a time under `db_lock`; Rekordbox = foreign concurrent writer → guard.
- Owner sessions: Rekordbox writes whatever folder it opens (no app guard applies); Cloud Library Sync = path from that folder to the cloud and back into the real library.

### Threats (STRIDE-light)
| ID | Threat | Mitigation in plan | Test covers |
|---|---|---|---|
| TM1 | S/E: create / update / preview without or with a wrong bearer | Step 4b: all three POST routes `require_session` | T28 |
| TM2 | T: injection via rule values — `"` / `<` / `&` close the attribute or add a CONDITION; control characters Rekordbox's parser rejects | Step 1: hand serializer escapes `& < > "`; validation rejects U+0000–U+001F and strings > 1024 | T5, T31 |
| TM3 | D/T: hostile stored SmartList (DOCTYPE / entity expansion, megabytes of text, 10 000 conditions, nesting) from `master.db` or a library XML | Step 1 `parse`: DOCTYPE / ENTITY refused before expat, ≤ 64 KiB, ≤ 100 conditions, flat only; Step 4a: node gets `SmartRules: null`, tree still answers | T6, T26 |
| TM4 | T: raw-row smuggling — client sends `raw` conditions with arbitrary property names into `master.db` | Step 4b: raw accepted on update only when byte-identical to a stored raw condition; never on create | T32 |
| TM5 | D: list lost on replace — crash / error between create, delete, move | Step 3: create first, delete second, one `db_lock` hold, rollback deletes the new row, `.smartbak-` set before the first write of a session (no backup → no write) | T16, T17, T20 |
| TM6 | T/D: Rekordbox started between the route check and the write → two writers on `master.db` | Step 3 guard (a): re-check inside the lock right before the write; rbox `assert_write_mode` = second net | T18 |
| TM7 | D: `masterPlaylists6.xml` missing → rbox skips it → Rekordbox drops the list on its next start | Step 3 guard (b): refuse, 409 + reason | T19 |
| TM8 | T: replace aimed at a normal playlist or folder id → plain playlist deleted | Step 3: target must be Attribute 4, else refused | T21 |
| TM9 | D: oversized rule or preview spam stalls the sidecar | Step 4b caps (1–100 conditions, strings ≤ 1024, name ≤ 255), preview ≤ 50 rows, sync `def` (threadpool); Step 7 debounce + one request in flight | T31, T54 |
| TM10 | I: rule text / track names in logs | Telemetry: ids + counts only; tree exposure unchanged (accepted risk 5) | T24 |
| TM11 | T: stale `sync_playlists` ids after replace → list silently missing on the next sync | Step 3: remap in the same request, count logged | T22 |
| TM12 | D: XML-mode rewrite loses converted rules (Bitrate, weeks) | Step 5: report + `<file>.smartbak-<stamp>` before the first converting save | T37 |
| TM13 | T: old editor saves its default rule over a stored rule it could not load | Step 4a: update stays 409 for stored lists; Step 4b: update takes `rules` only, `criteria` → 422 | T27 |
| TM14 | T/D/I: owner check runs on the real library by mistake (Rekordbox ignores the sandbox), a swap / restore loses or overwrites the real Rekordbox folders (own-layer A8: an RB-5 guide reports the folder deleted after a location change), or test lists reach the real / cloud library (Cloud Library Sync online) | Step 8.0: PC offline before + during (adapter check every 10 s), Rekordbox + helpers closed; verified full-folder backup + sha256 manifest before anything starts, never deleted by the script; marker playlist shows which library Rekordbox opened; restore = mirror + sha256 re-verify + fingerprints outside the folders; network back only after a verified restore; never Rekordbox's own location setting | T57, T58, T59 |
| TM15 | T: a save silently resets Rekordbox state the app does not edit — `AutomaticUpdate` (the "Update automatically" box) | Step 1: parsed + written back as stored, `0` only for new / converted lists; Step 4b: update without the field keeps the stored value | T1, T4, T7, T30 |

### Residual risk
- `Id` ≠ ID on rbox-made rows until the own layer (A1) — owner check 8a gates the merge.
- Replace = delete + add for Cloud Library Sync and Sync Manager (A2) — editor note; gone with the own path.
- Backup sets = whole-library copies beside `master.db`, same ACL as the original; newest 5 kept.
- `rekordboxAgent` writing while Rekordbox is closed (A4) is not detectable today.
- Editing a smart list while a USB sync runs: the sync may still ask for the old ID → that list lands empty on the stick until the next sync (rare; next sync heals it).
- `dateCreated` column mapping unverified (no user list uses it).
- Env-override probe may fail (a program that asks Windows' known-folder API for the folder ignores `APPDATA`) → every session = swap behind the backup; a restore that fails half-way leaves the backup in place (copy back by hand, path in the script's log).
- Sandbox misses a Rekordbox write outside `%APPDATA%\Pioneer` / `%LOCALAPPDATA%\Pioneer` (none known) → not restored; fingerprints only cover those trees.
- `AutomaticUpdate="1"` effect inside Rekordbox unknown until 8b; the app keeps the value and evaluates live either way.

## Migration Path

Migration pass 2026-12-12 (run explicitly). Applies: IPC contract (smart routes), XML-mode file shape, USB export bytes (smart lists now carry tracks), `usb_profiles.json` ids. `master.db` schema untouched.

### Before → After
- **`master.db`** — before: app list = Type-1 rbox row (Attribute 0, empty) + criteria in RAM (`_smart_overlay`), gone at restart → empty plain playlist left behind; Rekordbox lists = Attribute 4 + SmartList, read-only in the app. After: app list = Attribute 4 + SmartList in Rekordbox grammar + `masterPlaylists6.xml` node (rbox writes it), no `djmdSongPlaylist` rows; Rekordbox lists editable (replace / in place). Existing data: no migration — same table, same columns, rows of the kind Rekordbox writes itself. Leftover empty Type-1 rows of old app lists stay (indistinguishable from real empty playlists; user deletes them).
- **XML-mode library file** — before: `NODE Type="4"` + `<SmartList LogicalOperator="all" AutomaticUpdate="1">` with app `Field` conditions + stale TRACK snapshot. After: `NODE Type="1"` + `Entries` + TRACK snapshot evaluated at save + `<SmartList LogicalOperator="1|2" AutomaticUpdate="0|1">` (converted old lists `0`) with Rekordbox `CONDITION`s. Handling: lazy on read (converted in memory on load), rewritten on the next save, `.smartbak-` copy first.
- **USB stick** — before: smart lists empty (live legacy XML, rbox-joined members, diff) or stale (XML mode); XML-source legacy wrote Type 4. After: every path writes today's matches as Type 1 / attribute 0 (8c may switch to Rekordbox's value). Handling: the next sync rewrites the playlists; no stick migration.
- **`usb_profiles.json`** — shape unchanged; ids remapped on replace.
- **API** — additive: `rules` (incl. `automatic_update`), `SmartRules`, `smart_list_edit`, preview route. Breaking: update refuses `criteria` (422), unknown pid 404 instead of 409. Only caller = the editor, rewritten in Task 10; between Task 4 and Task 10 the old editor's save on an existing list shows an error toast (409, from Task 5 on 422), nothing changes.

### Backfill / forward-compat
- Migration script: none — no schema change; XML conversion runs inside load / save (`from_app_criteria`).
- Old client reads new data: an older app build sees app-made lists as Rekordbox intelligent lists → evaluated, shown, 409 on edit — degraded, not corrupted. Old app on a new XML-mode file: Type 1 → TRACK snapshot only, `<SmartList>` child ignored (`app/database.py:391-394`, `:411-418`) → static list.
- Rollback: `git revert` of the task PR(s). `master.db` — the restore helper has no route or UI, so: close the app and Rekordbox, open a shell in the repo root, run this one command (cmd and PowerShell alike):
  ```
  .venv\Scripts\python -c "import os; from app.phrase_db_writer import restore_master_db; print(restore_master_db(os.path.expandvars(r'%APPDATA%\Pioneer\rekordbox\master.db'), marker='.smartbak-'))"
  ```
  It puts the newest `.smartbak-` set back (`master.db`, `-wal`, `masterPlaylists6.xml`; `app/phrase_db_writer.py:198`, refuses while Rekordbox runs) and prints the file count — every other `master.db` change made after that backup is undone too. Library elsewhere → replace the quoted path with `path` from `GET /api/library/status`. XML mode: copy `<file>.smartbak-<stamp>` back over the library file (drop the suffix). Sticks: next sync with the reverted build.

### User-visible behavior during migration
- No downtime, no progress UI; the app starts normally.
- First smart-list write of a session copies the backup set before the save returns (≤ 3 s, Perf row 7).
- Between the Task 4 and Task 10 merges: app-made lists keep their rules across restarts and show the Smart badge; "Bedingungen bearbeiten" still opens the old editor, whose save answers with an error toast (nothing changes) — Tasks 4 → 5 → 9 → 10 merge back-to-back.
- XML mode: old files load as before plus one log line `op=smart_list_convert source=xml_file dropped=<n>`; the file changes only on the next save.
- Sticks: smart lists carry their tracks after the next sync.

## Performance Budget

Perf pass 2026-12-12. Probe: synthetic libraries (5 042 tracks = today's library, 50 000), live `_get_smart_playlist_tracks` on main `e334cc5`, 20 runs per rule, two runs (session-scratchpad script `p10_eval_perf.py`, not committed; T53 re-measures).

| Path | Budget | Measured today | Source |
|---|---|---|---|
| Evaluate one smart list (live / XML) | p95 ≤ 50 ms @ 5 042 tracks; result = references, no track copies | median 2.4–7.6 ms, p95 ≤ 8.1 ms (5 rule shapes: genre, My Tag, BPM + genre, empty rating + time, 5 conditions) | probe → T53 |
| All 38 smart lists in one sync / export | ≤ 2 s @ 50 000 tracks (each list once per sync, Step 6a memo) | ≈ 0.15–0.22 s @ 5 042; ≈ 1.6–1.7 s @ 50 000 | probe → T53 |
| `POST /api/playlists/smart/preview` | p95 ≤ 300 ms @ 5 042 tracks; ≤ 50 rows | new route — untested | T54 |
| `GET /api/playlists/tree` + `SmartRules` (38 lists) | ≤ 20 ms added | 38 parses of a 5-condition rule: 0.36 ms median | inline probe 2026-12-12 → T55 |
| Create one smart list (rbox) | ≤ 0.5 s | one rbox write ≈ 85–103 ms (label run: 33–40 s for 388 song-to-playlist writes); a playlist create also rewrites `masterPlaylists6.xml` → not measured alone | `docs/features/library.toml:125` (main) → owner 8a `ms=` |
| Replace (create + delete + move + profile remap) | ≤ 1 s | ≈ 0.3 s for 3 rbox writes (estimate from the row above) | owner 8b `ms=` |
| First smart write of a session (+ backup set) | ≤ 3 s | backup copy unmeasured (size = library db) | owner 8a `ms=` |
| Editor live count | ≤ 600 ms after the last edit (300 ms debounce + preview) | new | T48 |

### Worst-case scenario
- Input shape: 50 000 tracks, 38 smart lists × 5 conditions all ticked in one USB profile; a 100-condition rule in the editor preview.
- Expected impact: sync evaluation ≈ 1.6–1.7 s on top of minutes of file copy (measured, synthetic). 100-condition preview ≈ 20 × the 5-condition cost ≈ 1.3–2 s per request (estimate, upper bound — `all` short-circuits).
- Mitigation if exceeded: memo per sync run (Step 6a); preview debounce + abort of the previous request (Step 7); evaluator orders conditions cheap-first (numbers before text `contains`) only if T53 fails; evaluation stays in the threadpool, never on the event loop.

## API / UX Surface

Planner pass 2026-12-12.

### Backend (FastAPI)
- **new** `POST /api/playlists/smart/preview` (4b) — `require_session` (POST convention), no lock, no write. Body `{rules}` → `{count, tracks: first 50 light rows}`. 422 invalid rule.
- **changed** `POST /api/playlists/smart/create` (4a: `criteria` converted, real row; 4b: + `rules`) — `require_session` + Rekordbox guard (as today) + `db_lock` (facade). Body `{name, parent_id, rules?, criteria?}` (exactly one; `criteria` = old app shape, converted) → `{status, id, report[]}`. Live: real Attribute-4 row, not Type 1 + RAM. 409 `masterPlaylists6.xml` missing / Rekordbox running; 422 invalid rule.
- **changed** `POST /api/playlists/smart/update` (4b; 4a keeps today's 409) — + Rekordbox guard (new). Body `{pid, rules}`; `criteria` → 422 (old editor cannot load stored rules, TM13) → `{status, id, old_id, replaced, report[]}` (`id ≠ old_id` while `replaced`). Rekordbox-made lists accepted (was 409). Unknown pid → 404 (was 409); guard → 409 + reason.
- Model `SmartRulesIn` (4b): `logical` 1 | 2, `automatic_update` `"0"` | `"1"` (optional — create `"0"`, update keeps the stored value, TM15), 1–100 conditions, strings ≤ 1024 without control characters, name 1–255; `raw` rows only as stored (TM4).
- **changed** `GET /api/playlists/tree` — Type-4 nodes gain `SmartRules` (JSON model incl. `automatic_update`); raw `smart_list` stays (read-only).
- **changed** `GET /api/library/status` — + `smart_list_edit: "replace" | "in_place"` (cached, no DB call).
- **unchanged contract** `GET /api/playlists/smart/{pid}/evaluate`, `GET /api/playlist/{pid}/tracks`, `POST /api/rekordbox/export`, USB sync / diff routes — results now from the shared evaluator; smart lists no longer empty on the stick.

### Frontend (React)
- **new** `frontend/src/utils/smartListModel.js` — property table, operators, codecs, `validateRule`; `smartListModel.test.js` (node:test).
- **changed** `SmartPlaylistEditor.jsx` — Rekordbox properties + widgets, "Update automatically" box, live count via preview route, replace note, raw rows.
- **changed** `PlaylistBrowser.jsx` — edit + duplicate from `SmartRules`, re-select by returned id.
- **changed** `usb/UsbControls.jsx` — tooltip on the smart icon.
- IPC: axios through `frontend/src/api/api.js` only; `GET /api/mytags` (exists) for the My Tag picker.

### Tauri (Rust commands)
- N/A — no Rust / Tauri change.

### CLI / sidecar logs
- No new stdout markers; log markers in `## Telemetry`. Fixture read via the running backend's tree route (no dev script). Owner script `scripts/rb_sandbox.py` (Step 8.0, Task 12): CLI only, never imported by the app; exit 0 PASS / 1 difference / 2 refused (online, Rekordbox running, real path as sandbox).

## Telemetry

Planner pass 2026-12-12. Rule values never logged (counts + ids only).

- Owner script (CLI log under `tmp/rb_sandbox/`, Step 8.0): `op=sandbox_offline_check adapters_up=<n>`; `op=sandbox_backup files=<n> bytes=<n> ms=<t>`; `op=sandbox_probe result=<pass|fail>`; `op=sandbox_restore files=<n> verified=<0|1>`; `op=sandbox_outside_change paths=<n>` — paths + counts only, no library content.
- Log markers: `op=smart_list_create id=<id> parent=<p> conditions=<n> backend=<rbox|own>`; `op=smart_list_replace old=<id> new=<id> seq=<n> profiles_remapped=<n>`; `op=smart_list_update_inplace id=<id>`; `op=smart_list_refused reason=<rekordbox_running|xml_missing|not_smart|invalid_rule>`; `op=smart_list_backup files=<n> ms=<t>` (create / replace / in-place markers carry `ms=` too); `op=smart_list_convert source=<xml_file|api_criteria> dropped=<n>`; `op=smart_list_parse_error id=<id>` (WARNING).
- Counters / timing: `op=smart_list_export path=<onelib|legacy_xml|xml_source|diff> lists=<n> tracks=<n> ms=<t>`.
- Health: `GET /api/library/status` → `smart_list_edit`.
- User-visible: editor live match count, replace note, toasts (saved / refusal reason), USB tooltip.

## Test Plan

Test-Plan pass 2026-12-12 (run explicitly). Threat Model "Test covers" filled with these IDs. Fake rbox handle = in-memory recorder of `create_playlist_node` / `delete_playlist` / `move_playlist` / `update_smart_list` calls (no `master.db` in CI). Synthetic library = seeded generator (as the perf probe).

| ID | Layer | Test file | Case | Covers (Threat / OQ / Step) |
|---|---|---|---|---|
| T1 | py | `tests/test_smart_list_rules.py` (new) `::test_fixture_round_trip_byte_identical` | every fixture string (incl. the synthetic `AutomaticUpdate="1"` rows) → `parse` → `serialize` (same Id) = input bytes; also through `to_json` → `from_json` | Step 1 · OQ1 · G1 · G2 · TM15 |
| T2 | py | same `::test_property_table_matches_rekordbox` | 23 names, kinds, valid ops = pyrekordbox `VALID_OPS` + binary list; op outside the set → `SmartListError` | Step 1 · OQ1 · OQ6 |
| T3 | py | same `::test_value_codecs` | BPM 128.5 ↔ `12850`; 2:00 ↔ `120`; 0 stars + op 1 → `""`, 3 → `3`; colour 4 ↔ Yellow; My Tag 3979022742 ↔ `-315944554`; dates; `12` + `month` | Step 1 · OQ6 · OQ9 |
| T4 | py | same `::test_serialize_layout_and_defaults` | no declaration, attribute order, `/>`, bpm unit `0` + right `0`, rating right `0`, text `""`; `AutomaticUpdate` written as parsed (`1` stays `1`), `0` for a new rule or a row without it | Step 1 · OQ1 · TM15 |
| T5 | py | same `::test_values_escaped_and_control_chars_rejected` | `" < > &` escaped + round-trip; U+0000–U+001F and > 1024 chars refused | TM2 |
| T6 | py | same `::test_parse_refuses_hostile_xml` | DOCTYPE, ENTITY, > 64 KiB, > 100 conditions, wrong root, nested NODE, `AutomaticUpdate` present but ∉ {`0`, `1`} → `SmartListError`, nothing expanded | TM3 |
| T7 | py | same `::test_unknown_rows_kept_raw` | unknown property / op invalid for it → raw; serialised verbatim after editing another row; `AutomaticUpdate="1"` of the same rule kept | Step 1 · A8 · TM15 |
| T8 | py | same `::test_id_signed_int32` | id 4122128125 → `Id="-172839171"` (the #131 sample); small id unchanged; unknown → `0` | Step 1 · OQ7 |
| T9 | py | same `::test_from_app_criteria` | Field 1–15 + ops + units mapped; weeks → days × 7; Bitrate + relative range dropped, one report line each; XML rating 0–255 → stars; app `AutomaticUpdate` `1` → `0` | Step 1 · OQ6 · Migration (XML file, API `criteria`) |
| T10 | py | `tests/test_rekordbox_smart_list_rules.py` (existing, unchanged) | casefold `is`, empty rating = 0, `>` strict, My Tag signed / unsigned, bpm × 100, date ops — green through the delegate | Step 2 · OQ3 · OQ9 |
| T11 | py | `tests/test_smart_list_eval.py` (new) `::test_new_properties` | fake rbox rows → loader fills AlbumArtist / OriginalArtist / MixName / ReleaseDate / DateCreated; each property matches | Step 2 · OQ6 |
| T12 | py | same `::test_calendar_months` | month offsets by calendar with month-end clamp (2026-03-31 − 1 month = 2026-02-28); `week` / `year` still read | Step 2 · OQ9 |
| T13 | py | same `::test_xml_view` | XML rating 0–255 → stars, `ColorID` int, XML My Tag ids | Step 2 · Step 5 · OQ10 |
| T14 | py | same `::test_parity_frozen_counts` | 38 fixture rules × synthetic 5 042 tracks → counts = frozen JSON captured from the pre-move evaluator in the same PR | Step 2 · OQ9 |
| T15 | py | `tests/test_smart_list_store.py` (new) `::test_create_writes_attribute_4` | one `create_playlist_node(name, 4, parent, None, None, xml)`; no song rows; node returned | Step 3 · OQ7 · G1 |
| T16 | py | same `::test_replace_order` | call log = create (same name / parent / image) → delete old → move new to old seq; `new_id`, `old_id`, `replaced` | Step 3 · OQ8 · TM5 |
| T17 | py | same `::test_replace_rollback` | delete or move raises → new row deleted, old row untouched, error names the backup set | TM5 |
| T18 | py | same `::test_rekordbox_started_mid_request` | running check flips to true after the route check → refused, zero rbox calls | TM6 · OQ11 |
| T19 | py | same `::test_missing_playlist_xml_refused` | `playlist_xml_path()` None → refused, zero rbox calls | TM7 · OQ2 · OQ11 |
| T20 | py | same `::test_backup_once_per_session` | tmp db: first write → one `.smartbak-` set + prune keep 5; second write → none; backup error → no write; `restore_master_db(marker=".smartbak-")` puts the tmp files back byte-identical | TM5 · Step 3 · Migration rollback |
| T21 | py | same `::test_replace_refuses_non_smart_and_unknown` | attribute 0 / 1 target and unknown pid refused, nothing written | TM8 |
| T22 | py | same `::test_replace_remaps_usb_profiles` | tmp `usb_profiles.json`: old id → new id in every profile, order kept, other ids untouched, count returned | TM11 · Step 3 · Migration (profiles) |
| T23 | py | same `::test_own_backend_updates_in_place` | handle with `update_smart_list` + setting `own` → one in-place call, `Id` = pid, `replaced` false; `edit_mode` = `in_place` / `replace` | Step 3 · OQ8 · A7 |
| T24 | py | same `::test_logs_ids_and_counts_only` | caplog over create / replace / refuse: no rule value, no track title | TM10 · Telemetry |
| T25 | py | `tests/test_smart_list_routes.py` (new) `::test_create_persists_attribute_4` | facade create (fake live) → seam create, no `_smart_overlay`; `get_playlist_tracks` evaluates the stored rule | Step 4a · OQ5 · G1 |
| T26 | py | same `::test_tree_smart_rules` | Type-4 nodes carry `SmartRules`; unparsable SmartList → `null` + WARNING, 200 | Step 4a · TM3 · API tree |
| T27 | py | same `::test_criteria_never_overwrites_stored_rule` | update with old `criteria` on a stored list: 4a → 409, 4b → 422; stored rule unchanged | TM13 · Steps 4a, 4b |
| T28 | py | same `::test_session_required` | create / update / preview without or with a wrong bearer → 401 | TM1 |
| T29 | py | same `::test_create_rules_and_criteria` | `rules` → 200 `{id}`; `criteria` → converted, `report` names drops; both / neither → 422 | Step 4b · API create |
| T30 | py | same `::test_update_contract` | replace answer `id ≠ old_id`, `replaced` true; Rekordbox-made list accepted; unknown pid 404; guard 409 + reason; Rekordbox running 409; update without `automatic_update` keeps a stored `1`, with it → written | Step 4b · API update · OQ8 · OQ11 · G3 · TM15 |
| T31 | py | same `::test_rule_caps_422` | op invalid for property, 0 / 101 conditions, 1025-char string, control char, 256-char name → 422 | TM9 · TM2 |
| T32 | py | same `::test_raw_rows_only_as_stored` | update with a raw row not in the stored rule → 422; identical raw row → kept verbatim; raw on create → 422 | TM4 |
| T33 | py | same `::test_preview_writes_nothing` | count + ≤ 50 rows; zero rbox write calls, zero backups | Step 4b · API preview |
| T34 | py | same `::test_status_smart_list_edit` | `GET /api/library/status` → `smart_list_edit` = `replace` (rbox) / `in_place` (own) | Step 4b · API status |
| T35 | py | `tests/test_smart_list_xml_mode.py` (new, tmp XML) `::test_old_app_file_converted` | Type 4 + `Field` conditions → node Type 4 + `SmartRules`; one report line | Step 5 · Migration (XML before) · OQ10 |
| T36 | py | same `::test_save_type1_snapshot_rules` | save → `NODE Type="1"` + `Entries` + TRACK = matches at save + `<SmartList>` in Rekordbox grammar (rule's `AutomaticUpdate`); reload → same rules; old parser path (Type 1 → TRACK only) = plain list | Step 5 · Migration (XML after, old client) · OQ3 |
| T37 | py | same `::test_first_converting_save_backs_up_once` | first save of an old file → one `<file>.smartbak-<stamp>`, second save none, keep 3 | TM12 · Migration rollback |
| T38 | py | same `::test_xml_mode_evaluates_and_updates_in_memory` | `get_playlist_tracks` evaluates current tracks; create / update in memory, `replaced` false | Step 5 |
| T39 | py | `tests/test_smart_list_export.py` (new) `::test_xml_source_members_evaluated` | list edited after load → source members = new matches, not the snapshot | Step 6a · G4 · OQ5 (div. 9) |
| T40 | py | same `::test_live_source_members_memoised` | app-made + Rekordbox-made lists → evaluator members; evaluator runs once per list per source instance | Step 6a · G4 · Perf row 2 |
| T41 | py | same `::test_xml_source_legacy_writes_type1` | stick rekordbox.xml from XML mode: smart list NODE `Type="1"` + entries | Step 6a · OQ3 |
| T42 | py | same `::test_onelibrary_smart_list_plain_playlist` | template copy in tmp: smart list → playlist attribute 0 (or the 8c value) + links = evaluated members; export.pdb rows mirror them | Step 6a · OQ4 · A6 · Migration (stick) |
| T43 | py | `tests/test_rekordbox_bridge.py` (existing, extend) `::test_smart_list_exported_as_type1` | "Export as Rekordbox" writes Type 1 + today's matches | Step 6a · OQ3 |
| T44 | py | `tests/test_smart_list_export.py` `::test_live_legacy_xml_smart_only_pick` | live legacy pass with only a smart list ticked → tracks copied, NODE Type 1 with entries, no "No tracks found" | Step 6b · OQ4 · OQ5 (div. 6) |
| T45 | py | same `::test_diff_members_via_evaluator` | `_playlist_member_ids` of a smart list = its matches | Step 6b · OQ5 (div. 7) |
| T46 | py | same `::test_rule_change_refreshes_next_sync` | sync, change rule, sync again → stick list = new matches (OneLibrary + legacy XML) | G4 · OQ4 |
| T47 | js | `frontend/src/utils/smartListModel.test.js` (new, node:test) | 23 properties + ops per kind = T2 table; codecs as T3; `validateRule` errors; unknown My Tag id kept; `automatic_update` carried as loaded, `"0"` for a new rule | Step 7 · OQ6 · G2 |
| T48 | e2e | browser preview via `e2e-tester`, PC-test sandbox (screenshots + console in the PR) | Rekordbox list opens with its rules; every widget kind (text, number, BPM, Time, stars, colour, My Tag, absolute + relative date, range); "Update automatically" box shows the stored state; live count ≤ 600 ms; save → replace note, list re-selected; USB smart-icon tooltip; console clean | Step 7 · G3 · Perf row 8 · API (editor, browser, tooltip) |
| T49 | e2e | same | duplicate a Rekordbox list → copy shows the same rules + same count (not the whole library) | Step 7 · OQ5 |
| T50 | owner | Step 8a checklist (PC offline, Step 8.0 sandbox) | probe visible, count = app, Edit dialog shows both rules, 2 restarts; `ms=` of create + backup noted | Step 8a · A1 · G1 · Perf rows 5, 7 |
| T51 | owner | Step 8b checklist (PC offline, Step 8.0 sandbox) | replace keeps name / folder / position; Rekordbox-side edit read back; "Update automatically" probe (new-list default, ticked → `1`, kept across an app update, effect noted in Findings); 3 list counts + 2 date-probe counts = app; `ms=` noted | Step 8b · A2 · A3 · OQ9 · G3 · TM15 · Perf row 6 |
| T52 | owner | Step 5 XML check + Step 8c (PC offline, Step 8.0 sandbox) | Rekordbox "rekordbox xml" tree shows a saved list with its tracks; 8c stick attribute value recorded in the doc | Step 5 · Step 8c · OQ10 · A5 · A6 |
| T53 | perf | `tests/test_smart_list_perf.py` (new, `@pytest.mark.slow`) `::test_eval_budget` | p95 per list ≤ 50 ms @ 5 042 synthetic tracks for every fixture rule; all 38 ≤ 2 s @ 50 000 | Perf rows 1, 2 |
| T54 | perf | same `::test_preview_budget` | preview route p95 ≤ 300 ms @ 5 042 (fake live db) | Perf row 3 · TM9 |
| T55 | perf | same `::test_tree_rules_overhead` | 38 `SmartRules` parses ≤ 20 ms | Perf row 4 |
| T56 | ci | `python scripts/feature_map.py --check`, `python scripts/regen_maps.py --check`, `git grep smart_playlist_engine -- app frontend tests` | registry + maps green; no import of the removed engine left | Step 9 |
| T57 | py | `tests/test_rb_sandbox.py` (new, tmp Pioneer trees) `::test_backup_verify_restore` | backup → manifest verified; files changed / added / deleted afterwards → `restore` = byte-identical tree (added files removed), manifest re-verified; damaged backup (one byte flipped) → restore refused, live tree untouched; no code path deletes a backup | Step 8.0 · TM14 |
| T58 | py | same `::test_refuses_online_running_real_path_and_flags_outside_changes` | stubbed `psutil.net_if_stats` adapter up → exit 2; adapter up mid-session → session invalid; Rekordbox running (stubbed) → exit 2; real `%APPDATA%` given as sandbox / marker target → exit 2; tmp tree changed outside the backed-up folders → reported, exit 1 | Step 8.0 · TM14 |
| T59 | owner | `scripts/rb_sandbox.py probe` (first session) + `verify` after every 8a / 8b / XML / 8c session | probe PASS (marker seen, real `master.db` sha256-equal) or FAIL → swap; after each session real folders = manifest, nothing outside changed, adapters down the whole session; result in the task PR | Step 8.0 · TM14 · G1 |

Coverage: OQ1 T1 T2 T4 · OQ2 T19 · OQ3 T10 T36 T41 T43 · OQ4 T42 T44 T46 · OQ5 T25 T39 T44 T45 T49 · OQ6 T2 T3 T9 T11 T47 · OQ7 T8 T15 · OQ8 T16 T23 T30 · OQ9 T3 T10 T12 T14 · OQ10 T13 T35 T52 · OQ11 T18 T19 T30 · `AutomaticUpdate` (Findings 2026-12-17) T1 T4 T7 T30 T47 T48 T51 · owner sandbox (Step 8.0) T57 T58 T59.

## Task Queue

<!--
Small, individually-committable implementation tasks. Written by research-plan (Stage 3),
approved by the user at the Approval Gate. research-implement works ONE task per branch:
routine/<slug>-task-<N>. 1 task = 1 feature = 1 PR. Tick - [x] when the PR is merged.
Keep tasks small — a task too big to review in one PR must be split.
Each task should map back to a Step in ## Implementation Plan and have ≥1 row in ## Test Plan.
-->

Order: 1 → 2 → 3 → 4 → 5; 6 after 2; 7 after 6; 8 after 2; 9 after 1; 10 after 5 + 9; 11 last; 12 has no dependency — merged before the first owner check (Task 4 DoD), dropped if `own-rekordbox-db-layer`'s `rbdb_tool.py sandbox` exists by then (Step 8.0 uses that). Tasks 4 → 5 → 9 → 10 merge back-to-back: until Task 10 the old editor cannot edit stored lists (error toast, no data change — `## Migration Path`). Every task updates the docs it touches (FILE_MAP / indexes / registry paths) in its own PR.

- [x] **Task 1 — Rule model + codec + converter** — new `app/smart_list_rules.py` (model incl. `automatic_update` kept as stored, `parse`, `serialize`, codecs, JSON, `from_app_criteria`), anonymised fixture + synthetic `AutomaticUpdate="1"` rows, `tests/test_smart_list_rules.py`; registry `smart-playlists-rekordbox-format` → `in_progress`. No behavior change. — covers Step 1, tests T1–T9
- [x] **Task 2 — One evaluator** — evaluator + XML track view in the module; live loader gains 5 fields; `_get_smart_playlist_tracks` delegates, old helpers removed; parity JSON frozen first. — covers Step 2, tests T10–T14, T53, T55
- [x] **Task 3 — Store seam + guards + backup + profile remap** — new `app/smart_list_store.py`, `UsbProfileManager.remap_playlist_id`; not wired to routes. — covers Step 3, tests T15–T24
- [ ] **Task 4 — Live create persists Attribute-4 rows** — live create / evaluate via seam, `SmartRules` on tree nodes, RAM overlay removed, create route converts `criteria`, update stays 409. DoD: owner check 8a PASS in the Step 8.0 sandbox before merge, `verify` result in the PR (FAIL → doc `rework_`). — covers Steps 4a, 8a, tests T25–T27, T50
- [ ] **Task 5 — Smart-list routes on the Rekordbox model** — `rules` on create / update (replace or in place), `criteria` refused on update, preview route, status field, update guard, 404, caps, raw-row rule, `automatic_update` kept on update. DoD: owner check 8b PASS in the Step 8.0 sandbox before merge, `verify` result in the PR. — covers Steps 4b, 8b, tests T27–T34, T51, T54
- [ ] **Task 6 — XML mode in Rekordbox grammar** — load old + new shapes, save Type 1 + snapshot + rules child, `.smartbak-` copy, evaluate on read. DoD: owner XML check (T52, first half) in the Step 8.0 sandbox. — covers Step 5, tests T35–T38, T52
- [ ] **Task 7 — Exports evaluate at export time (sources + XML writers)** — LibrarySource members via `get_playlist_tracks` + per-sync memo, XML-source legacy Type 1, export log, bridge regression; stick attribute constant from 8c if measured. — covers Steps 6a, 8c, tests T39–T43, T52
- [ ] **Task 8 — Live legacy XML + sync diff via evaluator** — `_sync_library_legacy` members through LibrarySource, `_playlist_member_ids` via evaluator. — covers Step 6b, tests T44–T46
- [x] **Task 9 — Frontend rule model** — `frontend/src/utils/smartListModel.js` + node:test; no UI change. — covers Step 7 (model), test T47
- [ ] **Task 10 — Smart-list editor on the Rekordbox model** — editor rewrite (incl. the "Update automatically" box), PlaylistBrowser edit / duplicate / re-select, USB tooltip; e2e evidence in the PR. — covers Step 7 (UI), tests T48, T49
- [ ] **Task 11 — Cleanup + docs** — remove `app/smart_playlist_engine.py` + `tests/test_smart_playlist_engine.py` (cases moved), registry (`smart-playlists` todos closed, this feature → `shipped` / `partial`), `docs/architecture.md`, maps, indexes, `CHANGELOG.md`. — covers Step 9, test T56
- [x] **Task 12 — Owner sandbox helper** — new `scripts/rb_sandbox.py` (`offline-check`, `backup`, `probe`, `restore`, `verify`; fixed locations, no path arguments (stamp only); refuses online / Rekordbox running / real path as sandbox; never deletes a backup) + `tests/test_rb_sandbox.py`; registry paths. No app code. Needed before the first owner check (Task 4 DoD). — covers Step 8.0, tests T57–T59

## Review

Stage 3 Reviewer-Agent (`review_`). Unchecked box or rework reason → `rework_`.

### 2026-12-12 — round 1 — REWORK (Plan-Reviewer, run explicitly)
- [x] Plan addresses all goals — goal-coverage table maps G1–G5 to steps + tests.
- [x] Plan matches `## Original Idea` — no scope-creep — store like Rekordbox, static on the stick, documented answer; live count before save justified by replace churn.
- [ ] Open questions answered or deferred — gate decisions 1 + 2 not decidable as written (reasons 2, 3).
- [x] Prior Art referenced — no duplicated past work — reuses PR #115 evaluator, `backup_master_db`, `_reject_while_rekordbox_runs`, light rows.
- [x] Threat Model present + each threat has a test (or N/A justified) — TM1–TM13 → T5–T37.
- [ ] Migration Path present + rollback documented (or N/A justified) — restore helper has no route / UI; user cannot run the rollback as written (reason 1).
- [x] Performance Budget set + worst-case scenario documented (or N/A justified) — measured evaluator rows, concrete 50 000-track worst case.
- [x] API / UX Surface enumerated for every layer touched — editor already calls `api` from `frontend/src/api/api.js` (no hub edit needed).
- [x] Telemetry defined for shipped behavior (or N/A justified)
- [x] Test Plan covers every Threat + every Step + every Perf row — plus OQ1–OQ11 line.
- [ ] Task Queue items are small + independently committable + reference Steps + Tests — interim UI between Task 4 and Task 10 undocumented; Task 1 needs the PC sandbox without a fallback; T14 fixture file missing from Files touched (reasons 4, 5, 6).
- [x] Dependencies audited — new libs have Schicht-A entries — none new (stdlib XML).
- [ ] Risk mitigations defined — A3 month arithmetic not covered by any owner count; edit-during-sync race unlisted (reasons 7, 8).
- [ ] Rollback path clear — see reason 1.
- [x] Affected docs identified (`architecture.md`, `FILE_MAP.md`, indexes, `CHANGELOG.md`)

**Rework reasons:**
1. Rollback: `restore_master_db` has no route or UI (registry `metadata.toml` note) → give a paste-ready command + the XML copy-back step + "close app and Rekordbox first".
2. Gate decision 1 alternative ("Rekordbox-made lists read-only") has no way to tell Rekordbox-made from app-made rows after a restart → name the discriminator (SmartList `Id` = the row's signed ID ⇔ last saved by Rekordbox; rbox-written rows carry `Id="0"`).
3. Gate decision 2 offers no alternative → turn into a confirm item ("no alternative keeps the Rekordbox format").
4. Between the Task 4 and Task 10 merges app-made lists show the Smart badge and an edit error toast → state it in Migration "user-visible" + Task Queue order (merge 4 → 5 → 9 → 10 back-to-back).
5. Files touched misses `tests/fixtures/smart_list_parity_counts.json` (T14).
6. Task 1 fixture needs the PC-test sandbox → fallback: the strings already in `tests/test_rekordbox_smart_list_rules.py` + the #131 sample; the 38 join when the sandbox is reachable (T1 runs on what is there, never skips silently).
7. A3 names month arithmetic as untested; owner check 8b counts only text / rating lists → add a date probe ("Date Added is in the last 2 months" + "is not in the last 2 months") to 8b.
8. Residual: editing a smart list while a USB sync runs can leave that list empty on the stick until the next sync → list it (Threat Model residual) or block replace during a sync.

### 2026-12-12 — round 2 — PASS (Plan-Reviewer, run explicitly)
- [x] Plan addresses all goals — G1–G5 table unchanged; G3 depends on gate decision 1 (alternative = Rekordbox-saved lists read-only until T12), stated.
- [x] Plan matches `## Original Idea` — no scope-creep — 8c only copies Rekordbox's stick value; Scope Out now matches it.
- [x] Open questions answered or deferred — 5 gate decisions decidable: 1 has a working discriminator (SmartList `Id` vs signed row ID, 38/38 Rekordbox rows match — Findings OQ1), 2 is a confirm item.
- [x] Prior Art referenced — no duplicated past work
- [x] Threat Model present + each threat has a test (or N/A justified) — TM1–TM13; sync / edit race added to residual risk.
- [x] Migration Path present + rollback documented (or N/A justified) — one paste-ready restore command (cmd + PowerShell, no chaining), XML copy-back, revert; states that later `master.db` changes are undone too.
- [x] Performance Budget set + worst-case scenario documented (or N/A justified) — create row now cites the label run as song-to-playlist writes, playlist create measured in 8a.
- [x] API / UX Surface enumerated for every layer touched
- [x] Telemetry defined for shipped behavior (or N/A justified)
- [x] Test Plan covers every Threat + every Step + every Perf row — T51 gains the two date probes (OQ9).
- [x] Task Queue items are small + independently committable + reference Steps + Tests — interim editor window documented, merge order 4 → 5 → 9 → 10, Task 1 fixture fallback, T14 fixture listed.
- [x] Dependencies audited — new libs have Schicht-A entries — none.
- [x] Risk mitigations defined — A3 month arithmetic in 8b; A1 / A5 / A6 tied to owner checks.
- [x] Rollback path clear
- [x] Affected docs identified (`architecture.md`, `FILE_MAP.md`, indexes, `CHANGELOG.md`)

Nits fixed in this pass (no box affected): Migration API bullet window = Task 4 → 10 (409, then 422); Step 7 names one preview request in flight (older aborted); restore note says later `master.db` changes are undone too.

### 2026-12-17 — PR #140 review round 1 — 3 major, all fixed (fixer pass, run explicitly)
Each finding re-checked before fixing; all three hold.
1. **Owner checks could not run on a copy** (gate decision 4, Step 8, T50–T52): Rekordbox opens only `%APPDATA%\Pioneer\rekordbox\master.db`; the PC-test recipe redirects the sidecar only; artist-hub check 5 never ran (`inprogress_library-artist-hub.md:262`, `:279`); "~20 min" ignored the sister plan's 30–60 min sessions. → Step 8.0 (PC offline, verified full-folder backup first, env-override probe with a marker playlist, swap + verified restore, second-account alternative) = `own-rekordbox-db-layer` Step 10 / A8 / D4 / TM10 / TM16; Task 12 `scripts/rb_sandbox.py` + T57–T59; TM14 + 2 residuals; time ≈ 2–3 h in gate decision 4, Approval Summary, mockup.
2. **`AutomaticUpdate` hard-wired to `0`** (Step 1 model + serializer, Step 5, JSON): `rekordbox.exe` 7.3.0 + 6.8.4 hold an "Update automatically" box in the intelligent-playlist dialog (offsets: Findings 2026-12-17). → kept as data (parse / serialize / JSON / `SmartRulesIn` / editor box), `0` only for new + converted lists, update without the field keeps the stored value; TM15; synthetic `AutomaticUpdate="1"` fixture rows for T1 / T4 / T7, T6 / T9 / T30 / T36 / T47 / T48 / T51 extended; 8b probe records meaning + new-list default.
3. **User package overstated fidelity** (Approval Summary "exactly like Rekordbox", mockup "The app will write exactly this" beside `Id="…"`): → Approval Summary Risks bullet (rule `Id` 0 + re-create on edit until the own writer, Cloud Sync delete + add, 8a FAIL → Option B, Task 4 → 10 error-toast window, restore undoes later changes, unknown box meaning); mockup example shows `Id="0"` and names the difference; mockup gains the box + a known-differences card.
- Also fixed in Step 8b (same step, not raised): it no longer says the probe "shows in the editor" — the new editor arrives with Task 10; 8b reads `SmartRules` from the tree route and edits through the Task 5 route.

## Approval Summary

- **What it does:** App smart playlists are saved in Rekordbox's own intelligent-playlist format — the same kind of library entry and rule text Rekordbox writes — so the app and Rekordbox share them both ways (with two differences until the planned own database writer exists, see Risks). On a USB stick they become normal playlists with the tracks matching at sync time — as in Rekordbox; sticks never hold rules.
- **What you'll notice:**
  - App smart playlists keep their rules after restarts and appear in Rekordbox.
  - Rekordbox's intelligent playlists open in the editor, rules included; their "Update automatically" setting is kept.
  - Editor with Rekordbox's fields and operators (My Tag, Color, Composer …), star, colour and My Tag pickers, the "Update automatically" box and a live match count; Bitrate, "weeks" and relative date ranges go (Rekordbox has none).
  - Duplicating copies the rules, not the whole library.
  - Smart playlists reach the stick with tracks; every sync refreshes them.
- **Risks:**
  - Until the own database writer exists, lists the app saves differ from Rekordbox's in two ways: the reference number inside the rules is 0 (Rekordbox writes the list's own number there), and every edit re-creates the list (new internal ID, same name and place). Rekordbox's Cloud Library Sync sees each edit as "deleted + added"; an edited list needs a new tick in Rekordbox's Sync Manager if you use it there.
  - The first check with Rekordbox decides whether Rekordbox accepts reference 0. If it does not, app smart playlists stay as today (rules lost at restart) and Rekordbox's lists stay read-only until the own writer lands — a separate plan that needs its own approval and a new encryption library, so it may never come.
  - Between two merges of this plan (Task 4 → Task 10), today's editor cannot save an existing smart playlist (error message, nothing changes); those PRs merge back-to-back.
  - The one-command restore brings back the automatic library backup and also undoes every other Rekordbox library change made after that backup.
  - What Rekordbox's "Update automatically" box does is not documented; the app keeps its value and a check with Rekordbox records the effect.
- **Defaults you accept with the "Freigeben" button:** until the own writer exists, saving re-creates a list (see Risks); checks with Rekordbox before three merges, done safely: PC offline, Rekordbox on a copy if it allows that, otherwise a script backs up your Rekordbox folder first and restores it afterwards — about 2–3 hours in all (30–60 minutes per check); rest: Implementation Plan → Gate decisions.
- **Scope:** 27 code / test files + 8 docs · 12 tasks · effort L · risk medium.
- **Rollback:** revert the task PR; saved lists stay valid Rekordbox lists; one command restores the automatic library backup (undoes later library changes too, see Risks).
- **Mockup:** see `## Mockup`.

## Mockup

### UI — mockup file
- [`docs/research/mockups/smart-playlists-rekordbox-format.html`](../mockups/smart-playlists-rekordbox-format.html) — five screens: tree menu; editor opening a Rekordbox list with its rules, "Update automatically" box, replace note, live count, read-only variant (decision 1); every value widget; save results; USB tooltip + stick snapshot. Top: research answer (what the app writes, `Id="0"` named), 5 gate decisions (decision 4 with sandbox + time); bottom: known differences + risks.

---

> ⛔ APPROVAL GATE — user `/approve` (→ `accepted_`) or `/reject "<reason>"` (→ `rework_`). The single sign-off: read `## Approval Summary` + `## Mockup`. After approval, nothing is re-researched.
> ↓ Stage 4 — `inprogress_`. `research-implement` builds each Task Queue item via 5 agents (Approach-Probe, Code, Standard-Review, Security-Review, Test-Coverage-Review, Doc-Sync) on a `routine/*` branch. You test + merge the branch yourself.

## PR Log

Stage 4. One row per task PR. `research-implement` appends; user notes merge after local testing.

| Task | Branch | PR | CI | Std Rev | Sec Rev | Test Cov | Doc Sync | Merged |
|---|---|---|---|---|---|---|---|---|
| 1 | `feat/smart-list-rules` | #177 | pass | pending | pending | pending | pending | 2026-12-26 |
| 2 | `feat/smart-list-evaluator` | #199 | pass | pending | pending | pending | pending | 2026-12-29 |
| 3 | `feat/smart-list-store` | not open yet | pending | pending | pending | pending | pending | — |
| 9 | `feat/smart-list-model-js` | not open yet | pending | pending | pending | pending | pending | — |
| 12 | `feat/rb-sandbox-helper` | #185 | pass | pending | pending | pending | pending | 2026-12-29 |
| … | `routine/<slug>-task-N` | #… | pass/fail | pass/fail | pass/fail | pass/fail | pass/fail | YYYY-MM-DD |

## Implementation Log

Stage 4 Code-Agent + Approach-Probe. Dated entries. What built / surprised / changed-from-plan.

### 2026-12-26 — Implementation (task 1)
- Built: `app/smart_list_rules.py` (model, `parse`, `serialize`, codecs, JSON, `from_app_criteria`), `tests/test_smart_list_rules.py` (T1–T9 + 2000 seeded random rules + 3000 damaged ones; 161 pass; 231 after the review fixes below), `tests/fixtures/rekordbox_smart_lists.json` (20 rules, now 49). 18 deliberate faults in the module, each one turns tests red. No caller yet, no behavior change.
- Surprised: `rating` with stars carries the filler `0` in the unused right value, "no stars" an empty string; both now come from `make_condition`. No plan / real-row contradiction found.
- Fixture = the plan's Step 1 since the PR #177 review: the 38 real rules (72 conditions) from `GET /api/playlists/tree`, run in-process on a library copy, + the #131 sample + 10 synthetic (first version: 9 rebuilt rules instead of the 38). Replaced: artist / genre texts, My Tag ids, NODE ids (ids keep sign + length). The 38 originals also came back byte-identical before anonymising (38/38, no `raw`).
- Deviation — My Tag ids in the fixture are made up too (the plan keeps them), NODE ids as well: task sheet, public repo. No real text holds an umlaut, `&` or quote sign → those stay synthetic, their spelling in Rekordbox stays unproven.
- Real rows vs plan: "no stars" exists in two spellings, `""` + `""` (2 rows) and `"0"` + filler `"0"` (1 row). Both are read as no stars and written back as stored; new conditions use the plan's `""`.
- Deviation — stricter than T6: any `<!` / `<?`, missing or extra attributes, namespace declarations, a byte order mark, text between elements (also U+00A0 / U+2028) and line breaks inside a value are refused, because they could not be written back unchanged.
- Deviation — `raw` also covers a known property with an unreadable value (e.g. `ValueUnit="week"`); it is decided by content, never by the client's claim. Task 4b must compare raw rows with the stored rule (TM4), `from_json` does not.
- Converter: unit never stored on an old date condition → read as days; `is` ratings between two stars rounded; BPM beyond 2 decimals and fractions of a second rounded (`<` / `from` up, `>` / `to` down = same tracks, `is` nearest); fraction of year / play count / rating cut off, because the old engine cut it before comparing — one report line per condition. `<` / `>` ratings on the 0-255 scale move to the star that keeps the same tracks (no line).
- Unproven, marked so in the code: escaped characters, absolute dates, `<NODE …></NODE>` for an empty rule, `Id="0"`, effect of `AutomaticUpdate="1"`.

### 2026-12-26 — Implementation (task 2)
- Built: evaluator (`track_test`, `evaluate`) + `LIVE_VIEW` / `xml_view` in `app/smart_list_rules.py`; live loader fills `AlbumArtist`, `OriginalArtist`, `MixName`, `ReleaseDate`, `DateCreated`; `_get_smart_playlist_tracks` delegates; `_parse_smart_rules`, `_apply_smart_rules`, `_check_condition` + tables removed from `app/live_database.py`. `xml_view` has no caller until Task 6. Tests T10–T14, T53, T55.
- Proof, library copy (5 075 tracks): 38/38 lists same track ids, same order, 13 983 memberships, 0 differences. Its rules use artist, bpm, duration, genre, grouping, myTag, rating only → date rules + the five new fields proven on the made-up library, not on real lists.
- Intended differences, made-up library (5 042 tracks, 49 rules, counts frozen before the change): 46 equal; "last 12 months" 2 019 → 2 059 (calendar months, 5 more days); "absolute dates" 0 → 1 489 and "every other property" 5 036 → 5 042 (properties the loader did not know matched nothing).
- Time, all 38 lists, three runs: copy 252 / 236 / 228 ms → 65 / 54 / 48 ms, worst p95 per list 15.8 → 6.1 ms; 50 000 made-up tracks 2.64 / 2.66 / 2.70 s (over the 2 s budget) → 0.98 / 0.97 / 1.02 s. Reason: a rule is prepared once per list, not once per track.
- Plan vs code: `app/duplicate_live_merge.py` used the removed helpers too (which lists a duplicate leaves) → moved to the same evaluator through `LiveRekordboxDB.smart_list_test`.
- Deviation — refused rules: `parse` is stricter than the old reader (missing attributes, > 100 conditions, …); such a list is empty + one log line. None in the copy (38/38 readable).
- Side effect: every live track row carries five more keys, all rows as JSON 3.46 → 3.99 MB on the copy.
- Review 2026-12-29, fixed: `xml_view` reads ratings 1–5 (stored by the app's own editor in XML mode) as stars, and the colour from Rekordbox's own `Colour="0x…"` when there is no `ColorID`; an unreadable value of a known property (`nan`, `31.12.2025`, empty range bound, negative day count) matches no track, before it could match the whole library; exception: an empty rating = no stars for every operator, as `encode_rating` / `decode_rating` have it; an album edit also updates `AlbumArtist` of the loaded track. Library copy again 38/38 lists equal to `main`.
- Open for Task 6: Rekordbox's XML attribute `Mix` is not read, `xml_view` takes the mix name from the app's own `Subtitle`.

### 2026-12-26 — Implementation (task 12)
- Built: `scripts/rb_sandbox.py`, `tests/test_rb_sandbox.py`, guide `docs/rekordbox-sandbox.md`. T57 + T58 green, T59 open (owner): never run with the real Rekordbox or on the real folders.
- Difference to Step 8.0: Rekordbox's settings (`rekordbox6/rekordbox3.settings` `masterDbDirectory`, `rekordboxAgent/storage/options.json` `db-path`) hold absolute paths, a plain copy would lead back to the real `master.db`. `probe` rewrites them inside the copy and refuses to start if they still point elsewhere; `backup` refuses a library at another place.
- Difference to Step 8.0: `restore` does not mirror in place, it swaps complete folders and keeps the replaced one → room for one more copy needed.
- Addition to Step 8.0 point 3: the app also needs `LMS_DATA_DIR` = `<copy>\Local\MusicLibraryManager`; its data folder ignores `LOCALAPPDATA`, the Tauri window looks for the session token there.

### 2026-12-29 — Implementation (task 9)
- Built: `frontend/src/utils/smartListModel.js` (23 properties, operators, units, `validateRule`, `ruleFromJson`, `ruleToJson`), `smartListModel.test.js` (T47), `tests/test_smart_list_model.py`. No view imports it yet; editor = Task 10.
- `tests/fixtures/smart_list_model.json` is written from `app/smart_list_rules.py`; Python suite compares it with the module, node suite with the model → change on one side alone = red. Rewrite: `python -m tests.test_smart_list_model`.
- Unedited condition goes back as stored (two spellings of "no stars", `raw`, vanished My Tag ids, `AutomaticUpdate`).
- Limits as in the backend: 100 conditions, 1024 characters per value, 64 KiB per rule. Playlist id unknown in the editor → longest one assumed, editor stops at most 10 bytes earlier.
- Open for Task 10: colour swatches (frontend holds several differing colour tables).

### 2026-12-29 — Implementation (task 3)
- Built: `app/smart_list_store.py` (`create`, `replace`, `edit_mode`), `UsbProfileManager.remap_playlist_id`, `tests/test_smart_list_store.py` (T15–T24 + more fault cases; 57 pass, against a stand-in for rbox). No caller, no route, no behavior change.
- Measured (rbox 0.1.7, own copy of the library, 338 playlists, 38 smart; all tables + `masterPlaylists6.xml` dumped before / after with pyrekordbox): create = 1 new row + 1 new XML node; replace = new row + node in, old row + node out, 6 siblings of the folder get a new `rb_local_usn` / `updated_at` and keep their `Seq`; `djmdSongPlaylist` 0 changes; besides these only the counter in `agentRegistry`. All 38 smart lists replaced one after the other with their own rule: order in the folder, name, image, folder and rule 38/38 equal, median about 0.4 s, 1 backup set. Restore of the set: `master.db`, `-wal`, XML byte-identical.
- Faults injected at each step of the real run (12 cases): up to the delete of the old list the rows, order and XML come back (siblings keep the new stamps). If the new list cannot be removed either, or the process dies between create and delete → both lists there. Process dies after the delete → new list there, but USB profiles still name the old id.
- Deviation — order of the steps. Plan / T16: create appended → delete old → move to the old `Seq`. Real run: `move` could no longer be undone after the delete (contradicts T17), and in folders whose `Seq` has gaps the result was in the wrong order twice and refused once. Now: create with the old `Seq` (rbox shifts the rest) → read back → delete old. `move` only when the old `Seq` is above count + 1 and the place differs; its failure = saved at another place, said so.
- Deviation — one more guard, `xml_unusable`: a `masterPlaylists6.xml` that rbox cannot write makes it end the whole process, after the row is already changed. So the file is opened for writing before every rbox write. Same crash on `move_playlist` with an unknown id → ids are looked up first; a parent that is no folder is refused (`bad_parent`).
- Deviation — a delete that reports an error although the row is gone counts as done: the new list is the only one left and is never deleted then.
- Backup sets lie beside `master.db` (plan, T20), because `backup_master_db` / `restore_master_db` know no other folder. The task note asked for `app_data_dir()`; that needs a change in `app/phrase_db_writer.py` and another rollback command in `## Migration Path`. Decided 2026-12-30: stays beside `master.db`, like `.phrasebak-` / `.mergebak-`.
- Follow-up 2026-12-30, three gaps closed: library unreadable before the first write → refusal `library_unreadable` (was a raw rbox error); old backup set that cannot be deleted → logged, write goes on; create fails while the old list is already gone → `SmartListWriteFailed`, outcome `unknown` (was `UnboundLocalError`).
- USB profiles after a replace: a file that cannot be read or saved gives `profiles_remapped=None`, never 0; a failed final check says so too. `_save_all` writes a temp file and swaps it in, so a write that breaks off keeps the old profiles.
- Unproven: whether Rekordbox itself accepts such a list and `Id="0"` (owner check 8a), the in-place path (the own layer does not exist, only a stand-in), two writers in two processes.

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
