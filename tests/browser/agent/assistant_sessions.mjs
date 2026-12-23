import test from "node:test";
import assert from "node:assert/strict";
import { launchBrowser } from "../engine.mjs";

test("assistant_sessions", async () => {
  /** Real UI, session APIs and disk persistence; only model replies are fixtures.
   * Start creation_server.py with --assistant-fixture before running this check.
   */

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
    const context = await browser.newContext({
      locale: "zh-CN",
      viewport: { width: 1440, height: 1000 },
    });
    const page = await context.newPage();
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
    headers["X-OpenDirector-Client-Partition"] = await page.evaluate(() =>
      localStorage.getItem("opendirector.clientPartition.v1") ?? "");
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
    let uploadGate = Promise.withResolvers();
    const holdUpload = async (route) => {
      const request = route.request();
      uploadRequests.push({ method: request.method(), url: request.url() });
      if (request.method() === "PUT") await uploadGate.promise;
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
      uploadGate.resolve();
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
    await api("/creation-test-assistant-gate", { open: true });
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
    const openLivePreview = async () => {
      const tab = await context.newPage();
      await tab.goto(`${base}/projects/${projectId}`);
      await tab.locator('[data-edit-mode="preview"]').waitFor();
      await tab.getByTestId("workspace-mode-agent").click();
      return tab;
    };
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
      await page.locator("#settings-dialog").getByRole("button", {
        name: current === "zh-CN" ? "通用" : "General", exact: true,
      }).click();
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
    const assistant = page.locator("#canvas-assistant");
    const rejectAnswer = async (status, json) => {
      await page.route(answersPattern, route => route.fulfill({ status, json }), { times: 1 });
      const response = page.waitForResponse(answersPattern);
      await send.click();
      assert.equal((await response).status(), status);
      await until(() => editor.isEditable(), Boolean, "Resume editing after an answer rejection");
      await expectComposer(customAnswer);
    };
    await rejectAnswer(503, { detail: "Try again" });
    for (const [code, english, chinese] of [
      ["decision_answer_conflict", /different answer/, /不同答案/],
      ["decision_version_invalidated", /no longer valid/, /已失效/],
    ]) {
      await rejectAnswer(409, { code });
      await assistant.getByRole("alert").getByText(chinese).waitFor();
      await switchLanguage("en-US");
      await assistant.getByRole("alert").getByText(english).waitFor();
      await switchLanguage("zh-CN");
      await assistant.getByRole("alert").getByText(chinese).waitFor();
      await expectComposer(customAnswer);
    }
    const intercepted = Promise.withResolvers();
    await page.route(answersPattern, (route) => intercepted.resolve(route), { times: 1 });
    await send.click();
    const answerRoute = await intercepted.promise;
    assert.equal(await editor.isEditable(), false);
    await create.click();
    await waitForConversation((value) => value.conversationId !== deciding.conversationId,
      "Leave while the answer has not reached the server");
    await editor.fill("独立草稿");
    await savedDraft("独立草稿");
    await history.click();
    await answeringSession.click();
    await answerPanel.waitFor();
    await expectComposer(customAnswer);
    assert.equal(await editor.isEditable(), false);
    await page.keyboard.type("extra");
    await expectComposer(customAnswer);
    const answeringPreview = await openLivePreview();
    const previewStatus = status => answeringPreview.locator(
      `[data-question-summary-card="${question.requestId}"][data-decision-status="${status}"]`);
    await previewStatus("waiting_input").waitFor();
    const beforeAnswer = await api(path);
    const response = await answerRoute.fetch();
    const answerReceipt = await response.json();
    assert.equal(answerReceipt.status, "answer_saved");
    await previewStatus("answer_saved").waitFor();
    await answeringPreview.close();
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
    const activating = Promise.withResolvers();
    const pollPath = conversation => "**" + path + "/conversations/" + conversation.conversationId;
    await page.route(pollPath(deciding) + "/activate", route => activating.resolve(route), { times: 1 });
    await history.click();
    await answeringSession.click();
    const activation = await activating.promise;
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
    await page.route(pollPath(deciding), route => route.fulfill({ status: 503 }), { times: 1 });
    const refresh = page.waitForResponse(pollPath(deciding));
    await activation.fulfill({ response: await activation.fetch(), json: beforeAnswer });
    assert.equal((await refresh).status(), 503);
    await expectComposer(normalDraft);
    await card.locator(".cw-question-continue-button").waitFor();
    assert.equal((await api(path)).conversationId, deciding.conversationId);
    await verifyPreview(`[data-question-summary-card="${question.requestId}"][data-decision-status="answer_saved"]`);
    for (const layoutMode of ["canvas", "agent"]) {
      await selectWorkspaceMode(layoutMode);
      assert.equal(await card.locator(".cw-question-continue-button").isEnabled(), true);
      await expectComposer(normalDraft);
    }
    await card.locator(".cw-question-continue-button").click();
    const confirmPlan = panel.locator("[data-confirm-plan-button]");
    await confirmPlan.waitFor();
    const inventory = Promise.withResolvers();
    await page.route(/\/assistant\/runtimes(?:\?.*)?$/, async (route) => {
      await inventory.promise;
      await route.fallback();
    }, { times: 1 });
    await page.reload();
    await show();
    await confirmPlan.waitFor();
    await mode.click();
    const askOption = panel.locator('[data-assistant-mode-option="ask"]');
    assert.equal(await askOption.isDisabled(), true);
    inventory.resolve();
    await until(() => askOption.isEnabled(), Boolean, "Enable Ask after discovery");
    await page.keyboard.press("Escape");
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

    const holdPlanEnd = () => page.evaluate(() => {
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
    const taskState = (state) => state.tasks?.find((task) => task.taskId === question.taskId);
    const stale = taskState(await api(path));
    await page.route(/\/confirm-plan$/, async (route) => {
      const revised = await route.fetch({
        url: route.request().url().replace(/confirm-plan$/, "adjust-plan"),
        postData: { planRevision: stale.planRevision },
      });
      assert.equal(revised.status(), 200);
      await route.continue();
    }, { times: 1 });
    const staleResponse = page.waitForResponse(/\/confirm-plan$/);
    await confirmPlan.click();
    assert.equal((await staleResponse).status(), 409);
    await panel.locator(`[data-plan-revision="${stale.planRevision + 1}"] [data-confirm-plan-button]`).waitFor();
    await switchLanguage("en-US");
    await assistant.getByRole("alert").getByText(/The plan changed/).waitFor();
    await switchLanguage("zh-CN");
    await assistant.getByRole("alert").getByText(/计划已更新/).waitFor();
    await expectComposer(normalDraft);
    assert.deepEqual(taskState(await api(path)).acceptedReceipts, []);
    await confirmPlan.click();
    const reviseFailed = panel.locator(".cw-plan-confirmation-card.is-execution_failed [data-adjust-plan-button]");
    await reviseFailed.click();
    const revisionForm = panel.locator(".cw-plan-editor");
    const saveRevision = revisionForm.getByRole("button", { name: "保存新版计划" });
    await revisionForm.getByRole("button", { name: "取消", exact: true }).click();
    assert.equal(taskState(await api(path)).planRevision, stale.planRevision + 1);
    await reviseFailed.click();
    await revisionForm.locator("textarea").last().fill("核对片尾字幕，保留两秒黑场");
    await saveRevision.click();
    await confirmPlan.waitFor();
    const editedPlan = taskState(await api(path));
    assert.equal(editedPlan.planRevision, stale.planRevision + 2);
    assert.equal(editedPlan.plan.steps.at(-1).content, "核对片尾字幕，保留两秒黑场");
    assert.equal(editedPlan.confirmedPlanRevision, null);
    await expectComposer(normalDraft);
    assert.equal(await mode.getAttribute("data-mode"), "ask");

    await api("/creation-test-assistant-gate", { open: false });
    try {
      await editor.fill("请改版计划");
      await send.click();
      await waitForConversation((state) => state.activeTurnId && taskState(state)?.stage === "planning",
        "Wait for the refinement to start");
      await panel.getByRole("button", { name: "停止回复", exact: true }).click();
      await waitForConversation((state) => !state.activeTurnId && taskState(state)?.stage === "interrupted",
        "Stop refinement without confirming the earlier plan");
    } finally {
      await api("/creation-test-assistant-gate", { open: true });
    }
    await page.reload();
    await show();
    await panel.locator('[data-assistant-mode-toggle][data-mode="ask"]').waitFor();
    const refinement = page.waitForRequest((request) =>
      request.method() === "POST" && request.url().endsWith("/assistant/turns"));
    await editor.fill("请改版计划");
    await send.click();
    assert.equal((await refinement).postDataJSON().mode, "ask");
    const refinedPlan = await waitForConversation((state) =>
      !state.activeTurnId && taskState(state)?.plan?.summary === "已保留自定义结尾并改版计划。", "Save the next plan in the original task");
    assert.equal(taskState(refinedPlan).taskId, editedPlan.taskId);
    assert.equal(taskState(refinedPlan).planRevision, editedPlan.planRevision + 1);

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
    for (const control of [...await panel.locator(".cw-assistant-header button").all(), mode, send]) {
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

    await create.click();
    await waitForConversation((value) => !value.messages.length, "Open a chat for partial execution");
    await expectComposer("");
    await mode.click();
    await panel.locator('[data-assistant-mode-option="ask"]').click();
    await editor.fill("分步验收");
    await send.click();
    await confirmPlan.waitFor();
    assert.equal(await panel.getByText("本次回复未生成内容。", { exact: true }).count(), 0);
    await holdPlanEnd();
    const draftPattern = /\/assistant\/draft$/;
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
    const savedAnswer = await api(path);
    assert.ok(savedAnswer.messages.at(-1).text.includes(resumeModel));
    assert.equal(savedAnswer.tasks[0].stage, "answer_saved");
    const statuses = page.locator(".cw-plan-confirmation-steps .cw-plan-step-status");
    assert.deepEqual(await statuses.allTextContents(), ["已完成", "待执行"]);
    await switchLanguage("en-US");
    assert.deepEqual(await statuses.allTextContents(), ["Completed", "Pending"]);
    await switchLanguage("zh-CN");
    const adjust = panel.locator("[data-adjust-plan-button]");
    await adjust.click();
    assert.equal(await saveRevision.isDisabled(), true);
    const resultChoice = revisionForm.locator("select");
    const lastStep = revisionForm.locator("textarea").last();
    await resultChoice.selectOption("redo");
    await lastStep.fill("检查 8 秒结尾");
    await page.route(/\/adjust-plan$/, (route) => route.fulfill({
      status: 503, json: { detail: "Try again" },
    }), { times: 1 });
    const failedRevision = page.waitForResponse(/\/adjust-plan$/);
    await saveRevision.click();
    assert.equal((await failedRevision).status(), 503);
    await until(() => saveRevision.isEnabled(), Boolean, "Resume editing after a revision rejection");
    const partialTitle = (await api(path + "/conversations")).items.find(item => item.id === partial.conversationId).title;
    const returnToRevision = async (draft) => {
      await create.click();
      await waitForConversation(state => state.conversationId !== partial.conversationId, "Switch during revision");
      if (draft) {
        await editor.fill(draft);
        await savedDraft(draft);
      }
      await history.click();
      await picker.getByTitle(partialTitle, { exact: true }).click();
      await revisionForm.waitFor();
    };
    await resultChoice.selectOption("keep");
    await returnToRevision();
    const restoredChoice = await resultChoice.inputValue();
    assert.equal(await lastStep.inputValue(), "检查 8 秒结尾");
    await lastStep.fill("检查 8 秒结尾的署名");
    const peerWindow = await context.newPage();
    try {
      const takeOver = (tab) => tab.getByRole("button", { name: "在此编辑" }).click();
      await peerWindow.goto(`${base}/projects/${projectId}`);
      await takeOver(peerWindow);
      await page.locator('[data-edit-mode="preview"]').waitFor();
      assert.equal(await panel.locator(".cw-plan-editor, [data-confirm-plan-button], [data-adjust-plan-button]").count(), 0);
      await takeOver(page);
      await page.locator('[data-edit-mode="edit"]').waitFor();
      await revisionForm.waitFor();
    } finally {
      await peerWindow.close();
    }
    assert.deepEqual([restoredChoice, await resultChoice.inputValue(), await lastStep.inputValue()],
      ["keep", "keep", "检查 8 秒结尾的署名"]);
    assert.equal((await api(path)).tasks[0].planRevision, partialTask.planRevision);
    const revisionRequest = Promise.withResolvers();
    await page.route(/\/adjust-plan$/, (route) => revisionRequest.resolve(route), { times: 1 });
    await saveRevision.click();
    const revisionRoute = await revisionRequest.promise;
    await returnToRevision("独立的会话草稿");
    assert.equal(await lastStep.inputValue(), "检查 8 秒结尾的署名");
    assert.equal(await resultChoice.inputValue(), "keep");
    assert.equal(await lastStep.isEditable(), false);
    assert.equal(await saveRevision.isDisabled(), true);
    const adjustment = revisionRoute.request().postDataJSON();
    const committedRevision = await revisionRoute.fetch();
    assert.equal(committedRevision.status(), 200);
    await revisionRoute.fulfill({ status: 503, json: { detail: "Lost response" } });
    await confirmPlan.waitFor();
    const unsaved = panel.getByRole("textbox", { name: /未保存的修改/ });
    assert.equal(await unsaved.count(), 0);
    assert.equal(await panel.locator("[data-plan-revision]").getAttribute("data-plan-revision"),
      String(partialTask.planRevision + 1));
    assert.equal(adjustment.expectedTurnId, continuation);
    assert.deepEqual(adjustment.retainStepIds, [partialTask.plan.steps[0].id]);
    await adjust.click();
    await lastStep.fill("检查十二秒结尾的署名");
    await returnToRevision();
    assert.equal(await lastStep.inputValue(), "检查十二秒结尾的署名");
    assert.equal(await unsaved.count(), 0);
    await revisionForm.getByRole("button", { name: "取消", exact: true }).click();
    await page.reload();
    await show();
    await confirmPlan.waitFor();
    const kept = await api(path);
    assert.equal(kept.decisions[0].status, "completed");
    assert.equal(kept.tasks[0].stage, "waiting_confirmation");
    assert.equal(kept.tasks[0].confirmedPlanRevision, null);
    assert.equal(kept.tasks[0].plan.steps[0].operationId, partialTask.plan.steps[0].operationId);
    assert.equal(kept.tasks[0].plan.steps[1].content, "检查 8 秒结尾的署名");
    assert.equal(kept.tasks[0].plan.steps[1].kind, "inspection");
    const checkJobRefresh = async (snapshot, outcome = "completed", newer, changeInputs = false) => {
      const withJob = structuredClone(snapshot);
      const retained = withJob.tasks[0];
      Object.assign(retained.acceptedReceipts[0], { status: "accepted", jobIds: [crypto.randomUUID()] });
      retained.plan.steps[0].status = "in_progress";
      const showJob = route => route.fulfill({ json: withJob });
      await page.route("**" + path, showJob);
      await page.route(pollPath(snapshot), showJob);
      await page.reload();
      await show();
      await statuses.filter({ hasText: "执行中" }).waitFor();
      await page.unroute("**" + path, showJob);
      const stopped = retained.stage === "status_unknown";
      if (stopped) {
        assert.equal(await adjust.count(), 0);
      } else {
        await adjust.click();
        await revisionForm.locator("select").selectOption("keep");
        await revisionForm.locator("textarea").last().fill("保留编辑中的文字");
      }
      retained.plan.steps[0].status = outcome;
      if (newer) Object.assign(withJob, newer);
      if (changeInputs) {
        Object.assign(retained, {
          stage: "planning", latestTurnId: crypto.randomUUID(), referencedAssetIds: [reference.assetId],
          previousPlanInputs: [],
        });
        Object.assign(retained.plan.steps[1], { status: "completed", operationId: crypto.randomUUID() });
      }
      await statuses.first().filter({ hasText: outcome === "failed" ? "失败" : "已完成" }).waitFor();
      await page.unroute(pollPath(snapshot), showJob);
      if (stopped) return adjust.waitFor();
      if (newer) {
        assert.match(await unsaved.inputValue(), /保留编辑中的文字/);
        assert.equal(await panel.locator(".cw-question-continue-button").count(), 0);
        return confirmPlan.waitFor();
      }
      assert.equal(await lastStep.inputValue(), "保留编辑中的文字");
      assert.equal(await resultChoice.first().inputValue(), changeInputs ? "" : "keep");
      assert.equal(await saveRevision.isDisabled(), changeInputs || outcome === "failed");
      if (changeInputs) {
        await lastStep.fill(retained.plan.steps[1].content);
        const keepOptions = revisionForm.locator('option[value="keep"]');
        assert.deepEqual(await keepOptions.evaluateAll(options => options.map(option => option.disabled)), [false, true]);
        await resultChoice.first().selectOption("keep");
        await resultChoice.last().selectOption("redo");
        assert.equal(await saveRevision.isEnabled(), true);
      }
    };
    await checkJobRefresh(kept);
    await checkJobRefresh(kept, "completed", undefined, true);
    await checkJobRefresh(kept, "failed");
    await checkJobRefresh(savedAnswer);
    await checkJobRefresh(savedAnswer, "completed", kept);
    await page.reload();
    await show();
    await adjust.click();
    const inspection = revisionForm.locator("textarea").last();
    await revisionForm.locator("select").selectOption("keep");
    await inspection.fill("检查片尾字幕");
    const loseSaveResponse = async (status) => {
      await page.route(/\/adjust-plan$/, async route => {
        assert.equal((await route.fetch()).status(), status);
        await route.abort("internetdisconnected");
      }, { times: 1 });
      await saveRevision.click();
    };
    await page.route(pollPath(kept), route => route.abort("internetdisconnected"), { times: 1 });
    await loseSaveResponse(200);
    await resultChoice.selectOption("redo");
    await loseSaveResponse(409);
    await panel.locator(".cw-plan-conflict").getByText(/重新执行/).waitFor();
    await panel.getByRole("button", { name: "丢弃未保存的修改" }).click();
    await adjust.click();
    await resultChoice.selectOption("keep");
    await page.route(pollPath(kept), route => route.abort("internetdisconnected"), { times: 1 });
    await loseSaveResponse(200);
    await inspection.fill("检查片尾字幕，淡出三秒");
    await loseSaveResponse(409);
    assert.match(await unsaved.inputValue(), /检查片尾字幕，淡出三秒/);
    await switchLanguage("en-US");
    await assistant.getByRole("textbox", { name: /Unsaved changes/ }).waitFor();
    await assistant.getByRole("alert").getByText(/Cannot reach the local service/).waitFor();
    await switchLanguage("zh-CN");
    await assistant.getByRole("alert").getByText(/无法连接本地服务/).waitFor();
    await adjust.click();
    assert.equal(await inspection.inputValue(), "检查片尾字幕");
    assert.equal(await saveRevision.isDisabled(), true);
    await inspection.fill((await unsaved.inputValue()).split("\n").at(-1));
    await revisionForm.locator("select").selectOption("redo");
    await saveRevision.click();
    await confirmPlan.waitFor();
    const redo = (await api(path)).tasks[0];
    assert.match(await unsaved.inputValue(), /检查片尾字幕，淡出三秒/);
    await panel.locator(".cw-plan-conflict").getByText(/保留原结果/).waitFor();
    await panel.getByRole("button", { name: "丢弃未保存的修改" }).click();
    assert.equal(await unsaved.count(), 0);
    assert.equal(redo.plan.steps[1].content, "检查片尾字幕，淡出三秒");
    assert.equal(redo.stage, "waiting_confirmation");
    assert.equal(redo.plan.steps[0].status, "pending");
    assert.equal(redo.plan.steps[0].operationId, undefined);
    assert.deepEqual(redo.acceptedReceipts, partialTask.acceptedReceipts);
    await create.click();
    await waitForConversation((state) => !state.messages.length, "Open a chat for interrupted continuation");
    await mode.click();
    await panel.locator('[data-assistant-mode-option="ask"]').click();
    await editor.fill("分步验收");
    await send.click();
    await confirmPlan.waitFor();
    const uploadWhileDisabled = async (button, name) => {
      await until(() => button.isEnabled(), Boolean, "Enable the pending action before uploading");
      uploadGate = Promise.withResolvers();
      await page.route(uploadPath, holdUpload, { times: 1 });
      const uploading = page.waitForRequest(uploadPath);
      try {
        await panel.getByLabel("选择对话参考文件", { exact: true }).setInputFiles({
          name, mimeType: "text/plain", buffer: Buffer.from(name),
        });
        await uploading;
        assert.ok(await button.isDisabled());
      } finally {
        uploadGate.resolve();
      }
    };
    await uploadWhileDisabled(confirmPlan, "plan.txt");
    await confirmPlan.click();
    await durationOption.waitFor();
    await api("/creation-test-assistant-gate", { open: false });
    try {
      await durationOption.click();
      await panel.getByText(/^续跑模型 /).waitFor();
      await panel.getByRole("button", { name: "停止回复", exact: true }).click();
      await waitForConversation((state) => !state.activeTurnId && state.tasks[0]?.stage === "status_unknown",
        "Stop the dispatched continuation before it saves a new plan");
    } finally {
      await api("/creation-test-assistant-gate", { open: true });
    }
    await page.reload();
    await show();
    await panel.locator('[data-decision-status="status_unknown"]').waitFor();
    assert.equal(await panel.getByText("本次回复未生成内容。", { exact: true }).count(), 0);
    const stoppedAnswer = await api(path);
    const interruptedPlan = stoppedAnswer.tasks[0];
    assert.equal(interruptedPlan.acceptedReceipts.length, 1);
    assert.equal(interruptedPlan.acceptedReceipts[0].status, "applied");
    assert.equal(interruptedPlan.acceptedReceipts[0].commandId, interruptedPlan.plan.steps[0].operationId);
    assert.deepEqual(await statuses.allTextContents(), ["已完成", "待执行"]);
    assert.equal(await confirmPlan.count(), 0);
    assert.equal(await panel.locator(".cw-question-continue-button").count(), 0);
    await verifyPreview(`[data-plan-confirmation-card="${interruptedPlan.taskId}"]`);
    await checkJobRefresh(stoppedAnswer);
    const idlePreview = await openLivePreview();
    const previewPlan = task => idlePreview.locator(
      `[data-plan-confirmation-card="${task.taskId}"][data-plan-revision="${task.planRevision}"]`);
    await previewPlan(interruptedPlan).waitFor();
    await idlePreview.route(pollPath(stoppedAnswer), route => route.fulfill({ status: 503 }), { times: 1 });
    await adjust.click();
    await revisionForm.locator("select").selectOption("keep");
    await loseSaveResponse(200);
    await previewPlan({ ...interruptedPlan, planRevision: interruptedPlan.planRevision + 1 }).waitFor();
    await confirmPlan.waitFor();
    assert.equal(await mode.getAttribute("data-mode"), "ask");
    assert.equal(await unsaved.count(), 0);
    await page.route("**/assistant/turns", route => route.fulfill({ status: 503 }), { times: 1 });
    const nextTurn = page.waitForResponse("**/assistant/turns");
    await editor.fill("先修改片尾要求");
    await send.click();
    assert.equal((await nextTurn).request().postDataJSON().mode, "ask");
    await page.reload();
    await show();
    await confirmPlan.waitFor();
    const recoveredPlan = (await api(path)).tasks[0];
    assert.equal(recoveredPlan.stage, "waiting_confirmation");
    assert.equal(recoveredPlan.planRevision, interruptedPlan.planRevision + 1);
    assert.equal(recoveredPlan.plan.steps[0].operationId, interruptedPlan.plan.steps[0].operationId);
    assert.deepEqual(recoveredPlan.acceptedReceipts, interruptedPlan.acceptedReceipts);
    let previewReads = 0;
    idlePreview.on("request", request => {
      if (request.url().endsWith("/assistant/conversations/" + stoppedAnswer.conversationId)) previewReads++;
    });

    await selectWorkspaceMode("agent");
    await create.click();
    await waitForConversation((state) => !state.messages.length, "Open a chat for independent questions");
    await mode.click();
    await askOption.click();
    await editor.fill("询问短片时长");
    await send.click();
    await durationOption.waitFor();
    const earlierDraft = "先保留第一份草稿";
    await editor.fill(earlierDraft);
    const collapse = panel.locator("[data-question-defer-button]");
    await collapse.click();
    await mode.click();
    await panel.locator('[data-assistant-mode-option="auto"]').click();
    await editor.fill("自动询问时长");
    await send.click();
    await durationOption.waitFor();
    const pendingQuestions = await waitForConversation((state) => !state.activeTurnId &&
      state.decisions?.filter((item) => item.status === "waiting_input").length === 2, "Keep both questions pending");
    const [earlier, later] = pendingQuestions.decisions;
    assert.equal(previewReads, 0, "Runs in another chat must not refresh the idle preview");
    await idlePreview.close();
    assert.notEqual(earlier.taskId, later.taskId);
    const reopen = async (item, draft) => {
      await panel.locator(`button[data-question-summary-card="${item.requestId}"]`).click();
      await panel.locator(`[data-question-answer-panel="${item.requestId}"]`).waitFor();
      await expectComposer(draft);
    };
    await editor.fill(customAnswer);
    await collapse.click();
    await reopen(earlier, earlierDraft);
    await reopen(later, customAnswer);
    await page.reload();
    await show();
    await collapse.click();
    await reopen(earlier, earlierDraft);
    await reopen(later, customAnswer);
    const livePreview = await openLivePreview();
    const previewChat = livePreview.locator("#canvas-assistant");
    const previewQuestion = `[data-question-summary-card="${later.requestId}"]`;
    await previewChat.locator(`${previewQuestion}[data-decision-status="waiting_input"]`).waitFor();
    const answerRequest = page.waitForRequest(answersPattern);
    await send.click();
    assert.ok((await answerRequest).url().endsWith(`/decisions/${later.requestId}/answers`));
    const laterTask = (state) => state.tasks.find((task) => task.taskId === later.taskId);
    const planned = await waitForConversation((state) => !state.activeTurnId &&
      laterTask(state)?.stage === "waiting_confirmation", "Auto continuation requires confirmation");
    assert.equal(laterTask(planned).mode, "auto");
    assert.deepEqual(laterTask(planned).acceptedReceipts, []);
    await previewChat.locator(`${previewQuestion}[data-decision-status="completed"]`).waitFor();
    const updatedCard = panel.locator(`[data-plan-confirmation-card="${later.taskId}"]`);
    await page.reload();
    await show();
    assert.equal(await updatedCard.count(), 0);
    await collapse.click();
    if (await mode.getAttribute("data-mode") !== "ask") {
      await mode.click();
      await askOption.click();
    }
    await editor.fill("请改版计划");
    await send.click();
    await confirmPlan.waitFor();
    const revisedAsk = laterTask(await api(path));
    assert.equal(revisedAsk.mode, "ask");
    assert.equal(revisedAsk.planRevision, laterTask(planned).planRevision + 1);
    assert.deepEqual(revisedAsk.acceptedReceipts, []);
    await previewChat.locator(`[data-plan-confirmation-card="${later.taskId}"][data-plan-revision="${revisedAsk.planRevision}"]`).waitFor();
    assert.equal(await previewChat.locator("[data-confirm-plan-button], [data-adjust-plan-button]").count(), 0);
    await confirmPlan.click();
    const finished = await waitForConversation((state) => !state.activeTurnId &&
      laterTask(state)?.stage === "completed", "Execute only the explicitly revised Ask plan");
    assert.equal(finished.decisions.find((item) => item.requestId === earlier.requestId).status, "waiting_input");
    assert.equal(laterTask(finished).acceptedReceipts.length, 1);
    const execution = finished.messages.at(-1);
    assert.equal(execution.segmentKind, "execution");
    const written = (await api(projectPath)).assets.find((asset) => asset.provenance.agentRunId === execution.turnId);
    assert.equal(written.name, "ending.md");
    await previewChat.locator(`.cw-chat-result[data-asset-id="${written.id}"]`).waitFor();
    await livePreview.close();
    const resultCard = panel.locator(`.cw-chat-result[data-asset-id="${written.id}"]`);
    const verifyExecutionResult = async () => {
      await resultCard.locator(".cw-chat-result-preview").waitFor();
      assert.equal(await resultCard.count(), 1);
      assert.equal(await panel.locator("article").filter({ hasText: "已写入结尾。" }).locator(".cw-chat-result").count(), 1);
    };
    await verifyExecutionResult();
    await page.reload();
    await show();
    await verifyExecutionResult();
    await expectComposer(earlierDraft);
    const reuse = resultCard.getByRole("button", { name: "继续引用" });
    assert.equal(await reuse.isDisabled(), true);
    await panel.locator("[data-chat-project-assets]").click();
    const assetReference = page.locator(`[data-reference-asset="${written.id}"]`);
    await assetReference.waitFor();
    assert.equal(await assetReference.isDisabled(), true);
    await page.keyboard.press("Escape");
    await assetReference.waitFor({ state: "hidden" });
    await collapse.click();
    assert.equal(await reuse.isEnabled(), true);
    await reuse.click();
    await editor.locator("[data-reference]").waitFor();
    await reopen(earlier, earlierDraft);
    await collapse.click();
    await editor.locator("[data-reference]").waitFor();
    await uploadWhileDisabled(panel.locator(`button[data-question-summary-card="${earlier.requestId}"]`), "draft.txt");
    const withUpload = await waitForConversation((state) =>
      state.assets.some((asset) => asset.name === "draft.txt"), "Save the upload to the ordinary draft");
    await reopen(earlier, earlierDraft);
    await collapse.click();
    assert.equal(await editor.locator("[data-reference]").count(), 2);
    assert.deepEqual((await api(path)).assets, withUpload.assets);

    const askWithReference = async (prompt, name) => {
      await create.click();
      await waitForConversation(state => !state.messages.length, "Ask with a removable reference");
      await mode.click();
      await askOption.click();
      await editor.fill(prompt);
      await panel.getByLabel("选择对话参考文件", { exact: true }).setInputFiles({
        name, mimeType: "text/plain", buffer: Buffer.from(name),
      });
      await editor.locator("[data-reference]").waitFor();
      await send.click();
    };
    const deleteReference = async name => {
      await page.getByRole("button", { name: "资产列表", exact: true }).click();
      const listing = page.getByRole("dialog", { name: "资产列表" });
      await listing.getByRole("checkbox", { name }).check();
      await listing.getByRole("button", { name: /删除所选/ }).click();
      await listing.getByRole("button", { name: "确认永久删除" }).click();
      await listing.getByRole("button", { name: "关闭资产列表" }).click();
    };
    await askWithReference("多选时长", "duration.txt");
    await durationOption.click();
    const pendingDuration = await waitForConversation(state => !state.activeTurnId && state.decisions?.length,
      "Keep the selected duration as a draft");
    const duration = pendingDuration.decisions[0];
    await collapse.click();
    await reopen(duration, "");
    assert.equal(await durationOption.getAttribute("aria-checked"), "true");
    assert.ok(await durationOption.evaluate(option => {
      const list = option.parentElement.getBoundingClientRect();
      const label = option.querySelector(".cw-question-option-label").getBoundingClientRect();
      return label.top >= list.top && label.bottom <= list.bottom;
    }));
    const referencePreview = await openLivePreview();
    const summary = `[data-question-summary-card="${duration.requestId}"]`;
    await referencePreview.locator(`${summary}[data-decision-status="waiting_input"]`).waitFor();
    await selectWorkspaceMode("canvas");
    await page.route(pollPath(pendingDuration), route => route.fulfill({ status: 503 }), { times: 1 });
    await deleteReference("duration.txt");
    for (const view of [page, referencePreview])
      await view.locator(`${summary}[data-decision-status="invalidated"]`).waitFor();
    await referencePreview.close();

    await askWithReference("分步验收", "plan-input.txt");
    await until(() => confirmPlan.isEnabled(), Boolean, "Confirmation available before deleting its input");
    await deleteReference("plan-input.txt");
    await panel.getByText(/计划引用的素材已删除/).waitFor();
    assert.ok(await confirmPlan.isDisabled());
    await switchLanguage("en-US");
    await assistant.getByText(/A referenced asset was deleted/).waitFor();
    await switchLanguage("zh-CN");

    await askWithReference("询问短片时长", "revision-input.txt");
    await durationOption.waitFor();
    await editor.fill(customAnswer);
    await send.click();
    await confirmPlan.click();
    await reviseFailed.click();
    await lastStep.fill("重新检查片尾");
    assert.ok(await saveRevision.isEnabled());
    await deleteReference("revision-input.txt");
    await panel.getByText(/计划引用的素材已删除/).waitFor();
    assert.equal(await lastStep.inputValue(), "重新检查片尾");
    assert.ok(await saveRevision.isDisabled());
    await revisionForm.getByRole("button", { name: "取消", exact: true }).click();
    assert.ok(await reviseFailed.isDisabled());

    const turnRequest = page.waitForRequest("**/assistant/turns");
    await askWithReference("询问短片时长", "rename-input.txt");
    await durationOption.waitFor();
    const input = (await api(projectPath)).assets.find(asset => asset.name === "rename-input.txt");
    const rename = await page.request.post(base + "/api" + projectPath + "/commands", {
      headers: { ...headers, "X-OpenDirector-Session": (await turnRequest).headers()["x-opendirector-session"] },
      data: {
        type: "asset.updateMetadata", projectId, commandId: crypto.randomUUID(),
        payload: { assetId: input.id, name: "new-name.txt" },
        expectedVersions: [{ objectType: "asset", id: input.id, revision: input.revision }],
      },
    });
    assert.equal((await rename.json()).status, "applied");
    await panel.locator('[data-decision-status="invalidated"]').waitFor();

    await create.click();
    await waitForConversation(state => !state.messages.length, "Start ordinary Auto progress");
    await editor.fill("自动分步验收");
    await send.click();
    await durationOption.waitFor();
    assert.equal(await panel.locator("[data-plan-confirmation-card]").count(), 0);
    const progress = (await api(path)).tasks[0];
    assert.equal(progress.mode, "auto");
    assert.equal(progress.planRevision, 1);
    assert.equal(progress.confirmedPlanRevision, null);
    assert.equal(progress.acceptedReceipts.length, 1);
    assert.equal(progress.acceptedReceipts[0].commandId, progress.plan.steps[0].operationId);
    await collapse.click();

    await create.click();
    await waitForConversation(state => !state.messages.length, "Open a new chat to interrupt initial planning");
    await mode.click();
    await askOption.click();
    await api("/creation-test-assistant-gate", { open: false });
    try {
      await editor.fill("请改版计划");
      await send.click();
      await waitForConversation(state => state.activeTurnId && state.tasks?.[0]?.stage === "planning",
        "Wait for the first Ask turn before its first plan");
      await panel.getByRole("button", { name: "停止回复", exact: true }).click();
      await waitForConversation(state => !state.activeTurnId && state.tasks?.[0]?.stage === "interrupted",
        "Stop before the first plan");
    } finally {
      await api("/creation-test-assistant-gate", { open: true });
    }
    await page.reload();
    await show();
    await panel.getByRole("button", { name: "编辑并重发", exact: true }).click();
    const retry = page.waitForRequest("**/assistant/turns");
    await editor.fill("分步验收");
    await send.click();
    assert.equal((await retry).postDataJSON().mode, "ask");
    await confirmPlan.waitFor();
    assert.equal((await api(path)).tasks.at(-1).stage, "waiting_confirmation");

    await create.click();
    await until(editorText, (text) => text === "", "Fresh conversation for failed workspace setup");
    await editor.fill("工作区拒绝测试");
    await send.click();
    const blocked = await until(() => api(path),
      chat => chat.messages.at(-1)?.errorCode === "dsh_workspace_denied" && !chat.activeTurnId,
      "Persist failed setup before a retry");
    const directory = "agent-work/" + projectId + "/" + blocked.messages[0].id + "/work";
    await panel.getByRole("log").getByText(/未启动 DeepSeek Harness/).waitFor();
    await page.getByRole("button", { name: "EN", exact: true }).click();
    const error = page.getByRole("log").getByText(/DeepSeek Harness did not start/);
    await error.waitFor();
    assert.ok((await error.innerText()).includes(directory));
    await page.getByRole("button", { name: "中文", exact: true }).click();
    await page.reload();
    await page.getByText("已保存到本机", { exact: true }).waitFor();
    await show();
    await panel.getByRole("button", { name: "编辑并重发", exact: true }).click();
    await until(editorText, text => text === "工作区拒绝测试", "Recover the original input");
    assert.equal((await api(path)).messages.length, 2);
    await editor.fill("重试同一任务");
    await send.click();
    const retried = await until(() => api(path),
      chat => !chat.activeTurnId && chat.messages.at(-1)?.status === "complete", "Retry after access restored");
    assert.equal(retried.conversationId, blocked.conversationId);
    assert.equal(retried.messages.filter(m => m.text === "重试同一任务").length, 1);

    assert.deepEqual(errors, []);
    console.log(
      "Assistant sessions: create, switch, rename, delete, reopen, drafts, attachments, model context, streaming guard, retry, undo isolation, narrow layout and screenplay review and Ask/Plan passed.",
    );
  } finally {
    await api("/creation-test-assistant-gate", { open: true });
    await browser.close();
  }
});

test("assistant_run_navigation", async () => {
  /** Switching projects while the Agent replies only detaches the view: the run
   * keeps going, the reply resumes on return, and only Stop stops it (#81).
   * Start creation_server.py with --assistant-fixture before running this check.
   */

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
  const create = async (name) => {
    const projectId = crypto.randomUUID();
    await api(`/creation/projects/${projectId}/commands`, {
      type: "project.create",
      projectId,
      commandId: crypto.randomUUID(),
      payload: { name },
    });
    return projectId;
  };
  const tag = crypto.randomUUID().slice(0, 8);
  const nameA = `导航 A ${tag}`,
    nameB = `导航 B ${tag}`,
    nameC = `导航 C ${tag}`;
  const projectA = await create(nameA);
  const projectB = await create(nameB);
  await create(nameC);
  const path = `/creation/projects/${projectA}/assistant`;
  const otherPath = `/creation/projects/${projectB}/assistant`;
  const videoModel = (modelId) =>
    api("/model-configs", {
      kind: "video",
      modelId,
      url: "http://127.0.0.1:12345/v1",
      apiKey: "",
      connectionType: "self_hosted",
      protocol: "vllm_omni",
      authMode: "none",
      capabilityAutoCheck: false,
    });
  const firstVideo = await videoModel(`a-navigation-video-${tag}`);
  const chosenVideo = await videoModel(`z-navigation-video-${tag}`);

  const browser = await launchBrowser();
  try {
    const context = await browser.newContext({
      locale: "zh-CN",
      viewport: { width: 1440, height: 1000 },
    });
    const page = await context.newPage();
    page.setDefaultTimeout(15000);
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    const stops = [];
    page.on("request", (request) => {
      if (/\/assistant\/turns\/[^/]+\/stop$/.test(request.url()))
        stops.push(request.url());
    });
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
      const key = "opendirector.lastUnifiedFilesystemProject";
      if (!localStorage.getItem(key)) localStorage.setItem(key, id);
      localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
      localStorage.setItem("opendirector.locale.v1", "zh-CN");
    }, projectA);
    await page.goto(base);
    await page
      .getByText("已保存到本机", { exact: true })
      .waitFor({ state: "attached" });
    headers["X-OpenDirector-Client-Partition"] = await page.evaluate(() =>
      localStorage.getItem("opendirector.clientPartition.v1") ?? "");
    const panel = page.getByRole("complementary", {
      name: "AI 对话",
      exact: true,
    });
    const editor = panel.getByRole("textbox", { name: "消息内容", exact: true });
    const show = async () => {
      await page.locator('[data-testid="canvas-workspace"][aria-busy="false"]').waitFor();
      const openChat = page.getByRole("button", { name: "与 AI 对话", exact: true, expanded: false });
      if (await openChat.isVisible()) await openChat.click();
      await editor.waitFor();
    };
    const switchTo = async (name) => {
      await page.getByRole("button", { name: "切换项目", exact: true }).click();
      await page.getByRole("menuitemradio", { name, exact: true }).click();
      await page
        .locator('[data-testid="canvas-workspace"][aria-busy="false"] .cw-project-heading')
        .getByText(name, { exact: true })
        .waitFor();
    };
    const videoOption = async (model) => {
      await show();
      await panel
        .getByRole("button", { name: "模型配置：媒体模型", exact: true })
        .click();
      await panel.getByRole("tab", { name: /^视频/ }).click();
      return panel.getByRole("option", { name: model.modelId, exact: true });
    };
    const assertSelectedVideo = async (model) => {
      const option = await videoOption(model);
      await until(
        () => option.getAttribute("aria-selected"),
        (selected) => selected === "true",
        `Expected selected video model ${model.modelId}`,
      );
      await option.press("Escape");
    };
    await show();
    await until(
      () => api(path),
      (value) => !!value.modelSelections.agent,
      "Default model must be saved",
    );

    // Hold the fixture reply after its first sentence.
    await api("/creation-test-assistant-gate", { open: false });
    await editor.fill("海边短片");
    await panel.getByRole("button", { name: "发送消息", exact: true }).click();
    await panel.getByText("已收到创作要求。", { exact: false }).waitFor();
    assert.equal((await api(path)).messages.at(-1).status, "streaming");

    const preview = await context.newPage();
    try {
      const attempts = [];
      preview.on("request", (request) => {
        if (/\/assistant\/turns\/[^/]+\/(events|stop)/.test(request.url())) attempts.push(request.url());
      });
      await preview.route("**" + path, async (route) => {
        const response = await route.fetch();
        const snapshot = await response.json();
        delete snapshot.activeTurnId;
        await route.fulfill({ response, json: snapshot });
      });
      await preview.goto(base);
      await preview.locator('[data-testid="canvas-workspace"][data-edit-mode="preview"][aria-busy="false"]').waitFor();
      await preview.getByTestId("workspace-mode-agent").click();
      await preview.locator(".cw-chat-waiting").waitFor();
      assert.equal(await preview.getByText("回复已中断", { exact: true }).count(), 0);
      assert.equal(await preview.getByRole("button", { name: "停止回复", exact: true }).count(), 0);
      assert.deepEqual(attempts, []);
    } finally {
      await preview.close();
    }

    // Leaving the project does not stop the run.
    await switchTo(nameB);
    await until(
      () =>
        page.evaluate(() =>
          localStorage.getItem("opendirector.lastUnifiedFilesystemProject"),
        ),
      (id) => id && id !== projectA,
      "Project B must open",
    );
    const initialB = await until(
      () => api(otherPath),
      (value) => !!value.modelSelections.video,
      "Project B must first persist its automatic video default",
    );
    assert.notEqual(initialB.modelSelections.video, chosenVideo.id);
    const away = await api(path);
    assert.equal(away.messages.at(-1).status, "streaming", "reply after leaving");
    assert.ok(away.activeTurnId, "the run continues while away");

    // Returning re-attaches: the reply is still running, not stopped.
    await switchTo(nameA);
    await show();
    await panel.getByText("已收到创作要求。", { exact: false }).waitFor();
    await panel.getByRole("button", { name: "停止回复", exact: true }).waitFor();
    assert.equal(await panel.getByText("已停止回复").count(), 0);

    // The re-attached view receives the rest of the reply.
    await api("/creation-test-assistant-gate", { open: true });
    await panel
      .getByText("已收到创作要求。这是隔离测试回复。", { exact: true })
      .waitFor();
    // The reply is persisted before the Agent releases the active turn.
    await until(
      () => api(path),
      (value) =>
        value.messages.at(-1)?.status === "complete" &&
        value.activeTurnId === undefined,
      "Reply must complete and release the active turn",
    );
    assert.deepEqual(stops, [], "navigation must not call stop");

    // An explicit stop after leaving and returning still stops the run.
    await api("/creation-test-assistant-gate", { open: false });
    await editor.fill("森林短片");
    await panel.getByRole("button", { name: "发送消息", exact: true }).click();
    await until(
      () => api(path),
      (value) =>
        value.messages.length === 4 &&
        value.messages.at(-1).status === "streaming",
      "Second reply must start",
    );
    await switchTo(nameB);
    await page.waitForTimeout(800);
    await switchTo(nameA);
    await show();
    const stop = panel.getByRole("button", { name: "停止回复", exact: true });
    await until(() => stop.isEnabled(), Boolean, "Stop must be available");
    await stop.click();
    await until(
      () => api(path),
      (value) =>
        value.messages.at(-1)?.status === "stopped" &&
        value.activeTurnId === undefined,
      "Explicit stop must persist and release the active turn",
    );
    await panel.getByText("已停止回复").waitFor();

    // An explicit media preference supersedes an auto-filled model in another project.
    await (await videoOption(chosenVideo)).click();
    await until(
      () => api(path),
      (value) => value.modelSelections.video === chosenVideo.id,
      "Project A must store the selected video model",
    );
    await page.reload();
    await assertSelectedVideo(chosenVideo);
    await switchTo(nameB);
    await assertSelectedVideo(chosenVideo);

    await api("/creation-test-assistant-gate", { open: true });
    const submit = page.waitForRequest(
      (request) => request.method() === "POST" &&
        request.url().endsWith(`${otherPath}/turns`),
    );
    await editor.fill("媒体模型默认值验收");
    await panel.getByRole("button", { name: "发送消息", exact: true }).click();
    assert.equal((await submit).postDataJSON().modelSelections.video, chosenVideo.id);
    await until(
      () => api(otherPath),
      (value) => value.messages.at(-1)?.status === "complete",
      "Project B reply must finish before changing its preferred model",
    );

    await switchTo(nameC);
    await assertSelectedVideo(chosenVideo);
    await switchTo(nameB);

    // A new explicit choice in B must not overwrite A's own choice.
    await (await videoOption(firstVideo)).click();
    await page.reload();
    await assertSelectedVideo(firstVideo);
    await switchTo(nameA);
    await assertSelectedVideo(chosenVideo);
    assert.deepEqual(errors, []);
    console.log("assistant run navigation ok");
  } finally {
    await api("/creation-test-assistant-gate", { open: true }).catch(() => {});
    await browser.close();
  }
});

test("assistant_turn_timing", async () => {
  /** Turn timing (#468): Chat and Trace show the same recorded duration, legacy turns show none.
   * Real UI and API with the local assistant fixture; only model replies are fixtures.
   * Start creation_server.py with --assistant-fixture before running this check.
   */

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
  await api("/creation-test-assistant-gate", { open: true });

  const copy = {
    "en-US": {
      saved: "Saved on this device", panel: "AI chat", toolbar: "Chat with AI",
      editor: "Message content", send: "Send message", done: "Completed",
      unavailable: "Unavailable", turns: "Turns", stopped: "Reply stopped", interrupted: "Reply interrupted", reply: "已收到创作要求。这是隔离测试回复。",
      messages: ["Beach film", "Forest film"],
    },
    "zh-CN": {
      saved: "已保存到本机", panel: "AI 对话", toolbar: "与 AI 对话",
      editor: "消息内容", send: "发送消息", done: "已完成",
      unavailable: "不可用", turns: "轮次", stopped: "已停止回复", interrupted: "回复已中断", reply: "已收到创作要求。这是隔离测试回复。",
      messages: ["海边短片", "森林短片"],
    },
  };
  const duration = String.raw`(?:\d+ ms|\d+\.\d s|\d+m \d+s|\d+h \d+m)`;
  const runtimes = [{
    id: "default", label: "Default", group: "default", modelSource: "settings",
    available: true, status: "ready", modelOverride: false, supportsSkills: true,
  }];
  const stripTiming = (value) => {
    for (const item of value.messages ?? value.turns ?? [])
      for (const key of ["startedAt", "finishedAt", "durationMs"]) delete item[key];
    return value;
  };

  // An aborted fetch (React effect cleanup, page close) disposes the response mid-read.
  async function respondWithoutTiming(route) {
    if (route.request().method() !== "GET") return route.continue().catch(() => {});
    try {
      const response = await route.fetch();
      const body = stripTiming(await response.json());
      await route.fulfill({ status: response.status(), json: body });
    } catch (error) {
      if (process.env.DEBUG_TIMING) console.error(error.message);
      await route.continue().catch(() => {});
    }
  }

  const browser = await launchBrowser();
  try {
    for (const locale of ["en-US", "zh-CN"]) {
      const words = copy[locale];
      const newPage = async (projectId) => {
        const page = await browser.newPage({ locale, viewport: { width: 1440, height: 1000 } });
        page.setDefaultTimeout(15000);
        page.on("pageerror", (error) => assert.fail(error.message));
        await page.route(/\/assistant\/runtimes(?:\?.*)?$/, (route) => route.fulfill({ json: runtimes }));
        await page.addInitScript(([id, current]) => {
          localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
          localStorage.setItem("opendirector.locale.v1", current);
          localStorage.setItem("opendirector.lastUnifiedFilesystemProject", id);
        }, [projectId, locale]);
        return page;
      };
      const projectId = crypto.randomUUID();
      await api(`/creation/projects/${projectId}/commands`, {
        type: "project.create", projectId, commandId: crypto.randomUUID(),
        payload: { name: "Timing " + projectId.slice(0, 8) },
      });
      const path = `/creation/projects/${projectId}/assistant`;
      const openChat = async (page) => {
        await page.goto(base);
        return openPanel(page);
      };
      const openPanel = async (page) => {
        await page.getByText(words.saved, { exact: true }).waitFor({ state: "attached" }).catch(async (error) => {
          console.error(await page.locator("body").innerText());
          throw error;
        });
        const panel = page.getByRole("complementary", { name: words.panel, exact: true });
        if (!(await panel.isVisible()))
          await page.getByRole("button", { name: words.toolbar, exact: true }).click();
        await panel.getByRole("textbox", { name: words.editor, exact: true }).waitFor();
        return panel;
      };

      const page = await newPage(projectId);
      const panel = await openChat(page);
      const editor = panel.getByRole("textbox", { name: words.editor, exact: true });
      for (const [index, text] of words.messages.entries()) {
        await editor.fill(text);
        await panel.getByRole("button", { name: words.send, exact: true }).click();
        await until(
          () => api(path),
          (value) => value.messages.length === (index + 1) * 2 && value.messages.at(-1)?.status === "complete",
          "Reply must be persisted",
        );
      }
      const stored = await api(path);
      const replies = stored.messages.filter((message) => message.role === "assistant");
      for (const reply of replies) {
        assert.ok(Number.isInteger(reply.durationMs) && reply.durationMs >= 0, JSON.stringify(reply));
        assert.ok(reply.startedAt && reply.finishedAt);
      }
      // Chat: both the earlier reply and the latest reply carry a status and duration.
      const timings = panel.locator(".cw-assistant-turn-timing");
      await until(() => timings.count(), (count) => count === 2, "Both replies show timing");
      const chat = await timings.allTextContents();
      for (const text of chat) assert.match(text, new RegExp(`^${words.done} · ${duration}$`));

      // Trace: same durations, old behaviours intact.
      const conversationId = stored.conversationId;
      const first = stored.messages[0].id;
      const second = stored.messages[2].id;
      const traceUrl = `${base}/?${new URLSearchParams({
        traceProject: projectId, conversation: conversationId, turn: first, runtime: "opencode",
      })}`;
      const traceRequests = [];
      const tracePage = await newPage(projectId);
      tracePage.on("request", (request) => traceRequests.push(request.url()));
      await tracePage.goto(traceUrl);
      const rows = tracePage.locator(".cw-trace-turn");
      await until(() => rows.count(), (count) => count === 2, "Both turns listed");
      const traced = async () => tracePage.locator(".cw-trace-turn-duration").allTextContents();
      await until(traced, (value) => value.length === 2, "Both turns show a duration");
      const strip = (text) => text.split(" · ")[1];
      assert.deepEqual(await traced(), chat.map(strip));
      await tracePage.locator(".cw-trace-turn-meta").first().getByText(words.done, { exact: true }).waitFor();
      assert.equal(await rows.nth(0).evaluate((node) => node.open), true, "Deep link opens its turn");
      assert.equal(await rows.nth(1).evaluate((node) => node.open), false);
      assert.ok(!traceRequests.some((url) => url.includes(`/traces/${second}`)), "Collapsed turn must not load");
      await rows.nth(0).locator(":scope > summary").click();
      assert.equal(await rows.nth(0).evaluate((node) => node.open), false, "Turn collapses");
      await tracePage.getByRole("navigation", { name: words.turns, exact: true })
        .getByRole("button", { name: "2", exact: true }).click();
      assert.equal(await rows.nth(1).evaluate((node) => node.open), true, "Turn nav opens turn 2");
      await until(
        async () => traceRequests.some((url) => url.includes(`/traces/${second}`)),
        Boolean, "Opening a turn loads it",
      );
      await tracePage.reload();
      await until(traced, (value) => value.length === 2, "Durations survive reload");
      assert.deepEqual(await traced(), chat.map(strip));
      await tracePage.close();

      // Legacy turns recorded before timing: nothing invented in Chat, "Unavailable" in Trace.
      const legacyTrace = await newPage(projectId);
      await legacyTrace.route(/\/assistant\/conversations\/[^/]+\/trace$/, async (route) => {
        await respondWithoutTiming(route);
      });
      await legacyTrace.goto(traceUrl);
      await until(() => legacyTrace.locator(".cw-trace-turn-duration").allTextContents(),
        (value) => value.length === 2 && value.every((text) => text === words.unavailable),
        "Legacy turns show Unavailable");
      await legacyTrace.close();
      // Same tab (one editor tab per project): reload with the stored turns stripped of timing.
      await page.route(new RegExp(`/projects/${projectId}/assistant$`), respondWithoutTiming);
      await page.reload();
      const legacyPanel = await openPanel(page);
      await legacyPanel.getByText(words.reply, { exact: true }).first().waitFor();
      assert.equal(await legacyPanel.locator(".cw-assistant-turn-timing").count(), 0);
      // Stopped and interrupted replies: Chat shows the bare duration beside the panel's own status line.
      await page.unroute(new RegExp(`/projects/${projectId}/assistant$`), respondWithoutTiming);
      const ended = [["interrupted", 820], ["stopped", 3100]];
      await page.route(new RegExp(`/projects/${projectId}/assistant$`), async (route) => {
        if (route.request().method() !== "GET") return route.continue().catch(() => {});
        try {
          const response = await route.fetch();
          const body = await response.json();
          const assistant = body.messages.filter((message) => message.role === "assistant");
          for (const [index, [status, durationMs]] of ended.entries())
            Object.assign(assistant[index], { status, durationMs });
          await route.fulfill({ status: response.status(), json: body });
        } catch {
          await route.continue().catch(() => {});
        }
      });
      await page.reload();
      const endedPanel = await openPanel(page);
      const endedTimings = endedPanel.locator(".cw-assistant-turn-timing");
      await until(() => endedTimings.allTextContents(), (value) => value.length === 2, "Ended replies show timing");
      assert.deepEqual(await endedTimings.allTextContents(), ["820 ms", "3.1 s"]);
      assert.equal(await endedPanel.getByText(words.interrupted, { exact: true }).count(), 1);
      assert.equal(await endedPanel.getByText(words.stopped, { exact: true }).count(), 1);
      assert.equal(await endedPanel.getByText(words.done, { exact: false }).count(), 0, "Ended replies are not labelled Completed");
      await page.close();
    }
    console.log("assistant turn timing browser check passed");
  } finally {
    await browser.close();
  }
});

test("assistant_revision", async () => {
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
    headers["X-OpenDirector-Client-Partition"] = await page.evaluate(() =>
      localStorage.getItem("opendirector.clientPartition.v1") ?? "");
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
});
