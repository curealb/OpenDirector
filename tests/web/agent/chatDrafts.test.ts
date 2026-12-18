import assert from "node:assert/strict";
import test from "node:test";
import type { Conversation } from "../../../apps/web/src/backend/chat.ts";
import { draftOf, flushChatDraft, markDraftSubmitted, rememberChat } from "../../../apps/web/src/backend/chatDrafts.ts";

import { applyCustomAnswerText, clearQuestionDraft, readQuestionDraft, writeQuestionDraft } from "../../../apps/web/src/features/assistant/questionAnswerDrafts.ts";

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

test("draftOf strips revision, activeTurnId, and messages for strict draft endpoints", () => {
  const payload = draftOf(conversation({ activeTurnId: "turn-1", revision: 72 }));
  assert.ok(!("activeTurnId" in payload));
  assert.ok(!("revision" in payload));
  assert.ok(!("messages" in payload));
  assert.deepEqual(Object.keys(payload).sort(), [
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
});

test("queued saves skip a submitted snapshot and still save the next draft", async (t) => {
  const drafts: string[] = [];
  t.mock.method(globalThis, "fetch", async (_url: string, init?: RequestInit) => {
    drafts.push(JSON.parse(String(init?.body)).draft);
    return drafts.length === 1
      ? Response.json({ detail: "Rejected" }, { status: 422 })
      : Response.json({});
  });
  const value = conversation({ draft: "initial" });
  rememberChat("retry", value);
  await assert.rejects(flushChatDraft("retry", { forSend: true }));
  await flushChatDraft("retry");
  await Promise.all([flushChatDraft("retry", { forSend: true }), flushChatDraft("retry")]);
  rememberChat("retry", value);
  await flushChatDraft("retry");
  rememberChat("retry", { ...value, draft: "new" });
  await flushChatDraft("retry");
  assert.deepEqual(drafts, ["initial", "initial", "initial", "new"]);
});

test("a save finishing during retry cannot reopen the submitted snapshot", async (t) => {
  const value = conversation({});
  const drafts: string[] = [];
  t.mock.method(globalThis, "fetch", async (_url: string, init?: RequestInit) => {
    drafts.push(JSON.parse(String(init?.body)).draft);
    markDraftSubmitted("late", value);
    return Response.json({});
  });
  rememberChat("late", value);
  await flushChatDraft("late");
  await flushChatDraft("late");
  rememberChat("late", { ...value, draft: "new" });
  markDraftSubmitted("late", value);
  await flushChatDraft("late");
  assert.deepEqual(drafts, [value.draft, "new"]);
});

test("a busy draft is retried with the same serialized input", async (t) => {
  const bodies: string[] = [];
  t.mock.method(globalThis, "fetch", async (url: string, init?: RequestInit) => {
    assert.ok(url.endsWith("/assistant/draft"));
    assert.equal(init?.method, "PUT");
    bodies.push(String(init.body));
    return new Response(JSON.stringify(bodies.length === 1
      ? { detail: "Busy", code: "storage_busy" } : {}), {
      status: bodies.length === 1 ? 409 : 200,
      headers: { "Content-Type": "application/json", "Retry-After": "1" },
    });
  });
  rememberChat("busy-project", conversation({}));
  await flushChatDraft("busy-project");
  assert.equal(bodies.length, 2);
  assert.equal(bodies[0], bodies[1]);
  assert.equal(JSON.parse(bodies[1]).conversationId, "conversation-1");
});

test("a newer queued draft is saved after the busy draft retry", async (t) => {
  const drafts: string[] = [];
  let started!: () => void;
  const firstRequest = new Promise<void>((resolve) => { started = resolve; });
  t.mock.method(globalThis, "fetch", async (_url: string, init?: RequestInit) => {
    drafts.push(JSON.parse(String(init?.body)).draft);
    started();
    return new Response(JSON.stringify(drafts.length === 1
      ? { detail: "Busy", code: "storage_busy" } : {}), {
      status: drafts.length === 1 ? 409 : 200,
      headers: { "Content-Type": "application/json" },
    });
  });
  rememberChat("queued-project", conversation({ draft: "older" }));
  const older = flushChatDraft("queued-project");
  await firstRequest;
  rememberChat("queued-project", conversation({ draft: "newer" }));
  const newer = flushChatDraft("queued-project");
  await Promise.all([older, newer]);
  assert.deepEqual(drafts, ["older", "older", "newer"]);
});

test("persistent storage contention stops after the bounded retries", async (t) => {
  let requests = 0;
  t.mock.method(globalThis, "fetch", async () => {
    requests++;
    return new Response(JSON.stringify({ detail: "Busy", code: "storage_busy" }), {
      status: 409,
      headers: { "Content-Type": "application/json" },
    });
  });
  rememberChat("still-busy-project", conversation({}));
  await assert.rejects(flushChatDraft("still-busy-project"), { code: "storage_busy" });
  assert.equal(requests, 3);
});

for (const [status, code] of [[409, "revision_conflict"], [409, "operation_rejected"],
  [503, "storage_busy"], [422, "invalid_input"]] as const) {
  test(`draft ${status}/${code} is not automatically retried`, async (t) => {
    let requests = 0;
    t.mock.method(globalThis, "fetch", async () => {
      requests++;
      return new Response(JSON.stringify({ detail: "Rejected", code }), {
        status, headers: { "Content-Type": "application/json" },
      });
    });
    const id = `rejected-${status}-${code}`;
    rememberChat(id, conversation({}));
    await assert.rejects(flushChatDraft(id), { code });
    assert.equal(requests, 1);
  });
}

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
  writeQuestionDraft("draft-switch", "conversation-1", "request-1", {
    duration: applyCustomAnswerText(undefined, "12 seconds"),
    aspect: applyCustomAnswerText(undefined, "Portrait"),
  });
  rememberChat("draft-switch", second);
  const secondSave = flushChatDraft("draft-switch");
  rememberChat("draft-switch", first);
  await Promise.all([firstSave, secondSave, flushChatDraft("draft-switch")]);
  assert.deepEqual(draftOf(first), projected);
  assert.deepEqual(bodies, [projected, draftOf(second), projected]);
  assert.equal(readQuestionDraft("draft-switch", "conversation-1", "request-1").duration.customText, "12 seconds");
  clearQuestionDraft("draft-switch", "conversation-1", "request-1");
});
