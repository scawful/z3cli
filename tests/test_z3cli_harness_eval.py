import importlib.util
import json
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
        self.assertGreaterEqual(report["total"], 14)
        self.assertEqual(report["pass_rate"], 1.0)
        self.assertIn("frontier_cli_subagent", report["categories"])
        self.assertIn("afs_skills_bridge", report["categories"])
        self.assertIn("workbench_rpc", report["categories"])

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
