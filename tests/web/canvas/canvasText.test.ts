import assert from "node:assert/strict";
import test from "node:test";
import { parseScreenplay } from "../../../apps/web/src/features/canvas/screenplay.ts";
import { catalogs } from "../../../apps/web/src/i18n/messages.ts";
import {
  applyCommand,
  createDocument,
  createNode,
  TEXT_NODE_MIN_SIZE,
} from "../../../apps/web/src/features/providers/model.ts";
import {
  beginTransaction,
  commitTransaction,
  createHistory,
  executeCommand,
  undo,
} from "../../../apps/web/src/features/canvas/history.ts";
import { authorFlowChanges } from "../../../apps/web/src/features/canvas/workspaceInteraction.ts";

test("text resize clamps each axis, preserves Markdown, and commits one undo step", () => {
  const text = createNode(
    "text",
    { x: 12, y: 24 },
    { text: "# Heading\n\n```js\nconst x = `原文`;\n```" },
  );
  const doc = { ...createDocument(), nodes: [text] };
  let history = beginTransaction(createHistory(doc));
  for (const dimensions of [
    { width: 600, height: 60 },
    { width: 10, height: 400 },
  ]) {
    const command = authorFlowChanges(
      [{ type: "dimensions", id: text.id, dimensions, setAttributes: true }],
      { cancelled: false, dragging: false, moved: true },
    );
    history = executeCommand(history, command!);
    assert.equal(history.past.length, 0);
  }
  history = commitTransaction(history);
  assert.equal(history.past.length, 1);
  assert.equal(history.present.nodes[0]!.width, TEXT_NODE_MIN_SIZE.width);
  assert.equal(history.present.nodes[0]!.height, 400);
  assert.equal(history.present.nodes[0]!.data, text.data);
  assert.deepEqual(undo(history).present, doc);
  const short = applyCommand(doc, {
    type: "resize-node",
    id: text.id,
    width: 550,
    height: 10,
  });
  assert.equal(short.nodes[0]!.height, TEXT_NODE_MIN_SIZE.height);
  assert.equal(short.nodes[0]!.width, 550);
});

test("text locks, including a locked parent, reject resize and source edits", () => {
  const parent = { ...createNode("group"), locked: true };
  for (const text of [
    { ...createNode("text"), locked: true },
    { ...createNode("text"), parentId: parent.id },
  ]) {
    const doc = { ...createDocument(), nodes: [parent, text] };
    assert.equal(
      applyCommand(doc, {
        type: "resize-node",
        id: text.id,
        width: 600,
        height: 400,
      }),
      doc,
    );
    assert.equal(
      applyCommand(doc, {
        type: "update-node",
        id: text.id,
        patch: { data: { text: "overwritten" } },
      }),
      doc,
    );
  }
});

test("screenplay scenes retain source ranges, cast, silent action and mixed-language speech", () => {
  const intro = "# 归途 🌙\r\n";
  const first = "## 场1 夜 内 车站\r\n出场：阿云、老乔\r\n△ 钟响。\r\n阿云（OS）：三二一。\r\n【字幕：次日】\r\n";
  const second = "## Scene 02 EXT. PLATFORM – DAY\nCast: Jo, Ann\nJo (VO): Here we go!\nAnn: Wait.";
  const text = intro + first + second;
  const script = parseScreenplay(text);
  assert.equal(script.preface, "# 归途 🌙\n");
  assert.deepEqual([...script.cast], ["阿云", "老乔", "Jo", "Ann"]);
  assert.equal(script.dialogueCount, 3);
  assert.equal(Math.ceil(script.seconds), 3);
  const scene = script.scenes[1]!;
  assert.equal(scene.number, 2);
  assert.equal(text.replaceAll("\r\n", "\n").slice(scene.start, scene.end), second);
  assert.deepEqual(script.scenes[0]!.lines.map(line => line.kind), ["action", "dialogue", "direction"]);
  assert.equal(parseScreenplay("## 场2 日 外\n△ 门关上了。").seconds, 0);
});

test("public address cues stay in the scene without becoming cast or dialogue", () => {
  const script = parseScreenplay([
    "## 场1 夜 外 站台", "出场：林夏、广播、陈舟", "广播（VO）：开往南川的车即将发车。",
    "林夏（VO）：是明天。", "陈舟：对。", "系统提示：请扫码。",
    "## Scene 2 EXT. PLATFORM", "Cast: Station announcement, Jo", "PA system (V.O.): Stand back.",
    "Jo (OS): Wait.", "Announcer: I heard you.", "广播员：请稍等。",
  ].join("\n"));
  assert.deepEqual([...script.cast], ["林夏", "陈舟", "Jo", "Announcer", "广播员"]);
  assert.deepEqual(script.scenes[0]?.cast, ["林夏", "陈舟"]);
  assert.deepEqual(script.scenes[1]?.cast, ["Jo"]);
  assert.equal(script.dialogueCount, 5);
  assert.deepEqual(script.scenes[0]?.lines[0], { kind: "direction", text: "广播（VO）：开往南川的车即将发车。" });
  assert.deepEqual([...script.scenes[0]!.speakers.keys()], ["林夏", "陈舟"]);
});

test("script examples work in both locales, ordinary notes and fenced examples stay Markdown", () => {
  for (const catalog of Object.values(catalogs)) {
    const example = String(catalog["script.example"]).replace("{number}", "4");
    assert.equal(parseScreenplay(example).scenes[0]?.number, 4);
    assert.equal(parseScreenplay(example).dialogueCount, 1);
    assert.equal(parseScreenplay("## Scene planning\n~~~md\n" + example + "\n~~~").scenes.length, 0);
    assert.equal(parseScreenplay("    " + example).scenes.length, 0);
  }
});

test("inline backticks do not hide scenes and fence info respects the marker", () => {
  const { scenes } = parseScreenplay([
    "```INT. NIGHT```", "", "## Scene 1 INT. STATION",
    "   ````md`example`", "## 场2 日 外 站台",
    "~~~md`example`", "## Scene 8 SAMPLE", "~~~",
    "````markdown", "## Scene 9 SAMPLE", "````", "## Scene 3 EXT. ROAD",
  ].join("\n"));
  assert.deepEqual(scenes.map(scene => scene.number), [1, 2, 3]);
});

test("indented code cannot open or close a screenplay fence", () => {
  for (const marker of ["```", "~~~"]) {
    for (const indent of ["    ", "\t", " \t", "  \t", "   \t"]) {
      const source = [
        "Notes", "", indent + marker, indent + "## Scene 8 SAMPLE",
        indent + marker, "", "## Scene 1 INT. STATION",
        "   " + marker + "md", indent + marker, "## Scene 9 EXAMPLE",
        "  " + marker, "## 场2 夜 外 站台",
      ].join("\n");
      const { scenes } = parseScreenplay(source);
      assert.deepEqual(scenes.map(scene => scene.number), [1, 2]);
      assert.equal(source.slice(scenes[1]!.start), "## 场2 夜 外 站台");
    }
  }
});
