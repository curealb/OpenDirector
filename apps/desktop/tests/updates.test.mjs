import assert from 'node:assert/strict';
import { mkdtemp, readFile, rm, symlink, truncate, writeFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { createUpdates } from '../src/updates.mjs';

const hour = 3_600_000;
const releases = 'https://github.com/ThinkFlowLab/OpenDirector/releases';

function feed(mac = true) {
  return Response.json(['0.1.8', '0.1.7'].map(version => {
    const name = 'OpenDirector-v' + version + '-mac-arm64-adhoc.dmg';
    return {
      tag_name: 'v' + version, draft: false, prerelease: false, body: 'Notes ' + version,
      html_url: releases + '/tag/v' + version,
      assets: mac || version === '0.1.7' ? [{
        name, state: 'uploaded', size: 100, browser_download_url: releases + '/download/v' + version + '/' + name,
      }] : [],
    };
  }), { headers: { ETag: '"feed"' } });
}

async function setup(t) {
  const directory = await mkdtemp(join(tmpdir(), 'od-updates-'));
  const events = [];
  const requests = t.mock.method(globalThis, 'fetch', async () => feed()).mock;
  const clock = t.mock.timers;
  clock.enable({ apis: ['Date', 'setTimeout'], now: Date.UTC(2026, 8, 1) });
  let app;
  t.after(async () => {
    app.stop();
    await rm(directory, { recursive: true, force: true });
  });
  async function launch(options = {}) {
    app?.stop();
    app = createUpdates({
      directory, current: '0.1.5', packaged: true, platform: 'darwin', arch: 'arm64',
      notify: value => events.push(value), log: () => {}, ...options,
    });
    await app.start();
    return app;
  }
  return { launch, clock, requests, events, directory };
}

test('initial delay, shared manual check, daily cadence, restart, sleep and clock correction', async t => {
  const { launch, clock, requests, events } = await setup(t);
  const first = await launch();
  await first.start();
  clock.tick(59_999);
  await first.resume();
  assert.equal(requests.callCount(), 0);
  const gate = Promise.withResolvers();
  requests.mockImplementationOnce(() => gate.promise);
  clock.tick(1);
  const manual = first.check();
  assert.equal((await first.snapshot()).checking, true);
  gate.resolve(feed());
  const receipt = await manual;
  assert.equal(receipt.lastSuccess, Date.now());
  assert.equal(receipt.badge, true);
  assert.equal(requests.callCount(), 1);
  assert.deepEqual(events.map(e => e.checking), [true, false]);
  for (let i = 0; i < 3; i++) {
    const app = await launch();
    clock.tick(60_000);
    await app.resume();
  }
  const app = await launch();
  clock.tick(60_000 + 23 * hour);
  await app.snapshot();
  assert.equal(requests.callCount(), 1);
  clock.tick(hour);
  await app.snapshot();
  assert.equal(requests.callCount(), 2);
  await app.resume();
  clock.setTime(Date.now() + 50 * hour);
  await Promise.all([app.resume(), app.resume()]);
  assert.equal(requests.callCount(), 3);
  clock.setTime(Date.now() - 48 * hour);
  await app.resume();
  await app.resume();
  assert.equal(requests.callCount(), 4);
  app.stop();
  clock.tick(48 * hour);
  await app.resume();
  assert.equal(requests.callCount(), 4);
});

test('disabling during a check survives its completion and relaunch, development is manual only', async t => {
  const { launch, clock, requests } = await setup(t);
  const app = await launch();
  const gate = Promise.withResolvers();
  requests.mockImplementationOnce(() => gate.promise);
  clock.tick(60_000);
  const pending = app.check();
  await app.setAutomatic(false);
  gate.resolve(feed());
  assert.equal((await pending).automatic, false);
  const next = await launch();
  clock.tick(72 * hour);
  assert.equal((await next.resume()).automatic, false);
  assert.equal(requests.callCount(), 1);
  await next.check();
  await next.setAutomatic(true);
  const dev = await launch({ packaged: false });
  clock.tick(72 * hour);
  assert.equal((await dev.resume()).automatic, false);
  assert.equal(requests.callCount(), 2);
  assert.equal((await dev.check()).compatible, '0.1.8');
  assert.equal(requests.callCount(), 3);
});

test('skip only the offered package, restore notification for added package, recheck 304 after upgrade', async t => {
  const { launch, requests } = await setup(t);
  requests.mockImplementationOnce(() => feed(false));
  const app = await launch();
  const old = await app.check();
  assert.equal(old.latest, '0.1.8');
  assert.equal(old.compatible, '0.1.7');
  assert.equal(old.notes, 'Notes 0.1.7');
  assert.equal('download' in old, false);
  assert.equal('release' in old, false);
  assert.equal(app.target('release', old.latest), releases + '/tag/v0.1.8');
  assert.equal(app.target('download', old.compatible), releases + '/download/v0.1.7/OpenDirector-v0.1.7-mac-arm64-adhoc.dmg');
  assert.equal(app.target('download', old.latest), null);
  assert.equal(app.target('https://evil.test/', '0.1.7'), null);
  assert.equal((await app.skip(old.latest)).badge, true);
  assert.equal((await app.skip(old.compatible)).badge, false);
  const next = await launch();
  assert.equal((await next.snapshot()).badge, false);
  requests.mockImplementationOnce(() => feed(false));
  const manual = await next.check();
  assert.equal(manual.status, 'available');
  assert.equal(manual.badge, false);
  const newer = await next.check();
  assert.equal(newer.badge, true);
  assert.equal(newer.compatible, '0.1.8');
  assert.equal(next.target('download', old.compatible), null);
  const upgraded = await launch({ current: '0.1.8' });
  assert.equal((await upgraded.snapshot()).badge, false);
  assert.equal((await upgraded.check()).status, 'current');
  assert.equal(new Headers(requests.calls.at(-1).arguments[1].headers).has('if-none-match'), false);
  requests.mockImplementationOnce(() => new Response(null, { status: 304 }));
  const current = await upgraded.check();
  assert.equal(current.status, 'current');
  assert.equal(current.skipped, null);
  assert.equal(upgraded.target('download', current.latest), null);
  assert.equal(new Headers(requests.calls.at(-1).arguments[1].headers).get('if-none-match'), '"feed"');
});

test('corrupt cache cannot forge a badge or invalidate the opt-out', async t => {
  const { directory, launch, requests } = await setup(t);
  const app = await launch();
  await app.check();
  await app.setAutomatic(false);
  const path = join(directory, 'update-cache.json');
  const modified = (await readFile(path, 'utf8')).replaceAll('0.1.8', '9.9.9');
  for (const value of [modified, '{']) {
    await writeFile(path, value);
    const next = await launch();
    const state = await next.snapshot();
    assert.equal(state.automatic, false);
    assert.equal(state.status, 'idle');
    assert.equal(state.badge, false);
    assert.equal((await next.check()).compatible, '0.1.8');
    assert.equal(new Headers(requests.calls.at(-1).arguments[1].headers).has('if-none-match'), false);
  }
});

test('backoff survives relaunch, manual retry observes server limit and preserves successful timestamp', async t => {
  const { launch, clock, requests } = await setup(t);
  const app = await launch();
  requests.mockImplementationOnce(() => { throw new TypeError('offline'); });
  clock.tick(60_000);
  assert.equal((await app.resume()).error, 'network');
  const next = await launch();
  clock.tick(60_000);
  assert.equal((await next.resume()).lastSuccess, null);
  assert.equal(requests.callCount(), 1);
  requests.mockImplementationOnce(() => new Response(null, { status: 503 }));
  clock.tick(hour);
  assert.equal((await next.resume()).error, 'server');
  clock.tick(hour);
  await next.resume();
  assert.equal(requests.callCount(), 2);
  clock.tick(hour);
  const success = await next.resume();
  assert.equal(success.error, null);
  assert.equal(requests.callCount(), 3);
  clock.tick(hour);
  requests.mockImplementationOnce(() => new Response(null, { status: 429, headers: { 'Retry-After': '7200' } }));
  assert.equal((await next.check()).error, 'limited');
  const restarted = await launch();
  clock.tick(hour);
  const limited = await restarted.check();
  assert.equal(limited.lastSuccess, success.lastSuccess);
  assert.equal(limited.retryAt, Date.now() + hour);
  assert.equal(requests.callCount(), 4);
  clock.tick(hour);
  assert.equal((await restarted.check()).error, null);
  assert.equal(requests.callCount(), 5);
});

test('clock rollback during a retry window neither drops the limit nor stalls checks', async t => {
  const { launch, requests, clock } = await setup(t);
  const app = await launch();
  requests.mockImplementationOnce(() => new Response(null, { status: 403, headers: {
    'X-RateLimit-Remaining': '0', 'X-RateLimit-Reset': String((Date.now() + hour) / 1000),
  } }));
  await app.check();
  clock.setTime(Date.now() - 48 * hour);
  const limit = await app.check();
  assert.equal(limit.retryAt, Date.now() + hour);
  assert.equal(requests.callCount(), 1);
  clock.tick(hour);
  assert.equal((await app.check()).status, 'available');
  assert.equal(requests.callCount(), 2);
});

test('unreadable preferences default to no automatic traffic until explicitly enabled', async t => {
  const { launch, requests, clock, directory } = await setup(t);
  await writeFile(join(directory, 'update-preferences.json'), '{"automatic":"false"}');
  const app = await launch();
  clock.tick(60_000);
  const result = await app.resume();
  assert.equal(result.error, 'storage');
  assert.equal(result.automatic, false);
  assert.equal(requests.callCount(), 0);
  await app.setAutomatic(true);
  const next = await launch();
  clock.tick(60_000);
  assert.equal((await next.resume()).badge, true);
  assert.equal(requests.callCount(), 1);
});

test('disk history restores the offer but only live responses can supply request headers', async t => {
  const { directory, launch, requests } = await setup(t);
  await (await launch()).check();
  const path = join(directory, 'update-cache.json');
  const { digest, ...history } = JSON.parse(await readFile(path, 'utf8'));
  history.cache[0].etag = '"local-only"';
  const checksum = createHash('sha256').update(JSON.stringify(history)).digest('hex');
  await writeFile(path, JSON.stringify({ ...history, digest: checksum }));
  const next = await launch();
  assert.equal((await next.snapshot()).badge, true);
  requests.mockImplementationOnce(() => new Response(null, { status: 304 }));
  assert.equal((await next.check()).status, 'available');
  requests.mockImplementationOnce(() => new Response(null, { status: 304 }));
  assert.equal((await next.check()).status, 'available');
  const validators = requests.calls.map(call => new Headers(call.arguments[1].headers).get('if-none-match'));
  assert.deepEqual(validators, [null, null, null, '"feed"']);
  assert.equal(JSON.parse(await readFile(path, 'utf8')).cache[0].etag, null);
});

test('linked preferences cannot opt in to network checks', { skip: process.platform === 'win32' }, async t => {
  const { directory, launch, requests } = await setup(t);
  const target = join(directory, 'other.json');
  await writeFile(target, JSON.stringify({ automatic: true, skipped: null }));
  await symlink(target, join(directory, 'update-preferences.json'));
  const app = await launch();
  assert.equal((await app.snapshot()).error, 'storage');
  assert.equal((await app.snapshot()).automatic, false);
  assert.equal(requests.callCount(), 0);
});

test('oversized preferences are rejected before parsing', async t => {
  const { directory, launch } = await setup(t);
  const file = join(directory, 'update-preferences.json');
  await writeFile(file, '{}');
  await truncate(file, 16 * 1024 * 1024 + 1);
  const state = await (await launch()).snapshot();
  assert.equal(state.error, 'storage');
  assert.equal(state.automatic, false);
});
