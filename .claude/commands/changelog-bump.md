---
description: Fold the changelog.d/ fragments into CHANGELOG.md [Unreleased] (optionally cut a release)
argument-hint: "[release version, e.g. 1.2.0 — if omitted, only folds the fragments into [Unreleased]]"
allowed-tools: Bash, Read, Edit
---

Fold the pending changelog fragments into CHANGELOG.md. Optional release version: $ARGUMENTS

New entries never go straight into CHANGELOG.md: each change adds one fragment `changelog.d/<slug>.md` (format: `changelog.d/README.md`), so parallel PRs never conflict on the changelog. This command folds them in.

## Process

1. **Base.** `git fetch --quiet && git status -sb` — fold on an up-to-date `main`, or on a `chore/changelog-fold-<date>` branch + PR if the user wants it reviewed (the user's call, ask once). Fragments of PRs not merged yet are not in the tree; the next fold takes them.

2. **Validate.** `python scripts/changelog_assemble.py --check` — fix every reported fragment (`file:line: reason`) first.

3. **Preview.** `python scripts/changelog_assemble.py --dry-run` — unified diff + where each fragment lands. Order is deterministic: fragments by file name; a heading already in `[Unreleased]` gets the entries at the top of its group, a new heading becomes a group at the top.

4. **Fold.** `python scripts/changelog_assemble.py` — writes CHANGELOG.md, deletes the folded fragments. A fragment that was folded before (same heading, same whole entries in `[Unreleased]` or the newest release) is deleted without folding it twice.

5. **Commit changelog and deletions together** — before any release cut:
   ```bash
   git add CHANGELOG.md changelog.d
   git commit -m "docs(docs): fold <N> changelog fragments"
   ```
   The pre-commit hook re-runs `--check` and fails if the fragment deletions were left out.

6. **If `<version>` was given — release cut as its own commit:** rename `## [Unreleased]` → `## v<version> — YYYY-MM-DD` (style of the existing `## v1.0.0-beta — 2026-05-07`), put a fresh `## [Unreleased]` + blank line above it, then `git add CHANGELOG.md && git commit -m "docs(docs): cut release v<version>"`. A fragment left behind by step 5 still fails `--check` here: it also looks in the newest release.

7. **Report (3 lines max):** fragments folded, groups touched, commit SHA(s) (or "not committed").

## Gap check (optional)

Merged PRs with a user-visible effect but no fragment: `git log --merges --oneline <last fold commit>..HEAD`, look at each PR's files. Missing one → write a fragment in plain user words (what was wrong, what happens now, measured numbers — like the existing entries; not the commit subject), then fold again.

## Don'ts

- Don't add entries by editing `[Unreleased]` by hand — write a fragment and fold it.
- Don't commit the fold without the fragment deletions (or the reverse).
- Don't tag a release (`git tag`) — that's an explicit user action.
