import { useSyncExternalStore } from "react";
import {
  MOTION_STYLE_PRESETS,
  copyMotion,
  sanitizeMotionChatHistory,
  type MotionData,
  type MotionInputData,
  type MotionStylePresetKey,
} from "./motionPresets.ts";
import { assetSource } from "../../backend/assetSource.ts";
import type { LinkedMediaResult } from "../canvas/linkedResults.ts";
import { translate } from "../../i18n/messages.ts";
import type { MessageKey } from "../../i18n/types.ts";
import type { MotionDirectorMessage } from "./MotionDirectorChat.tsx";
import {
  downloadWebMotionRenderBlob,
  resolveMotionImageRefs,
  resolveMotionTextRefs,
  resolveMotionVideoRefs,
  runWebMotionRenderJob,
  streamMotionDirectorChat,
  type MotionAgentModelOption,
  type MotionChatToolCall,
  type MotionThinkingEffort,
} from "./motionGenerate.ts";
import {
  copyMotionWebDoc,
  mergeWebDocOverrides,
  parseWebDocStructure,
} from "./motionWebDoc.ts";

export interface MotionChatAttachment {
  id: string;
  name: string;
  thumbDataUrl: string;
  imageDataUrl: string;
  svgSource?: string;
}

export interface QueuedMotionTurn {
  id: string;
  prompt: string;
  refs: MotionChatAttachment[];
  styleKey: MotionStylePresetKey | null;
  selectedIds: string[];
  modelId: string;
  thinking: MotionThinkingEffort;
}

export interface MotionNodeRunSnapshot {
  key: string;
  projectId: string;
  nodeId: string;
  draft: MotionData;
  savedSig: string;
  historyPast: MotionData[];
  historyFuture: MotionData[];
  chatMessages: MotionDirectorMessage[];
  queuedTurns: QueuedMotionTurn[];
  generating: boolean;
  aiPrompt: string;
  attachedRefs: MotionChatAttachment[];
  selectedStyleKey: MotionStylePresetKey | null;
  renderProgress: number | null;
  renderMode: "canvas" | "download" | null;
  status: string | null;
  actionError: string | null;
  version: number;
}

export interface MotionNodeBackgroundStatus {
  generating: boolean;
  queuedCount: number;
  renderProgress: number | null;
  renderMode: "canvas" | "download" | null;
}

export interface MotionAiRunEnv {
  projectId?: string;
  locale: string;
  t: (key: MessageKey, params?: Record<string, string | number>) => string;
  agentModels: MotionAgentModelOption[];
  connectedInputs: MotionInputData[];
  connectedImages: MotionInputData[];
  connectedVideos: MotionInputData[];
  connectedAudios: MotionInputData[];
  stageScriptError: string | null;
  persistMotion: (motion: MotionData) => Promise<boolean>;
  streamChatFn?: typeof streamMotionDirectorChat;
}

export interface MotionExportRunEnv {
  projectId?: string;
  nodeTitle: string;
  t: (key: MessageKey, params?: Record<string, string | number>) => string;
  persistMotion: (motion: MotionData) => Promise<boolean>;
  prepareRender: (motion: MotionData) => Promise<(result: LinkedMediaResult) => Promise<boolean>>;
  runRenderJobFn?: typeof runWebMotionRenderJob;
  downloadBlobFn?: typeof downloadWebMotionRenderBlob;
}

interface InternalRunEntry {
  snapshot: MotionNodeRunSnapshot;
  persistedBaseline: MotionData;
  chatAbort: AbortController | null;
  renderAbort: AbortController | null;
  posterCache: Map<string, string>;
  lastAiEnv: MotionAiRunEnv | null;
  hasUnpersistedResult: boolean;
  resetInFlight: boolean;
  detached: boolean;
  disposed: boolean;
}

const entries = new Map<string, InternalRunEntry>();
const nodeListeners = new Map<string, Set<() => void>>();
const globalListeners = new Set<() => void>();

export function motionRunKey(projectId: string | undefined, nodeId: string): string {
  return `${projectId || "local"}:${nodeId}`;
}

export function motionPersistSignature(motion: MotionData): string {
  return JSON.stringify({
    width: motion.width,
    height: motion.height,
    fps: motion.fps,
    duration: motion.duration,
    presetId: motion.presetId ?? null,
    audioVolume: motion.audioVolume ?? 1,
    videoAudioVolume: motion.videoAudioVolume ?? 1,
    web: motion.web ?? null,
    inputs: (motion.inputs ?? []).map((e) => ({
      id: e.id,
      assetId: e.resource.assetId ?? null,
      src: e.resource.src ?? null,
    })),
    chatHistory: motion.chatHistory ?? [],
  });
}

export function buildPersistableMotionData(
  base: MotionData,
  messages: readonly MotionDirectorMessage[],
): MotionData {
  const chatHistory = sanitizeMotionChatHistory(messages);
  const copy = copyMotion(base);
  if (chatHistory.length > 0) {
    copy.chatHistory = chatHistory;
  } else {
    delete copy.chatHistory;
  }
  return copy;
}

function emitChange(key: string) {
  const listeners = nodeListeners.get(key);
  if (listeners) {
    for (const fn of Array.from(listeners)) fn();
  }
  for (const fn of Array.from(globalListeners)) fn();
}

function patchEntry(
  entry: InternalRunEntry,
  updater: (prev: MotionNodeRunSnapshot) => MotionNodeRunSnapshot,
): MotionNodeRunSnapshot {
  const next = updater(entry.snapshot);
  entry.snapshot = { ...next, version: entry.snapshot.version + 1 };
  emitChange(entry.snapshot.key);
  return entry.snapshot;
}

export function isMotionRunActive(snap: MotionNodeRunSnapshot | null | undefined): boolean {
  if (!snap) return false;
  return snap.generating || snap.renderProgress !== null;
}

export function getMotionRunSnapshot(
  projectId: string | undefined,
  nodeId: string,
): MotionNodeRunSnapshot | null {
  const entry = entries.get(motionRunKey(projectId, nodeId));
  return entry && !entry.disposed ? entry.snapshot : null;
}

function mergeMotionInputs(
  current: readonly MotionInputData[] | undefined,
  persisted: readonly MotionInputData[] | undefined,
): MotionInputData[] | undefined {
  const base = [...(persisted ?? [])];
  const seen = new Set(base.map((item) => item.id));
  for (const item of current ?? []) {
    if (!seen.has(item.id) && !item.resource.nodeId && base.length < 16) {
      seen.add(item.id);
      base.push(item);
    }
  }
  return base.length > 0 ? base : undefined;
}

export function attachMotionRun(params: {
  projectId?: string;
  nodeId: string;
  persistedMotion: MotionData;
  defaultPrompt?: string;
  notify?: boolean;
}): MotionNodeRunSnapshot {
  const key = motionRunKey(params.projectId, params.nodeId);
  const existing = entries.get(key);
  if (
    existing &&
    !existing.disposed &&
    (isMotionRunActive(existing.snapshot) ||
      existing.hasUnpersistedResult ||
      existing.resetInFlight ||
      existing.snapshot.queuedTurns.length > 0)
  ) {
    existing.detached = false;
    const mergedInputs = mergeMotionInputs(existing.snapshot.draft.inputs, params.persistedMotion.inputs);
    const curInputsSig = JSON.stringify(existing.snapshot.draft.inputs ?? []);
    const nextInputsSig = JSON.stringify(mergedInputs ?? []);
    if (!existing.hasUnpersistedResult) {
      existing.persistedBaseline = copyMotion(params.persistedMotion);
    }
    if (curInputsSig !== nextInputsSig) {
      const updated = {
        ...existing.snapshot.draft,
        ...(mergedInputs ? { inputs: mergedInputs } : {}),
      };
      if (!mergedInputs) delete updated.inputs;
      existing.snapshot = {
        ...existing.snapshot,
        draft: updated,
        version: existing.snapshot.version + 1,
      };
      if (params.notify) emitChange(key);
    }
    return existing.snapshot;
  }
  const initialDraft = copyMotion(params.persistedMotion);
  const initialChat = sanitizeMotionChatHistory(params.persistedMotion.chatHistory);
  const initialBaseline = buildPersistableMotionData(initialDraft, initialChat);
  const initialSavedSig = motionPersistSignature(initialBaseline);
  const snapshot: MotionNodeRunSnapshot = {
    key,
    projectId: params.projectId || "local",
    nodeId: params.nodeId,
    draft: initialDraft,
    savedSig: initialSavedSig,
    historyPast: [],
    historyFuture: [],
    chatMessages: initialChat,
    queuedTurns: [],
    generating: false,
    aiPrompt: params.defaultPrompt ?? "",
    attachedRefs: [],
    selectedStyleKey: null,
    renderProgress: null,
    renderMode: null,
    status: null,
    actionError: null,
    version: (existing?.snapshot.version ?? 0) + 1,
  };
  entries.set(key, {
    snapshot,
    persistedBaseline: copyMotion(initialBaseline),
    chatAbort: null,
    renderAbort: null,
    posterCache: existing?.posterCache ?? new Map(),
    lastAiEnv: null,
    hasUnpersistedResult: false,
    resetInFlight: false,
    detached: false,
    disposed: false,
  });
  if (params.notify) {
    emitChange(key);
  }
  return snapshot;
}

export function updateMotionRun(
  key: string,
  updater: (prev: MotionNodeRunSnapshot) => MotionNodeRunSnapshot,
): MotionNodeRunSnapshot | null {
  const entry = entries.get(key);
  if (!entry || entry.disposed) return null;
  return patchEntry(entry, updater);
}

export function markMotionRunSaved(key: string, savedSig: string, status?: string | null): void {
  const entry = entries.get(key);
  if (!entry || entry.disposed) return;
  entry.hasUnpersistedResult = false;
  entry.persistedBaseline = buildPersistableMotionData(entry.snapshot.draft, entry.snapshot.chatMessages);
  patchEntry(entry, (prev) => ({
    ...prev,
    savedSig,
    ...(status !== undefined ? { status } : {}),
  }));
}

export async function resetMotionConversation(
  key: string,
  options: {
    nextPrompt: string;
    persistMotion: (motion: MotionData) => Promise<boolean>;
    failureMessage: string;
  },
): Promise<boolean> {
  const entry = entries.get(key);
  if (!entry || entry.disposed || entry.resetInFlight || entry.snapshot.generating) return false;
  entry.resetInFlight = true;
  const clearedPersisted = buildPersistableMotionData(entry.persistedBaseline, []);
  const clearedSig = motionPersistSignature(clearedPersisted);
  patchEntry(entry, (prev) => ({
    ...prev,
    actionError: null,
    status: null,
  }));
  let ok = false;
  let errorText: string | null = null;
  try {
    ok = (await options.persistMotion(copyMotion(clearedPersisted))) !== false;
  } catch (reason) {
    ok = false;
    errorText = reason instanceof Error && reason.message ? reason.message : options.failureMessage;
  } finally {
    entry.resetInFlight = false;
  }
  const live = entries.get(key);
  if (!live || live !== entry || live.disposed || live.snapshot.generating) {
    pruneEntryIfDetachedAndIdle(key);
    return ok;
  }
  if (!ok) {
    patchEntry(live, (prev) => ({
      ...prev,
      actionError: errorText || options.failureMessage,
    }));
    return false;
  }
  live.persistedBaseline = copyMotion(clearedPersisted);
  live.hasUnpersistedResult = false;
  patchEntry(live, (prev) => {
    const nextDraft = buildPersistableMotionData(prev.draft, []);
    return {
      ...prev,
      draft: nextDraft,
      savedSig: clearedSig,
      chatMessages: [],
      queuedTurns: [],
      aiPrompt: options.nextPrompt,
      actionError: null,
      status: null,
    };
  });
  pruneEntryIfDetachedAndIdle(key);
  return true;
}

function pruneEntryIfDetachedAndIdle(key: string): void {
  const entry = entries.get(key);
  if (!entry || !entry.detached) return;
  if (
    isMotionRunActive(entry.snapshot) ||
    entry.hasUnpersistedResult ||
    entry.resetInFlight ||
    entry.snapshot.queuedTurns.length > 0
  ) {
    return;
  }
  if ((nodeListeners.get(key)?.size ?? 0) > 0) return;
  entries.delete(key);
  emitChange(key);
}

export function detachMotionRunIfIdle(key: string): void {
  const entry = entries.get(key);
  if (!entry) return;
  entry.detached = true;
  if (
    isMotionRunActive(entry.snapshot) ||
    entry.hasUnpersistedResult ||
    entry.resetInFlight ||
    entry.snapshot.queuedTurns.length > 0
  ) {
    return;
  }
  entries.delete(key);
  emitChange(key);
}

export function discardMotionRunIfIdle(key: string): void {
  const entry = entries.get(key);
  if (!entry) return;
  if (isMotionRunActive(entry.snapshot)) return;
  entry.hasUnpersistedResult = false;
  entries.delete(key);
  emitChange(key);
}

export function enqueueMotionAiTurn(key: string, turn: QueuedMotionTurn): void {
  const entry = entries.get(key);
  if (!entry || entry.disposed) return;
  patchEntry(entry, (prev) => ({
    ...prev,
    queuedTurns: [...prev.queuedTurns, turn],
    aiPrompt: "",
    attachedRefs: [],
  }));
}

export function removeQueuedMotionTurn(key: string, turnId: string): void {
  const entry = entries.get(key);
  if (!entry || entry.disposed) return;
  patchEntry(entry, (prev) => ({
    ...prev,
    queuedTurns: prev.queuedTurns.filter((item) => item.id !== turnId),
  }));
}

export function stopMotionAiTurn(key: string): void {
  const entry = entries.get(key);
  if (!entry) return;
  entry.chatAbort?.abort();
}

export function cancelMotionExport(key: string): void {
  const entry = entries.get(key);
  if (!entry) return;
  entry.renderAbort?.abort();
}

export function runQueuedMotionTurn(key: string, turnId: string, env: MotionAiRunEnv): void {
  const entry = entries.get(key);
  if (!entry || entry.disposed || entry.snapshot.generating) return;
  const target = entry.snapshot.queuedTurns.find((item) => item.id === turnId);
  if (!target) return;
  patchEntry(entry, (prev) => ({
    ...prev,
    queuedTurns: prev.queuedTurns.filter((item) => item.id !== turnId),
  }));
  void startMotionAiTurn(key, target, env);
}

export async function startMotionAiTurn(
  key: string,
  turn: QueuedMotionTurn,
  env: MotionAiRunEnv,
  _continueChain = false,
): Promise<void> {
  const entry = entries.get(key);
  if (!entry || entry.disposed) return;
  if (entry.snapshot.generating && !_continueChain) {
    enqueueMotionAiTurn(key, turn);
    return;
  }
  entry.lastAiEnv = env;

  const { t, locale, agentModels, connectedInputs, connectedImages, connectedVideos, connectedAudios } = env;
  const rawInstruction = turn.prompt.trim();
  const effectiveModelId = turn.modelId || agentModels[0]?.id || "";
  const selectedModel = agentModels.find((m) => m.id === effectiveModelId);
  const supportsImages = Boolean(selectedModel?.inputModalities?.includes("image"));
  const stylePreset = turn.styleKey
    ? MOTION_STYLE_PRESETS.find((preset) => preset.textKey === turn.styleKey) ?? null
    : null;
  const activeStyleLabel = stylePreset ? t(stylePreset.labelKey) : undefined;
  const refsForTurn = turn.refs;
  const refSummaryName =
    refsForTurn.length > 0
      ? refsForTurn
          .map((r) => r.name)
          .join(", ")
          .slice(0, 120)
      : undefined;
  const userDisplayText =
    rawInstruction || activeStyleLabel || refSummaryName || t("motion.chat.promptAuto");

  const currentDraft = entry.snapshot.draft;
  const latestClips = mergeWebDocOverrides(
    parseWebDocStructure(currentDraft.web?.html),
    currentDraft.web?.overrides,
    Math.max(1, currentDraft.duration || 10),
  );
  const turnSelectedClips =
    turn.selectedIds.length > 0
      ? latestClips.filter((c) => turn.selectedIds.includes(c.id))
      : [];
  const effectiveSelectedIds = turnSelectedClips.map((c) => c.id);
  const contextLabel =
    turnSelectedClips.length > 1
      ? t("motion.chat.contextSelectedMulti", { count: turnSelectedClips.length })
      : turnSelectedClips.length === 1
        ? t("motion.chat.contextSelected", { name: turnSelectedClips[0].name })
        : undefined;

  const historyMessages: Array<{ role: "user" | "assistant"; content: string }> =
    entry.snapshot.chatMessages
      .filter((msg) => msg.text.trim().length > 0 && msg.status !== "error" && msg.status !== "aborted")
      .map((msg) => ({ role: msg.role, content: msg.text.trim() }))
      .slice(-23);
  historyMessages.push({ role: "user", content: userDisplayText });

  const baseId = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`;
  const userMsgId = `u-${baseId}`;
  const assistantMsgId = `a-${baseId}`;

  const controller = new AbortController();
  entry.chatAbort = controller;

  const updateMsg = (
    updater: (prev: MotionDirectorMessage) => MotionDirectorMessage,
  ) => {
    if (entry.disposed) return;
    patchEntry(entry, (prev) => ({
      ...prev,
      chatMessages: prev.chatMessages.map((m) => (m.id === assistantMsgId ? updater(m) : m)),
    }));
  };

  patchEntry(entry, (prev) => ({
    ...prev,
    generating: true,
    actionError: null,
    status: null,
    chatMessages: [
      ...prev.chatMessages,
      {
        id: userMsgId,
        role: "user",
        text: userDisplayText,
        contextLabel,
        styleLabel: activeStyleLabel,
        referenceThumb: refsForTurn[0]?.thumbDataUrl,
        referenceName: refSummaryName,
        referenceAttachments:
          refsForTurn.length > 0
            ? refsForTurn.map((r) => ({ thumbDataUrl: r.thumbDataUrl, name: r.name }))
            : undefined,
        status: "complete",
      },
      {
        id: assistantMsgId,
        role: "assistant",
        text: "",
        tools: [],
        thinking: turn.thinking !== "off",
        status: "streaming",
      },
    ],
  }));

  const styleDirective = turn.styleKey ? translate("en-US", turn.styleKey) : undefined;
  let turnHistoryPushed = false;
  let turnWebUpdated = false;
  let receivedDone = false;
  let receivedText = false;
  let turnErrored = false;

  try {
    const texts = await resolveMotionTextRefs(connectedInputs, controller.signal);
    const needImageDecode =
      supportsImages &&
      connectedImages.some((e) => !entry.posterCache.has(`img:${e.resource.assetId || e.resource.src || e.id}`));
    const needVideoDecode =
      supportsImages &&
      connectedVideos.some((e) => !entry.posterCache.has(`vid:${e.resource.assetId || e.resource.src || e.id}`));
    const images = await resolveMotionImageRefs(connectedInputs, needImageDecode, controller.signal);
    const videos = await resolveMotionVideoRefs(connectedInputs, needVideoDecode, controller.signal);
    images.forEach((item, idx) => {
      const srcEntry = connectedImages[idx];
      const cacheKey = `img:${srcEntry?.resource.assetId || srcEntry?.resource.src || item.id}`;
      if (item.dataUrl) {
        entry.posterCache.set(cacheKey, item.dataUrl);
      } else if (supportsImages && entry.posterCache.has(cacheKey)) {
        item.dataUrl = entry.posterCache.get(cacheKey);
      }
    });
    videos.forEach((item, idx) => {
      const srcEntry = connectedVideos[idx];
      const cacheKey = `vid:${srcEntry?.resource.assetId || srcEntry?.resource.src || item.id}`;
      if (item.dataUrl) {
        entry.posterCache.set(cacheKey, item.dataUrl);
      } else if (supportsImages && entry.posterCache.has(cacheKey)) {
        item.dataUrl = entry.posterCache.get(cacheKey);
      }
    });

    const streamFn = env.streamChatFn ?? streamMotionDirectorChat;
    await streamFn(
      {
        ...(env.projectId ? { projectId: env.projectId } : {}),
        messages: historyMessages,
        modelId: effectiveModelId || undefined,
        thinking: turn.thinking,
        language: locale === "en-US" ? "en-US" : "zh-CN",
        width: entry.snapshot.draft.width,
        height: entry.snapshot.draft.height,
        fps: entry.snapshot.draft.fps,
        duration: entry.snapshot.draft.duration,
        currentWeb: entry.snapshot.draft.web ? copyMotionWebDoc(entry.snapshot.draft.web) : undefined,
        selectedElementIds: effectiveSelectedIds.length > 0 ? effectiveSelectedIds : undefined,
        ...(env.stageScriptError ? { scriptError: env.stageScriptError } : {}),
        texts: texts.map((item) => ({ title: item.title, content: item.content })),
        images: images.map((item, idx) => {
          const srcEntry = connectedImages[idx];
          const rawSrc = srcEntry?.resource.src;
          const renderableSrc =
            typeof rawSrc === "string" && (rawSrc.startsWith("/") || rawSrc.startsWith("data:"))
              ? rawSrc
              : undefined;
          return {
            id: srcEntry?.id || item.id,
            ...(srcEntry?.resource.assetId ? { assetId: srcEntry.resource.assetId } : {}),
            ...(srcEntry?.resource.mimeType ? { mimeType: srcEntry.resource.mimeType } : {}),
            title: item.title,
            width: item.width,
            height: item.height,
            ...(renderableSrc ? { src: renderableSrc } : {}),
            dataUrl: item.dataUrl,
          };
        }),
        videos: videos.map((item, idx) => {
          const srcEntry = connectedVideos[idx];
          const rawSrc = srcEntry?.resource.src;
          const renderableSrc =
            typeof rawSrc === "string" && (rawSrc.startsWith("/") || rawSrc.startsWith("data:"))
              ? rawSrc
              : undefined;
          return {
            id: srcEntry?.id || item.id,
            ...(srcEntry?.resource.assetId ? { assetId: srcEntry.resource.assetId } : {}),
            ...(srcEntry?.resource.mimeType ? { mimeType: srcEntry.resource.mimeType } : {}),
            title: item.title,
            width: item.width,
            height: item.height,
            durationSeconds: item.durationSeconds,
            ...(renderableSrc ? { src: renderableSrc } : {}),
            dataUrl: item.dataUrl,
          };
        }),
        audioTitles: connectedAudios.map((a) => a.resource.title),
        ...(styleDirective ? { styleDirective } : {}),
        ...(refsForTurn.length > 0
          ? {
              referenceImages: refsForTurn.map((r) => ({
                name: r.name,
                imageDataUrl: r.imageDataUrl,
                ...(r.svgSource ? { svgSource: r.svgSource } : {}),
              })),
              styleApplyLayout: true,
            }
          : {}),
      },
      (event) => {
        if (controller.signal.aborted || entry.disposed) return;

        if (event.type === "thinking") {
          updateMsg((msg) => ({ ...msg, thinking: true }));
          return;
        }

        if (event.type === "delta") {
          if (event.text.trim()) receivedText = true;
          updateMsg((msg) => ({
            ...msg,
            thinking: false,
            text: msg.text + event.text,
          }));
          return;
        }

        if (event.type === "tool_start") {
          const newTool: MotionChatToolCall = {
            id: event.id,
            name: event.name,
            arguments: event.arguments,
            status: "running",
          };
          updateMsg((msg) => {
            const existing = msg.tools ?? [];
            const idx = existing.findIndex((item) => item.id === event.id);
            const nextTools =
              idx >= 0
                ? existing.map((item, i) =>
                    i === idx
                      ? {
                          ...item,
                          name: event.name || item.name,
                          arguments: event.arguments ?? item.arguments,
                          status: "running" as const,
                        }
                      : item,
                  )
                : [...existing, newTool];
            return { ...msg, thinking: false, tools: nextTools };
          });
          return;
        }

        if (event.type === "tool_progress") {
          updateMsg((msg) => {
            const existing = msg.tools ?? [];
            const idx = existing.findIndex((item) => item.id === event.id);
            if (idx < 0) return { ...msg, thinking: false };
            const nextTools = existing.map((item, i) =>
              i === idx
                ? {
                    ...item,
                    ...(event.summary !== undefined ? { summary: event.summary } : {}),
                    ...(event.arguments !== undefined ? { arguments: event.arguments } : {}),
                  }
                : item,
            );
            return { ...msg, thinking: false, tools: nextTools };
          });
          return;
        }

        if (event.type === "tool_end") {
          updateMsg((msg) => {
            const existing = msg.tools ?? [];
            const idx = existing.findIndex((item) => item.id === event.id);
            const updatedTool: MotionChatToolCall =
              idx >= 0
                ? {
                    ...existing[idx],
                    status: event.status,
                    summary: event.summary,
                    result: event.result,
                  }
                : {
                    id: event.id,
                    name: event.name,
                    status: event.status,
                    summary: event.summary,
                    result: event.result,
                  };
            const nextTools =
              idx >= 0
                ? existing.map((item, i) => (i === idx ? updatedTool : item))
                : [...existing, updatedTool];
            return { ...msg, tools: nextTools };
          });
          return;
        }

        if (event.type === "asset_registered") {
          patchEntry(entry, (prev) => {
            const curInputs = prev.draft.inputs ?? [];
            if (curInputs.length >= 16) return prev;
            if (curInputs.some((i) => i.id === event.slotId || (event.assetId && i.resource.assetId === event.assetId))) {
              return prev;
            }
            const nextEntry: MotionInputData = {
              id: event.slotId,
              resource: {
                id: event.slotId,
                kind: "image",
                title: event.title || event.slotId,
                src: env.projectId && event.assetId ? assetSource(env.projectId, event.assetId) : event.url,
                mimeType: event.mimeType || "image/png",
                assetId: event.assetId,
                ...(typeof event.width === "number" ? { width: event.width } : {}),
                ...(typeof event.height === "number" ? { height: event.height } : {}),
              },
            };
            return {
              ...prev,
              draft: {
                ...prev.draft,
                inputs: [...curInputs, nextEntry],
              },
            };
          });
          turnWebUpdated = true;
          return;
        }

        if (event.type === "web_update") {
          const nextDuration =
            Number.isFinite(event.duration) && event.duration > 0
              ? Math.max(1, Math.min(300, event.duration))
              : entry.snapshot.draft.duration;
          const nextWeb = copyMotionWebDoc(event.web);
          patchEntry(entry, (prev) => {
            let nextPast = prev.historyPast;
            let nextFuture = prev.historyFuture;
            if (!turnHistoryPushed) {
              nextPast = [...prev.historyPast, copyMotion(prev.draft)].slice(-40);
              nextFuture = [];
              turnHistoryPushed = true;
            }
            return {
              ...prev,
              historyPast: nextPast,
              historyFuture: nextFuture,
              draft: {
                ...prev.draft,
                presetId: undefined,
                web: nextWeb,
                duration: nextDuration,
              },
              chatMessages: prev.chatMessages.map((m) =>
                m.id === assistantMsgId ? { ...m, sceneUpdated: true } : m,
              ),
            };
          });
          turnWebUpdated = true;
          return;
        }

        if (event.type === "done") {
          receivedDone = true;
          const updated = Boolean(event.webUpdated || event.sceneUpdated || turnWebUpdated);
          updateMsg((msg) => ({
            ...msg,
            thinking: false,
            status: "complete",
            modelName: event.modelName || msg.modelName,
            sceneUpdated: updated || msg.sceneUpdated,
            text:
              msg.text.trim().length > 0
                ? msg.text
                : updated
                  ? t("motion.chat.appliedScene")
                  : msg.text,
          }));
          return;
        }

        if (event.type === "error") {
          receivedDone = true;
          turnErrored = true;
          patchEntry(entry, (prev) => ({
            ...prev,
            actionError: event.message,
            chatMessages: prev.chatMessages.map((msg) =>
              msg.id === assistantMsgId
                ? {
                    ...msg,
                    thinking: false,
                    status: "error",
                    text: msg.text ? `${msg.text}\n\n${event.message}` : event.message,
                    tools: msg.tools?.map((tool) =>
                      tool.status === "running" ? { ...tool, status: "failed" } : tool,
                    ),
                  }
                : msg,
            ),
          }));
        }
      },
      controller.signal,
    );

    if (!controller.signal.aborted && !entry.disposed) {
      if (!receivedDone) {
        const interruptedMsg = t("motion.chat.streamInterrupted");
        const hasResult = receivedText || turnWebUpdated;
        if (!hasResult) turnErrored = true;
        patchEntry(entry, (prev) => ({
          ...prev,
          actionError: hasResult ? prev.actionError : interruptedMsg,
          chatMessages: prev.chatMessages.map((msg) => {
            if (msg.id !== assistantMsgId) return msg;
            const msgHasResult = Boolean(msg.text.trim() || turnWebUpdated);
            return {
              ...msg,
              thinking: false,
              status: msgHasResult ? "complete" : "error",
              text: msgHasResult ? msg.text : interruptedMsg,
              sceneUpdated: turnWebUpdated || msg.sceneUpdated,
              tools: msg.tools?.map((tool) =>
                tool.status === "running" ? { ...tool, status: "failed" } : tool,
              ),
            };
          }),
        }));
      }
      const syncedDraft = buildPersistableMotionData(
        entry.snapshot.draft,
        entry.snapshot.chatMessages,
      );
      const syncedSig = motionPersistSignature(syncedDraft);
      patchEntry(entry, (prev) => ({ ...prev, draft: syncedDraft }));
      try {
        const ok = await env.persistMotion(copyMotion(syncedDraft));
        if (ok !== false && !entry.disposed) {
          entry.persistedBaseline = copyMotion(syncedDraft);
          entry.hasUnpersistedResult = false;
          patchEntry(entry, (prev) => ({
            ...prev,
            savedSig: syncedSig,
            status: turnWebUpdated ? t("motion.chat.sceneSynced") : prev.status,
          }));
        } else if (turnWebUpdated && !entry.disposed) {
          entry.hasUnpersistedResult = true;
        }
      } catch (persistErr) {
        if (turnWebUpdated && !entry.disposed) {
          entry.hasUnpersistedResult = true;
          patchEntry(entry, (prev) => ({
            ...prev,
            actionError: persistErr instanceof Error ? persistErr.message : String(persistErr),
          }));
        }
      }
    }
  } catch (reason) {
    if (!entry.disposed) {
      if (controller.signal.aborted) {
        updateMsg((msg) => ({
          ...msg,
          thinking: false,
          status: "aborted",
          tools: msg.tools?.map((tool) =>
            tool.status === "running" ? { ...tool, status: "failed" } : tool,
          ),
        }));
      } else {
        turnErrored = true;
        const msgText = reason instanceof Error ? reason.message : String(reason);
        patchEntry(entry, (prev) => ({
          ...prev,
          actionError: msgText,
          chatMessages: prev.chatMessages.map((msg) =>
            msg.id === assistantMsgId
              ? {
                  ...msg,
                  thinking: false,
                  status: "error",
                  text: msg.text ? `${msg.text}\n\n${msgText}` : msgText,
                  tools: msg.tools?.map((tool) =>
                    tool.status === "running" ? { ...tool, status: "failed" } : tool,
                  ),
                }
              : msg,
          ),
        }));
      }
      const syncedDraft = buildPersistableMotionData(
        entry.snapshot.draft,
        entry.snapshot.chatMessages,
      );
      const syncedSig = motionPersistSignature(syncedDraft);
      patchEntry(entry, (prev) => ({ ...prev, draft: syncedDraft }));
      try {
        const ok = await env.persistMotion(copyMotion(syncedDraft));
        if (ok !== false && !entry.disposed) {
          entry.persistedBaseline = copyMotion(syncedDraft);
          entry.hasUnpersistedResult = false;
          patchEntry(entry, (prev) => ({ ...prev, savedSig: syncedSig }));
        } else if (!entry.disposed) {
          entry.hasUnpersistedResult = true;
        }
      } catch {
        if (!entry.disposed) {
          entry.hasUnpersistedResult = true;
        }
      }
    }
  } finally {
    if (entry.chatAbort === controller) entry.chatAbort = null;
    const canAutoDequeue =
      !entry.disposed &&
      !controller.signal.aborted &&
      !turnErrored &&
      entry.snapshot.queuedTurns.length > 0;
    if (canAutoDequeue) {
      const [nextTurn, ...rest] = entry.snapshot.queuedTurns;
      patchEntry(entry, (prev) => ({
        ...prev,
        generating: true,
        queuedTurns: rest,
      }));
      const nextEnv = entry.lastAiEnv ?? env;
      queueMicrotask(() => {
        if (!entry.disposed) {
          void startMotionAiTurn(key, nextTurn, nextEnv, true);
        }
      });
    } else if (!entry.disposed) {
      patchEntry(entry, (prev) => ({ ...prev, generating: false }));
      pruneEntryIfDetachedAndIdle(key);
    }
  }
}

export async function startMotionExport(
  key: string,
  mode: "canvas" | "download",
  savedDraft: MotionData,
  env: MotionExportRunEnv,
): Promise<void> {
  const entry = entries.get(key);
  if (!entry || entry.disposed || entry.snapshot.renderProgress !== null) return;
  const controller = new AbortController();
  entry.renderAbort = controller;

  const savedDraftSig = motionPersistSignature(savedDraft);
  patchEntry(entry, (prev) => ({
    ...prev,
    draft: copyMotion(savedDraft),
    renderMode: mode,
    renderProgress: 0,
    actionError: null,
    status: null,
  }));

  try {
    const publish = mode === "canvas" ? await env.prepareRender(savedDraft) : null;
    if (mode === "canvas" && publish && !entry.disposed) {
      entry.persistedBaseline = copyMotion(savedDraft);
      entry.hasUnpersistedResult = false;
      patchEntry(entry, (prev) => ({ ...prev, savedSig: savedDraftSig }));
    }
    if (mode === "download") {
      const applied = await env.persistMotion(savedDraft);
      if (applied === false) {
        throw new Error(env.t("motion.editor.saveFailed"));
      }
      if (!entry.disposed) {
        entry.persistedBaseline = copyMotion(savedDraft);
        entry.hasUnpersistedResult = false;
        patchEntry(entry, (prev) => ({ ...prev, savedSig: savedDraftSig }));
      }
    }
    const runRender = env.runRenderJobFn ?? runWebMotionRenderJob;
    const { jobId } = await runRender(savedDraft, {
      projectId: env.projectId,
      signal: controller.signal,
      onProgress: (fraction) => {
        if (entry.disposed || controller.signal.aborted) return;
        patchEntry(entry, (prev) => ({
          ...prev,
          renderProgress: Math.round(fraction * 100),
        }));
      },
    });
    if (mode === "download") {
      const dlBlob = env.downloadBlobFn ?? downloadWebMotionRenderBlob;
      const blob = await dlBlob(jobId, controller.signal);
      if (typeof document !== "undefined" && typeof URL !== "undefined") {
        const url = URL.createObjectURL(blob);
        const link = document.createElement("a");
        link.href = url;
        link.download = `${(env.nodeTitle || "motion").replace(/[\\/:*?"<>|]/g, "_")}.mp4`;
        link.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      }
      if (!entry.disposed) {
        patchEntry(entry, (prev) => ({
          ...prev,
          status: env.t("motion.editor.downloadDone"),
        }));
      }
    } else if (publish) {
      const result: LinkedMediaResult = {
        kind: "video",
        motionRenderJobId: jobId,
        src: `/api/creation/motion/render-jobs/${encodeURIComponent(jobId)}/video`,
        mimeType: "video/mp4",
        title: env.t("motion.editor.renderTitle", { title: env.nodeTitle }),
        media: {
          width: savedDraft.width,
          height: savedDraft.height,
          durationSeconds: savedDraft.duration,
        },
      };
      const ok = await publish(result);
      if (ok && !entry.disposed) {
        patchEntry(entry, (prev) => ({
          ...prev,
          status: env.t("motion.editor.renderDone"),
        }));
      } else if (!ok && !entry.disposed) {
        patchEntry(entry, (prev) => ({
          ...prev,
          actionError: env.t("motion.editor.saveFailed"),
        }));
      }
    }
  } catch (reason) {
    if (!entry.disposed) {
      if (controller.signal.aborted) {
        patchEntry(entry, (prev) => ({
          ...prev,
          status: env.t("motion.editor.renderCancelled"),
        }));
      } else {
        patchEntry(entry, (prev) => ({
          ...prev,
          actionError: reason instanceof Error ? reason.message : String(reason),
        }));
      }
    }
  } finally {
    if (entry.renderAbort === controller) entry.renderAbort = null;
    if (!entry.disposed) {
      patchEntry(entry, (prev) => ({
        ...prev,
        renderProgress: null,
        renderMode: null,
      }));
      pruneEntryIfDetachedAndIdle(key);
    }
  }
}

export function abortMotionRun(projectId: string | undefined, nodeId: string): void {
  const key = motionRunKey(projectId, nodeId);
  const entry = entries.get(key);
  if (!entry) return;
  entry.disposed = true;
  entry.chatAbort?.abort();
  entry.renderAbort?.abort();
  entries.delete(key);
  emitChange(key);
}

export function abortMotionRunsNotInProject(activeProjectId: string): void {
  for (const [key, entry] of Array.from(entries.entries())) {
    if (entry.snapshot.projectId !== activeProjectId) {
      entry.disposed = true;
      entry.chatAbort?.abort();
      entry.renderAbort?.abort();
      entries.delete(key);
      emitChange(key);
    }
  }
}

export function abortMotionRunsMissingNodes(projectId: string, existingNodeIds: ReadonlySet<string>): void {
  for (const [key, entry] of Array.from(entries.entries())) {
    if (entry.snapshot.projectId === projectId && !existingNodeIds.has(entry.snapshot.nodeId)) {
      entry.disposed = true;
      entry.chatAbort?.abort();
      entry.renderAbort?.abort();
      entries.delete(key);
      emitChange(key);
    }
  }
}

export function subscribeMotionRun(key: string, listener: () => void): () => void {
  let set = nodeListeners.get(key);
  if (!set) {
    set = new Set();
    nodeListeners.set(key, set);
  }
  set.add(listener);
  return () => {
    const cur = nodeListeners.get(key);
    if (!cur) return;
    cur.delete(listener);
    if (cur.size === 0) {
      nodeListeners.delete(key);
      pruneEntryIfDetachedAndIdle(key);
    }
  };
}

export function subscribeAllMotionRuns(listener: () => void): () => void {
  globalListeners.add(listener);
  return () => {
    globalListeners.delete(listener);
  };
}

export function useMotionRunSnapshot(key: string): MotionNodeRunSnapshot | null {
  return useSyncExternalStore(
    (onChange) => subscribeMotionRun(key, onChange),
    () => {
      const entry = entries.get(key);
      return entry && !entry.disposed ? entry.snapshot : null;
    },
    () => null,
  );
}

const statusCache = new Map<string, { sig: string; value: MotionNodeBackgroundStatus | null }>();

function readNodeBackgroundStatus(nodeId: string): MotionNodeBackgroundStatus | null {
  let found: MotionNodeRunSnapshot | null = null;
  for (const entry of entries.values()) {
    if (!entry.disposed && entry.snapshot.nodeId === nodeId && isMotionRunActive(entry.snapshot)) {
      found = entry.snapshot;
      break;
    }
  }
  if (!found) {
    statusCache.delete(nodeId);
    return null;
  }
  const sig = `${found.generating ? 1 : 0}:${found.queuedTurns.length}:${found.renderProgress ?? "n"}:${found.renderMode ?? "n"}`;
  const cached = statusCache.get(nodeId);
  if (cached && cached.sig === sig) return cached.value;
  const value: MotionNodeBackgroundStatus = {
    generating: found.generating,
    queuedCount: found.queuedTurns.length,
    renderProgress: found.renderProgress,
    renderMode: found.renderMode,
  };
  statusCache.set(nodeId, { sig, value });
  return value;
}

export function useMotionNodeBackgroundStatus(
  nodeId: string,
  enabled: boolean,
): MotionNodeBackgroundStatus | null {
  return useSyncExternalStore(
    enabled ? subscribeAllMotionRuns : () => () => {},
    () => (enabled ? readNodeBackgroundStatus(nodeId) : null),
    () => null,
  );
}
