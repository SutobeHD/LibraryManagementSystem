---
description: Start the live dev dashboard (roadmap, running work, history, open decisions, research pipeline) and open it
argument-hint: "[--port N]   default: first free port from 8765 to 8775"
allowed-tools: Bash
---

Start the local dev dashboard: one live page with the roadmap per version, open PRs with CI per job, branches + worktrees, running agent workflows, merged PRs + commits per day + tested-features growth, the open decisions (`docs/features/_decisions.toml`) and the research pipeline. It polls every 15 s. It writes two files: feature_map's cache in the git dir and, when the user clicks an answer, `docs/features/_decisions.toml` of the checkout it serves. It never commits.

## Process

1. Already running? Another program may own 8765, so look for the server name:
   ```bash
   for p in $(seq 8765 8775); do curl -s -m 2 -o /dev/null -D - "http://127.0.0.1:$p/nope" | grep -q LMSDevDashboard && echo "http://127.0.0.1:$p/"; done
   ```
   A printed address → skip to step 3. Never stop the program on a port that is not ours.

2. Start it as a background process (Bash `run_in_background`):
   ```bash
   python scripts/dev_dashboard.py --open $ARGUMENTS
   ```
   Wait for the line `Dev-Dashboard läuft: <url>`. Without `--port` it takes the first free port from 8765 to 8775 and prints it. With `--port` a busy port is an error (`Port ... nicht verfügbar`).

3. Tell the user the URL (the printed address) and that the page refreshes itself every 15 s. Stop it by ending that background process.

## Notes

- The cost grows with the number of worktrees: the branches/worktrees part runs `git status` in every worktree, 9-17 s (machine load) and ~180-190 git calls at 100-104 worktrees. First load at 100 worktrees: 12-15 s (`--html`: 22-28 s). A poll always gets the cached state at once; a source whose cache ran out refreshes in the background: gh and branches/worktrees at most once per 60 s, registry / commits / journals / research docs at most once per 10 s. So while the page is open the worktree scan repeats every 75-90 s (~80 `git status` per minute at 104 worktrees) - also as a background tab in the Browser pane, which flashes hidden tabs visible.
- No user at the screen (agent runs): leave out `--open` so no browser window pops up, and show the page in the Browser pane instead: `preview_start {url: "<printed address>"}`.
- Hidden on Windows: `Start-Process -WindowStyle Hidden python -ArgumentList 'scripts/dev_dashboard.py'`. Use `python.exe`, not `pythonw.exe` - the git/gh child processes need the hidden console, or console windows flash up.
- Static snapshot to keep or share: `python scripts/dev_dashboard.py --html tmp/dev-dashboard.html`.
- Answer a decision: the user clicks an option (a note or an own answer is optional) under "Wartet auf dich". That sets `status = "beantwortet"`, `antwort` and `datum` in `docs/features/_decisions.toml`, validated like `python scripts/feature_map.py --check`. By hand works too. "Später" sets `status = "zurueckgestellt"`: still unanswered, no longer counted as waiting. Never answer for the user.
- **Take over clicked answers**: they are uncommitted changes in the served checkout; the page shows them as saved but not picked up ("Claude hat sie noch nicht abgeholt") until they are in HEAD, and `python scripts/feature_map.py --brief` (session start) and `--active` list the worktree. Copy the diff (`git -C <served checkout> diff docs/features/_decisions.toml`) into your own branch and open a PR, best with the work it unlocks. After the merge, `git restore docs/features/_decisions.toml` in the served checkout only if its answers are all in main, then move it.
- An answer with `gate = "<slug>"` is the sign-off of a research plan. Carry it out in the same PR:
  - "Freigeben" → the steps of `.claude/commands/approve.md`.
  - "Überarbeiten: <reason>" → the steps of `.claude/commands/reject.md` with that reason (plus the note, if there is one).
  - "Nicht bauen" → `git mv` the plan to `docs/research/archived/abandoned_<slug>_<today>.md` with the reason in `## Decision / Outcome` and a Lifecycle line, update `docs/research/_INDEX.md`, set the feature to `status = "dropped"` with the reason in `notes`.
  - "Später" (`zurueckgestellt`) → only carry the entry over, the plan stays at the gate.
- Moving the served checkout with `git checkout --detach origin/main` keeps the answers as long as main did not change `_decisions.toml`. Otherwise git refuses and the checkout stays old: take the answers over first, never use `-f`.
- A static snapshot (`--html`) shows the options without buttons.
- `/dashboard` (`scripts/pipeline_dashboard.py`) also defaults to port 8765 (a busy one is an error there); this page contains its pipeline view.
