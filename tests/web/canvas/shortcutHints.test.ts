import test from "node:test";
import assert from "node:assert/strict";
import {
  APP_SHORTCUTS,
  SHORTCUT_COMBOS,
  appShortcutsAvailable,
  helpShortcutRows,
  matchesShortcut,
  shortcutAriaKeys,
  shortcutKeys,
  type ShortcutId,
} from "../../../apps/web/src/features/canvas/shortcuts.ts";
import {
  canvasKeyAction,
  type CanvasKeyAction,
} from "../../../apps/web/src/features/canvas/workspaceInteraction.ts";
import { zhCN } from "../../../apps/web/src/i18n/messages/zh-CN/index.ts";
import type { MessageKey } from "../../../apps/web/src/i18n/types.ts";

const t = (key: MessageKey) => {
  const value = zhCN[key];
  return typeof value === "string" ? value : value.other;
};

test("the displayed keys match the keys the handlers listen for", () => {
  assert.equal(shortcutKeys("settings", false), "Ctrl+,");
  assert.equal(shortcutKeys("settings", true), "⌘,");
  assert.equal(shortcutKeys("redo", false), "Ctrl+Shift+Z");
  assert.equal(shortcutKeys("redo", true), "⇧⌘Z");
  assert.equal(shortcutKeys("help", false), "?");
  assert.equal(shortcutAriaKeys("new-project"), "Control+N Meta+N");
  assert.equal(shortcutAriaKeys("help"), "?");
});

test("a printed key matches its spelled combo", () => {
  assert.ok(
    matchesShortcut({ key: ",", ctrlKey: true }, "settings"),
  );
  assert.ok(
    matchesShortcut({ key: "z", metaKey: true, shiftKey: true }, "redo"),
  );
  assert.ok(
    matchesShortcut({ key: "A", ctrlKey: true }, "select-all"),
  );
  assert.equal(matchesShortcut({ key: ",", ctrlKey: true }, "undo"), false);
  assert.equal(matchesShortcut({ key: "n", ctrlKey: false }, "new-project"), false);
  assert.equal(matchesShortcut({ key: "n", ctrlKey: true, shiftKey: true }, "new-project"), false);
});

test("shifted characters match their combo and unshifted keys do not", () => {
  assert.ok(matchesShortcut({ key: "?", shiftKey: true }, "help"));
  assert.ok(matchesShortcut({ key: "!", shiftKey: true }, "fit"));
  assert.ok(matchesShortcut({ key: "1", shiftKey: true }, "fit"));
  assert.ok(matchesShortcut({ key: "@", shiftKey: true }, "fit-selection"));
  assert.ok(matchesShortcut({ key: "2", shiftKey: true }, "fit-selection"));
  assert.equal(matchesShortcut({ key: "1", shiftKey: false }, "fit"), false);
  assert.equal(matchesShortcut({ key: "2", shiftKey: false }, "fit-selection"), false);
  assert.equal(matchesShortcut({ key: "t", shiftKey: true }, "add-text"), false);
});

test("every help row has a label and a key hint", () => {
  for (const [label, keys] of helpShortcutRows(t, false)) {
    assert.ok(label.length > 0, `label for ${keys}`);
    assert.ok(keys.length > 0, `keys for ${label}`);
  }
});

test("the help dialog only lists the app shortcuts in the desktop shell", () => {
  assert.equal(appShortcutsAvailable(), false);
  const keys = helpShortcutRows(t, false).map(([, hint]) => hint);
  for (const appShortcut of APP_SHORTCUTS) {
    assert.equal(
      keys.includes(shortcutKeys(appShortcut, false)),
      false,
      `${appShortcut} is not a page shortcut`,
    );
  }
  assert.ok(keys.includes("Ctrl+Z"));
  assert.ok(keys.includes("Ctrl+A"));
  assert.ok(keys.includes("Shift+1 / Shift+2"));
  assert.ok(keys.includes("Delete / Backspace"));
});

const SHIFTED_KEYS: Record<string, { key: string; code: string }> = {
  "1": { key: "!", code: "Digit1" },
  "2": { key: "@", code: "Digit2" },
  "?": { key: "?", code: "Slash" },
};

function canvasInput(id: ShortcutId) {
  const tokens = SHORTCUT_COMBOS[id].split("+");
  const name = tokens.at(-1) ?? "";
  const key =
    name === "delete"
      ? { key: "Delete", code: "Delete" }
      : SHIFTED_KEYS[name] ?? {
          key: name,
          code: name.length === 1 ? `Key${name.toUpperCase()}` : name,
        };
  return {
    ...key,
    mod: tokens.includes("mod"),
    shift: tokens.includes("shift"),
    editText: false,
    hasSingle: false,
  };
}

test("every canvas combo in the registry reaches the canvas handler", () => {
  const handled: Partial<Record<ShortcutId, CanvasKeyAction>> = {
    undo: { type: "history", forward: false },
    redo: { type: "history", forward: true },
    "select-all": { type: "select-all" },
    group: { type: "group", ungroup: false },
    ungroup: { type: "group", ungroup: true },
    duplicate: { type: "duplicate" },
    upload: { type: "import" },
    fit: { type: "fit", selection: false },
    "fit-selection": { type: "fit", selection: true },
    delete: { type: "delete" },
    "add-text": { type: "add-text" },
    help: { type: "help" },
  };
  for (const [id, action] of Object.entries(handled) as [
    ShortcutId,
    CanvasKeyAction,
  ][]) {
    assert.deepEqual(
      canvasKeyAction(canvasInput(id)),
      action,
      `${id} fires the action its hint promises`,
    );
  }
  const displayed: Partial<Record<ShortcutId, string>> = {
    undo: "Ctrl+Z",
    redo: "Ctrl+Shift+Z",
    "select-all": "Ctrl+A",
    group: "Ctrl+G",
    ungroup: "Ctrl+Shift+G",
    duplicate: "Ctrl+D",
    upload: "Ctrl+O",
    fit: "Shift+1",
    "fit-selection": "Shift+2",
    delete: "Delete",
    "add-text": "T",
    help: "?",
  };
  for (const [id, hint] of Object.entries(displayed) as [
    ShortcutId,
    string,
  ][]) {
    assert.equal(shortcutKeys(id, false), hint, `${id} prints its combo`);
  }
});

test("the desktop chrome marker turns the app shortcut rows on", () => {
  Object.defineProperty(globalThis, "document", {
    configurable: true,
    value: { documentElement: { hasAttribute: () => true } },
  });
  try {
    assert.equal(appShortcutsAvailable(), true);
    const keys = helpShortcutRows(t, false).map(([, hint]) => hint);
    for (const appShortcut of APP_SHORTCUTS) {
      assert.ok(
        keys.includes(shortcutKeys(appShortcut, false)),
        `${appShortcut} is advertised in the desktop shell`,
      );
    }
  } finally {
    Object.defineProperty(globalThis, "document", {
      configurable: true,
      value: undefined,
    });
  }
});
