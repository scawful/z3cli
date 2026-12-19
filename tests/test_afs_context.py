"""Tests for native AFS context briefing, progressive SKILL.md loading, and compaction notes."""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import afs_context
from core.compaction import CompactionPolicy, ConversationCompactor


class _FixedSummarizer:
    async def summarize(self, messages: list[dict], instruction: str = "") -> str:
        return "Kept sprite hook contract in Bank $30."


class SkillDiscoveryTests(unittest.TestCase):
    def test_discover_and_read_skill_blocks_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "skills"
            s1 = root / "oos-asm-quality"
            s2 = root / "alttp-dungeon-design"
            s1.mkdir(parents=True)
            s2.mkdir(parents=True)
            (s1 / "SKILL.md").write_text(
                "---\nname: oos-asm-quality\ndescription: \"Audit 65816 lorom ASM and ABI.\"\n---\n\n# ASM Body\nRule 1\n",
                encoding="utf-8",
            )
            (s2 / "SKILL.md").write_text(
                "---\nname: alttp-dungeon-design\ndescription: >-\n  Improve room flow\n  and pacing.\n---\n\n# Dungeon\n",
                encoding="utf-8",
            )

            found = afs_context.discover_skills(roots=(root,))
            self.assertEqual([s.name for s in found], ["alttp-dungeon-design", "oos-asm-quality"])
            self.assertEqual(found[0].description, "Improve room flow and pacing.")

            loaded = afs_context.read_skill("oos-asm-quality", roots=(root,))
            self.assertIn("# ASM Body", loaded["content"])
            self.assertFalse(loaded["truncated"])

            index_md = afs_context.build_skills_index_prompt(found)
            self.assertIn("`oos-asm-quality`: Audit 65816 lorom ASM and ABI.", index_md)

            with self.assertRaises(ValueError):
                afs_context.read_skill("../etc/passwd", roots=(root,))
            with self.assertRaises(KeyError):
                afs_context.read_skill("nonexistent-skill", roots=(root,))


class WarmPrefixAndAfsTests(unittest.IsolatedAsyncioTestCase):
    def test_compose_warm_prefix_is_deterministic(self) -> None:
        res1 = afs_context.compose_warm_prefix(
            base_system="System prompt.",
            z3cli_md="Bank $30 Sprites.",
            afs_briefing="Project: oracle-of-secrets",
            skills_index="- oos-asm-quality: Audit ASM",
        )
        res2 = afs_context.compose_warm_prefix(
            base_system="System prompt.",
            z3cli_md="Bank $30 Sprites.",
            afs_briefing="Project: oracle-of-secrets",
            skills_index="- oos-asm-quality: Audit ASM",
        )
        self.assertEqual(res1["prefix_hash"], res2["prefix_hash"])
        self.assertGreater(res1["total_tokens_est"], 10)
        self.assertEqual(set(res1["sections"]), {"system", "z3cli_md", "afs_briefing", "skills_index"})

    def test_load_afs_briefing_success_and_missing_cli_fallback(self) -> None:
        sample = {
            "project_name": "oracle-of-secrets",
            "context_path": "/tmp/.context/projects/oracle-of-secrets",
            "context_available": True,
            "total_mounts": 552,
            "codebase": {
                "top_level_dirs": ["Core", "Dungeons", "Sprites"],
                "sample_paths": ["AGENTS.md", "Z3CLI.md", "z3dk.toml"],
            },
        }
        completed = subprocess.CompletedProcess(
            args=["afs", "context", "overview"], returncode=0, stdout=json.dumps(sample), stderr="",
        )
        with patch("core.afs_context.subprocess.run", return_value=completed):
            ok = afs_context.load_afs_briefing(Path("/tmp/ws"))
        self.assertTrue(ok["ok"])
        self.assertEqual(ok["total_mounts"], 552)
        self.assertIn("oracle-of-secrets", ok["summary_markdown"])
        self.assertIn("Core, Dungeons, Sprites", ok["summary_markdown"])
        self.assertIn("Z3CLI.md", ok["summary_markdown"])
        self.assertIn("mounts: 552", ok["summary_markdown"])

        with patch("core.afs_context.subprocess.run", side_effect=FileNotFoundError("no afs")):
            missing = afs_context.load_afs_briefing(Path("/tmp/ws"))
        self.assertFalse(missing["ok"])
        self.assertIn("not found", missing["error"])

    def test_afs_search_parses_json_results(self) -> None:
        completed = subprocess.CompletedProcess(
            args=["afs"],
            returncode=0,
            stdout=json.dumps({"query": "Kalyxo", "mode": "text", "results": [{"relative_path": "a.md"}]}),
            stderr="",
        )
        with patch("core.afs_context.subprocess.run", return_value=completed):
            res = afs_context.afs_search("Kalyxo", Path("/tmp/ws"), limit=3)
        self.assertTrue(res["ok"])
        self.assertEqual(len(res["results"]), 1)

    async def test_compactor_writes_afs_scratchpad_note_when_context_dir_exists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / ".context").mkdir()
            compactor = ConversationCompactor(
                CompactionPolicy(context_budget=40, threshold_ratio=0.5, keep_recent_turns=1),
                summarizer=_FixedSummarizer(),
            )
            msgs = [
                {"role": "system", "content": "sys"},
                {"role": "user", "content": "u1 " * 20},
                {"role": "assistant", "content": "a1 " * 20},
                {"role": "user", "content": "u2"},
                {"role": "assistant", "content": "a2"},
            ]
            new_msgs, result = await compactor.compact(msgs, workspace=ws, session_id="sess-42")
            self.assertTrue(result.compacted)
            self.assertGreater(len(new_msgs), 0)
            note = ws / ".context" / "scratchpad" / "z3cli-compactions" / "sess-42.md"
            self.assertTrue(note.is_file())
            self.assertIn("Kept sprite hook contract in Bank $30.", note.read_text(encoding="utf-8"))
