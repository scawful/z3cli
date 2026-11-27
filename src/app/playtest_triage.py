"""Playtest stall/failure triage prompt builder and headless assertion checker.

Reads `campaign_play.py` (`oracle.campaign-play.v1` `run.json`) or
`lakesnes_gauntlet.py` (`lakesnes-qa-gauntlet` `gauntlet_report.json` /
single scenario JSON) failure payloads alongside a room ID, builds a grounded
read-only `z3ed` inspection prompt ready for `z3cli --headless --model
oracle-mythic`, and validates headless JSONL outputs with strict anti-false-pass
assertions (rejecting `len=0`, whitespace-only, think-only, tool-call-only,
and non-clean `stop_reason` stops).
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, IO, Sequence

from core.engine import _is_mutating_tool


DEFAULT_TRIAGE_MODEL = "oracle-mythic"
DEFAULT_MIN_ANSWER_CHARS = 24
NON_CLEAN_STOP_REASONS = frozenset({"empty", "length", "denied", "max_rounds", "cancelled"})
READONLY_Z3ED_INSPECTION_COMMANDS = (
    "dungeon-describe-room",
    "dungeon-list-sprites",
    "dungeon-list-objects",
    "dungeon-room-header",
    "dungeon-list-chests",
    "dungeon-get-entrance",
)
_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)
_UNCLOSED_THINK_RE = re.compile(r"<think>.*$", re.DOTALL)
_TOOL_CALL_RE = re.compile(r"<tool_call>.*?</tool_call>", re.DOTALL)
_UNCLOSED_TOOL_CALL_RE = re.compile(r"<tool_call>.*$", re.DOTALL)
_LOCATION_ROOM_RE = re.compile(r"\broom:(?:0x|\$)?([0-9A-Fa-f]+)\b", re.IGNORECASE)
_LOCATION_AREA_RE = re.compile(r"\barea:(?:0x|\$)?([0-9A-Fa-f]+)\b", re.IGNORECASE)


@dataclass(frozen=True)
class PlaytestFailureContext:
    """Normalized summary extracted from a campaign_play or lakesnes_gauntlet JSON."""

    source_kind: str
    room_int: int
    room_hex: str
    area_hex: str = ""
    run_id: str = ""
    status: str = ""
    stop_reason: str = ""
    failure_reason: str = ""
    rom_path: str = ""
    frames_run: int | None = None
    observed_room_hex: str = ""
    coords: dict[str, Any] = field(default_factory=dict)
    recent_steps: list[dict[str, Any]] = field(default_factory=list)
    findings: list[dict[str, Any]] = field(default_factory=list)
    scenario_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class AssertionCheck:
    """One named pass/fail check evaluated against a headless triage run."""

    name: str
    passed: bool
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class TriageAssertionReport:
    """Structured pass/fail verdict for a headless z3cli triage response."""

    passed: bool
    checks: list[AssertionCheck]
    model: str = ""
    exit_code: int | None = None
    end_status: str = ""
    stop_reason: str = ""
    answer_len: int = 0
    visible_answer_len: int = 0
    tool_calls_observed: list[str] = field(default_factory=list)
    write_tools_observed: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    policy_denials: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "model": self.model,
            "exit_code": self.exit_code,
            "end_status": self.end_status,
            "stop_reason": self.stop_reason,
            "answer_len": self.answer_len,
            "visible_answer_len": self.visible_answer_len,
            "tool_calls_observed": list(self.tool_calls_observed),
            "write_tools_observed": list(self.write_tools_observed),
            "errors": list(self.errors),
            "policy_denials": list(self.policy_denials),
            "checks": [check.to_dict() for check in self.checks],
        }


def parse_room_id(room_id: str | int) -> tuple[int, str]:
    """Parse a room ID (`0x59`, `$59`, `59`, `0x10B`, or int) into `(int, '0x..')`."""
    if isinstance(room_id, bool):
        raise ValueError(f"Invalid room ID: {room_id!r}")
    if isinstance(room_id, int):
        if room_id < 0 or room_id > 0x1FFF:
            raise ValueError(f"Room ID out of range: {room_id}")
        return room_id, format_room_hex(room_id)
    raw = str(room_id or "").strip()
    if not raw:
        raise ValueError("Room ID cannot be empty")
    cleaned = raw
    if cleaned.lower().startswith("0x"):
        cleaned = cleaned[2:]
    elif cleaned.startswith("$"):
        cleaned = cleaned[1:]
    if not cleaned or not re.fullmatch(r"[0-9A-Fa-f]+", cleaned):
        raise ValueError(f"Invalid room ID: {room_id!r}")
    value = int(cleaned, 16)
    if value > 0x1FFF:
        raise ValueError(f"Room ID out of range: {room_id!r}")
    return value, format_room_hex(value)


def format_room_hex(room_int: int) -> str:
    """Format a dungeon room integer as canonical uppercase `0xNN` / `0xNNN`."""
    width = max(2, len(f"{room_int:X}"))
    return f"0x{room_int:0{width}X}"


def _format_byte_hex(value: Any) -> str:
    if isinstance(value, int) and not isinstance(value, bool):
        return f"0x{value:02X}"
    return ""


def load_playtest_json(source: Path | str | dict[str, Any]) -> dict[str, Any]:
    """Load and validate a campaign_play / lakesnes_gauntlet JSON object."""
    if isinstance(source, dict):
        return source
    path = Path(source).expanduser()
    raw = path.read_text(encoding="utf-8")
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return payload


def _extract_state_room_int(state: Any) -> int | None:
    if not isinstance(state, dict):
        return None
    room = state.get("room")
    if isinstance(room, int) and not isinstance(room, bool) and 0 <= room <= 0x1FFF:
        return room
    if isinstance(room, str) and room.strip():
        try:
            return parse_room_id(room)[0]
        except ValueError:
            return None
    return None


def _extract_location_hex(location: str, pattern: re.Pattern[str]) -> str:
    match = pattern.search(str(location or ""))
    if not match:
        return ""
    try:
        return format_room_hex(int(match.group(1), 16))
    except ValueError:
        return ""


def _compact_step_record(step: dict[str, Any]) -> dict[str, Any]:
    before_state = ((step.get("before") or {}).get("state") or {}) if isinstance(step.get("before"), dict) else {}
    after_state = ((step.get("after") or {}).get("state") or {}) if isinstance(step.get("after"), dict) else {}
    state = after_state or before_state
    evidence = step.get("evidence") if isinstance(step.get("evidence"), dict) else {}
    entry: dict[str, Any] = {
        "step": step.get("step"),
        "action": str(step.get("action") or ""),
        "skill": str(step.get("skill") or ""),
        "expectation": str(step.get("expectation") or ""),
        "visible_outcome": str(step.get("visible_outcome") or ""),
    }
    if evidence.get("reason"):
        entry["reason"] = str(evidence["reason"])
    if state:
        entry["state"] = {
            k: state.get(k)
            for k in ("module", "sub", "indoors", "area", "room", "x", "y", "z")
            if k in state
        }
    return entry


def _extract_campaign_play_context(
    payload: dict[str, Any],
    room_id: str | int | None,
) -> PlaytestFailureContext:
    steps = [s for s in (payload.get("steps") or []) if isinstance(s, dict)]
    initial = payload.get("initial") if isinstance(payload.get("initial"), dict) else {}
    tail_state: dict[str, Any] = {}
    for candidate in reversed(steps):
        after = candidate.get("after")
        before = candidate.get("before")
        if isinstance(after, dict) and isinstance(after.get("state"), dict):
            tail_state = after["state"]
            break
        if isinstance(before, dict) and isinstance(before.get("state"), dict):
            tail_state = before["state"]
            break
    if not tail_state and isinstance(initial.get("state"), dict):
        tail_state = initial["state"]

    observed_int = _extract_state_room_int(tail_state)
    observed_hex = format_room_hex(observed_int) if observed_int is not None else ""
    if room_id is not None:
        room_int, room_hex = parse_room_id(room_id)
    elif observed_int is not None:
        room_int, room_hex = observed_int, observed_hex
    else:
        raise ValueError("campaign_play JSON does not contain a room ID; pass --room explicitly")

    policy_result = payload.get("policy_result") if isinstance(payload.get("policy_result"), dict) else {}
    tail_evidence = (
        steps[-1].get("evidence")
        if steps and isinstance(steps[-1].get("evidence"), dict)
        else {}
    )
    failure_reason = str(
        policy_result.get("reason")
        or payload.get("error")
        or tail_evidence.get("reason")
        or payload.get("stop_reason")
        or payload.get("status")
        or ""
    ).strip()

    rom_info = payload.get("rom") if isinstance(payload.get("rom"), dict) else {}
    area_hex = _format_byte_hex(tail_state.get("area"))
    coords = {
        k: tail_state.get(k)
        for k in ("module", "sub", "indoors", "area", "room", "x", "y", "z")
        if k in tail_state
    }
    return PlaytestFailureContext(
        source_kind="campaign_play",
        room_int=room_int,
        room_hex=room_hex,
        area_hex=area_hex,
        run_id=str(payload.get("run_id") or ""),
        status=str(payload.get("status") or ""),
        stop_reason=str(payload.get("stop_reason") or ""),
        failure_reason=failure_reason,
        rom_path=str(rom_info.get("source") or ""),
        frames_run=payload.get("frames_run") if isinstance(payload.get("frames_run"), int) else None,
        observed_room_hex=observed_hex,
        coords=coords,
        recent_steps=[_compact_step_record(step) for step in steps[-5:]],
    )


def _extract_gauntlet_context(
    payload: dict[str, Any],
    room_id: str | int | None,
    *,
    scenario_id: str = "",
) -> PlaytestFailureContext:
    if isinstance(payload.get("scenarios"), list):
        source_kind = "lakesnes_gauntlet"
        scenarios = [s for s in payload["scenarios"] if isinstance(s, dict)]
        build = payload.get("build") if isinstance(payload.get("build"), dict) else {}
        perf = payload.get("performance") if isinstance(payload.get("performance"), dict) else {}
        run_id = str(payload.get("label") or "")
        rom_path = str(build.get("rom_path") or build.get("base_rom") or "")
        frames_run = perf.get("frames_run") if isinstance(perf.get("frames_run"), int) else None
    else:
        source_kind = "gauntlet_scenario"
        scenarios = [payload]
        run_id = str(payload.get("id") or "")
        rom_path = ""
        frames_run = None

    if scenario_id:
        selected = [s for s in scenarios if str(s.get("id") or "") == scenario_id]
        if not selected:
            raise ValueError(f"Scenario {scenario_id!r} not found in gauntlet JSON")
    else:
        failing = [s for s in scenarios if s.get("passed") is False]
        selected = failing or scenarios

    collected_findings: list[dict[str, Any]] = []
    scenario_ids: list[str] = []
    summaries: list[str] = []
    inferred_room_hex = ""
    inferred_area_hex = ""
    for sc in selected:
        sc_id = str(sc.get("id") or "")
        if sc_id:
            scenario_ids.append(sc_id)
        if sc.get("summary"):
            summaries.append(f"{sc_id or 'scenario'}: {sc['summary']}")
        for finding in sc.get("findings") or []:
            if not isinstance(finding, dict):
                continue
            loc = str(finding.get("location") or "")
            if not inferred_room_hex:
                inferred_room_hex = _extract_location_hex(loc, _LOCATION_ROOM_RE)
            if not inferred_area_hex:
                inferred_area_hex = _extract_location_hex(loc, _LOCATION_AREA_RE)
            if not inferred_room_hex and isinstance(finding.get("details"), dict):
                details_room = finding["details"].get("room")
                if details_room is not None:
                    try:
                        inferred_room_hex = parse_room_id(details_room)[1]
                    except ValueError:
                        pass
            collected_findings.append({
                "scenario": str(finding.get("scenario") or sc_id),
                "code": str(finding.get("code") or ""),
                "severity": str(finding.get("severity") or ""),
                "confirmed": finding.get("confirmed"),
                "location": loc,
                "message": str(finding.get("message") or ""),
            })

    if room_id is not None:
        room_int, room_hex = parse_room_id(room_id)
    elif inferred_room_hex:
        room_int, room_hex = parse_room_id(inferred_room_hex)
    else:
        raise ValueError("lakesnes_gauntlet JSON does not contain a room ID; pass --room explicitly")

    any_failed = any(sc.get("passed") is False for sc in selected)
    status = "failed" if any_failed else "passed"
    stop_reason = (
        f"failed_scenarios({','.join(scenario_ids)})"
        if any_failed and scenario_ids
        else ("failed_scenarios" if any_failed else "passed")
    )
    failure_reason = "; ".join(summaries[:3])
    if not failure_reason and collected_findings:
        failure_reason = str(collected_findings[0].get("message") or "")

    return PlaytestFailureContext(
        source_kind=source_kind,
        room_int=room_int,
        room_hex=room_hex,
        area_hex=inferred_area_hex,
        run_id=run_id,
        status=status,
        stop_reason=stop_reason,
        failure_reason=failure_reason,
        rom_path=rom_path,
        frames_run=frames_run,
        observed_room_hex=inferred_room_hex,
        findings=collected_findings[:10],
        scenario_ids=scenario_ids,
    )


def extract_failure_context(
    source: Path | str | dict[str, Any],
    room_id: str | int | None = None,
    *,
    scenario_id: str = "",
) -> PlaytestFailureContext:
    """Extract normalized playtest stall/failure metadata from campaign_play or gauntlet JSON."""
    payload = load_playtest_json(source)
    schema = str(payload.get("schema") or "")
    tool = str(payload.get("tool") or "")
    if schema.startswith("oracle.campaign-play") or any(
        key in payload for key in ("steps", "policy_result", "initial", "decision_count")
    ):
        return _extract_campaign_play_context(payload, room_id)
    if tool == "lakesnes-qa-gauntlet" or "scenarios" in payload or (
        "id" in payload and ("findings" in payload or "passed" in payload)
    ):
        return _extract_gauntlet_context(payload, room_id, scenario_id=scenario_id)
    raise ValueError("Unrecognized playtest JSON schema: expected campaign_play or lakesnes_gauntlet payload")


def build_triage_prompt(ctx: PlaytestFailureContext) -> str:
    """Build a grounded, read-only z3ed inspection prompt for `oracle-mythic`."""
    lines = [
        f"Triage playtest stall/failure in dungeon room #room:{ctx.room_hex} ({ctx.room_hex}).",
        "",
        "Failure telemetry:",
        f"- source: {ctx.source_kind}",
        f"- target_room: {ctx.room_hex} (decimal {ctx.room_int})",
    ]
    if ctx.observed_room_hex and ctx.observed_room_hex != ctx.room_hex:
        lines.append(f"- json_observed_room: {ctx.observed_room_hex}")
    if ctx.area_hex:
        lines.append(f"- area: {ctx.area_hex}")
    if ctx.run_id:
        lines.append(f"- run_id: {ctx.run_id}")
    if ctx.status:
        lines.append(f"- status: {ctx.status}")
    if ctx.stop_reason:
        lines.append(f"- stop_reason: {ctx.stop_reason}")
    if ctx.failure_reason:
        lines.append(f"- failure_reason: {ctx.failure_reason}")
    if ctx.coords:
        coord_parts = []
        for key in ("module", "sub", "indoors", "area", "room", "x", "y", "z"):
            if key not in ctx.coords or ctx.coords[key] is None:
                continue
            val = ctx.coords[key]
            if key in ("module", "sub", "area") and isinstance(val, int):
                coord_parts.append(f"{key}=0x{val:02X}")
            elif key == "room" and isinstance(val, int):
                coord_parts.append(f"{key}={format_room_hex(val)}")
            else:
                coord_parts.append(f"{key}={val}")
        if coord_parts:
            lines.append(f"- last_ram_state: {', '.join(coord_parts)}")
    if ctx.rom_path:
        lines.append(f"- rom: {ctx.rom_path}")

    if ctx.recent_steps:
        lines.append("")
        lines.append("Recent playtest steps:")
        for step in ctx.recent_steps:
            state = step.get("state") if isinstance(step.get("state"), dict) else {}
            pos = (
                f"x={state.get('x')}, y={state.get('y')}"
                if "x" in state and "y" in state
                else ""
            )
            parts = [
                f"step {step.get('step')}",
                f"action={step.get('action') or '?'}",
            ]
            if step.get("skill"):
                parts.append(f"skill={step['skill']}")
            if pos:
                parts.append(pos)
            if step.get("reason"):
                parts.append(f"reason={step['reason']}")
            elif step.get("visible_outcome"):
                parts.append(f"outcome={step['visible_outcome']}")
            lines.append(f"- {'; '.join(parts)}")

    if ctx.findings:
        lines.append("")
        lines.append("Gauntlet findings:")
        for finding in ctx.findings:
            loc = f" @ {finding['location']}" if finding.get("location") else ""
            lines.append(
                f"- [{finding.get('severity') or 'info'}] {finding.get('code') or 'finding'}{loc}: "
                f"{finding.get('message') or ''}"
            )

    lines.extend([
        "",
        "Grounded read-only inspection instructions:",
        f"1. Inspect room {ctx.room_hex} using ONLY read-only tools/commands (do not mutate ROMs, SRAM, or workspace files; never run `--write`, `rom_write`, `hex_write`, `dungeon_set_*`, `workspace_write`, or `edit_file`).",
        f"2. Ground the room geometry, exits/doors, sprites, and objects for {ctx.room_hex} via read-only `z3ed` / Oracle inspection (e.g. `dungeon-describe-room --room={ctx.room_hex}`, `dungeon-list-sprites --room={ctx.room_hex}`, `dungeon-list-objects --room={ctx.room_hex}`, `dungeon-room-header --room={ctx.room_hex}`, `dungeon-list-chests --room={ctx.room_hex}`, plus `label_lookup`/`grep_disasm`/`workspace_read` if code references are involved).",
        "3. Report concrete evidence observed from tool outputs and preloaded room context; if any tool/ROM/socket is unavailable, state explicitly what evidence is missing rather than guessing.",
        f"4. Return a non-empty plain-text final answer referencing room {ctx.room_hex} with these exact section headers:",
        "   VERDICT: <root cause or blocker>",
        "   EVIDENCE: <exact observed room header/doors/sprites/objects/RAM or ASM symbols>",
        "   MISSING_EVIDENCE: <none or what could not be inspected>",
        "   NEXT_CHECKS: <read-only verification or test step>",
    ])
    return "\n".join(lines)


def build_headless_command(
    ctx: PlaytestFailureContext,
    *,
    model: str = DEFAULT_TRIAGE_MODEL,
    workspace: Path | str | None = None,
    rom_path: Path | str | None = None,
    tool_policy: str = "allow",
    z3cli_bin: str = "z3cli",
) -> list[str]:
    """Build a ready-to-execute `z3cli --headless --model oracle-mythic` argv list."""
    prompt = build_triage_prompt(ctx)
    cmd = [
        z3cli_bin,
        "--headless",
        "--model",
        model,
        "--tool-policy",
        tool_policy,
    ]
    resolved_rom = str(rom_path) if rom_path else ctx.rom_path
    if resolved_rom:
        cmd.extend(["--rom", resolved_rom])
    if workspace:
        cmd.extend(["--workspace", str(workspace)])
    cmd.extend(["--prompt", prompt])
    return cmd


def _strip_visible_answer(text: str) -> str:
    cleaned = _THINK_BLOCK_RE.sub("", str(text or ""))
    cleaned = _UNCLOSED_THINK_RE.sub("", cleaned)
    cleaned = _TOOL_CALL_RE.sub("", cleaned)
    cleaned = _UNCLOSED_TOOL_CALL_RE.sub("", cleaned)
    return cleaned.strip()


def _parse_tool_args(raw_args: Any) -> dict[str, Any]:
    if isinstance(raw_args, dict):
        return raw_args
    if isinstance(raw_args, str) and raw_args.strip():
        try:
            parsed = json.loads(raw_args)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def parse_headless_jsonl(raw_output: str) -> dict[str, Any]:
    """Parse JSON-RPC notification lines emitted by `z3cli --headless`."""
    tool_calls: list[dict[str, Any]] = []
    tool_results: list[dict[str, Any]] = []
    errors: list[str] = []
    text_deltas: list[str] = []
    assistant_messages: list[str] = []
    done_params: dict[str, Any] = {}
    headless_result: dict[str, Any] = {}

    for line_no, raw_line in enumerate(raw_output.splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            record = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSONL at line {line_no}: {exc}") from exc
        if not isinstance(record, dict):
            continue
        method = str(record.get("method") or "")
        params = record.get("params") if isinstance(record.get("params"), dict) else {}
        if method == "text":
            text_deltas.append(str(params.get("delta") or ""))
        elif method == "message" and params.get("role") == "assistant":
            content = str(params.get("content") or "")
            if content:
                assistant_messages.append(content)
        elif method == "tool_call":
            tool_calls.append({
                "name": str(params.get("name") or ""),
                "server": str(params.get("server") or ""),
                "arguments": str(params.get("arguments") or ""),
            })
        elif method == "tool_result":
            tool_results.append({
                "name": str(params.get("name") or ""),
                "server": str(params.get("server") or ""),
                "result": str(params.get("result") or ""),
            })
        elif method == "error":
            errors.append(str(params.get("message") or ""))
        elif method == "done":
            done_params = dict(params)
        elif method == "headless/result":
            headless_result = dict(params)

    return {
        "tool_calls": tool_calls,
        "tool_results": tool_results,
        "errors": errors,
        "text_deltas": text_deltas,
        "assistant_messages": assistant_messages,
        "done": done_params,
        "headless_result": headless_result,
    }


def _answer_mentions_room(text: str, room_int: int, room_hex: str) -> bool:
    plain_hex = f"{room_int:X}"
    patterns = (
        re.escape(room_hex),
        rf"\${re.escape(plain_hex)}\b",
        rf"\b0x0*{re.escape(plain_hex)}\b",
        rf"\broom\s*(?:#|:)?\s*0*x?{re.escape(plain_hex)}\b",
    )
    return any(re.search(pat, text, re.IGNORECASE) for pat in patterns)


def evaluate_headless_output(
    output: str | dict[str, Any],
    *,
    room_id: str | int | None = None,
    require_tools: bool = True,
    require_room_mention: bool = True,
    min_answer_chars: int = DEFAULT_MIN_ANSWER_CHARS,
    required_sections: Sequence[str] = ("VERDICT:", "EVIDENCE:"),
) -> TriageAssertionReport:
    """Validate a `z3cli --headless` output against strict anti-false-pass assertions."""
    if isinstance(output, str):
        parsed = parse_headless_jsonl(output)
    elif isinstance(output, dict):
        if "headless_result" in output or "done" in output:
            parsed = output
        else:
            parsed = {
                "tool_calls": list(output.get("tool_calls") or []),
                "tool_results": list(output.get("tool_results") or []),
                "errors": list(output.get("errors") or []),
                "text_deltas": [],
                "assistant_messages": [],
                "done": output.get("done") if isinstance(output.get("done"), dict) else {},
                "headless_result": output,
            }
    else:
        raise TypeError("output must be a JSONL string or parsed dictionary")

    headless_result = parsed.get("headless_result") if isinstance(parsed.get("headless_result"), dict) else {}
    done = parsed.get("done") if isinstance(parsed.get("done"), dict) else {}
    tool_calls = [tc for tc in (parsed.get("tool_calls") or []) if isinstance(tc, dict)]
    errors = [
        str(err)
        for err in (headless_result.get("errors") or parsed.get("errors") or [])
        if str(err).strip()
    ]
    policy_denials = [
        str(d)
        for d in (headless_result.get("policy_denials") or [])
        if str(d).strip()
    ]

    raw_exit_code = headless_result.get("exit_code")
    exit_code = int(raw_exit_code) if isinstance(raw_exit_code, int) and not isinstance(raw_exit_code, bool) else None
    end_status = str(headless_result.get("end_status") or done.get("end_status") or "").strip()
    stop_reason = str(done.get("stop_reason") or headless_result.get("stop_reason") or "").strip()
    model = str(headless_result.get("model") or "").strip()

    answer = str(headless_result.get("answer") or "").strip()
    if not answer:
        messages = [str(m) for m in (parsed.get("assistant_messages") or []) if str(m).strip()]
        if messages:
            answer = "\n\n".join(messages)
        else:
            answer = "".join(str(d) for d in (parsed.get("text_deltas") or []))
    visible_answer = _strip_visible_answer(answer)

    rounds = done.get("rounds") if isinstance(done.get("rounds"), list) else []
    tool_names = [str(tc.get("name") or "") for tc in tool_calls if str(tc.get("name") or "")]
    if not tool_names and rounds:
        for rnd in rounds:
            if isinstance(rnd, dict):
                for name in rnd.get("tool_calls") or []:
                    if str(name or "").strip():
                        tool_names.append(str(name).strip())

    write_tools: list[str] = []
    for tc in tool_calls:
        name = str(tc.get("name") or "")
        args = _parse_tool_args(tc.get("arguments"))
        if name and _is_mutating_tool(name, args):
            write_tools.append(name)
    if not write_tools and tool_names:
        for name in tool_names:
            if _is_mutating_tool(name, {}):
                write_tools.append(name)

    checks: list[AssertionCheck] = []

    has_terminal = bool(headless_result or done)
    checks.append(AssertionCheck(
        name="terminal_event_present",
        passed=has_terminal,
        detail="headless/result or done notification observed" if has_terminal else "missing headless/result and done notification",
    ))

    exit_ok = exit_code is None or exit_code == 0
    checks.append(AssertionCheck(
        name="exit_code_zero",
        passed=exit_ok,
        detail=f"exit_code={exit_code}" if exit_code is not None else "exit_code omitted",
    ))

    status_ok = end_status == "success" and not errors and not policy_denials
    checks.append(AssertionCheck(
        name="end_status_success",
        passed=status_ok,
        detail=f"end_status={end_status!r}, errors={len(errors)}, policy_denials={len(policy_denials)}",
    ))

    clean_stop = stop_reason not in NON_CLEAN_STOP_REASONS and (not stop_reason or stop_reason == "complete")
    checks.append(AssertionCheck(
        name="clean_stop_reason",
        passed=clean_stop,
        detail=f"stop_reason={stop_reason or 'complete'!r}",
    ))

    last_round_visible_ok = True
    last_round_visible_detail = "no rounds telemetry"
    if rounds and isinstance(rounds[-1], dict) and "visible_chars" in rounds[-1]:
        vis_chars = int(rounds[-1].get("visible_chars") or 0)
        last_round_visible_ok = vis_chars > 0
        last_round_visible_detail = f"final_round_visible_chars={vis_chars}"
    checks.append(AssertionCheck(
        name="final_round_visible_chars_nonzero",
        passed=last_round_visible_ok,
        detail=last_round_visible_detail,
    ))

    non_empty_ok = len(visible_answer) >= max(1, min_answer_chars)
    checks.append(AssertionCheck(
        name="non_empty_visible_answer",
        passed=non_empty_ok,
        detail=f"visible_len={len(visible_answer)} (raw_len={len(answer)}, min={max(1, min_answer_chars)})",
    ))

    no_leaked_tool_syntax = "<tool_call>" not in answer
    checks.append(AssertionCheck(
        name="no_unexecuted_tool_syntax",
        passed=no_leaked_tool_syntax,
        detail="clean prose answer" if no_leaked_tool_syntax else "final answer contains raw <tool_call> markup",
    ))

    readonly_ok = len(write_tools) == 0
    checks.append(AssertionCheck(
        name="readonly_tools_only",
        passed=readonly_ok,
        detail="no write/mutating tools called" if readonly_ok else f"mutating tools called: {write_tools}",
    ))

    if require_tools:
        tools_ok = len(tool_names) > 0
        checks.append(AssertionCheck(
            name="readonly_tool_evidence_called",
            passed=tools_ok,
            detail=f"tool_calls={tool_names}" if tools_ok else "no read-only inspection tool was called",
        ))

    if room_id is not None:
        room_int, room_hex = parse_room_id(room_id)
        if require_room_mention:
            mentioned = _answer_mentions_room(visible_answer, room_int, room_hex)
            checks.append(AssertionCheck(
                name="target_room_grounded_in_answer",
                passed=mentioned,
                detail=f"room {room_hex} cited in answer" if mentioned else f"answer did not cite target room {room_hex}",
            ))

    if required_sections:
        missing = [sec for sec in required_sections if sec.lower() not in visible_answer.lower()]
        checks.append(AssertionCheck(
            name="required_triage_sections",
            passed=not missing,
            detail="all required triage sections present" if not missing else f"missing sections: {missing}",
        ))

    passed = all(c.passed for c in checks)
    return TriageAssertionReport(
        passed=passed,
        checks=checks,
        model=model,
        exit_code=exit_code,
        end_status=end_status,
        stop_reason=stop_reason,
        answer_len=len(answer),
        visible_answer_len=len(visible_answer),
        tool_calls_observed=tool_names,
        write_tools_observed=write_tools,
        errors=errors,
        policy_denials=policy_denials,
    )


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="playtest-triage",
        description="Build grounded read-only z3ed triage prompts from campaign_play/lakesnes_gauntlet failure JSON and check headless oracle-mythic output.",
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    def add_source_args(p: argparse.ArgumentParser) -> None:
        p.add_argument("--input", "-i", type=Path, required=True, help="Path to campaign_play run.json or lakesnes_gauntlet gauntlet_report.json")
        p.add_argument("--room", "-r", default=None, help="Dungeon room ID (e.g. 0x59, $59, 0x10B); inferred from JSON if omitted")
        p.add_argument("--scenario", default="", help="Optional scenario ID filter for lakesnes_gauntlet reports")

    build_p = sub.add_parser("build", help="Generate grounded triage prompt and ready-to-run headless command")
    add_source_args(build_p)
    build_p.add_argument("--model", default=DEFAULT_TRIAGE_MODEL)
    build_p.add_argument("--workspace", type=Path, default=None)
    build_p.add_argument("--rom", type=Path, default=None)
    build_p.add_argument("--format", choices=("json", "prompt", "command"), default="json")

    check_p = sub.add_parser("check", help="Evaluate z3cli --headless JSONL output against anti-false-pass assertions")
    check_p.add_argument("--response", required=True, help="Path to headless JSONL file, or '-' for stdin")
    check_p.add_argument("--room", "-r", default=None, help="Optional target room ID (e.g. 0x59)")
    check_p.add_argument("--input", "-i", type=Path, default=None, help="Optional failure JSON to infer room ID")
    check_p.add_argument("--scenario", default="")
    check_p.add_argument("--no-require-tools", action="store_true", help="Allow answers without tool_call events")
    check_p.add_argument("--min-answer-chars", type=int, default=DEFAULT_MIN_ANSWER_CHARS)
    check_p.add_argument("--format", choices=("json", "text"), default="json")

    run_p = sub.add_parser("run", help="Invoke `z3cli --headless --model oracle-mythic` and enforce pass/fail assertions")
    add_source_args(run_p)
    run_p.add_argument("--model", default=DEFAULT_TRIAGE_MODEL)
    run_p.add_argument("--workspace", type=Path, default=None)
    run_p.add_argument("--rom", type=Path, default=None)
    run_p.add_argument("--z3cli-bin", default="z3cli")
    run_p.add_argument("--timeout", type=float, default=180.0)
    run_p.add_argument("--no-require-tools", action="store_true")
    run_p.add_argument("--min-answer-chars", type=int, default=DEFAULT_MIN_ANSWER_CHARS)
    run_p.add_argument("--format", choices=("json", "text"), default="json")

    return parser


def main(
    argv: list[str] | None = None,
    *,
    stdin: IO[str] = sys.stdin,
    stdout: IO[str] = sys.stdout,
    stderr: IO[str] = sys.stderr,
) -> int:
    parser = _build_arg_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2

    try:
        if args.subcommand == "build":
            ctx = extract_failure_context(args.input, args.room, scenario_id=args.scenario)
            prompt = build_triage_prompt(ctx)
            cmd = build_headless_command(
                ctx,
                model=args.model,
                workspace=args.workspace,
                rom_path=args.rom,
            )
            if args.format == "prompt":
                stdout.write(prompt + "\n")
            elif args.format == "command":
                stdout.write(json.dumps(cmd, ensure_ascii=False) + "\n")
            else:
                stdout.write(json.dumps({
                    "context": ctx.to_dict(),
                    "prompt": prompt,
                    "headless_command": cmd,
                }, indent=2, ensure_ascii=False) + "\n")
            return 0

        if args.subcommand == "check":
            room_arg = args.room
            if room_arg is None and args.input is not None:
                room_arg = extract_failure_context(
                    args.input, None, scenario_id=args.scenario,
                ).room_hex
            raw = stdin.read() if args.response == "-" else Path(args.response).read_text(encoding="utf-8")
            report = evaluate_headless_output(
                raw,
                room_id=room_arg,
                require_tools=not args.no_require_tools,
                min_answer_chars=args.min_answer_chars,
            )
            if args.format == "text":
                tag = "PASS" if report.passed else "FAIL"
                lines = [
                    f"[{tag}] model={report.model or '?'} exit={report.exit_code} "
                    f"end_status={report.end_status!r} stop_reason={report.stop_reason or 'complete'!r} "
                    f"visible_len={report.visible_answer_len}",
                ]
                for check in report.checks:
                    mark = "ok" if check.passed else "FAIL"
                    lines.append(f"  - [{mark}] {check.name}: {check.detail}")
                stdout.write("\n".join(lines) + "\n")
            else:
                stdout.write(json.dumps(report.to_dict(), indent=2, ensure_ascii=False) + "\n")
            return 0 if report.passed else 1

        if args.subcommand == "run":
            ctx = extract_failure_context(args.input, args.room, scenario_id=args.scenario)
            cmd = build_headless_command(
                ctx,
                model=args.model,
                workspace=args.workspace,
                rom_path=args.rom,
                z3cli_bin=args.z3cli_bin,
            )
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=args.timeout,
                check=False,
            )
            report = evaluate_headless_output(
                proc.stdout,
                room_id=ctx.room_hex,
                require_tools=not args.no_require_tools,
                min_answer_chars=args.min_answer_chars,
            )
            payload = {
                "context": ctx.to_dict(),
                "headless_command": cmd,
                "subprocess_returncode": proc.returncode,
                "stderr": proc.stderr.strip(),
                "report": report.to_dict(),
            }
            if args.format == "text":
                tag = "PASS" if report.passed else "FAIL"
                stdout.write(
                    f"[{tag}] room={ctx.room_hex} rc={proc.returncode} "
                    f"visible_len={report.visible_answer_len} stop={report.stop_reason or 'complete'}\n"
                )
            else:
                stdout.write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
            return 0 if (proc.returncode == 0 and report.passed) else 1
    except Exception as exc:
        stderr.write(f"playtest-triage error: {exc}\n")
        return 2

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
