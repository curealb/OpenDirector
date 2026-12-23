import { createElement } from "react";
import { createRoot } from "react-dom/client";
import type { BackendModels, ConnectionSaveReceipt } from "../../apps/web/src/backend/models";
import type { ServiceModelConfig, ModelKind } from "../../apps/web/src/backend/rules";
import { ModelConnectionForm, type ConnectionFormState } from "../../apps/web/src/features/canvas/ModelConnectionForm";
import { I18nProvider } from "../../apps/web/src/i18n/I18nProvider";

const url = "http://127.0.0.1:12345/callback-fixture";

function row(kind: ModelKind, modelId: string, protocol: NonNullable<ServiceModelConfig["protocol"]>) {
  return {
    id: `${kind}-row`,
    kind,
    url,
    modelId,
    connectionType: "api",
    protocol,
    authMode: "none",
    proxyMode: "direct",
  } as ServiceModelConfig;
}

export function mountMergeCallbackFixture(element: HTMLElement) {
  const calls: unknown[] = [];
  const results: ConnectionSaveReceipt[] = [
    {
      providerId: "provider-fixture",
      saved: [row("agent", "chat-a", "openai")],
      rejected: [
        { kind: "video", code: "connection_entries_rejected" },
        { kind: "audio", code: "connection_entries_rejected" },
      ],
      kinds: ["agent", "video", "audio"],
    },
    {
      providerId: "provider-fixture",
      saved: [row("video", "video-a", "comfyui")],
      rejected: [],
      kinds: ["video"],
    },
    {
      providerId: "provider-fixture",
      saved: [row("audio", "audio-a", "openai")],
      rejected: [],
      kinds: ["audio"],
    },
  ];
  const catalog = {
    models: [],
    discoverConnectionModels: async ({ kinds }: { kinds: { kind: string; protocol: string }[] }) => ({
      results: kinds.map(({ kind, protocol }) => ({
        kind,
        protocol,
        error: null,
        models: [kind === "agent" ? "chat-a" : kind === "video" ? "video-a" : "audio-a"],
      })),
    }),
    saveConnection: async (body: unknown) => {
      calls.push(body);
      return results[calls.length - 1] ?? results[results.length - 1];
    },
  } as unknown as BackendModels;
  const kindState = (
    protocol: NonNullable<ServiceModelConfig["protocol"]>,
    model: string,
  ) => ({
    enabled: true,
    protocol,
    protocolChosen: true,
    serviceUrl: url,
    models: [model],
    selected: [model],
    autoSelected: [],
    modelOptions: {},
    discovered: [model],
    error: "",
    fetched: true,
    selectionInitialized: true,
  });
  const initialState: ConnectionFormState = {
    receipts: [],
    pending: {},
    draft: {
      url,
      apiKey: "",
      authMode: "none",
      connectionType: "api",
      proxyMode: "direct",
      capabilityAutoCheck: false,
    },
    kinds: {
      agent: kindState("openai", "chat-a"),
      video: kindState("comfyui", "video-a"),
      audio: kindState("openai", "audio-a"),
    },
  };
  const root = createRoot(element);
  root.render(createElement(I18nProvider, null, createElement(ModelConnectionForm, {
    catalog,
    initial: initialState.draft,
    initialState,
    onClose: () => {
      document.getElementById("fixture-closed")!.textContent = "closed";
    },
    onSaved: (receipt) => {
      document.getElementById("fixture-saved")!.textContent = JSON.stringify(receipt);
    },
  })));
  return {
    calls: () => calls,
    unmount: () => root.unmount(),
  };
}
