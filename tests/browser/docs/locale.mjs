import assert from "node:assert/strict";
import { launchBrowser } from "../engine.mjs";

const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
const api = process.env.CREATION_API_URL ?? "http://127.0.0.1:8019";
const projectId = crypto.randomUUID();
const response = await fetch(
  `${api}/api/creation/projects/${projectId}/commands`,
  {
    method: "POST",
    headers: {
      "X-OpenDirector-Request": "1",
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      commandId: crypto.randomUUID(),
      projectId,
      type: "project.create",
      payload: { name: `Locale test ${projectId}` },
    }),
  },
);
assert.ok(response.ok, `${response.status}: ${await response.text()}`);

async function checkNarrowEmptyHint(page, expectedText) {
  const previousViewport = page.viewportSize();
  const viewport = { width: 390, height: 844 };
  await page.setViewportSize(viewport);
  await page.locator('.cw-workspace[data-narrow="true"]').waitFor();
  const canvas = page.getByTestId("canvas-region");
  if (!await canvas.isVisible()) await page.locator(".cw-narrow-region-toggle").click();
  const hint = canvas.locator(".cw-empty p");
  await hint.waitFor();
  const lines = await hint.evaluate((element) => {
    const range = document.createRange();
    range.selectNodeContents(element);
    return Array.from(range.getClientRects(), (rect) => rect.toJSON());
  });
  const rail = await canvas.locator(".cw-rail").boundingBox();
  const area = await canvas.boundingBox();
  assert.ok(lines.length && rail && area);
  for (const line of lines) {
    assert.ok(line.left >= Math.max(0, area.x) && line.right <= Math.min(viewport.width, area.x + area.width) &&
      line.top >= Math.max(0, area.y) && line.bottom <= Math.min(viewport.height, area.y + area.height),
      "Each hint line must fit inside the visible canvas");
    assert.ok(line.left >= rail.x + rail.width || line.right <= rail.x ||
      line.top >= rail.y + rail.height || line.bottom <= rail.y, "The node toolbar must not cover a hint line");
  }
  assert.equal(await hint.innerText(), expectedText);
  await page.setViewportSize(previousViewport);
}

const browser = await launchBrowser();
try {
  const page = await browser.newPage({ locale: "en-US" });
  // Skip the first-run model setup welcome; it covers the canvas.
  await page.addInitScript(() => localStorage.setItem("opendirector.modelSetup.v1", "dismissed"));
  await page.goto(`${base}/ai-tool/ai-canvas/${projectId}?creation=unified`);
  await page
    .getByText("Saved on this device", { exact: true })
    .waitFor({ timeout: 15000 });
  assert.equal(await page.locator("html").getAttribute("lang"), "en-US");
  await checkNarrowEmptyHint(page, "Choose a node type in the toolbar, or drag files onto the canvas.");
  await page.evaluate(() =>
    localStorage.setItem("opendirector.locale.v1", "zh-CN"),
  );
  await page.reload();
  await page
    .getByText("已保存到本机", { exact: true })
    .waitFor({ timeout: 15000 });
  assert.equal(await page.locator("html").getAttribute("lang"), "zh-CN");
  await checkNarrowEmptyHint(page, "从工具栏选择一种节点，或将素材拖到画布上。");
  console.log("Browser locale checks passed");
} finally {
  await browser.close();
}
