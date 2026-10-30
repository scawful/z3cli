/**
 * Runs `--batch` lines once the backend is ready: plain lines are sent as
 * chat messages, `/` lines go through the command table. Runs one time only.
 */

import { useEffect, useRef } from "react";
import { dispatchCommand } from "../commands/index.js";
import type { CommandContext } from "../commands/index.js";

const BATCH_STEP_PAUSE_MS = 60;

export function useBatchCommands(
  batchCommands: string[],
  ready: boolean,
  commandCtx: CommandContext,
  sendMessage: (text: string) => Promise<void>,
): void {
  const ranBatch = useRef(false);

  useEffect(() => {
    if (!ready || ranBatch.current || batchCommands.length === 0) return;
    ranBatch.current = true;
    const pause = () => new Promise<void>((resolve) => setTimeout(resolve, BATCH_STEP_PAUSE_MS));
    void (async () => {
      for (const line of batchCommands) {
        const trimmed = line.trim();
        if (!trimmed) continue;
        if (!trimmed.startsWith("/")) {
          await sendMessage(trimmed).catch(() => undefined);
        } else {
          const [cmd, ...args] = trimmed.split(/\s+/) as [string, ...string[]];
          await dispatchCommand(cmd, args, commandCtx);
        }
        await pause();
      }
    })();
  }, [batchCommands, ready, commandCtx, sendMessage]);
}
