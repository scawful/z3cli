"""Read-only AFS context and progressive SKILL.md tool bridge for z3cli."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from core.afs_context import (
    afs_search as _core_afs_search,
    discover_skills,
    load_afs_briefing,
    read_skill as _core_read_skill,
)


_TOOL_NAMES = frozenset({
    "list_skills",
    "read_skill",
    "afs_overview",
    "afs_search",
})


class AfsSkillsBridge:
    """Expose native AFS context lookups and progressive SKILL.md reads."""

    SERVER_NAME = "afs_skills"

    def __init__(
        self,
        workspace: Path,
        *,
        skill_roots: tuple[Path, ...] | None = None,
        timeout_s: float = 8.0,
    ):
        self.workspace = Path(workspace).expanduser().resolve()
        self._skill_roots = skill_roots
        self._timeout_s = max(1.0, float(timeout_s))

    async def connect(self) -> list[str]:
        return []

    def get_openai_tools(self) -> list[dict]:
        return [
            {
                "type": "function",
                "function": {
                    "name": "list_skills",
                    "description": (
                        "List available domain skills (SKILL.md entries) with their "
                        "names and concise descriptions. Call this before read_skill "
                        "when you need a specialized workflow or convention guide."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "filter": {
                                "type": "string",
                                "description": "Optional case-insensitive substring to filter skill names or descriptions.",
                            },
                        },
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "read_skill",
                    "description": (
                        "Load the full instructions for one registered skill by exact "
                        "name (for example 'oos-asm-quality' or 'z3ed-dungeon-edit-commands'). "
                        "Use progressively only when the skill applies to the current task."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "name": {
                                "type": "string",
                                "description": "Exact registered skill name from list_skills.",
                            },
                        },
                        "required": ["name"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "afs_overview",
                    "description": (
                        "Load a compact AFS context overview for the active workspace "
                        "(mount counts, codebase dirs, active tasks, handoffs, and matched skills)."
                    ),
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "afs_search",
                    "description": (
                        "Search the workspace AFS context mounts (.context knowledge, "
                        "scratchpad, hivemind, tasks, handoffs) for notes or prior facts."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "Search query string.",
                            },
                            "limit": {
                                "type": "integer",
                                "description": "Maximum search results to return (1-20).",
                                "default": 5,
                                "minimum": 1,
                                "maximum": 20,
                            },
                        },
                        "required": ["query"],
                    },
                },
            },
        ]

    async def call_tool(self, name: str, arguments: dict) -> str:
        args = arguments if isinstance(arguments, dict) else {}
        if name == "list_skills":
            return await asyncio.to_thread(self._list_skills, args)
        if name == "read_skill":
            return await asyncio.to_thread(self._read_skill, args)
        if name == "afs_overview":
            return await asyncio.to_thread(self._afs_overview)
        if name == "afs_search":
            return await asyncio.to_thread(self._afs_search, args)
        return json.dumps({"ok": False, "error": f"Unknown afs_skills tool '{name}'"})

    def get_tool_server(self, tool_name: str) -> str:
        return self.SERVER_NAME if tool_name in _TOOL_NAMES else "unknown"

    def is_write_tool(self, tool_name: str) -> bool | None:
        return False if tool_name in _TOOL_NAMES else None

    @property
    def tool_count(self) -> int:
        return len(_TOOL_NAMES)

    @property
    def server_names(self) -> list[str]:
        return [self.SERVER_NAME]

    @property
    def server_tool_counts(self) -> dict[str, int]:
        return {self.SERVER_NAME: len(_TOOL_NAMES)}

    async def close(self) -> None:
        return None

    def _list_skills(self, arguments: dict[str, Any]) -> str:
        needle = str(arguments.get("filter") or "").strip().lower()
        skills = discover_skills(roots=self._skill_roots, workspace=self.workspace)
        items = [
            {"name": s.name, "description": s.description}
            for s in skills
            if not needle or needle in s.name.lower() or needle in s.description.lower()
        ]
        return json.dumps(
            {"ok": True, "skills": items, "count": len(items)},
            ensure_ascii=False,
        )

    def _read_skill(self, arguments: dict[str, Any]) -> str:
        raw_name = str(arguments.get("name") or "").strip()
        try:
            payload = _core_read_skill(
                raw_name,
                roots=self._skill_roots,
                workspace=self.workspace,
            )
        except (ValueError, KeyError) as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)
        return json.dumps({"ok": True, **payload}, ensure_ascii=False)

    def _afs_overview(self) -> str:
        briefing = load_afs_briefing(self.workspace, timeout_s=self._timeout_s)
        return json.dumps(
            {
                "ok": bool(briefing.get("ok")),
                "project": briefing.get("project", ""),
                "context_path": briefing.get("context_path", ""),
                "total_mounts": briefing.get("total_mounts", 0),
                "summary_markdown": str(briefing.get("summary_markdown") or ""),
                "error": str(briefing.get("error") or ""),
            },
            ensure_ascii=False,
        )

    def _afs_search(self, arguments: dict[str, Any]) -> str:
        query = str(arguments.get("query") or "").strip()
        raw_limit = arguments.get("limit", 5)
        try:
            limit = max(1, min(int(raw_limit if raw_limit is not None else 5), 20))
        except (TypeError, ValueError):
            limit = 5
        result = _core_afs_search(
            query,
            self.workspace,
            limit=limit,
            timeout_s=self._timeout_s,
        )
        hits = list(result.get("results") or [])
        return json.dumps(
            {
                "ok": bool(result.get("ok")),
                "query": str(result.get("query") or query),
                "mode": str(result.get("mode") or "text"),
                "hits": hits,
                "count": len(hits),
                "error": str(result.get("error") or ""),
            },
            ensure_ascii=False,
        )
