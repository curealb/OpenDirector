import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const runner = fileURLToPath(new URL("../../../scripts/run-browser-suite.mjs", import.meta.url));
const run = (args: string[], cwd?: string) =>
  spawnSync(process.execPath, [runner, ...args], { cwd, encoding: "utf8", timeout: 10_000 });

function list(args: string[]) {
  const result = run([...args, "--list"]);
  assert.equal(result.status, 0, result.stderr);
  return (JSON.parse(result.stdout) as { script: string }[]).map(({ script }) => script);
}

test("browser shards cover the lane exactly once and preserve order within each shard", () => {
  for (const args of [[], ["--lane", "extended"]]) {
    const complete = list(args);
    assert.equal(new Set(complete).size, complete.length);
    const count = args.length ? 4 : 3;
    const shards = Array.from({ length: count }, (_, index) =>
      list([...args, "--shard", `${index + 1}/${count}`]),
    );
    assert.deepEqual(shards.flat().sort(), [...complete].sort());
    for (const shard of shards) {
      const members = new Set(shard);
      assert.deepEqual(shard, complete.filter((script) => members.has(script)));
    }
  }
  for (const shard of ["0/3", "4/3", "1/0", "nope"]) {
    assert.equal(run(["--shard", shard, "--list"]).status, 2, shard);
  }
});

test("browser shard reports a failed workflow and continues to the end", (t) => {
  const cwd = mkdtempSync(join(tmpdir(), "opendirector-browser-runner-"));
  t.after(() => rmSync(cwd, { recursive: true, force: true }));
  const shard = ["--shard", "1/16"];
  const scripts = list(shard);
  assert.ok(scripts.length > 1);
  for (const [index, script] of scripts.entries()) {
    const file = join(cwd, script);
    mkdirSync(dirname(file), { recursive: true });
    writeFileSync(file, index === 0 ? 'console.error("expected failure"); process.exitCode = 1;' : "");
  }
  const result = run([...shard, "--logs", "logs", "--report", "results.txt"], cwd);
  assert.equal(result.status, 1, result.stderr);
  assert.match(result.stderr, /expected failure/);
  const entries = readFileSync(join(cwd, "results.txt"), "utf8").trimEnd().split("\n");
  assert.equal(entries.length, scripts.length);
  assert.match(entries[0]!, /^fail /);
  assert.ok(entries.slice(1).every((entry) => entry.startsWith("pass ")));
});

test("browser manifest rejects repeating a registered workflow", (t) => {
  const cwd = mkdtempSync(join(tmpdir(), "opendirector-browser-manifest-"));
  t.after(() => rmSync(cwd, { recursive: true, force: true }));
  for (const file of [
    "tests/browser/example.mjs",
    "scripts/run-browser-suite.mjs",
    ".github/workflows/release-checks.yml",
  ]) {
    mkdirSync(dirname(join(cwd, file)), { recursive: true });
    writeFileSync(join(cwd, file), "");
  }
  const checker = fileURLToPath(new URL("../../../scripts/check-browser-manifest.mjs", import.meta.url));
  const workflow = { file: "example.mjs", lanes: ["extended"] };
  for (const copies of [1, 2, 3]) {
    const scripts = Array(copies).fill(workflow);
    writeFileSync(join(cwd, "tests/browser/manifest.json"), JSON.stringify({ scripts }));
    const result = spawnSync(process.execPath, [checker], { cwd, encoding: "utf8", timeout: 10_000 });
    assert.equal(result.status, copies === 1 ? 0 : 1, result.stderr);
    if (copies > 1) assert.match(result.stderr, /example\.mjs is registered more than once/);
  }
});
