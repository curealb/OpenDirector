import assert from "node:assert/strict";
import { launchBrowser } from "../engine.mjs";

const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5182";
const headers = {
  "X-OpenDirector-Request": "1",
  "Content-Type": "application/json",
};
const browser = await launchBrowser();

async function post(path) {
  const response = await fetch(base + path, { method: "POST", headers });
  assert.ok(response.ok, `${path}: ${response.status}`);
}

async function openH3(page, zh, project) {
  await page.goto(`${base}/ai-tool/ai-canvas/${project}?creation=unified`, {
    waitUntil: "load",
  });
  const settings = page.getByRole("button", { name: zh ? "设置" : "Settings", exact: true }).first();
  try {
    await settings.waitFor({ timeout: 10000 });
  } catch {
    await page.reload({ waitUntil: "load" });
    await settings.waitFor({ timeout: 20000 });
  }
  await settings.click();
  await page.getByRole("button", { name: zh ? "模型接入" : "Model connections", exact: true }).first().click();
  await page.getByRole("tab", { name: zh ? "本地模型" : "Local models", exact: true }).click();
  const includeOther = page.getByRole("checkbox", { name: zh ? "显示其他平台" : "Show other platforms" });
  if (await includeOther.isVisible()) await includeOther.check();
  const card = page.locator(".cw-local-card").filter({ hasText: "MiniMax H3 Lite" });
  await card.waitFor();
  await card.locator(".cw-local-actions .cw-settings-button-primary").first().click();
  const dialog = page.locator(".cw-local-dialog");
  await dialog.locator(".cw-local-space").waitFor();
  return dialog;
}

try {
  for (const locale of ["en-US", "zh-CN"]) {
    const zh = locale === "zh-CN";
    const pendingText = zh ? "正在核验缓存和磁盘空间…" : "Verifying cached weights and disk space…";
    const errorText = zh ? "无法检查磁盘空间，请确认目录可读后重试。" : "Cannot check disk space. Check folder access and try again.";
    const summaryText = zh ? "实际新增下载" : "New download";
    const deficitText = zh ? "还差" : "Short by";
    await post("/api/local-model-test/windows");
    const project = crypto.randomUUID();
    const created = await fetch(`${base}/api/creation/projects/${project}/commands`, {
      method: "POST",
      headers,
      body: JSON.stringify({
        projectId: project,
        commandId: crypto.randomUUID(),
        type: "project.create",
        payload: { name: `H3 space regression ${project.slice(0, 8)}` },
      }),
    });
    assert.ok(created.ok, await created.text());
    const page = await browser.newPage({ viewport: { width: 1280, height: 900 }, locale });
    page.setDefaultTimeout(20000);
    await page.addInitScript(({ locale }) => {
      localStorage.setItem("opendirector.locale.v1", locale);
      localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
    }, { locale });
    let gate = null;
    let failNext = false;
    await page.route("**/api/local-h3/hardware*", async route => {
      if (gate) {
        const current = gate;
        gate = null;
        current.resolveStarted();
        await current.release;
      }
      if (failNext) {
        failNext = false;
        await route.fulfill({
          status: 500,
          contentType: "application/json",
          body: JSON.stringify({ detail: "fixture hardware failure" }),
        });
        return;
      }
      await route.continue();
    });
    const holdNext = () => {
      let resolveStarted;
      let resolveRelease;
      const started = new Promise(resolve => { resolveStarted = resolve; });
      const release = new Promise(resolve => { resolveRelease = resolve; });
      gate = { resolveStarted, release };
      return { started, release: () => resolveRelease() };
    };
    const dialog = await openH3(page, zh, project);
    await dialog.evaluate(element => { element.dataset.mountProbe = "same"; });
    const space = dialog.locator(".cw-local-space");
    await space.getByText(summaryText).first().waitFor();
    await dialog.locator(".cw-local-license input").check();
    const download = dialog.locator(".cw-local-dialog-actions .cw-settings-button-primary");
    await page.waitForFunction(() => {
      const button = document.querySelector(".cw-local-dialog-actions .cw-settings-button-primary");
      return button && !button.disabled;
    });
    const boxes = dialog.locator(".cw-local-ability input[type=checkbox]");
    for (const index of [1, 2, 3]) {
      if (await boxes.nth(index).isChecked()) await boxes.nth(index).uncheck();
      await page.waitForFunction(() => {
        const button = document.querySelector(".cw-local-dialog-actions .cw-settings-button-primary");
        return button && !button.disabled;
      });
    }
    assert.equal(await download.isDisabled(), false);
    assert.equal(await space.getByText(deficitText).count(), 0);

    await post("/api/local-model-test/windows?low=true");
    const delayedLarge = holdNext();
    await boxes.nth(3).check();
    await delayedLarge.started;
    await space.getByText(pendingText).waitFor();
    assert.equal(await download.isDisabled(), true);
    assert.equal(await space.getByText(summaryText).count(), 0);
    delayedLarge.release();
    await space.getByText(deficitText).waitFor();
    assert.equal(await download.isDisabled(), true);

    await post("/api/local-model-test/windows");
    const delayedSmall = holdNext();
    await boxes.nth(3).uncheck();
    await delayedSmall.started;
    await space.getByText(pendingText).waitFor();
    assert.equal(await download.isDisabled(), true);
    assert.equal(await space.getByText(deficitText).count(), 0);
    delayedSmall.release();
    await space.getByText(summaryText).first().waitFor();
    await page.waitForFunction(() => {
      const button = document.querySelector(".cw-local-dialog-actions .cw-settings-button-primary");
      return button && !button.disabled;
    });
    assert.equal(await space.getByText(deficitText).count(), 0);

    failNext = true;
    await boxes.nth(3).check();
    await space.getByText(errorText).waitFor();
    assert.equal(await download.isDisabled(), true);
    assert.equal(await space.getByText(summaryText).count(), 0);
    const recheck = space.getByRole("button", { name: zh ? "重新检查空间" : "Recheck space", exact: true });
    const delayedRecheck = holdNext();
    await recheck.click();
    await delayedRecheck.started;
    await space.getByText(pendingText).waitFor();
    assert.equal(await download.isDisabled(), true);
    delayedRecheck.release();
    await space.getByText(summaryText).first().waitFor();
    await page.waitForFunction(() => {
      const button = document.querySelector(".cw-local-dialog-actions .cw-settings-button-primary");
      return button && !button.disabled;
    });
    assert.equal(await space.getByText(errorText).count(), 0);
    assert.equal(await dialog.getAttribute("data-mount-probe"), "same");
    assert.equal(await page.locator(".cw-local-dialog").count(), 1);
    await page.close();
  }
  console.log("H3 space admission: delayed, failed, rechecked and same-dialog stale-plan transitions passed");
} finally {
  await browser.close();
}
