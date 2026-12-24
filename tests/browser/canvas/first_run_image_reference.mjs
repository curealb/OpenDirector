import assert from "node:assert/strict";
import { launchBrowser } from "../engine.mjs";

const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
const headers = { "X-OpenDirector-Request": "1", "Content-Type": "application/json" };
const health = await fetch(base + "/api/creation-test-health", { headers });
assert.ok(health.ok && (await health.json()).isolated, "Requires an isolated creation API");

async function createProject(label) {
  const projectId = crypto.randomUUID();
  const projectPath = `/api/creation/projects/${projectId}`;
  const create = await fetch(base + projectPath + "/commands", {
    method: "POST", headers,
    body: JSON.stringify({
      projectId, commandId: crypto.randomUUID(), type: "project.create",
      payload: { name: `${label} ${projectId.slice(0, 8)}` },
    }),
  });
  assert.ok(create.ok, await create.text());
  return { projectId, projectPath };
}

const snapshot = async (projectPath) => {
  const response = await fetch(base + projectPath, { headers });
  if (!response.ok) assert.fail(await response.text());
  return response.json();
};
const until = async (read, matches, label) => {
  const deadline = Date.now() + 20000;
  while (true) {
    const value = await read();
    if (matches(value)) return value;
    assert.ok(Date.now() < deadline, `${label}: ${JSON.stringify(value)}`);
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
};
const within = (promise, label, ms = 5000) =>
  Promise.race([
    promise,
    new Promise((_, reject) => setTimeout(() => reject(new Error(label)), ms)),
  ]);

const defaultAgent = {
  id: "default", label: "Default", group: "default", modelSource: "settings",
  modelOverride: false, available: true, status: "ready",
};

async function prepareFirstRun(browser, { projectPath, viewport, assistantOpen = true }) {
  const page = await browser.newPage({ locale: "en-US", viewport });
  page.setDefaultTimeout(20000);
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.addInitScript(({ assistantOpen }) => {
    localStorage.setItem("opendirector.locale.v1", "en-US");
    if (!assistantOpen) {
      localStorage.setItem("opendirector.assistant-layout.v1", JSON.stringify({
        width: null, side: "right", open: false,
      }));
    }
  }, { assistantOpen });
  await page.route("**/assistant/runtimes/default/status", (route) =>
    route.fulfill({ json: defaultAgent }));
  await page.route(/\/api\/model-configs$/, async (route) => {
    const response = await route.fetch();
    const configs = await response.json();
    await route.fulfill({
      response,
      json: configs.filter((item) => item.modelId === "fixture-agent" || item.modelId === "fixture-image"),
    });
  });
  const assistantIntercepted = Promise.withResolvers();
  const assistantRelease = Promise.withResolvers();
  let holdAssistantGets = false;
  let heldAssistantGets = 0;
  await page.route(`**${projectPath}/assistant`, async (route) => {
    if (holdAssistantGets && route.request().method() === "GET") {
      heldAssistantGets += 1;
      assistantIntercepted.resolve(heldAssistantGets);
      await assistantRelease.promise;
    }
    await route.continue();
  });
  const url = `${base}/ai-tool/ai-canvas/${projectPath.split("/").at(-1)}`;
  const welcome = page.locator("dialog.cw-welcome");
  await page.goto(`${url}?setup=welcome&from=onboarding`);
  await welcome.getByRole("heading", { name: "Welcome to OpenDirector" }).waitFor();
  await welcome.getByRole("button", { name: "Get started", exact: true }).click();
  await welcome.getByRole("heading", { name: "Connect an LLM" }).waitFor();
  await welcome.getByRole("button", { name: "Set up a language model", exact: true }).click();
  await welcome.getByRole("button", { name: /^fixture-agent/ }).click();
  await welcome.getByRole("heading", { name: "Choose how to create" }).waitFor();
  await welcome.getByRole("button", { name: "Create on canvas", exact: true }).click();
  await welcome.getByRole("heading", { name: "How would you like to start your canvas?" }).waitFor();
  await welcome.getByRole("checkbox", { name: "Generate an image" }).check();
  const start = welcome.getByRole("button", { name: "Start creating", exact: true });
  await start.waitFor();
  assert.ok(await start.isEnabled());
  const composer = page.locator(".cw-composer-dock");
  const prompt = composer.locator('[contenteditable="true"]').first();
  const node = page.locator(".react-flow__node").first();
  const panel = page.locator("#canvas-assistant");
  const chatEditor = panel.locator(".cw-chat-reference-editor");
  return {
    page, welcome, errors, start, composer, prompt, node, panel, chatEditor,
    assistantIntercepted,
    releaseAssistant: () => {
      holdAssistantGets = false;
      assistantRelease.resolve();
    },
    async startFirstRun({ holdAssistant = false } = {}) {
      if (holdAssistant) holdAssistantGets = true;
      await start.click();
      await welcome.waitFor({ state: "hidden" });
      await node.waitFor();
      await composer.waitFor({ state: "attached" });
      await prompt.waitFor({ state: "attached" });
    },
    async focusPrompt() {
      await page.waitForFunction(() => {
        const active = document.activeElement;
        return Boolean(active?.closest(".cw-composer-dock") && active.matches('[contenteditable="true"]'));
      });
      assert.equal(await prompt.getAttribute("aria-label"), "Prompt");
      assert.ok(await prompt.evaluate((element) => element === document.activeElement));
    },
    async assertNoPendingError() {
      await panel.waitFor();
      assert.equal(await panel.locator("[data-pending-references]").count(), 0);
      assert.equal(await panel.locator(".cw-pending-reference.is-invalid").count(), 0);
      assert.equal(await panel.getByText(/There is no saved asset yet/).count(), 0);
    },
  };
}

const browser = await launchBrowser();
try {
  {
    const { projectPath } = await createProject("First-run image reference");
    const flow = await prepareFirstRun(browser, {
      projectPath, viewport: { width: 1280, height: 800 },
    });
    const { page, composer, prompt, panel, chatEditor } = flow;
    await page.evaluate(() => {
      document.dispatchEvent(new KeyboardEvent("keydown", { key: " ", code: "Space", bubbles: true }));
    });
    await flow.startFirstRun({ holdAssistant: true });
    assert.equal(await composer.evaluate((element) => element.inert), true,
      "the composer starts inert while canvas space-panning is held");
    assert.equal(await prompt.evaluate((element) => element === document.activeElement), false);
    await within(flow.assistantIntercepted.promise, "assistant GET was not intercepted before release");
    await page.evaluate(() => {
      document.dispatchEvent(new KeyboardEvent("keyup", { key: " ", code: "Space", bubbles: true }));
    });
    await flow.focusPrompt();
    await flow.assertNoPendingError();
    await panel.getByText("Loading conversation…").waitFor();
    flow.releaseAssistant();
    await panel.getByText("Loading conversation…").waitFor({ state: "hidden" });
    await panel.locator('.cw-chat-reference-editor[contenteditable="true"]').waitFor();
    await page.waitForTimeout(250);
    assert.ok(await prompt.evaluate((element) => element === document.activeElement),
      "a loading chat must not steal focus from the node prompt");
    assert.equal(await chatEditor.evaluate((element) => element === document.activeElement), false);
    await flow.assertNoPendingError();
    await page.getByRole("button", { name: "Switch to hand tool", exact: true }).evaluate((element) => element.click());
    await page.waitForTimeout(250);
    assert.equal(await prompt.evaluate((element) => element === document.activeElement), false,
      "a programmatic composer remount after successful focus must not re-focus the prompt");
    assert.equal(await page.evaluate(() => document.activeElement?.classList.contains("cw-workspace")), true);
    await page.getByRole("button", { name: "Switch to select tool", exact: true }).evaluate((element) => element.click());
    await chatEditor.click();
    await chatEditor.pressSequentially("@");
    const picker = page.getByRole("dialog", { name: "Reference project assets", exact: true });
    await picker.waitFor();
    const emptyOption = picker.getByRole("option").filter({ hasText: "Image" }).first();
    await emptyOption.waitFor();
    assert.equal(await emptyOption.getAttribute("aria-disabled"), "true");
    assert.match(await emptyOption.innerText(), /There is no saved asset yet/);
    await page.keyboard.press("Escape");
    await picker.waitFor({ state: "hidden" });
    await chatEditor.fill("");
    await prompt.fill("A quiet harbor at dawn");
    const generate = composer.getByRole("button", { name: "Generate", exact: true });
    await generate.waitFor();
    await until(() => generate.isEnabled(), Boolean, "generate button enabled");
    await generate.click();
    const finished = await until(() => snapshot(projectPath), (value) =>
      value.jobs.some((job) => job.status === "succeeded") || value.jobs.some((job) => job.status === "failed"),
      "fixture image generation completes");
    const job = finished.jobs.find((entry) => entry.status === "succeeded");
    assert.ok(job, `fixture image generation failed: ${JSON.stringify(finished.jobs)}`);
    assert.ok(job.asset || job.outputAssetId || job.resultAssetId || job.deliveredAssetId || job.assetId);
    await page.waitForFunction(() => {
      const root = document.querySelector(".react-flow__node");
      return Boolean(root && root.querySelector("img"));
    }, null, { timeout: 20000 });
    await chatEditor.click();
    await chatEditor.pressSequentially("@");
    await picker.waitFor();
    const filledOption = picker.getByRole("option").filter({ hasText: "Image" }).first();
    await filledOption.waitFor();
    assert.notEqual(await filledOption.getAttribute("aria-disabled"), "true");
    await filledOption.click();
    await picker.waitFor({ state: "hidden" });
    const chip = chatEditor.locator("[data-reference]");
    await chip.waitFor();
    const reference = JSON.parse(await chip.getAttribute("data-reference"));
    assert.match(reference.name, /^Image/);
    assert.deepEqual(flow.errors, []);
  }
  {
    const { projectPath } = await createProject("First-run closed chat reference");
    const flow = await prepareFirstRun(browser, {
      projectPath, viewport: { width: 1280, height: 800 }, assistantOpen: false,
    });
    const { page, node, panel, chatEditor } = flow;
    await flow.startFirstRun();
    await flow.focusPrompt();
    assert.equal(await page.locator(".cw-chat-button").getAttribute("aria-expanded"), "false");
    await page.locator(".cw-chat-button").click();
    await panel.locator('.cw-chat-reference-editor[contenteditable="true"]').waitFor();
    await page.waitForTimeout(250);
    assert.ok(await chatEditor.evaluate((element) => element === document.activeElement),
      "an explicit chat open still focuses the chat editor");
    await flow.assertNoPendingError();
    await node.click({ position: { x: 24, y: 44 } });
    const invalid = panel.locator("[data-pending-references] .cw-pending-reference.is-invalid");
    await invalid.waitFor();
    assert.match(await invalid.innerText(), /There is no saved asset yet/);
    assert.deepEqual(flow.errors, []);
  }
  {
    const { projectPath } = await createProject("First-run narrow chat reference");
    const flow = await prepareFirstRun(browser, {
      projectPath, viewport: { width: 640, height: 800 },
    });
    const { page, prompt, panel } = flow;
    await flow.startFirstRun();
    await flow.focusPrompt();
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.locator(".cw-workspace[data-narrow=false]").waitFor();
    await panel.locator('.cw-chat-reference-editor[contenteditable="true"]').waitFor();
    await page.waitForTimeout(250);
    assert.equal(await page.locator(".cw-chat-button").getAttribute("aria-expanded"), "true");
    assert.ok(await prompt.evaluate((element) => element === document.activeElement));
    await flow.assertNoPendingError();
    assert.deepEqual(flow.errors, []);
  }
  console.log("First-run image canvas focus, suppression, explicit empty references, and post-generation references passed");
} finally {
  await browser.close();
}
