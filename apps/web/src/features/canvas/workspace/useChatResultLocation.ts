import { useEffect, useRef, useState } from "react";
import { getEditingState } from "../../../backend/editSession.ts";
import type { Asset } from "../../../contracts/generated.ts";
import { creationClient, currentAsset, visibleItems } from "../../../backend/creationClient.ts";
import { findAssetItem, showExistingItem, showNewAssetItem } from "../canvasAssetPlacement.ts";
import type { WorkspaceRuntime } from "./runtimeTypes.ts";

export function useChatResultLocation(rt: WorkspaceRuntime, requestCanvasEntry: () => boolean | Promise<boolean>) {
  const [destination, setDestination] = useState<{ projectId: string; itemId: string; assetId?: string } | null>(null);
  const queue = useRef(Promise.resolve());
  const { doc, canvasVisible, workspaceMode } = rt;

  // The ordinary mode switch preserves the viewport. Apply explicit focus only
  // after the canvas and the acknowledged display item have both been rendered.
  useEffect(() => {
    if (!destination) return;
    if (doc.id !== destination.projectId || !canvasVisible) {
      setDestination(null);
      return;
    }
    const snapshot = creationClient(doc.id).snapshot;
    const item = snapshot.canvasItems.find(candidate => candidate.id === destination.itemId);
    if (!item || !visibleItems(snapshot).has(item.id) ||
      (destination.assetId && currentAsset(snapshot, item)?.id !== destination.assetId)) {
      rt.notify(rt.t(destination.assetId ? "canvasNodes.assets.versionChanged" : "assistant.reply.unavailable"));
      setDestination(null);
      return;
    }
    const node = doc.nodes.find(candidate => candidate.id === item.id);
    if (!node) {
      if (!destination.assetId) setDestination(null);
      return;
    }
    if (destination.assetId) rt.selectAndFocus(node);
    else if (rt.selected.length === 1 && rt.selected[0] === item.id) rt.selectionPresentation.fitSelection();
    else {
      setDestination(null);
      return;
    }
    rt.root.current?.focus({ preventScroll: true });
    setDestination(null);
  }, [rt, destination, doc, canvasVisible]);

  const locate = async (asset: Asset, preferredId?: string | null) => {
    const active = () => rt.mounted.current && !rt.switchPending.current &&
      rt.doc.id === asset.projectId && rt.workspaceMode === workspaceMode;
    if (!active() || !await requestCanvasEntry() || !active()) return;
    const client = creationClient(asset.projectId);
    await rt.saveQueue.current?.wait();
    if (!active()) return;
    const snapshot = await client.refresh();
    if (!active()) return;
    const saved = snapshot.assets.find(candidate => candidate.id === asset.id);
    if (!saved) throw new Error(rt.t("canvas.workspace.error.assetMissing"));
    if (saved.revision !== asset.revision || saved.fingerprint !== asset.fingerprint)
      throw new Error(rt.t("canvasNodes.assets.versionChanged"));

    const item = findAssetItem(snapshot, saved.id, preferredId);
    // A handoff or a remote hide may have occurred while refreshing the snapshot.
    if (getEditingState(asset.projectId)?.mode === "preview" && (!item || !visibleItems(snapshot).has(item.id)))
      throw new Error(rt.t("canvas.workspace.preview.mode"));
    // Showing an unadopted candidate creates a material binding to this version.
    const itemId = item ? await showExistingItem(client, item)
      : await showNewAssetItem(client, saved, rt.center());
    if (!active()) return;
    showOnCanvas(itemId, saved.id);
  };

  const showOnCanvas = (itemId: string, assetId?: string) => {
    rt.setPanel(null);
    rt.changeWorkspaceMode("canvas");
    if (rt.assistantLayout.mobile) rt.setAssistantOpen(false);
    setDestination({ projectId: doc.id, itemId, assetId });
  };

  const locateCanvasItem = async (itemId: string) => {
    if (workspaceMode !== "canvas" && !await requestCanvasEntry()) return;
    if (!rt.mounted.current || rt.switchPending.current || rt.doc.id !== doc.id || rt.workspaceMode !== workspaceMode) return;
    const node = rt.doc.nodes.find(candidate => candidate.id === itemId);
    if (!node || (node.type !== "text" && node.type !== "group")) {
      rt.notify(rt.t("assistant.reply.unavailable"));
      return;
    }
    rt.setSelected([itemId]);
    rt.setDismissedComposer(null);
    showOnCanvas(itemId);
  };

  const viewChatResult = (asset: Asset, preferredId?: string | null) => {
    const next = queue.current.then(() => locate(asset, preferredId));
    queue.current = next.catch(() => {});
    return next;
  };
  return { viewChatResult, locateCanvasItem };
}
