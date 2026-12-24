import { useT } from "../../i18n/I18nProvider";
import {
  auditFlagText,
  auditModeText,
  auditReasonText,
  auditSnapshotText,
  auditStatusText,
  type AttachmentAudit,
  type MemoryAudit,
  type TurnAudit,
} from "./traceAudit.ts";

function MemoryAuditBody({ memory }: { memory: MemoryAudit }) {
  const t = useT();
  return (
    <div className="cw-trace-audit-section">
      <h3>{t("trace.audit.memory.title")}</h3>
      <p>
        <span>{t("trace.audit.memory.mode", { mode: auditModeText(memory.mode, t) })}</span>
        {memory.envelopeVersion && (
          <>
            {` · `}
            <span>{t("trace.audit.memory.envelope", {
              version: memory.envelopeVersion,
              bytes: memory.envelopeBytes,
              dropped: memory.envelopeDropped,
            })}</span>
          </>
        )}
        {memory.model && (
          <>
            {` · `}
            <span>{t("trace.audit.memory.model", { model: memory.model })}</span>
          </>
        )}
        {memory.runtime && (
          <>
            {` · `}
            <span>{t("trace.audit.memory.runtime", { runtime: memory.runtime })}</span>
          </>
        )}
      </p>
      {memory.capability && (
        <p>{t("trace.audit.memory.capability", {
          reason: auditReasonText(memory.capability.reason, t),
          model: auditFlagText(memory.capability.modelSupportsImage, t),
          runtime: auditFlagText(memory.capability.runtimeSupportsImage, t),
          policy: auditFlagText(memory.capability.policyEnabled, t),
        })}</p>
      )}
      {memory.snapshotSource && (
        <p>{t("trace.audit.memory.snapshot", {
          source: auditSnapshotText(memory.snapshotSource, t),
        })}</p>
      )}
      {memory.snapshotFallback && (
        <p>{t("trace.audit.memory.fallback", {
          reason: auditReasonText(memory.snapshotFallback, t),
        })}</p>
      )}
      <p>{t("trace.audit.memory.observations", {
        accepted: memory.accepted,
        rejected: memory.rejected,
        active: memory.activeObservations,
        cards: memory.cardCount,
      })}</p>
      {memory.observations.length > 0 && (
        <ul className="cw-trace-audit-list">
          {memory.observations.map((observation, index) => (
            <li key={`${observation.assetId ?? "observation"}:${index}`}>
              {observation.assetId && <code>{observation.assetId}</code>}
              {observation.assetId && ` · `}
              {auditStatusText(observation.status, t)}
              {` · `}
              {auditReasonText(observation.reason, t)}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function AttachmentAuditBody({ attachment }: { attachment: AttachmentAudit }) {
  const t = useT();
  return (
    <div className="cw-trace-audit-section">
      <h3>{t("trace.audit.attachment.title")}</h3>
      <p>
        <span>{t("trace.audit.attachment.reason", {
          reason: auditReasonText(attachment.reason, t),
        })}</span>
        {` · `}
        <span>{t("trace.audit.attachment.summary", {
          selected: attachment.selectedCount,
          bytes: attachment.totalBytes,
          candidates: attachment.candidateCount,
        })}</span>
      </p>
      {attachment.candidates.length > 0 && (
        <ul className="cw-trace-audit-list">
          {attachment.candidates.map((candidate, index) => (
            <li key={`${candidate.assetId ?? "candidate"}:${index}`}>
              <code>{candidate.assetId ?? t("trace.audit.unknownAsset")}</code>
              {` · ${auditStatusText(candidate.status, t)}`}
              {candidate.reason && ` · ${auditReasonText(candidate.reason, t)}`}
              {candidate.mimeType && ` · ${candidate.mimeType}`}
              {candidate.bytes !== null && ` · ${candidate.bytes} B`}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export default function TraceAudit({ audit }: { audit: TurnAudit }) {
  const t = useT();
  if (!audit.memory && !audit.attachment) return null;
  return (
    <section className="cw-trace-audit" aria-label={t("trace.audit.title")}>
      <h2>{t("trace.audit.title")}</h2>
      {audit.memory && <MemoryAuditBody memory={audit.memory} />}
      {audit.attachment && <AttachmentAuditBody attachment={audit.attachment} />}
      {(audit.memory?.truncated || audit.attachment?.truncated) && (
        <p role="status">{t("trace.audit.truncated")}</p>
      )}
    </section>
  );
}
