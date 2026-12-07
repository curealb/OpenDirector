import { headers, json, request, responseError } from "../../backend/api.ts";
import { parseAssetSource } from "../../backend/assetSource.ts";
import { resolveMediaSource } from "../../backend/creationClient.ts";
import { getActiveLocale, translate } from "../../i18n/messages.ts";
import type { MotionData, MotionInputData } from "./motionPresets.ts";
import type { MotionWebDoc } from "./motionWebDoc.ts";

async function resolveReadableSrc(src: string, signal?: AbortSignal): Promise<string> {
  if (!parseAssetSource(src)) return src;
  return resolveMediaSource(src, signal);
}

export type MotionThinkingEffort = "auto" | "off" | "low" | "medium" | "high";

export interface MotionAgentModelOption {
  id: string;
  modelId: string;
  inputModalities?: string[];
}

export interface ResolvedMotionTextRef {
  id: string;
  title: string;
  content: string;
}

export interface ResolvedMotionImageRef {
  id: string;
  title: string;
  width?: number;
  height?: number;
  dataUrl?: string;
}

export interface ResolvedMotionVideoRef {
  id: string;
  title: string;
  width?: number;
  height?: number;
  durationSeconds?: number;
  dataUrl?: string;
}

export async function listMotionAgentModels(
  signal?: AbortSignal,
): Promise<MotionAgentModelOption[]> {
  const models = await request<
    Array<{ id: string; kind: string; modelId: string; inputModalities?: string[] }>
  >("/model-configs", { signal });
  return models
    .filter((m) => m.kind === "agent")
    .map((m) => ({
      id: m.id,
      modelId: m.modelId,
      inputModalities: m.inputModalities,
    }));
}

export async function resolveMotionTextRefs(
  inputs: readonly MotionInputData[],
  signal?: AbortSignal,
): Promise<ResolvedMotionTextRef[]> {
  const texts: ResolvedMotionTextRef[] = [];
  for (const entry of inputs) {
    if (entry.resource.kind !== "text") continue;
    let content = entry.resource.text ?? "";
    if (!content && entry.resource.src) {
      try {
        const readable = await resolveReadableSrc(entry.resource.src, signal);
        const resp = await fetch(readable, { signal });
        if (resp.ok) content = await resp.text();
      } catch (err) {
        if (signal?.aborted) throw err;
      }
    }
    texts.push({
      id: entry.id,
      title: entry.resource.title,
      content: content.trim(),
    });
  }
  return texts;
}

async function thumbnailDataUrl(
  src: string,
  signal?: AbortSignal,
): Promise<{ width: number; height: number; dataUrl?: string } | null> {
  try {
    const readable = await resolveReadableSrc(src, signal);
    const resp = await fetch(readable, { signal });
    if (!resp.ok) return null;
    const blob = await resp.blob();
    const bitmap = await createImageBitmap(blob);
    try {
      const maxEdge = 512;
      const scale = Math.min(1, maxEdge / Math.max(1, bitmap.width, bitmap.height));
      const w = Math.max(1, Math.round(bitmap.width * scale));
      const h = Math.max(1, Math.round(bitmap.height * scale));
      const canvas = document.createElement("canvas");
      canvas.width = w;
      canvas.height = h;
      const ctx = canvas.getContext("2d");
      if (!ctx) return { width: bitmap.width, height: bitmap.height };
      ctx.drawImage(bitmap, 0, 0, w, h);
      return {
        width: bitmap.width,
        height: bitmap.height,
        dataUrl: canvas.toDataURL("image/jpeg", 0.78),
      };
    } finally {
      bitmap.close();
    }
  } catch (err) {
    if (signal?.aborted) throw err;
    return null;
  }
}

export async function resolveMotionImageRefs(
  inputs: readonly MotionInputData[],
  includeThumbnails: boolean,
  signal?: AbortSignal,
): Promise<ResolvedMotionImageRef[]> {
  const images: ResolvedMotionImageRef[] = [];
  for (const entry of inputs) {
    if (entry.resource.kind !== "image") continue;
    const meta =
      includeThumbnails && entry.resource.src
        ? await thumbnailDataUrl(entry.resource.src, signal)
        : null;
    images.push({
      id: entry.id,
      title: entry.resource.title,
      width: meta?.width ?? entry.resource.width,
      height: meta?.height ?? entry.resource.height,
      ...(meta?.dataUrl ? { dataUrl: meta.dataUrl } : {}),
    });
  }
  return images;
}

async function videoPosterDataUrl(
  src: string,
  durationSeconds?: number,
  signal?: AbortSignal,
): Promise<{ width: number; height: number; durationSeconds?: number; dataUrl?: string } | null> {
  try {
    const { ALL_FORMATS, BlobSource, CanvasSink, Input } = await import("mediabunny");
    const readable = await resolveReadableSrc(src, signal);
    const resp = await fetch(readable, { signal });
    if (!resp.ok) return null;
    const input = new Input({
      source: new BlobSource(await resp.blob()),
      formats: ALL_FORMATS,
    });
    try {
      const track = await input.getPrimaryVideoTrack();
      if (!track || !(await track.canDecode())) return null;
      const dur = await track.computeDuration().catch(() => durationSeconds);
      const maxEdge = 512;
      const scale = Math.min(1, maxEdge / Math.max(track.displayWidth || 1, track.displayHeight || 1));
      const w = Math.max(2, Math.round((track.displayWidth || 512) * scale));
      const h = Math.max(2, Math.round((track.displayHeight || 288) * scale));
      const sink = new CanvasSink(track, { width: w, height: h, fit: "contain", poolSize: 1 });
      const sampleAt = dur && dur > 0.4 ? Math.min(0.5, dur * 0.2) : 0;
      const wrapped = (await sink.getCanvas(sampleAt)) ?? (await sink.getCanvas(0));
      if (!wrapped) {
        return { width: track.displayWidth, height: track.displayHeight, durationSeconds: dur };
      }
      const canvas = document.createElement("canvas");
      canvas.width = w;
      canvas.height = h;
      const ctx = canvas.getContext("2d");
      if (!ctx) return { width: track.displayWidth, height: track.displayHeight, durationSeconds: dur };
      ctx.drawImage(wrapped.canvas, 0, 0, w, h);
      return {
        width: track.displayWidth,
        height: track.displayHeight,
        durationSeconds: dur,
        dataUrl: canvas.toDataURL("image/jpeg", 0.78),
      };
    } finally {
      input.dispose();
    }
  } catch (err) {
    if (signal?.aborted) throw err;
    return null;
  }
}

export async function resolveMotionVideoRefs(
  inputs: readonly MotionInputData[],
  includePosters: boolean,
  signal?: AbortSignal,
): Promise<ResolvedMotionVideoRef[]> {
  const videos: ResolvedMotionVideoRef[] = [];
  for (const entry of inputs) {
    if (entry.resource.kind !== "video") continue;
    const meta =
      includePosters && entry.resource.src
        ? await videoPosterDataUrl(entry.resource.src, entry.resource.durationSeconds, signal)
        : null;
    videos.push({
      id: entry.id,
      title: entry.resource.title,
      width: meta?.width ?? entry.resource.width,
      height: meta?.height ?? entry.resource.height,
      durationSeconds: meta?.durationSeconds ?? entry.resource.durationSeconds,
      ...(meta?.dataUrl ? { dataUrl: meta.dataUrl } : {}),
    });
  }
  return videos;
}

export interface MotionChatToolCall {
  id: string;
  name: string;
  arguments?: Record<string, unknown>;
  status: "running" | "complete" | "failed";
  summary?: string;
  result?: string;
}

export type MotionChatStreamEvent =
  | { type: "thinking" }
  | { type: "delta"; text: string }
  | { type: "tool_start"; id: string; name: string; arguments?: Record<string, unknown> }
  | {
      type: "tool_progress";
      id: string;
      name: string;
      summary?: string;
      arguments?: Record<string, unknown>;
    }
  | {
      type: "tool_end";
      id: string;
      name: string;
      status: "complete" | "failed";
      summary?: string;
      result?: string;
    }
  | {
      type: "asset_registered";
      slotId: string;
      assetId: string;
      url: string;
      title: string;
      mimeType?: string;
      width?: number;
      height?: number;
    }
  | { type: "web_update"; web: MotionWebDoc; duration: number }
  | {
      type: "done";
      modelId: string;
      modelName: string;
      toolCount: number;
      webUpdated?: boolean;
      sceneUpdated?: boolean;
    }
  | { type: "error"; message: string };

export async function streamMotionDirectorChat(
  payload: {
    projectId?: string;
    messages: Array<{ role: "user" | "assistant"; content: string }>;
    modelId?: string;
    thinking?: MotionThinkingEffort;
    language?: "zh-CN" | "en-US";
    width: number;
    height: number;
    fps: number;
    duration: number;
    currentWeb?: MotionWebDoc;
    selectedElementIds?: string[];
    scriptError?: string;
    skills?: string[];
    texts?: Array<{ title: string; content: string }>;
    images?: Array<{
      id?: string;
      assetId?: string;
      mimeType?: string;
      title: string;
      width?: number;
      height?: number;
      src?: string;
      dataUrl?: string;
    }>;
    videos?: Array<{
      id?: string;
      assetId?: string;
      mimeType?: string;
      title: string;
      width?: number;
      height?: number;
      durationSeconds?: number;
      src?: string;
      dataUrl?: string;
    }>;
    audioTitles?: string[];
    referenceImages?: Array<{
      name?: string;
      imageDataUrl: string;
      svgSource?: string;
    }>;
    styleApplyLayout?: boolean;
    styleDirective?: string;
  },
  onEvent: (event: MotionChatStreamEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const response = await fetch("/api/creation/motion/chat", {
    method: "POST",
    headers: {
      ...headers,
      "Content-Type": "application/json",
      Accept: "text/event-stream",
    },
    body: JSON.stringify(payload),
    signal,
  });
  if (!response.ok) {
    throw await responseError(response);
  }
  const reader = response.body?.getReader();
  if (!reader) {
    throw new Error(translate(getActiveLocale(), "motion.error.emptyStream"));
  }
  const decoder = new TextDecoder();
  let buffer = "";

  const flushFrame = (frame: string) => {
    const lines = frame.split(/\r?\n/);
    const dataLines: string[] = [];
    for (const line of lines) {
      if (line.startsWith("data:")) {
        dataLines.push(line.slice(5).trimStart());
      }
    }
    if (dataLines.length === 0) return;
    const raw = dataLines.join("\n").trim();
    if (!raw || raw === "[DONE]") return;
    try {
      const parsed = JSON.parse(raw) as MotionChatStreamEvent;
      if (parsed && typeof parsed.type === "string") {
        onEvent(parsed);
      }
    } catch {
    }
  };

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const parts = buffer.split(/\r?\n\r?\n/);
      buffer = parts.pop() ?? "";
      for (const frame of parts) {
        if (frame.trim()) flushFrame(frame);
      }
    }
    buffer += decoder.decode();
    if (buffer.trim()) flushFrame(buffer);
  } finally {
    reader.releaseLock();
  }
}

interface MotionRenderJobStatus {
  jobId: string;
  status: "queued" | "running" | "rendering" | "encoding" | "done" | "failed" | "cancelled";
  progress?: number;
  percent?: number;
  frame?: number;
  totalFrames?: number;
  error?: string | null;
}

function readRenderFraction(st: MotionRenderJobStatus): number {
  if (typeof st.progress === "number" && Number.isFinite(st.progress)) {
    return Math.max(0, Math.min(1, st.progress));
  }
  if (typeof st.percent === "number" && Number.isFinite(st.percent)) {
    return Math.max(0, Math.min(1, st.percent / 100));
  }
  return 0;
}

export async function runWebMotionRenderJob(
  motion: MotionData,
  options?: {
    projectId?: string;
    signal?: AbortSignal;
    onProgress?: (fraction: number) => void;
  },
): Promise<{ jobId: string }> {
  const signal = options?.signal;
  const onProgress = options?.onProgress;
  if (!motion.web || !motion.web.html.trim()) {
    throw new Error(translate(getActiveLocale(), "motion.error.emptyComposition"));
  }

  const mediaBindings = (motion.inputs ?? [])
    .filter(
      (entry) =>
        entry.resource.kind === "image" ||
        entry.resource.kind === "video" ||
        entry.resource.kind === "audio",
    )
    .map((entry) => {
      const parsed = parseAssetSource(entry.resource.src);
      const assetId = entry.resource.assetId || parsed?.assetId;
      const rawSrc = entry.resource.src || "";
      return {
        id: entry.id,
        ...(assetId ? { assetId } : {}),
        ...(entry.resource.mimeType ? { mimeType: entry.resource.mimeType } : {}),
        kind: entry.resource.kind as "image" | "video" | "audio",
        title: entry.resource.title || "",
        src: parsed ? "" : rawSrc,
      };
    });

  const startRes = await request<MotionRenderJobStatus>("/creation/motion/render-jobs", {
    ...json("POST", {
      ...(options?.projectId ? { projectId: options.projectId } : {}),
      web: motion.web,
      width: motion.width || 1920,
      height: motion.height || 1080,
      fps: motion.fps || 30,
      duration: motion.duration || 6,
      mediaBindings,
      audioVolume: motion.audioVolume ?? 1,
      videoAudioVolume: motion.videoAudioVolume ?? 1,
    }),
    signal,
  });

  const jobId = startRes.jobId;
  onProgress?.(readRenderFraction(startRes));

  const abortListener = () => {
    void fetch(`/api/creation/motion/render-jobs/${encodeURIComponent(jobId)}`, {
      method: "DELETE",
      headers,
    }).catch(() => {});
  };
  signal?.addEventListener("abort", abortListener, { once: true });

  try {
    while (true) {
      if (signal?.aborted) {
        throw new DOMException("Aborted", "AbortError");
      }
      await new Promise<void>((resolve, reject) => {
        const timer = window.setTimeout(() => {
          signal?.removeEventListener("abort", onAbort);
          resolve();
        }, 280);
        const onAbort = () => {
          window.clearTimeout(timer);
          reject(new DOMException("Aborted", "AbortError"));
        };
        signal?.addEventListener("abort", onAbort, { once: true });
      });

      const st = await request<MotionRenderJobStatus>(
        `/creation/motion/render-jobs/${encodeURIComponent(jobId)}`,
        { signal },
      );
      onProgress?.(readRenderFraction(st));
      if (st.status === "done") {
        onProgress?.(1);
        return { jobId };
      }
      if (st.status === "failed") {
        throw new Error(st.error || translate(getActiveLocale(), "motion.error.renderFailed"));
      }
      if (st.status === "cancelled") {
        throw new DOMException("Aborted", "AbortError");
      }
    }
  } finally {
    signal?.removeEventListener("abort", abortListener);
  }
}

export async function downloadWebMotionRenderBlob(
  jobId: string,
  signal?: AbortSignal,
): Promise<Blob> {
  const videoResp = await fetch(
    `/api/creation/motion/render-jobs/${encodeURIComponent(jobId)}/video`,
    { headers, signal },
  );
  if (!videoResp.ok) {
    throw await responseError(videoResp);
  }
  return await videoResp.blob();
}
