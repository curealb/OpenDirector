import { useEffect, useId, useImperativeHandle, useRef, useState, type FormEvent, type Ref } from "react";
import { ApiError, errorMessage } from "../../backend/api.ts";
import {
  MODEL_KINDS,
  type BackendModels,
  type ConnectionKind,
  type ConnectionSaveReceipt,
  type ConnectionSaveRequest,
  type ModelOptions,
} from "../../backend/models.ts";
import type { ModelConfig, ModelKind, ServiceModelConfig } from "../../backend/rules.ts";
import { useT } from "../../i18n/I18nProvider";
import type { MessageKey } from "../../i18n/types";
import { CanvasIcon } from "./CanvasIcon";
import { PROTOCOL_OPTIONS, protocolLabel } from "./modelProtocols";
import {
  PROVIDER_PRESETS,
  presetMatchesUrl,
  presetProtocol,
  protocolServiceUrl,
  randomModelChoice,
  servicePreset,
} from "../providers/providerPresets";

type Protocol = NonNullable<ServiceModelConfig["protocol"]>;
type KindState = {
  enabled: boolean;
  protocol: Protocol;
  protocolChosen: boolean;
  serviceUrl: string;
  models: string[];
  selected: string[];
  autoSelected: string[];
  modelOptions: Record<string, ModelOptions>;
  discovered: string[];
  manualModels: string[];
  error: string;
  fetched: boolean;
  selectionInitialized: boolean;
};
export type ConnectionKindDraft = {
  enabled: boolean;
  protocol?: Protocol;
  protocolChosen?: boolean;
  models?: string[];
  selected?: string[];
  autoSelected?: string[];
  modelOptions?: Record<string, ModelOptions>;
  discovered?: string[];
  manualModels?: string[];
  fetched?: boolean;
  selectionInitialized?: boolean;
};
export type ConnectionSaveAttempt = {
  url: string;
  receipt: ConnectionSaveReceipt;
};
export type ConnectionFormState = {
  receipts: ConnectionSaveAttempt[];
  pending: Partial<Record<ConnectionKind, string>>;
  draft?: ConnectionDraft;
  kinds?: Partial<Record<ConnectionKind, ConnectionKindDraft>>;
};
export type ConnectionDraft = {
  url?: string;
  apiKey?: string;
  connectionType?: "api" | "self_hosted";
  authMode?: "none" | "bearer";
  proxyMode?: "system" | "direct";
  capabilityAutoCheck?: boolean;
};
export type ConnectionFormStatus = {
  selectedCount: number;
  locked: boolean;
  rejectedCount: number;
};
export interface ModelConnectionHandle {
  discover: () => Promise<void>;
  save: () => Promise<void>;
}

const REJECT_REASONS: Record<string, MessageKey> = {
  invalid_input: "models.connection.rejectReason.invalidInput",
  connection_entry_invalid: "models.connection.rejectReason.invalidInput",
  connection_entries_rejected: "models.connection.rejectReason.invalidInput",
  connection_request_conflict: "models.connection.rejectReason.invalidInput",
  bigmodel_video_model: "models.connection.rejectReason.invalidInput",
  bigmodel_video_output: "models.connection.rejectReason.invalidInput",
  openrouter_model: "models.connection.rejectReason.invalidInput",
  openrouter_output: "models.connection.rejectReason.invalidInput",
  kling_model: "models.connection.rejectReason.invalidInput",
  kling_mode: "models.connection.rejectReason.invalidInput",
  kling_aspect: "models.connection.rejectReason.invalidInput",
  kling_prompt: "models.connection.rejectReason.invalidInput",
  kling_output: "models.connection.rejectReason.invalidInput",
  higgsfield_model: "models.connection.rejectReason.invalidInput",
  higgsfield_mode: "models.connection.rejectReason.invalidInput",
  higgsfield_parameters: "models.connection.rejectReason.invalidInput",
  higgsfield_output: "models.connection.rejectReason.invalidInput",
  minimax_speech_model: "models.connection.rejectReason.invalidInput",
  bailian_connection: "models.connection.rejectReason.bailianConnection",
  bailian_model: "models.connection.rejectReason.bailianModel",
  bailian_image_prompt: "models.connection.rejectReason.bailianImagePrompt",
  bailian_image_reference: "models.connection.rejectReason.bailianImageReference",
  bailian_speech_text: "models.connection.rejectReason.bailianSpeechText",
  bailian_speech_voice: "models.connection.rejectReason.bailianSpeechVoice",
  bailian_speech_reference: "models.connection.rejectReason.bailianSpeechReference",
  model_storage_invalid: "models.connection.rejectReason.invalidInput",
  model_storage_incomplete: "models.connection.rejectReason.invalidInput",
  not_found: "models.connection.rejectReason.notFound",
  request_failed: "models.connection.rejectReason.requestFailed",
  model_list_http_error: "models.connection.rejectReason.serviceRejected",
};
const DISCOVERY_REASONS: Record<string, MessageKey> = {
  not_found: "models.connection.discoveryNotFound",
  model_list_http_error: "models.connection.discoveryRejected",
};

function supportedProtocol(
  kind: ConnectionKind,
  protocol: ModelConfig["protocol"] | undefined,
): Protocol | undefined {
  return PROTOCOL_OPTIONS[kind].find(([value]) => value === protocol)?.[0];
}

function supportedMatch(
  kind: ConnectionKind,
  models: ModelConfig[],
  url: string,
): { protocol: Protocol; url: string } | undefined {
  const match = servicePreset(models, kind, url);
  const protocol = supportedProtocol(kind, match?.protocol);
  return match && protocol ? { protocol, url: match.url } : undefined;
}

function defaultProtocol(kind: ConnectionKind, connectionType: "api" | "self_hosted"): Protocol {
  return kind === "video" && connectionType === "self_hosted"
    ? "vllm_omni" : PROTOCOL_OPTIONS[kind][0][0];
}

function rematch(
  state: KindState,
  kind: ConnectionKind,
  models: ModelConfig[],
  url: string,
  connectionType: "api" | "self_hosted",
): KindState {
  if (state.protocolChosen) {
    const serviceUrl = protocolServiceUrl(kind, state.protocol, url) ?? url;
    return serviceUrl === state.serviceUrl
      ? state
      : { ...state, serviceUrl, selectionInitialized: false };
  }
  const match = supportedMatch(kind, models, url);
  const protocol = match?.protocol ?? defaultProtocol(kind, connectionType);
  const serviceUrl = match?.url ?? url;
  return protocol === state.protocol && serviceUrl === state.serviceUrl
    ? state
    : { ...state, protocol, serviceUrl, selectionInitialized: false };
}

function presetModels(kind: ConnectionKind, state: KindState): readonly string[] {
  const normalized = state.serviceUrl.replace(/\/+$/, "");
  return (
    PROVIDER_PRESETS.find(
      (preset) =>
        preset.kinds.includes(kind) &&
        presetProtocol(preset, kind) === state.protocol &&
        presetMatchesUrl(preset, normalized),
    )?.modelsByKind?.[kind] ?? []
  );
}

function mergeReceipts(
  items: { url: string; receipt: ConnectionSaveReceipt }[],
): ConnectionSaveReceipt | null {
  if (!items.length) return null;
  return {
    providerId: items[0].receipt.providerId,
    saved: items.flatMap((item) => item.receipt.saved),
    rejected: items.flatMap((item) => item.receipt.rejected),
    kinds: [...new Set(items.flatMap((item) => item.receipt.kinds))],
  };
}

function mergeAttemptReceipt(
  previous: ConnectionSaveReceipt,
  result: ConnectionSaveReceipt,
  resent: ReadonlySet<ModelKind>,
): ConnectionSaveReceipt {
  return {
    providerId: result.providerId,
    saved: [
      ...previous.saved.filter((row) => !resent.has(row.kind)),
      ...result.saved,
    ],
    rejected: [
      ...previous.rejected.filter((entry) => !resent.has(entry.kind)),
      ...result.rejected,
    ],
    kinds: [
      ...new Set([
        ...previous.kinds.filter((kind) => !resent.has(kind)),
        ...result.kinds,
      ]),
    ],
  };
}

function kindDrafts(kinds: Record<ConnectionKind, KindState>): Partial<Record<ConnectionKind, ConnectionKindDraft>> {
  const drafts: Partial<Record<ConnectionKind, ConnectionKindDraft>> = {};
  for (const { id } of MODEL_KINDS) {
    const state = kinds[id];
    drafts[id] = {
      enabled: state.enabled,
      protocol: state.protocol,
      protocolChosen: state.protocolChosen,
      models: [...state.models],
      selected: [...state.selected],
      autoSelected: [...state.autoSelected],
      modelOptions: Object.fromEntries(
        Object.entries(state.modelOptions).map(([modelId, options]) => [modelId, { ...options }]),
      ),
      discovered: [...state.discovered],
      manualModels: [...state.manualModels],
      fetched: state.fetched,
      selectionInitialized: state.selectionInitialized,
    };
  }
  return drafts;
}

function initialKindStates(
  draft: Partial<Record<ConnectionKind, ConnectionKindDraft>> | undefined,
  url: string,
  models: ModelConfig[],
  connectionType: "api" | "self_hosted",
): Record<ConnectionKind, KindState> {
  const state = {} as Record<ConnectionKind, KindState>;
  for (const { id } of MODEL_KINDS) {
    const value = draft?.[id];
    const protocolChosen = Boolean(value?.protocolChosen && value.protocol);
    const match = protocolChosen ? undefined : supportedMatch(id, models, url);
    const protocol = protocolChosen
      ? value!.protocol!
      : match?.protocol ?? value?.protocol ?? defaultProtocol(id, connectionType);
    state[id] = {
      enabled: value?.enabled ?? (!draft && id === "agent"),
      protocol,
      protocolChosen,
      serviceUrl: protocolChosen
        ? (protocolServiceUrl(id, protocol, url) ?? url)
        : (match?.url ?? url),
      models: value?.models ?? [],
      selected: value?.selected ?? [],
      autoSelected: value?.autoSelected ?? [],
      modelOptions: value?.modelOptions ?? {},
      discovered: value?.discovered ?? value?.models ?? [],
      manualModels: value?.manualModels ?? [],
      error: "",
      fetched: value?.fetched ?? Boolean(value?.models?.length),
      selectionInitialized: value?.selectionInitialized ?? Boolean(value?.selected?.length),
    };
  }
  return state;
}

export function ModelConnectionForm({
  catalog,
  onClose,
  onSaved,
  initial,
  initialKinds,
  initialState,
  onStateChange,
  singleDiscoverySelection,
  embedded,
  connection,
  onStatus,
  controlRef,
}: {
  catalog: BackendModels;
  onClose: () => void;
  onSaved?: (receipt: ConnectionSaveReceipt) => void;
  initial?: ConnectionDraft;
  initialKinds?: Partial<Record<ConnectionKind, ConnectionKindDraft>>;
  initialState?: ConnectionFormState;
  onStateChange?: (state: ConnectionFormState) => void;
  singleDiscoverySelection?: boolean;
  embedded?: boolean;
  connection?: ConnectionDraft;
  onStatus?: (status: ConnectionFormStatus) => void;
  controlRef?: Ref<ModelConnectionHandle>;
}) {
  const t = useT();
  const fieldId = useId();
  const startDraft = { ...initial, ...(initialState?.draft ?? {}) };
  const startUrl = startDraft?.url ?? "";
  const [url, setUrl] = useState(startUrl);
  const [apiKey, setApiKey] = useState(startDraft?.apiKey ?? "");
  const [showKey, setShowKey] = useState(false);
  const [manualOpen, setManualOpen] = useState<ConnectionKind | null>(null);
  const [manualModelId, setManualModelId] = useState("");
  const [manualModelError, setManualModelError] = useState<MessageKey | "">("");
  const [authMode, setAuthMode] = useState<"none" | "bearer">(startDraft?.authMode ?? "bearer");
  const [connectionType, setConnectionType] = useState<"api" | "self_hosted">(startDraft?.connectionType ?? "api");
  const [proxyMode, setProxyMode] = useState<"system" | "direct">(startDraft?.proxyMode ?? "direct");
  const [capabilityAutoCheck, setCapabilityAutoCheck] = useState(startDraft?.capabilityAutoCheck ?? true);
  const [kinds, setKinds] = useState(() =>
    initialKindStates(initialState?.kinds ?? initialKinds, startUrl, catalog.models, connectionType),
  );
  const [discovering, setDiscovering] = useState(false);
  const [discoveryError, setDiscoveryError] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [receipts, setReceipts] = useState<ConnectionSaveAttempt[]>(
    initialState?.receipts ?? [],
  );
  const [pending, setPending] = useState<Partial<Record<ConnectionKind, string>>>(
    initialState?.pending ?? {},
  );
  const discoverySeq = useRef<Partial<Record<ConnectionKind, number>>>({});
  const saveRequests = useRef(new Map<string, { signature: string; request: ConnectionSaveRequest }>());
  const receipt = mergeReceipts(receipts);
  const enabled = (Object.keys(kinds) as ConnectionKind[]).filter((kind) => kinds[kind].enabled);
  const retrying = new Set<ConnectionKind>([
    ...(receipt?.rejected.map((item) => item.kind) ?? []),
    ...(Object.keys(pending) as ConnectionKind[]),
  ]);
  const pendingRejected = (Object.keys(pending) as ConnectionKind[])
    .map((kind) => ({ kind, code: pending[kind]! }))
    .sort((left, right) =>
      MODEL_KINDS.findIndex((spec) => spec.id === left.kind)
      - MODEL_KINDS.findIndex((spec) => spec.id === right.kind));
  const rejected = [
    ...(receipt?.rejected ?? []).filter((item) => !(item.kind in pending)),
    ...pendingRejected,
  ];
  const selectedCount = enabled
    .filter((kind) => !retrying.size || retrying.has(kind))
    .reduce((total, kind) => total + kinds[kind].selected.length, 0);
  const locked = busy || discovering;
  const currentUrl = embedded ? connection?.url ?? "" : url;
  const currentApiKey = embedded ? connection?.apiKey ?? "" : apiKey;
  const currentAuthMode = embedded ? connection?.authMode ?? "bearer" : authMode;
  const currentConnectionType = embedded
    ? connection?.connectionType ?? "api"
    : connectionType;
  const currentProxyMode = embedded
    ? connection?.proxyMode ?? "direct"
    : proxyMode;
  const currentCapabilityAutoCheck = embedded
    ? connection?.capabilityAutoCheck ?? currentConnectionType === "self_hosted"
    : capabilityAutoCheck;
  const onStatusRef = useRef(onStatus);
  onStatusRef.current = onStatus;
  useEffect(() => {
    onStatusRef.current?.({
      selectedCount,
      locked,
      rejectedCount: rejected.length,
    });
  }, [selectedCount, locked, rejected.length]);
  const currentState = (
    nextReceipts: ConnectionSaveAttempt[] = receipts,
    nextPending: Partial<Record<ConnectionKind, string>> = pending,
  ): ConnectionFormState => ({
    receipts: nextReceipts,
    pending: nextPending,
    draft: { url, apiKey, authMode, connectionType, proxyMode, capabilityAutoCheck },
    kinds: kindDrafts(kinds),
  });
  const update = (kind: ConnectionKind, patch: Partial<KindState>) =>
    setKinds((current) => ({ ...current, [kind]: { ...current[kind], ...patch } }));
  const clearAttempts = () => {
    setReceipts([]);
    setPending({});
  };
  const resetDiscovery = (nextUrl: string = url) => {
    for (const kind of Object.keys(kinds) as ConnectionKind[])
      discoverySeq.current[kind] = (discoverySeq.current[kind] ?? 0) + 1;
    setKinds((current) => {
      const next = {} as Record<ConnectionKind, KindState>;
      for (const kind of Object.keys(current) as ConnectionKind[]) {
        const state = rematch(current[kind], kind, catalog.models, nextUrl, currentConnectionType);
        if (!singleDiscoverySelection) {
          next[kind] = {
            ...state, models: [], selected: [], autoSelected: [], discovered: [],
            manualModels: [], error: "", fetched: false, selectionInitialized: false,
          };
          continue;
        }
        const declared = presetModels(kind, state);
        const kept = current[kind].selected.filter((id) => declared.includes(id));
        const picked = kept.length > 0
          ? kept
          : (() => {
              const one = randomModelChoice(declared);
              return one ? [one] : [];
            })();
        next[kind] = {
          ...state,
          models: [...declared],
          selected: picked,
          autoSelected: [],
          modelOptions: {},
          discovered: [],
          manualModels: [],
          error: "",
          fetched: declared.length > 0,
          selectionInitialized: picked.length > 0,
        };
      }
      return next;
    });
  };
  const addManualModel = (kind: ConnectionKind) => {
    const id = manualModelId.trim();
    if (!id || id.length > 200 || /[\x00-\x1f]/.test(id)) {
      setManualModelError("generation.picker.invalidId");
      return;
    }
    const state = kinds[kind];
    if (state.selected.includes(id)) {
      setManualModelError("generation.picker.duplicate");
      return;
    }
    update(kind, {
      models: state.models.includes(id) ? state.models : [...state.models, id],
      selected: [...state.selected, id],
      manualModels: state.manualModels.includes(id)
        ? state.manualModels
        : [...state.manualModels, id],
    });
    setManualModelId("");
    setManualModelError("");
    setManualOpen(null);
  };

  const embeddedIdentityKey = embedded
    ? JSON.stringify([
        connection?.url ?? "",
        connection?.apiKey ?? "",
        connection?.authMode ?? "bearer",
        connection?.connectionType ?? "api",
      ])
    : null;
  const embeddedProxyMode = embedded ? connection?.proxyMode ?? "direct" : null;
  const embeddedFirstRender = useRef(true);
  useEffect(() => {
    if (!embedded) return;
    if (embeddedFirstRender.current) {
      embeddedFirstRender.current = false;
      return;
    }
    resetDiscovery(connection?.url ?? "");
    clearAttempts();
  }, [embeddedIdentityKey]);
  const embeddedProxyReady = useRef(false);
  useEffect(() => {
    if (!embedded) return;
    if (!embeddedProxyReady.current) {
      embeddedProxyReady.current = true;
      return;
    }
    for (const kind of MODEL_KINDS) {
      discoverySeq.current[kind.id] = (discoverySeq.current[kind.id] ?? 0) + 1;
    }
  }, [embeddedProxyMode]);

  const discover = async (
    targets: readonly ConnectionKind[] = enabled,
    source: Record<ConnectionKind, KindState> = kinds,
    quiet = false,
  ) => {
    const requested = targets.filter((kind) => source[kind].enabled);
    if (!requested.length || busy || discovering) return;
    if (quiet && currentAuthMode === "bearer" && !currentApiKey.trim()) return;
    const groups = new Map<string, ConnectionKind[]>();
    for (const kind of requested) {
      const target = source[kind].serviceUrl;
      if (!target) continue;
      groups.set(target, [...(groups.get(target) ?? []), kind]);
    }
    if (!groups.size) return;
    const sequences = {} as Partial<Record<ConnectionKind, number>>;
    for (const kind of requested) {
      sequences[kind] = (discoverySeq.current[kind] ?? 0) + 1;
    }
    discoverySeq.current = { ...discoverySeq.current, ...sequences };
    if (!quiet) {
      setDiscovering(true);
      setDiscoveryError("");
      setError("");
    }
    try {
      const batches = await Promise.all(
        [...groups].map(async ([target, kindsInGroup]) => {
          try {
            const { results } = await catalog.discoverConnectionModels({
              url: target,
              apiKey: currentAuthMode === "none" ? "" : currentApiKey,
              connectionType: currentConnectionType,
              authMode: currentAuthMode,
              proxyMode: currentProxyMode,
              kinds: kindsInGroup.map((kind) => ({ kind, protocol: source[kind].protocol })),
            });
            return results;
          } catch {
            return kindsInGroup.map((kind) => ({
              kind,
              protocol: source[kind].protocol,
              models: [],
              error: { code: "request_failed", message: "" },
            }));
          }
        }),
      );
      const results = batches.flat();
      setKinds((current) => {
        const next = { ...current };
        for (const result of results) {
          if (sequences[result.kind] !== discoverySeq.current[result.kind]) continue;
          const state = next[result.kind];
          if (!state) continue;
          if (result.error) {
            next[result.kind] = {
              ...state,
              error: result.error.code,
              fetched: false,
            };
            continue;
          }
          const declared = presetModels(result.kind, state);
          const models = [...new Set([...declared, ...result.models, ...state.manualModels])];
          const discovered = [...new Set(result.models)];
          const previousAuto = new Set(state.autoSelected);
          const explicit = state.selected.filter(
            (id) => !previousAuto.has(id) && models.includes(id),
          );
          const keptAuto = state.autoSelected.filter((id) => discovered.includes(id));
          const initialAuto = (() => {
            if (state.selectionInitialized) return [];
            if (!singleDiscoverySelection) return discovered;
            if (explicit.length > 0) return [];
            const picked = randomModelChoice(discovered);
            return picked ? [picked] : [];
          })();
          const autoSelected = [...new Set([...keptAuto, ...initialAuto])];
          const selected = [...new Set([...explicit, ...autoSelected])];
          next[result.kind] = {
            ...state,
            models,
            selected,
            autoSelected,
            discovered,
            error: "",
            fetched: true,
            selectionInitialized: state.selectionInitialized || discovered.length > 0,
          };
        }
        return next;
      });
      if (!quiet && results.every((result) => result.error)) {
        setDiscoveryError(t("models.connection.discoveryFailed"));
      }
    } finally {
      if (!quiet) setDiscovering(false);
    }
  };

  const save = async () => {
    if (locked) return;
    const groups = new Map<string, {
      kind: ConnectionKind;
      protocol: Protocol;
      modelIds: string[];
      modelOptions?: Record<string, ModelOptions>;
    }[]>();
    for (const kind of enabled) {
      if (!kinds[kind].selected.length) continue;
      if (retrying.size && !retrying.has(kind)) continue;
      const modelIds = kinds[kind].selected;
      const configured = kinds[kind].modelOptions;
      let modelOptions: Record<string, ModelOptions> | undefined;
      if (kind === "agent") {
        modelOptions = Object.fromEntries(
          modelIds.map((id) => [
            id,
            configured[id] ?? { inputModalities: ["text", "image"] },
          ]),
        );
      } else {
        const selectedOptions = Object.fromEntries(
          modelIds.filter((id) => configured[id]).map((id) => [id, configured[id]]),
        );
        if (Object.keys(selectedOptions).length) modelOptions = selectedOptions;
      }
      const target = kinds[kind].serviceUrl || currentUrl;
      groups.set(target, [...(groups.get(target) ?? []), {
        kind,
        protocol: kinds[kind].protocol,
        modelIds,
        ...(modelOptions ? { modelOptions } : {}),
      }]);
    }
    if (!groups.size) {
      setError(t("models.connection.selectAtLeastOne"));
      return;
    }
    setBusy(true);
    setError("");
    const sent = new Set<string>([...groups.values()].flat().map((entry) => entry.kind));
    const saved: ConnectionSaveAttempt[] = receipts
      .filter((item) => !groups.has(item.url))
      .map((item) => ({
        url: item.url,
        receipt: {
          ...item.receipt,
          saved: item.receipt.saved.filter((row) => !sent.has(row.kind)),
          rejected: item.receipt.rejected.filter((entry) => !sent.has(entry.kind)),
          kinds: item.receipt.kinds.filter((kind) => !sent.has(kind)),
        },
      }))
      .filter((item) => item.receipt.saved.length > 0 || item.receipt.rejected.length > 0);
    const nextPending: Partial<Record<ConnectionKind, string>> = { ...pending };
    for (const kind of Object.keys(nextPending) as ConnectionKind[])
      if (!kinds[kind].enabled) delete nextPending[kind];
    let failure = "";
    try {
      for (const [target, entries] of groups) {
        const previous = receipts.find((item) => item.url === target)?.receipt;
        const draft = {
          url: target,
          apiKey: currentAuthMode === "none" ? "" : currentApiKey,
          connectionType: currentConnectionType,
          authMode: currentAuthMode,
          proxyMode: currentProxyMode,
          capabilityAutoCheck: currentCapabilityAutoCheck,
          providerId: previous?.providerId || null,
          entries,
        };
        const signature = JSON.stringify(draft);
        const submitted = saveRequests.current.get(target);
        const request = submitted?.signature === signature
          ? submitted.request
          : {
              ...draft,
              providerId: previous?.providerId || undefined,
              requestId: crypto.randomUUID(),
              previousRequestId: submitted?.request.requestId,
            };
        saveRequests.current.set(target, { signature, request });
        try {
          const result = await catalog.saveConnection(request);
          saveRequests.current.delete(target);
          const resent = new Set<ModelKind>(entries.map((entry) => entry.kind));
          saved.push({
            url: target,
            receipt: previous
              ? mergeAttemptReceipt(previous, result, resent)
              : result,
          });
          for (const entry of entries) delete nextPending[entry.kind];
        } catch (problem) {
          failure = failure || errorMessage(problem);
          if (previous) saved.push({ url: target, receipt: previous });
          const code = problem instanceof ApiError
            && problem.code === "connection_entries_rejected"
            ? problem.code
            : "request_failed";
          for (const entry of entries) nextPending[entry.kind] = code;
        }
      }
      setReceipts(saved);
      setPending(nextPending);
      onStateChange?.(currentState(saved, nextPending));
      const combined = mergeReceipts(saved);
      if (
        !failure
        && combined
        && !combined.rejected.length
        && Object.keys(nextPending).length === 0
      ) onSaved?.(combined);
    } finally {
      setBusy(false);
    }
    if (failure) setError(failure);
  };
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    await save();
  };
  useImperativeHandle(controlRef, () => ({
    discover: () => discover(),
    save: () => save(),
  }));

  const modalityFieldset = (
        <fieldset className="cw-connection-kinds" aria-label={t("models.connection.kindsLabel")} disabled={locked}>
          <legend>{t("models.connection.kindsLabel")}</legend>
          {MODEL_KINDS.map((spec) => {
            const state = kinds[spec.id];
            const kindLabel = t(spec.labelKey);
            const declared = presetModels(spec.id, state);
            return (
              <section key={spec.id} className="cw-connection-kind" aria-label={kindLabel}>
                <div className="cw-connection-kind-top">
                  <label className="cw-connection-kind-toggle">
                    <input type="checkbox" checked={state.enabled}
                      onChange={(event) => {
                        const enabledNext = event.currentTarget.checked;
                        const next = { ...kinds, [spec.id]: { ...state, enabled: enabledNext } };
                        setKinds(next);
                        if (enabledNext) void discover([spec.id], next, true);
                      }} />
                    <strong>{kindLabel}</strong>
                  </label>
                  {state.enabled && (PROTOCOL_OPTIONS[spec.id].length > 1 ? (
                    <label className="cw-connection-kind-protocol">
                      {t("models.connection.protocol")}
                      <select value={state.protocol}
                        onChange={(event) => {
                          const protocol = event.currentTarget.value as Protocol;
                          const serviceUrl = protocolServiceUrl(spec.id, protocol, currentUrl) ?? currentUrl;
                          const next = {
                            ...kinds,
                            [spec.id]: {
                              ...state,
                              protocol,
                              protocolChosen: true,
                              serviceUrl,
                              models: [],
                              selected: [],
                              autoSelected: [],
                              modelOptions: {},
                              discovered: [],
                              manualModels: [],
                              fetched: false,
                              error: "",
                              selectionInitialized: false,
                            },
                          };
                          setKinds(next);
                          void discover([spec.id], next, true);
                        }}>
                        {PROTOCOL_OPTIONS[spec.id].map(([protocol]) => (
                          <option key={protocol} value={protocol}>{t(protocolLabel(spec.id, protocol))}</option>
                        ))}
                      </select>
                    </label>
                  ) : (
                    <span className="cw-connection-kind-protocol">
                      {t("models.connection.protocol")}
                      <span className="cw-connection-kind-protocol-value">
                        {t(protocolLabel(spec.id, state.protocol))}
                      </span>
                    </span>
                  ))}
                  {state.enabled && state.fetched && (
                    <span className="cw-connection-kind-count">
                      {t("models.connection.kindSelected", { count: state.selected.length })}
                    </span>
                  )}
                </div>
                {state.enabled && state.serviceUrl.replace(/\/+$/, "") !== currentUrl.replace(/\/+$/, "") && (
                  <p className="cw-connection-kind-address">
                    {t("models.connection.kindAddress")} <code>{state.serviceUrl}</code>
                  </p>
                )}
                {state.enabled && state.error && (
                  <p className="cw-model-feedback" role="alert">
                    {t(DISCOVERY_REASONS[state.error] ?? "models.connection.discoveryError")}
                  </p>
                )}
                {state.enabled && state.models.length > 0 && (
                  <div className="cw-connection-kind-models" role="group" aria-label={t("models.connection.modelsFor", { kind: kindLabel })}>
                    {state.models.map((id) => {
                      const unverified = !state.discovered.includes(id)
                        && declared.includes(id);
                      return (
                        <div key={id} className="cw-connection-model-row" data-model-id={id}>
                          <label className="cw-connection-model">
                            <input type="checkbox" checked={state.selected.includes(id)}
                              onChange={(event) => update(spec.id, {
                                selected: event.currentTarget.checked
                                  ? [...state.selected, id]
                                  : state.selected.filter((item) => item !== id),
                                autoSelected: state.autoSelected.filter((item) => item !== id),
                              })} />
                            {id}
                          </label>
                          {unverified && (
                            <span className="cw-connection-model-unverified">
                              {t("models.connection.unverified")}
                            </span>
                          )}
                        </div>
                      );
                    })}
                  </div>
                )}
                {state.enabled && (
                  <div className="cw-connection-kind-manual">
                    <button
                      type="button"
                      className="cw-settings-button cw-settings-button-quiet"
                      disabled={locked}
                      aria-expanded={manualOpen === spec.id}
                      onClick={() => {
                        setManualOpen(manualOpen === spec.id ? null : spec.id);
                        setManualModelId("");
                        setManualModelError("");
                      }}
                    >
                      <CanvasIcon name="plus" size={14} />
                      {t("generation.picker.manual")}
                    </button>
                    {manualOpen === spec.id && (
                      <div className="cw-model-manual">
                        <label htmlFor={`${fieldId}-manual-${spec.id}`}>
                          {t("generation.picker.modelId")}
                        </label>
                        <div>
                          <input
                            id={`${fieldId}-manual-${spec.id}`}
                            autoFocus
                            value={manualModelId}
                            maxLength={200}
                            disabled={locked}
                            onChange={(event) => {
                              setManualModelId(event.target.value);
                              setManualModelError("");
                            }}
                            onKeyDown={(event) => {
                              if (event.key === "Enter") {
                                event.preventDefault();
                                addManualModel(spec.id);
                              }
                            }}
                          />
                          <button
                            type="button"
                            className="cw-settings-button"
                            disabled={locked || !manualModelId.trim()}
                            onClick={() => addManualModel(spec.id)}
                          >
                            {t("generation.picker.add")}
                          </button>
                          <button
                            type="button"
                            className="cw-settings-button cw-settings-button-quiet"
                            disabled={locked}
                            onClick={() => {
                              setManualOpen(null);
                              setManualModelError("");
                            }}
                          >
                            {t("generation.picker.cancel")}
                          </button>
                        </div>
                        {manualModelError && (
                          <p className="cw-model-feedback" role="alert">
                            {t(manualModelError)}
                          </p>
                        )}
                      </div>
                    )}
                  </div>
                )}
              </section>
            );
          })}
        </fieldset>
  );
  const feedbackBlock = (
    <>
        {discoveryError && <p className="cw-model-feedback" role="alert">{discoveryError}</p>}
        {(receipt || rejected.length > 0) && (
          <div className="cw-connection-receipt" role="status">
            {receipt && receipt.saved.length > 0 && (
              <p>{t("models.connection.savedKinds", {
                count: new Set(receipt.saved.map((item) => item.kind)).size,
              })}</p>
            )}
            {rejected.length > 0 && (
              <ul>
                {rejected.map((item) => (
                  <li key={item.kind}>{t("models.connection.rejected", {
                    kind: t(MODEL_KINDS.find((spec) => spec.id === item.kind)?.labelKey ?? "models.category.agent"),
                    reason: t(REJECT_REASONS[item.code] ?? "models.connection.rejectReason.generic"),
                  })}</li>
                ))}
              </ul>
            )}
          </div>
        )}
    </>
  );
  if (embedded) {
    return (
      <div className="cw-connection-embedded">
        {modalityFieldset}
        {feedbackBlock}
        {error && <p className="cw-model-feedback" role="alert">{error}</p>}
      </div>
    );
  }
  return (
    <form
      className="cw-model-editor cw-connection-editor"
      aria-label={t("models.connection.title")}
      autoComplete="off"
      onSubmit={(event) => void submit(event)}
    >
      <header className="cw-model-editor-header">
        <button type="button" className="cw-settings-button cw-settings-button-icon"
          aria-label={t("models.connection.back")}
          onClick={() => {
            onStateChange?.(currentState());
            onClose();
          }} disabled={locked}>
          <CanvasIcon name="back" size={18} />
        </button>
        <div>
          <h3>{t("models.connection.title")}</h3>
          <p>{t("models.connection.subtitle")}</p>
        </div>
      </header>
      <div className="cw-model-editor-scroll">
        <p className="cw-model-note">{t("models.connection.hint")}</p>
        <fieldset className="cw-model-connection" aria-label={t("models.service.connectionInfo")} disabled={locked}>
          <div className="cw-model-connection-field">
            <label>
              {t("models.service.url")}
              <input type="url" required maxLength={2048} value={url}
                placeholder={t("models.service.urlPlaceholder")}
                onChange={(event) => {
                  const next = event.target.value;
                  resetDiscovery(next);
                  clearAttempts();
                  setUrl(next);
                }} />
            </label>
          </div>
          <div className="cw-model-connection-field">
            <label>
              {t("models.service.connectionType")}
              <select
                value={connectionType}
                onChange={(event) => {
                  resetDiscovery();
                  clearAttempts();
                  const next = event.currentTarget.value as "api" | "self_hosted";
                  setConnectionType(next);
                  setKinds((current) => ({
                    ...current,
                    video: rematch(current.video, "video", catalog.models, url, next),
                  }));
                }}
              >
                <option value="api">{t("models.service.providerApi")}</option>
                <option value="self_hosted">{t("models.service.selfHosted")}</option>
              </select>
            </label>
          </div>
          <div className="cw-model-connection-field">
            <label>
              {t("models.service.proxyMode")}
              <select value={proxyMode} onChange={(event) => {
                resetDiscovery();
                setProxyMode(event.currentTarget.value as "system" | "direct");
              }}>
                <option value="system">{t("models.service.proxySystem")}</option>
                <option value="direct">{t("models.service.proxyDirect")}</option>
              </select>
            </label>
          </div>
          <div className="cw-model-connection-field">
            <label>
              <input type="checkbox" checked={capabilityAutoCheck}
                onChange={(event) => setCapabilityAutoCheck(event.target.checked)} />
              {t("availability.autoCheck")}
            </label>
          </div>
        </fieldset>
        <fieldset className="cw-model-connection cw-provider-key" disabled={locked}>
          <div className="cw-model-key-heading">
            <label htmlFor={`${fieldId}-key`}>API Key</label>
            <label className="cw-model-no-auth">
              <input type="checkbox" checked={authMode === "none"}
                onChange={(event) => {
                  resetDiscovery();
                  clearAttempts();
                  setAuthMode(event.currentTarget.checked ? "none" : "bearer");
                }} />
              {t("models.service.noKey")}
            </label>
          </div>
          <div className="cw-model-key-input">
            <input id={`${fieldId}-key`} type={showKey ? "text" : "password"}
              disabled={authMode === "none"} required={authMode === "bearer"}
              maxLength={8192} value={authMode === "none" ? "" : apiKey} autoComplete="off" spellCheck={false}
              placeholder={authMode === "none" ? t("models.service.noAuthPlaceholder") : t("models.service.apiKeyPlaceholder")}
              onChange={(event) => {
                resetDiscovery();
                clearAttempts();
                setApiKey(event.target.value);
              }} />
            <button type="button" disabled={authMode === "none"}
              aria-label={showKey ? t("models.service.hideKey") : t("models.service.showKey")}
              onClick={() => setShowKey(!showKey)}>
              {showKey ? t("models.service.hide") : t("models.service.show")}
            </button>
          </div>
        </fieldset>
        {modalityFieldset}
        {feedbackBlock}
      </div>
      <footer className="cw-model-editor-footer">
        <p className="cw-model-note" role="status">
          {selectedCount
            ? t("models.service.willEnable", { count: selectedCount })
            : t("models.connection.selectAtLeastOne")}
        </p>
        <button type="button" className="cw-settings-button" disabled={locked} onClick={onClose}>
          {t("models.service.cancel")}
        </button>
        <button type="button" className="cw-settings-button" disabled={locked || !enabled.length}
          onClick={() => void discover()}>
          {t("models.connection.discover")}
        </button>
        <button type="submit" className="cw-settings-button cw-settings-button-primary"
          disabled={locked || selectedCount === 0}>
          {rejected.length ? t("models.connection.retryFailed") : t("models.connection.save")}
        </button>
        {error && <p className="cw-model-feedback" role="alert">{error}</p>}
      </footer>
    </form>
  );
}
