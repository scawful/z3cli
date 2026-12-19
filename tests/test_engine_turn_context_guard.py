from __future__ import annotations

import unittest

from core.engine import _fit_turn_to_context, _turn_context_limit


def _tool(text: str) -> dict:
    return {"role": "tool", "tool_call_id": "x", "content": text}


class TurnContextGuardTests(unittest.TestCase):
    def test_limit_leaves_room_for_reply_and_tools(self) -> None:
        self.assertEqual(_turn_context_limit(0, 4096), 0)
        limit = _turn_context_limit(65536, 4096, 3000)
        self.assertLess(limit, 65536 - 4096 - 3000)
        self.assertGreater(limit, 40000)

    def test_denser_tokenizer_scale_shrinks_limit(self) -> None:
        plain = _turn_context_limit(65536, 4096)
        dense = _turn_context_limit(65536, 4096, scale=1.6)
        self.assertAlmostEqual(dense, plain / 1.6, delta=2)
        self.assertEqual(_turn_context_limit(65536, 4096, scale=0.5), plain)

    def test_under_limit_changes_nothing(self) -> None:
        messages = [{"role": "user", "content": "audit"}, _tool("short")]
        elided, _ = _fit_turn_to_context(messages, turn_start=0, limit=10_000)
        self.assertEqual(elided, 0)
        self.assertEqual(messages[1]["content"], "short")

    def test_elides_oldest_current_turn_results_and_keeps_recent(self) -> None:
        big = "File: Config/allocation_ownership.json\n" + ("x" * 20_000)
        earlier_turn = _tool(big)
        messages = [{"role": "system", "content": "sys"}, earlier_turn, {"role": "user", "content": "audit"}]
        messages += [_tool(big) for _ in range(8)]
        elided, total = _fit_turn_to_context(messages, turn_start=2, limit=30_000, keep_recent=4)

        self.assertGreater(elided, 0)
        self.assertLessEqual(total, 30_000)
        self.assertEqual(messages[1]["content"], big, "previous turns are left to compaction")
        self.assertTrue(messages[3]["content"].startswith("[elided to fit context: File: Config/allocation_ownership.json"))
        for msg in messages[-4:]:
            self.assertEqual(msg["content"], big)

    def test_reports_overflow_when_recent_results_alone_are_too_big(self) -> None:
        big = "y" * 40_000
        messages = [{"role": "user", "content": "audit"}] + [_tool(big) for _ in range(4)]
        elided, total = _fit_turn_to_context(messages, turn_start=0, limit=5_000, keep_recent=4)
        self.assertEqual(elided, 0)
        self.assertGreater(total, 5_000)


if __name__ == "__main__":
    unittest.main()
