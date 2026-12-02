import assert from "node:assert/strict";
import test from "node:test";
import { normalizeAntigravityTrace } from "../src/canvas/antigravityTrace.ts";
import { createTraceCursor } from "../src/canvas/traceCursor.ts";

const parse = (records: unknown[]) => normalizeAntigravityTrace(records.map(record => JSON.stringify(record)).join("\n"))
  .split("\n").filter(Boolean).map(line => JSON.parse(line));
const step = (index: number, step_type: string, state: string, extra: Record<string, unknown> = {}) =>
  ({ native: { event: "step_update", step_update: { conversation_id: "c1", step_index: index, state, step_type, ...extra } } });
const result = (extra: Record<string, unknown>) => ({ native: { event: "result", result: { conversation_id: "c1", ...extra } } });
const kinds = (rows: { native: { type: string; role?: string } }[]) => rows.map(row => `${row.native.type}:${row.native.role ?? "-"}`);
const command = { CommandLine: "opendirector project show" };
const exited = "Created At: 1\r\nCommand exited with code 0.\r\n\r\nCommand output:\r\n{}\r\n";

test("answer steps merge their deltas and a command step becomes one command row with its exit code", () => {
  const rows = parse([
    { native: { event: "init", conversation_id: "c1", init: { tools: ["run_command"] } } },
    step(0, "user_input", "DONE"),
    step(1, "agent_response", "ACTIVE", { text_delta: "Checking " }),
    step(1, "agent_response", "DONE", { text_delta: "the project." }),
    step(2, "tool", "ACTIVE", { tool_name: "run_command", tool_info: { name: "run_command", parameters: command } }),
    step(2, "tool", "DONE", { tool_name: "run_command", duration_seconds: 0.4, tool_info: { name: "run_command", parameters: command, output: exited } }),
    step(3, "tool", "DONE", { tool_name: "read_file", tool_info: { name: "read_file", parameters: { Path: "a.md" }, output: "1 line" } }),
    step(4, "agent_response", "DONE", { text_delta: "It has two nodes." }),
    result({ status: "SUCCESS", response: "It has two nodes." }),
  ]);
  assert.deepEqual(kinds(rows), ["text:assistant", "item.completed:-", "tool_use:-", "text:assistant"]);
  assert.equal(rows[0].native.part.text, "Checking the project.");
  assert.deepEqual(rows[1].native.item, { type: "command_execution", command: "opendirector project show",
    aggregated_output: exited.replace(/\r\n/g, "\n"), exit_code: 0, status: "completed" });
  assert.deepEqual(rows[2].native.part, { tool: "read_file", state: { status: "completed", input: { Path: "a.md" }, output: "1 line" } });
  assert.equal(rows[3].native.part.text, "It has two nodes.");
});

test("a running command, a non-zero exit and a command that never started keep their status", () => {
  const rows = parse([
    step(1, "tool", "ACTIVE", { tool_info: { name: "run_command", parameters: command } }),
    step(2, "tool", "DONE", { tool_info: { name: "run_command", parameters: command, output: "Command exited with code 2.\n\nCommand output:\nNo such option" } }),
    step(3, "tool", "DONE", { tool_info: { name: "run_command", parameters: command, output: "Command failed to start." } }),
  ]);
  assert.deepEqual(rows.map(row => [row.native.type, row.native.item.status, row.native.item.exit_code]),
    [["item.started", "in_progress", null], ["item.completed", "completed", 2], ["item.completed", "completed", null]]);
});

test("a failed tool, a denied action and a failed result are visible", () => {
  const rows = parse([
    step(1, "tool", "ERROR", { tool_name: "run_command", tool_info: { name: "run_command", parameters: { CommandLine: "curl x" },
      error: { type: "TOOL_ERROR", message: "user denied permission" } } }),
    result({ status: "SUCCESS", response: "", denied_actions: [{ action: "command", display_name: "Bash" }] }),
    result({ status: "CANCELED", error: "turn canceled" }),
  ]);
  assert.deepEqual(kinds(rows), ["item.completed:-", "error:-", "error:-"]);
  assert.deepEqual(rows[0].native.item, { type: "command_execution", command: "curl x",
    aggregated_output: "user denied permission", exit_code: null, status: "failed" });
  assert.equal(rows[1].native.part.text, "denied_actions: command(Bash)");
  assert.equal(rows[2].native.part.text, "turn canceled");
});

test("diagnostics stay as raw rows and malformed lines are skipped", () => {
  const rows = parse([{ native: { type: "diagnostic", stderr: "boom", exitCode: 1 } }]);
  assert.deepEqual(rows, [{ native: { type: "diagnostic", stderr: "boom", exitCode: 1 } }]);
  assert.equal(normalizeAntigravityTrace('{"native":\nnot json'), "");
});

test("the live trace cursor uses the antigravity projection", async () => {
  const lines = [step(1, "agent_response", "ACTIVE", { text_delta: "Hel" }), step(1, "agent_response", "DONE", { text_delta: "lo" })]
    .map(record => JSON.stringify(record)).join("\n") + "\n";
  const original = globalThis.fetch;
  globalThis.fetch = async () => new Response(lines, { headers: { "X-Trace-Running": "0", "X-Trace-Cursor": "1" } });
  try {
    const { snapshot } = await createTraceCursor("antigravity").read("/trace", {}, false);
    assert.deepEqual(snapshot.rows, [{ native: { type: "text", role: "assistant", part: { text: "Hello" } } }]);
  } finally {
    globalThis.fetch = original;
  }
});
