#!/usr/bin/env node
/**
 * z3cli-ui — Terminal UI frontend for z3cli.
 *
 * Spawns the Python z3cli backend in --serve mode and renders
 * an Ink (React) based terminal interface.
 */

import React from "react";
import { render } from "ink";
import { App, type AppSummarySnapshot } from "./components/App.js";
import { resolve } from "node:path";
import { existsSync, readFileSync } from "node:fs";
import { spawn } from "node:child_process";
import { constants as osConstants } from "node:os";
import { CLEAR_SCREEN, renderExitBanner } from "./utils/exitBanner.js";
import { isHeadlessInvocation, parseCliArgs } from "./utils/cliArgs.js";
import { createMouseFilteredStdin } from "./utils/mouseStdin.js";

// Resolve the Python backend path
const defaultPython = resolve(
  import.meta.dirname,
  "..",
  "..",
  "venv",
  "bin",
  "python",
);

const pythonPath = process.env.Z3CLI_PYTHON ?? (
  existsSync(defaultPython) ? defaultPython : "python3"
);

/** Run `python -m z3cli` on this terminal's stdio and resolve with its exit code. */
function runHeadlessBackend(python: string, args: string[]): Promise<number> {
  const child = spawn(python, ["-m", "z3cli", ...args], { stdio: "inherit" });
  // Ctrl+C already reaches the child through the terminal's process group, so
  // SIGINT is only swallowed here. TERM and HUP are forwarded for scripts.
  process.on("SIGINT", () => {});
  process.on("SIGTERM", () => child.kill("SIGTERM"));
  process.on("SIGHUP", () => child.kill("SIGHUP"));
  return new Promise((resolveExit) => {
    child.on("error", (err) => {
      process.stderr.write(`z3cli: cannot start ${python}: ${err.message}\n`);
      resolveExit(2);
    });
    child.on("exit", (code, signal) => {
      resolveExit(code ?? 128 + (signal ? osConstants.signals[signal] : 0));
    });
  });
}

// `--prompt` / `--headless` run one turn with no TUI. This check comes before
// the stdin read below so `--prompt -` hands stdin to the child untouched.
const cliArgv = process.argv.slice(2);
if (isHeadlessInvocation(cliArgv)) {
  process.exit(await runHeadlessBackend(pythonPath, cliArgv));
}

// Split frontend flags out of argv (e.g. --resume) so Python only sees args
// it understands.
const { backendArgs, startupCommands } = parseCliArgs(cliArgv);

const stdinCommands = process.stdin.isTTY
  ? []
  : readFileSync(0, "utf8")
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean);

// Startup commands (from --resume etc.) run before stdin-fed batch commands so
// the resumed session is the state the piped commands operate against.
const batchCommands = [...startupCommands, ...stdinCommands];

const startedAt = Date.now();
let latestSnapshot: AppSummarySnapshot | null = null;
const filteredStdin = process.stdin.isTTY ? createMouseFilteredStdin() : process.stdin;

// Render the app
const { waitUntilExit } = render(
  <App
    pythonPath={pythonPath}
    backendArgs={backendArgs}
    batchCommands={batchCommands}
    onSummaryUpdate={(snapshot) => { latestSnapshot = snapshot; }}
  />,
  {
    stdin: filteredStdin,
  },
);

waitUntilExit().then(() => {
  if (filteredStdin !== process.stdin) {
    filteredStdin.destroy();
  }
  if (latestSnapshot && process.stdout.isTTY) {
    const banner = renderExitBanner({
      ...latestSnapshot,
      durationMs: Date.now() - startedAt,
    });
    process.stdout.write(CLEAR_SCREEN + banner);
  }
  process.exit(0);
});
