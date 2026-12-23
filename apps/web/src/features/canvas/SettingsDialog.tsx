import { WorkspaceSettings } from "./WorkspaceSettings";
import { useLayoutEffect, useRef, useState } from "react";
import { CanvasIcon } from "./CanvasIcon";
import { UpdatePanel } from "./DesktopUpdates";
import { ModelSettings } from "../providers/ModelSettings";
import { errorMessage } from "../../backend/api";
import type { BackendModels } from "../../backend/models";
import type { SettingsModelKind } from "../providers/ModelServiceForm";
import type { Theme, ThemeControls } from "./theme";
import { useI18n } from "../../i18n/I18nProvider";
import type { Locale } from "../../i18n/types";

const categories = [
  { id: "models", labelKey: "settings.models", icon: "model" },
  { id: "general", labelKey: "settings.general", icon: "settings" },
  { id: "about", labelKey: "updates.about", icon: "help" },
] as const;

function GeneralSettings({
  catalog,
  theme,
  focusVideoLimit,
}: {
  catalog: BackendModels;
  theme: ThemeControls;
  focusVideoLimit: boolean;
}) {
  const { locale, setLocale, t } = useI18n();
  const [savingField, setSavingField] = useState<"watermark" | "videoLimit" | null>(null);
  const busy = savingField !== null;
  const [error, setError] = useState("");
  const saving = useRef(false);
  const videoLimit = catalog.settings?.generatedVideoMaxMiB;
  const canEditVideoLimit = videoLimit !== undefined;
  const videoLimitControl = useRef<HTMLSelectElement>(null);
  useLayoutEffect(() => {
    if (focusVideoLimit && canEditVideoLimit) videoLimitControl.current?.focus();
  }, [focusVideoLimit, canEditVideoLimit]);
  const limits = [...new Set([50, 256, 512, 1024, ...(videoLimit ? [videoLimit] : [])])].sort((a, b) => a - b);
  const saveSettings = async (patch: Parameters<BackendModels["updateSettings"]>[0]) => {
    if (saving.current || !catalog.settings) return;
    saving.current = true;
    setSavingField(patch.removeWatermark === undefined ? "videoLimit" : "watermark");
    setError("");
    try {
      await catalog.updateSettings(patch);
    } catch (reason) {
      setError(
        t(patch.removeWatermark === undefined ? "settings.saveFailed" : "settings.watermarkSaveFailed", {
          reason: errorMessage(reason),
        }),
      );
    } finally {
      saving.current = false;
      setSavingField(null);
    }
  };
  return (
    <div className="cw-settings-fields">
      <div className="cw-settings-field">
        <div>
          <label htmlFor="settings-language">{t("common.language")}</label>
          <p>{t("common.languageHint")}</p>
        </div>
        <select
          id="settings-language"
          value={locale}
          onChange={(event) => setLocale(event.target.value as Locale)}
        >
          <option value="zh-CN">{t("common.chinese")}</option>
          <option value="en-US">{t("common.english")}</option>
        </select>
      </div>
      <div className="cw-settings-field">
        <div>
          <label htmlFor="settings-theme">{t("common.theme")}</label>
          <p>{t("common.themeHint")}</p>
        </div>
        <select
          id="settings-theme"
          value={theme.theme}
          onChange={(event) => theme.setTheme(event.target.value as Theme)}
        >
          <option value="light">{t("common.light")}</option>
          <option value="dark">{t("common.dark")}</option>
        </select>
      </div>
      <div className="cw-settings-field cw-settings-watermark">
        <div>
          <label id="settings-watermark-label" htmlFor="settings-watermark">
            {t("settings.watermark")}
          </label>
          <p id="settings-watermark-hint">{t("settings.watermarkHint")}</p>
        </div>
        <div className="cw-settings-switch-control">
          <button
            id="settings-watermark"
            className="cw-settings-switch"
            role="switch"
            aria-checked={catalog.settings?.removeWatermark ?? false}
            aria-labelledby="settings-watermark-label"
            aria-describedby="settings-watermark-hint settings-watermark-status"
            disabled={busy || catalog.settings === null}
            onClick={() => void saveSettings({ removeWatermark: !catalog.settings!.removeWatermark })}
          >
            <span />
          </button>
          <p id="settings-watermark-status" role="status">
            {savingField === "watermark"
              ? t("settings.watermarkSaving")
              : catalog.settings === null
                ? t("settings.watermarkUnknown")
                : catalog.settings.removeWatermark
                  ? t("settings.watermarkOn")
                  : t("settings.watermarkOff")}
          </p>
        </div>
      </div>
      <div className="cw-settings-field">
        <div>
          <label htmlFor="settings-generated-video-limit">{t("settings.generatedVideoLimit")}</label>
          <p id="settings-generated-video-limit-hint">{t("settings.generatedVideoLimitHint")}</p>
        </div>
        <select
          id="settings-generated-video-limit"
          ref={videoLimitControl}
          aria-describedby="settings-generated-video-limit-hint"
          value={videoLimit ?? ""}
          disabled={busy || !canEditVideoLimit}
          onChange={(event) => void saveSettings({ generatedVideoMaxMiB: Number(event.target.value) })}
        >
          {!canEditVideoLimit && <option value="">{t("settings.watermarkUnknown")}</option>}
          {limits.map((limit) => (
            <option key={limit} value={limit}>{t("settings.generatedVideoLimitSize", { limit })}</option>
          ))}
        </select>
      </div>
      <WorkspaceSettings onChanged={() => void catalog.localModels.refresh()} />
      {(error || catalog.settings === null) && (
        <div className="cw-settings-notice" role="alert">
          <span>{error || catalog.error || t("settings.readFailed")}</span>
          <button
            disabled={busy}
            onClick={() => {
              setError("");
              void catalog.refresh();
            }}
          >
            {t("settings.reload")}
          </button>
        </div>
      )}
    </div>
  );
}

export function SettingsDialog({
  catalog,
  theme,
  initialCategory,
  initialModelKind = null,
  focusVideoLimit = false,
  canvasEntry,
  onClose,
}: {
  catalog: BackendModels;
  theme: ThemeControls;
  initialCategory: "general" | "models";
  initialModelKind?: SettingsModelKind | null;
  focusVideoLimit?: boolean;
  canvasEntry?: { ready: boolean; onContinue: () => void };
  onClose: () => void;
}) {
  const { t } = useI18n();
  const dialog = useRef<HTMLDialogElement>(null);
  const backdropPressed = useRef(false);
  const [category, setCategory] = useState<(typeof categories)[number]["id"]>(initialCategory);
  useLayoutEffect(() => {
    const element = dialog.current!;
    element.showModal();
    if (focusVideoLimit) element.querySelector<HTMLSelectElement>("#settings-generated-video-limit")?.focus();
    return () => element.close();
  }, []);
  const isBackdrop = (event: {
    target: EventTarget;
    currentTarget: HTMLDialogElement;
    clientX: number;
    clientY: number;
  }) => {
    const bounds = event.currentTarget.getBoundingClientRect();
    return (
      event.target === event.currentTarget &&
      (event.clientX < bounds.left ||
        event.clientX > bounds.right ||
        event.clientY < bounds.top ||
        event.clientY > bounds.bottom)
    );
  };
  return (
    <dialog
      id="settings-dialog"
      ref={dialog}
      className="cw-settings-dialog"
      aria-labelledby="settings-title"
      aria-modal="true"
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
      onPointerDown={(event) => {
        backdropPressed.current = isBackdrop(event);
      }}
      onPointerCancel={() => {
        backdropPressed.current = false;
      }}
      onClick={(event) => {
        if (backdropPressed.current && isBackdrop(event)) onClose();
        backdropPressed.current = false;
      }}
    >
      <div className="cw-settings-layout">
        <aside className="cw-settings-sidebar">
          <h1 id="settings-title">{t("settings.title")}</h1>
          <nav
            className="cw-settings-navigation"
            aria-label={t("settings.categories")}
          >
            {categories.map((item) => (
              <button
                key={item.id}
                type="button"
                autoFocus={item.id === initialCategory}
                aria-current={category === item.id ? "page" : undefined}
                aria-controls="settings-content"
                onClick={() => setCategory(item.id)}
              >
                <CanvasIcon name={item.icon} size={16} />
                <span>{t(item.labelKey)}</span>
              </button>
            ))}
          </nav>
        </aside>
        <section
          className="cw-settings-main"
          id="settings-content"
          aria-labelledby="settings-section-title"
        >
          <header className="cw-settings-header">
            <h2 id="settings-section-title">
              {t(categories.find(item => item.id === category)!.labelKey)}
            </h2>
          </header>
          <div className="cw-settings-body">
            {canvasEntry && (
              <div className="cw-settings-notice">
                <span role="status">{t(canvasEntry.ready ? "firstRun.canvasModelReady" : "firstRun.canvasModelRequired")}</span>
                <button type="button" disabled={!canvasEntry.ready} onClick={canvasEntry.onContinue}>{t("firstRun.enterCanvas")}</button>
                {!canvasEntry.ready && (
                  <button type="button" onClick={onClose}>{t("firstRun.backToChat")}</button>
                )}
              </div>
            )}
            {theme.error && (
              <div className="cw-settings-notice" role="alert">
                <span>{theme.error}</span>
                <button
                  aria-label={t("settings.closeThemeError")}
                  onClick={theme.clearError}
                >
                  <CanvasIcon name="close" />
                </button>
              </div>
            )}
            {category === "about" ? (
              <UpdatePanel onClose={onClose} />
            ) : category === "general" ? (
              <GeneralSettings catalog={catalog} theme={theme} focusVideoLimit={focusVideoLimit} />
            ) : (
              <ModelSettings
                catalog={catalog}
                initialKind={initialModelKind}
                onClose={onClose}
              />
            )}
          </div>
        </section>
        <button
          className="cw-settings-close"
          aria-label={t("settings.close")}
          onClick={onClose}
        >
          <CanvasIcon name="close" size={20} />
        </button>
      </div>
    </dialog>
  );
}
