import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { join } from "node:path";
import { launchBrowser } from "../engine.mjs";

const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
const evidence = process.env.TRACE_EVIDENCE_DIR;
const browser = await launchBrowser();
const step = (step_index, step_type, state, extra = {}) => JSON.stringify({
  native: { event: "step_update", step_update: { step_index, step_type, state, ...extra } },
});
const trace = [
  step(1, "agent_response", "ERROR", { duration_seconds: 689.53, usage: { thinking_tokens: 2794 } }),
  step(2, "tool", "DONE", { tool_info: { parameters: { CommandLine: "echo smoke" }, output: "ok\nCommand exited with code 0." } }),
  step(2, "agent_response", "ACTIVE", { text_delta: "Partial " }),
  step(2, "agent_response", "ACTIVE", { text_delta: "draft" }),
  step(2, "agent_response", "ERROR", { duration_seconds: 12.4, error: { message: "stream reset" } }),
  step(3, "error_message", "DONE", { text_delta: "upstream diagnostic" }),
].join("\n") + "\n";

try {
  for (const locale of ["zh-CN", "en-US"]) {
    const page = await browser.newPage({ locale, viewport: { width: 1280, height: 800 } });
    await page.addInitScript((value) => {
      localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
      localStorage.setItem("opendirector.locale.v1", value);
    }, locale);
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    const project = crypto.randomUUID(), turn = crypto.randomUUID();
    await page.route(`**/api/creation/projects/${project}/assistant/**`, (route) => {
      const path = new URL(route.request().url()).pathname;
      if (path.endsWith("/antigravity")) return route.fulfill({ body: trace,
        headers: { "X-Trace-Running": "0", "X-Trace-Cursor": "1" } });
      if (path.endsWith("/input")) return route.fulfill({ json: { text: "Motion trace regression" } });
      if (path.endsWith("/jobs")) return route.fulfill({ json: [] });
      return route.fulfill({ status: 404, body: "" });
    });
    await page.goto(`${base}/?traceProject=${project}&turn=${turn}&runtime=antigravity`);
    const failed = locale === "zh-CN" ? "模型回复失败" : "Model response failed";
    const elapsed = locale === "zh-CN" ? "耗时：689.5 秒" : "Elapsed: 689.5s";
    const upstream = locale === "zh-CN" ? "上游错误" : "Upstream error";
    await page.getByText(`${failed} · ${elapsed}`, { exact: true }).waitFor();
    await page.locator(".cw-trace-preview").filter({ hasText: "echo smoke" }).waitFor();
    await page.getByText(`${upstream} · upstream diagnostic`, { exact: true }).waitFor();
    const previews = await page.locator(".cw-trace-preview").allTextContents();
    assert.equal(previews.filter((text) => text === "echo smoke").length, 1);
    assert.match(previews.join("\n"), /stream reset · Partial draft/);
    assert.equal(previews.filter((text) => text.includes("Partial")).length, 1);
    await page.getByText(`${failed} · ${elapsed}`, { exact: true }).click();
    assert.match(await page.locator("details[open] pre").innerText(), /2794/);
    assert.deepEqual(errors, []);
    if (evidence) {
      await mkdir(evidence, { recursive: true });
      await page.screenshot({ path: join(evidence, `antigravity-${locale}.png`), fullPage: true });
    }
    await page.close();
  }
  console.log("Antigravity errors, partial output, duration and usage visible in zh-CN and en-US");
} finally {
  await browser.close();
}
