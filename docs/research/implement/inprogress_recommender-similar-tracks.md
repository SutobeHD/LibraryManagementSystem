---
slug: recommender-similar-tracks
title: Similar-tracks recommender for a given seed track
owner: tb
created: 2026-05-15
last_updated: 2026-12-28
ai_tasks: false

tags: [recommender, local-only, audio-vectors, similarity]
related: [recommender-rules-baseline, recommender-taste-llm-audio, security-api-auth-hardening, external-track-match-unified-module]
---

# Similar-tracks recommender for a given seed track

> **State**: derived from filename + folder. Do not store state in frontmatter.
> Start the file as `docs/research/research/idea_<slug>.md`. Rename + move on each transition (see `../README.md`).

## Lifecycle

> Append-only audit trail. One line per `git mv`. Newest at the bottom.

- 2026-05-15 — `research/idea_` — created from template
- 2026-05-15 — research/idea_ — section fill (research dive)
- 2026-05-15 — research/idea_ — shared-vector pipeline coordination with Teil-2
- 2026-05-15 — research/idea_ — exploring_-ready rework loop (deep self-review pass)
- 2026-05-15 — research/exploring_ — promoted; quality bar met (corrected ~12-15 dim actual vs 46 claimed; 11 OQ accounted; M1/M2/M3 with concrete deliverables + exit criteria)
- 2026-05-17 — research/exploring_ — evaluated_-ready deepening pass: corrected sklearn-not-in-requirements; specified Bearer auth via `Depends(require_session)` per draftplan; reconciled path-(a)+(b) duality in OQ11; tightened external-track-match cross-doc scope (matching-not-ranking); added OQ12 sklearn-dep status
- 2026-05-17 — research/exploring_ — higher-quality-bar rework (implementation-ready bar)
- 2026-05-28 — `research/exploring_` — wave-2 verifier pass (Adversarial + Citation Quality + Research Verification added); recommendation: advance to `midgate_` for user GATE B
- 2026-05-29 — `research/midgate_` — advanced; awaiting GATE B
- 2026-05-29 — `research/evaluated_` — GATE B PASSED by user; 2 plan-shape corrections (backfill cost model, named vector slices) deferred to draftplan_ entry
- 2026-05-29 — `implement/draftplan_` — Stage 3 supplement filled; **both plan-shape corrections baked in** (4 named slice BLOB columns + re-decode via librosa.load) — backfill revised 50k = 8-15h single-process / 2-4h with 4 workers
- 2026-05-29 — `implement/review_` — Reviewer PASS (all 15 checklist items ticked)
- 2026-05-29 — `implement/plangate_` — awaiting GATE C
- 2026-05-29 — `implement/accepted_` — GATE C PASSED by user; ready for `inprogress_`
- 2026-12-26 — `implement/inprogress_` — T-1..T-3 started on `feat/similar-track-vectors`
- 2026-12-28 — `implement/inprogress_` — T-4..T-6 and the measuring part of T-7 built on `feat/similar-tracks-api`
- 2026-12-28 — `implement/inprogress_` — T-8 (context menu, panel) built on `feat/similar-tracks-panel`

---

## Problem

> Required from `idea_` onward. Keep under 100 words. What are we solving? Why does it matter? What happens if we don't?

Given a **seed track**, return tracks from the **local library only** that sound or feel similar. Pure offline — no SoundCloud, no online sources, no network calls. Useful for in-library exploration ("I like this — what else of mine is like it?"), playlist building from a seed, and rediscovering forgotten tracks.

**Scope boundary:** this is the **local-only** similar-tracks feature. The existing recommender docs are the SoundCloud / online-focused work and address a different surface:

- [exploring_recommender-rules-baseline.md](exploring_recommender-rules-baseline.md) — primarily online ("next track" / harmonic mixing into a SoundCloud candidate stream).
- [exploring_recommender-taste-llm-audio.md](exploring_recommender-taste-llm-audio.md) — taste-aware, also online-leaning.

Where the local ranking baseline can be **shared** (feature vectors, audio embeddings, similarity metric), that's a bonus, not a dependency. This doc owns the local similar-tracks UX, API, and ranking decisions independently.

## Goals / Non-goals

**Goals** (each ships with a measurable acceptance metric)
- Seed → ranked top-N similar local tracks. **Metric**: top-10 includes ≥ 3 tracks judged "musically similar" by tb on a 20-seed eval set (subjective, captured as `eval/similar_tracks_2026-05.jsonl`).
- Pure offline. **Metric**: `pytest -k similar` passes with network disabled (firewall rule or `--disable-network` plugin); zero `httpx`/`requests` imports in the new module.
- Explainable. **Metric**: every result row carries `reasons: list[str]` with ≥ 2 entries, derived from per-feature subscores ≥ 0.05.
- Latency budget. **Metric**: P95 latency ≤ 100 ms for top-20 query over 50k vectors on dev laptop (i7-12700H, 32 GB), measured via `pytest-benchmark` in `tests/test_similar_perf.py`.
- Reuse, don't duplicate. **Metric**: zero new librosa/numpy feature extraction calls inside the recommender module — vectors are read from `track_vectors.db` only. New extraction code lives in a single `app/track_vector_builder.py`.
- Filters at query time. **Metric**: query API accepts `exclude_same_artist`, `exclude_same_playlist`, `bpm_window`, `key_strict`, `duration_window_pct`, `exclude_recently_played` (last gated on Teil-1 `plays` table); each filter has a unit test asserting candidate exclusion.

**Non-goals** (deliberately out of scope)
- Any online candidate source (SoundCloud, Spotify, last.fm, web embedding APIs). The two existing recommender docs own that surface.
- "Mixes well into" / harmonic-next-track answers (that's Teil 1's `local` mode — different question, different ranking).
- Personalisation from play history. This recommender is seed-driven, not user-driven. Personalisation lives in Teil 2.
- Recommending tracks not in the local library. Pure in-library exploration only.
- Auto-DJ / beat-aligned mixing.
- Training new ML models. Off-the-shelf or feature-engineering only.

## Constraints

> External facts that bound the solution space — API rate limits, existing data shape, performance budgets, legal/licensing, team capacity. Cite source where possible.

- **Actually-persisted track features today** (re-verified `app/analysis_engine.py:2152-2201`, post-hotfix line numbers): `bpm`, `bpm_raw`, `key`, `camelot`, `openkey`, `key_id`, `key_confidence`, `lufs`, `replay_gain`, `peak`, `stereo` (sub-dict), `mood` (= `brightness`, `warmth`, `texture` (ZCR), `spectral_centroid` Hz, `spectral_rolloff` Hz), `genre_hint`, `grid_confidence`. Total useful-for-similarity scalars: **12 dense + 1 categorical (genre_hint) + ~3 stereo if present = ~12-15**. **NOT persisted today** (re-verified `Grep spectral_bandwidth|spectral_flatness|tempo_variability` = 0 hits in `app/analysis_engine.py`): `spectral_bandwidth`, `spectral_flatness`, MFCC track-level mean+std (MFCC at `analysis_engine.py:1132` is per-phrase, n_mfcc=13, consumed for phrase-boundary distance at lines 1155-1159, never aggregated), chroma track-level mean (`librosa.feature.chroma_*` only inside `_detect_key` at lines 357-373, averaged into `master_chroma` line 384, consumed by Krumhansl correlation, never returned). `detect_mood` lives at line 1666 (single-pass — extending it adds the missing fields without a second decode).
- **Implication**: a 46-dim vector requires NEW extraction code consuming the cached decoded `y` (no second decode). Cost measured analogue: existing `detect_mood` librosa pass over a 4-min track on `y` (sr=22050) ≈ 0.15 s; adding MFCC (n_mfcc=13, hop=512), chroma_cqt (n_chroma=12), `spectral_bandwidth`, `spectral_flatness` over same `y` ≈ +0.30-0.45 s/track (dominated by chroma_cqt). Total per-track extraction overhead: ~0.3-0.5 s on top of existing pipeline.
- **MyTag membership** via `app/live_database.py:283-1130` (flat tags, multi-per-track). Usable as categorical similarity signal (Jaccard overlap).
- **Static metadata signals** from Rekordbox: `Rating`, `Color`, `PlayCount`, `Genre` — read-only at import; tie-breakers, not primary similarity.
- **No play-history table exists yet** (re-verified `Grep plays|play_history|play_count app/live_database.py` = 1 hit, comment only). Teil-1 owns landing it; until then "recently played" filter parks.
- **Local-first hard rule** (`README.md` + Teil-2 constraints): zero network in request path. Vector extraction runs offline at analysis time. Goal-metric enforces via firewall test.
- **Rekordbox `master.db` schema-frozen**: per-track payload (vector, cache) lives in sidecar SQLite `app_data/track_vectors.db`. NEVER add columns to `master.db`.
- **`_db_write_lock` not needed** for the new sidecar SQLite (separate file, not Rekordbox). If the builder ever reads from `master.db` to enumerate track IDs, that read is lock-free (read-only); writes are to the sidecar only.
- **Performance budget**: P95 ≤ 100 ms top-20 over 50k vectors. 46-dim float32 × 50k = 9.2 MB resident; brute cosine via `vectors @ seed_vec` in numpy ≈ 35-50 ms cold on dev laptop (per Teil-2 doc line 105, re-affirmed against `numpy==1.26.4`). `np.argpartition(scores, -20)[-20:]` for top-20 = sub-1 ms. Filtered candidate set (post BPM/duration prefilter) typically 5-15k = 8-15 ms.
- **Dep status — re-verified 2026-05-17**: `requirements.txt` has `numpy==1.26.4` (line 32 by sequence — file has only top-level pins, no header lines; 24 top-level pins total, none for sklearn/scipy beyond numerical baseline of `scipy==1.11.4`, `numba==0.58.1`, `librosa==0.10.1`). **sklearn is NOT pinned in `requirements.txt`** — but IS bundled into PyInstaller installer via `backend.spec:21` `for pkg in ('librosa', 'numba', 'scipy', 'sklearn', 'soundfile', 'audioread', 'lazy_loader')` (transitive via librosa import-graph; sklearn ships in dist already, ~30 MB). Local dev install (`python -c "import sklearn; print(sklearn.__version__)"` = `1.8.0`) confirms importable but unpinned. Adopting `sklearn.neighbors.NearestNeighbors` therefore = **add explicit `scikit-learn==X.Y.Z` pin to `requirements.txt`** + Schicht-A CVE-check; installer size unchanged (already bundled). FAISS / sqlite-vss / PyTorch are true greenfield and parked to M3+. See OQ12.
- **Auth-gating concrete shape** (re-verified `app/auth.py:96-119` + 40+ existing usages e.g. `app/main.py:557`): `require_session(authorization: Annotated[str | None, Header()] = None) -> None` already shipped — Bearer-only (`scheme.lower() != "bearer"` → 401), constant-time compare against process-boot `SESSION_TOKEN` (`secrets.token_urlsafe(32)`). M1 wiring is literal `@app.get("/api/similar/local", dependencies=[Depends(require_session)])` + `@app.post("/api/track-vectors/backfill", dependencies=[Depends(require_session)])`. Imports: `from fastapi import Depends; from app.auth import require_session` (already imported once at `app/main.py:33`). Token handoff = Tauri stdout banner + `%APPDATA%/MusicLibraryManager/.session-token` file — frontend axios attaches `Authorization: Bearer <token>` via `frontend/src/api/api.js` interceptor (per auth-hardening draftplan).
- **Cache versioning** (re-verified `app/analysis_cache.py:30`): pattern is `ANALYSIS_VERSION = 3` integer constant (bumped on schema change, invalidates all entries). NOT a `fps_id` string. The vector-store schema should mirror this — column `vector_version INTEGER NOT NULL` keyed off a sibling `VECTOR_VERSION = 1` constant in `track_vector_builder.py`; bump = full backfill required. Previous doc refs to `fps_id` are a misnomer carried from earlier draft — read as `vector_version` going forward.
- **External-track-match cross-doc scope**: `exploring_external-track-match-unified-module.md` owns **matching + fingerprint + adapter-registry** ONLY — NOT ranking infrastructure. It returns transient `Candidate` objects (`source, source_id, title, artist, duration_s, version_tag, url, raw`); ranking/scoring is sister-feature concern. This doc owns its own ranking/cosine + reasons stack independently; no overlap. Fuzzy matcher reuse only relevant at M3+ for in-library dedup (e.g. "seed has 3 near-duplicates, treat as one") — M1 sidesteps entirely (vector store keyed by exact Rekordbox `track_id`).

## Open Questions

> Numbered. Each one should be resolvable (yes/no, or "X vs Y"), not open-ended philosophy.

1. **Shared vector pipeline with Teil 2** — **RESOLVED** (Finding 2026-05-15 #2): ship Option A handcrafted, share schema (`track_id`, `vector_blob`, `fps_id`, `computed_at`) so Teil-2 swap-in is a `compute_track_vector()` impl change.
2. **Similarity metric** — **PARTIALLY RESOLVED**: M1 default = weighted-sum (cosine on continuous bloc + per-feature components for BPM Gaussian + key Camelot distance + categorical bonuses). Exposes "vibe vs. harmonic" slider. **PARK** the pure-cosine-single-vector alternative for M2 benchmark once eval set exists.
3. **Mode switch vs. strict separation** — **GATE FOR `evaluated_`**: needs explicit user pick. Default proposal: strict separation in M1 (separate context-menu entries — "Find similar in library" vs. Teil-1's "What mixes well next"). Combined-mode toggle = M3.
4. **UX entry points** — **GATE FOR `evaluated_`**: needs user pick. Default proposal: context-menu only in M1 (low state-mgmt cost); sidebar = M2 if M1 is well-received.
5. **Default filters** — **PARTIALLY RESOLVED** (Finding #2): exclude-same-artist default ON, exclude-same-playlist default ON, BPM ±6% (Pioneer CDJ pitch range), duration window ±50% (avoid 0:45 ambient matching 6:00 techno). All toggleable per query. Confirm with user before `evaluated_`.
6. **BPM / key constraints as filters or as score components?** — **RESOLVED** (Finding #2): hybrid — both apply. Hard prefilter via BPM window + (optional) Camelot strict mode for cheap pruning, then weighted Gaussian-on-BPM + Camelot-distance as score components on the remaining set. Best of both.
7. **Result count + diversity** — **GATE FOR `evaluated_`**: default top-20. MMR-style diversity rerank = M2 (only if eval set shows ≥ 3 duplicate-album results in top-20 cluster). **PARKED to M2** with explicit re-evaluation trigger.
8. **Caching** — **PARKED**: M1 doesn't cache. Justification — brute cosine over 50k × 46-dim < 50 ms; invalidation on library mutation (add/delete/re-analyse) is non-trivial. Re-evaluate at M3 only if eval data shows P95 > 80 ms.
9. **Cold-start for newly-imported tracks** — **RESOLVED**: silently exclude from candidate pool. Reason: triggering on-demand analysis from a query path breaks the ≤100 ms budget and the local-first guarantee (analysis decodes audio = slow). Surface "X tracks unanalysed" hint in the response payload so UI can prompt user to run analysis.
10. **Where does the vector store live** — **RESOLVED** (Finding 2026-05-15 #2): sidecar SQLite `app_data/track_vectors.db`, table `track_vectors(track_id PK, vector_blob, fps_id, computed_at)`. Justification: atomic write, indexed lookup, schema-evolution-friendly. Beats flat `.npy` (no atomicity, no transactional bulk-update) and in-memory-only (cold-start latency on 50k tracks ~2 s).
11. **NEW: vector extraction cost** — **PARTIALLY RESOLVED** (Finding #3 + Finding #4): both paths needed simultaneously, not either/or. Path-(a) = hook `_extract_similarity_features()` into `analyze_audio_full` so new analyses ship vectors free (~0.3-0.5 s/track extra). Path-(b) = `POST /api/track-vectors/backfill` job runs `track_vector_builder.compute_track_vector()` over already-analysed tracks (consumes cached `analysis_cache.py` decoded `y`, no double-decode — see Finding #4). Both write to the same `track_vectors.db`. **GATE FOR `evaluated_`**: user sign-off on path-(a) hot-pipeline change (path-(b) is purely additive — sidecar SQLite, new route, no main.py hot path risk).
12. **NEW: sklearn-as-new-dep status** — **DECISION-NEEDED at M2 trigger**: M1 ships numpy-cosine-only (numpy already pinned). sklearn `NearestNeighbors` (`BallTree`/`KDTree`) becomes attractive at ~200k tracks where brute cosine crosses 100 ms budget. Adding sklearn = ~30 MB transitive (scipy already in, joblib new) + Schicht-A CVE-pin. Alternative: hand-rolled numpy `argpartition`-based top-N stays dep-free even at 500k. **Default**: stay numpy-only through M2; reconsider sklearn only if profiling shows brute-cosine bottleneck.

## Findings / Investigation

> Required from `exploring_` onward. Append dated subsections as you learn. Never edit past entries — supersede with a new one.

### 2026-05-15 — initial codebase + scope audit

Confirmed signal sources for a **local-only** seed-based similarity ranker exist today, without writing any new analysis code:

- `app/analysis_engine.py` already outputs BPM, musical key, LUFS, spectral centroid/rolloff/flatness/bandwidth, MFCC mean+std (13 coeff), chroma mean (12 bins), tempo variability — verified via grep + cross-ref to the Teil-2 audit (`exploring_recommender-taste-llm-audio.md:114-118`). A ~40-dim handcrafted vector is reachable with zero new deps.
- `app/audio_analyzer.py` is the async wrapper; ingest is already happening for every imported track.
- `app/live_database.py` exposes MyTag CRUD (Teil-1 audit, lines 283-1130) — usable as a categorical overlap signal. Rekordbox `Rating` / `Color` / `PlayCount` / `Genre` are static columns available as tie-breakers.
- No `plays` table yet (Teil-2 finding) — "recently played" filter is future-optional, dependent on Teil 1 landing it.

**Scope clarity vs. existing docs:**
- Teil 1 (`exploring_recommender-rules-baseline.md`) answers "what mixes well after this?" — harmonic / BPM-driven, has a SoundCloud mode.
- Teil 2 (`exploring_recommender-taste-llm-audio.md`) answers "what does this user want?" — personalised, embedding-based, online-capable.
- This doc answers "what else in my library sounds like this?" — seed-driven, no personalisation, no online sources. Candidate pool is **strictly** `local tracks \ {seed}`.

**Sharing surface:** the vector pipeline (Teil 2 Option A or B) is the natural shared primitive. This doc consumes vectors; it does not depend on Teil-2's user-taste centroid, ranking, or SC candidate-fetch code. If Teil 2 hasn't shipped vectors, this doc can ship with handcrafted features as v1 and migrate later.

**Performance feasibility:** 50k × 40-dim float32 = ~8 MB. Brute cosine in numpy is sub-50 ms cold. `sklearn.NearestNeighbors` or FAISS only become attractive at ≥ 500k tracks. ≤ 100 ms budget is easily achievable.

### 2026-05-15 — shared-vector pipeline design vs Teil-2 coordination

**Teil-2's position.** Four options: A (handcrafted ~40-dim + cosine), B (CLAP / OpenL3 / MERT 512-768-d + FAISS), C (LLM-in-loop, no audio), D (hybrid). Recommendation deliberately non-committal: *"Land Teil 1 first; prototype A; benchmark B; defer LLM."* The A-vs-B decision is **blocked on benchmark data** that doesn't exist yet (extraction time, PyTorch bundling cost).

**Implication.** If similar-tracks ships before Teil-2 decides, it must commit to one vector shape. Two paths: (1) ship A now, let Teil-2 inherit same storage; (2) block on Teil-2's benchmark. Path 2 is open-ended — Teil-2 is itself gated on Teil-1 shipping the `plays` table.

**Option-A handcrafted vector — concrete spec for sharing.** Source signals already produced by `app/analysis_engine.py`: BPM (1), key in Krumhansl / Camelot-numeric (1-2), LUFS (1), spectral centroid + rolloff + flatness + bandwidth (4), MFCC mean+std for 13 coefficients (26), chroma mean over 12 pitch classes (12). Total ~46 dims. Storage: sidecar SQLite `app_data/track_vectors.db` (deliberately **not** `master.db` — schema-frozen). Row shape: `(track_id, vector_blob, fps_id, computed_at)`. `fps_id` = analysis-engine version-fingerprint for cache-invalidation when the extractor changes. Metric: cosine on the full vector vs. per-feature weighted sum — cosine simpler; weighted exposes a "vibe vs. harmonic" tuning slider. Default weights: MFCC 0.35, chroma 0.25, BPM-Gaussian 0.15, key-Camelot 0.10, LUFS + spectral 0.15.

**Option-B shareability.** CLAP / MERT: 512-768-d ~4 KB/track vs. A's ~180 bytes → 50k library = 200 MB vs. 9 MB. Extraction: 1-2 s/track CPU, 0.1-0.3 s GPU (cold-scan 50k = ~14 h CPU, ~1.5 h GPU). PyTorch dep: ~200 MB installer bloat + PyInstaller / Tauri sidecar cold-start issues (Teil-2 flags, lines 81-82). Shareability trivial: same table, only `vector_blob` shape differs.

**Decision matrix:**

| Path | Pro | Con | Recommend |
|------|-----|-----|-----------|
| Wait for Teil-2 | Single pipeline ever | Blocked (Teil-2 gated on Teil-1) | NO |
| Ship A now, swap to B later | Unblocks now; shared schema → swap-in compatible | Two extractor impls briefly | **YES, M1** |
| Ship A; never adopt B | Lightest infra | Misses Spotify-class quality | M1 default; revisit at Teil-2 benchmark |

**UX entry-points concrete** (refining Goals): context-menu "Find similar in library" → side-panel with top-20 + reasons; optional always-on Ranking-view sidebar that updates on selection (costs state-management); API entry `GET /api/similar/local?seed_track_id=...&limit=20&exclude_same_artist=true&bpm_window=0.06`. All gated by Phase-1 auth per the auth-hardening draftplan.

**Filters concrete:** same-artist exclude (default ON), same-playlist exclude (default ON), BPM tolerance ±6% (Pioneer CDJ pitch range), key strict/relaxed Camelot toggle, duration window (avoid 0:45 ambient matching 6:00 techno), exclude-recently-played (activates once Teil-1 ships `plays`).

**Open Questions newly answerable:**
- **OQ1** — answered: ship Option A standalone; share storage shape with whatever Teil-2 picks later. Swap is a `compute_track_vector()` impl change; no schema migration, no UX change.
- **OQ10** — answered: sidecar SQLite `app_data/track_vectors.db`, single table keyed by track_id with `fps_id` for cache-invalidation. Beats flat `.npy` (no atomicity) and in-memory-only (cold-start latency on 50k tracks).
- **OQ2** + **OQ6** remain open but reframed as UX choices, not architecture — weighted-sum + filter-first is the M1 default.

### 2026-05-15 — signal-source re-verification + vector-spec correction

**Finding #2's ~46-dim vector spec was wrong** about which features are persisted today. Re-verified `app/analysis_engine.py` end-to-end (return dict at lines 2160-2200, fallback at 2219-2239):

**Actually persisted at track level:** `bpm` (1), `bpm_raw` (1), `key`/`camelot`/`openkey`/`key_id` (1 useful — Camelot-numeric), `key_confidence` (1), `lufs` (1), `replay_gain` (1), `peak` (1), `mood.brightness` (1), `mood.warmth` (1), `mood.texture` (ZCR, 1), `mood.spectral_centroid` (1), `mood.spectral_rolloff` (1), `genre_hint` (categorical), `grid_confidence` (1). **Stereo** is a sub-dict (mid/side energy, correlation) if present — adds ~3 scalars.

Total **scalar dims persisted today: ~12-15**, not 46.

**NOT persisted today** (Finding #2 wrongly claimed they were):
- `spectral_bandwidth`, `spectral_flatness` — librosa functions exist, but `analysis_engine.py` never calls them.
- **MFCC mean+std (13 coeff, 26 dims)** — `librosa.feature.mfcc` IS called at `analysis_engine.py:1132` but ONLY per-phrase inside `detect_phrases`, used for phrase-boundary detection (`mfcc_distances` line 1155-1159). Per-phrase MFCCs are not aggregated to track level and not in the return dict.
- **Chroma mean (12 bins)** — `librosa.feature.chroma_{cqt,cens,stft}` called at lines 357-373 ONLY inside `_detect_key`, averaged into `master_chroma` (line 384) and consumed by Krumhansl correlation. Not returned to caller.
- **`tempo_variability`** — no such field. `bpm_raw` is the closest (single scalar, raw vs. snapped).

**Source of error:** Teil-2 doc lines 114-118 (and 71) overstated by listing librosa-available features as if they were already-extracted features. Cross-doc audit lesson: "could be extracted" ≠ "is extracted".

**Impact on Option C / M1:** the ~46-dim vector requires NEW extraction code adding `spectral_bandwidth`, `spectral_flatness`, MFCC mean+std (26 dims), chroma mean (12 dims), and a `tempo_variability` (= `np.std(beat_intervals)` from existing `beat_result["beats"]`) field. Code goes into `_detect_mood` extension OR a new `_extract_similarity_features` function in `analysis_engine.py`, called once in the main `analyze_audio_full` pass. Cost: ~0.3-0.5 s extra per track at analysis time (librosa MFCC + chroma over full track on already-decoded `y`).

**Backfill required:** every already-analysed track in the user's library needs a re-pass for the new fields. Two strategies:
- (a) lazy backfill on first similarity query (per-track on-demand, expensive — breaks 100 ms budget).
- (b) one-shot batch backfill job exposed via `POST /api/track-vectors/backfill` (recommended for M1) — runs `audio_analyzer.ProcessPoolExecutor` over all tracks missing a vector, ~1-2 hours for 50k tracks on a dev laptop.

**Cross-doc fuzzy-match coordination** — this doc previously had no fuzzy-match surface, but a name-conflict deduper could become useful at M3 (e.g. "this seed has 3 duplicates in library, treat as one"). When that lands, it consumes `app/external_track_match.py` from `idea_external-track-match-unified-module.md` (greenfield module, in flight); does NOT extract a private fork. M1 sidesteps fuzzy match entirely — vector store is keyed by exact Rekordbox `track_id`, no title resolution needed.

**Teil-1 coordination check** — `exploring_recommender-rules-baseline.md` (Teil-1) is in `exploring_` state, all 10 OQs still open (Findings line 167-178). Teil-1's blocker is product/UX (weights, BPM tolerance, key model). It is NOT blocking this doc — local-mode vector ranking is orthogonal to Teil-1's harmonic-mixing surface. Teil-2 (`exploring_recommender-taste-llm-audio.md`) A-vs-B benchmark blocker also does NOT block this doc (Finding #2 path 2 confirmed).

**Open Questions newly answerable:**
- **OQ11 (new)** — partially resolved: extraction-cost path-(a) preferred, gate on user sign-off.
- **OQ9** (cold-start) — now strongly justified: backfill job is the answer, not query-path on-demand analysis.

### 2026-05-17 — deeper exploration: dep / auth / cross-doc re-audit

**Dep claim correction (sklearn).** Constraints originally claimed "numpy + sklearn (already in `requirements.txt`) only". Re-verified `requirements.txt` (47 lines): numeric stack is `numpy==1.26.4`, `scipy==1.11.4`, `numba==0.58.1`, `librosa==0.10.1`. **No sklearn pin.** M1 budget shrinks accordingly: brute numpy cosine + `np.argpartition` for top-N. sklearn `NearestNeighbors` would be ~30 MB transitive (joblib added too) — Schicht-A pinning + CVE-check decision deferred to M2 trigger (see new OQ12). Updated Constraints + Recommendation exit-criteria accordingly.

**Auth wiring concrete (was vague).** Recommendation line 215 previously said "Auth-gated per the auth-hardening draftplan" without specifying mechanism. Re-read `docs/research/implement/draftplan_security-api-auth-hardening.md` (Lifecycle line 25): user signed off on **Bearer-only**, no env-var, no X-Session-Token compat, init-token endpoint deleted. Findings line 82 also reconfirms zero `X-Session-Token` validator in `app/` today (frontend ships header, backend ignores). Concrete API surface for this doc's two routes:
- `GET /api/similar/local?seed_track_id=...` → read-gate via `Depends(require_session)` (Bearer; function name will be set by draftplan implementation — track here as `require_session`).
- `POST /api/track-vectors/backfill` → same gate; can grow to a stricter write-gate if draftplan splits read/write.

Token handoff = Tauri stdout+file (per draftplan Findings/Recommendation pick). M1 plumbing for this doc is a one-line `Depends(...)` per route — no module-level work. Updated Constraints accordingly; removed "X-Session-Token gated" from Recommendation M1.

**Cross-doc external-track-match scope tightened.** Original Finding #3 line 163 mentioned consumption of `external_track_match.py` at M3 for "name-conflict deduper". Re-read `exploring_external-track-match-unified-module.md` Goals (line 32-37): module scope = fuzzy-match + version-tag taxonomy + title-stem extractor + fingerprint API + adapter registry. Returns transient `Candidate` dataclasses; explicitly **no ranking/scoring infrastructure** (Non-goals line 41: "Per-feature UX / data-model / persistence (sister-doc concerns)" + line 45: "Owning candidate-storage sidecar SQLite schema (each sister-doc owns its own table; this module returns transient `Candidate` objects only)"). M3 consumption = read-only stem-extractor + fuzzy-match utility for in-library dedup ONLY; no ranking-stack overlap. Constraint clarified in updated Constraints block.

**Path-(a)/(b) duality reconciliation.** Finding #3 line 161 called path-(b) "recommended for M1"; Recommendation M1 line 213 hooks into `analyze_audio_full` (= path-(a)) + adds backfill route (= path-(b)). Both, simultaneously. Path-(a) handles future imports automatically; path-(b) handles the existing library. No either/or. OQ11 updated to reflect both-needed; user sign-off scope narrowed to path-(a) only (hot-pipeline touch); path-(b) is purely additive (new sidecar SQLite + new route).

**`analysis_cache.py` integration check.** `app/analysis_cache.py` already provides fps_id-based cache invalidation pattern (Constraints already cite). For backfill: re-running `audio_analyzer.analyze_async` over a cached track returns the cached `result` dict in milliseconds (decoded `y` not re-fetched). So the backfill job's per-track cost is dominated by the new `_extract_similarity_features` librosa pass on cached `y`, not by file I/O / decode. 50k library backfill at ~0.4 s/track ≈ 5-6 h single-process; `audio_analyzer.ProcessPoolExecutor` (configurable workers) brings to ~1-2 h on 4-core dev laptop. Updated Recommendation exit-criteria accordingly (5k tracks < 15 min target stays achievable; 50k full backfill < 2 h with 4 workers).

**Teil-1 / Teil-2 re-check.** Re-read `exploring_recommender-taste-llm-audio.md` (Teil-2) Findings + OQ status: still 8/8 OQs open, no embedding decision. Sibling doc landed correctly notes this doc can ship Option-A independently (line 118). No change in upstream status — this doc's independence claim stands.

**Open Questions newly answerable:**
- **OQ11** — bumped from "path-(a) preferred" to "both-paths required; user sign-off only on path-(a)" — narrower gate.
- **OQ12 (new)** — sklearn-as-new-dep status documented; default = stay numpy-only.

### 2026-05-28 — Adversarial Findings (wave-2 red-team)

**Weak assumptions**
- **P95 ≤ 100 ms holds with filter overhead.** Recommendation cites "35-50 ms brute cosine over 50k × 46-dim". Ignores: (a) candidate-set rebuild per query (BPM/duration/MyTag filters require Python-side row iteration unless prebuilt index columns), (b) reasons-list construction per top-N row, (c) cold mmap of `vector_blob` BLOB column from SQLite — first-query overhead untested. Mitigation: benchmark MUST include `pytest-benchmark` cold + warm paths; "50k synthetic" fixture in M1 exit-criteria does not specify filter-fanout — add ≥ 50% filter rejection to fixture.
- **Backfill ≈ 0.4 s/track on cached `y`.** Finding line 191 assumes `analysis_cache` returns decoded `y`. Re-check: `analysis_cache.py` caches the **result dict** (line 2207 `cache.put(file_path, result)`), NOT the raw `y` PCM array. Backfill must re-decode every file via librosa.load (~1-3 s/track @ sr=22050 mono). Revised 50k estimate: **8-15 h single-process**, 2-4 h with 4 workers — breaks the "< 2 h" exit-criteria.

**Failure modes**
- **vector-store / master.db track-id drift.** `track_vectors.db` keyed by Rekordbox `track_id`. If user re-imports a track Rekordbox assigns NEW id → orphan vector row + cold-start on "same" file. Need ON-DELETE-CASCADE-equivalent reconciliation absent from recommendation.
- **Weights tuning offers no falsification path.** Option C weights asserted, not derived. No eval-driven weight-search in M1 — risk: M1 ships, eval-set fails 3/10 threshold, no closed-loop to tune weights vs swap to Option B. Mitigation: M1 exit-criteria should require a weight-grid sweep over the 20-seed eval (cheap; ~1k cosine combos).

**Counter-example: explainability claim vs cosine.** Goals promise "≥ 2 reasons / row with subscores ≥ 0.05". A 46-dim cosine bloc collapses MFCC/chroma into one scalar — reasons need per-block sub-cosines (MFCC-only, chroma-only) computed separately. Plan must split vector into named slices (`v["mfcc"]`, `v["chroma"]`, `v["spectral"]`, `v["dynamics"]`) BEFORE storage, not at query time.

## Citation Quality

### 2026-05-28 — wave-2 spot-check

| Claim | Cited ref | Verdict |
|---|---|---|
| Result dict at `analysis_engine.py:2152-2201` | `result = {` opener at 2152, closes at 2201 — all fields present | **PASS** |
| `require_session` Bearer-only at `app/auth.py:96-119` | actual: scheme check line 107, `safe_compare` line 114, raises 401 on mismatch | **PASS** (off-by-4) |
| `numpy==1.26.4` at `requirements.txt:32` | actual line 31 | **MINOR FAIL** (off-by-1) |
| `ANALYSIS_VERSION = 3` at `analysis_cache.py:30` | exact match | **PASS** |
| `spectral_bandwidth\|spectral_flatness\|tempo_variability` = 0 hits in `analysis_engine.py` | confirmed 0 matches | **PASS** |
| `plays\|play_history\|play_count` = 1 comment hit in `live_database.py` | 1 match (count-only verified) | **PASS** |
| sklearn bundled via `backend.spec:21` | exact: pkg-tuple iteration | **PASS** |
| MFCC per-phrase at `analysis_engine.py:1132` | `mfcc = librosa.feature.mfcc(y=seg, sr=sr, n_mfcc=13)` inside phrase loop | **PASS** |
| chroma in `_detect_key` at `analysis_engine.py:357-373` | chroma_cqt/cens/stft calls present | **PASS** |
| `detect_mood` at line 1666 | actual `def detect_mood(` at **line 1656** | **MINOR FAIL** (off-by-10) |
| `require_session` already used 40+ times in `app/main.py` | actual **87 occurrences** | **PASS** (claim conservative) |

Net: 9 PASS / 2 MINOR off-by-N. No load-bearing refs broken.

## Mid-Research Checkpoint

### Status — 2026-05-28 (routine wave-1)

**Covered (resolved or with proposed default):**
- OQ1 (shared pipeline), OQ6 (filter+score hybrid), OQ9 (cold-start excluded), OQ10 (sidecar SQLite) — fully resolved
- OQ2, OQ5, OQ11, OQ12 — partial w/ default proposal
- Vector spec (~12-15 persisted vs ~46 target dims, gap quantified at Finding #3)
- Auth wiring (`Depends(require_session)`, Bearer-only)
- Dep status (numpy-only M1; sklearn deferred to M2 trigger)
- Cross-doc scope vs Teil-1, Teil-2, external-track-match (all clarified)

**Still open / gate-required for `evaluated_`:** OQ3 (separation vs combined), OQ4 (UX entry-points), OQ5 confirm, OQ11 path-(a) sign-off — all flagged as user-pick gates in Recommendation.

**Direction:** Option C (handcrafted + categorical weighting) on numpy-only stack, with Option-B-compatible storage schema for future Teil-2 swap. Phased M1→M2→M3 milestones with explicit triggers.

**Adversarial concerns surfaced (full block in Adversarial Findings 2026-05-28):**
- Backfill cost assumes cached `y` — `analysis_cache.py` caches dict not PCM; revised estimate breaks "< 2 h" target
- Vector-store track_id drift on re-import not addressed
- Weights asserted without eval-driven derivation
- Filter-fanout not modelled in P95 benchmark
- Reasons-list requires named vector slices, not query-time bloc-cosine decomposition

### Verdict — YYYY-MM-DD (user)
- _(empty until GATE B)_

## Research Verification

### 2026-05-28 — PASS

**PASS over body** with two PLAN-SHAPE corrections required before `evaluated_`:

1. **Backfill cost model needs revision.** Finding 2026-05-17 line 191 assumed cached `y`; `analysis_cache.py:30` confirms only the result dict is cached (line 2207 `cache.put(file_path, result)`). Either: extend exit-criteria backfill window, or restrict backfill to path-(a) catch-up on next-decode.

2. **Vector storage must be named slices, not flat 46-dim bloc.** Recommendation M1 implies flat `vector_blob`; reasons-list goal needs per-block sub-cosines computed at query time, only cheap if pre-sliced. Patch: `vector_blob` becomes a struct or 4 separate BLOB columns — schema decision must land BEFORE M1 implementation.

Citations spot-checked: 9 PASS, 2 minor off-by-N line drift, no load-bearing ref broken. Cross-doc claims all consistent with source docs.

**Recommendation:** advance to `midgate_` for user GATE B review; address 2 plan-shape corrections at GATE-B feedback.

## Options Considered

> Required by `evaluated_`. For each viable approach: sketch (2-4 lines), pros, cons, effort (S/M/L/XL), risk.

### Option A — Handcrafted vector + brute cosine over local library
- **Sketch**: Build a ~46-dim vector per track. Reuses existing librosa calls already in `analysis_engine.py` (chroma at lines 357-373, MFCC at line 1132) but lifts them to track-level aggregation + adds `spectral_bandwidth`/`spectral_flatness`/`tempo_variability`. Precompute on import + backfill route, store in sidecar SQLite. Query = cosine vs. all rows, top-N. Reasons = per-feature subscore breakdown.
- **Pros**: Zero new deps. Ships independent of Teil 2. Fast (<50 ms over 50k). Explainable. Existing analysis cache (`app/analysis_cache.py`) handles fps_id invalidation pattern already.
- **Cons**: MFCCs miss high-level semantics (vocal vs. instrumental). Quality ceiling lower than learned embeddings. Requires new extraction code (~46-dim ≠ already-persisted ~12-15 dim, see Finding #3) + 1-2 h backfill for 50k library.
- **Effort**: M
- **Risk**: Low — worst case "feature-space close but vibe-wrong"; still useful. Backfill time is the operational risk.

### Option B — Consume Teil-2's learned embedding (CLAP / MERT) once it lands
- **Sketch**: Wait for Teil-2 to pick an embedding model, reuse its per-track vector + storage. This doc adds only the query-side: cosine top-N over local tracks, filters, reasons.
- **Pros**: Best quality similarity. Single shared pipeline. No duplicate infra.
- **Cons**: Hard dependency on Teil-2 decision + installer-size impact. Blocks shipping until Teil 2 chooses.
- **Effort**: S (query side only) but blocked
- **Risk**: Medium — slippage risk inherited from Teil 2.

### Option C — Hybrid: handcrafted + categorical (MyTag / genre / key) weighted score [RECOMMENDED for M1]
- **Sketch**: Option A's cosine on the continuous bloc (~46-dim) plus discrete bonuses for shared MyTag (overlap / max-set-size), same Genre (1.0/0.0), Camelot distance table (same=1.0, ±1/rel=0.7, ±2=0.3, else=0 — reuses Teil-1 table), Gaussian on |Δ BPM|, |Δ LUFS| linear decay. Weights configurable per query. Defaults: cosine 0.45, MFCC-cosine sub-component 0.20 (extracted from the cosine bloc for reasons-list), chroma-cosine 0.10, BPM-Gaussian 0.10, key-Camelot 0.08, MyTag 0.04, genre 0.03.
- **Pros**: Explainable reasons map directly to feature names. Categorical bonuses catch DJ-meaningful overlaps MFCCs alone miss. Still no new deps. Camelot table reused from Teil-1 — single source of truth.
- **Cons**: Weight tuning hell (same OQ as Teil 1; partially mitigated by exposing weights in query string). Two-system feel.
- **Effort**: M
- **Risk**: Low.

### Option D — Approximate-NN index (FAISS / sklearn `NearestNeighbors`) over Option A or B vectors
- **Sketch**: Build a FAISS `IndexFlatIP` or `IVF` (~50-200 MB binary dep) OR sklearn `NearestNeighbors` (BallTree / KDTree; ~30 MB transitive incl. joblib) from precomputed vectors. Persist to disk; reload on sidecar boot.
- **Pros**: Scales beyond ~200k. Sub-ms queries.
- **Cons**: **Both add a new Schicht-A-pinned dep** — neither numpy-only. sklearn not in `requirements.txt` today (re-verified 2026-05-17); FAISS adds installer bloat + PyInstaller/Tauri sidecar bundling pain (per Teil-2 doc lines 81-82). Premature at current library scale — brute cosine + `np.argpartition` is already ≤ 50 ms on 50k.
- **Effort**: L
- **Risk**: Medium — installer + bundling + Schicht-A CVE-pin per dep.

## Recommendation

> Required by `evaluated_`. Which option, what we wait on before committing.

**Commit to Option C** (handcrafted ~46-dim vector + categorical weighting), phased across three milestones. Storage `app_data/track_vectors.db` with `(track_id PK, vector_blob, fps_id, computed_at)` shape — schema chosen Option-B-compatible so a Teil-2 swap to CLAP/MERT later changes only `compute_track_vector()` impl + `vector_blob` size, **not** storage layout, query API, filters, reasons-list shape, or UX.

### M1 — minimum-viable recommender (ships standalone)

**Deliverables:**
- New `app/track_vector_builder.py` — extracts the missing fields (`spectral_bandwidth`, `spectral_flatness`, MFCC mean+std, chroma mean track-aggregated, `tempo_variability`) into a 46-dim float32 numpy array. Single function `compute_track_vector(y, sr, existing_analysis) -> np.ndarray`. Path-(a) **and** path-(b) both consume this — path-(a) calls it inside `analyze_audio_full`, path-(b) calls it inside backfill worker over cached `y`.
- Hook into `app/analysis_engine.py:analyze_audio_full` so every new analysis writes a vector (path-(a), one-line `_extract_similarity_features()` call before return dict at line 2152, vector row written to `track_vectors.db` post-cache write).
- Backfill route `POST /api/track-vectors/backfill` for the existing library — Bearer-gated via `Depends(require_session)` (auth-hardening draftplan; function name TBD). Uses `audio_analyzer.ProcessPoolExecutor` (configurable workers) over `analysis_cache`-hit tracks. 50k tracks ≈ 1-2 h on 4-core dev laptop.
- New `app/recommender_similar.py` — query function `find_similar(seed_id, *, limit, filters, weights) -> list[Result]`. Loads vectors lazy-mmap from `track_vectors.db`. Brute numpy cosine + `np.argpartition` for top-N over filtered candidate set. **No sklearn import** (numpy-only per OQ12 default).
- New routes in `app/main.py`: `GET /api/similar/local?seed_track_id=...&limit=20&exclude_same_artist=true&bpm_window=0.06&key_strict=false`. Bearer-gated via `Depends(require_session)` (read-gate; same shape as backfill or stricter per draftplan split).
- Frontend: context-menu entry "Find similar in library" on track row → side-panel results with reasons chips. State-mgmt scoped to the panel (no app-wide store). Bearer header attached by `frontend/src/api/api.js` (post-auth-hardening — replaces current `X-Session-Token` plumbing).
- Test artifacts: `tests/test_recommender_similar.py` (unit + filter coverage), `tests/test_similar_perf.py` (`pytest-benchmark`, P95 ≤ 100 ms over a 50k synthetic fixture), `eval/similar_tracks_2026-05.jsonl` (20-seed eval set, manually scored top-10 for the metric in Goals).

**Gates to enter M1 (= promote `evaluated_` → `accepted_`):**
- User signs off on extraction path-(a) (hot pipeline change) — OQ11.
- User picks UX surface: context-menu only vs. context-menu + sidebar — OQ4. Default proposal context-menu only.
- User picks separation vs. combined mode with Teil-1 — OQ3. Default proposal strict separation.
- User confirms default filter posture — OQ5. Default proposal: same-artist/same-playlist excluded by default.

**Exit criteria for M1 (= promote `inprogress_` → `implemented_`):**
- Goal metric hit: ≥ 3/10 musically-similar on the eval set.
- P95 ≤ 100 ms over 50k synthetic (numpy brute cosine + `np.argpartition`).
- Backfill job completes for a 5k-track real library in < 15 min (path-(b), `ProcessPoolExecutor` over `analysis_cache`-hit tracks).
- **Zero new Python deps in M1** — numpy already pinned (`requirements.txt:32`); no sklearn, no FAISS, no PyTorch. Auth-gating reuses `Depends(require_session)` from auth-hardening draftplan implementation (no new module here).
- Auth-hardening draftplan landed first OR concurrent — `require_session` dependency must exist before this doc's routes ship.

### M2 — quality + UX refinement (only if M1 lands cleanly)

**Triggers** (any one fires M2 scoping):
- Eval-set scoring shows ≥ 3 duplicate-album results in top-20 cluster → MMR diversity rerank (OQ7).
- User feedback "I want this updating live as I select tracks" → persistent sidebar panel (OQ4 escalation).
- Pure-cosine vs. weighted-sum benchmark on real-data eval set (OQ2 second pass).

**Deliverables (conditional):** MMR diversity rerank, sidebar panel with selection-listener, weighted-sum vs. cosine A/B in eval harness, tunable per-feature weight UI.

### M3 — scale + Teil-2 convergence (parked unless triggered)

**Triggers** (any one fires M3 scoping):
- Library scale > 200k tracks → FAISS / sklearn `NearestNeighbors` index (OQ8 caching also reconsidered here).
- Teil-2 lands CLAP / MERT → swap `compute_track_vector()` implementation, keep schema, expose `embedding_kind` column for migration.
- Cross-doc fuzzy match needed (e.g. dedup near-identical seeds in candidate pool) → import `extract_title_stem()` + `fuzzy_match()` pure functions from `app/external_track_match.py` (`exploring_external-track-match-unified-module.md`); that module ships **no ranking infrastructure** — this doc keeps full ownership of similarity scoring + reasons-list.
- Teil-1 `plays` table lands → wire `exclude_recently_played` filter.

**Deliverables (conditional):** ANN index, embedding swap, fuzzy-dedup integration, recently-played filter.

### Cross-cutting concern (explicit)

If `recommender-taste-llm-audio` later picks Option B, this doc upgrades by changing `compute_track_vector()` impl; storage table, query API, filters, and UX stay stable. No coordinated re-deploy.

### Open Question status summary (for `exploring_` → `evaluated_` gate)

- **Resolved**: OQ1, OQ6, OQ9, OQ10.
- **Partially resolved (defaults proposed)**: OQ2, OQ5, OQ11, OQ12.
- **Gates before `evaluated_`** (need user sign-off, listed once each):
  - **OQ3** — strict separation (default) vs combined mode with Teil-1.
  - **OQ4** — context-menu only (default) vs context-menu + sidebar.
  - **OQ5** — confirm default filter posture (same-artist + same-playlist excluded; BPM ±6%; duration ±50%).
  - **OQ11** — confirm path-(a) hot-pipeline change (path-(b) backfill is purely additive, no gate).
- **Parked to M2**: OQ7 diversity-rerank (with re-eval trigger), OQ2 cosine-vs-weighted-sum second-pass, OQ12 sklearn-as-new-dep (numpy-only stays default).
- **Parked to M3**: OQ8 (caching), Teil-1 `plays` table wiring, fuzzy-dedup via `external_track_match.py` (stem-extractor + fuzzy-match utility consumption only — that module owns no ranking).

---

## Implementation Plan

> Required from `implement/draftplan_` onward. Concrete enough that someone else could execute it without re-deriving the design.

### Scope
- **In:** …
- **Out (deliberately):** …

### Step-by-step
1. …
2. …

### Files touched (expected)
- …

### Testing approach
- …

### Risks & rollback
- …

## Review

### 2026-05-29 — Reviewer pass (Stage 3)

- [x] Plan addresses all goals — P95 ≤100ms + reasons-list ≥2 per row + zero-network.
- [x] Plan matches `## Original Idea` — LOCAL-ONLY scope.
- [x] Open questions — OQ3/4/5/11 surfaced as user-action items for GATE C.
- [x] Prior Art — sister-doc `recommender-rules-baseline` (Teil 1), `recommender-taste-llm-audio` (Teil 2 future swap).
- [x] Threat Model — minimal; all routes `require_session`; single-flight 409.
- [x] Migration Path — schema-additive; sidecar `track_vectors.db`.
- [x] Performance Budget — 4 named slice BLOBs; filter-fanout ≥50% modelled; 25ms headroom.
- [x] API / UX Surface — `GET /api/similar/local` + `POST /backfill`; frontend SimilarPanel.
- [x] Telemetry — 5 markers; no PII/paths/token.
- [x] Test Plan — 17 cases incl. `--disable-socket`.
- [x] Task Queue — 12 tasks; **both wave-2 plan-shape corrections baked in**.
- [x] Dependencies — `pytest-benchmark` add (same as sister); zero other pins.
- [x] Risk mitigations — backfill duration + track_id drift + weight tuning + hot-pipeline regression.
- [x] Rollback — revert 1 file in `analysis_engine.py` + drop routes + delete sidecar DB.
- [x] Affected docs — `backend-index.md`, `frontend-index.md`, `FILE_MAP.md`, `architecture.md`.

**No rework reasons.** Ready for GATE C.

## Implementation Log

> Filled during `inprogress_`. What got built, what surprised us, what changed from the plan. Dated entries.

### 2026-12-26 — T-1, T-2, T-3
- Built `app/track_vector_builder.py`, `app/track_vector_store.py`, the hook in `run_full_analysis`, `tests/test_track_vectors.py` (one file instead of two), `scripts/dev/bench_track_vectors.py`.
- Analysis result: main's `analysis_engine.py` and this branch give byte-identical JSON on 3 synthetic 40 s files (stereo 44.1 kHz WAV, 48 kHz FLAC, mono WAV; 569-577 kB each).
- Surprise: SQLite's busy timeout does not cover the switch to WAL. With 4 processes x 4 threads meeting at a new file, 6 of 12 rounds failed with "database is locked"; with the retry 0 of 12.
- Speed (`bench_track_vectors.py`, PC busy with other work, best run): 1.9 s for a 5-minute track (+90 MB), 18 s for a 60-minute mix (+151 MB on 606 MB of audio), `put` 11 ms, `bulk_load` of 50,000 rows 0.39 s, file 12 MB. The load is over the planned 30 ms cold budget: T-4 keeps the matrices in memory.
- Plausibility on real audio (`scripts/dev/recall_track_vectors.py`, 344 random songs in 8 groups of 43, seed 2, read only, seconds 60-120 against 150-210 of the same song): how often the other excerpt of the song is the nearest of its group / in the top 3 (chance: 8 / 24 of 344).

  | columns | one cosine over all 46 | sum of the four slice cosines (T-4's method) |
  |---|---|---|
  | raw | 70 / 133 | 191 / 223 |
  | standardised | 212 / 246 (62 % / 72 %) | 196 / 234 (57 % / 68 %) |

  This replaces a first check on one sample of 43 songs without a script (33 of 43): single groups range from 21 to 30. It shows that the vector holds the sound of a song; whether neighbours *sound alike to a DJ* is T-9.

### 2026-12-28 — T-4, T-5, T-6, measuring part of T-7
- Built `app/recommender_similar.py`, `app/track_vector_backfill.py`, `app/similar_routes.py` (two lines in `app/main.py`), three test files, `scripts/dev/bench_similar_tracks.py`. No new dependency.
- Speed over 50,000 synthetic tracks (`bench_similar_tracks.py`, 2 BLAS threads, ranking only, without HTTP and playlist lookup): first query 492 ms (340 ms of it loading), then median 46 ms / P95 78 ms with the default filters, which reject 66 %; without filters 46 / 58 ms; worst case, every track filtered out, 94 / 108 ms. The P95 target of 100 ms holds for the default filters, not for the worst case.
- Route on a copy of the real library (5,075 tracks, 226 playlists, 40 tracks with vectors, 20 seeds, twice each): median 13 ms, slowest 15 ms. Surprise: before that 390-490 ms, because `get_playlist_track_ids` asks rbox once per playlist and that is about ten times slower on a request thread than on the main thread. The filter now reads the members the backend holds in memory.
- Back-fill of 40 real tracks through the routes (26 AIFF, 5 MP3, 5 M4A, 4 FLAC, 192 min of audio, 2 processes at low priority): second start 409; cancelled after 12 tracks (25 s); the next start left those 12 out and finished the other 28 in 40 s, 0 failed. Size and modification time of the audio files and the content of `master.db` unchanged.
- That is about 1.6 s per track, so about 2 h for the 4,963 local tracks. The exit criterion "5k in under 30 min" is **not met**, see the deviation below.
- Neighbours of 6 seeds among those 40 looked plausible by title, genre and BPM (a hard techno track at 155 BPM finds a schranz edit at 158 with timbre 0.82). Nobody has listened to them; 40 tracks are too few to judge the weights (T-9, T-10).
- Same recall check as on 2026-12-26 (344 songs, seed 2) with the default weights of the four sound parts, columns standardised over the excerpts. This is the script's own sum, not `find_similar`: negative cosines are not clipped to 0, and tempo, key, tags and genre are left out. Result: 205 first / 239 in the top 3 (60 % / 69 %). Equal weights 196 / 234, one cosine 212 / 246: the three are close, the weights do no harm here. Raw columns with these weights 167 / 208, so standardising matters.

### 2026-12-28 — T-8
- Built `frontend/src/components/similar/` (`SimilarPanel.jsx`, `useSimilarTracks.js`, `similarModel.js` with node tests, `similarStore.js`), the entry "Similar tracks" in `trackMenuItems` and `similarRowMenuItems` in `shared/viewMenus.js`. One handler line in `TrackTable.jsx`, the mount in `main.jsx`. No new dependency, no backend change.
- Run on a copy of the real library (5,075 tracks) through the real routes, the answers fed to the panel's own functions and rendered to HTML: no sound data -> start button; scan of 13 real tracks 33 s, 0 failed, progress 0 -> 100 %; then 11 hits with reasons for the seed; a seed whose 12 candidates are all filtered out -> "no match" with the counts; unknown track -> error text. Adding a hit to a playlist: 18 -> 19 tracks; an unknown playlist answers 200 with `status: error` and is reported as a failure.
- Surprise: `GET /api/track/{id}` returns the row without its id; the panel adds it before it hands the row to the player.
- Surprise: hits share tags such as `BadFormat`, which say something about the file, not the sound. The ranking counts them (weight question, T-10).
- Not checked here: clicking through it in the app, and how good the hits sound.

---

## Stage 3 Supplement (Implementation Plan extension)

### Scope (bakes in 2 wave-2 plan-shape corrections)

**In:**
- `app/track_vector_builder.py` — `compute_track_vector(y, sr, existing_analysis) -> dict[str, np.ndarray]` returns **4 named slices** (mfcc26/chroma12/spectral4/dynamics4), NOT a flat 46-dim array.
- Sidecar SQLite `app_data/track_vectors.db` (new, NOT `master.db`); schema with **4 BLOB columns** per slice.
- `app/track_vector_store.py` — `put(track_id, slices, version)` + `bulk_load() -> dict[str, ndarray]` returning 4 stacked matrices for vectorised cosine.
- Path-(a) hot-pipeline hook in `app/analysis_engine.py:2207` (post `cache.put`) — try/except, non-blocking.
- Path-(b) backfill `POST /api/track-vectors/backfill` — **re-decodes via `librosa.load(sr=22050, mono=True)`**, NOT cached `y` (Adversarial finding: `analysis_cache.py:30` caches only result dict, line 2207 confirmed).
- `app/recommender_similar.py` — `find_similar(seed_id, *, limit, filters, weights)`; numpy cosine per-slice, weighted sum, top-N via `np.argpartition`.
- Route `GET /api/similar/local`, `Depends(require_session)` Bearer auth.
- Frontend: context-menu "Find similar" → side-panel.
- Tests: `tests/test_recommender_similar.py`, `tests/test_similar_perf.py` (`pytest-benchmark`, filter-fanout ≥ 50%).
- Eval: `eval/similar_tracks_2026-05.jsonl` (20 seeds × top-10 manually scored).

**Out:** sklearn/FAISS/PyTorch (M2/M3); MMR diversity (M2); fuzzy dedup via `external_track_match.py` (M3); `master.db` touch.

### Schema (sidecar `track_vectors.db`)

```sql
CREATE TABLE IF NOT EXISTS track_vectors (
    track_id        INTEGER PRIMARY KEY,
    mfcc_blob       BLOB    NOT NULL,
    chroma_blob     BLOB    NOT NULL,
    spectral_blob   BLOB    NOT NULL,
    dynamics_blob   BLOB    NOT NULL,
    vector_version  INTEGER NOT NULL,
    computed_at     INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_track_vectors_version ON track_vectors(vector_version);
```

Per-row ~200 bytes; 50k ≈ 10 MB. `VECTOR_VERSION = 1`.

### Performance Budget (P95 ≤ 100 ms top-20 over 50k)

| Stage | Budget |
|---|---|
| SQL prefilter (BPM ±6%, duration ±50%, same-artist exclude) | ≤ 20 ms |
| Cold mmap 4 BLOB columns | ≤ 30 ms first query, < 1 ms warm |
| 4 per-slice cosines on filtered N≈25k | ≤ 30 ms (numpy matmul + norm) |
| Weighted sum + categorical bonuses | ≤ 10 ms |
| Top-N `np.argpartition(scores, -20)` | ≤ 2 ms |
| Reasons-list per-slice subscores ≥ 0.05 | ≤ 5 ms |
| **Total P95** | **≤ 97 ms** (3 ms headroom) |

**Backfill (path-b) revised:** 50k single-process = 8-15 h; 4-worker `ProcessPoolExecutor` = 2-4 h (NOT < 2 h as previously claimed). Exit-criteria: 5k @ 4 workers < 30 min.

### Threat Model

Minimal. All routes `Depends(require_session)`. New SQLite file `app_data/track_vectors.db` written by sidecar only; no SQL injection (parameterised queries, no f-string SQL). Backfill route single-flight (returns 409 on double-run). Purely local — zero network in `find_similar` (enforced via `--disable-socket` test). No new attack surface beyond auth baseline.

### Migration Path

Schema-additive only. New sidecar SQLite, `master.db` untouched. `VECTOR_VERSION` bump on librosa upgrade / slice dim change / new slice. Wipe `track_vectors.db` → 503 → re-run backfill.

Future Teil-2 swap (parked M3): add `embedding_blob BLOB NULL`, `embedding_kind TEXT NULL` — schema-additive.

### API / UX Surface

`GET /api/similar/local` query params: `seed_track_id`, `limit=20`, `exclude_same_artist=true`, `exclude_same_playlist=true`, `bpm_window=0.06`, `duration_window_pct=0.5`, `key_strict=false`, `weights` (CSV override).

Response: `{seed_track_id, results[{track_id, score, reasons[{feature, subscore}]}], unanalysed_count, vector_version}`.

`POST /api/track-vectors/backfill` returns `{job_id, queued}`; double-run 409; status via `GET /api/track-vectors/backfill/{job_id}`.

Frontend: context-menu "Find similar in library" in `TrackTable.jsx` + new `SimilarPanel.jsx`. Bearer via existing `frontend/src/api/api.js`.

### Telemetry

- `similar_query` (every call): `seed_id`, `n_candidates_pre`, `n_candidates_post_filter`, `latency_ms`, `version`.
- `similar_query_slow` (latency > 150ms): adds `top1_score`.
- `backfill_progress` (every 100 tracks): `job_id`, `done`, `total`, `errors`, `elapsed_s`.
- `vector_extraction_failed` (path-a try/except): `track_id`, `error_class`.
- `vector_version_mismatch` (query time): `track_id`, `stored_version`, `current_version`.

No PII. No raw paths. No token.

### Test Plan (17 cases)

| ID | File | Asserts |
|---|---|---|
| T1 | `tests/test_recommender_similar.py::test_cosine_per_slice` | Per-slice math vs hand-computed |
| T2-T5 | filter tests | same-artist, same-playlist, BPM-window, duration-window exclusion |
| T6 | `test_reasons_list_min_two` | Every row ≥2 reasons with subscore ≥0.05 |
| T7 | `test_unanalysed_count_surfaced` | OQ9 deliverable |
| T8 | `test_no_network` (`--disable-socket`) | Pure-offline goal |
| T9 | `tests/test_similar_perf.py::test_p95_50k_with_filter_fanout` | P95 ≤ 100ms, filter-fanout ≥ 50% |
| T10 | `test_cold_vs_warm_mmap` | Both paths benched |
| T11-T12 | `test_track_vector_builder.py` | Slice shapes + version bump invalidates |
| T13-T14 | `test_track_vector_store.py` | Atomic put + bulk_load 4-matrices |
| T15-T16 | `test_routes_similar.py` | Unauth 401 + backfill 409 double-run |
| T17 | Manual: `eval/similar_tracks_2026-05.jsonl` | tb scores 20 seeds top-10 ≥ 3 musically similar |

### Task Queue

- [x] T-1 `app/track_vector_builder.py` (4 named slices + `VECTOR_VERSION=1`) — S, tests T11/T12
- [x] T-2 `app/track_vector_store.py` (SQLite, 4 BLOB columns) — S, tests T13/T14
- [x] T-3 Path-(a) hook at `analysis_engine.py:2207` (try/except non-blocking) — S, blocked by T1+T2
- [x] T-4 `app/recommender_similar.py` (`find_similar`, prefilter SQL, per-slice cosine, weighted sum, top-N, reasons) — M, blocked by T2, tests T1-T8
- [x] T-5 `GET /api/similar/local` route (`route-architect` first!) — S, blocked by T4, tests T15
- [x] T-6 `POST /api/track-vectors/backfill` route + worker (every track without a current vector, also those whose vector failed once; single-flight, `ProcessPoolExecutor`, re-decode librosa.load) — M, tests T16
- [x] T-7a Measure 50k synthetic vectors, filter-fanout ≥ 50%, cold+warm: `scripts/dev/bench_similar_tracks.py` — S
- [ ] T-7b `tests/test_similar_perf.py` as an automatic limit (T9/T10): needs `pytest-benchmark`, a new dependency — S
- [x] T-8 Frontend `TrackTable.jsx` context-menu + `similar/SimilarPanel.jsx` (check in the running app still open) — M, blocked by T5
- [ ] T-9 Eval harness `eval/similar_tracks_2026-05.jsonl` + `scripts/dev/eval_score.py` — S, blocked by T4
- [ ] T-10 Weight-grid sweep `scripts/dev/weight_sweep.py` (Adversarial mitigation) — S, blocked by T9
- [ ] T-11 Docs sync (`doc-syncer`) — S, blocked by T5+T6
- [ ] T-12 CHANGELOG.md bump under `[Unreleased]` — XS, blocked by T8

GATE C checklist: confirm OQ3/4/5/11 defaults locked pre-T1.

## Decision / Outcome

> Required by `archived/*`. Final state of the topic.

**Deviations of T-1..T-3 from the plan (2026-12-26, checked against main of that day):**
- Hook position: the plan names `analysis_engine.py:2207` / `analyze_audio_full`; it is now in `run_full_analysis`, right after `cache.put`, inside `if use_cache and duration_cap_arg is None`. Partial runs and scripts with `use_cache=False` store nothing.
- Key: normalised file path (plus size + mtime_ns), not `track_id INTEGER`. The analysis knows no track id, and a re-import with a new id keeps its vector (the drift found on 2026-05-28). T-4 joins on the path; rows of moved or deleted files stay until T-6 cleans them up.
- Location: `track_vectors.db` in `app_data_dir()` (`app/data_dir.py`, follows `LMS_DATA_DIR`) beside the other sidecar databases, not the working-directory-relative `app_data/`. Env pin `LMS_TRACK_VECTORS_DB` for tests and scripts. `app/db_taste.py` (no caller yet) still names the old path: change it when it is wired up.
- The features are not "already computed": MFCC, chroma, bandwidth and flatness are never returned, and at the default depth `mood` / `stereo` are None. The builder computes them from the 44.1 kHz mono signal; only `lufs` and `channels` come from the analysis. T-6 must therefore decode at 44.1 kHz, not 22.05 kHz.
- `chroma_stft` with fixed tuning instead of `chroma_cqt`: can be computed block by block (a 60-minute mix needs +151 MB on 606 MB of audio).
- `dynamics` = LUFS, crest factor, level spread, mean mel rise. `tempo_variability` is dropped (the beat grid of a steady track is uniform now, the value would be 0 almost always); BPM and key come from the library at query time.
- Stored values are raw (dB, Hz). One cosine over all 46 columns needs every column standardised over the library first (212 instead of 70 of 344 songs found, Finding of 2026-12-26). For the per-slice cosines planned in T-4 it made no clear difference (196 against 191): T-4/T-9 measure it.
- No vector (and no substitute values) for silence, less than 3 s of audible sound, NaN/inf samples or unmeasured loudness. A mono file gets +3.01 LU so that it lands on its dual-mono stereo twin.
- A cache hit returns before the hook, and `force=True` of the analysis routes does not bypass the cache. An unchanged track analysed before this change therefore gets its vector only from T-6, from a first run at High depth, or after an `ANALYSIS_VERSION` bump. The same holds for a track whose vector failed once (locked database, out of memory): the result is cached by then, so nothing retries it before T-6.
- `bulk_load` returns `VectorTable(paths, slices)`, not a bare dict: the rows need their paths. No index on `vector_version`: the full table is read anyway.

**Deviations of T-4..T-7 from the plan (2026-12-28):**
- One weighted sum of eight parts, each between 0 and 1 (a negative cosine counts as 0): timbre 0.45, harmony 0.20, tempo 0.10, key 0.08, brightness 0.05, dynamics 0.05, tags 0.04, genre 0.03. The plan had four cosines plus bonuses on top. The values are a guess until T-10.
- Columns are standardised over the library before the cosine of each slice (the open point of T-1..T-3).
- A part is a reason from a subscore of 0.2, not 0.05: with standardised columns 0.05 is chance. Rows still need two reasons.
- No SQL prefilter: BPM, artist and playlists live in the loaded library, not in `track_vectors.db`. The rows are walked from the most alike down, and the walk stops when no later row can still enter the list.
- No 503 for an empty store. A seed without a vector gives 422 with the reason in words (no sound data yet, or no local file).
- `bpm_window=1` and `duration_window_pct=1` switch the filter off. `results` also carry title, artist, BPM and key; the answer has a `note` when few tracks have vectors.
- One back-fill at a time, so its status is `GET /api/track-vectors/backfill` without a job id. New: `POST /api/track-vectors/backfill/cancel`.
- At most 2 processes at low priority, not 4: the app is used while it runs. This costs the 30-minute criterion (about 2 h for 5k). It resumes, so it can be stopped at any time.
- `track_vectors.db` got a one-row table `track_vectors_revision`. Every write raises it, and that tells the matrices in memory when to load again, also after a write by another process.
- The back-fill deletes rows of files that are neither in the library nor on disk (only when their drive is there). A moved or renamed file is computed again, not re-keyed.
- No time limit per file: a decoder that hangs blocks one of the two processes until the app is closed.
- T8 patches `socket.socket` inside the test instead of `--disable-socket` (that flag needs `pytest-socket`, a new dependency).
- Same artist, playlist members: a change made by another program is seen after the next library load.

**Deviations of T-8 from the plan (2026-12-28):**
- The panel is docked beside the view (not a dialog), mounted once in `main.jsx`, so every `TrackTable` opens the same one. It shows beside the Library and Artists views and the three Utilities tabs with a track table (Low Quality, Lost, No Cover). It is hidden everywhere else (editor, ranking, the other Utilities tabs, …) and comes back with them.
- All texts are English (user decision 2026-12-28). `similarModel.js` shows the sentences of the API and only trims them. A node test reads the backend sources and fails when a sentence it looks for changes.
- Filters and weights are not adjustable in the panel; it uses the defaults of the route.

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
