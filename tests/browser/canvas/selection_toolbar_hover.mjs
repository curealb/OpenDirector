/** Isolated fixture only: pointing at a labelled toolbar action opens its menu without a click. */
import assert from "node:assert/strict";
import { launchBrowser } from "../engine.mjs";

const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
const headers = { "X-OpenDirector-Request": "1" };
const health = await fetch(`${base}/api/creation-test-health`, { headers });
assert.ok(health.ok && (await health.json()).isolated, "Requires an isolated creation API");

const browser = await launchBrowser();
try {
  const page = await browser.newPage({ locale: "en-US", viewport: { width: 1440, height: 900 } });
  await page.addInitScript(() => {
    try { localStorage.setItem("opendirector.modelSetup.v1", "dismissed"); } catch {}
  });
  page.setDefaultTimeout(20000);
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));

  const seed = await browser.newPage({ locale: "en-US" });
  await seed.route((url) => url.pathname === "/", (route) =>
    route.fulfill({ contentType: "text/html", body: "<html><body></body></html>" }));
  await seed.goto(`${base}/`);
  const fixture = await seed.evaluate(async () => {
    const { createDocument, createNode } = await import("/src/features/providers/model.ts");
    const { importWorkspaceDocument } = await import("/src/backend/workspace.ts");
    const { releaseBackendProject } = await import("/src/backend/projects.ts");
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 96;
    const context = canvas.getContext("2d");
    context.fillStyle = "hsl(210,60%,45%)";
    context.fillRect(0, 0, 96, 96);
    const doc = createDocument(`Hover ${crypto.randomUUID().slice(0, 8)}`);
    const node = createNode("image", { x: 200, y: 160 }, {
      title: "Hover target", mediaRole: "asset", src: canvas.toDataURL("image/png"),
      mimeType: "image/png", assetState: "ready",
    });
    doc.nodes = [node];
    const saved = await importWorkspaceDocument(doc);
    await releaseBackendProject();
    return { id: saved.id, node: node.id };
  });
  await seed.close();

  await page.goto(`${base}/ai-tool/ai-canvas/${fixture.id}`);
  await page.waitForFunction(() => {
    const workspace = document.querySelector(".cw-workspace");
    return workspace?.getAttribute("aria-busy") === "false" && !workspace.inert;
  });
  const node = page.locator(`.react-flow__node[data-id="${fixture.node}"]`);
  await node.waitFor();
  await node.click();

  const toolbar = page.getByRole("toolbar", { name: "Node actions" });
  await toolbar.waitFor();
  const label = toolbar.getByRole("button", { name: "Marketing tools", exact: true });
  await label.waitFor();
  const menu = page.getByRole("menu");
  assert.equal(await menu.count(), 0, "the menu must start closed");

  // Pointing at the label opens it; the toolbar keeps focus so hover never steals it.
  await label.hover();
  await menu.waitFor({ timeout: 4000 });
  await menu.getByRole("menuitem").first().waitFor();
  assert.equal(
    await label.evaluate((element) => document.activeElement === element),
    false,
    "a hover-opened menu must not focus the label",
  );
  assert.equal(
    await menu.evaluate((element) => element.contains(document.activeElement)),
    false,
    "a hover-opened menu must not steal focus into its first item",
  );

  // Moving the pointer from the label into the menu keeps it open.
  const first = menu.getByRole("menuitem").first();
  const box = await first.boundingBox();
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2, { steps: 12 });
  await page.waitForTimeout(400);
  assert.equal(await menu.count(), 1, "moving into the menu must not close it");

  // Leaving both closes it again.
  await page.mouse.move(60, 700, { steps: 12 });
  await menu.waitFor({ state: "detached", timeout: 4000 });

  // A click still opens it and focuses the first item, as before.
  await label.click();
  await menu.waitFor();
  assert.equal(
    await menu.evaluate((element) => element.contains(document.activeElement)),
    true,
    "a clicked menu keeps focusing its first item",
  );
  await page.keyboard.press("Escape");
  await menu.waitFor({ state: "detached", timeout: 4000 });
  assert.deepEqual(errors, []);
  console.log("Selection toolbar opens on hover without stealing focus and still opens on click");
} finally {
  await browser.close();
}
