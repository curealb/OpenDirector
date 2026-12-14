import assert from "node:assert/strict";
import test from "node:test";
import {
  ASSISTANT_LAYOUT_KEY,
  readAssistantLayoutPreference,
  saveAssistantLayoutPreference,
} from "../../../apps/web/src/features/assistant/assistantLayoutPreference.ts";

function storage(values: Map<string, string>) {
  return {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => {
      values.set(key, value);
    },
  };
}

test("an unset or unreadable preference expands the panel", () => {
  for (const value of [null, "", "{", '{"open":"false"}', '{"width":200}']) {
    const preference = readAssistantLayoutPreference({ getItem: () => value });
    assert.equal(preference.open, true, String(value));
    assert.equal(preference.width, null, String(value));
  }
});

test("a collapsed panel and its dock layout are restored", () => {
  const preference = readAssistantLayoutPreference({
    getItem: () => JSON.stringify({ width: 412, side: "left", open: false }),
  });
  assert.deepEqual(preference, { width: 412, side: "left", open: false });
});

test("legacy layout preferences without an open state stay expanded", () => {
  const preference = readAssistantLayoutPreference({
    getItem: () => JSON.stringify({ width: 412, side: "left" }),
  });
  assert.deepEqual(preference, { width: 412, side: "left", open: true });
});

test("saving records one browser preference and leaves other keys alone", () => {
  const values = new Map([["opendirector.locale.v1", "zh-CN"]]);
  assert.equal(
    saveAssistantLayoutPreference(
      { width: 412, side: "left", open: false },
      storage(values),
    ),
    true,
  );
  assert.deepEqual(
    [...values],
    [
      ["opendirector.locale.v1", "zh-CN"],
      [
        ASSISTANT_LAYOUT_KEY,
        JSON.stringify({ width: 412, side: "left", open: false }),
      ],
    ],
  );
  assert.deepEqual(readAssistantLayoutPreference(storage(values)), {
    width: 412,
    side: "left",
    open: false,
  });
});

test("a denied read or failed write does not replace the active layout", () => {
  assert.deepEqual(
    readAssistantLayoutPreference({
      getItem: () => {
        throw new Error("denied");
      },
    }),
    { width: null, side: "right", open: true },
  );
  assert.equal(
    saveAssistantLayoutPreference(
      { width: null, side: "right", open: false },
      {
        setItem: () => {
          throw new Error("quota exceeded");
        },
      },
    ),
    false,
  );
});
