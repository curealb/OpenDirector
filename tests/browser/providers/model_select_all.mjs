import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { join } from "node:path";
import { launchBrowser } from "../engine.mjs";
import {
  startZhipuCatalog,
  zhipuBaseURL as canonicalURL,
  zhipuFixtureKey as fixtureKey,
  zhipuModelsPath,
} from "../zhipu_catalog_fixture.mjs";

const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
const api = process.env.CREATION_API_URL ?? "http://127.0.0.1:8019";
const output = process.env.MODEL_SELECT_SCREENSHOT_DIR ?? "/tmp/opendirector-model-select-evidence";
const bundled = ["glm-5.3", "glm-5.3-flash", "glm-5.2"];
const modelIds = [
  "glm-4.5", "glm-4.5-air", "glm-4.6", "glm-4.6-flash", "glm-4.7", "glm-4.7-air",
  "glm-4.7-flash", "glm-4.8", "glm-4.8-air", "glm-4.9", "glm-4.9-air", "glm-5", "glm-5-air",
];
const headers = { "X-OpenDirector-Request": "1", "Content-Type": "application/json" };

async function call(path, { method = "GET", body } = {}) {
  const response = await fetch(api + path, {
    method,
    headers,
    ...(body ? { body: JSON.stringify(body) } : {}),
  });
  assert.ok(response.ok, `Fixture API ${method} ${path}: ${response.status}`);
  return response.status === 204 ? null : response.json();
}

async function until(read, accept, label) {
  const deadline = Date.now() + 15000;
  for (;;) {
    const value = await read();
    if (accept(value)) return value;
    assert.ok(Date.now() < deadline, `${label}: ${JSON.stringify(value)}`);
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
}

async function deleteService(configId) {
  const response = await fetch(`${api}/api/model-services/${configId}`, { method: "DELETE", headers });
  assert.ok(response.ok || response.status === 404, `Fixture API DELETE model service: ${response.status}`);
}

const health = await call("/api/creation-test-health");
assert.equal(health.isolated, true, "Run only against creation_server.py");
assert.equal(health.provider, "fixture");
const webHealth = await (await fetch(`${base}/api/creation-test-health`, { headers })).json();
assert.equal(webHealth.root, health.root, "Web proxy must use the same isolated API");

const removed = new Set();
for (const config of await call("/api/model-configs")) {
  const service = config.providerId ?? config.id;
  if (config.url.replace(/\/+$/, "") !== canonicalURL || removed.has(service)) continue;
  await deleteService(config.id);
  removed.add(service);
}

await mkdir(output, { recursive: true });
const copy = {
  "zh-CN": {
    settings: "设置", models: "模型接入", agentOverview: "文本模型", add: "添加服务",
    provider: "提供商", zhipu: "智谱 BigModel", fetch: "获取模型", fetching: "正在获取模型列表",
    fetched: "已获取 13 个模型",
    save: "保存服务", cancel: "取消", manage: "管理", refresh: "刷新列表",
    enabled: "将启用 13 个模型", none: "请选择至少一个模型",
    showDetails: id => `展开 ${id} 的服务能力`,
    hideDetails: id => `收起 ${id} 的服务能力`,
    capabilities: "服务能力", textInput: "文本", imageInput: "图片理解",
    selectAll: "全选 13 个模型", deselectAll: "取消全选", count: n => `${n} 个模型`,
    search: "搜索模型", selectionRequired: "请选择至少一个模型", saveDisabled: true,
  },
  "en-US": {
    settings: "Settings", models: "Model connections", agentOverview: "Text model", add: "Add service",
    provider: "Provider", zhipu: "Zhipu BigModel", fetch: "Fetch models",
    save: "Save service", cancel: "Cancel", manage: "Manage", refresh: "Refresh list",
    enabled: "Will enable 13 models", none: "Select at least one model",
    showDetails: id => `Show service capabilities for ${id}`,
    hideDetails: id => `Hide service capabilities for ${id}`,
    capabilities: "Service capabilities", textInput: "Text", imageInput: "Image understanding",
    selectAll: "Select all 13 models", deselectAll: "Deselect all", count: n => `${n} models`,
    search: "Search models", selectionRequired: "Select at least one model", saveDisabled: true,
  },
};

const browser = await launchBrowser();
let createdService = null;
let catalog = null;
try {
  const page = await browser.newPage({ locale: "zh-CN", viewport: { width: 1500, height: 1000 } });
  page.setDefaultTimeout(15000);
  await page.addInitScript(() => {
    localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
    localStorage.setItem("opendirector.locale.v1", "zh-CN");
  });
  let catalogGate = Promise.resolve();
  catalog = await startZhipuCatalog(page, () => ({ status: 200, ids: modelIds, ready: catalogGate }));
  const button = (name, scope = page) => scope.getByRole("button", { name, exact: true });
  const picker = page.locator(".cw-model-picker");
  const footer = page.locator(".cw-model-save-status");
  const checked = () =>
    page.locator(".cw-model-option").evaluateAll(rows =>
      rows.filter(row => row.querySelector('input[type="checkbox"]').checked).length);
  const rowOf = (id, scope = page) => scope.locator(".cw-model-option")
    .filter({ has: scope.getByRole("checkbox", { name: id, exact: true }) });
  async function openAgentServices(labels, target = page) {
    await button(labels.settings, target).click();
    await button(labels.models, target).click();
    await target.locator(".cw-model-setup-row")
      .filter({ has: target.getByText(labels.agentOverview, { exact: true }) })
      .getByRole("button").click();
  }
  async function newProject(locale) {
    const id = crypto.randomUUID();
    await call(`/api/creation/projects/${id}/commands`, {
      method: "POST",
      body: { commandId: crypto.randomUUID(), projectId: id, type: "project.create",
        payload: { name: `Model select all ${locale} ${id.slice(0, 8)}` } },
    });
    return `${base}/ai-tool/ai-canvas/${id}?creation=unified`;
  }

  await page.goto(await newProject("zh-CN"));
  await openAgentServices(copy["zh-CN"]);
  await button(copy["zh-CN"].add).click();
  await page.getByRole("combobox", { name: copy["zh-CN"].provider, exact: true }).click();
  await page.getByRole("option", { name: copy["zh-CN"].zhipu, exact: true }).click();
  assert.equal(await page.locator(".cw-model-option").count(), bundled.length, "The preset starts with its bundled models");
  assert.equal(await checked(), bundled.length);
  await page.getByLabel("API Key", { exact: true }).fill(fixtureKey);

  await button(copy["zh-CN"].fetch).click();
  await until(
    () => catalog.requests.length,
    (count) => count > 0,
    "catalogue request",
  );
  await picker.getByText(copy["zh-CN"].count(modelIds.length), { exact: true }).waitFor();
  assert.deepEqual(catalog.requests, [{ method: "GET", path: zhipuModelsPath, authorized: true }]);
  assert.deepEqual(
    await page.locator(".cw-model-option").evaluateAll(rows => rows.map(row => row.querySelector("label").innerText.split("\n")[0].trim())),
    modelIds,
    "A stale bundled selection must not survive discovery",
  );
  assert.equal(await checked(), modelIds.length, "One API key selects every discovered model");
  await footer.getByText(copy["zh-CN"].enabled, { exact: true }).waitFor();

  const toolbar = await picker.evaluate(element => {
    const heading = element.querySelector(".cw-model-picker-heading").cloneNode(true);
    heading.querySelectorAll(".sr-only").forEach((item) => item.remove());
    return {
      heading: heading.textContent,
      extra: element.querySelectorAll(".cw-model-filterbar, .cw-model-search, .cw-model-bulk-action").length,
    };
  });
  assert.doesNotMatch(toolbar.heading, /已获取 13 个模型/, `the heading does not repeat the count row: ${toolbar.heading}`);
  assert.doesNotMatch(toolbar.heading, /已选/, "the heading does not repeat the selection count");
  assert.equal(
    await picker.getByText(copy["zh-CN"].count(modelIds.length), { exact: true }).count(),
    1,
    "the model count appears once",
  );
  assert.equal(toolbar.extra, 3, "the picker keeps a search box and a bulk selection row");
  assert.equal(await picker.locator(".cw-model-filter").count(), 0,
    "the compact form does not offer the selected-only filter");
  const bulk = picker.locator(".cw-model-bulk-action");
  const bulkLook = await bulk.evaluate(element => {
    const style = getComputedStyle(element);
    element.focus();
    return {
      border: style.borderTopWidth,
      background: style.backgroundColor,
      color: style.color,
      focused: element === document.activeElement,
      height: Math.round(element.getBoundingClientRect().height),
    };
  });
  assert.notEqual(bulkLook.border, "0px", "the bulk control has a visible border");
  assert.notEqual(bulkLook.background, "rgba(0, 0, 0, 0)", "the bulk control has a visible background");
  assert.ok(bulkLook.focused, "the bulk control is keyboard focusable");
  assert.ok(bulkLook.height >= 30, `the bulk control is a real button: ${bulkLook.height}px`);
  assert.equal(await bulk.innerText(), copy["zh-CN"].deselectAll);
  await bulk.click();
  assert.equal(await checked(), 0, "deselect all clears the current list");
  await footer.getByText(copy["zh-CN"].none, { exact: true }).waitFor();
  assert.equal(await button(copy["zh-CN"].save).isDisabled(), true, "an empty selection cannot be saved");
  await bulk.click();
  assert.equal(await checked(), modelIds.length, "select all enables the current list");
  await footer.getByText(copy["zh-CN"].enabled, { exact: true }).waitFor();

  const search = picker.getByLabel(copy["zh-CN"].search, { exact: true });
  await search.fill("4.7");
  assert.equal(await page.locator(".cw-model-option").count(), 3, "search filters the visible rows");
  assert.equal(await picker.locator(".cw-model-bulk").innerText(), [copy["zh-CN"].count(modelIds.length), copy["zh-CN"].deselectAll].join("\n"));
  await page.locator(".cw-model-option").first().getByRole("checkbox").uncheck();
  assert.equal(await bulk.innerText(), "全选 3 个模型", "the bulk label counts only the visible rows");
  await picker.screenshot({ path: join(output, "zh-CN-search-count.png") });
  await bulk.click();
  assert.equal(await checked(), 3, "select all checks every visible row");
  assert.equal(await bulk.innerText(), copy["zh-CN"].deselectAll);
  await search.fill("");
  assert.equal(await page.locator(".cw-model-option").count(), modelIds.length);
  assert.equal(await checked(), modelIds.length, "rows outside the filter keep their selection");

  const heights = await page.locator(".cw-model-option").evaluateAll(rows =>
    rows.map(row => Math.round(row.getBoundingClientRect().height)));
  assert.deepEqual(heights.map(height => height <= 48), modelIds.map(() => true),
    `selected rows keep one line: ${heights}`);
  assert.equal(await page.locator(".cw-model-option-details").count(), 0,
    "details start collapsed");
  const firstRow = rowOf(modelIds[0]);
  const detailsToggle = firstRow.getByRole("button", { name: copy["zh-CN"].showDetails(modelIds[0]), exact: true });
  assert.equal(await detailsToggle.getAttribute("aria-expanded"), "false");
  await detailsToggle.click();
  const details = page.locator(".cw-model-option-details");
  await details.getByText(copy["zh-CN"].capabilities, { exact: true }).waitFor();
  assert.equal(await details.getByText(copy["zh-CN"].textInput, { exact: true }).count(), 1);
  assert.equal(await details.getByText(copy["zh-CN"].imageInput, { exact: true }).count(), 1);
  assert.equal(await details.count(), 1, "expanding one model shows its details only");
  assert.ok(await firstRow.evaluate(row => row.getBoundingClientRect().height) > 48,
    "an expanded row grows past one line");
  assert.equal(await checked(), modelIds.length, "expanding details keeps the selection");
  await firstRow.getByRole("button", { name: copy["zh-CN"].hideDetails(modelIds[0]), exact: true }).click();
  assert.equal(await page.locator(".cw-model-option-details").count(), 0,
    "the row collapses again");
  await page.screenshot({ path: join(output, "zh-CN-selected.png"), fullPage: true });

  await page.getByRole("checkbox", { name: modelIds[0], exact: true }).uncheck();
  assert.equal(await checked(), modelIds.length - 1);
  let releaseRefresh;
  catalogGate = new Promise((resolve) => { releaseRefresh = resolve; });
  const requestsBeforeRefresh = catalog.requests.length;
  await button(copy["zh-CN"].refresh).click();
  await picker.getByText(copy["zh-CN"].fetching, { exact: true }).waitFor();
  await until(
    () => catalog.requests.length,
    (count) => count > requestsBeforeRefresh,
    "catalogue refresh request",
  );
  releaseRefresh();
  await until(
    () => button(copy["zh-CN"].refresh).isDisabled(),
    (disabled) => disabled === false,
    "refresh finished",
  );
  await picker.getByText(copy["zh-CN"].fetched, { exact: true }).waitFor();
  assert.equal(await picker.locator(".cw-model-picker-status").evaluate((node) => node.textContent),
    copy["zh-CN"].fetched, "the persistent status region receives the completion text");
  assert.equal(await page.getByRole("checkbox", { name: modelIds[0], exact: true }).isChecked(), false,
    "Discovery must not overwrite an edited selection");
  assert.equal(await checked(), modelIds.length - 1);

  for (const id of modelIds)
    await page.getByRole("checkbox", { name: id, exact: true }).uncheck();
  assert.equal(await checked(), 0);
  await footer.getByText(copy["zh-CN"].none, { exact: true }).waitFor();
  await page.screenshot({ path: join(output, "zh-CN-none.png"), fullPage: true });
  await bulk.click();
  assert.equal(await checked(), modelIds.length, "the bulk button restores a long list in one click");

  const beforeSave = (await call("/api/model-configs")).length;
  await button(copy["zh-CN"].save).click();
  await button(copy["zh-CN"].add).waitFor();
  const configs = await call("/api/model-configs");
  const services = new Set(configs.filter(config => config.url.replace(/\/+$/, "") === canonicalURL)
    .map(config => config.providerId ?? config.id));
  assert.equal(services.size, 1, "One save creates one model service");
  const [serviceId] = services;
  createdService = serviceId;
  const saved = configs.filter(config => config.providerId === serviceId);
  assert.deepEqual(saved.map(config => config.modelId).sort(), [...modelIds].sort());
  assert.equal(saved.every(config => config.kind === "agent" && config.url === canonicalURL), true);
  assert.equal(configs.length - beforeSave, modelIds.length, "One save writes a config per enabled model");

  const english = await browser.newPage({ locale: "en-US", viewport: { width: 1500, height: 1000 } });
  try {
    english.setDefaultTimeout(15000);
    await english.addInitScript(() => {
      localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
      localStorage.setItem("opendirector.locale.v1", "en-US");
    });
    await english.goto(await newProject("en-US"));
    await openAgentServices(copy["en-US"], english);
    await english.locator(".cw-model-service").filter({ hasText: canonicalURL }).first()
      .getByRole("button", { name: copy["en-US"].manage, exact: true }).click();
    const englishPicker = english.locator(".cw-model-picker");
    await englishPicker.locator(".cw-model-option").first().waitFor();
    assert.equal(await englishPicker.locator(".cw-model-filterbar, .cw-model-search, .cw-model-bulk-action").count(), 3,
      "the English picker keeps the search box and bulk selection row");
    const englishBulk = englishPicker.locator(".cw-model-bulk-action");
    assert.equal(await englishBulk.innerText(), copy["en-US"].deselectAll);
    assert.equal(await englishPicker.getByLabel(copy["en-US"].search, { exact: true }).count(), 1);
    assert.doesNotMatch(await englishPicker.locator(".cw-model-filterbar").innerText(), /[\u3400-\u9fff]/);
    await englishBulk.click();
    assert.equal(
      await english.locator(".cw-model-option").evaluateAll(rows =>
        rows.filter(row => row.querySelector('input[type="checkbox"]').checked).length),
      0,
    );
    await englishBulk.click();
    await english.locator(".cw-model-option").first().getByRole("checkbox").waitFor();
    const englishFirst = english.locator(".cw-model-option").first();
    const englishToggle = englishFirst.getByRole("button", { name: copy["en-US"].showDetails(modelIds[0]), exact: true });
    assert.equal((await englishToggle.getAttribute("aria-label")), copy["en-US"].showDetails(modelIds[0]));
    await englishToggle.click();
    const englishDetails = english.locator(".cw-model-option-details");
    await englishDetails.getByText(copy["en-US"].capabilities, { exact: true }).waitFor();
    assert.equal(await englishDetails.getByText(copy["en-US"].imageInput, { exact: true }).count(), 1);
    assert.doesNotMatch(await englishDetails.innerText(), /[\u3400-\u9fff]/);
    await english.screenshot({ path: join(output, "en-US-selected.png"), fullPage: true });
    assert.equal(
      await english.locator(".cw-model-option").evaluateAll(rows =>
        rows.filter(row => row.querySelector('input[type="checkbox"]').checked).length),
      modelIds.length,
      "a saved service opens with its enabled models checked",
    );
    await english.getByRole("button", { name: copy["en-US"].cancel, exact: true }).click();
    await english.locator(".cw-model-service").filter({ hasText: canonicalURL }).first()
      .getByRole("button", { name: copy["en-US"].manage, exact: true }).waitFor();
  } finally {
    await english.close();
  }

  const manual = await browser.newPage({ locale: "zh-CN", viewport: { width: 1500, height: 1000 } });
  try {
    manual.setDefaultTimeout(15000);
    await manual.addInitScript(() => {
      localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
      localStorage.setItem("opendirector.locale.v1", "zh-CN");
    });
    await manual.goto(await newProject("manual"));
    await openAgentServices(copy["zh-CN"], manual);
    await button(copy["zh-CN"].add, manual).click();
    const manualPicker = manual.locator(".cw-model-picker");
    let manualModelsResponse = [];
    await manual.route("**/api/model-configs/discover", (route) =>
      route.fulfill({ json: { models: manualModelsResponse } }));
    await manual.getByLabel("服务地址（Base URL）").fill("http://127.0.0.1:12345/v1");
    await manual.getByRole("checkbox", { name: "无需密钥", exact: true }).check();
    const manualIds = ["manual-a", "manual-b", "manual-c", "manual-d", "manual-e"];
    for (const id of manualIds) {
      await button("手动添加", manualPicker).click();
      await manualPicker.locator(".cw-model-manual input").fill(id);
      await button("添加", manualPicker.locator(".cw-model-manual")).click();
    }
    assert.equal(await manualPicker.locator(".cw-model-option").count(), manualIds.length,
      "manually added models render as rows");
    assert.equal(await manualPicker.locator(".cw-model-bulk > span").innerText(),
      copy["zh-CN"].count(manualIds.length),
      "the count row counts every rendered model, not only fetched ones");
    assert.equal(await manualPicker.locator(".cw-model-picker-status").evaluate((node) => node.textContent),
      "", "manual rows do not claim the service returned no models");
    const emptyResponse = manual.waitForResponse((response) =>
      response.url().includes("/api/model-configs/discover") && response.request().method() === "POST");
    await button(copy["zh-CN"].fetch, manualPicker).click();
    await emptyResponse;
    await manualPicker.getByText("服务未返回模型", { exact: true }).waitFor();
    assert.equal(await manualPicker.locator(".cw-model-option").count(), manualIds.length,
      "an empty service response keeps the manually added rows");
    assert.equal(await manualPicker.locator(".cw-model-picker-status").evaluate((node) => node.textContent),
      "服务未返回模型", "an empty service response is still reported beside the manual rows");
    assert.equal(await button(copy["zh-CN"].deselectAll, manualPicker).count(), 1,
      "the bulk action covers the added rows");
    await manual.screenshot({ path: join(output, "manual-empty-result.png"), fullPage: true });
    manualModelsResponse = modelIds;
    const fetchedResponse = manual.waitForResponse((response) =>
      response.url().includes("/api/model-configs/discover") && response.request().method() === "POST");
    await button(copy["zh-CN"].refresh, manualPicker).click();
    await fetchedResponse;
    await manualPicker.getByText(copy["zh-CN"].fetched, { exact: true }).waitFor();
    await button("手动添加", manualPicker).click();
    await manualPicker.locator(".cw-model-manual input").fill("manual-f");
    await button("添加", manualPicker.locator(".cw-model-manual")).click();
    assert.equal(await manualPicker.locator(".cw-model-bulk > span").innerText(),
      copy["zh-CN"].count(modelIds.length + manualIds.length + 1),
      "the count row includes the fetched and manual rows");
    assert.equal(await manualPicker.locator(".cw-model-picker-status .sr-only").count(), 0,
      "a manual row keeps the fetched status visible instead of sr-only");
    await manual.screenshot({ path: join(output, "fetched-with-manual.png"), fullPage: true });
  } finally {
    await manual.close();
  }

  assert.equal(catalog.requests.length, 2, "Only the Chinese page discovers models");
  assert.ok(catalog.requests.every((request) =>
    request.method === "GET" && request.path === zhipuModelsPath && request.authorized));
  console.log(JSON.stringify({
    passed: true,
    checks: [
      "discovery selects every returned model for a new service",
      "a stale bundled selection does not survive discovery",
      "the picker keeps a visible, keyboard-focusable search box and bulk select-all button",
      "bulk selection applies to the visible rows only",
      "selected models stay one line until their capability details are expanded",
      "an edited selection survives refresh",
      "clearing every checkbox asks for a selection",
      "one save writes one service with every enabled model",
      "both languages label the capability row",
    ],
  }));
} finally {
  if (createdService) {
    for (const config of await call("/api/model-configs")) {
      if (config.providerId === createdService || config.id === createdService)
        await deleteService(config.id);
    }
  }
  await browser.close();
  catalog?.close();
}
