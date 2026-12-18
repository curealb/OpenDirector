import { useCallback, useEffect, useMemo, useState } from "react";
import type { ReactNode } from "react";
import type { ChatMessage, ChatTool } from "../../backend/chat";
import type { Translate } from "../../i18n/I18nProvider.tsx";
import type { MessageKey } from "../../i18n/types.ts";
import openDirectorLogo from "../../assets/open_director_logo.png";
import openDirectorLogoAnimation from "../../assets/open_director_logo_anim.gif";
import { CanvasIcon } from "../canvas/CanvasIcon";
import { segmentProgress, toolCounts, toolKind } from "./assistantActivity.ts";
import type { ActivitySegment, SegmentState } from "./assistantActivity.ts";
import { formatElapsed } from "./turnTiming.ts";

const PAGE = 50;

export interface Disclosure {
  isOpen(key: string): boolean;
  set(key: string, open: boolean): void;
  hidden(key: string): number | undefined;
  setHidden(key: string, count: number): void;
}

export function useDisclosure(): Disclosure {
  const [open, setOpen] = useState<ReadonlySet<string>>(() => new Set());
  const [hidden, setHiddenMap] = useState<ReadonlyMap<string, number>>(() => new Map());
  const set = useCallback((key: string, value: boolean) => setOpen((current) => {
    if (current.has(key) === value) return current;
    const next = new Set(current);
    if (value) next.add(key); else next.delete(key);
    return next;
  }), []);
  const setHidden = useCallback((key: string, count: number) => setHiddenMap((current) => {
    if (current.get(key) === count) return current;
    return new Map(current).set(key, count);
  }), []);
  return useMemo(() => ({
    isOpen: (key: string) => open.has(key),
    set,
    hidden: (key: string) => hidden.get(key),
    setHidden,
  }), [open, hidden, set, setHidden]);
}

function toggleWithPage(disclosure: Disclosure, key: string, next: boolean, total: number) {
  if (next && disclosure.hidden(key) === undefined) disclosure.setHidden(key, Math.max(0, total - PAGE));
  disclosure.set(key, next);
}

export function ToolIcon({ tool }: { tool: ChatTool }) {
  const kind = toolKind(tool);
  if (kind === "opendirector") {
    const running = tool.status === "running";
    return (
      <picture className="cw-chat-tool-icon is-logo" aria-hidden="true">
        {running && <source media="(prefers-reduced-motion: reduce)" srcSet={openDirectorLogo} />}
        <img src={running ? openDirectorLogoAnimation : openDirectorLogo} width={14} height={14} alt="" />
      </picture>
    );
  }
  return <CanvasIcon className="cw-chat-tool-icon" name={kind === "terminal" ? "terminal" : "tool"} size={14} />;
}

function HistoryTimer({ startedAt, t }: { startedAt?: string | null; t: Translate }) {
  const start = startedAt ? Date.parse(startedAt) : Number.NaN;
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!Number.isFinite(start)) return;
    setNow(Date.now());
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [start]);
  if (!Number.isFinite(start)) return null;
  const time = formatElapsed(now - start);
  return <span className="cw-chat-timer" role="timer" aria-live="off" aria-label={t("assistant.reply.elapsed", { time })}>{time}</span>;
}

const STATE_KEYS: Record<SegmentState, MessageKey> = {
  running: "assistant.reply.status.running",
  complete: "assistant.reply.status.complete",
  failed: "assistant.reply.status.failed",
  interrupted: "assistant.reply.status.interrupted",
};

function StateIcon({ state }: { state: SegmentState }) {
  if (state === "running") return <span className="cw-chat-spin" />;
  if (state === "failed") return <CanvasIcon name="close" size={12} />;
  if (state === "interrupted") return <CanvasIcon name="minus" size={12} />;
  return <CanvasIcon name="check" size={12} />;
}

function SegmentRow({ segment, disclosure, renderTool, t }: {
  segment: ActivitySegment;
  disclosure: Disclosure;
  renderTool: (tool: ChatTool) => ReactNode;
  t: Translate;
}) {
  const key = `seg:${segment.id}`;
  const open = disclosure.isOpen(key);
  const progress = segmentProgress(segment.tools);
  const hidden = disclosure.hidden(key) ?? 0;
  return (
    <details
      className={`cw-chat-segment is-${segment.state}`}
      open={open}
      onToggle={(event) => {
        const next = event.currentTarget.open;
        if (next !== open) toggleWithPage(disclosure, key, next, segment.tools.length);
      }}
    >
      <summary>
        <span className="cw-chat-segment-state" aria-hidden="true"><StateIcon state={segment.state} /></span>
        <span className={`cw-chat-segment-title${segment.title ? "" : " is-untitled"}`}>
          {segment.title || t("assistant.reply.segmentStart")}
        </span>
        <small>
          <span className="cw-chat-visually-hidden">{t(STATE_KEYS[segment.state])} </span>
          {progress.total > 0 && t("assistant.reply.progressShort", { done: progress.done, total: progress.total })}
          {progress.failed > 0 && ` · ${t("assistant.reply.failedCount", { count: progress.failed })}`}
        </small>
        <CanvasIcon name="chevronRight" size={12} />
      </summary>
      {open && <div className="cw-chat-segment-calls">
        {hidden > 0 && <button
          type="button"
          className="cw-chat-show-earlier"
          onClick={() => disclosure.setHidden(key, Math.max(0, hidden - PAGE))}
        >{t("assistant.reply.showEarlier", { count: Math.min(PAGE, hidden) })}</button>}
        {segment.tools.slice(hidden).map(renderTool)}
      </div>}
    </details>
  );
}

export function ExecutionHistory({ message, segments, disclosure, renderTool, t }: {
  message: ChatMessage;
  segments: ActivitySegment[];
  disclosure: Disclosure;
  renderTool: (tool: ChatTool) => ReactNode;
  t: Translate;
}) {
  const streaming = message.status === "streaming";
  const tools = message.tools ?? [];
  const counts = toolCounts(tools);
  const open = disclosure.isOpen("history");
  const hidden = disclosure.hidden("history") ?? 0;
  const running = [...segments].reverse().find((segment) => segment.state === "running");
  const row = (segment: ActivitySegment) => (
    <SegmentRow key={segment.id} segment={segment} disclosure={disclosure} renderTool={renderTool} t={t} />
  );
  return (
    <>
      <details
        className={`cw-chat-activity cw-chat-execution-history${streaming ? " is-running" : ""}`}
        open={open}
        onToggle={(event) => {
          const next = event.currentTarget.open;
          if (next !== open) toggleWithPage(disclosure, "history", next, segments.length);
        }}
      >
        <summary>
          <CanvasIcon name="sparkle" size={15} />
          <span>{t("assistant.reply.tools", { count: tools.length })}</span>
          {streaming && <HistoryTimer startedAt={message.startedAt} t={t} />}
          <small>
            <span className="cw-chat-long">
              {t("assistant.reply.progress", { done: counts.complete, total: tools.length })}
              {counts.unsettled > 0 && ` · ${t("assistant.reply.unsettledCount", { count: counts.unsettled })}`}
              {counts.jobsRunning > 0 && ` · ${t("assistant.reply.jobsRunningCount", { count: counts.jobsRunning })}`}
              {counts.failed > 0 && ` · ${t("assistant.reply.failedCount", { count: counts.failed })}`}
            </span>
            <span className="cw-chat-short">
              {t("assistant.reply.progressShort", { done: counts.complete, total: tools.length })}
              {counts.failed > 0 && ` · ${t("assistant.reply.failedCount", { count: counts.failed })}`}
            </span>
          </small>
          <CanvasIcon name="chevronRight" size={14} />
        </summary>
        {open && <div className="cw-chat-segments">
          {hidden > 0 && <button
            type="button"
            className="cw-chat-show-earlier"
            onClick={() => disclosure.setHidden("history", Math.max(0, hidden - PAGE))}
          >{t("assistant.reply.showEarlierSteps", { count: Math.min(PAGE, hidden) })}</button>}
          {segments.slice(hidden).map(row)}
        </div>}
      </details>
      {streaming && !open && running && <div className="cw-chat-activity-peek">{row(running)}</div>}
    </>
  );
}
