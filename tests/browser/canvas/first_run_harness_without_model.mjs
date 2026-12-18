import assert from "node:assert/strict";
import { launchBrowser } from "../engine.mjs";

const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
const headers = { "X-OpenDirector-Request": "1", "Content-Type": "application/json" };
const health = await fetch(base + "/api/creation-test-health", { headers });
assert.ok(health.ok && (await health.json()).isolated, "Requires an isolated creation API");

const projectId = crypto.randomUUID();
const projectPath = `/api/creation/projects/${projectId}`;
const create = await fetch(base + projectPath + "/commands", {
  method: "POST",
  headers,
  body: JSON.stringify({
    projectId,
    commandId: crypto.randomUUID(),
    type: "project.create",
    payload: { name: `First-run harness ${projectId.slice(0, 8)}` },
  }),
});
assert.ok(create.ok, await create.text());

const browser = await launchBrowser();
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  await page.addInitScript(() => {
    if (localStorage.getItem("opendirector.locale.v1") === null)
      localStorage.setItem("opendirector.locale.v1", "en-US");
  });
  page.setDefaultTimeout(15000);

  const codex = {
    id: "codex",
    label: "Codex",
    group: "harness",
    modelSource: "cli",
    modelOverride: true,
    available: true,
    status: "ready",
  };
  const claude = { ...codex, id: "claude", label: "Claude Code", status: "needs_login" };
  await page.route(/\/assistant\/runtimes\/(codex|claude)\/status$/, (route) =>
    route.fulfill({ json: route.request().url().includes("codex") ? codex : claude }));
  await page.route(/\/assistant\/runtimes\?probe=false$/, (route) =>
    route.fulfill({ json: [codex, claude] }));
  await page.route("**/assistant/runtimes/default/status", (route) =>
    route.fulfill({
      json: { ...codex, id: "default", label: "Default", group: "default", modelSource: "settings", modelOverride: false },
    }));
  await page.route(/\/api\/model-configs$/, async (route) => {
    const response = await route.fetch();
    const configs = await response.json();
    await route.fulfill({ response, json: configs.filter((item) => item.kind !== "agent") });
  });

  const url = `${base}/ai-tool/ai-canvas/${projectId}`;
  const welcome = page.locator("dialog.cw-welcome");
  await page.goto(`${url}?setup=welcome`, { waitUntil: "domcontentloaded" });
  await welcome.waitFor({ timeout: 30000 });
  await welcome.getByRole("button", { name: "Get started" }).click();
  await welcome.getByRole("button", { name: "Use an existing harness", exact: true }).click();
  const codexRow = welcome.getByRole("button", { name: /^Codex/ });
  await codexRow.waitFor();
  assert.doesNotMatch(
    (await codexRow.innerText()).replace(/\s+/g, " "),
    /needs a language model/,
    "A ready CLI harness must not be marked as needing an in-app language model",
  );
  await codexRow.click();
  await welcome.getByRole("heading", { name: "Choose how to create", exact: true }).waitFor();
  assert.equal(await welcome.getByRole("searchbox", { name: "Search language models" }).count(), 0);

  const assistant = await page.request.get(base + projectPath + "/assistant", { headers });
  assert.ok(assistant.ok(), await assistant.text());
  const draft = await assistant.json();
  assert.equal(draft.runtime, "codex");
  assert.equal(draft.modelSelections.agent, undefined);
} finally {
  await browser.close();
}
