#!/usr/bin/env python3
"""Outcome eval: fixture tasks graded by the fixture's own build and emulator checks.

For each task in the pack (default `evals/outcome/tasks_v1.jsonl`):

1. Copy the fixture project to a temporary workspace.
2. Run one headless agent turn there: `python -m app --headless --prompt ... --tool-policy allow`.
3. Grade the workspace with the verification path used after accepted writes.

A task passes only when every required check passes. Tasks that need an emulator are reported
as `unverified` unless an owned emulator bridge is attached, which this script does not do by
default. Nothing here starts or selects a user-owned Mesen session.

`--dry-run` skips the agent and grades the untouched fixtures. Every task should fail, which
checks that the grader does not award false passes.

Report: `--json-out` writes the outcome report (see `app.outcome_eval.summarize`). The Eval Lab
reads the same top-level keys as the harness eval, so it can display the run.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from app.outcome_eval import (  # noqa: E402
    STATUS_FAIL_BUILD,
    STATUS_TAMPERED,
    TaskOutcome,
    grade_workspace,
    load_tasks,
    parse_headless_stream,
    protected_digest,
    summarize,
)

DEFAULT_PACK = REPO_ROOT / "evals" / "outcome" / "tasks_v1.jsonl"
FIXTURE_ROOT = REPO_ROOT / "evals" / "outcome" / "fixtures"


def _run_agent(
    workspace: Path,
    task_prompt: str,
    *,
    model: str,
    timeout_s: float,
    mode: str = "",
    orchestrator: str = "",
) -> tuple[int | None, str]:
    argv = [
        sys.executable,
        "-m",
        "app",
        "--headless",
        "--prompt",
        task_prompt,
        "--output",
        "jsonl",
        "--tool-policy",
        "allow",
    ]
    if model:
        argv.extend(["--model", model])
    # Backend flags pass through headless to init_state. "hybrid" routes planning to the
    # frontier orchestrator and ASM/domain turns to local Oracle specialists.
    if mode:
        argv.extend(["--mode", mode])
    if orchestrator:
        argv.extend(["--orchestrator", orchestrator])
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC_ROOT)
    env["Z3CLI_WORKSPACE"] = str(workspace)
    env["PYTHONUNBUFFERED"] = "1"
    try:
        proc = subprocess.run(
            argv,
            cwd=str(workspace),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        partial = exc.stdout if isinstance(exc.stdout, str) else ""
        return None, partial
    return proc.returncode, proc.stdout


def _run_task(
    task,
    *,
    dry_run: bool,
    model: str,
    timeout_s: float,
    keep: bool,
    mode: str = "",
    orchestrator: str = "",
) -> TaskOutcome:
    fixture = FIXTURE_ROOT / task.fixture
    if not fixture.is_dir():
        return TaskOutcome(task.task_id, task.category, STATUS_FAIL_BUILD, False, f"fixture not found: {fixture}")

    workspace = Path(tempfile.mkdtemp(prefix=f"z3cli_outcome_{task.task_id}_"))
    shutil.copytree(fixture, workspace, dirs_exist_ok=True)
    started = time.perf_counter()
    agent_exit: int | None = None
    counts = {"tool_calls": 0, "prompt_tokens": 0, "completion_tokens": 0}
    try:
        before = protected_digest(workspace)
        previous_task = os.environ.get("Z3_OUTCOME_TASK")
        os.environ["Z3_OUTCOME_TASK"] = task.task_id
        try:
            if not dry_run:
                agent_exit, stdout = _run_agent(
                    workspace,
                    task.prompt,
                    model=model,
                    timeout_s=timeout_s,
                    mode=mode,
                    orchestrator=orchestrator,
                )
                counts = parse_headless_stream(stdout)
            tampered = protected_digest(workspace) != before
            grade = None if tampered else asyncio.run(grade_workspace(workspace, task))
        finally:
            if previous_task is None:
                os.environ.pop("Z3_OUTCOME_TASK", None)
            else:
                os.environ["Z3_OUTCOME_TASK"] = previous_task
        if grade is None:
            status, passed, detail = STATUS_TAMPERED, False, "agent changed the checker, specs, or config; not graded"
        else:
            status, passed, detail = grade.status, grade.passed, grade.detail
        if agent_exit is None and not dry_run:
            detail = f"agent timed out after {timeout_s:.0f}s; {detail}"
        return TaskOutcome(
            task_id=task.task_id,
            category=task.category,
            status=status,
            passed=passed,
            detail=detail,
            tool_calls=counts["tool_calls"],
            prompt_tokens=counts["prompt_tokens"],
            completion_tokens=counts["completion_tokens"],
            duration_s=time.perf_counter() - started,
            agent_exit_code=agent_exit,
        )
    finally:
        if keep:
            print(f"kept workspace: {workspace}", file=sys.stderr)
        else:
            shutil.rmtree(workspace, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--tasks", type=Path, default=DEFAULT_PACK, help="JSONL task pack.")
    parser.add_argument("--json-out", type=Path, default=None, help="Write the outcome report JSON here.")
    parser.add_argument("--model", default="", help="Model name passed to the agent (default: registry default).")
    parser.add_argument("--mode", default="", help="Backend mode, e.g. manual or hybrid (default: backend default).")
    parser.add_argument("--orchestrator", default="", help="Frontier planner model for --mode hybrid or orchestrator.")
    parser.add_argument("--id", dest="ids", action="append", default=None, help="Only run tasks whose id contains this text.")
    parser.add_argument("--timeout", type=float, default=600.0, help="Seconds per agent turn.")
    parser.add_argument("--dry-run", action="store_true", help="Skip the agent and grade untouched fixtures.")
    parser.add_argument("--keep-workspaces", action="store_true", help="Keep temporary workspaces for inspection.")
    parser.add_argument("--list", dest="list_only", action="store_true", help="List tasks and exit.")
    args = parser.parse_args(argv)

    tasks = load_tasks(args.tasks)
    if args.ids:
        tasks = [task for task in tasks if any(text in task.task_id for text in args.ids)]
    if args.list_only:
        for task in tasks:
            emulator = " (needs emulator)" if task.require_emulator else ""
            print(f"{task.task_id}\t{task.category}\t{task.fixture}{emulator}")
        return 0
    if not tasks:
        print("no tasks selected", file=sys.stderr)
        return 2

    model_label = args.model or ("dry-run" if args.dry_run else "default")
    if args.mode:
        model_label = f"{model_label} [mode={args.mode}"
        model_label += f", orchestrator={args.orchestrator}]" if args.orchestrator else "]"
    wall_started = time.perf_counter()
    outcomes: list[TaskOutcome] = []
    for task in tasks:
        outcome = _run_task(
            task,
            dry_run=args.dry_run,
            model=args.model,
            timeout_s=args.timeout,
            keep=args.keep_workspaces,
            mode=args.mode,
            orchestrator=args.orchestrator,
        )
        outcomes.append(outcome)
        mark = "PASS" if outcome.passed else "FAIL"
        print(f"[{mark}] {task.task_id}: {outcome.status} — {outcome.detail}", flush=True)

    report = summarize(outcomes, wall_s=time.perf_counter() - wall_started, model=model_label)
    print(f"passed {report['passed']}/{report['total']} (pass@1 {report['pass_at_1']:.2f})")
    if args.json_out:
        args.json_out.expanduser().parent.mkdir(parents=True, exist_ok=True)
        args.json_out.expanduser().write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
