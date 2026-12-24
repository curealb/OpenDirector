import assert from "node:assert/strict";
import test from "node:test";
import { generationDefaults } from "../../../apps/web/src/features/canvas/generationCatalog.ts";
import {
  applyRecoveredGenerationResults,
  mergeGenerationJobs,
  parseGenerationJob,
  type GenerationJob,
  toolProvenanceEdges,
} from "../../../apps/web/src/features/canvas/generationHistory.ts";
import { createHistory, recordChange, undo } from "../../../apps/web/src/features/canvas/history.ts";
import {
  appendLinkedMediaResults,
  applyGenerationResults,
  type LinkedMediaResult,
  captureEditorSource,
  appendPendingResult,
  appendPresetGeneration,
  fillPendingResult,
  pendingResultNode,
  removePendingResult,
  placeToolResults,
  toolResultsPlaced,
} from "../../../apps/web/src/features/canvas/linkedResults.ts";
import { createDocument, createNode, canAddReference } from "../../../apps/web/src/features/providers/model.ts";
import { parseDocument, serializeDocument } from "../../../apps/web/src/features/canvas/storage.ts";
import { absolutePosition } from "../../../apps/web/src/features/canvas/geometry.ts";
import { createLocalStage } from "../../../apps/web/src/features/media-tools/stageDocument.ts";
import {
  GENERATION_LIVENESS_KEYS,
  GENERATION_STALE_MS,
  generationActivities,
  generationLabelKey,
  generationLiveness,
  jobActivities,
  generationPhase,
} from "../../../apps/web/src/features/canvas/generationActivity.ts";
import {
  estimatedProgress,
  expectedDuration,
  recordDuration,
} from "../../../apps/web/src/features/canvas/generationDurations.ts";
import {
  MAX_CREATION_RIPPLES,
  canvasDotGrid,
  creationRippleTracker,
  creationRipples,
  drawRippleFrame,
  fieldDots,
  outlineDistance,
  rippleField,
  trackCreatedNodes,
  waveIntensity,
} from "../../../apps/web/src/features/canvas/creationRipples.ts";

// Canvas Generation Results
{
  function fixture(kind: "image" | "video" | "audio" = "video") {
    const group = createNode("group", { x: 500, y: 100 });
    const reference = createNode("text", { x: 10, y: 20 }, { text: "山间日出" });
    const source = {
      ...createNode(
        kind,
        { x: 80, y: 90 },
        {
          title: "自定义名称",
          prompt: "山间日出",
          settings: { ...generationDefaults(kind), prompt: "山间日出" },
        },
      ),
      parentId: group.id,
    };
    const document = {
      ...createDocument(),
      nodes: [group, reference, source],
      edges: [{ id: "reference", source: reference.id, target: source.id }],
    };
    const origin = {
      documentId: document.id,
      nodeId: source.id,
      kind,
      src: source.data.src,
    };
    const output: LinkedMediaResult = {
      kind,
      title: "provider-output",
      src: `data:${kind}/${kind === "video" ? "mp4" : kind === "audio" ? "wav" : "png"};base64,YQ==`,
      mimeType: `${kind}/${kind === "video" ? "mp4" : kind === "audio" ? "wav" : "png"}`,
      media: { width: 1280, height: 720, durationSeconds: 5 },
    };
    return { document, source, origin, output };
  }

  for (const kind of ["image", "video", "audio"] as const)
    test(`${kind} generation preserves graph, position and request while adopting media dimensions`, () => {
      const { document, source, origin, output } = fixture(kind);
      const result = applyGenerationResults(document, origin, [output]);
      assert.equal(
        result.document.nodes.find((node) => node.id === source.id)?.data
          .mediaRole,
        "generation",
      );
      assert.equal(result.error, undefined);
      assert.deepEqual(result.ids, [source.id]);
      assert.equal(result.document.nodes.length, document.nodes.length);
      assert.equal(result.document.edges, document.edges);
      const updated = result.document.nodes.find(
        (node) => node.id === source.id,
      )!;
      assert.deepEqual(updated.position, source.position);
      assert.equal(updated.parentId, source.parentId);
      assert.equal(updated.locked, source.locked);
      if (kind !== "audio")
        assert.ok(Math.abs(updated.width / updated.height - 1280 / 720) < 0.01);
      assert.equal(updated.data.title, source.data.title);
      assert.deepEqual(updated.data.settings, source.data.settings);
      assert.equal(updated.data.src, output.src);
      assert.deepEqual(updated.data.media, output.media);
      const serialized = serializeDocument(result.document);
      assert.equal(serialized.ok, true);
      if (!serialized.ok) return;
      const restored = parseDocument(serialized.value);
      assert.equal(restored.ok, true);
      if (restored.ok)
        assert.equal(restored.value.nodes.at(-1)!.data.src, output.src);
      assert.deepEqual(
        undo(recordChange(createHistory(document), result.document)).present,
        document,
      );
    });

  test("Canvas Generation Results — fixture", () => {
    // new generation uses the media replacement boundary and drops obsolete layer and task data
    {
      const { document, source, origin, output } = fixture("image");
      source.data.src = "data:image/png;base64,b2xk";
      source.data.media = { width: 100, height: 200 };
      source.data.layers = { schemaVersion: 1 } as never;
      source.data.taskDraft = { id: "old-tool-task" } as never;
      const next = applyGenerationResults(
        document,
        { ...origin, src: source.data.src },
        [{ ...output, media: undefined }],
      );
      const data = next.document.nodes.at(-1)!.data;
      assert.equal(data.src, output.src);
      assert.equal(data.layers, undefined);
      assert.equal(data.taskDraft, undefined);
      assert.equal(data.media, undefined);
    }
    // additional batch results stay independent whichever request completes first
    {
      for (const extraFirst of [false, true]) {
        const { document, source, origin, output } = fixture();
        const extra = { ...output, src: "data:video/mp4;base64,Yg==" };
        const first = applyGenerationResults(
          document,
          origin,
          [extraFirst ? extra : output],
          extraFirst ? "additional" : "replace",
        );
        const second = applyGenerationResults(
          first.document,
          origin,
          [extraFirst ? output : extra],
          extraFirst ? "replace" : "additional",
        );
        assert.equal(second.error, undefined);
        assert.equal(second.document.nodes.length, document.nodes.length + 1);
        assert.equal(second.document.edges, document.edges);
        assert.equal(
          second.document.nodes.find((node) => node.id === source.id)!.data.src,
          output.src,
        );
        assert.equal(second.document.nodes.at(-1)!.data.src, extra.src);
        assert.deepEqual(
          second.document.nodes.at(-1)!.data.settings,
          source.data.settings,
        );
      }
    }
    // late replacements preserve changed, deleted, locked and different-project targets
    {
      const { document, source, origin, output } = fixture();
      for (const changed of [
        { ...document, id: "different-project" },
        {
          ...document,
          nodes: document.nodes.filter((node) => node.id !== source.id),
        },
        {
          ...document,
          nodes: document.nodes.map((node) =>
            node.id === source.id
              ? { ...node, data: { ...node.data, src: "changed" } }
              : node,
          ),
        },
        {
          ...document,
          nodes: document.nodes.map((node) =>
            node.id === source.id ? { ...node, locked: true } : node,
          ),
        },
        {
          ...document,
          nodes: document.nodes.map((node) =>
            node.id === source.parentId ? { ...node, locked: true } : node,
          ),
        },
      ]) {
        const result = applyGenerationResults(changed, origin, [output]);
        assert.equal(result.document, changed);
        assert.deepEqual(result.ids, []);
        assert.ok(result.error);
      }
      assert.ok(
        applyGenerationResults(document, origin, [{ ...output, kind: "audio" }])
          .error,
      );
    }
    // reopened tasks preserve replacement ownership while assistant and explicit edits still create outputs
    {
      const { document, source, origin, output } = fixture();
      const job: GenerationJob = parseGenerationJob({
        id: "job",
        taskId: "owned-task",
        nodeId: source.id,
        title: "生成视频",
        time: "12:00",
        status: "interrupted",
        resultSource: origin,
        resultMode: "replace",
      });
      const recovered = applyRecoveredGenerationResults(
        document,
        [
          { taskId: "owned-task", output },
          {
            taskId: "assistant-task",
            output: { kind: "text", title: "助手回复", text: "content" },
          },
        ],
        [job],
      );
      assert.equal(recovered.document.nodes.length, document.nodes.length + 1);
      assert.deepEqual(recovered.placements[0]!.ids, [source.id]);
      assert.equal(recovered.document.edges, document.edges);
      const edited = appendLinkedMediaResults(
        recovered.document,
        { ...origin, src: output.src },
        [output],
      );
      assert.equal(
        edited.document.nodes.length,
        recovered.document.nodes.length + 1,
      );
      assert.equal(edited.document.edges.at(-1)!.source, source.id);
      assert.equal(edited.document.edges.at(-1)!.intent, "post_edit_result");
      assert.throws(() =>
        parseGenerationJob({
          ...job,
          resultSource: { ...origin, nodeId: "another" },
        }),
      );
      assert.throws(() => parseGenerationJob({ ...job, resultMode: "unknown" }));
    }
  });

  test("history hydration preserves placement ownership and newer in-memory updates", () => {
    const { document, source, origin, output } = fixture();
    const saved: GenerationJob = {
      id: "owned",
      nodeId: source.id,
      taskId: "task",
      title: "saved",
      time: "12:00",
      status: "interrupted",
      createdAt: 1,
      resultSource: origin,
      resultMode: "replace",
    };
    const live: GenerationJob = {
      ...saved,
      status: "succeeded",
      outputs: [output],
    };
    const unrelated: GenerationJob = {
      id: "new",
      nodeId: "other",
      title: "new",
      time: "12:01",
      status: "draft",
      createdAt: 2,
    };
    const hydrated = mergeGenerationJobs([saved], [unrelated, live]);
    assert.deepEqual(
      hydrated.map((job) => job.id),
      ["new", "owned"],
    );
    assert.equal(hydrated[1], live);
    assert.deepEqual(hydrated[1]!.resultSource, origin);
    assert.equal(
      applyRecoveredGenerationResults(
        document,
        [{ taskId: "task", output }],
        hydrated,
      ).document.nodes.length,
      document.nodes.length,
    );
    const changed = {
      ...document,
      nodes: document.nodes.map((node) =>
        node.id === source.id ? { ...node, locked: true } : node,
      ),
    };
    const deferred = applyRecoveredGenerationResults(
      changed,
      [{ taskId: "task", output }],
      hydrated,
    );
    assert.equal(deferred.document, changed);
    assert.deepEqual(deferred.ids, []);
    assert.equal(deferred.placements[0]!.output, output);
    assert.match(deferred.placements[0]!.error!, /锁定/);
  });
}

// Canvas Linked Results
{
  const outputs: LinkedMediaResult[] = [
    {
      kind: "image",
      src: "data:image/png;base64,YQ==",
      mimeType: "image/png",
      title: "裁剪结果",
      media: { width: 1024, height: 512 },
    },
    {
      kind: "audio",
      src: "data:audio/wav;base64,YQ==",
      mimeType: "audio/wav",
      title: "提取音轨",
      media: { durationSeconds: 4 },
    },
  ];

  test("Canvas Linked Results — createNode / createDocument", () => {
    // recovered tool output identities prevent duplicate and partially repeated placement
    {
      const source = createNode("image", { x: 0, y: 0 }, { src: "source" });
      const document = { ...createDocument(), nodes: [source] };
      const origin = {
        documentId: document.id,
        nodeId: source.id,
        kind: source.type,
        src: source.data.src,
      };
      const ids = [crypto.randomUUID(), crypto.randomUUID()];
      const first = appendLinkedMediaResults(
        document,
        origin,
        outputs.slice(0, 1),
        undefined,
        ids.slice(0, 1),
      );
      const recovered = appendLinkedMediaResults(
        first.document,
        origin,
        outputs,
        undefined,
        ids,
      );
      assert.deepEqual(recovered.ids, [ids[1]]);
      const again = appendLinkedMediaResults(
        recovered.document,
        origin,
        outputs,
        undefined,
        ids,
      );
      assert.deepEqual(again.ids, []);
      assert.equal(again.document, recovered.document);
      assert.deepEqual(
        recovered.document.nodes.map((node) => node.id),
        [source.id, ...ids],
      );
      assert.deepEqual(
        recovered.document.edges.map((edge) => edge.target),
        ids,
      );
      assert.ok(
        appendLinkedMediaResults(document, origin, outputs, undefined, [ids[0]!])
          .error,
      );
    }
    // tool provenance is projected from history without duplicating saved edges or revealing hidden results
    {
      const source = createNode("image", { x: 0, y: 0 });
      const result = createNode("image", { x: 400, y: 0 });
      const document = { ...createDocument(), nodes: [source, result] };
      const job: GenerationJob = {
        id: "tool-task",
        taskId: "tool-task",
        nodeId: source.id,
        title: "outpaint",
        time: "",
        status: "succeeded",
        toolTask: { placement: "placed", outputIds: [result.id] },
      };
      const edges = toolProvenanceEdges([job], document);
      assert.equal(edges.length, 1);
      assert.equal(edges[0]!.intent, "post_edit_result");
      assert.deepEqual(toolProvenanceEdges([job], { ...document, edges }), []);
      assert.deepEqual(
        toolProvenanceEdges([job], { ...document, nodes: [source] }),
        [],
      );
      for (const status of ["failed", "cancelled", "interrupted"] as const) {
        const failed = {
          ...job,
          status,
          targetNodeId: result.id,
          toolTask: { placement: "unplaced" as const, outputIds: [] },
        };
        assert.deepEqual(toolProvenanceEdges([failed, failed], document), edges);
        const replaced = { ...result, data: { ...result.data, src: "another-image.png" } };
        assert.deepEqual(toolProvenanceEdges([failed], { ...document, nodes: [source, replaced] }), []);
      }
      const submitting: GenerationJob = {
        ...job,
        status: "running",
        toolTask: undefined,
        targetNodeId: result.id,
        tool: { version: 1, tool: "outpaint", sourceNodeIds: [source.id], parameters: {} },
      };
      assert.deepEqual(toolProvenanceEdges([submitting], document), edges);
    }
    // mask composite history links each input to its pending and published result
    {
      const depth = createNode("video");
      const mask = createNode("video");
      const result = createNode("video");
      const document = { ...createDocument(), nodes: [depth, mask, result] };
      const running: GenerationJob = {
        id: "composite",
        nodeId: depth.id,
        title: "Mask composite",
        time: "",
        status: "running",
        targetNodeId: result.id,
        tool: {
          version: 1,
          tool: "video-mask-composite",
          sourceNodeIds: [depth.id, mask.id],
          parameters: { stretch: true },
        },
      };
      const edges = toolProvenanceEdges([running], document);
      assert.deepEqual(edges.map((edge) => [edge.source, edge.target]), [
        [depth.id, result.id], [mask.id, result.id],
      ]);
      const saved = { ...document, edges: [edges[0]!] };
      assert.deepEqual(toolProvenanceEdges([running], saved), [edges[1]]);

      const output: LinkedMediaResult = {
        kind: "video", title: "Composite", src: "blob:composite", mimeType: "video/mp4",
      };
      const completed: GenerationJob = {
        ...running,
        status: "succeeded",
        outputs: [output],
        toolTask: { placement: "placed", outputIds: [result.id] },
      };
      const published = { ...result, data: { ...result.data, src: output.src } };
      assert.deepEqual(
        toolProvenanceEdges([completed], { ...saved, nodes: [depth, mask, published] }),
        [edges[1]],
      );
      assert.deepEqual(toolProvenanceEdges([completed], saved), []);
    }
  });

  for (const kind of ["timeline", "external"] as const) {
    test(`${kind} renders can join the canvas without an original media URL`, () => {
      const source = createNode(kind);
      if (kind === "external") source.data.localStage = createLocalStage();
      const document = { ...createDocument(), nodes: [source] };
      const origin = captureEditorSource(document.id, source);
      const result = appendLinkedMediaResults(document, origin, [outputs[0]!]);
      assert.equal(result.error, undefined);
      assert.equal(result.ids.length, 1);
      assert.equal(result.document.nodes[0], source);
      assert.equal(result.document.edges[0]?.source, source.id);
      assert.equal(result.document.edges[0]?.intent, "post_edit_result");
      assert.deepEqual(
        undo(recordChange(createHistory(document), result.document)).present,
        document,
      );
      const changed = structuredClone(document);
      if (kind === "timeline") changed.nodes[0]!.data.timeline!.width += 32;
      else changed.nodes[0]!.data.localStage!.background = "#123456";
      for (const invalid of [
        changed,
        { ...document, id: "another-project" },
        { ...document, nodes: [] },
        { ...document, nodes: [{ ...source, locked: true }] },
        {
          ...document,
          nodes: [
            {
              ...source,
              data: { ...source.data, assetState: "missing" as const },
            },
          ],
        },
      ]) {
        const refused = appendLinkedMediaResults(invalid, origin, [outputs[0]!]);
        assert.equal(refused.document, invalid);
        assert.deepEqual(refused.ids, []);
        assert.ok(refused.error);
      }
      // Moving or renaming the composition does not change its rendered content.
      assert.equal(
        appendLinkedMediaResults(
          {
            ...document,
            nodes: [{ ...source, data: { ...source.data, title: "renamed" } }],
          },
          origin,
          [outputs[0]!],
        ).error,
        undefined,
      );
    });
  }

  test("repeated results avoid existing grouped media and other new outputs without moving sources", () => {
    const source = createNode("video", { x: 0, y: 0 }, { src: "original" });
    const group = createNode("group", { x: source.width + 100, y: 0 });
    const obstacle = {
      ...createNode("image", { x: 0, y: 0 }),
      parentId: group.id,
    };
    const original = { ...createDocument(), nodes: [source, group, obstacle] };
    const origin = {
      documentId: original.id,
      nodeId: source.id,
      kind: source.type,
      src: source.data.src,
    };
    const first = appendLinkedMediaResults(original, origin, outputs);
    const second = appendLinkedMediaResults(first.document, origin, outputs);
    assert.deepEqual(second.document.nodes.slice(0, 3), original.nodes);
    const media = second.document.nodes.filter((node) => node.type !== "group");
    for (let i = 0; i < media.length; i++) {
      for (const other of media.slice(i + 1)) {
        const node = media[i]!;
        const a = absolutePosition(node, second.document.nodes);
        const b = absolutePosition(other, second.document.nodes);
        assert.ok(
          a.x + node.width <= b.x ||
            b.x + other.width <= a.x ||
            a.y + node.height <= b.y ||
            b.y + other.height <= a.y,
        );
      }
    }
  });

  test("local results retain provenance and pixel metadata through save/restore, and undo as one operation", () => {
    const group = createNode("group", { x: 500, y: 300 });
    const source = {
      ...createNode(
        "video",
        { x: 30, y: 40 },
        { src: "data:video/mp4;base64,YQ==", title: "原素材" },
      ),
      parentId: group.id,
    };
    const document = { ...createDocument(), nodes: [group, source] };
    const result = appendLinkedMediaResults(
      document,
      {
        documentId: document.id,
        nodeId: source.id,
        kind: source.type,
        src: source.data.src,
      },
      outputs,
    );
    assert.equal(result.error, undefined);
    assert.equal(result.ids.length, 2);
    assert.equal(result.document.nodes[1], source);
    assert.equal(result.document.nodes[2]!.parentId, undefined);
    assert.deepEqual(result.document.nodes[2]!.position, {
      x: 530 + source.width + 100,
      y: 340,
    });
    assert.deepEqual(
      result.document.edges.map((edge) => edge.source),
      [source.id, source.id],
    );
    assert.deepEqual(
      result.document.edges.map((edge) => edge.target),
      result.ids,
    );
    const saved = serializeDocument(result.document);
    assert.equal(saved.ok, true);
    if (!saved.ok) return;
    const restored = parseDocument(saved.value);
    assert.equal(restored.ok, true);
    if (restored.ok) {
      assert.deepEqual(restored.value.nodes[2]!.data.media, {
        width: 1024,
        height: 512,
      });
      assert.deepEqual(restored.value.nodes[3]!.data.media, {
        durationSeconds: 4,
      });
    }
    assert.deepEqual(
      undo(recordChange(createHistory(document), result.document)).present,
      document,
    );
    assert.equal(document.nodes.length, 2);
  });

  test("late result imports do not enter another project, deleted source, or replaced media", () => {
    const source = createNode(
      "image",
      { x: 0, y: 0 },
      { src: "data:image/png;base64,b2xk" },
    );
    const document = { ...createDocument(), nodes: [source] };
    const origin = {
      documentId: document.id,
      nodeId: source.id,
      kind: source.type,
      src: source.data.src,
    };
    for (const changed of [
      { ...document, id: "another-project" },
      { ...document, nodes: [] },
      {
        ...document,
        nodes: [
          { ...createNode("video"), id: source.id, data: { ...source.data } },
        ],
      },
      {
        ...document,
        nodes: [
          {
            ...source,
            data: { ...source.data, src: "data:image/png;base64,bmV3" },
          },
        ],
      },
    ]) {
      const result = appendLinkedMediaResults(changed, origin, outputs);
      assert.equal(result.document, changed);
      assert.equal(result.ids.length, 0);
      assert.ok(result.error);
    }
    assert.equal(
      appendLinkedMediaResults(document, origin, []).document,
      document,
    );
  });
}

// Canvas Pending Results
{
  const image = (title: string): LinkedMediaResult => ({
    kind: "image",
    src: `data:image/png;base64,${Buffer.from(title).toString("base64")}`,
    mimeType: "image/png",
    title,
    media: { width: 2016, height: 1152 },
  });

  function fixture() {
    const source = createNode("image", { x: 0, y: 0 }, { src: "original" });
    const document = { ...createDocument(), nodes: [source] };
    const origin = {
      documentId: document.id,
      nodeId: source.id,
      kind: source.type,
      src: source.data.src,
    };
    return { source, document, origin };
  }

  test("toolbar presets create editable generation inputs, not tool placeholders", () => {
    const { source, document, origin } = fixture();
    const settings = { ...document.settings, mode: "image" as const, modelConfigId: "selected" };
    const result = appendPresetGeneration(document, origin, "Views", settings, "four-view", true);
    const target = result.document.nodes.at(-1)!;
    assert.equal(target.data.mediaRole, "generation");
    assert.equal(target.data.settings?.imagePreset, "four-view");
    assert.equal(target.data.settings?.faceEmphasis, true);
    assert.equal(target.data.settings?.modelConfigId, "selected");
    assert.equal(result.document.edges[0]?.source, source.id);
    assert.equal(result.document.edges[0]?.target, target.id);
    assert.equal(result.document.edges[0]?.intent, "generation_input");
    assert.equal(document.nodes.length, 1);
  });

  test("Canvas Pending Results — appendPendingResult / pendingResultNode", () => {
    // a running tool gets an empty result node linked to the right of its source
    {
      const { source, document, origin } = fixture();
      const pending = appendPendingResult(document, origin, "image", "扩图");
      const [id] = pending.ids;
      const node = pendingResultNode(pending.document, id!)!;
      assert.equal(node.type, "image");
      assert.equal(node.data.title, "扩图");
      assert.ok(node.position.x >= source.position.x + source.width);
      assert.deepEqual(
        pending.document.edges.map(({ source: from, target }) => [from, target]),
        [[source.id, id]],
      );
    }
    // a placeholder keeps the source video envelope
    {
      const source = createNode("video", { x: 0, y: 0 }, {
        src: "original",
        media: { width: 1080, height: 1920 },
      });
      const document = { ...createDocument(), nodes: [source] };
      const pending = appendPendingResult(
        document,
        {
          documentId: document.id,
          nodeId: source.id,
          kind: source.type,
          src: source.data.src,
        },
        "video",
        "抠像",
      );
      const node = pendingResultNode(pending.document, pending.ids[0]!)!;
      assert.deepEqual([node.width, node.height], [source.width, source.height]);
    }
    // a video placeholder starts in omni-reference mode
    {
      const { document, origin } = fixture();
      const pending = appendPendingResult(document, origin, "video", "视频");
      const node = pendingResultNode(pending.document, pending.ids[0]!)!;
      assert.equal(node.data.settings?.videoMode, "reference");
      assert.equal(node.data.settings?.modelConfigId, undefined);
    }
    // a caller-supplied model is kept on the placeholder
    {
      const { document, origin } = fixture();
      const pending = appendPendingResult(
        document,
        origin,
        "video",
        "视频",
        undefined,
        { model: "本地模型", modelConfigId: "cfg-1" },
      );
      const node = pendingResultNode(pending.document, pending.ids[0]!)!;
      assert.equal(node.data.settings?.modelConfigId, "cfg-1");
      assert.equal(node.data.settings?.model, "本地模型");
      assert.equal(node.data.settings?.videoMode, "reference");
    }
    // the first output fills the pending node and further outputs join the source
    {  const { source, document, origin } = fixture();
      const pending = appendPendingResult(document, origin, "image", "图层分解");
      const id = pending.ids[0]!;
      const filled = fillPendingResult(pending.document, origin, id, [
        image("背景"),
        image("图层 1"),
      ]);
      assert.equal(filled.error, undefined);
      assert.equal(filled.ids[0], id);
      assert.equal(filled.ids.length, 2);
      const node = filled.document.nodes.find((item) => item.id === id)!;
      assert.equal(node.data.title, "背景");
      assert.equal(node.data.assetState, "ready");
      assert.equal(pendingResultNode(filled.document, id), undefined);
      // Both results hang off the source, the filled node keeping its original edge.
      assert.equal(
        filled.document.edges.filter((edge) => edge.source === source.id).length,
        2,
      );
    }
  });

  test("Canvas Pending Results — a failed run removes its untouched placeholder but never a node that was filled", () => {
    // a failed run removes its untouched placeholder but never a node that was filled
    {
      const { document, origin } = fixture();
      const pending = appendPendingResult(document, origin, "image", "扩图");
      const id = pending.ids[0]!;
      const removed = removePendingResult(pending.document, id);
      assert.equal(removed.nodes.length, 1);
      assert.equal(removed.edges.length, 0);
      const filled = fillPendingResult(pending.document, origin, id, [
        image("扩图"),
      ]);
      assert.equal(removePendingResult(filled.document, id), filled.document);
    }
    // progress grows with elapsed time but never completes before the result
    {
      assert.equal(estimatedProgress(0, 20_000), 0);
      const atExpected = estimatedProgress(20_000, 20_000);
      assert.ok(atExpected > 0.85 && atExpected < 0.92);
      assert.ok(estimatedProgress(10_000, 20_000) < atExpected);
      assert.ok(estimatedProgress(600_000, 20_000) <= 0.97);
      const [activity] = generationActivities(
        [
          {
            documentId: "d",
            nodeId: "n",
            phase: "generating",
            startedAt: 2000,
            expectedMs: 10_000,
          },
          {
            documentId: "d",
            nodeId: "n",
            phase: "queued",
            startedAt: 1000,
            expectedMs: 30_000,
          },
        ],
        "d",
      ).values();
      assert.deepEqual(activity, {
        count: 2,
        phase: "generating",
        startedAt: 1000,
        expectedMs: 30_000,
      });
    }
    // stable identities make repeated and partially saved placeholder fills idempotent
    {
      const { document, origin } = fixture();
      const pending = appendPendingResult(document, origin, "image", "Layers");
      const ids = [pending.ids[0]!, crypto.randomUUID()];
      const outputs = [image("First"), image("Second")];
      const target = { id: ids[0]!, title: "Layers", kind: "image" };
      const partial = placeToolResults(
        pending.document,
        origin,
        outputs.slice(0, 1),
        undefined,
        ids.slice(0, 1),
        target,
      );
      const completed = placeToolResults(
        partial.document,
        origin,
        outputs,
        undefined,
        ids,
        target,
      );
      assert.equal(completed.error, undefined);
      assert.equal(completed.document.nodes.length, 3);
      const replay = placeToolResults(
        completed.document,
        origin,
        outputs,
        undefined,
        ids,
        target,
      );
      assert.equal(replay.document, completed.document);
      assert.deepEqual(replay.ids, []);
      assert.ok(toolResultsPlaced(replay.document, outputs, ids));
    }
  });

  for (const change of [
    "source-deleted",
    "source-replaced",
    "source-locked",
    "target-locked",
    "target-deleted",
    "target-uploaded",
    "target-prompt",
    "target-parameters",
    "target-renamed",
  ]) {
    test(`pending output respects ${change}`, () => {
      const f = fixture();
      const pending = appendPendingResult(
        f.document,
        f.origin,
        "image",
        "Pending",
      );
      const id = pending.ids[0]!;
      const document = {
        ...pending.document,
        nodes: pending.document.nodes.flatMap((node) => {
          if (node.id === f.source.id) {
            if (change === "source-deleted") return [];
            if (change === "source-replaced")
              return [{ ...node, data: { ...node.data, src: "replacement" } }];
            if (change === "source-locked") return [{ ...node, locked: true }];
          }
          if (node.id === id) {
            if (change === "target-deleted") return [];
            if (change === "target-locked") return [{ ...node, locked: true }];
            if (change === "target-uploaded")
              return [{ ...node, data: { ...node.data, src: "manual" } }];
            if (change === "target-prompt")
              return [
                { ...node, data: { ...node.data, prompt: "My own prompt" } },
              ];
            if (change === "target-parameters")
              return [
                {
                  ...node,
                  data: {
                    ...node.data,
                    settings: { ...node.data.settings!, aspectRatio: "16:9" },
                  },
                },
              ];
            if (change === "target-renamed")
              return [{ ...node, data: { ...node.data, title: "My result" } }];
          }
          return [node];
        }),
      };
      const result = placeToolResults(
        document,
        f.origin,
        [image("Generated")],
        undefined,
        [id],
        { id, title: "Pending", kind: "image" },
      );
      assert.ok(result.error, change);
      assert.equal(result.document, document);
      if (change.startsWith("target-") && change !== "target-deleted")
        assert.equal(
          removePendingResult(document, id, "Pending", "image"),
          document,
        );
    });
  }

  test("Canvas Pending Results — hidden completed outputs remain hidden while unfinished hidden placeholders are not resurrected", () => {
    // hidden completed outputs remain hidden while unfinished hidden placeholders are not resurrected
    {
      const { document, origin } = fixture();
      const pending = appendPendingResult(document, origin, "image", "Pending");
      const id = pending.ids[0]!;
      const outputs = [image("Generated")];
      const hidden = {
        ...pending.document,
        nodes: pending.document.nodes.filter((node) => node.id !== id),
        edges: [],
      };
      const unfilled = placeToolResults(hidden, origin, outputs, undefined, [id], {
        id,
      });
      assert.ok(unfilled.error);
      const placed = placeToolResults(
        hidden,
        origin,
        outputs,
        undefined,
        [id],
        { id },
        new Set([id]),
      );
      assert.equal(placed.document, hidden);
      assert.deepEqual(placed.ids, []);
    }
    // a different output kind removes only an untouched prediction and preserves stable extra IDs
    {
      const { document, origin } = fixture();
      const pending = appendPendingResult(document, origin, "image", "Pending");
      const output = {
        ...image("Motion"),
        kind: "video" as const,
        mimeType: "video/mp4",
      };
      const outputId = crypto.randomUUID();
      const placed = placeToolResults(
        pending.document,
        origin,
        [output],
        undefined,
        [outputId],
        { id: pending.ids[0]!, title: "Pending", kind: "image" },
      );
      assert.equal(placed.error, undefined);
      assert.equal(
        placed.document.nodes.some((node) => node.id === pending.ids[0]),
        false,
      );
      assert.equal(
        placed.document.nodes.find((node) => node.id === outputId)?.type,
        "video",
      );
    }
    // server task activity belongs to the result, including the final download phase
    {
      const base = {
        id: "job",
        nodeId: "source",
        title: "Tool",
        time: "",
        targetNodeId: "result",
        targetKind: "video" as const,
        createdAt: 1000,
        durationKey: "tool:test",
        toolTask: { placement: "pending" as const, outputIds: ["result"] },
      };
      const running = jobActivities(
        [{ ...base, status: "running", taskId: "task" }],
        "project",
      );
      assert.equal(running[0]!.nodeId, "result");
      assert.equal(running[0]!.startedAt, 1000);
      assert.equal(running[0]!.expectedMs, 180000);
      const finishing = jobActivities(
        [{ ...base, status: "succeeded" }],
        "project",
      );
      assert.equal(finishing[0]!.phase, "finishing");
      assert.deepEqual(
        jobActivities(
          [
            {
              ...base,
              status: "succeeded",
              toolTask: { placement: "placed", outputIds: ["result"] },
            },
          ],
          "project",
        ),
        [],
      );
    }
    // history polling and reloads learn each successful duration sample only once
    {
      const storage = new Map<string, string>();
      const descriptor = Object.getOwnPropertyDescriptor(
        globalThis,
        "localStorage",
      );
      Object.defineProperty(globalThis, "localStorage", {
        configurable: true,
        value: {
          getItem: (key: string) => storage.get(key) ?? null,
          setItem: (key: string, value: string) => {
            storage.set(key, value);
          },
        },
      });
      try {
        const key = `tool:${crypto.randomUUID()}`;
        recordDuration(key, 1000, "first");
        recordDuration(key, 9000, "first");
        assert.equal(expectedDuration(key, "image"), 1000);
        recordDuration(key, 3000, "second");
        assert.equal(expectedDuration(key, "image"), 1800);
        storage.set(
          "opendirector.generation-durations.v1.samples",
          JSON.stringify([`${key}:reloaded`]),
        );
        recordDuration(key, 20000, "reloaded");
        assert.equal(expectedDuration(key, "image"), 1800);
      } finally {
        if (descriptor)
          Object.defineProperty(globalThis, "localStorage", descriptor);
        else Reflect.deleteProperty(globalThis, "localStorage");
      }
    }
    // a regenerated node stays busy until its delivered result is displayed
    {
      const node = createNode("image");
      node.data.backendAssetId = "old-asset";
      const job = {
        id: "job",
        nodeId: node.id,
        title: "regenerate",
        status: "succeeded" as const,
        time: "",
        outputKind: "image" as const,
        deliveredAssetId: "new-asset",
      };
      const [activity] = jobActivities([job], "doc", [node]);
      assert.equal(activity?.phase, "finishing");
      assert.equal(activity?.nodeId, node.id);
      // Once the canvas shows the new asset, or the node is gone, nothing is pending.
      const shown = { ...node, data: { ...node.data, backendAssetId: "new-asset" } };
      assert.deepEqual(jobActivities([job], "doc", [shown]), []);
      assert.deepEqual(jobActivities([job], "doc", []), []);
      // Local text edits clear the backend asset; such a node is not waiting.
      const edited = { ...node, data: { ...node.data, backendAssetId: undefined, text: "draft" } };
      assert.deepEqual(jobActivities([job], "doc", [edited]), []);
      // A first generation into an empty node waits instead of flashing an empty frame.
      const fresh = { ...node, data: { ...node.data, backendAssetId: undefined, src: undefined, text: undefined } };
      assert.equal(jobActivities([job], "doc", [fresh])[0]?.phase, "finishing");
      // A succeeded job whose result is not the node's current content stays idle.
      assert.deepEqual(jobActivities([{ ...job, deliveredAssetId: undefined }], "doc", [node]), []);
    }
  });

  test("transcription reserves a text result and displays activity only there", () => {
    for (const kind of ["audio", "video"] as const) {
      const source = createNode(kind, { x: 0, y: 0 }, { src: "speech" });
      const document = { ...createDocument(), nodes: [source] };
      const origin = { documentId: document.id, nodeId: source.id, kind, src: "speech" };
      const pending = appendPendingResult(document, origin, "text", "Transcript", "result");
      const node = pendingResultNode(pending.document, "result")!;
      assert.equal(node.type, "text");
      assert.equal(node.data.settings, undefined);
      assert.ok(node.position.x > source.position.x + source.width);
      assert.equal(pending.document.edges[0]?.intent, "post_edit_result");
      assert.equal(canAddReference({ ...pending.document, edges: [] }, source.id, node.id, "post_edit_result"), true);
      const jobs = jobActivities([{
        id: "job", nodeId: source.id, title: "Transcript", time: "", status: "running",
        targetNodeId: node.id, targetKind: "text", createdAt: 1000, taskId: "job",
        tool: { version: 1, tool: "audio-transcribe", sourceNodeIds: [source.id], parameters: {} },
      }], document.id);
      const activities = generationActivities(jobs, document.id);
      assert.equal(activities.has(source.id), false);
      assert.deepEqual(activities.get(node.id), { count: 1, phase: "transcribing", startedAt: 1000 });
      assert.deepEqual(removePendingResult(pending.document, node.id, node.data.title).nodes, [source]);
      node.data.text = "My own edits";
      assert.equal(pendingResultNode(pending.document, node.id), undefined);
    }
  });
}

// Generation Activity
{
  test("Generation Activity — queued and terminal task statuses take precedence over stale backend phases", () => {
    // queued and terminal task statuses take precedence over stale backend phases
    {
      assert.equal(generationPhase({ status: "queued", phase: "poll" }), "queued");
      assert.equal(
        generationPhase({ status: "running", phase: "poll" }),
        "generating",
      );
      assert.equal(
        generationPhase({ status: "running", phase: "download" }),
        "finishing",
      );
      for (const status of [
        "failed",
        "cancelled",
        "interrupted",
        "succeeded",
      ] as const)
        assert.equal(generationPhase({ status, phase: "poll" }), null);
    }
    // batch activity stays running until its last task finishes and is scoped to its canvas
    {
      const runs = [
        { documentId: "a", nodeId: "n", phase: "queued" as const },
        { documentId: "a", nodeId: "n", phase: "generating" as const },
        { documentId: "b", nodeId: "n", phase: "finishing" as const },
      ];
      assert.deepEqual(generationActivities(runs, "a").get("n"), {
        count: 2,
        phase: "generating",
      });
      assert.deepEqual(generationActivities(runs.slice(1), "a").get("n"), {
        count: 1,
        phase: "generating",
      });
      assert.equal(generationActivities(runs.slice(2), "a").size, 0);
      assert.deepEqual(generationActivities(runs, "b").get("n"), {
        count: 1,
        phase: "finishing",
      });
      assert.equal(generationActivities(runs, "other").size, 0);
    }
    {
      for (const kind of ["image", "video", "audio"] as const) {
        const [run] = jobActivities(
          [
            {
              id: `job-${kind}`,
              nodeId: "node",
              title: kind,
              time: "",
              status: "running",
              taskId: `task-${kind}`,
              createdAt: 1000,
              outputKind: kind,
              durationKey: `generate:${kind}:model`,
              liveStage: "running",
              liveConfirmedAt: 12_000,
            },
          ],
          "doc",
        );
        assert.equal(run?.expectedMs !== undefined, true);
        assert.equal(run?.startedAt, 1000);
        assert.equal(run?.serviceStage, "running");
        assert.equal(run?.confirmedAt, 12_000);
        assert.equal(
          generationLabelKey({
            phase: run!.phase,
            count: 1,
            serviceStage: run!.serviceStage,
          }),
          "generation.activity.running",
        );
      }
      assert.equal(
        generationLabelKey({ phase: "queued", count: 1, serviceStage: "queued" }),
        "generation.activity.queued",
      );
      assert.equal(
        generationLabelKey({ phase: "generating", count: 1 }),
        "generation.activity.generating",
      );
      assert.equal(
        generationPhase({
          status: "running",
          phase: "poll",
          liveStage: "queued",
        }),
        "queued",
      );
      assert.equal(
        generationPhase({
          status: "succeeded",
          phase: "poll",
          liveStage: "queued",
        }),
        null,
      );
      assert.equal(
        generationPhase({
          status: "running",
          phase: "poll",
          liveStage: "running",
        }),
        "generating",
      );
      assert.equal(
        generationLiveness({ confirmedAt: undefined }, 40_000),
        null,
      );
      assert.deepEqual(
        generationLiveness({ confirmedAt: 30_000 }, 30_500),
        { stale: false, seconds: 0 },
      );
      assert.deepEqual(
        generationLiveness(
          { confirmedAt: 1_000 },
          1_000 + GENERATION_STALE_MS,
        ),
        { stale: true, seconds: 30 },
      );
      assert.equal(
        GENERATION_LIVENESS_KEYS.confirmed,
        "generation.activity.confirmed",
      );
      assert.equal(
        GENERATION_LIVENESS_KEYS.stale,
        "generation.activity.stale",
      );
      const merged = generationActivities(
        [
          {
            documentId: "doc",
            nodeId: "node",
            phase: "queued",
            serviceStage: "queued",
            confirmedAt: 1000,
          },
          {
            documentId: "doc",
            nodeId: "node",
            phase: "generating",
            serviceStage: "running",
            confirmedAt: 2000,
          },
        ],
        "doc",
      ).get("node");
      assert.equal(merged?.phase, "generating");
      assert.equal(merged?.serviceStage, "running");
      assert.equal(merged?.confirmedAt, 2000);
    }
  });
}

// Creation Ripples
{
  const node = (x = 0, y = 0) => createNode("image", { x, y });

  test("Creation Ripples — node", () => {
    // opening a document records its nodes without rippling
    {
      const tracker = creationRippleTracker();
      const nodes = [node(), node(400)];
      assert.deepEqual(trackCreatedNodes(tracker, "a", nodes), []);
      assert.deepEqual(trackCreatedNodes(tracker, "a", nodes), []);
    }
    // a node new to the document ripples once
    {
      const tracker = creationRippleTracker();
      const first = node();
      trackCreatedNodes(tracker, "a", [first]);
      const added = node(400);
      assert.deepEqual(trackCreatedNodes(tracker, "a", [first, added]).map((n) => n.id), [added.id]);
      assert.deepEqual(trackCreatedNodes(tracker, "a", [first, added]), []);
    }
    // undo and redo bringing a known node back do not ripple
    {
      const tracker = creationRippleTracker();
      const first = node();
      const added = node(400);
      trackCreatedNodes(tracker, "a", [first]);
      trackCreatedNodes(tracker, "a", [first, added]);
      assert.deepEqual(trackCreatedNodes(tracker, "a", [first]), []);
      assert.deepEqual(trackCreatedNodes(tracker, "a", [first, added]), []);
    }
    // switching documents records the destination without rippling
    {
      const tracker = creationRippleTracker();
      trackCreatedNodes(tracker, "a", [node()]);
      const destination = [node(), node(300)];
      assert.deepEqual(trackCreatedNodes(tracker, "b", destination), []);
      const added = node(600);
      assert.deepEqual(trackCreatedNodes(tracker, "b", [...destination, added]).map((n) => n.id), [added.id]);
    }
    // ripples carry absolute node bounds, include group offsets and are capped
    {
      const group = createNode("group", { x: 100, y: 50 });
      const child = { ...node(10, 20), parentId: group.id };
      const [ripple] = creationRipples([child], [group, child], 1);
      assert.deepEqual([ripple.x, ripple.y, ripple.width, ripple.height], [110, 70, child.width, child.height]);
      const many = Array.from({ length: MAX_CREATION_RIPPLES + 5 }, (_, i) => node(i * 10));
      assert.equal(creationRipples(many, many, 2).length, MAX_CREATION_RIPPLES);
    }
  });

  const ripple = { key: "k", x: 37.3, y: -91.6, width: 352, height: 528 };

  test("Creation Ripples — rippleField", () => {
    // lit dots are exactly the background dots inside the field at any zoom
    {
      for (const zoom of [0.2, 0.5, 1, 1.7, 3]) {
        const { gap, size } = canvasDotGrid(zoom);
        const field = rippleField(ripple, zoom);
        const dots = fieldDots(field);
        assert.ok(dots.length > 0);
        for (const [x, y] of dots) {
          // Background dot centres sit at gap * (k - 1/2) + size / 2.
          for (const value of [x, y]) {
            const k = (value - size / 2) / gap + 0.5;
            assert.ok(Math.abs(k - Math.round(k)) < 1e-9, `off grid at zoom ${zoom}`);
          }
          assert.ok(x >= field.left && x <= field.left + field.side && y >= field.top && y <= field.top + field.side);
        }
        // No background dot inside the field is missing.
        const perAxis = Math.round(Math.sqrt(dots.length));
        assert.ok(Math.abs(perAxis - field.side / gap) <= 1.5, `coverage at zoom ${zoom}`);
      }
    }
    // the wave passes each dot once, starting at the node outline
    {
      const field = rippleField(ripple, 1);
      const distance = field.spread * 0.4;
      const samples = Array.from({ length: 201 }, (_, i) => waveIntensity(distance, i / 200, field));
      assert.equal(samples[0], 0);
      assert.equal(samples[200], 0);
      // One contiguous lit interval: a single wave, never a second one.
      const lit = samples.map((value) => value > 0);
      const rises = lit.filter((value, i) => value && !lit[i - 1]).length;
      assert.equal(rises, 1);
      // Early on only dots near the outline are lit.
      assert.equal(waveIntensity(field.spread * 0.9, 0.05, field), 0);
      assert.ok(waveIntensity(4, 0.04, field) > 0);
    }
    // the wave front is a rounded rectangle around the node outline
    {
      const field = rippleField(ripple, 1);
      const { x, y, width, height } = ripple;
      const d = field.spread * 0.3;
      // Beside an edge and diagonally off a corner, at the same distance from the outline.
      const side = outlineDistance(x + width + d, y + height / 2, ripple);
      const corner = outlineDistance(x + width + d / Math.SQRT2, y + height + d / Math.SQRT2, ripple);
      assert.ok(Math.abs(side - d) < 1e-9 && Math.abs(corner - d) < 1e-9);
      // A point off the corner along the edge lines is further away: the corner is rounded.
      assert.ok(outlineDistance(x + width + d, y + height + d, ripple) > d);
      // Intensity depends only on that distance, so every direction lights together.
      for (const progress of [0.2, 0.45, 0.6])
        assert.ok(Math.abs(waveIntensity(side, progress, field) - waveIntensity(corner, progress, field)) < 1e-9);
    }
    // a frame lights only dots outside the node
    {
      const field = rippleField(ripple, 1);
      const arcs: [number, number][] = [];
      const context = { fillStyle: "", globalAlpha: 1, beginPath() {}, fill() {}, arc(x: number, y: number) { arcs.push([x, y]); } };
      const drawn = drawRippleFrame(context, ripple, field, fieldDots(field), 0.3);
      assert.ok(drawn > 0 && drawn === arcs.length);
      assert.ok(arcs.every(([x, y]) => outlineDistance(x, y, ripple) > 0));
      assert.equal(drawRippleFrame(context, ripple, field, fieldDots(field), 1), 0);
    }
  });
}
