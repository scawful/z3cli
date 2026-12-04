#!/usr/bin/env python3
"""Compare two z3cli outcome-eval reports, e.g. frontier-planner hybrid vs local-only.

Usage:
    venv/bin/python scripts/compare_outcome_reports.py baseline.json candidate.json [--json]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from app.outcome_eval import compare_reports  # noqa: E402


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
    parser.add_argument("--json", action="store_true", help="Print the comparison as JSON.")
    args = parser.parse_args(argv)
    try:
        baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
        candidate = json.loads(args.candidate.read_text(encoding="utf-8"))
        comparison = compare_reports(baseline, candidate)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(comparison, indent=2) if args.json else _render(comparison))
    return 0


if __name__ == "__main__":
    sys.exit(main())
