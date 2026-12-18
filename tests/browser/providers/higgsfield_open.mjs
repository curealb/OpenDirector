/** Run with higgsfield_server.py: actual adapters, fixture HTTP, no paid calls. */
import assert from "node:assert/strict";
import { mkdir, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { launchBrowser } from "../engine.mjs";

const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5504";
const api = process.env.CREATION_API_URL ?? "http://127.0.0.1:8504";
const output = process.env.CREATION_SCREENSHOTS ?? "output/playwright/higgsfield";
const headers = { "X-OpenDirector-Request": "1", "Content-Type": "application/json" };
async function call(path, body, method = body ? "POST" : "GET") {
  const response = await fetch(api + path, { headers, method, ...(body ? { body: JSON.stringify(body) } : {}) });
  assert.ok(response.ok, await response.clone().text());
  return response.status === 204 ? null : response.json();
}
async function until(read, accept, label) {
  const deadline = Date.now() + 20000;
  for (;;) {
    const value = await read();
    if (accept(value)) return value;
    assert.ok(Date.now() < deadline, `${label}: ${JSON.stringify(value)}`);
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
}
async function newProject(name) {
  const id = crypto.randomUUID();
  await call(`/api/creation/projects/${id}/commands`, {
    commandId: crypto.randomUUID(), projectId: id, type: "project.create", payload: { name: `${name} ${id.slice(0, 8)}` },
  });
  return id;
}
assert.equal((await call("/api/magi2-test-health")).provider, "higgsfield-mock-http");
await mkdir(output, { recursive: true });
const browser = await launchBrowser();
const evidence = [];
const copy = {
  "en-US": {
    settings: "Settings", models: "Model connections", overview: "Video model", add: "Add service",
    provider: "Provider", url: "Service URL (Base URL)", save: "Save service", close: "Close settings",
    saved: "Saved on this device", upload: "Choose local asset files", generate: "Generate",
    summary: "Text-to-video / first-last frames / image, video and audio references",
    error: "Use MP4 video and WAV audio references. Convert MOV to MP4 and MP3 to WAV before uploading.",
    settingsButton: "Generation settings", mode: "Video mode", settingsClose: "Close settings",
    audio: "Generate audio",
  },
  "zh-CN": {
    settings: "设置", models: "模型接入", overview: "视频模型", add: "添加服务",
    provider: "提供商", url: "服务地址（Base URL）", save: "保存服务", close: "关闭设置",
    saved: "已保存到本机", upload: "选择本地素材文件", generate: "提交生成",
    summary: "文生视频 / 首尾帧 / 图片、视频和音频参考",
    error: "参考视频需为 MP4，音频需为 WAV。MOV 请先转换为 MP4，MP3 请先转换为 WAV。",
    settingsButton: "生成参数", mode: "视频创作模式", settingsClose: "关闭参数",
    audio: "生成音频",
  },
};
try {
  for (const locale of ["en-US", "zh-CN"]) {
    const text = copy[locale];
    const en = locale === "en-US";
    for (const model of await call("/api/model-configs")) {
      if (model.protocol === "higgsfield_open") await call(`/api/model-configs/${model.id}`, undefined, "DELETE");
    }
    const page = await browser.newPage({ locale, viewport: { width: 1600, height: 1050 } });
    page.setDefaultTimeout(20000);
    await page.addInitScript((value) => {
      localStorage.setItem("opendirector.locale.v1", value);
      localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
    }, locale);
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    const project = await newProject(`MAGI-2 settings ${locale}`);
    await page.goto(`${base}/ai-tool/ai-canvas/${project}?creation=unified`);
    await page.getByText(text.saved, { exact: true }).waitFor();
    await page.getByRole("button", { name: text.settings, exact: true }).click();
    await page.getByRole("button", { name: text.models, exact: true }).click();
    await page.locator(".cw-model-setup-row").filter({ hasText: text.overview }).getByRole("button").click();
    await page.getByRole("button", { name: text.add, exact: true }).click();
    await page.getByRole("combobox", { name: text.provider, exact: true }).click();
    await page.getByRole("option", { name: "Higgsfield Open", exact: true }).click();
    assert.equal(await page.getByLabel(text.url, { exact: true }).inputValue(), "https://api.higgsfield.ai");
    assert.equal(await page.getByLabel("API Key", { exact: true }).getAttribute("placeholder"), "KEY_ID:KEY_SECRET");
    await page.getByLabel("API Key", { exact: true }).fill("fixture-id:fixture-secret");
    await page.getByRole("checkbox", { name: "sand/magi-2", exact: true }).check();
    const magiRow = page
      .getByRole("checkbox", { name: "sand/magi-2", exact: true })
      .locator("xpath=../..");
    if ((await magiRow.locator(".cw-model-row-toggle").getAttribute("aria-expanded")) === "false")
      await magiRow.locator(".cw-model-row-toggle").click();
    await page.getByText(text.summary, { exact: true }).waitFor();
    await page.getByText("1080P", { exact: true }).waitFor();
    await page.screenshot({ path: join(output, `provider-${locale}.png`), fullPage: true });
    await page.getByText(text.summary, { exact: true }).scrollIntoViewIfNeeded();
    await page.screenshot({ path: join(output, `capabilities-${locale}.png`), fullPage: true });
    const preview = page.getByRole("checkbox", { name: "kling-video/v4.5-preview", exact: true });
    await preview.check();
    const toggle = preview.locator("xpath=../..").locator(".cw-model-row-toggle");
    if ((await toggle.getAttribute("aria-expanded")) === "false") await toggle.click();
    await page.getByText(locale === "zh-CN" ? "Kling 4.5 Preview · 文生视频或首尾帧" : "Kling 4.5 Preview · Text or first/last frames", { exact: true }).waitFor();
    await page.screenshot({ path: join(output, `preview-${locale}.png`), fullPage: true });
    await page.getByRole("button", { name: text.save, exact: true }).click();
    await page.getByRole("button", { name: text.add, exact: true }).waitFor();
    await page.getByRole("button", { name: text.close, exact: true }).click();
    const models = await call("/api/model-configs");
    const model = models.find((item) => item.modelId === "sand/magi-2");
    const kling = models.find((item) => item.modelId === "kling-video/v4.5-preview");
    assert.equal(kling.inputRules.videoCapabilities.defaultDuration, 10);
    assert.equal(model.modelId, "sand/magi-2");
    assert.equal(model.inputRules.videoCapabilities.defaultDuration, 5);

    const custom = await call(`/api/model-configs/${kling.id}`, {
      kind: "video", protocol: kling.protocol, modelId: kling.modelId, url: kling.url,
      videoCapabilities: { ...kling.inputRules.videoCapabilities, defaultResolution: "480P" },
    }, "PATCH");
    assert.equal(custom.inputRules.videoCapabilities.defaultResolution, "480P");

    for (const scenario of [
      { name: "preview-text", mode: "first_frame", files: [], roles: [], prompt: "A blue sphere moves slowly" },
      { name: "preview-frames", mode: "first_frame", files: ["image.png", "image.png"], roles: ["first_frame", "last_frame"], prompt: "" },
      { name: "text", mode: "reference", files: [], roles: [], prompt: "A blue sphere moves slowly" },
      { name: "frames", mode: "first_frame", files: ["image.png", "image.png"], roles: ["first_frame", "last_frame"], prompt: "" },
      { name: "mixed", mode: "reference", files: ["image.png", "video.mp4", "audio.wav"], roles: ["reference", "reference", "reference"], prompt: "" },
      { name: "unsupported", mode: "reference", files: ["unsupported.mp3"], roles: ["reference"], prompt: "Animate" },
    ]) {
      const isPreview = scenario.name.startsWith("preview-");
      const selected = isPreview ? kling : model;
      const projectId = await newProject(`Higgsfield ${scenario.name} ${locale}`);
      const snapshot = () => call(`/api/creation/projects/${projectId}`);
      await page.goto(`${base}/ai-tool/ai-canvas/${projectId}?creation=unified`);
      await page.getByText(text.saved, { exact: true }).waitFor();
      for (const [index, name] of scenario.files.entries()) {
        const response = await fetch(api + `/api/magi2-test-media/${name}`, { headers });
        assert.ok(response.ok);
        await page.getByLabel(text.upload, { exact: true }).setInputFiles({
          name: `${index}-${name}`, mimeType: response.headers.get("content-type"), buffer: Buffer.from(await response.arrayBuffer()),
        });
        await until(snapshot, (value) => value.canvasItems.length === index + 1, "upload asset");
      }
      const sources = (await snapshot()).canvasItems;
      const created = await page.evaluate(async ({ projectId, modelId, sources, scenario }) => {
        const { creationClient } = await import("/src/backend/creationClient.ts");
        const client = creationClient(projectId);
        await client.refresh();
        const specId = crypto.randomUUID(), itemId = crypto.randomUUID();
        const receipt = await client.command("canvas.createGeneration", {
          spec: {
            id: specId, projectId, kind: "video", purpose: "generation", modelConfigId: modelId,
            prompt: scenario.prompt, parameters: { videoMode: scenario.mode, resolution: scenario.name === "preview-frames" ? "auto" : "1080P", durationSeconds: 4, aspectRatio: scenario.name.endsWith("frames") ? "9:16" : "16:9", generateAudio: true },
          },
          item: { id: itemId, projectId, kind: "video", position: { x: 450, y: 80 }, binding: { role: "generation", objectRef: { id: specId } } },
          references: scenario.roles.map((role, index) => ({ id: crypto.randomUUID(), projectId, targetSpecId: specId,
            binding: "follow_current", source: { id: sources[index].id }, role, order: index })),
        });
        assertReceipt(receipt);
        function assertReceipt(value) { if (value.status !== "applied") throw Error(JSON.stringify(value)); }
        return { specId, itemId };
      }, { projectId, modelId: selected.id, sources, scenario });
      await page.reload();
      await page.locator(`.react-flow__node[data-id="${created.itemId}"]`).click();
      await page.getByRole("button", { name: text.settingsButton, exact: true }).click();
      const draft = scenario.name === "preview-frames";
      if (isPreview) {
        assert.equal(await page.getByLabel(text.audio, { exact: true }).count(), 0);
      } else {
        await page.getByLabel(text.audio, { exact: true }).uncheck();
        await until(snapshot, (value) => value.generationSpecs.find((spec) => spec.id === created.specId)?.parameters.generateAudio === false, "audio disabled");
      }
      if (scenario.name.endsWith("frames"))
        await page.screenshot({ path: join(output, `parameters-${locale}.png`), fullPage: true });
      await page.getByRole("button", { name: text.settingsClose, exact: true }).click();
      if (isPreview) {
        const note = page.locator(".cw-composer-provider-note");
        await page.screenshot({ path: join(output, `${scenario.name}-estimate-${locale}.png`) });
        assert.match(await note.innerText(), draft ? /\$0\.20/ : /\$0\.79/);
      }
      await page.getByRole("button", { name: draft ? (en ? "Generate draft" : "生成样片") : text.generate, exact: true }).click();
      if (scenario.name === "unsupported") {
        await page.getByText(text.error, { exact: false }).first().waitFor();
        assert.equal((await snapshot()).jobs.length, 0);
        await page.screenshot({ path: join(output, `format-error-${locale}.png`), fullPage: true });
        evidence.push({ locale, scenario: scenario.name, rejectedBeforeJob: true });
        continue;
      }
      const result = await until(snapshot, (value) => value.jobs.some((job) => job.status === "succeeded"), scenario.name);
      const job = result.jobs[0];
      assert.equal(job.adopted, true);
      if (!isPreview) assert.equal(job.execution.generateAudio, false);
      const expected = scenario.name.endsWith("text") ? "text-to-video" : scenario.name.endsWith("frames") ? "image-to-video" : "reference-to-video";
      const sent = (await call("/api/magi2-test-health")).calls.find((request) => request.key === job.id);
      assert.equal(sent.path, `/${selected.modelId}/${expected}`);
      assert.equal(sent.payload.generate_audio, isPreview ? undefined : false);
      if (isPreview) assert.equal(sent.payload.draft, draft);
      assert.equal(sent.payload.aspect_ratio, scenario.name.endsWith("frames") ? (isPreview ? undefined : "9:16") : "16:9");
      assert.equal("prompt" in sent.payload, scenario.name.endsWith("text"));
      if (scenario.name === "mixed") {
        for (const kind of ["image", "video", "audio"]) assert.equal(sent.payload[`${kind}_urls`].length, 1);
      }
      await page.reload();
      await page.getByText(text.saved, { exact: true }).waitFor();
      const resultNode = page.locator(`.react-flow__node[data-id="${created.itemId}"]`);
      await resultNode.scrollIntoViewIfNeeded();
      await resultNode.locator(".cw-video-frame").hover();
      await page.waitForFunction((id) => [...document.querySelectorAll(`.react-flow__node[data-id="${id}"] video`)]
        .some((video) => video.readyState >= 2), created.itemId);
      if (draft) {
        await resultNode.locator(".cw-node-type").click();
        await page.mouse.move(12, 12);
        await page.locator(".cw-composer .cw-kling-draft").waitFor();
      }
      await page.screenshot({ path: join(output, `${scenario.name}-${locale}.png`), fullPage: true });
      assert.deepEqual((await snapshot()).jobs, result.jobs);
      assert.equal((await call("/api/magi2-test-health")).calls.filter((request) => request.key === job.id).length, 1);
      if (draft) {
        assert.equal(job.inputSnapshot.spec.parameters.resolution, "auto");
        assert.equal(sent.payload.resolution, "480p");
        assert.equal(result.assets.find((asset) => asset.id === job.asset.assetId).metadata.height, 480);
        const finalize = en ? "Generate 1080p final" : "生成 1080p 正片";
        await page.locator(".cw-composer").getByRole("button", { name: finalize, exact: true }).click();
        const interrupted = await until(snapshot, (value) => value.jobs[1]?.resumeAllowed, "lost acknowledgement");
        const attempt = interrupted.jobs[1];
        assert.equal(attempt.errorDetails.category, "submission_unknown");
        assert.equal(attempt.recovery, "submit");
        await page.reload();
        await page.getByRole("button", { name: en ? "Generation history" : "生成历史", exact: true }).click();
        const recover = page.getByRole("button", { name: en ? "Check the original task again" : "继续查询原任务", exact: true });
        await recover.waitFor();
        assert.equal(await page.getByRole("button", { name: finalize, exact: true }).count(), 0);
        await page.screenshot({ path: join(output, `recover-${locale}.png`), fullPage: true });
        await recover.click();
        const finished = await until(snapshot, (value) => value.jobs.filter((item) => item.status === "succeeded").length === 2, "final");
        const final = finished.jobs.find((item) => item.id !== job.id);
        assert.equal(final.inputSnapshot.sourceDraftJobId, job.id);
        assert.equal(final.adopted, false);
        assert.equal(finished.assets.find((asset) => asset.id === final.asset.assetId).metadata.height, 1080);
        assert.equal(finished.jobs.length, 2);
        assert.equal(final.id, attempt.id);
        const posts = (await call("/api/magi2-test-health")).calls.filter((request) => request.key === final.id);
        assert.equal(posts.length, 2);
        const [post, replay] = posts;
        assert.deepEqual(replay, post);
        assert.equal(post.path, "/kling-video/v4.5-preview/finalize-draft");
        assert.deepEqual(post.payload, { draft_id: job.externalTaskId });
        await page.reload();
        await page.getByRole("button", { name: en ? "Generation history" : "生成历史", exact: true }).click();
        await page.getByText(en ? "480p draft · Final generated" : "480p 样片 · 已生成正片", { exact: true }).first().waitFor();
        assert.equal(await page.getByRole("button", { name: finalize, exact: true }).count(), 0);
        await page.screenshot({ path: join(output, `preview-final-${locale}.png`), fullPage: true });
        evidence.push({ locale, scenario: "final", projectId, jobId: final.id, assetId: final.asset.assetId, path: post.path });
      }
      evidence.push({ locale, scenario: scenario.name, projectId, jobId: job.id, assetId: job.asset.assetId, path: sent.path });
    }
    assert.deepEqual(errors, []);
    await page.close();
  }
  await writeFile(join(output, "acceptance.json"), JSON.stringify(evidence, null, 2));
  console.log(JSON.stringify({ passed: true, scenarios: evidence.length, output }));
} finally {
  await browser.close();
}
