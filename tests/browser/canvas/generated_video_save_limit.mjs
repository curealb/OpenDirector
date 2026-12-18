import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { createServer } from "node:http";
import { once } from "node:events";
import { addCanvasNode } from "../canvas_creation.mjs";
import { launchBrowser } from "../engine.mjs";
import { chooseGenerationModel } from "../providers/model_picker.mjs";

const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
const api = process.env.CREATION_API_URL ?? "http://127.0.0.1:8019";
async function call(path, method = "GET", body) {
  const response = await fetch(api + path, {
    method,
    headers: { "X-OpenDirector-Request": "1", "Content-Type": "application/json" },
    ...(body ? { body: JSON.stringify(body) } : {}),
  });
  assert.ok(response.ok, await response.clone().text());
  return response.json();
}
assert.equal((await call("/api/creation-test-health")).httpGenerationFixture, true);
const unknownLength = process.env.OPENDIRECTOR_VIDEO_UNKNOWN_LENGTH === "1";
const initial = await call("/api/settings");

const clip = execFileSync("ffmpeg", ["-v", "error", "-f", "lavfi", "-i",
  "testsrc2=s=320x180:r=15", "-t", "2", "-c:v", "libx264", "-threads", "1",
  "-pix_fmt", "yuv420p", "-movflags", "frag_keyframe+empty_moov", "-f", "mp4", "pipe:1"]);
const padding = Buffer.alloc(1024 * 1024 + 1 - clip.length);
padding.writeUInt32BE(padding.length);
padding.write("free", 4);
const output = Buffer.concat([clip, padding]);
let submissions = 0;
let downloads = 0;
const provider = createServer((req, res) => {
  function reply(data) {
    res.writeHead(200, { "content-type": "application/json" });
    res.end(JSON.stringify(data));
  }
  if (req.method === "POST" && req.url === "/v1/videos") {
    submissions++;
    req.resume();
    req.on("end", () => reply({ id: "saved-video" }));
  } else if (req.url === "/v1/videos/saved-video") {
    reply({ status: "completed" });
  } else if (req.url === "/v1/videos/saved-video/content") {
    downloads++;
    res.writeHead(200, {
      "content-type": "video/mp4",
      ...(unknownLength ? {} : { "content-length": output.length }),
    });
    if (unknownLength) res.write(output.subarray(0, 65536));
    res.end(unknownLength ? output.subarray(65536) : output);
  } else {
    res.writeHead(404);
    res.end();
  }
});
provider.listen(0, "127.0.0.1");
await once(provider, "listening");
let browser;
try {
  await call("/api/settings", "PATCH", { generatedVideoMaxMiB: 1 });
  const config = await call("/api/model-configs", "POST", {
    kind: "video", modelId: "save-limit-fixture", url: `http://127.0.0.1:${provider.address().port}/v1`,
    apiKey: "", protocol: "vllm_omni", connectionType: "self_hosted", authMode: "none",
    videoAdapter: "standard", capabilityAutoCheck: false,
    videoCapabilities: {
      outputs: [{ resolution: "480P", width: 832, height: 480, durations: [5] }],
      defaultResolution: "480P", defaultDuration: 5, dimensionStep: 2,
    },
  });
  const projectId = crypto.randomUUID();
  const route = `/api/creation/projects/${projectId}`;
  await call(route + "/commands", "POST", {
    commandId: crypto.randomUUID(), projectId, type: "project.create",
    payload: { name: `Video limit ${projectId.slice(0, 8)}` },
  });
  browser = await launchBrowser();
  const evidenceDir = process.env.OPENDIRECTOR_VIDEO_LIMIT_EVIDENCE;
  const page = await browser.newPage({ locale: "zh-CN", viewport: { width: 1500, height: 1000 },
    ...(evidenceDir ? { recordVideo: { dir: evidenceDir, size: { width: 1500, height: 1000 } } } : {}) });
  const evidenceName = unknownLength ? "unknown" : "declared";
  page.setDefaultTimeout(15000);
  await page.addInitScript(() => localStorage.setItem("opendirector.modelSetup.v1", "dismissed"));
  await page.goto(`${base}/ai-tool/ai-canvas/${projectId}?creation=unified`);
  await page.getByText("已保存到本机", { exact: true }).waitFor();
  await addCanvasNode(page, "视频");
  await chooseGenerationModel(page, `config:${config.id}`);
  await page.getByRole("textbox", { name: "生成提示词", exact: true }).fill("Fixture video");
  await page.getByRole("button", { name: "提交生成", exact: true }).click();
  await page.getByRole("button", { name: "生成历史", exact: true }).click();
  await page.getByText(unknownLength
    ? /已接收至少.*超过 1 MiB 的保存上限；成片总大小未知/
    : /成片大小约.*超过 1 MiB 的保存上限/).first().waitFor();
  if (evidenceDir) await page.screenshot({ path: `${evidenceDir}/${evidenceName}-limit.png` });
  const failed = (await call(route)).jobs[0];
  assert.equal(failed.status, "failed");
  assert.deepEqual(failed.errorDetails.videoSaveLimit, {
    limitBytes: 1024 * 1024, bytes: output.length, sizeKind: unknownLength ? "received" : "total",
  });
  assert.equal(submissions, 1);
  await page.getByRole("button", { name: "调整保存上限", exact: true }).click();
  const limit = page.getByRole("combobox", { name: "生成视频保存上限", exact: true });
  await limit.waitFor();
  assert.equal(await limit.inputValue(), "1");
  await Promise.all([
    page.waitForResponse((res) => new URL(res.url()).pathname === "/api/settings" &&
      res.request().method() === "PATCH" && res.ok()),
    limit.selectOption("256"),
  ]);
  if (evidenceDir) await page.screenshot({ path: `${evidenceDir}/${evidenceName}-settings.png` });
  await page.getByRole("button", { name: "关闭设置", exact: true }).click();
  await page.getByRole("button", { name: "恢复原任务", exact: true }).click();
  let settled;
  for (let i = 0; i < 100 && !settled; i++) {
    const current = await call(route);
    if (current.jobs[0]?.status === "succeeded") settled = current;
    else await new Promise((resolve) => setTimeout(resolve, 100));
  }
  assert.ok(settled, "The original task did not finish after adjusting the setting");
  assert.equal(settled.jobs.length, 1);
  assert.equal(settled.jobs[0].id, failed.id);
  assert.equal(submissions, 1);
  assert.equal(downloads, 2);
  assert.equal(settled.assets[0].metadata.size, output.length);
  if (evidenceDir) {
    await page.getByRole("button", { name: "恢复原任务", exact: true }).waitFor({ state: "detached" });
    await page.screenshot({ path: `${evidenceDir}/${evidenceName}-recovered.png` });
    const video = page.video();
    await page.close();
    await video?.saveAs(`${evidenceDir}/${evidenceName}-recovery.webm`);
  }
  console.log("PASS: size error opens General settings and resumes the same video task");
} finally {
  await browser?.close();
  provider.closeAllConnections();
  await new Promise((resolve) => provider.close(resolve));
  await call("/api/settings", "PATCH", { generatedVideoMaxMiB: initial.generatedVideoMaxMiB });
}
