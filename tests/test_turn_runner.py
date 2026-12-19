import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.serve import ServeState
from app.turn_runner import handle_chat
from core.config import ModelConfig
from core.engine import DoneEvent, TextEvent, ToolCallEvent, ToolResultEvent
from core.session import Session


class TraceToolEngine:
    def cancel(self) -> None:
        return None

    async def chat(self, **kwargs):
        del kwargs
        yield TextEvent("Tracing.")
        yield ToolCallEvent("echo", '{"text":"hi"}', "mock", "call-9")
        yield ToolResultEvent("echo", "ok", "mock", "call-9")
        yield DoneEvent(prompt_tokens=2, completion_tokens=2)


class RecordingSink:
    def __init__(self) -> None:
        self.notifications: list[tuple[str, dict | None]] = []
        self.responses: list[tuple[int, object, str | None]] = []

    def notify(self, method: str, params: dict | None = None) -> None:
        self.notifications.append((method, params))

    def respond(self, req_id: int, result: object = None, error: str | None = None) -> None:
        self.responses.append((req_id, result, error))


class TurnSinkInjectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_handle_chat_reports_only_through_the_injected_sink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            state = ServeState()
            state.workspace = workspace
            state.models = {"nayru": ModelConfig(name="nayru", model_id="nayru", role="analysis")}
            state.active_model = "nayru"
            state.session = Session(workspace / "sessions")
            state.session.start(
                active_model=state.active_model,
                backend=state.backend_name,
                mode=state.mode,
                workspace=str(state.workspace),
                rom_path="",
                tools_enabled=state.tools_enabled,
                broadcast_models=state.broadcast_models,
            )
            state.get_engine = lambda _name: TraceToolEngine()  # type: ignore[method-assign]
            sink = RecordingSink()
            state.sink = sink

            def fail_stdout(*_args, **_kwargs) -> None:
                raise AssertionError("turn wrote to the stdio channel instead of the sink")

            with patch("app.serve._notify", side_effect=fail_stdout), patch(
                "app.serve._respond", side_effect=fail_stdout
            ), patch("app.turn_runner.resolve_request_model_name", return_value="nayru"):
                end_status, _tool_ms = await handle_chat(state, 7, {"message": "trace this"}, request_id="req-7")
            state.session.close()

        methods = [method for method, _params in sink.notifications]
        self.assertEqual(end_status, "success")
        self.assertEqual(methods[0], "message")
        self.assertIn("tool_call", methods)
        self.assertIn("tool_result", methods)
        self.assertEqual(methods[-1], "done")
        done = sink.notifications[-1][1]
        assert done is not None
        self.assertEqual(done.get("end_status"), "success")
        self.assertEqual(sink.responses, [(7, {"ok": True}, None)])


if __name__ == "__main__":
    unittest.main()
