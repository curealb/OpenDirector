import { useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { useI18n } from "../../i18n/I18nProvider.tsx";
import type { MotionData, MotionInputData } from "./motionPresets.ts";
import {
  DEFAULT_WEB_EXIT_DURATION,
  type MotionWebClipInfo,
  type MotionWebClipOverride,
} from "./motionWebDoc.ts";
import {
  buildCompactTimelineRows,
  buildVerticalDropLanePatches,
  classifyClipLane,
  computeSelectedMotionClipVisualBounds,
  computeTimelineVisualBounds,
  computeVerticalDropTargetFromGeometry,
  computeVerticalProbeY,
  packClipsIntoLanes,
  pickPrimaryUnlockedClipForSegment,
  resolveMoveDragAxes,
  shouldSuppressSummarySegment,
  toPackedClip,
  type LaneDropTarget,
  type PackedClip,
  type SceneSegment,
  type TimelineRenderRow,
  type TimelineVisualBounds,
} from "./motionTimelineLayout.ts";

export {
  buildVerticalDropLanePatches,
  computeTimelineVisualBounds,
  computeVerticalDropTargetFromGeometry,
};

export interface MotionTimelineSegment {
  id: string;
  label: string;
  start: number;
  end: number;
  elementIds: string[];
}

export interface MotionTimelinePanelProps {
  draft: MotionData;
  clips: MotionWebClipInfo[];
  time: number;
  playing: boolean;
  busy: boolean;
  selectedElementIds: string[];
  selectedSegmentId?: string | null;
  hoveredElementId: string | null;
  canUndo: boolean;
  canRedo: boolean;
  connectedAudios: MotionInputData[];
  connectedVideos: MotionInputData[];
  onTogglePlay: () => void;
  onSeek: (nextTime: number) => void;
  onUndo: () => void;
  onRedo: () => void;
  onSelectIds: (ids: string[], autoSeekIfOffPlayhead?: boolean) => void;
  onSelectSegment?: (segment: MotionTimelineSegment | null) => void;
  onHover: (id: string | null) => void;
  onPatchClip: (id: string, patch: Partial<MotionWebClipOverride>, coalesceTag?: string) => void;
  onPatchClips: (
    patches: Array<{ id: string; patch: Partial<MotionWebClipOverride> }>,
    coalesceTag?: string,
  ) => void;
  onMoveClipWithDuration: (
    clipId: string,
    patch: Partial<MotionWebClipOverride>,
    nextDuration: number,
    coalesceTag: string,
  ) => void;
  onSplitSelected: () => void;
  onDeleteSelected: () => void;
  onChangeDuration: (duration: number) => void;
}

type TrackKind = "text" | "visual" | "media" | "audio" | "scene" | "selected";

interface ClipDragState {
  mode: "move" | "move-segment" | "trim-left" | "trim-right";
  dragKey: string;
  clip: MotionWebClipInfo;
  clipIds: string[];
  clipKind: "text" | "visual" | "media";
  origRowIndex: number;
  origRowClipCount: number;
  origStart: number;
  origEnd: number;
  origMediaOffset: number;
  lastStart: number;
  lastEnd: number;
  hasExplicitEnd: boolean;
  startClientX: number;
  startClientY: number;
  grabOffsetY: number;
  moved: boolean;
  horizontalUnlocked: boolean;
  verticalActive: boolean;
  dragEl: HTMLDivElement | null;
  segmentForClick?: SceneSegment;
}

const TRACK_HEADER_WIDTH = 80;
const MIN_ZOOM_PX = 36;
const MAX_ZOOM_PX = 180;
const MIN_CLIP_SPAN = 0.25;
const MAX_COLLAPSED_TEXT_ROWS = 3;

function clamp(v: number, lo: number, hi: number): number {
  if (!Number.isFinite(v)) return lo;
  return Math.max(lo, Math.min(hi, v));
}

function formatTimecode(sec: number): string {
  const safe = Number.isFinite(sec) && sec >= 0 ? sec : 0;
  const mins = Math.floor(safe / 60);
  const rem = safe - mins * 60;
  const wholeSecs = Math.floor(rem);
  const tenths = Math.floor((rem - wholeSecs) * 10 + 1e-6);
  return `${String(mins).padStart(2, "0")}:${String(wholeSecs).padStart(2, "0")}.${tenths}`;
}

function TrackIcon({ kind }: { kind: TrackKind }) {
  if (kind === "selected") {
    return (
      <svg width="13" height="13" viewBox="0 0 14 14" fill="none" aria-hidden="true">
        <path
          d="M7 1.5L8.4 5.6L12.5 7L8.4 8.4L7 12.5L5.6 8.4L1.5 7L5.6 5.6L7 1.5Z"
          stroke="currentColor"
          strokeWidth="1.25"
          strokeLinejoin="round"
        />
      </svg>
    );
  }
  if (kind === "scene") {
    return (
      <svg width="14" height="14" viewBox="0 0 14 14" fill="none" aria-hidden="true">
        <rect
          x="1.75"
          y="2.5"
          width="10.5"
          height="9"
          rx="1.8"
          stroke="currentColor"
          strokeWidth="1.3"
        />
        <path
          d="M1.75 5.25H12.25M4.5 2.5L3.5 5.25M8 2.5L7 5.25M11.25 2.5L10.25 5.25"
          stroke="currentColor"
          strokeWidth="1.2"
          strokeLinecap="round"
        />
      </svg>
    );
  }
  if (kind === "text") {
    return (
      <svg width="14" height="14" viewBox="0 0 14 14" fill="none" aria-hidden="true">
        <path
          d="M2.5 3.25H11.5M7 3.25V11.25M5.25 11.25H8.75"
          stroke="currentColor"
          strokeWidth="1.45"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      </svg>
    );
  }
  if (kind === "media") {
    return (
      <svg width="14" height="14" viewBox="0 0 14 14" fill="none" aria-hidden="true">
        <rect
          x="1.75"
          y="2.75"
          width="10.5"
          height="8.5"
          rx="1.8"
          stroke="currentColor"
          strokeWidth="1.35"
        />
        <path d="M5.75 5.25L9.25 7L5.75 8.75V5.25Z" fill="currentColor" />
      </svg>
    );
  }
  if (kind === "audio") {
    return (
      <svg width="14" height="14" viewBox="0 0 14 14" fill="none" aria-hidden="true">
        <path
          d="M5.5 10.25V3.75L11.25 2.5V9"
          stroke="currentColor"
          strokeWidth="1.35"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
        <circle cx="4.25" cy="10.25" r="1.5" stroke="currentColor" strokeWidth="1.3" />
        <circle cx="10" cy="9" r="1.5" stroke="currentColor" strokeWidth="1.3" />
      </svg>
    );
  }
  return (
    <svg width="14" height="14" viewBox="0 0 14 14" fill="none" aria-hidden="true">
      <path
        d="M7 1.75L12 5L7 8.25L2 5L7 1.75Z"
        stroke="currentColor"
        strokeWidth="1.3"
        strokeLinejoin="round"
      />
      <path
        d="M2 8.25L7 11.5L12 8.25"
        stroke="currentColor"
        strokeWidth="1.3"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

export function MotionTimelinePanel({
  draft,
  clips,
  time,
  playing,
  busy,
  selectedElementIds,
  selectedSegmentId,
  hoveredElementId,
  canUndo,
  canRedo,
  connectedAudios,
  connectedVideos,
  onTogglePlay,
  onSeek,
  onUndo,
  onRedo,
  onSelectIds,
  onSelectSegment,
  onHover,
  onPatchClip,
  onPatchClips,
  onMoveClipWithDuration,
  onSplitSelected,
  onDeleteSelected,
  onChangeDuration,
}: MotionTimelinePanelProps) {
  const { t } = useI18n();
  const safeDuration =
    typeof draft.duration === "number" && Number.isFinite(draft.duration) && draft.duration > 0
      ? draft.duration
      : 6;
  const safeTime = clamp(time, 0, safeDuration);

  const fitKey = `${draft.presetId ?? ""}:${safeDuration}`;
  const computeFitPxPerSec = (containerWidth: number, durationSec: number): number => {
    const usableW = Math.max(240, containerWidth - TRACK_HEADER_WIDTH - 56);
    return clamp(Math.floor(usableW / Math.max(2, durationSec)), MIN_ZOOM_PX, 120);
  };

  const [pxPerSec, setPxPerSec] = useState<number>(() => computeFitPxPerSec(800, safeDuration));
  const [durationDraft, setDurationDraft] = useState<string>(() => String(Number(safeDuration.toFixed(1))));
  const [bodyWidth, setBodyWidth] = useState<number>(800);
  const [bodyHeight, setBodyHeight] = useState<number>(188);
  const [layersExpanded, setLayersExpanded] = useState<boolean>(false);
  const [textLanesExpanded, setTextLanesExpanded] = useState<boolean>(false);
  const [activeDragVisual, setActiveDragVisual] = useState<{
    dragKey: string;
    origRowIndex: number;
  } | null>(null);
  const [dropPreview, setDropPreview] = useState<LaneDropTarget | null>(null);

  const bodyRef = useRef<HTMLDivElement | null>(null);
  const rulerRef = useRef<HTMLDivElement | null>(null);
  const tracksRef = useRef<HTMLDivElement | null>(null);
  const newLaneZoneRef = useRef<HTMLDivElement | null>(null);
  const scrubbingRef = useRef<boolean>(false);
  const scrubRafRef = useRef<number | null>(null);
  const scrubPendingXRef = useRef<number | null>(null);
  const clipDragRef = useRef<ClipDragState | null>(null);
  const verticalDropRef = useRef<LaneDropTarget | null>(null);
  const userZoomedForKeyRef = useRef<string | null>(null);
  const lastFitKeyRef = useRef<string>(fitKey);

  useEffect(() => {
    setDurationDraft(String(Number(safeDuration.toFixed(1))));
  }, [safeDuration]);

  useEffect(() => {
    if (clipDragRef.current) {
      lastFitKeyRef.current = fitKey;
      userZoomedForKeyRef.current = fitKey;
      return;
    }
    const switched = lastFitKeyRef.current !== fitKey;
    if (switched) {
      lastFitKeyRef.current = fitKey;
      userZoomedForKeyRef.current = null;
      if (bodyRef.current) bodyRef.current.scrollLeft = 0;
    }
    if (userZoomedForKeyRef.current !== fitKey) {
      setPxPerSec(computeFitPxPerSec(bodyWidth, safeDuration));
    }
  }, [fitKey, bodyWidth, safeDuration]);

  useEffect(() => {
    const node = bodyRef.current;
    if (!node) return;
    const measure = () => {
      const w = node.clientWidth;
      const h = node.clientHeight;
      if (w > 60) setBodyWidth(w);
      if (h > 40) setBodyHeight(h);
    };
    measure();
    if (typeof ResizeObserver !== "undefined") {
      const ro = new ResizeObserver(measure);
      ro.observe(node);
      return () => ro.disconnect();
    }
    return undefined;
  }, []);

  const selectedSet = useMemo(() => new Set(selectedElementIds), [selectedElementIds]);
  const selectedClips = useMemo(
    () => clips.filter((c) => selectedSet.has(c.id)),
    [clips, selectedSet],
  );

  const canSplit = useMemo(() => {
    if (busy || selectedClips.length !== 1) return false;
    const c = selectedClips[0];
    if (!c || c.locked) return false;
    return safeTime > c.start + MIN_CLIP_SPAN && safeTime < c.end - MIN_CLIP_SPAN;
  }, [busy, selectedClips, safeTime]);

  const canDelete = useMemo(() => {
    if (busy || selectedClips.length === 0) return false;
    return selectedClips.some((c) => !c.locked);
  }, [busy, selectedClips]);

  const sceneLanes = useMemo(() => packClipsIntoLanes(clips), [clips]);
  const totalClips = clips.length;

  const compactAllRows = useMemo(
    () => buildCompactTimelineRows(clips, sceneLanes, safeDuration, t("motion.timeline.sceneFallback")),
    [clips, sceneLanes, safeDuration, t],
  );

  const expandedAllRows = useMemo<TimelineRenderRow[]>(
    () =>
      sceneLanes.map((lane) => ({
        id: lane.key,
        mode: "clips",
        kind: lane.kind,
        isFirstOfKind: lane.isFirstOfKind,
        clips: lane.clips,
      })),
    [sceneLanes],
  );

  const allRenderRows = layersExpanded ? expandedAllRows : compactAllRows;

  const compactTextRowIndices = useMemo(() => {
    if (layersExpanded) return [] as number[];
    const indices: number[] = [];
    compactAllRows.forEach((row, idx) => {
      if (row.mode === "clips" && row.kind === "text") indices.push(idx);
    });
    return indices;
  }, [layersExpanded, compactAllRows]);

  const canFoldTextLanes = !layersExpanded && compactTextRowIndices.length > MAX_COLLAPSED_TEXT_ROWS;
  const isTextLanesFolded = canFoldTextLanes && !textLanesExpanded;

  const { visibleRows, visibleToFullIndex, hiddenTextLaneCount, firstTextVisibleIndex } = useMemo(() => {
    if (!isTextLanesFolded) {
      const firstTxt = allRenderRows.findIndex((r) => r.mode === "clips" && r.kind === "text");
      return {
        visibleRows: allRenderRows,
        visibleToFullIndex: allRenderRows.map((_, idx) => idx),
        hiddenTextLaneCount: 0,
        firstTextVisibleIndex: firstTxt,
      };
    }

    const keptTextIndices = compactTextRowIndices.slice(0, MAX_COLLAPSED_TEXT_ROWS);
    const hiddenTextIndices = compactTextRowIndices.slice(MAX_COLLAPSED_TEXT_ROWS);
    const selectedHiddenIdx = hiddenTextIndices.find((fullIdx) =>
      compactAllRows[fullIdx].clips.some((item) => selectedSet.has(item.clip.id)),
    );
    const finalKeptText =
      selectedHiddenIdx !== undefined
        ? [...keptTextIndices.slice(0, MAX_COLLAPSED_TEXT_ROWS - 1), selectedHiddenIdx]
        : keptTextIndices;
    const keptTextSet = new Set(finalKeptText);
    const hiddenTextSet = new Set(
      compactTextRowIndices.filter((fullIdx) => !keptTextSet.has(fullIdx)),
    );

    const outRows: TimelineRenderRow[] = [];
    const mapping: number[] = [];
    compactAllRows.forEach((row, fullIdx) => {
      if (hiddenTextSet.has(fullIdx)) return;
      outRows.push(row);
      mapping.push(fullIdx);
    });
    const relabeled = outRows.map((row, idx) => ({
      ...row,
      isFirstOfKind: idx === 0 || outRows[idx - 1].kind !== row.kind,
    }));
    const firstTxt = relabeled.findIndex((r) => r.mode === "clips" && r.kind === "text");
    return {
      visibleRows: relabeled,
      visibleToFullIndex: mapping,
      hiddenTextLaneCount: hiddenTextSet.size,
      firstTextVisibleIndex: firstTxt,
    };
  }, [allRenderRows, compactAllRows, compactTextRowIndices, isTextLanesFolded, selectedSet]);

  const selectedMotionClip = useMemo<PackedClip | null>(() => {
    if (layersExpanded) return null;
    const found = selectedClips.find((c) => c.track === "motion");
    if (!found) return null;
    return toPackedClip(found);
  }, [layersExpanded, selectedClips]);

  const audioTrackItems = useMemo(() => {
    const items: Array<{ id: string; title: string; duration: number; kind: "audio" | "video" }> = [];
    for (const entry of connectedAudios) {
      if (!entry.resource.src) continue;
      items.push({
        id: entry.id,
        title: entry.resource.title || t("motion.timeline.trackAudio"),
        duration:
          typeof entry.resource.durationSeconds === "number" &&
          Number.isFinite(entry.resource.durationSeconds) &&
          entry.resource.durationSeconds > 0
            ? Math.min(safeDuration, entry.resource.durationSeconds)
            : safeDuration,
        kind: "audio",
      });
    }
    if ((draft.videoAudioVolume ?? 1) > 0.001) {
      for (const entry of connectedVideos) {
        if (!entry.resource.src) continue;
        items.push({
          id: `${entry.id}-vaudio`,
          title: entry.resource.title || t("motion.timeline.trackAudio"),
          duration:
            typeof entry.resource.durationSeconds === "number" &&
            Number.isFinite(entry.resource.durationSeconds) &&
            entry.resource.durationSeconds > 0
              ? Math.min(safeDuration, entry.resource.durationSeconds)
              : safeDuration,
          kind: "video",
        });
      }
    }
    return items;
  }, [connectedAudios, connectedVideos, draft.videoAudioVolume, safeDuration, t]);

  const timelineContentW = Math.max(
    Math.max(320, bodyWidth - TRACK_HEADER_WIDTH),
    Math.ceil(safeDuration * pxPerSec) + 56,
  );

  const visibleRowCount = visibleRows.length + (audioTrackItems.length > 0 ? 1 : 0);

  const laneMetrics = useMemo(() => {
    const baseLaneH = layersExpanded ? 34 : 31;
    const baseGap = 4;
    const minLaneH = 20;
    const usableH = Math.max(60, bodyHeight - 26 - 10);
    let laneH = baseLaneH;
    let gap = baseGap;
    if (visibleRowCount > 0) {
      const needed = visibleRowCount * baseLaneH + Math.max(0, visibleRowCount - 1) * baseGap;
      if (needed > usableH) {
        gap = usableH < visibleRowCount * 26 ? 2 : 3;
        const fitH = Math.floor(
          (usableH - Math.max(0, visibleRowCount - 1) * gap) / visibleRowCount,
        );
        laneH = clamp(fitH, minLaneH, baseLaneH);
      }
    }
    const clipInset = laneH <= 23 ? 1 : laneH <= 27 ? 1.5 : 2;
    const clipRadius = laneH <= 23 ? 5 : laneH <= 27 ? 6 : 7;
    const clipFont = laneH <= 23 ? 10.5 : laneH <= 27 ? 11 : 11.5;
    const metaFont = laneH <= 25 ? 9.5 : 10;
    const labelFont = laneH <= 25 ? 10.5 : 11;
    const trimH = laneH <= 23 ? 10 : laneH <= 27 ? 12 : 14;
    return { laneH, gap, clipInset, clipRadius, clipFont, metaFont, labelFont, trimH };
  }, [bodyHeight, layersExpanded, visibleRowCount]);

  const latestCallbacksRef = useRef({
    onSeek,
    onSelectIds,
    onSelectSegment,
    onPatchClip,
    onPatchClips,
    onMoveClipWithDuration,
    onChangeDuration,
    safeDuration,
    safeTime,
    pxPerSec,
    layersExpanded,
    allRenderRows,
    visibleRows,
    visibleToFullIndex,
    isTextLanesFolded,
  });
  latestCallbacksRef.current = {
    onSeek,
    onSelectIds,
    onSelectSegment,
    onPatchClip,
    onPatchClips,
    onMoveClipWithDuration,
    onChangeDuration,
    safeDuration,
    safeTime,
    pxPerSec,
    layersExpanded,
    allRenderRows,
    visibleRows,
    visibleToFullIndex,
    isTextLanesFolded,
  };

  const rulerTicks = useMemo(() => {
    const majorStep = pxPerSec >= 100 ? 1 : pxPerSec >= 56 ? 2 : 5;
    const minorStep = majorStep === 1 ? 0.5 : 1;
    const ticks: Array<{ sec: number; major: boolean }> = [];
    const maxTick = Math.ceil(safeDuration);
    const steps = Math.round(maxTick / minorStep);
    for (let i = 0; i <= steps; i++) {
      const sec = Math.round(i * minorStep * 100) / 100;
      if (sec > maxTick + 0.001) break;
      const major =
        Math.abs(sec % majorStep) < 1e-4 || Math.abs((sec % majorStep) - majorStep) < 1e-4;
      ticks.push({ sec, major });
    }
    return ticks;
  }, [safeDuration, pxPerSec]);

  const snapTimeWith = (
    raw: number,
    altKey: boolean,
    dur: number,
    curTime: number,
    zoomPx: number,
  ): number => {
    const bounded = clamp(raw, 0, dur);
    if (altKey) return Math.round(bounded * 100) / 100;
    const playheadSnapThreshold = 8 / zoomPx;
    if (Math.abs(bounded - curTime) <= playheadSnapThreshold) {
      return Math.round(curTime * 100) / 100;
    }
    return Math.round(bounded * 10) / 10;
  };

  const seekFromClientX = (clientX: number, immediate = false) => {
    const apply = (xPos: number) => {
      const rulerEl = rulerRef.current;
      if (!rulerEl) return;
      const { safeDuration: dur, pxPerSec: zoomPx, onSeek: seek } = latestCallbacksRef.current;
      const rect = rulerEl.getBoundingClientRect();
      const x = xPos - rect.left;
      const nextSec = clamp(x / zoomPx, 0, dur);
      seek(Math.round(nextSec * 100) / 100);
    };
    if (immediate) {
      if (scrubRafRef.current !== null) {
        cancelAnimationFrame(scrubRafRef.current);
        scrubRafRef.current = null;
      }
      scrubPendingXRef.current = null;
      apply(clientX);
      return;
    }
    scrubPendingXRef.current = clientX;
    if (scrubRafRef.current === null) {
      scrubRafRef.current = requestAnimationFrame(() => {
        scrubRafRef.current = null;
        const pending = scrubPendingXRef.current;
        scrubPendingXRef.current = null;
        if (pending !== null) apply(pending);
      });
    }
  };

  const updateVerticalDropPreview = (next: LaneDropTarget | null) => {
    const prev = verticalDropRef.current;
    const unchanged =
      prev === null && next === null
        ? true
        : prev !== null &&
          next !== null &&
          prev.kind === next.kind &&
          (prev.kind === "merge" && next.kind === "merge"
            ? prev.targetRowIndex === next.targetRowIndex
            : prev.kind === "insert" &&
              next.kind === "insert" &&
              prev.insertIndex === next.insertIndex &&
              Math.abs(prev.beamTopPx - next.beamTopPx) < 1);
    if (unchanged) return;
    verticalDropRef.current = next;
    setDropPreview(next);
  };

  const computeVerticalDropTarget = (
    probeY: number,
    drag: ClipDragState,
  ): LaneDropTarget | null => {
    const tracksEl = tracksRef.current;
    if (!tracksEl) return null;
    const { visibleRows: rowsData, layersExpanded: expanded } = latestCallbacksRef.current;
    if (rowsData.length === 0) return null;

    const tracksRect = tracksEl.getBoundingClientRect();
    const rowNodes = Array.from(
      tracksEl.querySelectorAll<HTMLElement>("[data-timeline-row-index]"),
    );
    if (rowNodes.length === 0) return null;

    const measured = rowNodes
      .map((el) => {
        const rect = el.getBoundingClientRect();
        return {
          rowIndex: Number(el.dataset.timelineRowIndex),
          top: rect.top,
          bottom: rect.bottom,
          height: rect.height,
        };
      })
      .filter((entry) => Number.isInteger(entry.rowIndex) && entry.rowIndex >= 0);

    const newZoneRect = newLaneZoneRef.current?.getBoundingClientRect();

    return computeVerticalDropTargetFromGeometry({
      probeY,
      tracksTop: tracksRect.top,
      measured,
      rowsData,
      drag,
      layersExpanded: expanded,
      newZoneTop: newZoneRect ? newZoneRect.top : null,
    });
  };

  const commitVerticalDrop = (drag: ClipDragState, target: LaneDropTarget) => {
    const {
      allRenderRows: fullRows,
      visibleToFullIndex: visMap,
      isTextLanesFolded: folded,
      onPatchClips: patchClips,
    } = latestCallbacksRef.current;

    const patches = buildVerticalDropLanePatches(fullRows, visMap, drag.clipIds, target);
    if (patches.length === 0) return;

    if (folded && drag.clipKind === "text" && target.kind === "insert") {
      setTextLanesExpanded(true);
    }

    const tag = drag.horizontalUnlocked
      ? `tl-move:${drag.clip.id}`
      : `tl-lane:${drag.clip.id}:${Date.now()}`;
    patchClips(patches, tag);
  };

  const applyClipDragMove = (clientX: number, clientY: number, altKey: boolean) => {
    const drag = clipDragRef.current;
    if (!drag) return;
    const {
      safeDuration: dur,
      safeTime: curTime,
      pxPerSec: zoomPx,
      onPatchClip: patchClip,
      onMoveClipWithDuration: moveClipWithDuration,
    } = latestCallbacksRef.current;
    const dxPx = clientX - drag.startClientX;
    const dyPx = clientY - drag.startClientY;

    if (drag.mode === "move" || drag.mode === "move-segment") {
      const axes = resolveMoveDragAxes({
        mode: drag.mode,
        verticalActive: drag.verticalActive,
        horizontalUnlocked: drag.horizontalUnlocked,
        dxPx,
        dyPx,
      });
      drag.verticalActive = axes.verticalActive;
      drag.horizontalUnlocked = axes.horizontalUnlocked;
      if (axes.moved) {
        drag.moved = true;
      }
      if (axes.verticalJustActivated) {
        setActiveDragVisual({ dragKey: drag.dragKey, origRowIndex: drag.origRowIndex });
      }

      if (drag.mode === "move" && drag.horizontalUnlocked) {
        const dt = dxPx / zoomPx;
        if (!drag.hasExplicitEnd) {
          const maxStart = Math.max(0, dur - MIN_CLIP_SPAN);
          const rawNextStart = clamp(drag.origStart + dt, 0, maxStart);
          const snappedStart = altKey
            ? Math.round(rawNextStart * 100) / 100
            : Math.abs(rawNextStart - curTime) <= 8 / zoomPx
              ? Math.round(curTime * 100) / 100
              : Math.round(rawNextStart * 10) / 10;
          const nextStart = Number(clamp(snappedStart, 0, maxStart).toFixed(2));
          drag.lastStart = nextStart;
          drag.lastEnd = dur;
          patchClip(drag.clip.id, { start: nextStart }, `tl-move:${drag.clip.id}`);
        } else {
          const span = Math.max(MIN_CLIP_SPAN, drag.origEnd - drag.origStart);
          const maxStart = Math.max(0, 300 - span);
          const rawNextStart = clamp(drag.origStart + dt, 0, maxStart);
          const snappedStart = altKey
            ? Math.round(rawNextStart * 100) / 100
            : Math.abs(rawNextStart - curTime) <= 8 / zoomPx
              ? Math.round(curTime * 100) / 100
              : Math.round(rawNextStart * 10) / 10;
          const nextStart = Number(clamp(snappedStart, 0, maxStart).toFixed(2));
          const nextEnd = Number(Math.min(300, nextStart + span).toFixed(2));
          drag.lastStart = nextStart;
          drag.lastEnd = nextEnd;
          const tag = `tl-move:${drag.clip.id}`;
          if (nextEnd > dur + 0.01) {
            const expandedDur = Number(Math.min(300, Math.ceil(nextEnd * 10) / 10).toFixed(1));
            moveClipWithDuration(drag.clip.id, { start: nextStart, end: nextEnd }, expandedDur, tag);
          } else {
            patchClip(drag.clip.id, { start: nextStart, end: nextEnd }, tag);
          }
        }
      }

      if (drag.verticalActive) {
        if (drag.dragEl) {
          drag.dragEl.style.setProperty("--mt-drag-y", `${Math.round(dyPx)}px`);
        }
        const probeY = computeVerticalProbeY(clientY, drag.grabOffsetY);
        updateVerticalDropPreview(computeVerticalDropTarget(probeY, drag));
      }
      return;
    }

    if (!drag.moved && Math.abs(dxPx) < 3) return;
    drag.moved = true;
    const dt = dxPx / zoomPx;

    if (drag.mode === "trim-left") {
      const maxStart = Math.max(0, drag.origEnd - MIN_CLIP_SPAN);
      const nextStart = clamp(
        snapTimeWith(drag.origStart + dt, altKey, dur, curTime, zoomPx),
        0,
        maxStart,
      );
      const roundedStart = Number(nextStart.toFixed(2));
      const trimPatch: Partial<MotionWebClipOverride> = { start: roundedStart };
      if (drag.clip.isMedia && drag.clip.mediaKind === "video") {
        const deltaTrim = roundedStart - drag.origStart;
        trimPatch.mediaStartOffset = Number(Math.max(0, drag.origMediaOffset + deltaTrim).toFixed(2));
      }
      patchClip(drag.clip.id, trimPatch, `tl-trim-l:${drag.clip.id}`);
      return;
    }

    if (drag.mode === "trim-right") {
      const rawNewEnd = drag.origEnd + dt;
      const snapToEndThreshold = Math.max(0.08, 7 / zoomPx);
      if (rawNewEnd >= dur - snapToEndThreshold) {
        patchClip(drag.clip.id, { end: Number(dur.toFixed(2)) }, `tl-trim-r:${drag.clip.id}`);
        return;
      }
      const newEnd = clamp(
        snapTimeWith(rawNewEnd, altKey, dur, curTime, zoomPx),
        Math.min(dur, drag.origStart + MIN_CLIP_SPAN),
        dur,
      );
      const exitEffect = drag.clip.exitEffect === "none" ? "fade" : drag.clip.exitEffect;
      patchClip(
        drag.clip.id,
        {
          end: Number(newEnd.toFixed(2)),
          exitEffect,
          exitDuration: drag.clip.exitDuration || DEFAULT_WEB_EXIT_DURATION,
        },
        `tl-trim-r:${drag.clip.id}`,
      );
    }
  };

  const finishClipDrag = (cancelled = false) => {
    const drag = clipDragRef.current;
    if (!drag) return;
    clipDragRef.current = null;
    if (drag.dragEl) {
      drag.dragEl.style.removeProperty("--mt-drag-y");
    }
    const target = verticalDropRef.current;
    verticalDropRef.current = null;
    setActiveDragVisual(null);
    setDropPreview(null);

    if (cancelled) return;

    if (drag.mode === "move-segment" && !drag.moved && drag.segmentForClick) {
      const seg = drag.segmentForClick;
      const {
        safeDuration: dur,
        onSeek: seek,
        onSelectIds: selectIds,
        onSelectSegment: selectSeg,
      } = latestCallbacksRef.current;
      const primaryClip = pickPrimaryUnlockedClipForSegment(seg, dur);
      if (primaryClip) {
        selectIds([primaryClip.id], true);
        return;
      }
      const jumpTime = clamp(seg.start + Math.min(1.0, (seg.end - seg.start) * 0.45), 0, dur);
      seek(Math.round(jumpTime * 100) / 100);
      selectSeg?.({
        id: seg.id,
        label: seg.label,
        start: seg.start,
        end: seg.end,
        elementIds: seg.clips.map((c) => c.clip.id),
      });
      return;
    }

    if (drag.verticalActive && target) {
      commitVerticalDrop(drag, target);
    }
  };

  useEffect(() => {
    const onWinMove = (event: PointerEvent) => {
      if (scrubbingRef.current) {
        seekFromClientX(event.clientX);
      } else if (clipDragRef.current) {
        applyClipDragMove(event.clientX, event.clientY, event.altKey);
      }
    };
    const onWinUp = () => {
      scrubbingRef.current = false;
      finishClipDrag(false);
    };
    const onWinCancel = () => {
      scrubbingRef.current = false;
      finishClipDrag(true);
    };
    window.addEventListener("pointermove", onWinMove);
    window.addEventListener("pointerup", onWinUp);
    window.addEventListener("pointercancel", onWinCancel);
    return () => {
      if (scrubRafRef.current !== null) {
        cancelAnimationFrame(scrubRafRef.current);
        scrubRafRef.current = null;
      }
      window.removeEventListener("pointermove", onWinMove);
      window.removeEventListener("pointerup", onWinUp);
      window.removeEventListener("pointercancel", onWinCancel);
    };
  }, []);

  const handleRulerPointerDown = (event: React.PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) return;
    event.preventDefault();
    scrubbingRef.current = true;
    try {
      event.currentTarget.setPointerCapture(event.pointerId);
    } catch {}
    seekFromClientX(event.clientX, true);
  };

  const handleRulerPointerMove = (event: React.PointerEvent<HTMLDivElement>) => {
    if (!scrubbingRef.current) return;
    seekFromClientX(event.clientX);
  };

  const handleRulerPointerUp = (event: React.PointerEvent<HTMLDivElement>) => {
    if (!scrubbingRef.current) return;
    scrubbingRef.current = false;
    try {
      if (event.currentTarget.hasPointerCapture(event.pointerId)) {
        event.currentTarget.releasePointerCapture(event.pointerId);
      }
    } catch {}
  };

  const beginClipDrag = (
    event: React.PointerEvent<HTMLDivElement>,
    item: PackedClip,
    mode: "move" | "trim-left" | "trim-right",
    rowIndex: number,
    rowClipCount: number,
  ) => {
    if (event.button !== 0) return;
    event.stopPropagation();
    event.preventDefault();

    if (mode === "move" && (event.shiftKey || event.metaKey || event.ctrlKey)) {
      const next = selectedSet.has(item.clip.id)
        ? selectedElementIds.filter((id) => id !== item.clip.id)
        : [...selectedElementIds, item.clip.id];
      onSelectIds(next, false);
      return;
    }

    onSelectIds([item.clip.id], true);
    if (busy || item.clip.locked) return;

    const rect = event.currentTarget.getBoundingClientRect();
    const grabOffsetY =
      mode === "move" && rect.height > 0 ? event.clientY - (rect.top + rect.height / 2) : 0;

    clipDragRef.current = {
      mode,
      dragKey: item.clip.id,
      clip: item.clip,
      clipIds: [item.clip.id],
      clipKind: classifyClipLane(item.clip),
      origRowIndex: rowIndex,
      origRowClipCount: rowClipCount,
      origStart: item.start,
      origEnd: item.end,
      origMediaOffset: item.clip.mediaStartOffset,
      lastStart: item.start,
      lastEnd: item.end,
      hasExplicitEnd: item.hasExplicitEnd,
      startClientX: event.clientX,
      startClientY: event.clientY,
      grabOffsetY,
      moved: false,
      horizontalUnlocked: false,
      verticalActive: false,
      dragEl: mode === "move" ? event.currentTarget : null,
    };
    try {
      event.currentTarget.setPointerCapture(event.pointerId);
    } catch {}
  };

  const beginSegmentDrag = (
    event: React.PointerEvent<HTMLDivElement>,
    seg: SceneSegment,
    rowIndex: number,
    rowClipCount: number,
  ) => {
    if (event.button !== 0 || seg.clips.length === 0) return;
    event.stopPropagation();
    event.preventDefault();
    if (busy) {
      const primaryClip = pickPrimaryUnlockedClipForSegment(seg, safeDuration);
      if (primaryClip) {
        onSelectIds([primaryClip.id], true);
      } else {
        const jumpTime = clamp(seg.start + Math.min(1.0, (seg.end - seg.start) * 0.45), 0, safeDuration);
        onSeek(Math.round(jumpTime * 100) / 100);
        onSelectSegment?.({
          id: seg.id,
          label: seg.label,
          start: seg.start,
          end: seg.end,
          elementIds: seg.clips.map((c) => c.clip.id),
        });
      }
      return;
    }
    const anchor = seg.clips[0].clip;
    const rect = event.currentTarget.getBoundingClientRect();
    const grabOffsetY = rect.height > 0 ? event.clientY - (rect.top + rect.height / 2) : 0;

    clipDragRef.current = {
      mode: "move-segment",
      dragKey: seg.id,
      clip: anchor,
      clipIds: seg.clips.map((c) => c.clip.id),
      clipKind: "visual",
      origRowIndex: rowIndex,
      origRowClipCount: rowClipCount,
      origStart: seg.start,
      origEnd: seg.end,
      origMediaOffset: 0,
      lastStart: seg.start,
      lastEnd: seg.end,
      hasExplicitEnd: true,
      startClientX: event.clientX,
      startClientY: event.clientY,
      grabOffsetY,
      moved: false,
      horizontalUnlocked: false,
      verticalActive: false,
      dragEl: event.currentTarget,
      segmentForClick: seg,
    };
    try {
      event.currentTarget.setPointerCapture(event.pointerId);
    } catch {}
  };

  const handleClipPointerMove = (event: React.PointerEvent<HTMLDivElement>) => {
    if (!clipDragRef.current) return;
    event.stopPropagation();
    applyClipDragMove(event.clientX, event.clientY, event.altKey);
  };

  const handleClipPointerUp = (event: React.PointerEvent<HTMLDivElement>) => {
    if (!clipDragRef.current) return;
    event.stopPropagation();
    const cancelled = event.type === "pointercancel";
    finishClipDrag(cancelled);
    try {
      if (event.currentTarget.hasPointerCapture(event.pointerId)) {
        event.currentTarget.releasePointerCapture(event.pointerId);
      }
    } catch {}
  };

  const commitDurationInput = (rawValue?: string) => {
    const parsed = Number(rawValue ?? durationDraft);
    if (!Number.isFinite(parsed)) {
      setDurationDraft(String(Number(safeDuration.toFixed(1))));
      return;
    }
    const clamped = Math.round(clamp(parsed, 1, 300) * 10) / 10;
    setDurationDraft(String(clamped));
    if (Math.abs(clamped - safeDuration) > 0.01) {
      onChangeDuration(clamped);
    }
  };

  const trackLabel = (kind: TrackKind): string => {
    if (kind === "selected") return t("motion.timeline.trackSelected");
    if (kind === "scene") return t("motion.timeline.trackMotion");
    if (kind === "text") return t("motion.timeline.trackText");
    if (kind === "media") return layersExpanded ? t("motion.timeline.trackMedia") : t("motion.timeline.trackVideo");
    if (kind === "audio") return t("motion.timeline.trackAudio");
    return layersExpanded ? t("motion.timeline.trackVisual") : t("motion.timeline.trackMotion");
  };

  const renderDraggableClip = (
    item: PackedClip,
    kind: "text" | "visual" | "media",
    rowIndex: number,
    rowClipCount: number,
    forceFocusStyle = false,
    visualBounds?: TimelineVisualBounds,
  ) => {
    const isSelected = selectedSet.has(item.clip.id);
    const isHovered = hoveredElementId === item.clip.id;
    const isDraggingVertical = activeDragVisual?.dragKey === item.clip.id;
    const leftPx = visualBounds ? visualBounds.leftPx : item.start * pxPerSec;
    const widthPx = visualBounds
      ? visualBounds.widthPx
      : Math.max(18, (item.end - item.start) * pxPerSec);
    const isNarrow = widthPx < 84;
    const isMicro = widthPx < 44;
    const showFxDots = widthPx >= 76;
    const hasEnterBadge = showFxDots && item.clip.enterEffect !== "none";
    const hasExitBadge = showFxDots && item.hasExplicitEnd && item.clip.exitEffect !== "none";

    return (
      <div
        key={item.clip.id}
        className={`cw-mt-clip is-kind-${kind}${forceFocusStyle ? " is-focus-clip" : ""}${isNarrow ? " is-narrow" : ""}${isMicro ? " is-micro" : ""}${isSelected ? " is-selected" : ""}${isHovered ? " is-hovered" : ""}${isDraggingVertical ? " is-dragging-vertical" : ""}${item.clip.locked ? " is-locked" : ""}${item.clip.hidden ? " is-hidden" : ""}`}
        data-timeline-clip-id={item.clip.id}
        style={{ left: `${leftPx}px`, width: `${widthPx}px` }}
        title={`${item.clip.name} (${item.start.toFixed(1)}s–${item.end.toFixed(1)}s)`}
        onPointerEnter={() => onHover(item.clip.id)}
        onPointerLeave={() => {
          if (hoveredElementId === item.clip.id) onHover(null);
        }}
        onPointerDown={(e) => beginClipDrag(e, item, "move", rowIndex, rowClipCount)}
        onPointerMove={handleClipPointerMove}
        onPointerUp={handleClipPointerUp}
        onPointerCancel={handleClipPointerUp}
      >
        {!item.clip.locked && (
          <div
            className="cw-mt-trim-handle cw-mt-trim-left"
            data-timeline-trim="left"
            onPointerDown={(e) => beginClipDrag(e, item, "trim-left", rowIndex, rowClipCount)}
            onPointerMove={handleClipPointerMove}
            onPointerUp={handleClipPointerUp}
            onPointerCancel={handleClipPointerUp}
          />
        )}
        <div className="cw-mt-clip-content">
          {hasEnterBadge && <span className="cw-mt-clip-fx-dot is-in" />}
          {item.clip.locked && <span className="cw-mt-clip-lock">🔒</span>}
          <span className="cw-mt-clip-name">{item.clip.name || item.clip.id}</span>
          {widthPx >= 124 && (
            <span className="cw-mt-clip-meta">
              {item.start.toFixed(1)}–{item.end.toFixed(1)}s
            </span>
          )}
          {hasExitBadge && <span className="cw-mt-clip-fx-dot is-out" />}
        </div>
        {!item.clip.locked && (
          <div
            className="cw-mt-trim-handle cw-mt-trim-right"
            data-timeline-trim="right"
            onPointerDown={(e) => beginClipDrag(e, item, "trim-right", rowIndex, rowClipCount)}
            onPointerMove={handleClipPointerMove}
            onPointerUp={handleClipPointerUp}
            onPointerCancel={handleClipPointerUp}
          />
        )}
      </div>
    );
  };

  return (
    <div className="cw-mt-panel">
      <div className="cw-mt-toolbar">
        <div className="cw-mt-toolbar-left">
          <button
            type="button"
            className="cw-mt-tool-btn"
            data-motion-undo="true"
            disabled={busy || !canUndo}
            title={t("motion.editor.undo")}
            aria-label={t("motion.editor.undo")}
            onClick={onUndo}
          >
            <svg width="14" height="14" viewBox="0 0 14 14" fill="none" aria-hidden="true">
              <path
                d="M4.25 4.25L1.75 6.75L4.25 9.25M2.25 6.75H8.5C10.3 6.75 11.75 8.15 11.75 9.85C11.75 10.6 11.45 11.25 11 11.75"
                stroke="currentColor"
                strokeWidth="1.35"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            </svg>
          </button>
          <button
            type="button"
            className="cw-mt-tool-btn"
            data-motion-redo="true"
            disabled={busy || !canRedo}
            title={t("motion.editor.redo")}
            aria-label={t("motion.editor.redo")}
            onClick={onRedo}
          >
            <svg width="14" height="14" viewBox="0 0 14 14" fill="none" aria-hidden="true">
              <path
                d="M9.75 4.25L12.25 6.75L9.75 9.25M11.75 6.75H5.5C3.7 6.75 2.25 8.15 2.25 9.85C2.25 10.6 2.55 11.25 3 11.75"
                stroke="currentColor"
                strokeWidth="1.35"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            </svg>
          </button>
          <span className="cw-mt-toolbar-sep" />
          <button
            type="button"
            className="cw-mt-tool-btn"
            data-timeline-split="true"
            disabled={!canSplit}
            title={t("motion.timeline.split")}
            aria-label={t("motion.timeline.split")}
            onClick={onSplitSelected}
          >
            <svg width="14" height="14" viewBox="0 0 14 14" fill="none" aria-hidden="true">
              <path
                d="M7 1.75V12.25M4.5 4H2.75C2.2 4 1.75 4.45 1.75 5V9C1.75 9.55 2.2 10 2.75 10H4.5M9.5 4H11.25C11.8 4 12.25 4.45 12.25 5V9C12.25 9.55 11.8 10 11.25 10H9.5"
                stroke="currentColor"
                strokeWidth="1.3"
                strokeLinecap="round"
              />
            </svg>
          </button>
          <button
            type="button"
            className="cw-mt-tool-btn is-danger"
            data-timeline-delete="true"
            disabled={!canDelete}
            title={t("motion.el.delete")}
            aria-label={t("motion.el.delete")}
            onClick={onDeleteSelected}
          >
            <svg width="14" height="14" viewBox="0 0 14 14" fill="none" aria-hidden="true">
              <path
                d="M2.5 3.75H11.5M5.25 3.75V2.5C5.25 2.09 5.59 1.75 6 1.75H8C8.41 1.75 8.75 2.09 8.75 2.5V3.75M4 3.75L4.5 11.25C4.54 11.82 5.01 12.25 5.58 12.25H8.42C8.99 12.25 9.46 11.82 9.5 11.25L10 3.75"
                stroke="currentColor"
                strokeWidth="1.3"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            </svg>
          </button>
          {totalClips > 0 && (
            <>
              <span className="cw-mt-toolbar-sep" />
              <button
                type="button"
                className={`cw-mt-expand-btn${layersExpanded ? " is-expanded" : ""}`}
                data-timeline-expand-toggle="true"
                aria-expanded={layersExpanded}
                onClick={() => setLayersExpanded((v) => !v)}
              >
                <span>{layersExpanded ? "▾" : "▸"}</span>
                <span>
                  {layersExpanded
                    ? t("motion.timeline.collapseLayers")
                    : t("motion.timeline.expandLayers", { count: totalClips })}
                </span>
              </button>
            </>
          )}
        </div>

        <div className="cw-mt-toolbar-center">
          <span className="cw-mt-timecode">{formatTimecode(safeTime)}</span>
          <button
            type="button"
            className={`cw-mt-play-btn${playing ? " is-playing" : ""}`}
            data-timeline-play="true"
            title={playing ? t("motion.editor.pause") : t("motion.editor.play")}
            aria-label={playing ? t("motion.editor.pause") : t("motion.editor.play")}
            onClick={onTogglePlay}
          >
            {playing ? (
              <svg width="12" height="12" viewBox="0 0 12 12" fill="none" aria-hidden="true">
                <rect x="2.2" y="1.8" width="2.7" height="8.4" rx="0.8" fill="currentColor" />
                <rect x="7.1" y="1.8" width="2.7" height="8.4" rx="0.8" fill="currentColor" />
              </svg>
            ) : (
              <svg width="12" height="12" viewBox="0 0 12 12" fill="none" aria-hidden="true">
                <path d="M3 1.75L10.25 6L3 10.25V1.75Z" fill="currentColor" />
              </svg>
            )}
          </button>
          <span className="cw-motion-time cw-mt-duration-readout" data-timeline-duration="true">
            {safeTime.toFixed(2)}s / {safeDuration.toFixed(2)}s
          </span>
        </div>

        <div className="cw-mt-toolbar-right">
          <div className="cw-mt-zoom-group" title={t("motion.timeline.zoom")}>
            <button
              type="button"
              className="cw-mt-zoom-btn"
              aria-label="-"
              onClick={() => {
                userZoomedForKeyRef.current = fitKey;
                setPxPerSec((z) => clamp(z - 16, MIN_ZOOM_PX, MAX_ZOOM_PX));
              }}
            >
              −
            </button>
            <input
              type="range"
              className="cw-mt-zoom-slider"
              min={MIN_ZOOM_PX}
              max={MAX_ZOOM_PX}
              step={4}
              value={pxPerSec}
              aria-label={t("motion.timeline.zoom")}
              onChange={(e) => {
                userZoomedForKeyRef.current = fitKey;
                setPxPerSec(clamp(Number(e.target.value), MIN_ZOOM_PX, MAX_ZOOM_PX));
              }}
            />
            <button
              type="button"
              className="cw-mt-zoom-btn"
              aria-label="+"
              onClick={() => {
                userZoomedForKeyRef.current = fitKey;
                setPxPerSec((z) => clamp(z + 16, MIN_ZOOM_PX, MAX_ZOOM_PX));
              }}
            >
              +
            </button>
          </div>
          <label className="cw-mt-duration-box" title={t("motion.timeline.durationLabel")}>
            <span className="cw-mt-duration-label">{t("motion.timeline.durationLabel")}</span>
            <input
              type="number"
              className="cw-mt-duration-input"
              min={1}
              max={300}
              step={0.5}
              disabled={busy}
              value={durationDraft}
              onChange={(e) => {
                setDurationDraft(e.target.value);
                const parsed = Number(e.target.value);
                if (Number.isFinite(parsed) && parsed >= 1 && parsed <= 300) {
                  onChangeDuration(Math.round(parsed * 10) / 10);
                }
              }}
              onBlur={(e) => commitDurationInput(e.currentTarget.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") e.currentTarget.blur();
              }}
            />
            <span className="cw-mt-duration-unit">s</span>
          </label>
        </div>
      </div>

      <div ref={bodyRef} className="cw-mt-body" data-motion-timeline="true">
        <div
          className="cw-mt-scroll-inner"
          style={{ width: `${TRACK_HEADER_WIDTH + timelineContentW}px` }}
        >
          <div className="cw-mt-ruler-row">
            <div className="cw-mt-ruler-corner" style={{ width: `${TRACK_HEADER_WIDTH}px` }} />
            <div
              ref={rulerRef}
              className="cw-mt-ruler"
              data-timeline-ruler="true"
              style={{ width: `${timelineContentW}px` }}
              onPointerDown={handleRulerPointerDown}
              onPointerMove={handleRulerPointerMove}
              onPointerUp={handleRulerPointerUp}
              onPointerCancel={handleRulerPointerUp}
            >
              {rulerTicks.map((tick) => (
                <div
                  key={tick.sec}
                  className={`cw-mt-tick${tick.major ? " is-major" : ""}`}
                  style={{ left: `${tick.sec * pxPerSec}px` }}
                >
                  {tick.major && <span className="cw-mt-tick-label">{tick.sec}s</span>}
                </div>
              ))}
              <div
                className="cw-mt-end-marker"
                style={{ left: `${safeDuration * pxPerSec}px` }}
              />
            </div>
          </div>

          <div
            ref={tracksRef}
            className="cw-mt-tracks"
            data-timeline-mode={layersExpanded ? "expanded" : "compact"}
            data-timeline-lane-height={laneMetrics.laneH}
            style={
              {
                "--mt-lane-h": `${laneMetrics.laneH}px`,
                "--mt-lane-gap": `${laneMetrics.gap}px`,
                "--mt-clip-inset": `${laneMetrics.clipInset}px`,
                "--mt-clip-radius": `${laneMetrics.clipRadius}px`,
                "--mt-clip-font": `${laneMetrics.clipFont}px`,
                "--mt-meta-font": `${laneMetrics.metaFont}px`,
                "--mt-label-font": `${laneMetrics.labelFont}px`,
                "--mt-trim-h": `${laneMetrics.trimH}px`,
              } as CSSProperties
            }
          >
            {visibleRows.length === 0 && audioTrackItems.length === 0 ? (
              <div className="cw-mt-empty" data-timeline-empty="true">
                {t("motion.timeline.emptyTracks")}
              </div>
            ) : (
              <>
                {visibleRows.map((row, rowIdx) => {
                  const isDragSource = activeDragVisual?.origRowIndex === rowIdx;
                  const isDropMerge =
                    dropPreview?.kind === "merge" && dropPreview.targetRowIndex === rowIdx;
                  const trackAttr =
                    row.kind === "media" ? "video" : row.kind === "visual" ? "motion" : "text";
                  const laneKindClass =
                    row.mode === "motion-summary" ? "is-kind-scene" : `is-kind-${row.kind}`;
                  const showTextFoldBtn =
                    !layersExpanded && canFoldTextLanes && rowIdx === firstTextVisibleIndex;
                  const showMotionExpandBtn =
                    !layersExpanded && row.mode === "motion-summary" && row.isFirstOfKind;
                  const rowSelectedMotion =
                    row.mode === "motion-summary" &&
                    selectedMotionClip &&
                    row.clips.some((c) => c.clip.id === selectedMotionClip.clip.id)
                      ? selectedMotionClip
                      : null;

                  return (
                    <div
                      key={row.id}
                      className={`cw-mt-lane ${laneKindClass}${!layersExpanded ? " is-compact-row" : ""}${isDragSource ? " is-drag-source" : ""}${isDropMerge ? " is-drop-merge" : ""}`}
                      data-timeline-track={trackAttr}
                      data-timeline-row-index={rowIdx}
                    >
                      {showTextFoldBtn ? (
                        <button
                          type="button"
                          className="cw-mt-lane-header is-labeled is-toggle"
                          style={{ width: `${TRACK_HEADER_WIDTH}px` }}
                          title={
                            textLanesExpanded
                              ? t("motion.timeline.collapseTexts", {
                                  count: compactTextRowIndices.length,
                                })
                              : t("motion.timeline.expandMoreTexts", {
                                  count: hiddenTextLaneCount,
                                })
                          }
                          aria-expanded={textLanesExpanded}
                          data-timeline-text-toggle="true"
                          onClick={() => setTextLanesExpanded((v) => !v)}
                        >
                          <TrackIcon kind="text" />
                          <span className="cw-mt-lane-label">
                            {t("motion.timeline.trackText")}
                          </span>
                          <span className="cw-mt-lane-caret" aria-hidden="true">
                            {textLanesExpanded ? "▾" : "▸"}
                          </span>
                        </button>
                      ) : showMotionExpandBtn ? (
                        <button
                          type="button"
                          className="cw-mt-lane-header is-labeled is-toggle"
                          style={{ width: `${TRACK_HEADER_WIDTH}px` }}
                          title={t("motion.timeline.trackMotion")}
                          disabled={totalClips === 0}
                          onClick={() => {
                            if (totalClips > 0) setLayersExpanded(true);
                          }}
                        >
                          <TrackIcon kind="scene" />
                          <span className="cw-mt-lane-label">
                            {t("motion.timeline.trackMotion")}
                          </span>
                        </button>
                      ) : (
                        <div
                          className="cw-mt-lane-header is-labeled"
                          style={{ width: `${TRACK_HEADER_WIDTH}px` }}
                          title={trackLabel(row.mode === "motion-summary" ? "scene" : row.kind)}
                        >
                          {row.isFirstOfKind ? (
                            <>
                              <TrackIcon kind={row.mode === "motion-summary" ? "scene" : row.kind} />
                              <span className="cw-mt-lane-label">
                                {trackLabel(row.mode === "motion-summary" ? "scene" : row.kind)}
                              </span>
                            </>
                          ) : (
                            <span className="cw-mt-lane-subdot" />
                          )}
                        </div>
                      )}
                      <div
                        className="cw-mt-lane-track"
                        style={{ width: `${timelineContentW}px` }}
                        onPointerDown={(e) => {
                          if (e.button !== 0) return;
                          seekFromClientX(e.clientX);
                        }}
                      >
                        {row.mode === "motion-summary" ? (() => {
                          const segments = row.segments ?? [];
                          const segmentBounds = computeTimelineVisualBounds(segments, pxPerSec, 28);
                          const selectedBounds = rowSelectedMotion
                            ? computeSelectedMotionClipVisualBounds(
                                rowSelectedMotion,
                                segments,
                                segmentBounds,
                                pxPerSec,
                                18,
                              )
                            : undefined;
                          return (
                            <>
                              {segments.map((seg, segIdx) => {
                                if (shouldSuppressSummarySegment(seg, rowSelectedMotion?.clip.id)) {
                                  return null;
                                }
                                const { leftPx, widthPx } = segmentBounds[segIdx];
                                const isNarrow = widthPx < 84;
                                const isMicro = widthPx < 44;
                                const showCountBadge =
                                  seg.clips.length > 1 ? widthPx >= 112 : widthPx >= 132;
                                const showMetaTime = widthPx >= 184;
                                const isSegmentSelected =
                                  selectedSegmentId === seg.id && selectedElementIds.length === 0;
                                const hasSelectedInside = selectedElementIds.some((id) =>
                                  seg.elementIds.has(id),
                                );
                                const isAtPlayhead =
                                  safeTime >= seg.start - 0.02 && safeTime <= seg.end + 0.02;
                                const isSegDraggingVertical = activeDragVisual?.dragKey === seg.id;
                                return (
                                  <div
                                    key={seg.id}
                                    className={`cw-mt-clip cw-mt-segment${isNarrow ? " is-narrow" : ""}${isMicro ? " is-micro" : ""}${isSegmentSelected ? " is-selected" : ""}${hasSelectedInside ? " is-selected-beat" : ""}${isAtPlayhead ? " is-active-beat" : ""}${isSegDraggingVertical ? " is-dragging-vertical" : ""}`}
                                    data-timeline-segment-id={seg.id}
                                    style={{ left: `${leftPx}px`, width: `${widthPx}px` }}
                                    title={`${seg.label} · ${t("motion.timeline.segmentItems", { count: seg.clips.length })} (${seg.start.toFixed(1)}s–${seg.end.toFixed(1)}s) — ${t("motion.timeline.segmentTip")}`}
                                    onPointerDown={(e) =>
                                      beginSegmentDrag(e, seg, rowIdx, row.clips.length)
                                    }
                                    onPointerMove={handleClipPointerMove}
                                    onPointerUp={handleClipPointerUp}
                                    onPointerCancel={handleClipPointerUp}
                                    onDoubleClick={(e) => {
                                      e.stopPropagation();
                                      setLayersExpanded(true);
                                    }}
                                  >
                                    <div className="cw-mt-clip-content">
                                      <span className="cw-mt-clip-name">{seg.label}</span>
                                      {showCountBadge && (
                                        <span className="cw-mt-segment-count">
                                          {t("motion.timeline.segmentItems", {
                                            count: seg.clips.length,
                                          })}
                                        </span>
                                      )}
                                      {showMetaTime && (
                                        <span className="cw-mt-clip-meta">
                                          {seg.start.toFixed(1)}–{seg.end.toFixed(1)}s
                                        </span>
                                      )}
                                    </div>
                                  </div>
                                );
                              })}
                              {rowSelectedMotion &&
                                renderDraggableClip(
                                  rowSelectedMotion,
                                  "visual",
                                  rowIdx,
                                  row.clips.length,
                                  true,
                                  selectedBounds,
                                )}
                            </>
                          );
                        })() : (() => {
                          const clipBounds = computeTimelineVisualBounds(row.clips, pxPerSec, 18);
                          return row.clips.map((item, clipIdx) =>
                            renderDraggableClip(
                              item,
                              row.kind,
                              rowIdx,
                              row.clips.length,
                              false,
                              clipBounds[clipIdx],
                            ),
                          );
                        })()}
                        {isDropMerge && (
                          <div
                            className="cw-mt-merge-badge-wrap"
                            data-timeline-merge-badge="true"
                            aria-hidden="true"
                          >
                            <span className="cw-mt-merge-badge-pill">
                              {t("motion.timeline.mergeTrackBadge")}
                            </span>
                          </div>
                        )}
                      </div>
                    </div>
                  );
                })}

                {activeDragVisual && (
                  <div
                    ref={newLaneZoneRef}
                    className={`cw-mt-new-lane-zone${dropPreview?.kind === "insert" && dropPreview.insertIndex === visibleRows.length ? " is-active" : ""}`}
                    data-timeline-new-lane-zone="true"
                  >
                    <div
                      className="cw-mt-new-lane-zone-header"
                      style={{ width: `${TRACK_HEADER_WIDTH}px` }}
                    />
                    <div
                      className="cw-mt-new-lane-zone-track"
                      style={{ width: `${timelineContentW}px` }}
                    >
                      {t("motion.timeline.dropNewTrack")}
                    </div>
                  </div>
                )}

                {dropPreview?.kind === "insert" && (
                  <div
                    className="cw-mt-drop-beam"
                    data-timeline-drop-beam="true"
                    style={{ top: `${dropPreview.beamTopPx}px` }}
                  >
                    <span className="cw-mt-drop-beam-pill">
                      {t("motion.timeline.newTrackBadge")}
                    </span>
                  </div>
                )}

                {audioTrackItems.length > 0 && (
                  <div
                    className={`cw-mt-lane is-kind-audio${!layersExpanded ? " is-compact-row" : ""}`}
                    data-timeline-track="audio"
                  >
                    <div
                      className="cw-mt-lane-header is-labeled"
                      style={{ width: `${TRACK_HEADER_WIDTH}px` }}
                      title={t("motion.timeline.trackAudio")}
                    >
                      <TrackIcon kind="audio" />
                      <span className="cw-mt-lane-label">{t("motion.timeline.trackAudio")}</span>
                    </div>
                    <div
                      className="cw-mt-lane-track"
                      style={{ width: `${timelineContentW}px` }}
                      onPointerDown={(e) => {
                        if (e.button !== 0) return;
                        seekFromClientX(e.clientX);
                      }}
                    >
                      {audioTrackItems.map((aud, idx) => (
                        <div
                          key={aud.id}
                          className="cw-mt-clip is-kind-audio is-readonly"
                          style={{
                            left: "0px",
                            width: `${Math.max(36, aud.duration * pxPerSec)}px`,
                            top: idx > 0 ? `${4 + idx * 3}px` : undefined,
                          }}
                        >
                          <div className="cw-mt-clip-content">
                            <span className="cw-mt-clip-name">{aud.title}</span>
                            <span className="cw-mt-clip-meta">{aud.duration.toFixed(1)}s</span>
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </>
            )}
          </div>

          <div
            className="cw-mt-playhead"
            style={{ left: `${TRACK_HEADER_WIDTH + safeTime * pxPerSec}px` }}
          >
            <div
              className="cw-mt-playhead-cap"
              onPointerDown={handleRulerPointerDown}
              onPointerMove={handleRulerPointerMove}
              onPointerUp={handleRulerPointerUp}
              onPointerCancel={handleRulerPointerUp}
            />
            <div className="cw-mt-playhead-line" />
          </div>
        </div>
      </div>
    </div>
  );
}
