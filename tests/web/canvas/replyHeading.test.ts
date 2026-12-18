import assert from "node:assert/strict";
import test from "node:test";
import type { ChatMessage } from "../../../apps/web/src/backend/chat.ts";
import { headingCatalogRuntimes, replyModelLine } from "../../../apps/web/src/features/canvas/replyHeading.ts";
import { translate } from "../../../apps/web/src/i18n/messages.ts";
import type { Translate } from "../../../apps/web/src/i18n/I18nProvider.tsx";

const zh = ((key, params) => translate("zh-CN", key, params)) as Translate;
const en = ((key, params) => translate("en-US", key, params)) as Translate;
const runtimes = [
  { id: "default", label: "Default" }, { id: "codex", label: "Codex" }, { id: "antigravity", label: "Antigravity" },
  { id: "deepseek", label: "DeepSeek Harness" }, { id: "claude", label: "Claude Code" },
] as const;
const reply = (fields: Partial<ChatMessage>) => ({ runtime: undefined, model: undefined, ...fields }) as ChatMessage;

test("a CLI-default turn names the model the CLI reported, never the catalog default", () => {
  const catalogs = { claude: [{ id: "sonnet", label: "Sonnet 5.5", efforts: [], isDefault: true }, { id: "opus", label: "Opus 5.5", efforts: [] }] };
  const turn = { runtime: "claude", modelIsCliDefault: true } as const;
  assert.equal(replyModelLine(reply({ ...turn, reportedModel: "opus" }), runtimes, catalogs, en), "Opus 5.5 - Claude Code");
  assert.equal(replyModelLine(reply({ ...turn, reportedModel: "claude-x" }), runtimes, {}, en), "claude-x - Claude Code");
  const deepseek = { runtime: "deepseek", modelIsCliDefault: true, reportedModel: "DeepSeek-V4.1-Flash" } as const;
  const changed = { deepseek: [{ id: '["a","pro"]', label: "DeepSeek-V4-Pro", efforts: [], isDefault: true }] };
  for (const catalog of [{}, changed]) {
    assert.equal(replyModelLine(reply(deepseek), runtimes, catalog, en), "DeepSeek-V4.1-Flash - DeepSeek Harness");
  }
});

test("until the CLI reports a model, running or finished, it says CLI default model", () => {
  const catalogs = { claude: [{ id: "sonnet", label: "Sonnet 5.5", efforts: [], isDefault: true }] };
  for (const status of ["streaming", "complete"] as const) {
    assert.equal(replyModelLine(reply({ runtime: "claude", modelIsCliDefault: true, status }), runtimes, catalogs, zh), "CLI 默认模型 - Claude Code");
  }
  assert.equal(replyModelLine(reply({ runtime: "antigravity", modelIsCliDefault: true }), runtimes, {}, en), "CLI default model - Antigravity");
});

test("an explicit model uses its catalog label when loaded, else the recorded id", () => {
  const catalogs = { claude: [{ id: "sonnet", label: "Sonnet 5.5", efforts: [] }] };
  assert.equal(replyModelLine(reply({ runtime: "claude", model: "sonnet" }), runtimes, catalogs, en), "Sonnet 5.5 - Claude Code");
  assert.equal(replyModelLine(reply({ runtime: "claude", model: "opus" }), runtimes, catalogs, en), "opus - Claude Code");
});

test("DeepSeek keeps its harness name without a catalog and is not repeated", () => {
  assert.equal(replyModelLine(reply({ runtime: "deepseek", model: "ds-internal" }), runtimes, {}, en), "DeepSeek Harness");
  const catalogs = { deepseek: [{ id: "ds-internal", label: "DeepSeek V4", efforts: [] }] };
  assert.equal(replyModelLine(reply({ runtime: "deepseek", model: "ds-internal" }), runtimes, catalogs, en), "DeepSeek V4 - DeepSeek Harness");
});

test("the built-in runtime, unknown runtimes and turns without a model add no CLI suffix or nothing", () => {
  assert.equal(replyModelLine(reply({ runtime: "default", model: "Qwen" }), runtimes, {}, en), "Qwen");
  assert.equal(replyModelLine(reply({ runtime: "codex", model: "gpt-x" }), [], {}, en), "gpt-x");
  assert.equal(replyModelLine(reply({ runtime: "codex" }), runtimes, {}, en), null);
});

test("headings fetch catalogs only for reported CLI-default turns and DeepSeek", () => {
  const messages = [
    { role: "assistant", runtime: "codex", modelIsCliDefault: true, status: "streaming" },
    { role: "assistant", runtime: "pi", modelIsCliDefault: true, status: "complete" },
    { role: "assistant", runtime: "claude", modelIsCliDefault: true, reportedModel: "opus" },
    { role: "assistant", runtime: "claude", model: "sonnet" },
    { role: "assistant", runtime: "deepseek", model: "ds" },
    { role: "assistant", runtime: "default", modelIsCliDefault: true },
    { role: "user", runtime: "pi", modelIsCliDefault: true },
  ] as ChatMessage[];
  assert.deepEqual(headingCatalogRuntimes(messages), ["claude", "deepseek"]);
});
