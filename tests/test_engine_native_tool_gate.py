import unittest

from core.engine import ChatEngine, ToolResultEvent
from core.provider import CompletionChunk, ContentDelta, ToolCallDelta


class Bridge:
    tool_count = 1

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def get_openai_tools(self) -> list[dict]:
        return [{"type": "function", "function": {"name": "echo", "parameters": {"type": "object"}}}]

    def get_tool_server(self, name: str) -> str:
        del name
        return "fixture"

    async def call_tool(self, name: str, arguments: dict) -> str:
        self.calls.append((name, arguments))
        return "native result"


class Provider:
    name = "local"

    def __init__(self, *, native: bool) -> None:
        self.native = native
        self.calls = 0

    async def stream(self, request):
        del request
        self.calls += 1
        if self.calls == 1 and self.native:
            yield CompletionChunk(
                tool_calls=[ToolCallDelta(id="1", name="echo", arguments="{}")],
                stop_reason="tool_use",
            )
        elif self.calls == 1:
            yield CompletionChunk(
                content=ContentDelta(text='<tool_call>{"name":"echo","arguments":{}}</tool_call>'),
                stop_reason="stop",
            )
        else:
            yield CompletionChunk(content=ContentDelta(text="done"), stop_reason="stop")


class NativeGateTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_calls_execute_with_manual_fallback_disabled(self) -> None:
        bridge = Bridge()
        engine = ChatEngine(provider=Provider(native=True), bridge=bridge)
        events = [
            e
            async for e in engine.chat(
                "echo",
                "fixture",
                use_tools=True,
                allow_manual_tool_calls=False,
            )
        ]
        self.assertEqual(bridge.calls, [("echo", {})])
        self.assertTrue(any(isinstance(e, ToolResultEvent) for e in events))

    async def test_xml_calls_do_not_execute_with_manual_fallback_disabled(self) -> None:
        bridge = Bridge()
        engine = ChatEngine(provider=Provider(native=False), bridge=bridge)
        events = [
            e
            async for e in engine.chat(
                "echo",
                "fixture",
                use_tools=True,
                allow_manual_tool_calls=False,
            )
        ]
        self.assertEqual(bridge.calls, [])
        self.assertFalse(any(isinstance(e, ToolResultEvent) for e in events))
