import assert from "node:assert/strict";
import { launchBrowser } from "../engine.mjs";

const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
const browser = await launchBrowser();
try {
  const context = await browser.newContext({ locale: "en-US" });
  const fixture = `${base}/clipboard-order-fixture`;
  await context.route(fixture, (route) => route.fulfill({ contentType: "text/html", body: "<!doctype html>" }));
  const openTab = async () => {
    const page = await context.newPage();
    await page.goto(fixture);
    await page.evaluate(async () => {
      const clipboard = await import("/src/features/canvas/sharedCanvasClipboard.ts");
      const { createNode } = await import("/src/features/providers/model.ts");
      window.copyNode = (id, text, blobs = new Map()) => clipboard.writeSharedCanvasClipboard({
        id,
        fragment: { nodes: [createNode("text", undefined, { text })], edges: [] },
        media: { projectId: "source", blobs, sources: new Map(), registered: new Map() },
      });
      window.readCopiedText = async (id) => (
        await clipboard.readSharedCanvasClipboard(id)
      )?.fragment.nodes[0].data.text ?? null;
    });
    return page;
  };
  const slow = await openTab();
  const fast = await openTab();
  const target = await openTab();
  await slow.evaluate(() => {
    const pending = new Promise((resolve) => {
      window.finishMediaRead = () => resolve(new Blob(["original"]));
    });
    window.slowCopy = window.copyNode("old-copy", "Older selection", new Map([["blob:slow", pending]]));
  });
  let timer;
  try {
    const pasting = (async () => {
      await fast.evaluate(() => window.copyNode("new-copy", "Newer selection"));
      return target.evaluate(() => window.readCopiedText("new-copy"));
    })();
    const deadline = new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error("A newer copy waited for the earlier media read")), 5000);
    });
    assert.equal(await Promise.race([pasting, deadline]), "Newer selection");
  } finally {
    clearTimeout(timer);
    await slow.evaluate(() => { window.finishMediaRead(); });
    await slow.evaluate(() => window.slowCopy);
  }
  assert.equal(await target.evaluate(() => window.readCopiedText("new-copy")), "Newer selection");
  assert.equal(await target.evaluate(() => window.readCopiedText("old-copy")), null);
  console.log("PASS clipboard order: a newer tab can copy and paste while earlier media is still loading");
} finally {
  await browser.close();
}
