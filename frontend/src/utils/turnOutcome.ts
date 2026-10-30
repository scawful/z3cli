/**
 * Transcript notice for a turn that ended without a clean answer.
 * Keys mirror `DoneEvent.stop_reason` in src/core/engine.py.
 */

const STOP_REASON_DETAILS: Record<string, string> = {
  denied: "a tool call was denied, so the answer may be incomplete.",
  length: "the model hit its output token limit; the answer may be cut off.",
  empty: "the model returned no visible answer.",
  max_rounds: "the tool-round limit was reached before a final answer.",
};

/** Returns null for a clean turn and for a cancel, which has its own feedback. */
export function describeTurnOutcome(stopReason: unknown): string | null {
  if (typeof stopReason !== "string") return null;
  const reason = stopReason.trim();
  if (!reason || reason === "complete" || reason === "cancelled") return null;
  const detail = STOP_REASON_DETAILS[reason] ?? `stop reason \`${reason}\`.`;
  return `Turn ended early: ${detail}`;
}
