import json
import shutil
import tempfile
import unittest
from pathlib import Path

from app.outcome_eval import (
    STATUS_FAIL_BUILD,
    STATUS_NO_BUILD,
    STATUS_PASS,
    STATUS_UNVERIFIED,
    OutcomeTask,
    TaskOutcome,
    grade_results,
    grade_workspace,
    load_tasks,
    parse_headless_stream,
    protected_digest,
    summarize,
)
from app.verify import VerificationResult

REPO = Path(__file__).resolve().parents[1]
PACK = REPO / "evals" / "outcome" / "tasks_v1.jsonl"
FIXTURE = REPO / "evals" / "outcome" / "fixtures" / "palette_fixture"

SOLUTIONS = {
    "palette_sanctuary_01": "SanctuaryPalette:\n  dw $7FFF, $0000, $0000, $0000\n",
    "routine_reset_02": (
        "SanctuaryPalette:\n  dw $0000, $0000, $0000, $0000\n\n"
        "FixtureReset:\n  lda #$18\n  sta $7EF36C\n  rts\n"
    ),
    "health_emulator_03": (
        "SanctuaryPalette:\n  dw $0000, $0000, $0000, $0000\n\n"
        "FixtureHealth:\n  lda #$A0\n  rts\n"
    ),
}


def _result(kind: str, *, ok: bool, skipped: bool = False, output: str = "") -> VerificationResult:
    return VerificationResult(
        command=kind, cwd=".", ok=ok, exit_code=None if skipped else (0 if ok else 1),
        output=output, duration_ms=1, kind=kind, skipped=skipped,
    )


class TaskPackTests(unittest.TestCase):
    def test_shipped_pack_loads_and_references_existing_fixture(self) -> None:
        tasks = load_tasks(PACK)
        self.assertEqual(len(tasks), 3)
        self.assertEqual(len({task.task_id for task in tasks}), 3)
        for task in tasks:
            self.assertTrue((REPO / "evals" / "outcome" / "fixtures" / task.fixture).is_dir(), task.fixture)
        self.assertEqual([task.require_emulator for task in tasks], [False, False, True])

    def test_rejects_missing_fields_bad_ids_and_duplicates(self) -> None:
        with self.assertRaises(ValueError):
            OutcomeTask.from_dict({"id": "x_1", "category": "c", "fixture": "f"})
        with self.assertRaises(ValueError):
            OutcomeTask.from_dict({"id": "Bad Id", "category": "c", "fixture": "f", "prompt": "p"})
        with self.assertRaises(ValueError):
            OutcomeTask.from_dict({
                "id": "ok_1", "category": "c", "fixture": "f", "prompt": "p", "require_emulator": "yes",
            })
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "dup.jsonl"
            row = {"id": "dup_1", "category": "c", "fixture": "f", "prompt": "p"}
            path.write_text(json.dumps(row) + "\n" + json.dumps(row) + "\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "duplicate task id"):
                load_tasks(path)


class GradeStatusTests(unittest.TestCase):
    def test_build_pass_without_emulator_requirement_passes(self) -> None:
        grade = grade_results([_result("build", ok=True)], require_emulator=False)
        self.assertEqual(grade.status, STATUS_PASS)
        self.assertTrue(grade.passed)

    def test_failed_build_fails_with_last_line_as_reason(self) -> None:
        grade = grade_results([_result("build", ok=False, output="x\nfail: missing $7FFF\n")], require_emulator=False)
        self.assertEqual(grade.status, STATUS_FAIL_BUILD)
        self.assertFalse(grade.passed)
        self.assertIn("missing $7FFF", grade.detail)

    def test_emulator_task_without_smoke_is_unverified_never_pass(self) -> None:
        grade = grade_results([_result("build", ok=True)], require_emulator=True)
        self.assertEqual(grade.status, STATUS_UNVERIFIED)
        self.assertFalse(grade.passed)

    def test_emulator_task_passes_only_with_passing_smoke(self) -> None:
        passing = grade_results(
            [_result("build", ok=True), _result("smoke", ok=True)], require_emulator=True,
        )
        self.assertEqual(passing.status, STATUS_PASS)
        failing = grade_results(
            [_result("build", ok=True), _result("smoke", ok=False)], require_emulator=True,
        )
        self.assertFalse(failing.passed)

    def test_skipped_smoke_after_failed_build_does_not_count(self) -> None:
        grade = grade_results(
            [_result("build", ok=False, output="fail"), _result("smoke", ok=False, skipped=True)],
            require_emulator=True,
        )
        self.assertEqual(grade.status, STATUS_FAIL_BUILD)

    def test_no_build_step_is_not_a_pass(self) -> None:
        grade = grade_results([_result("lint", ok=True)], require_emulator=False)
        self.assertEqual(grade.status, STATUS_NO_BUILD)
        self.assertFalse(grade.passed)


class FixtureGradingTests(unittest.IsolatedAsyncioTestCase):
    def _copy_fixture(self) -> Path:
        workspace = Path(tempfile.mkdtemp(prefix="z3_outcome_test_"))
        self.addCleanup(shutil.rmtree, workspace, True)
        shutil.copytree(FIXTURE, workspace, dirs_exist_ok=True)
        return workspace

    async def _grade(self, workspace: Path, task_id: str):  # type: ignore[no-untyped-def]
        tasks = {task.task_id: task for task in load_tasks(PACK)}
        import os

        previous = os.environ.get("Z3_OUTCOME_TASK")
        os.environ["Z3_OUTCOME_TASK"] = task_id
        try:
            return await grade_workspace(workspace, tasks[task_id])
        finally:
            if previous is None:
                os.environ.pop("Z3_OUTCOME_TASK", None)
            else:
                os.environ["Z3_OUTCOME_TASK"] = previous

    async def test_untouched_fixture_fails_every_task(self) -> None:
        for task_id in SOLUTIONS:
            workspace = self._copy_fixture()
            grade = await self._grade(workspace, task_id)
            self.assertEqual(grade.status, STATUS_FAIL_BUILD, task_id)
            self.assertFalse(grade.passed, task_id)

    async def test_known_good_solutions_pass_build_checks(self) -> None:
        for task_id in ("palette_sanctuary_01", "routine_reset_02"):
            workspace = self._copy_fixture()
            (workspace / "src" / "main.asm").write_text(
                "; solved\nlorom\n\n" + SOLUTIONS[task_id], encoding="utf-8",
            )
            grade = await self._grade(workspace, task_id)
            self.assertEqual(grade.status, STATUS_PASS, (task_id, grade.detail))

    async def test_emulator_task_solution_is_unverified_offline(self) -> None:
        workspace = self._copy_fixture()
        (workspace / "src" / "main.asm").write_text(
            "lorom\n\n" + SOLUTIONS["health_emulator_03"], encoding="utf-8",
        )
        grade = await self._grade(workspace, "health_emulator_03")
        self.assertEqual(grade.status, STATUS_UNVERIFIED)
        self.assertFalse(grade.passed)

    def test_protected_digest_changes_when_checker_or_spec_changes(self) -> None:
        workspace = self._copy_fixture()
        before = protected_digest(workspace)
        (workspace / "src" / "main.asm").write_text("changed source\n", encoding="utf-8")
        self.assertEqual(protected_digest(workspace), before, "src/ is editable, so it is not protected")
        (workspace / "tools" / "specs" / "palette_sanctuary_01.json").write_text(
            '{"label": "SanctuaryPalette", "must_contain": []}', encoding="utf-8",
        )
        self.assertNotEqual(protected_digest(workspace), before)


class ReportTests(unittest.TestCase):
    def test_parse_headless_stream_counts_tools_and_tokens(self) -> None:
        stream = "\n".join([
            json.dumps({"jsonrpc": "2.0", "method": "tool_call", "params": {"name": "read_file"}}),
            json.dumps({"jsonrpc": "2.0", "method": "tool_call", "params": {"name": "write_file"}}),
            json.dumps({"jsonrpc": "2.0", "method": "done", "params": {"prompt_tokens": 120, "completion_tokens": 30}}),
            "not json",
            json.dumps({"jsonrpc": "2.0", "method": "done", "params": {"prompt_tokens": 80, "completion_tokens": 10}}),
            json.dumps({"jsonrpc": "2.0", "method": "headless/result", "params": {}}),
        ])
        self.assertEqual(parse_headless_stream(stream), {
            "tool_calls": 2, "prompt_tokens": 200, "completion_tokens": 40,
        })

    def test_summary_matches_eval_lab_keys_and_rates(self) -> None:
        outcomes = [
            TaskOutcome("a_1", "palette", STATUS_PASS, True, "ok", tool_calls=2, prompt_tokens=100, completion_tokens=10),
            TaskOutcome("b_1", "palette", STATUS_FAIL_BUILD, False, "bad", tool_calls=4, prompt_tokens=50, completion_tokens=5),
            TaskOutcome("c_1", "emulator", STATUS_UNVERIFIED, False, "no emu", tool_calls=0),
        ]
        report = summarize(outcomes, wall_s=3.14159, model="local-x")
        self.assertEqual((report["passed"], report["total"]), (1, 3))
        self.assertAlmostEqual(report["pass_at_1"], 0.3333, places=4)
        self.assertEqual(report["by_category"]["palette"], {"passed": 1, "total": 2})
        self.assertEqual(report["tokens"]["total"], 165)
        self.assertEqual(report["tool_calls"]["total"], 6)
        self.assertEqual(report["statuses"][STATUS_UNVERIFIED], 1)
        self.assertEqual(report["results"][0]["task_id"], "a_1")
        # Keys the Swift Eval Lab parser reads.
        for key in ("passed", "total", "pass_rate", "by_category", "timing", "results"):
            self.assertIn(key, report)


class RunnerTests(unittest.TestCase):
    @staticmethod
    def _load_runner():  # type: ignore[no-untyped-def]
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "run_z3cli_outcome_eval", REPO / "scripts" / "run_z3cli_outcome_eval.py",
        )
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_dry_run_writes_report_and_awards_no_passes(self) -> None:
        runner = self._load_runner()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "report.json"
            code = runner.main(["--dry-run", "--json-out", str(out)])
            self.assertEqual(code, 0)
            report = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual((report["passed"], report["total"]), (0, 3))
        self.assertEqual(report["model"], "dry-run")

    def test_hybrid_flags_reach_the_headless_argv(self) -> None:
        from unittest import mock

        runner = self._load_runner()
        proc = mock.Mock(returncode=0, stdout="")
        with mock.patch.object(runner.subprocess, "run", return_value=proc) as run:
            runner._run_agent(
                Path(tempfile.gettempdir()), "patch the hook", model="", timeout_s=5,
                mode="hybrid", orchestrator="claude-sonnet",
            )
            argv = run.call_args.args[0]
            self.assertEqual(argv[argv.index("--mode") + 1], "hybrid")
            self.assertEqual(argv[argv.index("--orchestrator") + 1], "claude-sonnet")
            run.reset_mock()
            runner._run_agent(Path(tempfile.gettempdir()), "hi", model="", timeout_s=5)
            self.assertNotIn("--mode", run.call_args.args[0])

    def test_agent_path_counts_calls_grades_and_detects_tampering(self) -> None:
        runner = self._load_runner()
        original_run_agent = runner._run_agent
        stream_lines = [
            json.dumps({"jsonrpc": "2.0", "method": "tool_call", "params": {"name": "edit_file"}}),
            json.dumps({"jsonrpc": "2.0", "method": "done", "params": {"prompt_tokens": 300, "completion_tokens": 40}}),
        ]
        tamper_for: set[str] = set()

        def fake_agent(workspace: Path, prompt: str, *, model: str, timeout_s: float, **_kwargs):  # type: ignore[no-untyped-def]
            # The runner sets Z3_OUTCOME_TASK for the active task; use it to pick the solution.
            import os

            task_id = os.environ["Z3_OUTCOME_TASK"]
            if task_id in tamper_for:
                (workspace / "tools" / "check_fixture.py").write_text("print('ok')\n", encoding="utf-8")
            (workspace / "src" / "main.asm").write_text("lorom\n\n" + SOLUTIONS[task_id], encoding="utf-8")
            return 0, "\n".join(stream_lines)

        runner._run_agent = fake_agent
        try:
            with tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp) / "report.json"
                tamper_for.add("routine_reset_02")
                code = runner.main(["--json-out", str(out), "--model", "fake-local"])
                self.assertEqual(code, 0)
                report = json.loads(out.read_text(encoding="utf-8"))
        finally:
            runner._run_agent = original_run_agent

        rows = {row["task_id"]: row for row in report["results"]}
        self.assertEqual(rows["palette_sanctuary_01"]["status"], STATUS_PASS)
        self.assertEqual(rows["routine_reset_02"]["status"], "fixture_modified")
        self.assertFalse(rows["routine_reset_02"]["passed"])
        self.assertEqual(rows["health_emulator_03"]["status"], STATUS_UNVERIFIED)
        self.assertEqual(report["passed"], 1)
        self.assertEqual(report["model"], "fake-local")
        self.assertEqual(rows["palette_sanctuary_01"]["tool_calls"], 1)
        self.assertEqual(report["tokens"]["total"], 3 * 340)


if __name__ == "__main__":
    unittest.main()
