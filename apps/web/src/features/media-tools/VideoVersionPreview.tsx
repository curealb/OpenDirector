import { useEffect, useRef, useState } from "react";
import { creationClient, MEDIA_PRIORITY } from "../../backend/creationClient.ts";
import { assetSource } from "../../backend/assetSource.ts";
import { errorMessage } from "../../backend/api.ts";
import { useI18n } from "../../i18n/I18nProvider.tsx";
import { formatDateTime } from "../../i18n/format";
import { downloadFile, downloadFilename } from "../library/assets";
import { CanvasIcon } from "../canvas/CanvasIcon";
import { VideoControls } from "../canvas/CanvasVideoControls";
import type { NodeVersion } from "../canvas/NodeVersionHistory";

export function VideoVersionPreview({
  projectId,
  version,
  isCurrent,
  active,
  onPreview,
  label,
  chosen,
  busy,
  onSelect,
  onExport,
}: {
  projectId: string;
  version: NodeVersion;
  isCurrent: boolean;
  label: string;
  chosen: boolean;
  busy: boolean;
  onSelect: () => void;
  onExport?: () => void;
  active: boolean;
  onPreview: (play: boolean) => void;
}) {
  const { t, locale } = useI18n();
  const { asset, available, createdAt } = version;
  const creationTime = active && createdAt ? Date.parse(createdAt) : NaN;
  const frame = useRef<HTMLDivElement>(null);
  const player = useRef<HTMLVideoElement>(null);
  const [visible, setVisible] = useState(false);
  const [poster, setPoster] = useState("");
  const [src, setSrc] = useState("");
  const [playing, setPlaying] = useState(false);
  const [hasFrame, setHasFrame] = useState(false);
  const [muted, setMuted] = useState(true);
  const [duration, setDuration] = useState(0);
  const [currentTime, setCurrentTime] = useState(0);
  const [fullscreen, setFullscreen] = useState(false);
  const [downloadPending, setDownloadPending] = useState(false);
  const downloadRequest = useRef<AbortController>(null);
  useEffect(() => () => downloadRequest.current?.abort(), []);
  const [error, setError] = useState("");
  useEffect(() => {
    if (!available || poster) return;
    const element = frame.current;
    if (!element) return;
    const observer = new IntersectionObserver(([entry]) => {
      setVisible(entry.isIntersecting);
    }, { root: element.closest(".cw-video-version-grid") });
    observer.observe(element);
    return () => observer.disconnect();
  }, [available, poster]);
  useEffect(() => {
    if (!visible || !available) return;
    if (poster) return;
    const abort = new AbortController();
    void creationClient(projectId).thumbnailUrl(asset.id, abort.signal).then((url) => {
      if (!abort.signal.aborted) setPoster(url);
    }).catch(() => {});
    return () => abort.abort();
  }, [projectId, asset.id, available, visible, poster]);
  useEffect(() => {
    if (!active || !available) {
      setSrc("");
      setPlaying(false);
      setHasFrame(false);
      setMuted(true);
      setCurrentTime(0);
      setDuration(0);
      setError("");
      return;
    }
    const abort = new AbortController();
    void creationClient(projectId).mediaUrl(asset.id, {
      signal: abort.signal,
      priority: MEDIA_PRIORITY.visible,
    }).then((url) => {
      if (!abort.signal.aborted) setSrc(url);
    }).catch((reason) => {
      if (!abort.signal.aborted) setError(errorMessage(reason));
    });
    return () => abort.abort();
  }, [projectId, asset.id, available, active]);
  useEffect(() => {
    const video = player.current;
    if (!active || !video) return;
    void video.play().catch(() => {});
    return () => video.pause();
  }, [active, src]);

  useEffect(() => {
    if (!active) return;
    const update = () => setFullscreen(document.fullscreenElement === frame.current);
    document.addEventListener("fullscreenchange", update);
    return () => document.removeEventListener("fullscreenchange", update);
  }, [active]);

  const download = async () => {
    if (downloadRequest.current) return;
    const abort = new AbortController();
    downloadRequest.current = abort;
    setDownloadPending(true);
    try {
      const blob = await creationClient(projectId).originalMedia(
        assetSource(projectId, asset.id), asset.metadata.mimeType, abort.signal,
      );
      if (!abort.signal.aborted)
        downloadFile(blob, downloadFilename(asset.name, asset.metadata.mimeType));
    } catch (reason) {
      if (!abort.signal.aborted) setError(errorMessage(reason));
    } finally {
      downloadRequest.current = null;
      if (!abort.signal.aborted) setDownloadPending(false);
    }
  };

  const toggleFullscreen = async () => {
    try {
      if (document.fullscreenElement === frame.current) await document.exitFullscreen();
      else await frame.current?.requestFullscreen();
    } catch (reason) {
      setError(errorMessage(reason));
    }
  };

  return (
    <div
      className="cw-video-version-preview"
      ref={frame}
      onPointerMove={(event) => {
        if (!active && available && event.pointerType !== "touch") onPreview(true);
      }}
      onPointerLeave={(event) => {
        if (event.pointerType !== "touch" && !fullscreen &&
            !event.currentTarget.querySelector(":focus-visible")) onPreview(false);
      }}
      onBlur={(event) => {
        if (!fullscreen && !event.currentTarget.contains(event.relatedTarget) &&
            !event.currentTarget.matches(":hover")) onPreview(false);
      }}
    >
      {poster && <img src={poster} alt="" decoding="async" />}
      {active && src && (
        <video
          ref={player}
          className={hasFrame ? "has-frame" : undefined}
          src={src}
          muted={muted}
          playsInline
          loop
          onLoadedData={() => setHasFrame(true)}
          onDurationChange={(event) => setDuration(event.currentTarget.duration)}
          onTimeUpdate={(event) => setCurrentTime(event.currentTarget.currentTime)}
          onPlaying={() => setPlaying(true)}
          onPause={() => setPlaying(false)}
          onError={() => setError(t("canvasNodes.version.playbackFailed"))}
          aria-label={asset.name}
        />
      )}
      <button
        type="button"
        className="cw-video-version-choice"
        role="radio"
        aria-label={label}
        aria-checked={chosen}
        disabled={busy}
        onClick={onSelect}
        onFocus={(event) => {
          if (available && event.currentTarget.matches(":focus-visible")) onPreview(true);
        }}
        onPointerUp={(event) => {
          if (available && event.pointerType === "touch") onPreview(!active);
        }}
      />
      {active && available && (
        <div className="cw-video-version-actions">
          {!isCurrent && (
            <button
              type="button"
              aria-label={t("canvasNodes.version.export")}
              title={t(version.inputSnapshot ? "canvasNodes.version.export" : "canvasNodes.version.exportNeedsGeneration")}
              disabled={busy || !onExport || !version.inputSnapshot}
              onClick={onExport}
            >
              <CanvasIcon name="exportToCanvas" size={15} />
            </button>
          )}
          <button
            type="button"
            aria-label={t("canvasNodes.version.download")}
            title={t("canvasNodes.version.download")}
            disabled={downloadPending}
            onClick={() => void download()}
          >
            <CanvasIcon name="download" size={15} />
          </button>
        </div>
      )}
      {active && hasFrame && (
        <VideoControls
          media={player.current}
          playing={playing}
          duration={duration}
          currentTime={currentTime}
          muted={muted}
          fullscreen={fullscreen}
          onTogglePlay={() => {
            const video = player.current;
            if (!video) return;
            if (video.paused) void video.play().catch(() => {});
            else video.pause();
          }}
          onSeek={(time) => { if (player.current) player.current.currentTime = time; }}
          onToggleMute={() => setMuted((value) => !value)}
          onToggleFullscreen={() => void toggleFullscreen()}
        />
      )}
      {active && !hasFrame && !error && available && (
        <span className="cw-video-version-status" role="status">
          {t("canvasNodes.version.reading")}
        </span>
      )}
      {(isCurrent || Number.isFinite(creationTime)) && (
        <div className="cw-video-version-labels">
          {isCurrent && (
            <span className="cw-video-version-current">{t("canvasNodes.version.current")}</span>
          )}
          {createdAt && Number.isFinite(creationTime) && (
            <time className="cw-video-version-time" dateTime={createdAt} title={t("canvasNodes.version.generationTime")}>
              {formatDateTime(locale, creationTime, {
                year: "numeric", month: "2-digit", day: "2-digit",
                hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
              })}
            </time>
          )}
        </div>
      )}
      {(!available || error) && (
        <span className="cw-video-version-status" role="status">
          {available
            ? t("canvasNodes.version.missingMedia", { error })
            : t("canvasNodes.version.missingFile")}
        </span>
      )}
    </div>
  );
}
