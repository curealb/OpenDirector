import { itemSpec } from "../../backend/creationClient.ts";
import type { ProjectSnapshot } from "../../contracts/generated.ts";
import type { CanvasNode } from "../providers/model.ts";
import { generationDefaults } from "./generationCatalog.ts";

export function videoDraftSize(
  node: CanvasNode,
  ratio: string,
  snapshot: ProjectSnapshot,
) {
  const { data } = node;
  if (
    node.type !== "video" ||
    data.src ||
    data.backendAssetId ||
    data.mediaRole === "asset" ||
    data.generationProvenance
  )
    return;

  const item = snapshot.canvasItems.find((entry) => entry.id === node.id);
  if (
    item &&
    item.binding.role !== "empty" &&
    (item.binding.role !== "generation" || item.binding.materialOverride)
  )
    return;
  const spec = item && itemSpec(snapshot, item);
  if (
    spec?.currentResultId ||
    snapshot.jobs.some(
      (job) =>
        job.originItemId === node.id || job.inputSnapshot.spec.id === spec?.id,
    )
  )
    return;

  const preview =
    ratio === "auto" ? generationDefaults("video").aspectRatio : ratio;
  const [width, height] = preview.split(":").map(Number);
  if (!width || !height) return;
  const long = Math.max(node.width, node.height);
  return width >= height
    ? { width: long, height: (long * height) / width }
    : { width: (long * width) / height, height: long };
}
