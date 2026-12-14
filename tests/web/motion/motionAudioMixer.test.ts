import assert from "node:assert/strict";
import test from "node:test";
import { compileMotionPreviewAudioPlan } from "../../../apps/web/src/features/motion/motionAudioMixer.ts";
import type { MotionInputData } from "../../../apps/web/src/features/motion/motionPresets.ts";
import {
  mergeWebDocOverrides,
  parseClipElementBase,
  resolveClipMediaChoiceIndex,
  type ClipElementLike,
  type MotionWebClipOverride,
} from "../../../apps/web/src/features/motion/motionWebDoc.ts";

function makeClipElement(
  tagName: string,
  attrs: Record<string, string>,
  nestedMedia: ClipElementLike[] = [],
): ClipElementLike {
  return {
    tagName,
    textContent: "",
    children: nestedMedia.map((child) => ({
      tagName: child.tagName,
      classList: { contains: () => false },
    })),
    getAttribute(name: string) {
      return Object.prototype.hasOwnProperty.call(attrs, name) ? attrs[name] : null;
    },
    hasAttribute(name: string) {
      return Object.prototype.hasOwnProperty.call(attrs, name);
    },
    querySelector(selectors: string) {
      for (const child of nestedMedia) {
        const tag = child.tagName.toLowerCase();
        if (
          selectors.includes("video[data-media-slot]") &&
          tag === "video" &&
          (child.hasAttribute("data-media-slot") || child.hasAttribute("data-media-index"))
        ) {
          return child;
        }
        if (
          selectors.includes("img[data-media-slot]") &&
          tag === "img" &&
          (child.hasAttribute("data-media-slot") || child.hasAttribute("data-media-index"))
        ) {
          return child;
        }
        if (selectors === "video" && tag === "video") {
          return child;
        }
        if (selectors === "img" && tag === "img") {
          return child;
        }
      }
      return null;
    },
  };
}

function makeVideoInput(id: string, title: string, src: string): MotionInputData {
  return {
    id,
    resource: {
      id,
      kind: "video",
      title,
      src,
    },
  };
}

function makeAudioInput(id: string, title: string, src: string): MotionInputData {
  return {
    id,
    resource: {
      id,
      kind: "audio",
      title,
      src,
    },
  };
}

test("parseClipElementBase and compileMotionPreviewAudioPlan resolve data-media-slot, overrides, and inline videos accurately", () => {
  const slotClipBase = parseClipElementBase(
    makeClipElement(
      "div",
      {
        "data-clip-id": "slot-vid",
        "data-track": "video",
        "data-start": "0.5",
        "data-end": "3.0",
        "data-media-offset": "1.25",
      },
      [makeClipElement("video", { "data-media-slot": "motion-asset-2" })],
    ),
    0,
  );
  const inlineVideoBase = parseClipElementBase(
    makeClipElement("video", {
      "data-clip-id": "inline-vid",
      "data-start": "0",
      "data-end": "4.0",
      src: "data:video/mp4;base64,AAAA",
    }),
    1,
  );
  const missingSlotBase = parseClipElementBase(
    makeClipElement("video", {
      "data-clip-id": "missing-slot-vid",
      "data-media-slot": "motion-asset-missing",
      "data-start": "0",
      "data-end": "4.0",
    }),
    2,
  );
  const indexedVideoBase = parseClipElementBase(
    makeClipElement("video", {
      "data-clip-id": "idx-vid",
      "data-media-index": "0",
      "data-start": "1.0",
      "data-end": "2.5",
    }),
    3,
  );

  assert.ok(slotClipBase);
  assert.ok(inlineVideoBase);
  assert.ok(missingSlotBase);
  assert.ok(indexedVideoBase);

  assert.equal(slotClipBase.rawMediaSlot, "motion-asset-2");
  assert.equal(slotClipBase.rawMediaIndex, undefined);
  assert.equal(inlineVideoBase.rawMediaSlot, undefined);
  assert.equal(inlineVideoBase.rawMediaIndex, undefined);
  assert.equal(indexedVideoBase.rawMediaIndex, 0);

  const connectedVideos = [
    makeVideoInput("motion-asset-1", "Intro A", "/assets/vid-a.mp4"),
    makeVideoInput("motion-asset-2", "Intro B", "/assets/vid-b.mp4"),
  ];
  const connectedAudios = [makeAudioInput("bgm-1", "Warm Pad", "/assets/bgm.wav")];

  const baseMerged = mergeWebDocOverrides(
    [slotClipBase, inlineVideoBase, missingSlotBase, indexedVideoBase],
    {},
    4.0,
  );
  assert.equal(resolveClipMediaChoiceIndex(baseMerged[0], connectedVideos), 1);
  assert.equal(resolveClipMediaChoiceIndex(baseMerged[1], connectedVideos), undefined);
  assert.equal(resolveClipMediaChoiceIndex(baseMerged[2], connectedVideos), undefined);
  assert.equal(resolveClipMediaChoiceIndex(baseMerged[3], connectedVideos), 0);

  const basePlan = compileMotionPreviewAudioPlan({
    clips: baseMerged,
    connectedVideos,
    connectedAudios,
    duration: 4.0,
    audioVolume: 0.65,
    videoAudioVolume: 0.45,
  });

  assert.deepEqual(basePlan, [
    {
      key: "bgm:bgm-1",
      kind: "audio",
      src: "/assets/bgm.wav",
      start: 0,
      end: 4.0,
      sourceIn: 0,
      volume: 0.65,
      loop: true,
    },
    {
      key: "vid:slot-vid",
      kind: "video",
      src: "/assets/vid-b.mp4",
      start: 0.5,
      end: 3.0,
      sourceIn: 1.25,
      volume: 0.45,
      loop: false,
    },
    {
      key: "vid:idx-vid",
      kind: "video",
      src: "/assets/vid-a.mp4",
      start: 1.0,
      end: 2.5,
      sourceIn: 0,
      volume: 0.45,
      loop: false,
    },
  ]);

  const overrides: Record<string, MotionWebClipOverride> = {
    "slot-vid": { mediaIndex: 0 },
    "inline-vid": { mediaIndex: 1 },
    "idx-vid": { hidden: true },
  };
  const overriddenClips = mergeWebDocOverrides(
    [slotClipBase, inlineVideoBase, missingSlotBase, indexedVideoBase],
    overrides,
    4.0,
  );
  assert.equal(overriddenClips[0].mediaSlot, undefined);
  assert.equal(overriddenClips[0].mediaIndex, 0);
  assert.equal(resolveClipMediaChoiceIndex(overriddenClips[0], connectedVideos), 0);
  assert.equal(resolveClipMediaChoiceIndex(overriddenClips[1], connectedVideos), 1);

  const overriddenPlan = compileMotionPreviewAudioPlan({
    clips: overriddenClips,
    connectedVideos,
    connectedAudios,
    duration: 4.0,
    audioVolume: 0,
    videoAudioVolume: 0.8,
  });
  assert.deepEqual(overriddenPlan, [
    {
      key: "vid:slot-vid",
      kind: "video",
      src: "/assets/vid-a.mp4",
      start: 0.5,
      end: 3.0,
      sourceIn: 1.25,
      volume: 0.8,
      loop: false,
    },
    {
      key: "vid:inline-vid",
      kind: "video",
      src: "/assets/vid-b.mp4",
      start: 0,
      end: 4.0,
      sourceIn: 0,
      volume: 0.8,
      loop: false,
    },
  ]);
});
