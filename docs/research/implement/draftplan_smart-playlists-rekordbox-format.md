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
- 2026-12-02 — `research/exploring_` — explore phase 1 done (tiered codebase+web+synthesis × 11 OQs; PR #115 dump re-analysed, 3 probes on stubs)
- 2026-12-02 — `research/evaluated_` — research verified (5 deepened Findings incl. Rekordbox binary + own XML exports; adversarial 8 concerns; citation FAIL 1/73 → superseded → PASS; verifier PASS), Options A–D, Recommendation = C
- 2026-12-02 — `implement/draftplan_` — planning started (Option C; relative links fixed for the new folder)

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
- **Neighbour:** [evaluated_metadata-genre-normalization](../research/evaluated_metadata-genre-normalization.md) — genre rewrites change which tracks genre rules match; same case-sensitivity question (`:68`) as OQ9 → no conflict, cross-link.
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
