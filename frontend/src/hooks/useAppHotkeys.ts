/**
 * App-level hotkeys that are not owned by the prompt or a modal:
 * Escape / Ctrl+C cancel a stream, Ctrl+R collapses reasoning, and Escape
 * dismisses the backend error banner when nothing else wants Escape.
 */

import { useInput } from "ink";
import { isReasoningCollapseHotkey } from "../utils/transcript.js";

export interface StreamingCancelHotkeyState {
  isStreaming: boolean;
  rawModeSupported: boolean;
  settingsOpen: boolean;
  helpOpen: boolean;
  modelManagerOpen: boolean;
  hasPendingPermission: boolean;
  hasPendingReview: boolean;
}

export function shouldEnableStreamingCancelHotkeys(
  state: StreamingCancelHotkeyState,
): boolean {
  return (
    state.rawModeSupported
    && state.isStreaming
    && !state.settingsOpen
    && !state.helpOpen
    && !state.modelManagerOpen
    && !state.hasPendingPermission
    && !state.hasPendingReview
  );
}

interface AppHotkeyOptions extends Omit<StreamingCancelHotkeyState, "rawModeSupported"> {
  backendErrorVisible: boolean;
  cancelStream: () => void;
  toggleReasoning: () => void;
  dismissBackendError: () => void;
}

export function useAppHotkeys({
  backendErrorVisible,
  cancelStream,
  toggleReasoning,
  dismissBackendError,
  ...state
}: AppHotkeyOptions): void {
  const rawModeSupported = Boolean(process.stdin.isTTY);
  const modalOpen =
    state.settingsOpen
    || state.helpOpen
    || state.modelManagerOpen
    || state.hasPendingPermission
    || state.hasPendingReview;

  useInput(
    (input, key) => {
      const ctrlChar = key.ctrl ? input.toLowerCase() : "";
      if (key.escape || ctrlChar === "c" || input === "\x03") cancelStream();
    },
    { isActive: shouldEnableStreamingCancelHotkeys({ ...state, rawModeSupported }) },
  );

  useInput(
    (input, key) => {
      if (isReasoningCollapseHotkey(input, key)) toggleReasoning();
    },
    { isActive: rawModeSupported && !modalOpen },
  );

  // Streaming owns Escape while it runs, so the banner waits until it ends.
  useInput(
    (_input, key) => {
      if (key.escape) dismissBackendError();
    },
    { isActive: rawModeSupported && backendErrorVisible && !state.isStreaming && !modalOpen },
  );
}
