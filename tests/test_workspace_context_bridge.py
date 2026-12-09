from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from protocol.workspace_context_bridge import WorkspaceContextBridge


class WorkspaceContextBridgeTests(unittest.IsolatedAsyncioTestCase):
    async def test_reads_workspace_relative_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target = workspace / "Oracle_main.asm"
            target.write_text("lda #$01\nsta $7E0010\n", encoding="utf-8")

            bridge = WorkspaceContextBridge(workspace)
            result = await bridge.call_tool("workspace_read", {"path": "Oracle_main.asm"})

        self.assertIn("File: Oracle_main.asm", result)
        self.assertIn("1 | lda #$01", result)
        self.assertIn("2 | sta $7E0010", result)

    async def test_lists_workspace_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / "src").mkdir()
            (workspace / "src" / "main.asm").write_text("rtl\n", encoding="utf-8")

            bridge = WorkspaceContextBridge(workspace)
            result = await bridge.call_tool("workspace_read", {"path": "."})

        self.assertIn("Directory: .", result)
        self.assertIn("- src/", result)

    async def test_missing_path_suggests_matches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / "src").mkdir()
            (workspace / "src" / "Oracle_main.asm").write_text("rtl\n", encoding="utf-8")

            bridge = WorkspaceContextBridge(workspace)
            result = await bridge.call_tool("workspace_read", {"path": "OracleMain.asm"})

        self.assertIn("Path not found in workspace: OracleMain.asm", result)
        self.assertIn("Possible matches", result)
        self.assertIn("src/Oracle_main.asm", result)

    async def test_blocks_paths_outside_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            outside = Path(tmp).parent / "other.asm"
            outside.write_text("rtl\n", encoding="utf-8")
            try:
                bridge = WorkspaceContextBridge(workspace)
                result = await bridge.call_tool("workspace_read", {"path": str(outside)})
            finally:
                outside.unlink(missing_ok=True)

        self.assertIn("outside the active workspace", result)

    async def test_recovers_existing_workspace_suffix_from_wrong_absolute_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / "config").mkdir()
            (workspace / "config" / "chat_registry.toml").write_text(
                'name = "oracle-qwen35-9b"\nmodel_id = "gguf/zelda/oracle-qwen35-9b-v1-q4km.gguf"\n',
                encoding="utf-8",
            )

            bridge = WorkspaceContextBridge(workspace)
            result = await bridge.call_tool(
                "workspace_read",
                {"path": "/Users/scawful/.z3cli/config/chat_registry.toml"},
            )

        self.assertIn("File: config/chat_registry.toml", result)
        self.assertIn("oracle-qwen35-9b-v1-q4km", result)


class WorkspaceSearchAndShellTests(unittest.IsolatedAsyncioTestCase):
    def _git_workspace(self, tmp: str) -> Path:
        import subprocess

        workspace = Path(tmp)
        subprocess.run(["git", "init", "-q", str(workspace)], check=True)
        (workspace / "Menu").mkdir()
        (workspace / "Menu" / "wardrobe.asm").write_text("WardrobeSheet_07_tetra:\nrtl\n", encoding="utf-8")
        (workspace / "ledger.json").write_text('{"anchor": "WardrobePal_07_TETRA:"}\n', encoding="utf-8")
        return workspace

    async def test_search_is_read_only_and_finds_every_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bridge = WorkspaceContextBridge(self._git_workspace(tmp))
            result = await bridge.call_tool("workspace_search", {"pattern": "07_tetra"})

        self.assertFalse(bridge.is_write_tool("workspace_search"))
        self.assertTrue(bridge.is_write_tool("workspace_shell"))
        self.assertIn("2 matching lines in 2 files", result)
        self.assertIn("Menu/wardrobe.asm:1:", result)
        self.assertIn("ledger.json:1:", result)

    async def test_search_honours_case_glob_and_reports_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bridge = WorkspaceContextBridge(self._git_workspace(tmp))
            exact = await bridge.call_tool(
                "workspace_search", {"pattern": "07_TETRA", "ignore_case": False},
            )
            scoped = await bridge.call_tool(
                "workspace_search", {"pattern": "tetra", "path_glob": "*.json"},
            )
            none = await bridge.call_tool("workspace_search", {"pattern": "parallel_worlds"})

        self.assertIn("1 matching lines in 1 files", exact)
        self.assertIn("ledger.json:1:", exact)
        self.assertNotIn("Menu/wardrobe.asm", scoped)
        self.assertIn("0 matches", none)

    async def test_read_query_pipe_means_any_of(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / "sram.asm").write_text("; Wardrobe outfit\nWardrobeOutfitID = $7EF459\nrtl\n", encoding="utf-8")
            bridge = WorkspaceContextBridge(workspace)
            result = await bridge.call_tool("workspace_read", {"path": "sram.asm", "query": "nothing|outfitid"})
        self.assertIn("1 match(es)", result)
        self.assertIn("WardrobeOutfitID", result)

    async def test_plain_text_pipe_means_any_of(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bridge = WorkspaceContextBridge(self._git_workspace(tmp))
            result = await bridge.call_tool(
                "workspace_search", {"pattern": "parallel_worlds|WardrobePal_07"},
            )
        self.assertIn("any of", result)
        self.assertIn("ledger.json:1:", result)

    async def test_search_pattern_is_not_a_shell_or_option(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bridge = WorkspaceContextBridge(self._git_workspace(tmp))
            result = await bridge.call_tool("workspace_search", {"pattern": "--version; touch pwned"})
            self.assertFalse((Path(tmp) / "pwned").exists())
        self.assertIn("0 matches", result)

    async def test_shell_timeout_kills_child_processes(self) -> None:
        import subprocess

        marker = "47.31"
        with tempfile.TemporaryDirectory() as tmp:
            bridge = WorkspaceContextBridge(Path(tmp))
            result = await bridge.call_tool(
                "workspace_shell", {"command": f"sleep {marker} & sleep {marker}", "timeout_s": 1},
            )
        self.assertIn("timed out", result)
        leftover = subprocess.run(["pgrep", "-f", f"sleep {marker}"], capture_output=True, text=True)
        self.assertEqual(leftover.stdout.strip(), "")
