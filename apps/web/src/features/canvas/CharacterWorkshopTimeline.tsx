import {
  useCallback,
  useEffect,
  useImperativeHandle,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type PointerEvent,
  type Ref,
} from "react";
import { createPortal } from "react-dom";
import type {
  CharacterWorkshopData,
  WorkshopRun,
} from "../../contracts/generated";
import { useT } from "../../i18n/I18nProvider";
import { CanvasIcon } from "./CanvasIcon";
import { CanvasContextMenu } from "./CanvasContextMenu";
import { TooltipButton } from "./TooltipButton";
import { timelineRulerStep } from "../timeline/timeline";
import {
  type WorkshopRunIndex,
  isWorkshopVideoPreview,
  sameWorkshopBindings,
  workshopCurrentCandidate,
  workshopCandidates,
  workshopResultClips,
  workshopResultReady,
} from "./workshopResults";

const clock = (n: number) =>
  `${Math.floor(n / 60)
    .toString()
    .padStart(2, "0")}:${(n % 60).toFixed(2).padStart(5, "0")}`;
function moveMenuFocus(menu: HTMLElement, direction: number) {
  const buttons = [...menu.querySelectorAll<HTMLButtonElement>(":scope > button:not(:disabled)")];
  if (!buttons.length) return;
  const current = buttons.findIndex((button) => button === document.activeElement);
  const index = current === -1 && direction < 0 ? 0 : current;
  buttons[(index + direction + buttons.length) % buttons.length]?.focus();
}

export type WorkshopTrackAction = "split" | "merge" | "keep" | "deleteResult";
export type WorkshopTimelineClock = { display: (time: number) => void };
const SCRUB_PREVIEW_INTERVAL = 50;

export function CharacterWorkshopTimeline({
  data,
  runIndex,
  mediaDuration,
  clockRef,
  onSelect,
  onSeek,
  onEdit,
  onCandidate,
  onAdoptMany,
  status,
  busy = false,
  toolbarHost,
  onHistory,
  onAnchor,
  onDeleteAnchor,
  activeAnchorId,
}: {
  data: CharacterWorkshopData;
  runIndex: WorkshopRunIndex;
  mediaDuration: number;
  clockRef: Ref<WorkshopTimelineClock>;
  busy?: boolean;
  toolbarHost: HTMLElement | null;
  onHistory: (redo: boolean) => void;
  onDeleteAnchor: (segmentId: string, anchorId: string) => void;
  onAnchor: (
    segmentId: string,
    bindingId: string,
    anchorId: string,
    time: number,
  ) => void;
  activeAnchorId?: string;
  onSelect: (id: string) => void;
  onSeek: (time: number) => void;
  onEdit: (
    action: WorkshopTrackAction,
    ids: string[],
    time?: number,
    explicitReplace?: boolean,
  ) => void;
  onCandidate: (
    action: "selectCandidate" | "adopt",
    segmentId: string,
    runId: string,
  ) => void;
  onAdoptMany: (segmentIds: string[]) => void;
  status: (run: WorkshopRun) => string;
}) {
  const t = useT(),
    root = useRef<HTMLDivElement>(null),
    ruler = useRef<HTMLDivElement>(null),
    scroll = useRef<HTMLDivElement>(null);
  const [selection, setSelection] = useState<{
    track: "source" | "result" | null;
    ids: string[];
  }>({ track: null, ids: [] });
  const [menu, setMenu] = useState<{
    x: number;
    y: number;
    track: "source" | "result";
    ids: string[];
  }>();
  const menuRef = useRef<HTMLDivElement>(null);
  const candidateTrigger = useRef<HTMLButtonElement>(null);
  const candidateMenu = useRef<HTMLDivElement>(null);
  const [showCandidates, setShowCandidates] = useState(false);
  const [width, setWidth] = useState(800),
    [zoom, setZoom] = useState(1);
  const zoomRef = useRef(zoom);
  zoomRef.current = zoom;
  const cursor = useRef(0);
  const playheads = useRef<(HTMLElement | null)[]>([]);
  const slider = useRef<HTMLInputElement>(null);
  const [splittable, setSplittable] = useState<string>();
  const splitSegment = useRef<string | undefined>(undefined);
  const drag = useRef<
    {
      id: number;
      offset: number;
      track: HTMLElement;
      time: number;
      requestedTime: number;
      lastPreviewAt: number;
    } | undefined
  >(undefined);
  useEffect(() => {
    const el = scroll.current;
    if (!el) return;
    const observer = new ResizeObserver(() =>
      setWidth(Math.max(100, el.clientWidth - 124)),
    );
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  const byId = useMemo(() => new Map(data.segments.map((s) => [s.id, s])), [data.segments]);
  const placed = useMemo(() => new Map(data.segments.map((s) =>
    [s.id, workshopCurrentCandidate(data, s, runIndex.bySegment.get(s.id) ?? [])])), [data, runIndex]);
  useEffect(() => {
    setSelection((s) => ({ ...s, ids: s.ids.filter((id) => byId.has(id)) }));
  }, [byId]);
  const zoomAt = useCallback((value: number, pointerX?: number) => {
    const el = scroll.current;
    const bounds = ruler.current?.getBoundingClientRect();
    if (!el || !bounds) return;
    const next = Math.max(1, Math.min(24, value));
    const playhead = cursor.current / (mediaDuration || 1) * bounds.width;
    const x = pointerX !== undefined ? pointerX - bounds.left
      : playhead >= el.scrollLeft && playhead <= el.scrollLeft + width
        ? playhead : el.scrollLeft + width / 2;
    const left = el.scrollLeft + x * (next / zoomRef.current - 1);
    zoomRef.current = next;
    setZoom(next);
    requestAnimationFrame(() => {
      el.scrollLeft = left;
    });
  }, [mediaDuration, width]);

  useEffect(() => {
    const el = scroll.current;
    if (!el) return;
    const wheel = (e: WheelEvent) => {
      if (!e.ctrlKey && !e.metaKey) return;
      e.preventDefault();
      e.stopPropagation();
      zoomAt(zoomRef.current * Math.exp(-e.deltaY * 0.002), e.clientX);
    };
    el.addEventListener("wheel", wheel, { passive: false });
    return () => el.removeEventListener("wheel", wheel);
  }, [zoomAt]);
  useEffect(() => {
    if (!menu) return;
    menuRef.current
      ?.querySelector<HTMLButtonElement>("button:not(:disabled)")
      ?.focus();
    const close = (e: globalThis.PointerEvent) => {
      if (!menuRef.current?.contains(e.target as Node)) setMenu(undefined);
    };
    document.addEventListener("pointerdown", close, true);
    return () => document.removeEventListener("pointerdown", close, true);
  }, [menu]);
  const duration = mediaDuration || 1,
    step = timelineRulerStep((width * zoom) / duration, data.fps);
  const showUnsegmentedSource = Boolean(data.source && mediaDuration && !data.segments.length);
  const clampToFrame = (value: number) =>
    Math.max(0, Math.min(mediaDuration, Math.round(value * data.fps) / data.fps));
  const draw = (value: number) => {
    const next = Math.min(duration, Math.max(0, value));
    const x = (next / duration) * width * zoom;
    for (const head of playheads.current) {
      if (head) head.style.transform = `translateX(${x}px) translateX(-50%)`;
    }
    const range = slider.current;
    if (range) {
      const frame = clampToFrame(next);
      if (Math.abs(range.valueAsNumber - frame) > 1e-6) range.value = String(frame);
    }
    const frame = Math.round(clampToFrame(next) * data.fps);
    const available = data.segments.find((s) =>
      Math.round(s.start * data.fps) < frame && frame < Math.round(s.end * data.fps),
    )?.id;
    if (available !== splitSegment.current) {
      splitSegment.current = available;
      setSplittable(available);
    }
  };
  useLayoutEffect(() => draw(drag.current?.time ?? cursor.current), [data.segments, data.fps, mediaDuration, width, zoom]);
  useImperativeHandle(clockRef, () => ({ display(value) {
    cursor.current = value;
    if (!drag.current) draw(value);
  } }));
  const ticks = Array.from(
    { length: Math.ceil(duration / step) },
    (_, i) => i * step,
  );
  const ids = selection.ids.filter((id) => byId.has(id));
  const selectedIds = new Set(ids);
  const menuSegment = menu?.track === "result" ? byId.get(menu.ids[0]) : undefined;
  const menuCandidates = menuSegment
    ? workshopCandidates(data, menuSegment.id)
      .filter(({ run }) => isWorkshopVideoPreview(run, menuSegment, data.source, data.characters))
    : [];
  const currentCandidate = menuSegment && placed.get(menuSegment.id);
  const currentId = menuSegment?.adoptedRunId ?? currentCandidate?.id;
  const menuSegments =
    menu?.track === "result"
      ? menu.ids
          .map((id) => byId.get(id))
          .filter((s): s is (typeof data.segments)[number] => !!s)
      : [];
  const adoptable = (segment: (typeof data.segments)[number]) => {
    const candidate = placed.get(segment.id);
    return !!candidate && sameWorkshopBindings(candidate.segment, segment);
  };
  const canAdoptAll = menuSegments.length > 0 && menuSegments.every(adoptable);
  const splitId = (selected: string[]) =>
    splittable && selected.includes(splittable) ? splittable : undefined;
  const canMerge = (selected: string[]) => {
    if (selected.length < 2) return false;
    const selection = new Set(selected);
    const indices = data.segments.flatMap((s, i) =>
      selection.has(s.id) ? [i] : [],
    );
    return (
      indices.length > 1 && indices.at(-1)! - indices[0] + 1 === indices.length
    );
  };
  const segmentAt = (time: number) =>
    data.segments.find((s) => s.start <= time && time < s.end) ?? data.segments.at(-1);
  const selectSourceAt = (time: number) => {
    const segment = segmentAt(time);
    if (segment && (selection.track !== "source" || ids.length !== 1 || ids[0] !== segment.id))
      setSelection({ track: "source", ids: [segment.id] });
  };
  const commit = (value: number) => {
    const next = clampToFrame(value);
    cursor.current = next;
    selectSourceAt(next);
    draw(next);
    onSeek(next);
  };
  const startDrag = (e: PointerEvent<HTMLElement>, track: HTMLElement, jump = false) => {
    if (e.button !== 0 || !mediaDuration) return;
    e.preventDefault();
    e.stopPropagation();
    root.current?.focus({ preventScroll: true });
    e.currentTarget.setPointerCapture(e.pointerId);
    const bounds = track.getBoundingClientRect();
    const next = jump
      ? clampToFrame(((e.clientX - bounds.left) / Math.max(1, bounds.width)) * duration)
      : cursor.current;
    drag.current = {
      id: e.pointerId,
      offset: jump ? 0 : e.clientX - bounds.left - (cursor.current / duration) * bounds.width,
      track,
      time: next,
      requestedTime: next,
      lastPreviewAt: performance.now(),
    };
    cursor.current = next;
    selectSourceAt(next);
    draw(next);
    onSeek(next);
  };
  const dragPosition = (d: NonNullable<typeof drag.current>, clientX: number) => {
    const bounds = d.track.getBoundingClientRect();
    return clampToFrame(((clientX - bounds.left - d.offset) / Math.max(1, bounds.width)) * duration);
  };
  const finishDrag = (d: NonNullable<typeof drag.current>, final: number) => {
    drag.current = undefined;
    if (final !== d.requestedTime) commit(final);
    else {
      selectSourceAt(final);
      draw(cursor.current);
    }
  };
  const dragHandlers = {
    onPointerMove: (e: PointerEvent<HTMLElement>) => {
      const d = drag.current;
      if (d?.id !== e.pointerId) return;
      const next = dragPosition(d, e.clientX);
      d.time = next;
      selectSourceAt(next);
      draw(next);
      const now = performance.now();
      if (next !== d.requestedTime && now - d.lastPreviewAt >= SCRUB_PREVIEW_INTERVAL) {
        d.lastPreviewAt = now;
        d.requestedTime = next;
        onSeek(next);
      }
    },
    onPointerUp: (e: PointerEvent<HTMLElement>) => {
      const d = drag.current;
      if (d?.id === e.pointerId) finishDrag(d, dragPosition(d, e.clientX));
    },
    onLostPointerCapture: (e: PointerEvent<HTMLElement>) => {
      const d = drag.current;
      if (d?.id === e.pointerId) finishDrag(d, d.time);
    },
  };
  const playhead = (index: number) => (
    <i
      className="cw-ws-playhead"
      ref={(element) => { playheads.current[index] = element; }}
      aria-hidden="true"
      title={t("workshop.dragPlayhead")}
      onPointerDown={(e) => startDrag(e, e.currentTarget.parentElement!)}
      {...dragHandlers}
    />
  );
  const edit = (
    action: WorkshopTrackAction,
    selected = ids,
    explicit = false,
  ) => {
    setMenu(undefined);
    onEdit(
      action,
      action === "split" ? [splitId(selected)!] : selected,
      action === "split" ? cursor.current : undefined,
      explicit,
    );
    root.current?.focus({ preventScroll: true });
  };
  return (
    <div
      className="cw-ws-timeline"
      ref={root}
      role="group"
      aria-label={t("workshop.timeline")}
      tabIndex={0}
      onKeyDown={(e) => {
        if (
          (e.target as HTMLElement).closest(
            'select,textarea,input:not([type="range"])',
          )
        )
          return;
        const key = e.key.toLowerCase();
        if (key === "delete") {
          const marker = (e.target as HTMLElement).closest<HTMLElement>(".cw-ws-anchor-marker");
          if (!marker || !activeAnchorId || marker.dataset.anchorId !== activeAnchorId) return;
          e.preventDefault();
          e.stopPropagation();
          if (!busy && !e.repeat && marker.dataset.anchorSegmentId) {
            root.current?.focus({ preventScroll: true });
            onDeleteAnchor(marker.dataset.anchorSegmentId, activeAnchorId);
          }
          return;
        }
        if ((e.ctrlKey || e.metaKey) && (key === "z" || key === "y")) {
          e.preventDefault();
          e.stopPropagation();
          if (!busy && !e.repeat) onHistory(key === "y" || e.shiftKey);
          return;
        }
        if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
        e.preventDefault();
        e.stopPropagation();
        commit(
          (Math.round(cursor.current * data.fps) +
            (e.key === "ArrowRight" ? 1 : -1)) /
            data.fps,
        );
      }}
    >
      {toolbarHost &&
        createPortal(
          <div className="cw-ws-timeline-tools">
            <TooltipButton
              aria-label={t("workshop.split")}
              label={t("workshop.splitHelp")}
              disabled={busy || selection.track !== "source" || !splitId(ids)}
              onClick={() => edit("split")}
            >
              <CanvasIcon name="split" size={16} />
            </TooltipButton>
            <TooltipButton
              aria-label={t("workshop.merge")}
              label={t("workshop.mergeHelp")}
              disabled={busy || selection.track !== "source" || !canMerge(ids)}
              onClick={() => edit("merge")}
            >
              <CanvasIcon name="mergeClips" size={16} />
            </TooltipButton>
            <div className="cw-ws-zoom">
              <button type="button" aria-label={t("canvas.workspace.toolbar.zoomOut")}
                disabled={busy || !mediaDuration || zoom <= 1} onClick={() => zoomAt(zoom / 1.25)}>−</button>
              <input
                type="range"
                min={1}
                max={24}
                step={0.1}
                disabled={busy || !mediaDuration}
                value={zoom}
                aria-label={t("workshop.timelineZoom")}
                aria-valuetext={`${zoom.toFixed(1)}×`}
                title={`${t("workshop.timelineZoom")} · ${zoom.toFixed(1)}×`}
                onKeyDown={(e) => {
                  if (e.key.startsWith("Arrow")) e.stopPropagation();
                }}
                onChange={(e) => zoomAt(e.currentTarget.valueAsNumber)}
              />
              <button type="button" aria-label={t("canvas.workspace.toolbar.zoomIn")}
                disabled={busy || !mediaDuration || zoom >= 24} onClick={() => zoomAt(zoom * 1.25)}>+</button>
            </div>
          </div>,
          toolbarHost,
        )}
      <div className="cw-ws-track-scroll" ref={scroll} data-local-wheel-zoom>
        <div
          className="cw-ws-track-grid"
          style={
            {
              width: width * zoom + 124,
              "--cw-ws-grid-step": `${(step / duration) * 100}%`,
            } as CSSProperties
          }
        >
          <div
            className="cw-ws-track-label cw-ws-ruler-label"
            title={t("workshop.zoomHint")}
          >
            <CanvasIcon name="timeline" size={14} />
            <span>{t("workshop.timeline")}</span>
          </div>
          <div
            className="cw-ws-ruler"
            ref={ruler}
            onPointerDown={(e) => {
              if (!(e.target as HTMLElement).closest(".cw-ws-anchor-marker"))
                startDrag(e, e.currentTarget, true);
            }}
            {...dragHandlers}
          >
            {ticks.map((tick) => (
              <span
                key={tick}
                data-origin={tick === 0 || undefined}
                style={{ left: `${(tick / duration) * 100}%` }}
              >
                {clock(tick)}
              </span>
            ))}
            <input
              ref={slider}
              type="range"
              min={0}
              max={duration}
              step={1 / data.fps}
              defaultValue={0}
              aria-label={t("workshop.seek")}
              disabled={!mediaDuration}
              onChange={(e) => commit(Number(e.target.value))}
            />
            {playhead(0)}
            {data.segments.flatMap((segment) =>
              segment.bindings.flatMap((binding) =>
                binding.anchors.map((anchor) => (
                  <button
                    key={`${segment.id}:${anchor.id}`}
                    className="cw-ws-anchor-marker"
                    data-anchor-id={anchor.id}
                    data-anchor-segment-id={segment.id}
                    aria-label={t("workshop.goToAnchor", {
                      label: binding.name || t("workshop.sourceCharacter", { label: binding.label }),
                      time: clock(anchor.decodedTime),
                    })}
                    title={t("workshop.goToAnchor", {
                      label: binding.name || t("workshop.sourceCharacter", { label: binding.label }),
                      time: clock(anchor.decodedTime),
                    })}
                    aria-pressed={activeAnchorId === anchor.id}
                    style={{ left: `${(anchor.decodedTime / duration) * 100}%` }}
                    onClick={(e) => {
                      e.currentTarget.focus({ preventScroll: true });
                      onAnchor(segment.id, binding.id, anchor.id, anchor.decodedTime);
                    }}
                  />
                )),
              ),
            )}
          </div>
          {(["source", "result"] as const).map((track) => (
            <div className="cw-ws-track" key={track}>
              <div
                className="cw-ws-track-label"
                title={t("workshop.selectWholeTrack")}
                onClick={() => {
                  const pointed = segmentAt(cursor.current);
                  setSelection({ track, ids: data.segments.map((s) => s.id) });
                  if (pointed) onSelect(pointed.id);
                  root.current?.focus();
                }}
              >
                <CanvasIcon name="video" size={14} />
                <span>
                  {t(
                    track === "source"
                      ? "workshop.sourceTrack"
                      : "workshop.resultTrack",
                  )}
                </span>
              </div>
              <div className="cw-ws-track-lane" data-track={track}>
                {showUnsegmentedSource && (
                  <button
                    type="button"
                    className={`cw-ws-clip${track === "result" ? " is-pending" : ""}`}
                    style={{ left: 0, width: "100%" }}
                    onClick={() => commit(0)}
                  >
                    <CanvasIcon name="video" size={13} />
                    <span>{track === "source" ? clock(0) : t("workshop.unbound")}</span>
                    <small>{mediaDuration.toFixed(2)}s</small>
                  </button>
                )}
                {data.segments.map((s, index) => {
                  const run = runIndex.latestVideo.get(s.id);
                  const placedCandidate = track === "result" && placed.get(s.id);
                  const clips = track === "result" ? workshopResultClips(s) : [],
                    ready = track === "result" && workshopResultReady(s, clips);
                  const label =
                    track === "source"
                      ? clock(s.start)
                      : s.intent === "keep"
                        ? t("workshop.keep")
                        : ready
                          ? t("workshop.adopted")
                          : clips.length
                            ? t("workshop.partialResult")
                            : placedCandidate
                              ? status(placedCandidate)
                              : run && run.status !== "succeeded" && s.resultClips == null
                                ? status(run)
                                : t(s.bindings.length ? "workshop.readyToGenerate" : "workshop.unbound");
                  return (
                    <button
                      key={s.id}
                      className={`cw-ws-clip${track === "result" && !ready && !placedCandidate ? " is-pending" : ""}`}
                      aria-pressed={
                        selection.track === track && selectedIds.has(s.id)
                      }
                      data-segment-id={s.id}
                      title={`${index + 1} · ${clock(s.start)}–${clock(s.end)} · ${label}`}
                      style={{
                        left: `${(s.start / duration) * 100}%`,
                        width: `${((s.end - s.start) / duration) * 100}%`,
                      }}
                      onClick={(e) => {
                        const multi = e.ctrlKey || e.metaKey;
                        const selected =
                          multi && selection.track === track
                            ? selectedIds.has(s.id)
                              ? ids.filter((id) => id !== s.id)
                              : [...ids, s.id]
                            : [s.id];
                        setSelection({ track, ids: selected });
                        if (multi) onSelect(s.id);
                        else onSeek(s.start);
                        root.current?.focus({ preventScroll: true });
                      }}
                      onContextMenu={(e) => {
                        e.preventDefault();
                        e.stopPropagation();
                        const selected =
                          selection.track === track && selectedIds.has(s.id)
                            ? ids
                            : [s.id];
                        setSelection({ track, ids: selected });
                        onSelect(s.id);
                        setShowCandidates(false);
                        setMenu({
                          x: Math.min(e.clientX, innerWidth - 240),
                          y: Math.min(e.clientY, innerHeight - 135),
                          track,
                          ids: selected,
                        });
                      }}
                    >
                      <CanvasIcon name="video" size={13} />
                      <span>
                        {index + 1} · {label}
                      </span>
                      <small>{(s.end - s.start).toFixed(2)}s</small>
                    </button>
                  );
                })}
                {playhead(track === "source" ? 1 : 2)}
              </div>
            </div>
          ))}
        </div>
      </div>
      {menu &&
        createPortal(
          <div ref={menuRef}>
            <CanvasContextMenu
              x={menu.x}
              y={menu.y}
              className="cw-ws-track-menu cw-editing-theme"
              onKeyDown={(e) => {
                e.stopPropagation();
                if (e.key === "Escape") {
                  setMenu(undefined);
                  root.current?.focus();
                }
                if (e.key === "ArrowDown" || e.key === "ArrowUp") {
                  e.preventDefault();
                  moveMenuFocus(e.currentTarget, e.key === "ArrowDown" ? 1 : -1);
                }
              }}
            >
              {menu.track === "source" ? (
                <>
                  <button
                    role="menuitem"
                    disabled={busy || !splitId(menu.ids)}
                    onClick={() => edit("split", menu.ids)}
                  >
                    {t("workshop.split")}
                  </button>
                  <button
                    role="menuitem"
                    disabled={busy || !canMerge(menu.ids)}
                    onClick={() => edit("merge", menu.ids)}
                  >
                    {t("workshop.merge")}
                  </button>
                  <button
                    role="menuitem"
                    disabled={busy}
                    onClick={() => edit("keep", menu.ids)}
                  >
                    {t("workshop.keepToResult")}
                  </button>
                </>
              ) : (
                <>
                  <button
                    role="menuitem"
                    disabled={busy || menuSegment?.intent === "keep"}
                    onPointerEnter={() => setShowCandidates(false)}
                    onClick={() => edit("keep", menu.ids, true)}
                  >
                    {t("workshop.replaceWithSource")}
                  </button>
                  {menu.ids.length === 1 && menuSegment?.intent === "keep" && (
                    <button
                      role="menuitem"
                      disabled={busy}
                      onPointerEnter={() => setShowCandidates(false)}
                      onClick={() => edit("deleteResult", menu.ids)}
                    >
                      {t("workshop.unkeep")}
                    </button>
                  )}
                  <button
                    ref={candidateTrigger}
                    role="menuitem"
                    className="cw-ws-track-submenu-trigger"
                    aria-haspopup="menu"
                    aria-expanded={showCandidates && menuCandidates.length > 0}
                    disabled={busy || menu.ids.length > 1 || !menuCandidates.length}
                    title={menu.ids.length > 1 ? t("workshop.changeCandidateSingleOnly") : undefined}
                    onPointerEnter={() => setShowCandidates(false)}
                    onClick={() => setShowCandidates(true)}
                    onKeyDown={(e) => {
                      if (e.key !== "ArrowRight" && e.key !== "Enter" && e.key !== " ") return;
                      e.preventDefault();
                      setShowCandidates(true);
                      requestAnimationFrame(() => candidateMenu.current?.querySelector("button")?.focus());
                    }}
                  >
                    <span>{t("workshop.changeCandidate")}</span>
                    <CanvasIcon name="chevronRight" size={14} />
                  </button>
                  <button
                    role="menuitem"
                    disabled={busy || !canAdoptAll}
                    onPointerEnter={() => setShowCandidates(false)}
                    onClick={() => {
                      if (!menu.ids.length) return;
                      setMenu(undefined);
                      if (menu.ids.length > 1) onAdoptMany(menu.ids);
                      else if (menuSegment && currentCandidate)
                        onCandidate("adopt", menuSegment.id, currentCandidate.id);
                      root.current?.focus({ preventScroll: true });
                    }}
                  >
                    {menu.ids.length > 1
                      ? t("workshop.adoptSelectedClips", { count: menu.ids.length })
                      : t("workshop.adoptCurrentClip")}
                  </button>
                </>
              )}
            </CanvasContextMenu>
            {showCandidates && menuSegment && menuCandidates.length > 0 && (
              <div ref={candidateMenu}>
                <CanvasContextMenu
                  x={menu.x}
                  y={menu.y}
                  anchor={candidateTrigger.current}
                  className="cw-ws-track-menu cw-ws-track-submenu cw-editing-theme"
                  aria-label={t("workshop.changeCandidate")}
                  onKeyDown={(e) => {
                    e.stopPropagation();
                    if (e.key === "Escape" || e.key === "ArrowLeft") {
                      e.preventDefault();
                      setShowCandidates(false);
                      candidateTrigger.current?.focus();
                    }
                    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
                      e.preventDefault();
                      moveMenuFocus(e.currentTarget, e.key === "ArrowDown" ? 1 : -1);
                    }
                  }}
                >
                  {menuCandidates.map(({ run, number: index }) => (
                    <button
                      key={run.id}
                      role="menuitemradio"
                      aria-checked={currentId === run.id}
                      disabled={busy}
                      onClick={() => {
                        setMenu(undefined);
                        if (currentId !== run.id) onCandidate("selectCandidate", menuSegment.id, run.id);
                        root.current?.focus({ preventScroll: true });
                      }}
                    >
                      {currentId === run.id && <CanvasIcon name="check" size={12} />}
                      {t(run.combinedPreview ? "workshop.imageAndVideo" : "workshop.video")} {index} · {status(run)}
                    </button>
                  ))}
                </CanvasContextMenu>
              </div>
            )}
          </div>,
          document.body,
        )}
    </div>
  );
}
