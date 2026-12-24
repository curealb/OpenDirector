import { folderTitles } from "../../backend/folders";
import "./themes.css";
import "./settings.css";
import { useEffect, useState } from "react";
import { FolderPicker } from "./FolderPicker";
import { json, request } from "../../backend/api";
import type { FolderKey } from "../../backend/folders";
import { useI18n } from "../../i18n/I18nProvider";

const endpoint = "/settings/folders/unavailable";

export default function FolderRecovery() {
  const { t } = useI18n();
  const [issues, setIssues] = useState<Partial<Record<FolderKey | "APP_CONFIG", string>>>({});
  const [failed, setFailed] = useState(false);
  const [editing, setEditing] = useState<FolderKey | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    request<typeof issues>(endpoint, { signal: controller.signal })
      .then(setIssues).catch(() => { if (!controller.signal.aborted) setFailed(true); });
    return () => controller.abort();
  }, []);

  async function save(key: FolderKey, path: string | null) {
    setBusy(true);
    setFailed(false);
    try {
      await request("/settings/folders", json("PUT", { key, path }, { "If-Match": issues[key]! }));
      setEditing(null);
      setIssues(current => ({ ...current, [key]: "" }));
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
    }
  }

  if (issues.APP_CONFIG) {
    return (
      <main className="cw-folder-recovery cw-model-editor">
        <h2>{t("settings.configurationUnavailable")}</h2>
        <p>{t("settings.configurationRecovery")}</p>
        <code style={{ overflowWrap: "anywhere" }}>{issues.APP_CONFIG}</code>
      </main>
    );
  }

  return (
    <main className="cw-folder-recovery cw-model-editor">
      <h2>{t("settings.folderUnavailable")}</h2>
      <p>{t("settings.folderRecovery")}</p>
      {(["OPENDIRECTOR_ROOT", "HF_HOME"] as const).map(key => {
        const token = issues[key];
        return token !== undefined && (
          <div className="cw-workspace-field" key={key}>
            <strong>{t(folderTitles[key])}</strong>
            {token ? (
              <div>
                <button className="cw-settings-button" disabled={busy} onClick={() => setEditing(key)}>
                  {t("settings.workspaceChoose")}
                </button>
                <button className="cw-settings-button cw-settings-button-quiet" disabled={busy} onClick={() => void save(key, null)}>
                  {t("settings.workspaceReset")}
                </button>
              </div>
            ) : <span role="status">{t("settings.folderCleared")}</span>}
          </div>
        );
      })}
      {editing && <FolderPicker folderKey={editing} busy={busy} saveError={failed ? t("settings.folderConflict") : ""}
        onSelect={path => void save(editing, path)} onClose={() => { setEditing(null); setFailed(false); }} />}
      {!editing && failed && <p role="alert">{t("settings.folderConflict")}</p>}
    </main>
  );
}
