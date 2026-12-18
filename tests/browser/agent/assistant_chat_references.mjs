/** Isolated --assistant-fixture services only: inserting canvas nodes into the
 * assistant chat with @ must not wait on the project-wide reference catalog,
 * download the referenced files or re-read the canvas. */
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
const { chromium } = await import(
  process.env.PLAYWRIGHT_MODULE ?? "playwright-core"
);
const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:8019";
const api = process.env.CREATION_API_URL ?? base;
const projectId = crypto.randomUUID(),
  seedSession = crypto.randomUUID();
const headers = {
  "X-OpenDirector-Request": "1",
  "X-OpenDirector-Session": seedSession,
  "Content-Type": "application/json",
};
async function call(path, body, method = body ? "POST" : "GET") {
  const response = await fetch(api + path, {
    method,
    headers,
    ...(body ? { body: JSON.stringify(body) } : {}),
  });
  assert.ok(response.ok, `${response.status}: ${await response.clone().text()}`);
  return response.status === 204 ? null : response.json();
}
async function command(type, payload) {
  const result = await call(`/api/creation/projects/${projectId}/commands`, {
    commandId: crypto.randomUUID(),
    projectId,
    type,
    payload,
  });
  assert.equal(result.status, "applied", JSON.stringify(result));
}
const health = await call("/api/creation-test-health");
assert.equal(health.isolated, true, "Use the isolated fixture API");
assert.equal(health.assistantFixture, true, "Start creation_server.py with --assistant-fixture");
await command("project.create", { name: `Chat references ${projectId.slice(0, 8)}` });
await call(`/api/creation/projects/${projectId}/open`, null, "POST");
const video = execFileSync("ffmpeg", [
  "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x96:r=12", "-t", "1",
  "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "frag_keyframe+empty_moov",
  "-f", "mp4", "pipe:1",
]);
const png = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAIAAACQkWg2AAAAGUlEQVR4nGNsYGhgIAUwkaR6VMOohiGlAQBCPQEgiSD+iQAAAABJRU5ErkJggg==",
  "base64",
);
for (const [name, kind, bytes] of [
  ["镜头.mp4", "video", video],
  ["海报.png", "image", png],
]) {
  const handle = crypto.randomUUID();
  const upload = await fetch(`${api}/api/creation/projects/${projectId}/uploads/${handle}`, {
    method: "PUT",
    headers: {
      ...headers,
      "Content-Type": "application/octet-stream",
      "X-Asset-Name": encodeURIComponent(name),
      "X-Asset-Kind": kind,
    },
    body: bytes,
  });
  assert.ok(upload.ok, await upload.text());
  await command("asset.import", { uploadHandle: handle, name, expectedKind: kind });
}
const seeded = await call(`/api/creation/projects/${projectId}`);
const nodes = {};
for (const [index, asset] of seeded.assets.entries()) {
  const id = crypto.randomUUID();
  nodes[asset.kind] = { id, asset };
  await command("canvas.show", {
    item: {
      id,
      projectId,
      kind: asset.kind,
      title: asset.name,
      visible: true,
      position: { x: 150 + index * 260, y: 150 },
      width: 220,
      height: 160,
      binding: {
        role: "material",
        objectRef: {
          assetId: asset.id,
          revision: asset.revision,
          fingerprint: asset.fingerprint,
          kind: asset.kind,
        },
      },
    },
  });
}
await call(`/api/creation/sessions/${seedSession}`, null, "DELETE");

/** A project of `count` text nodes, each with its own asset. */
async function textProject(count) {
  const id = crypto.randomUUID(),
    session = crypto.randomUUID();
  const own = { ...headers, "X-OpenDirector-Session": session };
  const send = async (type, payload) => {
    const response = await fetch(`${api}/api/creation/projects/${id}/commands`, {
      method: "POST",
      headers: own,
      body: JSON.stringify({ commandId: crypto.randomUUID(), projectId: id, type, payload }),
    });
    const result = await response.json();
    assert.equal(result.status, "applied", JSON.stringify(result));
  };
  await send("project.create", { name: `Chat selection ${id.slice(0, 8)}` });
  assert.ok((await fetch(`${api}/api/creation/projects/${id}/open`, { method: "POST", headers: own })).ok);
  for (let index = 0; index < count; index++)
    await send("asset.writeText", { name: `片段 ${index}.md`, text: `片段内容 ${index}` });
  const snapshot = await (await fetch(`${api}/api/creation/projects/${id}`, { headers: own })).json();
  for (const [index, asset] of snapshot.assets.entries())
    await send("canvas.show", {
      item: {
        id: crypto.randomUUID(),
        projectId: id,
        kind: "text",
        title: `片段 ${index}`,
        visible: true,
        position: { x: 100 + (index % 13) * 240, y: 100 + Math.floor(index / 13) * 200 },
        width: 200,
        height: 140,
        binding: {
          role: "material",
          objectRef: { assetId: asset.id, revision: asset.revision, fingerprint: asset.fingerprint, kind: asset.kind },
        },
      },
    });
  await fetch(`${api}/api/creation/sessions/${session}`, { method: "DELETE", headers: own });
  return id;
}
const selectionSize = 65;
const largeSelection = await textProject(selectionSize);

const browser = await chromium.launch({
  headless: true,
  ...(process.env.CHROMIUM_PATH ? { executablePath: process.env.CHROMIUM_PATH } : {}),
});
try {
  const page = await browser.newPage({ locale: "zh-CN", viewport: { width: 1600, height: 1000 } });
  // Skip the first-run model setup welcome; it covers the canvas.
  await page.addInitScript(() => localStorage.setItem("opendirector.modelSetup.v1", "dismissed"));
  page.setDefaultTimeout(15000);
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const requests = [];
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (url.pathname.startsWith("/api/")) requests.push(url.pathname + url.search);
  });
  // Hold the project-wide catalog for the whole test. The picker lists the
  // visible canvas nodes and a pick reads only the chosen nodes' media.
  let releaseCatalog;
  const catalogGate = new Promise((resolve) => (releaseCatalog = resolve));
  page.on("close", () => releaseCatalog());
  await page.route(`**/projects/${projectId}/reference-catalog`, async (route) => {
    await catalogGate;
    await route.fulfill({ status: 503, json: { detail: "Fixture catalog unavailable" } });
  });
  await page.goto(`${base}/ai-tool/ai-canvas/${projectId}`);
  await page.getByText("已保存到本机", { exact: true }).waitFor();
  const panel = page.getByRole("complementary", { name: "AI 对话", exact: true });
  if (!(await panel.isVisible()))
    await page.getByRole("button", { name: "与 AI 对话", exact: true }).click();
  const editor = panel.getByRole("textbox", { name: "消息内容", exact: true });
  await editor.waitFor();
  const picker = page.getByRole("dialog", { name: "引用项目资产", exact: true });
  const videoOption = picker.getByRole("option", { name: /^镜头\.mp4/ });
  const previewPath = `/api/creation/projects/${projectId}/assets/${nodes.video.asset.id}/preview`;
  const previewReads = () => requests.filter((path) => path === previewPath).length;
  assert.equal(previewReads(), 0);
  await page.route(`**${previewPath}`, (route) => route.fulfill({ status: 422, json: {} }), { times: 1 });

  const referenceButton = panel.getByRole("button", { name: "引用项目素材", exact: true });
  const unavailable = page.waitForResponse(`**${previewPath}`);
  await referenceButton.click();
  assert.equal((await unavailable).status(), 422);
  await videoOption.locator(".cw-reference-mention-thumbnail svg").waitFor();
  assert.notEqual(await videoOption.getAttribute("aria-disabled"), "true");
  await page.keyboard.press("Escape");
  await picker.waitFor({ state: "hidden" });
  await referenceButton.click();
  const thumbnail = videoOption.locator("img");
  await thumbnail.waitFor();
  assert.ok(await thumbnail.evaluate(async (image) => {
    await image.decode();
    return image.naturalWidth > 0;
  }));
  assert.equal(previewReads(), 2);
  await page.keyboard.press("Escape");
  await picker.waitFor({ state: "hidden" });
  await editor.click();
  await editor.pressSequentially("参考 @");
  await thumbnail.waitFor();
  assert.equal(previewReads(), 2, "Reopening must reuse the cached video frame");
  assert.equal(await picker.getByRole("status").count(), 0, "The picker must not wait on the catalog");
  assert.equal(await picker.getByRole("option").count(), 2);
  const before = requests.length;
  await videoOption.click();
  await picker.waitFor({ state: "hidden" });
  const chip = editor.locator("[data-reference]");
  await chip.waitFor();
  const reference = JSON.parse(await chip.getAttribute("data-reference"));
  assert.equal(reference.assetId, nodes.video.asset.id);
  assert.equal(reference.nodeId, nodes.video.id);
  const pick = requests.slice(before);
  assert.deepEqual(
    pick.filter((path) => path.includes("/reference-catalog?")),
    [`/api/creation/projects/${projectId}/reference-catalog?nodeId=${nodes.video.id}`],
  );
  assert.deepEqual(
    pick.filter((path) => /\/assets\/[^/]+\/content$|\/canvas$/.test(path)),
    [],
    "A pick must not download the media or re-read the canvas",
  );

  // A node whose file the server reports unusable is refused as a whole.
  await page.route(`**/projects/${projectId}/reference-catalog?nodeId=*`, async (route) => {
    const response = await route.fetch();
    const rows = await response.json();
    await route.fulfill({ response, json: rows.map((row) => ({ ...row, available: false, fileAvailable: false })) });
  });
  await editor.press("End");
  await editor.pressSequentially(" @");
  await picker.getByRole("option", { name: /^海报\.png/ }).click();
  await page.getByText("所选节点尚无可用素材，整批未插入。", { exact: true }).waitFor();
  assert.equal(await editor.locator("[data-reference]").count(), 1);
  await page.unroute(`**/projects/${projectId}/reference-catalog?nodeId=*`);
  await editor.press("Escape");

  // The referenced media reaches the assistant turn with its fingerprint.
  await panel.getByRole("button", { name: "发送消息", exact: true }).click();
  const deadline = Date.now() + 15000;
  let state;
  do {
    state = await call(`/api/creation/projects/${projectId}/assistant`);
    if (state.messages.length) break;
    await new Promise((resolve) => setTimeout(resolve, 200));
  } while (Date.now() < deadline);
  const sent = state.messages[0];
  assert.ok(sent, "The message with the reference was not sent");
  assert.deepEqual(
    sent.assets.map((asset) => [asset.id, asset.fingerprint]),
    [[nodes.video.asset.id, nodes.video.asset.fingerprint]],
  );

  await page.goto(`${base}/ai-tool/ai-canvas/${largeSelection}`);
  await page.getByText("已保存到本机", { exact: true }).waitFor();
  if (!(await panel.isVisible()))
    await page.getByRole("button", { name: "与 AI 对话", exact: true }).click();
  await editor.waitFor();
  await page.locator(".cw-workspace").focus();
  await page.keyboard.press("Control+a");
  const selectedNodes = page.locator(".react-flow__node.selected");
  await selectedNodes.nth(selectionSize - 1).waitFor({ state: "attached" });
  const selectedIds = await selectedNodes.evaluateAll((elements) =>
    elements.map((element) => element.dataset.id),
  );
  assert.equal(selectedIds.length, selectionSize);
  await panel.locator("[data-pending-references]").waitFor();
  const selectionReads = requests.length;
  await editor.click();
  await panel.locator("[data-pending-references]").waitFor({ state: "hidden" });
  const insertedIds = await editor.locator("[data-reference]").evaluateAll((elements) =>
    elements.map((element) => JSON.parse(element.getAttribute("data-reference")).nodeId),
  );
  assert.deepEqual(insertedIds.sort(), selectedIds.sort());
  const catalogReads = requests.slice(selectionReads)
    .filter((path) => path.startsWith(`/api/creation/projects/${largeSelection}/reference-catalog`));
  const batches = catalogReads.map((path) => new URL(path, base).searchParams.getAll("nodeId"));
  assert.ok(batches.every((batch) => batch.length > 0 && batch.length <= 64));
  assert.deepEqual(batches.flat().sort(), selectedIds);
  assert.deepEqual(errors, []);
  console.log(JSON.stringify({
    largeSelectionInsertedWithScopedReads: true,
    pickerWithoutCatalog: true,
    nodeScopedRead: true,
    noDownloadOrCanvasRead: true,
    unusableNodeRefused: true,
    referenceSent: true,
  }));
} finally {
  await browser.close();
}
