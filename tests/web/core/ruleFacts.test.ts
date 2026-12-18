import assert from "node:assert/strict";
import test from "node:test";
import { canvasReferenceRole, MUSIC_SECONDS } from "../../../apps/web/src/backend/rules.ts";
import { CONTENT_LIMIT, validContent } from "../../../apps/web/src/features/assistant/chatReferenceContent.ts";
import { copyGenerationSettings, isGenerationSettings } from "../../../apps/web/src/features/canvas/dataBoundary.ts";
import { DEFAULT_SETTINGS } from "../../../apps/web/src/features/providers/model.ts";
import { FRAME_IMAGE_LIMIT } from "../../../apps/web/src/features/canvas/frameReferences.ts";
import { GENERATION_RATIOS } from "../../../apps/web/src/features/canvas/generationCatalog.ts";
import {
  RULE_DERIVATION_VECTORS,
  RULE_FACTS,
  durationMatches,
  aspectRatioChoices,
  effectiveVideoMode,
  generateAudioOptions,
  referenceByteLimit,
  promptOptionalWithMedia,
  resolutionChoices,
} from "../../../apps/web/src/contracts/ruleFacts.generated.ts";
import { assistant as enAssistant } from "../../../apps/web/src/i18n/messages/en-US/assistant.ts";
import { errors as enErrors } from "../../../apps/web/src/i18n/messages/en-US/errors.ts";
import { assistant as zhAssistant } from "../../../apps/web/src/i18n/messages/zh-CN/assistant.ts";
import { errors as zhErrors } from "../../../apps/web/src/i18n/messages/zh-CN/errors.ts";

const derivations = {
  aspectRatioChoices,
  resolutionChoices,
  effectiveVideoMode,
  generateAudioOptions,
  referenceByteLimit,
  promptOptionalWithMedia,
};

function mentions(text: string, value: number) {
  const digits = String(value);
  const grouped = digits.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  return text.includes(digits) || text.includes(grouped);
}

for (const vector of RULE_DERIVATION_VECTORS) {
  test(`generated derivation matches ${vector.name}`, () => {
    const derive = derivations[vector.fn] as (input: never) => unknown;
    assert.deepEqual(derive(vector.input as never), vector.expected);
  });
}

test("frontend modules read shared limits instead of declaring them", () => {
  assert.equal(MUSIC_SECONDS.min, RULE_FACTS.musicSecondsMin);
  assert.equal(MUSIC_SECONDS.max, RULE_FACTS.musicSecondsMax);
  assert.equal(MUSIC_SECONDS.initial, RULE_FACTS.musicSecondsInitial);
  assert.equal(FRAME_IMAGE_LIMIT, RULE_FACTS.frameImageLimit);
  assert.deepEqual([...GENERATION_RATIOS], [...RULE_FACTS.videoAspectRatios]);
  assert.equal(CONTENT_LIMIT, RULE_FACTS.promptMaxLength);
  assert.equal(new RegExp(RULE_FACTS.serviceVoicePattern).test("Voice.1"), true);
  assert.equal(new RegExp(RULE_FACTS.serviceVoicePattern).test("动漫海绵"), false);
});

test("structured chat content preserves more than 64 references", () => {
  const refs = Array.from({ length: 70 }, (_, index) => ({
    type: "reference" as const, assetId: `asset-${index}`, name: `Asset ${index}`,
  }));
  assert.equal(validContent([{ type: "text", text: "Generate a video" }, ...refs]), true);
});

test("visible copy mentions the shared limits", () => {
  for (const text of [
    zhAssistant["assistant.reference.limit"],
    enAssistant["assistant.reference.limit"],
  ]) {
    assert.equal(mentions(text, RULE_FACTS.promptMaxLength), true);
  }
  assert.equal(
    mentions(zhErrors["errors.rules.lyricsLimit"], RULE_FACTS.lyricsMaxLength),
    true,
  );
  assert.equal(
    mentions(enErrors["errors.rules.lyricsLimit"], RULE_FACTS.lyricsMaxLength),
    true,
  );
  assert.equal(
    mentions(
      zhErrors["errors.connection.frameCapacity"],
      RULE_FACTS.frameImageLimit,
    ),
    true,
  );
  assert.equal(
    mentions(
      enErrors["errors.connection.frameCapacity"],
      RULE_FACTS.frameImageLimit,
    ),
    true,
  );
});

test("one function assigns persisted reference roles from canvas slots", () => {
  const settings = {
    videoMode: "first-last" as const,
    firstFrameNodeId: "first",
    lastFrameNodeId: "last",
  };
  assert.equal(
    canvasReferenceRole(
      { videoMode: "continuation" },
      "video",
      { binding: "follow_current", source: { id: "clip" } },
    ),
    "continuation",
  );
  assert.equal(
    canvasReferenceRole(
      { videoMode: "continuation" },
      "image",
      { binding: "follow_current", source: { id: "still" } },
    ),
    "reference",
  );
  assert.equal(
    canvasReferenceRole(settings, "image", {
      binding: "follow_current",
      source: { id: "first" },
    }),
    "first_frame",
  );
  assert.equal(
    canvasReferenceRole(
      { videoMode: "first-last" },
      "image",
      { binding: "pinned", role: "last_frame", source: { assetId: "asset" } },
    ),
    "last_frame",
  );
  assert.equal(
    canvasReferenceRole(settings, "text", {
      binding: "follow_current",
      source: { id: "note" },
    }),
    "reference",
  );
});


test("fractional video duration follows the published capability", () => {
  assert.equal(durationMatches(6.583333, [4, 15], true), true);
  assert.equal(durationMatches(6.583333, [4, 15]), false);
  assert.equal(durationMatches(15.001, [4, 15], true), false);
  assert.deepEqual(resolutionChoices({
    kind: "video", videoMode: "reference", hasImageReference: false,
    imageOutputs: [], outputResolutions: ["480P"], referenceImageResolutions: null,
    durationSeconds: 6.583333, fractionalDuration: true,
    capabilityOutputs: [{ resolution: "480P", durations: [4, 15] }],
  }), ["auto", "480P"]);
});

test("HappyWan controls round-trip through saved canvas settings", () => {
  const settings = {
    ...DEFAULT_SETTINGS, mode: "video" as const, videoMode: "extend" as const,
    videoAutoDuration: true, videoOutputFormat: "mov" as const, returnLastFrame: true,
  };
  assert.equal(isGenerationSettings(settings), true);
  assert.deepEqual(copyGenerationSettings(settings), settings);
});

test("extended video prompt limits do not change the default chat limit", () => {
  const text = "x".repeat(52_000);
  assert.equal(validContent([{ type: "text", text }]), false);
  assert.equal(validContent([{ type: "text", text }], RULE_FACTS.videoPromptMaxLength), true);
  assert.equal(validContent([{ type: "text", text: text + "x" }], RULE_FACTS.videoPromptMaxLength), false);
});
