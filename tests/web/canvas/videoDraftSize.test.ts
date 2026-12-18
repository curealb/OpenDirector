import assert from "node:assert/strict";
import test from "node:test";
import type { ProjectSnapshot } from "../../../apps/web/src/contracts/generated.ts";
import { GENERATION_RATIOS } from "../../../apps/web/src/features/canvas/generationCatalog.ts";
import { videoDraftSize } from "../../../apps/web/src/features/canvas/videoDraftSize.ts";
import { createNode } from "../../../apps/web/src/features/providers/model.ts";

const draft = {
  ...createNode("video", { x: 12, y: 24 }),
  width: 240,
  height: 160,
};

function snapshot(jobs: unknown[] = []) {
  return {
    canvasItems: [
      {
        id: draft.id,
        binding: { role: "generation", objectRef: { id: "spec" } },
      },
    ],
    generationSpecs: [{ id: "spec", currentResultId: null }],
    jobs,
  } as unknown as ProjectSnapshot;
}

test("an unsubmitted video keeps its long edge through repeated ratio picks", () => {
  let node = draft;
  const project = snapshot([
    { originItemId: "other", inputSnapshot: { spec: { id: "other" } } },
  ]);
  for (const ratio of GENERATION_RATIOS) {
    const size = videoDraftSize(node, ratio, project);
    assert.ok(size);
    const [w, h] = ratio.split(":").map(Number);
    assert.equal(Math.max(size.width, size.height), 240);
    assert.ok(Math.abs(size.width / size.height - w! / h!) < 1e-9);
    node = { ...node, ...size };
  }
  assert.deepEqual(videoDraftSize(node, "auto", project), {
    width: 240,
    height: 135,
  });
});

test("video content and any submission history protect the frame size", () => {
  for (const job of [
    {
      originItemId: draft.id,
      status: "cancelled",
      inputSnapshot: { spec: { id: "old" } },
    },
    {
      originItemId: null,
      status: "succeeded",
      inputSnapshot: { spec: { id: "spec" } },
    },
  ]) {
    assert.equal(videoDraftSize(draft, "1:1", snapshot([job])), undefined);
  }
  for (const data of [{ src: "clip.mp4" }, { backendAssetId: "missing" }]) {
    const node = { ...draft, data: { ...draft.data, ...data } };
    assert.equal(videoDraftSize(node, "1:1", snapshot()), undefined);
  }
});
