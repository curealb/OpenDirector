import assert from 'node:assert/strict';
import { mkdtemp, mkdir } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { execFileSync, spawn } from 'node:child_process';
import { once } from 'node:events';
import { createInterface } from 'node:readline';
import { setTimeout as delay } from 'node:timers/promises';
import { addCanvasNode } from '../../../tests/browser/canvas_creation.mjs';
import releases from '../tests/releases.json' with { type: 'json' };

const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright-core');
const executablePath = resolve(process.argv[2]);
const runtime = resolve(dirname(executablePath), process.platform === 'darwin' ? '../Resources/runtime' : 'resources/runtime');
const data = await mkdtemp(join(tmpdir(), 'od-update-'));
const evidence = process.env.OPENDIRECTOR_DESKTOP_EVIDENCE || data;
await mkdir(evidence, { recursive: true });
console.log('Evidence', evidence);
const child = spawn(executablePath, ['--inspect=0', '--remote-debugging-port=0'], { env: {
  ...process.env,
  OPENDIRECTOR_DESKTOP_DATA: data, OPENDIRECTOR_ROOT: join(data, 'workspace'), OPENDIRECTOR_DESKTOP_PORT: '0', OPENCODE_DISABLE_MODELS_FETCH: '1', OPENCODE_PURE: '1',
}, stdio: ['ignore','ignore','pipe'] });
const deadline = setTimeout(() => child.kill('SIGKILL'), 145000);
child.once('exit', () => clearTimeout(deadline));
let inspector, endpoint;
for await (const line of createInterface({ input: child.stderr })) {
  if (line.startsWith('Debugger listening on ')) inspector = line.split(' ').at(-1);
  if (line.startsWith('DevTools listening on ')) endpoint = line.split(' ').at(-1);
  if (endpoint && inspector) break;
}
const socket = new WebSocket(inspector);
await once(socket, 'open');
let id = 0;
async function evaluate(fn, arg) {
  const request = ++id;
  socket.send(JSON.stringify({ id: request, method: 'Runtime.evaluate', params: {
    expression: `(${fn})(require('electron'),${JSON.stringify(arg)})`,
    includeCommandLineAPI: true, returnByValue: true, awaitPromise: true,
  } }));
  while (true) {
    const [event] = await once(socket, 'message');
    const message = JSON.parse(event.data);
    if (message.id !== request) continue;
    if (message.result.exceptionDetails) throw Error(message.result.result.description);
    return message.result.result.value;
  }
}
const app = { evaluate, async close() {
  await evaluate(({ app }) => { app.quit(); });
  socket.close();
} };
while (!await evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows().some(w => w.isVisible()))) {
  await delay(200);
}
const browser = await chromium.connectOverCDP(endpoint);
const page = browser.contexts()[0].pages()[0];
page.setDefaultTimeout(15000);
const shot = name => page.screenshot({ path: join(evidence, name + '.png') });
const button = name => page.getByRole('button', { name, exact: true });
async function locale(value) {
  await page.evaluate(newValue => window.dispatchEvent(new StorageEvent('storage', {
    key: 'opendirector.locale.v1', newValue,
  })), value);
  await page.waitForFunction(lang => document.documentElement.lang === lang, value);
}
try {
  const current = await app.evaluate(({ app }) => app.getVersion());
  const next = String(Number(current.split('.')[0]) + 1) + '.0.0';
  const feed = JSON.parse(JSON.stringify(releases[0]).replaceAll('0.1.8', next));
  feed.body = [
    '## Highlights', '', '- **Timeline** preview', '- `MP4` [export](https://example.org)',
    '', '![untrusted](https://example.org/image.png)', '', '<img src=x onerror=alert(1)>',
  ].join('\n');
  await app.evaluate(({ ipcMain, shell }, release) => {
    const original = globalThis.fetch;
    globalThis.opened = [];
    shell.openExternal = async url => { globalThis.opened.push(url); };
    globalThis.requestCount = 0;
    globalThis.fetch = async (url, options) => {
      if (!String(url).startsWith('https://api.github.com/')) return original(url, options);
      globalThis.requestCount++;
      if (globalThis.requestCount === 1) await new Promise(resolve => { globalThis.reply = resolve; });
      if (globalThis.offline) throw new TypeError('offline');
      return Response.json([release]);
    };
    ipcMain.on('desktop:exporting', (_, active) => {
      if (active) globalThis.reply?.();
    });
  }, feed);
  await page.evaluate(() => {
    localStorage.setItem('opendirector.modelSetup.v1', 'dismissed');
    localStorage.setItem('opendirector.locale.v1', 'en-US');
  });
  await page.reload();
  await page.locator('.cw-save-status i.saved').waitFor();
  await page.locator('.react-flow').waitFor();
  await locale('en-US');
  const cdp = await page.context().newCDPSession(page);
  const files = [fileURLToPath(new URL('../../../apps/web/src/assets/open_director_logo.png', import.meta.url))];
  const rect = await page.locator('.react-flow').first().boundingBox();
  for (const type of ['dragEnter', 'dragOver', 'drop']) {
    await cdp.send('Input.dispatchDragEvent', { type, x: rect.x + 180, y: rect.y + 260,
      data: { items: [], files, dragOperationsMask: 1 } });
  }
  await page.locator('.react-flow__node img').first().waitFor();
  await page.locator('.cw-save-status i.saved').waitFor();
  await addCanvasNode(page, 'Timeline');
  await page.locator('.cw-workspace').focus();
  await page.keyboard.press('Shift+1');
  await button('Open timeline').click();
  await page.locator('.cw-timeline-library-item button').first().click();
  await page.locator('.cw-timeline-clip').first().waitFor();
  const seek = page.locator('.cw-timeline-seek');
  await seek.press('ArrowRight');
  const position = await seek.inputValue();
  console.log('Waiting for the first automatic check');
  await page.evaluate(() => new Promise((resolve, reject) => {
    const timeout = setTimeout(() => reject(Error('No automatic check')), 75000);
    const stop = window.opendirectorDesktop.updates.subscribe(state => {
      if (state.checking) { clearTimeout(timeout); stop(); resolve(); }
    });
  }));
  console.log('Automatic check started');
  await page.evaluate(() => {
    const stop = window.opendirectorDesktop.updates.subscribe(state => {
      if (!state.badge) return;
      stop();
      window.duringRender = !document.querySelector('.cw-update-dialog') &&
        ![...document.querySelectorAll('button')].some(b => b.textContent === 'Download MP4');
    });
  });
  await button('Render MP4').click();
  await page.locator('.cw-update-badge').waitFor();
  await button('Download MP4').waitFor();
  assert.equal(await page.evaluate(() => window.duringRender), true);
  assert.equal(await seek.inputValue(), position);
  assert.equal(await app.evaluate(() => globalThis.requestCount), 1);
  const output = join(evidence, 'export.mp4');
  await app.evaluate(({ BrowserWindow }, path) => {
    BrowserWindow.getAllWindows()[0].webContents.session.once('will-download', (_, item) => {
      item.setSavePath(path);
      item.once('done', (_, state) => { globalThis.saved = state; });
    });
  }, output);
  await button('Download MP4').click();
  for (let i = 0; i < 100 && !await app.evaluate(() => globalThis.saved); i++) await delay(100);
  assert.equal(await app.evaluate(() => globalThis.saved), 'completed');
  const probe = join(runtime, 'bin', process.platform === 'win32' ? 'ffprobe.exe' : 'ffprobe');
  const frames = execFileSync(probe, ['-v', 'error', '-count_frames', '-select_streams', 'v:0',
    '-show_entries', 'stream=nb_read_frames', '-of', 'csv=p=0', output], { encoding: 'utf8' }).trim();
  assert.equal(frames, '150');
  await shot('export');
  await button('Close editor').click();
  await page.locator('.cw-update-badge').click();
  await page.locator('.cw-update-download').waitFor();
  const notes = page.locator('.cw-update-notes');
  assert.equal(await notes.locator('h2').innerText(), 'Highlights');
  assert.equal(await notes.locator('li [data-streamdown=strong]').innerText(), 'Timeline');
  assert.equal(await notes.locator('li code').innerText(), 'MP4');
  assert.match(await notes.innerText(), /export/);
  assert.equal(await notes.locator('img, a, button, iframe, script').count(), 0);
  await shot('available');
  await page.locator('.cw-update-release').click();
  await page.locator('.cw-update-download').click();
  const installer = feed.assets.find(a => a.name.endsWith(process.platform === 'darwin' ? '.dmg' : '.exe'));
  assert.equal(await page.evaluate(() => window.opendirectorDesktop.updates.open('https://example.com')), false);
  assert.deepEqual(await app.evaluate(() => globalThis.opened), [feed.html_url, installer.browser_download_url]);
  await page.locator('.cw-update-later').click();
  await page.locator('.cw-update-badge').waitFor();
  if (!await page.locator('.od-sidebar-settings .cw-icon-button').isVisible()) await page.locator('.od-caption-actions button').first().click();
  await page.locator('.od-sidebar-settings .cw-icon-button').click();
  await button('About').click();
  await page.locator('.cw-update-skip').waitFor();
  await locale('zh-CN');
  await shot('about-zh');
  await page.locator('#updates-automatic').click();
  await page.locator('#updates-automatic[aria-checked=false]').waitFor();
  await page.locator('.cw-update-skip').click();
  await page.locator('.cw-update-badge').waitFor({ state: 'hidden' });
  await page.locator('#settings-dialog .cw-settings-close').click();
  if (process.platform === 'darwin') {
    const label = await app.evaluate(({ Menu }) => {
      const item = Menu.getApplicationMenu().getMenuItemById('check-updates');
      item.click();
      return item.label;
    });
    assert.equal(label, '检查更新…');
  } else {
    await page.locator('.cw-update-dialog').waitFor({ state: 'hidden' });
    await page.locator('.od-sidebar-settings .cw-icon-button').click();
    await button('关于').click();
    await page.locator('.cw-update-check').click();
  }
  await page.locator('.cw-update-download').waitFor();
  await app.evaluate(() => { globalThis.offline = true; });
  await page.locator('.cw-update-check').click();
  await page.getByText(/无法连接 GitHub/).waitFor();
  await shot('offline-zh');
  await locale('en-US');
  await page.getByText(/Could not reach GitHub/).waitFor();
  await shot('offline-en');
  await app.evaluate(() => { globalThis.offline = false; });
  await page.locator('.cw-update-check').click();
  await page.getByText(/Could not reach GitHub/).waitFor({ state: 'hidden' });
  console.log('PASS', { current, next, frames, target: installer.browser_download_url });
} catch (error) {
  await shot('failure');
  console.error((await page.locator('body').innerText()).slice(-800));
  throw error;
} finally {
  await browser.close();
  await app.close();
}
