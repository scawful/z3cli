"""Bridge between MAGI mesh router eval endpoints and z3cli outcome_eval reports.

Uses Python stdlib ``urllib.request`` only (no third-party dependencies).
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from app.outcome_eval import REPORT_SCHEMA, STATUS_PASS, TaskOutcome, summarize


DEFAULT_MAGI_EVAL_ENDPOINT = "http://127.0.0.1:18776"
STATUS_FAIL_GATE = "fail"


class MagiEvalError(RuntimeError):
    """Raised when a MAGI eval API request fails or returns invalid data."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        body: str = "",
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.body = body


class MagiEvalClient:
    """HTTP client for MAGI mesh router ``/v1/evals/*`` endpoints."""

    def __init__(
        self,
        endpoint: str = DEFAULT_MAGI_EVAL_ENDPOINT,
        bearer_token: str = "",
        profile: str = "",
        *,
        timeout_s: float = 30.0,
    ) -> None:
        normalized = str(endpoint or "").strip().rstrip("/")
        if not normalized:
            raise ValueError("endpoint must be a non-empty URL")
        self.endpoint = normalized
        self.bearer_token = str(bearer_token or "").strip()
        self.profile = str(profile or "").strip()
        self.timeout_s = float(timeout_s)

    def _build_headers(self, *, has_body: bool) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if has_body:
            headers["Content-Type"] = "application/json"
        if self.bearer_token:
            headers["Authorization"] = f"Bearer {self.bearer_token}"
        if self.profile:
            headers["X-Magi-Profile"] = self.profile
        return headers

    def _request(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        query: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        url = f"{self.endpoint}{path}"
        if query:
            url = f"{url}?{urllib.parse.urlencode(query)}"
        body_bytes = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(
            url,
            data=body_bytes,
            headers=self._build_headers(has_body=body_bytes is not None),
            method=method.upper(),
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            raise MagiEvalError(
                f"MAGI eval API {method.upper()} {path} failed with HTTP {exc.code}",
                status_code=exc.code,
                body=err_body,
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise MagiEvalError(
                f"MAGI eval API {method.upper()} {path} unreachable: {exc}",
            ) from exc

        try:
            parsed = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError as exc:
            raise MagiEvalError(
                f"MAGI eval API {method.upper()} {path} returned invalid JSON: {exc.msg}",
                body=raw,
            ) from exc
        if not isinstance(parsed, dict):
            raise MagiEvalError(
                f"MAGI eval API {method.upper()} {path} returned non-object JSON payload",
                body=raw,
            )
        return parsed

    def list_suites(self) -> dict[str, Any]:
        """GET ``/v1/evals/suites``."""
        return self._request("GET", "/v1/evals/suites")

    def list_runs(self, *, limit: int | None = None) -> dict[str, Any]:
        """GET ``/v1/evals/runs``."""
        query = {"limit": str(int(limit))} if limit is not None else None
        return self._request("GET", "/v1/evals/runs", query=query)

    def get_run(self, run_id: str) -> dict[str, Any]:
        """GET ``/v1/evals/runs/<run_id>``."""
        cleaned = str(run_id or "").strip()
        if not cleaned:
            raise ValueError("run_id must be non-empty")
        encoded = urllib.parse.quote(cleaned, safe="")
        return self._request("GET", f"/v1/evals/runs/{encoded}")

    def start_run(
        self,
        *,
        suite: str = "",
        targets: list[str] | None = None,
        profile: str | None = None,
        gates: list[str] | None = None,
        kv_bench: bool | None = None,
        dry_run: bool | None = None,
        save: bool | None = None,
        async_run: bool | None = None,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """POST ``/v1/evals/run``."""
        payload: dict[str, Any] = {}
        if suite:
            payload["suite"] = str(suite)
        if targets is not None:
            payload["targets"] = [str(item) for item in targets]
        effective_profile = self.profile if profile is None else str(profile).strip()
        if effective_profile:
            payload["profile"] = effective_profile
        if gates is not None:
            payload["gates"] = [str(item) for item in gates]
        if kv_bench is not None:
            payload["kv_bench"] = bool(kv_bench)
        if dry_run is not None:
            payload["dry_run"] = bool(dry_run)
        if save is not None:
            payload["save"] = bool(save)
        if async_run is not None:
            payload["async"] = bool(async_run)
        if extra:
            payload.update(extra)
        return self._request("POST", "/v1/evals/run", payload=payload)

    def get_job(self, job_id: str) -> dict[str, Any]:
        """GET ``/v1/evals/jobs/<job_id>``."""
        cleaned = str(job_id or "").strip()
        if not cleaned:
            raise ValueError("job_id must be non-empty")
        encoded = urllib.parse.quote(cleaned, safe="")
        return self._request("GET", f"/v1/evals/jobs/{encoded}")

    def compare_runs(
        self,
        *,
        baseline_id: str = "",
        candidate_id: str = "",
        baseline_target: str = "",
        candidate_target: str = "",
        baseline: dict[str, Any] | None = None,
        candidate: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """POST ``/v1/evals/compare`` with run IDs or inline receipts."""
        payload: dict[str, Any] = {}
        if baseline_id or candidate_id:
            if not (baseline_id and candidate_id):
                raise ValueError("both baseline_id and candidate_id are required when comparing by ID")
            payload["baseline_id"] = str(baseline_id)
            payload["candidate_id"] = str(candidate_id)
        elif baseline is not None or candidate is not None:
            if baseline is None or candidate is None:
                raise ValueError("both baseline and candidate receipts are required for inline comparison")
            payload["baseline"] = baseline
            payload["candidate"] = candidate
        else:
            raise ValueError("provide baseline_id/candidate_id or baseline/candidate receipts")
        if baseline_target:
            payload["baseline_target"] = str(baseline_target)
        if candidate_target:
            payload["candidate_target"] = str(candidate_target)
        return self._request("POST", "/v1/evals/compare", payload=payload)


def _format_reasons(row: dict[str, Any], *, passed: bool) -> str:
    reasons = row.get("reasons")
    if isinstance(reasons, list):
        parts = [str(item).strip() for item in reasons if str(item).strip()]
        if parts:
            return "; ".join(parts)
    elif isinstance(reasons, str) and reasons.strip():
        return reasons.strip()
    for key in ("detail", "error", "message"):
        val = str(row.get(key) or "").strip()
        if val:
            return val
    return "passed" if passed else "failed"


def _to_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def magi_receipt_to_outcome_report(receipt: dict[str, Any]) -> dict[str, Any]:
    """Convert a MAGI eval receipt into the ``z3cli.outcome_eval.v1`` report schema.

    The returned dict is directly compatible with ``app.outcome_eval.compare_reports``.
    """
    if not isinstance(receipt, dict):
        raise ValueError("receipt must be a dict")

    model = str(
        receipt.get("candidate_model")
        or receipt.get("model")
        or receipt.get("target")
        or "unknown"
    ).strip()
    raw_results = receipt.get("results")
    if raw_results is None:
        raw_results = []
    if not isinstance(raw_results, list):
        raise ValueError("receipt['results'] must be a list")

    outcomes: list[TaskOutcome] = []
    total_case_duration_s = 0.0
    for idx, row in enumerate(raw_results, start=1):
        if not isinstance(row, dict):
            raise ValueError(f"receipt['results'][{idx - 1}] must be a dict")
        task_id = str(row.get("case_id") or row.get("task_id") or row.get("id") or f"case_{idx}").strip()
        category = str(row.get("gate") or row.get("category") or "general").strip()
        passed = bool(row.get("passed", False))
        raw_status = str(row.get("status") or "").strip()
        status = STATUS_PASS if passed else (raw_status or STATUS_FAIL_GATE)
        latency_ms = max(0.0, _to_float(row.get("latency_ms"), 0.0))
        duration_s = latency_ms / 1000.0 if "latency_ms" in row else max(0.0, _to_float(row.get("duration_s"), 0.0))
        total_case_duration_s += duration_s
        outcomes.append(
            TaskOutcome(
                task_id=task_id,
                category=category,
                status=status,
                passed=passed,
                detail=_format_reasons(row, passed=passed),
                tool_calls=_to_int(row.get("tool_calls"), 0),
                prompt_tokens=_to_int(row.get("prompt_tokens"), 0),
                completion_tokens=_to_int(row.get("completion_tokens"), 0),
                duration_s=duration_s,
            )
        )

    overall = receipt.get("overall") if isinstance(receipt.get("overall"), dict) else {}
    if "wall_s" in overall:
        wall_s = max(0.0, _to_float(overall.get("wall_s"), total_case_duration_s))
    elif "duration_s" in overall:
        wall_s = max(0.0, _to_float(overall.get("duration_s"), total_case_duration_s))
    elif "total_latency_ms" in overall:
        wall_s = max(0.0, _to_float(overall.get("total_latency_ms"), 0.0) / 1000.0)
    else:
        wall_s = total_case_duration_s

    report = summarize(outcomes, wall_s=wall_s, model=model)
    assert report["schema"] == REPORT_SCHEMA

    magi_meta: dict[str, Any] = {"source": "magi"}
    for key in ("run_id", "suite", "generated_at", "profile"):
        if key in receipt and receipt[key] is not None:
            magi_meta[key] = receipt[key]
    if overall:
        magi_meta["overall"] = dict(overall)
    report["magi"] = magi_meta
    return report
