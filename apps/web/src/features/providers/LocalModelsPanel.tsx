import { useEffect, useState } from "react";
import { errorMessage } from "../../backend/api.ts";
import {
  deploymentBusy,
  cachedWeights,
  deleteWeights,
  type CachedWeight,
  type LocalModelsClient,
  type LibraryModel,
  type LocalRecipe,
  type DeploymentState,
  type LocalDeployment,
} from "../../backend/localModels.ts";
import {
  formatTransferBytes,
  localProgressMetrics,
} from "../../backend/localModelProgress.ts";
import { useT } from "../../i18n/I18nProvider.tsx";
import type { MessageKey } from "../../i18n/types.ts";
import { H3DeploymentDialog } from "../canvas/LocalModelSettings";
import { CanvasIcon } from "../canvas/CanvasIcon.tsx";
import "./local-models.css";

export const localStateKey = (state: DeploymentState): MessageKey =>
  `localModels.state.${state}`;
const gib = (bytes: number) => (bytes / 1024 ** 3).toFixed(1);
const errorKeys: Record<string, MessageKey> = {
  local_model_platform: "localModels.error.platform",
  local_model_busy: "localModels.error.busy",
  local_model_disk: "localModels.error.disk",
  local_model_runtime: "localModels.error.runtime",
  local_model_download: "localModels.error.download",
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
  finalizing_download: "localModels.phase.finalizingDownload",
  launching_process: "localModels.phase.launchingProcess",
  waiting_service: "localModels.phase.waitingService",
  checking_service: "localModels.phase.checkingService",
  registering_model: "localModels.phase.registeringModel",
};

function LocalDeploymentProgress({
  deployment,
}: {
  deployment: LocalDeployment;
}) {
  const t = useT();
  if (!deploymentBusy(deployment.state)) return null;
  const metrics = localProgressMetrics(deployment);
  const download = deployment.state === "downloading";
  const phase = deployment.progress?.phase;
  return (
    <div
      className="cw-local-operation"
      aria-label={t("localModels.deploymentProgress")}
    >
      <div className="cw-local-operation-phase" role="status">
        <span>
          {t((phase && phaseKeys[phase]) || localStateKey(deployment.state))}
        </span>
        {download && metrics.percent !== null && (
          <strong>{metrics.percent}%</strong>
        )}
      </div>
      {download && metrics.completed !== null && metrics.total !== null ? (
        <progress
          aria-label={t("localModels.downloadProgress")}
          max={metrics.total}
          value={metrics.completed}
        />
      ) : (
        <progress aria-label={t("localModels.deploymentProgress")} />
      )}
      {download && (
        <div className="cw-local-transfer">
          <span>
            {metrics.completed !== null && metrics.total !== null
              ? `${formatTransferBytes(metrics.completed)} / ${formatTransferBytes(metrics.total)}`
              : t("localModels.waitingTransfer")}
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
      {phase === "downloading_dependency" && deployment.progress?.artifact && (
        <small className="cw-local-operation-artifact">
          {deployment.progress.artifact}
        </small>
      )}
      {metrics.elapsed !== null && (
        <small>
          {t("localModels.phaseElapsed", { time: metrics.elapsed })}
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
    task === "asr" || task === "tts"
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
        <p role="status">{t("localModels.loading")}</p>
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
}: {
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
  const [wizard, setWizard] = useState<Selection | null>(null);
  const [view, setView] = useState<
    "library" | "deployments" | "engines" | "weightManager"
  >("library");
  const [query, setQuery] = useState("");
  const [logId, setLogId] = useState<string | null>(null);
  const [list, setList] = useState(false);
  const [showAll, setShowAll] = useState(false);
  const [selected, setSelected] = useState<Record<string, string>>({});
  const [dialog, setDialog] = useState<"install" | "remove" | null>(null);
  useEffect(client.watchLibrary, [client.watchLibrary]);
  const [pending, setPending] = useState<string | null>(null);
  const [removing, setRemoving] = useState<string | null>(null);
  const [failure, setFailure] = useState("");
  const snapshot = client.snapshot;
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
        <p role="status">{client.error || t("localModels.loading")}</p>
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
  const engines = [...new Map(recipes.map((r) => [r.engine, r])).values()];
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
  const target = wizard ? deployments.get(wizard.id) : undefined;
  const targetBusy = target && deploymentBusy(target.state);

  const managing = view === "deployments";
  const matches = snapshot.library.flatMap((model) => {
    if (managing)
      return model.recipes
        .filter((r) => deployments.has(r.id))
        .map((r) => ({ recipe: selection(model, r), options: [r] }));
    if (kind !== "all" && kind !== "installed" && kind !== model.kind)
      return [];
    const options = model.recipes.filter(
      (r) =>
        (showAll || !supported || r.platformSupported) &&
        (kind !== "installed" || deployments.get(r.id)?.installed) &&
        [model.name, model.modelId, engineName(r)].some((text) =>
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
    else setWizard(recipe);
  };

  function deviceSummary() {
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
        <div>
          <dt>
            {t(
              snapshot!.device.platform === "Darwin"
                ? "localModels.memory"
                : "models.localH3.checkRam",
            )}
          </dt>
          <dd>
            {snapshot!.device.memoryBytes === null
              ? t("localModels.unknown")
              : `${gib(snapshot!.device.memoryBytes)} GiB`}
          </dd>
        </div>
        <div>
          <dt>{t("localModels.runtimeFreeDisk")}</dt>
          <dd>{gib(snapshot!.device.runtimeFreeBytes)} GiB</dd>
        </div>
        <div>
          <dt>{t("localModels.weightsFreeDisk")}</dt>
          <dd>{gib(snapshot!.device.weightsFreeBytes)} GiB</dd>
        </div>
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
                setLogId(null);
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
            <article key={engine.engine}>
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
              {engine.engine === "vllm-omni" && (
                <small>
                  {t("localModels.runtimeVersion")} · {snapshot.runtime.id}
                </small>
              )}
              <ul>
                {snapshot
                  .library!.filter((model) =>
                    model.recipes.some((r) => r.engine === engine.engine),
                  )
                  .map((model) => (
                    <li key={model.modelId}>
                      <CanvasIcon name={model.kind} size={16} />
                      {model.name}
                    </li>
                  ))}
              </ul>
              <button
                className="cw-settings-button"
                onClick={() => {
                  setQuery(engineName(engine));
                  setKind("all");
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
          </header>
          {deviceSummary()}
          <dl className="cw-local-facts">
            <div>
              <dt>{t("localModels.weights")}</dt>
              <dd>{wizard.modelId}</dd>
            </div>
            <div>
              <dt>{t("localModels.downloadSize")}</dt>
              <dd>
                {target?.totalBytes || wizard.downloadBytes
                  ? `${gib(target?.totalBytes || wizard.downloadBytes!)} GiB`
                  : t("localModels.sizeUnknown")}
              </dd>
            </div>
          </dl>
          {wizard.dependencies.length > 0 && (
            <p className="cw-local-note">
              {t("localModels.dependency")} · {wizard.dependencies.join(", ")}
            </p>
          )}
          {wizard.experimental && (
            <p className="cw-local-note">{t("localModels.experimentalHint")}</p>
          )}
          {wizard.referenceAudio && (
            <p className="cw-local-note">{t("localModels.voiceHint")}</p>
          )}
          <ol className="cw-omni-steps">
            {[
              "localModels.step.environment",
              "localModels.step.download",
              "localModels.step.start",
              "localModels.step.register",
            ].map((key) => (
              <li key={key}>{t(key as MessageKey)}</li>
            ))}
          </ol>
          {target && (
            <div className="cw-omni-progress">
              <strong role="status">{t(localStateKey(target.state))}</strong>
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
          <div className="cw-local-actions cw-local-wizard-actions">
            {targetBusy ? (
              <button
                className="cw-settings-button"
                disabled={pending !== null || target.state === "stopping"}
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
                disabled={!supported || pending !== null}
                onClick={() =>
                  void operate(wizard.id, () =>
                    client.execute(wizard.id, "deploy"),
                  )
                }
              >
                {t(
                  target?.installed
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
              const logDirectory = snapshot.directories?.[recipe.engine]?.logs;
              return (
                <article className="cw-local-card" key={recipe.modelId}>
                  <div className="cw-local-card-heading">
                    <span
                      className="cw-omni-model-icon"
                      data-kind={recipe.kind}
                    >
                      <CanvasIcon name={recipe.kind} size={22} />
                    </span>
                    <div>
                      <h4>{recipe.name}</h4>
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
                    {!recipe.platformSupported && (
                      <p>
                        {recipe.requirement || t("localModels.unavailable")}
                      </p>
                    )}
                  </div>
                  <div className="cw-local-card-status" role="status">
                    <span data-ready={deployment?.state === "ready"}>
                      {deployment
                        ? t(localStateKey(deployment.state))
                        : t("localModels.notInstalled")}
                    </span>
                    <small>
                      {recipe.downloadBytes
                        ? `${gib(recipe.downloadBytes)} GiB`
                        : t("localModels.sizeUnknown")}
                    </small>
                  </div>
                  {deployment?.progress?.percent != null && busy ? (
                    <progress max={100} value={deployment.progress.percent} />
                  ) : (
                    deployment && (
                      <LocalDeploymentProgress deployment={deployment} />
                    )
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
                        disabled={!recipe.platformSupported || pending !== null}
                        onClick={() =>
                          (managing || recipe.setup === "h3") &&
                          deployment?.installed
                            ? void operate(recipe.id, () =>
                                client.execute(
                                  recipe.id,
                                  "start",
                                  deployment.id,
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
                    ) : recipe.setup === "h3" && busy ? null : (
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
                    {managing && logDirectory && (
                      <button
                        className="cw-settings-button cw-settings-button-quiet"
                        aria-expanded={logId === recipe.id}
                        onClick={() =>
                          setLogId(logId === recipe.id ? null : recipe.id)
                        }
                      >
                        {t("localModels.logs")}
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
                    {deployment && !busy && (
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
                  {managing && logId === recipe.id && logDirectory && (
                    <StoragePath
                      label={t("localModels.logFile")}
                      path={
                        logDirectory +
                        (recipe.setup === "h3"
                          ? "\\comfyui.log"
                          : "/" + recipe.id + ".log")
                      }
                    />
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
              {t("localModels.listHint")} {t("localModels.switchHint")}
            </p>
          )}
        </>
      )}
      {(view === "weightManager" || wizard) &&
        Object.entries(snapshot.directories ?? {}).map(([engine, paths]) => (
          <details
            key={engine + view}
            className="cw-local-storage"
            open={view === "weightManager"}
          >
            <summary>
              {t("localModels.storage")} ·{" "}
              {engineName(engines.find((item) => item.engine === engine)!)}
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
