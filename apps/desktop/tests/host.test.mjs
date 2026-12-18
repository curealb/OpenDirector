import { test } from 'node:test';
import assert from 'node:assert/strict';
import { eventSchema, proxyRequest, videoPlayback } from '../src/host.mjs';
import { messages } from '../src/locale.mjs';
import { migrationMessages } from '../src/migration-locale.mjs';
import { registerCommand } from '../src/command.mjs';
import { mkdtemp, readlink, rm, writeFile, readFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

test('Host readiness rejects foreign origins and malformed control messages', () => {
  const ready = { type: 'ready', version: 1, runtime: {}, workspace: '/path/to/workspace' };
  for (const url of ['https://evil.test', 'http://localhost:80', 'http://127.0.0.1:42/?token=x', 'http://u:p@127.0.0.1:42']) {
    assert.equal(eventSchema.safeParse({ ...ready, url }).success, false);
  }
  assert.equal(eventSchema.safeParse({ ...ready, url: 'http://127.0.0.1:23456' }).success, true);
});

test('Proxy forwards only the owned Host and streams media range responses', async () => {
  const host = { url: 'http://127.0.0.1:18000' };
  let calls = 0;
  const fetcher = async (url, options) => {
    calls += 1;
    assert.equal(url, host.url + '/api/media');
    assert.equal(options.headers.get('range'), 'bytes=2-4');
    assert.equal(options.headers.has('cookie'), false);
    assert.equal(options.redirect, 'manual');
    return new Response('abc', { status: 206, headers: { 'content-range': 'bytes 2-4/10', 'set-cookie': 'secret=x', 'connection': 'close' } });
  };
  const response = await proxyRequest(new Request('opendirector://app/api/media', { headers: { range: 'bytes=2-4', cookie: 'x=y' } }), host, fetcher);
  assert.equal(response.status, 206);
  assert.equal(response.headers.get('content-range'), 'bytes 2-4/10');
  assert.equal(response.headers.has('set-cookie'), false);
  assert.equal(await response.text(), 'abc');
  assert.equal((await proxyRequest(new Request('opendirector://other/api/media'), host, fetcher)).status, 403);
  assert.equal((await proxyRequest(new Request('opendirector://app//other.test/media'), host, fetcher)).status, 403);
  assert.equal(calls, 1);
});

test('Native dialogs have matching bilingual keys', () => {
  assert.deepEqual(Object.keys(messages['en-US']).sort(), Object.keys(messages['zh-CN']).sort());
  for (const key of ['reasons', 'statuses']) {
    assert.deepEqual(Object.keys(migrationMessages['en-US'][key]).sort(), Object.keys(migrationMessages['zh-CN'][key]).sort());
  }
  assert.deepEqual(Object.keys(migrationMessages['en-US']).sort(), Object.keys(migrationMessages['zh-CN']).sort());
});

test('Command registration preserves existing files and supports repeated installation', async () => {
  const directory = await mkdtemp(join(tmpdir(), 'od-command-'));
  const destination = join(directory, 'opendirector');
  const launcher = join(directory, 'launcher');
  try {
    await writeFile(destination, 'another installation');
    await assert.rejects(registerCommand({ destination, launcher }), /command_collision/);
    assert.equal(await readFile(destination, 'utf8'), 'another installation');
    await rm(destination);
    assert.equal(await registerCommand({ destination, launcher }), 'installed');
    if (process.platform !== 'win32') assert.equal(await readlink(destination), launcher);
    assert.equal(await registerCommand({ destination, launcher }), 'already_installed');
  } finally { await rm(directory, { recursive: true, force: true }); }
});

test('Proxy never follows redirects from the local Host', async () => {
  const response = await proxyRequest(new Request('opendirector://app/api/test'),
    { url: 'http://127.0.0.1:18000' },
    async () => new Response(null, { status: 302, headers: { location: 'https://other.test' } }));
  assert.equal(response.status, 502);
});

test('Concurrent command installs preserve the winning launcher', async () => {
  const directory = await mkdtemp(join(tmpdir(), 'od-command-race-'));
  const destination = join(directory, 'opendirector');
  const launchers = ['first', 'second'].map(name => join(directory, name));
  try {
    const results = await Promise.allSettled(launchers.map(launcher =>
      registerCommand({ destination, launcher })));
    const winner = results.findIndex(result => result.status === 'fulfilled');
    assert.notEqual(winner, -1);
    assert.deepEqual(results[winner], { status: 'fulfilled', value: 'installed' });
    assert.match(results[1 - winner].reason?.message ?? '', /^command_collision$/);
    if (process.platform === 'win32') {
      assert.equal(await readFile(destination, 'utf8'), `@"${launchers[winner]}" %*\r\n`);
    } else {
      assert.equal(await readlink(destination), launchers[winner]);
    }
  } finally { await rm(directory, { recursive: true, force: true }); }
});

test('Proxy can forward the first upload chunk before the producer finishes', async () => {
  let producer;
  const body = new ReadableStream({ start(controller) { producer = controller; } });
  const cancellation = new AbortController();
  const request = new Request('opendirector://app/api/creation/projects/project/uploads/handle', {
    method: 'PUT', body, duplex: 'half', signal: cancellation.signal,
    headers: { 'x-asset-name': 'video.mp4' },
  });
  producer.enqueue(Uint8Array.of(1, 2, 3));

  let firstChunk;
  const forwarded = proxyRequest(request, { url: 'http://127.0.0.1:18000' },
    async (_url, options) => {
      assert.equal(options.method, 'PUT');
      assert.equal(options.duplex, 'half');
      assert.equal(options.headers.get('x-asset-name'), 'video.mp4');
      const reader = options.body.getReader();
      firstChunk = await reader.read();
      assert.equal(options.signal.aborted, false);
      await new Promise(resolve => options.signal.addEventListener('abort', resolve, { once: true }));
      await reader.cancel();
      return new Response(null, { status: 204 });
    });

  try {
    // Allow both the proxy and stream reader to advance without closing the source.
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(firstChunk, { value: Uint8Array.of(1, 2, 3), done: false });
  } finally {
    producer.close();
    cancellation.abort();
    await forwarded;
  }
});

test('session release survives renderer teardown without disabling other request cancellation', async () => {
  for (const method of ['DELETE', 'PUT']) {
    const request = new Request('opendirector://app/api/creation/sessions/id', { method });
    await proxyRequest(request, { url: 'http://127.0.0.1:18000' }, async (_, options) => {
      assert.equal(options.signal, method === 'DELETE' ? undefined : request.signal);
      return new Response('{}');
    });
  }
});

test('Desktop video playback signs one revision and preserves its Range response', async () => {
  const project = '11111111-1111-4111-8111-111111111111';
  const asset = '22222222-2222-4222-8222-222222222222';
  const playback = videoPlayback();
  const url = playback.issue(project, asset, 3);
  const host = { url: 'http://127.0.0.1:18000' };
  assert.ok(url);
  assert.equal(playback.issue(project, '../outside', 3), undefined);
  assert.equal(playback.issue(project, asset, Number.MAX_SAFE_INTEGER + 1), undefined);
  let calls = 0;
  const forward = async (target, options) => {
    calls += 1;
    assert.equal(target, host.url + '/api/creation/projects/' + project + '/assets/' + asset + '/content?revision=3');
    assert.equal(options.headers.get('x-opendirector-request'), '1');
    assert.equal(options.headers.get('accept-encoding'), 'identity');
    assert.equal(options.headers.get('range'), 'bytes=5-7');
    for (const name of ['origin', 'cookie', 'authorization']) assert.equal(options.headers.has(name), false);
    return new Response('abc', {status: 206, headers: {
      'Content-Type': 'video/mp4', 'Content-Length': '3', 'Content-Range': 'bytes 5-7/15',
      'Accept-Ranges': 'bytes', 'ETag': '"source-fingerprint"',
    }});
  };
  for (const request of [
    new Request(url.replace('/3/', '/4/')),
    new Request(url.replace(asset, project)),
    new Request(url + '?revision=4'),
    new Request(url, {method: 'POST'}),
    new Request(url, {headers: {origin: 'https://foreign.example'}}),
  ]) assert.equal((await proxyRequest(request, host, forward, playback)).status, 403);
  assert.equal((await proxyRequest(new Request(url), host, forward, videoPlayback())).status, 403);
  assert.equal(calls, 0);

  const response = await proxyRequest(new Request(url, {headers: {
    range: 'bytes=5-7', cookie: 'private', authorization: 'private', origin: 'opendirector://app',
  }}), host, forward, playback);
  assert.equal(response.status, 206);
  assert.equal(response.headers.get('content-length'), '3');
  assert.equal(response.headers.get('content-range'), 'bytes 5-7/15');
  assert.equal(response.headers.get('etag'), '"source-fingerprint"');
  assert.equal(await response.text(), 'abc');
  assert.equal(calls, 1);

  const read = async response => proxyRequest(new Request(url), host, async () => response, playback);
  let text = await read(new Response('<h1>not video</h1>', {headers: {
    'Content-Type': 'text/html', 'Content-Length': '18',
  }}));
  assert.equal(text.status, 502);
  assert.equal(await text.text(), '');
  text = await read(new Response('original unavailable', {status: 409}));
  assert.equal(text.status, 409);
  assert.equal(await text.text(), '');
  text = await read(new Response(null, {status: 416, headers: {'Content-Range': 'bytes */15'}}));
  assert.equal(text.status, 416);
  assert.equal(text.headers.get('content-range'), 'bytes */15');
});
