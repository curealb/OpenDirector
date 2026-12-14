import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import test from 'node:test';
import { compareVersions } from '../src/releases.mjs';
import { fetchReleases, selectRelease } from '../src/update-feed.mjs';
import releases from './releases.json' with { type: 'json' };

const [both, previous] = releases;
const windows = { ...both, assets: both.assets.slice(1), body: 'Windows' };
const mac = (cache, current = '0.1.5') => selectRelease(cache, current, 'darwin', 'arm64');
const sample = entries => fetchReleases(null, { fetchImpl: () => Response.json(entries) });

test('orders numeric components without a downgrade across major or minor versions', async () => {
  for (const [a, b] of [['0.1.10', '0.1.9'], ['2.0.0', '1.9.0'], ['1.10.0', '1.9.9']]) {
    assert.ok(compareVersions(a, b) > 0);
    assert.ok(compareVersions(b, a) < 0);
  }
  const tag_name = 'v1.0.' + '9'.repeat(65536);
  const html_url = 'https://github.com/ThinkFlowLab/OpenDirector/releases/tag/' + tag_name;
  const oversized = await sample([{ ...both, tag_name, html_url }]);
  assert.throws(() => mac(oversized), { code: 'invalid' });
  const cache = await sample([previous, both]);
  for (const current of ['0.1.8', '1.0.0']) {
    assert.equal(mac(cache, current).status, 'current');
    assert.equal(mac(cache, current).download, null);
  }
});

test('excludes previews, drafts and malformed tags even when they have both packages', async () => {
  const cache = await sample([
    { ...both, draft: true }, { ...both, prerelease: true }, previous,
    ...['v1.2.0-desktop-test.1', 'v01.2.3', 'v1.0', '1.0.0', 'v5.0.0-rc', 'v2.0.0+meta']
      .map(tag_name => ({ ...both, tag_name })),
  ]);
  assert.equal(mac(cache).latest, '0.1.7');
  assert.equal(mac(cache).download, previous.assets[0].browser_download_url);
});

test('only exact official uploaded packages for this release and architecture qualify', async () => {
  const asset = both.assets[0];
  const url = asset.browser_download_url;
  for (const patch of [
    { state: 'starter' }, { size: 0 }, { size: -1 }, { name: previous.assets[0].name },
    { name: asset.name.replace('arm64', 'x64') }, { name: asset.name + '.sha256' },
    ...[url.replace('https:', 'http:'), url.replace('github.com', 'github.com@evil.org'),
      url.replace('ThinkFlowLab', 'FayeSpica'), url.replace('/v0.1.8/', '/v0.1.7/'),
      url + '?x=1', url + '#tag', url + '.sha256', 'file:///tmp/installer',
    ].map(browser_download_url => ({ browser_download_url })),
  ]) {
    const state = mac(await sample([{ ...both, assets: [{ ...asset, ...patch }] }]));
    assert.equal(state.status, 'pending', JSON.stringify(patch));
    assert.equal(state.download, null);
  }
  const cache = await sample(releases);
  for (const [os, arch] of [['darwin', 'x64'], ['win32', 'arm64'], ['linux', 'x64']]) {
    assert.equal(selectRelease(cache, '0.1.5', os, arch).status, 'pending');
  }
  const foreign = await sample([{ ...both, html_url: 'https://evil.org' }]);
  assert.throws(() => mac(foreign), { code: 'invalid' });
});

async function fixture(t, handler) {
  const requests = [];
  const server = createServer((req, res) => {
    requests.push([req.url, req.headers['if-none-match']]);
    handler(req, res, requests.length);
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  t.after(() => { server.close(); server.closeAllConnections(); });
  const fetchImpl = (url, options) => {
    const { origin, pathname, search } = new URL(url);
    assert.equal(origin, 'https://api.github.com');
    assert.equal(pathname, '/repos/ThinkFlowLab/OpenDirector/releases');
    assert.equal(options.credentials, 'omit');
    assert.equal(options.redirect, 'error');
    assert.deepEqual(Object.keys(options.headers).filter(k => !['Accept', 'User-Agent', 'If-None-Match'].includes(k)), []);
    return fetch(`http://127.0.0.1:${server.address().port}${pathname}${search}`, options);
  };
  return { requests, read: (cache, timeout) => fetchReleases(cache, { fetchImpl, timeout }) };
}

test('304 on the first page does not mask a later installer or reuse the old running version', async t => {
  let updated = false;
  const { read, requests } = await fixture(t, (req, res) => {
    const first = req.url.endsWith('page=1');
    const tag = first ? 'W/"first"' : updated ? '"new"' : '"old"';
    if (req.headers['if-none-match'] === tag) return res.writeHead(304).end();
    if (first) res.setHeader('Link', '<https://untrusted.example>; rel="next"');
    const entries = first ? [windows] : [{ ...previous, body: 'Mac', assets: updated ? previous.assets : [] }];
    res.writeHead(200, { ETag: tag }).end(JSON.stringify(entries));
  });
  const initial = await read();
  assert.equal(mac(initial).status, 'pending');
  updated = true;
  const cache = await read(JSON.parse(JSON.stringify(initial)));
  assert.deepEqual(mac(cache), {
    latest: '0.1.8', compatible: '0.1.7', release: both.html_url, status: 'available',
    notes: 'Mac', download: previous.assets[0].browser_download_url,
  });
  const win = selectRelease(cache, '0.1.5', 'win32', 'x64');
  assert.equal(win.download, both.assets[2].browser_download_url);
  assert.equal(win.notes, 'Windows');
  const fresh = await read(cache);
  assert.equal(mac(fresh, '0.1.7').status, 'pending');
  assert.equal(mac(fresh, '0.1.8').status, 'current');
  const path = '/repos/ThinkFlowLab/OpenDirector/releases?per_page=100&page=';
  assert.deepEqual(requests, [
    [path + 1, undefined], [path + 2, undefined], [path + 1, 'W/"first"'],
    [path + 2, '"old"'], [path + 1, 'W/"first"'], [path + 2, '"new"'],
  ]);
});

test('an unusable cache never sends a validator and retries a lone 304 once', async t => {
  const { read, requests } = await fixture(t, (_, res, count) => {
    if (count % 2) return res.writeHead(304).end();
    res.writeHead(200, { ETag: '"valid"' }).end(JSON.stringify(releases));
  });
  const cache = await read();
  cache[0].entries = null;
  assert.throws(() => mac(cache), { code: 'invalid' });
  assert.equal(mac(await read(cache)).status, 'available');
  assert.deepEqual(requests.map(([, tag]) => tag), Array(4).fill(undefined));
});

test('reports transport, server, timeout and parsing failures separately and honors retry headers', async t => {
  const reset = Math.ceil(Date.now() / 1000) + 120;
  const { read } = await fixture(t, (req, res, count) => {
    switch (count) {
      case 1: return res.writeHead(403, { 'X-RateLimit-Remaining': '0', 'X-RateLimit-Reset': reset }).end();
      case 2: return res.writeHead(429, { 'Retry-After': '90' }).end();
      case 3: return res.writeHead(503, { 'Retry-After': new Date(reset * 1000).toUTCString() }).end();
      case 4: return res.end('not json');
      case 5: return res.end('[{}]');
      case 6: return req.socket.destroy();
      default: return;
    }
  });
  await assert.rejects(read(), { code: 'limited', retryAt: reset * 1000 });
  const before = Date.now();
  await assert.rejects(read(), err => err.code === 'limited' && err.retryAt >= before + 90_000);
  await assert.rejects(read(), { code: 'server', retryAt: reset * 1000 });
  await assert.rejects(read(), { code: 'invalid' });
  await assert.rejects(read(), { code: 'invalid' });
  await assert.rejects(read(), { code: 'network' });
  await assert.rejects(read(null, 50), { code: 'timeout' });
  const empty = await sample([]);
  assert.throws(() => mac(empty), { code: 'invalid' });
});

test('an oversized response cannot replace a good cache', async () => {
  const cache = await sample(releases);
  const oversized = new Response(new Uint8Array(16 * 1024 * 1024 + 1));
  await assert.rejects(fetchReleases(cache, { fetchImpl: () => oversized }), { code: 'invalid' });
  assert.equal(mac(cache).compatible, '0.1.8');
});
