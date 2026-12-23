import { enterWorkspace, LeaveWorkspace } from "./folderSwitch";
import type { DiskSpace, FolderKey, FolderLocations, FolderSource } from "../../backend/folders";
import { useContext, useEffect, useState } from "react";
import { FolderPicker } from "./FolderPicker";
import { CanvasIcon } from "./CanvasIcon";
import { errorMessage, json, request as apiRequest } from "../../backend/api";
import { useI18n } from "../../i18n/I18nProvider";

function capacity(bytes: number) {
  const units = ["B", "KB", "MB", "GB", "TB", "PB"];
  let index = 0;
  while (bytes >= 1000 && index < units.length - 1) {
    bytes /= 1000;
    index++;
  }
  return `${Number(bytes.toFixed(bytes < 100 ? 1 : 0))} ${units[index]}`;
}

function FolderDisk({ disk }: { disk?: DiskSpace | null }) {
  const { t } = useI18n();
  if (disk === undefined) return null;
  if (!disk) return <span className="cw-folder-disk">{t("settings.diskUnavailable")}</span>;
  const available = disk.freeBytes / disk.totalBytes;
  const percent = Math.round(100 * (1 - available));
  const tone = available <= 0.1 ? "critical" : available <= 0.2 ? "low" : "normal";
  return (
    <span className="cw-folder-disk" data-tone={tone}>
      <span className="cw-disk-track" aria-hidden="true"><span style={{ width: `${percent}%` }} /></span>
      <span>{t("settings.diskSpace", { free: capacity(disk.freeBytes), total: capacity(disk.totalBytes) })}</span>
      <span className="cw-disk-used">{t("settings.diskUsed", { percent })}</span>
    </span>
  );
}

export function WorkspaceSettings({ setup, onChanged }: {
  setup?: Parameters<typeof enterWorkspace>[0];
  onChanged?: () => void;
}) {
  const leave = useContext(LeaveWorkspace);
  const { t } = useI18n();
  const [locations, setLocations] = useState<FolderLocations>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [editing, setEditing] = useState<FolderKey | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    apiRequest<FolderLocations>("/settings/folders", { signal: controller.signal })
      .then(setLocations)
      .catch(reason => {
        if (!controller.signal.aborted) setError(errorMessage(reason));
      });
    return () => controller.abort();
  }, []);

  async function save(key: FolderKey, value: string | null) {
    setBusy(true);
    setError("");
    try {
      const apply = async () => {
        const saved = await apiRequest<FolderLocations>("/settings/folders", json("PUT", { key, path: value }));
        const project = saved.OPENDIRECTOR_ROOT;
        if (key === "OPENDIRECTOR_ROOT" && project && project.current !== locations?.OPENDIRECTOR_ROOT?.current) {
          enterWorkspace(setup);
          return true;
        }
        setLocations(saved);
        setEditing(null);
        onChanged?.();
        return false;
      };
      if (key === "OPENDIRECTOR_ROOT") await leave(apply);
      else await apply();
    } catch (reason) {
      setError(errorMessage(reason));
    } finally {
      setBusy(false);
    }
  }

  function sourceLabel(source: FolderSource, compact = false) {
    if (source === "user") return t("settings.folderUser");
    if (source === "default") return t("settings.folderDefault");
    return compact ? t("settings.folderEnvShort") : t("settings.folderEnv", { variable: source });
  }

  const fields = [
    ["OPENDIRECTOR_ROOT", "settings.workspace", "settings.workspaceHint"],
    ["HF_HOME", "settings.hfHome", "settings.hfHomeHint"],
  ] as const;
  return (
    <>
      {fields.map(([key, label, hint]) => {
        const location = locations?.[key];
        if (!location) return null;
        const pending = location.restartRequired;
        const clear = location.custom && !editing && (
          <button className="cw-settings-button cw-settings-button-quiet" disabled={busy} onClick={() => void save(key, null)}>
            {t("settings.workspaceReset")}
          </button>
        );
        return (
          <div key={key} className="cw-settings-field cw-workspace-field" role="group" aria-label={t(label)}>
            <div className="cw-folder-info">
              <details>
                <summary onKeyDown={event => {
                  if (event.key === " ") event.stopPropagation();
                }}>
                  <strong>{t(label)}</strong>
                  <span className="cw-folder-location">
                    <span className="cw-folder-path" role="status" title={location.next}>
                      {location.next}
                    </span>
                    <FolderDisk disk={location.disk} />
                  </span>
                  <span className="cw-folder-source">
                    {pending ? t("settings.workspaceNext") : sourceLabel(location.source, true)}
                  </span>
                  <CanvasIcon name="chevronDown" size={14} />
                </summary>
                <p>{t("settings.folderCurrent", { source: sourceLabel(location.source) })} {pending && location.current}</p>
                {location.cache && location.cacheSource && (
                  <p>{t("settings.hfCache", { path: location.cache, source: sourceLabel(location.cacheSource) })}</p>
                )}
                {pending && location.nextCache && location.nextCacheSource && (
                  <p>{t("settings.hfCacheNext", { path: location.nextCache, source: sourceLabel(location.nextCacheSource) })}</p>
                )}
                <p>{t(hint)}</p>
                {!pending && clear}
              </details>
            </div>
            {pending && clear}
            <button className="cw-settings-button" disabled={busy}
              onClick={() => { setError(""); setEditing(key); }}>
              {t("settings.workspaceChoose")}
            </button>
          </div>
        );
      })}
      {busy && <p role="status">{t("settings.switchingFolder")}</p>}
      {editing && <FolderPicker folderKey={editing} busy={busy} saveError={error}
        onSelect={value => void save(editing, value)}
        onClose={() => { setEditing(null); setError(""); }} />}
      {!editing && error && <div className="cw-settings-notice" role="alert">{error}</div>}
    </>
  );
}
