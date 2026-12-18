import assert from 'node:assert/strict';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createLargeVideo, guardLargeVideoDataUrl, largeVideoState, verifyLargeVideoBytes } from '../../../apps/desktop/scripts/large-video.mjs';

import { launchBrowser } from '../engine.mjs';
const web = process.env.CREATION_WEB_URL ?? 'http://127.0.0.1:5179';
const api = process.env.CREATION_API_URL ?? 'http://127.0.0.1:8019';
const projectId = crypto.randomUUID();
const base = '/api/creation/projects/' + projectId;
const headers = { 'X-OpenDirector-Request': '1', 'Content-Type': 'application/json' };
assert.equal((await fetch(api + '/api/creation-test-health', { headers }).then(r => r.json())).isolated, true);
const create = await fetch(api + base + '/commands', {
  method: 'POST', headers, body: JSON.stringify({
    projectId, commandId: crypto.randomUUID(), type: 'project.create', payload: { name: 'Large video ' + projectId },
  }),
});
assert.ok(create.ok, await create.text());
const folder = await mkdtemp(join(tmpdir(), 'od-large-video-'));
try {
  const name = 'large-video.mp4';
  const path = join(folder, name);
  const fixture = await createLargeVideo(path);
  const browser = await launchBrowser();
  try {
    const page = await browser.newPage({ locale: "en-US" });
    await page.addInitScript(() => localStorage.setItem('opendirector.modelSetup.v1', 'dismissed'));
    await page.addInitScript(guardLargeVideoDataUrl, name);
    await page.goto(web + '/ai-tool/ai-canvas/' + projectId);
    await page.getByText('Saved on this device', { exact: true }).waitFor();
    await page.getByLabel('Choose local asset files', { exact: true }).setInputFiles(path);
    async function verify() {
      const expression = `(${largeVideoState})(${JSON.stringify(projectId)}, ${JSON.stringify(fixture)})`;
      let result;
      const deadline = Date.now() + 30_000;
      while (!result && Date.now() < deadline) {
        result = await page.evaluate(expression);
        if (!result) await new Promise(resolve => setTimeout(resolve, 200));
      }
      assert.ok(result, 'Large video did not bind to a saved canvas node');
      if (result.blocked) {
        const snapshot = await fetch(api + base, { headers }).then(r => r.json());
        assert.equal(snapshot.assets.length, 0);
        assert.fail('Large video import attempted FileReader.readAsDataURL');
      }
      await verifyLargeVideoBytes(await fetch(api + base + '/assets/' + result.assetId + '/content', { headers }), fixture);
      await page.locator(`.react-flow__node[data-id="${result.nodeId}"]`).waitFor();
      return result;
    }
    const imported = await verify();
    const sourcePath = base + '/assets/' + imported.assetId;
    let originalReads = 0;
    let canvasThumbnailReads = 0;
    page.on('request', (request) => {
      const path = new URL(request.url()).pathname;
      if (path === sourcePath + '/content') originalReads += 1;
      if (path === sourcePath + '/canvas-thumbnail') canvasThumbnailReads += 1;
    });
    await page.mouse.move(0, 0);
    await page.reload();
    assert.deepEqual(await verify(), imported);
    const node = page.locator(`.react-flow__node[data-id="${imported.nodeId}"]`);
    const video = node.locator('video.cw-video-preview');
    await page.waitForFunction(id => {
      const media = document.querySelector(`.react-flow__node[data-id="${id}"] video`);
      return media?.poster.startsWith('blob:');
    }, imported.nodeId);
    const posterWidth = await video.evaluate(async media => {
      const poster = new Image();
      poster.src = media.poster;
      await poster.decode();
      return poster.naturalWidth;
    });
    assert.ok(posterWidth > 0 && posterWidth <= 640);
    assert.equal(await video.evaluate(media => media.currentSrc), '');
    assert.equal(originalReads, 0, 'Reloading must not fetch the original video for the canvas poster');
    assert.equal(canvasThumbnailReads, 1, 'Reloading should use the canvas-only display path once');

    await page.route('**' + sourcePath + '/content', route => route.fulfill({
      status: 404,
      json: { detail: 'The original is temporarily unavailable' },
    }), { times: 1 });
    await video.hover();
    const retry = node.getByRole('button', { name: 'Retry', exact: true });
    await retry.waitFor({ timeout: 6000 });
    assert.ok((await video.getAttribute('poster'))?.startsWith('blob:'));
    assert.equal(originalReads, 1);

    let releaseRead;
    const gate = new Promise(resolve => { releaseRead = resolve; });
    await page.route('**' + sourcePath + '/content', async route => {
      await gate;
      await route.continue();
    });
    try {
      await Promise.all([
        page.waitForRequest(r => new URL(r.url()).pathname === sourcePath + '/content'),
        retry.click(),
      ]);
      await page.mouse.move(0, 0);
    } finally {
      releaseRead();
    }
    await page.waitForFunction(id => {
      const media = document.querySelector(`.react-flow__node[data-id="${id}"] video`);
      return media?.readyState >= 2;
    }, imported.nodeId);
    assert.equal(await video.evaluate(media => media.paused && media.currentTime === 0), true,
      'Leaving a hover before original bytes arrive must not start playback afterwards');
    assert.equal(originalReads, 2);
    await node.locator('.cw-node-type').click();
    const play = node.getByRole('button', { name: 'Play', exact: true });
    await play.press('Enter');
    await page.waitForFunction(id => {
      const media = document.querySelector(`.react-flow__node[data-id="${id}"] video`);
      return media && !media.paused && media.currentTime > 0;
    }, imported.nodeId);
    await node.getByRole('button', {name:'Pause',exact:true}).press('Enter');
    assert.equal(await video.evaluate(media => media.paused), true);
    assert.equal(originalReads, 2, 'Explicit play should reuse the original loaded by the retry');
    console.log(JSON.stringify({ ...fixture, ...imported, reopened: true, posterWidth, originalReads }));
  } finally {
    await browser.close();
  }
} finally {
  await rm(folder, { recursive: true, force: true });
}
