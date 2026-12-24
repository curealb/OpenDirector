import assert from "node:assert/strict";
import test from "node:test";
import {
  capabilityIncrements,
  formatGiB,
  spaceHasActivePlan,
  type LocalH3SpaceCatalogModel,
} from "../../../apps/web/src/backend/localH3Space.ts";
import { zhCN } from "../../../apps/web/src/i18n/messages/zh-CN/index.ts";
import { enUS } from "../../../apps/web/src/i18n/messages/en-US/index.ts";

const model: LocalH3SpaceCatalogModel = {
  commonArtifacts: ["text", "video_vae", "audio_vae"],
  commonBytes: 100,
  artifactBytes: {
    text: 50,
    video_vae: 30,
    audio_vae: 20,
    frame: 200,
    frame_lora: 40,
    reference: 300,
    reference_lora: 50,
  },
  capabilities: [
    { id: "t2v", artifacts: ["frame", "frame_lora"] },
    { id: "i2v", artifacts: ["frame", "frame_lora"] },
    { id: "flf2v", artifacts: ["frame", "frame_lora"] },
    { id: "r2v", artifacts: ["reference", "reference_lora"] },
  ],
};

test("H3 capability increments count shared weights once", () => {
  const all = capabilityIncrements(model, ["t2v", "i2v", "flf2v", "r2v"]);
  assert.equal(all.t2v, 240);
  assert.equal(all.i2v, 0);
  assert.equal(all.flf2v, 0);
  assert.equal(all.r2v, 350);
  assert.equal(model.commonBytes! + Object.values(all).reduce((sum, value) => sum + value, 0), 690);

  const frames = capabilityIncrements(model, ["t2v", "i2v", "flf2v"]);
  assert.equal(frames.t2v, 240);
  assert.equal(frames.i2v, 0);
  assert.equal(frames.flf2v, 0);
  assert.equal(frames.r2v, 350);

  const reference = capabilityIncrements(model, ["r2v"]);
  assert.equal(reference.r2v, 350);
  assert.equal(reference.t2v, 240);
  assert.equal(reference.i2v, 240);
  assert.equal(reference.flf2v, 240);
});

test("H3 empty selection does not repeat common weights and GiB uses binary units", () => {
  const empty = capabilityIncrements(model, []);
  assert.deepEqual(empty, { t2v: 240, i2v: 240, flf2v: 240, r2v: 350 });
  assert.equal(formatGiB(51.2 * 1024 ** 3), "51.2 GiB");
  assert.equal(formatGiB(37_043_402_179), "34.5 GiB");
});


test("H3 capability increments deduct cached shared weights", () => {
  const cached = capabilityIncrements(model, ["i2v", "r2v"], ["frame", "frame_lora"]);
  assert.equal(cached.i2v, 0);
  assert.equal(cached.r2v, 350);
  assert.equal(cached.t2v, 0);
  assert.equal(cached.flf2v, 0);

  const installedFrames = capabilityIncrements(
    model,
    ["i2v", "r2v"],
    ["frame", "frame_lora"],
  );
  assert.equal(installedFrames.i2v, 0);
  assert.equal(installedFrames.r2v, 350);
});

test("H3 unverified cached weight is not deducted from capability increments", () => {
  const verified = capabilityIncrements(model, ["t2v", "i2v", "flf2v", "r2v"], ["frame"]);
  assert.equal(verified.t2v, 40);
  assert.equal(verified.i2v, 0);
  assert.equal(verified.flf2v, 0);
  assert.equal(verified.r2v, 350);
});

test("H3 space runtime summary is hidden for an inactive empty selection", () => {
  assert.equal(spaceHasActivePlan({ capabilities: [], installedCapabilities: [] }), false);
  assert.equal(spaceHasActivePlan({ capabilities: ["t2v"], installedCapabilities: [] }), true);
  assert.equal(spaceHasActivePlan({ capabilities: [], installedCapabilities: ["t2v"] }), true);
});


test("H3 space hints never duplicate the GiB unit", () => {
  const size = formatGiB(12 * 1024 ** 3);
  for (const messages of [zhCN, enUS] as Record<string, string>[]) {
    for (const key of ["models.localH3.spaceReserveHint", "models.localH3.spaceReadyHint"]) {
      const rendered = messages[key]
        .replaceAll("{environment}", size)
        .replaceAll("{reserve}", size);
      assert.doesNotMatch(rendered, /GiB\s+GiB/i);
    }
  }
});

test("MOSS and H3 space hints keep units and explain traffic versus reserve", () => {
  const size = formatGiB(12 * 1024 ** 3);
  for (const messages of [zhCN, enUS] as Record<string, string>[]) {
    for (const key of [
      "models.localH3.spaceReserveHint",
      "models.localH3.spaceReadyHint",
      "localModels.space.weightTrafficHint",
      "localModels.space.runtimeArchivesCached",
    ]) {
      assert.ok(messages[key], `missing ${key}`);
      const rendered = messages[key]
        .replaceAll("{environment}", size)
        .replaceAll("{reserve}", size)
        .replaceAll("{size}", size);
      assert.doesNotMatch(rendered, /GiB\s+GiB/i);
    }
    assert.match(messages["localModels.space.weightTrafficHint"], /new download|新增下载/i);
    assert.match(messages["localModels.space.runtimeArchivesCached"], /cached|缓存/i);
    assert.match(messages["models.localH3.spaceSummary"], /additional space|还需新增|below long-term/i);
    assert.match(messages["models.localH3.volumePlan"], /additional space|还需新增空间/i);
    assert.match(messages["models.localH3.spaceReserveHint"], /full|完整/);
    assert.match(messages["models.localH3.spaceReserveHint"], /below long-term|lower than long-term|低于长期占用/i);
    assert.match(messages["models.localH3.spaceReserveHint"], /double-count|不重复计算/);
    assert.match(messages["models.localH3.spaceReadyHint"], /below long-term|lower than long-term|低于长期占用/i);
  }
});
