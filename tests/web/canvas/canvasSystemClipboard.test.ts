import assert from "node:assert/strict";
import { test } from "node:test";
import { canvasClipboardId, clipboardHtmlImage } from "../../../apps/web/src/features/canvas/canvasSystemClipboard.ts";

const id = "00000000-0000-4000-8000-000000000001";
const marker = `<span data-opendirector-clipboard="${id}">Copied node</span>`;

test("clipboard HTML accepts a wrapped marker without interpreting it as a live document", () => {
  const wrapped = `<meta charset="utf-8"><div><!--StartFragment-->${marker}<!--EndFragment--></div>`;
  assert.equal(canvasClipboardId(wrapped), id);
  assert.equal(canvasClipboardId(`${wrapped}<p>External selection</p>`), undefined);
});

test("clipboard HTML extracts a single inline image and rejects mixed content", () => {
  const image = '<img src="data:image/png;base64,iVBORw0KGgo=">';
  assert.deepEqual(clipboardHtmlImage(`<div>${image}</div>`), {
    kind: "inline",
    mime: "image/png",
    base64: "iVBORw0KGgo=",
  });
  assert.equal(clipboardHtmlImage(`${image}<p>Caption</p>`), undefined);
  assert.equal(clipboardHtmlImage(`${image}${image}`), undefined);
});
