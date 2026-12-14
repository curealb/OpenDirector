/** Real UI and application, with a controllable HTTP capability service and fixture generation. */
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { once } from "node:events";
import { dirname, extname, basename, join } from "node:path";
import { launchBrowser } from "../engine.mjs";

const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
const api = process.env.CREATION_API_URL ?? "http://127.0.0.1:8019";
const headers = {
  "X-OpenDirector-Request": "1",
  "Content-Type": "application/json",
};
async function call(path, body, method = body ? "POST" : "GET") {
  const requestHeaders = { ...headers };
  if (body?.type === "project.create")
    delete requestHeaders["X-OpenDirector-Session"];
  const response = await fetch(api + path, {
    method,
    headers: requestHeaders,
    ...(body ? { body: JSON.stringify(body) } : {}),
  });
  assert.ok(
    response.ok,
    `${response.status}: ${await response.clone().text()}`,
  );
  return response.status === 204 ? null : response.json();
}
async function until(check) {
  const deadline = performance.now() + 20000;
  while (performance.now() < deadline) {
    const value = await check();
    if (value) return value;
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
  throw Error("Expected persisted capability workflow state was not observed");
}
assert.equal((await call("/api/creation-test-health")).isolated, true);
let mode = "unsupported",
  delay = 0,
  queries = 0;
const queryEvents = [];
const served = `capability-image-${crypto.randomUUID().slice(0, 8)}`;
function document() {
  const unsupported = ["unsupported", "stale", "future"].includes(mode);
  const route = {
    transport: "http",
    method: "POST",
    path: "/v1/images/generations",
    exposure: "enabled",
  };
  const operations = Object.fromEntries(
    [
      "chat",
      "image_generation",
      "image_edit",
      "video_generation",
      "speech",
      "audio_generation",
    ].map((id) => [
      id,
      { support: "unknown", exposure: "unknown", profiles: [] },
    ]),
  );
  operations.image_generation = {
    support: unsupported ? "unsupported" : "supported",
    exposure: "enabled",
    profiles: [
      {
        id: "text_to_image",
        support: unsupported ? "unsupported" : "supported",
        required_inputs: ["text"],
        outputs: ["image"],
        routes: [route],
      },
    ],
    execution: {
      state: ["paused", "old_pause"].includes(mode) ? "paused" : "unpaused",
      scope: "deployment",
      observed_at: new Date(
        Date.now() - (mode === "old_pause" ? 21000 : 0),
      ).toISOString(),
    },
  };
  const editRoute = {
    ...route,
    path: "/v1/images/edits",
    request: {
      inputs: {
        image: {
          support: "supported",
          min_count: 1,
          ...(mode === "partial" ? {} : { max_count: 3 }),
        },
        mask_image: { support: "supported", max_count: 1 },
      },
      parameters: {
        width: { support: "supported", minimum: 64, maximum: 2048, step: 16 },
      },
    },
  };
  operations.image_edit = {
    support: unsupported ? "unsupported" : "supported",
    exposure: "enabled",
    profiles: [
      {
        id: "image_to_image",
        support: unsupported ? "unsupported" : "supported",
        required_inputs: ["text", "image"],
        outputs: ["image"],
        routes: [editRoute],
      },
    ],
    execution: operations.image_generation.execution,
  };
  return {
    object: "omni.capabilities",
    schema_version: 1,
    observed_at: new Date(
      Date.now() +
        (mode === "stale" ? -21 * 86400000 : mode === "future" ? 10000 : 0),
    ).toISOString(),
    models: [{ id: served, stage_ids: ["7"], operations }],
    stages: [{ id: "7", type: "diffusion", depends_on: [] }],
    routes: [route, editRoute],
  };
}
const service = createServer((request, response) => {
  if (request.url !== "/v1/omni/capabilities") {
    response.writeHead(404).end();
    return;
  }
  queries += 1;
  const queryEvent = { mode, received: Date.now() };
  queryEvents.push(queryEvent);
  if (mode === "connection") {
    request.socket.destroy();
    return;
  }
  const body = document(),
    status =
      mode === "legacy"
        ? 404
        : mode === "authentication"
          ? 401
          : mode === "failure"
            ? 503
            : 200;
  setTimeout(() => {
    queryEvent.responded = Date.now();
    response.writeHead(status, { "Content-Type": "application/json" });
    response.end(JSON.stringify(body));
  }, delay);
});
service.listen(0, "127.0.0.1");
await once(service, "listening");
const serviceUrl = `http://127.0.0.1:${service.address().port}/v1`;
const browser = await launchBrowser();
const page = await browser.newPage({
  locale: "en-US",
  viewport: { width: 1500, height: 1000 },
});
await page.addInitScript(() => {
  localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
  localStorage.setItem("opendirector.locale.v1", "en-US");
});
page.setDefaultTimeout(15000);
const errors = [];
const openConflicts = [];
const sessionRenewals = new Set();
const renewalFailures = [];
const screenshots = [];
page.on("pageerror", (error) => errors.push(error.message));
page.on("response", async (response) => {
  if (response.url().endsWith("/open-canvas") && response.status() === 409)
    openConflicts.push(await response.text().catch(() => "unavailable"));
});
page.on("request", (request) => {
  if (
    request.method() === "PUT" &&
    new URL(request.url()).pathname.startsWith("/api/creation/sessions/")
  )
    sessionRenewals.add(request);
  const session = request.headers()["x-opendirector-session"];
  if (session) headers["X-OpenDirector-Session"] = session;
});
page.on("requestfinished", async (request) => {
  if (!sessionRenewals.has(request)) return;
  const response = await request.response();
  if (response?.status() !== 200) renewalFailures.push(response?.status());
  sessionRenewals.delete(request);
});
page.on("requestfailed", (request) => {
  if (sessionRenewals.has(request)) renewalFailures.push(request.failure());
  sessionRenewals.delete(request);
});
async function reloadAfterRenewal() {
  // Advancing the capability clock can also start a session heartbeat. Finish
  // that request before reloading.
  await until(() => sessionRenewals.size === 0);
  assert.deepEqual(
    renewalFailures,
    [],
    "session renewals complete before reload",
  );
  await page.reload();
}
let saved, releaseLate;
try {
  const projectId = crypto.randomUUID();
  const projectPath = `/api/creation/projects/${projectId}`;
  const command = (type, payload, extra = {}) =>
    call(`${projectPath}/commands`, {
      commandId: crypto.randomUUID(),
      projectId,
      type,
      payload,
      ...extra,
    });
  await command("project.create", {
    name: `Capability checks ${projectId.slice(0, 8)}`,
  });
  await page.goto(`${base}/ai-tool/ai-canvas/${projectId}?creation=unified`);
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  await page
    .getByRole("button", { name: "Model connections", exact: true })
    .click();
  await page
    .locator(".cw-model-setup-row")
    .filter({ hasText: "Image model" })
    .getByRole("button")
    .click();
  await page.getByRole("button", { name: "Add service", exact: true }).click();
  assert.equal(
    await page
      .getByLabel("Service URL (Base URL)", { exact: true })
      .getAttribute("placeholder"),
    "Enter your service's API base URL",
  );
  assert.doesNotMatch(
    await page.locator(".cw-model-editor").innerText(),
    /SSH|127\.0\.0\.1:8200/,
  );
  await page
    .getByLabel("Service URL (Base URL)", { exact: true })
    .fill(serviceUrl);
  await page.getByLabel("No key required", { exact: true }).uncheck();
  await page.getByLabel("API Key", { exact: true }).fill("synthetic-original-key");
  await page.getByRole("button", { name: "Add manually", exact: true }).click();
  assert.equal(
    await page
      .getByLabel("Model ID (the service's served-model-name)", { exact: true })
      .getAttribute("placeholder"),
    "Enter the model ID from your service",
  );
  await page
    .getByLabel("Model ID (the service's served-model-name)", { exact: true })
    .fill(served);
  await page
    .locator(".cw-model-manual")
    .getByRole("button", { name: "Add", exact: true })
    .click();
  const row = page.locator(".cw-model-option").first();
  const toggle = row.locator(".cw-model-row-toggle");
  await toggle.waitFor();
  assert.equal(
    await toggle.getAttribute("aria-expanded"),
    "false",
    "capability details stay folded by default",
  );
  assert.equal(
    await row.locator(".cw-model-option-details").count(),
    0,
    "a folded row renders no details",
  );
  await toggle.click();
  await row.locator(".cw-model-option-details").waitFor();
  const test = row.locator(".cw-model-row-test");
  await test.waitFor();
  assert.equal(
    (await test.textContent())?.trim(),
    "Test",
    "a model that was never checked offers the check action",
  );
  const draft = page.locator(".cw-model-editor .cw-model-availability");
  await draft.waitFor();
  async function resultClip() {
    return draft.evaluate((card) => {
      const box = (element) => {
        if (!element) return null;
        const rect = element.getBoundingClientRect();
        return {
          right: rect.right,
          scrollWidth: element.scrollWidth,
          clientWidth: element.clientWidth,
        };
      };
      const row = card.closest(".cw-model-option").getBoundingClientRect();
      return {
        rowRight: row.right,
        cardRight: card.getBoundingClientRect().right,
        parts: {
          title: box(card.querySelector(".cw-model-availability-title")),
          message: box(
            card.querySelector(".cw-model-availability-heading > p"),
          ),
          checked: box(card.querySelector(":scope > small")),
        },
      };
    });
  }
  async function assertResultFits(label) {
    const clip = await resultClip();
    for (const [part, box] of Object.entries(clip.parts)) {
      if (!box) continue;
      assert.ok(
        box.right <= clip.rowRight + 1 && box.right <= clip.cardRight + 1,
        `${label}: ${part} stays inside the row: ${JSON.stringify(clip)}`,
      );
      assert.ok(
        box.scrollWidth <= box.clientWidth + 1,
        `${label}: ${part} is not clipped: ${JSON.stringify(clip)}`,
      );
    }
  }
  const checkRow = () => page.locator(".cw-model-row-test").first().click();
  async function captureOption(suffix) {
    if (!process.env.CREATION_SCREENSHOT) return;
    const target = process.env.CREATION_SCREENSHOT;
    const option = page
      .locator(".cw-model-option")
      .filter({ has: page.locator(".cw-model-availability") });
    await option.scrollIntoViewIfNeeded();
    const path = join(
      dirname(target),
      `${basename(target, extname(target))}-${suffix}${extname(target)}`,
    );
    await option.screenshot({ path });
    screenshots.push(path);
  }
  async function captureFoldedRow(state) {
    if (!process.env.CREATION_SCREENSHOT) return;
    const target = process.env.CREATION_SCREENSHOT;
    await toggle.click();
    const path = join(
      dirname(target),
      `${basename(target, extname(target))}-row-${state}${extname(target)}`,
    );
    await row.screenshot({ path });
    screenshots.push(path);
    await toggle.click();
  }
  async function captureSelector(suffix) {
    if (!process.env.CREATION_SCREENSHOT) return;
    const target = process.env.CREATION_SCREENSHOT;
    const path = join(
      dirname(target),
      `${basename(target, extname(target))}-${suffix}${extname(target)}`,
    );
    await page
      .locator(".cw-composer-popover .cw-provider-popover")
      .screenshot({ path });
    screenshots.push(path);
  }
  assert.equal(
    await row.locator(".cw-model-row-test").count(),
    1,
    "the row keeps exactly one check action",
  );
  assert.equal(
    await row.locator(".cw-model-availability .cw-settings-button").count(),
    0,
    "the capability card does not repeat the check action",
  );
  async function presentInBothLanguages(state, expected) {
    for (const locale of ["en-US", "zh-CN"]) {
      await page.evaluate((next) => {
        localStorage.setItem("opendirector.locale.v1", next);
        window.dispatchEvent(
          new StorageEvent("storage", {
            key: "opendirector.locale.v1",
            newValue: next,
          }),
        );
      }, locale);
      await until(
        async () =>
          (await page.locator("html").getAttribute("lang")) === locale,
      );
      if (expected) {
        await draft.getByText(expected[locale], { exact: true }).waitFor();
        assert.equal(
          await draft.getByText(expected[locale], { exact: true }).count(),
          1,
          `${state}: shared reason appears once in ${locale}`,
        );
      }
      if (locale === "en-US")
        assert.doesNotMatch(await draft.innerText(), /[\u3400-\u9fff]/);
      else assert.doesNotMatch(await draft.innerText(), /\b(?:AM|PM)\b/);
      assert.equal(
        await page
          .getByLabel(
            locale === "en-US"
              ? "Service URL (Base URL)"
              : "服务地址（Base URL）",
            { exact: true },
          )
          .inputValue(),
        serviceUrl,
      );
      await assertResultFits(`${state}: ${locale}`);
      if (process.env.CREATION_SCREENSHOT) {
        const target = process.env.CREATION_SCREENSHOT;
        const path = join(
          dirname(target),
          `${basename(target, extname(target))}-${state}-${locale}.png`,
        );
        const option = page
          .locator(".cw-model-option")
          .filter({ has: page.locator(".cw-model-availability") });
        await option.scrollIntoViewIfNeeded();
        const bounds = await option.evaluate((element) => {
          const card = element
            .querySelector(".cw-model-availability")
            .getBoundingClientRect();
          const label = element.querySelector("label").getBoundingClientRect();
          const row = element.getBoundingClientRect();
          const scroller = element
            .closest(".cw-model-editor-scroll")
            .getBoundingClientRect();
          const footer = element
            .closest("form")
            .querySelector("footer")
            .getBoundingClientRect();
          return {
            cardTop: card.top,
            cardBottom: card.bottom,
            rowTop: row.top,
            rowBottom: row.bottom,
            labelBottom: label.bottom,
            labelWidth: label.width,
            cardWidth: card.width,
            rowWidth: row.width,
            visibleTop: scroller.top,
            visibleBottom: Math.min(scroller.bottom, footer.top),
          };
        });
        assert.ok(
          bounds.cardTop >= bounds.rowTop - 1 &&
            bounds.cardBottom <= bounds.rowBottom + 1,
          `${state}: the check result stays on the model row`,
        );
        assert.ok(
          bounds.cardWidth <= bounds.rowWidth,
          `${state}: details stay inside the model row`,
        );
        assert.ok(
          Math.round(bounds.labelWidth) >= Math.round(bounds.rowWidth) - 200,
          `${state}: model identity keeps the row width: ${JSON.stringify(bounds)}`,
        );
        assert.ok(
          bounds.cardTop >= bounds.visibleTop - 1 &&
            bounds.cardBottom <= bounds.visibleBottom + 1,
          `${state}: the capability card is fully visible above the footer: ${JSON.stringify(bounds)}`,
        );
        await option.screenshot({ path });
        screenshots.push(path);
      }
    }
    await page.evaluate(() => {
      localStorage.setItem("opendirector.locale.v1", "en-US");
      window.dispatchEvent(
        new StorageEvent("storage", {
          key: "opendirector.locale.v1",
          newValue: "en-US",
        }),
      );
    });
    await until(
      async () => (await page.locator("html").getAttribute("lang")) === "en-US",
    );
  }
  assert.equal(
    await draft.getByText("Not checked", { exact: true }).count(),
    0,
    "a compact row does not spend a line on the unchecked placeholder",
  );
  const previousQueries = queries;
  await presentInBothLanguages("unchecked", null);
  assert.equal(
    await page.locator(".cw-model-row-test").count(),
    1,
    "the compact row keeps exactly one check action without a placeholder line",
  );
  assert.match(
    (await page.locator(".cw-model-row-test").first().textContent())?.trim() ?? "",
    /^(测试|Test)$/,
    "the row action names the check without a placeholder line",
  );
  await page
    .getByLabel("Service URL (Base URL)", { exact: true })
    .fill(serviceUrl + "/");
  await page.waitForTimeout(150);
  assert.equal(
    queries,
    previousQueries,
    "editing a form must not query the model server",
  );
  await page
    .getByLabel("Service URL (Base URL)", { exact: true })
    .fill(serviceUrl);
  delay = 350;
  const lateDraft = page.waitForResponse((response) =>
    response.url().endsWith("/model-configs/availability/check"),
  );
  await checkRow();
  await page
    .getByLabel("Service URL (Base URL)", { exact: true })
    .fill(serviceUrl + "/changed");
  await lateDraft;
  await page.waitForTimeout(50);
  assert.equal(
    await draft.getByText("Not supported").count(),
    0,
    "an old draft response must not describe the edited connection",
  );
  await page
    .getByLabel("Service URL (Base URL)", { exact: true })
    .fill(serviceUrl);
  delay = 0;
  await checkRow();
  await draft.getByText("Not supported").first().waitFor();
  assert.equal(
    await page.locator(".cw-model-row-test").first().getAttribute("data-outcome"),
    "unsupported",
    "the folded row reports an unsupported outcome without opening the card",
  );
  assert.match(
    (await page.locator(".cw-model-row-test").first().textContent())?.trim() ?? "",
    /^✕(?:\d+(?:\.\d+)?ms|\d+(?:\.\d+)?s)$/,
  );
  await captureFoldedRow("unsupported");
  assert.equal(
    (await call("/api/model-configs")).some((item) => item.modelId === served),
    false,
    "a draft check must not save a model",
  );
  assert.equal(
    await draft.getByText("Not supported", { exact: true }).count(),
    1,
  );

  // The real form keeps draft values while presenting each state and switching language.
  await presentInBothLanguages("unsupported", {
    "en-US": "Not supported",
    "zh-CN": "不支持",
  });
  const draftUrl = page.getByLabel("Service URL (Base URL)", { exact: true });
  async function checkDraft(nextMode) {
    mode = nextMode;
    await checkRow();
    await until(
      async () => !(await page.locator(".cw-model-row-test").first().isDisabled()),
    );
    assert.equal(await draftUrl.inputValue(), serviceUrl);
    assert.equal(
      (await call("/api/model-configs")).some(
        (item) => item.modelId === served,
      ),
      false,
    );
  }
  await checkDraft("supported");
  assert.equal(
    await page.locator(".cw-model-row-test").first().getAttribute("data-outcome"),
    "passed",
    "the folded row reports a passing outcome",
  );
  assert.match(
    (await page.locator(".cw-model-row-test").first().textContent())?.trim() ?? "",
    /^✓(?:\d+(?:\.\d+)?ms|\d+(?:\.\d+)?s)$/,
    "the folded row shows the check duration",
  );
  const passedRow = page.locator(".cw-model-row-test").first();
  const passedVisible = (await passedRow.textContent())?.trim() ?? "";
  const passedAccessible = (await passedRow.getAttribute("aria-label")) ?? "";
  assert.equal(
    passedAccessible,
    `Passed · ${passedVisible.replace(/^✓/, "")} — Test · ${served}`,
    "the check action's accessible name carries the outcome, duration, action, and model",
  );
  await captureFoldedRow("passed");
  assert.equal(
    await draft.getByRole("status").count(),
    0,
    "normal state has no aggregate summary",
  );
  for (const label of [
    "Text to image",
    "Single-image editing",
    "Multi-image editing",
  ])
    assert.equal(
      await draft.getByText(label, { exact: true }).count(),
      1,
      `${label} appears once, with its state beside it`,
    );
  assert.equal(
    await draft.locator(".cw-availability-chip[data-availability=available]").count(),
    3,
    "every supported capability is marked on its chip",
  );
  await draft.getByText("Input requirements", { exact: true }).click();
  await presentInBothLanguages("normal", null);
  assert.equal(
    await draft.getByText("Count 1–3", { exact: true }).count(),
    1,
    "the same service image limit appears once",
  );
  assert.equal(
    await draft.getByText("Region input", { exact: true }).count(),
    1,
  );
  assert.equal(
    await draft.getByText("Service declaration", { exact: true }).count(),
    1,
    "the common input-constraint source appears once",
  );
  await page.evaluate(() => {
    localStorage.setItem("opendirector.locale.v1", "zh-CN");
    window.dispatchEvent(
      new StorageEvent("storage", {
        key: "opendirector.locale.v1",
        newValue: "zh-CN",
      }),
    );
  });
  await draft.locator(".cw-availability-op", { hasText: "多图编辑" }).waitFor();
  assert.equal(await draft.getByText("选区输入", { exact: true }).count(), 1);
  assert.equal(await draft.getByText("1–3 张", { exact: true }).count(), 1);
  assert.equal(await draft.getByText("服务声明", { exact: true }).count(), 1);
  assert.equal(
    await page.getByLabel("服务地址（Base URL）", { exact: true }).inputValue(),
    serviceUrl,
  );
  await page.evaluate(() => {
    localStorage.setItem("opendirector.locale.v1", "en-US");
    window.dispatchEvent(
      new StorageEvent("storage", {
        key: "opendirector.locale.v1",
        newValue: "en-US",
      }),
    );
  });
  await draft.locator(".cw-availability-op", { hasText: "Multi-image editing" }).waitFor();
  await checkDraft("partial");
  assert.equal(await draft.getByRole("status").count(), 0);
  assert.equal(
    await draft.getByText("Image count not confirmed", { exact: true }).count(),
    1,
  );

  const draftCheckUrl = "**/api/model-configs/availability/check";
  await checkDraft("old_pause");
  assert.equal(
    await draft.getByText("Service paused", { exact: true }).count(),
    0,
  );
  assert.equal(
    await draft.locator(".cw-availability-chip[data-availability=available]").count(),
    3,
  );
  await checkDraft("partial");
  await presentInBothLanguages("partial", {
    "en-US": "Image count not confirmed",
    "zh-CN": "多图数量待确认",
  });
  await page.route(
    draftCheckUrl,
    async (route) => {
      await new Promise((resolve) => setTimeout(resolve, 300));
      await route.fulfill({
        status: 503,
        contentType: "application/json",
        body: JSON.stringify({ detail: "Fixture check failed" }),
      });
    },
    { times: 1 },
  );
  await checkRow();
  await until(
    async () =>
      (await page.locator(".cw-model-row-test").first().getAttribute("data-outcome")) ===
      "failed",
  );
  const failureRow =
    (await page.locator(".cw-model-row-test").first().textContent())?.trim() ?? "";
  const failedMs = /^Check failed · (?:(\d+)ms|(\d+(?:\.\d+)?)s)$/.exec(failureRow);
  assert.ok(failedMs, "a failed check reports a duration");
  assert.ok(
    Number(failedMs[1] ?? Number(failedMs[2]) * 1000) >= 250,
    `a failed check times the failed attempt, not the last success: ${failureRow}`,
  );
  await page.unroute(draftCheckUrl);
  // Error observations last two seconds. Hold browser time so both screenshots
  // inspect the same response, without issuing another check on a locale change.
  await page.clock.install();
  async function pauseCapabilityClock() {
    // pauseAt advances a running clock. Leave room for command transport, then
    // align the paused wall clock with the HTTP fixture before its next reply.
    await page.clock.pauseAt(new Date(Date.now() + 60_000));
    await page.clock.setSystemTime(new Date());
  }
  await pauseCapabilityClock();
  for (const [state, expected] of [
    [
      "stale",
      {
        "en-US": "Service declaration expired. Refresh to check again.",
        "zh-CN": "服务声明已过期，请刷新",
      },
    ],
    [
      "future",
      {
        "en-US": "Service observation time is invalid. Check the clocks.",
        "zh-CN": "服务观测时间异常，请检查时钟",
      },
    ],
    [
      "legacy",
      {
        "en-US": "No capability declaration from this service",
        "zh-CN": "服务未提供能力声明",
      },
    ],
    [
      "connection",
      {
        "en-US": "Cannot connect. Check the service URL.",
        "zh-CN": "无法连接服务，请检查地址",
      },
    ],
    [
      "authentication",
      {
        "en-US": "Authentication failed. Check the API key.",
        "zh-CN": "认证失败，请检查密钥",
      },
    ],
    ["failure", { "en-US": "Check failed", "zh-CN": "检查失败" }],
  ]) {
    await checkDraft(state);
    await presentInBothLanguages(state, expected);
    assert.equal(
      await draft
        .getByText("Image count not confirmed", { exact: true })
        .count(),
      0,
      `${state}: no secondary multi-image reason`,
    );
    assert.equal(
      await draft.getByText("Not checked", { exact: true }).count(),
      0,
    );
    assert.equal(
      await draft.locator(".cw-availability-chip[data-availability=unknown]").count(),
      3,
    );
  }
  await checkDraft("legacy");
  for (const locale of ["en-US", "zh-CN"]) {
    await page.evaluate((next) => {
      localStorage.setItem("opendirector.locale.v1", next);
      window.dispatchEvent(
        new StorageEvent("storage", {
          key: "opendirector.locale.v1",
          newValue: next,
        }),
      );
    }, locale);
    await until(
      async () => (await page.locator("html").getAttribute("lang")) === locale,
    );
    assert.equal(
      await draft
        .getByText(
          locale === "zh-CN"
            ? "服务未提供能力声明"
            : "No capability declaration from this service",
          { exact: true },
        )
        .count(),
      1,
      `the card shows the failed query before the window closes in ${locale}`,
    );
    await captureOption(`before-window-${locale}`);
  }
  await page.evaluate(() => {
    localStorage.setItem("opendirector.locale.v1", "en-US");
    window.dispatchEvent(
      new StorageEvent("storage", {
        key: "opendirector.locale.v1",
        newValue: "en-US",
      }),
    );
  });
  await until(
    async () => (await page.locator("html").getAttribute("lang")) === "en-US",
  );
  await page.clock.fastForward(2600);
  for (const locale of ["en-US", "zh-CN"]) {
    await page.evaluate((next) => {
      localStorage.setItem("opendirector.locale.v1", next);
      window.dispatchEvent(
        new StorageEvent("storage", {
          key: "opendirector.locale.v1",
          newValue: next,
        }),
      );
    }, locale);
    await until(
      async () => (await page.locator("html").getAttribute("lang")) === locale,
    );
    assert.equal(
      await page
        .locator(".cw-model-row-test")
        .first()
        .getAttribute("data-outcome"),
      "unknown",
      "a service without a declaration keeps reporting the query result past the retry window",
    );
    assert.match(
      (await page.locator(".cw-model-row-test").first().textContent())?.trim() ??
        "",
      locale === "zh-CN"
        ? /^未提供声明 · /
        : /^No capability · /,
      "the folded row states the query result instead of a generic pending label",
    );
    assert.equal(
      await draft
        .getByText(
          locale === "zh-CN"
            ? "服务未提供能力声明"
            : "No capability declaration from this service",
          { exact: true },
        )
        .count(),
      1,
      "the card keeps the failure reason when the query window expires",
    );
    await assertResultFits(`past-window: ${locale}`);
    await captureOption(`past-window-${locale}`);
  }
  await page.evaluate(() => {
    localStorage.setItem("opendirector.locale.v1", "en-US");
    window.dispatchEvent(
      new StorageEvent("storage", {
        key: "opendirector.locale.v1",
        newValue: "en-US",
      }),
    );
  });
  await until(
    async () => (await page.locator("html").getAttribute("lang")) === "en-US",
  );
  await page.route(
    draftCheckUrl,
    (route) =>
      route.fulfill({
        status: 503,
        contentType: "application/json",
        body: JSON.stringify({ detail: "Fixture check failed" }),
      }),
    { times: 1 },
  );
  await checkDraft("supported");
  assert.equal(await draft.getByRole("alert").count(), 1);
  assert.equal(
    await draft.getByText("Not checked", { exact: true }).count(),
    0,
    "a failed check does not also say unchecked",
  );
  await page.unroute(draftCheckUrl);
  await page.clock.resume();
  await page.clock.setSystemTime(new Date());
  delay = 400;
  mode = "paused";
  // Freeze before the response: advancing to pauseAt after receiving it would
  // expire the very observation whose two language presentations we inspect.
  await pauseCapabilityClock();
  await checkRow();
  assert.equal(
    await page
      .locator(".cw-model-row-test")
      .first()
      .getByText("Checking…", { exact: true })
      .count(),
    1,
    "checking appears only on the row action",
  );
  assert.equal(
    await page.locator(".cw-model-row-test").first().getAttribute("aria-label"),
    "Checking…",
    "the busy accessible name follows the check state",
  );
  assert.equal(
    await page.locator(".cw-model-row-test").first().getAttribute("title"),
    "Checking…",
  );
  assert.equal(await draft.getByRole("status").count(), 0);
  await draft.getByText("Service paused", { exact: true }).waitFor();
  delay = 0;
  assert.equal(
    await draft.getByText("Service paused", { exact: true }).count(),
    1,
  );
  // Clock control lets each language capture the same unexpired observation.
  await presentInBothLanguages("paused", {
    "en-US": "Service paused",
    "zh-CN": "服务已暂停",
  });
  await page.clock.fastForward(5100);
  await until(
    async () =>
      (await draft.getByText("Service paused", { exact: true }).count()) === 0,
  );
  assert.equal(
    await draft.getByText("Service paused", { exact: true }).count(),
    0,
  );
  assert.equal(
    await draft.locator(".cw-availability-chip[data-availability=available]").count(),
    3,
    "pause expiry restores the retained declaration",
  );
  await page.clock.fastForward(25100);
  await draft.locator(".cw-availability-chip[data-stale]").first().waitFor();
  assert.equal(await draft.locator(".cw-availability-chip[data-stale]").count(), 3);
  await presentInBothLanguages("expired", {
    "en-US": "Results expired. Refresh to check again.",
    "zh-CN": "检查结果已过期，请刷新",
  });
  for (const [locale, expected] of [
    ["en-US", "Expired"],
    ["zh-CN", "已过期"],
  ]) {
    await page.evaluate((next) => {
      localStorage.setItem("opendirector.locale.v1", next);
      window.dispatchEvent(
        new StorageEvent("storage", {
          key: "opendirector.locale.v1",
          newValue: next,
        }),
      );
    }, locale);
    await until(
      async () => (await page.locator("html").getAttribute("lang")) === locale,
    );
    assert.equal(
      await page.locator(".cw-model-row-test").first().getAttribute("data-outcome"),
      "expired",
    );
    assert.equal(
      (await page.locator(".cw-model-row-test").first().textContent())?.trim(),
      expected,
      `an expired row stays readable in ${locale}`,
    );
  }
  await page.evaluate(() => {
    localStorage.setItem("opendirector.locale.v1", "en-US");
    window.dispatchEvent(
      new StorageEvent("storage", {
        key: "opendirector.locale.v1",
        newValue: "en-US",
      }),
    );
  });
  await until(
    async () => (await page.locator("html").getAttribute("lang")) === "en-US",
  );
  assert.equal(await draftUrl.inputValue(), serviceUrl);
  await page.clock.resume();
  await page.clock.setSystemTime(new Date());
  await checkDraft("unsupported");
  assert.equal(
    await page
      .getByLabel("Automatically check service capabilities", { exact: true })
      .isChecked(),
    true,
  );
  await page.getByRole("button", { name: "Save service", exact: true }).click();
  await page
    .getByRole("button", { name: "Add service", exact: true })
    .waitFor();
  saved = (await call("/api/model-configs")).find(
    (item) => item.modelId === served,
  );
  assert.ok(saved);
  const serviceCard = page
    .locator(".cw-model-service")
    .filter({ hasText: served });
  await serviceCard.locator("summary").first().click();
  await serviceCard.getByText("Not supported").first().waitFor();

  // Create a real generation object and prove API rejection has no job/provider side effect.
  const specId = crypto.randomUUID(),
    itemId = crypto.randomUUID();
  const created = await command("canvas.createGeneration", {
    spec: {
      id: specId,
      projectId,
      kind: "image",
      purpose: "generation",
      prompt: "Preserve this prompt",
      modelConfigId: saved.id,
      parameters: {},
    },
    item: {
      id: itemId,
      projectId,
      kind: "image",
      title: "Capability example",
      position: { x: 300, y: 200 },
      binding: { role: "generation", objectRef: { id: specId } },
    },
    references: [],
  });
  assert.equal(created.status, "applied");
  let snapshot = await call(projectPath);
  const spec = snapshot.generationSpecs.find((item) => item.id === specId);
  const callsBefore = (await call("/api/creation-test-health")).calls.length;
  const denied = await command(
    "generation.submit",
    { specId, expectedSpecRevision: spec.revision, originItemId: itemId },
    {
      expectedVersions: [
        { objectType: "generation_spec", id: specId, revision: spec.revision },
        {
          objectType: "canvas_item",
          id: itemId,
          revision: snapshot.canvasItems.find((item) => item.id === itemId)
            .revision,
        },
      ],
    },
  );
  assert.equal(denied.status, "rejected");
  assert.equal((await call(projectPath)).jobs.length, 0);
  assert.equal(
    (await call("/api/creation-test-health")).calls.length,
    callsBefore,
  );

  const refreshUrl = "**/api/model-configs/availability";
  await page.route(
    refreshUrl,
    (route) =>
      route.fulfill({
        status: 503,
        contentType: "application/json",
        body: JSON.stringify({ detail: "Fixture service unavailable" }),
      }),
    { times: 1 },
  );
  await serviceCard
    .getByRole("button", { name: /^(Check|Refresh|Retry)$/, exact: true })
    .click();
  await serviceCard.getByRole("alert").waitFor();
  await page.unroute(refreshUrl);
  mode = "supported";
  await serviceCard
    .getByRole("button", { name: /^(Check|Refresh|Retry)$/, exact: true })
    .click();
  await serviceCard.getByText("Supported").first().waitFor();
  // A credential-only change in another client changes the opaque identity,
  // while every public connection field stays the same. Refresh must reread
  // the catalogue, then show the new observation without reloading the page.
  const previousIdentity = (await call("/api/model-configs")).find(
    (item) => item.id === saved.id,
  ).availability.identity;
  await call(`/api/model-configs/${saved.id}`, {
    kind: saved.kind,
    url: saved.url,
    modelId: saved.modelId,
    connectionType: saved.connectionType,
    protocol: saved.protocol,
    authMode: saved.authMode,
    apiKey: "synthetic-capability-key",
  }, "PATCH");
  const changedIdentity = (await call("/api/model-configs")).find(
    (item) => item.id === saved.id,
  ).availability.identity;
  assert.notEqual(previousIdentity, changedIdentity);
  mode = "unsupported";
  await serviceCard
    .getByRole("button", { name: /^(Check|Refresh|Retry)$/, exact: true })
    .click();
  await serviceCard.getByText("Not supported").first().waitFor();
  assert.equal((await call(projectPath)).generationSpecs[0].prompt, "Preserve this prompt");

  // If the catalogue reread fails, discard the previous denial and retain
  // the saved model. Another explicit check can reconcile the identity.
  await call(`/api/model-configs/${saved.id}`, {
    kind: saved.kind, url: saved.url, modelId: saved.modelId,
    connectionType: saved.connectionType, protocol: saved.protocol,
    authMode: saved.authMode, apiKey: "synthetic-second-key",
  }, "PATCH");
  await page.route("**/api/model-configs", (route) => route.fulfill({
    status: 503, contentType: "application/json",
    body: JSON.stringify({ detail: "Fixture catalogue unavailable" }),
  }), { times: 1 });
  mode = "supported";
  await serviceCard.getByRole("button", { name: /^(Check|Refresh|Retry)$/, exact: true }).click();
  await page.getByLabel("Model connections", { exact: true })
    .getByText("Fixture catalogue unavailable", { exact: true }).waitFor();
  await page.unroute("**/api/model-configs");
  await page.getByRole("button", { name: "Close settings", exact: true }).click();
  await page.locator(`.react-flow__node[data-id="${itemId}"]`).click();
  assert.equal(await page.locator(".cw-generation-composer button.cw-run-button").isEnabled(), true);
  assert.match(await page.locator(".cw-generation-composer").innerText(), /Preserve this prompt/);
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  await page.getByRole("button", { name: "Model connections", exact: true }).click();
  const reloadModels = page.getByRole("button", { name: "Reload", exact: true });
  // Opening the composer may already have refreshed its selected model.
  if (await reloadModels.isVisible()) await reloadModels.click();
  await page.locator(".cw-model-setup-row").filter({ hasText: "Image model" }).getByRole("button").click();
  await serviceCard.locator("summary").first().click();
  await serviceCard.getByText("Supported", { exact: true }).first().waitFor();
  mode = "unsupported";
  await serviceCard.getByRole("button", { name: "Refresh", exact: true }).click();
  await serviceCard.getByText("Not supported", { exact: true }).first().waitFor();

  // Hold an old response after the server has completed it. Saving another
  // credential must install its new catalogue and ignore this late refusal.
  let capturedLate, oldBrowserRequest;
  const lateCaptured = new Promise((resolve) => { capturedLate = resolve; });
  const lateGate = new Promise((resolve) => { releaseLate = resolve; });
  await page.route(refreshUrl, async (route) => {
    oldBrowserRequest = route.request();
    const response = await route.fetch();
    capturedLate();
    await lateGate;
    await route.fulfill({ response });
  }, { times: 1 });
  await serviceCard
    .getByRole("button", { name: /^(Check|Refresh|Retry)$/, exact: true })
    .click();
  await lateCaptured;
  const lateResponse = page.waitForResponse((response) =>
    response.request() === oldBrowserRequest);
  await serviceCard.getByRole("button", { name: "Manage", exact: true }).click();
  await page.getByLabel("API Key", { exact: true }).fill("synthetic-third-key");
  mode = "supported";
  await page.getByRole("button", { name: "Save service", exact: true }).click();
  await serviceCard.locator("summary").first().click();
  await serviceCard.getByText("Supported", { exact: true }).first().waitFor();
  releaseLate();
  await lateResponse;
  await page.unroute(refreshUrl);
  await page.waitForTimeout(100);
  assert.equal(await serviceCard.getByText("Not supported", { exact: true }).count(), 0);
  assert.equal(
    await serviceCard.locator(".cw-availability-chip[data-availability=available]").count(),
    3,
  );

  // A remote negative declaration already 21 days old must not block this
  // saved selection or the actual generation performed below.
  mode = "stale";
  const stale = await call("/api/model-configs/availability", {
    configIds: [saved.id],
    manual: true,
  });
  assert.equal(
    stale.models.find((item) => item.configId === saved.id).reasonCode,
    "stale_declaration",
  );
  await page
    .getByRole("button", { name: "Close settings", exact: true })
    .click();
  await reloadAfterRenewal();
  const node = page.locator(`.react-flow__node[data-id="${itemId}"]`);
  await node.click();
  const composer = page.locator(".cw-generation-composer");
  await composer.waitFor();
  assert.match(await composer.innerText(), /Preserve this prompt/);
  const generate = composer.locator("button.cw-run-button");
  await generate.waitFor();
  assert.equal(await generate.isEnabled(), true);
  await generate.click();
  snapshot = await until(async () => {
    const value = await call(projectPath);
    return value.jobs.some((job) => job.status === "succeeded") &&
      value.assets.length > 0 &&
      value.results.length > 0
      ? value
      : null;
  });
  assert.equal(snapshot.jobs.length, 1);
  assert.equal(snapshot.jobs[0].inputSnapshot.model.modelId, served);
  assert.ok(snapshot.assets.length > 0);
  assert.deepEqual(
    [snapshot.assets[0].metadata.width, snapshot.assets[0].metadata.height],
    [320, 240],
  );
  assert.equal(snapshot.jobs[0].technicalCheck.status, "passed");
  const decoded = await page.evaluate(async (path) => {
    const response = await fetch(path, {
      headers: { "X-OpenDirector-Request": "1" },
    });
    if (!response.ok) throw Error(`Media download failed: ${response.status}`);
    const bitmap = await createImageBitmap(await response.blob());
    const size = [bitmap.width, bitmap.height];
    bitmap.close();
    return size;
  }, `${projectPath}/assets/${snapshot.assets[0].id}/content`);
  assert.deepEqual(decoded, [320, 240]);
  assert.equal(
    (await call("/api/creation-test-health")).calls.length,
    callsBefore + 1,
  );
  const history = JSON.stringify(snapshot.jobs[0].inputSnapshot);

  mode = "legacy";
  await call("/api/model-configs/availability", {
    configIds: [saved.id],
    manual: true,
  });
  await reloadAfterRenewal();
  const selectorNode = page.locator(`.react-flow__node[data-id="${itemId}"]`);
  await selectorNode.click();
  const selector = page
    .locator(".cw-generation-composer")
    .getByRole("combobox", { name: "Generation model", exact: true });
  await selector.click();
  const selectorOption = page.locator(
    `.cw-composer-popover [role="option"][data-option-id="config:${saved.id}"]`,
  );
  await selectorOption.waitFor();
  assert.match(
    await selectorOption.innerText(),
    /No capability declaration from this service/,
    "the composer selector keeps the failed-query reason",
  );
  await captureSelector("selector-before-en-US");
  await page.waitForTimeout(2600);
  assert.match(
    await selectorOption.innerText(),
    /No capability declaration from this service/,
    "the composer selector keeps the failed-query reason past the window",
  );
  await captureSelector("selector-past-window-en-US");

  // A paused observation expires locally even without another successful response.
  await pauseCapabilityClock();
  mode = "paused";
  await call("/api/model-configs/availability", {
    configIds: [saved.id],
    manual: true,
  });
  await reloadAfterRenewal();
  const restoredNode = page.locator(`.react-flow__node[data-id="${itemId}"]`);
  await until(async () => {
    await page.clock.runFor(50);
    return restoredNode.count();
  });
  await restoredNode.click();
  await until(
    async () =>
      await page
        .locator(".cw-generation-composer button.cw-run-button")
        .isDisabled(),
  );
  await page.locator(".cw-generation-composer button.cw-run-button").hover();
  await until(async () => {
    await page.clock.runFor(50);
    return page.getByText("Service paused").first().isVisible();
  });
  await page.clock.fastForward(5100);
  await until(
    async () =>
      await page
        .locator(".cw-generation-composer button.cw-run-button")
        .isEnabled(),
  );
  assert.equal(
    JSON.stringify((await call(projectPath)).jobs[0].inputSnapshot),
    history,
  );
  await page.clock.resume();
  await page.clock.setSystemTime(new Date());

  // A second browser context exercises the actual Chinese presentation and legacy fallback.
  const chinese = await browser.newPage({
    locale: "zh-CN",
    viewport: { width: 1500, height: 1000 },
  });
  await chinese.addInitScript(() => {
    localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
    localStorage.setItem("opendirector.locale.v1", "zh-CN");
  });
  mode = "legacy";
  const chineseProjectId = crypto.randomUUID();
  await call(`/api/creation/projects/${chineseProjectId}/commands`, {
    commandId: crypto.randomUUID(),
    projectId: chineseProjectId,
    type: "project.create",
    payload: { name: `能力检查中文界面 ${chineseProjectId.slice(0, 8)}` },
  });
  await chinese.goto(
    `${base}/ai-tool/ai-canvas/${chineseProjectId}?creation=unified`,
  );
  await chinese.getByRole("button", { name: "设置", exact: true }).click();
  await chinese.getByRole("button", { name: "模型接入", exact: true }).click();
  const matchesRefresh = (manual) => (response) => {
    if (
      !response.url().endsWith("/api/model-configs/availability") ||
      response.request().method() !== "POST"
    )
      return false;
    const body = response.request().postDataJSON();
    return (
      body.manual === manual &&
      body.configIds.includes(saved.id) &&
      (!manual || body.configIds.length === 1)
    );
  };
  // Opening a category checks its saved connections. Let that batch finish
  // before testing a manual refresh, which shares the bounded worker queue.
  const [categoryRefresh] = await Promise.all([
    chinese.waitForResponse(matchesRefresh(false)),
    chinese
      .locator(".cw-model-setup-row")
      .filter({ hasText: "图片模型" })
      .getByRole("button")
      .click(),
  ]);
  assert.equal(categoryRefresh.status(), 200);
  await categoryRefresh.finished();
  const chineseService = chinese
    .locator(".cw-model-service")
    .filter({ hasText: served });
  await chineseService.locator("summary").first().click();
  await until(
    async () =>
      await chineseService
        .getByRole("button", { name: /^(检查|刷新|重试)$/, exact: true })
        .isEnabled(),
  );
  const [legacyRefresh] = await Promise.all([
    chinese.waitForResponse(matchesRefresh(true)),
    chineseService
      .getByRole("button", { name: /^(检查|刷新|重试)$/, exact: true })
      .click(),
  ]);
  assert.equal(legacyRefresh.status(), 200);
  const legacyObservation = (await legacyRefresh.json()).models.find(
    (model) => model.configId === saved.id,
  );
  assert.equal(legacyObservation?.reasonCode, "protocol_unavailable");
  try {
    await chineseService.getByText("服务未提供能力声明").first().waitFor();
  } catch (failure) {
    throw new Error(
      JSON.stringify({
        observation: legacyObservation,
        displayed: await chineseService.innerText(),
        browserTime: await chinese.evaluate(() => Date.now()),
      }),
      { cause: failure },
    );
  }
  await until(
    async () =>
      await chineseService
        .getByRole("button", { name: /^(检查|刷新|重试)$/, exact: true })
        .isEnabled(),
  );
  const savedCard = chineseService.locator(".cw-model-availability").first();
  await savedCard.scrollIntoViewIfNeeded();
  if (process.env.CREATION_SCREENSHOT) {
    const target = process.env.CREATION_SCREENSHOT;
    const path = join(
      dirname(target),
      `${basename(target, extname(target))}-saved-card-before-zh-CN.png`,
    );
    await savedCard.screenshot({ path });
    screenshots.push(path);
  }
  await chinese.waitForTimeout(2600);
  assert.equal(
    await chineseService
      .getByText("服务未提供能力声明", { exact: true })
      .first()
      .isVisible(),
    true,
    "the saved card keeps the failed-query reason past the window",
  );
  if (process.env.CREATION_SCREENSHOT) {
    const target = process.env.CREATION_SCREENSHOT;
    const path = join(
      dirname(target),
      `${basename(target, extname(target))}-saved-card-past-window-zh-CN.png`,
    );
    await savedCard.screenshot({ path });
    screenshots.push(path);
    await chinese.screenshot({
      path: target,
      fullPage: true,
    });
    screenshots.push(target);
  }
  assert.equal(
    (await call("/api/model-configs")).find((item) => item.id === saved.id)
      .modelId,
    served,
  );
  assert.equal(
    JSON.stringify((await call(projectPath)).jobs[0].inputSnapshot),
    history,
  );
  assert.deepEqual(errors, []);
  console.log(
    JSON.stringify({
      passed: true,
      queries,
      openConflicts,
      renewalFailures,
      screenshots,
      checks: [
        "draft isolation",
        "stale draft response",
        "credential identity refresh",
        "failed catalogue reread clears obsolete denial",
        "late response after credential save",
        "no query on typing",
        "save unsupported configuration",
        "zero-job rejection",
        "real UI submission and saved media",
        "pause expiration",
        "immutable history",
        "draft card reason before and after the window",
        "saved card reason past the window",
        "composer selector reason before and after the window",
        "Chinese legacy fallback",
      ],
    }),
  );
  await chinese.close();
} catch (failure) {
  console.error(
    JSON.stringify({
      failedPage: page.url(),
      pageErrors: errors,
      openConflicts,
      queryEvents,
      visibleText: await page
        .locator("body")
        .innerText()
        .catch(() => "unavailable"),
      canvasNodes: await page
        .locator(".react-flow__node")
        .evaluateAll((nodes) =>
          nodes.map((node) => node.getAttribute("data-id")),
        )
        .catch(() => []),
    }),
  );
  throw failure;
} finally {
  releaseLate?.();
  if (saved) await call(`/api/model-configs/${saved.id}`, undefined, "DELETE");
  await browser.close();
  service.closeAllConnections();
  await new Promise((resolve) => service.close(resolve));
}
