import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { test } from "node:test";

const suite = "scripts/run-browser-suite.mjs";
const list = (...args: string[]) => {
  const result = spawnSync(process.execPath, [suite, "--list", ...args], { encoding: "utf8" });
  assert.equal(result.status, 0, result.stderr);
  return JSON.parse(result.stdout) as Array<{ script: string; args?: string[] }>;
};

test("release browser shards partition the local suite without omissions or duplicates", () => {
  const a = list("--shard", "isolated-a");
  const b = list("--shard", "isolated-b");
  assert.ok(a.length > 0 && b.length > 0);
  assert.deepEqual([...a, ...b], list());
  assert.equal(new Set([...a, ...b].map(({ script, args }) => JSON.stringify([script, args]))).size, a.length + b.length);
});

test("an invalid release browser shard fails before launching tests", () => {
  const result = spawnSync(process.execPath, [suite, "--shard", "isolated-typo"], { encoding: "utf8" });
  assert.equal(result.status, 1);
  assert.match(result.stderr, /Unknown or empty browser shard/);
  assert.equal(result.stdout, "");
});
