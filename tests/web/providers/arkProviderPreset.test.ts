import assert from "node:assert/strict";
import test from "node:test";
import {
  PROVIDER_PRESETS,
  needsObjectStorage,
  providerPresetFor,
} from "../../../apps/web/src/features/providers/providerPresets.ts";

const ark = PROVIDER_PRESETS.find((preset) => preset.id === "ark")!;

test("the Ark preset covers all three media kinds", () => {
  assert.deepEqual(ark.kinds, ["image", "video", "audio"]);
  assert.equal(ark.protocol, "volcengine");
  assert.equal(ark.url, "https://ark.cn-beijing.volces.com/api/plan/v3");
});

test("picking Ark preselects the documented image models", () => {
  assert.deepEqual(ark.modelsByKind?.image, [
    "doubao-seedream-5.5",
    "doubao-seedream-5.0-pro",
    "doubao-seedream-5.0-flash",
  ]);
});

test("picking Ark preselects both Seedance families", () => {
  assert.deepEqual(ark.modelsByKind?.video, [
    "doubao-seedance-2.5",
    "doubao-seedance-2.5-flash",
    "doubao-seedance-2.0",
    "doubao-seedance-2.0-fast",
    "doubao-seedance-2.0-mini",
  ]);
});

test("picking Ark preselects the voice resource id", () => {
  assert.deepEqual(ark.modelsByKind?.audio, ["seed-tts-2.0"]);
});

test("Seed Audio 1.5 has its own content-generation preset", () => {
  const content = PROVIDER_PRESETS.find((preset) => preset.id === "ark-content")!;
  assert.equal(content.url, "https://ark.cn-beijing.volces.com/api/v3");
  assert.equal(content.protocol, "volcengine");
  assert.deepEqual(content.kinds, ["audio"]);
  assert.deepEqual(content.modelsByKind?.audio, ["doubao-seed-audio-1-5-261128"]);
  assert.notEqual(content.url, ark.url);
});

test("Seed Audio and Ark video connections expose optional object storage", () => {
  assert.equal(needsObjectStorage("volcengine", ["doubao-seed-audio-1-5-261128"]), true);
  assert.equal(needsObjectStorage("volcengine", ["seed-tts-2.0"]), false);
  assert.equal(needsObjectStorage("openai", ["doubao-seed-audio-1-5-261128"]), false);
  assert.equal(needsObjectStorage("volcengine", []), false);
  assert.equal(needsObjectStorage("volcengine", ["doubao-seedance-2.5"], "video"), true);
  assert.equal(needsObjectStorage("volcengine", ["custom-video"], "video"), true);
  assert.equal(needsObjectStorage("volcengine", [], "video"), false);
  assert.equal(needsObjectStorage("volcengine", ["doubao-seedream-5.0-pro"], "image"), false);
  assert.equal(needsObjectStorage("vllm_omni", ["MiniMax-H3"], "video"), false);
});

test("the base URL decides which Ark preset a connection belongs to", () => {
  const model = (url: string) =>
    ({
      id: "m1",
      projectId: null,
      kind: "audio",
      protocol: "volcengine",
      connectionType: "api",
      authMode: "bearer",
      url,
      modelId: "seed-tts-2.0",
      inputRules: {},
    }) as unknown as Parameters<typeof providerPresetFor>[0];
  assert.equal(
    providerPresetFor(model("https://ark.cn-beijing.volces.com/api/v3")),
    "ark-content",
  );
  assert.equal(
    providerPresetFor(model("https://ark.cn-beijing.volces.com/api/plan/v3")),
    "ark",
  );
});
