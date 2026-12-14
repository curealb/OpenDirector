import { Fragment, useEffect, useState } from "react";
import type {
  InputSnapshot,
  ResolvedReference,
} from "../../contracts/generated.ts";
import { creationClient } from "../../backend/creationClient.ts";
import { CanvasIcon } from "./CanvasIcon";
import { useI18n, useT } from "../../i18n/I18nProvider";
import { translateDynamic } from "../../i18n/messages";
import { quotedSpeech } from "../media-tools/audioTask.ts";
import type { NodeVersion } from "./NodeVersionHistory";
import "./reference-mentions.css";

type HistoricalReferenceValue = Pick<
  ResolvedReference,
  "asset" | "referenceId" | "name" | "sourceTitle"
> & { transmission?: ResolvedReference["transmission"] };

/** Resolve previews from the execution's immutable assets, never the live source. */
function HistoricalReference({
  projectId,
  reference,
}: {
  projectId: string;
  reference: HistoricalReferenceValue;
}) {
  const t = useT();
  const [preview, setPreview] = useState("");
  const [unavailable, setUnavailable] = useState(false);
  const { asset, name, sourceTitle } = reference;
  useEffect(() => {
    let active = true;
    setPreview("");
    setUnavailable(false);
    const client = creationClient(projectId);
    const content =
      asset.kind === "text"
        ? client.textContent(asset.assetId)
        : asset.kind === "image"
          ? client.thumbnailUrl(asset.assetId)
          : Promise.resolve("");
    void content
      .then((value) => {
        if (active) setPreview(value);
      })
      .catch(() => {
        if (active) setUnavailable(true);
      });
    return () => {
      active = false;
    };
  }, [projectId, asset.assetId, asset.kind]);
  const label =
    sourceTitle || name || t("canvasNodes.versionComposer.referenceFallback");
  return (
    <span
      className={`cw-chat-reference${unavailable ? " is-unavailable" : ""}`}
      data-history-reference={reference.referenceId}
      data-asset-id={asset.assetId}
      aria-label={t("canvasNodes.versionComposer.referenceAria", { label })}
      title={[
        label,
        name,
        asset.kind === "text" ? preview : "",
        unavailable ? t("canvasNodes.versionComposer.unreadable") : "",
        reference.transmission === "context_only"
          ? t("canvasNodes.versionComposer.notSent")
          : "",
      ]
        .filter(Boolean)
        .join("\n")}
    >
      {asset.kind === "image" && preview ? (
        <img src={preview} alt="" />
      ) : (
        <CanvasIcon name={asset.kind} size={14} />
      )}
      <span className="cw-chat-reference-label">{label}</span>
    </span>
  );
}

function HistoricalOptions({
  frozen,
  available,
}: {
  frozen: InputSnapshot;
  available: boolean | null;
}) {
  const { t, locale } = useI18n();
  const spec = frozen.spec;
  const auto = (value: string | number | null) =>
    !value || value === "auto" ? t("common.auto") : String(value);
  let summary: string;
  let mode = "";
  switch (spec.kind) {
    case "image":
      summary = `${auto(spec.parameters.aspectRatio)} · ${auto(spec.parameters.size)} · ${t("canvasNodes.versionComposer.oneImage")}`;
      if (frozen.model.inputRules?.imageQualities?.length || spec.parameters.quality)
        summary += ` · ${t("generation.field.qualityAria", {
          value: t(`generation.quality.${spec.parameters.quality ?? "auto"}`),
        })}`;
      mode =
        spec.parameters.preset === "product-views"
          ? t("canvasNodes.versionComposer.productViews")
          : t("canvasNodes.versionComposer.freeCreation");
      break;
    case "video":
      summary = `${auto(spec.parameters.aspectRatio)} · ${auto(spec.parameters.resolution)}${
        spec.parameters.durationSeconds
          ? ` · ${t("canvasNodes.versionComposer.seconds", {
              value: spec.parameters.durationSeconds,
            })}`
          : ""
      }`;
      mode = {
        reference: t("canvasNodes.versionComposer.mode.reference"),
        first_frame: t("canvasNodes.versionComposer.mode.firstFrame"),
        continuation: t("canvasNodes.versionComposer.mode.continuation"),
        control: t("canvasNodes.versionComposer.mode.control"),
        edit: t("generation.mode.edit"),
        extend: t("generation.mode.extend"),
      }[spec.parameters.videoMode];
      break;
    case "audio": {
      const task = spec.parameters.taskType;
      const parts = [
        spec.parameters.creationType === "music"
          ? t("canvasNodes.versionComposer.mode.music")
          : task === "dubbing"
            ? t("generation.audioTask.dubbing")
            : task === "separation"
              ? t("generation.audioTask.separation")
              : spec.parameters.mode === "tts"
                ? t("canvasNodes.versionComposer.mode.speech")
                : t("canvasNodes.versionComposer.mode.voice"),
      ];
      if (task === "dubbing") {
        const language = (value: "zh" | "en" | "ja" | "ko" | "es" | "fr" | "de" | "it" | "pt" | "ru" | "ar" | "th" | "vi" | "id" | "ms" | "tr" | "hi") =>
          t(`generation.language.${value}`);
        const pair = [
          spec.parameters.sourceLanguage
            ? language(spec.parameters.sourceLanguage)
            : "",
          spec.parameters.targetLanguage
            ? language(spec.parameters.targetLanguage)
            : "",
        ]
          .filter(Boolean)
          .join(" → ");
        if (pair) parts.push(pair);
      }
      if (task === "separation")
        parts.push(t("canvasNodes.versionComposer.separationOutputs"));
      if (spec.parameters.outputVideo)
        parts.push(t("generation.outputVideo.short"));
      summary = parts.join(" · ");
      mode = spec.parameters.voice ?? "";
      break;
    }
    default:
      summary = Object.entries(spec.parameters)
        .filter(([, value]) => value != null)
        .map(([key, value]) => `${key}: ${value}`)
        .join(" · ");
  }
  const third =
    spec.kind === "audio"
      ? spec.parameters.taskType === "dubbing" ||
        spec.parameters.taskType === "separation"
        ? null
        : {
            label: t("canvasNodes.versionComposer.voice"),
            value: mode
              ? (translateDynamic(locale, `generation.voice.seed.${mode}`) ??
                t("generation.field.customVoice", { id: mode }))
              : t("generation.field.defaultVoiceAuto"),
          }
      : spec.kind === "image"
        ? { label: t("canvasNodes.versionComposer.mode"), value: mode }
        : { label: t("canvasNodes.versionComposer.videoMode"), value: mode };
  return (
    <dl
      className={`cw-video-version-options${
        spec.kind === "video" ? "" : " cw-history-version-options"
      }`}
    >
      <div>
        <dt>{t("canvasNodes.versionComposer.model")}</dt>
        <dd>
          {frozen.model.modelId}
          {available === false &&
            t("canvasNodes.versionComposer.modelUnavailable")}
        </dd>
      </div>
      <div>
        <dt>
          {t(
            spec.kind === "video"
              ? "canvasNodes.versionComposer.videoParameters"
              : "canvasNodes.versionComposer.parameters",
          )}
        </dt>
        <dd>{summary}</dd>
      </div>
      {third?.value && (
        <div>
          <dt>{third.label}</dt>
          <dd>{third.value}</dd>
        </div>
      )}
    </dl>
  );
}

const MATERIAL_SOURCES = {
  upload: "upload",
  manual: "manual",
  agent_written: "agentWritten",
  generated: "generated",
  edited: "edited",
  rendered: "rendered",
  imported: "imported",
} as const;

function MaterialVersion({ version }: { version: NodeVersion }) {
  const t = useT();
  const source = t(
    `canvasNodes.versionComposer.material.${MATERIAL_SOURCES[version.asset.provenance.source]}`,
  );
  return (
    <div className="cw-composer cw-generation-composer cw-version-composer cw-version-material">
      <div className="cw-composer-body">
        <p className="cw-version-material-note">
          {t("canvasNodes.versionComposer.materialNote")}
        </p>
        <div className="cw-version-material-file" title={version.asset.name}>
          <span className="cw-version-material-source">{source}</span>
          <span className="cw-version-material-name">
            {version.asset.name}
          </span>
        </div>
      </div>
    </div>
  );
}

export function NodeVersionComposer({
  projectId,
  version,
}: {
  projectId: string;
  version: NodeVersion;
}) {
  const { t, locale } = useI18n();
  const frozen = version.inputSnapshot;
  if (!frozen) return <MaterialVersion version={version} />;
  const task =
    frozen.spec.kind === "audio"
      ? frozen.spec.parameters.taskType
      : undefined;
  const dubbingVersion = task === "dubbing";
  const separationVersion = task === "separation";
  const tav2aVersion =
    frozen.spec.kind === "audio" &&
    !task &&
    frozen.references.some((ref) => ref.asset.kind === "video") &&
    quotedSpeech(frozen.spec.prompt) !== null;
  const voice =
    frozen.spec.kind === "audio" ? frozen.spec.parameters.voice : null;
  const seedSpeech = frozen.spec.kind === "audio" && !task;
  const voiceLabel = voice
    ? (translateDynamic(locale, `generation.voice.seed.${voice}`) ??
      t("generation.field.customVoice", { id: voice }))
    : "";
  const parts = frozen.spec.promptContent;
  const references: readonly HistoricalReferenceValue[] = frozen.references;
  const mentioned = new Set(
    parts?.flatMap((part) =>
      part.type === "reference" ? [part.referenceId] : [],
    ) ?? [],
  );
  // References without a body marker (e.g. a first-frame slot) stay separate.
  const unmentioned = references.filter(
    (ref) => !mentioned.has(ref.referenceId),
  );
  const prompt = frozen.spec.prompt;
  const renderReference = (ref: HistoricalReferenceValue, index: number) => (
    <HistoricalReference
      key={`${ref.referenceId}:${index}`}
      projectId={projectId}
      reference={ref}
    />
  );
  return (
    <div className="cw-composer cw-generation-composer cw-version-composer">
      <div className="cw-composer-body">
        {!!unmentioned.length && (
          <div
            className="cw-version-slot-references"
            aria-label={t("canvasNodes.versionComposer.references")}
          >
            {unmentioned.map(renderReference)}
          </div>
        )}
        {dubbingVersion ? (
          <p className="cw-version-task-note" role="note">
            {t("canvasNodes.versionComposer.dubbingPromptNote")}
          </p>
        ) : (
          <div
            className="cw-version-prompt"
            aria-label={t("canvasNodes.versionComposer.prompt")}
            title={prompt || undefined}
            tabIndex={0}
          >
            {parts?.length
              ? parts.map((part, index) => (
                  <Fragment key={index}>
                    {part.type === "text" ? (
                      part.text
                    ) : references.some(
                        (ref) => ref.referenceId === part.referenceId,
                      ) ? (
                      references
                        .filter((ref) => ref.referenceId === part.referenceId)
                        .map(renderReference)
                    ) : (
                      <span className="cw-chat-reference is-unavailable">
                        {t("canvasNodes.versionComposer.referenceMissing")}
                      </span>
                    )}
                  </Fragment>
                ))
              : prompt || t("canvasNodes.versionComposer.noPrompt")}
          </div>
        )}
        {separationVersion && (
          <p className="cw-version-task-note" role="note">
            {t("canvasNodes.versionComposer.separationNote")}
          </p>
        )}
        {tav2aVersion && (
          <p className="cw-version-task-note" role="note">
            {t("canvasNodes.versionComposer.tav2aNote")}
          </p>
        )}
      </div>
      <HistoricalOptions frozen={frozen} available={version.modelAvailable} />
      {seedSpeech && (
        <p className="cw-version-voice-hint" role="note">
          {voice
            ? t("canvasNodes.versionComposer.voiceFixedHint", {
                voice: voiceLabel,
              })
            : t("canvasNodes.versionComposer.voiceAutoHint")}
        </p>
      )}
    </div>
  );
}
