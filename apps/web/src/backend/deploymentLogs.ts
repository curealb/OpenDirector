import { useEffect, useState } from "react";
import { request } from "./api.ts";

export type Stage =
  | "waiting"
  | "environment"
  | "download"
  | "start"
  | "check"
  | "register"
  | "service";
type Row = ["error" | "warn" | "info", string];
interface Part {
  phase: Stage;
  file: string;
  rows: Row[];
  cursor: number;
  append: boolean;
  truncated?: boolean;
  modified?: number;
  time?: number;
}
interface Logs {
  options: {
    id: string;
    started?: number;
    finished?: number;
    error?: string;
  }[];
  selected?: string;
  parts: Part[];
  unavailable?: boolean;
}

export function useDeploymentLogs(
  recipe: string,
  attempt: string,
  live: boolean,
  state?: string,
) {
  const [data, setData] = useState<Logs>();
  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    let current: Logs | undefined;
    setData(undefined);
    let busy = false;
    async function refresh() {
      if (document.hidden || busy) return;
      busy = true;
      const params = new URLSearchParams({ attempt });
      if (current?.selected && current.parts.length) {
        params.set("previous", current.selected);
        params.set("cursor", current.parts.map((p) => p.cursor).join(","));
      }
      try {
        const next = await request<Logs>(
          "/local-models/recipes/" +
            encodeURIComponent(recipe) +
            "/logs?" +
            params,
          {
            cache: "no-store",
            signal: AbortSignal.any([
              controller.signal,
              AbortSignal.timeout(8000),
            ]),
          },
        );
        if (controller.signal.aborted) return;
        let changed =
          !current ||
          next.unavailable !== current.unavailable ||
          next.selected !== current.selected ||
          JSON.stringify(next.options) !== JSON.stringify(current.options) ||
          next.parts.length !== current.parts.length;
        next.parts.forEach((part, index) => {
          const old = current?.parts[index];
          if (part.append && old && old.phase === part.phase) {
            const combined = old.rows.concat(part.rows);
            part.truncated ||= old.truncated || combined.length > 800;
            part.rows = combined.slice(-800);
          }
          if (!part.append || part.cursor !== old?.cursor) changed = true;
        });
        current = next;
        if (changed) setData(next);
      } catch {
        if (controller.signal.aborted) return;
        setData({ options: [], parts: [], unavailable: true });
        current = undefined;
      } finally {
        busy = false;
        if (live && !controller.signal.aborted)
          timer = setTimeout(refresh, 1200);
      }
    }
    function visible() {
      clearTimeout(timer);
      if (!document.hidden) void refresh();
    }
    document.addEventListener("visibilitychange", visible);
    void refresh();
    return () => {
      controller.abort();
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", visible);
    };
  }, [recipe, attempt, live, state]);
  return data;
}
