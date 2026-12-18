import assert from "node:assert/strict";
import { mkdir, writeFile } from "node:fs/promises";
const { chromium } = await import(
  process.env.PLAYWRIGHT_MODULE ?? "playwright-core"
);
const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
const out =
  process.env.CREATION_ARTIFACT_DIR ??
  "output/playwright/canvas-position-space";
await mkdir(out, { recursive: true });
const session = crypto.randomUUID();
const headers = {
  "X-OpenDirector-Session": session,
  "X-OpenDirector-Request": "1",
  "Content-Type": "application/json",
};
async function request(path, body) {
  const r = await fetch(base + path, {
    headers,
    ...(body ? { method: "POST", body: JSON.stringify(body) } : {}),
  });
  const data = await r.json();
  assert.ok(
    r.ok || (r.status === 409 && data.status === "rejected"),
    JSON.stringify(data),
  );
  return data;
}
const browser = await chromium.launch({
  headless: true,
  ...(process.env.CHROMIUM_PATH
    ? { executablePath: process.env.CHROMIUM_PATH }
    : {}),
});
const context = await browser.newContext({
  viewport: { width: 1600, height: 1100 },
  ...(process.env.CREATION_RECORD_VIDEO
    ? { recordVideo: { dir: out, size: { width: 1600, height: 1100 } } }
    : {}),
});
const page = await context.newPage();
page.setDefaultTimeout(15000);
await page.addInitScript((session) => {
  sessionStorage.setItem("opendirector.session.v1", session);
  localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
  if (!localStorage.getItem("opendirector.locale.v1"))
    localStorage.setItem("opendirector.locale.v1", "zh-CN");
}, session);
const receipts = [];
try {
  assert.equal((await request("/api/creation-test-health")).isolated, true);
  for (const locale of ["zh-CN", "en-US"]) {
    headers["Accept-Language"] = locale;
    const pid = crypto.randomUUID(),
      gid = crypto.randomUUID(),
      image = crypto.randomUUID(),
      video = crypto.randomUUID();
    const path = "/api/creation/projects/" + pid;
    const command = async (type, payload) =>
      request(path + "/commands", {
        commandId: crypto.randomUUID(),
        projectId: pid,
        type,
        payload,
      });
    await command("project.create", {
      name: `Grouped creation ${locale} ${pid.slice(0, 8)}`,
    });
    await request(path + "/open", {});
    await command("canvas.show", {
      item: {
        id: gid,
        projectId: pid,
        kind: "group",
        title: "Coordinate group",
        position: { x: 400, y: 300 },
        width: 1000,
        height: 550,
      },
    });
    const badSpec = crypto.randomUUID();
    const unlabelled = await command("canvas.createGeneration", {
      spec: {
        id: badSpec,
        projectId: pid,
        kind: "image",
        purpose: "generation",
      },
      item: {
        id: crypto.randomUUID(),
        projectId: pid,
        kind: "image",
        parentId: gid,
        position: { x: 50, y: 50 },
        binding: { role: "generation", objectRef: { id: badSpec } },
      },
    });
    assert.equal(unlabelled.status, "rejected");
    assert.equal(unlabelled.issues[0].code, "canvas_position_space_required");
    assert.match(
      unlabelled.issues[0].message,
      locale === "zh-CN" ? /新建分组/ : /Specify canvas or parent/,
    );
    receipts.push(unlabelled);
    for (const [kind, id, space, position] of [
      ["image", image, "parent", { x: 50, y: 50 }],
      ["video", video, "canvas", { x: 830, y: 350 }],
    ]) {
      const specid = crypto.randomUUID();
      const r = await command("canvas.createGeneration", {
        positionSpace: space,
        spec: { id: specid, projectId: pid, kind, purpose: "generation" },
        item: {
          id,
          projectId: pid,
          kind,
          parentId: gid,
          title: kind === "image" ? "Parent coordinates" : "Canvas coordinates",
          position,
          width: 320,
          height: 200,
          binding: { role: "generation", objectRef: { id: specid } },
        },
      });
      assert.equal(r.status, "applied");
      receipts.push(r);
    }
    await page.goto(base + "/ai-tool/ai-canvas/" + pid);
    await page.getByText("已保存到本机", { exact: true }).waitFor();
    const chatToggle = page.locator(".cw-chat-button");
    if (await chatToggle.getAttribute("aria-expanded") === "true")
      await chatToggle.click();
    if (locale === "en-US")
      await page.getByRole("button", { name: "EN", exact: true }).click();
    await page.getByText("Coordinate group", { exact: true }).click();
    const writes = [];
    const listener = (req) => {
      if (req.url().endsWith(path + "/commands") && req.method() === "POST")
        writes.push(req.postDataJSON());
    };
    page.on("request", listener);
    await page.keyboard.press("Escape");
    await page
      .locator(`.react-flow__node[data-id="${gid}"]`)
      .click({ position: { x: 500, y: 350 } });
    await page.keyboard.press("Control+d");
    let snapshot;
    for (let i = 0; i < 80; i++) {
      snapshot = await request(path);
      if (snapshot.canvasItems.length === 6) break;
      await page.waitForTimeout(150);
    }
    assert.equal(snapshot.canvasItems.length, 6, JSON.stringify(writes));
    const newgroup = snapshot.canvasItems.find(
      (x) => x.kind === "group" && x.id !== gid,
    );
    assert.ok(newgroup);
    const children = snapshot.canvasItems.filter(
      (x) => x.parentId === newgroup.id,
    );
    assert.equal(children.length, 2);
    assert.deepEqual(
      children.map((x) => x.position).sort((a, b) => a.x - b.x),
      [
        { x: 50, y: 50 },
        { x: 430, y: 50 },
      ],
    );
    const shows = writes
      .flatMap((x) =>
        x.type === "creation.batch" ? x.payload.operations : [x],
      )
      .filter(
        (x) =>
          x.type === "canvas.show" && x.payload.item.parentId === newgroup.id,
      );
    assert.equal(shows.length, 2);
    assert.ok(shows.every((x) => x.payload.positionSpace === "parent"));
    await page.reload();
    await page
      .getByText(locale === "zh-CN" ? "已保存到本机" : "Saved on this device", {
        exact: true,
      })
      .waitFor();
    const reopened = await request(path);
    assert.deepEqual(reopened.canvasItems, snapshot.canvasItems);
    for (const child of children) {
      const childbox = await page
        .locator(`.react-flow__node[data-id="${child.id}"]`)
        .boundingBox();
      const parentbox = await page
        .locator(`.react-flow__node[data-id="${newgroup.id}"]`)
        .boundingBox();
      assert.ok(childbox && parentbox);
      assert.ok(childbox.x >= parentbox.x && childbox.y >= parentbox.y);
      assert.ok(
        childbox.x + childbox.width <= parentbox.x + parentbox.width + 2,
      );
      assert.ok(
        childbox.y + childbox.height <= parentbox.y + parentbox.height + 2,
      );
    }
    await page.screenshot({ path: `${out}/reopened-${locale}.png` });
    receipts.push({
      locale,
      projectId: pid,
      uiCommands: writes,
      reopenedItems: reopened.canvasItems,
    });
    page.off("request", listener);
  }
  await writeFile(out + "/receipts.json", JSON.stringify(receipts, null, 2));
  console.log(
    JSON.stringify({ passed: true, languages: ["zh-CN", "en-US"], out }),
  );
} catch (e) {
  await page.screenshot({ path: out + "/error.png" });
  console.error((await page.locator("body").innerText()).slice(0, 3500));
  throw e;
} finally {
  await context.close();
  await browser.close();
}
