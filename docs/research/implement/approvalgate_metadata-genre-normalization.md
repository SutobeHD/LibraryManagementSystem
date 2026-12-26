---
slug: metadata-genre-normalization
title: Normalise / unify genre tags (canonical vocab + runtime fuzzy + growing alias map)
owner: tb
created: 2026-06-26
last_updated: 2026-12-26
tags: [metadata, library, normalization]
related: [metadata-name-fixer, smart-playlists-rekordbox-format]
supersedes: []
superseded_by: []
---

# Normalise / unify genre tags (canonical vocab + runtime fuzzy + growing alias map)

> **Caveman+ style.** Fragments, bullets. State = folder + filename prefix. One user gate: `approvalgate_`.

## Lifecycle

- 2026-06-26 — `research/idea_` — created from user request (genre unification question)
- 2026-06-26 — `research/drafting_` — Problem + Prior Art + Constraints + OQ + Research Plan filled (interactive agent)
- 2026-06-26 — `research/exploring_` — 6 parallel research agents (3 codebase map + 3 web: taxonomies / algorithms / prior-art) → Findings + Adversarial + Citation Quality
- 2026-06-26 — `research/evaluated_` — Options + Recommendation synthesised; Research-Verifier PASS (caveats: line refs agent-read, re-verify at draftplan)
- 2026-10-11 — `research/evaluated_` — ported from `origin/claude/genre-normalization-research-v8nsgu@7b463c3` on 2026-10-11 (branch never merged, doc existed only there). Content verbatim, state unchanged. Still open for draftplan: OQ1/3/5 decisions + `rapidfuzz` dep approval (OQ10) — not in `requirements.txt` as of 2026-10-11.
- 2026-12-26 — `implement/draftplan_` — plan written against `origin/main` @ `ccf09a5`; OQ1–10 answered; atlas + fixer engine reused, `rapidfuzz` + seed dropped
- 2026-12-26 — `implement/review_` — self-review; alias + `known` rules corrected after a second atlas probe → PASS
- 2026-12-26 — `implement/approvalgate_` — summary + mockup written; waits for the user. Library variant / free-text split not measured (Task 1)
- 2026-12-26 — `implement/approvalgate_` — PR #186 review: class order, non-Latin names, smart-list preview for every merge, timing figures corrected; the three user decisions unchanged

## Original Idea (verbatim — never edit)

<!--
Captured from user dictation 2026-06-26 (DE → EN paraphrase of intent, faithful to ask).
-->

User asks: do we have tools to unify / clean up genres? Real-world libraries carry many different spellings/variants of the *same* genre. User wants tooling to standardise them. Proposed approach: keep a big curated list of many genre names; make matching case-insensitive (capitalisation should not matter); recognise misspellings/typos so variants map onto one canonical genre — WITHOUT pre-storing hundreds of literal variant spellings (that would waste storage). User explicitly asks: is there a better approach than pre-storing hundreds of variants?

---

> ↓ Stage 1 — `drafting_`.

## Prior Art

- **Active sibling:** [inprogress_metadata-name-fixer](inprogress_metadata-name-fixer.md) — artist/title normaliser. Declares this topic out of scope at `:60`: *"Album/genre/year/label normalisation (separate topic; share infra later)."* Ships reusable infra: `app/metadata_fixer/{detector,schema,applier}.py`, sidecar SQLite undo-log (`metadata_fixer_log.db`), `db_lock()` write path, 4-layer safety (dry-run → per-item confirm → snapshot → undo). **No conflict — this doc IS the carved-out genre sibling.**
- **External — Lexicon DJ:** ships a dedicated *"Genre Cleanup"* tool: scans library for every distinct genre, user multi-selects variants and merges into one canonical; autocomplete suggests existing values; DB-backup before mass edit. ([lexicondj.com/manual/genre-cleanup](https://www.lexicondj.com/manual/genre-cleanup))
- **External — MusicBrainz Picard:** no built-in genre whitelist; standardisation via *Genre Mapper* plugin = user-defined alias→canonical replacement map (not a stored variant list). Folksonomy-tags gated against MB's curated genre vocab. ([Genre Mapper](https://github.com/rdswift/picard-plugin-genre-mapper), [genre docs](https://picard-docs.musicbrainz.org/en/latest/config/options_genres.html))
- **External — Rekordbox / Serato / Traktor / Mixed In Key:** genre is free-text, no normalisation/merge feature. Rekordbox dropdown = previously-seen values only. **No DJ app ships a fixed genre vocabulary → a bundled normaliser is genuinely novel.** ([Pioneer community](https://community.pioneerdj.com/hc/en-us/community/posts/22977636417817-Genres-in-Rekordbox))
- **External whitelist pattern:** [genre-tagger](https://github.com/svetixoxo/genre-tagger) = {one canonical per line} + runtime normalisation (lowercase, strip spaces/hyphens, re-check) — the canonical-vocab model in production; never stores the variant universe.

## Problem

Genre is a free-text string per track. Same genre arrives spelled many ways (`Drum & Bass` / `drum n bass` / `DnB` / `Drum&Bass`; `Tech House` / `tech-house` / `techhouse`; casing drift). The app's distinct-genre list groups by **exact, case-sensitive** string (`app/database.py:223-248`) → "Rock"/"rock"/"ROCK" become 3 genres; filtering, smart-playlists, Insights, and USB browsing all fragment. No dedup, no case-fold, no typo handling today. Cost of not doing it: messy genre menus on CDJ at the gig, split smart-playlists, useless genre stats.

## Goals / Non-goals

**Goals**
- Detect genre variants/typos and cluster them onto a canonical genre. **Metric:** key-collapse + fuzzy resolve ≥ 90% of true variant-dupes on a real library, near-zero wrong-merges at auto threshold.
- Case-insensitive by construction (capitalisation irrelevant) — directly answers the user's ask.
- **No variant-list bloat:** storage = canonical vocab + small alias map (grows from confirmed merges) + 1 FK/track. NOT hundreds of literal spellings.
- Non-destructive: keep raw genre, every merge reversible (undo-log). Dry-run preview before any write.
- Reuse metadata-name-fixer safety infra (share, don't reinvent).

**Non-goals**
- Auto-apply merges without user confirm. Never.
- Imposing an external taxonomy over the DJ's own genres (external seed = opt-in, editable).
- Folding subgenres into parents (`Tech House` must NOT become `House`).
- Audio-content genre *detection* (classifier) — separate topic.
- Filename rewrites (cascades into Rekordbox `Location`).

## Constraints

- **Genre stored as free string; distinct list = exact + case-sensitive grouping** — `app/database.py:229` (`genre_counts[t["Genre"]] += 1`), `:248` (list build). No normalisation anywhere on genres today. (verified 2026-06-26)
- **Inconsistency to resolve:** smart-playlist genre matching IS already case-insensitive (`.lower()` both sides) — `app/smart_playlist_engine.py:52` (field "4"=Genre), `:156-171` (string ops). So dedup list is case-sensitive but filtering is case-insensitive → split-brain. Normalisation must unify both.
- **Alias infra half-exists:** `MetadataManager` (`app/services.py:746-777`) already does alias→canonical mapping for `artists`/`labels`/`albums` — **genres absent** (`:752`,`:760` hardcode the 3 categories, no `genres`). Extensible: add a `genres` category + JSON-persisted map.
- **Genre change = 3-tier rewrite.** (1) file tags: ID3 `TCON` `app/audio_tags.py:90`, MP4 `©gen`, Vorbis `genre`, AIFF/WAV `:225`; (2) `exportLibrary.db` genre FK via `_get_or_create_genre` `app/usb_one_library.py:541`; (3) `export.pdb` rows `encode_genre_row` `app/usb_pdb.py:460`, table `T_GENRES=0x01` `:71`.
- **USB dedup is exact + case-sensitive** — `_get_or_create_genre` keys cache by exact name (`app/usb_one_library.py:544-547`, `get_genre_by_name` exact match). Genre id = u32 FK on every track row → a merge must rewrite all track FKs to the canonical id, then re-export.
- **USB PDB byte-verified** vs real F: drive (table order, per-table blank pages). A genre rename/merge re-runs the PDB writer → run `pytest tests/test_pdb_structure.py`. No incremental export — full rewrite.
- **Rekordbox flattens multi-genre destructively:** writes `Acid;Techno` → `Acid Techno` on analysis (new unwanted genre). Any write-back must decide multi-genre policy. ([Pioneer forum](https://forums.pioneerdj.com/hc/en-us/community/posts/115011563106-Multiple-genres-in-Rekordbox))
- **MusicBrainz genres are CC BY-NC-SA 3.0, NOT CC0** — supplementary data; commercial use needs paid MetaBrainz licence → **not bundle-clean** for a paid Rekordbox competitor. ([MB data licence](https://musicbrainz.org/doc/About/Data_License))
- **Bundle-clean seed sources:** Discogs *Electronic* styles (119, **CC0** — [data.discogs.com](https://data.discogs.com/)); ID3v1 genres 0-191 (public domain, legacy numeric decode map). Beatport ~36 genres + subgenres = best DJ structure but **no data licence** → use names as facts to curate, don't ship verbatim as "Beatport's list".
- **db_lock:** all `master.db` writers acquire `db_lock()` (`app/database.py:25-26`). Genre write routes must too.
- **New dep = Schicht-A decision** (`coding-rules.md`): `rapidfuzz==3.14.5` (MIT, C++ wheels, zero runtime deps) — pin + user approval.

## Dependencies

| Dep | Kind | Version | License | Schicht-A audit needed? | Why |
|---|---|---|---|---|---|
| rapidfuzz | py | 3.14.5 | MIT | yes | fuzzy match (token_sort_ratio/WRatio); C++ core, prebuilt wheels, 0 runtime deps |
| ~~python-Levenshtein~~ | py | — | GPL-2.0 | REJECT | GPL — license-incompatible with paid product |
| ~~jellyfish~~ (phonetic) | py | — | MIT | REJECT | metaphone/soundex = noise for short genre jargon; rapidfuzz covers typos |
| ~~sentence-embeddings~~ | py | — | — | REJECT | overkill; heavy unpinnable tree; alias map encodes the few real semantic links better |
| Discogs Electronic styles | data asset | 2019+ dump | CC0 | no (data) | optional bundled seed vocab (119 DJ-electronic styles) |
| ID3v1 genre table | data asset | static | public domain | no (data) | legacy numeric→string decode + flat staples |

**2026-12-26:** plan adds no dependency — `rapidfuzz` and the Discogs seed are not used (OQ2, OQ10 answers).

## Open Questions

1. Canonical vocab source v1: **user's own genres only** vs **bundled seed (Discogs Electronic CC0)** vs **hybrid** (learn-from-library + opt-in seed)?
2. Bundle a seed vocab in v1 at all, or learn-only (seed = later milestone)?
3. Multi-genre policy: support a list (`House; Disco`) or single canonical? What to write back given Rekordbox's `;`→space collapse?
4. Subgenre policy: encode parent→child (`Tech House`⊂`House`) but never auto-merge across the boundary — confirm the rule + how fuzzy is fenced from bridging them.
5. Write-back scope v1: `master.db` / app-state only (detect+remap), or also rewrite file tags + trigger USB re-export?
6. Fuzzy thresholds: `token_sort_ratio ≥ 90` auto-suggest / `80–90` review / `<80` unmatched — confirm + tune on a real library (short strings swing scores hard → bias to review).
7. Reversibility granularity: reuse `metadata_fixer` sidecar schema — per-merge vs per-run undo? Keep raw genre in a side field or only in undo-log?
8. Canonical identity storage: new `genres`/`genre_alias` tables in app state, vs overwrite the Rekordbox `Genre` field in place?
9. Consumers after normalisation: do smart-playlists / Insights / USB query **canonical** or **raw** genre? (resolves the case-sensitivity split-brain.)
10. `rapidfuzz==3.14.5` Schicht-A dep approval — yes/no.

**Answers (2026-12-26, planner):**

1. Own genres first; synonym source = bundled atlas, unique aliases only.
2. No extra seed. Atlas already ships; Discogs list dropped.
3. One genre per track. Values naming several genres are listed, never suggested, no merge offered on them here. Checked first, so `Acid;Techno` never lands on `Acid Techno`.
4. Never folded. Two names the atlas knows as different genres are never suggested as a pair, whatever the ratio.
5. `master.db` + file tags, tags only when the existing `write_tags_to_files` setting is on → user decision 1. Stick: next normal sync.
6. `difflib` ratio ≥ 0.85 = "check this", never pre-ticked. No auto threshold. Tune after Task 1.
7. Per run, reusing the fixer log. Old spelling stays in `before_value`.
8. In place, in the Rekordbox genre field. No new tables; learned aliases = pairs of non-reverted runs in the log.
9. Consumers unchanged; after a merge there is one string. Genre list keeps showing what is stored.
10. No. ~37 names, stdlib is fast enough (Findings 2026-12-26) → `rapidfuzz` not needed.

## Research Plan

- Agent 1 (codebase): genre data model, dedup, API, normalisation hooks → DONE
- Agent 2 (codebase): genre write/export paths (tags, exportLibrary.db, PDB) + merge/rename invariants → DONE
- Agent 3 (codebase+doc): frontend genre surface + reusable metadata-fixer infra → DONE
- Agent 4 (web): canonical taxonomies + bundling licenses → DONE
- Agent 5 (web): normalisation algorithms + storage schema + perf → DONE
- Agent 6 (web): DJ-software prior art + critique of user's variant-store idea → DONE

## Idea Verification

### 2026-06-26 — PASS
- Matches Original Idea: unify genre variants, case-insensitive, avoid storing hundreds of variants. ✓
- User's two instincts confirmed correct: (a) case-insensitive is right (= casefold stage-0); (b) don't store hundreds of variants — the canonical-vocab + alias model is BOTH smaller storage AND higher recall (Findings 2026-06-26 algorithms). The refinement is *how* to not store variants, not *whether*.
- No scope overlap with metadata-name-fixer beyond shared infra (explicitly sanctioned at sibling `:60`).

---

> ↓ Stage 2 — `exploring_` (autonomous).

## Findings / Investigation

### 2026-06-26 — codebase: data model + dedup
- **Codebase:** genre = free `str`/`None` per track (`app/database.py:114`, `app/main.py:327`). Distinct list built once at load by exact-string, case-sensitive `defaultdict(int)` accumulation (`app/database.py:223-229`) → sorted to `self.genres` (`:248`), same in `live_database.py`. `get_all_genres()` `:858`. Zero normalisation/case-fold/alias for genres. `_normalize_artist_name` exists for **artists** (`:274-296`, strips `NN - ` prefix) — pattern to mirror. `MetadataManager` alias map (`app/services.py:746-777`) supports artists/labels/albums, **not genres**.
- **Synthesis:** clean hook points = (a) extend `MetadataManager` with `genres` category, (b) add a canonical-key + alias layer between raw genre and `genre_counts`/`get_all_genres`.
- **Confidence:** high (refs verified 2026-06-26).

### 2026-06-26 — codebase: write/export paths + merge invariants
- **Codebase:** genre change must rewrite 3 tiers — file tags (`audio_tags.py:90` TCON / MP4 / Vorbis / AIFF), `exportLibrary.db` FK (`usb_one_library.py:541` `_get_or_create_genre`, exact-name cache `:544-547`), `export.pdb` (`usb_pdb.py:460` `encode_genre_row`, `T_GENRES=0x01` `:71`). USB dedup exact+case-sensitive. Genre id = u32 FK on every track → merge = pick canonical, repoint all track FKs, rewrite 3 tiers, drop orphan row. PDB byte-verified (table order, blank pages) → `pytest tests/test_pdb_structure.py`. No incremental export — full rewrite.
- **Synthesis:** detect/remap is cheap (in app state); the *write-back + USB re-export* is the expensive, risky half → phase it; default v1 to remap-in-app + dry-run, gate file/USB writes behind explicit apply.
- **Confidence:** high.

### 2026-06-26 — codebase: frontend + reusable infra
- **Codebase:** genre UI = BatchEditBar text input (`BatchEditBar.jsx:80-87`), SmartPlaylistEditor criterion (`:10`/field "4"), InsightsView top-genres stats (`:123-154`), RankingView hardcoded genre tag suggestions (`:9-14`). New "Genre Cleanup" view = mirror LibraryView/TrackTable styling (`text-ink-*`, `hover:bg-white/5`, `amber2`). Sibling `metadata_fixer` infra 100% reusable: 4-layer safety, sidecar SQLite (`schema.py`), 6-step atomic applier with `db_lock()`, frontend "I reviewed N" confirm gate. Genre-specific = the rule/cluster logic + canonical vocab.
- **Synthesis:** build `app/genre_normalizer/` as a sibling package; factor the apply/undo/schema as shared utilities.
- **Confidence:** high.

### 2026-06-26 — web: canonical taxonomies + licensing
- **Web:** No DJ app ships a fixed genre vocabulary (Rekordbox/Serato/Traktor/MIK all free-text) → bundled normaliser is novel. **MB genres = CC BY-NC-SA 3.0, not CC0** ([licence](https://musicbrainz.org/doc/About/Data_License)) → license landmine for paid product. **Discogs Electronic styles = 119, CC0** ([data.discogs.com](https://data.discogs.com/)) = best license-clean DJ-electronic seed. **ID3v1 0-191 = public domain** (legacy decode). Beatport ~36 genres + subgenres = best modern DJ structure, **no data licence** (names are facts, list isn't redistributable as a dataset). Spotify seeds deprecated 2024-11 + proprietary; Apple proprietary. ([Discogs blog](https://blog.discogs.com/en/genres-and-styles-on-discogs/), [Beatport genres](https://greenroomsupport.beatport.com/hc/en-us/articles/41043520429076-Beatport-Genres-Including-NEW-Open-Format-Genres), [ID3v1 list](https://en.wikipedia.org/wiki/List_of_ID3v1_genres))
- **Synthesis:** if bundling — hybrid: Discogs-Electronic (CC0) core + ID3v1 (PD) staples, curated/renamed against Beatport's two-tier structure. Skip MB/Spotify/Apple for bundling. But default v1 vocab = the **user's own existing genres** (their personal taxonomy); seed = opt-in enrichment.
- **Confidence:** high (a few counts from search snippets where pages 403'd — flagged).

### 2026-06-26 — web: algorithms + storage (answers the user's core question)
- **Web:** canonical-key pipeline = NFKC → `casefold()` → symbol-to-word (`&`/`+`→`and`, ` n `→`and`) → strip non-alphanumeric → collapse whitespace. `Drum & Bass`/`drum n bass`/`Drum&Bass` → `drumandbass` (free O(1) merge). Abbreviations (`DnB`→`dnb`) DON'T key-collide → need the alias table, not fuzzy. Fuzzy lib = **rapidfuzz 3.14.5 (MIT, C++)** beats GPL python-Levenshtein (license) and stdlib difflib (speed/scorers). Phonetic (jellyfish) = noise for genres; embeddings = overkill. **Storage proof:** {canonical_id FK per track + ~80-row vocab + ~200-400-row alias map} ≈ **15-30 KB** AND generalises to unseen variants; {pre-store hundreds of literal variants} = 5-10× larger AND still misses the next novel spelling. Perf trivial — you normalise the few hundred *distinct* strings, not 50k tracks (~24k comparisons, sub-second). ([rapidfuzz](https://pypi.org/project/RapidFuzz/), [casefold/NFKC](https://djangocas.dev/blog/python-unicode-string-lowercase-casefold-caseless-match/))
- **Synthesis:** pipeline = normalise-key → exact alias lookup → fuzzy vs vocab (≥90 auto-suggest / 80-90 review / <80 unmatched) → user confirm grows alias map. **This is the "better approach": smaller storage + higher recall + self-learning.**
- **Confidence:** high.

### 2026-06-26 — web: prior art + critique of user's idea
- **Web:** Lexicon DJ's "Genre Cleanup" = exactly this niche (scan distinct genres, manual multi-select merge, autocomplete suggestions, DB-backup first). Picard's Genre Mapper = alias→canonical map. genre-tagger = whitelist + runtime normalise. **None pre-store the variant universe** — all use canonical-vocab + runtime/alias. Critique of "store hundreds of variants": it's a denormalised cache of a function you can compute at runtime; rots on every new typo; doesn't generalise. **Top risks:** (1) subgenre collapse (`Tech House`→`House`); (2) multi-genre flattening + Rekordbox `;`→space; (3) destructive irreversible merge; (4) external taxonomy over personal one; (5) full USB re-export cost on mass rewrite. ([Lexicon](https://www.lexicondj.com/manual/genre-cleanup), [Picard Genre Mapper](https://github.com/rdswift/picard-plugin-genre-mapper), [DJ genre granularity](https://www.productlondon.com/how-to-categorize-genres-in-a-dj-library/))
- **Synthesis:** validates user's instincts (case-insensitive + don't store variants), refutes the storage *mechanism*; supplies the safe-merge guardrails.
- **Confidence:** high.

### 2026-12-26 — codebase refresh + matching measurement (planner)

- **Shipped since June:** `normalize_key` (`app/genre_atlas.py:58`: NFKC, casefold, `&`/`+`/`n` → `and`, accents + punctuation → space) and bundled atlas `app/data/genre_atlas.json` (301 genres, 1 002 distinct name/alias keys). `library_spelling` (`:438`) = user's own spelling first. Covers most of what OQ1/OQ2 wanted from a seed.
- **Shipped since June:** fixer applier + undo log + job runner (`app/metadata_fixer/applier.py:411`, `:608`; `service.py:423`) and tag backups (`app/tag_backups.py:210`, `:330`, `:370`). Applier restores Title + Artist only (`applier.py:99`); genre id → name lookup missing (`applier.py:290-301`).
- **Still true:** genre list groups by exact string (`app/live_database.py:657-685`, XML `app/database.py:578-604`). Smart rules compare casefolded (`app/live_database.py:1032`). Stick writer looks genres up by exact name (`app/usb_one_library.py:1970-1983`).
- **Matching measured** (one-off script on the bundled atlas, no library data; stdlib `difflib`):

| Question | Result |
|---|---|
| Atlas aliases that point to more than one genre | 42 of 1 002 keys (e.g. `Acid` → Acid House / Acid Techno / Acid Trance); 23 of them are also a genre's own name (e.g. `Ambient`) |
| Pairs of real, different genres with ratio ≥ 0.80 / 0.85 / 0.90 | 36 / 5 / 2 (e.g. `hard dance` ~ `hard trance`) |
| Random one-letter typos (262, names ≥ 5 letters) caught at ≥ 0.80 / 0.85 / 0.90 | 262 / 244 / 190, best hit = right genre every time |
| 40 / 300 / 1 000 distinct names vs. atlas | 42 / 318 / 1 307 ms |
| `techhouse` = `Tech House` via `normalize_key` | no; yes once spaces are dropped too |

  Typos are synthetic (one edit each) → real recall may be lower. The ms row covers names vs. atlas only, not library names among themselves.
- **Re-measured for the PR #186 review** (same atlas, prototype of the Step 1 rules, synthetic names, PC under load and limited to 2 threads → absolute times too high):

| Question | Result |
|---|---|
| Ordered pairs of atlas names / aliases that `normalize_key` joins into another genre's name (`Acid;Techno` → `Acid Techno`) | 80; all 80 become `several` with semicolon, comma, pipe, backslash; with `/` 78, the other 2 are atlas names themselves (`Juke / Footwork`, `Pop/Rock`) |
| Atlas names / aliases that contain a separator / would split into ≥ 2 atlas names | 5 / 3 |
| `normalize_key` of `Рок`, `Техно`, `テクノ` / of `Электро House` | empty for all three / `house` → wrong groups; four different keys with the Step 1 key |
| Atlas names / aliases that lose letters in `normalize_key` | 0 |
| 300 names, all pairs: vs. atlas + among themselves | 2 339 + 386 ms plain; 255 + 35 ms with `real_quick_ratio` / `quick_ratio` asked first, same hits |
| 1 000 names, same | 8 410 + 4 276 ms plain; 643 + 340 ms with the pre-check, same hits |
- **Library size, figures recorded by others, not re-measured:** 37 distinct genres (`docs/features/library.toml`, mytag notes, 2026-11-28, 5 042 tracks); 36 distinct, field filled 48.3 % (`docs/LIBRARY_ANALYSIS_HANDOVER.md:44`); 2 487 of 5 075 tracks carry a genre, 1 195 of them a name the atlas knows (`docs/features/metadata.toml`, genre-atlas notes, 2026-12-23). Case variants exist: exact vs. casefolded `is` = Hard Techno 312 vs 322, Trance 290 vs 291 hits (`inprogress_smart-playlists-rekordbox-format.md:201`).
- **NOT measured:** how many of the ~37 are pure spelling variants, how many free text. The command that would have copied and read the library copy was denied by the permission system; not retried another way. Task 1 delivers both numbers.

## Adversarial Findings

### 2026-06-26
- **Subgenre collapse:** fuzzy `token_sort_ratio("Tech House","House")` is high-ish → risk auto-folding distinct DJ subgenres. **Mitigation:** vocab treats subgenres as first-class canonicals; fuzzy fenced to never bridge two vocab entries; bias to review on short strings.
- **Multi-genre flattening:** track `House; Disco` — if collapsed to one, or written back, Rekordbox turns `Acid;Techno`→`Acid Techno`. **Mitigation:** decide OQ3 before any write-back; preserve separators; never silently flatten.
- **Destructive merge:** mass mis-merge unrecoverable. **Mitigation:** keep raw genre, reversible undo-log (reuse `metadata_fixer` sidecar), dry-run + per-cluster confirm, "I reviewed N" gate.
- **Personal vs external taxonomy:** bundled Discogs/Beatport names may not match this DJ's filing. **Mitigation:** default vocab = user's own genres; external seed opt-in + fully editable.
- **USB re-export cost:** mass genre rewrite forces full PDB/exportLibrary re-export (no incremental). **Mitigation:** stage merges, preview diff, confirm, export once — never auto-rewrite-then-export.
- **Parallel-writer race (inherited):** sibling doc found 0/85 `master.db` routes hold `db_lock()` — a fixer run can't gate other writers. **Mitigation:** acquire `db_lock()` on genre write routes; carry the broader retrofit as the sibling's parked task.

## Citation Quality

### 2026-06-26 — interactive-agent spot-check
- `app/database.py:223-229,248` genre dedup exact+case-sensitive — **PASS** (read 2026-06-26).
- `app/smart_playlist_engine.py:52` field "4"=Genre; `:156-171` case-insensitive ops — **PASS** (`:52` read; ops range agent-read).
- `app/services.py:746,752,760,775` MetadataManager, no `genres` category — **PASS** (read 2026-06-26).
- `app/usb_one_library.py:541` `_get_or_create_genre` exact-name cache — **PASS** (read 2026-06-26).
- `inprogress_metadata-name-fixer.md:60` genre = separate topic — **PASS** (read 2026-06-26).
- `app/audio_tags.py:90/225`, `app/usb_pdb.py:71/460` — **agent-read, not re-verified line-exact** — re-verify at draftplan (repo has documented line-drift; sibling doc needed a 892→1124 refresh).
- Web license claims (MB CC BY-NC-SA, Discogs CC0, ID3v1 PD) — **PASS** (cited official sources).

## Research Verification

### 2026-06-26 — PASS (with caveats)
- Open Questions coverage: storage model resolved (canonical+alias+fuzzy); vocab source, multi-genre, subgenre, write-back scope remain as numbered OQs for draftplan — appropriate.
- Internal consistency: codebase + algorithm + prior-art findings agree (canonical-vocab model). No contradictions.
- Citation quality: load-bearing codebase refs re-verified by interactive agent; 4 secondary refs (audio_tags/usb_pdb lines) flagged for draftplan re-verify.
- Adversarial concerns addressed: 6 surfaced, each with a mitigation that maps to an OQ or a safety layer.
- **Premise correction folded in:** MB genres are NOT CC0 (original assumption wrong) → bundling recommendation changed to Discogs-CC0/ID3v1-PD. Material, captured.

## Options Considered

### Option A — Detect-only report (dry-run, zero writes)
- Sketch: canonical-key + fuzzy over distinct genres → cluster report ("these 6 spellings look like one genre"), counts, suggested canonical. No mutation. New `GET /api/genres/normalize/scan` + read-only view.
- Pros: zero blast-radius; useful phase-0 ship; validates thresholds on real data.
- Cons: solves only "what's messy", user still merges manually.
- Effort: S
- Risk: low
- Prior-art match: Lexicon scan step

### Option B — Canonical vocab + runtime fuzzy + user-confirmed merge + undo  ★ recommended core
- Sketch: vocab = user's own genres (+ opt-in seed). Pipeline: normalise-key → exact alias lookup → fuzzy vs vocab (90/80 thresholds) → unmatched bucket → user confirms → merge remaps track→canonical + grows alias map. Reuses `metadata_fixer` sidecar undo + `db_lock` + 4-layer safety. `MetadataManager` gains a `genres` category.
- Pros: answers user exactly; smallest storage; self-learning; non-destructive/reversible; reuses proven infra.
- Cons: merge UI + write-back work; USB re-export cost on apply.
- Effort: M (app-state remap) → L (with file-tag + USB write-back)
- Risk: medium (mitigated by dry-run + confirm + undo)
- Prior-art match: Lexicon + Picard Genre Mapper

### Option C — Hand-curated alias table only (no fuzzy, no seed)
- Sketch: just the `MetadataManager` genres category; user types alias→canonical rules.
- Pros: tiny; deterministic; no new dep.
- Cons: no auto-suggest; doesn't generalise to typos/casing without manual rules; high manual effort.
- Effort: S
- Risk: low
- Prior-art match: Picard Genre Mapper (subset)

### Option D — Bundle external seed taxonomy (Discogs Electronic CC0)
- Sketch: ship a curated ~150-220 two-tier DJ vocab (Discogs-Electronic + ID3v1, Beatport-structured); map library onto it. Layer on top of B.
- Pros: rich modern subgenres out-of-box; consistent naming.
- Cons: imposes external taxonomy if not opt-in/editable; curation work; license care (Discogs/ID3v1 only).
- Effort: M (on top of B)
- Risk: medium (personal-taxonomy mismatch)
- Prior-art match: genre-tagger whitelist

### Option E — LLM-assisted classification
- Sketch: send genre (+ artist/title) to an LLM, ask for canonical.
- Pros: handles arbitrary mess.
- Cons: non-deterministic, opaque, latency/privacy, unauditable, overkill for a closed small vocab.
- Effort: M + tuning
- Risk: high
- Prior-art match: none in DJ tools

### Option F — User's literal "pre-store hundreds of variants" (strawman)
- Sketch: store every spelling/case/separator permutation per genre.
- Pros: simple lookups.
- Cons: 5-10× larger storage AND still misses the next unseen variant; brittle; must hand-add forever.
- Effort: S-M
- Risk: medium (rots over time)
- Prior-art match: none (anti-pattern)

## Recommendation

**Phased B**, with vocab = the DJ's own genres first, external seed (D) opt-in later.

Direct answer to the user: **yes, there is a better approach than pre-storing hundreds of variants.** Store a **canonical vocabulary** (one row per real genre) + a **small alias/synonym map that grows from your confirmed merges** + **runtime fuzzy matching** (rapidfuzz). A normalise-key (NFKC + casefold + separator-collapse) makes capitalisation and spelling/separator noise free; abbreviations/synonyms live in the alias map; typos are caught by fuzzy as *suggestions* you confirm. This is **smaller storage** (~15-30 KB vs a 5-10× larger variant table) **and higher recall** (generalises to spellings never seen), and it **learns** — exactly what Lexicon/Picard do, none of which pre-store variants.

Milestones: **M0** = Option A detect-only report (validate thresholds, zero risk). **M1** = Option B merge + undo, app-state remap, reuse `metadata_fixer` safety infra, `MetadataManager` genres category, `rapidfuzz==3.14.5` (Schicht-A approval). **M2** = write-back to file tags + USB re-export (gated, staged) and optional bundled Discogs-CC0 seed (Option D). Guardrails throughout: subgenres are first-class (never fold into parents), keep raw genre, reversible, dry-run + confirm, decide multi-genre policy (OQ3) before any write-back. Blocks commit: OQ1/3/5 decisions + dep approval (OQ10).

---

> ↓ Stage 3 — `implement/draftplan_`. `research-plan` fills Implementation Plan + Task Queue (Planner + Threat-Modeller + Migration + Perf-Budget + Test-Plan), Reviewer fills Review, then Mockup+Summary → `approvalgate_`.

## Implementation Plan

Lean version of "Phased B": reuse atlas key + fixer engine, no new tables, no new dependency. Line refs = `origin/main` @ `ccf09a5`.

### Scope
- **In:** genre report (groups, reasons, track counts, smart lists affected); user-picked merges; manual merge / rename (not for `several`); per-run undo; file tags per setting.
- **Out:** auto-merge; rewriting smart-list rules; splitting multi-genre values; clean-up on import; deleting empty genre rows; changes to the stick writer; genre detection from audio; track genre suggestions (= `genre-atlas`).

### Step-by-step
1. **Grouping, pure** — new `app/genre_cleanup.py`. Input: genre → track count, atlas, learned pairs. Per name one class, first match wins:
   - `several`: split at `;` `/` `,` `|` `\` gives ≥ 2 atlas names. No suggestion, no partner for any other name. Exception: the raw value (NFKC, casefold, separators kept, spaces around them ignored) is itself an atlas name / alias, e.g. `Juke / Footwork` → goes on below. Must come first: `normalize_key` turns separators into spaces.
   - `spelling`: same key, or same key without spaces.
   - `synonym`: atlas alias owned by exactly one genre and not itself a genre name, target present in the library.
   - `learned`: pair from an earlier, non-reverted genre run; newest pair wins, no chains.
   - `similar`: ratio ≥ 0.85, not both known to the atlas as different genres.
   - `known`: atlas name or alias without a partner in the library. Nothing to do.
   - `own`: rest (free text, names the atlas lacks). No suggestion.
   **Key** = own helper `genre_key` in `genre_cleanup.py` (`genre_atlas.py` stays read only): `normalize_key`, unless that drops a letter or digit (`Техно`, `Электро House`, `Søul`) → then NFKC + casefold with Unicode letters and their marks kept, other characters → space. Empty key (`!!!`) → `own`, never compared.
   Suggested spelling = most tracks; tie → atlas name. Only `spelling` + `learned` pre-ticked; not when only one of name and target has a separator (`Hard; Techno` → `Hard Techno`). Whole values only, blank ignored.
2. **Smart-list check** — one function: list of merges → per rule list with a genre condition, hits before / after, via the existing evaluator (`app/live_database.py:917`) on track views with the new genres. Used by the scan (suggested target, pre-ticked + unticked members) and by the preview route (what the user really chose: edited target, partial ticks, manual merge, all merges together). Case-only merges change nothing (`:1032`), others can. XML mode: field = "not checked".
3. **Applier knows Genre** — `RESTORE_COLUMNS` + `"Genre": "genre_id"` (`applier.py:99`); `_stored_value` resolves the id through a new facade lookup `get_genre_by_id`, twin of `app/database.py:1831`; `FixRequest.rule_id` optional (log column already nullable, `schema.py:140`).
4. **Service** — run kind `genre_cleanup` beside `RUN_KIND` (`service.py:39`); `run_apply` / `list_runs` / `is_fixer_run` take the kind; `JOBS` shared → one job at a time. After a job: genre list rebuilt (`app/database.py:1410`).
5. **Routes** — small router `app/genre_cleanup_routes.py` (hub file `app/main.py` gets the include only): scan, preview, apply; preview writes nothing. Revert / runs / jobs routes accept the second kind.
6. **View** — Utilities → "Genre Cleanup", next to Name Fixer (`frontend/src/main.jsx:206`), same look as `MetadataFixerReport.jsx`. Card warning = scan value until target or ticks change, then a new preview. Confirm dialog opens only with the preview of the full request; preview failed → error toast, no apply.
7. **Real-library check** on a copy: apply, reload, undo, column compare; Rekordbox shows the merged genre (user).

### Files touched
- `app/genre_cleanup.py`, `app/genre_cleanup_routes.py` — new
- `app/metadata_fixer/{applier,service}.py`, `app/database.py` (one lookup), `app/main.py` (include, kind) — edit
- `frontend/src/components/GenreCleanup.jsx`, `components/genreCleanup/genreModel.js`, `api/genreCleanup.js` — new
- `frontend/src/main.jsx`, `components/UtilitiesView.jsx` — edit
- `app/genre_atlas.py`, `app/live_database.py`, `app/tag_backups.py`, `app/audio_tags.py`, USB writers — read only

### Testing
- Pure grouping first (no DB), then applier round trip on a fake + on a library copy, then routes, then view model.

### Risks & rollback
- Unknown: does rbox `update_content_genre` match an existing genre by exact case? If not, `HARD TECHNO` → `Hard Techno` lands on the old row. Probe = first item of Task 2; fallback = set `genre_id` by exact lookup.
- Merged-away genre rows stay in `master.db` without tracks (same as today's edits, `app/live_database.py:1483-1486`). Whether Rekordbox lists them: unknown → Task 5.
- `app/database.py` is being worked on elsewhere → keep the edit to one method, rebase late.
- Rollback: Revert in the view per run; code = revert the PRs, no data format to undo.

## Threat Model

### Assets
- Genre field of every track, audio file tags, smart lists built on genres.

### Trust boundaries
- View → routes: names + count are untrusted; the server resolves tracks itself. Audio tags → report: free text, shown as text only.

### Threats (STRIDE-light)
| ID | Threat | Mitigation in plan | Test covers |
|---|---|---|---|
| H1 | Subgenre folded into another genre | Step 1: atlas fence, `several` first, key keeps non-Latin letters, `similar` never pre-ticked | T2, T3, T5, T20 |
| H2 | Ambiguous alias (`Acid`) picks a wrong genre | Step 1: unique aliases only | T4 |
| H3 | Track edited since the scan is overwritten | `expect_before` under `db_lock()`; count mismatch → 409 | T8, T11 |
| H4 | Rekordbox running during a write | existing 409 + abort check per track | T12 |
| H5 | Undo restores a wrong or no genre | Step 3: raw `genre_id` pre-image, read back | T7, T9 |
| H6 | Smart list silently loses tracks | Steps 2, 6: before / after for the final choice, from the preview route, in the confirm dialog | T6, T17, T21 |
| H7 | Call without session | `require_session` on every route, scan + preview included | T10 |
| H8 | Bad target name (empty, control chars, overlong), a name both source and target, or a `several` name as source | 400 in preview and apply, before any write | T13, T21 |
| H9 | Tag write damages a file | temp copy + swap + backup, `app/tag_backups.py:330` | T14 |
| H10 | Artist-merge run replayed as a genre run | kind check in revert | T15 |

### Residual risk
- User confirms a wrong merge: undo exists, later edits of those tracks are kept and reported as conflicts. Rekordbox started in the middle of a job: abort check runs per track, a small gap remains (same as Name Fixer).

## Migration Path

### Before → After
- Data shape today: free genre string, one Rekordbox genre row per spelling.
- After: same shape, fewer spellings in use. No schema, settings or file-format change.
- Existing data: untouched until the user applies a merge.

### Backfill / forward-compat
- No script. Undo log gains runs with note kind `genre_cleanup`; table layout unchanged.
- Old app reads new log: yes; `is_fixer_run` (`service.py:278`) ignores foreign kinds, so an old version cannot revert genre runs.
- Rollback: Revert per run, before downgrading.

### User-visible behavior during migration
- None. Sticks show old spellings until their next sync.

## Performance Budget

| Path | Budget | Measured today | Source |
|---|---|---|---|
| Scan, grouping part | ≤ 0.5 s @ 300 distinct genres | names vs. atlas + among themselves, with pre-check: 255 + 35 ms (643 + 340 ms @ 1 000), prototype under load. Without pre-check the budget is missed. First run (318 ms) = names vs. atlas only | Findings 2026-12-26 |
| Scan, smart-list part | ≤ 1 s @ 38 lists, 5 000 tracks | median 2.4–7.6 ms per list evaluation | `inprogress_smart-playlists-rekordbox-format.md:539` |
| Preview (smart lists for the chosen merges) | ≤ 1 s @ 38 lists, 5 000 tracks | not measured; same evaluator as the row above, two runs per list | Task 1 |
| Apply, database only | ≤ 50 ms per track | not measured | Task 2, on a copy |
| Apply with tags | job with progress, no fixed budget (backup copies the file) | not measured | Task 2 |

### Worst-case scenario
- Input: 50 000 tracks, 1 000 distinct genres. Counting 50 000 values = 2 ms; grouping ≈ 1.0 s with the pre-check (≈ 12.7 s without it, both under load) → ask `real_quick_ratio` / `quick_ratio` before `ratio`, each pair once.
- Impact: visible wait on scan, app stays usable (route runs in a worker thread).
- If exceeded: compare only names with the same first letter or length ± 2.

## API / UX Surface

### Backend (FastAPI)
- `GET /api/genre-cleanup/scan` — `require_session`; read only. `{genres, tracks_with_genre, groups:[{target, members:[{name, tracks, why, ticked}], smart_lists:[{name, before, after}]}], several:[…], own:[…], known:[…], write_tags}`.
- `POST /api/genre-cleanup/preview` — `require_session`; read only, allowed while Rekordbox runs. `{merges:[{from:[names], to}]}` → `{tracks, smart_lists:[{name, before, after}]}` for all merges together; same 400 checks as apply. `tracks` = the count the dialog shows and apply gets as `reviewed`.
- `POST /api/genre-cleanup/apply` — `require_session`, 409 while Rekordbox runs, single job. `{merges:[{from:[names], to}], reviewed}`; `reviewed` = track count shown; mismatch → 409. Returns `{job_id, total, write_tags}`.
- Changed: `GET /api/metadata-fixer/runs?kind=` (default unchanged), `POST …/revert` accepts both kinds, `GET …/jobs/{id}` unchanged.

### Frontend (React)
- New: `GenreCleanup.jsx`, `genreModel.js`, `api/genreCleanup.js`. Changed: Utilities tab list. After a job: `lms:library-tracks-changed` as other bulk edits do.

### Tauri (Rust commands)
- None.

### CLI / sidecar logs
- No new stdout markers.

## Telemetry

- `op=genre_cleanup_scan distinct=… spelling=… synonym=… similar=… several=… own=… ms=…` — counts only, no names. Gives the missing library numbers.
- `op=genre_cleanup_preview merges=… tracks=… lists_changed=… ms=…`.
- `op=genre_cleanup_apply run=… applied=… stale=… tags_failed=… ms=…`; same for revert.
- User: progress bar, result toast, run history with Revert.

## Test Plan

| ID | Layer | Test file | Case | Covers (Threat / OQ / Step) |
|---|---|---|---|---|
| T1 | py | `tests/test_genre_cleanup.py` | `HARD TECHNO`, `Hard-Techno`, `Hardtechno` → one group, target = most tracks | Step 1, OQ1 |
| T2 | py | same | `House` / `Tech House` / `Deep House` never grouped | H1, OQ4 |
| T3 | py | same | no two atlas genres suggested as a pair, over all 301; `similar` not pre-ticked | H1, OQ4, OQ6 |
| T4 | py | same | `Acid` gets no suggestion; `Ambient` stays itself; `DnB` → library's own spelling | H2, OQ1, OQ2 |
| T5 | py | same | `House; Disco` → `several`; `Acid;Techno` next to `Acid Techno` → `several`, not grouped, same for all 80 colliding atlas pairs; `Juke / Footwork` → `known`; `Hard; Techno` → `spelling`, not pre-ticked; `Loop Samples` → `own`; learned pair used, reverted pair not | Step 1, H1, OQ3, OQ8 |
| T6 | py | `tests/test_genre_cleanup_smart_lists.py` | case merge: hits equal; `tech-house` merge: before / after differ and are reported; edited target, partial ticks, manual merge of an `own` name, two merges hitting one list → numbers of that choice, not of the suggestion | Step 2, H6, OQ9 |
| T7 | py | `tests/test_metadata_fixer_applier.py` | Genre apply → revert: `genre_id` equal to pre-image | Step 3, H5, OQ7 |
| T8 | py | same | genre changed after scan → skipped as stale | H3 |
| T9 | py | same | genre edited after the run → revert leaves it, conflict counted | H5 |
| T10 | py | `tests/test_genre_cleanup_routes.py` | each route 401 without token | Step 5, H7 |
| T11 | py | same | `reviewed` ≠ current count → 409, nothing written | H3 |
| T12 | py | same | Rekordbox running → 409; starts mid-job → job stops, run revertable | H4 |
| T13 | py | same | empty / overlong / control-char target, name both source and target → 400 | H8 |
| T14 | py | same | tags on: tag written, revert gives the same bytes; tags off: file untouched | H9, OQ5 |
| T15 | py | same | artist-merge run id → 400; runs list separated by kind; second job → 409 | Step 4, H10 |
| T16 | py | `tests/test_genre_cleanup.py` | 300 names < 0.5 s target incl. names among themselves, wide CI margin; hits equal with and without pre-check; no import beyond stdlib | Perf 1, OQ10 |
| T17 | js | `components/genreCleanup/genreModel.test.js` | ticks, target edit, track sum, request body; changed choice drops the scan warning; no apply without a preview of the same request | Step 6, H6 |
| T18 | manual | library copy | scan numbers; smart-list time; apply + undo, all columns except USN / timestamps equal; ms per track without / with tags; old log still opens | Step 7, Perf 2–4, Migration |
| T19 | manual, user | Rekordbox | merged genre shown once, empty genres listed or not; stick after sync shows one entry | Step 7 |
| T20 | py | `tests/test_genre_cleanup.py` | `Рок`, `Техно`, `テクノ` → three `own`, no group; `Техно` / `ТЕХНО` → `spelling`; `Электро House` never with `House`; `!!!` / `???` → `own`, no group | Step 1, H1 |
| T21 | py | `tests/test_genre_cleanup_routes.py` | preview: numbers for an edited target; bad target or `several` source → 400; library file unchanged; answers while Rekordbox runs | Steps 2, 5, H6, H8 |

## Task Queue

- [ ] **Task 1 — Report (backend, no writes):** grouping, smart-list check, scan + preview route, log lines; record the real numbers here — covers Steps 1, 2, 5; tests T1–T6, T10, T16, T20, T21, T18 (scan part)
- [ ] **Task 2 — Engine knows Genre:** rbox case probe on a copy, column + lookup, optional rule id, timing — covers Step 3; tests T7–T9, T18 (apply part)
- [ ] **Task 3 — Apply + undo routes:** run kind, apply route, revert / runs for both kinds — covers Steps 4, 5; tests T10–T15
- [ ] **Task 4 — View "Genre Cleanup":** groups, manual merge, preview before confirm, progress, history — covers Step 6; test T17
- [ ] **Task 5 — Real check:** copy round trip, then user check in Rekordbox + on a stick — covers Step 7; tests T18, T19

## Review

**2026-12-26 — PASS** after one round of corrections. Self-review by the planning agent, no second reviewer.

- [x] Plan addresses all goals — recall metric (≥ 90 %) only checkable after Task 1
- [x] Plan matches `## Original Idea` — no scope-creep
- [x] Open questions answered or deferred
- [x] Prior Art referenced — no duplicated past work
- [x] Threat Model present + each threat has a test
- [x] Migration Path present + rollback documented
- [x] Performance Budget set + worst-case scenario documented
- [x] API / UX Surface enumerated for every layer touched
- [x] Telemetry defined for shipped behavior
- [x] Test Plan covers every Threat + every Step + every Perf row
- [x] Task Queue items are small + independently committable + reference Steps + Tests
- [x] Dependencies audited — none added
- [x] Risk mitigations defined
- [x] Rollback path clear
- [x] Affected docs identified — `docs/MAP*.md`, `docs/features/metadata.toml`, one changelog fragment per task

**Corrected in review (second atlas probe):**
- Ambiguous aliases counted per key (42), not per collision (53).
- A genre's own name now beats an alias of another genre.
- Class `known` added; without it `Juke / Footwork` counted as several genres.

**Corrected after the PR #186 review (2026-12-26):**
- `several` is checked first; before, `Acid;Techno` was a pre-ticked merge into `Acid Techno` (80 such atlas pairs). `Juke / Footwork` is now kept out by comparing the raw value.
- Own key for names that lose letters in `normalize_key`; before, all purely non-Latin names formed one pre-ticked group.
- Preview route; before, edited targets, partial ticks and manual merges had no smart-list numbers.
- Grouping time now includes library names among themselves; the budget holds only with the pre-check.

**Known gaps at the gate:** two genres joined by a separator where the atlas lacks one of them are not seen as `several` (shown as a normal name, never pre-ticked into a name without separator). Split of the ~37 library genres into spelling variants / free text not measured (Findings 2026-12-26). If Task 1 finds almost none, stop after Task 1.

## Approval Summary

- **What it does:** A new page lists every genre in your library and shows which names look like the same genre written differently. You choose what to merge. Nothing merges by itself.
- **What you'll notice:** "Genre Cleanup" next to Name Fixer, track counts per name, a warning when a smart playlist would change, and an undo button per run. Sticks change at their next sync.
- **Not known yet:** You have about 37 genre names. How many are only spelling variants could not be counted. The first step delivers that number; if it is tiny, we stop there.
- **What can go wrong:** You confirm a wrong merge (undo brings it back), or a smart playlist still looks for the old name (the numbers for your final choice are shown before you confirm).
- **Your decisions:**
  1. Also change the genre inside the audio files? Recommended: follow your existing "write tags to files" setting.
  2. Rename new imports automatically? Recommended: no, they show up in the report.
  3. Tracks naming several genres? Recommended: list them, leave them alone. The page then offers no merge for them, also not for a pair like "Hip-Hop / Rap".
- **Scope:** about 11 files, 5 tasks, effort M, risk medium because the library is written.
- **Rollback:** Undo each run on the page; no format changes.
- **Mockup:** see below.

## Mockup

### UI — mockup file
- `docs/research/mockups/metadata-genre-normalization.html` — groups with tick boxes, editable target name and smart-playlist warning on the left; a manual merge and the confirmation with the smart-playlist numbers of the final choice below; run history with Revert on the right; names without a suggestion below. Example numbers, not the real library.

---

> ⛔ APPROVAL GATE — user `/approve` (→ `accepted_`) or `/reject "<reason>"` (→ `rework_`). The single sign-off: read `## Approval Summary` + `## Mockup`. **Waiting for the user since 2026-12-26.**

## PR Log

_(Stage 4)_

## Implementation Log

_(Stage 4)_

---

## Decision / Outcome

_(Required by `archived/*` — filled at graduation.)_

## Links

- Code (2026-12-26): `app/genre_atlas.py:58`, `app/metadata_fixer/applier.py:99`, `app/metadata_fixer/service.py:39`, `app/live_database.py:644`, `app/database.py:578`, `app/usb_one_library.py:1970`, `app/tag_backups.py:330`; refs in Constraints + June Findings are from 2026-06-26
- Sibling infra: [inprogress_metadata-name-fixer](inprogress_metadata-name-fixer.md)
- External: [Lexicon Genre Cleanup](https://www.lexicondj.com/manual/genre-cleanup), [Picard Genre Mapper](https://github.com/rdswift/picard-plugin-genre-mapper), [rapidfuzz](https://pypi.org/project/RapidFuzz/), [Discogs data (CC0)](https://data.discogs.com/), [MB data licence](https://musicbrainz.org/doc/About/Data_License)
- Related research: metadata-name-fixer
- Supersedes: none
- Superseded by: none
