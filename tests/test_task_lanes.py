from pathlib import Path
import tempfile
import unittest

from core.task_lanes import TaskLaneStore, build_dispatch_prompt


class TaskLanesTests(unittest.TestCase):
    def test_seeds_default_oracle_lanes_and_persists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "task_lanes.json"
            store = TaskLaneStore(path=path)
            items = store.list()
            self.assertGreaterEqual(len(items), 8)
            self.assertTrue(path.is_file())
            self.assertIsNotNone(store.get("spr08-bank79-plan"))

    def test_build_dispatch_prompt_injects_upstream_and_rolling_handoff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            handoff_md = Path(tmp) / "HANDOFF.md"
            handoff_md.write_text("# Upstream\nBank $31 has 70 B left.\n", encoding="utf-8")
            store = TaskLaneStore(path=Path(tmp) / "task_lanes.json")
            item = store.create(
                title="Bank 31 audit",
                lane="asm-banks",
                initial_prompt="Audit Bank $31.",
                context_files=["Core/oam_alloc_guard.asm"],
                handoff_path=str(handoff_md),
            )
            p1 = build_dispatch_prompt(item)
            self.assertIn("Bank $31 has 70 B left.", p1)
            self.assertIn("Core/oam_alloc_guard.asm", p1)

            store.record_handoff(item.id, summary="Found 2 safe sprite moves.", session_id="sess-123")
            reloaded = TaskLaneStore(path=Path(tmp) / "task_lanes.json")
            updated = reloaded.get(item.id)
            assert updated is not None
            self.assertEqual(updated.status, "needs_review")
            self.assertIn("sess-123", updated.session_ids)
            p2 = build_dispatch_prompt(updated)
            self.assertIn("Found 2 safe sprite moves.", p2)
            self.assertIn("Previous Run Handoff", p2)


if __name__ == "__main__":
    unittest.main()


class HandoffFallbackTests(unittest.TestCase):
    def test_missing_handoff_falls_back_to_sibling_report(self) -> None:
        import tempfile
        from pathlib import Path

        from core.task_lanes import TaskLaneItem, build_dispatch_prompt, resolve_handoff_path

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "space_audit"
            folder.mkdir()
            (folder / "REPORT.md").write_text("# Space audit\nbank $76 freed\n", encoding="utf-8")
            item = TaskLaneItem.from_dict({
                "id": "wardrobe", "title": "Wardrobe", "lane": "asm",
                "initial_prompt": "Audit.", "handoff_path": str(folder / "HANDOFF.md"),
            })
            self.assertEqual(resolve_handoff_path(item.handoff_path), folder / "REPORT.md")
            prompt = build_dispatch_prompt(item)
        self.assertIn("REPORT.md", prompt)
        self.assertIn("bank $76 freed", prompt)

    def test_unresolvable_handoff_is_named_not_dropped(self) -> None:
        from core.task_lanes import TaskLaneItem, build_dispatch_prompt

        item = TaskLaneItem.from_dict({
            "id": "x", "title": "X", "lane": "asm", "initial_prompt": "Audit.",
            "handoff_path": "/nonexistent/lane/HANDOFF.md",
        })
        prompt = build_dispatch_prompt(item)
        self.assertIn("/nonexistent/lane/HANDOFF.md` was not found", prompt)
