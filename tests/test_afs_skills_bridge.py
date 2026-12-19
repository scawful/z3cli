import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.tool_bridge import ReadOnlyBridge
from protocol.afs_skills_bridge import AfsSkillsBridge


class AfsSkillsBridgeTests(unittest.IsolatedAsyncioTestCase):
    def _make_skills_dir(self, root: Path) -> Path:
        skills_dir = root / ".skills"
        s1 = skills_dir / "oos-asm-quality"
        s1.mkdir(parents=True)
        (s1 / "SKILL.md").write_text(
            "---\nname: oos-asm-quality\ndescription: Review 65816 ASM hooks safely.\n---\n\nAlways preserve PHP/PLP.\n",
            encoding="utf-8",
        )
        s2 = skills_dir / "z3ed-dungeon-edit-commands"
        s2.mkdir(parents=True)
        (s2 / "SKILL.md").write_text(
            "---\nname: z3ed-dungeon-edit-commands\ndescription: Dungeon CLI room editing.\n---\n\nUse --dry-run first.\n",
            encoding="utf-8",
        )
        return skills_dir

    async def test_metadata_and_read_only_classification(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bridge = AfsSkillsBridge(Path(tmp), skill_roots=(Path(tmp),))
            self.assertEqual(bridge.server_names, ["afs_skills"])
            self.assertEqual(bridge.tool_count, 4)
            self.assertEqual(bridge.server_tool_counts, {"afs_skills": 4})
            for tool_name in ("list_skills", "read_skill", "afs_overview", "afs_search"):
                self.assertEqual(bridge.get_tool_server(tool_name), "afs_skills")
                self.assertIs(bridge.is_write_tool(tool_name), False)
            self.assertIsNone(bridge.is_write_tool("write_file"))

    async def test_list_and_read_skill_and_reject_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            skills_dir = self._make_skills_dir(ws)
            bridge = AfsSkillsBridge(ws, skill_roots=(skills_dir,))

            listed = json.loads(await bridge.call_tool("list_skills", {"filter": "asm"}))
            self.assertTrue(listed["ok"])
            self.assertEqual(listed["count"], 1)
            self.assertEqual(listed["skills"][0]["name"], "oos-asm-quality")

            loaded = json.loads(await bridge.call_tool("read_skill", {"name": "oos-asm-quality"}))
            self.assertTrue(loaded["ok"])
            self.assertIn("Always preserve PHP/PLP.", loaded["content"])

            bad_trav = json.loads(await bridge.call_tool("read_skill", {"name": "../secret"}))
            self.assertFalse(bad_trav["ok"])
            self.assertIn("Invalid skill name", bad_trav["error"])

            missing = json.loads(await bridge.call_tool("read_skill", {"name": "nonexistent"}))
            self.assertFalse(missing["ok"])
            self.assertIn("Unknown skill", missing["error"])

    async def test_afs_overview_search_and_readonly_bridge_passthrough(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            skills_dir = self._make_skills_dir(ws)
            bridge = AfsSkillsBridge(ws, skill_roots=(skills_dir,))
            ro = ReadOnlyBridge(bridge)

            with patch(
                "protocol.afs_skills_bridge.load_afs_briefing",
                return_value={
                    "ok": True,
                    "project": "oracle-of-secrets",
                    "context_path": str(ws / ".context"),
                    "total_mounts": 4,
                    "summary_markdown": "Project: `oracle-of-secrets`",
                },
            ), patch(
                "protocol.afs_skills_bridge._core_afs_search",
                return_value={
                    "ok": True,
                    "query": "somaria",
                    "mode": "text",
                    "results": [{"path": "knowledge/somaria.md", "score": 0.9}],
                },
            ):
                ov = json.loads(await ro.call_tool("afs_overview", {}))
                self.assertTrue(ov["ok"])
                self.assertEqual(ov["project"], "oracle-of-secrets")

                sr = json.loads(await ro.call_tool("afs_search", {"query": "somaria", "limit": 3}))
                self.assertTrue(sr["ok"])
                self.assertEqual(sr["count"], 1)
                self.assertEqual(sr["hits"][0]["path"], "knowledge/somaria.md")


if __name__ == "__main__":
    unittest.main()
