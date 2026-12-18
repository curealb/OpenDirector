import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { pythonExecutable } from "../host.mjs";
import { launchBrowser } from "../engine.mjs";

const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:8019";
const DOCX_MIME =
  "application/vnd.openxmlformats-officedocument.wordprocessingml.document";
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
  assert.ok(response.ok, `${response.status} ${await response.clone().text()}`);
  return response.json();
}
async function until(read, matches, label) {
  const deadline = Date.now() + 15000;
  while (true) {
    const value = await read();
    if (matches(value)) return value;
    assert.ok(Date.now() < deadline, `${label}: ${JSON.stringify(value)}`);
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
}
function docx(line, options = {}) {
  const fixture = fileURLToPath(new URL("../../support/docx_fixture.py", import.meta.url));
  const body = "<w:p><w:r><w:t>第二场</w:t></w:r></w:p>" +
    `<w:p><w:r><w:t>老林：${line}</w:t></w:r></w:p>`;
  return execFileSync(pythonExecutable(), [fixture], {
    input: JSON.stringify({ body, ...options }),
    timeout: 5000,
  });
}

const health = await api("/creation-test-health");
assert.equal(health.isolated, true);
assert.equal(health.assistantFixture, true);
const projectId = crypto.randomUUID();
await api(`/creation/projects/${projectId}/commands`, {
  commandId: crypto.randomUUID(),
  projectId,
  type: "project.create",
  payload: { name: `Chat DOCX ${projectId.slice(0, 8)}` },
});
const good = docx("爸，回家吧。");
const decoy = docx("灯还亮着。");
const browser = await launchBrowser();
try {
  const page = await browser.newPage({ locale: "zh-CN", viewport: { width: 1440, height: 1000 } });
  await page.addInitScript((id) => {
    localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
    localStorage.setItem("opendirector.locale.v1", "zh-CN");
    localStorage.setItem("opendirector.lastUnifiedFilesystemProject", id);
  }, projectId);
  page.setDefaultTimeout(15000);
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.route(/\/assistant\/runtimes(?:\?.*)?$/, (route) =>
    route.fulfill({
      json: [
        {
          id: "default",
          label: "Default",
          group: "default",
          modelSource: "settings",
          available: true,
          status: "ready",
          modelOverride: false,
          supportsSkills: true,
        },
      ],
    }),
  );
  await page.goto(base);
  await page.getByText("已保存到本机", { exact: true }).waitFor();
  const panel = page.getByRole("complementary", { name: "AI 对话", exact: true });
  if (!(await panel.isVisible()))
    await page.getByRole("button", { name: "与 AI 对话", exact: true }).click();
  const editor = panel.getByRole("textbox", { name: "消息内容", exact: true });
  await editor.waitFor();
  const fileInput = panel.getByLabel("选择对话参考文件", { exact: true });
  assert.match(await fileInput.getAttribute("accept"), /\.docx/);
  const chips = editor.locator("[data-reference]");
  const assistantPath = `/creation/projects/${projectId}/assistant`;
  const projectPath = `/creation/projects/${projectId}`;
  await until(
    () => api(assistantPath),
    (state) => !!state.modelSelections.agent,
    "Default agent model must be saved",
  );

  const alert = panel.locator(".cw-assistant-error");
  for (const buffer of [Buffer.from("not a DOCX archive"), docx("Nested", { nested: true })]) {
    await fileInput.setInputFiles({ name: "损坏.docx", mimeType: DOCX_MIME, buffer });
    await alert.waitFor();
    assert.match(await alert.innerText(), /无法解析此文件.*另存为未加密的副本后重试/);
    assert.equal(await chips.count(), 0);
    await alert.getByRole("button", { name: "关闭助手提示", exact: true }).click();
    assert.deepEqual(await api(projectPath + "/assets"), []);
  }

  const draft = (count) => until(
    () => api(assistantPath),
    (state) => state.assets.length === count,
    `draft contains ${count} attachment(s)`,
  ).then((state) => state.assets);

  async function select(name, buffer, mimeType = DOCX_MIME) {
    await fileInput.setInputFiles({ name, mimeType, buffer });
    await chips.first().waitFor();
    assert.ok((await chips.first().innerText()).includes(name));
    return (await draft(1))[0];
  }

  async function drop(name, type, buffer) {
    await panel.evaluate(
      (element, { name, type, base64 }) => {
        const bytes = Uint8Array.from(atob(base64), (char) => char.charCodeAt(0));
        const transfer = new DataTransfer();
        transfer.items.add(new File([bytes], name, { type }));
        element.dispatchEvent(
          new DragEvent("drop", { bubbles: true, cancelable: true, dataTransfer: transfer }),
        );
      },
      { name, type, base64: buffer.toString("base64") },
    );
  }

  async function removeLast(remaining) {
    await editor.press("End");
    await editor.press("Backspace");
    await until(() => chips.count(), (count) => count === remaining, "remove last attachment");
    return draft(remaining);
  }

  async function send(asset, expected) {
    const before = await api(assistantPath);
    await editor.click();
    await editor.pressSequentially("读取本轮附件");
    await panel.getByRole("button", { name: "发送消息", exact: true }).click();
    const { messages } = await until(
      () => api(assistantPath),
      (state) =>
        state.messages.length === before.messages.length + 2 &&
        state.messages.at(-1)?.status === "complete" &&
        !state.activeTurnId,
      `read ${asset.name}`,
    );
    const sent = messages.at(-2);
    assert.equal(sent.role, "user");
    assert.deepEqual(sent.assets.map((item) => item.id), [asset.id]);
    const references = sent.content.filter((part) => part.type === "reference");
    assert.deepEqual(references.map((part) => part.assetId), [asset.id]);
    const reply = messages.at(-1).text;
    assert.ok(reply.includes(expected), reply);
    return reply;
  }

  const selected = await select("留灯.docx", good);
  await removeLast(0);
  assert.equal((await select("留灯.docx", good)).id, selected.id);
  await drop("留灯.docx", DOCX_MIME, decoy);
  await until(() => chips.count(), (count) => count === 2, "drop second DOCX");
  const [first, second] = await draft(2);
  assert.equal(first.name, "留灯.docx");
  assert.equal(second.name, first.name);
  assert.equal(first.id, selected.id);
  assert.notEqual(first.id, second.id);
  assert.notEqual(first.fingerprint, second.fingerprint);
  assert.equal((await removeLast(1))[0].id, selected.id);
  assert.doesNotMatch(await send(selected, "老林：爸，回家吧。"), /灯还亮着/);

  await drop("留灯.docx", DOCX_MIME, decoy);
  await chips.first().waitFor();
  assert.equal((await draft(1))[0].id, second.id);
  assert.doesNotMatch(await send(second, "老林：灯还亮着。"), /回家吧/);

  const table = docx("", { body: "<w:p><w:r><w:t>角色</w:t></w:r></w:p>" +
    "<w:tbl><w:tr><w:tc><w:p><w:r><w:t>左手戴旧表</w:t></w:r></w:p></w:tc></w:tr></w:tbl>" });
  await send(await select("造型.docx", table), '"afterParagraph": 1, "rows": [["左手戴旧表"]]');
  const scene = docx("", {
    body: '<w:p/><w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>第二场 夜</w:t></w:r></w:p>',
  });
  await send(await select("场次.docx", scene), '"headings": [{"level": 1, "paragraph": 2, "textLine": 2}]');
  const illustrated = docx("见下图。", { append_picture: true });
  await send(await select("插图.docx", illustrated), '"imageAnchors": [{"paragraph": 3, "textLine": 3, "contentRead": false}]');
  const utf16 = docx("UTF-16 正文可读。", { encoding: "utf-16" });
  await send(await select("utf16剧本.docx", utf16), "老林：UTF-16 正文可读。");
  const legacy = docx("CP437 附加条目可读。", { cp437_extra_without_utf8_flag: true });
  await send(await select("legacy-cp437.docx", legacy), "老林：CP437 附加条目可读。");

  assert.match(await fileInput.getAttribute("accept"), /\.xlsx/);
  const name = "留灯.XLSX";
  const type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
  const fixture = fileURLToPath(new URL("../../support/xlsx_fixture.py", import.meta.url));
  const sheet = (seconds) => execFileSync(pythonExecutable(), [fixture], {
    input: '<row r="12"><c r="B12" t="s"><v>0</v></c><c r="H12"><v>' + seconds + "</v></c></row>",
    timeout: 5000,
  });
  const original = await select(name, sheet(4), type);
  const revised = sheet(8);
  await drop(name, type, revised);
  const [, revision] = await draft(2);
  assert.notEqual(original.id, revision.id);
  assert.equal((await removeLast(1))[0].id, original.id);
  await fileInput.setInputFiles({ name: "损坏.xlsx", mimeType: type, buffer: good });
  await alert.waitFor();
  assert.match(await alert.innerText(), /无法读取此工作簿.*未加密/);
  await alert.getByRole("button", { name: "关闭助手提示", exact: true }).click();
  assert.equal((await draft(1))[0].id, original.id);
  const reply = await send(original, '"B12": "07"');
  assert.match(reply, /"H12": 4/);
  assert.doesNotMatch(reply, /时长图/);
  await drop(name, type, revised);
  assert.equal((await draft(1))[0].id, revision.id);
  await send(revision, '"H12": 8');

  assert.match(await fileInput.getAttribute("accept"), /\.csv/);
  const csv = "声音.CSV";
  const sounds = (note) => Buffer.from("\uFEFF编号,起,止,备注\nS01,01,03,\nS02,04,04,\nS03,07,07," + note);
  const sound = await select(csv, sounds("按拍摄本原句，不能加速"), "text/csv");
  assert.equal(sound.type, "text/csv");
  const update = sounds("保留停顿");
  await drop(csv, "application/vnd.ms-excel", update);
  const [, changed] = await draft(2);
  assert.notEqual(changed.id, sound.id);
  assert.equal((await removeLast(1))[0].id, sound.id);
  await fileInput.setInputFiles({ name: csv, mimeType: "text/csv", buffer: sounds('"未闭合') });
  await alert.waitFor();
  assert.match(await alert.innerText(), /引号是否成对/);
  await alert.getByRole("button", { name: "关闭助手提示", exact: true }).click();
  await send(sound, '"startLine": 4, "endLine": 4, "fields": ["S03", "07", "07", "按拍摄本原句，不能加速"]');
  await drop(csv, "", update);
  assert.equal((await draft(1))[0].id, changed.id);
  await send(changed, "保留停顿");

  const project = await api(projectPath);
  assert.equal(project.canvasItems.length, 0, "chat document uploads do not create canvas items");
  assert.equal(project.editorDocuments.length, 0, "chat document uploads do not create timelines");
  assert.equal(project.jobs.length, 0, "chat document uploads do not create media tasks");
  assert.deepEqual(errors, []);
  console.log(
    JSON.stringify({
      selectedAndDroppedDocx: true,
      selectedAndDroppedXlsx: true,
      selectedAndDroppedCsv: true,
      removableBeforeSend: true,
      sameNameDistinctFingerprints: true,
      turnReferencesUseSelectedAsset: true,
      canvasTimelineJobsUnchanged: true,
      corruptLocalizedRejected: true,
      nestedOverrideRejected: true,
      rejectedUploadsLeaveNoAsset: true,
      utf16Readable: true,
      cp437ExtraEntryReadable: true,
    }),
  );
} finally {
  await browser.close();
}
