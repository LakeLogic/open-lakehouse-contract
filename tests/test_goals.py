"""Business goals in ``_domain.yaml`` and the metric ``id`` they point to. Both are optional."""

from __future__ import annotations

import copy
import re
import unittest
from pathlib import Path

from olc.models.metrics import metric_problems
from olc.models.registry_v1 import load_strict_domain, load_strict_system
from olc.yaml_compat import safe_load

DOC = (
    Path(__file__).resolve().parents[1] / "docs" / "reference" / "business-map.md"
).read_text("utf-8")
GOAL = {
    "id": "repairs_on_time",
    "name": "Repairs are finished on time",
    "metric": "gold_fact_repair_job.repairs_on_time_rate",
    "at_least": 0.97,
    "from": "2026-10-01",
    "by": "2027-03-31",
}


def domain(*goals: dict) -> dict:
    return {"domain": "housing", "goals": [copy.deepcopy(g) for g in goals]}


class GoalsTest(unittest.TestCase):
    def refuse(self, words: str, **change: object) -> None:
        doc = {k: v for k, v in {**GOAL, **change}.items() if v is not None}
        with self.assertRaises(ValueError) as e:
            load_strict_domain(domain(doc))
        self.assertIn(words, str(e.exception))

    def test_the_documented_example_is_valid(self) -> None:
        block = next(
            b for b in re.findall(r"```yaml\n(.*?)```", DOC, re.S) if "\ngoals:" in b
        )
        goal = load_strict_domain(safe_load(block)).goals[0]
        self.assertEqual((goal.at_least, goal.at_most), (0.97, None))
        self.assertEqual((goal.from_.month, goal.by.month), (10, 3))
        self.assertEqual(
            (goal.guardrails[0].at_most, goal.guardrails[0].period), (10, "all")
        )

    def test_none_and_empty_are_fine(self) -> None:
        self.assertEqual(load_strict_domain({"domain": "housing"}).goals, [])
        self.assertEqual(
            load_strict_domain({"domain": "housing", "goals": None}).goals, []
        )

    def test_one_limit(self) -> None:
        self.refuse("goal 'repairs_on_time': needs one limit", at_most=1)
        self.refuse("goal 'repairs_on_time': needs one limit", at_least=None)
        load_strict_domain(domain({**GOAL, "at_least": 0}))

    def test_dates_run_forwards(self) -> None:
        self.refuse("goal 'repairs_on_time': by must be after from", by="2026-10-01")

    def test_the_metric_is_named_by_id(self) -> None:
        for wrong in (
            "repairs_on_time_rate",
            "gold_fact_repair_job.Repairs completed on time rate",
        ):
            self.refuse("must be written <dataset>.<metric id>", metric=wrong)

    def test_a_guardrail_is_checked_too(self) -> None:
        self.refuse(
            "goal 'repairs_on_time': guardrail: needs one limit",
            guardrails=[{"metric": "a.bcd"}],
        )

    def test_ids_are_unique(self) -> None:
        with self.assertRaisesRegex(ValueError, "goal id declared more than once"):
            load_strict_domain(domain(GOAL, GOAL))
        metrics = [
            {"id": "paid", "name": n, "aggregation": "count"} for n in ("Paid", "Bills")
        ]
        self.assertIn(
            "metric id 'paid' is used by more than one metric",
            metric_problems(metrics, ["a"]),
        )

    def test_what_a_goal_must_not_hold(self) -> None:
        for key in ("owner", "status", "at_leest"):
            self.refuse(key, **{key: "x"})

    def test_a_system_file_does_not_take_goals(self) -> None:
        with self.assertRaises(ValueError):
            load_strict_system(
                {"domain": "housing", "system": "repairs", "goals": [GOAL]}
            )


if __name__ == "__main__":
    unittest.main()
