import test from "node:test";
import assert from "node:assert/strict";
import { launchBrowser } from "../engine.mjs";
import { mkdir, readFile } from "node:fs/promises";
import { join } from "node:path";
import { createHash } from "node:crypto";
import { playDownloadedMp4 } from "../play_downloaded_mp4.mjs";
import { execFileSync } from "node:child_process";
import { once } from "node:events";
import { createServer } from "node:http";
import { setTimeout as delay } from "node:timers/promises";

test("double_shift_chat", async () => {
  /** A held Enter must save the inline project title without reopening its editor. */

  const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
  const api = process.env.CREATION_API_URL ?? "http://127.0.0.1:8019";
  const headers = { "X-OpenDirector-Request": "1", "Content-Type": "application/json" };
  async function call(path, body) {
    const response = await fetch(api + path, { headers, ...(body ? { method: "POST", body: JSON.stringify(body) } : {}) });
    assert.ok(response.ok, await response.clone().text());
    return response.json();
  }
  assert.equal((await call("/api/creation-test-health")).isolated, true);
  const id = crypto.randomUUID();
  const initial = `Title ${id.slice(0, 8)}`;

  await call(`/api/creation/projects/${id}/commands`, {
    projectId: id, commandId: crypto.randomUUID(), type: "project.create", payload: { name: initial },
  });
  const browser = await launchBrowser();
  try {
    const page = await browser.newPage({ locale: "en-US" });
    await page.addInitScript(() => localStorage.setItem("opendirector.modelSetup.v1", "dismissed"));
    await page.goto(`${base}/ai-tool/ai-canvas/${id}`);
    const trigger = page.locator(".cw-project-chevron");
    await trigger.waitFor();
    await page.locator('.cw-workspace[aria-busy="false"]').waitFor();
    // Canvas mode now starts with chat expanded; establish the closed state
    // before testing the shortcut's open/focus/close cycle.
    await page.getByRole("button", { name: "Collapse AI chat", exact: true }).click();
    await trigger.focus();
    const tap = async () => { await page.keyboard.press("Shift"); await page.keyboard.press("Shift"); };
    await tap();
    const editor = page.locator('#canvas-assistant [contenteditable="true"]').first();
    await editor.waitFor();
    await page.waitForFunction(() => document.activeElement?.closest('#canvas-assistant [contenteditable="true"]'));
    await page.keyboard.insertText("Keep this draft");
    await tap();
    await page.waitForFunction(() => document.querySelector("#canvas-assistant").hidden);
    // Focus returns in the effect after the panel hides.
    await page.waitForFunction(() => document.activeElement?.classList.contains("cw-project-chevron"));
    await tap();
    await editor.waitFor();
    assert.ok((await editor.textContent()).includes("Keep this draft"));
    console.log("PASS double Shift: toggles chat, focuses input, restores focus and preserves draft");
  } finally { await browser.close(); }
});

test("jiuwenswarm_picker", async () => {
  /** Real UI and draft API; CLI readiness/model discovery are response fixtures. */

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
    // Skip the first-run model setup welcome; it covers the canvas.
    await page.addInitScript(() => {
      localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
      localStorage.setItem("opendirector.locale.v1", "zh-CN");
    });
    page.setDefaultTimeout(20000);
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    const headers = { "X-OpenDirector-Request": "1" };
    assert.equal(
      (
        await (
          await page.request.get(base + "/api/creation-test-health", { headers })
        ).json()
      ).isolated,
      true,
    );
    const projectId = crypto.randomUUID();
    const projectPath = `/api/creation/projects/${projectId}`;
    const created = await page.request.post(base + projectPath + "/commands", {
      headers,
      data: {
        projectId,
        commandId: crypto.randomUUID(),
        type: "project.create",
        payload: { name: `JiuwenSwarm picker ${projectId.slice(0, 8)}` },
      },
    });
    assert.equal((await created.json()).status, "applied");
    const harness = {
      group: "harness", modelSource: "cli", available: true,
      modelOverride: true, supportsSkills: true, supportsAsk: false,
    };
    const antigravity = { ...harness, id: "antigravity", label: "Antigravity", status: "ready" };
    const jiuwen = { ...harness, id: "jiuwenswarm", label: "JiuwenSwarm", status: "needs_configuration" };
    const defaultRuntime = {
      id: "default", label: "Default", group: "default", modelSource: "settings",
      available: true, status: "ready", modelOverride: false, supportsAsk: true,
    };
    const inventory = /\/assistant\/runtimes(?:\?.*)?$/;
    await page.route(inventory, route => route.fulfill({ json: [antigravity, defaultRuntime, jiuwen] }));
    await page.route(/\/assistant\/runtimes\/jiuwenswarm\/status(?:\?.*)?$/, (route) =>
      route.fulfill({ json: jiuwen }));
    await page.route(/\/assistant\/runtimes\/jiuwenswarm\/models(?:\?.*)?$/, (route) =>
      route.fulfill({
        json: [
          {
            id: "swarm-model#0",
            label: "Swarm Local",
            isDefault: true,
            efforts: [],
          },
          { id: "swarm-model#1", label: "Swarm Alternate", efforts: [] },
        ],
      }),
    );
    await page.route(/\/assistant\/runtimes\/antigravity\/status(?:\?.*)?$/, (route) =>
      route.fulfill({ json: antigravity }));
    await page.route(/\/assistant\/runtimes\/antigravity\/models(?:\?.*)?$/, (route) =>
      route.fulfill({ json: [{ id: "antigravity-model", label: "Antigravity Local", isDefault: true, efforts: [] }] }));
    await page.goto(`${base}/ai-tool/ai-canvas/${projectId}`);
    await page.getByText("已保存到本机", { exact: true }).waitFor();
    headers["X-OpenDirector-Client-Partition"] = await page.evaluate(() =>
      localStorage.getItem("opendirector.clientPartition.v1") ?? "");
    const chatToggle = page.getByRole("button", { name: "与 AI 对话", exact: true });
    if (await chatToggle.getAttribute("aria-expanded") === "false") await chatToggle.click();
    const trigger = page.getByRole("button", { name: /^Agent：/ });
    await trigger.click();
    await page
      .getByRole("menuitemradio")
      .filter({ hasText: "JiuwenSwarm" })
      .click();
    await page.getByRole("heading", { name: "配置 JiuwenSwarm" }).waitFor();
    await page.getByText("尚未配置模型", { exact: true }).waitFor();
    assert.ok(
      await page.getByText("jiuwenswarm-init", { exact: true }).isVisible(),
    );
    jiuwen.status = "ready";
    await page.getByRole("button", { name: "重新检查", exact: true }).click();
    await page
      .getByRole("button", { name: "使用 JiuwenSwarm", exact: true })
      .click();
    await page.getByRole("button", { name: /^Agent：JiuwenSwarm/ }).waitFor();
    assert.equal(
      await page
        .getByRole("button", { name: "使用技能", exact: true })
        .isEnabled(),
      true,
    );
    const editor = page.getByRole("textbox", { name: "消息内容", exact: true });
    await editor.fill("/");
    await page.getByRole("dialog", { name: "使用技能", exact: true }).waitFor();
    await page
      .getByRole("option")
      .filter({ hasText: "character-replacement" })
      .click();
    await page
      .getByLabel("技能：character-replacement", { exact: true })
      .waitFor();
    assert.ok((await editor.getAttribute("data-placeholder")).includes("/"));
    await trigger.click();
    await page
      .getByRole("button", { name: "编辑 JiuwenSwarm 模型", exact: true })
      .click();
    assert.equal(await page.getByText("High", { exact: true }).count(), 0);
    await page
      .getByRole("menuitemradio", { name: "Swarm Alternate", exact: true })
      .click();
    await page
      .getByRole("button", {
        name: "Agent：JiuwenSwarm · Swarm Alternate",
        exact: true,
      })
      .waitFor();
    const deadline = Date.now() + 10000;
    while (true) {
      const saved = await (
        await page.request.get(
          `${base}${projectPath}/assistant`,
          { headers },
        )
      ).json();
      if (
        saved.runtime === "jiuwenswarm" &&
        saved.harnessModels.jiuwenswarm === "swarm-model#1" &&
        saved.skills.includes("character-replacement")
      )
        break;
      assert.ok(Date.now() < deadline, "Runtime selection must be persisted");
      await page.waitForTimeout(100);
    }
    await page.reload();
    if (await chatToggle.getAttribute("aria-expanded") === "false") await chatToggle.click();
    await page
      .getByRole("button", {
        name: "Agent：JiuwenSwarm · Swarm Alternate",
        exact: true,
      })
      .waitFor();
    await page
      .getByLabel("技能：character-replacement", { exact: true })
      .waitFor();
    const toggle = page.locator("[data-assistant-mode-toggle]");
    const ask = page.locator('[data-assistant-mode-option="ask"]');
    const verifyAskDisabledAcrossReload = async () => {
      await toggle.click();
      assert.equal(await ask.isDisabled(), true);
      await page.keyboard.press("Escape");
      const gate = Promise.withResolvers();
      const requested = Promise.withResolvers();
      const hold = async (route) => { requested.resolve(); await gate.promise; await route.fallback(); };
      await page.route(inventory, hold);
      try {
        await page.reload();
        await requested.promise;
        if (await chatToggle.getAttribute("aria-expanded") === "false") await chatToggle.click();
        await toggle.click();
        assert.equal(await ask.isDisabled(), true);
        const received = page.waitForResponse(inventory);
        gate.resolve();
        await (await received).finished();
        assert.equal(await ask.isDisabled(), true);
        await page.keyboard.press("Escape");
      } finally {
        gate.resolve();
        await page.unroute(inventory, hold);
      }
    };
    await verifyAskDisabledAcrossReload();
    await trigger.click();
    const savedAntigravity = page.waitForResponse((response) => response.request().method() === "PUT" &&
      response.url().endsWith("/assistant/draft") && response.request().postDataJSON().runtime === "antigravity");
    await page.getByRole("menuitemradio").filter({ hasText: "Antigravity" }).click();
    assert.ok((await savedAntigravity).ok());
    await verifyAskDisabledAcrossReload();
    assert.deepEqual(errors, []);
    console.log(
      JSON.stringify({
        configurationGuide: true,
        modelSelection: true,
        skillSelectionEnabled: true,
        skillSelectionRestored: true,
        unsupportedEffortHidden: true,
        draftPersisted: true,
        selectionRestored: true,
        jiuwenswarmAskDisabledBeforeAndAfterInventory: true,
        antigravityAskDisabledBeforeAndAfterInventory: true,
        errors,
      }),
    );
  } finally {
    await browser.close();
  }
});

test("antigravity_trace", async () => {
  const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
  const evidence = process.env.TRACE_EVIDENCE_DIR;
  const browser = await launchBrowser();
  const step = (step_index, step_type, state, extra = {}) => JSON.stringify({
    native: { event: "step_update", step_update: { step_index, step_type, state, ...extra } },
  });
  const trace = [
    step(1, "agent_response", "ERROR", { duration_seconds: 689.53, usage: { thinking_tokens: 2794 } }),
    step(2, "tool", "DONE", { tool_info: { parameters: { CommandLine: "echo smoke" }, output: "ok\nCommand exited with code 0." } }),
    step(2, "agent_response", "ACTIVE", { text_delta: "Partial " }),
    step(2, "agent_response", "ACTIVE", { text_delta: "draft" }),
    step(2, "agent_response", "ERROR", { duration_seconds: 12.4, error: { message: "stream reset" } }),
    step(3, "error_message", "DONE", { text_delta: "upstream diagnostic" }),
  ].join("\n") + "\n";

  try {
    for (const locale of ["zh-CN", "en-US"]) {
      const page = await browser.newPage({ locale, viewport: { width: 1280, height: 800 } });
      await page.addInitScript((value) => {
        localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
        localStorage.setItem("opendirector.locale.v1", value);
      }, locale);
      const errors = [];
      page.on("pageerror", (error) => errors.push(error.message));
      const project = crypto.randomUUID(), turn = crypto.randomUUID();
      await page.route(`**/api/creation/projects/${project}/assistant/**`, (route) => {
        const path = new URL(route.request().url()).pathname;
        if (path.endsWith("/antigravity")) return route.fulfill({ body: trace,
          headers: { "X-Trace-Running": "0", "X-Trace-Cursor": "1" } });
        if (path.endsWith("/input")) return route.fulfill({ json: { text: "Motion trace regression" } });
        if (path.endsWith("/jobs")) return route.fulfill({ json: [] });
        return route.fulfill({ status: 404, body: "" });
      });
      await page.goto(`${base}/?traceProject=${project}&turn=${turn}&runtime=antigravity`);
      const failed = locale === "zh-CN" ? "模型回复失败" : "Model response failed";
      const elapsed = locale === "zh-CN" ? "耗时：689.5 秒" : "Elapsed: 689.5s";
      const upstream = locale === "zh-CN" ? "上游错误" : "Upstream error";
      await page.getByText(`${failed} · ${elapsed}`, { exact: true }).waitFor();
      await page.locator(".cw-trace-preview").filter({ hasText: "echo smoke" }).waitFor();
      await page.getByText(`${upstream} · upstream diagnostic`, { exact: true }).waitFor();
      const previews = await page.locator(".cw-trace-preview").allTextContents();
      assert.equal(previews.filter((text) => text === "echo smoke").length, 1);
      assert.match(previews.join("\n"), /stream reset · Partial draft/);
      assert.equal(previews.filter((text) => text.includes("Partial")).length, 1);
      await page.getByText(`${failed} · ${elapsed}`, { exact: true }).click();
      assert.match(await page.locator("details[open] pre").innerText(), /2794/);
      assert.deepEqual(errors, []);
      if (evidence) {
        await mkdir(evidence, { recursive: true });
        await page.screenshot({ path: join(evidence, `antigravity-${locale}.png`), fullPage: true });
      }
      await page.close();
    }
    console.log("Antigravity errors, partial output, duration and usage visible in zh-CN and en-US");
  } finally {
    await browser.close();
  }
});

test("chat_local_editing", async () => {
  /** A new chat project can import, reference, and edit local media without sending a turn. */

  const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
  const headers = { "X-OpenDirector-Request": "1", "Content-Type": "application/json" };
  async function api(path, body) {
    const response = await fetch(base + "/api" + path, {
      headers, ...(body && { method: "POST", body: JSON.stringify(body) }),
    });
    assert.ok(response.ok, await response.clone().text());
    return response.json();
  }
  assert.ok((await api("/creation-test-health")).isolated);
  const models = await api("/model-configs");
  const projectId = crypto.randomUUID();
  const root = "/creation/projects/" + projectId;
  const state = () => api(root);
  const conversation = () => api(root + "/assistant");
  assert.equal((await api(root + "/commands", {
    projectId, commandId: crypto.randomUUID(), type: "project.create",
    payload: { name: "Local editing " + projectId.slice(0, 8) },
  })).status, "applied");
  const name = "Local shot.mp4";
  const buffer = await readFile(new URL("../../fixtures/timeline-text/visual-a.mp4", import.meta.url));
  const fingerprint = "sha256:" + createHash("sha256").update(buffer).digest("hex");
  const browser = await launchBrowser();
  try {
    const page = await browser.newPage({ locale: "en-US", viewport: { width: 390, height: 844 } });
    page.setDefaultTimeout(20000);
    const errors = [], mutations = [];
    page.on("pageerror", error => errors.push(error.message));
    page.on("request", request => {
      if (request.method() === "POST" && /\/assistant\/turns$|\/model-configs(?:\/batch)?$/.test(request.url())) {
        mutations.push(request.url());
      }
    });
    // Run creation_server.py --empty-models for a genuinely empty model database.
    // Shared CI services seed fixture models for other journeys. A fresh service with
    // an empty catalog exercises the same path without any network substitution.
    if (models.length) {
      await page.route("**/api/model-configs", route => route.request().method() === "GET"
        ? route.fulfill({ json: [] }) : route.continue());
    }
    // A returning creator can edit local media after the model configuration is removed.
    await page.addInitScript(() => localStorage.setItem("opendirector.modelSetup.v1", "dismissed"));
    await page.goto(base + "/ai-tool/ai-canvas/" + projectId);
    await page.getByText("Saved on this device", { exact: true }).waitFor({ state: "attached" });
    headers["X-OpenDirector-Client-Partition"] = await page.evaluate(() =>
      localStorage.getItem("opendirector.clientPartition.v1") ?? "");
    const mode = page.getByTestId("workspace-mode-agent");
    await mode.click();
    const assets = page.locator(".cw-creation-assets");
    const openAssets = () => page.locator("button[data-chat-project-assets]").click();
    const draft = page.locator("#canvas-assistant").getByRole("textbox", { name: "Message content", exact: true });
    await draft.fill("Use this clip");
    await openAssets();
    const imported = page.waitForResponse(response => response.url().endsWith("/commands") &&
      response.request().postDataJSON()?.type === "asset.import");
    const uploadPath = "**/api" + root + "/uploads/*";
    const firstUpload = page.waitForRequest(request =>
      request.method() === "PUT" && request.url().includes(root + "/uploads/"));
    let release;
    const holdFirstUpload = new Promise(resolve => { release = resolve; });
    let uploadCount = 0;
    await page.route(uploadPath, async route => {
      if (route.request().method() !== "PUT") return route.continue();
      if (++uploadCount === 1) {
        await holdFirstUpload;
        return route.continue();
      }
      await route.fulfill({ status: 422, json: { detail: "Controlled upload refusal" } });
    });
    try {
      await assets.locator("input[data-project-import]").setInputFiles(
        [name, "Rejected shot.mp4"].map(name => ({ name, mimeType: "video/mp4", buffer })),
      );
      await firstUpload;
      await page.getByTestId("workspace-mode-canvas").click();
      await assets.waitFor({ state: "hidden" });
      await mode.click();
      await assets.getByRole("button", { name: "Importing media…", exact: true }).waitFor();
      assert.equal(uploadCount, 1);
      release();
      await assets.getByRole("alert").filter({ hasText: "Rejected shot.mp4" }).waitFor();
      assert.equal(uploadCount, 2);
    } finally {
      release();
      await page.unroute(uploadPath);
    }
    const receipt = await (await imported).json();
    assert.equal(receipt.status, "applied");
    const initial = await state();
    assert.deepEqual(initial.assets.map(asset => asset.name), [name]);
    const [asset] = initial.assets;
    assert.equal(asset.fingerprint, fingerprint);
    assert.deepEqual(initial.canvasItems, []);
    assert.deepEqual(initial.jobs, []);
    const reference = assets.locator('[data-reference-asset="' + asset.id + '"]');
    await reference.waitFor();
    assert.match(await assets.getByRole("alert").innerText(), /Rejected shot\.mp4/);
    const search = assets.getByRole("textbox", { name: "Find assets" });
    await search.fill("no such video");
    await reference.waitFor({ state: "hidden" });
    await search.fill("Local shot");
    await reference.click();
    await assets.waitFor({ state: "hidden" });
    const deadline = Date.now() + 10000;
    let chat;
    do {
      chat = await conversation();
      if (chat.assets?.some(record => record.id === asset.id)) break;
      assert.ok(Date.now() < deadline, "the referenced asset must be persisted to the unsent draft");
      await new Promise(resolve => setTimeout(resolve, 80));
    } while (true);
    assert.deepEqual(chat.messages, []);
    const part = chat.draftContent.find(part => part.type === "reference");
    assert.equal(part.assetId, asset.id);
    assert.equal(part.fingerprint, fingerprint);
    assert.equal(part.binding, "asset");
    assert.equal((await state()).canvasItems.length, 0);

    await page.setViewportSize({ width: 1540, height: 960 });
    await openAssets();
    const retryOpen = assets.getByRole("button", { name: "Retry opening the new timeline" });
    const projection = new URL("/api" + root + "/canvas", base).href;
    const rejectOpening = async route => {
      if (await retryOpen.isVisible()) {
        await route.fulfill({ status: 503, json: { detail: "Opening interrupted" } });
      } else {
        await route.continue();
      }
    };
    await page.route(projection, rejectOpening);
    await assets.locator("button[data-create-timeline]").click();
    await assets.getByRole("alert").filter({ hasText: "Opening interrupted" }).waitFor();
    const created = await state();
    assert.equal(created.editorDocuments.length, 1);
    assert.equal(created.canvasItems.length, 1);
    await page.unroute(projection, rejectOpening);
    await retryOpen.click();
    const timeline = page.locator(".cw-timeline-dialog");
    const add = timeline.locator(".cw-timeline-library-item").getByRole("button", { name, exact: true });
    await add.click();
    const clip = timeline.locator(".cw-timeline-clip");
    await clip.click();
    await timeline.getByLabel("Playback speed").selectOption("2");
    await timeline.getByRole("button", { name: "Apply edits", exact: true }).click();
    await timeline.waitFor({ state: "hidden" });
    assert.equal(await mode.getAttribute("aria-pressed"), "true");
    const saved = await state();
    const [item] = saved.canvasItems;
    const [document] = saved.editorDocuments;
    assert.deepEqual(saved.editorDocuments.map(editor => editor.id), [created.editorDocuments[0].id]);
    assert.deepEqual(saved.canvasItems.map(node => node.id), [created.canvasItems[0].id]);
    assert.equal(item.kind, "timeline");
    assert.equal(item.binding.objectRef.id, document.id);
    const [savedClip] = document.data.tracks[0].clips;
    assert.equal(savedClip.resource.asset.assetId, asset.id);
    assert.equal(savedClip.resource.asset.fingerprint, fingerprint);
    assert.equal(savedClip.speed, 2);
    await page.reload();
    await openAssets();
    await assets.getByRole("tab", { name: /^Timelines/ }).click();
    await assets.locator('[data-open-timeline="' + item.id + '"]').click();
    await clip.click();
    assert.equal(await timeline.getByLabel("Playback speed").inputValue(), "2");
    assert.deepEqual((await state()).editorDocuments, [document]);
    await timeline.getByRole("button", { name: "Render MP4", exact: true }).click();
    const download = timeline.getByRole("button", { name: "Download MP4", exact: true });
    await download.waitFor({ timeout: 120000 });
    const decoded = await playDownloadedMp4(page, download);
    assert.equal(decoded.width, document.data.width);
    assert.equal(decoded.height, document.data.height);
    assert.ok(Math.abs(decoded.duration - (savedClip.outPoint - savedClip.inPoint) / savedClip.speed) < 0.12);
    const [r, g, b] = decoded.pixel;
    assert.ok(Math.max(r, b) > 100 && Math.min(r, b) < 32 && g < 32, "the solid-color imported video must play");
    await timeline.getByRole("button", { name: "Add rendered video to canvas", exact: true }).click();
    await timeline.getByRole("button", { name: "Added to canvas", exact: true }).waitFor();
    const [output] = (await state()).assets.filter(a => a.provenance.source === "rendered");
    assert.equal(output.provenance.editorDocumentId, document.id);
    assert.equal(output.fingerprint, decoded.fingerprint);
    await timeline.getByRole("button", { name: "Close editor", exact: true }).click();
    await timeline.waitFor({ state: "hidden" });
    const returned = await conversation();
    assert.equal(returned.conversationId, chat.conversationId);
    assert.deepEqual(returned.draftContent, chat.draftContent);
    assert.deepEqual(returned.messages, []);
    assert.deepEqual((await state()).jobs, []);
    assert.deepEqual(mutations, []);
    assert.deepEqual(errors, []);
    console.log(`PASS local chat editing: ${projectId}, imported asset ${asset.id}, reopened timeline ${document.id}; ${models.length ? "empty catalog simulated" : "empty catalog on server"}`);
  } finally {
    await browser.close();
  }
});

test("prompt_optimizer_workspace", async () => {
  /** Chat's selected Agent model handles canvas prompt rewrites. Every provider is loopback-only. */

  const web = new URL(process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179");
  assert.ok(["http:", "https:"].includes(web.protocol) && ["127.0.0.1", "[::1]", "localhost"].includes(web.hostname),
    "CREATION_WEB_URL must be a loopback HTTP origin");
  const base = web.origin;
  const setupSession = crypto.randomUUID();
  const headers = { "X-OpenDirector-Request": "1", "X-OpenDirector-Session": setupSession };
  async function api(path, body, method = body === undefined ? "GET" : "POST") {
    const response = await fetch(base + "/api" + path, {
      method, redirect: "error", headers: { ...headers, "Content-Type": "application/json" },
      ...(body !== undefined && { body: JSON.stringify(body) }),
    });
    assert.ok(response.ok, await response.clone().text());
    return response.status === 204 ? null : response.json();
  }

  async function until(check, label) {
    const end = Date.now() + 20000;
    while (Date.now() < end) {
      if (await check()) return;
      await delay(50);
    }
    throw new Error(label);
  }

  async function provider(name, inputModalities) {
    const calls = [];
    let hold;
    const modelId = name + "-" + setupSession.slice(0, 8);
    const server = createServer(async (req, res) => {
      if (req.method !== "POST" || req.url !== "/v1/chat/completions") {
        res.writeHead(404).end();
        return;
      }
      let text = "";
      for await (const chunk of req) text += chunk;
      const payload = JSON.parse(text);
      calls.push(payload);
      const parts = payload.messages.find(message => message.role === "user").content;
      const draft = typeof parts === "string" ? parts : parts.find(part => part.type === "text" && part.text.includes("Draft:")).text;
      const markers = draft.match(/\[\[OD_REF_\d+\]\]/g) ?? [];
      const gate = hold;
      if (gate) {
        await gate.release.promise;
      }
      if (res.destroyed) return;
      const content = gate ? "A late rewrite that must never reach another draft." : "A steady tracking shot from " + name + ".";
      const delta = { choices: [{ delta: { content: [content, ...markers].join(" ") }, finish_reason: "stop" }] };
      res.writeHead(200, { "Content-Type": "text/event-stream" });
      res.end("data: " + JSON.stringify(delta) + "\n\ndata: [DONE]\n\n");
    });
    server.listen(0, "127.0.0.1");
    await once(server, "listening");
    return {
      modelId, calls, inputModalities, url: "http://127.0.0.1:" + server.address().port + "/v1",
      holdNext() {
        const gate = { release: Promise.withResolvers() };
        hold = gate;
        return { release() { hold = undefined; gate.release.resolve(); } };
      },
      async close() {
        hold?.release.resolve();
        const closed = once(server, "close");
        server.close();
        server.closeAllConnections();
        await closed;
      },
    };
  }

  assert.ok((await api("/creation-test-health")).isolated);
  const clip = execFileSync("ffmpeg", [
    "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=96x64:rate=8", "-t", "3",
    "-c:v", "libx264", "-threads", "1", "-pix_fmt", "yuv420p", "-movflags", "frag_keyframe+empty_moov", "-f", "mp4", "pipe:1",
  ]);
  const sound = execFileSync("ffmpeg", [
    "-nostdin", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000", "-t", "2",
    "-c:a", "pcm_s16le", "-f", "wav", "pipe:1",
  ]);
  const original = "Track the harbor at sunrise.";
  const otherDraft = "Leave this other shot alone.";
  async function project(withMedia) {
    const id = crypto.randomUUID();
    const root = "/creation/projects/" + id;
    const name = "Prompt routing " + id.slice(0, 8);
    const command = async (type, payload) => {
      const receipt = await api(root + "/commands", { type, payload, projectId: id, commandId: crypto.randomUUID() });
      assert.equal(receipt.status, "applied", JSON.stringify(receipt));
    };
    const state = () => api(root);
    await command("project.create", { name });
    await api(root + "/open", {});
    if (withMedia) {
      for (const [label, kind, bytes] of [["harbor.mp4", "video", clip], ["harbor.wav", "audio", sound]]) {
        const handle = crypto.randomUUID();
        const upload = await fetch(base + "/api" + root + "/uploads/" + handle, {
          method: "PUT", redirect: "error", headers: { ...headers, "X-Asset-Name": label, "X-Asset-Kind": kind }, body: bytes,
        });
        assert.ok(upload.ok, await upload.text());
        await command("asset.import", { uploadHandle: handle, name: label, expectedKind: kind });
      }
    }
    const nodes = (withMedia ? [original, otherDraft] : [otherDraft]).map(prompt => ({
      prompt, itemId: crypto.randomUUID(), specId: crypto.randomUUID(),
    }));
    const operations = nodes.flatMap(({ prompt, itemId, specId }, index) => [
      { type: "generationSpec.create", payload: { spec: {
        id: specId, projectId: id, kind: "video", purpose: "generation", prompt,
      } } },
      { type: "canvas.show", payload: { item: {
        id: itemId, projectId: id, kind: "video", title: "Shot " + (index + 1),
        position: { x: 60 + index * 380, y: 80 }, binding: { role: "generation", objectRef: { id: specId } },
      } } },
    ]);
    (await state()).assets.forEach((asset, order) => operations.push({
      type: "reference.add", payload: { reference: {
        id: crypto.randomUUID(), projectId: id, targetSpecId: nodes[0].specId, binding: "pinned", order,
        source: { assetId: asset.id, revision: asset.revision, kind: asset.kind, fingerprint: asset.fingerprint },
      } },
    }));
    await command("creation.batch", { operations });
    await api("/creation/sessions/" + setupSession, undefined, "DELETE");
    return { id, name, root, nodes, state };
  }

  const providers = [], configs = [];
  let browser;
  try {
    for (const [name, modalities] of [["native-media", ["text", "video", "audio"]], ["frames-only", ["text", "image"]]]) {
      const fixture = await provider(name, modalities);
      providers.push(fixture);
      const config = await api("/model-configs", {
        kind: "agent", modelId: fixture.modelId, url: fixture.url, inputModalities: fixture.inputModalities,
        connectionType: "self_hosted", protocol: "openai", authMode: "none", capabilityAutoCheck: false,
      });
      configs.push(config);
    }
    const [native, frames] = providers;
    const [first, second] = configs;
    const source = await project(true), destination = await project(false);
    const [target, bystander] = source.nodes;
    const originalState = await source.state();
    const destinationState = await destination.state();
    browser = await launchBrowser();
    const page = await browser.newPage({ locale: "en-US", viewport: { width: 1720, height: 1080 } });
    page.setDefaultTimeout(20000);
    const pageErrors = [];
    page.on("pageerror", error => pageErrors.push(error.message));
    await page.addInitScript(() => {
      localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
      localStorage.setItem("opendirector.locale.v1", "en-US");
    });
    await page.goto(base + "/ai-tool/ai-canvas/" + source.id);
    await page.locator('.cw-workspace[aria-busy="false"]').waitFor();
    headers["X-OpenDirector-Client-Partition"] = await page.evaluate(() =>
      localStorage.getItem("opendirector.clientPartition.v1") ?? "");
    const mode = name => page.getByTestId("workspace-mode-" + name);
    const selectModel = async config => {
      await mode("agent").click();
      const picker = page.locator("#canvas-assistant .cw-agent-picker .chat-picker-trigger");
      await picker.click();
      await page.getByRole("menuitemradio", { name: config.modelId, exact: true }).click();
      await until(async () => (await api(source.root + "/assistant")).modelSelections.agent === config.id,
        "Chat must persist the explicit choice " + config.modelId);
      assert.ok((await picker.innerText()).includes(config.modelId));
      await mode("canvas").click();
    };
    const prompt = page.getByRole("textbox", { name: "Prompt", exact: true });
    const selectNode = async node => {
      await page.locator('.react-flow__node[data-id="' + node.itemId + '"] .cw-placeholder-symbol').click();
      await prompt.waitFor();
    };
    const visiblePrompt = () => prompt.evaluate(el => el.textContent.replaceAll("\u200b", ""));
    const savedSpec = async () => (await source.state()).generationSpecs.find(spec => spec.id === target.specId);
    const optimize = page.getByRole("button", { name: "Optimize prompt", exact: true });
    const rewriteUrl = "/api" + source.root + "/items/" + target.itemId + "/optimize-prompt";
    async function optimizeAndUndo(config, audioOmitted) {
      const before = await visiblePrompt();
      const savedBefore = await savedSpec();
      const response = page.waitForResponse(r => r.url().endsWith(rewriteUrl));
      await optimize.click();
      const rewritten = await response;
      assert.equal(rewritten.request().postDataJSON().assistantModel.modelId, config.id);
      assert.ok(rewritten.ok(), await rewritten.text());
      const result = await rewritten.json();
      assert.equal(result.audioOmitted, audioOmitted);
      const rewrittenText = result.prompt.split(" [[OD_REF_")[0];
      assert.ok(rewrittenText.startsWith("A steady tracking shot from "));
      await until(async () => (await visiblePrompt()).includes(rewrittenText) && (await savedSpec()).prompt.includes(rewrittenText),
        "The rewrite must appear in the original editor and persist to its spec");
      await prompt.press("ControlOrMeta+z");
      await until(async () => await visiblePrompt() === before && (await savedSpec()).prompt === savedBefore.prompt,
        "Undo must restore the original prompt in the editor and saved project");
      assert.deepEqual((await savedSpec()).promptContent, savedBefore.promptContent);
    }

    await selectModel(second);
    await selectNode(target);
    // Author the draft in the real editor so both inline references and prose have a saved baseline.
    await prompt.press(process.platform === "darwin" ? "Meta+ArrowDown" : "Control+End");
    await page.keyboard.insertText(" Hold the frame.");
    await until(async () => (await savedSpec()).prompt.endsWith("Hold the frame."), "the edited draft must persist");
    const authored = await savedSpec();
    assert.equal(authored.promptContent.filter(part => part.type === "reference").length, 2);
    await optimizeAndUndo(second, true);
    assert.equal(native.calls.length, 0, "the more capable first provider cannot replace Chat's chosen model");
    assert.equal(frames.calls.length, 1);
    const framePayload = frames.calls[0];
    assert.equal(framePayload.model, frames.modelId);
    const parts = framePayload.messages.find(message => message.role === "user").content;
    const media = parts.filter(part => part.type !== "text");
    assert.deepEqual(media.map(part => part.type), ["image_url", "image_url", "image_url"]);
    for (const frame of media) {
      assert.match(frame.image_url.url, /^data:image\/jpeg;base64,/);
      const jpg = Buffer.from(frame.image_url.url.split(",")[1], "base64");
      assert.equal(jpg.readUInt16BE(), 0xffd8);
      assert.equal(jpg.readUInt16BE(jpg.length - 2), 0xffd9);
    }
    assert.ok(!JSON.stringify(parts).includes("harbor.wav"));

    await selectModel(first);
    await selectNode(target);
    await optimizeAndUndo(first, false);
    assert.equal(frames.calls.length, 1);
    assert.equal(native.calls.length, 1);
    const nativePayload = native.calls[0];
    assert.equal(nativePayload.model, native.modelId);
    const content = nativePayload.messages.find(message => message.role === "user").content;
    assert.deepEqual(Buffer.from(content.find(part => part.type === "video_url").video_url.url.split(",")[1], "base64"), clip);
    const audio = content.find(part => part.type === "input_audio").input_audio;
    assert.equal(audio.format, "wav");
    assert.deepEqual(Buffer.from(audio.data, "base64"), sound);

    const switchProject = async project => {
      await page.getByRole("button", { name: "Switch project", exact: true }).click();
      await page.getByRole("menuitemradio", { name: project.name, exact: true }).click();
      await page.locator(".cw-project-name").getByText(project.name, { exact: true }).waitFor();
    };
    // Deliver the old provider reply only after the new node/project has its own editor.
    for (const change of ["node", "project"]) {
      await selectNode(target);
      const beforeCalls = native.calls.length;
      const gate = native.holdNext();
      const request = page.waitForRequest(r => r.url().endsWith(rewriteUrl));
      try {
        await optimize.click();
        const sent = await request;
        await until(() => native.calls.length === beforeCalls + 1, "the provider must receive the held request");
        if (change === "project") await switchProject(destination);
        await selectNode(change === "node" ? bystander : destination.nodes[0]);
        assert.equal(await visiblePrompt(), otherDraft);
        gate.release();
        const reply = await sent.response();
        if (reply) await reply.finished();
        await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
        assert.equal(await visiblePrompt(), otherDraft);
        assert.deepEqual((await savedSpec()).promptContent, authored.promptContent);
      } finally {
        gate.release();
      }
    }
    // Leaving the destination flushes pending document saves before checking the project snapshot.
    await switchProject(source);
    await selectNode(target);
    assert.ok((await visiblePrompt()).includes("Track the harbor at sunrise."));
    const final = await source.state();
    assert.equal(final.generationSpecs.find(spec => spec.id === bystander.specId).prompt, otherDraft);
    assert.deepEqual(final.references, originalState.references);
    assert.deepEqual(final.jobs, []);
    const targetState = await destination.state();
    assert.deepEqual(targetState.generationSpecs, destinationState.generationSpecs);
    assert.deepEqual(targetState.jobs, []);
    assert.deepEqual((await api(source.root + "/assistant")).messages, []);
    assert.deepEqual(pageErrors, []);
    console.log("PASS Chat provider choice -> Canvas: three JPEG frames vs original MP4/WAV bytes, Ctrl+Z persisted twice, late node/project replies isolated",
      { source: source.id, destination: destination.id, framesModel: frames.modelId, nativeModel: native.modelId });
  } finally {
    await browser?.close();
    try {
      for (const config of configs) await api("/model-configs/" + config.id, undefined, "DELETE");
    } finally {
      await Promise.all(providers.map(item => item.close()));
    }
  }
});
