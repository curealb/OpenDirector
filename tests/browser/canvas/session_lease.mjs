/** Persistent editing ownership and explicit takeover in two windows. */
import assert from "node:assert/strict";
import { launchBrowser } from "../engine.mjs";

const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
const api = process.env.CREATION_API_URL ?? "http://127.0.0.1:8019";
const headers = { "X-OpenDirector-Request": "1", "Content-Type": "application/json" };
async function call(path, body) {
  const response = await fetch(api + path, { headers, ...(body ? { method: "POST", body: JSON.stringify(body) } : {}) });
  assert.ok(response.ok, await response.clone().text());
  return response.json();
}
assert.equal((await call("/api/creation-test-health")).isolated, true);
const saved = { "zh-CN": "已保存到本机", "en-US": "Saved on this device" };

const browser = await launchBrowser();
try {
  for (const locale of ["en-US", "zh-CN"]) {
    const id = crypto.randomUUID();
    await call(`/api/creation/projects/${id}/commands`, { projectId: id, commandId: crypto.randomUUID(),
      type: "project.create", payload: { name: `Session lease ${locale} ${id.slice(0, 8)}` } });
    const otherId = crypto.randomUUID();
    const otherName = `Other project ${locale} ${otherId.slice(0, 8)}`;
    await call(`/api/creation/projects/${otherId}/commands`, { projectId: otherId, commandId: crypto.randomUUID(),
      type: "project.create", payload: { name: otherName } });
    const url = `${base}/projects/${id}`;
    const context = await browser.newContext({ locale, viewport: { width: 1280, height: 800 } });
    await context.addInitScript((value) => {
      localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
      localStorage.setItem("opendirector.locale.v1", value);
      localStorage.setItem("opendirector.theme.v1", value === "en-US" ? "dark" : "light");
    }, locale);
    const page = await context.newPage();
    page.setDefaultTimeout(20000);
    const openStatuses = [];
    const polls = [];
    context.on("request", request => {
      if ((request.method() === "PUT" && request.url().includes("/sessions/")) ||
          (request.method() === "GET" && request.url().endsWith("/edit-session"))) polls.push(request.url());
    });
    page.on("console", (m) => { if (process.env.DEBUG && m.type() === "error") console.log("console:", m.text()); });
    page.on("response", (response) => {
      if (process.env.DEBUG && response.url().includes("/api/creation/") && !response.url().includes("/assets/")) console.log(response.request().method(), response.status(), response.url().slice(-60));
      if (response.url().includes("/open-canvas")) openStatuses.push(response.status());
    });
    await page.goto(url);
    await page.getByText(saved[locale], { exact: true }).waitFor({ state: "attached" });

    const session = await page.evaluate(() => sessionStorage.getItem("opendirector.session.v1"));
    const started = Date.now();
    await page.reload();
    await page.getByText(saved[locale], { exact: true }).waitFor({ state: "attached" });
    assert.equal(await page.evaluate(() => sessionStorage.getItem("opendirector.session.v1")), session);
    const elapsed = Date.now() - started;
    assert.ok(elapsed < 15000, `reload reopened after ${elapsed} ms`);
    assert.deepEqual(openStatuses.filter((status) => status === 409), [], `${locale}: reload must not be refused`);

    const copy = locale === "zh-CN" ? {
      open: "在新标签页打开", removed: "打开预览窗口", request: "在此编辑",
      mode: "预览模式",
    } : {
      open: "Open in new tab", removed: "Open preview window", request: "Edit in this window",
      mode: "Preview mode",
    };

    assert.equal(await page.getByText(copy.removed, { exact: true }).count(), 0);
    const picker = page.locator(".cw-project-chevron");
    const editable = '[data-testid="canvas-workspace"][data-edit-mode="edit"]';
    await picker.click();
    const otherRow = page.locator(".cw-project-row").filter({ hasText: otherName });
    await otherRow.hover();
    const [otherProject] = await Promise.all([
      context.waitForEvent("page"),
      otherRow.getByTitle(copy.open, { exact: true }).click(),
    ]);
    otherProject.setDefaultTimeout(20000);
    await otherProject.locator(editable).getByRole("button", { name: otherName, exact: true }).waitFor();
    assert.equal(otherProject.url(), `${base}/projects/${otherId}`);
    assert.equal(page.url(), url);
    assert.notEqual(await otherProject.evaluate(() => sessionStorage.getItem("opendirector.session.v1")), session);
    await page.reload();
    await page.locator(editable).getByText(saved[locale], { exact: true }).waitFor({ state: "attached" });
    assert.equal(page.url(), url);
    await otherProject.locator(editable).getByRole("button", { name: otherName, exact: true }).waitFor();
    await otherProject.close();

    await page.locator(".cw-project-chevron").click();
    const row = page.locator(".cw-project-row").filter({ has: page.locator('[aria-checked="true"]') });
    await row.hover();
    const popup = context.waitForEvent("page", { timeout: 20000 });
    await row.getByTitle(copy.open, { exact: true }).click();
    const other = await popup;
    await page.keyboard.press("Escape");
    other.setDefaultTimeout(20000);
    const preview = other.locator('[data-testid="canvas-workspace"][data-edit-mode="preview"]');
    await preview.getByText(copy.mode, { exact: true }).waitFor();
    assert.equal(other.url(), url);
    assert.equal(await preview.getByText(copy.removed, { exact: true }).count(), 0);
    const requestButton = preview.getByRole("button", { name: copy.request });
    const colors = await requestButton.evaluate((button) => {
      const style = getComputedStyle(button);
      const probe = document.createElement("span");
      button.append(probe);
      const resolve = (token) => {
        probe.style.color = style.getPropertyValue(token);
        return getComputedStyle(probe).color;
      };
      const result = [
        resolve("--cw-control-accent"),
        resolve("--cw-control-on-accent"),
        resolve("--cw-control-accent-hover"),
      ];
      probe.remove();
      return result;
    });
    const [accent, foreground, hover] = colors;
    const buttonColors = () => requestButton.evaluate((button) => {
      const style = getComputedStyle(button);
      return [style.backgroundColor, style.borderTopColor, style.color];
    });
    assert.deepEqual(await buttonColors(), [accent, accent, foreground]);
    await requestButton.hover();
    await requestButton.evaluate((button) => Promise.all(button.getAnimations().map((animation) => animation.finished)));
    assert.deepEqual(await buttonColors(), [hover, hover, foreground]);
    await other.mouse.move(0, 0);
    await requestButton.focus();
    await other.keyboard.press("Shift+Tab");
    await other.keyboard.press("Tab");
    assert.equal(await requestButton.evaluate((button) =>
      button.matches(":focus-visible") && getComputedStyle(button).outlineColor), accent);

    const oldSession = await page.evaluate(() => sessionStorage.getItem("opendirector.session.v1"));
    const itemId = crypto.randomUUID(), specId = crypto.randomUUID();
    const issue = (session, type, payload, expectedVersions = []) => fetch(
      `${api}/api/creation/projects/${id}/commands`, {
        method: "POST",
        headers: { ...headers, "X-OpenDirector-Session": session },
        body: JSON.stringify({ projectId: id, commandId: crypto.randomUUID(), type, payload, expectedVersions }),
      });
    const batch = await issue(oldSession, "creation.batch", { operations: [
      { type: "generationSpec.create", payload: { spec: { id: specId, projectId: id, kind: "text", purpose: "draft" } } },
      { type: "canvas.show", payload: { item: { id: itemId, projectId: id, kind: "text", title: "Synced from A",
        position: { x: 200, y: 100 }, binding: { role: "empty", draftSpec: { id: specId } } } } },
    ] });
    const batchBody = await batch.json();
    assert.ok(batch.ok && batchBody.status === "applied", JSON.stringify(batchBody));
    const previewTitle = preview.locator(".cw-node-title").filter({ hasText: "Synced from A" });
    await previewTitle.waitFor();
    await previewTitle.dblclick();
    assert.equal(await preview.locator(".cw-node-title-input").count(), 0);
    await other.getByTestId("canvas-workspace").evaluate((element) => {
      element.dataset.handoffProbe = "same-workspace";
    });
    await page.locator(".cw-node-title").filter({ hasText: "Synced from A" }).waitFor();
    await page.evaluate(async (projectId) => {
      const { workspaceProjection } = await import("/src/backend/workspace.ts");
      const { rebaseCanvasDocument } = await import("/src/backend/canvasRebase.ts");
      const { setPendingRebase } = await import("/src/features/canvas/workspace/canvasConflictStore.ts");
      const remote = workspaceProjection(projectId).baseline;
      const renamed = title => ({ ...remote, nodes: remote.nodes.map(n => ({ ...n, data: { ...n.data, title } })) });
      setPendingRebase({ projectId, rebased: rebaseCanvasDocument(renamed("Base"), renamed("Local"), remote) });
    }, id);
    const dialog = page.locator("dialog.cw-conflicts[open]");
    const choices = dialog.getByRole("radio");
    const apply = dialog.getByRole("button");
    const release = Promise.withResolvers();
    const canvas = `**/creation/projects/${id}/canvas`;
    await page.route(canvas, async route => {
      await release.promise;
      await route.abort();
    }, { times: 1 });
    await choices.first().check();
    try {
      await Promise.all([page.waitForRequest(canvas), apply.click()]);
      assert.ok(await choices.first().isDisabled());
      assert.ok(await choices.last().isDisabled());
      assert.ok(await apply.isDisabled());
    } finally {
      release.resolve();
    }
    await dialog.getByRole("alert").waitFor();
    assert.ok(await choices.first().isChecked());
    await choices.last().check();
    await apply.click();
    await dialog.waitFor({ state: "hidden" });
    await page.locator(".cw-node-title").filter({ hasText: "Synced from A" }).dblclick();
    const title = page.locator(".cw-node-title-input");
    await title.fill("Renamed in A");
    await title.press("Enter");
    await preview.getByText("Renamed in A", { exact: true }).waitFor();

    await preview.getByRole("button", { name: copy.request }).click();
    const oldPreview = page.locator('[data-testid="canvas-workspace"][data-edit-mode="preview"]');
    await oldPreview.getByText(copy.mode, { exact: true }).waitFor();
    const newEditor = other.locator('[data-testid="canvas-workspace"][data-edit-mode="edit"]');
    await newEditor.waitFor();
    assert.equal(await newEditor.getAttribute("data-handoff-probe"), "same-workspace");

    const newSession = await other.evaluate(() => sessionStorage.getItem("opendirector.session.v1"));
    const payload = { itemId, title: "Synced from B" };
    const updated = await call(`/api/creation/projects/${id}`);
    const revision = updated.canvasItems.find((item) => item.id === itemId).revision;
    const basis = [{ objectType: "canvas_item", id: itemId, revision }];
    const late = await issue(oldSession, "canvas.update", payload, basis);
    assert.equal(late.status, 409);
    assert.equal((await late.json()).code, "session_expired");
    const edit = await issue(newSession, "canvas.update", payload, basis);
    const editBody = await edit.json();
    assert.ok(edit.ok && editBody.status === "applied", JSON.stringify(editBody));
    await oldPreview.getByText("Synced from B", { exact: true }).waitFor();

    await oldPreview.getByRole("button", { name: copy.request }).click();
    await page.locator('[data-testid="canvas-workspace"][data-edit-mode="edit"]').waitFor();
    await newEditor.waitFor({ state: "hidden" });
    assert.deepEqual(polls, []);
    const reacquired = await page.evaluate(() => sessionStorage.getItem("opendirector.session.v1"));
    assert.notEqual(reacquired, oldSession);
    const current = await call(`/api/creation/projects/${id}`);
    const currentBasis = [{ objectType: "canvas_item", id: itemId,
      revision: current.canvasItems.find((item) => item.id === itemId).revision }];
    const stale = await issue(oldSession, "canvas.update", { itemId, title: "Stale A" }, currentBasis);
    assert.equal(stale.status, 409);
    assert.equal((await stale.json()).code, "session_expired");
    const delayed = Promise.withResolvers();
    const captured = Promise.withResolvers();
    await page.route("**/edit-session", async route => {
      const response = await route.fetch();
      captured.resolve(await response.json());
      await delayed.promise;
      await route.fulfill({ response });
    });
    await page.route(`**/sessions/${reacquired}`, async route => {
      await captured.promise;
      await route.continue();
    });
    const released = page.waitForResponse(response => response.request().method() === "DELETE"
      && response.url().endsWith(`/sessions/${reacquired}`));
    await page.evaluate(() => {
      for (const type of ["pagehide", "pageshow"])
        window.dispatchEvent(new PageTransitionEvent(type, { persisted: true }));
    });
    assert.ok((await released).ok());
    assert.deepEqual(await captured.promise, { mode: "edit" });
    await oldPreview.getByText(copy.mode, { exact: true }).waitFor();
    await oldPreview.evaluate(element => {
      const observer = new MutationObserver(() => { element.dataset.modeChanged = "true"; });
      observer.observe(element, { attributes: true, attributeFilter: ["data-edit-mode"] });
    });
    const read = page.waitForResponse(response => response.url().endsWith("/edit-session"));
    delayed.resolve();
    await (await read).finished();
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    assert.equal(await page.getByTestId("canvas-workspace").getAttribute("data-mode-changed"), null);
    assert.equal(await page.getByTestId("canvas-workspace").getAttribute("data-edit-mode"), "preview");
    console.log(`PASS ${locale}: reload, live preview, direct takeover and stale write protection`);
    await context.close();
  }
} finally {
  await browser.close();
}
