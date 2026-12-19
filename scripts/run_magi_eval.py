#!/usr/bin/env python3
"""CLI wrapper for the MAGI mesh router eval bridge (``app.magi_eval_bridge``).

Examples:
    venv/bin/python scripts/run_magi_eval.py suites
    venv/bin/python scripts/run_magi_eval.py runs --limit 10
    venv/bin/python scripts/run_magi_eval.py run --suite oracle-asm-core --targets hylia --wait \\
        --outcome-json-out /tmp/hylia_outcome.json
    venv/bin/python scripts/run_magi_eval.py compare run-base run-cand --json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from app.magi_eval_bridge import (  # noqa: E402
    DEFAULT_MAGI_EVAL_ENDPOINT,
    MagiEvalClient,
    MagiEvalError,
    magi_receipt_to_outcome_report,
)

TERMINAL_JOB_STATUSES = frozenset(
    {"completed", "succeeded", "done", "failed", "error", "cancelled", "canceled"}
)
FAILED_JOB_STATUSES = frozenset({"failed", "error", "cancelled", "canceled"})


def _build_parser() -> argparse.ArgumentParser:
    default_endpoint = os.environ.get("MAGI_ENDPOINT") or DEFAULT_MAGI_EVAL_ENDPOINT
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--endpoint",
        default=default_endpoint,
        help=f"MAGI eval API base URL (default: $MAGI_ENDPOINT or {DEFAULT_MAGI_EVAL_ENDPOINT}).",
    )
    parser.add_argument(
        "--token-env",
        default="MAGI_TOKEN_ADMIN",
        help="Environment variable holding the MAGI bearer token (default: MAGI_TOKEN_ADMIN).",
    )
    parser.add_argument(
        "--profile",
        default="",
        help="Optional MAGI profile name (sent via X-Magi-Profile and run payload).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=30.0,
        help="HTTP request timeout in seconds (default: 30).",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    suites_p = subparsers.add_parser("suites", help="List available MAGI eval suites.")
    suites_p.add_argument("--json", action="store_true", help="Print raw JSON output.")

    runs_p = subparsers.add_parser("runs", help="List saved MAGI eval runs.")
    runs_p.add_argument("--limit", type=int, default=None, help="Maximum number of runs to return.")
    runs_p.add_argument("--json", action="store_true", help="Print raw JSON output.")

    run_p = subparsers.add_parser("run", help="Trigger a MAGI eval run via /v1/evals/run.")
    run_p.add_argument("--suite", required=True, help="Eval suite ID to execute.")
    run_p.add_argument(
        "--targets",
        nargs="+",
        required=True,
        help="One or more target model names to evaluate.",
    )
    run_p.add_argument("--gates", nargs="*", default=None, help="Optional gate filter list.")
    run_p.add_argument("--kv-bench", action="store_true", help="Include KV-cache benchmark.")
    run_p.add_argument("--dry-run", action="store_true", help="Run in dry-run mode.")
    run_p.add_argument("--no-save", action="store_true", help="Do not persist the run on the MAGI server.")
    run_p.add_argument("--wait", action="store_true", help="Poll async job until completion.")
    run_p.add_argument(
        "--poll-interval",
        type=float,
        default=2.0,
        help="Seconds between job status polls when --wait is set (default: 2.0).",
    )
    run_p.add_argument(
        "--wait-timeout",
        type=float,
        default=600.0,
        help="Maximum seconds to wait for job completion (default: 600.0).",
    )
    run_p.add_argument(
        "--outcome-json-out",
        type=Path,
        default=None,
        help="Write the first target's converted z3cli.outcome_eval.v1 JSON to this path.",
    )
    run_p.add_argument("--json", action="store_true", help="Print raw JSON output.")

    compare_p = subparsers.add_parser("compare", help="Compare two MAGI eval runs via /v1/evals/compare.")
    compare_p.add_argument("baseline_id", help="Baseline MAGI run ID.")
    compare_p.add_argument("candidate_id", help="Candidate MAGI run ID.")
    compare_p.add_argument("--baseline-target", default="", help="Optional target name within baseline run.")
    compare_p.add_argument("--candidate-target", default="", help="Optional target name within candidate run.")
    compare_p.add_argument("--json", action="store_true", help="Print raw JSON output.")

    return parser


def _render_suites(payload: dict[str, Any]) -> str:
    suites = payload.get("suites")
    if not isinstance(suites, list) or not suites:
        return "No MAGI eval suites found."
    lines = [
        "| id | name | cases | gates | sha256 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for item in suites:
        if not isinstance(item, dict):
            continue
        suite_id = str(item.get("id") or "-")
        name = str(item.get("name") or "-")
        cases = item.get("total_cases")
        cases_str = str(cases) if cases is not None else "-"
        gates = item.get("gates")
        gates_str = ", ".join(str(g) for g in gates) if isinstance(gates, list) else str(gates or "-")
        sha = str(item.get("sha256") or "-")
        if len(sha) > 12:
            sha = sha[:12]
        lines.append(f"| {suite_id} | {name} | {cases_str} | {gates_str} | {sha} |")
    return "\n".join(lines)


def _render_runs(payload: dict[str, Any]) -> str:
    runs = payload.get("runs")
    if not isinstance(runs, list) or not runs:
        return "No saved MAGI eval runs found."
    lines = [
        "| run_id | generated_at | targets | receipts | kv_bench |",
        "| --- | --- | --- | --- | --- |",
    ]
    for item in runs:
        if not isinstance(item, dict):
            continue
        run_id = str(item.get("run_id") or "-")
        generated_at = str(item.get("generated_at") or "-")
        targets = item.get("targets")
        targets_str = ", ".join(str(t) for t in targets) if isinstance(targets, list) else str(targets or "-")
        receipt_count = item.get("receipt_count")
        receipts_str = str(receipt_count) if receipt_count is not None else "-"
        kv_bench = "yes" if item.get("has_kv_bench") else "no"
        lines.append(f"| {run_id} | {generated_at} | {targets_str} | {receipts_str} | {kv_bench} |")
    return "\n".join(lines)


def _extract_receipts(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract receipt dicts from a MAGI run or completed job payload."""
    meta = {
        key: payload[key]
        for key in ("run_id", "suite", "generated_at", "profile")
        if payload.get(key) is not None
    }
    raw_receipts: Any = payload.get("receipts")
    if not isinstance(raw_receipts, list) and isinstance(payload.get("result"), dict):
        result_obj = payload["result"]
        for key in ("run_id", "suite", "generated_at", "profile"):
            if key not in meta and result_obj.get(key) is not None:
                meta[key] = result_obj[key]
        if isinstance(result_obj.get("receipts"), list):
            raw_receipts = result_obj["receipts"]
        elif isinstance(result_obj.get("results"), list):
            raw_receipts = [result_obj]
    elif not isinstance(raw_receipts, list) and isinstance(payload.get("results"), list):
        raw_receipts = [payload]

    if not isinstance(raw_receipts, list):
        return []

    receipts: list[dict[str, Any]] = []
    for item in raw_receipts:
        if not isinstance(item, dict):
            continue
        merged = dict(item)
        for key, value in meta.items():
            merged.setdefault(key, value)
        receipts.append(merged)
    return receipts


def _poll_job(
    client: MagiEvalClient,
    initial: dict[str, Any],
    *,
    poll_interval: float,
    wait_timeout: float,
) -> dict[str, Any]:
    job_id = str(initial.get("job_id") or "").strip()
    if not job_id:
        return initial

    current = initial
    status = str(current.get("status") or "").strip().lower()
    if status in TERMINAL_JOB_STATUSES or _extract_receipts(current):
        return current

    deadline = time.monotonic() + max(0.0, wait_timeout)
    interval = max(0.0, poll_interval)
    while status not in TERMINAL_JOB_STATUSES:
        if time.monotonic() >= deadline:
            raise MagiEvalError(
                f"timed out after {wait_timeout:.1f}s waiting for MAGI eval job {job_id} (last status: {status or 'unknown'})"
            )
        if interval > 0:
            time.sleep(interval)
        current = client.get_job(job_id)
        status = str(current.get("status") or "").strip().lower()
    return current


def _render_run_summary(
    payload: dict[str, Any],
    receipts: list[dict[str, Any]],
    *,
    outcome_out: Path | None = None,
) -> str:
    lines: list[str] = []
    header_parts: list[str] = []
    for key in ("run_id", "job_id", "status", "suite"):
        val = payload.get(key)
        if val:
            header_parts.append(f"{key}={val}")
    if header_parts:
        lines.append("MAGI eval run: " + ", ".join(header_parts))
    else:
        lines.append("MAGI eval run complete.")

    if receipts:
        lines.append("")
        lines.append("| target | passed | pass@1 | tokens | tool_calls | wall (s) |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        for receipt in receipts:
            report = magi_receipt_to_outcome_report(receipt)
            lines.append(
                f"| {report['model']} | {report['passed']}/{report['total']} | "
                f"{report['pass_at_1']:.2f} | {report['tokens']['total']} | "
                f"{report['tool_calls']['total']} | {report['timing']['wall_s']:.1f} |"
            )

    if outcome_out is not None:
        lines.append("")
        lines.append(f"Wrote z3cli.outcome_eval.v1 report to {outcome_out}")

    return "\n".join(lines)


def _render_compare(payload: dict[str, Any]) -> str:
    lines: list[str] = []
    baseline = payload.get("baseline")
    candidate = payload.get("candidate")
    if isinstance(baseline, dict) and isinstance(candidate, dict):
        b_label = str(baseline.get("model") or baseline.get("target") or baseline.get("run_id") or "baseline")
        c_label = str(candidate.get("model") or candidate.get("target") or candidate.get("run_id") or "candidate")
        lines.append("| | baseline | candidate |")
        lines.append("| --- | --- | --- |")
        lines.append(f"| target | {b_label} | {c_label} |")
        if "passed" in baseline and "total" in baseline and "passed" in candidate and "total" in candidate:
            lines.append(f"| passed | {baseline['passed']}/{baseline['total']} | {candidate['passed']}/{candidate['total']} |")
        if "pass_rate" in baseline and "pass_rate" in candidate:
            lines.append(f"| pass_rate | {float(baseline['pass_rate']):.2f} | {float(candidate['pass_rate']):.2f} |")
    elif payload.get("baseline_id") or payload.get("candidate_id"):
        lines.append(
            f"baseline={payload.get('baseline_id', '-')} vs candidate={payload.get('candidate_id', '-')}"
        )

    if "pass_rate_delta" in payload:
        lines.append(f"pass_rate_delta (candidate - baseline): {float(payload['pass_rate_delta']):+.4f}")

    counts = payload.get("counts")
    if isinstance(counts, dict) and counts:
        lines.append(", ".join(f"{k}: {v}" for k, v in counts.items()))
    else:
        summary_bits = []
        for key in ("improved", "regressed", "same", "unchanged"):
            val = payload.get(key)
            if isinstance(val, int):
                summary_bits.append(f"{key}: {val}")
            elif isinstance(val, list):
                summary_bits.append(f"{key}: {len(val)}")
        if summary_bits:
            lines.append(", ".join(summary_bits))

    if not lines:
        return json.dumps(payload, indent=2)
    return "\n".join(lines)


def _create_client(args: argparse.Namespace) -> MagiEvalClient:
    token = os.environ.get(args.token_env, "") if args.token_env else ""
    return MagiEvalClient(
        endpoint=args.endpoint,
        bearer_token=token,
        profile=args.profile,
        timeout_s=args.timeout,
    )


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        client = _create_client(args)

        if args.command == "suites":
            payload = client.list_suites()
            print(json.dumps(payload, indent=2) if args.json else _render_suites(payload))
            return 0

        if args.command == "runs":
            payload = client.list_runs(limit=args.limit)
            print(json.dumps(payload, indent=2) if args.json else _render_runs(payload))
            return 0

        if args.command == "run":
            payload = client.start_run(
                suite=args.suite,
                targets=list(args.targets),
                profile=args.profile or None,
                gates=args.gates,
                kv_bench=True if args.kv_bench else None,
                dry_run=True if args.dry_run else None,
                save=False if args.no_save else True,
                async_run=True if args.wait else None,
            )
            if args.wait:
                payload = _poll_job(
                    client,
                    payload,
                    poll_interval=args.poll_interval,
                    wait_timeout=args.wait_timeout,
                )

            status = str(payload.get("status") or "").strip().lower()
            if status in FAILED_JOB_STATUSES:
                if args.json:
                    print(json.dumps(payload, indent=2))
                else:
                    err_msg = payload.get("error") or payload.get("detail") or f"job ended with status {status}"
                    print(f"error: MAGI eval run failed: {err_msg}", file=sys.stderr)
                return 1

            receipts = _extract_receipts(payload)
            run_id = str(payload.get("run_id") or "").strip()
            if not receipts and args.wait and run_id and not args.dry_run:
                run_detail = client.get_run(run_id)
                receipts = _extract_receipts(run_detail)
                if receipts:
                    payload = run_detail

            written_out: Path | None = None
            if args.outcome_json_out is not None:
                if not receipts:
                    raise ValueError(
                        "no receipt available to convert for --outcome-json-out; pass --wait to wait for completion"
                    )
                report = magi_receipt_to_outcome_report(receipts[0])
                args.outcome_json_out.parent.mkdir(parents=True, exist_ok=True)
                args.outcome_json_out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
                written_out = args.outcome_json_out

            if args.json:
                print(json.dumps(payload, indent=2))
            else:
                print(_render_run_summary(payload, receipts, outcome_out=written_out))
            return 0

        if args.command == "compare":
            payload = client.compare_runs(
                baseline_id=args.baseline_id,
                candidate_id=args.candidate_id,
                baseline_target=args.baseline_target,
                candidate_target=args.candidate_target,
            )
            print(json.dumps(payload, indent=2) if args.json else _render_compare(payload))
            return 0

        parser.error(f"unknown command: {args.command}")
        return 2
    except (MagiEvalError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
