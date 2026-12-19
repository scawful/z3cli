#!/usr/bin/env python3
"""Deterministic harness capability eval runner for z3cli.

Validates z3cli's core harness guarantees offline using temp fixtures and mock
transports/runners, plus optional ``--live`` Mac host probes for AFS, skills,
and installed frontier CLI surfaces (``agy``, ``claude``, ``codex``).
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import traceback
from typing import Any
from unittest.mock import patch

import httpx

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from app import workbench  # noqa: E402
from app.headless import EXIT_ANSWERED, run_headless  # noqa: E402
from app.runtime import resolve_model_name  # noqa: E402
from app.serve import ServeState, parse_serve_args  # noqa: E402
from app.tooling import wrap_bridge_for_model  # noqa: E402
from app.turn_runner import _resolve_chat_images, handle_chat  # noqa: E402
from core import config as config_mod  # noqa: E402
from core.afs_context import compose_warm_prefix  # noqa: E402
from core.config import ModelConfig, Z3UI_MODEL_ORDER, load_registry  # noqa: E402
from core.engine import (  # noqa: E402
    ChatEngine,
    _truncate_tool_result,
    DoneEvent,
    TextEvent,
    ToolResultEvent,
)
from core.provider import (  # noqa: E402
    CompletionChunk,
    CompletionRequest,
    ContentDelta,
    LocalProvider,
    ToolCallDelta,
    encode_image_content_part,
)
from core.session import Session  # noqa: E402
from core.tool_bridge import CompositeBridge, ReadOnlyBridge  # noqa: E402
from protocol.afs_skills_bridge import AfsSkillsBridge  # noqa: E402
from protocol.frontier_cli_bridge import (  # noqa: E402
    FrontierCLIBridge,
    discover_frontier_surfaces,
)

DEFAULT_PACK = REPO_ROOT / "evals" / "z3cli_harness_eval_v1.jsonl"
DEFAULT_ORACLE_WORKSPACE = Path(os.environ.get("Z3CLI_WORKSPACE") or (Path.home() / "src/hobby/oracle-of-secrets")).expanduser()

# Tiny valid 1x1 PNG (67 bytes) for offline multimodal attachment checks.
_TINY_PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def load_eval_pack(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line_no, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        stripped = raw.strip()
        if not stripped:
            continue
        row = json.loads(stripped)
        if not isinstance(row, dict) or not row.get("id") or not row.get("kind"):
            raise ValueError(f"{path}:{line_no}: eval row must include 'id' and 'kind'")
        rows.append(row)
    if not rows:
        raise ValueError(f"{path}: empty eval pack")
    return rows


def _make_sample_skills(root: Path) -> Path:
    skills_dir = root / ".skills"
    s1 = skills_dir / "oos-asm-quality"
    s1.mkdir(parents=True)
    (s1 / "SKILL.md").write_text(
        "---\nname: oos-asm-quality\ndescription: 65816 ASM review checklist.\n---\n\nAlways balance PHP/PLP.\n",
        encoding="utf-8",
    )
    s2 = skills_dir / "oos-dungeon-workshop"
    s2.mkdir(parents=True)
    (s2 / "SKILL.md").write_text(
        "---\nname: oos-dungeon-workshop\ndescription: Dungeon room pipeline guide.\n---\n\nKeep Roms/ clean.\n",
        encoding="utf-8",
    )
    return skills_dir


def _assert(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


async def _eval_registry_oracle_family() -> dict[str, Any]:
    saved_defaults = config_mod.get_profile_defaults()
    saved_domain = dict(config_mod.get_domain_profiles())
    saved_mode = dict(config_mod.get_mode_profiles())
    saved_aliases = config_mod.get_registry_aliases()
    try:
        models, _ = load_registry(REPO_ROOT / "config" / "chat_registry.toml")
        expected_front = (
            "hylia",
            "zelda",
            "nayru",
            "farore",
            "oracle-orchestrator",
            "oracle-vision",
        )
        _assert(Z3UI_MODEL_ORDER[:len(expected_front)] == expected_front, f"unexpected Z3UI_MODEL_ORDER head: {Z3UI_MODEL_ORDER[:6]}")
        for slot in expected_front:
            _assert(slot in models, f"missing Oracle Family model: {slot}")
        for retired in ("din", "nayru-legacy", "navi", "oracle-legacy-14b", "hylia-legacy-v2p3", "oracle-9b-router"):
            _assert(models[retired].visibility == "hidden", f"expected {retired} hidden")
        return {"models_checked": len(expected_front), "retired_hidden": 6}
    finally:
        config_mod._PROFILE_DEFAULTS = {"domain": saved_defaults[0], "mode": saved_defaults[1]}
        config_mod._DOMAIN_PROFILES = saved_domain
        config_mod._MODE_PROFILES = saved_mode
        config_mod._MODEL_ALIAS_MAP = saved_aliases


async def _eval_registry_aliases() -> dict[str, Any]:
    saved_defaults = config_mod.get_profile_defaults()
    saved_domain = dict(config_mod.get_domain_profiles())
    saved_mode = dict(config_mod.get_mode_profiles())
    saved_aliases = config_mod.get_registry_aliases()
    try:
        models, _ = load_registry(REPO_ROOT / "config" / "chat_registry.toml")
        cases = {
            "somaria-27b": "hylia",
            "somaria": "hylia",
            "oracle-mythic": "hylia",
            "oracle-pro": "zelda",
            "oracle": "nayru",
            "oracle-fast": "farore",
            "orchestrator": "oracle-orchestrator",
            "gemma4-vision": "oracle-vision",
        }
        for alias, target in cases.items():
            resolved, matched_alias = resolve_model_name(alias, models)
            _assert(resolved == target, f"alias {alias} -> {resolved!r}, expected {target!r}")
            _assert(matched_alias == alias, f"matched_alias mismatch for {alias}: {matched_alias!r}")
        return {"aliases_verified": cases}
    finally:
        config_mod._PROFILE_DEFAULTS = {"domain": saved_defaults[0], "mode": saved_defaults[1]}
        config_mod._DOMAIN_PROFILES = saved_domain
        config_mod._MODE_PROFILES = saved_mode
        config_mod._MODEL_ALIAS_MAP = saved_aliases


async def _eval_afs_skills_list_read() -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp)
        skills_dir = _make_sample_skills(ws)
        bridge = AfsSkillsBridge(ws, skill_roots=(skills_dir,))
        all_res = json.loads(await bridge.call_tool("list_skills", {}))
        _assert(all_res["ok"] and all_res["count"] == 2, f"unexpected list_skills: {all_res}")
        filtered = json.loads(await bridge.call_tool("list_skills", {"filter": "dungeon"}))
        _assert(filtered["ok"] and filtered["count"] == 1, f"unexpected filtered list: {filtered}")
        read_res = json.loads(await bridge.call_tool("read_skill", {"name": "oos-asm-quality"}))
        _assert(read_res["ok"] and "PHP/PLP" in read_res["content"], f"unexpected read_skill: {read_res}")
        _assert(bridge.is_write_tool("read_skill") is False, "read_skill must be read-only")
        return {"skills_listed": all_res["count"], "read_skill_len": len(read_res["content"])}


async def _eval_afs_skills_traversal() -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp)
        skills_dir = _make_sample_skills(ws)
        bridge = AfsSkillsBridge(ws, skill_roots=(skills_dir,))
        for bad in ("../secret", "sub/skill", "does-not-exist", ""):
            res = json.loads(await bridge.call_tool("read_skill", {"name": bad}))
            _assert(res["ok"] is False and res.get("error"), f"expected rejection for {bad!r}: {res}")
        return {"rejected_inputs": 4}


async def _eval_afs_readonly_passthrough() -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp)
        skills_dir = _make_sample_skills(ws)
        bridge = ReadOnlyBridge(AfsSkillsBridge(ws, skill_roots=(skills_dir,)))
        with patch(
            "protocol.afs_skills_bridge.load_afs_briefing",
            return_value={
                "ok": True,
                "project": "oracle-of-secrets",
                "context_path": str(ws / ".context"),
                "total_mounts": 3,
                "summary_markdown": "Project: `oracle-of-secrets`",
            },
        ), patch(
            "protocol.afs_skills_bridge._core_afs_search",
            return_value={
                "ok": True,
                "query": "mirror",
                "mode": "text",
                "results": [{"path": "knowledge/mirror.md", "score": 1.0}],
            },
        ):
            ov = json.loads(await bridge.call_tool("afs_overview", {}))
            sr = json.loads(await bridge.call_tool("afs_search", {"query": "mirror", "limit": 2}))
        _assert(ov["ok"] and ov["project"] == "oracle-of-secrets", f"overview failed: {ov}")
        _assert(sr["ok"] and sr["count"] == 1 and sr["hits"][0]["path"] == "knowledge/mirror.md", f"search failed: {sr}")
        return {"overview_ok": True, "search_hits": sr["count"]}


async def _eval_kv_prefix_hash() -> dict[str, Any]:
    p1 = compose_warm_prefix(
        base_system="System A",
        z3cli_md="Context B",
        afs_briefing="AFS C",
        skills_index="Skills D",
    )
    p2 = compose_warm_prefix(
        base_system="System A",
        z3cli_md="Context B",
        afs_briefing="AFS C",
        skills_index="Skills D",
    )
    p3 = compose_warm_prefix(
        base_system="System A",
        z3cli_md="Context B",
        afs_briefing="AFS C",
        skills_index="Skills E",
    )
    _assert(p1["prefix_hash"] == p2["prefix_hash"], "identical inputs changed prefix hash")
    _assert(p1["prefix_hash"] != p3["prefix_hash"], "changed skills failed to invalidate hash")
    _assert(list(p1["sections"].keys()) == ["system", "z3cli_md", "afs_briefing", "skills_index"], "wrong section order")
    _assert(p1["total_tokens_est"] > 0, "expected positive token estimate")
    return {"prefix_hash": p1["prefix_hash"], "total_tokens_est": p1["total_tokens_est"]}


async def _eval_kv_provider_warm_seed() -> dict[str, Any]:
    bodies: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        bodies.append(body)
        if req.url.path.endswith("/chat/completions") and not body.get("stream"):
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": 120, "prompt_tokens_details": {"cached_tokens": 96}}},
            )
        if req.url.path.endswith("/chat/completions"):
            sse = "data: " + json.dumps({"choices": [], "timings": {"cache_n": 64}, "usage": {"prompt_tokens": 80, "completion_tokens": 4}}) + "\n\ndata: [DONE]\n\n"
            return httpx.Response(200, text=sse)
        return httpx.Response(200, json={"choices": [{"text": "fim", "finish_reason": "stop"}]})

    provider = LocalProvider("http://127.0.0.1:1/v1", seed=42)
    await provider._client.aclose()
    provider._client = httpx.AsyncClient(base_url=provider._api_base, transport=httpx.MockTransport(handler))
    try:
        warm = await provider.warm_prefix(model_id="oracle-mythic", system="Frozen")
        chunks = [c async for c in provider.stream(CompletionRequest(model_id="oracle-mythic", messages=[{"role": "user", "content": "hi"}], prompt_cache=True))]
        comp = await provider.complete(model_id="oracle-mythic", prompt="LDA ")
    finally:
        await provider.close()

    _assert(warm["ok"] and warm["cache_read_tokens"] == 96, f"warm telemetry mismatch: {warm}")
    _assert(bodies[0].get("cache_prompt") is True, "warm_prefix missing cache_prompt=True")
    _assert(bodies[1].get("seed") == 42 and bodies[1].get("cache_prompt") is True, f"stream payload mismatch: {bodies[1]}")
    _assert(bodies[2].get("seed") == 42 and comp.text == "fim", f"complete payload mismatch: {bodies[2]}")
    cache_reads = [c.usage.cache_read_tokens for c in chunks if c.usage]
    _assert(cache_reads == [64], f"expected timings.cache_n fallback [64], got {cache_reads}")
    return {"warm_cached": warm["cache_read_tokens"], "stream_cache_n": cache_reads[0]}


async def _eval_vision_turn_passthrough() -> dict[str, Any]:
    captured: list[Any] = []

    class CaptureVisionEngine:
        def cancel(self) -> None:
            return None

        async def chat(self, **kwargs):
            captured.append(kwargs["message"])
            yield TextEvent("sprite aligned")
            yield DoneEvent(prompt_tokens=10, completion_tokens=5)

    class NullSink:
        def notify(self, method: str, params=None) -> None:
            del method, params

        def respond(self, req_id: int, result=None, error=None) -> None:
            del req_id, result, error

    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp)
        img = ws / "sprite.png"
        img.write_bytes(_TINY_PNG_BYTES)
        state = ServeState()
        state.workspace = ws
        state.tools_enabled = False
        state.models = {
            "oracle-vision": ModelConfig(name="oracle-vision", model_id="gemma-4-26b", role="vision"),
        }
        state.active_model = "oracle-vision"
        state.session = Session(ws / "sessions")
        state.session.start(
            active_model="oracle-vision",
            backend="studio",
            mode="manual",
            workspace=str(ws),
            rom_path="",
            tools_enabled=False,
            broadcast_models=[],
        )
        state.get_engine = lambda _name: CaptureVisionEngine()  # type: ignore[method-assign]
        state.sink = NullSink()
        with patch("app.turn_runner.resolve_request_model_name", return_value="gemma-4-26b"):
            status, _ = await handle_chat(
                state,
                1,
                {"message": "Inspect sprite", "images": ["sprite.png"]},
                request_id="req-vis",
            )
        state.session.close()
        session_text = state.session.path.read_text(encoding="utf-8") if state.session.path else ""

    _assert(status == "success", f"expected success, got {status}")
    _assert(len(captured) == 1 and isinstance(captured[0], list), f"expected multimodal list payload: {captured}")
    _assert(captured[0][1]["type"] == "image_url" and captured[0][1]["image_url"]["url"].startswith("data:image/png;base64,"), "missing base64 PNG image_url block")
    _assert("data:image/png;base64," not in session_text, "session log should not bloat with raw base64 image data")
    return {"multimodal_parts": len(captured[0])}


async def _eval_vision_validation() -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp)
        txt = ws / "notes.txt"
        txt.write_text("not an image", encoding="utf-8")
        rejected = 0
        for target in (txt, ws / "missing.png"):
            try:
                encode_image_content_part(target)
            except ValueError:
                rejected += 1
        for bad in ("../escape.png", ".ssh/shot.png"):
            try:
                _resolve_chat_images(ws, [bad])
            except ValueError:
                rejected += 1
        _assert(rejected == 4, f"expected 4 rejections, got {rejected}")
        return {"rejected": rejected}


async def _eval_frontier_discovery_unpinned() -> dict[str, Any]:
    info = discover_frontier_surfaces(
        binary_resolver={"agy": "/bin/agy", "claude": "/bin/claude", "codex": "/opt/bin/codex"}.get
    )
    _assert(info["ok"] and info["available_names"] == ["agy", "claude", "codex"], f"unexpected discovery: {info}")
    _assert(info["preferred_default"] == "agy", f"unexpected default: {info}")
    for s in info["surfaces"]:
        _assert(s["default_mode"] == "read_only", f"bad default_mode: {s}")
        _assert(s["model_policy"] == "cli_default_unpinned", f"bad model_policy: {s}")
    _assert("read_only=true" in info["guidance"], "guidance missing read_only guidance")
    return {"surfaces": info["available_names"]}


async def _eval_frontier_argv_and_parsing() -> dict[str, Any]:
    recorded: list[list[str]] = []

    async def runner(argv: list[str], cwd: Path, env: dict[str, str], timeout_s: float):
        del cwd, env, timeout_s
        recorded.append(list(argv))
        exe = Path(argv[0]).name
        if exe == "codex":
            return 0, json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "codex answer"}}) + "\n", ""
        return 0, json.dumps({"result": f"{exe} answer"}), ""

    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp)
        bridge = FrontierCLIBridge(
            ws,
            binary_resolver={"agy": "/bin/agy", "claude": "/bin/claude", "codex": "/bin/codex"}.get,
            runner=runner,
        )
        r_agy = json.loads(await bridge.call_tool("ask_frontier_agent", {"surface": "auto", "prompt": "q1"}))
        r_cla = json.loads(await bridge.call_tool("ask_frontier_agent", {"surface": "claude", "prompt": "q2"}))
        r_cod = json.loads(await bridge.call_tool("ask_frontier_agent", {"surface": "codex", "prompt": "q3", "focus_files": ["foo.asm"]}))

    _assert(r_agy["ok"] and r_agy["surface"] == "agy" and r_agy["answer"] == "agy answer", f"agy fail: {r_agy}")
    _assert(r_cla["ok"] and r_cla["answer"] == "claude answer", f"claude fail: {r_cla}")
    _assert(r_cod["ok"] and r_cod["answer"] == "codex answer", f"codex fail: {r_cod}")
    for argv in recorded:
        _assert("--model" not in argv and "-m" not in argv, f"unexpected pinned model flag in {argv}")
        for forbidden in ("--dangerously-skip-permissions", "--allow-dangerously-skip-permissions", "--dangerously-bypass-approvals-and-sandbox", "--disable-slash-commands"):
            _assert(forbidden not in argv, f"forbidden flag {forbidden} in {argv}")
    return {"invocations": len(recorded)}


async def _eval_frontier_safety_guards() -> dict[str, Any]:
    async def timeout_runner(argv, cwd, env, timeout_s):
        del argv, cwd, env, timeout_s
        raise asyncio.TimeoutError()

    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp)
        bridge = FrontierCLIBridge(ws, binary_resolver={"agy": "/bin/agy"}.get, runner=timeout_runner)
        w = json.loads(await bridge.call_tool("ask_frontier_agent", {"prompt": "mutate", "read_only": False}))
        c = json.loads(await bridge.call_tool("ask_frontier_agent", {"prompt": "read", "focus_files": [".ssh/id_rsa"]}))
        t = json.loads(await bridge.call_tool("ask_frontier_agent", {"prompt": "hang", "timeout_s": 15}))
    _assert(not w["ok"] and "disabled" in w["error"].lower(), f"write should be blocked: {w}")
    _assert(not c["ok"] and "sensitive" in c["error"].lower(), f"credential should be blocked: {c}")
    _assert(not t["ok"] and "timed out" in t["error"].lower(), f"timeout should be captured: {t}")
    return {"guards_passed": 3}


async def _eval_headless_sampling_sigint() -> dict[str, Any]:
    captured_kwargs: list[dict[str, Any]] = []

    class CaptureEngine:
        def cancel(self) -> None:
            return None

        async def chat(self, **kwargs):
            captured_kwargs.append(kwargs)
            yield TextEvent("headless ok")
            yield DoneEvent(prompt_tokens=2, completion_tokens=2)

    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp)

        async def fake_init_state(args, *, defer_tool_bridge=False, sink=None):
            del defer_tool_bridge
            parsed = parse_serve_args(args)
            state = ServeState()
            if sink is not None:
                state.sink = sink
            state.workspace = ws
            state.tools_enabled = False
            state.temperature = float(parsed.temperature)
            state.max_tokens = int(parsed.max_tokens)
            state.backend_name = "llamacpp"
            state.llamacpp_model = "somaria-27b"
            state.models = {"somaria-27b": ModelConfig(name="somaria-27b", model_id="somaria-27b", role="eval")}
            state.active_model = "somaria-27b"
            state.session = Session(ws / "sessions")
            state.session.start(
                active_model="somaria-27b",
                backend="llamacpp",
                mode="manual",
                workspace=str(ws),
                rom_path="",
                tools_enabled=False,
                broadcast_models=[],
            )
            state.get_engine = lambda _name: CaptureEngine()  # type: ignore[method-assign]
            return state

        loop = asyncio.get_running_loop()
        out, err = io.StringIO(), io.StringIO()
        with patch.object(loop, "add_signal_handler", side_effect=NotImplementedError), patch(
            "app.serve.init_state", side_effect=fake_init_state
        ), patch("app.turn_runner.resolve_request_model_name", return_value="somaria-27b"), patch(
            "app.turn_runner._emit_request_telemetry"
        ):
            code = await run_headless(
                ["--headless", "--prompt", "hi", "--backend", "llamacpp", "--temperature", "0.65", "--max-tokens", "64"],
                stdin=io.StringIO(""),
                stdout=out,
                stderr=err,
            )

    lines = [json.loads(line) for line in out.getvalue().splitlines()]
    _assert(code == EXIT_ANSWERED, f"expected exit 0, got {code}")
    _assert(lines[-1]["method"] == "headless/result" and lines[-1]["params"]["answer"] == "headless ok", f"bad jsonl tail: {lines[-1]}")
    _assert(captured_kwargs[0]["temperature"] == 0.65 and captured_kwargs[0]["max_tokens"] == 64, f"sampling lost: {captured_kwargs[0]}")
    return {"exit_code": code, "temperature": captured_kwargs[0]["temperature"]}


async def _eval_engine_native_tool_gate() -> dict[str, Any]:
    class EchoBridge:
        tool_count = 1

        def __init__(self) -> None:
            self.calls: list[str] = []

        def get_openai_tools(self) -> list[dict]:
            return [{"type": "function", "function": {"name": "echo", "parameters": {"type": "object"}}}]

        def get_tool_server(self, name: str) -> str:
            del name
            return "fixture"

        async def call_tool(self, name: str, arguments: dict) -> str:
            del arguments
            self.calls.append(name)
            return "ok"

    class StubProvider:
        name = "local"

        def __init__(self, *, native: bool) -> None:
            self.native = native
            self.turn = 0

        async def stream(self, request):
            del request
            self.turn += 1
            if self.turn == 1 and self.native:
                yield CompletionChunk(tool_calls=[ToolCallDelta(id="1", name="echo", arguments="{}")], stop_reason="tool_use")
            elif self.turn == 1:
                yield CompletionChunk(content=ContentDelta(text='<tool_call>{"name":"echo","arguments":{}}</tool_call>'), stop_reason="stop")
            else:
                yield CompletionChunk(content=ContentDelta(text="done"), stop_reason="stop")

    b_native = EchoBridge()
    events_native = [e async for e in ChatEngine(provider=StubProvider(native=True), bridge=b_native).chat("hi", "m", use_tools=True, allow_manual_tool_calls=False)]
    b_xml = EchoBridge()
    events_xml = [e async for e in ChatEngine(provider=StubProvider(native=False), bridge=b_xml).chat("hi", "m", use_tools=True, allow_manual_tool_calls=False)]
    _assert(b_native.calls == ["echo"] and any(isinstance(e, ToolResultEvent) for e in events_native), "native call blocked unexpectedly")
    _assert(b_xml.calls == [] and not any(isinstance(e, ToolResultEvent) for e in events_xml), "XML fallback leaked through gate")
    return {"native_calls": len(b_native.calls), "xml_calls": len(b_xml.calls)}


async def _eval_workbench_rpc_dispatch() -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp)
        skills_dir = _make_sample_skills(ws)
        with patch("app.workbench.DEFAULT_SKILL_ROOTS", (skills_dir,), create=True):
            skills_res = workbench.workbench_skills({"workspace": str(ws)}, roots=(skills_dir,))
        _assert(skills_res["count"] == 2, f"workbench skills failed: {skills_res}")

        sess_dir = ws / "sessions"
        sess = Session(sess_dir)
        sess.start("oracle-mythic", "studio", "manual", str(ws), "", True, [])
        sess.close()
        sess_res = await workbench.dispatch("workbench/sessions", {"session_dir": str(sess_dir)})
        _assert(len(sess_res["sessions"]) == 1, f"workbench sessions failed: {sess_res}")

        with patch("app.workbench.load_afs_briefing", return_value={"ok": True, "summary_markdown": "Project: `test`"}):
            afs_res = await workbench.workbench_afs_context({"workspace": str(ws)}, skill_roots=(skills_dir,))
        _assert(afs_res["afs_ok"] and afs_res["skill_count"] == 2 and afs_res["prefix_hash"], f"afs_context failed: {afs_res}")

        def warm_handler(req: httpx.Request) -> httpx.Response:
            del req
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": 50, "prompt_tokens_details": {"cached_tokens": 50}}})

        def mock_factory(api_base: str) -> LocalProvider:
            p = LocalProvider(api_base)
            p._client = httpx.AsyncClient(base_url=p._api_base, transport=httpx.MockTransport(warm_handler))
            return p

        warm_res = await workbench.workbench_context_warm({"model_id": "oracle-mythic", "workspace": str(ws)}, skill_roots=(skills_dir,), provider_factory=mock_factory)
        _assert(warm_res["ok"] and warm_res["cache_read_tokens"] == 50, f"context_warm failed: {warm_res}")

        with patch("app.workbench.discover_frontier_surfaces", return_value={"ok": True, "preferred_default": "agy", "surfaces": [], "available_names": ["agy"], "guidance": "ok"}):
            fr_res = await workbench.dispatch("workbench/frontier_surfaces", {})
        _assert(fr_res["ok"] and fr_res["preferred_default"] == "agy", f"frontier_surfaces failed: {fr_res}")

        # Verify companion bridge preservation in wrap_bridge_for_model
        comp = CompositeBridge([
            AfsSkillsBridge(ws, skill_roots=(skills_dir,)),
            FrontierCLIBridge(ws, binary_resolver={"agy": "/bin/agy"}.get),
        ])
        wrapped = wrap_bridge_for_model(comp, "oracle-pro", read_only=True)
        _assert(wrapped is not None, "wrapped bridge unexpectedly None")
        wrapped_names = {t["function"]["name"] for t in wrapped.get_openai_tools()}
        _assert({"read_skill", "afs_search", "list_frontier_surfaces", "ask_frontier_agent"}.issubset(wrapped_names), f"missing companion tools on wrapped oracle-pro bridge: {wrapped_names}")
        return {"rpcs_verified": 5, "wrapped_tool_count": len(wrapped_names)}


# ---------------------------------------------------------------------------
# Engine / bridge hardening evals (scripted providers, no network)
# ---------------------------------------------------------------------------


class _ScriptedProvider:
    """Minimal provider replaying scripted rounds and recording each request."""

    name = "local"

    def __init__(self, scripts: list[list[CompletionChunk]]) -> None:
        self._scripts = list(scripts)
        self.requests: list[CompletionRequest] = []

    async def stream(self, request: CompletionRequest):
        self.requests.append(request)
        for chunk in self._scripts.pop(0) if self._scripts else []:
            yield chunk

    async def check_connection(self) -> bool:
        return True

    async def close(self) -> None:
        return None


class _RoomBridge:
    """Fake z3ed-style bridge that records executed calls."""

    _TOOLS = ("dungeon_list_sprites", "dungeon_describe_room", "workspace_write", "list_skills")

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    @property
    def tool_count(self) -> int:
        return len(self._TOOLS)

    def get_tool_server(self, name: str) -> str:
        del name
        return "z3ed"

    def get_openai_tools(self) -> list[dict]:
        return [
            {"type": "function", "function": {"name": n, "description": n, "parameters": {"type": "object", "properties": {}}}}
            for n in self._TOOLS
        ]

    async def call_tool(self, name: str, arguments: dict) -> str:
        self.calls.append((name, dict(arguments)))
        if name == "workspace_write":
            return json.dumps({"ok": True, "written": True})
        return json.dumps({"ok": True, "room": arguments.get("room"), "sprites": ["keese"]})


def _tool_round(call_id: str, name: str, args: str) -> list[CompletionChunk]:
    return [CompletionChunk(tool_calls=[ToolCallDelta(id=call_id, name=name, arguments=args)], stop_reason="tool_use")]


def _text_round(value: str) -> list[CompletionChunk]:
    return [CompletionChunk(content=ContentDelta(text=value), stop_reason="stop")]


def _think_only_round(value: str) -> list[CompletionChunk]:
    return [CompletionChunk(content=ContentDelta(reasoning=value), stop_reason="stop")]


async def _eval_engine_duplicate_tool_guard() -> dict[str, Any]:
    # 1) Identical read-only call (different whitespace) is blocked without hitting the bridge.
    bridge = _RoomBridge()
    provider = _ScriptedProvider([
        _tool_round("c1", "dungeon_list_sprites", '{"room": "0x59"}'),
        _tool_round("c2", "dungeon_list_sprites", '{ "room" : "0x59" }'),
        _text_round("Room 0x59 has one sprite."),
    ])
    events = [e async for e in ChatEngine(provider=provider, bridge=bridge).chat("inspect", "m", max_rounds=6)]
    results = [e for e in events if isinstance(e, ToolResultEvent)]
    _assert(bridge.calls == [("dungeon_list_sprites", {"room": "0x59"})], f"duplicate reached bridge: {bridge.calls}")
    _assert(len(results) == 2 and "LOOP DETECTED" in results[1].result, "duplicate call was not flagged")

    # 2) A mutating call in between invalidates the read-only duplicate cache.
    bridge2 = _RoomBridge()
    provider2 = _ScriptedProvider([
        _tool_round("c1", "dungeon_list_sprites", '{"room":"0x59"}'),
        _tool_round("c2", "workspace_write", '{"path":"a.asm"}'),
        _tool_round("c3", "dungeon_list_sprites", '{"room":"0x59"}'),
        _text_round("Verified after edit."),
    ])
    events2 = [e async for e in ChatEngine(provider=provider2, bridge=bridge2).chat("edit", "m", max_rounds=6)]
    _assert(len(bridge2.calls) == 3, f"re-read after write should execute: {bridge2.calls}")
    _assert(not any("LOOP DETECTED" in e.result for e in events2 if isinstance(e, ToolResultEvent)), "write failed to clear dup cache")
    return {"blocked_duplicates": 1, "post_write_reads": 1}


async def _eval_engine_empty_reply_recovery() -> dict[str, Any]:
    bridge = _RoomBridge()
    provider = _ScriptedProvider([
        _tool_round("c1", "dungeon_describe_room", '{"room":"0x59"}'),
        _think_only_round("Inspecting doors..."),
        _text_round("Room 0x59 has 5 doors."),
    ])
    events = [
        e async for e in ChatEngine(provider=provider, bridge=bridge).chat(
            "inspect", "m", system="You are Somaria.", thinking=True, max_rounds=1
        )
    ]
    answer = "".join(e.text for e in events if isinstance(e, TextEvent))
    done = next(e for e in events if isinstance(e, DoneEvent))
    _assert(answer == "Room 0x59 has 5 doors.", f"unexpected recovered answer: {answer!r}")
    _assert(len(provider.requests) == 3, f"expected exactly one recovery round, got {len(provider.requests)} requests")
    recovery = provider.requests[-1]
    _assert(recovery.tools is None, "recovery round must disable tools")
    _assert(recovery.thinking_enabled is False, "recovery round must disable thinking")
    _assert("Somaria" in (recovery.system or ""), "recovery round lost the base system prompt")
    _assert([r["kind"] for r in done.rounds] == ["tool", "answer", "empty_recovery"], f"round kinds: {[r['kind'] for r in done.rounds]}")
    _assert(done.stop_reason == "complete" and done.ok, f"unexpected stop: {done.stop_reason}")

    # A still-empty retry must report stop_reason=empty rather than loop forever.
    provider2 = _ScriptedProvider([
        _tool_round("c1", "dungeon_list_sprites", '{"room":"0x59"}'),
        _think_only_round("hm"),
        _think_only_round("still hm"),
    ])
    events2 = [e async for e in ChatEngine(provider=provider2, bridge=_RoomBridge()).chat("inspect", "m", thinking=True, max_rounds=6)]
    done2 = next(e for e in events2 if isinstance(e, DoneEvent))
    _assert(done2.stop_reason == "empty" and not done2.ok, f"expected empty stop, got {done2.stop_reason}")
    _assert(len(provider2.requests) == 3, f"recovery must be bounded, saw {len(provider2.requests)} requests")
    return {"recovered_rounds": 3, "bounded_empty_requests": 3}


async def _eval_tool_result_truncation() -> dict[str, Any]:
    limit = 12000
    # Large JSON: oversized arrays collapse while sibling keys survive and output stays valid JSON.
    room = {
        "room_id": 89,
        "objects": [{"object_id": f"0x{i:03X}", "note": "padding " * 10} for i in range(120)],
        "doors": [{"direction": "south", "type": "0x0A"}],
        "chests": [],
    }
    raw = json.dumps(room, indent=2)
    _assert(len(raw) > limit, "fixture should exceed the cap")
    compacted = _truncate_tool_result(raw, limit, tool_name="dungeon_describe_room")
    parsed = json.loads(compacted)
    _assert(len(compacted) <= limit, f"compacted JSON still {len(compacted)} chars")
    _assert(parsed["room_id"] == 89 and parsed["doors"] == room["doors"] and parsed["chests"] == [], "sibling keys were clipped")
    _assert(parsed["objects"]["_truncated"] and parsed["objects"]["total_items"] == 120, "array not marked truncated")

    # Skill catalog: every skill name survives compaction.
    skills = [{"name": f"skill-{i:02d}", "description": "Detailed workflow guidance " * 8} for i in range(60)]
    catalog = _truncate_tool_result(json.dumps({"ok": True, "skills": skills}), limit, tool_name="list_skills")
    names = [item["name"] for item in json.loads(catalog)["skills"]]
    _assert(len(names) == 60 and len(catalog) <= limit, f"skill names lost: {len(names)}/60, {len(catalog)} chars")

    # Plain text: head and tail are kept with an explicit marker; short text passes through.
    text_blob = "HEAD-" + ("x" * 30000) + "-TAIL"
    clipped = _truncate_tool_result(text_blob, limit)
    _assert(clipped.startswith("HEAD-") and clipped.endswith("-TAIL") and "[truncated" in clipped, "plain-text truncation lost an end or marker")
    _assert(_truncate_tool_result("short", limit) == "short", "short results must pass through untouched")
    return {"json_chars": len(compacted), "skills_kept": len(names)}


async def _eval_readonly_write_gate() -> dict[str, Any]:
    class RecordingBridge:
        def __init__(self) -> None:
            self.calls: list[tuple[str, dict]] = []

        def get_openai_tools(self) -> list[dict]:
            return []

        async def call_tool(self, name: str, arguments: dict) -> str:
            self.calls.append((name, dict(arguments)))
            return "ok"

    inner = RecordingBridge()
    gate = ReadOnlyBridge(inner)
    blocked = await gate.call_tool("write_file", {"path": "x.asm"})
    _assert(blocked.startswith("Error:") and "read-only" in blocked, f"write tool not blocked: {blocked!r}")
    _assert(inner.calls == [], "blocked write must never reach the inner bridge")

    await gate.call_tool("dungeon_describe_room", {"room": "0x10", "write": True, "dry_run": False})
    _assert(len(inner.calls) == 1, f"read call missing: {inner.calls}")
    args = inner.calls[0][1]
    _assert("write" not in args, f"write-enable flag leaked through: {args}")
    _assert(args.get("dry_run") is True, f"dry_run not forced on: {args}")
    return {"blocked": 1, "sanitized_args": args}


async def _eval_engine_permission_denial() -> dict[str, Any]:
    async def deny_writes(tool_name: str, *_args) -> bool:
        return tool_name != "workspace_write"

    bridge = _RoomBridge()
    provider = _ScriptedProvider([
        _tool_round("c1", "workspace_write", "{}"),
        _tool_round("c2", "dungeon_list_sprites", '{"room":"0x59"}'),
        _text_round("Inspected; write skipped."),
    ])
    engine = ChatEngine(provider=provider, bridge=bridge, permission_hook=deny_writes)
    events = [e async for e in engine.chat("inspect", "m", max_rounds=6)]
    done = next(e for e in events if isinstance(e, DoneEvent))
    _assert([c[0] for c in bridge.calls] == ["dungeon_list_sprites"], f"denied tool executed: {bridge.calls}")
    _assert(done.denied_tool_calls == 1 and done.stop_reason == "denied", f"denial telemetry wrong: {done.stop_reason}/{done.denied_tool_calls}")
    _assert("".join(e.text for e in events if isinstance(e, TextEvent)) == "Inspected; write skipped.", "model did not recover after denial")
    return {"denied": done.denied_tool_calls}


async def _eval_deferred_tools_composite() -> dict[str, Any]:
    from core.deferred_tools import DeferredToolBridge

    class InnerBridge(_RoomBridge):
        _TOOLS = ("dungeon_list_sprites", "dungeon_list_objects")

        def get_openai_tools(self) -> list[dict]:
            tools = super().get_openai_tools()
            for t in tools:
                if t["function"]["name"] == "dungeon_list_objects":
                    t["function"]["description"] = "List all objects in a dungeon room."
            return tools

    deferred = DeferredToolBridge(InnerBridge(), core=["dungeon_list_sprites"])
    composite = CompositeBridge([ReadOnlyBridge(deferred)])
    before = {t["function"]["name"] for t in composite.get_openai_tools()}
    _assert("tool_search" in before and "dungeon_list_sprites" in before, f"missing core tools: {before}")
    _assert("dungeon_list_objects" not in before, "deferred tool exposed before tool_search")
    found = json.loads(await composite.call_tool("tool_search", {"query": "objects"}))
    _assert("dungeon_list_objects" in found.get("revealed", []), f"tool_search failed to reveal: {found}")
    after = {t["function"]["name"] for t in composite.get_openai_tools()}
    _assert("dungeon_list_objects" in after, "revealed tool missing from composite schema")
    _assert(composite.get_tool_server("dungeon_list_objects") == "z3ed", "revealed tool lost server attribution")
    return {"before": len(before), "after": len(after)}


async def _eval_runtime_caps() -> dict[str, Any]:
    from app.shared_runtime import resolve_keep_tool_round_reasoning, resolve_max_tool_result

    local = ModelConfig(name="local", model_id="m", provider="studio", context_budget=0)
    bounded = ModelConfig(name="bounded", model_id="m", provider="openai", context_budget=24576)
    cloud = ModelConfig(name="cloud", model_id="m", provider="anthropic", context_budget=0)
    _assert(resolve_max_tool_result(local) == 12000, "local models must cap tool results at 12k")
    _assert(resolve_max_tool_result(bounded) == 12000, "bounded-context models must cap tool results")
    _assert(resolve_max_tool_result(cloud) == 0, "unbounded cloud models must not cap tool results")
    _assert(resolve_keep_tool_round_reasoning(local) is False, "local models must drop old tool-round reasoning")
    _assert(resolve_keep_tool_round_reasoning(cloud) is True, "cloud models keep tool-round reasoning")
    override = ModelConfig(name="o", model_id="m", provider="studio", keep_tool_round_reasoning=True)
    _assert(resolve_keep_tool_round_reasoning(override) is True, "explicit override must win")
    return {"checks": 6}


_RUNNERS = {
    "registry_oracle_family": _eval_registry_oracle_family,
    "registry_aliases": _eval_registry_aliases,
    "afs_skills_list_read": _eval_afs_skills_list_read,
    "afs_skills_traversal": _eval_afs_skills_traversal,
    "afs_readonly_passthrough": _eval_afs_readonly_passthrough,
    "kv_prefix_hash": _eval_kv_prefix_hash,
    "kv_provider_warm_seed": _eval_kv_provider_warm_seed,
    "vision_turn_passthrough": _eval_vision_turn_passthrough,
    "vision_validation": _eval_vision_validation,
    "frontier_discovery_unpinned": _eval_frontier_discovery_unpinned,
    "frontier_argv_and_parsing": _eval_frontier_argv_and_parsing,
    "frontier_safety_guards": _eval_frontier_safety_guards,
    "headless_sampling_sigint": _eval_headless_sampling_sigint,
    "engine_native_tool_gate": _eval_engine_native_tool_gate,
    "workbench_rpc_dispatch": _eval_workbench_rpc_dispatch,
    "engine_duplicate_tool_guard": _eval_engine_duplicate_tool_guard,
    "engine_empty_reply_recovery": _eval_engine_empty_reply_recovery,
    "tool_result_truncation": _eval_tool_result_truncation,
    "readonly_write_gate": _eval_readonly_write_gate,
    "engine_permission_denial": _eval_engine_permission_denial,
    "deferred_tools_composite": _eval_deferred_tools_composite,
    "runtime_caps": _eval_runtime_caps,
}


def select_rows(
    rows: list[dict[str, Any]],
    *,
    categories: list[str] | None = None,
    ids: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Filter eval rows by exact category and/or id substring; raise if nothing matches."""
    selected = rows
    if categories:
        wanted = set(categories)
        selected = [r for r in selected if str(r.get("category") or "uncategorized") in wanted]
    if ids:
        selected = [r for r in selected if any(token in str(r["id"]) for token in ids)]
    if not selected:
        raise ValueError(f"no eval rows match categories={categories or []} ids={ids or []}")
    return selected


async def run_offline_eval(
    pack_path: Path,
    *,
    categories: list[str] | None = None,
    ids: list[str] | None = None,
) -> dict[str, Any]:
    rows = select_rows(load_eval_pack(pack_path), categories=categories, ids=ids)
    results: list[dict[str, Any]] = []
    by_category: dict[str, dict[str, int]] = {}
    wall_start = time.perf_counter()
    for row in rows:
        row_id = str(row["id"])
        category = str(row.get("category") or "uncategorized")
        kind = str(row["kind"])
        runner = _RUNNERS.get(kind)
        bucket = by_category.setdefault(category, {"passed": 0, "total": 0})
        bucket["total"] += 1
        base = {"id": row_id, "category": category, "kind": kind, "description": str(row.get("description") or "")}
        if runner is None:
            results.append({**base, "passed": False, "duration_s": 0.0, "error": f"Unknown eval kind: {kind}"})
            continue
        started = time.perf_counter()
        try:
            detail = await runner()
            bucket["passed"] += 1
            results.append({**base, "passed": True, "duration_s": round(time.perf_counter() - started, 4), "detail": detail})
        except Exception as exc:
            tb = traceback.extract_tb(exc.__traceback__)
            where = f"{Path(tb[-1].filename).name}:{tb[-1].lineno}" if tb else ""
            results.append({
                **base,
                "passed": False,
                "duration_s": round(time.perf_counter() - started, 4),
                "error": f"{exc.__class__.__name__}: {exc}",
                "location": where,
            })

    passed = sum(1 for r in results if r["passed"])
    total = len(results)
    durations = [float(r["duration_s"]) for r in results]
    return {
        "pack": str(pack_path),
        "passed": passed,
        "total": total,
        "pass_rate": (passed / total) if total else 0.0,
        "categories": by_category,
        "timing": {
            "wall_s": round(time.perf_counter() - wall_start, 4),
            "slowest_s": round(max(durations), 4) if durations else 0.0,
        },
        "results": results,
    }


async def run_live_probes(workspace: Path = DEFAULT_ORACLE_WORKSPACE) -> dict[str, Any]:
    probes: list[dict[str, Any]] = []

    surfaces = workbench.workbench_frontier_surfaces()
    avail = surfaces.get("available_names") or []
    probes.append({
        "name": "live_frontier_surfaces",
        "passed": bool(surfaces.get("ok")) and len(avail) >= 1 and all(s.get("model_policy") == "cli_default_unpinned" for s in surfaces.get("surfaces", [])),
        "detail": {"available": avail, "preferred_default": surfaces.get("preferred_default")},
    })

    if workspace.is_dir():
        ctx = await workbench.workbench_afs_context({"workspace": str(workspace)})
        probes.append({
            "name": "live_workbench_afs_context",
            "passed": bool(ctx.get("afs_ok")) and int(ctx.get("skill_count") or 0) > 0,
            "detail": {"afs_ok": ctx.get("afs_ok"), "skill_count": ctx.get("skill_count"), "total_tokens_est": ctx.get("total_tokens_est"), "prefix_hash": ctx.get("prefix_hash")},
        })
        bridge = AfsSkillsBridge(workspace)
        skill_res = json.loads(await bridge.call_tool("read_skill", {"name": "oos-asm-quality"}))
        probes.append({
            "name": "live_read_skill_oos_asm_quality",
            "passed": bool(skill_res.get("ok")) and len(str(skill_res.get("content") or "")) > 100,
            "detail": {"ok": skill_res.get("ok"), "path": skill_res.get("path", "")},
        })
    else:
        probes.append({
            "name": "live_workbench_afs_context",
            "passed": False,
            "detail": {"error": f"workspace missing: {workspace}"},
        })

    passed = sum(1 for p in probes if p["passed"])
    return {"passed": passed, "total": len(probes), "probes": probes}


async def _amain(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run z3cli harness capability evals.")
    parser.add_argument("--pack", type=Path, default=DEFAULT_PACK)
    parser.add_argument("--live", action="store_true", help="Also run non-destructive live host probes.")
    parser.add_argument("--json-out", type=Path, default=None, help="Optional JSON report output path.")
    parser.add_argument("--category", action="append", default=None, help="Only run rows in this category (repeatable).")
    parser.add_argument("--id", dest="ids", action="append", default=None, help="Only run rows whose id contains this text (repeatable).")
    parser.add_argument("--list", dest="list_only", action="store_true", help="List eval rows (id, category, kind) and exit.")
    parser.add_argument("--fail-under", type=float, default=1.0, help="Minimum offline pass rate required (default 1.0).")
    args = parser.parse_args(argv)

    pack_path = args.pack.expanduser().resolve()
    if args.list_only:
        for row in select_rows(load_eval_pack(pack_path), categories=args.category, ids=args.ids):
            print(f"{row['id']}\t{row.get('category') or 'uncategorized'}\t{row['kind']}")
        return 0

    try:
        offline = await run_offline_eval(pack_path, categories=args.category, ids=args.ids)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    report: dict[str, Any] = {"offline": offline}

    print(
        f"z3cli harness eval (offline): {offline['passed']}/{offline['total']} "
        f"({offline['pass_rate'] * 100:.1f}%) in {offline['timing']['wall_s']:.2f}s"
    )
    for category, counts in sorted(offline["categories"].items()):
        print(f"  - {category}: {counts['passed']}/{counts['total']}")
    for row in offline["results"]:
        if not row["passed"]:
            loc = f" ({row['location']})" if row.get("location") else ""
            print(f"  FAIL [{row['id']}] {row.get('error', '')}{loc}", file=sys.stderr)

    live_failed = False
    if args.live:
        live = await run_live_probes()
        report["live"] = live
        print(f"z3cli harness eval (live): {live['passed']}/{live['total']}")
        for probe in live["probes"]:
            status = "PASS" if probe["passed"] else "FAIL"
            print(f"  - {probe['name']}: {status} {json.dumps(probe['detail'])}")
            if not probe["passed"]:
                live_failed = True

    if args.json_out:
        out_path = args.json_out.expanduser()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    offline_ok = offline["pass_rate"] >= float(args.fail_under)
    return 0 if (offline_ok and not live_failed) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_amain()))
