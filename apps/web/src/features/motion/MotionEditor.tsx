import { useEffect, useMemo, useRef, useState } from "react";
import { useI18n } from "../../i18n/I18nProvider.tsx";
import type { LinkedMediaResult } from "../canvas/linkedResults.ts";
import type { CanvasNode } from "../providers/model.ts";
import { displayNodeTitle } from "../canvas/nodeTitle.ts";
import { loadLocalSystemFonts } from "./localFonts.ts";
import {
  compileMotionPreviewAudioPlan,
  MotionPreviewAudioMixer,
} from "./motionAudioMixer.ts";
import {
  MOTION_PRESETS,
  copyMotion,
  defaultMotionData,
  type MotionData,
  type MotionInputData,
} from "./motionPresets.ts";
import {
  listMotionAgentModels,
  resolveMotionTextRefs,
  type MotionAgentModelOption,
  type MotionThinkingEffort,
  type ResolvedMotionTextRef,
} from "./motionGenerate.ts";
import {
  copyMotionWebDoc,
  createEmptyMotionWebDoc,
  duplicateClipInWebDoc,
  hasWebMotionContent,
  insertMediaClipInWebDoc,
  insertTextClipInWebDoc,
  mergeWebDocOverrides,
  parseWebDocClips,
  parseWebDocStructure,
  patchClipOverride,
  removeClipsFromWebDoc,
  splitClipInWebDoc,
  updateNestedTextInWebDoc,
  type MotionWebClipComputedStyle,
  type MotionWebClipOverride,
  type MotionWebDoc,
  type MotionWebMediaBinding,
} from "./motionWebDoc.ts";
import { MotionWebStage } from "./MotionWebStage.tsx";
import { MotionDirectorMessageCard } from "./MotionDirectorChat.tsx";
import {
  MotionTimelinePanel,
  type MotionTimelineSegment,
} from "./MotionTimelinePanel.tsx";
import {
  pickPrimaryUnlockedClipForSegment,
  toPackedClip,
} from "./motionTimelineLayout.ts";
import {
  MOTION_STYLE_PRESETS,
  MotionInspectorPanel,
  type MotionStylePresetKey,
} from "./MotionInspectorPanel.tsx";
import {
  attachMotionRun,
  buildPersistableMotionData,
  cancelMotionExport,
  detachMotionRunIfIdle,
  discardMotionRunIfIdle,
  enqueueMotionAiTurn,
  getMotionRunSnapshot,
  markMotionRunSaved,
  motionPersistSignature,
  motionRunKey,
  removeQueuedMotionTurn,
  resetMotionConversation,
  runQueuedMotionTurn,
  startMotionAiTurn,
  startMotionExport,
  stopMotionAiTurn,
  updateMotionRun,
  useMotionRunSnapshot,
  type MotionAiRunEnv,
  type MotionChatAttachment,
  type MotionExportRunEnv,
  type MotionNodeRunSnapshot,
  type QueuedMotionTurn,
} from "./motionRunStore.ts";
import { captureReferenceMediaAsJpeg } from "./referenceMedia.ts";
import "./motion-editor.css";

const STUDIO_RATIO_PRESETS = [
  { key: "1920x1080", label: "16:9 1080P", w: 1920, h: 1080 },
  { key: "1280x720", label: "16:9 720P", w: 1280, h: 720 },
  { key: "1080x1920", label: "9:16 1080P", w: 1080, h: 1920 },
  { key: "1080x1080", label: "1:1 1080P", w: 1080, h: 1080 },
  { key: "2560x1440", label: "16:9 2K", w: 2560, h: 1440 },
] as const;

const MAX_CHAT_REFERENCE_IMAGES = 6;

type HeaderMenu = "templates" | null;

const MOTION_THINKING_STORAGE_KEY = "opendirector.motion.thinking.v1";
const MOTION_MODEL_STORAGE_KEY = "opendirector.motion.modelId.v1";
const MOTION_TIMELINE_HEIGHT_KEY = "opendirector.motion.timelineHeight.v1";
const MOTION_PROMPT_HEIGHT_KEY = "opendirector.motion.promptHeight.v1";
const MOTION_THINKING_OPTIONS: readonly MotionThinkingEffort[] = [
  "auto",
  "off",
  "low",
  "medium",
  "high",
];

function loadSavedMotionModelId(): string {
  try {
    return (localStorage.getItem(MOTION_MODEL_STORAGE_KEY) || "").trim();
  } catch {
    return "";
  }
}

function loadSavedPaneHeight(key: string, min: number, max: number): number | null {
  try {
    const raw = localStorage.getItem(key);
    if (!raw) return null;
    const n = Number(raw);
    if (Number.isFinite(n) && n >= min && n <= max) return Math.round(n);
  } catch {
  }
  return null;
}

function loadSavedMotionThinking(): MotionThinkingEffort {
  try {
    const raw = localStorage.getItem(MOTION_THINKING_STORAGE_KEY);
    if (raw && (MOTION_THINKING_OPTIONS as readonly string[]).includes(raw)) {
      return raw as MotionThinkingEffort;
    }
  } catch {
  }
  return "auto";
}

function pickInitialTimeForDraft(spec: MotionData): number {
  const dur = Number.isFinite(spec.duration) && spec.duration > 0 ? spec.duration : 6;
  const clips = parseWebDocClips(spec.web, dur);
  if (clips.length > 0) {
    const hasEarlyBeat = clips.some((c) => c.hasExplicitEnd && c.end < 4.5);
    if (hasEarlyBeat) {
      return Math.max(0, Math.min(1.6, dur * 0.22));
    }
  }
  return Math.max(0, Math.min(2.4, dur * 0.4));
}

function clamp(v: number, lo: number, hi: number): number {
  if (!Number.isFinite(v)) return lo;
  return Math.max(lo, Math.min(hi, v));
}

interface MotionEditorProps {
  node: CanvasNode;
  projectId?: string;
  liveTextOverrides?: Record<string, { title: string; content: string }>;
  onApply: (motion: MotionData, opts?: { silent?: boolean }) => Promise<boolean>;
  onPrepareRender: (
    motion: MotionData,
  ) => Promise<(result: LinkedMediaResult) => Promise<boolean> | boolean>;
  onClose: () => void;
}

export function MotionEditor({
  node,
  projectId,
  liveTextOverrides,
  onApply,
  onPrepareRender,
  onClose,
}: MotionEditorProps) {
  const { t, locale } = useI18n();
  const runKey = motionRunKey(projectId, node.id);
  const initialSnapRef = useRef<MotionNodeRunSnapshot | null>(null);
  if (!initialSnapRef.current || initialSnapRef.current.key !== runKey) {
    const persistedMotion = node.data.motion ? copyMotion(node.data.motion) : defaultMotionData();
    initialSnapRef.current = attachMotionRun({
      projectId,
      nodeId: node.id,
      persistedMotion,
    });
  }
  const runSnap = useMotionRunSnapshot(runKey) ?? initialSnapRef.current;

  const draft = runSnap.draft;
  const draftRef = useRef(draft);
  draftRef.current = draft;
  const lastHistoryTagRef = useRef<{ tag: string; at: number } | null>(null);
  const historyMeta = {
    canUndo: runSnap.historyPast.length > 0,
    canRedo: runSnap.historyFuture.length > 0,
  };

  const commitDraft = (
    updater: MotionData | ((prev: MotionData) => MotionData),
    coalesceTag?: string,
  ) => {
    const prev = draftRef.current;
    const next = typeof updater === "function" ? updater(prev) : updater;
    if (next === prev) return;
    const now = Date.now();
    const shouldCoalesce = Boolean(
      coalesceTag &&
        lastHistoryTagRef.current &&
        lastHistoryTagRef.current.tag === coalesceTag &&
        now - lastHistoryTagRef.current.at < 650,
    );
    lastHistoryTagRef.current = coalesceTag ? { tag: coalesceTag, at: now } : null;
    draftRef.current = next;
    updateMotionRun(runKey, (state) => {
      const nextPast = shouldCoalesce
        ? state.historyPast
        : [...state.historyPast, copyMotion(prev)].slice(-40);
      return {
        ...state,
        draft: next,
        historyPast: nextPast,
        historyFuture: [],
      };
    });
  };

  const [time, setTime] = useState(() => pickInitialTimeForDraft(runSnap.draft));
  const [playing, setPlaying] = useState(false);
  const timeRef = useRef(time);
  timeRef.current = time;
  const [saving, setSaving] = useState(false);

  const generating = runSnap.generating;
  const generatingRef = useRef(generating);
  generatingRef.current = generating;
  const queuedTurns = runSnap.queuedTurns;

  const [chatOpen, setChatOpen] = useState(true);
  const [inspectorOpen, setInspectorOpen] = useState(true);
  const chatMessages = runSnap.chatMessages;
  const chatMessagesRef = useRef(chatMessages);
  chatMessagesRef.current = chatMessages;
  const buildPersistableMotion = (
    base: MotionData,
    messages = chatMessagesRef.current,
  ): MotionData => buildPersistableMotionData(base, messages);
  const chatFeedRef = useRef<HTMLDivElement | null>(null);
  const [localFonts, setLocalFonts] = useState<string[]>([]);

  const aiPrompt = runSnap.aiPrompt;
  const setAiPrompt = (next: string) => {
    updateMotionRun(runKey, (state) => (state.aiPrompt === next ? state : { ...state, aiPrompt: next }));
  };
  const userEditedPromptRef = useRef(Boolean(runSnap.aiPrompt.trim()));
  const lastAutoPromptRef = useRef("");
  const selectedStyleKey = runSnap.selectedStyleKey;
  const setSelectedStyleKey = (next: MotionStylePresetKey | null) => {
    updateMotionRun(runKey, (state) =>
      state.selectedStyleKey === next ? state : { ...state, selectedStyleKey: next },
    );
  };
  const attachedRefs = runSnap.attachedRefs;
  const attachedRefsRef = useRef<MotionChatAttachment[]>(attachedRefs);
  attachedRefsRef.current = attachedRefs;
  const setAttachedRefs = (
    updater: MotionChatAttachment[] | ((prev: MotionChatAttachment[]) => MotionChatAttachment[]),
  ) => {
    const next = typeof updater === "function" ? updater(attachedRefsRef.current) : updater;
    attachedRefsRef.current = next;
    updateMotionRun(runKey, (state) => ({ ...state, attachedRefs: next }));
  };
  const [attachingRef, setAttachingRef] = useState(false);
  const [attachError, setAttachError] = useState<string | null>(null);
  const [refDragOver, setRefDragOver] = useState(false);
  const attachFileInputRef = useRef<HTMLInputElement | null>(null);
  const attachRefsHandlerRef = useRef<((files: File[]) => Promise<void>) | null>(null);
  const [agentModels, setAgentModels] = useState<MotionAgentModelOption[]>([]);
  const [selectedModelId, setSelectedModelId] = useState<string>(() => loadSavedMotionModelId());
  const [selectedThinking, setSelectedThinking] = useState<MotionThinkingEffort>(() =>
    loadSavedMotionThinking(),
  );
  const [resolvedTexts, setResolvedTexts] = useState<ResolvedMotionTextRef[]>([]);
  const [computedStyles, setComputedStyles] = useState<Record<string, MotionWebClipComputedStyle>>({});
  const [stageScriptError, setStageScriptError] = useState<string | null>(null);
  const chatAutoScrollRef = useRef(true);

  const [headerMenu, setHeaderMenu] = useState<HeaderMenu>(null);
  const [selectedElementIds, setSelectedElementIds] = useState<string[]>([]);
  const [selectedSegment, setSelectedSegment] = useState<MotionTimelineSegment | null>(null);
  const [hoveredElementId, setHoveredElementId] = useState<string | null>(null);
  const [inlineEditing, setInlineEditing] = useState(false);

  const renderProgress = runSnap.renderProgress;
  const renderMode = runSnap.renderMode;
  const [confirmCloseOpen, setConfirmCloseOpen] = useState(false);
  const actionError = runSnap.actionError;
  const setActionError = (next: string | null) => {
    updateMotionRun(runKey, (state) =>
      state.actionError === next ? state : { ...state, actionError: next },
    );
  };
  const status = runSnap.status;
  const setStatus = (next: string | null) => {
    updateMotionRun(runKey, (state) => (state.status === next ? state : { ...state, status: next }));
  };
  const savedSig = runSnap.savedSig;

  const promptInputRef = useRef<HTMLTextAreaElement | null>(null);
  const mainPaneRef = useRef<HTMLDivElement | null>(null);
  const chatPaneRef = useRef<HTMLElement | null>(null);
  const timelineDockRef = useRef<HTMLElement | null>(null);
  const [timelineHeight, setTimelineHeight] = useState<number | null>(() =>
    loadSavedPaneHeight(MOTION_TIMELINE_HEIGHT_KEY, 148, 720),
  );
  const [promptHeight, setPromptHeight] = useState<number | null>(() =>
    loadSavedPaneHeight(MOTION_PROMPT_HEIGHT_KEY, 76, 520),
  );
  const [resizingSplit, setResizingSplit] = useState<"timeline" | "prompt" | null>(null);
  const splitDragRef = useRef<{
    kind: "timeline" | "prompt";
    startY: number;
    startHeight: number;
    min: number;
    max: number;
    lastHeight: number;
  } | null>(null);
  const mountedRef = useRef(true);
  const audioMixerRef = useRef<MotionPreviewAudioMixer | null>(null);

  const safeDuration =
    typeof draft.duration === "number" && Number.isFinite(draft.duration) && draft.duration > 0
      ? draft.duration
      : 6;

  const connectedInputs = useMemo(() => {
    const raw = draft.inputs ?? [];
    if (!liveTextOverrides) return raw;
    return raw.map((entry) => {
      const override = liveTextOverrides[entry.id];
      if (!override || entry.resource.kind !== "text") return entry;
      return {
        ...entry,
        resource: {
          ...entry.resource,
          title: override.title || entry.resource.title,
          text: override.content,
        },
      };
    });
  }, [draft.inputs, liveTextOverrides]);

  const inputsSig = useMemo(
    () =>
      JSON.stringify(
        connectedInputs.map((e) => [
          e.id,
          e.resource.kind,
          e.resource.title,
          e.resource.src ?? "",
          e.resource.text ?? "",
        ]),
      ),
    [connectedInputs],
  );

  const connectedImages = useMemo(
    () => connectedInputs.filter((entry) => entry.resource.kind === "image"),
    [connectedInputs],
  );
  const connectedVideos = useMemo(
    () => connectedInputs.filter((entry) => entry.resource.kind === "video"),
    [connectedInputs],
  );
  const connectedAudios = useMemo(
    () => connectedInputs.filter((entry) => entry.resource.kind === "audio"),
    [connectedInputs],
  );
  const connectedTexts = useMemo<ResolvedMotionTextRef[]>(() => {
    const resolvedById = new Map(resolvedTexts.map((item) => [item.id, item]));
    return connectedInputs
      .filter((entry) => entry.resource.kind === "text")
      .map((entry) => {
        const liveOverride = liveTextOverrides?.[entry.id];
        const resolved = resolvedById.get(entry.id);
        const content =
          liveOverride !== undefined
            ? liveOverride.content.trim()
            : typeof entry.resource.text === "string" && entry.resource.text.trim().length > 0
              ? entry.resource.text.trim()
              : (resolved?.content ?? "");
        return {
          id: entry.id,
          title: entry.resource.title,
          content,
        };
      });
  }, [connectedInputs, liveTextOverrides, resolvedTexts]);

  const mediaBindings = useMemo<MotionWebMediaBinding[]>(() => {
    const out: MotionWebMediaBinding[] = [];
    for (const entry of connectedInputs) {
      if (
        (entry.resource.kind === "image" || entry.resource.kind === "video") &&
        entry.resource.src
      ) {
        out.push({
          id: entry.id,
          kind: entry.resource.kind,
          title: entry.resource.title,
          src: entry.resource.src,
          width: entry.resource.width,
          height: entry.resource.height,
          durationSeconds: entry.resource.durationSeconds,
        });
      }
    }
    return out;
  }, [connectedInputs]);

  const audioVolume = draft.audioVolume ?? 1;
  const videoAudioVolume = draft.videoAudioVolume ?? 1;

  const hasContent = hasWebMotionContent(draft.web);
  const exporting = renderProgress !== null;
  const editLocked = saving || generating;

  const webClipStructure = useMemo(
    () => parseWebDocStructure(draft.web?.html),
    [draft.web?.html],
  );
  const webClips = useMemo(
    () => mergeWebDocOverrides(webClipStructure, draft.web?.overrides, safeDuration),
    [webClipStructure, draft.web?.overrides, safeDuration],
  );

  const currentPersistSig = useMemo(
    () => motionPersistSignature(buildPersistableMotion(draft, chatMessages)),
    [draft, chatMessages],
  );
  const isDirty = currentPersistSig !== savedSig;

  const previewAudioPlan = useMemo(
    () =>
      compileMotionPreviewAudioPlan({
        clips: webClips,
        connectedVideos,
        connectedAudios,
        duration: safeDuration,
        audioVolume,
        videoAudioVolume,
      }),
    [webClips, connectedVideos, connectedAudios, safeDuration, audioVolume, videoAudioVolume],
  );
  const previewAudioPlanRef = useRef(previewAudioPlan);
  previewAudioPlanRef.current = previewAudioPlan;

  const selectedClips = useMemo(() => {
    if (selectedElementIds.length === 0) return [];
    const idSet = new Set(selectedElementIds);
    return webClips.filter((c) => idSet.has(c.id));
  }, [webClips, selectedElementIds]);
  const selectedClip = selectedClips.length === 1 ? selectedClips[0] : null;
  const isMultiSelect = selectedClips.length > 1;

  const handleSelectElementIds = (ids: string[], autoSeekIfOffPlayhead = false) => {
    setSelectedElementIds(ids);
    setHeaderMenu(null);
    if (ids.length === 0) {
      setSelectedSegment(null);
    } else {
      setSelectedSegment((prev) =>
        prev && ids.every((id) => prev.elementIds.includes(id)) ? prev : null,
      );
      if (autoSeekIfOffPlayhead && ids.length === 1) {
        const target = webClips.find((c) => c.id === ids[0]);
        if (target && (timeRef.current < target.start - 0.02 || timeRef.current > target.end + 0.02)) {
          const jump = clamp(
            target.start + Math.min(0.45, Math.max(0.05, (target.end - target.start) * 0.35)),
            0,
            safeDuration,
          );
          const rounded = Math.round(jump * 100) / 100;
          setPlaying(false);
          timeRef.current = rounded;
          setTime(rounded);
        }
      }
    }
  };

  const handleUndo = () => {
    if (runSnap.historyPast.length === 0) return;
    const previous = runSnap.historyPast[runSnap.historyPast.length - 1];
    const nextPast = runSnap.historyPast.slice(0, -1);
    const nextFuture = [...runSnap.historyFuture, copyMotion(draftRef.current)].slice(-40);
    lastHistoryTagRef.current = null;
    setPlaying(false);
    draftRef.current = previous;
    updateMotionRun(runKey, (state) => ({
      ...state,
      draft: previous,
      historyPast: nextPast,
      historyFuture: nextFuture,
      actionError: null,
      status: t("motion.editor.undone"),
    }));
    const prevDur = Number.isFinite(previous.duration) && previous.duration > 0 ? previous.duration : 6;
    setTime((cur) => {
      const clamped = Math.max(0, Math.min(cur, prevDur));
      timeRef.current = clamped;
      return clamped;
    });
    const prevIds = new Set(parseWebDocClips(previous.web, prevDur).map((c) => c.id));
    setSelectedElementIds((ids) => ids.filter((id) => prevIds.has(id)));
    setSelectedSegment(null);
  };

  const handleRedo = () => {
    if (runSnap.historyFuture.length === 0) return;
    const next = runSnap.historyFuture[runSnap.historyFuture.length - 1];
    const nextFuture = runSnap.historyFuture.slice(0, -1);
    const nextPast = [...runSnap.historyPast, copyMotion(draftRef.current)].slice(-40);
    lastHistoryTagRef.current = null;
    setPlaying(false);
    draftRef.current = next;
    updateMotionRun(runKey, (state) => ({
      ...state,
      draft: next,
      historyPast: nextPast,
      historyFuture: nextFuture,
      actionError: null,
      status: t("motion.editor.redone"),
    }));
    const nextDur = Number.isFinite(next.duration) && next.duration > 0 ? next.duration : 6;
    setTime((cur) => {
      const clamped = Math.max(0, Math.min(cur, nextDur));
      timeRef.current = clamped;
      return clamped;
    });
    const nextIds = new Set(parseWebDocClips(next.web, nextDur).map((c) => c.id));
    setSelectedElementIds((ids) => ids.filter((id) => nextIds.has(id)));
    setSelectedSegment(null);
  };

  useEffect(() => {
    mountedRef.current = true;
    audioMixerRef.current = new MotionPreviewAudioMixer();
    if (!getMotionRunSnapshot(projectId, node.id)) {
      initialSnapRef.current = attachMotionRun({
        projectId,
        nodeId: node.id,
        persistedMotion: draftRef.current,
        notify: true,
      });
    }
    return () => {
      mountedRef.current = false;
      audioMixerRef.current?.dispose();
      audioMixerRef.current = null;
      detachMotionRunIfIdle(runKey);
    };
  }, [runKey, projectId, node.id]);

  useEffect(() => {
    let active = true;
    void loadLocalSystemFonts()
      .then((fonts) => {
        if (!active) return;
        setLocalFonts(fonts.map((f) => f.family));
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    const el = chatFeedRef.current;
    if (!el || !chatAutoScrollRef.current) return;
    el.scrollTop = el.scrollHeight;
  }, [chatMessages]);

  useEffect(() => {
    const controller = new AbortController();
    void listMotionAgentModels(controller.signal)
      .then((models) => {
        if (controller.signal.aborted) return;
        setAgentModels(models);
        setSelectedModelId((prev) => {
          if (prev && models.some((m) => m.id === prev)) return prev;
          return models[0]?.id || "";
        });
      })
      .catch(() => {});
    return () => controller.abort();
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void resolveMotionTextRefs(connectedInputs, controller.signal)
      .then((items) => {
        if (!controller.signal.aborted) setResolvedTexts(items);
      })
      .catch(() => {});
    return () => controller.abort();
  }, [inputsSig]);

  const connectedPromptText = useMemo(
    () =>
      connectedTexts
        .map((item) => item.content.trim())
        .filter(Boolean)
        .join("\n\n"),
    [connectedTexts],
  );

  useEffect(() => {
    if (chatMessages.length > 0 || userEditedPromptRef.current) return;
    if (!connectedPromptText || connectedPromptText === lastAutoPromptRef.current) return;
    lastAutoPromptRef.current = connectedPromptText;
    setAiPrompt(connectedPromptText);
    requestAnimationFrame(() => {
      if (promptInputRef.current) promptInputRef.current.scrollTop = 0;
    });
  }, [connectedPromptText, chatMessages.length]);

  useEffect(() => {
    audioMixerRef.current?.sync(previewAudioPlan, clamp(timeRef.current, 0, safeDuration), playing);
  }, [playing, previewAudioPlan, safeDuration]);

  useEffect(() => {
    if (playing) return;
    audioMixerRef.current?.sync(previewAudioPlan, clamp(time, 0, safeDuration), false);
  }, [time, playing, previewAudioPlan, safeDuration]);

  useEffect(() => {
    if (!Number.isFinite(time) || time < 0) {
      timeRef.current = 0;
      setTime(0);
    } else if (time > safeDuration) {
      timeRef.current = safeDuration;
      setTime(safeDuration);
    }
  }, [safeDuration, time]);

  useEffect(() => {
    const allIds = new Set(webClips.map((c) => c.id));
    setSelectedElementIds((prev) => {
      if (prev.length === 0) return prev;
      const next = prev.filter((id) => allIds.has(id));
      return next.length === prev.length ? prev : next;
    });
    setHoveredElementId((prev) => (prev && !allIds.has(prev) ? null : prev));
  }, [webClips]);

  useEffect(() => {
    if (!playing) return;
    let raf = 0;
    let last = performance.now();
    const step = (now: number) => {
      const dt = Math.max(0, Math.min(0.1, (now - last) / 1000));
      last = now;
      const next = timeRef.current + dt;
      if (next >= safeDuration) {
        timeRef.current = 0;
        setTime(0);
        audioMixerRef.current?.sync(previewAudioPlanRef.current, 0, true);
      } else {
        timeRef.current = next;
        setTime(next);
        audioMixerRef.current?.sync(previewAudioPlanRef.current, next, true);
      }
      raf = requestAnimationFrame(step);
    };
    raf = requestAnimationFrame(step);
    return () => cancelAnimationFrame(raf);
  }, [playing, safeDuration]);

  const handleTogglePlay = () => {
    if (saving || !hasContent) return;
    setPlaying((prev) => {
      if (!prev && timeRef.current >= safeDuration - 0.02) {
        timeRef.current = 0;
        setTime(0);
      }
      return !prev;
    });
  };

  const handleSeek = (nextTime: number) => {
    if (saving) return;
    setPlaying(false);
    if (Number.isFinite(nextTime)) {
      const clamped = clamp(nextTime, 0, safeDuration);
      timeRef.current = clamped;
      setTime(clamped);
    }
  };

  const handleChangeDuration = (nextDuration: number) => {
    if (!Number.isFinite(nextDuration)) return;
    const clampedDur = Math.max(1, Math.min(300, Math.round(nextDuration * 10) / 10));
    commitDraft((prev) => ({ ...prev, duration: clampedDur }), "timeline:duration");
    setTime((prev) => {
      const clamped = Math.min(prev, clampedDur);
      timeRef.current = clamped;
      return clamped;
    });
  };

  const ensureWebDoc = (prev: MotionData): MotionWebDoc =>
    prev.web ? prev.web : createEmptyMotionWebDoc(prev.width || 1920, prev.height || 1080);

  const handlePatchClip = (
    id: string,
    patch: Partial<MotionWebClipOverride>,
    coalesceTag?: string,
  ) => {
    commitDraft(
      (prev) => ({
        ...prev,
        web: patchClipOverride(ensureWebDoc(prev), id, patch),
      }),
      coalesceTag ?? `clip:${id}:${Object.keys(patch).sort().join(",")}`,
    );
  };

  const handlePatchClips = (
    patches: Array<{ id: string; patch: Partial<MotionWebClipOverride> }>,
    coalesceTag?: string,
  ) => {
    if (!patches.length) return;
    commitDraft((prev) => {
      let web = ensureWebDoc(prev);
      for (const item of patches) {
        web = patchClipOverride(web, item.id, item.patch);
      }
      return { ...prev, web };
    }, coalesceTag ?? `clips:${patches.map((p) => p.id).sort().join(",")}`);
  };

  const handleMoveClipWithDuration = (
    clipId: string,
    patch: Partial<MotionWebClipOverride>,
    nextDuration: number,
    coalesceTag: string,
  ) => {
    const clampedDur = Math.max(1, Math.min(300, Math.round(nextDuration * 10) / 10));
    commitDraft(
      (prev) => ({
        ...prev,
        duration: clampedDur,
        web: patchClipOverride(ensureWebDoc(prev), clipId, patch),
      }),
      coalesceTag,
    );
  };

  const handleResetClipOverrides = (id: string) => {
    commitDraft((prev) => {
      if (!prev.web?.overrides?.[id]) return prev;
      const nextOverrides = { ...prev.web.overrides };
      delete nextOverrides[id];
      return {
        ...prev,
        web: copyMotionWebDoc({ ...prev.web, overrides: nextOverrides }),
      };
    });
    setStatus(t("motion.el.resetOverridesDone"));
  };

  const handleInsertText = () => {
    if (editLocked) return;
    const start = Number(clamp(timeRef.current, 0, Math.max(0, safeDuration - 0.5)).toFixed(2));
    const end =
      safeDuration - start > 3.8 ? Number((start + 3.2).toFixed(2)) : undefined;
    const name = t("motion.inspector.defaultTextName");
    const { web: nextWeb, clipId } = insertTextClipInWebDoc(draftRef.current.web, {
      name,
      text: t("motion.inspector.defaultTextValue"),
      start,
      end,
      width: draftRef.current.width || 1920,
      height: draftRef.current.height || 1080,
    });
    commitDraft((prev) => ({
      ...prev,
      presetId: undefined,
      web: nextWeb,
    }));
    setSelectedElementIds([clipId]);
    setStatus(t("motion.studio.insertedClip", { name }));
  };

  const handleInsertMedia = (kind: "image" | "video", index: number, item: MotionInputData) => {
    if (editLocked) return;
    const start = Number(clamp(timeRef.current, 0, Math.max(0, safeDuration - 0.5)).toFixed(2));
    const preferredSpan =
      kind === "video" &&
      typeof item.resource.durationSeconds === "number" &&
      Number.isFinite(item.resource.durationSeconds) &&
      item.resource.durationSeconds > 0
        ? Math.min(safeDuration, item.resource.durationSeconds)
        : 3.5;
    const end =
      safeDuration - start > preferredSpan + 0.5
        ? Number((start + preferredSpan).toFixed(2))
        : undefined;
    const name = item.resource.title || t("motion.tpl.default.mediaName");
    const { web: nextWeb, clipId } = insertMediaClipInWebDoc(draftRef.current.web, {
      name,
      mediaKind: kind,
      mediaIndex: index,
      start,
      end,
      width: draftRef.current.width || 1920,
      height: draftRef.current.height || 1080,
    });
    commitDraft((prev) => ({
      ...prev,
      presetId: undefined,
      web: nextWeb,
    }));
    setSelectedElementIds([clipId]);
    setStatus(t("motion.studio.insertedClip", { name }));
  };

  const handleDuplicateClip = (id: string) => {
    if (editLocked || !draftRef.current.web) return;
    const res = duplicateClipInWebDoc(draftRef.current.web, id);
    if (!res) return;
    commitDraft((prev) => ({ ...prev, web: res.web }));
    setSelectedElementIds([res.newId]);
  };

  const handleDeleteClips = (ids: string[]) => {
    if (editLocked || !draftRef.current.web || ids.length === 0) return;
    const unlockedIds = webClips
      .filter((c) => ids.includes(c.id) && !c.locked)
      .map((c) => c.id);
    if (unlockedIds.length === 0) return;
    commitDraft((prev) =>
      prev.web ? { ...prev, web: removeClipsFromWebDoc(prev.web, unlockedIds) } : prev,
    );
    const dropSet = new Set(unlockedIds);
    setSelectedElementIds((prev) => prev.filter((id) => !dropSet.has(id)));
  };

  const handleUpdateNestedText = (clipId: string, childPath: number[], nextText: string) => {
    if (editLocked || !draftRef.current.web) return;
    commitDraft((prev) =>
      prev.web
        ? { ...prev, web: updateNestedTextInWebDoc(prev.web, clipId, childPath, nextText) }
        : prev,
    );
  };

  const handleDeleteSelected = () => {
    handleDeleteClips(selectedElementIds);
  };

  const handleSplitSelected = () => {
    if (editLocked || !draftRef.current.web || selectedElementIds.length !== 1) return;
    const res = splitClipInWebDoc(
      draftRef.current.web,
      selectedElementIds[0],
      timeRef.current,
      safeDuration,
    );
    if (!res) return;
    commitDraft((prev) => ({ ...prev, web: res.web }));
    setSelectedElementIds([res.rightId]);
    setStatus(t("motion.studio.splitDone"));
  };

  useEffect(() => {
    const isTextEditableInput = (el: HTMLElement | null): boolean => {
      if (!el) return false;
      const target =
        el.tagName === "INPUT" ||
        el.tagName === "TEXTAREA" ||
        el.tagName === "SELECT" ||
        el.isContentEditable
          ? el
          : (el.closest?.("input, textarea, select, [contenteditable]") as HTMLElement | null);
      if (!target) return false;
      if (target.tagName === "INPUT") {
        const inputType = ((target as HTMLInputElement).type || "text").toLowerCase();
        if (
          inputType === "range" ||
          inputType === "color" ||
          inputType === "checkbox" ||
          inputType === "radio" ||
          inputType === "button" ||
          inputType === "submit"
        ) {
          return false;
        }
      }
      return true;
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.isComposing || event.keyCode === 229) return;
      const target = event.target as HTMLElement | null;
      const active = document.activeElement as HTMLElement | null;
      const typing = isTextEditableInput(target) || isTextEditableInput(active);
      if (event.key === "Escape") {
        if (inlineEditing || target?.closest?.(".cw-motion-inline-editor-wrap")) return;
        event.preventDefault();
        event.stopPropagation();
        if (confirmCloseOpen) {
          setConfirmCloseOpen(false);
          return;
        }
        if (headerMenu) {
          setHeaderMenu(null);
          return;
        }
        if (typing) {
          if (active && active !== document.body && typeof active.blur === "function") {
            active.blur();
          } else if (target && typeof target.blur === "function") {
            target.blur();
          }
          return;
        }
        if (selectedElementIds.length > 0) {
          setSelectedElementIds([]);
          return;
        }
        if (selectedSegment) {
          setSelectedSegment(null);
          return;
        }
        if (!saving) {
          requestClose();
        }
        return;
      }
      if ((event.metaKey || event.ctrlKey) && !event.altKey && event.key.toLowerCase() === "s") {
        event.preventDefault();
        event.stopPropagation();
        if (!editLocked && !confirmCloseOpen) {
          void handleSave(false);
        }
        return;
      }
      if (confirmCloseOpen || typing || inlineEditing) return;
      if (
        event.code === "Space" &&
        !event.metaKey &&
        !event.ctrlKey &&
        !event.altKey &&
        target?.tagName !== "BUTTON" &&
        active?.tagName !== "BUTTON" &&
        hasContent
      ) {
        event.preventDefault();
        event.stopPropagation();
        handleTogglePlay();
        return;
      }
      if (editLocked) return;
      if ((event.metaKey || event.ctrlKey) && !event.altKey) {
        const lower = event.key.toLowerCase();
        if (lower === "z") {
          event.preventDefault();
          event.stopPropagation();
          if (event.shiftKey) handleRedo();
          else handleUndo();
          return;
        }
        if (lower === "y" && !event.shiftKey) {
          event.preventDefault();
          event.stopPropagation();
          handleRedo();
          return;
        }
        if (lower === "b" && !event.shiftKey) {
          event.preventDefault();
          event.stopPropagation();
          handleSplitSelected();
          return;
        }
        if (lower === "d" && !event.shiftKey && selectedElementIds.length === 1) {
          event.preventDefault();
          event.stopPropagation();
          handleDuplicateClip(selectedElementIds[0]);
          return;
        }
      }
      if (playing || selectedElementIds.length === 0) return;
      const unlocked = webClips.filter(
        (c) => selectedElementIds.includes(c.id) && !c.locked && !c.hidden,
      );
      if (unlocked.length === 0) return;
      if (event.key === "Delete" || event.key === "Backspace") {
        event.preventDefault();
        event.stopPropagation();
        handleDeleteClips(unlocked.map((c) => c.id));
      } else if (["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"].includes(event.key)) {
        event.preventDefault();
        event.stopPropagation();
        const step = event.shiftKey ? 20 : 4;
        const ddx = event.key === "ArrowLeft" ? -step : event.key === "ArrowRight" ? step : 0;
        const ddy = event.key === "ArrowUp" ? -step : event.key === "ArrowDown" ? step : 0;
        handlePatchClips(
          unlocked.map((c) => ({
            id: c.id,
            patch: { dx: Math.round(c.dx + ddx), dy: Math.round(c.dy + ddy) },
          })),
          `nudge:${unlocked.map((c) => c.id).join(",")}`,
        );
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [
    saving,
    generating,
    exporting,
    queuedTurns.length,
    editLocked,
    hasContent,
    inlineEditing,
    headerMenu,
    selectedElementIds,
    selectedSegment,
    webClips,
    playing,
    onClose,
    confirmCloseOpen,
    isDirty,
  ]);

  useEffect(() => {
    const isEditableElement = (el: HTMLElement | null): boolean =>
      Boolean(
        el &&
          (el.tagName === "INPUT" ||
            el.tagName === "TEXTAREA" ||
            el.tagName === "SELECT" ||
            el.isContentEditable ||
            el.closest?.("input, textarea, select, [contenteditable]")),
      );
    const isSupportedRefFile = (f: File): boolean =>
      f.type.startsWith("image/") || f.type.startsWith("video/") || /\.svg$/i.test(f.name || "");
    const pickMediaFiles = (dt: DataTransfer | null): File[] => {
      if (!dt) return [];
      const found: File[] = [];
      if (dt.files?.length) {
        for (const f of Array.from(dt.files)) {
          if (isSupportedRefFile(f)) found.push(f);
        }
      }
      if (found.length === 0 && dt.items?.length) {
        for (const item of Array.from(dt.items)) {
          if (
            item.kind === "file" &&
            (item.type.startsWith("image/") || item.type.startsWith("video/"))
          ) {
            const f = item.getAsFile();
            if (f) found.push(f);
          }
        }
      }
      return found;
    };
    const onPaste = (event: ClipboardEvent) => {
      if (saving || attachingRef || inlineEditing) return;
      const target = event.target as HTMLElement | null;
      const active = document.activeElement as HTMLElement | null;
      const isPromptInput = Boolean(
        promptInputRef.current &&
          (target === promptInputRef.current || active === promptInputRef.current),
      );
      if (!isPromptInput && (isEditableElement(target) || isEditableElement(active))) return;
      const files = pickMediaFiles(event.clipboardData);
      if (files.length === 0) return;
      event.preventDefault();
      event.stopPropagation();
      setChatOpen(true);
      void attachRefsHandlerRef.current?.(files);
    };
    window.addEventListener("paste", onPaste);
    return () => window.removeEventListener("paste", onPaste);
  }, [saving, attachingRef, inlineEditing]);

  const handleAttachReferences = async (incomingFiles: File[]) => {
    const mediaFiles = incomingFiles.filter(
      (f) => f.type.startsWith("image/") || f.type.startsWith("video/") || /\.svg$/i.test(f.name || ""),
    );
    if (mediaFiles.length === 0) return;
    const remaining = MAX_CHAT_REFERENCE_IMAGES - attachedRefsRef.current.length;
    if (remaining <= 0) {
      setAttachError(t("motion.chat.attachLimitReached", { max: MAX_CHAT_REFERENCE_IMAGES }));
      return;
    }
    const batch = mediaFiles.slice(0, remaining);
    const hitLimit = mediaFiles.length > remaining;
    setAttachingRef(true);
    setAttachError(null);
    const added: MotionChatAttachment[] = [];
    let failedCount = 0;
    try {
      for (const file of batch) {
        const isVideo = file.type.startsWith("video/");
        const fallbackName = isVideo ? "reference-frame.jpg" : "reference.png";
        const displayName = (file.name || fallbackName).trim().slice(0, 48) || fallbackName;
        try {
          const { refImageDataUrl, thumbDataUrl, svgSource } = await captureReferenceMediaAsJpeg(
            file,
            isVideo,
          );
          if (!mountedRef.current) return;
          added.push({
            id: `ref-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 7)}`,
            name: displayName,
            thumbDataUrl,
            imageDataUrl: refImageDataUrl,
            ...(svgSource ? { svgSource } : {}),
          });
        } catch {
          failedCount += 1;
        }
      }
      if (!mountedRef.current) return;
      if (added.length > 0) {
        setAttachedRefs((prev) => {
          const next = [...prev, ...added].slice(0, MAX_CHAT_REFERENCE_IMAGES);
          attachedRefsRef.current = next;
          return next;
        });
      }
      if (failedCount > 0) {
        setAttachError(t("motion.chat.attachFailed"));
      } else if (hitLimit) {
        setAttachError(t("motion.chat.attachLimitReached", { max: MAX_CHAT_REFERENCE_IMAGES }));
      }
    } finally {
      if (mountedRef.current) setAttachingRef(false);
    }
  };
  attachRefsHandlerRef.current = handleAttachReferences;

  const activeStylePreset = useMemo(
    () =>
      selectedStyleKey
        ? MOTION_STYLE_PRESETS.find((p) => p.textKey === selectedStyleKey) ?? null
        : null,
    [selectedStyleKey],
  );

  const loadInteractiveTemplate = () => {
    const preset = MOTION_PRESETS[0];
    if (!preset) return;
    const next = preset.build();
    commitDraft((prev) => ({
      ...next,
      ...(prev.audioVolume !== undefined ? { audioVolume: prev.audioVolume } : {}),
      ...(prev.videoAudioVolume !== undefined ? { videoAudioVolume: prev.videoAudioVolume } : {}),
      ...(prev.inputs?.length ? { inputs: prev.inputs } : {}),
    }));
    setSelectedElementIds([]);
    setSelectedSegment(null);
    setHeaderMenu(null);
    setActionError(null);
    const nextT = pickInitialTimeForDraft(next);
    timeRef.current = nextT;
    setTime(nextT);
    setPlaying(false);
    setStatus(t("motion.editor.presetApplied"));
  };

  const hasActiveBackgroundTask = generating || exporting;

  const handleSave = async (closeAfter = true) => {
    if (editLocked) return false;
    setSaving(true);
    setActionError(null);
    setStatus(null);
    try {
      const next = buildPersistableMotion(draftRef.current);
      const nextSig = motionPersistSignature(next);
      draftRef.current = next;
      updateMotionRun(runKey, (state) => ({ ...state, draft: next }));
      const ok = await onApply(next, { silent: false });
      if (ok !== false) {
        markMotionRunSaved(runKey, nextSig, closeAfter ? null : t("motion.editor.savedToast"));
        setConfirmCloseOpen(false);
        if (closeAfter) {
          onClose();
        }
        return true;
      }
      setActionError(t("motion.editor.saveFailed"));
      return false;
    } catch (reason) {
      setActionError(reason instanceof Error ? reason.message : String(reason));
      return false;
    } finally {
      setSaving(false);
    }
  };

  const requestClose = () => {
    if (saving) return;
    if (hasActiveBackgroundTask || !isDirty) {
      onClose();
      return;
    }
    setHeaderMenu(null);
    setConfirmCloseOpen(true);
  };

  const buildAiEnv = (): MotionAiRunEnv => ({
    projectId,
    locale,
    t,
    agentModels,
    connectedInputs,
    connectedImages,
    connectedVideos,
    connectedAudios,
    stageScriptError,
    persistMotion: (motion) => onApply(motion, { silent: true }),
  });

  const buildExportEnv = (): MotionExportRunEnv => ({
    projectId,
    nodeTitle: displayNodeTitle("motion", node.data.title, locale) || "motion",
    t,
    persistMotion: (motion) => onApply(motion, { silent: true }),
    prepareRender: async (motion) => {
      const publish = await onPrepareRender(motion);
      return async (result) => Boolean(await publish(result));
    },
  });

  const handleCancelExport = () => {
    cancelMotionExport(runKey);
  };

  const handleExport = async (mode: "canvas" | "download") => {
    if (exporting || editLocked || !hasContent) return;
    setHeaderMenu(null);
    const savedDraft = buildPersistableMotion(draftRef.current);
    draftRef.current = savedDraft;
    await startMotionExport(runKey, mode, savedDraft, buildExportEnv());
  };

  const handleNewChat = async () => {
    if (editLocked) return;
    setSaving(true);
    try {
      const ok = await resetMotionConversation(runKey, {
        nextPrompt: connectedPromptText,
        persistMotion: (motion) => onApply(motion, { silent: true }),
        failureMessage: t("motion.editor.newChatSaveFailed"),
      });
      if (!mountedRef.current) return;
      if (ok) {
        userEditedPromptRef.current = false;
        lastAutoPromptRef.current = connectedPromptText;
        const nextSnap = getMotionRunSnapshot(projectId, node.id);
        if (nextSnap) draftRef.current = nextSnap.draft;
      }
    } finally {
      if (mountedRef.current) setSaving(false);
    }
  };

  const handleStopChat = () => {
    stopMotionAiTurn(runKey);
  };

  const handleRemoveQueuedTurn = (turnId: string) => {
    removeQueuedMotionTurn(runKey, turnId);
  };

  const handleRunQueuedTurn = (turnId: string) => {
    if (saving || generatingRef.current) return;
    setHeaderMenu(null);
    setChatOpen(true);
    chatAutoScrollRef.current = true;
    runQueuedMotionTurn(runKey, turnId, buildAiEnv());
  };

  const handleUnifiedAiSubmit = async () => {
    if (saving || attachingRef || agentModels.length === 0) return;
    userEditedPromptRef.current = true;
    const rawInstruction = aiPrompt.trim();
    const refsForTurn = [...attachedRefsRef.current];

    if (generatingRef.current) {
      if (!rawInstruction && refsForTurn.length === 0) return;
      const queued: QueuedMotionTurn = {
        id: `q-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`,
        prompt: rawInstruction,
        refs: refsForTurn,
        styleKey: selectedStyleKey,
        selectedIds: [...selectedElementIds],
        modelId: selectedModelId,
        thinking: selectedThinking,
      };
      attachedRefsRef.current = [];
      enqueueMotionAiTurn(runKey, queued);
      setAttachError(null);
      return;
    }

    const turn: QueuedMotionTurn = {
      id: `t-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`,
      prompt: rawInstruction,
      refs: refsForTurn,
      styleKey: selectedStyleKey,
      selectedIds: [...selectedElementIds],
      modelId: selectedModelId,
      thinking: selectedThinking,
    };
    attachedRefsRef.current = [];
    updateMotionRun(runKey, (state) => ({
      ...state,
      aiPrompt: "",
      attachedRefs: [],
    }));
    setAttachError(null);
    setHeaderMenu(null);
    setChatOpen(true);
    chatAutoScrollRef.current = true;
    await startMotionAiTurn(runKey, turn, buildAiEnv());
  };

  const canQueueAi =
    !saving &&
    !attachingRef &&
    agentModels.length > 0 &&
    Boolean(aiPrompt.trim() || attachedRefs.length > 0);

  const canSubmitAi =
    !saving &&
    !generating &&
    !attachingRef &&
    agentModels.length > 0 &&
    Boolean(
      aiPrompt.trim() ||
        selectedStyleKey ||
        attachedRefs.length > 0 ||
        connectedTexts.length > 0 ||
        connectedVideos.length > 0 ||
        connectedImages.length > 0,
    );

  const splitCleanupRef = useRef<(() => void) | null>(null);

  useEffect(
    () => () => {
      splitCleanupRef.current?.();
      splitCleanupRef.current = null;
    },
    [],
  );

  const handleStartSplitResize = (
    kind: "timeline" | "prompt",
    e: React.PointerEvent<HTMLDivElement>,
  ) => {
    if (e.button !== 0) return;
    e.preventDefault();
    e.stopPropagation();
    splitCleanupRef.current?.();
    const targetEl = kind === "timeline" ? timelineDockRef.current : promptInputRef.current;
    const containerEl = kind === "timeline" ? mainPaneRef.current : chatPaneRef.current;
    if (!targetEl || !containerEl) return;
    const startHeight = Math.round(targetEl.getBoundingClientRect().height);
    const containerH = Math.round(containerEl.getBoundingClientRect().height);
    const min = kind === "timeline" ? 148 : 76;
    const max =
      kind === "timeline"
        ? Math.max(240, Math.round(containerH * 0.72))
        : Math.max(200, Math.round(containerH * 0.62));
    const drag = {
      kind,
      startY: e.clientY,
      startHeight,
      min,
      max,
      lastHeight: startHeight,
    };
    splitDragRef.current = drag;
    setResizingSplit(kind);

    const onMove = (ev: PointerEvent) => {
      const deltaY = drag.startY - ev.clientY;
      const next = Math.round(clamp(drag.startHeight + deltaY, drag.min, drag.max));
      if (next === drag.lastHeight) return;
      drag.lastHeight = next;
      if (drag.kind === "timeline") {
        setTimelineHeight(next);
      } else {
        setPromptHeight(next);
      }
    };

    const finish = () => {
      cleanup();
      if (splitDragRef.current !== drag) return;
      splitDragRef.current = null;
      setResizingSplit(null);
      try {
        const storageKey =
          drag.kind === "timeline" ? MOTION_TIMELINE_HEIGHT_KEY : MOTION_PROMPT_HEIGHT_KEY;
        localStorage.setItem(storageKey, String(drag.lastHeight));
      } catch {
      }
    };

    const cleanup = () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", finish);
      window.removeEventListener("pointercancel", finish);
      window.removeEventListener("blur", finish);
      if (splitCleanupRef.current === cleanup) splitCleanupRef.current = null;
    };

    splitCleanupRef.current = cleanup;
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", finish);
    window.addEventListener("pointercancel", finish);
    window.addEventListener("blur", finish);
  };

  const handleResetSplitResize = (kind: "timeline" | "prompt") => {
    if (kind === "timeline") {
      setTimelineHeight(null);
    } else {
      setPromptHeight(null);
    }
    try {
      localStorage.removeItem(
        kind === "timeline" ? MOTION_TIMELINE_HEIGHT_KEY : MOTION_PROMPT_HEIGHT_KEY,
      );
    } catch {
    }
  };

  const currentRatioKey = `${draft.width}x${draft.height}`;
  const isCustomRatio = !STUDIO_RATIO_PRESETS.some((p) => p.key === currentRatioKey);

  return (
    <div
      className="cw-motion-overlay is-timeline-studio-overlay"
      role="dialog"
      aria-modal="true"
      aria-label={t("motion.editor.title")}
      onPointerDown={(event) => {
        if (event.target === event.currentTarget && !saving) {
          requestClose();
        }
      }}
    >
      <div
        className={`cw-motion-modal is-timeline-studio${resizingSplit ? " is-resizing-pane" : ""}`}
        onClick={() => {
          if (headerMenu) setHeaderMenu(null);
        }}
      >

        {chatOpen && (
          <aside
            ref={chatPaneRef}
            className="cw-motion-chat-pane"
            data-motion-chat-pane="true"
            onClick={(e) => {
              e.stopPropagation();
            }}
          >
            <div className="cw-motion-chat-header">
              <div className="cw-motion-chat-brand">
                <svg
                  className="cw-motion-brand-icon"
                  width="16"
                  height="16"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.8"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  aria-hidden="true"
                >
                  <path d="M20.2 6 3 11l-.9-2.4c-.3-1.1.3-2.2 1.3-2.5l13.5-4c1.1-.3 2.2.3 2.5 1.3Z" />
                  <path d="m6.2 5.3 3.1 3.9" />
                  <path d="m12.4 3.4 3.1 4" />
                  <path d="M3 11h18v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z" />
                </svg>
                <span>{t("motion.chat.directorTitle")}</span>
              </div>
              <div className="cw-motion-chat-header-actions">
                <button
                  type="button"
                  className="cw-md-new-chat-btn"
                  data-motion-new-chat="true"
                  disabled={editLocked || (chatMessages.length === 0 && queuedTurns.length === 0)}
                  onClick={() => void handleNewChat()}
                >
                  + {t("motion.chat.newChat")}
                </button>
                <button
                  type="button"
                  className="cw-motion-icon-btn"
                  data-toggle-chat="true"
                  title={t("motion.studio.toggleChat")}
                  aria-label={t("motion.studio.toggleChat")}
                  onClick={() => setChatOpen(false)}
                >
                  <svg
                    width="15"
                    height="15"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.8"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    aria-hidden="true"
                  >
                    <rect width="18" height="18" x="3" y="3" rx="2" />
                    <path d="M9 3v18" />
                  </svg>
                </button>
              </div>
            </div>

            <div
              ref={chatFeedRef}
              className="cw-motion-chat-feed"
              data-motion-chat-feed="true"
              onScroll={(e) => {
                const el = e.currentTarget;
                chatAutoScrollRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
              }}
            >
              {chatMessages.length === 0 ? (
                <div className="cw-motion-chat-welcome">
                  <strong>{t("motion.chat.welcomeTitle")}</strong>
                  <p>{t("motion.chat.welcome")}</p>
                  {connectedInputs.length > 0 && (
                    <div className="cw-md-welcome-badges">
                      <span className="cw-motion-badge">
                        {t("motion.ai.upstreamStats", {
                          texts: connectedTexts.length,
                          images: connectedImages.length,
                          videos: connectedVideos.length,
                          audios: connectedAudios.length,
                        })}
                      </span>
                    </div>
                  )}
                </div>
              ) : (
                chatMessages.map((msg) => (
                  <MotionDirectorMessageCard key={msg.id} message={msg} />
                ))
              )}
            </div>

            <div className="cw-motion-chat-composer-wrap">
              <div
                className={`cw-motion-prompt-resizer${resizingSplit === "prompt" ? " is-dragging" : ""}`}
                role="separator"
                aria-orientation="horizontal"
                aria-label={t("motion.studio.resizePrompt")}
                title={t("motion.studio.resizePrompt")}
                data-prompt-resizer="true"
                onPointerDown={(e) => handleStartSplitResize("prompt", e)}
                onDoubleClick={() => handleResetSplitResize("prompt")}
              />
              <div
                className={`cw-motion-ai-dock${refDragOver ? " is-drag-over" : ""}`}
                onDragOver={(e) => {
                  if (saving || attachingRef) return;
                  if (e.dataTransfer?.types?.includes("Files")) {
                    e.preventDefault();
                    if (!refDragOver) setRefDragOver(true);
                  }
                }}
                onDragLeave={(e) => {
                  if (!e.currentTarget.contains(e.relatedTarget as Node | null)) {
                    setRefDragOver(false);
                  }
                }}
                onDrop={(e) => {
                  setRefDragOver(false);
                  if (saving || attachingRef) return;
                  const files = Array.from(e.dataTransfer?.files ?? []).filter(
                    (f) => f.type.startsWith("image/") || f.type.startsWith("video/") || /\.svg$/i.test(f.name || ""),
                  );
                  if (files.length === 0) return;
                  e.preventDefault();
                  void handleAttachReferences(files);
                }}
              >
                <input
                  ref={attachFileInputRef}
                  type="file"
                  multiple
                  accept="image/*,.svg,video/*"
                  style={{ display: "none" }}
                  data-chat-attach-file-input="true"
                  onChange={(e) => {
                    const files = Array.from(e.target.files ?? []);
                    e.target.value = "";
                    if (files.length === 0) return;
                    void handleAttachReferences(files);
                  }}
                />

                {(isMultiSelect || selectedClip || activeStylePreset) && (
                  <div className="cw-motion-ai-dock-scope">
                    {isMultiSelect ? (
                      <span
                        className="cw-motion-scope-pill is-element"
                        title={selectedClips.map((c) => c.name).join(", ")}
                      >
                        ◎ {t("motion.chat.contextSelectedMulti", { count: selectedClips.length })}
                        <button
                          type="button"
                          aria-label={t("motion.region.clear")}
                          onClick={() => setSelectedElementIds([])}
                        >
                          ×
                        </button>
                      </span>
                    ) : selectedClip ? (
                      <span className="cw-motion-scope-pill is-element">
                        ◎ {t("motion.chat.contextSelected", { name: selectedClip.name })}
                        <button
                          type="button"
                          aria-label={t("motion.region.clear")}
                          onClick={() => setSelectedElementIds([])}
                        >
                          ×
                        </button>
                      </span>
                    ) : null}
                    {activeStylePreset && (
                      <span className="cw-motion-scope-pill is-style">
                        ✦ {t(activeStylePreset.labelKey)}
                        <button
                          type="button"
                          aria-label={t("motion.ai.styleClear")}
                          onClick={() => setSelectedStyleKey(null)}
                        >
                          ×
                        </button>
                      </span>
                    )}
                  </div>
                )}

                {(attachedRefs.length > 0 || attachError) && (
                  <div className="cw-motion-dock-ref-strip" data-dock-ref-strip="true">
                    {attachError && (
                      <div className="cw-motion-dock-ref-error">
                        <span>{attachError}</span>
                        <button
                          type="button"
                          className="cw-motion-dock-ref-close"
                          aria-label={t("motion.region.clear")}
                          onClick={() => setAttachError(null)}
                        >
                          ×
                        </button>
                      </div>
                    )}
                    {attachedRefs.length > 0 && (
                      <div className="cw-motion-dock-ref-list" data-dock-ref-list="true">
                        {attachedRefs.map((refItem, idx) => (
                          <div
                            key={refItem.id}
                            className="cw-motion-dock-ref-card"
                            data-dock-ref-item={idx}
                          >
                            <div className="cw-motion-dock-ref-main is-static">
                              <span className="cw-motion-dock-ref-idx">#{idx + 1}</span>
                              <img
                                src={refItem.thumbDataUrl}
                                alt={refItem.name}
                                className="cw-motion-kit-ref-thumb"
                              />
                              <span className="cw-motion-dock-ref-name" title={refItem.name}>
                                {refItem.name}
                              </span>
                            </div>
                            <div className="cw-motion-dock-ref-actions">
                              <button
                                type="button"
                                className="cw-motion-dock-ref-close"
                                aria-label={t("motion.region.clear")}
                                onClick={() => {
                                  setAttachError(null);
                                  setAttachedRefs((prev) => {
                                    const next = prev.filter((item) => item.id !== refItem.id);
                                    attachedRefsRef.current = next;
                                    return next;
                                  });
                                }}
                              >
                                ×
                              </button>
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}

                {queuedTurns.length > 0 && (
                  <div className="cw-motion-chat-queue" data-motion-chat-queue="true">
                    {queuedTurns.map((item, idx) => {
                      const label =
                        item.prompt ||
                        item.refs.map((r) => r.name).join(", ") ||
                        t("motion.chat.promptAuto");
                      return (
                        <div
                          key={item.id}
                          className="cw-motion-chat-queue-item"
                          data-motion-chat-queue-item={idx}
                        >
                          <span className="cw-motion-chat-queue-badge">
                            {t("motion.chat.queuedBadge")}
                            {queuedTurns.length > 1 ? ` #${idx + 1}` : ""}
                          </span>
                          <span className="cw-motion-chat-queue-text" title={label}>
                            {label}
                          </span>
                          {item.refs.length > 0 && (
                            <span className="cw-motion-chat-queue-refs">
                              +{item.refs.length}
                            </span>
                          )}
                          {!generating && !saving && (
                            <button
                              type="button"
                              className="cw-motion-chat-queue-btn is-run"
                              data-motion-queue-run={item.id}
                              title={t("motion.chat.queueSendNow")}
                              aria-label={t("motion.chat.queueSendNow")}
                              onClick={() => handleRunQueuedTurn(item.id)}
                            >
                              ▶
                            </button>
                          )}
                          <button
                            type="button"
                            className="cw-motion-chat-queue-btn"
                            data-motion-queue-remove={item.id}
                            title={t("motion.chat.queueRemove")}
                            aria-label={t("motion.chat.queueRemove")}
                            onClick={() => handleRemoveQueuedTurn(item.id)}
                          >
                            ×
                          </button>
                        </div>
                      );
                    })}
                  </div>
                )}

                <textarea
                  ref={promptInputRef}
                  className="cw-motion-ai-dock-input"
                  rows={4}
                  disabled={saving}
                  style={
                    promptHeight !== null
                      ? { height: `${promptHeight}px`, maxHeight: "60vh" }
                      : undefined
                  }
                  placeholder={
                    generating
                      ? t("motion.chat.placeholderGenerating")
                      : t("motion.chat.placeholder")
                  }
                  value={aiPrompt}
                  onChange={(e) => {
                    userEditedPromptRef.current = true;
                    setAiPrompt(e.target.value);
                  }}
                  onKeyDown={(e) => {
                    if (e.key === "Escape" && !e.nativeEvent.isComposing) {
                      e.preventDefault();
                      e.stopPropagation();
                      if (headerMenu) {
                        setHeaderMenu(null);
                      }
                      e.currentTarget.blur();
                      return;
                    }
                    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                      e.preventDefault();
                      if (generating ? canQueueAi : canSubmitAi) {
                        void handleUnifiedAiSubmit();
                      }
                    }
                  }}
                />

                {agentModels.length > 0 && (
                  <div className="cw-motion-ai-dock-tools" onClick={(e) => e.stopPropagation()}>
                    <select
                      className="cw-motion-dock-select is-thinking"
                      aria-label={t("motion.ai.thinkingLabel")}
                      title={t("motion.ai.thinkingLabel")}
                      value={selectedThinking}
                      disabled={saving}
                      onChange={(e) => {
                        const next = e.target.value as MotionThinkingEffort;
                        setSelectedThinking(next);
                        try {
                          localStorage.setItem(MOTION_THINKING_STORAGE_KEY, next);
                        } catch {
                        }
                      }}
                    >
                      <option value="auto">{t("motion.ai.thinking.auto")}</option>
                      <option value="off">{t("motion.ai.thinking.off")}</option>
                      <option value="low">{t("motion.ai.thinking.low")}</option>
                      <option value="medium">{t("motion.ai.thinking.medium")}</option>
                      <option value="high">{t("motion.ai.thinking.high")}</option>
                    </select>
                  </div>
                )}

                <div className="cw-motion-ai-dock-input-row">
                  <button
                    type="button"
                    className={`cw-motion-dock-attach-btn${attachedRefs.length > 0 ? " is-active" : ""}`}
                    disabled={saving || attachingRef || attachedRefs.length >= MAX_CHAT_REFERENCE_IMAGES}
                    data-dock-attach-ref="true"
                    aria-label={t("motion.chat.attachRefTip")}
                    title={t("motion.chat.attachRefTip")}
                    onClick={() => {
                      setHeaderMenu(null);
                      setAttachError(null);
                      attachFileInputRef.current?.click();
                    }}
                  >
                    {attachingRef ? <span className="cw-motion-ai-spinner" /> : "+"}
                    {attachedRefs.length > 0 && (
                      <span className="cw-motion-dock-attach-count">{attachedRefs.length}</span>
                    )}
                  </button>
                  {agentModels.length > 0 && (
                    <select
                      className="cw-motion-dock-select is-model"
                      aria-label={t("motion.ai.modelLabel")}
                      value={selectedModelId}
                      disabled={saving}
                      onChange={(e) => {
                        const nextId = e.target.value;
                        setSelectedModelId(nextId);
                        try {
                          localStorage.setItem(MOTION_MODEL_STORAGE_KEY, nextId);
                        } catch {
                        }
                      }}
                    >
                      {agentModels.map((m) => (
                        <option key={m.id} value={m.id}>
                          {m.modelId}
                        </option>
                      ))}
                    </select>
                  )}
                  {generating ? (
                    <div className="cw-motion-dock-submit-group">
                      <button
                        type="button"
                        className="cw-motion-generate-btn cw-motion-dock-submit is-queue"
                        data-motion-chat-queue-btn="true"
                        disabled={!canQueueAi}
                        title={t("motion.chat.queueTip")}
                        onClick={() => void handleUnifiedAiSubmit()}
                      >
                        {t("motion.chat.queue")}
                      </button>
                      <button
                        type="button"
                        className="cw-motion-generate-btn cw-motion-dock-submit is-stop"
                        data-motion-chat-stop="true"
                        title={t("motion.chat.stop")}
                        onClick={handleStopChat}
                      >
                        ■ {t("motion.chat.stop")}
                      </button>
                    </div>
                  ) : (
                    <button
                      type="button"
                      className="cw-motion-generate-btn cw-motion-dock-submit"
                      data-motion-chat-send="true"
                      disabled={!canSubmitAi}
                      title={t("motion.chat.send")}
                      onClick={() => void handleUnifiedAiSubmit()}
                    >
                      {t("motion.chat.send")}
                    </button>
                  )}
                </div>
              </div>
            </div>
          </aside>
        )}

        <div ref={mainPaneRef} className="cw-motion-main-pane">
          <header className="cw-motion-header">
            <div className="cw-motion-title">
              {!chatOpen && (
                <button
                  type="button"
                  className="cw-motion-icon-btn"
                  data-toggle-chat="true"
                  title={t("motion.studio.toggleChat")}
                  aria-label={t("motion.studio.toggleChat")}
                  onClick={() => setChatOpen(true)}
                >
                  <svg
                    width="15"
                    height="15"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.8"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    aria-hidden="true"
                  >
                    <rect width="18" height="18" x="3" y="3" rx="2" />
                    <path d="M9 3v18" />
                  </svg>
                </button>
              )}
              <span className="cw-motion-title-text">
                {displayNodeTitle("motion", node.data.title, locale) || t("motion.editor.title")}
              </span>
              <span className="cw-motion-badge">
                {draft.width}×{draft.height} · {safeDuration.toFixed(1)}s
              </span>
              {status && <span className="cw-motion-badge is-status">{status}</span>}
            </div>

            <div className="cw-motion-actions" onClick={(e) => e.stopPropagation()}>
              <div className="cw-motion-menu-anchor">
                <button
                  type="button"
                  className={`cw-motion-header-pill${headerMenu === "templates" ? " is-active" : ""}`}
                  data-templates-trigger="true"
                  disabled={editLocked}
                  onClick={() => {
                    setHeaderMenu((m) => (m === "templates" ? null : "templates"));
                  }}
                >
                  {t("motion.studio.templates")} ▾
                </button>
                {headerMenu === "templates" && (
                  <div className="cw-motion-header-popover is-templates">
                    <div className="cw-motion-popover-scroll">
                      {MOTION_PRESETS.map((preset) => (
                        <button
                          key={preset.id}
                          type="button"
                          className={`cw-motion-preset-card${draft.presetId === preset.id ? " is-selected" : ""}`}
                          data-preset-id={preset.id}
                          onClick={() => {
                            const next = preset.build();
                            commitDraft((prev) => ({
                              ...next,
                              ...(prev.audioVolume !== undefined ? { audioVolume: prev.audioVolume } : {}),
                              ...(prev.videoAudioVolume !== undefined ? { videoAudioVolume: prev.videoAudioVolume } : {}),
                              ...(prev.inputs?.length ? { inputs: prev.inputs } : {}),
                            }));
                            setSelectedElementIds([]);
                            setSelectedSegment(null);
                            setHeaderMenu(null);
                            setActionError(null);
                            setPlaying(false);
                            const nextT = pickInitialTimeForDraft(next);
                            timeRef.current = nextT;
                            setTime(nextT);
                            setStatus(t("motion.editor.presetApplied"));
                          }}
                        >
                          <strong>{t(preset.nameKey)}</strong>
                          <span>{t(preset.descKey)}</span>
                        </button>
                      ))}
                    </div>
                  </div>
                )}
              </div>

              <label className="cw-motion-ratio-select-wrap" title={t("motion.studio.ratio")}>
                <span className="cw-motion-ratio-prefix">{t("motion.studio.ratioLabel")}:</span>
                <select
                  className="cw-motion-header-select"
                  aria-label={t("motion.studio.ratio")}
                  data-ratio-select="true"
                  disabled={editLocked}
                  value={currentRatioKey}
                  onChange={(e) => {
                    const found = STUDIO_RATIO_PRESETS.find((p) => p.key === e.target.value);
                    if (!found) return;
                    commitDraft((prev) => ({
                      ...prev,
                      width: found.w,
                      height: found.h,
                    }));
                  }}
                >
                  {STUDIO_RATIO_PRESETS.map((preset) => (
                    <option key={preset.key} value={preset.key}>
                      {preset.label}
                    </option>
                  ))}
                  {isCustomRatio && (
                    <option value={currentRatioKey}>
                      {draft.width}×{draft.height}
                    </option>
                  )}
                </select>
              </label>

              <button
                type="button"
                data-motion-download-mp4="true"
                disabled={editLocked || exporting || !hasContent}
                onClick={() => void handleExport("download")}
              >
                {renderProgress !== null && renderMode === "download"
                  ? t("motion.editor.rendering", { percent: renderProgress })
                  : t("motion.editor.downloadMp4")}
              </button>
              <button
                type="button"
                className="is-primary"
                data-motion-export-canvas="true"
                disabled={editLocked || exporting || !hasContent}
                onClick={() => void handleExport("canvas")}
              >
                {renderProgress !== null && renderMode === "canvas"
                  ? t("motion.editor.rendering", { percent: renderProgress })
                  : t("motion.editor.exportCanvas")}
              </button>
              {renderProgress !== null && (
                <button
                  type="button"
                  className="cw-motion-cancel-render-btn"
                  data-motion-cancel-render="true"
                  onClick={handleCancelExport}
                >
                  {t("motion.editor.cancelRender")}
                </button>
              )}
              <button
                type="button"
                className={isDirty ? "is-dirty-save" : undefined}
                data-motion-save="true"
                data-motion-dirty={isDirty ? "true" : "false"}
                disabled={editLocked}
                onClick={() => void handleSave(true)}
              >
                {isDirty && !saving && <span className="cw-motion-dirty-dot" aria-hidden="true" />}
                {saving ? t("motion.editor.saving") : t("motion.editor.save")}
              </button>
              <button
                type="button"
                className={`cw-motion-icon-btn${inspectorOpen ? " is-active" : ""}`}
                data-toggle-inspector="true"
                title={t("motion.studio.toggleInspector")}
                aria-label={t("motion.studio.toggleInspector")}
                onClick={() => setInspectorOpen((v) => !v)}
              >
                <svg
                  width="15"
                  height="15"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.8"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  aria-hidden="true"
                >
                  <rect width="18" height="18" x="3" y="3" rx="2" />
                  <path d="M15 3v18" />
                </svg>
              </button>
              <button
                type="button"
                className="cw-motion-icon-btn is-close"
                data-motion-close="true"
                disabled={saving}
                aria-label={t("common.close")}
                title={
                  hasActiveBackgroundTask
                    ? t("motion.editor.closeContinueBgTip")
                    : t("common.close")
                }
                onClick={requestClose}
              >
                ×
              </button>
            </div>
          </header>

          <div className="cw-motion-middle-split">
            <div className="cw-motion-studio-stage">
              <div className="cw-motion-preview-wrap">
                <div
                  className="cw-motion-canvas-stage"
                  style={
                    {
                      "--stage-aspect": `${draft.width / Math.max(1, draft.height)}`,
                    } as React.CSSProperties
                  }
                >
                  {hasContent && draft.web && (
                    <MotionWebStage
                      web={draft.web}
                      duration={safeDuration}
                      fps={draft.fps || 30}
                      time={time}
                      playing={playing}
                      disabled={saving}
                      readOnly={generating}
                      clips={webClips}
                      mediaBindings={mediaBindings}
                      localFonts={localFonts}
                      selectedIds={selectedElementIds}
                      hoveredId={hoveredElementId}
                      onSelectIds={(ids) => handleSelectElementIds(ids, false)}
                      onHover={setHoveredElementId}
                      onPatchClip={handlePatchClip}
                      onPatchClips={handlePatchClips}
                      onDuplicateClip={handleDuplicateClip}
                      onDeleteClips={handleDeleteClips}
                      onUpdateNestedText={handleUpdateNestedText}
                      onComputedStylesChange={setComputedStyles}
                      onInlineEditingChange={setInlineEditing}
                      onScriptErrorChange={setStageScriptError}
                    />
                  )}
                </div>

                {!hasContent && (
                  <div className="cw-motion-empty-stage">
                    <strong>{t("motion.editor.emptyStageTitle")}</strong>
                    <p>{t("motion.studio.emptyStageHint")}</p>
                    <button
                      type="button"
                      className="cw-motion-empty-cta"
                      onClick={loadInteractiveTemplate}
                    >
                      {t("motion.editor.loadInteractive")}
                    </button>
                  </div>
                )}

                {actionError && <div className="cw-motion-error">{actionError}</div>}
              </div>
            </div>

            {inspectorOpen && (
              <aside
                className="cw-motion-inspector-pane"
                data-motion-inspector-pane="true"
                onClick={(e) => e.stopPropagation()}
              >
                <MotionInspectorPanel
                  draft={draft}
                  clips={webClips}
                  time={time}
                  busy={editLocked}
                  selectedClips={selectedClips}
                  hoveredElementId={hoveredElementId}
                  computedStyles={computedStyles}
                  connectedImages={connectedImages}
                  connectedVideos={connectedVideos}
                  connectedAudios={connectedAudios}
                  selectedStyleKey={selectedStyleKey}
                  onSelectStyleKey={setSelectedStyleKey}
                  onUpdateDraft={commitDraft}
                  onPatchClip={handlePatchClip}
                  onResetClip={handleResetClipOverrides}
                  onInsertText={handleInsertText}
                  onInsertMedia={handleInsertMedia}
                  onSelectIds={handleSelectElementIds}
                  onHoverElement={setHoveredElementId}
                />
              </aside>
            )}
          </div>

          <div
            className={`cw-motion-timeline-resizer${resizingSplit === "timeline" ? " is-dragging" : ""}`}
            role="separator"
            aria-orientation="horizontal"
            aria-label={t("motion.studio.resizeTimeline")}
            title={t("motion.studio.resizeTimeline")}
            data-timeline-resizer="true"
            onPointerDown={(e) => handleStartSplitResize("timeline", e)}
            onDoubleClick={() => handleResetSplitResize("timeline")}
          />

          <section
            ref={timelineDockRef}
            className="cw-motion-timeline-dock"
            data-motion-timeline-dock="true"
            style={timelineHeight !== null ? { height: `${timelineHeight}px` } : undefined}
            onClick={(e) => e.stopPropagation()}
          >
            <MotionTimelinePanel
              draft={draft}
              clips={webClips}
              time={time}
              playing={playing}
              busy={editLocked}
              selectedElementIds={selectedElementIds}
              selectedSegmentId={selectedSegment?.id ?? null}
              hoveredElementId={hoveredElementId}
              canUndo={historyMeta.canUndo}
              canRedo={historyMeta.canRedo}
              connectedAudios={connectedAudios}
              connectedVideos={connectedVideos}
              onTogglePlay={handleTogglePlay}
              onSeek={handleSeek}
              onUndo={handleUndo}
              onRedo={handleRedo}
              onSelectIds={handleSelectElementIds}
              onSelectSegment={(seg) => {
                if (seg) {
                  const segClipIds = new Set(seg.elementIds);
                  const segPacked = webClips
                    .filter((c) => segClipIds.has(c.id))
                    .map(toPackedClip);
                  const primary = pickPrimaryUnlockedClipForSegment(
                    { clips: segPacked },
                    safeDuration,
                  );
                  if (primary) {
                    handleSelectElementIds([primary.id], true);
                    return;
                  }
                }
                setSelectedSegment(seg);
                setSelectedElementIds([]);
                setHeaderMenu(null);
              }}
              onHover={setHoveredElementId}
              onPatchClip={handlePatchClip}
              onPatchClips={handlePatchClips}
              onMoveClipWithDuration={handleMoveClipWithDuration}
              onSplitSelected={handleSplitSelected}
              onDeleteSelected={handleDeleteSelected}
              onChangeDuration={handleChangeDuration}
            />
          </section>
        </div>
        {confirmCloseOpen && (
          <div
            className="cw-motion-confirm-backdrop"
            data-motion-unsaved-dialog="true"
            role="alertdialog"
            aria-modal="true"
            aria-label={t("motion.editor.unsavedTitle")}
            onPointerDown={(e) => e.stopPropagation()}
            onClick={(e) => {
              e.stopPropagation();
              if (e.target === e.currentTarget && !saving) setConfirmCloseOpen(false);
            }}
          >
            <div className="cw-motion-confirm-card">
              <h3>{t("motion.editor.unsavedTitle")}</h3>
              <p>{t("motion.editor.unsavedBody")}</p>
              {actionError && <div className="cw-motion-error">{actionError}</div>}
              <div className="cw-motion-confirm-actions">
                <button
                  type="button"
                  data-motion-unsaved-keep="true"
                  disabled={saving}
                  onClick={() => setConfirmCloseOpen(false)}
                >
                  {t("motion.editor.keepEditing")}
                </button>
                <button
                  type="button"
                  className="is-danger"
                  data-motion-unsaved-discard="true"
                  disabled={saving}
                  onClick={() => {
                    setConfirmCloseOpen(false);
                    discardMotionRunIfIdle(runKey);
                    onClose();
                  }}
                >
                  {t("motion.editor.discardClose")}
                </button>
                <button
                  type="button"
                  className="is-primary"
                  data-motion-unsaved-save="true"
                  disabled={saving}
                  onClick={() => void handleSave(true)}
                >
                  {saving ? t("motion.editor.saving") : t("motion.editor.saveAndClose")}
                </button>
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
