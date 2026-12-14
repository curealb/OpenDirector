import type { MessageKey } from "../../i18n/types";

export const SHORTCUT_COMBOS = {
  "new-project": "mod+n",
  "switch-project": "mod+k",
  settings: "mod+comma",
  assistant: "mod+j",
  help: "?",
  upload: "mod+o",
  undo: "mod+z",
  redo: "mod+shift+z",
  "select-all": "mod+a",
  copy: "mod+c",
  cut: "mod+x",
  paste: "mod+v",
  ungroup: "mod+shift+g",
  group: "mod+g",
  duplicate: "mod+d",
  fit: "shift+1",
  "fit-selection": "shift+2",
  delete: "delete",
  "add-text": "t",
  "hand-tool": "h",
  "select-tool": "v",
} as const;

export type ShortcutId = keyof typeof SHORTCUT_COMBOS;

export const APP_SHORTCUTS = [
  "new-project",
  "switch-project",
  "settings",
  "assistant",
] as const satisfies readonly ShortcutId[];

export type AppShortcutId = (typeof APP_SHORTCUTS)[number];

export function appShortcutsAvailable(): boolean {
  return (
    typeof document !== "undefined" &&
    document.documentElement.hasAttribute("data-desktop-chrome")
  );
}

export const SHORTCUT_LABELS = {
  "new-project": "canvas.project.create",
  "switch-project": "canvas.project.switch",
  settings: "canvas.workspace.toolbar.settings",
  assistant: "canvas.workspace.toolbar.chat",
  help: "canvas.workspace.toolbar.help",
} as const satisfies Record<AppShortcutId | "help", MessageKey>;

const KEY_NAMES: Record<string, string> = {
  comma: ",",
  slash: "/",
  space: "Space",
  delete: "Delete",
  enter: "Enter",
  escape: "Esc",
  arrowleft: "←",
  arrowright: "→",
  arrowup: "↑",
  arrowdown: "↓",
};

export function isMacPlatform(): boolean {
  if (typeof navigator === "undefined") return false;
  return /mac/i.test(navigator.platform ?? "");
}

function parts(combo: string) {
  const tokens = combo.toLowerCase().split("+");
  return { key: tokens.at(-1) ?? "", mods: tokens.slice(0, -1) };
}

function keyName(key: string, mac: boolean) {
  if (key === "delete") return mac ? "⌫" : "Delete";
  return KEY_NAMES[key] ?? key.toUpperCase();
}

export function shortcutKeys(id: ShortcutId, mac = isMacPlatform()): string {
  const { key, mods } = parts(SHORTCUT_COMBOS[id]);
  if (!mods.length && key === "?") return "?";
  if (mac) {
    const symbols = mods
      .map((mod) =>
        mod === "mod" ? "⌘" : mod === "shift" ? "⇧" : mod === "alt" ? "⌥" : "⌃",
      )
      .sort((a, b) => "⌃⌥⇧⌘".indexOf(a) - "⌃⌥⇧⌘".indexOf(b))
      .join("");
    return `${symbols}${keyName(key, mac)}`;
  }
  const names = mods
    .map((mod) => (mod === "mod" ? "Ctrl" : mod === "shift" ? "Shift" : "Alt"))
    .sort((a, b) => ["Ctrl", "Alt", "Shift"].indexOf(a) - ["Ctrl", "Alt", "Shift"].indexOf(b));
  return [...names, keyName(key, mac)].join("+");
}

export function shortcutAriaKeys(id: ShortcutId): string {
  const { key, mods } = parts(SHORTCUT_COMBOS[id]);
  const name = (mod: string) =>
    mod === "mod" ? "Control" : mod === "shift" ? "Shift" : mod === "alt" ? "Alt" : "Ctrl";
  const control = [...mods.map(name), keyName(key, false)].join("+");
  if (!mods.includes("mod")) return control;
  const meta = [
    ...mods.map((mod) => (mod === "mod" ? "Meta" : name(mod))),
    keyName(key, false),
  ].join("+");
  return `${control} ${meta}`;
}

const EVENT_KEYS: Record<string, string> = { comma: ",", slash: "/" };
const SHIFTED_KEYS: Record<string, string> = { "1": "!", "2": "@", "/": "?", "?": "?" };

export function matchesShortcut(
  event: {
    key: string;
    ctrlKey?: boolean;
    metaKey?: boolean;
    shiftKey?: boolean;
    altKey?: boolean;
  },
  id: ShortcutId,
): boolean {
  const { key, mods } = parts(SHORTCUT_COMBOS[id]);
  const mod = Boolean(event.ctrlKey || event.metaKey);
  if (mods.includes("mod") !== mod) return false;
  if (mods.includes("alt") !== Boolean(event.altKey)) return false;
  if (mods.includes("ctrl") && !event.ctrlKey) return false;
  const expected = EVENT_KEYS[key] ?? key;
  const char = event.key.toLowerCase();
  if (mods.includes("shift")) {
    const shifted = SHIFTED_KEYS[expected];
    return shifted
      ? char === shifted || (char === expected && Boolean(event.shiftKey))
      : char === expected && Boolean(event.shiftKey);
  }
  if (expected !== "?" && event.shiftKey) return false;
  return char === expected;
}

export function helpShortcutRows(
  t: (key: MessageKey) => string,
  mac = isMacPlatform(),
): Array<[string, string]> {
  const rows: Array<[ShortcutId, MessageKey]> = [
    ...(appShortcutsAvailable()
      ? APP_SHORTCUTS.map(
          (id) => [id, SHORTCUT_LABELS[id]] as [ShortcutId, MessageKey],
        )
      : []),
    ["upload", "canvas.rail.upload"],
    ["undo", "canvas.workspace.toolbar.undo"],
    ["redo", "canvas.workspace.toolbar.redo"],
    ["select-all", "canvas.workspace.help.selectAll"],
    ["fit", "canvas.workspace.help.fit"],
    ["delete", "canvas.workspace.help.delete"],
    ["add-text", "canvas.kind.text"],
    ["help", "canvas.workspace.toolbar.help"],
  ];
  const keys = (id: ShortcutId) => shortcutKeys(id, mac);
  return rows.map(([id, key]) => [
    t(key),
    id === "fit"
      ? `${keys("fit")} / ${keys("fit-selection")}`
      : id === "delete"
        ? mac
          ? `Delete / ${keys("delete")}`
          : `${keys("delete")} / Backspace`
        : keys(id),
  ]);
}
