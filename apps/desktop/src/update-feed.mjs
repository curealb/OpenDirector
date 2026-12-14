import { z } from 'zod';
import { compareVersions, installer, officialRepository, releasesUrl, stableReleases, stableTag } from './releases.mjs';

const entries = z.array(z.object({
  tag_name: z.string(),
  draft: z.boolean(),
  prerelease: z.boolean(),
  body: z.string().nullish(),
  html_url: z.string(),
  assets: z.array(z.object({
    name: z.string(), state: z.string(), size: z.number(), browser_download_url: z.string(),
  })),
})).max(100);

const validator = z.string().max(128).regex(/^(?:W\/)?"[\w.:-]+"$/);
const pages = z.array(z.object({
  etag: validator.nullable(),
  next: z.boolean(),
  entries,
})).nonempty().refine(list => list.every((page, i) => page.next === (i < list.length - 1)));

function failure(code, retryAt) {
  return Object.assign(new Error(code), { code, retryAt });
}

export function selectRelease(cache, current, platform, arch) {
  const parsed = pages.safeParse(cache);
  if (!parsed.success || !stableTag.test(`v${current}`)) throw failure('invalid');
  const releases = stableReleases(parsed.data.flatMap(page => page.entries));
  const first = releases[0];
  if (!first || releases.some(release => release.tag_name.length > 65 ||
      release.html_url !== `${releasesUrl}/tag/${release.tag_name}`)) {
    throw failure('invalid');
  }

  const system = { 'darwin-arm64': 'mac', 'win32-x64': 'windows' }[`${platform}-${arch}`];
  const latest = first.tag_name.slice(1);
  const result = {
    latest, compatible: null, notes: '', download: null, release: first.html_url,
    status: compareVersions(latest, current) > 0 ? 'pending' : 'current',
  };
  if (!system) return result;
  for (const release of releases) {
    const asset = installer(release, system);
    if (!asset) continue;
    if (asset.browser_download_url !== `${releasesUrl}/download/${release.tag_name}/${asset.name}`) continue;
    result.compatible = release.tag_name.slice(1);
    if (compareVersions(result.compatible, current) > 0) {
      result.status = 'available';
      result.download = asset.browser_download_url;
      result.notes = release.body ?? '';
    }
    break;
  }
  return result;
}

function httpFailure({ status, headers }) {
  const after = headers.get('retry-after');
  const retry = /^\d+$/.test(after) ? Date.now() + Number(after) * 1000 : Date.parse(after);
  const exhausted = headers.get('x-ratelimit-remaining') === '0';
  const reset = exhausted ? Number(headers.get('x-ratelimit-reset')) * 1000 : 0;
  const limited = status === 403 || status === 429;
  const retryAt = Math.max(0, ...[retry, reset].filter(time => Number.isSafeInteger(time) && time <= 8.64e15));
  return failure(limited ? 'limited' : 'server', retryAt || (limited ? Date.now() + 60_000 : undefined));
}

export async function fetchReleases(cache, { fetchImpl = fetch, timeout = 10_000 } = {}) {
  const signal = AbortSignal.timeout(timeout);
  const previous = pages.safeParse(cache).data;
  const result = [];
  let remainingBytes = 16 * 1024 * 1024;
  do {
    const page = result.length + 1;
    const url = `https://api.github.com/repos/${officialRepository}/releases?per_page=100&page=${page}`;
    const saved = previous?.[page - 1];
    async function request(etag) {
      const headers = { Accept: 'application/vnd.github+json', 'User-Agent': 'OpenDirector' };
      if (etag) headers['If-None-Match'] = etag;
      try {
        return await fetchImpl(url, { headers, signal, redirect: 'error', credentials: 'omit' });
      } catch {
        throw failure(signal.aborted ? 'timeout' : 'network');
      }
    }
    let response = await request(saved?.etag);
    if (response.status === 304 && saved?.etag) {
      const next = response.headers.get('link')?.includes('rel="next"') ?? saved.next;
      result.push({ ...saved, next });
      continue;
    }
    if (response.status === 304) response = await request();
    if (response.status !== 200) {
      void response.body?.cancel().catch(() => {});
      throw httpFailure(response);
    }
    if (!response.body) throw failure('invalid');
    try {
      const chunks = [];
      for await (const chunk of response.body) {
        remainingBytes -= chunk.byteLength;
        if (remainingBytes < 0) throw failure('invalid');
        chunks.push(chunk);
      }
      result.push({
        etag: validator.safeParse(response.headers.get('etag')).data ?? null,
        next: response.headers.get('link')?.includes('rel="next"') ?? false,
        entries: entries.parse(JSON.parse(Buffer.concat(chunks).toString('utf8'))),
      });
    } catch (error) {
      if (signal.aborted) throw failure('timeout');
      throw failure(error instanceof TypeError ? 'network' : 'invalid');
    }
  } while (result.at(-1).next);
  return result;
}
