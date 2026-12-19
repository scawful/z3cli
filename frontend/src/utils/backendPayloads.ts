/**
 * Backend JSON-RPC payloads -> frontend shapes: chat messages, permission
 * requests and write reviews. Pure apart from the message-id counter.
 */

import type { AttachmentMeta, ConstructRef, Message } from "../ipc/protocol.js";
import { deadlineFromTimeout } from "./approvalDeadline.js";

let messageIdCounter = 0;
/** Frontend-minted message id for messages the backend did not number. */
export function nextMsgId(): string {
  return `msg-${++messageIdCounter}`;
}

export interface PendingPermission {
  name: string;
  server: string;
  arguments: string;
  /**
   * Optional explanation from the backend for why this tool call is being
   * held for review (e.g. "denied by sticky rule", "write-access policy",
   * "subagent spawn from untrusted source"). Rendered in `PermissionDialog`.
   * Backend is expected to populate it; frontend falls back gracefully when
   * the field is absent.
   */
  reason?: string;
  /** Epoch ms when the backend auto-denies; absent when it waits forever. */
  deadlineAt?: number;
}

/**
 * Convert a raw `tool/permission_request` JSON-RPC params payload into the
 * shape the UI reducer consumes. Exported so the transformation can be
 * regression-tested without having to drive the full hook.
 */
export function parsePendingPermission(params: unknown, now = Date.now()): PendingPermission {
  const perm = params as {
    name: string;
    server: string;
    arguments: string;
    reason?: string;
    timeout_s?: number;
  };
  const deadlineAt = deadlineFromTimeout(perm.timeout_s, now);
  return {
    name: perm.name,
    server: perm.server,
    arguments: perm.arguments,
    ...(perm.reason ? { reason: perm.reason } : {}),
    ...(deadlineAt !== undefined ? { deadlineAt } : {}),
  };
}

export interface PendingReview {
  reviewId: string;
  name: string;
  server: string;
  summary: string;
  paths: string[];
  diffLines: string[];
  omitted: number;
  verificationCommands: string[];
  /** Epoch ms when the backend auto-reverts; absent when it waits forever. */
  deadlineAt?: number;
}

/** Convert a raw `tool/review_request` params payload; exported for tests. */
export function parsePendingReview(params: unknown, now = Date.now()): PendingReview {
  const review = params as {
    review_id: string;
    name: string;
    server: string;
    summary: string;
    paths: string[];
    diff_lines: string[];
    omitted: number;
    verification_commands?: string[];
    timeout_s?: number;
  };
  const deadlineAt = deadlineFromTimeout(review.timeout_s, now);
  return {
    reviewId: review.review_id,
    name: review.name,
    server: review.server,
    summary: review.summary,
    paths: Array.isArray(review.paths) ? review.paths : [],
    diffLines: Array.isArray(review.diff_lines) ? review.diff_lines : [],
    omitted: typeof review.omitted === "number" ? review.omitted : 0,
    verificationCommands: Array.isArray(review.verification_commands)
      ? review.verification_commands.filter((item): item is string => typeof item === "string")
      : [],
    ...(deadlineAt !== undefined ? { deadlineAt } : {}),
  };
}

export function normalizeBackendMessage(params: Record<string, unknown>): Message {
  const normalizeAttachment = (entry: unknown): AttachmentMeta | null => {
    if (!entry || typeof entry !== "object") return null;
    const maybeAttachment = entry as Record<string, unknown>;
    if (typeof maybeAttachment.path !== "string") {
      return null;
    }

    return {
      path: maybeAttachment.path,
      lines: typeof maybeAttachment.lines === "number" ? maybeAttachment.lines : 0,
      chars: typeof maybeAttachment.chars === "number" ? maybeAttachment.chars : 0,
    };
  };

  const normalizeConstructRef = (entry: unknown): ConstructRef | null => {
    if (!entry || typeof entry !== "object") return null;
    const maybeRef = entry as Record<string, unknown>;
    if (typeof maybeRef.kind !== "string" || typeof maybeRef.query !== "string") {
      return null;
    }

    return {
      kind: maybeRef.kind,
      query: maybeRef.query,
      ...(typeof maybeRef.token === "string" ? { token: maybeRef.token } : {}),
      ...(typeof maybeRef.id === "string" ? { id: maybeRef.id } : {}),
      ...(typeof maybeRef.label === "string" ? { label: maybeRef.label } : {}),
    };
  };

  return {
    id: typeof params.id === "string" ? params.id : nextMsgId(),
    role: params.role as Message["role"],
    content: typeof params.content === "string" ? params.content : "",
    thinking:
      typeof params.thinking === "string" && params.thinking ? params.thinking : undefined,
    model: typeof params.model === "string" && params.model ? params.model : undefined,
    toolName:
      typeof params.tool_name === "string" && params.tool_name ? params.tool_name : undefined,
    toolServer:
      typeof params.tool_server === "string" && params.tool_server ? params.tool_server : undefined,
    toolArguments:
      typeof params.tool_arguments === "string" ? params.tool_arguments : undefined,
    timestamp: typeof params.timestamp === "number" ? params.timestamp : Date.now(),
    turnId:
      typeof params.turn_id === "string" && params.turn_id ? params.turn_id : undefined,
    toolGroup:
      typeof params.tool_group === "string" && params.tool_group ? params.tool_group : undefined,
    requestId:
      typeof params.request_id === "string" && params.request_id ? params.request_id : undefined,
    spanId:
      typeof params.span_id === "string" && params.span_id ? params.span_id : undefined,
    durationMs: typeof params.duration_ms === "number" ? params.duration_ms : undefined,
    attachments: Array.isArray(params.attachments)
      ? params.attachments
        .map(normalizeAttachment)
        .flatMap((item) => (item ? [item] : []))
      : undefined,
    constructRefs: Array.isArray(params.construct_refs)
      ? params.construct_refs
        .map(normalizeConstructRef)
        .flatMap((item) => (item ? [item] : []))
      : undefined,
  };
}

/** Sticky-rule key for a permission request: `server:name`, or just `name`. */
export function permissionRuleKey(permission: PendingPermission | null): string | null {
  if (!permission) return null;
  return permission.server ? `${permission.server}:${permission.name}` : permission.name;
}
