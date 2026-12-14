import assert from "node:assert/strict";
import { addCanvasNode } from "./canvas_creation.mjs";

const { chromium } = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright-core");
const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
const api = process.env.CREATION_API_URL ?? "http://127.0.0.1:8019";

async function call(path, body) {
  const response = await fetch(api + path, {
    headers: {
      "X-OpenDirector-Request": "1",
      "Content-Type": "application/json",
    },
    ...(body ? { method: "POST", body: JSON.stringify(body) } : {}),
  });
  assert.ok(response.ok, `${response.status}: ${await response.clone().text()}`);
  return response.json();
}

async function helpRows(page) {
  const help = page.locator(".cw-help");
  await help.waitFor();
  return help.locator("dl > div").evaluateAll((rows) =>
    rows.map((row) => [
      row.querySelector("dt")?.textContent?.trim() ?? "",
      row.querySelector("dd")?.textContent?.trim() ?? "",
    ]),
  );
}

assert.equal((await call("/api/creation-test-health")).isolated, true);

const projectId = crypto.randomUUID();
const desktopProjectId = crypto.randomUUID();
for (const [id, label] of [
  [projectId, "Web"],
  [desktopProjectId, "Desktop"],
]) {
  await call(`/api/creation/projects/${id}/commands`, {
    projectId: id,
    commandId: crypto.randomUUID(),
    type: "project.create",
    payload: { name: `Shortcuts ${label} ${id.slice(0, 8)}` },
  });
}

const browser = await chromium.launch({
  headless: true,
  ...(process.env.CHROMIUM_PATH ? { executablePath: process.env.CHROMIUM_PATH } : {}),
  args: ["--no-sandbox"],
});
try {
  const page = await browser.newPage({
    locale: "zh-CN",
    viewport: { width: 1500, height: 1000 },
  });
  await page.addInitScript(() => {
    if (!new URLSearchParams(location.search).has("setup")) {
      localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
    }
  });
  page.setDefaultTimeout(15000);
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));

  await page.goto(`${base}/ai-tool/ai-canvas/${projectId}`);
  await page.getByText("已保存到本机", { exact: true }).waitFor();

  const settingsButton = page.getByRole("button", { name: "设置", exact: true });
  await settingsButton.hover();
  const tooltip = page.getByRole("tooltip");
  await tooltip.waitFor();
  assert.equal(await tooltip.locator("span").innerText(), "设置");
  assert.equal(await tooltip.locator("kbd").count(), 0);
  await page.mouse.move(5, 500);
  await tooltip.waitFor({ state: "hidden" });
  assert.equal(await settingsButton.getAttribute("aria-keyshortcuts"), null);

  const chevron = page.locator("button.cw-project-chevron");
  assert.equal(await chevron.getAttribute("aria-keyshortcuts"), null);
  assert.equal(
    await chevron.getAttribute("title"),
    "切换项目",
  );

  await page.keyboard.press("Control+,");
  await page.waitForTimeout(300);
  assert.equal(await page.locator("dialog#settings-dialog[open]").count(), 0);
  await page.keyboard.press("Control+k");
  await page.waitForTimeout(300);
  assert.equal(await page.locator(".cw-project-dropdown").count(), 0);

  await chevron.click();
  const dropdown = page.locator(".cw-project-dropdown");
  await dropdown.waitFor();
  const create = page.getByRole("menuitem", { name: /新建画布项目/ });
  assert.equal(await create.locator("kbd").count(), 0);
  assert.equal(await create.getAttribute("aria-keyshortcuts"), null);
  await page.keyboard.press("Escape");
  await dropdown.waitFor({ state: "hidden" });

  await page.getByRole("button", { name: "使用帮助", exact: true }).click();
  const helpRowsZh = await helpRows(page);
  const findRow = (label) => helpRowsZh.find(([name]) => name === label)?.[1];
  assert.equal(findRow("新建画布项目"), undefined);
  assert.equal(findRow("切换项目"), undefined);
  assert.equal(findRow("设置"), undefined);
  assert.equal(findRow("与 AI 对话"), undefined);
  assert.equal(findRow("全选画布"), "Ctrl+A");
  assert.equal(findRow("撤销"), "Ctrl+Z");
  assert.equal(findRow("重做"), "Ctrl+Shift+Z");
  assert.equal(findRow("适应内容 / 选区"), "Shift+1 / Shift+2");
  assert.equal(findRow("删除选中节点或连线"), "Delete / Backspace");
  assert.equal(findRow("平移画布"), "滚动 / 空格＋拖动");
  assert.equal(new Set(helpRowsZh.map(([name]) => name)).size, helpRowsZh.length);

  await page.keyboard.press("Escape");
  await page.locator(".cw-help").waitFor({ state: "hidden" });
  await page.evaluate(() => localStorage.setItem("opendirector.locale.v1", "en-US"));
  await page.reload();
  await page.getByText("Saved on this device", { exact: true }).waitFor();
  await page.getByRole("button", { name: "Help", exact: true }).click();
  const helpRowsEn = await helpRows(page);
  const findEnglishRow = (label) =>
    helpRowsEn.find(([name]) => name === label)?.[1];
  assert.equal(findEnglishRow("New canvas project"), undefined);
  assert.equal(findEnglishRow("Switch project"), undefined);
  assert.equal(findEnglishRow("Settings"), undefined);
  assert.equal(findEnglishRow("Chat with AI"), undefined);
  assert.equal(findEnglishRow("Undo"), "Ctrl+Z");
  assert.equal(findEnglishRow("Fit content / selection"), "Shift+1 / Shift+2");
  assert.equal(findEnglishRow("Delete selected nodes or connections"), "Delete / Backspace");
  assert.equal(findEnglishRow("Pan canvas"), "Scroll / Space + drag");
  await page.keyboard.press("Escape");
  await page.locator(".cw-help").waitFor({ state: "hidden" });

  const composer = page
    .locator("#canvas-assistant .cw-chat-reference-editor[contenteditable=true]")
    .first();
  await composer.waitFor();
  await composer.evaluate((element) => element.focus());
  assert.equal(
    await page.evaluate(() =>
      document.activeElement?.classList.contains("cw-chat-reference-editor"),
    ),
    true,
  );
  await page.keyboard.press("Control+,");
  await page.waitForTimeout(300);
  assert.equal(await page.locator("dialog#settings-dialog[open]").count(), 0);
  assert.equal(
    await page.evaluate(() =>
      document.activeElement?.classList.contains("cw-chat-reference-editor"),
    ),
    true,
  );
  const projectCount = async () => (await call("/api/creation/projects")).projects.length;
  const projectsBefore = await projectCount();
  await page.keyboard.press("Control+n");
  await page.waitForTimeout(300);
  assert.equal(await projectCount(), projectsBefore);
  assert.equal(await page.locator(".cw-project-name-editor input").count(), 0);

  await page.locator(".cw-chat-button").click();
  await page.locator("#canvas-assistant").waitFor({ state: "hidden" });
  await page.keyboard.press("Control+j");
  await page.waitForTimeout(300);
  assert.equal(await page.locator("#canvas-assistant").isVisible(), false);

  assert.deepEqual(errors, []);
  await page.close();

  const desktopContext = await browser.newContext({
    locale: "zh-CN",
    viewport: { width: 1500, height: 1000 },
  });
  const desktopPage = await desktopContext.newPage();
  const desktopErrors = [];
  desktopPage.on("pageerror", (error) => desktopErrors.push(error.message));
  await desktopPage.addInitScript(() => {
    Object.defineProperty(navigator, "platform", { value: "Win32" });
    window.opendirectorDesktop = {
      setLocale() {},
      registerSession() {},
      setExporting() {},
    };
    localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
    localStorage.setItem("opendirector.desktop.sidebar.v1", "closed");
    const mark = () => {
      document.documentElement.dataset.desktopChrome = "";
      document.documentElement.dataset.desktopPlatform = "win32";
    };
    if (document.documentElement) mark();
    else document.addEventListener("readystatechange", mark, { once: true });
  });
  desktopPage.setDefaultTimeout(15000);
  await desktopPage.goto(`${base}/ai-tool/ai-canvas/${desktopProjectId}`);
  await desktopPage.getByText("已保存到本机", { exact: true }).waitFor();
  assert.equal(
    await desktopPage
      .locator(".od-sidebar-search-toggle")
      .getAttribute("aria-keyshortcuts"),
    "Control+K Meta+K",
  );
  await desktopPage.keyboard.press("Control+k");
  await desktopPage.waitForFunction(
    () => document.activeElement === document.querySelector(".od-sidebar-search"),
    null,
    { timeout: 15000 },
  );
  assert.equal(await desktopPage.locator(".cw-project-dropdown").count(), 0);
  await desktopPage.keyboard.type("Short");
  assert.equal(
    await desktopPage.locator(".od-sidebar-search").inputValue(),
    "Short",
  );
  await desktopPage.evaluate(() => document.activeElement?.blur());
  await desktopPage.keyboard.press("Control+k");
  await desktopPage.waitForFunction(
    () => document.activeElement === document.querySelector(".od-sidebar-search"),
    null,
    { timeout: 15000 },
  );
  assert.equal(
    await desktopPage.locator(".od-sidebar-search").inputValue(),
    "Short",
  );
  const desktopChevron = desktopPage.locator("button.cw-project-chevron");
  assert.equal(await desktopChevron.getAttribute("aria-keyshortcuts"), null);
  assert.equal(await desktopChevron.getAttribute("title"), "切换项目");

  const desktopCount = async () => (await call("/api/creation/projects")).projects.length;
  const desktopBefore = await desktopCount();
  await desktopPage.keyboard.press("Control+n");
  const nameEditor = desktopPage.locator(".cw-project-name-editor input");
  await nameEditor.waitFor();
  assert.equal(await desktopCount(), desktopBefore + 1);
  await nameEditor.press("Enter");

  const desktopComposer = desktopPage
    .locator("#canvas-assistant .cw-chat-reference-editor[contenteditable=true]")
    .first();
  await desktopComposer.click();
  await desktopPage.keyboard.press("Control+k");
  await desktopPage.waitForFunction(
    () => document.activeElement === document.querySelector(".od-sidebar-search"),
    null,
    { timeout: 15000 },
  );
  assert.equal(await desktopPage.locator(".cw-project-dropdown").count(), 0);
  await desktopPage.evaluate(() => document.activeElement?.blur());
  await desktopPage
    .locator(".react-flow__pane")
    .click({ position: { x: 500, y: 400 } });
  await desktopPage.keyboard.press("?");
  await desktopPage.locator(".cw-help").waitFor();
  await desktopPage.keyboard.press("Escape");
  await desktopPage.locator(".cw-help").waitFor({ state: "hidden" });
  await desktopPage.keyboard.press("h");
  assert.equal(
    await desktopPage
      .getByRole("button", { name: "切换到选择工具", exact: true })
      .count(),
    1,
    "h switches the canvas to the hand tool",
  );
  await desktopPage.keyboard.press("v");

  await desktopPage.locator(".cw-zoom-button").click();
  const zoomHints = desktopPage.locator(".cw-zoom-menu kbd");
  await zoomHints.first().waitFor();
  assert.deepEqual(await zoomHints.allInnerTexts(), ["Shift+1", "Shift+2"]);
  await desktopPage.locator(".cw-zoom-button").click();

  await addCanvasNode(desktopPage, "文本");
  const contextNode = desktopPage.locator(".react-flow__node").last();
  await contextNode.waitFor();
  await contextNode.click({ button: "right" });
  const contextHints = desktopPage.locator(".cw-context-menu kbd");
  await contextHints.first().waitFor();
  assert.deepEqual(await contextHints.allInnerTexts(), [
    "Ctrl+C", "Ctrl+X", "Ctrl+V", "Ctrl+D", "Ctrl+G", "Ctrl+Shift+G", "Delete",
  ]);
  await desktopPage.keyboard.press("Escape");
  await desktopPage.locator(".cw-context-menu").waitFor({ state: "hidden" });

  const desktopAssistant = desktopPage.locator("#canvas-assistant");
  await desktopPage.keyboard.press("Control+,");
  const settingsDialog = desktopPage.locator("dialog#settings-dialog[open]");
  await settingsDialog.waitFor();
  const assistantOpen = await desktopAssistant.isVisible();
  await desktopPage.keyboard.press("Control+j");
  await desktopPage.waitForTimeout(300);
  assert.equal(await desktopAssistant.isVisible(), assistantOpen);
  await desktopPage.keyboard.press("Escape");
  await settingsDialog.waitFor({ state: "hidden" });
  await desktopPage.keyboard.press("Control+j");
  await desktopAssistant.waitFor({
    state: assistantOpen ? "hidden" : "visible",
  });
  await desktopPage.keyboard.press("Control+j");
  await desktopAssistant.waitFor({
    state: assistantOpen ? "visible" : "hidden",
  });

  await desktopPage.getByRole("button", { name: "使用帮助", exact: true }).click();
  const desktopRows = await helpRows(desktopPage);
  const findDesktopRow = (label) => desktopRows.find(([name]) => name === label)?.[1];
  assert.equal(findDesktopRow("新建画布项目"), "Ctrl+N");
  assert.equal(findDesktopRow("切换项目"), "Ctrl+K");
  assert.equal(findDesktopRow("设置"), "Ctrl+,");
  assert.equal(findDesktopRow("与 AI 对话"), "Ctrl+J");
  assert.equal(findDesktopRow("撤销"), "Ctrl+Z");
  assert.equal(findDesktopRow("适应内容 / 选区"), "Shift+1 / Shift+2");
  assert.equal(findDesktopRow("删除选中节点或连线"), "Delete / Backspace");
  await desktopPage.keyboard.press("Escape");
  await desktopPage.locator(".cw-help").waitFor({ state: "hidden" });

  assert.deepEqual(desktopErrors, []);
  await desktopContext.close();

  const linuxShellContext = await browser.newContext({
    locale: "zh-CN",
    viewport: { width: 1500, height: 1000 },
  });
  const linuxShellPage = await linuxShellContext.newPage();
  await linuxShellPage.addInitScript(() => {
    window.opendirectorDesktop = {
      setLocale() {},
      registerSession() {},
      setExporting() {},
    };
    localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
    localStorage.setItem("opendirector.desktop.sidebar.v1", "open");
  });
  linuxShellPage.setDefaultTimeout(15000);
  await linuxShellPage.goto(`${base}/ai-tool/ai-canvas/${desktopProjectId}`);
  await linuxShellPage.getByText("已保存到本机", { exact: true }).waitFor();
  const linuxSearchToggle = linuxShellPage.locator(".od-sidebar-search-toggle");
  assert.equal(await linuxSearchToggle.getAttribute("aria-keyshortcuts"), null);
  assert.doesNotMatch(await linuxSearchToggle.getAttribute("title"), /Ctrl\+K/);
  assert.equal(await linuxShellPage.locator(".od-sidebar-create-shortcut").count(), 0);
  await linuxShellPage.keyboard.press("Control+k");
  await linuxShellPage.waitForTimeout(300);
  assert.equal(
    await linuxShellPage.evaluate(() => document.activeElement === document.querySelector(".od-sidebar-search")),
    false,
  );
  await linuxShellContext.close();
} finally {
  await browser.close();
}
