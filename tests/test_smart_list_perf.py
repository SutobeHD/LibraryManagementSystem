"""Time budgets of the smart-list evaluator (plan: "Performance Budget")."""

import time

import pytest

from app import smart_list_rules as sl
from tests import smart_list_fixture as made_up

pytestmark = pytest.mark.slow

LIBRARY_RULES = [row["xml"] for row in made_up.RULES if row["origin"] == "library"]


def _ms(run) -> float:
    start = time.perf_counter()
    run()
    return (time.perf_counter() - start) * 1000


def test_eval_budget():
    tracks = made_up.tracks()
    for row in made_up.RULES:
        rule = sl.parse(row["xml"])
        times = sorted(_ms(lambda rule=rule: sl.evaluate(rule, tracks)) for _ in range(20))
        assert times[18] <= 50, row["name"]  # p95

    assert len(LIBRARY_RULES) == 38
    tracks = made_up.tracks(50_000)
    rules = [sl.parse(xml) for xml in LIBRARY_RULES]
    # Best of three: the budget is about the code, not about a busy PC.
    assert min(_ms(lambda: [sl.evaluate(rule, tracks) for rule in rules]) for _ in range(3)) <= 2000


def test_tree_rules_overhead():
    assert min(_ms(lambda: [sl.parse(xml) for xml in LIBRARY_RULES]) for _ in range(3)) <= 20
