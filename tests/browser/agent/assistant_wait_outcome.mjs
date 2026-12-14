import assert from "node:assert/strict";
import { launchBrowser } from "../engine.mjs";

const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
const browser = await launchBrowser();
const page = await browser.newPage({ locale: "en-US", viewport: { width: 900, height: 900 } });
page.setDefaultTimeout(10000);
const errors = [];
page.on("pageerror", (error) => errors.push(error.message));
const tools = [
  {
    id: "cli:1", name: "opendirector job wait", textOffset: 0, status: "complete",
    arguments: { type: "job.status", waitSeconds: 60, until: "all" },
    waitOutcome: { kind: "job.status", settled: false, satisfied: false, until: "all", waitSeconds: 60, statuses: { running: 2 } },
  },
  {
    id: "cli:2", name: "opendirector job wait", textOffset: 0, status: "complete",
    arguments: { type: "job.status", waitSeconds: 60, until: "any" },
    waitOutcome: { kind: "job.status", settled: false, satisfied: true, until: "any", waitSeconds: 60, statuses: { succeeded: 1, running: 1 } },
  },
  {
    id: "cli:3", name: "opendirector query", textOffset: 0, status: "complete",
    arguments: { type: "job.status", waitSeconds: 0 },
    waitOutcome: { kind: "job.status", settled: false, satisfied: true, until: "all", waitSeconds: 0, statuses: { running: 1 } },
  },
  {
    id: "cli:4", name: "opendirector job wait", textOffset: 0, status: "complete",
    arguments: { type: "job.status", waitSeconds: 60, until: "all" },
    waitOutcome: { kind: "job.status", settled: true, satisfied: true, until: "all", waitSeconds: 60, statuses: { succeeded: 2 } },
  },
  { id: "cli:5", name: "opendirector project show", textOffset: 0, status: "complete" },
];
const reply = { id: "reply", role: "assistant", status: "complete", text: "Both images are ready.", tools };
const expected = {
  "en-US": {
    summary: "5/5 complete · 1 wait not finished · 2 with jobs still running",
    unsettled: "Not finished",
    jobsRunning: "Jobs running",
    done: "Complete",
  },
  "zh-CN": {
    summary: "5/5 已完成 · 1 次等待未结束 · 2 次返回时仍有任务运行",
    unsettled: "未结束",
    jobsRunning: "仍有任务运行",
    done: "已完成",
  },
};
try {
  await page.goto(base + "/tests/browser/assistant_activity.html");
  await page.evaluate(async () => {
    const { mountReply } = await import("/tests/browser/assistant_activity_fixture.tsx");
    window.replyFixture = mountReply(document.getElementById("activity-test"));
  });
  for (const [locale, text] of Object.entries(expected)) {
    await page.evaluate(({ value, locale }) => window.replyFixture.render(value, false, locale), { value: reply, locale });
    const history = page.locator(".cw-chat-execution-history");
    await history.locator(":scope > summary .cw-chat-long").getByText(text.summary, { exact: true }).waitFor();
    await history.locator(":scope > summary").click();
    const segment = page.locator(".cw-chat-segments > .cw-chat-segment");
    await segment.waitFor();
    assert.equal(await segment.count(), 1);
    assert.equal(await page.locator(".cw-chat-execution-history .cw-chat-execution-history").count(), 0);
    await segment.locator(":scope > summary").click();
    const records = segment.locator(".cw-chat-segment-calls > details");
    await records.first().locator(":scope > summary small").getByText(text.unsettled, { exact: true }).waitFor();
    assert.equal(await records.count(), 5);
    assert.deepEqual(await records.evaluateAll((items) => items.map((item) => item.className)), [
      "cw-chat-activity is-unsettled",
      "cw-chat-activity is-jobs-running",
      "cw-chat-activity is-jobs-running",
      "cw-chat-activity is-complete",
      "cw-chat-activity is-complete",
    ]);
    assert.deepEqual(await records.locator(":scope > summary small").allInnerTexts(),
      [text.unsettled, text.jobsRunning, text.jobsRunning, text.done, text.done]);
    const other = locale === "en-US" ? expected["zh-CN"] : expected["en-US"];
    assert.equal(await page.getByText(other.unsettled, { exact: true }).count(), 0);
    assert.equal(await page.getByText(other.jobsRunning, { exact: true }).count(), 0);
    await segment.locator(":scope > summary").click();
    await history.locator(":scope > summary").click();
  }
  assert.deepEqual(errors, []);
  console.log("assistant wait outcome: unsettled waits shown in en-US and zh-CN");
} finally {
  await browser.close();
}
