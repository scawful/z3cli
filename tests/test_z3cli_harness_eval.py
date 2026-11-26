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


if __name__ == "__main__":
    unittest.main()
