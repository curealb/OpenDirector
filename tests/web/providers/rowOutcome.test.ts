import assert from "node:assert/strict";
import test from "node:test";
import type { ModelAvailability } from "../../../apps/web/src/contracts/generated.ts";
import type { Translate } from "../../../apps/web/src/i18n/I18nProvider";
import {
  rowMark,
  rowOutcome,
} from "../../../apps/web/src/features/providers/rowOutcome.ts";

const t = ((key: string) => key) as unknown as Translate;
const value = (operations: { status: string; reasonCode: string }[]) =>
  ({ operations }) as unknown as ModelAvailability;

test("input reasons stay unknown instead of claiming the model is unsupported", () => {
  for (const notice of [
    "input_unsupported",
    "input_count_unsupported",
    "required_inputs_missing",
  ]) {
    const outcome = rowOutcome(value([]), notice, t);
    assert.equal(outcome.kind, "unknown", notice);
    assert.equal(rowMark[outcome.kind], "");
  }
  assert.equal(
    rowOutcome(value([]), "required_inputs_missing", t).text,
    "availability.rowOutcome.inputsMissing",
  );
});

test("query failures stay unknown and expiry keeps its own mark", () => {
  const failed = rowOutcome(value([]), "protocol_unavailable", t);
  assert.equal(failed.kind, "unknown");
  assert.equal(failed.text, "availability.rowOutcome.protocolUnavailable");
  const expired = rowOutcome(value([]), "observation_expired", t);
  assert.equal(expired.kind, "expired");
  assert.equal(rowMark.expired, "");
});

test("operation states decide the row when no notice applies", () => {
  const passed = value([{ status: "available", reasonCode: "supported" }]);
  assert.equal(rowOutcome(passed, null, t).kind, "passed");
  assert.equal(rowMark.passed, "✓");

  const unsupported = value([
    { status: "unavailable", reasonCode: "route_disabled" },
  ]);
  assert.equal(rowOutcome(unsupported, null, t).kind, "unsupported");

  const unknown = value([
    { status: "unknown", reasonCode: "model_not_declared" },
  ]);
  assert.equal(rowOutcome(unknown, null, t).kind, "unknown");
  assert.equal(rowMark.unknown, "");

  const mixed = value([
    { status: "available", reasonCode: "supported" },
    { status: "unavailable", reasonCode: "output_unsupported" },
  ]);
  assert.equal(rowOutcome(mixed, null, t).kind, "unsupported");
});
