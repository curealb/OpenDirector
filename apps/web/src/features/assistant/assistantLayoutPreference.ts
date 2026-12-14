export type AssistantLayoutPreference = {
  width: number | null;
  side: "left" | "right";
  open: boolean;
};

export const ASSISTANT_LAYOUT_KEY = "opendirector.assistant-layout.v1";
export const ASSISTANT_COLLAPSE_WIDTH = 200;

export function readAssistantLayoutPreference(
  storage?: Pick<Storage, "getItem">,
): AssistantLayoutPreference {
  try {
    const saved = JSON.parse(
      (storage ?? window.localStorage).getItem(ASSISTANT_LAYOUT_KEY) ?? "null",
    );
    const width = saved?.width;
    return {
      width:
        typeof width === "number" &&
        Number.isFinite(width) &&
        width > ASSISTANT_COLLAPSE_WIDTH
          ? width
          : null,
      side: saved?.side === "left" ? "left" : "right",
      open: saved?.open !== false,
    };
  } catch {
    return { width: null, side: "right", open: true };
  }
}

export function saveAssistantLayoutPreference(
  preference: AssistantLayoutPreference,
  storage?: Pick<Storage, "setItem">,
): boolean {
  try {
    (storage ?? window.localStorage).setItem(
      ASSISTANT_LAYOUT_KEY,
      JSON.stringify(preference),
    );
    return true;
  } catch {
    return false;
  }
}
