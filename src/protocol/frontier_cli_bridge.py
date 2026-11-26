"""Model-agnostic frontier CLI subagent bridge for local z3cli agents.

Discovers installed frontier CLI surfaces (``agy``, ``claude``, ``codex``) at
runtime and invokes them cleanly as bounded headless subagents using each CLI's
configured default model (never hardcoded or pinned to a specific model ID).
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import shutil
import time
from typing import Any, Awaitable, Callable


FRONTIER_SURFACE_ORDER = ("agy", "claude", "codex")
_TOOL_NAMES = frozenset({"list_frontier_surfaces", "ask_frontier_agent"})
_VALID_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})
_FORBIDDEN_CREDENTIAL_SEGMENTS = frozenset({".ssh", ".gnupg", ".aws", ".kube"})
_FORBIDDEN_CREDENTIAL_FILES = frozenset({
    ".env",
    ".bridge.env",
    ".git-credentials",
    ".netrc",
    "id_rsa",
    "id_ed25519",
    "auth.json",
})
_FORBIDDEN_EXTENSIONS = frozenset({".pem", ".key", ".p12", ".pfx"})

FRONTIER_ESCALATION_GUIDANCE = (
    "Stay local first (`label_lookup`, `grep_disasm`, `workspace_read`, `afs_search`, "
    "`read_skill`, `z3ed`, Mesen2) for concrete symbol checks, file inspection, and builds. "
    "Escalate via `ask_frontier_agent` (keep `read_only=true`, omit `model` to use each CLI's "
    "configured default) when blocked after local checks, debugging multi-bank/crash ambiguities, "
    "evaluating architecture tradeoffs, or wanting an independent patch/plan review. Pass a "
    "focused self-contained prompt plus only relevant `focus_files` inside the workspace."
)

SubprocessRunner = Callable[
    [list[str], Path, dict[str, str], float],
    Awaitable[tuple[int, str, str]],
]


def _default_binary_resolver(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    fallback_dirs = (
        Path.home() / "src" / "config" / "dotfiles" / "bin",
        Path("/opt/homebrew/bin"),
        Path("/usr/local/bin"),
        Path.home() / ".local" / "bin",
    )
    for directory in fallback_dirs:
        candidate = directory / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def discover_frontier_surfaces(
    binary_resolver: Callable[[str], str | None] | None = None,
) -> dict[str, Any]:
    """Return available frontier agent CLI surfaces without pinning any model ID."""
    resolver = binary_resolver if binary_resolver is not None else _default_binary_resolver
    surfaces: list[dict[str, Any]] = []
    available_names: list[str] = []
    for name in FRONTIER_SURFACE_ORDER:
        binary = resolver(name) or ""
        available = bool(binary)
        if available:
            available_names.append(name)
        surfaces.append({
            "name": name,
            "available": available,
            "binary": binary,
            "default_mode": "read_only",
            "model_policy": "cli_default_unpinned",
            "supports_effort": name in ("agy", "claude"),
            "supports_model_override": True,
        })
    return {
        "ok": True,
        "surfaces": surfaces,
        "available_names": available_names,
        "preferred_default": available_names[0] if available_names else "",
        "guidance": FRONTIER_ESCALATION_GUIDANCE,
    }


def _build_cli_argv(
    *,
    surface: str,
    binary: str,
    prompt: str,
    workspace: Path,
    read_only: bool,
    model: str = "",
    effort: str = "",
) -> list[str]:
    clean_model = str(model or "").strip()
    clean_effort = str(effort or "").strip().lower()
    if clean_effort and clean_effort not in _VALID_EFFORTS:
        raise ValueError(
            f"Unsupported effort {effort!r}; expected one of {sorted(_VALID_EFFORTS)}"
        )

    if surface == "agy":
        argv = [
            binary,
            "-p",
            prompt,
            "--mode",
            "plan" if read_only else "accept-edits",
            "--output-format",
            "json",
        ]
        if clean_effort:
            argv.extend(["--effort", clean_effort])
        if clean_model:
            argv.extend(["--model", clean_model])
        return argv

    if surface == "claude":
        argv = [
            binary,
            "-p",
            prompt,
            "--permission-mode",
            "plan" if read_only else "acceptEdits",
            "--output-format",
            "json",
        ]
        if clean_effort:
            argv.extend(["--effort", clean_effort])
        if clean_model:
            argv.extend(["--model", clean_model])
        return argv

    if surface == "codex":
        argv = [
            binary,
            "exec",
            "-s",
            "read-only" if read_only else "workspace-write",
            "--ephemeral",
            "--cd",
            str(workspace),
            "--skip-git-repo-check",
            "--json",
        ]
        if clean_model:
            argv.extend(["-m", clean_model])
        argv.append(prompt)
        return argv

    raise ValueError(f"Unsupported frontier surface: {surface!r}")


def _extract_text_value(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        parts = [_extract_text_value(item) for item in value]
        return "\n".join(p for p in parts if p).strip()
    if isinstance(value, dict):
        for key in ("result", "response", "text", "content", "message"):
            if key in value:
                extracted = _extract_text_value(value[key])
                if extracted:
                    return extracted
    return ""


def _parse_frontier_output(stdout: str, surface: str) -> tuple[str, str]:
    """Extract readable answer text and optional error from CLI stdout."""
    raw = (stdout or "").strip()
    if not raw:
        return "", ""

    # Single JSON response (agy / claude --output-format json)
    if surface in ("agy", "claude"):
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, dict):
            answer = _extract_text_value(payload)
            err = ""
            if payload.get("is_error") or payload.get("error"):
                err = _extract_text_value(payload.get("error") or payload.get("result") or payload)
            return answer, err

    # JSONL event stream (codex exec --json) or mixed JSON lines
    collected_messages: list[str] = []
    last_error = ""
    parsed_any_json = False
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            evt = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if not isinstance(evt, dict):
            continue
        parsed_any_json = True
        item = evt.get("item") if isinstance(evt.get("item"), dict) else None
        if item and item.get("type") == "agent_message":
            msg = _extract_text_value(item)
            if msg:
                collected_messages.append(msg)
                continue
        if evt.get("type") in ("message", "result", "response") or "result" in evt or "response" in evt:
            msg = _extract_text_value(evt)
            if msg:
                collected_messages.append(msg)
                continue
        if evt.get("type") == "error" or evt.get("error"):
            err = _extract_text_value(evt.get("error") or evt.get("message") or evt)
            if err:
                last_error = err

    if collected_messages:
        return collected_messages[-1], last_error
    if parsed_any_json and last_error:
        return "", last_error

    # Fallback: last non-empty text line/block
    return raw, last_error


async def _default_subprocess_runner(
    argv: list[str],
    cwd: Path,
    env: dict[str, str],
    timeout_s: float,
) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=str(cwd),
        env=env,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise
    return (
        int(proc.returncode if proc.returncode is not None else -1),
        stdout_b.decode("utf-8", errors="replace"),
        stderr_b.decode("utf-8", errors="replace"),
    )


class FrontierCLIBridge:
    """Invoke installed agent CLIs (`agy`, `claude`, `codex`) as bounded subagents."""

    SERVER_NAME = "frontier_cli"

    def __init__(
        self,
        workspace: Path,
        *,
        binary_resolver: Callable[[str], str | None] | None = None,
        runner: SubprocessRunner | None = None,
        allow_writes: bool = False,
        default_timeout_s: int = 120,
    ):
        self.workspace = Path(workspace).expanduser().resolve()
        self._binary_resolver = binary_resolver
        self._runner = runner or _default_subprocess_runner
        self._allow_writes = bool(allow_writes)
        self._default_timeout_s = max(15, min(int(default_timeout_s), 300))

    async def connect(self) -> list[str]:
        return []

    def get_openai_tools(self) -> list[dict]:
        return [
            {
                "type": "function",
                "function": {
                    "name": "list_frontier_surfaces",
                    "description": (
                        "Discover installed frontier CLI agent surfaces ('agy', 'claude', 'codex'), "
                        "their read-only defaults, and general escalation guidance. No model IDs are pinned."
                    ),
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "ask_frontier_agent",
                    "description": (
                        "Delegate a hard question, architecture tradeoff, or review request to an "
                        "installed frontier CLI agent (`agy`, `claude`, or `codex`) in bounded "
                        "read-only mode by default. Leave `model` empty to use the CLI's default."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "prompt": {
                                "type": "string",
                                "description": (
                                    "Self-contained question, findings already gathered locally, "
                                    "and what concrete answer or review is needed."
                                ),
                            },
                            "surface": {
                                "type": "string",
                                "description": "CLI surface to call: 'auto' (first available), 'agy', 'claude', or 'codex'.",
                                "default": "auto",
                            },
                            "focus_files": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "Optional workspace-relative file paths for the frontier agent to inspect.",
                            },
                            "read_only": {
                                "type": "boolean",
                                "description": "Keep subagent strictly read-only (default true; write mode disabled by default).",
                                "default": True,
                            },
                            "timeout_s": {
                                "type": "integer",
                                "description": "Timeout in seconds (15-300, default 120).",
                                "default": 120,
                                "minimum": 15,
                                "maximum": 300,
                            },
                            "model": {
                                "type": "string",
                                "description": "Optional explicit CLI model override; omit/empty to use the CLI's configured default.",
                            },
                            "effort": {
                                "type": "string",
                                "description": "Optional reasoning effort ('low', 'medium', 'high', 'xhigh', 'max') where supported.",
                            },
                        },
                        "required": ["prompt"],
                    },
                },
            },
        ]

    async def call_tool(self, name: str, arguments: dict) -> str:
        args = arguments if isinstance(arguments, dict) else {}
        if name == "list_frontier_surfaces":
            return json.dumps(
                discover_frontier_surfaces(self._binary_resolver),
                ensure_ascii=False,
                indent=2,
            )
        if name == "ask_frontier_agent":
            return await self._ask_frontier_agent(args)
        return json.dumps({"ok": False, "error": f"Unknown frontier_cli tool '{name}'"})

    def get_tool_server(self, tool_name: str) -> str:
        return self.SERVER_NAME if tool_name in _TOOL_NAMES else "unknown"

    def is_write_tool(self, tool_name: str) -> bool | None:
        # Read-only frontier consultation works under ReadOnlyBridge; write mode is gated inside _ask_frontier_agent.
        return False if tool_name in _TOOL_NAMES else None

    @property
    def tool_count(self) -> int:
        return len(_TOOL_NAMES)

    @property
    def server_names(self) -> list[str]:
        return [self.SERVER_NAME]

    @property
    def server_tool_counts(self) -> dict[str, int]:
        return {self.SERVER_NAME: len(_TOOL_NAMES)}

    async def close(self) -> None:
        return None

    def _validate_focus_files(self, raw_files: Any) -> list[str]:
        if raw_files is None:
            return []
        if not isinstance(raw_files, list):
            raise ValueError("focus_files must be a list of workspace file paths")
        validated: list[str] = []
        for entry in raw_files[:20]:
            text = str(entry or "").strip()
            if not text:
                continue
            path_obj = Path(text).expanduser()
            if ".." in path_obj.parts:
                raise ValueError(f"focus_files cannot contain '..' traversal: {text!r}")
            candidate = path_obj if path_obj.is_absolute() else (self.workspace / path_obj)
            resolved = candidate.resolve()
            if not resolved.is_relative_to(self.workspace):
                raise ValueError(f"focus_files path must stay inside workspace: {text!r}")
            lower_parts = {part.lower() for part in path_obj.parts}
            if lower_parts & _FORBIDDEN_CREDENTIAL_SEGMENTS:
                raise ValueError(f"Refusing sensitive credential directory in focus_files: {text!r}")
            lower_name = resolved.name.lower()
            if (
                lower_name in _FORBIDDEN_CREDENTIAL_FILES
                or lower_name.startswith(".env.")
                or resolved.suffix.lower() in _FORBIDDEN_EXTENSIONS
                or "credential" in lower_name
                or "secret" in lower_name
            ):
                raise ValueError(f"Refusing sensitive credential file in focus_files: {text!r}")
            rel = str(resolved.relative_to(self.workspace))
            if rel not in validated:
                validated.append(rel)
        return validated

    def _error_response(
        self,
        *,
        surface: str,
        binary: str,
        read_only: bool,
        model_override_used: bool,
        error: str,
        exit_code: int = -1,
        duration_ms: float = 0.0,
        stderr_excerpt: str = "",
    ) -> str:
        return json.dumps(
            {
                "ok": False,
                "surface": surface,
                "binary": binary,
                "read_only": read_only,
                "model_override_used": model_override_used,
                "exit_code": exit_code,
                "duration_ms": duration_ms,
                "answer": "",
                "stderr_excerpt": stderr_excerpt,
                "error": error,
            },
            ensure_ascii=False,
        )

    async def _ask_frontier_agent(self, arguments: dict[str, Any]) -> str:
        prompt = str(arguments.get("prompt") or "").strip()
        raw_surface = str(arguments.get("surface") or "auto").strip().lower()
        raw_read_only = arguments.get("read_only", True)
        read_only = bool(raw_read_only) if isinstance(raw_read_only, bool) else str(raw_read_only).lower() not in ("false", "0", "no")
        model = str(arguments.get("model") or "").strip()
        effort = str(arguments.get("effort") or "").strip()
        raw_timeout = arguments.get("timeout_s", self._default_timeout_s)
        try:
            timeout_s = max(15, min(int(raw_timeout if raw_timeout is not None else self._default_timeout_s), 300))
        except (TypeError, ValueError):
            timeout_s = self._default_timeout_s

        if not prompt:
            return self._error_response(
                surface=raw_surface,
                binary="",
                read_only=read_only,
                model_override_used=bool(model),
                error="prompt is required and cannot be empty",
            )

        if not read_only and not (
            self._allow_writes and os.environ.get("Z3CLI_ALLOW_FRONTIER_WRITE") == "1"
        ):
            return self._error_response(
                surface=raw_surface,
                binary="",
                read_only=False,
                model_override_used=bool(model),
                error="Write-mode frontier calls are disabled (read_only=False requires allow_writes and Z3CLI_ALLOW_FRONTIER_WRITE=1).",
            )

        discovery = discover_frontier_surfaces(self._binary_resolver)
        by_name = {s["name"]: s for s in discovery["surfaces"]}
        if raw_surface in ("", "auto"):
            chosen_surface = discovery["preferred_default"]
            if not chosen_surface:
                return self._error_response(
                    surface="auto",
                    binary="",
                    read_only=read_only,
                    model_override_used=bool(model),
                    error="No frontier CLI surface ('agy', 'claude', 'codex') is available on PATH.",
                )
        elif raw_surface not in by_name:
            return self._error_response(
                surface=raw_surface,
                binary="",
                read_only=read_only,
                model_override_used=bool(model),
                error=f"Unknown frontier surface {raw_surface!r}; choose from {list(FRONTIER_SURFACE_ORDER)} or 'auto'.",
            )
        else:
            chosen_surface = raw_surface

        surface_info = by_name[chosen_surface]
        binary = str(surface_info.get("binary") or "")
        if not surface_info.get("available") or not binary:
            return self._error_response(
                surface=chosen_surface,
                binary="",
                read_only=read_only,
                model_override_used=bool(model),
                error=f"Frontier surface {chosen_surface!r} is not installed or executable on this host.",
            )

        try:
            focus_files = self._validate_focus_files(arguments.get("focus_files"))
        except ValueError as exc:
            return self._error_response(
                surface=chosen_surface,
                binary=binary,
                read_only=read_only,
                model_override_used=bool(model),
                error=str(exc),
            )

        full_prompt = prompt
        if focus_files:
            file_lines = "\n".join(f"- {path}" for path in focus_files)
            full_prompt = f"{prompt}\n\nFocus files in workspace ({self.workspace}):\n{file_lines}"

        try:
            argv = _build_cli_argv(
                surface=chosen_surface,
                binary=binary,
                prompt=full_prompt,
                workspace=self.workspace,
                read_only=read_only,
                model=model,
                effort=effort,
            )
        except ValueError as exc:
            return self._error_response(
                surface=chosen_surface,
                binary=binary,
                read_only=read_only,
                model_override_used=bool(model),
                error=str(exc),
            )

        env = dict(os.environ)
        if read_only:
            env.pop("Z3CLI_ALLOW_FRONTIER_WRITE", None)

        t0 = time.monotonic()
        try:
            exit_code, stdout, stderr = await self._runner(argv, self.workspace, env, float(timeout_s))
        except asyncio.TimeoutError:
            elapsed = round((time.monotonic() - t0) * 1000.0, 1)
            return self._error_response(
                surface=chosen_surface,
                binary=binary,
                read_only=read_only,
                model_override_used=bool(model),
                duration_ms=elapsed,
                error=f"{chosen_surface} timed out after {timeout_s}s",
            )
        except OSError as exc:
            elapsed = round((time.monotonic() - t0) * 1000.0, 1)
            return self._error_response(
                surface=chosen_surface,
                binary=binary,
                read_only=read_only,
                model_override_used=bool(model),
                duration_ms=elapsed,
                error=f"Failed to invoke {chosen_surface}: {exc}",
            )

        elapsed = round((time.monotonic() - t0) * 1000.0, 1)
        stderr_excerpt = (stderr or "").strip()[:500]
        answer, parsed_err = _parse_frontier_output(stdout, chosen_surface)
        ok = exit_code == 0 and bool(answer) and not parsed_err
        error = ""
        if not ok:
            error = parsed_err or (stderr_excerpt if exit_code != 0 else "") or (
                f"{chosen_surface} exited with code {exit_code}" if exit_code != 0 else f"{chosen_surface} returned an empty response"
            )

        return json.dumps(
            {
                "ok": ok,
                "surface": chosen_surface,
                "binary": binary,
                "read_only": read_only,
                "model_override_used": bool(model),
                "exit_code": exit_code,
                "duration_ms": elapsed,
                "answer": answer,
                "stderr_excerpt": stderr_excerpt,
                "error": error,
            },
            ensure_ascii=False,
        )
