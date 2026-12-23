import { finishReturn, returnToSetup } from "../canvas/folderSwitch";
import { WorkspaceSettings } from "../canvas/WorkspaceSettings";
import { DeploymentLogs } from "./DeploymentLogs";
import { useEffect, useState } from "react";
import { errorMessage } from "../../backend/api.ts";
import {
  deploymentBusy,
  useDeviceMemory,
  useInstallationSpace,
  type LocalModelsSnapshot,
  cachedWeights,
  deleteWeights,
  type CachedWeight,
  type LocalModelsClient,
  type LibraryModel,
  type LocalRecipe,
  type LocalDeployment,
} from "../../backend/localModels.ts";
import {
  comfySetupStage,
  formatTransferBytes,
  localProgressMetrics,
} from "../../backend/localModelProgress.ts";
import { useT } from "../../i18n/I18nProvider.tsx";
import type { MessageKey } from "../../i18n/types.ts";
import { H3DeploymentDialog } from "../canvas/LocalModelSettings";
import { CanvasIcon } from "../canvas/CanvasIcon.tsx";
import { HuggingFaceLink, huggingFaceOwner, modelRepository } from "./HuggingFaceLink";
import { publisherLogo } from "./ModelLogo";
import "./local-models.css";

function diskSize(bytes: number) {
  return bytes > 0 && bytes < 0.01 * 1024 ** 3 ? formatTransferBytes(bytes) : (bytes / 1024 ** 3).toFixed(2) + " GiB";
}

function LocalModelIcon({ modelId, kind, size = 38 }: Pick<LocalRecipe, "modelId" | "kind"> & { size?: number }) {
  const owner = huggingFaceOwner(modelRepository(modelId));
  const logo = owner && publisherLogo(owner);
  const [failed, setFailed] = useState(false);
  return (
    <span className="cw-omni-model-icon" data-kind={kind} style={{ width: size, height: size }}>
      {logo && !failed ? (
        <img src={logo} alt="" width={size} height={size} onError={() => setFailed(true)} />
      ) : (
        <CanvasIcon name={kind} size={Math.min(size, 22)} />
      )}
    </span>
  );
}

function localStateKey(deployment: LocalDeployment): MessageKey {
  if (deployment.progress?.phase === "merging_adapter") return "localModels.state.preparingWeights";
  if (deployment.state === "downloading" && deployment.progress?.phase === "downloading_package")
    return "localModels.state.preparing";
  return `localModels.state.${deployment.state}`;
}
const gib = (bytes: number) => (bytes / 1024 ** 3).toFixed(1);
function MemoryFacts({ device }: { device: LocalModelsSnapshot["device"] }) {
  const t = useT();
  const unified = device.platform === "Darwin" && device.arch === "arm64";
  const sample = useDeviceMemory(unified || ["Linux", "Windows"].includes(device.platform));
  const gpu = sample?.gpuName ?? device.gpuName;
  const total = sample?.totalBytes ?? (unified ? device.memoryBytes : device.vramBytes);
  const used = sample?.usedBytes;
  const ratio = total && used != null && used >= 0 && used <= total ? used / total : null;
  const percent = ratio === null ? null : Math.round(ratio * 100);
  const label = t(unified ? "localModels.memory" : "localModels.cuda.vram");
  const hint = t(unified ? "localModels.unifiedUsage" : "localModels.deviceUsage");
  const value = percent !== null && total && used != null
    ? t("localModels.memoryUsed", { used: gib(used), total: gib(total), percent })
    : t("localModels.usageUnavailable");
  return (
    <>
      {!unified && (
        <div>
          <dt>{t("models.localH3.checkRam")}</dt>
          <dd>{device.memoryBytes ? gib(device.memoryBytes) + " GiB" : t("localModels.unknown")}</dd>
        </div>
      )}
      {(unified || gpu) && (
        <div className="cw-memory" title={hint + " · " + value}>
          <dt>
            <span title={gpu}>{gpu ?? label}</span>
            {percent !== null && <strong>{percent}%</strong>}
          </dt>
          <dd>
            {!unified && <span>{label} · </span>}
            {ratio !== null && used != null && (unified ? "≈ " : "") + gib(used) + " / "}
            {total ? gib(total) + " GiB" : t("localModels.unknown")}
            {ratio !== null && percent !== null ? (
              <span className="cw-memory-track" role="meter" aria-label={hint}
                aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent} aria-valuetext={value}>
                <span style={{ width: (ratio * 100) + "%" }} />
              </span>
            ) : (
              <span className="cw-memory-unavailable" role="img" aria-label={value}> — </span>
            )}
          </dd>
        </div>
      )}
    </>
  );
}

const errorKeys: Record<string, MessageKey> = {
  local_moss_cuda: "localModels.error.cuda",
  local_model_platform: "localModels.error.platform",
  local_runtime_in_use: "localModels.error.runtimeInUse",
  local_model_busy: "localModels.error.busy",
  local_model_disk: "localModels.error.disk",
  local_model_runtime: "localModels.error.runtime",
  local_model_download: "localModels.error.download",
  local_cuda_memory: "localModels.cuda.memory",
  local_cuda_probe: "localModels.cuda.probe",
  local_cuda_weights: "localModels.cuda.weights",
  local_model_start: "localModels.error.start",
};

const phaseKeys: Record<string, MessageKey> = {
  waiting_runtime: "localModels.phase.waitingRuntime",
  creating_environment: "localModels.phase.creatingEnvironment",
  installing_dependencies: "localModels.phase.installingDependencies",
  checking_environment: "localModels.phase.checkingEnvironment",
  resolving_files: "localModels.phase.resolvingFiles",
  downloading_weights: "localModels.phase.downloadingWeights",
  downloading_dependency: "localModels.phase.downloadingDependency",
  downloading_package: "localModels.phase.downloadingPackage",
  merging_adapter: "localModels.phase.mergingAdapter",
  finalizing_download: "localModels.phase.finalizingDownload",
  launching_process: "localModels.phase.launchingProcess",
  waiting_service: "localModels.phase.waitingService",
  checking_service: "localModels.phase.checkingService",
  registering_model: "localModels.phase.registeringModel",
};

function LocalModelsLoading() {
  const t = useT();
  return (
    <div role="status">
      <p>{t("localModels.loading")}</p>
      <div className="cw-local-wave" aria-hidden="true" />
    </div>
  );
}

const setupStages = [
  "localModels.stage.environment",
  "localModels.stage.weights",
  "localModels.stage.launch",
] as const;

function ComfySetupStages({ stage }: { stage: number }) {
  const t = useT();
  return (
    <div className="cw-setup-stages">
      <strong role="status">{t("localModels.stage.overall", { stage, total: setupStages.length })}</strong>
      <ol>
        {setupStages.map((key, index) => (
          <li key={key} aria-current={index + 1 === stage ? "step" : undefined} data-done={index + 1 < stage}>
            {t(key)}
          </li>
        ))}
      </ol>
    </div>
  );
}

function LocalDeploymentProgress({
  deployment,
  compact = false,
}: {
  deployment: LocalDeployment;
  compact?: boolean;
}) {
  const t = useT();
  if (!deploymentBusy(deployment.state)) return null;
  const metrics = localProgressMetrics(deployment);
  const phase = deployment.progress?.phase;
  const { sourceHost, fileHost } = deployment.progress ?? {};
  const merging = phase === "merging_adapter";
  const download = deployment.state === "downloading" && !merging;
  const fallback = metrics.completed === null ? deployment.progress?.percent : undefined;
  const completed = merging ? deployment.progress?.completed : fallback ?? metrics.completed;
  const total = merging ? deployment.progress?.total : fallback != null ? 100 : metrics.total;
  const measured = (download || merging) && completed != null && total != null && total > 0;
  const scope = phase === "downloading_package" ? t("localModels.stage.file")
    : phase === "downloading_weights" && deployment.progress?.step === "weights"
      ? t("localModels.stage.allWeights") : null;
  return (
    <div
      className="cw-local-operation"
      aria-label={t("localModels.deploymentProgress")}
    >
      <div className="cw-local-operation-phase">
        <span role="status">
          {t((phase && phaseKeys[phase]) || localStateKey(deployment))}
        </span>
        {metrics.elapsed !== null && (
          <small>{t("localModels.phaseElapsed", { time: metrics.elapsed })}</small>
        )}
        {merging && completed != null && total != null && (
          <strong>{completed} / {total}</strong>
        )}
        {download && (metrics.percent ?? fallback) != null && (
          <strong>{scope && `${scope} `}{metrics.percent ?? fallback}%</strong>
        )}
      </div>
      <div
        className="cw-local-wave"
        aria-hidden={measured || undefined}
        role={measured ? undefined : "progressbar"}
        aria-label={measured ? undefined : t("localModels.deploymentProgress")}
      />
      {measured && (
        <progress
          aria-label={scope ?? t(merging ? "localModels.phase.mergingAdapter" : "localModels.downloadProgress")}
          max={total}
          value={completed}
        />
      )}
      {download && fallback == null && (
        <div className="cw-local-transfer">
          <span>
            {metrics.completed === null
              ? t("localModels.waitingTransfer")
              : metrics.total === null
                ? formatTransferBytes(metrics.completed)
                : `${formatTransferBytes(metrics.completed)} / ${formatTransferBytes(metrics.total)}`}
          </span>
          <span>
            {t("localModels.downloadSpeed", {
              speed:
                metrics.speed === null
                  ? t("localModels.measuringSpeed")
                  : `${formatTransferBytes(metrics.speed)}/s`,
            })}
          </span>
        </div>
      )}
      {(phase === "downloading_dependency" || (!compact && phase === "downloading_package")) && deployment.progress?.artifact && (
        <small className="cw-local-operation-artifact">
          {deployment.progress.artifact}
        </small>
      )}
      {!compact && sourceHost && (
        <small className="cw-local-operation-artifact">
          {t("localModels.downloadSource", { host: sourceHost })}
        </small>
      )}
      {!compact && fileHost && fileHost !== sourceHost && (
        <small className="cw-local-operation-artifact">
          {t("localModels.fileHost", { host: fileHost })}
        </small>
      )}
    </div>
  );
}

type LibraryRecipe = LibraryModel["recipes"][number];
type Selection = LocalRecipe & LibraryRecipe;

function engineName(recipe: LibraryRecipe) {
  const engines: Record<string, string> = {
    "vllm-omni": "vLLM-Omni",
    comfyui: "ComfyUI",
  };
  const backends: Record<string, string> = { metal: "Metal", cuda: "CUDA" };
  return [
    engines[recipe.engine] ?? recipe.engine,
    backends[recipe.backend] ?? recipe.backend,
  ].join(" · ");
}

function selection(model: LibraryModel, recipe: LibraryRecipe): Selection {
  const task = recipe.capabilities[0];
  const operation =
    task === "asr" || task === "tts" || task === "music"
      ? task
      : model.kind === "video"
        ? "video"
        : "image";
  return {
    ...recipe,
    name: model.name,
    modelId: model.modelId,
    kind: model.kind,
    operation,
  };
}

function StoragePath({ label, path }: { label: string; path: string }) {
  const t = useT();
  const [copied, setCopied] = useState(false);
  const [failed, setFailed] = useState(false);
  const hint = t(copied ? "localModels.copied" : "localModels.copyPath");
  useEffect(() => {
    if (!copied) return;
    const timer = setTimeout(() => setCopied(false), 1800);
    return () => clearTimeout(timer);
  }, [copied]);
  return (
    <div className="cw-storage-path">
      <div>
        <strong>{label}</strong>
        <code>{path}</code>
        {failed && (
          <p role="alert">{t("canvas.workspace.toast.clipboardWriteFailed")}</p>
        )}
      </div>
      <button
        className="cw-settings-button cw-settings-button-icon"
        title={hint}
        aria-label={hint + " · " + label}
        onClick={async () => {
          try {
            await navigator.clipboard.writeText(path);
            setFailed(false);
            setCopied(true);
          } catch {
            setCopied(false);
            setFailed(true);
          }
        }}
      >
        <CanvasIcon name={copied ? "check" : "copy"} size={16} />
      </button>
    </div>
  );
}

function WeightInventory({
  deployments,
  library,
  onDeployments,
  onComfyRemove,
  refresh,
}: {
  deployments: LocalDeployment[];
  library: LibraryModel[];
  onDeployments: () => void;
  onComfyRemove: () => void;
  refresh: () => Promise<void>;
}) {
  const t = useT();
  const [items, setItems] = useState<CachedWeight[]>([]);
  const [revision, setRevision] = useState(0);
  const [loading, setLoading] = useState(true);
  const [confirm, setConfirm] = useState<CachedWeight | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [deleted, setDeleted] = useState(false);
  const comfy = library
    .flatMap((model) =>
      model.recipes
        .filter((recipe) => recipe.setup === "h3")
        .map((recipe) => ({
          name: model.name,
          deployment: deployments.find((item) => item.recipeId === recipe.id),
        })),
    )
    .find((item) => item.deployment?.totalBytes);
  const deployedNames = new Map(
    library.flatMap((model) =>
      model.recipes
        .filter((recipe) =>
          deployments.some((item) => item.recipeId === recipe.id),
        )
        .map((recipe) => [recipe.id, model.name] as const),
    ),
  );
  const changes = deployments.map((item) => item.id + item.state).join(",");
  useEffect(() => {
    let active = true;
    setLoading(true);
    setConfirm(null);
    setError("");
    cachedWeights()
      .then(
        (data) => {
          if (active) setItems(data);
        },
        (failure) => {
          if (active) setError(errorMessage(failure));
        },
      )
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [revision, changes]);
  async function remove(item: CachedWeight) {
    setPending(true);
    setDeleted(false);
    try {
      await deleteWeights(item);
      setDeleted(true);
      setRevision((value) => value + 1);
      await refresh();
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setPending(false);
      setConfirm(null);
    }
  }
  return (
    <div className="cw-weight-inventory">
      <header className="cw-local-heading">
        <p>{t("localModels.weightHint")}</p>
        <button
          className="cw-settings-button"
          disabled={pending || loading}
          onClick={() => {
            setDeleted(false);
            setRevision((value) => value + 1);
            void refresh();
          }}
        >
          {t("models.reload")}
        </button>
      </header>
      {error && <p role="alert">{error}</p>}
      {deleted && <p role="status">{t("localModels.deleted")}</p>}
      {loading ? (
        <LocalModelsLoading />
      ) : (
        !error &&
        !items.length &&
        !comfy && <p role="status">{t("localModels.emptyWeights")}</p>
      )}
      {comfy && (
        <article>
          <strong>{comfy.name}</strong>
          <span>{formatTransferBytes(comfy.deployment!.totalBytes!)}</span>
          <button
            className="cw-settings-button"
            disabled={deploymentBusy(comfy.deployment!.state)}
            onClick={onComfyRemove}
          >
            {t("localModels.remove")}
          </button>
        </article>
      )}
      {!loading &&
        !error &&
        items.map((item) => (
          <article key={item.path}>
            <div>
              <strong>{item.modelId.split("/").pop()}</strong>
              <small title={item.revision}>
                {t("localModels.version")} {item.revision.slice(0, 12)}
              </small>
            </div>
            <span>{formatTransferBytes(item.bytes)}</span>
            <span title={item.inUse ? t("localModels.usedHint") : undefined}>
              {t(
                !item.complete
                  ? "localModels.incomplete"
                  : item.inUse
                    ? "localModels.inUse"
                    : "localModels.cached",
              )}
            </span>
            {item.inUse ? (
              <button
                className="cw-settings-button cw-settings-button-quiet"
                title={t("localModels.usedHint")}
                onClick={onDeployments}
              >
                {item.recipeIds
                  .map((id) => deployedNames.get(id))
                  .filter(Boolean)
                  .join(", ")}
                <CanvasIcon name="chevronRight" size={15} />
              </button>
            ) : !item.cleanupAvailable ? (
              <small>{t("localModels.cleanupUnavailable")}</small>
            ) : (
              <button
                className="cw-settings-button"
                disabled={pending}
                onClick={() => {
                  setDeleted(false);
                  setConfirm(item);
                }}
              >
                {t("localModels.deleteWeights")}
              </button>
            )}
            <details>
              <summary>{t("localModels.weightLocation")}</summary>
              <StoragePath label={item.modelId} path={item.path} />
            </details>
            {confirm === item && (
              <div className="cw-local-remove" role="alert">
                <p>{t("localModels.weightWarning")}</p>
                <button
                  className="cw-settings-button"
                  disabled={pending}
                  onClick={() => void remove(item)}
                >
                  {t("localModels.confirmRemove")}
                </button>
                <button
                  className="cw-settings-button cw-settings-button-quiet"
                  disabled={pending}
                  onClick={() => setConfirm(null)}
                >
                  {t("models.cancel")}
                </button>
              </div>
            )}
          </article>
        ))}
    </div>
  );
}

export function LocalModelsPanel({
  client,
  initialKind,
  assistant,
}: {
  assistant?: string;
  client: LocalModelsClient;
  initialKind: string | null;
}) {
  const t = useT();
  const [kind, setKind] = useState(
    initialKind === "image" ||
      initialKind === "audio" ||
      initialKind === "video"
      ? initialKind
      : "all",
  );
  const [resume, setResume] = useState(returnToSetup);
  const [storageOpen, setStorageOpen] = useState(false);
  const [wizard, setWizard] = useState<Selection | null>(null);
  const [view, setView] = useState<
    "library" | "deployments" | "engines" | "weightManager"
  >("library");
  const [query, setQuery] = useState("");
  const [list, setList] = useState(false);
  const [onlyLora, setOnlyLora] = useState(false);
  const [acceleration, setAcceleration] = useState<Record<string, boolean>>({});
  const [showAll, setShowAll] = useState(false);
  const [selected, setSelected] = useState<Record<string, string>>({});
  const [dialog, setDialog] = useState<"install" | "remove" | null>(null);
  useEffect(client.watchLibrary, [client.watchLibrary]);
  const [pending, setPending] = useState<string | null>(null);
  const [removing, setRemoving] = useState<string | null>(null);
  const [failure, setFailure] = useState("");
  const snapshot = client.snapshot;
  useEffect(() => {
    if (!resume || !snapshot?.library) return;
    for (const model of snapshot.library) {
      const recipe = model.recipes.find(item => item.id === resume.recipe && item.memoryProfile);
      if (recipe) {
        setWizard(selection(model, recipe));
        if (resume.accelerated !== undefined) setAcceleration({ [recipe.id]: resume.accelerated });
        break;
      }
    }
    finishReturn();
    setResume(undefined);
  }, [snapshot?.library, resume]);
  const target = wizard ? snapshot?.deployments.find(item => item.recipeId === wizard.id) : undefined;
  const checkSpace = wizard?.memoryProfile && !target?.installed && !(target && deploymentBusy(target.state));
  const space = useInstallationSpace(checkSpace ? wizard.id : undefined,
    (wizard && acceleration[wizard.id]) ?? target?.accelerated ?? true);
  const operate = async (id: string, run: () => Promise<void>) => {
    setPending(id);
    setFailure("");
    try {
      await run();
    } catch (error) {
      setFailure(errorMessage(error));
    } finally {
      setPending(null);
    }
  };
  if (!snapshot?.library)
    return (
      <section className="cw-omni-models" aria-busy={!client.error}>
        {client.error ? <p role="status">{client.error}</p> : <LocalModelsLoading />}
        {client.error && (
          <button
            className="cw-settings-button"
            onClick={() => void client.refresh()}
          >
            {t("models.reload")}
          </button>
        )}
      </section>
    );
  const recipes = snapshot.library.flatMap((model) => model.recipes);
  const supported = recipes.some((recipe) => recipe.platformSupported);
  const engineKey = (recipe: LibraryRecipe) => JSON.stringify([recipe.engine, recipe.backend]);
  const engines = [...new Map(recipes.map((r) => [engineKey(r), r])).values()];
  const storageLabels = new Map<string, string>();
  for (const model of snapshot.library) {
    for (const recipe of model.recipes) {
      storageLabels.set(recipe.id, model.name + " · " + engineName(recipe));
    }
  }
  const engineLabel = (name: string) => {
    const engine = engines.find((item) => item.engine === name && item.platformSupported);
    return engine ? engineName(engine) : name;
  };
  const filters = [
    ["all", "localModels.all"],
    ["installed", "localModels.installed"],
    ["image", "models.category.imageShort"],
    ["video", "models.category.videoShort"],
    ["audio", "models.category.audioShort"],
  ] as const;
  const deployments = new Map(
    snapshot.deployments.map((item) => [item.recipeId, item]),
  );
  const setupAction = target?.installed ? "start" : "deploy";
  const targetBusy = target && deploymentBusy(target.state);
  const setupStage = target && wizard?.engine === "comfyui" && wizard.kind === "image"
    ? comfySetupStage(target) : null;

  const managing = view === "deployments";
  const hasMergedLora = (setup: string, kind: string) =>
    setup === "cuda" && kind === "image";
  const supportsLora = (r: LibraryRecipe, modelKind: string) =>
    Boolean(r.acceleration) || hasMergedLora(r.setup, modelKind);
  const matches = snapshot.library.flatMap((model) => {
    if (managing)
      return model.recipes
        .filter((r) => deployments.has(r.id))
        .map((r) => ({ recipe: selection(model, r), options: [r] }));
    if (kind !== "all" && kind !== "installed" && kind !== model.kind)
      return [];
    const options = model.recipes.filter(
      (r) =>
        (!onlyLora || supportsLora(r, model.kind)) &&
        (showAll || !supported || r.platformSupported) &&
        (kind !== "installed" || deployments.get(r.id)?.installed) &&
        [model.name, model.modelId, modelRepository(model.modelId), engineName(r)].some((text) =>
          text.toLowerCase().includes(query.trim().toLowerCase()),
        ),
    );
    const recipe =
      options.find((r) => r.id === selected[model.modelId]) ??
      options.find((r) => deployments.has(r.id)) ??
      options.find((r) => r.platformSupported) ??
      options[0];
    return recipe ? [{ recipe: selection(model, recipe), options }] : [];
  });
  const open = (recipe: Selection) => {
    if (recipe.setup === "h3") setDialog("install");
    else { setStorageOpen(false); setWizard(recipe); }
  };

  function accelerated(recipe: Selection) {
    if (!recipe.acceleration) return undefined;
    const deployment = deployments.get(recipe.id);
    if (
      deployment?.state === "ready" ||
      (deployment && deploymentBusy(deployment.state))
    )
      return deployment.accelerated ?? true;
    return acceleration[recipe.id] ?? deployment?.accelerated ?? true;
  }

  function downloadSize(recipe: Selection) {
    if (!recipe.downloadBytes) return t("localModels.sizeUnknown");
    const skipped = accelerated(recipe) === false ? (recipe.adapterBytes ?? 0) : 0;
    return `${gib(recipe.downloadBytes - skipped)} GiB`;
  }

  function loraSwitch(recipe: Selection) {
    const merged = hasMergedLora(recipe.setup, recipe.kind);
    if (!recipe.acceleration && !merged) return null;
    const deployment = deployments.get(recipe.id);
    const enabled = merged || accelerated(recipe);
    const missing = enabled && recipe.acceleration === "missing";
    const label = t(recipe.engine === "comfyui" ? "localModels.turbo" : "localModels.lora");
    return (
      <label
        className="cw-lora"
        title={t(
          merged
            ? "localModels.cuda.mergedLora"
            : missing
              ? "localModels.loraMissing"
              : "localModels.loraHint",
        )}
      >
        <input
          type="checkbox"
          role="switch"
          aria-label={label}
          checked={enabled ?? false}
          disabled={
            merged ||
            !recipe.platformSupported ||
            pending !== null ||
            deployment?.state === "ready" ||
            !!(deployment && deploymentBusy(deployment.state))
          }
          onChange={(event) =>
            setAcceleration({
              ...acceleration,
              [recipe.id]: event.target.checked,
            })
          }
        />
        {label}
        <small>
          {t(
            missing
              ? "localModels.loraMissing"
              : enabled
                ? "localModels.fourSteps"
                : "localModels.standardSteps",
          )}
        </small>
      </label>
    );
  }

  function deviceSummary() {
    const profileLabels = {
      bf16: "localModels.profile.bf16",
      int8: "localModels.profile.int8",
      "int8-lowvram": "localModels.profile.lowVram",
    } as const;
    return (
      <dl className="cw-local-facts">
        <div>
          <dt>{t("localModels.device")}</dt>
          <dd>
            {snapshot!.device.platform === "Darwin"
              ? "macOS"
              : snapshot!.device.platform}{" "}
            · {snapshot!.device.arch}
          </dd>
        </div>
        <MemoryFacts key={snapshot!.device.platform} device={snapshot!.device} />
        {wizard?.engine !== "comfyui" && (
          <>
            <div>
              <dt>{t("localModels.runtimeFreeDisk")}</dt>
              <dd>{gib(snapshot!.device.runtimeFreeBytes)} GiB</dd>
            </div>
            <div>
              <dt>{t("localModels.weightsFreeDisk")}</dt>
              <dd>{gib(snapshot!.device.weightsFreeBytes)} GiB</dd>
            </div>
          </>
        )}
        {wizard?.memoryProfile && (
          <div>
            <dt>{t("localModels.autoProfile")}</dt>
            <dd>{t(profileLabels[wizard.memoryProfile])}</dd>
          </div>
        )}
        {wizard && (
          <div>
            <dt>{t("localModels.engine")}</dt>
            <dd>{engineName(wizard)}</dd>
          </div>
        )}
      </dl>
    );
  }

  return (
    <section className="cw-omni-models" aria-label={t("localModels.title")}>
      {!supported && (
        <p className="cw-settings-notice" role="status">
          {t("localModels.unsupported")}
        </p>
      )}
      {(failure || client.error) && (
        <p className="cw-model-feedback" role="alert">
          {failure || client.error}
        </p>
      )}
      {dialog && (
        <H3DeploymentDialog
          remove={dialog === "remove"}
          reload={client.refresh}
          close={() => {
            setDialog(null);
            void client.refresh();
          }}
        />
      )}
      {!wizard && (
        <nav className="cw-library-tabs" aria-label={t("localModels.title")}>
          {(
            ["library", "deployments", "engines", "weightManager"] as const
          ).map((tab) => (
            <button
              key={tab}
              aria-pressed={view === tab}
              onClick={() => {
                setRemoving(null);
                setView(tab);
              }}
            >
              {t(("localModels." + tab) as MessageKey)}
            </button>
          ))}
        </nav>
      )}
      {!wizard && (
        <div className="cw-host-info" aria-label={t("localModels.hostInfo")}>
          {deviceSummary()}
        </div>
      )}
      {view === "engines" ? (
        <div className="cw-engine-list">
          {engines.map((engine) => (
            <article key={engineKey(engine)}>
              <header>
                <CanvasIcon name="cube" size={20} />
                <h4>{engineName(engine)}</h4>
                <span data-supported={engine.platformSupported}>
                  {t(
                    engine.platformSupported
                      ? "localModels.supported"
                      : "localModels.otherPlatform",
                  )}
                </span>
              </header>
              <p>{engine.requirement}</p>
              {engine.engine === "vllm-omni" && engine.platformSupported && (
                <small>
                  {t("localModels.runtimeVersion")} · {snapshot.runtime.id}
                </small>
              )}
              <ul>
                {snapshot
                  .library!.filter((model) =>
                    model.recipes.some((r) => engineKey(r) === engineKey(engine)),
                  )
                  .map((model) => (
                    <li key={model.modelId}>
                      <LocalModelIcon modelId={model.modelId} kind={model.kind} size={16} />
                      {model.name}
                    </li>
                  ))}
              </ul>
              <button
                className="cw-settings-button"
                onClick={() => {
                  setQuery(engineName(engine));
                  setKind("all");
                  setOnlyLora(false);
                  setShowAll(!engine.platformSupported);
                  setView("library");
                }}
              >
                {t("localModels.viewModels")}
              </button>
            </article>
          ))}
        </div>
      ) : view === "weightManager" ? (
        <WeightInventory
          deployments={snapshot.deployments}
          library={snapshot.library}
          onDeployments={() => setView("deployments")}
          refresh={client.refresh}
          onComfyRemove={() => setDialog("remove")}
        />
      ) : wizard ? (
        <>
          <button
            className="cw-settings-button cw-settings-button-quiet cw-local-back"
            onClick={() => setWizard(null)}
          >
            {t("localModels.back")}
          </button>
          <header className="cw-local-heading">
            <div>
              <h3>{t("localModels.deployTitle", { name: wizard.name })}</h3>
              <p>{t("localModels.wizardHint")}</p>
            </div>
            {loraSwitch(wizard)}
          </header>
          {deviceSummary()}
          {wizard.engine === "comfyui" && wizard.kind === "image" && (
            <p className="cw-local-note">{t("localModels.mossWindows")}</p>
          )}
          <dl className="cw-local-facts">
            <div>
              <dt>{t("localModels.weights")}</dt>
              <dd><HuggingFaceLink modelId={wizard.modelId} /></dd>
            </div>
            <div>
              <dt>{t(wizard.setup === "standard" || wizard.setup === "cuda" ? "localModels.downloadSize" : "localModels.weightSize")}</dt>
              <dd>
                {target?.totalBytes && !wizard.adapterBytes
                  ? `${gib(target.totalBytes)} GiB`
                  : downloadSize(wizard)}
              </dd>
            </div>
          </dl>
          {checkSpace && (
            <div className="cw-local-space" aria-live="polite">
              {space.rows?.map((row, index) => (
                <p key={index} role={row.deficitBytes ? "alert" : "status"}>
                  {t("localModels.disk.plan", {
                    volume: row.volume,
                    weights: diskSize(row.weightsBytes),
                    runtime: diskSize(row.runtimeBytes),
                    required: diskSize(row.requiredBytes),
                    free: diskSize(row.freeBytes),
                  })}{" "}
                  {row.deficitBytes > 0 && t("localModels.disk.short", { amount: diskSize(row.deficitBytes) })}
                </p>
              )) ?? t(space.rows === null ? "localModels.disk.failed" : "localModels.disk.checking")}
              {space.rows !== undefined && (
                <button className="cw-settings-button" onClick={space.recheck}>
                  {t("localModels.disk.recheck")}
                </button>
              )}
            </div>
          )}
          {checkSpace && (
            <section className="cw-model-storage">
              <button className="cw-settings-button" aria-expanded={storageOpen}
                onClick={() => setStorageOpen(!storageOpen)}>
                {t(storageOpen ? "settings.storageBack" : "settings.storageChange")}
              </button>
              {storageOpen && <>
                <p>{t("settings.storageExplain")}</p>
                <WorkspaceSettings setup={{ recipe: wizard.id, accelerated: accelerated(wizard), assistant }}
                  onChanged={() => {
                    space.recheck();
                    void client.refresh();
                  }} />
              </>}
            </section>
          )}
          {hasMergedLora(wizard.setup, wizard.kind) && (
            <p className="cw-local-note">{t("localModels.cuda.mergeSpace")}</p>
          )}
          {wizard.dependencies.length > 0 && (
            <p className="cw-local-note">
              {t("localModels.dependency")} · {wizard.dependencies.join(", ")}
            </p>
          )}
          {wizard.referenceAudio && (
            <p className="cw-local-note">{t("localModels.voiceHint")}</p>
          )}
          {!target && wizard.engine === "comfyui" && wizard.kind === "image" ? (
            <ol className="cw-omni-steps">{setupStages.map(key => <li key={key}>{t(key)}</li>)}</ol>
          ) : !target && <ol className="cw-omni-steps">
            {[
              "localModels.step.environment",
              "localModels.step.download",
              "localModels.step.start",
              "localModels.step.register",
            ].map((key) => (
              <li key={key}>{t(key as MessageKey)}</li>
            ))}
          </ol>}
          {target && (
            <div className="cw-omni-progress">
              {setupStage ? <ComfySetupStages stage={setupStage} /> : (!targetBusy || (target.progress?.phase && phaseKeys[target.progress.phase])) && (
                <strong role="status">{t(target.state === "failed" ? "localLogs.setupFailed" : localStateKey(target))}</strong>
              )}
              <LocalDeploymentProgress deployment={target} />
              {target.errorCode && (
                <p>
                  {t(
                    errorKeys[target.errorCode] ?? "localModels.error.generic",
                  )}
                </p>
              )}
              {target.state === "ready" && (
                <p>
                  {t(
                    wizard.operation === "asr"
                      ? "localModels.asrReady"
                      : "localModels.readyHint",
                  )}
                </p>
              )}
            </div>
          )}
          {wizard.platformSupported && (
            <DeploymentLogs wizard key={wizard.id} recipe={wizard.id} engine={engineName(wizard)}
              device={snapshot.device} deployment={target} />
          )}
          <div className="cw-local-actions cw-local-wizard-actions">
            {targetBusy && wizard.engine === "comfyui" ? null : targetBusy ? (
              <button
                className="cw-settings-button"
                disabled={
                  !wizard.actions.includes("stop") ||
                  pending !== null ||
                  target.state === "stopping"
                }
                onClick={() =>
                  void operate(wizard.id, () =>
                    client.execute(wizard.id, "stop", target!.id),
                  )
                }
              >
                {t("localModels.cancelDeployment")}
              </button>
            ) : target?.state === "ready" ? (
              <button
                className="cw-settings-button cw-settings-button-primary"
                onClick={() => setWizard(null)}
              >
                {t("localModels.done")}
              </button>
            ) : (
              <button
                className="cw-settings-button cw-settings-button-primary"
                disabled={
                  space.blocked ||
                  !wizard.platformSupported ||
                  !wizard.actions.includes(setupAction) ||
                  pending !== null
                }
                onClick={() =>
                  void operate(wizard.id, () =>
                    client.execute(
                      wizard.id,
                      setupAction,
                      target?.installed ? target.id : undefined,
                      accelerated(wizard),
                    ),
                  )
                }
              >
                {t(
                  target?.state === "failed" ? "localLogs.retry" : target?.installed
                    ? "localModels.start"
                    : "localModels.deploy",
                )}
              </button>
            )}
          </div>
        </>
      ) : (
        <>
          {managing ? (
            <div className="cw-local-heading">
              <p>
                {t(
                  matches.length
                    ? "localModels.deploymentHint"
                    : "localModels.emptyDeployments",
                )}
              </p>
              <button
                className="cw-settings-button"
                onClick={() => {
                  setView("library");
                  setKind("all");
                  setOnlyLora(false);
                  setQuery("");
                }}
              >
                {t("localModels.seeLibrary")}
              </button>
            </div>
          ) : (
            <div className="cw-library-tools">
              <nav
                className="cw-library-filters"
                aria-label={t("models.categories")}
              >
                {filters.map(([id, label]) => (
                  <button
                    key={id}
                    aria-pressed={kind === id}
                    onClick={() => setKind(id)}
                  >
                    {t(label)}
                  </button>
                ))}
              </nav>
              {snapshot.library.some((m) => m.recipes.some((r) => supportsLora(r, m.kind))) && (
                <label className="cw-library-compat">
                  <input
                    type="checkbox"
                    checked={onlyLora}
                    onChange={(event) => setOnlyLora(event.target.checked)}
                  />
                  {t("localModels.filterLora")}
                </label>
              )}
              {supported && recipes.some((r) => !r.platformSupported) && (
                <label className="cw-library-compat">
                  <input
                    type="checkbox"
                    checked={showAll}
                    onChange={(event) => setShowAll(event.target.checked)}
                  />
                  {t("localModels.includeOther")}
                </label>
              )}
              <label className="cw-library-search">
                <CanvasIcon name="search" size={16} />
                <input
                  type="search"
                  value={query}
                  aria-label={t("localModels.search")}
                  placeholder={t("localModels.search")}
                  onChange={(event) => setQuery(event.target.value)}
                />
              </label>
              <div className="cw-view-switch">
                {(["cards", "list"] as const).map((mode) => (
                  <button
                    key={mode}
                    aria-pressed={list === (mode === "list")}
                    aria-label={t(`localModels.${mode}`)}
                    title={t(`localModels.${mode}`)}
                    onClick={() => setList(mode === "list")}
                  >
                    <CanvasIcon
                      name={mode === "cards" ? "grid" : "list"}
                      size={17}
                    />
                  </button>
                ))}
              </div>
              <button
                className="cw-settings-button cw-settings-button-icon cw-library-reload"
                title={t("models.reload")}
                aria-label={t("models.reload")}
                onClick={() => void client.refresh()}
              >
                <CanvasIcon name="refresh" size={17} />
              </button>
            </div>
          )}
          {!managing && !matches.length && (
            <p role="status">{t("models.localH3.emptyFilter")}</p>
          )}
          <div
            className="cw-local-grid"
            data-list={managing || list}
            data-managing={managing}
          >
            {matches.map(({ recipe, options }) => {
              const deployment = deployments.get(recipe.id);
              const busy = deployment && deploymentBusy(deployment.state);
              const stage = deployment && recipe.engine === "comfyui" && recipe.kind === "image"
                ? comfySetupStage(deployment) : null;
              const logDirectory =
                snapshot.directories?.[recipe.id]?.logs ??
                snapshot.directories?.[recipe.engine]?.logs;
              return (
                <article
                  className="cw-local-card"
                  key={managing ? recipe.id : recipe.modelId}
                >
                  <div className="cw-local-card-heading">
                    <LocalModelIcon modelId={recipe.modelId} kind={recipe.kind} />
                    <div>
                      <h4>
                        <HuggingFaceLink modelId={recipe.modelId} name={recipe.name} />
                      </h4>
                      <p>{t(`localModels.operation.${recipe.operation}`)}</p>
                    </div>
                  </div>
                  <div className="cw-card-engine">
                    {options.length > 1 ? (
                      <select
                        aria-label={t("localModels.engine")}
                        value={recipe.id}
                        onChange={(e) =>
                          setSelected({
                            ...selected,
                            [recipe.modelId]: e.target.value,
                          })
                        }
                      >
                        {options.map((option) => (
                          <option key={option.id} value={option.id}>
                            {engineName(option)}
                          </option>
                        ))}
                      </select>
                    ) : (
                      <p className="cw-local-model-id" title={recipe.modelId}>
                        {engineName(recipe)}
                      </p>
                    )}
                    {recipe.experimental && (
                      <span className="cw-local-badge">
                        {t("localModels.experimental")}
                      </span>
                    )}
                    {(managing || list) && loraSwitch(recipe)}
                    {!recipe.platformSupported && (
                      <p>
                        {recipe.requirement || t("localModels.unavailable")}
                      </p>
                    )}
                  </div>
                  {!managing && !list && loraSwitch(recipe)}
                  <div className="cw-local-card-status" role="status">
                    <span data-ready={deployment?.state === "ready"}>
                      {stage && `${stage}/${setupStages.length} · `}
                      {deployment
                        ? t(localStateKey(deployment))
                        : t("localModels.notInstalled")}
                    </span>
                    <small>
                      {downloadSize(recipe)}
                    </small>
                  </div>
                  {deployment && (
                    <LocalDeploymentProgress deployment={deployment} compact />
                  )}
                  {deployment?.errorCode && (
                    <p className="cw-model-feedback">
                      {t(
                        errorKeys[deployment.errorCode] ??
                          "localModels.error.generic",
                      )}
                    </p>
                  )}
                  <div className="cw-local-actions">
                    {!deployment ||
                    deployment.state === "failed" ||
                    deployment.state === "stopped" ? (
                      <button
                        className="cw-settings-button cw-settings-button-primary"
                        disabled={
                          !recipe.platformSupported ||
                          !recipe.actions.includes(
                            deployment?.installed ? "start" : "deploy",
                          ) ||
                          pending !== null
                        }
                        onClick={() =>
                          (managing || recipe.setup === "h3") &&
                          deployment?.installed
                            ? void operate(recipe.id, () =>
                                client.execute(
                                  recipe.id,
                                  "start",
                                  deployment.id,
                                  accelerated(recipe),
                                ),
                              )
                            : open(recipe)
                        }
                      >
                        {t(
                          deployment?.installed
                            ? "localModels.start"
                            : deployment
                              ? "localModels.resume"
                              : "localModels.setUp",
                        )}
                      </button>
                    ) : !recipe.actions.includes("stop") ||
                      (recipe.engine === "comfyui" && busy) ? null : (
                      <button
                        className="cw-settings-button"
                        disabled={
                          pending !== null || deployment.state === "stopping"
                        }
                        onClick={() =>
                          void operate(recipe.id, () =>
                            client.execute(recipe.id, "stop", deployment.id),
                          )
                        }
                      >
                        {t(
                          busy
                            ? "localModels.cancelDeployment"
                            : "localModels.stop",
                        )}
                      </button>
                    )}
                    {managing &&
                      recipe.actions.includes("restart") &&
                      deployment &&
                      (deployment.state === "ready" ||
                        deployment.state === "running") && (
                        <button
                          className="cw-settings-button"
                          disabled={pending !== null}
                          onClick={() =>
                            void operate(recipe.id, () =>
                              client.execute(
                                recipe.id,
                                "restart",
                                deployment.id,
                              ),
                            )
                          }
                        >
                          {t("localModels.restart")}
                        </button>
                      )}
                    {deployment && (
                      <button
                        className="cw-settings-button cw-settings-button-quiet"
                        onClick={() => open(recipe)}
                      >
                        {t("localModels.details")}
                      </button>
                    )}
                    {deployment &&
                      !busy &&
                      recipe.actions.includes("remove") && (
                        <button
                          className="cw-settings-button cw-settings-button-quiet"
                          disabled={pending !== null}
                          onClick={() =>
                            recipe.setup === "h3"
                              ? setDialog("remove")
                              : setRemoving(deployment.id)
                          }
                        >
                          {t("localModels.remove")}
                        </button>
                      )}
                  </div>
                  {managing && logDirectory && (
                    <DeploymentLogs key={recipe.id} recipe={recipe.id} engine={engineName(recipe)}
                      device={snapshot.device} deployment={deployment} />
                  )}
                  {removing === deployment?.id && (
                    <div className="cw-local-remove" role="alert">
                      <p>{t("localModels.removeHint")}</p>
                      <button
                        className="cw-settings-button"
                        disabled={pending !== null}
                        onClick={() =>
                          void operate(recipe.id, async () => {
                            await client.execute(
                              recipe.id,
                              "remove",
                              deployment.id,
                            );
                            setRemoving(null);
                          })
                        }
                      >
                        {t("localModels.confirmRemove")}
                      </button>
                      <button
                        className="cw-settings-button cw-settings-button-quiet"
                        onClick={() => setRemoving(null)}
                      >
                        {t("models.cancel")}
                      </button>
                    </div>
                  )}
                </article>
              );
            })}
          </div>
          {!managing && snapshot.device.supported && (
            <p className="cw-local-note">
              {recipes.some((r) => r.setup === "cuda" && r.platformSupported)
                ? t("localModels.cuda.hint")
                : <>{t("localModels.listHint")} {t("localModels.switchHint")}</>}
            </p>
          )}
        </>
      )}
      {(view === "weightManager" || wizard) &&
        Object.entries(snapshot.directories ?? {})
          .filter(([key]) => !wizard || key === (snapshot.directories?.[wizard.id] ? wizard.id : wizard.engine))
          .map(([engine, paths]) => (
            <details
              key={engine + view}
              className="cw-local-storage"
              open={view === "weightManager"}
            >
              <summary>
                {t("localModels.storage")} ·{" "}
                {storageLabels.get(engine) ?? engineLabel(engine)}
              </summary>
              <StoragePath
                label={t(
                  engine === "vllm-omni"
                    ? "localModels.weightsDirectory"
                    : "localModels.weights",
                )}
                path={paths.weights}
              />
              <StoragePath
                label={t("localModels.runtimeDirectory")}
                path={paths.runtime}
              />
              {engine === "vllm-omni" && <p>{t("localModels.logHint")}</p>}
            </details>
          ))}
    </section>
  );
}
