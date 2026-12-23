- Dev dashboard:
  - Added: open decisions are answered on the page. Click an option, tick
    several where allowed, or write an own answer. It is stored in
    `docs/features/_decisions.toml` of the served checkout, checked like
    `feature_map.py --check` first, never committed. Until a commit has it,
    the page says "gespeichert, noch nicht übernommen" and offers undo.
  - Added: every version shows how many open features Claude does alone, which
    need one step from the user and which only the user can do. New registry
    keys `user_part` and `user_only`.
  - Added: `feature_map.py --brief` and `--active` name worktrees with uncommitted
    answers.
  - Fixed: a busy port 8765 no longer ends the program; without `--port` it
    takes the next free port up to 8775.
  - Fixed: several worktrees detached on the same commit no longer replace each
    other in `feature_map.py --active` / `--brief` and on the page.
