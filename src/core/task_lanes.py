"""Persistent task & handoff lane store for z3cli and Z3Studio.

Tasks carry an initial prompt, target workspace files, an optional upstream
handoff document, and a rolling ``last_handoff`` written back after each run so
chained or resumed runs start warm instead of burning tool rounds rediscovering
context.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


VALID_TASK_STATUSES = ("queued", "running", "needs_review", "done", "blocked")
DEFAULT_HANDOFF_EXCERPT_CHARS = 2400


def default_task_lanes_path() -> Path:
    override = os.environ.get("Z3CLI_TASK_LANES_PATH", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".local" / "share" / "z3cli" / "task_lanes.json"


@dataclass
class TaskLaneItem:
    id: str
    title: str
    lane: str
    initial_prompt: str
    status: str = "queued"
    context_files: list[str] = field(default_factory=list)
    handoff_path: str = ""
    last_handoff: str = ""
    session_ids: list[str] = field(default_factory=list)
    run_count: int = 0
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "TaskLaneItem":
        status = str(raw.get("status") or "queued").strip().lower()
        if status not in VALID_TASK_STATUSES:
            status = "queued"
        return cls(
            id=str(raw.get("id") or "").strip() or f"task-{int(time.time())}",
            title=str(raw.get("title") or "Untitled task").strip(),
            lane=str(raw.get("lane") or "general").strip(),
            initial_prompt=str(raw.get("initial_prompt") or "").strip(),
            status=status,
            context_files=[str(x) for x in (raw.get("context_files") or []) if str(x).strip()],
            handoff_path=str(raw.get("handoff_path") or "").strip(),
            last_handoff=str(raw.get("last_handoff") or "").strip(),
            session_ids=[str(x) for x in (raw.get("session_ids") or []) if str(x).strip()],
            run_count=int(raw.get("run_count") or 0),
            updated_at=float(raw.get("updated_at") or time.time()),
        )


def default_oracle_task_lanes() -> list[TaskLaneItem]:
    """Seed real, current Oracle of Secrets task lanes with upstream handoffs."""
    handoffs_root = "~/.context/projects/oracle-of-secrets/scratchpad/handoffs"
    return [
        TaskLaneItem(
            id="spr08-bank79-plan",
            title="Plan next Bank $30/$31/$32 -> $79 sprite moves",
            lane="asm-banks",
            initial_prompt=(
                "With Banks $30/$31/$32 down to 295/70/75 B, identify the 3 safest remaining "
                "sprites in $30-$32 to relocate into Bank $79 following the Keese/Helmet ChuChu/"
                "Night Poe pattern, and flag any PHB/PLB DBR or local-JSR hazards."
            ),
            context_files=[
                "Sprites/all_sprites.asm",
                "Sprites/Enemies/helmet_chuchu.asm",
                "Sprites/Enemies/keese.asm",
                "Sprites/Enemies/night_poe.asm",
            ],
            handoff_path=f"{handoffs_root}/sprite_bank79_overflow_2026-12-08/HANDOFF.md",
        ),
        TaskLaneItem(
            id="wayward-villager-collision",
            title="Fix wayward_villager_collision (48 vs 50 talks)",
            lane="gauntlet-qa",
            initial_prompt=(
                "Find why 2 of 50 villager talk interactions fail in wayward_villager_collision "
                "on master (wide-body hitbox vs facing/distance check) and propose a minimal fix."
            ),
            context_files=[
                "Sprites/NPCs/wayward_villager.asm",
                "Tests/test_wayward_travelers.py",
                "Scripts/QA/scenarios.py",
            ],
            handoff_path=f"{handoffs_root}/oam_overrun_20261208/HANDOFF.md",
        ),
        TaskLaneItem(
            id="oam-guard-portal-abi",
            title="Audit OAM guard & Portal Rod 65816 ABI + asserts",
            lane="asm-banks",
            initial_prompt=(
                "Audit Core/oam_alloc_guard.asm and Items/portal_rod.asm for 65816 ABI safety: "
                "M/X width preservation, balanced PHP/PLP/PHB/PLB, .l addressing on $7E/$7F, "
                "and assert pc() <= guards before neighboring regions ($66FB00 Cutscene Director)."
            ),
            context_files=[
                "Core/oam_alloc_guard.asm",
                "Items/portal_rod.asm",
            ],
            handoff_path=f"{handoffs_root}/horse_oam_20261208/HANDOFF.md",
        ),
        TaskLaneItem(
            id="wardrobe-cut-audit",
            title="Verify Wardrobe cut left zero dangling refs",
            lane="asm-banks",
            initial_prompt=(
                "Verify commit 73653c041 (cutting Parallel Worlds, TP Zelda, and Tetra to free "
                "Banks $76/$79/$7E) left no stale outfit indices, SRAM bit assumptions, or "
                "out-of-bounds table lookups."
            ),
            context_files=[
                "Menu/menu_wardrobe.asm",
                "Data/wardrobe_roster.json",
                "Core/Generated/wardrobe_sheets.asm",
            ],
            handoff_path=f"{handoffs_root}/space_audit_2026-12-08/HANDOFF.md",
        ),
        TaskLaneItem(
            id="bank-headroom-validator",
            title="Audit bank_headroom.py vs editor-owned banks",
            lane="tooling",
            initial_prompt=(
                "Verify whether Scripts/Build/bank_headroom.py clearly separates editor-owned "
                "banks ($26, $3E/$3F, $20, $25, $27, $28) from free code banks ($76, $79, $7E) "
                "so agents do not mistake yaze data headroom for code space."
            ),
            context_files=[
                "Scripts/Build/bank_headroom.py",
                "Config/allocation_ownership.json",
            ],
            handoff_path=f"{handoffs_root}/space_audit_2026-12-08/HANDOFF.md",
        ),
        TaskLaneItem(
            id="msg-overflow-edge-cases",
            title="Stress-check Bank $76 message overflow & $76F060",
            lane="dialogue",
            initial_prompt=(
                "Inspect Tests/test_message_overflow.py and Scripts/Generate/validate_expanded_message_source.py. "
                "Identify untested edge cases around the Bank $2F tail reserve (600 B), empty stubs, "
                "or spilling past $76EFFF into Manta_CarryRiderOrbs_Long ($76F060)."
            ),
            context_files=[
                "Tests/test_message_overflow.py",
                "Scripts/Generate/validate_expanded_message_source.py",
                "Data/dialogue/expanded_messages.json",
            ],
            handoff_path=f"{handoffs_root}/message_overflow_2026-12-08/HANDOFF.md",
        ),
        TaskLaneItem(
            id="glacier-igloo-z3ed",
            title="Debug Glacier Igloo ($BE/$BF W4 $FC) save side effect",
            lane="graphics",
            initial_prompt=(
                "Trace why W4 $FC Glacier Igloo placement on maps $BE/$BF triggers a z3ed save "
                "side effect and identify the exact fix in special_overworld_resources.py or z3ed."
            ),
            context_files=[
                "Scripts/Build/special_overworld_resources.py",
                "Data/graphics/glacier_igloo/gFC_slot0.txt",
            ],
            handoff_path=f"{handoffs_root}/glacier_igloo_2026-12-08/HANDOFF.md",
        ),
        TaskLaneItem(
            id="minish-gate-checklist",
            title="Audit ENABLE_MINISH_WORLD_CONTENT=0 readiness",
            lane="minish",
            initial_prompt=(
                "Locate every ASM routine, graphics transfer, and map hook gated behind "
                "ENABLE_MINISH_WORLD_CONTENT and summarize what is ready vs what still blocks "
                "flipping the flag to 1."
            ),
            context_files=[
                "Config/feature_flags.asm",
                "Core/symbols.asm",
            ],
            handoff_path=f"{handoffs_root}/b93_cut_2026-12-08/HANDOFF.md",
        ),
    ]


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:40] or f"task-{int(time.time())}"


HANDOFF_FALLBACK_NAMES = ("HANDOFF.md", "REPORT.md", "README.md")


def resolve_handoff_path(handoff_path: str) -> Path | None:
    """Return the handoff file to read, falling back to a sibling note.

    Lane folders do not always hold a ``HANDOFF.md``: an audit folder may keep
    only ``REPORT.md``. When the named file is missing, use the first of
    ``HANDOFF_FALLBACK_NAMES`` that exists in the same folder.
    """
    if not handoff_path:
        return None
    p = Path(handoff_path).expanduser()
    if p.is_file():
        return p
    folder = p if p.is_dir() else p.parent
    if not folder.is_dir():
        return None
    for name in HANDOFF_FALLBACK_NAMES:
        candidate = folder / name
        if candidate.is_file():
            return candidate
    return None


def _display_path(path: Path) -> str:
    home = Path.home()
    try:
        return "~/" + str(path.relative_to(home))
    except ValueError:
        return str(path)


def _read_handoff_excerpt(handoff_path: str, max_chars: int = DEFAULT_HANDOFF_EXCERPT_CHARS) -> str:
    p = resolve_handoff_path(handoff_path)
    if p is None:
        return ""
    try:
        text = p.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""
    if len(text) <= max_chars:
        return text
    return text[:max_chars].rstrip() + "\n... [handoff excerpt truncated]"


def build_dispatch_prompt(task: TaskLaneItem, *, extra_note: str = "") -> str:
    """Compose a pre-warmed prompt carrying lane context and prior handoffs."""
    parts = [
        f"## Tracked Task [{task.lane}] · {task.title} (`{task.id}`)",
        task.initial_prompt,
    ]
    if task.context_files:
        files_md = "\n".join(f"- `{f}`" for f in task.context_files)
        parts.append(
            "### Primary Files (inspect directly with `workspace_read` using `query` or `start_line`; "
            "use `workspace_search` for repo-wide references)\n"
            + files_md
        )
    if task.last_handoff:
        parts.append(
            "### Previous Run Handoff (continue from here, do not redo finished work)\n"
            + task.last_handoff.strip()
        )
    else:
        upstream = _read_handoff_excerpt(task.handoff_path)
        resolved = resolve_handoff_path(task.handoff_path)
        if upstream and resolved is not None:
            parts.append(
                f"### Upstream Handoff (`{_display_path(resolved)}`)\n"
                + upstream
            )
        elif task.handoff_path:
            parts.append(
                f"### Upstream Handoff\n`{task.handoff_path}` was not found; "
                "work from the task text and the live files, and say so in the Handoff Summary."
            )
    if extra_note.strip():
        parts.append(f"### Additional Direction\n{extra_note.strip()}")
    parts.append(
        "### Output Contract\n"
        "End with a concise **Handoff Summary** (3-5 bullets: verified findings with file:line, "
        "any changes made, and exact next step) so the next run in this lane can pick up cleanly."
    )
    return "\n\n".join(parts)


class TaskLaneStore:
    """JSON-backed task & handoff lane store shared by z3cli and Z3Studio."""

    def __init__(self, path: Path | None = None):
        self.path = (path or default_task_lanes_path()).expanduser()
        self._items: list[TaskLaneItem] = []
        self.load()

    def load(self) -> list[TaskLaneItem]:
        if self.path.is_file():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, list):
                    self._items = [TaskLaneItem.from_dict(x) for x in raw if isinstance(x, dict)]
                    return list(self._items)
            except (OSError, json.JSONDecodeError):
                pass
        self._items = default_oracle_task_lanes()
        self.save()
        return list(self._items)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = [item.to_dict() for item in self._items]
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.path)

    def list(self) -> list[TaskLaneItem]:
        return list(self._items)

    def get(self, task_id: str) -> TaskLaneItem | None:
        key = task_id.strip().lower()
        for item in self._items:
            if item.id.lower() == key:
                return item
        return None

    def upsert(self, item: TaskLaneItem) -> TaskLaneItem:
        item.updated_at = time.time()
        for idx, existing in enumerate(self._items):
            if existing.id == item.id:
                self._items[idx] = item
                self.save()
                return item
        self._items.insert(0, item)
        self.save()
        return item

    def create(
        self,
        *,
        title: str,
        lane: str,
        initial_prompt: str,
        context_files: list[str] | None = None,
        handoff_path: str = "",
    ) -> TaskLaneItem:
        base_id = _slugify(title)
        candidate = base_id
        suffix = 2
        while self.get(candidate) is not None:
            candidate = f"{base_id}-{suffix}"
            suffix += 1
        item = TaskLaneItem(
            id=candidate,
            title=title.strip(),
            lane=lane.strip() or "general",
            initial_prompt=initial_prompt.strip(),
            context_files=list(context_files or []),
            handoff_path=handoff_path.strip(),
        )
        return self.upsert(item)

    def mark_running(self, task_id: str, session_id: str = "") -> TaskLaneItem | None:
        item = self.get(task_id)
        if item is None:
            return None
        item.status = "running"
        item.run_count += 1
        if session_id and session_id not in item.session_ids:
            item.session_ids.append(session_id)
        item.updated_at = time.time()
        self.save()
        return item

    def record_handoff(
        self,
        task_id: str,
        *,
        summary: str,
        status: str = "needs_review",
        session_id: str = "",
    ) -> TaskLaneItem | None:
        item = self.get(task_id)
        if item is None:
            return None
        if summary.strip():
            item.last_handoff = summary.strip()[:3000]
        if status in VALID_TASK_STATUSES:
            item.status = status
        if session_id and session_id not in item.session_ids:
            item.session_ids.append(session_id)
        item.updated_at = time.time()
        self.save()
        return item

    def set_status(self, task_id: str, status: str) -> TaskLaneItem | None:
        if status not in VALID_TASK_STATUSES:
            return None
        item = self.get(task_id)
        if item is None:
            return None
        item.status = status
        item.updated_at = time.time()
        self.save()
        return item
