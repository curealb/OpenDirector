import { useCallback, useEffect, useRef, useState } from "react";
import type { CharacterWorkshopData } from "../../contracts/generated";
import { errorMessage } from "../../backend/api";

export type WorkshopSettings = Partial<Pick<CharacterWorkshopData, "analysisModelId" | "followHarnessModel" | "videoModelId" | "imageModelId" | "resolution">>;
type Drafts = { prompts: Record<string, string>; rules: Record<string, string>; settings: WorkshopSettings };
const hasText = ({ rules, prompts }: Drafts) => !!(Object.keys(rules).length || Object.keys(prompts).length);
const hasChanges = (draft: Drafts) => hasText(draft) || !!Object.keys(draft.settings).length;
export function useWorkshopAutosave(
  save: (
    patch: (data: CharacterWorkshopData) => Partial<CharacterWorkshopData>,
  ) => Promise<unknown>,
  saveSettings: (settings: WorkshopSettings) => Promise<unknown>,
) {
  const saveRef = useRef(save);
  saveRef.current = save;
  const settingsRef = useRef(saveSettings);
  settingsRef.current = saveSettings;
  const draftRef = useRef<Drafts>({ prompts: {}, rules: {}, settings: {} });
  const [drafts, setDrafts] = useState<Drafts>(draftRef.current),
    [saving, setSaving] = useState(false),
    [error, setError] = useState("");
  const pending = useRef<Promise<void> | undefined>(undefined);
  const update = useCallback((next: Drafts) => {
    draftRef.current = next;
    setDrafts(next);
  }, []);
  const flush = useCallback(
    async function flush(): Promise<void> {
      if (pending.current) {
        await pending.current;
        return flush();
      }
      const snapshot = draftRef.current;
      if (!hasChanges(snapshot)) return;
      const work = (async () => {
        setSaving(true);
        setError("");
        try {
          if (!hasText(snapshot)) await settingsRef.current(snapshot.settings);
          else await saveRef.current((data) => ({
            ...snapshot.settings,
            segments: data.segments.map((s) => ({
              ...s,
              promptOverride: snapshot.prompts[s.id] ?? s.promptOverride,
              rules: snapshot.rules[s.id] ?? s.rules,
            })),
          }));
          const next = {
            ...draftRef.current,
            prompts: { ...draftRef.current.prompts },
            rules: { ...draftRef.current.rules },
            settings: { ...draftRef.current.settings },
          };
          for (const [id, text] of Object.entries(snapshot.prompts))
            if (next.prompts[id] === text) delete next.prompts[id];
          for (const [id, text] of Object.entries(snapshot.rules))
            if (next.rules[id] === text) delete next.rules[id];
          for (const key of Object.keys(snapshot.settings) as (keyof WorkshopSettings)[])
            if (next.settings[key] === snapshot.settings[key]) delete next.settings[key];
          update(next);
        } catch (e) {
          setError(errorMessage(e));
          throw e;
        } finally {
          setSaving(false);
        }
      })();
      pending.current = work;
      try {
        await work;
      } finally {
        pending.current = undefined;
      }
    },
    [update],
  );
  useEffect(() => {
    if (!hasChanges(drafts)) return;
    const timer = setTimeout(() => void flush().catch(() => {}), 500);
    return () => clearTimeout(timer);
  }, [drafts, flush]);
  return {
    drafts,
    saving,
    error,
    flush,
    settings: (patch: WorkshopSettings) => update({
      ...draftRef.current,
      settings: { ...draftRef.current.settings, ...patch },
    }),
    prompt: (id: string, text: string) =>
      update({
        ...draftRef.current,
        prompts: { ...draftRef.current.prompts, [id]: text },
      }),
    rules: (id: string, text: string) => update({
      ...draftRef.current,
      rules: { ...draftRef.current.rules, [id]: text },
    }),
    clearPrompt: (id: string) => {
      const next = {
        ...draftRef.current,
        prompts: { ...draftRef.current.prompts },
      };
      delete next.prompts[id];
      update(next);
    },
  };
}
