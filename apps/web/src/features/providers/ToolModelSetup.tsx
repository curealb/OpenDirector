import { useState } from "react";
import {
  discoverToolModels,
  type BackendModels,
  type ToolModelPreset,
  type ToolService,
} from "../../backend/models.ts";
import { errorMessage } from "../../backend/api.ts";
import { useT } from "../../i18n/I18nProvider.tsx";
import type { ToolCapability } from "../media-tools/toolCatalog.ts";
import {
  ConnectionFields,
  connectionChanged,
  protocolLabel,
  reusableServices,
  type ServiceConnection,
} from "./ConnectionFields";
import "./ToolModelSetup.css";

export interface ToolSetup {
  missing: ToolModelPreset[];
  refreshError: string;
  catalog: Pick<BackendModels, "models" | "refresh" | "connect">;
  openSettings: () => void;
}

export function toolModelSetup(
  presets: readonly ToolModelPreset[],
  requirement: string | ToolCapability | undefined,
  catalog: ToolSetup["catalog"],
  openSettings: (kind: ToolModelPreset["kind"]) => void,
  refreshError: string,
): ToolSetup | undefined {
  const required =
    typeof requirement === "string"
      ? presets.filter((item) => item.capability === requirement)
      : presets.filter((item) => requirement?.models?.[item.capability]);
  if (!required.length && !refreshError) return;
  const missing = required.filter((item) =>
    typeof requirement === "string"
      ? !item.available
      : !requirement?.models?.[item.capability]?.length,
  );
  return {
    missing,
    catalog,
    refreshError,
    openSettings: () => {
      const target = missing[0] ?? required[0];
      if (target) openSettings(target.kind);
    },
  };
}

type Draft = {
  connection: ServiceConnection;
  result?: { options: string[]; listed: string[]; selected: string };
  error?: string;
};

function serviceInput(connection: ServiceConnection): ToolService {
  return "configId" in connection
    ? { configId: connection.configId }
    : { url: connection.url.trim(), apiKey: connection.apiKey };
}

export function ToolModelSetup({
  missing,
  catalog,
  openSettings,
  refreshError,
  onBack,
}: ToolSetup & { onBack: () => void }) {
  const t = useT();
  const services = (item: ToolModelPreset) =>
    reusableServices(catalog.models, item.allowedSources);
  const [drafts, setDrafts] = useState<Partial<Record<string, Draft>>>({});
  const [share, setShare] = useState(false);
  const [pending, setPending] = useState<"saving" | { check: string } | null>(
    null,
  );
  const first = missing[0];
  const multiple = missing.length > 1;
  const canShare =
    multiple && missing.every((item) => item.kind === first.kind);
  const shared = canShare && share;
  const started = missing.some((item) => drafts[item.capability]);
  const ready = (item: ToolModelPreset) => {
    const row = drafts[item.capability];
    return (
      !refreshError &&
      !!row?.result?.selected &&
      !connectionChanged(row.connection, services(item))
    );
  };

  function updateRows(
    rows: ToolModelPreset[],
    build: (item: ToolModelPreset) => Draft,
  ) {
    setDrafts((current) => ({
      ...current,
      ...Object.fromEntries(rows.map((item) => [item.capability, build(item)])),
    }));
  }

  async function checkService(
    rows: ToolModelPreset[],
    connection: ServiceConnection,
  ) {
    updateRows(rows, () => ({ connection }));
    setPending({ check: rows[0].capability });
    try {
      const { compatible, models } = await discoverToolModels(
        rows.map((item) => item.capability),
        serviceInput(connection),
      );
      updateRows(rows, ({ capability }) => {
        const options = compatible[capability] ?? [];
        return {
          connection,
          result: {
            options,
            listed: models,
            selected: options.length === 1 ? options[0] : "",
          },
        };
      });
    } catch (error) {
      updateRows(rows, () => ({ connection, error: errorMessage(error) }));
    } finally {
      setPending(null);
    }
  }

  function changeService(
    rows: ToolModelPreset[],
    connection: ServiceConnection,
  ) {
    if ("configId" in connection) void checkService(rows, connection);
    else updateRows(rows, () => ({ connection }));
  }

  async function connect(rows: ToolModelPreset[]) {
    if (pending || !rows.every(ready)) return;
    setPending("saving");
    try {
      const failures = await catalog.connect(
        rows.map(({ capability }) => {
          const row = drafts[capability]!;
          return {
            capability,
            modelId: row.result!.selected,
            ...serviceInput(row.connection),
          };
        }),
      );
      const remaining = { ...drafts };
      for (const { capability } of rows) {
        const error = failures.get(capability);
        if (error) remaining[capability] = { ...drafts[capability]!, error };
        else delete remaining[capability];
      }
      setDrafts(remaining);
      if (failures.size !== rows.length) setShare(false);
    } finally {
      setPending(null);
    }
  }
  return (
    <div className="cw-tool-model-setup" aria-busy={!!pending}>
      {refreshError && (
        <p role="alert">
          {t("tools.setup.refreshFailed", { error: refreshError })}
          <button
            type="button"
            disabled={!!pending}
            onClick={() => void catalog.refresh()}
          >
            {t("common.retry")}
          </button>
        </p>
      )}
      {!refreshError && (
        <p className="cw-setup-hint">
          {t(started ? "tools.setup.checkHint" : "tools.setup.recommend")}
        </p>
      )}
      {canShare && (
        <label>
          <input
            type="checkbox"
            checked={shared}
            disabled={!!pending || !!refreshError}
            onChange={(event) => {
              setShare(event.target.checked);
              if (event.target.checked)
                changeService(
                  missing,
                  drafts[first.capability]?.connection ?? {
                    url: "",
                    apiKey: "",
                  },
                );
            }}
          />
          {t("tools.setup.shareService")}
        </label>
      )}
      {missing.map((item) => {
        const { capability, name } = item;
        const draft = drafts[capability];
        const rows = shared ? missing : [item];
        if (!draft) {
          return (
            <div
              key={capability}
              role="group"
              aria-label={name}
              className="cw-model-recommendation"
            >
              <strong>{name}</strong>
              <button
                type="button"
                className="cw-setup-submit"
                disabled={!!pending || !!refreshError}
                onClick={() => changeService(rows, { url: "", apiKey: "" })}
              >
                {t("tools.setup.start")}
              </button>
            </div>
          );
        }
        const showService = !shared || item === first;
        const checking =
          pending && pending !== "saving" && pending.check === capability;
        const result = connectionChanged(draft.connection, services(item))
          ? undefined
          : draft.result;
        return (
          <fieldset
            key={capability}
            disabled={!!pending || !!refreshError}
            aria-label={name}
          >
            <legend title={t(protocolLabel(item.kind, item.protocol))}>
              {name}
            </legend>
            {showService && (
              <div className="cw-model-setup-fields">
                <ConnectionFields
                  mode="inline"
                  services={services(item)}
                  connection={draft.connection}
                  onChange={(value) => changeService(rows, value)}
                />
                <button
                  type="button"
                  disabled={
                    !draft.connection.url.trim() ||
                    connectionChanged(draft.connection, services(item))
                  }
                  onClick={() => void checkService(rows, draft.connection)}
                >
                  {t(checking ? "tools.setup.checking" : "tools.setup.check")}
                </button>
              </div>
            )}
            {result &&
              (result.options.length ? (
                <div className="cw-model-setup-fields">
                  <label>
                    {t("tools.setup.compatible")}
                    <select
                      aria-label={t("tools.setup.compatible")}
                      value={result.selected}
                      onChange={(event) => {
                        const selected = event.target.value;
                        updateRows([item], () => ({
                          ...draft,
                          result: { ...result, selected },
                          error: undefined,
                        }));
                      }}
                    >
                      {result.options.length > 1 && (
                        <option disabled value="">
                          {t("tools.setup.choose")}
                        </option>
                      )}
                      {result.options.map((id) => (
                        <option key={id} value={id}>
                          {id}
                        </option>
                      ))}
                    </select>
                  </label>
                  {multiple && (
                    <button
                      type="button"
                      disabled={!ready(item)}
                      onClick={() => void connect([item])}
                    >
                      {t("tools.setup.connectOne", { name })}
                    </button>
                  )}
                </div>
              ) : (
                <div role="status">
                  {t(
                    result.listed.length
                      ? "tools.setup.noMatch"
                      : "tools.setup.empty",
                  )}
                  {!!result.listed.length && (
                    <details>
                      <summary>{t("tools.setup.listed")}</summary>
                      {result.listed.join(", ")}
                    </details>
                  )}
                </div>
              ))}
            {draft.error && <p role="alert">{draft.error}</p>}
          </fieldset>
        );
      })}
      <footer>
        <button type="button" disabled={!!pending} onClick={onBack}>
          {t("tools.setup.back")}
        </button>
        <button
          type="button"
          disabled={!!pending || !missing.length}
          onClick={openSettings}
        >
          {t("tools.setup.advanced")}
        </button>
        {started && (
          <button
            type="button"
            className="cw-setup-submit"
            disabled={!!pending || !missing.every(ready)}
            onClick={() => void connect(missing)}
          >
            {t(
              pending === "saving"
                ? "tools.setup.connecting"
                : "tools.setup.continue",
            )}
          </button>
        )}
      </footer>
    </div>
  );
}
