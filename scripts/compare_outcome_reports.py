#!/usr/bin/env python3
"""Compare two z3cli outcome-eval reports or MAGI eval run/receipt JSONs.

Usage:
    venv/bin/python scripts/compare_outcome_reports.py baseline.json candidate.json [--json]
    venv/bin/python scripts/compare_outcome_reports.py magi_base.json magi_cand.json \\
        --baseline-target nayru --candidate-target hylia
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from app.magi_eval_bridge import magi_receipt_to_outcome_report  # noqa: E402
from app.outcome_eval import REPORT_SCHEMA, compare_reports  # noqa: E402


def _receipt_targets(receipt: dict[str, Any]) -> list[str]:
    names: list[str] = []
    for key in ("target", "candidate_model", "model"):
        val = str(receipt.get(key) or "").strip()
        if val and val not in names:
            names.append(val)
    return names


def _matches_target(receipt: dict[str, Any], target: str, *, case_insensitive: bool = False) -> bool:
    needle = target.strip()
    if not needle:
        return True
    candidates = _receipt_targets(receipt)
    if case_insensitive:
        needle_low = needle.lower()
        return any(name.lower() == needle_low for name in candidates)
    return needle in candidates


def _is_magi_run(payload: dict[str, Any]) -> bool:
    return isinstance(payload.get("receipts"), list)


def _is_magi_receipt(payload: dict[str, Any]) -> bool:
    if payload.get("schema") == REPORT_SCHEMA:
        return False
    if not isinstance(payload.get("results"), list):
        return False
    if payload.get("schema_version") == 1:
        return True
    return any(key in payload for key in ("candidate_model", "overall", "suite", "target"))


def _select_magi_receipt(run_payload: dict[str, Any], *, target: str = "", label: str = "report") -> dict[str, Any]:
    raw_receipts = run_payload.get("receipts")
    if not isinstance(raw_receipts, list) or not raw_receipts:
        raise ValueError(f"{label}: MAGI run has no receipts")
    receipts = [row for row in raw_receipts if isinstance(row, dict)]
    if not receipts:
        raise ValueError(f"{label}: MAGI run receipts must be JSON objects")

    selected: dict[str, Any] | None = None
    if target.strip():
        selected = next((row for row in receipts if _matches_target(row, target, case_insensitive=False)), None)
        if selected is None:
            selected = next((row for row in receipts if _matches_target(row, target, case_insensitive=True)), None)
        if selected is None:
            available = sorted({name for row in receipts for name in _receipt_targets(row)})
            avail_str = ", ".join(available) if available else "none"
            raise ValueError(f"{label}: target {target!r} not found in MAGI run (available: {avail_str})")
    else:
        selected = receipts[0]

    merged = dict(selected)
    for key in ("run_id", "suite", "generated_at", "profile"):
        if run_payload.get(key) is not None:
            merged.setdefault(key, run_payload[key])
    return merged


def adapt_report_payload(payload: Any, *, target: str = "", label: str = "report") -> dict[str, Any]:
    """Return a ``z3cli.outcome_eval.v1`` report dict, auto-adapting MAGI runs/receipts."""
    if not isinstance(payload, dict):
        raise ValueError(f"{label} must be a JSON object")
    if payload.get("schema") == REPORT_SCHEMA:
        return payload
    if _is_magi_run(payload):
        receipt = _select_magi_receipt(payload, target=target, label=label)
        return magi_receipt_to_outcome_report(receipt)
    if _is_magi_receipt(payload):
        if target.strip() and not _matches_target(payload, target, case_insensitive=True):
            available = ", ".join(_receipt_targets(payload)) or "unknown"
            raise ValueError(f"{label}: target {target!r} does not match MAGI receipt target ({available})")
        return magi_receipt_to_outcome_report(payload)
    return payload


def _render(comparison: dict) -> str:
    base = comparison["baseline"]
    cand = comparison["candidate"]
    lines = [
        "| | baseline | candidate |",
        "| --- | --- | --- |",
        f"| model | {base['model']} | {cand['model']} |",
        f"| passed | {base['passed']}/{base['total']} | {cand['passed']}/{cand['total']} |",
        f"| pass@1 | {base['pass_at_1']:.2f} | {cand['pass_at_1']:.2f} |",
        f"| tokens (total) | {base['tokens_total']} | {cand['tokens_total']} |",
        f"| tokens per pass | {base['tokens_per_pass'] or '-'} | {cand['tokens_per_pass'] or '-'} |",
        f"| tool calls | {base['tool_calls_total']} | {cand['tool_calls_total']} |",
        f"| wall (s) | {base['wall_s']:.1f} | {cand['wall_s']:.1f} |",
        "",
        f"pass@1 delta (candidate - baseline): {comparison['pass_at_1_delta']:+.2f}",
        "",
        "| task | baseline | candidate | change |",
        "| --- | --- | --- | --- |",
    ]
    for task in comparison["tasks"]:
        lines.append(
            f"| {task['task_id']} | {task['baseline_status'] or '-'} | "
            f"{task['candidate_status'] or '-'} | {task['change']} |"
        )
    counts = comparison["counts"]
    lines.append("")
    lines.append(", ".join(f"{name}: {value}" for name, value in counts.items()))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument(
        "--baseline-target",
        default="",
        help="Optional target/model name to select when baseline is a MAGI eval run JSON.",
    )
    parser.add_argument(
        "--candidate-target",
        default="",
        help="Optional target/model name to select when candidate is a MAGI eval run JSON.",
    )
    parser.add_argument("--json", action="store_true", help="Print the comparison as JSON.")
    args = parser.parse_args(argv)
    try:
        raw_baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
        raw_candidate = json.loads(args.candidate.read_text(encoding="utf-8"))
        baseline = adapt_report_payload(raw_baseline, target=args.baseline_target, label="baseline")
        candidate = adapt_report_payload(raw_candidate, target=args.candidate_target, label="candidate")
        comparison = compare_reports(baseline, candidate)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(comparison, indent=2) if args.json else _render(comparison))
    return 0


if __name__ == "__main__":
    sys.exit(main())
