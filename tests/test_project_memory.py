import tempfile
import unittest
from pathlib import Path

from core import project_memory
from core.project_memory import (
    MAX_FILE_CHARS,
    MAX_TOTAL_CHARS,
    build_project_memory_prompt,
    discover_memory_files,
    load_project_memory,
)


class ProjectMemoryTests(unittest.TestCase):
    def _tree(self, root: Path) -> tuple[Path, Path]:
        repo = root / "repo"
        workspace = repo / "game" / "rom"
        (repo / ".git").mkdir(parents=True)
        workspace.mkdir(parents=True)
        return repo, workspace

    def test_discovers_outermost_first_up_to_git_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, workspace = self._tree(root)
            (root / "AGENTS.md").write_text("outside repo, must be ignored", encoding="utf-8")
            (repo / "AGENTS.md").write_text("repo rules", encoding="utf-8")
            (repo / "game" / "CLAUDE.md").write_text("game rules", encoding="utf-8")
            (workspace / ".z3studio").mkdir()
            (workspace / ".z3studio" / "memory.md").write_text("local memory", encoding="utf-8")

            found = discover_memory_files(workspace, home=root / "nohome")
            self.assertEqual(
                [str(p.resolve()) for p in found],
                [
                    str((repo / "AGENTS.md").resolve()),
                    str((repo / "game" / "CLAUDE.md").resolve()),
                    str((workspace / ".z3studio" / "memory.md").resolve()),
                ],
            )

            memory = load_project_memory(workspace, home=root / "nohome")
            rendered = memory.render()
            self.assertIn("repo rules", rendered)
            self.assertNotIn("outside repo", rendered)
            self.assertLess(rendered.index("repo rules"), rendered.index("local memory"))

    def test_global_memory_comes_first_and_duplicates_load_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, workspace = self._tree(root)
            home = root / "home"
            (home / ".z3studio").mkdir(parents=True)
            (home / ".z3studio" / "memory.md").write_text("global prefs", encoding="utf-8")
            (repo / "AGENTS.md").write_text("shared", encoding="utf-8")
            (repo / "CLAUDE.md").symlink_to(repo / "AGENTS.md")

            memory = load_project_memory(workspace, home=home)
            self.assertEqual(memory.sources[0].text, "global prefs")
            self.assertEqual(sum(1 for s in memory.sources if s.text == "shared"), 1)

    def test_oversized_files_are_truncated_and_marked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, workspace = self._tree(root)
            (repo / "AGENTS.md").write_text("x" * (MAX_FILE_CHARS + 500), encoding="utf-8")
            memory = load_project_memory(workspace, home=root / "nohome")
            self.assertTrue(memory.sources[0].truncated)
            self.assertEqual(memory.sources[0].chars, MAX_FILE_CHARS)
            self.assertIn("[truncated]", memory.render())

    def test_total_budget_caps_all_sources(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, workspace = self._tree(root)
            (repo / "AGENTS.md").write_text("a" * MAX_FILE_CHARS, encoding="utf-8")
            (repo / "game").mkdir(exist_ok=True)
            (repo / "game" / "CLAUDE.md").write_text("b" * MAX_FILE_CHARS, encoding="utf-8")
            (workspace / ".z3studio").mkdir()
            (workspace / ".z3studio" / "memory.md").write_text("c" * MAX_FILE_CHARS, encoding="utf-8")
            memory = load_project_memory(workspace, home=root / "nohome")
            self.assertLessEqual(sum(s.chars for s in memory.sources), MAX_TOTAL_CHARS)

    def test_empty_when_no_memory_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _repo, workspace = self._tree(root)
            self.assertEqual(build_project_memory_prompt(workspace, home=root / "nohome"), "")

    def test_walk_stops_without_git_root_at_filesystem_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "plain"
            workspace.mkdir()
            (workspace / "CLAUDE.md").write_text("plain dir rules", encoding="utf-8")
            self.assertIsNone(project_memory._find_git_root(Path("/nonexistent-root-for-test")))
            memory = load_project_memory(workspace, home=Path(tmp) / "nohome")
            self.assertIn("plain dir rules", memory.render())


if __name__ == "__main__":
    unittest.main()
