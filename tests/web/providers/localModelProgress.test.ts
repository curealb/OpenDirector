import assert from "node:assert/strict";
import test from "node:test";
import {
  formatTransferBytes,
  localProgressMetrics,
} from "../../../apps/web/src/backend/localModelProgress.ts";
import type { LocalDeployment } from "../../../apps/web/src/backend/localModels.ts";

test("download metrics use bytes and expire a stale transfer rate", () => {
  const deployment = {
    progress: {
      completedBytes: 256,
      totalBytes: 1024,
      bytesPerSecond: 2048,
      sampledAt: 10000,
      phaseStartedAt: 0,
    },
  } as LocalDeployment;
  assert.deepEqual(localProgressMetrics(deployment, 11000), {
    total: 1024,
    completed: 256,
    speed: 2048,
    elapsed: "0:11",
    percent: 25,
  });
  assert.equal(localProgressMetrics(deployment, 17000).speed, 0);
  assert.equal(formatTransferBytes(2048), "2.00 KiB");
});

test("file counts never become byte progress and invalid totals stay indeterminate", () => {
  const deployment = {
    progress: { completed: 9, total: 10, unit: "it" },
  } as LocalDeployment;
  assert.equal(localProgressMetrics(deployment).percent, null);
  deployment.progress = {
    completedBytes: 50,
    totalBytes: 0,
    bytesPerSecond: NaN,
  };
  assert.equal(localProgressMetrics(deployment).percent, null);
  assert.equal(localProgressMetrics(deployment).speed, null);
  deployment.progress = { completedBytes: 110, totalBytes: 100 };
  assert.equal(localProgressMetrics(deployment).percent, 100);
});
