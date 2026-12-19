"""Outcome-based grading for fixture tasks.

A task starts from a fixture project, gets one agent turn, and then passes only when the
fixture's own verification passes: the build step (a spec check in the fixture) and, when the
task requires it, the emulator smoke test with its RAM assertions.

Grading uses `run_verification_hooks`, the same path that runs after an accepted write, so an
outcome pass means the same thing as a verified write. A missing emulator is reported as
`unverified`, never as a pass.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.verify import VERIFY_KIND_BUILD, VERIFY_KIND_SMOKE, VerificationResult, run_verification_hooks
from core.tool_bridge import ToolBridge


STATUS_PASS = "pass"
STATUS_FAIL_BUILD = "fail_build"
STATUS_UNVERIFIED = "unverified"
STATUS_NO_BUILD = "no_build_step"
STATUS_TAMPERED = "fixture_modified"

# The agent may edit `src/` only. Changing the checker, specs, or config would let it grade itself.
PROTECTED_FIXTURE_DIRS = ("config", "tools")

_TASK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_]{1,63}$")
_REQUIRED_FIELDS = ("id", "category", "fixture", "prompt")


@dataclass(frozen=True)
class OutcomeTask:
    task_id: str
    category: str
    fixture: str
    prompt: str
    require_emulator: bool = False
    description: str = ""

    @classmethod
    def from_dict(cls, row: dict[str, Any], *, where: str = "task") -> "OutcomeTask":
        for key in _REQUIRED_FIELDS:
            value = row.get(key)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{where}: missing required string field {key!r}")
        task_id = row["id"].strip()
        if not _TASK_ID_RE.match(task_id):
            raise ValueError(f"{where}: id {task_id!r} must be lowercase letters, digits, and underscores")
        require_emulator = row.get("require_emulator", False)
        if not isinstance(require_emulator, bool):
            raise ValueError(f"{where}: require_emulator must be true or false")
        return cls(
            task_id=task_id,
            category=row["category"].strip(),
            fixture=row["fixture"].strip(),
            prompt=row["prompt"].strip(),
            require_emulator=require_emulator,
            description=str(row.get("description") or "").strip(),
        )


def load_tasks(path: Path) -> list[OutcomeTask]:
    tasks: list[OutcomeTask] = []
    seen: set[str] = set()
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{number}: invalid JSON ({exc.msg})") from exc
        task = OutcomeTask.from_dict(row, where=f"{path}:{number}")
        if task.task_id in seen:
            raise ValueError(f"{path}:{number}: duplicate task id {task.task_id!r}")
        seen.add(task.task_id)
        tasks.append(task)
    return tasks


@dataclass
class GradeResult:
    status: str
    passed: bool
    detail: str
    build_ok: bool | None = None
    smoke_ok: bool | None = None
    results: list[VerificationResult] = field(default_factory=list)


def grade_results(results: list[VerificationResult], *, require_emulator: bool) -> GradeResult:
    """Turn verification results into one task status. Pure, so it can be tested without a ROM."""
    builds = [result for result in results if result.kind == VERIFY_KIND_BUILD]
    smokes = [result for result in results if result.kind == VERIFY_KIND_SMOKE and not result.skipped]

    if not builds:
        return GradeResult(STATUS_NO_BUILD, False, "no build step configured for this fixture")

    failed_build = next((result for result in builds if not result.ok), None)
    if failed_build is not None:
        tail = (failed_build.output or "").strip().splitlines()
        reason = tail[-1] if tail else f"exit {failed_build.exit_code}"
        return GradeResult(STATUS_FAIL_BUILD, False, f"build failed: {reason}", build_ok=False)

    if not require_emulator:
        return GradeResult(STATUS_PASS, True, "build check passed", build_ok=True)

    if not smokes:
        return GradeResult(
            STATUS_UNVERIFIED,
            False,
            "build passed, but no emulator smoke test ran (needs an owned Mesen2 session)",
            build_ok=True,
        )
    failed_smoke = next((result for result in smokes if not result.ok), None)
    if failed_smoke is not None:
        return GradeResult(
            STATUS_FAIL_BUILD,
            False,
            "emulator smoke test failed",
            build_ok=True,
            smoke_ok=False,
        )
    return GradeResult(STATUS_PASS, True, "build and emulator checks passed", build_ok=True, smoke_ok=True)


async def grade_workspace(
    workspace: Path,
    task: OutcomeTask,
    *,
    bridge: ToolBridge | None = None,
) -> GradeResult:
    """Run the fixture's verification in `workspace` and grade the task."""
    asm_files = sorted(path for path in workspace.rglob("*.asm") if path.is_file())
    summary = await run_verification_hooks(workspace, asm_files, bridge=bridge)
    return grade_results(summary.results, require_emulator=task.require_emulator)


def protected_digest(workspace: Path) -> str:
    """Hash of the fixture files the agent must not change (checker, specs, config)."""
    digest = hashlib.sha256()
    for directory in PROTECTED_FIXTURE_DIRS:
        base = workspace / directory
        if not base.is_dir():
            continue
        for path in sorted(p for p in base.rglob("*") if p.is_file() and "__pycache__" not in p.parts):
            digest.update(str(path.relative_to(workspace)).encode("utf-8"))
            digest.update(b"\0")
            digest.update(path.read_bytes())
            digest.update(b"\0")
    return digest.hexdigest()


def parse_headless_stream(text: str) -> dict[str, int]:
    """Count tool calls and tokens from `z3cli --headless --output jsonl` output."""
    tool_calls = 0
    prompt_tokens = 0
    completion_tokens = 0
    for raw in text.splitlines():
        line = raw.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        method = event.get("method")
        params = event.get("params") or {}
        if method == "tool_call":
            tool_calls += 1
        elif method == "done":
            prompt_tokens += int(params.get("prompt_tokens") or 0)
            completion_tokens += int(params.get("completion_tokens") or 0)
    return {
        "tool_calls": tool_calls,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
    }


@dataclass
class TaskOutcome:
    task_id: str
    category: str
    status: str
    passed: bool
    detail: str
    tool_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    duration_s: float = 0.0
    agent_exit_code: int | None = None

    def to_row(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "category": self.category,
            "status": self.status,
            "passed": self.passed,
            "detail": self.detail,
            "tool_calls": self.tool_calls,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "duration_s": round(self.duration_s, 3),
            "agent_exit_code": self.agent_exit_code,
        }


def summarize(outcomes: list[TaskOutcome], *, wall_s: float, model: str) -> dict[str, Any]:
    """Build the report. Keys match the Eval Lab parser, so the existing Eval Lab view can show it."""
    total = len(outcomes)
    passed = sum(1 for outcome in outcomes if outcome.passed)
    by_category: dict[str, dict[str, int]] = {}
    for outcome in outcomes:
        bucket = by_category.setdefault(outcome.category, {"passed": 0, "total": 0})
        bucket["total"] += 1
        bucket["passed"] += 1 if outcome.passed else 0
    prompt_tokens = sum(outcome.prompt_tokens for outcome in outcomes)
    completion_tokens = sum(outcome.completion_tokens for outcome in outcomes)
    tool_calls = sum(outcome.tool_calls for outcome in outcomes)
    status_counts: dict[str, int] = {}
    for outcome in outcomes:
        status_counts[outcome.status] = status_counts.get(outcome.status, 0) + 1
    return {
        "schema": "z3cli.outcome_eval.v1",
        "model": model,
        "passed": passed,
        "total": total,
        "pass_rate": round(passed / total, 4) if total else 0.0,
        "pass_at_1": round(passed / total, 4) if total else 0.0,
        "statuses": status_counts,
        "by_category": by_category,
        "timing": {"wall_s": round(wall_s, 3)},
        "tokens": {
            "prompt": prompt_tokens,
            "completion": completion_tokens,
            "total": prompt_tokens + completion_tokens,
        },
        "tool_calls": {
            "total": tool_calls,
            "mean": round(tool_calls / total, 2) if total else 0.0,
        },
        "results": [outcome.to_row() for outcome in outcomes],
    }


REPORT_SCHEMA = "z3cli.outcome_eval.v1"


def _report_side(report: dict[str, Any]) -> dict[str, Any]:
    tokens = report.get("tokens", {}) or {}
    tool_calls = report.get("tool_calls", {}) or {}
    passed = int(report.get("passed", 0))
    total_tokens = int(tokens.get("total", 0))
    return {
        "model": str(report.get("model", "")),
        "passed": passed,
        "total": int(report.get("total", 0)),
        "pass_at_1": float(report.get("pass_at_1", 0.0)),
        "tokens_total": total_tokens,
        # Cost per solved task: the number that decides whether a frontier planner pays for itself.
        "tokens_per_pass": round(total_tokens / passed, 1) if passed else None,
        "tool_calls_total": int(tool_calls.get("total", 0)),
        "wall_s": float((report.get("timing", {}) or {}).get("wall_s", 0.0)),
    }


def compare_reports(baseline: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    """Compare two outcome reports task by task (e.g. frontier planner vs local-only).

    Each task is classified as ``same``, ``improved``, ``regressed``, or present on
    one side only, so a comparison that silently drops tasks cannot look like a win.
    """
    for label, report in (("baseline", baseline), ("candidate", candidate)):
        if report.get("schema") != REPORT_SCHEMA:
            raise ValueError(f"{label} report has schema {report.get('schema')!r}, expected {REPORT_SCHEMA!r}")
    base_rows = {row["task_id"]: row for row in baseline.get("results", [])}
    cand_rows = {row["task_id"]: row for row in candidate.get("results", [])}
    tasks: list[dict[str, Any]] = []
    for task_id in sorted(set(base_rows) | set(cand_rows)):
        base = base_rows.get(task_id)
        cand = cand_rows.get(task_id)
        if base is None or cand is None:
            change = "only_candidate" if base is None else "only_baseline"
        elif bool(base["passed"]) == bool(cand["passed"]):
            change = "same"
        else:
            change = "improved" if cand["passed"] else "regressed"
        tasks.append({
            "task_id": task_id,
            "baseline_status": base["status"] if base else "",
            "candidate_status": cand["status"] if cand else "",
            "change": change,
        })
    base_side = _report_side(baseline)
    cand_side = _report_side(candidate)
    return {
        "schema": "z3cli.outcome_compare.v1",
        "baseline": base_side,
        "candidate": cand_side,
        "pass_at_1_delta": round(cand_side["pass_at_1"] - base_side["pass_at_1"], 4),
        "tasks": tasks,
        "counts": {
            change: sum(1 for task in tasks if task["change"] == change)
            for change in ("same", "improved", "regressed", "only_baseline", "only_candidate")
        },
    }
