import tempfile
import unittest
from pathlib import Path

from app.checkpoints import CheckpointStore
from app.write_review import ChangedFile


class CheckpointStoreTests(unittest.TestCase):
    def test_record_merges_same_request_and_rewind_restores_before_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "main.asm"
            target.write_bytes(b"v0\n")
            store = CheckpointStore()

            store.record("req-1", "edit_file", [ChangedFile(target, b"v0\n", b"v1\n", "modified")])
            target.write_bytes(b"v1\n")
            store.record("req-1", "edit_file", [ChangedFile(target, b"v1\n", b"v2\n", "modified")])
            target.write_bytes(b"v2\n")

            self.assertEqual(len(store), 1)
            listed = store.list()
            self.assertEqual(listed[0]["file_count"], 1)
            self.assertEqual(listed[0]["checkpoint_id"], "req-1")

            result = store.rewind("req-1")
            self.assertTrue(result.ok, result.error or result.conflicts)
            self.assertEqual(target.read_bytes(), b"v0\n")
            self.assertEqual(store.list()[0]["rewound"], True)

    def test_rewind_removes_files_created_during_the_turn(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            created = Path(tmp) / "notes.txt"
            store = CheckpointStore()
            store.record("req-2", "write_file", [ChangedFile(created, None, b"hi", "added")])
            created.write_bytes(b"hi")

            result = store.rewind("req-2")
            self.assertTrue(result.ok)
            self.assertFalse(created.exists())

    def test_rewind_refuses_when_file_changed_after_checkpoint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "a.asm"
            target.write_bytes(b"before\n")
            store = CheckpointStore()
            store.record("req-3", "edit_file", [ChangedFile(target, b"before\n", b"after\n", "modified")])
            target.write_bytes(b"after\n")
            target.write_bytes(b"user edit\n")

            result = store.rewind("req-3")
            self.assertFalse(result.ok)
            self.assertEqual(result.conflicts, [str(target)])
            self.assertEqual(target.read_bytes(), b"user edit\n")

            forced = store.rewind("req-3", force=True)
            self.assertTrue(forced.ok)
            self.assertEqual(target.read_bytes(), b"before\n")

    def test_rewind_defaults_to_latest_unrewound_checkpoint_and_rejects_repeats(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "b.asm"
            target.write_bytes(b"0\n")
            store = CheckpointStore()
            store.record("req-a", "edit", [ChangedFile(target, b"0\n", b"1\n", "modified")])
            target.write_bytes(b"1\n")
            store.record("req-b", "edit", [ChangedFile(target, b"1\n", b"2\n", "modified")])
            target.write_bytes(b"2\n")

            self.assertEqual(store.last_checkpoint_id(), "req-b")
            self.assertTrue(store.rewind("").ok)
            self.assertEqual(target.read_bytes(), b"1\n")
            self.assertEqual(store.last_checkpoint_id(), "req-a")

            again = store.rewind("req-b")
            self.assertIn("already rewound", again.error)

    def test_unknown_or_empty_store_reports_error(self) -> None:
        store = CheckpointStore()
        self.assertIn("No checkpoints", store.rewind("").error)
        self.assertIn("No checkpoint 'nope'", store.rewind("nope").error)

    def test_record_ignores_empty_inputs_and_trims_to_max(self) -> None:
        store = CheckpointStore(max_checkpoints=2)
        self.assertIsNone(store.record("", "x", [ChangedFile(Path("/tmp/x"), None, b"", "added")]))
        self.assertIsNone(store.record("req", "x", []))
        for index in range(3):
            store.record(f"req-{index}", "x", [ChangedFile(Path(f"/tmp/z{index}"), None, b"", "added")])
        self.assertEqual(len(store), 2)
        self.assertEqual([item["checkpoint_id"] for item in store.list()], ["req-2", "req-1"])


if __name__ == "__main__":
    unittest.main()
