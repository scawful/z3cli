"""Chat engine: orchestrates streaming completions and tool-calling loops.

Provider-agnostic: delegates wire-format details to a Provider instance
while owning the tool-call → execute → re-query loop, thinking-block
parsing, cancellation, and history management.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, AsyncGenerator

import httpx

from core.compaction import (
    ConversationCompactor,
    estimate_message_tokens,
    estimate_messages_tokens,
    estimate_tokens,
)
from core.provider import (
    CompletionRequest, CompletionChunk, LocalProvider, Provider, ProviderError,
    create_provider,
)
from core.tool_bridge import (
    _DRY_RUN_KEY,
    _WRITE_ARG_KEYS,
    ToolBridge,
    _arg_key,
    _is_write_tool,
)


# ---------------------------------------------------------------------------
# Events yielded by the chat generator
# ---------------------------------------------------------------------------

@dataclass
class TextEvent:
    """A chunk of streaming text content."""
    text: str

@dataclass
class ThinkingEvent:
    """A chunk of model thinking/reasoning content."""
    text: str

@dataclass
class ToolCallEvent:
    """The model is invoking a tool."""
    name: str
    arguments: str
    server: str = ""
    call_id: str = ""

@dataclass
class ToolResultEvent:
    """Result returned from a tool call."""
    name: str
    result: str
    server: str = ""
    call_id: str = ""

@dataclass
class ErrorEvent:
    """Something went wrong."""
    message: str

@dataclass
class DoneEvent:
    """Response complete.

    ``stop_reason`` is ``complete`` only for a clean turn. Other values:
    ``cancelled``, ``denied`` (a tool call was refused), ``length``
    (provider truncated the answer), ``recovered_length`` (tools-off
    wrap-up answered after a grounded ``length`` cutoff), ``empty`` (no
    visible answer), and ``max_rounds``.
    """
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cache_creation_tokens: int = 0
    cache_read_tokens: int = 0
    stop_reason: str = "complete"
    denied_tool_calls: int = 0
    rounds: list[dict[str, Any]] = field(default_factory=list)
    recovered_from_length: bool = False

    @property
    def ok(self) -> bool:
        return self.stop_reason == "complete"

@dataclass
class CompactionEvent:
    """History was compacted to fit the context budget."""
    summary: str
    replaced_count: int
    tokens_before: int
    tokens_after: int


ChatEvent = (
    TextEvent | ThinkingEvent | ToolCallEvent | ToolResultEvent
    | ErrorEvent | DoneEvent | CompactionEvent
)


@dataclass
class _ChatState:
    """Accumulator threaded through chat() helpers.

    * Token counters accrue across tool-calling rounds.
    * ``cancelled`` is set when the user aborts or the provider stream
      terminated while the cancel event was set.
    * ``done`` is set when a helper has yielded the terminal DoneEvent
      (or ErrorEvent+return) so the orchestrator should not continue.
    """

    total_prompt_tokens: int = 0
    total_completion_tokens: int = 0
    total_cache_creation: int = 0
    elided_tool_results: int = 0
    context_forced_answer: bool = False
    total_cache_read: int = 0
    cancelled: bool = False
    done: bool = False
    last_tool_round_grounded: bool = False
    grounded_tool_results: int = 0
    executed_tool_calls: int = 0
    answer_round_retried: bool = False
    length_recovery_attempted: bool = False
    recovered_from_length: bool = False
    stop_reason: str = ""
    halt: bool = False
    denied_tool_calls: int = 0
    denied_signatures: set[tuple[str, str]] = field(default_factory=set)
    seen_readonly_tool_calls: dict[tuple[str, str], int] = field(default_factory=dict)
    full_skill_list_loaded: bool = False
    redundant_skill_list_blocks: int = 0
    force_answer_next_round: bool = False
    forced_answer_round: bool = False
    round_stats: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class _RoundOutput:
    """Per-round results populated by :meth:`ChatEngine._stream_round`."""

    content: str = ""
    thinking_content: str = ""
    tool_calls: list[dict] = field(default_factory=list)
    finish_reason: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cache_creation_tokens: int = 0
    cache_read_tokens: int = 0


# ---------------------------------------------------------------------------
# Thinking block parser (for local models that use XML <think> blocks)
# ---------------------------------------------------------------------------

def _assistant_message(content: str | None, reasoning: str = "") -> dict:
    message: dict = {"role": "assistant", "content": content}
    if reasoning:
        message["reasoning_content"] = reasoning
    return message


def _classify_reasoning_stream(buffered: str) -> str | None:
    """Decide how a round's ``reasoning_content`` stream is shaped.

    Some LM Studio builds route the whole completion, ``<think>`` tags and the
    answer included, through ``reasoning_content`` ("tagged"); LM Studio and
    llama-server otherwise send only the untagged reasoning ("separate"), which
    must never reach visible text or tool-call parsing. ``None`` = undecided yet.
    """
    head = buffered.lstrip()
    if not head:
        return None
    if head.startswith(_ThinkingParser._OPEN):
        return "tagged"
    if _ThinkingParser._OPEN.startswith(head):
        return None
    return "separate"


class _ThinkingParser:
    """State machine that splits streaming content into thinking vs text.

    Handles ``<think>...</think>`` blocks that may arrive split across
    multiple SSE chunks.
    """

    _OPEN = "<think>"
    _CLOSE = "</think>"

    def __init__(self) -> None:
        self._in_thinking = False
        self._pending = ""  # buffered chars when a partial tag might be forming

    def feed(self, chunk: str) -> list[TextEvent | ThinkingEvent]:
        """Feed a content chunk and return events to yield."""
        events: list[TextEvent | ThinkingEvent] = []
        self._pending += chunk

        while self._pending:
            tag = self._CLOSE if self._in_thinking else self._OPEN

            idx = self._pending.find(tag)
            if idx >= 0:
                # Emit everything before the tag
                before = self._pending[:idx]
                if before:
                    events.append(
                        ThinkingEvent(before) if self._in_thinking else TextEvent(before)
                    )
                self._pending = self._pending[idx + len(tag) :]
                self._in_thinking = not self._in_thinking
                continue

            # Check if the end of _pending could be the start of a tag
            # (partial match). Buffer it for the next feed().
            partial_len = self._partial_match(self._pending, tag)
            if partial_len > 0:
                safe = self._pending[: -partial_len]
                if safe:
                    events.append(
                        ThinkingEvent(safe) if self._in_thinking else TextEvent(safe)
                    )
                self._pending = self._pending[-partial_len:]
                break  # wait for more data
            else:
                # No partial match — flush everything
                events.append(
                    ThinkingEvent(self._pending) if self._in_thinking else TextEvent(self._pending)
                )
                self._pending = ""

        return events

    def flush(self) -> list[TextEvent | ThinkingEvent]:
        """Flush any remaining buffered content."""
        events: list[TextEvent | ThinkingEvent] = []
        if self._pending:
            events.append(
                ThinkingEvent(self._pending) if self._in_thinking else TextEvent(self._pending)
            )
            self._pending = ""
        return events

    @staticmethod
    def _partial_match(text: str, tag: str) -> int:
        """Return the length of the longest suffix of *text* that is a prefix of *tag*."""
        for length in range(min(len(text), len(tag) - 1), 0, -1):
            if text[-length:] == tag[:length]:
                return length
        return 0


# In-turn context guard. Pre-prompt compaction keeps the current turn
# verbatim, so a long tool loop can outgrow the server's context window
# (llama.cpp answers 400 exceed_context_size_error and the turn is lost).
_TURN_CONTEXT_TARGET_RATIO = 0.85
_TURN_CONTEXT_KEEP_RECENT_TOOL_RESULTS = 4
_CONTEXT_FULL_ANSWER_PROMPT = (
    "The context window is nearly full. Do not call more tools. Answer now from the "
    "evidence already gathered, and list what you could not check."
)


def _turn_context_limit(
    context_budget: int, max_tokens: int, tools_schema_tokens: int = 0, *, scale: float = 1.0,
) -> int:
    """Prompt target for one round in *estimated* tokens, leaving room for the reply.

    ``scale`` is real prompt tokens per estimated token (>= 1), so a denser
    tokenizer shrinks the limit the estimate is compared against.
    """
    if context_budget <= 0:
        return 0
    room = context_budget - max(0, max_tokens) - max(0, tools_schema_tokens)
    return max(0, int(room * _TURN_CONTEXT_TARGET_RATIO / max(1.0, scale)))


def _fit_turn_to_context(
    messages: list[dict],
    *,
    turn_start: int,
    limit: int,
    keep_recent: int = _TURN_CONTEXT_KEEP_RECENT_TOOL_RESULTS,
) -> tuple[int, int]:
    """Shorten the oldest tool results of the current turn until under ``limit``.

    Returns ``(elided_count, estimated_tokens_after)``. The newest ``keep_recent``
    tool results stay whole; an elided result keeps its first line so the model
    still knows what the call returned and can re-run it if needed.
    """
    total = sum(estimate_message_tokens(m) for m in messages)
    if limit <= 0 or total <= limit:
        return 0, total
    tool_indexes = [
        idx for idx in range(max(0, turn_start), len(messages))
        if messages[idx].get("role") == "tool"
        and isinstance(messages[idx].get("content"), str)
        and not messages[idx]["content"].startswith("[elided")
    ]
    candidates = tool_indexes[:-keep_recent] if keep_recent > 0 else tool_indexes
    elided = 0
    for idx in candidates:
        if total <= limit:
            break
        msg = messages[idx]
        content = msg["content"]
        first = next((ln.strip() for ln in content.splitlines() if ln.strip()), "")
        if len(first) > 200:
            first = first[:197] + "..."
        replacement = (
            f"[elided to fit context: {first} ({len(content)} chars). "
            "Re-run the call if you still need the full result.]"
        )
        if len(replacement) >= len(content):
            continue
        before = estimate_message_tokens(msg)
        messages[idx] = {**msg, "content": replacement}
        total += estimate_message_tokens(messages[idx]) - before
        elided += 1
    return elided, total


_ANSWER_ROUND_PROSE_RETRY_PROMPT = (
    "Tool calls are closed for this turn. Do not emit <tool_call> or any other "
    "tool syntax. Answer the user's question now in plain prose using only the "
    "tool evidence already in this conversation. If the evidence is "
    "insufficient, say exactly what is missing instead of calling a tool."
)

_THINK_RE = re.compile(r"<think>.*?</think>\s*", re.DOTALL)
_TOOL_CALL_BLOCK_RE = re.compile(
    r"<tool_call>\s*(.*?)\s*</tool_call>", re.DOTALL,
)
_UNCLOSED_TOOL_CALL_BLOCK_RE = re.compile(
    r"<tool_call>\s*(.*?)(?:</result>\s*)?$", re.DOTALL,
)
_SHORTHAND_TOOL_CALL_RE = re.compile(
    r"^\s*([A-Za-z_][A-Za-z0-9_-]*)\s*(\(\s*\{.*\}\s*\)|\{.*\})\s*$",
    re.DOTALL,
)
_BARE_TOOL_CALL_RE = re.compile(
    r"^\s*([A-Za-z_][A-Za-z0-9_-]*)\s*\(\s*([^(){}\n]{1,512}?)\s*\)"
    r"\s*(?:$|[\.:;\n]|reported\b|returned\b|->|=>)",
    re.DOTALL,
)
_PROVIDER_STATUS_RE = re.compile(r"\b(?:API|Anthropic API)\s+(\d{3})\b")
_GROUNDING_TOOL_NAMES = {
    "register_doc",
    "label_lookup",
    "grep_disasm",
    "disasm_at",
    "rom_read",
    "cpu_state",
    "workspace_read",
    "workspace_search",
}
_GROUNDING_HEX_ADDRESS_RE = re.compile(r"(?:\$[0-9A-Fa-f]{2,6}|0x[0-9A-Fa-f]{2,6})")
_GROUNDING_QUERY_VALUE_RE = r"(?P<value>\$[0-9A-Fa-f]{2,6}|0x[0-9A-Fa-f]{2,6}|[A-Za-z_][A-Za-z0-9_]*)"
_GROUNDING_QUERY_STOPWORDS = {
    "address",
    "answer",
    "before",
    "bytes",
    "call",
    "claim",
    "disassembly",
    "discussing",
    "first",
    "for",
    "instructions",
    "making",
    "read",
    "search",
    "state",
    "summarize",
    "symbol",
    "the",
    "then",
    "tool",
    "use",
    "writers",
}
_UNQUOTED_JSON_KEY_RE = re.compile(r'([{\s,])([A-Za-z_][A-Za-z0-9_-]*)\s*:')
_TRAILING_JSON_COMMA_RE = re.compile(r",\s*([}\]])")
_TOOL_NAME_FALLBACK_RE = re.compile(
    r'"(?:name|tool_name)"\s*:\s*"(?:(?:name|tool_name)"\s*:\s*)?'
    r'"?([A-Za-z_][A-Za-z0-9_-]*)"?'
)
_FUNCTION_STYLE_TOOL_RE = re.compile(
    r"<function=([A-Za-z_][A-Za-z0-9_-]*)>(.*)",
    re.DOTALL,
)
_XML_ARG_RE = re.compile(
    r"<([A-Za-z_][A-Za-z0-9_-]*)>\s*([^<]+?)\s*</\1>",
    re.DOTALL,
)
_XML_ATTR_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_-]*)\s*=\s*\"([^\"]+)\"")
_XML_PARAMETER_VALUE_RE = re.compile(
    r"<parameter=([A-Za-z_][A-Za-z0-9_-]*)>\s*([^<]+)",
    re.DOTALL,
)
_XML_GENERIC_JSON_ARG_RE = re.compile(
    r"<(?:arg|arg_value|args|arguments|parameters)>\s*(\{.*?\})\s*(?:</(?:arg|arg_value|args|arguments|parameters)>|/?>)",
    re.DOTALL,
)
_XML_GENERIC_KV_ARG_RE = re.compile(
    r"<(?:arg_key|arg|arg_value)>\s*([^<]+?)\s*</(?:arg_key|arg|arg_value)>",
    re.DOTALL,
)
_XML_ADDRESS_VALUE_RE = re.compile(r"<address>\s*([^<>\s]+)\s*>?", re.DOTALL)
_XML_ADDRESS_ATTR_RE = re.compile(r"<address\s*=\s*\"([^\"]+)\"", re.DOTALL)


def _strip_think_blocks(text: str) -> str:
    """Remove ``<think>...</think>`` blocks from text for history storage."""
    return _THINK_RE.sub("", text).lstrip()


def _strip_think_for_tool_parsing(text: str) -> str:
    """Drop closed and trailing unclosed ``<think>`` blocks.

    Tool calls the model only deliberated about must not execute.
    """
    stripped = _THINK_RE.sub("", text)
    open_idx = stripped.find("<think>")
    if open_idx != -1:
        stripped = stripped[:open_idx]
    return stripped


def _repair_tool_call_jsonish(raw: str) -> str:
    """Apply small, local-model-specific repairs to XML tool-call JSON."""
    repaired = raw.strip()
    # Common Qwen slip: {"name": "tool_name":"rom_read", ...}
    repaired = re.sub(
        r'("name"\s*:\s*)"tool_name"\s*:\s*',
        r"\1",
        repaired,
    )
    # Common Qwen slips: {"name":"rom_read" args={...}} or args={...}.
    repaired = re.sub(
        r'(?<=[}\]"\d])\s+("(?:args|arguments)"\s*:)',
        r", \1",
        repaired,
    )
    repaired = re.sub(r'(?<=[}\]"\d])\s+(?:args|arguments)\s*=', r', "arguments": ', repaired)
    repaired = re.sub(r'([,{]\s*)(?:args|arguments)\s*=', r'\1"arguments": ', repaired)
    # Another Qwen slip escapes structural quotes inside the arguments object,
    # e.g. {"arguments":{"address\":\"$7E0800\",\"size\":8}}.
    repaired = repaired.replace(r"\"", '"')
    # Small relaxation for bare keys (`{ path: "..." }`) and `key=value`.
    repaired = re.sub(r'([{\s,])([A-Za-z_][A-Za-z0-9_-]*)\s*=', r'\1"\2":', repaired)
    repaired = _UNQUOTED_JSON_KEY_RE.sub(r'\1"\2":', repaired)
    repaired = _TRAILING_JSON_COMMA_RE.sub(r"\1", repaired)
    return repaired


def _append_missing_jsonish_closers(raw: str) -> str:
    """Append missing object/array closers for truncated tool-call JSON-ish.

    Local 9B lanes often emit a valid-looking object but drop the final
    closing brace after an ``arguments={...}`` block. Keep this intentionally
    small: only append closers when the delimiter stack is otherwise balanced
    and we are not inside a string.
    """
    text = raw.strip()
    if not text:
        return text
    stack: list[str] = []
    in_string = False
    escape = False
    for ch in text:
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch in "{[":
            stack.append(ch)
        elif ch in "}]":
            if not stack:
                return text
            opener = stack.pop()
            if (opener, ch) not in {("{", "}"), ("[", "]")}:
                return text
    if in_string or not stack:
        return text
    closers = "".join("}" if opener == "{" else "]" for opener in reversed(stack))
    return text + closers


def _json_object_prefix(raw: str) -> dict | None:
    """Decode the first JSON object from *raw*, ignoring extra trailing text."""
    decoder = json.JSONDecoder()
    try:
        parsed, _ = decoder.raw_decode(raw.strip())
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _loads_jsonish_object(raw: str) -> dict:
    candidates: list[str] = []
    for base in [raw, _repair_tool_call_jsonish(raw)]:
        for candidate in [base, _append_missing_jsonish_closers(base)]:
            if candidate not in candidates:
                candidates.append(candidate)
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            parsed = _json_object_prefix(candidate)
        if isinstance(parsed, dict):
            return parsed
    raise json.JSONDecodeError("invalid JSON-ish object", raw, 0)


def _coerce_arguments_object(value: object) -> dict[str, object]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = _loads_jsonish_object(value)
        except json.JSONDecodeError:
            return {"value": value.strip()}
        return parsed
    return {}


def _normalise_tool_arguments_object(arguments: dict[str, object]) -> dict[str, object]:
    normalised = dict(arguments)
    for key in ("arg", "args", "argos", "arguments", "parameters", "input"):
        value = normalised.pop(key, None)
        if value in (None, ""):
            continue
        if isinstance(value, dict):
            normalised.update(value)
            continue
        if isinstance(value, str):
            text = value.strip()
            if not text:
                continue
            try:
                parsed = _loads_jsonish_object(text)
            except json.JSONDecodeError:
                normalised.setdefault("value", text)
            else:
                normalised.update(parsed)
    return normalised


def _normalise_tool_call_object(parsed: dict, raw: str) -> dict:
    name = _first_present(parsed, "name", "tool_name", "tool", "function")
    args = _first_present(parsed, "arguments", "args", "parameters", "input")
    arguments = _coerce_arguments_object(args)

    inline_args = {
        key: value
        for key, value in parsed.items()
        if key
        not in {
            "id",
            "name",
            "tool_name",
            "tool",
            "function",
            "type",
            "arguments",
            "args",
            "parameters",
            "input",
        }
    }
    arguments.update(inline_args)
    arguments.update(_parse_xmlish_tool_arguments(raw))
    arguments = _normalise_tool_arguments_object(arguments)

    out = dict(parsed)
    if name:
        out["name"] = name
    if arguments:
        out["arguments"] = arguments
    elif "arguments" not in out:
        out["arguments"] = {}
    return out


def _first_present(mapping: dict, *keys: str) -> object:
    for key in keys:
        value = mapping.get(key)
        if value not in (None, ""):
            return value
    return ""


def _loads_tool_call_json(raw: str) -> dict:
    try:
        parsed = _loads_jsonish_object(raw)
    except json.JSONDecodeError:
            parsed = None
    if isinstance(parsed, dict):
        return _normalise_tool_call_object(parsed, raw)

    # Last-resort salvage: if the model clearly named a tool but mangled the
    # arguments, execute the tool with `{}` rather than leaving the XML block
    # as final prose. This is especially helpful for no-argument tools such as
    # `cpu_state`.
    match = _TOOL_NAME_FALLBACK_RE.search(raw)
    if match is not None:
        return {"name": match.group(1), "arguments": {}}
    return {}


def _normalise_function_style_key(key: str) -> str:
    return {
        "instructions": "count",
        "instruction_count": "count",
        "lines": "count",
        "bytes": "length",
        "byte_count": "length",
    }.get(key, key)


def _parse_xmlish_tool_arguments(body: str) -> dict[str, object]:
    args: dict[str, object] = {}

    def merge_jsonish(value: str) -> bool:
        try:
            parsed = _loads_jsonish_object(value.strip())
        except json.JSONDecodeError:
            return False
        args.update(parsed)
        return True

    address_attr = _XML_ADDRESS_ATTR_RE.search(body)
    if address_attr is not None:
        args["address"] = address_attr.group(1).strip()
    address_value = _XML_ADDRESS_VALUE_RE.search(body)
    if address_value is not None:
        args.setdefault("address", address_value.group(1).strip())

    for value in _XML_GENERIC_JSON_ARG_RE.findall(body):
        merge_jsonish(value)
    for value in _XML_GENERIC_KV_ARG_RE.findall(body):
        text = value.strip()
        if not text:
            continue
        if merge_jsonish(text):
            continue
        for key, attr_value in _XML_ATTR_RE.findall(text):
            args[_normalise_function_style_key(key)] = attr_value.strip()

    for key, value in _XML_ATTR_RE.findall(body):
        normalised_key = _normalise_function_style_key(key)
        if normalised_key in {"name", "tool", "tool_name", "function"}:
            continue
        args[normalised_key] = value.strip()
    for key, value in _XML_PARAMETER_VALUE_RE.findall(body):
        normalised_key = _normalise_function_style_key(key)
        args[normalised_key] = value.strip()
    for key, value in _XML_ARG_RE.findall(body):
        normalised_key = _normalise_function_style_key(key)
        if normalised_key in {"arg", "arg_value", "arg_key", "args", "arguments", "parameters"}:
            continue
        args[normalised_key] = value.strip()

    return args


def _parse_function_style_tool_call(raw: str) -> dict:
    match = _FUNCTION_STYLE_TOOL_RE.search(raw.strip())
    if match is None:
        return {}
    name = match.group(1).strip()
    args = _normalise_tool_arguments_object(_parse_xmlish_tool_arguments(match.group(2)))
    return {"name": name, "arguments": args}


def _default_bare_argument_key(tool_name: str) -> str:
    return {
        "workspace_read": "path",
        "workspace_search": "pattern",
        "label_lookup": "query",
        "grep_disasm": "query",
        "register_doc": "query",
        "rom_read": "address",
        "disasm_at": "address",
    }.get(tool_name, "query")


def _parse_bare_tool_call(text: str) -> dict:
    match = _BARE_TOOL_CALL_RE.match(text.strip())
    if match is None:
        return {}
    name = match.group(1).strip()
    if name not in _GROUNDING_TOOL_NAMES:
        return {}
    body = match.group(2).strip()
    if not body:
        return {}
    try:
        args = _loads_jsonish_object("{" + body + "}")
    except json.JSONDecodeError:
        parts = [part.strip() for part in body.split(",") if part.strip()]
        args = {_default_bare_argument_key(name): parts[0]} if parts else {}
        if len(parts) > 1:
            if name == "rom_read":
                args["length"] = parts[1]
            elif name == "disasm_at":
                args["count"] = parts[1]
    return {"name": name, "arguments": args}


def _latest_user_prompt(messages: list[dict]) -> str:
    for message in reversed(messages):
        if message.get("role") != "user":
            continue
        content = message.get("content", "")
        if isinstance(content, str):
            return content
        return str(content or "")
    return ""


def _argument_value_present(args: dict, keys: tuple[str, ...]) -> bool:
    for key in keys:
        value = args.get(key)
        if str(value or "").strip():
            return True
    return False


def _argument_address_present(args: dict) -> bool:
    for key in ("address", "addr"):
        value = str(args.get(key) or "").strip()
        if value:
            return True
    value = str(args.get("value") or "").strip()
    if not value:
        return False
    if _GROUNDING_HEX_ADDRESS_RE.search(value):
        return True
    return bool(re.fullmatch(r"[0-9A-Fa-f]{4,6}", value))


def _first_prompt_hex_address(prompt: str) -> str:
    match = _GROUNDING_HEX_ADDRESS_RE.search(prompt)
    return str(match.group(0) or "") if match else ""


def _valid_prompt_query_candidate(value: str) -> bool:
    candidate = str(value or "").strip().strip("`'\".,:;!?)]}")
    if not candidate:
        return False
    lowered = candidate.lower()
    if lowered in _GROUNDING_TOOL_NAMES or lowered in _GROUNDING_QUERY_STOPWORDS:
        return False
    return True


def _extract_prompt_query_for_tool(prompt: str, tool_name: str) -> str:
    text = str(prompt or "")
    if not text.strip():
        return ""

    connector_patterns = (
        r"to\s+search\s+for",
        r"search\s+for",
        r"look\s+up",
        r"lookup",
        r"for",
        r"on",
        r"at",
    )
    for connector in connector_patterns:
        pattern = rf"\b{re.escape(tool_name)}\b[^\n]{{0,120}}?\b{connector}\b\s+{_GROUNDING_QUERY_VALUE_RE}"
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            candidate = str(match.group("value") or "").strip()
            if _valid_prompt_query_candidate(candidate):
                return candidate

    address = _first_prompt_hex_address(text)
    if address:
        return address

    for candidate in re.findall(r"\b[A-Za-z_][A-Za-z0-9_]*\b", text):
        value = str(candidate or "").strip()
        if "_" not in value and not (len(value) >= 3 and value.upper() == value):
            continue
        if _valid_prompt_query_candidate(value):
            return value
    return ""


def _extract_prompt_count(prompt: str, unit: str) -> int | None:
    pattern = rf"\b(\d{{1,3}})\s+{re.escape(unit)}s?\b"
    match = re.search(pattern, str(prompt or ""), re.IGNORECASE)
    if not match:
        return None
    try:
        return int(str(match.group(1)))
    except ValueError:
        return None


def _repair_grounding_tool_call_arguments(tool_name: str, arguments: str, prompt: str) -> str:
    """Fill obvious missing grounding-tool args from the user's explicit request.

    Some local models correctly choose the requested compact Oracle tool but
    occasionally emit `{}` for the arguments. When the prompt itself contains a
    single explicit symbol/address/count, recover those values before the tool
    event is recorded or executed.
    """
    name = str(tool_name or "").strip()
    if name not in _GROUNDING_TOOL_NAMES:
        return arguments
    try:
        parsed = json.loads(arguments or "{}")
    except (json.JSONDecodeError, TypeError):
        return arguments
    if not isinstance(parsed, dict):
        return arguments
    args = dict(parsed)

    if name in {"label_lookup", "grep_disasm", "register_doc"}:
        if not _argument_value_present(args, ("query", "symbol", "target", "address", "pattern", "value")):
            query = _extract_prompt_query_for_tool(prompt, name)
            if query:
                args["query"] = query
    elif name == "rom_read":
        if not _argument_address_present(args):
            address = _first_prompt_hex_address(prompt)
            if address:
                args["address"] = address
        if not _argument_value_present(args, ("length", "bytes", "byte_count", "size", "count")):
            byte_count = _extract_prompt_count(prompt, "byte")
            if byte_count is not None:
                args["length"] = byte_count
    elif name == "disasm_at":
        if not _argument_address_present(args):
            address = _first_prompt_hex_address(prompt)
            if address:
                args["address"] = address
        if not _argument_value_present(args, ("count", "instructions", "instruction_count", "lines", "size", "length")):
            instruction_count = _extract_prompt_count(prompt, "instruction")
            if instruction_count is not None:
                args["count"] = instruction_count
    elif name == "workspace_read":
        if not _argument_value_present(args, ("path", "file", "filepath", "file_path", "value")):
            match = re.search(r"\b(?:workspace_read|open|read)\b[^\n]{0,80}?\b([A-Za-z0-9_./\\-]+\.[A-Za-z0-9_]+)\b", prompt, re.IGNORECASE)
            if match:
                args["path"] = str(match.group(1) or "")

    if args == parsed:
        return arguments
    return json.dumps(args, separators=(",", ":"))


def _repair_tool_call_arguments_from_prompt(tc: dict, prompt: str) -> dict:
    repaired = dict(tc)
    arguments = repaired.get("arguments")
    if not isinstance(arguments, str):
        return repaired
    repaired["arguments"] = _repair_grounding_tool_call_arguments(
        str(repaired.get("name", "") or ""),
        arguments,
        prompt,
    )
    return repaired


def _content_has_plain_answer(text: str) -> bool:
    without_tool_blocks = _TOOL_CALL_BLOCK_RE.sub("", str(text or ""))
    without_tool_blocks = _UNCLOSED_TOOL_CALL_BLOCK_RE.sub("", without_tool_blocks)
    return bool(without_tool_blocks.strip())


def _grounded_fallback_answer_from_history(prompt: str, messages: list[dict]) -> str:
    """Return a deterministic answer for narrow file/registry lookups.

    This is only used after a grounding tool has already run and a local model
    emits an empty/tool-call-only follow-up despite tools being disabled for the
    answer round.
    """
    prompt_text = str(prompt or "")
    if "model id" not in prompt_text.lower():
        return ""

    target_match = re.search(
        r"\b(?:belongs\s+to|for)\s+`?([A-Za-z0-9_.:-]+)`?",
        prompt_text,
        re.IGNORECASE,
    )
    if not target_match:
        return ""
    target = str(target_match.group(1) or "").strip().strip("`'\".,:;!?)]}")
    if not target:
        return ""

    tool_content = ""
    for message in reversed(messages):
        if message.get("role") != "tool":
            continue
        content = message.get("content", "")
        tool_content = content if isinstance(content, str) else str(content or "")
        if tool_content.strip():
            break
    if not tool_content:
        return ""

    entry_match = re.search(
        rf"name\s*=\s*\"{re.escape(target)}\"(?P<body>.*?)(?:\n\s*(?:\d+\s*\|\s*)?\[\[models\]\]|\Z)",
        tool_content,
        re.DOTALL,
    )
    if not entry_match:
        return ""
    model_match = re.search(r"model_id\s*=\s*\"([^\"]+)\"", str(entry_match.group("body") or ""))
    if not model_match:
        return ""
    model_id = str(model_match.group(1) or "").strip()
    if not model_id:
        return ""
    return f"The configured model id for `{target}` is `{model_id}`."


def _tool_call_blocks(text: str) -> list[str]:
    blocks = [match.group(1) for match in _TOOL_CALL_BLOCK_RE.finditer(text)]
    if blocks:
        return blocks
    # A frequent local-model slip is to emit `<tool_call>{...}</result>` or
    # never close the tool_call tag. Salvage one block from the whole tail.
    match = _UNCLOSED_TOOL_CALL_BLOCK_RE.search(text.strip())
    return [match.group(1)] if match is not None else []


def _extract_xml_tool_calls(text: str) -> list[dict]:
    """Parse ``<tool_call>`` XML blocks from text (Qwen3 reasoning path).

    Returns a list of dicts with 'name' and 'arguments' keys, or an
    empty list if no valid tool calls are found.
    """
    result = []
    for raw_block in _tool_call_blocks(text):
        try:
            call = _parse_function_style_tool_call(raw_block)
            if not call:
                call = _loads_tool_call_json(raw_block)
            name = call.get("name", "")
            args = call.get("arguments", {})
            if name:
                result.append({
                    "id": f"xml_{len(result)}",
                    "name": name,
                    "arguments": json.dumps(args) if isinstance(args, dict) else str(args),
                })
        except json.JSONDecodeError:
            continue
    if result:
        return result

    bare_call = _parse_bare_tool_call(text)
    if bare_call:
        return [{
            "id": "xml_0",
            "name": bare_call["name"],
            "arguments": json.dumps(bare_call["arguments"]),
        }]

    shorthand = _SHORTHAND_TOOL_CALL_RE.match(text.strip())
    if shorthand is None:
        return result
    name = shorthand.group(1)
    raw_args = shorthand.group(2).strip()
    if raw_args.startswith("(") and raw_args.endswith(")"):
        raw_args = raw_args[1:-1].strip()
    try:
        args = _loads_jsonish_object(raw_args)
    except json.JSONDecodeError:
        return result
    return [{
        "id": "xml_0",
        "name": name,
        "arguments": json.dumps(args) if isinstance(args, dict) else str(args),
    }]
    return result


_LARGE_RESULT_HINTS = {
    "dungeon_minecart_audit": (
        'Hint: pass room="0xNN" (not all=true) or call dungeon_list_sprites(room="0xNN").'
    ),
    "dungeon_describe_room": (
        'Hint: omit include_objects for overview/relationships, or call '
        'dungeon_list_sprites(room="0xNN") to inspect sprites.'
    ),
}


def _compact_json_node(node: Any, sample_n: int, threshold: int, depth: int) -> Any:
    if isinstance(node, dict) and depth < 3:
        out: dict[str, Any] = {}
        for k, v in node.items():
            if isinstance(v, list) and len(json.dumps(v, ensure_ascii=False)) > threshold:
                out[k] = {
                    "_truncated": True,
                    "total_items": len(v),
                    "shown_items": min(sample_n, len(v)),
                    "sample": v[:sample_n],
                }
            elif isinstance(v, dict):
                out[k] = _compact_json_node(v, sample_n, threshold, depth + 1)
            else:
                out[k] = v
        return out
    return node


def _compact_skill_catalog(parsed: dict[str, Any], max_chars: int) -> str | None:
    """Trim skill descriptions before dropping skill entries in large list_skills results."""
    skills = parsed.get("skills")
    if not isinstance(skills, list) or not skills:
        return None
    if not all(isinstance(item, dict) and "name" in item for item in skills):
        return None
    for desc_limit in (160, 120, 80, 40, 0):
        slim_skills: list[dict[str, str]] = []
        for item in skills:
            name = str(item.get("name") or "")
            entry: dict[str, str] = {"name": name}
            if desc_limit > 0:
                desc = str(item.get("description") or "").strip()
                if desc:
                    entry["description"] = (
                        desc[:desc_limit].rstrip() + "..."
                        if len(desc) > desc_limit
                        else desc
                    )
            slim_skills.append(entry)
        candidate = {**parsed, "skills": slim_skills}
        pretty = json.dumps(candidate, indent=2, ensure_ascii=False)
        if len(pretty) <= max_chars:
            return pretty
        tight = json.dumps(candidate, ensure_ascii=False, separators=(",", ":"))
        if len(tight) <= max_chars:
            return tight
    return None


def _compact_large_json_tool_result(result: str, max_chars: int) -> str | None:
    """Compact oversized list fields inside JSON object outputs while keeping sibling keys."""
    stripped = str(result or "").lstrip()
    if not stripped.startswith("{"):
        return None
    try:
        parsed = json.loads(stripped)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(parsed, dict):
        return None

    skill_compacted = _compact_skill_catalog(parsed, max_chars)
    if skill_compacted is not None:
        return skill_compacted

    threshold = max(512, max_chars // 4)
    for sample_n in (8, 4, 2, 0):
        compacted = _compact_json_node(parsed, sample_n, threshold, 0)
        if compacted == parsed:
            return None
        pretty = json.dumps(compacted, indent=2, ensure_ascii=False)
        if len(pretty) <= max_chars:
            return pretty
        tight = json.dumps(compacted, ensure_ascii=False, separators=(",", ":"))
        if len(tight) <= max_chars:
            return tight
    return None


def _truncate_tool_result(result: str, max_chars: int, *, tool_name: str = "") -> str:
    """Truncate a tool result if it exceeds *max_chars*.

    Preserves the first and last portions of the result so the model
    sees context from both ends, with a truncation marker in the middle.
    For structured JSON objects, first compacts oversized array fields
    so sibling metadata keys remain valid and unclipped.
    """
    if max_chars <= 0 or len(result) <= max_chars:
        return result
    compacted = _compact_large_json_tool_result(result, max_chars)
    if compacted is not None:
        return compacted
    keep = max_chars // 2
    lines = result.splitlines()
    total_lines = len(lines)
    hint = _LARGE_RESULT_HINTS.get(tool_name, "")
    marker = f"\n\n... [truncated {len(result) - max_chars} chars, {total_lines} total lines"
    if hint:
        marker += f" — {hint}"
    marker += "] ...\n\n"
    return result[:keep] + marker + result[-keep:]


def summarize_tool_result_for_history(
    tool_name: str,
    result: str,
    max_chars: int = 0,
) -> str:
    """Return a compact tool result suitable for rolling history/session logs."""
    text = str(result or "").strip()
    if not text:
        return text

    lowered = text.lower()
    if tool_name == "list_subagents":
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, dict):
            specialists = payload.get("specialists")
            if isinstance(specialists, list):
                names = [
                    str(item.get("name", "")).strip()
                    for item in specialists
                    if isinstance(item, dict) and str(item.get("name", "")).strip()
                ]
                if names:
                    return f"Available specialists ({len(names)}): {', '.join(names)}"

    if text.startswith("Workspace symbols ("):
        lines = [line.rstrip() for line in text.splitlines() if line.strip()]
        header = lines[0]
        matches = [line for line in lines[1:] if line.lstrip().startswith("- ")]
        if matches:
            keep = matches[:3]
            more = len(matches) - len(keep)
            summary = "\n".join([header, *keep])
            if more > 0:
                summary += f"\n... (+{more} more matches)"
            return _truncate_tool_result(summary, max_chars) if max_chars > 0 else summary

    if lowered.startswith("error:") or lowered.startswith("no matching "):
        return text.splitlines()[0]

    if (text.startswith("{") or text.startswith("[") or text.startswith("## ")) and len(text) > 800:
        lines = text.splitlines()
        preview = "\n".join(lines[:8]).strip()
        preview += f"\n... [history summary: {len(lines)} lines total]"
        return _truncate_tool_result(preview, max_chars) if max_chars > 0 else preview

    return _truncate_tool_result(text, max_chars) if max_chars > 0 else text


def _tool_result_is_grounding_success(tool_name: str, result: str) -> bool:
    """Return True when a tool result is direct grounding evidence.

    This is intentionally conservative: only obviously-successful lookup/read
    results should trigger "answer now" follow-up behavior.
    """
    normalized_name = str(tool_name or "").strip().lower()
    if normalized_name not in _GROUNDING_TOOL_NAMES:
        return False

    text = str(result or "").strip()
    if not text:
        return False

    lowered = text.lower()
    if lowered.startswith("error:"):
        return False
    if lowered.startswith("no matching "):
        return False
    if lowered.startswith("unknown register"):
        return False
    if lowered.startswith("mesen2 unavailable"):
        return False
    if "[tool execution error]" in lowered:
        return False
    if "timed out" in lowered:
        return False
    if "error calling " in lowered:
        return False
    if "could not get disassembly" in lowered:
        return False
    if "error reading memory" in lowered:
        return False
    return True


_LENGTH_RECOVERY_PROMPT = (
    "You reached the output length limit before writing a visible answer. "
    "Using only the tool results already collected above, write the final answer now "
    "in plain text. Do not call tools and do not output <think> blocks."
)


def _tool_result_is_substantive_evidence(tool_name: str, result: str) -> bool:
    """Return True when a tool call returned non-error evidence worth summarizing."""
    normalized = str(tool_name or "").strip().lower()
    if not normalized or normalized == "tool_search":
        return False
    text = str(result or "").strip()
    if not text:
        return False
    lowered = text.lower()
    if lowered.startswith((
        "error:",
        "error ",
        "loop detected:",
        "[tool call denied",
        "[tool execution error]",
        "[tool execution timed out",
    )):
        return False
    try:
        parsed = json.loads(text)
    except Exception:
        parsed = None
    if isinstance(parsed, dict) and parsed.get("ok") is False:
        return False
    return True


_MUTATING_TOOL_TOKENS = frozenset({
    "write",
    "edit",
    "patch",
    "apply",
    "delete",
    "remove",
    "create",
    "save",
    "set",
    "reset",
    "step",
    "press",
    "input",
    "load",
    "exec",
    "shell",
    "bash",
    "terminal",
})


def _tool_exempt_from_dup_guard(tool_name: str) -> bool:
    """Return True for tools that maintain their own loop guard (e.g., tool_search)."""
    return str(tool_name or "").strip().lower() == "tool_search"


def _is_mutating_tool(
    tool_name: str,
    args: dict[str, Any],
    bridge: ToolBridge | None = None,
) -> bool:
    """Return True when *tool_name* / *args* can mutate workspace or emulator state."""
    for key, val in args.items():
        norm_key = _arg_key(str(key))
        if norm_key in _WRITE_ARG_KEYS and val is True:
            return True
        if norm_key == _DRY_RUN_KEY and val is False:
            return True
    if bridge is not None:
        inner = getattr(bridge, "is_write_tool", None)
        if inner is not None:
            try:
                declared = inner(tool_name)
            except Exception:
                declared = None
            if declared is True:
                return True
    if _is_write_tool(tool_name):
        return True
    normalized = str(tool_name or "").strip().lower()
    if normalized in {"run_command", "apply_patch", "edit_file", "write_file"}:
        return True
    tokens = set(re.split(r"[_\-.]+", normalized))
    return bool(tokens & _MUTATING_TOOL_TOKENS)


def _canonical_tool_signature(tool_name: str, args: dict[str, Any]) -> tuple[str, str]:
    """Return a canonical `(name, sorted_json)` signature for duplicate detection."""
    try:
        canonical_args = json.dumps(args, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    except TypeError:
        canonical_args = json.dumps(repr(args))
    return (str(tool_name or "").strip(), canonical_args)


def _record_round_stats(
    *,
    state: _ChatState,
    output: _RoundOutput,
    kind: str,
    tool_names: list[str],
    visible_text: str,
    max_tokens: int,
    context_budget: int,
    max_tool_result: int,
    max_rounds: int,
    tools_enabled: bool,
    thinking_enabled: bool,
    keep_tool_round_reasoning: bool,
) -> None:
    """Record per-round token usage and effective limits on ``state.round_stats``."""
    cleaned_visible = _strip_think_for_tool_parsing(_strip_think_blocks(visible_text)).strip()
    state.round_stats.append({
        "round": len(state.round_stats) + 1,
        "kind": kind,
        "prompt_tokens": output.prompt_tokens,
        "output_tokens": output.completion_tokens,
        "cache_read_tokens": output.cache_read_tokens,
        "cache_creation_tokens": output.cache_creation_tokens,
        "finish_reason": output.finish_reason,
        "tool_calls": tool_names,
        "thinking_chars": len(output.thinking_content),
        "visible_chars": len(cleaned_visible),
        "effective_limits": {
            "max_tokens": max_tokens,
            "context_budget": context_budget,
            "max_tool_result": max_tool_result,
            "max_rounds": max_rounds,
            "tools_enabled": tools_enabled,
            "thinking_enabled": thinking_enabled,
            "keep_tool_round_reasoning": keep_tool_round_reasoning,
        },
    })


def _merge_system_prompt(base: str, extra: str) -> str:
    base_text = str(base or "").strip()
    extra_text = str(extra or "").strip()
    if base_text and extra_text:
        return f"{base_text}\n\n{extra_text}"
    return base_text or extra_text


def _is_retryable_provider_error(error: ProviderError) -> bool:
    """Return True when a provider error is likely transient."""
    match = _PROVIDER_STATUS_RE.search(str(error))
    if match is None:
        return False
    try:
        status = int(match.group(1))
    except ValueError:
        return False
    # 429, 5xx are usually transient overload/rate-limit failures.
    return status == 429 or status >= 500


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------

class ChatEngine:
    def __init__(
        self,
        api_base: str = "",
        bridge: ToolBridge | None = None,
        permission_hook=None,
        post_tool_hook=None,
        tool_invocation_hook=None,
        provider: Provider | None = None,
        compactor: ConversationCompactor | None = None,
        provider_max_retries: int = 0,
        provider_retry_base_s: float = 0.75,
        tool_timeout_s: float = 120.0,
        permission_hook_timeout_s: float = 0.0,
    ):
        """
        Args:
            api_base: Base URL for OpenAI-compatible API. Used to create a
                LocalProvider if *provider* is not given. Kept for backward
                compatibility.
            bridge: Tool bridge for tool execution.
            permission_hook: optional async callable(tool_name, arguments_json,
                server, call_id) -> bool. Called before each tool execution.
                Return False to deny.
            post_tool_hook: optional async callable(tool_name, arguments_json,
                result, server, call_id) -> str. Called after each tool
                execution and may rewrite the result.
            tool_invocation_hook: optional async callable(payload: dict) -> None
                called once per tool invocation with keys tool, arguments,
                server, call_id, duration_ms, status (success|timeout|
                cancelled|error|denied), error. Exceptions are swallowed so
                telemetry never breaks the chat loop.
            provider: A Provider instance. If given, *api_base* is ignored
                for completions (but kept as a reference attribute).
            provider_max_retries: Retry attempts for transient provider
                stream failures before surfacing an error.
            provider_retry_base_s: Base backoff duration in seconds.
                Retries use exponential backoff: base * 2^attempt.
            tool_timeout_s: Max wall-clock seconds for a single tool call.
                Set to 0 to disable.
            permission_hook_timeout_s: Max wait for the permission hook itself.
                Set to 0 to disable. Frontends that present approval UIs usually
                handle their own timeout and should leave this disabled.
        """
        self.api_base = api_base
        self.bridge = bridge
        self._permission_hook = permission_hook
        self._post_tool_hook = post_tool_hook
        self._tool_invocation_hook = tool_invocation_hook
        self._compactor = compactor

        # Provider: explicit or auto-created from api_base
        if provider is not None:
            self._provider = provider
            self._owns_provider = False
        else:
            self._provider = create_provider(
                "studio",
                api_base=api_base or "http://127.0.0.1:1234/v1",
            )
            self._owns_provider = True

        self.messages: list[dict] = []
        self.connected = False
        self._cancel_event = asyncio.Event()
        self.provider_max_retries = max(0, int(provider_max_retries))
        self.provider_retry_base_s = max(0.0, float(provider_retry_base_s))
        self.tool_timeout_s = max(0.0, float(tool_timeout_s))
        self.provider_retry_count = 0
        self.provider_retry_backoff_ms = 0
        self.provider_error_count = 0
        self.tool_timeout_count = 0
        # Hook/compaction bounded-wait guardrails. Zero disables the timeout.
        self.permission_hook_timeout_s = max(0.0, float(permission_hook_timeout_s))
        self.post_tool_hook_timeout_s = 30.0
        self.compaction_timeout_s = 60.0
        self.hook_timeout_count = 0
        self.compaction_timeout_count = 0

    @property
    def provider(self) -> Provider:
        return self._provider

    @property
    def compactor(self) -> ConversationCompactor | None:
        return self._compactor

    def set_compactor(self, compactor: ConversationCompactor | None) -> None:
        """Attach or replace the conversation compactor."""
        self._compactor = compactor

    async def compact_now(self, force: bool = False) -> "CompactionEvent | None":
        """Run compaction immediately. Returns the event if messages changed."""
        if self._compactor is None:
            return None
        new_messages, result = await self._compactor.compact(
            self.messages, force=force,
        )
        if not result.compacted:
            return None
        self.messages = new_messages
        return CompactionEvent(
            summary=result.summary,
            replaced_count=result.replaced_count,
            tokens_before=result.tokens_before,
            tokens_after=result.tokens_after,
        )

    def cancel(self) -> None:
        """Signal the engine to abort the current streaming response."""
        self._cancel_event.set()

    def set_tool_invocation_hook(self, hook) -> None:
        """Attach or replace the tool-invocation telemetry hook."""
        self._tool_invocation_hook = hook

    async def _emit_tool_invocation(
        self,
        *,
        tool: str,
        arguments: str,
        server: str,
        call_id: str,
        duration_ms: float,
        status: str,
        error: str = "",
    ) -> None:
        if self._tool_invocation_hook is None:
            return
        try:
            await self._tool_invocation_hook({
                "tool": tool,
                "arguments": arguments,
                "server": server,
                "call_id": call_id,
                "duration_ms": duration_ms,
                "status": status,
                "error": error,
            })
        except Exception:
            # Telemetry must never break the chat loop.
            pass

    # -- connection helpers --------------------------------------------------

    async def check_connection(self) -> bool:
        self.connected = await self._provider.check_connection()
        return self.connected

    async def list_loaded_models(self) -> list[str]:
        # Only local providers support listing loaded models
        if isinstance(self._provider, LocalProvider):
            try:
                resp = await self._provider._client.get("/models", timeout=5.0)
                if resp.status_code == 200:
                    return [m["id"] for m in resp.json().get("data", [])]
            except Exception:
                pass
        return []

    # -- history management --------------------------------------------------

    def reset(self):
        self.messages.clear()

    def set_system(self, prompt: str):
        if not prompt:
            return
        if self.messages and self.messages[0]["role"] == "system":
            self.messages[0]["content"] = prompt
        else:
            self.messages.insert(0, {"role": "system", "content": prompt})

    # -- main chat method ----------------------------------------------------

    async def chat(
        self,
        message: str | list[dict],
        model_id: str,
        system: str = "",
        temperature: float = 0.3,
        max_tokens: int = 2048,
        use_tools: bool = True,
        max_rounds: int = 24,
        thinking: bool = False,
        strip_thinking: bool = True,
        max_tool_result: int = 0,
        prompt_cache: bool = True,
        disable_reasoning_prefill: bool = False,
        keep_reasoning: bool = True,
        keep_tool_round_reasoning: bool = True,
        context_budget: int = 0,
        answer_after_first_grounding: bool = False,
        answer_after_grounding_system: str = "",
        allow_manual_tool_calls: bool | None = None,
    ) -> AsyncGenerator[ChatEvent, None]:
        """Send a user message and yield events as the response streams.

        Automatically executes tool calls and re-queries until the model
        produces a final text response or max_rounds is exhausted.

        When *thinking* is True, ``<think>...</think>`` blocks in the
        response are parsed and emitted as :class:`ThinkingEvent` instead
        of :class:`TextEvent`.  If *strip_thinking* is also True (the
        default), ``<think>`` blocks are removed from the stored message
        content.

        When *keep_reasoning* is True (the default), the round's reasoning is
        stored on the assistant history message as ``reasoning_content`` and
        sent back on later rounds; Qwen3.8's template renders it as the
        ``<think>`` block of that turn, matching how the agent is trained.

        When *max_tool_result* > 0, tool results longer than that many
        characters are truncated before being stored in conversation
        history (the full result is still yielded in the event stream).
        """
        # ``use_tools`` controls native provider tool schemas. Some local
        # Qwen lanes use manual XML calls instead, so execution permission is a
        # separate gate.
        allow_manual_execution = use_tools if allow_manual_tool_calls is None else allow_manual_tool_calls
        allow_tool_execution = use_tools or allow_manual_execution
        base_system = system
        effective_base_system = base_system or (
            str(self.messages[0].get("content") or "")
            if self.messages and self.messages[0].get("role") == "system"
            else ""
        )
        round_system = base_system
        if round_system:
            self.set_system(round_system)

        self._cancel_event.clear()

        async for evt in self._maybe_compact():
            yield evt

        self.messages.append({"role": "user", "content": message})
        if not keep_tool_round_reasoning:
            for idx, msg in enumerate(self.messages):
                if msg.get("role") == "assistant" and msg.get("tool_calls") and "reasoning_content" in msg:
                    self.messages[idx] = {k: v for k, v in msg.items() if k != "reasoning_content"}

        effective_context_budget = context_budget or (
            getattr(self._compactor, "context_budget", 0) if self._compactor is not None else 0
        )

        state = _ChatState()
        # Native thinking happens on the provider side for Anthropic;
        # local providers expose <think> blocks that the XML parser picks up.
        use_xml_thinking = thinking and self._provider.name not in ("anthropic",)

        turn_start = len(self.messages) - 1
        tools_schema_tokens = 0
        if use_tools and self.bridge is not None:
            with contextlib.suppress(Exception):
                tools_schema_tokens = estimate_tokens(json.dumps(self.bridge.get_openai_tools()))
        # Real prompt tokens per estimated token, learned from each round's usage.
        # Oracle ASM/JSON tokenizes far denser than the chars/3.7 estimate.
        token_scale = 1.0
        request_estimate = 0

        for round_idx in range(max_rounds + 1):
            if round_system:
                self.set_system(round_system)
            turn_context_limit = _turn_context_limit(
                effective_context_budget, max_tokens, 0, scale=token_scale,
            ) - tools_schema_tokens if effective_context_budget > 0 else 0
            if round_idx > 0 and turn_context_limit > 0 and use_tools:
                elided, est_tokens = _fit_turn_to_context(
                    self.messages, turn_start=turn_start, limit=turn_context_limit,
                )
                state.elided_tool_results += elided
                if est_tokens > turn_context_limit:
                    # Eliding was not enough: finish with an answer instead of a 400.
                    state.context_forced_answer = True
                    use_tools = False
                    allow_tool_execution = False
                    current_system = round_system or (
                        self.messages[0].get("content", "")
                        if self.messages and self.messages[0].get("role") == "system" else ""
                    )
                    round_system = _merge_system_prompt(current_system, _CONTEXT_FULL_ANSWER_PROMPT)
                    self.set_system(round_system)
            round_thinking = bool(thinking and not state.answer_round_retried)
            if effective_context_budget > 0:
                request_estimate = estimate_messages_tokens(self.messages) + tools_schema_tokens
            output = _RoundOutput()
            async for evt in self._stream_round(
                state=state,
                output=output,
                model_id=model_id,
                system=round_system,
                temperature=temperature,
                max_tokens=max_tokens,
                use_tools=use_tools,
                use_xml_thinking=use_xml_thinking and round_thinking,
                thinking=round_thinking,
                prompt_cache=prompt_cache,
                disable_reasoning_prefill=disable_reasoning_prefill,
                thinking_enabled=False if state.answer_round_retried else None,
            ):
                yield evt

            if state.done:
                return

            if request_estimate > 0 and output.prompt_tokens > 0:
                token_scale = max(token_scale, output.prompt_tokens / request_estimate)

            history_content = output.content
            if thinking and strip_thinking and output.thinking_content:
                history_content = _strip_think_blocks(output.content)
            history_reasoning = (
                output.thinking_content.strip()
                if keep_reasoning and not disable_reasoning_prefill else ""
            )

            if state.cancelled:
                if output.content.strip():
                    self.messages.append(_assistant_message(history_content, history_reasoning))
                yield self._build_done_event(state)
                return

            # Fallback path: some local models emit tool calls as XML in
            # reasoning content rather than in the tool_calls delta.
            tool_calls = output.tool_calls if allow_tool_execution else []
            if allow_tool_execution and allow_manual_execution and not tool_calls and output.content:
                xml_calls = _extract_xml_tool_calls(
                    _strip_think_for_tool_parsing(output.content),
                )
                if xml_calls:
                    tool_calls = xml_calls

            _record_round_stats(
                state=state,
                output=output,
                kind="tool" if tool_calls else "answer",
                tool_names=[str(tc.get("name") or "") for tc in tool_calls],
                visible_text=history_content,
                max_tokens=max_tokens,
                context_budget=effective_context_budget,
                max_tool_result=max_tool_result,
                max_rounds=max_rounds,
                tools_enabled=bool(use_tools),
                thinking_enabled=bool(round_thinking and not disable_reasoning_prefill),
                keep_tool_round_reasoning=bool(keep_reasoning and keep_tool_round_reasoning),
            )

            if not tool_calls:
                visible_answer = _strip_think_for_tool_parsing(_strip_think_blocks(history_content)).strip()
                has_plain_answer = _content_has_plain_answer(visible_answer)
                should_recover_from_length = (
                    output.finish_reason in ("length", "max_tokens")
                    and not visible_answer
                    and state.grounded_tool_results > 0
                    and not state.length_recovery_attempted
                )
                if should_recover_from_length:
                    state.length_recovery_attempted = True
                    async for evt in self._run_recovery_round(
                        state=state,
                        message=message,
                        model_id=model_id,
                        system=round_system,
                        temperature=temperature,
                        max_tokens=max_tokens,
                        prompt_cache=prompt_cache,
                        disable_reasoning_prefill=disable_reasoning_prefill,
                        effective_context_budget=effective_context_budget,
                        max_tool_result=max_tool_result,
                        max_rounds=max_rounds,
                        strip_thinking=strip_thinking,
                        kind="length_recovery",
                        append_user_prompt=_LENGTH_RECOVERY_PROMPT,
                        is_length_recovery=True,
                    ):
                        yield evt
                    return

                answer_round_no_answer = (
                    (answer_after_first_grounding or state.forced_answer_round)
                    and not allow_tool_execution
                    and not has_plain_answer
                )
                empty_after_tools = (
                    output.finish_reason not in ("length", "max_tokens")
                    and not has_plain_answer
                    and state.executed_tool_calls > 0
                )
                if (
                    (
                        empty_after_tools
                        or (answer_round_no_answer and output.finish_reason not in ("length", "max_tokens"))
                    )
                    and not state.answer_round_retried
                ):
                    # Local models can finish with empty/think-only/suppressed-tool
                    # visible content after tool rounds even outside forced_answer_round.
                    # Perform one bounded recovery retry with tools and thinking disabled.
                    state.answer_round_retried = True
                    use_tools = False
                    allow_tool_execution = False
                    round_system = _merge_system_prompt(
                        _merge_system_prompt(effective_base_system, answer_after_grounding_system),
                        _ANSWER_ROUND_PROSE_RETRY_PROMPT,
                    )
                    async for evt in self._run_recovery_round(
                        state=state,
                        message=message,
                        model_id=model_id,
                        system=round_system,
                        temperature=temperature,
                        max_tokens=max_tokens,
                        prompt_cache=prompt_cache,
                        disable_reasoning_prefill=disable_reasoning_prefill,
                        effective_context_budget=effective_context_budget,
                        max_tool_result=max_tool_result,
                        max_rounds=max_rounds,
                        strip_thinking=strip_thinking,
                        kind="empty_recovery",
                        is_length_recovery=False,
                    ):
                        yield evt
                    return

                if answer_round_no_answer:
                    fallback = _grounded_fallback_answer_from_history(message, self.messages)
                    if fallback:
                        history_content = fallback
                        yield TextEvent(fallback)
                if output.finish_reason in ("length", "max_tokens"):
                    state.stop_reason = "length"
                elif not _strip_think_for_tool_parsing(history_content).strip():
                    state.stop_reason = "empty"
                self.messages.append(_assistant_message(history_content, history_reasoning))
                yield self._build_done_event(state)
                return

            async for evt in self._execute_tool_calls(
                round_idx=round_idx,
                tool_calls=tool_calls,
                history_content=history_content,
                history_reasoning=history_reasoning if keep_tool_round_reasoning else "",
                max_tool_result=max_tool_result,
                state=state,
            ):
                yield evt

            if state.done:
                return
            if state.cancelled or state.halt:
                yield self._build_done_event(state)
                return

            if state.force_answer_next_round:
                use_tools = False
                allow_tool_execution = False
                state.forced_answer_round = True
                round_system = _merge_system_prompt(
                    base_system,
                    "You repeated an identical tool call multiple times. Stop calling tools "
                    "and write your final answer now using only the evidence already collected "
                    "in tool results.",
                )
                state.force_answer_next_round = False
            elif max_rounds >= 4 and round_idx == max_rounds - 1 and use_tools:
                use_tools = False
                allow_tool_execution = False
                state.forced_answer_round = True
                round_system = _merge_system_prompt(
                    base_system,
                    "You have reached the tool-calling limit for this turn. Stop calling tools "
                    "and write your complete final answer now using the evidence already gathered.",
                )
            elif answer_after_first_grounding and state.last_tool_round_grounded:
                use_tools = False
                allow_tool_execution = False
                round_system = _merge_system_prompt(base_system, answer_after_grounding_system)

            # Loop continues — model will see tool results in the next round.

        yield ErrorEvent(f"Exceeded {max_rounds} tool-calling rounds")
        state.stop_reason = "max_rounds"
        yield self._build_done_event(state)

    # -- orchestration helpers --------------------------------------------

    async def _run_recovery_round(
        self,
        *,
        state: _ChatState,
        message: str | list[dict],
        model_id: str,
        system: str,
        temperature: float,
        max_tokens: int,
        prompt_cache: bool,
        disable_reasoning_prefill: bool,
        effective_context_budget: int,
        max_tool_result: int,
        max_rounds: int,
        strip_thinking: bool,
        kind: str,
        append_user_prompt: str = "",
        is_length_recovery: bool = False,
    ) -> AsyncGenerator[ChatEvent, None]:
        """Run one bounded tools-off, thinking-off recovery round and finish the turn."""
        if system:
            self.set_system(system)
        if append_user_prompt:
            self.messages.append({"role": "user", "content": append_user_prompt})
        rec_output = _RoundOutput()
        async for evt in self._stream_round(
            state=state,
            output=rec_output,
            model_id=model_id,
            system=system,
            temperature=temperature,
            max_tokens=max_tokens,
            use_tools=False,
            use_xml_thinking=False,
            thinking=False,
            prompt_cache=prompt_cache,
            disable_reasoning_prefill=False if is_length_recovery else disable_reasoning_prefill,
            thinking_enabled=False,
        ):
            yield evt

        rec_history_content = (
            rec_output.content
            if is_length_recovery
            else (_strip_think_blocks(rec_output.content) if strip_thinking else rec_output.content)
        )
        _record_round_stats(
            state=state,
            output=rec_output,
            kind=kind,
            tool_names=[],
            visible_text=rec_history_content,
            max_tokens=max_tokens,
            context_budget=effective_context_budget,
            max_tool_result=max_tool_result,
            max_rounds=max_rounds,
            tools_enabled=False,
            thinking_enabled=False,
            keep_tool_round_reasoning=False,
        )
        if state.done:
            return

        rec_visible = _strip_think_for_tool_parsing(
            _strip_think_blocks(rec_output.content),
        ).strip()
        if state.cancelled:
            if rec_visible:
                self.messages.append(_assistant_message(rec_visible, ""))
            yield self._build_done_event(state)
            return

        if is_length_recovery:
            if rec_visible:
                state.recovered_from_length = True
                state.stop_reason = (
                    "recovered_length"
                    if rec_output.finish_reason not in ("length", "max_tokens")
                    else "length"
                )
                self.messages.append(_assistant_message(rec_visible, ""))
            else:
                state.stop_reason = (
                    "length" if rec_output.finish_reason in ("length", "max_tokens") else "empty"
                )
                self.messages.append(_assistant_message(rec_output.content, ""))
        else:
            if not _content_has_plain_answer(rec_visible):
                fallback = _grounded_fallback_answer_from_history(message, self.messages)
                if fallback:
                    rec_history_content = fallback
                    rec_visible = fallback
                    yield TextEvent(fallback)
            if rec_output.finish_reason in ("length", "max_tokens"):
                state.stop_reason = "length"
            elif not _content_has_plain_answer(rec_visible):
                state.stop_reason = "empty"
            self.messages.append(_assistant_message(rec_history_content, ""))

        yield self._build_done_event(state)

    async def _maybe_compact(self) -> AsyncGenerator[ChatEvent, None]:
        """Pre-prompt compaction with bounded timeout.

        Auto-compacts *before* appending the new user message so the model
        sees a clean summary rather than fresh history mixed with stale.
        Yields :class:`CompactionEvent` on success, :class:`ErrorEvent` on
        timeout or failure; never raises — compaction failures must not
        kill the conversation.
        """
        if self._compactor is None or not self._compactor.should_compact(self.messages):
            return
        try:
            compact_awaitable = self._compactor.compact(self.messages)
            if self.compaction_timeout_s > 0:
                new_messages, result = await asyncio.wait_for(
                    compact_awaitable, timeout=self.compaction_timeout_s,
                )
            else:
                new_messages, result = await compact_awaitable
        except asyncio.TimeoutError:
            self.compaction_timeout_count += 1
            yield ErrorEvent(
                f"Compaction timed out after {self.compaction_timeout_s:.0f}s "
                "(continuing with uncompacted history)."
            )
            return
        except Exception as exc:
            yield ErrorEvent(f"Compaction failed (continuing): {exc}")
            return
        if result.compacted:
            self.messages = new_messages
            yield CompactionEvent(
                summary=result.summary,
                replaced_count=result.replaced_count,
                tokens_before=result.tokens_before,
                tokens_after=result.tokens_after,
            )

    async def _apply_retry_backoff(self, attempt_index: int) -> bool:
        """Sleep for exponential backoff between provider retries.

        Returns True on successful sleep (caller should retry). Returns
        False if the cancel event fires during the sleep (caller should
        abort).
        """
        delay_s = self.provider_retry_base_s * (2 ** attempt_index)
        self.provider_retry_count += 1
        self.provider_retry_backoff_ms += int(delay_s * 1000)
        if delay_s <= 0:
            await asyncio.sleep(0)
            return not self._cancel_event.is_set()
        try:
            await asyncio.wait_for(self._cancel_event.wait(), timeout=delay_s)
            return False
        except asyncio.TimeoutError:
            return True

    async def _stream_round(
        self,
        *,
        state: _ChatState,
        output: _RoundOutput,
        model_id: str,
        system: str,
        temperature: float,
        max_tokens: int,
        use_tools: bool,
        use_xml_thinking: bool,
        thinking: bool,
        prompt_cache: bool,
        disable_reasoning_prefill: bool,
        thinking_enabled: bool | None = None,
    ) -> AsyncGenerator[ChatEvent, None]:
        """Stream one provider completion with retry + cancellation.

        Populates ``output`` with accumulated content, thinking, and any
        tool_calls the model emitted. Sets ``state.cancelled`` on abort
        and ``state.done`` on a terminal error (caller must not continue).
        """
        # Re-fetch tool schemas each round. Most bridges return a static
        # list, but DeferredToolBridge reveals tools via tool_search and
        # expects to expose newly-available schemas on the next request.
        tools = (
            self.bridge.get_openai_tools()
            if use_tools and self.bridge and self.bridge.tool_count > 0
            else None
        )
        # Providers that use a separate system parameter (Anthropic) read
        # from request.system; pull it from history if not explicit.
        sys_prompt = system
        if not sys_prompt and self.messages and self.messages[0].get("role") == "system":
            sys_prompt = self.messages[0]["content"]

        request = CompletionRequest(
            model_id=model_id,
            messages=self.messages,
            system=sys_prompt,
            temperature=temperature,
            max_tokens=max_tokens,
            tools=tools,
            tool_choice="auto" if tools else "",
            prompt_cache=prompt_cache,
            disable_reasoning_prefill=disable_reasoning_prefill,
            thinking_enabled=thinking_enabled,
        )

        attempt = 0
        while True:
            # Reset per-attempt state so a retry doesn't carry over stale
            # partial output from the failed attempt.
            output.content = ""
            output.thinking_content = ""
            output.tool_calls = []
            output.finish_reason = ""
            output.prompt_tokens = 0
            output.completion_tokens = 0
            output.cache_creation_tokens = 0
            output.cache_read_tokens = 0
            parser = _ThinkingParser() if use_xml_thinking else None
            reasoning_mode: str | None = None
            reasoning_pending = ""
            local_cancelled = False
            saw_stream_output = False
            try:
                async for chunk in self._provider.stream(request):
                    saw_stream_output = True
                    if self._cancel_event.is_set():
                        local_cancelled = True
                        break

                    if chunk.usage:
                        output.prompt_tokens += chunk.usage.prompt_tokens
                        output.completion_tokens += chunk.usage.completion_tokens
                        output.cache_creation_tokens += chunk.usage.cache_creation_tokens
                        output.cache_read_tokens += chunk.usage.cache_read_tokens

                    if chunk.stop_reason:
                        output.finish_reason = chunk.stop_reason

                    if chunk.content:
                        # Native thinking (Anthropic)
                        if chunk.content.thinking:
                            output.thinking_content += chunk.content.thinking
                            yield ThinkingEvent(chunk.content.thinking)

                        # Reasoning content (Qwen3 via LM Studio / llama-server)
                        if chunk.content.reasoning:
                            raw = chunk.content.reasoning
                            if not disable_reasoning_prefill and reasoning_mode is None:
                                reasoning_pending += raw
                                reasoning_mode = _classify_reasoning_stream(reasoning_pending)
                                if reasoning_mode is None:
                                    raw = ""
                                else:
                                    raw, reasoning_pending = reasoning_pending, ""
                            if not raw:
                                pass
                            elif disable_reasoning_prefill or reasoning_mode == "separate":
                                output.thinking_content += raw
                                if thinking:
                                    yield ThinkingEvent(raw)
                            else:
                                output.content += raw
                                if parser is not None:
                                    for evt in parser.feed(raw):
                                        if isinstance(evt, ThinkingEvent):
                                            output.thinking_content += evt.text
                                        yield evt
                                else:
                                    yield ThinkingEvent(raw) if thinking else TextEvent(raw)

                        # Regular text content
                        if chunk.content.text:
                            raw = chunk.content.text
                            output.content += raw
                            if parser is not None:
                                for evt in parser.feed(raw):
                                    if isinstance(evt, ThinkingEvent):
                                        output.thinking_content += evt.text
                                    yield evt
                            else:
                                yield TextEvent(raw)

                    # Tool calls stream as deltas but the engine consumes
                    # them as a final batch once the stream ends.
                    if chunk.tool_calls:
                        for tc in chunk.tool_calls:
                            output.tool_calls.append({
                                "id": tc.id,
                                "name": tc.name,
                                "arguments": tc.arguments,
                            })

                if reasoning_pending.strip() and not local_cancelled:
                    output.thinking_content += reasoning_pending
                    if thinking:
                        yield ThinkingEvent(reasoning_pending)
                if parser is not None and not local_cancelled:
                    for evt in parser.flush():
                        if isinstance(evt, ThinkingEvent):
                            output.thinking_content += evt.text
                        yield evt

                state.total_prompt_tokens += output.prompt_tokens
                state.total_completion_tokens += output.completion_tokens
                state.total_cache_creation += output.cache_creation_tokens
                state.total_cache_read += output.cache_read_tokens

                if local_cancelled:
                    state.cancelled = True
                return

            except ProviderError as exc:
                can_retry = (
                    not saw_stream_output
                    and attempt < self.provider_max_retries
                    and _is_retryable_provider_error(exc)
                )
                if can_retry:
                    if not await self._apply_retry_backoff(attempt):
                        state.cancelled = True
                        return
                    attempt += 1
                    continue
                self.provider_error_count += 1
                state.done = True
                yield ErrorEvent(str(exc))
                return
            except (httpx.ConnectError, httpx.TimeoutException, ConnectionError):
                can_retry = (not saw_stream_output and attempt < self.provider_max_retries)
                if can_retry:
                    if not await self._apply_retry_backoff(attempt):
                        state.cancelled = True
                        return
                    attempt += 1
                    continue
                self.provider_error_count += 1
                state.done = True
                yield ErrorEvent(f"Cannot connect to model backend ({self._provider.name})")
                # Undo the user message so they can retry.
                if self.messages and self.messages[-1]["role"] == "user":
                    self.messages.pop()
                return
            except (httpx.StreamClosed, httpx.StreamError, httpx.ReadError):
                # Cancellation closes an active stream. A stream drop
                # before first bytes can still be retried.
                if self._cancel_event.is_set():
                    state.cancelled = True
                    return
                if saw_stream_output:
                    self.provider_error_count += 1
                    state.done = True
                    yield ErrorEvent(
                        f"Model stream disconnected mid-response ({self._provider.name})"
                    )
                    return
                can_retry = attempt < self.provider_max_retries
                if can_retry:
                    if not await self._apply_retry_backoff(attempt):
                        state.cancelled = True
                        return
                    attempt += 1
                    continue
                self.provider_error_count += 1
                state.done = True
                yield ErrorEvent(f"Model stream disconnected ({self._provider.name})")
                return
            except Exception as exc:
                self.provider_error_count += 1
                state.done = True
                yield ErrorEvent(str(exc))
                return

    async def _execute_tool_calls(
        self,
        *,
        round_idx: int,
        tool_calls: list[dict],
        history_content: str,
        max_tool_result: int,
        state: _ChatState,
        history_reasoning: str = "",
    ) -> AsyncGenerator[ChatEvent, None]:
        """Append the assistant tool_calls record and execute each tool.

        Each tool call goes through: permission hook (with timeout) →
        bridge.call_tool (timeout + cancellation) → telemetry hook →
        post_tool_hook (with timeout) → append tool result message.

        Sets ``state.cancelled`` on user abort and ``state.done`` on a
        terminal error.
        """
        prompt_text = _latest_user_prompt(self.messages)
        tool_calls = [
            _repair_tool_call_arguments_from_prompt(tc, prompt_text)
            for tc in tool_calls
        ]

        tc_list = []
        for i, tc in enumerate(tool_calls):
            tc_id = tc["id"] or f"call_{round_idx}_{i}"
            tc_list.append({
                "id": tc_id,
                "type": "function",
                "function": {"name": tc["name"], "arguments": tc["arguments"]},
            })

        self.messages.append({
            **_assistant_message(history_content or None, history_reasoning),
            "tool_calls": tc_list,
        })

        bridge = self.bridge
        if bridge is None:
            state.done = True
            yield ErrorEvent("Tool execution aborted: no tool bridge connected")
            return

        state.last_tool_round_grounded = False

        for i, tc in enumerate(tool_calls):
            if self._cancel_event.is_set():
                state.cancelled = True
                return

            tc_id = tc["id"] or f"call_{round_idx}_{i}"
            server = bridge.get_tool_server(tc["name"]) if bridge else "?"
            yield ToolCallEvent(tc["name"], tc["arguments"], server, tc_id)

            signature = (str(tc["name"]), str(tc["arguments"] or ""))
            repeated_denial = signature in state.denied_signatures
            if repeated_denial or not await self._gate_with_permission(tc, server, tc_id):
                # Permission hook denied (or timed out → default-deny). A
                # retry of an already-denied call is refused without
                # re-prompting and ends the turn after this round.
                state.denied_tool_calls += 1
                state.denied_signatures.add(signature)
                if repeated_denial:
                    state.halt = True
                denial = "[Tool call denied by user]"
                self.messages.append({
                    "role": "tool",
                    "tool_call_id": tc_id,
                    "content": denial,
                })
                yield ToolResultEvent(tc["name"], denial, server, tc_id)
                await self._emit_tool_invocation(
                    tool=tc["name"],
                    arguments=tc["arguments"],
                    server=server,
                    call_id=tc_id,
                    duration_ms=0.0,
                    status="denied",
                )
                continue

            args: dict = {}
            try:
                arguments = tc["arguments"] or "{}"
                if not isinstance(arguments, str):
                    raise TypeError("Tool arguments must be a JSON string")
                parsed = json.loads(arguments)
                if not isinstance(parsed, dict):
                    raise TypeError("Tool arguments must be a JSON object")
                args = parsed
            except (json.JSONDecodeError, TypeError) as exc:
                yield_error = f"Invalid tool arguments for '{tc['name']}': {exc}"
                self.messages.append({
                    "role": "tool",
                    "tool_call_id": tc_id,
                    "content": f"[Tool execution error] {yield_error}",
                })
                yield ToolResultEvent(tc["name"], f"[Tool execution error] {yield_error}", server, tc_id)
                await self._emit_tool_invocation(
                    tool=tc["name"],
                    arguments=tc["arguments"],
                    server=server,
                    call_id=tc_id,
                    duration_ms=0.0,
                    status="error",
                    error=yield_error,
                )
                state.done = True
                yield ErrorEvent(yield_error)
                return

            canon_sig: tuple[str, str] | None = None
            tool_name_lower = str(tc["name"] or "").strip().lower()
            is_mutating = _is_mutating_tool(tc["name"], args, bridge=bridge)
            if is_mutating:
                state.seen_readonly_tool_calls.clear()
                state.full_skill_list_loaded = False
                state.redundant_skill_list_blocks = 0
            elif not _tool_exempt_from_dup_guard(tc["name"]):
                if tool_name_lower == "list_skills" and state.full_skill_list_loaded:
                    state.redundant_skill_list_blocks += 1
                    loop_msg = (
                        "LOOP DETECTED: list_skills already returned the full skill catalog "
                        "earlier in this turn and it is in history. Do not call list_skills again "
                        "with a filter; pick the exact relevant skill name from that list and "
                        "call read_skill directly, or continue with your investigation."
                    )
                    if state.redundant_skill_list_blocks >= 2:
                        state.force_answer_next_round = True
                    self.messages.append({
                        "role": "tool",
                        "tool_call_id": tc_id,
                        "content": loop_msg,
                    })
                    yield ToolResultEvent(tc["name"], loop_msg, server, tc_id)
                    await self._emit_tool_invocation(
                        tool=tc["name"],
                        arguments=tc["arguments"],
                        server=server,
                        call_id=tc_id,
                        duration_ms=0.0,
                        status="duplicate_blocked",
                    )
                    continue
                canon_sig = _canonical_tool_signature(tc["name"], args)
                prev_count = state.seen_readonly_tool_calls.get(canon_sig, 0)
                if prev_count >= 1:
                    seen_count = prev_count + 1
                    state.seen_readonly_tool_calls[canon_sig] = seen_count
                    loop_msg = (
                        f"LOOP DETECTED: identical call to '{tc['name']}' with the same arguments "
                        "already executed in this turn and its result is in history. Do not repeat "
                        "it; use the existing tool output, call a different tool if more evidence "
                        "is needed, or provide your final answer now."
                    )
                    if seen_count >= 3:
                        state.force_answer_next_round = True
                    self.messages.append({
                        "role": "tool",
                        "tool_call_id": tc_id,
                        "content": loop_msg,
                    })
                    yield ToolResultEvent(tc["name"], loop_msg, server, tc_id)
                    await self._emit_tool_invocation(
                        tool=tc["name"],
                        arguments=tc["arguments"],
                        server=server,
                        call_id=tc_id,
                        duration_ms=0.0,
                        status="duplicate_blocked",
                    )
                    continue

            result, tool_status, tool_exc, local_cancelled = await self._run_one_tool(
                bridge, tc["name"], args,
            )

            await self._emit_tool_invocation(
                tool=tc["name"],
                arguments=tc["arguments"],
                server=server,
                call_id=tc_id,
                duration_ms=result.duration_ms,
                status=tool_status,
                error=str(tool_exc) if tool_exc else "",
            )

            if tool_exc is not None:
                state.done = True
                yield ErrorEvent(str(tool_exc))
                return

            if local_cancelled:
                state.cancelled = True
                return

            post_result = result.output
            if self._post_tool_hook is not None:
                try:
                    post_coro = self._post_tool_hook(
                        tc["name"], tc["arguments"], post_result, server, tc_id,
                    )
                    if self.post_tool_hook_timeout_s > 0:
                        post_result = await asyncio.wait_for(
                            post_coro, timeout=self.post_tool_hook_timeout_s,
                        )
                    else:
                        post_result = await post_coro
                except asyncio.TimeoutError:
                    self.hook_timeout_count += 1
                    # Pass the original result through on timeout.
                except Exception:
                    # Post-tool hooks are advisory and must not fail the round.
                    pass

            yield ToolResultEvent(tc["name"], post_result, server, tc_id)
            state.executed_tool_calls += 1
            if _tool_result_is_grounding_success(tc["name"], post_result):
                state.last_tool_round_grounded = True
            if tool_status == "success" and _tool_result_is_substantive_evidence(tc["name"], post_result):
                state.grounded_tool_results += 1

            # Truncate large results in live history only past max_tool_result.
            history_result = _truncate_tool_result(post_result, max_tool_result, tool_name=tc["name"])
            if canon_sig is not None and tool_status == "success":
                state.seen_readonly_tool_calls[canon_sig] = 1
                result_was_truncated = (
                    '"_truncated": true' in history_result
                    or '"_truncated":true' in history_result
                    or "... [truncated " in history_result
                )
                if (
                    tool_name_lower == "list_skills"
                    and not str(args.get("filter") or "").strip()
                    and not result_was_truncated
                ):
                    state.full_skill_list_loaded = True
            self.messages.append({
                "role": "tool",
                "tool_call_id": tc_id,
                "content": history_result,
            })

    async def _gate_with_permission(
        self, tc: dict, server: str, tc_id: str,
    ) -> bool:
        """Run the permission hook with a bounded timeout.

        Returns True if the tool call is allowed (no hook, or hook
        approved). Returns False if denied or the hook timed out
        (default-deny).
        """
        if self._permission_hook is None:
            return True
        try:
            perm_coro = self._permission_hook(tc["name"], tc["arguments"], server, tc_id)
            if self.permission_hook_timeout_s > 0:
                return bool(await asyncio.wait_for(
                    perm_coro, timeout=self.permission_hook_timeout_s,
                ))
            return bool(await perm_coro)
        except asyncio.TimeoutError:
            self.hook_timeout_count += 1
            return False
        except Exception:
            # Permission hooks default-deny on unexpected failures.
            return False

    async def _run_one_tool(
        self, bridge: ToolBridge, name: str, args: dict,
    ) -> tuple["_ToolRunResult", str, Exception | None, bool]:
        """Execute one tool with timeout + cancellation awareness.

        Returns a tuple of:
          * ``_ToolRunResult``: output string and measured duration_ms.
          * ``status``: one of ``success``, ``timeout``, ``cancelled``, ``error``.
          * ``exc``: exception instance if the tool raised, else ``None``.
          * ``cancelled``: True if the external cancel event fired.
        """
        tool_task = asyncio.create_task(bridge.call_tool(name, args))
        cancel_waiter = asyncio.create_task(self._cancel_event.wait())
        tool_loop = asyncio.get_running_loop()
        started = tool_loop.time()
        status = "success"
        exc: Exception | None = None
        output = ""
        local_cancelled = False
        base_timeout = self.tool_timeout_s if self.tool_timeout_s > 0 else None
        if base_timeout is not None and name == "spawn_subagent":
            timeout_s: float | None = max(base_timeout, 300.0)
        else:
            timeout_s = base_timeout
        try:
            done, _ = await asyncio.wait(
                {tool_task, cancel_waiter},
                timeout=timeout_s,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if tool_task in done:
                try:
                    output = tool_task.result()
                except asyncio.CancelledError:
                    local_cancelled = True
                    status = "cancelled"
                except Exception as e:
                    exc = e
                    status = "error"
            elif cancel_waiter in done:
                local_cancelled = True
                status = "cancelled"
                tool_task.cancel()
            else:
                # Neither fired — asyncio.wait returned due to timeout.
                self.tool_timeout_count += 1
                tool_task.cancel()
                output = f"[Tool execution timed out after {self.tool_timeout_s:.0f}s]"
                status = "timeout"
        finally:
            cancel_waiter.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await cancel_waiter
            if not tool_task.done():
                tool_task.cancel()
                await asyncio.gather(tool_task, return_exceptions=True)
        duration_ms = (tool_loop.time() - started) * 1000.0
        return _ToolRunResult(output=output, duration_ms=duration_ms), status, exc, local_cancelled

    def _build_done_event(self, state: _ChatState) -> "DoneEvent":
        if state.cancelled:
            stop_reason = "cancelled"
        elif state.stop_reason:
            stop_reason = state.stop_reason
        elif state.context_forced_answer:
            stop_reason = "context_full"
        elif state.denied_tool_calls:
            stop_reason = "denied"
        else:
            stop_reason = "complete"
        return DoneEvent(
            prompt_tokens=state.total_prompt_tokens,
            completion_tokens=state.total_completion_tokens,
            total_tokens=state.total_prompt_tokens + state.total_completion_tokens,
            cache_creation_tokens=state.total_cache_creation,
            cache_read_tokens=state.total_cache_read,
            stop_reason=stop_reason,
            denied_tool_calls=state.denied_tool_calls,
            rounds=list(state.round_stats),
            recovered_from_length=state.recovered_from_length,
        )

    async def close(self):
        if self._owns_provider:
            await self._provider.close()


@dataclass
class _ToolRunResult:
    """Result from :meth:`ChatEngine._run_one_tool`."""
    output: str
    duration_ms: float
