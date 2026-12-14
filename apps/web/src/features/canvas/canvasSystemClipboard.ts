import { defaultTreeAdapter, html as htmlTree, parseFragment, type DefaultTreeAdapterTypes } from "parse5";
import { downloadFilename } from "../library/assets.ts";

const MARKER = "data-opendirector-clipboard";
const HTML_WRAPPERS = new Set(["html", "body", "div", "p", "span"]);
const COPY_ID = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const IMAGE_BYTES = 32 * 1024 * 1024;
const RASTER_IMAGE = /^image\/(?:png|jpe?g|webp|gif|avif|bmp|tiff?|heic|heif)$/i;

export interface CanvasClipboardSnapshot {
  html: string;
  text: string;
  files: File[];
}

export function snapshotClipboard(data: DataTransfer): CanvasClipboardSnapshot {
  const files = Array.from(data.files);
  return {
    html: data.getData("text/html"),
    text: data.getData("text/plain"),
    files: files.length ? files : Array.from(data.items).flatMap((item) => {
      const file = item.kind === "file" ? item.getAsFile() : null;
      return file ? [file] : [];
    }),
  };
}

export async function readSystemClipboard(imageName: string): Promise<CanvasClipboardSnapshot> {
  const entries = await navigator.clipboard.read();
  const readText = async (mime: string) => {
    const entry = entries.find((item) => item.types.includes(mime));
    return entry ? (await entry.getType(mime)).text() : "";
  };
  const [html, text, files] = await Promise.all([
    readText("text/html"),
    readText("text/plain"),
    Promise.all(entries.flatMap((entry) => {
      const type = entry.types.find((mime) => RASTER_IMAGE.test(mime));
      return type ? [entry.getType(type).then((blob) => clipboardImageFile(blob, imageName))] : [];
    })),
  ]);
  return { html, text, files };
}

export function canvasClipboardFormats(id: string, text: string) {
  const marker = document.createElement("span");
  marker.setAttribute(MARKER, id);
  marker.textContent = text || "\u200b";
  return { html: marker.outerHTML, text };
}

export function writeClipboardEvent(
  event: ClipboardEvent,
  { html, text }: ReturnType<typeof canvasClipboardFormats>,
) {
  if (event.defaultPrevented || !event.cancelable || !event.clipboardData) return false;
  event.clipboardData.setData("text/html", html);
  event.clipboardData.setData("text/plain", text);
  event.preventDefault();
  return true;
}

export function writeClipboardFromMenu(formats: ReturnType<typeof canvasClipboardFormats>) {
  let written = false;
  const copy = (event: ClipboardEvent) => {
    written = writeClipboardEvent(event, formats);
  };
  document.addEventListener("copy", copy, { capture: true, once: true });
  try {
    return document.execCommand("copy") && written;
  } finally {
    document.removeEventListener("copy", copy, true);
  }
}

function clipboardHtml(html: string) {
  if (!html || html.length > IMAGE_BYTES * 2) return;
  return parseFragment(html);
}

function isIgnorableClipboardNode(node: DefaultTreeAdapterTypes.ChildNode) {
  return defaultTreeAdapter.isCommentNode(node) ||
    (defaultTreeAdapter.isTextNode(node) && !node.value.trim()) ||
    (defaultTreeAdapter.isElementNode(node) && node.tagName === "meta");
}

export function canvasClipboardId(html: string) {
  if (!html.includes(MARKER)) return;
  let content: DefaultTreeAdapterTypes.ParentNode | undefined = clipboardHtml(html);
  while (content) {
    const nodes: DefaultTreeAdapterTypes.ChildNode[] = content.childNodes.filter(
      (node) => !isIgnorableClipboardNode(node),
    );
    const node = nodes[0];
    if (nodes.length !== 1 || !node || !defaultTreeAdapter.isElementNode(node) ||
        node.namespaceURI !== htmlTree.NS.HTML)
      return;
    const id = node.attrs.find((attr) => attr.name === MARKER)?.value;
    if (node.tagName === "span" && id) {
      if (node.childNodes.some(defaultTreeAdapter.isElementNode)) return;
      return COPY_ID.test(id) ? id : undefined;
    }
    if (!HTML_WRAPPERS.has(node.tagName)) return;
    content = node;
  }
}

type ClipboardImage =
  | { kind: "inline"; mime: string; base64: string }
  | { kind: "url"; url: string };

export function clipboardHtmlImage(html: string): ClipboardImage | undefined {
  const content = clipboardHtml(html);
  if (!content) return;
  const pending = [...content.childNodes];
  let image: DefaultTreeAdapterTypes.Element | undefined;
  for (let node = pending.pop(); node; node = pending.pop()) {
    if (defaultTreeAdapter.isTextNode(node) && node.value.trim()) return;
    if (!defaultTreeAdapter.isElementNode(node)) continue;
    if (node.tagName === "img" && node.namespaceURI === htmlTree.NS.HTML) {
      if (image) return;
      image = node;
    }
    for (const child of node.childNodes) pending.push(child);
  }
  const src = image?.attrs.find((attr) => attr.name === "src")?.value;
  if (!src) return;
  const inline = /^data:([^;,]+);base64,/i.exec(src);
  const mime = inline?.[1];
  if (inline && mime && RASTER_IMAGE.test(mime))
    return { kind: "inline", mime, base64: src.slice(inline[0].length) };
  try {
    const url = new URL(src);
    if (url.protocol === "https:" && url.origin !== location.origin && !url.username && !url.password)
      return { kind: "url", url: url.href };
  } catch {
    return undefined;
  }
}

async function rasterBlob(response: Response): Promise<Blob> {
  const type = response.headers.get("Content-Type")?.split(";")[0] ?? "";
  if (!response.ok || !RASTER_IMAGE.test(type) ||
      Number(response.headers.get("Content-Length")) > IMAGE_BYTES || !response.body) {
    await response.body?.cancel();
    throw new Error("Invalid clipboard image");
  }
  const reader = response.body.getReader();
  const chunks: Uint8Array<ArrayBuffer>[] = [];
  let size = 0;
  try {
    while (true) {
      const result = await reader.read();
      if (result.done) break;
      size += result.value.byteLength;
      if (size > IMAGE_BYTES) {
        await reader.cancel();
        throw new Error("Clipboard image exceeds size limit");
      }
      chunks.push(Uint8Array.from(result.value));
    }
  } finally {
    reader.releaseLock();
  }
  return new Blob(chunks, { type });
}

function clipboardImageFile(blob: Blob, name: string) {
  return new File([blob], downloadFilename(name, blob.type), { type: blob.type });
}

export async function loadClipboardImage(image: ClipboardImage, imageName: string) {
  if (image.kind === "inline") {
    if (image.base64.length > Math.ceil(IMAGE_BYTES / 3) * 4)
      throw new Error("Clipboard image exceeds size limit");
    const decoded = atob(image.base64);
    if (decoded.length > IMAGE_BYTES) throw new Error("Clipboard image exceeds size limit");
    const bytes = new Uint8Array(decoded.length);
    for (let index = 0; index < bytes.length; index++) bytes[index] = decoded.charCodeAt(index);
    return clipboardImageFile(new Blob([bytes], { type: image.mime }), imageName);
  }
  const response = await fetch(image.url, {
    credentials: "omit",
    redirect: "error",
    referrerPolicy: "no-referrer",
    signal: AbortSignal.timeout(10_000),
  });
  return clipboardImageFile(await rasterBlob(response), imageName);
}
