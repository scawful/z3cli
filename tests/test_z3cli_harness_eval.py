import importlib.util
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "run_z3cli_harness_eval.py"
SPEC = importlib.util.spec_from_file_location("run_z3cli_harness_eval", SCRIPT_PATH)
assert SPEC is not None and SPEC.loader is not None
harness_eval = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = harness_eval
SPEC.loader.exec_module(harness_eval)


class Z3cliHarnessEvalTests(unittest.IsolatedAsyncioTestCase):
    async def test_default_eval_pack_passes_completely_offline(self) -> None:
        report = await harness_eval.run_offline_eval(harness_eval.DEFAULT_PACK)
        self.assertEqual(report["passed"], report["total"], msg=json.dumps(report["results"], indent=2))
        self.assertGreaterEqual(report["total"], 22)
        self.assertEqual(report["pass_rate"], 1.0)
        self.assertIn("frontier_cli_subagent", report["categories"])
        self.assertIn("afs_skills_bridge", report["categories"])
        self.assertIn("workbench_rpc", report["categories"])
        for category in ("engine_reliability", "safety_gates", "context_budget", "tool_routing"):
            self.assertIn(category, report["categories"])

    async def test_report_has_per_task_timing_for_eval_lab(self) -> None:
        report = await harness_eval.run_offline_eval(harness_eval.DEFAULT_PACK)
        self.assertGreater(report["timing"]["wall_s"], 0.0)
        for row in report["results"]:
            self.assertIsInstance(row["duration_s"], float, msg=row["id"])
            self.assertTrue(row["description"], msg=row["id"])

    async def test_category_and_id_filters_narrow_the_run(self) -> None:
        by_cat = await harness_eval.run_offline_eval(harness_eval.DEFAULT_PACK, categories=["safety_gates"])
        self.assertEqual(set(by_cat["categories"]), {"safety_gates"})
        self.assertEqual(by_cat["total"], 2)
        by_id = await harness_eval.run_offline_eval(harness_eval.DEFAULT_PACK, ids=["dup_tool_guard"])
        self.assertEqual([r["id"] for r in by_id["results"]], ["h_eng_dup_tool_guard_01"])
        with self.assertRaises(ValueError):
            harness_eval.select_rows(harness_eval.load_eval_pack(harness_eval.DEFAULT_PACK), ids=["no-such-row"])

    async def test_failing_eval_reports_error_location_and_duration(self) -> None:
        async def boom() -> dict:
            raise AssertionError("synthetic failure")

        with tempfile.TemporaryDirectory() as tmp:
            pack = Path(tmp) / "pack.jsonl"
            pack.write_text('{"id":"x1","category":"c","kind":"boom"}\n', encoding="utf-8")
            original = dict(harness_eval._RUNNERS)
            harness_eval._RUNNERS["boom"] = boom
            try:
                report = await harness_eval.run_offline_eval(pack)
            finally:
                harness_eval._RUNNERS.clear()
                harness_eval._RUNNERS.update(original)
        row = report["results"][0]
        self.assertFalse(row["passed"])
        self.assertIn("synthetic failure", row["error"])
        self.assertTrue(row["location"].startswith("test_z3cli_harness_eval.py:"), msg=row["location"])
        self.assertIn("duration_s", row)

    def test_every_pack_kind_has_a_runner_and_swift_total_matches(self) -> None:
        rows = harness_eval.load_eval_pack(harness_eval.DEFAULT_PACK)
        ids = [r["id"] for r in rows]
        self.assertEqual(len(ids), len(set(ids)), msg="duplicate eval ids")
        for row in rows:
            self.assertIn(row["kind"], harness_eval._RUNNERS, msg=row["id"])
        swift = (
            Path(__file__).resolve().parents[1]
            / "ios/ZeldaRemoteCore/Sources/ZeldaRemoteCore/EvalSuiteModels.swift"
        ).read_text(encoding="utf-8")
        marker = swift.index('id: "z3cli-harness-offline"')
        block = swift[marker:marker + 800]
        self.assertIn("z3cli_harness_eval_v1.jsonl", block, msg="Swift suite must count cases from the pack file")
        match = re.search(r"declaredCases:\s*(\d+)", block)
        self.assertIsNotNone(match)
        self.assertEqual(int(match.group(1)), len(rows), msg="Swift EvalSuiteSpec fallback drifted from the eval pack")

    def test_load_eval_pack_rejects_malformed_row(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.jsonl"
            bad.write_text('{"id":"x"}\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                harness_eval.load_eval_pack(bad)

    def test_resolve_max_tool_result_caps_local_and_bounded_models(self) -> None:
        from app.shared_runtime import resolve_max_tool_result
        from core.config import ModelConfig

        self.assertEqual(
            resolve_max_tool_result(
                ModelConfig(name="s", model_id="m", provider="studio", tool_profile="*", context_budget=0)
            ),
            12000,
        )
        self.assertEqual(
            resolve_max_tool_result(
                ModelConfig(name="b", model_id="m", provider="openai", tool_profile="*", context_budget=24576)
            ),
            12000,
        )
        self.assertEqual(
            resolve_max_tool_result(
                ModelConfig(name="p", model_id="m", provider="anthropic", tool_profile="oracle-pro", context_budget=0)
            ),
            12000,
        )
        self.assertEqual(
            resolve_max_tool_result(
                ModelConfig(name="c", model_id="m", provider="anthropic", tool_profile="*", context_budget=0)
            ),
            0,
        )

    def test_resolve_keep_tool_round_reasoning_defaults_and_override(self) -> None:
        from app.shared_runtime import resolve_keep_tool_round_reasoning
        from core.config import ModelConfig

        self.assertFalse(
            resolve_keep_tool_round_reasoning(
                ModelConfig(name="local", model_id="m", provider="studio", context_budget=0)
            )
        )
        self.assertFalse(
            resolve_keep_tool_round_reasoning(
                ModelConfig(name="bounded", model_id="m", provider="openai", context_budget=32768)
            )
        )
        self.assertTrue(
            resolve_keep_tool_round_reasoning(
                ModelConfig(name="cloud", model_id="m", provider="anthropic", context_budget=0)
            )
        )
        self.assertTrue(
            resolve_keep_tool_round_reasoning(
                ModelConfig(
                    name="override",
                    model_id="m",
                    provider="studio",
                    context_budget=32768,
                    keep_tool_round_reasoning=True,
                )
            )
        )

    def test_done_params_includes_rounds_and_recovery_only_when_set(self) -> None:
        from app.ipc_schema import done_params

        clean = done_params(prompt_tokens=10, completion_tokens=5, total_tokens=15, end_status="success")
        self.assertNotIn("rounds", clean)
        self.assertNotIn("recovered_from_length", clean)

        recovered = done_params(
            prompt_tokens=10,
            completion_tokens=5,
            total_tokens=15,
            end_status="success",
            stop_reason="recovered_length",
            rounds=[{"round": 1, "prompt_tokens": 10, "output_tokens": 5}],
            recovered_from_length=True,
        )
        self.assertEqual(recovered["rounds"], [{"round": 1, "prompt_tokens": 10, "output_tokens": 5}])
        self.assertTrue(recovered["recovered_from_length"])


if __name__ == "__main__":
    unittest.main()
