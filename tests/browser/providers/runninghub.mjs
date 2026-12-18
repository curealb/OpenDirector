import { checkBadge } from "../brand_badge.mjs";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdir, mkdtemp } from "node:fs/promises";
import { join } from "node:path";
import { launchBrowser } from "../engine.mjs";

const web = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
const api = process.env.CREATION_API_URL ?? "http://127.0.0.1:8019";
const captureRoot = process.env.CREATION_SCREENSHOTS;
const modelId = "kling-v4.5-preview";
const headers = {
  "X-OpenDirector-Request": "1",
  "Content-Type": "application/json",
};
async function call(path, body, method = body ? "POST" : "GET") {
  const response = await fetch(api + path, {
    headers,
    method,
    body: JSON.stringify(body),
  });
  assert.ok(response.ok, await response.clone().text());
  return response.status === 204 ? null : response.json();
}

const health = await call("/api/creation-test-health");
assert.ok(health.isolated && health.provider === "fixture");
let output;
if (captureRoot) {
  await mkdir(captureRoot, { recursive: true });
  output = await mkdtemp(join(captureRoot, "runninghub-"));
  console.log("RunningHub captures", output);
}
const browser = await launchBrowser();
try {
  for (const locale of ["en-US", "zh-CN"]) {
    const en = locale === "en-US";
    for (const model of await call("/api/model-configs")) {
      if (model.protocol === "runninghub")
        await call(`/api/model-configs/${model.id}`, undefined, "DELETE");
    }
    const projectId = crypto.randomUUID();
    const path = `/api/creation/projects/${projectId}`;
    await call(path + "/commands", {
      commandId: crypto.randomUUID(),
      projectId,
      type: "project.create",
      payload: { name: `RunningHub ${locale} ${projectId.slice(0, 6)}` },
    });
    const viewport = { width: 1440, height: 960 };
    const page = await browser.newPage({
      locale,
      viewport,
      ...(output && {
        recordVideo: { dir: output, size: viewport },
      }),
    });
    page.setDefaultTimeout(30000);
    page.setDefaultNavigationTimeout(90000);
    const errors = [];
    page.on("pageerror", (error) => {
      console.error(error.message);
      errors.push(error.message);
    });
    await page.addInitScript((language) => {
      localStorage.setItem("opendirector.locale.v1", language);
      localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
    }, locale);
    const button = (name) => page.getByRole("button", { name, exact: true });
    const saved = () =>
      page
        .getByText(en ? "Saved on this device" : "已保存到本机", {
          exact: true,
        })
        .waitFor();
    const capture = (name) =>
      output && page.screenshot({ path: join(output, `${name}-${locale}.png`) });
    await page.goto(`${web}/ai-tool/ai-canvas/${projectId}?creation=unified`);
    await saved();
    await button(en ? "Settings" : "设置").click();
    await button(en ? "Model connections" : "模型接入").click();
    await page
      .locator(".cw-model-setup-row")
      .filter({ hasText: en ? "Video model" : "视频模型" })
      .getByRole("button")
      .click();
    await button(en ? "Add service" : "添加服务").click();
    await page
      .getByRole("combobox", { name: en ? "Provider" : "提供商", exact: true })
      .click();
    const provider = page.getByRole("option", { name: "RunningHub", exact: true });
    const logo = '.cw-model-logo[title="RunningHub"]';
    await checkBadge(provider.locator(logo), "RH");
    await capture("provider-list");
    await provider.click();
    await checkBadge(page.locator(".cw-provider-trigger").locator(logo), "RH");
    const key = page.getByLabel("API Key", { exact: true });
    const help = page.getByRole("link", {
      name: en ? "Get a RunningHub API key" : "获取 RunningHub API Key",
    });
    assert.equal(await help.getAttribute("href"), "https://www.runninghub.cn/call-api/bill-task?tab=keys&type=shared");
    assert.equal(await help.getAttribute("target"), "_blank");
    const description = await key.evaluate((input) =>
      document.getElementById(input.getAttribute("aria-describedby"))?.textContent,
    );
    assert.match(description, en ? /Enterprise Shared/ : /企业级-共享/);
    await capture("key-help");
    await key.fill("runninghub-browser-fixture");
    const option = page.getByRole("checkbox", { name: modelId, exact: true });
    await option.check();
    const row = page.locator(".cw-model-option").filter({ has: option });
    await row.locator(".cw-model-row-toggle").click();
    await row
      .getByText("480P / 1080P", { exact: true })
      .scrollIntoViewIfNeeded();
    await capture("provider");
    await button(en ? "Save service" : "保存服务").click();
    await button(en ? "Add service" : "添加服务").waitFor();
    await button(en ? "Close settings" : "关闭设置").click();
    const model = (await call("/api/model-configs")).find(
      (item) => item.protocol === "runninghub",
    );
    assert.equal(model.modelId, modelId);
    assert.equal(model.url, "https://www.runninghub.cn/openapi/v2");
    const itemId = await page.evaluate(
      async ({ projectId, modelConfigId }) => {
        const { creationClient } =
          await import("/src/backend/creationClient.ts");
        const client = creationClient(projectId);
        await client.refresh();
        const id = crypto.randomUUID(),
          itemId = crypto.randomUUID();
        const receipt = await client.command("canvas.createGeneration", {
          spec: {
            id,
            projectId,
            kind: "video",
            purpose: "generation",
            modelConfigId,
            prompt: "Moving color chart",
            parameters: {
              videoMode: "first_frame",
              resolution: "480P",
              durationSeconds: 3,
              aspectRatio: "16:9",
            },
          },
          item: {
            id: itemId,
            projectId,
            kind: "video",
            position: { x: 200, y: 100 },
            binding: { role: "generation", objectRef: { id } },
          },
        });
        if (receipt.status !== "applied") throw Error(JSON.stringify(receipt));
        return itemId;
      },
      { projectId, modelConfigId: model.id },
    );
    const node = page.locator(`.react-flow__node[data-id="${itemId}"]`);
    const history = button(en ? "Generation history" : "生成历史");
    async function completed(count, currentId) {
      const deadline = Date.now() + 25000;
      for (;;) {
        const snapshot = await call(path);
        for (const job of snapshot.jobs)
          assert.notEqual(job.status, "failed", JSON.stringify(job.error));
        if (
          snapshot.results.length === count &&
          (!currentId ||
            snapshot.generationSpecs[0].currentResultId === currentId)
        )
          return snapshot;
        assert.ok(Date.now() < deadline, JSON.stringify(snapshot.jobs));
        await new Promise((resolve) => setTimeout(resolve, 150));
      }
    }
    await page.reload();
    await node.click();
    await capture("draft-settings");
    await button(en ? "Generate draft" : "生成样片").click();
    const draft = (await completed(1)).jobs[0];
    assert.ok(draft.externalTaskId && draft.adopted);
    await page.reload();
    await saved();
    await node.locator("video[poster]").waitFor();
    await history.click();
    const finalize = page.locator(".cw-history-entry").getByRole("button", { name: en ? "Generate 1080p final" : "生成 1080p 正片", exact: true });
    await finalize.waitFor();
    await capture("history");
    await finalize.click();
    const result = await completed(2);
    const final = result.jobs.find((job) => job.id !== draft.id);
    assert.ok(
      final.externalTaskId && final.externalTaskId !== draft.externalTaskId,
    );
    assert.equal(final.inputSnapshot.sourceDraftJobId, draft.id);
    assert.equal(final.execution.resolution, "1080P");
    assert.equal(final.adopted, false);
    await page.reload();
    await saved();
    await history.click();
    const candidate = page
      .locator(".cw-history-entry")
      .filter({ hasText: en ? "1080p final · Generated from a draft" : "1080p 正片 · 由历史样片生成" });
    await candidate
      .getByRole("button", {
        name: en ? "Use result" : "选用结果",
        exact: true,
      })
      .click();
    const adopted = await completed(
      2,
      result.results.find((r) => r.jobId === final.id).id,
    );
    for (const [job, height] of [
      [draft, 480],
      [final, 1080],
    ]) {
      const id = job.asset.assetId;
      assert.equal(
        adopted.assets.find((asset) => asset.id === id).metadata.height,
        height,
      );
      const response = await fetch(api + path + `/assets/${id}/content`, {
        headers,
        redirect: "error",
      });
      assert.ok(response.ok);
      const bytes = new Uint8Array(await response.arrayBuffer());
      assert.equal(Buffer.from(bytes.subarray(4, 8)).toString("ascii"), "ftyp");
      const digest = createHash("sha256").update(bytes).digest("hex");
      assert.equal(job.asset.fingerprint, `sha256:${digest}`);
      if (output) console.log(locale, projectId, height, digest);
    }
    await page.reload();
    await saved();
    await node.waitFor();
    await node.locator("video[poster]").waitFor();
    await history.click();
    await page.locator(".cw-history-entry").nth(1).waitFor();
    await page
      .getByText(
        en
          ? "1080p final · Generated from a draft"
          : "1080p 正片 · 由历史样片生成",
        { exact: true },
      )
      .waitFor();
    await capture("final");
    assert.deepEqual(errors, []);
    await page.close();
    if (page.video())
      await page.video().saveAs(join(output, `runninghub-${locale}.webm`));
  }
} finally {
  await browser.close();
}
