import { backendAspectRatios, type ModelConfig } from "../../../apps/web/src/backend/rules.ts";
import { getNodeGenerationSettings } from "../../../apps/web/src/features/canvas/generationSettings.ts";
import test from "node:test";
import assert from "node:assert/strict";
import {
  applyCommand,
  createDocument,
  createNode,
  type CanvasDocument,
} from "../../../apps/web/src/features/providers/model.ts";
import {
  generationDefaults,
  generationActiveReferences,
  generationBlocker,
} from "../../../apps/web/src/features/canvas/generationCatalog.ts";
import { createHistory, recordChange, undo } from "../../../apps/web/src/features/canvas/history.ts";
import { parseDocument, serializeDocument } from "../../../apps/web/src/features/canvas/storage.ts";
import { referenceIssue } from "../../../apps/web/src/features/canvas/connectionPolicy.ts";
import {
  initializeConnectedFrames,
  modelFrameCapabilities,
} from "../../../apps/web/src/features/canvas/frameReferences.ts";

const image = () =>
  createNode("image", undefined, {
    src: "data:image/png;base64,fixture",
    assetState: "ready",
  });
const video = (backend = false) =>
  createNode("video", undefined, {
    settings: {
      ...generationDefaults("video"),
      videoMode: "first-last",
      ...(backend ? { modelConfigId: crypto.randomUUID() } : {}),
    },
  });
const connect = (doc: CanvasDocument, source: string, target: string) =>
  applyCommand(doc, {
    type: "add-edge",
    edge: { id: crypto.randomUUID(), source, target },
  });

test("image connections fill first/last slots atomically, reject a third input and undo together", () => {
  const a = image(),
    b = image(),
    c = image(),
    target = video();
  const initial = { ...createDocument(), nodes: [a, b, c, target] };
  const first = connect(initial, a.id, target.id),
    second = connect(first, b.id, target.id);
  const settings = second.nodes.at(-1)!.data.settings!;
  assert.equal(settings.firstFrameNodeId, a.id);
  assert.equal(settings.lastFrameNodeId, b.id);
  assert.deepEqual(
    generationActiveReferences(settings, [a, b]).map((ref) => [
      ref.node.id,
      ref.role,
    ]),
    [
      [a.id, "firstFrame"],
      [b.id, "lastFrame"],
    ],
  );
  assert.equal(
    referenceIssue(second, c.id, target.id),
    "frame_capacity_exceeded",
  );
  assert.equal(connect(second, c.id, target.id), second);
  assert.deepEqual(
    undo(recordChange(createHistory(first), second)).present,
    first,
  );
  assert.equal(
    referenceIssue(
      {
        ...second,
        edges: [
          ...second.edges,
          {
            id: "result",
            source: c.id,
            target: target.id,
            intent: "post_edit_result",
          },
        ],
      },
      c.id,
      target.id,
    ),
    "frame_capacity_exceeded",
  );
  const saved = serializeDocument(second);
  assert.ok(saved.ok);
  if (saved.ok) {
    const parsed = parseDocument(saved.value);
    assert.ok(parsed.ok);
    if (parsed.ok)
      assert.deepEqual(parsed.value.nodes.at(-1)!.data.settings, settings);
  }
});

test("switching mode fills connected images while explicit selection and clearing stay intact", () => {
  const a = image(),
    b = image(),
    target = video();
  target.data.settings!.videoMode = "reference";
  let doc = connect(
    connect({ ...createDocument(), nodes: [a, b, target] }, a.id, target.id),
    b.id,
    target.id,
  );
  doc = applyCommand(doc, {
    type: "update-node",
    id: target.id,
    patch: {
      data: {
        settings: {
          ...target.data.settings!,
          videoMode: "first-last",
          firstFrameNodeId: b.id,
        },
      },
    },
  });
  let current = doc.nodes.at(-1)!;
  assert.equal(current.data.settings!.firstFrameNodeId, b.id);
  assert.equal(current.data.settings!.lastFrameNodeId, a.id);
  doc = applyCommand(doc, {
    type: "update-node",
    id: target.id,
    patch: {
      data: {
        settings: { ...current.data.settings!, firstFrameNodeId: undefined },
      },
    },
  });
  current = doc.nodes.at(-1)!;
  assert.equal(current.data.settings!.firstFrameNodeId, undefined);
  const edited = applyCommand(doc, {
    type: "update-node",
    id: target.id,
    patch: { data: { prompt: "more instructions" } },
  });
  assert.equal(edited.nodes.at(-1)!.data.settings!.firstFrameNodeId, undefined);
  const removed = applyCommand(edited, {
    type: "remove-edges",
    ids: [edited.edges[0]!.id],
  });
  assert.equal(removed.nodes.at(-1)!.data.settings!.lastFrameNodeId, undefined);
});

test("existing frame-mode documents pick up connected images once and preserve explicit clearing on reopen", () => {
  const a = image(),
    b = image(),
    target = video();
  const original = {
    ...createDocument(),
    nodes: [a, b, target],
    edges: [
      { id: "a", source: a.id, target: target.id },
      { id: "b", source: b.id, target: target.id },
    ],
  };
  const opened = initializeConnectedFrames(original);
  assert.equal(opened.nodes.at(-1)!.data.settings!.firstFrameNodeId, a.id);
  assert.equal(opened.nodes.at(-1)!.data.settings!.lastFrameNodeId, b.id);
  const current = opened.nodes.at(-1)!;
  const cleared = applyCommand(opened, {
    type: "update-node",
    id: target.id,
    patch: {
      data: {
        settings: { ...current.data.settings!, firstFrameNodeId: undefined },
      },
    },
  });
  const saved = serializeDocument(cleared);
  assert.ok(saved.ok);
  if (saved.ok) {
    const parsed = parseDocument(saved.value);
    assert.ok(parsed.ok);
    if (parsed.ok) {
      const reopened = initializeConnectedFrames(parsed.value);
      assert.equal(
        reopened.nodes.at(-1)!.data.settings!.firstFrameNodeId,
        undefined,
      );
      assert.equal(reopened.nodes.at(-1)!.data.settings!.lastFrameNodeId, b.id);
    }
  }
  assert.equal(
    original.nodes.at(-1)!.data.settings!.firstFrameNodeId,
    undefined,
  );
});

test("first-frame-only adapters fill the first slot without creating an unsupported tail", () => {
  const a = image(),
    b = image(),
    target = video(true);
  const doc = connect(
    connect({ ...createDocument(), nodes: [a, b, target] }, a.id, target.id),
    b.id,
    target.id,
  );
  assert.equal(doc.nodes.at(-1)!.data.settings!.firstFrameNodeId, a.id);
  assert.equal(doc.nodes.at(-1)!.data.settings!.lastFrameNodeId, undefined);
});

test("configured models that declare a last frame fill both slots in edge order", () => {
  const a = image(),
    b = image(),
    target = video(true);
  const configId = target.data.settings!.modelConfigId!;
  const frames = modelFrameCapabilities([
    {
      id: configId,
      inputRules: { frameRoles: ["first_frame", "last_frame"] },
    } as never,
  ]);
  let doc: CanvasDocument = { ...createDocument(), nodes: [a, b, target] };
  for (const source of [a, b])
    doc = applyCommand(
      doc,
      {
        type: "add-edge",
        edge: { id: crypto.randomUUID(), source: source.id, target: target.id },
      },
      frames,
    );
  const settings = doc.nodes.at(-1)!.data.settings!;
  assert.equal(settings.firstFrameNodeId, a.id);
  assert.equal(settings.lastFrameNodeId, b.id);
});

test("frame capabilities reach slots filled by a batch or a switch to first-last mode", () => {
  const a = image(),
    b = image(),
    target = video(true);
  target.data.settings!.videoMode = "reference";
  const configId = target.data.settings!.modelConfigId!;
  const frames = modelFrameCapabilities([
    {
      id: configId,
      inputRules: { frameRoles: ["first_frame", "last_frame"] },
    } as never,
  ]);
  const edges = [a, b].map((source) => ({
    type: "add-edge" as const,
    edge: { id: crypto.randomUUID(), source: source.id, target: target.id },
  }));
  let doc = applyCommand(
    { ...createDocument(), nodes: [a, b, target] },
    { type: "batch", commands: edges },
    frames,
  );
  doc = applyCommand(
    doc,
    {
      type: "update-node",
      id: target.id,
      patch: {
        data: {
          settings: { ...target.data.settings!, videoMode: "first-last" },
        },
      },
    },
    frames,
  );
  const settings = doc.nodes.at(-1)!.data.settings!;
  assert.equal(settings.firstFrameNodeId, a.id);
  assert.equal(settings.lastFrameNodeId, b.id);
});

test("unknown or first-frame-only configured models never receive a last frame", () => {
  const target = video(true);
  const settings = target.data.settings!;
  assert.equal(modelFrameCapabilities([]).supportsLastFrame(settings), false);
  assert.equal(
    modelFrameCapabilities([
      {
        id: settings.modelConfigId!,
        inputRules: { frameRoles: ["first_frame"] },
      } as never,
    ]).supportsLastFrame(settings),
    false,
  );
  assert.equal(
    modelFrameCapabilities([]).supportsLastFrame({
      ...settings,
      modelConfigId: undefined,
    }),
    true,
  );
});

test("over-limit reference mode cannot switch to frames or submit a legacy over-limit draft", () => {
  const images = [image(), image(), image()],
    target = video();
  target.data.settings!.videoMode = "reference";
  let doc = { ...createDocument(), nodes: [...images, target] };
  for (const source of images) doc = connect(doc, source.id, target.id);
  const settings = {
    ...target.data.settings!,
    videoMode: "first-last" as const,
  };
  assert.equal(
    applyCommand(doc, {
      type: "update-node",
      id: target.id,
      patch: { data: { settings } },
    }),
    doc,
  );
  assert.match(generationBlocker(settings, images)!, /最多连接 2/);
  const removed = applyCommand(doc, {
    type: "remove-edges",
    ids: [doc.edges.at(-1)!.id],
  });
  const switched = applyCommand(removed, {
    type: "update-node",
    id: target.id,
    patch: { data: { settings } },
  });
  assert.equal(
    switched.nodes.at(-1)!.data.settings!.firstFrameNodeId,
    images[0]!.id,
  );
  assert.equal(
    switched.nodes.at(-1)!.data.settings!.lastFrameNodeId,
    images[1]!.id,
  );
});

test("Prime normalizes UHD and DCI on frame connection and reload, including Auto at 4K", () => {
  const source = image();
  const target = video(true);
  const initial = target.data.settings!;
  const config = {
    id: initial.modelConfigId!, kind: "video", modelId: "happywan-prime", protocol: "happywan_video",
    inputRules: {
      profile: "happywan", frameRoles: ["first_frame", "last_frame"], videoModes: ["first_frame"],
      aspectRatios: ["16:9", "9:16"], aspectRatiosByResolution: { "4K": ["16:9", "17:9", "9:16"] },
      frameAspectRatiosByResolution: { "4K": ["9:16"] },
      videoCapabilities: { defaultResolution: "4K", outputs: [] },
    },
  } as unknown as ModelConfig;
  const frames = modelFrameCapabilities([config]);
  for (const resolution of ["4K", "auto", "1080P"]) {
    for (const aspectRatio of ["16:9", "17:9", "9:16"]) {
      const settings = { ...initial, resolution, aspectRatio };
      const fourK = resolution !== "1080P";
      assert.equal(backendAspectRatios(settings, config).includes("17:9"), fourK);
      if (!fourK && aspectRatio === "17:9") continue;
      const node = { ...target, data: { ...target.data, settings } };
      const doc = applyCommand({ ...createDocument(), nodes: [source, node] }, {
        type: "add-edge", edge: { id: crypto.randomUUID(), source: source.id, target: node.id },
      }, frames);
      const connected = doc.nodes.at(-1)!.data.settings!;
      const expected = fourK && aspectRatio !== "9:16" ? "auto" : aspectRatio;
      assert.equal(connected.firstFrameNodeId, source.id);
      assert.equal(connected.aspectRatio, expected);
      assert.equal(backendAspectRatios(connected, config).includes("16:9"), !fourK);
      node.data.settings = { ...settings, lastFrameNodeId: source.id };
      assert.equal(getNodeGenerationSettings(node, [config]).aspectRatio, expected);
    }
  }
});
