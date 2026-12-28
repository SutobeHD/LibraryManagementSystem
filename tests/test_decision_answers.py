"""scripts/decision_answers.py: answers from the dev dashboard land in _decisions.toml and
change nothing but the one entry. Every test works on a temp copy, never on the repo file."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
import tomllib

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import decision_answers as da  # noqa: E402
import feature_map as fm  # noqa: E402

TODAY = "2026-12-23"
SAMPLE = """# Kopf-Kommentar, bleibt

[[decision]]
id = "single"
frage = "Eins?"
optionen = [
  "A: so",  # Kommentar in der Liste
  "B: [anders] mit = und #",
]
empfehlung = "status = offen wäre falsch"
status = "offen"   # Kommentar hinter dem Status
datum = 2026-12-01
feature = "x"

# ── Trenner ──

[[decision]]
id = "multi"
frage = "Zwei?"
optionen = ["A", "B", "C"]
mehrfach = true
status = 'offen'
antwort = ""
datum = "2026-12-02"

[[decision]]
id = "task"
frage = "Drei?"
status = "offen"
datum = "2026-12-03"
# letzter Kommentar
"""


def _ok(*_texts: str) -> None:
    """Stands for a passing feature_map check."""


@pytest.fixture
def sample(tmp_path: Path) -> Path:
    path = tmp_path / "_decisions.toml"
    path.write_bytes(SAMPLE.encode("utf-8"))
    return path


def _entry(path: Path, did: str) -> dict:
    entries = tomllib.loads(path.read_bytes().decode("utf-8"))["decision"]
    return next(e for e in entries if e["id"] == did)


def test_single_answer_changes_only_its_own_lines(sample: Path) -> None:
    assert da.record_answer(sample, "single", ["A: so"], "", TODAY, _ok) == "A: so"
    expected = SAMPLE.replace(
        'status = "offen"   # Kommentar hinter dem Status\ndatum = 2026-12-01\n',
        'antwort = "A: so"\nstatus = "beantwortet"   # Kommentar hinter dem Status\n'
        f'datum = "{TODAY}"\n',
    )
    assert sample.read_bytes() == expected.encode("utf-8")


def test_multi_answer_keeps_the_option_order_and_takes_a_note(sample: Path) -> None:
    da.record_answer(sample, "multi", ["C", "A"], "  nur bis 1.0 ", TODAY, _ok)
    entry = _entry(sample, "multi")
    assert entry["antwort"] == "A; C - Anmerkung: nur bis 1.0"
    assert (entry["status"], entry["datum"]) == ("beantwortet", TODAY)


@pytest.mark.parametrize(
    "text", ['Zeile 1\nZeile "2" \\ Ende', "ä € 🎧 \x7f \t'''\"\"\"", "#x = 1"]
)
def test_free_text_round_trips_and_leaves_the_rest(sample: Path, text: str) -> None:
    da.record_answer(sample, "task", [], text, TODAY, _ok)
    assert _entry(sample, "task")["antwort"] == text.strip()
    before, after = SAMPLE.split("\n"), sample.read_bytes().decode("utf-8").split("\n")
    head = before.index('id = "task"') + 2
    assert after[:head] == before[:head] and after[-2:] == before[-2:]
    assert len(after) == len(before) + 1


def test_crlf_file_stays_crlf(sample: Path) -> None:
    raw = SAMPLE.replace("\n", "\r\n").encode("utf-8")
    sample.write_bytes(raw)
    da.record_answer(sample, "single", ["A: so"], "", TODAY, _ok)
    new = sample.read_bytes()
    assert new.count(b"\n") == new.count(b"\r\n") == raw.count(b"\n") + 1
    da.undo_answer(sample, "single", SAMPLE, _ok)
    assert sample.read_bytes() == raw


@pytest.mark.parametrize(
    ("did", "options", "text", "code"),
    [
        ("nope", ["A: so"], "", 404),
        ("single", ["Z"], "", 409),
        ("single", ["A: so", "B: [anders] mit = und #"], "", 400),
        ("single", [], "   ", 400),
        ("single", "A: so", "", 400),
        ("single", [1], "", 400),
        ("single", [], None, 400),
        ("task", [], "x" * (da.MAX_TEXT + 1), 400),
        ("task", [], "\ud800", 400),
    ],
)
def test_bad_answers_are_refused_and_write_nothing(
    sample: Path, did: str, options: object, text: object, code: int
) -> None:
    with pytest.raises(da.AnswerError) as e:
        da.record_answer(sample, did, options, text, TODAY, _ok)
    assert e.value.code == code
    assert sample.read_bytes() == SAMPLE.encode("utf-8")


def test_an_answered_decision_is_not_overwritten(sample: Path) -> None:
    da.record_answer(sample, "single", ["A: so"], "", TODAY, _ok)
    stored = sample.read_bytes()
    with pytest.raises(da.AnswerError) as e:
        da.record_answer(sample, "single", [], "anders", TODAY, _ok)
    assert e.value.code == 409 and sample.read_bytes() == stored


def test_a_layout_the_line_edit_cannot_handle_is_refused(sample: Path) -> None:
    odd = SAMPLE.replace("datum = 2026-12-01", 'datum = """2026-12-01"""')
    sample.write_bytes(odd.encode("utf-8"))
    with pytest.raises(da.AnswerError) as e:
        da.record_answer(sample, "single", ["A: so"], "", TODAY, _ok)
    assert e.value.code == 422 and sample.read_bytes() == odd.encode("utf-8")


def test_a_file_that_changed_meanwhile_is_kept(sample: Path) -> None:
    def checkout_moves(*_text: str) -> None:
        sample.write_bytes(b"# neuer Stand\n")

    with pytest.raises(da.AnswerError) as e:
        da.record_answer(sample, "single", ["A: so"], "", TODAY, checkout_moves)
    assert e.value.code == 409 and sample.read_bytes() == b"# neuer Stand\n"
    assert [p.name for p in sample.parent.iterdir()] == ["_decisions.toml"]


def test_undo_restores_head_and_only_while_uncommitted(sample: Path) -> None:
    da.record_answer(sample, "single", ["A: so"], "", TODAY, _ok)
    da.record_answer(sample, "task", [], "ja", TODAY, _ok)
    text = sample.read_text(encoding="utf-8")
    assert da.pending_answers(text, SAMPLE) == {"single": True, "task": True}
    assert da.pending_answers(text, text) == {}
    with pytest.raises(da.AnswerError):  # committed
        da.undo_answer(sample, "single", text, _ok)
    with pytest.raises(da.AnswerError):  # git not readable
        da.undo_answer(sample, "single", None, _ok)
    da.undo_answer(sample, "single", SAMPLE, _ok)
    assert _entry(sample, "single")["status"] == "offen"
    assert _entry(sample, "task")["antwort"] == "ja"
    da.undo_answer(sample, "task", SAMPLE, _ok)
    assert sample.read_bytes() == SAMPLE.encode("utf-8")


def test_the_real_check_accepts_a_copy_and_rejects_a_broken_registry(tmp_path: Path) -> None:
    raw = fm.DECISIONS_FILE.read_bytes()
    path = tmp_path / "_decisions.toml"
    # Own entries: the real ones get answered and must not decide whether this test passes.
    extra = "".join(
        f'\n[[decision]]\nid = "{i}"\nfrage = "?"\nstatus = "offen"\ndatum = "2026-12-01"\n'
        for i in ("test-only", "test-only-bad-date")
    )
    path.write_bytes(raw + extra.encode("utf-8"))
    da.record_answer(path, "test-only", [], "ja", TODAY)
    assert path.read_bytes().startswith(raw)
    assert _entry(path, "test-only")["antwort"] == "ja"

    # An edit that adds an error is refused and writes nothing.
    before = path.read_bytes()
    with pytest.raises(da.AnswerError) as e:
        da.record_answer(path, "test-only-bad-date", [], "ja", "gestern")
    assert e.value.code == 422 and "gestern" in str(e.value)
    assert path.read_bytes() == before
    assert fm.DECISIONS_FILE.read_bytes() == raw


def test_an_old_error_does_not_block_a_click(sample: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fm, "tracked_files", list)
    head = SAMPLE.replace("datum = 2026-12-01", 'datum = "bald"')  # and feature "x" is unknown
    sample.write_bytes(head.encode())
    da.record_answer(sample, "task", ["Ja"], "", TODAY)  # the errors are in another entry
    da.undo_answer(sample, "task", head)
    da.postpone(sample, "single", TODAY)  # in the entry itself
    da.undo_answer(sample, "single", head)  # brings back what is committed
    assert sample.read_bytes() == head.encode()


# ── "Später" and ready-made answers ────────────────────────────────────────


def test_later_changes_only_its_own_lines_and_can_be_answered(sample: Path) -> None:
    da.postpone(sample, "single", TODAY, _ok)
    later = SAMPLE.replace(
        'status = "offen"   # Kommentar hinter dem Status\ndatum = 2026-12-01\n',
        f'status = "zurueckgestellt"   # Kommentar hinter dem Status\ndatum = "{TODAY}"\n',
    )
    assert sample.read_bytes().decode() == later
    assert da.pending_answers(later, SAMPLE) == {"single": True}
    with pytest.raises(da.AnswerError) as e:
        da.postpone(sample, "single", TODAY, _ok)
    assert e.value.code == 409 and sample.read_bytes().decode() == later

    da.record_answer(sample, "single", ["A: so"], "", "2026-12-24", _ok)
    entry = _entry(sample, "single")
    assert (entry["status"], entry["antwort"], entry["datum"]) == (
        "beantwortet",
        "A: so",
        "2026-12-24",
    )
    with pytest.raises(da.AnswerError):
        da.postpone(sample, "single", TODAY, _ok)  # answered: "Später" comes too late
    da.undo_answer(sample, "single", SAMPLE, _ok)
    assert sample.read_bytes() == SAMPLE.encode()


def test_later_keeps_an_empty_antwort_and_undo_restores_head(sample: Path) -> None:
    da.postpone(sample, "multi", TODAY, _ok)
    assert _entry(sample, "multi")["antwort"] == ""
    da.undo_answer(sample, "multi", SAMPLE, _ok)
    assert sample.read_bytes() == SAMPLE.encode()


def test_an_answer_to_a_committed_later_goes_back_to_later(sample: Path) -> None:
    head = da.set_later(SAMPLE, "task", TODAY)
    sample.write_bytes(head.encode())
    assert da.pending_answers(head, head) == {}
    with pytest.raises(da.AnswerError) as e:
        da.undo_answer(sample, "task", head, _ok)  # nothing changed since the commit
    assert e.value.code == 409
    da.record_answer(sample, "task", ["Nein"], "", TODAY, _ok)
    assert da.pending_answers(sample.read_text(encoding="utf-8"), head) == {"task": True}
    da.undo_answer(sample, "task", head, _ok)
    assert sample.read_bytes().decode() == head
    # A reworded question is the edit of a session, not a click.
    assert da.pending_answers(head.replace("Drei?", "Drei!"), head) == {}


def test_a_question_without_options_gets_ready_ones(sample: Path) -> None:
    assert fm.question_options(["A"], "x") == ["A"]
    assert fm.question_options([], "so machen") == ["Ja, wie empfohlen", "Nein"]
    assert fm.question_options(None, "") == ["Ja", "Nein"]
    with pytest.raises(da.AnswerError) as e:
        da.record_answer(sample, "task", ["Ja, wie empfohlen"], "", TODAY, _ok)
    assert e.value.code == 409  # it has no recommendation
    assert da.record_answer(sample, "task", ["Ja"], "bald", TODAY, _ok) == "Ja - Anmerkung: bald"
    with pytest.raises(da.AnswerError) as e:
        da.compose_answer({"mehrfach": True, "optionen": []}, ["Ja", "Nein"], "")
    assert e.value.code == 400


# ── approval gates: every plan has a question, every question has options ───

GATE_DAY = "2026-12-10"


def _question(did: str, status: str = "offen", datum: str = GATE_DAY, **keys: str) -> str:
    antwort = keys.pop("antwort", "Freigeben")
    lines = [f'id = "{did}"', 'frage = "?"', f'status = "{status}"', f'datum = "{datum}"']
    if status == "beantwortet":
        lines.append(f'antwort = "{antwort}"')
    options = keys.pop("optionen", '["Freigeben", "Nicht bauen"]')
    lines.append(f"optionen = {options}")
    lines += [f'{k} = "{v}"' for k, v in keys.items()]
    return "[[decision]]\n" + "\n".join(lines) + "\n"


def _plan(root: Path, name: str, *steps: str) -> None:
    """A research doc; a step is "<day>" (at the gate) or "<day> <other state>"."""
    folder = root / "research" / ("research" if name.startswith("exploring") else "implement")
    folder.mkdir(parents=True, exist_ok=True)
    moves = [[*s.split(), "approvalgate"][:2] for s in steps]
    life = "".join(f"- {day} — `implement/{state}_` — x\n" for day, state in moves)
    (folder / f"{name}.md").write_text(f"# T\n\n## Lifecycle\n\n{life}", encoding="utf-8")


@pytest.fixture
def gates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    _load(tmp_path, monkeypatch, "")
    _plan(tmp_path, "approvalgate_plan", "2026-11-01", "2026-12-08 rework", GATE_DAY)
    _plan(tmp_path, "exploring_early", "2026-11-01")
    return tmp_path


@pytest.mark.parametrize(
    ("text", "error", "warning"),
    [
        (_question("q", gate="plan"), "", ""),
        (_question("q", "zurueckgestellt", gate="plan"), "", ""),
        (_question("q", "beantwortet", gate="plan"), "", "not carried out yet"),
        (_question("q", "beantwortet", "2026-12", gate="plan"), "", "not carried out yet"),
        ("", "'plan' is in approvalgate_ without a question", ""),
        # Reworked and back at the gate: the old answer does not count, a new question does.
        (_question("q", "beantwortet", "2026-12-09", gate="plan"), "without a question", ""),
        (
            _question("q", "beantwortet", "2026-11-01", gate="plan") + _question("r", gate="plan"),
            "",
            "",
        ),
        (_question("q", gate="plan") + _question("r", gate="nope"), "'nope' is no research", ""),
        (_question("q", gate="plan") + _question("r", gate="early"), "question is stale", ""),
        (
            _question("q", gate="plan") + _question("r", "zurueckgestellt", gate="early"),
            "question is stale",
            "",
        ),
        (_question("q", gate="plan") + _question("r", "beantwortet", gate="early"), "", ""),
        (_question("q", gate="plan", optionen="[]"), "0 different optionen", ""),
        (
            _question("q", "zurueckgestellt", gate="plan", optionen='["A"]'),
            "1 different optionen",
            "",
        ),
        (_question("q", gate="plan", optionen='["Ja", "Ja "]'), "1 different optionen", ""),
        (_question("q", gate="plan", optionen='["", " "]'), "0 different optionen", ""),
        (_question("q", "beantwortet", gate="plan", optionen="[]"), "", "not carried out yet"),
        (
            _question("q", gate="plan") + _question("r", "zurueckgestellt", gate="plan"),
            "already has the waiting question 'q'",
            "",
        ),
    ],
)
def test_check_enforces_options_and_gate_questions(
    gates: Path, capsys: pytest.CaptureFixture[str], text: str, error: str, warning: str
) -> None:
    reg = fm.load_registry(decisions_text=text)
    assert reg.errors == []
    assert len(reg.question_errors) == (1 if error else 0)
    assert error in "".join(reg.question_errors)
    assert len(reg.warnings) == (1 if warning else 0) and warning in "".join(reg.warnings)
    assert fm.cmd_check(reg, []) == (1 if error else 0)
    out = capsys.readouterr().out
    assert ("ERROR: " in out) is bool(error) and ("warn: " in out) is bool(warning)


TWO_DAYS = ["2026-11-01", "2026-12-09 rework", "2026-12-09", f"{GATE_DAY} rework", GATE_DAY]


@pytest.mark.parametrize(
    ("steps", "answers", "asked"),
    [
        # Rejected in the morning, back at the gate the same day: the rejection does not count.
        (["2026-11-01", f"{GATE_DAY} rework", GATE_DAY], [GATE_DAY], False),
        (["2026-11-01", f"{GATE_DAY} rework", GATE_DAY], ["2026-12-09"], False),
        # ... the answer to the new question does, on that day or later.
        (["2026-11-01", f"{GATE_DAY} rework", GATE_DAY], ["2026-12-09", GATE_DAY], True),
        (["2026-11-01", f"{GATE_DAY} rework", GATE_DAY], [GATE_DAY, GATE_DAY], True),
        (["2026-11-01", f"{GATE_DAY} rework", GATE_DAY], ["2026-12-11"], True),
        # ... and so does an approval, even when no answer sent the plan to rework.
        (["2026-11-01", f"{GATE_DAY} rework", GATE_DAY], [f"{GATE_DAY} Freigeben"], True),
        (["2026-11-01", f"{GATE_DAY} rework", GATE_DAY], [f"{GATE_DAY} Freigeben - ok"], True),
        (["2026-11-01", f"{GATE_DAY} rework", GATE_DAY], [f"{GATE_DAY} freigeben"], True),
        (["2026-11-01", f"{GATE_DAY} rework", GATE_DAY], [f"{GATE_DAY} /approve"], True),
        # "Nicht bauen" drops a plan, it never sends it to rework either.
        (["2026-11-01", f"{GATE_DAY} rework", GATE_DAY], [f"{GATE_DAY} Nicht bauen"], True),
        # An answer that was carried out is used up when the plan comes back.
        (["2026-11-01", f"{GATE_DAY} accepted", GATE_DAY], [f"{GATE_DAY} Freigeben"], False),
        (["2026-11-01", f"{GATE_DAY} accepted", GATE_DAY], [f"{GATE_DAY} /approve"], False),
        (["2026-11-01", f"{GATE_DAY} abandoned", GATE_DAY], [f"{GATE_DAY} Nicht bauen"], False),
        # Reworked on two days running: each answer sent the plan away once.
        (TWO_DAYS, ["2026-12-09", GATE_DAY], False),
        (TWO_DAYS, ["2026-12-09", GATE_DAY, GATE_DAY], True),
        (TWO_DAYS, ["2026-12-09", GATE_DAY, f"{GATE_DAY} Freigeben"], True),
        (TWO_DAYS, ["2026-12-09", GATE_DAY, "2026-12-11"], True),
        # Twice on one day.
        ([GATE_DAY, f"{GATE_DAY} rework", GATE_DAY] * 2, [GATE_DAY], False),
        ([f"{GATE_DAY} rework", GATE_DAY] * 3, [GATE_DAY] * 2, False),
        ([f"{GATE_DAY} rework", GATE_DAY] * 3, [GATE_DAY] * 3, True),
        # Reworked before it ever reached the gate: nothing was answered before.
        ([f"{GATE_DAY} rework", GATE_DAY], [GATE_DAY], True),
        # A later note at the gate is no new arrival.
        ([GATE_DAY, "2026-12-15"], [GATE_DAY], True),
        # The Lifecycle does not know about the move: its last date counts.
        ([f"{GATE_DAY} review"], [GATE_DAY], True),
        ([f"{GATE_DAY} review"], ["2026-12-09"], False),
        ([], ["2026-12-09"], True),
    ],
)
def test_which_answers_cover_a_plan_that_came_back(
    gates: Path, steps: list[str], answers: list[str], asked: bool
) -> None:
    """An answer is "<day>" (sends the plan to rework) or "<day> <text>"."""
    _plan(gates, "approvalgate_plan", *steps)
    text = "".join(
        _question(f"q{i}", "beantwortet", day, gate="plan", antwort=said or "Überarbeiten: a")
        for i, (day, _, said) in enumerate(a.partition(" ") for a in answers)
    )
    reg = fm.load_registry(decisions_text=text)
    assert ("without a question" in "".join(reg.question_errors)) is not asked
    assert ("not carried out yet" in "".join(reg.warnings)) is asked


def test_a_doc_that_is_not_utf8_breaks_neither_check_nor_click(
    gates: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fm, "tracked_files", list)
    doc = gates / "research" / "implement" / "approvalgate_plan.md"
    doc.write_bytes(b"\xff\n" + doc.read_bytes())
    text = _question("q", gate="plan") + _question("other")
    assert fm.load_registry(decisions_text=text).question_errors == []
    assert fm.gate_plans()["plan"]["since"] == GATE_DAY
    path = gates / "_decisions.toml"
    path.write_bytes(text.encode())
    assert da.record_answer(path, "other", ["Freigeben"], "", TODAY) == "Freigeben"


def test_blank_and_repeated_options_are_no_buttons() -> None:
    assert fm.question_options(["", " "], "") == ["Ja", "Nein"]
    assert fm.question_options(["B", "", "A", "B"], "") == ["B", "A"]


def test_gate_rules_need_the_research_docs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _load(tmp_path, monkeypatch, "")  # no research folder at all
    reg = fm.load_registry(decisions_text=_question("q", gate="plan"))
    assert reg.question_errors == [] and reg.warnings == []


def test_every_click_is_storable_whatever_the_gate_rules_say(
    gates: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fm, "tracked_files", list)
    # A plan without a question, a stale one, an unknown one and one without options.
    _plan(gates, "approvalgate_forgotten", GATE_DAY)
    head = (
        _question("q", gate="plan")
        + _question("stale", gate="early")
        + _question("lost", gate="nope")
        + _question("bare", optionen="[]")
    )
    assert len(fm.load_registry(decisions_text=head).question_errors) == 4
    path = gates / "_decisions.toml"
    path.write_bytes(head.encode())
    for did, option in (("q", "Freigeben"), ("stale", "Freigeben"), ("bare", "Nein")):
        da.postpone(path, did, TODAY)
        assert da.record_answer(path, did, [option], "", TODAY) == option
        da.undo_answer(path, did, head)
        assert path.read_bytes() == head.encode()


def test_waiting_questions_come_first_and_sign_offs_lead(gates: Path) -> None:
    text = (
        _question("done", "beantwortet")
        + _question("later", "zurueckgestellt")
        + _question("later-gate", "zurueckgestellt", gate="plan")
        + _question("open")
        + _question("open-gate", gate="plan")
    )
    items, errors = fm.load_decisions(text=text)
    assert errors == []
    assert [d["id"] for d in items] == ["open-gate", "open", "later-gate", "later", "done"]


# ── user_part / user_only in the registry ──────────────────────────────────


def _load(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, keys: str) -> fm.Registry:
    folder = tmp_path / "features"
    folder.mkdir()
    (folder / "_meta.toml").write_text('title = "T"\n', encoding="utf-8")
    (folder / "a.toml").write_text(
        '[area]\nid = "a"\nname = "A"\ndesc = "d"\norder = 1\n\n'
        f'[[feature]]\nid = "f"\ngroup = "g"\nname = "F"\nstatus = "idea"\ndesc = "d"\n{keys}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(fm, "REPO", tmp_path)
    monkeypatch.setattr(fm, "FEATURE_DIR", folder)
    monkeypatch.setattr(fm, "RESEARCH_DIR", tmp_path / "research")
    monkeypatch.setattr(fm, "META_FILE", folder / "_meta.toml")
    monkeypatch.setattr(fm, "ROADMAP_FILE", folder / "_roadmap.toml")
    return fm.load_registry(decisions_text="")


@pytest.mark.parametrize(
    ("keys", "share", "error"),
    [
        ("", "claude", ""),
        ('user_part = "Stick prüfen."', "together", ""),
        ('user_part = "Stick prüfen."\nuser_only = true', "user", ""),
        ("user_only = true", "", "user_only"),
        ('user_part = "x"\nuser_only = "ja"', "", "user_only"),
        ("user_part = 3", "", "user_part"),
        ('user_part = ""', "", "user_part"),
    ],
)
def test_user_part_and_user_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, keys: str, share: str, error: str
) -> None:
    reg = _load(tmp_path, monkeypatch, keys)
    errors = [e for e in reg.errors if "user_" in e]
    if error:
        assert any(error in e for e in errors)
    else:
        assert errors == [] and reg.features["f"].user_share == share


def test_brief_names_worktrees_with_uncommitted_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    diff = '-status = "offen"\n+antwort = "A"\n+status = "beantwortet"  # x\n+status = "offen"\n'
    monkeypatch.setattr(fm, "_git", lambda *_a, **_k: diff)
    changed = {"docs/features/_decisions.toml"}
    assert fm._uncommitted_answers(ROOT, changed) == 1
    assert fm._uncommitted_answers(ROOT, {"README.md"}) == 0
    monkeypatch.setattr(fm, "_git", lambda *_a, **_k: '+status = "zurueckgestellt"\n')
    assert fm._uncommitted_answers(ROOT, changed) == 1
    site = fm.Site("detached@abc", "abc", "detached", worktree="wt/board", answers=2)
    assert "wt/board (2)" in fm._answers_line([site])
    assert fm._answers_line([fm.Site("x", "y", "branch")]) == ""


def test_two_detached_worktrees_on_one_commit_both_keep_their_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real git: the second worktree must not replace the first one in collect_sites()."""
    root = tmp_path / "repo"
    rel = "docs/features/_decisions.toml"

    def git(*args: str) -> None:
        ident = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
        plain = ("-c", "commit.gpgsign=false", "-c", "core.autocrlf=false")
        cmd = ["git", *ident, *plain, *args]
        subprocess.run(cmd, cwd=root, check=True, capture_output=True, timeout=60)

    (root / rel).parent.mkdir(parents=True)
    (root / rel).write_text(SAMPLE, encoding="utf-8", newline="\n")
    (root / "README.md").write_text("x\n", encoding="utf-8", newline="\n")
    git("init", "-q", "-b", "main")
    git("add", ".")
    git("commit", "-q", "-m", "init")
    # "same" twice outside the repo: the short name is taken as well.
    board, other = root / "wt" / "board", root / "wt" / "other"
    outside = [tmp_path / d / "same" for d in "ab"]
    for path in (board, other, *outside):
        git("worktree", "add", "-q", "--detach", str(path))
    for path in (board, *outside):
        text = da.set_answer(SAMPLE, "single", "A: so", TODAY)
        (path / rel).write_text(text, encoding="utf-8", newline="\n")
    (other / "README.md").write_text("y\n", encoding="utf-8", newline="\n")

    run = fm._git
    monkeypatch.setattr(fm, "_git", lambda *a, cwd=root, **kw: run(*a, cwd=cwd, **kw))
    monkeypatch.setattr(fm, "REPO", root)
    monkeypatch.setattr(fm, "DECISIONS_FILE", root / rel)
    monkeypatch.setattr(fm, "_load_cache", dict)
    monkeypatch.setattr(fm, "_save_cache", lambda _cache: None)
    reg = fm.Registry({"base": "main"}, [], {}, [], [])
    sites, _ = fm.collect_sites(reg, fm.Mapper(reg), pr_max_age=0, prs={})

    detached = [s for s in sites if s.kind == "detached"]
    assert len(detached) == len({s.name for s in detached}) == 4
    line = fm._answers_line(sites)
    assert "wt/board (1)" in line and line.count("same (1)") == 2 and "other" not in line
    assert all(s.label().count(s.worktree) == 1 for s in detached if s.worktree != "same")
