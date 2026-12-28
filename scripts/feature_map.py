#!/usr/bin/env python3
"""
Feature registry plus a live overlay of which branch or worktree touches which feature.

One registry of everything the app has, builds and plans, and the git state on
top of it: who is working on what right now, and where that work overlaps.

Registry: docs/features/*.toml (one file per top-level area, `[[feature]]`
records). Overlay: every branch not merged into the base branch and every
worktree's uncommitted files, mapped onto features via their `paths` globs.

Usage:
    python scripts/feature_map.py --brief              # short digest (SessionStart hook)
    python scripts/feature_map.py --who <id|path|text> # before touching X: owner, deps, active work
    python scripts/feature_map.py --active             # every open construction site + overlaps
    python scripts/feature_map.py --list [--status S] [--phase P] [--area A] [--release R]
    python scripts/feature_map.py --roadmap [--release R]  # versions plan + progress per version
    python scripts/feature_map.py --mark <testen|getestet|fertig> <id> [<id> ...]
    python scripts/feature_map.py --check              # validate registry (CI) — exit 1 on errors
    python scripts/feature_map.py --coverage           # source files no feature owns
    python scripts/feature_map.py --html [--open]      # interactive mindmap -> tmp/feature-map.html
    python scripts/feature_map.py --json               # dump the full model

Design:
- Stdlib only (tomllib, Python 3.11+). Never imports the app.
- Registry status is authoritative; the git overlay only annotates it.
- Phase (Idee > Geplant > Angefangen > Fertig > Testen > Getestet, + Verworfen)
  is derived: from `status`, and for finished code from the optional `test` key.
- Roadmap: docs/features/_roadmap.toml lists versions (0.1 Alpha ... 1.0, later)
  and their feature ids. One file, so planning never conflicts with the area
  TOMLs other branches edit. A version is "testbar" once all its features are
  on main and "erreicht" once all are tested.
- Decisions: docs/features/_decisions.toml lists questions waiting on the user
  (offen / zurueckgestellt / beantwortet); --check validates it, the dev dashboard
  (scripts/dev_dashboard.py) shows it and takes the answer as a click. So every waiting
  question needs options, and every plan at the approval gate needs a question (`gate`).
- Stacked branches: a commit is attributed to the most established branch that
  contains it (open PR first, then fewest commits ahead), so a branch forked
  from PR #58 shows only its own work, not all of #58.
- Per-branch commit/file lists are cached in the git common dir, keyed by tip
  sha — repeat runs only re-read refs and worktree status.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import subprocess
import sys
import tempfile
import webbrowser
from dataclasses import dataclass, field
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from functools import lru_cache
from pathlib import Path

import pipeline_status as ps
import tomllib

REPO = Path(__file__).resolve().parent.parent
FEATURE_DIR = REPO / "docs" / "features"
META_FILE = FEATURE_DIR / "_meta.toml"
ROADMAP_FILE = FEATURE_DIR / "_roadmap.toml"
DECISIONS_FILE = FEATURE_DIR / "_decisions.toml"
TEMPLATE = REPO / "scripts" / "feature_map_template.html"
DEFAULT_HTML = REPO / "tmp" / "feature-map.html"
RESEARCH_DIR = REPO / "docs" / "research"

STATUSES: dict[str, tuple[str, str]] = {
    "shipped": ("Vorhanden", "auf main, nutzbar"),
    "partial": ("Teilweise", "auf main, aber mit Lücken oder bekannten Bugs"),
    "unmerged": ("Fertig auf Branch", "Code existiert, noch nicht in main"),
    "in_progress": ("In Bau", "wird gerade gebaut"),
    "planned": ("Geplant", "beschlossen / freigegeben, noch nicht begonnen"),
    "research": ("Recherche", "Research-Doc in Arbeit"),
    "idea": ("Idee", "nur Backlog, nichts entschieden"),
    "dropped": ("Verworfen", "bewusst nicht machen, Grund in notes"),
}
# Statuses whose `paths` must exist in the working tree (validated by --check).
LIVE_STATUSES = {"shipped", "partial"}
# Code exists (main or branch): only these carry a `test` tag.
FINISHED_STATUSES = {"shipped", "partial", "unmerged"}

# Lifecycle tag shown per feature. Ordered: the pipeline a feature walks through.
PHASES: dict[str, tuple[str, str]] = {
    "idee": ("Idee", "nur Backlog, nichts entschieden"),
    "geplant": ("Geplant", "Recherche läuft oder beschlossen, noch nicht begonnen"),
    "angefangen": ("Angefangen", "wird gerade gebaut"),
    "fertig": ("Fertig", "Code fertig (main oder Branch), Test-Stand offen"),
    "testen": ("Testen", "muss getestet werden - steht an"),
    "getestet": ("Getestet", "in der echten App / mit echten Daten geprüft, läuft"),
    "verworfen": ("Verworfen", "bewusst nicht machen"),
}
STATUS_PHASE = {
    "idea": "idee",
    "research": "geplant",
    "planned": "geplant",
    "in_progress": "angefangen",
    "dropped": "verworfen",
}
TEST_VALUES = ("testen", "getestet")
# Day precision when known; old evidence often only pins the month.
DATE_RE = re.compile(r"^\d{4}-\d{2}(-\d{2})?$")


def phase_of(status: str, test: str) -> str:
    if status in FINISHED_STATUSES:
        return test if test in TEST_VALUES else "fertig"
    return STATUS_PHASE.get(status, "idee")


# Research-doc filename prefix -> registry statuses consistent with it.
RESEARCH_EXPECT: dict[str, set[str]] = {
    "idea": {"research", "idea"},
    "drafting": {"research"},
    "exploring": {"research"},
    "evaluated": {"research", "partial", "shipped", "unmerged"},
    "draftplan": {"research"},
    "review": {"research"},
    "approvalgate": {"research"},
    "rework": {"research"},
    "parked": {"research", "idea"},
    "accepted": {"planned", "in_progress", "partial", "unmerged"},
    "inprogress": {"in_progress", "partial", "unmerged", "shipped"},
    "blocked": {"in_progress", "planned", "partial"},
    "implemented": {"shipped", "partial"},
    "superseded": {"dropped", "shipped"},
    "abandoned": {"dropped"},
}

FEATURE_KEYS = {
    "id",
    "name",
    "group",
    "status",
    "test",
    "tested",
    "desc",
    "paths",
    "routes",
    "branch",
    "pr",
    "research",
    "depends_on",
    "related",
    "parent",
    "todo",
    "notes",
    "user_part",
    "user_only",
}
# Who has to act on an open feature: derived from `user_part` / `user_only`.
USER_SHARES: dict[str, str] = {
    "claude": "Claude allein",
    "together": "gemeinsam",
    "user": "nur du",
}

# Roadmap: versions in docs/features/_roadmap.toml, in file order.
RELEASE_STAGES: dict[str, str] = {
    "alpha": "Alpha",
    "beta": "Beta",
    "rc": "Release Candidate",
    "release": "Release",
    "later": "Später",
}
RELEASE_KEYS = {"id", "stage", "name", "goal", "features"}
RELEASE_STATES: dict[str, tuple[str, str]] = {
    "erreicht": ("Erreicht", "alle Features getestet"),
    "testbar": ("Testbar", "alle Features auf main - jetzt durchtesten"),
    "offen": ("Im Aufbau", "Features fehlen auf main"),
}
UNPLANNED = "ungeplant"
# Roadmap reads best from done to not started.
ROADMAP_PHASE_ORDER = ("getestet", "testen", "fertig", "angefangen", "geplant", "idee", "verworfen")

ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
RESEARCH_FILE_RE = re.compile(r"^([a-z]+)_(.+?)(?:_\d{4}-\d{2}-\d{2})?\.md$")

# Questions waiting on the user: docs/features/_decisions.toml, `[[decision]]` records.
DECISION_KEYS = {
    "id",
    "frage",
    "optionen",
    "empfehlung",
    "status",
    "antwort",
    "datum",
    "feature",
    "erklaerung",
    "zusammenfassung",
    "mehrfach",
    "gate",
}
DECISION_STATUSES: dict[str, str] = {
    "offen": "Offen",
    "zurueckgestellt": "Zurückgestellt",
    "beantwortet": "Beantwortet",
}
# Not answered yet. "zurueckgestellt" = the user clicked "Später": answerable, but not asked now.
WAITING_STATUSES = ("offen", "zurueckgestellt")
MIN_OPTIONS = 2
GATE_STATE = "approvalgate"
# How an answer at the gate starts -> the only state it moves the plan to. Any other answer
# ("Überarbeiten: ...") may have caused any move.
ANSWER_MOVES_TO = {"freigeben": "accepted", "/approve": "accepted", "nicht bauen": "abandoned"}


# ───────────────────────────────────────────────────────────────────────────
# Model
# ───────────────────────────────────────────────────────────────────────────


@dataclass
class Feature:
    id: str
    name: str
    area: str
    group: str
    status: str
    test: str = ""
    tested: str = ""
    desc: str = ""
    paths: list[str] = field(default_factory=list)
    routes: list[str] = field(default_factory=list)
    branch: str = ""
    pr: int | None = None
    research: str = ""
    depends_on: list[str] = field(default_factory=list)
    related: list[str] = field(default_factory=list)
    parent: str = ""
    todo: list[str] = field(default_factory=list)
    notes: str = ""
    user_part: str = ""
    user_only: bool = False
    source: str = ""
    # derived
    phase: str = ""
    release: str = ""
    research_state: str = ""
    research_path: str = ""
    dependents: list[str] = field(default_factory=list)
    children: list[str] = field(default_factory=list)
    shares: list[str] = field(default_factory=list)
    activity: list[dict] = field(default_factory=list)

    @property
    def user_share(self) -> str:
        """Key of USER_SHARES: who has to act until the feature is done."""
        if self.user_only:
            return "user"
        return "together" if self.user_part else "claude"


@dataclass
class Area:
    id: str
    name: str
    desc: str
    order: int
    source: str
    groups: list[str] = field(default_factory=list)


@dataclass
class Release:
    id: str
    stage: str
    name: str
    goal: str
    features: list[str] = field(default_factory=list)

    def label(self) -> str:
        if self.stage == "later":
            return f"Später - {self.name}"
        return f"{self.id} {RELEASE_STAGES.get(self.stage, self.stage)} - {self.name}"


@dataclass
class Registry:
    meta: dict
    areas: list[Area]
    features: dict[str, Feature]
    errors: list[str]
    warnings: list[str]
    releases: list[Release] = field(default_factory=list)
    unversioned_areas: list[str] = field(default_factory=list)
    decisions: list[dict] = field(default_factory=list)
    # Missing options and gate rules. Apart from `errors`, because --check fails on them but a
    # click on the dev dashboard must be storable all the same.
    question_errors: list[str] = field(default_factory=list)

    def release(self, rid: str) -> Release | None:
        return next((r for r in self.releases if r.id == rid), None)

    def unplanned(self) -> list[Feature]:
        return [
            f
            for f in self.features.values()
            if not f.release and f.status != "dropped" and f.area not in self.unversioned_areas
        ]


def _as_list(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    return [str(v) for v in value]  # type: ignore[union-attr]


def load_registry(decisions_text: str | None = None) -> Registry:
    """The whole registry. `decisions_text` replaces the content of _decisions.toml: the way to
    validate an edit before it is written."""
    errors: list[str] = []
    warnings: list[str] = []
    meta: dict = {}
    if META_FILE.exists():
        meta = tomllib.loads(META_FILE.read_text(encoding="utf-8"))
    areas: list[Area] = []
    features: dict[str, Feature] = {}

    for path in sorted(FEATURE_DIR.glob("*.toml")):
        if path.name.startswith("_"):
            continue
        rel = path.relative_to(REPO).as_posix()
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as e:
            errors.append(f"{rel}: TOML parse error: {e}")
            continue
        head = data.get("area", {})
        area_id = head.get("id") or path.stem
        area = Area(
            id=area_id,
            name=head.get("name", area_id),
            desc=head.get("desc", ""),
            order=int(head.get("order", 99)),
            source=rel,
        )
        areas.append(area)
        for i, raw in enumerate(data.get("feature", [])):
            where = f"{rel} feature #{i + 1}"
            unknown = set(raw) - FEATURE_KEYS
            if unknown:
                errors.append(f"{where}: unknown keys {sorted(unknown)}")
            fid = raw.get("id", "")
            if not fid or not ID_RE.match(fid):
                errors.append(f"{where}: id {fid!r} must be kebab-case")
                continue
            if fid in features:
                errors.append(f"{where}: duplicate id {fid!r} (first in {features[fid].source})")
                continue
            status = raw.get("status", "")
            if status not in STATUSES:
                errors.append(f"{rel} {fid}: status {status!r} not in {list(STATUSES)}")
            for key in ("name", "group"):
                if not raw.get(key):
                    errors.append(f"{rel} {fid}: missing {key!r}")
            if status == "dropped" and not raw.get("notes"):
                warnings.append(f"{rel} {fid}: dropped without a reason in notes")
            test = raw.get("test", "")
            tested = str(raw.get("tested", ""))
            if test and test not in TEST_VALUES:
                errors.append(f"{rel} {fid}: test {test!r} not in {list(TEST_VALUES)}")
            elif test and status not in FINISHED_STATUSES:
                warnings.append(
                    f"{rel} {fid}: test {test!r} ignored while status is {status!r} "
                    "(only for finished code) - remove it or fix the status"
                )
            if tested and not DATE_RE.match(tested):
                errors.append(f"{rel} {fid}: tested {tested!r} must be YYYY-MM-DD or YYYY-MM")
            elif tested and test != "getestet":
                warnings.append(f'{rel} {fid}: tested date without test = "getestet"')
            user_part = raw.get("user_part", "")
            if "user_part" in raw and not (isinstance(user_part, str) and user_part.strip()):
                errors.append(f"{rel} {fid}: user_part must be a non-empty string")
                user_part = ""
            user_only = raw.get("user_only", False)
            if not isinstance(user_only, bool):
                errors.append(f"{rel} {fid}: user_only {user_only!r} must be true or false")
                user_only = False
            elif user_only and not user_part:
                errors.append(f"{rel} {fid}: user_only needs user_part (what the user has to do)")
            pr = raw.get("pr")
            feat = Feature(
                id=fid,
                name=raw.get("name", fid),
                area=area_id,
                group=raw.get("group", "Sonstiges"),
                status=status,
                test=test,
                tested=tested,
                phase=phase_of(status, test),
                desc=raw.get("desc", ""),
                paths=_as_list(raw.get("paths")),
                routes=_as_list(raw.get("routes")),
                branch=raw.get("branch", ""),
                pr=int(pr) if pr not in (None, "") else None,
                research=raw.get("research", ""),
                depends_on=_as_list(raw.get("depends_on")),
                related=_as_list(raw.get("related")),
                parent=raw.get("parent", ""),
                todo=_as_list(raw.get("todo")),
                notes=raw.get("notes", ""),
                user_part=user_part.strip(),
                user_only=user_only,
                source=rel,
            )
            features[fid] = feat
            if feat.group not in area.groups:
                area.groups.append(feat.group)

    areas.sort(key=lambda a: (a.order, a.name))
    seen_area: set[str] = set()
    for a in areas:
        if a.id in seen_area:
            errors.append(f"{a.source}: duplicate area id {a.id!r}")
        seen_area.add(a.id)

    reg = Registry(meta=meta, areas=areas, features=features, errors=errors, warnings=warnings)
    _link(reg)
    _load_roadmap(reg)
    reg.decisions, decision_errors = load_decisions(feature_ids=set(features), text=decisions_text)
    reg.errors.extend(decision_errors)
    reg.question_errors, question_warnings = check_questions(reg.decisions)
    reg.warnings.extend(question_warnings)
    return reg


def question_options(optionen: object, empfehlung: object) -> list[str]:
    """The answers to click for one question; a question without its own gets a yes and a no."""
    own = [o for o in optionen if isinstance(o, str)] if isinstance(optionen, list) else []
    own = list(dict.fromkeys(o for o in own if o.strip()))
    if own:
        return own
    return ["Ja, wie empfohlen" if str(empfehlung or "").strip() else "Ja", "Nein"]


def _gate_stays(path: Path) -> list[tuple[str, str, str]]:
    """(arrived, left, state it left to) of every stay of a plan at the gate, from its Lifecycle;
    the last one is the current stay, `left` = "". A further note at the gate is no new arrival."""
    stays: list[tuple[str, str, str]] = []
    at_gate = False
    for day, state in ps.lifecycle_transitions(path):
        if state == GATE_STATE and not at_gate:
            stays.append((day.isoformat(), "", ""))
        elif state != GATE_STATE and at_gate:
            stays[-1] = (stays[-1][0], day.isoformat(), state)
        at_gate = state == GATE_STATE
    if not at_gate:  # only the file name says so
        last = ps.last_lifecycle_date(path)
        stays.append((last.isoformat() if last else "", "", ""))
    return stays


def gate_plans() -> dict[str, dict]:
    """slug -> {path, since, stays} of every plan waiting for its sign-off. `since` = the day it
    (last) reached the gate, "" when the doc has no date; `stays` see `_gate_stays`."""
    out: dict[str, dict] = {}
    for p in sorted((RESEARCH_DIR / "implement").glob(f"{GATE_STATE}_*.md")):
        m = RESEARCH_FILE_RE.match(p.name)
        if m:
            stays = _gate_stays(p)
            out[m.group(2)] = {"path": p, "since": stays[-1][0], "stays": stays}
    return out


def _moves_to(antwort: str) -> str:
    said = antwort.strip().casefold()
    return next((state for start, state in ANSWER_MOVES_TO.items() if said.startswith(start)), "")


def _answered_since(answers: list[tuple[str, str]], stays: list[tuple[str, str, str]]) -> bool:
    """Is one of the (datum, antwort) in `answers` meant for the current stay at the gate?

    Dates have no time. When the plan left the gate and came back on one day, an answer from that
    day may be the one that sent it away. So each departure uses up the oldest answer from its
    stay that can have caused it: an approval or a "Nicht bauen" sends no plan to rework.
    A date may be YYYY-MM: compare only as far as it goes.
    """
    unused = sorted(answers, key=lambda a: a[0])
    for arrived, left, state in stays[:-1]:
        for a in unused:
            day, antwort = a
            if _moves_to(antwort) not in ("", state):
                continue
            if arrived[: len(day)] <= day <= left[: len(day)]:
                unused.remove(a)
                break
    since = stays[-1][0]
    return any(day >= since[: len(day)] for day, _ in unused)


def unasked_gates(decisions: list[dict], plans: dict[str, dict]) -> list[str]:
    """Plans at the gate no question covers. An answer from before the plan (last) reached the
    gate does not cover it: a reworked plan needs a new question."""
    out: list[str] = []
    for slug, plan in plans.items():
        mine = [d for d in decisions if d["gate"] == slug]
        if any(d["status"] in WAITING_STATUSES for d in mine):
            continue
        answers = [(d["datum"], d["antwort"]) for d in mine if d["status"] == "beantwortet"]
        if not _answered_since(answers, plan["stays"]):
            out.append(slug)
    return out


def check_questions(decisions: list[dict]) -> tuple[list[str], list[str]]:
    """(errors, warnings): can the user answer every question and every plan by a click?"""
    rel = DECISIONS_FILE.name
    errors: list[str] = []
    warnings: list[str] = []
    asked: dict[str, str] = {}
    for d in decisions:
        if d["status"] not in WAITING_STATUSES:
            continue
        options = {o.strip() for o in d["optionen"]} - {""}
        if len(options) < MIN_OPTIONS:
            errors.append(
                f"{rel} {d['id']}: {len(options)} different optionen, an open question needs at "
                f"least {MIN_OPTIONS} to click"
            )
        if d["gate"] and asked.setdefault(d["gate"], d["id"]) != d["id"]:
            errors.append(
                f"{rel} {d['id']}: gate {d['gate']!r} already has the waiting question "
                f"{asked[d['gate']]!r}, one is enough"
            )
    research = _research_index()
    if not research:  # checkout without docs/research: nothing to compare with
        return errors, warnings
    plans = gate_plans()
    for d in decisions:
        slug = d["gate"]
        if not slug:
            continue
        waiting = d["status"] in WAITING_STATUSES
        if slug not in research and slug not in plans:
            errors.append(f"{rel} {d['id']}: gate {slug!r} is no research doc")
        elif waiting and slug not in plans:
            errors.append(
                f"{rel} {d['id']}: gate {slug!r} is not in {GATE_STATE}_ (now "
                f"{research[slug][0]}_), so the question is stale"
            )
    unasked = unasked_gates(decisions, plans)
    for slug in unasked:
        errors.append(
            f"{rel}: plan {slug!r} is in {GATE_STATE}_ without a question: add a [[decision]] "
            f'with gate = "{slug}" and optionen (it got there '
            f"{plans[slug]['since'] or 'without a date'}, an older answer does not count)"
        )
    for slug in plans:
        mine = [d for d in decisions if d["gate"] == slug]
        if slug not in unasked and all(d["status"] == "beantwortet" for d in mine):
            latest = max(reversed(mine), key=lambda d: d["datum"])
            warnings.append(
                f"{rel} {latest['id']}: answered, but plan {slug!r} is still in {GATE_STATE}_ "
                "(answer not carried out yet)"
            )
    return errors, warnings


def load_decisions(
    path: Path | None = None, feature_ids: set[str] | None = None, text: str | None = None
) -> tuple[list[dict], list[str]]:
    """User decisions + validation errors. Order: open, set aside, answered; plan sign-offs lead
    the first two groups, file order inside.

    `text`: check this content instead of what is on disk at `path`.
    """
    path = path or DECISIONS_FILE
    if text is None and not path.exists():
        return [], []
    try:
        rel = path.relative_to(REPO).as_posix()
    except ValueError:
        rel = path.name
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8") if text is None else text)
    except tomllib.TOMLDecodeError as e:
        return [], [f"{rel}: TOML parse error: {e}"]
    errors: list[str] = []
    items: list[dict] = []
    seen: set[str] = set()
    for i, raw in enumerate(data.get("decision", [])):
        where = f"{rel} decision #{i + 1}"
        unknown = set(raw) - DECISION_KEYS
        if unknown:
            errors.append(f"{where}: unknown keys {sorted(unknown)}")
        did = raw.get("id", "")
        if not isinstance(did, str) or not ID_RE.match(did):
            errors.append(f"{where}: id {did!r} must be kebab-case")
            continue
        if did in seen:
            errors.append(f"{where}: duplicate id {did!r}")
            continue
        seen.add(did)
        status = raw.get("status", "")
        if status not in DECISION_STATUSES:
            errors.append(f"{rel} {did}: status {status!r} not in {list(DECISION_STATUSES)}")
        frage = str(raw.get("frage", "")).strip()
        if not frage:
            errors.append(f"{rel} {did}: missing 'frage'")
        antwort = str(raw.get("antwort", "")).strip()
        if status == "beantwortet" and not antwort:
            errors.append(f"{rel} {did}: status 'beantwortet' needs 'antwort'")
        datum = str(raw.get("datum", ""))
        if not DATE_RE.match(datum):
            errors.append(f"{rel} {did}: datum {datum!r} must be YYYY-MM-DD or YYYY-MM")
        optionen = raw.get("optionen", [])
        if not isinstance(optionen, list) or not all(isinstance(o, str) for o in optionen):
            errors.append(f"{rel} {did}: optionen must be a list of strings")
            optionen = []
        mehrfach = raw.get("mehrfach", False)
        if not isinstance(mehrfach, bool):
            errors.append(f"{rel} {did}: mehrfach {mehrfach!r} must be true or false")
            mehrfach = False
        feature = str(raw.get("feature", ""))
        if feature and feature_ids is not None and feature not in feature_ids:
            errors.append(f"{rel} {did}: feature -> unknown id {feature!r}")
        items.append(
            {
                "id": did,
                "frage": frage,
                "erklaerung": str(raw.get("erklaerung", "")).strip(),
                "zusammenfassung": str(raw.get("zusammenfassung", "")).strip(),
                "optionen": optionen,
                "mehrfach": mehrfach,
                "empfehlung": str(raw.get("empfehlung", "")).strip(),
                "status": status,
                "antwort": antwort,
                "datum": datum,
                "feature": feature,
                "gate": str(raw.get("gate", "")).strip(),
            }
        )
    rank = {s: i for i, s in enumerate(WAITING_STATUSES)}
    items.sort(
        key=lambda d: (rank.get(d["status"], len(rank)), d["status"] in rank and not d["gate"])
    )
    return items, errors


def _load_roadmap(reg: Registry) -> None:
    if not ROADMAP_FILE.exists():
        return
    rel = ROADMAP_FILE.relative_to(REPO).as_posix()
    try:
        data = tomllib.loads(ROADMAP_FILE.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as e:
        reg.errors.append(f"{rel}: TOML parse error: {e}")
        return
    area_ids = {a.id for a in reg.areas}
    reg.unversioned_areas = _as_list(data.get("unversioned_areas"))
    for a in reg.unversioned_areas:
        if a not in area_ids:
            reg.errors.append(f"{rel}: unversioned_areas -> unknown area {a!r}")
    for i, raw in enumerate(data.get("release", [])):
        where = f"{rel} release #{i + 1}"
        unknown = set(raw) - RELEASE_KEYS
        if unknown:
            reg.errors.append(f"{where}: unknown keys {sorted(unknown)}")
        rid = str(raw.get("id", ""))
        if not rid or rid == UNPLANNED:
            reg.errors.append(f"{where}: id {rid!r} missing or reserved")
            continue
        if reg.release(rid):
            reg.errors.append(f"{where}: duplicate release id {rid!r}")
            continue
        stage = raw.get("stage", "")
        if stage not in RELEASE_STAGES:
            reg.errors.append(f"{rel} {rid}: stage {stage!r} not in {list(RELEASE_STAGES)}")
        r = Release(id=rid, stage=stage, name=raw.get("name", rid), goal=raw.get("goal", ""))
        for fid in _as_list(raw.get("features")):
            f = reg.features.get(fid)
            if f is None:
                reg.errors.append(f"{rel} {rid}: unknown feature id {fid!r}")
                continue
            if f.release:
                reg.errors.append(f"{rel} {rid}: {fid!r} already planned for {f.release!r}")
                continue
            if f.status == "dropped":
                reg.warnings.append(f"{rel} {rid}: {fid!r} is dropped - take it out of the plan")
            f.release = rid
            r.features.append(fid)
        reg.releases.append(r)
    order = {r.id: i for i, r in enumerate(reg.releases)}
    for f in reg.features.values():
        if not f.release:
            continue
        for d in f.depends_on:
            dep = reg.features.get(d)
            if dep is None or dep.status == "dropped" or dep.area in reg.unversioned_areas:
                continue
            if not dep.release:
                reg.warnings.append(
                    f"{rel} {f.id} ({f.release}) needs {d!r}, which is in no release"
                )
            elif order[dep.release] > order[f.release]:
                reg.warnings.append(
                    f"{rel} {f.id} ({f.release}) needs {d!r}, planned later ({dep.release})"
                )


def release_summary(reg: Registry, r: Release) -> dict:
    """Progress of one release: phase counts, merge blockers, unbuilt features, state."""
    feats = [reg.features[i] for i in r.features]
    phases: dict[str, int] = {}
    for f in feats:
        phases[f.phase] = phases.get(f.phase, 0) + 1
    by_branch: dict[str, list[str]] = {}
    for f in feats:
        if f.status == "unmerged":
            key = f"PR #{f.pr}" if f.pr else (f.branch or "Branch unbekannt")
            by_branch.setdefault(key, []).append(f.id)
    unbuilt = [f.id for f in feats if f.status not in FINISHED_STATUSES and f.status != "dropped"]
    on_main = sum(1 for f in feats if f.status in LIVE_STATUSES)
    tested = phases.get("getestet", 0)
    if not feats:
        # Milestone without own features (1.0): reached once everything before it is.
        before = reg.releases[: reg.releases.index(r)] if r in reg.releases else []
        done = all(
            release_summary(reg, p)["state"] == "erreicht" for p in before if p.stage != "later"
        )
        state = "erreicht" if done else "offen"
    elif tested == len(feats):
        state = "erreicht"
    elif on_main == len(feats):
        state = "testbar"
    else:
        state = "offen"
    return {
        "total": len(feats),
        "phases": phases,
        "tested": tested,
        "on_main": on_main,
        "on_branch": sum(len(v) for v in by_branch.values()),
        "by_branch": dict(sorted(by_branch.items(), key=lambda kv: -len(kv[1]))),
        "unbuilt": unbuilt,
        # Disjoint bar segments: tested wins over where the code sits.
        "bar": {
            "getestet": tested,
            "main": sum(1 for f in feats if f.status in LIVE_STATUSES and f.phase != "getestet"),
            "branch": sum(1 for f in feats if f.status == "unmerged" and f.phase != "getestet"),
            "offen": len(unbuilt),
        },
        "state": state,
    }


def current_release(reg: Registry) -> Release | None:
    """First non-'later' release that is not reached yet."""
    for r in reg.releases:
        if r.stage != "later" and release_summary(reg, r)["state"] != "erreicht":
            return r
    return None


def _research_index() -> dict[str, tuple[str, str]]:
    """slug -> (state, repo-relative path) for every research doc on disk."""
    out: dict[str, tuple[str, str]] = {}
    for sub in ("research", "implement", "archived"):
        for p in sorted((RESEARCH_DIR / sub).glob("*.md")):
            m = RESEARCH_FILE_RE.match(p.name)
            if m:
                out[m.group(2)] = (m.group(1), p.relative_to(REPO).as_posix())
    return out


def _link(reg: Registry) -> None:
    feats = reg.features
    research = _research_index()
    for f in feats.values():
        for key in ("depends_on", "related"):
            for target in getattr(f, key):
                if target not in feats:
                    reg.errors.append(f"{f.source} {f.id}: {key} -> unknown id {target!r}")
                elif target == f.id:
                    reg.errors.append(f"{f.source} {f.id}: {key} points at itself")
        if f.parent:
            if f.parent not in feats:
                reg.errors.append(f"{f.source} {f.id}: parent -> unknown id {f.parent!r}")
            else:
                feats[f.parent].children.append(f.id)
        if f.research:
            hit = research.get(f.research)
            if hit is None:
                # Docs that live only on an unmerged branch are fine for non-live work.
                if f.status in LIVE_STATUSES:
                    reg.warnings.append(
                        f"{f.source} {f.id}: research slug {f.research!r} not found on disk"
                    )
            else:
                f.research_state, f.research_path = hit
                ok = RESEARCH_EXPECT.get(f.research_state)
                if ok and f.status not in ok:
                    reg.warnings.append(
                        f"{f.source} {f.id}: status {f.status!r} but research doc is "
                        f"{f.research_state}_ (expected one of {sorted(ok)})"
                    )
    for f in feats.values():
        for target in f.depends_on:
            if target in feats:
                feats[target].dependents.append(f.id)
    # Cycles in parent chains break the mindmap tree.
    for f in feats.values():
        seen = {f.id}
        cur = f.parent
        while cur and cur in feats:
            if cur in seen:
                reg.errors.append(f"{f.source} {f.id}: parent cycle via {cur!r}")
                break
            seen.add(cur)
            cur = feats[cur].parent


# ───────────────────────────────────────────────────────────────────────────
# Path matching
# ───────────────────────────────────────────────────────────────────────────


@lru_cache(maxsize=4096)
def _glob_re(pattern: str) -> re.Pattern[str]:
    pattern = pattern.strip().replace("\\", "/")
    if pattern.endswith("/"):
        pattern += "**"
    out = []
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif c == "*":
            out.append("[^/]*")
            i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(c))
            i += 1
    return re.compile("^" + "".join(out) + "$")


def path_matches(path: str, pattern: str) -> bool:
    if not any(c in pattern for c in "*?["):
        return path.startswith(pattern) if pattern.endswith("/") else path == pattern
    return bool(_glob_re(pattern).match(path))


def _any_match(path: str, patterns: list[str]) -> bool:
    return any(path_matches(path, p) for p in patterns)


def _test_subject(path: str) -> str | None:
    """tests/test_library_format_swap.py -> 'library_format_swap'; X.test.js -> 'X'."""
    name = path.rsplit("/", 1)[-1]
    if path.startswith("tests/") and name.startswith("test_") and name.endswith(".py"):
        return name[5:-3]
    m = re.match(r"^(.+?)\.test\.(?:m?js|jsx)$", name)
    if m:
        return m.group(1)
    return None


class Mapper:
    """Maps repo file paths onto feature ids."""

    def __init__(self, reg: Registry) -> None:
        self.reg = reg
        self.hubs = _as_list(reg.meta.get("hubs"))
        self.ignore = _as_list(reg.meta.get("ignore"))
        self.research_slugs = {f.research: f.id for f in reg.features.values() if f.research}
        self.stems: dict[str, set[str]] = {}
        for f in reg.features.values():
            for p in f.paths:
                stem = p.rstrip("/").rsplit("/", 1)[-1].split(".", 1)[0]
                if stem and "*" not in stem:
                    self.stems.setdefault(stem, set()).add(f.id)

    def is_hub(self, path: str) -> bool:
        return _any_match(path, self.hubs)

    def is_ignored(self, path: str) -> bool:
        return _any_match(path, self.ignore)

    def features_for(self, path: str) -> set[str]:
        hits = {f.id for f in self.reg.features.values() if _any_match(path, f.paths)}
        if hits:
            return hits
        if path.startswith("docs/research/"):
            m = RESEARCH_FILE_RE.match(path.rsplit("/", 1)[-1])
            slug = m.group(2) if m else path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
            if slug in self.research_slugs:
                return {self.research_slugs[slug]}
        subject = _test_subject(path)
        if subject:
            best = ""
            for stem in self.stems:
                if subject.startswith(stem) and len(stem) > len(best):
                    best = stem
            if best:
                return set(self.stems[best])
        return set()


# ───────────────────────────────────────────────────────────────────────────
# Git overlay
# ───────────────────────────────────────────────────────────────────────────


def _git(*args: str, cwd: Path = REPO, timeout: int = 30) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {res.stderr.strip()[:200]}")
    return res.stdout


def _cache_path() -> Path | None:
    try:
        common = _git("rev-parse", "--git-common-dir").strip()
    except (RuntimeError, OSError, subprocess.TimeoutExpired):
        return None
    p = Path(common)
    if not p.is_absolute():
        p = REPO / p
    return p / "feature-map-cache.json"


def _load_cache() -> dict:
    p = _cache_path()
    if p and p.exists():
        with contextlib.suppress(OSError, json.JSONDecodeError):
            return json.loads(p.read_text(encoding="utf-8"))
    return {}


def _save_cache(cache: dict) -> None:
    used = cache.pop("_used", set())
    cache["commits"] = {k: v for k, v in cache.get("commits", {}).items() if k in used}
    p = _cache_path()
    if not p:
        return
    # Temp file + rename: the SessionStart --brief of another session or the dev dashboard
    # (rewrites it on every sites refresh) never reads a half-written file.
    tmp: Path | None = None
    try:
        fd, name = tempfile.mkstemp(prefix=f"{p.name}.", suffix=".tmp", dir=p.parent)
        tmp = Path(name)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(cache))
        os.replace(tmp, p)
    except OSError:
        if tmp is not None:
            with contextlib.suppress(OSError):
                tmp.unlink()


def _commits(base: str, tip: str, cache: dict) -> list[tuple[str, list[str]]]:
    key = f"{base}..{tip}"
    store = cache.setdefault("commits", {})
    cache.setdefault("_used", set()).add(key)
    if key in store:
        return [(c, files) for c, files in store[key]]
    out = _git("log", "--no-merges", "--name-only", "--format=@@%H", f"{base}..{tip}")
    commits: list[tuple[str, list[str]]] = []
    for line in out.splitlines():
        if line.startswith("@@"):
            commits.append((line[2:], []))
        elif line.strip() and commits:
            commits[-1][1].append(line.strip())
    store[key] = commits
    return commits


def _open_prs(cache: dict, max_age: float) -> dict[str, int]:
    """headRefName -> PR number. Cached `max_age` seconds; gh failures fall back to the cache."""
    now = datetime.now(UTC).timestamp()
    entry = cache.get("prs")
    if entry and now - entry.get("at", 0) < max_age:
        return entry.get("data", {})
    try:
        res = subprocess.run(
            [
                "gh",
                "pr",
                "list",
                "--state",
                "open",
                "--limit",
                "100",
                "--json",
                "number,headRefName",
            ],
            cwd=REPO,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=12,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return entry.get("data", {}) if entry else {}
    if res.returncode != 0:
        return entry.get("data", {}) if entry else {}
    data = {pr["headRefName"]: pr["number"] for pr in json.loads(res.stdout or "[]")}
    cache["prs"] = {"at": now, "data": data}
    return data


@dataclass
class Site:
    """One construction site: an unmerged branch and/or a worktree."""

    name: str
    tip: str
    kind: str  # branch | remote | detached
    last: str = ""
    ahead: int = 0
    pr: int | None = None
    worktree: str = ""
    current: bool = False
    unpushed: int = 0
    commits: list[tuple[str, list[str]]] = field(default_factory=list)
    own_commits: int = 0
    files: set[str] = field(default_factory=set)
    dirty: set[str] = field(default_factory=set)
    features: dict[str, list[str]] = field(default_factory=dict)
    hubs: list[str] = field(default_factory=list)
    unmapped: list[str] = field(default_factory=list)
    stale: bool = False
    parked: bool = False
    answers: int = 0  # decisions answered in this worktree (dev dashboard), not committed

    def label(self) -> str:
        bits = [self.name]
        if self.pr:
            bits.append(f"PR#{self.pr}")
        if self.current:
            bits.append("(dieser Checkout)")
        elif self.worktree and not self.name.endswith(f"[{self.worktree}]"):
            bits.append(f"[{self.worktree}]")
        return " ".join(bits)


def _worktrees() -> list[dict]:
    out = _git("worktree", "list", "--porcelain")
    items: list[dict] = []
    cur: dict = {}
    for line in [*out.splitlines(), ""]:
        if not line:
            if cur:
                items.append(cur)
            cur = {}
            continue
        key, _, val = line.partition(" ")
        cur[key] = val or True
    return items


def _uncommitted_answers(worktree: Path, dirty: set[str]) -> int:
    rel = DECISIONS_FILE.relative_to(REPO).as_posix()
    if rel not in dirty:
        return 0
    try:
        diff = _git("diff", "-U0", "HEAD", "--", rel, cwd=worktree)
    except (RuntimeError, OSError, subprocess.SubprocessError):
        return 0
    return len(
        re.findall(r"""^\+status\s*=\s*["'](?:beantwortet|zurueckgestellt)["']""", diff, re.M)
    )


def _dirty_files(path: Path) -> set[str]:
    try:
        out = _git("status", "--porcelain=v1", "--untracked-files=normal", cwd=path, timeout=20)
    except (RuntimeError, OSError, subprocess.TimeoutExpired):
        return set()
    files: set[str] = set()
    for line in out.splitlines():
        p = line[3:].strip().strip('"')
        if " -> " in p:
            p = p.split(" -> ", 1)[1]
        if p:
            files.add(p.replace("\\", "/"))
    return files


def collect_sites(
    reg: Registry, mapper: Mapper, pr_max_age: float, prs: dict[str, int] | None = None
) -> tuple[list[Site], str]:
    """`prs` (headRefName -> PR number) skips the gh lookup - for callers that already have it."""
    base_name = reg.meta.get("base", "main")
    try:
        base = _git("rev-parse", "--verify", f"{base_name}^{{commit}}").strip()
    except RuntimeError:
        base = _git("rev-parse", "--verify", f"origin/{base_name}^{{commit}}").strip()
    skip = [
        *_as_list(reg.meta.get("skip_branches")),
        base_name,
        f"origin/{base_name}",
        "origin/HEAD",
    ]
    parked = _as_list(reg.meta.get("parked_branches"))
    stale_days = int(reg.meta.get("stale_days", 30))
    cache = _load_cache()
    if prs is None:
        prs = _open_prs(cache, pr_max_age)

    refs = _git(
        "for-each-ref",
        f"--no-merged={base}",
        "--format=%(refname)%09%(objectname)%09%(committerdate:short)",
        "refs/heads",
        "refs/remotes",
    )
    local: dict[str, tuple[str, str]] = {}
    remote: dict[str, tuple[str, str]] = {}
    for line in refs.splitlines():
        ref, tip, date = line.split("\t")
        if ref.startswith("refs/heads/"):
            local[ref[len("refs/heads/") :]] = (tip, date)
        elif ref.startswith("refs/remotes/origin/"):
            remote[ref[len("refs/remotes/origin/") :]] = (tip, date)

    def skipped(name: str) -> bool:
        return any(fnmatchcase(name, pat) for pat in skip)

    sites: dict[str, Site] = {}
    for name in sorted(set(local) | set(remote)):
        if skipped(name) or skipped(f"origin/{name}"):
            continue
        lt, rt = local.get(name), remote.get(name)
        if lt and rt and lt[0] != rt[0]:
            lc = {c for c, _ in _commits(base, lt[0], cache)}
            rc = {c for c, _ in _commits(base, rt[0], cache)}
            if rc <= lc:
                site = Site(name, lt[0], "branch", lt[1], unpushed=len(lc - rc))
            elif lc <= rc:
                site = Site(name, rt[0], "remote", rt[1])
            else:
                sites[f"origin/{name}"] = Site(f"origin/{name}", rt[0], "remote", rt[1])
                site = Site(name, lt[0], "branch", lt[1], unpushed=len(lc - rc))
        elif lt:
            site = Site(name, lt[0], "branch", lt[1], unpushed=-1 if not rt else 0)
        else:
            assert rt is not None
            site = Site(name, rt[0], "remote", rt[1])
        site.pr = prs.get(name)
        sites[site.name] = site

    try:
        current_top = Path(_git("rev-parse", "--show-toplevel").strip()).resolve()
    except RuntimeError:
        current_top = REPO
    worktrees = _worktrees()
    main_root = Path(str(worktrees[0]["worktree"])).resolve() if worktrees else REPO
    for wt in worktrees:
        if wt.get("prunable") or wt.get("bare"):
            continue
        path = Path(str(wt["worktree"]))
        if not path.exists():
            continue
        try:
            rel = path.resolve().relative_to(main_root).as_posix()
        except ValueError:
            rel = path.name
        rel = rel if rel not in ("", ".") else "Haupt-Checkout"
        branch = str(wt.get("branch", "")).removeprefix("refs/heads/")
        head = str(wt.get("HEAD", ""))
        site = sites.get(branch) if branch else None
        dirty = _dirty_files(path)
        if site is None:
            if branch == base_name or not head:
                if not dirty:
                    continue
                site = Site(f"{base_name} [{rel}]", head, "branch")
            elif branch:
                # Branch already merged into base: only uncommitted work counts.
                if not dirty:
                    continue
                site = Site(branch, head, "branch")
            else:
                ahead = _git("rev-list", "--count", f"{base}..{head}").strip()
                if ahead == "0" and not dirty:
                    continue
                site = Site(f"detached@{head[:7]}", head, "detached")
                with contextlib.suppress(RuntimeError):
                    site.last = _git("log", "-1", "--format=%cs", head).strip()
                # Several worktrees can sit detached on one commit: each stays its own site.
                for tag in (rel, path.as_posix()):
                    if site.name in sites:
                        site.name = f"detached@{head[:7]} [{tag}]"
            sites[site.name] = site
        site.worktree = rel
        site.dirty = dirty
        site.answers = _uncommitted_answers(path, dirty)
        site.current = path.resolve() == current_top

    ordered = list(sites.values())
    for s in ordered:
        s.commits = _commits(base, s.tip, cache)
        s.ahead = len(s.commits)
    # Most established first: open PR, then fewest commits ahead (a parent has
    # fewer commits than the branches stacked on it).
    ordered.sort(key=lambda s: (s.pr is None, s.ahead, s.name))
    claimed: set[str] = set()
    for s in ordered:
        own = [(c, files) for c, files in s.commits if c not in claimed]
        claimed.update(c for c, _ in s.commits)
        s.own_commits = len(own)
        for _, files in own:
            s.files.update(files)

    today = datetime.now(UTC).date()
    result: list[Site] = []
    for s in ordered:
        touched = s.files | s.dirty
        if not touched and not s.own_commits:
            continue
        for path in sorted(touched):
            if mapper.is_ignored(path):
                continue
            if mapper.is_hub(path):
                s.hubs.append(path)
                continue
            hits = mapper.features_for(path)
            if not hits:
                s.unmapped.append(path)
            for fid in hits:
                s.features.setdefault(fid, []).append(path)
        if s.last:
            with contextlib.suppress(ValueError):
                age = (today - datetime.strptime(s.last, "%Y-%m-%d").date()).days
                s.stale = age > stale_days and not s.dirty
        if any(fnmatchcase(s.name, pat) for pat in parked) and not s.dirty:
            s.parked = s.stale = True
        result.append(s)

    _save_cache(cache)
    result.sort(key=lambda s: s.last or "", reverse=True)
    result.sort(key=lambda s: (s.stale, not s.dirty))
    return result, base


def attach_activity(reg: Registry, sites: list[Site]) -> dict[str, list[str]]:
    """Fill Feature.activity; return feature id -> live site names when >= 2 (overlaps)."""
    for s in sites:
        for fid, files in s.features.items():
            reg.features[fid].activity.append(
                {
                    "site": s.name,
                    "pr": s.pr,
                    "files": len(files),
                    "dirty": len(set(files) & s.dirty),
                    "stale": s.stale,
                    "last": s.last,
                }
            )
    overlaps: dict[str, list[str]] = {}
    for f in reg.features.values():
        live = [a["site"] for a in f.activity if not a["stale"]]
        if len(live) >= 2:
            overlaps[f.id] = live
    return overlaps


def compute_shares(reg: Registry, tracked: list[str]) -> None:
    """Features whose paths resolve to the same tracked file share code."""
    owners: dict[str, set[str]] = {}
    for f in reg.features.values():
        for path in tracked:
            if _any_match(path, f.paths):
                owners.setdefault(path, set()).add(f.id)
    for ids in owners.values():
        if len(ids) < 2:
            continue
        for fid in ids:
            for other in ids:
                if other != fid and other not in reg.features[fid].shares:
                    reg.features[fid].shares.append(other)


def tracked_files() -> list[str]:
    try:
        out = _git("ls-files", "--cached", "--others", "--exclude-standard")
        return [p for p in out.splitlines() if p]
    except (RuntimeError, OSError, subprocess.TimeoutExpired):
        return []


# ───────────────────────────────────────────────────────────────────────────
# Commands
# ───────────────────────────────────────────────────────────────────────────


def _counts(reg: Registry) -> dict[str, int]:
    counts = dict.fromkeys(STATUSES, 0)
    for f in reg.features.values():
        if f.status in counts:
            counts[f.status] += 1
    return counts


def _fmt_counts(reg: Registry, skip_zero: bool = True) -> str:
    return " | ".join(
        f"{n} {STATUSES[s][0]}" for s, n in _counts(reg).items() if n or not skip_zero
    )


def _fmt_phases(reg: Registry) -> str:
    counts = dict.fromkeys(PHASES, 0)
    for f in reg.features.values():
        counts[f.phase] = counts.get(f.phase, 0) + 1
    return " | ".join(f"{n} {PHASES[p][0]}" for p, n in counts.items() if n)


def _phase_label(f: Feature) -> str:
    label = PHASES.get(f.phase, (f.phase,))[0]
    return f"{label} {f.tested}" if f.phase == "getestet" and f.tested else label


def _n(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def _site_line(s: Site, reg: Registry, limit: int = 6) -> str:
    feats = sorted(s.features, key=lambda fid: -len(s.features[fid]))
    shown = ", ".join(feats[:limit]) + (f" +{len(feats) - limit}" if len(feats) > limit else "")
    extra = []
    if s.own_commits:
        extra.append(_n(s.own_commits, "eigener Commit", "eigene Commits"))
    if s.dirty:
        extra.append(f"{len(s.dirty)} uncommitted")
    if s.unpushed > 0:
        extra.append(f"{s.unpushed} ungepusht")
    elif s.unpushed < 0:
        extra.append("nie gepusht")
    if s.last:
        extra.append(s.last)
    return f"  {s.label()} ({', '.join(extra)}) -> {shown or '(keine kartierten Features)'}"


def _answers_line(sites: list[Site]) -> str:
    """Answers the user clicked in the dev dashboard that no session has committed yet."""
    hits = [f"{s.worktree or s.name} ({s.answers})" for s in sites if s.answers]
    if not hits:
        return ""
    return (
        f"Antworten des Users, noch in keinem Commit: {', '.join(hits)} -> git diff "
        "docs/features/_decisions.toml dort, per PR übernehmen (.claude/commands/devboard.md)"
    )


def cmd_brief(reg: Registry, sites: list[Site], overlaps: dict[str, list[str]]) -> None:
    print(f"Feature-Map ({len(reg.features)} Features, docs/features/): {_fmt_counts(reg)}")
    print(f"Phasen: {_fmt_phases(reg)}")
    live = [s for s in sites if not s.stale]
    stale = [s for s in sites if s.stale and not s.parked]
    parked = [s for s in sites if s.parked]
    if live:
        print("Aktive Baustellen (nicht in main):")
        for s in live[:12]:
            print(_site_line(s, reg, limit=5))
        if len(live) > 12:
            print(f"  ... +{len(live) - 12} weitere (--active)")
    if stale or parked:
        days = reg.meta.get("stale_days", 30)
        print(
            f"Liegengeblieben (>{days} Tage): {len(stale)} Branches, "
            f"geparkt (Backups): {len(parked)} - Details: --active"
        )
    if answers := _answers_line(sites):
        print(answers)
    if overlaps:
        items = [f"{fid} <- {' + '.join(names)}" for fid, names in list(overlaps.items())[:6]]
        print("Überschneidungen: " + "; ".join(items))
    if reg.releases:
        print(_roadmap_line(reg))
    if reg.errors:
        print(f"Registry-Fehler: {len(reg.errors)} (python scripts/feature_map.py --check)")
    print(
        "Regel: vor Arbeit an X -> python scripts/feature_map.py --who <id|pfad|text>; "
        "Status in docs/features/<area>.toml im selben Commit pflegen (.claude/rules/feature-map.md)."
    )


def cmd_active(reg: Registry, sites: list[Site], overlaps: dict[str, list[str]]) -> None:
    if answers := _answers_line(sites):
        print(f"{answers}\n")
    for title, group in (
        ("Aktive Baustellen", [s for s in sites if not s.stale]),
        ("Liegengeblieben", [s for s in sites if s.stale and not s.parked]),
        ("Geparkt (Backups)", [s for s in sites if s.parked]),
    ):
        if not group:
            continue
        print(f"{title}:")
        for s in group:
            print(_site_line(s, reg, limit=10))
            if s.hubs:
                print(f"      Hub-Dateien: {', '.join(s.hubs[:6])}")
            if s.unmapped:
                more = f" +{len(s.unmapped) - 5}" if len(s.unmapped) > 5 else ""
                print(f"      nicht kartiert: {', '.join(s.unmapped[:5])}{more}")
        print()
    if overlaps:
        print("Überschneidungen (Feature von >= 2 aktiven Baustellen berührt):")
        for fid, names in overlaps.items():
            print(f"  {fid}: {' + '.join(names)}")


def _release_of(reg: Registry, f: Feature) -> str:
    r = reg.release(f.release) if f.release else None
    if r:
        return r.label()
    return "nicht versioniert" if f.area in reg.unversioned_areas else "ungeplant"


def _roadmap_line(reg: Registry) -> str:
    cur = current_release(reg)
    unplanned = len(reg.unplanned())
    tail = f" | {unplanned} ungeplant" if unplanned else ""
    if cur is None:
        return f"Roadmap: alle Versionen erreicht{tail} (--roadmap)"
    s = release_summary(reg, cur)
    bits = [f"{s['tested']}/{s['total']} getestet"]
    if s["on_branch"]:
        bits.append(f"{s['on_branch']} noch auf Branch")
    if s["unbuilt"]:
        bits.append(f"{len(s['unbuilt'])} nicht gebaut")
    state = RELEASE_STATES[s["state"]][0]
    return f"Roadmap: aktuell {cur.label()} [{state}] - {', '.join(bits)}{tail} (--roadmap)"


def _bar(s: dict, width: int = 24) -> str:
    total = max(s["total"], 1)
    b = s["bar"]
    cells = [round(width * b[k] / total) for k in ("getestet", "main", "branch")]
    cells.append(max(width - sum(cells), 0))
    return "".join(ch * n for ch, n in zip("█▓▒░", cells, strict=True))[:width]


def _release_block(reg: Registry, r: Release, cur: Release | None, detail: bool) -> None:
    s = release_summary(reg, r)
    mark = ">" if cur is r else " "
    if r.stage == "later":
        print(f"{mark} {r.label()}  ({s['total']} Features)")
    else:
        state = RELEASE_STATES[s["state"]][0].upper()
        print(f"{mark} {r.label():<44} {_bar(s)}  {s['tested']}/{s['total']} getestet  {state}")
    if r.goal:
        print(f"    Ziel: {r.goal}")
    if not s["total"]:
        if r.stage != "later":
            print(
                "    Meilenstein ohne eigene Features: erreicht, wenn alle Versionen davor erreicht sind."
            )
        print()
        return
    order = list(ROADMAP_PHASE_ORDER)
    counts = " · ".join(
        f"{n} {PHASES[p][0]}"
        for p, n in sorted(s["phases"].items(), key=lambda kv: order.index(kv[0]))
    )
    branch = f"  | {s['on_branch']} noch auf Branch" if s["on_branch"] else ""
    print(f"    {counts}{branch}")
    if r.stage != "later" and s["state"] == "offen":
        need = [f"{key} mergen ({len(ids)})" for key, ids in s["by_branch"].items()]
        if s["unbuilt"]:
            need.append(f"bauen: {', '.join(s['unbuilt'])}")
        print(f"    Bis testbar: {'; '.join(need)}")
    if detail:
        feats = [reg.features[i] for i in r.features]
        for p in order:
            rows = [f for f in feats if f.phase == p]
            if not rows:
                continue
            print(f"    {PHASES[p][0]} ({len(rows)})")
            for f in rows:
                where = ""
                if f.status == "unmerged":
                    where = f"  [Branch {f'PR #{f.pr}' if f.pr else f.branch}]"
                elif f.status == "partial":
                    where = "  [Teilweise]"
                print(f"      {f.id:<40} {f.name}{where}")
    print()


def cmd_roadmap(reg: Registry, release: str | None) -> int:
    if not reg.releases:
        print(f"Keine Roadmap - {ROADMAP_FILE.relative_to(REPO).as_posix()} anlegen.")
        return 1
    cur = current_release(reg)
    unplanned = reg.unplanned()
    if release:
        if release == UNPLANNED:
            print(f"Ungeplant ({len(unplanned)}) - in {ROADMAP_FILE.name} einer Version zuordnen:")
            for f in unplanned:
                print(f"  {f.id:<40} [{_phase_label(f)}] {f.name}")
            return 0
        r = reg.release(release)
        if r is None:
            ids = ", ".join([x.id for x in reg.releases] + [UNPLANNED])
            print(f"Version {release!r} unbekannt - vorhanden: {ids}")
            return 1
        _release_block(reg, r, cur, detail=True)
        return 0
    print(
        f"Roadmap - {reg.meta.get('title', '')}  "
        "(█ getestet  ▓ auf main  ▒ auf Branch  ░ nicht gebaut; > = aktuelle Version)\n"
    )
    for r in reg.releases:
        _release_block(reg, r, cur, detail=False)
    if unplanned:
        print(f"Ungeplant: {len(unplanned)} Features -> --roadmap --release {UNPLANNED}")
    if reg.unversioned_areas:
        names = [a.name for a in reg.areas if a.id in reg.unversioned_areas]
        n = sum(1 for f in reg.features.values() if f.area in reg.unversioned_areas)
        print(f"Nicht versioniert (Werkzeuge): {', '.join(names)} ({n} Features)")
    print("Details einer Version: python scripts/feature_map.py --roadmap --release <id>")
    return 0


def _feature_block(reg: Registry, f: Feature) -> None:
    area = next((a.name for a in reg.areas if a.id == f.area), f.area)
    status = STATUSES.get(f.status, (f.status,))[0]
    print(f"{f.id} - {f.name}  [{_phase_label(f)} / {status}]  {area} > {f.group}")
    if f.desc:
        print(f"  {f.desc}")
    if reg.releases:
        print(f"  Version:  {_release_of(reg, f)}")
    if f.user_part:
        print(f"  Dein Teil: {f.user_part}{' (nur du)' if f.user_only else ''}")
    if f.paths:
        print(f"  Dateien:  {', '.join(f.paths)}")
    if f.routes:
        print(f"  Routen:   {', '.join(f.routes)}")
    if f.branch or f.pr:
        print(f"  Branch:   {f.branch or '-'}{f'  PR#{f.pr}' if f.pr else ''}")
    if f.research:
        state = f"{f.research_state}_" if f.research_state else "nur auf Branch"
        print(f"  Research: {f.research} ({state}) {f.research_path}")
    if f.parent:
        print(f"  Teil von: {f.parent}")
    if f.children:
        print(f"  Teile:    {', '.join(f.children)}")
    if f.depends_on:
        print(f"  Braucht:  {', '.join(f.depends_on)}")
    if f.dependents:
        print(f"  Gebraucht von: {', '.join(f.dependents)}")
    if f.related:
        print(f"  Verwandt: {', '.join(f.related)}")
    if f.shares:
        print(f"  Teilt Dateien mit: {', '.join(sorted(f.shares))}")
    if f.todo:
        print("  Offen:")
        for t in f.todo:
            print(f"    - {t}")
    if f.notes:
        print(f"  Notiz:    {f.notes}")
    if f.activity:
        print("  Aktive Arbeit:")
        for a in f.activity:
            flag = " (liegengeblieben)" if a["stale"] else ""
            pr = f" PR#{a['pr']}" if a["pr"] else ""
            dirty = f", {a['dirty']} uncommitted" if a["dirty"] else ""
            print(f"    {a['site']}{pr}: {a['files']} Dateien{dirty}, {a['last']}{flag}")
        live = [a for a in f.activity if not a["stale"]]
        if len(live) >= 2:
            print("  !! Mehrere Baustellen berühren dieses Feature - vor Änderungen abstimmen.")


def cmd_who(reg: Registry, mapper: Mapper, query: str) -> int:
    q = query.strip().replace("\\", "/").removeprefix("./")
    feats = reg.features
    if q in feats:
        hits = [feats[q]]
    else:
        by_path = mapper.features_for(q) if ("/" in q or "." in q) else set()
        if not by_path and "/" in q:
            prefix = q.rstrip("/") + "/"
            by_path = {
                f.id for f in feats.values() if any(p.startswith(prefix) or p == q for p in f.paths)
            }
        if by_path:
            hits = [feats[i] for i in sorted(by_path)]
            if mapper.is_hub(q):
                print(f"{q} ist eine Hub-Datei (gehört keinem Feature allein).")
        else:
            low = q.lower()
            hits = [
                f
                for f in feats.values()
                if low in f.id or low in f.name.lower() or low in f.desc.lower()
            ]
    if not hits:
        if mapper.is_hub(q):
            print(
                f"{q} ist eine Hub-Datei (gehört keinem Feature allein) - Änderungen dort "
                "mit den aktiven Baustellen abstimmen (--active)."
            )
            return 0
        print(f"Kein Feature passt zu {query!r}. Neu? -> in docs/features/<area>.toml anlegen.")
        return 1
    if len(hits) > 4:
        print(f"{len(hits)} Treffer - genauer fragen oder id nehmen:")
        for f in hits[:40]:
            print(f"  {f.id:<40} [{_phase_label(f)}] {f.name}")
        return 0
    for f in hits:
        _feature_block(reg, f)
        print()
    return 0


def cmd_list(
    reg: Registry,
    status: str | None,
    phase: str | None,
    area: str | None,
    release: str | None = None,
) -> None:
    for a in reg.areas:
        if area and a.id != area:
            continue
        rows = [
            f
            for f in reg.features.values()
            if f.area == a.id
            and (not status or f.status == status)
            and (not phase or f.phase == phase)
            and (not release or (f.release or UNPLANNED) == release)
        ]
        if not rows:
            continue
        print(f"## {a.name} ({a.id})")
        for g in a.groups:
            grows = [f for f in rows if f.group == g]
            if not grows:
                continue
            print(f"  {g}")
            for f in grows:
                mark = " *" if f.activity else ""
                print(
                    f"    {f.id:<42} {_phase_label(f):<20} {STATUSES[f.status][0]:<18} {f.name}{mark}"
                )
        print()


def check_errors(reg: Registry, tracked: list[str]) -> list[str]:
    """Every error a changed _decisions.toml may not have. --check fails on these and on
    `reg.question_errors`."""
    errors = list(reg.errors)
    tracked_set = set(tracked)
    for f in reg.features.values():
        for p in f.paths:
            if f.status in LIVE_STATUSES and not any(path_matches(t, p) for t in tracked_set):
                errors.append(
                    f"{f.source} {f.id}: path {p!r} matches no tracked file (status {f.status})"
                )
    return errors


def cmd_check(reg: Registry, tracked: list[str]) -> int:
    errors = [*check_errors(reg, tracked), *reg.question_errors]
    warnings = list(reg.warnings)
    for w in warnings:
        print(f"warn: {w}")
    for e in errors:
        print(f"ERROR: {e}")
    print(
        f"{len(reg.features)} features, {len(reg.areas)} areas, {len(reg.releases)} releases, "
        f"{len(reg.unplanned())} unplanned, {len(reg.decisions)} decisions, "
        f"{len(errors)} errors, {len(warnings)} warnings"
    )
    return 1 if errors else 0


MARK_VALUES = ("testen", "getestet", "fertig")
_TEST_LINE_RE = re.compile(r"^(test|tested)\s*=")
_ID_LINE_RE = re.compile(r'^id\s*=\s*"([^"]+)"')


def set_test_tag(text: str, fid: str, value: str, today: str) -> str | None:
    """Rewrite the `test`/`tested` lines of one `[[feature]]` block. None = id not found."""
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines()
    start = next(
        (i for i, ln in enumerate(lines) if (m := _ID_LINE_RE.match(ln)) and m.group(1) == fid),
        None,
    )
    if start is None:
        return None
    while start > 0 and lines[start].strip() != "[[feature]]":
        start -= 1
    end = start + 1
    while end < len(lines) and not lines[end].startswith("["):
        end += 1
    block = [ln for ln in lines[start:end] if not _TEST_LINE_RE.match(ln)]
    add = []
    if value in TEST_VALUES:
        add.append(f'test = "{value}"')
    if value == "getestet":
        add.append(f'tested = "{today}"')
    anchor = next((i for i, ln in enumerate(block) if ln.startswith("status")), 1)
    block[anchor + 1 : anchor + 1] = add
    out = lines[:start] + block + lines[end:]
    return nl.join(out) + (nl if text.endswith(("\n", "\r\n")) else "")


def cmd_mark(reg: Registry, value: str, ids: list[str]) -> int:
    if value not in MARK_VALUES:
        print(f"Wert {value!r} unbekannt - erlaubt: {', '.join(MARK_VALUES)}")
        return 1
    today = datetime.now().strftime("%Y-%m-%d")
    rc = 0
    for fid in ids:
        f = reg.features.get(fid)
        if f is None:
            print(f"{fid}: unbekannte id (python scripts/feature_map.py --who {fid})")
            rc = 1
            continue
        if f.status not in FINISHED_STATUSES:
            print(
                f"{fid}: Status {STATUSES[f.status][0]!r} - Test-Tag gibt es erst für fertigen Code "
                "(erst status auf shipped/partial/unmerged setzen)"
            )
            rc = 1
            continue
        path = REPO / f.source
        with path.open(encoding="utf-8", newline="") as fh:
            text = fh.read()
        new = set_test_tag(text, fid, value, today)
        if new is None:
            print(f"{fid}: Block in {f.source} nicht gefunden")
            rc = 1
            continue
        if new != text:
            with path.open("w", encoding="utf-8", newline="") as fh:
                fh.write(new)
        old = _phase_label(f)
        f.test = value if value in TEST_VALUES else ""
        f.tested = today if value == "getestet" else ""
        f.phase = phase_of(f.status, f.test)
        print(f"{fid}: {old} -> {_phase_label(f)}  ({f.source})")
    return rc


def cmd_coverage(reg: Registry, mapper: Mapper, tracked: list[str]) -> None:
    globs = _as_list(reg.meta.get("coverage"))
    pool = [p for p in tracked if _any_match(p, globs) and not mapper.is_hub(p)]
    missing = [p for p in pool if not mapper.features_for(p)]
    pct = 100 * (len(pool) - len(missing)) / max(len(pool), 1)
    print(
        f"Abdeckung: {len(pool) - len(missing)}/{len(pool)} Quelldateien einem Feature zugeordnet ({pct:.0f} %)"
    )
    by_dir: dict[str, list[str]] = {}
    for p in missing:
        by_dir.setdefault(p.rsplit("/", 1)[0], []).append(p.rsplit("/", 1)[-1])
    for d in sorted(by_dir):
        print(f"  {d}/: {', '.join(sorted(by_dir[d]))}")


def build_model(
    reg: Registry, sites: list[Site], overlaps: dict[str, list[str]], base: str
) -> dict:
    head = ""
    with contextlib.suppress(RuntimeError):
        head = _git("rev-parse", "--abbrev-ref", "HEAD").strip()
    return {
        "title": reg.meta.get("title", "Feature Map"),
        "generated": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "base": reg.meta.get("base", "main"),
        "base_sha": base[:9],
        "head": head,
        "statuses": [{"id": k, "label": v[0], "hint": v[1]} for k, v in STATUSES.items()],
        "phases": [{"id": k, "label": v[0], "hint": v[1]} for k, v in PHASES.items()],
        "areas": [
            {"id": a.id, "name": a.name, "desc": a.desc, "groups": a.groups, "source": a.source}
            for a in reg.areas
        ],
        "features": {
            f.id: {
                k: v
                for k, v in f.__dict__.items()
                if v not in ("", None, [], False)
                or k in ("id", "name", "status", "phase", "area", "group")
            }
            for f in reg.features.values()
        },
        "sites": [
            {
                "name": s.name,
                "label": s.label(),
                "kind": s.kind,
                "pr": s.pr,
                "worktree": s.worktree,
                "current": s.current,
                "last": s.last,
                "ahead": s.ahead,
                "own": s.own_commits,
                "unpushed": s.unpushed,
                "dirty": sorted(s.dirty),
                "stale": s.stale,
                "parked": s.parked,
                "features": {k: v for k, v in sorted(s.features.items())},
                "hubs": s.hubs,
                "unmapped": s.unmapped,
            }
            for s in sites
        ],
        "overlaps": overlaps,
        "releases": [
            {
                "id": r.id,
                "stage": r.stage,
                "stage_label": RELEASE_STAGES.get(r.stage, r.stage),
                "name": r.name,
                "goal": r.goal,
                "features": r.features,
                **release_summary(reg, r),
            }
            for r in reg.releases
        ],
        "release_states": [
            {"id": k, "label": v[0], "hint": v[1]} for k, v in RELEASE_STATES.items()
        ],
        "current_release": (cur.id if (cur := current_release(reg)) else ""),
        "unversioned_areas": reg.unversioned_areas,
        "decisions": reg.decisions,
        "errors": reg.errors,
        "warnings": reg.warnings,
    }


def cmd_html(model: dict, out: Path, open_it: bool) -> None:
    template = TEMPLATE.read_text(encoding="utf-8")
    payload = json.dumps(model, ensure_ascii=False).replace("</", "<\\/")
    html = template.replace("/*__FEATURE_MAP_DATA__*/null", payload)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    print(f"Mindmap: {out}")
    if open_it:
        webbrowser.open(out.resolve().as_uri())


def main(argv: list[str] | None = None) -> int:
    with contextlib.suppress(AttributeError):
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--brief", action="store_true", help="short digest for the SessionStart hook")
    mode.add_argument("--who", metavar="QUERY", help="feature id, file path or free text")
    mode.add_argument("--active", action="store_true", help="all construction sites + overlaps")
    mode.add_argument("--list", action="store_true", help="registry as text tree")
    mode.add_argument("--check", action="store_true", help="validate registry, exit 1 on errors")
    mode.add_argument("--coverage", action="store_true", help="source files no feature owns")
    mode.add_argument(
        "--html", nargs="?", const=str(DEFAULT_HTML), metavar="OUT", help="write mindmap"
    )
    mode.add_argument("--json", action="store_true", help="dump model as JSON")
    mode.add_argument(
        "--roadmap",
        action="store_true",
        help="versions plan + progress (docs/features/_roadmap.toml)",
    )
    mode.add_argument(
        "--mark",
        nargs="+",
        metavar="WERT_ODER_ID",
        help="set test tag: --mark <testen|getestet|fertig> <id> [<id> ...] (edits the TOML)",
    )
    ap.add_argument(
        "--open", action="store_true", help="open the mindmap in the browser (with --html)"
    )
    ap.add_argument("--status", choices=list(STATUSES), help="filter for --list")
    ap.add_argument("--phase", choices=list(PHASES), help="filter for --list")
    ap.add_argument("--area", help="filter for --list")
    ap.add_argument(
        "--release",
        metavar="ID",
        help=f"one version for --roadmap / filter for --list ('{UNPLANNED}' = no version)",
    )
    ap.add_argument("--no-git", action="store_true", help="skip the git overlay")
    ap.add_argument(
        "--no-gh", action="store_true", help="skip the gh PR lookup (cached PRs still used)"
    )
    args = ap.parse_args(argv)

    if args.brief:
        # Runs as a SessionStart hook: never fail the session, never print a traceback.
        try:
            reg = load_registry()
            mapper = Mapper(reg)
            sites, _ = collect_sites(reg, mapper, pr_max_age=24 * 3600)
            overlaps = attach_activity(reg, sites)
            cmd_brief(reg, sites, overlaps)
        except Exception as e:  # hook must stay silent-safe
            print(f"Feature-Map: Overlay nicht verfügbar ({type(e).__name__}: {e})")
        return 0

    reg = load_registry()
    mapper = Mapper(reg)
    if args.check:
        return cmd_check(reg, tracked_files())
    if args.mark:
        if len(args.mark) < 2:
            ap.error("--mark needs a value and at least one id")
        return cmd_mark(reg, args.mark[0], args.mark[1:])
    if args.coverage:
        cmd_coverage(reg, mapper, tracked_files())
        return 0
    if args.roadmap:
        return cmd_roadmap(reg, args.release)

    sites: list[Site] = []
    overlaps: dict[str, list[str]] = {}
    base = ""
    if not args.no_git:
        sites, base = collect_sites(reg, mapper, pr_max_age=float("inf") if args.no_gh else 600)
        overlaps = attach_activity(reg, sites)

    if args.who:
        compute_shares(reg, tracked_files())
        return cmd_who(reg, mapper, args.who)
    if args.active:
        cmd_active(reg, sites, overlaps)
        return 0
    if args.list:
        cmd_list(reg, args.status, args.phase, args.area, args.release)
        return 0

    compute_shares(reg, tracked_files())
    model = build_model(reg, sites, overlaps, base)
    if args.json:
        print(json.dumps(model, ensure_ascii=False, indent=1))
        return 0
    cmd_html(model, Path(args.html or DEFAULT_HTML), args.open)
    if reg.errors:
        print(f"{len(reg.errors)} Registry-Fehler - python scripts/feature_map.py --check")
    return 0


if __name__ == "__main__":
    sys.exit(main())
