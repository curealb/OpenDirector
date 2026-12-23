import assert from "node:assert/strict";
import test from "node:test";
import type { TestContext } from "node:test";
import {
  rememberedHarnessModel,
  rememberAgentSelection,
  restoreAgentSelection,
  separateApiModelSelection,
  builtinThinking,
  mediaPreference,
  preferredMediaModel,
  rememberMediaSelection,
} from "../../../apps/web/src/features/assistant/agentPreferences.ts";
import {
  type Conversation,
  chatRuntimeInventory,
  chatRuntimeStatus,
  streamPlanConfirmation,
  type RuntimeInfo,
} from "../../../apps/web/src/backend/chat.ts";
import {
  ASSISTANT_LAYOUT_KEY,
  readAssistantLayoutPreference,
  saveAssistantLayoutPreference,
} from "../../../apps/web/src/features/assistant/assistantLayoutPreference.ts";
import {
  draftOf,
  flushChatDraft,
  markDraftSubmitted,
  rememberChat,
  settleChatDraft,
  currentChat,
} from "../../../apps/web/src/backend/chatDrafts.ts";
import {
  applyCustomAnswerText,
  clearQuestionDraft,
  readQuestionDraft,
  writeQuestionDraft,
} from "../../../apps/web/src/features/assistant/questionAnswerDrafts.ts";
import { doubleShiftDetector } from "../../../apps/web/src/features/assistant/doubleShift.ts";
import { getEditingState } from "../../../apps/web/src/backend/editSession.ts";
import { creationClient } from "../../../apps/web/src/backend/creationClient.ts";
import type { ProjectSnapshot } from "../../../apps/web/src/contracts/generated.ts";
import { request, rotateSession } from "../../../apps/web/src/backend/api.ts";
import {
  openBackendProject,
  openBackendProjectCanvas,
  releaseBackendProject,
  requireActiveBackendProject,
} from "../../../apps/web/src/backend/projects.ts";

// Agent Preferences
{
  function storage() {
    const values = new Map<string, string>();
    return {getItem: (key: string) => values.get(key) ?? null,
      setItem: (key: string, value: string) => {values.set(key, value);}};
  }
  function draft(conversationId = "one"): Conversation {
    return {conversationId, messages: [], draft: "保留输入", assets: [], thinking: "auto",
      modelSelections: {agent: null, image: "image-model", video: null, audio: null}};
  }

  test("restoring older drafts clears API config IDs copied to CLI preferences", () => {
    const apiId = "f9fe61de-58e2-472e-a969-3f618eabca93";
    const legacy: Conversation = { ...draft(), runtime: "codex", runtimeModel: apiId,
      modelSelections: { agent: apiId }, harnessModels: { codex: apiId, claude: "last-sonnet" } };
    const local = storage();
    rememberAgentSelection("old", legacy, local);

    for (const restored of [restoreAgentSelection("old", legacy, storage()), restoreAgentSelection("new", draft(), local)]) {
      assert.equal(restored.modelSelections.agent, apiId);
      assert.equal(restored.runtimeModel, null);
      assert.equal(rememberedHarnessModel(restored, "codex"), null);
      assert.equal(rememberedHarnessModel(restored, "claude"), "last-sonnet");
    }

    const chosen = restoreAgentSelection("old", { ...legacy, runtimeModel: "explicit-codex" }, storage());
    assert.equal(rememberedHarnessModel(chosen, "codex"), "explicit-codex");
    assert.equal(rememberedHarnessModel({ ...chosen, harnessModels: { codex: null } }, "codex"), null);
  });

  test("a previously selected API configuration is recovered using the model catalogue", () => {
    const previousApi = "398c7665-f463-417c-bf18-e9c52549956c";
    const currentApi = "58045188-e04d-434c-8c13-185778c9342d";
    const unavailableCli = "2f086290-7d05-4a2c-8f2a-f254ee02c49c";
    const saved: Conversation = { ...draft(), runtime: "codex", runtimeModel: previousApi,
      modelSelections: { agent: currentApi }, harnessModels: { codex: previousApi, claude: unavailableCli } };
    const restored = separateApiModelSelection(restoreAgentSelection("project", saved, storage()), [
      { id: previousApi, kind: "agent", connectionType: "api" },
      { id: currentApi, kind: "agent", connectionType: "api" },
    ]);
    assert.equal(restored.modelSelections.agent, currentApi);
    assert.equal(restored.runtimeModel, null);
    assert.equal(rememberedHarnessModel(restored, "codex"), null);
    assert.equal(rememberedHarnessModel(restored, "claude"), unavailableCli);
  });

  test("automatic Codex defaults expire but a picker selection persists", () => {
    const codex = "codex-image";
    const api = [{id: "configured-api"}];
    const local = storage();
    assert.equal(preferredMediaModel("p", "thread", "image", api, local, codex, true), undefined);
    rememberMediaSelection("p", "thread", "image", codex, local);
    assert.equal(preferredMediaModel("p", "thread", "image", api, local, codex, true), codex);
  });

  test("an old conversation without selection provenance follows available defaults unless its picker was used", () => {
    const local = storage();
    const api = [{id: "replacement"}];
    assert.deepEqual(mediaPreference("p", "old", "image", api, local, "retired"), {id: undefined, automatic: true});
    assert.deepEqual(mediaPreference("p", "old", "image", api, local, "replacement"), {id: "replacement", automatic: true});
    rememberMediaSelection("p", "old", "image", "retired", local);
    assert.deepEqual(mediaPreference("p", "old", "image", api, local, "retired"), {id: "retired", automatic: false});
  });

  test("a saved Codex image choice survives discovery even when browser storage is unavailable", () => {
    const codex = "codex-image";
    const api = [{ id: "api-image" }];
    const local = storage();
    rememberMediaSelection("other", "thread-b", "image", api[0].id, local);
    assert.equal(preferredMediaModel("p", "thread-a", "image", api, local, codex, false), codex);
    const blocked = { ...local, getItem(): string { throw new Error("blocked"); } };
    assert.equal(preferredMediaModel("p", "thread-a", "image", api, blocked, codex, false), codex);
    rememberMediaSelection("p", "thread-a", "image", api[0].id, local);
    assert.equal(preferredMediaModel("p", "thread-a", "image", api, local, codex, false), api[0].id);
  });

  test("an unavailable explicit image choice never silently moves to a different provider", () => {
    const local = storage();
    const fallback = [{id: "codex-image"}];
    assert.deepEqual(mediaPreference("p", "t", "image", [], local, "deleted", false),
      { id: "deleted", automatic: false });
    assert.equal(preferredMediaModel("p", "t", "image", fallback, local, "deleted", false), "deleted");
    assert.equal(preferredMediaModel("p", "t", "image", fallback, local, "deleted", true), undefined);
    rememberMediaSelection("p", "t", "image", "deleted", local);
    assert.equal(preferredMediaModel("p", "t", "image", fallback, local), "deleted");
  });

  test("ordinary defaults follow the last valid choice until a conversation makes its own selection", () => {
    const local = storage();
    const options = [{ id: "auto" }, { id: "explicit" }];
    for (const kind of ["image", "video", "audio"] as const) {
      rememberMediaSelection("p", "thread-a", kind, "explicit", local);
      assert.equal(preferredMediaModel("q", "thread-b", kind, options, local, "auto", true), "explicit");
      rememberMediaSelection("q", "thread-b", kind, "deleted", local);
      assert.equal(preferredMediaModel("q", "thread-b", kind, options, local, "deleted"), kind === "image" ? "deleted" : undefined);
      assert.equal(preferredMediaModel("q", "thread-b", kind, options, local, "auto"), kind === "image" ? "deleted" : "auto");
    }
  });

  test("Agent Preferences — draft", () => {
    // refresh restores the selected harness and each harness's model before server autosave
    {
      const saved = draft();
      const local = storage();
      rememberAgentSelection("project", {...saved, runtime: "codex", runtimeModel: "gpt-model",
        harnessModels: {codex: "gpt-model", claude: "sonnet"}}, local);
      const restored = restoreAgentSelection("project", saved, local);
      assert.equal(restored.runtime, "codex");
      assert.equal(restored.runtimeModel, "gpt-model");
      assert.deepEqual(restored.harnessModels, {codex: "gpt-model", claude: "sonnet"});
      assert.equal(restored.draft, saved.draft);
      assert.equal(restored.modelSelections.image, "image-model");
    }
    // new projects inherit the last choice while configured conversations retain theirs
    {
      const local = storage();
      rememberAgentSelection("old", {...draft(), runtime: "claude", runtimeModel: "sonnet"}, local);
      assert.equal(restoreAgentSelection("new", draft(), local).runtime, "claude");
      const configured = {...draft(), runtime: "codex" as const, runtimeModel: "gpt-model"};
      assert.deepEqual(restoreAgentSelection("configured", configured, local), configured);
    }
    // conversation-specific choices and default service model are preserved
    {
      const local = storage();
      rememberAgentSelection("project", {...draft("one"), runtime: "default",
        modelSelections: {...draft().modelSelections, agent: "minimax"}}, local);
      rememberAgentSelection("project", {...draft("two"), runtime: "codex", runtimeModel: "gpt-model"}, local);
      const restored = restoreAgentSelection("project", draft("one"), local);
      assert.equal(restored.runtime, "default");
      assert.equal(restored.modelSelections.agent, "minimax");
      assert.equal(restoreAgentSelection("project", draft("two"), local).runtimeModel, "gpt-model");
    }
    // invalid or unavailable preference storage leaves the server conversation intact
    {
      const saved = draft();
      assert.equal(restoreAgentSelection("project", saved, {getItem: () => "broken", setItem() {}}), saved);
      const blocked = {getItem(): string | null {throw new Error("blocked");}, setItem() {throw new Error("blocked");}};
      assert.equal(restoreAgentSelection("project", saved, blocked), saved);
      assert.doesNotThrow(() => rememberAgentSelection("project", saved, blocked));
    }
    // the last explicit media defaults travel by kind while a conversation keeps its own choice
    {
      const local = storage();
      const videos = [{ id: "video-a" }, { id: "video-b" }];
      rememberMediaSelection("first", "thread-a", "video", "video-a", local);
      rememberMediaSelection("first", "thread-a", "image", "picture-a", local);
      rememberMediaSelection("second", "thread-b", "video", "video-b", local);
      rememberAgentSelection("second", draft(), local);

      assert.equal(preferredMediaModel("first", "thread-a", "video", videos, local), "video-a");
      assert.equal(preferredMediaModel("first", "thread-c", "video", videos, local), "video-b");
      assert.equal(preferredMediaModel("new", undefined, "video", videos, local), "video-b");
      assert.equal(preferredMediaModel("new", undefined, "image", [{ id: "picture-a" }], local), "picture-a");
      assert.equal(preferredMediaModel("new", undefined, "audio", [{ id: "sound-a" }], local), undefined);
    }
  });

  test("Agent Preferences — storage", () => {
    // missing media configurations reveal the next valid preference without forgetting a choice
    {
      const local = storage();
      rememberMediaSelection("project", "thread", "video", "original", local);
      rememberMediaSelection("other", "other-thread", "video", "replacement", local);
      assert.equal(preferredMediaModel("project", "thread", "video", [{ id: "replacement" }], local), "replacement");
      assert.equal(preferredMediaModel("project", "thread", "video", [{ id: "fallback" }], local), undefined);
      assert.equal(preferredMediaModel("project", "thread", "video", [{ id: "original" }], local), "original");
    }
    // JiuwenSwarm model selection survives refresh without changing other harness choices
    {
      const local = storage();
      const value: Conversation = {...draft(), runtime: "jiuwenswarm", runtimeModel: "local-model#0",
        harnessModels: {jiuwenswarm: "local-model#0", codex: "gpt-model"}};
      rememberAgentSelection("project", value, local);
      const restored = restoreAgentSelection("project", draft(), local);
      assert.equal(restored.runtime, "jiuwenswarm");
      assert.equal(restored.runtimeModel, "local-model#0");
      assert.deepEqual(restored.harnessModels, value.harnessModels);
    }
    // DeepSeek Harness selection and native model survive refresh
    {
      const local = storage();
      const value: Conversation = {...draft(), runtime: "deepseek", runtimeModel: "route/model",
        harnessModels: {deepseek: "route/model", codex: "gpt-model"}};
      rememberAgentSelection("project", value, local);
      assert.deepEqual(restoreAgentSelection("project", draft(), local).harnessModels, value.harnessModels);
      assert.equal(restoreAgentSelection("project", draft(), local).runtime, "deepseek");
    }
    // bundled model effort stays per model across refresh and preserves external harness settings
    {
      const local = storage();
      const value: Conversation = { ...draft(), runtime: "default", thinking: "high",
        builtinModelThinking: { first: "low", second: "high" } };
      rememberAgentSelection("project", value, local);
      const restored = restoreAgentSelection("project", draft(), local);
      assert.equal(builtinThinking(restored, "first"), "low");
      assert.equal(builtinThinking(restored, "second"), "high");
      assert.equal(builtinThinking(restored, "new"), "auto");
      for (const runtime of ["opencode", "deepseek", "claude", "codex", "jiuwenswarm"] as const)
        assert.equal(builtinThinking({ ...restored, runtime, thinking: "medium" }, "second"), "medium");
    }
  });
}

// Assistant Layout Preference
{
  function storage(values: Map<string, string>) {
    return {
      getItem: (key: string) => values.get(key) ?? null,
      setItem: (key: string, value: string) => {
        values.set(key, value);
      },
    };
  }

  test("Assistant Layout Preference — readAssistantLayoutPreference", () => {
    // an unset or unreadable preference expands the panel
    {
      for (const value of [null, "", "{", '{"open":"false"}', '{"width":200}']) {
        const preference = readAssistantLayoutPreference({ getItem: () => value });
        assert.equal(preference.open, true, String(value));
        assert.equal(preference.width, null, String(value));
      }
    }
    // a collapsed panel and its dock layout are restored
    {
      const preference = readAssistantLayoutPreference({
        getItem: () => JSON.stringify({ width: 412, side: "left", open: false }),
      });
      assert.deepEqual(preference, { width: 412, side: "left", open: false });
    }
    // legacy layout preferences without an open state stay expanded
    {
      const preference = readAssistantLayoutPreference({
        getItem: () => JSON.stringify({ width: 412, side: "left" }),
      });
      assert.deepEqual(preference, { width: 412, side: "left", open: true });
    }
    // saving records one browser preference and leaves other keys alone
    {
      const values = new Map([["opendirector.locale.v1", "zh-CN"]]);
      assert.equal(
        saveAssistantLayoutPreference(
          { width: 412, side: "left", open: false },
          storage(values),
        ),
        true,
      );
      assert.deepEqual(
        [...values],
        [
          ["opendirector.locale.v1", "zh-CN"],
          [
            ASSISTANT_LAYOUT_KEY,
            JSON.stringify({ width: 412, side: "left", open: false }),
          ],
        ],
      );
      assert.deepEqual(readAssistantLayoutPreference(storage(values)), {
        width: 412,
        side: "left",
        open: false,
      });
    }
    // a denied read or failed write does not replace the active layout
    {
      assert.deepEqual(
        readAssistantLayoutPreference({
          getItem: () => {
            throw new Error("denied");
          },
        }),
        { width: null, side: "right", open: true },
      );
      assert.equal(
        saveAssistantLayoutPreference(
          { width: null, side: "right", open: false },
          {
            setItem: () => {
              throw new Error("quota exceeded");
            },
          },
        ),
        false,
      );
    }
  });
}

// Chat Runtimes
{
  test("canvas changes reuse a known runtime status without probing the other harnesses", async (t) => {
    const codex: RuntimeInfo = {
      id: "codex", label: "Codex", status: "checking", available: true,
      group: "harness", modelSource: "cli", modelOverride: true,
    };
    const calls: string[] = [];
    t.mock.method(globalThis, "fetch", async (url: string) => {
      calls.push(url);
      if (url.endsWith("?probe=false")) return Response.json([codex, { ...codex, id: "claude" }]);
      assert.ok(url.endsWith("/codex/status"));
      return Response.json({ ...codex, status: "ready" });
    });

    assert.equal((await chatRuntimeInventory("source"))[0].status, "checking");
    await chatRuntimeStatus("source", "codex");
    const target = await chatRuntimeInventory("target");
    assert.equal(target[0].status, "ready");
    assert.equal(target[1].status, "checking");
    await chatRuntimeStatus("target", "codex");
    assert.equal(calls.filter((url) => url.endsWith("/status")).length, 1);
    await chatRuntimeStatus("target", "codex", undefined, true);
    assert.equal(calls.filter((url) => url.endsWith("/status")).length, 2);
  });
}

// Chat Drafts
{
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
      "clientId",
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
    assert.equal(body.clientId, draftOf(conversation({})).clientId);
  });

  test("draftOf strips revision, activeTurnId, and messages for strict draft endpoints", () => {
    assert.equal(draftOf(conversation({ automaticImageSelection: true })).automaticImageSelection, true);
    assert.equal(draftOf(conversation({ automaticImageSelection: false })).automaticImageSelection, false);
    const payload = draftOf(conversation({ activeTurnId: "turn-1", revision: 72 }));
    assert.ok(!("activeTurnId" in payload));
    assert.ok(!("revision" in payload));
    assert.ok(!("messages" in payload));
    assert.deepEqual(Object.keys(payload).sort(), [
      "assets",
      "builtinModelThinking",
      "clientId",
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
    assert.equal(typeof payload.clientId, "string");
    assert.ok(payload.clientId);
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

  test("settleChatDraft ignores transcript-only streaming updates", async (t) => {
    const drafts: string[] = [];
    t.mock.method(globalThis, "fetch", async (_url: string, init?: RequestInit) => {
      drafts.push(JSON.parse(String(init?.body)).draft);
      rememberChat("stream-settle", conversation({
        draft: "same",
        messages: [{ id: "m2", role: "assistant", text: "more", status: "streaming" }],
      }));
      return Response.json({});
    });
    rememberChat("stream-settle", conversation({
      draft: "same",
      messages: [{ id: "m1", role: "assistant", text: "partial", status: "streaming" }],
    }));
    await settleChatDraft("stream-settle");
    assert.deepEqual(drafts, ["same"]);
  });

  test("settleChatDraft flushes a draft changed while a save is pending", async (t) => {
    const drafts: string[] = [];
    t.mock.method(globalThis, "fetch", async (_url: string, init?: RequestInit) => {
      drafts.push(JSON.parse(String(init?.body)).draft);
      if (drafts.length === 1) rememberChat("changing-settle", conversation({ draft: "new" }));
      return Response.json({});
    });
    rememberChat("changing-settle", conversation({ draft: "old" }));
    await settleChatDraft("changing-settle");
    assert.deepEqual(drafts, ["old", "new"]);
  });
}

// Double Shift
{
  const key = (name = "Shift", extra = {}) => ({ key: name, ctrlKey: false, altKey: false, metaKey: false, repeat: false, isComposing: false, ...extra });
  test("Double Shift — doubleShiftDetector / key", () => {
    // double Shift toggles once after two short released taps
    {
      let now = 0;
      const detector = doubleShiftDetector(() => now);
      detector.keydown(key()); now = 50; assert.equal(detector.keyup(key()), false);
      now = 140; detector.keydown(key()); now = 190; assert.equal(detector.keyup(key()), true);
      assert.equal(detector.keyup(key()), false);
    }
    // chords, long presses, composition and interruption do not trigger chat
    {
      for (const interrupt of ["letter", "repeat", "compose", "pointer", "modifier", "long"]) {
        let now = 0;
        const detector = doubleShiftDetector(() => now);
        detector.keydown(key()); now = 30; detector.keyup(key());
        now = 70; detector.keydown(key());
        if (interrupt === "letter") detector.keydown(key("A"));
        if (interrupt === "repeat") detector.keydown(key("Shift", { repeat: true }));
        if (interrupt === "compose") detector.keydown(key("Shift", { isComposing: true }));
        if (interrupt === "pointer") detector.reset();
        if (interrupt === "modifier") detector.keydown(key("Control", { ctrlKey: true }));
        now = interrupt === "long" ? 400 : 100;
        assert.equal(detector.keyup(key()), false, interrupt);
      }
    }
  });
}

// Session Close
{
  let heartbeat: () => void;
  const draft = (text: string): Conversation => ({
    messages: [],
    draft: text,
    assets: [],
    thinking: "auto",
    modelSelections: {},
  });

  function fixture(t: TestContext, unified = true) {
    const beforeFetch = globalThis.fetch;
    const beforeWindow = Object.getOwnPropertyDescriptor(globalThis, "window");
    Object.defineProperty(globalThis, "window", {
      configurable: true,
      value: {
        location: { search: unified ? "" : "" },
        setInterval: (callback: () => void) => {
          heartbeat = callback;
          return 1;
        },
      },
    });
    const prefix = unified ? "/api/creation" : "/api";
    const calls: {
      path: string;
      method: string;
      value: Record<string, unknown>;
    }[] = [];
    let lease: string | null = null;
    let saved: Conversation | undefined;
    let intercept:
      | ((path: string, options: RequestInit) => Promise<Response | undefined>)
      | undefined;
    globalThis.fetch = (async (url, options: RequestInit = {}) => {
      const path = String(url),
        method = options.method ?? "GET";
      const value = options.body ? JSON.parse(String(options.body)) : {};
      calls.push({ path, method, value });
      const response = await intercept?.(path, options);
      if (response) return response;
      if (path.endsWith("/open")) {
        lease = path.split("/").at(-2)!;
        return Response.json({ ok: true });
      }
      if (path.startsWith(`${prefix}/sessions/`)) {
        if (method === "PUT") lease = value.projectId;
        if (method === "DELETE") lease = null;
        if (method === "POST") {
          const draftSaved = value.projectId === lease;
          if (draftSaved) {
            saved = value.conversation;
            lease = null;
          }
          return Response.json({ ok: true, draftSaved });
        }
        return Response.json({ ok: true });
      }
      if (path.endsWith("/draft")) return Response.json({ ok: true });
      throw new Error(`Unexpected request ${method} ${path}`);
    }) as typeof fetch;
    t.after(async () => {
      intercept = undefined;
      try {
        await releaseBackendProject();
      } finally {
        globalThis.fetch = beforeFetch;
        if (beforeWindow)
          Object.defineProperty(globalThis, "window", beforeWindow);
        else Reflect.deleteProperty(globalThis, "window");
      }
    });
    return {
      calls,
      prefix,
      saved: () => saved,
      lease: () => lease,
      expire: () => {
        lease = null;
      },
      intercept: (value: typeof intercept) => {
        intercept = value;
      },
    };
  }

  test("unconnected assistant drafts never write legacy project data", async (t) => {
    const f = fixture(t),
      id = crypto.randomUUID();
    await openBackendProject(id, "A");
    rememberChat(id, draft("temporary"));
    await flushChatDraft(id);
    await releaseBackendProject();
    assert.equal(currentChat(id)?.draft, "temporary");
    assert.equal(f.saved(), undefined);
    assert.equal(f.lease(), null);
    assert.ok(f.calls.every((call) => call.path.startsWith("/api/creation/")));
  });

  test("release errors prevent release or switching and preserve the active draft", async (t) => {
    const f = fixture(t),
      id = crypto.randomUUID(),
      next = crypto.randomUUID();
    await openBackendProject(id, "A");
    rememberChat(id, draft("keep this"));
    f.intercept(async (path, options) =>
      path.includes("/sessions/") && options.method === "DELETE"
        ? Response.json(
            { detail: "部分素材尚未保存，项目对话未覆盖，请重试。" },
            { status: 409 },
          )
        : undefined,
    );
    await assert.rejects(releaseBackendProject(), /部分素材尚未保存/);
    await assert.rejects(openBackendProject(next, "B"), /部分素材尚未保存/);
    assert.equal(
      await requireActiveBackendProject(id, new AbortController().signal),
      id,
    );
    assert.equal(currentChat(id)?.draft, "keep this");
    assert.equal(f.lease(), id);
    assert.equal(
      f.calls.some((call) => call.path.endsWith(`/${next}/open`)),
      false,
    );
  });

  test("a failed target open reacquires the old project without writing chat drafts", async (t) => {
    const f = fixture(t),
      id = crypto.randomUUID(),
      next = crypto.randomUUID();
    await openBackendProject(id, "A");
    rememberChat(id, draft("saved before switch"));
    f.intercept(async (path) =>
      path.endsWith(`/${next}/open`)
        ? Response.json({ detail: "目标项目不可用" }, { status: 409 })
        : undefined,
    );
    await assert.rejects(openBackendProject(next, "B"), /目标项目不可用/);
    assert.equal(f.lease(), id);
    assert.equal(f.saved(), undefined);
    assert.equal(
      await requireActiveBackendProject(id, new AbortController().signal),
      id,
    );
    assert.equal(f.calls.at(-1)!.path, `${f.prefix}/projects/${id}/open`);
  });

  test("browser editing ownership does not need a heartbeat", async (t) => {
    const f = fixture(t),
      id = crypto.randomUUID();
    await openBackendProject(id, "A");
    assert.equal(heartbeat, undefined);
    await new Promise<void>((resolve) => setImmediate(resolve));
    assert.equal(f.lease(), id);
    assert.equal(f.calls.some((call) => call.method === "PUT"), false);
    await releaseBackendProject();
    await new Promise<void>((resolve) => setImmediate(resolve));
    assert.equal(f.lease(), null);
    assert.equal(f.calls.at(-1)!.method, "DELETE");
  });

  test("expired close neither reopens the project nor claims to save the stale draft", async (t) => {
    const f = fixture(t),
      id = crypto.randomUUID();
    await openBackendProject(id, "A");
    rememberChat(id, draft("stale"));
    f.expire();
    await releaseBackendProject();
    assert.equal(f.saved(), undefined);
    assert.equal(currentChat(id)?.draft, "stale");
    assert.equal(f.calls.filter((call) => call.path.endsWith("/open")).length, 1);
  });

  test("switching projects releases only the project being left", async (t) => {
    const f = fixture(t, true),
      id = crypto.randomUUID(),
      next = crypto.randomUUID();
    await openBackendProject(id, "A");
    await openBackendProject(next, "B");
    const closes = f.calls.filter((call) => call.method === "DELETE");
    assert.equal(closes.length, 1);
    assert.equal(f.lease(), next);
    assert.ok(
      closes.every((call) => call.path.startsWith("/api/creation/sessions/")),
    );
    assert.equal(
      f.calls.some((call) => call.path.endsWith("/close")),
      false,
    );
  });

  const expired = () =>
    Response.json({ detail: "会话已过期", code: "session_expired" }, { status: 409 });

  test("a rejected save during a pending switch never reacquires the project left", async (t) => {
    const f = fixture(t),
      id = crypto.randomUUID(),
      next = crypto.randomUUID();
    await openBackendProject(id, "A");
    let release!: () => void, entered!: () => void;
    const closing = new Promise<void>((resolve) => {
      entered = resolve;
    });
    const blocked = new Promise<void>((resolve) => {
      release = resolve;
    });
    f.intercept(async (path, options) => {
      if (path.includes("/sessions/") && options.method === "DELETE") {
        entered();
        await blocked;
      }
      if (path.endsWith(`/${id}/commands`)) return expired();
      return undefined;
    });
    const switching = openBackendProject(next, "B");
    await closing;
    // A save from the editor being left is rejected while the close is in flight.
    const rejected = assert.rejects(request(`/creation/projects/${id}/commands`, { method: "POST", body: "{}" }),
      { code: "session_expired" });
    await new Promise<void>((resolve) => setImmediate(resolve));
    release();
    await switching;
    await rejected;
    assert.equal(f.lease(), next);
    assert.equal(
      f.calls.some((call) => call.method === "PUT" && call.value.projectId === id),
      false,
    );
  });

  test("an expired confirmation cannot demote a replacement editing session", async (t) => {
    const f = fixture(t), id = crypto.randomUUID();
    await openBackendProject(id, "A");
    f.intercept(async (path) => {
      if (!path.endsWith("/confirm-plan")) return;
      return new Response(new ReadableStream({
        async pull(controller) {
          await rotateSession();
          controller.enqueue(new Uint8Array(await expired().arrayBuffer()));
          controller.close();
        },
      }, { highWaterMark: 0 }), { status: 409 });
    });
    await assert.rejects(streamPlanConfirmation(id, "task", 1, new AbortController().signal, () => {}),
      { code: "session_expired" });
    assert.equal(getEditingState(id)?.mode, "edit");
  });

  test("rejected writes cannot renew a lost browser editing session", async (t) => {
    const f = fixture(t),
      id = crypto.randomUUID();
    await openBackendProject(id, "A");
    f.expire();
    f.intercept(async (path) =>
      path.endsWith(`/${id}/commands`)
        ? f.lease() === id
          ? Response.json({ status: "applied" })
          : expired()
        : undefined,
    );
    const saves = [1, 2, 3].map(() =>
      request(`/creation/projects/${id}/commands`, { method: "POST", body: "{}" }),
    );
    await Promise.all(saves.map((save) => assert.rejects(save, { code: "session_expired" })));
    assert.equal(f.calls.some((call) => call.method === "PUT"), false);
    assert.equal(getEditingState(id)?.mode, "preview");
    assert.equal(f.lease(), null);
  });

  test("pagehide sends keepalive DELETE without waiting for the session queue", async (t) => {
    const f = fixture(t);
    let hide: (() => void) | undefined;
    Object.assign(window, { addEventListener(type: string, callback: () => void) {
      if (type === "pagehide") hide = callback;
    } });
    let release: RequestInit | undefined;
    f.intercept(async (_, options) => {
      release = options;
      return undefined;
    });
    await openBackendProjectCanvas(crypto.randomUUID(), async () => {
      assert.ok(hide);
      hide();
      assert.equal(release?.method, "DELETE");
    });
    assert.equal(release?.keepalive, true);
    const requestHeaders = new Headers(release?.headers);
    assert.ok(requestHeaders.get("X-OpenDirector-Page"));
    assert.ok(requestHeaders.get("X-OpenDirector-Client-Partition"));
  });

  test("releasing a reopened project aborts the live subscription", async (t) => {
    const f = fixture(t);
    const id = crypto.randomUUID();
    creationClient(id).snapshot = { eventCursor: 1 } as ProjectSnapshot;
    let signal: AbortSignal | undefined;
    f.intercept(async (path, options) => {
      if (!path.includes("/subscribe?")) return;
      signal = options.signal!;
      return new Promise<Response>((_, reject) =>
        signal!.addEventListener("abort", () => reject(signal!.reason), { once: true }));
    });
    await openBackendProject(id, "Tool only");
    assert.equal(signal, undefined);
    creationClient(id).resumeDisplayReads();
    await releaseBackendProject();
    await openBackendProject(id, "Reopened");
    assert.equal((signal as AbortSignal | undefined)?.aborted, false);
    await releaseBackendProject();
    assert.equal((signal as AbortSignal | undefined)?.aborted, true);
  });
}
