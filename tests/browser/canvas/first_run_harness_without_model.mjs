import assert from "node:assert/strict";
import { launchBrowser } from "../engine.mjs";

const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
const headers = { "X-OpenDirector-Request": "1", "Content-Type": "application/json" };
const health = await fetch(base + "/api/creation-test-health", { headers });
assert.ok(health.ok && (await health.json()).isolated, "Requires an isolated creation API");

const projectId = crypto.randomUUID();
const projectPath = `/api/creation/projects/${projectId}`;
const create = await fetch(base + projectPath + "/commands", {
  method: "POST",
  headers,
  body: JSON.stringify({
    projectId,
    commandId: crypto.randomUUID(),
    type: "project.create",
    payload: { name: `First-run harness ${projectId.slice(0, 8)}` },
  }),
});
assert.ok(create.ok, await create.text());

const browser = await launchBrowser();
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  await page.addInitScript(() => {
    if (localStorage.getItem("opendirector.locale.v1") === null)
      localStorage.setItem("opendirector.locale.v1", "en-US");
  });
  page.setDefaultTimeout(15000);

  const codex = {
    id: "codex",
    label: "Codex",
    group: "harness",
    modelSource: "cli",
    modelOverride: true,
    available: true,
    status: "ready",
  };
  const missing = { ...codex, id: "deepseek", label: "DeepSeek Harness", available: false, status: "not_installed" };
  let dsh = missing;
  let probes = 0;
  let probeGate;
  await page.route("**/assistant/runtimes/deepseek/status", async route => {
    probes++;
    const json = dsh;
    if (probeGate) await probeGate.promise;
    return route.fulfill({ json });
  });
  const claude = { ...codex, id: "claude", label: "Claude Code", status: "needs_login" };
  await page.route(/\/assistant\/runtimes\/(codex|claude)\/status$/, (route) =>
    route.fulfill({ json: route.request().url().includes("codex") ? codex : claude }));
  await page.route(/\/assistant\/runtimes\?probe=false$/, (route) =>
    route.fulfill({ json: [codex, claude, missing] }));
  await page.route("**/assistant/runtimes/default/status", (route) =>
    route.fulfill({
      json: { ...codex, id: "default", label: "Default", group: "default", modelSource: "settings", modelOverride: false },
    }));
  const configs = await page.request.get(base + "/api/model-configs", { headers });
  const image = (await configs.json()).find(model => model.modelId === "fixture-image");
  assert.ok(image);
  const source = {
    ...image, id: crypto.randomUUID(), modelId: "codex-image", connectionType: "harness",
    protocol: "harness_cli", url: "harness://codex",
  };
  await page.route(/\/api\/model-configs$/, async (route) => {
    const response = await route.fetch();
    const configs = await response.json();
    await route.fulfill({ response, json: configs.filter((item) => !["agent", "image", "audio"].includes(item.kind)) });
  });
  await page.route("**/assistant/runtimes/codex/models", route => route.fulfill({ json: [] }));
  let verified = false;
  let catalogGate;
  await page.route(/\/api\/harness-generation(?:\?runtime=codex(?:&model_id=[^&]+)?|\/verify)$/, async route => {
    if (catalogGate) await catalogGate.promise;
    if (route.request().url().endsWith("/verify")) {
      assert.deepEqual(route.request().postDataJSON(), { runtime: "codex", kind: "image", force: false });
      verified = true;
    }
    return route.fulfill({ json: {
      adapters: { codex: ["image"] },
      connections: [{ runtime: "codex", capabilities: ["image"], verified: verified ? ["image"] : [] }],
      models: verified ? [source] : [],
    } });
  });

  const url = `${base}/ai-tool/ai-canvas/${projectId}`;
  const welcome = page.locator("dialog.cw-welcome");
  async function openHarnessSelection() {
    await page.goto(`${url}?setup=welcome`, { waitUntil: "domcontentloaded" });
    await welcome.waitFor({ timeout: 30000 });
    await welcome.getByRole("button", { name: "Get started" }).click();
    await welcome.getByRole("button", { name: "Use an existing harness", exact: true }).click();
  }
  async function selectCodex() {
    const codexRow = welcome.getByRole("button", { name: /^Codex/ });
    await codexRow.waitFor();
    assert.doesNotMatch(
      (await codexRow.innerText()).replace(/\s+/g, " "),
      /needs a language model/,
      "A ready CLI harness must not be marked as needing an in-app language model",
    );
    await codexRow.click();
    await welcome.getByRole("heading", { name: "Choose how to create", exact: true }).waitFor();
    assert.equal(await welcome.getByRole("searchbox", { name: "Search language models" }).count(), 0);
  }
  const assistantHeaders = async () => ({
    ...headers,
    "X-OpenDirector-Client-Partition": await page.evaluate(() =>
      localStorage.getItem("opendirector.clientPartition.v1") ?? ""),
  });

  await page.goto(`${url}?setup=welcome`, { waitUntil: "domcontentloaded" });
  const intro = welcome.locator(".cw-welcome-intro");
  await intro.getByText(/Apps → Manage dsh command → Install/).waitFor();
  dsh = { ...missing, available: true, status: "needs_login" };
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await intro.getByText(/Sign in to DeepSeek Harness/).waitFor();
  probeGate = Promise.withResolvers();
  const retry = page.waitForRequest("**/assistant/runtimes/deepseek/status");
  await intro.getByRole("button", { name: "Check again" }).click();
  await retry;
  dsh = { ...dsh, status: "ready" };
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  probeGate.resolve();
  probeGate = undefined;
  const shortcut = intro.getByRole("button", { name: /^DeepSeek Harness/ });
  await shortcut.and(page.locator(":enabled")).waitFor();
  dsh = missing;
  await shortcut.click();
  await welcome.getByRole("alert").waitFor();
  await intro.getByText(/Apps → Manage dsh command → Install/).waitFor();
  const rejected = await page.request.get(base + projectPath + "/assistant", { headers: await assistantHeaders() });
  assert.notEqual((await rejected.json()).runtime, "deepseek");
  await intro.getByRole("button", { name: "Get started" }).click();
  await welcome.getByRole("button", { name: "Use an existing harness", exact: true }).click();
  const deepseek = welcome.getByRole("button", { name: /^DeepSeek Harness/ });
  assert.ok(await deepseek.isDisabled());
  await welcome.getByText(/Apps → Manage dsh command → Install/).waitFor();
  dsh = { ...missing, available: true, status: "needs_login" };
  await welcome.getByRole("button", { name: "Check again" }).click();
  await welcome.getByText(/Sign in to DeepSeek Harness/).waitFor();
  dsh = { ...dsh, status: "unknown" };
  await welcome.getByRole("button", { name: "Check again" }).click();
  await welcome.getByText(/Found dsh but could not verify/).waitFor();
  dsh = { ...dsh, status: "ready" };
  const beforeFocus = probes;
  await page.evaluate(() => {
    window.dispatchEvent(new Event("focus"));
    window.dispatchEvent(new Event("focus"));
  });
  await deepseek.and(page.locator(":enabled")).waitFor();
  assert.equal(probes, beforeFocus + 1);
  assert.doesNotMatch(await welcome.innerText(), /Manage dsh command/);
  await selectCodex();
  const assistant = await page.request.get(base + projectPath + "/assistant", { headers: await assistantHeaders() });
  assert.ok(assistant.ok(), await assistant.text());
  const draft = await assistant.json();
  assert.equal(draft.runtime, "codex");
  assert.equal(draft.modelSelections.agent, undefined);

  await welcome.getByRole("button", { name: "Create with chat", exact: true }).click();
  await welcome.waitFor({ state: "hidden" });
  const settings = page.locator("#settings-dialog");
  const canvas = page.getByTestId("workspace-mode-canvas");
  await canvas.click();
  const notice = settings.locator(".cw-settings-notice");
  await notice.waitFor();
  assert.ok(await notice.getByRole("button", { name: "Enter canvas" }).isDisabled());
  await notice.getByRole("button", { name: "Back to chat" }).click();
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  await settings.getByRole("button", { name: "Model connections", exact: true }).click();
  await settings.getByRole("tab", { name: "External Harness" }).click();
  await settings.getByRole("button", { name: "Verify Image generation", exact: true }).click();
  await settings.getByRole("button", { name: "Verify Image generation again" }).waitFor();
  await settings.locator(".cw-settings-close").click();
  await canvas.click();
  await page.locator('.cw-canvas-region[data-visible="true"]').or(notice).waitFor();
  assert.ok(!await settings.isVisible(), "A verified Harness image source must open the first canvas");
  await page.getByTestId("canvas-region").waitFor();

  await page.evaluate(({ project, conversation }) => {
    localStorage.setItem(`opendirector.agent-selection:${project}:${conversation ?? "default"}`,
      JSON.stringify({ runtime: "codex", runtimeModel: "saved-vision", harnessModels: { codex: "saved-vision" }, agent: null }));
  }, { project: projectId, conversation: draft.conversationId });
  catalogGate = Promise.withResolvers();
  const restoredModel = page.waitForRequest(request => {
    const requested = new URL(request.url());
    return requested.pathname === "/api/harness-generation" && requested.searchParams.get("model_id") === "saved-vision";
  });
  await openHarnessSelection();
  await selectCodex();
  await restoredModel;
  await welcome.getByRole("button", { name: "Create on canvas", exact: true }).click();
  assert.ok(await welcome.getByRole("button", { name: "Enter canvas", exact: true }).isDisabled());
  await welcome.getByRole("checkbox", { name: "Generate an image" }).check();
  catalogGate.resolve();
  await welcome.getByRole("option", { name: "Codex · Image generation" }).waitFor({ state: "attached" });
  await welcome.getByRole("button", { name: "Start creating" }).click();
  await welcome.waitFor({ state: "hidden" });
  const { snapshot } = await (await page.request.get(base + projectPath + "/canvas", { headers })).json();
  assert.deepEqual(snapshot.generationSpecs.map(spec => spec.modelConfigId), [source.id]);
  console.log("Verified Codex alone admits chat and welcome users and supplies the first image node");

  await page.evaluate(() => localStorage.setItem("opendirector.locale.v1", "zh-CN"));
  dsh = missing;
  verified = false;
  await page.goto(`${url}?setup=welcome`, { waitUntil: "domcontentloaded" });
  await intro.getByText(/应用 → 管理 dsh 命令 → 安装/).waitFor();
  dsh = { ...missing, available: true, status: "ready" };
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await shortcut.click();
  await welcome.getByRole("heading", { name: "选择创作方式" }).waitFor();
  const connected = await page.request.get(base + projectPath + "/assistant", { headers: await assistantHeaders() });
  assert.equal((await connected.json()).runtime, "deepseek");
  dsh = missing;
  await page.goto(`${url}?setup=welcome`, { waitUntil: "domcontentloaded" });
  await welcome.getByRole("button", { name: "开始设置" }).click();
  await welcome.getByRole("button", { name: "使用已有Harness" }).click();
  await welcome.getByText(/应用 → 管理 dsh 命令 → 安装/).waitFor();
  await welcome.getByText("已安装，仍然找不到？").click();
  await welcome.getByText(/运行 OpenDirector 服务的电脑/).waitFor();
  dsh = { ...missing, available: true, status: "ready" };
  await welcome.getByRole("button", { name: "重新检测" }).click();
  await deepseek.click();
  await welcome.getByRole("heading", { name: "选择创作方式" }).waitFor();
  await welcome.getByRole("button", { name: "画布创作", exact: true }).click();
  await welcome.getByRole("checkbox", { name: "生成一张图片" }).check();
  await welcome.getByText(/对话由 DeepSeek Harness/).waitFor();
  await welcome.getByText(/在线生图使用图片服务商/).waitFor();
  await welcome.getByRole("button", { name: "部署本地图片模型" }).click();
  const localImages = page.getByRole("dialog", { name: "本地图片模型", exact: true });
  await localImages.locator(".cw-local-card").first().waitFor();
  await localImages.getByRole("button", { name: "返回图片设置" }).click();
  await welcome.getByRole("checkbox", { name: "生成配音" }).check();
  await welcome.getByText(/在线配音使用语音服务商/).waitFor();
  assert.equal(await welcome.locator("[data-first-run-configuration]").count(), 2);
  await page.reload();
  const saved = await page.request.get(base + projectPath + "/assistant", { headers: await assistantHeaders() });
  assert.ok(saved.ok(), await saved.text());
  assert.equal((await saved.json()).runtime, "deepseek");

  const pageWithModel = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  await pageWithModel.addInitScript(() => {
    if (localStorage.getItem("opendirector.locale.v1") === null)
      localStorage.setItem("opendirector.locale.v1", "en-US");
  });
  pageWithModel.setDefaultTimeout(15000);
  let codexStatus = codex;
  await pageWithModel.route(/\/assistant\/runtimes\/(codex|claude)\/status$/, (route) =>
    route.fulfill({ json: route.request().url().includes("codex") ? codexStatus : claude }));
  await pageWithModel.route(/\/assistant\/runtimes\?probe=false$/, (route) =>
    route.fulfill({ json: [codexStatus, claude] }));
  await pageWithModel.route("**/assistant/runtimes/default/status", (route) =>
    route.fulfill({
      json: { ...codex, id: "default", label: "Default", group: "default", modelSource: "settings", modelOverride: false },
    }));
  const projectWithModelId = crypto.randomUUID();
  const projectWithModelPath = `/api/creation/projects/${projectWithModelId}`;
  const createWithModel = await fetch(base + projectWithModelPath + "/commands", {
    method: "POST",
    headers,
    body: JSON.stringify({
      projectId: projectWithModelId,
      commandId: crypto.randomUUID(),
      type: "project.create",
      payload: { name: `First-run harness with model ${projectWithModelId.slice(0, 8)}` },
    }),
  });
  assert.ok(createWithModel.ok, await createWithModel.text());
  const configsRes = await fetch(base + "/api/model-configs", { headers });
  if (!configsRes.ok) assert.fail(await configsRes.text());
  const existingAgents = (await configsRes.json()).filter((item) => item.kind === "agent");
  let savedAgent = existingAgents[0];
  if (!savedAgent) {
    const batch = await fetch(base + "/api/model-configs/batch", {
      method: "POST",
      headers,
      body: JSON.stringify({
        kind: "agent",
        provider: "openai",
        baseUrl: "http://127.0.0.1:12345/v1",
        apiKey: "",
        models: [`harness-regression-${projectWithModelId.slice(0, 8)}`],
      }),
    });
    if (!batch.ok) assert.fail(await batch.text());
    [savedAgent] = await batch.json();
  }
  const welcomeWithModel = pageWithModel.locator("dialog.cw-welcome");
  const modelAssistantHeaders = async () => ({
    ...headers,
    "X-OpenDirector-Client-Partition": await pageWithModel.evaluate(() =>
      localStorage.getItem("opendirector.clientPartition.v1") ?? ""),
  });
  await pageWithModel.goto(`${base}/ai-tool/ai-canvas/${projectWithModelId}?setup=welcome`, { waitUntil: "domcontentloaded" });
  await welcomeWithModel.waitFor({ timeout: 30000 });
  await welcomeWithModel.getByRole("button", { name: "Get started" }).click();
  await welcomeWithModel.getByRole("button", { name: "Use an existing harness", exact: true }).click();
  const codexRowWithModel = welcomeWithModel.getByRole("button", { name: /^Codex/ });
  await codexRowWithModel.waitFor();
  assert.doesNotMatch(
    (await codexRowWithModel.innerText()).replace(/\s+/g, " "),
    /needs a language model/,
    "A ready CLI harness must not ask for an in-app language model even when text models exist (#937)",
  );
  await codexRowWithModel.click();
  await welcomeWithModel.getByRole("heading", { name: "Choose how to create", exact: true }).waitFor();
  assert.equal(await welcomeWithModel.getByRole("searchbox", { name: "Search language models" }).count(), 0);

  await welcomeWithModel.getByRole("button", { name: "Back", exact: true }).click();
  await welcomeWithModel.getByRole("button", { name: "Back", exact: true }).click();
  await welcomeWithModel.getByRole("button", { name: "Set up a language model", exact: true }).click();
  await welcomeWithModel.getByRole("button", { name: new RegExp(`^${savedAgent.modelId.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}`) }).click();
  await welcomeWithModel.getByRole("heading", { name: "Choose how to create", exact: true }).waitFor();

  const preservedRes = await pageWithModel.request.get(base + projectWithModelPath + "/assistant", { headers: await modelAssistantHeaders() });
  assert.ok(preservedRes.ok(), await preservedRes.text());
  const preservedDraft = await preservedRes.json();
  assert.equal(preservedDraft.runtime, "codex", "Selecting a language model must preserve the chosen harness (#556)");
  assert.equal(preservedDraft.modelSelections.agent, savedAgent.id);

  codexStatus = { ...codex, status: "needs_login" };
  await pageWithModel.goto(`${base}/ai-tool/ai-canvas/${projectWithModelId}?setup=welcome`, { waitUntil: "domcontentloaded" });
  await welcomeWithModel.waitFor({ timeout: 30000 });
  await welcomeWithModel.getByRole("button", { name: "Get started" }).click();
  await welcomeWithModel.getByRole("button", { name: "Set up a language model", exact: true }).click();
  await welcomeWithModel.getByRole("button", { name: new RegExp(`^${savedAgent.modelId.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}`) }).click();
  await welcomeWithModel.getByRole("alert").waitFor();
  const unchangedRes = await pageWithModel.request.get(base + projectWithModelPath + "/assistant", { headers: await modelAssistantHeaders() });
  assert.ok(unchangedRes.ok(), await unchangedRes.text());
  assert.equal((await unchangedRes.json()).runtime, "codex", "Unavailable preserved harness must report an error instead of switching to default (#556)");
} finally {
  await browser.close();
}
