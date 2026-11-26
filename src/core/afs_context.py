"""Native AFS context briefing, progressive SKILL.md discovery, and KV warm-prefix helpers."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
from typing import Any

from core.compaction import estimate_tokens


DEFAULT_SKILL_ROOTS = (
    Path.home() / ".agents" / "skills",
)
_FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|$)", re.S)


@dataclass(frozen=True)
class SkillSummary:
    """Compact metadata for a discovered SKILL.md entry."""

    name: str
    description: str
    path: str


def _parse_frontmatter(text: str, fallback_name: str) -> tuple[str, str]:
    """Extract `name` and single-line `description` from SKILL.md YAML frontmatter without PyYAML."""
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return fallback_name, ""
    block = match.group(1)
    name = fallback_name
    desc_lines: list[str] = []
    collecting_desc = False
    for raw_line in block.splitlines():
        line = raw_line.rstrip()
        if not line.strip():
            if collecting_desc:
                break
            continue
        if not raw_line[0].isspace():
            collecting_desc = False
            if ":" in line:
                key, val = line.split(":", 1)
                key = key.strip().lower()
                val = val.strip()
                if key == "name" and val:
                    name = val.strip("\"'")
                elif key == "description":
                    if val in (">-", "|", ">", "|-"):
                        collecting_desc = True
                    else:
                        desc_lines = [val.strip("\"'")]
        elif collecting_desc:
            desc_lines.append(line.strip())
    description = re.sub(r"\s+", " ", " ".join(desc_lines)).strip()
    return name or fallback_name, description


def _skill_roots(workspace: Path | None = None, roots: tuple[Path, ...] | None = None) -> tuple[Path, ...]:
    if roots is not None:
        return roots
    ordered: list[Path] = []
    if workspace is not None:
        local_skills = Path(workspace) / ".skills"
        if local_skills.is_dir():
            ordered.append(local_skills)
    ordered.extend(DEFAULT_SKILL_ROOTS)
    return tuple(ordered)


def discover_skills(
    roots: tuple[Path, ...] | None = None,
    *,
    workspace: Path | None = None,
) -> list[SkillSummary]:
    """Scan skill roots for `*/SKILL.md` files and return deduplicated summaries sorted by name."""
    by_name: dict[str, SkillSummary] = {}
    for root in _skill_roots(workspace=workspace, roots=roots):
        root_path = Path(root).expanduser()
        if not root_path.is_dir():
            continue
        try:
            entries = sorted(root_path.iterdir())
        except OSError:
            continue
        for entry in entries:
            if not entry.is_dir():
                continue
            skill_md = entry / "SKILL.md"
            if not skill_md.is_file():
                continue
            try:
                raw = skill_md.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            name, description = _parse_frontmatter(raw, entry.name)
            if name not in by_name:
                by_name[name] = SkillSummary(
                    name=name,
                    description=description,
                    path=str(skill_md.resolve()),
                )
    return [by_name[k] for k in sorted(by_name)]


def read_skill(
    name: str,
    roots: tuple[Path, ...] | None = None,
    *,
    workspace: Path | None = None,
    max_chars: int = 12000,
) -> dict[str, Any]:
    """Load one registered SKILL.md by exact skill name (never raw paths)."""
    clean_name = str(name or "").strip()
    if not clean_name or "/" in clean_name or "\\" in clean_name or ".." in clean_name:
        raise ValueError(f"Invalid skill name: {name!r}")
    skills = discover_skills(roots, workspace=workspace)
    match = next((s for s in skills if s.name == clean_name), None)
    if match is None:
        raise KeyError(f"Unknown skill: {clean_name}")
    text = Path(match.path).read_text(encoding="utf-8", errors="replace")
    truncated = len(text) > max_chars
    if truncated:
        text = text[:max_chars].rstrip() + "\n\n[... truncated ...]"
    return {
        "name": match.name,
        "description": match.description,
        "path": match.path,
        "content": text,
        "truncated": truncated,
    }


def build_skills_index_prompt(skills: list[SkillSummary], *, max_skills: int = 40) -> str:
    """Format discovered skills into a compact frozen bullet list for KV-cached system prompts."""
    if not skills:
        return ""
    lines = ["## Available Domain Skills"]
    for skill in skills[:max_skills]:
        desc = skill.description[:140].rstrip()
        if len(skill.description) > 140:
            desc += "..."
        lines.append(f"- `{skill.name}`: {desc}" if desc else f"- `{skill.name}`")
    if len(skills) > max_skills:
        lines.append(f"- ... ({len(skills) - max_skills} more via `workbench/skills`)")
    return "\n".join(lines)


def _format_afs_start_summary(data: dict[str, Any], *, max_chars: int = 2400) -> str:
    lines: list[str] = []
    project = str(data.get("project_name") or data.get("project") or "").strip()
    desc = str(data.get("project_description") or "").strip()
    if project:
        lines.append(f"Project: `{project}`" + (f" — {desc}" if desc else ""))
    context_path = str(data.get("context_path") or "").strip()
    if context_path:
        profile = str(data.get("profile") or "").strip()
        mounts = data.get("total_mounts")
        extras = []
        if profile:
            extras.append(f"profile: `{profile}`")
        if isinstance(mounts, int):
            extras.append(f"mounts: {mounts}")
        suffix = f" ({', '.join(extras)})" if extras else ""
        lines.append(f"Context root: `{context_path}`{suffix}")
    codebase = data.get("codebase")
    if isinstance(codebase, dict):
        top_dirs = [str(d) for d in (codebase.get("top_level_dirs") or []) if d]
        if top_dirs:
            lines.append(f"Top-level dirs: {', '.join(top_dirs[:20])}")
        samples = [str(p) for p in (codebase.get("sample_paths") or []) if p]
        if samples:
            lines.append(f"Key entrypoints: {', '.join(f'`{p}`' for p in samples[:12])}")
    status = data.get("status")
    if isinstance(status, dict):
        counts = status.get("mount_counts")
        if isinstance(counts, dict):
            non_zero = ", ".join(f"{k}={counts[k]}" for k in sorted(counts) if counts[k])
            if non_zero:
                lines.append(f"Mounts: {non_zero}")
    for key, label in (("tasks", "Tasks"), ("pending_tasks", "Pending tasks"), ("messages", "Messages"), ("handoffs", "Handoffs")):
        val = data.get(key)
        if isinstance(val, list) and val:
            lines.append(f"{label} ({len(val)}):")
            for item in val[:4]:
                if isinstance(item, dict):
                    title = item.get("title") or item.get("summary") or item.get("id") or item.get("subject") or ""
                    lines.append(f"  - {str(title)[:140]}")
                else:
                    lines.append(f"  - {str(item)[:140]}")
    skills = data.get("matched_skills") or data.get("skills")
    if isinstance(skills, list) and skills:
        names = [str(s.get("name") if isinstance(s, dict) else s) for s in skills[:8]]
        lines.append(f"Matched AFS skills: {', '.join(names)}")
    summary = "\n".join(lines).strip()
    if len(summary) > max_chars:
        summary = summary[:max_chars].rstrip() + "\n[... truncated ...]"
    return summary


def load_afs_briefing(
    workspace: Path,
    *,
    timeout_s: float = 8.0,
    max_chars: int = 2400,
) -> dict[str, Any]:
    """Run `afs context overview --path <workspace> --json` safely with clean fallback."""
    ws = Path(workspace).expanduser()
    cmd = ["afs", "context", "overview", "--path", str(ws), "--json"]
    try:
        proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout_s)
    except FileNotFoundError:
        return {"ok": False, "error": "afs CLI not found", "summary_markdown": "", "chars": 0}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"afs context overview timed out after {timeout_s:.1f}s", "summary_markdown": "", "chars": 0}
    except OSError as exc:
        return {"ok": False, "error": str(exc), "summary_markdown": "", "chars": 0}

    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()[:300]
        return {"ok": False, "error": err, "summary_markdown": "", "chars": 0}

    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        return {"ok": False, "error": f"invalid afs JSON: {exc}", "summary_markdown": "", "chars": 0}

    if not isinstance(data, dict):
        return {"ok": False, "error": "unexpected afs payload type", "summary_markdown": "", "chars": 0}

    summary = _format_afs_start_summary(data, max_chars=max_chars)
    return {
        "ok": True,
        "project": data.get("project_name") or data.get("project") or "",
        "context_path": data.get("context_path", ""),
        "total_mounts": data.get("total_mounts", 0),
        "summary_markdown": summary,
        "chars": len(summary),
    }


def afs_search(
    query: str,
    workspace: Path,
    *,
    limit: int = 5,
    timeout_s: float = 8.0,
) -> dict[str, Any]:
    """Run `afs search <query> --path <workspace> --limit <limit> --json` safely."""
    clean_query = str(query or "").strip()
    if not clean_query:
        return {"ok": False, "query": "", "error": "empty query", "results": []}
    ws = Path(workspace).expanduser()
    cmd = ["afs", "search", clean_query, "--path", str(ws), "--limit", str(max(1, min(int(limit), 20))), "--json"]
    try:
        proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout_s)
    except FileNotFoundError:
        return {"ok": False, "query": clean_query, "error": "afs CLI not found", "results": []}
    except subprocess.TimeoutExpired:
        return {"ok": False, "query": clean_query, "error": f"afs search timed out after {timeout_s:.1f}s", "results": []}
    except OSError as exc:
        return {"ok": False, "query": clean_query, "error": str(exc), "results": []}

    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()[:300]
        return {"ok": False, "query": clean_query, "error": err, "results": []}
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        return {"ok": False, "query": clean_query, "error": f"invalid afs search JSON: {exc}", "results": []}
    if not isinstance(payload, dict):
        return {"ok": False, "query": clean_query, "error": "unexpected search payload", "results": []}
    return {
        "ok": True,
        "query": payload.get("query", clean_query),
        "mode": payload.get("mode", "text"),
        "results": payload.get("results") or [],
    }


def compose_warm_prefix(
    *,
    base_system: str,
    z3cli_md: str = "",
    afs_briefing: str = "",
    skills_index: str = "",
) -> dict[str, Any]:
    """Concatenate stable system/reference/AFS sections in deterministic KV-cache order."""
    ordered_sections = [
        ("system", base_system.strip()),
        ("z3cli_md", z3cli_md.strip()),
        ("afs_briefing", ("## AFS Project Context\n" + afs_briefing.strip()) if afs_briefing.strip() else ""),
        ("skills_index", skills_index.strip()),
    ]
    non_empty = [text for _, text in ordered_sections if text]
    prefix = "\n\n".join(non_empty)
    section_tokens = {name: estimate_tokens(text) for name, text in ordered_sections}
    digest = hashlib.sha256(prefix.encode("utf-8")).hexdigest()[:16]
    return {
        "prefix": prefix,
        "prefix_hash": digest,
        "total_tokens_est": estimate_tokens(prefix),
        "sections": section_tokens,
    }


def record_compaction_note(
    summary: str,
    workspace: Path,
    session_id: str,
) -> Path | None:
    """Persist compacted conversation summary into `.context/scratchpad/z3cli-compactions/` if present."""
    clean_summary = str(summary or "").strip()
    if not clean_summary:
        return None
    context_dir = Path(workspace).expanduser() / ".context"
    if not context_dir.is_dir():
        return None
    safe_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(session_id or "session")).strip("._") or "session"
    out_dir = context_dir / "scratchpad" / "z3cli-compactions"
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{safe_id}.md"
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    block = f"## Compaction ({stamp})\n\n{clean_summary}\n\n"
    with target.open("a", encoding="utf-8") as handle:
        handle.write(block)
    return target
