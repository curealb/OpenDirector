/** Isolated fixture + real files; no real model service. */
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { tmpdir } from "node:os";
import { join } from "node:path";
const { chromium } = await import(
  process.env.PLAYWRIGHT_MODULE ?? "playwright-core"
);
const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
const browser = await chromium.launch({
  headless: true,
  ...(process.env.CHROMIUM_PATH
    ? { executablePath: process.env.CHROMIUM_PATH }
    : {}),
  args: [
    "--no-sandbox",
    "--disable-gpu",
    "--disable-dev-shm-usage",
    "--disable-software-rasterizer",
  ],
});
const page = await browser.newPage({ locale: "zh-CN", viewport: { width: 1500, height: 1000 } });
// Skip the first-run model setup welcome; it covers the canvas.
await page.addInitScript(() => localStorage.setItem("opendirector.modelSetup.v1", "dismissed"));
page.setDefaultTimeout(20000);
const errors = [];
page.on("pageerror", (error) => errors.push(error.message));
async function generationGate(open) {
  const response = await page.request.post(base + "/api/creation-test-gate", {
    headers: { "X-OpenDirector-Request": "1" },
    data: { open },
  });
  assert.equal(response.ok(), true);
}
let gateClosed = false;
try {
  const health = await (
    await page.request.get(base + "/api/creation-test-health", {
      headers: { "X-OpenDirector-Request": "1" },
    })
  ).json();
  assert.equal(health.isolated, true);
  const bootstrap = (url) =>
    url.origin === new URL(base).origin && url.pathname === "/";
  await page.route(bootstrap, (route) =>
    route.fulfill({ contentType: "text/html", body: "<html></html>" }),
  );
  await page.goto(base + "/");
  const fixture = await page.evaluate(async () => {
    const { request } = await import("/src/backend/api.ts");
    const { createDocument, createNode } = await import("/src/features/providers/model.ts");
    const { importWorkspaceDocument } =
      await import("/src/backend/workspace.ts");
    const { creationClient, objectVersion, currentAsset } =
      await import("/src/backend/creationClient.ts");
    const models = await request("/model-configs");
    const config = models.find((model) => model.kind === "image");
    const source = createNode(
      "text",
      { x: 100, y: 180 },
      { title: "版本参考", text: "Reference version one", mediaRole: "asset" },
    );
    const target = createNode(
      "image",
      { x: 570, y: 180 },
      {
        title: "历史图片",
        prompt: "Original image prompt",
        settings: {
          mode: "image",
          model: config.modelId,
          modelConfigId: config.id,
          aspectRatio: "1:1",
          resolution: "1024",
          count: 1,
          prompt: "Original image prompt",
        },
      },
    );
    const saved = await importWorkspaceDocument({
      ...createDocument("History browser"),
      nodes: [source, target],
      edges: [
        { id: crypto.randomUUID(), source: source.id, target: target.id },
      ],
      viewport: { x: 0, y: 0, zoom: 0.85 },
    });
    const client = creationClient(saved.id);
    const initialSpec = client.snapshot.generationSpecs.find(
      (spec) => spec.kind === "image",
    );
    const reference = client.snapshot.references.find((ref) => ref.active);
    await client.command(
      "generationSpec.setPrompt",
      {
        specId: initialSpec.id,
        prompt: "Original image prompt before reference after reference",
        promptContent: [
          { type: "text", text: "Original image prompt before reference " },
          { type: "reference", referenceId: reference.id },
          { type: "text", text: " after reference" },
        ],
      },
      [objectVersion("generation_spec", initialSpec)],
    );
    await client.submit(target.id);
    for (let n = 0; n < 100; n++) {
      await new Promise((resolve) => setTimeout(resolve, 100));
      await client.refresh();
      if (client.snapshot.jobs[0]?.status === "succeeded") break;
    }
    if (client.snapshot.jobs[0]?.status !== "succeeded")
      throw new Error(JSON.stringify(client.snapshot.jobs));
    const snapshot = client.snapshot;
    const previousAssetId = currentAsset(
      snapshot,
      snapshot.canvasItems.find((item) => item.id === target.id),
    ).id;
    const old = currentAsset(
      snapshot,
      snapshot.canvasItems.find((item) => item.id === source.id),
    );
    const written = await client.writeText("new.md", "Reference version two", {
      assetId: old.id,
      revision: old.revision,
      fingerprint: old.fingerprint,
      kind: old.kind,
    });
    const item = client.snapshot.canvasItems.find(
      (item) => item.id === source.id,
    );
    await client.command(
      "canvas.materialize",
      { itemId: source.id, asset: written },
      [objectVersion("canvas_item", item)],
    );
    const spec = client.snapshot.generationSpecs.find(
      (spec) => spec.kind === "image",
    );
    await client.command(
      "generationSpec.setPrompt",
      { specId: spec.id, prompt: "Changed prompt" },
      [objectVersion("generation_spec", spec)],
    );
    await client.submit(target.id);
    for (let n = 0; n < 100; n++) {
      await new Promise((resolve) => setTimeout(resolve, 100));
      await client.refresh();
      if (client.snapshot.jobs.at(-1)?.status === "succeeded") break;
    }
    if (client.snapshot.jobs.at(-1)?.status !== "succeeded")
      throw new Error("Second generation failed");
    const latest = client.snapshot;
    const currentAssetId = currentAsset(
      latest,
      latest.canvasItems.find((item) => item.id === target.id),
    ).id;
    client.close();
    await (await import("/src/backend/projects.ts")).releaseBackendProject();
    return {
      id: saved.id,
      source: source.id,
      target: target.id,
      originalAsset: old.id,
      newAsset: written.assetId,
      previousAssetId,
      currentAssetId,
    };
  });
  await page.unroute(bootstrap);
  const previewResponses = [];
  page.on("response", response => {
    if (response.url().includes(`/assets/${fixture.previousAssetId}/thumbnail`))
      previewResponses.push({ url: response.url(), status: response.status() });
  });
  // Optional fault probes exercise the same wait and diagnostic as the journey.
  const previewProbe = process.env.HISTORY_PREVIEW_PROBE;
  if (previewProbe) {
    assert.ok(["delay", "missing"].includes(previewProbe));
    await page.route(`**/assets/${fixture.previousAssetId}/thumbnail`, async route => {
      if (previewProbe === "missing")
        await route.fulfill({ status: 404, contentType: "application/json",
          body: JSON.stringify({ detail: "History preview probe missing" }) });
      else {
        await new Promise(resolve => setTimeout(resolve, 1000));
        await route.continue();
      }
    });
  }
  await page.goto(`${base}/ai-tool/ai-canvas/${fixture.id}`);
  await page.getByText("已保存到本机", { exact: true }).waitFor();
  const source = page.locator(`.react-flow__node[data-id="${fixture.source}"]`);
  const target = page.locator(`.react-flow__node[data-id="${fixture.target}"]`);
  const renameTarget = async (name) => {
    await target.locator(".cw-node-title").dblclick();
    const title = target.locator(".cw-node-title-input");
    await title.fill(name);
    await title.press("Enter");
    await target.getByText(name, { exact: true }).waitFor();
  };
  await source.getByRole("button", { name: "历史版本，共 2 个" }).waitFor();
  await page.evaluate(async (id) => {
    const client = (
      await import("/src/backend/creationClient.ts")
    ).creationClient(id);
    const { workspaceProjection } = await import("/src/backend/workspace.ts");
    const projection = workspaceProjection(id);
    const batch = client.batch.bind(client),
      view = client.view.bind(client),
      save = projection.save.bind(projection);
    let release;
    const gate = new Promise((resolve) => {
      release = resolve;
    });
    window.historyReadCheck = {
      release,
      viewWrites: 0,
      finished: false,
      restore: () => {
        client.batch = batch;
        client.view = view;
        projection.save = save;
      },
    };
    // Hold the dirty document save that history preparation must await.
    projection.save = async (...args) => {
      await gate;
      try {
        return await save(...args);
      } finally {
        window.historyReadCheck.finished = true;
      }
    };
    client.batch = async (...args) => {
      await gate;
      return batch(...args);
    };
    client.view = async (...args) => {
      if (args[0]) window.historyReadCheck.viewWrites++;
      return view(...args);
    };
  }, fixture.id);
  await renameTarget("历史图片（待保存）");
  await target.getByRole("button", { name: "历史版本，共 2 个" }).click();
  const dialog = page.getByRole("dialog", { name: "节点历史版本" });
  await dialog.waitFor({ timeout: 1500 });
  await dialog.getByText("正在保存当前修改…", { exact: true }).waitFor();
  assert.equal(
    await dialog.getByRole("button", { name: "应用到当前节点" }).isEnabled(),
    false,
  );
  await dialog.getByRole("button", { name: "关闭历史版本" }).click();
  await page.evaluate(() => window.historyReadCheck.release());

  await page.waitForFunction(() => window.historyReadCheck.finished);
  assert.equal(await dialog.count(), 0);
  await target.getByRole("button", { name: "历史版本，共 2 个" }).click();
  await dialog.locator(".cw-version-prompt").first().waitFor();
  assert.equal(await page.evaluate(() => window.historyReadCheck.viewWrites), 0);
  await page.evaluate(() => window.historyReadCheck.restore());

  assert.equal(
    await dialog.getByText("历史提示词", { exact: true }).count(),
    0,
  );
  assert.equal(
    await dialog.getByText("当时的参考素材", { exact: true }).count(),
    0,
  );
  assert.equal(await dialog.locator(".cw-version-entry").count(), 2);
  const versionAssets = await dialog
    .locator(".cw-version-entry")
    .evaluateAll((items) => items.map((item) => item.dataset.versionAssetId));
  const { previousAssetId, currentAssetId } = fixture;
  assert.notEqual(previousAssetId, currentAssetId);
  assert.deepEqual(versionAssets.toSorted(), [previousAssetId, currentAssetId].sort());
  assert.equal(versionAssets[0], currentAssetId);
  assert.equal(
    await dialog
      .locator('[data-current-version="true"]')
      .getAttribute("data-version-asset-id"),
    currentAssetId,
  );
  assert.equal(
    await dialog.getByRole("button", { name: "重新读取" }).count(),
    0,
  );
  assert.equal(await dialog.locator(".cw-version-heading").count(), 0);
  const fixedBounds = await dialog.boundingBox();
  assert.equal(fixedBounds.width, 560);
  assert.equal(fixedBounds.height, 240);

  const versionEntry = (assetId) => dialog.locator(
    `.cw-version-entry[data-version-asset-id="${assetId}"]`,
  );
  const originalVersion = versionEntry(previousAssetId);
  const details = originalVersion.locator(".cw-version-details");
  try {
    await details.locator("img").waitFor({ state: "visible", timeout: 10000 });
    await page.waitForFunction(assetId => {
      const image = document.querySelector(
        `.cw-version-entry[data-version-asset-id="${assetId}"] .cw-version-details img`,
      );
      return image instanceof HTMLImageElement && image.complete &&
        image.naturalWidth > 0 && image.naturalHeight > 0;
    }, previousAssetId, { timeout: 10000 });
  } catch (error) {
    throw new Error(`History preview unavailable: ${JSON.stringify({
      assetId: previousAssetId, responses: previewResponses,
      media: await details.locator(".cw-version-media").allTextContents(),
      images: await details.locator("img").evaluateAll(images => images.map(image => ({
        src: image.currentSrc || image.src, complete: image.complete,
        width: image.naturalWidth, height: image.naturalHeight,
      }))),
    })}`, { cause: error });
  }
  const layout = await details
    .evaluate((element) => {
      const preview = element
        .querySelector(".cw-version-media")
        .getBoundingClientRect();
      const composer = element
        .querySelector(".cw-version-composer")
        .getBoundingClientRect();
      return {
        sideBySide: preview.right <= composer.left,
        aligned: Math.abs(preview.top - composer.top) < 2,
        compact:
          preview.height <= 200 &&
          Math.abs(composer.height - preview.height) < 2,
        proportion: composer.width / preview.width > 2.7,
        fill:
          getComputedStyle(element.querySelector("img")).objectFit === "cover",
      };
    });
  assert.deepEqual(layout, {
    sideBySide: true,
    aligned: true,
    compact: true,
    proportion: true,
    fill: true,
  });
  const originalPrompt = originalVersion.locator(".cw-version-prompt");
  assert.match(await originalPrompt.innerText(), /Original image prompt/);
  const inlineReference = originalPrompt.locator("[data-history-reference]");
  await inlineReference.waitFor();
  await page.waitForFunction((assetId) =>
    document
      .querySelector(`.cw-version-entry[data-version-asset-id="${assetId}"] .cw-version-prompt [data-history-reference]`)
      ?.getAttribute("title")
      ?.includes("Reference version one"),
    previousAssetId,
  );
  assert.equal(await inlineReference.getAttribute("data-asset-id"), fixture.originalAsset);
  const inlineOrder = await originalPrompt.evaluate((element) =>
    Array.from(element.childNodes).map((node) => node.textContent),
  );
  assert.deepEqual(inlineOrder, [
    "Original image prompt before reference ",
    "版本参考",
    " after reference",
  ]);
  assert.equal(await originalVersion.locator(".cw-version-slot-references").count(), 0);
  const originalOptions = await originalVersion.locator(".cw-history-version-options").innerText();
  assert.match(originalOptions, /1 张/);
  assert.match(originalOptions, /自由创作/);
  await details.locator("img").waitFor();
  await page.screenshot({ path: join(tmpdir(), "opendirector-node-version-history.png") });
  assert.ok(
    await dialog.evaluate(
      (element) => element.scrollWidth <= element.clientWidth + 1,
    ),
  );
  await page.evaluate(() =>
    document.documentElement.setAttribute("data-theme", "light"),
  );
  await page.screenshot({
    path: join(tmpdir(), "opendirector-node-version-history-light.png"),
    animations: "disabled",
  });
  await page.evaluate(() =>
    document.documentElement.setAttribute("data-theme", "dark"),
  );
  await generationGate(false);
  gateClosed = true;
  const blockedJobId = await page.evaluate(async ({ id, target }) => {
    const client = (await import("/src/backend/creationClient.ts")).creationClient(id);
    const receipt = await client.submit(target);
    return receipt.jobIds[0];
  }, fixture);
  // The job was started after the modal loaded, so Apply first sees a stale basis.
  await originalVersion.click();
  await dialog.getByRole("button", { name: "应用到当前节点", exact: true }).click();
  await dialog.getByRole("button", { name: "停止阻塞任务", exact: true }).waitFor();
  assert.equal(await dialog.getByRole("button", { name: "应用到当前节点" }).isEnabled(), false);
  await dialog.getByRole("button", { name: "关闭历史版本" }).click();
  await page.getByRole("button", { name: "EN", exact: true }).click();
  await target.getByRole("button", { name: /version history/i }).click();
  const english = page.getByRole("dialog", { name: "Node version history" });
  await english.getByRole("button", { name: "Stop blocking jobs", exact: true }).waitFor();
  assert.match(await english.getByRole("alert").innerText(), /Existing results will be kept/);
  await english.getByRole("button", { name: "Close version history" }).click();
  await page.getByRole("button", { name: "中文", exact: true }).click();
  await target.getByRole("button", { name: "历史版本，共 2 个" }).click();
  await dialog.getByRole("button", { name: "停止阻塞任务", exact: true }).click();
  await originalVersion.click();
  const applyVersion = dialog.getByRole("button", { name: "应用到当前节点", exact: true });
  await page.waitForFunction(() => {
    const button = document.querySelector(".cw-version-apply");
    return button && !button.disabled;
  });
  await generationGate(true);
  gateClosed = false;
  const before = await page.evaluate(
    async (id) =>
      (await import("/src/backend/creationClient.ts")).creationClient(id)
        .snapshot,
    fixture.id,
  );
  const stoppedJob = before.jobs.find((job) => job.id === blockedJobId);
  assert.equal(stoppedJob?.status, "cancelled");
  assert.equal(stoppedJob?.cancelRequested, true);
  assert.deepEqual(before.jobs.filter((job) => job.status === "succeeded").map(job => job.asset.assetId), [previousAssetId, currentAssetId]);
  await applyVersion.click();
  await dialog.waitFor({ state: "hidden" });
  await page
    .getByText(
      "历史版本已应用。部分参考与历史版本不同，已使用来源节点当前内容。",
      { exact: true },
    )
    .waitFor();
  const after = await page.evaluate(async (id) => {
    const client = (
      await import("/src/backend/creationClient.ts")
    ).creationClient(id);
    await client.refresh();
    return client.snapshot;
  }, fixture.id);
  assert.deepEqual(
    after.canvasItems.find((item) => item.id === fixture.source),
    before.canvasItems.find((item) => item.id === fixture.source),
  );
  assert.deepEqual(after.jobs, before.jobs);
  assert.deepEqual(after.results, before.results);
  const pin = after.references.find((ref) => ref.active);
  assert.equal(pin.binding, "follow_current");
  assert.equal(pin.source.id, fixture.source);
  assert.match(
    after.generationSpecs.find((spec) => spec.kind === "image").prompt,
    /Original image prompt/,
  );
  const projection = await page.evaluate(
    async (id) =>
      (await import("/src/backend/api.ts")).request(
        `/creation/projects/${id}/canvas`,
      ),
    fixture.id,
  );
  assert.equal(
    projection.edges.find((edge) => edge.referenceId === pin.id).state,
    "pending",
  );

  await target.getByRole("button", { name: "历史版本，共 2 个" }).click();
  await dialog.getByRole("radio").first().waitFor();
  assert.deepEqual(
    await dialog
      .locator(".cw-version-entry")
      .evaluateAll((items) => items.map((item) => item.dataset.versionAssetId)),
    [previousAssetId, currentAssetId],
  );
  assert.equal(
    await dialog
      .locator('[data-current-version="true"]')
      .getAttribute("data-version-asset-id"),
    previousAssetId,
  );
  await dialog.getByRole("button", { name: "关闭历史版本" }).click();
  await target.click();
  const composerReference = page.locator(".cw-composer-dock [data-reference]");
  await composerReference.waitFor();
  assert.equal(await page.locator(".cw-frozen-reference-strip").count(), 0);
  assert.equal(
    await composerReference.locator(".cw-chat-reference-label").innerText(),
    "版本参考",
  );
  assert.equal(
    await composerReference.evaluate(
      (element) => getComputedStyle(element).borderTopStyle,
    ),
    "solid",
  );
  // Material history has no invented generation prompt; restore old text via UI.
  await source.getByRole("button", { name: "历史版本，共 2 个" }).click();
  await versionEntry(fixture.originalAsset).click();
  await dialog.getByText("Reference version one", { exact: true }).waitFor();
  assert.equal(
    await dialog.getByText("历史提示词", { exact: true }).count(),
    0,
  );
  await dialog.getByRole("button", { name: "应用到当前节点", exact: true }).click();
  await dialog.waitFor({ state: "hidden" });
  await page.reload();
  await source.getByRole("button", { name: "历史版本，共 2 个" }).waitFor();
  const reopened = await page.evaluate(
    async (id) =>
      (await import("/src/backend/api.ts")).request(
        `/creation/projects/${id}/canvas`,
      ),
    fixture.id,
  );
  assert.equal(
    reopened.edges.find((edge) => edge.referenceId === pin.id).state,
    "used",
  );
  assert.equal(
    reopened.snapshot.canvasItems.find((item) => item.id === fixture.source)
      .binding.objectRef.assetId,
    fixture.originalAsset,
  );
  assert.deepEqual(reopened.snapshot.jobs, before.jobs);
  await target.click();
  await composerReference.waitFor();
  assert.equal(
    await composerReference.evaluate(
      (element) => getComputedStyle(element).borderTopStyle,
    ),
    "solid",
  );
  // A fixed image chip uses its original asset preview and the logical node title.
  const imagePin = await page.evaluate(
    async ({ projectId, targetId }) => {
      const { creationClient, objectVersion } =
        await import("/src/backend/creationClient.ts");
      const client = creationClient(projectId);
      const old = client.snapshot.jobs[0].asset;
      const current = client.snapshot.jobs[1].asset;
      const id = crypto.randomUUID();
      await client.command("canvas.show", {
        item: {
          id,
          projectId,
          kind: "image",
          title: "图片上游",
          position: { x: 100, y: 480 },
          width: 180,
          height: 180,
          binding: { role: "material", objectRef: current },
        },
      });
      const item = client.snapshot.canvasItems.find((item) => item.id === id);
      const spec = client.snapshot.generationSpecs.find(
        (spec) => spec.kind === "image",
      );
      const refId = crypto.randomUUID();
      await client.command(
        "reference.add",
        {
          reference: {
            id: refId,
            projectId,
            targetSpecId: spec.id,
            binding: "pinned",
            source: old,
            sourceVersion: objectVersion("canvas_item", item),
            role: "reference",
            order: 1,
          },
        },
        [objectVersion("generation_spec", spec)],
      );
      const updated = client.snapshot.generationSpecs.find(
        (value) => value.id === spec.id,
      );
      await client.command(
        "generationSpec.setPrompt",
        {
          specId: spec.id,
          prompt: "Before image after image",
          promptContent: [
            { type: "text", text: "Before image " },
            { type: "reference", referenceId: refId },
            { type: "text", text: " after image" },
          ],
        },
        [objectVersion("generation_spec", updated)],
      );
      return {
        id,
        assetId: old.assetId,
        refId,
        url: await client.mediaUrl(old.assetId),
      };
    },
    { projectId: fixture.id, targetId: fixture.target },
  );
  await target.click();
  const imageChip = page
    .locator(`.cw-composer-dock [data-reference]`)
    .filter({ hasText: "图片上游" });
  await imageChip.locator("img").waitFor();
  assert.equal(
    await imageChip.locator("img").getAttribute("src"),
    imagePin.url,
  );
  assert.equal(
    await imageChip.evaluate(
      (element) => getComputedStyle(element).borderTopStyle,
    ),
    "solid",
  );
  assert.equal(
    await imageChip.evaluate(
      (element) => JSON.parse(element.dataset.reference).assetId,
    ),
    imagePin.assetId,
  );
  assert.equal(await page.locator(".cw-frozen-reference-strip").count(), 0);
  await page.screenshot({
    path: join(tmpdir(), "opendirector-applied-history-reference.png"),
  });
  // Applying a generated image version replaces its old reference with live source content.
  const currentImage = await page.evaluate(
    async ({ projectId, targetId, sourceId }) => {
      const { creationClient, currentAsset } =
        await import("/src/backend/creationClient.ts");
      const client = creationClient(projectId);
      await client.submit(targetId);
      for (let index = 0; index < 100; index++) {
        await new Promise((resolve) => setTimeout(resolve, 100));
        await client.refresh();
        if (client.snapshot.jobs.at(-1)?.status === "succeeded") break;
      }
      if (client.snapshot.jobs.at(-1)?.status !== "succeeded")
        throw new Error("Image reference generation failed");
      const source = client.snapshot.canvasItems.find(
        (item) => item.id === sourceId,
      );
      const asset = currentAsset(client.snapshot, source);
      return {
        url: await client.mediaUrl(asset.id),
        jobs: client.snapshot.jobs,
      };
    },
    { projectId: fixture.id, targetId: fixture.target, sourceId: imagePin.id },
  );
  await target.getByRole("button", { name: "历史版本，共 3 个" }).click();
  await versionEntry(currentImage.jobs.at(-1).asset.assetId).click();
  await dialog.getByRole("button", { name: "应用到当前节点", exact: true }).click();
  await dialog.waitFor({ state: "hidden" });
  await page
    .getByText(
      "历史版本已应用。部分参考与历史版本不同，已使用来源节点当前内容。",
      { exact: true },
    )
    .last()
    .waitFor();
  await target.click();
  await imageChip.locator("img").waitFor();
  await page.waitForFunction(
    ({ url }) =>
      Array.from(
        document.querySelectorAll(".cw-composer-dock [data-reference] img"),
      ).some((img) => img.src === url),
    currentImage,
  );
  assert.equal(
    await imageChip.locator("img").getAttribute("src"),
    currentImage.url,
  );
  assert.equal(
    await imageChip.evaluate(
      (element) => getComputedStyle(element).borderTopStyle,
    ),
    "solid",
  );
  const followed = await page.evaluate(
    async ({ projectId, referenceId }) => {
      const client = (
        await import("/src/backend/creationClient.ts")
      ).creationClient(projectId);
      return {
        reference: client.snapshot.references.find(
          (ref) => ref.id === referenceId,
        ),
        jobs: client.snapshot.jobs,
      };
    },
    { projectId: fixture.id, referenceId: imagePin.refId },
  );
  assert.equal(followed.reference.binding, "follow_current");
  assert.equal(followed.reference.source.id, imagePin.id);
  assert.deepEqual(followed.jobs, currentImage.jobs);
  await page.locator(".cw-composer-dismiss").click();
  // Verify the same history UI with real MP4/WAV files, not synthetic URLs.
  for (const kind of ["video", "audio"]) {
    const args =
      kind === "video"
        ? [
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=96x64:r=10",
            "-t",
            "0.3",
            "-c:v",
            "libx264",
            "-threads",
            "1",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "frag_keyframe+empty_moov",
            "-f",
            "mp4",
            "pipe:1",
          ]
        : [
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=8000",
            "-t",
            "0.3",
            "-threads",
            "1",
            "-c:a",
            "pcm_s16le",
            "-f",
            "wav",
            "pipe:1",
          ];
    const bytes = [...execFileSync("ffmpeg", args)];
    const itemId = await page.evaluate(
      async ({ projectId, kind, bytes }) => {
        const client = (
          await import("/src/backend/creationClient.ts")
        ).creationClient(projectId);
        const suffix = kind === "video" ? "mp4" : "wav";
        const asset = await client.importBlob(
          new Blob([Uint8Array.from(bytes)], { type: `${kind}/${suffix}` }),
          `history.${suffix}`,
          kind,
        );
        const id = crypto.randomUUID();
        await client.command("canvas.show", {
          item: {
            id,
            projectId,
            kind,
            title: `History ${kind}`,
            position: { x: kind === "video" ? 100 : 550, y: 600 },
            width: 352,
            height: 198,
            binding: { role: "material", objectRef: asset },
          },
        });
        return id;
      },
      { projectId: fixture.id, kind, bytes },
    );
    const mediaNode = page.locator(`.react-flow__node[data-id="${itemId}"]`);
    await mediaNode.waitFor();
    await page.waitForTimeout(400);
    assert.equal(await mediaNode.locator(".cw-node-version-button").count(), 0);
    await page.evaluate(
      async ({ projectId, itemId, kind, bytes }) => {
        const { creationClient, objectVersion } =
          await import("/src/backend/creationClient.ts");
        const client = creationClient(projectId);
        const suffix = kind === "video" ? "mp4" : "wav";
        const asset = await client.importBlob(
          new Blob([Uint8Array.from(bytes)], { type: `${kind}/${suffix}` }),
          `replacement.${suffix}`,
          kind,
        );
        const item = client.snapshot.canvasItems.find(
          (item) => item.id === itemId,
        );
        await client.command("canvas.materialize", { itemId, asset }, [
          objectVersion("canvas_item", item),
        ]);
      },
      { projectId: fixture.id, itemId, kind, bytes },
    );
    const versionTimes = {
      "history.mp4": "2026-01-05T08:30:10Z",
      "replacement.mp4": "2026-01-05T08:30:20Z",
    };
    if (kind === "video") {
      await page.route(`**/items/${itemId}/versions`, async (route) => {
        const response = await route.fetch();
        const listing = await response.json();
        listing.versions.reverse();
        for (const version of listing.versions)
          version.createdAt = versionTimes[version.asset.name];
        await route.fulfill({ response, json: listing });
      });
    }
    await mediaNode.getByRole("button", { name: "历史版本，共 2 个" }).click();
    const footerBox = await dialog.locator("footer").boundingBox();
    const applyBox = await dialog.locator(".cw-version-apply").boundingBox();
    assert.ok(footerBox && applyBox, `${kind} history footer and Apply are visible`);
    const applyRightGap = footerBox.x + footerBox.width - (applyBox.x + applyBox.width);
    assert.ok(
      applyRightGap >= 0 && applyRightGap <= 14,
      `${kind} history: Apply sits at the footer's right edge (gap ${applyRightGap}px)`,
    );
    if (kind === "video") {
      const cards = dialog.getByRole("radio");
      await dialog.locator(".cw-video-version-preview img").first().waitFor();
      assert.equal(await cards.count(), 2);
      const [first, second] = await Promise.all([
        cards.first().boundingBox(), cards.last().boundingBox(),
      ]);
      assert.equal(first.y, second.y);
      assert.ok(second.x > first.x);
      assert.equal(await cards.first().getAttribute("aria-checked"), "true");
      assert.equal(await dialog.locator("video").count(), 0);
      assert.equal(await dialog.locator("time").count(), 0);
      assert.equal(await dialog.locator(".cw-version-prompt").count(), 0);
      await dialog.getByRole("button", { name: "显示提示词与生成参数" }).click();
      await dialog.locator(".cw-version-material-note").waitFor();
      await dialog.getByRole("button", { name: "隐藏提示词与生成参数" }).click();
      const exportButton = dialog.getByRole("button", { name: "导出到画布", exact: true });
      const downloadButton = dialog.getByRole("button", { name: "下载", exact: true });
      await cards.first().hover();
      await downloadButton.waitFor();
      assert.equal(await exportButton.count(), 0);
      await cards.last().hover();
      await exportButton.waitFor();
      await page.waitForFunction(() => {
        const video = document.querySelector(".cw-video-version-preview video");
        return video && !video.paused && video.currentTime > 0;
      });
      assert.equal(await dialog.locator("time").getAttribute("datetime"), versionTimes["history.mp4"]);
      const controls = dialog.getByRole("group", { name: "视频播放控制" });
      await controls.getByRole("button", { name: "暂停" }).click();
      await controls.getByRole("button", { name: "播放" }).waitFor();
      await controls.getByRole("button", { name: "播放" }).click();
      const download = page.waitForEvent("download");
      await downloadButton.click();
      assert.equal((await download).suggestedFilename(), "history.mp4");
      await cards.last().click();
      await dialog
        .locator(".cw-video-version-preview video")
        .first()
        .dispatchEvent("dblclick");
      await page.waitForTimeout(600);
      assert.equal(await dialog.isVisible(), true);
      await dialog.locator("header").hover();
      assert.equal(await downloadButton.count(), 0);
      assert.equal(await dialog.locator("time").count(), 0);
      await dialog.locator("video").waitFor({ state: "detached" });
      await page.screenshot({ path: join(tmpdir(), "opendirector-video-history-grid.png") });

      await page.setViewportSize({ width: 900, height: 280 });
      const list = dialog.locator(".cw-video-version-grid");
      await page.waitForFunction(() => {
        const list = document.querySelector(".cw-video-version-grid");
        return list && list.scrollHeight > list.clientHeight;
      });
      const footerY = (await dialog.locator("footer").boundingBox()).y;
      await list.evaluate((element) => { element.scrollTop = element.scrollHeight; });
      assert.ok(await list.evaluate((element) => element.scrollTop > 0));
      assert.equal((await dialog.locator("footer").boundingBox()).y, footerY);
      await page.setViewportSize({ width: 1500, height: 1000 });
    }
    await dialog.locator(kind === "video" ? ".cw-video-version-preview img" : kind).first().waitFor();
    if (kind === "audio") {
      await page.waitForFunction(
        () => document.querySelector(".cw-version-dialog audio")?.readyState >= 1,
      );
      await dialog.locator("audio").first().dblclick();
      await page.waitForTimeout(600);
      assert.equal(await dialog.isVisible(), true);
    }
    await dialog
      .getByRole("button", { name: "应用到当前节点", exact: true })
      .click();
    await dialog.waitFor({ state: "hidden" });
    if (kind === "video") {
      await page.getByRole("button", { name: "EN", exact: true }).click();
      await mediaNode.getByRole("button", { name: /version history/i }).click();
      const english = page.getByRole("dialog", { name: "Node version history" });
      await english.getByText("Current version", { exact: true }).waitFor();
      assert.equal(await english.getByRole("radio").last().getAttribute("aria-checked"), "true");
      assert.equal(await english.locator(".cw-version-entry").last().getAttribute("data-current-version"), "true");
      await english.getByRole("button", { name: "Show prompt and settings" }).click();
      await english.locator(".cw-version-material-note").waitFor();
      await english.getByRole("button", { name: "Close version history" }).click();
      await page.getByRole("button", { name: "中文", exact: true }).click();
      await page.unroute(`**/items/${itemId}/versions`);
    }
    if (kind === "audio") {
      await page.evaluate(
        async ({ projectId, itemId, bytes }) => {
          const { creationClient, objectVersion } =
            await import("/src/backend/creationClient.ts");
          const client = creationClient(projectId);
          for (let index = 0; index < 7; index++) {
            const asset = await client.importBlob(
              new Blob([Uint8Array.from(bytes)], { type: "audio/wav" }),
              `version-${index}.wav`,
              "audio",
            );
            const item = client.snapshot.canvasItems.find(
              (item) => item.id === itemId,
            );
            await client.command("canvas.materialize", { itemId, asset }, [
              objectVersion("canvas_item", item),
            ]);
          }
        },
        { projectId: fixture.id, itemId, bytes },
      );
      await mediaNode
        .getByRole("button", { name: "历史版本，共 9 个" })
        .click();
      await dialog.locator(".cw-version-entry").last().waitFor();
      const manyBounds = await dialog.boundingBox();
      assert.equal(manyBounds.width, fixedBounds.width);
      assert.equal(manyBounds.height, fixedBounds.height);
      const list = dialog.locator(".cw-version-list");
      const footerY = (await dialog.locator("footer").boundingBox()).y;
      assert.equal(
        await list.evaluate((el) => el.scrollHeight > el.clientHeight),
        true,
      );
      await list.evaluate((el) => {
        el.scrollTop = el.scrollHeight;
      });
      assert.ok(await list.evaluate((el) => el.scrollTop > 0));
      assert.equal((await dialog.locator("footer").boundingBox()).y, footerY);
      await dialog.getByRole("radio").last().click();
      assert.equal((await dialog.boundingBox()).height, fixedBounds.height);
      await page.screenshot({
        path: join(tmpdir(), "opendirector-fixed-history-scroll.png"),
      });
      await dialog.getByRole("button", { name: "关闭历史版本" }).click();
    }
  }
  // A failed draft flush keeps the visible dialog blocked; reopening can retry.
  await page.evaluate(async (id) => {
    const { workspaceProjection } = await import("/src/backend/workspace.ts");
    const projection = workspaceProjection(id);
    const save = projection.save.bind(projection);
    window.restoreHistoryBatch = () => {
      projection.save = save;
    };
    // The dialog must surface a failure while saving a real edit.
    projection.save = async () => {
      throw new Error("模拟草稿保存失败");
    };
  }, fixture.id);
  await renameTarget("历史图片（重试保存）");
  await target.getByRole("button", { name: "历史版本，共 3 个" }).click();
  await dialog
    .getByRole("alert")
    .filter({ hasText: "模拟草稿保存失败" })
    .waitFor();
  assert.equal(
    await dialog.getByRole("button", { name: "应用到当前节点" }).isEnabled(),
    false,
  );
  assert.equal(await dialog.locator(".cw-version-entry").count(), 3);
  await dialog.getByRole("button", { name: "关闭历史版本" }).click();
  await page.evaluate(() => window.restoreHistoryBatch());
  await target.getByRole("button", { name: "历史版本，共 3 个" }).click();
  await dialog.getByRole("radio").first().waitFor();
  await dialog.getByRole("button", { name: "关闭历史版本" }).click();
  assert.deepEqual(errors, []);
  console.log(
    JSON.stringify({
      passed: true,
      projectId: fixture.id,
      checks: [
        "instant dialog during draft flush; no view writes; safe dismissal and save failure",
        "single version button hidden; count includes current",
        "current version first; history and reapplication verified by asset ID",
        "fixed non-video history; multiple versions scroll with stationary footer",
        "video comparison grid, lazy posters, hover playback, collapsed bilingual details and scroll",
        "compact 1:2.8 layout and cover preview",
        "inline references preserve body position and historical asset",
        "frozen prompt and reference preview",
        "apply generated version",
        "stop running generation from bilingual history dialog before applying",
        "no duplicate preview; source title and frozen image thumbnail",
        "all inline references solid; apply follows current source and warns on differences",
        "unchanged source and jobs",
        "pending edge",
        "manual text restore",
        "reload",
        "used edge",
        "real MP4/WAV history preview and apply",
      ],
    }),
  );
} finally {
  try {
    if (gateClosed) await generationGate(true);
  } finally {
    await browser.close();
  }
}
