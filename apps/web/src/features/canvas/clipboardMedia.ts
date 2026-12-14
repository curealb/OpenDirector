import { parseAssetSource } from "../../backend/assetSource.ts";
import { fetchMediaSource } from "../../backend/creationClient.ts";
import { MEDIA_FIELDS } from "../library/canvasArchive.ts";
import type { CanvasResource } from "../providers/model.ts";
import type { CanvasFragment } from "./operations.ts";
import { tNow } from "../../i18n/messages.ts";

const KINDS = new Set<CanvasResource["kind"]>([
  "image",
  "video",
  "audio",
  "text",
  "file",
]);

export interface ClipboardMedia {
  projectId: string;
  blobs: Map<string, Promise<Blob>>;
  sources: Map<string, MediaSource>;
  /** Registered copies per target project, so repeated pastes and retries reuse them. */
  registered: Map<string, Promise<RegisteredMedia>>;
}

export interface RegisteredMedia {
  assetId: string;
  src: string;
}

/** A saved asset in the source project, with the content the copy captured. */
export interface MediaSource {
  projectId: string;
  assetId: string;
  fingerprint: string;
}

export type RegisterMedia = (
  blob: Blob,
  title: string,
  kind: CanvasResource["kind"],
  source?: MediaSource,
) => Promise<RegisteredMedia>;

const API_PROJECT_ASSET_RE =
  /^\/api\/creation\/projects\/([0-9a-f-]{8,64})\/assets\/([0-9a-f-]{8,64})\/(?:content|browser-image)$/i;

const isTemporary = (value: unknown): value is string =>
  typeof value === "string" &&
  (/^(blob|data):/i.test(value) ||
    Boolean(parseAssetSource(value)) ||
    API_PROJECT_ASSET_RE.test(value));

/** The saved asset a media field shows: a node's own source or a nested resource's. */
function savedAssetId(
  node: CanvasFragment["nodes"][number],
  record: Record<string, unknown>,
  key: string,
) {
  if (key !== "src") return undefined;
  const asset = record.asset;
  const id =
    record === node.data
      ? node.data.backendAssetId
      : (record.assetId ??
        (asset && typeof asset === "object"
          ? (asset as Record<string, unknown>).assetId
          : undefined));
  return typeof id === "string" ? id : undefined;
}

function visitMedia(
  value: unknown,
  found: (record: Record<string, unknown>, key: string, src: string) => void,
): void {
  if (!value || typeof value !== "object") return;
  const record = value as Record<string, unknown>;
  for (const [key, entry] of Object.entries(record)) {
    if (MEDIA_FIELDS.has(key) && isTemporary(entry)) found(record, key, entry);
    else if (typeof entry === "object") visitMedia(entry, found);
  }
}

async function readBlob(src: string): Promise<Blob> {
  const response = await fetchMediaSource(src);
  if (!response.ok) throw new Error(tNow("errors.files.clipboardRead"));
  return response.blob();
}

export function captureClipboardMedia(
  projectId: string,
  fragment: CanvasFragment,
  {
    read = readBlob,
    resolve = () => undefined,
  }: {
    read?: (src: string, mimeType?: string) => Promise<Blob>;
    /** The saved asset behind a field, from its recorded ID or its preview URL. */
    resolve?: (
      src: string,
      assetId: string | undefined,
    ) => (Omit<MediaSource, "projectId"> & { cacheBytes?: boolean }) | undefined;
  } = {},
): ClipboardMedia {
  const blobs = new Map<string, Promise<Blob>>();
  const sources = new Map<string, MediaSource>();
  for (const node of fragment.nodes)
    visitMedia(node, (record, key, src) => {
      if (sources.has(src)) return;
      const saved =
        key === "src"
          ? resolve(src, savedAssetId(node, record, key))
          : undefined;
      if (saved) {
        const { assetId, fingerprint, cacheBytes } = saved;
        sources.set(src, { projectId, assetId, fingerprint });
        if (cacheBytes === false) return;
      }
      if (blobs.has(src)) return;
      const pending = read(src, key === "src" && typeof record.mimeType === "string" ? record.mimeType : undefined);
      // A failed read is reported by the paste that needs it.
      pending.catch(() => {});
      blobs.set(src, pending);
    });
  return { projectId, blobs, sources, registered: new Map() };
}

/**
 * Re-homes a fragment copied from another project: each media field is
 * registered in the target project before any node appears, and source-project
 * identities are dropped. A generated image's task stays in its own project, so
 * its copy becomes a plain material image instead of claiming that provenance.
 */
export async function transferClipboardMedia(
  fragment: CanvasFragment,
  media: ClipboardMedia,
  targetProjectId: string,
  register: RegisterMedia,
  registerSaved?: (source: MediaSource) => Promise<RegisteredMedia>,
): Promise<CanvasFragment> {
  const copy = structuredClone(fragment);
  const registrations: Promise<void>[] = [];
  const rewrittenUrls = new Map<string, string>();
  const recordUrlRewrite = (fromUrl: string, toUrl: string) => {
    if (!fromUrl || fromUrl === toUrl) return;
    const targetAsset = parseAssetSource(toUrl);
    const webTarget = targetAsset
      ? `/api/creation/projects/${targetAsset.projectId}/assets/${targetAsset.assetId}/content`
      : toUrl;
    rewrittenUrls.set(fromUrl, webTarget);
    const fromAsset = parseAssetSource(fromUrl);
    if (fromAsset) {
      rewrittenUrls.set(
        `/api/creation/projects/${fromAsset.projectId}/assets/${fromAsset.assetId}/content`,
        webTarget,
      );
      rewrittenUrls.set(
        `/api/creation/projects/${fromAsset.projectId}/assets/${fromAsset.assetId}/browser-image`,
        webTarget,
      );
    }
    try {
      const parsed = new URL(fromUrl, "http://127.0.0.1");
      if (parsed.pathname.startsWith("/api/creation/projects/")) {
        rewrittenUrls.set(parsed.pathname, webTarget);
      }
    } catch {}
  };
  for (const node of copy.nodes) {
    delete node.data.backendAssetId;
    delete node.data.copiedSourceId;
    const nodeKind = KINDS.has(node.type as CanvasResource["kind"])
      ? (node.type as CanvasResource["kind"])
      : undefined;
    visitMedia(node, (record, key, src) => {
      const blob = media.blobs.get(src);
      const source = media.sources.get(src);
      const title =
        typeof record.title === "string" ? record.title : node.data.title;
      const kind =
        typeof record.kind === "string" &&
        KINDS.has(record.kind as CanvasResource["kind"])
          ? (record.kind as CanvasResource["kind"])
          : record === node.data
            ? nodeKind
            : undefined;
      const cacheKey = `${targetProjectId}\n${src}`;
      let pending = media.registered.get(cacheKey);
      if (!pending) {
        const copySaved = source && registerSaved
          ? () => registerSaved(source)
          : undefined;
        if (blob) {
          pending = blob.then(
            (bytes) => register(bytes, title, kind ?? mediaKind(bytes.type), source),
            copySaved,
          );
        } else if (copySaved) {
          pending = copySaved();
        } else {
          throw new Error(tNow("errors.files.clipboardExpired"));
        }
        pending = pending.catch((error) => {
          media.registered.delete(cacheKey);
          throw error;
        });
        media.registered.set(cacheKey, pending);
      }
      registrations.push(
        pending.then((registered) => {
          recordUrlRewrite(src, registered.src);
          record[key] = registered.src;
          if (record === node.data && key === "src")
            node.data.backendAssetId = registered.assetId;
          else if (key === "src") {
            if ("asset" in record) delete record.asset;
            if ("assetId" in record) record.assetId = registered.assetId;
          }
        }),
      );
    });
  }
  // Settle every upload before failing, so a retry finds the successful ones.
  const failed = (await Promise.allSettled(registrations)).find(
    (result) => result.status === "rejected",
  );
  if (failed) throw failed.reason;
  if (rewrittenUrls.size > 0) {
    const rewriteWebStr = (s: string) => {
      let cur = s;
      for (const [oldU, newU] of rewrittenUrls) {
        if (cur.includes(oldU)) cur = cur.split(oldU).join(newU);
      }
      return cur;
    };
    for (const node of copy.nodes) {
      const web = node.data.motion?.web;
      if (web) {
        web.html = rewriteWebStr(web.html);
        web.css = rewriteWebStr(web.css);
        if (web.script) web.script = rewriteWebStr(web.script);
      }
    }
  }
  if (media.projectId === targetProjectId) return copy;
  const materialized = new Set<string>();
  for (const node of copy.nodes)
    if (
      node.type === "image" &&
      node.data.mediaRole === "generation" &&
      node.data.src
    ) {
      node.data.mediaRole = "asset";
      node.data.prompt = "";
      delete node.data.promptContent;
      delete node.data.promptMentions;
      delete node.data.settings;
      delete node.data.taskDraft;
      materialized.add(node.id);
    }
  // A material image has no generation spec to receive references.
  copy.edges = copy.edges.filter((edge) => !materialized.has(edge.target));
  return copy;
}

function mediaKind(mimeType: string): CanvasResource["kind"] {
  if (mimeType.split(";")[0] === "text/plain") return "text";
  const family = mimeType.split("/")[0] as CanvasResource["kind"];
  return ["image", "video", "audio"].includes(family) ? family : "file";
}
