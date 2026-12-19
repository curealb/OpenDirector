/** Harness-independent activity rendering against Vite; no project or model calls. */
import assert from "node:assert/strict";
import { launchBrowser } from "../engine.mjs";

const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
const browser = await launchBrowser();
const page = await browser.newPage({ locale: "en-US", viewport: { width: 900, height: 900 } });
page.setDefaultTimeout(10000);
const errors = [];
page.on("pageerror", (error) => errors.push(error.message));
const prefix = "Check the sources first. 🌊";
const tools = (count) => Array.from({ length: count }, (_, index) => ({
  id: `call-${index}`, name: "web_fetch", textOffset: Array.from(prefix).length,
  status: index === count - 1 ? "running" : "complete",
  arguments: { url: `https://example.test/${index}` },
}));
const message = (calls, text = prefix) => ({
  id: "reply", role: "assistant", status: "streaming", text, tools: calls,
});
try {
  await page.goto(base + "/tests/browser/assistant_activity.html");
  await page.evaluate(async () => {
    const { mountReply } = await import("/tests/browser/assistant_activity_fixture.tsx");
    window.replyFixture = mountReply(document.getElementById("activity-test"));
  });
  const render = (value, thinking = false) => page.evaluate(({ value, thinking }) =>
    window.replyFixture.render(value, thinking), { value, thinking });
  const history = page.locator(".cw-chat-execution-history");
  const historySummary = history.locator(":scope > summary");
  const peek = page.locator(".cw-chat-activity-peek > .cw-chat-segment");
  const listed = page.locator(".cw-chat-segments > .cw-chat-segment");
  const records = page.locator(".cw-chat-segment-calls > details");
  const calls = tools(1000);
  await render(message(calls));
  await historySummary.getByText("Activity · 1000 calls", { exact: true }).waitFor();
  assert.equal(await history.getAttribute("open"), null);
  assert.equal(await page.locator(".cw-chat-execution-history .cw-chat-execution-history").count(), 0);
  await peek.waitFor();
  assert.equal(await peek.count(), 1);
  assert.equal(await peek.evaluate((element) => element.classList.contains("is-running")), true);
  assert.equal(await peek.locator(".cw-chat-segment-title").innerText(), prefix);
  assert.equal(await page.locator(".cw-chat-markdown").count(), 0);
  assert.equal(await page.locator('[role="status"]').innerText(), "Running: Read a web page");
  assert.equal((await page.locator("#activity-test").innerText()).split("Read a web page").length - 1, 1);
  assert.equal(await records.count(), 0);

  await historySummary.click();
  await page.locator(".cw-chat-activity-peek").waitFor({ state: "detached" });
  assert.equal(await listed.count(), 1);
  await listed.locator(":scope > summary").click();
  await page.waitForFunction(() => document.querySelectorAll(".cw-chat-segment-calls > details").length === 50);
  const first = records.first();
  await first.locator(":scope > summary").click();
  calls.push({ ...calls.at(-1), id: "call-1000" });
  await render(message(calls));
  await page.waitForFunction(() => document.querySelectorAll(".cw-chat-segment-calls > details").length === 51);
  assert.notEqual(await first.getAttribute("open"), null);
  assert.notEqual(await listed.getAttribute("open"), null);
  assert.notEqual(await history.getAttribute("open"), null);
  await listed.getByRole("button", { name: "Show 50 earlier calls", exact: true }).click();
  await page.waitForFunction(() => document.querySelectorAll(".cw-chat-segment-calls > details").length === 101);

  calls.forEach((call, index) => {
    if (call.status === "running") calls[index] = { ...call, status: "complete" };
  });
  calls[calls.length - 1] = { ...calls.at(-1), status: "failed", error: "Page unavailable" };
  await render({ ...message(calls, prefix + "Done."), status: "complete" });
  await page.waitForFunction(() => !document.querySelector(".cw-chat-execution-history")?.open);
  await historySummary.locator(".cw-chat-long").getByText("1000/1001 complete · 1 failed", { exact: true }).waitFor();
  assert.equal(await page.locator(".cw-chat-activity-peek").count(), 0);
  assert.equal(await page.locator(".cw-chat-markdown").last().innerText(), "Done.");
  assert.equal(await page.locator('[role="status"]').count(), 0);
  assert.equal(await page.locator('[role="timer"]').count(), 0);
  await historySummary.click();
  assert.equal(await listed.evaluate((element) => element.classList.contains("is-failed")), true);
  const failure = page.locator(".cw-chat-segment-calls > details.is-failed");
  await failure.waitFor();
  assert.equal(await page.getByText("Page unavailable", { exact: true }).isVisible(), false);
  await failure.locator(":scope > summary").click();
  await page.getByText("Page unavailable", { exact: true }).waitFor({ state: "visible" });
  await historySummary.click();
  await page.locator(".cw-chat-segments").waitFor({ state: "detached" });

  const silent = [{ id: "a:1", name: "run_command", textOffset: 0, status: "complete", arguments: { CommandLine: "ls" } }];
  await render(message(silent, "Writing the summary"));
  await peek.locator(".cw-chat-segment-title").getByText("Writing the summary", { exact: true }).waitFor();
  assert.equal(await page.locator(".cw-chat-replying").count(), 0);
  assert.equal(await page.locator(".cw-chat-markdown").count(), 0);
  await historySummary.click();
  await listed.nth(1).waitFor();
  assert.deepEqual(await listed.locator(".cw-chat-segment-title").allInnerTexts(), ["Start", "Writing the summary"]);
  await historySummary.click();
  const followed = [...silent, { id: "a:2", name: "opendirector canvas show", textOffset: Array.from("Writing the summary").length, status: "running" }];
  await render(message(followed, "Writing the summary"));
  await peek.locator(".cw-chat-segment-title").getByText("Writing the summary", { exact: true }).waitFor();
  assert.equal(await page.locator(".cw-chat-replying").count(), 0);
  assert.equal(await page.locator(".cw-chat-markdown").count(), 0);
  assert.equal((await page.locator("#activity-test").innerText()).split("Writing the summary").length - 1, 1);

  const outline = "Here is the outline:\n\n1. Opening";
  await render(message(silent, outline));
  await page.locator(".cw-chat-replying").getByText("Replying", { exact: true }).waitFor();
  assert.equal(await page.locator('[role="status"]').count(), 1);
  assert.match(await page.locator(".cw-chat-markdown").innerText(), /^Here is the outline:/);
  assert.equal(await history.innerText().then((text) => text.includes("Here is the outline")), false);
  await render(message(followed, "Writing the summary"));
  await peek.locator(".cw-chat-segment-title").getByText("Writing the summary", { exact: true }).waitFor();

  await historySummary.click();
  await listed.last().locator(":scope > summary").click();
  await page.locator(".cw-chat-segment-calls img").first().waitFor();
  assert.match(await page.locator(".cw-chat-segment-calls img").first().getAttribute("src"), /open_director_logo_anim/);
  await listed.first().locator(":scope > summary").click();
  assert.ok((await page.locator('.cw-chat-segment-calls svg.cw-chat-tool-icon path').first().getAttribute("d")).includes("12 15h5"));
  await historySummary.click();
  assert.match(await page.locator(".cw-chat-progress img").getAttribute("src"), /open_director_logo_anim/);

  const started = new Date(Date.now() - 65_000).toISOString();
  await render({ ...message(followed, "Writing the summary"), startedAt: started });
  const timer = page.locator('[role="timer"]');
  await timer.waitFor();
  assert.match(await timer.innerText(), /^1m 0[5-7]s$/);
  assert.equal(await timer.getAttribute("aria-live"), "off");
  const tick = await timer.innerText();
  await page.waitForFunction((before) => document.querySelector('[role="timer"]')?.textContent !== before, tick);
  await render({ ...message(followed, "Writing the summary"), startedAt: new Date(Date.now() + 60_000).toISOString() });
  await page.waitForFunction(() => document.querySelector('[role="timer"]')?.textContent === "0s");

  await page.evaluate(() => {
    const host = document.getElementById("activity-test");
    const panel = document.createElement("div");
    panel.className = "cw-assistant-panel";
    panel.style.width = "320px";
    host.after(panel);
    panel.append(host);
  });
  await render({ ...message(calls.slice(0, 40).map((call, index) => index === 39 ? { ...call, status: "running" } : call), prefix), startedAt: started });
  const narrow = await historySummary.evaluate((summary) => {
    const line = parseFloat(getComputedStyle(summary).lineHeight) || 18;
    return {
      height: summary.getBoundingClientRect().height, line,
      overflow: summary.scrollWidth - summary.clientWidth,
      long: getComputedStyle(summary.querySelector(".cw-chat-long")).display,
      short: getComputedStyle(summary.querySelector(".cw-chat-short")).display,
    };
  });
  assert.ok(narrow.height < narrow.line * 2 + 16, JSON.stringify(narrow));
  assert.ok(narrow.overflow <= 1, JSON.stringify(narrow));
  assert.equal(narrow.long, "none");
  assert.equal(narrow.short, "inline");
  assert.match(await historySummary.ariaSnapshot(), /39\/40/);
  const peekHeight = await peek.locator(":scope > summary small").evaluate((small) => small.getBoundingClientRect().height);
  assert.ok(peekHeight < 24, `segment status wraps: ${peekHeight}`);
  await historySummary.focus();
  await page.keyboard.press("Enter");
  await page.waitForFunction(() => document.querySelector(".cw-chat-execution-history")?.open === true);
  assert.notEqual(await historySummary.evaluate((summary) => getComputedStyle(summary).outlineStyle), "none");
  await listed.locator(":scope > summary").waitFor();
  await page.keyboard.press("Tab");
  assert.equal(await listed.locator(":scope > summary").evaluate((summary) => summary === document.activeElement), true);
  const wasOpen = await listed.evaluate((element) => element.open);
  await page.keyboard.press(" ");
  await page.waitForFunction((before) => document.querySelector(".cw-chat-segments > .cw-chat-segment")?.open === !before, wasOpen);
  await historySummary.focus();
  await page.keyboard.press("Enter");
  await page.evaluate(() => {
    const host = document.getElementById("activity-test");
    const panel = host.parentElement;
    panel.after(host);
    panel.remove();
  });

  await render({ ...message([]), plan: [{ content: "Check assets", status: "in_progress" }] });
  await page.getByText("Running plan: Check assets", { exact: true }).waitFor();
  await page.locator(".cw-chat-plan > summary").click();
  await page.getByText("Check assets", { exact: true }).waitFor();
  await render(message([]), true);
  await page.getByText("Thinking…", { exact: true }).waitFor();
  assert.equal(await page.locator(".cw-chat-execution-history").count(), 0);
  await render(message([], "Hello there"));
  await page.locator(".cw-chat-markdown").getByText("Hello there").waitFor();
  assert.equal(await page.locator(".cw-chat-execution-history").count(), 0);

  const suggestionList = "\n\n- Expand the opening\n- Change the ending\n- Save the storyboard\n\n";
  const replyText = prefix + "Done." + suggestionList;
  const suggestionCalls = [{ ...tools(1)[0], status: "complete" }];
  await render(message(suggestionCalls, replyText + "[opendirector-rep"));
  await page.locator(".cw-chat-markdown").getByText("Expand the opening", { exact: true }).waitFor();
  assert.equal((await history.innerText()).includes("Expand the opening"), false);
  assert.ok(!(await page.locator("#activity-test").innerText()).includes("opendirector-rep"));
  const suggestedMessage = {
    ...message(suggestionCalls, replyText + "[opendirector-replies]: #"),
    status: "complete",
  };
  await page.evaluate((value) => window.replyFixture.render(value, false, "en-US", true), suggestedMessage);
  const suggestions = page.getByRole("group", { name: "Suggested replies", exact: true });
  await suggestions.getByRole("button", { name: "Save the storyboard" }).waitFor();
  assert.equal(await suggestions.getByRole("button").count(), 3);
  await render(suggestedMessage);
  await suggestions.waitFor({ state: "detached" });
  assert.equal(await page.getByText("Save the storyboard", { exact: true }).count(), 0);

  // Real reply component, shared formatter and clipboard; no model calls.
  await page.evaluate(() => {
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: {
      writeText: async (text) => { window.copiedReply = text; },
    } });
  });
  const citation = (id) => `\uE200cite\uE202${id}\uE201`;
  const sourceA = { id: "turn1search0", url: "https://example.test/a", title: "Source A" };
  const sourceB = { id: "turn2view0", url: "https://example.test/b", title: "Source B" };
  const complete = {
    ...message([], `Result🌊${citation(sourceA.id)}\n\nHistory${citation(sourceB.id)}\n\nMore${citation(sourceA.id)}\n\nLast${citation(sourceB.id)}`),
    status: "complete", sources: [sourceA, sourceB],
  };
  await render(complete);
  const markdown = page.locator('.cw-chat-markdown');
  const links = markdown.locator('[data-streamdown="link"]');
  await links.nth(3).waitFor();
  assert.equal(await links.count(), 4);
  assert.deepEqual(await links.allTextContents(), ['[1]', '[2]', '[1]', '[2]']);
  // Citation cards retain source addresses and restore focus on close.
  for (const [index, source] of [[0, sourceA], [1, sourceB], [2, sourceA]]) {
    await links.nth(index).click();
    const modal = page.locator('[data-streamdown="link-safety-modal"]');
    await modal.getByText(source.url, { exact: true }).waitFor();
    await modal.getByRole('button', { name: 'Close', exact: true }).click();
    assert.equal(await links.nth(index).evaluate((element) => element === document.activeElement), true);
  }
  assert.doesNotMatch(await markdown.innerText(), /[\uE200-\uE202]|turn\d/);
  await page.getByRole('button', { name: 'Copy reply', exact: true }).click();
  await page.waitForFunction(() => typeof window.copiedReply === 'string');
  const copied = await page.evaluate(() => window.copiedReply);
  assert.doesNotMatch(copied, /[\uE200-\uE202]|turn\d/);
  assert.ok(copied.includes(sourceA.url) && copied.includes(sourceB.url));

  const project = crypto.randomUUID();
  const ids = [crypto.randomUUID(), crypto.randomUUID(), crypto.randomUUID()];
  const placement = message([], "Placed.\n\n[opendirector-canvas]: #" + [project, ...ids].join("/"));
  const showPlacement = (status, projectId = project) =>
    page.evaluate(({ value, projectId, ids }) => {
      window.replyFixture.renderPlacement(value, projectId, ids.slice(0, 2).map(id =>
        ({ id, type: "text", data: { title: "037" } })));
    }, { value: { ...placement, status }, projectId, ids });
  const targets = page.getByRole("group", { name: "Locate on canvas" });
  await showPlacement("complete");
  await targets.waitFor();
  await targets.getByRole("button", { name: "Show 037 on canvas (1/2)" }).waitFor();
  await targets.getByRole("button", { name: "Show 037 on canvas (2/2)" }).click();
  assert.equal(await page.locator("#activity-test").getAttribute("data-located"), ids[1]);
  assert.equal(await targets.getByRole("button", { name: "Item unavailable" }).isDisabled(), true);
  await page.locator(".cw-chat-message-actions button").click();
  await page.waitForFunction(() => window.copiedReply === "Placed.");
  for (const status of ["streaming", "interrupted", "stopped"]) {
    await showPlacement("complete");
    await targets.waitFor();
    await showPlacement(status);
    await targets.waitFor({ state: "detached" });
  }
  await showPlacement("complete");
  await targets.waitFor();
  await showPlacement("complete", crypto.randomUUID());
  await targets.waitFor({ state: "detached" });

  const listOnly = suggestionList.trim();
  const marker = "\n\n[opendirector-replies]: #";
  const copyReply = page.locator(".cw-chat-message-actions button");
  // A list-only reply stays readable and copyable when its buttons are hidden.
  const listOnlyReply = { ...suggestedMessage, text: listOnly + marker, tools: [] };
  await page.evaluate((value) => window.replyFixture.render(value, false, "en-US", true), listOnlyReply);
  await suggestions.getByRole("button", { name: "Save the storyboard", exact: true }).waitFor();
  await copyReply.click();
  await page.waitForFunction((text) => window.copiedReply === text, listOnly);
  await render(listOnlyReply);
  await suggestions.waitFor({ state: "detached" });
  const listItems = markdown.getByRole("listitem");
  await listItems.nth(2).waitFor();
  assert.deepEqual(await listItems.allTextContents(), ["Expand the opening", "Change the ending", "Save the storyboard"]);
  await page.evaluate(() => { window.copiedReply = undefined; });
  await copyReply.click();
  await page.waitForFunction((text) => window.copiedReply === text, listOnly);

  // Fewer than three eligible options leaves the entire original list as text.
  const overlong = "A".repeat(81);
  const fallback = "Choose a direction.\n\n- Expand the opening\n- " + overlong + "\n- Save the storyboard";
  await page.evaluate((value) => window.replyFixture.render(value, false, "en-US", true),
    { ...listOnlyReply, text: fallback + marker });
  await listItems.getByText(overlong, { exact: true }).waitFor();
  assert.equal(await suggestions.count(), 0);
  assert.deepEqual(await listItems.allTextContents(), ["Expand the opening", overlong, "Save the storyboard"]);
  await copyReply.click();
  await page.waitForFunction((text) => window.copiedReply === text, fallback);

  const malformedLists = [
    { body: "Compare the edits.", list: "- Widen the shot\n- Hold the cut", item: "Hold the cut" },
    {
      body: "Choose a treatment.",
      list: "- **Try a warmer grade**\n- Keep the contrast\n- Soften the highlights",
      item: "Try a warmer grade",
    },
  ];
  const copiedLists = [];
  const expectedLists = [];
  for (const { body, list, item } of malformedLists) {
    const text = body + "\n\n" + list;
    await page.evaluate((value) => window.replyFixture.render(value, false, "en-US", true),
      { ...listOnlyReply, text: text + marker });
    await listItems.getByText(item, { exact: true }).waitFor();
    assert.equal(await suggestions.count(), 0);
    await page.evaluate(() => { window.copiedReply = undefined; });
    await copyReply.click();
    await page.waitForFunction(() => typeof window.copiedReply === "string");
    copiedLists.push(await page.evaluate(() => window.copiedReply));
    expectedLists.push(text);
  }
  assert.deepEqual(copiedLists, expectedLists);

  await page.evaluate((value) => window.replyFixture.render(value, false, "en-US", true), suggestedMessage);
  await suggestions.getByRole("button", { name: "Save the storyboard", exact: true }).waitFor();
  await page.evaluate(() => { window.copiedReply = undefined; });
  await copyReply.click();
  await page.waitForFunction(() => typeof window.copiedReply === "string");
  assert.equal(await page.evaluate(() => window.copiedReply), prefix + "Done.");

  const codeExample = "Markdown example:\n\n```md" + suggestionList + "[opendirector-replies]: #\n```";
  await render({ ...listOnlyReply, text: codeExample });
  await markdown.getByText("Markdown example:", { exact: true }).waitFor();
  assert.equal(await suggestions.count(), 0);
  await page.evaluate(() => { window.copiedReply = undefined; });
  await copyReply.click();
  await page.waitForFunction(() => typeof window.copiedReply === "string");
  assert.equal(await page.evaluate(() => window.copiedReply), codeExample);

  // A fresh mount represents history reopened from the server's saved message.
  await page.evaluate(async (value) => {
    window.replyFixture.unmount();
    const { mountReply } = await import('/tests/browser/assistant_activity_fixture.tsx');
    window.replyFixture = mountReply(document.getElementById('activity-test'));
    window.replyFixture.render(value);
  }, complete);
  await links.nth(3).waitFor();
  const partial = { ...complete, status: 'streaming', text: 'Result\uE200cite\uE202turn1' };
  await render(partial);
  await page.waitForFunction(() => document.querySelector('.cw-chat-markdown')?.textContent === 'Result');
  await render({ ...complete, status: 'streaming' });
  await links.nth(3).waitFor();
  for (const [locale, expected] of [['zh-CN', '来源不可用'], ['en-US', 'Source unavailable']]) {
    await page.evaluate(({ value, locale }) => {
      localStorage.setItem("opendirector.locale.v1", locale);
      window.replyFixture.render(value, false, locale);
    }, {
      value: { ...complete, text: `Before${citation('turn9search9')}After\n\nPartial\uE200cite\uE202turn9`, sources: [] }, locale,
    });
    await markdown.getByText(`Before[${expected}]After`, { exact: true }).waitFor();
    assert.ok((await markdown.innerText()).includes(`Partial[${expected}]`));
    assert.doesNotMatch(await markdown.innerText(), /[\uE200-\uE202]|turn9/);
    await page.evaluate(({ value, locale }) => window.replyFixture.render(value, false, locale), { value: complete, locale });
    await links.first().waitFor();
    await links.first().click();
    const modal = page.locator('[data-streamdown="link-safety-modal"]');
    await modal.getByText(locale === 'zh-CN' ? '即将访问以下外部网站，请确认链接地址。' : 'You are about to visit the following external website. Check the link address before opening it.', { exact: true }).waitFor();
    assert.equal(await modal.getByText(locale === 'zh-CN' ? '打开外部链接' : 'Open external link', { exact: true }).count(), 0);
    assert.equal(await modal.getAttribute('role'), 'dialog');
    assert.equal(await modal.getAttribute('aria-label'), locale === 'zh-CN' ? '打开外部链接' : 'Open external link');
    await modal.getByRole('button', { name: locale === 'zh-CN' ? '关闭' : 'Close', exact: true }).click();
  }

  const failed = {
    id: "reply", role: "assistant", status: "interrupted", text: "",
    error: "ignored when the code is known", errorCode: "agent_cli_login",
  };
  for (const [locale, expected] of [
    ["zh-CN", "Agent 命令行未登录或凭据被拒绝"],
    ["en-US", "The Agent CLI is not signed in"],
  ]) {
    await page.evaluate(({ value, locale }) => window.replyFixture.render(value, false, locale), { value: failed, locale });
    const line = page.locator(".cw-chat-progress.is-failed");
    await line.waitFor();
    const shown = await line.innerText();
    assert.ok(shown.includes(expected), shown);
    assert.equal(shown.includes(locale === "zh-CN" ? "本次回复未生成内容" : "produced no content"), false);
  }
  await render({ ...failed, status: "complete", errorCode: "agent_cli_login" });
  assert.ok((await page.locator(".cw-chat-progress.is-failed").innerText()).includes("The Agent CLI is not signed in"));
  await render({ ...failed, status: "interrupted", error: "Agent 执行失败，请检查后端日志。", errorCode: undefined });
  assert.equal(await page.locator(".cw-chat-progress.is-failed").innerText(), "Agent 执行失败，请检查后端日志。");
  await render({ id: "reply", role: "assistant", status: "interrupted", text: "" });
  assert.equal(await page.locator(".cw-chat-progress").innerText(), "This reply produced no content.");
  const deniedStep = { id: "antigravity:c:2", name: "run_command", status: "failed", textOffset: 0,
    arguments: { CommandLine: "curl -sI https://example.com" },
    error: "已拒绝：超出 OpenDirector 的放行范围。", code: "antigravity_denied_action" };
  await render({ ...failed, status: "interrupted", error: "Agent 执行失败，请检查后端日志。", errorCode: undefined, tools: [deniedStep] });
  assert.equal(await page.locator(".cw-chat-progress.is-failed").innerText(), "Agent 执行失败，请检查后端日志。");
  await render({ id: "reply", role: "assistant", status: "complete", text: "", tools: [{ ...deniedStep, status: "complete", error: undefined, code: undefined }] });
  assert.equal(await page.locator(".cw-chat-progress").count(), 0);

  const failureContrast = async (theme) => {
    await page.evaluate((theme) => {
      document.documentElement.dataset.theme = theme;
      const host = document.getElementById('activity-test');
      if (!host.parentElement.classList.contains('cw-assistant-panel')) {
        const panel = document.createElement('div');
        panel.className = 'cw-assistant-panel';
        host.after(panel);
        panel.append(host);
      }
    }, theme);
    await page.locator('.cw-chat-progress.is-failed').waitFor();
    return page.evaluate(() => {
      const channels = (value) => {
        if (value.startsWith('#')) {
          const hex = value.slice(1);
          const full = hex.length === 3 ? [...hex].map((digit) => digit + digit).join('') : hex;
          return [0, 2, 4].map((index) => parseInt(full.slice(index, index + 2), 16));
        }
        return value.match(/\d+/g).slice(0, 3).map(Number);
      };
      const luminance = (value) => {
        const [r, g, b] = channels(value).map((channel) => {
          const scaled = channel / 255;
          return scaled <= 0.04045 ? scaled / 12.92 : ((scaled + 0.055) / 1.055) ** 2.4;
        });
        return 0.2126 * r + 0.7152 * g + 0.0722 * b;
      };
      const line = document.querySelector('.cw-chat-progress.is-failed');
      const panel = line.closest('.cw-assistant-panel');
      const sheet = getComputedStyle(panel).getPropertyValue('--chat-background').trim();
      const [front, back] = [luminance(getComputedStyle(line).color), luminance(sheet)];
      return (Math.max(front, back) + 0.05) / (Math.min(front, back) + 0.05);
    });
  };
  await render(failed);
  const measured = {};
  for (const theme of ['dark', 'light']) measured[theme] = await failureContrast(theme);
  assert.ok(measured.dark >= 4.5, `dark failure contrast ${measured.dark}`);
  assert.ok(measured.light >= 4.5, `light failure contrast ${measured.light}`);
  await page.evaluate(() => {
    delete document.documentElement.dataset.theme;
    const host = document.getElementById('activity-test');
    document.body.append(host);
    host.parentElement.querySelectorAll('.cw-assistant-panel').forEach((panel) => panel.remove());
  });
  await render(complete);

  // Long URLs, geometry and keyboard behavior in both theme presentations.
  const longSource = { ...sourceA, url: 'https://example.test/' + 'long-path-'.repeat(70) + '?q=full-address' };
  await page.setViewportSize({ width: 390, height: 800 });
  await render({ ...complete, text: `Result${citation(longSource.id)}`, sources: [longSource] });
  for (const theme of ['dark', 'light']) {
    await page.evaluate((theme) => { document.documentElement.dataset.theme = theme; }, theme);
    await links.first().click();
    const modal = page.locator('.cw-chat-link-info');
    const close = modal.getByRole('button', { name: 'Close', exact: true });
    await close.waitFor();
    const geometry = await modal.evaluate((element) => {
      const card = element.getBoundingClientRect();
      const button = element.querySelector('.cw-chat-link-close').getBoundingClientRect();
      const url = element.querySelector('.cw-chat-link-url');
      const styles = getComputedStyle(element);
      return { border: styles.borderTopWidth, borderStyle: styles.borderTopStyle,
        background: styles.backgroundColor, topGap: button.top - card.top, rightGap: card.right - button.right,
        scrollWidth: element.scrollWidth, width: element.clientWidth,
        urlWidth: url.clientWidth, urlScrollWidth: url.scrollWidth };
    });
    assert.equal(geometry.border, '1px');
    assert.equal(geometry.borderStyle, 'solid');
    assert.notEqual(geometry.background, 'rgba(0, 0, 0, 0)');
    assert.ok(geometry.topGap >= 8 && geometry.topGap <= 10);
    assert.ok(geometry.rightGap >= 8 && geometry.rightGap <= 10);
    assert.ok(geometry.scrollWidth <= geometry.width + 1);
    assert.ok(geometry.urlScrollWidth <= geometry.urlWidth + 1);
    assert.equal(await modal.locator('.cw-chat-link-url').innerText(), longSource.url);
    assert.equal(await close.evaluate((element) => element === document.activeElement), true);
    await modal.getByRole('button', { name: 'Copy link', exact: true }).click();
    await page.waitForFunction((url) => window.copiedReply === url, longSource.url);
    await modal.getByRole('button', { name: 'Copied', exact: true }).waitFor();
    await page.keyboard.press('Escape');
    await modal.waitFor({ state: 'detached' });
    assert.equal(await links.first().evaluate((element) => element === document.activeElement), true);
  }

  await links.first().click();
  const modal = page.locator('.cw-chat-link-info');
  await page.evaluate(() => {
    navigator.clipboard.writeText = async () => { throw new Error('Clipboard unavailable'); };
    window.openedLinks = [];
    window.open = (url) => { window.openedLinks.push(url); return null; };
  });
  await modal.getByRole('button', { name: 'Copy link', exact: true }).click();
  await modal.getByRole('status').getByText('Copy failed; select the URL to copy it', { exact: true }).waitFor();
  await modal.getByRole('button', { name: 'Open link', exact: true }).click();
  await modal.waitFor({ state: 'detached' });
  assert.deepEqual(await page.evaluate(() => window.openedLinks), [longSource.url]);
  await links.first().click();
  await modal.waitFor();
  await page.locator('.cw-chat-message-actions').click();
  await modal.waitFor({ state: 'detached' });
  assert.deepEqual(errors, []);
  console.log(JSON.stringify({ passed: true, checks: ["canvas placement links and copy", "single history fold", "running segment peek", "1000 collapsed calls", "lazy pagination", "stable disclosure state", "auto-collapse on finish", "muted failure with expandable details", "start segment, live narration segment and reply tail once", "call icons (shell running opendirector stays terminal, animated logo in progress line)", "live timer", "320px one-line rows, readable short count and keyboard focus", "public messages", "plan, thinking and no history without calls", "four citation groups", "copy and reopen", "partial streaming citation", "bilingual missing sources", "card border and top-right close", "dark and light long URLs", "keyboard and focus restoration", "copy errors and opening links", "stored failure reason", "failure contrast on both sheets"] }));
} finally {
  await page.evaluate(() => window.replyFixture?.unmount()).catch(() => {});
  await browser.close();
}
