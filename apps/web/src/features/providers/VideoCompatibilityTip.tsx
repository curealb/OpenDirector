import { useEffect, useState, type MouseEvent } from "react";
import { parseAssetSource } from "../../backend/assetSource.ts";
import {
  creationClient,
  type VideoConversionTask,
} from "../../backend/creationClient.ts";
import { useT } from "../../i18n/I18nProvider.tsx";
import { inspectVideoPlaybackCompatibility } from "./videoCompatibility.ts";

const ACTIVE_STATUSES = new Set(["queued", "running"]);
const POLL_INTERVAL_MS = 600;

export interface VideoCompatibilityTipProps {
  source?: string;
  itemId?: string;
  locked?: boolean;
  readOnly?: boolean;
  playbackError?: boolean;
}

export function VideoCompatibilityTip({
  source,
  itemId,
  locked = false,
  readOnly = false,
  playbackError = false,
}: VideoCompatibilityTipProps) {
  const t = useT();
  const parsed = parseAssetSource(source);
  const projectId = parsed?.projectId;
  const assetId = parsed?.assetId;
  const asset =
    projectId && source
      ? creationClient(projectId).assetForSource(source)
      : undefined;
  const issue = inspectVideoPlaybackCompatibility(asset, { playbackError });

  const [dismissedFor, setDismissedFor] = useState<string | null>(null);
  const [task, setTask] = useState<VideoConversionTask | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [localError, setLocalError] = useState<string | null>(null);

  // Reset per-asset tip state when the node switches versions/assets.
  useEffect(() => {
    setTask(null);
    setSubmitting(false);
    setLocalError(null);
    setDismissedFor(null);
  }, [assetId]);

  // Resume displaying an in-flight conversion if the user reloaded the page.
  useEffect(() => {
    if (!issue || !projectId || !itemId || !assetId) return;
    let active = true;
    void creationClient(projectId)
      .listVideoCompatibility(itemId)
      .then((tasks) => {
        if (!active) return;
        const running = tasks.find(
          (entry) =>
            entry.sourceAssetId === assetId && ACTIVE_STATUSES.has(entry.status),
        );
        if (running) setTask(running);
      })
      .catch(() => {
        // Non-fatal: the user can still trigger conversion manually.
      });
    return () => {
      active = false;
    };
  }, [issue?.reason, projectId, itemId, assetId]);

  // Poll active conversion task until it settles, then refresh snapshot so
  // the adopted compatible MP4 replaces the preview immediately.
  useEffect(() => {
    if (!projectId || !task || !ACTIVE_STATUSES.has(task.status)) return;
    let active = true;
    const timer = window.setTimeout(() => {
      void creationClient(projectId)
        .getVideoCompatibility(task.id)
        .then((next) => {
          if (!active) return;
          setTask(next);
          if (next.status === "succeeded") {
            void creationClient(projectId).refresh().catch(() => {});
          }
        })
        .catch((error: unknown) => {
          if (!active) return;
          setLocalError(
            error instanceof Error ? error.message : String(error),
          );
          setTask(null);
        });
    }, POLL_INTERVAL_MS);
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [projectId, task]);

  if (!issue || (assetId && dismissedFor === assetId)) return null;

  const busy = submitting || (task !== null && ACTIVE_STATUSES.has(task.status));
  const failedMessage =
    localError ?? (task?.status === "failed" ? task.error : null);
  const notAdopted = task?.status === "succeeded" && !task.adopted;

  const message = busy
    ? t("canvasNodes.video.compat.converting")
    : failedMessage
      ? failedMessage
      : notAdopted
        ? t("canvasNodes.video.compat.notAdopted")
        : issue.reason === "unsupportedAudio"
          ? t("canvasNodes.video.compat.unsupportedAudio", {
              codecs: issue.audioCodecs.join(" / "),
            })
          : issue.reason === "mkvUnverifiedAudio"
            ? t("canvasNodes.video.compat.mkvUnverifiedAudio")
            : t("canvasNodes.video.compat.playbackError");

  const handleConvert = (event: MouseEvent<HTMLButtonElement>) => {
    event.stopPropagation();
    if (!projectId || !itemId || busy || locked || readOnly) return;
    setSubmitting(true);
    setLocalError(null);
    void creationClient(projectId)
      .startVideoCompatibility(itemId)
      .then((started) => {
        setTask(started);
        if (started.status === "succeeded") {
          void creationClient(projectId).refresh().catch(() => {});
        }
      })
      .catch((error: unknown) => {
        setLocalError(error instanceof Error ? error.message : String(error));
      })
      .finally(() => {
        setSubmitting(false);
      });
  };

  const handleDismiss = (event: MouseEvent<HTMLButtonElement>) => {
    event.stopPropagation();
    setDismissedFor(assetId ?? "current");
  };

  const canConvert = Boolean(projectId && itemId && !readOnly);

  return (
    <div
      className={`cw-video-compat-tip nodrag nopan${failedMessage ? " is-error" : ""}${busy ? " is-busy" : ""}`}
      role="status"
      data-testid="video-compatibility-tip"
      onClick={(event) => event.stopPropagation()}
      onPointerDown={(event) => event.stopPropagation()}
    >
      <span className="cw-video-compat-text">{message}</span>
      {canConvert && !notAdopted && (
        <button
          type="button"
          className="cw-video-compat-action nodrag nopan"
          disabled={busy || locked}
          title={locked ? t("canvasNodes.video.compat.lockedHint") : undefined}
          onClick={handleConvert}
        >
          {failedMessage
            ? t("canvasNodes.video.compat.retryAction")
            : t("canvasNodes.video.compat.convertAction")}
        </button>
      )}
      {!busy && (
        <button
          type="button"
          className="cw-video-compat-dismiss nodrag nopan"
          aria-label={t("canvasNodes.video.compat.dismiss")}
          onClick={handleDismiss}
        >
          ×
        </button>
      )}
    </div>
  );
}
