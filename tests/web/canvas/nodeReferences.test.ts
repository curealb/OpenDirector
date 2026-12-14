import assert from "node:assert/strict";
import test from "node:test";
import {
  loadNodeReferences,
  NODE_REFERENCE_BATCH,
} from "../../../apps/web/src/backend/referenceCatalog.ts";

test("a large canvas selection reads its node references in server-sized batches", async () => {
  const original = globalThis.fetch;
  const reads: string[][] = [];
  globalThis.fetch = async (url) => {
    const ids = new URL(String(url), "http://local").searchParams.getAll("nodeId");
    reads.push(ids);
    return Response.json(ids.map((nodeId) => ({ id: `asset-${nodeId}`, nodeId, available: true })));
  };
  try {
    const ids = Array.from({ length: NODE_REFERENCE_BATCH * 2 + 1 }, (_, index) => `node-${index}`);
    const rows = await loadNodeReferences("project", ids);
    // The server accepts at most 64 nodeId values per read.
    assert.deepEqual(reads.map((batch) => batch.length), [64, 64, 1]);
    assert.deepEqual(rows.map((row) => row.nodeId), ids);
    reads.length = 0;
    await loadNodeReferences("project", ids.slice(0, 1));
    assert.deepEqual(reads, [["node-0"]]);
  } finally {
    globalThis.fetch = original;
  }
});
