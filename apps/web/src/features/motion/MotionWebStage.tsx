import { useEffect, useMemo, useRef, useState } from "react";
import { useI18n } from "../../i18n/I18nProvider.tsx";
import type { MessageKey } from "../../i18n/types.ts";
import {
  isHexDark,
  normalizeHexColor,
  type MotionWebClipComputedStyle,
  type MotionWebClipInfo,
  type MotionWebClipOverride,
  type MotionWebDoc,
  type MotionWebEnterEffect,
  type MotionWebExitEffect,
  type MotionWebLoopEffect,
  type MotionWebMediaBinding,
} from "./motionWebDoc.ts";
import { useResolvedMotionApiAssets } from "./motionWebApiAssets.ts";
import { buildWebMotionSrcdoc } from "./motionWebSrcdoc.ts";

type CornerHandle = "nw" | "ne" | "sw" | "se";
type EdgeHandle = "n" | "s" | "e" | "w";

export interface MotionWebMeasuredRect {
  x: number;
  y: number;
  w: number;
  h: number;
  baseW?: number;
  baseH?: number;
  rotation?: number;
  pivotX?: number;
  pivotY?: number;
  active: boolean;
}

export interface MotionWebStageProps {
  web: MotionWebDoc;
  duration: number;
  fps: number;
  time: number;
  playing: boolean;
  disabled: boolean;
  readOnly?: boolean;
  clips: MotionWebClipInfo[];
  mediaBindings: MotionWebMediaBinding[];
  localFonts?: string[];
  selectedIds: string[];
  hoveredId: string | null;
  onSelectIds: (ids: string[]) => void;
  onHover: (id: string | null) => void;
  onPatchClip: (id: string, patch: Partial<MotionWebClipOverride>, coalesceTag?: string) => void;
  onPatchClips: (
    patches: Array<{ id: string; patch: Partial<MotionWebClipOverride> }>,
    coalesceTag?: string,
  ) => void;
  onDuplicateClip: (id: string) => void;
  onDeleteClips: (ids: string[]) => void;
  onUpdateNestedText: (clipId: string, childPath: number[], nextText: string) => void;
  onComputedStylesChange?: (styles: Record<string, MotionWebClipComputedStyle>) => void;
  onInlineEditingChange?: (editing: boolean) => void;
  onScriptErrorChange?: (error: string | null) => void;
}

interface InlineEditTarget {
  clipId: string;
  childPath: number[] | null;
  rect: { x: number; y: number; w: number; h: number };
  computed: MotionWebClipComputedStyle;
  origText: string;
  rotation?: number;
}

interface StageDragState {
  mode: "move" | "group-move" | "scale" | "resize-edge" | "rotate" | "marquee";
  corner?: CornerHandle;
  edge?: EdgeHandle;
  clipId: string;
  startClientX: number;
  startClientY: number;
  startStageX: number;
  startStageY: number;
  stageWidthPx: number;
  stageHeightPx: number;
  origDx: number;
  origDy: number;
  origScale: number;
  origRotation: number;
  visualRotation: number;
  origBaseW: number;
  origBaseH: number;
  origRect: MotionWebMeasuredRect;
  centerX: number;
  centerY: number;
  pivotX: number;
  pivotY: number;
  anchorX: number;
  anchorY: number;
  hasMeasuredAnchor?: boolean;
  startVecX: number;
  startVecY: number;
  startDist: number;
  startAngleDeg: number;
  moved: boolean;
  clickSelectClipId?: string;
  origSelectedIds?: string[];
  groupOrig?: Array<{ id: string; dx: number; dy: number }>;
  pendingPatches?: Array<{ id: string; patch: Partial<MotionWebClipOverride> }>;
  pendingTag?: string;
}

const QUICK_ENTER_OPTIONS: ReadonlyArray<{ value: MotionWebEnterEffect; labelKey: MessageKey }> = [
  { value: "none", labelKey: "motion.el.anim.none" },
  { value: "fade", labelKey: "motion.el.anim.fade" },
  { value: "slide-up", labelKey: "motion.el.anim.slideUp" },
  { value: "slide-down", labelKey: "motion.el.anim.slideDown" },
  { value: "slide-left", labelKey: "motion.el.anim.slideLeft" },
  { value: "slide-right", labelKey: "motion.el.anim.slideRight" },
  { value: "wipe-up", labelKey: "motion.el.enter.wipeUp" },
  { value: "wipe-left", labelKey: "motion.el.enter.wipeLeft" },
  { value: "scale", labelKey: "motion.el.anim.scale" },
  { value: "pop", labelKey: "motion.el.anim.pop" },
  { value: "blur-in", labelKey: "motion.el.enter.blurIn" },
  { value: "word-pop", labelKey: "motion.el.enter.wordPop" },
  { value: "flip-3d", labelKey: "motion.el.enter.flip3d" },
  { value: "zoom-in", labelKey: "motion.el.enter.zoomIn" },
  { value: "typewriter", labelKey: "motion.el.anim.typewriter" },
];

const QUICK_EXIT_OPTIONS: ReadonlyArray<{ value: MotionWebExitEffect; labelKey: MessageKey }> = [
  { value: "none", labelKey: "motion.el.exit.none" },
  { value: "fade", labelKey: "motion.el.exit.fade" },
  { value: "slide-up", labelKey: "motion.el.exit.slideUp" },
  { value: "slide-down", labelKey: "motion.el.exit.slideDown" },
  { value: "slide-left", labelKey: "motion.el.exit.slideLeft" },
  { value: "slide-right", labelKey: "motion.el.exit.slideRight" },
  { value: "scale", labelKey: "motion.el.exit.scale" },
  { value: "wipe", labelKey: "motion.el.exit.wipe" },
  { value: "blur-out", labelKey: "motion.el.exit.blurOut" },
];

const QUICK_LOOP_OPTIONS: ReadonlyArray<{ value: MotionWebLoopEffect; labelKey: MessageKey }> = [
  { value: "none", labelKey: "motion.el.loop.none" },
  { value: "float", labelKey: "motion.el.loop.float" },
  { value: "pulse", labelKey: "motion.el.loop.pulse" },
  { value: "breathe", labelKey: "motion.el.loop.breathe" },
  { value: "sway", labelKey: "motion.el.loop.sway" },
  { value: "shimmer", labelKey: "motion.el.loop.shimmer" },
];

function clamp(v: number, lo: number, hi: number): number {
  if (!Number.isFinite(v)) return lo;
  return Math.max(lo, Math.min(hi, v));
}

function normalizeDeg(deg: number): number {
  let d = ((deg + 180) % 360 + 360) % 360 - 180;
  if (d === -180) d = 180;
  return d;
}

function getRotatedResizeCursor(baseAngleDeg: number, rotationDeg: number): string {
  const norm = (((baseAngleDeg + rotationDeg) % 180) + 180) % 180;
  if (norm < 22.5 || norm >= 157.5) return "ew-resize";
  if (norm < 67.5) return "nwse-resize";
  if (norm < 112.5) return "ns-resize";
  return "nesw-resize";
}

const HANDLE_BASE_ANGLE: Record<CornerHandle | EdgeHandle, number> = {
  e: 0,
  w: 0,
  se: 45,
  nw: 45,
  s: 90,
  n: 90,
  sw: 135,
  ne: 135,
};

export function MotionWebStage({
  web,
  duration,
  fps,
  time,
  playing,
  disabled,
  readOnly = false,
  clips,
  mediaBindings,
  localFonts = [],
  selectedIds,
  hoveredId,
  onSelectIds,
  onHover,
  onPatchClip,
  onPatchClips,
  onDuplicateClip,
  onDeleteClips,
  onUpdateNestedText,
  onComputedStylesChange,
  onInlineEditingChange,
  onScriptErrorChange,
}: MotionWebStageProps) {
  const { t, locale } = useI18n();
  const iframeRef = useRef<HTMLIFrameElement | null>(null);
  const overlayRef = useRef<HTMLDivElement | null>(null);
  const inlineInputRef = useRef<HTMLTextAreaElement | null>(null);
  const dragRef = useRef<StageDragState | null>(null);
  const dragRafRef = useRef<number | null>(null);
  const dragQueuedPatchesRef = useRef<Array<{ id: string; patch: Partial<MotionWebClipOverride> }> | null>(null);
  const cancellingInlineRef = useRef(false);

  const [rects, setRects] = useState<Record<string, MotionWebMeasuredRect>>({});
  const [computedStyles, setComputedStyles] = useState<Record<string, MotionWebClipComputedStyle>>({});
  const [stageWidthPx, setStageWidthPx] = useState(960);
  const [isDragging, setIsDragging] = useState(false);
  const [liveBadge, setLiveBadge] = useState<string | null>(null);
  const [marquee, setMarquee] = useState<{ x: number; y: number; w: number; h: number } | null>(null);
  const [editTarget, setEditTarget] = useState<InlineEditTarget | null>(null);
  const [inlineDraft, setInlineDraft] = useState("");
  const [moreMenuOpen, setMoreMenuOpen] = useState(false);
  const [scriptError, setScriptError] = useState<string | null>(null);
  const [snapGuides, setSnapGuides] = useState<{
    x: number | null;
    y: number | null;
    label: string | null;
  }>({ x: null, y: null, label: null });

  const bw = web.baseWidth || 1920;
  const bh = web.baseHeight || 1080;
  const stageScale = stageWidthPx / bw;

  const { resolvedWeb, resolvedBindings, iframeBlobs } = useResolvedMotionApiAssets(web, mediaBindings);
  const renderWeb = resolvedWeb ?? web;

  const latestRef = useRef({
    web,
    duration,
    fps,
    time,
    playing,
    iframeBlobs,
    onComputedStylesChange,
    onScriptErrorChange,
  });
  latestRef.current = {
    web,
    duration,
    fps,
    time,
    playing,
    iframeBlobs,
    onComputedStylesChange,
    onScriptErrorChange,
  };

  const mediaSignature = useMemo(
    () => JSON.stringify(resolvedBindings.map((m) => [m.id, m.kind, m.src])),
    [resolvedBindings],
  );

  const srcdoc = useMemo(() => {
    const cur = latestRef.current;
    return buildWebMotionSrcdoc({
      web: renderWeb,
      duration: cur.duration,
      fps: cur.fps,
      initialTime: cur.time,
      mediaBindings: resolvedBindings,
      interactive: true,
      exportMode: false,
      locale,
    });
  }, [renderWeb.baseWidth, renderWeb.baseHeight, renderWeb.html, renderWeb.css, renderWeb.script, mediaSignature, locale]);

  const postToIframe = (payload: Record<string, unknown>) => {
    try {
      iframeRef.current?.contentWindow?.postMessage(payload, "*");
    } catch {
    }
  };

  const queueTransientIframePatches = (
    patches: Array<{ id: string; patch: Partial<MotionWebClipOverride> }>,
    coalesceTag: string,
  ) => {
    if (dragRef.current) {
      dragRef.current.pendingPatches = patches;
      dragRef.current.pendingTag = coalesceTag;
    }
    dragQueuedPatchesRef.current = patches;
    if (dragRafRef.current === null) {
      dragRafRef.current = requestAnimationFrame(() => {
        dragRafRef.current = null;
        const queued = dragQueuedPatchesRef.current;
        dragQueuedPatchesRef.current = null;
        if (queued && queued.length > 0) {
          postToIframe({ type: "od:patch-clip", patches: queued });
        }
      });
    }
  };

  const restoreHiddenDom = () => {
    postToIframe({ type: "od:edit-show" });
  };

  const themeSig = useMemo(() => JSON.stringify(web.theme), [web.theme]);
  useEffect(() => {
    if (Object.keys(iframeBlobs).length > 0) {
      postToIframe({ type: "od:blobs", blobs: iframeBlobs });
    }
  }, [iframeBlobs]);

  useEffect(() => {
    postToIframe({ type: "od:theme", theme: web.theme });
  }, [themeSig]);

  const overridesSig = useMemo(() => JSON.stringify(web.overrides ?? {}), [web.overrides]);
  useEffect(() => {
    postToIframe({ type: "od:overrides", overrides: web.overrides ?? {} });
  }, [overridesSig]);

  useEffect(() => {
    postToIframe({
      type: "od:seek",
      t: time,
      playing,
      duration,
      measure: !playing,
    });
  }, [time, playing, duration]);

  useEffect(() => {
    setScriptError(null);
    latestRef.current.onScriptErrorChange?.(null);
  }, [srcdoc]);

  useEffect(() => {
    const onMessage = (ev: MessageEvent) => {
      if (ev.source !== iframeRef.current?.contentWindow) return;
      const msg = ev.data;
      if (!msg || typeof msg !== "object") return;
      if (msg.type === "od:script-error" && typeof msg.message === "string" && msg.message.trim()) {
        const cleaned = msg.message.trim();
        setScriptError(cleaned);
        latestRef.current.onScriptErrorChange?.(cleaned);
        return;
      }
      if (msg.type === "od:layout-partial") {
        if (msg.rects && typeof msg.rects === "object") {
          const partialRects = msg.rects as Record<string, MotionWebMeasuredRect>;
          setRects((prev) => ({ ...prev, ...partialRects }));
        }
        if (msg.computed && typeof msg.computed === "object") {
          const partialComputed = msg.computed as Record<string, MotionWebClipComputedStyle>;
          setComputedStyles((prev) => {
            const merged = { ...prev, ...partialComputed };
            latestRef.current.onComputedStylesChange?.(merged);
            return merged;
          });
        }
        return;
      }
      if (msg.type !== "od:layout") return;
      if (msg.rects && typeof msg.rects === "object") {
        setRects(msg.rects as Record<string, MotionWebMeasuredRect>);
      }
      if (msg.computed && typeof msg.computed === "object") {
        const nextComputed = msg.computed as Record<string, MotionWebClipComputedStyle>;
        setComputedStyles(nextComputed);
        latestRef.current.onComputedStylesChange?.(nextComputed);
      }
    };
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, []);

  useEffect(() => {
    const node = overlayRef.current;
    if (!node) return;
    const measure = () => {
      const w = node.getBoundingClientRect().width;
      if (w > 20) setStageWidthPx(w);
    };
    measure();
    if (typeof ResizeObserver !== "undefined") {
      const ro = new ResizeObserver(measure);
      ro.observe(node);
      return () => ro.disconnect();
    }
    return undefined;
  }, []);

  const editBlocked = disabled || readOnly;
  const singleSelectedId = selectedIds.length === 1 ? selectedIds[0] : null;
  useEffect(() => {
    if (playing || editBlocked) {
      dragRef.current = null;
      setIsDragging(false);
      setLiveBadge(null);
      setMarquee(null);
      setSnapGuides({ x: null, y: null, label: null });
    }
    if (playing || editBlocked || (editTarget && editTarget.clipId !== singleSelectedId)) {
      restoreHiddenDom();
      setEditTarget(null);
    }
    setMoreMenuOpen(false);
  }, [playing, editBlocked, singleSelectedId, editTarget]);

  useEffect(() => {
    onInlineEditingChange?.(Boolean(editTarget));
  }, [editTarget, onInlineEditingChange]);

  useEffect(() => {
    return () => {
      if (dragRafRef.current !== null) {
        cancelAnimationFrame(dragRafRef.current);
        dragRafRef.current = null;
      }
      restoreHiddenDom();
      onInlineEditingChange?.(false);
    };
  }, [onInlineEditingChange]);

  useEffect(() => {
    if (!editTarget) return;
    const timer = window.setTimeout(() => {
      inlineInputRef.current?.focus();
      inlineInputRef.current?.select();
    }, 0);
    return () => window.clearTimeout(timer);
  }, [editTarget]);

  const clipById = useMemo(() => {
    const map = new Map<string, MotionWebClipInfo>();
    for (const c of clips) map.set(c.id, c);
    return map;
  }, [clips]);

  const getEffectiveZIndex = (clip: MotionWebClipInfo): number => {
    if (clip.hasExplicitZIndex) return clip.zIndex;
    const measuredZ = computedStyles[clip.id]?.zIndex;
    return typeof measuredZ === "number" && Number.isFinite(measuredZ) ? measuredZ : clip.zIndex;
  };

  const selectedSet = useMemo(() => new Set(selectedIds), [selectedIds]);
  const selectedClips = useMemo(
    () => clips.filter((c) => selectedSet.has(c.id) && !c.hidden),
    [clips, selectedSet],
  );
  const singleSelectedClip = selectedClips.length === 1 ? selectedClips[0] : null;

  const hitOrderClips = useMemo(() => {
    return [...clips]
      .filter((c) => !c.hidden && !c.locked)
      .sort((a, b) => getEffectiveZIndex(b) - getEffectiveZIndex(a) || b.orderIndex - a.orderIndex);
  }, [clips, computedStyles]);

  const isPointInClipRect = (clip: MotionWebClipInfo, sx: number, sy: number, pad = 6): boolean => {
    const r = rects[clip.id];
    if (!r || !r.active || r.w < 2 || r.h < 2) return false;
    const cx = r.x + r.w * 0.5;
    const cy = r.y + r.h * 0.5;
    const rot = r.rotation ?? clip.rotation ?? 0;
    const rad = (-rot * Math.PI) / 180;
    const dx = sx - cx;
    const dy = sy - cy;
    const lx = rot ? dx * Math.cos(rad) - dy * Math.sin(rad) : dx;
    const ly = rot ? dx * Math.sin(rad) + dy * Math.cos(rad) : dy;
    return Math.abs(lx) <= r.w * 0.5 + pad && Math.abs(ly) <= r.h * 0.5 + pad;
  };

  const hitTestAtStagePoint = (sx: number, sy: number): MotionWebClipInfo | null => {
    const stageArea = bw * bh;
    const hits: Array<{ clip: MotionWebClipInfo; area: number; isBackdrop: boolean }> = [];
    for (const clip of hitOrderClips) {
      if (!isPointInClipRect(clip, sx, sy, 6)) continue;
      const r = rects[clip.id];
      const area = r.w * r.h;
      hits.push({
        clip,
        area,
        isBackdrop: area >= stageArea * 0.85,
      });
    }
    if (hits.length === 0) return null;
    const foreground = hits.find((h) => !h.isBackdrop);
    if (foreground) return foreground.clip;
    return hits[0].clip;
  };

  const toStageCoords = (event: React.PointerEvent<HTMLElement> | React.MouseEvent<HTMLElement>) => {
    const box = overlayRef.current?.getBoundingClientRect();
    if (!box || box.width <= 0 || box.height <= 0) {
      return { sx: 0, sy: 0, width: 960, height: 540 };
    }
    return {
      sx: ((event.clientX - box.left) / box.width) * bw,
      sy: ((event.clientY - box.top) / box.height) * bh,
      width: box.width,
      height: box.height,
    };
  };

  const commitInlineEdit = () => {
    restoreHiddenDom();
    if (cancellingInlineRef.current) {
      cancellingInlineRef.current = false;
      setEditTarget(null);
      return;
    }
    if (!editTarget) return;
    const target = editTarget;
    const clip = clipById.get(target.clipId);
    setEditTarget(null);
    if (!clip || clip.locked) return;
    if (target.childPath === null) {
      if (!inlineDraft.trim()) {
        onDeleteClips([clip.id]);
        return;
      }
      if (inlineDraft !== clip.text) {
        onPatchClip(clip.id, { text: inlineDraft });
      }
    } else if (inlineDraft !== target.origText) {
      onUpdateNestedText(target.clipId, target.childPath, inlineDraft);
    }
  };

  const beginTopLevelInlineEdit = (clip: MotionWebClipInfo) => {
    if (editBlocked || playing || clip.locked || !clip.isTextEditable) return;
    const r = rects[clip.id];
    if (!r || !r.active) return;
    cancellingInlineRef.current = false;
    postToIframe({ type: "od:edit-hide", clipId: clip.id });
    setInlineDraft(clip.text);
    setEditTarget({
      clipId: clip.id,
      childPath: null,
      rect: { x: r.x, y: r.y, w: r.w, h: r.h },
      computed: computedStyles[clip.id] ?? {},
      origText: clip.text,
      rotation: r.rotation ?? clip.rotation ?? 0,
    });
  };

  const handleOverlayPointerMove = (event: React.PointerEvent<HTMLDivElement>) => {
    const drag = dragRef.current;
    if (drag) {
      const movePx = Math.hypot(
        event.clientX - drag.startClientX,
        event.clientY - drag.startClientY,
      );
      if (!drag.moved && drag.mode !== "scale" && drag.mode !== "resize-edge" && drag.mode !== "rotate" && movePx < 4) {
        return;
      }
      if (!drag.moved) {
        drag.moved = true;
        setIsDragging(true);
      }

      const { sx, sy } = toStageCoords(event);

      if (drag.mode === "marquee") {
        const x = Math.min(drag.startStageX, sx);
        const y = Math.min(drag.startStageY, sy);
        const w = Math.abs(sx - drag.startStageX);
        const h = Math.abs(sy - drag.startStageY);
        setMarquee({ x, y, w, h });
        const stageArea = bw * bh;
        const matched: string[] = [];
        for (const clip of hitOrderClips) {
          const r = rects[clip.id];
          if (!r || !r.active || r.w < 2 || r.h < 2) continue;
          if (r.w * r.h >= stageArea * 0.85) continue;
          const rot = r.rotation ?? clip.rotation ?? 0;
          const cx = r.x + r.w * 0.5;
          const cy = r.y + r.h * 0.5;
          const rad = (rot * Math.PI) / 180;
          const halfW = rot
            ? (Math.abs(r.w * Math.cos(rad)) + Math.abs(r.h * Math.sin(rad))) * 0.5
            : r.w * 0.5;
          const halfH = rot
            ? (Math.abs(r.w * Math.sin(rad)) + Math.abs(r.h * Math.cos(rad))) * 0.5
            : r.h * 0.5;
          const overlaps =
            cx - halfW < x + w && cx + halfW > x && cy - halfH < y + h && cy + halfH > y;
          if (overlaps) matched.push(clip.id);
        }
        const unionIds =
          drag.origSelectedIds && drag.origSelectedIds.length > 0
            ? Array.from(new Set([...drag.origSelectedIds, ...matched]))
            : matched;
        onSelectIds(unionIds);
        return;
      }

      const deltaX = ((event.clientX - drag.startClientX) / Math.max(1, drag.stageWidthPx)) * bw;
      const deltaY = ((event.clientY - drag.startClientY) / Math.max(1, drag.stageHeightPx)) * bh;

      if (drag.mode === "group-move" && drag.groupOrig?.length) {
        setSnapGuides({ x: null, y: null, label: null });
        setLiveBadge(`${Math.round(deltaX) >= 0 ? "+" : ""}${Math.round(deltaX)}, ${Math.round(deltaY) >= 0 ? "+" : ""}${Math.round(deltaY)}`);
        queueTransientIframePatches(
          drag.groupOrig.map((item) => ({
            id: item.id,
            patch: {
              dx: Math.round(item.dx + deltaX),
              dy: Math.round(item.dy + deltaY),
            },
          })),
          `web-group-drag:${drag.groupOrig.map((i) => i.id).join(",")}`,
        );
        return;
      }

      if (drag.mode === "move") {
        let nextDx = drag.origDx + deltaX;
        let nextDy = drag.origDy + deltaY;
        let guideX: number | null = null;
        let guideY: number | null = null;
        let snapLabel: string | null = null;

        if (!event.altKey) {
          const threshold = 16;
          const curCenterX = drag.origRect.x + drag.origRect.w * 0.5 + deltaX;
          const curCenterY = drag.origRect.y + drag.origRect.h * 0.5 + deltaY;
          const snapRad = (drag.visualRotation * Math.PI) / 180;
          const halfW =
            (Math.abs(drag.origRect.w * Math.cos(snapRad)) +
              Math.abs(drag.origRect.h * Math.sin(snapRad))) *
            0.5;
          const halfH =
            (Math.abs(drag.origRect.w * Math.sin(snapRad)) +
              Math.abs(drag.origRect.h * Math.cos(snapRad))) *
            0.5;
          const curLeft = curCenterX - halfW;
          const curRight = curCenterX + halfW;
          const curTop = curCenterY - halfH;
          const curBottom = curCenterY + halfH;

          const xTargets = [0, 96, bw * 0.5, bw - 96, bw];
          const yTargets = [0, 44, bh * 0.5, bh - 44, bh];

          let bestX = threshold + 1;
          for (const target of xTargets) {
            for (const [edgeVal, isCenter] of [
              [curLeft, false],
              [curCenterX, true],
              [curRight, false],
            ] as const) {
              const dist = Math.abs(edgeVal - target);
              if (dist < bestX) {
                bestX = dist;
                nextDx = drag.origDx + deltaX + (target - edgeVal);
                guideX = target;
                if (isCenter && Math.abs(target - bw * 0.5) < 1) {
                  snapLabel = t("motion.align.snapCenterX");
                }
              }
            }
          }

          let bestY = threshold + 1;
          for (const target of yTargets) {
            for (const [edgeVal, isCenter] of [
              [curTop, false],
              [curCenterY, true],
              [curBottom, false],
            ] as const) {
              const dist = Math.abs(edgeVal - target);
              if (dist < bestY) {
                bestY = dist;
                nextDy = drag.origDy + deltaY + (target - edgeVal);
                guideY = target;
                if (isCenter && Math.abs(target - bh * 0.5) < 1) {
                  snapLabel = snapLabel || t("motion.align.snapCenterY");
                }
              }
            }
          }

          if ((guideX !== null || guideY !== null) && !snapLabel) {
            snapLabel = t("motion.align.snapEdge");
          }
        }

        setSnapGuides({ x: guideX, y: guideY, label: snapLabel });
        setLiveBadge(null);
        queueTransientIframePatches(
          [
            {
              id: drag.clipId,
              patch: {
                dx: Math.round(nextDx),
                dy: Math.round(nextDy),
              },
            },
          ],
          `web-drag:${drag.clipId}`,
        );
        return;
      }

      if (drag.mode === "scale") {
        setSnapGuides({ x: null, y: null, label: null });
        if (event.altKey) {
          const curDist = Math.max(12, Math.hypot(sx - drag.centerX, sy - drag.centerY));
          const ratio = curDist / Math.max(12, drag.startDist);
          const nextScale = Number(clamp(drag.origScale * ratio, 0.12, 4.5).toFixed(3));
          const k = nextScale / Math.max(0.01, drag.origScale);
          const nextDx = drag.origDx + (drag.centerX - drag.pivotX) * (1 - k);
          const nextDy = drag.origDy + (drag.centerY - drag.pivotY) * (1 - k);
          setLiveBadge(`${Math.round(nextScale * 100)}%`);
          queueTransientIframePatches(
            [
              {
                id: drag.clipId,
                patch: { scale: nextScale, dx: Math.round(nextDx), dy: Math.round(nextDy) },
              },
            ],
            `web-scale:${drag.clipId}`,
          );
        } else {
          const diagLen = Math.max(16, Math.hypot(drag.startVecX, drag.startVecY));
          const proj =
            ((sx - drag.anchorX) * drag.startVecX + (sy - drag.anchorY) * drag.startVecY) / diagLen;
          const rawRatio = proj / diagLen;
          const nextScale = Number(clamp(drag.origScale * rawRatio, 0.12, 4.5).toFixed(3));
          const k = nextScale / Math.max(0.01, drag.origScale);
          const nextDx = drag.origDx + (drag.anchorX - drag.pivotX) * (1 - k);
          const nextDy = drag.origDy + (drag.anchorY - drag.pivotY) * (1 - k);
          setLiveBadge(`${Math.round(nextScale * 100)}%`);
          queueTransientIframePatches(
            [
              {
                id: drag.clipId,
                patch: {
                  scale: nextScale,
                  dx: Math.round(nextDx),
                  dy: Math.round(nextDy),
                },
              },
            ],
            `web-scale:${drag.clipId}`,
          );
        }
        return;
      }

      if (drag.mode === "resize-edge" && drag.edge) {
        setSnapGuides({ x: null, y: null, label: null });
        const sc = Math.max(0.1, drag.origScale);
        const rad = (drag.visualRotation * Math.PI) / 180;
        const cosT = Math.cos(rad);
        const sinT = Math.sin(rad);
        if (drag.edge === "e" || drag.edge === "w") {
          const localDeltaX = deltaX * cosT + deltaY * sinT;
          const dwStage = drag.edge === "e" ? localDeltaX : -localDeltaX;
          const nextW = Math.round(clamp(drag.origBaseW + dwStage / sc, 48, bw * 1.5));
          const appliedDw = nextW - drag.origBaseW;
          const sign = drag.edge === "e" ? 1 : -1;
          const nextDx = drag.origDx - appliedDw * 0.5 + sign * appliedDw * sc * 0.5 * cosT;
          const nextDy = drag.origDy + sign * appliedDw * sc * 0.5 * sinT;
          setLiveBadge(`${Math.round(nextW * sc)} × ${Math.round(drag.origBaseH * sc)}`);
          queueTransientIframePatches(
            [
              {
                id: drag.clipId,
                patch: { width: nextW, dx: Math.round(nextDx), dy: Math.round(nextDy) },
              },
            ],
            `web-resize-w:${drag.clipId}`,
          );
        } else {
          const localDeltaY = -deltaX * sinT + deltaY * cosT;
          const dhStage = drag.edge === "s" ? localDeltaY : -localDeltaY;
          const nextH = Math.round(clamp(drag.origBaseH + dhStage / sc, 24, bh * 1.5));
          const appliedDh = nextH - drag.origBaseH;
          const sign = drag.edge === "s" ? 1 : -1;
          const nextDx = drag.origDx + sign * appliedDh * sc * 0.5 * -sinT;
          const nextDy = drag.origDy - appliedDh * 0.5 + sign * appliedDh * sc * 0.5 * cosT;
          setLiveBadge(`${Math.round(drag.origBaseW * sc)} × ${Math.round(nextH * sc)}`);
          queueTransientIframePatches(
            [
              {
                id: drag.clipId,
                patch: { height: nextH, dx: Math.round(nextDx), dy: Math.round(nextDy) },
              },
            ],
            `web-resize-h:${drag.clipId}`,
          );
        }
        return;
      }

      if (drag.mode === "rotate") {
        setSnapGuides({ x: null, y: null, label: null });
        const curAngle = (Math.atan2(sy - drag.centerY, sx - drag.centerX) * 180) / Math.PI;
        const baseCssRot = normalizeDeg(drag.visualRotation - drag.origRotation);
        let visualRot = normalizeDeg(drag.visualRotation + (curAngle - drag.startAngleDeg));
        if (event.shiftKey) {
          visualRot = normalizeDeg(Math.round(visualRot / 15) * 15);
        } else {
          const snapTargets =
            Math.abs(baseCssRot) > 3 ? [0, 90, -90, 180, -180, baseCssRot] : [0, 90, -90, 180, -180];
          for (const snap of snapTargets) {
            if (Math.abs(normalizeDeg(visualRot - snap)) <= 3) {
              visualRot = snap === -180 ? 180 : snap;
              break;
            }
          }
        }
        const nextRot = Math.round(normalizeDeg(visualRot - baseCssRot) * 10) / 10;
        const deltaRad = ((nextRot - drag.origRotation) * Math.PI) / 180;
        const rx = drag.centerX - drag.pivotX;
        const ry = drag.centerY - drag.pivotY;
        const patch: Partial<MotionWebClipOverride> = { rotation: nextRot };
        if (Math.hypot(rx, ry) > 0.5) {
          const cosD = Math.cos(deltaRad);
          const sinD = Math.sin(deltaRad);
          const rotRx = rx * cosD - ry * sinD;
          const rotRy = rx * sinD + ry * cosD;
          patch.dx = Math.round(drag.origDx + (rx - rotRx));
          patch.dy = Math.round(drag.origDy + (ry - rotRy));
        }
        setLiveBadge(`${Math.round(visualRot)}°`);
        queueTransientIframePatches(
          [{ id: drag.clipId, patch }],
          `web-rotate:${drag.clipId}`,
        );
      }
      return;
    }

    if (playing || disabled || editTarget) {
      if (hoveredId) onHover(null);
      return;
    }
    const { sx, sy } = toStageCoords(event);
    const hit = hitTestAtStagePoint(sx, sy);
    const nextHover = hit?.id ?? null;
    if (nextHover !== hoveredId) onHover(nextHover);
  };

  const handleOverlayPointerDown = (event: React.PointerEvent<HTMLDivElement>) => {
    if (playing || disabled || event.button !== 0) return;
    if (editTarget) commitInlineEdit();
    if (
      document.activeElement instanceof HTMLElement &&
      document.activeElement !== document.body &&
      !event.currentTarget.contains(document.activeElement)
    ) {
      document.activeElement.blur();
    }

    const { sx, sy, width, height } = toStageCoords(event);
    const hit = hitTestAtStagePoint(sx, sy);

    if (readOnly) {
      if (!hit) {
        if (!event.shiftKey) onSelectIds([]);
        return;
      }
      event.preventDefault();
      if (event.shiftKey) {
        const next = selectedSet.has(hit.id)
          ? selectedIds.filter((id) => id !== hit.id)
          : [...selectedIds, hit.id];
        onSelectIds(next);
      } else {
        onSelectIds([hit.id]);
      }
      return;
    }

    if (!hit) {
      const priorSelection = event.shiftKey ? [...selectedIds] : [];
      if (!event.shiftKey) onSelectIds([]);
      try {
        event.currentTarget.setPointerCapture(event.pointerId);
      } catch {}
      dragRef.current = {
        mode: "marquee",
        clipId: "",
        startClientX: event.clientX,
        startClientY: event.clientY,
        startStageX: sx,
        startStageY: sy,
        stageWidthPx: width,
        stageHeightPx: height,
        origDx: 0,
        origDy: 0,
        origScale: 1,
        origRotation: 0,
        visualRotation: 0,
        origBaseW: 0,
        origBaseH: 0,
        origRect: { x: 0, y: 0, w: 0, h: 0, active: false },
        centerX: 0,
        centerY: 0,
        pivotX: 0,
        pivotY: 0,
        anchorX: 0,
        anchorY: 0,
        startVecX: 0,
        startVecY: 0,
        startDist: 1,
        startAngleDeg: 0,
        moved: false,
        origSelectedIds: priorSelection,
      };
      return;
    }

    if (event.shiftKey) {
      event.preventDefault();
      const next = selectedSet.has(hit.id)
        ? selectedIds.filter((id) => id !== hit.id)
        : [...selectedIds, hit.id];
      onSelectIds(next);
      return;
    }

    const hitRect = rects[hit.id] ?? { x: 0, y: 0, w: 200, h: 80, active: true };
    event.preventDefault();

    if (selectedClips.length > 1 && selectedSet.has(hit.id)) {
      const unlockedGroup = selectedClips
        .filter((c) => !c.locked)
        .map((c) => ({ id: c.id, dx: c.dx, dy: c.dy }));
      try {
        event.currentTarget.setPointerCapture(event.pointerId);
      } catch {}
      dragRef.current = {
        mode: "group-move",
        clipId: hit.id,
        startClientX: event.clientX,
        startClientY: event.clientY,
        startStageX: sx,
        startStageY: sy,
        stageWidthPx: width,
        stageHeightPx: height,
        origDx: hit.dx,
        origDy: hit.dy,
        origScale: hit.scale,
        origRotation: hit.rotation,
        visualRotation: hitRect.rotation ?? hit.rotation ?? 0,
        origBaseW: hitRect.baseW ?? hitRect.w,
        origBaseH: hitRect.baseH ?? hitRect.h,
        origRect: hitRect,
        centerX: hitRect.x + hitRect.w * 0.5,
        centerY: hitRect.y + hitRect.h * 0.5,
        pivotX: hitRect.pivotX ?? hitRect.x + hitRect.w * 0.5,
        pivotY: hitRect.pivotY ?? hitRect.y + hitRect.h * 0.5,
        anchorX: hitRect.x,
        anchorY: hitRect.y,
        startVecX: 1,
        startVecY: 1,
        startDist: 100,
        startAngleDeg: 0,
        moved: false,
        groupOrig: unlockedGroup,
      };
      return;
    }

    let targetClip = hit;
    let clickSelectClipId: string | undefined;
    if (
      singleSelectedClip &&
      !singleSelectedClip.locked &&
      singleSelectedClip.id !== hit.id &&
      isPointInClipRect(singleSelectedClip, sx, sy, 4)
    ) {
      targetClip = singleSelectedClip;
      clickSelectClipId = hit.id;
    } else {
      onSelectIds([hit.id]);
    }
    if (targetClip.locked) return;
    const targetRect = rects[targetClip.id] ?? hitRect;
    try {
      event.currentTarget.setPointerCapture(event.pointerId);
    } catch {}
    dragRef.current = {
      mode: "move",
      clipId: targetClip.id,
      startClientX: event.clientX,
      startClientY: event.clientY,
      startStageX: sx,
      startStageY: sy,
      stageWidthPx: width,
      stageHeightPx: height,
      origDx: targetClip.dx,
      origDy: targetClip.dy,
      origScale: targetClip.scale,
      origRotation: targetClip.rotation,
      visualRotation: targetRect.rotation ?? targetClip.rotation ?? 0,
      origBaseW: targetRect.baseW ?? targetRect.w,
      origBaseH: targetRect.baseH ?? targetRect.h,
      origRect: targetRect,
      centerX: targetRect.x + targetRect.w * 0.5,
      centerY: targetRect.y + targetRect.h * 0.5,
      pivotX: targetRect.pivotX ?? targetRect.x + targetRect.w * 0.5,
      pivotY: targetRect.pivotY ?? targetRect.y + targetRect.h * 0.5,
      anchorX: targetRect.x,
      anchorY: targetRect.y,
      startVecX: 1,
      startVecY: 1,
      startDist: 100,
      startAngleDeg: 0,
      moved: false,
      clickSelectClipId,
    };
  };

  const handleOverlayPointerUp = (event: React.PointerEvent<HTMLDivElement>) => {
    const drag = dragRef.current;
    if (!drag) return;
    dragRef.current = null;
    if (dragRafRef.current !== null) {
      cancelAnimationFrame(dragRafRef.current);
      dragRafRef.current = null;
    }
    dragQueuedPatchesRef.current = null;
    setIsDragging(false);
    setLiveBadge(null);
    setMarquee(null);
    setSnapGuides({ x: null, y: null, label: null });
    try {
      if (event.currentTarget.hasPointerCapture(event.pointerId)) {
        event.currentTarget.releasePointerCapture(event.pointerId);
      }
    } catch {}
    const cancelled = event.type === "pointercancel";
    if (cancelled) {
      postToIframe({ type: "od:overrides", overrides: latestRef.current.web.overrides ?? {} });
      return;
    }
    if (drag.pendingPatches && drag.pendingPatches.length > 0) {
      if (drag.pendingPatches.length === 1) {
        onPatchClip(drag.pendingPatches[0].id, drag.pendingPatches[0].patch, drag.pendingTag);
      } else {
        onPatchClips(drag.pendingPatches, drag.pendingTag);
      }
      return;
    }
    if (!drag.moved && drag.clickSelectClipId) {
      onSelectIds([drag.clickSelectClipId]);
    } else if (drag.mode === "group-move" && !drag.moved) {
      onSelectIds([drag.clipId]);
    }
  };

  const handleOverlayDoubleClick = (event: React.MouseEvent<HTMLDivElement>) => {
    if (playing || editBlocked) return;
    const { sx, sy } = toStageCoords(event);
    const hit = hitTestAtStagePoint(sx, sy);

    if (hit && hit.isTextEditable && !hit.locked) {
      onSelectIds([hit.id]);
      beginTopLevelInlineEdit(hit);
    }
  };

  const beginCornerScale = (
    event: React.PointerEvent<HTMLButtonElement>,
    clip: MotionWebClipInfo,
    corner: CornerHandle,
  ) => {
    if (playing || editBlocked || clip.locked || event.button !== 0) return;
    event.stopPropagation();
    event.preventDefault();
    const { sx, sy, width, height } = toStageCoords(event);
    const r = rects[clip.id] ?? { x: 0, y: 0, w: 320, h: 180, active: true };
    const cx = r.x + r.w * 0.5;
    const cy = r.y + r.h * 0.5;
    const rot = r.rotation ?? clip.rotation ?? 0;
    const rad = (rot * Math.PI) / 180;
    const cosT = Math.cos(rad);
    const sinT = Math.sin(rad);
    const sxSign = corner.includes("w") ? -1 : 1;
    const sySign = corner.includes("n") ? -1 : 1;
    const offX = sxSign * r.w * 0.5 * cosT - sySign * r.h * 0.5 * sinT;
    const offY = sxSign * r.w * 0.5 * sinT + sySign * r.h * 0.5 * cosT;
    const handleX = cx + offX;
    const handleY = cy + offY;
    const anchorX = cx - offX;
    const anchorY = cy - offY;
    const startDist = Math.max(16, Math.hypot(sx - cx, sy - cy));

    try {
      overlayRef.current?.setPointerCapture(event.pointerId);
    } catch {}
    dragRef.current = {
      mode: "scale",
      corner,
      clipId: clip.id,
      startClientX: event.clientX,
      startClientY: event.clientY,
      startStageX: sx,
      startStageY: sy,
      stageWidthPx: width,
      stageHeightPx: height,
      origDx: clip.dx,
      origDy: clip.dy,
      origScale: clip.scale,
      origRotation: clip.rotation,
      visualRotation: rot,
      origBaseW: r.baseW ?? r.w / Math.max(0.1, clip.scale),
      origBaseH: r.baseH ?? r.h / Math.max(0.1, clip.scale),
      origRect: r,
      centerX: cx,
      centerY: cy,
      pivotX: r.pivotX ?? cx,
      pivotY: r.pivotY ?? cy,
      anchorX,
      anchorY,
      startVecX: handleX - anchorX,
      startVecY: handleY - anchorY,
      startDist,
      startAngleDeg: 0,
      moved: true,
    };
    setIsDragging(true);
    setLiveBadge(`${Math.round(clip.scale * 100)}%`);
  };

  const beginEdgeResize = (
    event: React.PointerEvent<HTMLButtonElement>,
    clip: MotionWebClipInfo,
    edge: EdgeHandle,
  ) => {
    if (playing || editBlocked || clip.locked || event.button !== 0) return;
    event.stopPropagation();
    event.preventDefault();
    const { sx, sy, width, height } = toStageCoords(event);
    const r = rects[clip.id] ?? { x: 0, y: 0, w: 320, h: 180, active: true };
    const sc = Math.max(0.1, clip.scale);
    const origBaseW = clip.width ?? r.baseW ?? r.w / sc;
    const origBaseH = clip.height ?? r.baseH ?? r.h / sc;

    try {
      overlayRef.current?.setPointerCapture(event.pointerId);
    } catch {}
    dragRef.current = {
      mode: "resize-edge",
      edge,
      clipId: clip.id,
      startClientX: event.clientX,
      startClientY: event.clientY,
      startStageX: sx,
      startStageY: sy,
      stageWidthPx: width,
      stageHeightPx: height,
      origDx: clip.dx,
      origDy: clip.dy,
      origScale: clip.scale,
      origRotation: clip.rotation,
      visualRotation: r.rotation ?? clip.rotation ?? 0,
      origBaseW,
      origBaseH,
      origRect: r,
      centerX: r.x + r.w * 0.5,
      centerY: r.y + r.h * 0.5,
      pivotX: r.pivotX ?? r.x + r.w * 0.5,
      pivotY: r.pivotY ?? r.y + r.h * 0.5,
      anchorX: r.x,
      anchorY: r.y,
      hasMeasuredAnchor: false,
      startVecX: 1,
      startVecY: 1,
      startDist: 100,
      startAngleDeg: 0,
      moved: true,
    };
    setIsDragging(true);
    setLiveBadge(`${Math.round(origBaseW * sc)} × ${Math.round(origBaseH * sc)}`);
  };

  const beginRotate = (
    event: React.PointerEvent<HTMLButtonElement>,
    clip: MotionWebClipInfo,
  ) => {
    if (playing || editBlocked || clip.locked || event.button !== 0) return;
    event.stopPropagation();
    event.preventDefault();
    const { sx, sy, width, height } = toStageCoords(event);
    const r = rects[clip.id] ?? { x: 0, y: 0, w: 320, h: 180, active: true };
    const cx = r.x + r.w * 0.5;
    const cy = r.y + r.h * 0.5;
    const startAngleDeg = (Math.atan2(sy - cy, sx - cx) * 180) / Math.PI;

    const visualRot = r.rotation ?? clip.rotation ?? 0;
    try {
      overlayRef.current?.setPointerCapture(event.pointerId);
    } catch {}
    dragRef.current = {
      mode: "rotate",
      clipId: clip.id,
      startClientX: event.clientX,
      startClientY: event.clientY,
      startStageX: sx,
      startStageY: sy,
      stageWidthPx: width,
      stageHeightPx: height,
      origDx: clip.dx,
      origDy: clip.dy,
      origScale: clip.scale,
      origRotation: clip.rotation,
      visualRotation: visualRot,
      origBaseW: r.baseW ?? r.w,
      origBaseH: r.baseH ?? r.h,
      origRect: r,
      centerX: cx,
      centerY: cy,
      pivotX: r.pivotX ?? cx,
      pivotY: r.pivotY ?? cy,
      anchorX: cx,
      anchorY: cy,
      startVecX: 1,
      startVecY: 1,
      startDist: 100,
      startAngleDeg,
      moved: true,
    };
    setIsDragging(true);
    setLiveBadge(`${Math.round(visualRot)}°`);
  };

  const toPctStyle = (r: {
    x: number;
    y: number;
    w: number;
    h: number;
    rotation?: number;
  }): React.CSSProperties => ({
    left: `${(r.x / bw) * 100}%`,
    top: `${(r.y / bh) * 100}%`,
    width: `${(r.w / bw) * 100}%`,
    height: `${(r.h / bh) * 100}%`,
    ...(r.rotation ? { transform: `rotate(${r.rotation}deg)` } : {}),
  });

  const hoveredRect =
    !playing && !isDragging && hoveredId && !selectedSet.has(hoveredId) ? rects[hoveredId] : null;
  const isMoveHover = Boolean(
    !playing &&
      !editBlocked &&
      !isDragging &&
      hoveredId &&
      !clipById.get(hoveredId)?.locked &&
      rects[hoveredId]?.active,
  );
  const singleRect = singleSelectedClip ? rects[singleSelectedClip.id] ?? null : null;
  const singleRotation = singleSelectedClip ? (singleRect?.rotation ?? singleSelectedClip.rotation ?? 0) : 0;
  const singleComputed = singleSelectedClip ? computedStyles[singleSelectedClip.id] : undefined;
  const darkTheme = isHexDark(web.theme.background);

  const barLayout = useMemo<{
    style: React.CSSProperties;
    rotateOnBottom: boolean;
  } | null>(() => {
    if (!singleSelectedClip || !singleRect || !singleRect.active || isDragging || playing || editTarget) {
      return null;
    }
    const rad = (singleRotation * Math.PI) / 180;
    const aabbH = Math.abs(singleRect.w * Math.sin(rad)) + Math.abs(singleRect.h * Math.cos(rad));
    const cx = singleRect.x + singleRect.w * 0.5;
    const cy = singleRect.y + singleRect.h * 0.5;
    const visTop = cy - aabbH * 0.5;
    const visBottom = cy + aabbH * 0.5;

    const centerPct = clamp((cx / bw) * 100, 18, 82);
    const isTallBleed = aabbH > bh * 0.82;
    if (isTallBleed) {
      return {
        rotateOnBottom: true,
        style: {
          left: `${centerPct}%`,
          top: "12px",
          transform: "translate(-50%, 0)",
        },
      };
    }
    const placeBelow = visTop < 140;
    const topPct = placeBelow
      ? Math.min(96, (visBottom / bh) * 100 + 2.8)
      : Math.max(2, (visTop / bh) * 100 - 2.8);
    return {
      rotateOnBottom: !placeBelow,
      style: {
        left: `${centerPct}%`,
        top: `${topPct}%`,
        transform: placeBelow ? "translate(-50%, 0)" : "translate(-50%, -100%)",
      },
    };
  }, [singleSelectedClip, singleRect, singleRotation, isDragging, playing, editTarget, bw, bh]);
  const toolbarStyle = barLayout?.style ?? null;
  const rotateOnBottom = barLayout ? barLayout.rotateOnBottom : Boolean(singleRect && singleRect.y >= 140);

  const cycleAlign = (clip: MotionWebClipInfo) => {
    const cur = clip.align ?? singleComputed?.align ?? "left";
    const next = cur === "left" ? "center" : cur === "center" ? "right" : "left";
    onPatchClip(clip.id, { align: next });
  };

  const stepZIndex = (clip: MotionWebClipInfo, delta: 1 | -1) => {
    const curZ = getEffectiveZIndex(clip);
    const visibleSiblings = clips.filter(
      (c) => c.id !== clip.id && !c.hidden && rects[c.id]?.active,
    );
    const siblingZs = visibleSiblings.map((c) => getEffectiveZIndex(c));
    let nextZ = curZ + delta;
    if (delta > 0) {
      const higher = siblingZs.filter((z) => z > curZ).sort((a, b) => a - b);
      if (higher.length > 0) {
        nextZ = higher[0] + 1;
      } else {
        const same = siblingZs.filter((z) => z === curZ);
        nextZ = same.length > 0 ? curZ + 1 : curZ + 1;
      }
    } else {
      const lower = siblingZs.filter((z) => z < curZ).sort((a, b) => b - a);
      if (lower.length > 0) {
        nextZ = lower[0] - 1;
      } else {
        nextZ = curZ - 1;
      }
    }
    onPatchClip(clip.id, { zIndex: clamp(nextZ, -100, 1000) });
  };

  const preventFocusSteal = (e: React.MouseEvent<HTMLButtonElement>) => {
    e.preventDefault();
  };

  return (
    <div className="cw-motion-web-stage" data-motion-web-stage="true">
      <div className="cw-motion-web-frame-clip">
        <iframe
          ref={iframeRef}
          className="cw-motion-web-iframe"
          title={t("motion.stage.iframeTitle")}
          sandbox="allow-scripts"
          srcDoc={srcdoc}
          onLoad={() => {
            const cur = latestRef.current;
            if (Object.keys(cur.iframeBlobs).length > 0) {
              postToIframe({ type: "od:blobs", blobs: cur.iframeBlobs });
            }
            postToIframe({ type: "od:theme", theme: cur.web.theme });
            postToIframe({ type: "od:overrides", overrides: cur.web.overrides ?? {} });
            postToIframe({
              type: "od:seek",
              t: cur.time,
              playing: cur.playing,
              duration: cur.duration,
              measure: true,
            });
          }}
        />
        {scriptError && (
          <div className="cw-motion-script-error-pill" data-motion-script-error="true" role="alert">
            <span className="cw-motion-script-error-text">
              {t("motion.stage.scriptError", { message: scriptError })}
            </span>
            <button
              type="button"
              className="cw-motion-script-error-close"
              aria-label={t("common.close")}
              onClick={() => {
                setScriptError(null);
                latestRef.current.onScriptErrorChange?.(null);
              }}
            >
              ×
            </button>
          </div>
        )}
      </div>

      <div
        ref={overlayRef}
        className={`cw-motion-interactive-layer${isDragging ? " is-dragging" : ""}${isMoveHover ? " is-move-hover" : ""}`}
        data-motion-web-overlay="true"
        onPointerMove={handleOverlayPointerMove}
        onPointerDown={handleOverlayPointerDown}
        onPointerUp={handleOverlayPointerUp}
        onPointerCancel={handleOverlayPointerUp}
        onPointerLeave={() => {
          if (!dragRef.current && hoveredId) onHover(null);
        }}
        onDoubleClick={handleOverlayDoubleClick}
      >
        {snapGuides.x !== null && (
          <div
            className="cw-motion-snap-guide is-vertical"
            style={{ left: `${(snapGuides.x / bw) * 100}%` }}
          />
        )}
        {snapGuides.y !== null && (
          <div
            className="cw-motion-snap-guide is-horizontal"
            style={{ top: `${(snapGuides.y / bh) * 100}%` }}
          />
        )}

        {marquee && marquee.w > 2 && marquee.h > 2 && (
          <div className="cw-motion-marquee-box" style={toPctStyle(marquee)} />
        )}

        {hoveredRect && hoveredRect.active && (
          <div className="cw-motion-el-hover" style={toPctStyle(hoveredRect)} />
        )}

        {!playing &&
          selectedClips.length > 1 &&
          selectedClips.map((clip) => {
            const r = rects[clip.id];
            if (!r || !r.active) return null;
            return (
              <div
                key={clip.id}
                className="cw-motion-el-selected is-multi"
                data-selected-clip-id={clip.id}
                style={toPctStyle(r)}
              />
            );
          })}

        {!playing &&
          singleSelectedClip &&
          singleRect &&
          singleRect.active &&
          !editTarget && (
            <div
              className={`cw-motion-el-selected${singleSelectedClip.locked ? " is-locked" : ""}`}
              data-selected-clip-id={singleSelectedClip.id}
              style={toPctStyle(singleRect)}
            >
              {(liveBadge || snapGuides.label) && (
                <div
                  className="cw-motion-snap-pill"
                  style={
                    singleRotation
                      ? { transform: `translateX(-50%) rotate(${-singleRotation}deg)` }
                      : undefined
                  }
                >
                  {liveBadge || snapGuides.label}
                </div>
              )}
              {!singleSelectedClip.locked && !editBlocked && (
                <>
                  {(["nw", "ne", "sw", "se"] as const).map((corner) => (
                    <button
                      key={corner}
                      type="button"
                      className={`cw-motion-el-handle is-${corner}`}
                      data-resize-handle={corner}
                      aria-label={corner}
                      style={{
                        cursor: getRotatedResizeCursor(HANDLE_BASE_ANGLE[corner], singleRotation),
                      }}
                      onPointerDown={(e) => beginCornerScale(e, singleSelectedClip, corner)}
                    />
                  ))}
                  {(["n", "s", "e", "w"] as const).map((edge) => (
                    <button
                      key={edge}
                      type="button"
                      className={`cw-motion-el-edge-handle is-${edge}`}
                      data-resize-handle={edge}
                      aria-label={edge}
                      style={{
                        cursor: getRotatedResizeCursor(HANDLE_BASE_ANGLE[edge], singleRotation),
                      }}
                      onPointerDown={(e) => beginEdgeResize(e, singleSelectedClip, edge)}
                    />
                  ))}
                  <div
                    className={`cw-motion-rotate-wrap${rotateOnBottom ? " is-bottom" : ""}`}
                  >
                    <span className="cw-motion-rotate-stem" aria-hidden="true" />
                    <button
                      type="button"
                      className="cw-motion-rotate-handle"
                      data-rotate-handle="true"
                      title={t("motion.el.rotation")}
                      aria-label={t("motion.el.rotation")}
                      onPointerDown={(e) => beginRotate(e, singleSelectedClip)}
                    >
                      ↻
                    </button>
                  </div>
                </>
              )}
            </div>
          )}

        {singleSelectedClip && !singleSelectedClip.locked && !editBlocked && toolbarStyle && (
          <div
            className="cw-stage-quick-bar"
            data-stage-edit-bar="true"
            style={toolbarStyle}
            onPointerDown={(e) => e.stopPropagation()}
            onDoubleClick={(e) => e.stopPropagation()}
            onClick={(e) => e.stopPropagation()}
          >
            {singleSelectedClip.isTextEditable && (
              <>
                <button
                  type="button"
                  className="cw-stage-qb-btn"
                  data-stage-action="edit-text"
                  title={t("motion.codeText.editBtn")}
                  onMouseDown={preventFocusSteal}
                  onClick={() => beginTopLevelInlineEdit(singleSelectedClip)}
                >
                  ✎
                </button>
                <div className="cw-stage-qb-stepper">
                  <button
                    type="button"
                    className="cw-stage-qb-btn is-xs"
                    data-stage-action="font-dec"
                    aria-label="-"
                    onMouseDown={preventFocusSteal}
                    onClick={() => {
                      const cur = Math.round(
                        singleSelectedClip.fontSize ?? singleComputed?.fontSize ?? 48,
                      );
                      onPatchClip(singleSelectedClip.id, {
                        fontSize: Math.max(12, cur - 4),
                      });
                    }}
                  >
                    −
                  </button>
                  <span className="cw-stage-qb-val">
                    {Math.round(singleSelectedClip.fontSize ?? singleComputed?.fontSize ?? 48)}
                  </span>
                  <button
                    type="button"
                    className="cw-stage-qb-btn is-xs"
                    data-stage-action="font-inc"
                    aria-label="+"
                    onMouseDown={preventFocusSteal}
                    onClick={() => {
                      const cur = Math.round(
                        singleSelectedClip.fontSize ?? singleComputed?.fontSize ?? 48,
                      );
                      onPatchClip(singleSelectedClip.id, {
                        fontSize: Math.min(320, cur + 4),
                      });
                    }}
                  >
                    +
                  </button>
                </div>
                <button
                  type="button"
                  className={`cw-stage-qb-btn${(singleSelectedClip.fontWeight ?? singleComputed?.fontWeight ?? 600) >= 700 ? " is-active" : ""}`}
                  data-stage-action="toggle-bold"
                  title={t("motion.font.bold")}
                  onMouseDown={preventFocusSteal}
                  onClick={() => {
                    const cur =
                      singleSelectedClip.fontWeight ?? singleComputed?.fontWeight ?? 600;
                    onPatchClip(singleSelectedClip.id, {
                      fontWeight: cur >= 700 ? 400 : 700,
                    });
                  }}
                >
                  <strong>B</strong>
                </button>
                <label
                  className="cw-stage-qb-color"
                  title={t("motion.el.textColor")}
                  style={{
                    background: normalizeHexColor(
                      singleSelectedClip.color ?? singleComputed?.color,
                      darkTheme ? "#F4F7FC" : "#141413",
                    ),
                  }}
                >
                  <input
                    type="color"
                    aria-label={t("motion.el.textColor")}
                    value={normalizeHexColor(
                      singleSelectedClip.color ?? singleComputed?.color,
                      darkTheme ? "#F4F7FC" : "#141413",
                    )}
                    onChange={(e) =>
                      onPatchClip(singleSelectedClip.id, {
                        color: normalizeHexColor(e.target.value, "#F4F7FC"),
                      })
                    }
                  />
                </label>
                <button
                  type="button"
                  className="cw-stage-qb-btn"
                  data-stage-action="cycle-align"
                  title={t("motion.el.align")}
                  onMouseDown={preventFocusSteal}
                  onClick={() => cycleAlign(singleSelectedClip)}
                >
                  {(singleSelectedClip.align ?? singleComputed?.align ?? "left") === "center"
                    ? "≡"
                    : (singleSelectedClip.align ?? singleComputed?.align ?? "left") === "right"
                      ? "⇥"
                      : "⇤"}
                </button>
                <span className="cw-stage-qb-sep" aria-hidden="true" />
              </>
            )}

            {singleSelectedClip.isMedia && (
              <>
                <button
                  type="button"
                  className="cw-stage-qb-btn is-text"
                  data-stage-action="toggle-fit"
                  onMouseDown={preventFocusSteal}
                  onClick={() =>
                    onPatchClip(singleSelectedClip.id, {
                      fit: singleSelectedClip.fit === "cover" ? "contain" : "cover",
                    })
                  }
                >
                  {singleSelectedClip.fit === "cover"
                    ? t("motion.el.mediaFit.cover")
                    : t("motion.el.mediaFit.contain")}
                </button>
                <span className="cw-stage-qb-sep" aria-hidden="true" />
              </>
            )}

            {!singleSelectedClip.isTextEditable && !singleSelectedClip.isMedia && (
              <>
                <label
                  className="cw-stage-qb-color"
                  title={t("motion.el.bgColor")}
                  style={{
                    background: normalizeHexColor(
                      singleSelectedClip.bgColor ?? singleComputed?.bgColor,
                      darkTheme ? "#141F38" : "#FFFFFF",
                    ),
                  }}
                >
                  <input
                    type="color"
                    aria-label={t("motion.el.bgColor")}
                    value={normalizeHexColor(
                      singleSelectedClip.bgColor ?? singleComputed?.bgColor,
                      darkTheme ? "#141F38" : "#FFFFFF",
                    )}
                    onChange={(e) =>
                      onPatchClip(singleSelectedClip.id, {
                        bgColor: normalizeHexColor(e.target.value, "#141F38"),
                      })
                    }
                  />
                </label>
                <span className="cw-stage-qb-sep" aria-hidden="true" />
              </>
            )}

            {(Math.abs(singleSelectedClip.dx) > 0.5 ||
              Math.abs(singleSelectedClip.dy) > 0.5 ||
              Math.abs(singleSelectedClip.scale - 1) > 0.01 ||
              Math.abs(singleSelectedClip.rotation) > 0.5 ||
              singleSelectedClip.width !== undefined ||
              singleSelectedClip.height !== undefined) && (
              <button
                type="button"
                className="cw-stage-qb-btn is-text"
                data-stage-action="reset-transform"
                title={t("motion.el.resetTransform")}
                onMouseDown={preventFocusSteal}
                onClick={() =>
                  onPatchClip(singleSelectedClip.id, {
                    dx: undefined,
                    dy: undefined,
                    width: undefined,
                    height: undefined,
                    scale: undefined,
                    rotation: undefined,
                  })
                }
              >
                {Math.round(singleSelectedClip.scale * 100)}% ↺
              </button>
            )}

            <select
              className="cw-stage-qb-select"
              data-stage-action="enter-effect"
              aria-label={t("motion.el.enterEffect")}
              value={singleSelectedClip.enterEffect}
              onChange={(e) =>
                onPatchClip(singleSelectedClip.id, {
                  enterEffect: e.target.value as MotionWebEnterEffect,
                })
              }
            >
              {QUICK_ENTER_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {t(opt.labelKey)}
                </option>
              ))}
            </select>

            <span className="cw-stage-qb-sep" aria-hidden="true" />

            <button
              type="button"
              className="cw-stage-qb-btn"
              data-stage-action="layer-up"
              title={t("motion.stage.bringForward")}
              onMouseDown={preventFocusSteal}
              onClick={() => stepZIndex(singleSelectedClip, 1)}
            >
              ↑
            </button>
            <button
              type="button"
              className="cw-stage-qb-btn"
              data-stage-action="layer-down"
              title={t("motion.stage.sendBackward")}
              onMouseDown={preventFocusSteal}
              onClick={() => stepZIndex(singleSelectedClip, -1)}
            >
              ↓
            </button>
            <button
              type="button"
              className="cw-stage-qb-btn"
              data-stage-action="duplicate"
              title={t("motion.el.duplicate")}
              onMouseDown={preventFocusSteal}
              onClick={() => onDuplicateClip(singleSelectedClip.id)}
            >
              ⧉
            </button>
            <div className="cw-stage-qb-more-wrap">
              <button
                type="button"
                className={`cw-stage-qb-btn${moreMenuOpen ? " is-active" : ""}`}
                data-stage-action="more"
                title={t("motion.studio.settings")}
                onMouseDown={preventFocusSteal}
                onClick={() => setMoreMenuOpen((v) => !v)}
              >
                ⋯
              </button>
              {moreMenuOpen && (
                <div className="cw-stage-qb-popover" data-stage-more-popover="true">
                  {singleSelectedClip.isTextEditable && (
                    <label className="cw-stage-qb-pop-row">
                      <span>{t("motion.el.fontFamily")}</span>
                      <select
                        value={singleSelectedClip.fontFamily ?? "inherit"}
                        onChange={(e) =>
                          onPatchClip(singleSelectedClip.id, {
                            fontFamily: e.target.value === "inherit" ? undefined : e.target.value,
                          })
                        }
                      >
                        <option value="inherit">{t("motion.el.font.inherit")}</option>
                        <option value="sans">{t("motion.el.font.sans")}</option>
                        <option value="serif">{t("motion.el.font.serif")}</option>
                        <option value="mono">{t("motion.el.font.mono")}</option>
                        <option value="pixel">{t("motion.el.font.pixel")}</option>
                        {localFonts.slice(0, 40).map((font) => (
                          <option key={font} value={font}>
                            {font}
                          </option>
                        ))}
                      </select>
                    </label>
                  )}
                  <label className="cw-stage-qb-pop-row">
                    <span>
                      {t("motion.el.opacity")} ({Math.round(singleSelectedClip.opacity * 100)}%)
                    </span>
                    <input
                      type="range"
                      min={0}
                      max={100}
                      step={1}
                      value={Math.round(singleSelectedClip.opacity * 100)}
                      onChange={(e) =>
                        onPatchClip(
                          singleSelectedClip.id,
                          { opacity: Number(e.target.value) / 100 },
                          `stage-opacity:${singleSelectedClip.id}`,
                        )
                      }
                    />
                  </label>
                  <label className="cw-stage-qb-pop-row">
                    <span>{t("motion.el.exitEffect")}</span>
                    <select
                      value={singleSelectedClip.exitEffect}
                      onChange={(e) =>
                        onPatchClip(singleSelectedClip.id, {
                          exitEffect: e.target.value as MotionWebExitEffect,
                        })
                      }
                    >
                      {QUICK_EXIT_OPTIONS.map((opt) => (
                        <option key={opt.value} value={opt.value}>
                          {t(opt.labelKey)}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="cw-stage-qb-pop-row">
                    <span>{t("motion.el.loop.title")}</span>
                    <select
                      value={singleSelectedClip.loopEffect}
                      onChange={(e) =>
                        onPatchClip(singleSelectedClip.id, {
                          loopEffect: e.target.value as MotionWebLoopEffect,
                        })
                      }
                    >
                      {QUICK_LOOP_OPTIONS.map((opt) => (
                        <option key={opt.value} value={opt.value}>
                          {t(opt.labelKey)}
                        </option>
                      ))}
                    </select>
                  </label>
                </div>
              )}
            </div>
            <button
              type="button"
              className="cw-stage-qb-btn is-danger"
              data-stage-action="delete"
              title={t("motion.el.delete")}
              onMouseDown={preventFocusSteal}
              onClick={() => onDeleteClips([singleSelectedClip.id])}
            >
              ×
            </button>
          </div>
        )}

        {editTarget && (
          <div
            className={`cw-motion-inline-editor-wrap ${darkTheme ? "is-dark-surface" : "is-light-surface"}`}
            style={{
              left: `${(Math.max(0, editTarget.rect.x - 8) / bw) * 100}%`,
              top: `${(Math.max(0, editTarget.rect.y - 6) / bh) * 100}%`,
              width: `${(Math.min(bw, editTarget.rect.w + 16) / bw) * 100}%`,
              minHeight: `${(Math.max(44, editTarget.rect.h + 12) / bh) * 100}%`,
              ...(editTarget.rotation
                ? { transform: `rotate(${editTarget.rotation}deg)`, transformOrigin: "center center" }
                : {}),
            }}
            onPointerDown={(e) => e.stopPropagation()}
            onDoubleClick={(e) => e.stopPropagation()}
          >
            <textarea
              ref={inlineInputRef}
              className="cw-motion-inline-editor"
              data-inline-text-editor="true"
              value={inlineDraft}
              style={{
                fontSize: `${Math.max(
                  12,
                  ((editTarget.childPath === null
                    ? clipById.get(editTarget.clipId)?.fontSize
                    : undefined) ??
                    editTarget.computed.fontSize ??
                    42) *
                    (editTarget.childPath === null
                      ? clipById.get(editTarget.clipId)?.scale ?? 1
                      : 1) *
                    stageScale,
                )}px`,
                fontWeight:
                  (editTarget.childPath === null
                    ? clipById.get(editTarget.clipId)?.fontWeight
                    : undefined) ??
                  editTarget.computed.fontWeight ??
                  700,
                textAlign:
                  (editTarget.childPath === null
                    ? clipById.get(editTarget.clipId)?.align
                    : undefined) ??
                  editTarget.computed.align ??
                  "left",
                color: normalizeHexColor(
                  (editTarget.childPath === null
                    ? clipById.get(editTarget.clipId)?.color
                    : undefined) ?? editTarget.computed.color,
                  darkTheme ? "#F4F7FC" : "#141413",
                ),
              }}
              onChange={(e) => setInlineDraft(e.target.value)}
              onBlur={() => commitInlineEdit()}
              onKeyDown={(e) => {
                if (e.nativeEvent.isComposing) return;
                if (e.key === "Escape") {
                  e.preventDefault();
                  e.stopPropagation();
                  cancellingInlineRef.current = true;
                  restoreHiddenDom();
                  setEditTarget(null);
                } else if (e.key === "Enter" && (e.metaKey || e.ctrlKey || !e.shiftKey)) {
                  e.preventDefault();
                  e.stopPropagation();
                  commitInlineEdit();
                }
              }}
            />
          </div>
        )}
      </div>
    </div>
  );
}
