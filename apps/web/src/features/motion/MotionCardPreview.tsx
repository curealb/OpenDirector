import { useEffect, useMemo, useRef } from "react";
import { useI18n } from "../../i18n/I18nProvider.tsx";
import type { MotionData } from "./motionPresets.ts";
import {
  hasWebMotionContent,
  type MotionWebMediaBinding,
} from "./motionWebDoc.ts";
import { useResolvedMotionApiAssets } from "./motionWebApiAssets.ts";
import { buildWebMotionSrcdoc } from "./motionWebSrcdoc.ts";

export function MotionCardPreview({ motion }: { motion: MotionData }) {
  const { t } = useI18n();
  const hasWeb = hasWebMotionContent(motion.web);

  const rawBindings = useMemo(() => {
    const mediaBindings: MotionWebMediaBinding[] = [];
    for (const entry of motion.inputs ?? []) {
      if (
        (entry.resource.kind === "image" || entry.resource.kind === "video") &&
        entry.resource.src
      ) {
        mediaBindings.push({
          id: entry.id,
          kind: entry.resource.kind,
          title: entry.resource.title,
          src: entry.resource.src,
          width: entry.resource.width,
          height: entry.resource.height,
          durationSeconds: entry.resource.durationSeconds,
        });
      }
    }
    return mediaBindings;
  }, [motion.inputs]);

  const iframeRef = useRef<HTMLIFrameElement | null>(null);
  const { resolvedWeb, resolvedBindings, iframeBlobs } = useResolvedMotionApiAssets(
    hasWeb ? motion.web : null,
    rawBindings,
  );
  const latestBlobsRef = useRef(iframeBlobs);
  latestBlobsRef.current = iframeBlobs;

  useEffect(() => {
    if (Object.keys(iframeBlobs).length === 0) return;
    try {
      iframeRef.current?.contentWindow?.postMessage({ type: "od:blobs", blobs: iframeBlobs }, "*");
    } catch {
    }
  }, [iframeBlobs]);

  const srcdoc = useMemo(() => {
    if (!hasWeb || !resolvedWeb) return "";
    const duration =
      typeof motion.duration === "number" && Number.isFinite(motion.duration) && motion.duration > 0
        ? motion.duration
        : 6;
    const sampleTime = Math.min(duration * 0.45, Math.max(0.5, duration - 0.5));
    return buildWebMotionSrcdoc({
      web: resolvedWeb,
      duration,
      fps: motion.fps || 30,
      initialTime: sampleTime,
      mediaBindings: resolvedBindings,
      interactive: false,
      exportMode: false,
    });
  }, [hasWeb, resolvedWeb, motion.duration, motion.fps, resolvedBindings]);

  if (!hasWeb || !srcdoc) {
    return (
      <div
        style={{
          width: "100%",
          height: "100%",
          background: "linear-gradient(145deg, #0b1120 0%, #131c33 100%)",
          pointerEvents: "none",
        }}
      />
    );
  }

  return (
    <iframe
      ref={iframeRef}
      title={t("motion.preview.iframeTitle")}
      sandbox="allow-scripts"
      srcDoc={srcdoc}
      tabIndex={-1}
      onLoad={() => {
        const blobs = latestBlobsRef.current;
        if (Object.keys(blobs).length === 0) return;
        try {
          iframeRef.current?.contentWindow?.postMessage({ type: "od:blobs", blobs }, "*");
        } catch {
        }
      }}
      style={{
        width: "100%",
        height: "100%",
        border: "none",
        display: "block",
        pointerEvents: "none",
        background: "#0b1120",
      }}
    />
  );
}
