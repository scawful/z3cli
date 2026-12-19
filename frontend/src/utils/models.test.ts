import test from "node:test";
import assert from "node:assert/strict";

import {
  describeLoadedModelRuntime,
  estimateContextUsage,
  estimateContextWindow,
  formatContextLength,
  formatModelEstimate,
  formatModelMemory,
  isActionLikeModel,
  isFastLaneModel,
  isPlanLikeModel,
  isToolLikeModel,
  modelOptInLabel,
  modelPickerDescription,
} from "./models.js";

test("estimateContextWindow prefers explicit backend context budgets", () => {
  const value = estimateContextWindow("oracle-main-plan", [{
    name: "oracle-main-plan",
    modelId: "oracle-main-plan",
    role: "planner",
    loaded: true,
    toolsEnabled: true,
    provider: "studio",
    contextBudget: 65536,
  }]);

  assert.equal(value, 65536);
});

test("estimateContextWindow falls back to larger windows for plan and act models", () => {
  assert.equal(estimateContextWindow("qwen3-oracle-plan"), 32768);
  assert.equal(estimateContextWindow("qwen3-oracle-act"), 32768);
});

test("estimateContextWindow handles hero cast and legacy aliases", () => {
  assert.equal(estimateContextWindow("nayru"), 12288);
  assert.equal(estimateContextWindow("oracle"), 12288);
  assert.equal(estimateContextWindow("zelda"), 16384);
  assert.equal(estimateContextWindow("oracle-pro"), 16384);
  assert.equal(estimateContextWindow("hylia"), 65536);
  assert.equal(estimateContextWindow("oracle-mythic"), 65536);
  assert.equal(estimateContextWindow("farore"), 16384);
  assert.equal(estimateContextWindow("oracle-fast"), 16384);
  assert.equal(estimateContextWindow("oracle-main-fast"), 16384);
});

test("estimateContextWindow treats cloud models as large-context by default", () => {
  const value = estimateContextWindow("claude-sonnet", [{
    name: "claude-sonnet",
    modelId: "claude-sonnet-4",
    role: "planner",
    loaded: true,
    toolsEnabled: true,
    provider: "anthropic",
  }]);

  assert.equal(value, 200000);
});

test("model-name heuristics recognize plan act and tool models", () => {
  assert.equal(isPlanLikeModel("switchhook-plan"), true);
  assert.equal(isActionLikeModel("oracle-main-act"), true);
  assert.equal(isToolLikeModel("oracle-fast"), true);
});

test("fast model heuristics flag farore / oracle-fast models", () => {
  assert.equal(isFastLaneModel("farore"), true);
  assert.equal(isFastLaneModel("oracle-fast"), true);
  assert.equal(isFastLaneModel("oracle-main-fast"), true);
  assert.equal(isFastLaneModel({
    name: "worker",
    modelId: "gguf/zelda/switchhook-27b-v1-q4km.gguf",
    role: "planner",
  }), false);
  assert.equal(isFastLaneModel("nayru"), false);
});

test("modelPickerDescription appends fast and heavy labels", () => {
  assert.equal(modelOptInLabel("farore"), "fast");
  assert.equal(modelOptInLabel("oracle-fast"), "fast");
  assert.equal(modelOptInLabel("zelda"), "");
  assert.equal(modelOptInLabel("hylia"), "manual heavy");
  assert.equal(modelOptInLabel("oracle-mythic"), "manual heavy");
  assert.equal(modelPickerDescription({
    name: "farore",
    modelId: "oracle-main-fast",
    role: "hybrid planner",
    description: "Farore fast model · live alias",
  }), "Farore fast model · live alias · fast");
  assert.equal(modelPickerDescription({
    name: "zelda",
    modelId: "gguf/zelda/qwen3-oracle-14b-v8-q4km.gguf",
    role: "hybrid planner",
    description: "Zelda deep 14B · q4km",
  }), "Zelda deep 14B · q4km");
  assert.equal(modelPickerDescription({
    name: "hylia",
    modelId: "somaria-27b-v2p7",
    role: "hybrid planner",
    description: "Hylia v0 · 27B workstation",
  }), "Hylia v0 · 27B workstation · manual heavy");
  assert.equal(modelPickerDescription({
    name: "nayru",
    modelId: "nayru-model",
    role: "analysis",
    description: "Nayru daily 9B · q4km",
  }), "Nayru daily 9B · q4km");
});

test("formatModelMemory and context helpers stay compact", () => {
  assert.equal(formatModelMemory(9_527_501_152), "8.87 GiB");
  assert.equal(formatContextLength(262144), "ctx 262k");
});

test("describeLoadedModelRuntime includes load status and memory hints", () => {
  assert.equal(describeLoadedModelRuntime({
    sizeBytes: 9_527_501_152,
    status: "idle",
    parallel: 4,
    queued: 0,
    contextLength: 262144,
    quantization: "Q8_0",
  }), "8.87 GiB · idle · p4 · ctx 262k · Q8_0");
});

test("formatModelEstimate handles equal and split gpu/total estimates", () => {
  assert.equal(formatModelEstimate(10_683_469_824, 10_683_469_824), "gpu/total 9.95 GiB");
  assert.equal(formatModelEstimate(5_368_709_120, 10_683_469_824), "gpu 5.00 GiB · total 9.95 GiB");
});

test("estimateContextUsage skips system rows and caps at 100", () => {
  const models = [{ name: "tiny", modelId: "tiny", role: "", loaded: true, toolsEnabled: false, contextBudget: 10 }];
  assert.deepEqual(
    estimateContextUsage([
      { role: "system", content: "x".repeat(400) },
      { role: "user", content: "abcd" },
      { role: "assistant", content: "abcdefgh" },
    ], "tiny", models),
    { percent: 30, window: 10 },
  );
  assert.deepEqual(
    estimateContextUsage([{ role: "user", content: "x".repeat(400) }], "tiny", models),
    { percent: 100, window: 10 },
  );
});
