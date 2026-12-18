import assert from "node:assert/strict";
import test from "node:test";
import type { ChatMessage, ChatTool } from "../../../apps/web/src/backend/chat.ts";
import {
  shouldShowPlanConfirmation, activityProgress, activitySegments, narrationTitle, replyParts, replySections, segmentProgress, toolCounts,
  toolDisplayStatus, toolKind,
} from "../../../apps/web/src/features/assistant/assistantActivity.ts";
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

const call = (
  id: string, offset: number, name: string, status: ChatTool["status"] = "complete",
  args?: Record<string, unknown>,
): ChatTool => ({ id, textOffset: offset, name, status, ...(args ? { arguments: args } : {}) });
const reply = (text: string, tools: ChatTool[], status: ChatMessage["status"] = "complete"): ChatMessage => ({
  id: "reply", role: "assistant", status, text, tools,
});
const len = (text: string) => Array.from(text).length;

test("narrated runs (Claude Code, OpenCode, Codex): each narration opens a segment over its calls", () => {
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
});

test("silent runs (agy, Pi): calls before any narration form the start segment", () => {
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
});

test("a short line after the last call is the running segment, and keeps its place when a call follows", () => {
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
});

test("a tail that grows past one line streams as the reply, and blank tails open no segment", () => {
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
});

test("the last segment stays live while the model thinks after its calls", () => {
  const { segments } = activitySegments(reply("", [call("cli:1", 0, "opendirector query")], "streaming"));
  assert.equal(segments[0].state, "running");
});

test("segment identity is stable while a long run appends calls", () => {
  const a = "批量更新。";
  const tools = Array.from({ length: 1000 }, (_, index) => call(`cli:${index}`, len(a), "opendirector canvas text update"));
  const early = activitySegments(reply(a, tools.slice(0, 1), "streaming")).segments;
  const late = activitySegments(reply(a, tools, "streaming")).segments;
  assert.equal(early[0].id, late[0].id);
  assert.equal(late[0].tools.length, 1000);
});

test("blank narration joins the previous segment, and calls cut off by a stop read as interrupted", () => {
  const message = reply("  \n", [call("a", 0, "bash"), call("b", 3, "bash", "running")], "stopped");
  const { segments } = activitySegments(message);
  assert.equal(segments.length, 1);
  assert.deepEqual(segments[0].tools.map((t) => t.id), ["a", "b"]);
  assert.equal(segments[0].state, "interrupted");
});

test("narration titles drop citation markers and collapse whitespace", () => {
  assert.equal(narrationTitle("查到了citeturn0search0 两个\n  结果"), "查到了 两个 结果");
});

test("segment progress counts completed and failed calls", () => {
  assert.deepEqual(segmentProgress([call("a", 0, "x"), call("b", 0, "x", "failed"), call("c", 0, "x", "running")]),
    { done: 1, total: 3, failed: 1 });
});

test("call icons are chosen by name and arguments, the same for every harness", () => {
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
});
