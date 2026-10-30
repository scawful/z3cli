/**
 * Approval deadlines: the backend sends `timeout_s` with each permission or
 * review request and auto-denies (or reverts) when it runs out.
 */

/** Absolute deadline in epoch ms, or undefined when the backend waits forever. */
export function deadlineFromTimeout(timeoutS: unknown, now: number): number | undefined {
  if (typeof timeoutS !== "number" || !Number.isFinite(timeoutS) || timeoutS <= 0) {
    return undefined;
  }
  return now + timeoutS * 1000;
}

/** Whole seconds left, never negative. */
export function secondsUntil(deadlineAt: number, now: number): number {
  return Math.max(0, Math.ceil((deadlineAt - now) / 1000));
}
