"""The routing/decision notification tells clients which model a mode-driven turn went to."""

from __future__ import annotations

import unittest
from dataclasses import dataclass, field
from typing import Any

from app.ipc_schema import NOTIFICATION_METHOD_TYPES, routing_decision_params
from app.runtime import HYBRID_MODE, ORCHESTRATOR_MODE
from app.turn_runner import notify_routing_decision


@dataclass
class _Target:
    name: str


@dataclass
class _Decision:
    reason: str


@dataclass
class _Sink:
    events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        self.events.append((method, dict(params or {})))


@dataclass
class _State:
    mode: str
    sink: _Sink = field(default_factory=_Sink)


class RoutingNotificationTests(unittest.TestCase):
    def test_hybrid_turn_announces_target_and_reason(self) -> None:
        state = _State(mode=HYBRID_MODE)
        sent = notify_routing_decision(
            state, "req-1", [_Target("oracle-mythic")], [_Decision("hybrid-asm: local specialist")],
        )
        self.assertTrue(sent)
        method, params = state.sink.events[0]
        self.assertEqual(method, "routing/decision")
        self.assertEqual(params, {
            "request_id": "req-1",
            "mode": HYBRID_MODE,
            "target": "oracle-mythic",
            "reason": "hybrid-asm: local specialist",
        })

    def test_orchestrator_turn_is_announced(self) -> None:
        state = _State(mode=ORCHESTRATOR_MODE)
        self.assertTrue(notify_routing_decision(state, "req-2", [_Target("claude-sonnet")], [_Decision("x")]))

    def test_manual_turn_is_not_announced(self) -> None:
        state = _State(mode="manual")
        self.assertFalse(notify_routing_decision(state, "req-3", [_Target("nayru")], [_Decision("x")]))
        self.assertEqual(state.sink.events, [])

    def test_missing_request_id_or_decisions_is_silent(self) -> None:
        state = _State(mode=HYBRID_MODE)
        self.assertFalse(notify_routing_decision(state, "", [_Target("a")], [_Decision("x")]))
        self.assertFalse(notify_routing_decision(state, "req", [_Target("a")], []))
        self.assertEqual(state.sink.events, [])

    def test_empty_target_is_reported_as_empty_string(self) -> None:
        state = _State(mode=HYBRID_MODE)
        notify_routing_decision(state, "req-4", [], [_Decision("no target")])
        self.assertEqual(state.sink.events[0][1]["target"], "")

    def test_notification_is_registered_in_the_protocol(self) -> None:
        self.assertIn("routing/decision", NOTIFICATION_METHOD_TYPES)
        payload = routing_decision_params(request_id="r", mode="hybrid", target="t", reason="why")
        self.assertEqual(set(payload), {"request_id", "mode", "target", "reason"})


if __name__ == "__main__":
    unittest.main()
