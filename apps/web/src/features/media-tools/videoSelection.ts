import type { CanvasNode } from "../providers/model.ts";
import type { GenerationJob } from "../canvas/generationHistory.ts";

export type CompositeBinding = {
  contentAssetId: string;
  masks: { nodeId: string; assetId: string; subject?: string }[];
  custom: boolean;
};

function available(node: CanvasNode) {
  return (
    node.type === "video" &&
    node.data.src &&
    node.data.backendAssetId &&
    node.data.assetState !== "missing" &&
    node.data.assetState !== "loading"
  );
}

type Origin = {
  source: string;
  role: "mask" | "depth" | "other";
  subject?: string;
};

export function videoOrigins(jobs: readonly GenerationJob[]) {
  const origins = new Map<string, Origin>();
  for (const { status, tool, toolTask } of jobs) {
    if (
      status !== "succeeded" ||
      !tool ||
      !toolTask?.sourceAssetId ||
      toolTask.unavailable
    )
      continue;
    const role = toolTask.videoRole ?? "other";
    const subject = String(tool.parameters.prompt ?? "").trim();
    for (const id of toolTask.outputAssetIds ?? [])
      origins.set(id, { source: toolTask.sourceAssetId, role, subject });
  }
  return origins;
}

export function videoSelection(
  selected: readonly CanvasNode[],
  nodes: readonly CanvasNode[],
  origins: ReadonlyMap<string, Origin>,
) {
  if (!selected.length || selected.length > 2 || !selected.every(available))
    return;
  const [first, second] = selected;
  const origin = (node: CanvasNode) => origins.get(node.data.backendAssetId!);
  const isMask = (node: CanvasNode) => origin(node)?.role === "mask";
  const original = (node: CanvasNode) =>
    origin(node)?.role === "depth"
      ? origin(node)!.source
      : node.data.backendAssetId;
  function bind(content: CanvasNode, masks: CanvasNode[], custom = false) {
    return {
      content,
      binding: {
        contentAssetId: content.data.backendAssetId!,
        custom,
        masks: masks.map((mask) => ({
          nodeId: mask.id,
          assetId: mask.data.backendAssetId!,
          subject: origin(mask)?.subject,
        })),
      } satisfies CompositeBinding,
    };
  }
  if (second) {
    if (
      first.data.backendAssetId === second.data.backendAssetId ||
      (isMask(first) && isMask(second))
    )
      return;
    if (!isMask(first) && !isMask(second)) {
      const choices = selected.filter((candidate) => {
        const content = candidate === first ? second : first;
        return !origin(candidate) && origin(content)?.source !== candidate.data.backendAssetId;
      });
      if (!choices.length) return;
      return {
        choices: choices.map((mask) =>
          bind(mask === first ? second : first, [mask], true),
        ),
      };
    }
    const [mask, content] = isMask(first) ? [first, second] : [second, first];
    return {
      apply: bind(content, [mask], origin(mask)!.source !== original(content)),
    };
  }
  if (isMask(first)) {
    const source = nodes.find(
      (node) =>
        available(node) && node.data.backendAssetId === origin(first)!.source,
    );
    return { mask: true, apply: source && bind(source, [first]) };
  }
  const seen = new Set<string>();
  const masks = nodes.filter((node) => {
    const id = node.data.backendAssetId;
    if (
      !id ||
      seen.has(id) ||
      !available(node) ||
      !isMask(node) ||
      origin(node)!.source !== original(first)
    )
      return false;
    seen.add(id);
    return true;
  });
  return { apply: masks.length ? bind(first, masks) : undefined };
}

export function resolveComposite(
  binding: CompositeBinding,
  content: CanvasNode,
  nodes: readonly CanvasNode[],
) {
  const masks: CanvasNode[] = [];
  if (
    available(content) &&
    content.data.backendAssetId === binding.contentAssetId
  ) {
    for (const ref of binding.masks) {
      const candidate = nodes.find((node) => node.id === ref.nodeId);
      if (
        !candidate ||
        !available(candidate) ||
        candidate.data.backendAssetId !== ref.assetId
      )
        return { ...binding, masks: [] };
      const label = [
        candidate.data.title,
        ref.subject,
        binding.masks.length > 1 ? ref.assetId.slice(0, 8) : "",
      ]
        .filter(Boolean)
        .join(" · ");
      masks.push({ ...candidate, data: { ...candidate.data, title: label } });
    }
  }
  return { ...binding, masks };
}
