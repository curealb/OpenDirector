import assert from "node:assert/strict";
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
    assert.equal(await page.locator(".cw-local-card").count(), 4);
    assert.deepEqual(await dialog.boundingBox(), bounds);
    const cards = page.locator(".cw-local-card");
    const first = await cards.first().boundingBox();
    const last = await cards.last().boundingBox();
    assert.equal(first.y, last.y);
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
    assert.equal(await page.locator(".cw-local-card").count(), 5);
    assert.equal(await page.locator(".cw-local-actions button:enabled").count(), 0);
    if (evidence) await page.screenshot({ path: evidence + "/linux-" + locale + ".png" });
    const mac = await fetch(base + "/api/local-model-test/mac", { method: "POST", headers });
    assert.ok(mac.ok);
    await reload.click();
    await includeOther.waitFor();
    assert.equal(await page.locator(".cw-local-card").count(), 4);
    const search = page.getByRole("searchbox");
    const originalWidth = (await cards.first().boundingBox()).width;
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
    await managed.getByText(/moss-tts-nano\.log/).waitFor();
    if (evidence) await page.screenshot({path:evidence+"/deployments-"+locale+".png"});
    await managed.getByRole("button",{name:zh?"停止模型":"Stop model",exact:true}).click();
    await waitState(nano.id,"stopped");
    await tabs.getByRole("button").nth(2).click();
    await page.getByText("ComfyUI · CUDA", {exact:true}).waitFor();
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
    await checkScrolling(page, `${locale} audio list`);
    await categories
      .getByRole("button", { name: zh ? "全部" : "All", exact: true })
      .click();
    if (evidence)
      await page.screenshot({ path: `${evidence}/models-${locale}.png` });
    const card = page
      .locator(".cw-local-card")
      .filter({ hasText: "MOSS-Image-Base" });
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
    if (!zh) {
      await fetch(base + "/api/local-model-test/windows", {method: "POST", headers});
      await page.getByRole("button", { name: "Settings", exact: true }).first().click();
      await page.getByRole("button", { name: "Model connections", exact: true }).first().click();
      await page.getByRole("tab", { name: "Local models", exact: true }).click();
      const video = page.locator(".cw-local-card").filter({hasText: "MiniMax H3 Lite"});
      await video.waitFor();
      assert.equal(await page.locator(".cw-local-card").count(), 1);
      await video.getByRole("button", {name: "Set up model"}).click();
      await page.locator(".cw-local-hardware table tbody tr").first().waitFor();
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
