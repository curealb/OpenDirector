import assert from "node:assert/strict";
import test from "node:test";
import type { MotionWebClipInfo } from "../../../apps/web/src/features/motion/motionWebDoc.ts";
import {
  buildCompactTimelineRows,
  buildMotionSummarySegments,
  buildVerticalDropLanePatches,
  canMergeIntoRow,
  clipsCrossfadeSafeCollide,
  computeSelectedMotionClipVisualBounds,
  computeTimelineVisualBounds,
  computeVerticalDropTargetFromGeometry,
  computeVerticalProbeY,
  packClipsIntoLanes,
  resolveMoveDragAxes,
  shouldSuppressSummarySegment,
  toPackedClip,
  type MeasuredRowRect,
  type VerticalDropDragInfo,
  type VerticalDropRowInfo,
} from "../../../apps/web/src/features/motion/motionTimelineLayout.ts";

function makeClip(
  id: string,
  start: number,
  end: number,
  overrides: Partial<MotionWebClipInfo> = {},
): MotionWebClipInfo {
  return {
    id,
    name: overrides.name ?? id,
    track: overrides.track ?? "motion",
    tag: "div",
    start,
    end,
    hasExplicitEnd: true,
    enterEffect: "fade",
    enterDuration: 0.3,
    exitEffect: "fade",
    exitDuration: 0.2,
    loopEffect: "none",
    text: "",
    isTextEditable: false,
    isMedia: false,
    mediaStartOffset: 0,
    sourceOffset: 0,
    fit: "cover",
    dx: 0,
    dy: 0,
    scale: 1,
    rotation: 0,
    opacity: 1,
    hidden: false,
    locked: false,
    zIndex: 1,
    orderIndex: overrides.orderIndex ?? 0,
    ...overrides,
  };
}

function makeCrossfadeDoc13Clips(): MotionWebClipInfo[] {
  return [
    makeClip("build", 0.0, 2.55, { orderIndex: 0 }),
    makeClip("palette", 2.45, 3.8, { orderIndex: 1 }),
    makeClip("phone", 3.7, 4.62, { orderIndex: 2 }),
    makeClip("card", 4.54, 5.44, { orderIndex: 3 }),
    makeClip("tag", 5.38, 6.26, { orderIndex: 4 }),
    makeClip("finale", 6.22, 8.0, { orderIndex: 5 }),
  ];
}

test("Bug 1: crossfade motion-summary segments split at midpoints with >= 2px gutter and zero overlap", () => {
  const clips = makeCrossfadeDoc13Clips();
  const segments = buildMotionSummarySegments(clips.map(toPackedClip), clips, 8.0, "Motion Scene");
  assert.equal(segments.length, 6);

  assert.equal(segments[0].start, 0.0);
  assert.equal(segments[0].end, 2.55);
  assert.equal(segments[1].start, 2.45);
  assert.equal(segments[1].end, 3.8);

  for (const pxPerSec of [36, 84, 140]) {
    const bounds = computeTimelineVisualBounds(segments, pxPerSec, 28, 2);
    assert.equal(bounds.length, 6);

    assert.ok(Math.abs(bounds[0].visEnd - 2.5) < 1e-6);
    assert.ok(Math.abs(bounds[1].visStart - 2.5) < 1e-6);
    assert.ok(Math.abs(bounds[1].visEnd - 3.75) < 1e-6);
    assert.ok(Math.abs(bounds[2].visStart - 3.75) < 1e-6);
    assert.ok(Math.abs(bounds[2].visEnd - 4.58) < 1e-6);
    assert.ok(Math.abs(bounds[3].visStart - 4.58) < 1e-6);
    assert.ok(Math.abs(bounds[3].visEnd - 5.41) < 1e-6);
    assert.ok(Math.abs(bounds[4].visStart - 5.41) < 1e-6);
    assert.ok(Math.abs(bounds[4].visEnd - 6.24) < 1e-6);
    assert.ok(Math.abs(bounds[5].visStart - 6.24) < 1e-6);

    for (let i = 0; i < bounds.length - 1; i++) {
      const rightEdge = bounds[i].leftPx + bounds[i].widthPx;
      const nextLeft = bounds[i + 1].leftPx;
      assert.ok(
        nextLeft - rightEdge >= 2 - 1e-6,
        `pxPerSec=${pxPerSec} seg ${i} -> ${i + 1}: expected >= 2px gutter, got ${nextLeft - rightEdge}`,
      );
    }
  }
});

test("Bug 1: clips visual bounds enforce 2px gutter on butt-jointed & short clips without shrinking gapped clips", () => {
  const items = [
    { start: 0, end: 0.15 },
    { start: 0.15, end: 2.0 },
    { start: 2.0, end: 3.0 },
    { start: 4.5, end: 6.0 },
  ];
  const bounds = computeTimelineVisualBounds(items, 36, 18, 2);

  assert.ok(Math.abs(bounds[0].leftPx + bounds[0].widthPx - (bounds[1].leftPx - 2)) < 1e-6);
  assert.ok(Math.abs(bounds[1].leftPx + bounds[1].widthPx - (bounds[2].leftPx - 2)) < 1e-6);
  assert.ok(Math.abs(bounds[2].widthPx - 36) < 1e-6);
  assert.ok(bounds[3].leftPx - (bounds[2].leftPx + bounds[2].widthPx) >= 54 - 1e-6);
});

test("Bug 1: selecting a crossfading clip hides only its own segment and aligns inline clip cleanly between neighbors", () => {
  const clips = makeCrossfadeDoc13Clips();
  const segments = buildMotionSummarySegments(clips.map(toPackedClip), clips, 8.0, "Motion Scene");
  const segBounds = computeTimelineVisualBounds(segments, 84, 28, 2);

  assert.equal(shouldSuppressSummarySegment(segments[0], "palette"), false);
  assert.equal(shouldSuppressSummarySegment(segments[1], "palette"), true);
  assert.equal(shouldSuppressSummarySegment(segments[2], "palette"), false);

  const selectedPalette = toPackedClip(clips[1]);
  const selectedBounds = computeSelectedMotionClipVisualBounds(
    selectedPalette,
    segments,
    segBounds,
    84,
    18,
    2,
  );

  const buildRight = segBounds[0].leftPx + segBounds[0].widthPx;
  const phoneLeft = segBounds[2].leftPx;
  assert.ok(selectedBounds.leftPx - buildRight >= 2 - 1e-6);
  assert.ok(phoneLeft - (selectedBounds.leftPx + selectedBounds.widthPx) >= 2 - 1e-6);

  for (const seg of segments) {
    assert.equal(shouldSuppressSummarySegment(seg, "bg-persistent"), false);
  }
});

test("Bug 2a & 2b: probeY uses visual center, tightens edge shortcuts, widens merge band, and falls back no-op edge insert to merge", () => {
  const measured: MeasuredRowRect[] = [
    { rowIndex: 0, top: 100, bottom: 120, height: 20 },
    { rowIndex: 1, top: 123, bottom: 143, height: 20 },
  ];
  const rowsData: VerticalDropRowInfo[] = [
    {
      mode: "motion-summary",
      kind: "visual",
      clips: [toPackedClip(makeClip("build", 0, 2.55))],
    },
    {
      mode: "clips",
      kind: "visual",
      clips: [toPackedClip(makeClip("palette", 2.45, 3.8))],
    },
  ];
  const drag: VerticalDropDragInfo = {
    mode: "move",
    clipIds: ["palette"],
    clipKind: "visual",
    origRowIndex: 1,
    origRowClipCount: 1,
    lastStart: 2.45,
    lastEnd: 3.8,
  };

  const grabOffsetY = 125 - 133;
  const probeY = computeVerticalProbeY(102, grabOffsetY);
  assert.equal(probeY, 110);

  const centerTarget = computeVerticalDropTargetFromGeometry({
    probeY,
    tracksTop: 100,
    measured,
    rowsData,
    drag,
    layersExpanded: false,
  });
  assert.deepEqual(centerTarget, { kind: "merge", targetRowIndex: 0 });

  const upperBandTarget = computeVerticalDropTargetFromGeometry({
    probeY: 104,
    tracksTop: 100,
    measured,
    rowsData,
    drag,
    layersExpanded: false,
  });
  assert.deepEqual(upperBandTarget, { kind: "merge", targetRowIndex: 0 });

  const bottomEdgeFallback = computeVerticalDropTargetFromGeometry({
    probeY: 119,
    tracksTop: 100,
    measured,
    rowsData,
    drag,
    layersExpanded: false,
  });
  assert.deepEqual(bottomEdgeFallback, { kind: "merge", targetRowIndex: 0 });

  const aboveFirst = computeVerticalDropTargetFromGeometry({
    probeY: 98,
    tracksTop: 100,
    measured,
    rowsData,
    drag,
    layersExpanded: false,
  });
  assert.equal(aboveFirst?.kind, "insert");
  if (aboveFirst?.kind === "insert") {
    assert.equal(aboveFirst.insertIndex, 0);
  }

  const dragRow0Down: VerticalDropDragInfo = {
    mode: "move",
    clipIds: ["build"],
    clipKind: "visual",
    origRowIndex: 0,
    origRowClipCount: 1,
    lastStart: 0,
    lastEnd: 2.55,
  };
  const topEdgeFallback = computeVerticalDropTargetFromGeometry({
    probeY: 124,
    tracksTop: 100,
    measured,
    rowsData,
    drag: dragRow0Down,
    layersExpanded: false,
  });
  assert.deepEqual(topEdgeFallback, { kind: "merge", targetRowIndex: 1 });
});

test("Bug 2c: compact mode allows visual-to-visual merge-back onto demoted clips rows for both move and move-segment", () => {
  const demotedVisualRow: VerticalDropRowInfo = {
    mode: "clips",
    kind: "visual",
    clips: [
      toPackedClip(makeClip("build", 0, 2.55)),
      toPackedClip(makeClip("phone", 3.7, 4.62)),
    ],
  };

  const dragMove: VerticalDropDragInfo = {
    mode: "move",
    clipIds: ["palette"],
    clipKind: "visual",
    origRowIndex: 1,
    origRowClipCount: 1,
    lastStart: 2.45,
    lastEnd: 3.8,
  };
  assert.equal(canMergeIntoRow(demotedVisualRow, 0, dragMove, new Set(["palette"]), false), true);

  const dragBg: VerticalDropDragInfo = {
    mode: "move",
    clipIds: ["bg"],
    clipKind: "visual",
    origRowIndex: 1,
    origRowClipCount: 1,
    lastStart: 0,
    lastEnd: 8.0,
  };
  assert.equal(canMergeIntoRow(demotedVisualRow, 0, dragBg, new Set(["bg"]), false), true);

  const dragSegment: VerticalDropDragInfo = {
    mode: "move-segment",
    clipIds: ["palette", "phone"],
    clipKind: "visual",
    origRowIndex: 1,
    origRowClipCount: 2,
    lastStart: 2.45,
    lastEnd: 4.62,
  };
  assert.equal(
    canMergeIntoRow(demotedVisualRow, 0, dragSegment, new Set(["palette", "phone"]), false),
    true,
  );

  const textRow: VerticalDropRowInfo = {
    mode: "clips",
    kind: "text",
    clips: [toPackedClip(makeClip("t1", 0, 2.0, { track: "text" }))],
  };
  assert.equal(canMergeIntoRow(textRow, 0, dragMove, new Set(["palette"]), false), false);
});

test("Bug 2c: expanded mode merges crossfading visual clips (<= 0.15s) cleanly without bouncing out into a separate lane", () => {
  const clips = makeCrossfadeDoc13Clips();

  assert.equal(clipsCrossfadeSafeCollide({ start: 0, end: 2.55 }, { start: 2.45, end: 3.8 }), false);
  assert.equal(clipsCrossfadeSafeCollide({ start: 0, end: 2.55 }, { start: 2.4, end: 3.8 }), false);
  assert.equal(clipsCrossfadeSafeCollide({ start: 0, end: 2.55 }, { start: 2.2, end: 3.8 }), true);
  assert.equal(clipsCrossfadeSafeCollide({ start: 0, end: 8.0 }, { start: 2.45, end: 3.8 }), true);

  const initialLanes = packClipsIntoLanes(clips);
  assert.equal(initialLanes.length, 1);
  assert.equal(initialLanes[0].clips.length, 6);

  const textClip = makeClip("headline", 0.2, 2.0, { track: "text", orderIndex: 6, lane: 2 });
  const splitClips = [
    ...clips.map((c) => ({ ...c, lane: c.id === "palette" ? 1 : 0 })),
    textClip,
  ];
  const splitLanes = packClipsIntoLanes(splitClips);
  assert.equal(splitLanes.length, 3);
  assert.equal(splitLanes[0].key, "lane-0-0");
  assert.equal(splitLanes[1].key, "lane-1-0");

  const expandedRows: VerticalDropRowInfo[] = splitLanes.map((l) => ({
    mode: "clips",
    kind: l.kind,
    clips: l.clips,
  }));
  const dragBack: VerticalDropDragInfo = {
    mode: "move",
    clipIds: ["palette"],
    clipKind: "visual",
    origRowIndex: 1,
    origRowClipCount: 1,
    lastStart: 2.45,
    lastEnd: 3.8,
  };
  assert.equal(canMergeIntoRow(expandedRows[0], 0, dragBack, new Set(["palette"]), true), true);

  const patches = buildVerticalDropLanePatches(
    splitLanes,
    [0, 1, 2],
    ["palette"],
    { kind: "merge", targetRowIndex: 0 },
  );
  const patchMap = new Map(patches.map((p) => [p.id, p.patch.lane]));
  const mergedClips = splitClips.map((c) => ({ ...c, lane: patchMap.get(c.id) }));
  const mergedLanes = packClipsIntoLanes(mergedClips);
  assert.equal(mergedLanes.length, 2);
  assert.equal(mergedLanes[0].kind, "visual");
  assert.equal(mergedLanes[0].clips.length, 6);
  assert.equal(mergedLanes[1].kind, "text");

  const overlayDrag: VerticalDropDragInfo = {
    mode: "move",
    clipIds: ["bg"],
    clipKind: "visual",
    origRowIndex: 1,
    origRowClipCount: 1,
    lastStart: 0,
    lastEnd: 8.0,
  };
  assert.equal(canMergeIntoRow(expandedRows[0], 0, overlayDrag, new Set(["bg"]), true), false);
});

test("Bug 2d: vertical lane drag axis-locks horizontal shifting and explicit lane keys stay stable", () => {
  const step1 = resolveMoveDragAxes({
    mode: "move",
    verticalActive: false,
    horizontalUnlocked: false,
    dxPx: 2,
    dyPx: -8,
  });
  assert.equal(step1.verticalActive, true);
  assert.equal(step1.verticalJustActivated, true);
  assert.equal(step1.horizontalUnlocked, false);

  const step2 = resolveMoveDragAxes({
    mode: "move",
    verticalActive: step1.verticalActive,
    horizontalUnlocked: step1.horizontalUnlocked,
    dxPx: 28,
    dyPx: -34,
  });
  assert.equal(step2.verticalActive, true);
  assert.equal(step2.horizontalUnlocked, false);

  const horiz = resolveMoveDragAxes({
    mode: "move",
    verticalActive: false,
    horizontalUnlocked: false,
    dxPx: 10,
    dyPx: 2,
  });
  assert.equal(horiz.horizontalUnlocked, true);
  assert.equal(horiz.verticalActive, false);

  const laneBefore = buildCompactTimelineRows(
    [
      makeClip("a", 0, 1.5, { lane: 0, orderIndex: 0 }),
      makeClip("b", 2.0, 3.5, { lane: 0, orderIndex: 1 }),
      makeClip("c", 0, 2.0, { lane: 1, orderIndex: 2 }),
    ],
    [],
    6,
    "Motion",
  );
  const laneAfterSwap = buildCompactTimelineRows(
    [
      makeClip("a", 4.0, 5.5, { lane: 0, orderIndex: 0 }),
      makeClip("b", 0.5, 2.0, { lane: 0, orderIndex: 1 }),
      makeClip("c", 0, 2.0, { lane: 1, orderIndex: 2 }),
    ],
    [],
    6,
    "Motion",
  );
  assert.equal(laneBefore[0].id, "compact-lane-0-0");
  assert.equal(laneAfterSwap[0].id, "compact-lane-0-0");
});

test("Bug 2e: collapsing all clips back into a single bucket clears explicit lane overrides (lane: undefined)", () => {
  const clips = makeCrossfadeDoc13Clips();
  const splitRows = [
    { clips: clips.filter((c) => c.id !== "palette").map(toPackedClip) },
    { clips: [toPackedClip(clips[1])] },
  ];

  const collapsePatches = buildVerticalDropLanePatches(
    splitRows,
    [0, 1],
    ["palette"],
    { kind: "merge", targetRowIndex: 0 },
  );
  assert.equal(collapsePatches.length, 6);
  for (const entry of collapsePatches) {
    assert.equal("lane" in entry.patch, true);
    assert.equal(entry.patch.lane, undefined);
  }

  const splitPatches = buildVerticalDropLanePatches(
    [{ clips: clips.map(toPackedClip) }],
    [0],
    ["palette"],
    { kind: "insert", insertIndex: 1, beamTopPx: 34 },
  );
  assert.equal(splitPatches.length, 6);
  const byId = new Map(splitPatches.map((p) => [p.id, p.patch.lane]));
  assert.equal(byId.get("build"), 0);
  assert.equal(byId.get("palette"), 1);
});
