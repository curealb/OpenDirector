import { useCallback, useEffect, useMemo, useState } from "react";
import { HuggingFaceLink } from "../providers/HuggingFaceLink";
import { DeploymentSpacePlan } from "../providers/DeploymentSpacePlan";
import { errorMessage } from "../../backend/api.ts";
import {
  installLocalH3,
  localH3Catalog,
  localH3Hardware,
  localH3Status,
  pickLocalH3Folder,
  uninstallLocalH3,
  setLocalH3Root,
  type LocalH3Catalog,
  type LocalH3Hardware,
  type LocalH3Status,
} from "../../backend/localH3.ts";
import {
  capabilityIncrements,
  formatGiB,
} from "../../backend/localH3Space.ts";
import { useT } from "../../i18n/I18nProvider";
import type { MessageKey } from "../../i18n/types.ts";

const ABILITIES = [
  { id: "t2v", label: "models.localH3.abilityT2v", hint: "models.localH3.abilityDescT2v" },
  { id: "i2v", label: "models.localH3.abilityI2v", hint: "models.localH3.abilityDescI2v" },
  { id: "flf2v", label: "models.localH3.abilityFlf2v", hint: "models.localH3.abilityDescFlf2v" },
  { id: "r2v", label: "models.localH3.abilityR2v", hint: "models.localH3.abilityDescR2v" },
] as const;

const BLOCKER_KEYS = {
  installing: "models.localH3.blockerInstalling",
  busy: "models.localH3.blockerBusy",
  noCapability: "models.localH3.blockerNoCapability",
  license: "models.localH3.blockerLicense",
  checking: "models.localH3.blockerChecking",
  checkError: "models.localH3.blockerCheckError",
  space: "models.localH3.blockerSpace",
} as const;

const CHECK_KEYS: Record<string, MessageKey> = {  os: "models.localH3.checkOs",
  gpu: "models.localH3.checkGpu",
  vram: "models.localH3.checkVram",
  ram: "models.localH3.checkRam",
  disk: "models.localH3.checkDisk",
  driver: "models.localH3.checkDriver",
};

export function H3DeploymentDialog({ remove, close, reload }: {
  remove: boolean;
  close: () => void;
  reload: () => Promise<void>;
}) {
  const t = useT();
  const [modelCatalog, setModelCatalog] = useState<LocalH3Catalog | null>(null);
  const [status, setStatus] = useState<LocalH3Status | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const refresh = useCallback(async () => {
    try {
      setStatus(await localH3Status());
      await reload();
    } catch (failure) {
      setError(errorMessage(failure));
    }
  }, [reload]);

  useEffect(() => {
    void localH3Catalog().then(setModelCatalog).catch(failure => setError(errorMessage(failure)));
    void refresh();
  }, [refresh]);

  useEffect(() => {
    if (!status?.install.running) return;
    const timer = window.setInterval(() => void refresh(), 2000);
    return () => window.clearInterval(timer);
  }, [status?.install.running, refresh]);

  const model = modelCatalog?.models[0];
  if (!model || !status) return <div role="status">
    {error || t("models.localH3.loading")}
    <button className="cw-settings-button" onClick={close}>{t("models.localH3.close")}</button>
  </div>;
  const props = { t, status, busy, setBusy, setError, onClose: close, refresh,
    onRefreshCatalog: () => void reload(), error: error || status.install.error };
  return remove ? <RemoveLocalModelDialog {...props} /> : <LocalModelDialog {...props} model={model} />;
}

function LocalModelDialog({
  t, model, status, error, busy, setBusy, setError, onClose, refresh, onRefreshCatalog,
}: {
  t: ReturnType<typeof useT>;
  model: LocalH3Catalog["models"][number];
  status: LocalH3Status | null;
  error: string | null;
  busy: boolean;
  setBusy: (value: boolean) => void;
  setError: (value: string) => void;
  onClose: () => void;
  refresh: () => Promise<void>;
  onRefreshCatalog: () => void;
}) {
  const installed = new Set(Object.entries(status?.capabilities ?? {}).filter(([, ok]) => ok).map(([id]) => id));
  const initial = useMemo(
    () => new Set(model.capabilities.filter((item) => !installed.has(item.id))
      .map((item) => item.id as (typeof ABILITIES)[number]["id"])),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  );
  const [selected, setSelected] = useState<Set<string>>(initial);
  const [accepted, setAccepted] = useState(false);
  const [hardwareState, setHardwareState] = useState<{
    key: string;
    status: "pending" | "ready" | "error";
    value: LocalH3Hardware | null;
    error: string;
  }>({ key: "", status: "pending", value: null, error: "" });
  const [rootPath, setRootPath] = useState(status?.root ?? "");
  const [picking, setPicking] = useState(false);
  const [probe, retry] = useState(0);
  const installing = Boolean(status?.install.running);
  const progress = status?.install.progress;
  const percent = progress?.percent ?? 0;
  const currentArtifact = progress?.artifact ?? "";
  const selectedKey = useMemo(() => [...selected].sort().join(","), [selected]);
  const artifactSignature = useMemo(
    () => (status?.artifacts ?? []).map((item) => `${item.path}:${item.installed ? "1" : "0"}`)
      .sort().join("|"),
    [status?.artifacts],
  );
  const capabilitySignature = useMemo(
    () => Object.entries(status?.capabilities ?? {}).filter(([, ready]) => ready)
      .map(([id]) => id).sort().join(","),
    [status?.capabilities],
  );
  const planKey = `${selectedKey}|${status?.root ?? ""}|${artifactSignature}|${capabilitySignature}|${probe}`;

  useEffect(() => {
    const key = planKey;
    const ids = [...selected];
    let active = true;
    setHardwareState({ key, status: "pending", value: null, error: "" });
    void localH3Hardware(ids).then(value => {
      if (active) setHardwareState({ key, status: "ready", value, error: "" });
    }).catch(failure => {
      if (active) setHardwareState({ key, status: "error", value: null, error: errorMessage(failure) });
    });
    return () => { active = false; };
  }, [planKey, selected]);

  const localHardware = hardwareState.key === planKey && hardwareState.status === "ready"
    ? hardwareState.value : null;
  const verifiedArtifacts = useMemo(
    () => localHardware?.space.verifiedArtifacts ?? [],
    [localHardware],
  );
  const increments = useMemo(
    () => capabilityIncrements(model, selected, verifiedArtifacts),
    [model, selected, verifiedArtifacts],
  );
  const hardwarePending = hardwareState.key !== planKey || hardwareState.status === "pending";
  const hardwareError = hardwareState.key === planKey && hardwareState.status === "error";
  const hardwareErrorMessage = hardwareError ? hardwareState.error : "";

  useEffect(() => {
    if (status?.root) setRootPath(status.root);
  }, [status?.root]);

  const toggle = (id: string) => {
    setSelected((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const selectedCaps = [...selected].filter((id) => !installed.has(id));
  const selectedInstalled = [...selected].filter((id) => installed.has(id));
  const capabilityProgress = (capabilityId: string) => {
    const capability = model.capabilities.find((item) => item.id === capabilityId);
    if (!capability || !status) return 0;
    if (installed.has(capabilityId)) return 100;
    const paths = new Set([...model.commonArtifacts, ...capability.artifacts]);
    const artifacts = status.artifacts.filter((item) => paths.has(item.path));
    const total = artifacts.reduce((sum, item) => sum + item.bytes, 0) || 1;
    const done = artifacts.reduce((sum, item) => sum + (item.installed ? item.bytes : 0), 0);
    const active = artifacts.some((item) => item.path === currentArtifact);
    return Math.min(99, Math.round((done / total) * 100) + (active && progress?.percent ? 1 : 0));
  };

  const install = async () => {
    setBusy(true);
    setError("");
    try {
      await installLocalH3(true, selectedCaps);
      await refresh();
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  };

  const uninstall = async () => {
    if (!selectedInstalled.length) return;
    setBusy(true);
    setError("");
    try {
      await uninstallLocalH3({ capabilities: selectedInstalled });
      setSelected(new Set());
      await refresh();
      onRefreshCatalog();
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  };

  const applyRoot = async () => {
    const next = rootPath.trim();
    if (!next || next === status?.root) return;
    setBusy(true);
    setError("");
    try {
      const value = await setLocalH3Root(next, true);
      setRootPath(value.root);
      await refresh();
      onRefreshCatalog();
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  };

  const browseRoot = async () => {
    setError("");
    setPicking(true);
    try {
      const value = await pickLocalH3Folder();
      if (value.path) setRootPath(value.path);
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setPicking(false);
    }
  };

  const checks = localHardware?.checks ?? [];
  const requirements: Record<string, string> = localHardware ? {
    driver: "≥ " + localHardware.required.driverMajor,
    gpu: t("localModels.gpuRequirement", { driver: String(localHardware.required.driverMajor) }),
    vram: t("localModels.memoryRequirement", {
      min: String(localHardware.required.vramMb / 1024),
      recommended: String(localHardware.required.recommendedVramMb / 1024),
    }),
    ram: t("localModels.memoryRequirement", {
      min: String(localHardware.required.ramBytes / 2 ** 30),
      recommended: String(localHardware.required.recommendedRamBytes / 2 ** 30),
    }),
  } : {};
  const detected: Record<string, string | null> = localHardware ? {
    gpu: localHardware.detected.gpu ?? (localHardware.gpuProbe === "empty" ? t("localModels.noGpu") : null),
    driver: localHardware.detected.driver,
    vram: localHardware.detected.vramMb ? (localHardware.detected.vramMb / 1024).toFixed(0) + " GiB" : null,
    ram: localHardware.detected.ramBytes ? formatGiB(localHardware.detected.ramBytes) : null,
    disk: localHardware.detected.diskFreeBytes ? formatGiB(localHardware.detected.diskFreeBytes) : null,
  } : {};
  const nextUninstalled = model.capabilities.filter((item) => !installed.has(item.id));
  const space = localHardware?.space;
  const blocker = installing ? "installing"
    : busy ? "busy"
      : !selectedCaps.length ? "noCapability"
        : !accepted ? "license"
          : hardwarePending ? "checking"
            : hardwareError ? "checkError"
              : localHardware?.space?.ok !== true ? "space"
                : null;

  return (
    <div className="cw-local-dialog-backdrop" role="presentation" onClick={onClose}>
      <div className="cw-local-dialog" role="dialog" aria-modal="true"
           aria-label={t("models.localH3.dialogTitle")} onClick={(event) => event.stopPropagation()}>
        <header>
          <div>
            <h3>{t("models.localH3.liteName")}</h3>
            <p><HuggingFaceLink modelId={model.id} /></p>
            <p>{t("models.localH3.dialogHint")}</p>
          </div>
          <button type="button" className="cw-settings-button" onClick={onClose}>
            {t("models.localH3.close")}
          </button>
        </header>
        {error && <p className="cw-model-feedback" role="alert">{error}</p>}
        <ol className="cw-local-steps">
          <li className="is-active">{t("models.localH3.stepAbility")}</li>
          <li>{t("models.localH3.stepConfirm")}</li>
          <li>{t("models.localH3.stepInstall")}</li>
        </ol>
        <div className="cw-local-dialog-body">
          <div className="cw-local-abilities">
            {ABILITIES.map((ability) => {
              const capability = model.capabilities.find((item) => item.id === ability.id);
              const isInstalled = installed.has(ability.id);
              const isSelected = selected.has(ability.id);
              return (
                <label key={ability.id} className={`cw-local-ability${isSelected ? " is-selected" : ""}`}>
                  <input type="checkbox" checked={isSelected} onChange={() => toggle(ability.id)}
                         disabled={installing} />
                  <span>
                    <strong>{t(ability.label as MessageKey)}</strong>
                    <em>{t(ability.hint as MessageKey)}</em>
                  </span>
                  <span className={`cw-local-ability-state${isInstalled ? " is-installed" : ""}`}>
                    {isInstalled ? t("models.localH3.installed")
                      : capability ? ((increments[ability.id] ?? 0) > 0
                        ? `+${formatGiB(increments[ability.id] ?? 0)}`
                        : t("models.localH3.noExtraDownload")) : ""}
                  </span>
                  {isInstalled && <span className="cw-local-ability-bar is-done" />}
                  {!isInstalled && capabilityProgress(ability.id) > 0 && (
                    <span className="cw-local-ability-bar">
                      <i style={{ width: `${capabilityProgress(ability.id)}%` }} />
                    </span>
                  )}
                </label>
              );
            })}
            <p className="cw-local-hint">{t("models.localH3.commonWeights", { size: formatGiB(model.commonBytes) })}</p>
            <p className="cw-local-hint">{t("models.localH3.uninstallHint")}</p>
          </div>
          <aside className="cw-local-hardware">
            <div className="cw-local-path">
              <label htmlFor="cw-local-install-path">{t("models.localH3.installPath")}</label>
              <div className="cw-local-path-row">
                <input id="cw-local-install-path" value={rootPath} spellCheck={false}
                       disabled={installing || busy || picking}
                       onChange={(event) => setRootPath(event.target.value)} />
                <button className="cw-settings-button" disabled={installing || busy || picking}
                        onClick={() => void browseRoot()}>
                  {t("models.localH3.browsePath")}
                </button>
                <button className="cw-settings-button"
                        disabled={installing || busy || picking || !rootPath.trim() || rootPath.trim() === status?.root}
                        onClick={() => void applyRoot()}>
                  {busy ? t("models.localH3.movingPath") : t("models.localH3.applyPath")}
                </button>
              </div>
              <p className="cw-local-hint">{t("models.localH3.installPathHint")}</p>
            </div>
            {installing && (
              <div className="cw-local-progress">
                <p>{t("models.localH3.progress", { percent })}</p>
                <span className="cw-local-progress-bar"><i style={{ width: `${percent}%` }} /></span>
              </div>
            )}
            <h4>{t("models.localH3.recommendTable")}</h4>
            {localHardware?.gpuProbe === "unknown" &&
              <button className="cw-settings-button" onClick={() => retry(probe + 1)}>{t("models.reload")}</button>}
            <table>
              <thead>
                <tr><th>{t("models.localH3.checkItem")}</th><th>{t("models.localH3.detected")}</th><th>{t("models.localH3.need")}</th></tr>
              </thead>
              <tbody>
                {checks.map((check) => (
                  <tr key={check.id}>
                    <td>{t(CHECK_KEYS[check.id] ?? "models.localH3.checkItem")}</td>
                    <td>{check.id in detected ? detected[check.id] ?? t("localModels.unknown") : check.detected}</td>
                    <td>{requirements[check.id] ?? check.required}</td>
                    <td className={check.ok ? "cw-check-ok" : "cw-check-fail"} aria-label={check.ok ? "ok" : "fail"}>
                      {check.ok ? "\u2713" : "\u2715"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            <DeploymentSpacePlan
              plan={space}
              pending={hardwarePending}
              error={hardwareError}
              errorMessage={hardwareErrorMessage}
              onRecheck={() => retry(probe + 1)}
              disabled={installing || busy}
            />
            <label className="cw-local-license">
              <input type="checkbox" checked={accepted} onChange={(event) => setAccepted(event.target.checked)}
                     aria-describedby={blocker ? "cw-local-install-blocker" : undefined} />
              {t("models.localH3.license")}
            </label>
            {blocker && (
              <p id="cw-local-install-blocker" className="cw-local-blocker" role="status"
                 aria-live="polite" aria-atomic="true">
                {t(BLOCKER_KEYS[blocker])}
              </p>
            )}
            <div className="cw-local-dialog-actions">
              <button className="cw-settings-button cw-settings-button-primary"
                      disabled={blocker !== null}
                      aria-describedby={blocker ? "cw-local-install-blocker" : undefined}
                      onClick={() => void install()}>
                {installing ? t("models.localH3.installing")
                  : nextUninstalled.length && installed.size ? t("models.localH3.installRest")
                    : t("models.localH3.installSelected")}
              </button>
              {selectedInstalled.length > 0 && (
                <button className="cw-settings-button cw-local-remove-action"
                        disabled={busy || installing}
                        onClick={() => void uninstall()}>
                  {busy ? t("models.localH3.uninstalling") : t("models.localH3.uninstallSelected")}
                </button>
              )}
              {installing && (
                <button className="cw-settings-button" onClick={onClose}>
                  {t("models.localH3.backgroundInstall")}
                </button>
              )}
            </div>
          </aside>
        </div>
      </div>
    </div>
  );
}

function RemoveLocalModelDialog({
  t, status, error, busy, setBusy, setError, onClose, refresh, onRefreshCatalog,
}: {
  t: ReturnType<typeof useT>;
  status: LocalH3Status;
  error: string | null;
  busy: boolean;
  setBusy: (value: boolean) => void;
  setError: (value: string) => void;
  onClose: () => void;
  refresh: () => Promise<void>;
  onRefreshCatalog: () => void;
}) {
  const [framework, setFramework] = useState(false);
  const [models, setModels] = useState(false);
  const canFramework = Boolean(status.env_ready || status.source_version);
  const canModels = status.weights_bytes > 0;
  const confirm = async () => {
    if (!framework && !models) {
      setError(t("models.localH3.removeNothing"));
      return;
    }
    setBusy(true);
    setError("");
    try {
      await uninstallLocalH3({ framework, models });
      await refresh();
      onRefreshCatalog();
      onClose();
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="cw-local-dialog-backdrop" role="presentation" onClick={onClose}>
      <div className="cw-local-dialog cw-local-dialog-compact" role="dialog" aria-modal="true"
           aria-label={t("models.localH3.removeTitle")} onClick={(event) => event.stopPropagation()}>
        <header>
          <div>
            <h3>{t("models.localH3.removeTitle")}</h3>
            <p>{t("models.localH3.removeDescription")}</p>
          </div>
          <button type="button" className="cw-settings-button" onClick={onClose}>
            {t("models.localH3.close")}
          </button>
        </header>
        {error && <p className="cw-model-feedback" role="alert">{error}</p>}
        <div className="cw-local-remove-body">
          <label className={`cw-local-remove-option${framework ? " is-selected" : ""}`}>
            <input type="checkbox" checked={framework} disabled={!canFramework || busy}
                   onChange={(event) => setFramework(event.target.checked)} />
            <span>
              <strong>{t("models.localH3.removeFramework")}</strong>
              <em>{t("models.localH3.removeFrameworkHint")}</em>
            </span>
          </label>
          <label className={`cw-local-remove-option${models ? " is-selected" : ""}`}>
            <input type="checkbox" checked={models} disabled={!canModels || busy}
                   onChange={(event) => setModels(event.target.checked)} />
            <span>
              <strong>{t("models.localH3.removeModels")}</strong>
              <em>{t("models.localH3.removeModelsHint", { size: formatGiB(status.modelsBytes) })}</em>
            </span>
          </label>
        </div>
        <div className="cw-local-dialog-footer">
          <button className="cw-settings-button" onClick={onClose}>
            {t("models.localH3.close")}
          </button>
          <button className="cw-settings-button cw-local-danger"
                  disabled={busy || (!framework && !models)}
                  onClick={() => void confirm()}>
            {busy ? t("models.localH3.removing") : t("models.localH3.removeConfirm")}
          </button>
        </div>
      </div>
    </div>
  );
}
