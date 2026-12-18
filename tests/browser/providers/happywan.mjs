import assert from "node:assert/strict";
import { mkdir, mkdtemp } from "node:fs/promises";
import { join } from "node:path";
import { launchBrowser } from "../engine.mjs";

const web = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
const api = process.env.CREATION_API_URL ?? "http://127.0.0.1:8019";
const captureRoot = process.env.CREATION_SCREENSHOTS;
const modelId = "happywan-prime";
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
  output = await mkdtemp(join(captureRoot, "happywan-"));
  console.log("HappyWan captures", output);
}
const browser = await launchBrowser();
try {
  const protocol = "happywan_video";
  for (const locale of ["en-US", "zh-CN"]) {
    const en = locale === "en-US";
    for (const model of await call("/api/model-configs")) {
      if (model.protocol === protocol)
        await call(`/api/model-configs/${model.id}`, undefined, "DELETE");
    }
    const savedOrigin = "https://ws-saved.cn-beijing.maas.aliyuncs.com";
    const savedUrl = savedOrigin + (en ? ":443/api/v1/" : "");
    await call("/api/model-configs/batch", {
      kind: "video", url: savedUrl, modelIds: ["happywan"], apiKey: "fixture-saved",
      protocol, connectionType: "api", authMode: "bearer",
    });
    const projectId = crypto.randomUUID();
    const path = `/api/creation/projects/${projectId}`;
    await call(path + "/commands", {
      commandId: crypto.randomUUID(),
      projectId,
      type: "project.create",
      payload: { name: `HappyWan ${locale} ${projectId.slice(0, 6)}` },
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
      output &&
      page.screenshot({
        path: join(output, `${protocol}-${name}-${locale}.png`),
      });
    await page.goto(`${web}/ai-tool/ai-canvas/${projectId}?creation=unified`);
    await saved();
    await button(en ? "Settings" : "设置").click();
    await button(en ? "Model connections" : "模型接入").click();
    await page
      .locator(".cw-model-setup-row")
      .filter({ hasText: en ? "Video model" : "视频模型" })
      .getByRole("button")
      .click();
    const savedService = page.locator(".cw-model-service").filter({ hasText: "ws-saved" });
    await savedService.getByRole("button", { name: en ? "Manage" : "管理", exact: true }).click();
    const save = button(en ? "Save service" : "保存服务");
    const savedBase = page.getByLabel("Base URL", { exact: true });
    assert.equal(await savedBase.inputValue(), savedUrl);
    assert.ok(await save.isEnabled());
    await savedBase.fill(savedOrigin.replace("ws-saved", "ws-different"));
    assert.ok(await save.isDisabled());
    await savedBase.fill(savedOrigin + "/compatible-mode/v1");
    assert.equal(await page.getByLabel("API Key", { exact: true }).inputValue(), "");
    await save.click();
    await button(en ? "Add service" : "添加服务").waitFor();
    assert.ok((await call("/api/model-configs")).some((item) => item.url === savedUrl));
    await button(en ? "Add service" : "添加服务").click();
    await page
      .getByRole("combobox", {
        name: en ? "Provider" : "提供商",
        exact: true,
      })
      .click();

    await page
      .getByRole("option", {
        name: en ? "Alibaba Cloud Model Studio" : "阿里云百炼",
        exact: true,
      })
      .click();
    const base = page.getByLabel("Base URL", { exact: true });
    const key = page.getByLabel("API Key", { exact: true });
    const endpoint = page.locator(".cw-model-connection-details input[readonly]");
    const singapore = "https://ws-test.ap-southeast-1.maas.aliyuncs.com";
    await key.fill("before-url");
    await base.fill(singapore + ".example.com/compatible-mode/v1");
    assert.equal(await base.getAttribute("aria-invalid"), "true");
    assert.equal(await endpoint.inputValue(), "");
    assert.ok(await button(en ? "Save service" : "保存服务").isDisabled());
    await base.fill(singapore + "/compatible-mode/v1");
    assert.equal(await base.inputValue(), singapore + "/compatible-mode/v1");
    assert.equal(await key.inputValue(), "before-url");
    assert.equal(await endpoint.inputValue(), singapore + "/api/v1");
    await page.getByText(en ? "Detected workspace ws-test · Singapore" : "已识别工作空间 ws-test · 新加坡").waitFor();
    assert.equal(
      await page.getByRole("link", {
        name: en ? "Get the Model Studio Base URL and API key (Singapore)" : "获取百炼 Base URL 和 API Key（新加坡）",
      }).getAttribute("href"),
      "https://bailian.console.aliyun.com/ap-southeast-1/model/settings/api-key",
    );
    await base.fill(singapore + "/apps/anthropic");
    assert.equal(await key.inputValue(), "before-url");
    await base.fill("https://ws-fixture.ap-southeast-1.maas.aliyuncs.com");
    assert.equal(await key.inputValue(), "");
    await key.fill("singapore-only");
    await base.fill("https://ws-fixture.cn-beijing.maas.aliyuncs.com/compatible-mode/v1");
    assert.equal(await key.inputValue(), "");
    assert.equal(await endpoint.inputValue(), "https://ws-fixture.cn-beijing.maas.aliyuncs.com/api/v1");
    const keyLink = page.getByRole("link", {
      name: en ? "Get the Model Studio Base URL and API key (Beijing)" : "获取百炼 Base URL 和 API Key（北京）",
      exact: true,
    });
    await keyLink.waitFor();
    assert.equal(
      await keyLink.getAttribute("href"),
      "https://bailian.console.aliyun.com/cn-beijing/model/settings/api-key",
    );
    assert.equal(await keyLink.getAttribute("target"), "_blank");
    assert.equal(await keyLink.getAttribute("rel"), "noopener noreferrer");
    assert.equal(
      await key.getAttribute("aria-describedby"),
      await keyLink.locator("..").getAttribute("id"),
    );
    await key.fill("fixture-happywan");
    await page.getByRole("checkbox", { name: modelId, exact: true }).check();
    await capture("provider");
    await button(en ? "Save service" : "保存服务").click();
    await button(en ? "Add service" : "添加服务").waitFor();
    await button(en ? "Close settings" : "关闭设置").click();
    const model = (await call("/api/model-configs")).find(
      (item) => item.protocol === protocol && item.modelId === modelId,
    );
    assert.equal(model.modelId, modelId);

    assert.equal(
      model.url,
      "https://ws-fixture.cn-beijing.maas.aliyuncs.com/api/v1",
    );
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
            prompt: "A red train races across a snowy viaduct at dusk. A bird made of sparks rises from the steam and lights the treetops.",
            parameters: {
              videoMode: "first_frame",
              resolution: "1080P",
              durationSeconds: 4,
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
    async function completed() {
      const deadline = Date.now() + 25000;
      for (;;) {
        const snapshot = await call(path);
        for (const job of snapshot.jobs)
          assert.notEqual(job.status, "failed", JSON.stringify(job.error));
        if (snapshot.results.length === 1) return snapshot;
        assert.ok(Date.now() < deadline, JSON.stringify(snapshot.jobs));
        await new Promise((resolve) => setTimeout(resolve, 150));
      }
    }
    await page.reload();
    await node.click();

    await button(en ? "Generation settings" : "生成参数").click();
    const four = page.getByText("4K", { exact: true });
    await four.click();
    await button("17:9").click();
    await page.getByRole("checkbox", { name: "HDR" }).check();
    await capture("settings");
    await button(en ? "Close settings" : "关闭参数").click();
    await button(en ? "Generate" : "提交生成").click();
    const [job] = (await completed()).jobs;
    assert.ok(job.externalTaskId && job.adopted);
    await page.reload();
    await saved();
    const video = node.locator("video[poster]");
    await video.waitFor();
    await node.hover();
    await page.waitForFunction(
      (element) => element.currentTime > 0.1 && element.videoWidth === 320,
      await video.elementHandle(),
    );
    const snapshot = await call(path);
    assert.equal(snapshot.jobs.length, 1);
    assert.equal(
      snapshot.generationSpecs[0].currentResultId,
      snapshot.results[0].id,
    );
    const params = snapshot.generationSpecs[0].parameters;
    assert.equal(params.dynamicRange, "hdr");
    await capture("result");
    assert.deepEqual(errors, []);
    await page.close();
    console.log(protocol, locale, "passed");
  }
} finally {
  await browser.close();
}
