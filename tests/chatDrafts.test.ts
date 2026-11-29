import assert from "node:assert/strict";
import test from "node:test";
import type { Conversation } from "../src/backend/chat.ts";
import { draftOf, flushChatDraft, rememberChat } from "../src/backend/chatDrafts.ts";
import { applyCustomAnswerText, clearQuestionDraft, readQuestionDraft, writeQuestionDraft } from "../src/canvas/questionAnswerDrafts.ts";

const conversation = (extra: Record<string, unknown>): Conversation =>
  ({
    conversationId: "conversation-1",
    draft: "写一段开场",
    draftContent: null,
    assets: [],
    thinking: "auto",
    builtinModelThinking: {},
    modelSelections: {},
    runtime: "default",
    runtimeModel: null,
    harnessModels: {},
    skills: [],
    messages: [],
    ...extra,
  }) as unknown as Conversation;

test("the saved draft sends only the fields the draft endpoint takes", async (t) => {
  let body: Record<string, unknown> = {};
  t.mock.method(
    globalThis,
    "fetch",
    async (url: string, init?: RequestInit) => {
      assert.ok(url.endsWith("/assistant/draft"));
      assert.equal(init?.method, "PUT");
      body = JSON.parse(String(init?.body));
      return new Response(JSON.stringify({}), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    },
  );
  // A conversation read while a reply is running carries activeTurnId.
  rememberChat("project-1", conversation({
    activeTurnId: "turn-1",
    decisions: [{ requestId: "request-1", status: "waiting_input" }],
    tasks: [{ taskId: "task-1", stage: "waiting_confirmation" }],
  }));
  await flushChatDraft("project-1");
  assert.ok(!("activeTurnId" in body), "activeTurnId must not be echoed back");
  assert.ok(!("messages" in body), "the transcript is not part of a draft");
  assert.ok(!("decisions" in body), "question records are not draft fields");
  assert.ok(!("tasks" in body), "task records are not draft fields");
  assert.deepEqual(Object.keys(body).sort(), [
    "assets",
    "builtinModelThinking",
    "conversationId",
    "draft",
    "draftContent",
    "harnessModels",
    "modelSelections",
    "runtime",
    "runtimeModel",
    "skills",
    "thinking",
  ]);
  assert.equal(body.draft, "写一段开场");
});

test("question drafts and conversation switches preserve ordinary chat draft fields", async (t) => {
  const bodies: unknown[] = [];
  t.mock.method(globalThis, "fetch", async (_url: string, init?: RequestInit) => {
    bodies.push(JSON.parse(String(init?.body)));
    return new Response("{}", { headers: { "Content-Type": "application/json" } });
  });
  const first = conversation({ draft: "Ordinary chat", draftContent: [{ type: "text", text: "Ordinary chat" }] });
  const second = conversation({ conversationId: "conversation-2", draft: "Another conversation" });
  const projected = draftOf(first);
  rememberChat("draft-switch", first);
  const firstSave = flushChatDraft("draft-switch");
  writeQuestionDraft("draft-switch", "task-1", "request-1", {
    duration: applyCustomAnswerText(undefined, "12 seconds"),
    aspect: applyCustomAnswerText(undefined, "Portrait"),
  });
  rememberChat("draft-switch", second);
  const secondSave = flushChatDraft("draft-switch");
  rememberChat("draft-switch", first);
  await Promise.all([firstSave, secondSave, flushChatDraft("draft-switch")]);
  assert.deepEqual(draftOf(first), projected);
  assert.deepEqual(bodies, [projected, draftOf(second), projected]);
  assert.equal(readQuestionDraft("draft-switch", "task-1", "request-1").duration.customText, "12 seconds");
  clearQuestionDraft("draft-switch", "task-1", "request-1");
});
