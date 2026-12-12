# changelog.d — changelog fragments

One file per change. A feature branch never edits `CHANGELOG.md` itself: two
PRs that both add at the top of `## [Unreleased]` conflict as soon as one of
them merges. Fragment files never collide.

## Write one

`changelog.d/<slug>.md` — slug = your branch name with `/` → `-`
(`fix/usb-colours` → `fix-usb-colours.md`), lowercase `a-z 0-9 - _ .`. The
branch name is unique, so two PRs never add the same file. Several areas on
one branch → one file per area (`fix-usb-colours-player.md`). Content = the
block that used to go into `[Unreleased]`:

```markdown
- USB stick extras:
  - Fixed: CDJ settings with Play Mode "Continue" were never saved. Bad
    values are now refused with the reason and nothing is written.
  - Changed: a save changes only the fields you changed.
```

- First line: one group heading `- <Area>:`. Area already in `[Unreleased]`
  → reuse its heading, the entries then join that group.
- Entries `  - Fixed: …` / `Added:` / `Changed:` / `Perf:` (two spaces);
  continuation lines four spaces.
- One group per file, any number of entries. No blank lines, no tabs.
- Same voice as `CHANGELOG.md`: plain words for the user — what was wrong,
  what happens now, measured numbers.

Check: `python scripts/changelog_assemble.py --check` (CI and pre-commit run it).

## Fold — after a batch of merges or before a release

```bash
python scripts/changelog_assemble.py --dry-run   # diff only
python scripts/changelog_assemble.py             # writes CHANGELOG.md, deletes the fragments
git add CHANGELOG.md changelog.d                 # one commit: changelog + deletions
```

Order: fragments by file name. Existing heading → new entries at the top of
that group. New heading → new group at the top of `[Unreleased]`. A fragment
folded before (same heading, same whole entries in `[Unreleased]` or the newest
release) is deleted, not folded twice. `/changelog-bump` wraps this.
