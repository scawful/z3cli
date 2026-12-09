"""One chat turn, independent of where its events go.

`handle_chat` runs a turn against the engine and reports every event through
`state.sink`. The serve loop's sink writes JSON-RPC to stdout; headless mode
installs a sink that writes JSONL and records the outcome for an exit code.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
from typing import TYPE_CHECKING, Any, Protocol

from app.ipc_schema import (
    AttachmentMeta,
    ConstructRef,
    MessageRole,
    NotificationParams,
    context_compacted_params,
    done_params,
    error_params,
    message_params,
    routing_decision_params,
    text_params,
    thinking_params,
    tool_call_params,
    tool_result_params,
)
from app.runtime import (
    HYBRID_MODE,
    ORACLE_FAMILY_MODELS,
    ORCHESTRATOR_MODE,
    add_attachment_context_packs,
    add_construct_context_packs,
    build_harness_capabilities_prompt,
    build_harness_prompt,
    build_local_identity_prompt,
    build_oracle_answer_after_grounding_prompt,
    build_oracle_coder_prompt,
    build_oracle_hidden_routing_prompt,
    build_oracle_natural_chat_prompt,
    build_oracle_prefetch_forced_reply,
    build_oracle_prefetch_session_records,
    build_oracle_register_grounding_prompt,
    build_orchestrator_prompt,
    build_tool_bias_prompt,
    build_tool_use_prompt,
    build_unavailable_tool_forced_reply,
    collect_oracle_context_packs,
    enrich_prompt_with_attachments,
    enrich_prompt_with_construct_refs,
    enrich_prompt_with_oracle_context,
    ensure_targets_available,
    merge_system_prompts,
    resolve_existing_model_name,
    resolve_message_attachments,
    resolve_message_construct_refs,
    resolve_oracle_profile_system_prompts,
    resolve_targets_with_reason,
)
from app.shared_runtime import (
    active_model_name,
    maybe_reset_engine_for_topic_shift,
    persist_state as _persist_state,
    resolve_focus_context as _resolve_focus_context,
    resolve_keep_tool_round_reasoning,
    resolve_max_tool_result,
    resolve_request_model_name,
    use_lean_llamacpp_prompt,
)
from app.tooling import wrap_bridge_for_model
from core.config import ModelConfig
from core.engine import (
    CompactionEvent, DoneEvent, ErrorEvent, TextEvent, ThinkingEvent,
    ToolCallEvent, ToolResultEvent, summarize_tool_result_for_history,
)
from core.oracle_teacher_router import build_teacher_router_system_prompt
from core.provider import encode_image_content_part
from core.permission_modes import build_permission_mode_prompt
from core.project_memory import build_project_memory_prompt
from core.subagent_bridge import SubagentBridge
from core.tool_bridge import CompositeBridge, ToolBridge

if TYPE_CHECKING:
    from app.serve import ServeState


class TurnSink(Protocol):
    """Destination for a turn's notifications and its JSON-RPC response."""

    def notify(self, method: str, params: NotificationParams | None = None) -> None: ...

    def respond(self, req_id: int, result: object = None, error: str | None = None) -> None: ...


_REASONING_PREFIX_RE = re.compile(
    r"^(the user\b|okay[, ]|alright[, ]|hmm[, ]|first[, ]|let me\b|i should\b|i need to\b|"
    r"wait[, ]|another thing\b|alternatively\b|since i can't\b|without knowing\b|"
    r"looking through\b|the primary workspace is\b|maybe\b|perhaps\b)",
    re.IGNORECASE,
)


def _normalize_paragraph_key(text: str) -> str:
    return " ".join(text.split()).strip().lower()


_FORBIDDEN_IMAGE_SEGMENTS = frozenset({".ssh", ".gnupg", ".aws", ".kube"})


def _resolve_chat_images(
    workspace: Path,
    raw_images: Any,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Validate optional `images` RPC entries and encode them as `image_url` blocks."""
    if not raw_images or not isinstance(raw_images, list):
        return [], []
    ws_root = workspace.expanduser().resolve()
    parts: list[dict[str, Any]] = []
    accepted_paths: list[str] = []
    for item in raw_images[:8]:
        raw_path = str(item.get("path", "") if isinstance(item, dict) else item or "").strip()
        if not raw_path:
            continue
        path_obj = Path(raw_path).expanduser()
        if ".." in path_obj.parts:
            raise ValueError(f"Image path cannot contain '..': {raw_path!r}")
        if {part.lower() for part in path_obj.parts} & _FORBIDDEN_IMAGE_SEGMENTS:
            raise ValueError(f"Refusing image inside protected directory: {raw_path!r}")
        candidate = path_obj if path_obj.is_absolute() else (ws_root / path_obj)
        resolved = candidate.resolve()
        if not path_obj.is_absolute() and not resolved.is_relative_to(ws_root):
            raise ValueError(f"Relative image path must stay inside workspace: {raw_path!r}")
        parts.append(encode_image_content_part(resolved))
        accepted_paths.append(str(resolved))
    return parts, accepted_paths


def _is_hidden_reasoning_paragraph(text: str) -> bool:
    compact = " ".join(text.split()).strip()
    if not compact:
        return False
    lowered = compact.lower()
    if _REASONING_PREFIX_RE.match(compact):
        return True
    return (
        "the user " in lowered
        or "i should " in lowered
        or "i need to " in lowered
        or "let me " in lowered
    )


def _extract_tool_anchor(tool_name: str, result: str) -> str:
    for raw_line in result.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        line = re.sub(r"^#+\s*", "", line)
        if len(line) > 160:
            line = line[:157].rstrip() + "..."
        return line
    return tool_name


# `Menu/x.asm:92`, `Menu/x.asm` (line 3), `x.json` (lines 653-664)
_FILE_LINE_CITATION_RE = re.compile(
    r"[A-Za-z0-9_./-]+\.[A-Za-z0-9]{1,6}`?(?::\d+|\s*\(lines?\s+\d+)"
)


def _ensure_tool_evidence_anchor(content: str, tool_results: list[tuple[str, str]]) -> str:
    if not tool_results:
        return content
    # An answer that already cites file:line evidence is grounded; prefixing the
    # last tool result (often an empty search) would misstate what it rests on.
    if _FILE_LINE_CITATION_RE.search(content):
        return content
    tool_name, result = tool_results[-1]
    anchor = _extract_tool_anchor(tool_name, result)
    lowered = content.lower()
    if "evidence:" in lowered or f"`{tool_name}`" in content or anchor.lower() in lowered:
        return content
    prefix = f"Evidence: `{tool_name}` -> {anchor}"
    return f"{prefix}\n\n{content}" if content else prefix


def _sanitize_assistant_content(content: str, *, tool_results: list[tuple[str, str]] | None = None) -> str:
    tool_results = tool_results or []
    content = re.sub(r"<tool_call>\s*.*?\s*</tool_call>", "", content, flags=re.DOTALL)
    content = re.sub(r"<tool_call>\s*.*$", "", content, flags=re.DOTALL)
    paragraphs = [part.strip() for part in re.split(r"\n\s*\n", content) if part.strip()]
    if not paragraphs:
        return content.strip()

    deduped: list[str] = []
    previous_key = ""
    for paragraph in paragraphs:
        key = _normalize_paragraph_key(paragraph)
        if key and key == previous_key:
            continue
        deduped.append(paragraph)
        previous_key = key

    while deduped and _is_hidden_reasoning_paragraph(deduped[0]):
        deduped.pop(0)

    cleaned = "\n\n".join(deduped).strip()
    if not cleaned:
        return cleaned
    if tool_results:
        cleaned = _ensure_tool_evidence_anchor(cleaned, tool_results)
    return cleaned


def _assistant_text_delta(
    raw_content: str,
    rendered_content: str,
    *,
    tool_results: list[tuple[str, str]] | None = None,
) -> tuple[str, str]:
    sanitized = _sanitize_assistant_content(raw_content, tool_results=tool_results)
    if not sanitized:
        return sanitized, ""
    if not rendered_content:
        return sanitized, sanitized
    if sanitized.startswith(rendered_content):
        return sanitized, sanitized[len(rendered_content):]
    if rendered_content.startswith(sanitized):
        return sanitized, ""
    return sanitized, ""


def _emit_request_telemetry(
    state: "ServeState",
    *,
    request_id: str,
    end_status: str,
    queued_ms: int,
    model_ms: int,
    tool_ms: int,
    total_ms: int,
    routing: list[dict[str, object]] | None = None,
) -> None:
    """Emit one structured request lifecycle record for log ingestion."""
    if not state.request_telemetry_stderr:
        return
    payload = {
        "event": "request.lifecycle",
        "request_id": request_id,
        "status": end_status,
        "queued_ms": max(0, int(queued_ms)),
        "model_ms": max(0, int(model_ms)),
        "tool_ms": max(0, int(tool_ms)),
        "total_ms": max(0, int(total_ms)),
        "backend": state.backend_name,
        "mode": state.mode,
        "active_model": active_model_name(state),
        "inflight_model_calls": state.inflight_model_calls,
        "queued_model_calls": state.queued_model_calls,
        "routing": routing,
    }
    try:
        sys.stderr.write(json.dumps(payload, ensure_ascii=False) + "\n")
        sys.stderr.flush()
    except Exception:
        # Telemetry must not impact request handling.
        pass


def _make_request_subagent_bridge(
    state: "ServeState",
    model: ModelConfig,
    *,
    parent_id: str = "",
) -> SubagentBridge:
    return SubagentBridge(
        runner=state.subagent_runner,
        models=state.models,
        system_context_fn=state.subagent_runner.resolve_system_context,
        parent_model=model.name,
        parent_id=parent_id,
    )


def _compose_request_bridge(
    state: "ServeState",
    model: ModelConfig,
    *,
    parent_id: str = "",
) -> ToolBridge | None:
    base_bridge = wrap_bridge_for_model(
        state.bridge,
        model.tool_profile,
        read_only=not state.tools_write,
        deferred_tools=model.deferred_tools,
        core_tools=model.core_tools,
    )
    if state.subagent_tools_enabled or state.mode == ORCHESTRATOR_MODE:
        subagent_bridge = _make_request_subagent_bridge(state, model, parent_id=parent_id)
        if base_bridge is None:
            base_bridge = subagent_bridge
        else:
            base_bridge = CompositeBridge([base_bridge, subagent_bridge])
    return state.apply_tool_budget(base_bridge)


def _build_orchestrator_catalog(state: "ServeState", model: ModelConfig) -> str:
    """Build the orchestrator system prompt using the current specialist registry."""
    specialists = _make_request_subagent_bridge(state, model).specialist_entries()
    return build_orchestrator_prompt(specialists)


def _next_turn_id(state: ServeState) -> str:
    state.turn_index += 1
    return f"turn-{state.turn_index}"


def _make_span_id(request_id: str, target_name: str, ordinal: int) -> str:
    base = request_id or "req-unknown"
    return f"{base}:{target_name}:{ordinal}"


def _emit_message(
    state: ServeState,
    *,
    role: MessageRole,
    content: str,
    turn_id: str,
    thinking: str = "",
    request_id: str = "",
    span_id: str = "",
    model: str = "",
    tool_name: str = "",
    tool_server: str = "",
    tool_arguments: str = "",
    tool_group: str = "",
    attachments: list[AttachmentMeta] | None = None,
    construct_refs: list[ConstructRef] | None = None,
    duration_ms: int | None = None,
) -> None:
    message_id = f"live-{state.message_index}"
    state.message_index += 1
    state.sink.notify("message", message_params(
        message_id=message_id,
        role=role,
        content=content,
        timestamp=int(datetime.now(timezone.utc).timestamp() * 1000),
        thinking=thinking or None,
        turn_id=turn_id,
        model=model or None,
        tool_name=tool_name or None,
        tool_server=tool_server or None,
        tool_arguments=tool_arguments or None,
        tool_group=tool_group or None,
        attachments=attachments or None,
        construct_refs=construct_refs or None,
        request_id=request_id or None,
        span_id=span_id or None,
        duration_ms=duration_ms,
    ))


def notify_routing_decision(state: Any, request_id: str, targets: list[Any], decisions: list[Any]) -> bool:
    """Tell clients which model a mode-driven turn was routed to. Returns True when it was sent.

    Manual and broadcast turns are not announced; their target is the user's own choice.
    """
    if not request_id or not decisions or state.mode not in (HYBRID_MODE, ORCHESTRATOR_MODE):
        return False
    state.sink.notify("routing/decision", routing_decision_params(
        request_id=request_id,
        mode=state.mode,
        target=targets[0].name if targets else "",
        reason=str(decisions[0].reason),
    ))
    return True

async def _await_startup_tool_bridge(state: ServeState) -> None:
    """Block request handling until deferred startup tool warmup finishes."""
    task = state.startup_tool_bridge_task
    if task is None:
        return
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        raise
    except Exception:
        return


async def handle_chat(
    state: ServeState,
    req_id: int | None,
    params: dict,
    *,
    request_id: str = "",
) -> tuple[str, int]:
    """Handle a chat request — stream events as notifications, respond when done."""
    message = str(params.get("message", ""))
    requested_attachments = params.get("attachments")
    requested_construct_refs = params.get("construct_refs")
    try:
        image_parts, image_paths = _resolve_chat_images(state.workspace, params.get("images"))
    except ValueError as exc:
        raise ValueError(f"invalid images attachment: {exc}") from exc
    requested_model = params.get("model")
    active_model = state.active_model
    _alias = ""
    if isinstance(requested_model, str) and requested_model:
        try:
            active_model, _alias = resolve_existing_model_name(str(requested_model), state.models)
        except RuntimeError:
            state.model_lookup_failures += 1
            raise
    if _alias:
        state.model_alias_resolutions += 1
    if state.startup_tool_bridge_warming:
        await _await_startup_tool_bridge(state)
    attachments = resolve_message_attachments(
        state.workspace,
        message,
        requested=requested_attachments if isinstance(requested_attachments, list) else None,
    )
    construct_refs = resolve_message_construct_refs(
        state.workspace,
        message,
        requested=requested_construct_refs if isinstance(requested_construct_refs, list) else None,
    )
    attachment_meta: list[AttachmentMeta] = [
        {
            "path": str(item["path"]),
            "lines": int(item["lines"]),
            "chars": int(item["chars"]),
        }
        for item in attachments
    ]
    construct_ref_meta: list[ConstructRef] = []
    for item in construct_refs:
        ref_entry: ConstructRef = {
            "kind": str(item["kind"]),
            "query": str(item["query"]),
        }
        if item.get("token"):
            ref_entry["token"] = str(item["token"])
        if item.get("id"):
            ref_entry["id"] = str(item["id"])
        if item.get("label"):
            ref_entry["label"] = str(item["label"])
        construct_ref_meta.append(ref_entry)

    raw_temperature = params.get("temperature")
    temperature = float(raw_temperature) if raw_temperature is not None else state.temperature
    raw_max_tokens = params.get("max_tokens")
    max_tokens = int(raw_max_tokens) if raw_max_tokens is not None else state.max_tokens

    targets, decisions = resolve_targets_with_reason(
        models=state.models,
        routers=state.routers,
        active_model=active_model,
        mode=state.mode,
        prompt=message,
        broadcast_models=state.broadcast_models,
        backend_name=state.backend_name,
        llamacpp_model=state.llamacpp_model,
        temperature=temperature,
        max_tokens=max_tokens,
        orchestrator_model=state.orchestrator_model,
    )
    if request_id:
        state.request_routing_decisions[request_id] = [
            decision.to_dict() for decision in decisions
        ]
    notify_routing_decision(state, request_id, targets, decisions)
    ensure_targets_available(targets)

    multi_target = len(targets) > 1
    for target in targets:
        state.model_request_counts[target.name] = state.model_request_counts.get(target.name, 0) + 1
    target_turns: list[tuple[ModelConfig, str, str, list[dict[str, Any]], str]] = []
    for target in targets:
        target_prefetch_bridge = None
        if state.tools_enabled and target.tools_enabled:
            target_prefetch_bridge = wrap_bridge_for_model(
                state.bridge,
                target.tool_profile,
                read_only=not state.tools_write,
                deferred_tools=target.deferred_tools,
                core_tools=target.core_tools,
            )
        target_construct_refs = await add_construct_context_packs(
            construct_refs,
            bridge=state.bridge,
            workspace=state.workspace,
        )
        target_attachments = await add_attachment_context_packs(
            attachments,
            bridge=state.bridge,
            model=target,
            lsp_context_mode=state.lsp_context_mode,
            prompt_query=message,
        )
        lean_prompt = use_lean_llamacpp_prompt(state)
        oracle_context = await collect_oracle_context_packs(
            message,
            bridge=target_prefetch_bridge,
            model=target,
            max_chars=1200 if lean_prompt else 2400,
            max_calls=2 if lean_prompt else 4,
        )
        target_engine_message = enrich_prompt_with_attachments(
            enrich_prompt_with_construct_refs(message, target_construct_refs),
            target_attachments,
        )
        target_engine_message = enrich_prompt_with_oracle_context(target_engine_message, oracle_context)
        target_focus_context = await _resolve_focus_context(state, target.name, query=message)
        forced_reply = (
            build_oracle_prefetch_forced_reply(message, oracle_context)
            or build_unavailable_tool_forced_reply(message, target_prefetch_bridge)
        )
        target_turns.append((target, target_engine_message, target_focus_context, oracle_context, forced_reply))
    prompt_tokens = 0
    completion_tokens = 0
    cache_creation_tokens = 0
    cache_read_tokens = 0
    request_tool_ms = 0
    end_status = "success"
    stop_reason = ""
    turn_rounds: list[dict[str, Any]] = []
    recovered_from_length = False
    turn_id = _next_turn_id(state)

    # Record user message to session
    is_first_message = state.session.message_count == 0
    for target, target_engine_message, _target_focus_context, oracle_context, _forced_reply in target_turns:
        session_user_msg: dict[str, Any] = {
            "role": "user",
            "content": target_engine_message,
            "display_content": message,
            "attachments": attachment_meta,
            "construct_refs": construct_ref_meta,
            "turn_id": turn_id,
            "request_id": request_id,
        }
        if image_paths:
            session_user_msg["images"] = image_paths
        state.session.append_engine_msg(target.name, session_user_msg)
        for record in build_oracle_prefetch_session_records(message, oracle_context):
            state.session.append_engine_msg(target.name, {
                "role": "assistant",
                "content": None,
                "turn_id": turn_id,
                "request_id": request_id,
                "tool_calls": [{
                    "name": record["tool_name"],
                    "arguments": record["arguments_json"],
                    "server": record["server"],
                    "tool_call_id": record["tool_call_id"],
                    "tool_group": record["tool_group"],
                    "request_id": request_id,
                }],
            })
            state.session.append_engine_msg(target.name, {
                "role": "tool",
                "name": record["tool_name"],
                "server": record["server"],
                "content": record["content"],
                "turn_id": turn_id,
                "tool_call_id": record["tool_call_id"],
                "tool_group": record["tool_group"],
                "request_id": request_id,
            })
            state.tool_call_count += 1
    if is_first_message:
        state.session.rename_from_first_message(message)
    _persist_state(state, model_name=active_model)
    _emit_message(
        state,
        role="user",
        content=message,
        turn_id=turn_id,
        request_id=request_id,
        attachments=attachment_meta,
        construct_refs=construct_ref_meta,
    )

    for target_index, (target, engine_message, focus_context, _oracle_context, forced_reply) in enumerate(target_turns, start=1):
        loop = asyncio.get_running_loop()
        tool_started_at: dict[str, float] = {}
        tool_groups_by_call_id: dict[str, str] = {}
        pending_anon_tool_groups: list[str] = []
        span_id = _make_span_id(request_id, target.name, target_index) if request_id else ""
        if span_id:
            state.span_count += 1
            state.last_span_id = span_id
        if forced_reply:
            if multi_target:
                state.sink.notify("text", text_params(f"\n\n### {target.name}\n\n", request_id=request_id, span_id=span_id))
            state.sink.notify("text", text_params(forced_reply, request_id=request_id, span_id=span_id))
            state.session.append_engine_msg(target.name, {
                "role": "assistant",
                "content": forced_reply,
                "turn_id": turn_id,
                "request_id": request_id,
                "span_id": span_id,
            })
            _emit_message(
                state,
                role="assistant",
                content=forced_reply,
                turn_id=turn_id,
                request_id=request_id,
                span_id=span_id,
                model=target.name,
            )
            state.message_count += 1
            _persist_state(state, model_name=target.name)
            continue
        request_name = resolve_request_model_name(state, target)
        engine = state.get_engine(target.name)
        maybe_reset_engine_for_topic_shift(engine, message)
        state.bind_request_engine(request_id, engine)
        retry_count_start = int(getattr(engine, "provider_retry_count", 0))
        retry_backoff_start = int(getattr(engine, "provider_retry_backoff_ms", 0))
        provider_errors_start = int(getattr(engine, "provider_error_count", 0))
        tool_timeout_start = int(getattr(engine, "tool_timeout_count", 0))
        effective_bridge = _compose_request_bridge(state, target)
        engine.bridge = effective_bridge
        tools_available = bool(effective_bridge and state.tools_enabled and target.tools_enabled)
        use_native_tools = bool(tools_available and target.native_tools)
        max_tool_result = resolve_max_tool_result(target)
        keep_tool_round_reasoning = resolve_keep_tool_round_reasoning(target)
        answer_after_grounding_system = (
            build_oracle_answer_after_grounding_prompt(message)
            if target.name in ORACLE_FAMILY_MODELS
            else ""
        )
        # Compose the target's system prompt. In orchestrator mode, prepend
        # the planner-specific instructions with a catalog of specialists.
        system_parts = [
            build_harness_prompt(
                state.workspace,
                state.rom_path,
                focus_context,
                include_project_context=not use_lean_llamacpp_prompt(state),
            ),
            build_permission_mode_prompt(getattr(state, "permission_mode", "manual")),
            "" if use_lean_llamacpp_prompt(state) else build_project_memory_prompt(state.workspace),
            build_local_identity_prompt(target),
            build_oracle_natural_chat_prompt(message) if target.name in ORACLE_FAMILY_MODELS else "",
            build_oracle_hidden_routing_prompt(message),
            build_oracle_register_grounding_prompt(message),
            build_tool_use_prompt(
                tools_available,
                target.tool_profile,
                deferred_tools=target.deferred_tools,
                native_tools=target.native_tools,
            ),
            build_tool_bias_prompt(
                message,
                tools_available,
                target.tool_profile,
                deferred_tools=target.deferred_tools,
                native_tools=target.native_tools,
            ),
        ]
        if state.mode == ORCHESTRATOR_MODE:
            system_parts.append(_build_orchestrator_catalog(state, target))
        if tools_available and not use_lean_llamacpp_prompt(state):
            capabilities_prompt = build_harness_capabilities_prompt(effective_bridge)
            if capabilities_prompt:
                system_parts.append(capabilities_prompt)
        oracle_coder_prompt = build_oracle_coder_prompt(target, message, state.models)
        if oracle_coder_prompt:
            system_parts.append(oracle_coder_prompt)
        system_parts.extend(resolve_oracle_profile_system_prompts(message))
        system_parts.append(build_teacher_router_system_prompt(message, target.teacher_router))
        system_parts.append(target.system_prompt)
        system = merge_system_prompts(*system_parts)
        if multi_target:
            state.sink.notify("text", text_params(f"\n\n### {target.name}\n\n", request_id=request_id, span_id=span_id))

        use_thinking = bool(target.thinking_tier)
        assistant_text = ""
        rendered_assistant_text = ""
        assistant_thinking = ""
        assistant_tool_results: list[tuple[str, str]] = []
        target_done = False
        saw_error = False
        chat_input: str | list[dict[str, Any]] = engine_message
        if image_parts:
            chat_input = [{"type": "text", "text": engine_message}, *image_parts]
        try:
            async for event in engine.chat(
                message=chat_input,
                model_id=request_name,
                system=system,
                temperature=target.temperature,
                max_tokens=target.max_tokens,
                use_tools=use_native_tools,
                thinking=use_thinking,
                disable_reasoning_prefill=target.disable_reasoning_prefill,
                keep_tool_round_reasoning=keep_tool_round_reasoning,
                context_budget=target.context_budget,
                max_tool_result=max_tool_result,
                prompt_cache=target.prompt_cache,
                answer_after_first_grounding=bool(answer_after_grounding_system),
                answer_after_grounding_system=answer_after_grounding_system,
                allow_manual_tool_calls=tools_available,
            ):
                if state.is_request_cancelled(request_id):
                    end_status = "cancelled"
                    engine.cancel()
                    break
                if isinstance(event, ThinkingEvent):
                    state.sink.notify("thinking", thinking_params(event.text, request_id=request_id, span_id=span_id))
                    assistant_thinking += event.text
                elif isinstance(event, CompactionEvent):
                    state.sink.notify("context/compacted", context_compacted_params(
                        summary=event.summary,
                        replaced=event.replaced_count,
                        tokens_before=event.tokens_before,
                        tokens_after=event.tokens_after,
                        model=target.name,
                    ))
                    _emit_message(
                        state,
                        role="system",
                        content=(
                            f"Compacted {event.replaced_count} earlier messages "
                            f"({event.tokens_before} → {event.tokens_after} tokens)."
                        ),
                        turn_id=turn_id,
                        request_id=request_id,
                        span_id=span_id,
                        model=target.name,
                    )
                elif isinstance(event, TextEvent):
                    assistant_text += event.text
                    rendered_assistant_text, delta = _assistant_text_delta(
                        assistant_text,
                        rendered_assistant_text,
                        tool_results=assistant_tool_results,
                    )
                    if delta:
                        state.sink.notify("text", text_params(delta, request_id=request_id, span_id=span_id))
                elif isinstance(event, ToolCallEvent):
                    call_id = event.call_id or ""
                    state.track_tool_call_request(call_id, request_id)
                    if call_id:
                        tool_group = f"{span_id}:{call_id}" if span_id else call_id
                        tool_groups_by_call_id[call_id] = tool_group
                    else:
                        tool_group = (
                            f"{span_id}:tool-{len(pending_anon_tool_groups) + 1}"
                            if span_id else f"tool-{len(pending_anon_tool_groups) + 1}"
                        )
                        pending_anon_tool_groups.append(tool_group)
                    if call_id:
                        state.last_tool_call_id = call_id
                    sanitized_assistant_text = _sanitize_assistant_content(
                        assistant_text,
                        tool_results=assistant_tool_results,
                    )
                    if sanitized_assistant_text or assistant_thinking.strip():
                        _emit_message(
                            state,
                            role="assistant",
                            content=sanitized_assistant_text,
                            turn_id=turn_id,
                            thinking=assistant_thinking,
                            request_id=request_id,
                            span_id=span_id,
                            model=target.name,
                        )
                    state.sink.notify("tool_call", tool_call_params(
                        event.name,
                        event.server,
                        event.arguments,
                        call_id=call_id or None,
                        tool_group=tool_group or None,
                        request_id=request_id or None,
                        span_id=span_id or None,
                    ))
                    state.session.append_engine_msg(target.name, {
                        "role": "assistant",
                        "content": sanitized_assistant_text,
                        "thinking": assistant_thinking,
                        "turn_id": turn_id,
                        "request_id": request_id,
                        "span_id": span_id,
                        "tool_calls": [{
                            "name": event.name,
                            "arguments": event.arguments,
                            "server": event.server,
                            "tool_call_id": call_id,
                            "tool_group": tool_group,
                            "request_id": request_id,
                            "span_id": span_id,
                        }],
                    })
                    _emit_message(
                        state,
                        role="tool",
                        content="",
                        turn_id=turn_id,
                        request_id=request_id,
                        span_id=span_id,
                        model=target.name,
                        tool_name=event.name,
                        tool_server=event.server,
                        tool_arguments=event.arguments,
                        tool_group=tool_group,
                    )
                    state.tool_call_count += 1
                    if call_id:
                        tool_started_at[call_id] = loop.time()
                    _persist_state(state, model_name=target.name)
                    assistant_text = ""
                    rendered_assistant_text = ""
                    assistant_thinking = ""
                elif isinstance(event, ToolResultEvent):
                    call_id = event.call_id or ""
                    if call_id:
                        tool_group = tool_groups_by_call_id.pop(
                            call_id,
                            f"{span_id}:{call_id}" if span_id else call_id,
                        )
                    elif pending_anon_tool_groups:
                        tool_group = pending_anon_tool_groups.pop(0)
                    else:
                        tool_group = f"{span_id}:tool-result" if span_id else "tool-result"
                    state.sink.notify("tool_result", tool_result_params(
                        event.name,
                        event.result,
                        server=event.server,
                        call_id=call_id or None,
                        tool_group=tool_group,
                        request_id=request_id or None,
                        span_id=span_id or None,
                    ))
                    state.session.append_engine_msg(target.name, {
                        "role": "tool",
                        "name": event.name,
                        "server": event.server,
                        "content": summarize_tool_result_for_history(
                            event.name,
                            event.result,
                            max_chars=max_tool_result,
                        ),
                        "turn_id": turn_id,
                        "tool_call_id": call_id,
                        "tool_group": tool_group,
                        "request_id": request_id,
                        "span_id": span_id,
                    })
                    elapsed_ms: int | None = None
                    if call_id:
                        started = tool_started_at.pop(call_id, None)
                        if started is not None:
                            elapsed_ms = int((loop.time() - started) * 1000)
                            request_tool_ms += elapsed_ms
                            state.tool_latency_ms_total += elapsed_ms
                            state.tool_latency_samples += 1
                        state.clear_tool_call_request(call_id)
                    _emit_message(
                        state,
                        role="tool",
                        content=event.result,
                        turn_id=turn_id,
                        request_id=request_id,
                        span_id=span_id,
                        model=target.name,
                        tool_name=event.name,
                        tool_server=event.server,
                        tool_group=tool_group,
                        duration_ms=elapsed_ms,
                    )
                    assistant_tool_results.append((event.name, event.result))
                elif isinstance(event, ErrorEvent):
                    saw_error = True
                    state.sink.notify("error", error_params(event.message, request_id=request_id, span_id=span_id))
                elif isinstance(event, DoneEvent):
                    state.prompt_tokens += event.prompt_tokens
                    state.completion_tokens += event.completion_tokens
                    usage_meter = getattr(state, "usage", None)
                    if usage_meter is not None:
                        usage_meter.record(
                            target.name,
                            event.prompt_tokens,
                            event.completion_tokens,
                            input_usd_per_mtok=target.input_usd_per_mtok,
                            output_usd_per_mtok=target.output_usd_per_mtok,
                        )
                    state.cache_creation_tokens += event.cache_creation_tokens
                    state.cache_read_tokens += event.cache_read_tokens
                    prompt_tokens += event.prompt_tokens
                    completion_tokens += event.completion_tokens
                    cache_creation_tokens += event.cache_creation_tokens
                    cache_read_tokens += event.cache_read_tokens
                    if not event.ok and event.stop_reason != "cancelled":
                        stop_reason = event.stop_reason
                    if event.rounds:
                        turn_rounds.extend(event.rounds)
                    if event.recovered_from_length:
                        recovered_from_length = True
                    _persist_state(state, model_name=target.name)
                    target_done = True
                    break
        finally:
            state.unbind_request_engine(request_id, engine)

        # Record final assistant response to session
        sanitized_assistant_text = _sanitize_assistant_content(
            assistant_text,
            tool_results=assistant_tool_results,
        )
        if sanitized_assistant_text or assistant_thinking.strip():
            state.session.append_engine_msg(target.name, {
                "role": "assistant",
                "content": sanitized_assistant_text,
                "thinking": assistant_thinking,
                "turn_id": turn_id,
                "request_id": request_id,
                "span_id": span_id,
            })
            _emit_message(
                state,
                role="assistant",
                content=sanitized_assistant_text,
                turn_id=turn_id,
                thinking=assistant_thinking,
                request_id=request_id,
                span_id=span_id,
                model=target.name,
            )

        state.model_retry_count += max(0, int(getattr(engine, "provider_retry_count", 0)) - retry_count_start)
        state.model_retry_backoff_ms += max(0, int(getattr(engine, "provider_retry_backoff_ms", 0)) - retry_backoff_start)
        state.model_error_count += max(0, int(getattr(engine, "provider_error_count", 0)) - provider_errors_start)
        state.tool_timeout_count += max(0, int(getattr(engine, "tool_timeout_count", 0)) - tool_timeout_start)

        if saw_error and end_status != "cancelled":
            end_status = "error"
        if state.is_request_cancelled(request_id):
            end_status = "cancelled"
            break
        if not target_done:
            if end_status == "success":
                end_status = "error"
            break

    state.sink.notify("done", done_params(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=prompt_tokens + completion_tokens,
        cache_creation_tokens=cache_creation_tokens,
        cache_read_tokens=cache_read_tokens,
        request_id=request_id or None,
        end_status=end_status,
        stop_reason=stop_reason or None,
        rounds=turn_rounds or None,
        recovered_from_length=True if recovered_from_length else None,
    ))

    if req_id is not None:
        state.sink.respond(req_id, result={"ok": True})
    return end_status, request_tool_ms


async def run_chat_request(
    state: ServeState,
    req_id: int | None,
    params: dict,
    *,
    request_id: str = "",
) -> tuple[str, int]:
    try:
        return await handle_chat(state, req_id, params, request_id=request_id)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        state.sink.notify("error", error_params(str(exc), request_id=request_id or None))
        if req_id is not None:
            state.sink.respond(req_id, error=str(exc))
        state.sink.notify("done", done_params(
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            request_id=request_id or None,
            end_status="error",
        ))
        return "error", 0


class RequestLifecycle:
    """Tracks request queue/runtime timings and final accounting."""

    def __init__(self, state: ServeState, request_id: str):
        self.state = state
        self.request_id = request_id
        self.loop = asyncio.get_running_loop()
        self.lifecycle_started = self.loop.time()
        self.queued_started = self.lifecycle_started
        self.model_started = self.lifecycle_started
        self.queued_ms = 0
        self.model_ms = 0
        self.tool_ms = 0
        self.end_status = "error"
        self.routing: list[dict[str, object]] | None = None
        self._reserved = False
        self._entered = False

    async def reserve(self) -> tuple[bool, str]:
        self.state.request_count += 1
        self.state.last_request_id = self.request_id
        self._reserved, rejection = await self.state.reserve_model_budget()
        if not self._reserved:
            self.end_status = "rejected"
            return False, rejection
        return True, ""

    async def acquire(self) -> bool:
        acquired = await self.state.acquire_model_budget(request_id=self.request_id)
        if not acquired:
            self.end_status = "cancelled"
            return False
        self._entered = True
        self.queued_ms = int((self.loop.time() - self.queued_started) * 1000)
        self.model_started = self.loop.time()
        return True

    def complete_run(self, end_status: str, tool_ms: int) -> None:
        self.end_status = end_status
        self.tool_ms = max(0, int(tool_ms))
        running_ms = int((self.loop.time() - self.model_started) * 1000)
        self.model_ms = max(0, running_ms - self.tool_ms)

    async def finalize(self) -> None:
        if self._reserved:
            if self._entered:
                await self.state.release_model_budget()
            else:
                await self.state.rollback_model_budget()
        total_ms = int((self.loop.time() - self.lifecycle_started) * 1000)
        if self.end_status == "success":
            self.state.request_success_count += 1
        elif self.end_status == "cancelled":
            self.state.request_cancel_count += 1
        elif self.end_status == "rejected":
            self.state.request_reject_count += 1
        else:
            self.state.request_error_count += 1
        self.state.record_request_metrics(
            end_status=self.end_status,
            queued_ms=self.queued_ms,
            model_ms=self.model_ms,
            tool_ms=self.tool_ms,
            total_ms=total_ms,
        )
        if self.routing is None:
            self.routing = self.state.request_routing_decisions.get(self.request_id)
        _emit_request_telemetry(
            self.state,
            request_id=self.request_id,
            end_status=self.end_status,
            queued_ms=self.queued_ms,
            model_ms=self.model_ms,
            tool_ms=self.tool_ms,
            total_ms=total_ms,
            routing=self.routing,
        )
        self.state.clear_request_runtime_refs(self.request_id)
        _persist_state(self.state)


async def run_budgeted_chat_request(
    state: ServeState,
    params: dict,
    *,
    request_id: str,
    req_id: int | None = None,
) -> None:
    """Run a chat request under global execution budget limits."""
    lifecycle = RequestLifecycle(state, request_id)
    reserved, rejection = await lifecycle.reserve()
    if not reserved:
        if req_id is not None:
            state.sink.respond(req_id, error=f"[{request_id}] {rejection}")
        else:
            state.sink.notify("error", error_params(rejection, request_id=request_id))
        await lifecycle.finalize()
        return

    try:
        acquired = await lifecycle.acquire()
        if not acquired:
            state.sink.notify("done", done_params(
                prompt_tokens=0,
                completion_tokens=0,
                total_tokens=0,
                request_id=request_id or None,
                end_status=lifecycle.end_status,
            ))
            return
        end_status, tool_ms = await run_chat_request(state, req_id, params, request_id=request_id)
        lifecycle.complete_run(end_status, tool_ms)
    finally:
        await lifecycle.finalize()
