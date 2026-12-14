import assert from "node:assert/strict";
import test from "node:test";
import { acceptanceRecord } from "../../browser/support/nextlabsAcceptance.ts";

const record = {
  locale: "en-US", scenario: "local",
  projectId: "00000000-0000-4000-8000-000000000001",
  jobId: "f8118502-6fd1-54f1-99f3-f5156d8c79cc",
  assetId: "ffffffff-ffff-4fff-bfff-ffffffffffff",
  path: "/miga/v2/generations",
};

test("acceptance report preserves exact identifiers and only its declared fields", () => {
  assert.deepEqual(acceptanceRecord({ ...record, raw: "untrusted response" }), record);
  assert.deepEqual(JSON.parse(JSON.stringify(acceptanceRecord(record))), record);
  for (const locale of ["en-US", "zh-CN"]) {
    for (const scenario of ["text", "remote", "local"]) {
      assert.deepEqual(acceptanceRecord({ ...record, locale, scenario }), { ...record, locale, scenario });
    }
  }
});

for (const key of ["projectId", "jobId", "assetId"]) {
  test(`acceptance report rejects malformed ${key} instead of persisting it`, () => {
    for (const value of [null, 123, {}, { toString: () => record.jobId }, "", "../../payload.js",
      "<script>alert(1)</script>", record.jobId + "\n", record.jobId + "x", record.jobId.toUpperCase(),
      "00000000-0000-0000-0000-000000000000", "x".repeat(100000)]) {
      assert.throws(() => acceptanceRecord({ ...record, [key]: value }));
    }
  });
}

test("acceptance report rejects unexpected locale, scenario and provider path", () => {
  for (const [key, value] of [["locale", "fr"], ["scenario", "arbitrary"], ["path", "/miga/v2/generations\n"],
    ["path", "../../payload.js"], ["path", "https://evil.example/script"]]) {
    assert.throws(() => acceptanceRecord({ ...record, [key]: value }));
  }
});
