#!/usr/bin/env python3
"""Synthetic build check for the outcome-eval fixture. Not an assembler.

Reads the spec for the task named in $Z3_OUTCOME_TASK, finds the labelled block in
src/main.asm, and checks that every required fragment is present (case-insensitive).
Exit 0 only when the spec is met.
"""

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    task = os.environ.get("Z3_OUTCOME_TASK", "").strip()
    spec_path = ROOT / "tools" / "specs" / f"{task}.json"
    if not task or not spec_path.is_file():
        print(f"error: no spec for task {task!r}")
        return 2
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    lines = (ROOT / "src" / "main.asm").read_text(encoding="utf-8").splitlines()

    label = spec["label"]
    start = next((i for i, line in enumerate(lines) if line.strip() == f"{label}:"), None)
    if start is None:
        print(f"fail: label {label}: not found in src/main.asm")
        return 1

    block: list[str] = []
    for line in lines[start + 1:]:
        if line and not line[0].isspace() and line.rstrip().endswith(":"):
            break
        block.append(line)
    text = "\n".join(block).lower()

    missing = [fragment for fragment in spec["must_contain"] if fragment.lower() not in text]
    if missing:
        print(f"fail: {label} is missing: {', '.join(missing)}")
        return 1
    print(f"ok: {label} meets the spec")
    return 0


if __name__ == "__main__":
    sys.exit(main())
