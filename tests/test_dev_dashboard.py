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
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from datetime import date
from itertools import pairwise
from pathlib import Path

import pytest
import tomllib

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import decision_answers as da  # noqa: E402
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
    assert all(d["status"] == "zurueckgestellt" for d in state["later"])
    assert all(d["status"] == "beantwortet" and d["antwort"] for d in state["answered"])
    assert state["unasked"] == [] and all(len(d["optionen"]) >= 2 for d in state["open"])
    for d in state["open"] + state["later"] + state["answered"]:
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


def test_roadmap_counts_who_has_to_act_on_open_features_only() -> None:
    reg = _registry()
    reg.features["t1"].user_part = "schon getestet, zählt nicht"
    reg.features["m1"].user_part = "Stick am Gerät prüfen"
    reg.features["b1"].user_part, reg.features["b1"].user_only = "PC neu starten", True
    first = dd.roadmap_state(reg)["releases"][0]
    assert first["who"] == [
        {"id": "claude", "label": "Claude allein", "n": 1},
        {"id": "together", "label": "gemeinsam", "n": 1},
        {"id": "user", "label": "nur du", "n": 1},
    ]
    rows = {f["id"]: (f["open"], f["who"], f["user_part"]) for f in first["features"]}
    assert rows["m1"] == (True, "together", "Stick am Gerät prüfen")
    assert rows["b1"] == (True, "user", "PC neu starten")
    assert rows["t1"][0] is False and rows["i1"] == (True, "claude", "")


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
        assert sum(w["n"] for w in row["who"]) == sum(f["open"] for f in row["features"])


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


# ── answering a decision ───────────────────────────────────────────────────

DECISIONS = """# Kopf

[[decision]]
id = "one"
frage = "Eins?"
optionen = ["A: so", "B: anders"]
status = "offen"  # wartet
datum = "2026-12-01"

[[decision]]
id = "many"
frage = "Zwei?"
optionen = ["A", "B", "C"]
mehrfach = true
status = "offen"
datum = "2026-12-01"
"""


class Live:
    """A served dashboard whose registry source reads a temp copy of the decisions file."""

    def __init__(self, server: dd.DashboardServer, path: Path) -> None:
        self.port, self.token, self.path = server.server_address[1], server.token, path

    def post(self, payload: object, **headers: str | None) -> tuple[int, dict]:
        send = {
            "Origin": f"http://127.0.0.1:{self.port}",
            "Content-Type": "application/json",
            "X-Dashboard-Token": self.token,
        }
        send.update({k.replace("_", "-"): v for k, v in headers.items()})
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        conn.request("POST", "/api/answer", body, {k: v for k, v in send.items() if v is not None})
        res = conn.getresponse()
        out = res.status, json.loads(res.read())
        conn.close()
        return out

    def decisions(self) -> dict:
        return json.loads(_get(self.port, "/api/state")[1])["decisions"]


@pytest.fixture
def live(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Live]:
    path = tmp_path / "_decisions.toml"
    path.write_bytes(DECISIONS.encode())
    monkeypatch.setattr(fm, "DECISIONS_FILE", path)
    monkeypatch.setattr(fm, "REPO", tmp_path)
    monkeypatch.setattr(fm, "RESEARCH_DIR", tmp_path / "research")
    monkeypatch.setattr(fm, "FEATURE_DIR", tmp_path)
    monkeypatch.setattr(fm, "META_FILE", tmp_path / "_meta.toml")
    monkeypatch.setattr(fm, "ROADMAP_FILE", tmp_path / "_roadmap.toml")
    monkeypatch.setattr(fm, "tracked_files", list)
    monkeypatch.setattr(dd, "head_text", lambda _path, _runner: DECISIONS)
    board = _stub_board()
    board.sources["registry"] = dd.Source("registry", 60, board._registry)
    server = dd.DashboardServer(("127.0.0.1", 0), board)
    threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    ).start()
    try:
        yield Live(server, path)
    finally:
        server.shutdown()
        server.server_close()


def test_answer_is_written_shown_as_pending_and_can_be_taken_back(live: Live) -> None:
    before = live.decisions()
    assert before["changed"] is False and [d["id"] for d in before["open"]] == ["one", "many"]
    code, res = live.post({"id": "one", "optionen": ["B: anders"], "text": ""})
    assert (code, res["antwort"]) == (200, "B: anders")
    today = date.today().isoformat()
    assert live.path.read_bytes().decode() == DECISIONS.replace(
        'status = "offen"  # wartet\ndatum = "2026-12-01"',
        f'antwort = "B: anders"\nstatus = "beantwortet"  # wartet\ndatum = "{today}"',
    )
    after = live.decisions()  # at once, not after the cache of the source ran out
    assert after["changed"] is True and [d["id"] for d in after["open"]] == ["many"]
    assert [(d["id"], d["pending"], d["undo"]) for d in after["answered"]] == [("one", True, True)]
    assert json.loads(_get(live.port, "/api/state")[1])["kpis"]["decisions_pending"] == 1

    assert live.post({"id": "many", "optionen": ["C", "A"], "text": "bald"})[0] == 200
    entry = tomllib.loads(live.path.read_text(encoding="utf-8"))["decision"][1]
    assert entry["antwort"] == "A; C - Anmerkung: bald"

    assert live.post({"id": "one", "undo": True})[0] == 200
    assert live.post({"id": "many", "undo": True})[0] == 200
    assert live.path.read_bytes() == DECISIONS.encode()
    assert live.decisions()["changed"] is False


def test_later_sets_a_question_aside_until_it_is_answered_or_taken_back(live: Live) -> None:
    def ids(key: str) -> list[str]:
        return [d["id"] for d in live.decisions()[key]]

    def kpis() -> tuple[int, int, int]:
        k = json.loads(_get(live.port, "/api/state")[1])["kpis"]
        return k["decisions_open"], k["decisions_later"], k["decisions_pending"]

    assert kpis() == (2, 0, 0)
    assert live.post({"id": "one", "later": True})[0] == 200
    assert (ids("open"), ids("later"), ids("answered")) == (["many"], ["one"], [])
    assert kpis() == (1, 1, 1)  # no longer waiting for the user, but not committed either
    aside = live.decisions()["later"][0]
    assert aside["aside"] is False  # it was open before the click, its answer is shown there
    assert aside["undo"] is True and aside["optionen"] == ["A: so", "B: anders"]
    assert live.post({"id": "one", "later": True})[0] == 409

    assert live.post({"id": "one", "undo": True})[0] == 200
    assert live.path.read_bytes() == DECISIONS.encode()

    assert live.post({"id": "one", "later": True})[0] == 200
    assert live.post({"id": "one", "optionen": ["B: anders"]})[0] == 200
    assert (ids("later"), ids("answered"), kpis()) == ([], ["one"], (1, 0, 1))


def test_a_question_without_options_gets_some_that_the_server_takes(live: Live) -> None:
    live.path.write_text(
        DECISIONS.replace('optionen = ["A: so", "B: anders"]', 'optionen = []\nempfehlung = "Ja."'),
        encoding="utf-8",
    )
    options = next(d for d in live.decisions()["open"] if d["id"] == "one")["optionen"]
    assert options == ["Ja, wie empfohlen", "Nein"]
    assert live.post({"id": "one", "optionen": ["Ja"]})[0] == 409
    code, res = live.post({"id": "one", "optionen": [options[0]], "text": "gern"})
    assert (code, res["antwort"]) == (200, "Ja, wie empfohlen - Anmerkung: gern")


def _plan(root: Path, slug: str, summary: str = "- **Goal:** x", mockup: bool = False) -> None:
    doc = root / "research" / "implement" / f"approvalgate_{slug}.md"
    doc.parent.mkdir(parents=True, exist_ok=True)
    doc.write_text(
        f"# Plan\n\n## Lifecycle\n- 2026-12-01 — `implement/approvalgate_` — up\n\n"
        f"## Approval Summary\n> marker\n\n{summary}\n\n## Steps\nSTEPS\n",
        encoding="utf-8",
    )
    if mockup:
        page = root / "research" / "mockups" / f"{slug}.html"
        page.parent.mkdir(exist_ok=True)
        page.write_text("x", encoding="utf-8")


GATE_QUESTION = """
[[decision]]
id = "plan-a"
frage = "Plan freigeben?"
optionen = ["Freigeben", "Nicht bauen"]
gate = "plan-a"
status = "offen"
datum = "2026-12-02"
"""


def test_a_plan_at_the_gate_counts_once(live: Live) -> None:
    def waiting() -> tuple[int, int]:
        k = json.loads(_get(live.port, "/api/state")[1])["kpis"]
        return k["decisions_open"], k["gates_unasked"]

    root = live.path.parent
    _plan(root, "plan-a", mockup=True)
    _plan(root, "plan-b")
    live.path.write_text(DECISIONS + GATE_QUESTION, encoding="utf-8")
    assert waiting() == (3, 1)  # plan-a is its question, plan-b has none yet
    d = live.decisions()
    assert [x["id"] for x in d["open"]] == ["plan-a", "one", "many"]
    rel = "blob/main/research/implement/approvalgate_plan-a.md"
    assert d["open"][0]["plan_url"] == f"https://github.com/SutobeHD/LibraryManagementSystem/{rel}"
    assert d["open"][0]["mockup_url"].endswith(
        ".github.io/LibraryManagementSystem/research/mockups/plan-a.html"
    )
    assert d["open"][0]["summary"] == "- **Goal:** x"
    german = GATE_QUESTION + 'zusammenfassung = """\n- **Was es macht:** y\n"""\n'
    live.path.write_text(DECISIONS + german, encoding="utf-8")
    german_state = dd.decisions_state(_registry(), live.path)  # past the cache of the source
    assert german_state["open"][0]["summary"] == "- **Was es macht:** y"
    live.path.write_text(DECISIONS + GATE_QUESTION, encoding="utf-8")
    assert [(g["slug"], g["mockup_url"]) for g in d["unasked"]] == [("plan-b", "")]
    assert live.post({"id": "plan-a", "later": True})[0] == 200
    assert waiting() == (2, 1)
    assert live.post({"id": "plan-a", "optionen": ["Freigeben"]})[0] == 200
    assert waiting() == (2, 1)  # answered: covered until the plan has moved on


def test_question_errors_reach_the_page(live: Live) -> None:
    _plan(live.path.parent, "plan-b")
    text = DECISIONS.replace('optionen = ["A: so", "B: anders"]', 'optionen = ["A: so"]')
    live.path.write_text(text, encoding="utf-8")
    reg = fm.load_registry()
    state = dd.registry_state(reg)
    shown = "\n".join(state["errors"])
    assert "one: 1 different optionen" in shown and "plan 'plan-b' is in approvalgate_" in shown
    assert state["error_count"] == len(reg.errors) + 2


def test_approval_summary_is_one_section_and_capped() -> None:
    assert dd.approval_summary("# x\n## Goal\ny\n") == ""
    assert dd.approval_summary("## Approval Summary") == ""
    text = "## Approval Summary (TL;DR)\n> no\n- a\n  - b\n### c\n## Next\n- d\n"
    assert dd.approval_summary(text) == "- a\n  - b\n### c"
    for ref in ("`## Mockup`.", "see `## Mockup`.", "see `## Mockup` below."):
        text = f"## Approval Summary\n- **Risk:** low\n- **Mockup:** {ref}\n\n## Mockup\nx\n"
        assert dd.approval_summary(text) == "- **Risk:** low"
    own = "- **Mockup:** five screens, see `## Mockup`."
    assert dd.approval_summary(f"## Approval Summary\n{own}\n") == own  # says something itself
    long = dd.approval_summary("## Approval Summary\n" + "- zeile\n" * 2000)
    assert len(long) < dd.SUMMARY_MAX + 50 and long.endswith("- zeile\n\n… (gekürzt)")


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "https://evil.example"},
        {"Origin": "http://127.0.0.1:1"},
        {"Origin": "null"},
        {"Origin": None},
        {"Sec_Fetch_Site": "cross-site"},
        {"X_Dashboard_Token": None},
        {"X_Dashboard_Token": "falsch"},
        {"X_Dashboard_Token": "\u00e4"},
        {"Host": "evil.example"},
        {"Content_Type": "text/plain"},
    ],
)
def test_foreign_posts_are_refused(live: Live, headers: dict) -> None:
    code, res = live.post({"id": "one", "optionen": ["A: so"]}, **headers)
    assert code == (415 if "Content_Type" in headers else 403) and res["error"]
    assert live.path.read_bytes() == DECISIONS.encode()


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ({"id": "nope", "optionen": ["A"]}, 404),
        ({"id": "one", "optionen": ["C"]}, 409),
        ({"id": "one", "undo": True}, 409),
        ({"id": 1}, 400),
        ([], 400),
        (b"{", 400),
        (b"\xff", 400),
        pytest.param(b"x" * (dd.MAX_BODY + 1), 413, id="too-big"),
    ],
)
def test_bad_answers_get_an_error_and_write_nothing(live: Live, payload: object, code: int) -> None:
    status, res = live.post(payload)
    assert status == code and res["error"]
    assert live.path.read_bytes() == DECISIONS.encode()


def test_answer_token_is_only_in_the_live_state(live: Live) -> None:
    assert json.loads(_get(live.port, "/api/state")[1])["answer_token"] == live.token
    assert live.token.encode() not in _get(live.port, "/")[1]
    assert "answer_token" not in _stub_board().state()


def test_head_text_asks_git_and_survives_its_failure() -> None:
    call = "git show HEAD:./docs/features/_decisions.toml"
    path = dd.REPO / "docs" / "features" / "_decisions.toml"
    assert dd.head_text(path, FakeRunner({call: (0, "x", "")})) == "x"
    assert dd.head_text(path, FakeRunner({call: (128, "", "fatal")})) is None


# ── ports ──────────────────────────────────────────────────────────────────


def _free_run(length: int) -> int:
    """First port of `length` neighbours nobody listens on."""
    for start in range(28_800, 29_800, length):
        if not any(dd.port_in_use(p) for p in range(start, start + length)):
            return start
    pytest.skip("no free port range")


@pytest.mark.parametrize("address", ["127.0.0.1", "0.0.0.0"])
def test_busy_default_port_is_skipped_and_an_explicit_one_is_an_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], address: str
) -> None:
    # 0.0.0.0: Windows allows a bind to 127.0.0.1 on top and would take over that page.
    start = _free_run(3)
    monkeypatch.setattr(dd, "DEFAULT_PORT", start)
    monkeypatch.setattr(dd, "PORT_TRIES", 2)
    with socket.create_server((address, start)):
        server = dd.open_server(None, _stub_board())
        try:
            assert server.server_address == ("127.0.0.1", start + 1)
            with pytest.raises(OSError, match=str(start + 1)):  # both taken now
                dd.open_server(None, _stub_board())
        finally:
            server.server_close()
        assert dd.main(["--port", str(start)]) == 1
        assert f"Port {start} nicht verfügbar" in capsys.readouterr().err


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
html["wartet-sub"] = el("wartet-sub").textContent;
console.log(JSON.stringify(html));
"""


def _render(tmp_path: Path, state: dict) -> dict[str, str]:
    """element id -> innerHTML after the page drew `state`."""
    js, state_file, harness = (tmp_path / n for n in ("page.js", "state.json", "render.js"))
    js.write_text(dd._JS.replace("__POLL_MS__", str(dd.POLL_SECONDS * 1000)), encoding="utf-8")
    state_file.write_text(json.dumps(state), encoding="utf-8")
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
    return json.loads(res.stdout.strip().splitlines()[-1])


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
@pytest.mark.parametrize("token", [{}, {"answer_token": "t"}], ids=["snapshot", "live"])
def test_gate_question_shows_plan_links_and_escaped_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, token: dict
) -> None:
    import pipeline_status as ps

    monkeypatch.setattr(fm, "REPO", tmp_path)
    monkeypatch.setattr(fm, "RESEARCH_DIR", tmp_path / "research")
    summary = (
        "- **Goal:** <script>alert(1)</script>\n\n- **Use `a**b` now:** x\n  1. first `<b>`\n"
        "  - [l](javascript:alert(2))\n\nText <img src=x onerror=alert(3)>"
    )
    _plan(tmp_path, "plan-a", summary, mockup=True)
    _plan(tmp_path, "plan-b")
    path = tmp_path / "_decisions.toml"
    aside = GATE_QUESTION.replace("plan-a", "aside").replace('gate = "aside"\n', "")
    aside = aside.replace('"offen"', '"zurueckgestellt"')
    # Rejected, reworked and approved, the last two on one day: the last in the file counts.
    _plan(tmp_path, "plan-c")
    answered = "".join(
        GATE_QUESTION.replace('id = "plan-a"', f'id = "c{i}"')
        .replace('gate = "plan-a"', 'gate = "plan-c"')
        .replace('"offen"', f'"beantwortet"\nantwort = "{antwort}"')
        .replace("2026-12-02", f"2026-12-{day}")
        for i, (day, antwort) in enumerate(
            (("02", "Überarbeiten: a"), ("05", "Überarbeiten: b"), ("05", "Freigeben"))
        )
    )
    path.write_text(DECISIONS + GATE_QUESTION + aside + answered, encoding="utf-8")
    board = _stub_board()
    registry = dd.registry_state(_registry())
    registry["decisions"] = dd.decisions_state(_registry(), path, DECISIONS)
    gates = [
        ps.Doc("implement", "approvalgate", slug, tmp_path / f"{slug}.md", date(2026, 12, 1))
        for slug in ("plan-a", "plan-b", "plan-c")
    ]
    canned = {"registry": registry, "pipeline": dd.pipeline_state(gates, {})}
    for name, v in canned.items():
        board.sources[name] = dd.Source(name, 10, lambda v=v: v)
    html = _render(tmp_path, {**board.state(), **token})

    waiting = html["wartet-body"]
    assert "<script" not in waiting and "<img" not in waiting and "javascript" in waiting
    assert (
        "<ul><li><b>Goal:</b> &lt;script&gt;alert(1)&lt;/script&gt;</li>"
        "<li><b>Use <code>a**b</code> now:</b> x<ul><li>1. first <code>&lt;b&gt;</code></li>"
        "<li>[l](javascript:alert(2))</li></ul></li></ul>"
        "<p>Text &lt;img src=x onerror=alert(3)&gt;</p>"
    ) in waiting
    assert "marker" not in waiting and "STEPS" not in waiting
    assert waiting.count(">Ganzer Plan</a>") == 2 and waiting.count(">Entwurf ansehen</a>") == 1
    assert 'href="https://sutobehd.github.io/LibraryManagementSystem/research/mockups/' in waiting
    assert "Die Frage zum Anklicken fehlt noch" in waiting
    assert "Zurückgestellt (1)" in waiting
    assert waiting.index('id="frage-many"') < waiting.index("Zurückgestellt (1)")
    assert waiting.index("Zurückgestellt (1)") < waiting.index('id="frage-aside"')
    assert "<details open" not in waiting
    # Two open questions, one plan question, one plan without a question.
    assert '<span class="kpi-v">4</span>' in html["kpis"]
    assert 'href="#frage-plan-a">Zur Frage</a>' in html["pipeline-body"]
    assert "Die Frage dazu fehlt noch" in html["pipeline-body"]
    assert "Deine Antwort: <b>Freigeben</b>" in html["pipeline-body"]
    assert "/approve" not in html["pipeline-body"]
    assert ("Ein Klick" in html["wartet-sub"]) is bool(token)
    assert ("nur auf der laufenden Seite" in html["wartet-sub"]) is not bool(token)
    if token:
        assert waiting.count('data-act="later"') == 3  # not on the one already set aside
        assert waiting.count('data-act="pick"') == 6
    else:
        assert "<button" not in waiting and "<textarea" not in waiting
        assert "<li>Freigeben</li>" in waiting


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
@pytest.mark.parametrize("token", [{}, {"answer_token": "t"}], ids=["snapshot", "live"])
def test_page_escapes_hostile_text_in_every_section(
    tmp_path: Path, projects: Path, token: dict
) -> None:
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
    reg.features["b1"].user_part = bad(34)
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

[[decision]]
id = "pending-one"
frage = '{bad(35)}'
antwort = '{bad(36)}'
status = "beantwortet"
datum = "2026-12-01"
""",
        encoding="utf-8",
    )
    text = decisions.read_text(encoding="utf-8")
    head = text.replace(f"antwort = '{bad(36)}'\nstatus = \"beantwortet\"", 'status = "offen"')
    registry["decisions"] = dd.decisions_state(reg, decisions, head)
    assert [d["id"] for d in registry["decisions"]["answered"] if d["undo"]] == ["pending-one"]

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
    state = {**board.state(), **token}
    assert any(p.get("agent_reviews") for p in state["prs"]), "the review must reach its PR"

    html = "\n".join(_render(tmp_path, state).values())
    assert "<img" not in html
    raw = [n for n in used if f"alert({n})>" in html]
    unseen = [n for n in used if f"alert({n})&gt;&quot;" not in html]
    assert ('data-act="' in html) is bool(token)  # a snapshot has nothing to click
    assert raw == [] and unseen == []  # every payload rendered, every one escaped


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
@pytest.mark.parametrize("token", [{}, {"answer_token": "t"}], ids=["snapshot", "live"])
def test_a_stored_answer_stays_where_its_question_was(tmp_path: Path, token: dict) -> None:
    def question(did: str, status: str) -> str:
        return (
            f'\n[[decision]]\nid = "{did}"\nfrage = "F {did}?"\noptionen = ["Ja", "Nein"]\n'
            f'status = "{status}"\ndatum = "2026-12-02"\n'
        )

    ids = {"a": "offen", "b": "offen", "c": "offen", "d": "offen"}
    ids |= {"e": "zurueckgestellt", "f": "zurueckgestellt"}
    head = "".join(question(k, v) for k, v in ids.items())
    now = da.set_answer(head, "b", "Nein <b>", "2026-12-03")
    now = da.set_answer(da.set_later(now, "c", "2026-12-03"), "e", "Ja", "2026-12-03")
    path = tmp_path / "_decisions.toml"
    path.write_text(now, encoding="utf-8")
    board = _stub_board()
    registry = dd.registry_state(_registry())
    registry["decisions"] = dd.decisions_state(_registry(), path, head)
    board.sources["registry"] = dd.Source("registry", 10, lambda: registry)
    html = _render(tmp_path, {**board.state(), **token})["wartet-body"]

    box, _, rest = html.partition('<div class="decs">')
    shown = re.findall(r'<article class="(dec[^"]*)"[^>]* data-dec="(\w)"', rest)
    # b and c left a row between a and d; c has its card in the group, e was answered in there.
    assert shown == [
        ("dec", "a"),
        ("dec saved", "b"),
        ("dec saved", "c"),
        ("dec", "d"),
        ("dec", "c"),
        ("dec saved", "e"),
        ("dec", "f"),
    ]
    assert rest.index("Zurückgestellt (2)") > rest.index('id="frage-d"')
    assert all(html.count(f'id="frage-{k}"') == 1 for k in ids)
    assert "Gespeichert: <b>Nein &lt;b&gt;</b>" in rest
    assert "3 Antworten gespeichert." in box and "_decisions.toml" not in box
    assert rest.count(">Zurücknehmen</button>") == (3 if token else 0)
    assert ("kannst du sie zurücknehmen" in box) is bool(token)


# Renders the live state, fires clicks on fake cards and prints what the page sent and showed.
_CLICK_HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const [, , jsFile, stateFile] = process.argv;
const state = JSON.parse(fs.readFileSync(stateFile, "utf8"));
const els = {}, on = {};
const el = (id) => els[id] || (els[id] = {
  id, innerHTML: "", textContent: "", hidden: false, disabled: false, style: {}, dataset: {},
  clientWidth: 600, classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
  querySelectorAll: () => [], querySelector: () => null,
  addEventListener(type, fn) { on[`${id}:${type}`] = fn; },
  getBoundingClientRect: () => ({ left: 0, top: 0, width: 100, height: 20 }),
  setAttribute() {}, getAttribute: () => null, replaceChildren() {},
});
el("initial-state").textContent = "null";
const focused = [], scrolled = [];
const node = (cls) => ({ dataset: {}, value: "", textContent: "", attrs: {}, disabled: false,
  classList: { contains: (c) => c === cls }, setAttribute(k, v) { this.attrs[k] = v; } });
function card(id, buttons) {
  const c = { dataset: { dec: id }, own: node("own"), err: node("dec-err"), buttons: {} };
  c.querySelector = (s) => (s === ".own" ? c.own : c.err);
  c.querySelectorAll = () => Object.values(c.buttons);
  c.own.closest = (s) => (s === ".pend" ? null : c);
  // Not connected: the redraw has replaced the card that was clicked.
  Object.assign(c, { isConnected: false, tops: [], closest: () => null, contains: () => false,
    getBoundingClientRect: () => ({ top: c.tops.shift() || 0 }), setAttribute() {},
    focus() { focused.push(id); } });
  for (const [act, value] of buttons) {
    const b = node("btn");
    Object.assign(b.dataset, { act, value });
    b.closest = (s) => (s === "[data-act]" ? b : c);
    c.buttons[value || act] = b;
  }
  return c;
}
const one = card("one", [["pick", "A: so"], ["later", ""], ["undo", ""], ["save", ""]]);
const many = card("many", [["toggle", "A"], ["toggle", "B"], ["toggle", "C"], ["save", ""]]);
// "many" was set aside and is not committed: it is also an entry of the "gespeichert" block.
const entry = card("many", [["undo", ""]]);
entry.closest = (s) => (s === ".pend" ? {} : null);
entry.querySelector = (s) => (s === ".own" ? null : entry.err);
const anchor = (href) => ({ tagName: "A", dataset: {}, classList: { contains: () => false },
  closest: (s) => (s === "[data-dec]" ? one : {}), getAttribute: () => href, focus() { focused.push(href); } });
const links = [anchor("/mockup"), anchor("/plan")];
el("wartet-body").querySelectorAll = (s) =>
  (s === "[data-dec]" ? [entry, one, many] : s.split(", ").includes("a") ? links : []);
const document = {
  hidden: false, getElementById: el, addEventListener() {}, createElement: () => el("_new"),
  body: { classList: { add() {}, remove() {} } },
};
const sent = [];
let polls = 0, refuse = false;
const timers = [];
const ctx = {
  document, console, AbortController, AbortSignal,
  window: { innerWidth: 1280, innerHeight: 900, addEventListener() {}, scrollBy: (o) => scrolled.push(o.top) },
  setTimeout: (fn) => { timers.push(fn); return timers.length; }, setInterval: () => 0,
  clearTimeout() {}, clearInterval() {},
  fetch: async (url, opt) => {
    if (url !== "/api/answer") { polls++; return { ok: true, status: 200, json: async () => state }; }
    sent.push({ method: opt.method, headers: opt.headers, body: JSON.parse(opt.body) });
    return { ok: !refuse, status: refuse ? 422 : 200, json: async () => (refuse ? { error: "nein" } : {}) };
  },
};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(jsFile, "utf8"), ctx);
const settle = async () => { for (let i = 0; i < 20; i++) await new Promise((r) => setImmediate(r)); };
const click = async (c, key) => { on["wartet-body:click"]({ target: c.buttons[key] }); await settle(); };
(async () => {
  await settle();
  const html = el("wartet-body").innerHTML, before = polls;
  await click(many, "C");
  await click(many, "A");
  await click(many, "B");
  await click(many, "B");
  const pressed = Object.values(many.buttons).slice(0, 3).map((b) => b.attrs["aria-pressed"]);
  many.own.value = "bald";
  on["wartet-body:input"]({ target: many.own });
  refuse = true;
  await click(many, "save");
  const failed = { err: many.err.textContent, text: many.own.value, disabled: many.buttons.save.disabled,
    entry: [entry.err.textContent, entry.buttons.undo.disabled] };
  refuse = false;
  await click(many, "save");
  await click(one, "A: so");
  // Option C is reworded in the file while it is ticked: the redraw drops that tick.
  await click(many, "A");
  await click(many, "C");
  const c2 = many.buttons.C;
  delete many.buttons.C;
  c2.dataset.value = "C neu";
  many.buttons["C neu"] = c2;
  state.decisions.open.find((d) => d.id === "many").optionen[2] = "C neu";
  await click(one, "A: so");
  await click(many, "save");
  one.own.value = "erst nächste Woche";
  on["wartet-body:input"]({ target: one.own });
  await click(one, "later");
  const kept = { text: one.own.value, disabled: one.buttons.later.disabled };
  one.own.value = "";  // the undo redraws the card, the draft fills it again
  await click(one, "undo");
  const undone = { text: one.own.value, disabled: one.buttons.undo.disabled };
  // The box above grew by 40 px: the page follows, and the focus lands on what the click left.
  focused.length = scrolled.length = 0;
  state.decisions.open.find((d) => d.id === "many").frage = "Zwei neu?";
  many.tops = [300, 340];
  await click(many, "save");
  const landed = { focused: [...focused], scrolled: [...scrolled] };
  focused.length = 0;
  document.activeElement = links[1];
  state.decisions.open.find((d) => d.id === "one").frage = "Neu?";  // the reload redraws
  await click(one, "A: so");
  const run = { sent: [...sent], focused: [...focused], polled: polls - before };
  // An answer that is taken back brings back the note and the ticks stored with it.
  await click(many, "A");
  many.own.value = "zwei";
  on["wartet-body:input"]({ target: many.own });
  await click(many, "save");
  one.own.value = many.own.value = "";
  many.buttons.A.attrs["aria-pressed"] = "false";
  await click(entry, "undo");
  await click(one, "undo");
  const back = { one: one.own.value, many: many.own.value, tick: many.buttons.A.attrs["aria-pressed"],
    disabled: [one.buttons.undo.disabled, many.buttons.save.disabled] };
  await click(one, "save");
  const again = sent[sent.length - 1].body;
  console.log(JSON.stringify({ html, ...run, pressed, failed, kept, undone, landed, back, again }));
})();
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_clicks_on_the_page_send_the_answer(tmp_path: Path) -> None:
    path = tmp_path / "_decisions.toml"
    path.write_text(DECISIONS, encoding="utf-8")
    board = _stub_board()
    registry = dd.registry_state(_registry())
    registry["decisions"] = dd.decisions_state(_registry(), path, DECISIONS)
    board.sources["registry"] = dd.Source("registry", 10, lambda: registry)
    state = {**board.state(), "answer_token": "tok"}
    js, state_file, harness = (tmp_path / n for n in ("page.js", "state.json", "click.js"))
    js.write_text(dd._JS.replace("__POLL_MS__", "15000"), encoding="utf-8")
    state_file.write_text(json.dumps(state), encoding="utf-8")
    harness.write_text(_CLICK_HARNESS, encoding="utf-8")
    res = subprocess.run(
        ["node", str(harness), str(js), str(state_file)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    out = json.loads(res.stdout.strip().splitlines()[-1])
    assert out["html"].count('data-act="pick"') == 2
    assert out["html"].count('data-act="toggle"') == 3
    assert out["pressed"] == ["true", "false", "true"]
    assert out["failed"] == {
        "err": "Nicht gespeichert: nein",
        "text": "bald",
        "disabled": False,
        "entry": ["Nicht gespeichert: nein", False],
    }
    bodies = [s["body"] for s in out["sent"]]
    multi = {"id": "many", "optionen": ["C", "A"], "text": "bald"}
    single = {"id": "one", "optionen": ["A: so"], "text": ""}
    reworded = {"id": "many", "optionen": ["A"], "text": ""}
    later = {"id": "one", "later": True}
    noted = {**single, "text": "erst nächste Woche"}
    undo = {"id": "one", "undo": True}
    empty = {"id": "many", "optionen": [], "text": ""}
    assert bodies == [multi, multi, single, single, reworded, later, undo, empty, noted]
    assert out["landed"] == {"focused": ["many"], "scrolled": [40]}
    assert out["kept"] == out["undone"] == {"text": "erst nächste Woche", "disabled": False}
    assert out["focused"] == ["/plan"]  # a focused link has the focus again after the redraw
    note = "erst nächste Woche"
    assert out["back"] == {"one": note, "many": "zwei", "tick": "true", "disabled": [False, False]}
    assert out["again"] == {
        "id": "one",
        "optionen": [],
        "text": note,
    }  # not the option picked before
    assert all(s["method"] == "POST" for s in out["sent"])
    assert all(s["headers"]["X-Dashboard-Token"] == "tok" for s in out["sent"])
    assert out["html"].count('data-act="later"') == 2
    assert out["html"].count("Auswahl speichern</button>") == 1
    assert out["polled"] == 8  # the page reloads after each stored answer
