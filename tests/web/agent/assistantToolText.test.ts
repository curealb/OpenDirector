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
