import { useState } from "react";
import { useI18n } from "../../i18n/I18nProvider.tsx";
import type { GenerationJob } from "./generationHistory.ts";

export function higgsfieldEstimate(seconds: number, draft: boolean) {
  return "$" + (Math.round(seconds * (draft ? 49 : 197) / 10) / 100).toFixed(2);
}

export function KlingDraft({ job, disabled, onFinalize, onHistory }: {
  job: GenerationJob;
  disabled: boolean;
  onFinalize: () => Promise<void>;
  onHistory?: () => void;
}) {
  const { t, locale } = useI18n();
  const [sending, setSending] = useState(false);
  const state = job.serviceTask?.draftState;
  if (!state) return null;
  const deadline = job.serviceTask?.draftExpiresAt;
  const seconds = job.videoDuration?.requestedSeconds;
  const expired = deadline !== undefined && deadline <= Date.now();
  const ready = (state === "available" || state === "unknown") && !expired;
  const note = state === "completed" ? t("generation.klingDraft.completed")
    : state === "pending" || sending ? t("generation.klingDraft.pending")
    : state === "recover" ? t("generation.klingDraft.recover")
    : state === "expired" ? t("generation.klingDraft.expired")
    : expired ? t("generation.history.draftExpired")
    : state === "unknown" ? t("generation.klingDraft.unknown")
    : deadline !== undefined ? t("generation.history.draftDeadline", { date: new Date(deadline).toLocaleString(locale) })
    : t("generation.klingDraft.original");
  return (
    <div className="cw-kling-draft">
      <small>{note}</small>
      {ready && (
        <>
          <small>{job.serviceTask?.protocol === "higgsfield_open" && seconds
            ? t("generation.klingDraft.extra", { price: higgsfieldEstimate(seconds, false) })
            : t("generation.klingDraft.charge")}</small>
          <button type="button" disabled={disabled || sending} onClick={async () => {
            setSending(true);
            try { await onFinalize(); } finally { setSending(false); }
          }}>{t("generation.history.finalizeDraft")}</button>
        </>
      )}
      {onHistory && state !== "available" && (
        <button type="button" onClick={onHistory}>{t("generation.klingDraft.history")}</button>
      )}
    </div>
  );
}
