import { memo, useContext, type MouseEvent } from "react";
import { NodeResizeControl, type Node, type NodeProps } from "@xyflow/react";
import { TEXT_NODE_MIN_SIZE } from "../providers/model";
import { TextNodeEditor } from "./TextNodeEditor";
import { TextCardBody } from "./ScreenplayView";
import { NodeFrame } from "./NodeFrame";
import type { CanvasNodeData, CanvasNodeKind, CanvasResource } from "../providers/model";
import { ResourcePreview } from "../media-tools/EditorModal";
import { resourceFromNode } from "./operations";
import { timelineDuration } from "../timeline/timeline";
import { SubjectNodeCard } from "../library/SubjectNodeCard";
import { CanvasIcon } from "./CanvasIcon";
import { AssetMediaActive, useAssetMedia, useInViewport } from "../library/useAssetMedia.tsx";
import { TooltipButton } from "./TooltipButton";
import { GeneratingOverlay } from "./GeneratingOverlay";
import { TimelinePendingVideo } from "../timeline/TimelineOutput";
import { CanvasVideoPreview } from "./CanvasMediaPreview";
import { parseAssetSource } from "../../backend/assetSource.ts";
import { MotionCardPreview } from "../motion/MotionCardPreview";
import { hasWebMotionContent } from "../motion/motionWebDoc";
import { useMotionNodeBackgroundStatus } from "../motion/motionRunStore";
import "./nodes.css";
import {
  CanvasActionsContext,
  type CanvasActions,
} from "./CanvasActionsContext";
import { useI18n } from "../../i18n/I18nProvider.tsx";
import type { MessageKey } from "../../i18n/types.ts";

export type CanvasFlowNode = Node<CanvasNodeData & { timelineOutput?: Parameters<typeof TimelinePendingVideo>[0]["output"] }, CanvasNodeKind>;

const kindNameKeys: Record<CanvasNodeKind, MessageKey> = {
  image: "canvasNodes.kind.image",
  video: "canvasNodes.kind.video",
  audio: "canvasNodes.kind.audio",
  text: "canvasNodes.kind.text",
  file: "canvasNodes.kind.file",
  group: "canvasNodes.kind.group",
  timeline: "canvasNodes.kind.timeline",
  subject: "canvasNodes.kind.subject",
  stack: "canvasNodes.kind.stack",
  tool: "canvasNodes.kind.tool",
  external: "canvasNodes.kind.external",
  motion: "canvasNodes.kind.motion",
  character_workshop: "workshop.title",
};

const toolRoleKeys: Record<string, MessageKey> = {
  camera: "canvasNodes.tool.role.camera",
  style: "canvasNodes.tool.role.style",
  palette: "canvasNodes.tool.role.palette",
  camera_motion: "canvasNodes.tool.role.cameraMotion",
};

function CanvasNodeContents({ id, data, selected }: NodeProps<CanvasFlowNode>) {
  const { t } = useI18n();
  const actions = useContext(CanvasActionsContext);
  const kind = data.kind;
  const posterFirst = kind === "video" && Boolean(parseAssetSource(data.src));
  const hasAsset = Boolean(data.src) && (posterFirst || data.assetState !== "missing");
  const [viewportProbe, inViewport] = useInViewport<HTMLSpanElement>();
  const mediaEnabled = useContext(AssetMediaActive) && inViewport;
  const media = useAssetMedia(
    !posterFirst && ["image", "video", "audio"].includes(kind) ? data.src : undefined,
    mediaEnabled,
  );
  const mediaPending = !posterFirst && Boolean(data.src) && media.state !== "ready";
  const locked = Boolean(actions?.isLocked(id));
  const activity = ["text", "image", "video", "audio", "motion"].includes(kind)
    ? actions?.generationActivity(id)
    : undefined;
  const selectMedia = (event: MouseEvent) => {
    event.stopPropagation();
    // Media controls keep their native playback behavior. Their nodrag surface
    // does not reach React Flow selection, so select it explicitly on a click.
    if (selected) actions?.reopenComposer(id, event);
    else actions?.select(id, event);
  };

  if (data.timelineOutput) return <TimelinePendingVideo id={id} selected={selected} output={data.timelineOutput} />;

  return (
    <AssetMediaActive.Provider value={mediaEnabled}>
    <NodeFrame
      id={id}
      kind={kind}
      title={data.title || t(kindNameKeys[kind])}
      selected={selected}
      empty={
        kind === "subject"
          ? !data.subject?.main?.src
          : kind === "character_workshop"
            ? !data.workshopSource?.src
            : !hasAsset && !mediaPending && !data.text
      }
      busy={Boolean(activity)}
    >
      <span
        ref={viewportProbe}
        className="cw-node-viewport-probe"
        aria-hidden="true"
      />
      {kind === "group" ? (
        <div className="cw-group-interior" />
      ) : kind === "subject" ? (
        <SubjectNodeCard id={id} data={data} actions={actions} />
      ) : ["timeline", "stack", "tool", "external", "motion", "character_workshop"].includes(kind) ? (
        <DomainCard id={id} data={data} actions={actions} />
      ) : kind === "text" ? (
        data.assetState === "loading" ? (
          <div className="cw-text-placeholder" role="status" aria-busy="true" data-canvas-text-loading>
            {t("canvasNodes.media.loading")}
          </div>
        ) : data.assetState === "missing" && data.backendAssetId ? (
          <div className="cw-text-placeholder" role="status">
            {t("canvasNodes.media.failed")}
          </div>
        ) : actions?.isTextEditing(id) ? (
          <TextNodeEditor
            id={id}
            defaultValue={data.text ?? ""}
            locked={locked}
            selections={actions.textSelections}
            className="cw-text-editor nodrag nopan nowheel"
            aria-label={t("canvasNodes.text.content", { title: data.title })}
            placeholder={t("canvasNodes.text.placeholder")}
            onFocus={() => actions?.beginEdit?.(id)}
            onBlur={() => actions?.finishTextEdit()}
            onUpdate={(text) => actions?.update(id, { text })}
            onKeyDown={(event) => {
              if (event.key !== "Escape" || event.nativeEvent.isComposing)
                event.stopPropagation();
            }}
          />
        ) : (
          <div
            className="cw-text-display nowheel"
            aria-label={t("canvasNodes.text.content", { title: data.title })}
          >
            {data.text ? (
              <TextCardBody text={data.text} />
            ) : (
              <span className="cw-text-placeholder">
                {t("canvasNodes.text.editHint")}
              </span>
            )}
          </div>
        )
      ) : mediaPending ? (
        <div
          className="cw-node-placeholder cw-node-media-status"
          role="status"
          aria-busy={media.state === "loading"}
        >
          <span className="cw-placeholder-symbol">
            <CanvasIcon name={kind} size={20} />
          </span>
          <span className="cw-placeholder-label">
            {t(
              media.state === "loading"
                ? "canvasNodes.media.loading"
                : "canvasNodes.media.failed",
            )}
          </span>
          {media.state === "failed" && (
            <button
              type="button"
              className="cw-placeholder-upload nodrag nopan"
              disabled={actions?.readOnly}
              onClick={(event) => {
                event.stopPropagation();
                media.retry();
              }}
            >
              {t("canvasNodes.media.retry")}
            </button>
          )}
        </div>
      ) : hasAsset ? (
        <div className="cw-node-media">
          {kind === "image" && (
            <img
              className="cw-image-preview"
              src={media.src}
              alt={data.title}
              draggable={false}
              onLoad={(event) =>
                actions?.metadata(id, {
                  width: event.currentTarget.naturalWidth,
                  height: event.currentTarget.naturalHeight,
                })
              }
            />
          )}
          {kind === "video" && (
            <CanvasVideoPreview
              className="cw-video-preview"
              key={data.src}
              src={posterFirst ? data.src : media.src}
              posterFirst={posterFirst}
              initialDuration={data.media?.durationSeconds}
              assetSource={data.src}
              itemId={id}
              locked={locked}
              readOnly={actions?.readOnly}
              playsInline
              preload="metadata"
              selected={selected}
              subtitleSrc={data.subtitleSrc}
              subtitleLanguage={data.subtitleLanguage}
              onClick={selectMedia}
              onDurationChange={(event) =>
                actions?.metadata(id, {
                  durationSeconds: event.currentTarget.duration,
                })
              }
              onLoadedMetadata={(event) =>
                actions?.metadata(id, {
                  width: event.currentTarget.videoWidth,
                  height: event.currentTarget.videoHeight,
                  durationSeconds: event.currentTarget.duration,
                })
              }
            />
          )}
          {kind === "audio" && data.mimeType?.startsWith("video/") && (
            <CanvasVideoPreview
              className="cw-video-preview"
              key={data.src}
              src={media.src}
              assetSource={data.src}
              itemId={id}
              locked={locked}
              readOnly={actions?.readOnly}
              playsInline
              preload="metadata"
              selected={selected}
              subtitleSrc={data.subtitleSrc}
              subtitleLanguage={data.subtitleLanguage}
              onClick={selectMedia}
              onDurationChange={(event) =>
                actions?.metadata(id, {
                  durationSeconds: event.currentTarget.duration,
                })
              }
              onLoadedMetadata={(event) =>
                actions?.metadata(id, {
                  width: event.currentTarget.videoWidth,
                  height: event.currentTarget.videoHeight,
                  durationSeconds: event.currentTarget.duration,
                })
              }
            />
          )}
          {kind === "audio" && !data.mimeType?.startsWith("video/") && (
            <div className="cw-audio-preview">
              <div className="cw-audio-wave" aria-hidden="true">
                {Array.from({ length: 32 }, (_, index) => (
                  <i
                    key={index}
                    style={{
                      height: `${14 + Math.sin(index * 1.8) ** 2 * 62}%`,
                    }}
                  />
                ))}
              </div>
              <audio
                className="nodrag nopan"
                src={media.src}
                controls
                preload="metadata"
                onClick={selectMedia}
                onDurationChange={(event) =>
                  actions?.metadata(id, {
                    durationSeconds: event.currentTarget.duration,
                  })
                }
                onLoadedMetadata={(event) =>
                  actions?.metadata(id, {
                    durationSeconds: event.currentTarget.duration,
                  })
                }
              />
            </div>
          )}
          {kind === "file" && (
            <button
              className="cw-file-preview nodrag nopan"
              onClick={(event) => {
                event.stopPropagation();
                actions?.preview(id);
              }}
            >
              <CanvasIcon name="file" size={38} />
              <strong>{data.title}</strong>
              <span>{data.mimeType || t("canvasNodes.file.local")}</span>
              <span className="cw-file-action">
                {t("canvasNodes.file.open")}{" "}
                <CanvasIcon name="arrowRight" size={14} />
              </span>
            </button>
          )}
        </div>
      ) : (
        <div className="cw-node-placeholder">
          <span className="cw-placeholder-symbol">
            <CanvasIcon name={kind} size={20} />
          </span>
          <span className="cw-placeholder-label">
            {data.assetState === "missing"
              ? t("canvasNodes.upload.missing")
              : t(kindNameKeys[kind])}
          </span>
          {!locked && (
            <button
              className="cw-placeholder-upload nodrag nopan"
              aria-label={t("canvasNodes.upload.aria", {
                kind: t(kindNameKeys[kind]),
              })}
              onClick={(event) => {
                event.stopPropagation();
                actions?.upload(id);
              }}
            >
              <CanvasIcon name="upload" size={14} />
              {t("canvasNodes.upload.local")}
            </button>
          )}
        </div>
      )}

      {kind === "text" && selected && !locked && (
        <NodeResizeControl
          position="bottom-right"
          className="cw-text-resize nodrag nopan"
          shouldResize={() => !actions?.readOnly}
          minWidth={TEXT_NODE_MIN_SIZE.width}
          minHeight={TEXT_NODE_MIN_SIZE.height}
          onResizeStart={() => actions?.beginResize()}
          // XYFlow emits the final dimensions after its resize-end callback.
          onResizeEnd={() => queueMicrotask(() => actions?.endResize())}
        >
          <span
            aria-label={t("canvasNodes.text.resize")}
            title={t("canvasNodes.text.resize")}
          >
            ◢
          </span>
        </NodeResizeControl>
      )}
      {activity && (
        <GeneratingOverlay
          activity={activity}
          hasAsset={
            hasAsset ||
            Boolean(data.text) ||
            hasWebMotionContent(data.motion?.web)
          }
        />
      )}
    </NodeFrame>
    </AssetMediaActive.Provider>
  );
}

// React Flow moves the wrapper; position-only props do not change card contents.
export const CanvasNodeView = memo(
  CanvasNodeContents,
  (previous, next) =>
    previous.id === next.id &&
    previous.data === next.data &&
    previous.selected === next.selected,
);

function CanvasVideoCover({ source, title }: { source: string; title: string }) {
  const t = useI18n().t;
  const poster = useAssetMedia(source, undefined, "canvas-thumbnail");
  return poster.src ? (
    <img src={poster.src} alt={title} draggable={false} />
  ) : (
    <div className="cw-domain-card-empty" role="status" aria-busy={poster.state === "loading"}>
      <CanvasIcon name="video" size={30} />
      <span>{t(poster.state === "loading" ? "canvasNodes.media.loading" : "canvasNodes.media.posterUnavailable")}</span>
      {poster.state === "failed" && (
        <button
          type="button"
          className="cw-placeholder-upload nodrag nopan"
          onClick={(event) => {
            event.stopPropagation();
            poster.retry();
          }}
        >
          {t("canvasNodes.media.retry")}
        </button>
      )}
    </div>
  );
}

function DomainCard({
  id,
  data,
  actions,
}: {
  id: string;
  data: CanvasNodeData;
  actions: CanvasActions | null;
}) {
  const { t } = useI18n();
  const kind = data.kind;
  const motionBg = useMotionNodeBackgroundStatus(id, kind === "motion");
  const stack = data.stack;
  const member =
    stack && actions?.getNode(stack.nodeIds[stack.activeIndex] ?? "");
  const stackResource = member
    ? (resourceFromNode(member) ?? member.data.subject?.main)
    : undefined;
  const timeline = data.timeline;
  const firstClip = timeline?.tracks.find((track) => track.kind === "visual")
    ?.clips[0];
  const resource: CanvasResource | undefined =
    kind === "stack"
      ? stackResource
      : kind === "timeline"
        ? firstClip?.resource
        : kind === "character_workshop"
          ? data.workshopSource
          : data.src
            ? { id, kind: "image", title: data.title, src: data.src }
            : undefined;
  return (
    <div
      className={`cw-domain-card cw-domain-card-${kind}${motionBg ? " is-motion-bg-running" : ""}`}
      onDoubleClick={
        kind === "character_workshop"
          ? (event) => {
              if (
                (event.target as Element).closest(
                  "button,input,textarea,select,a",
                )
              )
                return;
              event.stopPropagation();
              actions?.edit(id);
            }
          : undefined
      }
      data-motion-bg-running={motionBg ? "true" : undefined}
    >
      {(kind === "stack" || kind === "timeline" || kind === "external" || kind === "motion" || kind === "character_workshop") && (
        <div className="cw-domain-card-preview">
          {kind === "motion" && data.motion && hasWebMotionContent(data.motion.web) ? (
            <MotionCardPreview motion={data.motion} />
          ) : resource ? (
            resource.kind === "video" && parseAssetSource(resource.src)
              ? <CanvasVideoCover source={resource.src!} title={resource.title} />
              : <ResourcePreview resource={resource} controls={false} />
          ) : kind === "stack" && member?.type === "text" ? (
            <pre>
              {member.data.text ||
                member.data.prompt ||
                t("canvasNodes.stack.emptyText")}
            </pre>
          ) : (
            <div className="cw-domain-card-empty">
              <CanvasIcon name={kind} size={38} />
              <span>
                {kind === "timeline"
                  ? t("canvasNodes.stack.hint.text")
                  : kind === "stack"
                    ? t("canvasNodes.stack.hint.resource")
                    : kind === "motion"
                      ? t("canvasNodes.motion.empty")
                      : kind === "character_workshop"
                      ? t("workshop.importHint")
                      : t("canvasNodes.stack.hint.stage")}
              </span>
            </div>
          )}
          {kind === "motion" && motionBg && (
            <div className="cw-card-motion-bg-badges" data-motion-bg-badges="true">
              {motionBg.generating ? (
                <span className="cw-card-motion-bg-pill is-ai" data-motion-bg-ai="true">
                  <span className="cw-card-motion-bg-dot" aria-hidden="true" />
                  {motionBg.queuedCount > 0
                    ? t("motion.card.aiGeneratingQueued", { count: motionBg.queuedCount })
                    : t("motion.card.aiGenerating")}
                </span>
              ) : motionBg.queuedCount > 0 ? (
                <span className="cw-card-motion-bg-pill is-queue" data-motion-bg-queued="true">
                  {t("motion.card.aiQueuedOnly", { count: motionBg.queuedCount })}
                </span>
              ) : null}
              {motionBg.renderProgress !== null && (
                <span className="cw-card-motion-bg-pill is-export" data-motion-bg-export="true">
                  <span className="cw-card-motion-bg-dot" aria-hidden="true" />
                  {t("motion.card.exporting", { percent: motionBg.renderProgress })}
                </span>
              )}
            </div>
          )}
        </div>
      )}
      {kind === "motion" && data.motion && (
        <div className="cw-card-motion-meta">
          <span>
            {data.motion.width} × {data.motion.height}
            {data.motion.inputs?.length
              ? ` · ${t("motion.editor.refsBadge", { count: data.motion.inputs.length })}`
              : ""}
          </span>
          <span>
            {data.motion.duration.toFixed(1)}s · {data.motion.fps}fps
          </span>
        </div>
      )}
      {kind === "character_workshop" && (
        <div className="cw-card-workshop-summary">
          {t("workshop.overview", {
            segments: data.workshop?.segments.length ?? 0,
            bound:
              data.workshop?.segments.filter((s) => s.bindings.length).length ??
              0,
            done:
              data.workshop?.runs.filter(
                (r) => r.status === "succeeded" && r.kind !== "prompt" && !r.candidateHidden,
              ).length ?? 0,
          })}
        </div>
      )}
      {kind === "timeline" && (
        <div className="cw-card-timeline">
          <div className="cw-card-timeline-meta">
            <span>
              {timeline?.width ?? 1920} × {timeline?.height ?? 1080}
            </span>
            <span>
              {timeline ? timelineDuration(timeline).toFixed(1) : "0.0"}s ·{" "}
              {timeline?.fps ?? 30}fps
            </span>
          </div>
          {timeline?.tracks.slice(0, 3).map((track) => (
            <div className="cw-card-track" key={track.id}>
              <CanvasIcon
                name={track.kind === "audio" ? "audio" : "video"}
                size={11}
              />
              <span>
                {track.clips.length ? (
                  track.clips.slice(0, 10).map((clip) => (
                    <i
                      key={clip.id}
                      title={clip.resource.title}
                      style={{
                        flex: Math.max(
                          0.1,
                          (clip.outPoint - clip.inPoint) / clip.speed,
                        ),
                      }}
                    />
                  ))
                ) : (
                  <small>
                    {t(
                      track.kind === "audio"
                        ? "canvasNodes.stack.addAudio"
                        : "canvasNodes.stack.addClip",
                    )}
                  </small>
                )}
              </span>
            </div>
          ))}
        </div>
      )}
      {kind === "stack" && (
        <div className="cw-card-stack-controls nodrag nopan">
          <TooltipButton
            label={t("canvasNodes.stack.previous")}
            disabled={!stack?.nodeIds.length}
            onClick={() => actions?.cycleStack(id, -1)}
          >
            ‹
          </TooltipButton>
          <span>
            {stack?.nodeIds.length ? stack.activeIndex + 1 : 0} /{" "}
            {stack?.nodeIds.length ?? 0}
            <small>{member?.data.title ?? t("canvasNodes.stack.none")}</small>
          </span>
          <TooltipButton
            label={t("canvasNodes.stack.next")}
            disabled={!stack?.nodeIds.length}
            onClick={() => actions?.cycleStack(id, 1)}
          >
            ›
          </TooltipButton>
        </div>
      )}
      {kind === "tool" && (
        <div className="cw-card-tool">
          <span>
            <CanvasIcon
              name={
                data.tool?.kind === "palette"
                  ? "palette"
                  : data.tool?.kind === "style"
                    ? "sparkle"
                    : "camera"
              }
              size={25}
            />
            {t(toolRoleKeys[data.tool?.kind ?? "camera"])}
          </span>
          {data.tool?.fields.length ? (
            data.tool.fields.slice(0, 4).map((field, index) => (
              <div key={index}>
                <small>{field.name}</small>
                <strong>{field.values.join(" · ")}</strong>
              </div>
            ))
          ) : (
            <p>{t("canvasNodes.tool.hint")}</p>
          )}
        </div>
      )}
      {kind === "external" && (
        <div className="cw-card-stage-summary">
          <span>{t("canvasNodes.external.title")}</span>
          {data.external?.current && (
            <small>
              {t("canvasNodes.external.version", {
                id: data.external.current.versionId,
              })}
            </small>
          )}
        </div>
      )}
      {kind !== "subject" && (
        <button
          className="cw-card-open nodrag nopan"
          onClick={() => actions?.edit(id)}
        >
          <CanvasIcon name="edit" size={13} />
          {kind === "timeline"
            ? t("canvasNodes.action.openTimeline")
            : kind === "stack"
              ? t("canvasNodes.action.manageStack")
              : kind === "tool"
                ? t("canvasNodes.action.editParams")
                : kind === "motion"
                  ? t("canvasNodes.action.openMotion")
                  : kind === "character_workshop"
                  ? t("workshop.open")
                  : t("canvasNodes.action.openDirector")}
          <CanvasIcon name="chevronRight" size={13} />
        </button>
      )}
    </div>
  );
}

export default CanvasNodeView;
