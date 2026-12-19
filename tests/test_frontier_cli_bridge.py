import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.tool_bridge import ReadOnlyBridge
from protocol.frontier_cli_bridge import (
    FRONTIER_SURFACE_ORDER,
    FrontierCLIBridge,
    discover_frontier_surfaces,
)


class FrontierCLIBridgeTests(unittest.IsolatedAsyncioTestCase):
    def test_discovery_is_dynamic_and_unpinned(self) -> None:
        fake_bins = {"agy": "/usr/local/bin/agy", "codex": "/opt/homebrew/bin/codex"}
        info = discover_frontier_surfaces(binary_resolver=fake_bins.get)
        self.assertTrue(info["ok"])
        self.assertEqual(info["available_names"], ["agy", "codex"])
        self.assertEqual(info["preferred_default"], "agy")
        self.assertEqual([s["name"] for s in info["surfaces"]], list(FRONTIER_SURFACE_ORDER))
        for surface in info["surfaces"]:
            self.assertEqual(surface["default_mode"], "read_only")
            self.assertEqual(surface["model_policy"], "cli_default_unpinned")
        self.assertIn("read_only=true", info["guidance"])
        self.assertIn("Omit `model`".lower(), info["guidance"].lower())

    async def test_ask_frontier_agent_builds_unpinned_readonly_argv(self) -> None:
        calls: list[tuple[list[str], Path, dict[str, str], float]] = []

        async def fake_runner(argv: list[str], cwd: Path, env: dict[str, str], timeout_s: float):
            calls.append((list(argv), cwd, dict(env), timeout_s))
            if argv[0].endswith("codex"):
                stdout = json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "codex ok"}})
                return 0, stdout + "\n", ""
            return 0, json.dumps({"result": f"{Path(argv[0]).name} ok"}), ""

        bins = {
            "agy": "/bin/agy",
            "claude": "/bin/claude",
            "codex": "/bin/codex",
        }
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            bridge = FrontierCLIBridge(ws, binary_resolver=bins.get, runner=fake_runner)
            ro = ReadOnlyBridge(bridge)

            # Default unpinned call via ReadOnlyBridge ("auto" -> agy)
            res_agy = json.loads(await ro.call_tool("ask_frontier_agent", {"prompt": "check architecture"}))
            self.assertTrue(res_agy["ok"])
            self.assertEqual(res_agy["surface"], "agy")
            self.assertFalse(res_agy["model_override_used"])
            self.assertEqual(res_agy["answer"], "agy ok")
            argv_agy = calls[-1][0]
            self.assertEqual(argv_agy[:5], ["/bin/agy", "-p", "check architecture", "--mode", "plan"])
            self.assertIn("--output-format", argv_agy)
            self.assertNotIn("--model", argv_agy)
            self.assertNotIn("--dangerously-skip-permissions", argv_agy)
            self.assertNotIn("--disable-slash-commands", argv_agy)

            # Claude read-only + JSON extraction
            res_claude = json.loads(await ro.call_tool("ask_frontier_agent", {"surface": "claude", "prompt": "review plan"}))
            self.assertTrue(res_claude["ok"])
            self.assertEqual(res_claude["answer"], "claude ok")
            argv_claude = calls[-1][0]
            self.assertIn("--permission-mode", argv_claude)
            self.assertIn("plan", argv_claude)
            self.assertNotIn("--model", argv_claude)
            self.assertNotIn("--dangerously-skip-permissions", argv_claude)
            self.assertNotIn("--allow-dangerously-skip-permissions", argv_claude)

            # Codex JSONL + optional explicit model override only when requested
            res_codex = json.loads(await ro.call_tool(
                "ask_frontier_agent",
                {"surface": "codex", "prompt": "audit edge case", "focus_files": ["src/main.asm"], "model": "custom-override"},
            ))
            self.assertTrue(res_codex["ok"])
            self.assertEqual(res_codex["answer"], "codex ok")
            self.assertTrue(res_codex["model_override_used"])
            argv_codex = calls[-1][0]
            self.assertIn("read-only", argv_codex)
            self.assertIn("--ephemeral", argv_codex)
            self.assertIn("-m", argv_codex)
            self.assertIn("custom-override", argv_codex)
            self.assertIn("src/main.asm", argv_codex[-1])
            self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", argv_codex)

    async def test_safety_guards_writes_credentials_traversal_and_timeout(self) -> None:
        async def timeout_runner(argv, cwd, env, timeout_s):
            del argv, cwd, env, timeout_s
            raise asyncio.TimeoutError()

        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            bridge = FrontierCLIBridge(
                ws,
                binary_resolver={"agy": "/bin/agy"}.get,
                runner=timeout_runner,
                allow_writes=False,
            )

            # Write blocked by default
            write_res = json.loads(await bridge.call_tool(
                "ask_frontier_agent",
                {"prompt": "edit file", "read_only": False},
            ))
            self.assertFalse(write_res["ok"])
            self.assertIn("disabled", write_res["error"].lower())

            # Traversal and credentials rejected in focus_files
            for bad in ("../etc/passwd", ".ssh/id_rsa", ".env", "secrets.json"):
                res = json.loads(await bridge.call_tool(
                    "ask_frontier_agent",
                    {"prompt": "inspect", "focus_files": [bad]},
                ))
                self.assertFalse(res["ok"], msg=f"expected failure for {bad}")

            # Timeout cleanly captured
            to_res = json.loads(await bridge.call_tool(
                "ask_frontier_agent",
                {"prompt": "slow question", "timeout_s": 20},
            ))
            self.assertFalse(to_res["ok"])
            self.assertIn("timed out after 20s", to_res["error"])

    async def test_write_mode_requires_both_flag_and_env(self) -> None:
        seen_envs: list[dict[str, str]] = []

        async def ok_runner(argv, cwd, env, timeout_s):
            del argv, cwd, timeout_s
            seen_envs.append(dict(env))
            return 0, json.dumps({"result": "done"}), ""

        with tempfile.TemporaryDirectory() as tmp:
            bridge = FrontierCLIBridge(
                Path(tmp),
                binary_resolver={"agy": "/bin/agy"}.get,
                runner=ok_runner,
                allow_writes=True,
            )
            with patch.dict(os.environ, {"Z3CLI_ALLOW_FRONTIER_WRITE": "0"}, clear=False):
                blocked = json.loads(await bridge.call_tool(
                    "ask_frontier_agent", {"prompt": "write", "read_only": False}
                ))
                self.assertFalse(blocked["ok"])

            with patch.dict(os.environ, {"Z3CLI_ALLOW_FRONTIER_WRITE": "1"}, clear=False):
                ro_call = json.loads(await bridge.call_tool(
                    "ask_frontier_agent", {"prompt": "read", "read_only": True}
                ))
                self.assertTrue(ro_call["ok"])
                self.assertNotIn("Z3CLI_ALLOW_FRONTIER_WRITE", seen_envs[-1])

                rw_call = json.loads(await bridge.call_tool(
                    "ask_frontier_agent", {"prompt": "write", "read_only": False}
                ))
                self.assertTrue(rw_call["ok"])
                self.assertFalse(rw_call["read_only"])


if __name__ == "__main__":
    unittest.main()
