import { addCanvasNode } from "../canvas_creation.mjs";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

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
  await page.addInitScript(() => {
    if (window === window.top) {
      localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
      const origReadAsDataUrl = FileReader.prototype.readAsDataURL;
      FileReader.prototype.readAsDataURL = function (blob) {
        if (blob && typeof blob.type === "string" && blob.type.startsWith("video/")) {
          window.__motionVideoBase64Called = true;
        }
        return origReadAsDataUrl.call(this, blob);
      };
    }
  });
  page.setDefaultTimeout(20000);
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const headers = { "X-OpenDirector-Request": "1" };

  const health = await (
    await page.request.get(`${base}/api/creation-test-health`, { headers })
  ).json();
  assert.equal(health.isolated, true);

  const projectId = crypto.randomUUID();
  const createResp = await page.request.post(
    `${base}/api/creation/projects/${projectId}/commands`,
    {
      headers,
      data: {
        commandId: crypto.randomUUID(),
        projectId,
        type: "project.create",
        payload: { name: `Motion Studio E2E ${projectId.slice(0, 8)}` },
      },
    },
  );
  assert.ok(createResp.ok(), `project.create failed: ${await createResp.text()}`);

  await page.goto(`${base}/ai-tool/ai-canvas/${projectId}`);
  await page.getByText("已保存到本机", { exact: true }).waitFor();

  await addCanvasNode(page, "动效动画");
  const openBtn = page.getByRole("button", { name: "编辑动效", exact: true }).first();
  await openBtn.waitFor();
  await openBtn.click();

  const overlay = page.locator(".cw-motion-overlay");
  await overlay.waitFor();

  const loadTemplateBtn = overlay.getByRole("button", {
    name: "加载全元素可交互汇报样板",
    exact: true,
  });
  await loadTemplateBtn.waitFor();
  await loadTemplateBtn.click();
  await overlay.locator(".cw-motion-web-iframe").waitFor();

  const durationInput = overlay.locator(".cw-mt-duration-input").first();
  await durationInput.waitFor();
  await durationInput.fill("10");
  await durationInput.blur();
  assert.equal(await durationInput.inputValue(), "10");

  const saveBtn = overlay.getByRole("button", { name: "保存修改", exact: true });
  const isMotionSaveOp = (op) =>
    (op?.type === "editor.save" || op?.type === "editor.create") &&
    op?.payload?.document?.kind === "motion";
  const saveResponsePromise = page.waitForResponse((response) => {
    if (response.request().method() !== "POST") return false;
    if (!response.url().includes(`/api/creation/projects/${projectId}/commands`)) return false;
    try {
      const payload = JSON.parse(response.request().postData() ?? "{}");
      if (isMotionSaveOp(payload)) return true;
      return (
        payload?.type === "creation.batch" &&
        Array.isArray(payload?.payload?.operations) &&
        payload.payload.operations.some(isMotionSaveOp)
      );
    } catch {
      return false;
    }
  });
  await saveBtn.click();
  const saveResponse = await saveResponsePromise;
  const saveReceipt = await saveResponse.json().catch(() => null);
  assert.equal(
    saveResponse.status(),
    200,
    `Motion save command failed: status=${saveResponse.status()} receipt=${JSON.stringify(saveReceipt)}`,
  );
  assert.equal(
    saveReceipt?.status,
    "applied",
    `Motion save command was not applied: receipt=${JSON.stringify(saveReceipt)}`,
  );

  const deadline = Date.now() + 15000;
  let persistedDoc = null;
  let lastSnapshot = null;
  while (Date.now() < deadline) {
    const snapResp = await page.request.get(
      `${base}/api/creation/projects/${projectId}`,
      { headers },
    );
    assert.ok(snapResp.ok());
    const snap = await snapResp.json();
    const doc = (snap.editorDocuments ?? []).find((d) => d.kind === "motion");
    lastSnapshot = {
      docFound: Boolean(doc),
      duration: doc?.data?.duration ?? null,
      hasWeb: Boolean(doc?.data?.web),
      hasWebHtml: Boolean(doc?.data?.web?.html),
    };
    if (doc && Number(doc.data?.duration) === 10 && doc.data?.web?.html) {
      persistedDoc = doc;
      break;
    }
    await new Promise((r) => setTimeout(r, 150));
  }
  assert.ok(
    persistedDoc,
    `Motion document duration=10 was not persisted to project storage (saveStatus=${saveResponse.status()}, receiptStatus=${saveReceipt?.status ?? "none"}, lastSnapshot=${JSON.stringify(lastSnapshot)})`,
  );

  await page.reload();
  await page.getByText("已保存到本机", { exact: true }).waitFor();
  const reopenBtn = page.getByRole("button", { name: "编辑动效", exact: true }).first();
  await reopenBtn.waitFor();
  await reopenBtn.click();
  await overlay.waitFor();
  assert.equal(await overlay.locator(".cw-mt-duration-input").first().inputValue(), "10");

  await overlay.locator('[data-motion-close="true"]').click();
  await overlay.waitFor({ state: "hidden" });

  const sessionHeader = saveResponse.request().headers()["x-opendirector-session"];
  assert.ok(sessionHeader, "Expected active edit session header on save command");
  const seedChatResp = await page.request.post(
    `${base}/api/creation/projects/${projectId}/commands`,
    {
      headers: { ...headers, "X-OpenDirector-Session": sessionHeader },
      data: {
        commandId: crypto.randomUUID(),
        projectId,
        type: "editor.save",
        expectedVersions: [
          { objectType: "editor_document", id: persistedDoc.id, revision: persistedDoc.revision },
        ],
        payload: {
          document: {
            id: persistedDoc.id,
            projectId,
            revision: persistedDoc.revision,
            kind: "motion",
            data: {
              ...persistedDoc.data,
              chatHistory: [
                { id: "hist-1", role: "user", text: "保留原对话测试", status: "complete" },
                {
                  id: "hist-2",
                  role: "assistant",
                  text: "已生成开场动效",
                  status: "complete",
                  tools: [
                    {
                      id: "ws-1",
                      name: "web_search",
                      status: "complete",
                      summary: "3 sources · deepseek_search",
                    },
                    {
                      id: "wf-1",
                      name: "web_fetch",
                      status: "complete",
                      summary: "5789 chars · github",
                    },
                  ],
                },
              ],
            },
          },
        },
      },
    },
  );
  assert.ok(seedChatResp.ok(), `seed chatHistory failed: ${await seedChatResp.text()}`);

  await page.reload();
  await page.getByText("已保存到本机", { exact: true }).waitFor();
  const reopenForNewChatBtn = page.getByRole("button", { name: "编辑动效", exact: true }).first();
  await reopenForNewChatBtn.waitFor();
  await reopenForNewChatBtn.click();
  await overlay.waitFor();
  await overlay.getByText("保留原对话测试", { exact: true }).waitFor();
  await overlay.locator('[data-motion-tool-group="true"] > summary').click();
  assert.equal(
    (await overlay.locator('[data-motion-tool-item="web_search"] .cw-md-tool-label').innerText()).trim(),
    "联网搜索查证",
  );
  assert.equal(
    (await overlay.locator('[data-motion-tool-item="web_search"] .cw-md-tool-summary').innerText()).trim(),
    "3 条来源 · deepseek_search",
  );
  assert.equal(
    (await overlay.locator('[data-motion-tool-item="web_fetch"] .cw-md-tool-label').innerText()).trim(),
    "读取网页内容",
  );
  assert.equal(
    (await overlay.locator('[data-motion-tool-item="web_fetch"] .cw-md-tool-summary').innerText()).trim(),
    "5789 字符 · github",
  );

  const commandsUrlPattern = `**/api/creation/projects/${projectId}/commands`;
  const failCommands = (route) =>
    route.fulfill({
      status: 500,
      contentType: "application/json",
      body: JSON.stringify({ detail: "simulated save failure" }),
    });
  await page.route(commandsUrlPattern, failCommands);
  await overlay.locator('[data-motion-new-chat="true"]').click();
  await overlay.locator(".cw-motion-error").waitFor();
  assert.equal(await overlay.getByText("保留原对话测试", { exact: true }).isVisible(), true);
  await page.unroute(commandsUrlPattern, failCommands);

  await overlay.locator('[data-motion-close="true"]').click();
  await overlay.waitFor({ state: "hidden" });
  await page.reload();
  await page.getByText("已保存到本机", { exact: true }).waitFor();
  const reopenAfterFailBtn = page.getByRole("button", { name: "编辑动效", exact: true }).first();
  await reopenAfterFailBtn.waitFor();
  await reopenAfterFailBtn.click();
  await overlay.waitFor();
  await overlay.getByText("保留原对话测试", { exact: true }).waitFor();
  await overlay.locator('[data-motion-tool-group="true"] > summary').click();
  assert.equal(
    (await overlay.locator('[data-motion-tool-item="web_search"] .cw-md-tool-label').innerText()).trim(),
    "联网搜索查证",
  );
  assert.equal(
    (await overlay.locator('[data-motion-tool-item="web_search"] .cw-md-tool-summary').innerText()).trim(),
    "3 条来源 · deepseek_search",
  );
  assert.equal(
    (await overlay.locator('[data-motion-tool-item="web_fetch"] .cw-md-tool-label').innerText()).trim(),
    "读取网页内容",
  );
  assert.equal(
    (await overlay.locator('[data-motion-tool-item="web_fetch"] .cw-md-tool-summary').innerText()).trim(),
    "5789 字符 · github",
  );

  const clearSavePromise = page.waitForResponse((response) => {
    if (response.request().method() !== "POST") return false;
    if (!response.url().includes(`/api/creation/projects/${projectId}/commands`)) return false;
    try {
      const payload = JSON.parse(response.request().postData() ?? "{}");
      return (
        isMotionSaveOp(payload) ||
        (payload?.type === "creation.batch" &&
          Array.isArray(payload?.payload?.operations) &&
          payload.payload.operations.some(isMotionSaveOp))
      );
    } catch {
      return false;
    }
  });
  await overlay.locator('[data-motion-new-chat="true"]').click();
  const clearSaveResp = await clearSavePromise;
  assert.equal(clearSaveResp.status(), 200);
  await overlay.getByText("保留原对话测试", { exact: true }).waitFor({ state: "hidden" });
  assert.equal(await overlay.locator(".cw-motion-error").count(), 0);

  await overlay.locator('[data-motion-close="true"]').click();
  await overlay.waitFor({ state: "hidden" });

  await page.evaluate(() => localStorage.setItem("opendirector.locale.v1", "en-US"));
  await page.reload();
  const editEnBtn = page.getByRole("button", { name: "Edit motion", exact: true }).first();
  await editEnBtn.waitFor();
  await editEnBtn.click();
  await overlay.waitFor();
  await overlay.getByRole("button", { name: "Apply changes", exact: true }).waitFor();
  await overlay.getByRole("button", { name: "Output video to canvas", exact: true }).waitFor();
  assert.equal((await overlay.locator(".cw-motion-title-text").innerText()).trim(), "Motion 1");
  assert.equal(await overlay.locator(".cw-motion-web-iframe").getAttribute("sandbox"), "allow-scripts");

  await overlay.locator('[data-motion-close="true"]').click();
  await overlay.waitFor({ state: "hidden" });

  const pngBytes = Buffer.from(
    (
      await page.evaluate(() => {
        const c = document.createElement("canvas");
        c.width = 480;
        c.height = 140;
        const g = c.getContext("2d");
        g.fillStyle = "#0093FD";
        g.fillRect(16, 18, 104, 104);
        g.fillStyle = "#FB9A1B";
        g.beginPath();
        g.arc(70, 70, 34, 0, Math.PI * 2);
        g.fill();
        g.fillStyle = "#1A2739";
        g.font = "bold 54px sans-serif";
        g.fillText("OD MARK", 144, 88);
        return c.toDataURL("image/png");
      })
    ).split(",")[1],
    "base64",
  );
  const mp4Bytes = await readFile(
    new URL("../../fixtures/timeline-text/visual-a.mp4", import.meta.url),
  );

  const importTestAsset = async (bytes, name, kind, contentType) => {
    const uploadHandle = crypto.randomUUID();
    const putResp = await page.request.put(
      `${base}/api/creation/projects/${projectId}/uploads/${uploadHandle}`,
      {
        headers: {
          ...headers,
          "X-OpenDirector-Session": sessionHeader,
          "X-Asset-Name": encodeURIComponent(name),
          "X-Asset-Kind": kind,
          "Content-Type": contentType,
        },
        data: bytes,
      },
    );
    assert.ok(putResp.ok(), `upload ${name} failed: ${await putResp.text()}`);
    const impResp = await page.request.post(
      `${base}/api/creation/projects/${projectId}/commands`,
      {
        headers: { ...headers, "X-OpenDirector-Session": sessionHeader },
        data: {
          commandId: crypto.randomUUID(),
          projectId,
          type: "asset.import",
          expectedVersions: [],
          payload: { uploadHandle, name, expectedKind: kind },
        },
      },
    );
    assert.ok(impResp.ok(), `asset.import ${name} failed: ${await impResp.text()}`);
    const snap = await (
      await page.request.get(`${base}/api/creation/projects/${projectId}`, { headers })
    ).json();
    const asset = [...(snap.assets ?? [])].reverse().find((a) => a.kind === kind && a.name === name);
    assert.ok(asset, `imported asset ${name} missing from snapshot`);
    return asset;
  };

  const imgAsset = await importTestAsset(pngBytes, "brand-mark.png", "image", "image/png");
  const vidAsset = await importTestAsset(mp4Bytes, "sample-clip.mp4", "video", "video/mp4");

  const preMediaSnap = await (
    await page.request.get(`${base}/api/creation/projects/${projectId}`, { headers })
  ).json();
  const latestMotionDoc = (preMediaSnap.editorDocuments ?? []).find((d) => d.kind === "motion");
  assert.ok(latestMotionDoc);

  const apiImgPath = `/api/creation/projects/${projectId}/assets/${imgAsset.id}/content`;
  const mediaWebDoc = {
    version: 1,
    baseWidth: 1920,
    baseHeight: 1080,
    theme: {
      background: "#F4F8FD",
      accentColor: "#0093FD",
      textColor: "#1A2739",
    },
    html: [
      '<div data-clip-id="bound-logo-clip" data-track="motion" data-name="Bound Mark" data-start="0" data-end="10" data-enter="none" data-exit="none" style="position:absolute;left:96px;top:130px;width:760px;height:360px;background:#FFFFFF;border:2px solid #D5E3F4;border-radius:24px;display:flex;align-items:center;justify-content:center;padding:24px;box-sizing:border-box;">',
      '  <img id="bound-logo" data-media-index="0" alt="Bound Mark" style="width:100%;height:100%;object-fit:contain;" />',
      "</div>",
      '<div data-clip-id="api-logo-clip" data-track="motion" data-name="API Mark" data-start="0" data-end="10" data-enter="none" data-exit="none" style="position:absolute;left:96px;top:560px;width:760px;height:360px;background:#FFFFFF;border:2px solid #D5E3F4;border-radius:24px;display:flex;align-items:center;justify-content:center;padding:24px;box-sizing:border-box;">',
      `  <img id="api-logo" src="${apiImgPath}" alt="API Mark" style="width:100%;height:100%;object-fit:contain;" />`,
      "</div>",
      '<div data-clip-id="bound-video-clip" data-track="video" data-name="Bound Video" data-start="0" data-end="10" data-enter="none" data-exit="none" style="position:absolute;left:930px;top:130px;width:894px;height:790px;background:#0F172A;border:2px solid #CBD5E1;border-radius:24px;overflow:hidden;">',
      '  <video id="bound-video" data-media-index="0" muted playsinline preload="auto" style="width:100%;height:100%;object-fit:cover;"></video>',
      "</div>",
    ].join("\n"),
    css: "",
    script: "",
    overrides: {},
  };

  const mediaSaveResp = await page.request.post(
    `${base}/api/creation/projects/${projectId}/commands`,
    {
      headers: { ...headers, "X-OpenDirector-Session": sessionHeader },
      data: {
        commandId: crypto.randomUUID(),
        projectId,
        type: "editor.save",
        expectedVersions: [
          {
            objectType: "editor_document",
            id: latestMotionDoc.id,
            revision: latestMotionDoc.revision,
          },
        ],
        payload: {
          document: {
            id: latestMotionDoc.id,
            projectId,
            revision: latestMotionDoc.revision,
            kind: "motion",
            data: {
              ...latestMotionDoc.data,
              duration: 10,
              inputs: [
                {
                  id: crypto.randomUUID(),
                  title: "Brand Mark",
                  asset: {
                    assetId: imgAsset.id,
                    revision: imgAsset.revision,
                    fingerprint: imgAsset.fingerprint,
                    kind: "image",
                  },
                },
                {
                  id: crypto.randomUUID(),
                  title: "Sample Clip",
                  asset: {
                    assetId: vidAsset.id,
                    revision: vidAsset.revision,
                    fingerprint: vidAsset.fingerprint,
                    kind: "video",
                  },
                },
              ],
              web: mediaWebDoc,
              chatHistory: [
                { id: "en-1", role: "user", text: "Verify repo brief", status: "complete" },
                {
                  id: "en-2",
                  role: "assistant",
                  text: "Fetched README and built composition.",
                  status: "complete",
                  tools: [
                    {
                      id: "ws-en",
                      name: "web_search",
                      status: "complete",
                      summary: "3 sources · deepseek_search",
                    },
                    {
                      id: "wf-en",
                      name: "web_fetch",
                      status: "complete",
                      summary: "5789 chars · github",
                    },
                  ],
                },
              ],
            },
          },
        },
      },
    },
  );
  assert.ok(mediaSaveResp.ok(), `mediaSaveResp failed: ${await mediaSaveResp.text()}`);

  const inspectIframeMedia = async (iframeSelector, timeoutMs = 8000) => {
    const iframeLocator = page.locator(iframeSelector).first();
    await iframeLocator.waitFor();
    const stopAt = Date.now() + timeoutMs;
    let lastState = null;
    while (Date.now() < stopAt) {
      const handle = await iframeLocator.elementHandle();
      const frame = handle ? await handle.contentFrame() : null;
      if (frame) {
        lastState = await frame
          .evaluate(() => {
            const bImg = document.getElementById("bound-logo");
            const aImg = document.getElementById("api-logo");
            const bVid = document.getElementById("bound-video");
            return {
              origin: window.origin,
              boundLogo: bImg
                ? {
                    complete: bImg.complete,
                    w: bImg.naturalWidth,
                    h: bImg.naturalHeight,
                    srcPrefix: (bImg.getAttribute("src") || "").slice(0, 24),
                  }
                : null,
              apiLogo: aImg
                ? {
                    complete: aImg.complete,
                    w: aImg.naturalWidth,
                    h: aImg.naturalHeight,
                    srcPrefix: (aImg.getAttribute("src") || "").slice(0, 24),
                  }
                : null,
              boundVideo: bVid
                ? {
                    readyState: bVid.readyState,
                    w: bVid.videoWidth,
                    h: bVid.videoHeight,
                    srcPrefix: (bVid.getAttribute("src") || "").slice(0, 24),
                  }
                : null,
            };
          })
          .catch(() => null);
        if (
          lastState &&
          lastState.boundLogo?.complete &&
          lastState.boundLogo.w === 480 &&
          lastState.apiLogo?.complete &&
          lastState.apiLogo.w === 480 &&
          lastState.boundVideo &&
          lastState.boundVideo.readyState >= 2 &&
          lastState.boundVideo.w > 0
        ) {
          return lastState;
        }
      }
      await new Promise((r) => setTimeout(r, 150));
    }
    return lastState;
  };

  await page.reload();
  await page.getByText("Saved on this device", { exact: true }).waitFor();
  assert.equal(
    await page.locator(".cw-domain-card-preview iframe").first().getAttribute("sandbox"),
    "allow-scripts",
  );
  const cardMediaState = await inspectIframeMedia(
    ".cw-domain-card-preview iframe",
    process.env.MOTION_SANDBOX_SCREENSHOT ? 2500 : 8000,
  );

  const editMediaBtn = page.getByRole("button", { name: "Edit motion", exact: true }).first();
  await editMediaBtn.waitFor();
  await editMediaBtn.click();
  await overlay.waitFor();
  assert.equal(await overlay.locator(".cw-motion-web-iframe").getAttribute("sandbox"), "allow-scripts");
  const stageMediaState = await inspectIframeMedia(
    ".cw-motion-web-iframe",
    process.env.MOTION_SANDBOX_SCREENSHOT ? 2500 : 8000,
  );

  if (process.env.MOTION_SANDBOX_SCREENSHOT) {
    await page.screenshot({ path: process.env.MOTION_SANDBOX_SCREENSHOT });
  }

  assert.equal(cardMediaState?.origin, "null");
  assert.equal(
    cardMediaState?.boundLogo?.w,
    480,
    `Canvas card bound image failed inside sandboxed iframe: ${JSON.stringify(cardMediaState)}`,
  );
  assert.equal(
    cardMediaState?.apiLogo?.w,
    480,
    `Canvas card API image failed inside sandboxed iframe: ${JSON.stringify(cardMediaState)}`,
  );
  assert.ok(
    (cardMediaState?.boundVideo?.w ?? 0) > 0 && (cardMediaState?.boundVideo?.readyState ?? 0) >= 2,
    `Canvas card bound video failed inside sandboxed iframe: ${JSON.stringify(cardMediaState)}`,
  );

  assert.equal(stageMediaState?.origin, "null");
  assert.equal(
    stageMediaState?.boundLogo?.w,
    480,
    `Motion Studio bound image failed inside sandboxed iframe: ${JSON.stringify(stageMediaState)}`,
  );
  assert.equal(
    stageMediaState?.apiLogo?.w,
    480,
    `Motion Studio API image failed inside sandboxed iframe: ${JSON.stringify(stageMediaState)}`,
  );
  assert.ok(
    (stageMediaState?.boundVideo?.w ?? 0) > 0 && (stageMediaState?.boundVideo?.readyState ?? 0) >= 2,
    `Motion Studio bound video failed inside sandboxed iframe: ${JSON.stringify(stageMediaState)}`,
  );
  assert.equal(
    await page.evaluate(() => Boolean(window.__motionVideoBase64Called)),
    false,
  );
  await overlay.locator('[data-motion-tool-group="true"] > summary').click();
  assert.equal(
    (await overlay.locator('[data-motion-tool-item="web_search"] .cw-md-tool-label').innerText()).trim(),
    "Web search",
  );
  assert.equal(
    (await overlay.locator('[data-motion-tool-item="web_search"] .cw-md-tool-summary').innerText()).trim(),
    "3 sources · deepseek_search",
  );
  assert.equal(
    (await overlay.locator('[data-motion-tool-item="web_fetch"] .cw-md-tool-label').innerText()).trim(),
    "Fetch web page",
  );
  assert.equal(
    (await overlay.locator('[data-motion-tool-item="web_fetch"] .cw-md-tool-summary').innerText()).trim(),
    "5789 chars · github",
  );

  assert.deepEqual(errors, []);
  console.log("PASS motion_studio.mjs (create, edit, persist, reload, sandboxed media, zh-CN & en-US)");
} finally {
  await browser.close();
}
