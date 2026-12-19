"""JSON-RPC stdio server mode for z3cli.

Reads JSON-RPC requests from stdin, streams events as JSON-RPC
notifications to stdout. This is the backend for the Ink frontend.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import re
import select
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.version import __version__
from app import workbench
from app.backends import DEFAULT_LLAMACPP_API_BASE, LMStudioBackend, LlamaCppBackend
from app.ipc_schema import (
    LoadedModelRuntimeInfo,
    NotificationParams,
    ReadyModelInfo,
    ReadyParams,
    context_compacted_params,
    error_params,
    make_notification,
    make_response,
    subagent_done_params,
    subagent_error_params,
    subagent_start_params,
    subagent_text_params,
    subagent_thinking_params,
    subagent_tool_call_params,
    subagent_tool_result_params,
    tool_permission_request_params,
    verification_result_params,
    tool_review_request_params,
)
from core.config import (
    API_BASE, MCP_CONFIG_PATH, REGISTRY_PATH, ModelConfig, Z3UI_MODEL_ORDER,
    direct_model_selection_error,
    is_advanced_model, is_z3ui_model, is_z3ui_model_entry,
    load_llamacpp_nodes, load_registry, load_studio_nodes, list_zelda_models, rollout_warnings,
)
from core.engine import (
    ChatEngine, 
)
from core.compaction import (
    CompactionPolicy, ConversationCompactor, ProviderSummarizer,
)
from core.fim import build_fim_prompt
from core.provider import LocalProvider, Provider, create_provider
from core.subagent import (
    SubagentConfig, SubagentContext, SubagentDoneEvent, SubagentErrorEvent,
    SubagentEvent, SubagentRunner, SubagentStartEvent, SubagentTextEvent,
    SubagentThinkingEvent, SubagentToolCallEvent, SubagentToolResultEvent,
    format_subagent_summary, get_current_subagent,
)
from protocol.lmstudio import ensure_server, total_loaded_model_bytes
from app.runtime import (
    DEFAULT_ACTIVE_MODEL, DEFAULT_BROADCAST_MODELS, DEFAULT_LLAMACPP_MODEL, DEFAULT_ROM,
    DEFAULT_WORKSPACE, LSP_CONTEXT_MODES, ORCHESTRATOR_MODE, SPECIALIST_NAMES, VALID_BACKENDS, VALID_MODES,
    add_attachment_context_packs,
    add_construct_context_packs,
    build_harness_prompt, current_model_name,
    blocked_model_reason,
    choose_startup_model,
    default_orchestrator_model, engine_key, enrich_prompt_with_attachments, enrich_prompt_with_construct_refs, 
    ensure_model_available, ensure_targets_available,
    load_enriched_focus_file, lsp_context_status_label, mode_usage_text, normalize_lsp_context_mode, normalize_mode,
    oracle_prompting_tips_text,
    resolve_existing_model_name, resolve_message_attachments, resolve_message_construct_refs, 
    resolve_targets, resolve_targets_with_reason,
)
from app.shared_runtime import (
    active_model_name,
    available_route_targets,
    apply_use_target,
    compact_session_history,
    clear_focus_context as _clear_focus_context,
    ensure_shell,
    get_backend,
    get_or_create_engine,
    model_catalog_infos,
    permission_rule_key as _permission_rule_key,
    persist_state as _persist_state,
    primary_model_infos,
    refresh_focus_context as _refresh_focus_context,
    loaded_model_runtime_infos,
    resolve_focus_context as _resolve_focus_context,
    resolve_request_model_name,
    restore_runtime_state as _restore_runtime_state,
    route_list_include_advanced,
    select_studio_node,
    select_llamacpp_node,
    set_backend,
    set_focus_context as _set_focus_context,
    smoke_current_route,
    state_permission_rules,
    use_lean_llamacpp_prompt,
    z3ui_model_infos,
)
from services.router.route.contract import (
    active_route_name,
    list_routes_response,
    route_from_entry,
    route_probe_response,
    select_route_response,
)
from app.inventory_client import InventoryClient, close_inventory_sidecar
from services.inventory.cache import InventoryCache
from services.inventory.contract import inventory_query_response, inventory_snapshot, timestamp_now
from app.shell_session import PersistentShellSession
from app.verify import run_verification_hooks, select_verification_commands
from app.write_review import (
    ToolWriteContext, build_review_preview, detect_changes, looks_like_write_tool,
    prepare_write_context, restore_write_context,
)
from app.checkpoints import CheckpointStore
from core.task_lanes import TaskLaneStore, VALID_TASK_STATUSES, build_dispatch_prompt
from core.permission_modes import (
    DEFAULT_PERMISSION_MODE, PERMISSION_MODE_ACCEPT_EDITS, PERMISSION_MODES,
    bridge_declares_write, decide_permission, normalize_permission_mode,
)
from core.usage_meter import UsageMeter
from core.session import (
    Session, export_training, find_session, list_sessions, load_session_bundle,
    load_session_bundle_without_thinking,
)
from core.tool_bridge import ToolBridge
from app.tooling import connect_tool_bridge, wrap_bridge_for_model
from app.turn_runner import TurnSink, run_budgeted_chat_request

DEFAULT_PERMISSION_WAIT_TIMEOUT_S = float(os.environ.get("Z3CLI_TOOL_PERMISSION_TIMEOUT_S", "300"))
DEFAULT_REVIEW_WAIT_TIMEOUT_S = float(os.environ.get("Z3CLI_TOOL_REVIEW_TIMEOUT_S", "300"))
DEFAULT_MODEL_RETRY_MAX = int(os.environ.get("Z3CLI_MODEL_RETRY_MAX", "2"))
DEFAULT_MODEL_RETRY_BACKOFF_BASE_S = float(os.environ.get("Z3CLI_MODEL_RETRY_BACKOFF_BASE_S", "0.75"))
DEFAULT_TOOL_EXEC_TIMEOUT_S = float(os.environ.get("Z3CLI_TOOL_EXEC_TIMEOUT_S", "120"))
DEFAULT_MAX_INFLIGHT_MODEL_CALLS = int(os.environ.get("Z3CLI_MAX_INFLIGHT_MODEL_CALLS", "1"))
DEFAULT_MAX_INFLIGHT_TOOLS = int(os.environ.get("Z3CLI_MAX_INFLIGHT_TOOLS", "2"))
DEFAULT_EXEC_QUEUE_DEPTH = int(os.environ.get("Z3CLI_EXEC_QUEUE_DEPTH", "4"))
DEFAULT_REQUEST_METRIC_SAMPLE_LIMIT = int(os.environ.get("Z3CLI_REQUEST_METRIC_SAMPLE_LIMIT", "256"))
DEFAULT_REQUEST_TELEMETRY_STDERR = str(
    os.environ.get("Z3CLI_REQUEST_TELEMETRY_STDERR", "1"),
).strip().lower() not in {"0", "false", "off", "no"}
DEFAULT_INVENTORY_TTL_MS = int(os.environ.get("Z3CLI_INVENTORY_TTL_MS", "5000"))
DEFAULT_INVENTORY_TRANSPORT = str(os.environ.get("Z3CLI_INVENTORY_TRANSPORT", "auto") or "auto").strip()
_COLLISION_WARNING_RE = re.compile(
    r"^tool collision: tool name '([^']+)' collided between '([^']+)' \(kept\) and '([^']+)' "
    r"\(renamed to '([^']+)'\)$",
)


def _allowed_z3ui_model_names(state: "ServeState") -> list[str]:
    return [
        str(model["name"])
        for model in z3ui_model_infos(state)
        if bool(model.get("selectable", True))
        and not blocked_model_reason(state.models.get(str(model["name"])))
    ]


def _allowed_z3ui_advanced_model_names(state: "ServeState") -> list[str]:
    names: list[str] = []
    for model_info in model_catalog_infos(state, include_advanced=True):
        name = str(model_info["name"])
        model = state.models.get(name)
        if model is None or not model.is_local:
            continue
        if not is_advanced_model(model):
            continue
        if not bool(model_info.get("selectable", True)):
            continue
        if blocked_model_reason(model):
            continue
        names.append(name)
    return names


def _allowed_z3ui_command_model_names(state: "ServeState") -> list[str]:
    allowed: list[str] = []
    for name in [*_allowed_z3ui_model_names(state), *_allowed_z3ui_advanced_model_names(state)]:
        if name not in allowed:
            allowed.append(name)
    return allowed


def _z3ui_model_policy_error(state: "ServeState", model_name: str) -> str:
    allowed = _allowed_z3ui_model_names(state)
    if allowed:
        advanced = _allowed_z3ui_advanced_model_names(state)
        suffix = ""
        if advanced:
            suffix = "; advanced manual models are listed under /models catalog advanced"
        return f"Model '{model_name}' is not available in z3ui. Choose one of: {', '.join(allowed)}{suffix}"
    fallback = ", ".join(Z3UI_MODEL_ORDER)
    return (
        f"Model '{model_name}' is not available in z3ui. "
        f"No supported z3ui models are currently unblocked. Preferred set: {fallback}"
    )


def _coerce_z3ui_active_model(state: "ServeState", requested_name: str) -> str | None:
    current_name = state.active_model
    current_model = state.models.get(state.active_model)
    allowed = _allowed_z3ui_model_names(state)
    if current_name in allowed:
        return None
    if allowed:
        fallback_model = allowed[0]
        display_name = requested_name or current_name
        state.active_model = fallback_model
        if is_z3ui_model_entry(current_model) and blocked_model_reason(current_model):
            return (
                f"Model '{display_name}' is rollout-gated in z3ui. "
                f"Using '{fallback_model}' instead."
            )
        if is_z3ui_model_entry(current_model):
            return (
                f"Model '{display_name}' is not currently available in z3ui. "
                f"Using '{fallback_model}' instead."
            )
        return (
            f"z3ui does not expose model '{display_name}'. "
            f"Using '{fallback_model}' instead."
        )
    return _z3ui_model_policy_error(state, requested_name or current_name)


def _percentile(values: list[int], percentile: int) -> int:
    if not values:
        return 0
    p = max(0, min(100, percentile))
    sorted_values = sorted(values)
    rank = math.ceil((p / 100) * len(sorted_values))
    idx = max(0, min(len(sorted_values) - 1, rank - 1))
    return int(sorted_values[idx])


def _write(data: object) -> None:
    """Write a JSON-RPC message to stdout."""
    payload = (json.dumps(data, ensure_ascii=False) + "\n").encode("utf-8")
    fd = sys.stdout.fileno()
    view = memoryview(payload)
    while view:
        try:
            written = os.write(fd, view)
        except BlockingIOError:
            select.select([], [fd], [])
            continue
        if written <= 0:
            raise BrokenPipeError("stdout closed while writing JSON-RPC message")
        view = view[written:]


def _notify(method: str, params: NotificationParams | None = None) -> None:
    _write(make_notification(method, params))


async def _build_ready_params_async(state: ServeState) -> ReadyParams:
    """Build the ready payload without blocking JSON-RPC request handling."""
    return await asyncio.to_thread(build_ready_params, state)


async def _notify_ready_async(state: ServeState) -> None:
    try:
        params = await _build_ready_params_async(state)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        _notify("error", error_params(f"Ready refresh failed: {exc}"))
        return
    _notify("ready", params)


def _schedule_ready_notification(state: ServeState) -> None:
    previous = state.ready_refresh_task
    if previous is not None and not previous.done():
        previous.cancel()

    task = asyncio.create_task(_notify_ready_async(state), name="serve:ready-refresh")
    state.ready_refresh_task = task

    def _clear_ready_refresh(done_task: asyncio.Task[None]) -> None:
        if state.ready_refresh_task is done_task:
            state.ready_refresh_task = None
        try:
            done_task.result()
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            try:
                _notify("error", error_params(f"Ready refresh failed: {exc}"))
            except Exception:
                pass

    task.add_done_callback(_clear_ready_refresh)


async def _refresh_focus_context_async(state: ServeState, *, notify_ready: bool = False) -> None:
    try:
        await _refresh_focus_context(state)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        state.bridge_errors = [*state.bridge_errors, f"Focus context refresh failed: {exc}"]
    if notify_ready:
        await _notify_ready_async(state)


def _schedule_focus_context_refresh(state: ServeState, *, notify_ready: bool = False) -> None:
    previous = state.focus_refresh_task
    if previous is not None and not previous.done():
        previous.cancel()

    task = asyncio.create_task(
        _refresh_focus_context_async(state, notify_ready=notify_ready),
        name="serve:focus-refresh",
    )
    state.focus_refresh_task = task

    def _clear_focus_refresh(done_task: asyncio.Task[None]) -> None:
        if state.focus_refresh_task is done_task:
            state.focus_refresh_task = None
        try:
            done_task.result()
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            try:
                _notify("error", error_params(f"Focus context refresh failed: {exc}"))
            except Exception:
                pass

    task.add_done_callback(_clear_focus_refresh)


def _describe_permission_reason(
    write_context: ToolWriteContext | None,
    *,
    subagent: SubagentContext | None = None,
) -> str | None:
    """Derive a short human-readable reason for a pending permission prompt.

    Covers:
      - Write-tool context (files that would be modified).
      - Subagent attribution (which delegated agent requested the call).
    When both apply, the subagent prefix precedes the write-tool summary so
    the user sees the source before the effect. Returns ``None`` only when
    neither applies.
    """
    base: str | None = None
    if write_context is not None:
        paths = [snap.path.name for snap in write_context.files if snap.path.name]
        count = len(write_context.files)
        if count == 0:
            base = "write tool: will modify files in workspace"
        elif count == 1:
            base = f"write tool: will modify {paths[0]}"
        else:
            base = f"write tool: will modify {count} files ({paths[0]} +{count - 1} more)"

    if subagent is not None:
        prefix = f"subagent [{subagent.name}]"
        if base is None:
            return prefix
        return f"{prefix} · {base}"

    return base


def _compact_warning_list(warnings: list[str]) -> list[str]:
    grouped_collisions: dict[tuple[str, str], list[str]] = {}
    ordered: list[str] = []
    seen: set[str] = set()

    for warning in warnings:
        match = _COLLISION_WARNING_RE.match(warning)
        if match:
            tool_name, winner, loser, _renamed = match.groups()
            grouped_collisions.setdefault((winner, loser), []).append(tool_name)
            continue
        if warning not in seen:
            seen.add(warning)
            ordered.append(warning)

    for (winner, loser), tool_names in sorted(grouped_collisions.items()):
        unique_tools = sorted(set(tool_names))
        sample = ", ".join(unique_tools[:3])
        remainder = len(unique_tools) - min(len(unique_tools), 3)
        if remainder > 0:
            sample = f"{sample}; {remainder} more"
        ordered.append(
            f"{len(unique_tools)} tool collisions between '{winner}' and '{loser}'; "
            f"keeping '{winner}' names (e.g. {sample})",
        )

    return ordered


def _respond(req_id: int, result: object = None, error: str | None = None) -> None:
    _write(make_response(req_id, result=result, error=error))


class _StdioSink:
    """Default turn sink: JSON-RPC lines on stdout.

    Resolves `_notify` / `_respond` at call time, so patches of
    `app.serve._notify` / `app.serve._respond` still see every event.
    """

    def notify(self, method: str, params: NotificationParams | None = None) -> None:
        _notify(method, params)

    def respond(self, req_id: int, result: object = None, error: str | None = None) -> None:
        _respond(req_id, result=result, error=error)


def _orchestrator_routing_payload(state: ServeState) -> tuple[str, bool, list[dict[str, object]]]:
    targets, decisions = resolve_targets_with_reason(
        models=state.models,
        routers=state.routers,
        active_model=state.active_model,
        mode=ORCHESTRATOR_MODE,
        prompt="",
        broadcast_models=state.broadcast_models,
        backend_name=state.backend_name,
        llamacpp_model=state.llamacpp_model,
        temperature=state.temperature,
        max_tokens=state.max_tokens,
        orchestrator_model=state.orchestrator_model,
    )

    resolved = targets[0].name if targets else state.active_model
    decision_reason = decisions[0].reason if decisions else ""
    auto_selected = decision_reason != "orchestrator-explicit"
    return resolved, auto_selected, [decision.to_dict() for decision in decisions]


def _record_subagent_event(state: "ServeState", event: SubagentEvent) -> None:
    """Persist a subagent lifecycle event into the session log."""
    if isinstance(event, SubagentStartEvent):
        state.session.append_subagent_event("start", {
            "id": event.id,
            "name": event.name,
            "model": event.model_name,
            "provider": event.provider,
            "depth": event.depth,
            "parent_id": event.parent_id,
        })
    elif isinstance(event, SubagentTextEvent):
        state.session.append_subagent_event("text", {"id": event.id, "delta": event.delta})
    elif isinstance(event, SubagentThinkingEvent):
        state.session.append_subagent_event("thinking", {"id": event.id, "delta": event.delta})
    elif isinstance(event, SubagentToolCallEvent):
        state.session.append_subagent_event("tool_call", {
            "id": event.id,
            "name": event.name,
            "server": event.server,
            "arguments": event.arguments,
            "call_id": event.call_id,
        })
    elif isinstance(event, SubagentToolResultEvent):
        state.session.append_subagent_event("tool_result", {
            "id": event.id,
            "name": event.name,
            "result": event.result,
            "call_id": event.call_id,
        })
    elif isinstance(event, SubagentDoneEvent):
        result = event.result
        state.session.append_subagent_event("done", {
            "id": event.id,
            "name": result.name,
            "model": result.model_name,
            "text": result.text,
            "prompt_tokens": result.prompt_tokens,
            "completion_tokens": result.completion_tokens,
            "tool_calls": result.tool_calls,
            "error": result.error,
            "cancelled": result.cancelled,
        })
    elif isinstance(event, SubagentErrorEvent):
        state.session.append_subagent_event("error", {
            "id": event.id,
            "message": event.message,
        })


async def _forward_subagent_event(state: "ServeState", event: SubagentEvent) -> None:
    """Translate a SubagentEvent into a JSON-RPC notification and session record."""
    _record_subagent_event(state, event)
    if isinstance(event, SubagentStartEvent):
        state.sink.notify("subagent/start", subagent_start_params(
            subagent_id=event.id,
            name=event.name,
            model=event.model_name,
            provider=event.provider,
            depth=event.depth,
            parent_id=event.parent_id or None,
        ))
    elif isinstance(event, SubagentTextEvent):
        state.sink.notify("subagent/text", subagent_text_params(event.id, event.delta))
    elif isinstance(event, SubagentThinkingEvent):
        state.sink.notify("subagent/thinking", subagent_thinking_params(event.id, event.delta))
    elif isinstance(event, SubagentToolCallEvent):
        state.sink.notify("subagent/tool_call", subagent_tool_call_params(
            subagent_id=event.id,
            name=event.name,
            server=event.server,
            arguments=event.arguments,
            call_id=event.call_id,
        ))
    elif isinstance(event, SubagentToolResultEvent):
        state.sink.notify("subagent/tool_result", subagent_tool_result_params(
            subagent_id=event.id,
            name=event.name,
            result=event.result,
            call_id=event.call_id,
        ))
    elif isinstance(event, SubagentDoneEvent):
        result = event.result
        state.sink.notify("subagent/done", subagent_done_params(
            subagent_id=event.id,
            name=result.name,
            model=result.model_name,
            text=result.text,
            prompt_tokens=result.prompt_tokens,
            completion_tokens=result.completion_tokens,
            tool_calls=result.tool_calls,
            error=result.error or None,
            cancelled=result.cancelled,
        ))
    elif isinstance(event, SubagentErrorEvent):
        state.sink.notify("subagent/error", subagent_error_params(event.id, event.message))


class _ToolBudgetBridge:
    """Tool bridge wrapper that enforces global tool execution budgets."""

    def __init__(self, state: "ServeState", bridge: ToolBridge):
        self._state = state
        self._bridge = bridge

    def get_openai_tools(self) -> list[dict]:
        return self._bridge.get_openai_tools()

    async def call_tool(self, name: str, arguments: dict) -> str:
        server = self._bridge.get_tool_server(name)
        reserved, rejection = await self._state.reserve_tool_budget(server, name)
        if not reserved:
            return rejection
        entered = False
        try:
            await self._state.acquire_tool_budget()
            entered = True
            return await self._bridge.call_tool(name, arguments)
        finally:
            if entered:
                await self._state.release_tool_budget()
            else:
                await self._state.rollback_tool_budget()

    def get_tool_server(self, tool_name: str) -> str:
        return self._bridge.get_tool_server(tool_name)

    @property
    def tool_count(self) -> int:
        return self._bridge.tool_count

    @property
    def server_names(self) -> list[str]:
        return self._bridge.server_names

    @property
    def server_tool_counts(self) -> dict[str, int]:
        return self._bridge.server_tool_counts

    async def close(self) -> None:
        await self._bridge.close()
class ServeState:
    """Runtime state for the serve mode backend."""

    def __init__(self):
        self.sink: TurnSink = _StdioSink()
        self.host = "127.0.0.1"
        self.port = 1234
        self.api_base = API_BASE
        self.backend_name = "studio"
        self.studio_api_base = API_BASE
        self.studio_nodes: dict[str, Any] = {}
        self.studio_node = ""
        self.llamacpp_api_base = DEFAULT_LLAMACPP_API_BASE
        self.llamacpp_model = DEFAULT_LLAMACPP_MODEL
        self.llamacpp_nodes: dict[str, Any] = {}
        self.llamacpp_node = ""
        self.registry_path = REGISTRY_PATH
        self.mcp_path = MCP_CONFIG_PATH
        self.models, self.routers = {}, {}
        self.active_model = DEFAULT_ACTIVE_MODEL
        self.temperature = 0.2
        self.max_tokens = 4096
        self.mode = "manual"
        self.workspace = DEFAULT_WORKSPACE
        self.rom_path: Path | None = DEFAULT_ROM
        self.auto_start_server = True
        self.tools_enabled = True
        self.auto_load = True
        self.tools_write = False
        self.verify_hooks = True
        # When True, compose the subagent bridge with the main tool
        # surface so models can call spawn_subagent / list_subagents.
        self.subagent_tools_enabled = True
        # Name of the model to use as the orchestrator planner, or ""
        # to auto-select the best available cloud model at dispatch time.
        self.orchestrator_model = ""
        self.broadcast_models = list(DEFAULT_BROADCAST_MODELS)
        self.focus_context: str = ""
        self.focus_path: Path | None = None
        self.lsp_context_mode = "auto"
        self.shell: PersistentShellSession | None = None
        self.bridge: ToolBridge | None = None
        self.bridge_errors: list[str] = []
        self.startup_warnings: list[str] = []
        self.engines: dict[str, ChatEngine] = {}
        self.turn_index = 0
        self.request_index = 0
        self.message_index = 0
        self.tool_call_count = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.cache_creation_tokens = 0
        self.cache_read_tokens = 0
        self.last_active_at = ""
        self.last_active_model = ""
        self.permission_rules: dict[str, bool] = {}
        # Session-level gate: manual (prompt), accept-edits, or plan (read-only).
        self.permission_mode = DEFAULT_PERMISSION_MODE
        # Call ids whose file edits were auto-approved by accept-edits mode, so the
        # post-write review is skipped for them (they are still checkpointed).
        self.auto_accepted_call_ids: set[str] = set()
        self.plan_blocked_count = 0
        self.checkpoints = CheckpointStore()
        self.usage = UsageMeter()
        self.session = Session()
        self.cancel_requested = False
        self.permission_wait_timeout_s = max(0.0, DEFAULT_PERMISSION_WAIT_TIMEOUT_S)
        self.review_wait_timeout_s = max(0.0, DEFAULT_REVIEW_WAIT_TIMEOUT_S)
        # "ask" waits for tool/approve and tool/review. Headless runs set
        # "allow" or "deny" so a scripted turn never waits on a prompt.
        self.tool_policy = "ask"
        self.policy_denials: list[str] = []
        self.model_retry_max = max(0, DEFAULT_MODEL_RETRY_MAX)
        self.model_retry_backoff_base_s = max(0.0, DEFAULT_MODEL_RETRY_BACKOFF_BASE_S)
        self.tool_exec_timeout_s = max(0.0, DEFAULT_TOOL_EXEC_TIMEOUT_S)
        self.max_inflight_model_calls = max(1, DEFAULT_MAX_INFLIGHT_MODEL_CALLS)
        self.max_inflight_tools = max(1, DEFAULT_MAX_INFLIGHT_TOOLS)
        self.exec_queue_depth = max(0, DEFAULT_EXEC_QUEUE_DEPTH)
        self.cancel_count = 0
        self.backend_restart_count = 0
        self.tool_latency_ms_total = 0
        self.tool_latency_samples = 0
        self.review_wait_ms = 0
        self.permission_wait_ms = 0
        self.permission_timeout_count = 0
        self.review_timeout_count = 0
        self.model_retry_count = 0
        self.model_retry_backoff_ms = 0
        self.model_error_count = 0
        self.tool_timeout_count = 0
        self.model_backpressure_count = 0
        self.tool_backpressure_count = 0
        self.model_queue_highwater = 0
        self.tool_queue_highwater = 0
        self.model_inflight_highwater = 0
        self.tool_inflight_highwater = 0
        self.inflight_model_calls = 0
        self.queued_model_calls = 0
        self.inflight_tool_calls = 0
        self.queued_tool_calls = 0
        self.request_count = 0
        self.request_success_count = 0
        self.request_error_count = 0
        self.request_reject_count = 0
        self.request_cancel_count = 0
        self.model_alias_resolutions = 0
        self.model_lookup_failures = 0
        self.model_request_counts: dict[str, int] = {}
        self.span_count = 0
        self.last_request_id = ""
        self.last_span_id = ""
        self.last_tool_call_id = ""
        self.request_metric_sample_limit = max(16, DEFAULT_REQUEST_METRIC_SAMPLE_LIMIT)
        self.request_telemetry_stderr = DEFAULT_REQUEST_TELEMETRY_STDERR
        self.request_queued_ms_samples: list[int] = []
        self.request_model_ms_samples: list[int] = []
        self.request_tool_ms_samples: list[int] = []
        self.request_total_ms_samples: list[int] = []
        self.last_request_status = ""
        self.last_request_total_ms = 0
        self.last_request_queued_ms = 0
        self.last_request_model_ms = 0
        self.last_request_tool_ms = 0
        self.cancelled_request_ids: set[str] = set()
        self.request_engines: dict[str, set[ChatEngine]] = {}
        self.tool_call_request_ids: dict[str, str] = {}
        self.pending_permission_call_id = ""
        self.pending_permission_request_id = ""
        self.pending_review_request_id = ""
        self.request_routing_decisions: dict[str, list[dict[str, object]]] = {}
        self.tool_decision: asyncio.Event | None = None
        self.tool_approved: bool = True
        self.tool_decision_scope = "once"
        self.tool_review_decision: asyncio.Event | None = None
        self.tool_review_action = "accept"
        self.pending_review_id = ""
        self.pending_write_contexts: dict[str, ToolWriteContext] = {}
        self._budget_lock = asyncio.Lock()
        self._model_slots = asyncio.Semaphore(self.max_inflight_model_calls)
        self._tool_slots = asyncio.Semaphore(self.max_inflight_tools)
        self._subagent_runner: SubagentRunner | None = None
        self.startup_tool_bridge_warming = False
        self.startup_tool_bridge_task: asyncio.Task[None] | None = None
        self.ready_refresh_task: asyncio.Task[None] | None = None
        self.focus_refresh_task: asyncio.Task[None] | None = None
        self.inventory_cache = InventoryCache(ttl_ms=DEFAULT_INVENTORY_TTL_MS)
        self.inventory_runtime = None
        self.inventory_ttl_ms = DEFAULT_INVENTORY_TTL_MS
        # Inventory transport selection is consumed by InventoryClient.
        # Default is "auto" so sidecar can be enabled without hard failures.
        self.inventory_transport = DEFAULT_INVENTORY_TRANSPORT
        self.inventory_get_backend = get_backend

    @property
    def subagent_runner(self) -> SubagentRunner:
        """Lazy-initialized subagent runner.

        Created on first access so self-referential hooks
        (permission_hook, bridge_wrapper) see the fully-constructed state.
        """
        if self._subagent_runner is None:
            self._subagent_runner = SubagentRunner(
                bridge=self.bridge,
                permission_hook=self._tool_permission_hook,
                bridge_wrapper=lambda b, model: self.apply_tool_budget(
                    wrap_bridge_for_model(
                        b,
                        model.tool_profile,
                        read_only=not self.tools_write,
                        deferred_tools=model.deferred_tools,
                        core_tools=model.core_tools,
                    ),
                ),
                event_hook=self._subagent_event_hook,
                models=self.models,
                prompt_enricher=lambda prompt, model: _enrich_prompt_with_workspace_context(self, prompt, model=model),
                system_context_resolver=lambda model, prompt: _build_subagent_system_context(self, model, prompt),
                local_backend_resolver=lambda: (
                    self.backend_name,
                    self.api_base,
                    self.llamacpp_model if self.backend_name == "llamacpp" else "",
                ),
            )
        else:
            # Keep the runner's bridge reference in sync with state
            self._subagent_runner.set_bridge(self.bridge)
            self._subagent_runner.set_event_hook(self._subagent_event_hook)
            self._subagent_runner.set_prompt_enricher(
                lambda prompt, model: _enrich_prompt_with_workspace_context(self, prompt, model=model),
            )
            self._subagent_runner.set_system_context_resolver(
                lambda model, prompt: _build_subagent_system_context(self, model, prompt),
            )
        return self._subagent_runner

    async def _subagent_event_hook(self, event: SubagentEvent) -> None:
        await _forward_subagent_event(self, event)

    def reconfigure_execution_budget(self) -> None:
        """Apply current policy values to execution budget semaphores."""
        self.max_inflight_model_calls = max(1, int(self.max_inflight_model_calls))
        self.max_inflight_tools = max(1, int(self.max_inflight_tools))
        self.exec_queue_depth = max(0, int(self.exec_queue_depth))
        self._model_slots = asyncio.Semaphore(self.max_inflight_model_calls)
        self._tool_slots = asyncio.Semaphore(self.max_inflight_tools)

    def apply_tool_budget(self, bridge: ToolBridge | None) -> ToolBridge | None:
        if bridge is None:
            return None
        if isinstance(bridge, _ToolBudgetBridge):
            return bridge
        return _ToolBudgetBridge(self, bridge)

    async def reserve_model_budget(self) -> tuple[bool, str]:
        """Reserve queue capacity for an incoming chat request."""
        async with self._budget_lock:
            capacity = self.max_inflight_model_calls + self.exec_queue_depth
            pending = self.inflight_model_calls + self.queued_model_calls
            if pending >= capacity:
                self.model_backpressure_count += 1
                return False, (
                    "Model execution backpressure: queue saturated "
                    f"(inflight={self.inflight_model_calls}, queued={self.queued_model_calls}, "
                    f"max_inflight={self.max_inflight_model_calls}, queue_depth={self.exec_queue_depth})"
                )
            self.queued_model_calls += 1
            if self.queued_model_calls > self.model_queue_highwater:
                self.model_queue_highwater = self.queued_model_calls
            return True, ""

    async def rollback_model_budget(self) -> None:
        """Rollback a queued model slot reservation before acquisition."""
        async with self._budget_lock:
            if self.queued_model_calls > 0:
                self.queued_model_calls -= 1

    async def acquire_model_budget(self, request_id: str = "") -> bool:
        while True:
            if request_id and self.is_request_cancelled(request_id):
                return False
            try:
                await asyncio.wait_for(self._model_slots.acquire(), timeout=0.1)
                break
            except asyncio.TimeoutError:
                continue
        async with self._budget_lock:
            if self.queued_model_calls > 0:
                self.queued_model_calls -= 1
            self.inflight_model_calls += 1
            if self.inflight_model_calls > self.model_inflight_highwater:
                self.model_inflight_highwater = self.inflight_model_calls
        return True

    async def release_model_budget(self) -> None:
        async with self._budget_lock:
            if self.inflight_model_calls > 0:
                self.inflight_model_calls -= 1
        self._model_slots.release()

    async def reserve_tool_budget(self, server: str, tool_name: str) -> tuple[bool, str]:
        """Reserve queue capacity for a tool call."""
        async with self._budget_lock:
            capacity = self.max_inflight_tools + self.exec_queue_depth
            pending = self.inflight_tool_calls + self.queued_tool_calls
            if pending >= capacity:
                self.tool_backpressure_count += 1
                return False, (
                    "[Tool execution backpressure: saturated "
                    f"({server}:{tool_name}, inflight={self.inflight_tool_calls}, "
                    f"queued={self.queued_tool_calls}, max_inflight={self.max_inflight_tools}, "
                    f"queue_depth={self.exec_queue_depth})]"
                )
            self.queued_tool_calls += 1
            if self.queued_tool_calls > self.tool_queue_highwater:
                self.tool_queue_highwater = self.queued_tool_calls
            return True, ""

    async def rollback_tool_budget(self) -> None:
        """Rollback a queued tool slot reservation before acquisition."""
        async with self._budget_lock:
            if self.queued_tool_calls > 0:
                self.queued_tool_calls -= 1

    async def acquire_tool_budget(self) -> None:
        await self._tool_slots.acquire()
        async with self._budget_lock:
            if self.queued_tool_calls > 0:
                self.queued_tool_calls -= 1
            self.inflight_tool_calls += 1
            if self.inflight_tool_calls > self.tool_inflight_highwater:
                self.tool_inflight_highwater = self.inflight_tool_calls

    async def release_tool_budget(self) -> None:
        async with self._budget_lock:
            if self.inflight_tool_calls > 0:
                self.inflight_tool_calls -= 1
        self._tool_slots.release()

    def is_request_cancelled(self, request_id: str) -> bool:
        if self.cancel_requested:
            return True
        if not request_id:
            return False
        return request_id in self.cancelled_request_ids

    def mark_request_cancelled(self, request_id: str) -> None:
        if not request_id:
            return
        self.cancelled_request_ids.add(request_id)
        self.tool_approved = False
        self.tool_decision_scope = "once"
        if (
            self.tool_decision
            and not self.tool_decision.is_set()
            and self.pending_permission_request_id == request_id
        ):
            self.tool_decision.set()
        self.tool_review_action = "reject"
        if (
            self.tool_review_decision
            and not self.tool_review_decision.is_set()
            and self.pending_review_request_id == request_id
        ):
            self.tool_review_decision.set()
        for engine in self.request_engines.get(request_id, set()):
            engine.cancel()

    def clear_request_cancelled(self, request_id: str) -> None:
        if not request_id:
            return
        self.cancelled_request_ids.discard(request_id)

    def bind_request_engine(self, request_id: str, engine: ChatEngine) -> None:
        if not request_id:
            return
        self.request_engines.setdefault(request_id, set()).add(engine)

    def unbind_request_engine(self, request_id: str, engine: ChatEngine) -> None:
        if not request_id:
            return
        engines = self.request_engines.get(request_id)
        if not engines:
            return
        engines.discard(engine)
        if not engines:
            self.request_engines.pop(request_id, None)

    def track_tool_call_request(self, call_id: str, request_id: str) -> None:
        if call_id and request_id:
            self.tool_call_request_ids[call_id] = request_id

    def clear_tool_call_request(self, call_id: str) -> None:
        if call_id:
            self.tool_call_request_ids.pop(call_id, None)

    def clear_request_runtime_refs(self, request_id: str) -> None:
        if not request_id:
            return
        self.clear_request_cancelled(request_id)
        self.request_engines.pop(request_id, None)
        self.request_routing_decisions.pop(request_id, None)
        stale_call_ids = [
            call_id
            for call_id, owner in self.tool_call_request_ids.items()
            if owner == request_id
        ]
        for call_id in stale_call_ids:
            self.tool_call_request_ids.pop(call_id, None)
            self.pending_write_contexts.pop(call_id, None)
        if self.pending_permission_request_id == request_id:
            self.pending_permission_call_id = ""
            self.pending_permission_request_id = ""
            self.tool_decision = None
        if self.pending_review_request_id == request_id:
            self.pending_review_request_id = ""
            self.pending_review_id = ""
            self.tool_review_decision = None

    @staticmethod
    def _append_sample(samples: list[int], value: int, limit: int) -> None:
        samples.append(max(0, int(value)))
        if len(samples) > limit:
            del samples[: len(samples) - limit]

    def record_request_metrics(
        self,
        *,
        end_status: str,
        queued_ms: int,
        model_ms: int,
        tool_ms: int,
        total_ms: int,
    ) -> None:
        limit = max(16, self.request_metric_sample_limit)
        self._append_sample(self.request_queued_ms_samples, queued_ms, limit)
        self._append_sample(self.request_model_ms_samples, model_ms, limit)
        self._append_sample(self.request_tool_ms_samples, tool_ms, limit)
        self._append_sample(self.request_total_ms_samples, total_ms, limit)
        self.last_request_status = end_status
        self.last_request_queued_ms = max(0, int(queued_ms))
        self.last_request_model_ms = max(0, int(model_ms))
        self.last_request_tool_ms = max(0, int(tool_ms))
        self.last_request_total_ms = max(0, int(total_ms))

    def request_latency_snapshot(self) -> dict[str, int | str]:
        return {
            "request_samples": len(self.request_total_ms_samples),
            "queued_ms_p50": _percentile(self.request_queued_ms_samples, 50),
            "queued_ms_p95": _percentile(self.request_queued_ms_samples, 95),
            "model_ms_p50": _percentile(self.request_model_ms_samples, 50),
            "model_ms_p95": _percentile(self.request_model_ms_samples, 95),
            "tool_ms_p50": _percentile(self.request_tool_ms_samples, 50),
            "tool_ms_p95": _percentile(self.request_tool_ms_samples, 95),
            "total_ms_p50": _percentile(self.request_total_ms_samples, 50),
            "total_ms_p95": _percentile(self.request_total_ms_samples, 95),
            "last_request_status": self.last_request_status,
            "last_request_queued_ms": self.last_request_queued_ms,
            "last_request_model_ms": self.last_request_model_ms,
            "last_request_tool_ms": self.last_request_tool_ms,
            "last_request_total_ms": self.last_request_total_ms,
        }

    def get_engine(self, model_name: str) -> ChatEngine:
        return get_or_create_engine(
            self,
            model_name,
            permission_hook=self._tool_permission_hook,
            post_tool_hook=self._post_tool_hook,
            tool_invocation_hook=lambda payload: self._tool_invocation_hook(model_name, payload),
            compactor_builder=self._build_compactor,
        )

    async def _tool_invocation_hook(self, model_name: str, payload: dict) -> None:
        session = getattr(self, "session", None)
        if session is None or session.path is None:
            return
        try:
            session.append_tool_invocation(
                tool=str(payload.get("tool", "")),
                server=str(payload.get("server", "")),
                duration_ms=float(payload.get("duration_ms", 0.0) or 0.0),
                status=str(payload.get("status", "")),
                model=model_name,
                call_id=str(payload.get("call_id", "")),
                error=str(payload.get("error", "")),
            )
        except Exception:
            pass

    def cancel_pending_prompts(self) -> None:
        """Release pending tool permission/review waits during cancellation."""
        self.tool_approved = False
        self.tool_decision_scope = "once"
        if self.tool_decision and not self.tool_decision.is_set():
            self.tool_decision.set()
        self.tool_review_action = "reject"
        if self.tool_review_decision and not self.tool_review_decision.is_set():
            self.tool_review_decision.set()

    def _build_compactor(
        self, model_cfg: ModelConfig, provider: Provider,
    ) -> ConversationCompactor | None:
        """Create a compactor for the given model if a context_budget is set."""
        budget = model_cfg.context_budget
        if budget <= 0:
            return None
        summarizer = ProviderSummarizer(
            provider=provider,
            model_id=model_cfg.model_id,
            max_tokens=min(1024, max(256, budget // 16)),
        )
        return ConversationCompactor(
            policy=CompactionPolicy(context_budget=budget),
            summarizer=summarizer,
        )

    async def _tool_permission_hook(self, tool_name: str, arguments: str, server: str, call_id: str) -> bool:
        """Notify frontend and wait for approve/deny before executing a tool."""
        request_id = self.tool_call_request_ids.get(call_id, "")
        if self.is_request_cancelled(request_id):
            self.pending_write_contexts.pop(call_id, None)
            return False
        rule_key = _permission_rule_key(tool_name, server)
        write_context = prepare_write_context(self.workspace, tool_name, arguments, call_id)
        if write_context is not None:
            self.pending_write_contexts[call_id] = write_context
        cached = self.permission_rules.get(rule_key)
        if cached is False:
            # An explicit session deny always wins, including over mode allowances.
            self.pending_write_contexts.pop(call_id, None)
            return False
        declared = bridge_declares_write(self.bridge, tool_name)
        is_write = bool(declared) if declared is not None else looks_like_write_tool(tool_name, arguments)
        is_write = is_write or write_context is not None
        mode_decision = decide_permission(
            self.permission_mode,
            is_write=is_write,
            is_file_edit=write_context is not None,
        )
        if mode_decision.decided:
            approved = mode_decision.action == "allow"
            self.sink.notify(
                "tool/permission_request",
                tool_permission_request_params(
                    tool_name,
                    server,
                    arguments,
                    reason=mode_decision.reason,
                    decision="allow" if approved else "deny",
                ),
            )
            if approved:
                if self.permission_mode == PERMISSION_MODE_ACCEPT_EDITS:
                    self.auto_accepted_call_ids.add(call_id)
            else:
                self.plan_blocked_count += 1
                self.pending_write_contexts.pop(call_id, None)
            return approved
        if cached is not None:
            if not cached:
                self.pending_write_contexts.pop(call_id, None)
            return cached
        reason = _describe_permission_reason(
            write_context,
            subagent=get_current_subagent(),
        )
        if self.tool_policy != "ask":
            approved = self.tool_policy == "allow"
            self.sink.notify(
                "tool/permission_request",
                tool_permission_request_params(
                    tool_name, server, arguments, reason=reason, decision="allow" if approved else "deny",
                ),
            )
            if not approved:
                self.policy_denials.append(f"{server}:{tool_name}")
                self.pending_write_contexts.pop(call_id, None)
            return approved
        self.sink.notify(
            "tool/permission_request",
            tool_permission_request_params(
                tool_name, server, arguments, reason=reason, timeout_s=self.permission_wait_timeout_s,
            ),
        )
        event = asyncio.Event()
        self.tool_decision = event
        self.tool_approved = False
        self.tool_decision_scope = "once"
        self.pending_permission_call_id = call_id
        self.pending_permission_request_id = request_id
        loop = asyncio.get_running_loop()
        started = loop.time()
        timed_out = False
        try:
            timeout = self.permission_wait_timeout_s if self.permission_wait_timeout_s > 0 else None
            await asyncio.wait_for(event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            timed_out = True
            self.tool_approved = False
            self.tool_decision_scope = "once"
            self.permission_timeout_count += 1
            self.sink.notify("error", error_params(
                f"Tool permission timed out after {self.permission_wait_timeout_s:.0f}s ({server}:{tool_name}); denying call.",
            ))
        finally:
            if self.pending_permission_call_id == call_id:
                self.pending_permission_call_id = ""
                self.pending_permission_request_id = ""
                self.tool_decision = None
            self.permission_wait_ms += int((loop.time() - started) * 1000)

        if timed_out:
            self.pending_write_contexts.pop(call_id, None)
            return False
        if self.is_request_cancelled(request_id):
            self.pending_write_contexts.pop(call_id, None)
            return False
        if self.tool_decision_scope == "session":
            # In-memory only and keyed by tool name (any arguments); never
            # persisted so approvals cannot outlive this process/session.
            self.permission_rules[rule_key] = self.tool_approved
        if not self.tool_approved:
            self.pending_write_contexts.pop(call_id, None)
        return self.tool_approved

    async def _post_tool_hook(
        self,
        tool_name: str,
        arguments: str,
        result: str,
        server: str,
        call_id: str,
    ) -> str:
        write_context = self.pending_write_contexts.pop(call_id, None)
        request_id = self.tool_call_request_ids.get(call_id, "")
        auto_accepted = call_id in self.auto_accepted_call_ids
        self.auto_accepted_call_ids.discard(call_id)
        if self.is_request_cancelled(request_id):
            if write_context is not None:
                restore_write_context(write_context)
            return result + "\n\n[Tool run cancelled before filesystem review.]"
        if write_context is None:
            return result

        changes = detect_changes(write_context)
        if not changes:
            return result

        review_id = f"review-{call_id}"
        review = build_review_preview(self.workspace, review_id, changes)
        if review is None:
            return result
        verification_commands = (
            [
                command.display
                for command in select_verification_commands(
                    self.workspace,
                    [change.path for change in changes],
                    bridge=self.bridge,
                    rom_path=self.rom_path,
                )
            ]
            if self.verify_hooks
            else []
        )
        review_policy = "allow" if auto_accepted else self.tool_policy
        self.sink.notify("tool/review_request", tool_review_request_params(
            review_id=review.review_id,
            name=tool_name,
            server=server,
            summary=review.summary,
            paths=review.paths,
            diff_lines=review.diff_lines,
            omitted=review.omitted,
            verification_commands=verification_commands,
            timeout_s=self.review_wait_timeout_s if review_policy == "ask" else None,
            decision=None if review_policy == "ask" else ("accept" if review_policy == "allow" else "reject"),
        ))
        if auto_accepted:
            decided_by = "accept-edits mode"
        else:
            decided_by = "user" if self.tool_policy == "ask" else "tool policy"
        review_timed_out = False
        if review_policy != "ask":
            self.tool_review_action = "accept" if review_policy == "allow" else "reject"
        else:
            event = asyncio.Event()
            self.tool_review_decision = event
            self.tool_review_action = "accept"
            self.pending_review_id = review.review_id
            self.pending_review_request_id = request_id
            loop = asyncio.get_running_loop()
            started = loop.time()
            try:
                timeout = self.review_wait_timeout_s if self.review_wait_timeout_s > 0 else None
                await asyncio.wait_for(event.wait(), timeout=timeout)
            except asyncio.TimeoutError:
                review_timed_out = True
                self.tool_review_action = "reject"
                self.review_timeout_count += 1
                self.sink.notify("error", error_params(
                    f"Tool review timed out after {self.review_wait_timeout_s:.0f}s ({server}:{tool_name}); reverting changes.",
                ))
            finally:
                if self.pending_review_id == review.review_id:
                    self.tool_review_decision = None
                    self.pending_review_id = ""
                    self.pending_review_request_id = ""
                self.review_wait_ms += int((loop.time() - started) * 1000)

        if self.tool_review_action != "accept":
            restore_write_context(write_context)
            if review_timed_out:
                return result + "\n\n[Filesystem diff review timed out. Changes were reverted.]"
            if review_policy != "ask":
                self.policy_denials.append(f"{server}:{tool_name}")
            return result + f"\n\n[Filesystem diff rejected by {decided_by}. Changes were reverted.]"
        self.checkpoints.record(request_id, tool_name, changes)

        if not self.verify_hooks:
            return result + f"\n\n[Filesystem diff accepted by {decided_by}.]"

        try:
            verification = await run_verification_hooks(
                self.workspace,
                [change.path for change in changes],
                bridge=self.bridge,
                rom_path=self.rom_path,
            )
        except Exception as exc:
            return result + f"\n\n[Filesystem diff accepted by {decided_by}. Verification failed to run: {exc}]"

        if verification.results:
            self.sink.notify("verification/result", verification_result_params(
                review_id=review.review_id,
                name=tool_name,
                server=server,
                summary=verification,
            ))
        rendered = verification.render()
        if not rendered:
            return result + f"\n\n[Filesystem diff accepted by {decided_by}.]"
        return result + f"\n\n[Filesystem diff accepted by {decided_by}.]\n\n" + rendered

async def replace_bridge(state: ServeState, bridge: ToolBridge | None, warnings: list[str]) -> None:
    old_bridge = state.bridge
    state.bridge = bridge
    state.bridge_errors = warnings
    for engine in state.engines.values():
        engine.bridge = bridge
    if old_bridge is not None:
        await old_bridge.close()


async def refresh_tool_bridge(state: ServeState) -> None:
    if not state.tools_enabled:
        await replace_bridge(state, None, [])
    else:
        bridge, warnings = await connect_tool_bridge(
            state.workspace,
            state.mcp_path,
            rom_path=getattr(state, "rom_path", None),
        )
        await replace_bridge(state, bridge, warnings)
    await _refresh_focus_context(state)


async def _resolve_enriched_attachments(
    state: ServeState,
    message: str,
    *,
    requested_attachments: list[dict[str, Any]] | None = None,
    model: ModelConfig | None = None,
) -> list[dict[str, Any]]:
    attachments = resolve_message_attachments(
        state.workspace,
        message,
        requested=requested_attachments if isinstance(requested_attachments, list) else None,
    )
    return await add_attachment_context_packs(
        attachments,
        bridge=state.bridge,
        model=model or state.models.get(state.active_model),
        lsp_context_mode=state.lsp_context_mode,
        prompt_query=message,
    )


async def _resolve_enriched_construct_refs(
    state: ServeState,
    message: str,
    *,
    requested_construct_refs: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    refs = resolve_message_construct_refs(
        state.workspace,
        message,
        requested=requested_construct_refs if isinstance(requested_construct_refs, list) else None,
    )
    return await add_construct_context_packs(refs, bridge=state.bridge, workspace=state.workspace)


async def _build_subagent_system_context(
    state: ServeState,
    model: ModelConfig,
    prompt: str = "",
) -> str:
    focus_context = await _resolve_focus_context(state, model.name, query=prompt)
    lean_prompt = use_lean_llamacpp_prompt(state)
    return build_harness_prompt(
        state.workspace,
        state.rom_path,
        focus_context,
        include_project_context=not lean_prompt,
    )


async def _enrich_prompt_with_workspace_context(
    state: ServeState,
    message: str,
    *,
    requested_attachments: list[dict[str, Any]] | None = None,
    requested_construct_refs: list[dict[str, Any]] | None = None,
    model: ModelConfig | None = None,
) -> str:
    refs = await _resolve_enriched_construct_refs(
        state,
        message,
        requested_construct_refs=requested_construct_refs,
    )
    attachments = await _resolve_enriched_attachments(
        state,
        message,
        requested_attachments=requested_attachments,
        model=model,
    )
    return enrich_prompt_with_attachments(
        enrich_prompt_with_construct_refs(message, refs),
        attachments,
    )


def _next_request_id(state: ServeState) -> str:
    state.request_index += 1
    return f"req-{state.request_index}"


def parse_serve_args(args: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--registry", default=str(REGISTRY_PATH))
    parser.add_argument("--mcp-config", default=str(MCP_CONFIG_PATH))
    parser.add_argument("--backend", default=os.environ.get("Z3CLI_BACKEND", "studio"))
    parser.add_argument("--host", default=os.environ.get("LMSTUDIO_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("LMSTUDIO_PORT", "1234")))
    parser.add_argument(
        "--api-base",
        "--studio-api-base",
        dest="studio_api_base",
        default=os.environ.get("LMSTUDIO_BASE_URL", API_BASE),
    )
    parser.add_argument("--studio-node", default=os.environ.get("Z3CLI_STUDIO_NODE", ""))
    parser.add_argument(
        "--llamacpp-api-base",
        default=os.environ.get("LLAMACPP_BASE_URL", DEFAULT_LLAMACPP_API_BASE),
    )
    parser.add_argument("--llamacpp-model", default=DEFAULT_LLAMACPP_MODEL)
    parser.add_argument("--llamacpp-node", default=os.environ.get("Z3CLI_LLAMACPP_NODE", ""))
    parser.add_argument("--workspace", default=str(DEFAULT_WORKSPACE))
    parser.add_argument("--rom", default=str(DEFAULT_ROM))
    parser.add_argument("--model", default=DEFAULT_ACTIVE_MODEL)
    parser.add_argument("--mode", default="manual")
    parser.add_argument("--orchestrator", default="", help="Model to use as orchestrator planner (empty = auto-select)")
    parser.add_argument("--broadcast-models", default=",".join(DEFAULT_BROADCAST_MODELS))
    parser.add_argument("--temperature", type=float, default=0.2)
    parser.add_argument("--max-tokens", type=int, default=4096)
    parser.add_argument("--tools", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--lsp-context", choices=LSP_CONTEXT_MODES, default="auto")
    parser.add_argument("--auto-load", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--auto-start-server", action=argparse.BooleanOptionalAction, default=True)
    parsed, _ = parser.parse_known_args(args)
    parsed.model_explicit = "--model" in args
    normalized_mode, _alias = normalize_mode(parsed.mode)
    if normalized_mode not in VALID_MODES:
        parser.error(f"--mode must be one of {mode_usage_text()} (legacy aliases: switchhook, oracle-main)")
    return parsed


async def init_state(
    args: list[str],
    *,
    defer_tool_bridge: bool = False,
    sink: TurnSink | None = None,
) -> ServeState:
    """Initialize state from CLI args passed through from the frontend."""
    state = ServeState()
    if sink is not None:
        state.sink = sink

    parsed = parse_serve_args(args)
    state.registry_path = Path(parsed.registry).expanduser()
    state.mcp_path = Path(parsed.mcp_config).expanduser()
    backend_name = str(parsed.backend).lower()
    if backend_name in VALID_BACKENDS:
        state.backend_name = backend_name
    state.host = parsed.host
    state.port = parsed.port
    state.active_model = parsed.model
    state.temperature = float(parsed.temperature)
    state.max_tokens = int(parsed.max_tokens)
    mode, _alias = normalize_mode(str(parsed.mode))
    if mode in VALID_MODES:
        state.mode = mode
    state.studio_api_base = parsed.studio_api_base.rstrip("/")
    state.studio_node = ""
    state.llamacpp_api_base = parsed.llamacpp_api_base.rstrip("/")
    state.llamacpp_model = parsed.llamacpp_model
    state.llamacpp_node = ""
    state.workspace = Path(parsed.workspace).expanduser().resolve()
    state.rom_path = None if not parsed.rom else Path(parsed.rom).expanduser().resolve()
    state.auto_start_server = parsed.auto_start_server
    state.tools_enabled = parsed.tools
    state.auto_load = parsed.auto_load
    state.broadcast_models = [value.strip() for value in parsed.broadcast_models.split(",") if value.strip()]
    state.orchestrator_model = str(parsed.orchestrator or "").strip()
    state.lsp_context_mode = normalize_lsp_context_mode(parsed.lsp_context)
    state.last_active_model = state.active_model
    state.last_active_at = datetime.now(timezone.utc).isoformat()

    state.models, state.routers = load_registry(state.registry_path)
    state.studio_nodes = load_studio_nodes(state.registry_path)
    state.llamacpp_nodes = load_llamacpp_nodes(state.registry_path)
    state.active_model, startup_warning = choose_startup_model(
        state.active_model,
        state.models,
        explicit=bool(getattr(parsed, "model_explicit", False)),
        auto_load=state.auto_load,
    )
    if startup_warning:
        state.startup_warnings.append(startup_warning)
    z3ui_model_warning = _coerce_z3ui_active_model(state, parsed.model)
    if z3ui_model_warning:
        state.startup_warnings.append(z3ui_model_warning)
    state.last_active_model = state.active_model
    if parsed.studio_node:
        node, error = select_studio_node(state, parsed.studio_node)
        if node is None and error:
            state.startup_warnings.append(error)
    if parsed.llamacpp_node:
        node, error = select_llamacpp_node(state, parsed.llamacpp_node)
        if node is None and error:
            state.startup_warnings.append(error)
    set_backend(state, state.backend_name)
    if state.backend_name == "studio" and state.auto_start_server:
        ensure_server(state.host, state.port)

    if state.tools_enabled:
        if defer_tool_bridge:
            state.startup_tool_bridge_warming = True
        else:
            await refresh_tool_bridge(state)

    # Start session persistence
    state.session.start(
        active_model=state.active_model,
        backend=state.backend_name,
        mode=state.mode,
        workspace=str(state.workspace),
        rom_path=str(state.rom_path) if state.rom_path else "",
        tools_enabled=state.tools_enabled,
        broadcast_models=state.broadcast_models,
        studio_api_base=state.studio_api_base,
        studio_node=state.studio_node,
        llamacpp_model=state.llamacpp_model,
        llamacpp_api_base=state.llamacpp_api_base,
        llamacpp_node=state.llamacpp_node,
        tools_write=state.tools_write,
        verify_hooks=state.verify_hooks,
        focus_path=str(state.focus_path) if state.focus_path else "",
    )

    return state


async def _run_startup_tool_bridge_warmup(state: ServeState) -> None:
    """Finish deferred tool-bridge startup and refresh the frontend."""
    cancelled = False
    try:
        await refresh_tool_bridge(state)
    except asyncio.CancelledError:
        cancelled = True
        raise
    except Exception as exc:
        state.bridge_errors = [f"Tool bridge warmup failed: {exc}"]
    finally:
        state.startup_tool_bridge_warming = False
        state.startup_tool_bridge_task = None
        if not cancelled:
            await _notify_ready_async(state)


async def _cancel_startup_tool_bridge_warmup(state: ServeState) -> None:
    """Stop the deferred warmup task before doing an explicit bridge refresh."""
    task = state.startup_tool_bridge_task
    state.startup_tool_bridge_task = None
    state.startup_tool_bridge_warming = False
    if task is None or task.done():
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    except Exception:
        pass


async def _refresh_tool_bridge_immediately(state: ServeState) -> None:
    """Cancel deferred warmup, then refresh the tool bridge on demand."""
    await _cancel_startup_tool_bridge_warmup(state)
    if state.tools_enabled:
        await refresh_tool_bridge(state)
    else:
        await replace_bridge(state, None, [])
        await _refresh_focus_context(state)


def _ready_model_payload(state: ServeState, model: dict[str, object]) -> ReadyModelInfo:
    cfg = state.models.get(str(model["name"]))
    payload: ReadyModelInfo = {
        "name": str(model["name"]),
        "model_id": str(model["model_id"]),
        "role": str(model["role"]),
        "loaded": bool(model["loaded"]),
        "selectable": bool(model.get("selectable", True)),
        "tools_enabled": bool(model["tools_enabled"]),
        "context_budget": cfg.context_budget if cfg is not None else 0,
    }
    if model.get("description"):
        payload["description"] = str(model["description"])
    if model.get("provider"):
        payload["provider"] = str(model["provider"])
    if model.get("loaded_identifier"):
        payload["loaded_identifier"] = str(model["loaded_identifier"])
    if int(model.get("size_bytes", 0) or 0) > 0:
        payload["size_bytes"] = int(model["size_bytes"])
    if model.get("status"):
        payload["status"] = str(model["status"])
    if int(model.get("parallel", 0) or 0) > 0:
        payload["parallel"] = int(model["parallel"])
    if int(model.get("context_length", 0) or 0) > 0:
        payload["context_length"] = int(model["context_length"])
    if int(model.get("max_context_length", 0) or 0) > 0:
        payload["max_context_length"] = int(model["max_context_length"])
    if model.get("architecture"):
        payload["architecture"] = str(model["architecture"])
    if model.get("quantization"):
        payload["quantization"] = str(model["quantization"])
    if int(model.get("queued", 0) or 0) > 0:
        payload["queued"] = int(model["queued"])
    if int(model.get("estimated_gpu_bytes", 0) or 0) > 0:
        payload["estimated_gpu_bytes"] = int(model["estimated_gpu_bytes"])
    if int(model.get("estimated_total_bytes", 0) or 0) > 0:
        payload["estimated_total_bytes"] = int(model["estimated_total_bytes"])
    return payload


def _loaded_runtime_infos_from_inventory_snapshot(snapshot: dict[str, object]) -> list[dict[str, Any]]:
    loaded = snapshot.get("loadedModels")
    if not isinstance(loaded, list):
        return []
    infos: list[dict[str, Any]] = []
    for item in loaded:
        if not isinstance(item, dict):
            continue
        ref = item.get("ref") if isinstance(item.get("ref"), dict) else {}
        model_key = str(ref.get("modelId") or ref.get("name") or item.get("runtimeId") or "")
        infos.append({
            "identifier": str(item.get("runtimeId") or model_key),
            "model_key": model_key,
            "display_name": str(item.get("displayName") or model_key),
            "size_bytes": int(item.get("sizeBytes") or 0),
            "architecture": str(item.get("architecture") or ""),
            "quantization": str(item.get("quantization") or ""),
            "context_length": int(item.get("contextLength") or 0),
            "max_context_length": int(item.get("maxContextLength") or 0),
            "parallel": int(item.get("parallel") or 0),
            "status": str(item.get("health") or ""),
            "queued": int(item.get("queued") or 0),
            "ttl_ms": int(snapshot.get("ttlMs") or 0),
            "estimated_gpu_bytes": int(item.get("estimatedGpuBytes") or 0),
            "estimated_total_bytes": int(item.get("estimatedTotalBytes") or 0),
        })
    return infos


def build_ready_params(state: ServeState) -> ReadyParams:
    """Build the ready notification payload."""
    avg_tool_latency_ms = (
        int(state.tool_latency_ms_total / state.tool_latency_samples)
        if state.tool_latency_samples > 0 else 0
    )
    latency = state.request_latency_snapshot()
    inventory_cache = getattr(state, "inventory_cache", None)
    cached_inventory = None
    if inventory_cache is not None:
        try:
            cached_inventory = inventory_cache.get(str(_active_route_entry(state).get("name") or "active"))
        except Exception:
            cached_inventory = None
    loaded_runtime_models = (
        _loaded_runtime_infos_from_inventory_snapshot(cached_inventory)
        if cached_inventory is not None
        else loaded_model_runtime_infos(state)
    )
    loaded_runtime_payload: list[LoadedModelRuntimeInfo] = []
    for item in loaded_runtime_models:
        runtime_item: LoadedModelRuntimeInfo = {
            "identifier": str(item.get("identifier", "")),
            "model_key": str(item.get("model_key", "")),
        }
        if item.get("display_name"):
            runtime_item["display_name"] = str(item["display_name"])
        if int(item.get("size_bytes", 0) or 0) > 0:
            runtime_item["size_bytes"] = int(item["size_bytes"])
        if item.get("architecture"):
            runtime_item["architecture"] = str(item["architecture"])
        if item.get("quantization"):
            runtime_item["quantization"] = str(item["quantization"])
        if int(item.get("context_length", 0) or 0) > 0:
            runtime_item["context_length"] = int(item["context_length"])
        if int(item.get("max_context_length", 0) or 0) > 0:
            runtime_item["max_context_length"] = int(item["max_context_length"])
        if int(item.get("parallel", 0) or 0) > 0:
            runtime_item["parallel"] = int(item["parallel"])
        if item.get("status"):
            runtime_item["status"] = str(item["status"])
        if int(item.get("queued", 0) or 0) > 0:
            runtime_item["queued"] = int(item["queued"])
        if int(item.get("ttl_ms", 0) or 0) > 0:
            runtime_item["ttl_ms"] = int(item["ttl_ms"])
        if int(item.get("estimated_gpu_bytes", 0) or 0) > 0:
            runtime_item["estimated_gpu_bytes"] = int(item["estimated_gpu_bytes"])
        if int(item.get("estimated_total_bytes", 0) or 0) > 0:
            runtime_item["estimated_total_bytes"] = int(item["estimated_total_bytes"])
        loaded_runtime_payload.append(runtime_item)
    models_info = [_ready_model_payload(state, model) for model in primary_model_infos(state)]
    model_catalog = [_ready_model_payload(state, model) for model in model_catalog_infos(state)]

    warnings = list(state.startup_warnings)
    warnings.extend(state.bridge_errors)
    warnings.extend(rollout_warnings(state.models))
    if state.startup_tool_bridge_warming:
        warnings.append("Tool bridge warming up; tools and server list will populate shortly.")

    ready: ReadyParams = {
        "version": __version__,
        "backend": state.backend_name,
        "active_model": active_model_name(state),
        "studio_model": state.active_model,
        "studio_api_base": state.studio_api_base,
        "studio_node": state.studio_node,
        "llamacpp_api_base": state.llamacpp_api_base,
        "llamacpp_model": state.llamacpp_model,
        "llamacpp_node": state.llamacpp_node,
        "mode": state.mode,
        "workspace": str(state.workspace),
        "rom_path": str(state.rom_path) if state.rom_path else "",
        "tools_enabled": state.tools_enabled,
        "tools_write": state.tools_write,
        "permission_mode": state.permission_mode,
        "permission_modes": list(PERMISSION_MODES),
        "checkpoints": state.checkpoints.list()[:20],
        "usage": state.usage.snapshot(),
        "verify_hooks": state.verify_hooks,
        "registry_path": str(state.registry_path),
        "servers": state.bridge.server_names if state.bridge else [],
        "tool_count": state.bridge.tool_count if state.bridge else 0,
        "warnings": _compact_warning_list(warnings),
        "models": models_info,
        "model_catalog": model_catalog,
        "loaded_models": loaded_runtime_payload,
        "loaded_model_count": len(loaded_runtime_payload),
        "loaded_model_memory_bytes": total_loaded_model_bytes(loaded_runtime_payload),
        "session_path": str(state.session.path) if state.session.path else "",
        "focus_file": str(state.focus_path) if state.focus_path else "",
        "lsp_context_mode": state.lsp_context_mode,
        "broadcast_models": state.broadcast_models,
        "orchestrator_model": state.orchestrator_model or default_orchestrator_model(state.models) or "",
        "prompt_tokens": state.prompt_tokens,
        "cache_creation_tokens": state.cache_creation_tokens,
        "cache_read_tokens": state.cache_read_tokens,
        "completion_tokens": state.completion_tokens,
        "session_messages": state.session.message_count,
        "session_tool_calls": state.tool_call_count,
        "last_active_at": state.last_active_at,
        "last_active_model": state.last_active_model,
        "permission_rules": state_permission_rules(state),
        "shell_active": bool(state.shell and state.shell.active),
        "shell_cwd": str(state.shell.cwd if state.shell else state.workspace),
        "cancel_count": state.cancel_count,
        "backend_restart_count": state.backend_restart_count,
        "tool_latency_ms": avg_tool_latency_ms,
        "tool_latency_samples": state.tool_latency_samples,
        "review_wait_ms": state.review_wait_ms,
        "permission_wait_ms": state.permission_wait_ms,
        "permission_timeout_count": state.permission_timeout_count,
        "review_timeout_count": state.review_timeout_count,
        "model_retry_count": state.model_retry_count,
        "model_retry_backoff_ms": state.model_retry_backoff_ms,
        "model_error_count": state.model_error_count,
        "tool_timeout_count": state.tool_timeout_count,
        "model_alias_resolutions": state.model_alias_resolutions,
        "model_lookup_failures": state.model_lookup_failures,
        "model_request_counts": dict(state.model_request_counts),
        "model_backpressure_count": state.model_backpressure_count,
        "tool_backpressure_count": state.tool_backpressure_count,
        "model_queue_highwater": state.model_queue_highwater,
        "tool_queue_highwater": state.tool_queue_highwater,
        "model_inflight_highwater": state.model_inflight_highwater,
        "tool_inflight_highwater": state.tool_inflight_highwater,
        "inflight_model_calls": state.inflight_model_calls,
        "queued_model_calls": state.queued_model_calls,
        "inflight_tool_calls": state.inflight_tool_calls,
        "queued_tool_calls": state.queued_tool_calls,
        "model_retry_max": state.model_retry_max,
        "model_retry_base_ms": int(state.model_retry_backoff_base_s * 1000),
        "tool_exec_timeout_s": state.tool_exec_timeout_s,
        "max_inflight_model_calls": state.max_inflight_model_calls,
        "max_inflight_tools": state.max_inflight_tools,
        "exec_queue_depth": state.exec_queue_depth,
        "request_count": state.request_count,
        "request_success_count": state.request_success_count,
        "request_error_count": state.request_error_count,
        "request_reject_count": state.request_reject_count,
        "request_cancel_count": state.request_cancel_count,
        "span_count": state.span_count,
        "last_request_id": state.last_request_id,
        "last_span_id": state.last_span_id,
        "last_tool_call_id": state.last_tool_call_id,
        "request_samples": int(latency["request_samples"]),
        "queued_ms_p50": int(latency["queued_ms_p50"]),
        "queued_ms_p95": int(latency["queued_ms_p95"]),
        "model_ms_p50": int(latency["model_ms_p50"]),
        "model_ms_p95": int(latency["model_ms_p95"]),
        "tool_ms_p50": int(latency["tool_ms_p50"]),
        "tool_ms_p95": int(latency["tool_ms_p95"]),
        "total_ms_p50": int(latency["total_ms_p50"]),
        "total_ms_p95": int(latency["total_ms_p95"]),
        "last_request_status": str(latency["last_request_status"]),
        "last_request_queued_ms": int(latency["last_request_queued_ms"]),
        "last_request_model_ms": int(latency["last_request_model_ms"]),
        "last_request_tool_ms": int(latency["last_request_tool_ms"]),
        "last_request_total_ms": int(latency["last_request_total_ms"]),
    }
    return ready


def _route_list_payload(state: ServeState, *, include_advanced: bool = False) -> dict[str, object]:
    entries = available_route_targets(state, include_advanced=include_advanced)
    route_contract = list_routes_response(state, entries)
    return {
        "active": {
            "backend": state.backend_name,
            "model": active_model_name(state),
            "studio_node": state.studio_node,
            "llamacpp_node": state.llamacpp_node,
        },
        "entries": entries,
        "active_route": route_contract["activeRoute"],
        "routes": route_contract["routes"],
    }


def _schedule_route_refresh(state: ServeState) -> None:
    if state.backend_name == "studio":
        _schedule_focus_context_refresh(state, notify_ready=True)
    else:
        _schedule_ready_notification(state)


def _schedule_inventory_refresh(state: ServeState, *, request_id: str, route_name: str) -> None:
    async def _run() -> None:
        try:
            entry = _active_route_entry(state)
            _notify(
                "ui/event",
                {
                    "kind": "UI_EVENT_KIND_INVENTORY_REFRESHING",
                    "requestId": request_id,
                    "routeName": route_name,
                    "message": "Inventory refreshing",
                    "health": "HEALTH_STATE_UNKNOWN",
                    "observedAt": timestamp_now(),
                },
            )
            client = InventoryClient(state)
            snapshot = await client.snapshot_for_entry(entry, force_refresh=True)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _notify("error", error_params(f"Inventory refresh failed: {exc}", request_id=request_id))
            return
        _notify(
            "ui/event",
            {
                "kind": "UI_EVENT_KIND_INVENTORY_UPDATED",
                "requestId": request_id,
                "routeName": route_name,
                "message": "Inventory updated",
                "health": str(snapshot.get("health") or "HEALTH_STATE_UNKNOWN"),
                "observedAt": str(snapshot.get("observedAt") or timestamp_now()),
                "inventory": snapshot,
            },
        )

    asyncio.create_task(_run())


async def _apply_route_target_for_serve(
    state: ServeState,
    target_name: str,
    *,
    reason: str,
) -> tuple[dict[str, str] | None, str | None]:
    old_backend = state.backend_name
    old_model = state.active_model
    result, error = apply_use_target(state, target_name)
    if result is None:
        return None, error or "Unknown route target"
    if state.backend_name == "studio":
        ensure_model_available(state.models.get(state.active_model))
    if old_backend != state.backend_name:
        state.backend_restart_count += 1
        state.session.append_backend_switch(old_backend, state.backend_name)
    if old_model != state.active_model:
        state.session.append_model_switch(old_model, state.active_model, reason=reason)
    _persist_state(
        state,
        {
            "studio_node": state.studio_node,
            "studio_api_base": state.studio_api_base,
            "llamacpp_node": state.llamacpp_node,
            "llamacpp_api_base": state.llamacpp_api_base,
            "llamacpp_model": state.llamacpp_model,
        },
        model_name=state.active_model,
    )
    return result, None


def _route_names_from_params(params: dict[str, object]) -> list[str]:
    for key in ("routeNames", "route_names"):
        value = params.get(key)
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
    route = str(params.get("route") or "").strip()
    return [route] if route else []


def _active_route_entry(state: ServeState) -> dict[str, object]:
    entries = available_route_targets(state, include_advanced=True)
    active_name = active_route_name(state, entries)
    for entry in entries:
        if str(entry.get("name") or "") == active_name:
            return entry
    backend = state.backend_name
    resolved = state.studio_node if backend == "studio" else state.llamacpp_node
    return {
        "name": active_name or "active",
        "kind": "route",
        "backend": backend,
        "model": active_model_name(state),
        "description": "active backend",
        "resolved": resolved,
        "aliases": [],
    }


def _match_route_entry(entries: list[dict[str, object]], route_name: str) -> dict[str, object] | None:
    target = str(route_name or "").strip().lower()
    if not target:
        return None
    for entry in entries:
        aliases = entry.get("aliases") if isinstance(entry.get("aliases"), list) else []
        names = {
            str(entry.get("name") or "").lower(),
            str(entry.get("resolved") or "").lower(),
            *[str(alias).lower() for alias in aliases],
        }
        if target in names:
            return entry
    return None


def _inventory_route_entries(
    state: ServeState,
    route_names: list[str],
) -> tuple[list[dict[str, object]], str | None]:
    if not route_names:
        return [_active_route_entry(state)], None
    all_entries = available_route_targets(state, include_advanced=True)
    entries: list[dict[str, object]] = []
    for route_name in route_names:
        entry = _match_route_entry(all_entries, route_name)
        if entry is None:
            return [], f"Unknown route target: {route_name}"
        entries.append(entry)
    return entries, None


def _route_entry_is_active(state: ServeState, entry: dict[str, object]) -> bool:
    active_entry = _active_route_entry(state)
    return str(entry.get("name") or "") == str(active_entry.get("name") or "")


async def _refresh_inventory_snapshot_for_entry(
    state: ServeState,
    entry: dict[str, object],
) -> dict[str, object]:
    client = InventoryClient(state)
    return await client.refresh_entry(entry)


async def _inventory_snapshot_for_entry(
    state: ServeState,
    entry: dict[str, object],
    *,
    force_refresh: bool = False,
) -> dict[str, object]:
    client = InventoryClient(state)
    return await client.snapshot_for_entry(entry, force_refresh=force_refresh)


async def _inventory_query_payload(
    state: ServeState,
    params: dict[str, object],
    *,
    force_refresh: bool = False,
    default_all_routes: bool = False,
) -> tuple[dict[str, object] | None, str | None]:
    route_names = _route_names_from_params(params)
    if not route_names and default_all_routes:
        entries = available_route_targets(state, include_advanced=False)
        force = force_refresh or _bool_route_param(params, "forceRefresh", "force_refresh")
        client = InventoryClient(state)
        if force:
            snapshots = await client.snapshots_for_entries(entries, force_refresh=True)
        else:
            snapshots = [await _inventory_snapshot_for_entry(state, entry, force_refresh=False) for entry in entries]
        return inventory_query_response(snapshots), None
    entries, error = _inventory_route_entries(state, route_names)
    if error:
        return None, error
    force = force_refresh or _bool_route_param(params, "forceRefresh", "force_refresh")
    client = InventoryClient(state)
    if force:
        snapshots = await client.snapshots_for_entries(entries, force_refresh=True)
    else:
        snapshots = [await _inventory_snapshot_for_entry(state, entry, force_refresh=False) for entry in entries]
    return inventory_query_response(snapshots), None


async def handle_inventory_rpc(state: ServeState, req_id: int, method: str, params: object) -> bool:
    """Handle direct inventory/* JSON-RPC methods with proto-JSON shaped payloads."""
    if method not in {"inventory/query", "inventory/snapshot", "inventory/refresh", "inventory/resolve"}:
        return False
    inventory_params = params if isinstance(params, dict) else {}
    if method == "inventory/resolve":
        payload, error = await _resolve_alias_payload(state, inventory_params)
        if payload is None:
            _respond(req_id, error=error or "resolve failed")
        else:
            _respond(req_id, result=payload)
        return True

    if method == "inventory/refresh":
        try:
            route_names = _route_names_from_params(inventory_params)
            if route_names:
                route_name = route_names[0]
            else:
                route_name = active_route_name(state, available_route_targets(state, include_advanced=True)) or ""
            _notify(
                "ui/event",
                {
                    "kind": "UI_EVENT_KIND_INVENTORY_REFRESHING",
                    "requestId": str(req_id),
                    "routeName": str(route_name),
                    "message": "Inventory refreshing",
                    "health": "HEALTH_STATE_UNKNOWN",
                    "observedAt": timestamp_now(),
                },
            )
        except Exception:
            pass
    result, error = await _inventory_query_payload(
        state,
        inventory_params,
        force_refresh=method == "inventory/refresh",
        default_all_routes=method == "inventory/query",
    )
    if result is None:
        _respond(req_id, error=error or "inventory query failed")
        return True
    if method in {"inventory/snapshot", "inventory/refresh"}:
        snapshots = result.get("snapshots")
        first = snapshots[0] if isinstance(snapshots, list) and snapshots else None
        _respond(req_id, result=first or {})
        return True
    _respond(req_id, result=result)
    return True


async def _resolve_alias_payload(
    state: ServeState, params: dict[str, object]
) -> tuple[dict[str, object] | None, str | None]:
    """Map an alias to a concrete runtime model id + endpoint for direct API use."""
    raw_alias = params.get("alias") or params.get("model") or ""
    alias_input = str(raw_alias).strip() or active_model_name(state)
    if not alias_input:
        return None, "inventory/resolve: alias required"

    auto_load = _bool_route_param(params, "autoLoad", "auto_load")

    try:
        canonical, _ = resolve_existing_model_name(alias_input, state.models)
    except RuntimeError:
        return None, f"inventory/resolve: unknown alias {alias_input!r}"
    target = state.models.get(canonical)
    if target is None:
        return None, f"inventory/resolve: unknown alias {alias_input!r}"

    if getattr(target, "is_cloud", False):
        model_id = target.model_id
    else:
        backend_obj = get_backend(state)
        try:
            model_id = await asyncio.to_thread(
                backend_obj.resolve_request_model,
                target,
                auto_load,
            )
        except Exception as exc:
            return None, f"inventory/resolve: {exc}"

    backend = state.backend_name or "studio"
    api_base = state.studio_api_base if backend == "studio" else state.llamacpp_api_base
    return {
        "alias": alias_input,
        "canonical_name": canonical,
        "model_id": model_id,
        "backend": backend,
        "api_base": api_base,
    }, None


def _bool_route_param(params: dict[str, object], *names: str) -> bool:
    for name in names:
        value = params.get(name)
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "on"}
    return False


def _route_status_payload(state: ServeState, route_name: str = "") -> dict[str, object] | None:
    entries = available_route_targets(state, include_advanced=True)
    target = str(route_name or "").strip().lower()
    if not target:
        target = active_route_name(state, entries)
    for entry in entries:
        aliases = entry.get("aliases") if isinstance(entry.get("aliases"), list) else []
        names = {
            str(entry.get("name") or "").lower(),
            str(entry.get("resolved") or "").lower(),
            *[str(alias).lower() for alias in aliases],
        }
        if target in names:
            route = route_from_entry(state, entry)
            client = InventoryClient(state)
            cached = client.cache.get(str(entry.get("name") or ""), allow_stale=True)
            if cached is not None:
                route["health"] = cached.get("health") or route["health"]
                route["detail"] = cached.get("detail") or route["detail"]
            return {
                "route": route,
                "health": route["health"],
                "detail": route["detail"],
            }
    return None


async def handle_route_rpc(state: ServeState, req_id: int, method: str, params: object) -> bool:
    """Handle direct route/* JSON-RPC methods with proto-JSON shaped payloads."""
    if method not in {"route/list", "route/select", "route/status", "route/probe"}:
        return False
    route_params = params if isinstance(params, dict) else {}

    if method == "route/list":
        include_hidden = _bool_route_param(route_params, "includeHidden", "include_hidden")
        entries = available_route_targets(state, include_advanced=include_hidden)
        _respond(req_id, result=list_routes_response(state, entries))
        return True

    if method == "route/status":
        route_name = str(route_params.get("route") or "").strip()
        payload = _route_status_payload(state, route_name)
        if payload is None:
            _respond(req_id, error=f"Unknown route target: {route_name or '(active)'}")
            return True
        _respond(req_id, result=payload)
        return True

    if method == "route/select":
        route_name = str(route_params.get("route") or "").strip()
        if not route_name:
            _respond(req_id, error="route/select requires params.route")
            return True
        previous_route = active_route_name(state, available_route_targets(state, include_advanced=True))
        result, error = await _apply_route_target_for_serve(state, route_name, reason="route rpc")
        if result is None:
            _respond(req_id, error=error or f"Unknown route target: {route_name}")
            return True
        _respond(
            req_id,
            result=select_route_response(
                state,
                result,
                previous_route=previous_route,
                message=f"Route set to {result.get('route') or result.get('target')}",
            ),
        )
        route_name = str(result.get("route") or result.get("target") or route_name)
        request_id = str(req_id)
        try:
            route_event = {
                "kind": "UI_EVENT_KIND_ROUTE_SELECTED",
                "requestId": request_id,
                "routeName": route_name,
                "message": f"Route set to {route_name}",
                "health": "HEALTH_STATE_UNKNOWN",
                "observedAt": timestamp_now(),
                "route": route_from_entry(
                    state,
                    {
                        "name": route_name,
                        "kind": "route",
                        "backend": result.get("backend") or "",
                        "model": result.get("model") or "",
                        "description": "",
                        "resolved": result.get("resolved") or "",
                        "aliases": [],
                    },
                ),
            }
            route_event["route"]["health"] = "HEALTH_STATE_UNKNOWN"
            _notify("ui/event", route_event)
        except Exception:
            pass
        _schedule_route_refresh(state)
        _schedule_inventory_refresh(state, request_id=request_id, route_name=route_name)
        return True

    route_name = str(route_params.get("route") or "").strip()
    prompt = str(route_params.get("prompt") or "")
    timeout_ms = int(route_params.get("timeoutMs") or route_params.get("timeout_ms") or 30000)
    applied = False
    if route_name:
        result, error = await _apply_route_target_for_serve(state, route_name, reason="route probe rpc")
        if result is None:
            _respond(req_id, error=error or f"Unknown route target: {route_name}")
            return True
        applied = True
    smoke_kwargs: dict[str, object] = {"timeout_s": max(1.0, timeout_ms / 1000.0)}
    if prompt:
        smoke_kwargs["prompt"] = prompt
    smoke = await smoke_current_route(state, **smoke_kwargs)
    if applied:
        smoke["applied"] = result
    _respond(req_id, result=route_probe_response(smoke, route_name=route_name))
    if applied:
        _schedule_route_refresh(state)
    return True


def _route_preview_payload(state: ServeState, prompt: str) -> dict[str, object]:
    targets, decisions = resolve_targets_with_reason(
        models=state.models,
        routers=state.routers,
        active_model=state.active_model,
        mode=state.mode,
        prompt=prompt,
        broadcast_models=state.broadcast_models,
        backend_name=state.backend_name,
        llamacpp_model=state.llamacpp_model,
        temperature=state.temperature,
        max_tokens=state.max_tokens,
        orchestrator_model=state.orchestrator_model,
    )
    ensure_targets_available(targets)
    return {
        "targets": [target.name for target in targets],
        "routing": [decision.to_dict() for decision in decisions],
    }


async def _loaded_models_payload(state: ServeState) -> dict[str, object]:
    snapshot = await _refresh_inventory_snapshot_for_entry(state, _active_route_entry(state))
    loaded = _loaded_runtime_infos_from_inventory_snapshot(snapshot)
    return {
        "loaded": [str(item.get("identifier", "")) for item in loaded if item.get("identifier")],
        "loaded_models": loaded,
        "loaded_model_count": len(loaded),
        "loaded_model_memory_bytes": total_loaded_model_bytes(loaded),
    }


def _models_payload(state: ServeState, *, catalog: bool = False) -> dict[str, object]:
    source = model_catalog_infos(state, include_advanced=False) if catalog else primary_model_infos(state)
    return {
        "models": [_ready_model_payload(state, model) for model in source],
        "catalog": catalog,
    }


def _models_catalog_payload(state: ServeState, *, include_advanced: bool = False) -> dict[str, object]:
    source = model_catalog_infos(state, include_advanced=include_advanced)
    return {
        "models": [_ready_model_payload(state, model) for model in source],
        "catalog": True,
        "advanced": include_advanced,
    }


async def handle_command(state: ServeState, req_id: int, params: dict) -> None:
    """Handle slash commands from the frontend."""
    cmd = str(params.get("cmd", ""))
    args = params.get("args", [])
    args = args if isinstance(args, list) else []

    if cmd == "tool/approve":
        state.tool_approved = True
        state.tool_decision_scope = "once"
        if state.tool_decision:
            state.tool_decision.set()
        _respond(req_id, result={"approved": True})
        return

    if cmd == "tool/deny":
        state.tool_approved = False
        state.tool_decision_scope = "once"
        if state.tool_decision:
            state.tool_decision.set()
        _respond(req_id, result={"approved": False})
        return

    if cmd == "tool/decision":
        choice = str(args[0]) if args else ""
        if choice not in {"allow-once", "allow-session", "deny-once", "deny-session"}:
            _respond(req_id, error="Usage: tool/decision <allow-once|allow-session|deny-once|deny-session>")
            return
        state.tool_approved = choice.startswith("allow")
        state.tool_decision_scope = "session" if choice.endswith("session") else "once"
        if state.tool_decision:
            state.tool_decision.set()
        _respond(req_id, result={"approved": state.tool_approved, "scope": state.tool_decision_scope})
        return

    if cmd == "tool/review":
        if len(args) < 2:
            _respond(req_id, error="Usage: tool/review <review-id> <accept|reject>")
            return
        review_id = str(args[0])
        action = str(args[1]).lower()
        if action not in {"accept", "reject"}:
            _respond(req_id, error="Usage: tool/review <review-id> <accept|reject>")
            return
        if not state.tool_review_decision or review_id != state.pending_review_id:
            _respond(req_id, error="No matching pending tool review")
            return
        state.tool_review_action = action
        state.tool_review_decision.set()
        _respond(req_id, result={"accepted": action == "accept"})
        return

    if cmd == "/status":
        _respond(req_id, result=await _build_ready_params_async(state))
        return

    if cmd == "/oracle-tips":
        _respond(req_id, result={"title": "Oracle Prompt Tips", "text": oracle_prompting_tips_text()})
        return

    if cmd == "/backend":
        if not args:
            _respond(req_id, result={"backend": state.backend_name, "model": active_model_name(state)})
            return
        backend_name = str(args[0]).lower()
        if backend_name not in VALID_BACKENDS:
            _respond(req_id, error="Usage: /backend <studio|llamacpp>")
            return
        old_backend = state.backend_name
        set_backend(state, backend_name)
        if old_backend != state.backend_name:
            state.backend_restart_count += 1
            state.session.append_backend_switch(old_backend, state.backend_name)
        _persist_state(state)
        if backend_name == "studio" and state.auto_start_server:
            ensure_server(state.host, state.port)
        _schedule_ready_notification(state)
        _respond(req_id, result={"backend": state.backend_name, "active_model": active_model_name(state)})
        return

    if cmd == "/backends":
        _respond(req_id, result={
            "active": state.backend_name,
            "available": ["studio", "llamacpp"],
            "studio_api_base": state.studio_api_base,
            "studio_node": state.studio_node,
            "llamacpp_api_base": state.llamacpp_api_base,
            "llamacpp_model": state.llamacpp_model,
            "llamacpp_node": state.llamacpp_node,
        })
        return

    if cmd == "/use":
        if not args:
            _respond(req_id, result=_route_list_payload(state))
            return
        result, error = await _apply_route_target_for_serve(state, str(args[0]), reason="user command")
        if result is None:
            _respond(req_id, error=error or "Unknown use target")
            return
        _respond(req_id, result=result)
        _schedule_route_refresh(state)
        return

    if cmd == "/studio-nodes":
        entries = [
            {
                "name": name,
                "api_base": node.api_base,
                "description": node.description,
                "active": name == state.studio_node,
            }
            for name, node in sorted(state.studio_nodes.items())
        ]
        _respond(req_id, result={"active": state.studio_node, "entries": entries})
        return

    if cmd == "/studio-node":
        if not args:
            _respond(req_id, result={
                "active": state.studio_node,
                "studio_api_base": state.studio_api_base,
            })
            return
        node, error = select_studio_node(state, str(args[0]))
        if node is None:
            _respond(req_id, error=error or "Unknown studio node")
            return
        _persist_state(
            state,
            {
                "studio_node": state.studio_node,
                "studio_api_base": state.studio_api_base,
            },
        )
        _schedule_ready_notification(state)
        _respond(req_id, result={
            "active": state.studio_node,
            "studio_api_base": state.studio_api_base,
        })
        return

    if cmd == "/llamacpp-nodes":
        entries = [
            {
                "name": name,
                "api_base": node.api_base,
                "model": node.model,
                "description": node.description,
                "active": name == state.llamacpp_node,
            }
            for name, node in sorted(state.llamacpp_nodes.items())
        ]
        _respond(req_id, result={"active": state.llamacpp_node, "entries": entries})
        return

    if cmd == "/llamacpp-node":
        if not args:
            _respond(req_id, result={
                "active": state.llamacpp_node,
                "llamacpp_api_base": state.llamacpp_api_base,
                "llamacpp_model": state.llamacpp_model,
            })
            return
        node, error = select_llamacpp_node(state, str(args[0]))
        if node is None:
            _respond(req_id, error=error or "Unknown llama.cpp node")
            return
        _persist_state(
            state,
            {
                "llamacpp_node": state.llamacpp_node,
                "llamacpp_api_base": state.llamacpp_api_base,
                "llamacpp_model": state.llamacpp_model,
            },
        )
        _schedule_ready_notification(state)
        _respond(req_id, result={
            "active": state.llamacpp_node,
            "llamacpp_api_base": state.llamacpp_api_base,
            "llamacpp_model": state.llamacpp_model,
        })
        return

    if cmd == "/lsp-context":
        if not args:
            label = lsp_context_status_label(state.lsp_context_mode, state.models.get(state.active_model))
            _respond(req_id, result={"mode": state.lsp_context_mode, "resolved": label})
            return
        raw_mode = str(args[0]).strip().lower()
        if raw_mode not in LSP_CONTEXT_MODES:
            _respond(req_id, error="Usage: /lsp-context <auto|off|minimal|balanced|rich>")
            return
        state.lsp_context_mode = normalize_lsp_context_mode(raw_mode)
        await _refresh_focus_context(state)
        _persist_state(
            state,
            {
                "lsp_context_mode": state.lsp_context_mode,
                "focus_path": str(state.focus_path) if state.focus_path else "",
            },
        )
        _schedule_ready_notification(state)
        _respond(
            req_id,
            result={
                "mode": state.lsp_context_mode,
                "resolved": lsp_context_status_label(state.lsp_context_mode, state.models.get(state.active_model)),
            },
        )
        return

    if cmd == "/backend-status":
        backend = get_backend(state)
        status = await backend.check_connection()
        loaded = await backend.list_loaded_model_details()
        _respond(req_id, result={
            "backend": status.name,
            "connected": status.connected,
            "detail": status.detail,
            "loaded": [str(item.get("identifier", "")) for item in loaded if item.get("identifier")],
            "loaded_models": loaded,
            "loaded_model_count": len(loaded),
            "loaded_model_memory_bytes": total_loaded_model_bytes(loaded),
        })
        return

    if cmd in {"/smoke", "/doctor"}:
        if len(args) > 1:
            _respond(req_id, error="Usage: /smoke [target]")
            return
        applied: dict[str, str] | None = None
        if args:
            result, error = await _apply_route_target_for_serve(state, str(args[0]), reason="smoke command")
            if result is None:
                _respond(req_id, error=error or "Unknown use target")
                return
            applied = result
        smoke = await smoke_current_route(state)
        if applied:
            smoke["applied"] = applied
        _respond(req_id, result=smoke)
        if applied:
            _schedule_route_refresh(state)
        return

    if cmd == "/models":
        subcommand = str(args[0]).strip().lower() if args else ""
        if subcommand in {"", "list"}:
            _respond(req_id, result=_models_payload(state))
            return
        if subcommand == "catalog":
            include_advanced, error = route_list_include_advanced(args[1:])
            if error:
                _respond(req_id, error="Usage: /models catalog [advanced|--all]")
                return
            _respond(req_id, result=_models_catalog_payload(state, include_advanced=include_advanced))
            return
        if subcommand == "loaded":
            _respond(req_id, result=await _loaded_models_payload(state))
            return
        if subcommand in {"routes", "route"}:
            include_advanced, error = route_list_include_advanced(args[1:])
            if error:
                _respond(req_id, error="Usage: /models routes [advanced|--all]")
                return
            _respond(req_id, result=_route_list_payload(state, include_advanced=include_advanced))
            return
        _respond(req_id, error="Usage: /models [list|catalog [advanced|--all]|loaded|routes [advanced|--all]]")
        return

    if cmd == "/model":
        if state.backend_name != "studio":
            _respond(req_id, error=f"llama.cpp is pinned to {state.llamacpp_model}; switch to /backend studio first")
            return
        if not args:
            _respond(req_id, error="Usage: /model <name>")
            return
        old_model = state.active_model
        try:
            next_model, alias = resolve_existing_model_name(str(args[0]), state.models)
        except RuntimeError as exc:
            state.model_lookup_failures += 1
            _respond(req_id, error=str(exc))
            return
        if alias:
            state.model_alias_resolutions += 1
        if next_model not in _allowed_z3ui_command_model_names(state):
            _respond(req_id, error=_z3ui_model_policy_error(state, next_model))
            return
        ensure_model_available(state.models.get(next_model))
        state.active_model = next_model
        await _refresh_focus_context(state)
        state.session.append_model_switch(old_model, state.active_model, reason="user command")
        _persist_state(state, model_name=state.active_model)
        _schedule_ready_notification(state)
        result = {"active_model": state.active_model}
        if alias:
            result["warning"] = f"Legacy alias '{alias}' now resolves to '{state.active_model}'."
        _respond(req_id, result=result)
        return

    if cmd == "/specialist":
        if state.backend_name != "studio":
            _respond(req_id, error=f"llama.cpp is pinned to {state.llamacpp_model}; switch to /backend studio first")
            return
        requested_specialist = str(args[0]).strip().lower() if args else ""
        try:
            next_model, alias = resolve_existing_model_name(requested_specialist, state.models)
        except RuntimeError:
            _respond(req_id, error=f"Usage: /specialist <{'|'.join(SPECIALIST_NAMES)}>")
            return
        if next_model not in SPECIALIST_NAMES:
            _respond(req_id, error=f"Usage: /specialist <{'|'.join(SPECIALIST_NAMES)}>")
            return
        old_model = state.active_model
        ensure_model_available(state.models.get(next_model))
        state.active_model = next_model
        state.mode = "manual"
        await _refresh_focus_context(state)
        state.session.append_model_switch(old_model, state.active_model, reason="user command")
        _persist_state(state, {"mode": state.mode}, model_name=state.active_model)
        _schedule_ready_notification(state)
        _respond(req_id, result={"active_model": state.active_model, "mode": state.mode})
        return

    if cmd == "/mode":
        if not args:
            _respond(req_id, error=f"Usage: /mode {mode_usage_text()}")
            return
        mode, alias = normalize_mode(str(args[0]))
        if mode not in VALID_MODES:
            _respond(req_id, error=f"Usage: /mode {mode_usage_text()}")
            return
        previous_mode = state.mode
        state.mode = mode
        _persist_state(state, {"mode": state.mode})
        # Refresh the bridge if orchestrator affects tool exposure
        if (previous_mode == ORCHESTRATOR_MODE) != (mode == ORCHESTRATOR_MODE):
            await _refresh_tool_bridge_immediately(state)
        _schedule_ready_notification(state)
        result = {"mode": state.mode}
        if alias:
            result["warning"] = f"Legacy mode '{alias}' now resolves to '{state.mode}'."
        _respond(req_id, result=result)
        return

    if cmd == "/route":
        subcommand = str(args[0]).strip().lower() if args else ""
        if not args or subcommand in {"list", "ls"}:
            include_advanced, error = route_list_include_advanced(args[1:])
            if error:
                _respond(req_id, error="Usage: /route list [advanced|--all]")
                return
            _respond(req_id, result=_route_list_payload(state, include_advanced=include_advanced))
            return
        if subcommand in {"current", "status"}:
            _respond(req_id, result={"active": _route_list_payload(state)["active"]})
            return
        if subcommand == "preview":
            prompt = " ".join(str(arg) for arg in args[1:])
            if not prompt:
                _respond(req_id, error="Usage: /route preview <prompt>")
                return
            _respond(req_id, result=_route_preview_payload(state, prompt))
            return
        if subcommand in {"smoke", "doctor", "health"}:
            if len(args) > 2:
                _respond(req_id, error=f"Usage: /route {subcommand} [target]")
                return
            route_target = str(args[1]) if len(args) == 2 else ""
            applied: dict[str, str] | None = None
            if route_target:
                result, error = await _apply_route_target_for_serve(state, route_target, reason="route probe command")
                if result is None:
                    _respond(req_id, error=error or "Unknown route target")
                    return
                applied = result
            smoke = await smoke_current_route(state)
            if applied:
                smoke["applied"] = applied
            _respond(req_id, result=smoke)
            if applied:
                _schedule_route_refresh(state)
            return

        result, error = await _apply_route_target_for_serve(state, str(args[0]), reason="route command")
        if result is None:
            _respond(req_id, error=error or "Unknown route target")
            return
        _respond(req_id, result=result)
        _schedule_route_refresh(state)
        return

    if cmd == "/broadcast":
        if not args:
            _respond(req_id, error="Usage: /broadcast <alias1,alias2,...>")
            return
        state.broadcast_models = [value.strip() for value in str(args[0]).split(",") if value.strip()]
        _persist_state(state, {"broadcast_models": state.broadcast_models})
        _schedule_ready_notification(state)
        _respond(req_id, result={"broadcast_models": state.broadcast_models})
        return

    if cmd == "/servers":
        _respond(req_id, result={
            "servers": state.bridge.server_names if state.bridge else [],
            "tool_count": state.bridge.tool_count if state.bridge else 0,
            "warnings": state.bridge_errors,
        })
        return

    if cmd == "/loaded":
        _respond(req_id, result=await _loaded_models_payload(state))
        return

    if cmd == "/unload":
        if state.backend_name != "studio":
            _respond(req_id, error="/unload is only available on the studio backend.")
            return
        target_name = str(args[0]).strip() if args else state.active_model
        unload_all = target_name.lower() == "all"
        alias = ""
        if not unload_all and target_name:
            try:
                resolved_name, alias = resolve_existing_model_name(target_name, state.models)
                target_cfg = state.models.get(resolved_name)
                if target_cfg is not None and target_cfg.is_cloud:
                    _respond(req_id, error="/unload only applies to LM Studio models.")
                    return
                target_name = resolved_name
            except RuntimeError:
                pass
        try:
            unload_result = await get_backend(state).unload_model(target_name, all_models=unload_all)
        except RuntimeError as exc:
            _respond(req_id, error=str(exc))
            return
        _schedule_ready_notification(state)
        result = {
            "all": bool(unload_result.get("all")),
            "unloaded": unload_result.get("unloaded", []),
            "target": target_name,
        }
        if alias:
            result["warning"] = f"Legacy alias '{alias}' now resolves to '{target_name}'."
        _respond(req_id, result=result)
        return

    if cmd == "/reset":
        target = str(args[0]) if args else active_model_name(state)
        if target == "all":
            for engine in state.engines.values():
                engine.reset()
        else:
            engine = state.engines.get(engine_key(state.backend_name, target))
            if engine:
                engine.reset()
        _respond(req_id, result={"ok": True})
        return

    if cmd == "/tools":
        if not args or str(args[0]).lower() not in {"on", "off"}:
            _respond(req_id, error="Usage: /tools <on|off>")
            return
        state.tools_enabled = str(args[0]).lower() == "on"
        _persist_state(state, {"tools_enabled": state.tools_enabled})
        await _refresh_tool_bridge_immediately(state)
        _schedule_ready_notification(state)
        _respond(req_id, result={"tools_enabled": state.tools_enabled})
        return

    if cmd == "/permission-mode":
        if not args:
            _respond(req_id, result={"permission_mode": state.permission_mode, "modes": list(PERMISSION_MODES)})
            return
        mode = normalize_permission_mode(args[0])
        if mode is None:
            _respond(req_id, error=f"Usage: /permission-mode <{'|'.join(PERMISSION_MODES)}>")
            return
        state.permission_mode = mode
        _persist_state(state, {"permission_mode": mode})
        _schedule_ready_notification(state)
        _respond(req_id, result={"permission_mode": mode})
        return

    if cmd == "/checkpoints":
        _respond(req_id, result={"checkpoints": state.checkpoints.list()})
        return

    if cmd == "/tasks":
        store = TaskLaneStore()
        _respond(req_id, result={"tasks": [t.to_dict() for t in store.list()], "path": str(store.path)})
        return

    if cmd == "/task-run":
        if not args:
            _respond(req_id, error="Usage: /task-run <task-id> [extra note]")
            return
        store = TaskLaneStore()
        task_id = str(args[0]).strip()
        extra_note = " ".join(str(a) for a in args[1:]).strip()
        session_id = Path(state.session.path).stem if getattr(state.session, "path", None) else ""
        item = store.mark_running(task_id, session_id=session_id)
        if item is None:
            _respond(req_id, error=f"Unknown task id: {task_id}")
            return
        prompt = build_dispatch_prompt(item, extra_note=extra_note)
        _respond(req_id, result={"task": item.to_dict(), "prompt": prompt})
        return

    if cmd == "/task-handoff":
        if len(args) < 2:
            _respond(req_id, error="Usage: /task-handoff <task-id> <status> <summary...>")
            return
        store = TaskLaneStore()
        task_id = str(args[0]).strip()
        maybe_status = str(args[1]).strip().lower()
        if maybe_status in VALID_TASK_STATUSES:
            status = maybe_status
            summary = " ".join(str(a) for a in args[2:]).strip()
        else:
            status = "needs_review"
            summary = " ".join(str(a) for a in args[1:]).strip()
        session_id = Path(state.session.path).stem if getattr(state.session, "path", None) else ""
        item = store.record_handoff(task_id, summary=summary, status=status, session_id=session_id)
        if item is None:
            _respond(req_id, error=f"Unknown task id: {task_id}")
            return
        _respond(req_id, result={"task": item.to_dict()})
        return

    if cmd == "/task-status":
        if len(args) < 2:
            _respond(req_id, error=f"Usage: /task-status <task-id> <{'|'.join(VALID_TASK_STATUSES)}>")
            return
        store = TaskLaneStore()
        item = store.set_status(str(args[0]).strip(), str(args[1]).strip().lower())
        if item is None:
            _respond(req_id, error="Invalid task id or status")
            return
        _respond(req_id, result={"task": item.to_dict()})
        return

    if cmd == "/task-add":
        raw = " ".join(str(a) for a in args).strip()
        if "::" not in raw:
            _respond(req_id, error="Usage: /task-add <lane> <title> :: <prompt>")
            return
        left, prompt_part = raw.split("::", 1)
        left_parts = left.strip().split(None, 1)
        if len(left_parts) < 2:
            _respond(req_id, error="Usage: /task-add <lane> <title> :: <prompt>")
            return
        lane, title = left_parts[0], left_parts[1]
        store = TaskLaneStore()
        item = store.create(title=title, lane=lane, initial_prompt=prompt_part.strip())
        _respond(req_id, result={"task": item.to_dict()})
        return

    if cmd == "/rewind":
        flags = {"--force", "force"}
        force = any(str(arg).lower() in flags for arg in args)
        targets = [str(arg) for arg in args if str(arg).lower() not in flags]
        outcome = state.checkpoints.rewind(targets[0] if targets else "", force=force)
        if outcome.error or outcome.conflicts:
            detail = outcome.error
            if outcome.conflicts:
                detail += ": " + ", ".join(outcome.conflicts[:5])
            _respond(req_id, error=detail)
            return
        _persist_state(state)
        _schedule_ready_notification(state)
        _respond(req_id, result={
            "checkpoint_id": outcome.checkpoint_id,
            "restored": outcome.restored,
        })
        return

    if cmd == "/budget":
        if not args:
            _respond(req_id, result={"budget": state.usage.budget_status()})
            return
        raw = str(args[0]).strip().lower()
        if raw in {"off", "0"}:
            budget = 0
        else:
            try:
                budget = int(raw.replace("_", ""))
            except ValueError:
                _respond(req_id, error="Usage: /budget <tokens|off>")
                return
            if budget < 0:
                _respond(req_id, error="Usage: /budget <tokens|off>")
                return
        state.usage.budget_tokens = budget
        _persist_state(state, {"token_budget": budget})
        _schedule_ready_notification(state)
        _respond(req_id, result={"budget": state.usage.budget_status()})
        return

    if cmd == "/tools-write":
        if not args or str(args[0]).lower() not in {"on", "off"}:
            _respond(req_id, error="Usage: /tools-write <on|off>")
            return
        state.tools_write = str(args[0]).lower() == "on"
        _persist_state(state, {"tools_write": state.tools_write})
        _schedule_ready_notification(state)
        _respond(req_id, result={"tools_write": state.tools_write})
        return

    if cmd == "/verify-hooks":
        if not args or str(args[0]).lower() not in {"on", "off"}:
            _respond(req_id, error="Usage: /verify-hooks <on|off>")
            return
        state.verify_hooks = str(args[0]).lower() == "on"
        _persist_state(state, {"verify_hooks": state.verify_hooks})
        _schedule_ready_notification(state)
        _respond(req_id, result={"verify_hooks": state.verify_hooks})
        return

    if cmd == "/shell":
        if not args:
            _respond(req_id, result={
                "active": bool(state.shell and state.shell.active),
                "cwd": str(state.shell.cwd if state.shell else state.workspace),
                "entries": len(state.shell.scrollback) if state.shell else 0,
            })
            return
        command = " ".join(str(arg) for arg in args).strip()
        if not command:
            _respond(req_id, error="Usage: /shell <command>")
            return
        shell = await ensure_shell(state)
        try:
            shell_result = await shell.run(command)
        except Exception as exc:
            _respond(req_id, error=f"Shell command failed: {exc}")
            return
        _schedule_ready_notification(state)
        _respond(req_id, result={
            "command": shell_result.command,
            "cwd": shell_result.cwd,
            "exit_code": shell_result.exit_code,
            "output": shell_result.output,
            "duration_ms": shell_result.duration_ms,
        })
        return

    if cmd == "/shell-reset":
        if state.shell is not None:
            await state.shell.close()
            state.shell = None
        _schedule_ready_notification(state)
        _respond(req_id, result={"reset": True})
        return

    if cmd == "/shell-log":
        limit = int(args[0]) if args and str(args[0]).isdigit() else 10
        entries = [
            {
                "command": item.command,
                "cwd": item.cwd,
                "exit_code": item.exit_code,
                "output": item.output,
                "duration_ms": item.duration_ms,
            }
            for item in (state.shell.scrollback[-limit:] if state.shell else [])
        ]
        _respond(req_id, result={"entries": entries})
        return

    if cmd == "/workspace":
        if not args:
            _respond(req_id, error="Usage: /workspace <path>")
            return
        state.workspace = Path(str(args[0])).expanduser().resolve()
        _persist_state(state, {"workspace": str(state.workspace)})
        await _refresh_tool_bridge_immediately(state)
        if state.shell is not None and state.shell.active:
            try:
                await state.shell.chdir(state.workspace)
            except Exception:
                pass
        _schedule_ready_notification(state)
        _respond(req_id, result={"workspace": str(state.workspace)})
        return

    if cmd == "/rom":
        if not args:
            _respond(req_id, error="Usage: /rom <path|none>")
            return
        if str(args[0]).lower() == "none":
            state.rom_path = None
        else:
            state.rom_path = Path(str(args[0])).expanduser().resolve()
        _persist_state(state, {"rom_path": str(state.rom_path) if state.rom_path else ""})
        await _refresh_tool_bridge_immediately(state)
        _schedule_ready_notification(state)
        _respond(req_id, result={"rom_path": str(state.rom_path) if state.rom_path else ""})
        return

    if cmd == "/focus":
        if not args:
            if state.focus_context:
                lines = state.focus_context.count("\n") + 1
                chars = len(state.focus_context)
                _respond(req_id, result={"active": True, "lines": lines, "chars": chars})
            else:
                _respond(req_id, result={"active": False})
            return
        arg = str(args[0])
        if arg.lower() == "clear":
            _clear_focus_context(state)
            _persist_state(state, {"focus_path": ""})
            _schedule_ready_notification(state)
            _respond(req_id, result={"cleared": True})
            return
        try:
            focus_path, content = await load_enriched_focus_file(
                state.workspace,
                arg,
                bridge=state.bridge,
                model=state.models.get(state.active_model),
                lsp_context_mode=state.lsp_context_mode,
            )
        except FileNotFoundError:
            _respond(req_id, error=f"File not found: {arg}")
            return
        except Exception as e:
            _respond(req_id, error=f"Error reading {arg}: {e}")
            return
        lines, chars = _set_focus_context(state, focus_path, content)
        _persist_state(state, {"focus_path": str(focus_path)})
        _schedule_ready_notification(state)
        _respond(req_id, result={
            "loaded": focus_path.name,
            "lines": lines,
            "chars": chars,
            "path": str(focus_path),
        })
        return

    if cmd == "/permissions":
        if args and str(args[0]).lower() == "clear":
            state.permission_rules.clear()
            _persist_state(state, {"permission_rules": {}})
            _schedule_ready_notification(state)
            _respond(req_id, result={"cleared": True})
            return
        allow = sorted(key for key, value in state.permission_rules.items() if value)
        deny = sorted(key for key, value in state.permission_rules.items() if not value)
        _respond(req_id, result={"allow": allow, "deny": deny})
        return

    if cmd == "/load":
        if state.backend_name != "studio":
            _respond(req_id, error="/load is only available on the studio backend")
            return
        target_name = str(args[0]) if args else state.active_model
        if args:
            try:
                target_name, _alias = resolve_existing_model_name(target_name, state.models)
            except RuntimeError as exc:
                state.model_lookup_failures += 1
                _respond(req_id, error=str(exc))
                return
            if _alias:
                state.model_alias_resolutions += 1
        else:
            if target_name not in state.models:
                _respond(req_id, error=f"Unknown model: {target_name}")
                return
        target = state.models[target_name]
        try:
            get_backend(state).resolve_request_model(target, auto_load=True, manual_load=True)
        except RuntimeError as exc:
            _respond(req_id, error=str(exc))
            return
        _schedule_ready_notification(state)
        _respond(req_id, result={"loaded": target_name})
        return

    if cmd == "/stats":
        user_msgs = sum(
            1 for engine in state.engines.values()
            for msg in engine.messages if msg.get("role") == "user"
        )
        tool_calls = sum(
            1 for engine in state.engines.values()
            for msg in engine.messages if msg.get("role") == "tool"
        )
        models_used = sorted(state.engines.keys())
        avg_tool_latency_ms = (
            int(state.tool_latency_ms_total / state.tool_latency_samples)
            if state.tool_latency_samples > 0 else 0
        )
        latency = state.request_latency_snapshot()
        _respond(req_id, result={
            "prompt_tokens": state.prompt_tokens,
            "completion_tokens": state.completion_tokens,
            "total_tokens": state.prompt_tokens + state.completion_tokens,
            "messages": user_msgs,
            "tool_calls": tool_calls,
            "engines": len(state.engines),
            "models_used": models_used,
            "session": str(state.session.path.name) if state.session.path else "",
            "cancel_count": state.cancel_count,
            "backend_restart_count": state.backend_restart_count,
            "tool_latency_ms": avg_tool_latency_ms,
            "tool_latency_samples": state.tool_latency_samples,
            "review_wait_ms": state.review_wait_ms,
            "permission_wait_ms": state.permission_wait_ms,
            "permission_timeout_count": state.permission_timeout_count,
            "review_timeout_count": state.review_timeout_count,
            "model_retry_count": state.model_retry_count,
            "model_retry_backoff_ms": state.model_retry_backoff_ms,
            "model_error_count": state.model_error_count,
            "tool_timeout_count": state.tool_timeout_count,
            "model_alias_resolutions": state.model_alias_resolutions,
            "model_lookup_failures": state.model_lookup_failures,
            "model_request_counts": dict(state.model_request_counts),
            "model_backpressure_count": state.model_backpressure_count,
            "tool_backpressure_count": state.tool_backpressure_count,
            "model_queue_highwater": state.model_queue_highwater,
            "tool_queue_highwater": state.tool_queue_highwater,
            "model_inflight_highwater": state.model_inflight_highwater,
            "tool_inflight_highwater": state.tool_inflight_highwater,
            "inflight_model_calls": state.inflight_model_calls,
            "queued_model_calls": state.queued_model_calls,
            "inflight_tool_calls": state.inflight_tool_calls,
            "queued_tool_calls": state.queued_tool_calls,
            "model_retry_max": state.model_retry_max,
            "model_retry_base_ms": int(state.model_retry_backoff_base_s * 1000),
            "tool_exec_timeout_s": state.tool_exec_timeout_s,
            "max_inflight_model_calls": state.max_inflight_model_calls,
            "max_inflight_tools": state.max_inflight_tools,
            "exec_queue_depth": state.exec_queue_depth,
            "request_count": state.request_count,
            "request_success_count": state.request_success_count,
            "request_error_count": state.request_error_count,
            "request_reject_count": state.request_reject_count,
            "request_cancel_count": state.request_cancel_count,
            "span_count": state.span_count,
            "last_request_id": state.last_request_id,
            "last_span_id": state.last_span_id,
            "last_tool_call_id": state.last_tool_call_id,
            "request_samples": int(latency["request_samples"]),
            "queued_ms_p50": int(latency["queued_ms_p50"]),
            "queued_ms_p95": int(latency["queued_ms_p95"]),
            "model_ms_p50": int(latency["model_ms_p50"]),
            "model_ms_p95": int(latency["model_ms_p95"]),
            "tool_ms_p50": int(latency["tool_ms_p50"]),
            "tool_ms_p95": int(latency["tool_ms_p95"]),
            "total_ms_p50": int(latency["total_ms_p50"]),
            "total_ms_p95": int(latency["total_ms_p95"]),
            "last_request_status": str(latency["last_request_status"]),
            "last_request_queued_ms": int(latency["last_request_queued_ms"]),
            "last_request_model_ms": int(latency["last_request_model_ms"]),
            "last_request_tool_ms": int(latency["last_request_tool_ms"]),
            "last_request_total_ms": int(latency["last_request_total_ms"]),
        })
        return

    if cmd == "/save":
        _respond(req_id, result={
            "path": str(state.session.path) if state.session.path else "",
            "messages": state.session.message_count,
        })
        return

    if cmd == "/sessions":
        sessions = list_sessions()
        _respond(req_id, result={"sessions": sessions})
        return

    if cmd == "/resume":
        filtered_args = [str(arg) for arg in args if str(arg).strip()]
        strip_thinking = "--strip-thinking" in filtered_args
        positional = [arg for arg in filtered_args if arg != "--strip-thinking"]
        if not positional:
            sessions = list_sessions()
            _respond(req_id, result={"sessions": sessions})
            return
        name = positional[0]
        try:
            match = find_session(name)
            loader = load_session_bundle_without_thinking if strip_thinking else load_session_bundle
            loaded = loader(Path(match["path"]))
        except Exception as exc:
            _respond(req_id, error=f"Failed to load session: {exc}")
            return
        restore_warnings = _restore_runtime_state(state, loaded.meta)
        z3ui_model_warning = _coerce_z3ui_active_model(state, str(loaded.meta.get("active_model") or state.active_model))
        if z3ui_model_warning:
            restore_warnings.append(z3ui_model_warning)
        await _refresh_tool_bridge_immediately(state)
        restored_count = 0
        for engine in state.engines.values():
            engine.reset()
        for model_name, msgs in loaded.model_messages.items():
            engine = state.get_engine(model_name)
            engine.messages = list(msgs)
            restored_count += len(msgs)
        state.turn_index = sum(1 for msg in loaded.transcript if msg.get("role") == "user")
        state.message_index = len(loaded.transcript)
        state.session.resume(Path(match["path"]), loaded.message_count)
        _schedule_ready_notification(state)
        _respond(req_id, result={
            "resumed": match["name"],
            "models": list(loaded.model_messages.keys()),
            "messages_restored": restored_count,
            "messages": loaded.transcript,
            "subagents": loaded.subagents,
            "warnings": restore_warnings,
            "thinking_stripped": strip_thinking,
            # Clients refresh the mode pill and budget meter from these after a resume.
            "permission_mode": state.permission_mode,
            "usage": state.usage.snapshot(),
        })
        return

    if cmd == "/export-training":
        if not state.session.path:
            _respond(req_id, error="No active session to export")
            return
        filtered_args = [str(arg) for arg in args if str(arg).strip()]
        include_thinking = "--include-thinking" in filtered_args
        positional = [arg for arg in filtered_args if arg != "--include-thinking"]
        out_path = Path(positional[0]) if positional else state.session.path.with_suffix(".training.jsonl")
        model_filter = positional[1] if len(positional) > 1 else None
        count = export_training(
            state.session.path,
            out_path,
            model_filter,
            include_thinking=include_thinking,
        )
        _respond(req_id, result={
            "path": str(out_path),
            "samples": count,
            "include_thinking": include_thinking,
        })
        return

    if cmd == "/compact":
        # Usage: /compact [model-name]  — defaults to active model
        model_name = str(args[0]).strip() if args else state.active_model
        model_cfg = state.models.get(model_name)
        if model_cfg is None:
            _respond(req_id, error=f"Unknown model: {model_name}")
            return
        engine = state.get_engine(model_name)
        if engine.compactor is None:
            _respond(req_id, error=(
                f"No compactor configured for '{model_name}'. "
                "Set context_budget in chat_registry.toml to enable."
            ))
            return
        compaction_event = await compact_session_history(state, model_name)
        if compaction_event is None:
            _respond(req_id, result={"compacted": False, "reason": "no messages to compact"})
            return
        _notify("context/compacted", context_compacted_params(
            summary=compaction_event.summary,
            replaced=compaction_event.replaced_count,
            tokens_before=compaction_event.tokens_before,
            tokens_after=compaction_event.tokens_after,
            model=model_name,
        ))
        _respond(req_id, result={
            "compacted": True,
            "model": model_name,
            "replaced": compaction_event.replaced_count,
            "tokens_before": compaction_event.tokens_before,
            "tokens_after": compaction_event.tokens_after,
        })
        return

    if cmd == "/orchestrator":
        if not args:
            resolved, auto_selected, routing = _orchestrator_routing_payload(state)
            _respond(req_id, result={
                "orchestrator": state.orchestrator_model,
                "resolved": resolved,
                "auto_selected": auto_selected,
                "routing": routing,
            })
            return
        choice = str(args[0]).strip()
        if choice in {"auto", "-", ""}:
            state.orchestrator_model = ""
            warning = ""
        else:
            try:
                resolved_choice, alias = resolve_existing_model_name(choice, state.models)
            except RuntimeError:
                state.model_lookup_failures += 1
                _respond(req_id, error=f"Unknown model: {choice}")
                return
            if alias:
                state.model_alias_resolutions += 1
            cfg = state.models[resolved_choice]
            if cfg.is_cloud and not cfg.resolve_api_key():
                _respond(req_id, error=f"Cloud model '{resolved_choice}' has no API key configured")
                return
            state.orchestrator_model = resolved_choice
            warning = f"Legacy alias '{alias}' now resolves to '{state.orchestrator_model}'." if alias else ""

        resolved, auto_selected, routing = _orchestrator_routing_payload(state)
        _persist_state(state, {"orchestrator_model": state.orchestrator_model})
        _schedule_ready_notification(state)
        _respond(req_id, result={
            "orchestrator": state.orchestrator_model,
            "resolved": resolved,
            "auto_selected": auto_selected,
            "routing": routing,
            "warning": warning,
        })
        return

    if cmd == "/subagent-tools":
        if not args:
            _respond(req_id, result={"enabled": state.subagent_tools_enabled})
            return
        choice = str(args[0]).lower()
        if choice not in {"on", "off"}:
            _respond(req_id, error="Usage: /subagent-tools <on|off>")
            return
        state.subagent_tools_enabled = choice == "on"
        await _refresh_tool_bridge_immediately(state)
        _respond(req_id, result={"enabled": state.subagent_tools_enabled})
        return

    if cmd == "/subagent":
        if len(args) < 2:
            _respond(req_id, error="Usage: /subagent <model-name> <prompt> [--profile <name>] [--rounds N]")
            return
        model_name = str(args[0])
        # Collect the prompt from remaining args, stripping out any flags
        prompt_parts: list[str] = []
        tool_profile_override = ""
        max_rounds = 12
        i = 1
        while i < len(args):
            arg = str(args[i])
            if arg == "--profile" and i + 1 < len(args):
                tool_profile_override = str(args[i + 1])
                i += 2
                continue
            if arg == "--rounds" and i + 1 < len(args):
                try:
                    max_rounds = max(1, int(args[i + 1]))
                except (TypeError, ValueError):
                    pass
                i += 2
                continue
            prompt_parts.append(arg)
            i += 1
        prompt = " ".join(prompt_parts).strip()
        if not prompt:
            _respond(req_id, error="Subagent prompt is empty")
            return

        model_cfg = state.models.get(model_name)
        if model_cfg is None:
            _respond(req_id, error=f"Unknown model: {model_name}")
            return
        selection_error = direct_model_selection_error(model_cfg)
        if selection_error:
            _respond(req_id, error=selection_error)
            return

        config = SubagentConfig(
            name=model_name,
            model=model_cfg,
            tool_profile=tool_profile_override or model_cfg.tool_profile,
            max_rounds=max_rounds,
            max_tokens=model_cfg.max_tokens,
            temperature=model_cfg.temperature,
            thinking=bool(model_cfg.thinking_tier),
        )
        try:
            raw_prompt = prompt
            prompt = await _enrich_prompt_with_workspace_context(state, prompt, model=model_cfg)
            system_context = await state.subagent_runner.resolve_system_context(model_cfg, raw_prompt)
            result = await state.subagent_runner.spawn(
                config,
                prompt,
                system_context=system_context,
                on_event=state._subagent_event_hook,
            )
        except Exception as exc:
            _respond(req_id, error=f"Subagent failed: {exc}")
            return

        _respond(req_id, result={
            "id": result.id,
            "name": result.name,
            "model": result.model_name,
            "text": result.text,
            "prompt_tokens": result.prompt_tokens,
            "completion_tokens": result.completion_tokens,
            "tool_calls": result.tool_calls,
            "error": result.error or None,
        })
        return

    _respond(req_id, error=f"Unknown command: {cmd}")


async def handle_complete(state: ServeState, req_id: int, params: dict) -> None:
    """Single non-streaming completion used by the vscode-z3cli FIM cold path.

    Accepts either a fully-formed `prompt` string or `prefix`/`suffix` pieces
    that are wrapped in the active model's FIM tokens. Resolves the requested
    alias against the model registry (auto-loading the model if needed) and
    posts to the OpenAI-compatible `/completions` endpoint of the active
    backend.
    """
    if not isinstance(params, dict):
        _respond(req_id, error="complete: params must be an object")
        return

    raw_alias = params.get("model")
    alias = (str(raw_alias).strip() if raw_alias is not None else "") or active_model_name(state)

    try:
        max_tokens = int(params.get("max_tokens") or 96)
    except (TypeError, ValueError):
        max_tokens = 96
    try:
        temperature = float(params.get("temperature", 0.1))
    except (TypeError, ValueError):
        temperature = 0.1

    raw_stop = params.get("stop")
    stop: list[str] = []
    if isinstance(raw_stop, list):
        stop = [str(s) for s in raw_stop if isinstance(s, str)]

    try:
        resolved_name, _ = resolve_existing_model_name(alias, state.models)
    except RuntimeError:
        _respond(req_id, error=f"complete: unknown model alias {alias!r}")
        return
    target = state.models.get(resolved_name)
    if target is None:
        _respond(req_id, error=f"complete: unknown model alias {alias!r}")
        return

    try:
        model_id = resolve_request_model_name(state, target)
    except Exception as exc:
        _respond(req_id, error=f"complete: resolve_request_model failed: {exc}")
        return

    prompt_override = params.get("prompt")
    if isinstance(prompt_override, str) and prompt_override:
        prompt = prompt_override
    else:
        prefix = params.get("prefix") if isinstance(params.get("prefix"), str) else ""
        suffix = params.get("suffix") if isinstance(params.get("suffix"), str) else ""
        prompt = build_fim_prompt(prefix or "", suffix or "", resolved_name)

    api_base = (
        state.studio_api_base if state.backend_name == "studio" else state.llamacpp_api_base
    )
    provider = LocalProvider(api_base)
    try:
        result = await provider.complete(
            model_id=model_id,
            prompt=prompt,
            max_tokens=max_tokens,
            temperature=temperature,
            stop=stop or None,
            timeout=20.0,
        )
    except Exception as exc:
        _respond(req_id, error=f"complete: {exc}")
        return
    finally:
        await provider.close()

    _respond(req_id, result={
        "text": result.text,
        "finish_reason": result.finish_reason,
        "prompt_tokens": result.usage.prompt_tokens,
        "completion_tokens": result.usage.completion_tokens,
        "model": resolved_name,
    })


async def serve_main(extra_args: list[str]) -> None:
    """Main loop: read JSON-RPC from stdin, dispatch, write to stdout."""
    # Redirect logging to stderr so stdout is clean JSON
    import logging
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    for stream in (sys.stdout, sys.stderr):
        try:
            os.set_blocking(stream.fileno(), True)
        except (AttributeError, OSError, ValueError):
            pass

    defer_startup_tool_bridge = str(
        os.environ.get("Z3CLI_DEFER_STARTUP_TOOL_BRIDGE", "1"),
    ).strip().lower() not in {"0", "false", "off", "no"}
    state = await init_state(extra_args, defer_tool_bridge=defer_startup_tool_bridge)
    await _notify_ready_async(state)
    if state.startup_tool_bridge_warming and state.tools_enabled:
        state.startup_tool_bridge_task = asyncio.create_task(
            _run_startup_tool_bridge_warmup(state),
            name="serve:startup-tool-bridge",
        )

    reader: asyncio.StreamReader | None = None
    if os.name != "nt":
        loop = asyncio.get_event_loop()
        reader = asyncio.StreamReader()
        protocol = asyncio.StreamReaderProtocol(reader)
        await loop.connect_read_pipe(lambda: protocol, sys.stdin)

    active_chats: set[asyncio.Task[None]] = set()
    chat_tasks_by_request: dict[str, asyncio.Task[None]] = {}

    def _track_chat(request_id: str, task: asyncio.Task[None]) -> None:
        active_chats.add(task)
        chat_tasks_by_request[request_id] = task

        def _on_done(done: asyncio.Task[None]) -> None:
            active_chats.discard(done)
            current = chat_tasks_by_request.get(request_id)
            if current is done:
                chat_tasks_by_request.pop(request_id, None)

        task.add_done_callback(_on_done)

    workbench_tasks: set[asyncio.Task[None]] = set()

    async def _run_workbench(req_id: int, method: str, params: Any) -> None:
        try:
            _respond(req_id, result=await workbench.dispatch(method, params))
        except Exception as exc:
            _respond(req_id, error=str(exc))

    while True:
        if os.name == "nt":
            raw_line = await asyncio.to_thread(sys.stdin.readline)
            if not raw_line:
                break  # EOF — frontend closed
            line = raw_line.strip()
        else:
            assert reader is not None
            line_bytes = await reader.readline()
            if not line_bytes:
                break  # EOF — frontend closed
            line = line_bytes.decode("utf-8").strip()
        if not line:
            continue

        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue

        method = msg.get("method", "")
        req_id = msg.get("id")
        params = msg.get("params", {})

        if method == "shutdown":
            if active_chats:
                state.cancel_requested = True
                state.cancel_pending_prompts()
                for request_id in list(chat_tasks_by_request.keys()):
                    state.mark_request_cancelled(request_id)
                for task in list(active_chats):
                    task.cancel()
            break
        elif method == "cancel":
            cancel_request_id = ""
            if isinstance(params, dict):
                requested = params.get("request_id")
                if isinstance(requested, str) and requested.strip():
                    cancel_request_id = requested.strip()
            if not cancel_request_id:
                for request_id in reversed(list(chat_tasks_by_request.keys())):
                    task = chat_tasks_by_request.get(request_id)
                    if task is not None and not task.done():
                        cancel_request_id = request_id
                        break
            if not cancel_request_id:
                continue
            state.cancel_count += 1
            state.mark_request_cancelled(cancel_request_id)
            if cancel_request_id not in chat_tasks_by_request:
                state.clear_request_runtime_refs(cancel_request_id)
            _persist_state(state)
            continue
        elif method == "chat":
            state.cancel_requested = False
            request_id = _next_request_id(state)
            state.clear_request_cancelled(request_id)
            if req_id is not None:
                _respond(req_id, result={"accepted": True, "request_id": request_id})
            chat_task = asyncio.create_task(
                run_budgeted_chat_request(
                    state,
                    params,
                    request_id=request_id,
                ),
            )
            _track_chat(request_id, chat_task)
        elif method == "command" and req_id is not None:
            try:
                await handle_command(state, req_id, params)
            except Exception as exc:
                _respond(req_id, error=str(exc))
        elif str(method).startswith("route/") and req_id is not None:
            try:
                handled = await handle_route_rpc(state, req_id, str(method), params)
            except Exception as exc:
                _respond(req_id, error=str(exc))
                continue
            if not handled:
                _respond(req_id, error=f"Unknown method: {method}")
        elif str(method).startswith("inventory/") and req_id is not None:
            try:
                handled = await handle_inventory_rpc(state, req_id, str(method), params)
            except Exception as exc:
                _respond(req_id, error=str(exc))
                continue
            if not handled:
                _respond(req_id, error=f"Unknown method: {method}")
        elif str(method).startswith("workbench/") and req_id is not None:
            # Training/eval calls take tens of seconds; keep reading cancel/chat meanwhile.
            wb_task = asyncio.create_task(_run_workbench(req_id, str(method), params))
            workbench_tasks.add(wb_task)
            wb_task.add_done_callback(workbench_tasks.discard)
        elif method == "complete" and req_id is not None:
            try:
                await handle_complete(state, req_id, params)
            except Exception as exc:
                _respond(req_id, error=str(exc))
        elif method == "status" and req_id is not None:
            _respond(req_id, result=await _build_ready_params_async(state))
        elif method == "models" and req_id is not None:
            ready = await _build_ready_params_async(state)
            _respond(req_id, result=ready["models"])
        elif req_id is not None:
            _respond(req_id, error=f"Unknown method: {method}")

    # Wait for active chats to finish
    if active_chats:
        state.cancel_requested = True
        state.cancel_pending_prompts()
        for request_id in list(chat_tasks_by_request.keys()):
            state.mark_request_cancelled(request_id)
        pending = list(active_chats)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)

    await shutdown_state(state)


async def shutdown_state(state: ServeState) -> None:
    """Stop background tasks and close the session, engines, bridge and shell."""
    await _cancel_startup_tool_bridge_warmup(state)
    if state.focus_refresh_task is not None and not state.focus_refresh_task.done():
        state.focus_refresh_task.cancel()
        try:
            await state.focus_refresh_task
        except asyncio.CancelledError:
            pass
        except Exception:
            pass
    if state.ready_refresh_task is not None and not state.ready_refresh_task.done():
        state.ready_refresh_task.cancel()
        try:
            await state.ready_refresh_task
        except asyncio.CancelledError:
            pass
        except Exception:
            pass

    await close_inventory_sidecar(state)
    state.session.close()
    for engine in state.engines.values():
        await engine.close()
    if state.bridge:
        await state.bridge.close()
    if state.shell:
        await state.shell.close()
