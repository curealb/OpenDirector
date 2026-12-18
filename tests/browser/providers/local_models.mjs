import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdir } from "node:fs/promises";
import { launchBrowser } from "../engine.mjs";

const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5182";
const headers = {
  "X-OpenDirector-Request": "1",
  "Content-Type": "application/json",
};
const browser = await launchBrowser();
const evidence = process.env.OPENDIRECTOR_LOCAL_EVIDENCE;
if (evidence) await mkdir(evidence, { recursive: true });

async function waitState(id, state) {
  const deadline = Date.now() + 10000;
  while (Date.now() < deadline) {
    const snapshot = await fetch(base + "/api/local-models", { headers }).then(
      (result) => result.json(),
    );
    if (snapshot.deployments.find((item) => item.id === id)?.state === state)
      return;
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
  throw new Error(`Deployment did not reach ${state}`);
}

async function checkTranscription(page, projectId, zh) {
  const models = base + "/api/local-models";
  const deploy = async (recipeId) => {
    const response = await fetch(models, { method: "POST", headers, body: JSON.stringify({ recipeId }) });
    assert.equal(response.status, 202);
    const deployment = await response.json();
    await waitState(deployment.id, "ready");
    return deployment;
  };
  const stop = async ({ id }) => {
    const response = await fetch(models + "/" + id + "/stop", { method: "POST", headers });
    assert.equal(response.status, 204);
  };
  const moss = await deploy("moss-transcribe-diarize");
  const qwen = await deploy("qwen3-asr-0.6b");
  const panel = page.locator(".cw-node-task-panel");
  const transcribe = page.getByRole("button", { name: zh ? "语音转录" : "Transcribe speech", exact: true });
  const audio = page.locator(".react-flow__node").filter({ hasText: "demo.wav" });
  const tasksUrl = base + "/api/creation/projects/" + projectId + "/tool-tasks";
  await page.setViewportSize({ width: 1490, height: 900 });
  await page.getByLabel(zh ? "选择本地素材文件" : "Choose local asset files", { exact: true }).setInputFiles({
    name: "demo.wav",
    mimeType: "audio/wav",
    buffer: execFileSync("ffmpeg", ["-v", "error", "-f", "lavfi", "-i", "sine=440", "-t", "1", "-f", "wav", "pipe:1"]),
  });
  await audio.click({ position: { x: 20, y: 20 } });
  await transcribe.click();
  const picker = panel.getByRole("combobox");
  await picker.waitFor();
  assert.deepEqual(await picker.locator("option").evaluateAll(items => items.map(item => item.value)), [moss.configId, qwen.configId]);
  assert.equal(await picker.inputValue(), moss.configId);
  await picker.press("Escape");
  await panel.waitFor({ state: "hidden" });

  await stop(moss);
  const accepted = page.waitForResponse(r => r.url() === tasksUrl && r.request().method() === "POST");
  await transcribe.click();
  const response = await accepted;
  assert.equal(response.status(), 202);
  assert.equal((await response.json()).modelConfigIds["audio.transcribe"], qwen.configId);
  assert.equal(await panel.count(), 0);
  const result = page.locator(".react-flow__node").filter({ hasText: "Welcome to OpenDirector." });
  await result.waitFor();
  await page.reload();
  await result.waitFor();

  await stop(qwen);
  await audio.click({ position: { x: 20, y: 20 } });
  await transcribe.click();
  await panel.getByText(zh ? /暂无可用的转录模型/ : /No transcription model is available/).waitFor();
  await panel.getByRole("button", { name: zh ? "模型设置" : "Model settings" }).waitFor();
  const { tasks } = await fetch(tasksUrl, { headers }).then(r => r.json());
  assert.equal(tasks.length, 1);
  assert.equal(tasks[0].status, "succeeded");
  assert.equal(tasks[0].outputs.length, 1);
  for (const { id } of [moss, qwen])
    assert.equal((await fetch(models + "/" + id, { method: "DELETE", headers })).status, 204);
}

async function checkCudaSetup(page, dialog, locale, zh) {
  const snapshotUrl = "**/api/local-models?library=true";
  const recipeId = "moss-image-sft-cuda-4step";
  const actionUrl = "**/api/local-models/recipes/" + recipeId + "/actions";
  let submitted;
  await page.route(snapshotUrl, async (route) => {
    const response = await route.fetch();
    const json = await response.json();
    Object.assign(json.device, { supported: true, gpuName: "Fixture GPU", vramBytes: 24 * 2 ** 30, weightsFreeBytes: 100 * 2 ** 30 });
    for (const model of json.library) {
      for (const recipe of model.recipes)
        recipe.platformSupported = recipe.engine === "vllm-omni" && recipe.backend === "cuda";
    }
    if (submitted) json.deployments.push({
      id: "fixture-cuda", recipeId, state: "downloading", installed: false,
      progress: { phase: "merging_adapter", completed: 126, total: 252 },
    });
    await route.fulfill({ response, json });
  });
  await page.route(actionUrl, (route) => {
    submitted = route.request().postDataJSON();
    return route.fulfill({ json: {} });
  });
  await page.locator(".cw-library-reload").click();
  await dialog.getByText("Fixture GPU", { exact: true }).waitFor();
  const image = page.locator(".cw-local-card").filter({ hasText: "MOSS-Image-SFT" });
  await image.getByRole("button", { name: zh ? "部署模型" : "Set up model", exact: true }).click();
  const turbo = dialog.getByRole("switch");
  assert.ok(await turbo.isChecked() && await turbo.isDisabled());
  await dialog.getByText(zh ? /独立的模型副本/ : /a separate copy/).waitFor();
  await dialog.getByText(zh ? "下载模型权重" : "Download model weights", { exact: true }).waitFor();
  if (evidence) await dialog.screenshot({ path: evidence + "/cuda-setup-" + locale + ".png" });
  await dialog.getByRole("button", { name: zh ? "下载并启动" : "Download and start", exact: true }).click();
  await dialog.getByText(zh ? "正在合并 LoRA 权重" : "Merging LoRA weights", { exact: true }).waitFor();
  await dialog.getByText("126 / 252", { exact: true }).waitFor();
  assert.equal(await dialog.locator("progress").evaluate((bar) => bar.position), 0.5);
  await dialog.locator(".cw-local-wizard-actions button:enabled").waitFor();
  assert.deepEqual(submitted, { action: "deploy" });
  assert.equal(await dialog.locator(".cw-local-transfer").count(), 0);
  if (evidence) await dialog.screenshot({ path: evidence + "/cuda-merge-" + locale + ".png" });
  await dialog.locator(".cw-local-back").click();
  await page.unroute(snapshotUrl);
  await page.unroute(actionUrl);
}

async function checkScrolling(page, section) {
  const region = page.locator(".cw-omni-models");
  for (const viewport of [
    { width: 998, height: 774 },
    { width: 900, height: 600 },
    { width: 560, height: 700 },
  ]) {
    await page.setViewportSize(viewport);
    await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    const bounds = await region.boundingBox();
    assert.ok(bounds, `${section}: local model panel is visible`);
    const size = await region.evaluate((element) => ({
      height: element.clientHeight,
      content: element.scrollHeight,
    }));
    const host = await page.locator(".cw-settings-body").boundingBox();
    await page.mouse.move(
      bounds.x + bounds.width - 20,
      bounds.y + Math.min(bounds.height, host.height) / 2,
    );
    await page.mouse.wheel(0, 10000);
    await page.waitForFunction(
      () => {
        const panel = document.querySelector(".cw-omni-models");
        const footer = Array.from(panel.querySelectorAll(".cw-local-note, .cw-local-storage summary")).at(-1);
        const bounds = panel.getBoundingClientRect();
        const bottom = footer.getBoundingClientRect();
        return panel.scrollHeight - panel.clientHeight - panel.scrollTop < 2 &&
          bottom.top >= bounds.top && bottom.bottom <= bounds.bottom + 1;
      },
      null,
      { timeout: 3000 },
    );
    assert.ok(
      viewport.width !== 560 || size.content > size.height,
      `${section}: narrow fixture exercises overflow`,
    );
    if (evidence && viewport.width === 998)
      await page.screenshot({
        path: `${evidence}/${section.replaceAll(" ", "-")}-bottom.png`,
      });
    await page.mouse.wheel(0, -10000);
    await page.waitForFunction(
      () => document.querySelector(".cw-omni-models").scrollTop === 0,
    );
  }
  await page.setViewportSize({ width: 998, height: 774 });
}

try {
  for (const locale of ["zh-CN", "en-US"]) {
    const zh = locale === "zh-CN";
    await fetch(base + "/api/local-model-test/release", {
      method: "POST",
      headers,
    });
    await fetch(base + "/api/local-model-test/release-startup", {
      method: "POST",
      headers,
    });
    const initial = await fetch(base + "/api/local-models", { headers }).then(
      (result) => result.json(),
    );
    const previous = initial.deployments.find(
      (item) => item.recipeId === "moss-image-base",
    );
    if (previous)
      assert.equal(
        (
          await fetch(base + `/api/local-models/${previous.id}`, {
            method: "DELETE",
            headers,
          })
        ).status,
        204,
      );
    const nanoResponse = await fetch(base + "/api/local-models", {
      method: "POST",
      headers,
      body: JSON.stringify({ recipeId: "moss-tts-nano" }),
    });
    assert.equal(nanoResponse.status, 202);
    const nano = await nanoResponse.json();
    await waitState(nano.id, "ready");
    assert.equal(
      (
        await fetch(base + `/api/local-models/${nano.id}/stop`, {
          method: "POST",
          headers,
        })
      ).status,
      204,
    );
    const page = await browser.newPage({
      locale,
      viewport: { width: 998, height: 774 },
    });
    page.setDefaultTimeout(15000);
    await page.addInitScript(
      ({ locale }) => {
        localStorage.setItem("opendirector.locale.v1", locale);
        localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
      },
      { locale },
    );
    const projectId = crypto.randomUUID();
    const response = await fetch(
      base + `/api/creation/projects/${projectId}/commands`,
      {
        method: "POST",
        headers,
        body: JSON.stringify({
          projectId,
          commandId: crypto.randomUUID(),
          type: "project.create",
          payload: { name: `Local model UI ${projectId.slice(0, 8)}` },
        }),
      },
    );
    assert.ok(response.ok, await response.text());
    await page.goto(`${base}/ai-tool/ai-canvas/${projectId}?creation=unified`);
    await page
      .getByRole("button", { name: zh ? "设置" : "Settings", exact: true })
      .first()
      .click();
    await page
      .getByRole("button", {
        name: zh ? "模型接入" : "Model connections",
        exact: true,
      })
      .first()
      .click();
    await page.setViewportSize({ width: 2560, height: 1323 });
    const dialog = page.locator("#settings-dialog");
    const bounds = await dialog.boundingBox();
    const navigation = dialog.locator(".cw-settings-navigation");
    for (const name of zh ? ["通用", "关于", "模型接入"] : ["General", "About", "Model connections"]) {
      await navigation.getByRole("button", { name, exact: true }).click();
      assert.deepEqual(await dialog.boundingBox(), bounds);
    }
    await page
      .getByRole("tab", {
        name: zh ? "本地模型" : "Local models",
        exact: true,
      })
      .first()
      .click();
    assert.equal(await page.locator(".cw-local-runtime").count(), 0);
    await page.locator(".cw-local-card").first().waitFor();
    const unifiedMeter = dialog.getByRole("meter", { name: zh ? /统一内存/ : /unified memory/ });
    await unifiedMeter.waitFor();
    assert.equal(await unifiedMeter.getAttribute("aria-valuenow"), "38");
    assert.match(await dialog.locator(".cw-memory dd").innerText(), /6\.0 \/ 16\.0 GiB/);
    assert.equal(await page.locator(".cw-local-card").count(), 7);
    assert.deepEqual(await dialog.boundingBox(), bounds);
    const cards = page.locator(".cw-local-card");
    const filter = page.getByRole("checkbox", {
      name: zh ? "支持加速 LoRA" : "Supports LoRA acceleration",
    });
    const sft = cards.filter({ hasText: "MOSS-Image-SFT" });
    const card = cards.filter({ hasText: "MOSS-Image-Base" });
    const logo = (row) => row.locator(".cw-omni-model-icon img");
    assert.equal(await logo(sft).count(), 1);
    await logo(sft).evaluate((image) => image.decode());
    assert.equal(await logo(sft).getAttribute("src"), await logo(card).getAttribute("src"));
    const mossLogo = await logo(sft).getAttribute("src");
    const modelLink = sft.getByRole("link", { name: /Hugging Face/ });
    assert.equal(await modelLink.count(), 1);
    assert.equal(await modelLink.innerText(), "MOSS-Image-SFT");
    assert.equal(await modelLink.getAttribute("href"), "https://huggingface.co/OpenMOSS-Team/MOSS-Image-SFT");
    assert.equal(await modelLink.getAttribute("target"), "_blank");
    const switchName = { name: zh ? "加速 LoRA" : "Turbo LoRA" };
    const sftTurbo = sft.getByRole("switch", switchName);
    const baseTurbo = card.getByRole("switch", switchName);
    if (zh) {
      const reload = page.locator(".cw-library-reload");
      await fetch(base + "/api/local-model-test/adapter/false", { method: "POST", headers });
      await reload.click();
      await sft.getByText("4 步 · 启动时下载").waitFor();
      assert.ok(await sftTurbo.isEnabled());
      assert.ok(await sftTurbo.isChecked());
      assert.ok(await baseTurbo.isChecked());
      await filter.check();
      await sft.getByRole("button", { name: "部署模型", exact: true }).click();
      const missingTurbo = dialog.getByRole("switch", switchName);
      assert.ok(await missingTurbo.isChecked());
      await missingTurbo.uncheck();
      await dialog.getByText("50 步", { exact: true }).waitFor();
      await missingTurbo.check();
      const submitted = page.waitForRequest(r => r.url().endsWith("/moss-image-sft/actions"));
      await dialog.getByRole("button", {name:"下载并启动",exact:true}).click();
      assert.equal((await submitted).postDataJSON().accelerated, true);
      await dialog.getByRole("button", {name:"完成",exact:true}).click();
      await sft.getByRole("button", {name:"停止模型",exact:true}).click();
      await sft.getByRole("button", {name:"启动模型",exact:true}).waitFor();
      await fetch(base + "/api/local-model-test/adapter/true", { method: "POST", headers });
      await reload.click();
      await sft.locator('.cw-lora input:enabled').waitFor();
      assert.ok(await sftTurbo.isChecked());
      const state = await fetch(base + "/api/local-models", { headers }).then(r => r.json());
      const id = state.deployments.find(d => d.recipeId === "moss-image-sft").id;
      assert.ok((await fetch(base + "/api/local-models/" + id, {method:"DELETE",headers})).ok);
      await reload.click();
      await sft.getByRole("button", {name:"部署模型",exact:true}).waitFor();
      await filter.uncheck();
    }
    assert.ok(await sftTurbo.isChecked());
    await filter.check();
    assert.equal(await cards.count(), 2);
    assert.ok(await baseTurbo.isChecked());
    await baseTurbo.uncheck();
    assert.ok(await sftTurbo.isChecked());
    await baseTurbo.check();
    await sftTurbo.uncheck();
    assert.ok(await baseTurbo.isChecked());
    await sft.getByRole("button", { name: zh ? "部署模型" : "Set up model", exact: true }).click();
    const setupTurbo = dialog.getByRole("switch", switchName);
    assert.ok(!(await setupTurbo.isChecked()));
    await setupTurbo.check();
    await dialog.locator(".cw-local-back").click();
    assert.ok(await sftTurbo.isChecked());
    await filter.uncheck();
    const first = await cards.first().boundingBox();
    const fourth = await cards.nth(3).boundingBox();
    assert.equal(first.y, fourth.y);
    assert.ok(await page.locator(".cw-omni-models").evaluate(
      (panel) => panel.scrollHeight <= panel.clientHeight && panel.scrollWidth <= panel.clientWidth,
    ));
    if (evidence) await page.screenshot({ path: evidence + "/wide-" + locale + ".png" });
    await page.setViewportSize({ width: 998, height: 774 });
    if (evidence) await page.screenshot({path: evidence + "/library-" + locale + ".png"});
    const includeOther = page.getByRole("checkbox", {
      name: zh ? "显示其他平台" : "Show other platforms",
    });
    await page.setViewportSize({ width: 1647, height: 1041 });
    await includeOther.check();
    const h3Card = page.locator(".cw-local-card").filter({ hasText: "MiniMax H3 Lite" });
    const h3Repository = "https://huggingface.co/MiniMaxAI/MiniMax-H3";
    await logo(h3Card).evaluate((image) => image.decode());
    assert.match(await logo(h3Card).getAttribute("src"), /\/minimaxai(?:-[\w-]+)?\.webp(?:\?|$)/);
    assert.equal(await h3Card.getByRole("link").getAttribute("href"), h3Repository);
    const repositorySearch = page.getByRole("searchbox");
    await repositorySearch.fill("MiniMaxAI/MiniMax-H3");
    await h3Card.waitFor();
    assert.equal(await cards.count(), 1);
    await repositorySearch.clear();
    await sft.waitFor();
    await logo(h3Card).dispatchEvent("error");
    await h3Card.locator(".cw-omni-model-icon svg").waitFor();
    assert.ok(await h3Card.getByRole("button", {name: zh ? "部署模型" : "Set up model"}).isDisabled());
    const sizes = await cards.evaluateAll(items => items.map(item => [
      item.offsetWidth, item.offsetHeight,
      item.querySelector(".cw-local-actions").getBoundingClientRect().bottom - item.getBoundingClientRect().bottom,
    ]));
    assert.equal(new Set(sizes.map(size => size.join())).size, 1);
    if (evidence) await page.screenshot({path: evidence + "/all-" + locale + ".png"});
    await includeOther.uncheck();
    await h3Card.waitFor({ state: "detached" });
    const reload = page.locator(".cw-library-reload");
    const linux = await fetch(base + "/api/local-model-test/linux", { method: "POST", headers });
    assert.ok(linux.ok);
    await reload.click();
    await page.getByText(zh ? "此主机暂无可用的本地配置，仍可使用接口服务。" :
      "No local configuration supports this host. API services remain available.").waitFor();
    assert.equal(await page.locator(".cw-local-card").count(), 8);
    assert.equal(await page.locator(".cw-local-actions button:enabled").count(), 0);
    if (evidence) await page.screenshot({ path: evidence + "/linux-" + locale + ".png" });
    await checkCudaSetup(page, dialog, locale, zh);
    await fetch(base + "/api/local-model-test/windows?low=true", { method: "POST", headers });
    await reload.click();
    const windowsMoss = cards.filter({ hasText: "MOSS-Image-SFT" });
    await windowsMoss.getByText("ComfyUI · CUDA", { exact: true }).waitFor();
    const vram = dialog.getByRole("meter", { name: zh ? /显存/ : /VRAM/ });
    await vram.waitFor();
    assert.equal(await vram.getAttribute("aria-valuenow"), "50");
    assert.equal(await cards.count(), 2);
    await windowsMoss.getByRole("button", { name: zh ? "部署模型" : "Set up model", exact: true }).click();
    await dialog.getByText(zh ? /首次开启加速时下载/ : /downloads the adapter on first use/).waitFor();
    const windowsTurbo = dialog.getByRole("switch", { name: "Turbo LoRA", exact: true });
    assert.equal(await dialog.getByRole("switch").count(), 1);
    assert.ok(await windowsTurbo.isChecked());
    const profile = dialog.getByText(zh ? "INT8 · 低显存（实验性）" : "INT8 · Low VRAM (experimental)", { exact: true });
    await profile.waitFor();
    await dialog.getByText("12.7 GiB", { exact: true }).waitFor();
    await windowsTurbo.uncheck();
    await dialog.getByText("12.1 GiB", { exact: true }).waitFor();
    assert.ok(await profile.isVisible());
    await dialog.getByText(zh ? "50 步" : "50 steps", { exact: true }).waitFor();
    if (evidence) await page.screenshot({ path: evidence + "/moss-windows-" + locale + ".png" });
    assert.equal(await dialog.getByText(zh ? "推理环境可用空间" : "Free space for inference environment").count(), 0);
    assert.equal(await dialog.getByText(zh ? "模型权重可用空间" : "Free space for model weights").count(), 0);
    const snapshotUrl = "**/api/local-models?library=true";
    const recipeId = "moss-image-sft-comfyui";
    const actionUrl = "**/api/local-models/recipes/" + recipeId + "/actions";
    await page.route(snapshotUrl, async (route) => {
      const response = await route.fetch();
      const json = await response.json();
      json.deployments.push({ id: recipeId, recipeId, state: "downloading", installed: false,
        accelerated: false, progress: { percent: 25, completedBytes: 1, totalBytes: 4 } });
      await route.fulfill({ response, json });
    });
    await page.route(actionUrl, (route) => route.fulfill({ json: {} }));
    await dialog.getByRole("button", { name: zh ? "下载并启动" : "Download and start", exact: true }).click();
    await dialog.getByText("25%", { exact: true }).waitFor();
    const cancelSetup = { name: zh ? "取消部署" : "Cancel setup", exact: true };
    assert.equal(await dialog.getByRole("button", cancelSetup).count(), 0);
    await dialog.locator(".cw-local-back").click();
    await windowsMoss.locator("progress").waitFor();
    assert.equal(await windowsMoss.getByRole("button", cancelSetup).count(), 0);
    await page.unroute(snapshotUrl);
    await page.unroute(actionUrl);
    const mac = await fetch(base + "/api/local-model-test/mac", { method: "POST", headers });
    assert.ok(mac.ok);
    await reload.click();
    await includeOther.waitFor();
    await windowsMoss.getByText("vLLM-Omni · Metal", { exact: true }).waitFor();
    assert.equal(await page.locator(".cw-local-card").count(), 7);
    const search = page.getByRole("searchbox");
    const originalWidth = (await cards.first().boundingBox()).width;
    await search.fill("Breeze");
    assert.equal(await cards.count(), 1);
    assert.match(await cards.innerText(), /Breeze-TTS-2/);
    await search.fill("Qwen3-ASR");
    const qwen = cards.filter({ hasText: "Qwen3-ASR-0.6B" });
    await logo(qwen).evaluate((image) => image.decode());
    assert.notEqual(await logo(qwen).getAttribute("src"), mossLogo);
    await qwen.getByText(zh ? "语音识别" : "Speech recognition", { exact: true }).waitFor();
    await qwen.getByRole("button", { name: zh ? "部署模型" : "Set up model" }).click();
    await dialog.getByRole("heading", { name: /Qwen3-ASR-0.6B/ }).waitFor();
    const weightsLink = dialog.locator(".cw-local-facts").getByRole("link");
    assert.equal(await weightsLink.innerText(), "Qwen/Qwen3-ASR-0.6B");
    assert.equal(await weightsLink.getAttribute("href"), "https://huggingface.co/Qwen/Qwen3-ASR-0.6B");
    if (evidence) await page.screenshot({ path: evidence + "/qwen-" + locale + ".png" });
    await dialog.locator(".cw-local-back").click();
    await search.fill("Nano");
    assert.equal((await cards.first().boundingBox()).width, originalWidth);
    assert.equal(await page.locator(".cw-local-card").count(), 1);
    await search.fill("");
    await page.getByRole("button", {name: zh ? "列表" : "List", exact:true}).click();
    await page.locator('.cw-local-grid[data-list="true"]').waitFor();
    if (evidence) await page.screenshot({path: evidence + "/list-" + locale + ".png"});
    await page.getByRole("button", {name: zh ? "卡片" : "Cards", exact:true}).click();
    const tabs = page.locator(".cw-library-tabs");
    assert.equal(await tabs.getByRole("button").count(), 4);
    await tabs.getByRole("button").nth(1).click();
    const managed = page.locator(".cw-local-card").filter({hasText:"MOSS-TTS-Nano"});
    await managed.getByRole("button", {name:zh?"启动模型":"Start model",exact:true}).click();
    const restart = managed.getByRole("button", {name:zh?"重启":"Restart",exact:true});
    await restart.click();
    await waitState(nano.id, "ready");
    await managed.getByRole("button",{name:zh?"日志":"Logs", exact:true}).click();
    const logs = managed.locator(".od-log-view");
    await logs.getByText("[REDACTED]", { exact: true }).waitFor();
    assert.ok(!(await logs.innerText()).includes("fixture-private-value"));
    assert.equal(await logs.getByRole("combobox").count(), 0);
    assert.equal(await logs.getByRole("searchbox").count(), 0);
    await managed.getByRole("button", { name: zh ? "搜索日志" : "Search logs", exact: true }).click();
    const logSearch = logs.getByRole("searchbox");
    await logSearch.fill("fixture");
    await logs.locator("mark").first().waitFor();
    assert.equal(await logs.getByText("[REDACTED]", { exact: true }).count(), 0);
    await logSearch.fill("");
    await managed.getByRole("button", { name: zh ? "放大" : "Expand", exact: true }).click();
    const history = logs.getByRole("combobox", { name: zh ? "执行记录" : "Attempt" });
    assert.ok(await history.locator("option").count() >= 3);
    await history.selectOption({ index: 1 });
    await logs.getByText("INFO fixture startup", { exact: true }).waitFor();
    await managed.getByRole("button", { name: zh ? "缩小" : "Collapse", exact: true }).click();
    assert.equal(await logs.getByRole("combobox").count(), 0);
    if (evidence) await page.screenshot({path:evidence+"/deployments-"+locale+".png"});
    await managed.getByRole("button",{name:zh?"停止模型":"Stop model",exact:true}).click();
    await waitState(nano.id,"stopped");
    await tabs.getByRole("button").nth(2).click();
    await page.getByText("ComfyUI · CUDA", {exact:true}).waitFor();
    const cuda = page.locator(".cw-engine-list article").filter({ hasText: "vLLM-Omni · CUDA" });
    await cuda.locator('[data-supported="false"]').waitFor();
    assert.match(await cuda.innerText(), /Linux x86_64/);
    assert.equal(await cuda.locator("li").count(), 7);
    if (evidence) await page.screenshot({path: evidence + "/engines-" + locale + ".png"});
    await tabs.getByRole("button").nth(3).click();
    await page.locator(".cw-local-storage[open]").waitFor();
    const inventory=page.locator(".cw-weight-inventory");
    const linked = inventory.getByRole("button", { name: "MOSS-TTS-Nano", exact: true });
    await linked.waitFor();
    const clean=inventory.getByRole("button",{name:zh?"删除权重":"Delete weights",exact:true});
    if (await clean.count()) {
      await clean.click();
      await inventory.getByRole("button",{name:zh?"取消":"Cancel",exact:true}).click();
    } else {
      await inventory.getByText(zh ? /清理权重需要/ : /Cleanup requires/).waitFor();
    }
    if (evidence) await page.screenshot({path: evidence + "/storage-" + locale + ".png"});
    const storage = page.locator(".cw-local-storage");
    await storage.getByText(zh ? "模型权重（Hugging Face 缓存）" : "Model weights (Hugging Face cache)", { exact: true }).waitFor();
    assert.deepEqual(await storage.locator("code").allTextContents(), [initial.modelCacheDirectory, initial.directory]);
    await page.evaluate(() => {
      Object.defineProperty(navigator, "clipboard", {
        value: { writeText: async value => { window.copiedPath = value; } },
      });
    });
    await storage.getByRole("button").first().click();
    await storage.getByRole("button", {name: zh ? /已复制/ : /Copied/}).waitFor();
    assert.equal(await page.evaluate(() => window.copiedPath), initial.modelCacheDirectory);
    await linked.click();
    await managed.waitFor();
    await tabs.getByRole("button").first().click();
    await checkScrolling(page, `${locale} model list`);
    const categories = page.locator(".cw-library-filters");
    await categories
      .getByRole("button", { name: zh ? "音频" : "Audio", exact: true })
      .click();
    const music = cards.filter({ hasText: "YuE2-3B" });
    await music.getByText(zh ? "音乐生成" : "Music generation", { exact: true }).waitFor();
    await checkScrolling(page, `${locale} audio list`);
    await categories
      .getByRole("button", { name: zh ? "全部" : "All", exact: true })
      .click();
    if (evidence)
      await page.screenshot({ path: `${evidence}/models-${locale}.png` });
    await fetch(base + "/api/local-model-test/hold", {
      method: "POST",
      headers,
    });
    await card
      .getByRole("button", {
        name: zh ? /部署模型|启动模型/ : /Set up model|Start model/,
      })
      .click();
    await page
      .getByRole("heading", {
        name: zh ? "部署 MOSS-Image-Base" : "Set up MOSS-Image-Base",
      })
      .waitFor();
    assert.ok(await dialog.getByRole("switch", switchName).isChecked());
    const facts = page.locator(".cw-omni-models .cw-local-facts");
    const runtimeSpace = facts.locator("div").filter({ has: page.getByText(zh ? "推理环境可用空间" : "Free space for inference environment", { exact: true }) });
    const weightsSpace = facts.locator("div").filter({ has: page.getByText(zh ? "模型权重可用空间" : "Free space for model weights", { exact: true }) });
    assert.equal(await runtimeSpace.locator("dd").textContent(), "80.0 GiB");
    assert.equal(await weightsSpace.locator("dd").textContent(), "40.0 GiB");
    await checkScrolling(page, `${locale} setup wizard`);
    if (evidence)
      await page.screenshot({ path: `${evidence}/wizard-${locale}.png` });
    await page
      .getByRole("button", {
        name: zh ? /下载并启动|启动模型/ : /Download and start|Start model/,
      })
      .click();
    {
      await page
        .getByText(zh ? "正在下载模型" : "Downloading model", { exact: true })
        .waitFor();
      await page.getByText("25%", { exact: true }).waitFor();
      await page.getByText(zh ? /^速度 / : /^Speed /).waitFor();
      await page
        .getByRole("button", {
          name: zh ? "返回本地模型" : "Back to local models",
          exact: true,
        })
        .click();
      await fetch(base + "/api/local-model-test/hold-startup", {
        method: "POST",
        headers,
      });
      const nanoCard = page
        .locator(".cw-local-card")
        .filter({ hasText: "MOSS-TTS-Nano" });
      assert.ok(
        await nanoCard
          .getByRole("button", {
            name: zh ? "启动模型" : "Start model",
            exact: true,
          })
          .isEnabled(),
      );
      await nanoCard
        .getByRole("button", {
          name: zh ? "启动模型" : "Start model",
          exact: true,
        })
        .click();
      await page
        .getByRole("button", {
          name: zh ? "启动模型" : "Start model",
          exact: true,
        })
        .click();
      await page
        .getByText(
          zh
            ? "正在等待模型加载和服务响应"
            : "Waiting for model loading and a service response",
          { exact: true },
        )
        .waitFor();
      const wave = page.locator(".cw-omni-progress").getByRole("progressbar");
      assert.equal(await wave.getAttribute("aria-valuenow"), null);
      await page.emulateMedia({ reducedMotion: "reduce" });
      assert.equal(await wave.evaluate(el => getComputedStyle(el, "::after").animationName), "none");
      await page.emulateMedia({ reducedMotion: "no-preference" });
      assert.notEqual(await wave.evaluate(el => getComputedStyle(el, "::after").animationName), "none");
      if (evidence)
        await page.screenshot({ path: `${evidence}/startup-${locale}.png` });
      const concurrent = await fetch(base + "/api/local-models", {
        headers,
      }).then((result) => result.json());
      assert.equal(
        concurrent.deployments.find(
          (item) => item.recipeId === "moss-image-base",
        ).state,
        "downloading",
      );
      assert.equal(
        concurrent.deployments.find((item) => item.id === nano.id).state,
        "starting",
      );
      await fetch(base + "/api/local-model-test/release-startup", {
        method: "POST",
        headers,
      });
      await waitState(nano.id, "ready");
      await page
        .getByRole("button", {
          name: zh ? "返回本地模型" : "Back to local models",
          exact: true,
        })
        .click();
      await card.getByText("25%", { exact: true }).waitFor();
      await card.getByText(zh ? /^速度 / : /^Speed /).waitFor();
      if (evidence)
        await page.screenshot({ path: `${evidence}/download-${locale}.png` });
      await card
        .getByRole("button", { name: zh ? "查看详情" : "Details", exact: true })
        .click();
      await page
        .getByRole("button", {
          name: zh ? "取消部署" : "Cancel setup",
          exact: true,
        })
        .click();
      await page
        .getByRole("button", {
          name: zh ? "下载并启动" : "Download and start",
          exact: true,
        })
        .waitFor();
      await page
        .getByRole("button", {
          name: zh ? "下载并启动" : "Download and start",
          exact: true,
        })
        .click();
    }
    await fetch(base + "/api/local-model-test/release", {
      method: "POST",
      headers,
    });
    await page
      .getByRole("button", { name: zh ? "完成" : "Done", exact: true })
      .waitFor();
    await page
      .getByRole("button", { name: zh ? "完成" : "Done", exact: true })
      .click();
    await card.getByText(zh ? "运行中" : "Running", { exact: true }).waitFor();
    await page
      .getByRole("button", {
        name: zh ? "关闭设置" : "Close settings",
        exact: true,
      })
      .click();
    await page
      .getByRole("button", { name: zh ? /媒体模型/ : /Multimodal/ })
      .first()
      .click();
    const option = page
      .getByRole("option")
      .filter({ hasText: "OpenMOSS-Team/MOSS-Image-Base" });
    await option.waitFor();
    assert.ok(await option.isEnabled());
    if (evidence)
      await page.screenshot({ path: `${evidence}/picker-${locale}.png` });
    await option.click();
    const ready = await fetch(base + "/api/local-models", { headers }).then(
      (result) => result.json(),
    );
    const deployment = ready.deployments.find(
      (item) => item.recipeId === "moss-image-base",
    );
    const stopped = await fetch(
      base + `/api/local-models/${deployment.id}/stop`,
      { method: "POST", headers },
    );
    assert.equal(stopped.status, 204);
    await page
      .getByRole("button", { name: zh ? /媒体模型/ : /Multimodal/ })
      .first()
      .click();
    await option
      .getByText(zh ? "未启动 · 点击启动" : "Stopped · click to start", {
        exact: true,
      })
      .waitFor();
    await option.click();
    await option
      .getByText(zh ? "运行中" : "Running", { exact: true })
      .waitFor();
    await option.click();
    const extra = await fetch(base + "/api/local-model-test/extra", {method: "POST", headers});
    assert.ok(extra.ok);
    await page.getByRole("button", {name: zh ? "设置" : "Settings", exact: true}).first().click();
    await page.getByRole("button", {name: zh ? "模型接入" : "Model connections", exact: true}).first().click();
    await page.getByRole("tab", {name: zh ? "本地模型" : "Local models", exact: true}).click();
    const engines = card.getByRole("combobox");
    await engines.waitFor();
    assert.equal(await card.count(), 1);
    assert.equal(await engines.locator("option").count(), 2);
    await engines.selectOption("fixture-image");
    if (evidence) await page.screenshot({path: evidence + "/third-" + locale + ".png"});
    const remove = {name: zh ? "移除" : "Remove", exact: true};
    assert.equal(await card.getByRole("button", remove).count(), 0);
    await card.getByRole("button", {name: zh ? "停止模型" : "Stop model", exact: true}).click();
    await card.getByText(zh ? "未启动" : "Stopped", {exact: true}).waitFor();
    await card.getByRole("button", {name: zh ? "查看详情" : "Details", exact: true}).click();
    const start = page.waitForRequest(request =>
      request.url().endsWith("/recipes/fixture-image/actions") && request.method() === "POST");
    await page.getByRole("button", {name: zh ? "启动模型" : "Start model", exact: true}).click();
    assert.deepEqual((await start).postDataJSON(), {action: "start", deploymentId: "fixture-install"});
    await page.getByRole("button", {name: zh ? "完成" : "Done", exact: true}).click();
    await card.getByText(zh ? "运行中" : "Running", {exact: true}).waitFor();
    await engines.selectOption("moss-image-base");
    await card.getByRole("button", remove).waitFor();
    await tabs.getByRole("button").nth(1).click();
    const fixture = card.filter({hasText: "fixture"});
    await fixture.waitFor();
    assert.equal(await card.count(), 2);
    assert.equal(await fixture.getByRole("button", remove).count(), 0);
    assert.equal(await fixture.getByRole("button", {name: zh ? "重启" : "Restart", exact: true}).count(), 0);
    if (evidence) await page.screenshot({path: evidence + "/both-" + locale + ".png"});
    await page.getByRole("button", {name: zh ? "关闭设置" : "Close settings", exact: true}).click();
    await checkTranscription(page, projectId, zh);
    if (!zh) {
      await fetch(base + "/api/local-model-test/windows", {method: "POST", headers});
      await page.getByRole("button", { name: "Settings", exact: true }).first().click();
      await page.getByRole("button", { name: "Model connections", exact: true }).first().click();
      await page.getByRole("tab", { name: "Local models", exact: true }).click();
      const video = page.locator(".cw-local-card").filter({hasText: "MiniMax H3 Lite"});
      await video.waitFor();
      assert.equal(await page.locator(".cw-local-card").count(), 2);
      await video.getByRole("button", {name: "Set up model"}).click();
      await page.locator(".cw-local-hardware table tbody tr").first().waitFor();
      const weights = page.locator(".cw-local-dialog").getByText("MiniMaxAI/MiniMax-H3", { exact: true });
      assert.equal(await weights.getAttribute("href"), h3Repository);
      assert.doesNotMatch(await page.locator(".cw-local-hardware").innerText(), /[\u4e00-\u9fff]/);
      if (evidence) await page.screenshot({path: evidence + "/windows.png"});
    }
    await page.close();
  }
  console.log(
    "local models: bilingual wheel scrolling, byte progress and speed, concurrent startup, cancellation, resume, ready registration and picker selection passed (fake inference)",
  );
} finally {
  await browser.close();
}
