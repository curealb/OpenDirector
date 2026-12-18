import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ComponentProps,
  type ReactNode,
} from "react";
import { VideoControls } from "./CanvasVideoControls";
import { useT } from "../../i18n/I18nProvider.tsx";
import { VideoCompatibilityTip } from "../providers/VideoCompatibilityTip";
import { useAssetMedia, useAssetText } from "../library/useAssetMedia.tsx";
import { videoFullscreenAction } from "./mediaPlayback";
import { cueAt, parseSrt } from "./subtitles";

/** Milliseconds a pointer must rest on a node before preview playback starts. */
const HOVER_PLAY_DELAY_MS = 300;

const Playback = createContext<{
  blocked: boolean;
  claim: (element: HTMLMediaElement) => void;
  owns: (element: HTMLMediaElement) => boolean;
}>({ blocked: false, claim: () => {}, owns: () => true });

export function useCanvasPlayback() {
  return useContext(Playback);
}
export function CanvasPlaybackProvider({
  blocked,
  children,
}: {
  blocked: boolean;
  children: ReactNode;
}) {
  const [visible, setVisible] = useState(() => !document.hidden);
  const owner = useRef<HTMLMediaElement | null>(null);
  useEffect(() => {
    const update = () => setVisible(!document.hidden);
    document.addEventListener("visibilitychange", update);
    return () => {
      document.removeEventListener("visibilitychange", update);
      owner.current?.pause();
    };
  }, []);
  useEffect(() => {
    if (blocked || !visible) owner.current?.pause();
  }, [blocked, visible]);
  // A new context object on every render would restart each preview's play
  // effect (pausing, then re-arming the hover delay). Keep the identity stable
  // so an unrelated workspace re-render cannot interrupt playback.
  const claim = useCallback((element: HTMLMediaElement) => {
    if (owner.current && owner.current !== element) owner.current.pause();
    owner.current = element;
  }, []);
  const owns = useCallback((element: HTMLMediaElement) => owner.current === element, []);
  const value = useMemo(
    () => ({ blocked: blocked || !visible, claim, owns }),
    [blocked, visible, claim, owns],
  );
  return <Playback.Provider value={value}>{children}</Playback.Provider>;
}

export type CanvasVideoPreviewProps = ComponentProps<"video"> & {
  /** Mirrors React Flow's selection flag so controls stay visible when selected. */
  selected?: boolean;
  posterFirst?: boolean;
  initialDuration?: number;
  assetSource?: string;
  /** Owning canvas item ID, enabling one-click compatible conversion. */
  itemId?: string;
  /** Whether the owning canvas item is locked. */
  locked?: boolean;
  /** Whether the canvas is currently read-only. */
  readOnly?: boolean;
  subtitleSrc?: string;
  subtitleLanguage?: string;
};

/**
 * A canvas video thumbnail that previews on hover and exposes playback controls.
 *
 * Interaction contract:
 * - Hovering starts muted playback after a short delay; leaving pauses and keeps
 *   the position. A finished video rewinds so the next hover replays it.
 * - Node selection, long press, context menu and node dragging never interrupt
 *   playback. Only real interruptions (dialogs, panning) block it.
 * - Controls appear while hovered or selected and never leak gestures to the
 *   canvas, so scrubbing does not move the node.
 */
export function CanvasVideoPreview({
  selected = false,
  assetSource,
  itemId,
  locked = false,
  readOnly = false,
  posterFirst = false,
  initialDuration = 0,
  subtitleSrc,
  subtitleLanguage,
  ...props
}: CanvasVideoPreviewProps) {
  const t = useT();
  const playback = useContext(Playback);
  const [requested, setRequested] = useState(false);
  const [manualPlay, setManualPlay] = useState(false);
  const [hoverReady, setHoverReady] = useState(false);
  const resolved = useAssetMedia(
    props.src, !posterFirst || requested, posterFirst ? "playback" : "original",
  );
  const [streamResult, setStreamResult] = useState<{ src: string; failed: boolean }>();
  const streamFailed = !!resolved.streaming && streamResult?.src === resolved.src && !!streamResult?.failed;
  const pendingStream = !!resolved.streaming && streamResult?.src !== resolved.src;
  const poster = useAssetMedia(posterFirst ? props.src : undefined, undefined, "canvas-thumbnail");
  const subtitle = useAssetText(subtitleSrc);
  const cues = useMemo(
    () => (subtitle.text ? parseSrt(subtitle.text) : []),
    [subtitle.text],
  );
  const element = useRef<HTMLVideoElement>(null);
  const frame = useRef<HTMLDivElement>(null);
  const requestedSeek = useRef<number | undefined>(undefined);
  const mutedRef = useRef(false);
  const playIntent = useRef(false);
  const [hovered, setHovered] = useState(false);
  const [playing, setPlaying] = useState(false);
  const [userPaused, setUserPaused] = useState(false);
  // Mirrors `ended` so the effect can decide whether a hover should trigger play.
  const ended = useRef(false);
  const [duration, setDuration] = useState(initialDuration);
  const [currentTime, setCurrentTime] = useState(0);
  const [muted, setMuted] = useState(false);
  const [fullscreen, setFullscreen] = useState(false);
  const [captionsEnabled, setCaptionsEnabled] = useState(true);
  const [playbackError, setPlaybackError] = useState(false);
  const controlsVisible = hovered || selected;
  const mayHoverPlay = hovered && !playback.blocked && !userPaused;
  const shouldPlay = !playback.blocked && (manualPlay || (mayHoverPlay && hoverReady));

  useEffect(() => {
    if (!mayHoverPlay) {
      setHoverReady(false);
      return;
    }
    const timer = setTimeout(() => {
      const media = element.current;
      if (!media) return;
      playback.claim(media);
      setRequested(true);
      setHoverReady(true);
    }, HOVER_PLAY_DELAY_MS);
    return () => clearTimeout(timer);
  }, [mayHoverPlay, playback]);

  useEffect(() => {
    if (playback.blocked) setManualPlay(false);
  }, [playback.blocked]);

  const startPlayback = useCallback((media: HTMLVideoElement) => {
    if (ended.current) {
      ended.current = false;
      media.currentTime = 0;
      setCurrentTime(0);
    }
    media.volume = 1;
    media.muted = mutedRef.current;
    void media.play().catch(() => {
      if (element.current !== media || !playback.owns(media) || !media.hasAttribute("src") ||
          !playIntent.current) return;
      media.muted = true;
      void media.play().catch(() => {});
    });
  }, [playback]);

  useEffect(() => {
    const media = element.current;
    playIntent.current = shouldPlay;
    if (!media) return;
    if (!shouldPlay) {
      media.pause();
      return;
    }
    if (resolved.src && media.paused && playback.owns(media)) startPlayback(media);
  }, [shouldPlay, resolved.src, playback, startPlayback]);

  // Paint the progress bar on rAF: `timeupdate` only fires around 4Hz, which
  // looks jumpy while the video plays.
  useEffect(() => {
    const media = element.current;
    if (!media || !playing) return;
    let frame = 0;
    const tick = () => {
      setCurrentTime(media.currentTime);
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [playing]);

  // Track fullscreen transitions triggered by any means, including Escape.
  useEffect(() => {
    const sync = () =>
      setFullscreen(
        document.fullscreenElement === frame.current ||
          document.fullscreenElement === element.current,
      );
    const media = element.current;
    document.addEventListener("fullscreenchange", sync);
    return () => {
      document.removeEventListener("fullscreenchange", sync);
      media?.pause();
      if (media?.getAttribute("src")?.startsWith("opendirector://app/_video/")) {
        media.removeAttribute("src");
        media.load();
      }
    };
  }, []);

  const retryOriginal = () => {
    if (streamFailed && requestedSeek.current === undefined && currentTime > 0)
      requestedSeek.current = currentTime;
    setStreamResult(undefined);
    setPlaybackError(false);
    resolved.retry(streamFailed);
  };

  const togglePlay = () => {
    const media = element.current;
    if (!media || playback.blocked) return;
    if ((!media.paused && !streamFailed) ||
        (manualPlay && (pendingStream || (!resolved.src && resolved.state !== "failed")))) {
      playIntent.current = false;
      setManualPlay(false);
      setUserPaused(true);
      media.pause();
      return;
    }
    if (resolved.state === "failed" || streamFailed) retryOriginal();
    playback.claim(media);
    setRequested(true);
    setUserPaused(false);
    setManualPlay(true);
    playIntent.current = true;
    if (resolved.src && !streamFailed) startPlayback(media);
  };

  const seek = (time: number) => {
    const media = element.current;
    if (!media) return;
    if (media.readyState < 1) {
      requestedSeek.current = time;
      setRequested(true);
      return;
    }
    media.currentTime = time;
    setCurrentTime(time);
    if (ended.current && time < media.duration) {
      ended.current = false;
      setManualPlay(false);
      setUserPaused(true);
    }
  };

  const toggleMute = () => {
    const media = element.current;
    if (!media) return;
    const next = !mutedRef.current;
    mutedRef.current = next;
    setMuted(next);
    media.muted = next;
    if (!next && media.paused && hovered && !userPaused && !playback.blocked && resolved.src) {
      playback.claim(media);
      void media.play().catch(() => {});
    }
  };

  const toggleFullscreen = () => {
    const media = element.current;
    if (!media) return;
    const action = videoFullscreenAction(
      document.fullscreenElement,
      frame.current,
      media,
      captionsEnabled && cues.length > 0,
    );
    if (action.exit) {
      void document.exitFullscreen().catch(() => {});
      return;
    }
    if (!action.target) return;
    void action.target
      .requestFullscreen()
      .then(() => {
        if (element.current !== media) return;
        playback.claim(media);
        setRequested(true);
        setUserPaused(false);
        setManualPlay(true);
      })
      .catch(() => {});
  };

  const caption = captionsEnabled ? cueAt(cues, currentTime) : undefined;

  const loadingOriginal = posterFirst && requested && (resolved.state === "loading" || pendingStream);
  const failedOriginal = requested && (resolved.state === "failed" || streamFailed);
  const failedPoster = posterFirst && poster.state === "failed" && !requested;

  return (
    <div
      ref={frame}
      className={`cw-video-frame${controlsVisible ? " is-controls-visible" : ""}${fullscreen ? " is-fullscreen" : ""}`}
      onPointerEnter={(event) => {
        if (event.pointerType !== "touch") setHovered(true);
      }}
      onPointerLeave={(event) => {
        // Dragging the node keeps the pointer captured, so a leave only matters
        // when the node itself is no longer hovered.
        if (event.pointerType === "touch" ||
            document.fullscreenElement === element.current ||
            document.fullscreenElement === frame.current ||
            element.current?.parentElement?.contains(event.relatedTarget as Node)) {
          return;
        }
        playIntent.current = false;
        setHovered(false);
        setHoverReady(false);
        setManualPlay(false);
        setUserPaused(false);
      }}
    >
      <video
        {...props}
        src={resolved.src}
        poster={posterFirst ? poster.src : props.poster}
        ref={element}
        className={`${props.className ?? ""}${fullscreen ? " is-fullscreen" : ""}`.trim()}
        muted={muted}
        onClick={(event) => {
          event.stopPropagation();
          props.onClick?.(event);
        }}
        onPlay={(event) => {
          if (playback.blocked || !playback.owns(event.currentTarget)) {
            event.currentTarget.pause();
            return;
          }
          ended.current = false;
          setPlaying(true);
          playback.claim(event.currentTarget);
          props.onPlay?.(event);
        }}
        onPause={(event) => {
          setPlaying(false);
          props.onPause?.(event);
        }}
        onEnded={(event) => {
          ended.current = true;
          setManualPlay(false);
          setPlaying(false);
          setCurrentTime(event.currentTarget.duration || 0);
          props.onEnded?.(event);
        }}
        onDurationChange={(event) => {
          if (Number.isFinite(event.currentTarget.duration))
            setDuration(event.currentTarget.duration);
          props.onDurationChange?.(event);
        }}
        onLoadedMetadata={(event) => {
          const media = event.currentTarget;
          if (requestedSeek.current !== undefined && Number.isFinite(media.duration)) {
            const position = Math.min(media.duration, requestedSeek.current);
            requestedSeek.current = undefined;
            media.currentTime = position;
            setCurrentTime(position);
          }
          props.onLoadedMetadata?.(event);
        }}
        onVolumeChange={(event) => {
          // Volume is never attenuated here: the clip plays at 100% and the
          // system volume decides how loud it is. Only mute is user-controlled.
          if (event.currentTarget.volume !== 1) event.currentTarget.volume = 1;
          mutedRef.current = event.currentTarget.muted;
          setMuted(event.currentTarget.muted);
          props.onVolumeChange?.(event);
        }}
        onSeeked={(event) => {
          setCurrentTime(event.currentTarget.currentTime);
          props.onSeeked?.(event);
        }}
        onLoadedData={(event) => {
          if (resolved.streaming && resolved.src === event.currentTarget.currentSrc && resolved.src) {
            setStreamResult({ src: resolved.src, failed: false });
          }
          props.onLoadedData?.(event);
        }}
        onError={(event) => {
          if (resolved.streaming && resolved.src === event.currentTarget.currentSrc && resolved.src) {
            setStreamResult({ src: resolved.src, failed: true });
            setPlaying(false);
            if (event.currentTarget.error?.code === MediaError.MEDIA_ERR_DECODE) setPlaybackError(true);
          } else setPlaybackError(true);
          props.onError?.(event);
        }}
      />
      {(loadingOriginal || failedOriginal || failedPoster) && (
        <div className="cw-video-load-status nodrag nopan" role="status" aria-busy={loadingOriginal}>
          {t(loadingOriginal
            ? "canvasNodes.media.loading"
            : failedOriginal ? "canvasNodes.media.failed" : "canvasNodes.media.posterUnavailable")}
          {(failedOriginal || failedPoster) && (
            <button
              type="button"
              className="cw-placeholder-upload nodrag nopan"
              onClick={(event) => {
                event.stopPropagation();
                if (failedOriginal) retryOriginal();
                else poster.retry();
              }}
            >
              {t("canvasNodes.media.retry")}
            </button>
          )}
        </div>
      )}
      <VideoCompatibilityTip
        source={assetSource ?? props.src}
        itemId={itemId}
        locked={locked}
        readOnly={readOnly}
        playbackError={playbackError}
      />
      {caption && (
        <div
          className="cw-video-captions"
          lang={subtitleLanguage}
          aria-live="off"
        >
          {caption.text}
        </div>
      )}
      {controlsVisible && (
        <VideoControls
          media={element.current}
          playing={playing || (manualPlay && loadingOriginal)}
          duration={duration}
          currentTime={currentTime}
          muted={muted}
          onTogglePlay={togglePlay}
          onSeek={seek}
          onToggleMute={toggleMute}
          onToggleFullscreen={toggleFullscreen}
          fullscreen={fullscreen}
          captionsAvailable={cues.length > 0}
          captionsEnabled={captionsEnabled}
          captionsLanguage={subtitleLanguage}
          onToggleCaptions={() => setCaptionsEnabled((enabled) => !enabled)}
        />
      )}
    </div>
  );
}
