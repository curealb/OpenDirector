import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import type { Asset } from "../../contracts/generated.ts";
import { creationClient, MEDIA_PRIORITY } from "../../backend/creationClient.ts";
import { CanvasIcon } from "../canvas/CanvasIcon.tsx";
import { useT } from "../../i18n/I18nProvider.tsx";

export interface AssetPreview {
  id: string;
  name: string;
  label: string;
  kind: string;
  asset: Asset | null;
  anchor: DOMRect;
}

export function HoverPreview({
  projectId,
  preview,
}: {
  projectId: string;
  preview: AssetPreview;
}) {
  const t = useT();
  const panel = useRef<HTMLDivElement>(null);
  const [content, setContent] = useState<string>();
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    const asset = preview.asset;
    if (!asset) return;
    const controller = new AbortController();
    const client = creationClient(projectId);
    // A video preview reads the whole file. Read it like on-screen canvas media
    // so leaving the row abandons it; otherwise moving the pointer down a list
    // of videos queues every file ahead of the canvas's own media.
    const pending =
      asset.kind === "image"
        ? client.thumbnailUrl(asset.id)
        : asset.kind === "text" && asset.metadata.size <= 65536
          ? client.textContent(asset.id)
          : asset.kind === "video"
            ? client.mediaUrl(asset.id, {
                signal: controller.signal,
                priority: MEDIA_PRIORITY.visible,
              })
            : Promise.resolve("");
    void pending
      .then((value) => {
        if (!controller.signal.aborted) setContent(value);
      })
      .catch(() => {
        if (!controller.signal.aborted) setFailed(true);
      });
    return () => controller.abort();
  }, [projectId, preview.asset]);
  useLayoutEffect(() => {
    const element = panel.current!;
    const bounds = element.getBoundingClientRect();
    const left = preview.anchor.left - bounds.width - 10;
    element.style.left = `${Math.max(12, Math.min(left >= 12 ? left : preview.anchor.right + 10, window.innerWidth - bounds.width - 12))}px`;
    element.style.top = `${Math.max(12, Math.min(preview.anchor.top, window.innerHeight - bounds.height - 12))}px`;
  }, [preview.anchor, content, failed]);
  const asset = preview.asset;
  return createPortal(
    <div
      ref={panel}
      id={`asset-preview-${preview.id}`}
      className="cw-creation-asset-preview"
      role="tooltip"
      aria-label={t("errors.preview.aria", { name: preview.name })}
    >
      <header>
        <strong>{preview.name}</strong>
        <span>{preview.label}</span>
      </header>
      {failed ? (
        <p>{t("errors.preview.unavailable")}</p>
      ) : !asset ? (
        <p>{t("errors.preview.empty")}</p>
      ) : content === undefined ? (
        <p>{t("errors.preview.loading")}</p>
      ) : asset.kind === "image" ? (
        <img src={content} alt={preview.name} onError={() => setFailed(true)} />
      ) : asset.kind === "video" ? (
        <video
          src={content}
          muted
          playsInline
          preload="metadata"
          onError={() => setFailed(true)}
          onLoadedMetadata={(event) => {
            const video = event.currentTarget;
            if (video.duration > 0.3)
              video.currentTime = Math.min(0.3, video.duration / 2);
          }}
        />
      ) : asset.kind === "text" && asset.metadata.size <= 65536 ? (
        <pre>
          {content
            ? content.slice(0, 4000) + (content.length > 4000 ? "\n…" : "")
            : t("errors.preview.emptyText")}
        </pre>
      ) : (
        <p>
          <CanvasIcon
            name={asset.kind === "file" ? "folder" : asset.kind}
            size={40}
          />
          <span>{preview.name}</span>
          <small>
            {asset.kind === "text"
              ? t("errors.preview.longText")
              : `${Math.ceil(asset.metadata.size / 1024)} KB`}
            {asset.metadata.durationSeconds != null &&
              ` · ${t("errors.preview.secondsUnit", {
                value: asset.metadata.durationSeconds.toFixed(1),
              })}`}
          </small>
        </p>
      )}
    </div>,
    document.body,
  );
}
export function AssetThumbnail({
  projectId,
  asset,
}: {
  projectId: string;
  asset: Asset;
}) {
  const element = useRef<HTMLSpanElement>(null);
  const [src, setSrc] = useState("");
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (asset.kind !== "image") return;
    let active = true;
    const observer = new IntersectionObserver((entries) => {
      if (!entries.some((entry) => entry.isIntersecting)) return;
      observer.disconnect();
      void creationClient(projectId)
        .thumbnailUrl(asset.id)
        .then((url) => {
          if (active) setSrc(url);
        })
        .catch(() => {
          if (active) setFailed(true);
        });
    });
    observer.observe(element.current!);
    return () => {
      active = false;
      observer.disconnect();
    };
  }, [projectId, asset.id, asset.kind]);
  return (
    <span
      ref={element}
      className="cw-creation-asset-thumbnail"
      aria-hidden="true"
    >
      {src && !failed ? (
        <img
          src={src}
          alt=""
          loading="lazy"
          decoding="async"
          onError={() => setFailed(true)}
        />
      ) : (
        <CanvasIcon
          name={asset.kind === "file" ? "folder" : asset.kind}
          size={24}
        />
      )}
    </span>
  );
}
