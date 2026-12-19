"""Run one chat turn with no TTY and report it on stdout.

`z3cli --headless --prompt "..."` writes each turn event as one JSON-RPC
notification line, with the same `method` names that `--serve` clients
receive, then one final `headless/result` line. `z3cli --prompt "..."`
streams only the answer text to stdout and writes errors to stderr.

Exit codes:
    0    the turn answered
    1    the turn ended in an error, or never finished
    2    setup or usage error before the turn started
    3    --tool-policy denied a tool call or file review, or one timed out

`--permission-mode auto-read` runs read-only tools without consulting
--tool-policy, so `--permission-mode auto-read --tool-policy deny` gives a
read-only audit turn: reads run, writes and workspace_shell are refused.
`plan` does the same and also tells the model to answer with a plan.
    130  cancelled with Ctrl+C
"""

from __future__ import annotations

import argparse
import asyncio
import json
import signal
import sys
from typing import IO, TYPE_CHECKING

from app.ipc_schema import NotificationParams, error_params, make_notification
from core.permission_modes import PERMISSION_MODES, normalize_permission_mode

if TYPE_CHECKING:
    from app.serve import ServeState

EXIT_ANSWERED = 0
EXIT_TURN_FAILED = 1
EXIT_SETUP = 2
EXIT_POLICY = 3
EXIT_CANCELLED = 130

TOOL_POLICIES = ("deny", "allow")


def parse_headless_args(argv: list[str]) -> tuple[argparse.Namespace, list[str]]:
    """Split headless flags from the backend flags that `init_state` reads."""
    parser = argparse.ArgumentParser(prog="z3cli --headless", add_help=False)
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--prompt", required=True, help="Message to send; '-' reads stdin")
    parser.add_argument("--output", choices=("jsonl", "text"), default=None)
    parser.add_argument("--tool-policy", choices=TOOL_POLICIES, default="deny")
    parser.add_argument(
        "--permission-mode",
        default="manual",
        help=f"Session permission mode applied before --tool-policy ({', '.join(PERMISSION_MODES)})",
    )
    parsed, backend_args = parser.parse_known_args(argv)
    if parsed.output is None:
        parsed.output = "jsonl" if parsed.headless else "text"
    mode = normalize_permission_mode(parsed.permission_mode)
    if mode is None:
        parser.error(f"--permission-mode must be one of {', '.join(PERMISSION_MODES)}")
    parsed.permission_mode = mode
    return parsed, backend_args


class HeadlessSink:
    """Turn sink that prints events and keeps what the exit code needs."""

    def __init__(self, output: str, stdout: IO[str], stderr: IO[str]) -> None:
        self.output = output
        self.stdout = stdout
        self.stderr = stderr
        self.end_status = ""
        self.errors: list[str] = []
        self.answer_parts: list[str] = []
        self.model = ""
        self._streamed_text = False

    def notify(self, method: str, params: NotificationParams | None = None) -> None:
        payload: dict = params if isinstance(params, dict) else {}
        if method == "message" and payload.get("role") == "assistant":
            self.answer_parts.append(str(payload.get("content") or ""))
            self.model = str(payload.get("model") or self.model)
        elif method == "error":
            self.errors.append(str(payload.get("message") or ""))
        elif method == "done":
            self.end_status = str(payload.get("end_status") or "success")
        if self.output == "jsonl":
            self._write_line(make_notification(method, params))
        else:
            self._write_text(method, payload)

    def respond(self, req_id: int, result: object = None, error: str | None = None) -> None:
        # Headless sends no JSON-RPC requests, so only errors are kept.
        del req_id, result
        if error:
            self.errors.append(error)

    def finish(self, code: int, state: ServeState | None) -> None:
        """Write the closing `headless/result` line (JSONL output only)."""
        if self.output != "jsonl":
            return
        session_path = state.session.path if state is not None else None
        self._write_line(make_notification("headless/result", {  # type: ignore[arg-type]
            "exit_code": code,
            "end_status": self.end_status or "none",
            "model": self.model,
            "answer": "\n\n".join(part for part in self.answer_parts if part),
            "errors": self.errors,
            "policy_denials": list(state.policy_denials) if state is not None else [],
            "session_path": str(session_path) if session_path else "",
        }))

    def _write_line(self, payload: object) -> None:
        self.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self.stdout.flush()

    def _write_text(self, method: str, payload: dict) -> None:
        if method == "text":
            self.stdout.write(str(payload.get("delta") or ""))
            self.stdout.flush()
            self._streamed_text = True
        elif method == "error":
            self.stderr.write(f"error: {payload.get('message', '')}\n")
        elif method == "tool/permission_request" and payload.get("decision") == "deny":
            self.stderr.write(f"denied by --tool-policy: {payload.get('server', '')}:{payload.get('name', '')}\n")
        elif method == "done":
            if not self._streamed_text and self.answer_parts:
                self.stdout.write("\n\n".join(self.answer_parts))
            self.stdout.write("\n")
            self.stdout.flush()


def exit_code_for(sink: HeadlessSink, state: ServeState, *, interrupted: bool) -> int:
    if interrupted or sink.end_status == "cancelled":
        return EXIT_CANCELLED
    if state.policy_denials or state.permission_timeout_count or state.review_timeout_count:
        return EXIT_POLICY
    if sink.end_status != "success":
        return EXIT_TURN_FAILED
    return EXIT_ANSWERED


async def run_headless(
    argv: list[str],
    *,
    stdin: IO[str] = sys.stdin,
    stdout: IO[str] = sys.stdout,
    stderr: IO[str] = sys.stderr,
) -> int:
    try:
        parsed, backend_args = parse_headless_args(argv)
    except SystemExit:
        return EXIT_SETUP  # argparse already printed the usage error
    prompt = (stdin.read() if parsed.prompt == "-" else parsed.prompt).strip()
    sink = HeadlessSink(parsed.output, stdout, stderr)
    if not prompt:
        sink.notify("error", error_params("--prompt is empty"))
        sink.finish(EXIT_SETUP, None)
        return EXIT_SETUP

    from app.serve import _next_request_id, init_state, shutdown_state
    from app.turn_runner import run_budgeted_chat_request

    try:
        state = await init_state(backend_args, sink=sink)
    except SystemExit:
        return EXIT_SETUP  # parse_serve_args already printed the usage error
    except Exception as exc:
        sink.notify("error", error_params(f"setup failed: {exc}"))
        sink.finish(EXIT_SETUP, None)
        return EXIT_SETUP
    state.tool_policy = parsed.tool_policy
    state.permission_mode = parsed.permission_mode
    for warning in state.startup_warnings:
        stderr.write(f"warning: {warning}\n")

    request_id = _next_request_id(state)
    interrupted = False
    turn: asyncio.Task[None] | None = None
    signal_handler_installed = False
    old_sigint_handler = None

    def on_interrupt() -> None:
        # First Ctrl+C asks the engine to stop; a second one abandons the turn.
        nonlocal interrupted
        if interrupted:
            if turn is not None and not turn.done():
                turn.cancel()
            return
        interrupted = True
        state.cancel_count += 1
        state.mark_request_cancelled(request_id)

    loop = asyncio.get_running_loop()
    try:
        try:
            loop.add_signal_handler(signal.SIGINT, on_interrupt)
            signal_handler_installed = True
        except (NotImplementedError, RuntimeError):
            try:
                def _sigint_handler(signum: int, frame: object) -> None:
                    loop.call_soon_threadsafe(on_interrupt)

                old_sigint_handler = signal.signal(signal.SIGINT, _sigint_handler)
                signal_handler_installed = True
            except (ValueError, AttributeError):
                pass

        turn = asyncio.create_task(
            run_budgeted_chat_request(state, {"message": prompt}, request_id=request_id),
            name=f"headless:{request_id}",
        )
        try:
            await turn
        except asyncio.CancelledError:
            pass
    finally:
        if signal_handler_installed:
            if old_sigint_handler is not None:
                try:
                    signal.signal(signal.SIGINT, old_sigint_handler)
                except (ValueError, AttributeError):
                    pass
            else:
                try:
                    loop.remove_signal_handler(signal.SIGINT)
                except (NotImplementedError, RuntimeError):
                    pass
        if turn is not None and not turn.done():
            turn.cancel()
            try:
                await turn
            except asyncio.CancelledError:
                pass
            except Exception:
                pass
        await shutdown_state(state)

    code = exit_code_for(sink, state, interrupted=interrupted)
    sink.finish(code, state)
    return code


def headless_main(argv: list[str]) -> int:
    return asyncio.run(run_headless(argv))
