import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdirSync } from "node:fs";
import path from "node:path";
import { launchBrowser } from "../engine.mjs";
const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5189";
const work = path.resolve(
  process.env.WORKSHOP_TEST_OUTPUT ?? ".cache/charactor_replace/browser",
);
mkdirSync(work, { recursive: true });
const source = path.join(work, "source.mp4");
execFileSync(process.env.FFMPEG ?? "ffmpeg", [
  "-y",
  "-v",
  "error",
  "-f",
  "lavfi",
  "-i",
  "testsrc2=size=160x288:rate=25",
  "-f",
  "lavfi",
  "-i",
  "sine=frequency=440:sample_rate=48000",
  "-t",
  "3.2",
  "-c:v",
  "libx264",
  "-pix_fmt",
  "yuv420p",
  "-c:a",
  "aac",
  source,
]);
const browser = await launchBrowser();
const recording = process.env.WORKSHOP_RECORD === "1";
const videoStarted = Date.now();
const videoMarks = [];
const mark = (name) => videoMarks.push({ name, at: Date.now() - videoStarted });
const page = await browser.newPage({
  locale: "en-US",
  viewport: { width: 1700, height: 1150 },
  ...(recording
    ? { recordVideo: { dir: path.join(work, "recordings"), size: { width: 1700, height: 1150 } } }
    : {}),
});
await page.addInitScript(() => {
  if (!localStorage.getItem("opendirector.locale.v1"))
    localStorage.setItem("opendirector.locale.v1", "en-US");
  localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
});
page.setDefaultTimeout(30000);
const failures = [];
page.on("pageerror", (e) => failures.push(e.message));
try {
  const bootstrap = (url) =>
    url.origin === new URL(base).origin && url.pathname === "/";
  await page.route(bootstrap, (r) =>
    r.fulfill({ contentType: "text/html", body: "<html><body></body></html>" }),
  );
  await page.goto(base + "/");
  const fixture = await page.evaluate(async () => {
    const { createNode, createDocument } = await import("/src/features/providers/model.ts");
    const { importWorkspaceDocument } =
      await import("/src/backend/workspace.ts");
    const node = createNode("character_workshop", { x: 150, y: 180 });
    node.width = 352;
    node.height = 198;
    const saved = await importWorkspaceDocument({
      ...createDocument("Workshop browser " + crypto.randomUUID().slice(0, 8)),
      nodes: [node, createNode("image", { x: 550, y: 180 }, {
        title: "character.png",
        mediaRole: "asset",
        src: "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAIAAACQkWg2AAAAGUlEQVR4nGNsYGhgIAUwkaR6VMOohiGlAQBCPQEgiSD+iQAAAABJRU5ErkJggg==",
      })],
    });
    (await import("/src/backend/creationClient.ts"))
      .creationClient(saved.id)
      .close();
    await (await import("/src/backend/projects.ts")).releaseBackendProject();
    return { project: saved.id, node: node.id };
  });
  await page.unroute(bootstrap);
  await page.goto(`${base}/ai-tool/ai-canvas/${fixture.project}`);
  const card = page.locator(
    `[data-id="${fixture.node}"] .cw-domain-card-character_workshop`,
  );
  const assertOpenVisible = async () => {
    await card.waitFor();
    const geometry = await card.evaluate((el) => {
      const rect = el.getBoundingClientRect(),
        button = el.querySelector(".cw-card-open").getBoundingClientRect();
      return {
        top: rect.top,
        bottom: rect.bottom,
        buttonTop: button.top,
        buttonBottom: button.bottom,
        clientHeight: el.clientHeight,
        scrollHeight: el.scrollHeight,
      };
    });
    assert.ok(geometry.buttonTop >= geometry.top - 1, JSON.stringify(geometry));
    assert.ok(
      geometry.buttonBottom <= geometry.bottom + 1,
      JSON.stringify(geometry),
    );
    assert.ok(
      geometry.scrollHeight <= geometry.clientHeight + 1,
      JSON.stringify(geometry),
    );
  };
  await assertOpenVisible();
  await page
    .getByRole("button", { name: "Open workshop", exact: true })
    .click();
  const dialog = page.getByRole("dialog");
  mark("workshop-open");
  const assertCanvasOnly = async (modal) => {
    await modal.waitFor();
    assert.equal(await modal.locator(".cw-workspace-mode-switch").count(), 0);
  };
  await assertCanvasOnly(dialog);
  await dialog.getByRole("button", { name: "Maximize", exact: true }).click();
  await dialog.getByRole("button", { name: "Restore", exact: true }).click();
  const interactive = () =>
    page.waitForFunction(
      () => !document.querySelector(".cw-ws-select-icon")?.disabled,
    );
  const state = async () =>
    await (
      await page.request.get(
        `${base}/api/creation/projects/${fixture.project}`,
        { headers: { "X-OpenDirector-Request": "1" }, maxRetries: 2 },
      )
    ).json();
  const workshop = async () =>
    (await state()).editorDocuments.find(
      (d) => d.kind === "character_workshop",
    );
  const waitWorkshop = async (predicate) => {
    const end = Date.now() + 60000;
    while (Date.now() < end) {
      const doc = await workshop();
      if (predicate(doc)) return doc;
      await new Promise((resolve) => setTimeout(resolve, 100));
    }
    throw new Error(
      "Workshop state did not reach the expected persisted state",
    );
  };
  const waitState = async (predicate) => {
    const end = Date.now() + 120000;
    while (Date.now() < end) {
      const snapshot = await state();
      if (predicate(snapshot)) return snapshot;
      await new Promise((resolve) => setTimeout(resolve, 100));
    }
    throw new Error("Project state did not reach the expected persisted state");
  };
  const openExecution = async () => {
    await dialog.locator(".cw-ws-permanent-details").waitFor();
  };
  const openPrompt = async () => {
    await openExecution();
    const details = dialog.locator(".cw-ws-prompt-editor");
    if (!(await details.evaluate((el) => el.open)))
      await details
        .locator(":scope > summary")
        .click({ position: { x: 25, y: 12 } });
  };
  const assertDisclosureStyle = async () => {
    await page.mouse.move(5, 5);
    const styles = await dialog.evaluate((el) => ({
      buttons: [
        ...el.querySelectorAll(".cw-ws-expand:not(.cw-ws-remove-binding)"),
      ].map((button) => {
        const s = getComputedStyle(button);
        return {
          width: s.width,
          height: s.height,
          background: s.backgroundColor,
          border: s.borderTopColor,
        };
      }),
      titles: [
        ...el.querySelectorAll(
          ".cw-ws-text-section > summary > .cw-ws-summary-title",
        ),
      ].map((title) => {
        const s = getComputedStyle(title);
        return { font: s.fontSize, weight: s.fontWeight, opacity: s.opacity };
      }),
    }));
    assert.equal(styles.buttons.length, 3);
    for (const b of styles.buttons) {
      assert.equal(b.background, "rgba(0, 0, 0, 0)");
      assert.equal(b.border, "rgba(0, 0, 0, 0)");
      assert.equal(b.width, styles.buttons[0].width);
      assert.equal(b.height, styles.buttons[0].height);
    }
    assert.deepEqual(styles.titles[0], styles.titles[1]);
    assert.equal(styles.titles[0].weight, "400");
    assert.ok(Number(styles.titles[0].opacity) < 1);
    const rows = dialog.locator(".cw-ws-text-section > summary");
    for (const row of await rows.all()) {
      await row.hover({ position: { x: 30, y: 12 } });
      assert.deepEqual(
        await row
          .locator(".cw-ws-summary-title, .cw-ws-summary-help")
          .evaluateAll((items) =>
            items.map((item) => getComputedStyle(item).opacity),
          ),
        ["1", "1"],
      );
    }
    await page.mouse.move(5, 5);
    assert.equal(await dialog.locator(".cw-ws-task-info").count(), 0);
  };
  const assertPlayheadAligned = async () => {
    const centers = await dialog.evaluate((el) => {
      const center = (node, pseudo) => {
        const style = getComputedStyle(node, pseudo);
        return (
          node.getBoundingClientRect().left +
          parseFloat(style.left) +
          new DOMMatrix(style.transform).m41 +
          (parseFloat(style.width) +
            parseFloat(style.borderLeftWidth) +
            parseFloat(style.borderRightWidth)) /
            2
        );
      };
      const head = el.querySelector(".cw-ws-ruler .cw-ws-playhead");
      return [
        center(head, "::before"),
        ...[...el.querySelectorAll(".cw-ws-playhead")].map((h) =>
          center(h, "::after"),
        ),
      ];
    });
    assert.ok(
      Math.max(...centers) - Math.min(...centers) < 0.1,
      JSON.stringify(centers),
    );
  };

  const assertWorkshopFits = async () => {
    await dialog.locator(".cw-ws-timeline").waitFor();
    const geometry = await dialog.evaluate((el) => {
      const body = el.querySelector(".cw-domain-body");
      const bounds = body.getBoundingClientRect();
      const tracks = el
        .querySelector(".cw-ws-timeline")
        .getBoundingClientRect();
      const actions = el
        .querySelector(".cw-ws-actions")
        .getBoundingClientRect();
      const source = el.querySelector(".cw-ws-player video");
      const imports = el
        .querySelector(".cw-ws-imports")
        .getBoundingClientRect();
      const command = el
        .querySelector(".cw-ws-actions")
        .getBoundingClientRect();
      const details = el.querySelector(".cw-ws-permanent-details");
      return {
        height: body.clientHeight,
        scrollHeight: body.scrollHeight,
        width: body.clientWidth,
        scrollWidth: body.scrollWidth,
        bottom: bounds.bottom,
        detailsBottom: details.getBoundingClientRect().bottom,
        detailsOverflow: details.scrollHeight - details.clientHeight,
        trackBottom: tracks.bottom,
        actionsBottom: actions.bottom,
        nativeControls: source?.controls,
        importCenter: imports.y + imports.height / 2,
        commandCenter: command.y + command.height / 2,
        separateFrameRow: el.querySelectorAll(".cw-ws-frame-controls").length,
        sourceBottom: el.querySelector(".cw-ws-surface").getBoundingClientRect()
          .bottom,
        toolbarTop: el.querySelector(".cw-ws-toolbar").getBoundingClientRect()
          .top,
        toolCenter: (() => {
          const r = el
            .querySelector(".cw-ws-timeline-tools")
            .getBoundingClientRect();
          return r.y + r.height / 2;
        })(),
        modelFont: getComputedStyle(el.querySelector(".cw-ws-config label"))
          .fontSize,
        headingFont: getComputedStyle(el.querySelector(".cw-ws-main h3"))
          .fontSize,
        firstAction: el
          .querySelector(".cw-ws-keyframe-option")
          .textContent.trim(),
      };
    });
    assert.ok(
      geometry.scrollHeight <= geometry.height + 1,
      JSON.stringify(geometry),
    );
    assert.ok(
      geometry.scrollWidth <= geometry.width + 1,
      JSON.stringify(geometry),
    );
    assert.ok(
      geometry.trackBottom <= geometry.bottom,
      JSON.stringify(geometry),
    );
    assert.ok(
      geometry.detailsBottom <= geometry.bottom + 1,
      JSON.stringify(geometry),
    );
    assert.ok(geometry.detailsOverflow <= 1, JSON.stringify(geometry));
    assert.ok(
      geometry.actionsBottom <= geometry.bottom,
      JSON.stringify(geometry),
    );
    assert.equal(
      geometry.nativeControls,
      false,
      "Compact controls replace native video controls",
    );
    assert.ok(
      Math.abs(geometry.importCenter - geometry.commandCenter) < 2,
      "Import and generation share one row",
    );
    assert.equal(geometry.separateFrameRow, 0);
    assert.ok(geometry.sourceBottom <= geometry.toolbarTop, JSON.stringify(geometry));
    assert.equal(geometry.modelFont, geometry.headingFont);
    assert.ok(
      ["Keyframe references", "关键帧参考"].includes(geometry.firstAction),
    );
    assert.ok(
      Math.abs(geometry.toolCenter - geometry.importCenter) < 2,
      "Track editing icons share the command row",
    );
    assert.equal(
      await dialog.locator(".cw-ws-timeline .cw-ws-timeline-tools").count(),
      0,
    );
    await assertPlayheadAligned();
    assert.equal(await dialog.locator(":scope > .cw-domain-footer").count(), 0);
    assert.ok(
      await dialog
        .getByLabel(/^(Multimodal analysis model|多模态理解模型)$/)
        .isVisible(),
    );
    assert.equal(
      await dialog
        .getByRole("button", { name: "Save prompt", exact: true })
        .count(),
      0,
    );
    assert.ok(
      geometry.toolbarTop >= geometry.sourceBottom - 1,
      JSON.stringify(geometry),
    );
  };
  let sourceReadWasBusy = false;
  const contentRequests = `**/api/creation/projects/${fixture.project}/assets/*/content`;
  const temporaryStorageLock = async (route) => {
    if (sourceReadWasBusy) return route.continue();
    sourceReadWasBusy = true;
    await route.fulfill({ status: 409, json: { code: "storage_busy", detail: "Project storage is busy" } });
  };
  await page.route(contentRequests, temporaryStorageLock);
  const sourceSurface = dialog.locator(".cw-ws-surface").first();
  const replacementButtons = sourceSurface.locator(".cw-ws-replace-source");
  assert.equal(await replacementButtons.count(), 0);
  await sourceSurface.hover();
  assert.equal(await replacementButtons.count(), 0);
  const sourceChooser = page.waitForEvent("filechooser");
  await dialog
    .getByRole("button", { name: "Upload locally", exact: true })
    .click();
  await (await sourceChooser).setFiles(source);
  await dialog
    .getByRole("button", { name: /1 · 00:00.00/ })
    .first()
    .waitFor();
  await page.waitForFunction(() => document.querySelector(".cw-ws-surface video")?.readyState >= 1);
  assert.ok(sourceReadWasBusy);
  assert.equal(await dialog.locator(".cw-domain-error").count(), 0);
  await page.unroute(contentRequests, temporaryStorageLock);
  const defaulted = await waitWorkshop((d) =>
    Boolean(d.data.analysisModelId && d.data.videoModelId && d.data.imageModelId),
  );
  assert.equal(await dialog.getByLabel("Joint reference video model").inputValue(), defaulted.data.videoModelId);
  assert.equal(await dialog.getByLabel("Joint reference video model").locator("option:checked").textContent(), "FastH3-workshop-fixture");
  const detect = dialog.getByRole("button", { name: "Detect scenes", exact: true });
  const detectReminder = page.getByRole("dialog", { name: "Confirm automatic shot detection" });
  await detect.click();
  await assertCanvasOnly(detectReminder);
  await detectReminder.getByText(/up to 15 seconds per clip with FastH3-workshop-fixture/).waitFor();
  await page.keyboard.press("Escape");
  await detectReminder.waitFor({ state: "hidden" });
  assert.equal((await workshop()).revision, defaulted.revision);
  await detect.click();
  await detectReminder.getByRole("checkbox", { name: "Do not show this again" }).check();
  await detectReminder.getByRole("button", { name: "Confirm", exact: true }).click();
  const detected = await waitWorkshop((d) => d.revision > defaulted.revision);
  await detect.click();
  await waitWorkshop((d) => d.revision > detected.revision);
  assert.equal(await detectReminder.count(), 0);
  const keepSource = dialog.locator(".cw-ws-result-hint").getByRole("button", {
    name: "Keep source segment", exact: true,
  });
  await keepSource.click();
  await waitWorkshop((d) => d.data.segments[0].intent === "keep");
  await dialog.locator(".cw-ws-timeline").focus();
  await page.keyboard.press("Control+z");
  await waitWorkshop((d) => d.data.segments[0].intent === "replace");
  const listSources = `**/api/library/canvases/${fixture.project}/sources`;
  await page.route(listSources, (route) => route.abort());
  await dialog
    .getByRole("button", {
      name: "Add character card (multiple images)",
      exact: true,
    })
    .click();
  const characterLibrary = page.getByRole("dialog", { name: "Add canvas images", exact: true });
  await characterLibrary.getByText("character.png", { exact: true }).click();
  await characterLibrary.getByRole("button", { name: "Add", exact: true }).click();
  await dialog.getByLabel("Character name", { exact: true }).waitFor();
  await page.unroute(listSources);
  await page.evaluate(() => {
    window.workshopDrops = [];
    for (const type of ["dragstart", "drop", "dragend"])
      document.addEventListener(
        type,
        (e) =>
          window.workshopDrops.push({
            type,
            target: e.target.className,
            tag: e.target.tagName,
            types: [...e.dataTransfer.types],
            value: e.dataTransfer.getData("application/opendirector-character"),
          }),
        true,
      );
  });
  assert.equal(
    await dialog
      .getByRole("button", { name: "Import source video", exact: true })
      .count(),
    0,
  );
  assert.equal(
    await dialog
      .getByRole("button", { name: "Choose project asset", exact: true })
      .count(),
    0,
  );
  assert.equal(
    await dialog
      .getByRole("checkbox", { name: "Keep source segment", exact: true })
      .count(),
    0,
  );
  assert.equal(await replacementButtons.count(), 2);
  await page.mouse.move(5, 5);
  await page.waitForFunction(
    () =>
      [...document.querySelectorAll(".cw-ws-replace-source")].every(
        (button) => getComputedStyle(button).opacity === "0",
      ),
  );
  assert.ok(
    await dialog
      .getByRole("button", { name: "Select person", exact: true })
      .isVisible(),
  );
  await sourceSurface.hover();
  await page.waitForFunction(
    () =>
      [...document.querySelectorAll(".cw-ws-replace-source")].every(
        (button) => getComputedStyle(button).opacity === "1",
      ),
  );
  await dialog.getByRole("button", { name: "Replace from library", exact: true }).click();
  const sourceLibrary = page.getByRole("dialog", { name: "Asset library", exact: true });
  await sourceLibrary.waitFor();
  await page.keyboard.press("Escape");
  await sourceLibrary.waitFor({ state: "hidden" });
  await dialog
    .getByRole("button", {
      name: "Add character card (multiple images)",
      exact: true,
    })
    .hover();
  await page
    .getByRole("tooltip")
    .filter({ hasText: "Choose one or more views" })
    .waitFor();
  assert.ok(await page.getByRole("tooltip").evaluate((tip) =>
    Number(getComputedStyle(tip).zIndex) > Number(getComputedStyle(document.querySelector(".cw-domain-overlay")).zIndex)),
  );
  await page.mouse.move(5, 5);

  await dialog
    .getByLabel("Multimodal analysis model", { exact: true })
    .selectOption({ label: "workshop-multimodal" });
  await dialog
    .getByLabel("Joint reference video model", { exact: true })
    .selectOption({ label: "FastH3-workshop-fixture" });
  await waitWorkshop((d) =>
    Boolean(d.data.analysisModelId && d.data.videoModelId),
  );
  const modelControl = dialog.getByLabel("Multimodal analysis model", { exact: true });
  const videoControl = dialog.getByLabel("Joint reference video model", { exact: true });
  const selectedAnalysis = await modelControl.inputValue();
  const selectedVideo = await videoControl.inputValue();
  const settingsPath = "**/api/creation/projects/*/workshops/*";
  await waitWorkshop((d) => d.data.analysisModelId === selectedAnalysis && d.data.videoModelId === selectedVideo);
  const settingsRequests = [];
  let releaseSettings;
  const settingsGate = new Promise((resolve) => { releaseSettings = resolve; });
  const holdSettings = async (route) => {
    if (route.request().method() !== "POST" || route.request().postDataJSON()?.action !== "settings")
      return route.continue();
    settingsRequests.push(route.request().postData());
    if (settingsRequests.length === 1) {
      await settingsGate;
      return route.fulfill({ status: 409, json: { code: "storage_busy", detail: "Project storage is busy" } });
    }
    return route.continue();
  };
  await page.route(settingsPath, holdSettings);
  try {
    const firstSave = page.waitForRequest((req) => req.method() === "POST" && req.postDataJSON()?.action === "settings");
    await modelControl.selectOption("");
    await firstSave;
    assert.equal(await modelControl.inputValue(), "");
    await modelControl.selectOption(selectedAnalysis);
    await videoControl.selectOption("");
    assert.equal(await videoControl.inputValue(), "");
    releaseSettings();
    await waitWorkshop((d) => settingsRequests.length === 3 && d.data.analysisModelId === selectedAnalysis && d.data.videoModelId === null);
    assert.equal(settingsRequests[0], settingsRequests[1], "Retry replays the identical operation");
    assert.deepEqual(JSON.parse(settingsRequests[2]).settings, { analysisModelId: selectedAnalysis, videoModelId: null });
    assert.equal(await dialog.getByText("Project storage is busy", { exact: true }).count(), 0);
  } finally {
    releaseSettings();
    await page.unroute(settingsPath, holdSettings);
  }
  await videoControl.selectOption(selectedVideo);
  await waitWorkshop((d) => d.data.videoModelId === selectedVideo);
  await modelControl.selectOption({ label: "Follow Harness model" });
  await waitWorkshop((d) => d.data.followHarnessModel === true);
  assert.equal(await modelControl.inputValue(), "harness");
  assert.match(await modelControl.getAttribute("title"), /timestamped frames/);
  await modelControl.selectOption(selectedAnalysis);
  await waitWorkshop((d) => !d.data.followHarnessModel && d.data.analysisModelId === selectedAnalysis);
  assert.equal(await dialog.getByRole("checkbox", {
    name: "Keyframe references", exact: true,
  }).isChecked(), false);
  await dialog
    .getByRole("button", { name: "Select person", exact: true })
    .click();
  const surface = dialog.locator(".cw-ws-surface").first();
  const videoPixels = () =>
    surface.evaluate((el) => {
      const rect = el.getBoundingClientRect(),
        video = el.querySelector("video");
      const width = Math.min(
        el.clientWidth,
        (el.clientHeight * video.videoWidth) / video.videoHeight,
      );
      const height = (width * video.videoHeight) / video.videoWidth;
      return {
        x: rect.left + el.clientLeft + (el.clientWidth - width) / 2,
        y: rect.top + el.clientTop + (el.clientHeight - height) / 2,
        width,
        height,
      };
    });
  await dialog.locator(".cw-ws-selection-layer").waitFor();
  let pixels = await videoPixels();
  assert.equal(
    await page.evaluate(
      ({ x, y, width, height }) =>
        document
          .elementFromPoint(x + width * 0.5, y + height * 0.5)
          .classList.contains("cw-ws-selection-layer"),
      pixels,
    ),
    true,
  );
  const selectionLayer = dialog.locator(".cw-ws-selection-layer");
  const selectPerson = dialog.getByRole("button", {
    name: "Select person",
    exact: true,
  });
  await page.mouse.click(pixels.x + pixels.width / 2, pixels.y + pixels.height / 2, {
    button: "right",
  });
  await selectionLayer.waitFor({ state: "hidden" });
  assert.equal(await selectPerson.getAttribute("aria-pressed"), "false");
  assert.equal(await dialog.locator(".cw-ws-box.is-unbound").count(), 0);
  await selectPerson.click();
  await page.mouse.move(
    pixels.x + pixels.width * 0.2,
    pixels.y + pixels.height * 0.1,
  );
  await page.mouse.down();
  await page.mouse.move(
    pixels.x + pixels.width * 0.8,
    pixels.y + pixels.height * 0.8,
  );
  await page.mouse.up();
  await dialog.locator(".cw-ws-box.is-unbound").waitFor();
  assert.equal(
    await dialog
      .locator(".cw-ws-box.is-unbound .cw-ws-box-toolbar select")
      .count(),
    1,
  );
  assert.equal(
    await dialog
      .locator(".cw-ws-box.is-unbound .cw-ws-box-toolbar button")
      .count(),
    1,
  );
  assert.equal(
    (await workshop()).data.segments[0].bindings.length,
    0,
    "Drawing alone must not create a binding",
  );
  await surface.click({ position: { x: 5, y: 50 } });
  assert.equal(
    await dialog.locator(".cw-ws-box.is-unbound").count(),
    1,
    "Outside click keeps an unbound box",
  );
  const unboundBoxes = dialog.locator(".cw-ws-box.is-unbound");
  const drawAgain = async (left = 0.2, top = 0.1, right = 0.8, bottom = 0.8) => {
    await selectPerson.click();
    const p = await videoPixels();
    await page.mouse.move(p.x + p.width * left, p.y + p.height * top);
    await page.mouse.down();
    await page.mouse.move(p.x + p.width * right, p.y + p.height * bottom);
    await page.mouse.up();
    await selectionLayer.waitFor({ state: "hidden" });
  };
  await dialog
    .getByRole("button", {
      name: "Close selection (Source character A)",
      exact: true,
    })
    .click();
  assert.equal(await dialog.locator(".cw-ws-box.is-unbound").count(), 0);
  await drawAgain();
  await drawAgain(0.7, 0.65, 0.95, 0.95);
  assert.equal(await unboundBoxes.count(), 2);
  assert.deepEqual(await unboundBoxes.locator("input").evaluateAll((inputs) => inputs.map((input) => input.value)),
    ["Source character A", "Source character B"]);
  const frontBox = async () => unboundBoxes.evaluateAll(([first, second]) => {
    const box = first.getBoundingClientRect();
    const bar = second.querySelector(".cw-ws-box-toolbar").getBoundingClientRect();
    const x = (Math.max(box.left, bar.left) + Math.min(box.right, bar.right)) / 2;
    const y = (Math.max(box.top, bar.top) + Math.min(box.bottom, bar.bottom)) / 2;
    return [first, second].indexOf(document.elementFromPoint(x, y)?.closest(".cw-ws-box"));
  });
  assert.equal(await frontBox(), 1);
  await unboundBoxes.first().locator("input").focus();
  assert.equal(await frontBox(), 0, "Focusing a name raises its entire selection");
  await unboundBoxes.last().locator(".cw-ws-box-arrow").click();
  assert.equal(await frontBox(), 1, "Clicking the toolbar raises its entire selection");
  const resizeHandle = await unboundBoxes.first().locator('[data-handle="w"]').boundingBox();
  const handleX = resizeHandle.x + resizeHandle.width / 2;
  const handleY = resizeHandle.y + resizeHandle.height / 2;
  await page.mouse.move(handleX, handleY);
  await page.mouse.down();
  await page.mouse.move(handleX - 8, handleY);
  assert.equal(await frontBox(), 0, "The box is above other toolbars during resize");
  await page.mouse.move(handleX, handleY);
  await page.mouse.up();
  assert.equal(await frontBox(), 0);
  const assertSelectionStyle = async (box) => {
    const toolbar = box.locator(".cw-ws-box-toolbar");
    const close = toolbar.locator("button");
    await toolbar.locator("input").hover();
    const toolbarStyle = await toolbar.evaluate((element) => {
      const style = getComputedStyle(element);
      return { border: style.borderTopColor, background: style.backgroundColor };
    });
    assert.equal(await box.evaluate((element) => getComputedStyle(element).borderTopColor), toolbarStyle.border);
    assert.equal(await close.evaluate((element) => getComputedStyle(element).backgroundColor), toolbarStyle.background);
    await close.hover();
    await page.waitForFunction((background) => {
      const hovered = document.querySelector(".cw-ws-box-toolbar > button:hover");
      return hovered && getComputedStyle(hovered).backgroundColor !== background;
    }, toolbarStyle.background);
  };
  await assertSelectionStyle(unboundBoxes.nth(0));
  await assertSelectionStyle(unboundBoxes.nth(1));
  assert.notEqual(
    await unboundBoxes.nth(0).evaluate((el) => getComputedStyle(el).borderTopColor),
    await unboundBoxes.nth(1).evaluate((el) => getComputedStyle(el).borderTopColor),
  );
  await selectPerson.click();
  await surface.click({ button: "right", position: { x: 5, y: 50 } });
  await selectionLayer.waitFor({ state: "hidden" });
  assert.equal(await unboundBoxes.count(), 2, "Right-click preserves finished boxes");
  let releaseAssignment;
  let assignmentGate = new Promise((resolve) => { releaseAssignment = resolve; });
  const workshopPath = "**/api/creation/projects/*/workshops/*";
  let anchorRequests = 0;
  const delayAssignment = async (route) => {
    if (route.request().method() === "POST" && route.request().postDataJSON()?.action === "anchor") {
      anchorRequests++;
      await assignmentGate;
    }
    await route.continue();
  };
  await page.route(workshopPath, delayAssignment);
  const assertSaving = async (box) => {
    await box.getByRole("status", { name: "Saving character binding" }).waitFor();
    assert.equal(await box.locator("select").isDisabled(), true);
    assert.equal(await box.locator("select option:checked").textContent(), "Binding…");
    assert.equal(await box.locator(".cw-ws-box-progress").evaluate((element) =>
      getComputedStyle(element).backgroundColor), "rgba(0, 0, 0, 0.3)");
    assert.equal(await box.evaluate((element) =>
      element.querySelector("input + .cw-ws-box-arrow + select") !== null), true);
  };
  const dragCard = await dialog.locator(".cw-ws-characters article > img").first().boundingBox();
  const dropBox = await unboundBoxes.first().boundingBox();
  await page.mouse.move(dragCard.x + dragCard.width / 2, dragCard.y + dragCard.height / 2);
  await dialog.locator('.cw-ws-characters article[draggable="true"]').waitFor();
  await page.mouse.down();
  await page.mouse.move(dropBox.x + dropBox.width / 2, dropBox.y + dropBox.height / 2, { steps: 15 });
  await page.mouse.up();
  await assertSaving(unboundBoxes.first());
  assert.equal(await unboundBoxes.nth(1).locator(".cw-ws-box-progress").count(), 0);
  const repeatDrop = await unboundBoxes.first().evaluate((element) => {
    const payload = new DataTransfer();
    payload.setData("application/opendirector-character", element.querySelector('option:not([disabled])').value);
    element.dispatchEvent(new DragEvent("dragover", { bubbles: true, cancelable: true, dataTransfer: payload }));
    element.dispatchEvent(new DragEvent("drop", { bubbles: true, cancelable: true, dataTransfer: payload }));
    return payload.dropEffect;
  });
  assert.equal(repeatDrop, "none");
  releaseAssignment();
  await waitWorkshop((d) => d.data.segments[0].bindings.length === 1);
  const secondMaterial = unboundBoxes.locator("select");
  await secondMaterial.waitFor({ state: "visible" });
  const firstBinding = dialog.locator('.cw-ws-box[data-binding="A"]');
  const secondBinding = dialog.locator('.cw-ws-box[data-binding="B"]');
  assert.notEqual(
    await firstBinding.evaluate((el) => getComputedStyle(el).borderTopColor),
    await unboundBoxes.evaluate((el) => getComputedStyle(el).borderTopColor),
  );
  assignmentGate = new Promise((resolve) => { releaseAssignment = resolve; });
  await secondMaterial.selectOption({ label: "character" });
  await assertSaving(unboundBoxes);
  releaseAssignment();
  await waitWorkshop((d) => d.data.segments[0].bindings.length === 2);
  await page.unroute(workshopPath, delayAssignment);
  assert.equal(anchorRequests, 2);
  await secondBinding.waitFor();
  assert.equal(await secondBinding.locator("select").isEnabled(), true);
  assert.equal(await secondBinding.locator("select option:checked").textContent(), "character");
  assert.notEqual(
    await firstBinding.evaluate((el) => getComputedStyle(el).borderTopColor),
    await secondBinding.evaluate((el) => getComputedStyle(el).borderTopColor),
  );
  await secondBinding.locator("button").click();
  await waitWorkshop((d) => d.data.segments[0].bindings.length === 1);
  await dialog.locator('.cw-ws-track-lane[data-track="result"] button[title$="Ready to generate"]').waitFor();
  await surface.click({ position: { x: 5, y: 50 } });
  await dialog
    .getByLabel("Replacement character (Source character A)", { exact: true })
    .waitFor();
  assert.equal(
    (await workshop()).data.segments[0].bindings.length,
    1,
    "Outside click keeps a bound box",
  );
  await dialog.getByLabel("Source playhead", { exact: true }).fill("0.4");
  assert.equal(await dialog.getByRole("button", { name: "Add anchor for A", exact: true }).count(), 0);
  await selectPerson.click();
  await page.setViewportSize({ width: 1365, height: 768 });
  await page.evaluate(
    () =>
      new Promise((resolve) =>
        requestAnimationFrame(() => requestAnimationFrame(resolve)),
      ),
  );
  pixels = await videoPixels();
  await page.mouse.move(
    pixels.x + pixels.width * 0.3,
    pixels.y + pixels.height * 0.2,
  );
  await page.mouse.down();
  await page.mouse.move(
    pixels.x + pixels.width * 1.2,
    pixels.y + pixels.height * 1.2,
  );
  await page.mouse.up();
  await dialog.locator(".cw-ws-box.is-unbound").waitFor();
  assert.equal(await surface.locator("video").evaluate((v) => v.paused), true);
  const selectionName = unboundBoxes.getByRole("textbox", { name: "Selection name" });
  await selectionName.fill("Source character A");
  await selectionName.press("Enter");
  let doc = await waitWorkshop(
    (d) => d.data.segments[0].bindings[0].anchors.length === 2,
  );
  assert.equal(doc.data.segments[0].bindings.length, 1);
  const namedBox = firstBinding.getByRole("textbox", { name: "Selection name" });
  await namedBox.fill("Second pose");
  await namedBox.press("Enter");
  await waitWorkshop((d) => d.data.segments[0].bindings.some((b) => b.name === "Second pose"));
  const splitBox = secondBinding.getByRole("textbox", { name: "Selection name" });
  await splitBox.fill("Source character A");
  await splitBox.press("Enter");
  doc = await waitWorkshop((d) => d.data.segments[0].bindings.length === 1);
  assert.equal(doc.data.segments[0].bindings.length, 1);
  assert.ok(
    Math.abs(doc.data.segments[0].bindings[0].anchors[0].x - 0.2) < 0.02,
  );
  const lastAnchor = doc.data.segments[0].bindings[0].anchors[1];
  assert.ok(Math.abs(lastAnchor.x - 0.3) < 0.02);
  assert.ok(Math.abs(lastAnchor.x + lastAnchor.width - 1) < 0.001);
  assert.ok(Math.abs(lastAnchor.y + lastAnchor.height - 1) < 0.001);
  const generateChinese = dialog.getByRole("button", {
    name: "Generate Chinese prompt",
    exact: true,
  });
  assert.equal(await dialog.locator(".cw-ws-details > summary").count(), 0);
  assert.equal(
    await dialog.locator(".cw-ws-prompt-editor textarea").isVisible(),
    false,
  );
  await openExecution();
  assert.equal(
    await dialog.locator(".cw-ws-prompt-editor").evaluate((el) => el.open),
    false,
  );
  assert.equal(
    await dialog.locator(".cw-ws-prompt-editor textarea").isVisible(),
    false,
  );
  await assertDisclosureStyle();
  assert.equal(await generateChinese.isVisible(), false);
  const promptSection = dialog.locator(".cw-ws-prompt-editor");
  const lockButton = promptSection.getByRole("button", { name: "Lock prompt", exact: true });
  const unlockButton = promptSection.getByRole("button", { name: "Unlock prompt", exact: true });
  assert.equal(await lockButton.getAttribute("aria-pressed"), "false");
  assert.equal(await lockButton.evaluate((button) => button.nextElementSibling?.classList.contains("cw-ws-expand")), true);
  let releaseLockSave;
  const lockSaveGate = new Promise((resolve) => { releaseLockSave = resolve; });
  const holdLockSave = async (route) => {
    if (route.request().method() === "POST" && route.request().postDataJSON()?.segment?.promptLocked === true) {
      assert.equal(route.request().postDataJSON().data, undefined);
      await lockSaveGate;
    }
    await route.continue();
  };
  await page.route(workshopPath, holdLockSave);
  try {
    await lockButton.click();
    await unlockButton.waitFor();
    assert.equal(await unlockButton.getAttribute("aria-pressed"), "true");
    assert.equal(await unlockButton.getAttribute("aria-busy"), "true");
    assert.equal(!!(await workshop()).data.segments[0].promptLocked, false);
  } finally {
    releaseLockSave();
  }
  assert.equal(await promptSection.evaluate((el) => el.open), false);
  await waitWorkshop((doc) => doc.data.segments[0].promptLocked);
  await page.unroute(workshopPath, holdLockSave);
  await openPrompt();
  assert.equal(await unlockButton.isVisible(), true);
  await unlockButton.click();
  await lockButton.waitFor();
  assert.equal(await promptSection.evaluate((el) => el.open), true);
  await waitWorkshop((doc) => !doc.data.segments[0].promptLocked);
  await promptSection.locator(":scope > summary").click({ position: { x: 25, y: 12 } });
  const marked = (await workshop()).data.segments[0].bindings[0];
  const lastMark = marked.anchors.at(-1);
  await dialog.locator(`[data-anchor-id="${lastMark.id}"]`).click();
  await page.waitForFunction(
    (at) =>
      Math.abs(
        document.querySelector(".cw-ws-surface video").currentTime - at,
      ) < 0.03,
    lastMark.time,
  );
  assert.equal(
    await dialog
      .locator(`[data-binding-id="${marked.id}"]`)
      .getAttribute("class"),
    "is-selected",
  );
  const selectedMarker = dialog.locator(`[data-anchor-id="${lastMark.id}"]`);
  await page.keyboard.press("Delete");
  await selectedMarker.waitFor({ state: "hidden" });
  const hasMarker = (doc) => doc.data.segments[0].bindings.some((binding) =>
    binding.anchors.some((anchor) => anchor.id === lastMark.id));
  await waitWorkshop((doc) => !hasMarker(doc));
  assert.equal((await workshop()).data.segments[0].bindings[0].anchors.length, marked.anchors.length - 1);
  await page.keyboard.press("Control+z");
  await selectedMarker.waitFor();
  await page.keyboard.press("Control+y");
  await selectedMarker.waitFor({ state: "hidden" });
  await page.keyboard.press("Control+z");
  await selectedMarker.waitFor();
  await dialog.locator(`[data-anchor-id="${marked.anchors[0].id}"]`).click();
  await openPrompt();
  const anchorTime = (await workshop()).data.segments[0].bindings[0].anchors[0]
    .time;
  await dialog
    .locator(".cw-ws-bindings button")
    .filter({ has: page.locator("img") })
    .first()
    .click();
  assert.ok(
    Math.abs(
      (await dialog
        .locator(".cw-ws-surface video")
        .first()
        .evaluate((v) => v.currentTime)) - anchorTime,
    ) < 0.03,
  );
  assert.equal(await generateChinese.isVisible(), true);
  assert.equal((await workshop()).data.promptLanguageOverride, undefined);
  await page.evaluate(() =>
    localStorage.setItem("opendirector.locale.v1", "zh-CN"),
  );
  await page.reload();
  const agentPanel = page.locator(".cw-chat-button");
  if (await agentPanel.getAttribute("aria-expanded") !== "true") await agentPanel.click();
  await page.getByRole("button", { name: /^Agent[：:]/ }).click();
  await page.getByRole("menuitemradio", { name: "workshop-multimodal", exact: true }).click();
  await page.getByRole("button", { name: /^Agent[：:].*workshop-multimodal/ }).waitFor();
  await page.getByRole("button", { name: "收起 AI 对话", exact: true }).click();
  await page.getByRole("button", { name: "进入工坊", exact: true }).click();
  await dialog.locator('.cw-ws-track-lane[data-track="result"] button[title$="待生成"]').waitFor();
  await openPrompt();
  const chineseModelControl = dialog.getByLabel("多模态理解模型", { exact: true });
  await chineseModelControl.selectOption({ label: "跟随 Harness 模型" });
  await waitWorkshop((d) => d.data.followHarnessModel === true);
  const followRequest = page.waitForRequest((request) => request.method() === "POST" &&
    request.url().includes("/workshops/") && request.postDataJSON()?.action === "prompt");
  await dialog
    .getByRole("button", { name: "生成英文提示词", exact: true })
    .click();
  assert.deepEqual((await followRequest).postDataJSON().assistantModel,
    { runtime: "default", modelId: selectedAnalysis, thinking: "auto" });
  await waitWorkshop(
    (d) =>
      (d.data.runs.at(-1)?.promptLanguage ?? "en") === "en" &&
      d.data.runs.at(-1)?.status === "succeeded",
  );
  await chineseModelControl.selectOption(selectedAnalysis);
  await waitWorkshop((d) => !d.data.followHarnessModel);
  await dialog
    .getByRole("button", { name: "生成中文提示词", exact: true })
    .click();
  await waitWorkshop(
    (d) =>
      d.data.runs.at(-1)?.promptLanguage === "zh" &&
      d.data.runs.at(-1)?.status === "succeeded",
  );
  await page.waitForFunction(() =>
    document
      .querySelector(".cw-ws-prompt-editor textarea")
      .value.includes("以片段首帧为零点"),
  );
  assert.equal((await state()).jobs.length, 0);
  assert.equal((await workshop()).data.runs.at(-1).promptLanguage, "zh");
  assert.equal((await workshop()).data.promptLanguageOverride, undefined);
  await page.evaluate(() =>
    localStorage.setItem("opendirector.locale.v1", "en-US"),
  );
  await page.reload();
  await page
    .getByRole("button", { name: "Open workshop", exact: true })
    .click();
  await openPrompt();
  const previousPromptId = (await workshop()).data.runs.at(-1).id;
  await generateChinese.click();
  await waitWorkshop(
    (d) =>
      d.data.runs.at(-1).id !== previousPromptId &&
      d.data.runs.at(-1).promptLanguage === "zh" &&
      d.data.runs.at(-1).status === "succeeded",
  );
  await dialog
    .getByRole("button", { name: "Generate English prompt", exact: true })
    .click();
  await waitWorkshop(
    (d) =>
      d.data.runs.filter((r) => r.kind === "prompt" && r.status === "succeeded")
        .length === 4,
  );
  await page.waitForFunction(() =>
    document
      .querySelector(".cw-ws-prompt-editor textarea")
      .value.includes("Do not add a turn"),
  );
  const prompt = dialog.getByRole("textbox", {
    name: "Video generation prompt",
    exact: true,
  });
  assert.equal(
    await dialog.locator(".cw-ws-prompt-editor").evaluate((el) => el.open),
    true,
    "Prompt controls preserve the open disclosure",
  );
  await openPrompt();
  const editedPrompt =
    "Use <Video 1> and <Picture 1> for this segment only. Keep the source action and camera.";
  let releaseSave;
  const savingGate = new Promise((resolve) => {
    releaseSave = resolve;
  });
  const delayedSave = async (route) => {
    const value = route.request().postDataJSON();
    if (
      route.request().method() === "POST" &&
      value?.action === "save" &&
      value.data?.segments?.some(
        (s) => s.promptOverride === "Draft while saving",
      )
    ) {
      const response = await route.fetch();
      await savingGate;
      await route.fulfill({ response });
    } else await route.continue();
  };
  await page.route("**/api/creation/projects/*/workshops/*", delayedSave);
  await prompt.fill("Draft while saving");
  await waitWorkshop(
    (d) => d.data.segments[0].promptOverride === "Draft while saving",
  );
  await prompt.fill(editedPrompt);
  releaseSave();
  await waitWorkshop((d) => d.data.segments[0].promptOverride === editedPrompt);
  await page.unroute("**/api/creation/projects/*/workshops/*", delayedSave);
  assert.equal(await prompt.inputValue(), editedPrompt);
  await dialog
    .locator(".cw-ws-prompt-editor > summary")
    .click({ position: { x: 25, y: 12 } });
  assert.equal(await prompt.isVisible(), false);
  await openPrompt();
  assert.equal(await prompt.inputValue(), editedPrompt);

  await waitWorkshop((d) => d.data.segments[0].promptOverride === editedPrompt);
  assert.equal(await keepSource.count(), 0);
  const downloadCurrentVideo = async () => {
    const pending = page.waitForEvent("download");
    await dialog.getByRole("button", { name: "Download video", exact: true }).click();
    const file = await pending;
    assert.equal(await file.failure(), null);
    return file;
  };
  await downloadCurrentVideo();
  const timelineDocuments = async () =>
    (await state()).editorDocuments.filter((d) => d.kind === "timeline");
  const firstDownloadTimeline = (await timelineDocuments()).at(-1);
  assert.ok(firstDownloadTimeline);
  assert.equal(firstDownloadTimeline.data.tracks[1].kind, "audio");
  await dialog
    .getByRole("button", { name: "Generate current segment", exact: true })
    .click();
  mark("generate-current");
  await dialog
    .getByRole("button", { name: "Adopt video candidate", exact: true })
    .waitFor();
  const generated = await waitWorkshop((d) =>
    d.data.runs.some((r) => r.kind === "video" && r.status === "succeeded"),
  );
  const generatedVideo = generated.data.runs.find((r) => r.kind === "video" && r.status === "succeeded");
  await downloadCurrentVideo();
  const replacementExport = await workshop();
  assert.equal(replacementExport.data.segments[0].adoptedRunId, null);
  const secondDownloadTimeline = (await timelineDocuments()).at(-1);
  assert.equal(secondDownloadTimeline.id, firstDownloadTimeline.id);
  assert.ok(secondDownloadTimeline.data.tracks[0].clips.some((clip) =>
    clip.resource.asset.assetId === generatedVideo.result.assetId),
    "Download timeline includes the current unadopted candidate even after an earlier export");
  const interleaveDownload = async (route) => {
    const req = route.request();
    if (req.method() !== "POST" || req.postDataJSON().action !== "download")
      return route.continue();
    const response = await route.fetch();
    const headers = { "X-OpenDirector-Request": "1", "X-OpenDirector-Session": req.headers()["x-opendirector-session"] };
    let current = await response.json();
    const send = async (action, fields = {}) => {
      const result = await page.request.post(req.url(), {
        headers, data: { action, operationId: crypto.randomUUID(), revision: current.revision, ...fields },
      });
      assert.ok(result.ok(), await result.text());
      current = await result.json();
    };
    const segmentId = generatedVideo.segmentId;
    await send("deleteResult", { segmentIds: [segmentId] });
    await send("download");
    const latest = (await timelineDocuments()).find((t) => t.id === secondDownloadTimeline.id);
    assert.ok(latest.data.tracks[0].clips.every((c) => c.resource.asset.assetId !== generatedVideo.result.assetId));
    await send("selectCandidate", { segmentId, runId: generatedVideo.id });
    await route.fulfill({ response });
  };
  await page.route(workshopPath, interleaveDownload);
  const delayedFile = await downloadCurrentVideo();
  await page.unroute(workshopPath, interleaveDownload);
  await delayedFile.saveAs(path.join(work, "delayed-download.mp4"));
  await page.screenshot({ path: path.join(work, "delayed-download.png") });
  const [red, green, blue] = execFileSync(process.env.FFMPEG ?? "ffmpeg", [
    "-v", "error", "-ss", "0.2", "-i", await delayedFile.path(), "-frames:v", "1",
    "-vf", "crop=16:16,scale=1:1:flags=area", "-pix_fmt", "rgb24", "-f", "rawvideo", "-",
  ]);
  assert.ok(blue > 180 && red < 50 && green < 50, "Delayed download must keep its own blue candidate");
  await dialog
    .getByRole("button", { name: "Adopt video candidate", exact: true })
    .click();
  const adoption = page.getByRole("dialog", { name: "Confirm candidate removal", exact: true });
  await adoption.getByRole("button", { name: "Cancel", exact: true }).click();
  assert.equal((await workshop()).data.segments[0].adoptedRunId, null);
  await dialog.getByRole("button", { name: "Adopt video candidate", exact: true }).click();
  await adoption.getByRole("checkbox", { name: "Do not ask again" }).check();
  await adoption.getByRole("button", { name: "Confirm", exact: true }).click();
  await waitWorkshop((d) => Boolean(d.data.segments[0].adoptedRunId));
  mark("adopted");
  const freshPrompt = (await workshop()).data.runs.find((r) => r.kind === "video").prompt;
  assert.equal(freshPrompt, editedPrompt);
  assert.ok(!(await workshop()).data.segments[0].promptOverride);
  await openPrompt();
  assert.equal(await prompt.inputValue(), editedPrompt);
  assert.equal(await prompt.isEditable(), true);
  assert.equal(await dialog.getByRole("button", {
    name: /^(Edit draft for next run|View submitted prompt)$/,
  }).count(), 0);
  const canvasIdsBeforeDownload = new Set((await state()).canvasItems.map((i) => i.id));
  await (await downloadCurrentVideo()).saveAs(path.join(work, "export.mp4"));
  mark("downloaded");
  assert.deepEqual(
    new Set((await state()).canvasItems.map((i) => i.id)),
    canvasIdsBeforeDownload,
    "Downloading does not create a canvas node",
  );
  const probe = JSON.parse(execFileSync(process.env.FFPROBE ?? "ffprobe", [
    "-v", "error",
    "-show_entries", "stream=codec_type",
    "-show_entries", "format=duration",
    "-of", "json",
    path.join(work, "export.mp4"),
  ], { encoding: "utf8" }));
  assert.ok(probe.streams.some((stream) => stream.codec_type === "video"));
  assert.ok(probe.streams.some((stream) => stream.codec_type === "audio"));
  assert.ok(Math.abs(Number(probe.format.duration) - 3.2) < 0.2);
  const pcm = execFileSync(process.env.FFMPEG ?? "ffmpeg", [
    "-v", "error", "-i", path.join(work, "export.mp4"),
    "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-",
  ], { maxBuffer: 128 * 1024 * 1024 });
  const samples = new Float32Array(pcm.buffer, pcm.byteOffset, pcm.length / 4);
  const rms = Math.sqrt(samples.reduce((sum, value) => sum + value * value, 0) / samples.length);
  assert.ok(rms > 0.01, "Downloaded export keeps audible source audio");
  const videoBeforeExport = new Set(
    (await state()).canvasItems.filter((item) => item.kind === "video").map((item) => item.id),
  );
  const canvasBefore = (await state()).canvasItems;
  const timelineCount = canvasBefore.filter((item) => item.kind === "timeline").length;
  await dialog.getByRole("button", { name: "Export to timeline", exact: true }).click();
  const withTimeline = await waitState((value) =>
    value.canvasItems.filter((item) => item.kind === "timeline").length === timelineCount + 1);
  const beforeIds = new Set(withTimeline.canvasItems.map((item) => item.id));
  let exportDownloaded = false;
  const observeDownload = () => { exportDownloaded = true; };
  page.on("download", observeDownload);
  assert.deepEqual(
    await dialog.locator(".cw-domain-header .cw-ws-exports button").allTextContents(),
    ["Download video", "Export video", "Export to timeline"],
  );
  const renderHint = dialog.locator(".cw-ws-render-hint");
  assert.equal(await renderHint.count(), 0);
  const rendering = page.waitForFunction(() =>
    document.querySelector(".cw-ws-render-hint")?.getBoundingClientRect().width > 0);
  await dialog.getByRole("button", { name: "Export video", exact: true }).click();
  mark("export-clicked");
  await rendering;
  let snapshot = await waitState((value) =>
    value.canvasItems.some((item) => item.kind === "video" && !videoBeforeExport.has(item.id)));
  assert.equal(exportDownloaded, false);
  assert.equal(await renderHint.count(), 0);
  page.off("download", observeDownload);
  const workshopDoc = await workshop();
  assert.equal(
    workshopDoc.data.runs.find((r) => r.kind === "video").generationSeconds,
    4,
  );
  assert.equal((await state()).jobs.length, 1);
  snapshot = await state();
  const output = snapshot.canvasItems.find(
    (item) => item.kind === "video" && !videoBeforeExport.has(item.id),
  );
  assert.ok(output, "Export publishes a normal video node");
  assert.equal(output.binding.role, "material");
  assert.ok(output.title.includes(snapshot.canvasItems.find((i) => i.id === fixture.node).title));
  assert.deepEqual(snapshot.canvasItems.filter((item) => !beforeIds.has(item.id)).map((item) => item.id), [output.id]);
  assert.equal(snapshot.canvasItems.filter((item) => item.kind === "timeline").length, timelineCount + 1);
  const exportedAsset = snapshot.assets.find(
    (a) => a.id === output.binding.objectRef.assetId,
  );
  assert.equal(exportedAsset.provenance.sourceItemId, fixture.node);
  assert.equal(exportedAsset.provenance.editorDocumentId, firstDownloadTimeline.id);
  mark("exported");
  assert.equal(
    await dialog
      .getByRole("button", { name: "Add to timeline", exact: true })
      .count(),
    0,
  );
  await dialog.locator(".cw-domain-body").evaluate((e) => (e.scrollTop = 0));
  await page.waitForFunction(() => {
    const root = document.querySelector(".cw-character-workshop");
    return (
      root &&
      [...root.querySelectorAll("img")].every(
        (i) => i.complete && i.naturalWidth > 0,
      ) &&
      [...root.querySelectorAll(".cw-ws-player video")].every(
        (v) => v.readyState >= 2,
      )
    );
  });
  for (const [width, height] of [
    [1365, 768],
    [1280, 720],
    [1024, 768],
    [1920, 1080],
  ]) {
    await page.setViewportSize({ width, height });
    await page.waitForFunction(
      ({ width, height }) =>
        window.innerWidth === width && window.innerHeight === height &&
        document.querySelector(".cw-character-workshop .cw-ws-surface")
          .clientHeight > 100,
      { width, height },
    );
    await assertWorkshopFits();
    await page.screenshot({
      path: path.join(work, `workshop-en-${width}x${height}.png`),
    });
  }
  await page.setViewportSize({ width: 1365, height: 768 });
  const sourcePlayer = dialog.locator(".cw-ws-player video").first();
  const resultPlayer = dialog.locator(".cw-ws-player video").nth(1);
  await dialog.getByLabel("Source playhead", { exact: true }).fill("0.32");
  await page.waitForFunction(() =>
    [...document.querySelectorAll(".cw-ws-player video")].every(
      (v) => Math.abs(v.currentTime - 0.32) < 0.02,
    ),
  );
  await dialog.locator(".cw-ws-timeline").click({ position: { x: 25, y: 12 } });
  await page.keyboard.press("ArrowRight");
  assert.ok(
    Math.abs((await sourcePlayer.evaluate((v) => v.currentTime)) - 0.36) < 0.02,
  );
  await page.keyboard.press("ArrowLeft");
  assert.ok(
    Math.abs((await sourcePlayer.evaluate((v) => v.currentTime)) - 0.32) < 0.02,
  );
  for (let i = 0; i < 3; i++) await page.keyboard.down("ArrowRight");
  await page.keyboard.up("ArrowRight");
  assert.ok(
    Math.abs((await sourcePlayer.evaluate((v) => v.currentTime)) - 0.44) < 0.02,
    "Held keys repeat one frame at a time",
  );
  await dialog.getByLabel("Source playhead", { exact: true }).fill("0.32");
  const lane = dialog.locator('[data-track="source"]');
  const dragHead = async (fraction) => {
    const h = await lane.locator(".cw-ws-playhead").boundingBox();
    const r = await lane.boundingBox();
    await page.mouse.move(h.x + h.width / 2, h.y + h.height / 2);
    await page.mouse.down();
    const start = await sourcePlayer.evaluate((v) => v.currentTime);
    assert.equal(await sourcePlayer.evaluate((v) => v.paused), true);
    await page.mouse.move(
      h.x + h.width / 2 + r.width * fraction,
      h.y + h.height / 2,
    );
    await page.mouse.up();
    assert.ok(
      Math.abs(
        (await sourcePlayer.evaluate((v) => v.currentTime)) -
          (start + 3.2 * fraction),
      ) < 0.05,
      "Dragging the lane pointer seeks the source",
    );
  };
  await dragHead(0.2);
  await dialog.getByLabel("Source playhead", { exact: true }).fill("0");
  await sourcePlayer.evaluate((v) => {
    v.muted = true;
    v.playbackRate = 0.1;
    return v.play();
  });
  await dragHead(0.25);
  await sourcePlayer.evaluate((v) => (v.playbackRate = 1));
  await resultPlayer.evaluate((v) => v.play());
  await page.waitForFunction(() =>
    [...document.querySelectorAll(".cw-ws-player video")].every(
      (v) => !v.paused,
    ),
  );
  await resultPlayer.evaluate((v) => v.pause());
  await page.waitForFunction(() =>
    [...document.querySelectorAll(".cw-ws-player video")].every(
      (v) => v.paused,
    ),
  );
  await page.screenshot({
    path: path.join(work, "workshop-en.png"),
    fullPage: true,
  });
  const sourceTrack = dialog.locator('[data-track="source"]'),
    resultTrack = dialog.locator('[data-track="result"]');
  const clickRuler = async (visibleFraction) => {
    const ruler = await dialog.locator(".cw-ws-ruler").evaluate((element) => {
      const bounds = element.getBoundingClientRect();
      const scroll = element.closest(".cw-ws-track-scroll");
      const viewport = scroll.getBoundingClientRect();
      const label = element.previousElementSibling.getBoundingClientRect();
      return { left: bounds.left, top: bounds.top, width: bounds.width,
        visibleLeft: Math.max(bounds.left, label.right + 8),
        visibleRight: Math.min(bounds.right, viewport.left + scroll.clientWidth) };
    });
    const { duration, fps } = (await workshop()).data;
    const x = Math.round(ruler.visibleLeft + (ruler.visibleRight - ruler.visibleLeft) * visibleFraction);
    await page.mouse.click(x, ruler.top + 4);
    const expected = Math.round(duration * ((x - ruler.left) / ruler.width) * fps) / fps;
    await page.waitForFunction((time) => Math.abs(document.querySelector(".cw-ws-surface video").currentTime - time) < 0.005, expected);
    await assertPlayheadAligned();
  };
  await clickRuler(0.23);
  const split = dialog.getByRole("button", {
      name: "Split at playhead",
      exact: true,
    }),
    merge = dialog.getByRole("button", {
      name: "Merge selected segments",
      exact: true,
    });
  await sourceTrack
    .locator(".cw-ws-clip")
    .first()
    .click({ position: { x: 20, y: 10 } });
  await dialog.getByLabel("Source playhead", { exact: true }).fill("1.6");
  await assertPlayheadAligned();
  assert.equal(await split.isEnabled(), true);
  assert.ok(
    Math.abs((await sourcePlayer.evaluate((v) => v.currentTime)) - 1.6) < 0.02,
  );
  await resultTrack
    .locator(".cw-ws-clip")
    .first()
    .click({ button: "right", position: { x: 20, y: 10 } });
  assert.equal(await split.isEnabled(), false);
  await page.getByRole("menuitem", { name: "Use original video segment", exact: true }).waitFor();
  assert.equal(await page.getByRole("menuitem", { name: "Delete", exact: true }).count(), 0);
  await page.keyboard.press("Escape");
  assert.ok(
    Math.abs((await sourcePlayer.evaluate((v) => v.currentTime)) - 1.6) < 0.02,
  );
  await sourceTrack
    .locator(".cw-ws-clip")
    .first()
    .click({ button: "right", position: { x: 20, y: 10 } });
  await page
    .getByRole("menuitem", { name: "Split at playhead", exact: true })
    .click();
  const splitDocument = await waitWorkshop((d) => d.data.segments.length === 2);
  const sourceTrackClips = dialog.locator('[data-track="source"] .cw-ws-clip');
  await sourceTrackClips.nth(1).click({ button: "right" });
  await interactive();
  assert.equal(await sourceTrack.locator(".cw-ws-clip").count(), 2);
  assert.equal(await resultTrack.locator(".cw-ws-clip").count(), 2);
  const assertClipPlayback = async (track, index, expected) => {
    await track.locator(".cw-ws-clip").nth(index).click();
    await page.waitForFunction((time) => {
      const players = [...document.querySelectorAll(".cw-ws-player video")];
      return players.length === 2 && players.every((player) =>
        player.readyState >= 2 && player.paused && !player.seeking &&
        Math.abs(player.currentTime - time) < 0.005);
    }, expected);
    const position = await dialog.locator(".cw-ws-ruler").evaluate((ruler) => {
      const lane = ruler.getBoundingClientRect();
      const head = ruler.querySelector(".cw-ws-playhead").getBoundingClientRect();
      return (head.left + head.width / 2 - lane.left) / lane.width;
    });
    assert.ok(Math.abs(position * (await workshop()).data.duration - expected) < 0.015);
  };
  await assertClipPlayback(sourceTrack, 0, 0);
  const playerBounds = () => dialog.locator(".cw-ws-player .cw-ws-surface").evaluateAll((players) =>
    players.map((player) => {
      const { x, y, width, height } = player.getBoundingClientRect();
      return { x, y, width, height };
    }));
  const boundPlayerBounds = await playerBounds();
  const selectedSource = sourceTrack.locator('.cw-ws-clip[aria-pressed="true"]');
  await dragHead(0.65);
  assert.equal(await selectedSource.getAttribute("data-segment-id"), splitDocument.data.segments[1].id);
  await dragHead(-0.4);
  assert.equal(await selectedSource.getAttribute("data-segment-id"), splitDocument.data.segments[0].id);
  await assertClipPlayback(resultTrack, 1, 1.6);
  assert.deepEqual(await playerBounds(), boundPlayerBounds, "Switching clips keeps both players the same size");
  await assertClipPlayback(sourceTrack, 0, 0);
  await dialog.getByLabel("Source playhead", { exact: true }).fill("1.2");
  await sourcePlayer.evaluate((v) => v.play());
  await page.waitForFunction(() => {
    const source = document.querySelector(".cw-ws-surface video");
    return !source.paused && source.currentTime > 1.75;
  });
  await sourcePlayer.evaluate((v) => v.pause());
  await resultTrack.locator(".cw-ws-clip").nth(1)
    .click({ button: "right", position: { x: 20, y: 10 } });
  await page.getByRole("menuitem", { name: "Use original video segment", exact: true }).click();
  await waitWorkshop((d) => d.data.segments[1].intent === "keep");
  await resultTrack.locator(".cw-ws-clip").nth(1)
    .click({ button: "right", position: { x: 20, y: 10 } });
  await page.getByRole("menuitem", { name: "Stop keeping source segment", exact: true }).click();
  await waitWorkshop((d) => d.data.segments[1].resultClips?.length === 0);
  await interactive();
  await dialog.getByLabel("Source playhead", { exact: true }).fill("1.2");
  await sourcePlayer.evaluate((v) => v.play());
  await page.waitForFunction(() => {
    const source = document.querySelector(".cw-ws-surface video");
    return !source.paused && source.currentTime > 1.75 &&
      document.querySelectorAll(".cw-ws-surface video").length === 1 &&
      document.querySelector(".cw-ws-result-hint");
  }).catch(async (error) => {
    const playback = await sourcePlayer.evaluate((v) => ({ currentTime: v.currentTime, paused: v.paused, ended: v.ended }));
    throw new Error(`Source did not play through the empty result segment: ${JSON.stringify(playback)}`, { cause: error });
  });
  await sourcePlayer.evaluate((v) => v.pause());
  await dialog.locator(".cw-ws-timeline").focus();
  await page.keyboard.press("Control+z");
  await waitWorkshop((d) => d.data.segments[1].intent === "keep");
  await interactive();
  await page.keyboard.press("Control+z");
  await waitWorkshop((d) => d.data.segments[1].resultClips?.length === 1);
  await interactive();
  await dialog.getByLabel("Source playhead", { exact: true }).fill("1.6");
  assert.ok(
    Math.abs((await sourcePlayer.evaluate((v) => v.currentTime)) - 1.6) < 0.02,
  );
  await sourceTrack
    .locator(".cw-ws-clip")
    .first()
    .click({ position: { x: 20, y: 10 } });
  await dialog.getByLabel("Source playhead", { exact: true }).fill("1.6");
  assert.equal(await selectedSource.getAttribute("data-segment-id"), splitDocument.data.segments[1].id);
  await sourceTrack
    .locator(".cw-ws-clip")
    .first()
    .click({ modifiers: ["Control"], position: { x: 20, y: 10 } });
  assert.equal(await sourceTrack.locator('[aria-pressed="true"]').count(), 2);
  await interactive();
  assert.equal(await merge.isEnabled(), true);
  await merge.click();
  const merged = await waitWorkshop((d) => d.data.segments.length === 1);
  await interactive();
  await dialog.locator(".cw-ws-timeline").focus();
  await page.keyboard.press("Control+z");
  await waitWorkshop((d) => d.data.segments.length === 2);
  await interactive();
  assert.equal(await resultTrack.locator(".cw-ws-clip").count(), 2);
  await interactive();
  await page.keyboard.press("Control+z");
  await waitWorkshop((d) => d.data.segments.length === 1);
  await interactive();
  await page.keyboard.press("Control+y");
  await waitWorkshop((d) => d.data.segments.length === 2);
  await interactive();
  await page.keyboard.press("Control+y");
  const redone = await waitWorkshop((d) => d.data.segments.length === 1);
  assert.deepEqual(redone.data.segments, merged.data.segments);
  assert.deepEqual(redone.data.runs, merged.data.runs);
  assert.ok(
    Math.abs((await sourcePlayer.evaluate((v) => v.currentTime)) - 1.6) < 0.02,
  );
  assert.equal(
    merged.data.segments[0].resultClips[0].runId,
    merged.data.runs.find((r) => r.kind === "video").id,
  );
  const pane = dialog.locator(".cw-ws-track-scroll"),
    laneWidth = await sourceTrack.evaluate((el) => el.clientWidth);
  const canvasTransform = await page
    .locator(".react-flow__viewport")
    .evaluate((el) => el.style.transform);
  const zoomSlider = dialog.getByRole("slider", { name: "Timeline zoom" });
  await zoomSlider.fill("3");
  assert.ok(Math.abs(await sourceTrack.evaluate((el) => el.clientWidth) - laneWidth * 3) < 3);
  await zoomSlider.press("ArrowRight");
  assert.equal(await zoomSlider.inputValue(), "3.1");
  await assertPlayheadAligned();
  await zoomSlider.fill("1");
  await pane.hover();
  await page.keyboard.down("Control");
  await page.mouse.wheel(0, -350);
  await page.keyboard.up("Control");
  await page.waitForFunction(
    (width) =>
      document.querySelector('[data-track="source"]').clientWidth > width * 1.5,
    laneWidth,
  );
  await pane.evaluate((el) => { el.scrollLeft = 180; });
  await clickRuler(0.62);
  await assertPlayheadAligned();
  assert.equal(
    await page
      .locator(".react-flow__viewport")
      .evaluate((el) => el.style.transform),
    canvasTransform,
  );
  await page.keyboard.down("Control");
  await page.mouse.wheel(0, 2000);
  await page.keyboard.up("Control");
  await page.waitForFunction(
    (width) =>
      Math.abs(
        document.querySelector('[data-track="source"]').clientWidth - width,
      ) < 2,
    laneWidth,
  );
  await dialog.getByLabel("Source playhead", { exact: true }).fill("1.6");
  const beforeKeep = (await workshop()).revision;
  await interactive();
  const canceledReplace = page.waitForEvent("dialog").then((d) => d.dismiss());
  await sourceTrack
    .locator(".cw-ws-clip")
    .first()
    .click({ button: "right", position: { x: 20, y: 10 } });
  await page
    .getByRole("menuitem", { name: "Keep segment in result", exact: true })
    .click();
  await canceledReplace;
  assert.equal((await workshop()).revision, beforeKeep);
  await interactive();
  const acceptedReplace = page.waitForEvent("dialog").then((d) => d.accept());
  await sourceTrack
    .locator(".cw-ws-clip")
    .first()
    .click({ button: "right", position: { x: 20, y: 10 } });
  await page
    .getByRole("menuitem", { name: "Keep segment in result", exact: true })
    .click();
  await acceptedReplace;
  await waitWorkshop((d) => d.data.segments[0].intent === "keep");
  await resultTrack
    .locator(".cw-ws-clip")
    .first()
    .click({ button: "right", position: { x: 20, y: 10 } });
  const switchCandidate = page.getByRole("menuitem", { name: "Switch candidate clip", exact: true });
  await switchCandidate.click();
  const submenu = page.getByRole("menu", { name: "Switch candidate clip", exact: true });
  await submenu.waitFor();
  assert.equal(await submenu.locator("button").count(), 1);
  await submenu.getByRole("menuitemradio", { name: /^Video \d+ · Candidate ready$/ }).click();
  const placed = await waitWorkshop((d) => Boolean(d.data.segments[0].selectedRunId));
  assert.equal(placed.data.segments[0].adoptedRunId, null);
  await resultTrack
    .locator(".cw-ws-clip")
    .first()
    .click({ button: "right", position: { x: 20, y: 10 } });
  await page.getByRole("menuitem", { name: "Adopt current clip", exact: true }).click();
  await waitWorkshop((d) => d.data.segments[0].adoptedRunId === placed.data.segments[0].selectedRunId);
  assert.ok(
    Math.abs((await sourcePlayer.evaluate((v) => v.currentTime)) - 1.6) < 0.02,
  );
  await page.reload();
  mark("reload");
  await assertOpenVisible();
  await page.locator(`.react-flow__node[data-id="${output.id}"]`).waitFor();
  assert.equal(
    await page.locator(`.react-flow__edge[data-id^="publication:${output.id}:"]`).count(),
    1,
  );
  await card.locator(".cw-domain-card-preview").dblclick();
  await page
    .getByRole("dialog")
    .getByText("Adopted", { exact: true })
    .first()
    .waitFor();
  await page
    .getByRole("dialog")
    .getByLabel("Close", { exact: false })
    .first()
    .click();
  for (const [width, height] of [
    [240, 120],
    [480, 280],
    [352, 198],
  ]) {
    await page.evaluate(
      async ({ project, node, width, height }) => {
        const { creationClient, objectVersion } =
          await import("/src/backend/creationClient.ts");
        const client = creationClient(project);
        const snapshot = client.snapshot ?? await client.refresh();
        const item = snapshot.canvasItems.find((i) => i.id === node);
        await client.command("canvas.update", { itemId: node, width, height }, [
          objectVersion("canvas_item", item),
        ]);
      },
      { ...fixture, width, height },
    );
    await page.waitForFunction(
      ({ node, width }) =>
        document.querySelector(`[data-id="${node}"]`).style.width ===
        `${width}px`,
      { node: fixture.node, width },
    );
    await assertOpenVisible();
  }
  await card
    .getByRole("button", { name: "Open workshop", exact: true })
    .focus();
  await page.keyboard.press("Enter");
  await dialog.waitFor();
  await dialog.getByLabel("Close", { exact: false }).first().click();
  await page.evaluate(() =>
    localStorage.setItem("opendirector.locale.v1", "zh-CN"),
  );
  await page.reload();
  await assertOpenVisible();
  await page.screenshot({
    path: path.join(work, "workshop-canvas-zh.png"),
    fullPage: true,
  });
  await page.getByRole("button", { name: "进入工坊", exact: true }).click();
  await page
    .getByRole("dialog")
    .getByText("角色参考素材", { exact: true })
    .waitFor();
  await page.waitForFunction(() => {
    const root = document.querySelector(".cw-character-workshop");
    return (
      root &&
      [...root.querySelectorAll("img")].every(
        (i) => i.complete && i.naturalWidth > 0,
      ) &&
      [...root.querySelectorAll(".cw-ws-player video")].every(
        (v) => v.readyState >= 2,
      )
    );
  });
  await page.screenshot({
    path: path.join(work, "workshop-zh.png"),
    fullPage: true,
  });
  await assertWorkshopFits();
  await dialog.locator('[data-track="result"] .cw-ws-clip').first().click({ button: "right" });
  await page.getByRole("menuitem", { name: "使用原视频片段", exact: true }).waitFor();
  await page.getByRole("menuitem", { name: "更换候选片段", exact: true }).click();
  await page.getByRole("menu", { name: "更换候选片段", exact: true }).waitFor();
  await page.getByRole("menuitem", { name: "采纳当前片段", exact: true }).waitFor();
  await page.keyboard.press("Escape");
  await openPrompt();
  assert.equal(await dialog.getByRole("textbox", { name: "视频生成提示词", exact: true }).isEditable(), true);
  assert.equal(await dialog.getByRole("button", {
    name: /^(编辑下次生成草稿|查看候选提交提示词)$/,
  }).count(), 0);
  const workshopPalette = await dialog.evaluate((el) => ({
    surface: getComputedStyle(el).backgroundColor,
    lane: getComputedStyle(el).getPropertyValue("--cw-timeline-lane"),
  }));
  await page.evaluate(() =>
    document.documentElement.setAttribute("data-theme", "light"),
  );
  await assertWorkshopFits();
  assert.notEqual(
    await dialog.evaluate((el) =>
      getComputedStyle(el).getPropertyValue("--cw-timeline-lane"),
    ),
    workshopPalette.lane,
  );
  await page.screenshot({ path: path.join(work, "workshop-light-zh.png") });
  await dialog.getByLabel("原片播放头", { exact: true }).fill("0");
  const chineseBox = dialog.locator('.cw-ws-box[data-binding="A"]');
  await assertSelectionStyle(chineseBox);
  assert.equal(await chineseBox.getByRole("textbox", { name: "选框名称" }).inputValue(), "原角色A");
  assert.equal(await chineseBox.locator('select option[value=""]').textContent(), "选择替换角色");
  await dialog
    .getByRole("button", { name: "关闭选框（原角色A）", exact: true })
    .click();
  const removed = await waitWorkshop(
    (d) => d.data.segments[0].bindings[0]?.anchors.length === 1,
  );
  assert.equal(removed.data.segments[0].adoptedRunId, null);
  await openExecution();
  await assertDisclosureStyle();
  await openPrompt();
  await dialog
    .getByRole("textbox", { name: "视频生成提示词", exact: true })
    .scrollIntoViewIfNeeded();
  await page.waitForFunction(
    () =>
      !document.querySelector(".cw-ws-characters > button")?.disabled &&
      [...document.querySelectorAll(".cw-ws-player video")].every(
        (v) => v.readyState >= 2,
      ),
  );
  await page.screenshot({ path: path.join(work, "prompt-details-zh.png") });
  await dialog
    .getByRole("button", { name: "展开视频生成提示词", exact: true })
    .click();
  const expandedPrompt = page.getByRole("dialog").last();
  await assertCanvasOnly(expandedPrompt);
  const promptButtonBox = await expandedPrompt.getByRole("button", { name: "生成英文提示词", exact: true }).boundingBox();
  const promptTextBox = await expandedPrompt.getByRole("textbox", { name: "视频生成提示词", exact: true }).boundingBox();
  assert.ok(promptButtonBox.height <= 24 && promptTextBox.y - promptButtonBox.y - promptButtonBox.height >= 6);
  const priorPromptId = (await workshop()).data.runs.at(-1).id;
  await expandedPrompt
    .getByRole("button", { name: "生成英文提示词", exact: true })
    .click();
  await waitWorkshop(
    (d) =>
      d.data.runs.at(-1).id !== priorPromptId &&
      d.data.runs.at(-1).kind === "prompt" &&
      (d.data.runs.at(-1).promptLanguage ?? "en") === "en" &&
      d.data.runs.at(-1).status === "succeeded",
  );
  await expandedPrompt
    .getByRole("button", { name: "生成中文提示词", exact: true })
    .waitFor();
  await expandedPrompt
    .getByRole("textbox", { name: "视频生成提示词", exact: true })
    .fill("Expanded auto-save draft");
  await waitWorkshop(
    (d) => d.data.segments[0].promptOverride === "Expanded auto-save draft",
  );
  await expandedPrompt.getByLabel("关闭编辑器", { exact: true }).click();
  await dialog
    .getByRole("button", { name: "展开人物分析记录", exact: true })
    .click();
  assert.equal(
    await page
      .getByRole("dialog")
      .last()
      .getByRole("textbox")
      .getAttribute("readonly"),
    "",
  );
  await page
    .getByRole("dialog")
    .last()
    .getByLabel("关闭编辑器", { exact: true })
    .click();
  await dialog
    .getByRole("button", { name: "展开补充替换要求", exact: true })
    .click();
  await page
    .getByRole("dialog")
    .last()
    .getByRole("textbox")
    .fill("Keep original camera and motion");
  await waitWorkshop((d) => d.data.segments[0].rules === "Keep original camera and motion");
  await page
    .getByRole("dialog")
    .last()
    .getByLabel("关闭编辑器", { exact: true })
    .click();
  await page.evaluate(() =>
    document.documentElement.setAttribute("data-theme", "dark"),
  );
  const bindingHeights = await dialog
    .locator(".cw-ws-bindings")
    .evaluate((el) => ({
      source: el.querySelector(".cw-ws-source-person").getBoundingClientRect()
        .height,
      target: el.querySelector(".cw-ws-target-person").getBoundingClientRect()
        .height,
    }));
  assert.equal(bindingHeights.source, bindingHeights.target);
  assert.ok(bindingHeights.source <= 28);
  const scope = dialog.getByLabel("替换范围", { exact: true });
  assert.equal(await scope.inputValue(), "whole");
  assert.deepEqual(await scope.locator("option").allTextContents(), [
    "角色整体", "只换头", "只换脸",
  ]);
  const keyframeOption = dialog.getByRole("checkbox", { name: "关键帧参考", exact: true });
  assert.equal(await keyframeOption.evaluate((input) => Boolean(
    input.compareDocumentPosition(document.querySelector(".cw-ws-replacement-scope")) &
    Node.DOCUMENT_POSITION_PRECEDING
  )), true);
  assert.equal(await keyframeOption.isChecked(), false);
  await keyframeOption.check();
  await dialog.getByLabel("图片编辑模型", { exact: true }).selectOption({ label: "fixture-image" });
  await page.request.post(`${base}/api/creation-test-gate`, {
    headers: { "X-OpenDirector-Request": "1" },
    data: { open: false, videoOnly: true },
  });
  const latestVideo = (d) => d.data.runs.filter((run) => run.kind === "video").at(-1);
  const reuseDialog = page.getByRole("dialog", { name: "复用关键帧参考图", exact: true });
  const reuseCards = reuseDialog.locator(".cw-ws-reuse-card");
  const confirmReuse = () => reuseDialog.getByRole("button", { name: "确认", exact: true }).click();
  for (const mode of ["current", "batch"]) {
    const selectedScope = mode === "current" ? "head" : "face";
    await scope.selectOption(selectedScope);
    await waitWorkshop((d) => d.data.replacementScope === selectedScope);
    await dialog.getByRole("button", {
      name: mode === "current" ? "生成当前片段" : /生成全部片段/,
      exact: mode === "current",
    }).click();
    const started = await waitWorkshop((d) =>
      latestVideo(d)?.replacementScope === selectedScope && latestVideo(d)?.status === "generating",
    );
    if (mode === "current") {
      const video = latestVideo(started);
      assert.ok(video.useKeyframePreviews);
      assert.ok(video.prompt.includes("Expanded auto-save draft"));
      assert.ok(!started.data.segments[0].promptOverride);
      const keyframe = started.data.runs.find((run) => run.id === video.frameReferenceRunIds[0]);
      assert.ok(keyframe?.keyframeOnly && keyframe.status === "succeeded");
      const sourcePlayhead = dialog.getByLabel("原片播放头", { exact: true });
      await sourcePlayhead.fill(String(keyframe.previewTime));
      const thumb = dialog.locator(".cw-ws-keyframe-open").first();
      await thumb.waitFor();
      const bounds = await thumb.boundingBox();
      const keyframeActions = dialog.locator(".cw-ws-keyframe-actions button");
      assert.equal(await keyframeActions.count(), 2);
      assert.match(await keyframeActions.first().getAttribute("aria-label"), /^删除此关键帧参考图/);
      const regenerate = keyframeActions.last();
      assert.match(await regenerate.getAttribute("aria-label"), /^重新生成此图/);
      assert.ok((await keyframeActions.first().boundingBox()).y < (await regenerate.boundingBox()).y);
      assert.equal(bounds.width, 44);
      assert.equal(bounds.height, 44);
      await thumb.hover();
      await page.getByRole("tooltip").getByText("当前关键帧替换效果图", { exact: true }).waitFor();
      await page.locator(".cw-ws-thumb-preview").waitFor();
      assert.equal(await thumb.evaluate((el) => getComputedStyle(el).backgroundColor), "rgba(0, 0, 0, 0)");
      const published = await waitWorkshop((d) => d.data.publishedPreviews?.some((a) => a.assetId === keyframe.result.assetId));
      assert.ok(published.inputConnections.some((edge) => edge.asset.assetId === keyframe.result.assetId));
      const at = started.data.runs.filter((run) => video.frameReferenceRunIds.includes(run.id)).map((run) => run.previewTime);
      const away = Array.from({ length: at.length + 1 }, (_, frame) => frame / started.data.fps)
        .find((time) => at.every((marked) => Math.abs(marked - time) > 0.5 / started.data.fps));
      await sourcePlayhead.fill(String(away));
      await thumb.waitFor({ state: "hidden" });
      await sourcePlayhead.fill(String(keyframe.previewTime));
      await thumb.click();
      await page.locator(".cw-ws-thumb-preview").waitFor();
      assert.equal((await workshop()).data.publishedPreviews.length, 1);
    }
    for (let tries = 0; tries < 100; tries++) {
      const snapshot = await state();
      const row = latestVideo(snapshot.editorDocuments.find((d) => d.kind === "character_workshop"));
      if (snapshot.jobs.some((j) => j.id === row.jobId && j.externalTaskId))
        break;
      await page.waitForTimeout(100);
      if (tries === 99)
        throw new Error("Fixture submission receipt was not recorded");
    }
    const cancelName = mode === "current" ? "取消生成" : "取消生成已绑定片段";
    await dialog
      .getByRole("button", { name: cancelName, exact: true })
      .waitFor();
    assert.equal(
      await dialog.locator(".cw-ws-generation-progress").isVisible(),
      true,
    );
    assert.equal(
      await dialog
        .locator(".cw-ws-player")
        .last()
        .locator(".cw-ws-surface > p")
        .count(),
      0,
    );
    assert.equal(
      await dialog.locator(".cw-ws-toolbar button:enabled").count(),
      1,
    );
    assert.equal(await scope.isDisabled(), true);
    if (mode === "current") {
      const running = latestVideo(started);
      const older = started.data.runs.findLast((r) =>
        r.segmentId === running.segmentId && r.kind === "video" &&
        r.status === "succeeded" && r.result && !r.candidateHidden,
      );
      assert.ok(older);
      const candidateMenu = dialog.getByRole("button", { name: "结果候选", exact: true });
      const resultPlayer = dialog.locator(".cw-ws-player").last();
      const resultVideo = resultPlayer.locator("video");
      await candidateMenu.click();
      await page.getByRole("option", { name: `视频 ${older.candidateNumber} · 候选可预览` }).click();
      const expectedUrl = await page.evaluate(async ({ project, asset }) => {
        const { creationClient } = await import("/src/backend/creationClient.ts");
        return creationClient(project).mediaUrl(asset);
      }, { project: fixture.project, asset: older.result.assetId });
      await resultVideo.waitFor();
      await page.waitForFunction((url) =>
        document.querySelector(".cw-ws-player:last-child video")?.currentSrc === url,
      expectedUrl);
      await resultPlayer.locator(".cw-ws-generation-progress").waitFor({ state: "hidden" });
      await resultPlayer.hover();
      await resultPlayer.getByRole("button", { name: "播放", exact: true }).click();
      await resultPlayer.getByRole("button", { name: "暂停", exact: true }).click();
      const whilePreviewing = await workshop();
      assert.equal(latestVideo(whilePreviewing).status, "generating");
      assert.equal(whilePreviewing.data.segments[0].selectedRunId, started.data.segments[0].selectedRunId);
      await candidateMenu.click();
      await page.getByRole("option", { name: new RegExp(`^视频 ${running.candidateNumber} ·`) }).click();
      await resultPlayer.locator(".cw-ws-generation-progress").waitFor();
    }
    await page.screenshot({ path: path.join(work, `generating-${mode}.png`) });
    const [cancelReply] = await Promise.all([
      page.waitForResponse((response) =>
        response.url().includes("/workshops/") &&
        response.request().method() === "POST" &&
        response.request().postDataJSON()?.action === "cancel" &&
        response.ok()),
      dialog.getByRole("button", { name: cancelName, exact: true }).click(),
    ]);
    const cancelled = await cancelReply.json();
    await waitWorkshop((d) => d.revision >= cancelled.revision && latestVideo(d)?.status === "cancelled");
    await dialog
      .locator(".cw-ws-generation-progress")
      .waitFor({ state: "hidden" });
    if (mode === "current") {
      const before = await workshop();
      const ids = latestVideo(before).frameReferenceRunIds;
      for (const name of ["生成当前片段", /生成全部片段/]) {
        await dialog.getByRole("button", { name }).click();
        await assertCanvasOnly(reuseDialog);
        assert.equal(await reuseCards.count(), ids.length);
        assert.match(await reuseCards.first().innerText(), /片段 1 · \d\d:\d\d\.\d\d/);
        await reuseCards.first().locator("img").waitFor();
        const selectAll = reuseDialog.getByRole("checkbox", { name: "全选", exact: true });
        await selectAll.check();
        assert.equal(await reuseCards.locator('[aria-checked="true"]').count(), ids.length);
        await selectAll.uncheck();
        assert.equal(await reuseCards.locator('[aria-checked="false"]').count(), ids.length);
        await reuseDialog.getByRole("button", { name: "取消", exact: true }).click();
        await reuseDialog.waitFor({ state: "hidden" });
        assert.equal((await workshop()).revision, before.revision);
      }
    }
  }
  await page.request.post(`${base}/api/creation-test-gate`, {
    headers: { "X-OpenDirector-Request": "1" },
    data: { open: true },
  });
  const visibleCandidates = (d) => d.data.runs.filter((run) =>
    run.segmentId === d.data.segments[0].id && run.kind === "video" && !run.candidateHidden,
  );
  const generateButton = dialog.getByRole("button", { name: "生成当前片段", exact: true });
  if (!(await generateButton.isVisible()))
    await page.getByRole("button", { name: "进入工坊", exact: true }).click();
  const nextVideo = async () => {
    const before = latestVideo(await workshop());
    const reuse = await keyframeOption.isChecked() && before?.frameReferenceRunIds?.length;
    await generateButton.click();
    if (reuse) {
      await reuseDialog.waitFor();
      await reuseCards.first().getByRole("checkbox").click();
      await confirmReuse();
    }
    return waitWorkshop((d) => {
      const row = latestVideo(d);
      return row && row.id !== before?.id && row.status === "succeeded";
    });
  };
  let filled;
  await keyframeOption.uncheck();
  for (let i = 0; i < 5; i++) {
    filled = await nextVideo();
    if (i === 0) {
      const unassisted = latestVideo(filled);
      assert.equal(unassisted.frameReferenceRunIds?.length ?? 0, 0);
      assert.ok(!unassisted.frameReferenceRunId);
      const previewSource = filled.data.runs.find((run) => run.keyframeOnly && run.status === "succeeded" &&
        run.segmentId === unassisted.segmentId && run.replacementScope === unassisted.replacementScope);
      assert.ok(previewSource?.previewAnchorId);
      await dialog.getByLabel("原片播放头", { exact: true }).fill(String(previewSource.previewTime));
      await dialog.locator(".cw-ws-keyframe-open").waitFor({ state: "hidden" });
      await keyframeOption.check();
    }
    if (visibleCandidates(filled).length === 5) break;
  }
  const full = visibleCandidates(filled);
  assert.equal(full.length, 5);
  assert.ok(full.every((run) => run.status === "succeeded"));
  const oldest = full.toSorted((a, b) => a.candidateNumber - b.candidateNumber)[0];
  const capacity = page.getByRole("dialog", { name: "确认删除候选", exact: true });
  await generateButton.click();
  await confirmReuse();
  await capacity.getByText(new RegExp(`(视频|效果图) ${oldest.candidateNumber}将被删除`)).waitFor();
  await capacity.getByRole("button", { name: "取消", exact: true }).click();
  assert.equal((await workshop()).revision, filled.revision);
  await generateButton.click();
  await confirmReuse();
  await capacity.getByRole("checkbox", { name: "后续不再提醒" }).check();
  await capacity.getByRole("button", { name: "确认", exact: true }).click();
  const refilled = await waitWorkshop((d) => visibleCandidates(d).length === 5 && !visibleCandidates(d).some((run) => run.id === oldest.id) &&
    latestVideo(d).status === "succeeded");
  const renewed = latestVideo(refilled);
  assert.deepEqual(renewed.keyframeReuseRunIds, []);
  assert.ok(renewed.frameReferenceRunIds.every((id) => !latestVideo(filled).frameReferenceRunIds.includes(id)));
  assert.equal(visibleCandidates(await nextVideo()).length, 5);
  await keyframeOption.uncheck();
  const replacing = page.waitForEvent("filechooser");
  await dialog.locator(".cw-ws-surface").first().hover();
  await dialog.getByRole("button", { name: "重新上传视频", exact: true }).click();
  await (await replacing).setFiles(source);
  await waitWorkshop(
    (d) =>
      d.data.segments.length === 1 && d.data.segments[0].bindings.length === 0,
  );
  await interactive();
  await dialog
    .getByRole("textbox", { name: "补充替换要求（可选）", exact: true })
    .fill("Save when closing immediately");
  const rulesFocus = await dialog
    .locator(".cw-ws-rules-field input")
    .evaluate((el) => {
      const s = getComputedStyle(el);
      return {
        outline: s.outlineStyle,
        shadow: s.boxShadow,
        placeholder: el.placeholder,
      };
    });
  assert.deepEqual(rulesFocus, {
    outline: "none",
    shadow: "none",
    placeholder: "例如：“给人物右侧脸颊添加一颗黑痣”或“去除视频右上角的水印”。",
  });
  await dialog.getByLabel("关闭编辑器", { exact: true }).click();
  await waitWorkshop((d) => d.data.segments[0].rules === "Save when closing immediately");
  await page.getByRole("button", { name: "进入工坊", exact: true }).click();
  await dialog
    .getByRole("textbox", { name: "补充替换要求（可选）", exact: true })
    .waitFor();
  assert.equal(await scope.inputValue(), "face");
  assert.equal(
    await dialog
      .getByRole("textbox", { name: "补充替换要求（可选）", exact: true })
      .inputValue(),
    "Save when closing immediately",
  );
  const conflict = await page.evaluate(async (projectId) => {
    const { request, json } = await import("/src/backend/api.ts");
    const root = `/creation/projects/${projectId}`;
    let doc = (await request(root)).editorDocuments.find((item) => item.kind === "character_workshop");
    const act = async (action, fields) => {
      doc = await request(`${root}/workshops/${doc.id}`, json("POST", {
        action, operationId: crypto.randomUUID(), revision: doc.revision, ...fields,
      }));
      return doc;
    };
    const first = doc.data.characters[0];
    const second = { ...first, id: crypto.randomUUID(), name: "Other character" };
    await act("save", { data: { ...doc.data, characters: [...doc.data.characters, second] } });
    const segmentId = doc.data.segments[0].id;
    const box = { x: 0.1, y: 0.1, width: 0.5, height: 0.5 };
    await act("anchor", { segmentId, characterId: first.id, time: 0.2, box });
    await act("anchor", { segmentId, characterId: second.id, time: 0.6, box });
    const result = await act("generate", { segmentId });
    return result.data.runs.at(-1).id;
  }, fixture.project);
  const warning = dialog.locator('.cw-ws-result-error.is-warning[role="status"]');
  await warning.getByText("人物理解执行告警", { exact: true }).waitFor();
  await warning.getByText("识别到同一人物的选框绑定了不同的替换角色，请统一要替换的目标角色再重新生成。若继续当前任务，生成结果可能不符合预期。", { exact: true }).waitFor();
  assert.equal((await workshop()).data.runs.find((run) => run.id === conflict).jobId, null);
  const resumePath = `**/api/creation/projects/${fixture.project}/workshops/*`;
  let resumeRequests = 0;
  let releaseResume;
  const resumeGate = new Promise((resolve) => { releaseResume = resolve; });
  const holdResume = async (route) => {
    if (route.request().method() === "POST" && route.request().postDataJSON()?.action === "resume") {
      resumeRequests++;
      await resumeGate;
    }
    await route.continue();
  };
  await page.route(resumePath, holdResume);
  try {
    const resume = warning.getByRole("button", { name: "继续此任务", exact: true });
    await Promise.all([
      page.waitForRequest((request) => request.url().includes("/workshops/") &&
        request.method() === "POST" && request.postDataJSON()?.action === "resume"),
      resume.evaluate((button) => { button.click(); button.click(); }),
    ]);
    const resuming = dialog.locator(".cw-ws-generation-progress");
    await resuming.getByText("正在继续此任务…", { exact: true }).waitFor();
    await resuming.locator(".cw-ws-tick-spinner").waitFor();
    await warning.waitFor({ state: "hidden" });
    releaseResume();
    const continued = await waitWorkshop((doc) => doc.data.runs.some((run) => run.id === conflict && run.status === "succeeded"));
    assert.equal(continued.data.runs.find((run) => run.id === conflict).continueBindingConflict, true);
    assert.equal(resumeRequests, 1);
  } finally {
    releaseResume();
    await page.unroute(resumePath, holdResume);
  }
  await warning.waitFor({ state: "hidden" });
  await page.evaluate(async (projectId) => {
    const { request, json } = await import("/src/backend/api.ts");
    const root = `/creation/projects/${projectId}`;
    const doc = (await request(root)).editorDocuments.find((item) => item.kind === "character_workshop");
    await request(`${root}/workshops/${doc.id}`, json("POST", {
      action: "split", operationId: crypto.randomUUID(), revision: doc.revision,
      segmentId: doc.data.segments[0].id, time: 1.6,
    }));
  }, fixture.project);
  const ruleClips = dialog.locator('[data-track="source"] .cw-ws-clip');
  await ruleClips.nth(1).waitFor();
  const segmentRules = dialog.locator(".cw-ws-rules-field input");
  await ruleClips.first().click();
  await segmentRules.fill("");
  await ruleClips.nth(1).click();
  await segmentRules.fill("Second segment only");
  await ruleClips.first().click();
  assert.equal(await segmentRules.inputValue(), "");
  await ruleClips.nth(1).click();
  assert.equal(await segmentRules.inputValue(), "Second segment only");
  await waitWorkshop((d) => !d.data.segments[0].rules && d.data.segments[1].rules === "Second segment only");
  const applyRules = dialog.locator(".cw-ws-rules-actions button:first-child");
  await ruleClips.first().click();
  assert.ok(await applyRules.isDisabled());
  await segmentRules.fill("Shared requirement");
  await applyRules.click();
  const updatedRules = await waitWorkshop((d) =>
    d.data.segments[1].rules === "Second segment only\nShared requirement");
  assert.equal(updatedRules.data.segments[0].rules, "Shared requirement");
  await applyRules.click();
  await interactive();
  assert.equal((await workshop()).data.segments[1].rules, "Second segment only\nShared requirement");
  const crossSegment = await page.evaluate(async (projectId) => {
    const { request, json } = await import("/src/backend/api.ts");
    const root = `/creation/projects/${projectId}`;
    let doc = (await request(root)).editorDocuments.find((item) => item.kind === "character_workshop");
    const act = async (action, fields) => {
      doc = await request(`${root}/workshops/${doc.id}`, json("POST", {
        action, operationId: crypto.randomUUID(), revision: doc.revision, ...fields,
      }));
    };
    const [earlier, later] = doc.data.segments;
    const characterId = doc.data.characters[0].id;
    const box = { x: 0.15, y: 0.15, width: 0.55, height: 0.55 };
    for (const segment of [earlier, later]) {
      for (const binding of segment.bindings)
        for (const anchor of binding.anchors)
          await act("deleteAnchor", { segmentId: segment.id, anchorId: anchor.id });
      await act("anchor", { segmentId: segment.id, characterId, time: segment.start + 0.2, box });
    }
    await act("generate", { segmentId: later.id, useKeyframePreviews: false });
    return { earlier: earlier.id, later: later.id, ready: doc.data.runs.at(-1).id };
  }, fixture.project);
  const otherSegment = await waitWorkshop((d) => d.data.runs.some((r) =>
    r.id === crossSegment.ready && r.status === "succeeded" && r.result,
  ));
  const secondReady = await page.evaluate(async ({ project, doc, segmentId }) => {
    const { request, json } = await import("/src/backend/api.ts");
    const next = await request(`/creation/projects/${project}/workshops/${doc.id}`, json("POST", {
      action: "generate", operationId: crypto.randomUUID(), revision: doc.revision, segmentId,
      useKeyframePreviews: false,
    }));
    return next.data.runs.at(-1).id;
  }, { project: fixture.project, doc: otherSegment, segmentId: crossSegment.later });
  await waitWorkshop((d) => d.data.runs.some((r) => r.id === secondReady && r.status === "succeeded"));
  const otherResult = otherSegment.data.runs.find((r) => r.id === crossSegment.ready);
  const expectedMediaUrl = () => page.evaluate(async ({ project, asset }) => {
    const { creationClient } = await import("/src/backend/creationClient.ts");
    return creationClient(project).mediaUrl(asset);
  }, { project: fixture.project, asset: otherResult.result.assetId });
  const progress = dialog.locator(".cw-ws-player").last().locator(".cw-ws-generation-progress");
  const gate = (open, failVideoSubmit = false) => page.request.post(`${base}/api/creation-test-gate`, {
    headers: { "X-OpenDirector-Request": "1" },
    data: { open, videoOnly: true, failVideoSubmit },
  });
  await gate(false);
  try {
    await ruleClips.first().click();
    await generateButton.click();
    const running = await waitWorkshop((d) => d.data.runs.some((r) =>
      r.segmentId === crossSegment.earlier && r.kind === "video" && r.status === "generating",
    ));
    const runningId = running.data.runs.find((r) => r.segmentId === crossSegment.earlier && r.status === "generating").id;
    await progress.waitFor();
    const previewMenu = dialog.getByRole("button", { name: "结果候选", exact: true });
    const olderLabel = `视频 ${otherResult.candidateNumber} · 候选可预览`;
    const checkOlderPreview = async () => {
      await previewMenu.filter({ hasText: olderLabel }).waitFor();
      await progress.waitFor({ state: "hidden" });
      await page.waitForFunction((url) => {
        const video = document.querySelector(".cw-ws-player:last-child video");
        return video?.readyState >= 1 && video.currentSrc === url;
      }, await expectedMediaUrl());
    };
    await ruleClips.nth(1).click();
    await previewMenu.click();
    await page.getByRole("option", { name: olderLabel }).click();
    await checkOlderPreview();
    for (const track of ["source", "result"]) {
      await ruleClips.first().click();
      await progress.waitFor();
      await dialog.locator(`[data-track="${track}"] .cw-ws-clip`).nth(1).click();
      await checkOlderPreview();
    }
    await page.reload();
    await page.getByRole("button", { name: "进入工坊", exact: true }).click();
    await ruleClips.first().click();
    await progress.waitFor();
    assert.equal((await workshop()).data.runs.find((r) => r.id === runningId).status, "generating");
    await ruleClips.nth(1).click();
    await checkOlderPreview();
  } finally {
    await gate(true);
  }
  await waitWorkshop((d) => !d.data.runs.some((r) => r.status === "generating"));
  await gate(true, true);
  await ruleClips.first().click();
  await generateButton.click();
  const failedSubmission = await waitWorkshop((d) => d.data.runs.some((r) => r.error === "workshop_submission_unknown"));
  const failedId = failedSubmission.data.runs.find((r) => r.error === "workshop_submission_unknown").id;
  await page.reload();
  await page.getByRole("button", { name: "进入工坊", exact: true }).click();
  await ruleClips.first().click();
  const retry = dialog.getByRole("button", { name: "重试提交", exact: true });
  await retry.click();
  const confirmRetry = page.getByRole("dialog").filter({ hasText: "确认重新生成" });
  await confirmRetry.waitFor();
  assert.equal(await confirmRetry.getByRole("checkbox").count(), 0);
  await confirmRetry.getByRole("button", { name: "取消", exact: true }).click();
  await retry.waitFor();
  assert.equal((await workshop()).data.runs.length, failedSubmission.data.runs.length);
  await retry.click();
  await confirmRetry.getByRole("button", { name: "确认", exact: true }).click();
  await waitWorkshop((d) => !d.data.runs.some((r) => r.id === failedId) && d.data.runs.at(-1).status === "succeeded");

  await gate(true, "referenceImage");
  await generateButton.click();
  const rejected = await waitWorkshop((d) => d.data.runs.at(-1)?.error === "workshop_video_image_moderation");
  const rejectedRun = rejected.data.runs.at(-1);
  const rejectedJob = (await state()).jobs.find((job) => job.id === rejectedRun.jobId);
  assert.equal(rejectedJob.externalTaskId, null);
  assert.equal(rejectedJob.resumeAllowed, false);
  const checkRejection = async (label, message, continueLabel) => {
    const resultError = dialog.locator(".cw-ws-result-error");
    await resultError.getByText(label, { exact: true }).waitFor();
    await resultError.getByText(message).waitFor();
    await resultError.locator("code").getByText("InputImageSensitiveContentDetected.PolicyViolation", { exact: true }).waitFor();
    await resultError.getByRole("button", { name: continueLabel, exact: true }).waitFor();
  };
  await checkRejection("参考图片可能涉及版权限制", /未指出具体哪一张/, "继续此任务");
  assert.ok(await generateButton.isEnabled());
  await page.evaluate(() => localStorage.setItem("opendirector.locale.v1", "en-US"));
  const projectProjection = new RegExp(`/api/creation/projects/${fixture.project}/(?:open-canvas|canvas)$`);
  await page.route(projectProjection, async (route) => {
    const response = await route.fetch();
    if (!response.ok()) return route.fulfill({ response });
    const projection = await response.json();
    const snapshot = projection.snapshot ?? projection;
    const document = snapshot.editorDocuments.find((d) => d.id === rejected.id);
    document.data.runs.find((r) => r.id === rejectedRun.id).error = "workshop_generation";
    await route.fulfill({ response, json: projection });
  });
  await page.reload();
  await page.getByRole("button", { name: "Open workshop", exact: true }).click();
  await dialog.locator('[data-track="source"] .cw-ws-clip').first().click();
  await checkRejection("Possible copyright restrictions on a reference image", /did not identify which image/, "Continue this task");
  const target = (await workshop()).data.characters[0];
  const otherId = crypto.randomUUID();
  let raced = false;
  let deleting = false;
  const concurrentEdit = async (route) => {
    const req = route.request();
    if (!raced && req.method() === "POST" && req.postDataJSON().action === "save") {
      raced = true;
      const current = await workshop();
      const [shot] = current.data.segments;
      const peer = { ...target, id: otherId, name: "Peer character" };
      const response = await page.request.post(req.url(), {
        headers: { "X-OpenDirector-Request": "1", "X-OpenDirector-Session": req.headers()["x-opendirector-session"] },
        data: { operationId: crypto.randomUUID(), revision: current.revision, ...(deleting ? {
          action: "anchor", segmentId: shot.id, characterId: otherId, time: shot.start + 0.2,
          box: { x: 0.75, y: 0.1, width: 0.2, height: 0.4 },
        } : {
          action: "save",
          data: { ...current.data, characters: [...current.data.characters.map((c) =>
            c.id === target.id ? { ...c, name: "Peer rename" } : c), peer] },
        }) },
      });
      assert.ok(response.ok(), await response.text());
    }
    await route.continue();
  };
  await page.route(workshopPath, concurrentEdit);
  await dialog.locator(`#workshop-views-${target.id}`).setInputFiles({
    name: "extra.png", mimeType: "image/png", buffer: await page.screenshot(),
  });
  const saved = await waitWorkshop((d) => d.data.characters.find((c) => c.id === target.id)?.images.length > target.images.length);
  assert.ok(raced && saved.data.characters.some((c) => c.id === otherId));
  assert.equal(saved.data.characters.find((c) => c.id === target.id).name, "Peer rename");

  // Bind the previously unused card while its deletion is in flight.
  deleting = true;
  raced = false;
  const peerCard = dialog.locator("article").filter({ has: page.locator(`#workshop-views-${otherId}`) });
  await peerCard.hover();
  await peerCard.getByRole("button", { name: "Delete this character card" }).click();
  await page.getByText("The workshop changed. Refresh and retry.").first().waitFor({ timeout: 5000 });
  await page.unroute(workshopPath, concurrentEdit);
  const afterConflict = (await workshop()).data;
  assert.ok(raced && afterConflict.characters.some((c) => c.id === otherId));
  assert.equal(afterConflict.segments[0].bindings.find((b) => b.characterId === otherId)?.anchors.length, 1);
  assert.deepEqual(failures, []);
  console.log(
    JSON.stringify({ ok: true, project: fixture.project, output: work }),
  );
} catch (error) {
  await page
    .screenshot({ path: path.join(work, "failure.png") })
    .catch(() => {});
  console.log(
    JSON.stringify(
      await page
        .evaluate(() => ({
          alerts: [...document.querySelectorAll('[role="alert"]')].map(
            (el) => el.textContent,
          ),
          drops: window.workshopDrops ?? [],
        }))
        .catch(() => ({})),
    ),
  );
  throw error;
} finally {
  const video = page.video();
  await page.close().catch(() => {});
  if (recording && video)
    await video.saveAs(path.join(work, "workshop-recording.webm")).catch(() => {});
  if (recording) {
    console.log(JSON.stringify({ videoMarks }));
  }
  await browser.close();
}
