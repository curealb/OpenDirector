import { spawn } from 'node:child_process';
import { createHmac, randomBytes, timingSafeEqual } from 'node:crypto';
import { createInterface } from 'node:readline';
import { z } from 'zod';

export const eventSchema = z.discriminatedUnion('type', [
  z.object({ type: z.literal('starting'), version: z.literal(1) }),
  z.object({ type: z.literal('ready'), version: z.literal(1), url: z.url().refine(value => {
    const url = new URL(value);
    return url.protocol === 'http:' && url.hostname === '127.0.0.1' && url.port !== '' &&
      url.pathname === '/' && !url.username && !url.password && !url.search && !url.hash;
  }), runtime: z.record(z.string(), z.string()), workspace: z.string().min(1) }),
  z.object({ type: z.literal('fatal'), version: z.literal(1), message: z.string() }),
  z.object({ type: z.literal('inspection'), requestId: z.number().int().positive(),
    agents: z.number().int().nonnegative(), generations: z.number().int().nonnegative(), tools: z.number().int().nonnegative() }),
  z.object({ type: z.literal('updates'), requestId: z.number().int().positive(),
    action: z.enum(['snapshot', 'check', 'automatic', 'skip']), value: z.union([z.boolean(), z.string().max(64), z.null()]) }),
  z.object({ type: z.literal('shutdown-complete') }),
]);

export class Host {
  url;
  #migrationToken = randomBytes(32).toString('hex');
  pending = new Map();
  nextId = 0;
  stopping = false;
  shutdownComplete = false;

  constructor({ python, env, directory, log, onExit, port, updates }) {
    this.child = spawn(python, ['-I', '-B', '-X', 'utf8', '-m', 'opendirector_api.desktop'], {
      cwd: directory, env, stdio: ['pipe', 'pipe', 'pipe'], windowsHide: true,
    });
    this.child.stderr.pipe(log, { end: false });
    this.closed = new Promise(resolve => this.child.once('close', resolve));
    this.ready = new Promise((resolve, reject) => {
      const deadline = setTimeout(() => reject(new Error('Host startup timed out')), 60_000);
      const input = createInterface({ input: this.child.stdout });
      input.on('line', line => {
        try {
          if (line.length > 65536) throw new Error('Host message exceeds the control limit');
          const event = eventSchema.parse(JSON.parse(line));
          if (event.type === 'ready') {
            this.url = event.url;
            clearTimeout(deadline);
            resolve(event);
          } else if (event.type === 'fatal') {
            clearTimeout(deadline);
            reject(new Error(event.message));
          } else if (event.type === 'shutdown-complete') {
            this.shutdownComplete = true;
          } else if (event.type === 'updates') {
            this.#replyUpdates(updates, event).catch(() => log.write('Update request failed\n'));
          } else if (event.type === 'inspection') {
            this.pending.get(event.requestId)?.(event);
            this.pending.delete(event.requestId);
          }
        } catch (error) {
          clearTimeout(deadline);
          reject(error);
          this.child.kill();
        }
      });
      this.child.once('error', error => { clearTimeout(deadline); reject(error); });
      this.child.once('close', code => {
        clearTimeout(deadline);
        reject(new Error(`Host exited (${code})`));
        for (const resolve of this.pending.values()) resolve(null);
        this.pending.clear();
        if (this.url && !this.stopping) onExit(code);
      });
    });
    this.child.stdin.on('error', () => {}); // Exit is reported by the child close event.
    const init = { type: 'initialize', version: 1, port, migrationToken: this.#migrationToken };
    this.child.stdin.write(JSON.stringify(init) + '\n');
  }

  async #replyUpdates(updates, { action, value, requestId }) {
    const snapshot = await (action === 'automatic' ? updates.setAutomatic(value) : updates[action](value));
    if (this.stopping || !this.child.stdin.writable) return;
    const { latest, compatible } = snapshot;
    const reply = {
      ...snapshot, notes: snapshot.notes.slice(0, 8192).toWellFormed(), installation: 'desktop', upgradeMethod: 'download',
      releaseUrl: latest ? updates.target('release', latest) : updates.target('releases'),
      downloadUrl: updates.target('download', compatible),
    };
    this.child.stdin.write(JSON.stringify({ type: 'update-result', requestId, snapshot: reply }) + '\n');
  }

  async migration(endpoint = '', payload) {
    const response = await fetch(this.url + '/api/desktop/legacy-migration' + endpoint, {
      method: payload ? 'POST' : 'GET',
      headers: { 'X-OpenDirector-Request': '1', 'X-OpenDirector-Migration': this.#migrationToken,
        'Content-Type': 'application/json' },
      ...(payload ? { body: JSON.stringify(payload) } : {}),
      redirect: 'error', signal: AbortSignal.timeout(30_000),
    });
    if (!response.ok) throw new Error('Desktop Host rejected a migration request');
    return response.json();
  }

  registerSession(sessionId) {
    this.child.stdin.write(JSON.stringify({ type: 'session', sessionId }) + '\n');
  }

  async inspect() {
    if (!this.url || this.child.exitCode !== null) return null;
    const requestId = ++this.nextId;
    return new Promise(resolve => {
      const timeout = setTimeout(() => { this.pending.delete(requestId); resolve(null); }, 2000);
      this.pending.set(requestId, event => { clearTimeout(timeout); resolve(event); });
      this.child.stdin.write(JSON.stringify({ type: 'inspect', requestId }) + '\n');
    });
  }

  async stop() {
    this.stopping = true;
    if (this.child.exitCode !== null) return;
    this.child.stdin.end(JSON.stringify({ type: 'shutdown', requestId: ++this.nextId }) + '\n');
    const timeout = setTimeout(() => this.child.kill('SIGKILL'), 20_000);
    try {
      const code = await this.closed;
      return code === 0 && this.shutdownComplete;
    } finally { clearTimeout(timeout); }
  }
}

export function ownedURL(value) {
  const url = URL.parse(value);
  return url?.protocol === 'opendirector:' && url.hostname === 'app' && !url.port && !url.username && !url.password;
}

const PLAYBACK_PREFIX = '/_video/';
const uuid = z.uuid();
const playableTypes = new Set(['video/mp4', 'video/webm']);

export function videoPlayback() {
  const key = randomBytes(32);
  const sign = path => createHmac('sha256', key).update(path).digest();
  return {
    issue(project, asset, revision) {
      if (!uuid.safeParse(project).success || !uuid.safeParse(asset).success ||
          !Number.isSafeInteger(revision) || revision < 1) return;
      const path = `${PLAYBACK_PREFIX}${project}/${asset}/${revision}`;
      return `opendirector://app${path}/${sign(path).toString('hex')}`;
    },
    resolve(url) {
      if (url.search || url.hash) return;
      const [project, asset, revision, token, extra] = url.pathname.slice(PLAYBACK_PREFIX.length).split('/');
      if (extra !== undefined || !/^[0-9a-f]{64}$/.test(token ?? '')) return;
      if (!timingSafeEqual(sign(url.pathname.slice(0, -65)), Buffer.from(token, 'hex'))) return;
      return `/api/creation/projects/${project}/assets/${asset}/content?revision=${revision}`;
    },
  };
}

export async function proxyRequest(request, host, fetcher, playback) {
  if (!ownedURL(request.url) || !host.url) return new Response(null, { status: 403 });
  const incoming = new URL(request.url);
  const video = incoming.pathname.startsWith(PLAYBACK_PREFIX);
  let path = incoming.pathname + incoming.search;
  if (video) {
    const origin = request.headers.get('origin');
    if (request.method !== 'GET' || (origin && origin !== 'opendirector://app')) return new Response(null, { status: 403 });
    path = playback?.resolve(incoming);
    if (!path) return new Response(null, { status: 403 });
  }
  const target = new URL(path, host.url);
  if (target.origin !== new URL(host.url).origin) return new Response(null, { status: 403 });
  const headers = new Headers(request.headers);
  for (const name of ['host', 'origin', 'cookie', 'authorization', 'connection', 'content-length']) headers.delete(name);
  if (video) {
    headers.set('X-OpenDirector-Request', '1');
    headers.set('Accept-Encoding', 'identity');
  }
  const upload = request.method === 'PUT' && /^\/api\/creation\/projects\/[^/]+\/uploads\/[^/]+$/.test(incoming.pathname);
  const sessionRelease = request.method === 'DELETE' && /^\/api\/creation\/sessions\/[^/]+$/.test(incoming.pathname);
  const options = {
    method: request.method, headers, redirect: 'manual', credentials: 'omit', cache: 'no-store',
    ...(sessionRelease ? {} : { signal: request.signal }),
  };
  if (request.body) {
    if (upload) {
      options.body = request.body;
      options.duplex = 'half';
    } else {
      options.body = await request.arrayBuffer();
    }
  }
  const response = await fetcher(target.href, options);
  if (response.status >= 300 && response.status < 400 && response.status !== 304) return new Response(null, { status: 502 });
  const outgoing = new Headers(response.headers);
  for (const name of ['connection', 'transfer-encoding', 'keep-alive', 'set-cookie', 'content-encoding', 'content-length']) outgoing.delete(name);
  if (video) {
    const encoded = response.headers.get('content-encoding');
    const length = response.headers.get('content-length');
    const media = playableTypes.has(response.headers.get('content-type'));
    const full = response.status === 200;
    const partial = response.status === 206 && response.headers.has('content-range');
    if ((!full && !partial) || !media || (encoded && encoded !== 'identity') || !/^\d+$/.test(length ?? '')) {
      void response.body?.cancel().catch(() => {});
      const range = outgoing.get('content-range');
      return new Response(null, {
        status: response.ok ? 502 : response.status,
        headers: response.status === 416 && range ? { 'Content-Range': range } : undefined,
      });
    }
    outgoing.set('Content-Length', length);
    outgoing.set('Cross-Origin-Resource-Policy', 'same-origin');
    outgoing.set('X-Content-Type-Options', 'nosniff');
  }
  outgoing.set('Cache-Control', 'no-store');
  outgoing.set('Content-Security-Policy', "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; media-src 'self' blob: data:; font-src 'self' data:; connect-src 'self'; worker-src 'self' blob:; object-src 'none'; base-uri 'none'; frame-src 'none'");
  return new Response(response.body, { status: response.status, statusText: response.statusText, headers: outgoing });
}
