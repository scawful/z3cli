"""Comparing two outcome reports task by task (frontier hybrid vs local-only)."""

from __future__ import annotations

import unittest

from app.outcome_eval import REPORT_SCHEMA, compare_reports


def _report(model: str, rows: list[dict], *, tokens: int = 1000, wall: float = 12.5) -> dict:
    passed = sum(1 for row in rows if row["passed"])
    total = len(rows)
    return {
        "schema": REPORT_SCHEMA,
        "model": model,
        "passed": passed,
        "total": total,
        "pass_at_1": round(passed / total, 4) if total else 0.0,
        "tokens": {"prompt": tokens - 100, "completion": 100, "total": tokens},
        "tool_calls": {"total": 7, "mean": 2.3},
        "timing": {"wall_s": wall},
        "results": rows,
    }


def _row(task_id: str, passed: bool, status: str = "") -> dict:
    return {
        "task_id": task_id,
        "status": status or ("pass" if passed else "fail_build"),
        "passed": passed,
    }


class CompareReportsTests(unittest.TestCase):
    def test_classifies_each_task(self) -> None:
        baseline = _report("local", [
            _row("a", True), _row("b", False), _row("c", True), _row("d", False),
        ])
        candidate = _report("hybrid", [
            _row("a", True), _row("b", True), _row("c", False), _row("e", True),
        ])
        result = compare_reports(baseline, candidate)
        changes = {task["task_id"]: task["change"] for task in result["tasks"]}
        self.assertEqual(changes, {
            "a": "same",
            "b": "improved",
            "c": "regressed",
            "d": "only_baseline",
            "e": "only_candidate",
        })
        self.assertEqual(result["counts"]["improved"], 1)
        self.assertEqual(result["counts"]["regressed"], 1)

    def test_pass_at_1_delta_and_cost_per_pass(self) -> None:
        baseline = _report("local", [_row("a", True), _row("b", False)], tokens=1000)
        candidate = _report("hybrid", [_row("a", True), _row("b", True)], tokens=3000, wall=30.0)
        result = compare_reports(baseline, candidate)
        self.assertAlmostEqual(result["pass_at_1_delta"], 0.5)
        self.assertEqual(result["baseline"]["tokens_per_pass"], 1000.0)
        self.assertEqual(result["candidate"]["tokens_per_pass"], 1500.0)
        self.assertEqual(result["candidate"]["wall_s"], 30.0)

    def test_zero_passes_has_no_cost_per_pass(self) -> None:
        result = compare_reports(_report("a", [_row("x", False)]), _report("b", [_row("x", False)]))
        self.assertIsNone(result["baseline"]["tokens_per_pass"])
        self.assertEqual(result["tasks"][0]["change"], "same")

    def test_rejects_other_schemas(self) -> None:
        good = _report("a", [_row("x", True)])
        bad = dict(good, schema="something.else")
        with self.assertRaises(ValueError):
            compare_reports(bad, good)
        with self.assertRaises(ValueError):
            compare_reports(good, bad)


if __name__ == "__main__":
    unittest.main()
