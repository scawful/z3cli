# Handoff: z3cli, Z3Studio, z3studio-web & MECHANICA (MM) Setup (2026-12-08)

## State
- **Repo / Branch:** `/Users/scawful/src/hobby/z3cli` on `feat/z3studio-macos-harness` (base commit `59e74d4`, **uncommitted working tree** with 18 modified files + 5 new files/dirs).
- **Installed macOS App:** `/Users/scawful/Applications/Z3Studio.app` (`arm64` Release build, bundle ID `com.scawful.Z3Studio`, old bundles archived under `/Users/scawful/Archives/agent-trash/`).
- **Mac Launch Surfaces (verified):**
  - Barista SketchyBar: **Triforce → Tools → `Z3Studio`** (`oracle.triforce.tools.z3studio`).
  - Barista Dock (`~/.config/barista/dock.json`, backup at `~/.config/barista/rollback/dock.json.before-z3studio-20261208`): pinned under **Oracle of Secrets** and **AI Agents**.
  - Z3Studio Profiles (`~/Library/Application Support/Z3Studio/harness_profiles.json`, backup `.bak-20261208`): `z3cli · Somaria-27B v2.7 (MM)` and `Raw llama.cpp · Somaria-27B v2.7 (MM)` wired to `http://100.104.53.21:11435/v1`.
- **MECHANICA (`medical-mechanica`, `100.104.53.21`, Windows 11, Ryzen 9 9950X3D + RTX 5090 32 GB):**
  - **Inference server (verified live):** `llama-server.exe` (`llama.cpp-win-x86_64-nvidia-cuda12-avx2-2.86.0`) serving `D:\models\gguf\candidates\somaria-27b-v2p7-sft-cand-q6k.gguf` on `0.0.0.0:11435` (Tailscale firewall rule `llama.cpp (Tailscale)`), `-ngl 999 -fa on -np 1 -ctk q8_0 -ctv q8_0 --jinja --reasoning-format deepseek -c 65536 --alias somaria-27b-v2p7`. Launcher: `D:\logs\start-somaria-v2p7.cmd`; log: `D:\logs\llama-somaria-27b-v2p7.log`.
  - **MM Web UI (verified live):** `z3studio-web` on `http://127.0.0.1:4173` (`D:\logs\start-z3studio-web.cmd`, Edge app-window launcher `D:\logs\open-z3studio-web.cmd`, Desktop shortcut `MM - Z3Studio Web.lnk`).
  - **MM Ink TUI:** Node.js LTS `v26.14.0` installed via `winget`, `D:\src\hobby\z3cli\frontend\dist\index.js` built (`D:\logs\open-z3cli-wt.cmd`, Desktop shortcut `MM - z3cli TUI.lnk`).
  - **MM Hobby Repos synced as real git repos (old May 2026 copies backed up to `*.bak-20260501` / `.bak-20260503`):**
    - `D:\src\hobby\z3cli` (`feat/z3studio-macos-harness` + all session fixes synced)
    - `D:\src\hobby\oracle-of-secrets` (`master` `0142df06` + `Roms\oos168x.sfc` / `oos168x.mlb`)
    - `D:\src\hobby\yaze` (`master` `f3589c275`)
    - `D:\src\hobby\mesen2-oos` (`7719b69b`, preserved `bin\win-x64\Release\Mesen.exe`)
    - `D:\src\hobby\z3dk` (`main` `3a9a857`)
  - **MM System Optimizations (verified post-reboot):** Acronis True Image WD uninstalled (`0` Acronis services); runaway `sftp-server` PID `3856` stopped; Defender exclusions added for `D:\models`, `D:\src`, `C:\Users\starw\.lmstudio`, `C:\Users\starw\.cache`, `D:\logs`, `llama-server.exe`; HAGS (`HwSchMode=2`), Game Mode (`1`), DirectX VRR + SwapEffectUpgrade enabled; `Balanced` power plan + `amd3dvcacheSvc` kept intact for 9950X3D CCD0 parking; 400 W GPU default cap intact; `18.8 GB` scratch removed from `C:\Temp` (`C:\Temp\qwen38`, `C:\Temp\fla-test`; `gpu-mon-20261028*.csv` preserved); SSD TRIM run on `C:`, `D:`, `E:`. Script log: `D:\logs\optimize-mm-20261208.ps1`.
- **Persistent Task & Handoff Lanes:** Seeded at `/Users/scawful/.local/share/z3cli/task_lanes.json` (8 real Oracle of Secrets lanes linked to Dec 8 `HANDOFF.md` files).

## Action
### `z3cli` Harness & Tooling (Mac + MM)
- **Registry & `llamacpp` support ([config/chat_registry.toml](file:///Users/scawful/src/hobby/z3cli/config/chat_registry.toml), [src/app/runtime.py](file:///Users/scawful/src/hobby/z3cli/src/app/runtime.py)):** Added `somaria-27b-v2p7` model (`context_budget = 65536`, `max_tokens = 4096`, `core_tools = ["workspace_read", "workspace_shell", "afs_search", "afs_overview", "rom_read", "label_lookup"]`) and `somaria-mm` node (`http://100.104.53.21:11435/v1`, `lean_prompt = true`). Fixed `resolve_targets_with_reason` so `--backend llamacpp` honors registered `ModelConfig` entries and preserves `4096` `max_tokens`.
- **Trimmed retired MCP servers ([src/core/config.py](file:///Users/scawful/src/hobby/z3cli/src/core/config.py), [.mcp.json](file:///Users/scawful/src/hobby/z3cli/.mcp.json)):** Removed `hyrule-historian` and `book-of-mudora` from `ZELDA_MCP_SERVERS` and `.mcp.json`.
- **Permission modes ([src/core/permission_modes.py](file:///Users/scawful/src/hobby/z3cli/src/core/permission_modes.py), [src/app/serve.py](file:///Users/scawful/src/hobby/z3cli/src/app/serve.py)):** Added `auto-read` (silent reads, inline write/shell approval) and `bypass`; raised `serve.py` defaults (`permission_wait_timeout_s = 300`, `review_wait_timeout_s = 300`, `max_tokens = 4096`, subagent `max_rounds = 12`).
- **Workspace pagination, search & shell ([src/protocol/workspace_context_bridge.py](file:///Users/scawful/src/hobby/z3cli/src/protocol/workspace_context_bridge.py), [src/core/tool_adapters/oracle.py](file:///Users/scawful/src/hobby/z3cli/src/core/tool_adapters/oracle.py)):** Added `start_line`, `end_line`, `query` (in-file search + ±2 lines context), and `workspace_shell(command, timeout_s=30)` (marked `is_write_tool=True`) to both `WorkspaceContextBridge` and the `oracle` adapter; lowered `DEFAULT_MAX_CHARS` to `11_000` with explicit pagination footers.
- **Engine & Subagent fixes ([src/core/engine.py](file:///Users/scawful/src/hobby/z3cli/src/core/engine.py), [src/core/subagent.py](file:///Users/scawful/src/hobby/z3cli/src/core/subagent.py), [src/core/subagent_bridge.py](file:///Users/scawful/src/hobby/z3cli/src/core/subagent_bridge.py)):** Raised default `max_rounds` `8 → 24` with graceful final-round synthesis (`use_tools=False`); gave `spawn_subagent` a `300s` tool timeout; wired `local_backend_resolver` so local subagents route to active `llamacpp` (MM) instead of hardcoded LM Studio `:1234` and inherit `native_tools=True` + `max_tokens >= 4096`; filtered retired `visibility == "hidden"` (non-`spawn_only`) models out of `spawn_subagent`.
- **Task & Handoff Lanes ([src/core/task_lanes.py](file:///Users/scawful/src/hobby/z3cli/src/core/task_lanes.py), [tests/test_task_lanes.py](file:///Users/scawful/src/hobby/z3cli/tests/test_task_lanes.py)):** Implemented `TaskLaneStore` + `/tasks`, `/task-run`, `/task-handoff`, `/task-status`, `/task-add` in `serve.py`.
- **Web UI (`web/`):** Built zero-dependency `web/server.mjs` + `web/public/{index.html,styles.css,app.js}` for MM (dark Zelda themes, 65816 highlighting, inline permissions, workspace browser, Oracle task queue).

### `Z3Studio` macOS App (`ios/ZeldaRemoteCore` + `macos/Z3Studio`)
- **Fixed broken/intrusive permission modal:** Removed `.sheet` in [MainWorkspaceView.swift](file:///Users/scawful/src/hobby/z3cli/macos/Z3Studio/Views/MainWorkspaceView.swift) (whose `dismiss()` raced `approveTool()` and sent `denyTool()`), replaced with compact inline approval bar in [ChatWorkspaceView.swift](file:///Users/scawful/src/hobby/z3cli/macos/Z3Studio/Views/ChatWorkspaceView.swift), and defaulted sessions to `auto-read`.
- **Fixed duplicate user messages:** Deduplicated echoed `role: "user"` notifications in [BackendStore.swift](file:///Users/scawful/src/hobby/z3cli/ios/ZeldaRemoteCore/Sources/ZeldaRemoteCore/BackendStore.swift).
- **Fixed resizing, reactivity & themes:** Short-circuited `StudioZoomedRoot` at `zoom == 1.0`, lowered min window size to `780×540`, removed `.id(sessions.activeTabID)` teardown, added `⌘.` Stop Generation, added `High Contrast` theme ([StudioTheme.swift](file:///Users/scawful/src/hobby/z3cli/macos/Z3Studio/Design/StudioTheme.swift)).
- **Usability & Task Lanes UI:** Added `TaskLaneStore.swift` + `TaskLanesView.swift` (`⌘2`), auto-connect + auto-run queue with `/compact` between tasks and automatic `Handoff Summary` capture on turn completion, **Recent Chats** sidebar with search/Resume/Copy ID, always-visible message Copy/Re-edit, compact expandable tool & thinking blocks, and decluttered composer `⋯` menu (Copy Chat ID / Copy Thread Markdown).

## Result
- **Verified:**
  - `pytest -q tests/test_task_lanes.py tests/test_workspace_context_bridge.py tests/test_serve_complete.py tests/test_subagent.py tests/test_z3cli_harness_eval.py` → `40 passed in 1.30s`.
  - Earlier broader `pytest` (`test_engine_safety`, `test_engine_duplicate_tool_loop_guard`, `test_permission_modes`, `test_serve_permission_modes`, `test_resume_fidelity`) → `95 passed in 3.68s`.
  - `swift test` in `ios/ZeldaRemoteCore` → `38 tests, 0 failures`.
  - `xcodegen generate && xcodebuild ... Release build` → `** BUILD SUCCEEDED **`; `/Users/scawful/Applications/Z3Studio.app` reinstalled (`arm64`).
  - Live MM `llama-server`: `http://100.104.53.21:11435/health` → `{"status":"ok"}`, `n_ctx = 65536`, RTX 5090 `35 °C`, `30%` fan, `400.00 W` cap, `25,806 / 32,607 MiB` VRAM.
  - Live Somaria-27B v2.7 transcript (`2026-12-09_015749_402001_...`): `26/26 workspace_read:success`, `0` loops, grounded line-numbered Gauntlet diagnosis.
- **Unverified / Pending:**
  - `workspace_shell` and `TaskLanesView` (`⌘2`) auto-handoff capture were verified by unit tests and Release compilation, not yet clicked through interactively in the freshly reinstalled GUI.
  - `web/` on MM was not yet updated with the new `/tasks` JSON-backed `TaskLaneStore` endpoints (it still uses its inline 6-task array).
  - Uncommitted edits in `/Users/scawful/src/hobby/z3cli` have not been committed or pushed yet.

## Blocker
- None. All services on Mac and MM are healthy and ready.

## Next
1. **Interactive verification in Z3Studio:** Reopen `/Users/scawful/Applications/Z3Studio.app`, press `⌘2` (**Task Lanes**), run one lane (e.g. `spr08-bank79-plan` or `wayward-villager-collision`), confirm `workspace_shell` inline approval + subagent execution (now 300s timeout, active catalog) + automatic `Latest Handoff Summary` capture.
2. **Commit & sync `z3cli`:** Review `git diff` on `feat/z3studio-macos-harness`, commit cleanly, and fast-forward `D:\src\hobby\z3cli` on MM (plus remove `*.bak-20260501` / `.bak-20260503` backups on MM once confident).
3. **Optional parity:** Wire MM `z3studio-web` (`web/server.mjs` + `web/public/app.js`) to read/write the shared `task_lanes.json` via `/tasks` so Windows web UI shares the exact same task board as macOS Z3Studio.
4. **Optional cleanup:** Check `frontend/src/ipc/protocol.generated.ts` (two pre-existing missing TS types: `VerificationResultParams`, `RoutingDecisionParams`) and decide whether to add a startup scheduled task on MM for `start-somaria-v2p7.cmd` / `start-z3studio-web.cmd`.
