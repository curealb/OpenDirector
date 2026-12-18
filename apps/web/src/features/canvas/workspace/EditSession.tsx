import { useEffect, useRef, useState } from "react";
import { errorMessage } from "../../../backend/api.ts";
import { creationClient } from "../../../backend/creationClient.ts";
import { getEditingState, readEditingState, installEditingState, takeEditingOwnership } from "../../../backend/editSession.ts";
import { activeBackendProjectId, serializeSessionChange } from "../../../backend/projects.ts";
import type { WorkspaceRuntime } from "./runtimeTypes.ts";
import "./edit-session.css";

export function useEditSession(rt: WorkspaceRuntime) {
  const { doc, ready, switching } = rt;
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");
  const pending = useRef(false);

  useEffect(() => {
    if (!ready || switching) return;
    let stopped = false;
    const controller = new AbortController();
    let pushVersion = 0;
    const unlisten = creationClient(doc.id).listenEditSession((state) => {
      pushVersion++;
      if (!stopped && !pending.current && activeBackendProjectId() === doc.id) {
        installEditingState(doc.id, state);
      }
    });
    const onPageShow = (event: PageTransitionEvent) => {
      if (!event.persisted || stopped || pending.current || activeBackendProjectId() !== doc.id) return;
      void serializeSessionChange(async () => {
        if (stopped || pending.current || activeBackendProjectId() !== doc.id) return;
        const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(5000)]);
        const version = pushVersion;
        const previous = getEditingState(doc.id);
        const state = await readEditingState(doc.id, { signal });
        if (!stopped && !pending.current && activeBackendProjectId() === doc.id &&
            pushVersion === version && getEditingState(doc.id) === previous) {
          installEditingState(doc.id, state);
        }
      }).catch(() => {});
    };
    window.addEventListener("pageshow", onPageShow);
    return () => {
      stopped = true;
      controller.abort();
      unlisten();
      window.removeEventListener("pageshow", onPageShow);
    };
  }, [doc.id, ready, switching]);

  const run = async (operation: () => Promise<void>) => {
    if (pending.current) return;
    pending.current = true;
    setWorking(true);
    setError("");
    try {
      await operation();
    } catch (error) {
      setError(errorMessage(error));
    } finally {
      pending.current = false;
      setWorking(false);
    }
  };

  return {
    working,
    error,
    request: () => run(() => serializeSessionChange(async () => {
      if (activeBackendProjectId() !== doc.id) return;
      try {
        installEditingState(doc.id, await takeEditingOwnership(doc.id));
      } finally {
        creationClient(doc.id).restartSubscription();
      }
    })),
  };
}

export type EditSession = ReturnType<typeof useEditSession>;
