import { useEffect, useMemo, useRef, useState, type PointerEvent } from "react";
import type {
  CharacterWorkshopDocument,
  TimelineDocument,
  CharacterWorkshopData,
  WorkshopCharacter,
  WorkshopRun,
  WorkshopSegment,
  AssetRef,
} from "../../contracts/generated";
import { creationClient, objectVersion } from "../../backend/creationClient";
import { CreationProjection } from "../../backend/creationProjection";
import { timelinePublication } from "../../backend/timelinePublication";
import { request, storageRequest, json, errorMessage, ApiError, headers, responseError } from "../../backend/api";
import type { AssistantModelSelection } from "../../backend/chat";
import type { ModelConfig } from "../../backend/rules";
import { useI18n, useT } from "../../i18n/I18nProvider";
import type { MessageKey } from "../../i18n/types";
import { RULE_FACTS } from "../../contracts/ruleFacts.generated";
import { resolveGenerationModel, type PreferredModels } from "../providers/modelResolution";
import { CanvasIcon } from "./CanvasIcon";
import { TooltipButton, TooltipProvider, TooltipRegion } from "./TooltipButton";
import { EditorModal } from "../media-tools/EditorModal";
import { useWorkshopAutosave } from "./useWorkshopAutosave";
import { WorkshopTextDialog } from "./WorkshopTextDialog";
import {
  workshopResultAt,
  workshopResultClips,
  isWorkshopVideoCandidate,
  isWorkshopVideoPreview,
  workshopCurrentCandidate,
  workshopCandidates,
  workshopGenerationDiscards,
  matchingPrompt,
  workshopTimelineDocumentId,
  sameWorkshopBindings,
  workshopRunIndex,
  workshopLastFrame,
} from "./workshopResults";
import {
  CharacterWorkshopTimeline,
  type WorkshopTrackAction,
  type WorkshopTimelineClock,
} from "./CharacterWorkshopTimeline";
import { WorkshopSelectionBox, type WorkshopBox } from "./WorkshopSelectionBox";
import { WorkshopThumbStrip } from "./WorkshopThumbStrip";
import { WorkshopThumbPreview } from "./WorkshopThumbPreview";
import { WorkshopKeyframePreview } from "./WorkshopKeyframePreview";
import { WorkshopKeyframeReuseDialog, type WorkshopKeyframeReuseOption } from "./WorkshopKeyframeReuseDialog";
import { WorkshopImagePicker } from "./WorkshopImagePicker";
import type { CanvasSource } from "../../backend/canvasSources";
import { WorkshopCandidateMenu } from "./WorkshopCandidateMenu";
import { WorkshopVideoControls } from "./WorkshopVideoControls";
import { workshopAnalysisText } from "./workshopAnalysis";
import { AssetLibraryDialog } from "../library/AssetLibraryDialog";
import { itemBlob, type LibraryItem } from "../library/libraryClient";
import { mediaBlobDataUrl } from "../media-tools/localMediaRuntime";
import { timelineDuration as totalTimelineDuration } from "../timeline/timeline";
import "../library/library.css";
import "./character-workshop.css";

type Box = WorkshopBox;
type PendingImage = { id: string; assetId?: string; url?: string };
type SegmentEdit = Partial<Pick<WorkshopSegment, "promptLocked" | "bindings" | "adoptedRunId">>;
type PendingSelection = {
  id: string;
  box: Box;
  time: number;
  segmentId: string;
  sourceId: string;
  label: string;
  name?: string;
};
const SELECTION_COLORS = [
  "var(--cw-timeline-playhead)",
  "#58d9ed",
  "#ffca63",
  "#ff8fb1",
  "#95da75",
  "#81aaff",
  "#ff986d",
  "#5bdbb2",
];
const selectionColor = (index: number) =>
  SELECTION_COLORS[index] ?? `hsl(${(index * 137.5) % 360} 85% 72%)`;
const bindingColorIndex = (label: string) => label.charCodeAt(0) - 65;
const active = (r: WorkshopRun) =>
  ["queued", "analyzing", "generating", "restoring"].includes(r.status);
const keyframePromptFailed = (run?: WorkshopRun) =>
  run?.error === "workshop_keyframe_prompt_write" ||
  (run?.error === "workshop_prompt_harness" && run.kind === "video" &&
    run.useKeyframePreviews && !!run.prompt && !run.jobId);
const keyframePaused = (run?: WorkshopRun) =>
  run?.error === "workshop_keyframe_failed" || keyframePromptFailed(run);
const bindingWarning = (run?: WorkshopRun) =>
  run?.error === "workshop_binding_conflict" &&
  (run.status === "binding_warning" || run.status === "failed");
const batchEligible = (s: WorkshopSegment) =>
  s.intent === "replace" && s.bindings.length > 0 && !s.adoptedRunId;
const keyframeEpsilon = 1e-7;
const keyframePreference = "opendirector.workshop.useKeyframePreviews";
const arkImageCopyrightCode = "InputImageSensitiveContentDetected.PolicyViolation";
const arkAssetIdPattern = "(asset://)?asset-[a-zA-Z0-9\\-]+";
const arkAssetId = (value: FormDataEntryValue | null) =>
  String(value ?? "").trim().replace(/^asset:\/\//, "");

function downloadWorkshopBlob(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function readPreference(key: string) {
  try { return localStorage.getItem(key); }
  catch { return null; }
}

function savePreference(key: string, value: string) {
  try { localStorage.setItem(key, value); }
  catch { return; }
}

const readCandidatePreviews = (key: string): Record<string, string> => {
  try {
    const stored: unknown = JSON.parse(readPreference(key) ?? "{}");
    if (stored && typeof stored === "object" && !Array.isArray(stored))
      return Object.fromEntries(Object.entries(stored).filter(([, id]) => typeof id === "string"));
  } catch { return {}; }
  return {};
};
function displayableKeyframe(run: WorkshopRun, data: CharacterWorkshopData, segment: CharacterWorkshopData["segments"][number]) {
  if (!run.result || run.previewTime == null || run.status !== "succeeded" ||
      run.source.assetId !== data.source?.assetId ||
      run.source.fingerprint !== data.source?.fingerprint ||
      run.source.revision !== data.source?.revision ||
      run.segment.start !== segment.start || run.segment.end !== segment.end ||
      (run.replacementScope ?? "whole") !== (data.replacementScope ?? "whole")) return false;
  const bindings = run.previewAnchorId ? segment.bindings
    .map((binding) => ({
      ...binding,
      anchors: binding.anchors.filter((anchor) => Math.abs(anchor.decodedTime - run.previewTime!) < keyframeEpsilon),
    }))
    .filter((binding) => binding.anchors.length) : segment.bindings;
  const ids = new Set(bindings.map((binding) => binding.characterId));
  return sameWorkshopBindings(run.segment, { ...segment, bindings }) &&
    JSON.stringify(run.characters.filter((character) => ids.has(character.id))) ===
    JSON.stringify(data.characters.filter((character) => ids.has(character.id)));
}
const clock = (n: number) =>
  `${Math.floor(n / 60)
    .toString()
    .padStart(2, "0")}:${(n % 60).toFixed(2).padStart(5, "0")}`;

export function CharacterWorkshopEditor({
  projectId,
  nodeId,
  canvasSources,
  models,
  modelsLoading,
  preferredModels,
  getAssistantModel,
  onClose,
}: {
  projectId: string;
  nodeId: string;
  canvasSources: readonly CanvasSource[];
  models: ModelConfig[];
  modelsLoading: boolean;
  preferredModels: PreferredModels & { agent?: string | null };
  getAssistantModel: () => AssistantModelSelection | null;
  onClose: () => void;
}) {
  const { locale } = useI18n();
  const t = useT(),
    client = creationClient(projectId);
  const [doc, setDoc] = useState(() => client.workshopDocument(nodeId));
  const [useKeyframePreviews, setUseKeyframePreviews] = useState(() => readPreference(keyframePreference) === "true");
  const [confirmation, setConfirmation] = useState<{
    kind: "generation" | "adoption" | "detect" | "retry";
    storageKey?: string;
    message: string;
    resolve: (accepted: boolean) => void;
  }>();
  const [keyframePicker, setKeyframePicker] = useState<{
    options: WorkshopKeyframeReuseOption[];
    resolve: (selected?: string[]) => void;
  }>();
  const [skipReminder, setSkipReminder] = useState(false);
  const confirmWorkshop = (kind: "generation" | "adoption" | "detect" | "retry", message: string) => {
    const storageKey = kind === "retry" ? undefined :
      `opendirector.workshop.confirm.${kind}${kind === "detect" ? `.${projectId}` : ""}`;
    if (storageKey && readPreference(storageKey) === "skip")
      return Promise.resolve(true);
    setSkipReminder(false);
    return new Promise<boolean>((resolve) => setConfirmation({ kind, message, resolve, storageKey }));
  };
  const finishConfirmation = (accepted: boolean) => {
    if (!confirmation) return;
    if (accepted && skipReminder && confirmation.storageKey) {
      savePreference(confirmation.storageKey, "skip");
    }
    setConfirmation(undefined);
    confirmation.resolve(accepted);
  };
  const [promptAttempts, setPromptAttempts] = useState<
    Record<string, { id: string; language: "zh" | "en" }>
  >({});
  const latest = useRef(doc);
  if (doc && (!latest.current || doc.revision >= latest.current.revision))
    latest.current = doc;
  const [urls, setUrls] = useState<Record<string, string>>({});
  const [thumbs, setThumbs] = useState<Record<string, string>>({});
  const thumbCache = useRef<Record<string, string>>({});
  const urlCache = useRef<Record<string, string>>({});
  const ownedUrls = useRef<Set<string>>(new Set());
  const [segmentId, setSegmentId] = useState(""),
    [characterId, setCharacterId] = useState("");
  const [bindingId, setBindingId] = useState("");
  const previewKey = `opendirector.workshop.candidatePreviews.${projectId}.${nodeId}`;
  const [previewIds, setPreviewIds] = useState(() => readCandidatePreviews(previewKey));
  const rememberPreviews = (choices: Record<string, string>) => {
    setPreviewIds((previous) => {
      if (Object.entries(choices).every(([id, choice]) => (previous[id] ?? "") === choice)) return previous;
      const updated = { ...previous };
      for (const [id, choice] of Object.entries(choices)) {
        if (choice) updated[id] = choice;
        else delete updated[id];
      }
      return updated;
    });
  };
  useEffect(() => {
    savePreference(previewKey, JSON.stringify(previewIds));
  }, [previewKey, previewIds]);
  const [activeAnchorId, setActiveAnchorId] = useState<string>();
  const [raisedBoxId, setRaisedBoxId] = useState<string>();
  const [generationMode, setGenerationMode] = useState<"current" | "batch">();
  const [pendingGenerationSegments, setPendingGenerationSegments] = useState<readonly string[]>([]);
  const [pendingResumeRunId, setPendingResumeRunId] = useState<string>();
  const [pendingFrameRegeneration, setPendingFrameRegeneration] = useState<{ segmentId: string; time: number }>();
  const [deletingKeyframes, setDeletingKeyframes] = useState<readonly string[]>([]);
  const [deletingCandidateId, setDeletingCandidateId] = useState<string>();
  const [pendingSegment, setPendingSegment] = useState<{ id: string; patch: SegmentEdit }>();
  const [cancelling, setCancelling] = useState(false);
  const batchStop = useRef(false),
    admittedRuns = useRef<string[]>([]),
    admissionDone = useRef(true);
  const [time, setTime] = useState(0),
    [busy, setBusy] = useState(false),
    [rendering, setRendering] = useState(false),
    [error, setError] = useState("");
  const [loadedSource, setLoadedSource] = useState<{ assetId: string; duration: number }>();
  const [detecting, setDetecting] = useState(false);
  const timelineClock = useRef<WorkshopTimelineClock>(null);
  const visualTime = useRef(0);
  const playbackView = useRef<string | undefined>(undefined);
  const executing = useRef(false);
  const [assigningBoxIds, setAssigningBoxIds] = useState<readonly string[]>([]);
  const [selecting, setSelecting] = useState(false),
    [box, setBox] = useState<Box>();
  const [pendingSelections, setPendingSelections] = useState<PendingSelection[]>(
    [],
  );
  const [dragCard, setDragCard] = useState("");
  const [pendingImages, setPendingImages] = useState<
    Record<string, PendingImage[]>
  >({});
  const addPendingImages = (characterId: string, count: number): string[] => {
    const ids: string[] = Array.from({ length: count }, () =>
      crypto.randomUUID(),
    );
    setPendingImages((current) => ({
      ...current,
      [characterId]: [
        ...(current[characterId] ?? []),
        ...ids.map((id) => ({ id })),
      ],
    }));
    return ids;
  };
  const previewPendingImage = (
    characterId: string,
    id: string,
    assetId: string | undefined,
    url: string,
  ) =>
    setPendingImages((current) => ({
      ...current,
      [characterId]: (current[characterId] ?? []).map((entry) =>
        entry.id === id ? { ...entry, assetId, url } : entry,
      ),
    }));
  const dropPendingImages = (
    characterId: string,
    keep: (entry: PendingImage) => boolean,
  ) =>
    setPendingImages((current) => {
      const rest = (current[characterId] ?? []).filter(keep);
      const next = { ...current };
      if (rest.length) next[characterId] = rest;
      else delete next[characterId];
      return next;
    });
  const [thumbPreview, setThumbPreview] = useState<{
    src: string;
    alt: string;
    anchor: DOMRect;
  }>();
  const thumbPreviewTimer = useRef<number | undefined>(undefined);
  const [libraryTarget, setLibraryTarget] = useState<string>();
  useEffect(() => {
    if (libraryTarget)
      document
        .querySelector<HTMLInputElement>(".cw-lib-overlay input")
        ?.focus();
  }, [libraryTarget]);
  const [threshold, setThreshold] = useState(3);
  const [expanded, setExpanded] = useState<"rules" | "analysis" | "prompt">();
  const [trackToolsHost, setTrackToolsHost] = useState<HTMLDivElement | null>(
    null,
  );
  const actionQueue = useRef<Promise<unknown>>(Promise.resolve());
  const trackHistory = useRef<{ past: string[]; future: string[] }>({
    past: [],
    future: [],
  });
  const flushRef = useRef<() => Promise<void>>(async () => {});
  const playbackSegmentId = useRef<string | undefined>(undefined);
  const requestedSeek = useRef<number | null>(null);
  const videoFile = useRef<HTMLInputElement>(null);
  const video = useRef<HTMLVideoElement>(null),
    result = useRef<HTMLVideoElement>(null);
  const surface = useRef<HTMLDivElement>(null),
    start = useRef<{ x: number; y: number; pointerId: number } | undefined>(
      undefined,
    );
  const [bounds, setBounds] = useState({
    left: 0,
    top: 0,
    width: 1,
    height: 1,
  });
  const data = doc?.data;
  const runIndex = useMemo(() => workshopRunIndex(data?.runs), [data?.runs]);
  const segmentIndex = Math.max(0, data?.segments.findIndex((s) => s.id === segmentId) ?? -1);
  const segment = data?.segments[segmentIndex];
  const segmentRuns = segment && runIndex.bySegment.get(segment.id);
  const displayedEdit = pendingSegment?.id === segment?.id ? pendingSegment?.patch : undefined;
  const displayedBindings = displayedEdit?.bindings ?? segment?.bindings;
  const sourceAssetId = data?.source?.assetId;
  const sourceDuration = sourceAssetId && loadedSource?.assetId === sourceAssetId
    ? loadedSource.duration
    : client.snapshot?.assets.find((asset) => asset.id === sourceAssetId)
      ?.metadata.durationSeconds;
  const timelineDuration = data?.duration || sourceDuration || 0;
  const defaultSourceName = (label: string) =>
    t("workshop.sourceCharacter", { label });
  const bindingName = (binding: NonNullable<typeof segment>["bindings"][number]) =>
    binding.name || defaultSourceName(binding.label);
  const usedLabels = new Set([
    ...(segment?.bindings.map((binding) => binding.label) ?? []),
    ...pendingSelections
      .filter((pending) => pending.segmentId === segment?.id)
      .map((pending) => pending.label),
  ]);
  const nextLabel = [..."ABCDEFGHIJKLMNOPQRSTUVWXYZ"].find((label) =>
    !usedLabels.has(label) &&
    !segment?.bindings.some((binding) => binding.name === defaultSourceName(label)) &&
    !pendingSelections.some((pending) => pending.name === defaultSourceName(label)),
  );
  const frameSelections = pendingSelections
    .filter(
      (pending) =>
        data &&
        pending.segmentId === segment?.id &&
        pending.sourceId === data.source?.assetId &&
        Math.abs(pending.time - time) <= 0.5 / data.fps,
    )
    .map((pending) => ({
      pending,
      color: selectionColor(bindingColorIndex(
        segment?.bindings.find((binding) => bindingName(binding) === pending.name)?.label ??
          pendingSelections.find((other) => pending.name && other.name === pending.name)?.label ?? pending.label,
      )),
    }));
  const drawingColor = selectionColor(bindingColorIndex(nextLabel ?? "A"));
  const inFlight = useMemo(() => data?.runs.filter((r) =>
    r.kind !== "prompt" && !r.keyframeParentId && active(r)) ?? [], [data?.runs]);
  const runningMode =
    generationMode ??
    (inFlight.length ? (inFlight.length > 1 ? "batch" : "current") : undefined);
  const generating = !!runningMode || cancelling;
  useEffect(() => {
    if (
      generationMode &&
      !busy &&
      !cancelling &&
      admissionDone.current &&
      !inFlight.length
    )
      setGenerationMode(undefined);
  }, [data?.runs, busy, cancelling, generationMode]);
  const candidates = useMemo(() => data && segment
    ? workshopCandidates(data, segment.id, true).map(({ run }) => run)
      .filter((run) => !run.result || isWorkshopVideoPreview(run, segment, data.source, data.characters))
    : [], [data, segment]);
  const anchors = useMemo(() => segment?.bindings.flatMap((binding) =>
    binding.anchors.map((anchor) => ({ anchor, binding })),
  ) ?? [], [segment]);
  const latestVideo = candidates.at(-1);
  const { keyframes, frameTask, lastFrameTask, promptTask, latestPromptTask } = useMemo(() => {
    const keyframes = new Map<number, WorkshopRun>();
    const frames = segmentRuns?.filter((r) => r.kind === "frame" && r.keyframeOnly) ?? [];
    const prompts = segmentRuns?.filter((r) => r.kind === "prompt") ?? [];
    if (data && segment) {
      for (const run of frames) {
        if (!run.candidateHidden && displayableKeyframe(run, data, segment))
          keyframes.set(run.previewTime!, run);
      }
    }
    return { keyframes, frameTask: frames.find(active), lastFrameTask: frames.at(-1),
      promptTask: prompts.find(active), latestPromptTask: prompts.at(-1) };
  }, [data, segment, segmentRuns]);
  const failedFrame = lastFrameTask && !lastFrameTask.keyframeParentId &&
    lastFrameTask.status === "failed" ? lastFrameTask : undefined;
  useEffect(() => {
    if (bindingId && !segment?.bindings.some((b) => b.id === bindingId)) {
      setBindingId("");
      setActiveAnchorId(undefined);
    }
  }, [segment?.bindings, bindingId]);
  const rememberedId = segment && previewIds[segment.id];
  const previewSelection = candidates.find((r) => r.id === rememberedId &&
    (!r.result || !data || !segment || isWorkshopVideoPreview(r, segment, data.source, data.characters)));
  const activeVideo = inFlight.find((run) => run.kind === "video" && run.segmentId === segment?.id);
  const candidate =
    previewSelection ??
    activeVideo ??
    (bindingWarning(latestVideo) || keyframePaused(latestVideo) ? latestVideo : undefined) ??
    (data && segment && segmentRuns && workshopCurrentCandidate(data, segment, segmentRuns)) ??
    (segment?.adoptedRunId ? runIndex.byId.get(segment.adoptedRunId) : undefined) ??
    (segment?.resultClips == null && segment?.intent !== "keep"
      ? latestVideo
      : undefined);
  const standaloneFrame = inFlight.find((run) => run.kind === "frame" && run.segmentId === segment?.id);
  const stageRun = standaloneFrame && (standaloneFrame.keyframeOnly || !activeVideo)
    ? standaloneFrame
    : previewSelection ? (active(previewSelection) ? previewSelection : undefined) : activeVideo;
  const preparingKeyframes = !!activeVideo?.useKeyframePreviews && !activeVideo.jobId;
  const pendingVideo = !!segment && !activeVideo && pendingGenerationSegments.includes(segment.id);
  const awaitingResume = !!candidate && candidate.id === pendingResumeRunId && !active(candidate);
  const pendingKeyframeTime = pendingFrameRegeneration?.segmentId === segment?.id
    ? pendingFrameRegeneration?.time : undefined;
  const keyframeProgressTime = pendingKeyframeTime ??
    (stageRun?.kind === "frame" && stageRun.keyframeOnly ? stageRun.previewTime : frameTask?.previewTime);
  const showGenerationProgress = !!stageRun || pendingVideo || awaitingResume || pendingKeyframeTime != null;
  const showKeyframes = pendingVideo || !candidate
    ? useKeyframePreviews
    : Boolean(candidate.useKeyframePreviews || candidate.frameReferenceRunId || candidate.frameReferenceRunIds?.length);
  const visibleKeyframes = showKeyframes && data
    ? [...keyframes].filter(([at, run]) => Math.abs(at - time) <= 0.5 / data.fps && !deletingKeyframes.includes(run.id))
    : [];
  const retained =
    data && segment ? workshopResultAt(data, segment, time, runIndex) : undefined;
  useEffect(() => {
    if (!segment || pendingVideo || previewSelection) return;
    const available = candidate && !candidate.candidateHidden &&
      segment.intent !== "keep" && segment.resultClips == null &&
      (!retained || segment.adoptedRunId === candidate.id);
    if (available) rememberPreviews({ [segment.id]: candidate.id });
    else if (rememberedId) rememberPreviews({ [segment.id]: "" });
  }, [segment?.id, segment?.intent, segment?.resultClips, rememberedId, previewSelection?.id, candidate?.id, retained?.key, pendingVideo]);
  const frameView = (value: number) => {
    if (!data || !segment) return "";
    const frame = Math.round(value * data.fps);
    const marked = anchors.some(({ anchor }) => Math.abs(anchor.decodedTime - value) <= 0.5 / data.fps) ||
      pendingSelections.some((pending) => Math.abs(pending.time - value) <= 0.5 / data.fps);
    const retainedKey = workshopResultAt(data, segment, value, runIndex)?.key ?? "";
    return `${segment.id}:${retainedKey}:${marked ? frame : ""}`;
  };
  const useCandidate =
    !!candidate?.result &&
    (!!previewSelection ||
      (!retained && segment?.intent !== "keep" && segment?.resultClips == null));
  const resultAsset = showGenerationProgress
    ? undefined
    : useCandidate ? candidate?.result : retained?.asset;
  const resultOffset = useCandidate
    ? (segment?.start ?? 0)
    : (retained?.offset ?? 0);
  const resultStart = useCandidate
    ? (segment?.start ?? 0)
    : (retained?.start ?? 0);
  const resultEnd = useCandidate ? (segment?.end ?? 0) : (retained?.end ?? 0);
  const resultKey = useCandidate ? candidate?.id : retained?.key;
  const syncResult = (sourceTime: number, tolerance = 0.025) => {
    if (!result.current || result.current.readyState < 1 || result.current.seeking) return;
    const value = Math.max(
      0,
      Math.max(
        resultStart,
        Math.min(resultEnd - 1 / (data?.fps ?? 25), sourceTime),
      ) - resultOffset,
    );
    if (Math.abs(result.current.currentTime - value) > tolerance) {
      result.current.currentTime = value;
    }
  };
  const chosen =
    data?.characters.find((c) => c.id === characterId) ?? data?.characters[0];
  const nextSegment = data?.segments[segmentIndex + 1];
  const nextPlaybackAsset = data && nextSegment
    ? (workshopResultAt(data, nextSegment, nextSegment.start, runIndex)?.asset ??
      workshopCurrentCandidate(data, nextSegment, runIndex.bySegment.get(nextSegment.id) ?? [])?.result)?.assetId
    : undefined;
  useEffect(() => {
    if (nextPlaybackAsset) void client.mediaUrl(nextPlaybackAsset).catch(() => {});
  }, [client, nextPlaybackAsset]);

  useEffect(() => {
    setPendingSelections([]);
    setRaisedBoxId(undefined);
    setBox(undefined);
    setSelecting(false);
    start.current = undefined;
  }, [data?.source?.assetId, segment?.id]);
  useEffect(() => {
    trackHistory.current = { past: [], future: [] };
    requestedSeek.current = null;
  }, [data?.source?.assetId]);

  useEffect(() => {
    const read = () => {
      const value = client.workshopDocument(nodeId);
      if (value && (!latest.current || value.revision > latest.current.revision)) {
        latest.current = value;
        setDoc(value);
      }
    };
    const unsubscribe = client.listen(read);
    let closed = false;
    read();
    if (!latest.current) void client.refresh().catch((e) => {
      if (!closed) setError(errorMessage(e));
    });
    return () => {
      closed = true;
      unsubscribe();
    };
  }, [client, nodeId]);
  const adoptUrl = (assetId: string, url: string) => {
    if (urlCache.current[assetId]) return;
    urlCache.current[assetId] = url;
    ownedUrls.current.add(url);
    setUrls({ ...urlCache.current });
  };
  const adoptThumb = (assetId: string, url: string) => {
    if (thumbCache.current[assetId] === url) return;
    thumbCache.current[assetId] = url;
    setThumbs({ ...thumbCache.current });
  };
  const bindingFrames = segment?.bindings.map((binding) =>
    (binding.anchors.find((anchor) => anchor.id === activeAnchorId) ?? binding.anchors[0]).frame.assetId,
  ) ?? [];
  const thumbnailIds = useMemo(() => [...new Set([
    ...(keyframePicker?.options.map((option) => option.assetId) ?? []),
    ...bindingFrames,
    ...Array.from(keyframes.values(), (run) => run.result!.assetId),
    ...(data?.characters.map((character) => character.mainImageId) ?? []),
    ...(data?.characters.flatMap((character) => character.images.map((asset) => asset.assetId)) ?? []),
  ])].join(","), [bindingFrames.join(","), data?.characters, keyframes, keyframePicker]);
  useEffect(() => {
    const missing = thumbnailIds.split(",").filter((id) => id && !thumbCache.current[id]);
    if (!missing.length) return;
    let closed = false;
    const load = async () => {
      while (!closed && missing.length) {
        const id = missing.shift()!;
        try {
          const url = await client.thumbnailUrl(id);
          if (!closed) adoptThumb(id, url);
        } catch {
        }
      }
    };
    const timer = window.setTimeout(() => {
      void load();
      void load();
    }, 0);
    return () => {
      closed = true;
      window.clearTimeout(timer);
    };
  }, [thumbnailIds, client]);
  const visibleMedia = [
    data?.source?.assetId,
    resultAsset?.assetId,
  ].filter(Boolean).join(",");
  const [mediaErrors, setMediaErrors] = useState<Record<string, string>>({});
  useEffect(() => {
    let closed = false;
    setMediaErrors({});
    for (const id of new Set(visibleMedia.split(","))) {
      if (!id || urlCache.current[id]) continue;
      void client.mediaUrl(id)
        .then((url) => {
          if (closed) return;
          urlCache.current[id] = url;
          setUrls({ ...urlCache.current });
        })
        .catch((e) => {
          if (!closed) setMediaErrors((current) => ({ ...current, [id]: errorMessage(e) }));
        });
    }
    return () => { closed = true; };
  }, [visibleMedia, client]);
  useEffect(
    () => () => {
      for (const url of ownedUrls.current) URL.revokeObjectURL(url);
      ownedUrls.current.clear();
    },
    [],
  );
  useEffect(() => {
    const host = surface.current;
    if (!host) return;
    const observer = new ResizeObserver(() => {
      const width = host.clientWidth,
        height = host.clientHeight,
        ratio = (data?.width ?? 16) / (data?.height ?? 9);
      const w = Math.min(width, height * ratio),
        h = w / ratio;
      setBounds({
        left: (width - w) / 2,
        top: (height - h) / 2,
        width: w,
        height: h,
      });
    });
    observer.observe(host);
    return () => observer.disconnect();
  }, [data?.width, data?.height, Boolean(doc)]);

  type WorkshopReceipt = CharacterWorkshopDocument & { renderTimeline?: TimelineDocument };
  const action = (
    name: string,
    extra:
      | Record<string, unknown>
      | ((current: CharacterWorkshopDocument) => Record<string, unknown>) = {},
    operationId?: string,
  ) => {
    const send = async (): Promise<WorkshopReceipt> => {
      let id = operationId ?? crypto.randomUUID();
      const before = latest.current;
      if (!before) throw new Error(t("workshop.loading"));
      const assistantModel = before.data.followHarnessModel && ["generate", "generateBatch", "frame", "prompt", "resume"].includes(name)
        ? getAssistantModel() : null;
      const unchangedInputs = (updated: CharacterWorkshopDocument) =>
        updated.data.source?.assetId === before.data.source?.assetId &&
        JSON.stringify(updated.data.segments) === JSON.stringify(before.data.segments) &&
        JSON.stringify(updated.data.characters) === JSON.stringify(before.data.characters);
      for (let attempt = 0; ; attempt++) {
        const current = latest.current;
        if (!current) throw new Error(t("workshop.loading"));
        const fields = typeof extra === "function" ? extra(current) : extra;
        const prepared =
          name === "generate"
            ? matchingPrompt(
                current.data,
                current.data.segments.find((s) => s.id === fields.segmentId),
              )
            : undefined;
        try {
          const sendRequest = ["settings", "save", "generate", "generateBatch", "frame", "prompt", "resume", "deleteRun"].includes(name)
            ? storageRequest : request;
          const receipt = await sendRequest<WorkshopReceipt>(
            `/creation/projects/${projectId}/workshops/${current.id}`,
            json("POST", {
              action: name,
              operationId: id,
              revision: current.revision,
              language: prepared
                ? (prepared.promptLanguage ?? "en")
                : current.data.promptLanguageOverride ??
                  (locale === "zh-CN" ? "zh" : "en"),
              ...fields,
              ...(assistantModel ? { assistantModel } : {}),
            }),
          );
          const { renderTimeline: _, ...next } = receipt;
          client.rememberWorkshop(next);
          if (!latest.current || next.revision >= latest.current.revision) {
            latest.current = next;
            setDoc(next);
          }
          if (name !== "resume") trackHistory.current.future = [];
          return receipt;
        } catch (e) {
          if (
            attempt >= 2 ||
            !(e instanceof ApiError) ||
            e.code !== "workshop_conflict"
          )
            throw e;
          const updated = await storageRequest<CharacterWorkshopDocument>(
            `/creation/projects/${projectId}/workshops/${current.id}`,
          );
          client.rememberWorkshop(updated);
          if (updated.revision >= (latest.current?.revision ?? 0)) {
            latest.current = updated;
            setDoc(updated);
          }
          if (name !== "publishPreview" && name !== "settings" && name !== "deleteRun" && !(name === "save" && typeof extra === "function") &&
              !(name === "frame" && fields.runId && unchangedInputs(latest.current!)) &&
              !(["split", "merge", "keep", "deleteResult", "deleteAnchor", "selectCandidate", "adopt"].includes(name) &&
                unchangedInputs(latest.current!))) throw e;
          if (name === "settings" || name === "save" || name === "deleteRun" || (name === "frame" && fields.runId))
            id = crypto.randomUUID();
        }
      }
    };
    const queued = actionQueue.current.catch(() => {}).then(send);
    actionQueue.current = queued;
    return queued;
  };
  const execute = async (
    work: () => Promise<unknown>,
    selection?: readonly string[],
  ) => {
    if (executing.current) return;
    executing.current = true;
    setBusy(true);
    if (selection) setAssigningBoxIds(selection);
    setError("");
    try {
      await flushRef.current();
      await work();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      if (selection) setAssigningBoxIds([]);
      executing.current = false;
      setBusy(false);
    }
  };
  const save = (
    patch:
      | Partial<CharacterWorkshopData>
      | ((current: CharacterWorkshopData) => Partial<CharacterWorkshopData>),
  ) =>
    action("save", (current) => ({
      data: {
        ...current.data,
        ...(typeof patch === "function" ? patch(current.data) : patch),
      },
    }));
  const autosave = useWorkshopAutosave(save, (settings) => action("settings", { settings }));
  flushRef.current = autosave.flush;
  const editSegment = (change: (segment: WorkshopSegment) => SegmentEdit, selection?: readonly string[]) => {
    if (!segment || executing.current) return;
    const id = segment.id;
    setPendingSegment({ id, patch: change(segment) });
    void execute(() => action("save", (current) => {
      const existing = current.data.segments.find((item) => item.id === id);
      if (!existing) throw new Error(t("workshop.error.workshop_conflict"));
      return { segment: { ...existing, ...change(existing) } };
    }), selection).finally(() => setPendingSegment(undefined));
  };
  const deleteAnchor = (segmentId: string, anchorId: string) =>
    void execute(async () => {
      const operationId = crypto.randomUUID();
      await action("deleteAnchor", { segmentId, anchorId }, operationId);
      trackHistory.current.past = [...trackHistory.current.past.slice(-49), operationId];
      setActiveAnchorId(undefined);
    });
  const trackEdit = (
    name: WorkshopTrackAction,
    ids: string[],
    at?: number,
    explicit = false,
  ) =>
    void execute(async () => {
      const occupied = latest.current!.data.segments.some(
        (s) => ids.includes(s.id) && (workshopResultClips(s).length ||
          workshopCurrentCandidate(latest.current!.data, s)),
      );
      if (
        name === "keep" &&
        occupied &&
        !explicit &&
        !window.confirm(t("workshop.confirmReplace"))
      )
        return;
      const operationId = crypto.randomUUID();
      const next = await action(
        name,
        name === "split"
          ? { segmentId: ids[0], time: at }
          : {
              segmentIds: ids,
              ...(name === "keep"
                ? { replaceConfirmed: occupied || explicit }
                : {}),
            },
        operationId,
      );
      trackHistory.current.past = [
        ...trackHistory.current.past.slice(-49),
        operationId,
      ];
      if (!next.data.segments.some((s) => s.id === segmentId))
        setSegmentId(
          next.data.segments.find((s) => s.start <= visualTime.current && s.end > visualTime.current)?.id ??
            next.data.segments[0]?.id ??
            "",
        );
      rememberPreviews(Object.fromEntries(ids.map((id) => [id, ""])));
    });
  const placeCandidate = (
    name: "selectCandidate" | "adopt",
    id: string,
    candidateId: string,
  ) =>
    void execute(async () => {
      const operationId = crypto.randomUUID();
      const discardRunIds = name === "adopt"
        ? workshopCandidates(latest.current!.data, id, true).map(({ run }) => run.id).filter((runId) => runId !== candidateId)
        : [];
      if (name === "adopt" && !(await confirmWorkshop("adoption", t("workshop.confirmAdoptDiscard"))))
        return;
      await action(name, { segmentId: id, runId: candidateId, discardRunIds, useKeyframePreviews }, operationId);
      trackHistory.current.past = [
        ...trackHistory.current.past.slice(-49),
        operationId,
      ];
      rememberPreviews({ [id]: candidateId });
    });
  const adoptSelected = (ids: string[]) =>
    void execute(async () => {
      if (!(await confirmWorkshop("adoption", t("workshop.confirmAdoptDiscard"))))
        return;
      for (const id of ids) {
        const current = latest.current!.data;
        const segment = current.segments.find((s) => s.id === id);
        if (!segment) continue;
        const candidate = workshopCurrentCandidate(current, segment);
        if (!candidate || !sameWorkshopBindings(candidate.segment, segment))
          continue;
        const discardRunIds = workshopCandidates(current, id, true)
          .map(({ run }) => run.id)
          .filter((runId) => runId !== candidate.id);
        await action("adopt", {
          segmentId: id,
          runId: candidate.id,
          discardRunIds,
          useKeyframePreviews,
        });
        rememberPreviews({ [id]: candidate.id });
      }
    });
  const historyStep = (redo: boolean) =>
    void execute(async () => {
      const from = redo
        ? trackHistory.current.future
        : trackHistory.current.past;
      const target = from.at(-1);
      if (!target) return;
      const current = await request<CharacterWorkshopDocument>(
        `/creation/projects/${projectId}/workshops/${latest.current!.id}`,
      );
      await client.command(
        redo ? "history.redo" : "history.undo",
        { targetCommandId: target },
        [objectVersion("editor_document", current)],
      );
      const snapshot = client.snapshot;
      const updated = snapshot.editorDocuments.find(
        (d) => d.id === current.id,
      ) as CharacterWorkshopDocument;
      client.rememberWorkshop(updated);
      latest.current = updated;
      setDoc(updated);
      from.pop();
      (redo ? trackHistory.current.past : trackHistory.current.future).push(
        target,
      );
      const changes = Object.fromEntries(updated.data.segments.filter((segment) => {
        const old = current.data.segments.find(({ id }) => id === segment.id);
        return old?.selectedRunId !== segment.selectedRunId || old?.adoptedRunId !== segment.adoptedRunId ||
          old?.intent !== segment.intent || JSON.stringify(old?.resultClips) !== JSON.stringify(segment.resultClips);
      }).map((segment) => [segment.id, segment.selectedRunId ?? segment.adoptedRunId ?? ""]));
      rememberPreviews(changes);
      setBindingId("");
      setPendingSelections([]);
    });
  const seek = (value: number) => {
    const nextTime = Math.max(0, Math.min(value, timelineDuration));
    const next =
      data?.segments.find((s) => nextTime >= s.start && nextTime < s.end) ??
      data?.segments.at(-1);
    playbackSegmentId.current = next?.id;
    displayTime(nextTime);
    if (!video.current?.readyState) {
      requestedSeek.current = nextTime;
    } else if (Math.abs(video.current.currentTime - nextTime) > 1e-6) {
      requestedSeek.current = nextTime;
      video.current.currentTime = nextTime;
    }
    if (next && next.id !== segment?.id) {
      setSegmentId(next.id);
      setBindingId("");
    } else syncResult(nextTime, 1e-6);
  };
  const chooseSegment = (id: string) => {
    playbackSegmentId.current = id;
    setSegmentId(id);
    setBindingId("");
    if (id !== segment?.id) setPendingSelections([]);
  };
  const goToAnchor = (sid: string, bid: string, aid: string, at: number) => {
    video.current?.pause();
    result.current?.pause();
    seek(at);
    setSegmentId(sid);
    setBindingId(bid);
    setActiveAnchorId(aid);
  };
  const startSelection = () => {
    video.current?.pause();
    setSelecting(!selecting);
  };
  const displayTime = (value: number, playing = false) => {
    visualTime.current = value;
    timelineClock.current?.display(value);
    const view = frameView(value);
    if (!playing || view !== playbackView.current) setTime(value);
    playbackView.current = view;
  };
  const updatePlayback = (player: HTMLVideoElement) => {
    if (!data) return;
    const now = player.currentTime;
    if (player.seeking) return;
    const playingIndex = data.segments.findIndex((s) => s.id === playbackSegmentId.current);
    if ((!player.paused || player.ended) && playingIndex >= 0) {
      for (let index = playingIndex; index < data.segments.length; index++) {
        const current = data.segments[index]!;
        if (now < current.end) break;
        const next = data.segments[index + 1];
        if (!next) {
          const last = workshopLastFrame(current, data.fps);
          player.pause();
          requestedSeek.current = last;
          player.currentTime = last;
          displayTime(last);
          if (current.id === segment?.id) syncResult(last);
          return;
        }
        playbackSegmentId.current = next.id;
        setSegmentId(next.id);
        setBindingId("");
      }
      displayTime(now, !player.paused);
      return;
    }
    displayTime(now);
    const pointed = data.segments.find((s) => now >= s.start && now < s.end);
    if (pointed && pointed.id !== segment?.id) chooseSegment(pointed.id);
    else syncResult(now);
  };
  const playbackUpdate = useRef(updatePlayback);
  playbackUpdate.current = updatePlayback;
  useEffect(() => {
    const player = video.current;
    if (!player) return;
    let cancel = () => {};
    const stop = () => cancel();
    const start = () => {
      stop();
      const tick = () => {
        if (player.paused || player.ended) return;
        playbackUpdate.current(player);
        if (!player.paused) schedule();
      };
      const schedule = () => {
        if (typeof player.requestVideoFrameCallback === "function") {
          const id = player.requestVideoFrameCallback(() => tick());
          cancel = () => player.cancelVideoFrameCallback(id);
        } else {
          const id = requestAnimationFrame(tick);
          cancel = () => cancelAnimationFrame(id);
        }
      };
      schedule();
    };
    player.addEventListener("play", start);
    player.addEventListener("pause", stop);
    if (!player.paused) start();
    return () => {
      stop();
      player.removeEventListener("play", start);
      player.removeEventListener("pause", stop);
    };
  }, [sourceAssetId]);
  const characterConflict = (): never => {
    throw new Error(t("workshop.error.workshop_conflict"));
  };
  const editCharacter = (id: string, change: (card: WorkshopCharacter) => WorkshopCharacter) =>
    save(({ characters }) => {
      if (!characters.some((card) => card.id === id)) characterConflict();
      return { characters: characters.map((card) => card.id === id ? change(card) : card) };
    });
  const appendImages = (id: string, refs: AssetRef[]) =>
    editCharacter(id, (card) => {
      const images = new Map(card.images.map((ref) => [ref.assetId, ref]));
      for (const ref of refs) if (!images.has(ref.assetId)) images.set(ref.assetId, ref);
      return { ...card, images: [...images.values()] };
    });
  const createCharacter = async (name: string, images: AssetRef[]) => {
    const card = { id: crypto.randomUUID(), name, images, mainImageId: images[0]!.assetId };
    await save(({ characters }) => ({ characters: [...characters, card] }));
    setCharacterId(card.id);
  };
  const upload = async (
    files: FileList | null,
    kind: "video" | "image",
    appendTo?: string,
    pendingIds: string[] = [],
  ) => {    if (!files?.length || busy) {
      if (appendTo && pendingIds.length)
        dropPendingImages(appendTo, (entry) => !pendingIds.includes(entry.id));
      return;
    }
    const selectedFiles = Array.from(files);
    const pending =
      pendingIds.length || kind !== "image" || !appendTo
        ? pendingIds
        : addPendingImages(appendTo, selectedFiles.length);
    const previews = selectedFiles.map((file, index) => {
      if (kind !== "image" || !appendTo || !pending[index]) return undefined;
      const url = URL.createObjectURL(file);
      ownedUrls.current.add(url);
      previewPendingImage(appendTo, pending[index], undefined, url);
      return url;
    });
    try {
      await execute(async () => {
        const refs: AssetRef[] = [];
        for (const [index, file] of selectedFiles.entries()) {
          const reference = await client.importBlob(file, file.name, kind);
          refs.push(reference);
          if (
            kind === "image" &&
            appendTo &&
            pending[index] &&
            previews[index] &&
            reference.kind === "image"
          ) {
            adoptUrl(reference.assetId, previews[index]!);
            adoptThumb(reference.assetId, previews[index]!);
            previewPendingImage(
              appendTo,
              pending[index],
              reference.assetId,
              previews[index]!,
            );
          }
        }
        if (kind === "video") {
          await save({ source: refs[0], segments: [], duration: 0 });
          await action("detect", { threshold });
        } else if (appendTo) {
          await appendImages(appendTo, refs);
          setCharacterId(appendTo);
        } else {
          await createCharacter(selectedFiles[0].name.replace(/\.[^.]+$/, ""), refs);
        }
      });
    } finally {
      if (appendTo && pending.length)
        dropPendingImages(appendTo, (entry) => !pending.includes(entry.id));
    }
  };
  useEffect(() => {
    const paste = (event: ClipboardEvent) => {
      const files = event.clipboardData?.files;
      if (
        !busy &&
        files?.length &&
        Array.from(files).every((f) => f.type.startsWith("image/"))
      ) {
        event.preventDefault();
        void upload(files, "image");
      }
    };
    document.addEventListener("paste", paste);
    return () => document.removeEventListener("paste", paste);
  }, [busy, doc]);
  const point = (event: PointerEvent<HTMLDivElement>, clamp = true) => {
    const host = surface.current!;
    const rect = host.getBoundingClientRect();
    const x =
      (event.clientX - rect.left - host.clientLeft - bounds.left) /
      bounds.width;
    const y =
      (event.clientY - rect.top - host.clientTop - bounds.top) / bounds.height;
    return {
      x: clamp ? Math.max(0, Math.min(1, x)) : x,
      y: clamp ? Math.max(0, Math.min(1, y)) : y,
    };
  };
  const pointerDown = (event: PointerEvent<HTMLDivElement>) => {
    if (!selecting || !segment || busy || start.current || event.button !== 0)
      return;
    const p = point(event, false);
    if (p.x < 0 || p.x > 1 || p.y < 0 || p.y > 1) return;
    event.preventDefault();
    event.stopPropagation();
    video.current?.pause();
    event.currentTarget.setPointerCapture(event.pointerId);
    start.current = { ...p, pointerId: event.pointerId };
    setBox(undefined);
  };
  const pointerMove = (event: PointerEvent<HTMLDivElement>) => {
    if (start.current?.pointerId !== event.pointerId) return;
    const p = point(event),
      a = start.current;
    setBox({
      x: Math.min(p.x, a.x),
      y: Math.min(p.y, a.y),
      width: Math.abs(p.x - a.x),
      height: Math.abs(p.y - a.y),
    });
  };
  const pointerUp = (event: PointerEvent<HTMLDivElement>) => {
    if (start.current?.pointerId !== event.pointerId || event.button !== 0)
      return;
    event.preventDefault();
    event.stopPropagation();
    video.current?.pause();
    const p = point(event),
      a = start.current;
    const finalBox = {
      x: Math.min(p.x, a.x),
      y: Math.min(p.y, a.y),
      width: Math.abs(p.x - a.x),
      height: Math.abs(p.y - a.y),
    };
    start.current = undefined;
    if (finalBox.width < 0.01 || finalBox.height < 0.01) {
      setBox(undefined);
      return;
    }
    setBox(undefined);
    if (!nextLabel) {
      setError(t("workshop.error.workshop_anchor_limit"));
      return;
    }
    const frameTime = video.current?.currentTime ?? time;
    displayTime(frameTime);
    const pending = {
      id: crypto.randomUUID(),
      box: finalBox,
      time: frameTime,
      segmentId: segment!.id,
      sourceId: data!.source!.assetId,
      label: nextLabel,
    };
    setPendingSelections((current) => [...current, pending]);
    requestAnimationFrame(() => setSelecting(false));
  };
  const removePending = (id: string) =>
    setPendingSelections((current) =>
      current.filter((pending) => pending.id !== id),
    );
  const assignPending = (
    pending: PendingSelection,
    characterId: string,
    name = pending.name ?? defaultSourceName(pending.label),
  ) => {
    if (pending.sourceId !== latest.current?.data.source?.assetId)
      return;
    const group = [
      pending,
      ...pendingSelections.filter((other) =>
        other.id !== pending.id && other.segmentId === pending.segmentId &&
        (other.name ?? defaultSourceName(other.label)) === name,
      ),
    ];
    void execute(async () => {
      for (const entry of group) {
        await action("anchor", (current) => ({
          segmentId: entry.segmentId,
          characterId,
          bindingId: current.data.segments.find((s) => s.id === entry.segmentId)
            ?.bindings.find((binding) => bindingName(binding) === name)?.id,
          sourceName: name === defaultSourceName(entry.label) ? "" : name,
          sourceLabel: entry.label,
          time: entry.time,
          box: entry.box,
        }));
        removePending(entry.id);
      }
    }, group.map((entry) => entry.id));
  };
  const namePending = (pending: PendingSelection, name: string) => {
    const destination = segment?.bindings.find(
      (binding) => bindingName(binding) === name,
    );
    if (destination) {
      assignPending(pending, destination.characterId, name);
      return;
    }
    setPendingSelections((current) => current.map((entry) =>
      entry.id === pending.id ? { ...entry, name: name || undefined } : entry,
    ));
  };
  const nameAnchor = (anchorId: string, label: string, name: string) =>
    void execute(() => action("nameAnchor", (current) => ({
      segmentId: segment?.id,
      anchorId,
      sourceName: name === defaultSourceName(label) ? "" : name,
      bindingId: current.data.segments.find((s) => s.id === segment?.id)
        ?.bindings.find((binding) => bindingName(binding) === name)?.id,
    })));
  const assignBinding = (id: string, characterId: string) => {
    const binding = segment?.bindings.find((item) => item.id === id);
    if (!binding || binding.characterId === characterId) return;
    editSegment((current) => ({
      adoptedRunId: null,
      bindings: current.bindings.map((b) => b.id === id ? { ...b, characterId } : b),
    }), binding.anchors.map((anchor) => anchor.id));
  };
  const closeAnchor = (id: string, anchorId: string) =>
    editSegment((current) => ({
      adoptedRunId: null,
      bindings: current.bindings.map((b) => b.id === id
        ? { ...b, anchors: b.anchors.filter((a) => a.id !== anchorId) } : b,
      ).filter((b) => b.anchors.length > 0),
    }));
  const resizeAnchor = (anchorId: string, box: WorkshopBox) =>
    void execute(() =>
      action("anchorBox", {
        segmentId: segment?.id,
        anchorId,
        box,
      }),
    );
  const addImageRefs = async (characterId: string, refs: AssetRef[]) => {
    const current = latest.current!.data.characters.find(
      (value) => value.id === characterId,
    );
    if (!current) return;
    const known = new Set(current.images.map((image) => image.assetId));
    const added = refs.filter((ref) => !known.has(ref.assetId));
    if (!added.length || busy) return;
    const pending = addPendingImages(characterId, added.length);
    added.forEach((ref, index) => {
      void client
        .thumbnailUrl(ref.assetId)
        .then((url) => {
          adoptThumb(ref.assetId, url);
          previewPendingImage(characterId, pending[index], ref.assetId, url);
        })
        .catch(() => {});
    });
    try {
      await execute(() => appendImages(characterId, added));
    } finally {
      dropPendingImages(characterId, (entry) => !pending.includes(entry.id));
    }
  };
  const removeCharacterImage = (card: WorkshopCharacter, assetId: string) =>
    void execute(() => editCharacter(card.id, (current) => {
      const images = current.images.filter((image) => image.assetId !== assetId);
      if (!images.length || (current.mainImageId === assetId && card.mainImageId !== assetId))
        return characterConflict();
      return { ...current, images, mainImageId: current.mainImageId === assetId ? images[0]!.assetId : current.mainImageId };
    }));
  const deleteCandidate = (id: string) => {
    if (executing.current) return;
    setDeletingCandidateId(id);
    void execute(() => action("deleteRun", { runId: id })).finally(() => setDeletingCandidateId(undefined));
  };
  const selectPreview = (id: string) => {
    const run = candidates.find((row) => row.id === id);
    if (!run || !segment) return;
    if (run.kind === "frame" && run.previewTime != null) {
      const marked = anchors.find(({ anchor }) =>
        Math.abs(anchor.decodedTime - run.previewTime!) < keyframeEpsilon,
      );
      if (!marked) return;
      goToAnchor(segment.id, marked.binding.id, marked.anchor.id, marked.anchor.decodedTime);
      rememberPreviews({ [segment.id]: id });
      return;
    }
    if (!generating && data && isWorkshopVideoCandidate(run, segment, data.source, data.characters) &&
        (segment.adoptedRunId ?? workshopCurrentCandidate(data, segment)?.id) !== id)
      placeCandidate("selectCandidate", segment.id, id);
    else
      rememberPreviews({ [segment.id]: id });
  };
  const removeCharacter = (card: WorkshopCharacter, visible: readonly WorkshopSegment[]) =>
    void execute(async () => {
      // A retry may delete only the bindings (including anchors) visible at click time.
      const references = (segments: readonly WorkshopSegment[]) =>
        JSON.stringify(segments.flatMap(({ id, bindings }) =>
          bindings.filter((binding) => binding.characterId === card.id).map((binding) => [id, binding]),
        ));
      const expected = references(visible);
      await save((current) => {
        const found = current.characters.find((value) => value.id === card.id);
        if (JSON.stringify(found) !== JSON.stringify(card) || references(current.segments) !== expected)
          return characterConflict();
        return {
          characters: current.characters.filter((value) => value.id !== card.id),
          segments: current.segments.map((segment) => ({
            ...segment,
            bindings: segment.bindings.filter((binding) => binding.characterId !== card.id),
          })),
        };
      });
      setCharacterId((value) => (value === card.id ? "" : value));
      setBindingId("");
    });
  const generationDiscards = async (ids: readonly string[], excluded?: ReadonlySet<string>, approved?: readonly string[]) => {
    const removals = ids.flatMap((id) =>
      workshopGenerationDiscards(latest.current!.data, id, undefined, true, excluded),
    );
    const discardIds = removals.map(({ run }) => run.id);
    if (discardIds.some((id) => !approved?.includes(id))) {
      const labels = removals.map(({ run, number }) => {
        const name = t(run.combinedPreview ? "workshop.imageAndVideo" : run.kind === "frame" ? "workshop.frame" : "workshop.video");
        const index = latest.current!.data.segments.findIndex((item) => item.id === run.segmentId) + 1;
        return ids.length > 1 ? t("workshop.segmentCandidate", { index, name, number }) : `${name} ${number}`;
      });
      if (!(await confirmWorkshop("generation", t("workshop.confirmGenerationDiscard", { candidates: labels.join(locale === "zh-CN" ? "、" : ", ") }))))
        return undefined;
    }
    return discardIds;
  };
  const admitGeneration = async (mode: "current" | "batch", ids: readonly string[]) => {
    let keyframeReuseRunIds: string[] | undefined;
    if (useKeyframePreviews) {
      const params = new URLSearchParams(ids.map((id) => ["segment_id", id]));
      const options = await storageRequest<WorkshopKeyframeReuseOption[]>(
        `/creation/projects/${projectId}/workshops/${latest.current!.id}/keyframe-reuse?${params}`,
      );
      if (batchStop.current) return;
      if (options.length) {
        keyframeReuseRunIds = await new Promise<string[] | undefined>((resolve) => setKeyframePicker({ options, resolve }));
        if (!keyframeReuseRunIds || batchStop.current) return;
      }
    }
    const discards = await generationDiscards(ids);
    if (!discards || batchStop.current) return;
    const submit = async (discardRunIds: readonly string[], runIds?: readonly string[]) => {
      setGenerationMode(mode);
      setPendingGenerationSegments(ids);
      const operationId = crypto.randomUUID();
      const next = await action(mode === "current" ? "generate" : "generateBatch", {
        ...(mode === "current" ? { segmentId: ids[0] } : { segmentIds: ids }),
        discardRunIds, useKeyframePreviews, ...(runIds ? { runIds } : {}),
        ...(keyframeReuseRunIds ? { keyframeReuseRunIds } : {}),
      }, operationId);
      const first = next.data.runs.find((run) => run.id === operationId);
      if (!first) return;
      const admitted = next.data.runs.filter((run) => run.kind === "video" && run.requestFingerprint === first.requestFingerprint);
      admittedRuns.current.push(...admitted.map((run) => run.id));
      rememberPreviews(Object.fromEntries(admitted.map((run) => [run.segmentId, run.id])));
    };
    try {
      await submit(discards);
    } catch (e) {
      if (!(e instanceof ApiError) || e.code !== "workshop_submission_unknown") throw e;
      const unknown = (e.details as { runIds?: unknown } | undefined)?.runIds;
      if (!Array.isArray(unknown) || !unknown.length || !unknown.every((id) => typeof id === "string" && id.length)) throw e;
      setPendingGenerationSegments([]);
      setGenerationMode(undefined);
      if (batchStop.current || !(await confirmWorkshop("retry", t("workshop.confirmUnconfirmedRetry")))) return;
      const remainingDiscards = await generationDiscards(ids, new Set<string>(unknown), discards);
      if (remainingDiscards && !batchStop.current) await submit(remainingDiscards, unknown);
    }
  };
  const batch = async () => {
    await autosave.flush();
    const ids = latest.current!.data.segments.filter(batchEligible).map((s) => s.id);
    if (batchStop.current || !ids.length) return;
    await admitGeneration("batch", ids);
  };
  const renderResultTimeline = async (timelineDoc: TimelineDocument) => {
    const timeline = await new CreationProjection(client).timelineData(timelineDoc);
    const controller = new AbortController();
    const { renderTimelineMp4 } = await import("../timeline/timelineRender");
    setRendering(true);
    try {
      const blob = await renderTimelineMp4(timeline, controller.signal, () => {});
      return { timeline, blob, controller };
    } finally {
      setRendering(false);
    }
  };
  const prepareRender = async () => {
    const { id, renderTimeline } = await action("download");
    if (!renderTimeline || renderTimeline.id !== await workshopTimelineDocumentId("download", id))
      throw new Error(t("workshop.error.workshop_conflict"));
    const snapshot = await client.refresh();
    return { snapshot, renderTimeline };
  };
  const exportVideo = async () => {
    const { snapshot, renderTimeline } = await prepareRender();
    const item = snapshot.canvasItems.find((entry) => entry.id === nodeId);
    if (!item || item.kind !== "character_workshop") throw new Error(t("workshop.error.workshop_conflict"));
    const publish = timelinePublication(client, snapshot, nodeId, undefined, crypto.randomUUID(), renderTimeline);
    const { timeline, blob, controller } = await renderResultTimeline(renderTimeline);
    const src = await mediaBlobDataUrl(blob, controller.signal);
    await publish({
      kind: "video",
      src,
      mimeType: "video/mp4",
      title: t("timeline.action.renderTitle", { title: item.title }),
      media: {
        width: timeline.width,
        height: timeline.height,
        durationSeconds: totalTimelineDuration(timeline),
      },
    });
    await client.refresh();
  };
  const download = async () => {
    const { renderTimeline } = await prepareRender();
    const { blob } = await renderResultTimeline(renderTimeline);
    downloadWorkshopBlob(blob, "character-replacement.mp4");
  };
  const compiled = useMemo(() => data && segmentRuns && matchingPrompt(data, segment, segmentRuns),
    [data, segment, segmentRuns]);
  const promptLocked = displayedEdit?.promptLocked ?? !!segment?.promptLocked;
  const rulesValue = segment ? (autosave.drafts.rules[segment.id] ?? segment.rules ?? "") : "";
  const applyRulesToAll = () => {
    const text = rulesValue.trim();
    if (!text || !segment) return;
    void execute(() => save(({ segments }) => ({
      segments: segments.map((shot) => {
        const existing = shot.rules?.trim() ?? "";
        if (shot.id === segment.id || (`\n${existing}\n`).includes(`\n${text}\n`)) return shot;
        const rules = existing ? `${existing}\n${text}` : text;
        if (rules.length > 4000) throw new Error(t("workshop.rulesTooLong"));
        return { ...shot, rules };
      }),
    })));
  };
  const promptValue = segment
    ? (autosave.drafts.prompts[segment.id] ??
      (segment.promptOverride || compiled?.prompt || ""))
    : "";
  const analysis = (compiled ?? candidate)?.analysis;
  const analysisText = useMemo(() => workshopAnalysisText(analysis, t("workshop.dialogueTitle"), (label, status) => {
    if (label) return t("workshop.sourceCharacter", { label });
    if (status === "quiet_on_screen") return t("workshop.dialogueQuietReaction");
    if (status === "offscreen") return t("workshop.dialogueOffscreen");
    if (status === "speech_unassigned") return t("workshop.dialogueUnknownSpeaker");
    if (status === "preserve_source") return t("workshop.dialoguePreserveSource");
    return t("workshop.dialogueUnassigned");
  }), [analysis, t]);
  const savePromptDraft = autosave.flush;
  const deleteKeyframe = (run: WorkshopRun) => {
    setDeletingKeyframes((pending) => [...pending, run.id]);
    setError("");
    void action("deleteRun", { runId: run.id })
      .catch((failure) => setError(errorMessage(failure)))
      .finally(() => setDeletingKeyframes((pending) => pending.filter((id) => id !== run.id)));
  };
  const regenerateFrame = (run: WorkshopRun) => {
    if (executing.current || !segment || preparingKeyframes || frameTask || !run.previewAnchorId || run.previewTime == null) return;
    setPendingFrameRegeneration({ segmentId: segment.id, time: run.previewTime });
    void execute(() => action("frame", {
      segmentId: segment.id,
      anchorId: run.previewAnchorId,
      runId: run.id,
      useKeyframePreviews: true,
      language: compiled?.promptLanguage ?? run.promptLanguage,
    })).finally(() => setPendingFrameRegeneration(undefined));
  };
  const generate = async () => {
    const id = segment!.id;
    await savePromptDraft();
    if (!batchStop.current) await admitGeneration("current", [id]);
  };
  const startGeneration = (mode: "current" | "batch") => {
    if (busy || generating) return;
    batchStop.current = false;
    admittedRuns.current = [];
    admissionDone.current = false;
    void execute(async () => {
      try {
        if (mode === "batch") await batch();
        else await generate();
      } finally {
        admissionDone.current = true;
        setPendingGenerationSegments([]);
      }
    }).finally(() => {
      admissionDone.current = true;
      if (
        !latest.current?.data.runs.some((r) => r.kind !== "prompt" && active(r))
      )
        setGenerationMode(undefined);
    });
  };
  const cancelGeneration = async () => {
    if (cancelling) return;
    batchStop.current = true;
    setCancelling(true);
    try {
      await actionQueue.current.catch(() => {});
      const current = latest.current!;
      const ids = current.data.runs
        .filter(
          (r) =>
            active(r) &&
            r.kind !== "prompt" &&
            (!generationMode || admittedRuns.current.includes(r.id)),
        )
        .map((r) => r.id);
      if (ids.length) await action("cancel", { runIds: ids });
      setGenerationMode(undefined);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setCancelling(false);
    }
  };
  const incompleteAnalysis = (r: WorkshopRun) => {
    if (r.error === "workshop_analysis_incomplete") return true;
    if (r.error !== "workshop_analysis" || !r.analysis?.trim()) return false;
    try {
      JSON.parse(r.analysis.trim().replace(/^```(?:json)?/, "").replace(/```$/, ""));
      return false;
    } catch {
      return true;
    }
  };
  const status = (r: WorkshopRun) => {
    if (r.id === pendingResumeRunId && !active(r)) return t("workshop.resuming");
    if (bindingWarning(r)) return t("workshop.status.binding_warning");
    const phase = !active(r) && incompleteAnalysis(r) ? "failed" : r.status;
    return t(`workshop.status.${phase}` as MessageKey);
  };
  const submissionUnknown = (r: WorkshopRun) => {
    if (r.kind !== "video" || !["failed", "cancelled", "interrupted"].includes(r.status)) return false;
    if (r.error === "workshop_submission_unknown") return true;
    const job = r.jobId ? client.snapshot?.jobs.find((item) => item.id === r.jobId) : undefined;
    return !!job && ["failed", "cancelled", "interrupted"].includes(job.status) &&
      !job.externalTaskId && job.recovery === "review" &&
      (job.phase === "submit" || job.errorDetails?.category === "submission_unknown");
  };
  const videoSubmissionNotSent = (r: WorkshopRun) => {
    if (r.kind !== "video" || r.status !== "failed") return false;
    if (r.error === "workshop_video_not_sent") return true;
    const job = r.jobId ? client.snapshot?.jobs.find((item) => item.id === r.jobId) : undefined;
    return job?.recovery === "submit" && !job.externalTaskId &&
      job.errorDetails?.providerCode === "submission_not_sent";
  };
  const videoReferenceImageRejected = (r: WorkshopRun) => {
    if (r.kind !== "video" || r.status !== "failed") return false;
    if (r.error === "workshop_video_image_moderation") return true;
    const job = r.jobId ? client.snapshot?.jobs.find((item) => item.id === r.jobId) : undefined;
    return job?.status === "failed" &&
      job.errorDetails?.providerCode === arkImageCopyrightCode;
  };
  const keyframeConnectionFailed = (() => {
    if (candidate?.error !== "workshop_keyframe_failed" || !data) return false;
    const latestAtTime = new Map<number, WorkshopRun>();
    for (const run of data.runs) {
      if (run.keyframeParentId === candidate.id && run.previewTime != null)
        latestAtTime.set(run.previewTime, run);
    }
    return Array.from(latestAtTime.values()).some((run) =>
      run.status === "failed" && !!run.jobId && client.snapshot?.jobs.some((job) =>
        job.id === run.jobId && job.errorDetails?.providerCode === "submission_not_sent",
      ),
    );
  })();
  const failureLabel = (r: WorkshopRun) => {
    if (bindingWarning(r)) return t("workshop.status.binding_warning");
    if (videoReferenceImageRejected(r)) return t("workshop.failed.videoReferenceImageRejected");
    if (submissionUnknown(r)) return t("workshop.failed.submissionUnknown");
    if (videoSubmissionNotSent(r)) return t("workshop.failed.videoSubmissionNotSent");
    if (incompleteAnalysis(r)) return t("workshop.failed.analysisIncomplete");
    if (r.error === "workshop_analysis_timeout") return t("workshop.failed.analysisTimeout");
    if (r.error === "workshop_analysis")
      return t("workshop.failed.analysisAnchor");
    if (r.error === "workshop_duration") return t("workshop.failed.duration");
    if (r.error === "workshop_reference_frame") return t("workshop.failed.referenceFrame");
    if (keyframePromptFailed(r)) return t("workshop.keyframePromptFailed");
    if (keyframePaused(r)) return t(keyframeConnectionFailed ? "workshop.keyframeConnectionFailed" : "workshop.keyframePaused");
    if (r.error === "workshop_prompt_write" || r.error === "workshop_prompt_harness") return t("workshop.failed.promptWrite");
    if (r.error === "workshop_interrupted")
      return t("workshop.failed.interrupted");
    if (r.error === "workshop_storage_busy") return t("workshop.failed.storageBusy");
    if (r.status === "cancelled") return t("workshop.failed.cancelled");
    if (r.error?.startsWith("workshop_analysis_"))
      return t("workshop.failed.analysis");
    if (r.error === "workshop_service")
      return r.analysis || r.prompt
        ? t(r.kind === "frame" ? "workshop.failed.imageGeneration" : "workshop.failed.generation")
        : t("workshop.failed.analysis");
    if (r.error)
      return t(r.kind === "frame" ? "workshop.failed.imageGeneration" : "workshop.failed.generation");
    return status(r);
  };
  const resumable = (r?: WorkshopRun) =>
    !!r &&
    !submissionUnknown(r) &&
    r.error !== "workshop_image_moderation" &&
    r.error !== "workshop_image_reference" &&
    r.error !== "workshop_image_geometry" &&
    (incompleteAnalysis(r) || [
      "queued",
      "analyzing",
      "failed",
      "binding_warning",
      "interrupted",
      "generating",
      "restoring",
      "cancelled",
    ].includes(r.status));
  const resumeRun = (r: WorkshopRun, skipFailedKeyframes = false) => {
    if (executing.current) return;
    if (r.kind === "video") setPendingResumeRunId(r.id);
    void execute(async () => {
      await action("resume", { runId: r.id, skipFailedKeyframes });
      if (r.kind === "video") rememberPreviews({ [r.segmentId]: r.id });
    }).finally(() => {
      if (r.kind === "video") setPendingResumeRunId(undefined);
    });
  };
  const cancelThumbPreview = () => {
    window.clearTimeout(thumbPreviewTimer.current);
    setThumbPreview(undefined);
  };
  const scheduleThumbPreview = (
    element: HTMLElement,
    assetId: string,
    alt: string,
  ) => {
    window.clearTimeout(thumbPreviewTimer.current);
    const src = thumbs[assetId] ?? urls[assetId];
    if (!src) return;
    const anchor = element.getBoundingClientRect();
    thumbPreviewTimer.current = window.setTimeout(
      () => setThumbPreview({ src, alt, anchor }),
      800,
    );
  };
  useEffect(() => {
    if (!thumbPreview) return;
    const hide = () => cancelThumbPreview();
    window.addEventListener("scroll", hide, true);
    window.addEventListener("pointerdown", hide, true);
    return () => {
      window.removeEventListener("scroll", hide, true);
      window.removeEventListener("pointerdown", hide, true);
    };
  }, [thumbPreview]);
  useEffect(() => () => window.clearTimeout(thumbPreviewTimer.current), []);
  const analysisModels = models.filter(
    (m) => m.kind === "agent" && m.inputModalities?.includes("image"),
  );
  const videoModels = models.filter(
    (m) =>
      m.kind === "video" &&
      m.inputRules.videoModes.includes("reference") &&
      m.inputRules.maxVideos > 0,
  );
  const draftSettings = autosave.drafts.settings;
  const followHarness = draftSettings.followHarnessModel ?? data?.followHarnessModel;
  const currentVideoModel = videoModels.find(
    (m) => m.id === (draftSettings.videoModelId === undefined ? data?.videoModelId : draftSettings.videoModelId),
  );
  const arkAssetsPanel = segment && currentVideoModel?.protocol === "volcengine" &&
    ["seedance-2.0", "seedance-2.5"].includes(currentVideoModel.inputRules.profile);
  const arkCharacterImages = arkAssetsPanel ? Array.from(new Map(
    data?.characters.filter((c) => segment.bindings.some((b) => b.characterId === c.id))
      .flatMap((c) => c.images.map((image, index) => [image.assetId, { character: c.name, index }] as const)),
  )) : [];
  const initializedModels = useRef(false);
  useEffect(() => {
    if (!doc || modelsLoading || busy || initializedModels.current) return;
    initializedModels.current = true;
    const analysis = analysisModels.find((m) => m.id === preferredModels.agent) ?? analysisModels[0];
    const video = resolveGenerationModel({}, "video", videoModels, preferredModels);
    const image = resolveGenerationModel({}, "image", models, preferredModels);
    const defaults = {
      analysisModelId: analysis?.id,
      videoModelId: video.status === "default" ? video.modelConfigId : undefined,
      imageModelId: image.status === "default" ? image.modelConfigId : undefined,
    };
    if (!Object.entries(defaults).some(([field, id]) => id && !doc.data[field as keyof typeof defaults])) return;
    void execute(() => save((current) => ({
      analysisModelId: current.analysisModelId ?? defaults.analysisModelId ?? null,
      videoModelId: current.videoModelId ?? defaults.videoModelId ?? null,
      imageModelId: current.imageModelId ?? defaults.imageModelId ?? null,
    })));
  }, [doc, modelsLoading, busy, models, preferredModels]);
  const detectScenes = () => void execute(async () => {
    const durations = currentVideoModel?.inputRules.videoCapabilities?.outputs.flatMap((output) => output.durations);
    const message = currentVideoModel && durations?.length
      ? t("workshop.confirmDetectLimit", { model: currentVideoModel.modelId, seconds: Math.min(15, Math.max(...durations)) })
      : t("workshop.confirmDetectWithoutLimit");
    if (!(await confirmWorkshop("detect", message))) return;
    setDetecting(true);
    try {
      await action("detect", { threshold });
    } finally {
      setDetecting(false);
    }
  });
  const batchCount = useMemo(() => data?.segments.filter(batchEligible).length ?? 0, [data?.segments]);
  const generationButton = (mode: "current" | "batch") => {
    const current = mode === "current";
    const running = runningMode === mode;
    const enabled = current ? segment?.bindings.length && segment.intent !== "keep" : batchCount;
    const label = running
      ? t(current ? "workshop.cancelCurrent" : "workshop.cancelBatch")
      : current ? t("workshop.generate") : t("workshop.generateAll", { count: batchCount });
    return (
      <TooltipButton
        aria-label={label}
        label={running ? label : t(current ? "workshop.tip.generate" : "workshop.tip.generateAll")}
        className="cw-domain-primary"
        disabled={running ? cancelling : busy || generating || !!promptTask || !enabled}
        onClick={() => running ? void cancelGeneration() : startGeneration(mode)}
      >
        {running && cancelling ? t("workshop.cancelling") : label}
      </TooltipButton>
    );
  };
  const expandButton = (panel: "rules" | "analysis" | "prompt", label: string) => (
    <TooltipButton
      className="cw-ws-expand"
      aria-label={label}
      label={label}
      disabled={panel === "rules" && !segment}
      onClick={(event) => {
        if (panel !== "rules") event.preventDefault();
        setExpanded(panel);
      }}
    >
      <CanvasIcon name="expand" size={14} />
    </TooltipButton>
  );

  const replacementScope = data?.replacementScope ?? "whole";
  const promptKey = `${segment?.id}:${locale}:${replacementScope}`;
  const attempt = promptAttempts[promptKey];
  const attemptSucceeded = attempt && runIndex.byId.get(attempt.id)?.status === "succeeded";
  const nextPromptLanguage = attempt
    ? attemptSucceeded
      ? attempt.language === "en"
        ? "zh"
        : "en"
      : attempt.language
    : locale === "zh-CN"
      ? "en"
      : "zh";
  const promptActionLabel = t(
    nextPromptLanguage === "en"
      ? "workshop.generateEnglishPrompt"
      : "workshop.generateChinesePrompt",
  );
  const promptLanguageButton = (
    <TooltipButton
      className="cw-ws-prompt-action"
      aria-label={promptActionLabel}
      label={t("workshop.tip.preparePrompt")}
      disabled={busy || !!promptTask || !segment?.bindings.length}
      onClick={(e) => {
        e.preventDefault();
        if (!segment) return;
        void execute(async () => {
          const id = crypto.randomUUID();
          await action(
            "prompt",
            { segmentId: segment.id, language: nextPromptLanguage, useKeyframePreviews },
            id,
          );
          setPromptAttempts((prev) => ({
            ...prev,
            [promptKey]: { id, language: nextPromptLanguage },
          }));
          autosave.clearPrompt(segment.id);
        });
      }}
    >
      {promptTask ? status(promptTask) : promptActionLabel}
    </TooltipButton>
  );
  const promptLockLabel = t(promptLocked ? "workshop.unlockPrompt" : "workshop.lockPrompt");
  const promptLockButton = (
    <TooltipButton
      className="cw-ws-prompt-lock"
      aria-label={promptLockLabel}
      aria-pressed={promptLocked}
      aria-busy={displayedEdit?.promptLocked !== undefined}
      label={t(promptLocked ? "workshop.unlockPrompt" : "workshop.tip.lockPrompt")}
      disabled={busy || !segment}
      onClick={(e) => {
        e.preventDefault();
        editSegment(() => ({ promptLocked: !promptLocked }));
      }}
    >
      <CanvasIcon name={promptLocked ? "lock" : "unlock"} size={14} />
    </TooltipButton>
  );

  return (
    <TooltipProvider delay={300}>
      <EditorModal
        title={t("workshop.title")}
        subtitle={t("workshop.subtitle")}
        headerActions={data && (
          <div className="cw-ws-exports">
            {(["download", "export", "exportTimeline"] as const).map((name) => (
              <TooltipButton
                key={name}
                aria-label={t(`workshop.${name}`)}
                label={t(`workshop.tip.${name}`)}
                disabled={busy || generating || !data.segments.length}
                onClick={() => void execute(
                  name === "export" ? exportVideo : name === "download" ? download : () => action(name),
                )}
              >
                {t(`workshop.${name}`)}
              </TooltipButton>
            ))}
          </div>
        )}
        onClose={() => void execute(async () => onClose())}
        hideFooter
        maximizable
        className="cw-character-workshop cw-editing-theme"
        error={error || Object.values(mediaErrors)[0]}
      >
        {!data ? (
          <p>{t("workshop.loading")}</p>
        ) : (
          <>
            <input
              hidden
              ref={videoFile}
              type="file"
              accept="video/*"
              aria-label={t("workshop.replaceSource")}
              onChange={(e) => {
                void upload(e.target.files, "video");
                e.target.value = "";
              }}
            />
            <div className="cw-ws-main">
              <aside className="cw-ws-characters">
                <h3>{t("workshop.characters")}</h3>
                <TooltipButton
                  aria-label={t("workshop.addCharacter")}
                  label={t("workshop.tip.addCharacter")}
                  disabled={busy}
                  onClick={() => setLibraryTarget("new-character")}
                >
                  {t("workshop.addCharacter")}
                </TooltipButton>
                {data.characters.map((c) => (
                  <article
                    key={c.id}
                    className={chosen?.id === c.id ? "is-active" : ""}
                    draggable={dragCard === c.id}
                    onPointerOver={(e) => {
                      const target = e.target as HTMLElement;
                      setDragCard(
                        target.closest(
                          ".cw-ws-thumbs, input, .cw-ws-card-actions, .cw-ws-card-close",
                        )
                          ? ""
                          : c.id,
                      );
                    }}
                    onPointerLeave={() =>
                      setDragCard((value) => (value === c.id ? "" : value))
                    }
                    onDragStart={(e) => {
                      if (dragCard !== c.id) {
                        e.preventDefault();
                        return;
                      }
                      e.dataTransfer.setData(
                        "application/opendirector-character",
                        c.id,
                      );
                      e.dataTransfer.effectAllowed = "copy";
                    }}
                    onDragEnd={() => setDragCard("")}
                    onClick={() => setCharacterId(c.id)}
                  >
                    <img
                      src={thumbs[c.mainImageId] ?? urls[c.mainImageId]}
                      alt={c.name}
                      draggable={false}
                    />
                    <input
                      aria-label={t("workshop.characterName")}
                      defaultValue={c.name}
                      key={c.name}
                      onBlur={(e) => {
                        const name = e.target.value;
                        if (name.trim() && name !== c.name)
                          void execute(() => editCharacter(c.id, (current) =>
                            current.name === c.name || current.name === name
                              ? { ...current, name }
                              : characterConflict()));
                      }}
                    />
                    <WorkshopThumbStrip>
                      {c.images.map((a) => (
                        <div
                          key={a.assetId}
                          className={`cw-ws-thumb${a.assetId === c.mainImageId ? " is-main" : ""}`}
                        >
                          <button
                            type="button"
                            title={t("workshop.primary")}
                            aria-label={t("workshop.primary")}
                            aria-pressed={a.assetId === c.mainImageId}
                            onPointerEnter={(event) =>
                              scheduleThumbPreview(
                                event.currentTarget,
                                a.assetId,
                                c.name,
                              )
                            }
                            onPointerLeave={cancelThumbPreview}
                            onFocus={(event) =>
                              scheduleThumbPreview(
                                event.currentTarget,
                                a.assetId,
                                c.name,
                              )
                            }
                            onBlur={cancelThumbPreview}
                            onClick={() =>
                              void execute(() => editCharacter(c.id, (current) =>
                                (current.mainImageId === c.mainImageId || current.mainImageId === a.assetId) &&
                                current.images.some((image) => image.assetId === a.assetId)
                                  ? { ...current, mainImageId: a.assetId }
                                  : characterConflict()))
                            }
                          >
                            <img src={thumbs[a.assetId] ?? urls[a.assetId]} alt="" />
                          </button>
                          {c.images.length > 1 && (
                            <button
                              type="button"
                              className="cw-ws-thumb-delete"
                              title={t("workshop.removeImage")}
                              aria-label={t("workshop.removeImage")}
                              disabled={busy}
                              onClick={(event) => {
                                event.stopPropagation();
                                removeCharacterImage(c, a.assetId);
                              }}
                            >
                              <CanvasIcon name="close" size={7} />
                            </button>
                          )}
                        </div>
                      ))}
                      {(pendingImages[c.id] ?? [])
                        .filter(
                          (entry) =>
                            !entry.assetId ||
                            !c.images.some((a) => a.assetId === entry.assetId),
                        )
                        .map((entry) => (
                          <div
                            key={entry.id}
                            className={`cw-ws-thumb is-pending${entry.url ? " has-preview" : ""}`}
                            aria-hidden="true"
                          >
                            {entry.url ? (
                              <img src={entry.url} alt="" />
                            ) : (
                              <span className="cw-ws-thumb-spinner" />
                            )}
                          </div>
                        ))}
                    </WorkshopThumbStrip>
                    <div className="cw-ws-card-actions">
                      <TooltipButton
                        className="cw-ws-overlay-button"
                        aria-label={t("workshop.addFromLibrary")}
                        label={t("workshop.addFromLibrary")}
                        disabled={busy}
                        onClick={() => setLibraryTarget(c.id)}
                      >
                        <CanvasIcon name="plus" size={13} />
                      </TooltipButton>
                      <TooltipButton
                        className="cw-ws-overlay-button"
                        aria-label={t("workshop.uploadViews")}
                        label={t("workshop.uploadViews")}
                        disabled={busy}
                        onClick={() =>
                          document
                            .getElementById(`workshop-views-${c.id}`)
                            ?.click()
                        }
                      >
                        <CanvasIcon name="upload" size={13} />
                      </TooltipButton>
                      <input
                        hidden
                        id={`workshop-views-${c.id}`}
                        type="file"
                        multiple
                        accept="image/*"
                        onChange={(e) =>
                          void upload(e.target.files, "image", c.id)
                        }
                      />
                    </div>
                    <TooltipButton
                      className="cw-ws-overlay-button cw-ws-card-close"
                      aria-label={t("workshop.removeCharacter")}
                      label={t("workshop.removeCharacter")}
                      disabled={busy}
                      onClick={(event) => {
                        event.stopPropagation();
                        removeCharacter(c, data.segments);
                      }}
                    >
                      <CanvasIcon name="close" size={13} />
                    </TooltipButton>
                  </article>
                ))}
              </aside>
              <section className="cw-ws-player">
                <header>
                  <h3>{t("workshop.source")}</h3>
                </header>
                <div
                  ref={surface}
                  className={`cw-ws-surface ${selecting ? "is-selecting" : ""}`}
                  onContextMenu={(e) => {
                    if (!selecting) return;
                    e.preventDefault();
                    e.stopPropagation();
                    if (!start.current) setSelecting(false);
                  }}
                >
                  <TooltipButton
                    className="cw-ws-select-icon"
                    aria-label={t("workshop.selectPerson")}
                    label={t("workshop.tip.selectPerson")}
                    aria-pressed={selecting}
                    disabled={busy || !segment || !data.source}
                    onClick={() => startSelection()}
                  >
                    <CanvasIcon name="selectPerson" size={20} />
                  </TooltipButton>
                  {data.source && (
                    <>
                      <TooltipButton
                        className="cw-ws-replace-source cw-ws-replace-from-library"
                        aria-label={t("workshop.replaceFromLibrary")}
                        label={t("workshop.tip.replaceFromLibrary")}
                        disabled={busy || modelsLoading}
                        onClick={() => setLibraryTarget("source")}
                      >
                        <CanvasIcon name="rail-folder" size={17} />
                      </TooltipButton>
                      <TooltipButton
                        className="cw-ws-replace-source"
                        aria-label={t("workshop.replaceFromLocal")}
                        label={t("workshop.tip.replaceFromLocal")}
                        disabled={busy || modelsLoading}
                        onClick={() => videoFile.current?.click()}
                      >
                        <CanvasIcon name="upload" size={17} />
                      </TooltipButton>
                    </>
                  )}
                  {data.source ? (
                    <video
                      ref={video}
                      src={urls[data.source.assetId]}
                      aria-label={t("workshop.source")}
                      controls={false}
                      playsInline
                      preload="metadata"
                      onLoadedMetadata={(e) => {
                        const { duration } = e.currentTarget;
                        if (sourceAssetId && Number.isFinite(duration) && duration > 0)
                          setLoadedSource({ assetId: sourceAssetId, duration });
                        const pending = requestedSeek.current;
                        if (pending == null) return;
                        if (Math.abs(e.currentTarget.currentTime - pending) > 1e-6)
                          e.currentTarget.currentTime = pending;
                        else requestedSeek.current = null;
                      }}
                      onTimeUpdate={(e) => {
                        const player = e.currentTarget;
                        if (player.paused || player.seeking) updatePlayback(player);
                        else if (playbackSegmentId.current === segment?.id)
                          syncResult(player.currentTime, 0.12);
                      }}
                      onEnded={(e) => { if (e.currentTarget.ended) updatePlayback(e.currentTarget); }}
                      onPlay={(e) => {
                        if (selecting) {
                          e.currentTarget.pause();
                          return;
                        }
                        const start = requestedSeek.current ?? e.currentTarget.currentTime;
                        const playing = data.segments.find((s) => start >= s.start && start < s.end);
                        if (playing && playing.id !== segment?.id) chooseSegment(playing.id);
                        playbackSegmentId.current = playing?.id ?? data.segments.at(-1)?.id;
                        if (playing?.id === segment?.id && result.current) {
                          syncResult(start);
                          void result.current.play().catch(() => {});
                        }
                      }}
                      onPause={(e) => {
                        result.current?.pause();
                          if (requestedSeek.current == null && !e.currentTarget.ended)
                          updatePlayback(e.currentTarget);
                      }}
                      onSeeked={(e) => {
                        requestedSeek.current = null;
                        updatePlayback(e.currentTarget);
                      }}
                    />
                  ) : (
                    <div className="cw-ws-empty-source">
                      <button
                        disabled={busy || modelsLoading}
                        onClick={() => setLibraryTarget("source")}
                      >
                        <CanvasIcon name="rail-folder" size={18} />
                        {t("workshop.addFromLibrary")}
                      </button>
                      <button
                        disabled={busy || modelsLoading}
                        onClick={() => videoFile.current?.click()}
                      >
                        <CanvasIcon name="upload" size={18} />
                        {t("workshop.localUpload")}
                      </button>
                    </div>
                  )}
                  {data.source && !selecting && (
                    <WorkshopVideoControls
                      video={video}
                      assetKey={data.source.assetId}
                      fps={data.fps}
                      onSeek={seek}
                    />
                  )}
                  <div
                    className="cw-ws-boxes"
                    style={{
                      left: bounds.left,
                      top: bounds.top,
                      width: bounds.width,
                      height: bounds.height,
                    }}
                  >
                    {displayedBindings?.flatMap((binding) =>
                      binding.anchors
                        .filter(
                          (anchor) =>
                            Math.abs(anchor.decodedTime - time) <=
                            0.5 / data.fps,
                        )
                        .map((anchor) => (
                          <WorkshopSelectionBox
                            key={anchor.id}
                            box={anchor}
                            bounds={bounds}
                            characters={data.characters}
                            characterId={binding.characterId}
                            label={binding.label}
                            name={bindingName(binding)}
                            color={selectionColor(
                              bindingColorIndex(binding.label),
                            )}
                            disabled={busy}
                            assigning={assigningBoxIds.includes(anchor.id)}
                            raised={anchor.id === raisedBoxId}
                            onRaise={() => setRaisedBoxId(anchor.id)}
                            onAssign={(id) => assignBinding(binding.id, id)}
                            onName={(name) => nameAnchor(anchor.id, binding.label, name)}
                            onResize={(next) => resizeAnchor(anchor.id, next)}
                            onClose={() => closeAnchor(binding.id, anchor.id)}
                          />
                        )),
                    )}
                    {frameSelections.map(({ pending, color }) => (
                      <WorkshopSelectionBox
                        key={pending.id}
                        box={pending.box}
                        bounds={bounds}
                        characters={data.characters}
                        name={pending.name ?? defaultSourceName(pending.label)}
                        color={color}
                        disabled={busy}
                        assigning={assigningBoxIds.includes(pending.id)}
                        raised={pending.id === raisedBoxId}
                        onRaise={() => setRaisedBoxId(pending.id)}
                        onAssign={(id) => assignPending(pending, id)}
                        onName={(name) => namePending(pending, name)}
                        onResize={(next) =>
                          setPendingSelections((current) =>
                            current.map((entry) =>
                              entry.id === pending.id
                                ? { ...entry, box: next }
                                : entry,
                            ),
                          )
                        }
                        onClose={() => removePending(pending.id)}
                      />
                    ))}
                    {box && (
                      <div
                        className="cw-ws-box draft is-drawing"
                        style={{
                          left: `${box.x * 100}%`,
                          top: `${box.y * 100}%`,
                          width: `${box.width * 100}%`,
                          height: `${box.height * 100}%`,
                          borderColor: drawingColor,
                        }}
                      />
                    )}
                  </div>
                  {selecting && (
                    <div
                      className="cw-ws-selection-layer"
                      onPointerDown={pointerDown}
                      onPointerMove={pointerMove}
                      onPointerUp={pointerUp}
                      onClick={(e) => {
                        e.preventDefault();
                        e.stopPropagation();
                      }}
                      onLostPointerCapture={(e) => {
                        if (start.current?.pointerId === e.pointerId) {
                          start.current = undefined;
                          setBox(undefined);
                        }
                      }}
                    >
                      <span role="status">{t("workshop.selectionHint")}</span>
                    </div>
                  )}
                </div>
              </section>
              <section className="cw-ws-player">
                <header>
                  <h3>{t("workshop.result")}</h3>
                  <div className="cw-ws-result-controls">
                    {candidates.length > 0 ? (
                      <WorkshopCandidateMenu
                        candidates={candidates}
                        status={status}
                        value={candidate?.id ?? ""}
                        disabled={busy}
                        onSelect={selectPreview}
                        onDelete={(id) => deleteCandidate(id)}
                      />
                    ) : (
                      <span>{t("workshop.noCandidate")}</span>
                    )}
                    {candidate?.error && !showGenerationProgress && (!resultAsset || bindingWarning(candidate)) && (
                      <span className={`cw-ws-result-state${bindingWarning(candidate) ? " is-warning" : ""}`}>{failureLabel(candidate)}</span>
                    )}
                    <div className="cw-ws-transport">
                      {!generating && candidate?.kind === "video" && !candidate.candidateHidden &&
                        candidate.status === "succeeded" && (
                          <button
                            disabled={
                              busy ||
                              candidate?.kind !== "video" ||
                              candidate.status !== "succeeded"
                            }
                            onClick={() => {
                              if (segment?.adoptedRunId !== candidate.id)
                                placeCandidate("adopt", segment!.id, candidate.id);
                            }}
                          >
                            {segment?.adoptedRunId === candidate?.id
                              ? t("workshop.adopted")
                              : t("workshop.adopt")}
                          </button>
                        )}
                      {candidate?.jobId && active(candidate) && (
                        <button
                          disabled={busy}
                          onClick={() =>
                            void execute(async () => {
                              await action("cancel", { runId: candidate.id });
                            })
                          }
                        >
                          {t("workshop.cancel")}
                        </button>
                      )}
                    </div>
                  </div>
                </header>
                <div className="cw-ws-surface">
                  {candidate && (
                    <TooltipButton
                      className="cw-ws-delete-candidate"
                      aria-label={t("workshop.deleteCandidate")}
                      aria-busy={deletingCandidateId === candidate.id}
                      label={t("workshop.deleteCandidate")}
                      disabled={busy}
                      onClick={() => deleteCandidate(candidate.id)}
                    >
                      {deletingCandidateId === candidate.id
                        ? <span className="cw-ws-thumb-spinner" aria-hidden="true" />
                        : <CanvasIcon name="trash" size={15} />}
                    </TooltipButton>
                  )}
                  {resultAsset && !bindingWarning(candidate) && !keyframePaused(candidate) ? (
                      <video
                        key={resultKey}
                        ref={result}
                        src={urls[resultAsset.assetId]}
                        muted
                        playsInline
                        controls={false}
                        preload="metadata"
                        onLoadedMetadata={() => {
                          syncResult(visualTime.current, 1e-6);
                          if (video.current && !video.current.paused)
                            void result.current?.play().catch(() => {});
                        }}
                        onPlay={() => {
                          if (video.current?.paused)
                            void video.current.play().catch(() => {});
                        }}
                        onSeeked={() => {
                          if (video.current?.paused) syncResult(visualTime.current, 1e-6);
                        }}
                      />
                  ) : !showGenerationProgress ? (
                    candidate &&
                    (candidate.error || candidate.status === "cancelled" || submissionUnknown(candidate) || videoReferenceImageRejected(candidate)) ? (
                      <div className={`cw-ws-result-error${bindingWarning(candidate) ? " is-warning" : ""}`} role={bindingWarning(candidate) ? "status" : "alert"}>
                        <strong>{failureLabel(candidate)}</strong>
                        <p>
                          {bindingWarning(candidate) ? t("workshop.bindingWarningDescription") : videoReferenceImageRejected(candidate)
                            ? t("workshop.error.workshop_video_image_moderation") : submissionUnknown(candidate)
                            ? t("workshop.error.workshop_submission_unknown") : videoSubmissionNotSent(candidate)
                            ? t("workshop.error.workshop_video_not_sent") : incompleteAnalysis(candidate)
                            ? t("workshop.error.workshop_analysis_incomplete") : keyframeConnectionFailed
                            ? t("workshop.error.keyframeConnectionFailed") : keyframePromptFailed(candidate)
                            ? t("workshop.error.workshop_keyframe_prompt_write") : candidate.error
                            ? t(`workshop.error.${candidate.kind === "frame" && candidate.error === "workshop_generation" ? "workshop_image_generation" : candidate.error}` as MessageKey)
                            : t("workshop.error.workshop_cancelled")}
                        </p>
                        {videoReferenceImageRejected(candidate) && (
                          <p className="cw-ws-provider-error-code">
                            {t("workshop.error.providerCode")} <code>{arkImageCopyrightCode}</code>
                          </p>
                        )}
                        {submissionUnknown(candidate) && (
                          <button type="button" disabled={busy || generating} onClick={() => startGeneration("current")}>
                            {t("workshop.retrySubmission")}
                          </button>
                        )}
                        {resumable(candidate) && (
                          <button
                            type="button"
                            disabled={busy || (incompleteAnalysis(candidate) && generating)}
                            title={t("workshop.tip.resume")}
                            onClick={() => resumeRun(candidate)}
                          >
                            {t(keyframePaused(candidate) ? "workshop.retryKeyframes" : "workshop.resume")}
                          </button>
                        )}
                        {keyframePaused(candidate) && (
                          <button type="button" disabled={busy} onClick={() => resumeRun(candidate, true)}>
                            {t("workshop.continueWithKeyframes")}
                          </button>
                        )}
                      </div>
                    ) : (
                      <div className="cw-ws-result-hint">
                        <p>
                          {t("workshop.resultHint")}
                          <br />
                          {t("workshop.keyframeResultHint")}
                        </p>
                        {segment && segment.intent !== "keep" && !segment.bindings.length && (
                          <>
                            <p>{t("workshop.keepHint")}</p>
                            <TooltipButton
                              aria-label={t("workshop.keep")}
                              label={t("workshop.tip.keep")}
                              disabled={busy || generating}
                              onClick={() => trackEdit("keep", [segment.id])}
                            >
                              {t("workshop.keep")}
                            </TooltipButton>
                          </>
                        )}
                      </div>
                    )
                  ) : null}
                  {showGenerationProgress && (
                    <div
                      className={`cw-ws-generation-progress${stageRun?.useKeyframePreviews ? " is-keyframe-reference" : ""}`}
                      role="status"
                      aria-live="polite"
                    >
                      <div className="cw-ws-tick-spinner" aria-hidden="true" />
                      <span>
                        {awaitingResume
                          ? t("workshop.resuming")
                          : cancelling
                          ? t("workshop.cancelling")
                          : keyframeProgressTime != null
                            ? t("workshop.generatingKeyframeAt", { time: clock(keyframeProgressTime) })
                          : preparingKeyframes && stageRun?.status === "analyzing" && stageRun.prompt
                            ? t("workshop.writingKeyframePrompt")
                          : preparingKeyframes && stageRun?.analysis
                            ? t("workshop.addingKeyframeReference")
                          : stageRun
                            ? status(stageRun)
                            : t("workshop.preparing")}
                      </span>
                    </div>
                  )}
                  {visibleKeyframes.length > 0 && (
                    <div className="cw-ws-keyframe-strip">
                      <div className="cw-ws-keyframe-list">
                        {visibleKeyframes.map(([time, run]) => {
                          const assetId = run.result!.assetId;
                          return (
                            <WorkshopKeyframePreview
                              key={run.id}
                              thumbnail={thumbs[assetId]}
                              label={t("workshop.framePreviewAt", { time: clock(time) })}
                              busy={busy || preparingKeyframes || !!frameTask}
                              canRegenerate={!!data.imageModelId}
                              onDelete={() => deleteKeyframe(run)}
                              onRegenerate={() => regenerateFrame(run)}
                              onOpen={() => {
                                if (!data.publishedPreviews?.some((asset) => asset.assetId === assetId))
                                  void action("publishPreview", { runId: run.id })
                                    .catch((failure) => setError(errorMessage(failure)));
                                return client.mediaUrl(assetId);
                              }}
                            />
                          );
                        })}
                      </div>
                      {failedFrame && visibleKeyframes.some(([at]) => at === failedFrame.previewTime) && (
                        <div className="cw-ws-keyframe-hint" role="status">
                          {t("workshop.keyframeRetryFailed", { time: clock(failedFrame.previewTime ?? 0) })}
                        </div>
                      )}
                    </div>
                  )}
                  {resultAsset && !bindingWarning(candidate) && !keyframePaused(candidate) && (
                    <WorkshopVideoControls
                      video={result}
                      assetKey={resultKey}
                      fps={data.fps}
                      onPause={() => video.current?.pause()}
                      onSeek={(value) => seek(Math.max(resultStart, Math.min(resultEnd, resultOffset + value)))}
                    />
                  )}
                </div>
              </section>
            </div>

            <div className="cw-ws-toolbar">
              <div className="cw-ws-imports">
                <TooltipButton
                  aria-label={t("workshop.detect")}
                  label={t("workshop.tip.detect")}
                  disabled={busy || generating || modelsLoading || !data.source}
                  aria-busy={detecting}
                  onClick={detectScenes}
                >
                  {detecting ? t("workshop.detecting") : t("workshop.detect")}
                </TooltipButton>
                <label title={t("workshop.tip.sensitivity")}>
                  {t("workshop.sensitivity")}
                  <input
                    disabled={busy || generating}
                    aria-label={t("workshop.sensitivity")}
                    type="number"
                    min="1"
                    max="10"
                    step="0.5"
                    value={threshold}
                    onChange={(e) => setThreshold(Number(e.target.value))}
                  />
                </label>
                <div
                  className="cw-ws-track-tool-slot"
                  ref={setTrackToolsHost}
                />
              </div>
              <div className="cw-ws-actions">
                <TooltipRegion
                  className="cw-ws-replacement-scope"
                  label={t("workshop.tip.replacementScope")}
                >
                  <span>{t("workshop.replacementScope")}</span>
                  <select
                    aria-label={t("workshop.replacementScope")}
                    value={replacementScope}
                    disabled={busy || generating || !!promptTask}
                    onChange={(e) => {
                      const scope = e.currentTarget
                        .value as typeof replacementScope;
                      void execute(async () => {
                        await save({ replacementScope: scope });
                      });
                    }}
                  >
                    <option value="whole">
                      {t("workshop.replacementScope.whole")}
                    </option>
                    <option value="head">
                      {t("workshop.replacementScope.head")}
                    </option>
                    <option value="face">
                      {t("workshop.replacementScope.face")}
                    </option>
                  </select>
                </TooltipRegion>
                <TooltipRegion className="cw-ws-keyframe-control" label={t("workshop.tip.useKeyframePreviews")}>
                  <label className="cw-ws-keyframe-option">
                    <input
                      type="checkbox"
                      checked={useKeyframePreviews}
                      disabled={busy || generating}
                      onChange={(event) => {
                        const checked = event.target.checked;
                        setUseKeyframePreviews(checked);
                        savePreference(keyframePreference, String(checked));
                      }}
                    />
                    {t("workshop.useKeyframePreviews")}
                  </label>
                </TooltipRegion>
                {generationButton("current")}
                {generationButton("batch")}
                {rendering && (
                  <span className="cw-ws-render-hint" role="status">{t("workshop.browserRenderHint")}</span>
                )}
              </div>
            </div>
            <CharacterWorkshopTimeline
              data={data}
              runIndex={runIndex}
              mediaDuration={timelineDuration}
              clockRef={timelineClock}
              onSelect={chooseSegment}
              onSeek={(value) => {
                video.current?.pause();
                result.current?.pause();
                seek(value);
              }}
              status={status}
              busy={busy || generating}
              onEdit={trackEdit}
              onCandidate={placeCandidate}
              onAdoptMany={adoptSelected}
              onHistory={historyStep}
              onAnchor={goToAnchor}
              onDeleteAnchor={deleteAnchor}
              activeAnchorId={activeAnchorId}
              toolbarHost={trackToolsHost}
            />
            <div className="cw-ws-binding-bar">
              <div className="cw-ws-bindings">
                {segment && displayedBindings?.map((binding) => {
                  const anchor =
                    binding.anchors.find((a) => a.id === activeAnchorId) ??
                    binding.anchors[0];
                  const character = data.characters.find(
                    (c) => c.id === binding.characterId,
                  )!;
                  const thumbScale = Math.max(
                    21 / (anchor.width * data.width),
                    21 / (anchor.height * data.height),
                  );
                  return (
                    <div
                      key={binding.id}
                      className={bindingId === binding.id ? "is-selected" : ""}
                      data-binding-id={binding.id}
                    >
                      <TooltipButton
                        className="cw-ws-source-person"
                        aria-label={t("workshop.goToAnchor", {
                          label: bindingName(binding),
                          time: clock(anchor.decodedTime),
                        })}
                        label={t("workshop.goToAnchor", {
                          label: bindingName(binding),
                          time: clock(anchor.decodedTime),
                        })}
                        onClick={() =>
                          goToAnchor(
                            segment.id,
                            binding.id,
                            anchor.id,
                            anchor.decodedTime,
                          )
                        }
                      >
                        <span className="cw-ws-person-crop">
                          <img
                            src={thumbs[anchor.frame.assetId]}
                            alt=""
                            style={{
                              width: data.width * thumbScale,
                              height: data.height * thumbScale,
                              left:
                                10.5 -
                                (anchor.x + anchor.width / 2) *
                                  data.width *
                                  thumbScale,
                              top:
                                10.5 -
                                (anchor.y + anchor.height / 2) *
                                  data.height *
                                  thumbScale,
                            }}
                          />
                        </span>
                        {bindingName(binding)}
                      </TooltipButton>
                      <span aria-hidden="true">→</span>
                      <label className="cw-ws-target-person">
                        <img src={thumbs[character.mainImageId] ?? urls[character.mainImageId]} alt="" />
                        <select
                          aria-label={t("workshop.bindingFor", {
                            label: bindingName(binding),
                          })}
                          value={binding.characterId}
                          disabled={busy}
                          onChange={(e) =>
                            assignBinding(binding.id, e.target.value)
                          }
                        >
                          {data.characters.map((c) => (
                            <option key={c.id} value={c.id}>
                              {c.name}
                            </option>
                          ))}
                        </select>
                      </label>
                      <TooltipButton
                        className="cw-ws-remove-binding cw-ws-expand"
                        aria-label={t("workshop.removeBinding")}
                        label={t("workshop.removeBinding")}
                        disabled={busy}
                        onClick={() => editSegment((current) => ({
                          adoptedRunId: null,
                          bindings: current.bindings.filter((b) => b.id !== binding.id),
                        }))}
                      >
                        <CanvasIcon name="close" size={14} />
                      </TooltipButton>
                    </div>
                  );
                })}
              </div>
            </div>
            <div className="cw-ws-bottom">
              <div className="cw-ws-config" aria-busy={autosave.saving}>
                {(
                  ["analysisModelId", "videoModelId", "imageModelId"] as const
                ).map((field, i) => (
                  <label key={field}>
                    {t(
                      (
                        [
                          "workshop.analysisModel",
                          "workshop.videoModel",
                          "workshop.imageModel",
                        ] as const
                      )[i],
                    )}
                    <select
                      aria-label={t(
                        (
                          [
                            "workshop.analysisModel",
                            "workshop.videoModel",
                            "workshop.imageModel",
                          ] as const
                        )[i],
                      )}
                      value={field === "analysisModelId" && followHarness ? "harness" :
                        (draftSettings[field] === undefined ? data[field] : draftSettings[field]) ?? ""}
                      title={field === "analysisModelId" && followHarness ? t("workshop.followHarnessHint") : undefined}
                      disabled={busy}
                      onChange={(e) => {
                        const value = e.target.value;
                        if (field === "analysisModelId") {
                          autosave.settings(value === "harness" ? { followHarnessModel: true } :
                            { ...(followHarness ? { followHarnessModel: false } : {}), analysisModelId: value || null });
                        } else autosave.settings({ [field]: value || null });
                      }}
                    >
                      <option value="">{t("workshop.chooseModel")}</option>
                      {field === "analysisModelId" && <option value="harness">{t("workshop.followHarness")}</option>}
                      {(i === 1
                        ? videoModels
                        : i === 0 ? analysisModels : models.filter((m) => m.kind === "image")
                      ).map((m) => (
                        <option key={m.id} value={m.id}>
                          {m.modelId}
                        </option>
                      ))}
                    </select>
                  </label>
                ))}
                <label>
                  {t("workshop.resolution")}
                  <select
                    value={draftSettings.resolution ?? data.resolution}
                    disabled={busy}
                    onChange={(e) => {
                      const value = e.target.value;
                      autosave.settings({ resolution: value });
                    }}
                  >
                    <option value="auto">{t("workshop.auto")}</option>
                    {currentVideoModel?.inputRules.videoCapabilities?.outputs.map(
                      (o) => (
                        <option key={o.resolution}>{o.resolution}</option>
                      ),
                    )}
                  </select>
                </label>
                <label className="cw-ws-rules-field">
                  {t("workshop.rules")}
                  <span className="cw-ws-rules-input">
                    <input
                      aria-label={t("workshop.rules")}
                      value={rulesValue}
                      disabled={busy || !segment}
                      maxLength={4000}
                      placeholder={t("workshop.rulesExample")}
                      onChange={(e) => segment && autosave.rules(segment.id, e.target.value)}
                      onBlur={() => void autosave.flush().catch(() => {})}
                    />
                    <span className="cw-ws-rules-actions">
                      <TooltipButton
                        type="button"
                        label={t("workshop.applyRulesToAll")}
                        aria-label={t("workshop.applyRulesToAll")}
                        disabled={busy || !segment || !rulesValue.trim() || data.segments.length < 2}
                        onClick={applyRulesToAll}
                      >
                        <CanvasIcon name="layers" size={15} />
                      </TooltipButton>
                      {expandButton("rules", t("workshop.expandRules"))}
                    </span>
                  </span>
                </label>
              </div>
              {autosave.error && (
                <p role="alert">
                  {autosave.error}{" "}
                  <button type="button" disabled={busy} onClick={() => void autosave.flush().catch(() => {})}>
                    {t("workshop.retrySave")}
                  </button>
                </p>
              )}
            </div>
            <div className="cw-ws-details cw-ws-permanent-details">
              {arkAssetsPanel && segment && doc && (
                <details className="cw-ws-text-section cw-ws-ark-assets" key={segment.id}>
                  <summary>{t("workshop.ark.title")}</summary>
                  <form onSubmit={(event) => {
                    event.preventDefault();
                    const form = new FormData(event.currentTarget);
                    const video = arkAssetId(form.get("video")) || null;
                    const images = Object.fromEntries(arkCharacterImages
                      .map(([id]) => [id, arkAssetId(form.get(id))])
                      .filter(([, id]) => id));
                    void execute(() => save((current) => ({
                      segments: current.segments.map((s) => s.id === segment.id
                        ? { ...s, arkReferences: video || Object.keys(images).length ? { video, images } : null }
                        : s),
                    })));
                  }}>
                    <p>{t("workshop.ark.instructions")}</p>
                    <button type="button" disabled={busy || !segment.bindings.length} onClick={() => void execute(async () => {
                      const revision = latest.current;
                      if (!revision) return;
                      const response = await fetch(`/api/creation/projects/${projectId}/workshops/${revision.id}/segments/${segment.id}/ark-reference`, { headers });
                      if (!response.ok) throw await responseError(response);
                      downloadWorkshopBlob(await response.blob(), "seedance-reference.mp4");
                    })}>{t("workshop.ark.download")}</button>
                    <label>
                      {t("workshop.ark.video")}
                      <input name="video" defaultValue={segment.arkReferences?.video ?? ""} pattern={arkAssetIdPattern} maxLength={136} placeholder="asset-…" />
                    </label>
                    {arkCharacterImages.map(([id, { character, index }]) => (
                      <label key={id}>
                        {t("workshop.ark.image", { character, number: index + 1 })}
                        <input name={id} defaultValue={segment.arkReferences?.images?.[id] ?? ""} pattern={arkAssetIdPattern} maxLength={136} placeholder="asset-…" />
                      </label>
                    ))}
                    <button type="submit" disabled={busy}>{t("workshop.ark.save")}</button>
                  </form>
                </details>
              )}
              <div className="cw-ws-text-panels">
                <details className="cw-ws-analysis-panel cw-ws-text-section">
                  <summary>
                    <span className="cw-ws-summary-title">
                      {t("workshop.analysisRecord")}
                    </span>
                    <small className="cw-ws-summary-help">
                      {t("workshop.analysisHelp")}
                    </small>
                    {expandButton("analysis", t("workshop.expandAnalysis"))}
                  </summary>
                  <textarea
                    readOnly
                    aria-label={t("workshop.analysisRecord")}
                    value={analysisText}
                    rows={3}
                  />
                </details>
                <details className="cw-ws-prompt-editor cw-ws-text-section">
                  <summary>
                    <span className="cw-ws-summary-title">
                      {t("workshop.prompt")}
                    </span>
                    <small className="cw-ws-summary-help">
                      {t(promptLocked ? "workshop.promptLockedHelp" : "workshop.promptHelp")}
                    </small>
                    {promptLanguageButton}
                    {promptLockButton}
                    {expandButton("prompt", t("workshop.expandPrompt"))}
                  </summary>
                  {latestPromptTask?.error && (
                    bindingWarning(latestPromptTask) ? (
                      <div className="cw-ws-result-error is-warning" role="status">
                        <strong>{status(latestPromptTask)}</strong>
                        <p>{t("workshop.bindingWarningDescription")}</p>
                        <button type="button" disabled={busy || generating || !!promptTask} onClick={() => resumeRun(latestPromptTask)}>
                          {t("workshop.resume")}
                        </button>
                      </div>
                    ) : (
                      <p role="alert">{t(`workshop.error.${latestPromptTask.error}` as MessageKey)}</p>
                    )
                  )}
                  {!followHarness && !analysisModels.length && (
                    <p className="cw-ws-manual-prompt" role="status">
                      {t("workshop.manualPromptHint")}
                    </p>
                  )}
                  <textarea
                    aria-label={t("workshop.prompt")}
                    value={promptValue}
                    disabled={busy || !!promptTask || !segment}
                    rows={3}
                    maxLength={RULE_FACTS.promptMaxLength}
                    onChange={(e) =>
                      segment && autosave.prompt(segment.id, e.target.value)
                    }
                    onBlur={() => void autosave.flush().catch(() => {})}
                  />
                </details>
              </div>
            </div>
            {libraryTarget === "source" && (
              <div
                onKeyDown={(e) => {
                  e.stopPropagation();
                  if (e.key === "Escape") {
                    e.preventDefault();
                    setLibraryTarget(undefined);
                  }
                }}
              >
                <AssetLibraryDialog
                  currentId={projectId}
                  onClose={() => setLibraryTarget(undefined)}
                  onInsert={async (items: LibraryItem[]) => {
                    if (items.some((i) => i.mediaKind !== "video"))
                      throw new Error(t("workshop.libraryKind"));
                    const files = await Promise.all(
                      items.map(
                        async (i) =>
                          new File([await itemBlob(i)], i.name, {
                            type:
                              i.metadata?.mimeType ??
                              "application/octet-stream",
                          }),
                      ),
                    );
                    const transfer = new DataTransfer();
                    files.forEach((f) => transfer.items.add(f));
                    await upload(transfer.files, "video");
                    setLibraryTarget(undefined);
                  }}
                />
              </div>
            )}
            {libraryTarget && libraryTarget !== "source" && (
              <div
                onKeyDown={(e) => {
                  e.stopPropagation();
                  if (e.key === "Escape") {
                    e.preventDefault();
                    setLibraryTarget(undefined);
                  }
                }}
              >
                <WorkshopImagePicker
                  projectId={projectId}
                  sources={canvasSources}
                  resolveRef={(nodeId) => {
                    const snapshot = client.snapshot;
                    const item = snapshot?.canvasItems.find(
                      (value) => value.id === nodeId,
                    );
                    if (!item || !("objectRef" in item.binding))
                      return undefined;
                    const ref = item.binding.objectRef;
                    if (!("assetId" in ref) || ref.kind !== "image")
                      return undefined;
                    const asset = snapshot?.assets.find(
                      (value) => value.id === ref.assetId,
                    );
                    return asset
                      ? {
                          assetId: asset.id,
                          revision: asset.revision,
                          fingerprint: asset.fingerprint,
                          kind: asset.kind,
                        }
                      : ref;
                  }}
                  onClose={() => setLibraryTarget(undefined)}
                  onPick={async (picks) => {
                    const target = libraryTarget;
                    if (target === "new-character") {
                      await execute(async () => {
                        const images: AssetRef[] = [];
                        for (const pick of picks) {
                          if (pick.ref) images.push(pick.ref);
                          else if (pick.file) images.push(await client.importBlob(pick.file, pick.file.name, "image"));
                        }
                        const unique = [...new Map(images.map((image) => [image.assetId, image])).values()];
                        if (!unique.length) return;
                        await createCharacter(picks[0]!.title.replace(/\.[^.]+$/, ""), unique);
                        setLibraryTarget(undefined);
                      });
                      return;
                    }
                    const refs = picks.flatMap((pick) =>
                      pick.ref ? [pick.ref] : [],
                    );
                    const files = picks.flatMap((pick) =>
                      pick.file ? [pick.file] : [],
                    );
                    if (refs.length) await addImageRefs(target, refs);
                    if (files.length) {
                      const transfer = new DataTransfer();
                      files.forEach((file) => transfer.items.add(file));
                      await upload(transfer.files, "image", target);
                    }
                    setLibraryTarget(undefined);
                  }}
                />
              </div>
            )}
            {expanded && (
              <WorkshopTextDialog
                title={expanded === "rules" ? t("workshop.rules") :
                  expanded === "analysis" ? t("workshop.analysisRecord") : t("workshop.prompt")}
                value={
                  expanded === "rules"
                    ? rulesValue
                    : expanded === "analysis"
                      ? analysisText
                      : promptValue
                }
                toolbar={
                  expanded === "prompt" ? promptLanguageButton : undefined
                }
                disabled={(expanded === "prompt" && (busy || !!promptTask || !segment)) || (expanded === "rules" && !segment)}
                maxLength={expanded === "rules" ? 4000 : undefined}
                placeholder={expanded === "rules" ? t("workshop.rulesExample") : undefined}
                readOnly={expanded === "analysis"}
                onChange={(text) =>
                  expanded === "rules"
                    ? segment && autosave.rules(segment.id, text)
                    : segment && autosave.prompt(segment.id, text)
                }
                onClose={() => void execute(async () => setExpanded(undefined))}
              />
            )}
          </>
        )}
      </EditorModal>
      {keyframePicker && (
        <WorkshopKeyframeReuseDialog options={keyframePicker.options} thumbnails={thumbs} formatTime={clock}
          onDone={(selected) => {
            setKeyframePicker(undefined);
            keyframePicker.resolve(selected);
          }} />
      )}
      {confirmation && (
        <EditorModal
          title={t(confirmation.kind === "detect" ? "workshop.confirmDetectTitle"
            : confirmation.kind === "retry" ? "workshop.confirmUnconfirmedTitle" : "workshop.confirmDiscardTitle")}
          subtitle=""
          className="cw-character-workshop cw-ws-confirm-dialog"
          onClose={() => finishConfirmation(false)}
          onApply={() => finishConfirmation(true)}
          applyLabel={t("common.confirm")}
        >
          <p>{confirmation.message}</p>
          {confirmation.storageKey && (
            <label>
              <input type="checkbox" checked={skipReminder} onChange={(event) => setSkipReminder(event.currentTarget.checked)} />
              {t(confirmation.kind === "detect" ? "workshop.skipDetectReminder" : "workshop.skipDiscardReminder")}
            </label>
          )}
        </EditorModal>
      )}
      {thumbPreview && (
        <WorkshopThumbPreview
          src={thumbPreview.src}
          alt={thumbPreview.alt}
          anchor={thumbPreview.anchor}
        />
      )}
    </TooltipProvider>
  );
}
