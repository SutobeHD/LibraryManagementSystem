# Feature map — look before you build

`docs/features/*.toml` = the one registry of everything the app has, builds and plans: status, owning files, relations. `scripts/feature_map.py` overlays live git state (unmerged branches + every worktree's uncommitted files) onto it → who is touching which feature right now, where work overlaps. Goal: no chat rebuilds something that exists, sits on a branch, or was dropped; no chat walks into another chat's construction site.

## Session start — automatic

SessionStart hook prints `feature_map.py --brief`: status counts, active construction sites (branch/worktree → features), overlaps. Read it before planning.

## Before touching code — mandatory

1. `python scripts/feature_map.py --who <id|path|text>` for every feature or file the task changes. Prints status, files, deps + dependents, research doc, open todos, and which branches/worktrees touch it.
2. Feature has **non-stale active work** on another branch/worktree → do not start parallel work. Tell the user (`branch`, worktree, last commit) and offer: continue on that branch, stack on it, or wait.
3. Status `unmerged` → the code exists on a branch. Port or land it; never re-implement.
4. Status `dropped` → do not rebuild. Reason is in `notes`; ask the user before reviving.
5. Status `research` / `planned` with a research doc → read the doc first, don't contradict it.
6. Hub file (`app/main.py`, `app/services.py`, `frontend/src/main.jsx`, `api.js`, …) → shared by everything; check `--active` for other sites editing it.
7. Nothing matches → new work. Add the entry **first** (`status = "in_progress"`, `branch`), commit it with the first code commit.

## While / after working — same commit as the code

- Start → `status = "in_progress"`, `branch = "<branch>"`.
- New file → add to `paths` of the feature that owns it. Shared module → only its owner lists it; others use `depends_on`.
- Merged to `main` → `shipped`, or `partial` + `todo`/`notes` for known gaps. Drop `branch`/`pr`.
- Branch finished but not merged → `unmerged` + `branch` (+ `pr`).
- User mentions an idea in chat → `idea` entry right away. Ideas never live only in chat.
- Decided against → `dropped` + reason in `notes` (keeps it from being re-proposed).
- Code done, user must check it (every `unmerged`, or `shipped` with an untested main path) → `--mark testen <id>`.
- User confirms it works / real end-to-end proof (real app, real library, real stick — not unit tests, not mocked preview) → `--mark getestet <id>` (sets `tested` = today). Unknown → leave untagged (= Fertig). Never `getestet` on a green type-check.
- Check needs external hardware (CDJ, mixer, controller) → not a `todo` on the feature and no reason to hold back `getestet`: add the item to `cdj-hardware-validation` (0.5). A feature counts as `getestet` once it is proven on the PC — real app, real library, stick folder read back (user decision 2026-11-22).
- Feature reworked (status back to `in_progress`) → `--mark fertig <id>` once done again; a stale `test` on unfinished status is a `--check` warning.
- New feature entry → also put its id into a version in `docs/features/_roadmap.toml` (see Roadmap). Unsure which → `later`, never leave it silently ungeplant.
- Before commit: `python scripts/feature_map.py --check` (CI runs it; fails on bad ids/refs or `shipped`/`partial` paths that match nothing).

## Status values

| Status | Meaning |
|---|---|
| `shipped` | on `main`, usable |
| `partial` | on `main`, known gaps/bugs (`todo`, `notes`) |
| `unmerged` | code exists on a branch, not in `main` |
| `in_progress` | being built right now |
| `planned` | decided/approved (`accepted_` doc), not started |
| `research` | research doc in flight |
| `idea` | backlog only |
| `dropped` | deliberately not doing — reason in `notes` |

## Tag (phase) — shown per feature, derived

One lifecycle tag per feature. Mindmap colours/filters by it (switch "Farbe nach Tag / Status"), `--list` + `--who` print it.

| Tag | From |
|---|---|
| Idee | `status = idea` |
| Geplant | `research`, `planned` |
| Angefangen | `in_progress` |
| Fertig | `shipped` / `partial` / `unmerged` without `test` — test state unknown |
| Testen | finished + `test = "testen"` — test pending, user's to-do |
| Getestet | finished + `test = "getestet"` (+ `tested` date) |
| Verworfen | `dropped` |

Only `test` / `tested` are stored; never write a phase into the TOML.

## Roadmap — versions (`docs/features/_roadmap.toml`)

One file maps feature ids to versions: `[[release]]` blocks in order (`id`, `stage`, `name`, `goal`, `features`). Central on purpose — planning never conflicts with the area TOMLs open branches edit.

| Stage | Meaning |
|---|---|
| `alpha` | features still arrive, may wobble (0.1 Kern-Loop … 0.4) |
| `beta` | feature freeze: speed, stability, security, polish only |
| `rc` / `release` | release candidate / public version (1.0 = milestone, no own features) |
| `later` | after 1.0, deliberately parked |

- Version **testbar** = all its features on `main`. **Erreicht** = all `getestet`. **Aktuell** = first version not erreicht.
- Each feature in at most one version. `dropped` never. `unversioned_areas` (devtools) need none.
- `--check` errors on unknown/duplicate ids; warns when a feature `depends_on` something planned in a later version or in none.
- Version plan is the user's call: propose moves, don't reshuffle versions unasked. Pulling a `later` item into a version = user decision.
- Session digest prints the current version's progress (`Roadmap:` line).

## Entry schema (`[[feature]]` in `docs/features/<area>.toml`)

| Key | Req | Notes |
|---|---|---|
| `id` | ✓ | kebab-case, globally unique, stable (other entries reference it) |
| `group` | ✓ | sub-category inside the area file; reuse existing group names |
| `name` | ✓ | short German label (the map is the user's view) |
| `status` | ✓ | see table |
| `test` | | `testen` / `getestet`, finished statuses only — set via `--mark` |
| `tested` | | `YYYY-MM-DD` (or `YYYY-MM`) of the getestet evidence |
| `desc` | | one sentence, what it does for the user |
| `paths` | | owned files/globs; `dir/` = everything below. Never hub files |
| `routes` | | API prefixes |
| `branch`, `pr` | | where unmerged/in-progress work lives |
| `research` | | research-doc slug (no state prefix) — state is read from disk |
| `parent` | | sub-feature of another id (fix, follow-up, part) |
| `depends_on` | | ids this needs |
| `related` | | ids worth knowing about (overlap, sister feature) |
| `todo` | | open points, short |
| `notes` | | gaps, bugs, reasons, warnings |
| `user_part` | | German, one short sentence: what the user has to do (approve, decide, look in Rekordbox). Missing = Claude does it alone |
| `user_only` | | `true` = nobody but the user can do it; needs `user_part` |

`user_part` / `user_only` drive the three counts per version in `/devboard` (Claude allein / gemeinsam / nur du; open features only). User has done his part → remove the key in the same PR.

Area files carry `[area]` (`id`, `name`, `order`, `desc`). Global settings (hubs, ignore, parked branches, stale days): `docs/features/_meta.toml`. Versions: `docs/features/_roadmap.toml`.

## Questions for the user — `docs/features/_decisions.toml`

The user answers by click on the dev dashboard (`/devboard`) and must never have to type.

- Every open question carries at least 2 `optionen`: German, short, verb or result first. No slash commands or jargon in `frage`, `erklaerung`, `empfehlung`.
- A plan moved to `implement/approvalgate_` gets its question **in the same commit**: `gate = "<research slug>"`, `feature` = its registry id, options like "Freigeben", "Überarbeiten: <reason>", "Nicht bauen". A plan that comes back after a rework needs a **new** question (new `id`); the old answer stays as it is.
- `status`: `offen` → `beantwortet` (with `antwort` + `datum`), or `zurueckgestellt` ("Später": set aside by the user, no `antwort`, still answerable, does not count as waiting). Never answer or set aside for the user.
- An answer to a `gate` question is carried out as `/devboard` → "Take over clicked answers" says.

`--check` **fails** when: an open or set-aside question has fewer than 2 different options; two waiting questions share a `gate`; `gate` names no research doc; an open or set-aside question's plan is not in `approvalgate_`; a plan sits in `approvalgate_` without a question (an answer dated before the plan last reached the gate does not count, nor does the same-day answer that sent it to rework: each departure uses up the oldest answer of its stay, one that starts with "Freigeben" only on a move to `accepted_`; more notes at the gate change nothing). It **warns** when a gate question is answered but the plan is still in `approvalgate_`.

## Commands

```bash
python scripts/feature_map.py --who <id|path|text>   # before touching X
python scripts/feature_map.py --active               # all construction sites + overlaps
python scripts/feature_map.py --list [--status S] [--phase P] [--area A]
python scripts/feature_map.py --list --phase testen  # what the user still has to test
python scripts/feature_map.py --roadmap [--release <id|ungeplant>]   # versions + progress, one version in detail
python scripts/feature_map.py --mark <testen|getestet|fertig> <id> [<id> ...]   # set test tag (edits TOML)
python scripts/feature_map.py --html --open          # interactive mindmap -> tmp/feature-map.html
python scripts/feature_map.py --check                # validate (CI)
python scripts/feature_map.py --coverage             # source files no feature owns
```

`/feature-map` wraps these.

## Relation to the research pipeline

Research docs plan a feature; the registry records that the feature exists and where it stands. Link them via `research = "<slug>"`. `--check` warns when the registry status contradicts the doc state (e.g. `planned` but doc is `inprogress_`).
