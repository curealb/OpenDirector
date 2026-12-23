import path from "node:path";
import assert from "node:assert/strict";
import { launchBrowser } from "../engine.mjs";

const base = process.env.CREATION_WEB_URL;
const headers = { "X-OpenDirector-Request": "1", "Content-Type": "application/json" };
const read = async (path) => {
  const response = await fetch(base + "/api/" + path, { headers });
  assert.equal(response.status, 200);
  return response.json();
};
const folders = () => read("settings/folders");
const initial = await folders();
assert.match(path.basename(process.env.OPENDIRECTOR_DESKTOP_DATA), /^od-storage-/);
assert.equal(initial.OPENDIRECTOR_ROOT.current, process.env.OPENDIRECTOR_ROOT);
assert.equal(initial.HF_HOME.current, process.env.HF_HOME);
const browser = await launchBrowser();
try {
  const locale = process.env.TEST_LOCALE;
  const zh = locale === "zh-CN";
  const page = await browser.newPage({ locale, viewport: {width: 1280, height: 800} });
  page.setDefaultTimeout(12000);
  await page.addInitScript(locale => {
    localStorage.setItem("opendirector.locale.v1", locale);
    localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
    localStorage.setItem("opendirector.workspaceMode.v1", "canvas");
  }, locale);
  const projectId = crypto.randomUUID();
  const response = await fetch(base + "/api/creation/projects/" + projectId + "/commands", {
    method: "POST", headers, body: JSON.stringify({
      projectId, commandId: crypto.randomUUID(), type: "project.create", payload: { name: "Original " + locale },
    }),
  });
  assert.ok(response.ok, await response.text());
  const url = base + "/projects/" + projectId + "?creation=unified";
  await page.goto(url);
  const settings = page.locator("#settings-dialog");
  const button = (within, name) => within.getByRole("button", { name, exact: true }).first();
  async function general() {
    await button(page, zh ? "设置" : "Settings").click();
    await button(page, zh ? "模型接入" : "Model connections").click();
    await button(settings, zh ? "通用" : "General").click();
    await settings.locator(".cw-folder-path").first().waitFor();
  }
  async function choose(key, clear = false) {
    const row = settings.locator(".cw-workspace-field").nth(key === "HF_HOME" ? 1 : 0);
    const receipt = page.waitForResponse(res => res.url().endsWith("/api/settings/folders") && res.request().method() === "PUT");
    if (clear) {
      await row.locator("summary").click();
      await button(row, zh ? "清除选择" : "Clear selection").click();
    } else {
      await button(row, zh ? "选择文件夹" : "Choose folder").click();
      const picker = page.locator(".cw-folder-picker");
      await button(picker, "New disk").click();
      await picker.locator(".cw-picker-path [aria-current=location]").filter({hasText:"New disk"}).waitFor();
      await button(picker, zh ? "选择此文件夹" : "Select this folder").click();
    }
    const result = await receipt;
    if (!result.ok()) throw Error(await result.text());
    const current = (await folders())[key];
    console.log(locale, key, current.current, current.next, current.restartRequired);
    return current;
  }
  const editor = page.locator(".cw-assistant-panel [contenteditable=true]").first();
  const display = page.locator(".cw-text-display");
  const draft = "draft " + locale;
  const text = "canvas " + locale;
  async function openChat() {
    const toggle = page.locator(".cw-chat-button");
    await toggle.waitFor();
    if (await toggle.getAttribute("aria-expanded") === "false") await toggle.click();
    await editor.waitFor();
  }
  try {
    await openChat();
    await editor.fill(draft);
    await button(page, zh ? "添加文本" : "Add Text").click();
    const inline = page.locator(".cw-text-editor");
    if (!await inline.isVisible()) await display.dblclick();
    await inline.fill(text);
    await general();
    await page.route("**/api/settings/folders", route => route.fulfill({
      status: 409, json: { code: "folder_busy", detail: "Busy" },
    }), { times: 1 });
    await assert.rejects(choose("OPENDIRECTOR_ROOT"), /folder_busy/);
    await page.keyboard.press("Escape");
    await settings.locator(".cw-settings-close").click();
    assert.equal(page.url(), url);
    assert.equal((await editor.innerText()).replace(/\u200b/g, ""), draft);
    await display.filter({hasText:text}).waitFor();
    await editor.fill(draft + " edited");
    await display.dblclick();
    await inline.fill(text + " edited");
    await general();
    const model = await choose("HF_HOME");
    await settings.locator(".cw-folder-picker").waitFor({state:"detached"});
    const project = await choose("OPENDIRECTOR_ROOT");
    assert.deepEqual([model.restartRequired, project.restartRequired], [false, false]);
    assert.equal(model.cache, path.join(initial.HF_HOME.current, "New disk", "hub"));
    assert.equal(project.current, path.join(initial.OPENDIRECTOR_ROOT.current, "New disk"));
    await page.waitForURL(base + "/");
    assert.ok(!(await read("creation/projects")).projects.some(p => p.id === projectId));
    await general();
    assert.equal((await choose("HF_HOME", true)).current, initial.HF_HOME.current);
    await settings.locator(".cw-folder-path").nth(1).filter({hasText:initial.HF_HOME.current}).waitFor();
    const [, restored] = await Promise.all([
      page.waitForEvent("framenavigated", frame => frame === page.mainFrame()),
      choose("OPENDIRECTOR_ROOT", true),
    ]);
    assert.equal(restored.current, initial.OPENDIRECTOR_ROOT.current);
    assert.ok((await read("creation/projects")).projects.some(p => p.id === projectId));
    await button(page, zh ? "设置" : "Settings").waitFor();

    await page.goto(url);
    await openChat();
    assert.equal((await editor.innerText()).replace(/\u200b/g, ""), draft + " edited");
    await display.filter({hasText:text + " edited"}).waitFor();
    await button(page, zh ? "设置" : "Settings").click();
    await button(page, zh ? "模型接入" : "Model connections").click();
    await settings.getByRole("tab", {name: zh ? "本地模型" : "Local models"}).click();
    const card = settings.locator(".cw-local-card").filter({hasText:"MOSS-Image-SFT"});
    await button(card, zh ? "部署模型" : "Set up model").click();
    const space = settings.locator(".cw-local-space");
    await space.filter({hasText:/10(?:\.0+)? GiB/}).waitFor();
    const download = button(settings, zh ? "下载并启动" : "Download and start");
    assert.ok(await download.isDisabled());
    await button(settings, zh ? "更改存储位置" : "Change storage locations").click();
    await choose("OPENDIRECTOR_ROOT");
    await page.waitForURL(base + "/?setup=models");
    await space.filter({hasText:/80(?:\.0+)? GiB/}).waitFor();
    await settings.getByText(/OpenMOSS-Team\/MOSS-Image-SFT/).first().waitFor();
    assert.ok(await download.isEnabled());
    if (process.env.OPENDIRECTOR_LOCAL_EVIDENCE) {
      await page.screenshot({path:path.join(process.env.OPENDIRECTOR_LOCAL_EVIDENCE, "return-" + locale + ".png")});
    }
  } catch (error) {
    if (process.env.OPENDIRECTOR_LOCAL_EVIDENCE) await page.screenshot({path:path.join(process.env.OPENDIRECTOR_LOCAL_EVIDENCE, "folders-failure.png")});
    throw error;
  } finally {
    await page.close();
  }
} finally {
  await browser.close();
}
