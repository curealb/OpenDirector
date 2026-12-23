import { CanvasIcon } from "./CanvasIcon";
import type { PipelineControlAction, PipelineExecution, PipelineStepStatus } from "./workspace/useWorkspaceGeneration";
import { useI18n } from "../../i18n/I18nProvider";
import type { MessageKey } from "../../i18n/messages";
import "./pipeline-drawer.css";

const STEP_STATUS_LABELS: Record<PipelineStepStatus, MessageKey> = {
  pending: "canvas.pipeline.step.pending",
  cached: "canvas.pipeline.step.cached",
  ready: "canvas.pipeline.step.ready",
  running: "canvas.pipeline.step.running",
  awaiting_input: "canvas.pipeline.step.awaitingInput",
  succeeded: "canvas.pipeline.step.succeeded",
  failed: "canvas.pipeline.step.failed",
  skipped: "canvas.pipeline.step.skipped",
  cancelled: "canvas.pipeline.step.cancelled",
};

const EXECUTION_STATUS_LABELS: Record<PipelineExecution["status"], MessageKey> = {
  queued: "canvas.pipeline.status.queued",
  running: "canvas.pipeline.status.running",
  pausing: "canvas.pipeline.status.pausing",
  paused: "canvas.pipeline.status.paused",
  awaiting_input: "canvas.pipeline.status.awaitingInput",
  succeeded: "canvas.pipeline.status.succeeded",
  failed: "canvas.pipeline.status.failed",
  cancelled: "canvas.pipeline.status.cancelled",
};

export function PipelineDrawer({
  execution,
  titleForItem,
  busy = false,
  onControl,
  onForceRerun,
  onFocusNode,
  onClose,
}: {
  execution: PipelineExecution;
  titleForItem: (itemId: string) => string;
  busy?: boolean;
  onControl: (action: PipelineControlAction) => void;
  onForceRerun?: () => void;
  onFocusNode: (itemId: string) => void;
  onClose: () => void;
}) {
  const { locale, t } = useI18n();
  const isActive = execution.status === "queued" || execution.status === "running" || execution.status === "pausing";
  const isPaused = execution.status === "paused";
  const canRetry = execution.status === "failed" || execution.status === "cancelled" || isPaused;

  const counts = {
    succeeded: execution.steps.filter((s) => s.status === "succeeded").length,
    cached: execution.steps.filter((s) => s.status === "cached").length,
    failed: execution.steps.filter((s) => s.status === "failed").length,
    skipped: execution.steps.filter((s) => s.status === "skipped").length,
  };

  return (
    <aside className="cw-pipeline-drawer" aria-label={t("canvas.pipeline.drawerTitle")}>
      <div className="cw-pipeline-drawer-header">
        <div className="cw-pipeline-drawer-title-row">
          <span className="cw-pipeline-drawer-title">{t("canvas.pipeline.drawerTitle")}</span>
          <span className={`cw-pipeline-pill cw-pipeline-pill-${execution.status}`}>
            {t(EXECUTION_STATUS_LABELS[execution.status])}
          </span>
        </div>
        <button
          type="button"
          className="cw-pipeline-close"
          onClick={onClose}
          aria-label={t("common.close")}
        >
          <CanvasIcon name="close" size={14} />
        </button>
      </div>

      <div className="cw-pipeline-summary">
        <span>{t("canvas.pipeline.summary", {
          total: execution.steps.length,
          succeeded: counts.succeeded,
          cached: counts.cached,
          failed: counts.failed,
        })}</span>
      </div>

      <div className="cw-pipeline-actions">
        {isActive && execution.status !== "pausing" && (
          <button type="button" className="cw-pipeline-btn" disabled={busy} onClick={() => onControl("pause")}>
            {t("canvas.pipeline.action.pause")}
          </button>
        )}
        {isPaused && (
          <button type="button" className="cw-pipeline-btn cw-pipeline-btn-primary" disabled={busy} onClick={() => onControl("resume")}>
            {t("canvas.pipeline.action.resume")}
          </button>
        )}
        {(isActive || isPaused) && (
          <button type="button" className="cw-pipeline-btn cw-pipeline-btn-danger" disabled={busy} onClick={() => onControl("cancel")}>
            {t("canvas.pipeline.action.cancel")}
          </button>
        )}
        {canRetry && !isPaused && (
          <button type="button" className="cw-pipeline-btn cw-pipeline-btn-primary" disabled={busy} onClick={() => onControl("retry")}>
            {t("canvas.pipeline.action.retryFailed")}
          </button>
        )}
        {!isActive && onForceRerun && (
          <button type="button" className="cw-pipeline-btn" disabled={busy} onClick={onForceRerun}>
            {t("canvas.pipeline.action.forceAll")}
          </button>
        )}
      </div>

      <ol className="cw-pipeline-steps">
        {execution.steps.map((step, index) => (
          <li key={step.itemId} className="cw-pipeline-step">
            <button
              type="button"
              className="cw-pipeline-step-row"
              onClick={() => onFocusNode(step.itemId)}
            >
              <span className="cw-pipeline-step-index">{index + 1}</span>
              <span className="cw-pipeline-step-name">{titleForItem(step.itemId)}</span>
              <span className={`cw-pipeline-pill cw-pipeline-pill-${step.status}`}>
                {t(STEP_STATUS_LABELS[step.status])}
              </span>
            </button>
            {step.issue?.message && (
              <div className="cw-pipeline-step-error">
                {step.issue.localizedMessages?.[locale] ?? step.issue.message}
              </div>
            )}
          </li>
        ))}
      </ol>
    </aside>
  );
}
