/**
 * The empty canvas and project menu share one example picker. Verify download
 * progress, import, and the error shown when a download serves a blocked page.
 *
 * The download route returns either a ZIP around one `.canvas` or an HTML
 * page like a blocked share link does.
 */
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import catalog from "../../../apps/api/src/opendirector_api/example-canvases.json" with { type: "json" };
import { buildCanvasArchive } from "../../../apps/web/src/features/library/canvasArchive.ts";
import { createDocument, createNode } from "../../../apps/web/src/features/providers/model.ts";
import { createZip } from "../../../apps/web/src/features/library/zipArchive.ts";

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

assert.equal((await call("/api/creation-test-health")).isolated, true);

// The fixture canvas has two nodes, so the import is observable by node count.
const document = {
  ...createDocument("测试示例画布"),
  nodes: [
    createNode("text", { x: 80, y: 120 }, { title: "说明", text: "示例文本" }),
    createNode("text", { x: 420, y: 120 }, { title: "备注", text: "另一个节点" }),
  ],
};
const archive = await buildCanvasArchive(document, {
  read: async () => {
    throw new Error("the fixture has no media");
  },
});
const canvasEntry = `${document.title}.canvas`;
const canvasBytes = new Uint8Array(await archive.blob.arrayBuffer());
const wrapper = await createZip([{ path: canvasEntry, data: canvasBytes }]);
const wrapperBytes = Buffer.from(await wrapper.arrayBuffer());
const inner = { entry: canvasEntry, sha256: createHash("sha256").update(canvasBytes).digest("hex") };
const fixtureCatalog = {
  ...catalog,
  items: catalog.items.map((entry) => ({
    ...entry,
    bytes: wrapperBytes.byteLength,
    inner,
  })),
};

const samplePattern = "**/api/example-canvases/image-canvas/download";
const served = (contentType = "application/octet-stream") => ({
  status: 200,
  contentType,
  body: contentType === "text/html" ? "<!doctype html><html><body>请登录</body></html>" : wrapperBytes,
});

const projectId = crypto.randomUUID();
await call(`/api/creation/projects/${projectId}/commands`, {
  projectId,
  commandId: crypto.randomUUID(),
  type: "project.create",
  payload: { name: `Example picker ${projectId.slice(0, 8)}` },
});

const browser = await chromium.launch({
  headless: true,
  ...(process.env.CHROMIUM_PATH ? { executablePath: process.env.CHROMIUM_PATH } : {}),
  args: ["--no-sandbox"],
});
try {
  const page = await browser.newPage({ locale: "zh-CN", viewport: { width: 1500, height: 1000 } });
  await page.addInitScript(() => {
    if (!new URLSearchParams(location.search).has("setup")) {
      localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
    }
  });
  page.setDefaultTimeout(15000);
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));

  await page.route(
    (url) => url.pathname.endsWith("/apps/api/src/opendirector_api/example-canvases.json"),
    (route) => route.fulfill({
      contentType: "application/javascript",
      body: `export default ${JSON.stringify(fixtureCatalog)};`,
    }),
  );

  // A short delay makes the streaming progress observable on a ~1 KB fixture.
  await page.route(samplePattern, async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 300));
    await route.fulfill(served());
  });

  const openCanvas = async () => {
    await page.goto(`${base}/ai-tool/ai-canvas/${projectId}`);
    await page.getByText("已保存到本机", { exact: true }).waitFor();
  };
  const dialog = page.locator(".cw-example-dialog");
  const image = dialog.getByRole("listitem").filter({ hasText: "图像创作示例画布" });
  const chooseImageExample = async () => {
    await page.getByRole("button", { name: "浏览示例画布", exact: true }).click();
    await image.getByRole("button", { name: "下载并导入", exact: true }).click();
  };

  // 1. Choose the image example from the empty canvas and watch its progress.
  await openCanvas();
  await chooseImageExample();
  await image.getByRole("progressbar", { name: "下载进度" }).waitFor();
  await page.waitForFunction(() => document.querySelectorAll(".react-flow__node").length === 2);
  assert.equal(await page.locator(".react-flow__node").count(), 2);
  await image.getByRole("progressbar").waitFor({ state: "hidden" });
  await dialog.waitFor({ state: "hidden" });

  // 2. The project menu still reaches the full picker.
  // The switch saves the new project first; the switcher is disabled until then.
  await page.waitForFunction(() => {
    const button = document.querySelector('button[aria-label="切换项目"]');
    return !!button && !button.disabled;
  });
  await page.getByRole("button", { name: "切换项目", exact: true }).click();
  await page.getByRole("menuitem", { name: "示例画布", exact: true }).click();
  await dialog.waitFor();
  // The catalog ships with the app, so the rows carry its titles.
  await dialog.getByText("图像创作示例画布", { exact: true }).waitFor();
  await dialog
    .locator(".cw-example-item")
    .filter({ hasText: "图像创作示例画布" })
    .getByRole("button", { name: "下载并导入", exact: true })
    .click();
  await dialog.waitFor({ state: "hidden" });
  await page.waitForFunction(() => document.querySelectorAll(".react-flow__node").length === 2);

  // 3. A page instead of an archive is reported inline, and nothing is imported.
  await page.unroute(samplePattern);
  await page.route(samplePattern, (route) => route.fulfill(served("text/html")));
  await openCanvas();
  await chooseImageExample();
  await image.getByRole("alert").filter({ hasText: /服务器返回的是网页/ }).waitFor();
  assert.equal(await page.locator(".react-flow__node").count(), 0);

  // 4. A single click in setup starts the video example on step two.
  const videoPattern = "**/api/example-canvases/video-canvas/download";
  const cancelledDownload = Promise.withResolvers();
  let attempts = 0;
  await page.route(videoPattern, async (route) => {
    attempts += 1;
    if (attempts === 1) {
      await cancelledDownload.promise;
      await route.abort().catch(() => {});
      return;
    }
    await route.fulfill(served(attempts === 2 ? "text/html" : "application/octet-stream"));
  });
  await page.evaluate(() => localStorage.removeItem("opendirector.modelSetup.v1"));
  await page.route("**/assistant/runtimes/default/status", (route) => route.fulfill({ json: {
    id: "default", label: "Default", group: "default", modelSource: "settings",
    modelOverride: false, available: true, status: "ready",
  } }));
  await page.goto(`${base}/ai-tool/ai-canvas/${projectId}?setup=welcome&from=example`);
  const welcome = page.locator("dialog.cw-welcome");
  await welcome.getByRole("button", { name: "开始设置", exact: true }).click();
  await welcome.getByRole("button", { name: "配置语言模型", exact: true }).click();
  await welcome.getByRole("button", { name: /^fixture-agent/ }).click();
  await welcome.getByRole("heading", { name: "选择已有 Harness", exact: true }).waitFor();
  await welcome.getByRole("button", { name: "继续", exact: true }).click();
  await welcome.getByRole("button", { name: "画布创作", exact: true }).click();
  const openSample = welcome.getByRole("button", { name: "打开示例画布", exact: true });
  const videoTask = welcome.getByRole("checkbox", { name: "做一段视频" });
  await videoTask.check();
  const download = page.waitForRequest((request) => request.url().endsWith("/video-canvas/download"));
  await openSample.click();
  await download;
  await welcome.getByRole("progressbar", { name: "下载进度" }).waitFor();
  assert.equal(await dialog.count(), 0);
  assert.match(await welcome.locator("[aria-current=step]").innerText(), /2\s*选择任务/);
  await welcome.getByRole("button", { name: "取消下载", exact: true }).click();
  cancelledDownload.resolve();
  await welcome.getByRole("progressbar", { name: "下载进度" }).waitFor({ state: "hidden" });
  assert.ok(await videoTask.isChecked());
  await openSample.click();
  await welcome.getByRole("alert").filter({ hasText: /服务器返回的是网页/ }).waitFor();
  assert.equal(await page.evaluate(() => localStorage.getItem("opendirector.modelSetup.v1")), null);
  assert.ok(await videoTask.isChecked());
  assert.equal(new URL(page.url()).searchParams.get("setup"), "welcome");
  const exampleOpening = page.waitForRequest((request) =>
    request.method() === "POST" && /^\/api\/creation\/projects\/[^/]+\/open-canvas$/.test(new URL(request.url()).pathname));
  await welcome.getByRole("button", { name: "重试", exact: true }).click();
  const exampleId = new URL((await exampleOpening).url()).pathname.split("/").at(-2);
  assert.notEqual(exampleId, projectId);
  await welcome.waitFor({ state: "hidden" });
  await page.waitForFunction(() => document.querySelectorAll(".react-flow__node").length === 2);
  assert.equal(attempts, 3);
  assert.equal(await dialog.count(), 0);
  assert.equal(await page.evaluate(() => localStorage.getItem("opendirector.modelSetup.v1")), "dismissed");
  await page.waitForURL(`${base}/projects/${exampleId}?from=example`);
  await page.reload();
  await page.waitForFunction(() => document.querySelectorAll(".react-flow__node").length === 2);
  assert.equal(await welcome.isVisible(), false);

  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
