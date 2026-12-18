import assert from "node:assert/strict";
import test from "node:test";
import { copyGenerationSettings, isGenerationSettings, sameGenerationSettings } from "../../../apps/web/src/features/canvas/dataBoundary.ts";
import { getNodeGenerationSettings } from "../../../apps/web/src/features/canvas/generationSettings.ts";
import { createNode } from "../../../apps/web/src/features/providers/model.ts";
import { generationDefaults } from "../../../apps/web/src/features/canvas/generationCatalog.ts";

test("public video references survive parameter editing and independent copies", () => {
  const settings = { ...generationDefaults("video"), referenceMediaUrls: [{ kind: "image" as const, url: "https://assets.example.org/image.png" }] };
  const node = createNode("video");
  node.data.settings = settings;
  const edited = { ...getNodeGenerationSettings(node), audioEnabled: false };
  assert.deepEqual(edited.referenceMediaUrls, settings.referenceMediaUrls);
  const copied = copyGenerationSettings(edited);
  assert.notEqual(copied.referenceMediaUrls, edited.referenceMediaUrls);
  assert.notEqual(copied.referenceMediaUrls?.[0], edited.referenceMediaUrls?.[0]);
  assert.equal(sameGenerationSettings(copied, edited), true);
  assert.equal(sameGenerationSettings(copied, { ...edited, referenceMediaUrls: [] }), false);
  assert.equal(sameGenerationSettings(copied, { ...edited, referenceMediaUrls: [{ kind: "video", url: settings.referenceMediaUrls[0].url }] }), false);
  assert.equal(isGenerationSettings(copied), true);
  assert.equal(isGenerationSettings({ ...copied, referenceMediaUrls: [{ kind: "file", url: "https://assets.example.org/image.png" }] }), false);
});
