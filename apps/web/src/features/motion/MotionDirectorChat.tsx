import { memo, useState } from "react";
import { Streamdown } from "streamdown";
import { useI18n } from "../../i18n/I18nProvider.tsx";
import type { MessageKey } from "../../i18n/types.ts";
import type { MotionChatToolCall } from "./motionGenerate.ts";
import { localizeToolSummary } from "./motionPresets.ts";

export interface MotionDirectorMessage {
  id: string;
  role: "user" | "assistant";
  text: string;
  contextLabel?: string;
  styleLabel?: string;
  referenceThumb?: string;
  referenceName?: string;
  referenceAttachments?: Array<{ thumbDataUrl: string; name: string }>;
  tools?: MotionChatToolCall[];
  thinking?: boolean;
  modelName?: string;
  sceneUpdated?: boolean;
  status: "streaming" | "complete" | "error" | "aborted";
}

const KNOWN_DIRECTOR_TOOLS = new Set([
  "web_search",
  "web_fetch",
  "generate_image",
  "prepare_reference_asset",
  "read_motion_skill",
  "inspect_scene",
  "inspect_frames",
  "set_scene_theme",
  "replace_composition",
  "patch_clips",
  "upsert_clip_html",
  "patch_css",
  "patch_script",
  "remove_clips",
  "reorder_clip",
]);

function localizeToolName(name: string, t: (key: MessageKey) => string): string {
  if (KNOWN_DIRECTOR_TOOLS.has(name)) {
    return t(`motion.chat.tool.${name}` as MessageKey);
  }
  return name;
}

function formatJsonBlock(raw: string | Record<string, unknown> | undefined): string {
  if (raw === undefined) return "";
  if (typeof raw !== "string") {
    try {
      return JSON.stringify(raw, null, 2);
    } catch {
      return String(raw);
    }
  }
  const trimmed = raw.trim();
  if (trimmed.startsWith("{") || trimmed.startsWith("[")) {
    try {
      return JSON.stringify(JSON.parse(trimmed), null, 2);
    } catch {
      return trimmed;
    }
  }
  return trimmed;
}

const MotionToolItem = memo(function MotionToolItem({ tool }: { tool: MotionChatToolCall }) {
  const { t } = useI18n();
  const label = localizeToolName(tool.name, t);
  const statusKey = `motion.chat.toolStatus.${tool.status}` as MessageKey;
  const hasArgs = Boolean(tool.arguments && Object.keys(tool.arguments).length > 0);
  const hasResult = tool.result !== undefined && tool.result !== "";

  const displaySummary = localizeToolSummary(tool.summary, t);

  return (
    <details
      className={`cw-md-tool-item is-${tool.status}`}
      data-motion-tool-item={tool.name}
      data-tool-status={tool.status}
    >
      <summary className="cw-md-tool-item-summary">
        <span className={`cw-md-tool-dot is-${tool.status}`} aria-hidden="true">
          {tool.status === "running" ? (
            <span className="cw-motion-ai-spinner is-xs" />
          ) : tool.status === "complete" ? (
            "✓"
          ) : (
            "!"
          )}
        </span>
        <span className="cw-md-tool-label">{label}</span>
        {displaySummary && (
          <span className="cw-md-tool-summary" title={displaySummary}>
            {displaySummary}
          </span>
        )}
        <span className={`cw-md-tool-status is-${tool.status}`}>{t(statusKey)}</span>
        <span className="cw-md-tool-chevron" aria-hidden="true">
          ›
        </span>
      </summary>
      {(hasArgs || hasResult) && (
        <div className="cw-md-tool-detail">
          {hasArgs && (
            <div className="cw-md-tool-block">
              <div className="cw-md-tool-block-title">{t("motion.chat.toolArgs")}</div>
              <pre>{formatJsonBlock(tool.arguments)}</pre>
            </div>
          )}
          {hasResult && (
            <div className="cw-md-tool-block">
              <div className="cw-md-tool-block-title">{t("motion.chat.toolResult")}</div>
              <pre>{formatJsonBlock(tool.result)}</pre>
            </div>
          )}
        </div>
      )}
    </details>
  );
});

const MotionToolCallGroup = memo(function MotionToolCallGroup({
  tools,
}: {
  tools: MotionChatToolCall[];
}) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);

  const running = tools.filter((item) => item.status === "running");
  const completed = tools.filter((item) => item.status === "complete");
  const failed = tools.filter((item) => item.status === "failed");
  const activeRunning = running[running.length - 1];

  const headerText = activeRunning
    ? t("motion.chat.toolsRunning", { name: localizeToolName(activeRunning.name, t) })
    : failed.length > 0
      ? t("motion.chat.toolsDoneWithErrors", {
          done: completed.length,
          total: tools.length,
          failed: failed.length,
        })
      : t("motion.chat.toolsDone", { count: tools.length });

  return (
    <details
      className={`cw-md-tool-group${running.length > 0 ? " is-running" : ""}${failed.length > 0 ? " is-has-error" : ""}`}
      data-motion-tool-group="true"
      open={open}
      onToggle={(e) => setOpen(e.currentTarget.open)}
    >
      <summary className="cw-md-tool-group-summary">
        <span className="cw-md-tool-group-icon" aria-hidden="true">
          {running.length > 0 ? (
            <span className="cw-motion-ai-spinner is-xs" />
          ) : failed.length > 0 ? (
            "!"
          ) : (
            "✓"
          )}
        </span>
        <span className="cw-md-tool-group-title">{headerText}</span>
        <span className="cw-md-tool-group-count">
          {completed.length}/{tools.length}
        </span>
        <span className="cw-md-tool-chevron" aria-hidden="true">
          ›
        </span>
      </summary>
      {open && (
        <div className="cw-md-tool-list">
          {tools.map((tool) => (
            <MotionToolItem key={tool.id} tool={tool} />
          ))}
        </div>
      )}
    </details>
  );
});

export const MotionDirectorMessageCard = memo(function MotionDirectorMessageCard({
  message,
}: {
  message: MotionDirectorMessage;
}) {
  const { t } = useI18n();
  const hasTools = Boolean(message.tools && message.tools.length > 0);
  const hasRunningTool = Boolean(message.tools?.some((item) => item.status === "running"));

  if (message.role === "user") {
    return (
      <div
        className="cw-motion-chat-entry is-user"
        data-chat-entry-role="user"
        data-chat-entry-status="done"
      >
        {(message.contextLabel || message.styleLabel) && (
          <div className="cw-md-user-tags">
            {message.contextLabel && (
              <span className="cw-motion-chat-scope-tag">◎ {message.contextLabel}</span>
            )}
            {message.styleLabel && (
              <span className="cw-motion-chat-scope-tag is-style">✦ {message.styleLabel}</span>
            )}
          </div>
        )}
        {message.referenceAttachments && message.referenceAttachments.length > 0 ? (
          <div className="cw-md-user-refs" data-chat-user-refs="true">
            {message.referenceAttachments.map((att, idx) => (
              <div key={`${att.name}-${idx}`} className="cw-md-user-ref">
                <img src={att.thumbDataUrl} alt={att.name} />
                <span>{att.name}</span>
              </div>
            ))}
          </div>
        ) : message.referenceThumb ? (
          <div className="cw-md-user-ref">
            <img src={message.referenceThumb} alt={message.referenceName || ""} />
            {message.referenceName && <span>{message.referenceName}</span>}
          </div>
        ) : null}
        <p className="cw-motion-chat-text">{message.text}</p>
      </div>
    );
  }

  return (
    <div
      className={`cw-motion-chat-entry is-assistant is-${message.status}`}
      data-chat-entry-role="assistant"
      data-chat-entry-status={message.status}
    >
      {hasTools && <MotionToolCallGroup tools={message.tools!} />}

      {message.text && (
        <div className="cw-md-markdown-wrap">
          <Streamdown
            className="cw-md-markdown"
            controls={false}
            mode={message.status === "streaming" ? "streaming" : "static"}
            isAnimating={message.status === "streaming"}
          >
            {message.text}
          </Streamdown>
        </div>
      )}

      {message.status === "streaming" && !hasRunningTool && (
        <div className="cw-md-streaming-status" role="status" aria-live="polite">
          <span className="cw-md-dots" aria-hidden="true">
            <i />
            <i />
            <i />
          </span>
          <span>
            {message.thinking ? t("motion.chat.thinking") : t("motion.chat.responding")}
          </span>
        </div>
      )}

      {message.status === "aborted" && !message.text && (
        <p className="cw-md-aborted-note">{t("motion.chat.aborted")}</p>
      )}

      {message.status === "complete" && (message.modelName || message.sceneUpdated) && (
        <div className="cw-motion-chat-meta">
          {message.sceneUpdated && (
            <span className="cw-motion-chat-check" aria-hidden="true">
              ✓
            </span>
          )}
          <span>
            {[
              message.sceneUpdated ? t("motion.chat.sceneSynced") : null,
              message.modelName ?? null,
            ]
              .filter(Boolean)
              .join(" · ")}
          </span>
        </div>
      )}
    </div>
  );
});
