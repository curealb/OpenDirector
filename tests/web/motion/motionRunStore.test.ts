import assert from "node:assert/strict";
import test from "node:test";
import { defaultMotionData, type MotionData } from "../../../apps/web/src/features/motion/motionPresets.ts";
import { createEmptyMotionWebDoc } from "../../../apps/web/src/features/motion/motionWebDoc.ts";
import type {
  MotionChatStreamEvent,
  streamMotionDirectorChat,
} from "../../../apps/web/src/features/motion/motionGenerate.ts";
import type { LinkedMediaResult } from "../../../apps/web/src/features/canvas/linkedResults.ts";
import {
  abortMotionRun,
  abortMotionRunsMissingNodes,
  abortMotionRunsNotInProject,
  attachMotionRun,
  cancelMotionExport,
  detachMotionRunIfIdle,
  discardMotionRunIfIdle,
  enqueueMotionAiTurn,
  getMotionRunSnapshot,
  motionRunKey,
  resetMotionConversation,
  startMotionAiTurn,
  startMotionExport,
  stopMotionAiTurn,
  subscribeMotionRun,
  updateMotionRun,
  type MotionAiRunEnv,
  type MotionExportRunEnv,
  type QueuedMotionTurn,
} from "../../../apps/web/src/features/motion/motionRunStore.ts";

type MotionChatStreamParams = Parameters<typeof streamMotionDirectorChat>[0];

interface DeferredStream {
  params: MotionChatStreamParams;
  signal?: AbortSignal;
  emit: (event: MotionChatStreamEvent) => void;
  resolve: () => void;
  reject: (err: unknown) => void;
}

function createControlledStreamFn() {
  const streams: DeferredStream[] = [];
  const fn = (
    params: MotionChatStreamParams,
    onEvent: (event: MotionChatStreamEvent) => void,
    signal?: AbortSignal,
  ): Promise<void> =>
    new Promise<void>((resolve, reject) => {
      const handleAbort = () => reject(new DOMException("Aborted", "AbortError"));
      if (signal?.aborted) {
        handleAbort();
        return;
      }
      signal?.addEventListener("abort", handleAbort, { once: true });
      streams.push({
        params,
        signal,
        emit: onEvent,
        resolve: () => {
          signal?.removeEventListener("abort", handleAbort);
          resolve();
        },
        reject: (err) => {
          signal?.removeEventListener("abort", handleAbort);
          reject(err);
        },
      });
    });
  return { fn, streams };
}

function makeTurn(id: string, prompt: string): QueuedMotionTurn {
  return {
    id,
    prompt,
    refs: [],
    styleKey: null,
    selectedIds: [],
    modelId: "test-model",
    thinking: "auto",
  };
}

function makeAiEnv(
  projectId: string,
  streamChatFn: ReturnType<typeof createControlledStreamFn>["fn"],
  persisted: MotionData[],
  persistResult: boolean | Error = true,
): MotionAiRunEnv {
  return {
    projectId,
    locale: "zh-CN",
    t: (key) => key,
    agentModels: [{ id: "test-model", modelId: "test-model" }],
    connectedInputs: [],
    connectedImages: [],
    connectedVideos: [],
    connectedAudios: [],
    stageScriptError: null,
    persistMotion: async (motion) => {
      if (persistResult instanceof Error) throw persistResult;
      persisted.push(motion);
      return persistResult;
    },
    streamChatFn,
  };
}

async function flushMicrotasks(): Promise<void> {
  for (let i = 0; i < 6; i++) {
    await new Promise<void>((resolve) => setTimeout(resolve, 0));
  }
}

test("3 Motion nodes stream AI concurrently, survive closing, stop independently, and auto-dequeue", async () => {
  const projectId = "proj-parallel-1";
  const keyA = motionRunKey(projectId, "node-a");
  const keyB = motionRunKey(projectId, "node-b");
  const keyC = motionRunKey(projectId, "node-c");

  const streamA = createControlledStreamFn();
  const streamB = createControlledStreamFn();
  const streamC = createControlledStreamFn();
  const persistedA: MotionData[] = [];
  const persistedB: MotionData[] = [];
  const persistedC: MotionData[] = [];

  attachMotionRun({ projectId, nodeId: "node-a", persistedMotion: defaultMotionData() });
  attachMotionRun({ projectId, nodeId: "node-b", persistedMotion: defaultMotionData() });
  attachMotionRun({ projectId, nodeId: "node-c", persistedMotion: defaultMotionData() });

  const envA = makeAiEnv(projectId, streamA.fn, persistedA);
  const envB = makeAiEnv(projectId, streamB.fn, persistedB);
  const envC = makeAiEnv(projectId, streamC.fn, persistedC);

  const runA = startMotionAiTurn(keyA, makeTurn("t-a1", "Build hero A"), envA);
  const runB = startMotionAiTurn(keyB, makeTurn("t-b1", "Build hero B"), envB);
  const runC = startMotionAiTurn(keyC, makeTurn("t-c1", "Build hero C"), envC);

  await flushMicrotasks();
  assert.equal(streamA.streams.length, 1);
  assert.equal(streamB.streams.length, 1);
  assert.equal(streamC.streams.length, 1);

  enqueueMotionAiTurn(keyA, makeTurn("t-a2", "Make title larger on A"));
  assert.equal(getMotionRunSnapshot(projectId, "node-a")?.queuedTurns.length, 1);

  detachMotionRunIfIdle(keyA);
  detachMotionRunIfIdle(keyB);
  detachMotionRunIfIdle(keyC);

  assert.equal(getMotionRunSnapshot(projectId, "node-a")?.generating, true);
  assert.equal(getMotionRunSnapshot(projectId, "node-b")?.generating, true);
  assert.equal(getMotionRunSnapshot(projectId, "node-c")?.generating, true);

  streamA.streams[0].emit({ type: "delta", text: "Designing A..." });
  streamB.streams[0].emit({ type: "delta", text: "Designing B..." });
  streamC.streams[0].emit({ type: "delta", text: "Designing C..." });
  streamC.streams[0].emit({
    type: "tool_start",
    id: "tool-c1",
    name: "replace_composition",
    arguments: { duration: 8 },
  });

  stopMotionAiTurn(keyB);
  await runB;
  await flushMicrotasks();

  assert.equal(getMotionRunSnapshot(projectId, "node-a")?.generating, true);
  assert.equal(getMotionRunSnapshot(projectId, "node-c")?.generating, true);
  assert.equal(streamB.streams[0].signal?.aborted, true);
  assert.equal(streamA.streams[0].signal?.aborted, false);
  assert.equal(streamC.streams[0].signal?.aborted, false);

  const reattachedC = attachMotionRun({
    projectId,
    nodeId: "node-c",
    persistedMotion: defaultMotionData(),
  });
  assert.equal(reattachedC.generating, true);
  assert.equal(reattachedC.chatMessages.at(-1)?.text, "Designing C...");
  assert.equal(reattachedC.chatMessages.at(-1)?.tools?.[0]?.name, "replace_composition");

  streamA.streams[0].emit({
    type: "web_update",
    duration: 9,
    web: {
      ...createEmptyMotionWebDoc(1920, 1080),
      html: '<div data-clip-id="a1" data-clip-name="Hero A">Hello A</div>',
    },
  });
  streamA.streams[0].emit({
    type: "done",
    webUpdated: true,
    modelId: "test-model",
    modelName: "test-model",
    toolCount: 1,
  });
  streamA.streams[0].resolve();
  await runA;
  await flushMicrotasks();

  assert.equal(persistedA.length, 1);
  assert.equal(persistedA[0].duration, 9);
  assert.match(persistedA[0].web?.html ?? "", /Hero A/);
  assert.equal(streamA.streams.length, 2);
  assert.equal(getMotionRunSnapshot(projectId, "node-a")?.generating, true);
  assert.equal(getMotionRunSnapshot(projectId, "node-a")?.queuedTurns.length, 0);

  streamA.streams[1].emit({ type: "delta", text: "Enlarged title A" });
  streamA.streams[1].emit({
    type: "done",
    webUpdated: false,
    modelId: "test-model",
    modelName: "test-model",
    toolCount: 0,
  });
  streamA.streams[1].resolve();

  streamC.streams[0].emit({
    type: "tool_end",
    id: "tool-c1",
    name: "replace_composition",
    status: "complete",
    summary: "Built C",
  });
  streamC.streams[0].emit({
    type: "done",
    webUpdated: false,
    modelId: "test-model",
    modelName: "test-model",
    toolCount: 1,
  });
  streamC.streams[0].resolve();
  await runC;
  await flushMicrotasks();

  assert.equal(persistedA.length, 2);
  assert.equal(persistedC.length, 1);
  abortMotionRun(projectId, "node-a");
  abortMotionRun(projectId, "node-b");
  abortMotionRun(projectId, "node-c");
});

test("parallel MP4 exports track independent progress and isolate cancellation", async () => {
  const projectId = "proj-parallel-export";
  const keyX = motionRunKey(projectId, "node-x");
  const keyY = motionRunKey(projectId, "node-y");

  attachMotionRun({ projectId, nodeId: "node-x", persistedMotion: defaultMotionData() });
  attachMotionRun({ projectId, nodeId: "node-y", persistedMotion: defaultMotionData() });

  const unsubX = subscribeMotionRun(keyX, () => {});
  const unsubY = subscribeMotionRun(keyY, () => {});

  const jobs: Array<{
    jobId: string;
    onProgress?: (f: number) => void;
    resolve: (v: { jobId: string }) => void;
    reject: (err: unknown) => void;
  }> = [];

  const publishedX: LinkedMediaResult[] = [];
  const publishedY: LinkedMediaResult[] = [];

  const makeExportEnv = (title: string, published: LinkedMediaResult[], jobId: string): MotionExportRunEnv => ({
    projectId,
    nodeTitle: title,
    t: (key) => key,
    persistMotion: async () => true,
    prepareRender: async () => async (result) => {
      published.push(result);
      return true;
    },
    runRenderJobFn: (_motion, opts) =>
      new Promise((resolve, reject) => {
        const onAbort = () => reject(new DOMException("Aborted", "AbortError"));
        opts?.signal?.addEventListener("abort", onAbort, { once: true });
        jobs.push({
          jobId,
          onProgress: opts?.onProgress,
          resolve: (val) => {
            opts?.signal?.removeEventListener("abort", onAbort);
            resolve(val);
          },
          reject: (err) => {
            opts?.signal?.removeEventListener("abort", onAbort);
            reject(err);
          },
        });
      }),
  });

  const expX = startMotionExport(keyX, "canvas", defaultMotionData(), makeExportEnv("X", publishedX, "job-x"));
  const expY = startMotionExport(keyY, "canvas", defaultMotionData(), makeExportEnv("Y", publishedY, "job-y"));
  await flushMicrotasks();

  assert.equal(jobs.length, 2);
  jobs[0].onProgress?.(0.35);
  jobs[1].onProgress?.(0.8);

  assert.equal(getMotionRunSnapshot(projectId, "node-x")?.renderProgress, 35);
  assert.equal(getMotionRunSnapshot(projectId, "node-y")?.renderProgress, 80);

  cancelMotionExport(keyX);
  await expX;
  assert.equal(getMotionRunSnapshot(projectId, "node-x")?.renderProgress, null);
  assert.equal(getMotionRunSnapshot(projectId, "node-y")?.renderProgress, 80);
  assert.equal(publishedX.length, 0);

  jobs[1].resolve({ jobId: "job-y" });
  await expY;
  assert.equal(publishedY.length, 1);
  assert.equal(publishedY[0].motionRenderJobId, "job-y");
  assert.equal(getMotionRunSnapshot(projectId, "node-y")?.status, "motion.editor.renderDone");

  unsubX();
  unsubY();
  abortMotionRun(projectId, "node-x");
  abortMotionRun(projectId, "node-y");
});

test("unpersisted background web_update is preserved on reopen and cleanup helpers abort removed nodes/projects", async () => {
  const projectId = "proj-cleanup";
  const keyKeep = motionRunKey(projectId, "node-keep");
  const keyDrop = motionRunKey(projectId, "node-drop");
  const keyFailSave = motionRunKey(projectId, "node-failsave");

  const streamKeep = createControlledStreamFn();
  const streamDrop = createControlledStreamFn();
  const streamFail = createControlledStreamFn();

  attachMotionRun({ projectId, nodeId: "node-keep", persistedMotion: defaultMotionData() });
  attachMotionRun({ projectId, nodeId: "node-drop", persistedMotion: defaultMotionData() });
  attachMotionRun({ projectId, nodeId: "node-failsave", persistedMotion: defaultMotionData() });

  const runKeep = startMotionAiTurn(keyKeep, makeTurn("k1", "Keep"), makeAiEnv(projectId, streamKeep.fn, []));
  const runDrop = startMotionAiTurn(keyDrop, makeTurn("d1", "Drop"), makeAiEnv(projectId, streamDrop.fn, []));
  const runFail = startMotionAiTurn(
    keyFailSave,
    makeTurn("f1", "FailSave"),
    makeAiEnv(projectId, streamFail.fn, [], new Error("disk full")),
  );
  await flushMicrotasks();

  streamFail.streams[0].emit({
    type: "web_update",
    duration: 11,
    web: {
      ...createEmptyMotionWebDoc(1920, 1080),
      html: '<div data-clip-id="f1">Unsaved Gem</div>',
    },
  });
  streamFail.streams[0].emit({
    type: "done",
    webUpdated: true,
    modelId: "test-model",
    modelName: "test-model",
    toolCount: 1,
  });
  streamFail.streams[0].resolve();
  await runFail;
  await flushMicrotasks();

  const reopenedFail = attachMotionRun({
    projectId,
    nodeId: "node-failsave",
    persistedMotion: defaultMotionData(),
  });
  assert.match(reopenedFail.draft.web?.html ?? "", /Unsaved Gem/);
  assert.equal(reopenedFail.actionError, "disk full");

  abortMotionRunsMissingNodes(projectId, new Set(["node-keep", "node-failsave"]));
  await runDrop;
  assert.equal(streamDrop.streams[0].signal?.aborted, true);
  assert.equal(streamKeep.streams[0].signal?.aborted, false);
  assert.equal(getMotionRunSnapshot(projectId, "node-drop"), null);
  assert.equal(getMotionRunSnapshot(projectId, "node-keep")?.generating, true);

  abortMotionRunsNotInProject("proj-other");
  await runKeep;
  assert.equal(streamKeep.streams[0].signal?.aborted, true);
  assert.equal(getMotionRunSnapshot(projectId, "node-keep"), null);
  assert.equal(getMotionRunSnapshot(projectId, "node-failsave"), null);
});

test("auto-dequeue never flickers generating=false or drops queued turn on boundary detach, and discard clears unpersisted draft", async () => {
  const projectId = "proj-edge-cases";
  const keyChain = motionRunKey(projectId, "node-chain");
  const keyErr = motionRunKey(projectId, "node-err");

  const streamChain = createControlledStreamFn();
  const streamErr = createControlledStreamFn();
  const persistedChain: MotionData[] = [];

  attachMotionRun({ projectId, nodeId: "node-chain", persistedMotion: defaultMotionData() });

  const observedGenerating: boolean[] = [];
  const unsub = subscribeMotionRun(keyChain, () => {
    const snap = getMotionRunSnapshot(projectId, "node-chain");
    observedGenerating.push(Boolean(snap?.generating));
    if (snap && snap.queuedTurns.length === 0) {
      detachMotionRunIfIdle(keyChain);
    }
  });

  const run1 = startMotionAiTurn(
    keyChain,
    makeTurn("c1", "Turn 1"),
    makeAiEnv(projectId, streamChain.fn, persistedChain),
  );
  await flushMicrotasks();
  enqueueMotionAiTurn(keyChain, makeTurn("c2", "Turn 2"));

  streamChain.streams[0].emit({ type: "delta", text: "Turn 1 ok" });
  streamChain.streams[0].emit({
    type: "done",
    webUpdated: false,
    modelId: "test-model",
    modelName: "test-model",
    toolCount: 0,
  });
  streamChain.streams[0].resolve();
  await run1;
  await flushMicrotasks();

  assert.equal(streamChain.streams.length, 2, "Queued turn 2 must NOT be dropped at handoff boundary");
  assert.equal(
    observedGenerating.every((g) => g === true),
    true,
    `Expected continuous generating=true during auto-dequeue, saw: ${JSON.stringify(observedGenerating)}`,
  );

  streamChain.streams[1].emit({ type: "delta", text: "Turn 2 ok" });
  streamChain.streams[1].emit({
    type: "done",
    webUpdated: false,
    modelId: "test-model",
    modelName: "test-model",
    toolCount: 0,
  });
  streamChain.streams[1].resolve();
  await flushMicrotasks();
  unsub();
  assert.equal(persistedChain.length, 2);
  assert.equal(getMotionRunSnapshot(projectId, "node-chain"), null);
  abortMotionRun(projectId, "node-chain");

  attachMotionRun({ projectId, nodeId: "node-err", persistedMotion: defaultMotionData() });
  let persistStarted = false;
  let persistFinished = false;
  const errEnv: MotionAiRunEnv = {
    ...makeAiEnv(projectId, streamErr.fn, []),
    persistMotion: async () => {
      persistStarted = true;
      await new Promise((r) => setTimeout(r, 15));
      persistFinished = true;
      return false;
    },
  };
  const runErr = startMotionAiTurn(keyErr, makeTurn("e1", "Boom"), errEnv);
  await flushMicrotasks();
  streamErr.streams[0].reject(new Error("upstream 503"));
  await runErr;
  assert.equal(persistStarted, true);
  assert.equal(persistFinished, true, "catch block must await persistMotion before finishing");

  const reopened = attachMotionRun({
    projectId,
    nodeId: "node-err",
    persistedMotion: defaultMotionData(),
  });
  assert.equal(reopened.actionError, "upstream 503");

  discardMotionRunIfIdle(keyErr);
  assert.equal(getMotionRunSnapshot(projectId, "node-err"), null);
  const fresh = attachMotionRun({
    projectId,
    nodeId: "node-err",
    persistedMotion: defaultMotionData(),
  });
  assert.equal(fresh.actionError, null);
  abortMotionRun(projectId, "node-err");
});

test("reattaching after idle detach notifies subscribers and accepts subsequent draft updates", () => {
  const projectId = "proj-strict-remount";
  const nodeId = "node-strict";
  const key = motionRunKey(projectId, nodeId);

  attachMotionRun({ projectId, nodeId, persistedMotion: defaultMotionData() });
  detachMotionRunIfIdle(key);
  assert.equal(getMotionRunSnapshot(projectId, nodeId), null);

  let notifications = 0;
  const unsub = subscribeMotionRun(key, () => {
    notifications += 1;
  });
  try {
    attachMotionRun({
      projectId,
      nodeId,
      persistedMotion: defaultMotionData(),
      notify: true,
    });
    assert.equal(notifications, 1);
    const updated = updateMotionRun(key, (prev) => ({
      ...prev,
      draft: { ...prev.draft, duration: 10 },
    }));
    assert.equal(updated?.draft.duration, 10);
    assert.equal(getMotionRunSnapshot(projectId, nodeId)?.draft.duration, 10);
    assert.equal(notifications, 2);
  } finally {
    unsub();
    abortMotionRun(projectId, nodeId);
  }
});

test("resetMotionConversation preserves chatMessages and queuedTurns through reopen on save failure and clears on retry", async () => {
  const projectId = "proj-new-chat-fail";
  const nodeId = "node-new-chat";
  const key = motionRunKey(projectId, nodeId);
  const initialPersisted: MotionData = {
    ...defaultMotionData(),
    chatHistory: [
      { id: "m1", role: "user", text: "Keep this conversation", status: "complete" },
      { id: "m2", role: "assistant", text: "Created intro motion", status: "complete" },
    ],
  };

  try {
    attachMotionRun({ projectId, nodeId, persistedMotion: initialPersisted });
    enqueueMotionAiTurn(key, makeTurn("q-keep", "Queued follow-up"));

    const failedFalse = await resetMotionConversation(key, {
      nextPrompt: "",
      persistMotion: async () => false,
      failureMessage: "Could not save the new conversation. Please retry.",
    });
    assert.equal(failedFalse, false);
    const snapAfterFalse = getMotionRunSnapshot(projectId, nodeId);
    assert.equal(snapAfterFalse?.chatMessages.length, 2);
    assert.equal(snapAfterFalse?.chatMessages[0]?.text, "Keep this conversation");
    assert.equal(snapAfterFalse?.queuedTurns.length, 1);
    assert.equal(snapAfterFalse?.draft.chatHistory?.length, 2);
    assert.equal(snapAfterFalse?.actionError, "Could not save the new conversation. Please retry.");

    const failedThrow = await resetMotionConversation(key, {
      nextPrompt: "",
      persistMotion: async () => {
        throw new Error("storage write rejected");
      },
      failureMessage: "Could not save the new conversation. Please retry.",
    });
    assert.equal(failedThrow, false);
    const snapAfterThrow = getMotionRunSnapshot(projectId, nodeId);
    assert.equal(snapAfterThrow?.chatMessages.length, 2);
    assert.equal(snapAfterThrow?.queuedTurns.length, 1);
    assert.equal(snapAfterThrow?.actionError, "storage write rejected");

    detachMotionRunIfIdle(key);
    const reopenedWithQueue = attachMotionRun({
      projectId,
      nodeId,
      persistedMotion: initialPersisted,
    });
    assert.equal(reopenedWithQueue.chatMessages.length, 2);
    assert.equal(reopenedWithQueue.queuedTurns.length, 1);

    updateMotionRun(key, (prev) => ({ ...prev, queuedTurns: [] }));
    detachMotionRunIfIdle(key);
    assert.equal(getMotionRunSnapshot(projectId, nodeId), null);
    const reopenedFromDisk = attachMotionRun({
      projectId,
      nodeId,
      persistedMotion: initialPersisted,
    });
    assert.equal(reopenedFromDisk.chatMessages.length, 2);
    assert.equal(reopenedFromDisk.chatMessages[0]?.text, "Keep this conversation");

    let persistedOnRetry: MotionData | null = null;
    const retryOk = await resetMotionConversation(key, {
      nextPrompt: "default prompt",
      persistMotion: async (motion) => {
        persistedOnRetry = motion;
        return true;
      },
      failureMessage: "Could not save the new conversation. Please retry.",
    });
    assert.equal(retryOk, true);
    assert.ok(persistedOnRetry);
    assert.equal((persistedOnRetry as MotionData).chatHistory, undefined);
    const snapAfterRetry = getMotionRunSnapshot(projectId, nodeId);
    assert.equal(snapAfterRetry?.chatMessages.length, 0);
    assert.equal(snapAfterRetry?.queuedTurns.length, 0);
    assert.equal(snapAfterRetry?.aiPrompt, "default prompt");
    assert.equal(snapAfterRetry?.actionError, null);

    detachMotionRunIfIdle(key);
    const reopenedCleared = attachMotionRun({
      projectId,
      nodeId,
      persistedMotion: persistedOnRetry as MotionData,
    });
    assert.equal(reopenedCleared.chatMessages.length, 0);
  } finally {
    abortMotionRun(projectId, nodeId);
  }
});

test("motion canvas boundary, archive/clipboard URL rewriting, uncommitted edits on new-chat, export failure, and localized tool summaries", async () => {
  const { sameNodeData, nodeResources, motionError } = await import("../../../apps/web/src/features/canvas/dataBoundary.ts");
  const { applyCommand } = await import("../../../apps/web/src/features/providers/model.ts");
  const { captureClipboardMedia, transferClipboardMedia } = await import("../../../apps/web/src/features/canvas/clipboardMedia.ts");
  const { buildCanvasArchive, readCanvasArchive } = await import("../../../apps/web/src/features/library/canvasArchive.ts");
  const { localizeToolSummary } = await import("../../../apps/web/src/features/motion/motionPresets.ts");
  const { translate } = await import("../../../apps/web/src/i18n/messages.ts");

  const baseMotion: MotionData = {
    ...defaultMotionData(),
    duration: 6,
    inputs: [
      {
        id: "slot-1",
        resource: {
          id: "node:img-1",
          nodeId: "img-1",
          assetId: "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
          kind: "image",
          title: "Hero",
          src: "/api/creation/projects/11111111-2222-3333-4444-555555555555/assets/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee/content",
          mimeType: "image/png",
        },
      },
    ],
    web: {
      version: 1,
      baseWidth: 1920,
      baseHeight: 1080,
      theme: { background: "#0B1120", accentColor: "#D6A85A", textColor: "#F2F5FA" },
      html: '<div data-clip-id="c1"><img data-media-slot="slot-1" src="/api/creation/projects/11111111-2222-3333-4444-555555555555/assets/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee/content" /></div>',
      css: "",
    },
  };

  assert.equal(
    sameNodeData(
      { kind: "motion", title: "M1", prompt: "", motion: baseMotion },
      { kind: "motion", title: "M1", prompt: "", motion: { ...baseMotion, duration: 10 } },
    ),
    false,
  );
  assert.equal(nodeResources({ kind: "motion", title: "M1", prompt: "", motion: baseMotion }).length, 1);
  assert.notEqual(
    motionError({
      ...baseMotion,
      web: { ...baseMotion.web!, script: "x".repeat(65537) },
    }),
    null,
  );

  const prunedDoc = applyCommand(
    {
      version: 1,
      id: "doc-1",
      title: "T",
      viewport: { x: 0, y: 0, zoom: 1 },
      settings: {} as never,
      nodes: [
        {
          id: "img-1",
          type: "image",
          position: { x: 0, y: 0 },
          width: 320,
          height: 180,
          data: { kind: "image", title: "Img", prompt: "", src: "data:image/png;base64,iVBORw0KGgo=" },
        },
        {
          id: "mot-1",
          type: "motion",
          position: { x: 200, y: 0 },
          width: 320,
          height: 180,
          data: { kind: "motion", title: "M1", prompt: "", motion: baseMotion },
        },
      ],
      edges: [
        { id: "e-1", source: "img-1", target: "mot-1", intent: "assembly_input", assemblySlotId: "slot-1" },
      ],
    },
    {
      type: "update-node",
      id: "mot-1",
      patch: { data: { motion: { ...baseMotion, inputs: [] } } },
    },
  );
  assert.equal(prunedDoc.edges.length, 0);

  const tinyPng = new Uint8Array([137, 80, 78, 71, 13, 10, 26, 10]);
  const fragment = {
    nodes: [
      {
        id: "mot-1",
        type: "motion" as const,
        position: { x: 0, y: 0 },
        width: 320,
        height: 180,
        data: { kind: "motion" as const, title: "M1", prompt: "", motion: baseMotion },
      },
    ],
    edges: [],
  };
  const captured = captureClipboardMedia("proj-old", fragment, {
    read: async () => new Blob([tinyPng], { type: "image/png" }),
  });
  const transferred = await transferClipboardMedia(fragment, captured, "proj-new", async () => ({
    assetId: "bbbbbbbb-cccc-dddd-eeee-ffffffffffff",
    src: "/api/creation/projects/22222222-3333-4444-5555-666666666666/assets/bbbbbbbb-cccc-dddd-eeee-ffffffffffff/content",
  }));
  assert.equal(
    transferred.nodes[0]?.data.motion?.web?.html.includes("22222222-3333-4444-5555-666666666666"),
    true,
  );
  assert.equal(
    transferred.nodes[0]?.data.motion?.web?.html.includes("11111111-2222-3333-4444-555555555555"),
    false,
  );

  const archived = await buildCanvasArchive(
    {
      version: 1,
      id: "doc-arch",
      title: "Arch",
      viewport: { x: 0, y: 0, zoom: 1 },
      settings: {
        mode: "image",
        model: "",
        prompt: "",
        aspectRatio: "16:9",
        resolution: "1K",
        durationSeconds: 5,
        audioEnabled: false,
        videoMode: "first-last",
        count: 1,
      },
      nodes: fragment.nodes,
      edges: [],
    },
    { read: async () => new Blob([tinyPng], { type: "image/png" }) },
  );
  const restored = await readCanvasArchive(archived.blob);
  assert.equal(
    restored.document.nodes[0]?.data.motion?.web?.html.includes("data:image/png;base64,"),
    true,
  );

  const pid = "proj-uncommitted";
  const nid = "node-uncommitted";
  const rKey = motionRunKey(pid, nid);
  try {
    attachMotionRun({
      projectId: pid,
      nodeId: nid,
      persistedMotion: {
        ...defaultMotionData(),
        duration: 8,
        chatHistory: [{ id: "m1", role: "user", text: "Old msg", status: "complete" }],
      },
    });
    updateMotionRun(rKey, (prev) => ({ ...prev, draft: { ...prev.draft, duration: 14 } }));
    let savedByNewChat: MotionData | null = null;
    const okReset = await resetMotionConversation(rKey, {
      nextPrompt: "",
      persistMotion: async (m) => {
        savedByNewChat = m;
        return true;
      },
      failureMessage: "fail",
    });
    assert.equal(okReset, true);
    assert.equal((savedByNewChat as MotionData | null)?.duration, 8);
    assert.equal(getMotionRunSnapshot(pid, nid)?.draft.duration, 14);

    enqueueMotionAiTurn(rKey, makeTurn("q-idle", "Paused queue"));
    assert.equal(getMotionRunSnapshot(pid, nid)?.generating, false);
    discardMotionRunIfIdle(rKey);
    assert.equal(getMotionRunSnapshot(pid, nid), null);

    attachMotionRun({ projectId: pid, nodeId: nid, persistedMotion: defaultMotionData() });
    await startMotionExport(rKey, "canvas", defaultMotionData(), {
      projectId: pid,
      nodeTitle: "M1",
      t: (k) => translate("en-US", k),
      persistMotion: async () => true,
      prepareRender: async () => async () => false,
      runRenderJobFn: async () => ({ jobId: "j-pub-fail" }),
    });
    assert.equal(
      getMotionRunSnapshot(pid, nid)?.actionError,
      translate("en-US", "motion.editor.saveFailed"),
    );
  } finally {
    abortMotionRun(pid, nid);
  }

  assert.equal(
    localizeToolSummary("hero-1 (replaced)", (k, p) => translate("zh-CN", k, p)),
    "hero-1（已替换）",
  );
  assert.equal(
    localizeToolSummary("no changes", (k, p) => translate("zh-CN", k, p)),
    "无变更",
  );
  assert.equal(
    localizeToolSummary("5789 chars · github", (k, p) => translate("zh-CN", k, p)),
    "5789 字符 · github",
  );
  assert.equal(
    localizeToolSummary("5789 chars · github", (k, p) => translate("en-US", k, p)),
    "5789 chars · github",
  );
  assert.equal(
    localizeToolSummary("fetch failed", (k, p) => translate("zh-CN", k, p)),
    "读取网页失败",
  );
  assert.equal(
    localizeToolSummary("fetch failed", (k, p) => translate("en-US", k, p)),
    "fetch failed",
  );
  assert.equal(translate("zh-CN", "motion.chat.tool.web_fetch"), "读取网页内容");
  assert.equal(translate("en-US", "motion.chat.tool.web_fetch"), "Fetch web page");
});
