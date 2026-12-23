import { availabilityBlocker, availabilityInputLimit } from "./availability.ts";
import { voiceIssue, type VoiceCapabilities } from "./voices.ts";
import { nodeByteSize } from "../features/library/uploadPolicy.ts";
import type { CanvasNode, GenerationSettings } from "../features/providers/model.ts";
import type { InputRules as CreationInputRules } from "../contracts/generated.ts";
import {
  RULE_FACTS,
  durationMatches,
  aspectRatioChoices,
  effectiveVideoMode,
  generateAudioOptions,
  referenceByteLimit,
  promptOptionalWithMedia,
  resolutionChoices,
} from "../contracts/ruleFacts.generated.ts";
import { subjectReferenceNodes } from "../features/library/subjectReferences.ts";
export { subjectReferenceNodes } from "../features/library/subjectReferences.ts";
import {
  effectiveResolution,
  frameImageLimitIssue,
  frameRatios,
  normalizeFrameRatio,
  normalizeVideoFrameMode,
} from "../features/canvas/frameReferences.ts";
import { nodeDownstreamKinds } from "../features/canvas/connectionPolicy.ts";
import {
  chosenAudioTask,
  declaredAudioTasks,
  defaultDubbingTargetLanguage,
  validDubbingLanguage,
  validPublicVideoUrl,
} from "../features/media-tools/audioTask.ts";
import { tNow } from "../i18n/messages.ts";
import type { MessageKey } from "../i18n/types.ts";
import type { ModelAvailability } from "../contracts/generated.ts";

/** Model configurations and input rules published by the local API. */
export type ModelKind = "agent" | "image" | "video" | "audio" | "vision";
export type BackendVideoMode = "first_frame" | "reference" | "continuation" | "control" | "edit" | "extend";
export type VideoAdapter = "auto" | "fasth3" | "fasth3_dual" | "minimax_h3" | "standard";
export interface VideoCapabilities {
  outputs: {
    resolution: string;
    durations: number[];
    width?: number;
    height?: number;
  }[];
  defaultResolution: string;
  defaultDuration: number;
  dimensionStep: 1 | 2 | 8 | 16 | 32 | 64;
}

export interface InputRules {
  fractionalDuration?: boolean;
  profile: string;
  allowedKinds: string[];
  maxImages: number;
  imageBytes?: number;
  videoBytes?: number;
  audioBytes?: number | null;
  referenceMediaMinSeconds?: number | null;
  referenceMediaSeconds?: number | null;
  maxKeyframes?: number;
  requestBytes?: number;
  maxPromptCharacters?: number | null;
  voiceRequired?: boolean | null;
  defaultVoice?: string | null;
  voiceLibrary?: VoiceCapabilities | null;
  referencesAllowed?: boolean | null;
  maxVideos: number;
  maxAudios: number;
  videoModes: BackendVideoMode[];
  aspectRatios?: string[] | null;
  aspectRatiosByResolution?: CreationInputRules["aspectRatiosByResolution"];
  frameAspectRatiosByResolution?: CreationInputRules["frameAspectRatiosByResolution"];
  frameRoles?: ("first_frame" | "last_frame")[] | null;
  audioReferenceStandalone?: boolean | null;
  audioTasks?: CreationInputRules["audioTasks"];
  outputFormats?: CreationInputRules["outputFormats"];
  sampleRates?: CreationInputRules["sampleRates"];
  generateAudioOptions?: boolean[] | null;
  imageOutputs?: { aspectRatio: string; size: string }[];
  imageQualities?: CreationInputRules["imageQualities"];
  outputResolutions?: string[];
  referenceImageResolutions?: string[];
  videoCapabilities?: VideoCapabilities | null;
}

export interface ModelConfig {
  localDeployment?: { id: string; state: import("./localModels.ts").DeploymentState; operation: "image" | "tts" | "asr" | "music" } | null;
  capabilityAutoCheck?: boolean | null;
  availability?: ModelAvailability | null;
  storageReady?: boolean;
  providerId?: string | null;
  id: string;
  kind: ModelKind;
  url: string;
  modelId: string;
  connectionType: "api" | "self_hosted" | "harness";
  protocol:
    | "openai"
    | "volcengine"
    | "openrouter"
    | "higgsfield_open"
    | "sandai_magi"
    | "opendev_magi"
    | "minimax_video_v2"
    | "happywan_video"
    | "bailian_image"
    | "bailian_audio"
    | "kling_video"
    | "runninghub"
    | "bigmodel_video"
    | "vllm_omni"
    | "vllm_omni_segmentation"
    | "vllm_omni_music"
    | "vllm_omni_depth"
    | "vllm_omni_score"
    | "vllm_omni_asr"
    | "vllm_omni_bodies"
    | "comfyui"
    | "harness_cli"
    | null;
  authMode: "none" | "bearer" | null;
  proxyMode?: "system" | "direct";
  inputRules: InputRules;
  localCapabilities?: ("t2i" | "accelerated" | "int8" | "int8-lowvram" | "t2v" | "i2v" | "flf2v" | "r2v")[] | null;
  localRuntimeRunning?: boolean | null;
  inputModalities?: ("text" | "image" | "video" | "audio")[] | null;
  videoAdapter?: VideoAdapter;
  videoCapabilities?: VideoCapabilities | null;
}

export type ServiceModelConfig = ModelConfig & {
  connectionType: "api" | "self_hosted";
  protocol: Exclude<ModelConfig["protocol"], "harness_cli">;
};

export interface BackendReference {
  node: CanvasNode;
  role: "reference" | "firstFrame" | "lastFrame" | "continuation" | "control" | "keyframe";
  seconds?: number;
}

/** SAM configurations serve editing tools, including legacy vision entries. */
export function isSegmentationModel(
  model: Pick<ModelConfig, "kind" | "protocol">,
) {
  return model.kind === "vision" || model.protocol === "vllm_omni_segmentation";
}

/** Video Depth Anything configurations serve the depth capture tool only. */
export function isDepthModel(model: Pick<ModelConfig, "kind" | "protocol">) {
  return model.protocol === "vllm_omni_depth";
}

export function isBodyModel(model: Pick<ModelConfig, "kind" | "protocol">) {
  return model.protocol === "vllm_omni_bodies";
}

/** SheetSage2 configurations transcribe reference music into scores only. */
export function isScoreModel(model: Pick<ModelConfig, "kind" | "protocol">) {
  return model.protocol === "vllm_omni_score";
}

/** vLLM-Omni music models read a style description and lyrics instead of text to speak. */
export function isMusicModel(model: Pick<ModelConfig, "kind" | "protocol">) {
  return model.kind === "audio" && model.protocol === "vllm_omni_music";
}

/** Music models count audio frames at 25 per second, between 200 and 9000 frames. */
export const MUSIC_SECONDS = {
  min: RULE_FACTS.musicSecondsMin,
  max: RULE_FACTS.musicSecondsMax,
  initial: RULE_FACTS.musicSecondsInitial,
} as const;

const serviceVoicePattern = new RegExp(RULE_FACTS.serviceVoicePattern);

function isServiceVoice(value: string | undefined) {
  return serviceVoicePattern.test(value ?? "");
}

/** The audio node's role follows its model: a music model composes, any other reads aloud. */
export function serviceAudioSettings(
  settings: GenerationSettings,
  config: ModelConfig,
): GenerationSettings {
  if (settings.mode !== "audio") return settings;
  const music = isMusicModel(config);
  const seconds = settings.durationSeconds;
  // A model that publishes no voice library cannot validate a stored
  // connection-scoped selection, and the composer only offers the library while
  // that capability exists. Keeping the selection would block generation with
  // "the voice belongs to another service" and leave no control to replace it,
  // so drop it here rather than waiting for a model switch to do the same.
  const unified = Boolean(config.inputRules.audioTasks?.length);
  const seedAudio = config.inputRules.profile === "seed-audio";
  const unusable =
    (unified && !seedAudio) ||
    (!config.inputRules.voiceLibrary && Boolean(settings.voiceSelection));
  const tasks = declaredAudioTasks(config.inputRules.audioTasks);
  const task = chosenAudioTask(settings, tasks);
  const dubbing = task === "dubbing";
  const sourceLanguage = validDubbingLanguage(settings.sourceLanguage);
  const voiceApplies = seedAudio && !dubbing && task !== "separation";
  return {
    ...settings,
    audioCreationType: music ? "music" : "audio",
    audioMode: unified ? "unified" : "tts",
    audioTask: tasks.length ? task : undefined,
    ...(!seedAudio || dubbing || task === "separation"
      ? { outputVideo: undefined }
      : {}),
    ...(!seedAudio || task === "separation" ? { videoUrl: undefined } : {}),
    ...(dubbing
      ? {
          targetLanguage:
            validDubbingLanguage(settings.targetLanguage) ??
            defaultDubbingTargetLanguage(sourceLanguage),
          sourceLanguage,
        }
      : {
          targetLanguage: undefined,
          sourceLanguage: undefined,
          generateSubtitles: undefined,
        }),
    ...(seedAudio &&
    (!voiceApplies || !isServiceVoice(settings.voiceName))
      ? { voiceName: undefined }
      : {}),
    ...(unusable ? { voiceSelection: undefined, voiceName: undefined } : {}),
    ...(music && !(seconds >= MUSIC_SECONDS.min && seconds <= MUSIC_SECONDS.max)
      ? { durationSeconds: MUSIC_SECONDS.initial }
      : {}),
  };
}

/** A music node follows a connected recording once its model accepts audio references. */
export function hasMusicReference(
  settings: GenerationSettings,
  incoming: readonly CanvasNode[],
  config: ModelConfig,
) {
  return (
    settings.mode === "audio" &&
    isMusicModel(config) &&
    backendReferences(settings, incoming, config).some(
      (item) => item.node.data.kind === "audio",
    )
  );
}

export function isGenerationModel(
  model: Pick<ModelConfig, "kind" | "protocol">,
) {
  return (
    !isSegmentationModel(model) &&
    !isDepthModel(model) &&
    !isScoreModel(model) &&
    !isBodyModel(model)
    && model.protocol !== "vllm_omni_asr"
  );
}

const LABELS: Record<string, MessageKey> = {
  image: "errors.rules.kindImage",
  video: "errors.rules.kindVideo",
  audio: "errors.rules.kindAudio",
  text: "errors.rules.kindText",
  subject: "errors.rules.kindSubject",
};

/** Speaker names a speech service accepts; others fall back to its default voice. */
export function serviceVoice(
  settings: Pick<GenerationSettings, "voiceName" | "voiceSelection">,
) {
  return settings.voiceSelection?.voiceId === settings.voiceName
    ? settings.voiceName
    : isServiceVoice(settings.voiceName)
      ? settings.voiceName
      : undefined;
}

const LOCAL_MODEL_NAMES: Record<string, "models.localH3.liteModelName"> = {
  "minimax-h3-lite": "models.localH3.liteModelName",
};

export function modelLabel(config: Pick<ModelConfig, "modelId"> & Partial<Pick<ModelConfig, "connectionType">>) {
  if (config.connectionType === "harness") {
    if (config.modelId === "codex-agent") return tNow("models.harness.codexText");
    if (config.modelId === "codex-image") return tNow("models.harness.codexImage");
    if (config.modelId === "claude-agent") return tNow("models.harness.claudeText");
  }
  const local = LOCAL_MODEL_NAMES[config.modelId];
  if (local) return tNow(local);
  return config.modelId.split("/").at(-1) || config.modelId;
}

export function backendModel(
  settings: Pick<GenerationSettings, "modelConfigId">,
  models: readonly ModelConfig[],
) {
  return settings.modelConfigId
    ? models.find((model) => model.id === settings.modelConfigId)
    : undefined;
}

export function isMuseVideo(config?: ModelConfig) {
  return config?.inputRules.profile === "higgsfield-muse-video-2.0";
}

function videoReferenceLimit(config: ModelConfig, mode?: GenerationSettings["videoMode"]) {
  if (!isMuseVideo(config)) return config.inputRules.maxVideos;
  if (mode === "edit") return 1;
  return mode === "extend" ? config.inputRules.maxVideos : 5;
}

export function backendReferenceIssue(
  node: CanvasNode,
  settings: GenerationSettings,
  config: ModelConfig,
): string | null {
  const kind = node.data.kind;
  const rules = config.inputRules;
  const unusedInReading =
    settings.mode === "audio" && !isMusicModel(config) && !rules.referencesAllowed
      ? tNow("generation.issue.audioModeReference")
      : null;
  if (
    settings.mode === "video" &&
    settings.videoMode === "first-last" &&
    ["video", "audio"].includes(kind)
  )
    return tNow("errors.rules.firstLastReference");
  if (isMuseVideo(config) && settings.videoMode === "edit" && kind === "audio")
    return tNow("errors.rules.museEditAudio");
  if (!isMuseVideo(config) && settings.mode === "video" && (settings.videoMode === "edit" || settings.videoMode === "extend") &&
      kind !== "video" && kind !== "text" &&
      !(settings.videoMode === "edit" && (kind === "image" || kind === "audio")))
    return tNow("errors.rules.happywanSource");
  if (kind === "subject") {
    if (!nodeDownstreamKinds(node).includes(settings.mode))
      return tNow("errors.rules.videoSubject");
    if (settings.mode === "video" && settings.videoMode === "first-last")
      return tNow("errors.rules.firstLastImage");
    const resources = subjectReferenceNodes(node);
    if (!resources.length) return tNow("errors.rules.subjectEmpty");
    return resources.some(
      (resource) =>
        !(resource.type === "video" && settings.videoMode === "continuation") &&
        !backendReferenceIssue(resource, settings, config),
    )
      ? null
      : tNow("errors.rules.subjectReference");
  }
  if (!["image", "video", "audio", "text"].includes(kind))
    return tNow("errors.rules.nodeKind");
  if (kind === "text")
    return rules.allowedKinds.includes("text")
      ? node.data.text?.trim()
        ? (unusedInReading ?? null)
        : tNow("errors.rules.textEmpty")
      : tNow("errors.rules.textReference");
  const continuation =
    settings.mode === "video" && settings.videoMode === "continuation";
  if (kind === "audio" && settings.mode === "video" && settings.videoMode === "control")
    return tNow("errors.rules.controlAudio");
  if (kind === "video" && !continuation && !rules.maxVideos)
    return rules.videoModes.includes("continuation")
      ? tNow("errors.rules.videoContinuation")
      : tNow("errors.rules.videoReference");
  if (!rules.allowedKinds.includes(kind))
    return tNow("errors.rules.kindReference", {
      kind: tNow(LABELS[kind] ?? "errors.rules.kindImage"),
    });
  if (unusedInReading) return unusedInReading;
  return node.data.src && node.data.assetState !== "missing"
    ? null
    : tNow("errors.rules.mediaMissing");
}

/** First-frame mode submits only the chosen frame; other modes use every usable input. */
export function backendReferences(
  settings: GenerationSettings,
  incoming: readonly CanvasNode[],
  config: ModelConfig,
): BackendReference[] {
  const usable = incoming
    .filter((node) => !backendReferenceIssue(node, settings, config))
    .flatMap((node) =>
      node.type === "subject"
        ? subjectReferenceNodes(node).filter(
            (resource) =>
              !(
                resource.type === "video" &&
                (settings.videoMode === "continuation" || settings.videoMode === "control")
              ) && !backendReferenceIssue(resource, settings, config),
          )
        : [node],
    );
  if (settings.mode === "video" && settings.videoMode === "first-last") {
    const frame = usable.find(
      (node) =>
        node.id === settings.firstFrameNodeId && node.data.kind === "image",
    );
    return [
      ...(frame ? [{ node: frame, role: "firstFrame" as const }] : []),
      ...(config.inputRules.frameRoles?.includes("last_frame")
        ? usable
            .filter(
              (node) =>
                node.id === settings.lastFrameNodeId &&
                node.data.kind === "image",
            )
            .map((node) => ({ node, role: "lastFrame" as const }))
        : []),
      ...usable
        .filter((node) => node.data.kind === "text")
        .map((node) => ({ node, role: "reference" as const })),
    ];
  }
  return usable.map((node) => {
    const pinned = settings.mode === "video" ? pinnedFrameSeconds(settings, node.data.kind, node.id) : undefined;
    if (pinned !== undefined) return { node, role: "keyframe" as const, seconds: pinned };
    return {
      node,
      role:
        settings.videoMode === "continuation" && node.data.kind === "video"
          ? ("continuation" as const)
          : settings.videoMode === "control" && node.data.kind === "video"
            ? ("control" as const)
            : ("reference" as const),
    };
  });
}

export function pinnedFrameSeconds(
  settings: Pick<GenerationSettings, "videoMode" | "pinnedFrames"> | undefined,
  sourceKind: string | undefined,
  sourceId: string | undefined,
): number | undefined {
  if (!settings || sourceKind !== "image" || !sourceId) return undefined;
  if ((settings.videoMode ?? "reference") !== "reference") return undefined;
  return settings.pinnedFrames?.find((frame) => frame.nodeId === sourceId)?.seconds;
}

export function canvasReferenceFrameTime(
  settings: Pick<GenerationSettings, "videoMode" | "pinnedFrames"> | undefined,
  sourceKind: string | undefined,
  ref: {
    binding: string;
    role?: string | null;
    frameTimeMs?: number | null;
    source: { id?: string } | { assetId: string };
  },
): number | undefined {
  if (ref.binding === "pinned")
    return settings &&
      sourceKind === "image" &&
      (settings.videoMode ?? "reference") === "reference" &&
      ref.role === "keyframe" &&
      typeof ref.frameTimeMs === "number"
      ? ref.frameTimeMs
      : undefined;
  const sourceId = ref.binding === "follow_current" && "id" in ref.source ? ref.source.id : undefined;
  const seconds = pinnedFrameSeconds(settings, sourceKind, sourceId);
  return seconds === undefined ? undefined : Math.round(seconds * 1000);
}

/** Canvas slot assignment for a saved reference. The backend stores this role. */
export function canvasReferenceRole(
  settings:
    | Pick<
        GenerationSettings,
        "videoMode" | "firstFrameNodeId" | "lastFrameNodeId" | "pinnedFrames"
      >
    | undefined,
  sourceKind: string | undefined,
  ref: {
    binding: string;
    role?: string | null;
    source: { id?: string } | { assetId: string };
  },
): "reference" | "first_frame" | "last_frame" | "continuation" | "control" | "keyframe" {
  const sourceId = "id" in ref.source ? ref.source.id : undefined;
  if (canvasReferenceFrameTime(settings, sourceKind, ref) !== undefined) return "keyframe";
  if (settings?.videoMode === "continuation" && sourceKind === "video") {
    return "continuation";
  }
  if (settings?.videoMode === "control" && sourceKind === "video") {
    return "control";
  }
  if (
    settings?.videoMode === "first-last" &&
    ((ref.binding === "follow_current" &&
      sourceId === settings.firstFrameNodeId) ||
      (ref.binding === "pinned" &&
        ref.role === "first_frame" &&
        !settings.firstFrameNodeId))
  ) {
    return "first_frame";
  }
  if (
    settings?.videoMode === "first-last" &&
    ((ref.binding === "follow_current" &&
      sourceId === settings.lastFrameNodeId) ||
      (ref.binding === "pinned" &&
        ref.role === "last_frame" &&
        !settings.lastFrameNodeId))
  ) {
    return "last_frame";
  }
  return "reference";
}

export function backendVideoMode(
  settings: GenerationSettings,
  references: readonly BackendReference[],
  config?: ModelConfig,
): BackendVideoMode {
  // Without media inputs a reference request is plain text-to-video.
  return effectiveVideoMode({
    mode: settings.videoMode,
    allowedModes: config?.inputRules.videoModes ?? [],
    hasNonTextMedia: !!settings.seedance?.arkMedia.length || ((config?.protocol === "opendev_magi" || config?.protocol === "sandai_magi") && Boolean(settings.referenceMediaUrls?.length)) ||
      references.some((item) => item.node.data.kind !== "text"),
    configured: config != null,
  });
}

/** The backend publishes adapter capabilities; unknown services retain automatic sizing. */
export function backendResolutions(
  settings: Pick<GenerationSettings, "mode" | "videoMode"> &
    Partial<Pick<GenerationSettings, "durationSeconds" | "aspectRatio">>,
  config: ModelConfig | undefined,
  incoming: readonly CanvasNode[] = [],
): string[] {
  const rules = config?.inputRules;
  return resolutionChoices({
    fractionalDuration: rules?.fractionalDuration,
    kind: settings.mode,
    videoMode: settings.videoMode,
    aspectRatio: settings.aspectRatio,
    imageOutputs: rules?.imageOutputs ?? [],
    hasImageReference: incoming.some(
      (node) =>
        node.data.kind === "image" ||
        subjectReferenceNodes(node).some(
          (resource) => resource.type === "image",
        ),
    ),
    outputResolutions: rules?.outputResolutions ?? null,
    referenceImageResolutions: rules?.referenceImageResolutions ?? null,
    durationSeconds: settings.durationSeconds ?? null,
    capabilityOutputs: rules?.videoCapabilities?.outputs ?? null,
  });
}

export function klingResolution(
  resolution: string,
  protocol: ModelConfig["protocol"],
  caps: VideoCapabilities | null | undefined,
  choices: readonly string[],
): string {
  if (resolution !== "auto") return resolution;
  if (!caps || protocol === "runninghub") return "1080P";
  const eligible = choices;
  if (caps.defaultResolution !== "auto" && eligible.includes(caps.defaultResolution))
    return caps.defaultResolution;
  return eligible.includes("1080P") ? "1080P" : eligible.find((item) => item !== "auto") ?? "1080P";
}

export function backendDurations(config: ModelConfig | undefined): number[] {
  return [
    ...new Set(
      config?.inputRules.videoCapabilities?.outputs.flatMap(
        (item) => item.durations,
      ) ?? [],
    ),
  ].sort((a, b) => a - b);
}

export function happywan4K(settings: { resolution?: string }, config?: ModelConfig) {
  return config?.protocol === "happywan_video" && config.modelId === "happywan-prime" &&
    effectiveResolution(settings, config.inputRules) === "4K";
}

export function backendAspectRatios(
  settings: Pick<GenerationSettings, "mode" | "videoMode"> & Partial<Pick<GenerationSettings, "resolution" | "firstFrameNodeId" | "lastFrameNodeId">>,
  config?: ModelConfig,
  hasFrame = false,
): string[] {
  const rules = config?.inputRules;
  const resolution = effectiveResolution(settings, rules);
  return aspectRatioChoices({
    kind: settings.mode,
    videoMode: settings.videoMode,
    modelId: config?.modelId,
    publishedRatios: frameRatios(settings, rules, hasFrame) ??
      (resolution ? rules?.aspectRatiosByResolution?.[resolution] : undefined) ?? rules?.aspectRatios ?? null,
    protocol: config?.protocol ?? null,
    dimensioned: Boolean(
      config?.inputRules.videoCapabilities?.outputs.some(
        (item) => item.width && item.height,
      ),
    ),
    imageOutputRatios: (config?.inputRules.imageOutputs ?? []).map(
      (item) => item.aspectRatio,
    ),
  });
}

export function serviceGenerationSettings(
  settings: GenerationSettings,
  config: ModelConfig,
  incoming: readonly CanvasNode[] = [],
  modelChanged = false,
): GenerationSettings {
  let next =
    settings.mode === "video"
      ? serviceVideoSettings(settings, config, incoming, modelChanged)
      : { ...settings };
  if (next.mode !== "audio") {
    const ratios = backendAspectRatios(next, config);
    if (!ratios.includes(next.aspectRatio)) next.aspectRatio = "auto";
    const resolutions = backendResolutions(next, config, incoming);
    if (
      (modelChanged && next.mode === "image") ||
      !resolutions.includes(next.resolution)
    )
      next.resolution = "auto";
  }
  next = serviceImageSettings(serviceAudioSettings(next, config), config);
  if (modelChanged) {
    if (next.imagePreset === "product-views") next.imagePreset = "none";
    if (next.voiceSelection) {
      if (voiceIssue(next.voiceSelection, config.inputRules.voiceLibrary)) {
        next.voiceName = undefined;
        next.voiceSelection = undefined;
      }
    } else if (
      config.inputRules.voiceLibrary ||
      !isServiceVoice(next.voiceName)
    ) {
      next.voiceName = undefined;
    }
    if (
      next.mode === "audio" &&
      !config.inputRules.voiceLibrary &&
      config.inputRules.profile === "moss-speech" &&
      !next.voiceName
    )
      next.voiceName = "2890a3a4-0012-4997-a545-8b045fe83bbe";
    // A published default keeps a required selection non-empty; the library
    // still owns which voices exist.
    if (next.mode === "audio" && !next.voiceName && config.inputRules.defaultVoice)
      next.voiceName = config.inputRules.defaultVoice;
    if (
      !generateAudioOptions({
        published: config.inputRules.generateAudioOptions ?? null,
        protocol: config.protocol,
      }).includes(false)
    )
      next.audioEnabled = true;
  }
  return next;
}

/** Drop a quality selection when the resolved service no longer supports it. */
export function serviceImageSettings(
  settings: GenerationSettings,
  config: ModelConfig,
): GenerationSettings {
  if (
    settings.mode !== "image" ||
    settings.imageQuality === undefined ||
    config.inputRules.imageQualities?.includes(settings.imageQuality)
  )
    return settings;
  return { ...settings, imageQuality: undefined };
}

/** Normalize a deliberate model/time change before persisting it to the canvas. */
export function serviceVideoSettings(
  settings: GenerationSettings,
  config: ModelConfig,
  incoming: readonly CanvasNode[] = [],
  modelChanged = false,
): GenerationSettings {
  let next = normalizeVideoFrameMode({ ...settings }, config.inputRules);
  if (config.protocol === "opendev_magi") next.videoMode = "reference";
  else if (modelChanged && config.protocol !== "sandai_magi") next.referenceMediaUrls = undefined;
  const caps = config.inputRules.videoCapabilities;
  const durations = backendDurations(config);
  if (durations.length && !durationMatches(next.durationSeconds, durations, config.inputRules.fractionalDuration))
    next.durationSeconds = caps!.defaultDuration;
  if (
    (next.videoMode === "continuation" || next.videoMode === "control" || next.videoMode === "edit" || next.videoMode === "extend") &&
    !config.inputRules.videoModes.includes(next.videoMode)
  )
    next.videoMode = "reference";
  if (
    next.videoMode === "reference" &&
    !config.inputRules.videoModes.includes("reference") &&
    config.inputRules.videoModes.includes("first_frame")
  )
    next.videoMode = "first-last";
  const seedance26 = config.inputRules.profile === "seedance-2.6";
  if (!seedance26) delete next.seedance;
  else if (next.seedance && next.videoMode !== "reference")
    next.seedance = { ...next.seedance, taskType: "auto" };
  if (!seedance26 && config.protocol !== "happywan_video") {
    next.videoAutoDuration = undefined;
    next.returnLastFrame = undefined;
    next.videoOutputFormat = undefined;
  } else if (next.videoMode === "edit" || next.videoMode === "extend" ||
      next.seedance?.taskType === "edit" || next.seedance?.taskType === "extend") {
    next.aspectRatio = "auto";
    if (next.videoMode === "edit") next.videoAutoDuration = true;
  }
  const resolutions = backendResolutions(next, config, incoming);
  if (modelChanged || !resolutions.includes(next.resolution)) {
    const preferred =
      caps?.defaultResolution === "auto" ? "auto" : caps?.defaultResolution;
    next.resolution =
      !modelChanged && resolutions.includes(next.resolution)
        ? next.resolution
        : preferred && resolutions.includes(preferred)
          ? preferred
          : "auto";
  }
  const fourK = happywan4K(next, config);
  if (!fourK) next.dynamicRange = undefined;
  if (fourK) next.videoOutputFormat = undefined;
  return normalizeFrameRatio(next, config.inputRules, incoming.some((node) => node.data.kind === "image"));
}

/**
 * A connected text reference implicitly supplies an image or video prompt;
 * the backend appends its body to the provider prompt. Speech and music never
 * read text references.
 */
export function hasImplicitTextPrompt(
  settings: GenerationSettings,
  sources: readonly CanvasNode[],
  config: ModelConfig,
) {
  return (
    (settings.mode === "image" || settings.mode === "video") &&
    backendReferences(settings, sources, config).some(
      (item) => item.node.data.kind === "text",
    )
  );
}

export function backendBlocker(
  settings: GenerationSettings,
  incoming: readonly CanvasNode[],
  models: readonly ModelConfig[],
  pinned: readonly CanvasNode[] = [],
): string | null {
  const frameLimit = frameImageLimitIssue(settings, incoming);
  if (frameLimit) return frameLimit;
  const config = backendModel(settings, models);
  if (!config) return tNow("errors.rules.modelMissing");
  if (config.kind !== settings.mode)
    return tNow("errors.rules.modelKind");
  if (isDepthModel(config))
    return tNow("errors.rules.depthModel");
  if (isScoreModel(config))
    return tNow("errors.rules.transcriptionModel");
  if (isBodyModel(config))
    return tNow("errors.rules.bodyModel");
  if (!isGenerationModel(config))
    return tNow("errors.rules.segmentationModel");
  const audioTask =
    settings.mode === "audio"
      ? chosenAudioTask(
          settings,
          declaredAudioTasks(config.inputRules.audioTasks),
        )
      : undefined;
  const dubbing = audioTask === "dubbing";
  if (dubbing && !settings.targetLanguage)
    return tNow("generation.issue.audioTaskTarget");
  if (isMuseVideo(config) && settings.videoMode === "edit" &&
      [...incoming, ...pinned].some((node) => node.data.kind === "audio"))
    return tNow("errors.rules.museEditAudio");
  const references = backendReferences(settings, [...incoming, ...pinned], config);
  if (
    config.protocol === "runninghub" &&
    !settings.firstFrameNodeId && !settings.lastFrameNodeId &&
    incoming.some((node) => node.data.kind === "image")
  ) return tNow("generation.runninghub.chooseFrame");
  const connectedVideo = references.some(
    (ref) => ref.node.data.kind === "video",
  );
  const videoUrl = connectedVideo ? undefined : settings.videoUrl?.trim();
  if (settings.mode === "audio" && videoUrl) {
    if (config.inputRules.profile !== "seed-audio" || audioTask === "separation")
      return tNow("errors.rules.videoLinkScope");
    if (!validPublicVideoUrl(videoUrl))
      return tNow("errors.rules.videoLinkInvalid");
  }
  if (dubbing && !videoUrl && !connectedVideo)
    return tNow("errors.rules.dubbingSource");
  if (
    settings.mode === "audio" &&
    settings.outputVideo &&
    !videoUrl &&
    !connectedVideo
  )
    return tNow("errors.rules.outputVideoSource");
  if (config.protocol === "sandai_magi") {
    if (settings.videoMode === "first-last" && (settings.referenceMediaUrls?.length ||
        (settings.lastFrameNodeId && !settings.firstFrameNodeId))) return tNow("generation.magiLinks.frames");
    const { maxImages, maxVideos, maxAudios } = config.inputRules;
    for (const [kind, limit] of [["image", maxImages], ["video", maxVideos], ["audio", maxAudios]] as const) {
      const local = new Set(references.filter((ref) => ref.node.data.kind === kind)
        .map((ref) => ref.node.data.assetId ?? ref.node.id));
      const linked = settings.referenceMediaUrls?.filter((link) => link.kind === kind).length ?? 0;
      if (local.size + linked > limit) return tNow("generation.magiLinks.combinedLimit");
    }
  }
  if (config.protocol === "opendev_magi" && [...incoming, ...pinned].some(
    (node) => ["video", "audio"].includes(node.data.kind) || node.data.kind === "image" && !config.inputRules.maxImages,
  )) return tNow("generation.magiLinks.localReference");
  const imageCount = references.filter((ref) => ref.node.data.kind === "image").length;
  if (config.protocol === "opendev_magi" && new Set(references.filter((ref) => ref.node.data.kind === "image")
    .map((ref) => ref.node.data.assetId ?? ref.node.id)).size + (settings.referenceMediaUrls ?? []).filter((link) => link.kind === "image").length > 10)
    return tNow("generation.magiLinks.imageLimit");
  const profile = settings.mode === "audio" ? (isMusicModel(config) ? "lyrics_to_music" : "text_to_speech")
    : settings.mode === "image" ? (imageCount > 1 ? "images_to_image" : imageCount === 1 ? "image_to_image" : "text_to_image")
    : references.some((ref) => ref.role === "continuation") ? "video_continuation"
    : references.some((ref) => ref.node.data.kind === "video") ? "video_to_video"
    : references.some((ref) => ref.node.data.kind === "image") ? "image_to_video" : "text_to_video";
  const capabilityIssue = availabilityBlocker(config, profile);
  if (capabilityIssue) return capabilityIssue;
  if (
    !dubbing &&
    !settings.prompt.trim() &&
    !hasImplicitTextPrompt(settings, [...incoming, ...pinned], config) &&
    !promptOptionalWithMedia({
      profile: config.inputRules.profile,
      mode: settings.videoMode,
      hasMedia: (config.protocol === "sandai_magi" && Boolean(settings.referenceMediaUrls?.length)) ||
        references.some((ref) => ["image", "video", "audio"].includes(ref.node.data.kind)),
    })
  )
    return settings.mode !== "audio"
      ? tNow("errors.rules.promptRequired")
      : isMusicModel(config)
        ? tNow("errors.rules.musicStyle")
        : tNow("errors.rules.speechText");
  const rules = config.inputRules;
  if (rules.referencesAllowed === false && (incoming.length || pinned.length))
    return tNow("errors.rules.referencesUnsupported");
  const voiceApplies = audioTask !== "dubbing" && audioTask !== "separation";
  if (settings.mode === "audio" && !isMusicModel(config) && voiceApplies) {
    const issue = voiceIssue(settings.voiceSelection, rules.voiceLibrary);
    if (issue) return tNow(issue);
    if (
      settings.voiceSelection &&
      settings.voiceName !== settings.voiceSelection.voiceId
    )
      return tNow("voiceLibrary.selectRequired");
  }
  if (voiceApplies && rules.voiceRequired && !serviceVoice(settings))
    return tNow(rules.voiceLibrary ? "voiceLibrary.selectRequired" : "errors.rules.voiceRequired");
  if (rules.profile === "moss-image" && [...incoming, ...pinned].some((node) => node.data.kind === "text")) {
    let layout: unknown;
    try {
      layout = JSON.parse(settings.prompt);
    } catch {}
    if (layout !== null && typeof layout === "object" && !Array.isArray(layout))
      return tNow("errors.rules.layoutReferences");
  }
  if (
    rules.maxPromptCharacters != null &&
    Array.from(settings.prompt).length > rules.maxPromptCharacters
  )
    return tNow("errors.rules.promptTooLong", {
      limit: rules.maxPromptCharacters,
    });
  if (settings.mode === "image") {
    if (settings.imagePreset === "product-views")
      return tNow("errors.rules.productViews");
    if (
      !backendAspectRatios(settings, config).includes(settings.aspectRatio) ||
      !backendResolutions(settings, config).includes(settings.resolution)
    )
      return tNow("errors.rules.imageSize");
  }
  if (settings.mode === "audio" && isMusicModel(config)) {
    if (settings.audioCreationType !== "music")
      return tNow("errors.rules.musicModel");
    if (
      !(
        settings.durationSeconds >= MUSIC_SECONDS.min &&
        settings.durationSeconds <= MUSIC_SECONDS.max
      )
    )
      return tNow("errors.rules.musicDuration", {
        min: MUSIC_SECONDS.min,
        max: MUSIC_SECONDS.max,
      });
    if ((settings.lyrics ?? "").length > RULE_FACTS.lyricsMaxLength)
      return tNow("errors.rules.lyricsLimit");
    if (
      !config.inputRules.allowedKinds.includes("audio") &&
      [...incoming, ...pinned].some((node) => node.data.kind === "audio")
    )
      return tNow("errors.rules.referenceMusic");
    if (
      hasMusicReference(settings, [...incoming, ...pinned], config) &&
      !models.some(isScoreModel)
    )
      return tNow("errors.rules.transcriptionRequired");
  } else if (
    settings.mode === "audio" &&
    ((settings.audioCreationType && settings.audioCreationType !== "audio") ||
      (settings.audioMode &&
        settings.audioMode !== "tts" &&
        !config.inputRules.audioTasks?.length))
  )
    return tNow("errors.rules.speechOnly");
  if (
    settings.mode === "audio" &&
    settings.voiceName &&
    !settings.voiceSelection &&
    !isServiceVoice(settings.voiceName)
  )
    return tNow("errors.rules.voiceId");
  if (
    settings.mode === "video" &&
    settings.audioEnabled === false &&
    !generateAudioOptions({
      published: rules.generateAudioOptions ?? null,
      protocol: config.protocol,
    }).includes(false)
  )
    return tNow("errors.rules.audioDisable");
  if (settings.mode === "video") {
    if (rules.aspectRatiosByResolution &&
        !backendAspectRatios(settings, config, references.some(({ node }) => node.data.kind === "image")).includes(settings.aspectRatio))
      return tNow("errors.rules.videoAspectRatio");
    if (rules.profile === "seedance-2.6" && settings.seedance) {
      const { taskType, arkMedia } = settings.seedance;
      const media = references.filter((r) => ["image", "video", "audio"].includes(r.node.data.kind));
      if ((taskType === "edit" || taskType === "extend") &&
          !arkMedia.some((m) => m.role === "reference_video") &&
          !media.some((r) => r.node.data.kind === "video" &&
            (r.node.data.media?.durationSeconds ?? 0) >= (taskType === "edit" ? 4 : 2)))
        return tNow("generation.seedance.videoRequired");
      if (taskType === "reference" && !media.length && !arkMedia.length)
        return tNow("generation.seedance.referenceRequired");
    }
    const durations = backendDurations(config);
    if (
      settings.videoMode !== "control" && !settings.videoAutoDuration &&
      durations.length &&
      !durationMatches(settings.durationSeconds, durations, rules.fractionalDuration)
    )
      return tNow("errors.rules.duration");
    if (
      rules.outputResolutions &&
      !backendResolutions(settings, config, incoming).includes(
        settings.resolution,
      )
    )
      return tNow("errors.rules.resolution");
    if (
      !rules.videoModes.includes(backendVideoMode(settings, references, config))
    )
      return tNow("errors.rules.videoMode");
    if (settings.videoMode === "first-last") {
      if (settings.lastFrameNodeId && !rules.frameRoles?.includes("last_frame"))
        return tNow("errors.rules.lastFrame");
      if (
        settings.lastFrameNodeId &&
        !references.some((item) => item.role === "lastFrame")
      )
        return tNow("errors.rules.lastFrameMissing");
      if (
        settings.firstFrameNodeId &&
        !references.some((item) => item.role === "firstFrame")
      )
        return tNow("errors.rules.firstFrameMissing");
    }
    if (
      settings.videoMode === "continuation" &&
      references.filter((item) => item.role === "continuation").length !== 1
    )
      return tNow("errors.rules.continuationSource");
    if (settings.videoMode === "edit" || settings.videoMode === "extend") {
      const videos = references.filter((item) => item.node.data.kind === "video").length;
      if (!videos || (videos > 1 && !(isMuseVideo(config) && settings.videoMode === "extend")))
        return tNow("errors.rules.happywanSource");
    }
    if (settings.videoMode === "control") {
      const control = references.filter((item) => item.role === "control");
      if (control.length !== 1) return tNow("errors.rules.controlSource");
      const seconds = control[0]!.node.data.media?.durationSeconds;
      const [low, high] = RULE_FACTS.controlVideoSeconds;
      if (seconds !== undefined && (seconds < low || seconds > high + 0.05))
        return tNow("errors.rules.controlDuration", { low, high });
    }
  }
  const keyframes = references.filter((item) => item.role === "keyframe");
  if (keyframes.length) {
    const limit = rules.maxKeyframes ?? 0;
    if (!limit) return tNow("errors.rules.keyframeUnsupported");
    if (keyframes.length > limit) return tNow("errors.rules.keyframeCount", { limit });
    const frames = keyframes.map((item) => keyframeFrame(item.seconds ?? 0));
    if (frames.some((frame) => frame >= Math.round(settings.durationSeconds * RULE_FACTS.keyframeFps)))
      return tNow("errors.rules.keyframeTime", { seconds: settings.durationSeconds });
    if (new Set(frames).size !== frames.length) return tNow("errors.rules.keyframeDuplicate");
    if (!references.some((item) => item.role === "reference" && ["image", "video"].includes(String(item.node.data.kind))))
      return tNow("errors.rules.keyframeReference");
  }
  const count = (kind: string) =>
    references.filter(
      (item) =>
        item.role !== "continuation" && item.role !== "control" && item.role !== "keyframe" && item.node.data.kind === kind,
    ).length;
  for (const kind of ["image", "video", "audio"] as const) {
    const limit = availabilityInputLimit(config, profile, kind);
    const current = count(kind);
    if (limit !== null && current > limit)
      return tNow(kind === "image" ? "errors.capability.imageCount" : "errors.rules.serviceInputLimit", {
        kind: tNow(LABELS[kind] ?? "errors.rules.kindImage"), limit, current,
      });
  }
  for (const [kind, limit] of [
    ["image", rules.maxImages],
    ["video", videoReferenceLimit(config, settings.videoMode)],
    ["audio", rules.maxAudios],
  ] as const)
    if (count(kind) > limit)
      return tNow("errors.rules.referenceLimit", {
        kind: tNow(LABELS[kind] ?? "errors.rules.kindImage"),
        limit,
      });
  return null;
}

export const keyframeFrame = (seconds: number) =>
  Math.round((Math.round(seconds * 1000) * RULE_FACTS.keyframeFps) / 1000);

/** The same budget applies to following nodes, pinned assets and expanded subjects. */
export function referenceBudgetIssue(
  sources: readonly CanvasNode[],
  config: ModelConfig,
  settings?: GenerationSettings,
) {
  const sent = settings
    ? backendReferences(settings, sources, config).filter((ref) => ref.role !== "continuation")
    : undefined;
  const usable = sent
    ? sent.filter((ref) => ref.role !== "keyframe").map((ref) => ref.node)
    : sources.flatMap((node) =>
        node.type === "subject" ? subjectReferenceNodes(node) : [node],
      );
  let total = 0;
  const seen = new Set<string>();
  for (const source of sent ? sent.map((ref) => ref.node) : usable) {
    const key = `${source.id}:${source.type}:${source.data.src ?? source.data.text ?? ""}`;
    if (seen.has(key)) continue;
    seen.add(key);
    const size = nodeByteSize(source);
    const limit = referenceByteLimit({
      kind: source.type,
      imageBytes: config.inputRules.imageBytes,
      videoBytes: config.inputRules.videoBytes,
      audioBytes: config.inputRules.audioBytes,
    });
    if (size > limit) return tNow("errors.rules.referenceFileSize");
    total += size;
  }
  if (total > (config.inputRules.requestBytes ?? Infinity))
    return tNow("errors.rules.referenceBudget");
  const maximumSeconds = config.inputRules.referenceMediaSeconds;
  if (maximumSeconds != null) {
    const minimumSeconds = config.inputRules.referenceMediaMinSeconds ?? 0;
    for (const kind of ["video", "audio"] as const) {
      const seconds = usable.filter((source) => source.type === kind)
        .map((source) => source.data.media?.durationSeconds);
      if (seconds.some((value) => value == null || value < minimumSeconds) ||
          seconds.reduce<number>((sum, value) => sum + (value ?? 0), 0) > maximumSeconds)
        return tNow("errors.rules.referenceDuration", { minimum: minimumSeconds, maximum: maximumSeconds });
    }
  }
  for (const [kind, maximum] of [
    ["image", config.inputRules.maxImages],
    ["video", videoReferenceLimit(config, settings?.videoMode)],
    ["audio", config.inputRules.maxAudios],
  ] as const)
    if (
      !(config.kind === "agent" && kind !== "image") &&
      usable.filter((source) => source.type === kind).length > maximum
    )
      return tNow("errors.rules.referenceCount");
  return null;
}
