import unittest

from core.permission_modes import (
    PERMISSION_MODE_ACCEPT_EDITS,
    PERMISSION_MODE_MANUAL,
    PERMISSION_MODE_PLAN,
    PLAN_MODE_DENY_REASON,
    bridge_declares_write,
    build_permission_mode_prompt,
    decide_permission,
    normalize_permission_mode,
)


class NormalizePermissionModeTests(unittest.TestCase):
    def test_canonical_names_and_aliases(self) -> None:
        self.assertEqual(normalize_permission_mode("manual"), PERMISSION_MODE_MANUAL)
        self.assertEqual(normalize_permission_mode("ask"), PERMISSION_MODE_MANUAL)
        self.assertEqual(normalize_permission_mode("Accept-Edits"), PERMISSION_MODE_ACCEPT_EDITS)
        self.assertEqual(normalize_permission_mode("accept_edits"), PERMISSION_MODE_ACCEPT_EDITS)
        self.assertEqual(normalize_permission_mode(" plan "), PERMISSION_MODE_PLAN)
        self.assertEqual(normalize_permission_mode("read-only"), PERMISSION_MODE_PLAN)

    def test_unknown_values_are_rejected(self) -> None:
        self.assertIsNone(normalize_permission_mode("yolo"))
        self.assertIsNone(normalize_permission_mode(""))
        self.assertIsNone(normalize_permission_mode(None))


class DecidePermissionTests(unittest.TestCase):
    def test_manual_always_prompts(self) -> None:
        for is_write, is_edit in [(False, False), (True, False), (True, True)]:
            decision = decide_permission(PERMISSION_MODE_MANUAL, is_write=is_write, is_file_edit=is_edit)
            self.assertEqual(decision.action, "prompt")
            self.assertFalse(decision.decided)

    def test_plan_denies_writes_and_allows_reads(self) -> None:
        write = decide_permission(PERMISSION_MODE_PLAN, is_write=True, is_file_edit=True)
        self.assertEqual(write.action, "deny")
        self.assertEqual(write.reason, PLAN_MODE_DENY_REASON)
        read = decide_permission(PERMISSION_MODE_PLAN, is_write=False, is_file_edit=False)
        self.assertEqual(read.action, "allow")

    def test_accept_edits_only_auto_approves_snapshotable_file_edits(self) -> None:
        edit = decide_permission(PERMISSION_MODE_ACCEPT_EDITS, is_write=True, is_file_edit=True)
        self.assertEqual(edit.action, "allow")
        non_file_write = decide_permission(PERMISSION_MODE_ACCEPT_EDITS, is_write=True, is_file_edit=False)
        self.assertEqual(non_file_write.action, "prompt")
        read = decide_permission(PERMISSION_MODE_ACCEPT_EDITS, is_write=False, is_file_edit=False)
        self.assertEqual(read.action, "prompt")


class _Bridge:
    def __init__(self, answer):
        self._answer = answer

    def is_write_tool(self, name):
        return self._answer


class BridgeDeclarationTests(unittest.TestCase):
    def test_declared_answer_wins_and_none_defers(self) -> None:
        self.assertTrue(bridge_declares_write(_Bridge(True), "anything"))
        self.assertFalse(bridge_declares_write(_Bridge(False), "anything"))
        self.assertIsNone(bridge_declares_write(_Bridge(None), "anything"))
        self.assertIsNone(bridge_declares_write(object(), "anything"))


class PermissionPromptTests(unittest.TestCase):
    def test_prompt_only_for_plan_mode(self) -> None:
        self.assertEqual(build_permission_mode_prompt(PERMISSION_MODE_MANUAL), "")
        self.assertEqual(build_permission_mode_prompt(PERMISSION_MODE_ACCEPT_EDITS), "")
        plan = build_permission_mode_prompt(PERMISSION_MODE_PLAN)
        self.assertIn("plan mode", plan.lower())
        self.assertIn("numbered plan", plan)


if __name__ == "__main__":
    unittest.main()
