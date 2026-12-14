import assert from "node:assert/strict";
import { launchBrowser } from "../engine.mjs";

const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
const headers = { "X-OpenDirector-Request": "1", "Content-Type": "application/json" };
async function api(path, method = "GET", body, session) {
  const response = await fetch(base + path, {
    method,
    headers: { ...headers, ...(session ? { "X-OpenDirector-Session": session } : {}) },
    ...(body ? { body: JSON.stringify(body) } : {}),
  });
  assert.ok(response.ok, await response.clone().text());
  return response.json();
}
assert.equal((await api("/api/creation-test-health")).isolated, true);
const models = await api("/api/model-configs");
const agent = models.find(model => model.modelId === "fixture-agent");
assert.ok(agent, "Requires the isolated fixture-agent model");
const browser = await launchBrowser();
try {
  for (const locale of ["en-US", "zh-CN"]) {
    const zh = locale === "zh-CN";
    const projectId = crypto.randomUUID();
    const projectPath = `/api/creation/projects/${projectId}`;
    await api(projectPath + "/commands", "POST", {
      projectId, commandId: crypto.randomUUID(), type: "project.create",
      payload: { name: `Welcome draft ${locale} ${projectId.slice(0, 8)}` },
    });
    const ownerContext = await browser.newContext();
    await ownerContext.addInitScript(() => localStorage.setItem("opendirector.modelSetup.v1", "dismissed"));
    const owner = await ownerContext.newPage();
    await owner.goto(`${base}/projects/${projectId}`);
    await owner.locator('[data-edit-mode="edit"]').waitFor();
    const draft = "Existing draft survives preview and takeover";
    const initialSave = owner.waitForResponse(response => response.request().method() === "PUT" &&
      response.url().endsWith(projectPath + "/assistant/draft") && response.request().postDataJSON()?.draft === draft);
    await owner.locator('#canvas-assistant [role="textbox"][contenteditable="true"]').fill(draft);
    assert.equal((await initialSave).status(), 200);
    assert.equal((await api(projectPath + "/assistant")).draft, draft);
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    await context.addInitScript(value => localStorage.setItem("opendirector.locale.v1", value), locale);
    const page = await context.newPage();
    page.setDefaultTimeout(20000);
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.route("**/assistant/runtimes/default/status", route => route.fulfill({ json: {
      id: "default", label: "Default", group: "default", modelSource: "settings",
      modelOverride: false, available: true, status: "ready",
    } }));
    await page.route(new RegExp(projectPath + "/assistant$"), async route => {
      const response = await route.fetch();
      await route.fulfill({ response, json: { ...await response.json(), revision: 7 } });
    });
    await page.goto(`${base}/projects/${projectId}`);
    await page.locator(".cw-save-status", { hasText: zh ? "预览模式" : "Preview mode" }).waitFor();
    await page.locator("#canvas-assistant").waitFor({ state: "visible" });
    assert.equal(await page.locator("dialog.cw-welcome").count(), 0);
    await page.locator("#canvas-assistant").getByText(draft, { exact: true }).first().waitFor();
    await page.locator(".cw-edit-request").click();
    const welcome = page.locator("dialog.cw-welcome");
    await welcome.getByRole("button", { name: zh ? "开始设置" : "Get started", exact: true }).click();
    await welcome.getByRole("button", { name: zh ? "配置语言模型" : "Set up a language model", exact: true }).click();
    const saved = page.waitForResponse(response => response.request().method() === "PUT" &&
      response.url().endsWith(projectPath + "/assistant/draft"));
    await welcome.getByRole("button", { name: /fixture-agent/ }).click();
    const receipt = await saved;
    assert.equal(receipt.status(), 200, await receipt.text());
    const payload = receipt.request().postDataJSON();
    for (const field of ["revision", "messages", "activeTurnId"]) assert.equal(field in payload, false);
    await welcome.getByRole("heading", { name: zh ? "选择已有 Harness" : "Choose an existing harness", exact: true }).waitFor();
    await welcome.getByRole("button", { name: zh ? "继续" : "Continue", exact: true }).click();
    await welcome.getByRole("heading", { name: zh ? "选择创作方式" : "Choose how to create", exact: true }).waitFor();
    assert.equal(await welcome.getByRole("alert").count(), 0);
    const persisted = await api(projectPath + "/assistant");
    assert.equal(persisted.draft, draft);
    assert.equal(persisted.modelSelections.agent, agent.id);
    assert.deepEqual(errors, []);
    await page.unrouteAll({ behavior: "wait" });
    await context.close();
    await ownerContext.close();
    console.log(`${locale}: preview draft, takeover, PUT 200, Step 2 and persisted selection passed`);
  }
} finally {
  for (const context of browser.contexts())
    for (const page of context.pages()) await page.unrouteAll({ behavior: "ignoreErrors" });
  await browser.close();
}
