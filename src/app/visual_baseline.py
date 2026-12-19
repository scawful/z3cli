"""Per-scenario screenshot baselines for before/after review.

Baselines live under ``<workspace>/.z3studio/visual/``. Each scenario gets:

- ``<key>.png``        the last accepted screenshot (the baseline)
- ``<key>.before.png`` the baseline as it was before this comparison
- ``<key>.after.png``  the screenshot from this run
- ``<key>.diff.png``   overlay with changed pixels in red

The baseline only advances when the smoke run passed (``advance=True``), so a
run that failed its assertions never becomes the new reference image.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any

from core.png_codec import decode_png
from core.visual_diff import compare_png_bytes


VISUAL_DIR_RELATIVE = Path(".z3studio") / "visual"
_SAFE_KEY = re.compile(r"[^A-Za-z0-9_.-]+")


def _safe_key(key: str) -> str:
    cleaned = _SAFE_KEY.sub("_", key).strip("._")
    return cleaned[:96] or "scenario"


class VisualBaselineStore:
    def __init__(self, workspace: Path) -> None:
        self.root = Path(workspace) / VISUAL_DIR_RELATIVE

    def paths_for(self, key: str) -> dict[str, Path]:
        safe = _safe_key(key)
        return {
            "baseline": self.root / f"{safe}.png",
            "before": self.root / f"{safe}.before.png",
            "after": self.root / f"{safe}.after.png",
            "diff": self.root / f"{safe}.diff.png",
        }

    def compare(self, key: str, screenshot: Path, *, advance: bool) -> dict[str, Any]:
        paths = self.paths_for(key)
        self.root.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(screenshot, paths["after"])
        after_bytes = paths["after"].read_bytes()
        try:
            decode_png(after_bytes)  # never adopt an unreadable image as the baseline
        except ValueError as exc:
            return {"status": "error", "error": f"unreadable screenshot: {exc}"}

        if not paths["baseline"].is_file():
            if advance:
                paths["baseline"].write_bytes(after_bytes)
            return {
                "status": "baseline_created",
                "baseline_path": str(paths["baseline"]),
                "after_path": str(paths["after"]),
                "advanced": advance,
            }

        before_bytes = paths["baseline"].read_bytes()
        paths["before"].write_bytes(before_bytes)
        try:
            diff = compare_png_bytes(before_bytes, after_bytes)
        except ValueError as exc:
            return {"status": "error", "error": f"unreadable baseline: {exc}"}

        diff_path: str | None = None
        if diff.overlay_png is not None:
            paths["diff"].write_bytes(diff.overlay_png)
            diff_path = str(paths["diff"])

        if diff.size_mismatch:
            status = "size_changed"
        elif diff.identical:
            status = "match"
        else:
            status = "changed"

        if advance:
            paths["baseline"].write_bytes(after_bytes)

        return {
            "status": status,
            **diff.summary(),
            "before_path": str(paths["before"]),
            "after_path": str(paths["after"]),
            "diff_path": diff_path,
            "advanced": advance,
        }
