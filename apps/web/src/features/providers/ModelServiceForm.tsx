import { ProviderPicker } from "./ProviderPicker";
import "./model-settings.css";
import {
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type FormEvent,
  type Ref,
} from "react";
import { errorMessage } from "../../backend/api.ts";
import {
  MODEL_KINDS,
  readModelStorage,
  testAgentModel,
  type BackendModels,
  type ConnectionSaveReceipt,
  type ModelOptions,
  type ModelStorageInput,
} from "../../backend/models.ts";
import {
  isSegmentationModel,
  type ServiceModelConfig,
  type ModelKind,
} from "../../backend/rules.ts";
import { ModelCapabilityCard } from "./ModelCapabilityCard";
import { ModelRowDetails } from "./ModelRowDetails";
import {
  PROVIDER_PRESETS,
  discoveredModelSelection,
  matchingConnections,
  needsObjectStorage,
  presetProtocol,
  providerNameForBailian,
  providerPresetFor,
  randomModelChoice,
} from "./providerPresets";
import { bailianBaseUrl, bailianCanonicalRegion, bailianUrlRegion, isBailianProtocol } from "../canvas/bailianWorkspace";
import { CanvasIcon } from "../canvas/CanvasIcon";
import { ModelPicker, type ModelTestResult } from "./ModelPicker";
import { mergeLoadedStorage } from "./modelStorage.ts";
import { useT } from "../../i18n/I18nProvider";
import {
  ConnectionFields,
  connectionRequirements,
  loadServiceModels,
  useConnectionDraft,
  type ConnectionPatch,
} from "./ConnectionFields";
import { firstRunModelKind, type FirstRunCapability } from "./firstRunModels";
import { PROTOCOL_OPTIONS } from "../canvas/modelProtocols";
import {
  ModelConnectionForm,
  type ConnectionDraft,
  type ConnectionFormState,
  type ConnectionFormStatus,
  type ConnectionKindDraft,
  type ModelConnectionHandle,
} from "../canvas/ModelConnectionForm";

export type SettingsModelKind = Exclude<ModelKind, "vision">;

const NO_STORAGE: ModelStorageInput = {
  accessKey: "",
  secretKey: "",
  bucket: "",
  region: "",
};

export function ModelServiceForm({
  mode,
  kind,
  existing,
  catalog,
  capability,
  onClose,
  onSaved,
  cancelButtonRef,
  onLockChange,
  multiModal,
}: {
  mode: "setup" | "manage";
  kind: SettingsModelKind;
  existing?: ServiceModelConfig;
  catalog: BackendModels;
  capability?: FirstRunCapability;
  onClose: () => void;
  onSaved?: (models: ServiceModelConfig[], primary?: ServiceModelConfig) => void;
  cancelButtonRef?: Ref<HTMLButtonElement>;
  onLockChange?: (capability: FirstRunCapability, locked: boolean) => void;
  multiModal?: boolean;
}) {
  const t = useT();
  const connectionFieldId = useId();
  const defaultPresetId = kind === "agent" ? "custom"
    : capability === "lyrics_to_music" ? "vllm-omni-music"
      : kind === "audio" ? "vllm-omni-speech" : "vllm-omni-" + kind;
  const defaultProtocol = PROVIDER_PRESETS.find((item) => item.id === defaultPresetId)?.protocol ?? "openai";
  const [connection, setConnection] = useState(existing);
  const [presetId, setPresetId] = useState(
    existing ? providerPresetFor(existing) : defaultPresetId,
  );
  const appendOnly = mode === "setup" && !existing;
  const reuseOnly = appendOnly && !!connection;
  const [modelOptions, setModelOptions] = useState<
    Record<string, ModelOptions>
  >({});
  const [modelErrors, setModelErrors] = useState<Record<string, string>>({});
  const { value, inputUrl, workspace, bailianValid, patchConnection, resetConnection } = useConnectionDraft({
    kind,
    url: existing?.url ?? "",
    modelId: existing?.modelId ?? "",
    apiKey: "",
    connectionType: existing?.connectionType ?? "self_hosted",
    capabilityAutoCheck: existing?.capabilityAutoCheck,
    protocol:
      existing && isSegmentationModel(existing)
        ? "vllm_omni_segmentation"
        : (existing?.protocol ?? defaultProtocol),
    authMode: existing?.authMode ?? "none",
    proxyMode: existing ? (existing.proxyMode ?? "system") : "direct",
    videoAdapter: existing?.videoAdapter ?? "auto",
    inputModalities:
      kind === "agent" ? (existing ? existing.inputModalities ?? ["text"] : ["text", "image"]) : undefined,
  }, connection);
  const [primaryModelId, setPrimaryModelId] = useState("");
  const [selectedModels, setSelectedModels] = useState<string[]>(() =>
    existing
      ? catalog.models
          .filter(
            (model) =>
              model.kind === existing.kind &&
              (existing.providerId
                ? model.providerId === existing.providerId
                : model.id === existing.id),
          )
          .map((model) => model.modelId)
      : [],
  );
  const [modelIds, setModelIds] = useState<string[]>(selectedModels);
  const [manualModelIds, setManualModelIds] = useState<string[]>([]);
  const [discoveredFor, setDiscoveredFor] = useState<string | null>(null);
  const [selectionEdited, setSelectionEdited] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [discovering, setDiscovering] = useState(false);
  const [discoveryError, setDiscoveryError] = useState("");
  const [results, setResults] = useState<Record<string, ModelTestResult>>({});
  const [testing, setTesting] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [connectionOpen, setConnectionOpen] = useState(!existing);
  const [storage, setStorage] = useState<ModelStorageInput>(NO_STORAGE);
  const [storageConfigured, setStorageConfigured] = useState(false);
  const [storageLoading, setStorageLoading] = useState(Boolean(connection?.id));
  const [storageOpen, setStorageOpen] = useState(false);
  const [multi, setMulti] = useState(false);
  const [protocolChosen, setProtocolChosen] = useState(false);
  const [connectionResume, setConnectionResume] = useState<ConnectionFormState>();
  const [inlineStatus, setInlineStatus] = useState<ConnectionFormStatus>({
    selectedCount: 0,
    locked: false,
    rejectedCount: 0,
  });
  const connectionControl = useRef<ModelConnectionHandle>(null);
  const connectionDraft: ConnectionDraft = {
    url: value.url,
    apiKey: value.apiKey ?? "",
    authMode: value.authMode ?? "bearer",
    connectionType: value.connectionType,
    proxyMode: value.proxyMode ?? "direct",
    capabilityAutoCheck:
      value.capabilityAutoCheck ?? value.connectionType === "self_hosted",
  };
  const inlineBailian = !existing && Boolean(multiModal)
    && presetId === "bailian-beijing" && !connection;
  const locked = busy || discovering || testing || (inlineBailian && inlineStatus.locked);
  useLayoutEffect(() => {
    if (!capability) return;
    onLockChange?.(capability, locked);
    return () => onLockChange?.(capability, false);
  }, [capability, locked, onLockChange]);
  const connectionId = connection?.id;
  useEffect(() => {
    setStorage(NO_STORAGE);
    setStorageConfigured(false);
    setStorageLoading(Boolean(connectionId));
    if (!connectionId) return;
    let alive = true;
    readModelStorage(connectionId)
      .then((state) => {
        if (!alive) return;
        setStorage((current) => mergeLoadedStorage(current, state));
        setStorageConfigured(state.configured);
        setStorageLoading(false);
      })
      .catch(() => {
        if (alive) setStorageLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [connectionId]);
  const continuesSetup = capability === "text_response" && Boolean(onSaved);
  const choosePrimary = continuesSetup && kind === "agent";
  const currentPrimary = selectedModels.includes(primaryModelId)
    ? primaryModelId
    : selectedModels[0] ?? "";
  const discoveryKey = JSON.stringify([
    connection?.id ?? "",
    value.protocol ?? "",
    value.url,
    value.authMode ?? "",
    value.connectionType ?? "",
    value.proxyMode ?? "",
    value.apiKey ?? "",
    value.nextLabsToken ?? "",
  ]);
  const discoveryKeyRef = useRef(discoveryKey);
  discoveryKeyRef.current = discoveryKey;
  const currentModelIds = discoveredFor !== null && discoveredFor !== discoveryKey
    ? []
    : modelIds;
  const selectedTestFailed = continuesSetup && selectedModels.some((id) => results[id]?.status === "failed");
  const segmentation = value.protocol === "vllm_omni_segmentation";
  const depth = value.protocol === "vllm_omni_depth";
  const score = value.protocol === "vllm_omni_score";
  const bodies = value.protocol === "vllm_omni_bodies";
  const preset = PROVIDER_PRESETS.find((item) => item.id === presetId);
  const mediaPresetModels =
    kind === "agent" || value.protocol === "openrouter"
      ? undefined
      : preset?.modelsByKind?.[kind];
  const bailian = isBailianProtocol(value.protocol);
  const bailianAll = presetId === "bailian-beijing";
  const canonicalRegion = bailianCanonicalRegion(inputUrl);
  const bailianRegion = bailianUrlRegion(inputUrl);
  const bailianConnection = bailian || bailianAll
    || (value.protocol === "openai" && Boolean(bailianBaseUrl(inputUrl)));
  const bailianBaseValid = bailian
    ? bailianValid
    : bailianAll ? Boolean(bailianBaseUrl(inputUrl)) : true;
  const bailianInvalid = (bailian || bailianAll) && !bailianBaseValid;
  const fetchPrerequisite = bailianInvalid
    ? "models.service.bailianWorkspaceRequired"
    : connectionRequirements(value, connection).prerequisite;
  const canFetch = fetchPrerequisite === null;
  const storageNeeded = needsObjectStorage(value.protocol, selectedModels, kind);
  const storageEntered = [
    storage.accessKey,
    storage.secretKey,
    storage.bucket,
    storage.region,
  ].some((part) => part.trim());
  const storageInvalid =
    storageNeeded &&
    storageEntered &&
    !storageConfigured &&
    !(
      storage.accessKey.trim() &&
      storage.secretKey.trim() &&
      storage.bucket.trim() &&
      storage.region.trim()
    );
  const canSave = canFetch && selectedModels.length > 0 && selectedModels.length <= 200 &&
    !selectedTestFailed && !selectedModels.some((id) => modelErrors[id]) && !storageInvalid;
  const keepResumeReceipts = () =>
    setConnectionResume((current) => {
      if (!current) return current;
      const hasAttempt =
        current.receipts.length > 0 || Object.keys(current.pending).length > 0;
      const draft = hasAttempt && current.draft
        ? {
            url: current.draft.url,
            apiKey: current.draft.apiKey,
            authMode: current.draft.authMode,
            connectionType: current.draft.connectionType,
          }
        : undefined;
      return {
        receipts: current.receipts,
        pending: current.pending,
        draft,
        kinds: draft ? current.kinds : undefined,
      };
    });
  const update = (patch: ConnectionPatch) => {
    if (
      patch.url !== undefined ||
      patch.apiKey !== undefined ||
      "nextLabsToken" in patch ||
      patch.authMode !== undefined ||
      patch.connectionType !== undefined
    ) setConnectionResume(undefined);
    else keepResumeReceipts();
    patchConnection(patch);
    if (patch.url !== undefined || patch.connectionType !== undefined ||
        patch.apiKey !== undefined || patch.authMode !== undefined ||
        patch.proxyMode !== undefined || "nextLabsToken" in patch) {
      const presetModels = [...(preset?.modelsByKind?.[kind] ?? [])];
      if (discoveredFor !== null) {
        setModelIds(presetModels);
        setDiscoveredFor(null);
      }
      if (connection) {
        const connectionModelIds = new Set(
          catalog.models
            .filter((model) =>
              model.kind === kind &&
              (connection.providerId
                ? model.providerId === connection.providerId
                : model.id === connection.id))
            .map((model) => model.modelId),
        );
        setSelectedModels((current) => {
          const kept = current.filter((id) => connectionModelIds.has(id));
          if (kept.length > 0) return kept;
          return presetModels;
        });
      } else if (discoveredFor !== null) {
        const staleDiscovered = new Set(modelIds);
        setSelectedModels((current) => {
          const kept = current.filter((id) =>
            presetModels.includes(id) || !staleDiscovered.has(id));
          return kept.length > 0 ? kept : presetModels;
        });
      }
      setSelectionEdited(false);
      setLoaded(false);
      setDiscoveryError("");
    }
    setResults({});
    setError("");
  };
  const loadModels = async () => {
    keepResumeReceipts();
    if (fetchPrerequisite) {
      setDiscoveryError(t(fetchPrerequisite));
      if (fetchPrerequisite === "generation.picker.addressRequired") setConnectionOpen(true);
      return;
    }
    const targetKey = discoveryKey;
    setDiscovering(true);
    setDiscoveryError("");
    try {
      const models = mediaPresetModels
        ? [...mediaPresetModels]
        : await loadServiceModels(value, connection);
      if (discoveryKeyRef.current !== targetKey) return;
      setModelIds(models);
      setDiscoveredFor(mediaPresetModels ? null : targetKey);
      if (mediaPresetModels) {
        if (!connection && !selectionEdited) {
          if (presetId === "bailian-beijing") {
            const picked = randomModelChoice(models);
            setSelectedModels(picked ? [picked] : []);
          } else {
            setSelectedModels(models);
          }
        }
      } else if (
        !connection &&
        !selectionEdited &&
        models.length > 0 &&
        models.length <= 200
      ) {
        setSelectedModels(
          discoveredModelSelection(value.protocol, selectedModels, models),
        );
      }
      setLoaded(true);
      setConnectionOpen(false);
    } catch (failure) {
      setDiscoveryError(t("generation.picker.retry", { error: errorMessage(failure) }));
    } finally {
      setDiscovering(false);
    }
  };
  const test = async (id: string) => {
    setTesting(true);
    setResults((current) => ({
      ...current,
      [id]: { status: "running", message: t("models.service.testing") },
    }));
    try {
      const result = await testAgentModel(
        { ...value, ...optionsFor(id), modelId: id },
        connection?.id,
      );
      setResults((current) => ({
        ...current,
        [id]: {
          status: "passed",
          message: t("models.service.testPassed", {
            seconds: (result.elapsedMs / 1000).toFixed(2),
          }),
        },
      }));
    } catch (failure) {
      setResults((current) => ({
        ...current,
        [id]: { status: "failed", message: errorMessage(failure) },
      }));
    } finally {
      setTesting(false);
    }
  };
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (inlineBailian) {
      if (locked) return;
      if (!canFetch || fetchPrerequisite) {
        if (fetchPrerequisite) setError(t(fetchPrerequisite));
        return;
      }
      await connectionControl.current?.save();
      return;
    }
    if (locked || !canSave) return;
    setBusy(true);
    setError("");
    try {
      const { inputModalities, videoAdapter, videoCapabilities, ...shared } =
        value;
      const saved = await catalog.saveMany(
        shared,
        selectedModels,
        connection?.id,
        Object.fromEntries(
          selectedModels.map((id) => [id, optionsFor(id)]),
        ),
        storageNeeded && storageEntered ? storage : null,
        appendOnly,
      );
      const primary = choosePrimary
        ? saved.find((model) => model.modelId === currentPrimary) ?? saved[0]
        : undefined;
      if (onSaved) onSaved(saved, primary);
      else onClose();
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  };
  const chooseProvider = (id: string) => {
    setConnectionResume(undefined);
    const preset = PROVIDER_PRESETS.find((item) => item.id === id);
    setPresetId(id);
    setProtocolChosen(true);
    if (mode === "manage" && kind === "video" && id === "vllm-omni-video" &&
        connection?.connectionType === "self_hosted" && connection.protocol === "comfyui" &&
        !connection.localCapabilities) {
      update({ protocol: "vllm_omni" });
      setConnectionOpen(true);
      setLoaded(false);
      setDiscoveryError("");
      return;
    }
    setConnection(undefined);
    const presetModels = [...(preset?.modelsByKind?.[kind] ?? [])];
    const picked = preset?.id === "bailian-beijing"
      ? randomModelChoice(presetModels)
      : undefined;
    setSelectedModels(picked ? [picked] : presetModels);
    setSelectionEdited(false);
    setModelIds(presetModels);
    setManualModelIds([]);
    setDiscoveredFor(null);
    setModelOptions({});
    setModelErrors({});
    setLoaded(false);
    setResults({});
    setDiscoveryError("");
    setError("");
    setStorage(NO_STORAGE);
    setStorageConfigured(false);
    setConnectionOpen(id === "custom" || !preset || preset.connectionType === "self_hosted");
    resetConnection({
      kind,
      modelId: "",
      apiKey: "",
      videoAdapter: "auto",
      url: preset?.url ?? "",
      protocol: preset ? presetProtocol(preset, kind) : defaultProtocol,
      connectionType: preset?.connectionType ?? "self_hosted",
      authMode: preset?.authMode ?? "none",
      proxyMode: "direct",
    });
  };
  const reuseConnection = (model: ServiceModelConfig) => {
    setConnectionResume(undefined);
    setConnection(model);
    setProtocolChosen(true);
    resetConnection({
      kind,
      url: model.url,
      modelId: model.modelId,
      connectionType: model.connectionType,
      capabilityAutoCheck: model.capabilityAutoCheck,
      inputModalities: model.inputModalities,
      videoAdapter: model.videoAdapter,
      videoCapabilities: model.videoCapabilities,
      protocol: model.protocol ?? defaultProtocol,
      authMode: model.authMode ?? "bearer",
      proxyMode: model.proxyMode ?? "system",
      apiKey: "",
    });
    const peers = catalog.models.filter(
      (item) =>
        item.kind === kind &&
        (model.providerId
          ? item.providerId === model.providerId
          : item.id === model.id),
    );
    setSelectedModels(peers.map((item) => item.modelId));
    setSelectionEdited(false);
    setModelIds(peers.map((item) => item.modelId));
    setManualModelIds([]);
    setDiscoveredFor(null);
    setLoaded(false);
    setDiscoveryError("");
    setModelOptions({});
    setModelErrors({});
    setResults({});
    setConnectionOpen(false);
  };
  const connections = matchingConnections(catalog.models, kind, value);
  const savedModel = (id: string) =>
    catalog.models.find(
      (model) =>
        model.modelId === id &&
        connection &&
        (connection.providerId
          ? model.providerId === connection.providerId
          : model.id === connection.id),
    );
  function optionsFor(id: string): ModelOptions {
    if (kind !== "agent") return modelOptions[id] ?? {};
    const saved = savedModel(id);
    return {
      inputModalities: saved ? saved.inputModalities ?? ["text"] : ["text", "image"],
      ...modelOptions[id],
    };
  }
  const bailianDraft = () => {
    const draft = {} as Partial<Record<SettingsModelKind, ConnectionKindDraft>>;
    if (!preset) return draft;
    for (const { id } of MODEL_KINDS) {
      const presetModels = [...(preset.modelsByKind?.[id] ?? [])];
      const models = id === kind
        ? [...new Set([
            ...presetModels,
            ...(discoveredFor === discoveryKey ? currentModelIds : []),
            ...manualModelIds,
          ])]
        : presetModels;
      const carriedModels = id === kind && selectionEdited
        ? selectedModels.filter((modelId) => models.includes(modelId))
        : [];
      const carried = carriedModels.length > 0;
      const picked = carried
        ? carriedModels
        : (() => {
            const one = randomModelChoice(models);
            return one ? [one] : [];
          })();
      draft[id] = {
        enabled: true,
        protocol: presetProtocol(preset, id),
        protocolChosen: true,
        models,
        selected: picked,
        autoSelected: [],
        modelOptions: id === kind
          ? Object.fromEntries(models.map((modelId) => [modelId, optionsFor(modelId)]))
          : {},
        discovered: [...models],
        fetched: true,
        selectionInitialized: true,
      };
    }
    return draft;
  };
  const handleConnectionSaved = (receipt: ConnectionSaveReceipt) => {
    setConnectionResume(undefined);
    const saved = receipt.saved.filter((model) => model.kind === kind);
    const primary = choosePrimary
      ? saved.find((model) => model.modelId === currentPrimary) ?? saved[0]
      : undefined;
    if (onSaved) onSaved(saved, primary);
    else onClose();
  };
  if (!existing && multiModal && multi) {
    const offered = [...new Set([
      ...(currentModelIds.length ? currentModelIds : selectedModels),
      ...manualModelIds,
    ])];
    const selected = selectedModels.filter((id) => offered.includes(id));
    const draft = {
      [kind]: {
        enabled: true,
        protocol: value.protocol ?? PROTOCOL_OPTIONS[kind][0][0],
        protocolChosen,
        models: offered,
        selected,
        modelOptions: Object.fromEntries(
          selected.map((id) => [id, optionsFor(id)]),
        ),
      },
    } as Partial<Record<SettingsModelKind, ConnectionKindDraft>>;
    return (
      <ModelConnectionForm
        catalog={catalog}
        initial={{ ...connectionDraft, ...(connectionResume?.draft ?? {}) }}
        initialKinds={connectionResume?.kinds ?? draft}
        initialState={connectionResume}
        singleDiscoverySelection={bailianAll}
        onStateChange={(state) => {
          setConnectionResume(state);
          if (state.draft?.connectionType)
            patchConnection({ connectionType: state.draft.connectionType });
        }}
        onClose={() => setMulti(false)}
        onSaved={handleConnectionSaved}
      />
    );
  }
  return (
    <form
      className="cw-model-editor"
      aria-label={existing ? t("models.service.edit") : t("models.service.add")}
      autoComplete="off"
      onSubmit={(event) => void submit(event)}
      onInvalid={() => setConnectionOpen(true)}
    >
      <header className="cw-model-editor-header">
        <button
          type="button"
          className="cw-settings-button cw-settings-button-icon"
          aria-label={t("models.service.back")}
          onClick={onClose}
          disabled={locked}
        >
          <CanvasIcon name="back" size={18} />
        </button>
        <div>
          <h3>{existing ? t("models.service.edit") : t("models.service.add")}</h3>
          <p>
            {(() => {
              const kindSpec = MODEL_KINDS.find((item) => item.id === kind);
              return kindSpec ? t(kindSpec.labelKey) : null;
            })()}
          </p>
        </div>
      </header>
      <div className="cw-model-editor-scroll">
        <ProviderPicker
          kind={kind}
          allowProtocol={capability ? (protocol) => firstRunModelKind({ kind, protocol }, capability) : undefined}
          value={presetId}
          displayName={bailianAll && bailianRegion ? providerNameForBailian(inputUrl) : undefined}
          disabled={locked}
          onChange={chooseProvider}
        />
        {!connection && connections.length > 0 && (
          <div className="cw-provider-reuse">
            <span>{t("models.service.existingConnections")}</span>
            {connections.map((model) => (
              <button
                key={model.id}
                type="button"
                className="cw-settings-button"
                onClick={() => reuseConnection(model)}
              >
                {t("models.service.reuseConnection", {
                  model: model.modelId,
                })}
              </button>
            ))}
            <small>{t("models.service.reuseHint")}</small>
          </div>
        )}
        {bailian && (
          <fieldset className="cw-model-connection" aria-label={t("models.service.connectionInfo")} disabled={locked || reuseOnly}>
            <div className="cw-model-connection-field">
              <label>
                {t("models.service.bailianBaseUrl")}
                <input
                  type="url"
                  required
                  maxLength={2048}
                  value={inputUrl}
                  autoComplete="off"
                  spellCheck={false}
                  aria-invalid={!!inputUrl && !bailianValid}
                  aria-describedby={`${connectionFieldId}-workspace-note`}
                  onChange={(event) => update({ url: event.target.value })}
                />
              </label>
              <p className="cw-model-note" id={`${connectionFieldId}-workspace-note`} role="status">
                {workspace
                  ? t("models.service.bailianWorkspaceDetected", {
                      id: workspace.id,
                      region: t(`models.service.bailianRegion.${workspace.region}`),
                    })
                  : bailianValid
                    ? t("models.service.bailianCanonicalDetected", {
                        region: t(`models.service.bailianRegion.${canonicalRegion ?? "cn-beijing"}`),
                      })
                    : t(inputUrl ? "models.service.bailianWorkspaceRequired" : "models.service.bailianWorkspaceNote")}
              </p>
            </div>
          </fieldset>
        )}
        <ConnectionFields
          mode={mode}
          value={value}
          saved={connection}
          disabled={locked || reuseOnly}
          open={connectionOpen}
          onToggle={setConnectionOpen}
          onChange={update}
          workspaceRegion={bailianRegion ?? workspace?.region ?? canonicalRegion ?? undefined}
          bailian={bailianConnection}
        >
          {value.protocol === "opendev_magi" && (
            <fieldset className="cw-model-connection" disabled={locked || reuseOnly}>
              <label>
                {t("models.service.nextLabsToken")}
                <input type="password" autoComplete="off" spellCheck={false} maxLength={8192}
                  value={value.nextLabsToken ?? ""}
                  placeholder={connection?.inputRules.maxImages ? t("models.service.savedKeyPlaceholder") : "nlab_…"}
                  onChange={(event) => update({ nextLabsToken: event.target.value || undefined })} />
              </label>
              <p className="cw-model-note">{t("models.service.nextLabsNote")}</p>
              {connection?.inputRules.maxImages ? (
                <label><input type="checkbox" checked={value.nextLabsToken === ""}
                  onChange={(event) => update({ nextLabsToken: event.target.checked ? "" : undefined })} />
                  {t("models.service.nextLabsRemove")}</label>
              ) : null}
            </fieldset>
          )}
        </ConnectionFields>
        {inlineBailian ? (
          <>
            <div className="cw-connection-embedded-toolbar">
              <button
                type="button"
                className="cw-settings-button"
                disabled={locked || !canFetch}
                onClick={() => void connectionControl.current?.discover()}
              >
                {t("models.connection.discover")}
              </button>
            </div>
            <ModelConnectionForm
              catalog={catalog}
              embedded
              initial={connectionDraft}
              initialKinds={bailianDraft()}
              connection={connectionDraft}
              singleDiscoverySelection
              controlRef={connectionControl}
              onStatus={setInlineStatus}
              onSaved={handleConnectionSaved}
              onClose={onClose}
            />
          </>
        ) : (
          <>
        {storageNeeded && (
          <details
            className="cw-model-connection-details"
            open={storageOpen}
            onToggle={(event) => setStorageOpen(event.currentTarget.open)}
          >
            <summary>
              <span>{t("models.service.storage")}</span>
              <span>
                {storageConfigured
                  ? t("models.service.storageConfiguredStatus")
                  : t("models.service.storageOptionalHint")}
              </span>
              <CanvasIcon name="chevron" size={16} />
            </summary>
            <fieldset
              className="cw-model-connection"
              aria-label={t("models.service.storage")}
              disabled={locked || storageLoading || reuseOnly}
              aria-busy={storageLoading}
            >
              <p className="cw-model-note">
                {t(
                  storageConfigured
                    ? "models.service.storageConfiguredNote"
                    : kind === "video"
                      ? "models.service.videoStorageNote"
                      : "models.service.storageNote",
                )}
              </p>
              <div className="cw-model-connection-grid">
                <label>
                  {t("models.service.storageAccessKey")}
                  <input
                    maxLength={512}
                    value={storage.accessKey}
                    autoComplete="off"
                    spellCheck={false}
                    onChange={(event) =>
                      setStorage({ ...storage, accessKey: event.target.value })
                    }
                  />
                </label>
                <label>
                  {t("models.service.storageSecretKey")}
                  <input
                    type="password"
                    maxLength={512}
                    value={storage.secretKey}
                    autoComplete="off"
                    spellCheck={false}
                    onChange={(event) =>
                      setStorage({ ...storage, secretKey: event.target.value })
                    }
                  />
                </label>
                <label>
                  {t("models.service.storageBucket")}
                  <input
                    maxLength={200}
                    value={storage.bucket}
                    autoComplete="off"
                    spellCheck={false}
                    onChange={(event) =>
                      setStorage({ ...storage, bucket: event.target.value })
                    }
                  />
                </label>
                <label>
                  {t("models.service.storageRegion")}
                  <input
                    maxLength={100}
                    value={storage.region}
                    autoComplete="off"
                    spellCheck={false}
                    onChange={(event) =>
                      setStorage({ ...storage, region: event.target.value })
                    }
                  />
                </label>
              </div>
            </fieldset>
          </details>
        )}
        {["minimax_video_v2", "kling_video", "runninghub", "bigmodel_video"].includes(value.protocol) && (
          <p className="cw-model-note">{t("models.service.minimaxNote")}</p>
        )}
        {value.protocol === "higgsfield_open" && (
          <p className="cw-model-note">{t("models.service.higgsfieldNote")}</p>
        )}
        {value.protocol === "openrouter" && (
          <p className="cw-model-note">{t("models.service.openrouterNote")}</p>
        )}
        <ModelPicker
          modelPlaceholder={t("models.service.modelPlaceholder")}
          available={currentModelIds}
          selected={selectedModels}
          loaded={loaded}
          loading={discovering}
          loadsPreset={Boolean(mediaPresetModels)}
          error={discoveryError}
          disabled={locked}
          canFetch={canFetch}
          onFetch={() => void loadModels()}
          onChange={(ids) => {
            keepResumeReceipts();
            setSelectedModels(ids);
            setSelectionEdited(true);
            setError("");
          }}
          onManualAdd={(id) =>
            setManualModelIds((current) =>
              current.includes(id) ? current : [...current, id])
          }
          onTest={kind === "agent" ? (id) => void test(id) : undefined}
          results={results}
          primary={choosePrimary ? currentPrimary : undefined}
          onPrimaryChange={choosePrimary ? setPrimaryModelId : undefined}
          compact
          renderRowTest={(id) => (
            <ModelRowDetails
              modelId={id}
              connection={{ ...value, ...optionsFor(id) }}
              configId={connection?.id}
            >
              <ModelCapabilityCard
                compact
                key={`${connection?.id ?? "new"}:${value.protocol}:${id}`}
                modelId={id}
                connection={value}
                configId={connection?.id}
                saved={savedModel(id)}
                options={optionsFor(id)}
                disabled={locked}
                onChange={(patch) => {
                  keepResumeReceipts();
                  setModelOptions((current) => ({
                    ...current,
                    [id]: { ...current[id], ...patch },
                  }));
                }}
                onValidity={(message) =>
                  setModelErrors((current) => ({ ...current, [id]: message }))
                }
              />
            </ModelRowDetails>
          )}
        />
        {segmentation && (
          <p className="cw-model-note">
            {t("models.service.segmentationNote")}
          </p>
        )}
        {depth && (
          <p className="cw-model-note">{t("models.service.depthNote")}</p>
        )}
        {score && (
          <p className="cw-model-note">{t("models.service.scoreNote")}</p>
        )}
        {bodies && (
          <p className="cw-model-note">{t("models.service.bodiesNote")}</p>
        )}
          </>
        )}
      </div>
      <footer className="cw-model-editor-footer">
        <div className="cw-model-save-status" role={error || selectedTestFailed ? "alert" : "status"}>
          {error ||
            ((bailian || bailianAll) && fetchPrerequisite ? t(fetchPrerequisite) : "") ||
            (inlineBailian
              ? (inlineStatus.selectedCount
                  ? t("models.service.willEnable", { count: inlineStatus.selectedCount })
                  : t("models.service.selectAtLeastOne"))
              : (
                (storageInvalid ? t("models.service.storageIncomplete") : "") ||
                selectedModels.map((id) => modelErrors[id]).find(Boolean) ||
                (selectedTestFailed ? t("firstRun.modelTestFailed") : "") ||
                (selectedModels.length > 200
                  ? t("models.service.tooManyModels")
                  : selectedModels.length
                    ? t(
                        choosePrimary
                          ? "models.service.willEnableCurrent"
                          : "models.service.willEnable",
                        { count: selectedModels.length, model: currentPrimary },
                      )
                    : t("models.service.selectAtLeastOne"))
              ))}
        </div>
        {inlineBailian ? (
          <>
            <button
              ref={cancelButtonRef}
              className="cw-settings-button"
              type="button"
              disabled={locked}
              onClick={onClose}
            >
              {t("models.service.cancel")}
            </button>
            <button
              className="cw-settings-button cw-settings-button-primary"
              type="submit"
              disabled={locked || !canFetch || inlineStatus.selectedCount === 0}
            >
              {inlineStatus.rejectedCount > 0
                ? t("models.connection.retryFailed")
                : t(continuesSetup
                    ? "models.service.saveAndContinue"
                    : "models.service.save")}
            </button>
          </>
        ) : (
          <>
            {!existing && multiModal && !connection && (
              <button
                type="button"
                className="cw-settings-button"
                disabled={locked}
                onClick={() => {
                  const blocked = bailianInvalid
                    ? "models.service.bailianWorkspaceRequired"
                    : fetchPrerequisite;
                  if (blocked) {
                    setError(t(blocked));
                    return;
                  }
                  setMulti(true);
                }}
              >
                {t("models.connection.configureOthers")}
              </button>
            )}
            <button
              ref={cancelButtonRef}
              className="cw-settings-button"
              type="button"
              disabled={locked}
              onClick={onClose}
            >
              {t("models.service.cancel")}
            </button>
            <button
              className="cw-settings-button cw-settings-button-primary"
              type="submit"
              disabled={locked || !canSave}
            >
              {t(busy ? "models.service.saving" : continuesSetup ? "models.service.saveAndContinue" : "models.service.save")}
            </button>
          </>
        )}
      </footer>
    </form>
  );
}
