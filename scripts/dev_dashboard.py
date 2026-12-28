#!/usr/bin/env python3
"""
Live development dashboard: roadmap, running work, history, open decisions, research pipeline.

One local page that shows where the project stands and what is moving right now. The page
polls /api/state every 15 s and redraws in place, without a reload.

Usage:
    python scripts/dev_dashboard.py                       # first free port of 8765-8775
    python scripts/dev_dashboard.py --port 8790 --open    # exactly this port, open the browser
    python scripts/dev_dashboard.py --html tmp/dev-dashboard.html   # static snapshot, no server
    python scripts/dev_dashboard.py --projects-dir <dir>  # Claude Code project dir (journals)

Sections:
1. Roadmap - per version the stacked bar of `feature_map.py --roadmap` (same functions) and who
   has to act on its open features: Claude allein / gemeinsam / nur du (`user_part`, `user_only`).
2. Laufende Arbeit - open PRs with CI per job, branches + worktrees (feature_map sites),
   orchestration workflow runs read from their journal.jsonl (last 3 days).
3. Verlauf - merged PRs, commits per day on main, growth of tested features.
4. Wartet auf dich - docs/features/_decisions.toml: every open question with buttons, plans at the
   approval gate first (links + summary of the plan), then the ones set aside ("Später").
5. Recherche-Pipeline - research docs by state + open approval gates (pipeline_status.py).

Design:
- Stdlib only. Imports scripts/feature_map.py and scripts/pipeline_status.py, never the app.
  Writes: the --html file, feature_map's own cache in the git dir, and on a click
  docs/features/_decisions.toml (scripts/decision_answers.py). Never a git commit: an answer
  stays on the page as saved, with a way back, while it differs from HEAD.
- POST /api/answer needs the per-process token from /api/state (a foreign page cannot read it),
  an own Origin and a JSON body. A static snapshot has no token, so it shows no buttons.
- "Waiting" counts the open questions plus the plans at the gate that no question covers yet:
  a plan with a question is one thing to decide, not two. Set aside does not count.
- Without --port a busy port is skipped (8765 to 8775); with --port it is an error. Busy also
  means: something answers there on another bind address. Windows would allow a bind on top.
- Binds 127.0.0.1 only; a request with a foreign Host header gets 403 (DNS rebinding).
- Cached sources: gh and branches/worktrees (`git status` in every worktree, the slowest part)
  at most once per 60 s; registry, commits, journals and research docs at most once per 10 s.
  A stale value is served at once while one background refresh runs.
- Every subprocess has a timeout. gh missing, offline or logged out only empties the GitHub
  parts and shows a note; the rest of the page keeps working.
- CI per job comes from statusCheckRollup of the single `gh pr list` call: the data
  `gh pr checks` prints, without one extra gh call (~1.3 s) per open PR.
- git runs with GIT_OPTIONAL_LOCKS=0: polling `git status` in every worktree must never hold
  an index.lock that an agent's `git commit` needs.
- Workflow journals live in ~/.claude/projects/<main checkout path, every non-alphanumeric
  character -> '-'>/<session>/subagents/workflows/<run>/journal.jsonl; the run name comes
  from <session>/workflows/scripts/<name>-<run>.js. A started agent counts as running while
  its transcript (agent-<id>.jsonl) changed within the last 15 min.
"""

from __future__ import annotations

import argparse
import contextlib
import glob
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from collections import Counter
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))

import decision_answers as da
import feature_map as fm
import pipeline_status as ps

REPO = fm.REPO
DEFAULT_PORT = 8765
PORT_TRIES = 11  # 8765 to 8775
MAX_BODY = 64 * 1024
POLL_SECONDS = 15
GH_TTL = 60.0
LOCAL_TTL = 10.0
# One sites refresh runs `git status` in every worktree: 9-17 s and ~180-190 git calls at
# 100-104 worktrees, growing with their number. With LOCAL_TTL every 2nd poll started a scan.
SITES_TTL = 60.0
RUN_DAYS = 3.0
AGENT_IDLE_MINUTES = 15.0
MERGED_LIMIT = 60
COMMIT_DAYS = 30
GH_TIMEOUT = 25.0
GIT_TIMEOUT = 20.0
# A run snapshot (<run>.json) written up to this many seconds before the journal's last
# event still counts as the final word on the run.
SNAPSHOT_SLACK_S = 2.0
# A run without end snapshot and without a running agent for this long is shown as orphaned.
STALE_RUN_HOURS = 6.0

# What a plan at the approval gate links to: the doc on GitHub, its mockup on GitHub Pages.
PLAN_URL = "https://github.com/SutobeHD/LibraryManagementSystem/blob/main/"
MOCKUP_URL = "https://sutobehd.github.io/LibraryManagementSystem/research/mockups/"
SUMMARY_MAX = 6000  # characters of a plan's "## Approval Summary" sent to the page
PR_URL_RE = re.compile(r"^https://github\.com/[\w.-]+/[\w.-]+/pull/(\d+)/?$")
_META_DESC_RE = re.compile(r"""description:\s*(['"])((?:\\.|(?!\1).)*)\1""")
_META_PHASES_RE = re.compile(r"phases:\s*\[(.*?)\]", re.S)
_PHASE_TITLE_RE = re.compile(r"""title:\s*(['"])((?:\\.|(?!\1).)*)\1""")
_ARCHIVE_DATE_RE = re.compile(r"_\d{4}-\d{2}-\d{2}$")

Runner = Callable[[list[str], float], tuple[int, str, str]]

# Check-run outcome -> pass | fail | pending | skip | unknown.
_CHECK_FAIL = {"FAILURE", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE", "ERROR"}
_CHECK_SKIP = {"SKIPPED", "NEUTRAL", "STALE"}

# Result fields worth surfacing from an agent's structured output (shapes vary per workflow).
_VERDICT_KEYS = ("verdict", "honest_verdict", "corrected_verdict")
_BOOL_VERDICT_KEYS = ("all_closed", "sound", "all_green", "tests_green", "all_tests_pass")
_ISSUE_KEYS = ("issues", "problems", "findings", "must_fix", "open")
_LIST_KEYS = ("needs_user", "todos", "not_verified", "fixes")

_SNAPSHOT_STATUS = {
    "completed": "done",
    "done": "done",
    "success": "done",
    "killed": "aborted",
    "cancelled": "aborted",
    "aborted": "aborted",
    "failed": "failed",
    "error": "failed",
}

STAGE_LABELS = {"research": "Recherche", "implement": "Planung & Umsetzung", "archived": "Archiv"}
STATE_LABELS = {
    "idea": "Idee",
    "drafting": "Entwurf",
    "exploring": "Erkundung",
    "evaluated": "Bewertet",
    "parked": "Geparkt",
    "draftplan": "Planentwurf",
    "review": "Plan-Review",
    "approvalgate": "Approval-Gate",
    "rework": "Überarbeitung",
    "accepted": "Freigegeben",
    "inprogress": "In Umsetzung",
    "blocked": "Blockiert",
    "implemented": "Umgesetzt",
    "superseded": "Ersetzt",
    "abandoned": "Aufgegeben",
}
SOURCE_LABELS = {
    "prs": "GitHub PRs",
    "merged": "GitHub Merges",
    "registry": "Registry",
    "sites": "Branches/Worktrees",
    "commits": "git log",
    "runs": "Workflow-Journale",
    "pipeline": "Research-Docs",
}


class SourceError(Exception):
    """Expected failure of a data source; the message is shown on the page."""


def run_cmd(args: list[str], timeout: float, cwd: Path = REPO) -> tuple[int, str, str]:
    """(returncode, stdout, stderr). A missing binary or a timeout is rc -1 with a note."""
    try:
        res = subprocess.run(
            args,
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except FileNotFoundError:
        return -1, "", "nicht gefunden (nicht installiert oder nicht im PATH)"
    except subprocess.TimeoutExpired:
        return -1, "", f"Timeout nach {timeout:.0f} s"
    except OSError as e:
        return -1, "", str(e)
    return res.returncode, res.stdout, res.stderr


def _first_line(text: str, limit: int = 160) -> str:
    for line in text.splitlines():
        if line.strip():
            return line.strip()[:limit]
    return ""


def _clip(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _mtime(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def default_projects_dir(runner: Runner = run_cmd) -> Path:
    """Claude Code's project dir of the main checkout (where workflow journals land)."""
    root = REPO
    rc, out, _ = runner(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], 10)
    if rc == 0 and out.strip():
        root = Path(out.strip()).parent
    slug = re.sub(r"[^A-Za-z0-9]", "-", str(root))
    return Path.home() / ".claude" / "projects" / slug


# ───────────────────────────────────────────────────────────────────────────
# Cache
# ───────────────────────────────────────────────────────────────────────────


class Source:
    """One data source, computed at most once per `ttl` seconds.

    Cold: the first caller computes, concurrent callers wait for that result. Stale: the old
    value comes back at once and one background thread refreshes it. A failed compute keeps
    the last good value, records the error and is retried only after `ttl`, like a success.
    """

    def __init__(
        self,
        name: str,
        ttl: float,
        fn: Callable[[], Any],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.name = name
        self.ttl = ttl
        self.fn = fn
        self.clock = clock
        self.value: Any = None
        self.error = ""
        self.at: float | None = None
        self.ok_wall: float | None = None
        self.ms = 0
        self.calls = 0
        self._lock = threading.Lock()
        self._compute = threading.Lock()
        self.thread: threading.Thread | None = None

    def _refresh(self, only_if_cold: bool) -> None:
        with self._compute:
            if only_if_cold and self.at is not None:
                return
            t0 = time.perf_counter()
            try:
                value = self.fn()
            except SourceError as e:
                value, err = None, str(e)
            except Exception as e:  # one broken source must not take the page down
                value, err = None, f"{type(e).__name__}: {_clip(str(e), 200)}"
            else:
                err = ""
            with self._lock:
                if not err:
                    self.value = value
                    self.ok_wall = time.time()
                self.error = err
                self.at = self.clock()
                self.ms = round((time.perf_counter() - t0) * 1000)
                self.calls += 1

    def refresh(self) -> None:
        """Compute now, after a change this process made itself."""
        self._refresh(only_if_cold=False)

    def get(self) -> Any:
        with self._lock:
            if self.at is not None:
                expired = self.clock() - self.at >= self.ttl
                if expired and not (self.thread and self.thread.is_alive()):
                    self.thread = threading.Thread(
                        target=self._refresh,
                        args=(False,),
                        name=f"refresh-{self.name}",
                        daemon=True,
                    )
                    self.thread.start()
                return self.value
        self._refresh(only_if_cold=True)
        return self.value

    def status(self) -> dict:
        with self._lock:
            return {
                "id": self.name,
                "label": SOURCE_LABELS.get(self.name, self.name),
                "age_s": None if self.ok_wall is None else round(time.time() - self.ok_wall),
                "error": self.error,
                "ms": self.ms,
                "ttl_s": self.ttl,
                "refreshing": bool(self.thread and self.thread.is_alive()),
            }


# ───────────────────────────────────────────────────────────────────────────
# GitHub
# ───────────────────────────────────────────────────────────────────────────

OPEN_PR_FIELDS = (
    "number,title,headRefName,baseRefName,url,isDraft,mergeable,mergeStateStatus,"
    "reviewDecision,updatedAt,author,statusCheckRollup"
)
MERGED_PR_FIELDS = "number,title,headRefName,mergedAt,url,author"


def gh_json(runner: Runner, args: list[str]) -> Any:
    rc, out, err = runner(["gh", *args], GH_TIMEOUT)
    if rc != 0:
        raise SourceError(f"gh: {_first_line(err or out) or f'Exit-Code {rc}'}")
    try:
        return json.loads(out or "null")
    except json.JSONDecodeError as e:
        raise SourceError(f"gh: unlesbare Antwort ({e})") from e


def check_state(check: dict) -> str:
    """One statusCheckRollup entry -> pass | fail | pending | skip | unknown."""
    if check.get("__typename") == "StatusContext" or "context" in check:
        st = str(check.get("state", "")).upper()
        if st == "SUCCESS":
            return "pass"
        return "fail" if st in _CHECK_FAIL else "pending"
    if str(check.get("status", "")).upper() != "COMPLETED":
        return "pending"
    concl = str(check.get("conclusion", "")).upper()
    if concl == "SUCCESS":
        return "pass"
    if concl in _CHECK_FAIL:
        return "fail"
    return "skip" if concl in _CHECK_SKIP else "unknown"


def short_check_name(name: str) -> str:
    """'Python — ruff + mypy + pytest' -> 'Python'."""
    for sep in (" \u2014 ", " \u2013 ", " - ", ": "):
        if sep in name:
            return name.split(sep, 1)[0].strip() or name.strip()
    return name.strip()


def normalize_pr(p: dict) -> dict:
    latest: dict[tuple[str, str], tuple[str, dict]] = {}
    for c in p.get("statusCheckRollup") or []:
        if not isinstance(c, dict):
            continue
        name = str(c.get("name") or c.get("context") or "?")
        key = (str(c.get("workflowName") or ""), name)
        started = str(c.get("startedAt") or c.get("createdAt") or "")
        if key in latest and latest[key][0] >= started:
            continue  # an older run of the same job (re-run, push + pull_request)
        latest[key] = (
            started,
            {
                "name": short_check_name(name),
                "full": name,
                "workflow": key[0],
                "state": check_state(c),
            },
        )
    jobs = sorted((job for _, job in latest.values()), key=lambda j: j["name"].lower())
    states = {j["state"] for j in jobs}
    if not jobs:
        ci = "none"
    elif "fail" in states:
        ci = "fail"
    elif "pending" in states:
        ci = "pending"
    else:
        ci = "pass"
    url = str(p.get("url") or "")
    author = p.get("author")
    return {
        "number": int(p.get("number") or 0),
        "title": str(p.get("title") or ""),
        "branch": str(p.get("headRefName") or ""),
        "base": str(p.get("baseRefName") or ""),
        "url": url if PR_URL_RE.match(url) else "",
        "draft": bool(p.get("isDraft")),
        "mergeable": str(p.get("mergeable") or "UNKNOWN").upper(),
        "merge_state": str(p.get("mergeStateStatus") or "").upper(),
        "review": str(p.get("reviewDecision") or "").upper(),
        "updated": str(p.get("updatedAt") or ""),
        "author": str(author.get("login") or "") if isinstance(author, dict) else "",
        "checks": jobs,
        "ci": ci,
    }


def open_prs(runner: Runner) -> list[dict]:
    data = gh_json(
        runner, ["pr", "list", "--state", "open", "--limit", "100", "--json", OPEN_PR_FIELDS]
    )
    prs = [normalize_pr(p) for p in data or [] if isinstance(p, dict)]
    prs.sort(key=lambda p: -p["number"])
    return prs


def _local_dt(iso: str) -> datetime | None:
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone()
    except ValueError:
        return None


def merged_prs(runner: Runner, limit: int = MERGED_LIMIT) -> list[dict]:
    data = gh_json(
        runner,
        ["pr", "list", "--state", "merged", "--limit", str(limit), "--json", MERGED_PR_FIELDS],
    )
    out = []
    for p in data or []:
        if not isinstance(p, dict):
            continue
        dt = _local_dt(str(p.get("mergedAt") or ""))
        url = str(p.get("url") or "")
        out.append(
            {
                "number": int(p.get("number") or 0),
                "title": str(p.get("title") or ""),
                "branch": str(p.get("headRefName") or ""),
                "url": url if PR_URL_RE.match(url) else "",
                "merged_at": dt.isoformat(timespec="minutes") if dt else "",
                "date": dt.date().isoformat() if dt else "",
                "time": dt.strftime("%H:%M") if dt else "",
            }
        )
    out.sort(key=lambda p: p["merged_at"], reverse=True)
    return out


# ───────────────────────────────────────────────────────────────────────────
# git
# ───────────────────────────────────────────────────────────────────────────


def main_ref(runner: Runner, base: str = "main") -> str:
    """origin/<base> unless the local <base> contains it (or is the only one)."""

    def exists(ref: str) -> bool:
        return (
            runner(["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], GIT_TIMEOUT)[0]
            == 0
        )

    remote, local = exists(f"origin/{base}"), exists(base)
    if remote and local:
        rc = runner(["git", "merge-base", "--is-ancestor", f"origin/{base}", base], GIT_TIMEOUT)[0]
        return base if rc == 0 else f"origin/{base}"
    if remote:
        return f"origin/{base}"
    if local:
        return base
    raise SourceError(f"git: weder {base} noch origin/{base} gefunden")


def commits_per_day(
    runner: Runner, days: int = COMMIT_DAYS, today: date | None = None, base: str = "main"
) -> dict:
    today = today or date.today()
    ref = main_ref(runner, base)
    start = today - timedelta(days=days - 1)
    since = f"--since={start.isoformat()} 00:00:00"
    rc, out, err = runner(["git", "log", ref, since, "--no-merges", "--format=%cs"], GIT_TIMEOUT)
    if rc != 0:
        raise SourceError(f"git log: {_first_line(err) or f'Exit-Code {rc}'}")
    commits = Counter(line.strip() for line in out.splitlines() if line.strip())
    rc, out, _ = runner(
        ["git", "log", ref, since, "--merges", "--first-parent", "--format=%cs"], GIT_TIMEOUT
    )
    merges = (
        Counter(line.strip() for line in out.splitlines() if line.strip()) if rc == 0 else Counter()
    )
    series = []
    for i in range(days):
        d = (start + timedelta(days=i)).isoformat()
        series.append({"date": d, "commits": commits.get(d, 0), "merges": merges.get(d, 0)})
    head = ""
    rc, out, _ = runner(["git", "log", "-1", "--format=%h %cs", ref], GIT_TIMEOUT)
    if rc == 0:
        head = out.strip()
    branch = ""
    rc, out, _ = runner(["git", "rev-parse", "--abbrev-ref", "HEAD"], GIT_TIMEOUT)
    if rc == 0:
        branch = out.strip()
    return {
        "ref": ref,
        "head": head,
        "checkout": branch,
        "days": series,
        "total": sum(d["commits"] for d in series),
        "merges": sum(d["merges"] for d in series),
    }


# ───────────────────────────────────────────────────────────────────────────
# Registry: roadmap, decisions, tested growth
# ───────────────────────────────────────────────────────────────────────────


OPEN_PHASES = frozenset(fm.PHASES) - {"getestet", "verworfen"}


def who_counts(feats: Iterable[fm.Feature]) -> list[dict]:
    """Open features per USER_SHARES key: what Claude does alone and what needs the user."""
    counts = Counter(f.user_share for f in feats if f.phase in OPEN_PHASES)
    return [{"id": k, "label": v, "n": counts[k]} for k, v in fm.USER_SHARES.items()]


def feature_row(f: fm.Feature) -> dict:
    return {
        "id": f.id,
        "name": f.name,
        "phase": f.phase,
        "phase_label": fm.PHASES.get(f.phase, (f.phase,))[0],
        "status": f.status,
        "status_label": fm.STATUSES.get(f.status, (f.status,))[0],
        "tested": f.tested,
        "pr": f.pr,
        "branch": f.branch,
        "todo": list(f.todo),
        "open": f.phase in OPEN_PHASES,
        "who": f.user_share,
        "user_part": f.user_part,
        "area": f.area,
        "group": f.group,
    }


def roadmap_state(reg: fm.Registry) -> dict:
    """Per release the numbers of `feature_map.py --roadmap` plus the feature lists."""
    cur = fm.current_release(reg)
    order = {p: i for i, p in enumerate(fm.ROADMAP_PHASE_ORDER)}
    releases = []
    for r in reg.releases:
        s = fm.release_summary(reg, r)
        feats = sorted(
            (reg.features[i] for i in r.features),
            key=lambda f: (order.get(f.phase, 99), f.name.lower()),
        )
        releases.append(
            {
                "id": r.id,
                "label": r.label(),
                "stage": r.stage,
                "stage_label": fm.RELEASE_STAGES.get(r.stage, r.stage),
                "name": r.name,
                "goal": r.goal,
                "current": cur is r,
                "state": s["state"],
                "state_label": fm.RELEASE_STATES[s["state"]][0],
                "state_hint": fm.RELEASE_STATES[s["state"]][1],
                "total": s["total"],
                "tested": s["tested"],
                "on_main": s["on_main"],
                "on_branch": s["on_branch"],
                "bar": dict(s["bar"]),
                "phases": [
                    {"id": p, "label": fm.PHASES.get(p, (p,))[0], "n": n}
                    for p, n in sorted(s["phases"].items(), key=lambda kv: order.get(kv[0], 99))
                ],
                "by_branch": [{"key": k, "features": v} for k, v in s["by_branch"].items()],
                "unbuilt": list(s["unbuilt"]),
                "who": who_counts(feats),
                "features": [feature_row(f) for f in feats],
            }
        )
    unversioned = [f for f in reg.features.values() if f.area in reg.unversioned_areas]
    return {
        "releases": releases,
        "current": cur.id if cur else "",
        "unplanned": [feature_row(f) for f in reg.unplanned()],
        "unversioned": {
            "areas": [a.name for a in reg.areas if a.id in reg.unversioned_areas],
            "count": len(unversioned),
        },
    }


def head_text(path: Path, runner: Runner) -> str | None:
    """Content of a repo file in HEAD; None when git cannot say (no git, file not in HEAD)."""
    try:
        rel = path.relative_to(REPO).as_posix()
    except ValueError:
        return None
    rc, out, _ = runner(["git", "show", f"HEAD:./{rel}"], GIT_TIMEOUT)
    return out if rc == 0 else None


# "- **Mockup:** see `## Mockup` below." points to a section the page does not show.
MOCKUP_REF_RE = re.compile(
    r"\s*(?:[-*]\s+)?(?:\*\*)?Mockup:?(?:\*\*)?:?\s*(?:see\s+)?`?## Mockup`?(?:\s+below)?\.?", re.I
)


def approval_summary(text: str) -> str:
    """The lines of a plan's `## Approval Summary`, cut at a line end; without `>` marker lines
    and the pointer to the `## Mockup` section (the page has its own link)."""
    m = re.search(r"^## Approval Summary\b.*\n((?:(?!## ).*(?:\n|$))*)", text, re.M)
    if not m:
        return ""
    lines = [
        ln.rstrip()
        for ln in m.group(1).splitlines()
        if not ln.lstrip().startswith(">") and not MOCKUP_REF_RE.fullmatch(ln.rstrip())
    ]
    out = "\n".join(lines).strip()
    if len(out) > SUMMARY_MAX:
        cut = out[:SUMMARY_MAX]
        out = (cut.rpartition("\n")[0] or cut).rstrip() + "\n\n… (gekürzt)"
    return out


def plan_info(slug: str, plans: dict[str, dict], research: dict[str, tuple[str, str]]) -> dict:
    """Links and summary of the plan a gate question is about; "" for what does not exist."""
    info = {"plan_url": "", "mockup_url": "", "summary": ""}
    rel = research[slug][1] if slug in research else ""
    if slug in plans:
        path = plans[slug]["path"]
        rel = path.relative_to(fm.REPO).as_posix()
        with contextlib.suppress(OSError, UnicodeDecodeError):
            info["summary"] = approval_summary(path.read_text(encoding="utf-8"))
    if rel:
        info["plan_url"] = PLAN_URL + quote(rel)
        if (fm.RESEARCH_DIR / "mockups" / f"{slug}.html").is_file():
            info["mockup_url"] = f"{MOCKUP_URL}{quote(slug)}.html"
    return info


def decisions_state(reg: fm.Registry, path: Path | None = None, head: str | None = None) -> dict:
    """`head`: the file in HEAD, to mark answers that are not committed yet (None = unknown)."""
    path = path or fm.DECISIONS_FILE
    items, errors = fm.load_decisions(path, feature_ids=set(reg.features))
    text = ""
    with contextlib.suppress(OSError, UnicodeDecodeError):
        text = path.read_text(encoding="utf-8")
    pending = da.pending_answers(text, head) if head is not None else {}
    # Where a question stood before the click: its answer is shown at that place.
    order = {e.get("id"): i for i, e in enumerate(da.parse_entries(text))} if items else {}
    before = {e.get("id"): e.get("status") for e in da.parse_entries(head)} if pending else {}
    plans, research = fm.gate_plans(), fm._research_index()
    for d in items:
        d["mehrfach"] = bool(d["mehrfach"] and d["optionen"])
        d["optionen"] = fm.question_options(d["optionen"], d["empfehlung"])
        if d["gate"]:
            d.update(plan_info(d["gate"], plans, research))
            d["summary"] = d["zusammenfassung"] or d["summary"]
        f = reg.features.get(d["feature"]) if d["feature"] else None
        d["feature_name"] = f.name if f else ""
        d["feature_phase"] = f.phase if f else ""
        d["pending"] = d["id"] in pending
        d["undo"] = pending.get(d["id"], False)
        d["pos"] = order.get(d["id"], 0) + (0 if d["gate"] else len(items))
        d["aside"] = before.get(d["id"]) == "zurueckgestellt"
    try:
        rel = path.relative_to(REPO).as_posix()
    except ValueError:
        rel = path.name
    names = {f.research: f.name for f in reg.features.values() if f.research}
    return {
        "file": rel,
        "open": [d for d in items if d["status"] == "offen"],
        "later": [d for d in items if d["status"] == "zurueckgestellt"],
        "answered": [d for d in items if d["status"] not in fm.WAITING_STATUSES],
        # Plans at the gate without a question: only possible between two commits.
        "unasked": [
            {"slug": g, "name": names.get(g, ""), **plan_info(g, plans, research)}
            for g in fm.unasked_gates(items, plans)
        ],
        "changed": head is not None and text != head.replace("\r\n", "\n"),
        "head_known": head is not None,
        "errors": errors,
    }


def tested_growth(features: Iterable[fm.Feature], today: date | None = None) -> dict:
    """Cumulative count of tested features by their `tested` date (YYYY-MM counts on the 1st)."""
    today = today or date.today()
    per_day: Counter[str] = Counter()
    undated = month_only = 0
    for f in features:
        if f.phase != "getestet":
            continue
        d = f.tested
        if not d:
            undated += 1
            continue
        if len(d) == 7:
            month_only += 1
            d += "-01"
        per_day[d] += 1
    points = []
    total = 0
    for d in sorted(per_day):
        total += per_day[d]
        points.append({"date": d, "added": per_day[d], "total": total})
    week = (today - timedelta(days=6)).isoformat()
    return {
        "points": points,
        "dated": total,
        "undated": undated,
        "month_only": month_only,
        "total": total + undated,
        "last7": sum(n for d, n in per_day.items() if d >= week),
        "today": today.isoformat(),
    }


def registry_state(
    reg: fm.Registry, today: date | None = None, decisions_head: str | None = None
) -> dict:
    counts: Counter[str] = Counter(f.phase for f in reg.features.values())
    errors = reg.errors + reg.question_errors
    return {
        "title": str(reg.meta.get("title", "")),
        "base": str(reg.meta.get("base", "main")),
        "roadmap": roadmap_state(reg),
        "decisions": decisions_state(reg, head=decisions_head),
        "tested": tested_growth(reg.features.values(), today),
        "phases": [
            {"id": k, "label": v[0], "hint": v[1], "n": counts.get(k, 0)}
            for k, v in fm.PHASES.items()
        ],
        "feature_count": len(reg.features),
        "research": {f.research: f.id for f in reg.features.values() if f.research},
        "errors": errors[:20],
        "error_count": len(errors),
        "warning_count": len(reg.warnings),
    }


# ───────────────────────────────────────────────────────────────────────────
# Branches + worktrees (feature_map sites)
# ───────────────────────────────────────────────────────────────────────────


def site_row(s: fm.Site, reg: fm.Registry) -> dict:
    feats = sorted(s.features.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    return {
        "name": s.name,
        "kind": s.kind,
        "pr": s.pr,
        "worktree": s.worktree,
        "current": s.current,
        "last": s.last,
        "ahead": s.ahead,
        "own": s.own_commits,
        "unpushed": s.unpushed,
        "dirty": len(s.dirty),
        "stale": s.stale,
        "parked": s.parked,
        "features": [
            {
                "id": fid,
                "name": reg.features[fid].name,
                "phase": reg.features[fid].phase,
                "files": len(files),
            }
            for fid, files in feats
        ],
        "hubs": len(s.hubs),
        "unmapped": len(s.unmapped),
    }


def sites_state(prs_by_branch: dict[str, int]) -> dict:
    reg = fm.load_registry()  # fresh: attach_activity() mutates the features
    mapper = fm.Mapper(reg)
    sites, base = fm.collect_sites(reg, mapper, pr_max_age=float("inf"), prs=prs_by_branch)
    overlaps = fm.attach_activity(reg, sites)
    return {
        "base": base[:9],
        "stale_days": int(reg.meta.get("stale_days", 30)),
        "sites": [site_row(s, reg) for s in sites],
        "overlaps": [
            {"feature": fid, "name": reg.features[fid].name, "sites": names}
            for fid, names in overlaps.items()
        ],
    }


# ───────────────────────────────────────────────────────────────────────────
# Orchestration workflow runs (journal.jsonl)
# ───────────────────────────────────────────────────────────────────────────


def summarize_result(result: Any) -> dict:
    """The parts of an agent's structured output worth a glance: PR, verdict, issue counts."""
    if result is None:
        return {}
    if isinstance(result, str):
        return {"text": _clip(result, 160)}
    if not isinstance(result, dict):
        return {"text": _clip(json.dumps(result, ensure_ascii=False), 160)}
    out: dict[str, Any] = {}
    pr = result.get("pr_url")
    if isinstance(pr, str) and (m := PR_URL_RE.match(pr.strip())):
        out["pr_url"] = pr.strip()
        out["pr"] = int(m.group(1))
    if isinstance(result.get("branch"), str) and result["branch"].strip():
        out["branch"] = result["branch"].strip()
    for key in _VERDICT_KEYS:
        v = result.get(key)
        if isinstance(v, str) and v.strip():
            out["verdict"] = _clip(v, 48)
            if len(v.strip()) > 48:
                out["verdict_full"] = _clip(v, 600)
            break
    if "verdict" not in out:
        for key in _BOOL_VERDICT_KEYS:
            v = result.get(key)
            if isinstance(v, bool):
                out["verdict"] = "ok" if v else "nicht ok"
                out["verdict_key"] = key
                break
    for key in _ISSUE_KEYS:
        v = result.get(key)
        if isinstance(v, list):
            sev: Counter[str] = Counter()
            for item in v:
                s = item.get("severity") if isinstance(item, dict) else None
                sev[str(s).strip().lower() if s else "ohne"] += 1
            out["issues"] = {"total": len(v), "by_severity": dict(sev), "key": key}
            break
    feats = result.get("features")
    if isinstance(feats, list):
        out["features"] = [
            {"id": str(f.get("id", "")), "verdict": _clip(str(f.get("verdict", "")), 24)}
            for f in feats[:20]
            if isinstance(f, dict)
        ]
    for key in _LIST_KEYS:
        v = result.get(key)
        if isinstance(v, list) and v:
            out[key] = len(v)
    if not out:
        out["keys"] = sorted(str(k) for k in result)[:8]
    return out


def parse_journal(path: Path) -> dict:
    """Events of one run -> tasks keyed by journal key; a retry reuses its key."""
    attempts: dict[str, list[dict]] = {}
    order: list[str] = []
    launches = bad = 0
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                bad += 1
                continue
            if not isinstance(ev, dict):
                bad += 1
                continue
            kind = ev.get("type")
            if kind == "launched":
                launches += 1
                continue
            key = str(ev.get("key") or ev.get("agentId") or "")
            if not key or kind not in ("started", "result", "failed"):
                continue
            agent = str(ev.get("agentId") or "")
            if kind == "started":
                if key not in attempts:
                    order.append(key)
                    attempts[key] = []
                attempts[key].append(
                    {
                        "agent": agent,
                        "label": str(ev.get("label") or ""),
                        "phase": str(ev.get("phase") or ""),
                        "state": "running",
                        "result": None,
                    }
                )
                continue
            if key not in attempts:  # result for a start we never saw (journal cut)
                order.append(key)
                attempts[key] = [
                    {"agent": agent, "label": "", "phase": "", "state": "running", "result": None}
                ]
            lst = attempts[key]
            att = next((a for a in reversed(lst) if a["agent"] == agent), lst[-1])
            if kind == "result":
                att["state"] = "done"
                att["result"] = summarize_result(ev.get("result"))
            else:
                att["state"] = "failed"
    return {
        "launches": launches,
        "bad_lines": bad,
        "tasks": [{"key": k, "attempts": attempts[k]} for k in order],
    }


def run_meta(session_dir: Path, run_id: str) -> dict:
    """Run name, description and phase titles from <session>/workflows/scripts/<name>-<run>.js."""
    out: dict[str, Any] = {
        "name": run_id,
        "description": "",
        "phases": [],
        "script": "",
        "session": "",
    }
    scripts = session_dir / "workflows" / "scripts"
    hits = sorted(scripts.glob(f"*-{glob.escape(run_id)}.js")) if scripts.is_dir() else []
    if hits:
        p = hits[0]
        out["name"] = p.name[: -len(f"-{run_id}.js")] or run_id
        out["script"] = p.name
        with contextlib.suppress(OSError):
            head = p.read_text(encoding="utf-8", errors="replace")[:8000]
            if m := _META_DESC_RE.search(head):
                out["description"] = _clip(m.group(2).replace("\\'", "'"), 300)
            if m := _META_PHASES_RE.search(head):
                out["phases"] = [t.group(2) for t in _PHASE_TITLE_RE.finditer(m.group(1))]
    title_file = session_dir / "custom-title.json"
    with contextlib.suppress(OSError, json.JSONDecodeError, AttributeError):
        out["session"] = str(
            json.loads(title_file.read_text(encoding="utf-8")).get("customTitle", "")
        )
    return out


def run_snapshot(path: Path, journal_mtime: float) -> dict | None:
    """<session>/workflows/<run>.json, written when a run ends - None if missing or older
    than the journal's last event (the run was resumed afterwards)."""
    mtime = _mtime(path)
    if mtime is None or mtime < journal_mtime - SNAPSHOT_SLACK_S:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    raw = str(data.get("status") or "").lower()
    return {
        "status": _SNAPSHOT_STATUS.get(raw, "done"),
        "raw_status": raw,
        "name": str(data.get("workflowName") or ""),
        "phases": [
            str(p.get("title", "")) for p in data.get("phases") or [] if isinstance(p, dict)
        ],
        "tokens": data.get("totalTokens") if isinstance(data.get("totalTokens"), int) else None,
        "tool_calls": data.get("totalToolCalls")
        if isinstance(data.get("totalToolCalls"), int)
        else None,
        "duration_ms": data.get("durationMs") if isinstance(data.get("durationMs"), int) else None,
        "error": _first_line(str(data.get("error") or "")),
    }


def _group(label: str) -> str:
    """'review-code:devboard' -> 'devboard' (agents of one task share the suffix)."""
    return label.split(":", 1)[1] if ":" in label else label


def read_run(journal: Path, now: float, idle_minutes: float = AGENT_IDLE_MINUTES) -> dict:
    run_dir = journal.parent
    run_id = run_dir.name
    session_dir = run_dir.parent.parent.parent
    j_mtime = _mtime(journal) or now
    parsed = parse_journal(journal)
    meta = run_meta(session_dir, run_id)
    snap = run_snapshot(session_dir / "workflows" / f"{run_id}.json", j_mtime)
    idle_s = idle_minutes * 60
    tasks = []
    issues: Counter[str] = Counter()
    prs: list[str] = []
    first_start: float | None = None
    last_activity = j_mtime
    for t in parsed["tasks"]:
        latest = t["attempts"][-1]
        transcript = run_dir / f"agent-{latest['agent']}.jsonl"
        meta_file = run_dir / f"agent-{latest['agent']}.meta.json"
        started = _mtime(meta_file)
        active = _mtime(transcript) or started
        if started is not None:
            first_start = started if first_start is None else min(first_start, started)
        if active is not None:
            last_activity = max(last_activity, active)
        state = latest["state"]
        if state == "running":
            if snap:
                state = "aborted"
            elif active is None or now - active > idle_s:
                state = "idle"
        result = latest["result"] or {}
        if result.get("pr_url") and result["pr_url"] not in prs:
            prs.append(result["pr_url"])
        for sev, n in (result.get("issues") or {}).get("by_severity", {}).items():
            issues[sev] += n
        tasks.append(
            {
                "key": t["key"],
                "label": latest["label"] or t["key"][:16],
                "group": _group(latest["label"] or t["key"]),
                "phase": latest["phase"],
                "state": state,
                "agent": latest["agent"],
                "attempts": len(t["attempts"]),
                "started": started,
                "idle_s": None if active is None else max(0, round(now - active)),
                "result": result,
            }
        )
    counts = Counter(t["state"] for t in tasks)
    if snap:
        status = snap["status"]
    elif counts["running"]:
        status = "running"
    elif counts["idle"] or not tasks:
        # Nothing moves and no end snapshot: still waiting, or the run died long ago.
        status = "stale" if now - last_activity > STALE_RUN_HOURS * 3600 else "idle"
    else:
        status = "done"
    if status == "stale":
        for t in tasks:
            if t["state"] == "idle":
                t["state"] = "stale"
        counts = Counter(t["state"] for t in tasks)
    phase_titles = list(meta["phases"] or (snap or {}).get("phases") or [])
    for t in tasks:
        if t["phase"] and t["phase"] not in phase_titles:
            phase_titles.append(t["phase"])
    phases = []
    for title in phase_titles:
        mine = [t for t in tasks if t["phase"] == title]
        phases.append(
            {
                "title": title,
                "total": len(mine),
                "done": sum(1 for t in mine if t["state"] == "done"),
                "running": sum(1 for t in mine if t["state"] == "running"),
                "failed": sum(1 for t in mine if t["state"] in ("failed", "aborted")),
            }
        )
    return {
        "id": run_id,
        "name": meta["name"] if meta["script"] else ((snap or {}).get("name") or run_id),
        "description": meta["description"],
        "script": meta["script"],
        "session": session_dir.name,
        "session_title": meta["session"],
        "status": status,
        "snapshot": snap,
        "launches": parsed["launches"],
        "bad_lines": parsed["bad_lines"],
        "started": first_start,
        "last_activity": last_activity,
        "idle_s": max(0, round(now - last_activity)),
        "phases": phases,
        "counts": {
            "tasks": len(tasks),
            "attempts": sum(t["attempts"] for t in tasks),
            "done": counts["done"],
            "running": counts["running"],
            "idle": counts["idle"],
            "failed": counts["failed"],
            "aborted": counts["aborted"],
            "stale": counts["stale"],
        },
        "issues": dict(issues),
        "prs": prs,
        "tasks": tasks,
    }


def scan_runs(
    projects_dir: Path | None,
    now: float | None = None,
    days: float = RUN_DAYS,
    idle_minutes: float = AGENT_IDLE_MINUTES,
) -> list[dict]:
    """Every workflow run whose journal changed within `days`, running ones first."""
    if projects_dir is None or not projects_dir.is_dir():
        return []
    now = time.time() if now is None else now
    runs = []
    for journal in projects_dir.glob("*/subagents/workflows/*/journal.jsonl"):
        mtime = _mtime(journal)
        if mtime is None or now - mtime > days * 86400:
            continue
        with contextlib.suppress(OSError):
            runs.append(read_run(journal, now, idle_minutes))
    rank = {"running": 0, "idle": 1}
    # Newest start first, not last activity: two live runs swapped places on every poll.
    runs.sort(
        key=lambda r: (rank.get(r["status"], 2), -(r["started"] or r["last_activity"]), r["id"])
    )
    return runs


def link_reviews(prs: list[dict], runs: list[dict]) -> list[dict]:
    """Copies of the PR rows with the verdicts of the agents that built or reviewed them."""
    out = [dict(p) for p in prs]
    by_number = {p["number"]: p for p in out}
    for r in runs:
        pr_of_group: dict[str, int] = {}
        for t in r["tasks"]:
            if t["result"].get("pr"):
                pr_of_group[t["group"]] = t["result"]["pr"]
        for t in r["tasks"]:
            pr = pr_of_group.get(t["group"])
            if pr not in by_number or "verdict" not in t["result"]:
                continue
            by_number[pr].setdefault("agent_reviews", []).append(
                {
                    "run": r["name"],
                    "label": t["label"],
                    "verdict": t["result"]["verdict"],
                    "issues": (t["result"].get("issues") or {}).get("by_severity", {}),
                    "state": t["state"],
                }
            )
    return out


# ───────────────────────────────────────────────────────────────────────────
# Research pipeline
# ───────────────────────────────────────────────────────────────────────────


def pipeline_state(docs: list[ps.Doc], feature_by_slug: dict[str, str] | None = None) -> dict:
    feature_by_slug = feature_by_slug or {}

    def doc_row(d: ps.Doc) -> dict:
        slug = _ARCHIVE_DATE_RE.sub("", d.slug)
        return {
            "slug": d.slug,
            "age": d.age_days,
            "last": d.last_lifecycle.isoformat() if d.last_lifecycle else "",
            "path": d.path.relative_to(REPO).as_posix()
            if d.path.is_relative_to(REPO)
            else d.path.name,
            "feature": feature_by_slug.get(slug, ""),
        }

    stages = []
    for stage, states in ps.STAGE_STATES.items():
        mine = [d for d in docs if d.stage == stage]
        seen = list(states) + sorted({d.state for d in mine} - set(states))
        lanes = []
        for st in seen:
            entries = [d for d in mine if d.state == st]
            lanes.append(
                {
                    "state": st,
                    "label": STATE_LABELS.get(st, st),
                    "gate": st in ps.GATE_STATES,
                    "known": st in states,
                    "count": len(entries),
                    "docs": [doc_row(d) for d in entries],
                }
            )
        stages.append(
            {
                "stage": stage,
                "label": STAGE_LABELS.get(stage, stage),
                "count": len(mine),
                "lanes": lanes,
            }
        )
    trends = ps.compute_trends(docs)
    moved = [d.last_lifecycle for d in docs if d.last_lifecycle]
    last = max(moved) if moved else None
    return {
        "total": len(docs),
        "gates": [
            {**doc_row(d), "state": d.state, "label": ps.GATE_STATES[d.state]}
            for d in ps.open_gates(docs)
        ],
        "stages": stages,
        "last_move": last.isoformat() if last else "",
        "last_move_days": (date.today() - last).days if last else None,
        "throughput_30": trends["throughput_30"],
        "throughput_90": trends["throughput_90"],
        "slowest_state": trends["slowest_state"] or "",
        "slowest_avg": round(trends["slowest_avg"], 1),
    }


# ───────────────────────────────────────────────────────────────────────────
# State
# ───────────────────────────────────────────────────────────────────────────


def kpis(s: dict) -> dict:
    road = s.get("roadmap") or {}
    cur = next((r for r in road.get("releases", []) if r["current"]), None)
    phases = {p["id"]: p["n"] for p in s.get("phases") or []}
    prs = s.get("prs") or []
    runs = s.get("runs") or []
    dec = s.get("decisions") or {}
    return {
        "release": (
            {
                "label": cur["label"],
                "tested": cur["tested"],
                "total": cur["total"],
                "state_label": cur["state_label"],
            }
            if cur
            else None
        ),
        "features": {
            "total": s.get("feature_count") or 0,
            "getestet": phases.get("getestet", 0),
            "testen": phases.get("testen", 0),
            "fertig": phases.get("fertig", 0),
        },
        "prs": {
            "open": len(prs),
            "ci_fail": sum(1 for p in prs if p["ci"] == "fail"),
            "ci_pending": sum(1 for p in prs if p["ci"] == "pending"),
            "conflicts": sum(1 for p in prs if p["mergeable"] == "CONFLICTING"),
        },
        "agents": {
            "running": sum(r["counts"]["running"] for r in runs),
            "runs": len(runs),
            "runs_running": sum(1 for r in runs if r["status"] == "running"),
        },
        "decisions_open": len(dec.get("open") or []),
        "decisions_later": len(dec.get("later") or []),
        "decisions_pending": sum(
            1 for key in ("answered", "later") for d in dec.get(key) or [] if d.get("pending")
        ),
        # Only plans without a question: the others already count as an open question.
        "gates_unasked": len(dec.get("unasked") or []),
    }


class Dashboard:
    """The cached data sources and the /api/state assembly."""

    def __init__(
        self,
        projects_dir: Path | None = None,
        runner: Runner = run_cmd,
        run_days: float = RUN_DAYS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.projects_dir = projects_dir
        self.runner = runner
        self.run_days = run_days
        self.sources: dict[str, Source] = {
            "prs": Source("prs", GH_TTL, lambda: open_prs(self.runner), clock),
            "merged": Source("merged", GH_TTL, lambda: merged_prs(self.runner), clock),
            "registry": Source("registry", LOCAL_TTL, self._registry, clock),
            "sites": Source("sites", SITES_TTL, self._sites, clock),
            "commits": Source("commits", LOCAL_TTL, lambda: commits_per_day(self.runner), clock),
            "runs": Source(
                "runs", LOCAL_TTL, lambda: scan_runs(self.projects_dir, days=self.run_days), clock
            ),
            "pipeline": Source("pipeline", LOCAL_TTL, self._pipeline, clock),
        }

    def _registry(self) -> dict:
        head = head_text(fm.DECISIONS_FILE, self.runner)
        return registry_state(fm.load_registry(), decisions_head=head)

    def answer(self, payload: object) -> dict:
        """Record ({id, optionen, text}), set aside ({id, later: true}) or take back
        ({id, undo: true}) the answer to one question."""
        if not isinstance(payload, dict) or not isinstance(payload.get("id"), str):
            raise da.AnswerError(400, "Ungültige Anfrage: id fehlt.")
        did, path = payload["id"], fm.DECISIONS_FILE
        antwort = ""
        if payload.get("undo") is True:
            da.undo_answer(path, did, head_text(path, self.runner))
        elif payload.get("later") is True:
            da.postpone(path, did)
        else:
            antwort = da.record_answer(
                path, did, payload.get("optionen", []), payload.get("text", "")
            )
        self.sources["registry"].refresh()
        return {"ok": True, "id": did, "antwort": antwort}

    def _sites(self) -> dict:
        prs = self.sources["prs"].get() if "prs" in self.sources else None
        return sites_state({p["branch"]: p["number"] for p in prs or []})

    def _pipeline(self) -> dict:
        reg = self.sources["registry"].get() if "registry" in self.sources else None
        return pipeline_state(ps.scan(), (reg or {}).get("research") or {})

    def state(self) -> dict:
        t0 = time.perf_counter()
        names = list(self.sources)
        with ThreadPoolExecutor(max_workers=max(1, len(names)), thread_name_prefix="src") as ex:
            values = dict(zip(names, ex.map(lambda n: self.sources[n].get(), names), strict=True))
        reg = values.get("registry") or {}
        runs = values.get("runs") or []
        commits = values.get("commits") or {}
        s: dict[str, Any] = {
            "generated": datetime.now().isoformat(timespec="seconds"),
            "poll_seconds": POLL_SECONDS,
            "run_days": self.run_days,
            "title": reg.get("title") or "Music Library Manager",
            "repo": {
                "checkout": commits.get("checkout", ""),
                "ref": commits.get("ref", ""),
                "head": commits.get("head", ""),
                "path": REPO.name,
            },
            "sources": [self.sources[n].status() for n in names],
            "roadmap": reg.get("roadmap"),
            "decisions": reg.get("decisions"),
            "tested": reg.get("tested"),
            "phases": reg.get("phases") or [],
            "feature_count": reg.get("feature_count", 0),
            "registry_errors": reg.get("errors") or [],
            "prs": link_reviews(values.get("prs") or [], runs),
            "merged": values.get("merged") or [],
            "sites": values.get("sites"),
            "runs": runs,
            "commits": commits or None,
            "pipeline": values.get("pipeline"),
        }
        s["kpis"] = kpis(s)
        s["build_ms"] = round((time.perf_counter() - t0) * 1000)
        return s


# ───────────────────────────────────────────────────────────────────────────
# HTTP
# ───────────────────────────────────────────────────────────────────────────

CSP = (
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; "
    "frame-ancestors 'self'"
)


def render_page(state: dict | None = None) -> str:
    """The page; with `state` a static snapshot (embedded data, no polling)."""
    payload = "null"
    if state is not None:
        # "<" escaped: no "</script>" or "<!--" can end the data block early.
        payload = json.dumps(state, ensure_ascii=False).replace("<", "\\u003c")
    return PAGE.replace("/*__STATE__*/null", payload).replace(
        "__POLL_MS__", str(POLL_SECONDS * 1000)
    )


class DashboardServer(ThreadingHTTPServer):
    daemon_threads = True
    # http.server sets SO_REUSEADDR. On Windows that lets a second process bind a port that is
    # still listening: both run, requests land on either (an old instance keeps answering) and
    # the "port taken" error never shows. POSIX only reuses TIME_WAIT ports, so keep it there.
    allow_reuse_address = os.name != "nt"

    def __init__(self, addr: tuple[str, int], board: Dashboard) -> None:
        super().__init__(addr, Handler)
        self.board = board
        self.token = secrets.token_urlsafe(32)
        self.page = render_page(None).encode("utf-8")

    @property
    def own_hosts(self) -> set[str]:
        port = self.server_address[1]
        return {f"127.0.0.1:{port}", f"localhost:{port}"}

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):  # Windows only: no later bind on top of us
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class Handler(BaseHTTPRequestHandler):
    server: DashboardServer
    server_version = "LMSDevDashboard/1"

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").strip().lower()
        return host in self.server.own_hosts | {"127.0.0.1", "localhost"}

    def _post_refusal(self) -> str:
        """Why this POST is not from our own page; "" = it is."""
        origin = (self.headers.get("Origin") or "").strip().lower()
        if origin not in {f"http://{h}" for h in self.server.own_hosts}:
            return "Anfrage kommt nicht von dieser Seite."
        if (self.headers.get("Sec-Fetch-Site") or "same-origin").strip().lower() != "same-origin":
            return "Anfrage kommt nicht von dieser Seite."
        token = (self.headers.get("X-Dashboard-Token") or "").encode("utf-8", "replace")
        if not secrets.compare_digest(token, self.server.token.encode("ascii")):
            return "Die Seite gehört zu einem älteren Server-Start, bitte neu laden."
        return ""

    def _send_json(self, code: int, data: dict) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8", "replace")
        self._send(code, body, "application/json; charset=utf-8")

    def _read_body(self) -> bytes:
        try:
            length = int(self.headers.get("Content-Length") or "")
        except ValueError as e:
            raise da.AnswerError(411, "Content-Length fehlt.") from e
        self.connection.settimeout(10)
        try:
            body = self.rfile.read(max(0, min(length, 16 * MAX_BODY)))
        except OSError as e:
            raise da.AnswerError(408, "Anfrage unvollständig.") from e
        if not 0 <= length <= MAX_BODY:
            raise da.AnswerError(413, "Anfrage zu groß.")
        return body

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        with contextlib.suppress(ConnectionError):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "same-origin")
            self.send_header("Content-Security-Policy", CSP)
            self.end_headers()
            if body:
                self.wfile.write(body)

    def do_POST(self) -> None:
        try:
            body = self._read_body()  # first: closing with unread data resets the connection
            if not self._host_ok():
                raise da.AnswerError(403, "forbidden: open http://127.0.0.1 directly")
            if urlsplit(self.path).path != "/api/answer":
                raise da.AnswerError(404, "not found")
            if refusal := self._post_refusal():
                raise da.AnswerError(403, refusal)
            if self.headers.get_content_type() != "application/json":
                raise da.AnswerError(415, "Nur application/json.")
            try:
                payload = json.loads(body)
            except ValueError as e:
                raise da.AnswerError(400, "Ungültiges JSON.") from e
            self._send_json(200, self.server.board.answer(payload))
        except da.AnswerError as e:
            self._send_json(e.code, {"error": str(e)})
        except Exception as e:  # report, never drop the connection without an answer
            self._send_json(500, {"error": f"{type(e).__name__}: {_clip(str(e), 300)}"})

    def do_GET(self) -> None:
        if not self._host_ok():
            self._send(
                403, b"forbidden: open http://127.0.0.1 directly", "text/plain; charset=utf-8"
            )
            return
        path = urlsplit(self.path).path
        if path in ("/", "/index.html"):
            self._send(200, self.server.page, "text/html; charset=utf-8")
        elif path == "/api/state":
            try:
                state = {**self.server.board.state(), "answer_token": self.server.token}
                body = json.dumps(state, ensure_ascii=False).encode("utf-8")
            except Exception as e:  # report, never drop the connection without an answer
                err = json.dumps({"error": f"{type(e).__name__}: {_clip(str(e), 300)}"})
                self._send(500, err.encode("utf-8"), "application/json; charset=utf-8")
                return
            self._send(200, body, "application/json; charset=utf-8")
        elif path == "/favicon.ico":
            self._send(204, b"", "image/x-icon")
        else:
            self._send(404, b"not found", "text/plain; charset=utf-8")

    def log_message(self, format: str, *args: Any) -> None:
        return


def port_in_use(port: int) -> bool:
    """Something answers on 127.0.0.1:<port>, also when it listens on 0.0.0.0. Windows lets us
    bind 127.0.0.1 on top of such a server and would take its page away."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            return True
    except OSError:
        return False


def open_server(port: int | None, board: Dashboard) -> DashboardServer:
    """The server on `port`, or without one on the first free default port. OSError = none."""
    candidates = [port] if port is not None else range(DEFAULT_PORT, DEFAULT_PORT + PORT_TRIES)
    last = OSError("kein Port")
    for p in candidates:
        if p and port_in_use(p):
            last = OSError(f"Port {p} ist belegt")
            continue
        try:
            return DashboardServer(("127.0.0.1", p), board)
        except (OSError, OverflowError) as e:
            last = OSError(f"Port {p}: {e}")
    raise last


def main(argv: list[str] | None = None) -> int:
    with contextlib.suppress(AttributeError):
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
        sys.stderr.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    os.environ["GIT_OPTIONAL_LOCKS"] = "0"
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        "--port",
        type=int,
        help=f"exactly this port (default: first free one from {DEFAULT_PORT} "
        f"to {DEFAULT_PORT + PORT_TRIES - 1})",
    )
    ap.add_argument("--open", action="store_true", help="open the page in the default browser")
    ap.add_argument("--html", metavar="FILE", help="write a static snapshot to FILE and exit")
    ap.add_argument(
        "--projects-dir",
        type=Path,
        help="Claude Code project dir with the workflow journals "
        "(default: ~/.claude/projects/<main checkout path as slug>)",
    )
    ap.add_argument(
        "--run-days",
        type=float,
        default=RUN_DAYS,
        help=f"show workflow runs active within N days (default {RUN_DAYS:g})",
    )
    args = ap.parse_args(argv)
    projects = args.projects_dir or default_projects_dir()
    board = Dashboard(projects_dir=projects, run_days=args.run_days)

    if args.html:
        out = Path(args.html)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(render_page(board.state()), encoding="utf-8")
        print(f"Dev-Dashboard-Schnappschuss: {out}")
        return 0

    try:
        server = open_server(args.port, board)
    except OSError as e:
        wanted = args.port if args.port is not None else f"{DEFAULT_PORT} und die nächsten"
        print(
            f"Port {wanted} nicht verfügbar ({e}) - anderen mit --port <n> wählen.",
            file=sys.stderr,
        )
        return 1
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    threading.Thread(target=board.state, name="warm-up", daemon=True).start()
    print(f"Dev-Dashboard läuft: {url}  (Journale: {projects})", flush=True)
    if args.open:
        webbrowser.open(url)
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


# ───────────────────────────────────────────────────────────────────────────
# Page (self-contained: no CDN, no build). Colours: Melodex tokens of
# frontend/src/index.css; phase colours as in scripts/feature_map_template.html;
# roadmap segments + chart series validated for CVD on the panel surface.
# ───────────────────────────────────────────────────────────────────────────

_CSS = r"""
:root {
  color-scheme: dark;
  --bg: #0d0f14; --shell: #13161d; --panel: #1a1e27; --surface: #1e2230; --card: #222736;
  --hover: #272c3a; --selected: #2a3045;
  --line: #2a2f3e; --line-2: #353c50; --line-3: #404760;
  --ink: #f0f2f7; --ink-2: #9ba3b8; --ink-3: #8a92a8;
  --amber: #e8a42a; --amber-2: #f5c860; --amber-bg: rgb(232 164 42 / 0.08); --amber-line: rgb(232 164 42 / 0.38);
  --good: #0ca30c; --good-ink: #3dd68c; --warn: #fab219; --bad: #e85c4a; --run: #4a9ee8;
  --seg-getestet: #0ca30c; --seg-main: #3987e5; --seg-branch: #d55181; --seg-offen: #353c50;
  --series-1: #3987e5; --series-tested: #0ca30c;
  --ph-idee: #8b949e; --ph-geplant: #58a6ff; --ph-angefangen: #39c5cf; --ph-fertig: #a371f7;
  --ph-testen: #f59e0b; --ph-getestet: #3fb950; --ph-verworfen: #f85149;
  --font: "DM Sans", "Segoe UI", system-ui, -apple-system, sans-serif;
  --mono: "JetBrains Mono", "Cascadia Code", Consolas, ui-monospace, monospace;
}
* { box-sizing: border-box; }
html { scroll-behavior: smooth; }
body { margin: 0; background: var(--bg); color: var(--ink); font: 14px/1.5 var(--font);
  -webkit-font-smoothing: antialiased; }
body.offline main { opacity: .55; transition: opacity .3s; }
a { color: var(--amber); text-decoration: none; }
a:hover { text-decoration: underline; color: var(--amber-2); }
code { font-family: var(--mono); font-size: 11.5px; color: var(--ink-2); background: var(--card);
  border: 1px solid var(--line); border-radius: 4px; padding: 0 4px; overflow-wrap: anywhere; }
b { font-weight: 650; }
.muted { color: var(--ink-2); }
.warn-t { color: var(--warn); }
.sticky { position: sticky; top: 0; z-index: 20; background: var(--shell); border-bottom: 1px solid var(--line); }
.top { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 14px; padding: 10px 16px 4px;
  max-width: 1320px; margin: 0 auto; }
.brand { display: flex; align-items: baseline; gap: 10px; min-width: 0; flex-wrap: wrap; }
.logo { width: 9px; height: 9px; border-radius: 2px; background: var(--amber); align-self: center;
  transform: rotate(45deg); flex: none; }
.brand h1 { margin: 0; font-size: 16px; font-weight: 700; letter-spacing: -.01em; }
.brand .sub { color: var(--ink-2); font-size: 12.5px; }
.status { margin-left: auto; color: var(--ink-2); font-size: 12px; font-variant-numeric: tabular-nums; }
.btn { font: inherit; font-size: 12.5px; color: var(--ink); background: var(--card); border: 1px solid var(--line-2);
  border-radius: 6px; padding: 3px 10px; cursor: pointer; }
.btn:hover { background: var(--hover); border-color: var(--line-3); }
.btn:disabled { opacity: .6; cursor: progress; }
.nav { display: flex; gap: 2px; overflow-x: auto; padding: 0 10px; max-width: 1320px; margin: 0 auto;
  scrollbar-width: none; }
.nav a { color: var(--ink-2); padding: 6px 8px 7px; border-bottom: 2px solid transparent; white-space: nowrap; font-size: 13px; }
.nav a:hover { color: var(--ink); text-decoration: none; border-bottom-color: var(--line-3); }
.n { display: inline-block; min-width: 18px; padding: 0 6px; border-radius: 9px; background: var(--card);
  border: 1px solid var(--line-2); color: var(--ink-2); font-size: 11px; font-weight: 600; line-height: 16px;
  text-align: center; font-variant-numeric: tabular-nums; vertical-align: 1px; }
.n:empty { display: none; }
.n.hot { background: var(--amber); border-color: var(--amber); color: #111; }
main { max-width: 1320px; margin: 0 auto; padding: 10px 16px 56px; }
.sources { display: flex; flex-wrap: wrap; gap: 2px 14px; font-size: 11.5px; color: var(--ink-2); margin: 0 0 10px; }
.src { white-space: nowrap; }
.src.bad { color: var(--bad); }
.dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 5px; vertical-align: 0; flex: none; }
.kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(185px, 1fr)); gap: 10px; }
.kpi { display: flex; flex-direction: column; gap: 1px; background: var(--panel); border: 1px solid var(--line);
  border-radius: 10px; padding: 11px 14px; color: var(--ink); min-width: 0; }
.kpi:hover { border-color: var(--line-3); text-decoration: none; color: var(--ink); }
.kpi.hot { border-color: var(--amber-line); background: linear-gradient(var(--amber-bg), var(--amber-bg)), var(--panel); }
.kpi-l { font-size: 12px; color: var(--ink-2); }
.kpi-v { font-size: 26px; font-weight: 650; line-height: 1.2; }
.kpi-v small { font-size: 15px; color: var(--ink-2); font-weight: 500; }
.kpi-s { font-size: 12px; color: var(--ink-2); }
.sec { background: var(--panel); border: 1px solid var(--line); border-radius: 12px; padding: 14px 16px 16px;
  margin-top: 14px; scroll-margin-top: 92px; min-width: 0; }
.sec-h { display: flex; flex-wrap: wrap; align-items: baseline; gap: 2px 12px; margin-bottom: 6px; }
.sec-h h2 { margin: 0; font-size: 18px; font-weight: 700; letter-spacing: -.01em; }
.sec-sub { color: var(--ink-2); font-size: 12.5px; font-weight: 400; }
h3.sub { font-size: 14px; font-weight: 650; margin: 18px 0 8px; scroll-margin-top: 92px; }
.note { margin: 6px 0; padding: 8px 12px; border-radius: 8px; background: var(--surface); border: 1px solid var(--line);
  color: var(--ink-2); font-size: 13px; }
.note.bad { color: var(--ink); border-color: rgb(232 92 74 / .45); background: rgb(232 92 74 / .08); }
.note.ok { color: var(--ink); border-color: rgb(12 163 12 / .45); background: rgb(12 163 12 / .08); }
.hint { color: var(--ink-2); font-size: 12.5px; margin: 6px 0; }
.chip { display: inline-flex; align-items: center; gap: 4px; padding: 0 8px; border-radius: 999px; background: var(--card);
  border: 1px solid var(--line-2); font-size: 11.5px; line-height: 19px; color: var(--ink); white-space: nowrap;
  margin: 1px 4px 1px 0; max-width: 100%; overflow: hidden; text-overflow: ellipsis; }
.chip.good { border-color: rgb(12 163 12 / .55); background: rgb(12 163 12 / .12); }
.chip.bad { border-color: rgb(232 92 74 / .55); background: rgb(232 92 74 / .12); }
.chip.warn { border-color: rgb(250 178 25 / .5); background: rgb(250 178 25 / .10); }
.chip.run { border-color: rgb(74 158 232 / .55); background: rgb(74 158 232 / .12); }
.chip.muted { color: var(--ink-2); }
.chip.cur { border-color: var(--amber); background: var(--amber); color: #111; font-weight: 650; }
.chip.rs-erreicht { border-color: rgb(12 163 12 / .55); background: rgb(12 163 12 / .12); }
.chip.rs-testbar { border-color: var(--amber-line); background: var(--amber-bg); }
.chip.br { font-family: var(--mono); font-size: 11px; }
.badge { display: inline-block; padding: 0 8px; border-radius: 6px; font-size: 11.5px; font-weight: 650; line-height: 20px;
  background: var(--card); border: 1px solid var(--line-2); white-space: nowrap; }
.badge.run { background: rgb(74 158 232 / .16); border-color: rgb(74 158 232 / .6); }
.badge.good { background: rgb(12 163 12 / .14); border-color: rgb(12 163 12 / .55); }
.badge.warn { background: rgb(250 178 25 / .12); border-color: rgb(250 178 25 / .5); }
.badge.bad { background: rgb(232 92 74 / .14); border-color: rgb(232 92 74 / .55); }
/* roadmap */
.legend { display: flex; flex-wrap: wrap; gap: 4px 16px; font-size: 12px; color: var(--ink-2); margin: 0 0 6px; }
.legend span { display: inline-flex; align-items: center; gap: 6px; }
.sw { display: inline-block; width: 12px; height: 8px; border-radius: 2px; }
.rel { padding: 12px 0 10px; border-top: 1px solid var(--line); }
.rel.is-cur { border-left: 3px solid var(--amber); padding-left: 12px; margin-left: -4px; }
.rel-head { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 8px; }
.rel-head h3 { margin: 0 6px 0 0; font-size: 15px; font-weight: 650; }
.rel-nums { margin-left: auto; color: var(--ink-2); font-size: 13px; font-variant-numeric: tabular-nums; white-space: nowrap; }
.rel-nums b { color: var(--ink); font-size: 15px; }
.segbar { display: flex; gap: 2px; height: 8px; border-radius: 4px; overflow: hidden; margin: 8px 0 6px; }
.seg { height: 100%; flex-basis: 0; min-width: 3px; outline: none; }
.seg:hover, .seg:focus-visible { filter: brightness(1.3); }
.goal { color: var(--ink-2); font-size: 12.5px; margin: 4px 0; max-width: 980px; }
.pcs { display: flex; flex-wrap: wrap; gap: 2px 14px; font-size: 12.5px; }
.pc { white-space: nowrap; font-variant-numeric: tabular-nums; }
.need { font-size: 12.5px; margin: 4px 0; color: var(--ink); }
.need b { color: var(--amber); }
details > summary { cursor: pointer; color: var(--ink-2); font-size: 12.5px; padding: 3px 0; list-style-position: outside; }
details > summary:hover { color: var(--ink); }
details.feats { margin-top: 4px; }
.fgroup { margin: 6px 0 10px; }
.fgh { font-size: 12.5px; font-weight: 650; display: flex; align-items: center; gap: 2px; margin-bottom: 2px; }
.flist { margin: 0; padding: 0 0 0 16px; list-style: none; columns: 2 420px; column-gap: 28px; }
.flist > li { break-inside: avoid; padding: 2px 0; font-size: 13px; }
.flist code { font-size: 10.5px; }
.date { color: var(--ink-2); font-size: 11.5px; font-variant-numeric: tabular-nums; }
.todo { margin: 1px 0 2px; padding-left: 16px; color: var(--ink-2); font-size: 12px; }
/* tables */
.scroll { overflow-x: auto; max-width: 100%; }
.tbl { width: 100%; border-collapse: collapse; font-size: 13px; }
.tbl th { text-align: left; color: var(--ink-2); font-weight: 600; font-size: 11.5px; padding: 5px 8px;
  border-bottom: 1px solid var(--line-2); white-space: nowrap; }
.tbl td { padding: 6px 8px; border-bottom: 1px solid var(--line); vertical-align: top; }
.tbl tr:hover td { background: rgb(255 255 255 / .015); }
.tbl.small td, .tbl.small th { padding: 3px 8px; font-size: 12px; }
.num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
.tbl td.t { min-width: 220px; }
code.br { display: inline-block; max-width: 250px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; vertical-align: bottom; }
.wt { font-family: var(--mono); font-size: 11.5px; color: var(--ink-2); }
.sub-t { display: block; color: var(--ink-2); font-size: 11.5px; }
.ci { display: inline-flex; align-items: center; gap: 3px; margin: 1px 8px 1px 0; font-size: 12px; white-space: nowrap; }
.ci b { font-weight: 700; width: 12px; text-align: center; }
.ci-pass b { color: var(--good-ink); } .ci-fail b { color: var(--bad); } .ci-pending b { color: var(--warn); }
.ci-skip b, .ci-unknown b { color: var(--ink-2); }
.chip.f { max-width: 220px; }
.warnbox, .errbox { border: 1px solid rgb(250 178 25 / .45); background: rgb(250 178 25 / .07); border-radius: 8px;
  padding: 8px 12px; margin: 6px 0 10px; font-size: 13px; }
.errbox { border-color: rgb(232 92 74 / .5); background: rgb(232 92 74 / .07); }
.warnbox ul, .errbox ul { margin: 4px 0 0; padding-left: 18px; }
/* runs */
.run { border: 1px solid var(--line); border-radius: 10px; padding: 8px 12px; margin: 8px 0; background: var(--surface); }
.run[open] { padding-bottom: 10px; }
.run > summary { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 10px; color: var(--ink); font-size: 13px; }
.run > summary::-webkit-details-marker { display: none; }
.run > summary::before { content: "▸"; color: var(--ink-2); width: 10px; }
.run[open] > summary::before { content: "▾"; }
.rn { font-size: 14px; }
.phases { display: flex; flex-wrap: wrap; align-items: center; gap: 4px; margin: 6px 0; font-size: 12.5px; }
.phase { border: 1px solid var(--line-2); border-radius: 6px; padding: 0 8px; line-height: 22px; color: var(--ink-2); }
.phase.on { color: var(--ink); border-color: rgb(74 158 232 / .7); background: rgb(74 158 232 / .12); }
.phase.ok { color: var(--ink); border-color: rgb(12 163 12 / .5); }
.arrow { color: var(--ink-3); }
.iss { font-size: 12px; color: var(--ink-2); }
/* history */
.grid2 { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 8px 28px; }
.grid2 > div { min-width: 0; }
.chart { margin: 0; }
.chart svg { display: block; max-width: 100%; height: auto; overflow: visible; }
.chart figcaption { font-size: 12.5px; color: var(--ink-2); margin-top: 4px; }
.chart figcaption b { color: var(--ink); }
.grid { stroke: var(--line); stroke-width: 1; }
.axis { stroke: var(--line-3); stroke-width: 1; }
.tick { fill: var(--ink-2); font-size: 11px; font-family: var(--font); font-variant-numeric: tabular-nums; }
.val { fill: var(--ink); font-size: 11.5px; font-weight: 650; font-family: var(--font); }
.bar { fill: var(--series-1); }
.col { outline: none; }
.col:hover .bar, .col:focus .bar { filter: brightness(1.3); }
.hit { fill: transparent; }
.line-t { fill: none; stroke: var(--series-tested); stroke-width: 2; stroke-linejoin: round; stroke-linecap: round; }
.area-t { fill: var(--series-tested); opacity: .1; }
.end-dot { fill: var(--series-tested); stroke: var(--panel); stroke-width: 2; }
.xhair { stroke: var(--ink-2); stroke-width: 1; pointer-events: none; }
.tv { margin-top: 2px; }
.tl { max-height: 640px; overflow-y: auto; padding-right: 4px; }
.who { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 6px; margin: 6px 0 4px; font-size: 12.5px; }
.who .chip b { font-variant-numeric: tabular-nums; }
.chip.who-user { border-color: var(--amber); background: var(--amber-bg); }
.chip.who-together { border-color: rgb(74 158 232 / .55); background: rgb(74 158 232 / .12); }
.upart { display: block; font-size: 12.5px; color: var(--amber-2); }
.tl-day { position: relative; padding: 0 0 8px 16px; border-left: 1px solid var(--line-2); margin-left: 4px; }
.tl-day::before { content: ""; position: absolute; left: -5px; top: 5px; width: 9px; height: 9px; border-radius: 50%;
  background: var(--panel); border: 2px solid var(--amber); }
.tl-date { font-size: 12.5px; font-weight: 650; color: var(--ink); }
.tl-day ul { margin: 2px 0 0; padding: 0; list-style: none; }
.tl-day li { font-size: 13px; padding: 1px 0; display: flex; gap: 8px; align-items: baseline; }
.tl-time { color: var(--ink-2); font-size: 11.5px; font-variant-numeric: tabular-nums; flex: none; width: 36px; }
.tl-day li .t { min-width: 0; }
/* decisions */
.decs { display: grid; grid-template-columns: repeat(auto-fill, minmax(330px, 1fr)); gap: 10px; }
.dec { background: var(--surface); border: 1px solid var(--line); border-left: 3px solid var(--amber); border-radius: 10px;
  padding: 10px 14px 12px; min-width: 0; scroll-margin-top: 104px; }
.dec:target { border-color: var(--amber); }
.dec-h { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 8px; font-size: 12px; }
.dec-h .date { margin-right: auto; }
.dec h4 { margin: 6px 0 4px; font-size: 14.5px; font-weight: 650; line-height: 1.35; }
.exp { color: var(--ink-2); font-size: 12.5px; margin: 0 0 6px; }
.opts { margin: 4px 0 6px; padding: 0; list-style: none; font-size: 13px; }
.opts li { padding: 3px 8px; border: 1px solid var(--line); border-radius: 6px; margin: 3px 0; background: var(--panel); }
div.opts { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin: 8px 0; }
.opts-n { flex-basis: 100%; }
.opt { max-width: 100%; text-align: left; font: inherit; font-size: 13px; color: var(--ink); cursor: pointer;
  padding: 5px 10px; border: 1px solid var(--line-2); border-radius: 6px; background: var(--card); }
.opt:hover { background: var(--hover); border-color: var(--amber-line); }
.opt[aria-pressed="true"] { border-color: var(--amber); background: var(--selected); }
.opt[aria-pressed]::before { content: "☐ "; }
.opt[aria-pressed="true"]::before { content: "☑ "; }
.opt:disabled { opacity: .6; cursor: progress; }
.btn:focus-visible, .opt:focus-visible, .own:focus-visible { outline: 2px solid var(--amber); outline-offset: 1px; }
.btn.later { background: none; border-color: transparent; color: var(--ink-2); text-decoration: underline; text-underline-offset: 3px; }
.btn.later:hover { color: var(--ink); border-color: var(--line-2); }
.dec details { margin: 6px 0; font-size: 12.5px; }
.links { display: flex; flex-wrap: wrap; gap: 4px 14px; margin: 6px 0; font-size: 13px; }
.sum { margin: 6px 0; padding: 6px 10px; max-height: 420px; overflow-y: auto; border: 1px solid var(--line); border-radius: 6px;
  background: var(--panel); overflow-wrap: anywhere; }
.sum ul { margin: 4px 0; padding-left: 18px; }
.sum li { margin: 4px 0; }
.sum p { margin: 4px 0; }
.dec.saved { align-self: start; border-left-color: var(--good); font-size: 13px; }
.dec.saved h4 { margin: 0 0 4px; font-size: 13px; font-weight: 400; color: var(--ink-2); }
.dec.saved .btn { margin-top: 6px; }
.later-g { margin: 12px 0 0; }
.later-g > .decs { margin-top: 8px; }
.later-g .dec { border-left-color: var(--line-3); }
.own { display: block; width: 100%; min-height: 34px; margin: 8px 0 6px; padding: 6px 10px; resize: vertical; font: inherit;
  font-size: 13px; color: var(--ink); background: var(--panel); border: 1px solid var(--line-2); border-radius: 6px; }
.own::placeholder { color: var(--ink-3); }
.dec-err { margin: 6px 0 0; font-size: 12.5px; color: var(--bad); overflow-wrap: anywhere; }
.dec-err:empty { display: none; }
.pend { border: 1px solid rgb(250 178 25 / .5); background: rgb(250 178 25 / .08); border-radius: 8px; padding: 10px 14px;
  margin: 6px 0 10px; font-size: 13px; }
.pend ul { list-style: none; margin: 6px 0 0; padding: 0; }
.pend li { padding: 6px 0; border-top: 1px solid var(--line-2); }
.ans { white-space: pre-line; overflow-wrap: anywhere; }
.rec { font-size: 13px; padding: 6px 10px; border-radius: 6px; background: var(--amber-bg); border: 1px solid var(--amber-line); }
.rec b { display: block; color: var(--amber); font-size: 11.5px; }
.df { margin-top: 8px; font-size: 12px; }
.df .chip.f { max-width: 100%; white-space: normal; overflow-wrap: anywhere; border-radius: 10px; }
/* pipeline */
.gates { display: grid; grid-template-columns: repeat(auto-fill, minmax(320px, 1fr)); gap: 10px; margin-bottom: 6px; }
.gate { border: 1px solid var(--amber-line); border-left: 4px solid var(--amber); background: var(--amber-bg); border-radius: 10px; padding: 10px 14px; }
.gs { font-size: 15px; margin-left: 4px; }
.cmds { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px; }
.lane { margin: 12px 0 0; }
.lane-h { font-size: 13px; font-weight: 650; margin-bottom: 6px; }
.lane-row { display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 8px; }
.st { background: var(--surface); border: 1px solid var(--line); border-radius: 9px; padding: 8px 10px; min-width: 0; }
.st.empty { opacity: .5; }
.st.gate.has { border-color: var(--amber); }
.st.unknown { border-style: dashed; }
.st-h { display: flex; justify-content: space-between; gap: 6px; font-size: 11.5px; color: var(--ink-2); }
.st-h code { font-size: 10px; }
.st-n { font-size: 22px; font-weight: 650; line-height: 1.3; }
.st-docs { list-style: none; margin: 4px 0 0; padding: 0; display: flex; flex-direction: column; gap: 3px; }
.st-docs li { font-size: 11.5px; background: var(--panel); border: 1px solid var(--line); border-radius: 5px; padding: 2px 6px;
  overflow-wrap: anywhere; }
.loading { color: var(--ink-2); }
footer { color: var(--ink-3); font-size: 11.5px; margin-top: 18px; }
.tip { position: fixed; z-index: 50; pointer-events: none; background: var(--card); border: 1px solid var(--line-3);
  border-radius: 8px; padding: 6px 10px; box-shadow: 0 8px 24px rgb(0 0 0 / .45); font-size: 12px; max-width: 320px; }
.tip b { display: block; font-size: 14px; color: var(--ink); font-variant-numeric: tabular-nums; }
.tip span { color: var(--ink-2); }
.tip[hidden] { display: none; }
@media (max-width: 980px) { .grid2 { grid-template-columns: minmax(0, 1fr); } }
@media (max-width: 640px) {
  .top { padding: 8px 16px 2px; }
  .status { margin-left: 0; width: 100%; order: 3; }
  .kpi-v { font-size: 22px; }
  .sec { padding: 12px; border-radius: 10px; }
  .rel-nums { margin-left: 0; width: 100%; }
  .decs, .gates { grid-template-columns: minmax(0, 1fr); }
  .flist { columns: 1; }
}
@media (prefers-reduced-motion: reduce) { html { scroll-behavior: auto; } }
"""

_BODY = r"""
<div class="sticky">
  <header class="top">
    <div class="brand"><span class="logo" aria-hidden="true"></span><h1>Dev-Dashboard</h1><span class="sub" id="title">Music Library Manager</span></div>
    <div class="status" id="status" aria-live="polite">lädt …</div>
    <button type="button" class="btn" id="refresh">Aktualisieren</button>
  </header>
  <nav class="nav" aria-label="Abschnitte">
    <a href="#roadmap">Roadmap</a>
    <a href="#arbeit">Laufende Arbeit <span class="n" id="nav-arbeit"></span></a>
    <a href="#verlauf">Verlauf</a>
    <a href="#wartet">Wartet auf dich <span class="n hot" id="nav-wartet"></span></a>
    <a href="#pipeline">Recherche-Pipeline <span class="n" id="nav-pipeline"></span></a>
  </nav>
</div>
<main id="main">
  <div class="sources" id="sources"></div>
  <div class="kpis" id="kpis"></div>

  <section class="sec" id="roadmap">
    <div class="sec-h"><h2>Roadmap</h2><span class="sec-sub">Fortschritt pro Version, gerechnet wie <code>feature_map.py --roadmap</code></span></div>
    <div id="roadmap-body"><p class="loading">lädt …</p></div>
  </section>

  <section class="sec" id="arbeit">
    <div class="sec-h"><h2>Laufende Arbeit</h2><span class="sec-sub">PRs, Branches, Worktrees und Agent-Läufe</span></div>
    <h3 class="sub" id="prs">Offene Pull Requests <span class="n" id="prs-n"></span></h3>
    <div id="prs-body"><p class="loading">lädt …</p></div>
    <h3 class="sub" id="sites">Branches &amp; Worktrees <span class="sec-sub">aktiv, nicht in main</span> <span class="n" id="sites-n"></span></h3>
    <div id="sites-body"><p class="loading">lädt …</p></div>
    <h3 class="sub" id="laeufe">Orchestrierungs-Läufe <span class="sec-sub" id="runs-sub"></span></h3>
    <div id="runs-body"><p class="loading">lädt …</p></div>
  </section>

  <section class="sec" id="verlauf">
    <div class="sec-h"><h2>Verlauf</h2><span class="sec-sub">was gelandet ist</span></div>
    <div class="grid2">
      <div>
        <h3 class="sub">Commits pro Tag auf <span id="commits-ref">main</span> <span class="sec-sub">letzte 30 Tage, ohne Merges</span></h3>
        <div id="commits-body"><p class="loading">lädt …</p></div>
        <h3 class="sub">Getestete Features über die Zeit <span class="sec-sub">aus den <code>tested</code>-Daten der Registry</span></h3>
        <div id="tested-body"><p class="loading">lädt …</p></div>
      </div>
      <div>
        <h3 class="sub">Gemergte PRs <span class="sec-sub">neueste zuerst</span> <span class="n" id="merged-n"></span></h3>
        <div id="merged-body"><p class="loading">lädt …</p></div>
      </div>
    </div>
  </section>

  <section class="sec" id="wartet">
    <div class="sec-h"><h2>Wartet auf dich</h2><span class="sec-sub" id="wartet-sub"></span> <span class="n hot" id="wartet-n"></span></div>
    <div id="wartet-body"><p class="loading">lädt …</p></div>
  </section>

  <section class="sec" id="pipeline">
    <div class="sec-h"><h2>Recherche-Pipeline</h2><span class="sec-sub"><code>docs/research/</code> nach Zustand, Pläne vor der Freigabe zuerst</span></div>
    <div id="pipeline-body"><p class="loading">lädt …</p></div>
  </section>

  <footer>Lokal: <code>python scripts/dev_dashboard.py</code> · nur 127.0.0.1 · liest Registry, git, gh und Workflow-Journale, schreibt den feature_map-Cache im git-Verzeichnis und deine Antworten in <code>docs/features/_decisions.toml</code>, nie einen Commit.</footer>
</main>
<div class="tip" id="tip" role="tooltip" hidden></div>
"""

_JS = r"""
(() => {
"use strict";
const POLL_MS = __POLL_MS__;
const $ = (id) => document.getElementById(id);
let STATIC = null;
try { STATIC = JSON.parse($("initial-state").textContent || "null"); } catch (e) { STATIC = null; }

const PH = { idee: "--ph-idee", geplant: "--ph-geplant", angefangen: "--ph-angefangen", fertig: "--ph-fertig",
  testen: "--ph-testen", getestet: "--ph-getestet", verworfen: "--ph-verworfen" };
const phColor = (p) => `var(${PH[p] || "--ink-3"})`;
const SEG = [
  ["getestet", "Getestet", "var(--seg-getestet)"],
  ["main", "Auf main, Test offen", "var(--seg-main)"],
  ["branch", "Auf Branch", "var(--seg-branch)"],
  ["offen", "Nicht gebaut", "var(--seg-offen)"],
];
const RUN_STATE = { running: ["run", "läuft"], idle: ["warn", "still"], done: ["good", "fertig"],
  aborted: ["bad", "abgebrochen"], failed: ["bad", "fehlgeschlagen"], stale: ["muted", "verwaist"] };
const TASK_STATE = { running: ["run", "läuft"], idle: ["warn", "still"], done: ["good", "fertig"],
  aborted: ["muted", "abgebrochen"], failed: ["bad", "fehlgeschlagen"], stale: ["muted", "verwaist"] };
const CI_ICON = { pass: "✓", fail: "✗", pending: "●", skip: "\u2013", unknown: "?" };
const CI_WORD = { pass: "grün", fail: "rot", pending: "läuft", skip: "übersprungen", unknown: "unbekannt" };
const SEV_ORDER = ["blocker", "critical", "major", "high", "medium", "minor", "low", "nit", "ohne"];
const MERGE = { MERGEABLE: ["good", "✓ mergebar"], CONFLICTING: ["bad", "✗ Konflikt"], UNKNOWN: ["muted", "? unbekannt"] };
const MSTATE = { BEHIND: "hinter main", BLOCKED: "blockiert", UNSTABLE: "Checks nicht grün", DRAFT: "Entwurf" };
const REVIEW = { APPROVED: ["good", "✓ freigegeben"], CHANGES_REQUESTED: ["bad", "Änderungen gewünscht"],
  REVIEW_REQUIRED: ["warn", "Review nötig"] };
const DM = { day: "2-digit", month: "2-digit" };
const WDM = { weekday: "short", day: "2-digit", month: "2-digit" };

const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const n = (v) => Number(v || 0).toLocaleString("de-DE");
const pct = (a, b) => (b ? Math.round((100 * a) / b) : 0);
const ghUrl = (u) => (/^https:\/\/(github\.com|sutobehd\.github\.io)\//.test(u || "") ? u : "");
const s1 = (count, one, many) => (count === 1 ? one : many);
function day(s) { const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(s || ""); return m ? new Date(+m[1], +m[2] - 1, +m[3]) : null; }
function fmtDay(s, o) { const d = day(s); return d ? d.toLocaleDateString("de-DE", o || { day: "2-digit", month: "2-digit", year: "numeric" }) : ""; }
function ago(sec) {
  if (sec == null) return "\u2013";
  if (sec < 60) return `vor ${Math.max(0, Math.round(sec))} s`;
  const m = sec / 60;
  if (m < 60) return `vor ${Math.round(m)} min`;
  const h = m / 60;
  if (h < 36) return `vor ${Math.round(h)} h`;
  return `vor ${Math.round(h / 24)} Tagen`;
}
const link = (url, html) => { const u = ghUrl(url); return u ? `<a href="${esc(u)}" target="_blank" rel="noopener noreferrer">${html}</a>` : html; };
const chip = (html, cls = "", title = "") => `<span class="chip ${cls}"${title ? ` title="${esc(title)}"` : ""}>${html}</span>`;
const dot = (color) => `<i class="dot" style="background:${color}"></i>`;
const note = (html, cls = "") => `<p class="note ${cls}">${html}</p>`;
const tipAttr = (value, label) => `data-tip="${esc(value)}|${esc(label)}"`;

let S = null;
const srcOf = (id) => ((S && S.sources) || []).find((x) => x.id === id) || {};
function srcNote(id, what) {
  const x = srcOf(id);
  if (!x.error) return "";
  const stale = x.age_s != null ? ` \u2013 angezeigt wird der Stand von ${esc(ago(x.age_s))}` : "";
  return note(`<b>${esc(what)} nicht verfügbar:</b> ${esc(x.error)}${stale}`, "bad");
}
function prLink(num) {
  const p = ((S && S.prs) || []).find((x) => x.number === num);
  return p ? link(p.url, `#${n(num)}`) : `#${n(num)}`;
}

/* ── render bookkeeping: unchanged sections stay untouched, opened <details> stay open ── */
const lastHtml = {};
const opened = new Map();
document.addEventListener("toggle", (e) => {
  const d = e.target;
  if (d && d.dataset && d.dataset.key) opened.set(d.dataset.key, d.open);
}, true);
function put(id, html) {
  const el = $(id);
  if (!el || lastHtml[id] === html) return false;
  lastHtml[id] = html;
  el.innerHTML = html;
  el.querySelectorAll("details[data-key]").forEach((d) => {
    if (opened.has(d.dataset.key)) d.open = opened.get(d.dataset.key);
  });
  return true;
}
const setText = (id, text) => { const el = $(id); if (el && el.textContent !== String(text)) el.textContent = text; };

/* ── header ── */
function sourcesHTML(s) {
  const co = s.repo && s.repo.checkout
    ? `<span class="src" title="Registry, Research-Docs und Entscheidungen kommen aus diesem Checkout">Checkout <code>${esc(s.repo.checkout)}</code></span>`
    : "";
  return co + s.sources.map((x) => {
    const bad = !!x.error;
    const t = bad ? `${x.label}: ${x.error}` : `${x.label}: geholt ${ago(x.age_s)}, ${x.ms} ms, Cache ${x.ttl_s} s`;
    return `<span class="src${bad ? " bad" : ""}" title="${esc(t)}">${dot(bad ? "var(--bad)" : "var(--good)")}${esc(x.label)} ${bad ? "Fehler" : `<span class="muted">${esc(ago(x.age_s))}</span>`}</span>`;
  }).join("");
}
const kpi = (href, label, value, sub, cls = "") =>
  `<a class="kpi ${cls}" href="${href}"><span class="kpi-l">${esc(label)}</span><span class="kpi-v">${value}</span><span class="kpi-s">${sub}</span></a>`;
const waiting = (k) => (k.decisions_open || 0) + (k.gates_unasked || 0);
function kpisHTML(s) {
  const k = s.kpis || {};
  const out = [];
  if (k.release) {
    out.push(kpi("#roadmap", "Aktuelle Version", `${n(k.release.tested)}<small>/${n(k.release.total)} getestet</small>`,
      `${esc(k.release.label)} · ${esc(k.release.state_label)}`));
  }
  const f = k.features || {};
  out.push(kpi("#roadmap", "Features getestet", `${n(f.getestet)}<small>/${n(f.total)}</small>`,
    `${n(f.testen)} warten auf Test · ${n(f.fertig)} fertig, Test offen`));
  const p = k.prs || {};
  out.push(kpi("#prs", "Offene PRs", n(p.open), `${n(p.ci_fail)} CI rot · ${n(p.ci_pending)} CI läuft · ${n(p.conflicts)} Konflikt`));
  const a = k.agents || {};
  out.push(kpi("#laeufe", "Agents laufen", n(a.running), `${n(a.runs_running)} von ${n(a.runs)} ${s1(a.runs, "Lauf", "Läufen")} aktiv`));
  const wait = waiting(k);
  out.push(kpi("#wartet", "Wartet auf dich", n(wait),
    `${n(k.decisions_open)} ${s1(k.decisions_open, "Frage", "Fragen")}${k.gates_unasked ? ` · ${n(k.gates_unasked)} ${s1(k.gates_unasked, "Plan", "Pläne")} ohne Frage` : ""}${k.decisions_later ? ` · ${n(k.decisions_later)} zurückgestellt` : ""}${k.decisions_pending ? ` · <span class="warn-t">${n(k.decisions_pending)} noch nicht abgeholt</span>` : ""}`,
    wait ? "hot" : ""));
  return out.join("");
}

/* ── roadmap ── */
function segbar(r) {
  const parts = SEG.filter(([k]) => r.bar[k] > 0).map(([k, label, color]) => {
    const v = r.bar[k];
    return `<span class="seg" style="flex-grow:${v};background:${color}" tabindex="0" role="img" aria-label="${esc(`${label}: ${v} von ${r.total}`)}" ${tipAttr(`${n(v)} von ${n(r.total)} (${pct(v, r.total)} %)`, label)}></span>`;
  });
  return `<div class="segbar">${parts.join("")}</div>`;
}
function featureItem(f, withPhase) {
  const bits = [withPhase === true ? `<span title="${esc(f.phase_label)}">${dot(phColor(f.phase))}</span><span class="fname">${esc(f.name)}</span>` : `<span class="fname">${esc(f.name)}</span>`, `<code>${esc(f.id)}</code>`];
  if (f.status === "unmerged") bits.push(chip(f.pr ? prLink(f.pr) : esc(f.branch || "Branch"), "br", "Code liegt auf einem Branch"));
  else if (f.status === "partial") bits.push(chip("Teilweise", "muted", "auf main, mit Lücken"));
  if (f.phase === "getestet" && f.tested) bits.push(`<span class="date">${esc(f.tested)}</span>`);
  const todo = f.todo && f.todo.length ? `<ul class="todo">${f.todo.map((t) => `<li>${esc(t)}</li>`).join("")}</ul>` : "";
  const part = f.open && f.user_part ? `<span class="upart">${f.who === "user" ? "Nur du" : "Du"}: ${esc(f.user_part)}</span>` : "";
  return `<li>${bits.join(" ")}${part}${todo}</li>`;
}
const WHO_TITLE = { claude: "Claude erledigt das ohne dich", together: "Claude baut, ein Schritt kommt von dir", user: "kann niemand außer dir" };
function whoHTML(r) {
  const open = r.who.reduce((a, w) => a + w.n, 0);
  if (!open) return "";
  const own = new Set(r.features.map((f) => f.id));
  const asks = ((S.decisions || {}).open || []).filter((d) => own.has(d.feature)).length;
  return `<div class="who"><span class="muted">${n(open)} offen:</span>${r.who.map((w) => chip(`<b>${n(w.n)}</b> ${esc(w.label)}`, w.n ? `who-${esc(w.id)}` : "muted", WHO_TITLE[w.id])).join("")}${asks ? `<a class="warn-t" href="#wartet">${n(asks)} ${s1(asks, "Entscheidung wartet", "Entscheidungen warten")} auf dich</a>` : ""}</div>`;
}
function whoList(r) {
  const block = (head, fs) => `<div class="fgroup"><div class="fgh">${head} <span class="n">${n(fs.length)}</span></div><ul class="flist">${fs.map((f) => featureItem(f, true)).join("")}</ul></div>`;
  const parts = r.who.filter((w) => w.n).map((w) => block(chip(esc(w.label), `who-${esc(w.id)}`, WHO_TITLE[w.id]), r.features.filter((f) => f.open && f.who === w.id)));
  const done = r.features.filter((f) => !f.open);
  return parts.join("") + (done.length ? `<details data-key="done-${esc(r.id)}"><summary>${done.every((f) => f.phase === "getestet") ? "Getestet" : "Getestet oder verworfen"} (${n(done.length)})</summary>${featureList(done)}</details>` : "");
}
function featureList(list) {
  const groups = [];
  const idx = {};
  for (const f of list) {
    if (!(f.phase in idx)) { idx[f.phase] = groups.length; groups.push([f.phase, f.phase_label, []]); }
    groups[idx[f.phase]][2].push(f);
  }
  return groups.map(([ph, label, fs]) => `<div class="fgroup"><div class="fgh">${dot(phColor(ph))}${esc(label)} <span class="n">${n(fs.length)}</span></div><ul class="flist">${fs.map((f) => featureItem(f)).join("")}</ul></div>`).join("");
}
function releaseHTML(r) {
  const later = r.stage === "later";
  const head = [`<h3>${esc(r.label)}</h3>`];
  if (r.current) head.push(chip("aktuell", "cur", "erste Version, die noch nicht erreicht ist"));
  if (!later) head.push(chip(esc(r.state_label), `rs-${esc(r.state)}`, r.state_hint));
  head.push(`<span class="rel-nums">${later ? `${n(r.total)} Features` : `<b>${n(r.tested)}</b>/${n(r.total)} getestet`}</span>`);
  const pcs = r.phases.map((p) => `<span class="pc">${dot(phColor(p.id))}${n(p.n)} ${esc(p.label)}</span>`).join("");
  const branch = r.on_branch ? `<span class="pc muted">${n(r.on_branch)} noch auf Branch</span>` : "";
  let need = "";
  if (!later && r.state === "offen") {
    const bits = r.by_branch.map((b) => `${esc(b.key)} mergen (${n(b.features.length)})`);
    if (r.unbuilt.length) bits.push(`bauen: ${r.unbuilt.map((x) => `<code>${esc(x)}</code>`).join(", ")}`);
    if (bits.length) need = `<p class="need"><b>Bis testbar:</b> ${bits.join("; ")}</p>`;
  }
  const body = r.total
    ? `<details class="feats" data-key="rel-${esc(r.id)}"><summary>Features anzeigen (${n(r.total)}) \u2013 wer dran ist, mit offenen Punkten</summary>${whoList(r)}</details>`
    : `<p class="hint">Meilenstein ohne eigene Features: erreicht, wenn alle Versionen davor erreicht sind.</p>`;
  return `<article class="rel${r.current ? " is-cur" : ""}"><div class="rel-head">${head.join("")}</div>${r.total ? segbar(r) : ""}${r.goal ? `<p class="goal">${esc(r.goal)}</p>` : ""}${whoHTML(r)}<div class="pcs">${pcs}${branch}</div>${need}${body}</article>`;
}
function roadmapHTML(s) {
  const r = s.roadmap;
  if (!r) return srcNote("registry", "Registry") || note("Keine Registry-Daten.");
  const legend = `<div class="legend">${SEG.map(([, l, c]) => `<span><i class="sw" style="background:${c}"></i>${esc(l)}</span>`).join("")}</div>`;
  const extra = [];
  if (r.unplanned.length) extra.push(`<details class="feats" data-key="rel-unplanned"><summary>Ungeplant (${n(r.unplanned.length)}) \u2013 keiner Version zugeordnet</summary>${featureList(r.unplanned)}</details>`);
  if (r.unversioned.count) extra.push(`<p class="hint">Nicht versioniert (Werkzeuge): ${esc(r.unversioned.areas.join(", "))} \u2013 ${n(r.unversioned.count)} Features</p>`);
  const errs = (s.registry_errors || []).length ? note(`<b>Registry-Fehler:</b> ${esc(s.registry_errors.join(" · "))} \u2013 <code>python scripts/feature_map.py --check</code>`, "bad") : "";
  return srcNote("registry", "Registry") + errs + legend + r.releases.map(releaseHTML).join("") + extra.join("");
}

/* ── laufende Arbeit ── */
function ciHTML(p) {
  if (!p.checks.length) return `<span class="muted">keine Checks</span>`;
  return p.checks.map((j) => `<span class="ci ci-${esc(j.state)}" title="${esc(`${j.full}: ${CI_WORD[j.state] || j.state}`)}"><b>${CI_ICON[j.state] || "?"}</b>${esc(j.name)}</span>`).join("");
}
function mergeHTML(p) {
  const [tone, label] = MERGE[p.mergeable] || ["muted", p.mergeable.toLowerCase()];
  const extra = MSTATE[p.merge_state] ? `<span class="sub-t">${esc(MSTATE[p.merge_state])}</span>` : "";
  return chip(esc(label), tone) + extra;
}
function reviewHTML(p) {
  const r = REVIEW[p.review];
  return r ? chip(esc(r[1]), r[0]) : `<span class="muted">kein Review</span>`;
}
function verdictTone(v) {
  v = String(v || "").toLowerCase();
  if (/^(approve|ok|getestet|pass|unchanged)/.test(v)) return "good";
  if (/^(changes|nicht ok|fail|testen)/.test(v)) return "warn";
  return "muted";
}
function sevText(by) {
  if (!by) return "";
  const keys = SEV_ORDER.filter((k) => by[k]).concat(Object.keys(by).filter((k) => !SEV_ORDER.includes(k) && by[k]));
  return keys.map((k) => `${by[k]} ${k}`).join(", ");
}
function agentHTML(p) {
  const rs = p.agent_reviews || [];
  if (!rs.length) return `<span class="muted">\u2013</span>`;
  return rs.map((r) => {
    const iss = sevText(r.issues);
    return chip(`${esc(r.label.split(":")[0])}: <b>${esc(r.verdict)}</b>${iss ? ` · ${esc(iss)}` : ""}`, verdictTone(r.verdict), `${r.run} · ${r.label}`);
  }).join("");
}
function prsHTML(s) {
  setText("prs-n", s.prs.length ? n(s.prs.length) : "");
  const err = srcNote("prs", "GitHub");
  if (!s.prs.length) return err || note("Keine offenen Pull Requests.");
  const rows = s.prs.map((p) => `<tr>
<td class="num">${link(p.url, `#${p.number}`)}</td>
<td class="t">${esc(p.title)}${p.draft ? " " + chip("Entwurf", "muted") : ""}</td>
<td><code class="br" title="${esc(p.branch)}">${esc(p.branch)}</code></td>
<td>${ciHTML(p)}</td>
<td>${mergeHTML(p)}</td>
<td>${reviewHTML(p)}</td>
<td>${agentHTML(p)}</td>
<td class="num">${esc(fmtDay(String(p.updated).slice(0, 10), DM))}</td></tr>`).join("");
  return `${err}<div class="scroll"><table class="tbl"><thead><tr><th class="num">PR</th><th>Titel</th><th>Branch</th><th>CI pro Job</th><th>Mergebar</th><th>Review</th><th>Agent-Review</th><th class="num">Aktualisiert</th></tr></thead><tbody>${rows}</tbody></table></div>`;
}
function siteTable(rows) {
  const tr = rows.map((x) => {
    const wt = x.current ? "dieser Checkout" : (x.worktree ? x.worktree.split("/").pop() : "\u2013");
    const unp = x.unpushed < 0 ? `<span class="warn-t">nie gepusht</span>` : (x.unpushed ? n(x.unpushed) : "\u2013");
    const feats = x.features.slice(0, 5).map((f) => chip(`${dot(phColor(f.phase))}${esc(f.name)}`, "f", `${f.id} · ${f.files} ${s1(f.files, "Datei", "Dateien")}`)).join("")
      + (x.features.length > 5 ? `<span class="muted">+${n(x.features.length - 5)}</span>` : "");
    const kind = x.kind === "detached" ? " " + chip("detached", "warn", "kein Branch - Commits nur über den Worktree erreichbar") : "";
    return `<tr><td><code class="br" title="${esc(x.name)}">${esc(x.name)}</code>${kind}</td><td class="num">${x.pr ? prLink(x.pr) : "\u2013"}</td><td><span class="wt" title="${esc(x.worktree)}">${esc(wt)}</span></td><td class="num">${esc(fmtDay(x.last, DM)) || "\u2013"}</td><td class="num">${n(x.own)}</td><td class="num">${x.dirty ? n(x.dirty) : "\u2013"}</td><td class="num">${unp}</td><td>${feats || `<span class="muted">keine kartierten Features</span>`}</td></tr>`;
  }).join("");
  return `<div class="scroll"><table class="tbl"><thead><tr><th>Branch / Baustelle</th><th class="num">PR</th><th>Worktree</th><th class="num">Letzter Commit</th><th class="num">Eigene Commits</th><th class="num">Uncommitted</th><th class="num">Ungepusht</th><th>Features</th></tr></thead><tbody>${tr}</tbody></table></div>`;
}
function sitesHTML(s) {
  const st = s.sites;
  const err = srcNote("sites", "Branches/Worktrees");
  if (!st) return err || note("Noch keine Daten.");
  const live = st.sites.filter((x) => !x.stale);
  const stale = st.sites.filter((x) => x.stale && !x.parked);
  const parked = st.sites.filter((x) => x.parked);
  setText("sites-n", live.length ? n(live.length) : "");
  const ov = st.overlaps.length
    ? `<div class="warnbox"><b>Überschneidungen</b> \u2013 Feature von 2 oder mehr aktiven Baustellen berührt:<ul>${st.overlaps.map((o) => `<li>${esc(o.name)} <code>${esc(o.feature)}</code>: ${o.sites.map((x) => `<code>${esc(x)}</code>`).join(" + ")}</li>`).join("")}</ul></div>`
    : "";
  const more = [];
  if (stale.length) more.push(`<details data-key="sites-stale"><summary>Liegengeblieben \u2013 älter als ${n(st.stale_days)} Tage (${n(stale.length)})</summary>${siteTable(stale)}</details>`);
  if (parked.length) more.push(`<details data-key="sites-parked"><summary>Geparkt / Backups (${n(parked.length)})</summary>${siteTable(parked)}</details>`);
  return err + ov + (live.length ? siteTable(live) : note("Keine aktiven Baustellen.")) + more.join("");
}
function resultHTML(r) {
  if (!r || !Object.keys(r).length) return `<span class="muted">\u2013</span>`;
  const bits = [];
  if (r.pr_url) bits.push(link(r.pr_url, `PR #${n(r.pr)}`));
  if (r.verdict) bits.push(chip(`<b>${esc(r.verdict)}</b>`, verdictTone(r.verdict), r.verdict_full || r.verdict_key || ""));
  if (r.issues) bits.push(`<span class="iss">${r.issues.total ? esc(`${r.issues.total} ${s1(r.issues.total, "Issue", "Issues")}: ${sevText(r.issues.by_severity)}`) : "0 Issues"}</span>`);
  if (r.features && r.features.length) bits.push(r.features.map((f) => chip(`${esc(f.id)}: <b>${esc(f.verdict)}</b>`, verdictTone(f.verdict))).join(""));
  if (r.needs_user) bits.push(`<span class="warn-t">${n(r.needs_user)} für dich</span>`);
  if (r.text) bits.push(`<span class="muted">${esc(r.text)}</span>`);
  if (r.keys) bits.push(`<span class="muted">${esc(r.keys.join(", "))}</span>`);
  return bits.join(" ");
}
function taskRow(t) {
  const [tone, label] = TASK_STATE[t.state] || ["muted", t.state];
  const att = t.attempts > 1 ? " " + chip(`${n(t.attempts)}. Versuch`, "muted", "neu gestartet \u2013 frühere Versuche ohne Ergebnis") : "";
  const why = t.state === "idle" ? "gestartet, aber kein Ergebnis und seit über 15 min keine Aktivität" : (t.state === "stale" ? "Lauf ohne Abschluss und lange ohne Aktivität" : "");
  return `<tr><td><code>${esc(t.label)}</code>${att}</td><td>${esc(t.phase)}</td><td>${chip(esc(label), tone, why)}</td><td class="num">${esc(ago(t.idle_s))}</td><td>${resultHTML(t.result)}</td></tr>`;
}
function runHTML(r) {
  const [tone, label] = RUN_STATE[r.status] || ["muted", r.status];
  const c = r.counts;
  const restarts = c.attempts - c.tasks;
  const cnt = [
    `${n(c.tasks)} ${s1(c.tasks, "Agent", "Agents")} gestartet`,
    c.done ? `${n(c.done)} fertig` : "",
    c.running ? `${n(c.running)} ${s1(c.running, "läuft", "laufen")}` : "",
    c.idle ? `${n(c.idle)} still` : "",
    c.failed ? `${n(c.failed)} fehlgeschlagen` : "",
    c.aborted ? `${n(c.aborted)} abgebrochen` : "",
    c.stale ? `${n(c.stale)} ohne Ergebnis` : "",
    restarts > 0 ? `${n(restarts)} ${s1(restarts, "Neustart", "Neustarts")}` : "",
  ].filter(Boolean).join(" · ");
  const iss = sevText(r.issues);
  const phases = r.phases.map((p) => `<span class="phase${p.running ? " on" : ""}${p.total && p.done === p.total ? " ok" : ""}">${esc(p.title)} <span class="n">${n(p.done)}/${n(p.total)}</span></span>`).join(`<span class="arrow" aria-hidden="true">\u203a</span>`);
  const tokens = r.snapshot && r.snapshot.tokens ? ` · ${n(Math.round(r.snapshot.tokens / 1000))}k Tokens` : "";
  const open = r.status === "running" || r.status === "idle";
  const prs = r.prs.length ? ` · ${r.prs.map((u) => link(u, `PR #${esc(u.split("/").pop())}`)).join(", ")}` : "";
  return `<details class="run" data-key="run-${esc(r.id)}"${open ? " open" : ""}>
<summary><span class="badge ${tone}">${esc(label)}</span><b class="rn">${esc(r.name)}</b><code>${esc(r.id)}</code><span class="muted">${esc(cnt)}${iss ? ` · Issues: ${esc(iss)}` : ""} · zuletzt aktiv ${esc(ago(r.idle_s))}${tokens}</span>${prs}</summary>
${r.description ? `<p class="goal">${esc(r.description)}</p>` : ""}
${r.session_title ? `<p class="hint">Sitzung: ${esc(r.session_title)} <code>${esc(r.session.slice(0, 8))}</code></p>` : ""}
${phases ? `<div class="phases">${phases}</div>` : ""}
<div class="scroll"><table class="tbl"><thead><tr><th>Agent</th><th>Phase</th><th>Status</th><th class="num">Zuletzt aktiv</th><th>Ergebnis</th></tr></thead><tbody>${r.tasks.map(taskRow).join("")}</tbody></table></div>
</details>`;
}
function runsHTML(s) {
  setText("runs-sub", `Workflow-Journale, aktiv in den letzten ${n(s.run_days)} Tagen`);
  const err = srcNote("runs", "Workflow-Journale");
  if (!s.runs.length) return err || note(`Keine Orchestrierungs-Läufe mit Aktivität in den letzten ${n(s.run_days)} Tagen.`);
  return err + s.runs.map(runHTML).join("");
}

/* ── Verlauf ── */
function niceMax(v) {
  if (v <= 5) return 5;
  const p = Math.pow(10, Math.floor(Math.log10(v)));
  for (const m of [1, 2, 2.5, 5, 10]) if (m * p >= v) return m * p;
  return 10 * p;
}
function colPath(x, yt, w, yb, r) {
  r = Math.max(0, Math.min(r, w / 2, yb - yt));
  return `M${x},${yb}V${yt + r}A${r},${r} 0 0 1 ${x + r},${yt}H${x + w - r}A${r},${r} 0 0 1 ${x + w},${yt + r}V${yb}Z`;
}
function tableView(key, head, rows) {
  return `<details class="tv" data-key="tv-${key}"><summary>Als Tabelle</summary><div class="scroll"><table class="tbl small"><thead><tr>${head.map((h, i) => `<th${i ? ' class="num"' : ""}>${esc(h)}</th>`).join("")}</tr></thead><tbody>${rows.map((r) => `<tr>${r.map((v, i) => `<td${i ? ' class="num"' : ""}>${esc(v)}</td>`).join("")}</tr>`).join("")}</tbody></table></div></details>`;
}
const fx = (v) => Math.round(v * 10) / 10;
function commitsChart(c, W) {
  if (!c || !c.days) return srcNote("commits", "git") || note("Keine git-Daten.");
  const H = 170, L = 34, R = 10, T = 22, B = 26;
  const pw = W - L - R, ph = H - T - B, cnt = c.days.length;
  const max = Math.max(0, ...c.days.map((d) => d.commits));
  const top = niceMax(Math.max(1, max));
  const y = (v) => fx(T + ph - (v / top) * ph);
  const band = pw / cnt;
  const bw = Math.max(2, Math.min(24, band - 2));
  let grid = "";
  for (const v of [0, top / 2, top]) {
    grid += `<line class="${v ? "grid" : "axis"}" x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}"/><text class="tick" x="${L - 6}" y="${y(v) + 4}" text-anchor="end">${n(v)}</text>`;
  }
  let cols = "", labels = "", maxDone = false;
  const firstWeekly = (cnt - 1) % 7; // weekly ticks count back from today; day 0 only if apart
  c.days.forEach((d, i) => {
    const x0 = fx(L + i * band), x = fx(L + i * band + (band - bw) / 2);
    const lab = `${fmtDay(d.date, WDM)}${d.merges ? ` · ${n(d.merges)} PR-${s1(d.merges, "Merge", "Merges")}` : ""}`;
    const bar = d.commits > 0 ? `<path class="bar" d="${colPath(x, y(d.commits), fx(bw), y(0), 4)}"/>` : "";
    cols += `<g class="col" tabindex="0" ${tipAttr(`${n(d.commits)} ${s1(d.commits, "Commit", "Commits")}`, lab)}><rect class="hit" x="${x0}" y="${T}" width="${fx(band)}" height="${ph}"/>${bar}</g>`;
    if (max > 0 && d.commits === max && !maxDone) {
      maxDone = true;
      labels += `<text class="val" x="${fx(x + bw / 2)}" y="${y(d.commits) - 6}" text-anchor="middle">${n(max)}</text>`;
    }
    if ((cnt - 1 - i) % 7 === 0 || (i === 0 && firstWeekly >= 4)) {
      labels += `<text class="tick" x="${fx(x0 + band / 2)}" y="${H - 8}" text-anchor="middle">${esc(fmtDay(d.date, DM))}</text>`;
    }
  });
  const svg = `<svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(`Commits pro Tag auf ${c.ref}: ${c.total} in ${cnt} Tagen`)}">${grid}${cols}${labels}</svg>`;
  const rows = c.days.slice().reverse().map((d) => [fmtDay(d.date, WDM), n(d.commits), n(d.merges)]);
  return `<figure class="chart">${svg}<figcaption><b>${n(c.total)}</b> Commits und <b>${n(c.merges)}</b> PR-Merges in ${n(cnt)} Tagen · <code>${esc(c.ref)}</code> @ <code>${esc(c.head)}</code></figcaption>${tableView("commits", ["Tag", "Commits", "PR-Merges"], rows)}</figure>`;
}
function testedChart(t, W) {
  if (!t) return srcNote("registry", "Registry") || note("Keine Registry-Daten.");
  if (!t.points.length) return note("Noch kein Feature mit Test-Datum.");
  const H = 190, L = 34, R = 46, T = 18, B = 26;
  const pw = W - L - R, ph = H - T - B;
  const pts = t.points;
  const t0 = day(pts[0].date).getTime();
  const t1 = Math.max(day(t.today).getTime(), day(pts[pts.length - 1].date).getTime());
  const span = Math.max(86400000, t1 - t0);
  const x = (iso) => fx(L + ((day(iso).getTime() - t0) / span) * pw);
  const last = pts[pts.length - 1].total;
  const top = niceMax(Math.max(1, last));
  const y = (v) => fx(T + ph - (v / top) * ph);
  const xs = pts.map((p) => x(p.date));
  const xEnd = fx(L + pw);
  let d = `M${xs[0]},${y(0)}`;
  pts.forEach((p, i) => { d += `V${y(p.total)}H${i + 1 < xs.length ? xs[i + 1] : xEnd}`; });
  let grid = "";
  for (const v of [0, top / 2, top]) {
    grid += `<line class="${v ? "grid" : "axis"}" x1="${L}" x2="${L + pw}" y1="${y(v)}" y2="${y(v)}"/><text class="tick" x="${L - 6}" y="${y(v) + 4}" text-anchor="end">${n(v)}</text>`;
  }
  let ticks = "";
  const first = new Date(t0);
  const months = [];
  for (let m = new Date(first.getFullYear(), first.getMonth() + 1, 1); m.getTime() <= t1; m = new Date(m.getFullYear(), m.getMonth() + 1, 1)) months.push(m);
  const every = Math.max(1, Math.ceil(months.length / Math.max(1, Math.floor(pw / 56))));
  months.forEach((m, i) => {
    if (i % every) return;
    const mx = fx(L + ((m.getTime() - t0) / span) * pw);
    ticks += `<line class="grid" x1="${mx}" x2="${mx}" y1="${y(0)}" y2="${y(0) + 4}"/><text class="tick" x="${mx}" y="${H - 8}" text-anchor="middle">${esc(m.toLocaleDateString("de-DE", { month: "short", year: "2-digit" }))}</text>`;
  });
  let hits = "";
  pts.forEach((p, i) => {
    const a = i ? (xs[i - 1] + xs[i]) / 2 : L;
    const b = i + 1 < xs.length ? (xs[i] + xs[i + 1]) / 2 : xEnd;
    hits += `<rect class="hit" x="${fx(a)}" y="${T}" width="${fx(Math.max(1, b - a))}" height="${ph}" tabindex="0" data-xh="xh-tested" data-x="${xs[i]}" ${tipAttr(`${n(p.total)} getestet`, `+${n(p.added)} am ${fmtDay(p.date)}`)}/>`;
  });
  const svg = `<svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(`Getestete Features kumuliert: ${last}`)}">${grid}${ticks}<path class="area-t" d="${d}V${y(0)}Z"/><path class="line-t" d="${d}"/><line id="xh-tested" class="xhair" x1="0" x2="0" y1="${T}" y2="${y(0)}" style="display:none"/><circle class="end-dot" cx="${xEnd}" cy="${y(last)}" r="4"/><text class="val" x="${xEnd + 8}" y="${y(last) + 4}">${n(last)}</text>${hits}</svg>`;
  const extra = [];
  if (t.month_only) extra.push(`${n(t.month_only)} nur mit Monat (am 1. gezählt)`);
  if (t.undated) extra.push(`${n(t.undated)} ohne Datum`);
  const rows = pts.slice().reverse().map((p) => [fmtDay(p.date), `+${n(p.added)}`, n(p.total)]);
  return `<figure class="chart">${svg}<figcaption><b>${n(t.total)}</b> Features getestet · <b>${n(t.last7)}</b> in den letzten 7 Tagen${extra.length ? ` · ${esc(extra.join(", "))}` : ""}</figcaption>${tableView("tested", ["Datum", "Neu", "Gesamt"], rows)}</figure>`;
}
function mergedHTML(s) {
  setText("merged-n", s.merged.length ? n(s.merged.length) : "");
  const err = srcNote("merged", "GitHub");
  if (!s.merged.length) return err || note("Keine gemergten PRs.");
  const days = [];
  for (const p of s.merged) {
    const lastDay = days[days.length - 1];
    if (lastDay && lastDay[0] === p.date) lastDay[1].push(p); else days.push([p.date, [p]]);
  }
  return err + `<div class="tl">${days.map(([d, ps]) => `<div class="tl-day"><div class="tl-date">${esc(fmtDay(d, WDM) || "ohne Datum")} <span class="n">${n(ps.length)}</span></div><ul>${ps.map((p) => `<li title="${esc(p.branch)}"><span class="tl-time">${esc(p.time)}</span><span>${link(p.url, `#${p.number}`)}</span><span class="t">${esc(p.title)}</span></li>`).join("")}</ul></div>`).join("")}</div>`;
}
const chartWidth = (id) => Math.max(280, Math.min(880, Math.floor(($(id) && $(id).clientWidth) || 600)));
function renderCharts() {
  if (!S) return;
  put("commits-body", commitsChart(S.commits, chartWidth("commits-body")));
  put("tested-body", testedChart(S.tested, chartWidth("tested-body")));
}

/* ── Wartet auf dich ── */
const canAnswer = () => !!(S && S.answer_token);
/* A plan's summary: escaped first, then only bullets (one nested level), **bold** and `code`. */
function mdInline(text) {
  const codes = [];
  return esc(text.replace(/\u0000/g, ""))
    .replace(/`([^`]+)`/g, (_, c) => `\u0000${codes.push(c) - 1}\u0000`)
    .replace(/\*\*(.+?)\*\*/g, "<b>$1</b>")
    .replace(/\u0000(\d+)\u0000/g, (_, i) => `<code>${codes[i]}</code>`);
}
function mdHTML(text) {
  const out = [];  // { p } or { li, sub: [] }
  let last = null, gap = false;
  for (const line of text.split("\n")) {
    if (!line.trim()) { gap = true; continue; }
    const m = /^(\s*)([-*]|\d+\.)\s+(.*)$/.exec(line);
    const top = out[out.length - 1];
    if (m) {
      last = { t: (/\d/.test(m[2]) ? `${m[2]} ` : "") + m[3], sub: [] };
      if (m[1].length > 1 && top && top.sub) top.sub.push(last); else out.push(last);
    } else if (last && (!gap || /^\s/.test(line))) last.t += ` ${line.trim()}`;
    else { last = { t: line.trim() }; out.push(last); }
    gap = false;
  }
  let html = "", list = false;
  for (const x of out) {
    if (!!x.sub !== list) { html += list ? "</ul>" : "<ul>"; list = !list; }
    html += x.sub ? `<li>${mdInline(x.t)}${x.sub.length ? `<ul>${x.sub.map((y) => `<li>${mdInline(y.t)}</li>`).join("")}</ul>` : ""}</li>` : `<p>${mdInline(x.t)}</p>`;
  }
  return html + (list ? "</ul>" : "");
}
function planHTML(x, key) {
  const links = [x.mockup_url && link(x.mockup_url, "Entwurf ansehen"), x.plan_url && link(x.plan_url, "Ganzer Plan")].filter(Boolean).join("");
  return (links ? `<div class="links">${links}</div>` : "")
    + (x.summary ? `<details data-key="plan-${esc(key)}"><summary>Zusammenfassung des Plans</summary><div class="sum">${mdHTML(x.summary)}</div></details>` : "");
}
const optButton = (o, multi) => `<button type="button" class="opt" data-act="${multi ? "toggle" : "pick"}" data-value="${esc(o)}"${multi ? ` aria-pressed="false"` : ""}>${esc(o)}</button>`;
function decCard(x) {
  const multi = x.mehrfach, aside = x.status === "zurueckgestellt";
  let opts = "", form = "";
  if (canAnswer()) {
    const save = multi ? `<button type="button" class="btn" data-act="save">Auswahl speichern</button>` : "";
    const later = aside ? "" : `<button type="button" class="btn later" data-act="later" title="Frage zurückstellen, du kannst sie jederzeit beantworten. Geschriebener Text wird dabei nicht gespeichert">Später</button>`;
    opts = `<div class="opts" role="group" aria-label="${multi ? "Mehrere Antworten möglich" : "Antwort wählen"}">${multi ? `<span class="muted opts-n">Mehrere möglich:</span>` : ""}${x.optionen.map((o) => optButton(o, multi)).join("")}${save}${later}</div>`;
    const hint = multi ? "Wird mit „Auswahl speichern“ mitgespeichert, nicht mit „Später“" : "Wird mit deinem Klick auf eine Antwort mitgespeichert, nicht mit „Später“";
    const own = multi ? "" : `<button type="button" class="btn" data-act="save">Nur diesen Text speichern</button>`;
    form = `<p class="dec-err" role="alert"></p><details data-key="note-${esc(x.id)}"><summary>Etwas dazu schreiben (optional)</summary><textarea class="own" rows="2" maxlength="2000" aria-label="Anmerkung oder eigene Antwort" placeholder="${hint}"></textarea>${own}</details>`;
  } else opts = `<ul class="opts">${x.optionen.map((o) => `<li>${esc(o)}</li>`).join("")}</ul>`;
  const feat = x.feature ? `<div class="df">Feature: ${chip(`${dot(phColor(x.feature_phase))}${esc(x.feature_name || x.feature)}`, "f", x.feature)} <code>${esc(x.feature)}</code></div>` : "";
  const rec = x.empfehlung ? `<div class="rec"><b>Empfehlung</b>${esc(x.empfehlung)}</div>` : "";
  const state = x.gate ? chip("Freigabe", "warn", "Dieser Plan wird erst gebaut, wenn du ihn freigibst") : aside ? chip("zurückgestellt", "muted") : chip("offen", "warn");
  return `<article class="dec" id="frage-${esc(x.id)}" data-dec="${esc(x.id)}"><div class="dec-h">${state}<span class="date">${esc(fmtDay(x.datum) || x.datum)}</span><code>${esc(x.id)}</code></div><h4>${esc(x.frage)}</h4>${x.erklaerung ? `<p class="exp">${esc(x.erklaerung)}</p>` : ""}${x.gate ? planHTML(x, x.id) : ""}${rec}${opts}${form}${feat}</article>`;
}
const unaskedCard = (g) => `<article class="dec"><div class="dec-h">${chip("Freigabe", "warn")}<code>${esc(g.slug)}</code></div><h4>Plan wartet auf deine Freigabe: ${esc(g.name || g.slug)}</h4><p class="exp">Die Frage zum Anklicken fehlt noch. Claude muss sie erst nachtragen.</p>${planHTML(g, `gate-${g.slug}`)}</article>`;
const undoButton = (x) => (x.undo && canAnswer() ? `<button type="button" class="btn" data-act="undo">Zurücknehmen</button><p class="dec-err" role="alert"></p>` : "");
/* What is left of a card after the click, at the same place. A question set aside has its card in
   the group below, and that one keeps the id for links. */
function savedRow(x) {
  const later = x.status === "zurueckgestellt";
  const what = later ? "<div>Auf später gelegt. Die Frage steht jetzt unten bei „Zurückgestellt“.</div>"
    : `<div class="ans">Gespeichert: <b>${esc(x.antwort)}</b></div><div class="muted">Claude übernimmt das in der nächsten Sitzung.</div>`;
  return `<article class="dec saved"${later ? "" : ` id="frage-${esc(x.id)}"`} data-dec="${esc(x.id)}"><h4>${esc(x.frage)}</h4>${what}${undoButton(x)}</article>`;
}
function pendingHTML(d) {
  if (!d.head_known) return note("Ob Claude deine Antworten schon abgeholt hat, ist gerade nicht lesbar.");
  if (!d.changed) return "";
  const list = [...d.answered, ...d.later].filter((x) => x.pending);
  if (!list.length) return note("An den Fragen wurde etwas geändert, das Claude noch nicht übernommen hat.");
  const one = list.length === 1;
  const back = canAnswer() && list.some((x) => x.undo) ? ` Bis dahin kannst du sie zurücknehmen.` : "";
  const items = list.map((x) => `<li data-dec="${esc(x.id)}"><b>${esc(x.frage)}</b><div class="ans">${x.status === "zurueckgestellt" ? "Später (zurückgestellt)" : esc(x.antwort)}</div>${undoButton(x)}</li>`).join("");
  return `<div class="pend" role="status"><b class="warn-t">${one ? "Gespeichert." : `${n(list.length)} Antworten gespeichert.`}</b> Claude hat ${one ? "die Antwort" : "sie"} noch nicht abgeholt; das passiert in der nächsten Sitzung.${back}<ul>${items}</ul></div>`;
}

/* Typed text and ticked options of a card survive a redraw; an error stays until the next try. */
const drafts = new Map();
/* What was typed and ticked for a stored answer, for the case that it is taken back. */
const stored = new Map();
const draftOf = (id) => { if (!drafts.has(id)) drafts.set(id, { text: "", picks: new Set(), err: "", busy: false }); return drafts.get(id); };
function applyDrafts() {
  $("wartet-body").querySelectorAll("[data-dec]").forEach((card) => {
    const d = drafts.get(card.dataset.dec);
    if (!d) return;
    const own = card.querySelector(".own"), err = card.querySelector(".dec-err");
    if (own && own.value !== d.text) own.value = d.text;
    // A draft is never hidden, unless the user closed its field.
    const box = own && d.text ? own.closest("details") : null;
    if (box && !opened.has(box.dataset.key)) box.open = true;
    if (err) err.textContent = d.err;
    const buttons = [...card.querySelectorAll("button")];
    // An option reworded in the file has no button any more: its tick could not be taken back.
    // Only the question itself says so: its entry in the "gespeichert" block has no options at all.
    if (own) {
      const shown = new Set(buttons.filter((b) => b.dataset.act === "toggle").map((b) => b.dataset.value));
      d.picks.forEach((v) => { if (!shown.has(v)) d.picks.delete(v); });
    }
    buttons.forEach((b) => {
      b.disabled = d.busy;
      if (b.dataset.act === "toggle") b.setAttribute("aria-pressed", String(d.picks.has(b.dataset.value)));
    });
  });
}
/* Which control of the section this is, the same before and after a redraw. */
function controlKey(e) {
  if (!e || !e.classList || !e.closest || !e.closest("#wartet-body")) return "";
  const card = e.closest("[data-dec]"), d = e.dataset || {};
  const box = card && card.closest(".pend") ? "box " : "";
  const what = e.classList.contains("own") ? "own" : d.act ? `${d.act} ${d.value || ""}` : e.tagName === "SUMMARY" ? `s ${e.parentNode.dataset.key || ""}` : e.tagName === "A" ? `a ${e.getAttribute("href")}` : "";
  return what && `${box}${card ? card.dataset.dec : ""} ${what}`;
}
/* The card of the last stored click, until the redraw that shows the result. */
let landed = null;
/* Questions answered from the group "Zurückgestellt" in this page view. */
const fromLater = new Set();
const spotOf = (id) => [...$("wartet-body").querySelectorAll("[data-dec]")].find((c) => c.dataset.dec === id && !c.closest(".pend"));
function putDecisions(html) {
  const a = document.activeElement, key = controlKey(a);
  const at = key && a.classList.contains("own") ? [a.selectionStart, a.selectionEnd] : null;
  const hit = landed;
  const old = hit && (hit.card.isConnected ? hit.card : spotOf(hit.id));
  const top = old ? old.getBoundingClientRect().top : 0;
  const mine = hit && (!a || a === document.body || hit.card.contains(a));
  if (!put("wartet-body", html)) {
    if (hit && !hit.card.isConnected) landed = null;  // a poll was faster and has shown it already
    return;
  }
  landed = null;
  applyDrafts();
  // The result stays under the pointer, also when the box above it grew.
  const now = old && spotOf(hit.id);
  if (now) {
    window.scrollBy({ top: now.getBoundingClientRect().top - top, behavior: "instant" });
    if (mine) { now.setAttribute("tabindex", "-1"); now.focus({ preventScroll: true }); return; }
  }
  if (!key) return;
  const e = [...$("wartet-body").querySelectorAll(".own, [data-act], summary, a")].find((x) => controlKey(x) === key);
  if (!e) return;
  e.focus({ preventScroll: true });
  if (at) e.setSelectionRange(at[0], at[1]);
}
async function sendAnswer(id, body, card) {
  const d = draftOf(id);
  if (d.busy) return;
  d.busy = true; d.err = "";
  applyDrafts();
  try {
    const r = await fetch("/api/answer", { method: "POST", cache: "no-store",
      headers: { "Content-Type": "application/json", "X-Dashboard-Token": (S && S.answer_token) || "" },
      body: JSON.stringify({ id, ...body }) });
    const res = await r.json();
    if (!r.ok) throw new Error(res.error || `HTTP ${r.status}`);
    // "Später" keeps what was typed or ticked, "Zurücknehmen" brings it back: the card is there to be answered.
    if (body.later || body.undo) {
      const was = body.undo && stored.get(id);
      stored.delete(id);
      if (was) { drafts.set(id, was); opened.delete(`note-${id}`); } else d.busy = false;
      applyDrafts();
    } else {
      stored.set(id, { ...d, busy: false });
      drafts.delete(id); opened.delete(`note-${id}`);
      if (card.closest(".later-g")) fromLater.add(id); else fromLater.delete(id);
    }
    landed = card.closest(".pend") ? null : { id, card };
    reload();
  } catch (e) {
    d.err = `Nicht gespeichert: ${(e && e.message) || e}`;
    d.busy = false;
    applyDrafts();
  }
}
$("wartet-body").addEventListener("input", (e) => {
  const card = e.target.closest("[data-dec]");
  if (card && e.target.classList.contains("own")) draftOf(card.dataset.dec).text = e.target.value;
});
$("wartet-body").addEventListener("click", (e) => {
  const b = e.target.closest("[data-act]");
  const card = b && b.closest("[data-dec]");
  if (!card) return;
  const id = card.dataset.dec, act = b.dataset.act, d = draftOf(id);
  if (act === "toggle") {
    if (!d.picks.delete(b.dataset.value)) d.picks.add(b.dataset.value);
    applyDrafts();
  } else if (act === "undo") sendAnswer(id, { undo: true }, card);
  else if (act === "later") sendAnswer(id, { later: true }, card);
  else sendAnswer(id, { optionen: act === "pick" ? [b.dataset.value] : [...d.picks], text: d.text }, card);
});
function decisionsHTML(s) {
  const d = s.decisions;
  if (!d) return srcNote("registry", "Registry") || note("Keine Registry-Daten.");
  const k = s.kpis || {};
  setText("wartet-n", waiting(k) || "");
  setText("wartet-sub", canAnswer()
    ? "Ein Klick speichert deine Antwort, bei „Mehrere möglich“ erst „Auswahl speichern“. Es passiert noch nichts an deiner Sammlung; Claude setzt es in der nächsten Sitzung um. Bis dahin kannst du jede Antwort zurücknehmen."
    : "beantworten geht nur auf der laufenden Seite");
  const errs = d.errors.length ? `<div class="errbox"><b>${n(d.errors.length)} ${s1(d.errors.length, "Fehler", "Fehler")} in <code>${esc(d.file)}</code></b><ul>${d.errors.map((e) => `<li>${esc(e)}</li>`).join("")}</ul></div>` : "";
  // An answer that Claude has not picked up yet stays where its question was.
  const saved = [...d.answered, ...d.later].filter((x) => x.pending);
  const below = (x) => x.status !== "zurueckgestellt" && (x.aside || fromLater.has(x.id));
  const draw = (cards, rows) => [...cards.map((x) => [x.pos, decCard(x)]), ...rows.map((x) => [x.pos, savedRow(x)])]
    .sort((a, b) => a[0] - b[0]).map((x) => x[1]).join("");
  const cards = d.unasked.map(unaskedCard).join("") + draw(d.open, saved.filter((x) => !below(x)));
  const open = (d.open.length || d.unasked.length ? "" : note("Keine offenen Fragen.", "ok")) + (cards ? `<div class="decs">${cards}</div>` : "");
  const aside = draw(d.later, saved.filter(below));
  const later = aside ? `<details class="later-g" data-key="later"><summary>Zurückgestellt (${n(d.later.length)})</summary><div class="decs">${aside}</div></details>` : "";
  const settled = d.answered.filter((x) => !x.pending);
  const done = settled.length
    ? `<h3 class="sub">Beantwortet <span class="n">${n(settled.length)}</span></h3><div class="scroll"><table class="tbl"><thead><tr><th>Frage</th><th>Antwort</th><th class="num">Datum</th></tr></thead><tbody>${settled.map((x) => `<tr><td>${esc(x.frage)}${x.feature ? `<span class="sub-t"><code>${esc(x.feature)}</code></span>` : ""}</td><td class="ans">${esc(x.antwort)}</td><td class="num">${esc(fmtDay(x.datum) || x.datum)}</td></tr>`).join("")}</tbody></table></div>`
    : "";
  const src = `<p class="hint">Quelle <code>${esc(d.file)}</code></p>`;
  return errs + pendingHTML(d) + open + later + done + src;
}

/* ── Recherche-Pipeline ── */
function stateTile(l) {
  const cls = ["st", l.count ? "has" : "empty", l.gate ? "gate" : "", l.known ? "" : "unknown"].filter(Boolean).join(" ");
  const docs = l.docs.map((d) => `<li title="${esc(d.path)}">${esc(d.slug)}${d.age != null ? ` <span class="muted">· ${n(d.age)} T</span>` : ""}</li>`).join("");
  return `<div class="${cls}"><div class="st-h"><span>${esc(l.label)}</span><code>${esc(l.state)}_</code></div><div class="st-n">${n(l.count)}</div>${docs ? `<ul class="st-docs">${docs}</ul>` : ""}</div>`;
}
function gateAnswerHTML(slug) {
  const d = S.decisions;
  if (!d) return "";
  const q = [...d.open, ...d.later].find((x) => x.gate === slug);
  if (q) return `<a href="#frage-${esc(encodeURIComponent(q.id))}">Zur Frage</a>`;
  if (d.unasked.some((g) => g.slug === slug)) return `<a href="#wartet">Die Frage dazu fehlt noch</a>`;
  // A plan that came back has several answers: the latest counts, a fresh click before a committed
  // one, then the last in the file (as in feature_map.py check_questions).
  const rank = (x) => `${x.datum} ${x.pending ? 1 : 0}`;
  const done = d.answered.filter((x) => x.gate === slug).reduce((a, x) => (a && rank(a) > rank(x) ? a : x), null);
  return done ? `Deine Antwort: <b>${esc(done.antwort)}</b>` : "";
}
/* A question that was set aside sits in a closed group: open it before the jump. */
$("pipeline-body").addEventListener("click", (e) => {
  const a = e.target.closest('a[href^="#frage-"]');
  const card = a && $(decodeURIComponent(a.getAttribute("href").slice(1)));
  const box = card && card.closest("details");
  if (box) box.open = true;
});
function pipelineHTML(s) {
  const p = s.pipeline;
  const err = srcNote("pipeline", "Research-Docs");
  if (!p) return err || note("Keine Daten.");
  setText("nav-pipeline", p.gates.length || "");
  const gates = p.gates.length
    ? `<div class="gates">${p.gates.map((g) => `<div class="gate"><div>${chip("Freigabe", "warn")}<b class="gs">${esc(g.slug)}</b></div><div class="hint">wartet${g.age == null ? "" : ` seit ${n(g.age)} ${s1(g.age, "Tag", "Tagen")}`}${g.feature ? ` · Feature <code>${esc(g.feature)}</code>` : ""} · <code>${esc(g.path)}</code></div><div class="cmds">${gateAnswerHTML(g.slug)}</div></div>`).join("")}</div>`
    : note("Kein Plan wartet auf eine Freigabe.", "ok");
  const labelOf = {};
  p.stages.forEach((st) => st.lanes.forEach((l) => { labelOf[l.state] = l.label; }));
  const moved = p.last_move ? `${esc(fmtDay(p.last_move))} (vor ${n(p.last_move_days)} ${s1(p.last_move_days, "Tag", "Tagen")})` : "\u2013";
  const slow = p.slowest_state ? ` · langsamster Zustand: ${esc(labelOf[p.slowest_state] || p.slowest_state)} (Ø ${esc(String(p.slowest_avg).replace(".", ","))} Tage)` : "";
  const meta = `<p class="hint">${n(p.total)} Docs · letzte Bewegung ${moved} · ${n(p.throughput_30)} umgesetzt in 30 Tagen, ${n(p.throughput_90)} in 90${slow}</p>`;
  const lanes = p.stages.map((st) => `<div class="lane"><div class="lane-h">${esc(st.label)} <code>${esc(st.stage)}/</code> <span class="n">${n(st.count)}</span></div><div class="lane-row">${st.lanes.map(stateTile).join("")}</div></div>`).join("");
  return err + gates + meta + lanes;
}

/* ── render + poll ── */
function render(s) {
  S = s;
  setText("title", s.title || "Music Library Manager");
  setText("commits-ref", (s.commits && s.commits.ref) || "main");
  put("sources", sourcesHTML(s));
  put("kpis", kpisHTML(s));
  put("roadmap-body", roadmapHTML(s));
  put("prs-body", prsHTML(s));
  put("sites-body", sitesHTML(s));
  put("runs-body", runsHTML(s));
  put("merged-body", mergedHTML(s));
  renderCharts();
  putDecisions(decisionsHTML(s));
  put("pipeline-body", pipelineHTML(s));
  const k = s.kpis || {};
  setText("nav-arbeit", (k.prs && k.prs.open) || "");
  setText("nav-wartet", waiting(k) || "");
}

const tipEl = $("tip");
let tipFor = null;
function crosshair(el, show) {
  const id = el && el.getAttribute && el.getAttribute("data-xh");
  const line = id && $(id);
  if (!line) return;
  if (show) { line.setAttribute("x1", el.getAttribute("data-x")); line.setAttribute("x2", el.getAttribute("data-x")); line.style.display = ""; }
  else line.style.display = "none";
}
function showTip(el, cx, cy) {
  if (tipFor !== el) { crosshair(tipFor, false); tipFor = el; }
  const raw = el.getAttribute("data-tip") || "";
  const i = raw.indexOf("|");
  const b = document.createElement("b");
  b.textContent = i < 0 ? raw : raw.slice(0, i);
  const sp = document.createElement("span");
  sp.textContent = i < 0 ? "" : raw.slice(i + 1);
  tipEl.replaceChildren(b, sp);
  tipEl.hidden = false;
  const r = tipEl.getBoundingClientRect();
  let left = cx + 14, top = cy + 16;
  if (left + r.width > window.innerWidth - 8) left = cx - r.width - 14;
  if (top + r.height > window.innerHeight - 8) top = cy - r.height - 12;
  tipEl.style.left = `${Math.max(8, left)}px`;
  tipEl.style.top = `${Math.max(8, top)}px`;
  crosshair(el, true);
}
function hideTip() { tipEl.hidden = true; crosshair(tipFor, false); tipFor = null; }
document.addEventListener("pointermove", (e) => {
  const el = e.target && e.target.closest ? e.target.closest("[data-tip]") : null;
  if (el) showTip(el, e.clientX, e.clientY); else if (tipFor) hideTip();
});
document.addEventListener("focusin", (e) => {
  const el = e.target && e.target.closest ? e.target.closest("[data-tip]") : null;
  if (!el) return;
  const r = el.getBoundingClientRect();
  showTip(el, r.left + r.width / 2, r.top);
});
document.addEventListener("focusout", hideTip);
document.addEventListener("scroll", () => { if (tipFor) hideTip(); }, { passive: true });
let resizeTimer = 0;
window.addEventListener("resize", () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(renderCharts, 150); });

let timer = 0, nextAt = 0, lastFetch = 0, failing = "", busy = false, again = false;
function tick() {
  if (STATIC) return;
  const left = Math.max(0, Math.round((nextAt - Date.now()) / 1000));
  const stand = S ? `Stand ${new Date(S.generated).toLocaleTimeString("de-DE")}` : "lädt …";
  const txt = failing
    ? `Server nicht erreichbar (${failing}) \u2013 ${stand}, neuer Versuch in ${left} s`
    : `${stand} · aktualisiert alle ${POLL_MS / 1000} s · nächste in ${left} s`;
  setText("status", txt);
}
async function load() {
  clearTimeout(timer);
  if (document.hidden) { nextAt = Date.now() + POLL_MS; timer = setTimeout(load, POLL_MS); return; }
  if (busy) return;
  busy = true;
  lastFetch = Date.now();
  $("refresh").disabled = true;
  try {
    const r = await fetch("/api/state", { cache: "no-store" });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const s = await r.json();
    if (s.error) throw new Error(s.error);
    render(s);
    failing = "";
    document.body.classList.remove("offline");
  } catch (e) {
    failing = String((e && e.message) || e);
    document.body.classList.add("offline");
  } finally {
    busy = false;
    $("refresh").disabled = false;
    const wait = again ? 0 : POLL_MS;
    again = false;
    nextAt = Date.now() + wait;
    timer = setTimeout(load, wait);
    tick();
  }
}
// After an own change: the answer of a poll already on its way would be the old state.
function reload() { if (busy) again = true; else load(); }
if (STATIC) {
  render(STATIC);
  setText("status", `Schnappschuss vom ${new Date(STATIC.generated).toLocaleString("de-DE")} \u2013 statisch, ohne Aktualisierung`);
  $("refresh").hidden = true;
} else {
  $("refresh").addEventListener("click", load);
  // Back on the tab: refresh at once, but only when a poll is due. The Claude Browser pane
  // flashes hidden tabs visible about once per second - that was one fetch per second.
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && Date.now() - lastFetch >= POLL_MS) load();
  });
  setInterval(tick, 1000);
  load();
}
})();
"""

_SHELL = r"""<!doctype html>
<html lang="de">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="dark">
<title>Dev-Dashboard</title>
<style>__CSS__</style>
</head>
<body>
__BODY__
<script id="initial-state" type="application/json">/*__STATE__*/null</script>
<script>__JS__</script>
</body>
</html>
"""

PAGE = _SHELL.replace("__CSS__", _CSS).replace("__BODY__", _BODY).replace("__JS__", _JS)

if __name__ == "__main__":
    sys.exit(main())
