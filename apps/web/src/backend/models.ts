import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { errorMessage, json, request } from "./api.ts";
import { creationClient } from "./creationClient.ts";
import { useLocalModels } from "./localModels.ts";
import { chatRuntimeStatus, type AgentRuntime, type RuntimeInfo } from "./chat.ts";
import type {
  ModelConfig,
  ServiceModelConfig,
  ModelKind,
  VideoAdapter,
  VideoCapabilities,
} from "./rules.ts";
import {
  availabilityBatches,
  availabilityErrorSummary,
  availabilityModelKey,
  availabilityMatchesModel,
  currentAvailabilityForCatalog,
  failedAvailability,
  nextAvailabilityDelay,
  receiveAvailability,
  updateAvailabilityErrors,
  type ModelAvailability,
} from "./availability.ts";
import type { AvailabilityCatalog } from "../contracts/generated.ts";
import type { MessageKey } from "../i18n/types.ts";

export const MODEL_KINDS: readonly {
  id: Exclude<ModelKind, "vision">;
  labelKey: MessageKey;
  shortLabelKey: MessageKey;
}[] = [
  {
    id: "agent",
    labelKey: "models.category.agent",
    shortLabelKey: "models.category.agentShort",
  },
  {
    id: "image",
    labelKey: "models.category.image",
    shortLabelKey: "models.category.imageShort",
  },
  {
    id: "video",
    labelKey: "models.category.video",
    shortLabelKey: "models.category.videoShort",
  },
  {
    id: "audio",
    labelKey: "models.category.audio",
    shortLabelKey: "models.category.audioShort",
  },
];

export type ModelOptions = Pick<
  ModelConfigInput,
  "inputModalities" | "videoAdapter" | "videoCapabilities"
>;

export interface ModelConfigInput {
  nextLabsToken?: string;
  capabilityAutoCheck?: boolean | null;
  kind: ModelKind;
  url: string;
  modelId: string;
  apiKey: string;
  connectionType: "api" | "self_hosted";
  protocol: Exclude<ModelConfig["protocol"], null | "harness_cli">;
  authMode: "none" | "bearer";
  proxyMode?: "system" | "direct";
  inputModalities?: ModelConfig["inputModalities"];
  videoAdapter?: VideoAdapter;
  videoCapabilities?: VideoCapabilities | null;
}

export type ToolService =
  | { configId: string; url?: never; apiKey?: never }
  | { url: string; apiKey: string; configId?: never };

export type ToolModelConnection = ToolService & {
  capability: string;
  modelId: string;
};

export function discoverToolModels(capabilities: string[], service: ToolService) {
  return request<{ models: string[]; compatible: Record<string, string[]> }>(
    "/model-configs/discover-tool",
    json("POST", { capabilities, ...service }),
  );
}

export interface ToolModelPreset {
  capability: string;
  kind: "image" | "video";
  protocol: ModelConfigInput["protocol"];
  name: string;
  modelId: string;
  available: boolean;
  allowedSources: readonly Pick<ModelConfigInput, "kind" | "protocol">[];
}

export interface ModelStorageInput {
  accessKey: string;
  secretKey: string;
  bucket: string;
  region: string;
}

export interface ModelStorageState {
  bucket: string | null;
  region: string | null;
  configured: boolean;
}

export function readModelStorage(configId: string) {
  return request<ModelStorageState>(`/model-services/${configId}/storage`);
}

export function saveModelStorage(configId: string, value: ModelStorageInput) {
  return request<ModelStorageState>(
    `/model-services/${configId}/storage`,
    json("POST", value),
  );
}

export function discoverModels(value: ModelConfigInput, configId?: string) {
  return request<{ models: string[] }>(
    "/model-configs/discover",
    json("POST", { ...value, configId }),
  );
}

export type ConnectionKind = Exclude<ModelKind, "vision">;

export interface ConnectionDiscoveryRequest {
  url: string;
  apiKey: string;
  connectionType: "api" | "self_hosted";
  authMode: "none" | "bearer";
  proxyMode: "system" | "direct";
  kinds: { kind: ConnectionKind; protocol: NonNullable<ModelConfig["protocol"]> }[];
}

export interface ConnectionDiscoveryResult {
  kind: ConnectionKind;
  protocol: NonNullable<ModelConfig["protocol"]> | null;
  models: string[];
  error: { code: string; message: string } | null;
}

export function discoverConnectionModels(value: ConnectionDiscoveryRequest) {
  return request<{ results: ConnectionDiscoveryResult[] }>(
    "/model-configs/discover-many",
    json("POST", value),
  );
}

export interface ConnectionSaveRequest {
  url: string;
  apiKey: string;
  connectionType: "api" | "self_hosted";
  authMode: "none" | "bearer";
  proxyMode: "system" | "direct";
  capabilityAutoCheck?: boolean | null;
  providerId?: string;
  requestId?: string;
  previousRequestId?: string;
  entries: {
    kind: ConnectionKind;
    protocol: NonNullable<ModelConfig["protocol"]>;
    modelIds: string[];
    modelOptions?: Record<string, ModelOptions>;
  }[];
}

export interface ConnectionSaveReceipt {
  providerId: string;
  saved: ServiceModelConfig[];
  rejected: { kind: ConnectionKind; code: string; message?: string }[];
  kinds: ConnectionKind[];
}

export function testAgentModel(value: ModelConfigInput, configId?: string) {
  return request<{ elapsedMs: number }>(
    "/model-configs/test-agent",
    json("POST", { ...value, configId }),
  );
}

export function readModelCapabilities(
  value: ModelConfigInput,
  configId: string | undefined,
  source: "preset" | "service",
) {
  return request<{ videoCapabilities: VideoCapabilities | null }>(
    "/model-configs/capabilities",
    json("POST", { ...value, configId, source }),
  );
}

export interface GeneralSettings {
  removeWatermark: boolean;
  generatedVideoMaxMiB: number;
}

export type HarnessRuntime = Exclude<AgentRuntime, "default">;
export type HarnessCapability = "agent" | "image" | "video" | "audio";
export interface HarnessCapabilitiesInput {
  runtime: HarnessRuntime;
  capabilities: HarnessCapability[];
}
export interface HarnessConnection extends HarnessCapabilitiesInput {
  verified: HarnessCapability[];
}
interface HarnessGenerationCatalog {
  adapters: Record<HarnessRuntime, HarnessCapability[]>;
  connections: HarnessConnection[];
  models: (ModelConfig & { connectionType: "harness" })[];
  modelUnavailable?: boolean;
}

export function checkDraftAvailability(
  value: ModelConfigInput,
  configId?: string,
) {
  return request<ModelAvailability>(
    "/model-configs/availability/check",
    json("POST", { ...value, configId }),
  ).then((value) => receiveAvailability(value));
}

/** Saved configurations remain distinct from disposable capability observations. */
export function useBackendModels(projectId: string) {
  const [models, setModels] = useState<ServiceModelConfig[]>([]);
  const modelsRef = useRef<ServiceModelConfig[]>([]);
  const epoch = useRef(0);
  const latestRefresh = useRef(0);
  const querySequence = useRef(0);
  const latestQuery = useRef(new Map<string, number>());
  const alive = useRef(true);
  const [availabilityRevision, setAvailabilityRevision] = useState(0);
  const [availabilityErrors, setAvailabilityErrors] = useState<
    Readonly<Record<string, string>>
  >({});
  const availabilityError = availabilityErrorSummary(availabilityErrors);
  const [checkingIds, setCheckingIds] = useState<ReadonlySet<string>>(
    new Set(),
  );
  const [settings, setSettings] = useState<GeneralSettings | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [connected, setConnected] = useState(false);
  const harnessSequence = useRef(0);
  const [harnessVerification, setHarnessVerification] = useState<{
    runtime: HarnessRuntime; kind: HarnessCapability;
  } | null>(null);
  const [assistantRuntime, setAssistantRuntime] = useState<{ projectId: string; runtime: AgentRuntime; model: string | null } | null>(null);
  const reportAssistantRuntime = useCallback((id: string, runtime: AgentRuntime | null, model?: string | null) => {
    const client = creationClient(id);
    client.activeHarness = runtime;
    const selected = model && model !== "default" ? model : null;
    client.activeHarnessModel = selected;
    setAssistantRuntime(current => {
      if (!runtime) return current?.projectId === id ? null : current;
      return current?.projectId === id && current.runtime === runtime && current.model === selected
        ? current : { projectId: id, runtime, model: selected };
    });
  }, []);
  const selection = assistantRuntime?.projectId === projectId ? assistantRuntime : null;
  const runtime = selection?.runtime ?? null;
  const selectedModel = selection?.model ?? null;
  const activeHarness = runtime && runtime !== "default" ? runtime : null;
  const [harnessCheck, setHarnessCheck] = useState<{
    projectId: string; runtime: HarnessRuntime; attempt: number; status: RuntimeInfo["status"];
  } | null>(null);
  const [harnessAttempt, setHarnessAttempt] = useState(0);
  const refreshActiveHarness = () => setHarnessAttempt(attempt => attempt + 1);
  useEffect(() => {
    if (!activeHarness) return;
    const abort = new AbortController();
    const record = (status: RuntimeInfo["status"]) => {
      if (!abort.signal.aborted) setHarnessCheck({ projectId, runtime: activeHarness, attempt: harnessAttempt, status });
    };
    void chatRuntimeStatus(projectId, activeHarness, abort.signal, true)
      .then(status => record(status.available ? status.status : "not_installed"))
      .catch(() => record("unknown"));
    return () => abort.abort();
  }, [activeHarness, projectId, harnessAttempt]);
  const activeHarnessStatus = !activeHarness ? null :
    harnessCheck?.projectId === projectId && harnessCheck.runtime === activeHarness && harnessCheck.attempt === harnessAttempt
      ? harnessCheck.status : "checking";
  const harnessScope = useMemo(() => activeHarness && activeHarnessStatus === "ready"
    ? { projectId, runtime: activeHarness, attempt: harnessAttempt, model: selectedModel } : null,
  [projectId, activeHarness, activeHarnessStatus, harnessAttempt, selectedModel]);
  const currentHarnessScope = useRef(harnessScope);
  const [harnessState, setHarnessState] = useState<{
    scope: NonNullable<typeof harnessScope>; catalog?: HarnessGenerationCatalog; error?: string;
  } | null>(null);
  const matchingHarness = harnessState?.scope === harnessScope ? harnessState : null;
  const harnessCatalog = matchingHarness?.catalog ?? null;
  const harnessError = matchingHarness?.error ?? "";
  const verifyingKind = harnessVerification?.runtime === activeHarness ? harnessVerification.kind : null;
  const harnessChecking = activeHarnessStatus === "checking" || Boolean(harnessScope && !matchingHarness) ||
    verifyingKind === "image";
  const generationModels = useMemo(() => {
    const sources = harnessCatalog?.models.filter(model =>
      model.url === `harness://${activeHarness}` && model.kind !== verifyingKind) ?? [];
    return [...models, ...sources];
  }, [models, harnessCatalog, activeHarness, verifyingKind]);
  const refreshHarness = useCallback(async () => {
    if (!harnessScope || currentHarnessScope.current !== harnessScope) return;
    const sequence = ++harnessSequence.current;
    setHarnessState(null);
    try {
      const params = new URLSearchParams({ runtime: harnessScope.runtime });
      if (harnessScope.model) params.set("model_id", harnessScope.model);
      const catalog = await request<HarnessGenerationCatalog>(`/harness-generation?${params}`);
      if (alive.current && sequence === harnessSequence.current) {
        setHarnessState({ scope: harnessScope, catalog });
      }
    } catch (failure) {
      if (alive.current && sequence === harnessSequence.current) {
        setHarnessState({ scope: harnessScope, error: errorMessage(failure) });
      }
    }
  }, [harnessScope]);
  const updateHarness = useCallback(async (runtime: HarnessRuntime, path: string, init: RequestInit) => {
    if (!harnessScope || harnessScope.runtime !== runtime || currentHarnessScope.current !== harnessScope) return;
    const sequence = ++harnessSequence.current;
    const catalog = await request<HarnessGenerationCatalog>(`/harness-generation${path}`, init);
    if (alive.current && sequence === harnessSequence.current) {
      if (harnessScope.model) await refreshHarness();
      else setHarnessState({ scope: harnessScope, catalog });
    }
  }, [harnessScope, refreshHarness]);
  const saveHarnessCapabilities = (value: HarnessCapabilitiesInput) => updateHarness(value.runtime, "", json("PUT", value));
  const verifyHarnessCapability = async (runtime: HarnessRuntime, kind: HarnessCapability, force: boolean) => {
    const verification = { runtime, kind };
    setHarnessVerification(verification);
    try {
      await updateHarness(runtime, "/verify", json("POST", {
        runtime, kind, force, modelId: harnessScope?.model ?? undefined,
      }));
    } catch (failure) {
      await refreshHarness();
      throw failure;
    } finally {
      setHarnessVerification(current => current === verification ? null : current);
    }
  };
  useEffect(() => {
    currentHarnessScope.current = harnessScope;
    harnessSequence.current += 1;
    if (connected) void refreshHarness();
  }, [connected, harnessScope, refreshHarness]);
  const storeModels = useCallback((next: ServiceModelConfig[]) => {
    if (!alive.current) return;
    modelsRef.current = next;
    setModels(next);
    setAvailabilityRevision((value) => value + 1);
  }, []);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      epoch.current += 1;
    };
  }, []);
  const refresh = useCallback(async () => {
    const initialEpoch = ++epoch.current;
    latestRefresh.current = initialEpoch;
    setLoading(true);
    try {
      const [list, general] = await Promise.all([
        request<ServiceModelConfig[]>("/model-configs").then((list) => {
          list.forEach((model) => {
            if (model.availability) receiveAvailability(model.availability);
          });
          return list;
        }),
        request<GeneralSettings>("/settings"),
      ]);
      if (!alive.current || initialEpoch !== epoch.current) return;
      storeModels(list);
      setSettings(general);
      setConnected(true);
      setError("");
    } catch (failure) {
      if (!alive.current || initialEpoch !== epoch.current) return;
      setConnected(false);
      setError(errorMessage(failure));
    } finally {
      if (alive.current && initialEpoch === latestRefresh.current) setLoading(false);
    }
  }, [storeModels]);
  const refreshAvailability = useCallback(
    async (ids: readonly string[], manual = false) => {
      if (!ids.length) return;
      const serial = ++querySequence.current;
      const initialEpoch = epoch.current;
      const initial = new Map(
        modelsRef.current
          .filter((model) => ids.includes(model.id))
          .map((model) => [
            model.id,
            {
              key: availabilityModelKey(model),
              identity: model.availability?.identity,
            },
          ]),
      );
      if (!initial.size) return;
      initial.forEach((_, id) => latestQuery.current.set(id, serial));
      setCheckingIds((current) => new Set([...current, ...initial.keys()]));
      try {
        const result = await request<AvailabilityCatalog>(
          "/model-configs/availability",
          json("POST", { configIds: [...initial.keys()], manual }),
        );
        result.models.forEach((value) => receiveAvailability(value));
        if (!alive.current || epoch.current !== initialEpoch) return;
        const received = new Map(
          result.models.map((item) => [item.configId, item]),
        );
        const clearedIds = [...initial.keys()].filter(
          (id) => latestQuery.current.get(id) === serial,
        );
        setAvailabilityErrors((current) =>
          updateAvailabilityErrors(current, clearedIds, null),
        );
        const identityChanged = modelsRef.current.some((model) => {
          const expected = initial.get(model.id);
          const observation = received.get(model.id);
          return (
            expected?.key === availabilityModelKey(model) &&
            latestQuery.current.get(model.id) === serial &&
            observation &&
            !availabilityMatchesModel(model, observation, expected.identity)
          );
        });
        if (identityChanged) {
          // A restart or an external credential edit invalidates the captured
          // identity. Only a fresh catalogue can establish the current config;
          // never install the mismatched observation directly.
          storeModels(
            modelsRef.current.map((model) => ({
              ...model,
              availability: undefined,
            })),
          );
          await refresh();
          return;
        }
        storeModels(
          modelsRef.current.map((model) => {
            const observation = received.get(model.id);
            const expected = initial.get(model.id);
            return expected?.key === availabilityModelKey(model) &&
              latestQuery.current.get(model.id) === serial &&
              observation &&
              availabilityMatchesModel(model, observation, expected.identity)
              ? { ...model, availability: observation }
              : model;
          }),
        );
      } catch (failure) {
        if (!alive.current || epoch.current !== initialEpoch) return;
        // An unsuccessful check cannot keep an earlier denial active.
        storeModels(
          modelsRef.current.map((model) =>
            initial.get(model.id)?.key === availabilityModelKey(model) &&
            latestQuery.current.get(model.id) === serial
              ? {
                  ...model,
                  availability: model.availability
                    ? failedAvailability(model.availability)
                    : undefined,
                }
              : model,
          ),
        );
        const failedIds = [...initial.keys()].filter(
          (id) => latestQuery.current.get(id) === serial,
        );
        setAvailabilityErrors((current) =>
          updateAvailabilityErrors(current, failedIds, errorMessage(failure)),
        );
      } finally {
        if (alive.current)
          setCheckingIds(
            (current) =>
              new Set(
                [...current].filter(
                  (id) =>
                    !initial.has(id) || latestQuery.current.get(id) !== serial,
                ),
              ),
          );
      }
    },
    [refresh, storeModels],
  );
  useEffect(() => {
    void refresh();
  }, [refresh]);
  useEffect(() => {
    const delay = nextAvailabilityDelay(models);
    if (delay === null) return;
    const timer = setTimeout(
      () => {
        storeModels(
          modelsRef.current.map((model) =>
            model.availability
              ? {
                  ...model,
                  availability: currentAvailabilityForCatalog(model.availability),
                }
              : model,
          ),
        );
      },
      Math.max(1, delay + 1),
    );
    return () => clearTimeout(timer);
  }, [models, storeModels]);
  const afterSave = async (saved: ModelConfig[]) => {
    await refresh();
    void refreshAvailability(saved.map((model) => model.id));
  };
  const save = async (value: ModelConfigInput, id?: string) => {
    epoch.current += 1;
    const saved = await request<ServiceModelConfig>(
      `/model-configs${id ? `/${id}` : ""}`,
      json(id ? "PATCH" : "POST", value),
    );
    await afterSave([saved]);
  };
  const saveConnection = async (value: ConnectionSaveRequest) => {
    epoch.current += 1;
    const receipt = await request<ConnectionSaveReceipt>(
      "/model-configs/connections",
      json("POST", value),
    );
    await refresh();
    for (const batch of availabilityBatches(receipt.saved.map((model) => model.id)))
      void refreshAvailability(batch);
    return receipt;
  };

  const saveMany = async (
    value: ModelConfigInput,
    modelIds: string[],
    id?: string,
    modelOptions: Record<string, ModelOptions> = {},
    storage: ModelStorageInput | null = null,
    appendOnly = false,
  ) => {
    epoch.current += 1;
    const saved = await request<ServiceModelConfig[]>(
      "/model-configs/batch",
      json("POST", { ...value, modelIds, modelOptions, configId: id, storage, appendOnly }),
    );
    await afterSave(saved);
    return saved;
  };
  const connect = async (rows: readonly ToolModelConnection[]) => {
    epoch.current += 1;
    const saved: ModelConfig[] = [];
    const failures = new Map<string, string>();
    for (const row of rows) {
      try {
        saved.push(await request<ModelConfig>("/model-configs/connect-tool", json("POST", row)));
      } catch (error) {
        failures.set(row.capability, errorMessage(error));
      }
    }
    if (saved.length) await afterSave(saved);
    return failures;
  };
  const removeService = async (id: string) => {
    epoch.current += 1;
    await request(`/model-services/${id}`, { method: "DELETE" });
    await refresh();
  };
  const remove = async (id: string) => {
    epoch.current += 1;
    await request(`/model-configs/${id}`, { method: "DELETE" });
    storeModels(modelsRef.current.filter((item) => item.id !== id));
  };
  const updateSettings = async (patch: Partial<GeneralSettings>) => {
    try {
      setSettings(
        await request<GeneralSettings>("/settings", json("PATCH", patch)),
      );
    } catch (failure) {
      setSettings(null);
      try {
        setSettings(await request<GeneralSettings>("/settings"));
      } catch {
        /* A later refresh reconciles the save. */
      }
      throw failure;
    }
  };
  const localModels = useLocalModels(refresh);
  return {
    localModels,
    models,
    generationModels,
    harnessCatalog,
    harnessChecking,
    harnessError,
    refreshHarness,
    activeHarness,
    activeHarnessStatus,
    reportAssistantRuntime,
    refreshActiveHarness,
    saveHarnessCapabilities,
    verifyHarnessCapability,
    harnessVerification,
    settings,
    error,
    connected,
    loading,
    refresh,
    save,
    saveMany,
    connect,
    saveConnection,
    discoverConnectionModels,
    remove,
    removeService,
    updateSettings,
    availabilityRevision,
    availabilityError,
    availabilityErrors,
    checkingIds,
    refreshAvailability,
  };
}

export type BackendModels = ReturnType<typeof useBackendModels>;
