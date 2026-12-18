import { ancestors } from "../features/canvas/hierarchy.ts";
import { sameCanvasEdge } from "../features/canvas/history.ts";
import type { CanvasDocument, CanvasEdge, CanvasNode } from "../features/providers/model.ts";

const groups = {
  model_parameters: ["modelConfigId", "parameters", "model", "provider", "mode", "aspectRatio",
    "durationSeconds", "resolution", "count", "imageQuality", "imagePreset", "faceEmphasis"],
  audio_parameters: ["audioTask", "voiceId", "speechRate", "audioOptions", "audioParameters",
    "generateAudioOptions", "audioCreationType", "audioMode", "audioEnabled", "outputVideo",
    "voiceName", "voiceSelection", "targetLanguage", "sourceLanguage", "generateSubtitles",
    "videoUrl", "lyrics", "scoreMode", "durationFromReference"],
  video_references: ["videoMode", "references", "frameRoles", "referenceIds", "referenceMediaUrls",
    "firstFrameNodeId", "lastFrameNodeId", "pinnedFrames", "frameSlotsInitialized",
    "videoAutoDuration", "videoOutputFormat", "dynamicRange", "returnLastFrame"],
  geometry_hierarchy: ["parentId", "position", "extent", "width", "height", "autoLayout"],
  prompt: ["prompt", "promptContent", "promptMentions"],
  media: ["backendAssetId", "src", "assetState", "text", "mimeType", "mediaRole", "media", "byteSize", "generationProvenance"],
};
type Group = keyof typeof groups;
export type NodeConflictResolution = "keepMine" | "takeTheirs";

export interface NodeRebaseConflict {
  nodeId: string;
  label: string;
  groups: Group[];
  localNode?: CanvasNode;
  remoteNode?: CanvasNode;
  edgeIds?: Set<string>;
}

export interface CanvasRebaseResult {
  merged: CanvasDocument;
  conflicts: NodeRebaseConflict[];
  local: CanvasDocument;
  remote: CanvasDocument;
}

function equal(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  if (!a || !b || typeof a !== "object" || typeof b !== "object" || Array.isArray(a) !== Array.isArray(b)) return false;
  const left = a as Record<string, unknown>, right = b as Record<string, unknown>;
  return Object.keys(left).length === Object.keys(right).length &&
    Object.keys(left).every((key) => Object.hasOwn(right, key) && equal(left[key], right[key]));
}

const fields = new Map(Object.entries(groups).flatMap(([group, keys]) =>
  keys.map((key) => [key, group as Group] as const)));

function parts(node: CanvasNode) {
  const { data, ...outer } = node;
  const { settings, ...inner } = data;
  const result = new Map<string, Record<string, unknown>>();
  for (const [scope, record] of Object.entries({ outer, inner, settings })) {
    for (const [key, value] of Object.entries(record ?? {})) {
      if (value === undefined) continue;
      const path = scope + "." + key;
      const group = fields.get(key) ?? path;
      if (!result.has(group)) result.set(group, {});
      result.get(group)![path] = value;
    }
  }
  return result;
}

function assemble(values: ReturnType<typeof parts>) {
  const result: Record<string, Record<string, unknown>> = { outer: {}, inner: {}, settings: {} };
  for (const part of values.values()) {
    for (const [path, value] of Object.entries(part)) {
      const dot = path.indexOf(".");
      result[path.slice(0, dot)]![path.slice(dot + 1)] = value;
    }
  }
  if (Object.keys(result.settings!).length) result.inner!.settings = result.settings;
  return { ...result.outer, data: result.inner } as CanvasNode;
}

const byId = <T extends { id: string }>(values: T[]) => new Map(values.map((v) => [v.id, v]));

function offset(node: CanvasNode, nodes: Map<string, CanvasNode>) {
  const seen = new Set([node.id]);
  let x = 0, y = 0, parent = node.parentId;
  while (parent && !seen.has(parent)) {
    seen.add(parent);
    const ancestor = nodes.get(parent);
    if (!ancestor) break;
    x += ancestor.position.x;
    y += ancestor.position.y;
    parent = ancestor.parentId;
  }
  return { x, y };
}

function connected(edges: CanvasEdge[], id: string) {
  return edges.filter((edge) => edge.source === id || edge.target === id);
}

function inputs(edges: CanvasEdge[], id: string) {
  return edges.filter((edge) => edge.target === id);
}

function sameEdges(left: CanvasEdge[], right: CanvasEdge[]) {
  return left.length === right.length && left.every((edge, index) => sameCanvasEdge(edge, right[index]));
}

function install(document: CanvasDocument, nodes: Map<string, CanvasNode>, edges: Map<string, CanvasEdge>) {
  for (const node of nodes.values()) {
    if (node.parentId) ancestors(node, nodes);
  }
  const hiddenNodes = document.hiddenNodes?.filter((node) => !nodes.has(node.id));
  const hidden = new Set(hiddenNodes?.map(node => node.id));
  const exists = (id: string) => nodes.has(id) || hidden.has(id);
  return {
    ...document,
    nodes: [...nodes.values()],
    hiddenNodes,
    edges: [...edges.values()].filter(edge => exists(edge.source) && exists(edge.target)),
  };
}

export function rebaseCanvasDocument(base: CanvasDocument, local: CanvasDocument, remote: CanvasDocument): CanvasRebaseResult {
  const before = byId(base.nodes), mine = byId(local.nodes), theirs = byId(remote.nodes);
  const nodes = new Map(theirs), edges = byId(remote.edges);
  const conflicts = new Map<string, NodeRebaseConflict>();
  const conflict = (id: string) => {
    if (!conflicts.has(id)) conflicts.set(id, {
      nodeId: id, label: mine.get(id)?.data.title ?? theirs.get(id)?.data.title ?? id,
      localNode: mine.get(id), remoteNode: theirs.get(id), groups: [],
    });
    return conflicts.get(id)!;
  };
  const coupled = new Set<string>();
  const conflictingEdges = (id: string) => {
    const entry = conflict(id);
    if (!entry.groups.includes("video_references")) entry.groups.push("video_references");
    return entry.edgeIds ??= new Set<string>();
  };
  const coupleEdges = (id: string, select: typeof connected) => {
    const ids = conflictingEdges(id);
    for (const edge of [...select(local.edges, id), ...select(remote.edges, id)]) {
      ids.add(edge.id);
      coupled.add(edge.id);
    }
  };
  for (const id of new Set([...before.keys(), ...mine.keys(), ...theirs.keys()])) {
    const b = before.get(id), l = mine.get(id), r = theirs.get(id);
    if (!b || !l || !r) {
      if (equal(l, r)) continue;
      const changedLinks = b && !sameEdges(connected(base.edges, id), connected(l ? local.edges : remote.edges, id));
      if ((!equal(l, b) && !equal(r, b)) || changedLinks) {
        coupleEdges(id, connected);
      } else if (equal(r, b)) {
        if (l) nodes.set(id, l);
        else nodes.delete(id);
      }
      continue;
    }
    if (l === b && r === b) continue;
    const original = parts(b), left = parts(l), right = parts(r);
    const keep = new Map(right), take = new Map(right);
    const ancestorMoved = !equal(offset(l, mine), offset(r, theirs));
    for (const key of new Set([...original.keys(), ...left.keys(), ...right.keys()])) {
      const a = original.get(key), x = left.get(key), y = right.get(key);
      const guard = key === "geometry_hierarchy" && ancestorMoved &&
        ((!equal(a, x) && !equal(offset(b, before), offset(r, theirs))) ||
         (!equal(a, y) && !equal(offset(b, before), offset(l, mine))));
      const references = key === "video_references" &&
        ((!equal(a, x) && !sameEdges(inputs(base.edges, id), inputs(remote.edges, id))) ||
         (!equal(a, y) && !sameEdges(inputs(base.edges, id), inputs(local.edges, id))));
      if (!guard && !references && (equal(a, x) || equal(x, y))) continue;
      if (x) keep.set(key, x);
      else keep.delete(key);
      if (guard || references || !equal(a, y)) {
        const entry = conflict(id);
        if (Object.hasOwn(groups, key)) entry.groups.push(key as Group);
        if (references) coupleEdges(id, inputs);
      } else if (x) take.set(key, x);
      else take.delete(key);
    }
    const merged = assemble(take);
    nodes.set(id, merged);
    const entry = conflicts.get(id);
    if (entry) {
      entry.localNode = assemble(keep);
      entry.remoteNode = merged;
    }
  }
  const oldEdges = byId(base.edges), localEdges = byId(local.edges);
  for (const id of new Set([...oldEdges.keys(), ...localEdges.keys()])) {
    const b = oldEdges.get(id), l = localEdges.get(id), r = edges.get(id);
    if (coupled.has(id) || sameCanvasEdge(b, l) || sameCanvasEdge(l, r)) continue;
    if (!sameCanvasEdge(b, r)) {
      const target = (l ?? b)!.target;
      if (!conflicts.has(target)) {
        const entry = conflict(target);
        entry.localNode = entry.remoteNode = nodes.get(target);
        entry.label = entry.localNode?.data.title ?? entry.label;
      }
      conflictingEdges(target).add(id);
    } else if (l) edges.set(id, l);
    else edges.delete(id);
  }
  const merged = install({ ...remote, viewport: local.viewport, settings: local.settings }, nodes, edges);
  const result = { merged, conflicts: [...conflicts.values()], local, remote };
  if (result.conflicts.length) result.merged = resolveNodeConflicts(result, {});
  return result;
}

export function resolveNodeConflicts(result: CanvasRebaseResult, choices: Record<string, NodeConflictResolution>) {
  const nodes = byId(result.merged.nodes), edges = byId(result.merged.edges);
  const localEdges = byId(result.local.edges);
  for (const entry of result.conflicts) {
    const { nodeId, localNode, edgeIds } = entry;
    if (choices[nodeId] !== "keepMine") continue;
    if (localNode) nodes.set(nodeId, localNode);
    else nodes.delete(nodeId);
    for (const id of edgeIds ?? []) {
      const edge = localEdges.get(id);
      if (edge) edges.set(id, edge);
      else edges.delete(id);
    }
  }
  const original = byId(result.local.nodes), remote = byId(result.remote.nodes);
  const geometry = new Set(result.conflicts.filter((entry) => entry.groups.includes("geometry_hierarchy")).map((entry) => entry.nodeId));
  const placed = new Set<string>();
  function place(id: string) {
    const node = nodes.get(id);
    if (!node || placed.has(id)) return;
    placed.add(id);
    if (node.parentId) place(node.parentId);
    if (!geometry.has(id)) return;
    const source = choices[id] === "keepMine" ? original : remote;
    const chosen = source.get(id);
    if (!chosen) return;
    const from = offset(chosen, source), to = offset(node, nodes);
    if (from.x === to.x && from.y === to.y && equal(chosen.position, node.position)) return;
    nodes.set(id, { ...node, position: {
      x: chosen.position.x + from.x - to.x, y: chosen.position.y + from.y - to.y,
    } });
  }
  for (const id of geometry) place(id);
  return install(result.merged, nodes, edges);
}
