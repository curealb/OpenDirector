import type { Translate } from "../../i18n/I18nProvider.tsx";
import type { MessageKey } from "../../i18n/types.ts";

export type AuditObservation = {
  status: string;
  reason: string;
  assetId: string | null;
};

export type AuditCandidate = {
  assetId: string | null;
  status: string;
  reason: string | null;
  mimeType: string | null;
  bytes: number | null;
};

export type AuditCapability = {
  reason: string | null;
  modelSupportsImage: boolean | null;
  runtimeSupportsImage: boolean | null;
  policyEnabled: boolean | null;
};

export type MemoryAudit = {
  mode: string;
  envelopeVersion: string | null;
  envelopeBytes: number;
  envelopeDropped: number;
  envelopeInjected: boolean;
  envelopeSections: string[];
  capability: AuditCapability | null;
  model: string | null;
  runtime: string | null;
  snapshotSource: string | null;
  snapshotFallback: string | null;
  cardCount: number;
  activeObservations: number;
  accepted: number;
  rejected: number;
  observations: AuditObservation[];
  truncated: boolean;
};

export type AttachmentAudit = {
  enabled: boolean;
  reason: string | null;
  selectedCount: number;
  totalBytes: number;
  candidateCount: number;
  candidates: AuditCandidate[];
  truncated: boolean;
};

export type TurnAudit = {
  memory: MemoryAudit | null;
  attachment: AttachmentAudit | null;
};

export const EMPTY_TURN_AUDIT: TurnAudit = { memory: null, attachment: null };

const REASON_KEYS: Record<string, MessageKey> = {
  image_input_ready: "trace.audit.reason.image_input_ready",
  image_input_policy_off: "trace.audit.reason.image_input_policy_off",
  image_input_model_unsupported: "trace.audit.reason.image_input_model_unsupported",
  image_input_transport_unsupported: "trace.audit.reason.image_input_transport_unsupported",
  image_input_runtime_unknown: "trace.audit.reason.image_input_runtime_unknown",
  image_attachment_not_image: "trace.audit.reason.image_attachment_not_image",
  image_attachment_non_raster: "trace.audit.reason.image_attachment_non_raster",
  image_attachment_missing_asset: "trace.audit.reason.image_attachment_missing_asset",
  image_attachment_stale_reference: "trace.audit.reason.image_attachment_stale_reference",
  image_attachment_limit: "trace.audit.reason.image_attachment_limit",
  image_attachment_decode_failed: "trace.audit.reason.image_attachment_decode_failed",
  image_attachment_encode_failed: "trace.audit.reason.image_attachment_encode_failed",
  image_attachment_budget: "trace.audit.reason.image_attachment_budget",
  image_attachment_source_too_large: "trace.audit.reason.image_attachment_source_too_large",
  image_attachment_verify_failed: "trace.audit.reason.image_attachment_verify_failed",
  snapshot_fallback: "trace.audit.reason.snapshot_fallback",
  observation_accepted: "trace.audit.reason.observation_accepted",
  observation_disabled: "trace.audit.reason.observation_disabled",
  observation_rejected: "trace.audit.reason.observation_rejected",
  observation_asset_mismatch: "trace.audit.reason.observation_asset_mismatch",
  observation_context_missing: "trace.audit.reason.observation_context_missing",
  observation_context_invalid: "trace.audit.reason.observation_context_invalid",
  observation_config_unavailable: "trace.audit.reason.observation_config_unavailable",
  storage_busy: "trace.audit.reason.storage_busy",
  storage_unavailable: "trace.audit.reason.storage_unavailable",
};

const MODE_KEYS: Record<string, MessageKey> = {
  off: "trace.audit.mode.off",
  shadow: "trace.audit.mode.shadow",
  auto: "trace.audit.mode.auto",
};

const STATUS_KEYS: Record<string, MessageKey> = {
  selected: "trace.audit.status.selected",
  omitted: "trace.audit.status.omitted",
  accepted: "trace.audit.status.accepted",
  rejected: "trace.audit.status.rejected",
};

const SNAPSHOT_KEYS: Record<string, MessageKey> = {
  "context-index": "trace.audit.snapshot.contextIndex",
  "full-render": "trace.audit.snapshot.fullRender",
  none: "trace.audit.snapshot.none",
};

export function auditReasonText(reason: string | null | undefined, t: Translate): string {
  return t(reason && Object.hasOwn(REASON_KEYS, reason) ? REASON_KEYS[reason] : "trace.audit.reason.unknown");
}

export function auditModeText(mode: string, t: Translate): string {
  return t(Object.hasOwn(MODE_KEYS, mode) ? MODE_KEYS[mode] : "trace.audit.mode.unknown");
}

export function auditStatusText(status: string, t: Translate): string {
  return t(Object.hasOwn(STATUS_KEYS, status) ? STATUS_KEYS[status] : "trace.audit.status.unknown");
}

export function auditSnapshotText(source: string, t: Translate): string {
  return t(Object.hasOwn(SNAPSHOT_KEYS, source) ? SNAPSHOT_KEYS[source] : "trace.audit.snapshot.unknown");
}

export function auditFlagText(value: boolean | null, t: Translate): string {
  return value === null ? t("trace.audit.unknown") : t(value ? "trace.audit.yes" : "trace.audit.no");
}

function record(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null;
}

function text(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 ? value : null;
}

function count(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 ? Math.floor(value) : 0;
}

function flag(value: unknown): boolean | null {
  return typeof value === "boolean" ? value : null;
}

function strings(value: unknown): string[] {
  return Array.isArray(value)
    ? value.filter((item): item is string => typeof item === "string").slice(0, 32)
    : [];
}

function parseObservation(value: unknown): AuditObservation | null {
  const item = record(value);
  if (!item) return null;
  const status = text(item.status);
  const reason = text(item.reason);
  if (!status && !reason) return null;
  const assetRef = record(item.assetRef);
  return {
    status: status ?? "unknown",
    reason: reason ?? "",
    assetId: text(item.assetId) ?? text(assetRef?.assetId),
  };
}

function parseCandidate(value: unknown): AuditCandidate | null {
  const item = record(value);
  if (!item) return null;
  const assetRef = record(item.assetRef);
  const status = text(item.status);
  if (!status) return null;
  return {
    assetId: text(item.assetId) ?? text(assetRef?.assetId),
    status,
    reason: text(item.reason),
    mimeType: text(item.mimeType),
    bytes: typeof item.bytes === "number" ? count(item.bytes) : null,
  };
}

function parseCapability(value: unknown): AuditCapability | null {
  const item = record(value);
  if (!item) return null;
  return {
    reason: text(item.reason),
    modelSupportsImage: flag(item.modelSupportsImage),
    runtimeSupportsImage: flag(item.runtimeSupportsImage),
    policyEnabled: flag(item.policyEnabled),
  };
}

function parseMemory(value: unknown): MemoryAudit | null {
  const item = record(value);
  if (!item) return null;
  const envelope = record(item.envelope);
  const fallback = record(item.fallback);
  const counts = record(item.observationCounts);
  const observations = Array.isArray(item.observations)
    ? item.observations.map(parseObservation).filter((entry): entry is AuditObservation => entry !== null)
    : [];
  const cards = Array.isArray(item.cards) ? item.cards : [];
  return {
    mode: text(item.mode) ?? "unknown",
    envelopeVersion: text(envelope?.version),
    envelopeBytes: count(envelope?.bytes),
    envelopeDropped: count(envelope?.dropped),
    envelopeInjected: envelope?.injected === true,
    envelopeSections: strings(envelope?.sections),
    capability: parseCapability(item.capability),
    model: text(item.model),
    runtime: text(item.runtime),
    snapshotSource: text(item.snapshotSource),
    snapshotFallback: text(fallback?.memory),
    cardCount: count(item.cardCount ?? cards.length),
    activeObservations: count(item.activeObservations),
    accepted: count(counts?.accepted),
    rejected: count(counts?.rejected),
    observations,
    truncated: item.truncated === true || item.observationsTruncated === true,
  };
}

function parseAttachment(value: unknown): AttachmentAudit | null {
  const item = record(value);
  if (!item) return null;
  const candidates = Array.isArray(item.candidates)
    ? item.candidates.map(parseCandidate).filter((entry): entry is AuditCandidate => entry !== null)
    : [];
  const omitted = Array.isArray(item.omitted)
    ? item.omitted.map(parseCandidate).filter((entry): entry is AuditCandidate => entry !== null)
    : [];
  return {
    enabled: item.enabled === true,
    reason: text(item.reason),
    selectedCount: count(item.selectedCount),
    totalBytes: count(item.totalBytes),
    candidateCount: count(item.candidateCount ?? candidates.length),
    candidates: candidates.length > 0 ? candidates : omitted,
    truncated: item.truncated === true,
  };
}

export function parseTurnAudit(value: unknown): TurnAudit {
  const root = record(value);
  if (!root) return EMPTY_TURN_AUDIT;
  return {
    memory: parseMemory(root.memory),
    attachment: parseAttachment(root.attachment),
  };
}

export function hasTurnAudit(audit: TurnAudit): boolean {
  return audit.memory !== null || audit.attachment !== null;
}

export async function readTurnAudit(response: Pick<Response, "ok" | "json">): Promise<TurnAudit> {
  if (!response.ok) return EMPTY_TURN_AUDIT;
  try {
    return parseTurnAudit(await response.json());
  } catch {
    return EMPTY_TURN_AUDIT;
  }
}
