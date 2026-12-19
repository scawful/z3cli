import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.ipc_schema import make_notification, verification_result_params
from app.verify import run_verification_hooks, select_verification_commands
from app.visual_baseline import VisualBaselineStore
from core.png_codec import RasterImage, encode_png


class _SmokeBridge:
    def __init__(self, smoke_response: str) -> None:
        self._smoke_response = smoke_response
        self.calls: list[str] = []

    def get_openai_tools(self) -> list[dict]:
        names = ["asm_patch_test", "z3asm_lint"]
        return [{"type": "function", "function": {"name": n, "parameters": {}}} for n in names]

    async def call_tool(self, name: str, arguments: dict) -> str:
        self.calls.append(name)
        if name == "z3asm_lint":
            return json.dumps({"lint.json": {"ok": True}})
        return self._smoke_response


def _solid_png(color: tuple[int, int, int], size: int = 4) -> bytes:
    rgba = bytes(color + (255,)) * (size * size)
    return encode_png(RasterImage(width=size, height=size, rgba=rgba))


def _write_asm_config(workspace: Path, body: str) -> None:
    (workspace / "config").mkdir(parents=True, exist_ok=True)
    (workspace / "config" / "asm_verify.toml").write_text(body, encoding="utf-8")


def _base_asm_config(extra: str = "") -> str:
    return (
        'patch_path = "src/main.asm"\n'
        'scenario = "sanctuary"\n'
        "capture_screenshot = true\n"
        + extra
    )


class BuildGatingTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_build_skips_smoke_test(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / "src").mkdir()
            (workspace / "src" / "main.asm").write_text("lorom\n", encoding="utf-8")
            _write_asm_config(workspace, _base_asm_config(
                f"build_argv = {json.dumps([sys.executable, '-c', 'import sys; sys.exit(3)'])}\n"
            ))
            bridge = _SmokeBridge(json.dumps({"ok": True}))

            summary = await run_verification_hooks(workspace, [workspace / "src" / "main.asm"], bridge=bridge)

        kinds = {result.kind: result for result in summary.results}
        self.assertFalse(kinds["build"].ok)
        self.assertEqual(kinds["build"].exit_code, 3)
        self.assertTrue(kinds["smoke"].skipped)
        self.assertNotIn("asm_patch_test", bridge.calls)
        self.assertFalse(summary.passed)

    async def test_passing_build_runs_smoke_test_and_reports_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / "src").mkdir()
            (workspace / "src" / "main.asm").write_text("lorom\n", encoding="utf-8")
            _write_asm_config(workspace, _base_asm_config(
                f"build_argv = {json.dumps([sys.executable, '-c', 'pass'])}\n"
            ))
            bridge = _SmokeBridge(json.dumps({"ok": True, "assertions": [{"expr": "LinkHealth > 0", "passed": True}]}))

            summary = await run_verification_hooks(workspace, [workspace / "src" / "main.asm"], bridge=bridge)

        kinds = {result.kind: result for result in summary.results}
        self.assertTrue(kinds["build"].ok)
        self.assertTrue(kinds["smoke"].ok)
        self.assertFalse(kinds["smoke"].skipped)
        self.assertEqual(kinds["smoke"].assertions, [{"expr": "LinkHealth > 0", "passed": True}])
        self.assertIn("asm_patch_test", bridge.calls)
        self.assertTrue(summary.passed)

    def test_build_is_never_inferred_from_build_rom_script(self) -> None:
        # A user's ROM build script must not run without explicit config.
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / "src").mkdir()
            (workspace / "src" / "main.asm").write_text("lorom\n", encoding="utf-8")
            (workspace / "build_rom.sh").write_text("exit 1\n", encoding="utf-8")

            commands = select_verification_commands(workspace, [workspace / "src" / "main.asm"])

        self.assertFalse(any(command.kind == "build" for command in commands))

    def test_asar_build_command_uses_configured_entry_and_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / "src").mkdir()
            (workspace / "src" / "main.asm").write_text("lorom\n", encoding="utf-8")
            _write_asm_config(workspace, (
                'asar_entry = "src/main.asm"\n'
                'build_output = "build/out/test.sfc"\n'
            ))
            with patch("app.verify.shutil.which", return_value="/usr/local/bin/asar"):
                commands = select_verification_commands(workspace, [workspace / "src" / "main.asm"])

        builds = [command for command in commands if command.kind == "build"]
        self.assertEqual(len(builds), 1)
        self.assertEqual(builds[0].argv[0], "asar")
        self.assertEqual(builds[0].argv[1], str((workspace / "src" / "main.asm").resolve()))
        self.assertEqual(builds[0].output_path, (workspace / "build" / "out" / "test.sfc").resolve())

    def test_asar_build_is_skipped_when_asar_is_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / "src").mkdir()
            (workspace / "src" / "main.asm").write_text("lorom\n", encoding="utf-8")
            _write_asm_config(workspace, 'asar_entry = "src/main.asm"\n')
            with patch("app.verify.shutil.which", return_value=None):
                commands = select_verification_commands(workspace, [workspace / "src" / "main.asm"])

        self.assertFalse(any(command.kind == "build" for command in commands))


class VisualBaselineTests(unittest.IsolatedAsyncioTestCase):
    async def _run_smoke(self, workspace: Path, screenshot: Path, *, ok: bool) -> object:
        _write_asm_config(workspace, _base_asm_config())
        bridge = _SmokeBridge(json.dumps({"ok": ok, "screenshot_path": str(screenshot), "assertions": []}))
        summary = await run_verification_hooks(workspace, [workspace / "src" / "main.asm"], bridge=bridge)
        return next(result for result in summary.results if result.kind == "smoke")

    async def test_baseline_lifecycle_created_changed_and_not_advanced_on_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / "src").mkdir()
            (workspace / "src" / "main.asm").write_text("lorom\n", encoding="utf-8")
            shot = workspace / "shot.png"

            shot.write_bytes(_solid_png((0, 0, 0)))
            first = await self._run_smoke(workspace, shot, ok=True)
            self.assertEqual(first.visual["status"], "baseline_created")

            shot.write_bytes(_solid_png((255, 255, 255)))
            failing = await self._run_smoke(workspace, shot, ok=False)
            self.assertEqual(failing.visual["status"], "changed")
            self.assertEqual(failing.visual["changed_pixels"], 16)
            self.assertFalse(failing.visual["advanced"])
            diff_path = Path(failing.visual["diff_path"])
            self.assertTrue(diff_path.is_file())

            # The failing run must not have replaced the baseline, so the same image still differs.
            again = await self._run_smoke(workspace, shot, ok=True)
            self.assertEqual(again.visual["status"], "changed")
            self.assertTrue(again.visual["advanced"])

            third = await self._run_smoke(workspace, shot, ok=True)
            self.assertEqual(third.visual["status"], "match")

    async def test_unreadable_screenshot_reports_error_without_failing_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / "src").mkdir()
            (workspace / "src" / "main.asm").write_text("lorom\n", encoding="utf-8")
            shot = workspace / "shot.png"
            shot.write_bytes(b"not a png")
            result = await self._run_smoke(workspace, shot, ok=True)
            self.assertTrue(result.ok)
            self.assertEqual(result.visual["status"], "error")

    def test_store_reports_size_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            store = VisualBaselineStore(workspace)
            shot = workspace / "a.png"
            shot.write_bytes(_solid_png((1, 1, 1), size=4))
            store.compare("room 1", shot, advance=True)
            shot.write_bytes(_solid_png((1, 1, 1), size=5))
            result = store.compare("room 1", shot, advance=True)
            self.assertEqual(result["status"], "size_changed")
            self.assertTrue(result["size_mismatch"])
            self.assertIn(".z3studio", str(store.paths_for("room 1")["baseline"]))
            self.assertEqual(store.paths_for("room 1")["baseline"].name, "room_1.png")


class VerificationPayloadTests(unittest.IsolatedAsyncioTestCase):
    async def test_payload_matches_ipc_contract_and_reports_overall_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / "src").mkdir()
            (workspace / "src" / "main.asm").write_text("lorom\n", encoding="utf-8")
            _write_asm_config(workspace, _base_asm_config(
                f"build_argv = {json.dumps([sys.executable, '-c', 'import sys; sys.exit(1)'])}\n"
            ))
            bridge = _SmokeBridge(json.dumps({"ok": True}))
            summary = await run_verification_hooks(workspace, [workspace / "src" / "main.asm"], bridge=bridge)

        params = verification_result_params(
            review_id="rev-1",
            name="write_file",
            server="fake",
            summary=summary,
        )
        self.assertFalse(params["ok"])
        self.assertEqual(params["review_id"], "rev-1")
        self.assertEqual({row["kind"] for row in params["results"]}, {"build", "lint", "smoke"})
        smoke_row = next(row for row in params["results"] if row["kind"] == "smoke")
        self.assertTrue(smoke_row["skipped"])
        notification = make_notification("verification/result", params)
        self.assertEqual(notification["method"], "verification/result")
        json.dumps(notification)  # must be serializable


if __name__ == "__main__":
    unittest.main()
