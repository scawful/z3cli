import unittest

from core.usage_meter import UsageMeter


class UsageMeterTests(unittest.TestCase):
    def test_local_models_count_tokens_without_cost(self) -> None:
        meter = UsageMeter()
        meter.record("oracle-fast", 1200, 300)
        snap = meter.snapshot()
        self.assertEqual(snap["total_tokens"], 1500)
        self.assertEqual(snap["estimated_cost_usd"], 0.0)
        self.assertEqual(snap["unpriced_tokens"], 1500)
        self.assertFalse(snap["by_model"][0]["priced"])

    def test_priced_model_estimates_cost_per_million_tokens(self) -> None:
        meter = UsageMeter()
        meter.record("cloud", 1_000_000, 500_000, input_usd_per_mtok=3.0, output_usd_per_mtok=15.0)
        self.assertAlmostEqual(meter.estimated_cost_usd, 3.0 + 7.5, places=6)
        self.assertEqual(meter.unpriced_tokens, 0)
        self.assertTrue(meter.snapshot()["by_model"][0]["priced"])

    def test_budget_levels(self) -> None:
        meter = UsageMeter(budget_tokens=0)
        meter.record("m", 100, 100)
        self.assertEqual(meter.budget_status()["level"], "off")

        meter.budget_tokens = 1000
        self.assertEqual(meter.budget_status()["level"], "ok")  # 200/1000
        meter.record("m", 650, 0)
        self.assertEqual(meter.budget_status()["level"], "warn")  # 850/1000
        meter.record("m", 200, 0)
        self.assertEqual(meter.budget_status()["level"], "over")  # 1050/1000

    def test_negative_and_none_values_are_clamped(self) -> None:
        meter = UsageMeter()
        meter.record("m", -5, None)  # type: ignore[arg-type]
        self.assertEqual(meter.total_tokens, 0)


if __name__ == "__main__":
    unittest.main()
