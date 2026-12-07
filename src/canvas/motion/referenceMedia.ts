const MAX_PNG_REF_DATA_URL_LEN = 1_200_000;
const MAX_PNG_THUMB_DATA_URL_LEN = 120_000;
export const MAX_SVG_SOURCE_CHARS = 200_000;
export const REF_IMAGE_MAX_EDGE = 1024;
export const THUMB_IMAGE_MAX_EDGE = 96;
export const LIGHT_NEUTRAL_BACKDROP = "#f4f5f7";
export const DARK_NEUTRAL_BACKDROP = "#1e222b";

export interface TransparencyAnalysis {
  hasTransparency: boolean;
  avgForegroundLuminance: number | null;
}

export interface CanvasLikeContext2D {
  fillStyle: string;
  fillRect(x: number, y: number, w: number, h: number): void;
  drawImage(image: unknown, dx: number, dy: number, dw: number, dh: number): void;
  getImageData?: (sx: number, sy: number, sw: number, sh: number) => { data: Uint8ClampedArray | readonly number[] };
}

export interface CanvasLike {
  width: number;
  height: number;
  getContext(contextId: "2d"): CanvasLikeContext2D | null;
  toDataURL(type?: string, quality?: number): string;
}

export function analyzeRgbaTransparency(
  data: Uint8ClampedArray | readonly number[],
): TransparencyAnalysis {
  let hasTransparency = false;
  let lumWeightSum = 0;
  let alphaWeightSum = 0;

  for (let i = 0; i + 3 < data.length; i += 4) {
    const a = data[i + 3];
    if (a < 250) {
      hasTransparency = true;
    }
    if (a >= 32) {
      const r = data[i];
      const g = data[i + 1];
      const b = data[i + 2];
      const lum = 0.299 * r + 0.587 * g + 0.114 * b;
      lumWeightSum += lum * a;
      alphaWeightSum += a;
    }
  }

  return {
    hasTransparency,
    avgForegroundLuminance: alphaWeightSum > 0 ? lumWeightSum / alphaWeightSum : null,
  };
}

export function pickTransparentBackdropColor(avgForegroundLuminance: number | null): string {
  if (avgForegroundLuminance !== null && avgForegroundLuminance >= 175) {
    return DARK_NEUTRAL_BACKDROP;
  }
  return LIGHT_NEUTRAL_BACKDROP;
}

export function sourceMayHaveTransparency(
  source: { type?: string; name?: string } | string,
  isVideo: boolean,
): boolean {
  if (isVideo) return false;
  if (typeof source === "string") {
    const lower = source.trim().toLowerCase();
    if (/^data:image\/(?:png|webp|gif|svg\+xml)\b/.test(lower)) return true;
    const cleanPath = lower.split(/[?#]/, 1)[0];
    return /\.(?:png|webp|gif|svg)$/.test(cleanPath);
  }
  const mime = (source.type || "").trim().toLowerCase();
  if (/^image\/(?:png|webp|gif|svg\+xml)$/.test(mime)) return true;
  const name = (source.name || "").trim().toLowerCase();
  return /\.(?:png|webp|gif|svg)$/.test(name);
}

export function isAllowedReferenceUrl(url: string, allowDataImage: boolean): boolean {
  const trimmed = url.trim();
  if (!trimmed || /["'&<>]/.test(trimmed)) return false;
  try {
    const baseHref = typeof window !== "undefined" ? window.location.href : "http://127.0.0.1/";
    const parsed = new URL(trimmed, baseHref);
    if (parsed.protocol === "blob:" || parsed.protocol === "http:" || parsed.protocol === "https:") {
      return true;
    }
    if (allowDataImage && parsed.protocol === "data:") {
      return /^data:image\/[a-z0-9.+-]+;/i.test(trimmed);
    }
    return false;
  } catch {
    return false;
  }
}

function loadBitmapFromImageElement(url: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    if (!url || !url.trim()) {
      reject(new Error("Empty reference image URL"));
      return;
    }
    if (/["'&<>]/.test(url)) {
      reject(new Error("Invalid reference image URL"));
      return;
    }
    if (!isAllowedReferenceUrl(url, true)) {
      reject(new Error("Unsupported reference image URL"));
      return;
    }
    const img = new Image();
    img.crossOrigin = "anonymous";
    img.onload = () => resolve(img);
    img.onerror = () => reject(new Error("Failed to load reference image"));
    img.src = url;
  });
}

function captureVideoPosterElement(url: string): Promise<HTMLCanvasElement> {
  return new Promise((resolve, reject) => {
    if (!url || !url.trim()) {
      reject(new Error("Empty reference video URL"));
      return;
    }
    if (/["'&<>]/.test(url)) {
      reject(new Error("Invalid reference video URL"));
      return;
    }
    if (!isAllowedReferenceUrl(url, false)) {
      reject(new Error("Unsupported reference video URL"));
      return;
    }
    const video = document.createElement("video");
    video.crossOrigin = "anonymous";
    video.muted = true;
    video.playsInline = true;
    video.preload = "auto";
    let settled = false;
    const timeoutId = window.setTimeout(() => {
      finish(() => reject(new Error("Timed out decoding reference video")));
    }, 15000);
    const finish = (cb: () => void) => {
      if (settled) return;
      settled = true;
      window.clearTimeout(timeoutId);
      video.onloadeddata = null;
      video.onseeked = null;
      video.onerror = null;
      video.pause();
      video.removeAttribute("src");
      video.load();
      cb();
    };
    const drawFrame = () => {
      const vw = video.videoWidth || 1280;
      const vh = video.videoHeight || 720;
      const canvas = document.createElement("canvas");
      canvas.width = vw;
      canvas.height = vh;
      const ctx = canvas.getContext("2d");
      if (!ctx) {
        finish(() => reject(new Error("Canvas unavailable")));
        return;
      }
      ctx.drawImage(video, 0, 0, vw, vh);
      finish(() => resolve(canvas));
    };
    video.onloadeddata = () => {
      const target =
        Number.isFinite(video.duration) && video.duration > 0.6
          ? Math.min(1.5, video.duration * 0.25)
          : 0;
      if (target > 0.05) {
        video.onseeked = drawFrame;
        try {
          video.currentTime = target;
        } catch {
          drawFrame();
        }
      } else {
        drawFrame();
      }
    };
    video.onerror = () => finish(() => reject(new Error("Failed to decode reference video")));
    video.src = url;
  });
}

function defaultCreateCanvas(): CanvasLike {
  return document.createElement("canvas") as unknown as CanvasLike;
}

export function renderDrawableToReferenceBundle(
  drawable: unknown,
  sw: number,
  sh: number,
  options?: {
    sourceHintHasAlpha?: boolean;
    createCanvas?: () => CanvasLike;
    maxPngRefLen?: number;
    maxPngThumbLen?: number;
  },
): { refImageDataUrl: string; thumbDataUrl: string } {
  const createCanvas = options?.createCanvas ?? defaultCreateCanvas;
  const maxPngRefLen = options?.maxPngRefLen ?? MAX_PNG_REF_DATA_URL_LEN;
  const maxPngThumbLen = options?.maxPngThumbLen ?? MAX_PNG_THUMB_DATA_URL_LEN;

  let hasTransparency = false;
  let avgForegroundLuminance: number | null = null;
  const probeScale = Math.min(1, 96 / Math.max(1, sw, sh));
  const pw = Math.max(2, Math.round(sw * probeScale));
  const ph = Math.max(2, Math.round(sh * probeScale));
  const probeCanvas = createCanvas();
  probeCanvas.width = pw;
  probeCanvas.height = ph;
  const probeCtx = probeCanvas.getContext("2d");
  if (!probeCtx) throw new Error("Canvas unavailable");
  probeCtx.drawImage(drawable, 0, 0, pw, ph);

  let readbackSucceeded = false;
  if (typeof probeCtx.getImageData === "function") {
    try {
      const imageData = probeCtx.getImageData(0, 0, pw, ph);
      const analysis = analyzeRgbaTransparency(imageData.data);
      hasTransparency = analysis.hasTransparency;
      avgForegroundLuminance = analysis.avgForegroundLuminance;
      readbackSucceeded = true;
    } catch {
      readbackSucceeded = false;
    }
  }
  if (!readbackSucceeded && options?.sourceHintHasAlpha) {
    hasTransparency = true;
    avgForegroundLuminance = null;
  }

  const backdropColor = hasTransparency
    ? pickTransparentBackdropColor(avgForegroundLuminance)
    : null;

  const encodeVariant = (
    maxEdge: number,
    jpegQuality: number,
    maxPngLen: number,
    preserveAlphaInPng: boolean,
  ): string => {
    const scale = Math.min(1, maxEdge / Math.max(1, sw, sh));
    const dw = Math.max(2, Math.round(sw * scale));
    const dh = Math.max(2, Math.round(sh * scale));
    const c = createCanvas();
    c.width = dw;
    c.height = dh;
    const ctx = c.getContext("2d");
    if (!ctx) throw new Error("Canvas unavailable");

    if (hasTransparency && preserveAlphaInPng) {
      ctx.drawImage(drawable, 0, 0, dw, dh);
      const pngUrl = c.toDataURL("image/png");
      if (pngUrl.startsWith("data:image/png") && pngUrl.length <= maxPngLen) {
        return pngUrl;
      }
      if (backdropColor) {
        ctx.fillStyle = backdropColor;
        ctx.fillRect(0, 0, dw, dh);
      }
      ctx.drawImage(drawable, 0, 0, dw, dh);
      return c.toDataURL("image/jpeg", jpegQuality);
    }

    if (hasTransparency) {
      if (backdropColor) {
        ctx.fillStyle = backdropColor;
        ctx.fillRect(0, 0, dw, dh);
      }
      ctx.drawImage(drawable, 0, 0, dw, dh);
      const pngUrl = c.toDataURL("image/png");
      if (pngUrl.startsWith("data:image/png") && pngUrl.length <= maxPngLen) {
        return pngUrl;
      }
      return c.toDataURL("image/jpeg", jpegQuality);
    }

    ctx.drawImage(drawable, 0, 0, dw, dh);
    if (preserveAlphaInPng && options?.sourceHintHasAlpha) {
      const pngUrl = c.toDataURL("image/png");
      if (pngUrl.startsWith("data:image/png") && pngUrl.length <= maxPngLen) {
        return pngUrl;
      }
    }
    return c.toDataURL("image/jpeg", jpegQuality);
  };

  return {
    refImageDataUrl: encodeVariant(REF_IMAGE_MAX_EDGE, 0.9, maxPngRefLen, true),
    thumbDataUrl: encodeVariant(THUMB_IMAGE_MAX_EDGE, 0.72, maxPngThumbLen, false),
  };
}

export function isSvgReferenceSource(
  source: { type?: string; name?: string } | string,
  isVideo: boolean,
): boolean {
  if (isVideo) return false;
  if (typeof source === "string") {
    const lower = source.trim().toLowerCase();
    if (/^data:image\/svg\+xml\b/.test(lower)) return true;
    const cleanPath = lower.split(/[?#]/, 1)[0];
    return /\.svg$/.test(cleanPath);
  }
  const mime = (source.type || "").trim().toLowerCase();
  if (mime === "image/svg+xml") return true;
  const name = (source.name || "").trim().toLowerCase();
  return /\.svg$/.test(name);
}

export function parseSvgIntrinsicSize(svgText: string): { width: number; height: number } | null {
  const openTagMatch = svgText.match(/<svg\b[^>]*>/i);
  if (!openTagMatch) return null;
  const tag = openTagMatch[0];
  const vbMatch = tag.match(/\bviewBox\s*=\s*["']\s*([+-]?(?:\d+\.?\d*|\.\d+))[\s,]+([+-]?(?:\d+\.?\d*|\.\d+))[\s,]+([+-]?(?:\d+\.?\d*|\.\d+))[\s,]+([+-]?(?:\d+\.?\d*|\.\d+))\s*["']/i);
  if (vbMatch) {
    const w = Number(vbMatch[3]);
    const h = Number(vbMatch[4]);
    if (Number.isFinite(w) && Number.isFinite(h) && w > 0 && h > 0) {
      return { width: w, height: h };
    }
  }
  const wMatch = tag.match(/\bwidth\s*=\s*["']\s*([+-]?(?:\d+\.?\d*|\.\d+))(?:px)?\s*["']/i);
  const hMatch = tag.match(/\bheight\s*=\s*["']\s*([+-]?(?:\d+\.?\d*|\.\d+))(?:px)?\s*["']/i);
  if (wMatch && hMatch) {
    const w = Number(wMatch[1]);
    const h = Number(hMatch[1]);
    if (Number.isFinite(w) && Number.isFinite(h) && w > 0 && h > 0) {
      return { width: w, height: h };
    }
  }
  return null;
}

export async function extractSvgSourceIfApplicable(
  source: File | Blob | string,
  isVideo: boolean,
): Promise<string | undefined> {
  if (isVideo) return undefined;
  const meta =
    typeof source === "string"
      ? source
      : { type: source.type, name: "name" in source ? source.name : undefined };
  if (!isSvgReferenceSource(meta, isVideo)) return undefined;

  let rawText = "";
  if (typeof source === "string") {
    const trimmed = source.trim();
    const m = trimmed.match(/^data:image\/svg\+xml(?:;charset=[^;,]+)?(;base64)?,([\s\S]+)$/i);
    if (!m) return undefined;
    try {
      rawText = m[1]
        ? new TextDecoder().decode(Uint8Array.from(atob(m[2].replace(/\s+/g, "")), (c) => c.charCodeAt(0)))
        : decodeURIComponent(m[2]);
    } catch {
      return undefined;
    }
  } else {
    try {
      rawText = await source.text();
    } catch {
      return undefined;
    }
  }

  const cleaned = rawText.trim();
  if (!cleaned || cleaned.length > MAX_SVG_SOURCE_CHARS || !/<svg\b/i.test(cleaned)) {
    return undefined;
  }
  return cleaned;
}

export async function captureReferenceMediaAsJpeg(
  source: File | Blob | string,
  isVideo: boolean,
): Promise<{ refImageDataUrl: string; thumbDataUrl: string; svgSource?: string }> {
  let objectUrl: string | null = null;
  try {
    const svgSource = await extractSvgSourceIfApplicable(source, isVideo);
    const url =
      typeof source === "string"
        ? source
        : (objectUrl = URL.createObjectURL(source));
    const drawable: HTMLImageElement | HTMLCanvasElement = isVideo
      ? await captureVideoPosterElement(url)
      : await loadBitmapFromImageElement(url);
    let sw =
      "naturalWidth" in drawable ? drawable.naturalWidth || drawable.width : drawable.width;
    let sh =
      "naturalHeight" in drawable ? drawable.naturalHeight || drawable.height : drawable.height;

    if (svgSource) {
      const intrinsic = parseSvgIntrinsicSize(svgSource);
      if (intrinsic) {
        const upScale = REF_IMAGE_MAX_EDGE / Math.max(intrinsic.width, intrinsic.height);
        sw = Math.max(2, Math.round(intrinsic.width * upScale));
        sh = Math.max(2, Math.round(intrinsic.height * upScale));
      }
    }

    const sourceHintHasAlpha = sourceMayHaveTransparency(
      typeof source === "string"
        ? source
        : { type: source.type, name: "name" in source ? source.name : undefined },
      isVideo,
    );

    const bundle = renderDrawableToReferenceBundle(drawable, sw, sh, { sourceHintHasAlpha });
    return svgSource ? { ...bundle, svgSource } : bundle;
  } finally {
    if (objectUrl) URL.revokeObjectURL(objectUrl);
  }
}
