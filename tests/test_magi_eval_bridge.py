"""Unit tests for the MAGI eval bridge and outcome_eval round-trip compatibility."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from app.magi_eval_bridge import (
    DEFAULT_MAGI_EVAL_ENDPOINT,
    MagiEvalClient,
    MagiEvalError,
    magi_receipt_to_outcome_report,
)
from app.outcome_eval import REPORT_SCHEMA, STATUS_PASS, compare_reports

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_script_module(name: str, rel_path: str) -> Any:
    path = REPO_ROOT / rel_path
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


run_magi_eval = _load_script_module("run_magi_eval_script", "scripts/run_magi_eval.py")
compare_outcome_reports = _load_script_module(
    "compare_outcome_reports_script", "scripts/compare_outcome_reports.py"
)


class _FakeHTTPResponse:
    def __init__(self, payload: Any, status: int = 200) -> None:
        self._raw = (
            payload.encode("utf-8")
            if isinstance(payload, str)
            else json.dumps(payload).encode("utf-8")
        )
        self.status = status

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> "_FakeHTTPResponse":
        return self

    def __exit__(self, *_args: object) -> None:
        return None


def _sample_receipt(
    *,
    model: str = "hylia",
    results: list[dict[str, Any]] | None = None,
    overall: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "run_id": "run-20261219-01",
        "suite": "oracle-asm-core",
        "candidate_model": model,
        "overall": overall if overall is not None else {"passed": 2, "total": 3, "pass_rate": 0.6667},
        "results": results
        if results is not None
        else [
            {
                "case_id": "lorom_bank_wrap",
                "gate": "asm_safety",
                "passed": True,
                "reasons": [],
                "latency_ms": 420,
                "prompt_tokens": 500,
                "completion_tokens": 180,
                "tool_calls": 2,
            },
            {
                "case_id": "php_plp_balance",
                "gate": "asm_safety",
                "passed": True,
                "reasons": ["balanced stack"],
                "latency_ms": 380,
                "prompt_tokens": 450,
                "completion_tokens": 120,
                "tool_calls": 1,
            },
            {
                "case_id": "z3ed_room_verify",
                "gate": "tool_use",
                "passed": False,
                "reasons": ["wrong flag --rom-path", "missing dry-run"],
                "latency_ms": 950,
                "prompt_tokens": 600,
                "completion_tokens": 210,
                "tool_calls": 3,
            },
        ],
    }


class MagiEvalClientTests(unittest.TestCase):
    def test_defaults_and_endpoint_normalization(self) -> None:
        client = MagiEvalClient(endpoint="http://127.0.0.1:18776/", bearer_token="tok-123", profile="mac-studio")
        self.assertEqual(client.endpoint, DEFAULT_MAGI_EVAL_ENDPOINT)
        self.assertEqual(client.bearer_token, "tok-123")
        self.assertEqual(client.profile, "mac-studio")
        with self.assertRaises(ValueError):
            MagiEvalClient(endpoint="   ")

    def test_list_suites_and_runs_and_get_run_and_job(self) -> None:
        captured: list[tuple[str, str, dict[str, str], bytes | None]] = []
        responses = [
            {"suites": [{"id": "s1", "name": "Oracle Core", "total_cases": 12, "gates": ["asm"], "sha256": "abc"}]},
            {"runs": [{"run_id": "r1", "generated_at": "2026-12-19T00:00:00Z", "receipt_count": 2, "has_kv_bench": True, "targets": ["hylia"]}]},
            {"run_id": "run/with space", "suite": "s1", "receipts": [_sample_receipt()], "kv_cache_benchmarks": []},
            {"job_id": "job-42", "status": "completed", "run_id": "r1", "result": {"ok": True}},
        ]

        def fake_urlopen(req: Any, timeout: float = 0.0) -> _FakeHTTPResponse:
            captured.append((req.get_method(), req.full_url, dict(req.header_items()), req.data))
            return _FakeHTTPResponse(responses.pop(0))

        client = MagiEvalClient(bearer_token="secret-token", profile="workstation")
        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            suites = client.list_suites()
            runs = client.list_runs(limit=10)
            run_detail = client.get_run("run/with space")
            job = client.get_job("job-42")

        self.assertEqual(suites["suites"][0]["id"], "s1")
        self.assertEqual(runs["runs"][0]["run_id"], "r1")
        self.assertEqual(run_detail["suite"], "s1")
        self.assertEqual(job["status"], "completed")

        self.assertEqual(captured[0][0], "GET")
        self.assertEqual(captured[0][1], "http://127.0.0.1:18776/v1/evals/suites")
        self.assertEqual(captured[0][2]["Authorization"], "Bearer secret-token")
        self.assertEqual(captured[0][2]["X-magi-profile"], "workstation")

        self.assertEqual(captured[1][1], "http://127.0.0.1:18776/v1/evals/runs?limit=10")
        self.assertEqual(captured[2][1], "http://127.0.0.1:18776/v1/evals/runs/run%2Fwith%20space")
        self.assertEqual(captured[3][1], "http://127.0.0.1:18776/v1/evals/jobs/job-42")

    def test_start_run_serializes_async_and_inherits_profile(self) -> None:
        captured_bodies: list[dict[str, Any]] = []

        def fake_urlopen(req: Any, timeout: float = 0.0) -> _FakeHTTPResponse:
            self.assertEqual(req.get_method(), "POST")
            self.assertEqual(req.full_url, "http://127.0.0.1:18776/v1/evals/run")
            captured_bodies.append(json.loads(req.data.decode("utf-8")))
            return _FakeHTTPResponse({"job_id": "job-99", "status": "queued", "run_id": "r99"})

        client = MagiEvalClient(profile="mechanica")
        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = client.start_run(
                suite="oracle-asm-core",
                targets=["hylia", "zelda"],
                gates=["asm_safety"],
                kv_bench=True,
                dry_run=False,
                save=True,
                async_run=True,
            )

        self.assertEqual(res["job_id"], "job-99")
        self.assertEqual(
            captured_bodies[0],
            {
                "suite": "oracle-asm-core",
                "targets": ["hylia", "zelda"],
                "profile": "mechanica",
                "gates": ["asm_safety"],
                "kv_bench": True,
                "dry_run": False,
                "save": True,
                "async": True,
            },
        )

    def test_compare_runs_by_id_and_inline_receipts(self) -> None:
        captured_bodies: list[dict[str, Any]] = []

        def fake_urlopen(req: Any, timeout: float = 0.0) -> _FakeHTTPResponse:
            self.assertEqual(req.get_method(), "POST")
            self.assertEqual(req.full_url, "http://127.0.0.1:18776/v1/evals/compare")
            captured_bodies.append(json.loads(req.data.decode("utf-8")))
            return _FakeHTTPResponse({"pass_rate_delta": 0.25})

        client = MagiEvalClient()
        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res_ids = client.compare_runs(baseline_id="run-a", candidate_id="run-b")
            res_inline = client.compare_runs(
                baseline=_sample_receipt(model="nayru"),
                candidate=_sample_receipt(model="hylia"),
            )

        self.assertEqual(res_ids["pass_rate_delta"], 0.25)
        self.assertEqual(res_inline["pass_rate_delta"], 0.25)
        self.assertEqual(captured_bodies[0], {"baseline_id": "run-a", "candidate_id": "run-b"})
        self.assertEqual(captured_bodies[1]["baseline"]["candidate_model"], "nayru")
        self.assertEqual(captured_bodies[1]["candidate"]["candidate_model"], "hylia")

        with self.assertRaises(ValueError):
            client.compare_runs(baseline_id="only-one")
        with self.assertRaises(ValueError):
            client.compare_runs()

    def test_http_url_and_json_errors_raise_magi_eval_error(self) -> None:
        client = MagiEvalClient()

        http_err = urllib.error.HTTPError(
            url="http://127.0.0.1:18776/v1/evals/runs/missing",
            code=404,
            msg="Not Found",
            hdrs={},  # type: ignore[arg-type]
            fp=io.BytesIO(b'{"error":"run not found"}'),
        )
        with patch("urllib.request.urlopen", side_effect=http_err):
            with self.assertRaises(MagiEvalError) as ctx:
                client.get_run("missing")
        self.assertEqual(ctx.exception.status_code, 404)
        self.assertIn("run not found", ctx.exception.body)

        with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("connection refused")):
            with self.assertRaises(MagiEvalError):
                client.list_suites()

        with patch("urllib.request.urlopen", return_value=_FakeHTTPResponse("not-json")):
            with self.assertRaises(MagiEvalError):
                client.list_runs()

        with self.assertRaises(ValueError):
            client.get_run("   ")
        with self.assertRaises(ValueError):
            client.get_job("")


class MagiReceiptConversionTests(unittest.TestCase):
    def test_magi_receipt_to_outcome_report_matches_v1_schema(self) -> None:
        receipt = _sample_receipt(model="hylia")
        report = magi_receipt_to_outcome_report(receipt)

        self.assertEqual(report["schema"], REPORT_SCHEMA)
        self.assertEqual(report["model"], "hylia")
        self.assertEqual(report["passed"], 2)
        self.assertEqual(report["total"], 3)
        self.assertAlmostEqual(report["pass_rate"], 0.6667, places=4)
        self.assertAlmostEqual(report["pass_at_1"], 0.6667, places=4)
        self.assertEqual(report["by_category"], {"asm_safety": {"passed": 2, "total": 2}, "tool_use": {"passed": 0, "total": 1}})
        self.assertEqual(report["statuses"], {STATUS_PASS: 2, "fail": 1})
        self.assertAlmostEqual(report["timing"]["wall_s"], 1.75, places=3)
        self.assertEqual(report["tokens"], {"prompt": 1550, "completion": 510, "total": 2060})
        self.assertEqual(report["tool_calls"], {"total": 6, "mean": 2.0})
        self.assertEqual(report["magi"]["run_id"], "run-20261219-01")

        failed_row = next(row for row in report["results"] if row["task_id"] == "z3ed_room_verify")
        self.assertFalse(failed_row["passed"])
        self.assertEqual(failed_row["detail"], "wrong flag --rom-path; missing dry-run")
        self.assertEqual(failed_row["duration_s"], 0.95)

    def test_round_trip_through_outcome_eval_compare_reports(self) -> None:
        baseline_receipt = _sample_receipt(
            model="nayru",
            results=[
                {"case_id": "case_a", "gate": "asm", "passed": True, "reasons": [], "latency_ms": 500},
                {"case_id": "case_b", "gate": "asm", "passed": False, "reasons": ["bad width"], "latency_ms": 600},
                {"case_id": "case_c", "gate": "tools", "passed": True, "reasons": [], "latency_ms": 700},
            ],
        )
        candidate_receipt = _sample_receipt(
            model="hylia",
            results=[
                {"case_id": "case_a", "gate": "asm", "passed": True, "reasons": [], "latency_ms": 400},
                {"case_id": "case_b", "gate": "asm", "passed": True, "reasons": ["fixed SEP/REP"], "latency_ms": 450},
                {"case_id": "case_c", "gate": "tools", "passed": False, "reasons": ["timeout"], "latency_ms": 1200},
                {"case_id": "case_d", "gate": "vision", "passed": True, "reasons": [], "latency_ms": 300},
            ],
        )

        baseline_report = magi_receipt_to_outcome_report(baseline_receipt)
        candidate_report = magi_receipt_to_outcome_report(candidate_receipt)
        comparison = compare_reports(baseline_report, candidate_report)

        self.assertEqual(comparison["schema"], "z3cli.outcome_compare.v1")
        self.assertEqual(comparison["baseline"]["model"], "nayru")
        self.assertEqual(comparison["candidate"]["model"], "hylia")
        self.assertEqual(comparison["counts"], {
            "same": 1,
            "improved": 1,
            "regressed": 1,
            "only_baseline": 0,
            "only_candidate": 1,
        })
        by_id = {row["task_id"]: row["change"] for row in comparison["tasks"]}
        self.assertEqual(by_id, {
            "case_a": "same",
            "case_b": "improved",
            "case_c": "regressed",
            "case_d": "only_candidate",
        })


class RunMagiEvalCLITests(unittest.TestCase):
    def test_suites_and_runs_subcommands_and_env_wiring(self) -> None:
        fake_client = MagicMock()
        fake_client.list_suites.return_value = {
            "suites": [
                {
                    "id": "oracle-asm-core",
                    "name": "Oracle ASM Core",
                    "total_cases": 12,
                    "gates": ["asm_safety", "tool_use"],
                    "sha256": "0123456789abcdef9999",
                }
            ]
        }
        fake_client.list_runs.return_value = {
            "runs": [
                {
                    "run_id": "run-01",
                    "generated_at": "2026-12-19T00:00:00Z",
                    "targets": ["hylia", "nayru"],
                    "receipt_count": 2,
                    "has_kv_bench": True,
                }
            ]
        }

        with (
            patch.dict(os.environ, {"MAGI_ENDPOINT": "http://10.0.0.5:18776", "MY_CUSTOM_TOKEN": "tok-xyz"}),
            patch.object(run_magi_eval, "MagiEvalClient", return_value=fake_client) as mock_cls,
        ):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = run_magi_eval.main(["--token-env", "MY_CUSTOM_TOKEN", "--profile", "mac-studio", "suites"])
            self.assertEqual(rc, 0)
            self.assertIn("oracle-asm-core", out.getvalue())
            self.assertIn("0123456789ab", out.getvalue())
            mock_cls.assert_called_once_with(
                endpoint="http://10.0.0.5:18776",
                bearer_token="tok-xyz",
                profile="mac-studio",
                timeout_s=30.0,
            )

            out_runs = io.StringIO()
            with contextlib.redirect_stdout(out_runs):
                rc_runs = run_magi_eval.main(["runs", "--limit", "5", "--json"])
            self.assertEqual(rc_runs, 0)
            fake_client.list_runs.assert_called_once_with(limit=5)
            parsed = json.loads(out_runs.getvalue())
            self.assertEqual(parsed["runs"][0]["run_id"], "run-01")

    def test_run_wait_polls_job_and_writes_outcome_json_out(self) -> None:
        fake_client = MagicMock()
        fake_client.start_run.return_value = {"job_id": "job-77", "status": "queued", "run_id": "run-77"}
        fake_client.get_job.side_effect = [
            {"job_id": "job-77", "status": "running", "run_id": "run-77"},
            {"job_id": "job-77", "status": "completed", "run_id": "run-77", "result": {"ok": True}},
        ]
        fake_client.get_run.return_value = {
            "schema_version": 1,
            "run_id": "run-77",
            "suite": "oracle-asm-core",
            "receipts": [_sample_receipt(model="hylia"), _sample_receipt(model="nayru")],
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "nested" / "hylia_outcome.json"
            with (
                patch.object(run_magi_eval, "MagiEvalClient", return_value=fake_client),
                patch.object(run_magi_eval.time, "sleep") as mock_sleep,
            ):
                stdout = io.StringIO()
                with contextlib.redirect_stdout(stdout):
                    rc = run_magi_eval.main(
                        [
                            "--endpoint",
                            "http://127.0.0.1:18776",
                            "run",
                            "--suite",
                            "oracle-asm-core",
                            "--targets",
                            "hylia",
                            "nayru",
                            "--kv-bench",
                            "--no-save",
                            "--wait",
                            "--poll-interval",
                            "0.1",
                            "--outcome-json-out",
                            str(out_path),
                        ]
                    )

            self.assertEqual(rc, 0)
            self.assertEqual(mock_sleep.call_count, 2)
            fake_client.start_run.assert_called_once_with(
                suite="oracle-asm-core",
                targets=["hylia", "nayru"],
                profile=None,
                gates=None,
                kv_bench=True,
                dry_run=None,
                save=False,
                async_run=True,
            )
            fake_client.get_run.assert_called_once_with("run-77")
            self.assertTrue(out_path.exists())
            converted = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(converted["schema"], REPORT_SCHEMA)
            self.assertEqual(converted["model"], "hylia")
            self.assertEqual(converted["passed"], 2)
            self.assertEqual(converted["total"], 3)
            self.assertIn("hylia", stdout.getvalue())
            self.assertIn(str(out_path), stdout.getvalue())

    def test_run_failed_job_and_missing_receipt_for_outcome_out(self) -> None:
        fake_client = MagicMock()
        fake_client.start_run.return_value = {"job_id": "job-fail", "status": "failed", "error": "oom"}

        with patch.object(run_magi_eval, "MagiEvalClient", return_value=fake_client):
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                rc = run_magi_eval.main(["run", "--suite", "s1", "--targets", "hylia", "--wait"])
            self.assertEqual(rc, 1)
            self.assertIn("oom", stderr.getvalue())

        fake_client.start_run.return_value = {"job_id": "job-queued", "status": "queued"}
        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "out.json"
            with patch.object(run_magi_eval, "MagiEvalClient", return_value=fake_client):
                stderr = io.StringIO()
                with contextlib.redirect_stderr(stderr):
                    rc = run_magi_eval.main(
                        ["run", "--suite", "s1", "--targets", "hylia", "--outcome-json-out", str(out_path)]
                    )
                self.assertEqual(rc, 2)
                self.assertIn("no receipt available", stderr.getvalue())

    def test_compare_subcommand_passes_targets_and_renders_summary_and_json(self) -> None:
        fake_client = MagicMock()
        fake_client.compare_runs.return_value = {
            "baseline": {"model": "nayru", "passed": 2, "total": 3, "pass_rate": 0.6667},
            "candidate": {"model": "hylia", "passed": 3, "total": 3, "pass_rate": 1.0},
            "pass_rate_delta": 0.3333,
            "counts": {"same": 2, "improved": 1, "regressed": 0},
        }

        with patch.object(run_magi_eval, "MagiEvalClient", return_value=fake_client):
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                rc = run_magi_eval.main(
                    [
                        "compare",
                        "run-base",
                        "run-cand",
                        "--baseline-target",
                        "nayru",
                        "--candidate-target",
                        "hylia",
                    ]
                )
            self.assertEqual(rc, 0)
            fake_client.compare_runs.assert_called_once_with(
                baseline_id="run-base",
                candidate_id="run-cand",
                baseline_target="nayru",
                candidate_target="hylia",
            )
            text = stdout.getvalue()
            self.assertIn("nayru", text)
            self.assertIn("hylia", text)
            self.assertIn("+0.3333", text)

            stdout_json = io.StringIO()
            with contextlib.redirect_stdout(stdout_json):
                rc_json = run_magi_eval.main(["compare", "run-base", "run-cand", "--json"])
            self.assertEqual(rc_json, 0)
            self.assertEqual(json.loads(stdout_json.getvalue())["pass_rate_delta"], 0.3333)


class CompareOutcomeReportsMagiTests(unittest.TestCase):
    def test_compare_magi_run_jsons_with_target_selection(self) -> None:
        base_run = {
            "schema_version": 1,
            "run_id": "run-base",
            "suite": "oracle-asm-core",
            "receipts": [
                _sample_receipt(
                    model="din",
                    results=[{"case_id": "case_a", "gate": "asm", "passed": False, "latency_ms": 200}],
                ),
                _sample_receipt(
                    model="nayru",
                    results=[
                        {"case_id": "case_a", "gate": "asm", "passed": True, "latency_ms": 500},
                        {"case_id": "case_b", "gate": "asm", "passed": False, "reasons": ["bad width"], "latency_ms": 600},
                    ],
                ),
            ],
        }
        cand_run = {
            "schema_version": 1,
            "run_id": "run-cand",
            "suite": "oracle-asm-core",
            "receipts": [
                _sample_receipt(
                    model="hylia",
                    results=[
                        {"case_id": "case_a", "gate": "asm", "passed": True, "latency_ms": 400},
                        {"case_id": "case_b", "gate": "asm", "passed": True, "latency_ms": 450},
                    ],
                ),
            ],
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            base_path = Path(tmpdir) / "base_run.json"
            cand_path = Path(tmpdir) / "cand_run.json"
            base_path.write_text(json.dumps(base_run), encoding="utf-8")
            cand_path.write_text(json.dumps(cand_run), encoding="utf-8")

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                rc = compare_outcome_reports.main(
                    [
                        str(base_path),
                        str(cand_path),
                        "--baseline-target",
                        "nayru",
                        "--candidate-target",
                        "hylia",
                        "--json",
                    ]
                )
            self.assertEqual(rc, 0)
            comparison = json.loads(stdout.getvalue())
            self.assertEqual(comparison["schema"], "z3cli.outcome_compare.v1")
            self.assertEqual(comparison["baseline"]["model"], "nayru")
            self.assertEqual(comparison["candidate"]["model"], "hylia")
            self.assertEqual(comparison["counts"]["improved"], 1)
            self.assertEqual(comparison["counts"]["same"], 1)

            # Missing target yields clean error (exit 2)
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                rc_err = compare_outcome_reports.main(
                    [str(base_path), str(cand_path), "--baseline-target", "nonexistent"]
                )
            self.assertEqual(rc_err, 2)
            self.assertIn("nonexistent", stderr.getvalue())

    def test_compare_native_v1_and_raw_single_magi_receipt(self) -> None:
        native_baseline = magi_receipt_to_outcome_report(
            _sample_receipt(
                model="nayru",
                results=[
                    {"case_id": "case_a", "gate": "asm", "passed": True, "latency_ms": 500},
                    {"case_id": "case_b", "gate": "asm", "passed": False, "latency_ms": 600},
                ],
            )
        )
        raw_cand_receipt = _sample_receipt(
            model="hylia",
            results=[
                {"case_id": "case_a", "gate": "asm", "passed": True, "latency_ms": 400},
                {"case_id": "case_b", "gate": "asm", "passed": True, "latency_ms": 450},
            ],
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            base_path = Path(tmpdir) / "native.json"
            cand_path = Path(tmpdir) / "receipt.json"
            base_path.write_text(json.dumps(native_baseline), encoding="utf-8")
            cand_path.write_text(json.dumps(raw_cand_receipt), encoding="utf-8")

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                rc = compare_outcome_reports.main([str(base_path), str(cand_path)])
            self.assertEqual(rc, 0)
            rendered = stdout.getvalue()
            self.assertIn("| model | nayru | hylia |", rendered)
            self.assertIn("improved: 1", rendered)


if __name__ == "__main__":
    unittest.main()
