import { useMemo, useState } from "react";
import { errorMessage, headers, responseError } from "../../backend/api";
import {
  canvasSourceMedia,
  canvasSources,
  type CanvasSource,
} from "../../backend/canvasSources";
import { useT } from "../../i18n/I18nProvider";
import type { AssetRef } from "../../contracts/generated";
import { CanvasIcon } from "./CanvasIcon";
import { CanvasSourceCard } from "../library/CanvasSourceCard";
import { withMediaSuffix } from "../library/libraryClient";

const isImage = (source: CanvasSource) =>
  source.kind === "image" && source.main.kind === "image";

export type PickedImage = { title: string; ref?: AssetRef; file?: File };

export function WorkshopImagePicker({
  projectId,
  sources,
  resolveRef,
  onClose,
  onPick,
}: {
  projectId: string;
  sources: readonly CanvasSource[];
  resolveRef?: (nodeId: string) => AssetRef | undefined;
  onClose: () => void;
  onPick: (picks: PickedImage[]) => Promise<void>;
}) {
  const t = useT();
  const items = useMemo(() => sources.filter(isImage), [sources]);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const choose = (nodeId: string, additive: boolean) =>
    setSelected((current) => {
      if (!additive) return new Set([nodeId]);
      const next = new Set(current);
      if (next.has(nodeId)) next.delete(nodeId);
      else next.add(nodeId);
      return next;
    });
  const confirm = async () => {
    const chosen = items.filter((item) => selected.has(item.nodeId));
    if (!chosen.length || working) return;
    setWorking(true);
    setError("");
    try {
      let persisted: Promise<CanvasSource[]> | undefined;
      const picks = await Promise.all(
        chosen.map(async (source): Promise<PickedImage> => {
          const ref = resolveRef?.(source.nodeId);
          if (ref) return { title: source.title, ref };
          const current = (await (persisted ??= canvasSources(projectId, { fresh: true })))
            .find((entry) => entry.nodeId === source.nodeId && isImage(entry));
          if (!current) throw new Error(t("errors.backend.sourceMediaChanged"));
          const response = await fetch(
            canvasSourceMedia(projectId, current, "main"),
            { headers },
          );
          if (!response.ok) throw await responseError(response);
          const blob = await response.blob();
          const type = blob.type || current.main.mimeType;
          return {
            title: source.title,
            file: new File([blob], withMediaSuffix(source.title, type), {
              type: type || "application/octet-stream",
            }),
          };
        }),
      );
      await onPick(picks);
    } catch (reason) {
      setError(errorMessage(reason));
    } finally {
      setWorking(false);
    }
  };
  return (
    <div
      className="cw-lib-overlay"
      role="dialog"
      aria-modal="true"
      aria-label={t("workshop.pickImages")}
      onClick={(event) => {
        if (!working && event.target === event.currentTarget) onClose();
      }}
    >
      <div className="cw-lib-dialog cw-ws-image-picker">
        <header className="cw-lib-header">
          <strong className="cw-ws-image-picker-title">{t("workshop.pickImages")}</strong>
          <button
            type="button"
            className="cw-ws-image-picker-close"
            aria-label={t("library.close")}
            disabled={working}
            onClick={onClose}
          >
            <CanvasIcon name="close" />
          </button>
        </header>
        <div className="cw-lib-body">
          {error && <p role="alert">{error}</p>}
          {!items.length && (
            <p className="cw-lib-empty">{t("workshop.pickImagesEmpty")}</p>
          )}
          <div className="cw-lib-grid">
            {items.map((item) => (
              <CanvasSourceCard
                key={item.nodeId}
                item={item}
                projectId={projectId}
                selected={selected.has(item.nodeId)}
                preview={false}
                disabled={working}
                onSelect={() => choose(item.nodeId, true)}
                onOpen={(event) =>
                  choose(
                    item.nodeId,
                    Boolean(event?.ctrlKey || event?.metaKey),
                  )
                }
              />
            ))}
          </div>
        </div>
        <footer className="cw-lib-footer">
          <span role="status">
            {working
              ? t("library.processing")
              : t("library.selected", { count: selected.size })}
          </span>
          <div>
            <button
              type="button"
              disabled={working || !items.some((item) => selected.has(item.nodeId))}
              onClick={() => void confirm()}
            >
              {t("workshop.pickImagesAdd")}
            </button>
          </div>
        </footer>
      </div>
    </div>
  );
}
