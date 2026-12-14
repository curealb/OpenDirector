import assert from "node:assert/strict";
import { launchBrowser } from "../engine.mjs";

const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
const api = process.env.CREATION_API_URL ?? "http://127.0.0.1:8019";
const headers = { "X-OpenDirector-Request": "1", "Content-Type": "application/json" };
const modifier = process.platform === "darwin" ? "Meta" : "Control";
const pasteShortcut = modifier === "Meta" ? "⌘V" : "Ctrl+V";

const health = await fetch(api + "/api/creation-test-health", { headers });
assert.equal((await health.json()).isolated, true);

const browser = await launchBrowser();
try {
  for (const language of [
    { locale: "en-US", saved: "Saved on this device", files: "Choose local asset files", paste: /^Paste/, shortcutHint: `Use ${pasteShortcut} to paste from the clipboard.`, largeTextHint: "The clipboard text exceeds the text node size limit." },
    { locale: "zh-CN", saved: "已保存到本机", files: "选择本地素材文件", paste: /^粘贴/, shortcutHint: `请按 ${pasteShortcut} 从剪贴板粘贴。`, largeTextHint: "剪贴板内容超出文本节点长度上限。" },
  ]) {
    const projectId = crypto.randomUUID();
    const created = await fetch(api + `/api/creation/projects/${projectId}/commands`, {
      method: "POST",
      headers,
      body: JSON.stringify({
        projectId, commandId: crypto.randomUUID(), type: "project.create",
        payload: { name: `Clipboard ${language.locale} ${projectId}` },
      }),
    });
    assert.ok(created.ok, await created.text());
    const context = await browser.newContext({
      locale: language.locale,
      viewport: { width: 1500, height: 1000 },
    });
    await context.grantPermissions(["clipboard-read", "clipboard-write"], { origin: base });
    const page = await context.newPage();
    await page.addInitScript(() => {
      localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
    });
    await page.goto(`${base}/ai-tool/ai-canvas/${projectId}`);
    const saved = () => page.getByText(language.saved, { exact: true }).waitFor();
    await saved();

    const workspace = page.locator(".cw-workspace");
    const nodes = page.locator(".react-flow__node");
    const image = nodes.locator("img.cw-image-preview");
    const png = await page.evaluate(() => {
      const canvas = document.createElement("canvas");
      canvas.width = canvas.height = 32;
      canvas.getContext("2d").fillRect(0, 0, 32, 32);
      return canvas.toDataURL().split(",")[1];
    });
    await page.getByLabel(language.files, { exact: true }).setInputFiles({
      name: "copied-image.png", mimeType: "image/png", buffer: Buffer.from(png, "base64"),
    });
    await image.waitFor();
    await saved();
    await workspace.focus();
    await page.keyboard.press(`${modifier}+a`);
    await page.keyboard.press(`${modifier}+c`);

    const external = `External clipboard ${language.locale}`;
    const input = page.locator("#source-clipboard-text");
    await page.evaluate((value) => {
      const field = document.createElement("textarea");
      field.id = "source-clipboard-text";
      field.value = value;
      document.body.append(field);
      field.select();
    }, external);
    await page.keyboard.press(`${modifier}+c`);
    assert.equal(await page.evaluate(() => navigator.clipboard.readText()), external);
    await workspace.focus();
    await page.keyboard.press(`${modifier}+v`);
    const textNode = nodes.filter({ hasText: external });
    await textNode.waitFor({ timeout: 5000 });
    assert.equal(await image.count(), 1, "the old canvas copy must not replace external clipboard data");

    await page.evaluate(() => navigator.clipboard.writeText("clipboard probe"));
    await workspace.focus();
    await page.keyboard.press(`${modifier}+c`);
    assert.equal(await page.evaluate(() => navigator.clipboard.readText()), external);
    await input.focus();
    await input.fill("");
    await page.keyboard.press(`${modifier}+v`);
    assert.equal(await input.inputValue(), external);
    assert.equal(await textNode.count(), 1, "pasting into an input must not add a canvas node");
    await input.evaluate((field) => field.remove());

    await workspace.focus();
    await page.keyboard.press(`${modifier}+x`);
    await textNode.waitFor({ state: "detached" });
    await page.keyboard.press(`${modifier}+v`);
    await textNode.waitFor();

    const mixed = `New text copied from a rich editor ${language.locale}`;
    await page.evaluate(async (text) => {
      const [item] = await navigator.clipboard.read();
      const canvasHtml = await (await item.getType("text/html")).text();
      await navigator.clipboard.write([new ClipboardItem({
        "text/html": new Blob([`${canvasHtml}<p>${text}</p>`], { type: "text/html" }),
        "text/plain": new Blob([text], { type: "text/plain" }),
      })]);
    }, mixed);
    await workspace.focus();
    await page.keyboard.press(`${modifier}+v`);
    await nodes.filter({ hasText: mixed }).waitFor();
    assert.equal(await textNode.count(), 1, "mixed HTML must not revive an older canvas copy");

    const menuText = `Paste from menu ${language.locale}`;
    await page.evaluate((value) => navigator.clipboard.writeText(value), menuText);
    await page.locator(".react-flow__pane").click({ button: "right", position: { x: 800, y: 220 } });
    await page.getByRole("menuitem", { name: language.paste }).click();
    await nodes.filter({ hasText: menuText }).waitFor();

    await page.evaluate(async (base64) => {
      const bytes = Uint8Array.from(atob(base64), (char) => char.charCodeAt(0));
      await navigator.clipboard.write([new ClipboardItem({
        "image/png": new Blob([bytes], { type: "image/png" }),
      })]);
    }, png);
    await workspace.focus();
    await page.keyboard.press(`${modifier}+v`);
    await image.nth(1).waitFor();
    await page.evaluate(async (base64) => {
      const html = `<img src="data:image/png;base64,${base64}">`;
      await navigator.clipboard.write([new ClipboardItem({
        "text/html": new Blob([html], { type: "text/html" }),
      })]);
    }, png);
    await workspace.focus();
    await page.keyboard.press(`${modifier}+v`);
    await image.nth(2).waitFor();
    await saved();
    await page.reload();
    await saved();
    await nodes.filter({ hasText: menuText }).waitFor();
    await nodes.filter({ hasText: external }).waitFor();
    await image.nth(2).waitFor();

    const nodeCount = await nodes.count();
    let saveRequests = 0;
    const recordSave = (request) => {
      if (request.method() === "POST" && new URL(request.url()).pathname.endsWith("/commands"))
        saveRequests++;
    };
    page.on("request", recordSave);
    await page.evaluate(() => navigator.clipboard.writeText("界".repeat(350_000)));
    await workspace.focus();
    await page.keyboard.press(`${modifier}+v`);
    await page.getByText(language.largeTextHint, { exact: true }).first().waitFor({ timeout: 5000 });
    assert.equal(await nodes.count(), nodeCount);
    assert.equal(saveRequests, 0);
    page.off("request", recordSave);

    await page.evaluate(() => {
      Object.defineProperty(navigator.clipboard, "read", {
        value: () => Promise.reject(new DOMException("Clipboard access denied", "NotAllowedError")),
      });
    });
    await page.locator(".react-flow__pane").click({ button: "right", position: { x: 800, y: 220 } });
    await page.getByRole("menuitem", { name: language.paste }).click();
    await page.getByText(language.shortcutHint, { exact: true }).first().waitFor();
    await context.close();
  }
  console.log("PASS system clipboard: external text and images, canvas cut, native text editing and menu paste in both locales");
} finally {
  await browser.close();
}
