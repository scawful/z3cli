/**
 * Streaming, token, error and approval state for useBackend. The reducer is
 * pure so every transition can be tested without a backend process.
 */

import type { PendingPermission, PendingReview } from "../utils/backendPayloads.js";

export interface BackendUIState {
  streamingContent: string;
  streamingThinking: string;
  isStreaming: boolean;
  activeToolCall: {
    name: string;
    server: string;
    elapsed: number;
  } | null;
  promptTokens: number;
  completionTokens: number;
  cacheCreationTokens: number;
  cacheReadTokens: number;
  error: string | null;
  pendingPermission: PendingPermission | null;
  pendingReview: PendingReview | null;
}

export type BackendUIAction =
  | {
    type: "ready";
    promptTokens: number;
    completionTokens: number;
    cacheCreationTokens: number;
    cacheReadTokens: number;
  }
  | { type: "stream/start" }
  | { type: "stream/append_text"; delta: string }
  | { type: "stream/append_thinking"; delta: string }
  | { type: "stream/clear_text" }
  | { type: "stream/stop" }
  | { type: "tool_call/start"; name: string; server: string }
  | { type: "tool_call/tick"; elapsed: number }
  | { type: "tool_call/clear" }
  | { type: "tokens/add"; prompt: number; completion: number; cacheCreation: number; cacheRead: number }
  | { type: "error/set"; message: string | null }
  | { type: "permission/set"; permission: PendingPermission | null }
  | { type: "review/set"; review: PendingReview | null }
  | { type: "stream/error"; message: string }
  | { type: "stream/backend_exit"; message: string }
  | { type: "runtime/reset" };

export const initialBackendUIState: BackendUIState = {
  streamingContent: "",
  streamingThinking: "",
  isStreaming: false,
  activeToolCall: null,
  promptTokens: 0,
  completionTokens: 0,
  cacheCreationTokens: 0,
  cacheReadTokens: 0,
  error: null,
  pendingPermission: null,
  pendingReview: null,
};

export function backendUIReducer(state: BackendUIState, action: BackendUIAction): BackendUIState {
  switch (action.type) {
    case "ready":
      return {
        ...state,
        promptTokens: action.promptTokens,
        completionTokens: action.completionTokens,
        cacheCreationTokens: action.cacheCreationTokens,
        cacheReadTokens: action.cacheReadTokens,
      };
    case "stream/start":
      return {
        ...state,
        streamingContent: "",
        streamingThinking: "",
        isStreaming: true,
        error: null,
        pendingReview: null,
      };
    case "stream/append_text":
      return {
        ...state,
        streamingContent: state.streamingContent + action.delta,
      };
    case "stream/append_thinking":
      return {
        ...state,
        streamingThinking: state.streamingThinking + action.delta,
      };
    case "stream/clear_text":
      return {
        ...state,
        streamingContent: "",
      };
    case "stream/stop":
      return {
        ...state,
        streamingContent: "",
        streamingThinking: "",
        isStreaming: false,
        activeToolCall: null,
        pendingPermission: null,
        pendingReview: null,
      };
    case "tool_call/start":
      return {
        ...state,
        streamingContent: "",
        streamingThinking: "",
        activeToolCall: { name: action.name, server: action.server, elapsed: 0 },
      };
    case "tool_call/tick":
      return state.activeToolCall
        ? {
            ...state,
            activeToolCall: {
              ...state.activeToolCall,
              elapsed: action.elapsed,
            },
          }
        : state;
    case "tool_call/clear":
      return {
        ...state,
        activeToolCall: null,
      };
    case "tokens/add":
      return {
        ...state,
        promptTokens: state.promptTokens + action.prompt,
        completionTokens: state.completionTokens + action.completion,
        cacheCreationTokens: state.cacheCreationTokens + action.cacheCreation,
        cacheReadTokens: state.cacheReadTokens + action.cacheRead,
      };
    case "error/set":
      return {
        ...state,
        error: action.message,
      };
    case "permission/set":
      return {
        ...state,
        pendingPermission: action.permission,
      };
    case "review/set":
      return {
        ...state,
        pendingReview: action.review,
      };
    case "stream/error":
      return {
        ...state,
        streamingContent: "",
        streamingThinking: "",
        isStreaming: false,
        activeToolCall: null,
        error: action.message,
        pendingPermission: null,
        pendingReview: null,
      };
    case "stream/backend_exit":
      return {
        ...state,
        streamingContent: "",
        streamingThinking: "",
        isStreaming: false,
        activeToolCall: null,
        error: action.message,
        pendingPermission: null,
        pendingReview: null,
      };
    case "runtime/reset":
      return {
        ...state,
        streamingContent: "",
        streamingThinking: "",
        isStreaming: false,
        activeToolCall: null,
        error: null,
        pendingPermission: null,
        pendingReview: null,
      };
    default:
      return state;
  }
}
