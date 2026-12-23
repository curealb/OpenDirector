import { useEffect, useState } from "react";
import { errorMessage } from "../../backend/api.ts";
import {
  readModelCapabilities,
  type ModelConfigInput,
  type ModelOptions,
} from "../../backend/models.ts";
import type { ModelConfig, VideoCapabilities } from "../../backend/rules.ts";
import { createVideoCapabilities } from "../../backend/videoCapabilities.ts";
import {
  VideoCapabilitiesEditor,
  capabilityDraft,
  type VideoCapabilityDraft,
} from "./VideoCapabilitiesEditor";
import { useT } from "../../i18n/I18nProvider.tsx";

export function ModelCapabilityCard({
  modelId,
  connection,
  configId,
  saved,
  options,
  disabled,
  onChange,
  onValidity,
  compact = false,
}: {
  modelId: string;
  connection: ModelConfigInput;
  configId?: string;
  saved?: ModelConfig;
  options: ModelOptions;
  disabled: boolean;
  compact?: boolean;
  onChange: (patch: ModelOptions) => void;
  onValidity: (error: string) => void;
}) {
  const t = useT();
  const [draft, setDraft] = useState(() =>
    capabilityDraft(
      saved?.videoCapabilities ?? saved?.inputRules.videoCapabilities,
      Boolean(saved?.videoCapabilities),
    ),
  );
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const adapter =
    options.videoAdapter ??
    saved?.videoAdapter ??
    connection.videoAdapter ??
    "auto";
  const officialPreview = connection.protocol === "kling_video" && modelId === "kling-4.5-preview";
  const muse = connection.protocol === "higgsfield_open" && modelId === "meta/muse-video-2.0";
  const klingPreview = connection.protocol === "higgsfield_open" && modelId === "kling-video/v4.5-preview";
  const official = [
    "minimax_video_v2",
    "happywan_video",
    "runninghub",
    "kling_video",
    "bigmodel_video",
    "higgsfield_open",
    "sandai_magi",
    "opendev_magi",
  ].includes(connection.protocol);
  const nativeKey = `${connection.protocol}:${modelId}`;
  const [native, setNative] = useState<{
    key: string;
    capabilities: VideoCapabilities;
  } | null>(null);
  useEffect(() => {
    if (!official) return;
    let active = true;
    setNative(null);
    setError("");
    void readModelCapabilities({ ...connection, modelId }, configId, "preset")
      .then((result) => {
        if (active && result.videoCapabilities)
          setNative({ key: nativeKey, capabilities: result.videoCapabilities });
      })
      .catch((failure) => {
        if (active) setError(errorMessage(failure));
      });
    return () => {
      active = false;
    };
  }, [official, nativeKey, configId]);
  const nativeCapabilities =
    native?.key === nativeKey ? native.capabilities : undefined;
  const nativeDurations =
    nativeCapabilities?.outputs.flatMap((output) => output.durations) ?? [];
  const video =
    connection.kind === "video" &&
    !["vllm_omni_segmentation", "vllm_omni_depth", "vllm_omni_bodies"].includes(
      connection.protocol,
    );
  const updateDraft = (next: VideoCapabilityDraft, nextAdapter = adapter) => {
    setDraft(next);
    try {
      const capabilities = next.custom
        ? createVideoCapabilities(
            next.outputs,
            next.defaultResolution,
            Number(next.defaultDuration),
            next.dimensionStep,
            nextAdapter,
            connection.protocol,
          )
        : null;
      onChange({ videoCapabilities: capabilities, videoAdapter: nextAdapter });
      setError("");
      onValidity("");
    } catch (failure) {
      const message = errorMessage(failure);
      setError(message);
      onValidity(message);
    }
  };
  const load = async (source: "preset" | "service") => {
    setLoading(true);
    try {
      const result = await readModelCapabilities(
        { ...connection, modelId, videoAdapter: adapter },
        configId,
        source,
      );
      if (!result.videoCapabilities)
        throw new Error(t("models.service.noCapabilityOutput"));
      updateDraft(
        capabilityDraft(result.videoCapabilities, source === "service"),
      );
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setLoading(false);
    }
  };
  if (connection.kind !== "agent" && !video) return null;
  const inputModalities = options.inputModalities ??
    saved?.inputModalities ?? ["text"];
  const agentInputs = connection.kind === "agent" && (
    <>
      <div className="cw-model-modalities">
        {compact && (
          <span className="cw-model-modality-label">
            {t("models.service.capabilities")}
          </span>
        )}
        <label>
          <input type="checkbox" checked disabled />
          {t("models.service.textInput")}
        </label>
        {(["image", "video", "audio"] as const).map((kind) => (
          <label key={kind}>
            <input
              type="checkbox"
              checked={inputModalities.includes(kind)}
              onChange={(event) =>
                onChange({
                  inputModalities: event.target.checked
                    ? [...inputModalities, kind]
                    : inputModalities.filter((input) => input !== kind),
                })
              }
            />
            {t(`models.service.${kind}Input`)}
          </label>
        ))}
      </div>
      {!compact && (
        <p className="cw-model-note">{t("models.service.mediaInputNote")}</p>
      )}
    </>
  );
  const officialFacts = official && (
    <div className="cw-model-capability-facts">
      <span>
        {t(
          connection.protocol === "bigmodel_video"
            ? "models.service.bigmodelVideoSummary"
            : connection.protocol === "sandai_magi"
              ? "models.service.sandMagiSummary"
            : connection.protocol === "opendev_magi"
              ? "models.service.opendevMagiSummary"
              : klingPreview || officialPreview
              ? "models.service.klingPreviewSummary"
              : muse
              ? "models.service.museSummary"
              : connection.protocol === "higgsfield_open"
              ? "models.service.higgsfieldSummary"
              : connection.protocol === "happywan_video"
                ? "models.service.happywanSummary"
                : connection.protocol === "runninghub"
                ? "models.service.runninghubSummary"
                : connection.protocol === "kling_video"
                ? modelId === "kling-4.0-flash"
                  ? "models.service.klingFlashSummary"
                  : "models.service.klingSummary"
                : "models.service.officialSummary",
        )}
      </span>
      {nativeCapabilities ? (
        <>
          <span>
            {nativeCapabilities.outputs
              .map((output) => output.resolution)
              .join(" / ")}
          </span>
          <span>
            {t("models.service.secondsRange", {
              min: Math.min(...nativeDurations),
              max: Math.max(...nativeDurations),
            })}
          </span>
        </>
      ) : (
        !error && <span>{t("models.service.loadingNative")}</span>
      )}
      <small>
        {t(
          connection.protocol === "bigmodel_video"
            ? "models.service.bigmodelVideoReferences"
            : connection.protocol === "sandai_magi"
              ? "models.service.sandMagiReferences"
            : connection.protocol === "opendev_magi"
              ? "models.service.opendevMagiReferences"
              : officialPreview
              ? "models.service.klingOfficialPreviewReferences"
              : klingPreview
              ? "models.service.klingPreviewReferences"
              : muse
              ? "models.service.museReferences"
              : connection.protocol === "higgsfield_open"
              ? "models.service.higgsfieldReferences"
              : connection.protocol === "happywan_video"
                ? "models.service.happywanReferences"
                : connection.protocol === "runninghub"
                ? "models.service.runninghubReferences"
                : connection.protocol === "kling_video"
                ? "models.service.klingReferences"
                : "models.service.officialReferences",
        )}
      </small>
    </div>
  );
  if (compact && (connection.kind === "agent" || official)) {
    return (
      <div className="cw-model-capability-card is-compact">
        <fieldset disabled={disabled || loading}>
          {agentInputs || officialFacts}
          {error && (
            <p role="alert" className="cw-model-feedback">
              {error}
            </p>
          )}
        </fieldset>
      </div>
    );
  }
  return (
    <details
      className="cw-model-capability-card"
      open={official ? true : undefined}
    >
      <summary>
        {connection.kind === "agent"
          ? t("models.service.capabilities")
          : t("models.service.referenceOutput")}
      </summary>
      <fieldset disabled={disabled || loading}>
        {connection.kind === "agent" ? (
          agentInputs
        ) : official ? (
          officialFacts
        ) : (
          <>
            {connection.protocol === "vllm_omni" && (
              <label className="cw-domain-field">
                {t("models.service.videoAdapter")}
                <select
                  value={adapter}
                  onChange={(event) =>
                    updateDraft(
                      { ...draft, custom: false },
                      event.target.value as NonNullable<
                        ModelOptions["videoAdapter"]
                      >,
                    )
                  }
                >
                  <option value="auto">
                    {t("models.service.adapterAuto")}
                  </option>
                  <option value="minimax_h3">
                    {t("models.service.adapterMiniMaxH3")}
                  </option>
                  <option value="fasth3">
                    {t("models.service.adapterFastH3")}
                  </option>
                  <option value="fasth3_dual">
                    {t("models.service.adapterFastH3Dual")}
                  </option>
                  <option value="standard">
                    {t("models.service.adapterStandard")}
                  </option>
                </select>
              </label>
            )}
            <div className="cw-capability-actions">
              <button
                type="button"
                className="cw-settings-button"
                onClick={() => void load("preset")}
              >
                {t("models.service.loadPreset")}
              </button>
              <button
                type="button"
                className="cw-settings-button"
                onClick={() => void load("service")}
              >
                {t("models.service.readService")}
              </button>
            </div>
            <VideoCapabilitiesEditor
              value={draft}
              adapter={adapter}
              protocol={connection.protocol}
              onChange={(next) => updateDraft(next)}
            />
          </>
        )}
        {error && (
          <p role="alert" className="cw-model-feedback">
            {error}
          </p>
        )}
      </fieldset>
    </details>
  );
}
