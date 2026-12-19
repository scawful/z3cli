"""Provider abstraction for LLM completion backends.

A Provider handles the wire-format details of streaming chat completions
from a specific LLM backend (local OpenAI-compatible, Anthropic, etc.).
The ChatEngine uses providers to decouple its tool-loop orchestration
from the specifics of any single API.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import AsyncGenerator, Protocol
from urllib.parse import urlparse

import httpx

_IMAGE_MIME_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


def encode_image_content_part(path: Path, *, max_bytes: int = 4 * 1024 * 1024) -> dict:
    """Encode a local image file as an OpenAI-compatible `image_url` content block."""
    resolved = Path(path).expanduser()
    if not resolved.is_file():
        raise ValueError(f"Image file not found: {resolved}")
    ext = resolved.suffix.lower()
    mime = _IMAGE_MIME_TYPES.get(ext)
    if not mime:
        raise ValueError(f"Unsupported image extension {ext!r}; expected {sorted(_IMAGE_MIME_TYPES)}")
    raw = resolved.read_bytes()
    if len(raw) > max_bytes:
        raise ValueError(f"Image exceeds max_bytes limit ({len(raw)} > {max_bytes}): {resolved.name}")
    encoded = base64.b64encode(raw).decode("ascii")
    return {
        "type": "image_url",
        "image_url": {"url": f"data:{mime};base64,{encoded}"},
    }


# ---------------------------------------------------------------------------
# Completion primitives shared across all providers
# ---------------------------------------------------------------------------

@dataclass
class ContentDelta:
    """A chunk of streaming content from the model."""
    text: str = ""
    thinking: str = ""
    reasoning: str = ""


@dataclass
class ToolCallDelta:
    """Accumulated tool call from the model's response."""
    id: str = ""
    name: str = ""
    arguments: str = ""


@dataclass
class CompletionChunk:
    """A single streaming chunk from a provider.

    Providers yield these; the engine interprets them.
    """
    content: ContentDelta | None = None
    tool_calls: list[ToolCallDelta] | None = None
    usage: "UsageInfo | None" = None
    stop_reason: str | None = None  # "end_turn", "tool_use", "max_tokens", etc.


@dataclass
class UsageInfo:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cache_creation_tokens: int = 0
    cache_read_tokens: int = 0


@dataclass
class CompletionRequest:
    """Provider-agnostic request for a streaming completion."""
    model_id: str
    messages: list[dict]
    system: str = ""
    temperature: float = 0.3
    max_tokens: int = 2048
    tools: list[dict] | None = None
    tool_choice: str = "auto"
    stream: bool = True
    # Provider-specific hint: enable prompt caching (Anthropic) for
    # system prompt + tool list. No-op for other providers.
    prompt_cache: bool = True
    # Qwen3/Qwen3.5 hard non-thinking switch for OpenAI-compatible chat
    # templates that support assistant prefill continuation. This avoids
    # generating hidden reasoning tokens when a model profile opts out.
    disable_reasoning_prefill: bool = False
    # Per-request override to suppress thinking via backend request kwargs
    # without altering existing assistant-prefill behavior on callers.
    thinking_enabled: bool | None = None


@dataclass
class CompletionResult:
    """Final accumulated result after streaming completes."""
    content: str = ""
    thinking: str = ""
    tool_calls: list[ToolCallDelta] = field(default_factory=list)
    usage: UsageInfo = field(default_factory=UsageInfo)
    stop_reason: str = ""


@dataclass
class CompletionResponse:
    """Single non-streaming completion result returned by `/v1/completions`."""
    text: str = ""
    finish_reason: str = ""
    usage: UsageInfo = field(default_factory=UsageInfo)


# ---------------------------------------------------------------------------
# Provider protocol
# ---------------------------------------------------------------------------

class Provider(Protocol):
    """Backend-agnostic interface for streaming LLM completions."""

    @property
    def name(self) -> str:
        """Short identifier: 'local', 'anthropic', 'openai'."""
        ...

    async def stream(
        self,
        request: CompletionRequest,
    ) -> AsyncGenerator[CompletionChunk, None]:
        """Stream completion chunks from the backend."""
        ...
        yield  # type: ignore[misc]

    async def check_connection(self) -> bool:
        """Return True if the backend is reachable."""
        ...

    async def close(self) -> None:
        """Release underlying resources."""
        ...


# ---------------------------------------------------------------------------
# LocalProvider — OpenAI-compatible (LM Studio, llama.cpp, Ollama)
# ---------------------------------------------------------------------------

class LocalProvider:
    """Provider for local OpenAI-compatible endpoints.

    Handles the SSE streaming format used by LM Studio, llama.cpp,
    and Ollama's OpenAI-compatible API.
    """

    def __init__(self, api_base: str, timeout: float = 300.0, *, seed: int | None = None):
        self.set_seed(seed)
        self._api_base = api_base.rstrip("/")
        self._client = httpx.AsyncClient(
            base_url=self._api_base, timeout=timeout,
        )

    @property
    def name(self) -> str:
        return "local"

    def set_seed(self, seed: int | None) -> None:
        if seed is not None and type(seed) is not int:
            raise ValueError("Local provider seed must be an integer or None")
        self._seed = seed

    async def stream(
        self,
        request: CompletionRequest,
    ) -> AsyncGenerator[CompletionChunk, None]:
        payload: dict = {
            "model": request.model_id,
            "messages": self._build_messages(request),
            "temperature": request.temperature,
            "max_tokens": request.max_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if self._seed is not None:
            payload["seed"] = self._seed
        if request.disable_reasoning_prefill or request.thinking_enabled is False:
            # LM Studio uses reasoning_effort="none"; llama-server --jinja uses chat_template_kwargs.
            payload["reasoning_effort"] = "none"
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        if request.prompt_cache:
            # Used by llama.cpp server for KV prefix reuse; ignored by backends without it.
            payload["cache_prompt"] = True
        if request.tools:
            payload["tools"] = request.tools
            payload["tool_choice"] = request.tool_choice

        async with self._client.stream(
            "POST", "/chat/completions", json=payload,
        ) as resp:
            if resp.status_code != 200:
                body = (await resp.aread()).decode(errors="replace")[:300]
                raise ProviderError(f"API {resp.status_code}: {body}")

            # Accumulate tool call deltas across SSE chunks
            tool_calls: dict[int, ToolCallDelta] = {}

            async for line in resp.aiter_lines():
                if not line.startswith("data: "):
                    continue
                data_str = line[6:]
                if data_str.strip() == "[DONE]":
                    break

                try:
                    chunk = json.loads(data_str)
                except json.JSONDecodeError:
                    continue

                # Parse usage (OpenAI prompt_tokens_details.cached_tokens or llama.cpp timings.cache_n)
                usage_info = None
                raw_usage = chunk.get("usage")
                raw_timings = chunk.get("timings")
                timings_cache = int(raw_timings.get("cache_n", 0) or 0) if isinstance(raw_timings, dict) else 0
                if isinstance(raw_usage, dict):
                    details = raw_usage.get("prompt_tokens_details")
                    cached = int(details.get("cached_tokens", 0) or 0) if isinstance(details, dict) else 0
                    usage_info = UsageInfo(
                        prompt_tokens=raw_usage.get("prompt_tokens", 0),
                        completion_tokens=raw_usage.get("completion_tokens", 0),
                        cache_read_tokens=cached or timings_cache,
                    )
                elif timings_cache:
                    usage_info = UsageInfo(cache_read_tokens=timings_cache)

                choices = chunk.get("choices", [])
                if not choices:
                    if usage_info:
                        yield CompletionChunk(usage=usage_info)
                    continue

                delta = choices[0].get("delta", {})
                finish_reason = choices[0].get("finish_reason")

                # Content deltas
                content_delta = None
                text = delta.get("content", "")
                reasoning = delta.get("reasoning_content", "")
                if text or reasoning:
                    content_delta = ContentDelta(
                        text=text or "",
                        reasoning=reasoning or "",
                    )

                # Tool call deltas — accumulate across chunks
                tc_deltas = None
                if delta.get("tool_calls"):
                    for tc in delta["tool_calls"]:
                        idx = tc.get("index", 0)
                        if idx not in tool_calls:
                            tool_calls[idx] = ToolCallDelta()
                        entry = tool_calls[idx]
                        if tc.get("id"):
                            entry.id = tc["id"]
                        fn = tc.get("function", {})
                        if fn.get("name"):
                            entry.name = fn["name"]
                        if fn.get("arguments") is not None:
                            entry.arguments += fn["arguments"]

                # Yield chunk
                yield CompletionChunk(
                    content=content_delta,
                    tool_calls=None,  # accumulated, emitted at end
                    usage=usage_info,
                    stop_reason=finish_reason,
                )

            # Emit accumulated tool calls at stream end
            if tool_calls:
                yield CompletionChunk(
                    tool_calls=[tool_calls[i] for i in sorted(tool_calls)],
                    stop_reason="tool_use",
                )

    async def check_connection(self) -> bool:
        try:
            resp = await self._client.get("/models", timeout=5.0)
            return resp.status_code == 200
        except Exception:
            return False

    async def close(self) -> None:
        await self._client.aclose()

    async def warm_prefix(
        self,
        *,
        model_id: str,
        system: str,
        tools: list[dict] | None = None,
        timeout: float = 30.0,
    ) -> dict:
        """Warm the backend KV cache on a frozen system prefix without raising on offline endpoints."""
        t0 = time.monotonic()
        payload: dict = {
            "model": model_id,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": "ping"},
            ],
            "max_tokens": 1,
            "temperature": 0.0,
            "stream": False,
            "cache_prompt": True,
        }
        if tools:
            payload["tools"] = tools
        try:
            resp = await self._client.post("/chat/completions", json=payload, timeout=timeout)
            elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
            if resp.status_code != 200:
                return {
                    "ok": False,
                    "model_id": model_id,
                    "error": f"API {resp.status_code}: {resp.text[:240]}",
                    "elapsed_ms": elapsed_ms,
                }
            data = resp.json() if resp.content else {}
            raw_usage = data.get("usage") if isinstance(data, dict) else {}
            raw_timings = data.get("timings") if isinstance(data, dict) else {}
            details = raw_usage.get("prompt_tokens_details") if isinstance(raw_usage, dict) else None
            cached_tokens = int(details.get("cached_tokens", 0) or 0) if isinstance(details, dict) else 0
            timings_cache = int(raw_timings.get("cache_n", 0) or 0) if isinstance(raw_timings, dict) else 0
            prompt_tokens = int(raw_usage.get("prompt_tokens", 0) or 0) if isinstance(raw_usage, dict) else 0
            return {
                "ok": True,
                "model_id": model_id,
                "prompt_tokens": prompt_tokens,
                "cache_read_tokens": cached_tokens or timings_cache,
                "elapsed_ms": elapsed_ms,
            }
        except Exception as exc:
            elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
            return {
                "ok": False,
                "model_id": model_id,
                "error": str(exc) or exc.__class__.__name__,
                "elapsed_ms": elapsed_ms,
            }

    async def complete(
        self,
        *,
        model_id: str,
        prompt: str,
        max_tokens: int = 96,
        temperature: float = 0.1,
        stop: list[str] | None = None,
        timeout: float | None = None,
    ) -> CompletionResponse:
        """Single non-streaming completion via the OpenAI-compatible `/completions` endpoint.

        Used for FIM autocomplete by the vscode-z3cli extension cold path.
        Callers are expected to pass an already-formatted FIM prompt; see
        `core.fim.build_fim_prompt`.
        """
        payload: dict = {
            "model": model_id,
            "prompt": prompt,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": False,
        }
        if self._seed is not None:
            payload["seed"] = self._seed
        if stop:
            payload["stop"] = stop
        request_kwargs: dict = {}
        if timeout is not None:
            request_kwargs["timeout"] = timeout
        resp = await self._client.post("/completions", json=payload, **request_kwargs)
        if resp.status_code != 200:
            body = resp.text[:300]
            raise ProviderError(f"completion {resp.status_code}: {body}")
        data = resp.json()
        choices = data.get("choices") or []
        first = choices[0] if isinstance(choices, list) and choices else {}
        text = first.get("text") if isinstance(first, dict) else ""
        finish = first.get("finish_reason") if isinstance(first, dict) else ""
        usage_raw = data.get("usage") if isinstance(data, dict) else None
        usage = UsageInfo()
        if isinstance(usage_raw, dict):
            usage = UsageInfo(
                prompt_tokens=int(usage_raw.get("prompt_tokens", 0) or 0),
                completion_tokens=int(usage_raw.get("completion_tokens", 0) or 0),
            )
        return CompletionResponse(
            text=text if isinstance(text, str) else "",
            finish_reason=finish if isinstance(finish, str) else "",
            usage=usage,
        )

    @staticmethod
    def _build_messages(request: CompletionRequest) -> list[dict]:
        """Build the messages list, injecting system as first message."""
        msgs = list(request.messages)
        if request.system:
            if msgs and msgs[0].get("role") == "system":
                msgs[0] = {**msgs[0], "content": request.system}
            else:
                msgs.insert(0, {"role": "system", "content": request.system})
        if request.disable_reasoning_prefill:
            prefill = "<think>\n\n</think>\n\n"
            if not msgs or msgs[-1].get("role") != "assistant" or msgs[-1].get("content") != prefill:
                msgs.append({"role": "assistant", "content": prefill})
        return msgs


# ---------------------------------------------------------------------------
# SSHOpenAIProvider — remote OpenAI-compatible endpoint over SSH
# ---------------------------------------------------------------------------

class SSHOpenAIProvider:
    """Provider for local-only remote OpenAI APIs reachable through SSH.

    This is intentionally non-streaming. It exists for cases where the model is
    already loaded on a remote workstation but local `ssh -L` forwarding is not
    available. The remote side only needs `curl`.

    API base format:
      ssh://medical-mechanica/127.0.0.1:1234/v1
    """

    _MAX_INLINE_POST_BYTES = 4096

    def __init__(self, api_base: str, timeout: float = 300.0):
        self._api_base = api_base.rstrip("/")
        self._ssh_host, self._remote_api_base = self._parse_api_base(api_base)
        self._timeout = max(1.0, float(timeout))

    @property
    def name(self) -> str:
        return "ssh-openai"

    async def stream(
        self,
        request: CompletionRequest,
    ) -> AsyncGenerator[CompletionChunk, None]:
        payload: dict = {
            "model": request.model_id,
            "messages": LocalProvider._build_messages(request),
            "temperature": request.temperature,
            "max_tokens": request.max_tokens,
            "stream": False,
        }
        if request.disable_reasoning_prefill or request.thinking_enabled is False:
            payload["reasoning_effort"] = "none"
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        if request.tools:
            payload["tools"] = request.tools
            payload["tool_choice"] = request.tool_choice

        result = await self._post_json("/chat/completions", payload)
        choices = result.get("choices") if isinstance(result, dict) else []
        choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
        message = choice.get("message") if isinstance(choice, dict) else {}
        message = message if isinstance(message, dict) else {}

        text = message.get("content") if isinstance(message.get("content"), str) else ""
        reasoning = message.get("reasoning_content") if isinstance(message.get("reasoning_content"), str) else ""
        if text or reasoning:
            yield CompletionChunk(
                content=ContentDelta(text=text or "", reasoning=reasoning or ""),
            )

        tool_calls: list[ToolCallDelta] = []
        raw_tool_calls = message.get("tool_calls")
        if isinstance(raw_tool_calls, list):
            for raw_call in raw_tool_calls:
                if not isinstance(raw_call, dict):
                    continue
                fn = raw_call.get("function")
                fn = fn if isinstance(fn, dict) else {}
                name = fn.get("name") if isinstance(fn.get("name"), str) else ""
                if not name:
                    continue
                arguments = fn.get("arguments")
                tool_calls.append(
                    ToolCallDelta(
                        id=str(raw_call.get("id") or ""),
                        name=name,
                        arguments=arguments if isinstance(arguments, str) else "",
                    )
                )
        if tool_calls:
            yield CompletionChunk(tool_calls=tool_calls, stop_reason="tool_use")

        raw_usage = result.get("usage") if isinstance(result, dict) else {}
        usage_info = None
        if isinstance(raw_usage, dict):
            usage_info = UsageInfo(
                prompt_tokens=int(raw_usage.get("prompt_tokens", 0) or 0),
                completion_tokens=int(raw_usage.get("completion_tokens", 0) or 0),
            )
        yield CompletionChunk(
            usage=usage_info,
            stop_reason=str(choice.get("finish_reason") or "stop"),
        )

    async def check_connection(self) -> bool:
        try:
            await self._get_json("/models", timeout=10.0)
            return True
        except Exception:
            return False

    async def list_model_ids(self) -> list[str]:
        result = await self._get_json("/models", timeout=10.0)
        data = result.get("data") if isinstance(result, dict) else []
        ids: list[str] = []
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict) and isinstance(item.get("id"), str):
                    ids.append(item["id"])
        return ids

    async def close(self) -> None:
        return None

    @staticmethod
    def _parse_api_base(api_base: str) -> tuple[str, str]:
        parsed = urlparse(api_base)
        if parsed.scheme not in {"ssh", "ssh+http"} or not parsed.netloc:
            raise ProviderError(
                "SSH API base must look like ssh://host/127.0.0.1:1234/v1"
            )
        remote_path = parsed.path.lstrip("/")
        if not remote_path:
            remote_path = "127.0.0.1:1234/v1"
        return parsed.netloc, f"http://{remote_path}".rstrip("/")

    async def _get_json(self, path: str, *, timeout: float | None = None) -> dict:
        return await self._run_remote_curl("GET", path, None, timeout=timeout)

    async def _post_json(self, path: str, payload: dict) -> dict:
        return await self._run_remote_curl("POST", path, payload, timeout=self._timeout)

    async def _run_remote_curl(
        self,
        method: str,
        path: str,
        payload: dict | None,
        *,
        timeout: float | None = None,
    ) -> dict:
        request_timeout = max(1.0, float(timeout or self._timeout))
        url = f"{self._remote_api_base.rstrip('/')}/{path.lstrip('/')}"
        curl_timeout = max(1, int(request_timeout))
        remote_command, stdin = self._build_remote_curl_command(
            method,
            url,
            payload,
            curl_timeout,
        )

        proc = await asyncio.create_subprocess_exec(
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=5",
            self._ssh_host,
            remote_command,
            stdin=asyncio.subprocess.PIPE if stdin is not None else None,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(stdin),
                timeout=request_timeout + 5.0,
            )
        except asyncio.TimeoutError as exc:
            proc.kill()
            with contextlib.suppress(Exception):
                await proc.wait()
            raise ProviderError(f"SSH OpenAI request timed out after {request_timeout:.0f}s") from exc

        if proc.returncode != 0:
            detail = stderr.decode("utf-8", errors="replace").strip()
            if not detail:
                detail = stdout.decode("utf-8", errors="replace").strip()
            raise ProviderError(detail or "SSH OpenAI request failed")

        raw = stdout.decode("utf-8", errors="replace").strip()
        try:
            value = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ProviderError(f"SSH OpenAI endpoint returned non-JSON output: {raw[:300]}") from exc
        if not isinstance(value, dict):
            raise ProviderError("SSH OpenAI endpoint returned a non-object JSON payload")
        if value.get("error"):
            raise ProviderError(json.dumps(value.get("error"), ensure_ascii=True))
        return value

    def _build_remote_curl_command(
        self,
        method: str,
        url: str,
        payload: dict | None,
        curl_timeout: int,
    ) -> tuple[str, bytes | None]:
        if method.upper() != "POST":
            return f'cmd /c curl.exe -sS --max-time {curl_timeout} "{url}"', None

        body = json.dumps(
            payload or {},
            ensure_ascii=True,
            separators=(",", ":"),
        ).encode("utf-8")
        if len(body) <= self._MAX_INLINE_POST_BYTES:
            encoded = base64.b64encode(body).decode("ascii")
            return (
                'powershell -NoProfile -Command '
                f'"$b=\'{encoded}\'; '
                '$json=[System.Text.Encoding]::UTF8.GetString('
                '[System.Convert]::FromBase64String($b)); '
                f'$json | curl.exe -sS --max-time {curl_timeout} '
                "-H 'Content-Type: application/json' --data-binary '@-' "
                f"'{url}'\""
            ), None

        return (
            f'cmd /c curl.exe -sS --max-time {curl_timeout} '
            f'-H "Content-Type: application/json" --data-binary @- "{url}"'
        ), body


# ---------------------------------------------------------------------------
# AnthropicProvider — Claude API (/v1/messages)
# ---------------------------------------------------------------------------

# Claude models that reject temperature/top_p/top_k with HTTP 400.
ANTHROPIC_NO_SAMPLING_MODEL_PREFIXES = (
    "claude-opus-5",
    "claude-sonnet-5",
    "claude-fable-5",
    "claude-opus-4-7",
    "claude-opus-4-8",
)


class AnthropicProvider:
    """Provider for the Anthropic Messages API.

    Uses the Anthropic Python SDK if available, otherwise falls back
    to raw httpx against the REST API.

    Handles:
    - Native thinking blocks (extended thinking)
    - tool_use content blocks (no XML parsing needed)
    - Prompt caching via cache_control headers
    - Streaming server-sent events
    """

    def __init__(
        self,
        api_key: str | None = None,
        api_base: str = "https://api.anthropic.com",
        timeout: float = 300.0,
        default_model: str = "claude-sonnet-5",
    ):
        self._api_key = api_key or os.environ.get("ANTHROPIC_API_KEY", "")
        self._api_base = api_base.rstrip("/")
        self._default_model = default_model
        self._client = httpx.AsyncClient(
            base_url=self._api_base,
            timeout=timeout,
            headers={
                "x-api-key": self._api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
        )

    @property
    def name(self) -> str:
        return "anthropic"

    async def stream(
        self,
        request: CompletionRequest,
    ) -> AsyncGenerator[CompletionChunk, None]:
        model = request.model_id or self._default_model
        payload: dict = {
            "model": model,
            "messages": self._convert_messages(request.messages),
            "max_tokens": request.max_tokens,
            "stream": True,
        }
        if not model.startswith(ANTHROPIC_NO_SAMPLING_MODEL_PREFIXES):
            payload["temperature"] = request.temperature
        if request.system:
            payload["system"] = self._build_system(request.system, request.prompt_cache)
        if request.tools:
            payload["tools"] = self._convert_tools(request.tools, request.prompt_cache)
            payload["tool_choice"] = {"type": request.tool_choice}

        # Accumulate tool calls from content_block events
        active_tool: ToolCallDelta | None = None
        pending_tools: list[ToolCallDelta] = []

        async with self._client.stream(
            "POST", "/v1/messages", json=payload,
        ) as resp:
            if resp.status_code != 200:
                body = (await resp.aread()).decode(errors="replace")[:500]
                raise ProviderError(f"Anthropic API {resp.status_code}: {body}")

            async for line in resp.aiter_lines():
                if not line.startswith("data: "):
                    continue
                data_str = line[6:].strip()
                if not data_str:
                    continue

                try:
                    event = json.loads(data_str)
                except json.JSONDecodeError:
                    continue

                event_type = event.get("type", "")

                # --- content_block_start: new text or tool_use block ---
                if event_type == "content_block_start":
                    block = event.get("content_block", {})
                    if block.get("type") == "tool_use":
                        active_tool = ToolCallDelta(
                            id=block.get("id", ""),
                            name=block.get("name", ""),
                            arguments="",
                        )

                # --- content_block_delta: streaming content ---
                elif event_type == "content_block_delta":
                    delta = event.get("delta", {})
                    delta_type = delta.get("type", "")

                    if delta_type == "text_delta":
                        yield CompletionChunk(
                            content=ContentDelta(text=delta.get("text", "")),
                        )

                    elif delta_type == "thinking_delta":
                        yield CompletionChunk(
                            content=ContentDelta(thinking=delta.get("thinking", "")),
                        )

                    elif delta_type == "input_json_delta" and active_tool:
                        active_tool.arguments += delta.get("partial_json", "")

                # --- content_block_stop: finalize tool call ---
                elif event_type == "content_block_stop":
                    if active_tool:
                        pending_tools.append(active_tool)
                        active_tool = None

                # --- message_delta: stop reason + output tokens ---
                elif event_type == "message_delta":
                    delta = event.get("delta", {})
                    usage_data = event.get("usage", {})
                    yield CompletionChunk(
                        stop_reason=delta.get("stop_reason"),
                        usage=UsageInfo(
                            completion_tokens=usage_data.get("output_tokens", 0),
                        ),
                    )

                # --- message_start: input token count ---
                elif event_type == "message_start":
                    msg = event.get("message", {})
                    usage_data = msg.get("usage", {})
                    if usage_data:
                        yield CompletionChunk(
                            usage=UsageInfo(
                                prompt_tokens=usage_data.get("input_tokens", 0),
                                cache_creation_tokens=usage_data.get(
                                    "cache_creation_input_tokens", 0,
                                ),
                                cache_read_tokens=usage_data.get(
                                    "cache_read_input_tokens", 0,
                                ),
                            ),
                        )

        # Emit accumulated tool calls
        if pending_tools:
            yield CompletionChunk(
                tool_calls=pending_tools,
                stop_reason="tool_use",
            )

    async def check_connection(self) -> bool:
        if not self._api_key:
            return False
        try:
            # Anthropic doesn't have a /models endpoint; use a minimal
            # messages request to validate the key.
            resp = await self._client.post(
                "/v1/messages",
                json={
                    "model": self._default_model,
                    "max_tokens": 1,
                    "messages": [{"role": "user", "content": "ping"}],
                },
                timeout=10.0,
            )
            return resp.status_code == 200
        except Exception:
            return False

    async def close(self) -> None:
        await self._client.aclose()

    # -- Message format conversion -------------------------------------------

    @staticmethod
    def _convert_messages(messages: list[dict]) -> list[dict]:
        """Convert OpenAI-format messages to Anthropic format.

        Anthropic messages API:
        - No 'system' role in messages (handled via top-level 'system' param)
        - tool results use role='user' with tool_result content blocks
        - assistant tool_calls become tool_use content blocks
        """
        result: list[dict] = []
        for msg in messages:
            role = msg.get("role", "")

            # Skip system messages (handled separately)
            if role == "system":
                continue

            # Tool results → user message with tool_result content block
            if role == "tool":
                result.append({
                    "role": "user",
                    "content": [{
                        "type": "tool_result",
                        "tool_use_id": msg.get("tool_call_id", ""),
                        "content": msg.get("content", ""),
                    }],
                })
                continue

            # Assistant messages with tool_calls → tool_use content blocks
            if role == "assistant" and msg.get("tool_calls"):
                content_blocks: list[dict] = []
                text = msg.get("content")
                if text:
                    content_blocks.append({"type": "text", "text": text})
                for tc in msg["tool_calls"]:
                    fn = tc.get("function", {})
                    args_str = fn.get("arguments", "{}")
                    try:
                        args = json.loads(args_str) if isinstance(args_str, str) else args_str
                    except json.JSONDecodeError:
                        args = {}
                    content_blocks.append({
                        "type": "tool_use",
                        "id": tc.get("id", ""),
                        "name": fn.get("name", ""),
                        "input": args,
                    })
                result.append({"role": "assistant", "content": content_blocks})
                continue

            # Regular user/assistant messages
            result.append({
                "role": role,
                "content": msg.get("content", ""),
            })

        return result

    @staticmethod
    def _build_system(system: str, prompt_cache: bool) -> str | list[dict]:
        """Build the system parameter. When prompt_cache is True, wrap as a
        content block with ``cache_control`` so the whole system prompt
        becomes a cacheable prefix.

        Subsequent requests with the same system prompt read from cache
        at ~10% of the original token cost.
        """
        if not prompt_cache:
            return system
        return [
            {
                "type": "text",
                "text": system,
                "cache_control": {"type": "ephemeral"},
            }
        ]

    @staticmethod
    def _convert_tools(openai_tools: list[dict], prompt_cache: bool = False) -> list[dict]:
        """Convert OpenAI function-calling tool schemas to Anthropic format.

        When ``prompt_cache`` is True, attaches ``cache_control`` to the
        final tool. Anthropic caches everything *up to and including* the
        marked block, so marking the last tool caches the entire tool list
        as a prefix alongside the system prompt.
        """
        anthropic_tools: list[dict] = []
        for tool in openai_tools:
            fn = tool.get("function", {})
            anthropic_tools.append({
                "name": fn.get("name", ""),
                "description": fn.get("description", ""),
                "input_schema": fn.get("parameters", {"type": "object"}),
            })
        if prompt_cache and anthropic_tools:
            last = anthropic_tools[-1]
            anthropic_tools[-1] = {**last, "cache_control": {"type": "ephemeral"}}
        return anthropic_tools


# ---------------------------------------------------------------------------
# OpenAI Cloud Provider — for GPT-4o, o3, etc.
# ---------------------------------------------------------------------------

class OpenAICloudProvider:
    """Provider for the OpenAI Chat Completions API (cloud).

    Same SSE format as LocalProvider but pointed at api.openai.com
    with API key auth. Kept separate so we can add OpenAI-specific
    features (structured outputs, reasoning tokens) later.
    """

    def __init__(
        self,
        api_key: str | None = None,
        api_base: str = "https://api.openai.com/v1",
        timeout: float = 300.0,
        default_model: str = "gpt-5.6-sol",
    ):
        self._api_key = api_key or os.environ.get("OPENAI_API_KEY", "")
        self._api_base = api_base.rstrip("/")
        self._default_model = default_model
        self._local = LocalProvider(api_base=self._api_base, timeout=timeout)
        # Patch in auth header
        self._local._client = httpx.AsyncClient(
            base_url=self._api_base,
            timeout=timeout,
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
            },
        )

    @property
    def name(self) -> str:
        return "openai"

    async def stream(
        self,
        request: CompletionRequest,
    ) -> AsyncGenerator[CompletionChunk, None]:
        # reasoning_content is a local-template field; the cloud API does not take it back.
        if any("reasoning_content" in m for m in request.messages):
            request = replace(request, messages=[
                {k: v for k, v in m.items() if k != "reasoning_content"} for m in request.messages
            ])
        if not request.model_id:
            request = replace(request, model_id=self._default_model)
        async for chunk in self._local.stream(request):
            yield chunk

    async def check_connection(self) -> bool:
        if not self._api_key:
            return False
        return await self._local.check_connection()

    async def close(self) -> None:
        await self._local.close()


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

class ProviderError(Exception):
    """Raised when a provider encounters an unrecoverable error."""


# Valid provider names for config validation
VALID_PROVIDERS = {"studio", "ollama", "llamacpp", "anthropic", "openai"}


def create_provider(
    provider_name: str,
    api_base: str = "",
    api_key: str = "",
    default_model: str = "",
    timeout: float = 300.0,
) -> Provider:
    """Create a Provider instance from a provider name and config.

    Args:
        provider_name: One of 'studio', 'ollama', 'llamacpp', 'anthropic', 'openai'.
        api_base: Base URL for the API endpoint.
        api_key: API key for cloud providers.
        default_model: Default model ID if not specified per-request.
        timeout: HTTP timeout in seconds.
    """
    if provider_name in ("studio", "ollama", "llamacpp"):
        if not api_base:
            api_base = "http://127.0.0.1:1234/v1"
        if api_base.startswith(("ssh://", "ssh+http://")):
            return SSHOpenAIProvider(api_base=api_base, timeout=timeout)
        return LocalProvider(api_base=api_base, timeout=timeout)

    if provider_name == "anthropic":
        return AnthropicProvider(
            api_key=api_key,
            api_base=api_base or "https://api.anthropic.com",
            timeout=timeout,
            default_model=default_model or "claude-sonnet-5",
        )

    if provider_name == "openai":
        return OpenAICloudProvider(
            api_key=api_key,
            api_base=api_base or "https://api.openai.com/v1",
            timeout=timeout,
            default_model=default_model or "gpt-5.6-sol",
        )

    raise ValueError(f"Unknown provider: {provider_name!r} (valid: {VALID_PROVIDERS})")
