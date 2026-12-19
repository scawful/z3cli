"""Unit tests for the MAGI eval bridge and outcome_eval round-trip compatibility."""

from __future__ import annotations

import io
import json
import unittest
import urllib.error
from typing import Any
from unittest.mock import patch

from app.magi_eval_bridge import (
    DEFAULT_MAGI_EVAL_ENDPOINT,
    MagiEvalClient,
    MagiEvalError,
    magi_receipt_to_outcome_report,
)
from app.outcome_eval import REPORT_SCHEMA, STATUS_PASS, compare_reports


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


if __name__ == "__main__":
    unittest.main()
