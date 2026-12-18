import assert from "node:assert/strict";
import { launchBrowser } from "../engine.mjs";

const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
const headers = {
  "X-OpenDirector-Request": "1",
  "X-OpenDirector-Session": crypto.randomUUID(),
};
async function api(path, value) {
  const response = await fetch(base + "/api" + path, {
    headers: { ...headers, "Content-Type": "application/json" },
    ...(value ? { method: "POST", body: JSON.stringify(value) } : {}),
  });
  assert.ok(response.ok, await response.clone().text());
  return response.json();
}
async function until(read, matches, label) {
  const deadline = Date.now() + 15000;
  while (true) {
    const value = await read();
    if (matches(value)) return value;
    assert.ok(Date.now() < deadline, `${label}: ${JSON.stringify(value)}`);
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
}
const health = await api("/creation-test-health");
assert.equal(health.isolated, true);
assert.equal(health.assistantFixture, true);
const projectId = crypto.randomUUID();
await api(`/creation/projects/${projectId}/commands`, {
  type: "project.create",
  projectId,
  commandId: crypto.randomUUID(),
  payload: { name: `修订 ${crypto.randomUUID().slice(0, 8)}` },
});
const path = `/creation/projects/${projectId}/assistant`;

const browser = await launchBrowser();
try {
  const page = await browser.newPage({
    locale: "zh-CN",
    viewport: { width: 1440, height: 1000 },
  });
  page.setDefaultTimeout(15000);
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.route(/\/assistant\/runtimes(?:\?.*)?$/, (route) =>
    route.fulfill({
      json: [
        {
          id: "default",
          label: "Default",
          group: "default",
          modelSource: "settings",
          available: true,
          status: "ready",
          modelOverride: false,
          supportsSkills: true,
        },
      ],
    }),
  );
  await page.addInitScript((id) => {
    localStorage.setItem("opendirector.lastUnifiedFilesystemProject", id);
    localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
    localStorage.setItem("opendirector.locale.v1", "zh-CN");
  }, projectId);
  await page.goto(base);
  await page.getByText("已保存到本机", { exact: true }).waitFor({ state: "attached" });
  const panel = page.getByRole("complementary", { name: "AI 对话", exact: true });
  const editor = panel.getByRole("textbox", { name: "消息内容", exact: true });
  const editorText = async () =>
    (await editor.textContent()).replaceAll("\u200b", "");
  await page.locator('[data-testid="canvas-workspace"][aria-busy="false"]').waitFor();
  const openChat = page.getByRole("button", {
    name: "与 AI 对话",
    exact: true,
    expanded: false,
  });
  if (await openChat.isVisible()) await openChat.click();
  await editor.waitFor();
  await until(
    () => api(path),
    (value) => !!value.modelSelections.agent,
    "Default model must be saved",
  );

  await api("/creation-test-assistant-gate", { open: false });
  await editor.fill("第一版：海边短片");
  await panel.getByRole("button", { name: "发送消息", exact: true }).click();
  await panel.getByText("已收到创作要求。", { exact: false }).waitFor();
  const streaming = await until(
    () => api(path),
    (value) => value.messages.at(-1)?.status === "streaming",
    "Reply must stream",
  );
  const original = streaming.messages[0].id;

  await panel.getByRole("button", { name: "停止回复", exact: true }).click();
  await until(
    () => api(path),
    (value) =>
      value.messages.at(-1)?.status === "stopped" &&
      value.activeTurnId === undefined,
    "Stop must persist",
  );
  await panel.getByText("已停止回复", { exact: true }).waitFor();
  const editButton = panel.getByRole("button", { name: "编辑并重发", exact: true });
  await editButton.waitFor();
  assert.equal(await panel.getByRole("button", { name: "编辑并重发", exact: true }).count(), 1);

  const preview = await browser.newPage({ locale: "zh-CN", viewport: { width: 1440, height: 1000 } });
  try {
    await preview.addInitScript(() => {
      localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
      localStorage.setItem("opendirector.locale.v1", "zh-CN");
    });
    const writes = [];
    preview.on("request", request => {
      if (request.method() !== "GET" && request.url().includes(path + "/")) writes.push(request.url());
    });
    await preview.goto(`${base}/ai-tool/ai-canvas/${projectId}`);
    await preview.locator('.cw-workspace[data-edit-mode="preview"][aria-busy="false"]').waitFor();
    const previewPanel = preview.locator("#canvas-assistant");
    if (!(await previewPanel.isVisible()))
      await preview.getByRole("button", { name: "与 AI 对话", exact: true }).click();
    await previewPanel.getByText("已停止回复", { exact: true }).waitFor();
    assert.equal(await previewPanel.locator(".cw-assistant-message-edit").count(), 0,
      "read-only previews cannot edit and resend stopped messages");
    assert.equal(await previewPanel.locator(".cw-assistant-composer").evaluate(element => element.inert), true);
    assert.deepEqual(writes, [], "previewing a stopped turn must not mutate the conversation");
  } finally {
    await preview.close();
  }

  await editButton.click();
  await panel.getByText("正在编辑已停止的消息，发送后会作为新的尝试。", { exact: true }).waitFor();
  assert.equal(await editorText(), "第一版：海边短片");

  await panel.getByRole("button", { name: "取消编辑", exact: true }).click();
  assert.equal(await editorText(), "");
  assert.equal(await panel.getByText("正在编辑已停止的消息，发送后会作为新的尝试。", { exact: true }).count(), 0);

  await editButton.click();
  await editor.fill("第二版：森林");
  const saved = await api(path);
  const revisionKey = `opendirector.chat.revision.${saved.conversationId}`;
  const turns = new RegExp(`${path}/turns$`);
  const assistant = new RegExp(`${path}(?:\\?.*)?$`);
  let failedAttempt;
  const failTurns = async (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    failedAttempt = route.request().postDataJSON();
    await route.fulfill({ status: 502, json: { detail: "gateway restarted" } });
  };
  await page.route(turns, failTurns);
  await panel.getByRole("button", { name: "发送消息", exact: true }).click();
  const stored = await until(
    () => page.evaluate((key) => sessionStorage.getItem(key), revisionKey),
    (value) => value === failedAttempt?.id,
    "An unconfirmed edit keeps its pending turn id",
  );
  assert.equal(stored, failedAttempt.id, "the pending turn id survives the failed attempt");
  await panel.getByText("正在编辑已停止的消息，发送后会作为新的尝试。", { exact: true }).waitFor();
  await page.unroute(turns, failTurns);

  await editor.fill("第二版：森林短片");
  await page.route(assistant, (route) => route.fulfill({ status: 502, json: { detail: "read failed" } }), { times: 1 });
  await panel.getByRole("button", { name: "发送消息", exact: true }).click();
  await panel.getByRole("alert").waitFor();
  await until(() => api(path), (value) => value.draft === "第二版：森林短片",
    "an edited revision must still autosave after a failed retry read");
  await api("/creation-test-assistant-gate", { open: true });
  const submit = page.waitForRequest(
    (request) =>
      request.method() === "POST" &&
      request.url().endsWith(`${path}/turns`),
  );
  await panel.getByRole("button", { name: "发送消息", exact: true }).click();
  const body = (await submit).postDataJSON();
  assert.equal(body.id, failedAttempt.id, "the retry reuses the pending turn id");
  assert.equal(body.mode, "auto", "edit requests retain the composer interaction mode");
  assert.equal(body.revisionOf, original, "the edit names the stopped turn");
  assert.equal(typeof body.expectedRevision, "number", "the edit carries the conversation revision");
  assert.equal(body.text, "第二版：森林短片");
  await until(
    () => page.evaluate((key) => sessionStorage.getItem(key), revisionKey),
    (value) => value === null,
    "Acceptance clears the pending turn id",
  );

  const revised = await until(
    () => api(path),
    (value) =>
      value.messages.length === 4 &&
      value.messages.at(-1)?.status === "complete",
    "The revised attempt must finish",
  );
  assert.deepEqual(
    revised.messages.map((message) => message.text),
    ["第一版：海边短片", "已收到创作要求。", "第二版：森林短片", "已收到创作要求。这是隔离测试回复。"],
    "both attempts stay in history",
  );
  assert.equal(revised.messages[2].revisionOf, original);
  const contexts = (await api("/creation-test-health")).assistantContexts;
  const seen = JSON.stringify(contexts.at(-1));
  assert.ok(seen.includes("第二版：森林短片"), "the revised text reaches the runtime");
  assert.ok(!seen.includes("第一版：海边短片"), "the replaced request leaves the active path");
  assert.equal(
    await panel.getByRole("button", { name: "编辑并重发", exact: true }).count(),
    0,
    "a completed reply cannot be revised",
  );

  // The POST can be committed by the server while its response never reaches
  // this client (a reload or a dropped stream). Retrying must re-read the
  // conversation and attach to that turn, not post the same turn again.
  await api("/creation-test-assistant-gate", { open: false });
  await editor.fill("第三版：沙漠短片");
  await panel.getByRole("button", { name: "发送消息", exact: true }).click();
  await until(
    () => api(path),
    (value) => value.messages.at(-1)?.status === "streaming",
    "Third turn must stream",
  );
  await panel.getByRole("button", { name: "停止回复", exact: true }).click();
  await until(
    () => api(path),
    (value) => value.messages.at(-1)?.status === "stopped" && value.activeTurnId === undefined,
    "Third turn stop must persist",
  );
  const editThird = panel.getByRole("button", { name: "编辑并重发", exact: true });
  await editThird.waitFor();
  await editThird.click();
  await editor.fill("第四版：雪山短片");
  await api("/creation-test-assistant-gate", { open: true });

  const browserSession = await page.evaluate(() =>
    sessionStorage.getItem("opendirector.session.v1"),
  );
  assert.ok(browserSession, "the browser owns a session");
  let committedBody;
  let turnPosts = 0;
  const commitTurn = async (body) => {
    const response = await fetch(base + "/api" + path + "/turns", {
      method: "POST",
      headers: {
        ...headers,
        "X-OpenDirector-Session": browserSession,
        "Content-Type": "application/json",
      },
      body: JSON.stringify(body),
    });
    if (!response.ok) assert.fail(await response.text());
    await response.text();
  };
  const commitWithoutResponse = async (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    turnPosts += 1;
    committedBody = route.request().postDataJSON();
    await commitTurn(committedBody);
    await route.abort("failed");
  };
  await page.route(turns, commitWithoutResponse);
  await panel.getByRole("button", { name: "发送消息", exact: true }).click();
  await until(
    () => api(path),
    (value) =>
      value.messages.some((message) => message.text === "第四版：雪山短片") &&
      value.messages.at(-1)?.status === "complete" &&
      value.activeTurnId === undefined,
    "The server commits the turn the client never saw",
  );
  assert.equal(turnPosts, 1);
  assert.equal(
    await page.evaluate((key) => sessionStorage.getItem(key), revisionKey),
    committedBody.id,
    "the lost response keeps the pending turn id",
  );
  await page.unroute(turns, commitWithoutResponse);

  // The turn can also finish between the preflight GET (which reports it
  // active) and the attach request. Attach then ends immediately; the client
  // must re-read the saved conversation instead of restoring the preflight
  // snapshot, which does not have the final reply yet.
  const live = await api(path);
  let assistantReads = 0;
  const stalePreflight = async (route) => {
    if (route.request().method() !== "GET") return route.fallback();
    assistantReads += 1;
    // The first attach fails before its start frame, the next recovery read
    // fails, and the retry finally reads the live conversation after attach.
    if (assistantReads === 3) return route.abort("failed");
    if (assistantReads === 5) return route.fallback();
    await route.fulfill({
      json: { ...live, activeTurnId: committedBody.id, messages: live.messages.slice(0, -1) },
    });
  };
  await page.route(assistant, stalePreflight);
  let eventReads = 0;
  const failFirstAttach = async (route) => {
    eventReads += 1;
    if (eventReads === 1) return route.abort("failed");
    return route.fallback();
  };
  const events = new RegExp(`${path}/turns/[^/]+/events(?:\\?.*)?$`);
  await page.route(events, failFirstAttach);

  await panel.getByRole("button", { name: "发送消息", exact: true }).click();
  await until(
    () => Promise.resolve(eventReads),
    (value) => value === 1,
    "The attach request is attempted",
  );
  await until(
    () => panel.getByRole("alert").count(),
    (count) => count === 1,
    "The attach failure is reported",
  );
  await new Promise((resolve) => setTimeout(resolve, 300));
  assert.equal(
    await page.evaluate((key) => sessionStorage.getItem(key), revisionKey),
    committedBody.id,
    "The attach failure keeps the pending turn id",
  );
  await panel.getByText("正在编辑已停止的消息，发送后会作为新的尝试。", { exact: true })
    .waitFor();
  assert.equal(turnPosts, 1, "The attach failure must not post the turn again");

  await panel.getByRole("button", { name: "发送消息", exact: true }).click();
  await until(
    () => Promise.resolve(assistantReads),
    (value) => value === 3,
    "The recovery read is attempted",
  );
  await until(
    () => panel.getByRole("alert").count(),
    (count) => count === 1,
    "The failed recovery read is reported",
  );
  await new Promise((resolve) => setTimeout(resolve, 300));
  assert.equal(
    await page.evaluate((key) => sessionStorage.getItem(key), revisionKey),
    committedBody.id,
    "The failed recovery read keeps the pending turn id",
  );
  await panel.getByText("正在编辑已停止的消息，发送后会作为新的尝试。", { exact: true })
    .waitFor();
  assert.equal(turnPosts, 1, "The failed recovery read must not post the turn again");

  await panel.getByRole("button", { name: "发送消息", exact: true }).click();
  await panel.getByText("正在编辑已停止的消息，发送后会作为新的尝试。", { exact: true })
    .waitFor({ state: "hidden" });
  assert.equal(
    await panel.getByRole("alert").count(),
    0,
    "attaching to the committed turn clears the lost-response error",
  );
  await until(
    () => page.evaluate((key) => sessionStorage.getItem(key), revisionKey),
    (value) => value === null,
    "Attaching to the committed turn clears the pending id",
  );
  const recovered = await until(
    () => api(path),
    (value) => value.messages.length === 8 && value.messages.at(-1)?.status === "complete",
    "The committed revision is read back",
  );
  assert.equal(turnPosts, 1, "the retry must not post the turn again");
  assert.equal(
    recovered.messages.filter((message) => message.text === "第四版：雪山短片").length,
    1,
    "the committed revision appears once",
  );
  assert.equal(recovered.messages[6].revisionOf, recovered.messages[4].id);
  const reply = "已收到创作要求。这是隔离测试回复。";
  await panel.getByText(reply, { exact: true }).nth(1).waitFor();
  assert.equal(
    await panel.getByText(reply, { exact: true }).count(),
    2,
    "the final reply of the turn that ended during attach is shown",
  );
  assert.equal(
    assistantReads,
    5,
    "the retry attaches again and re-reads the conversation",
  );
  assert.equal(eventReads, 3, "each retry makes one attach request");
  await page.unroute(assistant, stalePreflight);
  await page.unroute(events, failFirstAttach);

  const send = panel.getByRole("button", { name: "发送消息", exact: true });
  const ordinary = [];
  const openHistory = async () => {
    await panel.getByRole("button", { name: "历史会话", exact: true }).click();
    await panel.locator(".cw-assistant-session-row").first().waitFor();
    await page.keyboard.press("Escape");
  };
  page.on("request", (request) => {
    if (request.method() === "POST" && turns.test(request.url())) ordinary.push(request.postDataJSON());
  });
  await editor.fill("Result card: timeline");
  await page.route(turns, commitWithoutResponse, { times: 1 });
  await send.click();
  await panel.getByRole("alert").waitFor();
  await openHistory();
  assert.equal((await api(path)).draft, "", "history must not restore an already submitted draft");
  await send.click();
  await panel.getByText("Timeline created.", { exact: true }).first().waitFor();
  await send.waitFor();
  assert.equal(ordinary.length, 1, "retrying a committed ordinary turn must not post again");
  const project = await api(`/creation/projects/${projectId}`);
  assert.equal(project.canvasItems.filter(item => item.kind === "timeline").length, 1);
  assert.equal(await editorText(), "");
  await editor.fill("Result card: timeline");
  await page.evaluate(() => {
    const set = Storage.prototype.setItem;
    Storage.prototype.setItem = function (key, value) {
      if (key.startsWith("opendirector.chat.send.")) throw new DOMException("Quota exceeded", "QuotaExceededError");
      set.call(this, key, value);
    };
  });
  await page.route(turns, failTurns, { times: 1 });
  await send.click();
  await panel.getByRole("alert").waitFor();
  assert.notEqual(ordinary[1].id, ordinary[0].id, "a deliberate repeat starts a new turn");
  await send.click();
  await panel.getByText("Timeline created.", { exact: true }).nth(1).waitFor();
  assert.equal(ordinary[2].id, ordinary[1].id, "an uncommitted retry keeps the original ID");

  await editor.fill("First draft");
  await page.route(turns, commitWithoutResponse, { times: 1 });
  await send.click();
  await panel.getByRole("alert").waitFor();
  await editor.fill("Changed draft");
  await send.click();
  await until(() => api(path), (value) => value.messages.some((item) => item.text === "Changed draft"),
    "the edited request must reach the server");
  assert.notEqual(ordinary[4].id, ordinary[3].id);
  await send.waitFor();
  await editor.fill("Result card: timeline");
  await page.route(turns, failTurns, { times: 1 });
  await send.click();
  await panel.getByRole("alert").waitFor();
  await editor.press("End");
  await editor.press("x");
  await editor.press("Backspace");
  assert.equal(await editorText(), "Result card: timeline");
  await page.route(assistant, async (route) => {
    const stale = await route.fetch();
    await commitTurn(failedAttempt);
    await route.fulfill({ response: stale });
  }, { times: 1 });
  const retry = page.waitForResponse((response) => turns.test(response.url()));
  await send.click();
  await retry;
  await send.waitFor();
  assert.equal(ordinary.at(-1).id, failedAttempt.id);
  await openHistory();
  assert.equal((await api(path)).draft, "", "a late first commit must not be overwritten by its retry");
  await send.click();
  await panel.getByText("Timeline created.", { exact: true }).nth(2).waitFor();
  assert.equal(await editorText(), "");
  await editor.fill("Restore after reload");
  await page.route(turns, commitWithoutResponse, { times: 1 });
  await send.click();
  await panel.getByRole("alert").waitFor();
  await openHistory();
  await page.reload();
  await page.locator('[data-testid="canvas-workspace"][aria-busy="false"]').waitFor();
  if (await openChat.isVisible()) await openChat.click();
  await panel.getByText("Restore after reload", { exact: true }).first().waitFor();
  assert.equal(await editorText(), "", "reload recovers the saved turn without restoring its submitted text");
  const reloaded = await api(`/creation/projects/${projectId}`);
  assert.equal(reloaded.canvasItems.filter(item => item.kind === "timeline").length, 3);
  await editor.fill("A new unsent draft");
  await openHistory();
  assert.equal((await api(path)).draft, "A new unsent draft");
  assert.deepEqual(errors, [], `page errors: ${errors.join("; ")}`);
  console.log(JSON.stringify({ passed: true, checks: 37 }));
} finally {
  await browser.close();
}
