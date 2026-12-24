#!/usr/bin/env node
import { spawnSync } from "node:child_process";
import { appendFileSync, closeSync, mkdirSync, openSync, readFileSync } from "node:fs";
import { basename, join } from "node:path";
import { performance } from "node:perf_hooks";
import { parseArgs } from "node:util";

const workflows = [
  { name: "large video import", script: "tests/browser/media-tools/large_video_import.mjs" },
  { name: "timeline node output", script: "tests/browser/timeline/timeline_node_output.mjs" },
  {
    name: "example canvas picker",
    script: "tests/browser/assets/example_canvas_picker.mjs",
  },
  { name: "locale", script: "tests/browser/docs/locale.mjs" },
  { name: "creation closure", script: "scripts/verify_creation_browser.mjs" },
  { name: "assistant activity", script: "tests/browser/agent/assistant_activity.mjs" },
  { name: "assistant Harness selection", script: "tests/browser/agent/assistant_harness_selection.mjs" },
  { name: "assistant wait outcome", script: "tests/browser/agent/assistant_wait_outcome.mjs" },
  {
    name: "generation reference",
    script: "tests/browser/canvas/canvas_generation_reference.mjs",
  },
  {
    name: "tts reading references",
    script: "tests/browser/assets/tts_reading_references.mjs",
  },
  { name: "minimax h3", script: "tests/browser/providers/minimax_h3.mjs" },
  { name: "provider settings", script: "tests/browser/providers/provider_settings.mjs" },
  { name: "folder picker", script: "tests/browser/providers/folder_picker.mjs" },
  { name: "new model discovery", script: "tests/browser/providers/new_model_discovery.mjs" },
  { name: "model select all", script: "tests/browser/providers/model_select_all.mjs" },
  { name: "shortcut hints", script: "tests/browser/shortcuts.mjs" },
  { name: "Zhipu model settings feedback", script: "tests/browser/providers/zhipu_provider.mjs" },
  { name: "capability discovery", script: "tests/browser/providers/capability_discovery.mjs" },
  { name: "canvas composer placement", script: "tests/browser/canvas/canvas_composer_placement.mjs" },
  { name: "created node focus", script: "tests/browser/canvas/created_node_focus.mjs" },
  {
    name: "assistant reference dedupe",
    script: "tests/browser/agent/assistant_reference_dedupe.mjs",
  },
  { name: "cross canvas paste", script: "tests/browser/canvas/cross_canvas_paste.mjs" },
  { name: "system clipboard", script: "tests/browser/canvas/canvas_system_clipboard.mjs" },
  { name: "reference reconnect", script: "tests/browser/canvas/reference_reconnect.mjs" },
  {
    name: "context menu dismissal",
    script: "tests/browser/canvas/context_menu_dismissal.mjs",
  },
  {
    name: "project list overflow",
    script: "tests/browser/canvas/project_list_overflow.mjs",
  },
  { name: "session lease", script: "tests/browser/canvas/session_lease.mjs" },
  { name: "mp4 export", script: "tests/browser/timeline/mp4_export.mjs" },
  { name: "editor save", script: "tests/browser/media-tools/editor_save.mjs" },

  { name: "canvas crop", script: "tests/browser/media-tools/canvas_crop.mjs" },
  { name: "canvas text Markdown", script: "tests/browser/canvas/canvas_text_markdown.mjs" },
  {
    name: "canvas layers",
    script: "tests/browser/media-tools/canvas_layers.mjs",
    args: ["--generated"],
  },
  {
    name: "canvas switch",
    script: "tests/browser/canvas/canvas_switch.mjs",
  },
  {
    name: "canvas progressive load",
    script: "tests/browser/canvas/canvas_progressive_load.mjs",
  },
  {
    name: "canvas toolbar top bar",
    script: "tests/browser/canvas/canvas_toolbar_topbar.mjs",
  },
  {
    name: "structured editors",
    script: "tests/browser/media-tools/structured_editors.mjs",
    args: ["--publish"],
  },
  {
    name: "local output delivery",
    script: "tests/browser/media-tools/local_output_delivery.mjs",
  },
  {
    name: "timeline workflow",
    script: "tests/browser/timeline/timeline_workflow.mjs",
    args: ["--full-creation"],
    env: { PYTHON: "python" },
  },
  { name: "first-run setup", script: "tests/browser/canvas/first_run.mjs" },
  { name: "first-run harness without model", script: "tests/browser/canvas/first_run_harness_without_model.mjs" },
  { name: "first-run added models", script: "tests/browser/canvas/first_run_added_models.mjs" },
  { name: "welcome draft preview", script: "tests/browser/canvas/welcome_draft_preview.mjs" },
  { name: "multimodal connection", script: "tests/browser/model_connection.mjs" },
  { name: "selection toolbar hover", script: "tests/browser/canvas/selection_toolbar_hover.mjs" },
  { name: "node media upload", script: "tests/browser/node_media_upload.mjs" },
  { name: "model editor hosts", script: "tests/browser/providers/model_editor_hosts.mjs" },
  { name: "motion studio", script: "tests/browser/motion/motion_studio.mjs" },
  { name: "grouped coordinate space", script: "tests/browser/canvas/canvas_group_position_space.mjs" },
  { name: "first-run image reference", script: "tests/browser/canvas/first_run_image_reference.mjs" },
];

const { values } = parseArgs({
  options: {
    lane: { type: "string" },
    shard: { type: "string", default: "1/1" },
    list: { type: "boolean" },
    logs: { type: "string" },
    report: { type: "string" },
  },
});
const nightlyLanes = ["extended", "extendedFixture", "extendedHttpFixture", "production"];
if (values.lane && !nightlyLanes.includes(values.lane)) {
  console.error(`Unknown browser lane: ${values.lane}`);
  process.exit(2);
}
const entries = values.lane
  ? JSON.parse(readFileSync(new URL("../tests/browser/manifest.json", import.meta.url), "utf8"))
      .scripts.filter(({ lanes }) => lanes?.includes(values.lane))
      .map(({ file, args, scenario }) => ({
        name: scenario ?? file,
        script: `tests/browser/${file}`,
        args,
        scenario,
      }))
  : workflows;
const shard = /^([1-9]\d*)\/([1-9]\d*)$/.exec(values.shard);
const index = Number(shard?.[1]);
const count = Number(shard?.[2]);
if (!shard || index > count || count > entries.length) {
  console.error(`Expected --shard INDEX/COUNT with 1 <= INDEX <= COUNT <= ${entries.length}`);
  process.exit(2);
}
const selected = entries.filter((_, position) => position % count === index - 1);
if (values.list) {
  console.log(JSON.stringify(selected));
  process.exit(0);
}

console.log(`Browser shard ${index}/${count} (${selected.length} workflows)`);
if (values.logs) mkdirSync(values.logs, { recursive: true });
const failures = [];
const started = performance.now();
for (const workflow of selected) {
  console.log(`\n=== ${workflow.name}: ${workflow.script} ===`);
  const begin = performance.now();
  const id = workflow.scenario ?? basename(workflow.script, ".mjs");
  const log = values.logs && join(values.logs, `${id}.log`);
  const fd = log ? openSync(log, "w") : undefined;
  let result;
  try {
    // Keep a separate process and the original report ID for every scenario.
    const flags = workflow.scenario ? [`--test-name-pattern=^${workflow.scenario}$`] : [];
    result = spawnSync(process.execPath, [...flags, workflow.script, ...(workflow.args ?? [])], {
      stdio: fd === undefined ? "inherit" : ["inherit", fd, fd],
      env: { ...process.env, ...(workflow.env ?? {}) },
    });
  } finally {
    if (fd !== undefined) closeSync(fd);
  }
  const seconds = ((performance.now() - begin) / 1000).toFixed(1);
  if (values.report) {
    const entry = [`${id}.mjs`, ...(workflow.args ?? [])].join(" ");
    appendFileSync(values.report, `${result.status === 0 ? "pass" : "fail"} ${entry}\n`);
  }
  if (result.status === 0) {
    console.log(`PASS ${workflow.name} (${seconds}s)`);
  } else {
    const exit = result.error?.message ?? result.signal ?? `exit ${result.status}`;
    failures.push(`${workflow.name} (${exit})`);
    console.error(`FAIL ${workflow.name} (${exit}, ${seconds}s)`);
    if (log) console.error(readFileSync(log, "utf8").trimEnd().split("\n").slice(-40).join("\n"));
  }
}

const total = ((performance.now() - started) / 1000).toFixed(1);
console.log(
  `\n${selected.length - failures.length}/${selected.length} browser workflows passed in ${total}s`,
);
if (failures.length > 0) {
  console.error(`failed: ${failures.join(", ")}`);
  process.exit(1);
}
