"""Task-type routing for hybrid mode.

Hybrid mode sends planning, review, and general turns to a frontier planner (Anthropic or
OpenAI). It sends ASM and domain work to a local Oracle specialist, which has the Zelda tools
and the 65816 training. The router is deterministic and keyword based, so a decision can be
explained and tested. It never picks a model that is not in the registry.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Mapping

from core.config import ModelConfig


TASK_PLANNING = "planning"
TASK_ASM = "asm"
TASK_DOMAIN = "domain"
TASK_GENERAL = "general"

# Explicit planning, review, or explanation asks go to the frontier planner even when they
# mention ASM or Zelda content. "design a hook" is a planning turn; "patch the hook" is ASM work.
PLANNING_KEYWORDS = (
    "plan", "design", "architecture", "roadmap", "strategy", "tradeoff", "trade-off",
    "compare", "review", "summarize", "summarise", "explain", "why ", "decide", "proposal",
)
ASM_KEYWORDS = (
    "asm", "assembly", "65816", "opcode", "routine", "hook", "patch", "lorom", "hirom", ".asm",
    "mesen", "vram", "dma", "bank", "label", "rts", "rtl", "jsl", "jml", "org $",
)
DOMAIN_KEYWORDS = (
    "sprite", "room", "overworld", "dungeon", "palette", "tileset", "tile16", "tile8", "npc",
    "dialogue", "message", "boss", "enemy", "music", "item", "chest", "door", "map",
)

# Preferred local specialists, best first. Only names present in the registry and local are used.
ASM_SPECIALIST_PREFERENCE = ("hylia", "zelda", "nayru", "farore", "oracle-mythic", "oracle-pro", "oracle", "oracle-qwen35-9b", "oracle-fast")
DOMAIN_SPECIALIST_PREFERENCE = ("nayru", "hylia", "zelda", "farore", "oracle", "oracle-mythic", "oracle-pro", "oracle-fast", "oracle-qwen35-9b")


@dataclass(frozen=True)
class RouteDecision:
    task_type: str
    target: str
    reason: str
    used_frontier: bool

    @property
    def ok(self) -> bool:
        return bool(self.target)


def _word_start_pattern(keywords: Iterable[str]) -> re.Pattern[str]:
    """Match keywords at the start of a word, so `rts` hits "rts" but not "parts" or "reports".

    Prefixes still match, so `item` covers "items" and `message` covers "messages".
    """
    return re.compile("|".join(rf"(?<![a-z0-9]){re.escape(keyword)}" for keyword in keywords))


_PLANNING_RE = _word_start_pattern(PLANNING_KEYWORDS)
_ASM_RE = _word_start_pattern(ASM_KEYWORDS)
_DOMAIN_RE = _word_start_pattern(DOMAIN_KEYWORDS)


def classify_task(prompt: str) -> str:
    """Return one of planning, asm, domain, or general."""
    text = prompt.lower()
    if _PLANNING_RE.search(text):
        return TASK_PLANNING
    if _ASM_RE.search(text):
        return TASK_ASM
    if _DOMAIN_RE.search(text):
        return TASK_DOMAIN
    return TASK_GENERAL


def local_specialists(models: Mapping[str, ModelConfig]) -> list[ModelConfig]:
    """Local models that can be spawned as specialists (excludes orchestrators and spawn-only lanes)."""
    specialists: list[ModelConfig] = []
    for model in models.values():
        if not model.is_local:
            continue
        tags = {tag.lower() for tag in model.tags}
        if "orchestrator" in tags or model.spawn_only:
            continue
        specialists.append(model)
    return specialists


def _pick(
    candidates: list[ModelConfig],
    preference: tuple[str, ...],
    required_tag: str,
) -> ModelConfig | None:
    by_name = {model.name: model for model in candidates if required_tag in {t.lower() for t in model.tags}}
    for name in preference:
        if name in by_name:
            return by_name[name]
    return None


def route_task(
    prompt: str,
    *,
    models: Mapping[str, ModelConfig],
    planner: str | None,
) -> RouteDecision:
    """Pick the target for one hybrid turn.

    `planner` is the frontier orchestrator (for example `claude-sonnet`). It is used for planning
    and general turns, and as the fallback when no local specialist fits.
    """
    task_type = classify_task(prompt)
    planner_model = models.get(planner or "")
    planner_ok = planner_model is not None and (not planner_model.is_cloud or planner_model.resolve_api_key())
    specialists = local_specialists(models)

    if task_type in (TASK_PLANNING, TASK_GENERAL):
        if planner_ok:
            return RouteDecision(task_type, planner or "", f"hybrid-{task_type}: frontier planner", True)
        fallback = _pick(specialists, DOMAIN_SPECIALIST_PREFERENCE, "oracle")
        if fallback is not None:
            return RouteDecision(task_type, fallback.name, f"hybrid-{task_type}: no planner, local fallback", False)
        return RouteDecision(task_type, "", f"hybrid-{task_type}: no planner or local specialist", False)

    preference = ASM_SPECIALIST_PREFERENCE if task_type == TASK_ASM else DOMAIN_SPECIALIST_PREFERENCE
    specialist = _pick(specialists, preference, "oracle")
    if specialist is not None:
        return RouteDecision(task_type, specialist.name, f"hybrid-{task_type}: local specialist", False)
    if planner_ok:
        return RouteDecision(task_type, planner or "", f"hybrid-{task_type}: no local specialist, frontier", True)
    return RouteDecision(task_type, "", f"hybrid-{task_type}: no local specialist or planner", False)
