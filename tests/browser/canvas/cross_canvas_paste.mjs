/** Isolated model double + real project storage: copy media between canvases (#69). */
import { addCanvasNode } from "../canvas_creation.mjs";
import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { join } from "node:path";
import { launchBrowser } from "../engine.mjs";
import { chooseGenerationModel } from "../providers/model_picker.mjs";
const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
const api = process.env.CREATION_API_URL ?? "http://127.0.0.1:8019";
const modifier = process.platform === "darwin" ? "Meta" : "Control";
const headers = { "X-OpenDirector-Request": "1", "Content-Type": "application/json" };
async function call(path, body) {
  const response = await fetch(api + path, { headers, ...(body ? { method: "POST", body: JSON.stringify(body) } : {}) });
  assert.ok(response.ok, await response.clone().text());
  return response.json();
}
async function until(check) {
  const deadline = Date.now() + 20000;
  while (Date.now() < deadline) {
    const value = await check();
    if (value) return value;
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
  throw Error("Expected persisted state not observed");
}
assert.equal((await call("/api/creation-test-health")).isolated, true);
await call("/api/creation-test-gate", { open: true });
const project = async (label) => {
  const id = crypto.randomUUID();
  const name = `${label} ${id.slice(0, 8)}`;
  await call(`/api/creation/projects/${id}/commands`, { projectId: id, commandId: crypto.randomUUID(),
    type: "project.create", payload: { name } });
  return { id, name, state: () => call(`/api/creation/projects/${id}`) };
};
const source = await project("Paste source");
const target = await project("Paste target");
const tabTarget = await project("Paste target tab");
const browser = await launchBrowser();
const artifacts = process.env.CREATION_SCREENSHOTS;
if (artifacts) await mkdir(artifacts, { recursive: true });
const context = await browser.newContext({
  locale: "en-US",
  viewport: { width: 1500, height: 1000 },
  ...(artifacts ? { recordVideo: { dir: artifacts, size: { width: 1200, height: 800 } } } : {}),
});
const errors = [];
try {
  const page = await context.newPage();
  // Skip the first-run model setup welcome; it covers the canvas.
  await page.addInitScript(() =>
    localStorage.setItem("opendirector.modelSetup.v1", "dismissed"),
  );
  page.setDefaultTimeout(15000);
  page.on("pageerror", (error) => errors.push(error.message));
  const saved = () => page.getByText("Saved on this device", { exact: true }).waitFor();
  const nodes = page.locator(".react-flow__node");
  const loadedImages = (count) => page.waitForFunction((count) => {
    const images = [...document.querySelectorAll(".react-flow__node img.cw-image-preview")];
    return images.length === count && images.every((image) => image.complete && image.naturalWidth > 0);
  }, count);
  await page.goto(`${base}/ai-tool/ai-canvas/${source.id}`);
  await saved();
  // One generated image and one upload.
  await addCanvasNode(page, "Image");
  await chooseGenerationModel(page, { label: "fixture-image" });
  await page.getByRole("textbox", { name: "Prompt", exact: true }).fill("Copied generation");
  await until(async () => (await source.state()).generationSpecs[0]?.modelConfigId);
  await saved();
  await page.getByRole("button", { name: "Generate", exact: true }).click();
  await until(async () => (await source.state()).jobs[0]?.status === "succeeded");
  await page.locator(".cw-generating").waitFor({ state: "hidden" });
  const png = await page.evaluate(() => {
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 64;
    canvas.getContext("2d").fillRect(0, 0, 64, 64);
    return canvas.toDataURL().split(",")[1];
  });
  await page.getByLabel("Choose local asset files", { exact: true }).setInputFiles({
    name: "upload.png", mimeType: "image/png", buffer: Buffer.from(png, "base64"),
  });
  await until(async () => (await source.state()).canvasItems.length === 2);
  await saved();
  await loadedImages(2);

  await page.locator(".cw-workspace").focus();
  await page.keyboard.press(`${modifier}+a`);
  await page.waitForFunction(() => document.querySelectorAll(".react-flow__node.selected").length === 2);
  await page.keyboard.press(`${modifier}+c`);
  // Switching closes the source client and revokes its preview URLs.
  await page.getByRole("button", { name: "Switch project", exact: true }).click();
  await page.getByRole("menuitemradio", { name: target.name, exact: true }).click();
  await page.locator(".cw-project-name").filter({ hasText: target.name }).waitFor();
  await saved();
  await page.locator(".cw-workspace").focus();
  // Saved media is copied on the server: no bytes go up or come back down.
  const transfers = [];
  const watch = (request) => {
    const path = new URL(request.url()).pathname;
    if (/\/uploads\/[^/]+(\/copy)?$/.test(path) && request.method() === "PUT" || path.endsWith("/content"))
      transfers.push(`${request.method()} ${path.replace(/^.*\/projects\/[^/]+/, "")}`);
  };
  page.on("request", watch);
  await page.keyboard.press(`${modifier}+v`);
  await nodes.nth(1).waitFor();
  await loadedImages(2);
  page.off("request", watch);
  assert.deepEqual(transfers.map((entry) => entry.replace(/[0-9a-f-]{36}/g, "<id>")).sort(),
    ["PUT /uploads/<id>/copy", "PUT /uploads/<id>/copy"]);
  const pasted = await until(async () => {
    const snapshot = await target.state();
    return snapshot.canvasItems.filter((item) => item.visible).length === 2 && snapshot;
  });
  await saved();
  assert.equal(await page.getByText(/Save failed/).count(), 0);
  assert.deepEqual(pasted.canvasItems.map((item) => item.binding.role).sort(), ["material", "material"]);
  assert.equal(pasted.jobs.length, 0, "a copy must not claim the source project's generation task");
  assert.deepEqual(pasted.assets.map((asset) => asset.provenance.source), ["upload", "upload"]);
  assert.ok(pasted.assets.every((asset) => asset.projectId === target.id));

  // Paste again: the copied media is registered once per target project.
  await page.keyboard.press(`${modifier}+v`);
  await until(async () => (await target.state()).canvasItems.filter((item) => item.visible).length === 4);
  await saved();
  assert.equal((await target.state()).assets.length, 2);

  // Reopening the target, with every preview cache gone, still reads the media.
  await page.reload();
  await saved();
  await loadedImages(4);
  assert.equal((await source.state()).canvasItems.length, 2, "the source canvas is unchanged");

  const otherTab = await context.newPage();
  otherTab.on("pageerror", (error) => errors.push(error.message));
  await otherTab.addInitScript(() => {
    localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
    localStorage.setItem("opendirector.locale.v1", "zh-CN");
  });
  const savedInOtherTab = () => otherTab.getByText("已保存到本机", { exact: true }).waitFor();
  await otherTab.goto(`${base}/ai-tool/ai-canvas/${tabTarget.id}`);
  await savedInOtherTab();
  await page.bringToFront();
  await page.evaluate(() => {
    const input = document.createElement("textarea");
    input.id = "external-clipboard-fixture";
    input.value = "Previously copied text";
    document.body.append(input);
    input.select();
  });
  await page.keyboard.press(`${modifier}+c`);
  await page.locator("#external-clipboard-fixture").evaluate((input) => input.remove());
  await page.locator(".cw-workspace").focus();
  await page.keyboard.press(`${modifier}+a`);
  await page.waitForFunction(() => document.querySelectorAll(".react-flow__node.selected").length === 4);
  await page.keyboard.press(`${modifier}+c`);
  await page.getByText("已复制 4 个节点", { exact: true }).waitFor();
  if (artifacts) await page.screenshot({ path: join(artifacts, "cross-tab-copy-source.png") });
  await page.close();

  await otherTab.bringToFront();
  await otherTab.locator(".cw-workspace").focus();
  await otherTab.keyboard.press(`${modifier}+v`);
  try {
    await otherTab.locator(".react-flow__node").nth(3).waitFor({ timeout: 8000 });
  } catch (error) {
    if (artifacts) await otherTab.screenshot({ path: join(artifacts, "cross-tab-paste-before.png") });
    throw new Error("Cross-tab paste did not insert four copied nodes after closing the source tab", { cause: error });
  }
  const moved = await until(async () => {
    const snapshot = await tabTarget.state();
    return snapshot.canvasItems.filter((item) => item.visible).length === 4 && snapshot;
  });
  assert.deepEqual(
    moved.assets.map((asset) => asset.fingerprint).sort(),
    pasted.assets.map((asset) => asset.fingerprint).sort(),
  );
  assert.ok(moved.assets.every((asset) => asset.projectId === tabTarget.id));
  await otherTab.reload();
  await savedInOtherTab();
  await otherTab.waitForFunction(() => {
    const images = [...document.querySelectorAll(".react-flow__node img.cw-image-preview")];
    return images.length === 4 && images.every((image) => image.complete && image.naturalWidth > 0);
  });
  if (artifacts) await otherTab.screenshot({ path: join(artifacts, "cross-tab-paste-after.png") });
  await context.grantPermissions(["clipboard-read"], { origin: base });
  await otherTab.locator(".react-flow__pane").click({ button: "right", position: { x: 800, y: 220 } });
  await otherTab.getByRole("menuitem", { name: /^粘贴/ }).click();
  await until(async () => (await tabTarget.state()).canvasItems.filter((item) => item.visible).length === 8);
  assert.deepEqual(errors, []);
  console.log("PASS cross-canvas paste: media registered in the target, saved and readable after reopening");
  console.log("PASS cross-tab paste: four media nodes saved and readable after closing the source tab");
} finally {
  await context.close();
  await browser.close();
}
