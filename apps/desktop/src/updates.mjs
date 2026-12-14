import { createHash, randomUUID } from 'node:crypto';
import { constants } from 'node:fs';
import { lstat, open, rename, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { z } from 'zod';
import { compareVersions, releasesUrl, stableTag } from './releases.mjs';
import { fetchReleases, selectRelease } from './update-feed.mjs';

const hour = 3_600_000;
const preferences = z.object({
  automatic: z.boolean(),
  skipped: z.string().max(64).refine(v => stableTag.test('v' + v)).nullable(),
});
const timestamp = z.int().nonnegative().max(8.64e15);
const failureCode = z.enum(['timeout', 'limited', 'server', 'invalid', 'network']);
const history = z.object({
  lastSuccess: timestamp.nullable(),
  cache: z.unknown(),
  digest: z.string(),
  failure: z.object({
    code: failureCode, at: timestamp, retryAt: timestamp.nullable(), count: z.int().positive(),
  }).nullable(),
});

function checksum(data) {
  return createHash('sha256').update(JSON.stringify(data)).digest('hex');
}

async function read(path, schema) {
  let handle;
  try {
    handle = await open(path, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
  } catch (error) {
    if (error.code === 'ENOENT') return;
    throw error;
  }
  try {
    const file = await handle.stat();
    if (!file.isFile() || file.size > 16 * 1024 * 1024) throw new Error('Invalid update file');
    if (!constants.O_NOFOLLOW) {
      const entry = await lstat(path);
      if (!entry.isFile() || entry.dev !== file.dev || entry.ino !== file.ino) throw new Error('Invalid update path');
    }
    const data = Buffer.alloc(file.size);
    let offset = 0;
    while (offset < data.length) {
      const { bytesRead } = await handle.read(data, offset, data.length - offset);
      if (!bytesRead) throw new Error('Incomplete update file');
      offset += bytesRead;
    }
    return schema.parse(JSON.parse(data.toString('utf8')));
  } finally {
    await handle.close();
  }
}

async function save(path, data) {
  const temporary = path + '.' + randomUUID();
  await writeFile(temporary, JSON.stringify(data), { mode: 0o600, flag: 'wx' });
  await rename(temporary, path);
}

export function createUpdates({
  directory, current, packaged, notify, log, platform = process.platform, arch = process.arch,
}) {
  const settingsPath = join(directory, 'update-preferences.json');
  const cachePath = join(directory, 'update-cache.json');
  const system = { darwin: 'macOS', win32: 'Windows' }[platform] ?? platform;
  let prefs = { automatic: packaged, skipped: null };
  let checks = { lastSuccess: null, cache: null, failure: null };
  let offer = { status: 'idle', latest: null, compatible: null, notes: '' };
  let preferenceError = false;
  let cacheError = false;
  let saving = Promise.resolve();
  let sessionPages;
  let running;
  let timer;
  let started = false;

  async function load() {
    try {
      prefs = await read(settingsPath, preferences) ?? prefs;
      if (prefs.skipped && compareVersions(prefs.skipped, current) <= 0) prefs.skipped = null;
    } catch {
      prefs.automatic = false;
      preferenceError = true;
      log('Update preferences unreadable');
    }
    try {
      const saved = await read(cachePath, history);
      if (!saved) return;
      const { digest, ...data } = saved;
      if (digest !== checksum(data)) throw new Error('Invalid update cache');
      if (data.lastSuccess != null) offer = selectRelease(data.cache, current, platform, arch);
      checks = data;
    } catch {
      log('Ignoring invalid update cache');
    }
  }
  const ready = load();

  function state() {
    const { status, latest, compatible, notes } = offer;
    const { lastSuccess, failure } = checks;
    return {
      current, platform: system + ' ' + arch, latest, compatible, notes, status,
      checking: !!running, lastSuccess, canAutomate: packaged, automatic: packaged && prefs.automatic,
      badge: status === 'available' && compatible !== prefs.skipped, skipped: prefs.skipped,
      error: preferenceError || cacheError ? 'storage' : failure?.code ?? null,
      retryAt: failure?.retryAt ?? null,
    };
  }

  async function change(patch) {
    prefs = { ...prefs, ...patch };
    const next = prefs;
    saving = saving.then(async () => {
      try {
        await save(settingsPath, next);
        preferenceError = false;
      } catch {
        preferenceError = true;
        log('Could not save update preferences');
      }
    });
    await saving;
    notify(state());
    return state();
  }

  async function refresh() {
    try {
      const pages = await fetchReleases(sessionPages);
      offer = selectRelease(pages, current, platform, arch);
      sessionPages = pages;
      const cache = pages.map(page => ({ ...page, etag: null }));
      checks = { lastSuccess: Date.now(), cache, failure: null };
    } catch (error) {
      const code = failureCode.safeParse(error.code).data ?? 'invalid';
      const at = Date.now();
      const retryAt = error.retryAt ?? null;
      checks.failure = { code, at, retryAt, count: (checks.failure?.count ?? 0) + 1 };
      log('Update check failed: ' + code);
    }
    try {
      await save(cachePath, { ...checks, digest: checksum(checks) });
      cacheError = false;
    } catch {
      cacheError = true;
      log('Could not save update cache');
    }
  }

  async function check(automatic = false) {
    await ready;
    if (running) return running;
    const now = Date.now();
    const { failure, lastSuccess } = checks;
    if (failure && now < failure.at) {
      if (failure.retryAt) failure.retryAt -= failure.at - now;
      failure.at = now;
    }
    if (now < failure?.retryAt) return state();
    if (automatic) {
      if (!started || !packaged || !prefs.automatic) return state();
      if (lastSuccess != null && now >= lastSuccess && now - lastSuccess < 24 * hour) return state();
      if (failure && now - failure.at < hour * 2 ** Math.min(4, failure.count - 1)) return state();
    }
    running = refresh().then(() => {
      running = null;
      const result = state();
      notify(result);
      return result;
    });
    notify(state());
    return running;
  }

  function tick() {
    started = true;
    timer = setTimeout(tick, hour);
    void check(true);
  }

  return {
    start() {
      if (packaged && !timer) timer = setTimeout(tick, 60_000);
      return ready;
    },
    stop() {
      clearTimeout(timer);
      timer = undefined;
      started = false;
    },
    resume: () => check(true),
    snapshot: async () => { await ready; return state(); },
    check: () => check(),
    async setAutomatic(value) {
      await ready;
      if (!packaged || typeof value !== 'boolean') return state();
      return change({ automatic: value });
    },
    async skip(version) {
      await ready;
      if (offer.status !== 'available' || version !== offer.compatible) return state();
      return change({ skipped: version });
    },
    target(kind, version) {
      if (kind === 'releases') return releasesUrl;
      if (kind === 'release' && version === offer.latest) return offer.release ?? null;
      if (kind === 'download' && offer.status === 'available' && version === offer.compatible) return offer.download;
      return null;
    },
  };
}
