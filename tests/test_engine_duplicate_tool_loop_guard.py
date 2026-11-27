"""Unit tests for the general duplicate read-only tool-call loop guard in ChatEngine."""

from __future__ import annotations

import copy
import json
import unittest
from typing import AsyncGenerator

from core.engine import ChatEngine, DoneEvent, TextEvent, ToolResultEvent
from core.provider import CompletionChunk, CompletionRequest, ToolCallDelta, UsageInfo
from test_engine_reasoning_history import ScriptedProvider, reasoning, text


class _CapturingScriptedProvider(ScriptedProvider):
    """ScriptedProvider that also captures full CompletionRequest objects."""

    def __init__(self, scripts: list[list[CompletionChunk]]) -> None:
        super().__init__(scripts)
        self.full_requests: list[CompletionRequest] = []

    async def stream(self, request: CompletionRequest) -> AsyncGenerator[CompletionChunk, None]:
        self.full_requests.append(copy.deepcopy(request))
        async for chunk in super().stream(request):
            yield chunk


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
            for name in (
                "dungeon_list_sprites",
                "dungeon_describe_room",
                "workspace_write",
                "list_skills",
                "read_skill",
            )
        ]

    async def call_tool(self, name: str, args: dict) -> str:
        self.calls.append((name, dict(args)))
        if name == "dungeon_list_sprites":
            return json.dumps({"ok": True, "room_id": args.get("room"), "sprites": ["keese"]})
        if name == "dungeon_describe_room":
            return json.dumps({"ok": True, "room_id": args.get("room"), "doors": 5})
        if name == "workspace_write":
            return json.dumps({"ok": True, "written": True})
        if name == "list_skills":
            return json.dumps({
                "ok": True,
                "skills": [
                    {"name": "z3ed-dungeon-edit-commands"},
                    {"name": "oos-dungeon-workshop"},
                ],
            })
        if name == "read_skill":
            return json.dumps({"ok": True, "name": args.get("name", ""), "content": "Use dungeon-describe-room."})
        return json.dumps({"ok": True})

    @property
    def tool_count(self) -> int:
        return 5

    @property
    def server_names(self) -> list[str]:
        return ["z3ed"]

    @property
    def server_tool_counts(self) -> dict[str, int]:
        return {"z3ed": 5}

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

    def test_truncate_tool_result_compacts_large_json_lists_preserving_siblings(self) -> None:
        from core.engine import _truncate_tool_result

        big_room = {
            "room_id": 89,
            "name": "Skull Woods",
            "objects": [{"object_id": f"0x{i:03X}", "x": i % 64, "y": i % 64, "note": "padding " * 10} for i in range(120)],
            "doors": [{"direction": "south", "type": "0x0A", "position": 1}],
            "staircases": [{"to": 103, "tile_x": 53, "tile_y": 4}],
            "chests": [],
            "relationships": {"entrances": ["0x2B"]},
        }
        raw = json.dumps(big_room, indent=2)
        self.assertGreater(len(raw), 12000)

        compacted = _truncate_tool_result(raw, 12000, tool_name="dungeon_describe_room")
        self.assertLessEqual(len(compacted), 12000)
        parsed = json.loads(compacted)
        self.assertEqual(parsed["room_id"], 89)
        self.assertEqual(parsed["doors"], big_room["doors"])
        self.assertEqual(parsed["staircases"], big_room["staircases"])
        self.assertEqual(parsed["chests"], [])
        self.assertEqual(parsed["relationships"], {"entrances": ["0x2B"]})
        self.assertTrue(parsed["objects"]["_truncated"])
        self.assertEqual(parsed["objects"]["total_items"], 120)

    async def test_forced_answer_round_retries_empty_visible_output(self) -> None:
        bridge = _CountingBridge()
        provider = ScriptedProvider([
            [CompletionChunk(tool_calls=[ToolCallDelta(id="c1", name="dungeon_list_sprites", arguments='{"room":"0x59"}')])],
            [CompletionChunk(tool_calls=[ToolCallDelta(id="c2", name="dungeon_list_sprites", arguments='{"room":"0x59"}')])],
            [CompletionChunk(tool_calls=[ToolCallDelta(id="c3", name="dungeon_list_sprites", arguments='{"room":"0x59"}')])],
            # Forced answer round emits only <think> (empty visible answer):
            [reasoning("Wait, let me think..."), CompletionChunk(usage=UsageInfo(prompt_tokens=200, completion_tokens=10), stop_reason="stop")],
            # Retry round sees _ANSWER_ROUND_PROSE_RETRY_PROMPT and writes prose answer:
            [text("Room 0x59 has 1 sprite from cached tool output."), CompletionChunk(usage=UsageInfo(prompt_tokens=220, completion_tokens=12), stop_reason="stop")],
        ])
        engine = ChatEngine(provider=provider, bridge=bridge)

        events = [e async for e in engine.chat("inspect room 0x59", "oracle-mythic", max_rounds=8)]

        answer = "".join(e.text for e in events if isinstance(e, TextEvent))
        self.assertEqual(answer, "Room 0x59 has 1 sprite from cached tool output.")
        self.assertEqual(len(provider.requests), 5)
        self.assertIn("Tool calls are closed for this turn", provider.requests[-1][0]["content"])
        done = next(e for e in events if isinstance(e, DoneEvent))
        self.assertEqual(done.stop_reason, "complete")

    async def test_list_skills_filtered_retry_after_full_catalog_is_blocked(self) -> None:
        bridge = _CountingBridge()
        provider = ScriptedProvider([
            [CompletionChunk(tool_calls=[ToolCallDelta(id="c1", name="list_skills", arguments="{}")])],
            [CompletionChunk(tool_calls=[ToolCallDelta(id="c2", name="list_skills", arguments='{"filter": "dungeon"}')])],
            [CompletionChunk(tool_calls=[ToolCallDelta(id="c3", name="read_skill", arguments='{"name": "z3ed-dungeon-edit-commands"}')])],
            [text("Read z3ed-dungeon-edit-commands after cached full catalog.")],
        ])
        engine = ChatEngine(provider=provider, bridge=bridge)

        events = [e async for e in engine.chat("inspect dungeon room", "oracle-mythic", max_rounds=6)]

        self.assertEqual(
            bridge.calls,
            [
                ("list_skills", {}),
                ("read_skill", {"name": "z3ed-dungeon-edit-commands"}),
            ],
        )
        tool_results = [e for e in events if isinstance(e, ToolResultEvent)]
        self.assertEqual(len(tool_results), 3)
        self.assertIn("LOOP DETECTED", tool_results[1].result)
        self.assertIn("read_skill", tool_results[1].result)
        done = next(e for e in events if isinstance(e, DoneEvent))
        self.assertEqual(done.stop_reason, "complete")

    async def test_list_skills_filtered_first_allows_subsequent_unfiltered_call(self) -> None:
        bridge = _CountingBridge()
        provider = ScriptedProvider([
            [CompletionChunk(tool_calls=[ToolCallDelta(id="c1", name="list_skills", arguments='{"filter": "foo"}')])],
            [CompletionChunk(tool_calls=[ToolCallDelta(id="c2", name="list_skills", arguments="{}")])],
            [CompletionChunk(tool_calls=[ToolCallDelta(id="c3", name="list_skills", arguments='{"filter": "bar"}')])],
            [text("Loaded full catalog on second call; blocked third filtered retry.")],
        ])
        engine = ChatEngine(provider=provider, bridge=bridge)

        events = [e async for e in engine.chat("check skills", "oracle-mythic", max_rounds=6)]

        self.assertEqual(
            bridge.calls,
            [
                ("list_skills", {"filter": "foo"}),
                ("list_skills", {}),
            ],
        )
        tool_results = [e for e in events if isinstance(e, ToolResultEvent)]
        self.assertEqual(len(tool_results), 3)
        self.assertNotIn("LOOP DETECTED", tool_results[1].result)
        self.assertIn("LOOP DETECTED", tool_results[2].result)
        done = next(e for e in events if isinstance(e, DoneEvent))
        self.assertEqual(done.stop_reason, "complete")

    def test_truncate_tool_result_preserves_all_skill_names_for_large_list_skills(self) -> None:
        from core.engine import _truncate_tool_result

        skills = [
            {
                "name": f"alpha-skill-{i:02d}",
                "description": (
                    "Detailed workflow guidance for subagent coordination and tool usage " * 4
                ),
            }
            for i in range(58)
        ] + [
            {
                "name": "oos-dungeon-workshop",
                "description": "Dungeon room editing knowledge for Oracle of Secrets.",
            },
            {
                "name": "z3ed-dungeon-edit-commands",
                "description": "Safe 2026 CLI workflows for dungeon room inspection via z3ed.",
            },
        ]
        raw = json.dumps({"ok": True, "skills": skills, "count": len(skills)})
        self.assertGreater(len(raw), 18000)

        compacted = _truncate_tool_result(raw, 12000, tool_name="list_skills")
        self.assertLessEqual(len(compacted), 12000)
        parsed = json.loads(compacted)
        names = [item["name"] for item in parsed["skills"]]
        self.assertEqual(len(names), 60)
        self.assertIn("oos-dungeon-workshop", names)
        self.assertIn("z3ed-dungeon-edit-commands", names)
        self.assertNotIn("_truncated", parsed["skills"])

    async def test_truncated_list_skills_does_not_block_filtered_retry(self) -> None:
        class _HugeSkillCatalogBridge(_CountingBridge):
            async def call_tool(self, name: str, args: dict) -> str:
                self.calls.append((name, dict(args)))
                if name == "list_skills":
                    if args.get("filter"):
                        return json.dumps({
                            "ok": True,
                            "skills": [{"name": "z3ed-dungeon-edit-commands", "description": "Dungeon CLI."}],
                        })
                    return json.dumps({
                        "ok": True,
                        "skills": [
                            {"name": f"skill-{i:03d}-long-identifier", "description": "desc " * 20}
                            for i in range(80)
                        ],
                    })
                return await super().call_tool(name, args)

        bridge = _HugeSkillCatalogBridge()
        provider = ScriptedProvider([
            [CompletionChunk(tool_calls=[ToolCallDelta(id="c1", name="list_skills", arguments="{}")])],
            [CompletionChunk(tool_calls=[ToolCallDelta(id="c2", name="list_skills", arguments='{"filter": "dungeon"}')])],
            [text("Found z3ed-dungeon-edit-commands via filtered fallback after truncated list_skills.")],
        ])
        engine = ChatEngine(provider=provider, bridge=bridge)

        # Very small max_tool_result forces sampled _truncated fallback even with desc_limit=0.
        events = [e async for e in engine.chat("check skills", "oracle-mythic", max_tool_result=500, max_rounds=6)]

        self.assertEqual(
            bridge.calls,
            [
                ("list_skills", {}),
                ("list_skills", {"filter": "dungeon"}),
            ],
        )
        tool_results = [e for e in events if isinstance(e, ToolResultEvent)]
        self.assertEqual(len(tool_results), 2)
        self.assertNotIn("LOOP DETECTED", tool_results[1].result)
        done = next(e for e in events if isinstance(e, DoneEvent))
        self.assertEqual(done.stop_reason, "complete")

    async def test_composite_bridge_exposes_tools_revealed_by_nested_deferred_bridge(self) -> None:
        from core.deferred_tools import DeferredToolBridge
        from core.tool_bridge import CompositeBridge, ReadOnlyBridge

        class _InnerDungeonBridge(_CountingBridge):
            def get_openai_tools(self) -> list[dict]:
                tools = super().get_openai_tools()
                tools.append({
                    "type": "function",
                    "function": {
                        "name": "dungeon_list_objects",
                        "description": "List all objects in a dungeon room.",
                        "parameters": {"type": "object", "properties": {"room": {"type": "string"}}},
                    },
                })
                return tools

            async def call_tool(self, name: str, args: dict) -> str:
                if name == "dungeon_list_objects":
                    self.calls.append((name, dict(args)))
                    return json.dumps({"ok": True, "room": args.get("room"), "objects": []})
                return await super().call_tool(name, args)

        class _AuxBridge:
            def get_tool_server(self, name: str) -> str:
                return "aux"

            def get_openai_tools(self) -> list[dict]:
                return [{
                    "type": "function",
                    "function": {
                        "name": "spawn_subagent",
                        "description": "Auxiliary tool.",
                        "parameters": {"type": "object", "properties": {}},
                    },
                }]

            async def call_tool(self, name: str, args: dict) -> str:
                return json.dumps({"ok": True})

            @property
            def tool_count(self) -> int:
                return 1

            @property
            def server_names(self) -> list[str]:
                return ["aux"]

            @property
            def server_tool_counts(self) -> dict[str, int]:
                return {"aux": 1}

            async def close(self) -> None:
                return None

        inner = _InnerDungeonBridge()
        deferred = DeferredToolBridge(inner, core=["dungeon_list_sprites"])
        composite = CompositeBridge([ReadOnlyBridge(deferred), _AuxBridge()])

        initial_names = {t["function"]["name"] for t in composite.get_openai_tools()}
        self.assertIn("tool_search", initial_names)
        self.assertIn("dungeon_list_sprites", initial_names)
        self.assertIn("spawn_subagent", initial_names)
        self.assertNotIn("dungeon_list_objects", initial_names)

        search_res = json.loads(await composite.call_tool("tool_search", {"query": "objects"}))
        self.assertIn("dungeon_list_objects", search_res.get("revealed", []))

        updated_names = {t["function"]["name"] for t in composite.get_openai_tools()}
        self.assertIn("dungeon_list_objects", updated_names)
        self.assertEqual(composite.get_tool_server("dungeon_list_objects"), "z3ed")
        call_res = json.loads(await composite.call_tool("dungeon_list_objects", {"room": "0x10B"}))
        self.assertTrue(call_res["ok"])
        self.assertEqual(call_res["room"], "0x10B")

    async def test_empty_final_reply_after_tools_outside_forced_round_recovers_once(self) -> None:
        bridge = _CountingBridge()
        provider = _CapturingScriptedProvider([
            [
                CompletionChunk(tool_calls=[ToolCallDelta(id="c1", name="dungeon_describe_room", arguments='{"room":"0x59"}')]),
                CompletionChunk(usage=UsageInfo(prompt_tokens=120, completion_tokens=14), stop_reason="tool_use"),
            ],
            # Outside forced_answer_round: model thinks then finishes with empty visible text.
            [
                reasoning("Inspecting doors and sprites..."),
                CompletionChunk(usage=UsageInfo(prompt_tokens=180, completion_tokens=20), stop_reason="stop"),
            ],
            # Bounded recovery retry with tools=None, thinking_enabled=False, and prose prompt.
            [
                text("Room 0x59 has 5 doors and staircase to 103."),
                CompletionChunk(usage=UsageInfo(prompt_tokens=210, completion_tokens=16), stop_reason="stop"),
            ],
        ])
        engine = ChatEngine(provider=provider, bridge=bridge)

        events = [
            e async for e in engine.chat(
                "inspect room 0x59",
                "oracle-mythic",
                system="You are Somaria-27B.",
                thinking=True,
                max_rounds=1,
            )
        ]

        answer = "".join(e.text for e in events if isinstance(e, TextEvent))
        self.assertEqual(answer, "Room 0x59 has 5 doors and staircase to 103.")
        self.assertEqual(len(provider.full_requests), 3)
        recovery_req = provider.full_requests[2]
        self.assertIsNone(recovery_req.tools)
        self.assertIs(recovery_req.thinking_enabled, False)
        self.assertIn("You are Somaria-27B.", recovery_req.system)
        self.assertIn("Tool calls are closed for this turn", recovery_req.system)
        done = next(e for e in events if isinstance(e, DoneEvent))
        self.assertEqual(done.stop_reason, "complete")
        self.assertTrue(done.ok)
        self.assertEqual(done.prompt_tokens, 510)
        self.assertEqual(done.completion_tokens, 50)
        self.assertEqual([r["kind"] for r in done.rounds], ["tool", "answer", "empty_recovery"])
        self.assertFalse(done.rounds[-1]["effective_limits"]["tools_enabled"])
        self.assertFalse(done.rounds[-1]["effective_limits"]["thinking_enabled"])

    async def test_empty_recovery_after_tools_preserves_empty_stop_telemetry_when_retry_still_empty(self) -> None:
        bridge = _CountingBridge()
        provider = _CapturingScriptedProvider([
            [CompletionChunk(tool_calls=[ToolCallDelta(id="c1", name="dungeon_list_sprites", arguments='{"room":"0x59"}')])],
            [reasoning("Thinking only"), CompletionChunk(usage=UsageInfo(prompt_tokens=100, completion_tokens=10), stop_reason="stop")],
            # Recovery retry still returns only <think> (empty visible answer):
            [text("<think>still empty</think>"), CompletionChunk(usage=UsageInfo(prompt_tokens=130, completion_tokens=8), stop_reason="stop")],
        ])
        engine = ChatEngine(provider=provider, bridge=bridge)

        events = [e async for e in engine.chat("inspect room 0x59", "oracle-mythic", thinking=True, max_rounds=6)]

        self.assertEqual(len(provider.full_requests), 3)
        done = next(e for e in events if isinstance(e, DoneEvent))
        self.assertEqual(done.stop_reason, "empty")
        self.assertFalse(done.ok)
        self.assertEqual([r["kind"] for r in done.rounds], ["tool", "answer", "empty_recovery"])
        self.assertEqual(done.rounds[-1]["visible_chars"], 0)

    async def test_empty_recovery_after_tools_preserves_length_and_denied_stop_telemetry(self) -> None:
        async def deny_writes(tool_name: str, *_args) -> bool:
            return tool_name != "workspace_write"

        bridge = _CountingBridge()
        provider = _CapturingScriptedProvider([
            [CompletionChunk(tool_calls=[ToolCallDelta(id="c1", name="workspace_write", arguments="{}")])],
            [CompletionChunk(tool_calls=[ToolCallDelta(id="c2", name="dungeon_list_sprites", arguments='{"room":"0x59"}')])],
            [reasoning("Empty after mixed rounds"), CompletionChunk(stop_reason="stop")],
            [text("Room 0x59 inspected; write skipped."), CompletionChunk(stop_reason="stop")],
        ])
        engine = ChatEngine(provider=provider, bridge=bridge, permission_hook=deny_writes)
        events = [e async for e in engine.chat("inspect", "oracle-mythic", thinking=True, max_rounds=6)]
        done = next(e for e in events if isinstance(e, DoneEvent))
        self.assertEqual(done.stop_reason, "denied")
        self.assertEqual(done.denied_tool_calls, 1)
        self.assertEqual("".join(e.text for e in events if isinstance(e, TextEvent)), "Room 0x59 inspected; write skipped.")

        length_provider = _CapturingScriptedProvider([
            [CompletionChunk(tool_calls=[ToolCallDelta(id="c1", name="dungeon_list_sprites", arguments='{"room":"0x59"}')])],
            [reasoning("Empty stop"), CompletionChunk(stop_reason="stop")],
            [text("Partial"), CompletionChunk(stop_reason="length")],
        ])
        length_engine = ChatEngine(provider=length_provider, bridge=_CountingBridge())
        length_events = [e async for e in length_engine.chat("inspect", "oracle-mythic", thinking=True, max_rounds=6)]
        length_done = next(e for e in length_events if isinstance(e, DoneEvent))
        self.assertEqual(length_done.stop_reason, "length")
        self.assertFalse(length_done.ok)
