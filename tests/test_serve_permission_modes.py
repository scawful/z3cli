import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.serve import ServeState, build_ready_params, handle_command
from app.write_review import prepare_write_context


EDIT_ARGS = '{"path":"src/main.asm","edits":[{"oldText":"lda #$01\\n","newText":"lda #$02\\n"}]}'


class ServePermissionModeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.workspace = Path(self._tmp.name)
        self.target = self.workspace / "src" / "main.asm"
        self.target.parent.mkdir(parents=True, exist_ok=True)
        self.target.write_text("lda #$01\n", encoding="utf-8")
        self.state = ServeState()
        self.state.workspace = self.workspace
        self.state.verify_hooks = False
        self.notifications: list[tuple[str, dict | None]] = []
        self.responses: list[tuple[int, object, str | None]] = []
        self._patches = [
            patch("app.serve._notify", side_effect=lambda m, p=None: self.notifications.append((m, p))),
            patch(
                "app.serve._respond",
                side_effect=lambda req_id, result=None, error=None: self.responses.append((req_id, result, error)),
            ),
            patch("app.serve._schedule_ready_notification", lambda state: None),
            patch("app.serve._persist_state", lambda *a, **k: None),
        ]
        for item in self._patches:
            item.start()

    def tearDown(self) -> None:
        for item in self._patches:
            item.stop()
        self._tmp.cleanup()

    def _permission_events(self) -> list[dict]:
        return [p for m, p in self.notifications if m == "tool/permission_request" and p is not None]

    async def test_plan_mode_denies_writes_without_prompting(self) -> None:
        self.state.permission_mode = "plan"
        allowed = await self.state._tool_permission_hook("edit_file", EDIT_ARGS, "afs", "c-plan")

        self.assertFalse(allowed)
        self.assertEqual(self.state.pending_permission_call_id, "")
        self.assertEqual(self.state.plan_blocked_count, 1)
        events = self._permission_events()
        self.assertEqual(events[-1]["decision"], "deny")
        self.assertIn("Plan mode", events[-1]["reason"])
        self.assertEqual(self.target.read_text(encoding="utf-8"), "lda #$01\n")

    async def test_plan_mode_allows_read_only_tools(self) -> None:
        self.state.permission_mode = "plan"
        allowed = await self.state._tool_permission_hook("read_file", '{"path":"src/main.asm"}', "afs", "c-read")
        self.assertTrue(allowed)
        self.assertEqual(self._permission_events()[-1]["decision"], "allow")

    async def test_explicit_session_deny_overrides_plan_allowance(self) -> None:
        self.state.permission_mode = "plan"
        self.state.permission_rules["afs:read_file"] = False
        allowed = await self.state._tool_permission_hook("read_file", '{"path":"src/main.asm"}', "afs", "c-deny")
        self.assertFalse(allowed)

    async def test_accept_edits_auto_approves_and_checkpoints_without_review(self) -> None:
        self.state.permission_mode = "accept-edits"
        self.state.tool_call_request_ids["c-acc"] = "req-7"

        allowed = await self.state._tool_permission_hook("edit_file", EDIT_ARGS, "afs", "c-acc")
        self.assertTrue(allowed)
        self.assertEqual(self.state.pending_permission_call_id, "")
        self.assertEqual(self._permission_events()[-1]["decision"], "allow")

        self.target.write_text("lda #$02\n", encoding="utf-8")
        result = await self.state._post_tool_hook("edit_file", EDIT_ARGS, "done", "afs", "c-acc")

        self.assertIn("accepted by accept-edits mode", result)
        self.assertEqual(self.state.pending_review_id, "")
        review_events = [p for m, p in self.notifications if m == "tool/review_request"]
        self.assertEqual(review_events[-1]["decision"], "accept")
        checkpoints = self.state.checkpoints.list()
        self.assertEqual(checkpoints[0]["checkpoint_id"], "req-7")

        rewound = await handle_command(self.state, 31, {"cmd": "/rewind", "args": []})
        self.assertIsNone(self.responses[-1][2], self.responses[-1])
        self.assertEqual(self.target.read_text(encoding="utf-8"), "lda #$01\n")
        self.assertIsNone(rewound)

    async def test_accept_edits_still_prompts_for_non_file_writes(self) -> None:
        self.state.permission_mode = "accept-edits"
        pending = asyncio.create_task(
            self.state._tool_permission_hook("write_thing", '{"room":"0x59"}', "z3ed", "c-z3ed"),
        )
        for _ in range(20):
            if self.state.pending_permission_call_id:
                break
            await asyncio.sleep(0)
        self.assertEqual(self.state.pending_permission_call_id, "c-z3ed")
        self.state.cancel_requested = True
        self.state.cancel_pending_prompts()
        self.assertFalse(await asyncio.wait_for(pending, timeout=1))

    async def test_rewind_command_reports_conflicts_as_errors(self) -> None:
        self.state.permission_mode = "accept-edits"
        self.state.tool_call_request_ids["c-conf"] = "req-8"
        await self.state._tool_permission_hook("edit_file", EDIT_ARGS, "afs", "c-conf")
        self.target.write_text("lda #$02\n", encoding="utf-8")
        await self.state._post_tool_hook("edit_file", EDIT_ARGS, "done", "afs", "c-conf")
        self.target.write_text("lda #$09\n", encoding="utf-8")

        await handle_command(self.state, 40, {"cmd": "/rewind", "args": ["req-8"]})
        self.assertIn("rewind with force", self.responses[-1][2] or "")
        self.assertEqual(self.target.read_text(encoding="utf-8"), "lda #$09\n")

        await handle_command(self.state, 41, {"cmd": "/rewind", "args": ["req-8", "--force"]})
        self.assertIsNone(self.responses[-1][2])
        self.assertEqual(self.target.read_text(encoding="utf-8"), "lda #$01\n")

    async def test_permission_mode_command_validates_and_sets_mode(self) -> None:
        await handle_command(self.state, 50, {"cmd": "/permission-mode", "args": ["plan"]})
        self.assertEqual(self.state.permission_mode, "plan")
        self.assertIsNone(self.responses[-1][2])

        await handle_command(self.state, 51, {"cmd": "/permission-mode", "args": ["yolo"]})
        self.assertIn("Usage", self.responses[-1][2] or "")
        self.assertEqual(self.state.permission_mode, "plan")

        await handle_command(self.state, 52, {"cmd": "/permission-mode", "args": []})
        self.assertEqual(self.responses[-1][1]["permission_mode"], "plan")

    async def test_budget_command_and_ready_payload_expose_mode_checkpoints_and_usage(self) -> None:
        await handle_command(self.state, 60, {"cmd": "/budget", "args": ["1000"]})
        self.assertEqual(self.state.usage.budget_tokens, 1000)
        await handle_command(self.state, 61, {"cmd": "/budget", "args": ["nope"]})
        self.assertIn("Usage", self.responses[-1][2] or "")

        self.state.usage.record("oracle-fast", 900, 0)
        params = build_ready_params(self.state)
        self.assertEqual(params["permission_mode"], "manual")
        self.assertIn("plan", params["permission_modes"])
        self.assertEqual(params["usage"]["budget"]["level"], "warn")
        self.assertEqual(params["checkpoints"], [])

    async def test_prepare_context_is_unaffected_for_reads(self) -> None:
        self.assertIsNone(prepare_write_context(self.workspace, "read_file", '{"path":"src/main.asm"}', "x"))


if __name__ == "__main__":
    unittest.main()
