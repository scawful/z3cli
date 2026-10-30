import test from "node:test";
import assert from "node:assert/strict";

import { describeTurnOutcome } from "./turnOutcome.js";

test("describeTurnOutcome is silent for clean and cancelled turns", () => {
  assert.equal(describeTurnOutcome(undefined), null);
  assert.equal(describeTurnOutcome(""), null);
  assert.equal(describeTurnOutcome("complete"), null);
  assert.equal(describeTurnOutcome("cancelled"), null);
});

test("describeTurnOutcome names each engine stop reason", () => {
  assert.match(describeTurnOutcome("max_rounds") ?? "", /tool-round limit/);
  assert.match(describeTurnOutcome("length") ?? "", /output token limit/);
  assert.match(describeTurnOutcome("empty") ?? "", /no visible answer/);
  assert.match(describeTurnOutcome("denied") ?? "", /denied/);
});

test("describeTurnOutcome passes through an unknown stop reason", () => {
  assert.equal(describeTurnOutcome("model_error"), "Turn ended early: stop reason `model_error`.");
});
