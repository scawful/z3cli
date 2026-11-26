"""Unit tests for the general duplicate read-only tool-call loop guard in ChatEngine."""

from __future__ import annotations

import json
import unittest

from core.engine import ChatEngine, DoneEvent, TextEvent, ToolResultEvent
from core.provider import CompletionChunk, ToolCallDelta, UsageInfo
from test_engine_reasoning_history import ScriptedProvider, reasoning, text


class _CountingBridge:
    """Fake ToolBridge recording every executed tool call and supporting mutating tools."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def get_tool_server(self, name: str) -> str:
        return "z3ed"

    def get_openai_tools(self) -> list[dict]:
        return [
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": f"Fake {name}",
                    "parameters": {"type": "object", "properties": {}},
                },
            }
            for name in ("dungeon_list_sprites", "dungeon_describe_room", "workspace_write")
        ]

    async def call_tool(self, name: str, args: dict) -> str:
        self.calls.append((name, dict(args)))
        if name == "dungeon_list_sprites":
            return json.dumps({"ok": True, "room_id": args.get("room"), "sprites": ["keese"]})
        if name == "dungeon_describe_room":
            return json.dumps({"ok": True, "room_id": args.get("room"), "doors": 5})
        if name == "workspace_write":
            return json.dumps({"ok": True, "written": True})
        return json.dumps({"ok": True})

    @property
    def tool_count(self) -> int:
        return 3

    @property
    def server_names(self) -> list[str]:
        return ["z3ed"]

    @property
    def server_tool_counts(self) -> dict[str, int]:
        return {"z3ed": 3}

    async def close(self) -> None:
        return None


class DuplicateToolLoopGuardTests(unittest.IsolatedAsyncioTestCase):
    async def test_duplicate_readonly_call_blocked_and_recovers(self) -> None:
        bridge = _CountingBridge()
        provider = ScriptedProvider([
            [
                CompletionChunk(tool_calls=[ToolCallDelta(id="c1", name="dungeon_list_sprites", arguments='{"room": "0x59"}')]),
                CompletionChunk(usage=UsageInfo(prompt_tokens=100, completion_tokens=10), stop_reason="tool_use"),
            ],
            [
                # Same args in different key order / whitespace: still blocked as duplicate.
                CompletionChunk(tool_calls=[ToolCallDelta(id="c2", name="dungeon_list_sprites", arguments='{ "room" : "0x59" }')]),
                CompletionChunk(usage=UsageInfo(prompt_tokens=120, completion_tokens=10), stop_reason="tool_use"),
            ],
            [
                CompletionChunk(tool_calls=[ToolCallDelta(id="c3", name="dungeon_describe_room", arguments='{"room": "0x59"}')]),
                CompletionChunk(usage=UsageInfo(prompt_tokens=150, completion_tokens=10), stop_reason="tool_use"),
            ],
            [
                text("Room 0x59 has 1 sprite and 5 doors."),
                CompletionChunk(usage=UsageInfo(prompt_tokens=180, completion_tokens=12), stop_reason="stop"),
            ],
        ])
        engine = ChatEngine(provider=provider, bridge=bridge)

        events = [e async for e in engine.chat("inspect room 0x59", "oracle-mythic", max_rounds=6)]

        # Second identical dungeon_list_sprites never hit the bridge.
        self.assertEqual(
            bridge.calls,
            [
                ("dungeon_list_sprites", {"room": "0x59"}),
                ("dungeon_describe_room", {"room": "0x59"}),
            ],
        )
        tool_results = [e for e in events if isinstance(e, ToolResultEvent)]
        self.assertEqual(len(tool_results), 3)
        self.assertIn("LOOP DETECTED", tool_results[1].result)
        answer = "".join(e.text for e in events if isinstance(e, TextEvent))
        self.assertEqual(answer, "Room 0x59 has 1 sprite and 5 doors.")
        done = next(e for e in events if isinstance(e, DoneEvent))
        self.assertEqual(done.stop_reason, "complete")

    async def test_triple_duplicate_forces_answer_round_instead_of_max_rounds(self) -> None:
        bridge = _CountingBridge()
        provider = ScriptedProvider([
            [CompletionChunk(tool_calls=[ToolCallDelta(id="c1", name="dungeon_list_sprites", arguments='{"room":"0x59"}')])],
            [CompletionChunk(tool_calls=[ToolCallDelta(id="c2", name="dungeon_list_sprites", arguments='{"room":"0x59"}')])],
            [CompletionChunk(tool_calls=[ToolCallDelta(id="c3", name="dungeon_list_sprites", arguments='{"room":"0x59"}')])],
            [
                reasoning("Using earlier output now."),
                text("Room 0x59 sprites already retrieved."),
                CompletionChunk(usage=UsageInfo(prompt_tokens=200, completion_tokens=15), stop_reason="stop"),
            ],
        ])
        engine = ChatEngine(provider=provider, bridge=bridge)

        events = [e async for e in engine.chat("inspect room 0x59", "oracle-mythic", max_rounds=8)]

        self.assertEqual(bridge.calls, [("dungeon_list_sprites", {"room": "0x59"})])
        answer = "".join(e.text for e in events if isinstance(e, TextEvent))
        self.assertEqual(answer, "Room 0x59 sprites already retrieved.")
        done = next(e for e in events if isinstance(e, DoneEvent))
        self.assertNotEqual(done.stop_reason, "max_rounds")
        self.assertEqual(len(done.rounds), 4)
        self.assertFalse(done.rounds[-1]["effective_limits"]["tools_enabled"])

    async def test_mutating_tool_clears_readonly_duplicate_cache(self) -> None:
        bridge = _CountingBridge()
        provider = ScriptedProvider([
            [CompletionChunk(tool_calls=[ToolCallDelta(id="c1", name="dungeon_list_sprites", arguments='{"room":"0x59"}')])],
            [CompletionChunk(tool_calls=[ToolCallDelta(id="c2", name="workspace_write", arguments='{"path":"a.asm"}')])],
            [CompletionChunk(tool_calls=[ToolCallDelta(id="c3", name="dungeon_list_sprites", arguments='{"room":"0x59"}')])],
            [text("Verified after edit.")],
        ])
        engine = ChatEngine(provider=provider, bridge=bridge)

        events = [e async for e in engine.chat("edit and verify", "oracle-mythic", max_rounds=6)]

        self.assertEqual(
            bridge.calls,
            [
                ("dungeon_list_sprites", {"room": "0x59"}),
                ("workspace_write", {"path": "a.asm"}),
                ("dungeon_list_sprites", {"room": "0x59"}),
            ],
        )
        tool_results = [e for e in events if isinstance(e, ToolResultEvent)]
        self.assertFalse(any("LOOP DETECTED" in e.result for e in tool_results))
