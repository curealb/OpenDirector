import assert from "node:assert/strict";
import { mkdir, readdir, readFile, rm, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { launchBrowser } from "../engine.mjs";

const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
const headers = {
  "X-OpenDirector-Request": "1",
  "X-OpenDirector-Session": crypto.randomUUID(),
  "Content-Type": "application/json",
};
async function api(path, body) {
  const response = await fetch(base + "/api" + path, {
    headers,
    ...(body ? { method: "POST", body: JSON.stringify(body) } : {}),
  });
  assert.ok(response.ok, path + ": " + await response.clone().text());
  return response.json();
}
const health = await api("/creation-test-health");
assert.equal(health.isolated, true);
assert.equal(health.assistantFixture, true);
await api("/creation-test-assistant-gate", { open: true });

const unique = crypto.randomUUID().slice(0, 8);
const projectId = crypto.randomUUID();
await api(`/creation/projects/${projectId}/commands`, {
  projectId,
  commandId: crypto.randomUUID(),
  type: "project.create",
  payload: { name: `Trace audit ${unique}` },
});
await api(`/creation/projects/${projectId}/open`, {});
const assistant = `/creation/projects/${projectId}/assistant`;
const turns = [];
for (const text of ["Audit turn", "Missing audit turn", "Corrupt audit turn", "Truncated audit turn"]) {
  const id = crypto.randomUUID();
  const response = await fetch(base + "/api" + assistant + "/turns", {
    method: "POST",
    headers,
    body: JSON.stringify({ id, text, runtime: "codex" }),
  });
  assert.equal(response.status, 200, await response.clone().text());
  await response.text();
  turns.push(id);
}
const conversationId = (await api(assistant)).conversationId;
const indexed = await api(`${assistant}/conversations/${conversationId}/trace`);
assert.deepEqual(indexed.turns.map((turn) => [turn.id, turn.status]), turns.map((id) => [id, "complete"]));

const projects = join(health.root, "projects");
let directory;
for (const name of await readdir(projects)) {
  try {
    const info = JSON.parse(await readFile(join(projects, name, "project.json"), "utf8"));
    if (info.id === projectId) directory = join(projects, name);
  } catch {}
}
assert.ok(directory, "project directory must exist under the isolated root");
const timing = join(directory, "agent-runs", "timing");
await mkdir(timing, { recursive: true });
const secret = `SENTINEL_USER_TEXT_${unique}`;
await writeFile(join(timing, `${turns[0]}.json`), JSON.stringify({
  summary: { calls: 0, measured: 0, turnSeconds: 1.2, callSeconds: 0, spawnSeconds: 0, workSeconds: 0, decomposed: 0, p50Seconds: null, p90Seconds: null },
  calls: [],
  memory: {
    mode: "shadow",
    envelope: { version: "v2", bytes: 812, sections: ["rules"], dropped: 1, injected: true },
    cards: [{ assetId: "asset-1", title: secret }],
    cardCount: 2,
    observations: [
      { status: "accepted", reason: "observation_accepted", assetRef: { assetId: "asset-1" }, fingerprint: "sha256:abc" },
      { status: "rejected", reason: "observation_asset_mismatch", assetRef: { assetId: "asset-2" }, fingerprint: "sha256:def" },
    ],
    observationCounts: { accepted: 1, rejected: 1 },
    activeObservations: 1,
    capability: {
      reason: "image_input_ready",
      modelSupportsImage: true,
      runtimeSupportsImage: true,
      policyEnabled: true,
      transport: "model-gateway",
      transportVersion: "inline-chat-v1",
    },
    model: "vision-agent",
    runtime: "default",
    snapshotSource: "full-render",
    fallback: { attachment: null, memory: "snapshot_fallback" },
    fallbackReason: null,
  },
  attachment: {
    enabled: true,
    reason: "image_input_ready",
    capability: { reason: "image_input_ready" },
    candidateCount: 2,
    candidates: [
      { assetId: "asset-1", status: "selected", reason: null, mimeType: "image/jpeg", bytes: 1917 },
      { assetId: "asset-2", status: "omitted", reason: "image_attachment_budget", mimeType: "image/png", bytes: 2400 },
    ],
    omitted: [{ assetId: "asset-2", status: "omitted", reason: "image_attachment_budget", mimeType: "image/png", bytes: 2400 }],
    selected: [{ assetId: "asset-1", revision: 1, fingerprint: "sha256:abc", mimeType: "image/jpeg", bytes: 1917 }],
    selectedCount: 1,
    totalBytes: 1917,
    truncated: false,
    model: "vision-agent",
    runtime: "default",
    fallbackReason: null,
  },
  ignored: { userText: secret },
}), "utf8");
await rm(join(timing, `${turns[1]}.json`), { force: true });
await writeFile(join(timing, `${turns[2]}.json`), "{not json", "utf8");
await writeFile(join(timing, `${turns[3]}.json`), JSON.stringify({
  memory: {
    mode: "auto",
    envelope: { version: "v2", bytes: 1200, sections: ["rules"], dropped: 2, injected: true },
    capability: { reason: "image_input_ready", modelSupportsImage: true, runtimeSupportsImage: true, policyEnabled: true },
    model: "vision-agent",
    runtime: "default",
    snapshotSource: "context-index",
    fallback: { memory: null },
    cardCount: 5,
    activeObservations: 2,
    observationCounts: { accepted: 2, rejected: 0 },
    observations: [],
    truncated: true,
  },
  attachment: {
    enabled: true,
    reason: "image_attachment_limit",
    candidateCount: 5,
    candidates: [],
    selectedCount: 1,
    totalBytes: 1800,
    truncated: true,
  },
}), "utf8");

const seeded = await api(`${assistant}/turns/${turns[0]}/audit`);
assert.deepEqual(Object.keys(seeded).sort(), ["attachment", "memory"]);
assert.equal(seeded.memory.mode, "shadow");
assert.equal(seeded.attachment.selectedCount, 1);
assert.equal(seeded.memory.cards, undefined);
assert.equal(seeded.attachment.selected, undefined);
assert.equal(seeded.memory.capability.transport, undefined);
assert.ok(!JSON.stringify(seeded).includes(secret), "audit API must not return stored user text");
assert.ok(!JSON.stringify(seeded).includes("data:image"), "audit API must not return data URIs");
assert.deepEqual(await api(`${assistant}/turns/${turns[1]}/audit`), {});
assert.deepEqual(await api(`${assistant}/turns/${turns[2]}/audit`), {});
const truncated = await api(`${assistant}/turns/${turns[3]}/audit`);
assert.equal(truncated.memory.truncated, true);
assert.equal(truncated.attachment.reason, "image_attachment_limit");

const copy = {
  "en-US": {
    title: "Memory and attachments audit",
    lines: [
      "Memory", "Mode: Shadow", "Envelope v2 · 812 B · 1 dropped", "Model: vision-agent", "Runtime: default",
      "Capability: Image input ready · model yes · runtime yes · policy yes",
      "Snapshot: full render", "Memory fallback: Memory snapshot fell back to full render",
      "Observations: 1 accepted, 1 rejected, 1 active, 2 cards",
      "asset-1 · Accepted · Observation accepted",
      "asset-2 · Rejected · Observation asset reference does not match",
      "Image attachments",
      "Reason: Image input ready · Selected 1 · 1917 B · 2 candidates",
      "asset-1 · Selected · image/jpeg · 1917 B",
      "asset-2 · Omitted · Image attachments exceeded the turn budget · image/png · 2400 B",
    ],
    truncated: ["Mode: Auto", "Reason: Attachment count limit reached · Selected 1 · 1800 B · 5 candidates", "Audit lists were truncated."],
  },
  "zh-CN": {
    title: "记忆与附件审计",
    lines: [
      "记忆", "模式：影子", "信封 v2 · 812 字节 · 丢弃 1", "模型：vision-agent", "运行时：default",
      "能力协商：图片输入已就绪 · 模型 是 · 运行时 是 · 策略 是",
      "快照：完整渲染", "记忆降级：记忆快照降级为完整渲染",
      "观察：接受 1，拒绝 1，活跃 1，卡片 2",
      "asset-1 · 已接受 · 观察已接受",
      "asset-2 · 已拒绝 · 观察素材引用不匹配",
      "图片附件",
      "原因：图片输入已就绪 · 已选 1 · 1917 字节 · 候选 2",
      "asset-1 · 已选 · image/jpeg · 1917 B",
      "asset-2 · 已省略 · 图片附件超出本轮预算 · image/png · 2400 B",
    ],
    truncated: ["模式：自动", "原因：附件数量已达上限 · 已选 1 · 1800 字节 · 候选 5", "审计列表已截断。"],
  },
};
const runtimes = [{
  id: "default", label: "Default", group: "default", modelSource: "settings",
  available: true, status: "ready", modelOverride: false, supportsSkills: true,
}];
const traceUrl = (turn) => `${base}/?${new URLSearchParams({
  traceProject: projectId, conversation: conversationId, turn, runtime: "opencode",
})}`;
const browser = await launchBrowser();
try {
  for (const locale of ["en-US", "zh-CN"]) {
    const words = copy[locale];
    const page = await browser.newPage({ locale, viewport: { width: 1440, height: 1000 } });
    page.setDefaultTimeout(15000);
    page.on("pageerror", (error) => assert.fail(error.message));
    await page.route(/\/assistant\/runtimes(?:\?.*)?$/, (route) => route.fulfill({ json: runtimes }));
    await page.addInitScript(([id, current]) => {
      localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
      localStorage.setItem("opendirector.locale.v1", current);
      localStorage.setItem("opendirector.lastUnifiedFilesystemProject", id);
    }, [projectId, locale]);
    await page.goto(traceUrl(turns[0]));
    const audit = page.locator(`#turn-${turns[0]} .cw-trace-audit`);
    await audit.waitFor();
    assert.equal(await audit.locator("h2").textContent(), words.title);
    const text = await audit.innerText();
    for (const line of words.lines) assert.ok(text.includes(line), `${locale} audit missing ${line}\n${text}`);
    assert.ok(!text.includes(secret), "audit UI must not render stored user text");
    assert.ok(!(await page.locator("body").innerText()).includes(secret), "page must not render stored user text");
    async function openTurn(number) {
      const id = turns[number - 1];
      const statuses = [];
      const listener = (response) => {
        if (response.url().includes(`/turns/${id}/audit`)) statuses.push(response.status());
      };
      page.on("response", listener);
      await page.locator(".cw-trace-turnnav").getByRole("button", { name: String(number), exact: true }).click();
      await page.waitForFunction((target) => document.querySelector(`#turn-${target}`)?.open === true, id);
      const deadline = Date.now() + 10000;
      while (statuses.length === 0 && Date.now() < deadline)
        await new Promise((resolve) => setTimeout(resolve, 50));
      page.off("response", listener);
      assert.deepEqual(statuses, [200]);
      await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      return page.locator(`#turn-${id} .cw-trace-audit`);
    }
    assert.equal(await (await openTurn(2)).count(), 0);
    assert.equal(await (await openTurn(3)).count(), 0);
    const truncated = await openTurn(4);
    await truncated.waitFor();
    const truncatedText = await truncated.innerText();
    for (const line of words.truncated)
      assert.ok(truncatedText.includes(line), `${locale} truncated audit missing ${line}\n${truncatedText}`);
    await page.close();
  }
} finally {
  await browser.close();
}
