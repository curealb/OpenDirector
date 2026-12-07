import { useEffect, useMemo, useState } from "react";
import { headers } from "../../backend/api.ts";
import { parseAssetSource } from "../../backend/assetSource.ts";
import { resolveMediaSource } from "../../backend/creationClient.ts";
import type { MotionWebDoc, MotionWebMediaBinding } from "./motionWebDoc.ts";

export const PENDING_ASSET_DATA_URI =
  "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7";

const LOCAL_MOTION_API_ASSET_RE =
  /(?:opendirector-asset:\/\/[0-9a-f-]{8,64}\/[0-9a-f-]{8,64}|\/api\/(?:creation\/projects\/[0-9a-f-]{8,64}\/assets\/[0-9a-f-]{8,64}\/content|library\/items\/[0-9a-f-]{8,64}\/content))(?=$|["'`)\s\\?&#])/gi;

const MAX_CACHED_BLOBS = 160;
const resolvedBlobCache = new Map<string, string>();
const inflightFetches = new Map<string, Promise<string | null>>();

export function extractMotionApiAssetUrls(
  web: Pick<MotionWebDoc, "html" | "css" | "script"> | null | undefined,
  mediaBindings?: readonly MotionWebMediaBinding[],
): string[] {
  const seen = new Set<string>();
  const scan = (text: string | undefined) => {
    if (!text || (!text.includes("/api/") && !text.includes("opendirector-asset://"))) return;
    LOCAL_MOTION_API_ASSET_RE.lastIndex = 0;
    let match: RegExpExecArray | null;
    while ((match = LOCAL_MOTION_API_ASSET_RE.exec(text)) !== null) {
      seen.add(match[0]);
    }
  };
  if (web) {
    scan(web.html);
    scan(web.css);
    scan(web.script);
  }
  if (mediaBindings) {
    for (const item of mediaBindings) {
      scan(item.src);
    }
  }
  return Array.from(seen);
}

function replaceApiUrlsInText(
  text: string,
  resolvedMap: Readonly<Record<string, string>>,
  fallbackUrl?: string,
): string {
  if (!text || (!text.includes("/api/") && !text.includes("opendirector-asset://"))) return text;
  LOCAL_MOTION_API_ASSET_RE.lastIndex = 0;
  return text.replace(LOCAL_MOTION_API_ASSET_RE, (url) => {
    if (url in resolvedMap) return resolvedMap[url];
    return fallbackUrl !== undefined ? fallbackUrl : url;
  });
}

export function rewriteMotionWebApiUrls(
  web: MotionWebDoc,
  resolvedMap: Readonly<Record<string, string>>,
  pendingPlaceholder: string = PENDING_ASSET_DATA_URI,
): MotionWebDoc {
  const nextHtml = replaceApiUrlsInText(web.html, resolvedMap, pendingPlaceholder);
  const nextCss = replaceApiUrlsInText(web.css, resolvedMap, pendingPlaceholder);
  const nextScript = replaceApiUrlsInText(web.script ?? "", resolvedMap, pendingPlaceholder);
  if (nextHtml === web.html && nextCss === web.css && nextScript === (web.script ?? "")) {
    return web;
  }
  return {
    ...web,
    html: nextHtml,
    css: nextCss,
    ...(web.script !== undefined ? { script: nextScript } : {}),
  };
}

export function rewriteMotionBindingsApiUrls(
  mediaBindings: readonly MotionWebMediaBinding[],
  resolvedMap: Readonly<Record<string, string>>,
): MotionWebMediaBinding[] {
  let changed = false;
  const next = mediaBindings.map((item) => {
    const replaced = replaceApiUrlsInText(item.src, resolvedMap);
    if (replaced === item.src) return item;
    changed = true;
    return { ...item, src: replaced };
  });
  return changed ? next : (mediaBindings as MotionWebMediaBinding[]);
}

async function fetchAuthenticatedAssetBlobUrl(apiUrl: string): Promise<string | null> {
  const existing = resolvedBlobCache.get(apiUrl);
  if (existing) return existing;
  const inflight = inflightFetches.get(apiUrl);
  if (inflight) return inflight;

  const task = (async () => {
    try {
      if (parseAssetSource(apiUrl)) {
        const blobUrl = await resolveMediaSource(apiUrl);
        if (blobUrl) resolvedBlobCache.set(apiUrl, blobUrl);
        return blobUrl || null;
      }
      const resp = await fetch(apiUrl, { headers });
      if (!resp.ok) return null;
      const blob = await resp.blob();
      const blobUrl = URL.createObjectURL(blob);
      if (resolvedBlobCache.size >= MAX_CACHED_BLOBS) {
        const oldestKey = resolvedBlobCache.keys().next().value;
        if (oldestKey) {
          const oldestUrl = resolvedBlobCache.get(oldestKey);
          resolvedBlobCache.delete(oldestKey);
          if (oldestUrl && !parseAssetSource(oldestKey)) {
            try {
              URL.revokeObjectURL(oldestUrl);
            } catch {
            }
          }
        }
      }
      resolvedBlobCache.set(apiUrl, blobUrl);
      return blobUrl;
    } catch {
      return null;
    } finally {
      inflightFetches.delete(apiUrl);
    }
  })();

  inflightFetches.set(apiUrl, task);
  return task;
}

export function useResolvedMotionApiAssets(
  web: MotionWebDoc | null | undefined,
  mediaBindings?: readonly MotionWebMediaBinding[],
): {
  resolvedWeb: MotionWebDoc | null | undefined;
  resolvedBindings: readonly MotionWebMediaBinding[];
} {
  const urls = useMemo(
    () => extractMotionApiAssetUrls(web, mediaBindings),
    [web?.html, web?.css, web?.script, mediaBindings],
  );
  const urlKey = urls.join("|");

  const [resolvedMap, setResolvedMap] = useState<Record<string, string>>(() => {
    const initial: Record<string, string> = {};
    for (const u of urls) {
      const cached = resolvedBlobCache.get(u);
      if (cached) initial[u] = cached;
    }
    return initial;
  });

  useEffect(() => {
    if (urls.length === 0) return;
    let cancelled = false;

    const immediate: Record<string, string> = {};
    const missing: string[] = [];
    for (const u of urls) {
      const cached = resolvedBlobCache.get(u);
      if (cached) immediate[u] = cached;
      else missing.push(u);
    }
    if (Object.keys(immediate).length > 0) {
      setResolvedMap((prev) => {
        let dirty = false;
        for (const [k, v] of Object.entries(immediate)) {
          if (prev[k] !== v) {
            dirty = true;
            break;
          }
        }
        return dirty ? { ...prev, ...immediate } : prev;
      });
    }
    if (missing.length === 0) return;

    void Promise.all(
      missing.map(async (u) => [u, await fetchAuthenticatedAssetBlobUrl(u)] as const),
    ).then((pairs) => {
      if (cancelled) return;
      const updates: Record<string, string> = {};
      for (const [u, blobUrl] of pairs) {
        if (blobUrl) updates[u] = blobUrl;
      }
      if (Object.keys(updates).length > 0) {
        setResolvedMap((prev) => ({ ...prev, ...updates }));
      }
    });

    return () => {
      cancelled = true;
    };
  }, [urlKey]);

  const resolvedWeb = useMemo(() => {
    if (!web || urls.length === 0) return web;
    return rewriteMotionWebApiUrls(web, resolvedMap);
  }, [web, urlKey, resolvedMap]);

  const resolvedBindings = useMemo(() => {
    if (!mediaBindings || mediaBindings.length === 0 || urls.length === 0) {
      return mediaBindings ?? [];
    }
    return rewriteMotionBindingsApiUrls(mediaBindings, resolvedMap);
  }, [mediaBindings, urlKey, resolvedMap]);

  return { resolvedWeb, resolvedBindings };
}
