import type { Asset, ProjectSnapshot, TimelineDocument } from "../contracts/generated.ts";
import type { LinkedMediaResult } from "../features/canvas/linkedResults.ts";
import { CreationClient, objectVersion } from "./creationClient.ts";
import { CreationProjection } from "./creationProjection.ts";
import { tNow } from "../i18n/messages.ts";

export function timelineOutputItem(snapshot: ProjectSnapshot, itemId: string) {
  const source = snapshot.canvasItems.find((item) => item.id === itemId);
  if (source?.binding.role !== "editor") return undefined;
  const editorId = source.binding.objectRef.id;
  let firstCandidate = true;
  let assets: Map<string, Asset> | undefined;
  for (let index = snapshot.canvasItems.length - 1; index >= 0; index--) {
    const item = snapshot.canvasItems[index]!;
    if (item.kind !== "video" || item.binding.role !== "material" || !item.visible) continue;
    const assetId = item.binding.objectRef.assetId;
    if (!firstCandidate && !assets) {
      assets = new Map(snapshot.assets.map((asset) => [asset.id, asset]));
    }
    const asset = assets ? assets.get(assetId) : snapshot.assets.find((asset) => asset.id === assetId);
    firstCandidate = false;
    const origin = asset?.provenance;
    if (origin?.source === "rendered" && origin.editorDocumentId === editorId &&
      (!origin.sourceItemId || origin.sourceItemId === itemId)) return item;
  }
}

/** Captured when rendering starts, independent of subsequent editor changes. */
export function timelinePublication(
  client: CreationClient,
  snapshot: ProjectSnapshot,
  itemId: string,
  position?: { x: number; y: number },
  outputId?: string,
  renderTimeline?: TimelineDocument,
) {
  const item = snapshot.canvasItems.find((item) => item.id === itemId)!;
  if (item.binding.role !== "editor")
    throw new Error(tNow("errors.backend.timelineSourceMissing"));
  const editorId = renderTimeline?.id ?? item.binding.objectRef.id;
  const editor = renderTimeline ?? snapshot.editorDocuments.find((doc) => doc.id === editorId)!;
  outputId ??= timelineOutputItem(snapshot, itemId)?.id ?? crypto.randomUUID();
  const target = snapshot.canvasItems.find((item) => item.id === outputId);
  const projection = new CreationProjection(client);
  const commandId = crypto.randomUUID();
  let delivery:
    | {
        payload: {
          itemId: string;
          editorId: string;
          asset: Awaited<ReturnType<CreationProjection["importResource"]>>;
          outputId: string;
          expectedOutputRevision?: number;
          title: string;
          position: { x: number; y: number };
        };
        versions: ReturnType<typeof objectVersion>[];
      }
    | undefined;
  return async (result: LinkedMediaResult) => {
    if (!delivery) {
      const asset = await projection.importResource({ ...result, fresh: true, identity: commandId });
      delivery = {
        payload: {
          itemId,
          editorId,
          asset,
          outputId,
          ...(target ? { expectedOutputRevision: target.revision } : {}),
          title: result.title,
          position: position ?? {
            x: item.position.x + item.width + 80,
            y: item.position.y,
          },
        },
        versions: [
          objectVersion("canvas_item", item),
          ...(target ? [objectVersion("canvas_item", target)] : []),
          objectVersion("editor_document", editor),
          objectVersion("asset", {
            id: asset.assetId,
            revision: asset.revision,
          }),
        ],
      };
    }
    await client.command(
      "timeline.publishRender",
      delivery.payload,
      delivery.versions,
      undefined,
      commandId,
    );
    return true;
  };
}
