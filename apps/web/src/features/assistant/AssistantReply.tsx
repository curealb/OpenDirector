import { memo, useEffect, useMemo, useRef, useState } from "react";
import { Streamdown } from "streamdown";
import type { LinkSafetyModalProps } from "streamdown";
import type { ChatMessage, ChatTool } from "../../backend/chat";
import type { Translate } from "../../i18n/I18nProvider.tsx";
import type { MessageKey } from "../../i18n/types.ts";
import { CanvasIcon } from "../canvas/CanvasIcon";
import type { CanvasNode } from "../providers/model";
import { canvasTargets, parseCanvasLinks } from "./canvasLinks.ts";
import { AssistantLinkInfo } from "./AssistantLinkInfo";
import { activityProgress, activitySegments, replySections, toolDisplayStatus, toolLabel } from "./assistantActivity.ts";
import { ExecutionHistory, ToolIcon, useDisclosure } from "./AssistantExecutionHistory.tsx";
import type { ToolDisplayStatus } from "./assistantActivity.ts";
import { assistantToolText } from "./assistantToolText.ts";
import { assistantCitationFormatter } from "./assistantCitations.ts";
import { assistantFailureText } from "./assistantFailure";
import { defaultTranslate } from "./assistantTranslate.ts";
import { chatTurnTiming } from "./turnTiming.ts";
import { hidePartialSuggestionMarker, parseSuggestedReplies } from "./suggestedReplies.ts";

const STATUS: Record<ToolDisplayStatus, MessageKey> = {
  running: "assistant.reply.status.running",
  complete: "assistant.reply.status.complete",
  unsettled: "assistant.reply.status.unsettled",
  jobsRunning: "assistant.reply.status.jobsRunning",
  failed: "assistant.reply.status.failed",
  interrupted: "assistant.reply.status.interrupted",
};

function ToolActivity({ tool, t, open, onOpenChange }: {
  tool: ChatTool;
  t: Translate;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const status = toolDisplayStatus(tool);
  const statusClass = status === "jobsRunning" ? "jobs-running" : status;
  return (
    <details
      className={`cw-chat-activity is-${statusClass}`}
      open={open}
      onToggle={(event) => { if (event.currentTarget.open !== open) onOpenChange(event.currentTarget.open); }}
    >
      <summary>
        <ToolIcon tool={tool} />
        <span>{toolLabel(tool, t)}</span>
        <small>{t(STATUS[status])}</small>
        <CanvasIcon name="chevronRight" size={14} />
      </summary>
      <div className="cw-chat-activity-detail">
        {(tool.error || tool.message) && (
          <p>{assistantToolText(tool.error || tool.message!, t, tool.code)}</p>
        )}
        {tool.arguments && <details className="cw-chat-tool-data">
          <summary><CanvasIcon name="chevronRight" size={12} />{t("assistant.reply.arguments")}</summary>
          <pre>{JSON.stringify(tool.arguments, null, 2)}</pre>
        </details>}
        {tool.result !== undefined && <details className="cw-chat-tool-data">
          <summary><CanvasIcon name="chevronRight" size={12} />{t("assistant.reply.result")}{tool.resultTruncated ? t("assistant.reply.truncated") : ""}</summary>
          <pre>{tool.result}</pre>
          {tool.resultTruncated && <p>{t("assistant.reply.truncatedDetail")}</p>}
        </details>}
        {tool.taskId && (
          <p>
            {t("assistant.reply.task")}<code>{tool.taskId}</code>
          </p>
        )}
      </div>
    </details>
  );
}

export const AssistantReply = memo(function AssistantReply({
  message,
  thinking,
  onSuggestion,
  canvas,
  t = defaultTranslate,
}: {
  message: ChatMessage;
  thinking: boolean;
  canvas?: { projectId: string; visibleNodes: CanvasNode[]; locate: (id: string) => void };
  onSuggestion?: (text: string) => void;
  /** Injected by the panel; standalone mounts fall back to the active locale. */
  t?: Translate;
}) {
  const [copyState, setCopyState] = useState<"idle" | "copied" | "failed">("idle");
  const formatText = useMemo(() => assistantCitationFormatter(
    message.text, message.sources, message.status === "streaming", t,
  ), [message.text, message.sources, message.status, t]);
  const linkSafety = useMemo(() => ({
    enabled: true,
    renderModal: (props: LinkSafetyModalProps) => props.isOpen ? <AssistantLinkInfo {...props} t={t} /> : null,
  }), [t]);
  const copyLabel =
    copyState === "copied"
      ? t("assistant.reply.copied")
      : copyState === "failed"
        ? t("assistant.reply.copyFailed")
        : t("assistant.reply.copyReply");
  const markdown = (text: string, key: string) =>
    text && (
      <Streamdown
        key={key}
        className="cw-chat-markdown"
        controls={false}
        mode={message.status === "streaming" ? "streaming" : "static"}
        isAnimating={message.status === "streaming"}
        linkSafety={linkSafety}
      >
        {formatText(text)}
      </Streamdown>
    );
  const timing = chatTurnTiming(message, t);
  const sections = useMemo(() => replySections(message), [message]);
  const { segments, liveTail } = useMemo(() => activitySegments(message), [message]);
  const streaming = message.status === "streaming";
  const disclosure = useDisclosure();
  const previousStatus = useRef(message.status);
  useEffect(() => {
    if (previousStatus.current === "streaming" && message.status !== "streaming") disclosure.set("history", false);
    previousStatus.current = message.status;
  }, [message.status, disclosure]);
  const lastPart = sections.reply.at(-1) ?? sections.activity.at(-1);
  const tail = lastPart?.type === "text" && lastPart.id === "tail" ? lastPart.text : "";
  const links = useMemo(() => message.status === "complete" ? parseCanvasLinks(tail) : null, [message.status, tail]);
  const targets = useMemo(() => links && canvas ? canvasTargets(links, canvas.projectId, canvas.visibleNodes) : [],
    [links, canvas?.projectId, canvas?.visibleNodes]);
  const targetLabel = (node: CanvasNode) => {
    const title = node.data.title;
    const same = targets.filter(item => item?.data.title === title);
    return same.length > 1
      ? t("assistant.reply.locateRepeated", { title, index: same.indexOf(node) + 1, total: same.length })
      : t("assistant.reply.locateItem", { title });
  };
  const prose = links?.text ?? tail;
  const suggestionBlock = useMemo(() => parseSuggestedReplies(prose), [prose]);
  const parsed = suggestionBlock?.suggestions;
  const suggestions = parsed && parsed.options.length >= 3 ? parsed : null;
  const suggest = message.status === "complete" ? onSuggestion : undefined;
  const copyTail = suggestions?.prefix || (suggestionBlock?.textWithoutMarker ?? hidePartialSuggestionMarker(prose));
  const tailText = suggestions && suggest ? suggestions.prefix : parsed === null ? prose : copyTail;
  const renderPart = (part: ReturnType<typeof replySections>["reply"][number]) => part.type === "text"
    ? markdown(part.id === "tail" ? tailText : part.text, part.id)
    : null;
  const renderTool = (tool: ChatTool) => (
    <ToolActivity
      key={tool.id}
      tool={tool}
      t={t}
      open={disclosure.isOpen(`tool:${tool.id}`)}
      onOpenChange={(open) => disclosure.set(`tool:${tool.id}`, open)}
    />
  );
  const body = liveTail === null ? sections.reply : [{ type: "text" as const, id: "tail", text: liveTail }];
  const runningTool = [...(message.tools ?? [])].reverse().find((tool) => tool.status === "running");
  const runningCall = runningTool !== undefined;
  return (
    <>
      {!!message.plan?.length && <details className="cw-chat-plan cw-chat-activity">
        <summary>
          <CanvasIcon name="sparkle" size={15} />
          <span>{t("assistant.reply.plan")}</span>
          <small>{t("assistant.reply.progress", { done: message.plan.filter((step) => step.status === "completed").length, total: message.plan.length })}</small>
          <CanvasIcon name="chevronRight" size={14} />
        </summary>
        <ol>{message.plan.map((step, index) => <li key={index} data-status={step.status}>
          {step.content}
        </li>)}</ol>
      </details>}
      {(message.tools?.length ?? 0) > 0 && (
        <ExecutionHistory message={message} segments={segments} disclosure={disclosure} renderTool={renderTool} t={t} />
      )}
      {liveTail !== null && (
        <div className="cw-chat-progress cw-chat-replying" role="status">
          <span className="cw-chat-waiting" aria-hidden="true"><i /><i /><i /></span>
          {t("assistant.reply.replyingNow")}
        </div>
      )}
      {body.map(renderPart)}
      {links && canvas && targets.length > 0 && (
        <div className="cw-chat-suggestions" role="group" aria-label={t("assistant.reply.locate")}>
          {targets.map((node, index) => (
            <button key={links.ids[index]} type="button" disabled={!node}
              onClick={() => node && canvas.locate(node.id)}>
              {node ? targetLabel(node) : t("assistant.reply.unavailable")}
            </button>
          ))}
        </div>
      )}
      {suggestions && suggest && (
        <div className="cw-chat-suggestions" role="group" aria-label={t("assistant.reply.suggestions")}>
          {suggestions.options.map((text) => (
            <button key={text} type="button" title={t("assistant.reply.useSuggestion")} onClick={() => suggest(text)}>{text}</button>
          ))}
        </div>
      )}
      {streaming && (liveTail === null || runningCall) && (
        <div className="cw-chat-progress" role="status" aria-live="polite">
          <span className="cw-chat-waiting" aria-hidden="true"><i /><i /><i /></span>
          {runningTool && <ToolIcon tool={runningTool} />}
          {activityProgress(message, thinking, t)}
        </div>
      )}
      {timing && <small className="cw-assistant-message-status cw-assistant-turn-timing">{timing}</small>}
      {(!message.text || message.errorCode === "agent_cli_cleanup_failed") &&
        (!message.tools?.length || !!message.error) &&
        message.status !== "streaming" && (
          <p className={message.error ? "cw-chat-progress is-failed" : "cw-chat-progress"}>
            {assistantFailureText(message, t) || t("assistant.reply.empty")}
          </p>
        )}
      {!!message.text && message.status !== "streaming" && (
        <div className="cw-chat-message-actions">
          <button
            type="button"
            aria-label={copyLabel}
            title={copyLabel}
            onClick={async () => {
              try {
                const plainReply = tail ? message.text.slice(0, -tail.length) + copyTail : message.text;
                await navigator.clipboard.writeText(formatText(plainReply));
                setCopyState("copied");
              } catch {
                setCopyState("failed");
              }
            }}
          >
            <CanvasIcon name="copy" size={15} />
            <span>{copyState === "copied" ? t("assistant.reply.copied") : t("assistant.reply.copy")}</span>
          </button>
        </div>
      )}
    </>
  );
});
