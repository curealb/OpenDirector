/** Mode changes preserve the same workspace and running work (#386).
 * Requires creation_server.py --assistant-fixture; no real models are used.
 */
import { addCanvasNode } from "../canvas_creation.mjs";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdir, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { launchBrowser } from "../engine.mjs";
import { chooseGenerationModel } from "../providers/model_picker.mjs";

const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5180";
const headers = {
  "X-OpenDirector-Request": "1",
  "X-OpenDirector-Session": crypto.randomUUID(),
  "Content-Type": "application/json",
};
async function api(path, body) {
  const response = await fetch(base + "/api" + path, {
    headers,
    ...(body ? { method: "POST", body: JSON.stringify(body) } : {}),
  });
  assert.ok(response.ok, await response.clone().text());
  return response.json();
}
async function until(read, matches, label) {
  const deadline = Date.now() + 20000;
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
const projectId = crypto.randomUUID();
const root = `/creation/projects/${projectId}`;
await api(root + "/commands", {
  projectId,
  commandId: crypto.randomUUID(),
  type: "project.create",
  payload: { name: `Workspace modes ${projectId.slice(0, 8)}` },
});
const state = () => api(root);
const conversation = () => api(root + "/assistant");
const browser = await launchBrowser();
let page;
const errors = [];
const evidenceDir = process.env.CREATION_BROWSER_EVIDENCE;
let tracing = false;
let fileChoosers = 0;
try {
  page = await browser.newPage({
    locale: "zh-CN",
    viewport: { width: 1720, height: 1120 },
  });
  page.setDefaultTimeout(15000);
  page.on("filechooser", () => { fileChoosers += 1; });
  if (evidenceDir) {
    await mkdir(evidenceDir, { recursive: true });
    await page.addInitScript(() => {
      const events = [];
      window.__workspaceInputEvents = events;
      const describe = element => element instanceof Element ? {
        tag: element.tagName,
        label: element.getAttribute("aria-label"),
        className: element.getAttribute("class"),
        disabled: element.matches(":disabled"),
        inert: Boolean(element.closest("[inert]")),
        connected: element.isConnected,
      } : null;
      for (const type of ["keydown", "keyup", "click", "focusin", "focusout"]) {
        document.addEventListener(type, event => {
          const entry = { type, key: event.key, time: performance.now(),
            target: describe(event.target), active: describe(document.activeElement) };
          events.push(entry);
          if (events.length > 100) events.shift();
          setTimeout(() => {
            entry.prevented = event.defaultPrevented;
            entry.activeAfter = describe(document.activeElement);
          }, 0);
        }, true);
      }
    });
  }
  const commands = [], stops = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("request", (request) => {
    if (/\/assistant\/turns\/[^/]+\/stop$/.test(request.url()))
      stops.push(request.url());
    if (request.method() === "POST" && request.url().endsWith("/commands"))
      commands.push(request.postDataJSON());
  });
  await page.route(/\/assistant\/runtimes(?:\?.*)?$/, (route) =>
    route.fulfill({ json: [{
      id: "default", label: "Default", group: "default", modelSource: "settings",
      available: true, status: "ready", modelOverride: false, supportsSkills: true,
    }] }),
  );
  await page.addInitScript(() => {
    localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
  });
  await page.goto(`${base}/ai-tool/ai-canvas/${projectId}`);
  await page.locator('.cw-workspace[aria-busy="false"]').waitFor();
  const workspace = page.locator("[data-workspace-mode]");
  const canvas = page.getByTestId("canvas-region");
  const assistant = page.locator("#canvas-assistant");
  const editor = assistant.locator('[contenteditable="true"]').first();
  const moveChat = assistant.locator(".cw-assistant-move-handle");
  const placement = assistant.locator(".cw-assistant-placement-toggle");
  const mode = (value) => page.getByTestId(`workspace-mode-${value}`);
  const settleLayout = () => page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  const selectMode = async (value) => {
    await mode(value).click();
    await until(() => workspace.getAttribute("data-workspace-mode"), (current) => current === value, `mode ${value}`);
    await settleLayout();
  };
  const viewport = () => page.locator(".react-flow__viewport").evaluate((element) => {
    const value = new DOMMatrix(getComputedStyle(element).transform);
    return [value.a, value.d, value.e, value.f];
  });
  const selection = () => page.locator(".react-flow__node.selected").evaluateAll((nodes) => nodes.map((node) => node.dataset.id).sort());
  const editorText = () => editor.evaluate((element) => element.textContent.replaceAll("\u200b", ""));
  async function setLocale(locale) {
    const current = await page.locator("html").getAttribute("lang");
    await page.getByRole("button", { name: current === "zh-CN" ? "设置" : "Settings", exact: true }).click();
    await page.locator("#settings-language").selectOption(locale);
    const theme = locale === "zh-CN" ? "dark" : "light";
    await page.locator("#settings-theme").selectOption(theme);
    await page.locator(".cw-settings-close").click();
    assert.equal(await page.locator("html").getAttribute("lang"), locale);
    assert.equal(await page.locator("html").getAttribute("data-theme"), theme);
  }
  async function screenshot(name) {
    if (!process.env.CREATION_SCREENSHOTS) return;
    await mkdir(process.env.CREATION_SCREENSHOTS, { recursive: true });
    await page.screenshot({ path: join(process.env.CREATION_SCREENSHOTS, `workspace-${name}.png`) });
  }
  async function startChatDrag() {
    const handle = await moveChat.boundingBox();
    const start = { x: handle.x + handle.width / 2, y: handle.y + handle.height / 2 };
    await page.mouse.move(start.x, start.y);
    await page.mouse.down();
    return start;
  }
  async function dragChat(destination) {
    const end = destination(await startChatDrag());
    await page.mouse.move(end.x, end.y, { steps: 8 });
    await page.mouse.up();
    await settleLayout();
    return assistant.boundingBox();
  }
  async function assertLayout(value, side = "left") {
    const chat = await assistant.boundingBox();
    assert.ok(chat && await assistant.isVisible(), "chat remains visible");
    if (value === "canvas") {
      const area = await canvas.boundingBox();
      assert.ok(area && await canvas.isVisible());
      assert.equal(await workspace.getAttribute("data-chat-dock"), side);
      assert.ok(side === "right" ? area.x + area.width <= chat.x + 2 : chat.x + chat.width <= area.x + 2,
        `docked chat must occupy the ${side} column beside the canvas`);
      assert.ok(Math.abs(area.width / chat.width - 2) < 0.15, "default canvas/chat widths are 2:1");
    } else {
      assert.equal(await canvas.isVisible(), false, "agent mode hides the canvas");
      assert.equal(await canvas.locator(".react-flow__node").evaluateAll((nodes) => nodes.some((node) => node.checkVisibility({ opacityProperty: true, visibilityProperty: true }))), false, "React Flow children must not paint through the hidden canvas");
      assert.equal(await assistant.getByRole("navigation").count(), 0);
      assert.ok(await assistant.locator("button[data-session-history]").isVisible());
      const contentLeft = chat.x;
      const contentRight = chat.x + chat.width;
      for (const column of [assistant.locator(".cw-assistant-log"), assistant.locator(".cw-assistant-composer")]) {
        const box = await column.boundingBox();
        assert.ok(box && box.x >= contentLeft && box.x + box.width <= contentRight);
        assert.ok(box.width <= 961, "messages and input keep a readable width");
        assert.ok(Math.abs(box.x + box.width / 2 - (contentLeft + contentRight) / 2) < 3, "messages and input are centered in the conversation");
      }
    }
  }

  // A fresh browser starts in canvas mode with chat already expanded.
  assert.equal(await workspace.getAttribute("data-workspace-mode"), "canvas");
  await editor.waitFor();
  assert.equal(await page.locator(".cw-chat-button").getAttribute("aria-expanded"), "true");
  await assertLayout("canvas", "right");
  await setLocale("en-US");
  const dockKey = "opendirector.assistant-layout.v1";
  await page.evaluate(key => localStorage.removeItem(key), dockKey);
  await page.reload();
  await page.locator('.cw-workspace[aria-busy="false"]').waitFor();
  assert.equal(await page.locator("html").getAttribute("lang"), "en-US");
  await assertLayout("canvas", "right");

  await page.evaluate(key => localStorage.setItem(key, JSON.stringify({ side: "left", width: 412 })), dockKey);
  await page.reload();
  await page.locator('.cw-workspace[aria-busy="false"][data-chat-dock="left"]').waitFor();
  const savedLeft = await assistant.boundingBox();
  assert.ok(savedLeft.x + savedLeft.width <= (await canvas.boundingBox()).x + 2);
  assert.equal(Number(await assistant.getByRole("separator").getAttribute("aria-valuenow")), 412);
  await setLocale("zh-CN");
  const dockRight = assistant.getByRole("button", { name: "停靠到右侧", exact: true });
  assert.equal(await dockRight.innerText(), "");
  assert.ok(await dockRight.locator("svg").isVisible());
  await dockRight.hover();
  await page.getByRole("tooltip", { name: "停靠到右侧", exact: true }).waitFor();
  await placement.click();
  await dragChat(() => ({ x: page.viewportSize().width - 3, y: 300 }));
  const chatRestore = `**/api${root}/assistant`;
  const releaseChatRestore = Promise.withResolvers();
  await page.route(chatRestore, async (route) => {
    if (route.request().method() === "GET") await releaseChatRestore.promise;
    await route.continue();
  });
  const rightSeparator = assistant.getByRole("separator");
  try {
    await page.reload();
    await page.locator('.cw-workspace[aria-busy="false"][data-chat-dock="right"]').waitFor();
    assert.equal(Number(await rightSeparator.getAttribute("aria-valuenow")), 412);
    assert.equal(await assistant.locator(".cw-chat-reference-editor").getAttribute("aria-disabled"), "true");
    await rightSeparator.focus();
  } finally {
    releaseChatRestore.resolve();
    await page.unroute(chatRestore);
  }
  await until(() => assistant.locator(".cw-chat-reference-editor").getAttribute("aria-disabled"),
    (value) => value === "false", "conversation restored and composer is editable");
  await settleLayout();
  assert.ok(await rightSeparator.evaluate(element => document.activeElement === element),
    "conversation restore must preserve an already focused chat separator");
  const rightBox = await assistant.boundingBox();
  const leftArea = await canvas.boundingBox();
  assert.ok(leftArea.x + leftArea.width <= rightBox.x && leftArea.x <= 2);
  const rightWidth = Number(await rightSeparator.getAttribute("aria-valuenow"));
  await page.keyboard.press("ArrowLeft");
  await until(async () => Number(await rightSeparator.getAttribute("aria-valuenow")),
    width => width === rightWidth + 10, "ArrowLeft increases the right dock width by 10 px");
  const edge = await rightSeparator.boundingBox();
  assert.ok(Math.abs(edge.x - rightBox.x) < 16);
  await page.mouse.move(edge.x + edge.width / 2, edge.y + 80);
  await page.mouse.down();
  await page.mouse.move(edge.x - 45 + edge.width / 2, edge.y + 80, { steps: 5 });
  await page.mouse.up();
  assert.ok(Math.abs(Number(await rightSeparator.getAttribute("aria-valuenow")) - rightWidth - 55) <= 2);
  await rightSeparator.dblclick();
  await placement.click();
  await assistant.locator(".cw-assistant-move-handle").press("ArrowLeft");
  await dockRight.click();
  assert.equal(await assistant.getAttribute("data-floating"), null);
  await assistant.getByRole("button", { name: "停靠到左侧", exact: true }).click();
  await page.reload();
  await page.locator('.cw-workspace[aria-busy="false"][data-chat-dock="left"]').waitFor();
  await assertLayout("canvas");
  await page.setViewportSize({ width: 2560, height: 1440 });
  await settleLayout();
  await assertLayout("canvas");
  await page.setViewportSize({ width: 1720, height: 1120 });
  await settleLayout();
  await until(conversation, (value) => !!value.modelSelections.agent, "default agent model must be ready");

  await addCanvasNode(page, "图片");
  await chooseGenerationModel(page, { label: "fixture-image" });
  const prompt = "Keep the node composer prompt across modes";
  await page.getByRole("textbox", { name: "生成提示词", exact: true }).fill(prompt);
  const prepared = await until(state, (value) => value.generationSpecs.some((spec) => spec.prompt === prompt && spec.modelConfigId), "image configuration must persist");
  const specId = prepared.generationSpecs.find((spec) => spec.prompt === prompt).id;
  const selected = await selection();
  assert.equal(selected.length, 1);

  // Change zoom through the real canvas gesture, then wait for its view save.
  const beforeZoom = await viewport();
  const viewSaved = page.waitForResponse((response) => response.request().method() === "PUT" && response.url().includes(`${root}/views/`) && response.ok());
  const canvasBox = await canvas.boundingBox();
  await page.mouse.move(canvasBox.x + canvasBox.width * 0.8, canvasBox.y + canvasBox.height * 0.7);
  await page.keyboard.down("Control");
  try { await page.mouse.wheel(0, -180); } finally { await page.keyboard.up("Control"); }
  await until(viewport, (value) => value[0] !== beforeZoom[0], "canvas zoom must change");
  await viewSaved;
  const savedViewport = await viewport();

  const draft = "Keep this draft / 保留这份草稿";
  await editor.fill(draft);
  const beforeUpload = await until(conversation, (value) => value.draft === draft, "draft must be saved before upload");
  const referenceName = "mode-reference.txt";
  const referenceBytes = Buffer.from("Mode switch reference");
  const uploadPath = `**/api${root}/uploads/*`;
  const uploads = [];
  const resumeUpload = Promise.withResolvers();
  await page.route(uploadPath, async (route) => {
    if (route.request().method() === "PUT") {
      uploads.push(new URL(route.request().url()).pathname.split("/").at(-1));
      await resumeUpload.promise;
    }
    await route.continue();
  });
  try {
    const [chooser] = await Promise.all([
      page.waitForEvent("filechooser"),
      assistant.locator(".cw-assistant-upload").click(),
    ]);
    await chooser.setFiles({
      name: referenceName, mimeType: "text/plain", buffer: referenceBytes,
    });
    await until(() => uploads.length, (count) => count > 0, "reference upload must be in flight");
    for (const layout of ["agent", "canvas"]) {
      await selectMode(layout);
      const composer = assistant.locator(".cw-chat-reference-editor");
      assert.ok(await composer.isVisible());
      assert.equal(await composer.getAttribute("aria-disabled"), "true");
      assert.ok((await composer.innerText()).includes(draft));
    }
  } finally {
    resumeUpload.resolve();
  }
  const savedChat = await until(conversation, (value) => value.draft.includes(draft) && value.assets.length === 1, "draft and reference must persist");
  await page.unroute(uploadPath);
  const registered = commands.filter((command) => command.type === "asset.import" && command.payload.name === referenceName);
  assert.equal(registered.length, 1);
  assert.deepEqual(uploads, [registered[0].payload.uploadHandle], "one upload must register its original handle once");
  assert.equal(savedChat.conversationId, beforeUpload.conversationId);
  assert.deepEqual(savedChat.messages, beforeUpload.messages);
  const [attachment] = savedChat.assets;
  const fingerprint = "sha256:" + createHash("sha256").update(referenceBytes).digest("hex");
  assert.equal(attachment.fingerprint, fingerprint);
  const references = savedChat.draftContent.filter((part) => part.type === "reference");
  assert.deepEqual(references.map((part) => [part.assetId, part.fingerprint]), [[attachment.id, fingerprint]]);
  const imported = (await state()).assets.filter((asset) => asset.name === referenceName);
  assert.deepEqual(imported.map((asset) => [asset.id, asset.fingerprint]), [[attachment.id, fingerprint]]);
  const content = await page.request.get(`${base}/api${root}/assets/${attachment.id}/content`, { headers });
  assert.ok(content.ok());
  assert.deepEqual(await content.body(), referenceBytes);
  const draftText = await editorText();
  await editor.evaluate((element) => { window.__workspaceModeEditor = element; });
  const snapshotBeforeSwitch = await state();
  const commandCount = commands.length;

  for (const locale of ["zh-CN", "en-US"]) {
    await setLocale(locale);
    const zh = locale === "zh-CN";
    const floatLabel = zh ? "浮动聊天" : "Float chat";
    const dockLabel = zh ? "停靠到左侧" : "Dock chat to the left";
    assert.ok(await assistant.getByRole("button", { name: floatLabel, exact: true }).isVisible());
    await assistant.getByRole("button", { name: zh ? "停靠到右侧" : "Dock chat to the right", exact: true }).click();
    await settleLayout();
    const rightPanel = await assistant.boundingBox();
    const leftCanvas = await canvas.boundingBox();
    assert.ok(leftCanvas.x + leftCanvas.width <= rightPanel.x + 1);
    assert.deepEqual(await viewport(), savedViewport, "switching the dock side preserves the canvas viewport");
    assert.deepEqual(await selection(), selected);
    assert.equal(await editorText(), draftText);
    const dockLeft = assistant.getByRole("button", { name: dockLabel, exact: true });
    assert.equal(await dockLeft.innerText(), "");
    await dockLeft.hover();
    await page.getByRole("tooltip", { name: dockLabel, exact: true }).waitFor();
    await dockLeft.click();
    await settleLayout();
    const separator = assistant.getByRole("separator");
    const originalWidth = Number(await separator.getAttribute("aria-valuenow"));
    const split = await separator.boundingBox();
    const splitX = split.x + split.width / 2;
    const splitY = split.y + split.height / 2;
    await page.mouse.move(splitX, splitY);
    await page.mouse.down();
    await page.mouse.move(splitX - 72, splitY, { steps: 5 });
    await page.mouse.up();
    await settleLayout();
    const resizedWidth = Number(await separator.getAttribute("aria-valuenow"));
    assert.ok(Math.abs(resizedWidth - originalWidth + 72) <= 2);
    await separator.dblclick();
    assert.equal(Number(await separator.getAttribute("aria-valuenow")), originalWidth);
    const docked = await assistant.boundingBox();
    const undocked = await dragChat(({ x, y }) => ({ x: x + 240, y: y + 110 }));
    assert.equal(await assistant.getAttribute("data-floating"), "true", "dragging the docked handle detaches chat");
    assert.ok(undocked.x > docked.x + 50 && undocked.y > docked.y + 40);
    assert.deepEqual([undocked.width, undocked.height], [460, 620]);
    assert.equal(await separator.count(), 0, "the split resizer is only available when docked");
    const expandedCanvas = await canvas.boundingBox();
    assert.ok(expandedCanvas.x < 2 && expandedCanvas.width >= page.viewportSize().width - 2, "the floating chat releases its canvas column");
    const offset = await dragChat(({ x, y }) => ({ x: x + 76, y: y - 44 }));
    assert.deepEqual([offset.width, offset.height], [undocked.width, undocked.height]);
    console.log("Chat layout", { locale, originalWidth, resizedWidth, undocked, offset });
    assert.ok(Math.abs(offset.x - undocked.x - 76) <= 2 && Math.abs(offset.y - undocked.y + 44) <= 2, "the panel follows the pointer on both axes");
    await moveChat.focus();
    await page.keyboard.press("ArrowLeft");
    await page.keyboard.press("ArrowDown");
    await settleLayout();
    const nudged = await assistant.boundingBox();
    assert.ok(nudged.x < offset.x && nudged.y > offset.y, "arrow keys move the floating chat");
    const view = page.viewportSize();
    const lowerRight = await dragChat(() => ({ x: view.width - 64, y: view.height - 1 }));
    assert.ok(lowerRight.x + lowerRight.width <= view.width && lowerRight.y + lowerRight.height <= view.height);
    assert.ok(lowerRight.x + lowerRight.width >= view.width - 32 && lowerRight.y + lowerRight.height >= view.height - 32, "the bottom and right edges clamp to the workspace");
    const upperLeft = await dragChat(() => ({ x: 1, y: 1 }));
    const topbar = await page.locator(".cw-topbar").boundingBox();
    assert.ok(upperLeft.x >= 0 && upperLeft.x <= 32 && upperLeft.y >= topbar.y + topbar.height && upperLeft.y <= topbar.y + topbar.height + 32, "the handle stays below the top bar and inside the left edge");
    assert.equal(await dockLeft.innerText(), "");
    assert.ok(await dockLeft.locator("svg").isVisible());
    await dockLeft.focus();
    await page.keyboard.press("Shift+Tab");
    await page.keyboard.press("Tab");
    const dockTip = page.getByRole("tooltip", { name: dockLabel, exact: true });
    await dockTip.waitFor();
    await page.keyboard.press("Escape");
    await dockTip.waitFor({ state: "hidden" });
    await dockLeft.press("Enter");
    await assertLayout("canvas");
    assert.deepEqual(await viewport(), savedViewport, "moving chat does not move the canvas");
    assert.deepEqual(await selection(), selected);
    assert.equal(await editorText(), draftText);
    assert.equal(await editor.evaluate((element) => element === window.__workspaceModeEditor), true);
    const switcher = page.getByRole("group", { name: locale === "zh-CN" ? "创作方式" : "Creation mode", exact: true });
    for (const label of locale === "zh-CN" ? ["对话", "画布"] : ["Chat", "Canvas"]) {
      assert.equal(await switcher.getByRole("button", { name: label, exact: true }).innerText(), label);
    }
    // Mouse activation keeps the editor's backwards selection and collapsed caret.
    await editor.focus();
    await editor.evaluate((element) => {
      const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
      let text;
      while ((text = walker.nextNode())) {
        if (text.textContent.includes("Keep this draft")) {
          getSelection().setBaseAndExtent(text, 9, text, 2);
          return;
        }
      }
      throw Error("missing draft text");
    });
    const inputSelection = () => editor.evaluate((element) => {
      const selection = getSelection();
      return [document.activeElement === element, element.contains(selection.anchorNode),
        selection.anchorOffset, selection.focusOffset, selection.toString()];
    });
    const backwards = await inputSelection();
    assert.deepEqual(backwards.slice(0, 4), [true, true, 9, 2]);
    await selectMode("agent");
    assert.deepEqual(await inputSelection(), backwards);
    await page.keyboard.press("ArrowRight");
    const caret = await inputSelection();
    assert.equal(caret[2], caret[3]);
    await selectMode("canvas");
    assert.deepEqual(await inputSelection(), caret);
    // Revealing a collapsed chat via the keyboard keeps navigation in the switch.
    await separator.press("Home");
    assert.equal(await assistant.isVisible(), false);
    // The same toolbar field stays editable in both layouts. Blurring it would save.
    await page.locator(".cw-project-name").click();
    const rename = page.locator(".cw-project-name-field input");
    await rename.fill("Unsaved project name");
    await rename.evaluate((input) => input.setSelectionRange(2, 8, "backward"));
    await selectMode("agent");
    assert.deepEqual(await rename.evaluate((input) => [
      input === document.activeElement, input.selectionStart, input.selectionEnd, input.selectionDirection,
    ]), [true, 2, 8, "backward"]);
    await selectMode("canvas");
    assert.equal(await rename.inputValue(), "Unsaved project name");
    await rename.press("Escape");
    await page.waitForFunction(() => document.activeElement?.matches(".cw-project-name"));
    await mode("agent").focus();
    await page.keyboard.press("Enter");
    await settleLayout();
    assert.equal(await mode("agent").evaluate((button) => document.activeElement === button), true);
    await page.keyboard.press("Tab");
    assert.equal(await mode("canvas").evaluate((button) => document.activeElement === button), true);
    await page.keyboard.press("Enter");
    await page.locator(".cw-chat-button").click();
    await assertLayout("canvas");
    for (const value of ["agent", "canvas", "agent", "canvas"]) {
      await selectMode(value);
      await assertLayout(value);
      assert.equal(await editor.evaluate((element) => element === window.__workspaceModeEditor), true, "mode and language changes keep the input DOM instance");
      assert.equal(await editorText(), draftText);
      const current = await conversation();
      assert.equal(current.conversationId, savedChat.conversationId);
      assert.deepEqual(current.assets, savedChat.assets);
      if (value === "canvas") {
        assert.deepEqual(await selection(), selected);
        assert.deepEqual(await viewport(), savedViewport);
        assert.equal(await page.getByRole("textbox", { name: locale === "zh-CN" ? "生成提示词" : "Prompt", exact: true }).evaluate((element) => element.isContentEditable ? element.textContent.replaceAll("\u200b", "") : element.value), prompt);
      }
    }
    await screenshot(`${locale}-canvas`);
    await selectMode("agent");
    await screenshot(`${locale}-agent`);
    await editor.focus();
    const beforeFloat = await inputSelection();
    await page.getByTestId("workspace-float-chat").click();
    await settleLayout();
    assert.deepEqual(await inputSelection(), beforeFloat);
    await page.locator('#canvas-assistant[data-floating="true"]').waitFor();
    assert.equal(await workspace.getAttribute("data-workspace-mode"), "canvas");
    assert.equal(await editor.evaluate((element) => element === window.__workspaceModeEditor), true);
    assert.equal(await editorText(), draftText);
    const preview = page.locator("[data-dock-preview]");
    const surface = await canvas.boundingBox();
    const middle = { x: surface.x + surface.width / 2, y: surface.y + surface.height / 2 };
    async function previewEdge(side) {
      await startChatDrag();
      await page.mouse.move(side === "left" ? surface.x + 3 : surface.x + surface.width - 3, middle.y, { steps: 8 });
      await preview.waitFor();
      assert.equal(await preview.getAttribute("data-dock-preview"), side);
      assert.equal(await assistant.getAttribute("data-floating"), "true", "an edge preview must wait for release");
      const box = await preview.boundingBox();
      assert.ok(side === "left" ? box.x + box.width / 2 < middle.x : box.x + box.width / 2 > middle.x);
    }
    await previewEdge("left");
    await page.mouse.move(middle.x, middle.y, { steps: 8 });
    await preview.waitFor({ state: "hidden" });
    await page.mouse.up();
    await settleLayout();
    assert.equal(await assistant.getAttribute("data-floating"), "true", "leaving an edge keeps the panel floating");
    const beforeCancel = await assistant.boundingBox();
    await previewEdge("right");
    await page.keyboard.press("Escape");
    await preview.waitFor({ state: "hidden" });
    await page.mouse.up();
    await settleLayout();
    assert.equal(await assistant.getAttribute("data-floating"), "true");
    assert.deepEqual(await assistant.boundingBox(), beforeCancel, "cancel restores the free-floating position");
    for (const side of ["right", "left"]) {
      await previewEdge(side);
      if (side === "right") await screenshot(`${locale}-dock-preview`);
      await page.mouse.up();
      await settleLayout();
      await preview.waitFor({ state: "hidden" });
      assert.equal(await assistant.getAttribute("data-floating"), null);
      await assertLayout("canvas", side);
      assert.deepEqual(await viewport(), savedViewport);
      assert.deepEqual(await selection(), selected);
      assert.equal(await editorText(), draftText);
      if (side === "right") await placement.click();
    }
    await selectMode("agent");
    await page.getByTestId("workspace-float-chat").press("Enter");
    await settleLayout();
    assert.equal(await moveChat.evaluate((handle) => document.activeElement === handle), true);
    await placement.click();
    await selectMode("agent");
    // Hidden canvas handlers must not act on its retained selection.
    await mode("agent").focus();
    await page.keyboard.press("Delete");
    await assistant.hover();
    await page.keyboard.down("Control");
    try { await page.mouse.wheel(0, -120); } finally { await page.keyboard.up("Control"); }
    assert.deepEqual(await viewport(), savedViewport, "wheel over agent chat must not zoom the hidden canvas");
    await page.keyboard.press("Shift");
    await page.keyboard.press("Shift");
    await until(() => editor.evaluate((element) => element === document.activeElement || element.contains(document.activeElement)), Boolean, "double Shift focuses the agent composer");
    assert.equal(await assistant.isVisible(), true);
    await selectMode("canvas");
    assert.deepEqual(await selection(), selected, "Delete in agent mode leaves canvas selection intact");
  }
  assert.deepEqual(await state(), snapshotBeforeSwitch, "layout changes preserve project objects, versions and history cursor");
  assert.equal(commands.length, commandCount, "mode changes do not submit project commands");

  // The language control remains usable in agent mode through Settings.
  await selectMode("agent");
  await setLocale("zh-CN");
  assert.equal(await page.locator(".cw-language-toggle").isVisible(), false);
  assert.equal(await page.evaluate(() => localStorage.getItem("opendirector.workspaceMode.v1")), "agent");
  const historyButton = assistant.getByRole("button", { name: "历史会话", exact: true });
  await historyButton.click();
  const history = assistant.getByRole("dialog", { name: "历史会话" });
  const search = history.getByRole("textbox", { name: "搜索会话" });
  await search.fill("missing-conversation-title");
  await history.getByText("没有找到匹配的会话", { exact: true }).waitFor();
  await search.fill("");
  await search.press("Escape");
  assert.equal(await historyButton.getAttribute("aria-expanded"), "false");
  await assistant.getByRole("button", { name: "新建会话", exact: true }).click();
  const nextChat = await until(conversation, (value) => value.conversationId !== savedChat.conversationId, "chat header opens a new conversation");
  assert.deepEqual(nextChat.assets, []);
  await until(editorText, (value) => value === "", "new conversation has a fresh editor");
  await historyButton.click();
  await history.getByRole("button", { name: /有草稿/ }).click();
  const restored = await until(conversation, (value) => value.conversationId === savedChat.conversationId, "chat history restores the original conversation");
  assert.deepEqual(restored.assets, savedChat.assets);
  await until(editorText, (value) => value === draftText, "chat history restores the original draft");
  await page.reload();
  await page.locator('.cw-workspace[aria-busy="false"]').waitFor();
  await editor.waitFor();
  assert.equal(await workspace.getAttribute("data-workspace-mode"), "agent");
  assert.equal((await conversation()).conversationId, savedChat.conversationId);
  await until(editorText, (value) => value === draftText, "reload restores the same draft");
  assert.deepEqual((await conversation()).assets, savedChat.assets);
  await selectMode("canvas");

  // Narrow layouts still expose both mode controls and the same input instance.
  await placement.click();
  await moveChat.focus();
  await page.keyboard.press("ArrowRight");
  await page.keyboard.press("ArrowDown");
  await settleLayout();
  const savedFloat = await assistant.boundingBox();
  await page.reload();
  await page.locator('.cw-workspace[aria-busy="false"]').waitFor();
  await page.locator('#canvas-assistant[data-floating="true"]').waitFor();
  await until(() => assistant.boundingBox(), (box) => Math.abs(box.x - savedFloat.x) <= 2 && Math.abs(box.y - savedFloat.y) <= 2, "reload restores the floating position");
  await until(editorText, (value) => value === draftText, "reload preserves the floating chat draft");
  await editor.evaluate((element) => { window.__workspaceModeEditor = element; });
  for (const width of [600, 390]) {
    await page.setViewportSize({ width, height: 900 });
    await selectMode("agent");
    for (const locale of ["zh-CN", "en-US"]) {
      await setLocale(locale);
      for (const value of ["agent", "canvas"]) {
        await mode(value).click({ trial: true });
        const button = await mode(value).boundingBox();
        assert.ok(button.x >= 0 && button.x + button.width <= width, "mode buttons stay inside the narrow window");
      }
      assert.equal(await editor.evaluate((element) => element === window.__workspaceModeEditor && element.isContentEditable), true);
      assert.equal(await assistant.getByRole("navigation").count(), 0);
      assert.equal(await page.getByTestId("workspace-float-chat").isVisible(), false);
      assert.ok(await assistant.locator(".cw-assistant-header").isVisible());
      const historyName = locale === "zh-CN" ? "历史会话" : "Conversation history";
      const history = assistant.getByRole("button", { name: historyName, exact: true });
      await history.click();
      await assistant.getByRole("dialog", { name: historyName }).getByRole("textbox").waitFor();
      await page.keyboard.press("Escape");
      assert.equal(await history.getAttribute("aria-expanded"), "false");
      await editor.click({ trial: true });
      assert.equal(await editorText(), draftText);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true, "narrow page must not overflow horizontally");
      await screenshot(`${locale}-${width}-agent`);
      await selectMode("canvas");
      assert.notEqual(await assistant.getAttribute("data-floating"), "true");
      assert.equal(await placement.isVisible(), false);
      await page.locator(".cw-narrow-region-toggle").click();
      assert.equal(await canvas.isVisible(), true);
      assert.equal(await assistant.isVisible(), false);
      assert.equal(await page.locator(".cw-narrow-region-toggle").isVisible(), false, "narrow canvas has only the existing chat toggle");
      await page.locator(".cw-chat-button").click();
      assert.equal(await assistant.isVisible(), true);
      assert.equal(await editorText(), draftText);
      await selectMode("agent");
    }
  }
  await page.setViewportSize({ width: 1720, height: 1120 });
  await setLocale("zh-CN");
  await selectMode("canvas");
  await page.locator('#canvas-assistant[data-floating="true"]').waitFor();
  const restoredFloat = await assistant.boundingBox();
  assert.ok(Math.abs(restoredFloat.x - savedFloat.x) <= 2 && Math.abs(restoredFloat.y - savedFloat.y) <= 2, "returning to a wide window restores the floating position");
  await placement.click();

  // The earlier narrow-window checks deliberately preserve the zoom/pan.
  // Start this separate execution scenario by explicitly fitting the canvas.
  await workspace.focus();
  await page.keyboard.press("Shift+1");
  const node = page.locator(`.react-flow__node[data-id="${selected[0]}"]`);
  const nodeSurface = node.locator(".cw-placeholder-symbol");
  await nodeSurface.click();
  await page.getByRole("button", { name: "提交生成", exact: true }).waitFor();
  const beforeDrag = (await state()).canvasItems.find((item) => item.id === selected[0]).position;
  const dragZoom = (await viewport())[0];
  const handle = await nodeSurface.boundingBox();
  const origin = { x: handle.x + handle.width / 2, y: handle.y + handle.height / 2 };
  await page.mouse.move(origin.x, origin.y);
  await page.mouse.down();
  await page.mouse.move(origin.x + 80, origin.y + 40, { steps: 12 });
  await page.mouse.up();
  const moved = await until(state, (value) => {
    const position = value.canvasItems.find((item) => item.id === selected[0]).position;
    return position.x !== beforeDrag.x || position.y !== beforeDrag.y;
  }, "drag in the right canvas must persist its new position");
  const afterDrag = moved.canvasItems.find((item) => item.id === selected[0]).position;
  assert.ok(Math.abs((afterDrag.x - beforeDrag.x) * dragZoom - 80) < 16);
  assert.ok(Math.abs((afterDrag.y - beforeDrag.y) * dragZoom - 40) < 16);

  // Context menus use screen coordinates even inside the offset canvas region.
  const surface = await nodeSurface.boundingBox();
  const point = { x: surface.x + surface.width / 2, y: surface.y + surface.height / 2 };
  await page.mouse.click(point.x, point.y, { button: "right" });
  const menu = page.locator(".cw-context-menu").first();
  await menu.waitFor();
  const menuBox = await menu.boundingBox();
  assert.ok(Math.abs(menuBox.x - Math.max(8, Math.min(point.x, 1720 - menuBox.width - 8))) < 3, "node context menu uses the click's screen x");
  assert.ok(menuBox.x >= 0 && menuBox.x + menuBox.width <= 1720);
  await page.keyboard.press("Escape");
  await menu.waitFor({ state: "detached" });
  const area = await canvas.boundingBox();
  const blank = { x: area.x + area.width * 0.6, y: area.y + 170 };
  await page.mouse.click(blank.x, blank.y, { button: "right" });
  await menu.waitFor();
  const blankMenu = await menu.boundingBox();
  assert.ok(Math.abs(blankMenu.x - blank.x) < 20 && Math.abs(blankMenu.y - blank.y) < 20, "blank canvas menu opens beside the actual pointer");
  assert.ok(blankMenu.x + blankMenu.width <= 1720 && blankMenu.y + blankMenu.height <= 1120);
  await page.keyboard.press("Escape");
  await menu.waitFor({ state: "detached" });

  // Hold an actual stored Job and Agent turn while changing modes.
  await api("/creation-test-gate", { open: false });
  await api("/creation-test-assistant-gate", { open: false });
  const callsBefore = await api("/creation-test-health");
  await nodeSurface.click();
  await page.getByRole("button", { name: "提交生成", exact: true }).click();
  const running = await until(state, (value) => value.jobs.some((job) => job.status === "running" && job.inputSnapshot.spec.id === specId), "image job must be running");
  const jobId = running.jobs.find((job) => job.inputSnapshot.spec.id === specId).id;
  await until(() => api("/creation-test-health"), value => value.calls.some(call => call.id === jobId), "original provider is waiting at the generation gate");
  // Send the same persisted draft and reference that crossed both layouts during upload.
  await assistant.getByRole("button", { name: "发送消息", exact: true }).click();
  const turn = await until(conversation, (value) => !!value.activeTurnId && value.messages.at(-1)?.status === "streaming", "assistant turn must be running");
  const sent = turn.messages.at(-2);
  assert.equal(sent.role, "user");
  assert.ok(sent.text.includes(draft));
  assert.deepEqual(sent.assets.map((asset) => [asset.id, asset.fingerprint]), [[attachment.id, fingerprint]]);
  await editor.fill(draft);
  const runningCommandCount = commands.length;
  await placement.click();
  await dragChat(({ x, y }) => ({ x: x + 80, y: y + 30 }));
  await placement.click();
  for (const value of ["agent", "canvas", "agent", "canvas"]) {
    await selectMode(value);
    assert.equal(await editor.evaluate((element) => element === window.__workspaceModeEditor), true);
    assert.equal((await conversation()).activeTurnId, turn.activeTurnId);
    assert.equal((await state()).jobs.find((job) => job.id === jobId).status, "running");
  }
  assert.equal(commands.length, runningCommandCount);
  assert.deepEqual(stops, []);
  assert.equal(commands.filter((command) => command.type === "job.cancel").length, 0);
  await api("/creation-test-assistant-gate", { open: true });
  await api("/creation-test-gate", { open: true });
  const complete = await until(conversation, (value) => value.messages.at(-1)?.status === "complete", "original assistant turn must complete");
  assert.equal(complete.messages.length, turn.messages.length);
  const finished = await until(state, (value) => value.jobs.find((job) => job.id === jobId)?.status === "succeeded", "original image job must complete");
  assert.equal(finished.jobs.length, running.jobs.length);
  const callsAfter = await api("/creation-test-health");
  assert.equal(callsAfter.calls.length, callsBefore.calls.length + 1);
  assert.equal(callsAfter.assistantContexts.length, callsBefore.assistantContexts.length + 1);
  assert.ok((await editorText()).includes(draft));
  if (process.env.CREATION_SCREENSHOTS) {
    for (const locale of ["zh-CN", "en-US"]) {
      await setLocale(locale);
      await selectMode("canvas");
      await workspace.focus();
      await page.keyboard.press("Shift+1");
      let previous, stable = 0;
      await until(viewport, (value) => {
        stable = JSON.stringify(value) === JSON.stringify(previous) ? stable + 1 : 0;
        previous = value;
        return stable >= 3;
      }, "fit viewport must settle before the review screenshot");
      const dismissNotification = page.locator(".cw-toast:not(.cw-toast-exiting) .cw-toast-close");
      while (await dismissNotification.count()) {
        await dismissNotification.first().click();
      }
      await page.waitForFunction(() => !document.querySelector(".cw-toast"));
      await screenshot(`${locale}-canvas-final`);
      await placement.click();
      await dragChat(() => ({ x: 1370, y: 200 }));
      await screenshot(`${locale}-floating-chat`);
      await placement.click();
      await selectMode("agent");
      await screenshot(`${locale}-agent-final`);
    }
  }
  // A node created while chat covers the center must still have a reachable surface.
  await selectMode("canvas");
  await placement.click();
  const screen = page.viewportSize();
  await dragChat(() => ({ x: screen.width * 0.5, y: screen.height * 0.25 }));
  const oldIds = new Set((await state()).canvasItems.map((item) => item.id));
  const textKind = await page.locator("html").getAttribute("lang") === "zh-CN" ? "文本" : "Text";
  await addCanvasNode(page, textKind);
  const withText = await until(state, (value) => value.canvasItems.some((item) => !oldIds.has(item.id)), "text node created beside floating chat");
  const created = withText.canvasItems.find((item) => !oldIds.has(item.id));
  await page.waitForFunction((nodeId) => {
    const node = document.querySelector(`.react-flow__node[data-id="${nodeId}"]`);
    if (!node) return false;
    const box = node.getBoundingClientRect();
    return node.contains(document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2));
  }, created.id);
  await placement.click();
  await setLocale("en-US");
  await addCanvasNode(page, "Timeline");
  await until(state, (value) => value.canvasItems.some((item) => item.kind === "timeline"), "timeline created");
  const pending = assistant.locator("[data-pending-references]");
  await pending.waitFor();
  const pendingText = await pending.innerText();
  const editTimeline = page.getByRole("button", { name: "Edit timeline", exact: true });
  await editTimeline.press("Enter");
  const dialog = page.locator(".cw-timeline-dialog");
  await dialog.waitFor();
  await page.keyboard.press("Escape");
  await dialog.waitFor({ state: "detached" });
  assert.equal(await pending.innerText(), pendingText, "the modal owns Escape while a canvas reference is pending");
  await editTimeline.press("Enter");
  await dialog.waitFor();
  await dialog.evaluate((el) => { window.__workspaceTimeline = el; });
  const beforeDialogSwitch = commands.length;
  for (const width of [1720, 390]) {
    await page.setViewportSize({ width, height: 900 });
    await dialog.focus();
    await page.keyboard.press("Tab");
    const chatMode = dialog.getByRole("button", { name: "Chat", exact: true });
    assert.equal(await chatMode.evaluate((el) => document.activeElement === el), true);
    await page.keyboard.press("Enter");
    await settleLayout();
    assert.equal(await workspace.getAttribute("data-workspace-mode"), "agent");
    await page.keyboard.press("Shift");
    await page.keyboard.press("Shift");
    assert.equal(await chatMode.evaluate((el) => document.activeElement === el), true);
    await dialog.getByRole("button", { name: "Canvas", exact: true }).click();
    assert.equal(await workspace.getAttribute("data-workspace-mode"), "canvas");
    assert.equal(await dialog.evaluate((el) => el === window.__workspaceTimeline && el.contains(document.activeElement)), true);
  }
  assert.equal(commands.length, beforeDialogSwitch);
  await page.keyboard.press("Escape");
  await dialog.waitFor({ state: "detached" });
  assert.equal(await pending.innerText(), pendingText, "pointer interactions in the modal preserve the pending reference");
  if (evidenceDir) {
    await page.context().tracing.start({ screenshots: true, snapshots: true, sources: true });
    tracing = true;
  }
  for (const [width, locale] of [[390, "zh-CN"], [1720, "en-US"]]) {
    const zh = locale === "zh-CN";
    await page.setViewportSize({ width, height: 900 });
    await selectMode("agent");
    await setLocale(locale);
    await selectMode("canvas");
    if (!await canvas.isVisible()) await page.locator(".cw-narrow-region-toggle").press("Enter");
    await canvas.waitFor();
    const rail = canvas.getByRole("toolbar", { name: zh ? "画布创作工具" : "Canvas creation tools" });
    const labels = zh ? ["添加文本", "添加图片", "添加视频", "添加音频", "添加时间线", "添加主体"] :
      ["Add Text", "Add Image", "Add Video", "Add Audio", "Add Timeline", "Add Subject"];
    const kinds = ["text", "image", "video", "audio", "timeline", "subject"];
    for (const [index, label] of labels.entries()) {
      const button = rail.getByRole("button", { name: label, exact: true });
      const box = await button.boundingBox();
      assert.ok(box && box.x >= 0 && box.x + box.width <= width && box.y >= 0 && box.y + box.height <= 900, label);
      const previous = new Set((await state()).canvasItems.map(item => item.id));
      await button.click();
      const saved = await until(state, value => value.canvasItems.some(item => !previous.has(item.id)), label);
      assert.deepEqual(saved.canvasItems.filter(item => !previous.has(item.id)).map(item => item.kind), [kinds[index]], label);
    }
    const libraryName = zh ? "资产库" : "Asset library";
    await rail.getByRole("button", { name: libraryName, exact: true }).click();
    const library = page.getByRole("dialog", { name: libraryName, exact: true });
    await library.waitFor();
    await library.getByRole("button", { name: zh ? "关闭资产库" : "Close asset library", exact: true }).click();
    await library.waitFor({ state: "hidden" });

    await rail.getByRole("button", { name: labels[0], exact: true }).press("End");
    const uploadButton = rail.getByRole("button", { name: zh ? "上传本地素材" : "Upload local asset", exact: true });
    assert.ok(await uploadButton.evaluate(button => button === document.activeElement));
    const choosersBefore = fileChoosers;
    const [chooser] = await Promise.all([page.waitForEvent("filechooser"), page.keyboard.press("Enter")]);
    assert.equal(fileChoosers, choosersBefore + 1, "one keyboard activation opens exactly one chooser");
    const name = `workspace-rail-${locale}.png`;
    const bytes = await rail.screenshot();
    await chooser.setFiles({ name, mimeType: "image/png", buffer: bytes });
    const uploaded = await until(state, value => value.assets.some(asset => asset.name === name), name);
    const assets = uploaded.assets.filter(asset => asset.name === name);
    assert.equal(assets.length, 1);
    const downloaded = await page.request.get(`${base}/api${root}/assets/${assets[0].id}/content`, { headers });
    assert.ok(downloaded.ok());
    assert.deepEqual(await downloaded.body(), bytes);
    assert.equal(fileChoosers, choosersBefore + 1, "no second chooser opens before the upload completes");
  }
  // Exercise the desktop project's sidebar alongside the same chat components.
  await page.setViewportSize({ width: 1720, height: 900 });
  await page.addInitScript(() => {
    window.opendirectorDesktop = { registerSession() {}, setLocale() {}, setExporting() {} };
    const markDesktop = () => {
      document.documentElement.dataset.desktopChrome = "";
      document.documentElement.dataset.desktopPlatform = "darwin";
    };
    if (document.documentElement) markDesktop();
    else window.addEventListener("DOMContentLoaded", markDesktop, { once: true });
  });
  await page.reload();
  await page.locator('.cw-workspace[data-desktop-sidebar="closed"][aria-busy="false"]').waitFor();
  const sidebarPanel = page.locator(".od-project-sidebar");
  const captionActions = page.locator(".od-caption-actions");
  const sidebarToggle = captionActions.getByRole("button", { name: "Toggle project sidebar", exact: true });
  const projectTitle = page.locator(".cw-topbar .cw-project-title");
  await sidebarToggle.click();
  const sidebar = await until(() => sidebarPanel.boundingBox(),
    box => box && Math.abs(box.x) <= 1, "opening the desktop sidebar places it against the window edge");
  const canvasTitle = await projectTitle.boundingBox();
  await selectMode("agent");
  assert.equal(await sidebarToggle.getAttribute("aria-expanded"), "true");
  assert.ok(Math.abs((await projectTitle.boundingBox()).x - canvasTitle.x) <= 1);
  const chatWithSidebar = await assistant.boundingBox();
  assert.ok(Math.abs(chatWithSidebar.x - (sidebar.x + sidebar.width)) <= 1);
  await assertLayout("agent");
  await page.reload();
  await page.locator('.cw-workspace[data-workspace-mode="agent"][aria-busy="false"]').waitFor();
  assert.equal(await sidebarToggle.getAttribute("aria-expanded"), "true");
  await sidebarToggle.click();
  await until(async () => {
    const actions = await captionActions.boundingBox();
    const title = await projectTitle.boundingBox();
    return title.x - (actions.x + actions.width);
  }, gap => gap >= 8, "the closed desktop sidebar leaves room for the caption actions");
  await captionActions.getByRole("button", { name: "New project", exact: true }).waitFor();
  await until(() => assistant.boundingBox(),
    chat => Math.abs(chat.x) <= 1 && Math.abs(chat.width - page.viewportSize().width) <= 1,
    "closing the desktop sidebar expands the conversation");
  await sidebarToggle.click();
  await selectMode("canvas");
  await page.locator('.cw-workspace[data-desktop-sidebar="open"]').waitFor();
  const dockRightButton = assistant.getByRole("button", { name: "Dock chat to the right", exact: true });
  assert.equal(await dockRightButton.innerText(), "");
  await dockRightButton.hover();
  await page.getByRole("tooltip", { name: "Dock chat to the right", exact: true }).waitFor();
  await dockRightButton.click();
  await settleLayout();
  const desktopCanvas = await canvas.boundingBox();
  const desktopChat = await assistant.boundingBox();
  assert.ok(Math.abs(desktopCanvas.x - (sidebar.x + sidebar.width)) <= 1);
  assert.ok(desktopCanvas.x + desktopCanvas.width <= desktopChat.x + 1);
  assert.ok(await workspace.evaluate(element => {
    const { backgroundColor, backgroundImage } = getComputedStyle(element);
    return backgroundColor !== "rgba(0, 0, 0, 0)" || backgroundImage !== "none";
  }), "the dock gutter does not expose the macOS window backdrop");
  const desktopChatButton = page.locator(".cw-chat-button");
  assert.equal(await desktopChatButton.isVisible(), false, "only the panel shows a collapse control");
  await assistant.locator(".cw-assistant-collapse").click();
  await desktopChatButton.waitFor();
  assert.equal(await desktopChatButton.getAttribute("aria-expanded"), "false");
  await desktopChatButton.click();
  await assistant.waitFor();
  assert.equal(await desktopChatButton.isVisible(), false);
  assert.deepEqual(errors, []);
  console.log("PASS workspace modes: bilingual right default and saved docks, edge previews and release, keyboard, direct nodes and upload, shared draft and uninterrupted running tasks");
} catch (error) {
  console.error(error);
  if (page) {
    try {
      console.error({ errors, page: (await page.locator("body").innerText()).slice(-6000) });
    } catch (evidenceError) {
      console.error("Unable to read workspace failure text", evidenceError);
    }
  }
  if (page && evidenceDir) {
    try {
      const events = await page.evaluate(() => window.__workspaceInputEvents ?? []);
      await writeFile(join(evidenceDir, "workspace-input-events.json"), JSON.stringify({ errors, fileChoosers, events }, null, 2));
      await page.screenshot({ path: join(evidenceDir, "workspace-failure.png"), timeout: 5000 });
    } catch (evidenceError) {
      console.error("Unable to capture workspace failure evidence", evidenceError);
    }
  }
  throw error;
} finally {
  try {
    await api("/creation-test-assistant-gate", { open: true });
    await api("/creation-test-gate", { open: true });
  } finally {
    try {
      if (tracing) await page.context().tracing.stop({ path: join(evidenceDir, "workspace-trace.zip") });
    } catch (evidenceError) {
      console.error("Unable to save workspace trace", evidenceError);
    } finally {
      await browser.close();
    }
  }
}
