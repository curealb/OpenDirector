import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { launchBrowser } from "../engine.mjs";

const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
const headers = { "X-OpenDirector-Request": "1" };
const browser = await launchBrowser();
const page = await browser.newPage({
  locale: "en-US",
  viewport: { width: 1440, height: 1000 },
});
page.setDefaultTimeout(10000);
const button = (name) => page.getByRole("button", { name, exact: true });
const selectImage = () =>
  page.locator(".react-flow__node").click({ position: { x: 50, y: 60 } });

try {
  const health = await page.request.get(base + "/api/creation-test-health", {
    headers,
  });
  assert.equal((await health.json()).isolated, true);
  const projectId = crypto.randomUUID();
  const project = base + "/api/creation/projects/" + projectId;
  const create = await page.request.post(project + "/commands", {
    headers,
    data: {
      projectId,
      commandId: crypto.randomUUID(),
      type: "project.create",
      payload: { name: "Image model setup " + projectId },
    },
  });
  assert.ok(create.ok(), await create.text());
  await page.addInitScript(() =>
    localStorage.setItem("opendirector.modelSetup.v1", "dismissed"),
  );
  const connected = new Map();
  await page.route("**/api/model-configs", (route) =>
    route.fulfill({ json: [] }),
  );
  await page.route("**/api/tools", async (route) => {
    const response = await route.fetch();
    const catalog = await response.json();
    for (const preset of catalog.modelSetup) {
      preset.available = connected.has(preset.capability);
      catalog.capabilities[preset.capability] = preset.available
        ? [connected.get(preset.capability)]
        : [];
    }
    catalog.selectionPreview = { available: connected.has("image.segment") };
    for (const tool of catalog.tools) {
      if (!["smart-edit", "layer-decompose"].includes(tool.id)) continue;
      for (const key of Object.keys(tool.models)) {
        tool.models[key] = connected.has(key) ? [connected.get(key)] : [];
        tool.available = connected.has(key);
      }
    }
    await route.fulfill({ response, json: catalog });
  });
  const models = {
    "image.segment": "facebook/sam3",
    "image.edit": "Qwen/Qwen-Image-2.1",
  };
  await page.route("**/api/model-configs/discover-tool", (route) => {
    const {
      capabilities: [capability],
    } = route.request().postDataJSON();
    return route.fulfill({
      json: {
        models: Object.values(models),
        compatible: { [capability]: [models[capability]] },
      },
    });
  });
  await page.route("**/api/model-configs/connect-tool", async (route) => {
    const { capability, modelId } = route.request().postDataJSON();
    const model = { id: crypto.randomUUID(), label: modelId };
    connected.set(capability, model);
    await route.fulfill({ json: model });
  });
  await page.goto(base + "/ai-tool/ai-canvas/" + projectId);
  await page.getByText("Saved on this device", { exact: true }).waitFor();
  const buffer = execFileSync("ffmpeg", [
    "-v",
    "error",
    "-f",
    "lavfi",
    "-i",
    "color=c=navy:s=320x240",
    "-frames:v",
    "1",
    "-f",
    "image2pipe",
    "-c:v",
    "png",
    "pipe:1",
  ]);
  await page
    .getByLabel("Choose local asset files", { exact: true })
    .setInputFiles({
      name: "source.png",
      mimeType: "image/png",
      buffer,
    });
  const image = page.locator(".react-flow__node img");
  await image.waitFor();
  await image.evaluate((element) => element.decode());
  await page.getByText("Saved on this device", { exact: true }).waitFor();
  const edit = button("Connect image model");
  const segment = button("Connect selection model");
  const connectModel = button("Connect model");
  const generate = button("Generate");
  await selectImage();
  await button("Smart upscale").click();
  await edit.waitFor();
  assert.ok(await generate.isDisabled());
  await button("Upscale").click();
  await edit.waitFor({ state: "hidden" });
  await page.locator(".iae-generate:enabled").waitFor();
  assert.ok(await page.locator(".iae-generate").isEnabled());
  await button("Close editor").click();
  await page.waitForFunction(async ({ project, headers }) => {
    const response = await fetch(project, { headers });
    if (!response.ok) return false;
    const state = await response.json();
    const source = state.canvasItems.find((item) => item.kind === "image");
    const attached = source?.editors?.find((item) => item.kind === "media_edit");
    const draft = state.editorDocuments.find((item) => item.id === attached?.id);
    return draft?.data.tool === "image-hd" && draft.data.parameters.kind === "normal";
  }, { project, headers });
  await page.getByText("Saved on this device", { exact: true }).waitFor();
  await selectImage();
  await button("Smart upscale").click();
  await button("Upscale").waitFor();
  assert.equal(await button("Upscale").getAttribute("aria-pressed"), "true");
  await button("Close editor").click();

  await selectImage();
  await button("Marketing tools").click();
  await page.getByRole("menuitem", { name: "Split layers" }).click();
  await edit.click();
  await page.getByRole("group", { name: "SAM 3", exact: true }).waitFor();
  await button("Back").click();
  await edit.waitFor();
  await edit.press("Escape");

  await selectImage();
  await button("Smart edit").click();
  const prompt = page.getByPlaceholder("Describe how this image should change");
  await prompt.fill("Turn the selected area green");
  await button("Selection").click();
  const mask = page.getByLabel("Paint a selection mask on the source image");
  await mask.hover();
  const rect = await mask.boundingBox();
  await page.mouse.move(rect.x + rect.width * 0.2, rect.y + rect.height * 0.4);
  await page.mouse.down();
  await page.mouse.move(rect.x + rect.width * 0.5, rect.y + rect.height * 0.6, {
    steps: 8,
  });
  await page.mouse.up();
  await button("Selection · selected").waitFor();
  const pixels = () => mask.evaluate((canvas) => canvas.toDataURL());
  const before = await pixels();
  async function connect(entry, modelId) {
    await entry.click();
    await connectModel.click();
    await page
      .getByLabel("Service URL", { exact: true })
      .fill("http://127.0.0.1:19101/v1");
    await button("Check service").click();
    const compatible = page.getByRole("combobox", {
      name: "Compatible models",
      exact: true,
    });
    assert.equal(await compatible.inputValue(), modelId);
    await button("Connect and continue").click();
    await prompt.waitFor();
    assert.equal(await prompt.inputValue(), "Turn the selected area green");
    assert.equal(await pixels(), before);
  }
  await connect(segment, "facebook/sam3");
  assert.ok(await generate.isDisabled());
  assert.ok(
    await button("Detect and box the subject automatically").isEnabled(),
  );
  await connect(edit, "Qwen/Qwen-Image-2.1");
  assert.ok(await page.locator(".iae-generate").isEnabled());
  assert.deepEqual([...connected.keys()], ["image.segment", "image.edit"]);
  const tasks = await page.request.get(project + "/tool-tasks", { headers });
  assert.deepEqual((await tasks.json()).tasks, []);
} catch (error) {
  console.error((await page.locator("body").innerText()).slice(-850));
  throw error;
} finally {
  await browser.close();
}
