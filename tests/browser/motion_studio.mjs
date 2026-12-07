import { addCanvasNode } from "./canvas_creation.mjs";
import assert from "node:assert/strict";

const { chromium } = await import(
  process.env.PLAYWRIGHT_MODULE ?? "playwright-core"
);
const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
const browser = await chromium.launch({
  headless: true,
  ...(process.env.CHROMIUM_PATH
    ? { executablePath: process.env.CHROMIUM_PATH }
    : {}),
});

try {
  const page = await browser.newPage({
    locale: "zh-CN",
    viewport: { width: 1500, height: 1000 },
  });
  await page.addInitScript(() => {
    if (window === window.top) {
      localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
    }
  });
  page.setDefaultTimeout(20000);
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const headers = { "X-OpenDirector-Request": "1" };

  const health = await (
    await page.request.get(`${base}/api/creation-test-health`, { headers })
  ).json();
  assert.equal(health.isolated, true);

  const projectId = crypto.randomUUID();
  const createResp = await page.request.post(
    `${base}/api/creation/projects/${projectId}/commands`,
    {
      headers,
      data: {
        commandId: crypto.randomUUID(),
        projectId,
        type: "project.create",
        payload: { name: `Motion Studio E2E ${projectId.slice(0, 8)}` },
      },
    },
  );
  assert.ok(createResp.ok(), `project.create failed: ${await createResp.text()}`);

  await page.goto(`${base}/ai-tool/ai-canvas/${projectId}`);
  await page.getByText("已保存到本机", { exact: true }).waitFor();

  await addCanvasNode(page, "动效动画");
  const openBtn = page.getByRole("button", { name: "编辑动效", exact: true }).first();
  await openBtn.waitFor();
  await openBtn.click();

  const overlay = page.locator(".cw-motion-overlay");
  await overlay.waitFor();

  const loadTemplateBtn = overlay.getByRole("button", {
    name: "加载全元素可交互汇报样板",
    exact: true,
  });
  await loadTemplateBtn.waitFor();
  await loadTemplateBtn.click();
  await overlay.locator(".cw-motion-web-iframe").waitFor();

  const durationInput = overlay.locator(".cw-mt-duration-input").first();
  await durationInput.waitFor();
  await durationInput.fill("10");
  await durationInput.blur();
  assert.equal(await durationInput.inputValue(), "10");

  const saveBtn = overlay.getByRole("button", { name: "保存修改", exact: true });
  const isMotionSaveOp = (op) =>
    (op?.type === "editor.save" || op?.type === "editor.create") &&
    op?.payload?.document?.kind === "motion";
  const saveResponsePromise = page.waitForResponse((response) => {
    if (response.request().method() !== "POST") return false;
    if (!response.url().includes(`/api/creation/projects/${projectId}/commands`)) return false;
    try {
      const payload = JSON.parse(response.request().postData() ?? "{}");
      if (isMotionSaveOp(payload)) return true;
      return (
        payload?.type === "creation.batch" &&
        Array.isArray(payload?.payload?.operations) &&
        payload.payload.operations.some(isMotionSaveOp)
      );
    } catch {
      return false;
    }
  });
  await saveBtn.click();
  const saveResponse = await saveResponsePromise;
  const saveReceipt = await saveResponse.json().catch(() => null);
  assert.equal(
    saveResponse.status(),
    200,
    `Motion save command failed: status=${saveResponse.status()} receipt=${JSON.stringify(saveReceipt)}`,
  );
  assert.equal(
    saveReceipt?.status,
    "applied",
    `Motion save command was not applied: receipt=${JSON.stringify(saveReceipt)}`,
  );

  const deadline = Date.now() + 15000;
  let persistedDoc = null;
  let lastSnapshot = null;
  while (Date.now() < deadline) {
    const snapResp = await page.request.get(
      `${base}/api/creation/projects/${projectId}`,
      { headers },
    );
    assert.ok(snapResp.ok());
    const snap = await snapResp.json();
    const doc = (snap.editorDocuments ?? []).find((d) => d.kind === "motion");
    lastSnapshot = {
      docFound: Boolean(doc),
      duration: doc?.data?.duration ?? null,
      hasWeb: Boolean(doc?.data?.web),
      hasWebHtml: Boolean(doc?.data?.web?.html),
    };
    if (doc && Number(doc.data?.duration) === 10 && doc.data?.web?.html) {
      persistedDoc = doc;
      break;
    }
    await new Promise((r) => setTimeout(r, 150));
  }
  assert.ok(
    persistedDoc,
    `Motion document duration=10 was not persisted to project storage (saveStatus=${saveResponse.status()}, receiptStatus=${saveReceipt?.status ?? "none"}, lastSnapshot=${JSON.stringify(lastSnapshot)})`,
  );

  await page.reload();
  await page.getByText("已保存到本机", { exact: true }).waitFor();
  const reopenBtn = page.getByRole("button", { name: "编辑动效", exact: true }).first();
  await reopenBtn.waitFor();
  await reopenBtn.click();
  await overlay.waitFor();
  assert.equal(await overlay.locator(".cw-mt-duration-input").first().inputValue(), "10");

  await overlay.locator('[data-motion-close="true"]').click();
  await overlay.waitFor({ state: "hidden" });

  const sessionHeader = saveResponse.request().headers()["x-opendirector-session"];
  assert.ok(sessionHeader, "Expected active edit session header on save command");
  const seedChatResp = await page.request.post(
    `${base}/api/creation/projects/${projectId}/commands`,
    {
      headers: { ...headers, "X-OpenDirector-Session": sessionHeader },
      data: {
        commandId: crypto.randomUUID(),
        projectId,
        type: "editor.save",
        expectedVersions: [
          { objectType: "editor_document", id: persistedDoc.id, revision: persistedDoc.revision },
        ],
        payload: {
          document: {
            id: persistedDoc.id,
            projectId,
            revision: persistedDoc.revision,
            kind: "motion",
            data: {
              ...persistedDoc.data,
              chatHistory: [
                { id: "hist-1", role: "user", text: "保留原对话测试", status: "complete" },
                { id: "hist-2", role: "assistant", text: "已生成开场动效", status: "complete" },
              ],
            },
          },
        },
      },
    },
  );
  assert.ok(seedChatResp.ok(), `seed chatHistory failed: ${await seedChatResp.text()}`);

  await page.reload();
  await page.getByText("已保存到本机", { exact: true }).waitFor();
  const reopenForNewChatBtn = page.getByRole("button", { name: "编辑动效", exact: true }).first();
  await reopenForNewChatBtn.waitFor();
  await reopenForNewChatBtn.click();
  await overlay.waitFor();
  await overlay.getByText("保留原对话测试", { exact: true }).waitFor();

  const commandsUrlPattern = `**/api/creation/projects/${projectId}/commands`;
  const failCommands = (route) =>
    route.fulfill({
      status: 500,
      contentType: "application/json",
      body: JSON.stringify({ detail: "simulated save failure" }),
    });
  await page.route(commandsUrlPattern, failCommands);
  await overlay.locator('[data-motion-new-chat="true"]').click();
  await overlay.locator(".cw-motion-error").waitFor();
  assert.equal(await overlay.getByText("保留原对话测试", { exact: true }).isVisible(), true);
  await page.unroute(commandsUrlPattern, failCommands);

  await overlay.locator('[data-motion-close="true"]').click();
  await overlay.waitFor({ state: "hidden" });
  await page.reload();
  await page.getByText("已保存到本机", { exact: true }).waitFor();
  const reopenAfterFailBtn = page.getByRole("button", { name: "编辑动效", exact: true }).first();
  await reopenAfterFailBtn.waitFor();
  await reopenAfterFailBtn.click();
  await overlay.waitFor();
  await overlay.getByText("保留原对话测试", { exact: true }).waitFor();

  const clearSavePromise = page.waitForResponse((response) => {
    if (response.request().method() !== "POST") return false;
    if (!response.url().includes(`/api/creation/projects/${projectId}/commands`)) return false;
    try {
      const payload = JSON.parse(response.request().postData() ?? "{}");
      return (
        isMotionSaveOp(payload) ||
        (payload?.type === "creation.batch" &&
          Array.isArray(payload?.payload?.operations) &&
          payload.payload.operations.some(isMotionSaveOp))
      );
    } catch {
      return false;
    }
  });
  await overlay.locator('[data-motion-new-chat="true"]').click();
  const clearSaveResp = await clearSavePromise;
  assert.equal(clearSaveResp.status(), 200);
  await overlay.getByText("保留原对话测试", { exact: true }).waitFor({ state: "hidden" });
  assert.equal(await overlay.locator(".cw-motion-error").count(), 0);

  await overlay.locator('[data-motion-close="true"]').click();
  await overlay.waitFor({ state: "hidden" });

  await page.evaluate(() => localStorage.setItem("opendirector.locale.v1", "en-US"));
  await page.reload();
  const editEnBtn = page.getByRole("button", { name: "Edit motion", exact: true }).first();
  await editEnBtn.waitFor();
  await editEnBtn.click();
  await overlay.waitFor();
  await overlay.getByRole("button", { name: "Apply changes", exact: true }).waitFor();
  await overlay.getByRole("button", { name: "Output video to canvas", exact: true }).waitFor();
  assert.equal((await overlay.locator(".cw-motion-title-text").innerText()).trim(), "Motion 1");
  assert.equal(await overlay.locator(".cw-motion-web-iframe").getAttribute("sandbox"), "allow-scripts");

  assert.deepEqual(errors, []);
  console.log("PASS motion_studio.mjs (create, edit, persist, reload, zh-CN & en-US)");
} finally {
  await browser.close();
}
