import { useEffect, useState, type RefObject, type CSSProperties } from "react";
import { CanvasIcon } from "./CanvasIcon";
import { formatMediaTime } from "./mediaPlayback";
import { useT } from "../../i18n/I18nProvider";

export function WorkshopVideoControls({
  video,
  assetKey,
  fps,
  onSeek,
  onPause,
}: {
  video: RefObject<HTMLVideoElement | null>;
  assetKey?: string;
  fps: number;
  onSeek?: (time: number) => void;
  onPause?: () => void;
}) {
  const t = useT();
  const [state, setState] = useState({
    time: 0,
    duration: 0,
    paused: true,
    muted: false,
  });
  useEffect(() => {
    const media = video.current;
    if (!media) return;
    const update = () =>
      setState({
        time: media.currentTime,
        duration: Number.isFinite(media.duration) ? media.duration : 0,
        paused: media.paused,
        muted: media.muted,
      });
    const events = [
      "timeupdate",
      "loadedmetadata",
      "durationchange",
      "play",
      "pause",
      "volumechange",
      "seeked",
    ];
    events.forEach((e) => media.addEventListener(e, update));
    update();
    return () => events.forEach((e) => media.removeEventListener(e, update));
  }, [video, assetKey]);
  return (
    <div
      className="cw-ws-video-controls"
      onPointerDown={(e) => e.stopPropagation()}
    >
      <button
        aria-label={t(
          state.paused ? "canvasNodes.video.play" : "canvasNodes.video.pause",
        )}
        onClick={() => {
          const v = video.current;
          if (v) {
            if (v.paused) void v.play().catch(() => {});
            else {
              v.pause();
              onPause?.();
            }
          }
        }}
      >
        <CanvasIcon name={state.paused ? "play" : "pause"} size={14} />
      </button>
      <span>
        {formatMediaTime(state.time)} / {formatMediaTime(state.duration)}
      </span>
      <input
        type="range"
        style={
          {
            "--cw-playback-progress": `${state.duration ? Math.min(100, (state.time / state.duration) * 100) : 0}%`,
          } as CSSProperties
        }
        aria-label={t("canvasNodes.video.progress")}
        min={0}
        max={state.duration || 1}
        step={1 / fps}
        value={Math.min(state.time, state.duration || 1)}
        onChange={(e) => {
          const next = Number(e.target.value);
          const v = video.current;
          if (v) {
            v.pause();
            onPause?.();
            if (onSeek) onSeek(next);
            else v.currentTime = next;
          }
        }}
      />
      <button
        aria-label={t(
          state.muted ? "canvasNodes.video.unmute" : "canvasNodes.video.mute",
        )}
        onClick={() => {
          if (video.current) video.current.muted = !video.current.muted;
        }}
      >
        <CanvasIcon name={state.muted ? "volumeOff" : "volumeHigh"} size={14} />
      </button>
      <button
        aria-label={t("canvasNodes.video.fullscreen")}
        onClick={() => {
          if (document.fullscreenElement) void document.exitFullscreen();
          else
            void video.current?.parentElement
              ?.requestFullscreen()
              .catch(() => {});
        }}
      >
        <CanvasIcon name="fullscreen" size={14} />
      </button>
    </div>
  );
}
