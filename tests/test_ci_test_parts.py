"""scripts/ci_test_parts.py: the CI parts hold every test file exactly once."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def parts():
    spec = importlib.util.spec_from_file_location(
        "ci_test_parts", ROOT / "scripts" / "ci_test_parts.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def ci_parts() -> list[int]:
    """The matrix line of the job python-lint-test, the only place with the number of parts."""
    text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    job = re.search(r"^  python-lint-test:\n((?:(?:    .*)?\n)+)", text, re.MULTILINE)
    assert job is not None, "job python-lint-test not found in ci.yml"
    lines = re.findall(r"^ +part: \[([\d, ]+)\]", job[1], re.MULTILINE)
    assert len(lines) == 1, f"expected one line 'part: [1, 2, ...]' in the job, found {lines}"
    return [int(n) for n in lines[0].split(",")]


@pytest.mark.parametrize("count", [1, 2, 3, 4, 7])
def test_every_file_is_in_exactly_one_part(parts, count) -> None:
    files = parts.test_files()
    assert "tests/test_ci_test_parts.py" in files
    split = parts.split(files, count)
    assert len(split) == count and all(split)
    assert sorted(f for part in split for f in part) == files
    assert parts.split(reversed(files), count) == split  # no matter how a disk lists them


def test_heavy_files_are_spread_and_a_stale_weight_loses_no_file(parts, monkeypatch) -> None:
    weights = {"tests/test_gone.py": 99, "tests/test_a.py": 50, "tests/test_b.py": 40}
    monkeypatch.setattr(parts, "SECONDS", weights)
    files = [f"tests/test_{c}.py" for c in "abcd"]
    assert parts.split(files, 2) == [files[:1], files[1:]]


def test_every_file_in_the_table_exists(parts) -> None:
    gone = sorted(set(parts.SECONDS) - set(parts.test_files()))
    assert not gone, f"renamed or deleted, fix SECONDS in scripts/ci_test_parts.py: {gone}"


def test_the_ci_matrix_counts_from_one_without_a_gap() -> None:
    numbers = ci_parts()  # a gap would leave a part of the files without a job
    assert numbers == list(range(1, len(numbers) + 1))


def test_the_slowest_ci_part_is_near_the_average_or_a_single_file(parts) -> None:
    count = len(ci_parts())
    split = parts.split(parts.test_files(), count)
    loads = [parts.expected(part) for part in split]
    slowest = loads.index(max(loads))
    assert len(split[slowest]) == 1 or loads[slowest] <= 1.15 * sum(loads) / count, loads


def test_every_ci_part_stays_well_below_the_limit_of_the_job(parts) -> None:
    """15 minutes minus one of setup; a slow runner takes 1.4 times as long as another."""
    split = parts.split(parts.test_files(), len(ci_parts()))
    loads = [round(parts.expected(part)) for part in split]
    assert max(loads) <= 9 * 60, f"split a slow file or add a part to the CI matrix: {loads}"


def test_no_test_file_fills_a_ci_part_alone(parts) -> None:
    """More parts cannot make such a file faster."""
    share = parts.expected(parts.test_files()) / len(ci_parts())
    big = {name: s for name, s in parts.SECONDS.items() if s > 0.9 * share}
    assert not big, f"split these files, a part is {share:.0f} s: {big}"


def test_a_part_prints_its_files_and_beside_them_the_expected_time(
    parts, monkeypatch, capsys
) -> None:
    monkeypatch.setattr(parts, "SECONDS", {"tests/test_a.py": 50})
    monkeypatch.setattr(parts, "test_files", lambda: ["tests/test_a.py", "tests/test_b.py"])
    assert parts.main(["--part", "1", "--of", "2"]) == 0
    out = capsys.readouterr()
    assert out.out == "tests/test_a.py\n"  # the CI hands stdout to pytest
    assert out.err == "part 1/2: about 50 s expected\n"


def test_a_lost_and_a_doubled_test_are_named(parts) -> None:
    full = ["a::1", "a::2", "b::1"]
    assert parts.difference(full, [["b::1"], ["a::2", "a::1"]]) == []
    assert parts.difference(full, [["a::1", "b::1"], ["b::1"]]) == [
        "a::2: full 1x, parts 0x",
        "b::1: full 1x, parts 2x",
    ]


def test_check_fails_when_a_part_misses_a_file(parts, monkeypatch, capsys) -> None:
    files = ["tests/test_a.py", "tests/test_b.py"]
    monkeypatch.setattr(
        parts, "collect", lambda t: [f"{f}::x" for f in (files if t == ["tests/"] else t)]
    )
    monkeypatch.setattr(parts, "test_files", lambda: files)
    assert parts.check(2) == 0
    monkeypatch.setattr(parts, "test_files", lambda: files[:1])
    assert parts.check(2) == 1
    assert "tests/test_b.py::x: full 1x, parts 0x" in capsys.readouterr().out


def test_part_out_of_range_is_refused(parts) -> None:
    for argv in (["--of", "3", "--part", "4"], ["--of", "3", "--part", "0"], ["--of", "3"]):
        with pytest.raises(SystemExit):
            parts.main(argv)
