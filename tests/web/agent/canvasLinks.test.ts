import assert from "node:assert/strict";
import { test } from "node:test";
import { canvasTargets, parseCanvasLinks } from "../../../apps/web/src/features/assistant/canvasLinks.ts";

const project = "4e045cae-3ee6-46bf-bade-b9096c0b92e2";
const scene = "de40961c-86d5-5e14-9764-65c88b620cd6";
const shot = "e0d2a77d-f7ec-5444-b53a-8b6ae4b93d6b";
const other = "d104429c-1668-43b6-ad9e-4636b4c52102";
const marker = `[opendirector-canvas]: #${project}/${scene}/${shot}/${other}`;
const reply = "已放入 3 场，共 60 秒。[参考](https://example.org)";

test("a final canvas definition preserves reply text and ordered placement IDs", () => {
  assert.deepEqual(parseCanvasLinks(reply + "\n\n" + marker + "\n"), {
    text: reply, projectId: project, ids: [scene, shot, other],
  });
  assert.equal(parseCanvasLinks(reply), null);
  assert.equal(parseCanvasLinks(marker.replace(other, shot)), null);
  assert.equal(parseCanvasLinks(marker.replace(other, "not-an-id")), null);
  assert.equal(parseCanvasLinks(marker.replace(project, "https://example.org")), null);
  assert.equal(parseCanvasLinks(marker + "/" + Array.from({ length: 10 }, () => crypto.randomUUID()).join("/")), null);
});

test("examples, quotations, and ordinary links are not navigation controls", () => {
  for (const value of ["> " + marker, "    " + marker, "\x60\x60\x60md\n" + marker,
    marker + "\n\nmore", marker + ' "title"', "[web](https://example.org/#" + shot + ")"]) {
    assert.equal(parseCanvasLinks(value), null);
  }
});

test("history uses current visible text and group IDs even when two titles match", () => {
  const links = parseCanvasLinks(reply + "\n\n" + marker)!;
  const nodes = [
    { id: other, type: "text", data: { title: "037" } },
    { id: shot, type: "text", data: { title: "037" } },
    { id: scene, type: "group", data: { title: "第二场" } },
  ];
  assert.deepEqual(canvasTargets(links, project, nodes), [nodes[2], nodes[1], nodes[0]]);
  assert.deepEqual(canvasTargets(links, other, nodes), []);
  const renamed = { ...nodes[1], data: { title: "07 · 8 s" } };
  assert.deepEqual(canvasTargets(links, project, [renamed, { ...nodes[0], type: "video" }]),
    [undefined, renamed, undefined]);
});
