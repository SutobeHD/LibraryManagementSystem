---
description: Start the live dev dashboard (roadmap, running work, history, open decisions, research pipeline) and open it
argument-hint: "[--port N]   default: 8765"
allowed-tools: Bash
---

Start the local dev dashboard: one live page with the roadmap per version, open PRs with CI per job, branches + worktrees, running agent workflows, merged PRs + commits per day + tested-features growth, the open decisions (`docs/features/_decisions.toml`) and the research pipeline. It polls every 15 s and only reads (the one file it rewrites is feature_map's cache in the git dir).

## Process

1. Already running? `curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:8765/api/state` prints `200` → skip to step 3.

2. Start it as a background process (Bash `run_in_background`):
   ```bash
   python scripts/dev_dashboard.py --open $ARGUMENTS
   ```
   Wait for the line `Dev-Dashboard läuft: <url>`. `Port ... nicht verfügbar` → run again with `--port 8766`.

3. Tell the user the URL (`http://127.0.0.1:8765/` or the chosen port) and that the page refreshes itself every 15 s. Stop it by ending that background process.

## Notes

- The cost grows with the number of worktrees: the branches/worktrees part runs `git status` in every worktree, 9-17 s (machine load) and ~180-190 git calls at 100-104 worktrees. First load at 100 worktrees: 12-15 s (`--html`: 22-28 s). A poll always gets the cached state at once; a source whose cache ran out refreshes in the background: gh and branches/worktrees at most once per 60 s, registry / commits / journals / research docs at most once per 10 s. So while the page is open the worktree scan repeats every 75-90 s (~80 `git status` per minute at 104 worktrees) - also as a background tab in the Browser pane, which flashes hidden tabs visible.
- No user at the screen (agent runs): leave out `--open` so no browser window pops up, and show the page in the Browser pane instead: `preview_start {url: "http://127.0.0.1:8765"}`.
- Hidden on Windows: `Start-Process -WindowStyle Hidden python -ArgumentList 'scripts/dev_dashboard.py'`. Use `python.exe`, not `pythonw.exe` - the git/gh child processes need the hidden console, or console windows flash up.
- Static snapshot to keep or share: `python scripts/dev_dashboard.py --html tmp/dev-dashboard.html`.
- Answer a decision: in `docs/features/_decisions.toml` set `status = "beantwortet"`, `antwort` and `datum` (same commit as the work it unlocks); `python scripts/feature_map.py --check` validates the file.
- `/dashboard` (`scripts/pipeline_dashboard.py`) also defaults to port 8765; this page contains its pipeline view.
