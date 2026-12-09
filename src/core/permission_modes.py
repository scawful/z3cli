"""Session-level tool permission modes for z3cli and Z3Studio.

Permission modes sit on top of the existing per-tool approval flow:

- ``manual`` (default): every tool call that is not already covered by a
  sticky rule goes through the approval prompt, as before.
- ``accept-edits``: file edits the harness can snapshot (paths inside the
  workspace) are approved automatically and checkpointed. Everything else still
  prompts.
- ``plan``: write tools are denied outright, read-only tools run without a
  prompt, and the model is told to answer with a plan instead of editing.

The decision logic is kept pure so it can be tested without the serve loop.
"""

from __future__ import annotations

from dataclasses import dataclass


PERMISSION_MODE_MANUAL = "manual"
PERMISSION_MODE_AUTO_READ = "auto-read"
PERMISSION_MODE_ACCEPT_EDITS = "accept-edits"
PERMISSION_MODE_PLAN = "plan"
PERMISSION_MODE_BYPASS = "bypass"
PERMISSION_MODES: tuple[str, ...] = (
    PERMISSION_MODE_MANUAL,
    PERMISSION_MODE_AUTO_READ,
    PERMISSION_MODE_ACCEPT_EDITS,
    PERMISSION_MODE_PLAN,
    PERMISSION_MODE_BYPASS,
)
DEFAULT_PERMISSION_MODE = PERMISSION_MODE_MANUAL

_ALIASES = {
    "ask": PERMISSION_MODE_MANUAL,
    "default": PERMISSION_MODE_MANUAL,
    "auto_read": PERMISSION_MODE_AUTO_READ,
    "autoread": PERMISSION_MODE_AUTO_READ,
    "acceptedits": PERMISSION_MODE_ACCEPT_EDITS,
    "accept_edits": PERMISSION_MODE_ACCEPT_EDITS,
    "accept": PERMISSION_MODE_ACCEPT_EDITS,
    "readonly": PERMISSION_MODE_PLAN,
    "read-only": PERMISSION_MODE_PLAN,
    "allow-all": PERMISSION_MODE_BYPASS,
    "allow_all": PERMISSION_MODE_BYPASS,
}

PLAN_MODE_DENY_REASON = (
    "Plan mode: write tools are blocked. Describe the change as a plan instead of editing."
)


def normalize_permission_mode(value: object) -> str | None:
    """Return the canonical mode name, or None when the value is not a mode."""
    key = str(value or "").strip().lower()
    key = _ALIASES.get(key, key)
    return key if key in PERMISSION_MODES else None


@dataclass(frozen=True)
class PermissionDecision:
    """What the permission gate should do for one tool call.

    ``action`` is ``allow`` or ``deny`` when the mode decides on its own, or
    ``prompt`` when the normal approval flow (sticky rules, then the user) applies.
    """

    action: str
    reason: str = ""

    @property
    def decided(self) -> bool:
        return self.action in {"allow", "deny"}


PROMPT = PermissionDecision(action="prompt")


def decide_permission(
    mode: str,
    *,
    is_write: bool,
    is_file_edit: bool,
) -> PermissionDecision:
    """Map a permission mode and a tool call's shape to a gate decision.

    ``is_write`` means the tool mutates state (from the bridge's declaration or
    the write heuristic). ``is_file_edit`` means the call targets snapshot-able
    workspace paths, which is the only case ``accept-edits`` may auto-approve.
    """
    if mode == PERMISSION_MODE_PLAN:
        if is_write:
            return PermissionDecision(action="deny", reason=PLAN_MODE_DENY_REASON)
        return PermissionDecision(action="allow", reason="Plan mode: read-only tool")
    if mode == PERMISSION_MODE_AUTO_READ:
        if not is_write:
            return PermissionDecision(action="allow", reason="Auto-read mode: read-only tool")
        return PROMPT
    if mode == PERMISSION_MODE_BYPASS:
        return PermissionDecision(action="allow", reason="Bypass mode: auto-approved")
    if mode == PERMISSION_MODE_ACCEPT_EDITS and is_write and is_file_edit:
        return PermissionDecision(action="allow", reason="Accept-edits mode: workspace file edit")
    return PROMPT


def bridge_declares_write(bridge: object, tool_name: str) -> bool | None:
    """Ask the bridge for an authoritative write declaration, if it has one."""
    inner = getattr(bridge, "is_write_tool", None)
    if inner is None:
        return None
    try:
        declared = inner(tool_name)
    except Exception:
        return None
    return None if declared is None else bool(declared)


def build_permission_mode_prompt(mode: str) -> str:
    """System-prompt addendum for the active permission mode ('' for manual/accept-edits)."""
    if mode != PERMISSION_MODE_PLAN:
        return ""
    return "\n".join([
        "## Plan mode",
        "The user has put this session in plan mode. Write tools are blocked.",
        "Investigate with read-only tools as needed, then reply with a concrete, numbered plan:",
        "the files or ROM areas you would change, the exact edits in prose or small snippets,",
        "and how you would verify them. Do not claim that any change was made.",
        "The user will switch out of plan mode to approve and carry out the plan.",
    ])
