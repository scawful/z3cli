# Handoff: first real Oracle lane on MM through z3cli (2026-12-08)

Follows `docs/HANDOFF_Z3CLI_Z3STUDIO_MM_20261208.md`. Branch `feat/z3studio-macos-harness`, still uncommitted.

## Lane run
- Lane `wardrobe-cut-audit` (commit 73653c041), Somaria-27B v2.7 Q6_K on MM `100.104.53.21:11435`, headless:
  `PYTHONPATH=src venv/bin/python -m app --headless --output jsonl --permission-mode auto-read --tool-policy deny --backend llamacpp --llamacpp-node somaria-mm --model somaria-27b-v2p7 --workspace ~/src/hobby/oracle-of-secrets --prompt - < prompt.txt`
- 6 runs. Run 1: every read denied (harness). Run 2: accurate clean-file audit, honest "could not grep". Run 3: found all 3 real stale refs (one Claude had missed). Runs 4-5: llama.cpp 400 context overflow (67k/71k > 65,536). Run 6: no overflow, found the `$FE` claim only.
- Model quality: citations spot-checked correct; honest about gaps. Variance between runs is high; one run is not a complete audit.
- Verified result recorded on the lane (`needs_review`) in `~/.local/share/z3cli/task_lanes.json`.

## Harness changes (all tested; full suite 916 passed)
1. `app/headless.py`: `--permission-mode` (auto-read/plan/...); `auto-read + --tool-policy deny` = read-only audit turn.
2. `workspace_search` (read-only `git grep`, argv not shell, plain `A|B` = any of) in `protocol/workspace_context_bridge.py`, schema in new `core/workspace_tools.py`, routed by `core/tool_adapters/oracle.py`, added to Somaria core_tools.
3. Safety: `OracleAdapter.WRITE_TOOLS = {"workspace_shell"}`. Before, the adapter path classed shell as a read, so auto-read/plan would auto-run it.
4. `workspace_shell` runs in its own process group; timeout kills the group (no orphaned pytest/builds).
5. `workspace_read` `query` treats `A|B` as any of (was a false "0 matches").
6. `core/task_lanes.py`: missing HANDOFF.md falls back to sibling REPORT.md/README.md; unresolvable path is named in the prompt instead of dropped.
7. `core/engine.py`: in-turn context guard. It elides the oldest tool results of the current turn (newest 4 kept), then forces a tools-off answer (`stop_reason=context_full`). It is calibrated by real `prompt_tokens`/estimate: Oracle ASM/JSON is ~2.6 chars/token, not 3.7. Unit-tested; not yet seen firing live.
8. `app/turn_runner.py`: no `Evidence:` prefix when the answer already cites file:line (it quoted an empty search above a 3-finding answer).
9. Stale tests fixed: `test_headless` max_tokens 2048 (registered model options), `test_mcp_capability_split`, `test_oracle_adapter` (handoff's own shell addition had broken them).

## Open
- Oracle side (not edited): 3 stale wardrobe refs plus `check_allocation_ownership.py` checks anchors only for `$7F5xxx` WRAM (10 stale non-$7F5 anchors). Details are in the lane handoff.
- `rom_read` requires a live Mesen2 socket, so static ROM bytes are unreachable in headless audits.
- Subagent `qwen3-local-8b` returned raw `<tool_call>` text (no native tool use) and should not be offered to spawn_subagent as-is.
- Model proposed a raw `asar` build to `/tmp` instead of `build_rom.sh`; system prompt should name the real build/verify commands.
- `test_shell_session` flaked once under full-suite load (passes alone).
- MM `D:\src\hobby\z3cli` not synced with these changes.
