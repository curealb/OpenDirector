import { useEffect, useRef } from "react";
import {
  APP_SHORTCUTS,
  appShortcutsAvailable,
  matchesShortcut,
  type AppShortcutId,
} from "../shortcuts";

function blocked(): boolean {
  return (
    document.querySelector("dialog[open],[role=dialog],.cw-modal-backdrop") !==
    null
  );
}

export function useAppShortcuts(input: {
  enabled: boolean;
  handlers: Record<AppShortcutId, () => void>;
}) {
  const latest = useRef(input);
  latest.current = input;
  useEffect(() => {
    if (!appShortcutsAvailable()) return;
    const keydown = (event: KeyboardEvent) => {
      const { enabled, handlers } = latest.current;
      if (!enabled || event.isComposing || event.repeat || event.altKey) return;
      const id = APP_SHORTCUTS.find((candidate) =>
        matchesShortcut(event, candidate),
      );
      if (!id || blocked()) return;
      event.preventDefault();
      handlers[id]();
    };
    window.addEventListener("keydown", keydown);
    return () => window.removeEventListener("keydown", keydown);
  }, []);
}
