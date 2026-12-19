/** Text cards: Markdown, native editing buffers, fullscreen handoff and resize commits. */
import assert from "node:assert/strict";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { launchBrowser } from "../engine.mjs";

const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
const headers = { "X-OpenDirector-Request": "1" };
const health = await fetch(`${base}/api/creation-test-health`, { headers });
assert.equal(health.ok, true, "Requires isolated creation_server.py and Vite");
assert.equal((await health.json()).isolated, true);
const browser = await launchBrowser();
async function checkTextNode(resizeZoom) {
  const page = await browser.newPage({ locale: "en-US", viewport: { width: 1500, height: 1000 } });
  page.setDefaultTimeout(15000);
  await page.addInitScript(() => {
    localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
    localStorage.setItem("opendirector.locale.v1", "en-US");
  });
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const bootstrap = (url) => url.origin === new URL(base).origin && url.pathname === "/";
  await page.route(bootstrap, (route) => route.fulfill({ contentType: "text/html", body: "<html></html>" }));
  await page.goto(base);
  const fixture = await page.evaluate(async (zoom) => {
    const { createDocument, createNode } = await import("/src/features/providers/model.ts");
    const { importWorkspaceDocument } = await import("/src/backend/workspace.ts");
    const { releaseBackendProject } = await import("/src/backend/projects.ts");
    const markdown = '# Heading 标题\n\n- **Bold** and *italic*\n\n> Quote\n\n[External](https://example.com)\n\n```js\nconst x = `hello`;\n```\n\n| A | B |\n| - | - |\n| x | y |\n' + "\nParagraph 中文\n".repeat(80);
    const node = createNode("text", { x: 180, y: 120 }, { title: "Markdown notes", text: markdown });
    node.width = node.height = 300;
    const saved = await importWorkspaceDocument({
      ...createDocument("Text regression " + crypto.randomUUID().slice(0, 8)),
      nodes: [node], viewport: { x: 0, y: 0, zoom },
    });
    (await import("/src/backend/creationClient.ts")).creationClient(saved.id).close();
    await releaseBackendProject();
    return { id: saved.id, itemId: node.id, markdown };
  }, resizeZoom);
  await page.unroute(bootstrap);
  await page.goto(`${base}/ai-tool/ai-canvas/${fixture.id}`);
  const node = page.locator(`.react-flow__node[data-id="${fixture.itemId}"]`);
  await node.waitFor();
  const readItem = async () => {
    const response = await page.request.get(`${base}/api/creation/projects/${fixture.id}`, { headers });
    assert.equal(response.status(), 200);
    return (await response.json()).canvasItems.find((item) => item.id === fixture.itemId);
  };
  const waitItem = async (predicate) => {
    for (let i = 0; i < 80; i++) {
      const item = await readItem();
      if (await predicate(item)) return item;
      await page.waitForTimeout(100);
    }
    throw Error("Persisted text item did not reach the expected state");
  };
  const coherentCodeBlock = async (surface) => {
    const header = surface.locator('[data-streamdown="code-block-header"]');
    assert.equal(await header.count(), 1, "Fixture has a fenced language header");
    assert.equal(await header.isVisible(), false, "Language identifier must not float above the code");
    assert.equal(await surface.locator("pre code").textContent(), "const x = `hello`;");
  };
  const display = node.locator(".cw-text-display");
  await display.locator("h1").waitFor();
  for (const tag of ["ul", "blockquote", "[data-streamdown=strong]", "em", "[data-streamdown=link]", "pre", "table"]) {
    assert.equal(await display.locator(tag).count(), 1, tag);
  }
  await coherentCodeBlock(display);
  const viewport = await page.locator(".react-flow__viewport").getAttribute("style");
  await display.hover();
  await page.mouse.wheel(0, 250);
  await page.waitForTimeout(100);
  assert.equal(await page.locator(".react-flow__viewport").getAttribute("style"), viewport, "Text scrolling keeps zoom");
  await display.evaluate((element) => { element.scrollTop = 0; });

  // An unselected card's bottom-right corner starts a drag, not a resize.
  await page.locator(".react-flow__pane").click({ position: { x: 20, y: 80 } });
  await page.mouse.move(10, 10);
  const handle = node.locator(".cw-text-resize");
  assert.equal((await node.getAttribute("class")).includes("selected"), false);
  assert.equal(await handle.count(), 0, "Unselected, unhovered cards have no grip");
  const beforeDrag = await readItem();
  const corner = await node.boundingBox();
  await page.mouse.move(corner.x + corner.width - 5, corner.y + corner.height - 5);
  assert.equal(await handle.count(), 0, "Hovering an unselected corner keeps it draggable");
  await page.mouse.down();
  await page.mouse.move(corner.x + corner.width + 35, corner.y + corner.height + 20, { steps: 10 });
  await page.mouse.up();
  const dragged = await waitItem((item) => item.position.x !== beforeDrag.position.x);
  assert.deepEqual([dragged.width, dragged.height], [beforeDrag.width, beforeDrag.height]);
  await handle.waitFor();
  const before = await readItem();
  let writes = 0;
  page.on("request", (request) => {
    if (request.method() === "POST" && request.url().endsWith("/commands")) writes++;
  });
  const grip = await handle.boundingBox();
  await page.mouse.move(grip.x + grip.width / 2, grip.y + grip.height / 2);
  await page.mouse.down();
  const resizingViewport = await page.locator(".react-flow__viewport").evaluate((element) => ({
    transform: element.style.transform, zoom: Number(element.style.transform.match(/scale\(([^)]+)\)/)[1]),
  }));
  const workspace = page.locator(".cw-workspace");
  assert.equal(await workspace.getAttribute("data-canvas-interacting"), "true");
  await page.mouse.move(grip.x + grip.width / 2 + 130, grip.y + grip.height / 2 + 65, { steps: 12 });
  await page.waitForTimeout(650);
  assert.equal(await page.locator(".react-flow__viewport").evaluate((element) => element.style.transform),
    resizingViewport.transform, "Viewport must stay unchanged while the resize pointer is held");
  assert.equal(writes, 0, "No persistence during resize");
  await page.mouse.up();
  assert.equal(await workspace.getAttribute("data-canvas-interacting"), "false");
  const resized = await waitItem((item) => item.width !== before.width && item.height !== before.height);
  console.log("Resize geometry", { resizeZoom, zoom: resizingViewport.zoom, before: [before.width, before.height],
    after: [resized.width, resized.height], expected: [before.width + 130 / resizingViewport.zoom, before.height + 65 / resizingViewport.zoom] });
  // XYFlow rounds canvas dimensions to whole units; allow at most one unit.
  assert.ok(Math.abs(resized.width - (before.width + 130 / resizingViewport.zoom)) <= 1, "Width equals screen delta / zoom");
  assert.ok(Math.abs(resized.height - (before.height + 65 / resizingViewport.zoom)) <= 1, "Height equals screen delta / zoom");
  assert.equal(resized.binding.objectRef.assetId, before.binding.objectRef.assetId, "Resize preserves source");
  assert.equal(writes, 1, "One write after releasing the resize grip");
  console.log("Resize persisted", { before: [before.width, before.height], after: [resized.width, resized.height], writes });
  const modifier = process.platform === "darwin" ? "Meta" : "Control";
  await page.locator(".cw-workspace").focus();
  await page.keyboard.press(`${modifier}+z`);
  await waitItem((item) => item.width === before.width && item.height === before.height);
  await page.keyboard.press(`${modifier}+Shift+z`);
  await waitItem((item) => item.width === resized.width && item.height === resized.height);

  // Normal selection can still fit before the next resize begins.
  await page.locator(".react-flow__pane").click({ position: { x: 20, y: 80 } });
  const fitBox = await node.boundingBox();
  const canvas = await page.locator(".react-flow__pane").boundingBox();
  const panStart = { x: canvas.x + canvas.width / 2, y: canvas.y + canvas.height * 0.8 };
  await page.mouse.move(panStart.x, panStart.y);
  await page.mouse.down({ button: "middle" });
  await page.mouse.move(panStart.x + canvas.x + 100 - fitBox.x,
    panStart.y + canvas.y + 140 - fitBox.y, { steps: 8 });
  await page.mouse.up({ button: "middle" });
  const beforeFit = await page.locator(".react-flow__viewport").evaluate((element) => element.style.transform);
  await node.click({ position: { x: Math.floor(fitBox.width * 0.75), y: 40 } });
  await page.waitForFunction((transform) => document.querySelector(".react-flow__viewport").style.transform !== transform, beforeFit);

  for (const interruption of ["Escape", "pointercancel"]) {
    await workspace.focus();
    const cancelWrites = writes;
    const cancelGrip = await handle.boundingBox();
    await page.mouse.move(cancelGrip.x + cancelGrip.width / 2, cancelGrip.y + cancelGrip.height / 2);
    await page.mouse.down();
    assert.equal(await workspace.getAttribute("data-canvas-interacting"), "true");
    const cancelViewport = await page.locator(".react-flow__viewport").evaluate((element) => element.style.transform);
    await page.mouse.move(cancelGrip.x + 60, cancelGrip.y + 40, { steps: 4 });
    await page.waitForTimeout(200);
    assert.equal(await page.locator(".react-flow__viewport").evaluate((element) => element.style.transform), cancelViewport,
      "Grabbing the grip stops a selection fit already in progress");
    if (interruption === "Escape") await page.keyboard.press("Escape");
    else await page.evaluate(() => window.dispatchEvent(new PointerEvent("pointercancel", { pointerId: 1, bubbles: true })));
    assert.equal(await workspace.getAttribute("data-canvas-interacting"), "false", `${interruption} releases the guard`);
    await page.mouse.move(cancelGrip.x + 90, cancelGrip.y + 70, { steps: 4 });
    await page.mouse.up();
    await page.waitForTimeout(650);
    const cancelled = await readItem();
    assert.deepEqual([cancelled.width, cancelled.height], [resized.width, resized.height], `${interruption} discards transient dimensions`);
    assert.equal(writes, cancelWrites, `${interruption} neither saves nor leaves a pending history transaction`);
    await page.getByRole("button", { name: "Expand editor", exact: true }).waitFor();
    assert.equal(await page.locator(".cw-composer-dock").getAttribute("data-interacting"), "false");
    await page.keyboard.press(`${modifier}+z`);
    await waitItem((item) => item.width === before.width && item.height === before.height);
    await page.keyboard.press(`${modifier}+Shift+z`);
    await waitItem((item) => item.width === resized.width && item.height === resized.height);
  }

  // Clamping at the minimum lets the pointer leave the grip before release.
  const outsideWrites = writes;
  const outsideGrip = await handle.boundingBox();
  const outsideNode = await node.boundingBox();
  await page.mouse.move(outsideGrip.x + outsideGrip.width / 2, outsideGrip.y + outsideGrip.height / 2);
  await page.mouse.down();
  await page.mouse.move(outsideNode.x - 20, outsideNode.y - 20, { steps: 10 });
  assert.equal(await page.evaluate(({ x, y }) => Boolean(document.elementFromPoint(x, y)?.closest(".cw-text-resize")),
    { x: outsideNode.x - 20, y: outsideNode.y - 20 }), false, "Release target is outside the grip");
  await page.waitForTimeout(650);
  assert.equal(writes, outsideWrites);
  await page.mouse.up();
  assert.equal(await workspace.getAttribute("data-canvas-interacting"), "false");
  await waitItem((item) => item.width < resized.width && item.height < resized.height);
  assert.equal(writes, outsideWrites + 1, "Outside release commits once");
  await page.keyboard.press(`${modifier}+z`);
  await waitItem((item) => item.width === resized.width && item.height === resized.height);
  console.log("Selection fitting, Escape/pointercancel, outside release and resumed controls passed", resizeZoom);
  await page.screenshot({ path: join(tmpdir(), "issue336-canvas-en.png") });

  await display.dblclick({ position: { x: 60, y: 35 } });
  const inline = node.locator(".cw-text-editor");
  await inline.waitFor();
  // A native composition buffer can be ahead of the document during a rerender.
  const composing = fixture.markdown + "\n输入中的草稿";
  await inline.evaluate((element, value) => {
    element.dispatchEvent(new CompositionEvent("compositionstart", { bubbles: true }));
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value").set.call(element, value);
    element.setSelectionRange(value.length, value.length);
    element.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", isComposing: true, bubbles: true }));
  }, composing);
  await page.mouse.move(10, 10);
  await inline.hover();
  await page.waitForTimeout(100);
  assert.equal(await inline.inputValue(), composing, "Rerender must not rewrite an inline composition buffer");
  assert.equal(await inline.evaluate((element) => document.activeElement === element), true);
  await inline.evaluate((element) => {
    element.dispatchEvent(new CompositionEvent("compositionend", { bubbles: true }));
    element.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText" }));
    element.setSelectionRange(2, 9, "backward");
    element.dispatchEvent(new Event("select", { bubbles: true }));
  });
  await page.getByRole("button", { name: "Expand editor", exact: true }).click();
  const win = page.locator(".cw-text-window");
  await win.waitFor();
  const editor = win.locator("textarea");
  const state = (area) => area.evaluate((element) => ({
    text: element.value, range: [element.selectionStart, element.selectionEnd, element.selectionDirection],
    scrollTop: element.scrollTop,
  }));
  assert.deepEqual((await state(editor)).range, [2, 9, "backward"]);
  assert.equal(await editor.inputValue(), composing);
  const windowBox = await win.boundingBox();
  assert.deepEqual([windowBox.width, windowBox.height], [1500, 1000]);
  await page.getByRole("button", { name: "Preview", exact: true }).click();
  await win.locator("table").waitFor();
  await coherentCodeBlock(win);
  const beforeLink = page.url();
  await win.locator("[data-streamdown=link]").click();
  await win.getByRole("dialog", { name: "Open external link" }).waitFor();
  assert.equal(page.url(), beforeLink);
  await page.keyboard.press("Escape");
  await page.waitForTimeout(220);
  await page.screenshot({ path: join(tmpdir(), "issue336-fullscreen-en.png") });
  await page.getByRole("button", { name: "Edit source", exact: true }).click();
  assert.deepEqual((await state(editor)).range, [2, 9, "backward"]);
  await editor.evaluate((element) => element.setSelectionRange(element.value.length, element.value.length));
  await editor.press("Enter");
  await page.keyboard.insertText("全屏输入保留光标和滚动 — edited in fullscreen");
  await editor.evaluate((element) => {
    element.setSelectionRange(2, 9, "backward");
    element.dispatchEvent(new Event("select", { bubbles: true }));
    element.scrollTop = 180;
    element.dispatchEvent(new Event("scroll", { bubbles: true }));
  });
  const edited = await state(editor);
  assert.ok(edited.text.includes("全屏输入保留光标和滚动"));
  assert.equal(edited.scrollTop, 180, "Fixture scrolls in fullscreen as well as inline");
  await page.getByRole("button", { name: "Done", exact: true }).click();
  await inline.waitFor();
  assert.deepEqual(await state(inline), edited, "Fullscreen handoff keeps typed CJK, selection and scroll");
  assert.equal(await inline.evaluate((element) => document.activeElement === element), true);
  assert.ok((await node.getAttribute("class")).includes("selected"));
  const changed = await waitItem(async (item) => {
    const content = await page.request.get(`${base}/api/creation/projects/${fixture.id}/assets/${item.binding.objectRef.assetId}/content`, { headers });
    return await content.text() === edited.text;
  });
  await inline.press("Escape");
  await page.reload();
  await node.locator("h1").waitFor();
  const reopened = await readItem();
  assert.deepEqual([reopened.width, reopened.height], [resized.width, resized.height]);
  const content = await page.request.get(`${base}/api/creation/projects/${fixture.id}/assets/${changed.binding.objectRef.assetId}/content`, { headers });
  assert.equal(await content.text(), edited.text);
  console.log("Markdown code blocks, uncontrolled composition, fullscreen text/range/scroll, undo and reopen passed");

  await page.evaluate(async ({ id, itemId }) => {
    const { creationClient, objectVersion } = await import("/src/backend/creationClient.ts");
    const client = creationClient(id);
    if (!client.snapshot) await client.refresh();
    const item = client.snapshot.canvasItems.find((item) => item.id === itemId);
    await client.command("canvas.update", { itemId, locked: true }, [objectVersion("canvas_item", item)]);
  }, fixture);
  await node.click();
  await handle.waitFor({ state: "detached" });
  assert.equal(await handle.count(), 0, "Selected locked cards have no resize grip");
  await display.dblclick({ position: { x: 60, y: 35 } });
  assert.equal(await inline.count(), 0, "Locked card rejects source editing");
  await page.getByRole("button", { name: "Expand editor", exact: true }).click();
  await editor.waitFor();
  assert.equal(await editor.getAttribute("readonly"), "");
  await page.getByRole("button", { name: "Done", exact: true }).click();
  await page.getByRole("button", { name: "中文", exact: true }).click();
  await node.click();
  await page.getByRole("button", { name: "展开编辑", exact: true }).click();
  await page.getByRole("button", { name: "预览", exact: true }).click();
  await win.locator("table").waitFor();
  await coherentCodeBlock(win);
  await page.waitForTimeout(220);
  await page.screenshot({ path: join(tmpdir(), "issue336-fullscreen-zh.png") });
  assert.deepEqual(errors, []);
  console.log("Unselected corner drag, locked surfaces and both locales passed", fixture.id);
  console.log("Screenshots:", ["issue336-canvas-en.png", "issue336-fullscreen-en.png", "issue336-fullscreen-zh.png"].map((name) => join(tmpdir(), name)));
  await page.close();
}
async function checkScreenplay() {
  const page = await browser.newPage({ locale: "en-US", viewport: { width: 1440, height: 900 } });
  page.setDefaultTimeout(12000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.addInitScript(() => {
    localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
    localStorage.setItem("opendirector.locale.v1", "en-US");
  });
  const id = crypto.randomUUID();
  const url = base + "/api/creation/projects/" + id;
  const created = await page.request.post(url + "/commands", { headers, data: {
    commandId: crypto.randomUUID(), projectId: id, type: "project.create", payload: { name: "Screenplay " + id.slice(0, 8) },
  }});
  assert.ok(created.ok());
  await page.goto(base + "/ai-tool/ai-canvas/" + id);
  const button = (name) => page.getByRole("button", { name, exact: true });
  const original = "# 末班车\n\n```INT. NIGHT```\n\n    ```\n\n## 场1 夜 内 候车厅\n出场：林夏、陈舟\n△ 林夏抹开玻璃窗上的雾。\n林夏（轻声）：你听，火车来了。\n陈舟：再等一班吧。\n\n## 场2 夜 外 站台\n出场：林夏\n△ 广播声响起。\n广播（VO）：请旅客上车。\n△ 林夏跳上车，转身贴着玻璃望向站台。\n林夏：别忘了给我写信。\n△ 车门合上。";
  await page.getByLabel("Choose local asset files", { exact: true }).setInputFiles({
    name: "Last train.txt", mimeType: "text/plain", buffer: Buffer.from("Two friends part ways at the station."),
  });
  const chat = page.locator(".cw-assistant-panel .cw-chat-reference-editor");
  const reopenAssistant = async () => {
    await page.locator(".cw-text-display").click();
    await button("Expand editor").click();
    await button("Script").click();
    await button("Script assistant").click();
    await page.locator("[data-pending-references] summary").click();
  };
  await reopenAssistant();
  const checkSkill = async (language, otherLanguage) => {
    await page.locator(".cw-assistant-panel .cw-skill-trigger").click();
    const option = page.locator(".cw-skill-options [role=option]").filter({ hasText: "screenplay" });
    const description = option.locator("small");
    const text = await description.innerText();
    assert.match(text, language);
    assert.doesNotMatch(text, otherLanguage);
    assert.equal(await description.getAttribute("title"), text);
    await page.locator(".cw-assistant-panel .cw-skill-trigger").click();
  };
  const undo = process.platform === "darwin" ? "Meta+z" : "Control+z";
  const chip = chat.locator("[data-reference]");
  await button("Adapt to script").click();
  await chip.waitFor();
  assert.match(await chat.innerText(), /same text node/);
  const premise = JSON.parse(await chip.getAttribute("data-reference"));
  await chat.press(undo);
  await chip.waitFor({ state: "detached" });
  assert.doesNotMatch(await chat.innerText(), /same text node/);
  await reopenAssistant();
  await button("Adapt to script").waitFor();
  await chat.click();
  await chip.waitFor();
  const existing = await chip.getAttribute("data-reference");
  assert.equal(JSON.parse(existing).nodeId, premise.nodeId);
  for (const [action, prompt] of [["Adapt to script", /same text node/], ["Review script", /chat only/]]) {
    await reopenAssistant();
    await button("Adapt to script").waitFor();
    await button("Review script").waitFor();
    assert.equal(await page.locator(".cw-pending-reference").count(), 0);
    if (action === "Adapt to script") await page.screenshot({ path: join(tmpdir(), "od-script-reuse.png") });
    await button(action).click();
    await chat.getByText(prompt).waitFor();
    assert.equal(await chip.count(), 1);
    assert.equal(await chip.getAttribute("data-reference"), existing);
    await chat.press(undo);
    assert.doesNotMatch(await chat.innerText(), prompt);
    assert.equal(await chip.getAttribute("data-reference"), existing);
  }
  await checkSkill(/preview.*storyboard.*shot list.*sound.*screenplay/i, /[\p{Script=Han}]/u);
  await page.evaluate(async ({ id, premise, original }) => {
    const { creationClient, objectVersion } = await import("/src/backend/creationClient.ts");
    const client = creationClient(id);
    await client.refresh();
    const item = client.snapshot.canvasItems.find(item => item.id === premise.nodeId);
    const asset = await client.writeText("Last train.md", original, item.binding.objectRef);
    await client.command("canvas.materialize", { itemId: item.id, asset }, [objectVersion("canvas_item", item)]);
  }, { id, premise, original });
  const card = page.locator(".cw-script-card");
  await card.waitFor();
  await card.click();
  await button("Expand editor").click();
  await button("Script assistant").click();
  await page.locator("[data-pending-references] summary").click();
  await button("Adapt to script").click();
  await button("Update reference and continue").click();
  await chat.getByText(/same text node/).waitFor();
  assert.notEqual(JSON.parse(await chip.getAttribute("data-reference")).assetId, premise.assetId);
  await chat.press(undo);
  assert.equal(await chip.getAttribute("data-reference"), existing);
  assert.doesNotMatch(await chat.innerText(), /same text node/);
  await chat.press(undo);
  await chip.waitFor({ state: "detached" });
  assert.match(await card.innerText(), /2 scenes/);
  await card.click();
  await button("Expand editor").click();
  const win = page.locator(".cw-text-window");
  await win.locator(".cw-script").waitFor();
  assert.equal(await win.locator(".cw-script-dialogue").count(), 3);
  assert.doesNotMatch(await win.innerText(), /Speakers missing.*广播/);
  assert.equal(await win.locator(".cw-script-direction").innerText(), "广播（VO）：请旅客上车。");
  assert.equal(await win.locator(".cw-script-roster button").count(), 2);
  await page.screenshot({ path: join(tmpdir(), "od-script-en.png") });
  const filter = win.locator(".cw-script-roster").getByRole("button", { name: "陈舟" });
  await filter.click();
  assert.equal(await win.locator("section").count(), 1);
  assert.equal(await win.locator("[data-highlight]").count(), 1);
  await filter.click();
  await button("Edit scene").last().click();
  const editor = win.locator("textarea");
  assert.equal(await editor.evaluate(el => el.value.slice(el.selectionStart, el.selectionEnd)), original.slice(original.indexOf("## 场2")));
  await button("Script").click();
  await button("Add scene").click();
  assert.ok((await editor.inputValue()).startsWith(original + "\n\n## Scene 3 "));
  const ending = "## 场3 黎明 外 站台\n出场：陈舟\n△ 陈舟收起另一张车票。\n陈舟（OS）：明天见。";
  await page.keyboard.insertText(ending);
  const expected = original + "\n\n" + ending;
  assert.equal(await editor.inputValue(), expected);
  await button("Done").click();
  await page.locator(".cw-text-editor").press("Escape");
  await button("中文").click();
  await card.click();
  await button("展开编辑").click();
  await win.getByText("3 场", { exact: true }).waitFor();
  await page.screenshot({ path: join(tmpdir(), "od-script-zh.png") });
  await page.setViewportSize({ width: 390, height: 540 });
  await win.getByRole("button", { name: "场3 黎明 外 站台" }).click();
  assert.ok(await win.locator(".cw-script-pages").evaluate(el => el.scrollTop > 0 && el.scrollWidth <= el.clientWidth));
  assert.ok(await win.evaluate(el => el.scrollWidth <= el.clientWidth));
  await page.screenshot({ path: join(tmpdir(), "od-script-narrow.png") });
  await button("编辑本场").last().click();
  const position = await editor.evaluate(el => ({
    text: el.value.slice(el.selectionStart, el.selectionEnd), scroll: el.scrollTop,
    height: el.clientHeight, content: el.scrollHeight, lineHeight: getComputedStyle(el).lineHeight,
  }));
  assert.equal(position.text, ending);
  assert.ok(position.content > position.height && position.scroll > 0, JSON.stringify(position));
  await button("剧本").click();
  await page.setViewportSize({ width: 1440, height: 900 });
  await button("剧本助手").click();
  await page.locator("[data-pending-references] summary").click();
  await button("审稿").click();
  await chat.locator("[data-reference]").waitFor();
  assert.match(await chat.innerText(), /审阅引用的剧本/);
  await checkSkill(/预览.*分镜.*分镜表.*声音.*剧本/, /[a-z]/i);
  const ref = JSON.parse(await chat.locator("[data-reference]").getAttribute("data-reference"));
  const project = await (await page.request.get(url, { headers })).json();
  assert.equal(ref.nodeId, premise.nodeId);
  assert.notEqual(ref.assetId, premise.assetId);
  assert.equal(ref.nodeId, project.canvasItems.find(item => item.kind === "text").id);
  const saved = await page.request.get(url + "/assets/" + ref.assetId + "/content", { headers });
  assert.equal(await saved.text(), expected);
  assert.equal(project.jobs.length, 0);
  await page.screenshot({ path: join(tmpdir(), "od-script-chat.png") });
  await page.evaluate(async ({ id, itemId }) => {
    const { creationClient, objectVersion } = await import("/src/backend/creationClient.ts");
    const client = creationClient(id);
    await client.refresh();
    const item = client.snapshot.canvasItems.find(node => node.id === itemId);
    await client.command("canvas.update", { itemId, locked: true }, [objectVersion("canvas_item", item)]);
  }, { id, itemId: ref.nodeId });
  await card.click();
  await button("展开编辑").click();
  await win.locator(".cw-text-window-locked").waitFor();
  assert.equal(await button("编辑本场").count(), 0);
  assert.equal(await button("添加一场").count(), 0);
  await button("剧本助手").click();
  await page.locator("[data-pending-references] summary").click();
  await button("审稿").waitFor();
  assert.equal(await button("改成剧本").count(), 0);
  assert.deepEqual(errors, []);
  await page.close();
  console.log("Screenplay views, selection, bilingual editing and saved chat reference passed");
}
try {
  await checkScreenplay();
  for (const zoom of [0.8, 1.3]) await checkTextNode(zoom);
} finally {
  await browser.close();
}
