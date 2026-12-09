"""Local workspace file-reading bridge for z3cli.

Provides a small, read-only tool for reading files or listing directories under
the active workspace root. This avoids coupling basic source inspection to AFS
allowed-root policy, which may point at a different repository tree.
"""

from __future__ import annotations

import asyncio
import os
import re
import signal
import subprocess
from pathlib import Path

from core.workspace_tools import WORKSPACE_SEARCH_PARAMETERS


def _kill_process_group(proc: "asyncio.subprocess.Process") -> None:
    """Kill a shell and everything it started (POSIX process group / Windows tree)."""
    if os.name == "nt":
        # No process groups on Windows (os.killpg does not exist): kill the tree.
        try:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
            return
        except (ProcessLookupError, PermissionError, OSError):
            pass
    try:
        proc.kill()
    except (ProcessLookupError, OSError):
        pass


def _as_bool(value: object, default: bool) -> bool:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


class WorkspaceContextBridge:
    """Expose a read-only workspace file/context tool."""

    SERVER_NAME = "workspace"
    DEFAULT_MAX_LINES = 240
    DEFAULT_MAX_CHARS = 11_000
    DEFAULT_MAX_ENTRIES = 120
    _SKIP_PARTS = {".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv"}
    TOOL_NAMES = frozenset({"workspace_read", "workspace_search", "workspace_shell"})
    SEARCH_DEFAULT_RESULTS = 80
    SEARCH_MAX_RESULTS = 300
    SEARCH_TIMEOUT_S = 20

    def __init__(self, workspace: Path):
        self.workspace = workspace.expanduser().resolve()

    def get_openai_tools(self) -> list[dict]:
        return [
            {
                "type": "function",
                "function": {
                    "name": "workspace_read",
                    "description": (
                        "Read a workspace file (with optional start_line/end_line pagination or "
                        "in-file query search) or list a directory under the active project root."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "path": {
                                "type": "string",
                                "description": "Path relative to the active workspace root, or an absolute path within it.",
                            },
                            "start_line": {
                                "type": "integer",
                                "description": "1-based starting line number when reading a file (default 1).",
                                "default": 1,
                            },
                            "end_line": {
                                "type": "integer",
                                "description": "Optional 1-based inclusive ending line number.",
                            },
                            "max_lines": {
                                "type": "integer",
                                "description": "Maximum number of lines to include when reading a file.",
                                "default": self.DEFAULT_MAX_LINES,
                            },
                            "query": {
                                "type": "string",
                                "description": "Optional case-insensitive search text to filter matching lines (+2 lines context) inside a file; A|B matches any of the pieces.",
                            },
                        },
                        "required": ["path"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "workspace_search",
                    "description": (
                        "Read-only text search across every tracked file in the active workspace "
                        "(ASM, JSON, Python, docs). Returns path:line matches. Use it to find every "
                        "reference to a symbol, label, address or name before claiming none remain."
                    ),
                    "parameters": WORKSPACE_SEARCH_PARAMETERS,
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "workspace_shell",
                    "description": (
                        "Run a bounded shell command inside the active workspace directory "
                        "(e.g. git status/log/diff, rg, pytest, python3 validation scripts). "
                        "Subject to session permission mode."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "command": {
                                "type": "string",
                                "description": "Shell command to execute inside the workspace root.",
                            },
                            "timeout_s": {
                                "type": "integer",
                                "description": "Optional timeout in seconds (default 30, max 120).",
                                "default": 30,
                            },
                        },
                        "required": ["command"],
                    },
                },
            },
        ]

    def is_write_tool(self, tool_name: str) -> bool:
        return tool_name == "workspace_shell"

    async def call_tool(self, name: str, arguments: dict) -> str:
        if name == "workspace_shell":
            return await self._run_shell(arguments)
        if name == "workspace_search":
            return await self._search(arguments)
        if name != "workspace_read":
            return f"Error: Unknown tool '{name}'"

        raw_path = str(arguments.get("path", "") or "").strip()
        raw_start = arguments.get("start_line", arguments.get("offset", 1))
        start_line = max(1, int(raw_start or 1))
        raw_end = arguments.get("end_line")
        end_line = int(raw_end) if raw_end is not None and str(raw_end).strip() != "" else None
        raw_max = arguments.get("max_lines", arguments.get("limit", self.DEFAULT_MAX_LINES))
        max_lines = max(1, int(raw_max or self.DEFAULT_MAX_LINES))
        query = str(arguments.get("query", "") or "").strip()

        try:
            target = self._resolve_path(raw_path)
        except ValueError as exc:
            return f"Error calling {name}: {exc}"

        if not target.exists():
            return self._render_missing(raw_path, target)
        if target.is_dir():
            return self._render_directory(target)
        return self._render_file(
            target,
            start_line=start_line,
            end_line=end_line,
            max_lines=max_lines,
            query=query,
        )

    def get_tool_server(self, tool_name: str) -> str:
        return self.SERVER_NAME if tool_name in self.TOOL_NAMES else "unknown"

    @property
    def tool_count(self) -> int:
        return len(self.TOOL_NAMES)

    @property
    def server_names(self) -> list[str]:
        return [self.SERVER_NAME]

    @property
    def server_tool_counts(self) -> dict[str, int]:
        return {self.SERVER_NAME: len(self.TOOL_NAMES)}

    async def _run_shell(self, arguments: dict) -> str:
        cmd = str(arguments.get("command", "") or "").strip()
        if not cmd:
            return "Error: workspace_shell requires a non-empty command."
        timeout_s = max(1, min(120, int(arguments.get("timeout_s", 30) or 30)))
        try:
            proc = await asyncio.create_subprocess_shell(
                cmd,
                cwd=str(self.workspace),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
            )
            try:
                out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
            except asyncio.TimeoutError:
                # The shell's children (pytest, builds) share its new process
                # group; killing only the shell would leave them running.
                _kill_process_group(proc)
                await proc.wait()
                return f"Command timed out after {timeout_s}s (process group killed): {cmd}"
        except Exception as exc:
            return f"Error running shell command: {exc}"
        stdout = out_b.decode("utf-8", errors="replace").strip()
        stderr = err_b.decode("utf-8", errors="replace").strip()
        combined = stdout
        if stderr:
            combined = f"{combined}\n[stderr]\n{stderr}".strip()
        if len(combined) > self.DEFAULT_MAX_CHARS:
            combined = combined[: self.DEFAULT_MAX_CHARS] + "\n... [output truncated]"
        return f"$ {cmd}\nexit_code={proc.returncode}\n{combined or '(no output)'}"

    async def _search(self, arguments: dict) -> str:
        pattern = str(arguments.get("pattern") or arguments.get("query") or "").strip()
        if not pattern:
            return "Error: workspace_search requires a non-empty pattern."
        path_glob = str(arguments.get("path_glob") or arguments.get("path") or "").strip()
        regex = _as_bool(arguments.get("regex"), False)
        ignore_case = _as_bool(arguments.get("ignore_case"), True)
        try:
            limit = int(arguments.get("max_results") or self.SEARCH_DEFAULT_RESULTS)
        except (TypeError, ValueError):
            limit = self.SEARCH_DEFAULT_RESULTS
        limit = max(1, min(self.SEARCH_MAX_RESULTS, limit))

        argv = ["git", "-C", str(self.workspace), "grep", "-n", "-I", "--no-color", "--untracked",
                "--exclude-standard"]
        argv.append("-E" if regex else "-F")
        if ignore_case:
            argv.append("-i")
        # Models write `A|B|C` expecting alternation even in plain-text mode; a
        # literal search for the whole string then reports a false 0 matches.
        alternatives = [pattern]
        if not regex and "|" in pattern:
            alternatives = [part.strip() for part in pattern.split("|") if part.strip()] or [pattern]
        for alt in alternatives:
            argv += ["-e", alt]
        argv.append("--")
        if path_glob:
            argv.append(path_glob)
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=self.SEARCH_TIMEOUT_S)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                return f"workspace_search timed out after {self.SEARCH_TIMEOUT_S}s; narrow path_glob."
        except OSError as exc:
            return f"Error running workspace_search: {exc}"
        if proc.returncode not in (0, 1):
            err = err_b.decode("utf-8", errors="replace").strip()
            return f"Error: workspace_search failed (git grep exit {proc.returncode}): {err[:400]}"
        lines = [ln for ln in out_b.decode("utf-8", errors="replace").splitlines() if ln]
        scope = f" in {path_glob}" if path_glob else ""
        mode = "regex" if regex else ("any of" if len(alternatives) > 1 else "text")
        header = f"workspace_search {mode} {pattern!r}{scope}"
        if not lines:
            return f"{header}: 0 matches in tracked or unignored files."
        files: dict[str, int] = {}
        for ln in lines:
            files[ln.split(":", 1)[0]] = files.get(ln.split(":", 1)[0], 0) + 1
        shown = [ln if len(ln) <= 240 else ln[:240] + " …" for ln in lines[:limit]]
        out = [f"{header}: {len(lines)} matching lines in {len(files)} files"]
        out.append("files: " + ", ".join(f"{path} ({count})" for path, count in list(files.items())[:40]))
        out.extend(shown)
        if len(lines) > limit:
            out.append(f"... {len(lines) - limit} more matches; narrow path_glob or raise max_results.")
        text = "\n".join(out)
        if len(text) > self.DEFAULT_MAX_CHARS:
            text = text[: self.DEFAULT_MAX_CHARS] + "\n... [output truncated; narrow path_glob]"
        return text

    async def close(self) -> None:
        return None

    def _resolve_path(self, raw_path: str) -> Path:
        if not raw_path or raw_path in {".", "./"}:
            candidate = self.workspace
        else:
            candidate = Path(raw_path).expanduser()
            if not candidate.is_absolute():
                candidate = self.workspace / candidate
        resolved = candidate.resolve()
        if not resolved.is_relative_to(self.workspace):
            suffix_match = self._resolve_workspace_suffix(resolved)
            if suffix_match is not None:
                return suffix_match
            raise ValueError(
                f"path is outside the active workspace: {resolved} (workspace: {self.workspace})",
            )
        return resolved

    def _resolve_workspace_suffix(self, path: Path) -> Path | None:
        """Recover when a model prepends the wrong home/workspace root.

        Local models sometimes ask for paths like
        ``/Users/scawful/.z3cli/config/chat_registry.toml`` even though the
        active workspace already contains ``config/chat_registry.toml``. Accept
        an existing workspace-relative suffix rather than failing the read.
        """
        parts = path.parts
        for length in range(min(4, len(parts)), 1, -1):
            suffix = Path(*parts[-length:])
            candidate = (self.workspace / suffix).resolve()
            if candidate.exists() and candidate.is_relative_to(self.workspace):
                return candidate
        return None

    def _display_path(self, path: Path) -> str:
        try:
            rel = path.relative_to(self.workspace)
        except ValueError:
            return str(path)
        return "." if str(rel) == "." else str(rel)

    def _render_directory(self, path: Path) -> str:
        entries = sorted(
            path.iterdir(),
            key=lambda item: (item.is_file(), item.name.lower()),
        )
        lines = [f"Directory: {self._display_path(path)}"]
        for entry in entries[: self.DEFAULT_MAX_ENTRIES]:
            label = self._display_path(entry)
            if entry.is_dir():
                label += "/"
            lines.append(f"- {label}")
        remaining = len(entries) - self.DEFAULT_MAX_ENTRIES
        if remaining > 0:
            lines.append(f"... {remaining} more entries omitted")
        return "\n".join(lines)

    def _render_file(
        self,
        path: Path,
        *,
        start_line: int = 1,
        end_line: int | None = None,
        max_lines: int = 240,
        query: str = "",
    ) -> str:
        data = path.read_bytes()
        if b"\x00" in data[:4096]:
            return (
                f"Binary file: {self._display_path(path)}\n"
                f"Size: {len(data)} bytes"
            )

        text = data.decode("utf-8", errors="replace")
        lines = text.splitlines()
        total = len(lines)
        width = len(str(max(1, total)))

        if query:
            # `A|B` means any of the pieces, as in workspace_search.
            needles = [part.strip().lower() for part in query.split("|") if part.strip()] or [query.lower()]
            hit_indices = [
                i for i, ln in enumerate(lines)
                if any(needle in ln.lower() for needle in needles)
            ]
            if not hit_indices:
                return (
                    f"File: {self._display_path(path)}\n"
                    f"Lines: {total}\n"
                    f"Query '{query}': 0 matches."
                )
            included: set[int] = set()
            for hi in hit_indices:
                for ctx in range(max(0, hi - 2), min(total, hi + 3)):
                    included.add(ctx)
            rendered: list[str] = []
            char_count = 0
            last_idx = -2
            truncated = False
            for idx in sorted(included):
                if last_idx >= 0 and idx > last_idx + 1:
                    rendered.append("---")
                numbered = f"{idx + 1:>{width}} | {lines[idx]}"
                if rendered and char_count + len(numbered) + 1 > self.DEFAULT_MAX_CHARS:
                    truncated = True
                    break
                rendered.append(numbered)
                char_count += len(numbered) + 1
                last_idx = idx
            footer = (
                f"\n... truncated ({len(hit_indices)} matching lines total; narrow query or pass start_line/end_line)"
                if truncated
                else ""
            )
            header = (
                f"File: {self._display_path(path)}\n"
                f"Lines: {total} | Query '{query}': {len(hit_indices)} match(es)\n"
            )
            return header + "\n".join(rendered) + footer

        start_idx = max(0, start_line - 1)
        if end_line is not None and end_line >= start_line:
            stop_idx = min(total, end_line)
        else:
            stop_idx = min(total, start_idx + max(1, max_lines))

        rendered = []
        char_count = 0
        last_shown = start_idx
        truncated_chars = False
        for idx in range(start_idx, stop_idx):
            numbered = f"{idx + 1:>{width}} | {lines[idx]}"
            if rendered and char_count + len(numbered) + 1 > self.DEFAULT_MAX_CHARS:
                truncated_chars = True
                break
            rendered.append(numbered)
            char_count += len(numbered) + 1
            last_shown = idx + 1

        if last_shown < total:
            next_start = last_shown + 1
            reason = "char cap" if truncated_chars else "line window"
            rendered.append(
                f"... showing lines {start_line}-{last_shown} of {total} ({reason}). "
                f"Pass start_line={next_start}, max_lines=240 or query=\"...\" to read further."
            )

        header = (
            f"File: {self._display_path(path)}\n"
            f"Lines: {total}\n"
        )
        return header + "\n".join(rendered)

    def _render_missing(self, raw_path: str, target: Path) -> str:
        lines = [
            f"Path not found in workspace: {raw_path or '.'}",
            f"Workspace root: {self.workspace}",
            f"Resolved path: {target}",
        ]
        suggestions = self._suggest_paths(raw_path)
        if suggestions:
            lines.append("Possible matches:")
            lines.extend(f"- {suggestion}" for suggestion in suggestions)
        return "\n".join(lines)

    def _suggest_paths(self, raw_path: str) -> list[str]:
        needle = Path(raw_path).name.strip()
        if not needle:
            return []
        matches: list[str] = []
        normalized_needle = re.sub(r"[^a-z0-9]+", "", needle.lower())
        for candidate in self.workspace.rglob("*"):
            if any(part in self._SKIP_PARTS for part in candidate.parts):
                continue
            if not candidate.is_file():
                continue
            candidate_name = candidate.name
            normalized_candidate = re.sub(r"[^a-z0-9]+", "", candidate_name.lower())
            if candidate_name != needle and normalized_candidate != normalized_needle:
                continue
            matches.append(self._display_path(candidate))
            if len(matches) >= 8:
                break
        return matches
