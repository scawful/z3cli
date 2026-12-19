import test from "node:test";
import assert from "node:assert/strict";

import { parsePendingPermission, parsePendingReview } from "./backendPayloads.js";

test("parsePendingPermission copies the core identity fields", () => {
  const parsed = parsePendingPermission({
    name: "edit_file",
    server: "afs",
    arguments: '{"path":"src/main.asm"}',
  });
  assert.equal(parsed.name, "edit_file");
  assert.equal(parsed.server, "afs");
  assert.equal(parsed.arguments, '{"path":"src/main.asm"}');
});

test("parsePendingPermission preserves reason when backend includes one", () => {
  const parsed = parsePendingPermission({
    name: "edit_file",
    server: "afs",
    arguments: "{}",
    reason: "subagent [nayru] · write tool: will modify main.asm",
  });
  assert.equal(parsed.reason, "subagent [nayru] · write tool: will modify main.asm");
});

test("parsePendingPermission omits reason when backend sends no field", () => {
  const parsed = parsePendingPermission({
    name: "read_file",
    server: "afs",
    arguments: "{}",
  });
  assert.equal(Object.prototype.hasOwnProperty.call(parsed, "reason"), false);
});

test("parsePendingPermission omits reason for an empty string", () => {
  const parsed = parsePendingPermission({
    name: "read_file",
    server: "afs",
    arguments: "{}",
    reason: "",
  });
  assert.equal(Object.prototype.hasOwnProperty.call(parsed, "reason"), false);
});

test("parsePendingPermission turns timeout_s into an absolute deadline", () => {
  const parsed = parsePendingPermission(
    { name: "edit_file", server: "afs", arguments: "{}", timeout_s: 45 },
    10_000,
  );
  assert.equal(parsed.deadlineAt, 55_000);
});

test("parsePendingPermission omits deadlineAt when the backend waits forever", () => {
  const parsed = parsePendingPermission({ name: "edit_file", server: "afs", arguments: "{}" }, 10_000);
  assert.equal(Object.prototype.hasOwnProperty.call(parsed, "deadlineAt"), false);
});

test("parsePendingReview maps snake_case fields and the deadline", () => {
  const parsed = parsePendingReview(
    {
      review_id: "r1",
      name: "write_file",
      server: "afs",
      summary: "1 file changed",
      paths: ["src/main.asm"],
      diff_lines: ["+lda #$01"],
      omitted: 2,
      verification_commands: ["make", 7],
      timeout_s: 90,
    },
    1_000,
  );
  assert.equal(parsed.reviewId, "r1");
  assert.deepEqual(parsed.diffLines, ["+lda #$01"]);
  assert.deepEqual(parsed.verificationCommands, ["make"]);
  assert.equal(parsed.deadlineAt, 91_000);
});

test("parsePendingReview tolerates missing arrays", () => {
  const parsed = parsePendingReview({ review_id: "r2", name: "x", server: "s", summary: "" }, 0);
  assert.deepEqual(parsed.paths, []);
  assert.deepEqual(parsed.diffLines, []);
  assert.equal(parsed.omitted, 0);
  assert.equal(parsed.deadlineAt, undefined);
});
