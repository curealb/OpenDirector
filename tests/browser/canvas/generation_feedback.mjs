import test from "node:test";
import { addCanvasNode, collapseCanvasAssistant } from "../canvas_creation.mjs";
import { chooseGenerationModel } from "../providers/model_picker.mjs";
import assert from "node:assert/strict";
import { launchBrowser } from "../engine.mjs";
import { join } from "node:path";

test("generation_feedback", async () => {
  /** Isolated model double + real project storage. Deliberately stalled network reads. */

  const { chromium } = await import(
    process.env.PLAYWRIGHT_MODULE ?? "playwright-core"
  );
  const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
  const api = process.env.CREATION_API_URL ?? "http://127.0.0.1:8019";
  async function call(path, body) {
    const response = await fetch(api + path, {
      headers: {
        "X-OpenDirector-Request": "1",
        "Content-Type": "application/json",
      },
      ...(body ? { method: "POST", body: JSON.stringify(body) } : {}),
    });
    assert.ok(response.ok, await response.clone().text());
    return response.json();
  }
  async function until(check) {
    const deadline = Date.now() + 20000;
    while (Date.now() < deadline) {
      const value = await check();
      if (value) return value;
      await new Promise((resolve) => setTimeout(resolve, 50));
    }
    throw Error("Expected feedback or persisted task state not observed");
  }
  function gate() {
    let release;
    const wait = new Promise((resolve) => {
      release = resolve;
    });
    return { wait, release };
  }
  assert.equal((await call("/api/creation-test-health")).isolated, true);
  const config = await call("/api/model-configs", {
    kind: "video",
    modelId: `feedback-video-${crypto.randomUUID()}`,
    url: "http://127.0.0.1:12345/v1",
    apiKey: "",
    connectionType: "self_hosted",
    protocol: "vllm_omni",
    authMode: "none",
    videoAdapter: "standard",
    videoCapabilities: {
      outputs: [{ resolution: "480P", width: 832, height: 480, durations: [5] }],
      defaultResolution: "480P",
      defaultDuration: 5,
      dimensionStep: 2,
    },
  });
  const browser = await chromium.launch({
    headless: true,
    ...(process.env.CHROMIUM_PATH
      ? { executablePath: process.env.CHROMIUM_PATH }
      : {}),
    args: ["--no-sandbox"],
  });
  const errors = [];
  async function setup(kind = "image") {
    await call("/api/creation-test-gate", { open: false });
    const id = crypto.randomUUID();
    await call(`/api/creation/projects/${id}/commands`, {
      projectId: id,
      commandId: crypto.randomUUID(),
      type: "project.create",
      payload: { name: `Feedback ${id.slice(0, 8)}` },
    });
    const page = await browser.newPage({
      locale: "zh-CN",
      viewport: { width: 1500, height: 1000 },
    });
    // Skip the first-run model setup welcome; it covers the canvas.
    await page.addInitScript(() =>
      localStorage.setItem("opendirector.modelSetup.v1", "dismissed"),
    );
    page.setDefaultTimeout(15000);
    page.on("pageerror", (e) => errors.push(e.message));
    const state = () => call(`/api/creation/projects/${id}`);
    await page.goto(`${base}/ai-tool/ai-canvas/${id}`);
    await page.getByText("已保存到本机", { exact: true }).waitFor();
    await addCanvasNode(page, kind === "video" ? "视频" : "图片");
    await chooseGenerationModel(page, kind === "video" ? `config:${config.id}` : { label: "fixture-image" });
    await page
      .getByRole("textbox", { name: "生成提示词", exact: true })
      .fill("Feedback probe");
    await until(async () => {
      const s = await state();
      return (
        s.generationSpecs[0]?.prompt === "Feedback probe" &&
        s.generationSpecs[0]?.modelConfigId &&
        (kind !== "video" ||
          (s.generationSpecs[0].modelConfigId === config.id &&
            s.generationSpecs[0].parameters.videoMode === "first_frame"))
      );
    });
    await page.getByText("已保存到本机", { exact: true }).waitFor();
    return {
      page,
      id,
      state,
      submit: page.getByRole("button", { name: "提交生成", exact: true }),
      cancel: page.getByRole("button", { name: "取消生成", exact: true }),
      overlay: page.locator(".cw-generating"),
    };
  }
  try {
    if (!process.argv.includes("--tools-only")) {
      // Pending submission is visible immediately and prevents repeated intent.
      {
        const { page, state, submit, cancel, overlay } = await setup("video");
        const intentMode = (await state()).generationSpecs[0].parameters.videoMode;
        assert.equal(intentMode, "first_frame");
        const hold = gate();
        let submissions = 0;
        await page.route("**/commands", async (route) => {
          if (route.request().postDataJSON()?.type === "generation.submit") {
            submissions++;
            await hold.wait;
          }
          await route.continue();
        });
        await submit.evaluate((button) => {
          button.click();
          button.click();
        });
        await until(() => submissions === 1);
        await overlay.waitFor();
        assert.equal(await overlay.getAttribute("data-phase"), "submitting");
        assert.equal(await submit.count(), 0);
        assert.ok(await cancel.isVisible());
        const dock = page.locator(".cw-composer-dock").filter({ has: cancel });
        const locked = await dock.evaluate((element) => {
          const prompt = element.querySelector(".cw-prompt-input");
          const root = document.documentElement;
          const theme = root.getAttribute("data-theme");
          root.dataset.theme = "dark";
          const dark = getComputedStyle(prompt).color;
          root.dataset.theme = "light";
          const light = getComputedStyle(prompt).color;
          if (theme === null) root.removeAttribute("data-theme");
          else root.dataset.theme = theme;
          return {
            editable: prompt.getAttribute("contenteditable"),
            dark,
            light,
            enabled: [...element.querySelectorAll("button:enabled")]
              .filter(
                (button) =>
                  button.getClientRects().length &&
                  button.getAttribute("aria-disabled") !== "true",
              )
              .map((button) => button.getAttribute("aria-label")),
          };
        });
        assert.equal(locked.editable, "false");
        assert.equal(locked.dark, "rgb(125, 130, 145)");
        assert.equal(locked.light, "rgb(123, 130, 144)");
        assert.deepEqual(locked.enabled, ["取消生成"]);
        assert.equal(
          await dock
            .getByRole("button", { name: "提示词优化", exact: true })
            .isDisabled(),
          true,
        );
        assert.equal((await state()).jobs.length, 0);
        hold.release();
        await until(async () => (await state()).jobs.length === 1);
        await page.waitForTimeout(300);
        let snapshot = await state();
        assert.equal(snapshot.jobs.length, 1);
        assert.equal(submissions, 1);
        assert.equal(
          snapshot.generationSpecs[0].parameters.videoMode,
          intentMode,
        );
        assert.equal(
          snapshot.jobs[0].inputSnapshot.spec.parameters.videoMode,
          intentMode,
        );
        await call("/api/creation-test-gate", { open: true });
        await until(async () => (await state()).jobs[0]?.status === "succeeded");
        await overlay.waitFor({ state: "hidden" });
        snapshot = await state();
        assert.equal(snapshot.jobs[0].adopted, true);
        assert.ok(snapshot.generationSpecs[0].currentResultId);
        const result = snapshot.results[0];
        assert.ok(result);
        assert.ok(
          snapshot.assets.find((a) => a.id === result.asset.assetId).metadata
            .size > 0,
        );
        await page.reload();
        await page.getByText("已保存到本机", { exact: true }).waitFor();
        assert.equal((await state()).jobs.length, 1);
        assert.equal(await overlay.count(), 0);
        await page.close();
        console.log(
          "PASS video: immediate feedback, double click, effective mode, result and reload",
        );
      }
      {
        const { page, id, state, submit, cancel, overlay } = await setup();
        const assetBytes = async (assetId) => {
          const response = await fetch(
            `${api}/api/creation/projects/${id}/assets/${assetId}/content`,
            { headers: { "X-OpenDirector-Request": "1" } },
          );
          assert.ok(response.ok, await response.clone().text());
          return [...new Uint8Array(await response.arrayBuffer())];
        };
        const displayedBytes = async () =>
          until(async () => {
            const src = await page.evaluate(() => {
              const image = document.querySelector(
                ".react-flow__node .cw-image-preview",
              );
              return image instanceof HTMLImageElement &&
                image.complete &&
                image.naturalWidth > 0
                ? image.src
                : null;
            });
            if (!src) return null;
            return page.evaluate(async (source) => {
              const response = await fetch(source);
              return [...new Uint8Array(await response.arrayBuffer())];
            }, src);
          });
        const publishActivity = (jobId, stage, confirmedAt) =>
          call("/api/creation-test-activity", {
            projectId: id,
            jobId,
            ...(stage ? { stage } : {}),
            ...(confirmedAt === undefined ? {} : { confirmedAt }),
          });
        await call("/api/creation-test-gate", { open: false, imageColor: "orange" });
        await submit.click();
        const firstJob = await until(async () => {
          const snapshot = await state();
          const job = snapshot.jobs[0];
          return job?.externalTaskId?.startsWith("fixture-") ? job : null;
        });
        await overlay.waitFor();
        await until(
          async () => (await overlay.getAttribute("data-liveness")) === "confirmed",
        );
        const elapsed = overlay.locator(".cw-generating-elapsed");
        await elapsed.waitFor();
        const firstElapsed = await elapsed.textContent();
        assert.match(firstElapsed, /^\d{2}:\d{2}$/);
        await until(async () => (await elapsed.textContent()) !== firstElapsed);
        assert.match(
          await overlay.locator(".cw-generating-liveness").textContent(),
          /最近确认/,
        );
        assert.ok(await cancel.isVisible());
        if (await submit.count()) assert.equal(await submit.isEnabled(), false);

        await publishActivity(firstJob.id, "queued", Date.now());
        await until(async () => (await overlay.getAttribute("data-phase")) === "queued");
        assert.equal(await overlay.getAttribute("data-service-stage"), "queued");
        await overlay.getByText("排队中", { exact: true }).waitFor();
        assert.equal((await state()).jobs[0].liveStage, "queued");

        await publishActivity(firstJob.id, "running", Date.now());
        await until(
          async () =>
            (await overlay.getAttribute("data-phase")) === "generating" &&
            (await overlay.getAttribute("data-service-stage")) === "running",
        );
        await overlay.getByText("模型服务正在执行任务", { exact: true }).waitFor();
        assert.equal((await state()).jobs[0].liveStage, "running");

        await publishActivity(
          firstJob.id,
          "running",
          Date.now() - 60_000,
        );
        await until(async () => (await overlay.getAttribute("data-liveness")) === "stale");
        assert.match(
          await overlay.locator(".cw-generating-liveness").textContent(),
          /仍在检查/,
        );
        assert.ok(await cancel.isVisible());

        await call("/api/creation-test-gate", { open: true });
        await until(async () => (await state()).jobs[0]?.status === "succeeded");
        await overlay.waitFor({ state: "hidden" });
        let snapshot = await state();
        const firstSpec = snapshot.generationSpecs.find(
          (spec) => spec.id === snapshot.jobs[0].inputSnapshot.spec.id,
        );
        const firstResult = snapshot.results.find(
          (result) => result.id === firstSpec.currentResultId,
        );
        assert.ok(firstResult);
        assert.equal(snapshot.jobs[0].adopted, true);
        assert.equal(snapshot.jobs[0].liveStage, undefined);
        assert.equal(snapshot.jobs[0].liveConfirmedAt, undefined);
        const firstBytes = await assetBytes(firstResult.asset.assetId);
        assert.deepEqual(await displayedBytes(), firstBytes);

        await call("/api/creation-test-gate", { open: false, imageColor: "blue" });
        await submit.click();
        const secondJob = await until(async () => {
          const current = await state();
          const job = current.jobs[1];
          return current.jobs.length === 2 &&
            job?.externalTaskId?.startsWith("fixture-")
            ? job
            : null;
        });
        await overlay.waitFor();
        assert.ok(
          (await overlay.getAttribute("class")).includes("cw-generating-with-asset"),
        );
        await until(
          async () => (await overlay.getAttribute("data-liveness")) === "confirmed",
        );
        await overlay.locator(".cw-generating-elapsed").waitFor();
        await publishActivity(secondJob.id, "running", Date.now());
        await until(
          async () => (await overlay.getAttribute("data-service-stage")) === "running",
        );
        await call("/api/creation-test-gate", { open: true });
        await until(async () => (await state()).jobs[1]?.status === "succeeded");
        await overlay.waitFor({ state: "hidden" });
        snapshot = await state();
        const secondSpec = snapshot.generationSpecs.find(
          (spec) => spec.id === snapshot.jobs[1].inputSnapshot.spec.id,
        );
        const secondResult = snapshot.results.find(
          (result) => result.id === secondSpec.currentResultId,
        );
        assert.ok(secondResult);
        const secondBytes = await assetBytes(secondResult.asset.assetId);
        assert.notDeepEqual(firstBytes, secondBytes);
        assert.deepEqual(await displayedBytes(), secondBytes);

        await call("/api/creation-test-gate", { open: false, failNextImage: true });
        await submit.click();
        const failedJob = await until(async () => {
          const current = await state();
          const job = current.jobs[2];
          return current.jobs.length === 3 &&
            job?.externalTaskId?.startsWith("fixture-")
            ? job
            : null;
        });
        await overlay.waitFor();
        await overlay.locator(".cw-generating-elapsed").waitFor();
        await until(
          async () => (await overlay.getAttribute("data-liveness")) === "confirmed",
        );
        await call("/api/creation-test-gate", { open: true });
        await until(async () => (await state()).jobs[2]?.status === "failed");
        await overlay.waitFor({ state: "hidden" });
        snapshot = await state();
        assert.match(snapshot.jobs[2].errorDetails?.message ?? "", /Fixture image failure/);
        assert.equal(
          snapshot.generationSpecs.find(
            (spec) => spec.id === snapshot.jobs[1].inputSnapshot.spec.id,
          ).currentResultId,
          secondSpec.currentResultId,
        );
        assert.deepEqual(await displayedBytes(), secondBytes);
        await until(() => submit.isEnabled());
        await page.close();
        console.log(
          "PASS image feedback: elapsed, confirmed stages, stale hint, repeat, failure and displayed/saved image parity",
        );
      }
      // Accepted jobs and their terminal status do not wait for unrelated tool reads.
      {
        const { page, state, submit, cancel, overlay } = await setup();
        const hold = gate();
        let blocked = 0;
        await page.route("**/tool-tasks", async (route) => {
          blocked++;
          await hold.wait;
          await route.continue();
        });
        await submit.click();
        await until(async () => (await state()).jobs.length === 1);
        await until(() => blocked > 0);
        await overlay.waitFor();
        assert.ok(await cancel.isVisible());
        await cancel.click();
        await until(async () => (await state()).jobs[0]?.status === "cancelled");
        await overlay.waitFor({ state: "hidden" });
        assert.ok(await submit.isEnabled());
        hold.release();
        await page.close();
        console.log(
          "PASS image: stalled tool history cannot block accepted/cancelled status",
        );
      }
      // Cancel during delivery waits for that receipt and cancels the original job.
      {
        const { page, state, submit, cancel, overlay } = await setup();
        const hold = gate();
        let sent = 0;
        await page.route("**/commands", async (route) => {
          if (route.request().postDataJSON()?.type === "generation.submit") {
            sent++;
            await hold.wait;
          }
          await route.continue();
        });
        await submit.click();
        await until(() => sent === 1);
        await cancel.click();
        hold.release();
        await until(async () => (await state()).jobs[0]?.status === "cancelled");
        await overlay.waitFor({ state: "hidden" });
        assert.equal((await state()).jobs.length, 1);
        assert.equal(sent, 1);
        await page.close();
        console.log(
          "PASS cancel during delivery: original accepted task cancelled",
        );
      }
      {
        const { page, state, submit, cancel } = await setup();
        await page.locator(".react-flow__node").first().click();
        await page.getByRole("button", { name: "生成参数", exact: true }).click();
        await page.locator(".cw-count-options").getByRole("button", { name: "2", exact: true }).click();
        await page.getByRole("button", { name: "生成参数", exact: true }).click();
        const hold = gate();
        let sent = 0;
        const cancelled = [];
        await page.route("**/commands", async (route) => {
          const command = route.request().postDataJSON();
          if (command?.type === "generation.submit") {
            sent++;
            await hold.wait;
          }
          if (command?.type === "job.cancel") {
            cancelled.push(command.payload.jobId);
            if (cancelled.length === 1) {
              return route.fulfill({ status: 422, json: { detail: "fixture: first cancel rejected" } });
            }
          }
          await route.continue();
        });
        await submit.click();
        await until(() => sent === 1);
        await cancel.click();
        hold.release();
        await until(async () => {
          const { jobs } = await state();
          return jobs.length === 2 && jobs.some((job) => job.status === "cancelled");
        });
        assert.equal(new Set(cancelled).size, 2);
        assert.equal((await state()).jobs.find((job) => job.id === cancelled[1]).status, "cancelled");
        assert.equal(sent, 1);
        assert.ok((await state()).jobs.some((job) => job.id === cancelled[0] && job.status !== "cancelled"));
        await page.close();
        console.log("PASS batch cancel during delivery: rejection does not skip other jobs");
      }
      {
        const { page, id, state, submit, cancel } = await setup();
        await page.locator(".react-flow__node").first().click();
        await page.getByRole("button", { name: "生成参数", exact: true }).click();
        await page.locator(".cw-count-options").getByRole("button", { name: "2", exact: true }).click();
        await page.getByRole("button", { name: "生成参数", exact: true }).click();
        const sent = [];
        const cancelled = new Set();
        page.on("request", (request) => {
          if (request.method() !== "POST" || !new URL(request.url()).pathname.endsWith("/commands")) return;
          const command = request.postDataJSON();
          if (command?.type === "generation.submit") sent.push(command);
          if (command?.type === "job.cancel") cancelled.add(command.payload.jobId);
        });
        const accepted = page.waitForResponse((response) =>
          response.request().method() === "POST" && new URL(response.url()).pathname.endsWith("/commands")
          && response.request().postDataJSON()?.type === "generation.submit",
        );
        await call("/api/creation-test-dispatch-gate", { projectId: id });
        try {
          await submit.click();
          await until(async () => (await state()).jobs.length === 2);
          await cancel.click();
        } finally {
          await call("/api/creation-test-dispatch-gate", { projectId: id, release: true });
        }
        const response = await accepted;
        assert.equal(response.status(), 200);
        const receipt = await response.json();
        assert.equal(receipt.status, "accepted");
        assert.equal(receipt.jobIds.length, 2);
        await until(async () => (await state()).jobs.every((job) => job.status === "cancelled"));
        assert.deepEqual(cancelled, new Set(receipt.jobIds));
        await page.reload();
        await page.getByText("已保存到本机", { exact: true }).waitFor();
        assert.deepEqual(new Set((await state()).jobs.map((job) => job.id)), new Set(receipt.jobIds));
        assert.equal(sent.length, 1);
        await page.close();
        console.log("PASS dispatch failure while cancel pending: original accepted receipt cancelled both jobs");
      }
      // Saving happens under the preparing indicator; cancelling then sends no job.
      {
        const { page, state, submit, cancel, overlay } = await setup();
        const hold = gate();
        let saving = 0,
          sent = 0;
        await page.route("**/commands", async (route) => {
          const type = route.request().postDataJSON()?.type;
          if (type === "creation.batch") {
            saving++;
            await hold.wait;
          }
          if (type === "generation.submit") sent++;
          await route.continue();
        });
        await page
          .getByRole("textbox", { name: "生成提示词", exact: true })
          .fill("Changed before save");
        await submit.click();
        await until(() => saving > 0);
        await overlay.waitFor();
        assert.equal(await overlay.getAttribute("data-phase"), "preparing");
        await cancel.click();
        hold.release();
        await overlay.waitFor({ state: "hidden" });
        await page.getByText("已保存到本机", { exact: true }).waitFor();
        assert.equal(sent, 0);
        assert.equal((await state()).jobs.length, 0);
        assert.ok(await submit.isEnabled());
        await page.close();
        console.log("PASS cancel while saving: no generation request");
      }
      // A definitive refusal clears transient activity and permits a new submission.
      {
        const { page, state, submit, overlay } = await setup();
        let reject = true;
        await page.route("**/commands", async (route) => {
          if (
            reject &&
            route.request().postDataJSON()?.type === "generation.submit"
          ) {
            await route.fulfill({
              status: 422,
              contentType: "application/json",
              body: JSON.stringify({ detail: "Fixture refusal" }),
            });
            return;
          }
          await route.continue();
        });
        await submit.click();
        await page.getByText("Fixture refusal", { exact: false }).waitFor();
        await overlay.waitFor({ state: "hidden" });
        assert.equal((await state()).jobs.length, 0);
        reject = false;
        await submit.click();
        await until(async () => (await state()).jobs.length === 1);
        await overlay.waitFor();
        await page.close();
        console.log("PASS rejected submit: activity clears and retry works");
      }
      // Loading an older unselected result must not block a new task or its end.
      {
        const { page, id, state, submit, cancel, overlay } = await setup();
        await call("/api/creation-test-gate", { open: true });
        await submit.click();
        await until(async () => (await state()).jobs[0]?.status === "succeeded");
        await overlay.waitFor({ state: "hidden" });
        const oldAsset = (await state()).results[0].asset.assetId;
        await submit.click();
        await until(async () => {
          const s = await state();
          return (
            s.jobs.length === 2 && s.jobs.every((j) => j.status === "succeeded")
          );
        });
        await overlay.waitFor({ state: "hidden" });
        const hold = gate();
        let blocked = 0;
        await page.route(`**/assets/${oldAsset}/content`, async (route) => {
          blocked++;
          await hold.wait;
          await route.continue();
        });
        await page.reload();
        await page.getByText("已保存到本机", { exact: true }).waitFor();
        await until(() => blocked > 0);
        await call("/api/creation-test-gate", { open: false });
        // Re-select after reload: selection is view state and need not be retained.
        await page.locator(".react-flow__node").first().click();
        await submit.click();
        await until(async () => (await state()).jobs.length === 3);
        await overlay.waitFor();
        assert.ok(await cancel.isVisible());
        await cancel.click();
        await until(async () =>
          (await state()).jobs.some((j) => j.status === "cancelled"),
        );
        await overlay.waitFor({ state: "hidden" });
        hold.release();
        await page.close();
        console.log(
          "PASS slow old media: new task activity and cancellation remain independent",
        );
      }
      // A lost HTTP reply recovers the original receipt, without another POST.
      {
        const { page, state, submit, overlay } = await setup();
        let submissions = 0;
        await page.route("**/commands", async (route) => {
          if (route.request().postDataJSON()?.type === "generation.submit") {
            submissions++;
            await route.fetch();
            await route.abort("failed");
            return;
          }
          await route.continue();
        });
        await submit.click();
        await until(async () => (await state()).jobs.length === 1);
        await overlay.waitFor();
        await page.waitForTimeout(300);
        assert.equal(submissions, 1);
        await page.reload();
        await page.getByText("已保存到本机", { exact: true }).waitFor();
        await overlay.waitFor();
        assert.equal((await state()).jobs.length, 1);
        await page.close();
        console.log(
          "PASS lost reply and reload: one original task remains active",
        );
      }
      // Explicit batches still submit their requested count under the UI guard.
      {
        const { page, state, submit, overlay, cancel } = await setup();
        const submissions = [];
        page.on("request", (request) => {
          if (request.method() !== "POST" || !new URL(request.url()).pathname.endsWith("/commands")) return;
          const body = request.postDataJSON();
          if (body?.type === "generation.submit") submissions.push(body);
        });
        await page.locator(".react-flow__node").first().click();
        await page.getByRole("button", { name: "生成参数", exact: true }).click();
        await page
          .locator(".cw-count-options")
          .getByRole("button", { name: "2", exact: true })
          .click();
        await page.getByRole("button", { name: "生成参数", exact: true }).click();
        await submit.click();
        await until(async () => (await state()).jobs.length === 2);
        const snapshot = await state();
        assert.ok(snapshot.jobs[0].batchId);
        assert.equal(snapshot.jobs[0].batchId, snapshot.jobs[1].batchId);
        assert.equal(new Set(snapshot.jobs.map((j) => j.id)).size, 2);
        assert.equal(submissions.length, 1);
        assert.equal(submissions[0].payload.batchCount, 2);
        await overlay.waitFor();
        await cancel.click();
        await until(async () => (await state()).jobs.every((job) => job.status === "cancelled"));
        await page.close();
        console.log("PASS explicit batch: one command admits both jobs; cancel stops both");
      }
    }
    // Tools also expose preparation before waiting for the placeholder/draft save.
    {
      const { page, id, state, submit, overlay } = await setup();
      await call("/api/creation-test-gate", { open: true });
      await submit.click();
      await until(async () => (await state()).jobs[0]?.status === "succeeded");
      await overlay.waitFor({ state: "hidden" });
      // Presentation changes must not wait for another execution event.
      const completedJobs = (await state()).jobs;
      await page.getByRole("button", { name: "生成历史", exact: true }).click();
      await page.getByText("当前选用的生成结果", { exact: true }).waitFor();
      await page.getByRole("button", { name: "EN", exact: true }).click();
      await page.getByText("Currently selected generation result", { exact: true }).waitFor();
      await page.getByRole("button", { name: "中文", exact: true }).click();
      await page.getByText("当前选用的生成结果", { exact: true }).waitFor();
      assert.deepEqual((await state()).jobs, completedJobs);
      await page.getByRole("button", { name: "生成历史", exact: true }).click();
      console.log("PASS history locale change: existing jobs translate without changing execution records");
      await page.getByRole("button", { name: "工具", exact: true }).click();
      await page.getByRole("menuitem", { name: "扩图", exact: true }).click();
      const editor = page.getByRole("region", {
        name: "扩图编辑器",
        exact: true,
      });
      await editor.waitFor();
      const hold = gate();
      let saves = 0,
        toolPosts = 0;
      await page.route("**/commands", async (route) => {
        if (route.request().postDataJSON()?.type === "creation.batch") {
          saves++;
          await hold.wait;
        }
        await route.continue();
      });
      await page.route("**/tool-tasks", async (route) => {
        if (route.request().method() === "POST") toolPosts++;
        await route.continue();
      });
      await editor.getByRole("button", { name: "生成", exact: true }).click();
      await until(() => saves > 0);
      await overlay.waitFor();
      assert.equal(await overlay.getAttribute("data-phase"), "preparing");
      assert.equal(toolPosts, 0);
      hold.release();
      await until(() => toolPosts === 1);
      await until(async () =>
        (await call(`/api/creation/projects/${id}/tool-tasks`)).tasks.some(
          (t) => t.status === "succeeded",
        ),
      );
      await overlay.waitFor({ state: "hidden" });
      assert.equal(toolPosts, 1);
      await page.close();
      console.log(
        "PASS tool: immediate preparation before draft save and one accepted task",
      );
    }
    assert.deepEqual(errors, []);
  } finally {
    await call("/api/creation-test-gate", { open: true });
    await browser.close();
  }
});

test("generation_parameters", async () => {
  /** UI -> saved intent -> frozen request -> real media -> reload, with isolated models. */

  const { chromium } = await import(
    process.env.PLAYWRIGHT_MODULE ?? "playwright-core"
  );
  const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
  const api = process.env.CREATION_API_URL ?? "http://127.0.0.1:8019";
  async function call(path, body) {
    const response = await fetch(api + path, {
      headers: {
        "X-OpenDirector-Request": "1",
        "Content-Type": "application/json",
      },
      ...(body ? { method: "POST", body: JSON.stringify(body) } : {}),
    });
    assert.ok(response.ok, await response.clone().text());
    return response.json();
  }
  async function until(check) {
    const deadline = Date.now() + 20000;
    while (Date.now() < deadline) {
      const result = await check();
      if (result) return result;
      await new Promise((resolve) => setTimeout(resolve, 50));
    }
    throw Error("Expected saved generation parameters or result not observed");
  }
  assert.equal((await call("/api/creation-test-health")).isolated, true);
  await call("/api/creation-test-gate", { open: true });
  const browser = await chromium.launch({
    headless: true,
    ...(process.env.CHROMIUM_PATH
      ? { executablePath: process.env.CHROMIUM_PATH }
      : {}),
    args: ["--no-sandbox"],
  });
  const errors = [];
  try {
    for (const scenario of ["image", "video", "audio", "FastH3-Omni"]) {
      const kind = scenario === "FastH3-Omni" ? "video" : scenario;
      const config = await call("/api/model-configs", {
        kind,
        modelId: scenario === "FastH3-Omni" ? scenario : `parameters-${kind}`,
        url: "http://127.0.0.1:12345/v1",
        apiKey: "",
        connectionType: "self_hosted",
        authMode: "none",
        protocol: kind === "video" ? "vllm_omni" : "openai",
        ...(kind === "video"
          ? {
              videoAdapter: scenario === "FastH3-Omni" ? "fasth3" : "standard",
              videoCapabilities: {
                outputs: [
                  {
                    resolution: "480P",
                    width: 832,
                    height: 480,
                    durations: [5, 8],
                  },
                ],
                defaultResolution: "480P",
                defaultDuration: 5,
                dimensionStep: 32,
              },
            }
          : {}),
      });
      const id = crypto.randomUUID();
      await call(`/api/creation/projects/${id}/commands`, {
        projectId: id,
        commandId: crypto.randomUUID(),
        type: "project.create",
        payload: { name: `Parameters ${kind} ${id.slice(0, 8)}` },
      });
      const state = () => call(`/api/creation/projects/${id}`);
      const page = await browser.newPage({
        locale: "zh-CN",
        viewport: { width: 1600, height: 1100 },
      });
      // Skip the first-run model setup welcome; it covers the canvas.
      await page.addInitScript(() =>
        localStorage.setItem("opendirector.modelSetup.v1", "dismissed"),
      );
      page.setDefaultTimeout(15000);
      page.on("pageerror", (e) => errors.push(e.message));
      await page.goto(`${base}/ai-tool/ai-canvas/${id}`);
      await page.getByText("已保存到本机", { exact: true }).waitFor();
      await addCanvasNode(page, { image: "图片", video: "视频", audio: "音频" }[kind]);
      await chooseGenerationModel(page, `config:${config.id}`);
      await page
        .getByRole("textbox", {
          name: kind === "audio" ? "朗读文本" : "生成提示词",
          exact: true,
        })
        .fill(`Parameter probe ${kind}`);
      if (kind === "audio") {
        assert.equal(
          await page.getByRole("textbox", { name: "服务音色" }).inputValue(),
          "",
        );
        await page
          .getByRole("textbox", { name: "服务音色" })
          .fill("voice_test-1");
      } else {
        await page.getByRole("button", { name: "生成参数", exact: true }).click();
        const panel = page.getByRole("dialog", { name: "生成参数设置" });
        if (kind === "image") {
          assert.ok(
            await panel
              .getByRole("button", { name: "16:9", exact: true })
              .isDisabled(),
          );
          await panel.getByRole("button", { name: "3:2", exact: true }).click();
          await panel
            .getByRole("button", { name: "分辨率 1536x1024", exact: true })
            .click();
        } else {
          await panel.getByRole("button", { name: "9:16", exact: true }).click();
          await panel
            .getByRole("button", { name: "分辨率 自动", exact: true })
            .click();
        }
        await page.getByRole("button", { name: "关闭参数", exact: true }).click();
        if (kind === "video") {
          await page
            .getByRole("button", { name: "视频生成时长", exact: true })
            .click();
          await page.getByLabel("精确创作时长", { exact: true }).fill("8");
          await page
            .getByRole("button", { name: "视频生成时长", exact: true })
            .click();
        }
      }
      const expected =
        kind === "image"
          ? { aspectRatio: "3:2", size: "1536x1024" }
          : kind === "video"
            ? { aspectRatio: "9:16", resolution: "auto", durationSeconds: 8 }
            : { voice: "voice_test-1", creationType: "audio", mode: "tts" };
      await until(async () => {
        const spec = (await state()).generationSpecs[0];
        return (
          spec?.modelConfigId === config.id &&
          spec.prompt === `Parameter probe ${kind}` &&
          Object.entries(expected).every(
            ([key, value]) => spec.parameters[key] === value,
          )
        );
      });
      await page.getByText("已保存到本机", { exact: true }).waitFor();
      await page.reload();
      await page.getByText("已保存到本机", { exact: true }).waitFor();
      await page.locator(".react-flow__node").first().click();
      assert.equal(
        await page
          .getByRole("combobox", { name: "生成模型", exact: true })
          .getAttribute("data-value"),
        `config:${config.id}`,
      );
      if (kind === "audio") {
        assert.equal(
          await page.getByRole("textbox", { name: "服务音色" }).inputValue(),
          "voice_test-1",
        );
      } else {
        await page.getByRole("button", { name: "生成参数", exact: true }).click();
        const panel = page.getByRole("dialog", { name: "生成参数设置" });
        assert.equal(
          await panel
            .getByRole("button", { name: expected.aspectRatio, exact: true })
            .getAttribute("aria-pressed"),
          "true",
        );
        assert.equal(
          await panel
            .getByRole("button", {
              name: `分辨率 ${kind === "image" ? "1536x1024" : "自动"}`,
              exact: true,
            })
            .getAttribute("aria-pressed"),
          "true",
        );
        await page.getByRole("button", { name: "关闭参数", exact: true }).click();
        if (kind === "video")
          assert.match(
            await page
              .getByRole("button", { name: "视频生成时长", exact: true })
              .innerText(),
            /8 秒/,
          );
      }
      await page.getByRole("button", { name: "提交生成", exact: true }).click();
      await until(async () => (await state()).jobs[0]?.status === "succeeded");
      const snapshot = await state(),
        job = snapshot.jobs[0];
      assert.equal(job.adopted, true);
      for (const [key, value] of Object.entries(expected))
        assert.equal(job.inputSnapshot.spec.parameters[key], value);
      assert.equal(
        snapshot.generationSpecs[0].currentResultId,
        snapshot.results[0].id,
      );
      const asset = snapshot.assets.find(
        (a) => a.id === snapshot.results[0].asset.assetId,
      );
      assert.equal(asset.kind, kind);
      assert.ok(asset.metadata.size > 0);
      const sent = (await call("/api/creation-test-health")).calls.find(
        (c) => c.id === job.id,
      ).parameters;
      if (kind === "image") {
        assert.equal(sent.size, "1536x1024");
        assert.equal(job.execution.size, sent.size);
        assert.equal(asset.metadata.width, 1536);
        assert.equal(asset.metadata.height, 1024);
      } else if (kind === "video") {
        assert.equal(sent.size, "480x832");
        assert.equal(sent.duration, 8);
        assert.equal(job.execution.size, sent.size);
        assert.equal(job.execution.durationSeconds, 8);
      } else {
        assert.equal(sent.voice, "voice_test-1");
        assert.equal(job.execution.voice, sent.voice);
      }
      await page.reload();
      await page.getByText("已保存到本机", { exact: true }).waitFor();
      assert.equal(
        (await state()).generationSpecs[0].currentResultId,
        snapshot.results[0].id,
      );
      assert.equal((await state()).jobs.length, 1);
      await page.close();
      console.log(
        `PASS ${scenario}: UI settings, persistence, frozen request, real media, adoption and reload`,
      );
    }
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
});

test("new_image_node_outputs", async () => {
  /** A toolbar image node starts with the selected adapter's outputs, so an
   * unsent draft never makes the canvas query fail (#86).
   * Uses the isolated creation_server.py; no generation is submitted.
   */

  const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
  const api = process.env.CREATION_API_URL ?? "http://127.0.0.1:8019";
  const headers = {
    "X-OpenDirector-Request": "1",
    "Content-Type": "application/json",
  };
  const raw = (path, init = {}) =>
    fetch(api + path, { ...init, headers: { ...headers, ...init.headers } });
  async function call(path, body) {
    const response = await raw(
      path,
      body ? { method: "POST", body: JSON.stringify(body) } : {},
    );
    assert.ok(response.ok, await response.clone().text());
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

  assert.equal((await call("/api/creation-test-health")).isolated, true);
  // This adapter only declares automatic 2K output; the catalog default is 1:1.
  const seedream =
    (await call("/api/model-configs")).find(
      (model) => model.modelId === "doubao-seedream-5.0-flash",
    ) ??
    (await call("/api/model-configs", {
      kind: "image",
      url: "https://fixture.invalid/api/v3",
      modelId: "doubao-seedream-5.0-flash",
      apiKey: "fixture",
      protocol: "volcengine",
      connectionType: "api",
      authMode: "bearer",
    }));
  assert.deepEqual(seedream.inputRules.imageOutputs, [
    { aspectRatio: "auto", size: "2K" },
  ]);
  const projectId = crypto.randomUUID();
  const project = `/api/creation/projects/${projectId}`;
  await call(project + "/commands", {
    commandId: crypto.randomUUID(),
    projectId,
    type: "project.create",
    payload: { name: `New image outputs ${projectId.slice(0, 8)}` },
  });
  // The user has chosen this image model in the assistant model picker, which
  // is the model a new node takes. Release the session so the page can edit.
  const partition = crypto.randomUUID();
  {
    const session = crypto.randomUUID();
    const scoped = {
      "X-OpenDirector-Session": session,
      "X-OpenDirector-Client-Partition": partition,
    };
    assert.ok((await raw(project + "/open", { method: "POST", headers: scoped })).ok);
    const conversation = await raw(project + "/assistant", { headers: scoped });
    assert.ok(conversation.ok, await conversation.clone().text());
    const { conversationId } = await conversation.json();
    const draft = await raw(project + "/assistant/draft", {
      method: "PUT",
      headers: scoped,
      body: JSON.stringify({
        conversationId,
        runtime: "default",
        modelSelections: { image: seedream.id },
      }),
    });
    assert.ok(draft.ok, await draft.text());
    await raw(`/api/creation/sessions/${session}`, { method: "DELETE" });
  }
  const snapshot = () => call(project);
  const submitted = (await call("/api/creation-test-health")).calls.length;

  const browser = await launchBrowser();
  const page = await browser.newPage({ locale: "zh-CN", viewport: { width: 1600, height: 1100 } });
  page.setDefaultTimeout(15000);
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const failedCanvas = [];
  page.on("response", (response) => {
    if (/\/canvas(?:\?|$)/.test(response.url()) && response.status() >= 400)
      failedCanvas.push(response.status());
  });
  try {
    await page.addInitScript((partition) => {
      localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
      localStorage.setItem("opendirector.clientPartition.v1", partition);
    }, partition);
    await page.goto(`${base}/ai-tool/ai-canvas/${projectId}?creation=unified`);
    await page
      .getByText("已保存到本机", { exact: true })
      .waitFor({ state: "attached" });

    await addCanvasNode(page, "图片");
    assert.match(
      await page
        .getByRole("combobox", { name: "生成模型", exact: true })
        .textContent(),
      /doubao-seedream-5\.0-flash/,
    );
    await page
      .locator(".cw-composer-body [contenteditable='true']")
      .first()
      .click();
    await page.keyboard.type("海边日落，电影感");

    // The autosaved draft uses an output the adapter declares.
    const saved = await until(
      snapshot,
      (value) =>
        value.generationSpecs.some(
          (spec) =>
            spec.kind === "image" &&
            spec.modelConfigId === seedream.id &&
            spec.prompt.includes("海边日落"),
        ),
      "draft autosaved with the prompt",
    );
    const spec = saved.generationSpecs.find((item) => item.kind === "image");
    assert.equal(spec.parameters.aspectRatio, null);
    assert.ok(["auto", "2K"].includes(spec.parameters.size), spec.parameters.size);

    // The canvas stays readable and the draft can be generated.
    const item = saved.canvasItems[0].id;
    const canvas = await raw(project + "/canvas");
    assert.equal(canvas.status, 200, await canvas.clone().text());
    assert.equal((await canvas.json()).capabilities[item].canGenerate, true);

    await page.reload();
    await page
      .getByText("已保存到本机", { exact: true })
      .waitFor({ state: "attached" });
    await page.waitForTimeout(1000);
    assert.equal((await raw(project + "/canvas")).status, 200);
    assert.equal(
      (await snapshot()).generationSpecs.find((value) => value.kind === "image")
        .parameters.aspectRatio,
      null,
    );
    assert.equal(
      (await call("/api/creation-test-health")).calls.length,
      submitted,
      "no generation submitted",
    );
    assert.deepEqual(failedCanvas, []);
    assert.deepEqual(errors, []);
    console.log("new image node outputs ok");
  } catch (error) {
    await page
      .screenshot({ path: ".opendirector/new-image-node-outputs-failure.png" })
      .catch(() => {});
    throw error;
  } finally {
    await browser.close();
  }
});

test("composer_duration", async () => {
  /** Isolated API only: independent duration control obeys model choices and persists. */

  const { chromium } = await import(
    process.env.PLAYWRIGHT_MODULE ?? "playwright-core"
  );
  const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:8019";
  const api = process.env.CREATION_API_URL ?? base;
  const headers = {
    "X-OpenDirector-Request": "1",
    "Content-Type": "application/json",
  };
  async function call(path, body) {
    const response = await fetch(api + path, {
      headers,
      ...(body ? { method: "POST", body: JSON.stringify(body) } : {}),
    });
    assert.ok(
      response.ok,
      `${response.status}: ${await response.clone().text()}`,
    );
    return response.json();
  }
  const health = await call("/api/creation-test-health");
  assert.equal(health.isolated, true);
  const fastConfig = await call("/api/model-configs", {
    kind: "video",
    modelId: "FastH3-Omni-fixture-bounds",
    url: "http://127.0.0.1:12345/v1",
    apiKey: "",
    connectionType: "self_hosted",
    protocol: "vllm_omni",
    authMode: "none",
    videoAdapter: "fasth3",
    videoCapabilities: {
      outputs: [
        {
          resolution: "480P",
          durations: Array.from({ length: 12 }, (_, i) => i + 4),
        },
      ],
      defaultResolution: "auto",
      defaultDuration: 5,
      dimensionStep: 32,
    },
  });
  const h3Config = await call("/api/model-configs", {
    kind: "video", modelId: "MiniMaxAI/MiniMax-H3",
    url: "http://127.0.0.1:12345/v1", apiKey: "",
    connectionType: "self_hosted", protocol: "vllm_omni", authMode: "none",
    videoAdapter: "minimax_h3", videoCapabilities: fastConfig.videoCapabilities,
  });
  const config = await call("/api/model-configs", {
    kind: "video",
    modelId: "fixture-duration-sparse",
    url: "http://127.0.0.1:12345/v1",
    apiKey: "fixture-only",
    connectionType: "api",
    protocol: "vllm_omni",
    authMode: "bearer",
    videoCapabilities: {
      outputs: [
        { resolution: "480P", width: 832, height: 480, durations: [3, 5, 7] },
      ],
      defaultResolution: "480P",
      defaultDuration: 5,
      dimensionStep: 2,
    },
  });
  // A configured service that does not publish its duration limits.
  const unknown = await call("/api/model-configs", {
    kind: "video",
    modelId: "fixture-duration-unknown",
    url: "http://127.0.0.1:12345/v1",
    apiKey: "",
    connectionType: "self_hosted",
    protocol: "vllm_omni",
    authMode: "none",
    videoAdapter: "standard",
  });
  assert.equal(unknown.inputRules.videoCapabilities ?? null, null);
  const projectId = crypto.randomUUID();
  const created = await call(`/api/creation/projects/${projectId}/commands`, {
    commandId: crypto.randomUUID(),
    projectId,
    type: "project.create",
    payload: { name: "Duration UI " + projectId.slice(0, 8) },
  });
  assert.equal(created.status, "applied");
  const browser = await chromium.launch({
    headless: true,
    ...(process.env.CHROMIUM_PATH
      ? { executablePath: process.env.CHROMIUM_PATH }
      : {}),
  });
  try {
    const page = await browser.newPage({
      locale: "zh-CN",
      viewport: { width: 1600, height: 1000 },
    });
    // Skip the first-run model setup welcome; it covers the canvas.
    await page.addInitScript(() =>
      localStorage.setItem("opendirector.modelSetup.v1", "dismissed"),
    );
    page.setDefaultTimeout(15000);
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.goto(`${base}/ai-tool/ai-canvas/${projectId}`);
    await page.getByText("已保存到本机", { exact: true }).waitFor();
    await addCanvasNode(page, "视频");
    const editor = page.getByRole("textbox", { name: "生成提示词", exact: true });
    await chooseGenerationModel(page, `config:${fastConfig.id}`);
    await editor.fill(
      Array.from(
        { length: 30 },
        (_, i) => `镜头${i + 1}：保持原视频的镜头和动作，仅替换人物外观。`,
      ).join("\n"),
    );
    const trigger = page.getByRole("button", {
      name: "视频生成时长",
      exact: true,
    });
    const parameters = page.getByRole("button", {
      name: "生成参数",
      exact: true,
    });
    assert.doesNotMatch(await parameters.innerText(), /秒/);
    const row = trigger.locator("..");
    const mode = row.getByRole("combobox", { name: "视频创作模式", exact: true });
    const add = row.getByRole("button", { name: "添加参考素材", exact: true });
    await mode.waitFor();
    await add.waitFor();
    assert.deepEqual(
      await mode.or(add).or(trigger).evaluateAll((controls) =>
        controls.map((control) => control.getAttribute("aria-label")),
      ),
      ["视频创作模式", "添加参考素材", "视频生成时长"],
    );
    const popup = page.getByRole("dialog", {
      name: "视频生成时长设置",
      exact: true,
    });
    const slider = popup.getByRole("slider", { name: "创作时长", exact: true });
    const select = popup.getByLabel("精确创作时长", {
      exact: true,
    });
    await trigger.click();
    await popup.waitFor();
    const followControl = popup.getByRole("checkbox", {
      name: "跟随控制视频",
      exact: true,
    });
    await followControl.check();
    assert.equal(await mode.inputValue(), "control");
    assert.equal(await trigger.innerText(), "跟随控制视频");
    assert.equal(await slider.count(), 0);
    await followControl.uncheck();
    assert.equal(await mode.inputValue(), "reference");
    await slider.press("End");
    assert.equal(await slider.getAttribute("aria-valuetext"), "15 秒");
    assert.equal(await select.inputValue(), "15");
    assert.equal(await trigger.innerText(), "15 秒");
    assert.deepEqual(await popup.locator(".cw-duration-tick").allTextContents(), [
      "0",
      "5",
      "10",
      "15",
      "20",
      "25",
      "30",
    ]);
    const triggerBox = await trigger.boundingBox();
    const popupBox = await popup.boundingBox();
    assert.ok(
      Math.abs(triggerBox.y - popupBox.y - popupBox.height - 8) <= 1,
      JSON.stringify({ triggerBox, popupBox }),
    );
    const manualControlsBox = await popup.locator(".cw-duration-controls").boundingBox();
    assert.ok(manualControlsBox.height <= 59, JSON.stringify(manualControlsBox));
    assert.equal(
      await popup.getByRole("button").count(),
      0,
      "No close cross or heading",
    );
    assert.equal(await popup.locator(".cw-duration-notice").count(), 0);
    await select.fill("10");
    await select.press("Enter");
    assert.equal(await slider.getAttribute("aria-valuetext"), "10 秒");
    assert.equal(await trigger.innerText(), "10 秒");
    await select.fill("11");
    await trigger.click();
    await popup.waitFor({ state: "hidden" });
    assert.equal(await trigger.innerText(), "11 秒");
    await trigger.click();
    const clickSeconds = async (seconds) => {
      const box = await slider.boundingBox();
      await page.mouse.click(
        box.x + 3 + ((box.width - 6) * seconds) / 30,
        box.y + box.height / 2,
      );
    };
    await clickSeconds(2);
    assert.equal(await slider.inputValue(), "4");
    assert.equal(await trigger.innerText(), "4 秒");
    await popup.getByRole("status").getByText("当前模型支持的时长在 4 到 15 秒之间", { exact: true }).waitFor();
    await clickSeconds(25);
    assert.equal(await slider.inputValue(), "15");
    assert.equal(await trigger.innerText(), "15 秒");
    await popup.getByRole("status").getByText("当前模型支持的时长在 4 到 15 秒之间", { exact: true }).waitFor();
    const box = await slider.boundingBox();
    if (process.env.DURATION_SCREENSHOT_DIR)
      await page.screenshot({
        path: `${process.env.DURATION_SCREENSHOT_DIR}/duration-boundary.png`,
      });
    await page.mouse.move(
      box.x + 3 + ((box.width - 6) * 15) / 30,
      box.y + box.height / 2,
    );
    await page.mouse.down();
    await page.mouse.move(box.x + box.width - 3, box.y + box.height / 2, {
      steps: 15,
    });
    await page.mouse.up();
    assert.equal(await slider.inputValue(), "15");
    await page.mouse.move(
      box.x + 3 + ((box.width - 6) * 15) / 30,
      box.y + box.height / 2,
    );
    await page.mouse.down();
    await page.mouse.move(box.x + 3, box.y + box.height / 2, { steps: 15 });
    await page.mouse.up();
    assert.equal(await slider.inputValue(), "4");
    await select.fill("31");
    await select.press("Enter");
    assert.equal(await select.inputValue(), "15");
    assert.equal(await trigger.innerText(), "15 秒");
    await select.fill("10");
    await select.press("Enter");
    if (process.env.DURATION_SCREENSHOT_DIR)
      await page.screenshot({
        path: `${process.env.DURATION_SCREENSHOT_DIR}/duration-control.png`,
      });
    await slider.press("Escape");
    await popup.waitFor({ state: "hidden" });
    await parameters.click();
    const parameterPanel = page.getByRole("dialog", {
      name: "生成参数设置",
      exact: true,
    });
    await parameterPanel.waitFor();
    assert.equal(
      await parameterPanel.getByRole("slider").count(),
      0,
      "Video duration has its own panel",
    );
    await parameterPanel.press("Escape");
    const model = page.getByRole("combobox", { name: "生成模型", exact: true });
    await chooseGenerationModel(page, `config:${config.id}`);
    await trigger.click();
    await popup.waitFor();
    assert.equal(await followControl.count(), 0);
    const fixedDurationBox = await popup.boundingBox();
    assert.ok(fixedDurationBox.height <= 75, JSON.stringify(fixedDurationBox));
    assert.deepEqual(await popup.locator(".cw-duration-tick").allTextContents(), [
      "0",
      "5",
      "10",
      "15",
      "20",
      "25",
      "30",
    ]);
    await slider.press("Home");
    assert.equal(await slider.getAttribute("aria-valuetext"), "3 秒");
    await slider.press("ArrowRight");
    assert.equal(await slider.getAttribute("aria-valuetext"), "5 秒");
    await slider.press("End");
    assert.equal(await slider.getAttribute("aria-valuetext"), "7 秒");
    await select.fill("4");
    await select.press("Enter");
    await popup
      .getByRole("status")
      .getByText("该时长不受支持，可选：3、5、7s", { exact: true })
      .waitFor();
    assert.equal(await select.inputValue(), "3");
    await slider.press("End");
    await slider.press("Escape");
    await page.getByText("已保存到本机", { exact: true }).waitFor();
    const snapshot = await call(`/api/creation/projects/${projectId}`);
    assert.equal(
      snapshot.generationSpecs.find((spec) => spec.kind === "video").parameters
        .durationSeconds,
      7,
    );
    await page.reload();
    await page.getByText("已保存到本机", { exact: true }).waitFor();
    await page.locator(".react-flow__node").click();
    assert.equal(await trigger.innerText(), "7 秒");
    for (const decimalConfig of [fastConfig, h3Config]) {
      await chooseGenerationModel(page, `config:${decimalConfig.id}`);
      for (const [locale, language, triggerName, dialogName, inputName] of [
        ["zh-CN", "中文", "视频生成时长", "视频生成时长设置", "精确创作时长"],
        ["en-US", "EN", "Video duration", "Video duration settings", "Exact creation duration"],
      ]) {
        await page.getByRole("button", { name: language, exact: true }).click();
        const decimalTrigger = page.getByRole("button", { name: triggerName, exact: true });
        await decimalTrigger.click();
        const decimalPopup = page.getByRole("dialog", { name: dialogName, exact: true });
        const decimalInput = decimalPopup.getByLabel(inputName, { exact: true });
        const decimalSlider = decimalPopup.getByRole("slider");
        const minimum = Number(await decimalInput.getAttribute("min"));
        const maximum = Number(await decimalInput.getAttribute("max"));
        assert.ok(Number.isFinite(minimum) && maximum > minimum);
        const notice = decimalPopup.locator(".cw-duration-notice");
        for (const [key, endpoint, outside] of [
          ["Home", minimum, minimum - 1],
          ["End", maximum, maximum + 1],
        ]) {
          await decimalSlider.press(key);
          assert.equal(await decimalInput.inputValue(), String(endpoint), locale);
          assert.equal(await notice.count(), 0, locale);
          await decimalInput.fill(String(outside));
          await decimalInput.press("Enter");
          await notice.waitFor({ state: "visible" });
          assert.equal(await decimalInput.inputValue(), String(endpoint), locale);
          // A valid endpoint clears an existing warning immediately.
          await decimalSlider.press(key);
          assert.equal(await notice.count(), 0, locale);
        }
        await decimalInput.fill("15");
        await decimalInput.press("Enter");
        if (decimalConfig.id === h3Config.id)
          assert.match(await decimalPopup.locator(".cw-duration-output").innerText(), /362.*15\.083333/);
        assert.equal(await decimalPopup.locator(".cw-duration-notice").count(), 0);
        assert.equal(await decimalSlider.getAttribute("step"), "1");
        const dragBox = await decimalSlider.boundingBox();
        await page.mouse.move(dragBox.x + dragBox.width / 2, dragBox.y + dragBox.height / 2);
        await page.mouse.down();
        await page.mouse.move(dragBox.x + dragBox.width * 0.437, dragBox.y + dragBox.height / 2, { steps: 5 });
        await page.mouse.up();
        assert.ok(Number.isInteger(Number(await decimalInput.inputValue())), locale);
        await decimalInput.fill("8");
        await decimalInput.press("End");
        await decimalInput.pressSequentially(".");
        assert.equal(await decimalInput.inputValue(), "8.", locale);
        await decimalInput.pressSequentially("25", { delay: 100 });
        assert.equal(await decimalInput.inputValue(), "8.25", locale);
        await decimalInput.fill("6.583333");
        await decimalInput.press("Enter");
        assert.equal(await decimalInput.inputValue(), "6.583333", locale);
        assert.equal(await decimalInput.getAttribute("step"), "any");
        await decimalInput.press("Escape");
        await page.waitForTimeout(500);
        const saved = await call(`/api/creation/projects/${projectId}`);
        assert.equal(saved.generationSpecs.find(spec => spec.kind === "video").parameters.durationSeconds, 6.583333);
      }
    }
    await page.getByRole("button", { name: "中文", exact: true }).click();
    // The picker only lists configured services; one without published
    // durations must not offer invented choices.
    await chooseGenerationModel(page, `config:${unknown.id}`);
    assert.equal(
      await trigger.isDisabled(),
      true,
      "Unknown model limits cannot be invented",
    );
    assert.equal(
      (await call("/api/creation-test-health")).calls.length,
      health.calls.length,
    );
    assert.deepEqual(errors, []);
    console.log(
      JSON.stringify({
        isolated: true,
        separateDurationControl: true,
        discreteChoices: [3, 5, 7],
        persistedAndReloaded: true,
        fixedAndUnknownModels: true,
        tickMarks: true,
        noGenerationSubmitted: true,
        errors,
      }),
    );
  } finally {
    await browser.close();
  }
});

test("composer_expansion", async () => {
  /** Isolated fixture only: compact spacing and an expanded editor keep one draft. */

  const { chromium } = await import(
    process.env.PLAYWRIGHT_MODULE ?? "playwright-core"
  );
  const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:8019";
  const api = process.env.CREATION_API_URL ?? base;
  const headers = {
    "X-OpenDirector-Request": "1",
    "Content-Type": "application/json",
  };
  async function call(path, body) {
    const response = await fetch(api + path, {
      headers,
      ...(body ? { method: "POST", body: JSON.stringify(body) } : {}),
    });
    assert.ok(
      response.ok,
      `${response.status}: ${await response.clone().text()}`,
    );
    return response.json();
  }
  const health = await call("/api/creation-test-health");
  assert.equal(health.isolated, true);
  const projectId = crypto.randomUUID();
  await call(`/api/creation/projects/${projectId}/commands`, {
    commandId: crypto.randomUUID(),
    projectId,
    type: "project.create",
    payload: { name: `Composer expansion ${projectId.slice(0, 8)}` },
  });
  const browser = await chromium.launch({
    headless: true,
    ...(process.env.CHROMIUM_PATH
      ? { executablePath: process.env.CHROMIUM_PATH }
      : {}),
  });
  try {
    const page = await browser.newPage({
      locale: "zh-CN",
      viewport: { width: 1600, height: 1000 },
    });
    // Skip the first-run model setup welcome; it covers the canvas.
    await page.addInitScript(() =>
      localStorage.setItem("opendirector.modelSetup.v1", "dismissed"),
    );
    page.setDefaultTimeout(15000);
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.goto(`${base}/ai-tool/ai-canvas/${projectId}`, {
      waitUntil: "domcontentloaded",
    });
    await page.getByText("已保存到本机", { exact: true }).waitFor();
    await collapseCanvasAssistant(page);
    const checked = [];
    for (const kind of ["视频", "图片"]) {
      await addCanvasNode(page, kind);
      if (kind === "图片") {
        const model = (await call("/api/model-configs")).find(
          (model) => model.modelId === "Qwen/Qwen-Image-2.1",
        );
        assert.ok(model);
        await chooseGenerationModel(page, `config:${model.id}`);
      }
      const editor = page.getByRole("textbox", {
        name: "生成提示词",
        exact: true,
      });
      const prompt = Array.from(
        { length: 60 },
        (_, i) => `镜头${i + 1}：保持动作和运镜，只替换角色外观。`,
      ).join("\n");
      await editor.fill(prompt);
      await page.getByText("已保存到本机", { exact: true }).waitFor();
      const dock = page.locator('.cw-composer-dock[data-expandable="true"]');
      const zoomSizes = [];
      for (const percent of [50, 61, 100, 150, 100]) {
        await page.getByRole("button", { name: "缩放选项", exact: true }).click();
        await page
          .getByRole("spinbutton", { name: "缩放百分比", exact: true })
          .fill(String(percent));
        await page.getByRole("button", { name: "缩放选项", exact: true }).click();
        await page.waitForFunction((expected) => {
          const viewport = document.querySelector(".react-flow__viewport");
          return (
            viewport &&
            Math.abs(
              new DOMMatrix(getComputedStyle(viewport).transform).a - expected,
            ) < 0.001
          );
        }, percent / 100);
        await dock.waitFor({ state: "visible" });
        const size = await dock.evaluate((element) => {
          const input = element.querySelector('[role="textbox"]');
          const scale = input.getBoundingClientRect().width / input.offsetWidth;
          return {
            width: element.getBoundingClientRect().width,
            effectiveFont:
              Number.parseFloat(getComputedStyle(input).fontSize) * scale,
            nodeGap:
              element.getBoundingClientRect().top -
              document
                .querySelector(".react-flow__node.selected")
                .getBoundingClientRect().bottom,
          };
        });
        assert.ok(
          Math.abs(size.effectiveFont - 13) < 0.1,
          JSON.stringify({ percent, ...size }),
        );
        assert.ok(
          Math.abs(size.nodeGap - 16) < 1,
          JSON.stringify({ percent, ...size }),
        );
        zoomSizes.push(size.width);
      }
      assert.ok(
        Math.max(...zoomSizes) - Math.min(...zoomSizes) < 1,
        JSON.stringify(zoomSizes),
      );
      const compact = await dock.evaluate((element) => {
        window.__composerEditor = element.querySelector('[role="textbox"]');
        const body = element.querySelector(".cw-composer-body");
        const input = element.querySelector('[role="textbox"]');
        const footer = element.querySelector(".cw-composer-footer");
        const shell = element.querySelector(".cw-composer");
        const strip = body.querySelector(".cw-reference-strip");
        const scale = element.getBoundingClientRect().width / element.offsetWidth;
        const style = getComputedStyle(input);
        return {
          width: element.getBoundingClientRect().width,
          height: element.getBoundingClientRect().height,
          inputHeight: input.getBoundingClientRect().height / scale,
          tenLines:
            parseFloat(style.lineHeight) * 10 +
            parseFloat(style.paddingTop) +
            parseFloat(style.paddingBottom),
          inputScrollable: input.scrollHeight > input.clientHeight,
          gap: strip
            ? (input.getBoundingClientRect().top -
                strip.querySelector("button").getBoundingClientRect().bottom) /
              scale
            : 0,
          bottom:
            (shell.getBoundingClientRect().bottom -
              footer.getBoundingClientRect().bottom) /
            scale,
        };
      });
      assert.ok(compact.gap <= 12, JSON.stringify(compact));
      assert.ok(compact.bottom <= 10, JSON.stringify(compact));
      assert.ok(
        compact.inputHeight <= compact.tenLines + 1,
        JSON.stringify(compact),
      );
      assert.equal(compact.inputScrollable, true);
      if (kind === "视频" && process.env.COMPOSER_SCREENSHOT_DIR)
        await page.screenshot({
          path: join(process.env.COMPOSER_SCREENSHOT_DIR, "composer-compact.png"),
        });
      await page.getByRole("button", { name: "展开会话框", exact: true }).click();
      await page
        .getByRole("dialog", { name: "展开的节点会话框", exact: true })
        .waitFor();
      assert.equal(
        await editor.evaluate((element) => element === window.__composerEditor),
        true,
        "Expansion must keep the existing rich editor mounted",
      );
      assert.equal(await editor.innerText(), prompt);
      const expanded = await dock.boundingBox();
      assert.ok(
        expanded.width > compact.width,
        JSON.stringify({ compact, expanded }),
      );
      assert.ok(
        expanded.height > compact.height + 150,
        JSON.stringify({ compact, expanded }),
      );
      assert.ok(
        expanded.x >= 0 &&
          expanded.y >= 0 &&
          expanded.x + expanded.width <= 1600 &&
          expanded.y + expanded.height <= 1000,
      );
      const scrolling = await dock.evaluate((element) => {
        const input = element.querySelector('[role="textbox"]');
        const footer = element.querySelector(".cw-composer-footer");
        const before = footer.getBoundingClientRect().top;
        input.scrollTop = 500;
        return {
          scrollTop: input.scrollTop,
          overflow: input.scrollHeight > input.clientHeight,
          footerMoved: footer.getBoundingClientRect().top !== before,
          visible:
            footer.getBoundingClientRect().bottom <=
            element.getBoundingClientRect().bottom,
        };
      });
      assert.deepEqual(scrolling, {
        scrollTop: 500,
        overflow: true,
        footerMoved: false,
        visible: true,
      });
      if (kind === "视频" && process.env.COMPOSER_SCREENSHOT_DIR)
        await page.screenshot({
          path: join(
            process.env.COMPOSER_SCREENSHOT_DIR,
            "composer-expanded.png",
          ),
        });
      const collapse = page.getByRole("button", {
        name: "收起会话框",
        exact: true,
      });
      await collapse.focus();
      await collapse.press("Shift+Tab");
      assert.equal(
        await dock.evaluate((element) =>
          element.contains(document.activeElement),
        ),
        true,
      );
      await page.keyboard.press("Tab");
      assert.equal(
        await collapse.evaluate((element) => element === document.activeElement),
        true,
      );
      // @ and parameter popovers must remain usable above the expanded panel.
      await page.getByRole("button", { name: "生成参数", exact: true }).click();
      const parameters = page.getByRole("dialog", {
        name: "生成参数设置",
        exact: true,
      });
      await parameters.waitFor();
      await parameters.getByRole("button", { name: "9:16", exact: true }).click();
      await parameters.press("Escape");
      await parameters.waitFor({ state: "hidden" });
      assert.equal(await dock.getAttribute("data-expanded"), "true");
      const picker = page.getByRole("dialog", {
        name: "引用项目资产",
        exact: true,
      });
      const mac = process.platform === "darwin";
      await editor.press(mac ? "Meta+ArrowUp" : "Control+Home");
      await editor.press(mac ? "Meta+ArrowRight" : "End");
      await editor.press("@");
      await picker.waitFor();
      const belowCaret = await picker.evaluate((element) => {
        const caret = document
          .getSelection()
          .getRangeAt(0)
          .getBoundingClientRect();
        const bounds = element.getBoundingClientRect();
        return (
          Math.abs(bounds.left - caret.left) < 2 &&
          Math.abs(bounds.top - caret.bottom - 6) < 2
        );
      });
      assert.equal(
        belowCaret,
        true,
        "The expanded picker opens below the caret when it fits",
      );
      await editor.press("Escape");
      await editor.press("Backspace");
      await editor.press(mac ? "Meta+ArrowDown" : "Control+End");
      await editor.press("Enter");
      await editor.press("@");
      await page
        .getByRole("dialog", { name: "引用项目资产", exact: true })
        .waitFor();
      await editor.press("Escape");
      await page
        .getByRole("dialog", { name: "引用项目资产", exact: true })
        .waitFor({ state: "hidden" });
      assert.equal(await dock.getAttribute("data-expanded"), "true");
      await editor.press("Escape");
      await page
        .getByRole("button", { name: "展开会话框", exact: true })
        .waitFor();
      assert.equal(await dock.getAttribute("data-expanded"), "false");
      assert.match(
        await page
          .getByRole("button", { name: "生成参数", exact: true })
          .innerText(),
        /9:16/,
      );
      assert.equal(
        await editor.evaluate((element) => element === window.__composerEditor),
        true,
      );
      assert.ok((await editor.innerText()).startsWith(prompt));
      await page.getByRole("button", { name: "展开会话框", exact: true }).click();
      await page.getByRole("button", { name: "收起会话框", exact: true }).click();
      assert.equal(await dock.getAttribute("data-expanded"), "false");
      checked.push(kind);
    }
    await page.getByRole("button", { name: "展开会话框", exact: true }).click();
    await page.setViewportSize({ width: 640, height: 600 });
    const dock = page.locator('.cw-composer-dock[data-expanded="true"]');
    const small = await dock.boundingBox();
    assert.ok(
      small.x >= 0 &&
        small.y >= 0 &&
        small.x + small.width <= 640 &&
        small.y + small.height <= 600,
    );
    await page
      .locator(".cw-composer-backdrop")
      .click({ position: { x: 2, y: 2 } });
    assert.equal(
      await page.locator(".cw-composer-dock").getAttribute("data-expanded"),
      "false",
    );
    assert.equal(
      (await call("/api/creation-test-health")).calls.length,
      health.calls.length,
    );
    assert.deepEqual(errors, []);
    console.log(
      JSON.stringify({
        isolated: true,
        editors: checked,
        compactSpacing: true,
        expandedViewport: true,
        sameEditorAndDraft: true,
        fixedSizeAcrossCanvasZoom: true,
        internalScrolling: true,
        escapeLayers: true,
        smallViewport: true,
        backdropCollapse: true,
        errors,
      }),
    );
  } finally {
    await browser.close();
  }
});

test("reference_picker", async () => {
  /** Isolated fixture only: native caret movement, dismissal and asset labels. */

  const { chromium } = await import(
    process.env.PLAYWRIGHT_MODULE ?? "playwright-core"
  );
  const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:8019";
  const api = process.env.CREATION_API_URL ?? base;
  const projectId = crypto.randomUUID(),
    seedSession = crypto.randomUUID();
  const headers = {
    "X-OpenDirector-Request": "1",
    "X-OpenDirector-Session": seedSession,
    "Content-Type": "application/json",
  };
  async function call(path, body, method = body ? "POST" : "GET") {
    const response = await fetch(api + path, {
      method,
      headers,
      ...(body ? { body: JSON.stringify(body) } : {}),
    });
    assert.ok(
      response.ok,
      `${response.status}: ${await response.clone().text()}`,
    );
    return response.status === 204 ? null : response.json();
  }
  async function command(type, payload) {
    const result = await call(`/api/creation/projects/${projectId}/commands`, {
      commandId: crypto.randomUUID(),
      projectId,
      type,
      payload,
    });
    assert.equal(result.status, "applied", JSON.stringify(result));
    return result;
  }
  assert.equal(
    (await call("/api/creation-test-health")).isolated,
    true,
    "Use the isolated fixture API",
  );
  await command("project.create", {
    name: `Reference picker ${projectId.slice(0, 8)}`,
  });
  await call(`/api/creation/projects/${projectId}/open`, null, "POST");
  const png = Buffer.from(
    "iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAIAAACQkWg2AAAAGUlEQVR4nGNsYGhgIAUwkaR6VMOohiGlAQBCPQEgiSD+iQAAAABJRU5ErkJggg==",
    "base64",
  );
  for (let index = 0; index < 3; index++) {
    const name = index < 2 ? "女王.jpg.jpg" : "后台未上画布.png";
    const handle = crypto.randomUUID();
    const upload = await fetch(
      `${api}/api/creation/projects/${projectId}/uploads/${handle}`,
      {
        method: "PUT",
        headers: {
          ...headers,
          "Content-Type": "application/octet-stream",
          "X-Asset-Name": encodeURIComponent(name),
          "X-Asset-Kind": "image",
        },
        body: png,
      },
    );
    assert.ok(upload.ok, await upload.text());
    await command("asset.import", {
      uploadHandle: handle,
      name,
      expectedKind: "image",
    });
  }
  const initial = await call(`/api/creation/projects/${projectId}`);
  const sourceIds = [];
  for (let index = 0; index < 3; index++) {
    const asset = initial.assets[index < 2 ? index : 0];
    const id = crypto.randomUUID();
    await command("canvas.show", {
      item: {
        id,
        projectId,
        kind: "image",
        title: index < 2 ? "女王.jpg.jpg" : "隐藏来源副本.jpg.jpg",
        visible: index < 2,
        position: { x: 150 + index * 210, y: 150 },
        width: 160,
        height: 160,
        binding: {
          role: "material",
          objectRef: {
            assetId: asset.id,
            revision: asset.revision,
            fingerprint: asset.fingerprint,
            kind: asset.kind,
          },
        },
      },
    });
    if (index < 2) sourceIds.push(id);
    else {
      const snapshot = await call(`/api/creation/projects/${projectId}`);
      const item = snapshot.canvasItems.find((item) => item.id === id);
      const result = await call(`/api/creation/projects/${projectId}/commands`, {
        commandId: crypto.randomUUID(),
        projectId,
        type: "canvas.hide",
        expectedVersions: [
          { objectType: "canvas_item", id, revision: item.revision },
        ],
        payload: { itemId: id },
      });
      assert.equal(result.status, "applied", JSON.stringify(result));
    }
  }
  await call(`/api/creation/sessions/${seedSession}`, null, "DELETE");
  const browser = await chromium.launch({
    headless: true,
    ...(process.env.CHROMIUM_PATH
      ? { executablePath: process.env.CHROMIUM_PATH }
      : {}),
  });
  try {
    const page = await browser.newPage({
      locale: "zh-CN",
      viewport: { width: 1600, height: 1000 },
    });
    // Skip the first-run model setup welcome; it covers the canvas.
    await page.addInitScript(() =>
      localStorage.setItem("opendirector.modelSetup.v1", "dismissed"),
    );
    page.setDefaultTimeout(15000);
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    let browserSession;
    page.on("request", (request) => {
      if (request.url().endsWith(`/projects/${projectId}/commands`))
        browserSession = request.headers()["x-opendirector-session"];
    });
    // Hold the expensive metadata read indefinitely. Canvas candidates and their
    // insertion must work even before it finishes, including the first opening.
    let releaseCatalog;
    const catalogGate = new Promise((resolve) => (releaseCatalog = resolve));
    page.on("close", () => releaseCatalog());
    let catalogReads = 0;
    await page.route("**/reference-catalog", async (route) => {
      catalogReads++;
      await catalogGate;
      await route.fulfill({
        status: 503,
        contentType: "application/json",
        body: JSON.stringify({ detail: "Fixture catalog unavailable" }),
      });
    });
    const openingTimes = [];
    await page.goto(`${base}/ai-tool/ai-canvas/${projectId}`, {
      waitUntil: "domcontentloaded",
    });
    await page.getByText("已保存到本机", { exact: true }).waitFor();
    const picker = page.getByRole("dialog", {
      name: "引用项目资产",
      exact: true,
    });
    const checked = [];
    const persistedReferences = [];
    for (const kind of ["图片", "视频"]) {
      await addCanvasNode(page, kind);
      const editor = page.getByRole("textbox", {
        name: "生成提示词",
        exact: true,
      });
      const opened = async () => {
        const start = performance.now();
        try {
          await picker.waitFor({ state: "visible" });
        } catch (error) {
          console.error(
            "Picker diagnostic",
            await editor.evaluate((element) => ({
              text: element.textContent,
              focused: document.activeElement === element,
              expanded: element.getAttribute("aria-expanded"),
              anchor: window.getSelection()?.anchorOffset,
              focus: window.getSelection()?.focusOffset,
              html: element.innerHTML,
            })),
          );
          throw error;
        }
        assert.equal(await editor.getAttribute("aria-expanded"), "true");
        await picker.getByRole("option").first().waitFor({ timeout: 1500 });
        assert.equal(await picker.getByRole("status").count(), 0);
        openingTimes.push(Math.round(performance.now() - start));
      };
      const closed = async () => {
        await picker.waitFor({ state: "hidden" });
        assert.equal(await editor.getAttribute("aria-expanded"), "false");
      };
      const caret = () =>
        editor.evaluate((element) => {
          const selection = window.getSelection();
          const range = selection.getRangeAt(0).cloneRange();
          range.selectNodeContents(element);
          range.setEnd(selection.focusNode, selection.focusOffset);
          return range.toString().replaceAll("\u200b", "").length;
        });
      await editor.fill("前@后");
      await editor.press(process.platform === "darwin" ? "Meta+ArrowLeft" : "Home");
      await closed();
      await editor.press("ArrowRight");
      assert.equal(await caret(), 1);
      await closed();
      await editor.press("ArrowRight");
      assert.equal(await caret(), 2);
      await opened();
      await picker
        .getByRole("option", { name: "女王.jpg 图片 · 画布素材", exact: true })
        .first()
        .waitFor();
      assert.equal(
        await picker
          .getByRole("option", { name: "女王.jpg 图片 · 画布素材", exact: true })
          .count(),
        2,
      );
      assert.equal(
        await picker.locator('[role="option"][aria-disabled="false"]').count(),
        2,
        "Only the two independent visible sources are selectable in this picker",
      );
      assert.equal(
        await picker.getByRole("option").count(),
        kind === "图片" ? 2 : 3,
        "An earlier empty generated node remains visible with its disabled no-asset reason",
      );
      assert.equal(
        await picker.getByText("女王.jpg.jpg", { exact: true }).count(),
        0,
      );
      // A hovered summary must not consume the editor's picker dismissal.
      const summaryPanel = page.getByRole("tooltip", {
        name: "节点信息",
        exact: true,
      });
      await page.locator(".cw-node-info-trigger").hover();
      await summaryPanel.waitFor();
      await editor.press("Escape");
      await closed();
      assert.equal(await summaryPanel.isVisible(), false);
      await editor.press("ArrowRight");
      assert.equal(await caret(), 3);
      await closed();
      await editor.press("ArrowLeft");
      assert.equal(await caret(), 2);
      await opened();
      // Rapid leave/re-enter after Escape must reopen even if selectionchange
      // never reports the outside caret (#394). Escape without motion stays closed.
      await editor.press("Escape");
      await closed();
      await editor.press("ArrowRight");
      await editor.press("ArrowLeft");
      assert.equal(await caret(), 2);
      await opened();
      // Clicking elsewhere inside the same editor must dismiss the portal too.
      await editor.click({ position: { x: 2, y: 8 } });
      await closed();
      await page.waitForTimeout(100);
      await closed();
      // Selected text and the left side of @ must never trigger the picker.
      await editor.press(process.platform === "darwin" ? "Meta+ArrowRight" : "End");
      await editor.press("Shift+ArrowLeft");
      await closed();
      await editor.press(process.platform === "darwin" ? "Meta+ArrowLeft" : "Home");
      await editor.press("ArrowRight");
      await closed();
      await editor.press("ArrowRight");
      await opened();
      // Typing a normal character after @ closes; removing it reopens.
      await editor.press("x");
      await closed();
      await editor.press("Backspace");
      await opened();
      await editor.press("Enter");
      try {
        await closed();
      } catch (error) {
        console.error(
          JSON.stringify({
            kind,
            notice: await page
              .locator(".cw-reference-mention-notice")
              .allTextContents(),
            picker: await picker.innerText(),
            editor: await editor.innerText(),
          }),
        );
        throw error;
      }
      await editor.locator("[data-reference]").waitFor();
      assert.equal(
        await editor.locator(".cw-chat-reference-label").textContent(),
        "女王.jpg",
      );
      const reference = await editor
        .locator("[data-reference]")
        .getAttribute("data-reference");
      const part = JSON.parse(reference);
      assert.equal(part.nodeId, sourceIds[0]);
      await page.locator(`.react-flow__edge[data-id]`).first().waitFor();
      // The edge can be optimistic; wait for the server acknowledgement before
      // checking source identity or continuing with further text edits.
      const deadline = Date.now() + 5000;
      let persisted;
      do {
        const saved = await call(`/api/creation/projects/${projectId}`);
        persisted = saved.references.find(
          (ref) => ref.id === part.referenceId && ref.active,
        );
        if (!persisted) await new Promise((resolve) => setTimeout(resolve, 100));
      } while (!persisted && Date.now() < deadline);
      assert.ok(persisted, "Choosing a canvas source must persist its reference");
      assert.equal(persisted.source.id, sourceIds[0]);
      persistedReferences.push(persisted.id);
      const sizes = await editor.evaluate((element) => {
        const input = getComputedStyle(element);
        const chip = element.querySelector("[data-reference]");
        const thumbnail = chip.querySelector("img");
        return {
          font: input.fontSize,
          sidebarFont: getComputedStyle(document.querySelector(".cw-rail-label"))
            .fontSize,
          lineHeight: parseFloat(input.lineHeight),
          chipHeight: chip.getBoundingClientRect().height,
          thumbnailHeight: thumbnail.getBoundingClientRect().height,
        };
      });
      assert.equal(sizes.font, sizes.sidebarFont);
      assert.ok(sizes.chipHeight <= sizes.lineHeight, JSON.stringify(sizes));
      assert.ok(sizes.thumbnailHeight <= sizes.lineHeight, JSON.stringify(sizes));
      await page.getByRole("button", { name: "展开会话框", exact: true }).click();
      assert.equal(
        await editor.locator("[data-reference]").getAttribute("data-reference"),
        reference,
      );
      await page.getByRole("button", { name: "收起会话框", exact: true }).click();
      assert.equal(
        await editor.locator("[data-reference]").getAttribute("data-reference"),
        reference,
      );
      // Atomic reference chips occupy one editing position, including in new lines.
      await editor.press(process.platform === "darwin" ? "Meta+ArrowRight" : "End");
      await editor.press("Enter");
      await editor.pressSequentially("中文@尾");
      await closed();
      await editor.press("ArrowLeft");
      await opened();
      await editor.press("Escape");
      await editor.press("ArrowLeft");
      await closed();
      checked.push(kind);
    }
    assert.equal(catalogReads, 1, "Reopening must not restart the prefetch");
    const failedCatalog = page.waitForResponse("**/reference-catalog");
    releaseCatalog();
    await failedCatalog;
    // Failure of optional metadata must not disable local references either.
    const editor = page.getByRole("textbox", { name: "生成提示词", exact: true });
    await editor.press(process.platform === "darwin" ? "Meta+ArrowRight" : "End");
    await editor.press("@");
    await picker.getByRole("option").first().waitFor({ timeout: 1500 });
    assert.equal(await picker.getByRole("alert").count(), 0);
    await editor.press("Escape");
    assert.equal(catalogReads, 1);
    const snapshot = await call(`/api/creation/projects/${projectId}`);
    assert.equal(snapshot.assets.length, 3);
    assert.equal(
      snapshot.assets.filter((asset) => asset.name === "女王.jpg.jpg").length,
      2,
    );
    assert.equal(persistedReferences.length, 2);
    // Changes to the live canvas must appear without refreshing the catalog.
    assert.ok(browserSession);
    const mutate = async (type, payload, expectedVersions = []) => {
      const response = await fetch(
        `${api}/api/creation/projects/${projectId}/commands`,
        {
          method: "POST",
          headers: { ...headers, "X-OpenDirector-Session": browserSession },
          body: JSON.stringify({
            commandId: crypto.randomUUID(),
            projectId,
            type,
            payload,
            expectedVersions,
          }),
        },
      );
      assert.ok(response.ok, await response.clone().text());
      const receipt = await response.json();
      assert.equal(receipt.status, "applied", JSON.stringify(receipt));
    };
    const removed = snapshot.canvasItems.find((item) => item.id === sourceIds[0]);
    await mutate("canvas.hide", { itemId: removed.id }, [
      { objectType: "canvas_item", id: removed.id, revision: removed.revision },
    ]);
    await page.locator(`.react-flow__node[data-id="${removed.id}"]`).waitFor({
      state: "hidden",
    });
    await editor.fill("新素材 @");
    await picker.getByRole("option").first().waitFor({ timeout: 1500 });
    assert.equal(await picker.getByRole("option").count(), 2);
    assert.equal(
      await picker.locator('[role="option"][aria-disabled="false"]').count(),
      1,
    );
    const addedId = crypto.randomUUID();
    const asset = snapshot.assets[0];
    await mutate("canvas.show", {
      item: {
        id: addedId,
        projectId,
        kind: "image",
        title: "新加入.png",
        visible: true,
        position: { x: 500, y: 500 },
        width: 160,
        height: 160,
        binding: {
          role: "material",
          objectRef: {
            assetId: asset.id,
            revision: asset.revision,
            fingerprint: asset.fingerprint,
            kind: asset.kind,
          },
        },
      },
    });
    await picker
      .getByRole("option", { name: "新加入.png 图片 · 画布素材", exact: true })
      .waitFor();
    assert.equal(await picker.getByRole("option").count(), 3);
    assert.equal(
      await picker.locator('[role="option"][aria-disabled="false"]').count(),
      2,
    );
    assert.equal(
      catalogReads,
      1,
      "Canvas changes must not require a catalog read",
    );
    const connectSnapshot = await call(`/api/creation/projects/${projectId}`);
    const connectTarget = [...connectSnapshot.canvasItems]
      .reverse()
      .find((item) => item.kind === "video" && item.visible !== false);
    assert.ok(connectTarget, "Missing video generation target");
    const connectSpecId =
      connectTarget.binding.role === "generation"
        ? connectTarget.binding.objectRef?.id
        : connectTarget.binding.draftSpec?.id;
    const connectSpec = connectSnapshot.generationSpecs.find(
      (spec) => spec.id === connectSpecId,
    );
    assert.ok(connectSpec, "Missing video generation spec");
    const connectVersions = [
      {
        objectType: "generation_spec",
        id: connectSpec.id,
        revision: connectSpec.revision,
      },
    ];
    if (connectTarget.binding.role === "empty")
      connectVersions.push({
        objectType: "canvas_item",
        id: connectTarget.id,
        revision: connectTarget.revision,
      });
    await mutate(
      "reference.add",
      {
        reference: {
          id: crypto.randomUUID(),
          projectId,
          targetSpecId: connectSpec.id,
          source: { objectType: "canvas_item", id: addedId },
          binding: "follow_current",
          role: "reference",
          order:
            Math.max(
              -1,
              ...connectSnapshot.references
                .filter(
                  (ref) => ref.active && ref.targetSpecId === connectSpec.id,
                )
                .map((ref) => ref.order),
            ) + 1,
        },
      },
      connectVersions,
    );
    await picker
      .getByRole("option", {
        name: "新加入.png 已连接 · 图片 · 画布素材",
        exact: true,
      })
      .waitFor();
    assert.equal(await picker.getByRole("option").count(), 3);
    assert.equal(
      await picker.locator('[role="option"][aria-disabled="false"]').count(),
      2,
    );
    const connectedOptions = await picker.getByRole("option").allTextContents();
    assert.ok(
      connectedOptions[0]?.includes("新加入.png") &&
        connectedOptions[0]?.includes("已连接") &&
        connectedOptions[0]?.includes("图片 · 画布素材"),
      JSON.stringify(connectedOptions),
    );
    assert.ok(
      connectedOptions[1]?.includes("女王.jpg") &&
        connectedOptions[1]?.includes("图片 · 画布素材") &&
        !connectedOptions[1]?.includes("已连接"),
      JSON.stringify(connectedOptions),
    );
    await editor.press("ArrowRight");
    assert.equal(
      await picker
        .getByRole("tab", { name: "图片", exact: true })
        .getAttribute("aria-selected"),
      "true",
    );
    const filteredOptions = await picker.getByRole("option").allTextContents();
    assert.ok(
      filteredOptions[0]?.includes("新加入.png") &&
        filteredOptions[0]?.includes("已连接") &&
        filteredOptions[0]?.includes("图片 · 画布素材"),
      JSON.stringify(filteredOptions),
    );
    await editor.press("ArrowLeft");
    await editor.press("Enter");
    await picker.waitFor({ state: "hidden" });
    const connectedChip = editor.locator("[data-reference]").last();
    await connectedChip.waitFor();
    assert.equal(
      JSON.parse(await connectedChip.getAttribute("data-reference")).nodeId,
      addedId,
    );
    assert.deepEqual(errors, []);
    console.log(
      JSON.stringify({
        isolated: true,
        editors: checked,
        correctCaretBoundary: true,
        pointerDismissal: true,
        typedCharacterDismissal: true,
        atomicReferences: true,
        normalizedLabels: true,
        independentAssetsPreserved: true,
        persistedReferences: persistedReferences.length,
        catalogReadIndependent: true,
        catalogReads,
        liveCanvasChanges: true,
        connectedPriority: true,
        openingCheckMs: openingTimes,
        errors,
      }),
    );
  } finally {
    await browser.close();
  }
});
