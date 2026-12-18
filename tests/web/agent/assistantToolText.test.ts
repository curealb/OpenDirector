import test from "node:test";
import assert from "node:assert/strict";
import { assistantToolText } from "../../../apps/web/src/features/assistant/assistantToolText.ts";
import { setActiveLocale } from "../../../apps/web/src/i18n/messages.ts";

test("agent tool errors never show Chinese in the English reply card", () => {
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
});

test("command_conflict and missing_receipt localize by code and keep legacy fallback", () => {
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
});

test("image geometry rejections retain their concrete cause in both languages", () => {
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
});

test("Antigravity denied actions localize by code", () => {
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
});

test("Asset read errors include recovery steps in the active locale", () => {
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
});

test("decision tool errors show the action to take in both locales", () => {
  const cases = [
    ["task_waiting_input", "Answer the current question before continuing this task.", "请先回答当前问题，再继续任务。"],
    ["plan_confirmation_required", "Confirm the current plan before modifying the project or starting generation.", "请先确认当前计划，再修改工程或发起生成。"],
    ["plan_revision_stale", "The plan version changed. Confirm the latest plan before continuing.", "计划版本已变更，请确认最新计划后再继续。"],
    ["continuation_status_unknown", "The previous execution status needs verification and was not resent automatically.", "上一轮请求执行状态待核对，未自动重复发送。"],
  ];
  for (const [code, english, chinese] of cases) {
    setActiveLocale("en-US");
    assert.equal(assistantToolText("后端拒绝了操作", undefined, code), english);
    setActiveLocale("zh-CN");
    assert.equal(assistantToolText("Backend rejected the operation", undefined, code), chinese);
  }
});
