import assert from "node:assert/strict";
import test from "node:test";
import {
  initialTurn,
  runtimeName,
  traceRuntime,
  traceSources,
  type ConversationTurn,
} from "../../../apps/web/src/features/assistant/traceTurns.ts";
import {
  barPercent,
  buildTimingOverview,
  MIN_BAR_PERCENT,
  statusBadgeClass,
} from "../../../apps/web/src/features/assistant/traceTimingOverview.ts";
import { createTraceCursor } from "../../../apps/web/src/features/assistant/traceCursor.ts";
import { readTurnJobs, turnJobView, type TurnJob } from "../../../apps/web/src/features/assistant/traceJobs.ts";
import {
  auditFlagText,
  auditModeText,
  auditReasonText,
  auditSnapshotText,
  auditStatusText,
  hasTurnAudit,
  parseTurnAudit,
  readTurnAudit,
} from "../../../apps/web/src/features/assistant/traceAudit.ts";
import { setActiveLocale } from "../../../apps/web/src/i18n/messages.ts";
import { defaultTranslate, translateNow } from "../../../apps/web/src/features/assistant/assistantTranslate.ts";
import {
  traceCategory,
  isThinkingTokenEstimate,
  readableTraceValue,
} from "../../../apps/web/src/features/assistant/traceCategory.ts";
import {
  chatTurnTiming,
  formatElapsed,
  formatTurnDuration,
  turnTiming,
  turnTimingLabel,
  type TurnStatus,
} from "../../../apps/web/src/features/assistant/turnTiming.ts";
import { createHash } from "node:crypto";
import {
  conversationTraceArchive,
  omittedSizeLabel,
  TraceExportError,
  type TraceArchive,
  type TraceExportErrorCode,
} from "../../../apps/web/src/features/assistant/traceExport.ts";
import { parseZip } from "./traceZip.ts";

// Trace Turns
{
  const turn = (id: string, number: number, runtime = "default"): ConversationTurn =>
    ({ id, number, text: id, runtime, model: null, status: "complete" });

  test("Trace Turns — each turn reads its own runtime's log sources", () => {
    // each turn reads its own runtime's log sources
    {
      assert.deepEqual(traceSources("default"), ["model", "opencode"]);
      assert.deepEqual(traceSources("default", "pi"), ["model", "pi"]);
      assert.deepEqual(traceSources("pi"), ["pi"]);
      assert.equal(runtimeName(traceRuntime("default", "pi")), "Pi");
      assert.equal(runtimeName(traceRuntime("default")), "OpenCode");
      assert.deepEqual(traceSources(traceRuntime("codex")), ["codex"]);
      assert.deepEqual(traceSources(traceRuntime("deepseek")), ["deepseek"]);
      assert.equal(runtimeName("deepseek"), "DeepSeek Harness");
      assert.equal(runtimeName("unknown"), "unknown");
    }
    // linked turn is opened, otherwise the latest
    {
      const turns = [turn("a", 1), turn("b", 2, "codex"), turn("c", 3, "deepseek")];
      assert.equal(initialTurn(turns, "a"), "a");
      assert.equal(initialTurn(turns, ""), "c");
      assert.equal(initialTurn(turns, "missing"), "c");
      assert.equal(initialTurn([], "a"), "");
    }
  });
}

// Trace Timing Overview
{
  const turn = (id: string, number: number, durationMs?: unknown, status = "complete") =>
    ({ id, number, text: id, runtime: "default", model: null, status, durationMs });

  test("Trace Timing Overview — buildTimingOverview / turn", () => {
    // multi-turn bars are linear against the longest turn
    {
      const { rows, maxMs, hasTiming } = buildTimingOverview([turn("a", 1, 1000), turn("b", 2, 4000), turn("c", 3, 2000)]);
      assert.equal(maxMs, 4000);
      assert.equal(hasTiming, true);
      assert.deepEqual(rows.map((r) => r.fraction), [0.25, 1, 0.5]);
      assert.deepEqual(rows.map((r) => r.slowest), [false, true, false]);
    }
    // single turn: full bar, not flagged slowest
    {
      const { rows } = buildTimingOverview([turn("a", 1, 500)]);
      assert.equal(rows[0].fraction, 1);
      assert.equal(rows[0].slowest, false);
    }
    // zero duration has a marker and no bar fraction beyond 0
    {
      const { rows } = buildTimingOverview([turn("a", 1, 0), turn("b", 2, 100)]);
      assert.equal(rows[0].zero, true);
      assert.equal(rows[0].kind, "timed");
      assert.equal(rows[0].durationMs, 0);
      assert.equal(rows[1].zero, false);
      const only = buildTimingOverview([turn("a", 1, 0)]);
      assert.equal(only.rows[0].fraction, 0);
      assert.equal(only.rows[0].slowest, false);
      assert.equal(only.hasTiming, true);
    }
    // missing durationMs is unavailable without a bar
    {
      const { rows, hasTiming, maxMs } = buildTimingOverview([turn("a", 1), turn("b", 2, null)]);
      assert.deepEqual(rows.map((r) => r.kind), ["unavailable", "unavailable"]);
      assert.deepEqual(rows.map((r) => r.fraction), [null, null]);
      assert.equal(hasTiming, false);
      assert.equal(maxMs, null);
    }
    // running turn has no duration or bar and does not affect the scale
    {
      const { rows, maxMs } = buildTimingOverview([turn("a", 1, 1000), turn("b", 2, 999999, "streaming")]);
      assert.equal(rows[1].kind, "running");
      assert.equal(rows[1].durationMs, null);
      assert.equal(rows[1].fraction, null);
      assert.equal(maxMs, 1000);
    }
  });

  test("Trace Timing Overview — stopped and interrupted keep status and bar when duration is valid", () => {
    // stopped and interrupted keep status and bar when duration is valid
    {
      const { rows } = buildTimingOverview([turn("a", 1, 2000, "stopped"), turn("b", 2, 1000, "interrupted"), turn("c", 3, undefined, "stopped")]);
      assert.deepEqual(rows.map((r) => r.status), ["stopped", "interrupted", "stopped"]);
      assert.deepEqual(rows.map((r) => r.kind), ["timed", "timed", "unavailable"]);
      assert.equal(rows[1].fraction, 0.5);
    }
    // magnitudes from ms to hours stay linear with a minimum visible width
    {
      const { rows } = buildTimingOverview([turn("a", 1, 5), turn("b", 2, 3_600_000)]);
      assert.ok((rows[0].fraction as number) < 0.001);
      assert.equal(barPercent(rows[0].fraction as number), MIN_BAR_PERCENT);
      assert.equal(barPercent(1), 100);
      assert.equal(barPercent(0), 0);
      assert.equal(barPercent(0.5), 50);
    }
    // rows are keyed by turn id, not index
    {
      const { rows } = buildTimingOverview([turn("x", 1, 10), turn("y", 2, 20)]);
      assert.deepEqual(rows.map((r) => r.id), ["x", "y"]);
      assert.deepEqual(rows.map((r) => r.number), [1, 2]);
    }
    // reordered input keeps ids attached to their data; ties keep input order
    {
      const { rows } = buildTimingOverview([turn("c", 3, 30), turn("a", 1, 10), turn("b", 2, 20), turn("d", 2, 25)]);
      assert.deepEqual(rows.map((r) => r.id), ["a", "b", "d", "c"]);
      assert.equal(rows.find((r) => r.id === "c")?.durationMs, 30);
      assert.equal(rows.find((r) => r.id === "a")?.durationMs, 10);
    }
    // equal slowest turns are all marked
    {
      const { rows } = buildTimingOverview([turn("a", 1, 50), turn("b", 2, 50), turn("c", 3, 10)]);
      assert.deepEqual(rows.map((r) => r.slowest), [true, true, false]);
    }
  });

  test("Trace Timing Overview — timestamps are never used to infer duration", () => {
    // timestamps are never used to infer duration
    {
      const { rows } = buildTimingOverview([{ ...turn("a", 1), startedAt: "2024-01-01T00:00:00Z", finishedAt: "2024-01-01T00:00:09Z" }]);
      assert.equal(rows[0].kind, "unavailable");
      assert.equal(rows[0].durationMs, null);
    }
    // garbage input never throws
    {
      const inputs: unknown[] = [null, undefined, 5, "x", {}, [null, undefined, 1, "a", [], {}],
        [turn("a", 1, Number.NaN), turn("b", 2, -5), turn("c", 3, Infinity), turn("d", 4, "10"), turn("e", 5, {})],
        [{ id: 1, number: "2" }, { id: "", number: 1 }, { id: "z" }, { id: "w", number: NaN, status: 7 }]];
      for (const input of inputs) assert.doesNotThrow(() => buildTimingOverview(input));
      const { rows } = buildTimingOverview(inputs[6]);
      assert.ok(rows.every((r) => r.kind === "unavailable" && r.fraction === null));
      assert.deepEqual(buildTimingOverview(null).rows, []);
      const odd = buildTimingOverview(inputs[7]);
      assert.deepEqual(odd.rows.map((r) => r.id), ["z", "w"]);
    }
    // unrecognised status gets a neutral badge class, recognised ones keep theirs
    {
      const { rows } = buildTimingOverview([turn("a", 1, 100, "weird"), turn("b", 2, 100, "stopped"), turn("c", 3, 100)]);
      assert.equal(rows[0].status, null);
      assert.equal(statusBadgeClass(rows[0].status), "is-turn-unknown");
      assert.equal(statusBadgeClass(rows[1].status), "is-turn-stopped");
      assert.equal(statusBadgeClass(rows[2].status), "is-turn-complete");
    }
  });
}

// Trace Cursor
{
  test("a live DeepSeek cursor merges split updates, retains snapshots and drains at completion", async (context) => {
    function event(sessionUpdate: string, text: string) {
      return JSON.stringify({ native: { jsonrpc: "2.0", params: { update: {
        sessionUpdate, messageId: "a", content: { type: "text", text },
      } } } }) + "\n";
    }
    const initial = Buffer.from(event("agent_message_chunk", "先检查"));
    const delta = Buffer.from(event("agent_message_chunk", "场景。"));
    const split = delta.indexOf(Buffer.from("场")) + 1;
    const responses = [
      new Response(initial, { headers: { "X-Trace-Cursor": "1:2:100", "X-Trace-Running": "1" } }),
      new Response(delta.subarray(0, split), { headers: { "X-Trace-Cursor": "1:2:200", "X-Trace-Running": "1" } }),
      new Response(delta.subarray(split), { headers: { "X-Trace-Cursor": "1:2:300", "X-Trace-Running": "0" } }),
    ];
    const fetch = context.mock.method(globalThis, "fetch", async () => responses.shift());
    const cursor = createTraceCursor("deepseek");
    const initialRead = await cursor.read("/traces/turn", {}, true);
    const partialRead = await cursor.read("/traces/turn", {}, true);
    const terminal = await cursor.read("/traces/turn", {}, true);
    assert.equal(partialRead.snapshot, initialRead.snapshot);
    assert.equal(partialRead.follow, true);
    assert.equal(terminal.follow, false);
    assert.equal(terminal.more, false);
    assert.equal(initialRead.snapshot.rows.length, 1);
    assert.equal(terminal.snapshot.rows.length, 1);
    assert.partialDeepStrictEqual(initialRead.snapshot.rows[0], { native: { part: { text: "先检查" } } });
    assert.partialDeepStrictEqual(terminal.snapshot.rows[0], { native: { part: { text: "先检查场景。" } } });
    assert.deepEqual(fetch.mock.calls.map((call) => call.arguments[0]), [
      "/traces/turn/deepseek?cursor=", "/traces/turn/deepseek?cursor=1%3A2%3A100",
      "/traces/turn/deepseek?cursor=1%3A2%3A200",
    ]);
  });

  test("a Pi cursor updates one tool row across chunks without mutating earlier snapshots", async (context) => {
    const responses = [
      new Response(JSON.stringify({ native: {
        type: "tool_execution_start", toolCallId: "call-1", toolName: "read", args: { path: "scene.txt" },
      } }) + "\n", { headers: { "X-Trace-Cursor": "1:2:100", "X-Trace-Running": "1" } }),
      new Response(JSON.stringify({ native: {
        type: "tool_execution_end", toolCallId: "call-1",
        result: { content: [{ type: "text", text: "scene" }] },
      } }) + "\n", { headers: { "X-Trace-Cursor": "1:2:200", "X-Trace-Running": "0" } }),
    ];
    context.mock.method(globalThis, "fetch", async () => responses.shift());
    const cursor = createTraceCursor("pi");
    const initial = await cursor.read("/traces/turn", {}, true);
    const final = await cursor.read("/traces/turn", {}, true);
    assert.equal(final.snapshot.rows.length, 1);
    assert.partialDeepStrictEqual(initial.snapshot.rows[0], {
      native: { type: "tool_use", part: { state: { status: "in_progress" } } },
    });
    assert.partialDeepStrictEqual(final.snapshot.rows[0], {
      native: { type: "tool_use", part: { tool: "read", state: {
        status: "completed", input: { path: "scene.txt" }, output: "scene",
      } } },
    });
  });
}

// Trace Jobs
{
  const t = defaultTranslate;
  setActiveLocale("en-US");
  const base = { callId: "c", commandId: "k", errorDetails: null, asset: null, adopted: false };
  const job = (over: Partial<TurnJob>): TurnJob => ({ jobId: "j", status: "running", ...base, ...over });
  const ok = (body: unknown) => ({ ok: true, json: async () => body });

  test("Trace Jobs — multiple jobs keep order and localized status", async () => {
    // multiple jobs keep order and localized status
    {
      const jobs = await readTurnJobs(ok([job({ jobId: "a", status: "queued" }), job({ jobId: "b" })]));
      assert.deepEqual(jobs.map((j) => turnJobView(j, t).key), ["a", "b"]);
      assert.equal(turnJobView(jobs[0], t).statusText, "Queued");
      assert.equal(turnJobView(jobs[1], t).statusText, "Running");
    }
    // succeeded job shows its asset and adoption
    {
      const view = turnJobView(job({
        status: "succeeded", adopted: true,
        asset: { assetId: "a1", revision: 2, fingerprint: "f", kind: "image" } as TurnJob["asset"],
      }), t);
      assert.equal(view.assetText, "Result: image a1 r2");
      assert.equal(view.adoptedText, "Adopted");
      assert.equal(view.errorText, null);
    }
    // failed job shows the localized failure
    {
      const view = turnJobView(job({
        status: "failed",
        errorDetails: { message: "生成服务暂时不可用。", category: "provider" } as TurnJob["errorDetails"],
      }), t);
      assert.equal(view.statusText, "Failed");
      assert.ok(view.errorText && !/[\u4e00-\u9fff]/.test(view.errorText));
    }
    // empty response yields no jobs
    {
      assert.deepEqual(await readTurnJobs(ok([])), []);
    }
    // non-ok, malformed or throwing responses yield no jobs
    {
      assert.deepEqual(await readTurnJobs({ ok: false, json: async () => [job({})] }), []);
      assert.deepEqual(await readTurnJobs(ok({ detail: "x" })), []);
      assert.deepEqual(await readTurnJobs({ ok: true, json: async () => { throw new Error("bad"); } }), []);
    }
  });

  test("status and asset text follow the active locale", () => {
    setActiveLocale("zh-CN");
    try {
      const view = turnJobView(job({ status: "succeeded", asset: { assetId: "a1", revision: 2, fingerprint: "f", kind: "image" } as TurnJob["asset"] }), t);
      assert.equal(view.statusText, "已完成");
      assert.equal(view.assetText, "结果：image a1 r2");
    } finally {
      setActiveLocale("en-US");
    }
  });
}

{
  const t = defaultTranslate;
  setActiveLocale("en-US");
  const ok = (body: unknown) => ({ ok: true, json: async () => body });

  test("Trace Audit — parses metadata and keeps unknown or malformed fields safe", async () => {
    {
      const audit = parseTurnAudit({
        memory: {
          mode: "shadow",
          envelope: { version: "v2", bytes: 120, dropped: 1, sections: ["rules"] },
          capability: {
            reason: "image_input_ready",
            modelSupportsImage: true,
            runtimeSupportsImage: true,
            policyEnabled: false,
          },
          model: "vision-agent",
          runtime: "default",
          snapshotSource: "full-render",
          fallback: { memory: "snapshot_fallback" },
          cardCount: 2,
          activeObservations: 3,
          observationCounts: { accepted: 2, rejected: 1 },
          observations: [
            { status: "accepted", reason: "observation_accepted", assetRef: { assetId: "a1" } },
            { status: "rejected", reason: "observation_asset_mismatch", assetId: "a2" },
            null,
            { secret: "drop" },
          ],
        },
        attachment: {
          enabled: true,
          reason: "image_input_model_unsupported",
          selectedCount: 0,
          totalBytes: 0,
          candidateCount: 1,
          candidates: [
            { assetId: "a1", status: "omitted", reason: "image_input_model_unsupported", mimeType: "image/png", bytes: 1600 },
            { status: "omitted" },
          ],
          omitted: [],
        },
        ignored: { userText: "not rendered" },
      });
      assert.equal(hasTurnAudit(audit), true);
      assert.equal(audit.memory?.mode, "shadow");
      assert.equal(audit.memory?.envelopeVersion, "v2");
      assert.equal(audit.memory?.envelopeBytes, 120);
      assert.equal(audit.memory?.envelopeDropped, 1);
      assert.equal(audit.memory?.snapshotFallback, "snapshot_fallback");
      assert.equal(audit.memory?.accepted, 2);
      assert.equal(audit.memory?.rejected, 1);
      assert.deepEqual(audit.memory?.observations.map((entry) => entry.assetId), ["a1", "a2"]);
      assert.equal(audit.attachment?.reason, "image_input_model_unsupported");
      assert.deepEqual(audit.attachment?.candidates.map((entry) => entry.assetId), ["a1", null]);
    }
    {
      const empty = parseTurnAudit(null);
      assert.equal(hasTurnAudit(empty), false);
      assert.equal(empty.memory, null);
      assert.equal(empty.attachment, null);
      assert.deepEqual(await readTurnAudit(ok({})), empty);
      assert.deepEqual(await readTurnAudit({ ok: false, json: async () => ({ memory: { mode: "shadow" } }) }), empty);
      assert.deepEqual(await readTurnAudit(ok([])), empty);
      assert.deepEqual(await readTurnAudit({ ok: true, json: async () => { throw new Error("bad"); } }), empty);
      const corrupt = parseTurnAudit({
        memory: { mode: 7, envelope: "bad", observations: "bad", observationCounts: { accepted: "2" } },
        attachment: { reason: 7, candidates: [null, 1], selectedCount: -4 },
      });
      assert.equal(corrupt.memory?.mode, "unknown");
      assert.equal(corrupt.memory?.envelopeVersion, null);
      assert.deepEqual(corrupt.memory?.observations, []);
      assert.equal(corrupt.memory?.accepted, 0);
      assert.equal(corrupt.attachment?.reason, null);
      assert.deepEqual(corrupt.attachment?.candidates, []);
      assert.equal(corrupt.attachment?.selectedCount, 0);
    }
  });

  test("Trace Audit — every reason code and label follows the active locale", async () => {
    const audit = await readTurnAudit(ok({
      memory: { mode: "auto", observations: [{ status: "accepted", reason: "observation_accepted" }] },
      attachment: { enabled: true, reason: "image_input_ready", selectedCount: 1, totalBytes: 1917 },
    }));
    assert.equal(audit.memory?.mode, "auto");
    assert.equal(audit.attachment?.totalBytes, 1917);
    setActiveLocale("zh-CN");
    try {
      assert.equal(auditReasonText("image_input_ready", t), "图片输入已就绪");
      assert.equal(auditReasonText("image_attachment_budget", t), "图片附件超出本轮预算");
      assert.equal(auditReasonText("observation_asset_mismatch", t), "观察素材引用不匹配");
      assert.equal(auditReasonText("storage_busy", t), "存储正忙");
      assert.equal(auditReasonText("unknown_future_code", t), "未知原因");
      assert.equal(auditModeText("shadow", t), "影子");
      assert.equal(auditModeText("future", t), "未知");
      assert.equal(auditStatusText("omitted", t), "已省略");
      assert.equal(auditStatusText("future", t), "未知");
      assert.equal(auditSnapshotText("full-render", t), "完整渲染");
      assert.equal(auditSnapshotText("future", t), "未知");
      for (const key of ["__proto__", "constructor", "toString"]) {
        assert.equal(auditReasonText(key, t), "未知原因");
        assert.equal(auditModeText(key, t), "未知");
        assert.equal(auditStatusText(key, t), "未知");
        assert.equal(auditSnapshotText(key, t), "未知");
      }
      assert.equal(auditFlagText(true, t), "是");
      assert.equal(auditFlagText(false, t), "否");
      assert.equal(auditFlagText(null, t), "未知");
    } finally {
      setActiveLocale("en-US");
    }
    assert.equal(auditReasonText("image_input_ready", t), "Image input ready");
    assert.equal(auditReasonText("unknown_future_code", t), "Unknown reason");
    assert.equal(auditModeText("shadow", t), "Shadow");
    assert.equal(auditStatusText("omitted", t), "Omitted");
    for (const key of ["__proto__", "constructor", "toString"]) {
      assert.equal(auditReasonText(key, t), "Unknown reason");
      assert.equal(auditModeText(key, t), "Unknown");
      assert.equal(auditStatusText(key, t), "Unknown");
      assert.equal(auditSnapshotText(key, t), "unknown");
    }
    assert.equal(auditFlagText(false, t), "no");
  });
}

// Trace Category
{
  test("Trace Category — harness roles share semantic trace colors", () => {
    // harness roles share semantic trace colors
    {
      for (const type of ["message", "assistant", "event", undefined]) {
        assert.equal(traceCategory(type, "user"), "user");
        assert.equal(traceCategory(type, "developer"), "system");
        assert.equal(traceCategory(type, "system"), "system");
      }
      for (const type of ["plan", "context", "turn_context", "session_meta"]) assert.equal(traceCategory(type), "context");
      for (const type of ["tool_use", "tool_result", "command_execution", "chat.tool_call", "chat.tool_result"]) assert.equal(traceCategory(type), "tool");
      for (const type of ["agent_message", "chat.delta", "text"]) assert.equal(traceCategory(type), "assistant");
    }
    // Claude thinking token estimates are hidden without hiding real trace content
    {
      assert.equal(isThinkingTokenEstimate({ type: "system", subtype: "thinking_tokens" }), true);
      for (const event of [undefined, { type: "system", subtype: "init" },
        { type: "system", subtype: "task_notification" }, { type: "reasoning" },
        { type: "assistant" }, { type: "tool" }])
        assert.equal(isThinkingTokenEstimate(event), false);
    }
    // trace display removes signatures and encrypted blocks while retaining readable reasoning and tools
    {
      const original = { message: { content: [
        { type: "thinking", thinking: "Readable thought", signature: "opaque" },
        { type: "redacted_thinking", data: "ciphertext" },
        { type: "encrypted_thinking", data: "ciphertext" },
        { type: "tool_use", name: "shell", input: { command: "pwd" } },
        { type: "text", text: "Reply" },
      ] }, encrypted_content: "ciphertext" };
      const before = structuredClone(original);
      assert.deepEqual(readableTraceValue(original), { message: { content: [
        { type: "thinking", thinking: "Readable thought" },
        { type: "tool_use", name: "shell", input: { command: "pwd" } },
        { type: "text", text: "Reply" },
      ] } });
      assert.deepEqual(original, before);
    }
  });
}

// Turn Timing
{
  test("Turn Timing — durations use ms below a second, seconds below a minute, then minutes and hours", () => {
    // durations use ms below a second, seconds below a minute, then minutes and hours
    {
      assert.equal(formatTurnDuration(0), "0 ms");
      assert.equal(formatTurnDuration(820), "820 ms");
      assert.equal(formatTurnDuration(999), "999 ms");
      assert.equal(formatTurnDuration(1000), "1.0 s");
      assert.equal(formatTurnDuration(12400), "12.4 s");
      assert.equal(formatTurnDuration(59949), "59.9 s");
      assert.equal(formatTurnDuration(59999), "1m 0s");
      assert.equal(formatTurnDuration(60000), "1m 0s");
      assert.equal(formatTurnDuration(125000), "2m 5s");
      assert.equal(formatTurnDuration(3_599_000), "59m 59s");
      assert.equal(formatTurnDuration(3_725_000), "1h 2m");
    }
    // zero is a real duration, unknown and invalid values are not
    {
      assert.equal(formatTurnDuration(0), "0 ms");
      for (const value of [null, undefined, Number.NaN, -1, Infinity, "12" as unknown as number])
        assert.equal(formatTurnDuration(value), null);
    }
    // fractional milliseconds round instead of showing 1000 ms
    {
      assert.equal(formatTurnDuration(999.6), "1.0 s");
    }
    // Chat and Trace render the same duration for every runtime
    {
      const t = (key: string) => key;
      for (const runtime of ["default", "codex", "claude", "deepseek", "jiuwenswarm"]) {
        const turn: ConversationTurn = { id: "a", number: 1, text: "", runtime, model: null, status: "complete", durationMs: 12400 };
        assert.equal(traceRuntime(runtime).length > 0, true);
        assert.equal(turnTiming(turn, t as never).duration, "12.4 s");
        assert.equal(turnTimingLabel({ status: turn.status, durationMs: turn.durationMs }, t as never), "trace.turn.status.complete · 12.4 s");
      }
    }
    // running turns and turns without a recorded duration show no duration
    {
      const t = (key: string) => key;
      assert.equal(turnTimingLabel({ status: "streaming", durationMs: 5 }, t as never), null);
      for (const status of ["complete", "stopped", "interrupted"] as TurnStatus[]) {
        assert.equal(turnTimingLabel({ status }, t as never), null);
        assert.equal(turnTimingLabel({ status, durationMs: null }, t as never), null);
        assert.equal(turnTiming({ status, durationMs: null }, t as never).duration, null);
      }
    }
  });

  test("status wording is localized from the shared keys", () => {
    for (const [locale, word] of [["en-US", "Completed"], ["zh-CN", "已完成"]] as const) {
      setActiveLocale(locale);
      assert.equal(turnTimingLabel({ status: "complete", durationMs: 12400 }, translateNow), `${word} · 12.4 s`);
    }
  });

  setActiveLocale("en-US");

  test("Turn Timing — chat line does not repeat the stopped or interrupted word the panel already shows", () => {
    // chat line does not repeat the stopped or interrupted word the panel already shows
    {
      const t = ((key: string) => key) as never;
      assert.equal(chatTurnTiming({ status: "complete", durationMs: 12400 }, t), "trace.turn.status.complete · 12.4 s");
      assert.equal(chatTurnTiming({ status: "stopped", durationMs: 3100 }, t), "3.1 s");
      assert.equal(chatTurnTiming({ status: "interrupted", durationMs: 820 }, t), "820 ms");
      assert.equal(chatTurnTiming({ status: "stopped" }, t), null);
      assert.equal(chatTurnTiming({ status: "streaming", durationMs: 5 }, t), null);
    }
    // the live timer ticks in whole seconds and never goes negative
    {
      assert.equal(formatElapsed(0), "0s");
      assert.equal(formatElapsed(999), "0s");
      assert.equal(formatElapsed(59_999), "59s");
      assert.equal(formatElapsed(65_000), "1m 05s");
      assert.equal(formatElapsed(3_599_000), "59m 59s");
      assert.equal(formatElapsed(3_723_000), "1h 02m 03s");
      assert.equal(formatElapsed(-5000), "0s");
      assert.equal(formatElapsed(Number.NaN), "0s");
    }
  });
}

// Trace Export
{
  const encoder = new TextEncoder();
  const MiB = 1024 * 1024;
  const turn = (id: string, number: number, runtime: string = "default",
    status: ConversationTurn["status"] = "complete"): ConversationTurn =>
    ({ id, number, text: "A request", runtime, model: "test", status });
  const sha = (bytes: Uint8Array) => createHash("sha256").update(bytes).digest("hex");

  type Log = Uint8Array | null | number | (() => Response);
  type Setup = {
    turns: ConversationTurn[];
    /** Index responses after the first one (default: unchanged). */
    later?: ConversationTurn[][];
    logs?: Record<string, Log>;
    jobs?: (turnId: string) => Response;
  };
  /** Fake API: trace index, per-source logs (bytes, 404 for null, status number, or custom) and Jobs. */
  function api(setup: Setup, calls: string[] = []): typeof fetch {
    let indexCalls = 0;
    return async (input, init) => {
      const url = String(input);
      calls.push(url);
      assert.equal((init?.headers as Record<string, string>)?.["X-OpenDirector-Request"], "1");
      if (url.endsWith("/trace")) {
        const turns = indexCalls === 0 ? setup.turns : setup.later?.[indexCalls - 1] ?? setup.turns;
        indexCalls++;
        return Response.json({ conversationId: "c", turns });
      }
      if (url.endsWith("/jobs"))
        return setup.jobs?.(url.split("/").at(-2)!) ?? Response.json([{ jobId: "job-1", status: "failed", adopted: false }]);
      const log = Object.entries(setup.logs ?? {}).find(([suffix]) => url.endsWith(suffix))?.[1];
      if (log === undefined || log === null) return new Response(null, { status: 404 });
      if (typeof log === "number") return new Response("denied", { status: log });
      if (typeof log === "function") return log();
      return new Response(log as Uint8Array<ArrayBuffer>);
    };
  }
  async function zipOf(blob: Blob) { return parseZip(new Uint8Array(await blob.arrayBuffer())); }
  async function failure(work: Promise<unknown>, code: TraceExportErrorCode): Promise<TraceExportError> {
    const error = await work.then(() => undefined, (cause: unknown) => cause);
    assert.ok(error instanceof TraceExportError, String(error));
    assert.equal(error.code, code, error.message);
    return error;
  }
  /** Response whose body is a hand-made reader so cancel/release calls can be observed. */
  function spyResponse(read: () => Promise<ReadableStreamReadResult<Uint8Array>>, headers: Record<string, string> = {}) {
    const spy = { cancelled: 0, released: 0 };
    const response = {
      ok: true, status: 200, headers: new Headers(headers),
      body: { getReader: () => ({ read, cancel: async () => { spy.cancelled++; }, releaseLock: () => { spy.released++; } }),
        cancel: async () => undefined },
    } as unknown as Response;
    return { spy, response };
  }

  test("Trace Export — conversationTraceArchive / api", async () => {
    // central directory offset, size and entry count are valid and independent of the writer
    {
      const model = encoder.encode('{"prompt":"sk-demo-sensitive"}\n');
      const runtime = encoder.encode('not-json\n{"tool":{"output":"秘密"}}\n{"unfinished":');
      const blob = await conversationTraceArchive("project", "c", {
        generatedAt: "2026-11-25T00:00:00Z",
        fetcher: api({ turns: [turn("a", 1), turn("b", 2, "codex")],
          logs: { "/a/model": model, "/a/opencode": runtime, "/b/codex": new Uint8Array() } }),
      });
      const bytes = new Uint8Array(await blob.arrayBuffer());
      const { entries, cdOffset, cdSize } = parseZip(bytes);
      assert.deepEqual(entries.map((entry) => entry.name),
        ["manifest.json", "turn-0001/model.jsonl", "turn-0001/opencode.jsonl", "turn-0002/codex.jsonl"]);
      const eocd = new DataView(bytes.buffer, bytes.byteLength - 22);
      assert.equal(eocd.getUint16(10, true), 4, "entry count");
      assert.equal(eocd.getUint32(12, true), cdSize);
      assert.equal(eocd.getUint32(16, true), cdOffset);
      assert.equal(cdOffset + cdSize + 22, bytes.byteLength);
      const files = new Map(entries.map((entry) => [entry.name, entry.data]));
      assert.deepEqual(files.get("turn-0001/model.jsonl"), model);
      assert.deepEqual(files.get("turn-0001/opencode.jsonl"), runtime);
      assert.equal(files.get("turn-0002/codex.jsonl")?.length, 0);
      assert.equal(blob.type, "application/zip");
    }
    // manifest lists sources, byte counts, snapshot semantics and job lookup state
    {
      const { entries } = await zipOf(await conversationTraceArchive("p", "c", {
        fetcher: api({ turns: [turn("a", 1), turn("b", 2, "codex"), turn("c", 3, "claude"), turn("p1", 4, "pi"), turn("d", 5, "../../secret")],
          logs: { "/a/model": encoder.encode("m\n"), "/a/opencode": encoder.encode("raw\n"),
            "/b/codex": encoder.encode("x\n"), "/c/claude": null, "/p1/pi": encoder.encode('{"native":{"type":"session"}}\n') },
          jobs: (id) => id === "a" || id === "p1" ? Response.json([]) : id === "b" ? Response.json([{ jobId: "job-1", status: "failed", adopted: false }])
            : new Response("boom", { status: 500 }) }),
      }));
      const manifest = JSON.parse(new TextDecoder().decode(entries[0]!.data));
      assert.equal(manifest.format, "opendirector-original-trace-archive");
      assert.match(manifest.snapshot, /not an atomic snapshot/);
      assert.ok(manifest.warning.includes("credentials"));
      assert.deepEqual(manifest.turns[0].sources, [
        { source: "model", file: "turn-0001/model.jsonl", bytes: 2, status: "included" },
        { source: "opencode", file: "turn-0001/opencode.jsonl", bytes: 4, status: "included" }]);
      assert.deepEqual([manifest.turns[0].jobs, manifest.turns[0].jobsStatus], [[], "ok"], "no linked jobs");
      assert.equal(manifest.turns[1].jobs[0].jobId, "job-1");
      assert.deepEqual([manifest.turns[2].jobs, manifest.turns[2].jobsStatus], [null, "unavailable"], "lookup failed");
      assert.deepEqual(manifest.turns[2].sources, [{ source: "claude", status: "missing" }]);
      assert.deepEqual(manifest.turns[3].sources, [{ source: "pi", file: "turn-0004/pi.jsonl", bytes: 30, status: "included" }]);
      assert.equal(manifest.turns[4].sources[0].status, "unsupported");
    }
    // default trace exports keep the engine used by each turn across a desktop upgrade
    {
      const calls: string[] = [];
      const bytes = encoder.encode("trace");
      const { entries } = await zipOf(await conversationTraceArchive("p", "c", {
        fetcher: api({ turns: [turn("old", 1), { ...turn("new", 2), traceEngine: "pi" }, turn("local", 3, "pi")],
          logs: { "/old/model": bytes, "/old/opencode": bytes, "/new/model": bytes, "/new/pi": bytes, "/local/pi": bytes } }, calls),
      }));
      assert.deepEqual(entries.map(entry => entry.name), ["manifest.json",
        "turn-0001/model.jsonl", "turn-0001/opencode.jsonl", "turn-0002/model.jsonl", "turn-0002/pi.jsonl", "turn-0003/pi.jsonl"]);
      assert.equal(calls.some(url => url.endsWith("/local/model") || url.endsWith("/new/opencode")), false);
    }
    // 48 MiB single source is exported byte for byte under the 64 MiB total cap
    {
      const big = new Uint8Array(48 * MiB);
      for (let index = 0; index < big.length; index += 4099) big[index] = (index * 31) & 0xff;
      const { entries } = await zipOf(await conversationTraceArchive("p", "c", {
        fetcher: api({ turns: [turn("a", 1, "codex")], logs: { "/a/codex": big } }),
      }));
      const file = entries.find((entry) => entry.name === "turn-0001/codex.jsonl")!;
      assert.equal(file.size, 48 * MiB);
      assert.equal(sha(file.data), sha(big));
    }
  });

  const manifestOf = (entries: { name: string; data: Uint8Array }[]) =>
    JSON.parse(new TextDecoder().decode(entries.find((entry) => entry.name === "manifest.json")!.data));

  test("Trace Export — api / turn", async () => {
    // total cap includes ZIP overhead: a source that fits alone is omitted, not fatal
    {
      const raw = encoder.encode("x".repeat(1000));
      const fits = api({ turns: [turn("a", 1, "codex")], logs: { "/a/codex": raw } });
      const whole = await conversationTraceArchive("p", "c", { fetcher: fits, maxArchiveBytes: 4096 });
      assert.deepEqual(whole.omitted, []);
      const archive = await conversationTraceArchive("p", "c", { fetcher: fits, maxArchiveBytes: 1100 });
      assert.deepEqual(archive.omitted, [{ turn: 1, source: "codex", bytes: 1000, exact: false }],
        "limit allows the raw bytes but not the headers; no Content-Length, so the size is a lower bound");
      const { entries } = await zipOf(archive);
      assert.deepEqual(entries.map((entry) => entry.name), ["manifest.json"]);
      assert.deepEqual(manifestOf(entries).turns[0].sources, [
        { source: "codex", status: "omitted", reason: "exceeds-remaining-budget", bytesAtLeast: 1000 }]);
    }
    // every cap yields either a ZIP within the cap whose manifest matches it, or tooLarge for the manifest alone
    {
      const logs = { "/a/model": new Uint8Array(300), "/a/opencode": new Uint8Array(200), "/b/codex": new Uint8Array(100) };
      const fetcher = api({ turns: [turn("a", 1), turn("b", 2, "codex")], logs });
      let produced = 0;
      let dropped = 0;
      for (let cap = 200; cap <= 2200; cap += 13) {
        let archive: TraceArchive;
        try { archive = await conversationTraceArchive("p", "c", { fetcher, maxArchiveBytes: cap }); } catch (error) {
          assert.ok(error instanceof TraceExportError && error.code === "tooLarge" && error.detail.source === "manifest.json", String(error));
          continue;
        }
        produced++;
        assert.ok(archive.size <= cap, `cap ${cap}: archive is ${archive.size} bytes`);
        const { entries } = await zipOf(archive);
        const sources = manifestOf(entries).turns.flatMap((item: { sources: { source: string; file?: string; status: string }[] }) => item.sources);
        const names = new Set(entries.map((entry) => entry.name));
        for (const source of sources) {
          if (source.status === "included") assert.ok(names.has(source.file!), `cap ${cap}: ${source.file} listed and present`);
          else assert.equal(source.file, undefined);
        }
        assert.equal(sources.filter((item: { status: string }) => item.status === "omitted").length, archive.omitted.length);
        assert.equal(names.size - 1, sources.filter((item: { status: string }) => item.status === "included").length);
        if (archive.omitted.some((item) => item.exact)) dropped++;
      }
      assert.ok(produced > 20 && dropped > 0, "range exercises sources dropped to make room for the manifest");
    }
    // sources over the cumulative cap are omitted and cancelled, and later sources are still packed
    {
      const chunk = new Uint8Array(600);
      const stream = (reader: { cancelled: number }) => () => new Response(new ReadableStream<Uint8Array>({
        pull(controller) { controller.enqueue(chunk); }, cancel() { reader.cancelled++; } }));
      const chunked = { cancelled: 0 };
      const later = encoder.encode("kept\n");
      const first = await conversationTraceArchive("p", "c", {
        maxArchiveBytes: 3000,
        fetcher: api({ turns: [turn("a", 1, "codex"), turn("b", 2, "claude"), turn("c", 3, "pi")],
          logs: { "/a/codex": chunk, "/b/claude": stream(chunked), "/c/pi": later } }),
      });
      assert.equal(chunked.cancelled, 1, "unbounded stream was cancelled");
      assert.equal(first.omitted.length, 1);
      assert.deepEqual([first.omitted[0]!.turn, first.omitted[0]!.source, first.omitted[0]!.exact], [2, "claude", false]);
      const { entries } = await zipOf(first);
      assert.deepEqual(entries.map((entry) => entry.name), ["manifest.json", "turn-0001/codex.jsonl", "turn-0003/pi.jsonl"]);
      const manifest = manifestOf(entries);
      assert.equal(manifest.turns[1].sources[0].status, "omitted");
      assert.ok(manifest.turns[1].sources[0].bytesAtLeast > 0 && manifest.turns[1].sources[0].bytes === undefined);

      const declared = spyResponse(async () => ({ done: true, value: undefined }), { "content-length": String(70 * MiB) });
      let bodyCancelled = 0;
      (declared.response.body as { cancel: () => Promise<void> }).cancel = async () => { bodyCancelled++; };
      const second = await conversationTraceArchive("p", "c", {
        fetcher: api({ turns: [turn("a", 1, "codex")], logs: { "/a/codex": () => declared.response } }),
      });
      assert.equal(bodyCancelled, 1, "oversized declared length cancels the body without reading it");
      assert.deepEqual(second.omitted, [{ turn: 1, source: "codex", bytes: 70 * MiB, exact: true }]);
      assert.equal(declared.spy.cancelled, 0, "the body was never read");
      assert.deepEqual(manifestOf((await zipOf(second)).entries).turns[0].sources, [
        { source: "codex", status: "omitted", reason: "exceeds-remaining-budget", bytes: 70 * MiB }]);
    }
  });

  test("Trace Export — a stream that outgrows its declared length is omitted with the observed count as a lower bound", async () => {
    // a stream that outgrows its declared length is omitted with the observed count as a lower bound
    {
      const chunk = new Uint8Array(600);
      let cancelled = 0;
      const lying = () => new Response(new ReadableStream<Uint8Array>({
        pull(controller) { controller.enqueue(chunk); }, cancel() { cancelled++; } }), { headers: { "content-length": "100" } });
      const archive = await conversationTraceArchive("p", "c", {
        maxArchiveBytes: 3000,
        fetcher: api({ turns: [turn("a", 1, "codex")], logs: { "/a/codex": lying } }),
      });
      assert.equal(cancelled, 1);
      assert.equal(archive.omitted.length, 1);
      const [item] = archive.omitted;
      assert.deepEqual([item!.turn, item!.source, item!.exact], [1, "codex", false]);
      assert.ok(item!.bytes > 100, "the declared 100 is not reported as the size");
      const [source] = manifestOf((await zipOf(archive)).entries).turns[0].sources;
      assert.equal(source.bytes, undefined);
      assert.equal(source.bytesAtLeast, item!.bytes);
    }
    // omitted size labels never round a lower bound up
    {
      const label = (bytes: number, exact: boolean) => omittedSizeLabel({ turn: 1, source: "model", bytes, exact });
      assert.equal(label(MiB * 2.56, true), "2.6 MiB");
      assert.equal(label(MiB * 9.96, true), "10.0 MiB");
      assert.equal(label(MiB * 9.96, false), "≥ 9.9 MiB", "a carry into 10 would claim more than was read");
      assert.equal(label(MiB * 10.6, true), "11 MiB");
      assert.equal(label(MiB * 10.6, false), "≥ 10 MiB");
      assert.equal(label(MiB * 65, false), "≥ 65 MiB");
      assert.equal(label(1000, false), "≥ 0.0 MiB");
    }
    // a huge model log is omitted with its size while the runtime log is still exported
    {
      const huge = spyResponse(async () => ({ done: true, value: undefined }), { "content-length": String(Math.trunc(1.27 * 1024 * MiB)) });
      (huge.response.body as { cancel: () => Promise<void> }).cancel = async () => undefined;
      const runtime = encoder.encode('{"type":"text"}\n');
      const archive = await conversationTraceArchive("p", "c", {
        fetcher: api({ turns: [turn("a", 1)], logs: { "/a/model": () => huge.response, "/a/opencode": runtime } }),
      });
      const { entries } = await zipOf(archive);
      assert.deepEqual(entries.map((entry) => entry.name), ["manifest.json", "turn-0001/opencode.jsonl"]);
      assert.deepEqual(manifestOf(entries).turns[0].sources, [
        { source: "model", status: "omitted", reason: "exceeds-remaining-budget", bytes: Math.trunc(1.27 * 1024 * MiB) },
        { source: "opencode", file: "turn-0001/opencode.jsonl", bytes: runtime.length, status: "included" }]);
    }
  });

  for (const status of [403, 500]) {
    test(`HTTP ${status} on a source fails the export and names turn and source`, async () => {
      const error = await failure(conversationTraceArchive("p", "c", {
        fetcher: api({ turns: [turn("a", 1, "codex"), turn("b", 2, "claude")],
          logs: { "/a/codex": encoder.encode("ok\n"), "/b/claude": status } }),
      }), "read");
      assert.deepEqual([error.detail.turn, error.detail.source, error.detail.status], [2, "claude", status]);
    });
  }

  test("Trace Export — conversationTraceArchive", async () => {
    // 404 marks only that source missing
    {
      const { entries } = await zipOf(await conversationTraceArchive("p", "c", {
        fetcher: api({ turns: [turn("a", 1, "opencode")], logs: { "/a/model": null, "/a/opencode": encoder.encode("r\n") } }),
      }));
      const manifest = JSON.parse(new TextDecoder().decode(entries[0]!.data));
      assert.equal(manifest.turns[0].sources[0].status, "missing");
      assert.deepEqual(entries.map((entry) => entry.name), ["manifest.json", "turn-0001/opencode.jsonl"]);
    }
    // a stream cut short of its Content-Length is an error, never a shorter file
    {
      let sent = false;
      const short = spyResponse(async () => sent ? { done: true, value: undefined }
        : (sent = true, { done: false, value: new Uint8Array(10) }), { "content-length": "100" });
      const error = await failure(conversationTraceArchive("p", "c", {
        fetcher: api({ turns: [turn("a", 1, "codex")], logs: { "/a/codex": () => short.response } }),
      }), "incomplete");
      assert.deepEqual([error.detail.turn, error.detail.source], [1, "codex"]);
    }
    // a network error mid-stream fails the export and cancels and releases the reader
    {
      let reads = 0;
      const broken = spyResponse(async () => {
        if (reads++ === 0) return { done: false, value: new Uint8Array(10) };
        throw new TypeError("terminated");
      });
      await failure(conversationTraceArchive("p", "c", {
        fetcher: api({ turns: [turn("a", 1, "codex")], logs: { "/a/codex": () => broken.response } }),
      }), "incomplete");
      assert.deepEqual(broken.spy, { cancelled: 1, released: 1 });
    }
    // a stalled request times out with turn and source
    {
      const stalled: typeof fetch = async (input, init) => {
        const url = String(input);
        if (url.endsWith("/trace")) return Response.json({ conversationId: "c", turns: [turn("a", 1, "codex")] });
        return new Promise<Response>(() => { void init; }); // ignores the signal on purpose
      };
      const error = await failure(conversationTraceArchive("p", "c", { fetcher: stalled, requestTimeoutMs: 20 }), "timeout");
      assert.deepEqual([error.detail.turn, error.detail.source], [1, "codex"]);
    }
    // a stalled body times out and releases the reader
    {
      const stalled = spyResponse(() => new Promise<never>(() => {}));
      const error = await failure(conversationTraceArchive("p", "c", {
        requestTimeoutMs: 20,
        fetcher: api({ turns: [turn("a", 1, "codex")], logs: { "/a/codex": () => stalled.response } }),
      }), "timeout");
      assert.equal(error.detail.source, "codex");
      assert.deepEqual(stalled.spy, { cancelled: 1, released: 1 });
    }
  });

  test("Trace Export — failure / conversationTraceArchive", async () => {
    // the whole export is bounded as well as each request
    {
      const slow: typeof fetch = async (input) => {
        const url = String(input);
        if (url.endsWith("/trace")) return Response.json({ conversationId: "c", turns: [turn("a", 1, "codex"), turn("b", 2, "codex")] });
        if (url.endsWith("/jobs")) return Response.json([]);
        await new Promise((resolve) => setTimeout(resolve, 30));
        return new Response("x\n");
      };
      await failure(conversationTraceArchive("p", "c", { fetcher: slow, requestTimeoutMs: 1000, totalTimeoutMs: 45 }), "timeout");
    }
    // cancelling releases the reader and reports aborted
    {
      const stalled = spyResponse(() => new Promise<never>(() => {}));
      const controller = new AbortController();
      const pending = conversationTraceArchive("p", "c", {
        signal: controller.signal,
        fetcher: api({ turns: [turn("a", 1, "codex")], logs: { "/a/codex": () => stalled.response } }),
      });
      await new Promise((resolve) => setTimeout(resolve, 20));
      controller.abort();
      await failure(pending, "aborted");
      assert.deepEqual(stalled.spy, { cancelled: 1, released: 1 });
      await failure(conversationTraceArchive("p", "c", { signal: controller.signal, fetcher: api({ turns: [] }) }), "aborted");
    }
    // a running turn blocks export before any source is read
    {
      const calls: string[] = [];
      const error = await failure(conversationTraceArchive("p", "c", {
        fetcher: api({ turns: [turn("a", 1, "codex"), turn("b", 2, "codex", "streaming")] }, calls),
      }), "running");
      assert.equal(error.detail.turn, 2);
      assert.ok(!calls.some((url) => url.includes("/traces/")), calls.join("\n"));
    }
    // the click-time recheck uses the server's current status, not what the page showed
    {
      // The page believed every turn was complete; the index now reports the latest as streaming.
      await failure(conversationTraceArchive("p", "c", {
        fetcher: api({ turns: [turn("a", 1, "codex", "streaming")], logs: { "/a/codex": encoder.encode("x\n") } }),
      }), "running");
    }
    // a turn that starts running or changes during the reads rejects the export
    {
      const logs = { "/a/codex": encoder.encode("x\n") };
      await failure(conversationTraceArchive("p", "c", {
        fetcher: api({ turns: [turn("a", 1, "codex")], later: [[turn("a", 1, "codex", "streaming")]], logs }),
      }), "running");
      await failure(conversationTraceArchive("p", "c", {
        fetcher: api({ turns: [turn("a", 1, "codex")], later: [[turn("a", 1, "codex"), turn("b", 2, "codex")]], logs }),
      }), "changed");
      await failure(conversationTraceArchive("p", "c", {
        fetcher: api({ turns: [turn("a", 1, "codex")], later: [[turn("a", 1, "codex", "stopped")]], logs }),
      }), "changed");
    }
  });

  test("Trace Export — a failing trace index is an error naming the index", async () => {
    // a failing trace index is an error naming the index
    {
      const error = await failure(conversationTraceArchive("p", "c", {
        fetcher: async () => new Response("nope", { status: 403 }),
      }), "read");
      assert.deepEqual([error.detail.source, error.detail.status], ["trace index", 403]);
    }
    // the independent ZIP parser rejects the old writer's EOCD defect (central directory size + 12)
    {
      const blob = await conversationTraceArchive("p", "c", {
        fetcher: api({ turns: [turn("a", 1, "codex")], logs: { "/a/codex": encoder.encode("x\n") } }),
      });
      const bytes = new Uint8Array(await blob.arrayBuffer());
      parseZip(bytes);
      const view = new DataView(bytes.buffer, bytes.byteLength - 22);
      view.setUint32(12, view.getUint32(12, true) + 12, true);
      assert.throws(() => parseZip(bytes), /does not end at EOCD/);
    }
    // antigravity trace source is exported byte for byte
    {
      const raw = encoder.encode('{"native":{"event":"init","conversation_id":"c1"}}\n');
      const { entries } = await zipOf(await conversationTraceArchive("p", "c", {
        fetcher: api({ turns: [turn("a", 1, "antigravity")], logs: { "/a/antigravity": raw } }),
      }));
      const file = entries.find((entry) => entry.name === "turn-0001/antigravity.jsonl")!;
      assert.deepEqual(file.data, raw);
      const manifest = JSON.parse(new TextDecoder().decode(entries[0]!.data));
      assert.deepEqual(manifest.turns[0].sources, [
        { source: "antigravity", file: "turn-0001/antigravity.jsonl", bytes: raw.byteLength, status: "included" },
      ]);
    }
  });
}
