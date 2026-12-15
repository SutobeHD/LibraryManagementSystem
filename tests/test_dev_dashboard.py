"""Collectors of scripts/dev_dashboard.py: workflow journals, decisions TOML, roadmap summary,
gh / git parsing (mocked), the source cache and the local HTTP server.

No network, no real gh, no real git calls: every subprocess goes through a fake runner.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import date
from itertools import pairwise
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import dev_dashboard as dd  # noqa: E402
import feature_map as fm  # noqa: E402

RUN = "wf_test0001-abc"
NOW = 1_800_000_000.0


# ── workflow journals ──────────────────────────────────────────────────────


def _touch(path: Path, mtime: float, text: str = "{}") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    os.utime(path, (mtime, mtime))


def _write_run(projects: Path, session: str, run_id: str, events: list, mtime: float) -> Path:
    run_dir = projects / session / "subagents" / "workflows" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    journal = run_dir / "journal.jsonl"
    lines = [e if isinstance(e, str) else json.dumps(e) for e in events]
    journal.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.utime(journal, (mtime, mtime))
    return run_dir


@pytest.fixture
def projects(tmp_path: Path) -> Path:
    """One live run (retry, results, a running and a stalled agent) + one run older than 3 days."""
    root = tmp_path / "projects"
    session = "sess-1"
    events = [
        {"type": "launched"},
        {
            "type": "started",
            "key": "k-build",
            "agentId": "a1",
            "label": "build:dash",
            "phase": "Build",
        },
        {
            "type": "started",
            "key": "k-build",
            "agentId": "a2",
            "label": "build:dash",
            "phase": "Build",
        },
        {
            "type": "result",
            "key": "k-build",
            "agentId": "a2",
            "result": {
                "branch": "feat/dash",
                "pr_url": "https://github.com/o/r/pull/130",
                "features": [{"id": "dev-dashboard", "verdict": "getestet", "evidence": "..."}],
                "needs_user": ["x"],
                "todos": [],
            },
        },
        {
            "type": "started",
            "key": "k-rev",
            "agentId": "a3",
            "label": "review-code:dash",
            "phase": "Review",
        },
        {
            "type": "result",
            "key": "k-rev",
            "agentId": "a3",
            "result": {
                "verdict": "changes",
                "issues": [{"severity": "major"}, {"severity": "minor"}, {"severity": "minor"}],
                "checked": "pytest",
            },
        },
        "{not json",
        {
            "type": "started",
            "key": "k-claims",
            "agentId": "a4",
            "label": "review-claims:dash",
            "phase": "Review",
        },
        {"type": "started", "key": "k-fix", "agentId": "a5", "label": "fix:other", "phase": "Fix"},
        {
            "type": "started",
            "key": "k-bad",
            "agentId": "a6",
            "label": "build:broken",
            "phase": "Build",
        },
        {"type": "failed", "key": "k-bad", "agentId": "a6"},
    ]
    run_dir = _write_run(root, session, RUN, events, NOW - 30)
    for agent in ("a1", "a2", "a3", "a5", "a6"):
        _touch(run_dir / f"agent-{agent}.meta.json", NOW - 3600)
    _touch(run_dir / "agent-a4.meta.json", NOW - 600)
    _touch(run_dir / "agent-a4.jsonl", NOW - 20)  # live transcript
    _touch(run_dir / "agent-a5.jsonl", NOW - 3600)  # silent for an hour
    scripts = root / session / "workflows" / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    (scripts / f"lms-test-round-{RUN}.js").write_text(
        "export const meta = {\n  name: 'lms-test-round',\n"
        "  description: 'Test round: dashboard first',\n"
        "  phases: [\n    { title: 'Build', detail: 'x' },\n    { title: 'Review', detail: 'y' },\n"
        "    { title: 'Fix', detail: 'z' },\n  ],\n}\n",
        encoding="utf-8",
    )
    (root / session / "custom-title.json").write_text(
        json.dumps({"customTitle": "Roadmap-Sitzung"}), encoding="utf-8"
    )
    _write_run(root, "sess-old", "wf_old", [{"type": "launched"}], NOW - 5 * 86400)
    return root


def test_parse_journal_groups_retries_and_skips_bad_lines(projects: Path) -> None:
    journal = projects / "sess-1" / "subagents" / "workflows" / RUN / "journal.jsonl"
    parsed = dd.parse_journal(journal)
    assert parsed["launches"] == 1
    assert parsed["bad_lines"] == 1
    keys = [t["key"] for t in parsed["tasks"]]
    assert keys == ["k-build", "k-rev", "k-claims", "k-fix", "k-bad"]
    build = parsed["tasks"][0]["attempts"]
    assert [a["agent"] for a in build] == ["a1", "a2"]
    assert build[0]["state"] == "running"  # the first attempt never reported
    assert build[1]["state"] == "done"
    assert build[1]["result"]["pr"] == 130
    assert parsed["tasks"][4]["attempts"][0]["state"] == "failed"


def test_scan_runs_reads_name_phases_states_and_issue_counts(projects: Path) -> None:
    runs = dd.scan_runs(projects, now=NOW, days=3)
    assert [r["id"] for r in runs] == [RUN]  # the 5-day-old run is out
    r = runs[0]
    assert r["name"] == "lms-test-round"
    assert r["description"] == "Test round: dashboard first"
    assert r["session_title"] == "Roadmap-Sitzung"
    assert r["status"] == "running"
    states = {t["label"]: t["state"] for t in r["tasks"]}
    assert states == {
        "build:dash": "done",
        "review-code:dash": "done",
        "review-claims:dash": "running",
        "fix:other": "idle",
        "build:broken": "failed",
    }
    assert r["counts"] == {
        "tasks": 5,
        "attempts": 6,
        "done": 2,
        "running": 1,
        "idle": 1,
        "failed": 1,
        "aborted": 0,
        "stale": 0,
    }
    assert r["issues"] == {"major": 1, "minor": 2}
    assert r["prs"] == ["https://github.com/o/r/pull/130"]
    assert [p["title"] for p in r["phases"]] == ["Build", "Review", "Fix"]
    build = next(p for p in r["phases"] if p["title"] == "Build")
    assert (build["total"], build["done"], build["failed"]) == (2, 1, 1)


def test_snapshot_newer_than_journal_ends_the_run(projects: Path) -> None:
    snap = projects / "sess-1" / "workflows" / f"{RUN}.json"
    _touch(snap, NOW - 10, json.dumps({"status": "killed", "totalTokens": 12345}))
    r = dd.scan_runs(projects, now=NOW)[0]
    assert r["status"] == "aborted"
    assert r["snapshot"]["tokens"] == 12345
    assert {
        t["state"] for t in r["tasks"] if t["label"] in ("review-claims:dash", "fix:other")
    } == {"aborted"}
    # A snapshot older than the journal belongs to an earlier, resumed attempt: ignored.
    os.utime(snap, (NOW - 7200, NOW - 7200))
    assert dd.scan_runs(projects, now=NOW)[0]["status"] == "running"


def test_quiet_run_without_snapshot_becomes_stale(projects: Path) -> None:
    later = NOW + 8 * 3600  # every transcript is hours old now
    r = dd.scan_runs(projects, now=later, days=3)[0]
    assert r["status"] == "stale"
    assert r["counts"]["stale"] == 2
    assert r["counts"]["running"] == 0


def test_running_runs_keep_their_order_when_activity_alternates(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    start = {"wf_old0001-aaa": NOW - 7200, "wf_new0001-bbb": NOW - 600}
    started = {"type": "started", "key": "k", "agentId": "x", "label": "build:a", "phase": "Build"}
    for run_id, t in start.items():
        _touch(_write_run(root, "sess", run_id, [started], NOW - 5) / "agent-x.meta.json", t)
    orders = []
    for busy in start:  # each run in turn wrote last
        for run_id in start:
            transcript = root / "sess" / "subagents" / "workflows" / run_id / "agent-x.jsonl"
            _touch(transcript, NOW - (1 if run_id == busy else 60))
        runs = dd.scan_runs(root, now=NOW)
        assert {r["status"] for r in runs} == {"running"}
        orders.append([r["id"] for r in runs])
    assert orders == [["wf_new0001-bbb", "wf_old0001-aaa"]] * 2


def test_scan_runs_without_projects_dir_is_empty(tmp_path: Path) -> None:
    assert dd.scan_runs(None) == []
    assert dd.scan_runs(tmp_path / "missing") == []


def test_summarize_result_shapes() -> None:
    build = dd.summarize_result(
        {
            "pr_url": "https://github.com/o/r/pull/7",
            "branch": "b",
            "features": [{"id": "x", "verdict": "testen"}],
        }
    )
    assert build["pr"] == 7
    assert build["features"] == [{"id": "x", "verdict": "testen"}]
    review = dd.summarize_result({"verdict": "approve", "issues": [], "checked": "ok"})
    assert review["verdict"] == "approve"
    assert review["issues"] == {"total": 0, "by_severity": {}, "key": "issues"}
    boolean = dd.summarize_result(
        {"all_closed": False, "open": [{"severity": "major"}], "verdict": ""}
    )
    assert boolean["verdict"] == "nicht ok"
    assert boolean["issues"]["by_severity"] == {"major": 1}
    prose = dd.summarize_result({"verdict": "x" * 300})
    assert len(prose["verdict"]) <= 48 and "verdict_full" in prose
    assert dd.summarize_result("plain text") == {"text": "plain text"}
    assert dd.summarize_result({"pr_url": "javascript:alert(1)"}) == {"keys": ["pr_url"]}


def test_link_reviews_attaches_verdicts_to_the_built_pr(projects: Path) -> None:
    runs = dd.scan_runs(projects, now=NOW)
    prs = [{"number": 130, "title": "t"}, {"number": 99, "title": "u"}]
    linked = dd.link_reviews(prs, runs)
    assert "agent_reviews" not in prs[0]  # cached rows stay untouched
    reviews = linked[0]["agent_reviews"]
    assert [(r["label"], r["verdict"]) for r in reviews] == [("review-code:dash", "changes")]
    assert reviews[0]["issues"] == {"major": 1, "minor": 2}
    assert "agent_reviews" not in linked[1]


# ── decisions TOML ─────────────────────────────────────────────────────────


def test_decisions_toml_validation_and_order(tmp_path: Path) -> None:
    path = tmp_path / "_decisions.toml"
    path.write_text(
        """
[[decision]]
id = "done-one"
frage = "Schon entschieden?"
status = "beantwortet"
antwort = "Ja."
datum = "2026-12-01"

[[decision]]
id = "open-one"
frage = "Was tun?"
optionen = ["A: so", "B: anders"]
empfehlung = "A"
status = "offen"
datum = "2026-12-01"
feature = "known"

[[decision]]
id = "Bad_Id"
frage = "x"
status = "offen"
datum = "2026-12-01"

[[decision]]
id = "no-answer"
frage = "y"
status = "beantwortet"
datum = "2026-12"
feature = "unknown-feature"
extra = 1

[[decision]]
id = "open-one"
frage = "dup"
status = "offen"
datum = "2026-12-01"

[[decision]]
id = "wrong-status"
frage = "z"
status = "vielleicht"
datum = "1.12.2026"
optionen = "A"
""",
        encoding="utf-8",
    )
    items, errors = fm.load_decisions(path, feature_ids={"known"})
    assert [d["id"] for d in items] == ["open-one", "done-one", "no-answer", "wrong-status"]
    assert items[0]["optionen"] == ["A: so", "B: anders"]
    text = "\n".join(errors)
    assert "'Bad_Id' must be kebab-case" in text
    assert "duplicate id 'open-one'" in text
    assert "no-answer: status 'beantwortet' needs 'antwort'" in text
    assert "unknown id 'unknown-feature'" in text
    assert "unknown keys ['extra']" in text
    assert "status 'vielleicht'" in text
    assert "datum '1.12.2026'" in text
    assert "optionen must be a list" in text


def test_decisions_toml_parse_error_and_missing_file(tmp_path: Path) -> None:
    broken = tmp_path / "broken.toml"
    broken.write_text("[[decision]\nid = ", encoding="utf-8")
    items, errors = fm.load_decisions(broken)
    assert items == [] and "TOML parse error" in errors[0]
    assert fm.load_decisions(tmp_path / "missing.toml") == ([], [])


def test_repo_decisions_file_is_valid_and_open_first() -> None:
    reg = fm.load_registry()
    state = dd.decisions_state(reg)
    assert state["errors"] == []
    assert all(d["status"] == "offen" for d in state["open"])
    assert all(d["status"] == "beantwortet" and d["antwort"] for d in state["answered"])
    for d in state["open"] + state["answered"]:
        if d["feature"]:
            assert d["feature_name"] == reg.features[d["feature"]].name


# ── roadmap + tested growth ────────────────────────────────────────────────


def _feature(fid: str, status: str, test: str = "", tested: str = "", **kw) -> fm.Feature:
    return fm.Feature(
        id=fid,
        name=kw.pop("name", fid.title()),
        area="a",
        group="g",
        status=status,
        test=test,
        tested=tested,
        phase=fm.phase_of(status, test),
        **kw,
    )


def _registry() -> fm.Registry:
    feats = [
        _feature("t1", "shipped", "getestet", "2026-11-20"),
        _feature("t2", "partial", "getestet", "2026-11"),
        _feature("m1", "shipped", "testen", todo=["im Browser prüfen"]),
        _feature("b1", "unmerged", pr=58),
        _feature("i1", "idea"),
        _feature("l1", "unmerged", branch="feat/x"),
    ]
    reg = fm.Registry(
        meta={"title": "T"},
        areas=[fm.Area(id="a", name="A", desc="", order=1, source="a.toml")],
        features={f.id: f for f in feats},
        errors=[],
        warnings=[],
    )
    reg.releases = [
        fm.Release(
            id="0.1", stage="alpha", name="Kern", goal="g", features=["t1", "t2", "m1", "b1", "i1"]
        ),
        fm.Release(id="later", stage="later", name="Nach 1.0", goal="", features=["l1"]),
    ]
    for r in reg.releases:
        for fid in r.features:
            reg.features[fid].release = r.id
    return reg


def test_roadmap_state_fixture_bar_phases_and_order() -> None:
    reg = _registry()
    road = dd.roadmap_state(reg)
    first, later = road["releases"]
    assert first["current"] is True and later["current"] is False
    assert first["bar"] == {"getestet": 2, "main": 1, "branch": 1, "offen": 1}
    assert sum(first["bar"].values()) == first["total"] == 5
    assert first["state"] == "offen" and first["state_label"] == "Im Aufbau"
    assert [p["id"] for p in first["phases"]] == ["getestet", "testen", "fertig", "idee"]
    assert [f["id"] for f in first["features"]] == ["t1", "t2", "m1", "b1", "i1"]
    assert first["features"][2]["todo"] == ["im Browser prüfen"]
    assert first["by_branch"] == [{"key": "PR #58", "features": ["b1"]}]
    assert first["unbuilt"] == ["i1"]
    assert later["bar"]["branch"] == 1
    assert road["current"] == "0.1"


def test_roadmap_state_matches_feature_map_on_the_real_registry() -> None:
    reg = fm.load_registry()
    road = dd.roadmap_state(reg)
    cur = fm.current_release(reg)
    assert len(road["releases"]) == len(reg.releases)
    for row, rel in zip(road["releases"], reg.releases, strict=True):
        s = fm.release_summary(reg, rel)
        assert (row["id"], row["total"], row["tested"], row["state"]) == (
            rel.id,
            s["total"],
            s["tested"],
            s["state"],
        )
        assert row["bar"] == s["bar"]
        assert row["current"] is (cur is rel)
        assert len(row["features"]) == s["total"]


def test_tested_growth_cumulates_and_counts_month_dates() -> None:
    reg = _registry()
    reg.features["t3"] = _feature("t3", "shipped", "getestet", "2026-11-20")
    reg.features["t4"] = _feature("t4", "shipped", "getestet")  # no date
    reg.features["x"] = _feature("x", "idea", "getestet", "2026-11-25")  # not finished code
    g = dd.tested_growth(reg.features.values(), today=date(2026, 11, 26))
    assert g["points"] == [
        {"date": "2026-11-01", "added": 1, "total": 1},
        {"date": "2026-11-20", "added": 2, "total": 3},
    ]
    assert (g["dated"], g["undated"], g["month_only"], g["total"]) == (3, 1, 1, 4)
    assert g["last7"] == 2


# ── research pipeline + run meta ───────────────────────────────────────────


def test_pipeline_state_groups_docs_gates_and_unknown_states(tmp_path: Path) -> None:
    import pipeline_status as ps

    def doc(stage: str, state: str, slug: str, last: date | None) -> ps.Doc:
        return ps.Doc(stage, state, slug, tmp_path / f"{state}_{slug}.md", last)

    docs = [
        doc("implement", "approvalgate", "recording-booth", date(2026, 6, 1)),
        doc("research", "exploring", "waveform-overhaul", date(2026, 11, 22)),
        doc("research", "weird", "odd-one", None),
        doc("archived", "implemented", "security-x_2026-05-17", date(2026, 5, 17)),
    ]
    p = dd.pipeline_state(docs, {"recording-booth": "recording-booth", "security-x": "sec-x"})
    assert p["total"] == 4
    assert [(g["slug"], g["label"], g["feature"]) for g in p["gates"]] == [
        ("recording-booth", "Approval", "recording-booth")
    ]
    research = next(s for s in p["stages"] if s["stage"] == "research")
    lanes = {lane["state"]: lane for lane in research["lanes"]}
    assert lanes["exploring"]["count"] == 1 and lanes["exploring"]["label"] == "Erkundung"
    assert lanes["weird"]["known"] is False  # unexpected prefix stays visible
    archived = next(s for s in p["stages"] if s["stage"] == "archived")
    impl = next(lane for lane in archived["lanes"] if lane["state"] == "implemented")
    assert impl["docs"][0]["feature"] == "sec-x"  # archive date suffix stripped for the lookup
    assert p["last_move"] == "2026-11-22"


def test_run_meta_reads_escaped_description_and_session_title(tmp_path: Path) -> None:
    session = tmp_path / "sess"
    scripts = session / "workflows" / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "my-run-wf_x.js").write_text(
        "export const meta = { name: 'my-run', description: 'it\\'s the round', "
        'phases: [ { title: "Build" }, { title: "Review" } ] }',
        encoding="utf-8",
    )
    (session / "custom-title.json").write_text("not json", encoding="utf-8")
    meta = dd.run_meta(session, "wf_x")
    assert meta["name"] == "my-run" and meta["script"] == "my-run-wf_x.js"
    assert meta["description"] == "it's the round"
    assert meta["phases"] == ["Build", "Review"]
    assert meta["session"] == ""  # broken title file ignored
    assert dd.run_meta(session, "wf_missing")["name"] == "wf_missing"


def test_default_projects_dir_is_the_main_checkout_slug() -> None:
    runner = FakeRunner(
        {
            "git rev-parse --path-format=absolute --git-common-dir": (
                0,
                "/home/u/My Repo.v2/.git\n",
                "",
            )
        }
    )
    path = dd.default_projects_dir(runner)
    assert path.parent == Path.home() / ".claude" / "projects"
    assert path.name == "-home-u-My-Repo-v2"


# ── gh + git (mocked runner) ───────────────────────────────────────────────


class FakeRunner:
    def __init__(self, table: dict[str, tuple[int, str, str]]) -> None:
        self.table = table
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str], timeout: float) -> tuple[int, str, str]:
        assert timeout > 0
        self.calls.append(args)
        key = " ".join(args)
        for prefix, answer in self.table.items():
            if key.startswith(prefix):
                return answer
        return 1, "", f"unexpected call {key}"


OPEN_PRS = [
    {
        "number": 128,
        "title": "feat: <b>format</b>",
        "headRefName": "feat/x",
        "url": "https://github.com/o/r/pull/128",
        "isDraft": False,
        "mergeable": "CONFLICTING",
        "mergeStateStatus": "DIRTY",
        "reviewDecision": "",
        "updatedAt": "2026-12-01T13:00:00Z",
        "author": {"login": "me"},
        "statusCheckRollup": [
            {
                "__typename": "CheckRun",
                "name": "Python — ruff",
                "workflowName": "CI",
                "status": "COMPLETED",
                "conclusion": "FAILURE",
                "startedAt": "2026-12-01T10:00:00Z",
            },
            {
                "__typename": "CheckRun",
                "name": "Python — ruff",
                "workflowName": "CI",
                "status": "COMPLETED",
                "conclusion": "SUCCESS",
                "startedAt": "2026-12-01T12:00:00Z",
            },
            {
                "__typename": "CheckRun",
                "name": "Rust — clippy",
                "workflowName": "CI",
                "status": "IN_PROGRESS",
                "conclusion": "",
                "startedAt": "2026-12-01T12:00:00Z",
            },
            {"__typename": "StatusContext", "context": "legacy", "state": "SUCCESS"},
        ],
    },
    {
        "number": 129,
        "title": "fix",
        "headRefName": "fix/y",
        "url": "javascript:alert(1)",
        "isDraft": True,
        "mergeable": "MERGEABLE",
        "reviewDecision": "APPROVED",
        "statusCheckRollup": [
            {"name": "Frontend - eslint", "status": "COMPLETED", "conclusion": "SKIPPED"},
            {"name": "Docs", "status": "COMPLETED", "conclusion": "TIMED_OUT"},
        ],
    },
]


def test_open_prs_parses_ci_per_job_and_drops_bad_urls() -> None:
    runner = FakeRunner({"gh pr list --state open": (0, json.dumps(OPEN_PRS), "")})
    prs = dd.open_prs(runner)
    assert [p["number"] for p in prs] == [129, 128]
    a = prs[1]
    assert [(j["name"], j["state"]) for j in a["checks"]] == [
        ("legacy", "pass"),
        ("Python", "pass"),  # the newer re-run wins over the older failure
        ("Rust", "pending"),
    ]
    assert a["ci"] == "pending"
    assert a["mergeable"] == "CONFLICTING" and a["merge_state"] == "DIRTY"
    assert a["title"] == "feat: <b>format</b>"  # escaped by the page, kept raw here
    b = prs[0]
    assert b["url"] == ""
    assert b["draft"] is True and b["review"] == "APPROVED"
    assert [(j["name"], j["state"]) for j in b["checks"]] == [
        ("Docs", "fail"),
        ("Frontend", "skip"),
    ]
    assert b["ci"] == "fail"
    assert "statusCheckRollup" in " ".join(runner.calls[0])


def test_merged_prs_sorted_newest_first() -> None:
    data = [
        {
            "number": 1,
            "title": "old",
            "headRefName": "a",
            "mergedAt": "2026-11-01T10:00:00Z",
            "url": "https://github.com/o/r/pull/1",
        },
        {
            "number": 2,
            "title": "new",
            "headRefName": "b",
            "mergedAt": "2026-11-30T16:40:48Z",
            "url": "https://github.com/o/r/pull/2",
        },
    ]
    prs = dd.merged_prs(FakeRunner({"gh pr list --state merged": (0, json.dumps(data), "")}))
    assert [p["number"] for p in prs] == [2, 1]
    assert re.match(r"^\d{4}-\d{2}-\d{2}$", prs[0]["date"])
    assert re.match(r"^\d{2}:\d{2}$", prs[0]["time"])


def test_gh_missing_or_offline_raises_a_readable_source_error() -> None:
    missing = FakeRunner({"gh ": (-1, "", "nicht gefunden (nicht installiert oder nicht im PATH)")})
    with pytest.raises(dd.SourceError, match="gh: nicht gefunden"):
        dd.open_prs(missing)
    offline = FakeRunner({"gh ": (1, "", "error connecting to api.github.com\n")})
    with pytest.raises(dd.SourceError, match="error connecting"):
        dd.merged_prs(offline)
    garbage = FakeRunner({"gh ": (0, "<html>", "")})
    with pytest.raises(dd.SourceError, match="unlesbare Antwort"):
        dd.open_prs(garbage)


def test_dashboard_state_survives_missing_gh() -> None:
    board = dd.Dashboard(projects_dir=None, runner=FakeRunner({"gh ": (-1, "", "nicht gefunden")}))
    for name in ("registry", "sites", "commits", "runs", "pipeline"):
        board.sources[name] = dd.Source(name, 10, lambda: None)
    s = board.state()
    assert s["prs"] == [] and s["merged"] == []
    errors = {x["id"]: x["error"] for x in s["sources"]}
    assert errors["prs"].startswith("gh: nicht gefunden")
    assert errors["merged"].startswith("gh: nicht gefunden")
    assert s["kpis"]["prs"]["open"] == 0
    json.dumps(s)  # serialisable


def test_commits_per_day_zero_fills_and_picks_the_newer_main() -> None:
    log = "2026-11-30\n2026-11-30\n2026-11-28\n2026-10-01\n"
    runner = FakeRunner(
        {
            "git rev-parse --verify --quiet origin/main": (0, "abc\n", ""),
            "git rev-parse --verify --quiet main": (0, "def\n", ""),
            "git merge-base --is-ancestor origin/main main": (1, "", ""),
            "git log origin/main --since=2026-11-27 00:00:00 --no-merges": (0, log, ""),
            "git log origin/main --since=2026-11-27 00:00:00 --merges": (0, "2026-11-30\n", ""),
            "git log -1": (0, "2c7bec1 2026-11-30\n", ""),
            "git rev-parse --abbrev-ref HEAD": (0, "feat/dash\n", ""),
        }
    )
    c = dd.commits_per_day(runner, days=4, today=date(2026, 11, 30))
    assert c["ref"] == "origin/main"  # local main is behind origin
    assert [(d["date"], d["commits"], d["merges"]) for d in c["days"]] == [
        ("2026-11-27", 0, 0),
        ("2026-11-28", 1, 0),
        ("2026-11-29", 0, 0),
        ("2026-11-30", 2, 1),
    ]
    assert (c["total"], c["merges"]) == (3, 1)  # the stray 2026-10-01 line is outside the window
    assert c["head"] == "2c7bec1 2026-11-30" and c["checkout"] == "feat/dash"


def test_main_ref_prefers_local_main_when_it_contains_origin() -> None:
    runner = FakeRunner(
        {
            "git rev-parse --verify --quiet origin/main": (0, "", ""),
            "git rev-parse --verify --quiet main": (0, "", ""),
            "git merge-base --is-ancestor origin/main main": (0, "", ""),
        }
    )
    assert dd.main_ref(runner) == "main"
    with pytest.raises(dd.SourceError):
        dd.main_ref(FakeRunner({}))


# ── cache ──────────────────────────────────────────────────────────────────


def test_source_cache_ttl_stale_while_refresh_and_errors() -> None:
    clock = [0.0]
    calls = []
    answers = iter(["v1", "v2"])

    def fn() -> str:
        calls.append(1)
        value = next(answers, None)
        if value is None:
            raise dd.SourceError("gh: offline")
        return value

    src = dd.Source("prs", 60, fn, clock=lambda: clock[0])
    assert src.get() == "v1" and len(calls) == 1
    clock[0] = 59
    assert src.get() == "v1" and len(calls) == 1  # inside the TTL: no new call
    clock[0] = 61
    assert src.get() == "v1"  # stale value served at once ...
    src.thread.join(5)
    assert src.get() == "v2" and len(calls) == 2  # ... refreshed in the background
    clock[0] = 200
    src.get()
    src.thread.join(5)
    assert src.get() == "v2"  # failure keeps the last good value
    assert src.status()["error"] == "gh: offline"
    assert len(calls) == 3
    clock[0] = 230
    assert src.get() == "v2" and len(calls) == 3  # a failure is not retried inside the TTL


def test_source_cold_start_computes_once_for_concurrent_callers() -> None:
    calls = []
    gate = threading.Event()

    def slow() -> int:
        calls.append(1)
        gate.wait(5)
        return 42

    src = dd.Source("sites", 10, slow)
    results: list[int] = []
    threads = [threading.Thread(target=lambda: results.append(src.get())) for _ in range(4)]
    for t in threads:
        t.start()
    time.sleep(0.2)
    gate.set()
    for t in threads:
        t.join(5)
    assert results == [42, 42, 42, 42]
    assert len(calls) == 1


@pytest.mark.parametrize("scan_s", [9.0, 17.0])
def test_sites_rescan_waits_a_minute_under_the_page_poll(scan_s: float) -> None:
    # One sites refresh = `git status` in every worktree (9-17 s at 100-104 worktrees). Under
    # the 10 s local TTL every 2nd 15-s poll started a new scan: busy 30-57 % of the time.
    clock = [0.0]
    starts: list[float] = []

    def scan() -> dict:
        starts.append(clock[0])
        clock[0] += scan_s
        return {}

    board = dd.Dashboard(projects_dir=None, runner=FakeRunner({}), clock=lambda: clock[0])
    sites = board.sources["sites"]
    sites.fn = scan
    for poll in range(20):  # five minutes of page polls
        clock[0] = max(clock[0], poll * dd.POLL_SECONDS)
        sites.get()
        if sites.thread:
            sites.thread.join(5)
    assert len(starts) <= 5
    assert all(b - a >= 60 for a, b in pairwise(starts))


# ── feature_map cache (rewritten on every sites refresh) ───────────────────


def test_save_cache_replaces_the_file_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_file = tmp_path / "feature-map-cache.json"
    monkeypatch.setattr(fm, "_cache_path", lambda: cache_file)
    fm._save_cache({"commits": {"a..b": [], "old..x": []}, "_used": {"a..b"}, "prs": {}})
    assert json.loads(cache_file.read_text(encoding="utf-8")) == {
        "commits": {"a..b": []},
        "prs": {},
    }
    assert [p.name for p in tmp_path.iterdir()] == [cache_file.name]  # no temp file left


def test_failed_save_cache_keeps_the_old_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The cache used to be rewritten in place: a reader mid-write got a truncated file.
    cache_file = tmp_path / "feature-map-cache.json"
    cache_file.write_text('{"prs": {"data": {"feat/x": 1}}}', encoding="utf-8")
    monkeypatch.setattr(fm, "_cache_path", lambda: cache_file)

    def refuse(src: object, dst: object) -> None:
        raise PermissionError("target held open by a reader")

    monkeypatch.setattr(fm.os, "replace", refuse)
    fm._save_cache({"commits": {}, "_used": set(), "prs": {"data": {}}})
    assert cache_file.read_text(encoding="utf-8") == '{"prs": {"data": {"feat/x": 1}}}'
    assert [p.name for p in tmp_path.iterdir()] == [cache_file.name]


# ── HTTP server + page ─────────────────────────────────────────────────────


def _stub_board() -> dd.Dashboard:
    board = dd.Dashboard(projects_dir=None, runner=FakeRunner({}))
    canned = {
        "prs": [],
        "merged": [],
        "registry": None,
        "sites": None,
        "commits": None,
        "runs": [],
        "pipeline": None,
    }
    board.sources = {name: dd.Source(name, 10, lambda v=v: v) for name, v in canned.items()}
    return board


def _get(port: int, path: str, host: str | None = None) -> tuple[int, bytes, dict]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    headers = {"Host": host} if host else {}
    conn.request("GET", path, headers=headers)
    res = conn.getresponse()
    body = res.read()
    conn.close()
    return res.status, body, dict(res.getheaders())


def test_server_serves_page_and_state_and_rejects_foreign_hosts() -> None:
    server = dd.DashboardServer(("127.0.0.1", 0), _stub_board())
    port = server.server_address[1]
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    try:
        status, body, headers = _get(port, "/")
        assert status == 200 and b"Dev-Dashboard" in body
        assert "default-src 'none'" in headers["Content-Security-Policy"]
        assert headers["Cache-Control"] == "no-store"
        status, body, _ = _get(port, "/api/state")
        assert status == 200
        state = json.loads(body)
        assert state["poll_seconds"] == 15 and state["prs"] == []
        assert {x["id"] for x in state["sources"]} >= {"prs", "runs", "pipeline"}
        assert _get(port, "/api/state", host="evil.example:80")[0] == 403
        assert _get(port, "/nope")[0] == 404
    finally:
        server.shutdown()
        server.server_close()


def test_second_server_on_a_listening_port_fails() -> None:
    # Windows SO_REUSEADDR used to let a 2nd dashboard bind the same port silently.
    first = dd.DashboardServer(("127.0.0.1", 0), _stub_board())
    try:
        port = first.server_address[1]
        with pytest.raises(OSError):
            dd.DashboardServer(("127.0.0.1", port), _stub_board())
    finally:
        first.server_close()


# Runs the page script in node against a fake DOM, fake timers and a fake fetch.
_POLL_HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const [, , jsFile, stateFile] = process.argv;
const state = fs.readFileSync(stateFile, "utf8");
let now = 1700000000000, seq = 0, fetches = 0;
const timers = new Map();
const flush = () => new Promise((r) => setImmediate(r));
const later = (fn, ms, every) => { timers.set(++seq, { at: now + (ms || 0), fn, every }); return seq; };
async function advance(ms) {
  const end = now + ms;
  for (;;) {
    let next = null;
    for (const [id, t] of timers) if (t.at <= end && (!next || t.at < next[1].at)) next = [id, t];
    if (!next) break;
    const [id, t] = next;
    now = t.at;
    if (t.every) t.at += t.every; else timers.delete(id);
    t.fn();
    await flush();
  }
  now = end;
}
class FakeDate extends Date {
  constructor(...a) { super(...(a.length ? a : [now])); }
  static now() { return now; }
}
const els = {};
const el = (id) => els[id] || (els[id] = {
  id, innerHTML: "", textContent: "", hidden: false, disabled: false, style: {}, dataset: {},
  clientWidth: 600, classList: { add() {}, remove() {}, toggle() {} },
  querySelectorAll: () => [], querySelector: () => null, addEventListener() {},
  getBoundingClientRect: () => ({ left: 0, top: 0, width: 100, height: 20 }),
  setAttribute() {}, getAttribute: () => null, replaceChildren() {},
});
el("initial-state").textContent = "null";
const listeners = {};
const document = {
  hidden: false,
  getElementById: el,
  addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
  createElement: () => el("_new" + ++seq),
  body: { classList: { add() {}, remove() {} } },
};
const flip = (hidden) => {
  document.hidden = hidden;
  (listeners.visibilitychange || []).forEach((f) => f());
};
const ctx = {
  document, console, Date: FakeDate,
  window: { innerWidth: 1280, innerHeight: 900, addEventListener() {} },
  setTimeout: (fn, ms) => later(fn, ms, 0), setInterval: (fn, ms) => later(fn, ms, ms),
  clearTimeout: (id) => timers.delete(id), clearInterval: (id) => timers.delete(id),
  fetch: async () => { fetches++; return { ok: true, json: async () => JSON.parse(state) }; },
};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(jsFile, "utf8"), ctx);
(async () => {
  await flush();
  const first = fetches;
  flip(true);
  for (let i = 0; i < 30; i++) {  // 30 s hidden, flashed visible once per second
    await advance(1000);
    flip(false);
    await flush();
    flip(true);
  }
  const flicker = fetches - first;
  await advance(60000);  // a minute hidden: no fetch
  const hidden = fetches - first - flicker;
  flip(false);  // back on the tab: one fetch at once
  await flush();
  const back = fetches - first - flicker - hidden;
  console.log(JSON.stringify({ first, flicker, hidden, back, status: el("status").textContent }));
})();
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_page_polls_once_per_interval_even_when_the_tab_flickers(tmp_path: Path) -> None:
    # The Claude Browser pane flashes a hidden tab visible ~1x/s; each flash used to fetch.
    js = tmp_path / "page.js"
    js.write_text(dd._JS.replace("__POLL_MS__", str(dd.POLL_SECONDS * 1000)), encoding="utf-8")
    state = tmp_path / "state.json"
    state.write_text(json.dumps(_stub_board().state()), encoding="utf-8")
    harness = tmp_path / "harness.js"
    harness.write_text(_POLL_HARNESS, encoding="utf-8")
    res = subprocess.run(
        ["node", str(harness), str(js), str(state)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    out = json.loads(res.stdout.strip().splitlines()[-1])
    assert out["first"] == 1
    assert out["flicker"] == 2  # 30 s of flashes = the polls due at 15 s and 30 s
    assert out["hidden"] == 0
    assert out["back"] == 1
    assert "nicht erreichbar" not in out["status"]


def test_render_page_embeds_state_without_breaking_the_script_block() -> None:
    state = {"generated": "2026-12-01T10:00:00", "title": "</script><script>alert(1)</script>"}
    page = dd.render_page(state)
    block = re.search(
        r'<script id="initial-state" type="application/json">(.*?)</script>', page, re.S
    )
    assert block is not None
    assert json.loads(block.group(1)) == state
    assert "__POLL_MS__" not in page and "15000" in page
    shell = dd.render_page(None)
    assert '<script id="initial-state" type="application/json">null</script>' in shell


# Renders a snapshot (static mode: no fetch, no timers) and prints every element's innerHTML.
_RENDER_HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const [, , jsFile, stateFile] = process.argv;
const els = {};
const el = (id) => els[id] || (els[id] = {
  id, innerHTML: "", textContent: "", hidden: false, disabled: false, style: {}, dataset: {},
  clientWidth: 600, classList: { add() {}, remove() {}, toggle() {} },
  querySelectorAll: () => [], querySelector: () => null, addEventListener() {},
  getBoundingClientRect: () => ({ left: 0, top: 0, width: 100, height: 20 }),
  setAttribute() {}, getAttribute: () => null, replaceChildren() {},
});
el("initial-state").textContent = fs.readFileSync(stateFile, "utf8");
const document = {
  hidden: false, getElementById: el, addEventListener() {}, createElement: () => el("_new"),
  body: { classList: { add() {}, remove() {} } },
};
const ctx = {
  document, console,
  window: { innerWidth: 1280, innerHeight: 900, addEventListener() {} },
  setTimeout: () => 0, setInterval: () => 0, clearTimeout() {}, clearInterval() {},
  fetch: () => { throw new Error("a snapshot must not fetch"); },
};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(jsFile, "utf8"), ctx);
const html = {};
for (const [id, e] of Object.entries(els)) if (e.innerHTML) html[id] = e.innerHTML;
console.log(JSON.stringify(html));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_page_escapes_hostile_text_in_every_section(tmp_path: Path, projects: Path) -> None:
    # PR titles, branch names, agent results and TOML text land in innerHTML; the CSP allows
    # inline handlers, so esc() is the only guard. Each slot gets its own numbered payload.
    import pipeline_status as ps

    used: list[int] = []

    def bad(n: int) -> str:
        used.append(n)
        return f'<img src=x onerror=alert({n})>"'

    prs = dd.open_prs(FakeRunner({"gh pr list --state open": (0, json.dumps(OPEN_PRS), "")}))
    pr = next(p for p in prs if p["number"] == 128)
    pr.update(number=130, title=bad(1), branch=bad(2))  # 130 = the PR the fixture run built
    pr["checks"][0].update(name=bad(3), full=bad(4))

    runs = dd.scan_runs(projects, now=NOW, days=3)
    run = runs[0]
    run.update(name=bad(5), description=bad(6), session_title=bad(7), issues={bad(8): 2})
    run["phases"][0]["title"] = bad(9)
    review = next(t for t in run["tasks"] if t["label"] == "review-code:dash")
    review["result"]["verdict"] = bad(10)
    review["result"]["issues"]["by_severity"] = {bad(11): 1}
    review.update(label=bad(12), phase=bad(13))
    next(t for t in run["tasks"] if t["label"] == "build:dash")["result"]["text"] = bad(14)

    merged_raw = [
        {
            "number": 2,
            "title": bad(15),
            "headRefName": bad(16),
            "mergedAt": "2026-11-30T16:40:48Z",
            "url": "https://github.com/o/r/pull/2",
        }
    ]
    merged = dd.merged_prs(
        FakeRunner({"gh pr list --state merged": (0, json.dumps(merged_raw), "")})
    )

    reg = _registry()
    reg.features["m1"].name = bad(17)
    reg.features["m1"].todo = [bad(18)]
    reg.errors = [bad(19)]
    registry = dd.registry_state(reg)
    decisions = tmp_path / "_decisions.toml"
    decisions.write_text(
        f"""
[[decision]]
id = "open-one"
frage = '{bad(20)}'
erklaerung = '{bad(21)}'
optionen = ['{bad(22)}']
empfehlung = '{bad(23)}'
status = "offen"
datum = "2026-12-01"
feature = "m1"

[[decision]]
id = "done-one"
frage = '{bad(24)}'
antwort = '{bad(25)}'
status = "beantwortet"
datum = "2026-12-01"

[[decision]]
id = '{bad(26)}'
frage = "x"
status = "offen"
datum = "2026-12-01"
""",
        encoding="utf-8",
    )
    registry["decisions"] = dd.decisions_state(reg, decisions)

    site = fm.Site(name=bad(27), tip="abc", kind="branch", worktree=bad(28), last="2026-12-01")
    site.features = {"m1": ["scripts/x.py"]}
    sites = {
        "base": "abc",
        "stale_days": 30,
        "sites": [dd.site_row(site, reg)],
        "overlaps": [{"feature": "m1", "name": bad(29), "sites": [bad(30)]}],
    }
    docs = [
        ps.Doc("implement", "approvalgate", bad(31), tmp_path / "gate.md", date(2026, 6, 1)),
        ps.Doc("research", bad(32), "odd-one", tmp_path / "odd.md", None),
    ]
    source_error = bad(33)

    def broken() -> None:
        raise dd.SourceError(source_error)

    board = _stub_board()
    canned = {
        "prs": prs,
        "merged": merged,
        "registry": registry,
        "sites": sites,
        "runs": runs,
        "pipeline": dd.pipeline_state(docs, {}),
    }
    board.sources = {name: dd.Source(name, 10, lambda v=v: v) for name, v in canned.items()}
    board.sources["commits"] = dd.Source("commits", 10, broken)
    state = board.state()
    assert any(p.get("agent_reviews") for p in state["prs"]), "the review must reach its PR"

    js = tmp_path / "page.js"
    js.write_text(dd._JS.replace("__POLL_MS__", str(dd.POLL_SECONDS * 1000)), encoding="utf-8")
    state_file = tmp_path / "state.json"
    state_file.write_text(json.dumps(state), encoding="utf-8")
    harness = tmp_path / "render.js"
    harness.write_text(_RENDER_HARNESS, encoding="utf-8")
    res = subprocess.run(
        ["node", str(harness), str(js), str(state_file)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    html = "\n".join(json.loads(res.stdout.strip().splitlines()[-1]).values())
    assert "<img" not in html
    raw = [n for n in used if f"alert({n})>" in html]
    unseen = [n for n in used if f"alert({n})&gt;&quot;" not in html]
    assert raw == [] and unseen == []  # every payload rendered, every one escaped
