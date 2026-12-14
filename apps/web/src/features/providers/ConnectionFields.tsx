import { useId, useState, type ReactNode } from "react";
import { discoverModels, type ModelConfigInput } from "../../backend/models.ts";
import type { ModelConfig, ModelKind } from "../../backend/rules.ts";
import { useT } from "../../i18n/I18nProvider";
import { tNow } from "../../i18n/messages.ts";
import type { MessageKey } from "../../i18n/types";
import { CanvasIcon } from "../canvas/CanvasIcon";

export { reusableServices } from "./providerPresets";

export type ServiceConnection =
  | { configId: string; url: string }
  | { url: string; apiKey: string };

const protocolLabels: Record<string, MessageKey> = {
  comfyui: "models.protocolOption.comfyuiLocal",
  vllm_omni: "models.protocolOption.videos",
  minimax_video_v2: "models.protocolOption.minimaxVideo",
  happywan_video: "models.protocolOption.happywanVideo",
  kling_video: "models.protocolOption.klingVideo",
  higgsfield_open: "models.protocolOption.higgsfieldOpen",
  opendev_magi: "models.protocolOption.opendevMagi",
  bigmodel_video: "models.protocolOption.bigmodelVideo",
  volcengine: "models.protocolOption.volcengine",
  vllm_omni_segmentation: "models.protocolOption.segmentation",
  vllm_omni_depth: "models.protocolOption.depth",
  vllm_omni_bodies: "models.protocolOption.bodies",
  vllm_omni_music: "models.protocolOption.music",
  vllm_omni_score: "models.protocolOption.score",
};

export function protocolLabel(kind: ModelKind, protocol: string): MessageKey {
  if (protocol === "openai") {
    return kind === "image"
      ? "models.protocolOption.openaiImage"
      : kind === "audio"
        ? "models.protocolOption.tts"
        : "models.protocolOption.openaiAgent";
  }
  if (protocol === "volcengine" && kind === "audio")
    return "models.protocolOption.volcengineAudio";
  return protocolLabels[protocol] ?? "models.service.protocol";
}

function serviceReference(model?: ModelConfig): ServiceConnection {
  return model
    ? { configId: model.id, url: model.url }
    : { url: "", apiKey: "" };
}

export function connectionChanged(
  connection: ServiceConnection,
  services: readonly ModelConfig[],
) {
  return (
    "configId" in connection &&
    !services.some(
      ({ id, url }) => id === connection.configId && url === connection.url,
    )
  );
}

export function connectionRequirements(
  value: ModelConfigInput,
  saved?: ModelConfig,
) {
  const hasSavedKey =
    saved?.authMode === "bearer" && saved.url === value.url.trim();
  const prerequisite = !value.url.trim()
    ? "generation.picker.addressRequired"
    : value.authMode === "bearer" && !value.apiKey.trim() && !hasSavedKey
      ? "generation.picker.keyRequired"
      : null;
  return { hasSavedKey, prerequisite } as const;
}

export async function loadServiceModels(
  value: ModelConfigInput,
  saved?: ModelConfig,
) {
  const { prerequisite } = connectionRequirements(value, saved);
  if (prerequisite) throw new Error(tNow(prerequisite));
  return (await discoverModels(value, saved?.id)).models;
}

type InlineFields = {
  mode: "inline";
  services: readonly ModelConfig[];
  connection: ServiceConnection;
  onChange: (connection: ServiceConnection) => void;
};

export type ConnectionPatch = Partial<
  Pick<
    ModelConfigInput,
    | "url"
    | "apiKey"
    | "authMode"
    | "nextLabsToken"
    | "proxyMode"
    | "capabilityAutoCheck"
  >
>;

export function useConnectionDraft(initial: ModelConfigInput) {
  const [draft, setDraft] = useState<
    ModelConfigInput & { credentialUrl?: string }
  >(initial);
  const { credentialUrl, ...fields } = draft;
  const value =
    credentialUrl !== undefined && credentialUrl !== fields.url.trim()
      ? { ...fields, apiKey: "", nextLabsToken: undefined }
      : fields;
  function patchConnection(patch: ConnectionPatch) {
    if ("apiKey" in patch || "nextLabsToken" in patch) {
      setDraft({ ...value, ...patch, credentialUrl: value.url.trim() });
    } else {
      setDraft({ ...draft, ...patch });
    }
  }
  return { value, patchConnection, resetConnection: setDraft };
}

type EditorFields = {
  mode: "manage" | "setup";
  value: ModelConfigInput;
  saved?: ModelConfig;
  disabled: boolean;
  open: boolean;
  onToggle: (open: boolean) => void;
  onChange: (value: ConnectionPatch) => void;
  beijing: boolean;
  children?: ReactNode;
};

export function ConnectionFields(props: InlineFields | EditorFields) {
  const t = useT();
  const fieldId = useId();
  const [showKey, setShowKey] = useState(false);
  const inline = props.mode === "inline";
  const value = inline ? props.connection : props.value;
  const auth = inline ? undefined : props.value.authMode;
  const savedKey =
    !inline && connectionRequirements(props.value, props.saved).hasSavedKey;
  const urlInput = (
    <input
      type="url"
      required
      maxLength={2048}
      value={value.url}
      placeholder={t("models.service.urlPlaceholder")}
      aria-describedby={inline ? undefined : fieldId + "-url-note"}
      onChange={(event) => {
        setShowKey(false);
        const url = event.target.value;
        if (inline) props.onChange({ url, apiKey: "" });
        else props.onChange({ url });
      }}
    />
  );
  const keyInput = (
    <input
      id={fieldId + "-key"}
      type={showKey ? "text" : "password"}
      disabled={auth === "none"}
      required={auth === "bearer" && !savedKey}
      maxLength={8192}
      value={auth === "none" || !("apiKey" in value) ? "" : value.apiKey}
      autoComplete={inline ? "new-password" : "off"}
      spellCheck={false}
      placeholder={
        inline
          ? undefined
          : auth === "none"
            ? t("models.service.noAuthPlaceholder")
            : savedKey
              ? t("models.service.savedKeyPlaceholder")
              : props.value.protocol === "higgsfield_open"
                ? "KEY_ID:KEY_SECRET"
                : t("models.service.apiKeyPlaceholder")
      }
      onChange={(event) => {
        const apiKey = event.target.value;
        if (inline) props.onChange({ url: value.url, apiKey });
        else props.onChange({ apiKey });
      }}
    />
  );
  if (inline) {
    const { services, connection, onChange } = props;
    const stale = connectionChanged(connection, services);
    return (
      <>
        {(services.length > 0 || stale) && (
          <label>
            {t("models.connection.service")}
            <select
              value={
                stale
                  ? "unavailable"
                  : "configId" in connection
                    ? connection.configId
                    : ""
              }
              onChange={(event) =>
                onChange(
                  serviceReference(
                    services.find(
                      (service) => service.id === event.target.value,
                    ),
                  ),
                )
              }
            >
              {stale && (
                <option value="unavailable" disabled>
                  {t("models.connection.serviceChanged")}
                </option>
              )}
              {services.map((service) => (
                <option key={service.id} value={service.id}>
                  {service.url}
                  {services.some((other) => other.id !== service.id && other.url === service.url)
                    ? " · " + service.modelId
                    : ""}
                </option>
              ))}
              <option value="">{t("models.connection.newService")}</option>
            </select>
          </label>
        )}
        {"apiKey" in connection && (
          <>
            <label>
              {t("models.connection.serviceUrl")}
              {urlInput}
            </label>
            <label>
              {t("models.connection.apiKey")}
              {keyInput}
            </label>
          </>
        )}
      </>
    );
  }
  const bailian = props.value.protocol === "happywan_video";
  const update = props.onChange;
  return (
    <>
      <details
        className="cw-model-connection-details"
        open={props.open}
        onToggle={(event) => props.onToggle(event.currentTarget.open)}
      >
        <summary>
          <span>{t("models.service.advancedConnection")}</span>
          <span title={props.value.url}>
            {props.open
              ? t("models.service.addressAndAuth")
              : props.value.url || t("models.service.notConfigured")}
          </span>
          <CanvasIcon name="chevron" size={16} />
        </summary>
        <fieldset
          className="cw-model-connection"
          aria-label={t("models.service.connectionInfo")}
          disabled={props.disabled}
        >
          {!bailian && (
            <div className="cw-model-connection-field">
              <label>
                {t("models.service.url")}
                {urlInput}
              </label>
              <p className="cw-model-note" id={`${fieldId}-url-note`}>
                {t(
                  props.beijing
                    ? "models.service.beijingWorkspaceUrl"
                    : "models.service.urlNote",
                )}
              </p>
            </div>
          )}
          <div className="cw-model-connection-field">
            <label>
              {t("models.service.proxyMode")}
              <select
                value={props.value.proxyMode}
                aria-describedby={`${fieldId}-proxy-note`}
                onChange={(event) =>
                  update({
                    proxyMode: event.target.value as "system" | "direct",
                  })
                }
              >
                <option value="system">
                  {t("models.service.proxySystem")}
                </option>
                <option value="direct">
                  {t("models.service.proxyDirect")}
                </option>
              </select>
            </label>
            <p className="cw-model-note" id={`${fieldId}-proxy-note`}>
              {t("models.service.proxyNote")}
            </p>
          </div>
          <div className="cw-model-connection-field">
            <label>
              <input
                type="checkbox"
                checked={
                  props.value.capabilityAutoCheck ??
                  props.value.connectionType === "self_hosted"
                }
                onChange={(event) =>
                  update({ capabilityAutoCheck: event.target.checked })
                }
              />
              {t("availability.autoCheck")}
            </label>
          </div>
        </fieldset>
      </details>
      {props.children}
      <fieldset
        className="cw-model-connection cw-provider-key"
        disabled={props.disabled}
      >
        <div className="cw-model-key-heading">
          <label htmlFor={`${fieldId}-key`}>{t("models.connection.key")}</label>
          {!bailian && (
            <label className="cw-model-no-auth">
              <input
                type="checkbox"
                checked={props.value.authMode === "none"}
                onChange={(event) =>
                  update({
                    authMode: event.target.checked ? "none" : "bearer",
                    apiKey: "",
                  })
                }
              />
              {t("models.service.noKey")}
            </label>
          )}
        </div>
        <div className="cw-model-key-input">
          {keyInput}
          <button
            type="button"
            disabled={props.value.authMode === "none"}
            aria-label={
              showKey
                ? t("models.service.hideKey")
                : t("models.service.showKey")
            }
            onClick={() => setShowKey(!showKey)}
          >
            {showKey ? t("models.service.hide") : t("models.service.show")}
          </button>
        </div>
      </fieldset>
    </>
  );
}
