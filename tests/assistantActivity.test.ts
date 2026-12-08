import assert from "node:assert/strict";
import test from "node:test";
import type { ChatMessage, ChatTool } from "../src/backend/chat.ts";
import { activityProgress, replyParts, replySections, shouldShowPlanConfirmation, toolCounts, toolDisplayStatus } from "../src/canvas/assistantActivity.ts";
import type { DecisionRecord, DecisionTask } from "../src/canvas/decisionTypes.ts";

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

const tool = (id: string, offset: number, status: ChatTool["status"] = "complete"): ChatTool => ({
  id, textOffset: offset, name: "web_fetch", status,
});
const message = (tools: ChatTool[], text = ""): ChatMessage => ({
  id: "reply", role: "assistant", status: "streaming", text, tools,
});

test("groups adjacent calls while preserving public messages and Unicode boundaries", () => {
  const parts = replyParts(message([
    tool("a", 0), tool("b", 0), tool("c", 2), tool("d", 2),
  ], "🌊查结果"));
  assert.deepEqual(parts, [
    { type: "tools", id: "a", tools: [tool("a", 0), tool("b", 0)] },
    { type: "text", id: "text-c", text: "🌊查" },
    { type: "tools", id: "c", tools: [tool("c", 2), tool("d", 2)] },
    { type: "text", id: "tail", text: "结果" },
  ]);
});

test("keeps one stable group identity as a large call sequence grows", () => {
  const tools = Array.from({ length: 1000 }, (_, index) => tool(String(index), 0));
  const before = replyParts(message(tools.slice(0, 1)));
  const after = replyParts(message(tools));
  assert.equal(before[0].id, after[0].id);
  assert.equal(after.length, 1);
  assert.equal(after[0].type, "tools");
  if (after[0].type === "tools") assert.equal(after[0].tools.length, 1000);
  assert.equal(tools.length, 1000);
});

test("renders text-only and empty messages without synthetic activities", () => {
  assert.deepEqual(replyParts(message([], "完成")), [{ type: "text", id: "tail", text: "完成" }]);
  assert.deepEqual(replyParts(message([])), []);
});

test("clamps historical tool offsets without losing or repeating text", () => {
  const parts = replyParts(message([tool("a", -1), tool("b", 20), tool("c", 1)], "结果"));
  assert.deepEqual(parts.filter((part) => part.type === "text").map((part) => part.text), ["结果"]);
  assert.deepEqual(parts.filter((part) => part.type === "tools").flatMap((part) => part.tools.map((call) => call.id)), ["a", "b", "c"]);
});

test("activity progress follows running calls, thinking and plan state", () => {
  const reply = message([tool("a", 0, "running"), tool("b", 0, "running")]);
  assert.equal(activityProgress(reply, true), "正在执行：读取网页（2 项进行中）");
  reply.tools = [tool("a", 0, "complete")];
  assert.equal(activityProgress(reply, true), "正在思考…");
  assert.equal(activityProgress(reply, false), "思考中…");
  assert.equal(activityProgress({ ...reply, plan: [{ content: "检查结果", status: "in_progress" }] }, false), "正在执行计划：检查结果");
});


test("folds intermediate narration and calls while keeping final reply outside", () => {
  const input = message([tool("a", 3), tool("b", 6)], "准备中处理中完成");
  const live = replySections(input);
  assert.equal(live.reply.length, 0);
  assert.equal(live.activity.length, 5);
  const done = replySections({ ...input, status: "complete" });
  assert.deepEqual(done.reply, [{ type: "text", id: "tail", text: "完成" }]);
  assert.equal(done.activity.length, 4);
  assert.equal(replySections({ ...message([], "直接回复"), status: "complete" }).activity.length, 0);
});

test("completed waits count by tool completion and separate expired windows from satisfied or zero-duration queries", () => {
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
});
