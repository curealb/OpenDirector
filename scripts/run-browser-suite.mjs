#!/usr/bin/env node
/**
 * Runs the isolated browser workflows in order and reports every result.
 *
 * One failing workflow must not hide the ones after it (issue #160), so each
 * script runs to completion and the job fails only after the summary. The
 * caller starts the isolated API and Vite first; see
 * docs/development/validation.md.
 *
 * Usage:
 *   node scripts/run-browser-suite.mjs
 */
import { spawnSync } from "node:child_process";
import { parseArgs } from "node:util";

const firstShard = [
  { name: "large video import", script: "tests/browser/large_video_import.mjs" },
  { name: "timeline node output", script: "tests/browser/timeline_node_output.mjs" },
  {
    name: "example canvas picker",
    script: "tests/browser/example_canvas_picker.mjs",
  },
  { name: "locale", script: "tests/browser/locale.mjs" },
  { name: "creation closure", script: "scripts/verify_creation_browser.mjs" },
  { name: "assistant activity", script: "tests/browser/assistant_activity.mjs" },
  { name: "assistant wait outcome", script: "tests/browser/assistant_wait_outcome.mjs" },
  {
    name: "generation reference",
    script: "tests/browser/canvas_generation_reference.mjs",
  },
  {
    name: "tts reading references",
    script: "tests/browser/tts_reading_references.mjs",
  },
  { name: "minimax h3", script: "tests/browser/minimax_h3.mjs" },
  { name: "provider settings", script: "tests/browser/provider_settings.mjs" },
  { name: "new model discovery", script: "tests/browser/new_model_discovery.mjs" },
  { name: "model select all", script: "tests/browser/model_select_all.mjs" },
  { name: "Zhipu model settings feedback", script: "tests/browser/zhipu_provider.mjs" },
  { name: "capability discovery", script: "tests/browser/capability_discovery.mjs" },
  { name: "canvas composer placement", script: "tests/browser/canvas_composer_placement.mjs" },
  { name: "created node focus", script: "tests/browser/created_node_focus.mjs" },
  { name: "cross canvas paste", script: "tests/browser/cross_canvas_paste.mjs" },
  { name: "system clipboard", script: "tests/browser/canvas_system_clipboard.mjs" },
  { name: "reference reconnect", script: "tests/browser/reference_reconnect.mjs" },
  {
    name: "context menu dismissal",
    script: "tests/browser/context_menu_dismissal.mjs",
  },
  {
    name: "project list overflow",
    script: "tests/browser/project_list_overflow.mjs",
  },
  { name: "session lease", script: "tests/browser/session_lease.mjs" },
  { name: "mp4 export", script: "tests/browser/mp4_export.mjs" },
  { name: "editor save", script: "tests/browser/editor_save.mjs" },
];

const secondShard = [
  { name: "canvas crop", script: "tests/browser/canvas_crop.mjs" },
  { name: "canvas text Markdown", script: "tests/browser/canvas_text_markdown.mjs" },
  {
    name: "canvas layers",
    script: "tests/browser/canvas_layers.mjs",
    args: ["--generated"],
  },
  {
    name: "canvas switch",
    script: "tests/browser/canvas_switch.mjs",
  },
  {
    name: "canvas progressive load",
    script: "tests/browser/canvas_progressive_load.mjs",
  },
  {
    name: "canvas toolbar top bar",
    script: "tests/browser/canvas_toolbar_topbar.mjs",
  },
  {
    name: "structured editors",
    script: "tests/browser/structured_editors.mjs",
    args: ["--publish"],
  },
  {
    name: "local output delivery",
    script: "tests/browser/local_output_delivery.mjs",
  },
  {
    name: "timeline workflow",
    script: "tests/browser/timeline_workflow.mjs",
    args: ["--full-creation"],
    env: { PYTHON: "python" },
  },
  { name: "first-run setup", script: "tests/browser/first_run.mjs" },
  { name: "selection toolbar hover", script: "tests/browser/selection_toolbar_hover.mjs" },
  { name: "model editor hosts", script: "tests/browser/model_editor_hosts.mjs" },
  { name: "motion studio", script: "tests/browser/motion_studio.mjs" },
];

const shards = new Map([
  ["isolated-a", firstShard],
  ["isolated-b", secondShard],
]);
const { values: { shard, list } } = parseArgs({
  options: { shard: { type: "string" }, list: { type: "boolean" } },
});
const workflows = shard === undefined ? [...firstShard, ...secondShard] : shards.get(shard);
if (!workflows?.length) {
  console.error(`Unknown or empty browser shard: ${shard}`);
  process.exit(1);
}
if (list) {
  console.log(JSON.stringify(workflows));
  process.exit(0);
}

const failures = [];
const started = Date.now();
for (const workflow of workflows) {
  console.log(`\n=== ${workflow.name}: ${workflow.script} ===`);
  const begin = Date.now();
  const result = spawnSync(
    process.execPath,
    [workflow.script, ...(workflow.args ?? [])],
    {
      stdio: "inherit",
      env: { ...process.env, ...(workflow.env ?? {}) },
    },
  );
  const seconds = ((Date.now() - begin) / 1000).toFixed(1);
  if (result.status === 0) {
    console.log(`PASS ${workflow.name} (${seconds}s)`);
  } else {
    const exit = result.signal ?? `exit ${result.status}`;
    failures.push(`${workflow.name} (${exit})`);
    console.error(`FAIL ${workflow.name} (${exit}, ${seconds}s)`);
  }
}

const total = ((Date.now() - started) / 1000).toFixed(1);
console.log(
  `\n${workflows.length - failures.length}/${workflows.length} browser workflows passed in ${total}s`,
);
if (failures.length > 0) {
  console.error(`failed: ${failures.join(", ")}`);
  process.exit(1);
}
