"""Unit tests for playtest triage helper, command catalog notes, and headless anti-false-pass checks."""

from __future__ import annotations

import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.command_catalog import build_repl_help_text
from app.ipc_schema import make_notification
from app.launcher import is_backend_only_invocation
from app.playtest_triage import (
    DEFAULT_TRIAGE_MODEL,
    build_headless_command,
    build_triage_prompt,
    evaluate_headless_output,
    extract_failure_context,
    main,
    parse_room_id,
)


def _jsonl_lines(items: list[tuple[str, dict]]) -> str:
    return "\n".join(json.dumps(make_notification(method, params)) for method, params in items) + "\n"


def _sample_campaign_play_stall() -> dict:
    return {
        "schema": "oracle.campaign-play.v1",
        "run_id": "20261127T080000Z",
        "status": "complete",
        "stop_reason": "navigation_blocked",
        "rom": {"source": "/tmp/oos168x.sfc", "bytes": 4194304, "sha256": "abc"},
        "frames_run": 840,
        "decision_count": 12,
        "policy_result": {
            "status": "blocked",
            "reason": "stuck at north shutter door in Glacia foyer",
        },
        "initial": {
            "state": {"module": 7, "sub": 0, "indoors": 1, "area": 0x29, "room": 0x59, "x": 128, "y": 192, "z": 0},
        },
        "steps": [
            {
                "step": 12,
                "action": "up",
                "skill": "walk",
                "expectation": "enter doorway",
                "visible_outcome": "No visible pixels changed between the sampled screenshots.",
                "evidence": {"reason": "door remained closed after 24 frames"},
                "before": {"state": {"module": 7, "sub": 0, "indoors": 1, "area": 0x29, "room": 0x59, "x": 128, "y": 96, "z": 0}},
                "after": {"state": {"module": 7, "sub": 0, "indoors": 1, "area": 0x29, "room": 0x59, "x": 128, "y": 96, "z": 0}},
            }
        ],
    }


def _sample_gauntlet_report() -> dict:
    return {
        "tool": "lakesnes-qa-gauntlet",
        "label": "d5-smoke",
        "build": {"mode": "rom", "rom_path": "/tmp/oos168x.sfc", "rom_sha256": "def"},
        "performance": {"frames_run": 600, "effective_fps": 1200.0},
        "total_scenarios": 2,
        "passed": 1,
        "failed": 1,
        "scenarios": [
            {
                "id": "kalyxo_boot",
                "passed": True,
                "summary": "ok",
                "findings": [],
            },
            {
                "id": "glacia_foyer_doorway",
                "passed": False,
                "summary": "Forced blank / missing door sprite in room 0x010B",
                "findings": [
                    {
                        "scenario": "glacia_foyer_doorway",
                        "code": "doorway_forced_blank",
                        "severity": "critical",
                        "confirmed": True,
                        "location": "area:0x29/room:0x010B",
                        "message": "12 leading black scanlines after room transition",
                    }
                ],
            },
        ],
    }


class CommandCatalogAndLauncherTests(unittest.TestCase):
    def test_command_catalog_describes_somaria_27b_q6k_for_oracle_mythic(self) -> None:
        help_text = build_repl_help_text()
        self.assertIn("oracle-mythic", help_text)
        self.assertIn("Somaria-27B Q6_K", help_text)
        self.assertNotIn("27B switchhook", help_text)

    def test_launcher_routes_playtest_triage_to_backend(self) -> None:
        self.assertTrue(is_backend_only_invocation(["playtest-triage", "build", "--input", "run.json"]))


class PlaytestTriagePromptTests(unittest.TestCase):
    def test_parse_room_id_formats(self) -> None:
        self.assertEqual(parse_room_id("0x59"), (0x59, "0x59"))
        self.assertEqual(parse_room_id("$59"), (0x59, "0x59"))
        self.assertEqual(parse_room_id("59"), (0x59, "0x59"))
        self.assertEqual(parse_room_id("0x010b"), (0x10B, "0x10B"))
        self.assertEqual(parse_room_id(0x45), (0x45, "0x45"))
        with self.assertRaises(ValueError):
            parse_room_id("")
        with self.assertRaises(ValueError):
            parse_room_id("xyz")

    def test_campaign_play_extraction_and_prompt(self) -> None:
        ctx = extract_failure_context(_sample_campaign_play_stall(), room_id="0x59")
        self.assertEqual(ctx.source_kind, "campaign_play")
        self.assertEqual(ctx.room_hex, "0x59")
        self.assertEqual(ctx.area_hex, "0x29")
        self.assertEqual(ctx.stop_reason, "navigation_blocked")
        self.assertIn("Glacia foyer", ctx.failure_reason)

        prompt = build_triage_prompt(ctx)
        self.assertIn("#room:0x59", prompt)
        self.assertIn("dungeon-describe-room --room=0x59", prompt)
        self.assertIn("dungeon-list-sprites --room=0x59", prompt)
        self.assertIn("dungeon-list-objects --room=0x59", prompt)
        self.assertIn("ONLY read-only tools", prompt)
        self.assertIn("VERDICT:", prompt)

        cmd = build_headless_command(ctx)
        self.assertEqual(cmd[:6], ["z3cli", "--headless", "--model", DEFAULT_TRIAGE_MODEL, "--tool-policy", "allow"])
        self.assertIn("--rom", cmd)
        self.assertIn("/tmp/oos168x.sfc", cmd)
        self.assertEqual(cmd[-2], "--prompt")

    def test_lakesnes_gauntlet_infers_room_and_findings(self) -> None:
        ctx = extract_failure_context(_sample_gauntlet_report())
        self.assertEqual(ctx.source_kind, "lakesnes_gauntlet")
        self.assertEqual(ctx.room_hex, "0x10B")
        self.assertEqual(ctx.area_hex, "0x29")
        self.assertEqual(ctx.scenario_ids, ["glacia_foyer_doorway"])
        self.assertEqual(ctx.findings[0]["code"], "doorway_forced_blank")

        prompt = build_triage_prompt(ctx)
        self.assertIn("#room:0x10B", prompt)
        self.assertIn("doorway_forced_blank", prompt)


class PlaytestTriageAssertionTests(unittest.TestCase):
    def test_rejects_false_pass_when_headless_exits_zero_with_empty_answer(self) -> None:
        jsonl = _jsonl_lines([
            ("done", {"end_status": "success", "stop_reason": "empty", "rounds": [{"round": 1, "kind": "answer", "visible_chars": 0}]}),
            ("headless/result", {
                "exit_code": 0,
                "end_status": "success",
                "model": "oracle-mythic",
                "answer": "",
                "errors": [],
                "policy_denials": [],
            }),
        ])
        report = evaluate_headless_output(jsonl, room_id="0x59")
        self.assertFalse(report.passed)
        self.assertEqual(report.answer_len, 0)
        failed = {c.name for c in report.checks if not c.passed}
        self.assertIn("clean_stop_reason", failed)
        self.assertIn("final_round_visible_chars_nonzero", failed)
        self.assertIn("non_empty_visible_answer", failed)
        self.assertIn("readonly_tool_evidence_called", failed)

    def test_rejects_think_only_or_tool_call_only_answer(self) -> None:
        for bad_answer in (
            "   \n\t ",
            "<think>Let me think about room 0x59</think>",
            '<tool_call>{"name":"dungeon_describe_room","arguments":{"room":"0x59"}}</tool_call>',
        ):
            jsonl = _jsonl_lines([
                ("tool_call", {"name": "dungeon_describe_room", "server": "z3ed", "arguments": '{"room":"0x59"}'}),
                ("done", {"end_status": "success"}),
                ("headless/result", {
                    "exit_code": 0,
                    "end_status": "success",
                    "model": "oracle-mythic",
                    "answer": bad_answer,
                    "errors": [],
                    "policy_denials": [],
                }),
            ])
            report = evaluate_headless_output(jsonl, room_id="0x59")
            self.assertFalse(report.passed, bad_answer)
            self.assertEqual(report.visible_answer_len, 0)

    def test_rejects_mutating_tool_call(self) -> None:
        jsonl = _jsonl_lines([
            ("tool_call", {"name": "dungeon_set_room_property", "server": "z3ed", "arguments": '{"room":"0x59"}'}),
            ("done", {"end_status": "success"}),
            ("headless/result", {
                "exit_code": 0,
                "end_status": "success",
                "model": "oracle-mythic",
                "answer": "VERDICT: Fixed room 0x59.\nEVIDENCE: Updated room 0x59 properties.",
                "errors": [],
                "policy_denials": [],
            }),
        ])
        report = evaluate_headless_output(jsonl, room_id="0x59")
        self.assertFalse(report.passed)
        self.assertEqual(report.write_tools_observed, ["dungeon_set_room_property"])
        failed = {c.name for c in report.checks if not c.passed}
        self.assertIn("readonly_tools_only", failed)

    def test_passes_grounded_readonly_triage_output(self) -> None:
        answer = (
            "VERDICT: Room 0x59 north shutter requires sprite clear bit.\n"
            "EVIDENCE: dungeon_describe_room(room=0x59) reports north shutter door type 0x18 and 2 Ice Keese sprites.\n"
            "MISSING_EVIDENCE: none\n"
            "NEXT_CHECKS: Verify room clear condition in room 0x59."
        )
        jsonl = _jsonl_lines([
            ("tool_call", {"name": "dungeon_describe_room", "server": "z3ed", "arguments": '{"room":"0x59"}'}),
            ("tool_result", {"name": "dungeon_describe_room", "server": "z3ed", "result": '{"room":"0x59"}'}),
            ("text", {"delta": answer}),
            ("message", {"role": "assistant", "content": answer, "model": "oracle-mythic"}),
            ("done", {"end_status": "success", "rounds": [{"round": 1, "kind": "tool", "visible_chars": 0}, {"round": 2, "kind": "answer", "visible_chars": len(answer)}]}),
            ("headless/result", {
                "exit_code": 0,
                "end_status": "success",
                "model": "oracle-mythic",
                "answer": answer,
                "errors": [],
                "policy_denials": [],
            }),
        ])
        report = evaluate_headless_output(jsonl, room_id="0x59")
        self.assertTrue(report.passed, report.to_dict())
        self.assertEqual(report.tool_calls_observed, ["dungeon_describe_room"])
        self.assertEqual(report.write_tools_observed, [])


class PlaytestTriageCliTests(unittest.TestCase):
    def test_cli_build_and_check_subcommands(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            failure_json = tmp_dir / "run.json"
            failure_json.write_text(json.dumps(_sample_campaign_play_stall()), encoding="utf-8")

            build_out, build_err = io.StringIO(), io.StringIO()
            rc_build = main(
                ["build", "--input", str(failure_json), "--room", "0x59"],
                stdout=build_out,
                stderr=build_err,
            )
            self.assertEqual(rc_build, 0, build_err.getvalue())
            built = json.loads(build_out.getvalue())
            self.assertEqual(built["context"]["room_hex"], "0x59")
            self.assertEqual(built["headless_command"][:4], ["z3cli", "--headless", "--model", "oracle-mythic"])

            empty_jsonl = tmp_dir / "empty.jsonl"
            empty_jsonl.write_text(_jsonl_lines([
                ("done", {"end_status": "success", "stop_reason": "empty"}),
                ("headless/result", {"exit_code": 0, "end_status": "success", "model": "oracle-mythic", "answer": "", "errors": []}),
            ]), encoding="utf-8")
            fail_out, fail_err = io.StringIO(), io.StringIO()
            rc_fail = main(
                ["check", "--input", str(failure_json), "--response", str(empty_jsonl)],
                stdout=fail_out,
                stderr=fail_err,
            )
            self.assertEqual(rc_fail, 1)
            self.assertFalse(json.loads(fail_out.getvalue())["passed"])

    def test_cli_run_invokes_headless_and_enforces_assertions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            failure_json = Path(tmp) / "gauntlet.json"
            failure_json.write_text(json.dumps(_sample_gauntlet_report()), encoding="utf-8")
            good_answer = (
                "VERDICT: Room 0x10B header enables BG2 blackout on entry.\n"
                "EVIDENCE: dungeon_room_header(room=0x10B) shows blockset 0x09."
            )
            good_jsonl = _jsonl_lines([
                ("tool_call", {"name": "dungeon_room_header", "server": "z3ed", "arguments": '{"room":"0x10B"}'}),
                ("done", {"end_status": "success"}),
                ("headless/result", {
                    "exit_code": 0,
                    "end_status": "success",
                    "model": "oracle-mythic",
                    "answer": good_answer,
                    "errors": [],
                    "policy_denials": [],
                }),
            ])
            fake_proc = subprocess.CompletedProcess(args=[], returncode=0, stdout=good_jsonl, stderr="")
            out, err = io.StringIO(), io.StringIO()
            with patch("app.playtest_triage.subprocess.run", return_value=fake_proc) as run_mock:
                rc = main(["run", "--input", str(failure_json)], stdout=out, stderr=err)
            self.assertEqual(rc, 0, err.getvalue())
            invoked_cmd = run_mock.call_args.args[0]
            self.assertEqual(invoked_cmd[:4], ["z3cli", "--headless", "--model", "oracle-mythic"])
            payload = json.loads(out.getvalue())
            self.assertTrue(payload["report"]["passed"])


if __name__ == "__main__":
    unittest.main()
