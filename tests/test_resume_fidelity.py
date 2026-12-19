"""Resume fidelity: permission mode, token budget, and per-model usage survive a restart."""

from __future__ import annotations

import unittest

from app.shared_runtime import restore_runtime_state, session_metrics_patch
from core.permission_modes import PERMISSION_MODE_ACCEPT_EDITS, PERMISSION_MODE_PLAN
from core.usage_meter import UsageMeter


class _State:
    def __init__(self) -> None:
        self.active_model = "nayru"
        self.mode = "manual"
        self.backend_name = "studio"
        self.auto_start_server = False
        self.host = "127.0.0.1"
        self.permission_mode = "manual"
        self.usage = UsageMeter()
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.tool_call_count = 0
        self.last_active_at = ""
        self.last_active_model = ""


class UsageMeterStateTests(unittest.TestCase):
    def test_round_trip_keeps_totals_and_pricing_flags(self) -> None:
        meter = UsageMeter()
        meter.record("claude-sonnet", 1000, 200, input_usd_per_mtok=3.0, output_usd_per_mtok=15.0)
        meter.record("oracle", 500, 100)

        restored = UsageMeter()
        restored.load_state(meter.to_state())

        self.assertEqual(restored.total_tokens, meter.total_tokens)
        self.assertAlmostEqual(restored.estimated_cost_usd, meter.estimated_cost_usd)
        self.assertEqual(restored.unpriced_tokens, meter.unpriced_tokens)
        self.assertEqual(
            {item.model: item.priced for item in restored.by_model.values()},
            {"claude-sonnet": True, "oracle": False},
        )

    def test_malformed_entries_are_skipped(self) -> None:
        meter = UsageMeter()
        meter.load_state({
            "good": {"prompt_tokens": 10, "completion_tokens": 5, "priced": False},
            "bad-type": "not a dict",
            "bad-number": {"prompt_tokens": "lots"},
        })
        self.assertEqual(list(meter.by_model), ["good"])
        self.assertEqual(meter.total_tokens, 15)

    def test_non_dict_payload_leaves_meter_unchanged(self) -> None:
        meter = UsageMeter()
        meter.record("oracle", 4, 4)
        meter.load_state("garbage")
        self.assertEqual(meter.total_tokens, 8)


class MetricsPatchTests(unittest.TestCase):
    def test_patch_carries_mode_budget_and_usage(self) -> None:
        state = _State()
        state.permission_mode = PERMISSION_MODE_PLAN
        state.usage.budget_tokens = 5000
        state.usage.record("oracle", 100, 50)

        patch = session_metrics_patch(state)

        self.assertEqual(patch["permission_mode"], PERMISSION_MODE_PLAN)
        self.assertEqual(patch["token_budget"], 5000)
        self.assertEqual(patch["usage_by_model"]["oracle"]["prompt_tokens"], 100)


class RestoreTests(unittest.TestCase):
    def test_restore_applies_mode_budget_and_usage(self) -> None:
        state = _State()
        warnings = restore_runtime_state(state, {
            "permission_mode": PERMISSION_MODE_ACCEPT_EDITS,
            "token_budget": 9000,
            "usage_by_model": {"oracle": {"prompt_tokens": 40, "completion_tokens": 2}},
        })

        self.assertEqual(warnings, [])
        self.assertEqual(state.permission_mode, PERMISSION_MODE_ACCEPT_EDITS)
        self.assertEqual(state.usage.budget_tokens, 9000)
        self.assertEqual(state.usage.total_tokens, 42)

    def test_legacy_session_without_new_keys_keeps_current_state(self) -> None:
        state = _State()
        state.permission_mode = PERMISSION_MODE_PLAN
        state.usage.budget_tokens = 1234
        restore_runtime_state(state, {"tool_call_count": 3})
        self.assertEqual(state.permission_mode, PERMISSION_MODE_PLAN)
        self.assertEqual(state.usage.budget_tokens, 1234)

    def test_unknown_mode_is_ignored(self) -> None:
        state = _State()
        restore_runtime_state(state, {"permission_mode": "yolo"})
        self.assertEqual(state.permission_mode, "manual")

    def test_invalid_budget_warns_without_failing(self) -> None:
        state = _State()
        warnings = restore_runtime_state(state, {"token_budget": "lots"})
        self.assertEqual(state.usage.budget_tokens, 0)
        self.assertIn("Ignored invalid token budget in session", warnings)


if __name__ == "__main__":
    unittest.main()
