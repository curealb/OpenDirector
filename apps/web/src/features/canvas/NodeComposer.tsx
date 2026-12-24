import { ToolModelSetup, type ToolSetup } from "../providers/ToolModelSetup";
import { availabilitySummary } from "../providers/availabilityPresentation.ts";
import { VoiceLibrary } from "../library/VoiceLibrary";
import { MagiReferenceLinks } from "./MagiReferenceLinks";
import { modelDescription } from "../providers/modelDescriptions";
import { SearchableSelect } from "./SearchableSelect";
import { providerLabel } from "../providers/providerPresets";
import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { assetSource } from "../../backend/assetSource.ts";
import {
  assetKind,
  normalizeContent,
  presetOnlyContent,
  type ReferenceContent,
} from "../assistant/chatReferenceContent.ts";
import { referenceCandidates } from "./referenceCandidates.ts";
import { generationContent } from "./generationReferenceContent.ts";
import {
  presetImageTitles,
  presetPart,
  presetSkillText,
  promptWithPreset,
  supportsFaceEmphasis,
  withPresetPart,
  type PromptSkillPreset,
} from "../assistant/promptSkill.ts";
import { translateToolText } from "../media-tools/toolText.ts";
import type { MessageKey } from "../../i18n/types.ts";

import type { CanvasNode, CanvasNodeData, GenerationSettings } from "../providers/model";
import { LOCAL_DEMO_MODEL, usableVideoNode } from "../providers/model";
import { CanvasIcon } from "./CanvasIcon";
import { TooltipButton } from "./TooltipButton";
import { ComposerPopover } from "./ComposerPopover";
import type { ComposerPreviewSpace } from "./composerPopoverGeometry";
import { DubbingControls } from "./DubbingControls";
import { SeedVoicePicker, type SeedVoiceOption } from "./SeedVoicePicker";
import { DurationControl } from "./DurationControl";
import { ReferenceThumbnail } from "./ReferenceThumbnail";
import {
  h3FrameCount,
  changeGenerationSettings,
  generationBlocker,
  generationModel,
  generationReferenceIssue,
  generationReferenceRole,
  outputVideoNeedsStorage,
  GENERATION_RATIOS,
} from "./generationCatalog.ts";
import {
  backendBlocker,
  referenceBudgetIssue,
  backendModel,
  backendResolutions,
  klingResolution,
  backendDurations,
  serviceGenerationSettings,
  backendAspectRatios,
  happywan4K,
  isMuseVideo,
  backendReferenceIssue,
  backendReferences,
  modelLabel,
  isGenerationModel,
  isMusicModel,
  hasMusicReference,
  hasImplicitTextPrompt,
  MUSIC_SECONDS,
  type ModelConfig,
} from "../../backend/rules.ts";
import { resolveGenerationModel } from "../providers/modelResolution.ts";
import {
  AUDIO_TASKS,
  DUBBING_LANGUAGES,
  SEED_AUDIO_VOICE_PRESETS,
  chosenAudioTask,
  declaredAudioTasks,
  defaultDubbingTargetLanguage,
  presetVoiceSelection,
  quotedSpeech,
  retitleDubbingLanguage,
  validDubbingLanguage,
  validPublicVideoUrl,
  type AudioTask,
} from "../media-tools/audioTask.ts";
import { AudioTaskPicker } from "./AudioTaskPicker";
import { SeedVideoLink } from "./SeedVideoLink";
import { GenerationComposerShell } from "./GenerationComposerShell";
import { SeedanceControls } from "./SeedanceControls";
import { useI18n } from "../../i18n/I18nProvider";
import {
  generationEditIdentity,
  getNodeGenerationSettings,
} from "./generationSettings.ts";
import { AssetMedia } from "../library/useAssetMedia.tsx";
export { getNodeGenerationSettings };
import {
  GenerationReferenceEditor,
  type GenerationReferenceHandle,
  type GenerationReferenceControls,
} from "./GenerationReferenceEditor";
import "./nodes.css";
import { KlingDraft, higgsfieldEstimate } from "./KlingDraft";
import type { GenerationJob } from "./generationHistory.ts";
import {
  frameImageLimitIssue,
  frameImageLimitMessage,
  frameSelection,
} from "./frameReferences.ts";
import { composerReferenceVisibility } from "./composerReferenceVisibility.ts";
import {
  promptOptimizationNoticeKeys,
  type PromptOptimizationResult,
} from "./promptOptimization.ts";

export interface NodeComposerProps {
  selectedNode: CanvasNode | null;
  projectId: string;
  focusRequest?: {
    projectId: string;
    nodeId: string;
    token: string;
  } | null;
  promptFocusBlocked?: boolean;
  onFocusRequestHandled?: (request: {
    projectId: string;
    nodeId: string;
    token: string;
  }) => void;
  previewSpace?: ComposerPreviewSpace;
  incomingNodes: CanvasNode[];
  /** Pinned assets included in run-before reference checks, not frame-slot limits. */
  pinnedPrecheck?: CanvasNode[];
  /** Images available for the preset preview, including sources hidden on the canvas. */
  presetSources?: readonly CanvasNode[];
  onUpdate: (data: Partial<CanvasNodeData>, previewRatio?: string) => void;
  onRun: () => void;
  currentDraft?: GenerationJob;
  onFinalizeDraft?: (id: string) => Promise<void>;
  onDraftHistory?: () => void;
  lastOptimizedText?: string;
  onPromptOptimized?: (text: string) => void;
  onOptimizePrompt?: (
    data: { prompt: string; inlineReferences: string[] },
    signal: AbortSignal,
  ) => Promise<PromptOptimizationResult>;
  onCancel: () => void;
  onPickReference: (field: "firstFrameNodeId" | "lastFrameNodeId") => void;
  /** Failures and warnings worth a canvas toast instead of an inline note. */
  onOptimizationNotice?: (message: string, error: boolean) => void;
  running?: boolean;
  /** Image presets published by the tool catalog; applied as prompt skills. */
  imagePresets?: readonly PromptSkillPreset[];

  /** Models configured in the local API, usable alongside the catalog. */
  backendModels?: readonly ModelConfig[];
  onCheckModels?: (ids: readonly string[]) => Promise<void>;
  removeWatermark?: boolean;
  referenceControls?: GenerationReferenceControls;
  /** Opens model settings on the category the node needs when none is configured. */
  modelSetupFor?: (capability: string) => ToolSetup | undefined;
  onConfigureModel?: (kind: "image" | "video" | "audio") => void;
}

export type ComposerSettings = GenerationSettings;
const ratios = GENERATION_RATIOS;
type Panel =
  | "setup"
  | "parameters"
  | "duration"
  | "voices"
  | "voiceMenu"
  | "task"
  | "dubbing"
  | "videoLink"
  | null;
/** 239 s → "3:59", for reference lengths. */
function clockTime(seconds: number) {
  const whole = Math.round(seconds);
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, "0")}`;
}

/** Built-in demo voice id; the visible label is localized separately. */
const DEMO_VOICE = "动漫海绵";

/** Help shown beside a preset chip while the prompt is empty. */
const PRESET_HELP: Record<
  string,
  { description: MessageKey; ratios: readonly string[] }
> = {
  "three-view": {
    description: "generation.preset.description.three-view",
    ratios: ["16:9", "3:2"],
  },
  "four-view": {
    description: "generation.preset.description.four-view",
    ratios: ["21:9", "16:9", "3:2"],
  },
  "face-three-view": {
    description: "generation.preset.description.face-three-view",
    ratios: ["21:9", "16:9", "3:2"],
  },
  "product-three-view": {
    description: "generation.preset.description.product-three-view",
    ratios: ["16:9", "3:2"],
  },
  storyboard: {
    description: "generation.preset.description.storyboard",
    ratios: ["16:9", "3:2"],
  },
  "multi-camera": {
    description: "generation.preset.description.multi-camera",
    ratios: ["16:9", "3:2"],
  },
};

export function NodeComposer({
  selectedNode,
  projectId,
  focusRequest = null,
  promptFocusBlocked = false,
  onFocusRequestHandled,
  previewSpace,
  incomingNodes,
  pinnedPrecheck,
  presetSources,
  onUpdate,
  onRun,
  currentDraft,
  onFinalizeDraft,
  onDraftHistory,
  lastOptimizedText,
  onPromptOptimized,
  onOptimizePrompt,
  onCancel,
  onPickReference,
  onOptimizationNotice,
  running = false,
  imagePresets = [],
  backendModels = [],
  onCheckModels,
  removeWatermark = false,
  referenceControls,
  onConfigureModel,
  modelSetupFor,
}: NodeComposerProps) {
  const { t, locale } = useI18n();
  const [openPanel, setPanel] = useState<Panel>(null);
  const visibleModelIds = backendModels
    .filter((item) => item.kind === selectedNode?.data.kind)
    .map((item) => item.id)
    .join(",");
  useEffect(() => {
    if (selectedNode && visibleModelIds)
      void onCheckModels?.(visibleModelIds.split(","));
  }, [selectedNode?.id, visibleModelIds, onCheckModels]);
  const rootRef = useRef<HTMLDivElement>(null);
  const panelAnchor = useRef<HTMLElement | null>(null);
  const mentions = useRef<GenerationReferenceHandle>(null);
  const pendingOptimization = useRef<AbortController | null>(null);
  const restoreFocus = useRef(false);
  const focusHandled = useRef(onFocusRequestHandled);
  focusHandled.current = onFocusRequestHandled;
  const [optimizing, setOptimizing] = useState(false);
  /** Preset popovers hold their own anchor: they are not composer panels. */
  const [presetPromptAnchor, setPresetPromptAnchor] =
    useState<HTMLElement | null>(null);
  const [presetTuneAnchor, setPresetTuneAnchor] = useState<HTMLElement | null>(
    null,
  );
  const [presetCopied, setPresetCopied] = useState(false);
  /** Hover hint for the preset selector, anchored to its own rect. */
  const [presetHint, setPresetHint] = useState<HTMLElement | null>(null);
  const presetHintId = useId();
  const presetHintElement = useRef<HTMLDivElement>(null);
  const presetHintEnabled =
    selectedNode?.type === "image" && !running && !optimizing;
  const presetValue =
    selectedNode?.type === "image"
      ? (selectedNode.data.settings?.imagePreset ?? "none")
      : "none";
  const panel = running || optimizing ? null : openPanel;
  const [optimizedText, setOptimizedText] = useState(lastOptimizedText);
  const latestRunning = useRef(running);
  latestRunning.current = running;
  const optimizationDraft = useRef("");
  useEffect(
    () => () => {
      pendingOptimization.current?.abort();
      pendingOptimization.current = null;
    },
    [],
  );
  useLayoutEffect(() => {
    if (optimizing || !restoreFocus.current) return;
    restoreFocus.current = false;
    mentions.current?.focusPrompt();
  }, [optimizing]);
  useLayoutEffect(() => {
    const request = focusRequest;
    if (
      !request ||
      request.projectId !== projectId ||
      request.nodeId !== selectedNode?.id ||
      promptFocusBlocked
    )
      return;
    let cancelled = false;
    let frame = 0;
    const attempt = () => {
      if (cancelled) return;
      if (mentions.current?.focusPrompt()) {
        focusHandled.current?.(request);
        return;
      }
      frame = requestAnimationFrame(attempt);
    };
    attempt();
    return () => {
      cancelled = true;
      cancelAnimationFrame(frame);
    };
  }, [focusRequest, projectId, promptFocusBlocked, selectedNode?.id]);
  useEffect(() => {
    setPanel(null);
  }, [selectedNode?.id, running]);
  useEffect(() => {
    setPresetHint(null);
  }, [selectedNode?.id, presetHintEnabled]);
  useLayoutEffect(() => {
    const tip = presetHintElement.current;
    if (!presetHintEnabled || !presetHint || !tip) return;
    const anchor = presetHint.getBoundingClientRect();
    const { width, height } = tip.getBoundingClientRect();
    const left = anchor.left + (anchor.width - width) / 2;
    const top = anchor.top - height - 8;
    tip.style.left = `${Math.max(12, Math.min(innerWidth - width - 12, left))}px`;
    tip.style.top = `${Math.max(12, Math.min(innerHeight - height - 12, top >= 12 ? top : anchor.bottom + 8))}px`;
    const hide = () => setPresetHint(null);
    window.addEventListener("resize", hide);
    window.addEventListener("scroll", hide, true);
    return () => {
      window.removeEventListener("resize", hide);
      window.removeEventListener("scroll", hide, true);
    };
  }, [presetHint, presetHintEnabled, t]);
  useEffect(() => {
    setPresetPromptAnchor(null);
    setPresetTuneAnchor(null);
  }, [selectedNode?.id, presetValue, running]);

  if (
    !selectedNode ||
    !["image", "video", "audio"].includes(selectedNode.data.kind)
  )
    return null;
  const settings = getNodeGenerationSettings(selectedNode, backendModels);
  const mode = settings.mode;
  const canOptimizeKind = mode === "image" || mode === "video";
  const draft = canOptimizeKind
    ? generationContent(selectedNode, incomingNodes)
    : [];
  const promptText = (content: ReferenceContent) =>
    content
      .flatMap((part) => (part.type === "text" ? [part.text] : []))
      .join("");
  const inputText = promptText(draft);
  optimizationDraft.current = canOptimizeKind
    ? generationEditIdentity(selectedNode, draft)
    : "";
  const canOptimize = Boolean(
    onOptimizePrompt &&
    inputText.trim() &&
    inputText !== optimizedText &&
    !running &&
    !optimizing,
  );
  /** The text still is exactly what the last optimization produced. */
  const alreadyOptimized = Boolean(
    optimizedText && inputText.trim() && inputText === optimizedText,
  );
  const optimize = async () => {
    const before = mentions.current?.promptContent();
    if (
      !onOptimizePrompt ||
      !canOptimize ||
      pendingOptimization.current ||
      !before
    )
      return;
    const identity = optimizationDraft.current;
    const references: Extract<
      ReferenceContent[number],
      { type: "reference" }
    >[] = [];
    const prompt = before
      .map((part) => {
        if (part.type === "text") return part.text;
        if (part.type !== "reference") return "";
        references.push(part);
        return `[[OD_REF_${references.length}]]`;
      })
      .join("");
    const inlineReferences = references.map(
      (part) =>
        part.referenceId ??
        (part.nodeId ? referenceControls?.referenceId(part.nodeId) : undefined),
    );
    if (inlineReferences.some((id) => !id)) {
      onOptimizationNotice?.(t("generation.optimize.changed"), true);
      return;
    }
    const controller = new AbortController();
    pendingOptimization.current = controller;
    setPanel(null);
    setOptimizing(true);
    try {
      const result = await onOptimizePrompt(
        {
          prompt,
          inlineReferences: inlineReferences.filter((id): id is string =>
            Boolean(id),
          ),
        },
        controller.signal,
      );
      controller.signal.throwIfAborted();
      if (latestRunning.current || optimizationDraft.current !== identity)
        throw new Error(t("generation.optimize.changed"));
      const output: ReferenceContent = result.prompt
        .split(/(\[\[OD_REF_[1-9][0-9]*\]\])/)
        .flatMap<ReferenceContent[number]>((text) => {
          const index = /^\[\[OD_REF_(\d+)\]\]$/.exec(text)?.[1];
          if (!index) return text ? [{ type: "text" as const, text }] : [];
          const reference = references[Number(index) - 1];
          return reference ? [reference] : [];
        });
      const rewritten = normalizeContent(
        withPresetPart(output, presetPart(before) ?? null),
      );
      if (!mentions.current?.replacePrompt(rewritten))
        throw new Error(t("generation.optimize.changed"));
      const text = promptText(rewritten);
      setOptimizedText(text);
      onPromptOptimized?.(text);
      const notices = promptOptimizationNoticeKeys(result);
      if (notices.length)
        onOptimizationNotice?.(
          notices.map((key) => t(key)).join(" "),
          false,
        );
    } catch (error) {
      if (!controller.signal.aborted)
        onOptimizationNotice?.(
          error instanceof Error
            ? error.message
            : t("generation.optimize.failed"),
          true,
        );
    } finally {
      if (pendingOptimization.current === controller) {
        pendingOptimization.current = null;
        restoreFocus.current = true;
        setOptimizing(false);
      }
    }
  };
  const backend = Boolean(settings.modelConfigId);
  const config = backendModel(settings, backendModels);
  const voiceRequired = Boolean(config?.inputRules.voiceRequired);
  const voiceLibrary = config?.inputRules.voiceLibrary;
  const imageQualities =
    mode === "image" ? config?.inputRules.imageQualities : undefined;
  const serviceModels = backendModels.filter(
    (item) => item.kind === mode && isGenerationModel(item),
  );
  const setup = !serviceModels.length && mode !== "audio"
    ? modelSetupFor?.(mode === "image" ? "image.generate" : "video.generate")
    : undefined;
  const configuring = panel === "setup" && setup && (setup.missing.length > 0 || !!setup.refreshError);
  useEffect(() => {
    if (panel === "setup" && !configuring) setPanel(null);
  }, [panel, configuring]);
  const resolution = resolveGenerationModel(settings, mode, backendModels);
  const unconfigured = resolution.status === "unconfigured";
  const referenceIssue = (node: CanvasNode) =>
    !backend
      ? generationReferenceIssue(node, settings, t)
      : config
        ? backendReferenceIssue(node, settings, config)
        : t("generation.model.unavailable");
  // The chip mirrors the saved preset and supplies its own prompt.
  const activePreset =
    mode === "image"
      ? imagePresets.find((item) => item.value === presetValue)
      : undefined;
  const faceEmphasis =
    settings.faceEmphasis === true && supportsFaceEmphasis(activePreset);
  const presetPromptText = activePreset
    ? presetSkillText(
        activePreset,
        presetImageTitles(
          settings,
          presetSources ?? [...incomingNodes, ...(pinnedPrecheck ?? [])],
          config,
        ),
        faceEmphasis,
      )
    : "";
  const checkedSettings = {
    ...settings,
    prompt: promptWithPreset(settings.prompt, presetPromptText),
  };
  const audioTasks =
    mode === "audio" ? declaredAudioTasks(config?.inputRules.audioTasks) : [];
  const audioTask = chosenAudioTask(settings, audioTasks);
  const dubbing = audioTasks.length > 0 && audioTask === "dubbing";
  const separation = mode === "audio" && audioTask === "separation";
  const seedAudio = config?.inputRules.profile === "seed-audio";
  const voiceApplies =
    seedAudio && audioTask !== "dubbing" && audioTask !== "separation";
  const compactAudioParameters = seedAudio && audioTasks.length > 0;
  const seedVoice = settings.voiceName?.trim() ?? "";
  const seedVoiceFromLibrary =
    seedVoice !== "" && settings.voiceSelection?.voiceId === seedVoice;
  const seedVoicePreset =
    seedVoice !== "" &&
    (SEED_AUDIO_VOICE_PRESETS as readonly string[]).includes(seedVoice);
  const seedVoiceUnknown =
    seedVoice !== "" && !seedVoiceFromLibrary && !seedVoicePreset;
  const seedVoiceOptions: SeedVoiceOption[] = [
    {
      id: "",
      label: t("generation.field.defaultVoiceChoice"),
      selected: seedVoice === "",
    },
    ...(seedVoiceFromLibrary && !seedVoicePreset
      ? [
          {
            id: seedVoice,
            label: settings.voiceSelection?.name ?? seedVoice,
            selected: true,
          },
        ]
      : []),
    ...(seedVoiceUnknown
      ? [
          {
            id: seedVoice,
            label: t("generation.field.customVoice", { id: seedVoice }),
            selected: true,
          },
        ]
      : []),
    ...SEED_AUDIO_VOICE_PRESETS.map((voice) => ({
      id: voice,
      label: t(`generation.voice.seed.${voice}` as MessageKey),
      selected: seedVoice === voice,
    })),
    ...(voiceLibrary
      ? [
          {
            id: "__library__",
            label: t("generation.voice.libraryChoice"),
            selected: false,
          },
        ]
      : []),
  ];
  const chooseSeedVoice = (value: string) => {
    if (value === seedVoice) return;
    updateSettings({
      voiceName: value || undefined,
      voiceSelection: (SEED_AUDIO_VOICE_PRESETS as readonly string[]).includes(value)
        ? presetVoiceSelection(
            value,
            voiceLibrary?.connectionId,
            t(`generation.voice.seed.${value}` as MessageKey),
          )
        : undefined,
    });
  };
  const dubbingTarget =
    validDubbingLanguage(settings.targetLanguage) ??
    defaultDubbingTargetLanguage(validDubbingLanguage(settings.sourceLanguage));
  const dubbingTargetLabel = t(
    `generation.language.${dubbingTarget}` as MessageKey,
  );
  const referencedVideo = [...incomingNodes, ...(pinnedPrecheck ?? [])].some(
    usableVideoNode,
  );
  const videoLink = validPublicVideoUrl(settings.videoUrl);
  const hasVideoSource = referencedVideo || Boolean(videoLink);
  const tav2aHint =
    seedAudio &&
    audioTask === "text2audio" &&
    referencedVideo &&
    quotedSpeech(settings.prompt) !== null;
  const outputVideoAvailable =
    seedAudio && audioTask === "text2audio" && hasVideoSource;
  const outputVideoStorageMissing = outputVideoNeedsStorage(
    outputVideoAvailable,
    settings.outputVideo,
    config?.storageReady,
  );
  const audioReferenceAttached =
    mode === "audio" &&
    ([...incomingNodes, ...(pinnedPrecheck ?? [])].some(
      (node) => node.data.kind === "audio",
    ) ||
      (referenceControls?.pinned ?? []).some(
        (asset) => assetKind(asset) === "audio",
      ));
  const dubbingAudioConflict = dubbing && audioReferenceAttached;
  const localStopped =
    config?.protocol === "comfyui" && config.localRuntimeRunning === false;
  const blocker = unconfigured
    ? t("generation.model.unconfigured")
    : localStopped
      ? t("generation.model.localStopped")
      : dubbingAudioConflict
        ? t("generation.dubbing.audioReferenceConflict")
        : outputVideoStorageMissing
          ? t("generation.outputVideo.storageRequired")
            : backend
            ? backendBlocker(
                checkedSettings,
                incomingNodes,
                backendModels,
                pinnedPrecheck,
              )
            : generationBlocker(checkedSettings, incomingNodes, t);
  const canRun = !blocker;
  // A blank prompt falls back to connected text references.
  const implicitTextPrompt = Boolean(
    config &&
    hasImplicitTextPrompt(
      settings,
      [...incomingNodes, ...(pinnedPrecheck ?? [])],
      config,
    ),
  );
  const model = backend ? undefined : generationModel(settings);
  const resolutions = backend
    ? backendResolutions(settings, config, incomingNodes)
    : (model?.resolutions ?? []);
  const muse = isMuseVideo(config);
  const firstLast = !muse && mode === "video" && settings.videoMode === "first-last";
  const klingPreview = config?.inputRules.profile === "higgsfield-kling-4.5-preview";
  const officialPreview = config?.protocol === "kling_video" && config.modelId === "kling-4.5-preview";
  const supportsDraft = klingPreview || officialPreview || config?.protocol === "runninghub";
  const generatingDraft = supportsDraft && !!config && klingResolution(
    settings.resolution, config.protocol, config.inputRules.videoCapabilities, resolutions,
  ) === "480P";
  const frameRatio = supportsDraft && firstLast && Boolean(
    settings.firstFrameNodeId || settings.lastFrameNodeId ||
    pinnedPrecheck?.some((node) => node.data.kind === "image"),
  );
  const displayedRatio = frameRatio ? "auto" : settings.aspectRatio;
  const showMagiLinks = mode === "video" && (config?.protocol === "opendev_magi" ||
    (config?.protocol === "sandai_magi" && (!firstLast || Boolean(settings.referenceMediaUrls?.length))));
  // Service speech models only read text aloud.
  const music =
    mode === "audio" &&
    (backend
      ? Boolean(config && isMusicModel(config))
      : settings.audioCreationType === "music");
  const reading =
    mode === "audio" &&
    !music &&
    !config?.inputRules.audioTasks?.length &&
    (backend || settings.audioMode === "tts");
  // YuE2-style music models can follow one connected recording.
  const musicReferences =
    music && Boolean(config?.inputRules.allowedKinds.includes("audio"));
  const referenceVisibility = composerReferenceVisibility({
    firstLast,
    reading,
    music,
    musicReferences,
    incomingCount: incomingNodes.length,
    mode,
  });
  const fixedReferences =
    mode === "video" ? referenceControls?.pinned : undefined;
  const promptContent = selectedNode.data.promptContent;
  const fixedReferenceIds =
    fixedReferences?.length && promptContent
      ? new Set(
          promptContent.flatMap((part) =>
            part.type === "reference" && part.binding === "asset"
              ? [part.referenceId]
              : [],
          ),
        )
      : undefined;
  const visibleFixedReferences =
    fixedReferences?.filter(
      (asset) => !fixedReferenceIds || fixedReferenceIds.has(asset.referenceId),
    ) ?? [];
  const followsReference = Boolean(
    config && hasMusicReference(settings, incomingNodes, config),
  );
  const referenceSeconds = followsReference
    ? incomingNodes.find((node) => node.data.kind === "audio")?.data.media
        ?.durationSeconds
    : undefined;
  // New music nodes follow the reference length until the user turns it off.
  const lengthFromReference =
    followsReference && (settings.durationFromReference ?? true);
  const frameCandidates = incomingNodes.filter(
    (node) => node.data.kind === "image",
  );
  const projectFrames = firstLast && referenceControls?.onFrame
    ? referenceCandidates(
        referenceControls.nodes.filter((source) => source.type === "image"),
        referenceControls.assets.filter((asset) => asset.kind === "image"),
        referenceControls.issue,
      ).filter((item) => !frameCandidates.some((source) => item.id === `node:${source.id}`))
    : [];
  const pinnableFrames =
    mode === "video" &&
    backend &&
    frameCandidates.length > 0 &&
    (settings.videoMode ?? "reference") === "reference" &&
    ((config?.inputRules.maxKeyframes ?? 0) > 0 ||
      frameCandidates.some((node) =>
        settings.pinnedFrames?.some((frame) => frame.nodeId === node.id),
      ));
  const serviceSeconds = backendDurations(config);
  const duration =
    backend && mode === "video"
      ? serviceSeconds.length
        ? { min: serviceSeconds[0]!, max: serviceSeconds.at(-1)!, step: 1 }
        : undefined
      : backend && music
        ? { min: MUSIC_SECONDS.min, max: MUSIC_SECONDS.max, step: 1 }
        : model?.duration;
  const serviceModes = config?.inputRules.videoModes ?? [];
  const seedance26 = mode === "video" && config?.inputRules.profile === "seedance-2.6";
  const happywan = mode === "video" && config?.protocol === "happywan_video";
  const fourK = happywan4K(settings, config);
  const hasFrame = firstLast && [...incomingNodes, ...(pinnedPrecheck ?? [])].some((node) => node.data.kind === "image");
  const videoEdit = settings.videoMode === "edit" || (seedance26 && settings.seedance?.taskType === "edit");
  const adaptiveVideo = videoEdit || (seedance26 && settings.seedance?.taskType === "extend") || settings.videoMode === "extend";
  const autoVideoDuration = (happywan || seedance26) && (videoEdit || settings.videoAutoDuration);
  const supportsControl = mode === "video" && serviceModes.includes("control");
  // The adapter derives duration from the control clip and aligns to model frames.
  const followsControl =
    backend && mode === "video" && settings.videoMode === "control";
  const durationValues = followsControl || autoVideoDuration
    ? []
    : backend && mode === "video"
      ? serviceSeconds
      : duration
        ? Array.from(
            {
              length:
                Math.floor((duration.max - duration.min) / duration.step) + 1,
            },
            (_, index) => duration.min + index * duration.step,
          )
        : [];
  const hasDurationPicker = supportsControl || happywan || durationValues.length > 0;
  const videoModes = [
    ["reference", t(muse ? "generation.mode.museReference" : "generation.mode.reference")],
    ...(!muse ? [["first-last", t("generation.mode.firstLast")] as const] : []),
    ...(serviceModes.includes("edit") ? [["edit", t("generation.mode.edit")] as const] : []),
    ...(serviceModes.includes("extend") ? [["extend", t("generation.mode.extend")] as const] : []),
    ...(serviceModes.includes("continuation")
      ? [["continuation", t("generation.mode.continuation")] as const]
      : []),
    ...(serviceModes.includes("control")
      ? [["control", t("generation.mode.control")] as const]
      : []),
  ] as const;
  const modeUnsupported = (value: NonNullable<ComposerSettings["videoMode"]>) =>
    (value === "first-last" &&
      Boolean(
        frameImageLimitIssue(
          { ...settings, videoMode: "first-last" },
          incomingNodes,
        ),
      )) ||
    (backend
      ? !(value === "continuation" || value === "control" || value === "edit" || value === "extend"
          ? serviceModes.includes(value)
          : value === "first-last"
            ? serviceModes.includes("first_frame") &&
              config?.inputRules.frameRoles?.length !== 0
            : serviceModes.includes("reference") ||
              serviceModes.includes("first_frame"))
      : Boolean(model?.videoModes && !model.videoModes.includes(value)));
  const chooseModel = (value: string) => {
    const service = serviceModels.find((item) => `config:${item.id}` === value);
    if (!service) {
      updateSettings({
        model: value,
        modelConfigId: undefined,
        ...(settings.videoMode === "continuation" ||
        settings.videoMode === "control" || adaptiveVideo
          ? { videoMode: "reference" as const }
          : {}),
      });
      return;
    }
    const selected = serviceGenerationSettings(
      { ...settings, model: modelLabel(service), modelConfigId: service.id },
      service,
      incomingNodes,
      true,
    );
    updateSettings(selected);
  };
  const updateSettings = (patch: Partial<ComposerSettings>) => {
    if (pendingOptimization.current) return;
    const next = changeGenerationSettings(settings, patch);
    const target = backendModel(next, backendModels);
    const changed: Partial<CanvasNodeData> = {
      settings: target
        ? serviceGenerationSettings(next, target, incomingNodes)
        : next,
    };
    if (
      dubbing &&
      patch.targetLanguage &&
      patch.targetLanguage !== settings.targetLanguage
    ) {
      const nextLabel = t(
        `generation.language.${patch.targetLanguage}` as MessageKey,
      );
      let title = retitleDubbingLanguage(
        selectedNode.data.title,
        dubbingTargetLabel,
        nextLabel,
      );
      if (
        title === selectedNode.data.title &&
        nextLabel !== dubbingTargetLabel
      ) {
        for (const language of DUBBING_LANGUAGES) {
          const label = t(`generation.language.${language}` as MessageKey);
          const candidate = retitleDubbingLanguage(
            selectedNode.data.title,
            label,
            nextLabel,
          );
          if (candidate !== selectedNode.data.title) {
            title = candidate;
            break;
          }
        }
      }
      if (title !== selectedNode.data.title) changed.title = title;
    }
    onUpdate(
      changed,
      mode === "video" && patch.aspectRatio ? changed.settings?.aspectRatio : undefined,
    );
  };
  useEffect(() => {
    if (mode !== "video" || !config) return;
    const modes = config.inputRules.videoModes;
    const current = settings.videoMode ?? "reference";
    if (current === "reference" && !modes.includes("reference") && modes.includes("first_frame"))
      updateSettings({ videoMode: "first-last" });
  }, [config?.id, settings.videoMode, mode]);
  const presetHelp = activePreset ? PRESET_HELP[activePreset.value] : undefined;
  const availableRatios = config
    ? backendAspectRatios(settings, config, hasFrame)
    : undefined;
  const recommendedRatio = availableRatios
    ? presetHelp?.ratios.find((ratio) => availableRatios.includes(ratio))
    : presetHelp?.ratios[0];
  const presetDescription = presetHelp
    ? [
        t(presetHelp.description),
        ...(recommendedRatio
          ? [
              t("generation.preset.description.recommendedRatio", {
                ratio: recommendedRatio,
              }),
            ]
          : []),
        ...(faceEmphasis
          ? [t("generation.preset.description.faceEmphasis")]
          : []),
      ].join(locale === "zh-CN" ? "" : " ")
    : "";
  const applyPreset = (value: string) => {
    setPanel(null);
    setPresetPromptAnchor(null);
    setPresetTuneAnchor(null);
    updateSettings({ imagePreset: value, faceEmphasis: false });
  };
  const toggleFaceEmphasis = () => {
    if (!activePreset) return;
    updateSettings({ faceEmphasis: !faceEmphasis });
  };
  const togglePanel = (next: Panel, anchor: HTMLElement) => {
    panelAnchor.current = anchor;
    setPanel((current) => (current === next ? null : next));
  };
  const setFloatingPanel = (
    next: "task" | "dubbing" | "videoLink" | "voiceMenu",
    open: boolean,
  ) => setPanel((current) => (open ? next : current === next ? null : current));
  const setAudioTask = (next: AudioTask) => {
    updateSettings({
      audioTask: next,
      ...(next === "dubbing"
        ? {
            targetLanguage:
              validDubbingLanguage(settings.targetLanguage) ??
              defaultDubbingTargetLanguage(settings.sourceLanguage),
          }
        : {
            targetLanguage: undefined,
            sourceLanguage: undefined,
          }),
    });
  };
  const insertReference = (node: CanvasNode) => mentions.current?.insert(node);
  const openReferenceUpload = () => {
    if (
      mode === "audio" &&
      audioTask === "dubbing" &&
      incomingNodes.some(usableVideoNode)
    ) {
      mentions.current?.notify(t("generation.reference.dubbingUpload"));
      return;
    }
    mentions.current?.openUpload();
  };
  const popoverProps = {
    anchor: panelAnchor.current,
    composer: rootRef.current,
    onClose: () => setPanel(null),
  };

  return (
    <GenerationComposerShell
      composerRef={rootRef}
      label={t("generation.composer.title", {
        title: selectedNode.data.title,
      })}
      running={running || optimizing}
      optimizing={optimizing}
      onEscape={() => {
        setPanel(null);
        pendingOptimization.current?.abort();
      }}
    >
      {configuring && <ToolModelSetup {...setup} onBack={() => setPanel(null)} />}
      <div className="cw-composer-body">
        {firstLast && (
          <div
            className="cw-frame-slots"
            aria-label={t("generation.frame.title")}
          >
            {(
              [
                ["firstFrameNodeId", t("generation.frame.first")],
                ["lastFrameNodeId", t("generation.frame.last")],
              ] as const
            ).map(([field, label], index) => {
              const id = settings[field];
              const node = frameCandidates.find((item) => item.id === id);
              const blocked =
                backend &&
                field === "lastFrameNodeId" &&
                !config?.inputRules.frameRoles?.includes("last_frame");
              const unavailable = Boolean(
                id && (!node?.data.src || node.data.assetState === "missing"),
              );
              const offCanvas =
                !!id &&
                !!referenceControls &&
                !referenceControls.visibleNodes.some(
                  (source) => source.id === id,
                );
              return (
                <div
                  key={field}
                  className={`cw-frame-slot${index === 1 ? " cw-frame-last" : ""}${unavailable ? " cw-frame-unavailable" : ""}${blocked && !id ? " cw-frame-disabled" : ""}${offCanvas ? " is-off-canvas" : ""}`}
                  title={
                    offCanvas ? t("generation.frame.offCanvas") : undefined
                  }
                >
                  <span className="cw-frame-thumbnail">
                    {node?.data.src && node.data.assetState !== "missing" ? (
                      <AssetMedia
                        as="img"
                        src={node.data.src}
                        alt={`${label}：${node.data.title}`}
                        draggable={false}
                      />
                    ) : (
                      <CanvasIcon name="plus" size={20} />
                    )}
                  </span>
                  <select
                    aria-label={t("generation.frame.select", { label })}
                    value={id ?? ""}
                    disabled={running || (blocked && !id)}
                    title={
                      blocked
                        ? t("generation.frame.onlyFirst")
                        : unavailable
                          ? t("generation.frame.sourceUnavailable", { label })
                          : node
                            ? t("generation.frame.chooseImageTitle", {
                                label,
                                title: node.data.title,
                              })
                            : t("generation.frame.chooseImage", { label })
                    }
                    onChange={(event) => {
                      const option = projectFrames.find((item) => item.id === event.target.value);
                      if (option) return mentions.current?.addFrame(option, field);
                      if (event.target.value === "__add_reference__") return onPickReference(field);
                      updateSettings(frameSelection(settings, field, event.target.value || undefined, config?.protocol));
                    }}
                  >
                    <option value="">{t("generation.frame.noUse", { label })}</option>
                    {id && !node && (
                      <option value={id}>
                        {t("generation.frame.missingOriginal")}
                      </option>
                    )}
                    {frameCandidates.map((item) => (
                      <option
                        key={item.id}
                        value={item.id}
                        disabled={
                          blocked ||
                          !item.data.src ||
                          item.data.assetState === "missing"
                        }
                      >
                        {item.data.title}
                        {!item.data.src || item.data.assetState === "missing"
                          ? t("generation.frame.unavailableTag")
                          : ""}
                      </option>
                    ))}
                    {projectFrames.length > 0 && (
                      <optgroup label={t("generation.frame.projectImages")}>
                        {projectFrames.map((item) => (
                          <option key={item.id} value={item.id} disabled={blocked || !!item.disabledReason}>
                            {item.title}{item.disabledReason ? ` · ${item.disabledReason}` : ""}
                          </option>
                        ))}
                      </optgroup>
                    )}
                    <option value="__add_reference__" disabled={blocked}>
                      {t("generation.frame.addImage")}
                    </option>
                  </select>
                </div>
              );
            })}
            <TooltipButton
              type="button"
              className="cw-frame-swap"
              aria-label={t("generation.frame.swap")}
              label={t("generation.frame.swapHint")}
              disabled={
                running ||
                !settings.firstFrameNodeId ||
                !settings.lastFrameNodeId ||
                [settings.firstFrameNodeId, settings.lastFrameNodeId].some(
                  (id) =>
                    !frameCandidates.some(
                      (node) =>
                        node.id === id &&
                        node.data.src &&
                        node.data.assetState !== "missing",
                    ),
                )
              }
              onClick={() =>
                updateSettings({
                  firstFrameNodeId: settings.lastFrameNodeId,
                  lastFrameNodeId: settings.firstFrameNodeId,
                })
              }
            >
              <CanvasIcon name="swapHorizontal" size={16} />
            </TooltipButton>
          </div>
        )}
        {pinnableFrames && (
          <div
            className="cw-keyframes"
            aria-label={t("generation.keyframes.title")}
          >
            <span className="cw-keyframes-title">
              {t("generation.keyframes.title")}
            </span>
            {frameCandidates.map((node) => {
              const pinned = settings.pinnedFrames?.find(
                (frame) => frame.nodeId === node.id,
              );
              const usable =
                node.data.src && node.data.assetState !== "missing";
              const name =
                node.data.title || t("generation.keyframes.untitled");
              return (
                <label
                  key={node.id}
                  className={`cw-keyframe${pinned ? " is-pinned" : ""}`}
                  title={name}
                >
                  <span className="cw-frame-thumbnail">
                    {usable ? (
                      <AssetMedia
                        as="img"
                        src={node.data.src!}
                        alt={name}
                        draggable={false}
                      />
                    ) : (
                      <CanvasIcon name="plus" size={20} />
                    )}
                  </span>
                  <input
                    type="number"
                    inputMode="decimal"
                    min={0}
                    max={settings.durationSeconds}
                    step={0.1}
                    value={pinned?.seconds ?? ""}
                    placeholder={t("generation.keyframes.placeholder")}
                    aria-label={t("generation.keyframes.time", { title: name })}
                    disabled={running || !usable}
                    onChange={(event) => {
                      const text = event.target.value.trim();
                      const seconds = Number(text);
                      const others = (settings.pinnedFrames ?? []).filter(
                        (frame) => frame.nodeId !== node.id,
                      );
                      const next =
                        text === "" || !Number.isFinite(seconds) || seconds < 0
                          ? others
                          : [...others, { nodeId: node.id, seconds }];
                      updateSettings({
                        pinnedFrames: next.length ? next : undefined,
                      });
                    }}
                  />
                  <span className="cw-keyframe-unit">
                    {t("generation.keyframes.unit")}
                  </span>
                </label>
              );
            })}
            {frameCandidates.some((node) =>
              settings.pinnedFrames?.some((frame) => frame.nodeId === node.id),
            ) && (
              <small className="cw-keyframes-note">
                {t("generation.keyframes.lossless")}
              </small>
            )}
          </div>
        )}
        {(referenceVisibility.showStrip ||
          visibleFixedReferences.length > 0) && (
          <div className="cw-reference-strip">
            {referenceVisibility.showStrip && (
              <TooltipButton
                type="button"
                className="cw-add-reference"
                disabled={running || optimizing}
                onClick={openReferenceUpload}
                aria-label={t("generation.reference.add")}
                label={t("generation.reference.add")}
              >
                <CanvasIcon name="plus" size={20} />
              </TooltipButton>
            )}
            {referenceVisibility.showStrip &&
              incomingNodes.map((node) => (
                <ReferenceThumbnail
                  key={node.id}
                  node={node}
                  onInsert={() => insertReference(node)}
                  onRemove={() => mentions.current?.remove(node)}
                  disabled={
                    running || optimizing || Boolean(referenceIssue(node))
                  }
                  removalDisabled={running || optimizing}
                  title={`${t("generation.reference.title", {
                    role: generationReferenceRole(node, t),
                    title: node.data.title,
                  })}${referenceIssue(node) ? ` · ${referenceIssue(node)}` : ""}`}
                />
              ))}
            {referenceControls &&
              visibleFixedReferences.map((asset) => (
                <ReferenceThumbnail
                  key={asset.referenceId}
                  media={{
                    name: asset.name,
                    kind: assetKind(asset),
                    imageSrc: assetSource(
                      referenceControls.projectId,
                      asset.id,
                    ),
                  }}
                  title={`${asset.name} ${t("assistant.reference.pinned")}`}
                  disabled={running || optimizing}
                  removalDisabled={running || optimizing}
                  onInsert={() => mentions.current?.insertPinned(asset)}
                  onRemove={() =>
                    mentions.current?.removePinned(asset.referenceId)
                  }
                />
              ))}
          </div>
        )}
        {referenceVisibility.showReadingContextNote && (
          <p
            className="cw-reference-context-note"
            data-reference-role="reading-context"
          >
            {t("generation.reference.readingContext")}
          </p>
        )}
        <GenerationReferenceEditor
          key={selectedNode.id}
          pickerRef={mentions}
          maxPromptCharacters={supportsDraft && config ? config.inputRules.maxPromptCharacters ?? undefined : undefined}
          node={selectedNode}
          incoming={incomingNodes}
          controls={referenceControls}
          issue={referenceIssue}
          validate={(sources) => {
            const frameIssue = frameImageLimitIssue(settings, sources);
            if (frameIssue) return frameIssue;
            if (!config) return null;
            return referenceBudgetIssue(sources, config, settings);
          }}
          onUpdate={onUpdate}
          running={running || optimizing}
          uploadAccept={
            mode === "audio" && audioTask === "dubbing"
              ? "video/*,.mkv"
              : undefined
          }
          promptReplacement={
            dubbing ? (
              <div className="cw-dubbing-source-panel" role="note">
                <p>
                  {t("generation.dubbing.sourceNote", {
                    language: dubbingTargetLabel,
                  })}
                </p>
              </div>
            ) : undefined
          }
          presetNote={
            activePreset && presetOnlyContent(draft)
              ? presetDescription
              : undefined
          }
          preset={
            activePreset
              ? {
                  type: "skill",
                  name: activePreset.label,
                  preset: activePreset.value,
                  ...(faceEmphasis ? { faceEmphasis: true } : {}),
                }
              : undefined
          }
          presetLabel={
            activePreset
              ? faceEmphasis
                ? t("generation.preset.labelWithEmphasis", {
                    preset: translateToolText(locale, activePreset.label),
                    emphasis: t("generation.preset.faceEmphasis"),
                  })
                : translateToolText(locale, activePreset.label)
              : undefined
          }
          presetTunable={supportsFaceEmphasis(activePreset)}
          presetTuneOpen={Boolean(presetTuneAnchor)}
          onPresetAction={(action, element) => {
            setPresetCopied(false);
            if (action === "tune") {
              setPresetPromptAnchor(null);
              setPresetTuneAnchor((anchor) =>
                anchor === element ? null : element,
              );
            } else {
              setPresetTuneAnchor(null);
              setPresetPromptAnchor(element);
            }
          }}
          onRun={() => {
            if (canRun && !running && !pendingOptimization.current) onRun();
          }}
          label={
            reading
              ? t("generation.prompt.reading")
              : music
                ? t("generation.prompt.music")
                : t("generation.prompt.image")
          }
          placeholder={
            // The preset summary stands in for the hint while the prompt is empty.
            activePreset && presetOnlyContent(draft)
              ? ""
              : implicitTextPrompt
                ? t("generation.prompt.implicitTextPlaceholder")
                : mode === "image"
                  ? t("generation.prompt.imagePlaceholder")
                  : mode === "video"
                    ? firstLast
                      ? t("generation.prompt.videoPlaceholder")
                      : t("generation.prompt.videoReferencePlaceholder")
                    : reading
                      ? t("generation.prompt.readingPlaceholder")
                      : music
                        ? t("generation.prompt.musicPlaceholder")
                        : t("generation.prompt.audioPlaceholder")
          }
        />
        {separation && (
          <p className="cw-audio-task-note" role="note">
            {t("generation.separation.hint")}
          </p>
        )}
        {tav2aHint && (
          <p className="cw-audio-task-note" role="note">
            {t("generation.text2audio.tav2aHint")}
          </p>
        )}
        {mode === "audio" &&
          seedAudio &&
          voiceApplies &&
          !seedVoice &&
          !audioReferenceAttached && (
            <p className="cw-audio-task-note cw-seed-voice-note" role="note">
              {t("generation.field.seedVoiceHint")}
            </p>
          )}
        {presetPromptAnchor && activePreset && (
          <ComposerPopover
            anchor={presetPromptAnchor}
            composer={rootRef.current}
            className="cw-preset-popover"
            label={translateToolText(locale, activePreset.label)}
            onClose={() => setPresetPromptAnchor(null)}
          >
            <div className="cw-preset-popover-head">
              <strong>
                {t("generation.preset.promptTitle", {
                  preset: translateToolText(locale, activePreset.label),
                })}
              </strong>
              <TooltipButton
                type="button"
                className="cw-preset-popover-copy"
                label={
                  presetCopied
                    ? t("generation.preset.copied")
                    : t("generation.preset.copy")
                }
                onClick={() => {
                  void navigator.clipboard
                    ?.writeText(presetPromptText)
                    .then(() => setPresetCopied(true))
                    .catch(() => setPresetCopied(false));
                }}
              >
                <CanvasIcon name={presetCopied ? "check" : "copy"} size={14} />
              </TooltipButton>
              <TooltipButton
                type="button"
                className="cw-preset-popover-close"
                label={t("generation.preset.close")}
                onClick={() => setPresetPromptAnchor(null)}
              >
                <CanvasIcon name="close" size={14} />
              </TooltipButton>
            </div>
            <div className="cw-preset-popover-body">{presetPromptText}</div>
          </ComposerPopover>
        )}
        {!running &&
          !optimizing &&
          presetTuneAnchor?.isConnected &&
          activePreset &&
          supportsFaceEmphasis(activePreset) && (
            <ComposerPopover
              anchor={presetTuneAnchor}
              composer={rootRef.current}
              className="cw-preset-popover cw-preset-tune"
              label={t("generation.preset.tune")}
              placement="above-anchor"
              onClose={() => setPresetTuneAnchor(null)}
            >
              <div className="cw-preset-tune-row">
                <span>{t("generation.preset.faceEmphasis")}</span>
                <TooltipButton
                  type="button"
                  className="cw-preset-tune-switch"
                  role="switch"
                  aria-checked={faceEmphasis}
                  label={t("generation.preset.faceEmphasis")}
                  // The switch belongs to the popover: clicking it must not
                  // take focus, which would pull the caret into the prompt.
                  onMouseDown={(event) => {
                    event.preventDefault();
                    event.stopPropagation();
                  }}
                  onClick={toggleFaceEmphasis}
                >
                  <span />
                </TooltipButton>
              </div>
            </ComposerPopover>
          )}
        {optimizing && (
          <p className="cw-composer-provider-note" role="status">
            <span className="cw-optimizing-blink">
              {t("generation.optimize.running")}
            </span>
          </p>
        )}
        {showMagiLinks && (
          <MagiReferenceLinks
            links={settings.referenceMediaUrls ?? []}
            disabled={running || optimizing}
            onChange={(referenceMediaUrls) => updateSettings({ referenceMediaUrls })}
          />
        )}
        {backend && music && (
          <textarea
            className="cw-prompt-input cw-lyrics-input"
            aria-label={t("generation.lyrics")}
            value={settings.lyrics ?? ""}
            maxLength={5000}
            disabled={running || optimizing}
            spellCheck={false}
            placeholder={
              followsReference
                ? t("generation.lyricsReferencePlaceholder")
                : t("generation.lyricsPlaceholder")
            }
            onChange={(event) => updateSettings({ lyrics: event.target.value })}
          />
        )}
      </div>

      {removeWatermark &&
        ["bigmodel-glm-image", "bigmodel-cogvideox-3"].includes(
          config?.inputRules.profile ?? "",
        ) && (
          <p className="cw-composer-provider-note" role="note">
            {t("generation.bigmodel.watermarkWaiver")}
          </p>
        )}
      {muse && adaptiveVideo && (
        <p className="cw-composer-provider-note" role="note">
          {t(videoEdit ? "generation.muse.edit" : "generation.muse.extend")}
        </p>
      )}
      {dubbingAudioConflict && (
        <p
          className="cw-composer-provider-note cw-dubbing-conflict"
          role="alert"
        >
          <span>{t("generation.dubbing.audioReferenceConflict")}</span>
          <button
            type="button"
            disabled={running || optimizing}
            onClick={() =>
              updateSettings({
                audioTask: "text2audio",
                targetLanguage: undefined,
              })
            }
          >
            {t("generation.dubbing.useText2Audio")}
          </button>
        </p>
      )}
      {currentDraft && onFinalizeDraft && (
        <KlingDraft job={currentDraft} disabled={running || optimizing}
          onFinalize={() => onFinalizeDraft(currentDraft.id)} onHistory={onDraftHistory} />
      )}
      {supportsDraft && (
        <p className="cw-composer-provider-note">
          {currentDraft && <>{t("generation.klingDraft.next")} · </>}
          {t(generatingDraft ? "generation.klingDraft.draft" : "generation.klingDraft.final")}
          {klingPreview && <> · {t("generation.klingDraft.estimate", {
            price: higgsfieldEstimate(settings.durationSeconds, generatingDraft),
          })}</>}
          {generatingDraft && <> · {t("generation.klingDraft.charge")}</>}
        </p>
      )}
      <div className="cw-composer-footer">
        <div className="cw-composer-options">
          {!serviceModels.length && onConfigureModel ? (
            <button
              type="button"
              className="cw-parameter-trigger cw-model-setup-trigger"
              disabled={running || optimizing}
              onClick={() => setup?.missing.length ? setPanel("setup") : onConfigureModel(mode)}
            >
              <CanvasIcon name="model" size={15} />
              <span>
                {t(
                  mode === "video"
                    ? "modelSetup.videoAction"
                    : mode === "audio"
                      ? "modelSetup.audioAction"
                      : "modelSetup.imageAction",
                )}
              </span>
            </button>
          ) : (
            <SearchableSelect
              compact
              openOnHover
              label={t("generation.model.select")}
              value={
                backend ? `config:${settings.modelConfigId}` : "unconfigured"
              }
              disabled={running || optimizing || serviceModels.length === 0}
              onChange={chooseModel}
              options={[
                ...(!serviceModels.length
                  ? [
                      {
                        id: "unconfigured",
                        name: t("generation.model.unconfiguredOption"),
                      },
                    ]
                  : []),
                ...(backend && !config
                  ? [
                      {
                        id: `config:${settings.modelConfigId}`,
                        name: `${
                          settings.model === LOCAL_DEMO_MODEL
                            ? t("generation.model.localDemo")
                            : settings.model
                        }${t("generation.model.unavailableTag")}`,
                      },
                    ]
                  : []),
                ...serviceModels.map((item) => ({
                  id: `config:${item.id}`,
                  name: modelLabel(item),
                  modelId: item.modelId,
                  disabled: item.protocol === "comfyui" && item.localRuntimeRunning === false,
                  description:
                    [
                      modelDescription(item),
                      item.protocol === "comfyui" && item.localRuntimeRunning === false
                        ? t("generation.model.localStopped")
                        : undefined,
                      availabilitySummary(item.availability),
                    ]
                      .filter(Boolean)
                      .join(" · ") || undefined,
                  group: item.connectionType === "harness" ? t("models.harness.tab") : providerLabel(item),
                })),
              ]}
            />
          )}
          <button
            type="button"
            className={`cw-parameter-trigger${panel === "parameters" ? " cw-is-active" : ""}`}
            aria-label={t("generation.field.signature")}
            title={
              compactAudioParameters
                ? t("generation.field.signature")
                : undefined
            }
            disabled={running || optimizing}
            aria-expanded={panel === "parameters"}
            onClick={(event) => togglePanel("parameters", event.currentTarget)}
          >
            <CanvasIcon name="sliders" size={15} />
            {!compactAudioParameters && (
              <span>
                {mode === "audio"
                  ? music
                    ? lengthFromReference
                      ? referenceSeconds
                        ? `${t("generation.field.followReference")} ${clockTime(referenceSeconds)}`
                        : t("generation.field.followReference")
                      : backend
                        ? t("generation.field.maxDurationSeconds", {
                            count: settings.durationSeconds,
                          })
                        : t("generation.duration.seconds", {
                            count: settings.durationSeconds,
                          })
                    : reading
                      ? t("generation.audioMode.tts")
                      : t("generation.audioMode.unified")
                  : `${displayedRatio === "auto" ? t("common.auto") : displayedRatio} · ${settings.resolution === "auto" ? t("common.auto") : settings.resolution}${mode === "image" ? ` · ${t("generation.field.imageCount", { count: settings.count ?? 1 })}` : ""}`}
              </span>
            )}
          </button>
          <div className="cw-generation-mode-controls">
            {mode === "image" && (
              <span
                className="cw-preset-select"
                onPointerEnter={(event) => {
                  if (event.pointerType === "touch" || event.buttons) return;
                  if (presetHintEnabled) setPresetHint(event.currentTarget);
                }}
                onPointerLeave={() => setPresetHint(null)}
                onPointerDown={() => setPresetHint(null)}
              >
                <select
                  aria-label={t("generation.imagePreset")}
                  aria-describedby={
                    presetHint && presetHintEnabled ? presetHintId : undefined
                  }
                  value={presetValue}
                  disabled={running || optimizing}
                  onFocus={(event) => {
                    if (
                      presetHintEnabled &&
                      event.currentTarget.matches(":focus-visible")
                    )
                      setPresetHint(event.currentTarget);
                  }}
                  onBlur={() => setPresetHint(null)}
                  onKeyDown={() => setPresetHint(null)}
                  onChange={(event) => applyPreset(event.target.value)}
                >
                  <option value="none">{t("generation.preset.none")}</option>
                  {imagePresets.map((preset) => (
                    <option key={preset.value} value={preset.value}>
                      {translateToolText(locale, preset.label)}
                    </option>
                  ))}
                  {presetValue !== "none" && !activePreset && (
                    <option value={presetValue}>
                      {presetValue === "product-views"
                        ? t("generation.preset.productViews")
                        : presetValue}
                    </option>
                  )}
                </select>
              </span>
            )}
            {mode === "video" && config?.protocol !== "opendev_magi" && (
              <select
                aria-label={t("generation.videoMode")}
                value={settings.videoMode ?? "reference"}
                disabled={running || optimizing}
                onChange={(event) =>
                  updateSettings({
                    videoMode: event.target
                      .value as ComposerSettings["videoMode"],
                  })
                }
              >
                {videoModes.map(([value, label]) => (
                  <option
                    key={value}
                    value={value}
                    disabled={modeUnsupported(value)}
                    title={
                      value === "first-last" &&
                      frameImageLimitIssue(
                        { ...settings, videoMode: "first-last" },
                        incomingNodes,
                      )
                        ? frameImageLimitMessage()
                        : undefined
                    }
                  >
                    {value === "first-last" &&
                    frameImageLimitIssue(
                      { ...settings, videoMode: "first-last" },
                      incomingNodes,
                    )
                      ? t("generation.frame.limitTwo", { label })
                      : label}
                  </option>
                ))}
              </select>
            )}
            {followsReference && (
              <select
                aria-label={t("generation.referenceMode")}
                value={settings.scoreMode ?? "melody"}
                disabled={running || optimizing}
                onChange={(event) =>
                  updateSettings({
                    scoreMode: event.target
                      .value as ComposerSettings["scoreMode"],
                  })
                }
              >
                <option value="melody">
                  {t("generation.referenceMode.melody")}
                </option>
                <option value="full">
                  {t("generation.referenceMode.full")}
                </option>
              </select>
            )}
            {mode === "audio" && !backend && (
              <>
                <select
                  aria-label={t("generation.audioType")}
                  value={settings.audioCreationType ?? "audio"}
                  disabled={running || optimizing}
                  onChange={(event) =>
                    updateSettings({
                      audioCreationType: event.target
                        .value as ComposerSettings["audioCreationType"],
                    })
                  }
                >
                  <option value="audio">
                    {t("generation.audioType.audio")}
                  </option>
                  <option value="music">
                    {t("generation.audioType.music")}
                  </option>
                </select>
                {!music && (
                  <select
                    aria-label={t("generation.audioMode")}
                    value={settings.audioMode ?? "unified"}
                    disabled={running || optimizing}
                    onChange={(event) =>
                      updateSettings({
                        audioMode: event.target
                          .value as ComposerSettings["audioMode"],
                      })
                    }
                  >
                    <option value="unified">
                      {t("generation.audioMode.unified")}
                    </option>
                    {!config?.inputRules.audioTasks?.length && (
                      <option value="tts">
                        {t("generation.audioMode.tts")}
                      </option>
                    )}
                  </select>
                )}
              </>
            )}
            {mode === "audio" && audioTasks.length > 1 && (
              <AudioTaskPicker
                composer={rootRef.current}
                tasks={audioTasks}
                value={audioTask}
                disabled={running || optimizing}
                open={panel === "task"}
                onOpenChange={(open) => setFloatingPanel("task", open)}
                onChange={setAudioTask}
              />
            )}
            {dubbing && (
              <DubbingControls
                composer={rootRef.current}
                settings={settings}
                disabled={running || optimizing}
                open={panel === "dubbing"}
                onOpenChange={(open) => setFloatingPanel("dubbing", open)}
                updateSettings={updateSettings}
              />
            )}
            {mode === "audio" &&
              backend &&
              !music &&
              seedAudio &&
              !separation && (
                <SeedVideoLink
                  composer={rootRef.current}
                  value={settings.videoUrl}
                  connectedVideo={referencedVideo}
                  required={dubbing}
                  disabled={running || optimizing}
                  open={panel === "videoLink"}
                  onOpenChange={(open) => setFloatingPanel("videoLink", open)}
                  onChange={(videoUrl) => updateSettings({ videoUrl })}
                />
              )}
            {mode === "audio" &&
              backend &&
              !music &&
              seedAudio &&
              voiceApplies && (
                <>
                  <div
                    className="cw-voice-choice"
                    title={t("generation.field.seedVoiceHint")}
                  >
                    <CanvasIcon name="audio" size={14} />
                    <span>{t("generation.field.seedVoice")}</span>
                    <SeedVoicePicker
                      composer={rootRef.current}
                      label={t("generation.field.seedVoice")}
                      options={seedVoiceOptions}
                      disabled={running || optimizing}
                      open={panel === "voiceMenu"}
                      onOpenChange={(open) =>
                        setFloatingPanel("voiceMenu", open)
                      }
                      onSelect={chooseSeedVoice}
                      onOpenLibrary={(anchor) => togglePanel("voices", anchor)}
                    />
                  </div>
                </>
              )}
            {mode === "audio" &&
              backend &&
              !music &&
              !voiceLibrary &&
              !seedAudio &&
              !audioTasks.length && (
                <input
                  aria-label={t(
                    voiceRequired
                      ? "generation.field.requiredVoiceId"
                      : "generation.field.voice",
                  )}
                  aria-required={voiceRequired || undefined}
                  required={voiceRequired}
                  value={settings.voiceName ?? ""}
                  placeholder={t(
                    voiceRequired
                      ? "generation.field.voiceIdPlaceholder"
                      : "generation.field.defaultVoice",
                  )}
                  disabled={running || optimizing}
                  spellCheck={false}
                  onChange={(event) =>
                    updateSettings({
                      voiceName:
                        event.target.value
                          .trim()
                          .replace(/^(?:speaker|file):\/\//, "") || undefined,
                    })
                  }
                />
              )}
            {reading && (!backend || voiceLibrary) && (
              <button
                type="button"
                className="cw-voice-pick-trigger cw-voice-trigger nodrag"
                aria-label={t("generation.field.voiceLibrary")}
                disabled={running || optimizing}
                aria-expanded={panel === "voices"}
                onClick={(event) => togglePanel("voices", event.currentTarget)}
              >
                <CanvasIcon name="audio" size={15} />
                <span>
                  {settings.voiceSelection?.name ||
                    (!voiceLibrary && settings.voiceName) ||
                    t("generation.field.voiceLibrary")}
                </span>
                <CanvasIcon name="chevronDown" size={12} />
              </button>
            )}
          </div>
          {referenceVisibility.showEmptyAdd && (
            <TooltipButton
              type="button"
              className="cw-reference-trigger"
              aria-label={
                musicReferences
                  ? t("generation.reference.addMusic")
                  : t("generation.reference.add")
              }
              label={
                musicReferences
                  ? t("generation.reference.addMusic")
                  : t("generation.reference.add")
              }
              disabled={running || optimizing}
              onClick={openReferenceUpload}
            >
              <CanvasIcon name="plus" size={16} />
            </TooltipButton>
          )}
          {mode === "video" && (
            <button
              type="button"
              className={`cw-duration-trigger${panel === "duration" ? " cw-is-active" : ""}`}
              aria-label={t("generation.duration")}
              aria-haspopup="dialog"
              aria-expanded={panel === "duration"}
              disabled={running || optimizing || !hasDurationPicker}
              title={
                followsControl
                  ? t("generation.duration.followsControl")
                  : hasDurationPicker
                    ? t("generation.duration.choose")
                    : t("generation.duration.unavailable")
              }
              onClick={(event) => togglePanel("duration", event.currentTarget)}
            >
              <span>
                {followsControl
                  ? t("generation.duration.followsControl")
                  : autoVideoDuration
                    ? t("generation.duration.autoVideo")
                    : durationValues.length
                      ? t("generation.duration.seconds", { count: settings.durationSeconds })
                      : t("generation.duration.default")}
              </span>
              <CanvasIcon name="chevronDown" size={12} />
            </button>
          )}
          {referenceVisibility.showMention && (
            <TooltipButton
              type="button"
              className="cw-reference-trigger"
              aria-label={t("generation.reference.connected")}
              label={t("generation.reference.connected")}
              disabled={running || optimizing}
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => {
                setPanel(null);
                mentions.current?.openPicker();
              }}
            >
              <span className="cw-reference-trigger-at">@</span>
            </TooltipButton>
          )}
          {canOptimizeKind && (
            <TooltipButton
              type="button"
              className="cw-reference-trigger cw-prompt-optimization"
              aria-label={t(
                alreadyOptimized
                  ? "generation.optimize.alreadyDone"
                  : "generation.optimize.action",
              )}
              label={t(
                alreadyOptimized
                  ? "generation.optimize.alreadyDone"
                  : "generation.optimize.action",
              )}
              aria-disabled={!canOptimize}
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => void optimize()}
            >
              <CanvasIcon name="promptWand" size={17} />
            </TooltipButton>
          )}
        </div>
        <TooltipButton
          type="button"
          className={`cw-run-button${running ? " cw-run-button-cancel" : ""}`}
          aria-label={
            running
              ? t("generation.action.cancel")
              : t(generatingDraft ? "generation.klingDraft.generate" : "generation.action.submit")
          }
          label={
            running
              ? t("generation.action.cancel")
              : canRun
                ? backend
                  ? t(generatingDraft ? "generation.klingDraft.generate" : "generation.action.submitLocal")
                  : t("generation.action.submitNoModel")
                : (blocker ?? t("generation.action.completeParams"))
          }
          shortcut={
            !running && canRun
              ? navigator.platform.includes("Mac")
                ? "⌘ Enter"
                : "Ctrl Enter"
              : undefined
          }
          disabled={optimizing || (!running && !canRun)}
          onClick={
            running
              ? onCancel
              : () => {
                  if (!pendingOptimization.current) onRun();
                }
          }
        >
          <CanvasIcon name={running ? "stop" : "arrowUp"} size={20} />
        </TooltipButton>
      </div>
      {panel === "duration" && mode === "video" && (
        <ComposerPopover
          {...popoverProps}
          className="cw-duration-popover"
          label={t("generation.duration.settings")}
          placement="above-anchor"
        >
          {supportsControl && (
            <label className="cw-audio-toggle cw-duration-follow-control">
              <span>{t("generation.duration.followsControl")}</span>
              <input
                type="checkbox"
                checked={followsControl}
                disabled={running || optimizing}
                onChange={(event) =>
                  updateSettings({
                    videoMode: event.target.checked ? "control" : "reference",
                  })
                }
              />
            </label>
          )}
          {(happywan || seedance26) && (
            <label className="cw-audio-toggle">
              <span>{t("generation.duration.autoVideo")}</span>
              <input type="checkbox" checked={Boolean(autoVideoDuration)} disabled={videoEdit || running || optimizing}
                onChange={(event) => updateSettings({ videoAutoDuration: event.target.checked })} />
            </label>
          )}
          {durationValues.length > 0 && (
            <DurationControl
              fractional={!!config?.inputRules.fractionalDuration}
              outputFrames={
                config?.inputRules.profile === "vllm-omni-h3"
                  ? h3FrameCount(settings.durationSeconds)
                  : undefined
              }
              values={durationValues}
              value={settings.durationSeconds}
              disabled={running || optimizing}
              scale={{ min: 0, max: happywan ? 45 : 30, step: 5 }}
              onChange={(durationSeconds) =>
                updateSettings({ durationSeconds })
              }
            />
          )}
        </ComposerPopover>
      )}
      {panel === "parameters" && (
        <ComposerPopover
          {...popoverProps}
          previewSpace={mode === "video" ? previewSpace : undefined}
          className={`cw-parameters-popover${mode === "video" ? " cw-video-parameters" : ""}`}
          label={t("generation.params.settings")}
        >
          <div className="cw-popover-heading">
            <strong>{t("generation.field.signature")}</strong>
            <TooltipButton
              type="button"
              className="cw-icon-button"
              label={t("generation.params.close")}
              onClick={() => setPanel(null)}
            >
              <CanvasIcon name="close" size={15} />
            </TooltipButton>
          </div>
          {mode !== "audio" && (
            <div className="cw-parameter-section">
              <span className="cw-field-label">
                {t("generation.field.ratio")}
              </span>
              {frameRatio && <small>{t(klingPreview || officialPreview ? "generation.klingPreview.frameRatio" : "generation.runninghub.frameRatio")}</small>}
              <div className="cw-ratio-options">
                {(backend ? ["auto", ...ratios, ...(fourK ? ["17:9"] : [])] : ratios).map((ratio) => {
                  const [w, h] = ratio.split(":").map(Number);
                  return (
                    <button
                      type="button"
                      key={ratio}
                      disabled={
                        (backend && !availableRatios?.includes(ratio)) ||
                        ((happywan && adaptiveVideo || frameRatio) && ratio !== "auto") ||
                        (settings.imagePreset === "product-views" &&
                          ratio !== "16:9")
                      }
                      className={
                        displayedRatio === ratio ? "cw-is-active" : ""
                      }
                      onClick={() => updateSettings({ aspectRatio: ratio })}
                      aria-pressed={displayedRatio === ratio}
                    >
                      <span
                        className="cw-ratio-box"
                        style={{
                          width: `${ratio === "auto" ? 21 : Math.min(23, (21 * w!) / h!)}px`,
                          height: `${ratio === "auto" ? 21 : Math.min(23, (21 * h!) / w!)}px`,
                        }}
                      />
                      <span>{ratio === "auto" ? t("common.auto") : ratio}</span>
                    </button>
                  );
                })}
              </div>
            </div>
          )}
          {mode !== "audio" && (
            <div className="cw-parameter-section">
              <span className="cw-field-label">
                {t("generation.field.resolution")}
              </span>
              <div className="cw-segment-options">
                {resolutions.map((resolution) => (
                  <button
                    type="button"
                    key={resolution}
                    aria-label={t("generation.field.resolutionAria", {
                      value:
                        resolution === "auto" ? t("common.auto") : resolution,
                    })}
                    disabled={
                      settings.imagePreset === "product-views" &&
                      resolution !== "2K"
                    }
                    className={
                      settings.resolution === resolution ? "cw-is-active" : ""
                    }
                    onClick={() => updateSettings({ resolution })}
                    aria-pressed={settings.resolution === resolution}
                  >
                    {resolution === "auto" ? t("common.auto")
                      : supportsDraft && resolution === "480P" ? t("generation.klingDraft.draft")
                      : supportsDraft && resolution === "1080P" ? t("generation.klingDraft.final")
                      : resolution}
                  </button>
                ))}
                {!resolutions.length && (
                  <span className="cw-parameter-unknown">
                    {t("generation.field.waitCapabilities")}
                  </span>
                )}
              </div>
            </div>
          )}
          {seedance26 && (
            <SeedanceControls value={settings.seedance} reference={!firstLast}
              onChange={(seedance) => updateSettings({ seedance })} />
          )}
          {(happywan || seedance26) && (
            <div className="cw-parameter-section">
              <label className="cw-field-label">
                {t("generation.videoOutputFormat")}
                <select disabled={fourK} value={settings.videoOutputFormat ?? "mp4"}
                  onChange={(event) => updateSettings({ videoOutputFormat: event.target.value === "mov" ? "mov" : "mp4" })}>
                  <option value="mp4">MP4</option>
                  {!fourK && <option value="mov">MOV</option>}
                </select>
              </label>
              {fourK && (
                <label className="cw-audio-toggle">
                  <span>{t("generation.happywanHdr")}</span>
                  <input type="checkbox" checked={settings.dynamicRange === "hdr"}
                    onChange={(event) => updateSettings({ dynamicRange: event.target.checked ? "hdr" : "sdr" })} />
                </label>
              )}
              <label className="cw-audio-toggle">
                <span>{t("generation.returnLastFrame")}</span>
                <input type="checkbox" checked={settings.returnLastFrame ?? false}
                  onChange={(event) => updateSettings({ returnLastFrame: event.target.checked })} />
              </label>
              {settings.videoMode === "extend" && (
                <p className="cw-model-note">{t("generation.extendOutput")}</p>
              )}
            </div>
          )}
          {Boolean(imageQualities?.length) && (
            <div className="cw-parameter-section">
              <span className="cw-field-label">
                {t("generation.field.quality")}
              </span>
              <div className="cw-segment-options">
                {imageQualities?.map((quality) => (
                  <button
                    type="button"
                    key={quality}
                    aria-label={t("generation.field.qualityAria", {
                      value: t(`generation.quality.${quality}`),
                    })}
                    className={
                      (settings.imageQuality ?? "auto") === quality
                        ? "cw-is-active"
                        : ""
                    }
                    onClick={() => updateSettings({ imageQuality: quality })}
                    aria-pressed={(settings.imageQuality ?? "auto") === quality}
                  >
                    {t(`generation.quality.${quality}`)}
                  </button>
                ))}
              </div>
            </div>
          )}
          {music && (
            <div className="cw-parameter-section">
              {followsReference && (
                <label className="cw-audio-toggle">
                  <span>
                    <CanvasIcon name="audio" size={16} />
                    {t("generation.field.followReference")}
                    {referenceSeconds
                      ? ` (${clockTime(referenceSeconds)})`
                      : ""}
                  </span>
                  <input
                    type="checkbox"
                    checked={lengthFromReference}
                    disabled={running || optimizing}
                    onChange={(event) =>
                      updateSettings({
                        durationFromReference: event.target.checked,
                      })
                    }
                  />
                </label>
              )}
              <span className="cw-field-label">
                {backend
                  ? t("generation.field.maxDuration")
                  : t("generation.field.duration")}
              </span>
              {duration ? (
                <DurationControl
                  values={durationValues}
                  value={settings.durationSeconds}
                  disabled={running || lengthFromReference}
                  scale={
                    backend
                      ? { min: 0, max: MUSIC_SECONDS.max, step: 60 }
                      : undefined
                  }
                  onChange={(durationSeconds) =>
                    updateSettings({ durationSeconds })
                  }
                />
              ) : (
                <span className="cw-parameter-unknown">
                  {t("generation.field.durationUnverified")}
                </span>
              )}
            </div>
          )}
          <div className="cw-parameter-section">
            <span className="cw-field-label">
              {t("generation.field.count")}
            </span>
            <div className="cw-count-options">
              {Array.from({ length: 8 }, (_, index) => index + 1).map(
                (count) => (
                  <button
                    type="button"
                    key={count}
                    disabled={
                      settings.imagePreset === "product-views" && count !== 1
                    }
                    className={settings.count === count ? "cw-is-active" : ""}
                    onClick={() => updateSettings({ count })}
                    aria-pressed={settings.count === count}
                  >
                    {count}
                  </button>
                ),
              )}
            </div>
          </div>
          {outputVideoAvailable && (
            <div className="cw-parameter-section">
              <label className="cw-audio-toggle">
                <span>
                  <CanvasIcon name="video" size={16} />
                  {t("generation.outputVideo")}
                </span>
                <input
                  type="checkbox"
                  checked={Boolean(settings.outputVideo)}
                  disabled={running || optimizing}
                  onChange={(event) =>
                    updateSettings({
                      outputVideo: event.target.checked || undefined,
                    })
                  }
                />
              </label>
              <p className="cw-parameter-note">
                {t(
                  config?.storageReady === false
                    ? "generation.outputVideo.storageRequired"
                    : "generation.outputVideo.hint",
                )}
              </p>
            </div>
          )}
          {mode === "video" &&
            (!backend ||
              config?.protocol === "volcengine" ||
              (config?.protocol === "higgsfield_open" && config.inputRules.generateAudioOptions?.includes(false)) ||
              config?.protocol === "openrouter" ||
              (config?.protocol === "opendev_magi" || config?.protocol === "sandai_magi")) && (
              <label className="cw-audio-toggle">
                <span>
                  <CanvasIcon name="volume" size={16} />
                  {backend
                    ? t("generation.field.audio")
                    : t("generation.field.audioPending")}
                </span>
                <input
                  type="checkbox"
                  checked={settings.audioEnabled}
                  onChange={(event) =>
                    updateSettings({ audioEnabled: event.target.checked })
                  }
                />
              </label>
            )}
        </ComposerPopover>
      )}

      {panel === "voices" && (
        <ComposerPopover
          {...popoverProps}
          className="cw-voices-popover"
          label={t("generation.field.voiceLibrary")}
        >
          {config && voiceLibrary ? (
            <VoiceLibrary
              key={`${config.id}:${voiceLibrary.connectionId}`}
              modelConfigId={config.id}
              capabilities={voiceLibrary}
              selected={settings.voiceSelection}
              onSelect={(voice) => {
                updateSettings({
                  voiceName: voice.voiceId,
                  voiceSelection: voice,
                });
                setPanel(null);
              }}
            />
          ) : (
            <>
              <div className="cw-popover-heading">
                <strong>{t("generation.field.voiceLibrary")}</strong>
                <TooltipButton
                  type="button"
                  className="cw-icon-button"
                  label={t("generation.voice.close")}
                  onClick={() => setPanel(null)}
                >
                  <CanvasIcon name="close" size={15} />
                </TooltipButton>
              </div>
              <button
                type="button"
                className={`cw-observed-voice${settings.voiceName === DEMO_VOICE ? " cw-is-active" : ""}`}
                aria-pressed={settings.voiceName === DEMO_VOICE}
                onClick={() => {
                  updateSettings({ voiceName: DEMO_VOICE });
                  setPanel(null);
                }}
              >
                <CanvasIcon name="audio" size={22} />
                <span>
                  <strong>{t("generation.voice.demo")}</strong>
                </span>
              </button>
            </>
          )}
        </ComposerPopover>
      )}
      {presetHint &&
        presetHintEnabled &&
        createPortal(
          <div
            id={presetHintId}
            ref={presetHintElement}
            className="cw-tooltip"
            role="tooltip"
          >
            <span>{t("generation.preset.hint")}</span>
          </div>,
          document.body,
        )}
    </GenerationComposerShell>
  );
}

export default NodeComposer;
