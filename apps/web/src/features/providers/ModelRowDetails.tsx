import { useEffect, useState, type ReactNode } from "react";
import {
  availabilityDelay,
  availabilityReason,
} from "../../backend/availability.ts";
import type { ModelConfigInput } from "../../backend/models.ts";
import { useT } from "../../i18n/I18nProvider";
import { presentedAvailability } from "./availabilityPresentation";
import { elapsed, rowMark, rowOutcome } from "./rowOutcome";
import { useDraftAvailability } from "./useDraftAvailability";
import { CanvasIcon } from "../canvas/CanvasIcon";
import { ModelAvailabilityCard } from "./ModelAvailabilityCard";

export function ModelRowDetails({
  modelId,
  connection,
  configId,
  children,
}: {
  modelId: string;
  connection: ModelConfigInput;
  configId?: string;
  children: ReactNode;
}) {
  const t = useT();
  const draft = useDraftAvailability({ connection, configId, modelId });
  const [open, setOpen] = useState(false);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    const delay = draft.value ? availabilityDelay(draft.value) : null;
    if (delay === null) return;
    const timer = setTimeout(
      () => setTick((previous) => previous + 1),
      Math.max(1, delay + 1),
    );
    return () => clearTimeout(timer);
  }, [draft.value, tick]);
  const presented = presentedAvailability(draft.value);
  const current = presented.value;
  const notice = presented.notice;
  const outcome = current ? rowOutcome(current, notice, t) : null;
  const duration =
    draft.durationMs === undefined ? "" : elapsed(draft.durationMs);
  const rowLabel = outcome
    ? outcome.kind === "expired"
      ? outcome.text
      : outcome.kind === "unknown"
        ? [outcome.text, duration].filter(Boolean).join(" · ")
        : `${rowMark[outcome.kind]}${duration}`
    : undefined;
  const rowTitle = outcome
    ? `${outcome.kind === "expired" && notice ? availabilityReason(notice) : outcome.text}${duration && ` · ${duration}`}`
    : undefined;
  const failureLabel = draft.error
    ? `${t("availability.reason.query_failed")}${duration && ` · ${duration}`}`
    : undefined;
  const actionLabel = t("availability.rowTest");
  const visibleLabel = draft.checking
    ? t("availability.checking")
    : failureLabel ?? rowLabel ?? actionLabel;
  const stateLabel =
    failureLabel ??
    (outcome ? `${outcome.text}${duration && ` · ${duration}`}` : undefined);
  const accessibleLabel = draft.checking
    ? t("availability.checking")
    : stateLabel
      ? `${stateLabel} — ${actionLabel} · ${modelId}`
      : `${actionLabel} · ${modelId}`;
  const showTest = connection.kind !== "agent";
  return (
    <>
      {showTest && (
        <button
          type="button"
          className="cw-settings-button cw-settings-button-quiet cw-model-row-test"
          disabled={draft.checking}
          aria-busy={draft.checking || undefined}
          aria-label={accessibleLabel}
          title={
            draft.checking
              ? t("availability.checking")
              : failureLabel ?? rowTitle ?? actionLabel
          }
          data-outcome={failureLabel ? "failed" : outcome?.kind}
          onClick={draft.check}
        >
          {visibleLabel}
        </button>
      )}
      <button
        type="button"
        className="cw-settings-button cw-settings-button-quiet cw-model-row-toggle"
        aria-expanded={open}
        aria-label={t(
          open
            ? "generation.picker.hideDetails"
            : "generation.picker.showDetails",
          { id: modelId },
        )}
        onClick={() => setOpen(!open)}
      >
        <CanvasIcon name={open ? "chevronDown" : "chevronRight"} size={14} />
      </button>
      {open && (
        <div className="cw-model-option-details">
          {showTest && (
            <ModelAvailabilityCard
              compact
              value={draft.value}
              checking={draft.checking}
              error={draft.error}
              actions={false}
            />
          )}
          {children}
        </div>
      )}
    </>
  );
}
