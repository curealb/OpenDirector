/** Harness-independent activity rendering against Vite; no project or model calls. */
import assert from "node:assert/strict";
import { launchBrowser } from "./engine.mjs";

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
  const group = page.locator(".cw-chat-tool-group > details");
  const calls = tools(1000);
  await render(message(calls));
  await page.locator('.cw-chat-execution-history > summary').click();
  await group.getByText("Activity · 1000 calls", { exact: true }).waitFor();
  await page.locator(".cw-chat-tool-group-items").waitFor({ state: "detached" });
  assert.equal(await group.getAttribute("open"), null);
  assert.equal(await page.locator('[role="status"]').innerText(), "Running: Read a web page");
  assert.equal(await page.locator(".cw-chat-markdown").innerText(), prefix);

  await group.locator(":scope > summary").click();
  await page.waitForFunction(() => document.querySelectorAll(".cw-chat-tool-group-items > details").length === 50);
  const first = group.locator(".cw-chat-tool-group-items > details").first();
  await first.locator(":scope > summary").click();
  calls.push({ ...calls.at(-1), id: "call-1000" });
  await render(message(calls));
  await page.waitForFunction(() => document.querySelectorAll(".cw-chat-tool-group-items > details").length === 51);
  assert.notEqual(await first.getAttribute("open"), null);
  assert.notEqual(await group.getAttribute("open"), null);
  await group.getByRole("button", { name: "Show 50 earlier calls", exact: true }).click();
  await page.waitForFunction(() => document.querySelectorAll(".cw-chat-tool-group-items > details").length === 101);

  await group.locator(":scope > summary").click();
  await page.waitForFunction(() => !document.querySelector(".cw-chat-tool-group-items"));
  calls.forEach((call, index) => {
    if (call.status === "running") calls[index] = { ...call, status: "complete" };
  });
  calls[calls.length - 1] = { ...calls.at(-1), status: "failed", error: "Page unavailable" };
  await render({ ...message(calls, prefix + "Done."), status: "complete" });
  await group.getByText("1000/1001 complete · 1 failed", { exact: true }).waitFor();
  assert.equal(await page.getByText("Page unavailable", { exact: true }).count(), 0);
  assert.equal(await group.evaluate((element) => element.classList.contains('is-failed')), false);
  await group.locator(":scope > summary").click();
  const failure = page.locator('.cw-chat-tool-group-items > details.is-failed');
  await failure.locator(':scope > summary').click();
  await page.getByText("Page unavailable", { exact: true }).waitFor();
  await group.locator(":scope > summary").click();
  await page.locator(".cw-chat-tool-group-items").waitFor({ state: "detached" });
  assert.equal(await page.locator(".cw-chat-markdown").last().innerText(), "Done.");
  assert.equal(await page.locator('[role="status"]').count(), 0);

  await render({ ...message([]), plan: [{ content: "Check assets", status: "in_progress" }] });
  await page.getByText("Running plan: Check assets", { exact: true }).waitFor();
  await page.locator(".cw-chat-plan > summary").click();
  await page.getByText("Check assets", { exact: true }).waitFor();
  await render(message([]), true);
  await page.getByText("Thinking…", { exact: true }).waitFor();

  const suggestionList = "\n\n- Expand the opening\n- Change the ending\n- Save the storyboard\n\n";
  const replyText = prefix + "Done." + suggestionList;
  const suggestionCalls = [{ ...tools(1)[0], status: "complete" }];
  await render(message(suggestionCalls, replyText + "[opendirector-rep"));
  const execution = page.locator(".cw-chat-execution-history");
  await execution.locator(":scope > summary").click();
  await execution.getByText("Expand the opening", { exact: true }).waitFor();
  assert.ok(!(await execution.innerText()).includes("opendirector-rep"));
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
  console.log(JSON.stringify({ passed: true, checks: ["1000 collapsed calls", "lazy pagination", "stable disclosure state", "muted failure with expandable details", "public messages", "plan and thinking", "four citation groups", "copy and reopen", "partial streaming citation", "bilingual missing sources", "card border and top-right close", "dark and light long URLs", "keyboard and focus restoration", "copy errors and opening links", "stored failure reason", "failure contrast on both sheets"] }));
} finally {
  await page.evaluate(() => window.replyFixture?.unmount()).catch(() => {});
  await browser.close();
}
