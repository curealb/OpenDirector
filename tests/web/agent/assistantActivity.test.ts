import assert from "node:assert/strict";
import test from "node:test";
import {
  type ChatMessage,
  type ChatTool,
  attachChat,
  streamDecisionContinuation,
  streamPlanConfirmation,
  ChatTurnEnded,
  conversation,
  streamedText,
  type ChatEvent,
  type Conversation,
  conversationIsEmpty,
  draftContentIsEmpty,
} from "../../../apps/web/src/backend/chat.ts";
import {
  shouldShowPlanConfirmation,
  activityProgress,
  activitySegments,
  narrationTitle,
  replyParts,
  replySections,
  segmentProgress,
  toolCounts,
  toolDisplayStatus,
  toolKind,
} from "../../../apps/web/src/features/assistant/assistantActivity.ts";
import { needsAgentModel } from "../../../apps/web/src/features/assistant/assistantReadiness.ts";
import {
  assistantResultsByTurn,
  withPublishedAssistantResults,
} from "../../../apps/web/src/features/assistant/assistantResults.ts";
import {
  deliveredTimelineState,
  prepareProjectEditorItem,
  resolveProjectEditorItem,
  timelinesForResultAssets,
} from "../../../apps/web/src/features/assistant/assistantResultEditors.ts";
import { findAssetItem } from "../../../apps/web/src/features/canvas/canvasAssetPlacement.ts";
import type { CreationClient } from "../../../apps/web/src/backend/creationClient.ts";
import type { ProjectSnapshot } from "../../../apps/web/src/contracts/generated.ts";
import projectFixture from "../../fixtures/creation-project.json" with { type: "json" };
import { getActiveLocale, setActiveLocale } from "../../../apps/web/src/i18n/messages.ts";
import { assistantFailureText } from "../../../apps/web/src/features/assistant/assistantFailure.ts";
import { defaultTranslate as tNow } from "../../../apps/web/src/features/assistant/assistantTranslate.ts";
import { turnRequest } from "../../../apps/web/src/features/assistant/chatTurnRequest.ts";
import { assistantCitationFormatter } from "../../../apps/web/src/features/assistant/assistantCitations.ts";
import { assistantToolText } from "../../../apps/web/src/features/assistant/assistantToolText.ts";
import {
  hidePartialSuggestionMarker,
  parseSuggestedReplies,
} from "../../../apps/web/src/features/assistant/suggestedReplies.ts";

import { setLeaseRecovery } from "../../../apps/web/src/backend/api.ts";
import type { DecisionRecord, DecisionTask } from "../../../apps/web/src/features/assistant/decisionTypes.ts";

const plannedTask: DecisionTask = {
  taskId: "task-1",
  conversationId: "conversation-1",
  mode: "ask",
  runtime: "default",
  stage: "waiting_confirmation",
  planRevision: 1,
  plan: {
    revision: 1,
    summary: "Create a video",
    steps: [{ id: "step-1", content: "Generate footage", status: "pending" }],
    updatedAtTurnId: "turn-1",
  },
  segmentTurnIds: ["turn-1"],
};

test("plan confirmation is shown for Ask and plan-only tasks, never plain Auto progress plans", () => {
  assert.equal(shouldShowPlanConfirmation(plannedTask, "turn-1"), true);
  assert.equal(shouldShowPlanConfirmation({ ...plannedTask, mode: "auto", planOnly: true }, "turn-1"), true);
  assert.equal(shouldShowPlanConfirmation({ ...plannedTask, mode: "auto" }, "turn-1"), false);
  assert.equal(shouldShowPlanConfirmation({ ...plannedTask, mode: "auto", planOnly: false }, "turn-1"), false);
});

test("plan confirmation belongs only to the segment that last updated the plan", () => {
  assert.equal(shouldShowPlanConfirmation(plannedTask, "earlier-turn"), false);
  assert.equal(shouldShowPlanConfirmation(plannedTask, undefined), false);
  assert.equal(shouldShowPlanConfirmation({ ...plannedTask, plan: null }, "turn-1"), false);
  assert.equal(shouldShowPlanConfirmation(null, "turn-1"), false);
});

test("Auto progress and answer continuations never expose Ask confirmation", () => {
  const task: DecisionTask = {
    ...plannedTask, mode: "auto", taskId: "turn-1", segmentTurnIds: ["turn-1", "resume"],
    plan: { ...plannedTask.plan!, updatedAtTurnId: "resume" },
  };
  assert.equal(shouldShowPlanConfirmation(task, "resume"), false);
  assert.equal(shouldShowPlanConfirmation(task, "turn-1"), false);
  assert.equal(shouldShowPlanConfirmation(task, "resume", "waiting_input"), false);
  assert.equal(shouldShowPlanConfirmation({ ...task, stage: "running", plan: plannedTask.plan }, "turn-1"), false);
  assert.equal(shouldShowPlanConfirmation({ ...task, stage: "completed", plan: plannedTask.plan }, "turn-1"), false);
});

test("plan confirmation waits until the message decision is completed or invalidated", () => {
  for (const status of ["completed", "invalidated"] as const) {
    assert.equal(shouldShowPlanConfirmation(plannedTask, "turn-1", status), true, status);
  }
  const pendingStatuses: DecisionRecord["status"][] = [
    "waiting_input", "answer_saved", "resuming", "resume_failed", "status_unknown",
  ];
  for (const status of pendingStatuses) {
    assert.equal(shouldShowPlanConfirmation(plannedTask, "turn-1", status), false, status);
  }
});

test("an answered question exposes revision controls only for plans with prior writes", () => {
  const answered = { ...plannedTask, stage: "answer_saved" as const };
  for (const status of ["answer_saved", "resume_failed"] as const) {
    for (const receipt of ["applied", "accepted", "noop", "rejected", "verified"]) {
      const task = { ...answered, acceptedReceipts: [{ callId: "cli:op", status: receipt }] };
      assert.equal(shouldShowPlanConfirmation(task, "turn-1", status), !["rejected", "verified"].includes(receipt));
      assert.equal(shouldShowPlanConfirmation(task, "turn-1", "waiting_input"), false);
      assert.equal(shouldShowPlanConfirmation(task, "earlier-turn", status), false);
    }
  }
});

test("an interrupted continuation keeps the partial plan and its manual revision on the owning turn", () => {
  const plan = {
    ...plannedTask.plan!,
    steps: [
      { id: "write", content: "Save storyboard", status: "completed" as const, operationId: "op" },
      { id: "inspect", content: "Check ending", status: "pending" as const },
    ],
  };
  const interrupted: DecisionTask = {
    ...plannedTask, stage: "status_unknown", plan, segmentTurnIds: ["turn-1", "continuation"],
    acceptedReceipts: [{ callId: "cli:op", status: "applied" }],
  };
  assert.equal(shouldShowPlanConfirmation(interrupted, "turn-1", "status_unknown"), true);
  assert.equal(shouldShowPlanConfirmation(interrupted, "continuation"), false);
  assert.equal(shouldShowPlanConfirmation(interrupted, "turn-1", "resuming"), false);
  assert.equal(shouldShowPlanConfirmation({ ...interrupted, mode: "auto" }, "turn-1", "status_unknown"), false);
  const revised: DecisionTask = {
    ...interrupted, stage: "waiting_confirmation", planRevision: 2,
    plan: { ...plan, revision: 2, modelAuthored: false },
  };
  assert.equal(shouldShowPlanConfirmation(revised, "turn-1", "status_unknown"), true);
  assert.equal(shouldShowPlanConfirmation({ ...revised, mode: "auto" }, "turn-1", "status_unknown"), false);
});

// Assistant Activity
const tool = (id: string, offset: number, status: ChatTool["status"] = "complete"): ChatTool => ({
  id, textOffset: offset, name: "web_fetch", status,
});
const message = (tools: ChatTool[], text = ""): ChatMessage => ({
  id: "reply", role: "assistant", status: "streaming", text, tools,
});

test("Assistant Activity — message", () => {
  // groups adjacent calls while preserving public messages and Unicode boundaries
  {
    const parts = replyParts(message([
      tool("a", 0), tool("b", 0), tool("c", 2), tool("d", 2),
    ], "🌊查结果"));
    assert.deepEqual(parts, [
      { type: "tools", id: "a", tools: [tool("a", 0), tool("b", 0)] },
      { type: "text", id: "text-c", text: "🌊查" },
      { type: "tools", id: "c", tools: [tool("c", 2), tool("d", 2)] },
      { type: "text", id: "tail", text: "结果" },
    ]);
  }
  // keeps one stable group identity as a large call sequence grows
  {
    const tools = Array.from({ length: 1000 }, (_, index) => tool(String(index), 0));
    const before = replyParts(message(tools.slice(0, 1)));
    const after = replyParts(message(tools));
    assert.equal(before[0].id, after[0].id);
    assert.equal(after.length, 1);
    assert.equal(after[0].type, "tools");
    if (after[0].type === "tools") assert.equal(after[0].tools.length, 1000);
    assert.equal(tools.length, 1000);
  }
  // renders text-only and empty messages without synthetic activities
  {
    assert.deepEqual(replyParts(message([], "完成")), [{ type: "text", id: "tail", text: "完成" }]);
    assert.deepEqual(replyParts(message([])), []);
  }
  // clamps historical tool offsets without losing or repeating text
  {
    const parts = replyParts(message([tool("a", -1), tool("b", 20), tool("c", 1)], "结果"));
    assert.deepEqual(parts.filter((part) => part.type === "text").map((part) => part.text), ["结果"]);
    assert.deepEqual(parts.filter((part) => part.type === "tools").flatMap((part) => part.tools.map((call) => call.id)), ["a", "b", "c"]);
  }
  // activity progress follows running calls, thinking and plan state
  {
    const reply = message([tool("a", 0, "running"), tool("b", 0, "running")]);
    assert.equal(activityProgress(reply, true), "正在执行：读取网页（2 项进行中）");
    reply.tools = [tool("a", 0, "complete")];
    assert.equal(activityProgress(reply, true), "正在思考…");
    assert.equal(activityProgress(reply, false), "思考中…");
    assert.equal(activityProgress({ ...reply, plan: [{ content: "检查结果", status: "in_progress" }] }, false), "正在执行计划：检查结果");
  }
});

test("Assistant Activity — compaction progress takes priority over thinking, plan, and replying in both locales", async () => {
  // compaction progress takes priority over thinking, plan, and replying in both locales
  {
    const { getActiveLocale, setActiveLocale } = await import("../../../apps/web/src/i18n/messages.ts");
    const original = getActiveLocale();
    const reply = message([]);
    try {
      setActiveLocale("zh-CN");
      assert.equal(activityProgress(reply, true, undefined, true), "正在压缩上下文…");
      assert.equal(activityProgress({ ...reply, plan: [{ content: "检查结果", status: "in_progress" }] }, false, undefined, true),
        "正在压缩上下文…");
      setActiveLocale("en-US");
      assert.equal(activityProgress(reply, true, undefined, true), "Compacting context…");
    } finally {
      setActiveLocale(original);
    }
  }
  // folds intermediate narration and calls while keeping final reply outside
  {
    const input = message([tool("a", 3), tool("b", 6)], "准备中处理中完成");
    const live = replySections(input);
    assert.equal(live.reply.length, 0);
    assert.equal(live.activity.length, 5);
    const done = replySections({ ...input, status: "complete" });
    assert.deepEqual(done.reply, [{ type: "text", id: "tail", text: "完成" }]);
    assert.equal(done.activity.length, 4);
    assert.equal(replySections({ ...message([], "直接回复"), status: "complete" }).activity.length, 0);
  }
  // completed waits count by tool completion and separate expired windows from satisfied or zero-duration queries
  {
    const allExpired: ChatTool = {
      ...tool("all-expired", 0, "complete"),
      name: "query",
      arguments: { type: "job.status", waitSeconds: 60, until: "all" },
      waitOutcome: {
        kind: "job.status",
        settled: false,
        satisfied: false,
        until: "all",
        waitSeconds: 60,
        statuses: { running: 2 },
      },
    };
    const anySatisfied: ChatTool = {
      ...tool("any-satisfied", 0, "complete"),
      name: "query",
      arguments: { type: "job.status", waitSeconds: 60, until: "any" },
      waitOutcome: {
        kind: "job.status",
        settled: false,
        satisfied: true,
        until: "any",
        waitSeconds: 60,
        statuses: { succeeded: 1, running: 1 },
      },
    };
    const zeroDuration: ChatTool = {
      ...tool("zero-duration", 0, "complete"),
      name: "query",
      arguments: { type: "job.status", waitSeconds: 0 },
      waitOutcome: {
        kind: "job.status",
        settled: false,
        satisfied: true,
        until: "all",
        waitSeconds: 0,
        statuses: { running: 1 },
      },
    };
    const settled: ChatTool = {
      ...tool("settled", 0, "complete"),
      name: "query",
      arguments: { type: "job.status", waitSeconds: 60, until: "all" },
      waitOutcome: {
        kind: "job.status",
        settled: true,
        satisfied: true,
        until: "all",
        waitSeconds: 60,
        statuses: { succeeded: 2 },
      },
    };
    const legacyZero: ChatTool = {
      ...tool("legacy-zero", 0, "complete"),
      name: "query",
      arguments: { type: "job.status", waitSeconds: 0 },
      waitOutcome: { kind: "job.status", settled: false, statuses: { running: 1 } },
    };
    const legacyAny: ChatTool = {
      ...tool("legacy-any", 0, "complete"),
      name: "query",
      arguments: { type: "job.status", waitSeconds: 60, until: "any" },
      waitOutcome: { kind: "job.status", settled: false, statuses: { succeeded: 1, running: 1 } },
    };
    const failedWait: ChatTool = { ...allExpired, id: "failed-wait", status: "failed" };

    assert.equal(toolDisplayStatus(allExpired), "unsettled");
    assert.equal(toolDisplayStatus(anySatisfied), "jobsRunning");
    assert.equal(toolDisplayStatus(zeroDuration), "jobsRunning");
    assert.equal(toolDisplayStatus(settled), "complete");
    assert.equal(toolDisplayStatus(tool("old", 0)), "complete");
    assert.equal(toolDisplayStatus(legacyZero), "jobsRunning");
    assert.equal(toolDisplayStatus(legacyAny), "jobsRunning");
    assert.equal(toolDisplayStatus(failedWait), "failed");
    assert.deepEqual(
      toolCounts([allExpired, anySatisfied, zeroDuration, settled, tool("a", 0), tool("b", 0, "interrupted")]),
      { running: 0, complete: 5, unsettled: 1, jobsRunning: 2, failed: 0, interrupted: 1 },
    );
  }
});

const call = (
  id: string, offset: number, name: string, status: ChatTool["status"] = "complete",
  args?: Record<string, unknown>,
): ChatTool => ({ id, textOffset: offset, name, status, ...(args ? { arguments: args } : {}) });
const reply = (text: string, tools: ChatTool[], status: ChatMessage["status"] = "complete"): ChatMessage => ({
  id: "reply", role: "assistant", status, text, tools,
});
const len = (text: string) => Array.from(text).length;

test("Assistant Activity — reply / call", () => {
  // narrated runs (Claude Code, OpenCode, Codex): each narration opens a segment over its calls
  {
    const a = "先看看工程。", b = "现在创建四个文本节点。", done = "已完成。";
    const message = reply(a + b + done, [
      call("cli:1", len(a), "opendirector project show"),
      call("cli:2", len(a + b), "opendirector canvas text create"),
      call("cli:3", len(a + b), "opendirector canvas text create", "failed"),
    ]);
    const { segments, liveTail } = activitySegments(message);
    assert.equal(liveTail, null);
    assert.deepEqual(segments.map((s) => [s.id, s.title, s.tools.map((t) => t.id), s.state]), [
      ["text-cli:1", "先看看工程。", ["cli:1"], "complete"],
      ["text-cli:2", "现在创建四个文本节点。", ["cli:2", "cli:3"], "failed"],
    ]);
    const [tail] = replySections(message).reply;
    assert.equal(tail.type, "text");
    if (tail.type === "text") assert.equal(segments.map((s) => s.title).join("") + tail.text, a + b + done);
  }
  // silent runs (agy, Pi): calls before any narration form the start segment
  {
    const message = reply("", [
      call("antigravity:s:1", 0, "run_command", "complete", { CommandLine: "ls" }),
      call("cli:1", 0, "opendirector project show"),
      call("antigravity:s:2", 0, "read_file", "running", { Path: "/a" }),
    ], "streaming");
    const { segments, liveTail } = activitySegments(message);
    assert.equal(liveTail, null);
    assert.equal(segments.length, 1);
    assert.equal(segments[0].id, "start");
    assert.equal(segments[0].title, "");
    assert.equal(segments[0].state, "running");
  }
  // a short line after the last call is the running segment, and keeps its place when a call follows
  {
    const a = "查一下素材。";
    const first = activitySegments(reply(a, [], "streaming"));
    assert.deepEqual(first, { segments: [], liveTail: null });
    const before = [call("cli:1", 0, "opendirector query")];
    const streaming = activitySegments(reply(a, before, "streaming"));
    assert.equal(streaming.liveTail, null);
    assert.deepEqual(streaming.segments.map((s) => [s.id, s.title, s.state]), [
      ["start", "", "complete"], ["tail", a, "running"],
    ]);
    const after = activitySegments(reply(a, [...before, call("cli:2", len(a), "opendirector canvas show", "running")], "streaming"));
    assert.equal(after.liveTail, null);
    assert.deepEqual(after.segments.map((s) => [s.id, s.title, s.state]), [
      ["start", "", "complete"], ["text-cli:2", a, "running"],
    ]);
  }
  // a tail that grows past one line streams as the reply, and blank tails open no segment
  {
    const before = [call("cli:1", 0, "opendirector query")];
    const reply2 = "大纲如下：\n\n1. 开场";
    const long = activitySegments(reply(reply2, before, "streaming"));
    assert.equal(long.liveTail, reply2);
    assert.deepEqual(long.segments.map((s) => [s.id, s.state]), [["start", "complete"]]);
    const wide = "长".repeat(161);
    assert.equal(activitySegments(reply(wide, before, "streaming")).liveTail, wide);
    const blank = activitySegments(reply("  ", before, "streaming"));
    assert.equal(blank.liveTail, null);
    assert.deepEqual(blank.segments.map((s) => [s.id, s.state]), [["start", "running"]]);
  }
  // the last segment stays live while the model thinks after its calls
  {
    const { segments } = activitySegments(reply("", [call("cli:1", 0, "opendirector query")], "streaming"));
    assert.equal(segments[0].state, "running");
  }
});

test("Assistant Activity — segment identity is stable while a long run appends calls", () => {
  // segment identity is stable while a long run appends calls
  {
    const a = "批量更新。";
    const tools = Array.from({ length: 1000 }, (_, index) => call(`cli:${index}`, len(a), "opendirector canvas text update"));
    const early = activitySegments(reply(a, tools.slice(0, 1), "streaming")).segments;
    const late = activitySegments(reply(a, tools, "streaming")).segments;
    assert.equal(early[0].id, late[0].id);
    assert.equal(late[0].tools.length, 1000);
  }
  // blank narration joins the previous segment, and calls cut off by a stop read as interrupted
  {
    const message = reply("  \n", [call("a", 0, "bash"), call("b", 3, "bash", "running")], "stopped");
    const { segments } = activitySegments(message);
    assert.equal(segments.length, 1);
    assert.deepEqual(segments[0].tools.map((t) => t.id), ["a", "b"]);
    assert.equal(segments[0].state, "interrupted");
  }
  // narration titles drop citation markers and collapse whitespace
  {
    assert.equal(narrationTitle("查到了citeturn0search0 两个\n  结果"), "查到了 两个 结果");
  }
  // segment progress counts completed and failed calls
  {
    assert.deepEqual(segmentProgress([call("a", 0, "x"), call("b", 0, "x", "failed"), call("c", 0, "x", "running")]),
      { done: 1, total: 3, failed: 1 });
  }
  // call icons are chosen by name and arguments, the same for every harness
  {
    assert.equal(toolKind(call("cli:1", 0, "opendirector canvas text create")), "opendirector");
    assert.equal(toolKind(call("q", 0, "execute_command")), "opendirector");
    assert.equal(toolKind(call("v", 0, "voice_list")), "opendirector");
    assert.equal(toolKind(call("n", 0, "run_command", "failed", { CommandLine: "opendirector canvas show" })), "terminal");
    assert.equal(toolKind(call("s", 0, "bash", "complete", { command: "opendirector project show" })), "terminal");
    assert.equal(toolKind(call("r", 0, "run_command", "complete", { CommandLine: "ffprobe a.mp4" })), "terminal");
    assert.equal(toolKind(call("b", 0, "bash", "complete", { command: "ls" })), "terminal");
    assert.equal(toolKind(call("d", 0, "List files in src", "complete", { command: ["ls", "src"] })), "terminal");
    assert.equal(toolKind(call("f", 0, "read_file", "complete", { Path: "/a" })), "tool");
    assert.equal(toolKind(call("w", 0, "web_search")), "tool");
    assert.equal(toolKind(call("p", 0, "constructor")), "tool");
  }
});

// Assistant Readiness
const ready = { status: "ready", modelSource: "settings" } as const;

test("explains a disabled send only for a ready settings engine without a conversation model", () => {
  assert.equal(needsAgentModel(true, ready, false), true);
  assert.equal(needsAgentModel(true, ready, true), false);
  assert.equal(needsAgentModel(false, ready, false), false);
  assert.equal(needsAgentModel(true, { ...ready, status: "checking" }, false), false);
  assert.equal(needsAgentModel(true, { ...ready, modelSource: "cli" }, false), false);
  assert.equal(needsAgentModel(true, undefined, false), false);
});

// Assistant Results
const project = structuredClone(projectFixture) as ProjectSnapshot;
const result = project.results[0]!;
const output = project.assets.find((asset) => asset.id === result.asset.assetId)!;
const owner = project.canvasItems.find((item) => item.binding.role === "generation"
  && item.binding.objectRef.id === result.specId)!;
const job = { ...project.jobs[0]!, agentRunId: "turn-one", agentCallId: "call", originItemId: owner.id };

test("Assistant Results — only the submitting turn gets its registered result, including after asynchronous completion", () => {
  // only the submitting turn gets its registered result, including after asynchronous completion
  {
    assert.equal(assistantResultsByTurn(project).size, 0); // Ordinary canvas job.
    assert.equal(assistantResultsByTurn({ ...project, jobs: [job], results: [] }).size, 0);
    const cards = assistantResultsByTurn({ ...project, jobs: [job] });
    assert.deepEqual([...cards.keys()], [job.agentRunId]);
    assert.deepEqual(cards.get(job.agentRunId), [{
      assetId: output.id, asset: output, resultId: result.id, status: "current", itemId: owner.id,
    }]);
  }
  // candidate and historical cards keep their produced asset when the owner shows another version
  {
    const changed = {
      ...project,
      generationSpecs: project.generationSpecs.map((spec) => ({ ...spec, currentResultId: null })),
    };
    const [candidate] = assistantResultsByTurn({ ...changed, jobs: [job] }).get(job.agentRunId)!;
    assert.equal(candidate.status, "candidate");
    assert.equal(candidate.asset?.id, output.id);
    assert.equal(candidate.itemId, null);

    const placement = project.canvasItems.find((item) => item.kind === "image")!;
    const hidden = { ...placement, id: "hidden-copy", visible: false, binding: { role: "material" as const, objectRef: result.asset } };
    const visible = { ...hidden, id: "visible-copy", visible: true };
    const historical = (canvasItems: ProjectSnapshot["canvasItems"]) => assistantResultsByTurn({
      ...changed, canvasItems, jobs: [{ ...job, adopted: true }],
    }).get(job.agentRunId)![0];
    assert.equal(historical([hidden]).itemId, hidden.id);
    assert.equal(historical([hidden, visible]).itemId, visible.id);
    assert.equal(historical([hidden, visible]).status, "historical");
  }
  // written assets use trusted turn provenance and a missing or replaced result cannot redirect its actions
  {
    const written = {
      ...project.assets[0], provenance: {
        ...project.assets[0].provenance, source: "agent_written" as const, agentRunId: "another-turn",
      },
    };
    const cards = assistantResultsByTurn({
      ...project, jobs: [job], assets: [written, { ...output, fingerprint: "different-bytes" }],
    });
    const [text] = cards.get("another-turn")!;
    assert.equal(text.asset, written);
    assert.equal(text.status, "asset");
    const [unavailable] = cards.get(job.agentRunId)!;
    assert.equal(unavailable.resultId, result.id);
    assert.equal(unavailable.asset, null);
    assert.equal(unavailable.itemId, null);
  }
  // locating a card after its original node changed reuses another item showing the same version
  {
    assert.equal(owner.kind, "image");
    const lastOwner = { ...owner, id: "previous", binding: { role: "empty" as const, draftSpec: null, manualText: null } };
    const hidden = { ...owner, visible: false };
    const visible = { ...owner, id: "other", visible: true };
    const snapshot = { ...project, canvasItems: [lastOwner, hidden, visible] };
    assert.equal(findAssetItem(snapshot, output.id, lastOwner.id)?.id, visible.id);
    assert.equal(findAssetItem(snapshot, output.id, hidden.id)?.id, hidden.id);
    assert.equal(findAssetItem(snapshot, "no-longer-displayed", lastOwner.id), undefined);
  }
  // direct publication receipts preserve deleted identities only in their project and after their cursor
  {
    const asset = {
      ...project.assets[0], provenance: {
        ...project.assets[0].provenance, source: "agent_written" as const, agentRunId: "turn",
      },
    };
    const snapshot = { ...project, assets: [asset] };
    const live = assistantResultsByTurn(snapshot);
    const { id, name, fingerprint } = asset;
    const messages: ChatMessage[] = [
      { id: "turn", role: "user", status: "complete", text: "" },
      { id: "reply", role: "assistant", status: "interrupted", text: "", publishedAssets: {
        projectId: project.project.id, eventCursor: project.eventCursor, assets: [{ id, name, fingerprint }],
      } },
    ];
    assert.equal(withPublishedAssistantResults(live, messages, snapshot), live);
    const deleted = { ...snapshot, assets: [] };
    const empty = assistantResultsByTurn(deleted);
    const missing = { assetId: id, name, asset: null, resultId: null, itemId: null, status: "asset" };
    assert.deepEqual(withPublishedAssistantResults(empty, messages, deleted).get("turn"), [missing]);
    const replaced = { ...snapshot, assets: [{ ...asset, fingerprint: "other-content" }] };
    assert.deepEqual(withPublishedAssistantResults(assistantResultsByTurn(replaced), messages, replaced).get("turn"), [missing]);
    assert.equal(withPublishedAssistantResults(empty, messages, { ...deleted, eventCursor: project.eventCursor - 1 }), empty);
    assert.equal(withPublishedAssistantResults(empty, messages, {
      ...deleted, project: { ...project.project, id: "different-project" },
    }), empty);
    assert.equal(withPublishedAssistantResults(empty, messages.slice(1), snapshot), empty);
    for (const segmentKind of ["continuation", "execution"] as const) {
      const segment = { ...messages[1], id: "standalone", segmentKind, turnId: "segment" };
      const cards = withPublishedAssistantResults(empty, [...messages, segment], deleted);
      assert.deepEqual(cards.get("segment"), [missing]);
      assert.deepEqual(cards.get("turn"), [missing]);
      assert.deepEqual([...withPublishedAssistantResults(empty, [messages[0], segment], deleted).keys()], ["segment"]);
      assert.equal(withPublishedAssistantResults(empty, [segment], { ...deleted, eventCursor: project.eventCursor - 1 }), empty);
    }
  }
});

test("Assistant Results — result editors bind the actual item and immutable media; a changed owner never redirects editing", async () => {
  // result editors bind the actual item and immutable media; a changed owner never redirects editing
  {
    const selected = { kind: "media" as const, asset: output, itemId: owner.id };
    assert.equal(resolveProjectEditorItem(project, selected)?.id, owner.id);
    const rebound = { ...project, canvasItems: project.canvasItems.filter(item => item.id !== owner.id) };
    assert.throws(() => resolveProjectEditorItem(rebound, selected));
    assert.throws(() => resolveProjectEditorItem(project, { ...selected, asset: { ...output, revision: output.revision + 1 } }));
    assert.throws(() => resolveProjectEditorItem(project, { ...selected, asset: { ...output, fingerprint: "replaced" } }));
    assert.throws(() => resolveProjectEditorItem(project, { ...selected, asset: { ...output, projectId: "other" } }));
  }
  // result timelines match pinned inputs and render provenance across same-named edits and hidden items
  {
    const timeline = project.editorDocuments.find(doc => doc.kind === "timeline")!;
    const item = project.canvasItems.find(item => item.kind === "timeline")!;
    const imported = timeline.data.importedAssets[0].asset.assetId;
    const clip = timeline.data.tracks[0].clips[0].resource.asset.assetId;
    const other = { ...timeline, id: "second" };
    const hidden = { ...item, id: "hidden", visible: false,
      binding: { ...item.binding, objectRef: { ...item.binding.objectRef, id: other.id } } };
    const rendered = { ...output, provenance: { ...output.provenance, source: "rendered" as const,
      editorDocumentId: other.id, sourceItemId: hidden.id } };
    const snapshot = { ...project, assets: [...project.assets.filter(asset => asset.id !== output.id), rendered],
      canvasItems: [item, hidden], editorDocuments: [timeline, other] };
    const targets = timelinesForResultAssets(snapshot);
    for (const id of [imported, clip])
      assert.deepEqual(targets.get(id)?.map(target => target.itemId), [item.id, hidden.id]);
    assert.deepEqual(targets.get(rendered.id)?.map(target => target.itemId), [hidden.id]);
    const selected = targets.get(clip)![1];
    assert.equal(resolveProjectEditorItem(snapshot, selected)?.id, hidden.id);
    assert.throws(() => resolveProjectEditorItem(snapshot, { ...selected, editorId: timeline.id }));
    assert.throws(() => resolveProjectEditorItem(snapshot, { ...selected, revision: 99 }));
    const orphan = { ...snapshot, canvasItems: [item] };
    assert.throws(() => resolveProjectEditorItem(orphan, selected));
    assert.equal(resolveProjectEditorItem(orphan, { ...selected, itemId: null }), undefined);
    const replaced = { ...snapshot, assets: snapshot.assets.map(a => a.id === clip ? { ...a, fingerprint: "new" } : a) };
    assert.equal(timelinesForResultAssets(replaced).has(clip), false);
  }
  // a delivered timeline waits for its project cursor before reporting deletion or offering a revision
  {
    const editor = project.editorDocuments.find(doc => doc.kind === "timeline")!;
    const item = project.canvasItems.find(item => item.kind === "timeline")!;
    const receipt = { editorId: editor.id, revision: editor.revision + 1, itemId: item.id, title: "Cut" };
    const projectId = project.project.id, cursor = project.eventCursor + 1;
    const state = (snapshot?: ProjectSnapshot) => deliveredTimelineState(receipt, projectId, cursor, snapshot);
    const delivered = { ...project, eventCursor: cursor,
      editorDocuments: [{ ...editor, revision: receipt.revision }] };
    const pending = { title: receipt.title, status: "pending" };
    assert.deepEqual(state(), pending);
    assert.deepEqual(state(project), pending); // The cached editor still has the earlier revision.
    assert.deepEqual(state({ ...project, editorDocuments: [] }), pending);
    assert.deepEqual(state(delivered), { status: "available", title: receipt.title, revision: receipt.revision });
    assert.deepEqual(state({ ...delivered, editorDocuments: [] }), { status: "missing", title: receipt.title });
    const edited = { ...delivered, eventCursor: cursor + 1,
      editorDocuments: [{ ...editor, revision: receipt.revision + 1 }] };
    assert.equal(state(edited).revision, receipt.revision + 1);
    assert.deepEqual(deliveredTimelineState(receipt, projectId, undefined, edited), state(edited));
  }
  // opening a result inside a hidden locked group rejects before changing visibility or history
  {
    const group = project.canvasItems.find(item => item.kind === "group")!;
    const timeline = project.editorDocuments.find(doc => doc.kind === "timeline")!;
    const item = project.canvasItems.find(item => item.kind === "timeline")!;
    const snapshot = { ...project, canvasItems: [
      { ...group, parentId: null, locked: true, visible: false },
      { ...item, parentId: group.id, locked: false, visible: true },
      { ...owner, parentId: group.id, locked: false, visible: true },
    ] };
    let writes = 0;
    const client = { snapshot, command: async () => { ++writes; } } as unknown as CreationClient;
    const center = () => ({ x: 0, y: 0 });
    await assert.rejects(prepareProjectEditorItem(client, {
      kind: "timeline", projectId: project.project.id, itemId: item.id, editorId: timeline.id, revision: timeline.revision,
    }, center));
    await assert.rejects(prepareProjectEditorItem(client, { kind: "media", asset: output, itemId: owner.id }, center));
    assert.equal(writes, 0);
  }
});

test("opening existing hidden media or an unplaced candidate prepares an editor without project commands", async () => {
  const hidden = { ...owner, visible: false };
  const snapshot = { ...project, canvasItems: [hidden] };
  const client = { snapshot, command: () => assert.fail("read-only editor open") } as unknown as CreationClient;
  const center = () => ({ x: 250, y: 400 });
  const target = { kind: "media" as const, asset: output, itemId: hidden.id };
  assert.deepEqual(await prepareProjectEditorItem(client, target, center), { itemId: hidden.id });
  client.snapshot = { ...snapshot, canvasItems: [] };
  const candidate = await prepareProjectEditorItem(client, { ...target, itemId: null }, center);
  assert.equal(candidate.unplaced?.id, candidate.itemId);
  assert.deepEqual(candidate.unplaced?.binding, { role: "material", objectRef: result.asset });
  assert.deepEqual(client.snapshot.canvasItems, []);
});

// Assistant Resume
const sse = (events: unknown[]) =>
  new Response(
    events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(""),
    { headers: { "Content-Type": "text/event-stream" } },
  );

test("returning to a project replays the running turn from its start", async (t) => {
  const saved = { messages: [], draft: "", assets: [], thinking: "auto", modelSelections: {} };
  const fetch = t.mock.method(globalThis, "fetch", async (url: string) => {
    assert.ok(url.endsWith("/assistant/turns/turn-1/events"));
    return sse([
      { type: "start", conversation: saved },
      { type: "sources", sources: [{ id: "turn1search0", url: "https://example.test/source", title: "Source" }] },
      { type: "delta", text: "继续" },
      { type: "end", conversation: saved, error: null },
    ]);
  });
  const events: ChatEvent[] = [];
  await attachChat("project", "turn-1", new AbortController().signal, (event) =>
    events.push(event),
  );
  assert.deepEqual(
    events.map((event) => event.type),
    ["start", "sources", "delta", "end"],
  );
  assert.deepEqual(events[1], { type: "sources", sources: [{ id: "turn1search0", url: "https://example.test/source", title: "Source" }] });
  assert.equal(fetch.mock.calls[0]!.arguments[1]?.method, undefined);
});

test("a turn that already ended is reported so the saved conversation is read", async (t) => {
  t.mock.method(globalThis, "fetch", async () =>
    Response.json({ detail: "ended", code: "not_found" }, { status: 404 }),
  );
  await assert.rejects(
    attachChat("project", "turn-1", new AbortController().signal, () => {}),
    ChatTurnEnded,
  );
});

test("the running turn id stays out of the conversation that drafts are saved from", async (t) => {
  t.mock.method(globalThis, "fetch", async () =>
    Response.json({
      conversationId: "c",
      messages: [{ id: "m", role: "assistant", text: "", status: "streaming" }],
      draft: "",
      assets: [],
      thinking: "auto",
      modelSelections: {},
      activeTurnId: "turn-1",
    }),
  );
  const result = await conversation("project");
  assert.equal(result.activeTurnId, "turn-1");
  assert.equal("activeTurnId" in result.conversation, false);
  assert.equal(result.conversation.messages[0]!.status, "streaming");
});

test("streaming continuation and plan confirmation recover a lapsed lease once", async (t) => {
  const saved = { messages: [], draft: "", assets: [], thinking: "auto", modelSelections: {} };
  const expired = () =>
    Response.json({ detail: "会话已过期", code: "session_expired" }, { status: 409 });
  let renewedCount = 0;
  setLeaseRecovery(async (projectId) => {
    assert.equal(projectId, "project-1");
    renewedCount += 1;
    return true;
  });
  t.after(() => setLeaseRecovery(undefined));

  let attempts = 0;
  t.mock.method(globalThis, "fetch", async (url: string) => {
    attempts += 1;
    if (attempts === 1 || attempts === 3) return expired();
    assert.ok(url.includes("/continuations/cont-1") || url.includes("/tasks/task-1/confirm-plan"));
    return sse([
      { type: "start", turnId: "seg-1", conversation: saved },
      { type: "end", turnId: "seg-1", nextTurnId: null, conversation: saved, error: null },
    ]);
  });

  const seen: string[] = [];
  await streamDecisionContinuation(
    "project-1",
    "cont-1",
    new AbortController().signal,
    (event) => seen.push(event.type),
  );
  await streamPlanConfirmation(
    "project-1",
    "task-1",
    1,
    new AbortController().signal,
    (event) => seen.push(event.type),
  );
  assert.equal(renewedCount, 2);
  assert.equal(attempts, 4);
  assert.deepEqual(seen, ["start", "end", "start", "end"]);
});

test("an interrupted chained turn after nextTurnId is still reported as interrupted", async (t) => {
  const saved = { messages: [], draft: "", assets: [], thinking: "auto", modelSelections: {} };
  t.mock.method(globalThis, "fetch", async () =>
    sse([
      { type: "start", turnId: "turn-1", conversation: saved },
      { type: "end", turnId: "turn-1", nextTurnId: "turn-2", conversation: saved, error: null },
      { type: "start", turnId: "turn-2", conversation: saved },
      { type: "delta", text: "一半" },
    ]),
  );
  await assert.rejects(
    attachChat("project-1", "turn-1", new AbortController().signal, () => {}),
    /中断|interrupted/i,
  );
});


test("streaming lease recovery is bounded and leaves unrelated conflicts intact", async (t) => {
  let renewals = 0;
  setLeaseRecovery(async () => { renewals += 1; return true; });
  t.after(() => setLeaseRecovery(undefined));
  let code = "session_expired";
  const fetch = t.mock.method(globalThis, "fetch", async () =>
    Response.json({ detail: "Rejected", code }, { status: 409 }),
  );
  const continueTurn = () => streamDecisionContinuation(
    "project", "continuation", new AbortController().signal, () => {},
  );
  await assert.rejects(continueTurn(), { code: "session_expired", status: 409 });
  assert.equal(fetch.mock.calls.length, 2);
  assert.equal(renewals, 1);
  code = "decision_answer_conflict";
  await assert.rejects(continueTurn(), { code, status: 409, message: "Rejected" });
  assert.equal(fetch.mock.calls.length, 3);
  assert.equal(renewals, 1);
});

test("a replace event overwrites the streamed draft while deltas append", async (t) => {
  const saved = { messages: [], draft: "", assets: [], thinking: "auto", modelSelections: {} };
  t.mock.method(globalThis, "fetch", async () => sse([
    { type: "start", conversation: saved },
    { type: "delta", text: "Draft" },
    { type: "delta", text: " line" },
    { type: "replace", text: "Final line" },
    { type: "end", conversation: saved, error: null },
  ]));
  let text = "";
  await attachChat("project", "turn-1", new AbortController().signal, (event) => {
    if (event.type === "delta" || event.type === "replace") text = streamedText(text, event);
  });
  assert.equal(text, "Final line");
  assert.equal(streamedText("Final line", { type: "delta", text: "." }), "Final line.");
});

test("a queued handoff cannot be mistaken for the end of the stream", async (t) => {
  t.mock.method(globalThis, "fetch", async () => sse([
    { type: "end", nextTurnId: "turn-2", conversation: null, error: null },
  ]));
  await assert.rejects(
    attachChat("project", "turn-1", new AbortController().signal, () => {}, (key) => String(key)),
    /assistant.stream.interrupted/,
  );
});

// Assistant Failure
const original = getActiveLocale();

function inLocale<T>(locale: typeof original, run: () => T): T {
  setActiveLocale(locale);
  try { return run(); } finally { setActiveLocale(original); }
}

test("Assistant Failure — translates a stored failure code in the language shown now", () => {
  // translates a stored failure code in the language shown now
  {
    const message = { error: "Claude Code 登录已过期…", errorCode: "agent_cli_login" };
    const chinese = inLocale("zh-CN", () => assistantFailureText(message, tNow));
    const english = inLocale("en-US", () => assistantFailureText(message, tNow));
    assert.equal(chinese, inLocale("zh-CN", () => tNow("assistant.failure.login")));
    assert.equal(english, inLocale("en-US", () => tNow("assistant.failure.login")));
    assert.notEqual(chinese, english);
  }
  // translates the context budget failure in the language shown now
  {
    const message = { error: "本轮上下文超过请求预算。", errorCode: "context_budget_exceeded" };
    const chinese = inLocale("zh-CN", () => assistantFailureText(message, tNow));
    const english = inLocale("en-US", () => assistantFailureText(message, tNow));
    assert.equal(chinese, inLocale("zh-CN", () => tNow("assistant.failure.budget")));
    assert.equal(english, inLocale("en-US", () => tNow("assistant.failure.budget")));
    assert.match(english, /request budget/);
    assert.match(english, /Shorten the current message/);
    assert.match(english, /start a new conversation/);
    assert.match(english, /clear archived conversations/);
    assert.match(chinese, /精简当前消息/);
    assert.match(chinese, /新建对话/);
    assert.match(chinese, /清理已归档对话/);
    assert.notEqual(chinese, english);
  }
  // translates the pi compaction failure in the language shown now
  {
    const message = { error: "Pi 自动压缩上下文连续失败，本轮已停止。", errorCode: "pi_compaction_failed" };
    const chinese = inLocale("zh-CN", () => assistantFailureText(message, tNow));
    const english = inLocale("en-US", () => assistantFailureText(message, tNow));
    assert.equal(chinese, inLocale("zh-CN", () => tNow("assistant.failure.compaction")));
    assert.equal(english, inLocale("en-US", () => tNow("assistant.failure.compaction")));
    assert.match(chinese, /压缩上下文/);
    assert.match(chinese, /新建对话/);
    assert.match(english, /failed to compact/);
    assert.match(english, /Start a new conversation/);
    assert.notEqual(chinese, english);
  }
  // keeps the stored reason for a code the interface does not translate
  {
    assert.equal(assistantFailureText({ error: "Agent 执行失败，请检查后端日志。", errorCode: "operation_rejected" }, tNow),
      "Agent 执行失败，请检查后端日志。");
  }
  // a turn without a stored failure has nothing to say
  {
    assert.equal(assistantFailureText({}, tNow), "");
  }
});

// Assistant Revision
const makeConversation = (patch: Partial<Conversation> = {}): Conversation => ({
  messages: [],
  draft: "NEW-标记",
  assets: [],
  thinking: "auto",
  modelSelections: {},
  conversationId: "conversation-1",
  revision: 4,
  ...patch,
});

test("turns distinguish an automatic image suggestion from the same manual choice", () => {
  const args = {id: "turn", editing: null};
  const modelSelections = { image: "ordinary" };
  for (const automaticImageSelection of [true, false]) {
    const body = turnRequest(makeConversation({ modelSelections, automaticImageSelection }), args);
    assert.equal(body.automaticImageSelection, automaticImageSelection);
    assert.equal(body.modelSelections.image, "ordinary");
  }
});

test("Assistant Revision — turnRequest / makeConversation", () => {
  // an ordinary turn carries no revision identity
  {
    const body = turnRequest(makeConversation(), { id: "turn-2", modelId: "model", editing: null });
    assert.equal(body.revisionOf, undefined);
    assert.equal(body.expectedRevision, undefined);
    assert.equal(body.text, "NEW-标记");
  }
  // an edit names the stopped turn and the revision it was composed on
  {
    const editing = {
      turnId: "turn-stopped",
      conversationId: "conversation-1",
      saved: { draft: "", draftContent: null, assets: [], skills: [] },
    };
    const body = turnRequest(makeConversation(), {
      id: "turn-3", modelId: "model", editing, revision: 4,
    });
    assert.equal(body.revisionOf, "turn-stopped");
    assert.equal(body.expectedRevision, 4);
    assert.equal(body.text, "NEW-标记");
  }
  // an edit keeps the references and skills of the message it revises
  {
    const editing = {
      turnId: "turn-stopped",
      conversationId: "conversation-1",
      saved: { draft: "", draftContent: null, assets: [], skills: [] },
    };
    const body = turnRequest(
      makeConversation({
        assets: [{ id: "asset-1", name: "a", type: "image/png", size: 1, fingerprint: "f" }],
        skills: ["canvas"],
        draftContent: [{ type: "text", text: "NEW-标记" }],
      }),
      { id: "turn-3", modelId: "model", editing, revision: 4 },
    );
    assert.deepEqual(body.assets, ["asset-1"]);
    assert.deepEqual(body.skills, ["canvas"]);
    assert.deepEqual(body.content, [{ type: "text", text: "NEW-标记" }]);
  }
});

// Assistant Citations
const a = { id: "turn1search0", url: "https://example.test/a", title: 'A "quoted" source' };
const b = { id: "turn2view0", url: "https://example.test/b?q=(x)", title: "Source B" };
const cite = (...ids: string[]) => `\uE200cite${ids.map((id) => `\uE202${id}`).join("")}\uE201`;

test("Assistant Citations — cite / assistantCitationFormatter", () => {
  // multiple citation groups resolve actual sources with stable numbering and escaped titles
  {
    const text = `赛果🌊${cite(a.id, b.id)}\n历史${cite(b.id, a.id, a.id)}`;
    const result = assistantCitationFormatter(text, [b, a])(text);
    assert.equal(result, '赛果🌊[\\[1\\]](<https://example.test/a> "A \\"quoted\\" source") [\\[2\\]](<https://example.test/b?q=(x)> "Source B")\n历史[\\[2\\]](<https://example.test/b?q=(x)> "Source B") [\\[1\\]](<https://example.test/a> "A \\"quoted\\" source")');
    assert.doesNotMatch(result, /[\uE200-\uE202]|turn1search0/);
  }
  // ordinary Markdown, inline and fenced code, and quoted protocol examples keep their bytes
  {
    const literal = cite(a.id);
    const text = `# Heading\n\n**中文 English** [ordinary](https://example.test)\n\n\`${literal}\`\n\n\`\`\`text\n${literal}\n\`\`\`\n\n    ${literal}\n`;
    assert.equal(assistantCitationFormatter(text, [a])(text), text);
    const mixed = text + `\nReal${literal}`;
    assert.equal(assistantCitationFormatter(mixed, [a])(mixed), text + '\nReal[\\[1\\]](<https://example.test/a> "A \\"quoted\\" source")');
  }
  // missing and unsafe sources downgrade without inventing links or consuming adjacent prose
  {
    const text = `Before${cite(a.id, b.id)}After\nUnknown\uE200other\uE202ref\uE201End\nPartial\uE200cite\uE202turn3search0 正文`;
    const result = assistantCitationFormatter(text, [{ ...a, url: "javascript:alert(1)" }, { ...b, url: "https://user:secret@example.test" }])(text);
    assert.equal(result, "Before[来源不可用] [来源不可用]After\nUnknown[来源不可用]End\nPartial[来源不可用] 正文");
    assert.doesNotMatch(result, /[\uE200-\uE202]|javascript|secret/);
    const orphan = 'Before\uE202turn1search0\uE201After';
    assert.doesNotMatch(assistantCitationFormatter(orphan)(orphan), /[\uE200-\uE202]|turn1search0/);
  }
  // every streamed prefix hides unfinished protocol and eventually resolves it
  {
    const token = cite(a.id);
    for (let i = 1; i < token.length; i++) {
      const text = `Text${token.slice(0, i)}`;
      assert.equal(assistantCitationFormatter(text, [a], true)(text), "Text");
    }
    const final = `Text${token}`;
    assert.match(assistantCitationFormatter(final, [a], true)(final), /example\.test\/a/);
    const stopped = `Text${token.slice(0, -1)}\nKeep this paragraph`;
    assert.equal(assistantCitationFormatter(stopped)(stopped), "Text[来源不可用]\nKeep this paragraph");
  }
  // formatting after raw Unicode tool offsets keeps tool placement and source numbers
  {
    const prefix = `🌊First${cite(a.id)}`;
    const text = `${prefix}Second${cite(b.id)}`;
    const parts = replyParts({ text, tools: [{ id: "tool", name: "read", status: "complete", textOffset: Array.from(prefix).length }] });
    assert.equal(parts[0].type, "text");
    assert.equal(parts[1].type, "tools");
    const format = assistantCitationFormatter(text, [a, b]);
    const rendered = parts.filter((p) => p.type === "text").map((p) => format(p.text));
    assert.match(rendered[0], /^🌊First\[\\\[1/);
    assert.match(rendered[1], /^Second\[\\\[2/);
    assert.equal(rendered.join(""), format(text));
  }
});

// Assistant Tool Text
test("Assistant Tool Text — setActiveLocale / assistantToolText", () => {
  // agent tool errors never show Chinese in the English reply card
  {
    setActiveLocale("en-US");
    assert.equal(
      assistantToolText("本轮工具入口已关闭。"),
      "The tool entry point is closed for this turn.",
    );
    assert.equal(
      assistantToolText("只能读取不超过 64 KB 的文本素材。"),
      "Only text assets up to 64 KB can be read.",
    );
    assert.equal(
      assistantToolText("新的中文错误"),
      "The tool failed. Expand the details.",
    );
    assert.equal(
      assistantToolText("provider returned 500"),
      "provider returned 500",
    );
    setActiveLocale("zh-CN");
    assert.equal(assistantToolText("本轮工具入口已关闭。"), "本轮工具入口已关闭。");
  }
  // command_conflict and missing_receipt localize by code and keep legacy fallback
  {
    setActiveLocale("en-US");
    assert.equal(
      assistantToolText(
        "工具调用标识被用于不同输入。修改输入后请省略 --operation-id 或使用新的操作标识；如需确认原操作是否已提交，请查询原操作回执。",
        undefined,
        "command_conflict",
      ),
      "The tool call ID was reused with different input. Use a new operation ID for changed input, or inspect the original receipt.",
    );
    assert.equal(
      assistantToolText("工具调用标识被用于不同输入。"),
      "The tool call ID was reused with different input. Use a new operation ID for changed input, or inspect the original receipt.",
    );
    assert.equal(
      assistantToolText("没有该命令的已提交回执。", undefined, "missing_receipt"),
      "No committed receipt was found for this command or operation ID.",
    );
    setActiveLocale("zh-CN");
    assert.equal(
      assistantToolText("工具调用标识被用于不同输入。", undefined, "command_conflict"),
      "工具调用标识被用于不同输入。",
    );
  }
  // image geometry rejections retain their concrete cause in both languages
  {
    setActiveLocale("en-US");
    assert.equal(
      assistantToolText("图片尺寸不符合服务要求。", undefined, "capability_unavailable"),
      "Image dimensions do not meet the service requirements.",
    );
    setActiveLocale("zh-CN");
    assert.equal(
      assistantToolText("图片尺寸不符合服务要求。", undefined, "capability_unavailable"),
      "图片尺寸不符合服务要求。",
    );
  }
  // Antigravity denied actions localize by code
  {
    setActiveLocale("en-US");
    assert.equal(
      assistantToolText("已拒绝：超出 OpenDirector 的放行范围。", undefined, "antigravity_denied_action"),
      "Denied: outside what OpenDirector allows.",
    );
    setActiveLocale("zh-CN");
    assert.equal(
      assistantToolText("已拒绝：超出 OpenDirector 的放行范围。", undefined, "antigravity_denied_action"),
      "已拒绝：超出 OpenDirector 的放行范围。",
    );
  }
  // Asset read errors include recovery steps in the active locale
  {
    for (const [code, chinese, english] of [
      ["asset_not_readable", /请选择.*65,536 字节/, /Choose DOCX, XLSX, CSV.*65,536 bytes/],
      ["csv_encoding", /另存为 UTF-8/, /Save it as UTF-8/],
      ["csv_invalid", /引号是否成对/, /unclosed quotes/],
      ["csv_empty", /添加数据/, /Add data/],
      ["csv_limit", /分成较小/, /Split it into smaller/],
      ["xlsx_invalid", /另存为未加密/, /save an unencrypted/],
      ["xlsx_empty", /取消隐藏/, /unhide/],
      ["xlsx_limit", /拆分工作表/, /Split the sheets/],
    ] as const) {
      setActiveLocale("en-US");
      assert.match(assistantToolText("error", undefined, code), english);
      setActiveLocale("zh-CN");
      assert.match(assistantToolText("error", undefined, code), chinese);
    }
  }
  {
    for (const [code, chinese, english] of [
      ["observation_context_missing", /缺少当前会话上下文/, /conversation context is unavailable/],
      ["observation_context_invalid", /会话标识无效/, /conversation identity is invalid/],
      ["observation_config_unavailable", /模型配置指纹/, /configuration fingerprint is unavailable/],
      ["observation_asset_mismatch", /精确匹配的素材版本/, /exact asset revision/],
    ] as const) {
      setActiveLocale("en-US");
      assert.match(assistantToolText("缺少当前会话上下文，无法记录媒体观察。", undefined, code), english);
      setActiveLocale("zh-CN");
      assert.match(assistantToolText("error", undefined, code), chinese);
    }
  }
});

// Suggested Replies
const marker = "[opendirector-replies]: #";
const body = "有几个方向可以继续。";
const options = ["扩写 A", "扩写 B", "试试混合版", "调整光线", "保存脚本"];
const list = (items: string[]) => items.map((item) => "- " + item).join("\n");
const marked = (items: string[]) => list(items) + "\n\n" + marker;

test("Suggested Replies — list", () => {
  // reads 3 to 5 suggestions after the reply, or without a prefix
  {
    for (const count of [3, 4, 5]) {
      const selected = options.slice(0, count);
      const text = body + "\n\n" + list(selected);
      assert.deepEqual(parseSuggestedReplies(text + "\n\n" + marker), {
        textWithoutMarker: text,
        suggestions: { prefix: body, options: selected },
      });
    }
    assert.deepEqual(parseSuggestedReplies(marked(options)), {
      textWithoutMarker: list(options),
      suggestions: { prefix: "", options },
    });
  }
  // filters each overlong suggestion and keeps the original Markdown for fallback
  {
    const atLimit = "🌊".repeat(80);
    const overLimit = atLimit + "🌊";
    const items = [atLimit, overLimit, options[0], options[1]];
    assert.deepEqual(parseSuggestedReplies(marked(items)), {
      textWithoutMarker: list(items),
      suggestions: { prefix: "", options: [atLimit, options[0], options[1]] },
    });
    const shortList = items.slice(0, 3);
    assert.deepEqual(parseSuggestedReplies(marked(shortList)), {
      textWithoutMarker: list(shortList),
      suggestions: { prefix: "", options: [atLimit, options[0]] },
    });
  }
  // removes the final protocol definition while preserving invalid lists
  {
    for (const markdown of [
      list(options.slice(0, 2)),
      list([...options, "第六项"]),
      list([options[0], options[0], options[1]]),
      list(["**加粗**", options[0], options[1]]),
      list(options.slice(0, 2)) + "\n\n[other-reference]: /guide",
    ]) {
      const text = body + "\n\n" + markdown;
      assert.deepEqual(parseSuggestedReplies(text + "\n\n" + marker), {
        textWithoutMarker: text,
        suggestions: null,
      });
    }
  }
  // ordinary Markdown and literal protocol examples keep their text
  {
    for (const text of [
      list(options),
      list(options) + "\n\n[other-reference]: #",
      marked(options) + "\n\n后续正文",
      '```md\n' + marked(options) + '\n```',
      '```md\n' + marked(options),
    ]) {
      assert.equal(parseSuggestedReplies(text), null, text);
    }
  }
  // hides a streamed marker after a suggestion list and keeps code examples
  {
    const text = body + "\n\n" + list(options);
    assert.equal(hidePartialSuggestionMarker(text + "\n\n[opendirector-rep"), text);
    const code = '```md\n' + list(options) + '\n\n[opendirector-rep';
    assert.equal(hidePartialSuggestionMarker(code), code);
  }
});

// Conversation Empty
function empty(): Conversation {
  return {conversationId: "one", messages: [], draft: "", assets: [], thinking: "auto",
    modelSelections: {agent: null, image: null, video: null, audio: null}};
}

test("Conversation Empty — conversationIsEmpty / empty", () => {
  // empty conversations ignore runtime and thinking settings
  {
    assert.equal(conversationIsEmpty({...empty(), thinking: "high", runtime: "codex",
      runtimeModel: "gpt-model"}), true);
    assert.equal(conversationIsEmpty({...empty(), draft: "  \n\t"}), true);
  }
  // messages, drafts, assets, skills, or draft content make a session reusable-ineligible
  {
    assert.equal(conversationIsEmpty({...empty(), messages: [{id: "m", role: "user", text: "hi",
      status: "complete"}]}), false);
    assert.equal(conversationIsEmpty({...empty(), draft: "还没发送"}), false);
    assert.equal(conversationIsEmpty({...empty(), assets: [{id: "a", name: "clip", type: "video/mp4",
      size: 1, fingerprint: "f"}]}), false);
    assert.equal(conversationIsEmpty({...empty(), skills: ["lookup"]}), false);
    assert.equal(conversationIsEmpty({...empty(), draftContent: [{type: "text", text: "引用"}]}),
      false);
    assert.equal(conversationIsEmpty({...empty(), draftContent: [{type: "text", text: "  \n"}]}),
      true);
    assert.equal(conversationIsEmpty({...empty(), draftContent: [
      {type: "text", text: "  "}, {type: "skill", name: "lookup"}]}), false);
    assert.equal(conversationIsEmpty({...empty(), draftContent: [
      {type: "text", text: "  "}, {type: "reference", assetId: "a", name: "clip"}]}), false);
  }
  // non-string draft text is not treated as empty and does not throw
  {
    const numeric = [{type: "text", text: 123}] as unknown as Conversation["draftContent"];
    const flag = [{type: "text", text: true}] as unknown as Conversation["draftContent"];
    const object = [{type: "text", text: {x: 1}}] as unknown as Conversation["draftContent"];
    assert.equal(draftContentIsEmpty(numeric), false);
    assert.equal(draftContentIsEmpty(flag), false);
    assert.equal(draftContentIsEmpty(object), false);
    assert.equal(conversationIsEmpty({...empty(), draftContent: numeric}), false);
    assert.equal(conversationIsEmpty({...empty(), draftContent: flag}), false);
    assert.equal(conversationIsEmpty({...empty(), draftContent: object}), false);
  }
});

test("decision tool errors show the action to take in both locales", () => {
  const cases = [
    ["decision_answer_conflict", "A different answer was submitted in another tab. Review the saved answer before continuing.", "其他页面已提交不同答案，请核对已保存的回答后再继续。"],
    ["decision_version_invalidated", "This question is no longer valid. Check the current task status before continuing.", "该问题已失效，请查看当前任务状态后再继续。"],
    ["task_waiting_input", "Answer the current question before continuing this task.", "请先回答当前问题，再继续任务。"],
    ["plan_confirmation_required", "Confirm the current plan before modifying the project or starting generation.", "请先确认当前计划，再修改工程或发起生成。"],
    ["project_assistant_busy", "A reply is still running. Wait for it to finish and try again.", "当前回复仍在进行中，请等回复结束后重试。"],
    ["plan_step_reexecution_required", "Choose which completed steps to keep or run again before revising the plan.", "请先选择哪些已完成的步骤要保留或重新执行，再调整计划。"],
    ["plan_revision_stale", "The plan changed. Review the latest version before continuing.", "计划已更新，请查看最新版本后再继续。"],
    ["continuation_status_unknown", "The previous execution status needs verification and was not resent automatically.", "上一轮请求执行状态待核对，未自动重复发送。"],
  ];
  for (const [code, english, chinese] of cases) {
    setActiveLocale("en-US");
    assert.equal(assistantToolText("后端拒绝了操作", undefined, code), english);
    setActiveLocale("zh-CN");
    assert.equal(assistantToolText("Backend rejected the operation", undefined, code), chinese);
  }
});
