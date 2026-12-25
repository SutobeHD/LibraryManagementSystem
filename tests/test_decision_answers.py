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


def _ok(_text: str) -> None:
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
    def checkout_moves(_text: str) -> None:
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
    extra = (
        '\n[[decision]]\nid = "test-only"\nfrage = "?"\nstatus = "offen"\ndatum = "2026-12-01"\n'
    )
    path.write_bytes(raw + extra.encode("utf-8"))
    da.record_answer(path, "test-only", [], "ja", TODAY)
    assert path.read_bytes().startswith(raw)
    assert _entry(path, "test-only")["antwort"] == "ja"

    broken = (
        raw
        + extra.replace('datum = "2026-12-01"', 'datum = "2026-12-01"\nfeature = "nope"').encode()
    )
    path.write_bytes(broken)
    with pytest.raises(da.AnswerError) as e:
        da.record_answer(path, "test-only", [], "ja", TODAY)
    assert e.value.code == 422 and "nope" in str(e.value)
    assert path.read_bytes() == broken
    assert fm.DECISIONS_FILE.read_bytes() == raw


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
