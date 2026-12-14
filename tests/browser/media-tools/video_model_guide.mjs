import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { launchBrowser } from "../engine.mjs";

const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
const headers = { "X-OpenDirector-Request": "1" };
const browser = await launchBrowser();
const page = await browser.newPage({
  locale: "zh-CN",
  viewport: { width: 1800, height: 900 },
});
page.setDefaultTimeout(6000);
const button = (name) => page.getByRole("button", { name, exact: true });
try {
  const health = await page.request.get(base + "/api/creation-test-health", {
    headers,
  });
  assert.equal((await health.json()).isolated, true);
  const projectId = crypto.randomUUID();
  const project = base + "/api/creation/projects/" + projectId;
  const create = await page.request.post(project + "/commands", {
    headers,
    data: {
      projectId,
      commandId: crypto.randomUUID(),
      type: "project.create",
      payload: { name: "Video model guide " + projectId },
    },
  });
  assert.ok(create.ok(), await create.text());
  await page.addInitScript(() =>
    localStorage.setItem("opendirector.modelSetup.v1", "dismissed"),
  );
  const connected = new Set();
  const capabilities = {
    "video.edit": "视频局部重绘",
    "video.matting": "视频抠像",
    "video.motion_capture": "深度动作捕捉",
    "video.camera": "相机与场景估计",
    "video.body_capture": "三维人体重建",
  };
  await page.route("**/api/tools", async (route) => {
    const response = await route.fetch();
    const catalog = await response.json();
    for (const tool of catalog.tools) {
      if (
        ![
          "video-edit",
          "video-partial-reshoot",
          "video-subtitle-erasure",
          "video-matting",
          "video-depth-capture",
          "video-structure-reference",
          "video-blockout",
        ].includes(tool.id)
      )
        continue;
      const missing = [];
      for (const key of Object.keys(tool.models)) {
        tool.models[key] = connected.has(key) ? [{ id: key, label: key }] : [];
        if (!connected.has(key)) missing.push(capabilities[key]);
      }
      tool.available = missing.length === 0;
      tool.reason = tool.available
        ? undefined
        : `需要接入具备「${missing.join("、")}」能力的模型。`;
    }
    await route.fulfill({ response, json: catalog });
  });
  const samService = {
    id: crypto.randomUUID(),
    kind: "video",
    modelId: "facebook/sam3",
    url: "http://127.0.0.1:18631/v1",
    protocol: "vllm_omni_segmentation",
    connectionType: "api",
    authMode: "none",
    proxyMode: "direct",
  };
  await page.route("**/api/model-configs", (route) =>
    route.fulfill({ json: [samService] }),
  );
  const offered = {
    "video.matting": ["facebook/sam3", "sam-alias"],
    "video.camera": ["depth-anything/DA3-LARGE-1.1"],
    "video.body_capture": ["jetjodh/sam-3d-body-dinov3"],
  };
  const probes = [];
  await page.route("**/api/model-configs/discover-tool", async (route) => {
    const data = route.request().postDataJSON();
    probes.push(data);
    if (data.url?.endsWith("/offline")) {
      await route.fulfill({ status: 400, json: { detail: "Service offline" } });
      return;
    }
    const compatible = Object.fromEntries(
      data.capabilities.map((key) => [key, offered[key] ?? []]),
    );
    const models = [
      ...new Set(["facebook/sam3", ...Object.values(compatible).flat()]),
    ];
    await route.fulfill({ json: { models, compatible } });
  });
  const attempts = [];
  await page.route("**/api/model-configs/connect-tool", async (route) => {
    const data = route.request().postDataJSON();
    attempts.push(data.capability);
    if (
      data.capability === "video.body_capture" &&
      attempts.filter((id) => id === data.capability).length === 1
    ) {
      await route.fulfill({
        status: 400,
        json: { detail: "Model not listed" },
      });
    } else {
      connected.add(data.capability);
      await route.fulfill({ json: { id: data.capability } });
    }
  });
  await page.goto(base + "/ai-tool/ai-canvas/" + projectId);
  await page.getByText("已保存到本机", { exact: true }).waitFor();
  const buffer = execFileSync("ffmpeg", [
    "-v",
    "error",
    "-f",
    "lavfi",
    "-i",
    "color=c=blue:s=160x96:r=10:d=1",
    "-c:v",
    "libx264",
    "-movflags",
    "frag_keyframe+empty_moov",
    "-f",
    "mp4",
    "pipe:1",
  ]);
  await page
    .getByLabel("选择本地素材文件", { exact: true })
    .setInputFiles({
      name: "source.mp4",
      mimeType: "video/mp4",
      buffer,
    });
  const selectVideo = () =>
    page.locator(".react-flow__node").click({ position: { x: 40, y: 60 } });
  const guide = button("Connect video model");
  const group = (name) => page.getByRole("group", { name, exact: true });
  const url = "http://127.0.0.1:19097/v1";
  const check = button("Connect and continue");
  const probe = button("Check service");
  const choices = (parent) =>
    parent.getByRole("combobox", { name: "Compatible models", exact: true });
  async function newService(parent) {
    const service = parent.getByRole("combobox", {
      name: "Service",
      exact: true,
    });
    if (await service.count()) await service.selectOption("");
    await parent.getByLabel("Service URL", { exact: true }).fill(url);
  }
  const closeEditor = () =>
    page
      .locator(".cw-video-action-editor")
      .getByRole("button", { name: /^Close / })
      .click();
  async function startSetup() {
    await guide.waitFor();
    assert.ok(await button("Generate").isDisabled());
    await page
      .getByRole("status")
      .filter({ hasText: "Setup needed" })
      .waitFor();
    await guide.click();
    await button("Connect model").first().waitFor();
    assert.equal(await button("Add service").count(), 0);
  }
  async function ready() {
    await page
      .getByRole("status")
      .filter({ hasText: "Ready to submit" })
      .waitFor();
    assert.ok(await button("Generate").isEnabled());
    assert.equal(await guide.count(), 0);
  }

  const toolbar = page.locator(".cw-selection-toolbar");
  const category = (name) => toolbar.getByRole("button", { name, exact: true });
  const item = (name) => page.getByRole("menuitem", { name, exact: true });
  async function pending(section, title) {
    await category(section).click();
    await item(title).getByText("Setup needed", { exact: true }).waitFor();
    await item(title).click();
    await button("Connect model").first().waitFor();
  }

  await selectVideo();
  await category("画质与压缩").press("ArrowDown");
  await item("补帧").waitFor();
  await page.keyboard.press("Escape");
  await category("主体与结构").click();
  assert.equal(await item("应用遮罩").count(), 0);
  await item("结构参考与主体深度").click();
  await button("返回").click();
  await page.getByLabel("输出类型", { exact: true }).selectOption("subject-depth");
  assert.equal(await page.getByLabel("输出类型", { exact: true }).inputValue(), "subject-depth");
  await page
    .locator(".cw-video-action-editor")
    .getByRole("button", { name: /^关闭/ })
    .click();
  await selectVideo();
  await category("视频改写").click();
  await item("局部重拍").getByText("待接入", { exact: true }).waitFor();
  await item("局部重拍").click();
  await button("接入模型").click();
  await page.getByLabel("服务地址", { exact: true }).fill(url);
  await button("检测服务").click();
  await page.getByText(/未找到兼容模型/).waitFor();
  await button("返回").click();
  await page
    .locator(".cw-video-action-editor")
    .getByRole("button", { name: /^关闭/ })
    .click();
  await selectVideo();
  await button("EN").click();
  await category("Cut & crop").waitFor();
  assert.equal(await category("Tools").count(), 0);
  const sections = {
    "Cut & crop": [
      "Trim duration",
      "Crop video frame",
      "Capture first frame",
      "Capture last frame",
      "Capture custom frame",
    ],
    "Quality & compression": [
      "Smart upscale",
      "Frame interpolation",
      "Compress Video",
    ],
    Rewrite: [
      "Extend video",
      "Partial reshoot",
      "Video edit",
      "Erase subtitles",
    ],
    "Subject & structure": [
      "Video matting",
      "Depth video",
      "Structure & subject depth",
      "3D blockout",
    ],
    Audio: ["Extract audio", "Separate tracks"],
  };
  for (const [section, titles] of Object.entries(sections)) {
    await category(section).click();
    await item(titles[0]).waitFor();
    assert.equal(await page.getByRole("menuitem").count(), titles.length);
    for (const title of titles)
      assert.equal(await item(title).count(), 1, title);
    await page.keyboard.press("Escape");
  }
  await page.setViewportSize({ width: 480, height: 760 });
  await button("Show canvas").click();
  await category("More").press("ArrowDown");
  await item("Extract audio").waitFor();
  await button("Transcribe speech").waitFor();
  assert.ok(
    await toolbar.evaluate((bar) => bar.scrollWidth <= bar.clientWidth),
  );
  await page.keyboard.press("Escape");
  await page.setViewportSize({ width: 1800, height: 900 });
  await category("Audio").waitFor();
  for (const title of ["Video edit", "Partial reshoot", "Erase subtitles"]) {
    await pending("Rewrite", title);
    await group("MiniMax H3").waitFor();
    assert.equal(await page.getByLabel("Model ID", { exact: true }).count(), 0);
    assert.equal(await button("Fetch models").count(), 0);
    assert.equal(
      await page.getByLabel("Service URL", { exact: true }).count(),
      0,
    );
    if (title === "Partial reshoot") {
      await button("Connect model").click();
      const service = page.getByRole("combobox", {
        name: "Service",
        exact: true,
      });
      assert.equal(await service.inputValue(), "");
      await service.selectOption(samService.id);
      await page.getByText(/No compatible models/).waitFor();
      assert.deepEqual(probes.at(-1), {
        capabilities: ["video.edit"],
        configId: samService.id,
      });
      assert.equal(await choices(page).count(), 0);
      assert.equal(await check.and(page.locator(":enabled")).count(), 0);
      assert.deepEqual(attempts, []);
    }
    await button("Back").click();
    await closeEditor();
    await selectVideo();
  }
  await pending("Subject & structure", "Depth video");
  await group("Video Depth Anything Small").waitFor();
  await button("Advanced settings").click();
  await button("Add service").waitFor();
  assert.equal(await button("Video").getAttribute("aria-pressed"), "true");
  await button("Close settings").click();
  await button("Back").click();
  await closeEditor();

  await selectVideo();
  await pending("Subject & structure", "Video matting");
  await button("Back").click();
  const subject = page.getByRole("textbox", { name: "Subjects to matte" });
  await subject.fill("runner");
  await startSetup();
  await button("Connect model").click();
  await newService(page);
  const key = page.getByLabel("API key (optional)", { exact: true });
  const address = page.getByLabel("Service URL", { exact: true });
  await address.fill(url + "/offline");
  await probe.click();
  await page
    .getByRole("alert")
    .filter({ hasText: "Service offline" })
    .waitFor();
  await address.fill(url);
  await key.fill("draft-key");
  await probe.click();
  await choices(page).selectOption("sam-alias");
  await address.fill(url + "/other");
  assert.equal(await key.inputValue(), "");
  assert.equal(await choices(page).count(), 0);
  await probe.click();
  await choices(page).selectOption("facebook/sam3");
  await check.click();
  await ready();
  assert.equal(await subject.inputValue(), "runner");
  await closeEditor();
  await selectVideo();
  await pending("Subject & structure", "Structure & subject depth");
  assert.equal(await group("SAM 3").count(), 0);
  await group("Video Depth Anything Small").waitFor();
  await button("Back").click();
  await page.getByLabel("Output", { exact: true }).selectOption("subject-depth");
  assert.equal(await page.getByLabel("Output", { exact: true }).inputValue(), "subject-depth");
  await closeEditor();

  await selectVideo();
  await pending("Subject & structure", "3D blockout");
  assert.equal(await group("SAM 3").count(), 0);
  const camera = group("Depth Anything 3");
  const body = group("SAM 3D Body");
  await page.getByLabel("Use one service for all models").check();
  await newService(camera);
  await key.fill("shared-key");
  await probe.click();
  await choices(body).waitFor();
  assert.equal(await choices(camera).inputValue(), offered["video.camera"][0]);
  assert.equal(
    await choices(body).inputValue(),
    offered["video.body_capture"][0],
  );
  assert.equal(
    await choices(camera).locator('option[value="facebook/sam3"]').count(),
    0,
  );
  assert.deepEqual(probes.at(-1).capabilities.sort(), [
    "video.body_capture",
    "video.camera",
  ]);
  await check.click();
  await page.getByRole("alert").first().waitFor();
  await camera.waitFor({ state: "hidden" });

  assert.equal(
    await body.getByLabel("Service URL", { exact: true }).inputValue(),
    url,
  );
  assert.equal(await key.inputValue(), "shared-key");
  await body.getByLabel("Service URL", { exact: true }).fill(url + "/retry");
  assert.equal(await key.inputValue(), "");
  assert.equal(await choices(body).count(), 0);
  await probe.click();
  await check.click();
  await ready();
  await closeEditor();
  await selectVideo();
  await category("Subject & structure").click();
  await item("3D blockout").waitFor();
  assert.equal(await item("3D blockout").getByText("Setup needed").count(), 0);
  await page.keyboard.press("Escape");
  await pending("Rewrite", "Video edit");
  assert.deepEqual(attempts, [
    "video.matting",
    "video.camera",
    "video.body_capture",
    "video.body_capture",
  ]);
  const tasks = await page.request.get(project + "/tool-tasks", { headers });
  assert.deepEqual((await tasks.json()).tasks, []);
} catch (error) {
  console.error((await page.locator("body").innerText()).slice(-650));
  throw error;
} finally {
  await browser.close();
}
