import asyncio
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.headless import (
    EXIT_ANSWERED,
    EXIT_CANCELLED,
    EXIT_POLICY,
    EXIT_SETUP,
    EXIT_TURN_FAILED,
    HeadlessSink,
    exit_code_for,
    parse_headless_args,
    run_headless,
)
from app.launcher import is_headless_invocation
from app.serve import ServeState, parse_serve_args, shutdown_state
from core.config import ModelConfig
from core.engine import DoneEvent, ErrorEvent, TextEvent
from core.session import Session


class AnswerEngine:
    def cancel(self) -> None:
        return None

    async def chat(self, **kwargs):
        del kwargs
        yield TextEvent("Link starts at $7E0022.")
        yield DoneEvent(prompt_tokens=3, completion_tokens=5)


class FailingEngine:
    def cancel(self) -> None:
        return None

    async def chat(self, **kwargs):
        del kwargs
        yield ErrorEvent("backend returned 500")


class CaptureEngine:
    def __init__(self) -> None:
        self.captured_kwargs: list[dict] = []

    def cancel(self) -> None:
        return None

    async def chat(self, **kwargs):
        self.captured_kwargs.append(kwargs)
        yield TextEvent("ok")
        yield DoneEvent(prompt_tokens=2, completion_tokens=3)


class HeadlessArgTests(unittest.TestCase):
    def test_prompt_alone_defaults_to_text_and_deny(self) -> None:
        parsed, backend_args = parse_headless_args(["--prompt", "hi", "--model", "nayru", "--no-tools"])
        self.assertEqual(parsed.output, "text")
        self.assertEqual(parsed.tool_policy, "deny")
        self.assertEqual(backend_args, ["--model", "nayru", "--no-tools"])

    def test_permission_mode_defaults_to_manual_and_normalizes_aliases(self) -> None:
        parsed, backend_args = parse_headless_args(["--prompt", "hi", "--model", "nayru"])
        self.assertEqual(parsed.permission_mode, "manual")
        parsed, backend_args = parse_headless_args(["--prompt", "hi", "--permission-mode", "auto_read"])
        self.assertEqual(parsed.permission_mode, "auto-read")
        self.assertEqual(backend_args, [])

    def test_unknown_permission_mode_is_a_usage_error(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                parse_headless_args(["--prompt", "hi", "--permission-mode", "yolo"])

    def test_headless_flag_defaults_to_jsonl(self) -> None:
        parsed, _ = parse_headless_args(["--headless", "--prompt=hi", "--tool-policy", "allow"])
        self.assertEqual(parsed.output, "jsonl")
        self.assertEqual(parsed.tool_policy, "allow")

    def test_launcher_routes_prompt_to_headless_except_route_only_and_legacy(self) -> None:
        self.assertTrue(is_headless_invocation(["--prompt", "hi"]))
        self.assertTrue(is_headless_invocation(["--prompt=hi"]))
        self.assertTrue(is_headless_invocation(["--headless", "--prompt", "hi"]))
        self.assertFalse(is_headless_invocation(["--prompt", "hi", "--route-only"]))
        self.assertFalse(is_headless_invocation(["--legacy-repl", "--prompt", "hi"]))
        self.assertFalse(is_headless_invocation(["--model", "nayru"]))


class HeadlessSinkTests(unittest.TestCase):
    def test_jsonl_lines_are_serve_notifications_then_result(self) -> None:
        out = io.StringIO()
        sink = HeadlessSink("jsonl", out, io.StringIO())
        sink.notify("text", {"delta": "hi"})
        sink.notify("message", {"role": "assistant", "content": "hi", "model": "nayru"})
        sink.notify("done", {"end_status": "success"})
        state = ServeState()
        sink.finish(EXIT_ANSWERED, state)

        lines = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([line["method"] for line in lines], ["text", "message", "done", "headless/result"])
        self.assertTrue(all(line["jsonrpc"] == "2.0" for line in lines))
        result = lines[-1]["params"]
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(result["answer"], "hi")
        self.assertEqual(result["model"], "nayru")

    def test_text_output_streams_answer_and_sends_errors_to_stderr(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        sink = HeadlessSink("text", out, err)
        sink.notify("text", {"delta": "part one "})
        sink.notify("text", {"delta": "part two"})
        sink.notify("error", {"message": "tool failed"})
        sink.notify("tool/permission_request", {"name": "write_file", "server": "fs", "arguments": "{}", "decision": "deny"})
        sink.notify("done", {"end_status": "success"})
        self.assertEqual(out.getvalue(), "part one part two\n")
        self.assertIn("error: tool failed", err.getvalue())
        self.assertIn("denied by --tool-policy: fs:write_file", err.getvalue())

    def test_exit_code_precedence(self) -> None:
        def code(end_status: str, *, denials: int = 0, interrupted: bool = False) -> int:
            sink = HeadlessSink("jsonl", io.StringIO(), io.StringIO())
            sink.end_status = end_status
            state = ServeState()
            state.policy_denials = ["fs:write_file"] * denials
            return exit_code_for(sink, state, interrupted=interrupted)

        self.assertEqual(code("success"), EXIT_ANSWERED)
        self.assertEqual(code("error"), EXIT_TURN_FAILED)
        self.assertEqual(code(""), EXIT_TURN_FAILED)
        self.assertEqual(code("success", denials=1), EXIT_POLICY)
        self.assertEqual(code("error", denials=1), EXIT_POLICY)
        self.assertEqual(code("cancelled", denials=1), EXIT_CANCELLED)
        self.assertEqual(code("success", interrupted=True), EXIT_CANCELLED)


class ToolPolicyTests(unittest.IsolatedAsyncioTestCase):
    async def test_deny_policy_answers_at_once_and_records_the_denial(self) -> None:
        state = ServeState()
        state.tool_policy = "deny"
        events: list[tuple[str, dict | None]] = []
        state.sink.notify = lambda method, params=None: events.append((method, params))  # type: ignore[method-assign]

        approved = await asyncio.wait_for(
            state._tool_permission_hook("workspace_read", '{"path":"README.md"}', "fs", "call-1"),
            timeout=1,
        )

        self.assertFalse(approved)
        self.assertEqual(state.policy_denials, ["fs:workspace_read"])
        self.assertEqual(events[0][0], "tool/permission_request")
        assert events[0][1] is not None
        self.assertEqual(events[0][1].get("decision"), "deny")
        self.assertIsNone(state.tool_decision)

    async def test_allow_policy_approves_without_waiting(self) -> None:
        state = ServeState()
        state.tool_policy = "allow"
        state.sink.notify = lambda method, params=None: None  # type: ignore[method-assign]
        approved = await asyncio.wait_for(
            state._tool_permission_hook("workspace_read", "{}", "fs", "call-2"),
            timeout=1,
        )
        self.assertTrue(approved)
        self.assertEqual(state.policy_denials, [])


class RunHeadlessTests(unittest.IsolatedAsyncioTestCase):
    async def _run(self, argv: list[str], engine: object, *, stdin: str = "") -> tuple[int, str, str]:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        workspace = Path(tmp.name)

        async def fake_init_state(_args, *, defer_tool_bridge=False, sink=None):
            del defer_tool_bridge
            parsed = parse_serve_args(_args)
            state = ServeState()
            if sink is not None:
                state.sink = sink
            state.workspace = workspace
            state.tools_enabled = False
            state.temperature = float(parsed.temperature)
            state.max_tokens = int(parsed.max_tokens)
            backend_name = str(parsed.backend).lower()
            if backend_name in ("studio", "llamacpp", "mock"):
                state.backend_name = backend_name
            state.llamacpp_model = parsed.llamacpp_model
            state.models = {
                "nayru": ModelConfig(name="nayru", model_id="nayru", role="analysis"),
                parsed.llamacpp_model: ModelConfig(
                    name=parsed.llamacpp_model,
                    model_id=parsed.llamacpp_model,
                    role="fast local main model",
                ),
            }
            state.active_model = "nayru"
            state.session = Session(workspace / "sessions")
            state.session.start(
                active_model=state.active_model,
                backend=state.backend_name,
                mode=state.mode,
                workspace=str(workspace),
                rom_path="",
                tools_enabled=False,
                broadcast_models=[],
            )
            state.get_engine = lambda _name: engine  # type: ignore[method-assign]
            return state

        out, err = io.StringIO(), io.StringIO()
        with patch("app.serve.init_state", side_effect=fake_init_state), patch(
            "app.turn_runner.resolve_request_model_name", return_value="nayru"
        ), patch("app.turn_runner._emit_request_telemetry"):
            code = await run_headless(argv, stdin=io.StringIO(stdin), stdout=out, stderr=err)
        return code, out.getvalue(), err.getvalue()

    async def test_jsonl_run_answers_with_exit_zero(self) -> None:
        code, out, _err = await self._run(["--headless", "--prompt", "where does Link start?"], AnswerEngine())
        lines = [json.loads(line) for line in out.splitlines()]
        methods = [line["method"] for line in lines]
        self.assertEqual(code, EXIT_ANSWERED)
        self.assertIn("text", methods)
        self.assertEqual(methods[-2:], ["done", "headless/result"])
        result = lines[-1]["params"]
        self.assertEqual(result["end_status"], "success")
        self.assertIn("$7E0022", result["answer"])

    async def test_text_run_reads_prompt_from_stdin(self) -> None:
        code, out, _err = await self._run(["--prompt", "-"], AnswerEngine(), stdin="where does Link start?\n")
        self.assertEqual(code, EXIT_ANSWERED)
        self.assertEqual(out, "Link starts at $7E0022.\n")

    async def test_engine_error_exits_one(self) -> None:
        code, out, _err = await self._run(["--headless", "--prompt", "hi"], FailingEngine())
        result = json.loads(out.splitlines()[-1])["params"]
        self.assertEqual(code, EXIT_TURN_FAILED)
        self.assertIn("backend returned 500", " ".join(result["errors"]))

    async def test_usage_errors_exit_two(self) -> None:
        code, out, _err = await self._run(["--headless", "--prompt", "   "], AnswerEngine())
        self.assertEqual(code, EXIT_SETUP)
        self.assertEqual(json.loads(out.splitlines()[-1])["params"]["exit_code"], EXIT_SETUP)
        with patch("sys.stderr", new=io.StringIO()):
            code, _out, _err = await self._run(["--prompt", "hi", "--tool-policy", "maybe"], AnswerEngine())
        self.assertEqual(code, EXIT_SETUP)

    async def test_signal_handler_unsupported_runs_turn_and_shuts_down(self) -> None:
        loop = asyncio.get_running_loop()
        shutdown_calls = 0

        async def tracked_shutdown(state):
            nonlocal shutdown_calls
            shutdown_calls += 1
            await shutdown_state(state)

        with patch.object(loop, "add_signal_handler", side_effect=NotImplementedError), patch(
            "app.serve.shutdown_state", side_effect=tracked_shutdown
        ):
            code, out, _err = await self._run(
                ["--headless", "--prompt", "where does Link start?"],
                AnswerEngine(),
            )

        self.assertEqual(code, EXIT_ANSWERED)
        self.assertEqual(shutdown_calls, 1)
        lines = [json.loads(line) for line in out.splitlines()]
        self.assertEqual(lines[-1]["method"], "headless/result")
        self.assertEqual(lines[-1]["params"]["exit_code"], EXIT_ANSWERED)
        self.assertIn("$7E0022", lines[-1]["params"]["answer"])

    async def test_sampling_flags_carried_to_engine(self) -> None:
        engine = CaptureEngine()
        code, _out, _err = await self._run(
            [
                "--headless",
                "--prompt",
                "test sampling",
                "--backend",
                "llamacpp",
                "--temperature",
                "0.73",
                "--max-tokens",
                "17",
            ],
            engine,
        )
        self.assertEqual(code, EXIT_ANSWERED)
        self.assertEqual(len(engine.captured_kwargs), 1)
        self.assertEqual(engine.captured_kwargs[0]["temperature"], 0.73)
        self.assertEqual(engine.captured_kwargs[0]["max_tokens"], 17)

    async def test_sampling_flags_keep_serve_defaults_when_omitted(self) -> None:
        engine = CaptureEngine()
        code, _out, _err = await self._run(
            [
                "--headless",
                "--prompt",
                "test defaults",
                "--backend",
                "llamacpp",
            ],
            engine,
        )
        self.assertEqual(code, EXIT_ANSWERED)
        self.assertEqual(len(engine.captured_kwargs), 1)
        self.assertEqual(engine.captured_kwargs[0]["temperature"], 0.2)
        # --backend llamacpp now honours the registered model's options; the
        # default llamacpp model (oracle-fast) registers max_tokens = 2048.
        self.assertEqual(engine.captured_kwargs[0]["max_tokens"], 2048)


if __name__ == "__main__":
    unittest.main()
