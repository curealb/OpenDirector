import assert from "node:assert/strict";
import test from "node:test";
import {
  availabilityReason,
  currentAvailabilityForCatalog,
  queryFailureReason,
} from "../../../apps/web/src/backend/availability.ts";
import {
  availabilitySummary,
  presentedAvailability,
} from "../../../apps/web/src/features/providers/availabilityPresentation.ts";
import { setActiveLocale } from "../../../apps/web/src/i18n/messages.ts";
import type { ModelAvailability } from "../../../apps/web/src/contracts/generated.ts";

const availability = (
  reasonCode: string,
  checkedAt: number,
  expiresAt: number,
): ModelAvailability =>
  ({
    configId: "one",
    modelId: "served",
    identity: "one",
    autoCheck: false,
    status: reasonCode === "supported" ? "available" : "unknown",
    reasonCode,
    checkedAt,
    expiresAt,
    revision: "test",
    operations: [
      {
        operation: "image_edit",
        profile: "text_to_image",
        path: "/v1/images/edits",
        method: "POST",
        output: "image",
        status: reasonCode === "supported" ? "available" : "unknown",
        reasonCode,
        checkedAt,
        expiresAt,
        inputDetails: [],
      },
    ],
  }) as ModelAvailability;

test("saved catalogs and selectors keep a failed query past the retry window", () => {
  setActiveLocale("en-US");
  const now = Date.now();
  const failed = availability("protocol_unavailable", now - 10_000, now - 8_000);
  assert.equal(queryFailureReason(failed), "protocol_unavailable");
  assert.equal(currentAvailabilityForCatalog(failed), failed);
  assert.equal(
    availabilitySummary(failed),
    availabilityReason("protocol_unavailable"),
  );
  const presented = presentedAvailability(failed);
  assert.equal(presented.value, failed);
  assert.equal(presented.notice, "protocol_unavailable");

  const aged = availability("supported", now - 60_000, now - 30_000);
  assert.equal(queryFailureReason(aged), null);
  assert.equal(
    currentAvailabilityForCatalog(aged).operations[0].reasonCode,
    "observation_expired",
  );
  const expired = presentedAvailability(aged);
  assert.equal(expired.notice, "observation_expired");
  assert.equal(expired.value?.operations[0].reasonCode, "observation_expired");
});
