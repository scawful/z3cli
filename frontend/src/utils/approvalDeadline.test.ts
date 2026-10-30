import test from "node:test";
import assert from "node:assert/strict";

import { deadlineFromTimeout, secondsUntil } from "./approvalDeadline.js";

test("deadlineFromTimeout ignores missing, zero and invalid timeouts", () => {
  assert.equal(deadlineFromTimeout(undefined, 1_000), undefined);
  assert.equal(deadlineFromTimeout(0, 1_000), undefined);
  assert.equal(deadlineFromTimeout(-5, 1_000), undefined);
  assert.equal(deadlineFromTimeout("45", 1_000), undefined);
  assert.equal(deadlineFromTimeout(Number.NaN, 1_000), undefined);
});

test("deadlineFromTimeout adds the timeout to now", () => {
  assert.equal(deadlineFromTimeout(45, 1_000), 46_000);
});

test("secondsUntil rounds up and stops at zero", () => {
  assert.equal(secondsUntil(46_000, 1_000), 45);
  assert.equal(secondsUntil(46_000, 45_500), 1);
  assert.equal(secondsUntil(46_000, 46_000), 0);
  assert.equal(secondsUntil(46_000, 50_000), 0);
});
