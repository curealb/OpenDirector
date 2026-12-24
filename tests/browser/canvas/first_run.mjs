import assert from "node:assert/strict";
import { launchBrowser } from "../engine.mjs";

const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
const headers = { "X-OpenDirector-Request": "1", "Content-Type": "application/json" };
const health = await fetch(base + "/api/creation-test-health", { headers });
assert.ok(health.ok && (await health.json()).isolated, "Requires an isolated creation API");

const projectId = crypto.randomUUID();
const projectPath = `/api/creation/projects/${projectId}`;
const create = await fetch(base + projectPath + "/commands", {
  method: "POST", headers,
  body: JSON.stringify({
    projectId, commandId: crypto.randomUUID(), type: "project.create",
    payload: { name: `First-run journey ${projectId.slice(0, 8)}` },
  }),
});
assert.ok(create.ok, await create.text());

const browser = await launchBrowser();
const configuredIds = [];
const layoutViewports = [
  { width: 1280, height: 800 },
  { width: 1280, height: 720 },
  { width: 1440, height: 900 },
  { width: 1024, height: 640 },
];
async function settleLayout(page) {
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
}
async function visibleState(locator) {
  return locator.evaluate((element) => {
    const rect = element.getBoundingClientRect();
    const x = Math.min(Math.max(rect.left + rect.width / 2, 1), innerWidth - 1);
    const y = Math.min(Math.max(rect.top + rect.height / 2, 1), innerHeight - 1);
    const hit = document.elementFromPoint(x, y);
    const clip = element.closest(".cw-model-editor-scroll, .cw-welcome-task-body, .cw-omni-models");
    const clipRect = clip?.getBoundingClientRect();
    return {
      top: rect.top, bottom: rect.bottom, left: rect.left, right: rect.right,
      innerWidth, innerHeight, disabled: element.disabled === true,
      fullyVisible: rect.top >= 0 && rect.bottom <= innerHeight && rect.left >= 0 && rect.right <= innerWidth
        && (!clipRect || (rect.top >= clipRect.top - 0.5 && rect.bottom <= clipRect.bottom + 0.5)),
      hit: hit === element || element.contains(hit),
    };
  });
}
async function assertReachable(locator, label, { focus = true, disabled = false } = {}) {
  await locator.waitFor();
  if (!disabled) assert.equal(await locator.isDisabled(), false, `${label} is enabled`);
  const state = await visibleState(locator);
  assert.ok(state.fullyVisible, `${label} must be fully visible: ${JSON.stringify(state)}`);
  assert.ok(state.hit, `${label} must not be obscured: ${JSON.stringify(state)}`);
  if (focus && !disabled) {
    await locator.focus();
    assert.ok(await locator.evaluate((element) => element === document.activeElement), `${label} must be keyboard reachable`);
  }
}
async function assertErrorClear(page, alert, label) {
  await alert.waitFor();
  const geometry = await alert.evaluate(async (element) => {
    const read = () => {
      const rect = element.getBoundingClientRect();
      const clip = element.closest(".cw-model-editor-scroll, .cw-welcome-task-body, .cw-omni-models");
      const clipRect = clip?.getBoundingClientRect();
      const blocker = document.querySelector(".cw-welcome .cw-model-editor-footer")
        ?? document.querySelector(".cw-welcome-task-actions");
      const bounds = blocker?.getBoundingClientRect();
      return {
        top: rect.top, bottom: rect.bottom, left: rect.left, right: rect.right,
        innerWidth, innerHeight,
        clipTop: clipRect?.top ?? null, clipBottom: clipRect?.bottom ?? null,
        clear: !bounds || rect.bottom <= bounds.top + 0.5,
        visible: rect.top >= 0 && rect.bottom <= innerHeight && rect.left >= 0 && rect.right <= innerWidth
          && (!clipRect || (rect.top >= clipRect.top - 0.5 && rect.bottom <= clipRect.bottom + 0.5)),
      };
    };
    let result = read();
    for (let frame = 0; frame < 30 && !(result.visible && result.clear); frame += 1) {
      await new Promise((resolve) => requestAnimationFrame(resolve));
      result = read();
    }
    return result;
  });
  assert.ok(geometry.visible && geometry.clear,
    `${label} must remain visible above the primary action area: ${JSON.stringify(geometry)}`);
}
async function checkFirstRunLayout() {
  for (const locale of ["en-US", "zh-CN"]) {
    const zh = locale === "zh-CN";
    const context = await browser.newContext({
      viewport: { width: 1280, height: 800 }, deviceScaleFactor: 1.25, locale,
    });
    await context.addInitScript((value) => {
      localStorage.setItem("opendirector.locale.v1", value);
    }, locale);
    const page = await context.newPage();
    page.setDefaultTimeout(20000);
    const pageErrors = [];
    page.on("pageerror", (error) => pageErrors.push(error.message));
    try {
      const codex = {
        id: "codex", label: "Codex", group: "harness", modelSource: "cli",
        modelOverride: true, available: true, status: "ready",
      };
      const defaultAgent = {
        ...codex, id: "default", label: "Default", group: "default",
        modelSource: "settings", modelOverride: false,
      };
      await page.route(/\/assistant\/runtimes\?probe=false$/, (route) => route.fulfill({ json: [codex] }));
      await page.route("**/assistant/runtimes/default/status", (route) => route.fulfill({ json: defaultAgent }));
      await page.route(/\/assistant\/runtimes\/(codex|deepseek)\/status$/, (route) => route.fulfill({
        json: route.request().url().includes("deepseek")
          ? { ...codex, id: "deepseek", label: "DeepSeek Harness", available: false, status: "not_installed" }
          : codex,
      }));
      const projectId = crypto.randomUUID();
      const projectPath = `/api/creation/projects/${projectId}`;
      const localConfigId = `first-run-local-${locale}-${projectId.slice(0, 8)}`;
      const localModelId = "OpenMOSS-Team/MOSS-Image-SFT";
      let includeLocal = false;
      await page.route(/\/api\/model-configs$/, async (route) => {
        const response = await route.fetch();
        const configs = await response.json();
        const agent = configs.find((item) => item.modelId === "fixture-agent");
        assert.ok(agent, "Requires the isolated fixture-agent model");
        const models = [agent];
        if (includeLocal) {
          const image = configs.find((item) => item.modelId === "fixture-image");
          assert.ok(image, "Requires the isolated fixture-image model");
          models.push({
            ...image, id: localConfigId, modelId: localModelId, url: "http://127.0.0.1:1/v1",
            localDeployment: { id: "first-run-local-deployment", state: "ready", operation: "image" },
            localRuntimeRunning: true, localCapabilities: ["t2i"],
          });
        }
        await route.fulfill({ response, json: models });
      });
      await page.route("**/api/model-configs/discover", (route) =>
        route.fulfill({ status: 401, json: { detail: "Fixture rejected the API key" } }));
      let deployed = false;
      let snapshotTemplate;
      await page.route(/\/api\/local-models(\?library=true)?$/, async (route) => {
        const response = await route.fetch();
        const json = await response.json();
        if (route.request().url().includes("library=true") && !snapshotTemplate) {
          snapshotTemplate = structuredClone(json);
          snapshotTemplate.device = {
            ...json.device, supported: true, platform: "Windows", arch: "AMD64",
            memoryBytes: 64 * 2 ** 30, vramBytes: 24 * 2 ** 30,
            runtimeFreeBytes: 100 * 2 ** 30, weightsFreeBytes: 100 * 2 ** 30,
          };
          for (const model of snapshotTemplate.library ?? []) {
            for (const recipe of model.recipes) {
              recipe.platformSupported = recipe.engine === "vllm-omni" && recipe.backend === "cuda";
            }
          }
          snapshotTemplate.deployments = [];
        }
        if (snapshotTemplate && route.request().url().includes("library=true")) {
          const result = structuredClone(snapshotTemplate);
          if (deployed) result.deployments = [{
            id: "first-run-local-deployment", recipeId: "moss-image-sft-cuda-4step",
            configId: localConfigId, state: "ready", errorCode: null, installed: true,
            revision: null, totalBytes: 100, progress: null,
          }];
          await route.fulfill({ response, json: result });
          return;
        }
        await route.fulfill({ response, json });
      });
      await page.route("**/api/local-models/recipes/*/space?accelerated=*", (route) => route.fulfill({ json: [] }));
      await page.route("**/api/local-models/recipes/*/actions", (route) => {
        if (route.request().postDataJSON()?.action === "deploy") {
          deployed = true;
          includeLocal = true;
        }
        return route.fulfill({ json: {} });
      });
      await page.route("**/api/local-models/memory", (route) => route.fulfill({
        json: { gpuName: "Fixture GPU", totalBytes: 24 * 2 ** 30, usedBytes: 5 * 2 ** 30 },
      }));
      const create = await fetch(base + projectPath + "/commands", {
        method: "POST", headers,
        body: JSON.stringify({
          projectId, commandId: crypto.randomUUID(), type: "project.create",
          payload: { name: `First-run layout ${locale} ${projectId.slice(0, 8)}` },
        }),
      });
      assert.ok(create.ok, await create.text());
      await page.goto(`${base}/ai-tool/ai-canvas/${projectId}?setup=welcome&from=onboarding`);
      const welcome = page.locator("dialog.cw-welcome");
      await welcome.waitFor();
      await welcome.getByRole("button", { name: zh ? "开始设置" : "Get started", exact: true }).click();
      await welcome.getByRole("button", { name: zh ? "配置语言模型" : "Set up a language model", exact: true }).click();
      await welcome.getByRole("button", { name: zh ? "添加语言模型" : "Add a language model", exact: true }).click();
      const modelForm = welcome.locator("form.cw-model-editor");
      await modelForm.waitFor();
      const serviceUrl = modelForm.getByLabel(zh ? "服务地址（Base URL）" : "Service URL (Base URL)");
      await serviceUrl.fill("http://127.0.0.1:12345/v1");
      const fetchLabel = zh ? "获取模型" : "Fetch models";
      const saveLabel = zh ? "保存并继续" : "Save and continue";
      for (const viewport of layoutViewports) {
        await page.setViewportSize(viewport);
        await settleLayout(page);
        const label = `${locale} ${viewport.width}x${viewport.height} language setup`;
        await assertReachable(modelForm.getByRole("button", { name: fetchLabel, exact: true }), `${label} Fetch models`);
        await assertReachable(modelForm.getByRole("button", { name: saveLabel, exact: true }), `${label} Save and continue`, { focus: false, disabled: true });
        await assertReachable(serviceUrl, `${label} Service URL`);
      }
      await page.setViewportSize({ width: 1024, height: 640 });
      await settleLayout(page);
      await modelForm.getByRole("button", { name: fetchLabel, exact: true }).click();
      const discoveryAlert = modelForm.getByRole("alert");
      await discoveryAlert.waitFor();
      await assertErrorClear(page, discoveryAlert, `${locale} 1024x640 scaled language discovery error`);
      await page.setViewportSize({ width: 1280, height: 720 });
      await settleLayout(page);
      await assertErrorClear(page, discoveryAlert, `${locale} 1280x720 language discovery error`);
      await modelForm.getByRole("button", { name: zh ? "取消" : "Cancel", exact: true }).click();
      await welcome.getByRole("button", { name: /^fixture-agent/ }).click();
      await welcome.getByRole("heading", { name: zh ? "选择创作方式" : "Choose how to create", exact: true }).waitFor();
      await welcome.getByRole("button", { name: zh ? "画布创作" : "Create on canvas", exact: true }).click();
      await welcome.getByRole("heading", { name: zh ? "如何开始画布创作？" : "How would you like to start your canvas?", exact: true }).waitFor();
      await welcome.getByRole("checkbox", { name: zh ? "生成一张图片" : "Generate an image" }).check();
      await welcome.getByRole("heading", { name: zh ? "配置文生图模型" : "Set up a text-to-image model", exact: true }).waitFor();
      const startLabel = zh ? "开始创作" : "Start creating";
      const localLabel = zh ? "部署本地图片模型" : "Set up a local image model";
      for (const viewport of layoutViewports) {
        await page.setViewportSize(viewport);
        await settleLayout(page);
        const label = `${locale} ${viewport.width}x${viewport.height} task setup`;
        await assertReachable(welcome.getByRole("button", { name: startLabel, exact: true }), `${label} Start creating`, { focus: false, disabled: true });
        await assertReachable(welcome.getByRole("button", { name: localLabel, exact: true }), `${label} local image setup`);
      }
      await page.setViewportSize({ width: 1280, height: 720 });
      await settleLayout(page);
      await welcome.getByRole("button", { name: localLabel, exact: true }).click();
      const local = page.getByRole("dialog", { name: zh ? "本地图片模型" : "Local image models", exact: true });
      const card = local.locator(".cw-local-card").filter({ hasText: "MOSS-Image-SFT" });
      await card.waitFor();
      await card.getByRole("button", { name: zh ? "部署模型" : "Set up model", exact: true }).click();
      const downloadLabel = zh ? "下载并启动" : "Download and start";
      await local.getByRole("button", { name: downloadLabel, exact: true }).waitFor();
      for (const viewport of layoutViewports) {
        await page.setViewportSize(viewport);
        await settleLayout(page);
        await assertReachable(local.getByRole("button", { name: downloadLabel, exact: true }),
          `${locale} ${viewport.width}x${viewport.height} local wizard Download and start`);
      }
      await page.setViewportSize({ width: 1280, height: 720 });
      await settleLayout(page);
      await local.getByRole("button", { name: downloadLabel, exact: true }).click();
      const doneLabel = zh ? "完成" : "Done";
      await local.getByRole("button", { name: doneLabel, exact: true }).waitFor();
      await local.getByRole("button", { name: doneLabel, exact: true }).click();
      await local.getByRole("button", {
        name: zh ? `使用 ${localModelId}` : `Use ${localModelId}`, exact: true,
      }).click();
      await local.waitFor({ state: "hidden" });
      assert.equal(await welcome.getByRole("button", { name: localLabel }).count(), 0,
        `${locale}: a ready local image model hides the duplicate local setup entry`);
      const imagePicker = welcome.getByRole("combobox", { name: zh ? "选择文生图模型" : "Choose a text-to-image model" });
      assert.equal(await imagePicker.inputValue(), localConfigId);
      await welcome.getByText(zh ? `已选择 ${localModelId}` : `Selected ${localModelId}`).waitFor();
      for (const viewport of layoutViewports) {
        await page.setViewportSize(viewport);
        await settleLayout(page);
        await assertReachable(welcome.getByRole("button", { name: startLabel, exact: true }),
          `${locale} ${viewport.width}x${viewport.height} returned local model Start creating`);
      }
      await page.setViewportSize({ width: 1280, height: 720 });
      await settleLayout(page);
      await page.route("**" + projectPath + "/commands", (route) => {
        if (route.request().method() === "POST") {
          return route.fulfill({ status: 422, json: { detail: "Fixture rejected the first node" } });
        }
        return route.continue();
      });
      await welcome.getByRole("button", { name: startLabel, exact: true }).click();
      const taskAlert = welcome.locator(".cw-welcome-task-body [role=\"alert\"]")
        .filter({ hasText: "Fixture rejected the first node" });
      await taskAlert.waitFor();
      await assertErrorClear(page, taskAlert, `${locale} 1280x720 task error`);
      await assertReachable(welcome.getByRole("button", { name: startLabel, exact: true }),
        `${locale} 1280x720 returned local model after task error`, { focus: false });
      assert.deepEqual(pageErrors, []);
    } finally {
      await context.close();
    }
  }
}
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  await page.addInitScript(() => {
    if (localStorage.getItem("opendirector.locale.v1") === null)
      localStorage.setItem("opendirector.locale.v1", "en-US");
  });
  page.setDefaultTimeout(15000);
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const codex = {
    id: "codex", label: "Codex", group: "harness", modelSource: "cli",
    modelOverride: true, available: true, status: "ready",
  };
  const opencode = {
    id: "opencode", label: "OpenCode", group: "harness", modelSource: "settings",
    modelOverride: false, available: true, status: "ready",
  };
  const claude = { ...codex, id: "claude", label: "Claude Code", status: "needs_login" };
  const defaultAgent = { ...codex, id: "default", label: "Default", group: "default", modelSource: "settings", modelOverride: false };
  const slowHarness = { ...codex, id: "deepseek", label: "DeepSeek Harness", status: "checking" };
  const probe = Promise.withResolvers();
  await page.route("**/assistant/runtimes/deepseek/status", async (route) => {
    await probe.promise;
    await route.fulfill({ json: { ...slowHarness, status: "unknown" } }).catch(() => {});
  });
  await page.route(/\/assistant\/runtimes\?probe=false$/, (route) =>
    route.fulfill({ json: [slowHarness, { ...codex, status: "checking" }, opencode, claude] }));
  const harnessStatus = { codex, opencode, claude };
  await page.route(/\/assistant\/runtimes\/(codex|opencode|claude)\/status$/, (route) => {
    const id = route.request().url().match(/runtimes\/([^/]+)\/status$/)?.[1] ?? "codex";
    return route.fulfill({ json: harnessStatus[id] });
  });
  await page.route("**/assistant/runtimes/default/status", (route) => route.fulfill({ json: defaultAgent }));
  const languageModel = `first-run-agent-${projectId.slice(0, 8)}`;
  const secondLanguageModel = `first-run-agent-kept-${projectId.slice(0, 8)}`;
  const unavailableHarnessModel = `first-run-agent-down-${projectId.slice(0, 8)}`;
  const videoModels = ["alpha", "beta"].map((suffix) => `first-run-video-${projectId.slice(0, 8)}-${suffix}`);
  const imageModel = `first-run-image-${projectId.slice(0, 8)}`;
  const chatImageModel = `chat-canvas-image-${projectId.slice(0, 8)}`;
  let failCatalog = true;
  let showBlockedImage = false;
  let showSearchModels = false;
  let showPriorLanguageModel = false;
  let onlyLanguage = false;
  let blockedImage, localImageId;
  await page.route(/\/api\/model-configs$/, async (route) => {
    if (failCatalog) {
      await route.fulfill({ status: 503, json: {} });
      return;
    }
    const response = await route.fetch();
    const configs = await response.json();
    const models = configs.filter((item) => item.modelId === languageModel || item.modelId === chatImageModel ||
      (showPriorLanguageModel && item.modelId === "fixture-agent") ||
      item.modelId === secondLanguageModel || item.modelId === unavailableHarnessModel ||
      (!onlyLanguage && !showBlockedImage && (videoModels.includes(item.modelId) || item.modelId === imageModel)));
    const savedLanguage = showSearchModels && configs.find((item) => item.modelId === languageModel);
    if (savedLanguage) models.push(
      { ...savedLanguage, id: "search-alpha-id", modelId: "search-alpha" },
      { ...savedLanguage, id: "search-beta-id", modelId: "search-beta" },
    );
    if (showBlockedImage && !onlyLanguage) {
      const image = configs.find((item) => item.modelId === "fixture-image");
      blockedImage = {
        ...image.availability,
        operations: [{
          profile: "text_to_image", operation: "generation", method: "POST",
          path: "/v1/images/generations", output: "image", status: "unavailable",
          reasonCode: "execution_paused", checkedAt: null, expiresAt: null,
        }],
      };
      localImageId = image.id;
      models.push({ ...image, localRuntimeRunning: true, localCapabilities: ["t2i"], availability: blockedImage });
    }
    await route.fulfill({ response, json: models });
  });

  const url = `${base}/ai-tool/ai-canvas/${projectId}`;
  const welcome = page.locator("dialog.cw-welcome");
  const welcomeTitle = welcome.getByRole("heading", { name: "Welcome to OpenDirector" });
  const getStarted = welcome.getByRole("button", { name: "Get started" });
  const canvasMode = welcome.getByRole("button", { name: "Create on canvas", exact: true });
  const agentMode = welcome.getByRole("button", { name: "Create with chat", exact: true });
  const savedMode = () => page.evaluate(() => localStorage.getItem("opendirector.workspaceMode.v1"));
  const assistantTitle = welcome.getByRole("heading", { name: "Connect an LLM" });
  const chooseHarness = async () => {
    await welcome.getByRole("button", { name: "Use an existing harness", exact: true }).click();
    const codexButton = welcome.getByRole("button", { name: /^Codex/ });
    await codexButton.waitFor();
    assert.equal(await welcome.getByRole("button", { name: /^Claude Code/ }).isDisabled(), true);
    await codexButton.click();
    await welcome.getByRole("heading", { name: "Choose how to create" }).waitFor();
  };
  await page.goto(`${url}?setup=models`);
  await page.locator("#settings-dialog .cw-settings-close").click();
  await welcomeTitle.waitFor();
  const assistantHeaders = {
    ...headers,
    "X-OpenDirector-Client-Partition": await page.evaluate(() =>
      localStorage.getItem("opendirector.clientPartition.v1") ?? ""),
  };
  await page.goto(`${url}?setup=welcome&from=onboarding`);
  await welcomeTitle.waitFor();
  await welcome.getByRole("alert").getByText("Could not read model configuration. Try again.").waitFor();
  // The dev build can read the catalog twice before the user retries.
  failCatalog = false;
  await welcome.getByRole("button", { name: "Reload", exact: true }).click();
  await welcome.getByRole("alert").waitFor({ state: "hidden" });
  await welcome.getByText("Loading model configuration…").waitFor({ state: "hidden" });
  await page.keyboard.press("Escape");
  assert.ok(await welcomeTitle.isVisible());
  assert.equal(await assistantTitle.count(), 0);
  assert.equal(await canvasMode.count(), 0);
  const enter = welcome.getByRole("button", { name: "Enter canvas", exact: true });
  const chatStart = welcome.getByRole("button", { name: "Create with chat instead", exact: true });
  assert.equal(await enter.count(), 0);
  assert.equal(await savedMode(), null);
  await page.setViewportSize({ width: 375, height: 640 });
  assert.ok(await getStarted.evaluate((element) => element.getBoundingClientRect().bottom <= window.innerHeight));
  await getStarted.press("Enter");
  await assistantTitle.waitFor();
  assert.equal(await agentMode.count(), 0);
  assert.equal(await enter.count(), 0);
  assert.equal(await savedMode(), null);
  await welcome.getByRole("button", { name: "Back", exact: true }).click();
  await welcomeTitle.waitFor();
  await page.setViewportSize({ width: 1440, height: 900 });
  await getStarted.click();
  await assistantTitle.waitFor();
  assert.equal(await welcome.getByRole("checkbox").count(), 0);

  const configureLanguage = welcome.getByRole("button", { name: "Set up a language model", exact: true });
  const serviceUrl = welcome.getByLabel("Service URL (Base URL)");
  const manualModelId = "Model ID (the service's served-model-name)";
  await configureLanguage.click();
  await serviceUrl.waitFor();
  assert.equal(await welcome.getByRole("button", { name: "Add a language model", exact: true }).count(), 0);
  await serviceUrl.press("Escape");
  await assistantTitle.waitFor();
  await configureLanguage.click();
  await serviceUrl.fill("http://127.0.0.1:12345/v1");
  await welcome.getByRole("button", { name: "Add manually" }).click();
  await welcome.getByLabel(manualModelId, { exact: true }).fill(languageModel);
  await welcome.getByRole("button", { name: "Add", exact: true }).click();
  let testAttempts = 0;
  await page.route("**/api/model-configs/test-agent", (route) => ++testAttempts === 1
    ? route.fulfill({ status: 401, json: { detail: "Fixture rejected the API key" } })
    : route.fulfill({ json: { elapsedMs: 150 } }));
  const testModel = welcome.getByRole("button", { name: `Test ${languageModel}` });
  await testModel.click();
  await welcome.getByText("Fixture rejected the API key").waitFor();
  const saveLanguage = welcome.getByRole("button", { name: "Save and continue", exact: true });
  assert.ok(await saveLanguage.isDisabled());
  assert.ok(await welcome.getByRole("heading", { name: "Set up a language model" }).isVisible());
  await testModel.click();
  await welcome.getByText("Passed in 0.15 s").waitFor();
  const languageSave = page.waitForResponse((response) => response.url().endsWith("/api/model-configs/batch"));
  await saveLanguage.click();
  const languageReceipt = await languageSave;
  assert.ok(languageReceipt.ok(), await languageReceipt.text());
  const [savedLanguage] = await languageReceipt.json();
  configuredIds.push(savedLanguage.id);
  await welcome.getByRole("heading", { name: "Choose how to create" }).waitFor();
  const firstAssistant = await (await page.request.get(base + projectPath + "/assistant", { headers: assistantHeaders })).json();
  assert.equal(firstAssistant.runtime, "default");
  assert.ok(await agentMode.isVisible() && await canvasMode.isVisible());
  assert.equal(await welcome.getByRole("checkbox").count(), 0);
  assert.equal(await welcome.getByRole("button", { name: "Import media" }).count(), 0);
  assert.equal(await welcome.getByRole("button", { name: "More ways to start" }).count(), 0);
  await agentMode.focus();
  await page.keyboard.press("Tab");
  assert.ok(await canvasMode.evaluate(button => button === document.activeElement));
  await canvasMode.click();
  await welcome.getByRole("heading", { name: "How would you like to start your canvas?" }).waitFor();
  assert.ok(await enter.isDisabled());
  assert.ok(await welcome.getByRole("button", { name: "Import media", exact: true }).isDisabled());
  assert.ok(await welcome.getByRole("button", { name: "Open an example canvas", exact: true }).isDisabled());
  assert.ok(await chatStart.isEnabled(), "The blocked canvas offers the chat route");
  assert.equal(await savedMode(), null);
  await welcome.getByRole("button", { name: "Back" }).click();
  const languageAssistant = await page.request.get(base + projectPath + "/assistant", { headers: assistantHeaders });
  assert.ok(languageAssistant.ok(), await languageAssistant.text());
  assert.equal((await languageAssistant.json()).modelSelections.agent, savedLanguage.id);

  await welcome.getByRole("button", { name: "Back", exact: true }).click();
  showSearchModels = true;
  await page.goto(url + "?setup=welcome&from=onboarding");
  await getStarted.click();
  await assistantTitle.waitFor();
  const back = welcome.getByRole("button", { name: "Back", exact: true });
  await welcome.getByRole("button", { name: "Use an existing harness", exact: true }).click();
  await welcome.getByRole("button", { name: /^OpenCode/ }).click();
  await welcome.getByText("Choose the language model to use with OpenCode.").waitFor();
  await back.click();
  await back.click();
  await configureLanguage.click();
  await welcome.getByText("Choose a saved chat model or add a new one.").waitFor();
  const modelSearch = welcome.getByRole("searchbox", { name: "Search language models" });
  await modelSearch.waitFor();
  const modelOptions = welcome.locator(".cw-welcome-model-list .cw-welcome-option");
  assert.equal(await modelOptions.count(), 3);
  await modelSearch.fill("alpha");
  assert.equal(await modelOptions.count(), 1);
  assert.ok(await welcome.getByRole("button", { name: /^search-alpha/ }).isVisible());
  await modelSearch.fill("zzz");
  await welcome.getByText("No language models match your search.").waitFor();
  assert.equal(await modelOptions.count(), 0);
  await modelSearch.fill("");
  await welcome.getByRole("button", { name: "Back", exact: true }).click();
  await configureLanguage.click();
  assert.equal(await modelSearch.inputValue(), "");
  assert.equal(await modelOptions.count(), 3);
  await welcome.getByRole("button", { name: new RegExp(`^${languageModel}`) }).click();
  await welcome.getByRole("heading", { name: "Choose how to create" }).waitFor();
  await welcome.getByRole("button", { name: "Back", exact: true }).click();
  await modelSearch.waitFor();
  await welcome.getByRole("button", { name: "Back", exact: true }).click();
  await assistantTitle.waitFor();
  showSearchModels = false;
  await chooseHarness();
  probe.resolve();
  assert.equal(await welcome.getByRole("button", { name: "Continue" }).count(), 0);

  const assistant = await page.request.get(base + projectPath + "/assistant", { headers: assistantHeaders });
  assert.ok(assistant.ok(), await assistant.text());
  assert.equal((await assistant.json()).runtime, "codex");

  await welcome.getByRole("button", { name: "Back", exact: true }).click();
  await welcome.getByRole("heading", { name: "Choose an existing harness" }).waitFor();
  await welcome.getByRole("button", { name: "Back", exact: true }).click();
  await assistantTitle.waitFor();
  await configureLanguage.click();
  await welcome.getByRole("button", { name: "Add a language model", exact: true }).click();
  await welcome.getByLabel("Service URL (Base URL)").fill("http://127.0.0.1:12345/v1");
  await welcome.getByRole("button", { name: "Add manually" }).click();
  await welcome.getByLabel(manualModelId, { exact: true }).fill(secondLanguageModel);
  await welcome.getByRole("button", { name: "Add", exact: true }).click();
  const savingSecond = page.waitForResponse((response) => response.url().endsWith("/api/model-configs/batch"));
  await welcome.getByRole("button", { name: "Save and continue", exact: true }).click();
  const secondReceipt = await savingSecond;
  assert.ok(secondReceipt.ok(), await secondReceipt.text());
  const [savedSecond] = await secondReceipt.json();
  configuredIds.push(savedSecond.id);
  await welcome.getByRole("heading", { name: "Choose how to create" }).waitFor();
  await welcome.getByText("Selected assistant: Codex", { exact: true }).waitFor();
  const keptHarness = await (await page.request.get(base + projectPath + "/assistant", { headers: assistantHeaders })).json();
  assert.equal(keptHarness.runtime, "codex");
  assert.equal(keptHarness.modelSelections.agent, savedSecond.id);

  await page.reload();
  await welcomeTitle.waitFor();
  await getStarted.click();
  await assistantTitle.waitFor();
  const reopenedHarness = await (await page.request.get(base + projectPath + "/assistant", { headers: assistantHeaders })).json();
  assert.equal(reopenedHarness.runtime, "codex");
  assert.equal(reopenedHarness.modelSelections.agent, savedSecond.id);

  harnessStatus.codex = { ...codex, available: false };
  await welcome.getByRole("button", { name: "Use an existing harness", exact: true }).click();
  await page.waitForFunction(() => [...document.querySelectorAll("dialog.cw-welcome button")]
    .some((button) => button.textContent?.trim().startsWith("Codex") && button.disabled));
  await welcome.getByRole("button", { name: "Back", exact: true }).click();
  await assistantTitle.waitFor();
  await configureLanguage.click();
  await welcome.getByRole("button", { name: "Add a language model", exact: true }).click();
  await welcome.getByLabel("Service URL (Base URL)").fill("http://127.0.0.1:12345/v1");
  await welcome.getByRole("button", { name: "Add manually" }).click();
  await welcome.getByLabel(manualModelId, { exact: true }).fill(unavailableHarnessModel);
  await welcome.getByRole("button", { name: "Add", exact: true }).click();
  const savingUnavailable = page.waitForResponse((response) => response.url().endsWith("/api/model-configs/batch"));
  await welcome.getByRole("button", { name: "Save and continue", exact: true }).click();
  const unavailableReceipt = await savingUnavailable;
  assert.ok(unavailableReceipt.ok(), await unavailableReceipt.text());
  configuredIds.push(...(await unavailableReceipt.json()).map((model) => model.id));
  await welcome.getByRole("alert")
    .getByText("This assistant isn’t available right now. Check its setup or choose another way to connect.").waitFor();
  const stoppedHarness = await (await page.request.get(base + projectPath + "/assistant", { headers: assistantHeaders })).json();
  assert.equal(stoppedHarness.runtime, "codex");
  assert.equal(stoppedHarness.modelSelections.agent, savedSecond.id);
  harnessStatus.codex = codex;
  await welcome.getByRole("button", { name: "Back", exact: true }).click();
  await assistantTitle.waitFor();
  await welcome.getByRole("button", { name: "Use an existing harness", exact: true }).click();
  await welcome.getByRole("button", { name: /^OpenCode/ }).click();
  const opencodeLanguage = welcome.getByRole("searchbox", { name: "Search language models" });
  await opencodeLanguage.waitFor();
  await welcome.getByRole("button", { name: new RegExp(`^${languageModel}`) }).click();
  await welcome.getByRole("heading", { name: "Choose how to create" }).waitFor();
  const switchedHarness = await (await page.request.get(base + projectPath + "/assistant", { headers: assistantHeaders })).json();
  assert.equal(switchedHarness.runtime, "opencode");

  assert.equal(await welcome.getByRole("checkbox", { checked: true }).count(), 0);
  await canvasMode.click();
  const videoTask = welcome.getByRole("checkbox", { name: "Make a video" });
  await page.setViewportSize({ width: 375, height: 720 });
  await videoTask.check();
  const videoForm = welcome.getByRole("heading", { name: "Set up a video model" });
  await videoForm.waitFor();
  assert.ok(await videoForm.evaluate((element) => element.getBoundingClientRect().bottom <= window.innerHeight));
  assert.match(await welcome.locator("[aria-current=step]").innerText(), /2\s*Choose a task/);
  await page.setViewportSize({ width: 1440, height: 900 });
  await welcome.getByLabel("Service URL (Base URL)").fill("http://127.0.0.1:12345/v1");
  for (const videoModel of videoModels) {
    await welcome.getByRole("button", { name: "Add manually" }).click();
    await welcome.getByLabel(manualModelId, { exact: true }).fill(videoModel);
    await welcome.getByRole("button", { name: "Add", exact: true }).click();
  }
  const saving = page.waitForResponse((response) => response.url().endsWith("/api/model-configs/batch"));
  await welcome.getByRole("button", { name: "Save service" }).click();
  const saved = await saving;
  assert.ok(saved.ok(), await saved.text());
  const savedModels = await saved.json();
  configuredIds.push(...savedModels.map((item) => item.id));
  const configured = savedModels.find((item) => item.modelId === videoModels[1]);
  assert.equal(configured.kind, "video");
  const videoPicker = welcome.getByRole("combobox", { name: "Choose a video model" });
  await videoPicker.waitFor();
  assert.ok(await welcome.getByRole("button", { name: "Import media", exact: true }).isEnabled(), "One saved video model unlocks the canvas");
  assert.ok(await videoTask.isChecked());
  const start = welcome.getByRole("button", { name: "Start creating" });
  assert.ok(await start.isDisabled());
  await videoPicker.selectOption(configured.id);
  await welcome.getByRole("button", { name: "Add a model", exact: true }).click();
  await welcome.getByRole("heading", { name: "Set up a video model" }).waitFor();
  await welcome.getByRole("button", { name: "Cancel", exact: true }).click();
  const imageTask = welcome.getByRole("checkbox", { name: "Generate an image" });
  await imageTask.press("Space");
  assert.ok(await imageTask.isChecked());
  assert.ok(await videoTask.isChecked());
  assert.ok(await start.isDisabled());
  const imageSetup = welcome.getByRole("region", { name: "Set up a text-to-image model" });
  const imageUrl = imageSetup.getByLabel("Service URL (Base URL)");
  await imageUrl.fill("http://127.0.0.1:12345/v1");
  await imageSetup.getByRole("button", { name: "Add manually" }).click();
  await imageSetup.getByLabel(manualModelId, { exact: true }).fill(imageModel);
  await imageSetup.getByText(/provider.*credit/i).waitFor();
  await imageSetup.getByRole("button", { name: "Set up a local image model" }).click();
  const local = page.getByRole("dialog", { name: "Local image models", exact: true });
  await local.locator(".cw-local-card").first().waitFor();
  await local.getByRole("button", { name: "Back to image setup" }).click();
  assert.ok(await imageTask.isChecked());
  assert.equal(await imageUrl.inputValue(), "http://127.0.0.1:12345/v1");
  assert.equal(await imageSetup.getByLabel(manualModelId, { exact: true }).inputValue(), imageModel);
  const speechTask = welcome.getByRole("checkbox", { name: "Create voice-over" });
  await speechTask.check();
  const speechSetup = welcome.getByRole("region", { name: "Set up a text-to-speech model" });
  await speechSetup.getByText(/voice.*provider.*credit/i).waitFor();
  await speechSetup.getByRole("button", { name: "Add manually" }).click();
  const speechInput = speechSetup.getByLabel(manualModelId, { exact: true });
  assert.notEqual(await speechInput.getAttribute("id"), await imageSetup.getByLabel(manualModelId, { exact: true }).getAttribute("id"));
  await speechInput.press("Escape");
  await speechSetup.getByRole("heading", { name: "Set up a text-to-speech model", exact: true }).waitFor({ state: "hidden" });
  assert.ok(await speechTask.isChecked());
  assert.equal(await imageUrl.inputValue(), "http://127.0.0.1:12345/v1");
  assert.equal(await imageSetup.getByLabel(manualModelId, { exact: true }).inputValue(), imageModel);
  await speechTask.uncheck();
  const musicTask = welcome.getByRole("checkbox", { name: "Create music" });
  await musicTask.check();
  const musicForm = welcome.getByRole("heading", { name: "Set up a music generation model" });
  await musicForm.waitFor();
  await musicTask.uncheck();
  await musicForm.waitFor({ state: "hidden" });
  await imageSetup.getByRole("button", { name: "Add", exact: true }).click();
  const imageSave = page.waitForResponse((response) => response.url().endsWith("/api/model-configs/batch"));
  await imageSetup.getByRole("button", { name: "Save service" }).click();
  const imageReceipt = await imageSave;
  assert.ok(imageReceipt.ok(), await imageReceipt.text());
  const [savedImage] = await imageReceipt.json();
  configuredIds.push(savedImage.id);
  const imagePicker = welcome.getByRole("combobox", { name: "Choose a text-to-image model" });
  assert.equal(await imagePicker.inputValue(), savedImage.id);
  assert.equal(await videoPicker.inputValue(), configured.id);
  const isFirstNodeRequest = (request) =>
    request.url().endsWith(projectPath + "/commands") &&
    request.method() === "POST" && request.postData()?.includes(configured.id);
  const dismissed = () => page.evaluate(() => localStorage.getItem("opendirector.modelSetup.v1"));
  const importing = page.waitForEvent("filechooser");
  await welcome.getByRole("button", { name: "Import media", exact: true }).click();
  await (await importing).setFiles([]);
  assert.equal(await dismissed(), null);
  assert.ok(await imageTask.isChecked());
  assert.equal(await videoPicker.inputValue(), configured.id);
  await page.route("**/api/example-canvases/video-canvas/download", (route) => route.fulfill({ status: 503 }));
  await welcome.getByRole("button", { name: "Open an example canvas", exact: true }).click();
  await welcome.getByRole("alert").filter({ hasText: "HTTP 503" }).waitFor();
  assert.equal(await page.locator(".cw-example-dialog").count(), 0);
  assert.equal(await dismissed(), null);
  assert.ok(await imageTask.isChecked());
  assert.equal(await videoPicker.inputValue(), configured.id);

  let rejectedPayload;
  await page.route("**" + projectPath + "/commands", (route) => {
    if (!rejectedPayload && isFirstNodeRequest(route.request())) {
      rejectedPayload = route.request().postDataJSON().payload;
      return route.fulfill({ status: 422, json: { detail: "Fixture rejected the first node" } });
    }
    return route.continue();
  });
  await start.click();
  await welcome.getByRole("alert").getByText("Fixture rejected the first node").waitFor();
  assert.ok(await videoTask.isChecked());
  assert.ok(await imageTask.isChecked());
  assert.equal(await videoPicker.inputValue(), configured.id);
  assert.equal(await page.locator(".react-flow__node").count(), 0);
  assert.equal(await dismissed(), null);
  assert.equal(new URL(page.url()).searchParams.get("setup"), "welcome");
  const savingNode = page.waitForRequest(isFirstNodeRequest);
  await start.click();
  const retried = await savingNode;
  assert.deepEqual(retried.postDataJSON().payload, rejectedPayload);
  const receipt = await retried.response();
  assert.ok(receipt?.ok(), await receipt?.text());
  await page.locator(".react-flow__node").first().waitFor();
  await welcome.waitFor({ state: "hidden" });
  assert.equal(await dismissed(), "dismissed");
  await page.waitForURL(`${base}/projects/${projectId}?from=onboarding`);
  const canvas = await page.request.get(base + projectPath + "/canvas", { headers });
  assert.ok(canvas.ok());
  const { snapshot } = await canvas.json();
  assert.deepEqual(snapshot.canvasItems.map((item) => item.kind).sort(), ["image", "video"]);
  assert.deepEqual(snapshot.generationSpecs.map((spec) => spec.modelConfigId).sort(), [configured.id, savedImage.id].sort());
  const [left, right] = [...snapshot.canvasItems].sort((a, b) => a.position.x - b.position.x);
  assert.ok(right.position.x >= left.position.x + left.width);

  await page.reload();
  await page.locator(".react-flow__node").first().waitFor();
  assert.equal(await welcome.isVisible(), false);

  const existing = await (await page.request.get(base + projectPath + "/assistant", { headers: assistantHeaders })).json();
  const modelConfigs = await (await page.request.get(base + "/api/model-configs", { headers })).json();
  const priorLanguage = modelConfigs.find(item => item.modelId === "fixture-agent");
  assert.ok(priorLanguage && priorLanguage.id !== savedLanguage.id);
  showPriorLanguageModel = true;
  await page.evaluate(({ projectId, conversationId, apiModel, priorModel }) => {
    localStorage.setItem(`opendirector.agent-selection:${projectId}:${conversationId ?? "default"}`,
      JSON.stringify({ runtime: "codex", runtimeModel: priorModel, harnessModels: { codex: priorModel }, agent: apiModel }));
  }, { projectId, conversationId: existing.conversationId, apiModel: savedLanguage.id, priorModel: priorLanguage.id });
  const queriedHarnessModels = [];
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (url.pathname === "/api/harness-generation") queriedHarnessModels.push(url.searchParams.get("model_id"));
  });
  await page.goto(url + "?setup=welcome&from=onboarding");
  await getStarted.click();
  await assistantTitle.waitFor();
  await chooseHarness();
  assert.equal(await welcome.getByRole("searchbox", { name: "Search language models" }).count(), 0);
  const harnessAssistant = await page.request.get(base + projectPath + "/assistant", { headers: assistantHeaders });
  assert.ok(harnessAssistant.ok(), await harnessAssistant.text());
  const harnessDraft = await harnessAssistant.json();
  assert.equal(harnessDraft.runtime, "codex");
  assert.equal(harnessDraft.modelSelections.agent, savedLanguage.id);
  assert.equal(harnessDraft.runtimeModel, null);
  assert.equal(harnessDraft.harnessModels.codex, null);
  assert.ok(!queriedHarnessModels.includes(priorLanguage.id));
  showPriorLanguageModel = false;
  await welcome.getByRole("button", { name: "Back", exact: true }).click();
  await welcome.getByRole("heading", { name: "Choose an existing harness" }).waitFor();
  await welcome.getByRole("button", { name: /^OpenCode/ }).click();
  const harnessLanguage = welcome.getByRole("searchbox", { name: "Search language models" });
  await harnessLanguage.waitFor();
  await welcome.getByRole("button", { name: new RegExp(`^${languageModel}`) }).click();
  await welcome.getByRole("heading", { name: "Choose how to create" }).waitFor();
  const openCodeAssistant = await page.request.get(base + projectPath + "/assistant", { headers: assistantHeaders });
  assert.ok(openCodeAssistant.ok(), await openCodeAssistant.text());
  assert.equal((await openCodeAssistant.json()).runtime, "opencode");
  assert.equal((await openCodeAssistant.json()).modelSelections.agent, savedLanguage.id);
  await welcome.getByRole("button", { name: "Back", exact: true }).click();
  await harnessLanguage.waitFor();
  await welcome.getByRole("button", { name: "Back", exact: true }).click();
  await welcome.getByRole("heading", { name: "Choose an existing harness" }).waitFor();
  await welcome.getByRole("button", { name: "Back", exact: true }).click();
  await assistantTitle.waitFor();

  showBlockedImage = true;
  await page.goto(url + "?setup=welcome");
  await getStarted.click();
  await chooseHarness();
  await canvasMode.click();
  assert.ok(await enter.isDisabled(), "A paused image model cannot unlock the canvas");
  await imageTask.check();
  const blocked = welcome.getByRole("listitem").filter({ hasText: "fixture-image" });
  await blocked.getByText("Service paused").waitFor();
  assert.equal(await welcome.getByText("You still need a compatible text-to-image model.").count(), 0);
  await blocked.getByRole("button", { name: "Edit service", exact: true }).click();
  assert.ok(await welcome.getByRole("form", { name: "Edit service" }).isVisible());
  await welcome.getByRole("button", { name: "Cancel", exact: true }).press("Escape");
  await blocked.getByText("Service paused").waitFor();
  await page.route("**/api/model-configs/availability", (route) => route.fulfill({
    json: {
      models: [{
        ...blockedImage,
        operations: blockedImage.operations.map((operation) => ({ ...operation, status: "available", reasonCode: "available" })),
      }],
    },
  }));
  const recheck = page.waitForRequest((request) =>
    request.url().endsWith("/model-configs/availability") && request.postDataJSON()?.manual);
  await blocked.getByRole("button", { name: "Retry", exact: true }).click();
  await recheck;
  await welcome.getByRole("combobox", { name: "Choose a text-to-image model" }).waitFor();
  assert.ok(await welcome.getByRole("button", { name: "Import media", exact: true }).isEnabled(), "One ready image model unlocks the canvas");

  assert.equal(await welcome.getByRole("button", { name: "Set up a local image model" }).count(), 0,
    "A ready local image model already selected for the task does not offer a duplicate local setup entry");
  assert.equal(await imagePicker.inputValue(), localImageId);
  await start.click();
  await welcome.waitFor({ state: "hidden" });
  const localCanvas = await page.request.get(base + projectPath + "/canvas", { headers });
  assert.ok(localCanvas.ok());
  assert.deepEqual((await localCanvas.json()).snapshot.generationSpecs.map(spec => spec.modelConfigId).sort(),
    [configured.id, savedImage.id, localImageId].sort());

  onlyLanguage = true;
  // An unavailable model catalog cannot be bypassed, even on a project deep link.
  failCatalog = true;
  await page.evaluate(() => {
    localStorage.removeItem("opendirector.modelSetup.v1");
    localStorage.removeItem("opendirector.workspaceMode.v1");
  });
  await page.setViewportSize({ width: 375, height: 640 });
  await page.goto(url + "?from=mode-choice");
  await welcomeTitle.waitFor();
  await welcome.getByRole("alert").waitFor();
  assert.equal(await enter.count(), 0);
  await getStarted.click();
  assert.equal(await agentMode.count(), 0);
  assert.ok(await configureLanguage.isDisabled());
  failCatalog = false;
  await welcome.getByRole("button", { name: "Reload", exact: true }).click();
  await chooseHarness();
  assert.ok(await canvasMode.isVisible());
  const commands = [];
  page.on("request", (request) => {
    if (request.method() === "POST" && request.url().endsWith(projectPath + "/commands"))
      commands.push(request.postDataJSON());
  });
  const canvasRegion = page.getByTestId("canvas-region");
  const chat = page.locator("#canvas-assistant");
  await agentMode.press("Enter");
  await welcome.waitFor({ state: "hidden" });
  await chat.waitFor();
  assert.equal(await canvasRegion.isVisible(), false);
  assert.equal(await savedMode(), "agent");
  assert.equal(await dismissed(), "chat-ready");
  assert.equal(new URL(page.url()).search, "?from=mode-choice");
  await page.reload();
  await page.locator('.cw-workspace[aria-busy="false"][data-workspace-mode="agent"]').waitFor();
  assert.equal(await welcome.isVisible(), false);
  await page.evaluate(() => {
    localStorage.removeItem("opendirector.workspaceMode.v1");
    localStorage.removeItem("opendirector.modelSetup.v1");
  });
  assert.equal(await savedMode(), null, "The chat route starts from a profile without a chosen mode");
  assert.equal(await dismissed(), null);
  await page.goto(url + "?setup=welcome");
  await getStarted.click();
  await chooseHarness();
  await canvasMode.click();
  assert.ok(await chatStart.isEnabled(), "Only language models keep the canvas blocked");
  await welcome.locator("#welcome-language").selectOption("zh-CN");
  const zhImage = welcome.getByRole("checkbox", { name: "生成一张图片" });
  await zhImage.check();
  await welcome.getByRole("button", { name: "部署本地图片模型" }).click();
  await page.getByRole("dialog", { name: "本地图片模型", exact: true }).getByRole("button", { name: "返回图片设置" }).click();
  await zhImage.uncheck();
  const chatStartZh = welcome.getByRole("button", { name: "改用对话创作", exact: true });
  await chatStartZh.waitFor();
  await welcome.locator("#welcome-language").selectOption("en-US");
  await chatStart.click();
  await welcome.waitFor({ state: "hidden" });
  await chat.waitFor();
  assert.equal(await canvasRegion.isVisible(), false);
  assert.equal(await savedMode(), "agent");
  assert.equal(await dismissed(), "chat-ready");
  const settings = page.locator("#settings-dialog");
  for (const locale of ["en-US", "zh-CN"]) {
    const zh = locale === "zh-CN";
    for (const width of [390, 1440]) {
      await page.setViewportSize({ width, height: width === 390 ? 844 : 900 });
      await page.getByTestId("workspace-mode-canvas").click();
      const notice = settings.locator(".cw-settings-notice");
      await notice.getByText(zh ? "首次进入画布前，请先配置一个图片或视频生成模型。" :
        "Set up an image or video generation model before entering the canvas for the first time.").waitFor();
      assert.ok(await notice.getByRole("button", { name: zh ? "进入画布" : "Enter canvas" }).isDisabled());
      await notice.getByRole("button", { name: zh ? "回到对话" : "Back to chat" }).waitFor();
      const categories = settings.locator(".cw-model-categories");
      const bounds = await settings.locator(".cw-settings-body").boundingBox();
      const message = await notice.boundingBox();
      for (const button of await categories.getByRole("button").all()) {
        const rect = await button.boundingBox();
        assert.ok(rect && rect.y >= message.y + message.height &&
          rect.x >= bounds.x && rect.x + rect.width <= bounds.x + bounds.width &&
          rect.y + rect.height <= bounds.y + bounds.height,
          `${locale} ${width}px: ${await button.innerText()} must be fully inside settings and below the notice`);
        assert.ok(await button.evaluate(el => {
          const { x, y, width, height } = el.getBoundingClientRect();
          return el.contains(document.elementFromPoint(x + width / 2, y + height / 2));
        }), "The visible category must receive the pointer");
      }
      const audio = categories.getByRole("button", { name: zh ? "音频" : "Audio", exact: true });
      await audio.click();
      assert.equal(await audio.getAttribute("aria-pressed"), "true");
      await categories.getByRole("button", { name: zh ? "概览" : "Overview", exact: true }).click();
      assert.equal(
        await settings.locator("#model-setup-language").count(),
        0,
        "the model setup panel keeps no second language switch",
      );
      await settings
        .getByRole("button", { name: zh ? "通用" : "General", exact: true })
        .click();
      const language = settings.locator("#settings-language");
      assert.equal(await language.inputValue(), locale);
      if (width === 1440) await language.selectOption(zh ? "en-US" : "zh-CN");
      await page.keyboard.press("Escape");
      await settings.waitFor({ state: "hidden" });
    }
  }
  assert.equal(await savedMode(), "agent");
  await page.getByTestId("workspace-mode-canvas").click();
  await settings.waitFor();
  await settings.locator(".cw-settings-notice").getByRole("button", { name: "Back to chat" }).click();
  await settings.waitFor({ state: "hidden" });
  await page.locator('.cw-workspace[data-workspace-mode="agent"]').waitFor();
  assert.equal(await dismissed(), "chat-ready");
  assert.equal(await savedMode(), "agent");
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.getByTestId("workspace-float-chat").click();
  await settings.waitFor();
  assert.equal(await dismissed(), "chat-ready");
  await page.keyboard.press("Escape");
  assert.equal(await chat.getAttribute("data-floating"), null);
  await page.getByTestId("workspace-float-chat").click();
  await settings.getByRole("button", { name: "Add service", exact: true }).click();
  await settings.getByLabel("Service URL (Base URL)").fill("http://127.0.0.1:12345/v1");
  await settings.getByRole("button", { name: "Add manually", exact: true }).click();
  await settings.getByLabel(manualModelId, { exact: true }).fill(chatImageModel);
  await settings.getByRole("button", { name: "Add", exact: true }).click();
  const chatModelSaved = page.waitForResponse(response => response.url().endsWith("/api/model-configs/batch"));
  await settings.getByRole("button", { name: "Save service", exact: true }).click();
  const receiptFromSettings = await chatModelSaved;
  assert.ok(receiptFromSettings.ok());
  configuredIds.push(...(await receiptFromSettings.json()).map(model => model.id));
  await settings.getByRole("button", { name: "Enter canvas" }).click();
  await page.locator('.cw-workspace[data-workspace-mode="canvas"] #canvas-assistant[data-floating="true"]').waitFor();
  assert.equal(await dismissed(), "dismissed");
  onlyLanguage = false;
  showBlockedImage = false;
  await page.setViewportSize({ width: 375, height: 640 });
  await page.goto(url + "?setup=welcome");
  await getStarted.click();
  await chooseHarness();
  assert.ok(await agentMode.isVisible());
  await canvasMode.click();
  await enter.click();
  await welcome.waitFor({ state: "hidden" });
  await canvasRegion.waitFor();
  assert.equal(await chat.isVisible(), false);
  assert.equal(await savedMode(), "canvas");

  await page.goto(url + "?setup=welcome");
  await getStarted.click();
  await chooseHarness();
  await page.evaluate(() => {
    const setItem = Storage.prototype.setItem;
    Storage.prototype.setItem = function (key, value) {
      if (key === "opendirector.workspaceMode.v1")
        throw new DOMException("Storage write denied", "SecurityError");
      return setItem.call(this, key, value);
    };
  });
  await agentMode.click();
  await welcome.waitFor({ state: "hidden" });
  await page.getByText("Switched modes. This browser could not save your preference.", { exact: true }).waitFor();
  assert.equal(await page.locator(".cw-workspace").getAttribute("data-workspace-mode"), "agent");
  assert.equal(await savedMode(), "canvas");
  assert.deepEqual(commands, []);
  assert.deepEqual(errors, []);
  await checkFirstRunLayout();
  console.log("Browser first-run workspace selection, model setup, cancellation, retry and layout passed");
} finally {
  await browser.close();
  for (const id of configuredIds) await fetch(base + "/api/model-configs/" + id, { method: "DELETE", headers });
}
