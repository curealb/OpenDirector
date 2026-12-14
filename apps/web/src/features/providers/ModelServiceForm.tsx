import { ProviderPicker } from "./ProviderPicker";
import {
  useEffect,
  useId,
  useLayoutEffect,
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
  type ModelOptions,
  type ModelStorageInput,
} from "../../backend/models.ts";
import {
  isSegmentationModel,
  type ModelConfig,
  type ModelKind,
} from "../../backend/rules.ts";
import { ModelCapabilityCard } from "./ModelCapabilityCard";
import { ModelRowDetails } from "./ModelRowDetails";
import {
  PROVIDER_PRESETS,
  matchingConnections,
  needsObjectStorage,
  providerPresetFor,
} from "./providerPresets";
import { CanvasIcon } from "../canvas/CanvasIcon";
import {
  BAILIAN_REGIONS,
  BAILIAN_WORKSPACE_ID_PATTERN,
  bailianWorkspace,
  bailianWorkspaceUrl,
} from "../canvas/bailianWorkspace";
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
}: {
  mode: "setup" | "manage";
  kind: SettingsModelKind;
  existing?: ModelConfig;
  catalog: BackendModels;
  capability?: FirstRunCapability;
  onClose: () => void;
  onSaved?: (models: ModelConfig[]) => void;
  cancelButtonRef?: Ref<HTMLButtonElement>;
  onLockChange?: (capability: FirstRunCapability, locked: boolean) => void;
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
  const { value, patchConnection, resetConnection } = useConnectionDraft({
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
  });
  const [workspace, setWorkspace] = useState(() => bailianWorkspace(existing?.url ?? ""));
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
  const locked = busy || discovering || testing;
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
  const selectedTestFailed = continuesSetup && selectedModels.some((id) => results[id]?.status === "failed");
  const segmentation = value.protocol === "vllm_omni_segmentation";
  const depth = value.protocol === "vllm_omni_depth";
  const score = value.protocol === "vllm_omni_score";
  const bodies = value.protocol === "vllm_omni_bodies";
  const preset = PROVIDER_PRESETS.find((item) => item.id === presetId);
  const mediaPresetModels = kind === "agent" ? undefined : preset?.modelsByKind?.[kind];
  const bailian = value.protocol === "happywan_video";
  const fetchPrerequisite = bailian && !bailianWorkspaceUrl(workspace)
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
  const update = (patch: ConnectionPatch) => {
    patchConnection(patch);
    if (patch.url !== undefined || patch.apiKey !== undefined ||
        patch.authMode !== undefined || patch.proxyMode !== undefined) {
      setModelIds(selectedModels);
      setLoaded(false);
      setDiscoveryError("");
    }
    setResults({});
    setError("");
  };
  const updateWorkspace = (next: typeof workspace) => {
    setWorkspace(next);
    update({ url: bailianWorkspaceUrl(next) });
  };
  const loadModels = async () => {
    if (fetchPrerequisite) {
      setDiscoveryError(t(fetchPrerequisite));
      if (fetchPrerequisite === "generation.picker.addressRequired") setConnectionOpen(true);
      return;
    }
    setDiscovering(true);
    setDiscoveryError("");
    try {
      const models = mediaPresetModels
        ? [...mediaPresetModels]
        : await loadServiceModels(value, connection);
      setModelIds(models);
      if (mediaPresetModels) {
        if (!connection) setSelectedModels(models);
      } else if (
        !connection &&
        !selectionEdited &&
        models.length > 0 &&
        models.length <= 200
      ) {
        setSelectedModels(models);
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
      if (onSaved) onSaved(saved);
      else onClose();
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  };
  const chooseProvider = (id: string) => {
    const preset = PROVIDER_PRESETS.find((item) => item.id === id);
    setPresetId(id);
    setWorkspace(bailianWorkspace(preset?.url ?? ""));
    setConnection(undefined);
    const presetModels = [...(preset?.modelsByKind?.[kind] ?? [])];
    setSelectedModels(presetModels);
    setSelectionEdited(false);
    setModelIds(presetModels);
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
      protocol: preset?.protocol ?? defaultProtocol,
      connectionType: preset?.connectionType ?? "self_hosted",
      authMode: preset?.authMode ?? "none",
      proxyMode: "direct",
    });
  };
  const reuseConnection = (model: ModelConfig) => {
    setConnection(model);
    setWorkspace(bailianWorkspace(model.url));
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
                {t("models.service.bailianWorkspaceId")}
                <input
                  required
                  maxLength={63}
                  pattern={BAILIAN_WORKSPACE_ID_PATTERN}
                  value={workspace.id}
                  autoComplete="off"
                  spellCheck={false}
                  aria-describedby={`${connectionFieldId}-workspace-note`}
                  onChange={(event) => updateWorkspace({ ...workspace, id: event.target.value })}
                />
              </label>
              <p className="cw-model-note" id={`${connectionFieldId}-workspace-note`}>
                {t("models.service.bailianWorkspaceNote")}
              </p>
            </div>
            <div className="cw-model-connection-field">
              <label>
                {t("models.service.bailianRegion")}
                <select value={workspace.region} onChange={(event) => {
                  const region = BAILIAN_REGIONS.find((option) => option === event.target.value);
                  if (region) updateWorkspace({ ...workspace, region });
                }}>
                  {BAILIAN_REGIONS.map((region) => (
                    <option key={region} value={region}>{t(`models.service.bailianRegion.${region}`)}</option>
                  ))}
                </select>
              </label>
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
          beijing={presetId === "bailian-beijing"}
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
        {["minimax_video_v2", "kling_video", "bigmodel_video"].includes(value.protocol) && (
          <p className="cw-model-note">{t("models.service.minimaxNote")}</p>
        )}
        {value.protocol === "higgsfield_open" && (
          <p className="cw-model-note">{t("models.service.higgsfieldNote")}</p>
        )}
        <ModelPicker
          modelPlaceholder={t("models.service.modelPlaceholder")}
          available={modelIds}
          selected={selectedModels}
          loaded={loaded}
          loading={discovering}
          loadsPreset={Boolean(mediaPresetModels)}
          error={discoveryError}
          disabled={locked}
          canFetch={canFetch}
          onFetch={() => void loadModels()}
          onChange={(ids) => {
            setSelectedModels(ids);
            setSelectionEdited(true);
            setError("");
          }}
          onTest={kind === "agent" ? (id) => void test(id) : undefined}
          results={results}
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
                onChange={(patch) =>
                  setModelOptions((current) => ({
                    ...current,
                    [id]: { ...current[id], ...patch },
                  }))
                }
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
      </div>
      <footer className="cw-model-editor-footer">
        <div className="cw-model-save-status" role={error || selectedTestFailed ? "alert" : "status"}>
          {error ||
            (bailian && fetchPrerequisite ? t(fetchPrerequisite) : "") ||
            (storageInvalid ? t("models.service.storageIncomplete") : "") ||
            selectedModels.map((id) => modelErrors[id]).find(Boolean) ||
            (selectedTestFailed ? t("firstRun.modelTestFailed") : "") ||
            (selectedModels.length > 200
              ? t("models.service.tooManyModels")
              : selectedModels.length
                ? t("models.service.willEnable", {
                    count: selectedModels.length,
                  })
                : t("models.service.selectAtLeastOne"))}
        </div>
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
      </footer>
    </form>
  );
}
