"""Project instruction and memory discovery for the system prompt.

Walks from the workspace up to the enclosing git root (or the filesystem root)
and collects instruction files in each directory:

- ``AGENTS.md``
- ``CLAUDE.md``
- ``.z3studio/memory.md``

A global ``~/.z3studio/memory.md`` is included first when present. Sources are
ordered outermost first, so deeper files come later and can refine the broader
rules. Duplicate files (for example a symlinked ``CLAUDE.md``) are loaded once.
Each file and the combined block are size-capped so a large memory file cannot
crowd out the rest of the prompt.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


MEMORY_FILENAMES: tuple[str, ...] = ("AGENTS.md", "CLAUDE.md", ".z3studio/memory.md")
GLOBAL_MEMORY_PATH = Path(".z3studio") / "memory.md"
MAX_FILE_CHARS = 12_000
MAX_TOTAL_CHARS = 24_000
MAX_WALK_DEPTH = 12


@dataclass
class MemorySource:
    path: Path
    text: str
    truncated: bool = False

    @property
    def chars(self) -> int:
        return len(self.text)


@dataclass
class ProjectMemory:
    sources: list[MemorySource] = field(default_factory=list)

    @property
    def paths(self) -> list[str]:
        return [str(source.path) for source in self.sources]

    def render(self) -> str:
        """Prompt block with a header per source. Empty string when there is nothing to add."""
        if not self.sources:
            return ""
        parts = ["## Project instructions and memory"]
        for source in self.sources:
            label = source.path.name if source.path.name != "memory.md" else f"{source.path.parent.name}/memory.md"
            parts.append(f"### {label} ({source.path})")
            parts.append(source.text.strip())
            if source.truncated:
                parts.append("[truncated]")
        return "\n\n".join(parts)


def _find_git_root(start: Path) -> Path | None:
    current = start
    for _ in range(MAX_WALK_DEPTH):
        if (current / ".git").exists():
            return current
        if current.parent == current:
            return None
        current = current.parent
    return None


def discover_memory_files(workspace: Path, *, home: Path | None = None) -> list[Path]:
    """Return candidate memory files, outermost first, without reading them."""
    workspace = workspace.expanduser().resolve()
    home = (home or Path.home()).expanduser().resolve()

    dirs: list[Path] = []
    stop = _find_git_root(workspace)
    current = workspace
    for _ in range(MAX_WALK_DEPTH):
        dirs.append(current)
        if stop is not None and current == stop:
            break
        if current.parent == current:
            break
        current = current.parent
    dirs.reverse()  # outermost first

    candidates: list[Path] = []
    global_memory = home / GLOBAL_MEMORY_PATH
    if global_memory.is_file():
        candidates.append(global_memory)
    for directory in dirs:
        for name in MEMORY_FILENAMES:
            candidate = directory / name
            if candidate.is_file():
                candidates.append(candidate)

    seen: set[Path] = set()
    ordered: list[Path] = []
    for candidate in candidates:
        resolved = candidate.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        ordered.append(candidate)
    return ordered


def load_project_memory(workspace: Path, *, home: Path | None = None) -> ProjectMemory:
    """Read discovered memory files, capping per-file and total size."""
    sources: list[MemorySource] = []
    budget = MAX_TOTAL_CHARS
    for path in discover_memory_files(workspace, home=home):
        if budget <= 0:
            break
        try:
            raw = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if not raw.strip():
            continue
        limit = min(MAX_FILE_CHARS, budget)
        truncated = len(raw) > limit
        text = raw[:limit] if truncated else raw
        budget -= len(text)
        sources.append(MemorySource(path=path, text=text, truncated=truncated))
    return ProjectMemory(sources=sources)


def build_project_memory_prompt(workspace: Path, *, home: Path | None = None) -> str:
    return load_project_memory(workspace, home=home).render()
