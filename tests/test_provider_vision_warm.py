"""Tests for LocalProvider multimodal image encoding, KV prefix caching, warmup, and workbench RPCs."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from app import workbench
from core.provider import CompletionRequest, LocalProvider, encode_image_content_part
from core.session import Session


def _attach_mock(provider: LocalProvider, responder) -> None:
    provider._client = httpx.AsyncClient(
        base_url=provider._api_base,
        transport=httpx.MockTransport(responder),
        timeout=5.0,
    )


class ProviderVisionWarmTests(unittest.IsolatedAsyncioTestCase):
    def test_encode_image_content_part_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            png = root / "room.png"
            png.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00")
            part = encode_image_content_part(png)
            self.assertEqual(part["type"], "image_url")
            self.assertTrue(part["image_url"]["url"].startswith("data:image/png;base64,"))

            bad_ext = root / "notes.txt"
            bad_ext.write_text("hi", encoding="utf-8")
            with self.assertRaises(ValueError):
                encode_image_content_part(bad_ext)

            big = root / "huge.png"
            big.write_bytes(b"\x89PNG" + b"0" * 32)
            with self.assertRaises(ValueError):
                encode_image_content_part(big, max_bytes=16)

            with self.assertRaises(ValueError):
                encode_image_content_part(root / "missing.png")

    async def test_stream_sends_cache_prompt_and_reads_cached_tokens(self) -> None:
        captured: dict = {}

        def respond(req: httpx.Request) -> httpx.Response:
            captured.update(json.loads(req.content.decode()))
            sse = (
                'data: {"choices":[{"delta":{"content":"ok"}}]}\n\n'
                'data: {"choices":[],"usage":{"prompt_tokens":120,"completion_tokens":3,"prompt_tokens_details":{"cached_tokens":96}}}\n\n'
                "data: [DONE]\n\n"
            )
            return httpx.Response(200, text=sse)

        provider = LocalProvider("http://127.0.0.1:1234/v1")
        _attach_mock(provider, respond)
        req = CompletionRequest(
            model_id="somaria-27b",
            messages=[{"role": "user", "content": [{"type": "text", "text": "inspect"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}]}],
            system="Frozen oracle system.",
            prompt_cache=True,
        )
        usages = []
        try:
            async for chunk in provider.stream(req):
                if chunk.usage:
                    usages.append(chunk.usage)
        finally:
            await provider.close()

        self.assertTrue(captured["cache_prompt"])
        self.assertIsInstance(captured["messages"][1]["content"], list)
        self.assertEqual(usages[-1].cache_read_tokens, 96)

    async def test_warm_prefix_handles_ok_and_offline(self) -> None:
        def respond_ok(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={"usage": {"prompt_tokens": 250}, "timings": {"cache_n": 240}},
            )

        provider = LocalProvider("http://127.0.0.1:1234/v1")
        _attach_mock(provider, respond_ok)
        try:
            ok = await provider.warm_prefix(model_id="somaria-27b", system="Frozen system.")
        finally:
            await provider.close()
        self.assertTrue(ok["ok"])
        self.assertEqual(ok["prompt_tokens"], 250)
        self.assertEqual(ok["cache_read_tokens"], 240)

        def respond_err(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(503, text="loading")

        provider_err = LocalProvider("http://127.0.0.1:1234/v1")
        _attach_mock(provider_err, respond_err)
        try:
            fail = await provider_err.warm_prefix(model_id="somaria-27b", system="Frozen system.")
        finally:
            await provider_err.close()
        self.assertFalse(fail["ok"])
        self.assertIn("503", fail["error"])


class WorkbenchDesktopRpcTests(unittest.IsolatedAsyncioTestCase):
    async def test_sessions_skills_afs_context_and_warm_rpcs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sess_dir = root / "sessions"
            s = Session(sess_dir)
            s.start(
                active_model="oracle-mythic",
                backend="studio",
                mode="adaptive",
                workspace=str(root / "ws"),
                rom_path="",
                tools_enabled=True,
                broadcast_models=[],
            )
            s.append_engine_msg("oracle-mythic", {"role": "user", "content": "Inspect D6 sprite room"})
            s.close()

            sessions_res = workbench.list_workbench_sessions({"limit": 10}, session_dir=sess_dir)
            self.assertEqual(sessions_res["total"], 1)
            self.assertEqual(sessions_res["sessions"][0]["model"], "oracle-mythic")
            self.assertIn("Inspect D6 sprite room", sessions_res["sessions"][0]["title"])

            skills_dir = root / "skills" / "oos-asm-quality"
            skills_dir.mkdir(parents=True)
            (skills_dir / "SKILL.md").write_text(
                "---\nname: oos-asm-quality\ndescription: ASM checks.\n---\n# Body\n", encoding="utf-8",
            )
            listed = workbench.workbench_skills({}, roots=(root / "skills",))
            self.assertEqual(listed["count"], 1)
            loaded = workbench.workbench_skills({"name": "oos-asm-quality"}, roots=(root / "skills",))
            self.assertIn("# Body", loaded["content"])
            with self.assertRaises(workbench.WorkbenchError):
                workbench.workbench_skills({"name": "../bad"}, roots=(root / "skills",))

            ws = root / "ws"
            ws.mkdir()
            (ws / "Z3CLI.md").write_text("# OOS Ref\nBank $30\n", encoding="utf-8")
            with patch("core.afs_context.subprocess.run", side_effect=FileNotFoundError("no afs")):
                ctx = await workbench.workbench_afs_context({"workspace": str(ws)}, skill_roots=(root / "skills",))
            self.assertGreater(ctx["total_tokens_est"], 5)
            self.assertEqual(ctx["skill_count"], 1)
            self.assertFalse(ctx["afs_ok"])

            def make_provider(api_base: str) -> LocalProvider:
                p = LocalProvider(api_base)
                _attach_mock(p, lambda _r: httpx.Response(200, json={"usage": {"prompt_tokens": 80, "prompt_tokens_details": {"cached_tokens": 60}}}))
                return p

            with patch("core.afs_context.subprocess.run", side_effect=FileNotFoundError("no afs")):
                warm = await workbench.workbench_context_warm(
                    {"model_id": "somaria-27b", "workspace": str(ws)},
                    skill_roots=(root / "skills",),
                    provider_factory=make_provider,
                )
            self.assertTrue(warm["ok"])
            self.assertEqual(warm["cache_read_tokens"], 60)
            self.assertIn("z3cli_md", warm["sections"])
