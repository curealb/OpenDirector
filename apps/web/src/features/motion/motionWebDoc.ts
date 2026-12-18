export type MotionWebTrackKind = "text" | "motion" | "video";

export type MotionWebEnterEffect =
  | "none"
  | "fade"
  | "slide-up"
  | "slide-down"
  | "slide-left"
  | "slide-right"
  | "scale"
  | "pop"
  | "typewriter"
  | "wipe-up"
  | "wipe-left"
  | "blur-in"
  | "word-pop"
  | "flip-3d"
  | "zoom-in";

export type MotionWebExitEffect =
  | "none"
  | "fade"
  | "slide-up"
  | "slide-down"
  | "slide-left"
  | "slide-right"
  | "scale"
  | "wipe"
  | "blur-out";

export type MotionWebLoopEffect = "none" | "float" | "pulse" | "breathe" | "sway" | "shimmer";

export const DEFAULT_WEB_ENTER_DURATION = 0.65;
export const DEFAULT_WEB_EXIT_DURATION = 0.45;

export interface MotionWebTheme {
  background: string;
  backgroundGradientTo?: string;
  accentColor: string;
  textColor: string;
  surfaceColor?: string;
  borderColor?: string;
}

export interface MotionWebClipOverride {
  name?: string;
  text?: string;
  color?: string;
  bgColor?: string;
  fontSize?: number;
  fontWeight?: number;
  fontFamily?: string;
  align?: "left" | "center" | "right";
  lineHeight?: number;
  dx?: number;
  dy?: number;
  width?: number;
  height?: number;
  scale?: number;
  rotation?: number;
  opacity?: number;
  start?: number;
  end?: number;
  enterEffect?: MotionWebEnterEffect;
  enterDuration?: number;
  exitEffect?: MotionWebExitEffect;
  exitDuration?: number;
  loopEffect?: MotionWebLoopEffect;
  mediaIndex?: number;
  mediaStartOffset?: number;
  sourceOffset?: number;
  fit?: "cover" | "contain";
  hidden?: boolean;
  locked?: boolean;
  zIndex?: number;
  lane?: number;
}

export interface MotionWebDoc {
  version: 1;
  baseWidth: number;
  baseHeight: number;
  theme: MotionWebTheme;
  html: string;
  css: string;
  script?: string;
  overrides?: Record<string, MotionWebClipOverride>;
}

export interface MotionWebClipComputedStyle {
  fontSize?: number;
  fontWeight?: number;
  fontFamily?: string;
  color?: string;
  bgColor?: string;
  align?: "left" | "center" | "right";
  lineHeight?: number;
  zIndex?: number;
}

export interface MotionWebClipInfo {
  id: string;
  name: string;
  track: MotionWebTrackKind;
  tag: string;
  start: number;
  end: number;
  hasExplicitEnd: boolean;
  enterEffect: MotionWebEnterEffect;
  enterDuration: number;
  exitEffect: MotionWebExitEffect;
  exitDuration: number;
  loopEffect: MotionWebLoopEffect;
  text: string;
  isTextEditable: boolean;
  isMedia: boolean;
  mediaKind?: "image" | "video";
  mediaSlot?: string;
  mediaIndex?: number;
  mediaStartOffset: number;
  sourceOffset: number;
  fit: "cover" | "contain";
  dx: number;
  dy: number;
  width?: number;
  height?: number;
  scale: number;
  rotation: number;
  opacity: number;
  hidden: boolean;
  locked: boolean;
  zIndex: number;
  hasExplicitZIndex?: boolean;
  lane?: number;
  color?: string;
  bgColor?: string;
  fontSize?: number;
  fontWeight?: number;
  fontFamily?: string;
  align?: "left" | "center" | "right";
  lineHeight?: number;
  orderIndex: number;
}

export interface MotionWebMediaBinding {
  id: string;
  kind: "image" | "video";
  title: string;
  src: string;
  width?: number;
  height?: number;
  durationSeconds?: number;
}

const VALID_ENTER_SET = new Set<MotionWebEnterEffect>([
  "none",
  "fade",
  "slide-up",
  "slide-down",
  "slide-left",
  "slide-right",
  "scale",
  "pop",
  "typewriter",
  "wipe-up",
  "wipe-left",
  "blur-in",
  "word-pop",
  "flip-3d",
  "zoom-in",
]);

const VALID_EXIT_SET = new Set<MotionWebExitEffect>([
  "none",
  "fade",
  "slide-up",
  "slide-down",
  "slide-left",
  "slide-right",
  "scale",
  "wipe",
  "blur-out",
]);

const VALID_LOOP_SET = new Set<MotionWebLoopEffect>([
  "none",
  "float",
  "pulse",
  "breathe",
  "sway",
  "shimmer",
]);

export function normalizeHexColor(value: string | undefined, fallback: string): string {
  if (typeof value !== "string") return fallback;
  const s = value.trim();
  if (!s || s.toLowerCase() === "transparent") return fallback;
  if (/^#[0-9a-fA-F]{6}$/.test(s)) return s.toUpperCase();
  if (/^#[0-9a-fA-F]{3}$/.test(s)) {
    return `#${s[1]}${s[1]}${s[2]}${s[2]}${s[3]}${s[3]}`.toUpperCase();
  }
  const rgbMatch =
    /^rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)(?:\s*,\s*([\d.]+))?\s*\)$/i.exec(s);
  if (rgbMatch) {
    if (rgbMatch[4] !== undefined) {
      const alpha = Number(rgbMatch[4]);
      if (Number.isFinite(alpha) && alpha <= 0.001) return fallback;
    }
    const r = Math.max(0, Math.min(255, Math.round(Number(rgbMatch[1]))));
    const g = Math.max(0, Math.min(255, Math.round(Number(rgbMatch[2]))));
    const b = Math.max(0, Math.min(255, Math.round(Number(rgbMatch[3]))));
    return `#${r.toString(16).padStart(2, "0")}${g.toString(16).padStart(2, "0")}${b.toString(16).padStart(2, "0")}`.toUpperCase();
  }
  return fallback;
}

export function isHexDark(hex: string): boolean {
  const safe = normalizeHexColor(hex, "#0B1120");
  const r = parseInt(safe.slice(1, 3), 16);
  const g = parseInt(safe.slice(3, 5), 16);
  const b = parseInt(safe.slice(5, 7), 16);
  return (r * 299 + g * 587 + b * 114) / 1000 < 128;
}

export function defaultMotionWebTheme(): MotionWebTheme {
  return {
    background: "#0B1120",
    backgroundGradientTo: "#131C33",
    accentColor: "#D6A85A",
    textColor: "#F2F5FA",
    surfaceColor: "#151E35",
    borderColor: "#263352",
  };
}

export function createEmptyMotionWebDoc(width = 1920, height = 1080): MotionWebDoc {
  return {
    version: 1,
    baseWidth: width,
    baseHeight: height,
    theme: defaultMotionWebTheme(),
    html: "",
    css: "",
    script: "",
    overrides: {},
  };
}

export function copyMotionWebOverride(raw: MotionWebClipOverride): MotionWebClipOverride {
  const out: MotionWebClipOverride = {};
  if (typeof raw.name === "string" && raw.name.trim()) out.name = raw.name.trim().slice(0, 120);
  if (typeof raw.text === "string") out.text = raw.text.slice(0, 4000);
  if (raw.color) {
    const c = normalizeHexColor(raw.color, "");
    if (c) out.color = c;
  }
  if (raw.bgColor) {
    const c = normalizeHexColor(raw.bgColor, "");
    if (c) out.bgColor = c;
  }
  if (typeof raw.fontSize === "number" && Number.isFinite(raw.fontSize)) {
    out.fontSize = Math.max(8, Math.min(320, Math.round(raw.fontSize * 10) / 10));
  }
  if (typeof raw.fontWeight === "number" && Number.isFinite(raw.fontWeight)) {
    out.fontWeight = Math.max(100, Math.min(900, Math.round(raw.fontWeight)));
  }
  if (typeof raw.fontFamily === "string" && raw.fontFamily.trim()) {
    const ff = raw.fontFamily.trim().slice(0, 120);
    if (!/["';{}\n\r\t]/.test(ff)) {
      out.fontFamily = ff;
    }
  }
  if (raw.align === "left" || raw.align === "center" || raw.align === "right") {
    out.align = raw.align;
  }
  if (typeof raw.lineHeight === "number" && Number.isFinite(raw.lineHeight)) {
    out.lineHeight = Math.max(0.8, Math.min(2.8, Math.round(raw.lineHeight * 100) / 100));
  }
  if (typeof raw.dx === "number" && Number.isFinite(raw.dx)) {
    out.dx = Math.max(-3840, Math.min(3840, Math.round(raw.dx * 10) / 10));
  }
  if (typeof raw.dy === "number" && Number.isFinite(raw.dy)) {
    out.dy = Math.max(-2160, Math.min(2160, Math.round(raw.dy * 10) / 10));
  }
  if (typeof raw.width === "number" && Number.isFinite(raw.width)) {
    out.width = Math.max(24, Math.min(3840, Math.round(raw.width * 10) / 10));
  }
  if (typeof raw.height === "number" && Number.isFinite(raw.height)) {
    out.height = Math.max(16, Math.min(2160, Math.round(raw.height * 10) / 10));
  }
  if (typeof raw.scale === "number" && Number.isFinite(raw.scale)) {
    out.scale = Math.max(0.05, Math.min(5, Math.round(raw.scale * 1000) / 1000));
  }
  if (typeof raw.rotation === "number" && Number.isFinite(raw.rotation)) {
    out.rotation = Math.max(-360, Math.min(360, Math.round(raw.rotation * 10) / 10));
  }
  if (typeof raw.opacity === "number" && Number.isFinite(raw.opacity)) {
    out.opacity = Math.max(0, Math.min(1, Math.round(raw.opacity * 1000) / 1000));
  }
  if (typeof raw.start === "number" && Number.isFinite(raw.start)) {
    out.start = Math.max(0, Math.min(300, Math.round(raw.start * 100) / 100));
  }
  if (typeof raw.end === "number" && Number.isFinite(raw.end) && raw.end > 0) {
    out.end = Math.max(0.05, Math.min(300, Math.round(raw.end * 100) / 100));
  }
  if (raw.enterEffect && VALID_ENTER_SET.has(raw.enterEffect)) {
    out.enterEffect = raw.enterEffect;
  }
  if (typeof raw.enterDuration === "number" && Number.isFinite(raw.enterDuration) && raw.enterDuration > 0) {
    out.enterDuration = Math.max(0.05, Math.min(30, Math.round(raw.enterDuration * 100) / 100));
  }
  if (raw.exitEffect && VALID_EXIT_SET.has(raw.exitEffect)) {
    out.exitEffect = raw.exitEffect;
  }
  if (typeof raw.exitDuration === "number" && Number.isFinite(raw.exitDuration) && raw.exitDuration > 0) {
    out.exitDuration = Math.max(0.05, Math.min(30, Math.round(raw.exitDuration * 100) / 100));
  }
  if (raw.loopEffect && VALID_LOOP_SET.has(raw.loopEffect)) {
    out.loopEffect = raw.loopEffect;
  }
  if (typeof raw.mediaIndex === "number" && Number.isInteger(raw.mediaIndex) && raw.mediaIndex >= 0 && raw.mediaIndex <= 15) {
    out.mediaIndex = raw.mediaIndex;
  }
  if (typeof raw.mediaStartOffset === "number" && Number.isFinite(raw.mediaStartOffset)) {
    out.mediaStartOffset = Math.max(0, Math.min(3600, Math.round(raw.mediaStartOffset * 100) / 100));
  }
  if (typeof raw.sourceOffset === "number" && Number.isFinite(raw.sourceOffset)) {
    out.sourceOffset = Math.max(0, Math.min(3600, Math.round(raw.sourceOffset * 100) / 100));
  }
  if (raw.fit === "cover" || raw.fit === "contain") out.fit = raw.fit;
  if (typeof raw.hidden === "boolean") out.hidden = raw.hidden;
  if (typeof raw.locked === "boolean") out.locked = raw.locked;
  if (typeof raw.zIndex === "number" && Number.isInteger(raw.zIndex)) {
    out.zIndex = Math.max(-100, Math.min(1000, raw.zIndex));
  }
  if (typeof raw.lane === "number" && Number.isInteger(raw.lane)) {
    out.lane = Math.max(0, Math.min(200, raw.lane));
  }
  return out;
}

export function copyMotionWebDoc(web: MotionWebDoc): MotionWebDoc {
  const overrides: Record<string, MotionWebClipOverride> = {};
  if (web.overrides && typeof web.overrides === "object") {
    for (const [key, val] of Object.entries(web.overrides)) {
      if (Object.keys(overrides).length >= 128) break;
      const cleanKey = key.trim().slice(0, 100);
      if (!cleanKey || !val || typeof val !== "object") continue;
      const cleaned = copyMotionWebOverride(val);
      if (Object.keys(cleaned).length > 0) {
        overrides[cleanKey] = cleaned;
      }
    }
  }
  const bg = normalizeHexColor(web.theme?.background, "#0B1120");
  const bg2 = web.theme?.backgroundGradientTo
    ? normalizeHexColor(web.theme.backgroundGradientTo, "")
    : "";
  const surface = web.theme?.surfaceColor
    ? normalizeHexColor(web.theme.surfaceColor, "")
    : "";
  const border = web.theme?.borderColor
    ? normalizeHexColor(web.theme.borderColor, "")
    : "";

  return {
    version: 1,
    baseWidth:
      Number.isFinite(web.baseWidth) && web.baseWidth >= 320
        ? Math.min(3840, Math.round(web.baseWidth))
        : 1920,
    baseHeight:
      Number.isFinite(web.baseHeight) && web.baseHeight >= 240
        ? Math.min(2160, Math.round(web.baseHeight))
        : 1080,
    theme: {
      background: bg,
      ...(bg2 && bg2 !== bg ? { backgroundGradientTo: bg2 } : {}),
      accentColor: normalizeHexColor(web.theme?.accentColor, "#D6A85A"),
      textColor: normalizeHexColor(web.theme?.textColor, "#F2F5FA"),
      ...(surface ? { surfaceColor: surface } : {}),
      ...(border ? { borderColor: border } : {}),
    },
    html: typeof web.html === "string" ? web.html.slice(0, 131072) : "",
    css: typeof web.css === "string" ? web.css.slice(0, 131072) : "",
    ...(typeof web.script === "string" && web.script.trim()
      ? { script: web.script.slice(0, 65536) }
      : {}),
    ...(Object.keys(overrides).length > 0 ? { overrides } : {}),
  };
}

export function hasWebMotionContent(web: MotionWebDoc | undefined | null): boolean {
  return Boolean(web && web.html.trim().length > 0);
}

function parseFiniteAttr(raw: string | null): number | undefined {
  if (raw === null || raw.trim() === "") return undefined;
  const n = Number(raw);
  return Number.isFinite(n) ? n : undefined;
}

function inferTrackKind(el: {
  tagName: string;
  getAttribute(name: string): string | null;
  querySelector(selectors: string): unknown;
}): MotionWebTrackKind {
  const attr = (el.getAttribute("data-track") || "").trim().toLowerCase();
  if (attr === "text" || attr === "motion" || attr === "video") return attr;
  const tag = el.tagName.toLowerCase();
  if (
    tag === "video" ||
    tag === "img" ||
    Boolean(
      el.querySelector(
        "video[data-media-slot], video[data-media-index], img[data-media-slot], img[data-media-index]",
      ),
    )
  ) {
    return "video";
  }
  if (["h1", "h2", "h3", "h4", "p", "span", "blockquote"].includes(tag)) {
    return "text";
  }
  return "motion";
}

function extractDirectText(el: {
  textContent: string | null;
  getAttribute(name: string): string | null;
}): string {
  const rawAttr = el.getAttribute("data-raw-text");
  if (rawAttr !== null) return rawAttr;
  return (el.textContent || "").replace(/\s+/g, " ").trim();
}

export interface TextEditableElementChildLike {
  tagName: string;
  classList: { contains(token: string): boolean };
}

export interface TextEditableElementLike {
  getAttribute(name: string): string | null;
  querySelector(selectors: string): unknown;
  children: ArrayLike<TextEditableElementChildLike>;
  textContent: string | null;
}

export function canEditElementText(
  el: TextEditableElementLike,
  track: MotionWebTrackKind,
): boolean {
  const editable = (el.getAttribute("data-editable") || "").trim().toLowerCase();
  if (editable === "none" || editable === "false") return false;
  if (track === "video") return false;
  if (el.querySelector("svg, video, img, canvas")) return false;
  if (el.querySelector("[data-clip-id]")) return false;
  const children = Array.from(el.children);
  const hasStructuralChildren = children.some(
    (child) => child.tagName.toUpperCase() !== "BR" && !child.classList.contains("od-word-token"),
  );
  if (hasStructuralChildren) return false;
  if (editable === "text") return true;
  if (track === "text") return true;
  if (children.length === 0 && (el.textContent || "").trim().length > 0) return true;
  return false;
}

function parseHtmlFragment(html: string): HTMLDivElement | null {
  if (typeof DOMParser === "undefined") return null;
  const parser = new DOMParser();
  const doc = parser.parseFromString(`<div id="__od_parse_root__">${html}</div>`, "text/html");
  return doc.getElementById("__od_parse_root__") as HTMLDivElement | null;
}

export interface ClipElementLike extends TextEditableElementLike {
  tagName: string;
  hasAttribute(name: string): boolean;
  querySelector(selectors: string): ClipElementLike | null;
}

export interface MotionWebParsedClipBase {
  id: string;
  baseName: string;
  track: MotionWebTrackKind;
  tag: string;
  attrStart: number;
  attrEnd?: number;
  attrEnter: MotionWebEnterEffect;
  attrEnterDuration: number;
  attrExit?: MotionWebExitEffect;
  attrExitDuration: number;
  attrLoop: MotionWebLoopEffect;
  baseText: string;
  isTextEditable: boolean;
  isMedia: boolean;
  mediaKind?: "image" | "video";
  rawMediaSlot?: string;
  rawMediaIndex?: number;
  baseMediaOffset: number;
  baseSourceOffset: number;
  baseFit: "cover" | "contain";
  attrLocked: boolean;
  orderIndex: number;
}

export function parseClipElementBase(
  el: ClipElementLike,
  idx: number,
): MotionWebParsedClipBase | null {
  const id = (el.getAttribute("data-clip-id") || "").trim();
  if (!id) return null;

  const track = inferTrackKind(el);
  const tagLower = el.tagName.toLowerCase();
  const mediaNode =
    tagLower === "video" || tagLower === "img"
      ? el
      : el.querySelector("video[data-media-slot], video[data-media-index]") ||
        el.querySelector("img[data-media-slot], img[data-media-index]") ||
        el.querySelector("video") ||
        el.querySelector("img");
  const isMedia =
    track === "video" ||
    Boolean(
      mediaNode &&
        (mediaNode.hasAttribute("data-media-index") ||
          mediaNode.hasAttribute("data-media-slot") ||
          mediaNode.tagName.toLowerCase() === "video" ||
          mediaNode.tagName.toLowerCase() === "img"),
    );
  const mediaKind: "image" | "video" | undefined = isMedia
    ? mediaNode?.tagName.toLowerCase() === "img" ||
      el.getAttribute("data-media-kind") === "image"
      ? "image"
      : "video"
    : undefined;
  const rawMediaSlot =
    (
      mediaNode?.getAttribute("data-media-slot") ||
      el.getAttribute("data-media-slot") ||
      ""
    ).trim() || undefined;
  const rawMediaIdx =
    parseFiniteAttr(mediaNode?.getAttribute("data-media-index") ?? null) ??
    parseFiniteAttr(el.getAttribute("data-media-index"));

  const rawEnter = (el.getAttribute("data-enter") || "fade").trim() as MotionWebEnterEffect;
  const rawExitStr = (el.getAttribute("data-exit") || "").trim() as MotionWebExitEffect;
  const rawLoop = (el.getAttribute("data-loop") || "none").trim() as MotionWebLoopEffect;
  const baseText = extractDirectText(el);
  const baseName =
    (el.getAttribute("data-name") || "").trim() ||
    (baseText ? baseText.slice(0, 28) : id);

  const rawFit =
    mediaNode?.getAttribute("data-fit") || el.getAttribute("data-fit") || "cover";

  return {
    id,
    baseName,
    track: isMedia ? "video" : track,
    tag: tagLower,
    attrStart: parseFiniteAttr(el.getAttribute("data-start")) ?? 0,
    attrEnd: parseFiniteAttr(el.getAttribute("data-end")),
    attrEnter: VALID_ENTER_SET.has(rawEnter) ? rawEnter : "fade",
    attrEnterDuration:
      parseFiniteAttr(el.getAttribute("data-enter-dur")) ?? DEFAULT_WEB_ENTER_DURATION,
    attrExit: rawExitStr && VALID_EXIT_SET.has(rawExitStr) ? rawExitStr : undefined,
    attrExitDuration:
      parseFiniteAttr(el.getAttribute("data-exit-dur")) ?? DEFAULT_WEB_EXIT_DURATION,
    attrLoop: VALID_LOOP_SET.has(rawLoop) ? rawLoop : "none",
    baseText,
    isTextEditable: canEditElementText(el, track),
    isMedia,
    mediaKind,
    rawMediaSlot,
    rawMediaIndex:
      rawMediaIdx !== undefined ? Math.max(0, Math.floor(rawMediaIdx)) : undefined,
    baseMediaOffset: parseFiniteAttr(el.getAttribute("data-media-offset")) ?? 0,
    baseSourceOffset: parseFiniteAttr(el.getAttribute("data-source-offset")) ?? 0,
    baseFit: rawFit === "contain" ? "contain" : "cover",
    attrLocked: el.getAttribute("data-locked") === "true",
    orderIndex: idx,
  };
}

export function parseWebDocStructure(html: string | undefined | null): MotionWebParsedClipBase[] {
  if (!html || !html.trim()) return [];
  const root = parseHtmlFragment(html);
  if (!root) return [];

  const nodes = Array.from(root.querySelectorAll("[data-clip-id]"));
  const clips: MotionWebParsedClipBase[] = [];
  const seen = new Set<string>();

  nodes.forEach((el, idx) => {
    const parsed = parseClipElementBase(el, idx);
    if (!parsed || seen.has(parsed.id)) return;
    seen.add(parsed.id);
    clips.push(parsed);
  });

  return clips;
}

export function mergeWebDocOverrides(
  baseClips: readonly MotionWebParsedClipBase[],
  overrides: Record<string, MotionWebClipOverride> | undefined,
  duration: number,
): MotionWebClipInfo[] {
  const safeDur = Number.isFinite(duration) && duration > 0 ? duration : 6;
  const ovMap = overrides ?? {};

  return baseClips.map((base) => {
    const ov = ovMap[base.id] ?? {};
    const start = Math.max(0, Math.min(safeDur, ov.start !== undefined ? ov.start : base.attrStart));
    const hasExplicitEnd =
      ov.end !== undefined
        ? ov.end < safeDur - 0.01
        : base.attrEnd !== undefined && base.attrEnd < safeDur - 0.01;
    const rawEnd =
      ov.end !== undefined ? ov.end : base.attrEnd !== undefined ? base.attrEnd : safeDur;
    const end = Math.max(Math.min(safeDur, start + 0.1), Math.min(safeDur, rawEnd));

    const enterEffect: MotionWebEnterEffect = ov.enterEffect ?? base.attrEnter;
    const enterDuration = ov.enterDuration ?? base.attrEnterDuration;
    const exitEffect: MotionWebExitEffect =
      ov.exitEffect ?? base.attrExit ?? (hasExplicitEnd ? "fade" : "none");
    const exitDuration = ov.exitDuration ?? base.attrExitDuration;
    const loopEffect: MotionWebLoopEffect = ov.loopEffect ?? base.attrLoop;

    const text = ov.text !== undefined ? ov.text : base.baseText;
    const locked = base.isMedia
      ? Boolean(ov.locked)
      : ov.locked !== undefined
        ? ov.locked
        : base.attrLocked;

    return {
      id: base.id,
      name: ov.name ?? base.baseName,
      track: base.track,
      tag: base.tag,
      start,
      end,
      hasExplicitEnd,
      enterEffect,
      enterDuration,
      exitEffect,
      exitDuration,
      loopEffect,
      text,
      isTextEditable: base.isTextEditable,
      isMedia: base.isMedia,
      mediaKind: base.mediaKind,
      mediaSlot: ov.mediaIndex !== undefined ? undefined : base.rawMediaSlot,
      mediaIndex: ov.mediaIndex !== undefined ? ov.mediaIndex : base.rawMediaIndex,
      mediaStartOffset: ov.mediaStartOffset ?? base.baseMediaOffset,
      sourceOffset: ov.sourceOffset ?? base.baseSourceOffset,
      fit: ov.fit ?? base.baseFit,
      dx: ov.dx ?? 0,
      dy: ov.dy ?? 0,
      width: ov.width,
      height: ov.height,
      scale: ov.scale ?? 1,
      rotation: ov.rotation ?? 0,
      opacity: ov.opacity ?? 1,
      hidden: ov.hidden ?? false,
      locked,
      zIndex: ov.zIndex ?? base.orderIndex + 1,
      hasExplicitZIndex: ov.zIndex !== undefined,
      lane: ov.lane,
      color: ov.color,
      bgColor: ov.bgColor,
      fontSize: ov.fontSize,
      fontWeight: ov.fontWeight,
      fontFamily: ov.fontFamily,
      align: ov.align,
      lineHeight: ov.lineHeight,
      orderIndex: base.orderIndex,
    };
  });
}

export function resolveClipMediaChoiceIndex(
  clip: Pick<MotionWebClipInfo, "mediaIndex" | "mediaSlot">,
  choices: ReadonlyArray<{ id: string }>,
): number | undefined {
  if (clip.mediaSlot) {
    const bySlot = choices.findIndex((item) => item.id === clip.mediaSlot);
    return bySlot >= 0 ? bySlot : undefined;
  }
  if (typeof clip.mediaIndex === "number" && Number.isFinite(clip.mediaIndex)) {
    const idx = Math.max(0, Math.floor(clip.mediaIndex));
    return idx < choices.length ? idx : undefined;
  }
  return undefined;
}

export function parseWebDocClips(web: MotionWebDoc | undefined | null, duration: number): MotionWebClipInfo[] {
  if (!web || !web.html.trim()) return [];
  return mergeWebDocOverrides(parseWebDocStructure(web.html), web.overrides, duration);
}

export function nextUniqueWebClipId(web: MotionWebDoc, prefix: string): string {
  const existing = new Set(parseWebDocClips(web, 300).map((c) => c.id));
  const cleanPrefix = prefix.replace(/[^a-zA-Z0-9_-]/g, "-") || "clip";
  let n = 1;
  while (existing.has(`${cleanPrefix}-${n}`)) n += 1;
  return `${cleanPrefix}-${n}`;
}

function escapeHtml(raw: string): string {
  return raw
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

export function insertTextClipInWebDoc(
  web: MotionWebDoc | undefined,
  opts: {
    name: string;
    text: string;
    start: number;
    end?: number;
    width?: number;
    height?: number;
  },
): { web: MotionWebDoc; clipId: string } {
  const base = web ? copyMotionWebDoc(web) : createEmptyMotionWebDoc(opts.width ?? 1920, opts.height ?? 1080);
  const existingTexts = parseWebDocClips(base, 300).filter((c) => c.track === "text");
  const maxTextZ = existingTexts.reduce((acc, item) => Math.max(acc, item.zIndex), 39);
  const nextZ = maxTextZ + 1;
  const clipId = nextUniqueWebClipId(base, "text");
  const endAttr = opts.end !== undefined ? ` data-end="${opts.end.toFixed(2)}" data-exit="fade"` : "";
  const snippet = `<div class="od-user-text" data-clip-id="${clipId}" data-track="text" data-editable="text" data-name="${escapeHtml(opts.name)}" data-start="${opts.start.toFixed(2)}"${endAttr} data-enter="none">${escapeHtml(opts.text)}</div>`;
  const nextHtml = base.html.trim() ? `${base.html.trim()}\n${snippet}` : snippet;

  const textLen = opts.text.length;
  const lineCount = opts.text.split(/\r?\n/).length;
  const initialOverride: MotionWebClipOverride = { zIndex: nextZ };
  if (textLen > 140 || lineCount >= 5) {
    initialOverride.fontSize = 28;
    initialOverride.align = "left";
    initialOverride.lineHeight = 1.42;
    initialOverride.dy = -220;
  } else if (textLen > 65 || lineCount >= 3) {
    initialOverride.fontSize = 38;
    initialOverride.align = "left";
    initialOverride.lineHeight = 1.35;
    initialOverride.dy = -140;
  } else if (textLen > 24) {
    initialOverride.fontSize = 50;
    initialOverride.lineHeight = 1.28;
  }
  if (existingTexts.length > 0 && initialOverride.dy === undefined) {
    const dyOffsets = [0, -190, 180, -320, 310];
    const staggerDy = dyOffsets[existingTexts.length % dyOffsets.length];
    if (staggerDy !== 0) initialOverride.dy = staggerDy;
  }

  return {
    web: {
      ...base,
      html: nextHtml,
      overrides: {
        ...(base.overrides ?? {}),
        [clipId]: initialOverride,
      },
    },
    clipId,
  };
}

export function insertMediaClipInWebDoc(
  web: MotionWebDoc | undefined,
  opts: {
    name: string;
    mediaKind: "image" | "video";
    mediaIndex: number;
    start: number;
    end?: number;
    width?: number;
    height?: number;
  },
): { web: MotionWebDoc; clipId: string } {
  const base = web ? copyMotionWebDoc(web) : createEmptyMotionWebDoc(opts.width ?? 1920, opts.height ?? 1080);
  const existingClips = parseWebDocClips(base, 300);
  const existingMedia = existingClips.filter((c) => c.isMedia || c.track === "video");
  const clipId = nextUniqueWebClipId(base, opts.mediaKind);
  const endAttr = opts.end !== undefined ? ` data-end="${opts.end.toFixed(2)}" data-exit="fade"` : "";
  const inner =
    opts.mediaKind === "video"
      ? `<video data-media-index="${opts.mediaIndex}" muted playsinline preload="auto"></video>`
      : `<img data-media-index="${opts.mediaIndex}" alt="${escapeHtml(opts.name)}" />`;

  if (existingMedia.length === 0) {
    const snippet = `<div class="od-user-media" data-clip-id="${clipId}" data-track="video" data-media-kind="${opts.mediaKind}" data-media-index="${opts.mediaIndex}" data-fit="cover" data-name="${escapeHtml(opts.name)}" data-start="${opts.start.toFixed(2)}"${endAttr} data-enter="none">${inner}</div>`;
    const nextHtml = base.html.trim() ? `${snippet}\n${base.html.trim()}` : snippet;
    return {
      web: {
        ...base,
        html: nextHtml,
        overrides: {
          ...(base.overrides ?? {}),
          [clipId]: { zIndex: 1 },
        },
      },
      clipId,
    };
  }

  const slotIdx = (existingMedia.length - 1) % 5;
  const maxMediaZ = existingMedia.reduce((acc, item) => Math.max(acc, item.zIndex), 1);
  const nextZ = Math.min(35, maxMediaZ + 1);
  const snippet = `<div class="od-user-media-pip is-slot-${slotIdx}" data-clip-id="${clipId}" data-track="video" data-media-kind="${opts.mediaKind}" data-media-index="${opts.mediaIndex}" data-fit="cover" data-name="${escapeHtml(opts.name)}" data-start="${opts.start.toFixed(2)}"${endAttr} data-enter="none">${inner}</div>`;
  const nextHtml = base.html.trim() ? `${base.html.trim()}\n${snippet}` : snippet;
  return {
    web: {
      ...base,
      html: nextHtml,
      overrides: {
        ...(base.overrides ?? {}),
        [clipId]: { zIndex: nextZ },
      },
    },
    clipId,
  };
}

function escapeRegex(raw: string): string {
  return raw.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function stripScopedClipCss(css: string, clipIds: Iterable<string>): string {
  let out = css || "";
  if (!out) return out;
  for (const id of clipIds) {
    if (!id) continue;
    const esc = escapeRegex(id);
    const pairedRe = new RegExp(
      `(?:\\r?\\n)*[ \\t]*/\\*\\s*clip:${esc}:start\\s*\\*/[\\s\\S]*?/\\*\\s*clip:${esc}:end\\s*\\*/[ \\t]*(?:\\r?\\n)*`,
      "g",
    );
    out = out.replace(pairedRe, "\n\n");
  }
  return out.replace(/\n{3,}/g, "\n\n").trim();
}

function rewriteClonedDomIds(clone: Element, suffix: string): void {
  const idMap = new Map<string, string>();
  const allNodes: Element[] = [clone, ...Array.from(clone.querySelectorAll("*"))];
  for (const node of allNodes) {
    const oldId = node.getAttribute("id");
    if (oldId && oldId.trim()) {
      const nextId = `${oldId.trim()}-${suffix}`;
      idMap.set(oldId.trim(), nextId);
      node.setAttribute("id", nextId);
    }
  }
  if (idMap.size === 0) return;

  const rewriteUrlRefs = (val: string): string =>
    val.replace(/url\(\s*(["']?)#([^)"'\s]+)\1\s*\)/g, (full, q: string, refId: string) => {
      const mapped = idMap.get(refId);
      return mapped ? `url(${q}#${mapped}${q})` : full;
    });

  const rewriteIdList = (val: string): string =>
    val
      .split(/\s+/)
      .map((tok) => idMap.get(tok) ?? tok)
      .join(" ");

  for (const node of allNodes) {
    for (const attr of Array.from(node.attributes)) {
      const name = attr.name.toLowerCase();
      const val = attr.value;
      if (!val) continue;
      if (name === "href" || name === "xlink:href") {
        if (val.startsWith("#")) {
          const mapped = idMap.get(val.slice(1));
          if (mapped) node.setAttribute(attr.name, `#${mapped}`);
        }
      } else if (name === "for") {
        const mapped = idMap.get(val.trim());
        if (mapped) node.setAttribute(attr.name, mapped);
      } else if (name === "aria-labelledby" || name === "aria-describedby") {
        const next = rewriteIdList(val);
        if (next !== val) node.setAttribute(attr.name, next);
      } else if (val.includes("url(#") || val.includes("url('#") || val.includes('url("#')) {
        const next = rewriteUrlRefs(val);
        if (next !== val) node.setAttribute(attr.name, next);
      }
    }
  }
}

export function removeClipsFromWebDoc(web: MotionWebDoc, ids: readonly string[]): MotionWebDoc {
  const dropSet = new Set(ids);
  if (dropSet.size === 0) return web;
  const root = parseHtmlFragment(web.html);
  const nextOverrides = { ...(web.overrides ?? {}) };
  const allDroppedIds = new Set<string>(dropSet);
  if (!root) {
    for (const id of allDroppedIds) delete nextOverrides[id];
    return copyMotionWebDoc({
      ...web,
      css: stripScopedClipCss(web.css, allDroppedIds),
      overrides: nextOverrides,
    });
  }
  for (const id of dropSet) {
    const found = root.querySelector(`[data-clip-id="${CSS.escape(id)}"]`);
    if (found) {
      found.querySelectorAll("[data-clip-id]").forEach((child) => {
        const cid = (child.getAttribute("data-clip-id") || "").trim();
        if (cid) allDroppedIds.add(cid);
      });
      found.remove();
    }
  }
  for (const id of allDroppedIds) delete nextOverrides[id];
  return copyMotionWebDoc({
    ...web,
    html: root.innerHTML.trim(),
    css: stripScopedClipCss(web.css, allDroppedIds),
    overrides: nextOverrides,
  });
}

export function duplicateClipInWebDoc(
  web: MotionWebDoc,
  clipId: string,
): { web: MotionWebDoc; newId: string } | null {
  const root = parseHtmlFragment(web.html);
  if (!root) return null;
  const src = root.querySelector(`[data-clip-id="${CSS.escape(clipId)}"]`);
  if (!src) return null;
  const newId = nextUniqueWebClipId(web, clipId.replace(/-\d+$/, ""));
  const clone = src.cloneNode(true) as Element;
  clone.setAttribute("data-clip-id", newId);
  rewriteClonedDomIds(clone, newId);

  const nextOverrides: Record<string, MotionWebClipOverride> = {
    ...(web.overrides ?? {}),
  };
  clone.querySelectorAll("[data-clip-id]").forEach((child, idx) => {
    const oldChildId = (child.getAttribute("data-clip-id") || "").trim();
    const newChildId = `${newId}-sub-${idx + 1}`;
    child.setAttribute("data-clip-id", newChildId);
    if (oldChildId && web.overrides?.[oldChildId]) {
      nextOverrides[newChildId] = { ...web.overrides[oldChildId], locked: false };
    }
  });
  src.parentNode?.insertBefore(clone, src.nextSibling);
  const srcOv = web.overrides?.[clipId] ?? {};
  nextOverrides[newId] = {
    ...srcOv,
    dx: (srcOv.dx ?? 0) + 28,
    dy: (srcOv.dy ?? 0) + 28,
    locked: false,
  };
  return {
    web: copyMotionWebDoc({
      ...web,
      html: root.innerHTML.trim(),
      overrides: nextOverrides,
    }),
    newId,
  };
}

export function splitClipInWebDoc(
  web: MotionWebDoc,
  clipId: string,
  splitTime: number,
  duration: number,
): { web: MotionWebDoc; rightId: string } | null {
  const clips = parseWebDocClips(web, duration);
  const target = clips.find((c) => c.id === clipId);
  if (!target || target.locked) return null;
  if (splitTime <= target.start + 0.25 || splitTime >= target.end - 0.25) return null;

  const root = parseHtmlFragment(web.html);
  if (!root) return null;
  const src = root.querySelector(`[data-clip-id="${CSS.escape(clipId)}"]`);
  if (!src) return null;

  const rightId = nextUniqueWebClipId(web, `${clipId.replace(/-\d+$/, "")}-part`);
  const clone = src.cloneNode(true) as Element;
  clone.setAttribute("data-clip-id", rightId);
  rewriteClonedDomIds(clone, rightId);

  const tFixed = Number(splitTime.toFixed(2));
  const deltaSplit = Math.max(0, tFixed - target.start);
  const srcOv = web.overrides?.[clipId] ?? {};
  const nextOverrides: Record<string, MotionWebClipOverride> = {
    ...(web.overrides ?? {}),
  };

  clone.querySelectorAll("[data-clip-id]").forEach((child, idx) => {
    const oldChildId = (child.getAttribute("data-clip-id") || "").trim();
    const newChildId = `${rightId}-sub-${idx + 1}`;
    child.setAttribute("data-clip-id", newChildId);
    const oldChildOv = oldChildId ? web.overrides?.[oldChildId] : undefined;
    const childStart = Math.max(
      tFixed,
      oldChildOv?.start ?? parseFiniteAttr(child.getAttribute("data-start")) ?? tFixed,
    );
    const childEnd = oldChildOv?.end ?? parseFiniteAttr(child.getAttribute("data-end"));
    nextOverrides[newChildId] = {
      ...(oldChildOv ?? {}),
      start: Number(childStart.toFixed(2)),
      ...(childEnd !== undefined && childEnd > childStart + 0.1
        ? { end: Number(Math.min(target.end, childEnd).toFixed(2)) }
        : {}),
      sourceOffset: Number(((oldChildOv?.sourceOffset ?? 0) + deltaSplit).toFixed(2)),
      enterEffect: "none",
    };
  });

  src.parentNode?.insertBefore(clone, src.nextSibling);

  nextOverrides[clipId] = {
    ...srcOv,
    start: target.start,
    end: tFixed,
    exitEffect: "none",
  };
  nextOverrides[rightId] = {
    ...srcOv,
    start: tFixed,
    ...(target.hasExplicitEnd ? { end: target.end } : { end: undefined }),
    enterEffect: "none",
    sourceOffset: Number(((srcOv.sourceOffset ?? target.sourceOffset ?? 0) + deltaSplit).toFixed(2)),
    ...(target.isMedia && target.mediaKind === "video"
      ? { mediaStartOffset: Number((target.mediaStartOffset + deltaSplit).toFixed(2)) }
      : {}),
  };

  return {
    web: copyMotionWebDoc({
      ...web,
      html: root.innerHTML.trim(),
      overrides: nextOverrides,
    }),
    rightId,
  };
}

export function patchClipOverride(
  web: MotionWebDoc,
  clipId: string,
  patch: Partial<MotionWebClipOverride>,
): MotionWebDoc {
  const prevMap = web.overrides ?? {};
  const merged: Record<string, unknown> = { ...(prevMap[clipId] ?? {}) };
  for (const [k, v] of Object.entries(patch)) {
    if (v === undefined) delete merged[k];
    else merged[k] = v;
  }
  const cleaned = copyMotionWebOverride(merged as MotionWebClipOverride);
  const nextOverrides = { ...prevMap };
  if (Object.keys(cleaned).length === 0) delete nextOverrides[clipId];
  else nextOverrides[clipId] = cleaned;
  return copyMotionWebDoc({
    ...web,
    overrides: nextOverrides,
  });
}

export function updateNestedTextInWebDoc(
  web: MotionWebDoc,
  clipId: string,
  childPath: number[],
  nextText: string,
): MotionWebDoc {
  const root = parseHtmlFragment(web.html);
  if (!root) return web;
  const clipEl = Array.from(root.querySelectorAll("[data-clip-id]")).find(
    (node) => (node.getAttribute("data-clip-id") || "").trim() === clipId,
  );
  if (!clipEl) return web;
  let target: Element = clipEl;
  for (const idx of childPath) {
    const next = target.children[idx];
    if (!next) return web;
    target = next;
  }
  target.textContent = nextText;
  target.setAttribute("data-user-edited", "true");
  return copyMotionWebDoc({
    ...web,
    html: root.innerHTML,
  });
}

function isAsciiSpace(code: number): boolean {
  return code === 32 || code === 9 || code === 10 || code === 12 || code === 13;
}

function isScriptTagBoundary(html: string, pos: number): boolean {
  if (pos >= html.length) return true;
  const ch = html.charCodeAt(pos);
  return isAsciiSpace(ch) || ch === 47 || ch === 62;
}

function findTagClose(html: string, start: number): number {
  let quote = 0;
  for (let i = start; i < html.length; i += 1) {
    const ch = html.charCodeAt(i);
    if (quote !== 0) {
      if (ch === quote) quote = 0;
    } else if (ch === 34 || ch === 39) {
      quote = ch;
    } else if (ch === 62) {
      return i;
    }
  }
  return -1;
}

function stripScriptElementsOnce(html: string): string {
  const lower = html.replace(/[A-Z]/g, (ch) => ch.toLowerCase());
  const out: string[] = [];
  let i = 0;
  while (i < html.length) {
    const lt = html.indexOf("<", i);
    if (lt < 0) {
      out.push(html.slice(i));
      break;
    }
    out.push(html.slice(i, lt));
    if (lower.startsWith("<script", lt) && isScriptTagBoundary(lower, lt + 7)) {
      const openEnd = findTagClose(html, lt + 7);
      if (openEnd < 0) break;
      const selfClosing = html.slice(lt + 7, openEnd).trimEnd().endsWith("/");
      if (selfClosing) {
        i = openEnd + 1;
        continue;
      }
      let searchFrom = openEnd + 1;
      let closedAt = -1;
      while (searchFrom < html.length) {
        const closeStart = lower.indexOf("</script", searchFrom);
        if (closeStart < 0) break;
        if (isScriptTagBoundary(lower, closeStart + 8)) {
          const closeEnd = html.indexOf(">", closeStart + 8);
          closedAt = closeEnd >= 0 ? closeEnd + 1 : html.length;
          break;
        }
        searchFrom = closeStart + 8;
      }
      if (closedAt < 0) break;
      i = closedAt;
      continue;
    }
    if (lower.startsWith("</script", lt) && isScriptTagBoundary(lower, lt + 8)) {
      const closeEnd = html.indexOf(">", lt + 8);
      i = closeEnd >= 0 ? closeEnd + 1 : html.length;
      continue;
    }
    out.push("<");
    i = lt + 1;
  }
  return out.join("");
}

export function stripScriptElements(html: string): string {
  let prev = "";
  let cur = String(html || "");
  while (cur !== prev) {
    prev = cur;
    cur = stripScriptElementsOnce(cur);
  }
  return cur;
}

export function stripOuterStageWrapper(rawHtml: string): string {
  const s = String(rawHtml || "").trim();
  const m = /^<div\b([^>]*)>([\s\S]*)<\/div>\s*$/i.exec(s);
  if (!m) return s;
  const [, attrs, inner] = m;
  if (!/\bid\s*=\s*["']stage["']/i.test(attrs)) return s;
  if (/\b(?:data-clip-id|class|style)\s*=/i.test(attrs)) return s;
  let depth = 1;
  const tagRe = /<(\/?)div\b[^>]*>/gi;
  let tok: RegExpExecArray | null;
  while ((tok = tagRe.exec(inner)) !== null) {
    if (tok[1]) {
      depth -= 1;
      if (depth === 0) return s;
    } else {
      depth += 1;
    }
  }
  return depth === 1 ? inner.trim() : s;
}
