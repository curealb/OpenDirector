/** Real UI, session APIs and disk persistence; only model replies are fixtures.
 * Start creation_server.py with --assistant-fixture before running this check.
 */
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
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
}
const health = await api("/creation-test-health");
assert.equal(health.isolated, true);
assert.equal(health.assistantFixture, true);
const browser = await launchBrowser();
try {
  const page = await browser.newPage({
    locale: "zh-CN",
    viewport: { width: 1440, height: 1000 },
  });
  // Skip the first-run model setup welcome; it covers the canvas.
  await page.addInitScript(() =>
    localStorage.setItem("opendirector.modelSetup.v1", "dismissed"),
  );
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
          supportsAsk: true,
        },
      ],
    }),
  );
  const projectId = crypto.randomUUID();
  await api(`/creation/projects/${projectId}/commands`, {
    type: "project.create",
    projectId,
    commandId: crypto.randomUUID(),
    payload: { name: "会话测试 " + projectId.slice(0, 8) },
  });
  await page.addInitScript(
    (id) =>
      localStorage.setItem("opendirector.lastUnifiedFilesystemProject", id),
    projectId,
  );
  await page.goto(base);
  await page.getByText("已保存到本机", { exact: true }).waitFor();
  const panel = page.getByRole("complementary", {
    name: "AI 对话",
    exact: true,
  });
  const show = async () => {
    const workspace = page.locator('.cw-workspace[aria-busy="false"]');
    await workspace.waitFor();
    if (await workspace.getAttribute("data-workspace-mode") === "canvas" && !(await panel.isVisible()))
      await page
        .getByRole("button", { name: "与 AI 对话", exact: true })
        .click();
    await panel
      .getByRole("textbox", { name: "消息内容", exact: true })
      .waitFor();
  };
  await show();
  const editor = panel.getByRole("textbox", { name: "消息内容", exact: true });
  const editorText = async () =>
    (await editor.textContent()).replaceAll("\u200b", "");
  const create = panel.getByRole("button", { name: "新建会话", exact: true });
  const history = panel.getByRole("button", { name: "历史会话", exact: true });
  const picker = panel.getByRole("dialog", { name: "历史会话", exact: true });
  const path = `/creation/projects/${projectId}/assistant`;
  const first = await until(
    () => api(path),
    (value) => !!value.modelSelections.agent,
    "Default model must be saved",
  );
  // #246: repeated New on an empty or whitespace-only composer must not
  // accumulate sessions. The current browser editor normalizes blank input
  // to an empty draft; also click New while the composer still shows spaces.
  const historyCount = async () => (await api(path + "/conversations")).items.length;
  await create.click();
  await create.click();
  assert.equal(await historyCount(), 1, "New on an empty session must be reused");
  assert.equal((await api(path)).conversationId, first.conversationId);
  await editor.fill("   \n  ");
  await create.click();
  assert.equal(await historyCount(), 1, "Whitespace-only input must not open a second session");
  assert.equal((await api(path)).conversationId, first.conversationId);
  await editor.fill("");
  await until(editorText, (value) => value === "", "Composer must be cleared before the first send");
  await editor.fill("海边短片");
  await panel.getByRole("button", { name: "发送消息", exact: true }).click();
  await until(
    () => api(path),
    (value) =>
      value.messages.at(-1)?.status === "complete" &&
      value.activeTurnId === undefined,
    "First reply must be persisted and release the active turn",
  );
  await panel
    .getByText("已收到创作要求。这是隔离测试回复。", { exact: true })
    .waitFor();
  await panel.getByRole("button", { name: "停止回复", exact: true }).waitFor({ state: "hidden" });

  await editor.fill("海边草稿");
  const referenceSaved = page.waitForResponse((response) => response.request().method() === "PUT" &&
    response.url().endsWith("/assistant/draft") &&
    response.request().postDataJSON().assets?.some((asset) => asset.name === "story-reference.txt"));
  // Keep the real upload in flight across both layouts. Check its handle and
  // registration, so a restart or an accepted upload with lost draft is visible.
  const uploadPath = `**/projects/${projectId}/uploads/*`;
  const uploadRequests = [];
  let releaseUpload;
  const uploadGate = new Promise((resolve) => { releaseUpload = resolve; });
  const holdUpload = async (route) => {
    const request = route.request();
    uploadRequests.push({ method: request.method(), url: request.url() });
    if (request.method() === "PUT") await uploadGate;
    return route.continue();
  };
  await page.route(uploadPath, holdUpload);
  const imports = [];
  const recordImport = (request) => {
    if (request.method() !== "POST" || !request.url().endsWith("/commands")) return;
    const command = request.postDataJSON();
    if (command.type === "asset.import") imports.push(command);
  };
  page.on("request", recordImport);
  const messagesBeforeUpload = (await api(path)).messages;
  try {
    await panel.getByLabel("选择对话参考文件", { exact: true }).setInputFiles({
      name: "story-reference.txt",
      mimeType: "text/plain",
      buffer: Buffer.from("A private reference for the first session"),
    });
    await until(() => uploadRequests.length, Boolean, "Reference upload starts");
    for (const mode of ["agent", "canvas"]) {
      await page.getByTestId(`workspace-mode-${mode}`).click();
      await until(
        () => page.locator(".cw-workspace").getAttribute("data-workspace-mode"),
        (value) => value === mode,
        `Upload-time switch to ${mode} (page errors: ${errors.join(", ")})`,
      );
      const current = await api(path);
      assert.equal(current.conversationId, first.conversationId);
      assert.deepEqual(current.messages, messagesBeforeUpload);
      assert.equal(current.assets.length, 0, "unacknowledged upload stays pending");
    }
  } finally {
    releaseUpload();
    await page.unroute(uploadPath, holdUpload);
  }
  assert.ok((await referenceSaved).ok());
  const draft = await until(
    () => api(path),
    (value) => value.draft.includes("海边草稿") && value.assets.length === 1,
    "Reference draft must persist",
  );
  page.off("request", recordImport);
  assert.deepEqual(uploadRequests.map(({ method }) => method), ["PUT"]);
  assert.equal(imports.length, 1);
  assert.equal(imports[0].projectId, projectId);
  assert.equal(imports[0].payload.uploadHandle, uploadRequests[0].url.split("/").at(-1));
  const imported = (await api(`/creation/projects/${projectId}`)).assets.find(
    (asset) => asset.name === "story-reference.txt",
  );
  assert.equal(draft.assets[0].id, imported.id);
  assert.equal(draft.conversationId, first.conversationId);
  assert.deepEqual(draft.messages, messagesBeforeUpload);
  await create.click();
  const second = await until(
    () => api(path),
    (value) => value.conversationId !== first.conversationId,
    "New session must activate",
  );
  await until(
    editorText,
    (value) => value === "",
    "New session composer must be empty",
  );
  assert.equal(second.messages.length, 0);
  assert.equal(second.assets.length, 0);
  assert.deepEqual(second.modelSelections, draft.modelSelections);
  await editor.press("ControlOrMeta+z");
  assert.equal(
    await editorText(),
    "",
    "Editor undo must not restore another session's input",
  );

  await api("/creation-test-assistant-gate", { open: false });
  await editor.fill("森林短片");
  await panel.getByRole("button", { name: "发送消息", exact: true }).click();
  await panel.getByText("已收到创作要求。", { exact: true }).waitFor();
  assert.equal(await create.getAttribute("aria-disabled"), "true");
  await history.click();
  await until(
    () => picker.locator(".cw-assistant-session-row").count(),
    (value) => value === 2,
    "Two stored sessions must be listed",
  );
  assert.equal(
    await picker.locator(".cw-assistant-session-row:enabled").count(),
    2,
    "Historical sessions stay browsable read-only while a reply runs",
  );
  assert.ok(
    (await picker
      .locator(".cw-assistant-session-item .cw-assistant-session-action:enabled")
      .count()) > 0,
    "Rename and delete stay available while a reply runs",
  );
  await picker.getByRole("button", { name: /海边短片/ }).click();
  await panel.getByText("会话预览", { exact: true }).waitFor();
  assert.equal((await api(path)).conversationId, second.conversationId);
  await panel.getByRole("button", { name: "切换到此会话" }).click();
  await until(editorText, (value) => value.includes("海边草稿"), "Draft restored while another reply runs");
  assert.ok((await api(path + "/conversations/" + second.conversationId)).activeTurnId);
  await history.click();
  await picker.getByRole("button", { name: /森林短片/ }).click();
  await panel.getByRole("button", { name: "停止回复", exact: true }).waitFor();
  assert.ok(await panel.isVisible());
  assert.equal(await picker.count(), 0);
  await panel.getByRole("button", { name: "停止回复", exact: true }).click();
  await panel.getByText("已停止回复", { exact: true }).waitFor();
  await api("/creation-test-assistant-gate", { open: true });
  await editor.fill("森林草稿");

  await history.click();
  await picker
    .getByRole("textbox", { name: "搜索会话", exact: true })
    .fill("海边");
  await until(
    () => picker.locator(".cw-assistant-session-row").count(),
    (value) => value === 1,
    "Search must filter history",
  );
  await picker.getByRole("button", { name: /海边短片/ }).click();
  const restored = await until(
    () => api(path),
    (value) => value.conversationId === first.conversationId,
    "Original session must restore",
  );
  assert.equal(restored.draft, draft.draft);
  assert.deepEqual(restored.assets, draft.assets);
  assert.deepEqual(restored.modelSelections, draft.modelSelections);
  await until(
    editorText,
    (value) => value.includes("海边草稿") && value.includes("story-reference"),
    "Draft and reference chip must restore",
  );
  assert.equal(await panel.getByText("森林短片", { exact: true }).count(), 0);
  assert.ok(await panel.getByText("海边短片", { exact: true }).count());

  await page.reload();
  await page.getByText("已保存到本机", { exact: true }).waitFor();
  await show();
  await until(
    editorText,
    (value) => value.includes("海边草稿"),
    "Active session draft must survive reload",
  );
  assert.equal((await api(path)).conversationId, first.conversationId);

  // A listing failure is recoverable and must not disable the working conversation.
  await page.route(/\/assistant\/conversations$/, (route) =>
    route.request().method() === "GET"
      ? route.fulfill({ status: 503, json: { detail: "测试历史列表暂不可用" } })
      : route.continue(),
  );
  await page.reload();
  await page.getByText("已保存到本机", { exact: true }).waitFor();
  await show();
  await until(
    editorText,
    (value) => value.includes("海边草稿"),
    "A history-list failure must not block loading the active chat",
  );
  assert.equal(await create.getAttribute("aria-disabled"), "false");
  await history.click();
  await picker.getByRole("alert").waitFor();
  await page.unroute(/\/assistant\/conversations$/);
  await picker.getByRole("button", { name: "重试", exact: true }).click();
  await picker.getByRole("button", { name: /森林短片/ }).waitFor();
  await picker
    .getByRole("textbox", { name: "搜索会话", exact: true })
    .fill("不存在的标题");
  await picker.getByText("没有找到匹配的会话", { exact: true }).waitFor();
  await page.keyboard.press("Escape");
  assert.ok(
    await history.evaluate((element) => element === document.activeElement),
  );
  assert.ok(await panel.isVisible());

  const sessions = () => api(path + "/conversations");
  await history.click();
  await picker.locator(".cw-assistant-session-row").first().waitFor();
  const listedNow = await sessions();
  const otherId = listedNow.items.find((item) => item.id !== listedNow.activeId).id;
  const otherRow = () =>
    picker.locator(".cw-assistant-session-item:not([data-active])").first();
  const renameInput = picker.locator(".cw-assistant-session-rename-input");
  const renamedRow = () =>
    picker
      .locator(".cw-assistant-session-item:not([data-active])")
      .filter({ hasText: "私藏森林分镜" });
  await otherRow().hover();
  await otherRow().getByRole("button", { name: "重命名", exact: true }).click();
  await renameInput.fill("私藏森林分镜");
  await picker.getByRole("button", { name: "保存", exact: true }).click();
  await until(
    () => sessions(),
    (value) => value.items.some((item) => item.id === otherId &&
      item.title === "私藏森林分镜" && item.titleCustom),
    "Renaming must store the custom title",
  );
  await renamedRow().getByRole("button", { name: /私藏森林分镜/ }).waitFor();
  await page.keyboard.press("Escape");
  await page.reload();
  await page.getByText("已保存到本机", { exact: true }).waitFor();
  await show();
  await until(
    editorText,
    (value) => value.includes("海边草稿"),
    "The active conversation draft must load before opening history",
  );
  await history.click();
  await renamedRow().getByRole("button", { name: /私藏森林分镜/ }).waitFor();
  await renamedRow().hover();
  await renamedRow().getByRole("button", { name: "重命名", exact: true }).click();
  await renameInput.fill("");
  await picker.getByRole("button", { name: "保存", exact: true }).click();
  const cleared = await until(
    () => sessions(),
    (value) => value.items.some((item) => item.id === otherId && !item.titleCustom),
    "Clearing the title must restore the derived one",
  );
  const derived = cleared.items.find((item) => item.id === otherId);
  assert.equal(derived.title, "森林短片", "The derived title must come back, never an empty one");
  await otherRow().hover();
  await otherRow().getByRole("button", { name: "重命名", exact: true }).click();
  await renameInput.fill("不应保存");
  await picker
    .locator(".cw-assistant-session-rename")
    .getByRole("button", { name: "取消", exact: true })
    .click();
  assert.equal(
    (await sessions()).items.find((item) => item.id === otherId).title,
    "森林短片",
    "Cancelling a rename must keep the current title",
  );
  await otherRow().getByRole("button", { name: /森林短片/ }).waitFor();
  await page.keyboard.press("Escape");

  // Saving the outgoing draft is a prerequisite; failure preserves it and avoids creating a thread.
  await page.route(/\/assistant\/draft$/, (route) =>
    route.fulfill({ status: 503, json: { detail: "测试草稿保存失败" } }),
  );
  await create.click();
  await panel
    .getByRole("alert")
    .filter({ hasText: "测试草稿保存失败" })
    .waitFor();
  assert.equal((await api(path)).conversationId, first.conversationId);
  assert.equal((await api(path + "/conversations")).items.length, 2);
  assert.ok((await editorText()).includes("海边草稿"));
  await page.unroute(/\/assistant\/draft$/);
  await history.click();
  await picker.getByRole("button", { name: /森林短片/ }).waitFor();
  await picker
    .getByRole("textbox", { name: "搜索会话", exact: true })
    .fill("森林");
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("Enter");
  await until(
    editorText,
    (value) => value === "森林草稿",
    "Second session draft must remain independent",
  );
  const contexts = (await api("/creation-test-health")).assistantContexts;
  assert.ok(contexts.length >= 2);
  assert.ok(
    !JSON.stringify(contexts.at(-1)).includes("海边短片"),
    "New session model context must not contain the old story",
  );

  // Release the turn only after the full list has arrived in the stream.
  const suggestions = panel.getByRole("group", { name: "建议回复", exact: true });
  const send = panel.getByRole("button", { name: "发送消息", exact: true });
  const choice = "展开海边重逢的完整分镜";
  const listItems = panel.locator(".cw-chat-markdown ul").filter({ hasText: choice }).getByRole("listitem");
  await api("/creation-test-assistant-gate", { open: false });
  await editor.fill("建议回复验收");
  await send.click();
  await listItems.nth(3).waitFor();
  assert.equal(await suggestions.count(), 0);
  // Keep the next draft unsaved until the running turn's final snapshot arrives.
  // #575: all next-turn pickers remain editable, and completion owns no draft fields.
  const heldDrafts = [];
  const draftPattern = /\/assistant\/draft$/;
  const holdDraft = (route) => heldDrafts.push(route);
  await page.route(draftPattern, holdDraft);
  const nextDraft = "下一轮草稿，当前回复不能覆盖";
  try {
    const agentPicker = panel.locator(".cw-agent-picker > .chat-picker-trigger");
    assert.equal(await agentPicker.isEnabled(), true);
    assert.equal(await panel.locator(".cw-skill-trigger").isEnabled(), true);
    assert.ok((await panel.locator(".cw-assistant-toolbar .chat-picker-trigger").evaluateAll(
      (buttons) => buttons.every((button) => !button.disabled),
    )));
    await agentPicker.click();
    await panel.locator(".cw-agent-edit").first().click();
    await page.locator(".cw-agent-submenu").getByRole("menuitemradio", { name: "High", exact: true }).click();
    await page.keyboard.press("Escape");
    await editor.fill(nextDraft);
    await until(() => heldDrafts.length, (count) => count > 0, "Hold the next draft save");
    await api("/creation-test-assistant-gate", { open: true });
    await suggestions.getByRole("button").last().waitFor();
    assert.equal(await editorText(), nextDraft);
    await agentPicker.click();
    await panel.locator(".cw-agent-edit").first().click();
    assert.equal(await page.locator(".cw-agent-submenu")
      .getByRole("menuitemradio", { name: "High", exact: true }).getAttribute("aria-checked"), "true");
    await page.keyboard.press("Escape");
  } finally {
    await page.unroute(draftPattern, holdDraft);
    await Promise.all(heldDrafts.map((route) => route.continue()));
    await api("/creation-test-assistant-gate", { open: true });
  }
  await until(() => api(path), (value) => value.draft === nextDraft, "Persist the preserved next draft");
  const options = suggestions.getByRole("button");
  await options.last().waitFor();
  assert.equal(await options.count(), 3);

  const resize = panel.getByRole("separator", { name: "调整 AI 对话宽度" });
  const dock = await page.locator(".cw-workspace").getAttribute("data-chat-dock");
  const widen = dock === "right" ? -1 : 1;
  const bounds = await resize.boundingBox();
  const x = bounds.x + bounds.width / 2;
  const y = bounds.y + bounds.height / 2;
  const rows = () => options.evaluateAll((buttons) =>
    new Set(buttons.map((button) => button.getBoundingClientRect().top)).size,
  );
  await page.mouse.move(x, y);
  await page.mouse.down();
  await page.mouse.move(x + widen * 240, y, { steps: 5 });
  await page.mouse.up();
  const wideRows = await rows();
  const wideBounds = await resize.boundingBox();
  await page.mouse.move(wideBounds.x + wideBounds.width / 2, y);
  await page.mouse.down();
  await page.mouse.move(x - widen * 170, y, { steps: 5 });
  await page.mouse.up();
  assert.ok(await rows() > wideRows, "Suggested reply buttons should wrap as the panel narrows");
  await resize.press("End");

  const choiceButton = suggestions.getByRole("button", { name: choice, exact: true });
  let turnRequests = 0;
  page.on("request", (item) => {
    if (item.method() === "POST" && item.url().endsWith("/assistant/turns")) turnRequests++;
  });
  await editor.fill("我想自己回复");
  const typedDraft = await until(() => api(path), (value) => value.draft === "我想自己回复", "Save typed draft");
  assert.ok(await choiceButton.isVisible(), "Suggestions should remain visible while drafting");
  assert.equal(await choiceButton.getAttribute("title"), "用这条建议填写草稿");
  await choiceButton.click();
  const replacement = await until(() => api(path), (value) => value.draft === choice, "Save suggested text as a draft");
  assert.deepEqual(replacement.messages, typedDraft.messages);
  assert.equal(await editorText(), choice);
  assert.ok(await editor.evaluate((element) => element === document.activeElement));
  await editor.press("ControlOrMeta+z");
  assert.equal(await editorText(), "我想自己回复");
  await editor.fill("");
  const beforeChoice = await until(() => api(path), (value) => value.draft === "", "Clear previous draft");
  await choiceButton.click();
  assert.equal(await editorText(), choice, "Selecting a suggestion should fill the empty composer");
  const revised = choice + "！";
  await page.keyboard.insertText("！");
  const filled = await until(() => api(path), (value) => value.draft === revised, "Save the user's edit before sending");
  assert.deepEqual(filled.messages, beforeChoice.messages);
  assert.equal(turnRequests, 0);
  const request = page.waitForRequest((item) =>
    item.method() === "POST" && item.url().endsWith("/assistant/turns"),
  );
  await send.click();
  const submitted = (await request).postDataJSON();
  assert.equal(submitted.text, revised);
  assert.deepEqual(submitted.content, filled.draftContent);
  assert.deepEqual(submitted.assets, []);
  const afterChoice = await until(
    () => api(path),
    (value) => value.messages.length === beforeChoice.messages.length + 2 &&
      value.messages.at(-1)?.status === "complete",
    "Manually sending a suggested reply must persist one ordinary user turn",
  );
  assert.equal(afterChoice.messages.at(-2).role, "user");
  assert.equal(afterChoice.messages.at(-2).text, revised);
  assert.equal(turnRequests, 1);
  await suggestions.waitFor({ state: "detached" });
  await listItems.nth(3).waitFor();

  // A reference-only draft is editable too. Keep the attachment through replacement, reload and Send.
  await editor.fill("建议回复验收");
  await send.click();
  await choiceButton.waitFor();
  // Query persisted state after this upload's draft acknowledgement, outside publication.
  const attachmentSaved = page.waitForResponse((response) => response.request().method() === "PUT" &&
    response.url().endsWith("/assistant/draft") &&
    response.request().postDataJSON().assets?.some((asset) => asset.name === "shot-notes.txt"));
  const chooser = page.waitForEvent("filechooser");
  await panel.getByRole("button", { name: "上传参考", exact: true }).click();
  await (await chooser).setFiles({
    name: "shot-notes.txt", mimeType: "text/plain", buffer: Buffer.from("Storyboard notes"),
  });
  assert.ok((await attachmentSaved).ok());
  const attached = await until(() => api(path), (value) => value.assets.length === 1, "Save attachment");
  await choiceButton.click();
  await until(() => api(path), (value) => value.draft.includes(choice), "Save choice with attachment");
  await panel.getByRole("button", { name: "使用技能", exact: true }).click();
  await panel.getByRole("option", { name: /character-replacement/ }).click();
  const alternate = "换一个安静克制的结尾";
  await suggestions.getByRole("button", { name: alternate, exact: true }).click();
  const edited = await until(() => api(path), (value) => value.draft.includes(alternate), "Replace the draft again");
  assert.deepEqual(edited.messages, attached.messages);
  assert.deepEqual(edited.assets, attached.assets);
  assert.deepEqual(edited.draftContent.filter((part) => part.type === "reference"),
    attached.draftContent.filter((part) => part.type === "reference"));
  assert.deepEqual(edited.skills, ["character-replacement"]);
  assert.deepEqual(edited.draftContent.filter((part) => part.type === "text").map((part) => part.text.trim()), [alternate]);
  await page.reload();
  await page.getByText("已保存到本机", { exact: true }).waitFor();
  await show();
  await until(editorText, (text) => text.includes(alternate) && text.includes("shot-notes.txt") &&
    text.includes("/character-replacement"), "Restore edited draft");
  const manualRequest = page.waitForRequest((item) => item.method() === "POST" && item.url().endsWith("/assistant/turns"));
  await send.click();
  const manual = (await manualRequest).postDataJSON();
  assert.equal(manual.text, edited.draft);
  assert.deepEqual(manual.content, edited.draftContent);
  assert.deepEqual(manual.skills, edited.skills);
  assert.deepEqual(manual.assets, edited.assets.map((asset) => asset.id));
  await until(() => api(path), (value) => value.messages.length === edited.messages.length + 2 &&
    value.messages.at(-1)?.status === "complete", "Complete the manually submitted turn");

  await history.click();
  await picker.locator(".cw-assistant-session-row").first().waitFor();
  const activeBefore = await until(
    () => api(path),
    (value) => !!value.conversationId,
    "Read the active conversation before deleting it",
  );
  const listedBefore = await api(path + "/conversations");
  const activeItem = picker.locator(".cw-assistant-session-item[data-active]");
  await activeItem.hover();
  await activeItem.locator(".cw-assistant-session-action").last().click();
  await activeItem.locator(".cw-assistant-session-confirm").waitFor();
  let activateAttempts = 0;
  const activatePattern = /\/assistant\/conversations\/[^/]+\/activate$/;
  await page.route(activatePattern, async (route) => {
    activateAttempts += 1;
    await route.fulfill({ status: 500, json: { detail: "activate failed" } });
  });
  await activeItem.locator(".cw-assistant-session-action.is-danger").click();
  const listedAfter = await until(
    () => api(path + "/conversations"),
    (value) => value.items.length === listedBefore.items.length - 1,
    "Deleting the active conversation must persist",
  );
  assert.ok(
    !listedAfter.items.some((item) => item.id === activeBefore.conversationId),
    "The deleted conversation must be gone from the server list",
  );
  await until(
    () => activateAttempts,
    (value) => value === 1,
    "Deleting the active conversation must attempt to promote exactly one replacement",
  );
  await page.keyboard.press("Escape");
  if (await picker.isVisible()) await history.click();
  const loadError = panel.getByRole("alert").filter({ hasText: "读取对话失败" });
  await loadError.waitFor();
  assert.equal(
    await editor.getAttribute("aria-disabled"),
    "true",
    "The composer must stay disabled while the deleted conversation is still shown",
  );
  assert.ok(
    await send.isDisabled(),
    "Sending must stay blocked after the promote step failed",
  );
  const reload = panel.getByRole("button", { name: "重新加载", exact: true });
  await reload.waitFor();
  await page.unroute(activatePattern);
  await reload.click();
  await until(
    () => editor.getAttribute("aria-disabled"),
    (value) => value !== "true",
    "Reloading must re-enable the composer once the promoted conversation loads",
  );
  await loadError.waitFor({ state: "detached" });
  const promoted = await until(
    () => api(path),
    (value) => !!value.conversationId && value.conversationId !== activeBefore.conversationId,
    "The server must promote another conversation",
  );
  assert.ok(promoted.conversationId);

  await create.click();
  await until(
    () => api(path),
    (value) => value.messages.length === 0,
    "A new empty conversation must be active",
  );
  if (!(await picker.isVisible())) await history.click();
  const emptyRow = picker.locator(".cw-assistant-session-item[data-active]");
  await emptyRow.waitFor();
  await emptyRow.hover();
  await emptyRow.getByRole("button", { name: "重命名", exact: true }).click();
  await picker.locator(".cw-assistant-session-rename-input").fill("空白会话标题");
  await picker.getByRole("button", { name: "保存", exact: true }).click();
  await until(
    () => api(path + "/conversations"),
    (value) =>
      value.items.some(
        (item) =>
          item.title === "空白会话标题" && item.titleCustom && !item.messageCount,
      ),
    "The empty conversation must take the custom title",
  );
  if (await picker.isVisible()) await history.click();
  await until(
    () => picker.count(),
    (value) => value === 0,
    "The history must close before the header is read",
  );
  await until(
    () => panel.getByRole("heading", { level: 2 }).textContent(),
    (value) => value?.includes("空白会话标题") ?? false,
    "The session header must show the custom title of an empty conversation",
  );

  await api("/creation-test-assistant-gate", { open: false });
  await editor.fill("生成中删除");
  await send.click();
  await panel.getByText("已收到创作要求。", { exact: true }).waitFor();
  const before = (await api(path + "/conversations")).items.length;
  if (!(await picker.isVisible())) await history.click();
  const streamingRow = picker.locator(".cw-assistant-session-item[data-active]");
  await streamingRow.waitFor();
  assert.equal(
    await streamingRow.locator(".cw-assistant-session-row").isDisabled(),
    false,
    "Historical session rows stay browsable read-only while a reply runs (P2C-03)",
  );
  await streamingRow.hover();
  await streamingRow.getByRole("button", { name: "重命名", exact: true }).click();
  await picker.locator(".cw-assistant-session-rename-input").fill("生成中改名");
  await picker.getByRole("button", { name: "保存", exact: true }).click();
  await until(
    () => api(path + "/conversations"),
    (value) => value.items.some((item) => item.title === "生成中改名" && item.titleCustom),
    "Renaming must not wait for the reply to finish",
  );
  await streamingRow.hover();
  await streamingRow.getByRole("button", { name: "删除", exact: true }).click();
  await picker.locator(".cw-assistant-session-confirm").waitFor();
  await streamingRow.locator(".cw-assistant-session-action.is-danger").click();
  await until(
    () => api(path + "/conversations"),
    (value) => value.items.length === (before === 1 ? 1 : before - 1),
    "Deleting the generating conversation must remove it",
  );
  await until(
    () => api(path),
    (value) => value.activeTurnId === undefined && !value.messages.some((item) => item.status === "streaming"),
    "Its turn must be recorded as stopped",
  );
  await until(
    () => editor.getAttribute("aria-disabled"),
    (value) => value !== "true",
    "The composer must come back after the generating conversation is gone",
  );
  await api("/creation-test-assistant-gate", { open: true });

  const secret = "sk-T2fixture7f3a9c2e1b4d8f6a0c5e9b2d7f1a3c8e";
  const shownText = () => panel.getByRole("log", { name: "对话消息", exact: true }).innerText();
  const showKey = panel.getByRole("button", { name: "显示密钥", exact: true });
  await create.click();
  await until(
    () => api(path),
    (value) => value.messages.length === 0,
    "A new conversation must open for the key check",
  );
  await editor.fill(`接入密钥 ${secret}`);
  await send.click();
  const keyed = await until(
    () => api(path),
    (value) =>
      value.messages.at(-1)?.status === "complete" && value.activeTurnId === undefined,
    "The keyed reply must finish",
  );
  assert.ok(keyed.messages[0].text.includes(secret), "Stored text keeps the original key");
  await until(shownText, (value) => value.includes("sk-T…3c8e"), "The bubble must mask the key");
  assert.ok(!(await shownText()).includes(secret));
  await showKey.click();
  await until(shownText, (value) => value.includes(secret), "The eye must reveal the key");
  await create.click();
  await until(
    () => api(path),
    (value) => value.conversationId !== keyed.conversationId,
    "Another conversation must activate",
  );
  if (!(await picker.isVisible())) await history.click();
  const keyedRow = picker.getByRole("button", { name: /接入密钥 sk-T…/ });
  assert.ok(!(await keyedRow.innerText()).includes(secret.slice(0, 12)), "The history title must mask the key");
  await keyedRow.click();
  await until(
    () => api(path),
    (value) => value.conversationId === keyed.conversationId,
    "The keyed conversation must restore",
  );
  await showKey.waitFor();
  await until(shownText, (value) => value.includes("sk-T…3c8e"), "Returning must mask the key again");
  assert.ok(!(await shownText()).includes(secret));
  if (await picker.isVisible()) await page.keyboard.press("Escape");

  const waitForConversation = (matches, label) => until(() => api(path), matches, label);
  const savedDraft = (text) => waitForConversation((state) => state.draft === text, `Persist draft "${text}"`);
  const expectComposer = (text) => until(editorText, (value) => value === text, `Restore composer "${text}"`);
  const selectWorkspaceMode = async (layoutMode) => {
    await page.getByTestId(`workspace-mode-${layoutMode}`).click();
    await page.locator(`.cw-workspace[data-workspace-mode="${layoutMode}"]`).waitFor();
    await show();
  };
  await create.click();
  await waitForConversation((value) =>
    value.conversationId !== keyed.conversationId && !value.messages.length, "Open a new conversation for Ask");
  await expectComposer("");
  const mode = panel.locator("[data-assistant-mode-toggle]");
  await mode.click();
  await panel.locator('[data-assistant-mode-option="ask"]').click();
  await editor.fill("请先询问时长，再规划验收短片");
  await send.click();
  const deciding = await waitForConversation((value) =>
    value.decisions?.some((decision) => decision.status === "waiting_input") && !value.activeTurnId,
    "Wait for the first session to release its turn");
  const question = deciding.decisions.find((decision) => decision.status === "waiting_input");
  const verifyPreview = async (stateSelector) => {
    for (const locale of ["zh-CN", "en-US"]) {
      const preview = await browser.newPage({ locale, viewport: { width: 1440, height: 1000 } });
      try {
        await preview.addInitScript((selectedLocale) => {
          localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
          localStorage.setItem("opendirector.locale.v1", selectedLocale);
        }, locale);
        const mutations = [];
        preview.on("request", (request) => {
          if (request.url().includes("/assistant/") && request.method() !== "GET")
            mutations.push(request.method() + " " + request.url());
        });
        await preview.goto(`${base}/ai-tool/ai-canvas/${projectId}`);
        await preview.locator('[data-testid="canvas-workspace"][data-edit-mode="preview"]').waitFor();
        const previewPanel = preview.locator("#canvas-assistant");
        if (!(await previewPanel.isVisible())) await preview.getByRole("button", {
          name: locale === "zh-CN" ? "与 AI 对话" : "Chat with AI", exact: true,
        }).click();
        for (const layoutMode of ["canvas", "agent"]) {
          await preview.getByTestId(`workspace-mode-${layoutMode}`).click();
          await preview.locator(`.cw-workspace[data-workspace-mode="${layoutMode}"]`).waitFor();
          const previewCard = previewPanel.locator(stateSelector);
          await previewCard.waitFor();
          if (await previewCard.getAttribute("data-decision-status") === "waiting_input") {
            await previewCard.getByText("请选择时长", { exact: true }).waitFor();
            const choices = locale === "zh-CN" ? "8 秒（推荐） · 15 秒" : "8 秒 (Recommended) · 15 秒";
            await previewCard.getByText(choices, { exact: true }).waitFor();
          }
          assert.equal(await previewPanel.locator("[data-question-answer-panel], [data-confirm-plan-button], [data-adjust-plan-button], .cw-question-continue-button, .is-reopenable").count(), 0);
          assert.equal(await previewPanel.locator(".cw-assistant-composer").evaluate((element) => element.inert), true);
          assert.equal(await previewPanel.locator("[data-assistant-mode-toggle]").isDisabled(), true);
          assert.equal(await previewPanel.locator(".cw-agent-picker > .chat-picker-trigger").isDisabled(), true);
          assert.equal(await previewPanel.locator(".cw-skill-trigger").isDisabled(), true);
        }
        assert.deepEqual(mutations, [], "Preview must not save drafts or mutate decision state");
      } finally {
        await preview.close();
      }
    }
  };
  await verifyPreview(`[data-question-summary-card="${question.requestId}"][data-decision-status="waiting_input"]`);
  const decidingTitle = (await api(path + "/conversations")).items.find(
    (item) => item.id === deciding.conversationId,
  ).title;
  const answeringSession = picker.getByTitle(decidingTitle, { exact: true });
  const switchLanguage = async (locale) => {
    const current = await page.locator("html").getAttribute("lang");
    await page.getByRole("button", { name: current === "zh-CN" ? "设置" : "Settings", exact: true }).click();
    await page.locator("#settings-language").selectOption(locale);
    await page.locator(".cw-settings-close").click();
    await page.locator(`html[lang="${locale}"]`).waitFor({ state: "attached" });
  };
  const card = panel.locator(`[data-question-summary-card="${question.requestId}"]`);
  const answerPanel = page.locator(`#canvas-assistant [data-question-answer-panel="${question.requestId}"]`);
  for (const layoutMode of ["agent", "canvas"]) {
    await selectWorkspaceMode(layoutMode);
    await answerPanel.getByText("8 秒（推荐）", { exact: true }).waitFor();
    assert.equal(await mode.getAttribute("data-mode"), "ask");
    assert.equal(await card.isVisible(), true);
  }
  await switchLanguage("en-US");
  await answerPanel.getByText("8 秒 (Recommended)", { exact: true }).waitFor();
  await switchLanguage("zh-CN");
  await answerPanel.locator('[data-question-option="8"]').press("ArrowDown");
  assert.equal(await answerPanel.locator(":focus").getAttribute("data-question-option"), "15");
  const defer = answerPanel.locator("[data-question-defer-button]");
  await defer.click();
  const normalDraft = "留给下一轮的普通聊天草稿";
  await editor.fill(normalDraft);
  await savedDraft(normalDraft);
  await card.click();
  await answerPanel.waitFor();
  assert.equal(await editorText(), "");
  assert.equal(await send.isEnabled(), false);
  const customAnswer = "12 秒，自定义结尾";
  await editor.fill(customAnswer);
  await selectWorkspaceMode("agent");
  await expectComposer(customAnswer);
  await defer.click();
  assert.equal(await editorText(), normalDraft);
  await card.click();
  await expectComposer(customAnswer);
  const answersPattern = /\/assistant\/decisions\/[^/]+\/answers$/;
  // Fetch the real receipt, then hold it until the browser has switched conversations.
  const intercepted = Promise.withResolvers();
  await page.route(answersPattern, (route) => intercepted.resolve(route), { times: 1 });
  await send.click();
  const answerRoute = await intercepted.promise;
  const response = await answerRoute.fetch();
  const answerReceipt = await response.json();
  assert.equal(answerReceipt.status, "answer_saved");
  assert.equal(answerReceipt.task.conversationId, deciding.conversationId);
  assert.equal(answerReceipt.decision.answers[0].customText, customAnswer);
  assert.equal((await api(path)).draft, normalDraft);
  await create.click();
  const other = await waitForConversation((value) =>
    value.conversationId !== deciding.conversationId, "Switch away from the answering session");
  await editor.fill("另一会话的草稿");
  await savedDraft("另一会话的草稿");
  const unexpectedStarts = [];
  const observe = (request) => {
    if (request.url().includes("/assistant/continuations/")) unexpectedStarts.push(request.url());
  };
  page.on("request", observe);
  const answerDelivered = page.waitForResponse((response) => answersPattern.test(response.url()));
  await answerRoute.fulfill({ response });
  await (await answerDelivered).finished();
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  await page.locator("[data-question-answer-panel]").waitFor({ state: "detached" });
  const stable = await api(path);
  assert.equal(stable.conversationId, other.conversationId);
  assert.deepEqual(stable.messages, []);
  assert.equal(await editorText(), "另一会话的草稿");
  assert.equal(await card.count(), 0);
  assert.deepEqual(unexpectedStarts, []);
  page.off("request", observe);
  await history.click();
  await answeringSession.click();
  await expectComposer(normalDraft);
  await verifyPreview(`[data-question-summary-card="${question.requestId}"][data-decision-status="answer_saved"]`);
  for (const layoutMode of ["canvas", "agent"]) {
    await selectWorkspaceMode(layoutMode);
    assert.equal(await card.locator(".cw-question-continue-button").isEnabled(), true);
    await expectComposer(normalDraft);
  }
  await card.locator(".cw-question-continue-button").click();
  const confirmPlan = panel.locator("[data-confirm-plan-button]");
  await confirmPlan.waitFor();
  await page.reload();
  await show();
  await confirmPlan.waitFor();
  assert.equal(await mode.getAttribute("data-mode"), "ask");

  await create.click();
  await waitForConversation((value) => value.conversationId !== deciding.conversationId,
    "Open a conversation without an Ask task");
  assert.equal(await mode.getAttribute("data-mode"), "auto");
  await history.click();
  await answeringSession.click();
  await confirmPlan.waitFor();
  assert.equal(await mode.getAttribute("data-mode"), "ask");
  await panel.locator(".cw-plan-confirmation-steps").getByText("工程变更", { exact: true }).waitFor();
  await switchLanguage("en-US");
  await page.locator("#canvas-assistant").getByRole("button", { name: "Confirm and execute", exact: true }).waitFor();
  await page.locator("#canvas-assistant .cw-plan-confirmation-steps")
    .getByText("Project change", { exact: true }).waitFor();
  await switchLanguage("zh-CN");
  assert.equal(await mode.getAttribute("data-mode"), "ask");

  await verifyPreview(`[data-plan-confirmation-card="${question.taskId}"]`);
  for (const layoutMode of ["canvas", "agent"]) {
    await selectWorkspaceMode(layoutMode);
    assert.equal(await confirmPlan.isEnabled(), true);
    await expectComposer(normalDraft);
    const bounds = await confirmPlan.boundingBox();
    assert.ok(bounds.width > 0 && bounds.height > 0);
  }

  const taskState = (state) => state.tasks?.find((task) => task.taskId === question.taskId);
  await confirmPlan.click();
  const failed = await waitForConversation((state) =>
    !state.activeTurnId && taskState(state)?.stage === "execution_failed", "Finish a rejected execution");
  assert.equal(await mode.getAttribute("data-mode"), "auto");
  await panel.locator("[data-adjust-plan-button]").click();
  await confirmPlan.waitFor({ state: "visible" });
  await expectComposer(normalDraft);
  assert.equal(await mode.getAttribute("data-mode"), "ask");

  const refinement = page.waitForRequest((request) =>
    request.method() === "POST" && request.url().endsWith("/assistant/turns"));
  await editor.fill("请改版计划");
  await send.click();
  assert.equal((await refinement).postDataJSON().mode, "ask");
  const refinedPlan = await waitForConversation((state) =>
    !state.activeTurnId && taskState(state)?.plan?.summary === "已保留自定义结尾并改版计划。", "Save the next plan in the original task");
  assert.equal(taskState(refinedPlan).planRevision, taskState(failed).planRevision + 2);

  await selectWorkspaceMode("canvas");
  await api("/creation-test-assistant-gate", { open: false });
  await panel.locator(`[data-plan-revision="${taskState(refinedPlan).planRevision}"] [data-confirm-plan-button]`).click();
  const executing = await waitForConversation((state) =>
    state.activeTurnId && taskState(state)?.stage === "executing",
    "Execution must have a service-assigned turn ID");
  await panel.locator('[data-assistant-mode-toggle][data-mode="auto"]').waitFor();
  const stopped = page.waitForRequest((request) => request.method() === "POST" && new URL(request.url()).pathname.endsWith("/stop"));
  await panel.getByRole("button", { name: "停止回复", exact: true }).click();
  const stopURL = new URL((await stopped).url());
  assert.ok(stopURL.pathname.endsWith(`/${executing.activeTurnId}/stop`));
  assert.equal(stopURL.searchParams.get("conversationId"), deciding.conversationId);
  await waitForConversation((value) =>
    !value.activeTurnId && value.messages.at(-1)?.status === "stopped", "Stop the confirmed execution");

  await api("/creation-test-assistant-gate", { open: true });

  // History stays inside a narrow assistant, closes outside, and all header controls fit.
  await panel.evaluate((element) =>
    element.style.setProperty("--assistant-width", "300px"),
  );
  await history.click();
  await picker.locator(".cw-assistant-session-row").first().waitFor();
  const panelBox = await panel.boundingBox();
  for (const control of await panel
    .locator(".cw-assistant-header button")
    .all()) {
    const box = await control.boundingBox();
    assert.ok(
      box.x >= panelBox.x && box.x + box.width <= panelBox.x + panelBox.width,
    );
  }
  await panel.screenshot({
    path:
      process.env.ASSISTANT_SCREENSHOT ??
      "/tmp/opendirector-assistant-sessions.png",
  });
  await editor.click();
  assert.equal(await picker.count(), 0);

  await create.click();
  await until(() => api(path), (state) => state.conversationId !== deciding.conversationId &&
    state.messages.length === 0, "Start a fresh review conversation");
  const script = "## 场1 夜 内 车站\n出场：林夏\n林夏：明天见。";
  await page.getByLabel("选择本地素材文件", { exact: true }).setInputFiles({
    name: "station.txt", mimeType: "text/plain", buffer: Buffer.from(script),
  });
  const openScript = async () => {
    await page.locator(".cw-script-card").click();
    await page.getByRole("button", { name: "展开编辑", exact: true }).click();
    await page.getByRole("button", { name: "剧本助手", exact: true }).click();
    await page.locator("[data-pending-references] summary").click();
  };
  await openScript();
  const review = panel.getByRole("button", { name: "审稿", exact: true });
  await review.waitFor();
  await editor.click();
  await panel.locator("[data-pending-references]").waitFor({ state: "hidden" });
  await until(
    () => editor.evaluate((element) =>
      element.isContentEditable && element.getAttribute("aria-disabled") !== "true"),
    Boolean,
    "The editor must be editable after inserting the pending reference",
  );
  await editor.focus();
  await until(
    () => editor.evaluate((element) => element === document.activeElement),
    Boolean,
    "The editor must regain focus after inserting the pending reference",
  );
  const chip = editor.locator("[data-reference]");
  const originalChip = await chip.getAttribute("data-reference");
  const updatedScript = script.replace("明天见", "周日见");
  await page.keyboard.insertText("请重点看时间。");
  await until(
    () => editorText(),
    (text) => text.includes("请重点看时间。"),
    "The typed draft must be written into the editor",
  );
  assert.match(await editorText(), /请重点看时间/);
  await page.locator(".cw-script-card").click();
  await page.getByRole("button", { name: "展开编辑", exact: true }).click();
  await page.getByRole("button", { name: "编辑本场", exact: true }).click();
  await page.locator(".cw-text-window textarea").fill(updatedScript);
  await page.getByRole("button", { name: "剧本", exact: true }).click();
  await page.getByRole("button", { name: "剧本助手", exact: true }).click();
  await page.locator("[data-pending-references] summary").click();
  await review.click();
  const update = panel.getByRole("button", { name: "更新引用并继续", exact: true });
  await update.waitFor();
  const pending = panel.locator("[data-pending-references]");
  await pending.getByRole("button", { name: "取消", exact: true }).click();
  assert.equal(await chip.getAttribute("data-reference"), originalChip);
  assert.doesNotMatch(await editor.innerText(), /审阅引用的剧本/);
  await review.click();
  await update.click();
  await editor.getByText(/审阅引用的剧本/).waitFor();
  assert.match(await editor.innerText(), /请重点看时间/);
  assert.equal(await chip.count(), 1);
  const reference = JSON.parse(await chip.getAttribute("data-reference"));
  assert.equal(reference.nodeId, JSON.parse(originalChip).nodeId);
  assert.notEqual(reference.assetId, JSON.parse(originalChip).assetId);
  const projectPath = `/creation/projects/${projectId}`;
  const beforeReview = await api(projectPath);
  const item = beforeReview.canvasItems.find((node) => node.id === reference.nodeId);
  assert.equal(item.binding.objectRef.assetId, reference.assetId);
  await send.click();
  const reviewed = await until(() => api(path), (state) => state.messages.length === 2 &&
    state.messages[1].status === "complete" && !state.activeTurnId, "Complete the screenplay review");
  const [reviewTurn, reply] = reviewed.messages;
  assert.equal(reviewTurn.role, "user");
  assert.match(reviewTurn.text, /只在对话里回复，不修改工程/);
  assert.deepEqual(reviewTurn.skills, ["screenplay"]);
  assert.deepEqual(reviewTurn.content.filter((part) => part.type === "reference"), [reference]);
  assert.equal(reviewTurn.turnReferences.length, 1);
  assert.deepEqual(reviewTurn.turnReferences[0].asset, item.binding.objectRef);
  assert.deepEqual(reviewTurn.turnReferences[0].sourceVersion,
    { objectType: "canvas_item", id: item.id, revision: item.revision });
  assert.equal(reply.role, "assistant");
  assert.equal(reply.text, "已收到创作要求。这是隔离测试回复。");
  await panel.getByText(reply.text, { exact: true }).waitFor();
  const afterReview = await api(projectPath);
  assert.deepEqual(afterReview.canvasItems, beforeReview.canvasItems);
  assert.deepEqual(afterReview.jobs, beforeReview.jobs);
  const content = await fetch(`${base}/api${projectPath}/assets/${reference.assetId}/content`, { headers });
  assert.equal(content.status, 200);
  assert.equal(await content.text(), updatedScript);

  await create.click();
  await until(editorText, (text) => text === "", "Wait for the new composer");
  await editor.fill("晨雾中的码头");
  const harbor = await until(() => api(path), (chat) => chat.draft === "晨雾中的码头", "Save harbor prompt");
  await create.click();
  await until(editorText, (text) => text === "", "Wait for the new composer");
  await api("/creation-test-assistant-gate", { open: false });
  await editor.fill("雨夜的车站");
  await send.click();
  await panel.getByText("已收到创作要求。", { exact: true }).waitFor();
  const station = await api(path);
  assert.ok(station.activeTurnId);
  const readChat = (chat) => api(path + "/conversations/" + chat.conversationId);
  await history.click();
  await picker.getByRole("button", { name: /晨雾中的码头/ }).click();
  await panel.getByRole("button", { name: "切换到此会话" }).click();
  await until(editorText, (text) => text === harbor.draft, "Restore harbor prompt");
  await send.click();
  await panel.getByText("已收到创作要求。", { exact: true }).waitFor();
  await editor.fill("保留码头远景，下一镜切到渡船");
  const runningHarbor = await until(() => readChat(harbor),
    (chat) => chat.activeTurnId && chat.draft === "保留码头远景，下一镜切到渡船", "Save draft during reply");
  assert.notEqual(runningHarbor.activeTurnId, station.activeTurnId);
  await history.click();
  await until(() => picker.getByText(/回复中/).count(), (count) => count === 2, "Both chats must be running");
  await picker.getByRole("button", { name: /雨夜的车站/ }).click();
  await panel.getByRole("button", { name: "切换到此会话" }).click();
  await panel.getByRole("log").getByText("雨夜的车站", { exact: true }).waitFor();
  await panel.getByRole("button", { name: "停止回复", exact: true }).click();
  await panel.getByText("已停止回复", { exact: true }).waitFor();
  assert.equal((await readChat(harbor)).activeTurnId, runningHarbor.activeTurnId);
  await api("/creation-test-assistant-gate", { open: true });
  const completedHarbor = await until(() => readChat(harbor),
    (chat) => !chat.activeTurnId && chat.messages.at(-1)?.status === "complete", "Harbor finishes independently");
  assert.equal(completedHarbor.messages.at(-1).text, "已收到创作要求。这是隔离测试回复。");
  assert.equal(completedHarbor.draft, runningHarbor.draft);
  await page.reload();
  await page.getByText("已保存到本机", { exact: true }).waitFor();
  await show();
  await panel.getByText("已停止回复", { exact: true }).waitFor();
  const stoppedStation = await api(path);
  assert.equal(stoppedStation.conversationId, station.conversationId);
  assert.equal(stoppedStation.messages.at(-1).status, "stopped");
  assert.equal(stoppedStation.messages.at(-1).text, "已收到创作要求。");
  await history.click();
  await picker.getByRole("button", { name: /晨雾中的码头/ }).click();
  await panel.getByText(completedHarbor.messages.at(-1).text, { exact: true }).waitFor();
  await until(editorText, (text) => text === runningHarbor.draft, "Reopen completed reply and unsent draft");
  assert.equal((await api(path)).conversationId, harbor.conversationId);

  await create.click();
  await until(editorText, (text) => text === "", "Start an empty chat for queue handoff");
  await api("/creation-test-assistant-gate", { open: false });
  await editor.fill("第一镜");
  const starting = page.waitForRequest((req) => req.url().endsWith("/assistant/turns") && req.method() === "POST");
  await send.click();
  const sent = await starting;
  await panel.getByText("已收到创作要求。", { exact: true }).waitFor();
  const followupId = crypto.randomUUID();
  const queued = await fetch(base + "/api" + path + "/messages", {
    method: "POST",
    headers: { ...headers, "Content-Type": "application/json",
      "X-OpenDirector-Session": sent.headers()["x-opendirector-session"] },
    body: JSON.stringify({ ...sent.postDataJSON(), id: followupId, text: "第二镜", content: [{ type: "text", text: "第二镜" }],
      expectedRevision: (await api(path)).revision }),
  });
  assert.equal(queued.status, 202, await queued.text());
  await editor.fill("留给第三镜的草稿");
  await until(() => api(path), (chat) => chat.draft === "留给第三镜的草稿", "Persist a newer draft");
  await api("/creation-test-assistant-gate", { open: true, once: true });
  await panel.getByRole("log").getByText("第二镜", { exact: true }).waitFor();
  await panel.getByText("已收到创作要求。", { exact: true }).waitFor();
  assert.equal((await api(path)).activeTurnId, followupId);
  const stopping = page.waitForRequest((req) => req.url().includes("/stop?") && req.method() === "POST");
  await panel.getByRole("button", { name: "停止回复", exact: true }).click();
  assert.ok((await stopping).url().includes("/turns/" + followupId + "/stop?"));
  await panel.getByText("已停止回复", { exact: true }).waitFor();
  assert.equal(await editorText(), "留给第三镜的草稿");
  const afterStop = await api(path);
  assert.equal(afterStop.draft, "留给第三镜的草稿");
  assert.deepEqual(afterStop.messages.map((message) => message.status), ["complete", "complete", "complete", "stopped"]);

  await create.click();
  await until(editorText, (text) => text === "", "Open a chat for the cleanup failure");
  await editor.fill("测试停止后的进程清理");
  await send.click();
  await panel.getByText("已收到创作要求。", { exact: true }).waitFor();
  await panel.getByRole("button", { name: "停止回复", exact: true }).click();
  const warning = panel.getByText(/无法确认 Agent CLI 进程树已退出/);
  await warning.waitFor();
  const interrupted = await api(path);
  assert.equal(interrupted.messages.at(-1).errorCode, "agent_cli_cleanup_failed");
  assert.equal(interrupted.messages.at(-1).status, "interrupted");
  await page.reload();
  await page.getByText("已保存到本机", { exact: true }).waitFor();
  await show();
  await warning.waitFor();
  await panel.getByText("已收到创作要求。", { exact: true }).waitFor();
  await page.getByRole("button", { name: "EN", exact: true }).click();
  await page.getByText(/The Agent CLI process tree may still be running/).waitFor();
  await page.getByRole("button", { name: "中文", exact: true }).click();
  await warning.waitFor();
  await api("/creation-test-assistant-gate", { open: true });
  await editor.fill("继续整理下一镜");
  await send.click();
  await panel.getByText("已收到创作要求。这是隔离测试回复。", { exact: true }).waitFor();
  const resumed = await until(() => api(path),
    (chat) => !chat.activeTurnId && chat.messages.at(-1)?.status === "complete", "Complete another turn after cleanup failure");
  assert.equal(resumed.conversationId, interrupted.conversationId);

  // A peer host owns this stream. Local attachment is unavailable until the saved reply catches up.
  const peer = structuredClone(resumed);
  delete peer.activeTurnId;
  Object.assign(peer.messages.at(-1), { status: "streaming", text: "" });
  const peerSnapshot = (route) => route.fulfill({ json: peer });
  await page.route("**/api" + path, peerSnapshot);
  await page.reload();
  await show();
  await panel.locator('.cw-chat-progress[role="status"]').last().waitFor();
  await editor.fill("跨窗口草稿");
  assert.equal(await send.isDisabled(), true);
  await page.unroute("**/api" + path, peerSnapshot);
  await panel.getByText("已收到创作要求。这是隔离测试回复。", { exact: true }).waitFor();
  await expectComposer("跨窗口草稿");
  assert.equal(await send.isEnabled(), true);
  await editor.fill("");

  // Hold the draft PUT and split the real execution stream just before its stale end snapshot.
  await create.click();
  await waitForConversation((value) => !value.messages.length, "Open a chat for partial execution");
  await expectComposer("");
  await mode.click();
  await panel.locator('[data-assistant-mode-option="ask"]').click();
  await editor.fill("分步验收");
  await send.click();
  await confirmPlan.waitFor();
  await page.evaluate(() => {
    const original = window.fetch;
    window.fetch = async function(url, options) {
      const response = await original.call(this, url, options);
      if (!String(url).endsWith("/confirm-plan")) return response;
      window.fetch = original;
      const frames = (await response.text()).trim().split("\n\n");
      const end = frames.pop();
      const encoder = new TextEncoder();
      return new Response(new ReadableStream({
        start(controller) {
          controller.enqueue(encoder.encode(frames.join("\n\n") + "\n\n"));
          window.releasePlanEnd = () => {
            controller.enqueue(encoder.encode(end + "\n\n"));
            controller.close();
          };
        },
      }), { headers: response.headers });
    };
  });
  const pickBeforeDispatch = async (dispatch) => {
    const oldModel = (await api(path)).modelSelections.image;
    const blocked = page.waitForRequest((request) => draftPattern.test(request.url()) &&
      request.postDataJSON().modelSelections.image !== oldModel);
    const release = Promise.withResolvers();
    const holdModel = async (route) => {
      if (route.request().postDataJSON().modelSelections.image !== oldModel) await release.promise;
      await route.continue();
    };
    await page.route(draftPattern, holdModel);
    await panel.locator(".model-picker .chat-picker-trigger").click();
    await panel.locator('.model-picker [role="option"][aria-selected="false"]').first().click();
    try {
      const selected = (await blocked).postDataJSON().modelSelections.image;
      await dispatch();
      return selected;
    } finally {
      release.resolve();
      await page.unroute(draftPattern, holdModel);
    }
  };
  const executionModel = await pickBeforeDispatch(() => confirmPlan.click());
  const durationOption = panel.locator('[data-question-option="8"]');
  await durationOption.waitFor();
  await durationOption.click();
  await panel.locator('[data-decision-status="answer_saved"]').waitFor();
  const partial = await api(path);
  assert.ok(partial.messages.at(-1).text.includes(executionModel));
  const partialTask = partial.tasks[0];
  const continuation = partial.decisions[0].continuationId;
  const continuations = [];
  page.on("request", (request) => {
    if (request.url().endsWith("/continuations/" + continuation)) continuations.push(request);
  });
  const resumeModel = await pickBeforeDispatch(() => page.evaluate(() => window.releasePlanEnd()));
  await panel.locator('[data-decision-status="resume_failed"]').waitFor();
  assert.equal(continuations.length, 1);
  assert.equal(await durationOption.count(), 0);
  assert.ok((await api(path)).messages.at(-1).text.includes(resumeModel));
  const statuses = page.locator(".cw-plan-confirmation-steps .cw-plan-step-status");
  assert.deepEqual(await statuses.allTextContents(), ["已完成", "待执行"]);
  await switchLanguage("en-US");
  assert.deepEqual(await statuses.allTextContents(), ["Completed", "Pending"]);
  await switchLanguage("zh-CN");
  const adjust = panel.locator("[data-adjust-plan-button]");
  await adjust.click();
  const revisionForm = panel.locator(".cw-plan-editor");
  const saveRevision = revisionForm.getByRole("button", { name: "保存新版计划" });
  assert.equal(await saveRevision.isDisabled(), true);
  await revisionForm.locator("select").selectOption("keep");
  await revisionForm.locator("textarea").last().fill("检查 8 秒结尾");
  const revisionRequest = page.waitForRequest(/\/adjust-plan$/);
  await saveRevision.click();
  await confirmPlan.waitFor();
  const adjustment = (await revisionRequest).postDataJSON();
  assert.equal(adjustment.expectedTurnId, continuation);
  assert.deepEqual(adjustment.retainStepIds, [partialTask.plan.steps[0].id]);
  await page.reload();
  await show();
  await confirmPlan.waitFor();
  const kept = await api(path);
  assert.equal(kept.decisions[0].status, "completed");
  assert.equal(kept.tasks[0].stage, "waiting_confirmation");
  assert.equal(kept.tasks[0].confirmedPlanRevision, null);
  assert.equal(kept.tasks[0].plan.steps[0].operationId, partialTask.plan.steps[0].operationId);
  assert.equal(kept.tasks[0].plan.steps[1].content, "检查 8 秒结尾");
  assert.equal(kept.tasks[0].plan.steps[1].kind, "inspection");
  await adjust.click();
  await revisionForm.locator("select").selectOption("redo");
  await saveRevision.click();
  await confirmPlan.waitFor();
  const redo = (await api(path)).tasks[0];
  assert.equal(redo.stage, "waiting_confirmation");
  assert.equal(redo.plan.steps[0].status, "pending");
  assert.equal(redo.plan.steps[0].operationId, undefined);
  assert.deepEqual(redo.acceptedReceipts, partialTask.acceptedReceipts);

  assert.deepEqual(errors, []);
  console.log(
    "Assistant sessions: create, switch, rename, delete, reopen, drafts, attachments, model context, streaming guard, retry, undo isolation, narrow layout and screenplay review and Ask/Plan passed.",
  );
} finally {
  await api("/creation-test-assistant-gate", { open: true });
  await browser.close();
}
