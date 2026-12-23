import { createContext } from "react";

export const LeaveWorkspace = createContext<(
  switchFolder: () => Promise<boolean>
) => Promise<void>>(async apply => { await apply(); });

type ReturnToSetup = { recipe: string; accelerated?: boolean; assistant?: string };
const key = "opendirector.returnToSetup";
function takeSetup(): ReturnToSetup | undefined {
  try {
    const value = window.sessionStorage.getItem(key);
    if (!value) return;
    window.sessionStorage.removeItem(key);
    const saved = JSON.parse(value);
    if (typeof saved?.recipe === "string" && (saved.accelerated === undefined || typeof saved.accelerated === "boolean") &&
        (saved.assistant === undefined || typeof saved.assistant === "string")) return saved;
  } catch {}
}

export let returnToSetup = takeSetup();

export function finishReturn() {
  returnToSetup = undefined;
}

export function enterWorkspace(setup?: ReturnToSetup) {
  if (setup) {
    try { window.sessionStorage.setItem(key, JSON.stringify(setup)); } catch {}
  }
  window.location.replace(setup ? (setup.assistant ? "/?setup=welcome" : "/?setup=models") : "/");
}
