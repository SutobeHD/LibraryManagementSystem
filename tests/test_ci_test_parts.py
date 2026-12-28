"""scripts/ci_test_parts.py: the CI parts hold every test file exactly once."""

from __future__ import annotations

import importlib.util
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


def test_the_slowest_of_four_parts_is_near_the_average_or_a_single_file(parts) -> None:
    split = parts.split(parts.test_files(), 4)
    loads = [parts.expected(part) for part in split]
    slowest = loads.index(max(loads))
    assert len(split[slowest]) == 1 or loads[slowest] <= 1.15 * sum(loads) / 4, loads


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
