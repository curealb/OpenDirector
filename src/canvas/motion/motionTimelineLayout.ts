import type { MotionWebClipInfo, MotionWebClipOverride } from "./motionWebDoc.ts";

export interface PackedClip {
  clip: MotionWebClipInfo;
  start: number;
  end: number;
  hasExplicitEnd: boolean;
}

export interface TimelineLane {
  key: string;
  kind: "text" | "visual" | "media";
  isFirstOfKind: boolean;
  clips: PackedClip[];
  explicitLane?: number;
}

export interface SceneSegment {
  id: string;
  start: number;
  end: number;
  label: string;
  clips: PackedClip[];
  elementIds: Set<string>;
}

export interface TimelineRenderRow {
  id: string;
  mode: "clips" | "motion-summary";
  kind: "text" | "visual" | "media";
  isFirstOfKind: boolean;
  clips: PackedClip[];
  segments?: SceneSegment[];
}

export type LaneDropTarget =
  | { kind: "insert"; insertIndex: number; beamTopPx: number }
  | { kind: "merge"; targetRowIndex: number };

export interface TimelineVisualBounds {
  visStart: number;
  visEnd: number;
  leftPx: number;
  widthPx: number;
}

export interface MeasuredRowRect {
  rowIndex: number;
  top: number;
  bottom: number;
  height: number;
}

export interface VerticalDropDragInfo {
  mode: "move" | "move-segment" | "trim-left" | "trim-right";
  clipIds: readonly string[];
  clipKind: "text" | "visual" | "media";
  origRowIndex: number;
  origRowClipCount: number;
  lastStart: number;
  lastEnd: number;
}

export interface VerticalDropRowInfo {
  mode: "clips" | "motion-summary";
  kind: "text" | "visual" | "media";
  clips: readonly { clip: { id: string }; start: number; end: number }[];
}

export interface ComputeVerticalDropInput {
  probeY: number;
  tracksTop: number;
  measured: readonly MeasuredRowRect[];
  rowsData: readonly VerticalDropRowInfo[];
  drag: VerticalDropDragInfo;
  layersExpanded: boolean;
  newZoneTop?: number | null;
}

export interface MoveDragAxisState {
  mode: "move" | "move-segment";
  verticalActive: boolean;
  horizontalUnlocked: boolean;
  dxPx: number;
  dyPx: number;
}

export interface MoveDragAxisResult {
  verticalActive: boolean;
  horizontalUnlocked: boolean;
  verticalJustActivated: boolean;
  moved: boolean;
}

export const CLIP_COLLIDE_TOLERANCE_SEC = 0.02;
export const CROSSFADE_TOLERANCE_SEC = 0.15;
export const TIMELINE_GUTTER_PX = 2;
export const MERGE_BAND_MIN_REL = 0.15;
export const MERGE_BAND_MAX_REL = 0.85;

function clamp(v: number, lo: number, hi: number): number {
  if (!Number.isFinite(v)) return lo;
  return Math.max(lo, Math.min(hi, v));
}

export function classifyClipLane(clip: MotionWebClipInfo): "text" | "visual" | "media" {
  if (clip.track === "text") return "text";
  if (clip.track === "video" || clip.isMedia) return "media";
  return "visual";
}

export function clipsTimeCollide(
  a: { start: number; end: number },
  b: { start: number; end: number },
): boolean {
  return (
    a.start < b.end - CLIP_COLLIDE_TOLERANCE_SEC &&
    a.end > b.start + CLIP_COLLIDE_TOLERANCE_SEC
  );
}

export function clipsCrossfadeSafeCollide(
  a: { start: number; end: number },
  b: { start: number; end: number },
  maxCrossfadeSec: number = CROSSFADE_TOLERANCE_SEC,
): boolean {
  if (!clipsTimeCollide(a, b)) return false;
  const overlap = Math.min(a.end, b.end) - Math.max(a.start, b.start);
  if (overlap > maxCrossfadeSec + 1e-6) return true;
  const [first, second] = a.start <= b.start ? [a, b] : [b, a];
  const staggered =
    second.start > first.start + CLIP_COLLIDE_TOLERANCE_SEC &&
    second.end > first.end + CLIP_COLLIDE_TOLERANCE_SEC;
  return !staggered;
}

export function packItemsNonOverlapping(
  items: readonly PackedClip[],
  allowCrossfade = false,
): PackedClip[][] {
  const stable = [...items].sort((a, b) => a.clip.orderIndex - b.clip.orderIndex || a.start - b.start);
  const collides = allowCrossfade ? clipsCrossfadeSafeCollide : clipsTimeCollide;
  const subRows: PackedClip[][] = [];
  for (const item of stable) {
    let placed = false;
    for (const row of subRows) {
      if (!row.some((other) => collides(other, item))) {
        row.push(item);
        placed = true;
        break;
      }
    }
    if (!placed) subRows.push([item]);
  }
  return subRows.map((row) => row.sort((a, b) => a.start - b.start || a.end - b.end));
}

function pickSegmentLabel(
  clips: readonly PackedClip[],
  allClips: readonly MotionWebClipInfo[],
  fallback: string,
): string {
  const unlocked = clips.find((c) => !c.clip.locked && c.clip.name.trim());
  if (unlocked) return unlocked.clip.name.trim();
  const minS = Math.min(...clips.map((c) => c.start));
  const maxE = Math.max(...clips.map((c) => c.end));
  const overlapText = allClips.find(
    (c) => c.track === "text" && c.start < maxE - 0.02 && c.end > minS + 0.02,
  );
  if (overlapText) {
    return overlapText.name.trim() || overlapText.text.trim().slice(0, 28) || fallback;
  }
  return clips[0]?.clip.name.trim() || fallback;
}

export function buildMotionSummarySegments(
  motionItems: readonly PackedClip[],
  allClips: readonly MotionWebClipInfo[],
  totalDuration: number,
  fallbackLabel: string,
): SceneSegment[] {
  if (motionItems.length === 0) return [];

  const persistentThreshold = totalDuration * 0.85;
  const persistent: PackedClip[] = [];
  const beatScoped: PackedClip[] = [];
  for (const item of motionItems) {
    if (item.end - item.start >= persistentThreshold) {
      persistent.push(item);
    } else {
      beatScoped.push(item);
    }
  }

  if (beatScoped.length === 0) {
    const start = Math.min(...persistent.map((c) => c.start));
    const end = Math.max(...persistent.map((c) => c.end));
    return [
      {
        id: `seg-${persistent[0]?.clip.id ?? "0"}`,
        start,
        end,
        label: pickSegmentLabel(persistent, allClips, fallbackLabel),
        clips: persistent,
        elementIds: new Set(persistent.map((c) => c.clip.id)),
      },
    ];
  }

  const sorted = [...beatScoped].sort((a, b) => a.start - b.start || a.end - b.end);
  const rawGroups: Array<{ start: number; end: number; clips: PackedClip[] }> = [];
  for (const item of sorted) {
    const current = rawGroups[rawGroups.length - 1];
    if (!current || item.start >= current.end - CROSSFADE_TOLERANCE_SEC) {
      rawGroups.push({ start: item.start, end: item.end, clips: [item] });
    } else {
      current.clips.push(item);
      current.end = Math.max(current.end, item.end);
    }
  }

  if (rawGroups.length === 1 && persistent.length > 0) {
    const all = [...rawGroups[0].clips, ...persistent];
    return [
      {
        id: `seg-${all[0]?.clip.id ?? "0"}`,
        start: Math.min(...all.map((c) => c.start)),
        end: Math.max(...all.map((c) => c.end)),
        label: pickSegmentLabel(all, allClips, fallbackLabel),
        clips: all,
        elementIds: new Set(all.map((c) => c.clip.id)),
      },
    ];
  }

  return rawGroups.map((g, idx) => ({
    id: `seg-${idx}-${g.clips[0]?.clip.id ?? idx}`,
    start: g.start,
    end: g.end,
    label: pickSegmentLabel(g.clips, allClips, fallbackLabel),
    clips: g.clips,
    elementIds: new Set(g.clips.map((c) => c.clip.id)),
  }));
}

export function toPackedClip(clip: MotionWebClipInfo): PackedClip {
  return {
    clip,
    start: clip.start,
    end: clip.end,
    hasExplicitEnd: clip.hasExplicitEnd,
  };
}

export function packClipsIntoLanes(clips: readonly MotionWebClipInfo[]): TimelineLane[] {
  const hasExplicitLane = clips.some((c) => c.lane !== undefined);

  if (!hasExplicitLane) {
    const groups: Record<"text" | "visual" | "media", PackedClip[]> = {
      text: [],
      visual: [],
      media: [],
    };
    for (const clip of clips) {
      groups[classifyClipLane(clip)].push(toPackedClip(clip));
    }
    const lanes: TimelineLane[] = [];
    const order: Array<"text" | "visual" | "media"> = ["text", "visual", "media"];
    for (const kind of order) {
      const items = groups[kind];
      if (items.length === 0) continue;
      if (kind === "media") {
        const stable = [...items].sort((a, b) => a.clip.orderIndex - b.clip.orderIndex);
        stable.forEach((item) => {
          lanes.push({
            key: `media-${item.clip.id}`,
            kind: "media",
            isFirstOfKind: false,
            clips: [item],
          });
        });
        continue;
      }
      const subRows = packItemsNonOverlapping(items, kind === "visual");
      subRows.forEach((rowClips, idx) => {
        lanes.push({
          key: `${kind}-${idx}`,
          kind,
          isFirstOfKind: false,
          clips: rowClips,
        });
      });
    }
    return lanes.map((lane, idx) => ({
      ...lane,
      isFirstOfKind: idx === 0 || lanes[idx - 1].kind !== lane.kind,
    }));
  }

  type RankedLane = {
    rank: number;
    subIdx: number;
    key: string;
    kind: "text" | "visual" | "media";
    clips: PackedClip[];
    explicitLane?: number;
  };

  const explicitMap = new Map<number, PackedClip[]>();
  const autoByKind: Record<"text" | "visual" | "media", PackedClip[]> = {
    text: [],
    visual: [],
    media: [],
  };

  for (const clip of clips) {
    const packed = toPackedClip(clip);
    if (clip.lane !== undefined) {
      const bucket = explicitMap.get(clip.lane) ?? [];
      bucket.push(packed);
      explicitMap.set(clip.lane, bucket);
    } else {
      autoByKind[classifyClipLane(clip)].push(packed);
    }
  }

  const ranked: RankedLane[] = [];
  const lastRankByKind: Partial<Record<"text" | "visual" | "media", number>> = {};
  let maxRank = -1;

  for (const laneIdx of Array.from(explicitMap.keys()).sort((a, b) => a - b)) {
    const items = explicitMap.get(laneIdx) ?? [];
    const allVisual = items.length > 0 && items.every((item) => classifyClipLane(item.clip) === "visual");
    const subRows = packItemsNonOverlapping(items, allVisual);
    subRows.forEach((rowClips, subIdx) => {
      const kind = classifyClipLane(rowClips[0].clip);
      ranked.push({
        rank: laneIdx,
        subIdx,
        key: `lane-${laneIdx}-${subIdx}`,
        kind,
        clips: rowClips,
        explicitLane: laneIdx,
      });
      lastRankByKind[kind] = laneIdx;
      maxRank = Math.max(maxRank, laneIdx);
    });
  }

  const autoOrder: Array<"text" | "visual" | "media"> = ["text", "visual", "media"];
  for (const kind of autoOrder) {
    const items = autoByKind[kind];
    if (items.length === 0) continue;
    const baseRank =
      lastRankByKind[kind] !== undefined
        ? (lastRankByKind[kind] as number) + 0.5
        : kind === "text"
          ? -1
          : maxRank + 1;
    const rows =
      kind === "media"
        ? [...items]
            .sort((a, b) => a.clip.orderIndex - b.clip.orderIndex)
            .map((item) => [item])
        : packItemsNonOverlapping(items, kind === "visual");
    rows.forEach((rowClips, idx) => {
      ranked.push({
        rank: baseRank + idx * 0.01,
        subIdx: idx,
        key: `auto-${kind}-${idx}`,
        kind,
        clips: rowClips,
      });
      maxRank = Math.max(maxRank, Math.ceil(baseRank + idx * 0.01));
    });
  }

  ranked.sort((a, b) => a.rank - b.rank || a.subIdx - b.subIdx);
  return ranked.map((entry, idx) => ({
    key: entry.key,
    kind: entry.kind,
    isFirstOfKind: idx === 0 || ranked[idx - 1].kind !== entry.kind,
    clips: entry.clips,
    explicitLane: entry.explicitLane,
  }));
}

export function buildCompactTimelineRows(
  clips: readonly MotionWebClipInfo[],
  sceneLanes: readonly TimelineLane[],
  totalDuration: number,
  fallbackLabel: string,
): TimelineRenderRow[] {
  const hasExplicitLane = clips.some((c) => c.lane !== undefined);

  if (!hasExplicitLane) {
    const rows: TimelineRenderRow[] = [];
    for (const lane of sceneLanes) {
      if (lane.kind === "text") {
        rows.push({
          id: lane.key,
          mode: "clips",
          kind: "text",
          isFirstOfKind: false,
          clips: lane.clips,
        });
      }
    }
    const motionItems = clips.filter((c) => c.track === "motion").map(toPackedClip);
    if (motionItems.length > 0) {
      rows.push({
        id: "compact-motion-summary",
        mode: "motion-summary",
        kind: "visual",
        isFirstOfKind: false,
        clips: motionItems,
        segments: buildMotionSummarySegments(motionItems, clips, totalDuration, fallbackLabel),
      });
    }
    for (const lane of sceneLanes) {
      if (lane.kind === "media") {
        rows.push({
          id: lane.key,
          mode: "clips",
          kind: "media",
          isFirstOfKind: false,
          clips: lane.clips,
        });
      }
    }
    return rows.map((row, idx) => ({
      ...row,
      isFirstOfKind: idx === 0 || rows[idx - 1].kind !== row.kind,
    }));
  }

  type RankedCompactRow = {
    rank: number;
    subIdx: number;
    row: TimelineRenderRow;
  };

  const explicitMap = new Map<number, PackedClip[]>();
  const autoByKind: Record<"text" | "visual" | "media", PackedClip[]> = {
    text: [],
    visual: [],
    media: [],
  };

  for (const clip of clips) {
    const packed = toPackedClip(clip);
    if (clip.lane !== undefined) {
      const bucket = explicitMap.get(clip.lane) ?? [];
      bucket.push(packed);
      explicitMap.set(clip.lane, bucket);
    } else {
      autoByKind[classifyClipLane(clip)].push(packed);
    }
  }

  const ranked: RankedCompactRow[] = [];
  const lastRankByKind: Partial<Record<"text" | "visual" | "media", number>> = {};
  let maxRank = -1;

  for (const laneIdx of Array.from(explicitMap.keys()).sort((a, b) => a - b)) {
    const items = explicitMap.get(laneIdx) ?? [];
    const allMotion = items.every((item) => item.clip.track === "motion");
    if (allMotion && items.length >= 2) {
      let hasOverlap = false;
      for (let i = 0; i < items.length && !hasOverlap; i++) {
        for (let j = i + 1; j < items.length; j++) {
          if (clipsTimeCollide(items[i], items[j])) {
            hasOverlap = true;
            break;
          }
        }
      }
      if (hasOverlap) {
        ranked.push({
          rank: laneIdx,
          subIdx: 0,
          row: {
            id: `compact-motion-summary-${laneIdx}`,
            mode: "motion-summary",
            kind: "visual",
            isFirstOfKind: false,
            clips: items,
            segments: buildMotionSummarySegments(items, clips, totalDuration, fallbackLabel),
          },
        });
        lastRankByKind.visual = laneIdx;
        maxRank = Math.max(maxRank, laneIdx);
        continue;
      }
    }

    const allVisual = items.length > 0 && items.every((item) => classifyClipLane(item.clip) === "visual");
    const subRows = packItemsNonOverlapping(items, allVisual);
    subRows.forEach((rowClips, subIdx) => {
      const kind = classifyClipLane(rowClips[0].clip);
      ranked.push({
        rank: laneIdx,
        subIdx,
        row: {
          id: `compact-lane-${laneIdx}-${subIdx}`,
          mode: "clips",
          kind,
          isFirstOfKind: false,
          clips: rowClips,
        },
      });
      lastRankByKind[kind] = laneIdx;
      maxRank = Math.max(maxRank, laneIdx);
    });
  }

  for (const kind of ["text", "visual", "media"] as const) {
    const items = autoByKind[kind];
    if (items.length === 0) continue;
    if (kind === "visual") {
      const existingSummary = ranked.find((r) => r.row.mode === "motion-summary");
      if (existingSummary) {
        const merged = [...existingSummary.row.clips, ...items];
        existingSummary.row.clips = merged;
        existingSummary.row.segments = buildMotionSummarySegments(
          merged,
          clips,
          totalDuration,
          fallbackLabel,
        );
        continue;
      }
      const baseRank =
        lastRankByKind.visual !== undefined ? (lastRankByKind.visual as number) + 0.5 : maxRank + 1;
      ranked.push({
        rank: baseRank,
        subIdx: 0,
        row: {
          id: "compact-motion-summary-auto",
          mode: "motion-summary",
          kind: "visual",
          isFirstOfKind: false,
          clips: items,
          segments: buildMotionSummarySegments(items, clips, totalDuration, fallbackLabel),
        },
      });
      maxRank = Math.max(maxRank, Math.ceil(baseRank));
      continue;
    }
    const baseRank =
      lastRankByKind[kind] !== undefined
        ? (lastRankByKind[kind] as number) + 0.5
        : kind === "text"
          ? -1
          : maxRank + 1;
    const rows =
      kind === "media"
        ? [...items]
            .sort((a, b) => a.clip.orderIndex - b.clip.orderIndex)
            .map((item) => [item])
        : packItemsNonOverlapping(items, false);
    rows.forEach((rowClips, idx) => {
      ranked.push({
        rank: baseRank + idx * 0.01,
        subIdx: idx,
        row: {
          id: `compact-auto-${kind}-${idx}`,
          mode: "clips",
          kind,
          isFirstOfKind: false,
          clips: rowClips,
        },
      });
      maxRank = Math.max(maxRank, Math.ceil(baseRank + idx * 0.01));
    });
  }

  ranked.sort((a, b) => a.rank - b.rank || a.subIdx - b.subIdx);
  return ranked.map((entry, idx) => ({
    ...entry.row,
    isFirstOfKind: idx === 0 || ranked[idx - 1].row.kind !== entry.row.kind,
  }));
}

export function computeTimelineVisualBounds(
  items: readonly { start: number; end: number }[],
  pxPerSec: number,
  minWidthPx: number,
  gutterPx: number = TIMELINE_GUTTER_PX,
): TimelineVisualBounds[] {
  const count = items.length;
  if (count === 0) return [];

  const order = items
    .map((item, origIdx) => ({ item, origIdx }))
    .sort((a, b) => a.item.start - b.item.start || a.item.end - b.item.end || a.origIdx - b.origIdx);

  const visStarts: number[] = new Array(count);
  const visEnds: number[] = new Array(count);

  for (let i = 0; i < count; i++) {
    const cur = order[i].item;
    let visStart = cur.start;
    let visEnd = cur.end;

    if (i > 0) {
      const prev = order[i - 1].item;
      if (prev.end > cur.start) {
        const midPrev = (prev.end + cur.start) / 2;
        visStart = Math.max(cur.start, Math.min(cur.end, midPrev));
      }
    }

    if (i < count - 1) {
      const next = order[i + 1].item;
      if (cur.end > next.start) {
        const midNext = (cur.end + next.start) / 2;
        visEnd = Math.min(cur.end, midNext);
      }
    }

    if (visEnd < visStart) visEnd = visStart;
    visStarts[i] = visStart;
    visEnds[i] = visEnd;
  }

  const out: TimelineVisualBounds[] = new Array(count);
  for (let i = 0; i < count; i++) {
    const visStart = visStarts[i];
    const visEnd = visEnds[i];
    const leftPx = visStart * pxPerSec;
    const rawWidthPx = Math.max(0, (visEnd - visStart) * pxPerSec);
    const desiredWidthPx = Math.max(minWidthPx, rawWidthPx);

    let widthPx = desiredWidthPx;
    if (i < count - 1) {
      const nextLeftPx = visStarts[i + 1] * pxPerSec;
      const spanPx = nextLeftPx - leftPx;
      const maxWidthPx = spanPx > gutterPx ? spanPx - gutterPx : Math.max(0, spanPx);
      widthPx = Math.min(desiredWidthPx, maxWidthPx);
    }

    out[order[i].origIdx] = {
      visStart,
      visEnd,
      leftPx,
      widthPx,
    };
  }

  return out;
}

export function pickPrimaryUnlockedClipForSegment(
  seg: Pick<SceneSegment, "clips">,
  totalDuration?: number,
): MotionWebClipInfo | null {
  const unlocked = seg.clips.filter((item) => !item.clip.locked && !item.clip.hidden);
  if (unlocked.length === 0) return null;
  if (unlocked.length === 1) return unlocked[0].clip;
  if (typeof totalDuration === "number" && Number.isFinite(totalDuration) && totalDuration > 0) {
    const persistentThreshold = totalDuration * 0.85;
    const beatScoped = unlocked.filter((item) => item.end - item.start < persistentThreshold);
    if (beatScoped.length === 1) return beatScoped[0].clip;
  }
  return null;
}

export function shouldSuppressSummarySegment(
  seg: Pick<SceneSegment, "elementIds">,
  selectedMotionClipId: string | null | undefined,
): boolean {
  if (!selectedMotionClipId) return false;
  return seg.elementIds.has(selectedMotionClipId);
}

export function computeSelectedMotionClipVisualBounds(
  selectedClip: { clip: { id: string }; start: number; end: number },
  segments: readonly SceneSegment[],
  segmentBounds: readonly TimelineVisualBounds[],
  pxPerSec: number,
  minWidthPx = 18,
  gutterPx: number = TIMELINE_GUTTER_PX,
): TimelineVisualBounds {
  const ownerIdx = segments.findIndex((seg) => seg.elementIds.has(selectedClip.clip.id));
  if (ownerIdx < 0) {
    const leftPx = selectedClip.start * pxPerSec;
    return {
      visStart: selectedClip.start,
      visEnd: selectedClip.end,
      leftPx,
      widthPx: Math.max(minWidthPx, (selectedClip.end - selectedClip.start) * pxPerSec),
    };
  }

  const prevBounds = ownerIdx > 0 ? segmentBounds[ownerIdx - 1] : null;
  const nextBounds = ownerIdx < segments.length - 1 ? segmentBounds[ownerIdx + 1] : null;

  const visStart = prevBounds ? Math.max(selectedClip.start, prevBounds.visEnd) : selectedClip.start;
  const rawVisEnd = nextBounds ? Math.min(selectedClip.end, nextBounds.visStart) : selectedClip.end;
  const visEnd = Math.max(visStart, rawVisEnd);

  const leftPx = visStart * pxPerSec;
  const desiredWidthPx = Math.max(minWidthPx, (visEnd - visStart) * pxPerSec);
  let widthPx = desiredWidthPx;
  if (nextBounds) {
    const spanPx = nextBounds.leftPx - leftPx;
    const maxWidthPx = spanPx > gutterPx ? spanPx - gutterPx : Math.max(0, spanPx);
    widthPx = Math.min(desiredWidthPx, maxWidthPx);
  }

  return { visStart, visEnd, leftPx, widthPx };
}

export function computeVerticalProbeY(clientY: number, grabOffsetY: number): number {
  return clientY - grabOffsetY;
}

export function canMergeIntoRow(
  rowModel: VerticalDropRowInfo,
  targetRowIndex: number,
  drag: VerticalDropDragInfo,
  draggedSet: ReadonlySet<string>,
  layersExpanded: boolean,
): boolean {
  if (targetRowIndex === drag.origRowIndex) return false;
  if (rowModel.kind !== drag.clipKind) return false;

  if (!layersExpanded && drag.clipKind === "visual") {
    return true;
  }

  if (drag.mode === "move-segment") {
    return rowModel.mode === "motion-summary" || rowModel.kind === "visual";
  }

  if (rowModel.mode === "motion-summary") {
    return drag.clipKind === "visual";
  }

  const interval = { start: drag.lastStart, end: drag.lastEnd };
  const collides =
    drag.clipKind === "visual"
      ? (other: { start: number; end: number }) => clipsCrossfadeSafeCollide(other, interval)
      : (other: { start: number; end: number }) => clipsTimeCollide(other, interval);

  return !rowModel.clips.some(
    (other) => !draggedSet.has(other.clip.id) && collides(other),
  );
}

export function computeVerticalDropTargetFromGeometry({
  probeY,
  tracksTop,
  measured,
  rowsData,
  drag,
  layersExpanded,
  newZoneTop,
}: ComputeVerticalDropInput): LaneDropTarget | null {
  if (rowsData.length === 0 || measured.length === 0) return null;

  const sorted = [...measured].sort((a, b) => a.rowIndex - b.rowIndex);
  const draggedSet = new Set(drag.clipIds);
  const movingWholeRow = drag.origRowClipCount <= drag.clipIds.length;
  const first = sorted[0];
  const last = sorted[sorted.length - 1];

  const filterNoOp = (candidate: LaneDropTarget): LaneDropTarget | null => {
    if (candidate.kind === "merge" && candidate.targetRowIndex === drag.origRowIndex) {
      return null;
    }
    if (
      candidate.kind === "insert" &&
      movingWholeRow &&
      (candidate.insertIndex === drag.origRowIndex ||
        candidate.insertIndex === drag.origRowIndex + 1)
    ) {
      return null;
    }
    return candidate;
  };

  if (
    (newZoneTop != null && probeY >= Math.max(last.bottom, newZoneTop - 4)) ||
    probeY > last.bottom
  ) {
    return filterNoOp({
      kind: "insert",
      insertIndex: rowsData.length,
      beamTopPx: Math.round(last.bottom - tracksTop + 2),
    });
  }

  if (probeY < first.top) {
    return filterNoOp({
      kind: "insert",
      insertIndex: 0,
      beamTopPx: Math.round(first.top - tracksTop - 2),
    });
  }

  for (let idx = 0; idx < sorted.length; idx++) {
    const cur = sorted[idx];
    const next = sorted[idx + 1];
    if (probeY >= cur.top && probeY <= cur.bottom) {
      const rowModel = rowsData[cur.rowIndex];
      if (!rowModel) return null;
      const rel = clamp((probeY - cur.top) / Math.max(1, cur.height), 0, 1);

      const canMerge = canMergeIntoRow(rowModel, cur.rowIndex, drag, draggedSet, layersExpanded);

      if (canMerge) {
        if (rel < MERGE_BAND_MIN_REL) {
          const edge = filterNoOp({
            kind: "insert",
            insertIndex: cur.rowIndex,
            beamTopPx: Math.round(cur.top - tracksTop - 2),
          });
          return edge ?? { kind: "merge", targetRowIndex: cur.rowIndex };
        }
        if (rel > MERGE_BAND_MAX_REL) {
          const edge = filterNoOp({
            kind: "insert",
            insertIndex: cur.rowIndex + 1,
            beamTopPx: Math.round(cur.bottom - tracksTop + 2),
          });
          return edge ?? { kind: "merge", targetRowIndex: cur.rowIndex };
        }
        return { kind: "merge", targetRowIndex: cur.rowIndex };
      }

      if (cur.rowIndex === drag.origRowIndex && movingWholeRow) {
        return null;
      }
      if (rel < 0.5) {
        return filterNoOp({
          kind: "insert",
          insertIndex: cur.rowIndex,
          beamTopPx: Math.round(cur.top - tracksTop - 2),
        });
      }
      return filterNoOp({
        kind: "insert",
        insertIndex: cur.rowIndex + 1,
        beamTopPx: Math.round(cur.bottom - tracksTop + 2),
      });
    }

    if (next && probeY > cur.bottom && probeY < next.top) {
      return filterNoOp({
        kind: "insert",
        insertIndex: cur.rowIndex + 1,
        beamTopPx: Math.round((cur.bottom + next.top) / 2 - tracksTop),
      });
    }
  }

  return null;
}

export function resolveMoveDragAxes(state: MoveDragAxisState): MoveDragAxisResult {
  const absDx = Math.abs(state.dxPx);
  const absDy = Math.abs(state.dyPx);
  let verticalActive = state.verticalActive;
  let horizontalUnlocked = state.horizontalUnlocked;
  let verticalJustActivated = false;
  let moved = verticalActive || horizontalUnlocked;

  if (!verticalActive) {
    const canEngageVertical =
      state.mode === "move-segment"
        ? absDy >= 6
        : horizontalUnlocked
          ? absDy >= 12
          : absDy >= 6 && absDy >= absDx;
    if (canEngageVertical) {
      verticalActive = true;
      verticalJustActivated = true;
      moved = true;
    }
  }

  if (state.mode === "move" && (!verticalActive || horizontalUnlocked)) {
    if (!horizontalUnlocked && absDx >= 3) {
      horizontalUnlocked = true;
      moved = true;
    }
  }

  return {
    verticalActive,
    horizontalUnlocked,
    verticalJustActivated,
    moved,
  };
}

export function buildVerticalDropLanePatches(
  fullRows: readonly { clips: readonly { clip: { id: string } }[] }[],
  visibleToFullIndex: readonly number[],
  draggedClipIds: readonly string[],
  target: LaneDropTarget,
): Array<{ id: string; patch: Partial<MotionWebClipOverride> }> {
  const draggedSet = new Set(draggedClipIds);
  const buckets: string[][] = fullRows.map((row) =>
    row.clips.map((c) => c.clip.id).filter((id) => !draggedSet.has(id)),
  );

  if (target.kind === "merge") {
    const fullIdx = visibleToFullIndex[target.targetRowIndex];
    if (fullIdx === undefined || !buckets[fullIdx]) return [];
    buckets[fullIdx] = [...buckets[fullIdx], ...draggedClipIds];
  } else {
    const fullInsertIdx =
      target.insertIndex <= 0
        ? 0
        : target.insertIndex >= visibleToFullIndex.length
          ? buckets.length
          : visibleToFullIndex[target.insertIndex];
    buckets.splice(fullInsertIdx, 0, [...draggedClipIds]);
  }

  const compactBuckets = buckets.filter((ids) => ids.length > 0);
  const patches: Array<{ id: string; patch: Partial<MotionWebClipOverride> }> = [];
  if (compactBuckets.length <= 1) {
    for (const ids of compactBuckets) {
      for (const id of ids) {
        patches.push({ id, patch: { lane: undefined } });
      }
    }
    return patches;
  }

  compactBuckets.forEach((ids, laneIdx) => {
    for (const id of ids) {
      patches.push({ id, patch: { lane: laneIdx } });
    }
  });
  return patches;
}
