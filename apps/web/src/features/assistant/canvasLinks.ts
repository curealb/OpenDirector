import { fromMarkdown } from "mdast-util-from-markdown";

export const canvasMarker = "[opendirector-canvas]: #";
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

export function parseCanvasLinks(text: string) {
  if (!text.includes(canvasMarker)) return null;
  const last = fromMarkdown(text).children.at(-1);
  const offset = last?.position?.start.offset;
  if (last?.type !== "definition" || offset === undefined || last.position?.start.column !== 1 ||
    !last.url.startsWith("#") || text.slice(offset).trimEnd() !== canvasMarker + last.url.slice(1)) return null;
  const [projectId, ...ids] = last.url.slice(1).toLowerCase().split("/");
  if (!uuid.test(projectId) || !ids.length || ids.length > 12 ||
    !ids.every(id => uuid.test(id)) || new Set(ids).size !== ids.length) return null;
  return { text: text.slice(0, offset).trimEnd(), projectId, ids };
}

export function canvasTargets<T extends { id: string; type: string }>(
  links: NonNullable<ReturnType<typeof parseCanvasLinks>>,
  projectId: string,
  visible: readonly T[],
) {
  if (projectId !== links.projectId) return [];
  const nodes = new Map(visible.filter(node => node.type === "group" || node.type === "text")
    .map(node => [node.id, node]));
  return links.ids.map(id => nodes.get(id));
}
