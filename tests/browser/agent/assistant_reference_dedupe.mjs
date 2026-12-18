import assert from "node:assert/strict";
import { launchBrowser } from "../engine.mjs";
const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
const api = process.env.CREATION_API_URL ?? "http://127.0.0.1:8019";
const headers = { "X-OpenDirector-Request": "1", "Content-Type": "application/json" };
async function call(path, body) {
  const response = await fetch(api + path, { headers, ...(body ? { method: "POST", body: JSON.stringify(body) } : {}) });
  assert.ok(response.ok, await response.clone().text());
  return response.json();
}
assert.equal((await call("/api/creation-test-health")).isolated, true);
const browser = await launchBrowser();
const page = await browser.newPage({ locale: "en-US", viewport: { width: 1600, height: 1000 } });
await page.addInitScript(() => {
  localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
  localStorage.setItem("opendirector.theme.v1", "light");
});
page.setDefaultTimeout(15000);
const projectId = crypto.randomUUID();
async function arrange(imageIds) {
  await page.evaluate(async ({ pid, ids }) => {
    const { creationClient, objectVersion } = await import("/src/backend/creationClient.ts");
    const client = creationClient(pid);
    await client.refresh();
    await client.command(
      "canvas.move",
      { items: client.snapshot.canvasItems.map((item) => ({
          itemId: item.id,
          position: ids.includes(item.id)
            ? { x: 150 + Math.max(0, ids.indexOf(item.id)) * 300, y: 150 }
            : { x: 150, y: 650 },
        })) },
      client.snapshot.canvasItems.map((item) => objectVersion("canvas_item", item)),
    );
  }, { pid: projectId, ids: imageIds });
  await page.locator(".cw-workspace").focus();
  await page.keyboard.press("Shift+1");
  await page.waitForTimeout(600);
}
try {
  await call(`/api/creation/projects/${projectId}/commands`, { commandId: crypto.randomUUID(), projectId,
    type: "project.create", payload: { name: `Reference dedupe ${projectId.slice(0, 8)}` } });
  await page.goto(`${base}/ai-tool/ai-canvas/${projectId}?creation=unified`);
  await page.getByText("Saved on this device", { exact: true }).waitFor();
  const chatToggle = page.locator(".cw-chat-button");
  await chatToggle.waitFor();
  const panel = page.locator(".cw-assistant-panel:not([hidden])");
  for (let attempt = 0; attempt < 5 && !(await panel.isVisible().catch(() => false)); attempt++) {
    if (await chatToggle.getAttribute("aria-expanded") !== "true") await chatToggle.click();
    await page.waitForTimeout(400);
  }
  await panel.waitFor();
  await page.waitForFunction(() => !!document.querySelector(".cw-assistant-panel .cw-chat-reference-editor[contenteditable=true]"));
  const tray = panel.locator("[data-pending-references]");
  const trayItems = panel.locator("[data-pending-references] .cw-pending-reference");
  const editor = panel.locator(".cw-chat-reference-editor");
  const chips = panel.locator(".cw-chat-reference-editor [data-reference]");

  await page.getByLabel("Choose local asset files", { exact: true }).setInputFiles({
    name: "The last ferry - revised screenplay - scene 12 - production notes.txt", mimeType: "text/plain", buffer: Buffer.from("Body text"),
  });
  let textItem;
  for (let attempt = 0; attempt < 150; attempt++) {
    const snapshot = await call(`/api/creation/projects/${projectId}`);
    textItem = snapshot.canvasItems.find((item) => item.kind === "text");
    if (textItem && snapshot.assets.some((asset) => asset.kind === "text")) break;
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  assert.ok(textItem, "the uploaded text node exists");
  const textNode = page.locator(`.react-flow__node[data-id="${textItem.id}"]`);
  await textNode.waitFor();
  await page.waitForTimeout(1000);
  await page.mouse.click(400, 800);
  await page.waitForTimeout(500);
  const composer = panel.locator(".cw-assistant-composer");
  const height = () => composer.evaluate(el => el.getBoundingClientRect().height);
  await panel.evaluate(el => el.style.setProperty("--assistant-width", "320px"));
  const initialHeight = await height();
  const toolbar = panel.locator(".cw-assistant-toolbar");
  const toolbarBox = await toolbar.boundingBox();
  await textNode.click();
  await tray.waitFor();
  assert.equal(await trayItems.count(), 1, "a text node is staged once");
  assert.equal(await page.locator("html").getAttribute("data-theme"), "light");
  const foreground = await editor.evaluate(el => getComputedStyle(el).color);
  assert.equal(await trayItems.evaluate(el => getComputedStyle(el).color), foreground);
  assert.ok(await trayItems.evaluate(el => el.scrollWidth > el.clientWidth), "a long title truncates");
  assert.deepEqual(await toolbar.boundingBox(), toolbarBox);
  await tray.locator(":scope > button").click();
  await tray.waitFor({ state: "detached" });
  assert.equal(await chips.count(), 0);
  await textNode.click();
  await tray.waitFor();
  assert.equal(await editor.evaluate(el => el === document.activeElement), false);
  assert.equal(await tray.getByRole("button", { name: "Adapt to script" }).count(), 0);
  await tray.locator("summary").press("Enter");
  await tray.getByRole("button", { name: "Adapt to script" }).waitFor();
  await tray.locator("summary").press("Enter");
  assert.equal(await height(), initialHeight, "previewing text preserves the composer height");
  assert.equal(await chips.count(), 0);
  await editor.click();
  await chips.first().waitFor();
  await tray.waitFor({ state: "detached" });
  assert.equal(await chips.count(), 1, "the text node is inserted as a single chip");
  assert.equal(await panel.locator(".cw-assistant-composer .cw-chat-attachments").count(), 0,
    "the composer does not repeat attachments the editor already shows as chips");
  await page.waitForTimeout(400);
  await textNode.click();
  await page.waitForTimeout(800);
  assert.equal(await trayItems.count(), 0, "re-selecting a referenced text node must not restage it");
  assert.equal(await chips.count(), 1, "the composer keeps the single text reference");
  await panel.evaluate(el => el.style.removeProperty("--assistant-width"));
  await page.screenshot({ path: "/tmp/assistant-reference-dedupe-text.png" });

  await page.getByLabel("Choose local asset files", { exact: true }).setInputFiles({
    name: "reference.png", mimeType: "image/png",
    buffer: Buffer.from("iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAIAAACQkWg2AAAAGUlEQVR4nGNsYGhgIAUwkaR6VMOohiGlAQBCPQEgiSD+iQAAAABJRU5ErkJggg==", "base64"),
  });
  let source;
  for (let attempt = 0; attempt < 150; attempt++) {
    const snapshot = await call(`/api/creation/projects/${projectId}`);
    source = snapshot.canvasItems.find((item) => item.kind === "image");
    if (source && snapshot.assets.length) break;
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  assert.ok(source, "the uploaded node exists");
  const node = page.locator(`.react-flow__node[data-id="${source.id}"]`);
  await node.waitFor();
  await page.waitForTimeout(1000);
  await arrange([source.id]);
  await page.mouse.click(400, 800);
  await page.waitForTimeout(500);

  const draftHeight = await height();
  await node.click();
  await tray.waitFor();
  assert.equal(await trayItems.count(), 1, "an unreferenced node is staged once");
  assert.equal(await height(), draftHeight, "previewing an image preserves the composer height");
  assert.equal(await chips.count(), 1);
  assert.equal(await tray.locator(".cw-script-requests").count(), 0);
  await page.keyboard.press("Escape");
  await tray.waitFor({ state: "hidden" });
  assert.equal(await chips.count(), 1);
  await node.click();
  await tray.waitFor();

  await editor.click({ position: { x: 190, y: 12 } });
  await chips.nth(1).waitFor();
  await tray.waitFor({ state: "detached" });
  assert.equal(await chips.count(), 2, "the staged node is inserted as a single chip");

  await page.waitForTimeout(400);
  await node.click();
  await page.waitForTimeout(800);
  assert.equal(await trayItems.count(), 0, "re-selecting a referenced node must not restage it");
  assert.equal(await chips.count(), 2, "the composer keeps the single inserted reference");

  await page.getByLabel("Choose local asset files", { exact: true }).setInputFiles({
    name: "reference-2.png", mimeType: "image/png",
    buffer: Buffer.from("iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAIAAACQkWg2AAAAGUlEQVR4nGNkWBXKQApgIkn1qIZRDUNKAwA+2gEfy6Dt2AAAAABJRU5ErkJggg==", "base64"),
  });
  let second;
  for (let attempt = 0; attempt < 150; attempt++) {
    const snapshot = await call(`/api/creation/projects/${projectId}`);
    second = snapshot.canvasItems.find((item) => item.kind === "image" && item.id !== source.id);
    if (second && snapshot.assets.length >= 2) break;
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  assert.ok(second, "the second uploaded node exists");
  const other = page.locator(`.react-flow__node[data-id="${second.id}"]`);
  await other.waitFor();
  await arrange([source.id, second.id]);
  await node.click();
  await page.waitForTimeout(600);
  await other.click({ modifiers: ["Shift"] });
  await page.waitForTimeout(800);
  assert.equal(await trayItems.count(), 1, "a mixed selection stages only the unreferenced node");
  assert.deepEqual(
    (await trayItems.allInnerTexts()).map((text) => text.trim()),
    ["reference-2.png"],
    "the mixed selection keeps only the unreferenced node in the tray",
  );
  await editor.click();
  await chips.nth(2).waitFor();
  assert.equal(await chips.count(), 3, "the mixed selection inserts one more chip");
  await page.waitForTimeout(400);
  await other.click();
  await page.waitForTimeout(800);
  assert.equal(await trayItems.count(), 0, "the second node is filtered once it is referenced");
  assert.equal(await chips.count(), 3);
  assert.equal((await call(`/api/creation/projects/${projectId}`)).jobs.length, 0);

  await page.screenshot({ path: "/tmp/assistant-reference-dedupe.png" });
  console.log(JSON.stringify({ passed: true, checks: ["text node staged once", "text node inserted once", "text node re-select stays filtered", "stage once", "insert once", "re-select stays filtered", "mixed selection filtered", "no duplicate chip", "no paid job"] }));
} finally {
  await browser.close();
}
