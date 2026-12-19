from __future__ import annotations

import unittest

from app.turn_runner import _ensure_tool_evidence_anchor


class EvidenceAnchorTests(unittest.TestCase):
    def test_ungrounded_answer_gets_last_tool_anchor(self) -> None:
        out = _ensure_tool_evidence_anchor("The room has 3 sprites.", [("inspect_room", "Room 0x45\n...")])
        self.assertTrue(out.startswith("Evidence: `inspect_room` -> Room 0x45"))

    def test_answer_citing_file_lines_is_left_alone(self) -> None:
        results = [("workspace_search", "workspace_search text 'X': 0 matches in tracked or unignored files.")]
        for answer in (
            "Stale label at `Config/allocation_ownership.json:4995`.",
            "Comment in `Sprites/Bosses/d8_boss_bankfe.asm` (line 3) is stale.",
            "`Data/debug/save_fields.json` (lines 653-664) lists 9 outfits.",
        ):
            self.assertEqual(_ensure_tool_evidence_anchor(answer, results), answer)


if __name__ == "__main__":
    unittest.main()
