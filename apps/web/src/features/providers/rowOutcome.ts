import {
  availabilityReason,
  type ModelAvailability,
} from "../../backend/availability.ts";
import type { Translate } from "../../i18n/I18nProvider";
import type { MessageKey } from "../../i18n/types";

export type RowOutcome = "passed" | "unsupported" | "unknown" | "expired";

const UNSUPPORTED_REASONS = new Set([
  "operation_unsupported",
  "profile_unsupported",
  "output_unsupported",
  "route_disabled",
  "operation_disabled",
]);

const ROW_NOTICE_KEYS = {
  query_timeout: "availability.rowOutcome.queryTimeout",
  query_busy: "availability.rowOutcome.queryBusy",
  query_failed: "availability.rowOutcome.queryFailed",
  connection_failed: "availability.rowOutcome.connectionFailed",
  authentication_failed: "availability.rowOutcome.authenticationFailed",
  protocol_unavailable: "availability.rowOutcome.protocolUnavailable",
  invalid_response: "availability.rowOutcome.invalidResponse",
  observation_time_invalid: "availability.rowOutcome.invalidTime",
  unsupported_version: "availability.rowOutcome.unsupportedVersion",
  model_not_declared: "availability.rowOutcome.modelNotDeclared",
  route_not_declared: "availability.rowOutcome.routeNotDeclared",
  input_contract_unknown: "availability.rowOutcome.inputNotConfirmed",
  declaration_incomplete: "availability.rowOutcome.declarationIncomplete",
  required_inputs_missing: "availability.rowOutcome.inputsMissing",
  adapter_not_mapped: "availability.rowOutcome.savedConfiguration",
  execution_paused: "availability.rowOutcome.paused",
  not_checked: "availability.rowOutcome.notChecked",
} satisfies Record<string, MessageKey>;

export function rowOutcome(
  value: ModelAvailability,
  notice: string | null,
  t: Translate,
): { kind: RowOutcome; text: string } {
  if (notice === "observation_expired" || notice === "stale_declaration")
    return { kind: "expired", text: t("availability.rowExpired") };
  if (notice)
    return {
      kind: UNSUPPORTED_REASONS.has(notice) ? "unsupported" : "unknown",
      text:
        ROW_NOTICE_KEYS[notice as keyof typeof ROW_NOTICE_KEYS] !== undefined
          ? t(ROW_NOTICE_KEYS[notice as keyof typeof ROW_NOTICE_KEYS])
          : availabilityReason(notice),
    };
  const states = new Set(value.operations.map((item) => item.status));
  if (states.size === 1 && states.has("available"))
    return { kind: "passed", text: t("availability.rowOutcome.passed") };
  if (states.has("unavailable"))
    return {
      kind: "unsupported",
      text: t("availability.rowOutcome.unsupported"),
    };
  return { kind: "unknown", text: t("availability.rowOutcome.unknown") };
}

export const rowMark: Record<RowOutcome, string> = {
  passed: "✓",
  unsupported: "✕",
  unknown: "",
  expired: "",
};

export function elapsed(ms: number) {
  return ms < 1000 ? `${ms}ms` : `${(ms / 1000).toFixed(1)}s`;
}
