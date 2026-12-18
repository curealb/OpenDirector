import assert from "node:assert/strict";

function uuid(value: unknown) {
  assert.ok(typeof value === "string");
  assert.equal(value.length, 36);
  assert.match(value, /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  return value.split("-").map((part) => Number.parseInt(part, 16).toString(16).padStart(part.length, "0")).join("-");
}

function choice(value: unknown, allowed: readonly string[]) {
  for (const item of allowed) if (value === item) return item;
  throw new Error("Unexpected acceptance report value");
}

export function acceptanceRecord(value: Record<string, unknown>) {
  return {
    locale: choice(value.locale, ["en-US", "zh-CN"]),
    scenario: choice(value.scenario, ["text", "remote", "local"]),
    projectId: uuid(value.projectId),
    jobId: uuid(value.jobId),
    assetId: uuid(value.assetId),
    path: choice(value.path, ["/miga/v2/generations"]),
  };
}
