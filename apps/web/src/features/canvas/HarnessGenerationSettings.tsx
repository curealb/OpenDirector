import { useState } from "react";
import { errorMessage } from "../../backend/api";
import type { BackendModels, HarnessCapability, HarnessRuntime } from "../../backend/models";
import { useT } from "../../i18n/I18nProvider";

const RUNTIMES: Record<HarnessRuntime, string> = {
  codex: "Codex", claude: "Claude Code", opencode: "OpenCode", deepseek: "DeepSeek Harness",
  jiuwenswarm: "JiuwenSwarm", pi: "Pi", antigravity: "Antigravity", workbuddy: "WorkBuddy Code",
};
const CAPABILITIES = {
  agent: "models.harness.text",
  image: "models.harness.image",
  video: "models.category.videoShort",
  audio: "models.category.audioShort",
} as const;

export function HarnessGenerationSettings({ catalog }: { catalog: BackendModels }) {
  const t = useT();
  const runtime = catalog.activeHarness;
  const status = catalog.activeHarnessStatus;
  return <section className="cw-model-service-list" aria-label={t("models.harness.tab")}>
    <header className="cw-model-overview-heading">
      <div>
        <h3>{t("models.harness.current")}</h3>
        {runtime && <p>{RUNTIMES[runtime]}</p>}
      </div>
      {runtime && status === "ready" && <button type="button" className="cw-settings-button"
        disabled={catalog.harnessVerification?.runtime === runtime}
        onClick={() => void catalog.refreshHarness()}>{t("models.reload")}</button>}
    </header>
    {!runtime && <p>{t("models.harness.empty")}</p>}
    {runtime && status === "checking" && <p role="status">{t("models.harness.checking")}</p>}
    {runtime && status !== "ready" && status !== "checking" && (
      <div className="cw-settings-notice">
        <span>{t("models.harness.notReady")}</span>
        <button type="button" className="cw-settings-button" onClick={catalog.refreshActiveHarness}>{t("models.reload")}</button>
      </div>
    )}
    {runtime && status === "ready" && <HarnessCapabilities key={runtime} catalog={catalog} runtime={runtime} />}
  </section>;
}

function HarnessCapabilities({ catalog, runtime }: { catalog: BackendModels; runtime: HarnessRuntime }) {
  const t = useT();
  const [busy, setBusy] = useState<string | null>(null);
  const verification = catalog.harnessVerification;
  const pending = busy ?? (verification?.runtime === runtime ? verification.kind : null);
  const [error, setError] = useState("");
  const [draft, setDraft] = useState<HarnessCapability[] | null>(null);
  const settings = catalog.harnessCatalog;
  const modelUnavailable = settings?.modelUnavailable === true;
  const feedback = error || catalog.harnessError || (modelUnavailable ? t("models.harness.configureWithoutModel") : "");
  const saved = settings?.connections.find(connection => connection.runtime === runtime);
  const selected = draft ?? saved?.capabilities ?? [];
  const changed = draft !== null && (draft.length !== (saved?.capabilities.length ?? 0) ||
    draft.some(kind => !saved?.capabilities.includes(kind)));

  const run = async (key: string, action: () => Promise<void>) => {
    setBusy(key);
    setError("");
    try {
      await action();
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(null);
    }
  };
  const save = () => run("save", async () => {
    await catalog.saveHarnessCapabilities({ runtime, capabilities: selected });
    setDraft(null);
  });
  const toggle = (kind: HarnessCapability) => setDraft(
    selected.includes(kind) ? selected.filter(item => item !== kind) : [...selected, kind],
  );
  return <>
    <p className="cw-model-note">{t("models.harness.help")}</p>
    {feedback && <p className="cw-model-feedback" role="alert">{feedback}</p>}
    {!settings ? (catalog.harnessError
      ? <button type="button" className="cw-settings-button" onClick={() => void catalog.refreshHarness()}>{t("models.reload")}</button>
      : <p role="status">{t("modelSetup.loading")}</p>) : (
      <form className="cw-model-editor" onSubmit={event => { event.preventDefault(); void save(); }}>
        <fieldset className="cw-model-harness-capabilities" disabled={pending !== null}>
          <legend>{t("models.harness.configure")}</legend>
          {(Object.keys(CAPABILITIES) as HarnessCapability[]).map(kind => {
            const enabled = selected.includes(kind);
            const supported = settings.adapters[runtime].includes(kind);
            const isSaved = saved?.capabilities.includes(kind);
            const verified = saved?.verified.includes(kind) ?? false;
            const canVerify = supported && enabled && isSaved && !changed && !modelUnavailable;
            return <div key={kind}>
              <label className="cw-harness-capability-choice">
                <input type="checkbox" checked={enabled} onChange={() => toggle(kind)} />
                {t(CAPABILITIES[kind])}
              </label>
              <div className="cw-harness-actions">
                {!supported ? <small>{t("models.harness.unsupported")}</small> : enabled && isSaved && (
                  <small>{t(verified ? "models.harness.verified" : "models.harness.unverified")}</small>
                )}
                {canVerify && <button type="button" className="cw-settings-button"
                  aria-label={t(verified ? "models.harness.reverifyCapability" : "models.harness.verifyCapability",
                    { capability: t(CAPABILITIES[kind]) })}
                  onClick={() => void run(kind, () => catalog.verifyHarnessCapability(runtime, kind, verified))}>
                  {t(pending === kind ? "models.harness.checking" :
                    verified ? "models.harness.reverify" : "models.harness.verify")}
                </button>}
              </div>
            </div>;
          })}
          <div className="cw-harness-actions">
            <button type="submit" className="cw-settings-button" disabled={!changed}>{t("models.harness.save")}</button>
          </div>
        </fieldset>
      </form>
    )}
  </>;
}
