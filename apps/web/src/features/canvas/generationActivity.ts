import type { BackendTask } from "../../backend/generation.ts";
import type { GenerationJob } from "./generationHistory.ts";
import type { CanvasNode } from "../providers/model.ts";
import { expectedDuration } from "./generationDurations.ts";

/** Display ownership may differ from the source retained by task/history APIs. */
export function jobActivities(
  jobs: readonly GenerationJob[],
  documentId: string,
  nodes: readonly CanvasNode[] = [],
): ActiveGeneration[] {
  const byId = new Map(nodes.map((node) => [node.id, node]));
  return jobs.flatMap((job) => {
    // A node keeps its old media, or shows an empty frame, until the new result
    // has loaded; stay busy until then. Locally edited text has content but no
    // backend asset, and is not waiting for anything.
    const node = byId.get(job.nodeId);
    const shown = node?.data.backendAssetId;
    const empty = Boolean(node && !node.data.src && !node.data.text);
    const delivering = Boolean(
      job.status === "succeeded" &&
      job.deliveredAssetId &&
      (shown ? shown !== job.deliveredAssetId : empty),
    );
    const finishing = delivering || Boolean(
      job.toolTask &&
      job.status === "succeeded" &&
      job.toolTask.placement === "pending",
    );
    if (job.status !== "running" && !finishing) return [];
    const transcription = job.tool?.tool === "audio-transcribe";
    const kind =
      job.targetKind ??
      job.outputKind ??
      job.resultSource?.kind ??
      job.request?.kind ??
      "image";
    const runningPhase: GenerationPhase = transcription ? "transcribing" : "generating";
    const liveStage =
      job.liveStage === "queued" || job.liveStage === "running"
        ? job.liveStage
        : undefined;
    const phase: GenerationPhase = finishing
      ? "finishing"
      : job.activityPhase ??
        (job.taskId
          ? liveStage === "queued"
            ? "queued"
            : runningPhase
          : "preparing");
    return [
      {
        documentId,
        nodeId: job.targetNodeId ?? job.nodeId,
        startedAt: job.createdAt,
        expectedMs: transcription
          ? undefined
          : expectedDuration(job.durationKey ?? `tool:${job.tool?.tool}`, kind),
        phase,
        ...(typeof job.liveConfirmedAt === "number"
          ? { confirmedAt: job.liveConfirmedAt }
          : {}),
        ...(liveStage && phase !== "finishing"
          ? { serviceStage: liveStage }
          : {}),
      },
    ];
  });
}

/** Transient task activity, never part of the saved canvas or undo history. */
export type GenerationPhase =
  | "preparing"
  | "submitting"
  | "queued"
  | "generating"
  | "transcribing"
  | "finishing";

export type GenerationServiceStage = "queued" | "running";

import type { MessageKey } from "../../i18n/types.ts";

export const GENERATION_LABELS: Record<GenerationPhase, MessageKey> = {
  preparing: "generation.activity.preparing",
  submitting: "generation.activity.submitting",
  queued: "generation.activity.queued",
  generating: "generation.activity.generating",
  transcribing: "localModels.transcribing",
  finishing: "generation.activity.finishing",
};

export interface ActiveGeneration {
  documentId: string;
  nodeId: string;
  phase: GenerationPhase;
  /** Wall-clock start and expected duration, for the estimated progress ring. */
  startedAt?: number;
  expectedMs?: number;
  confirmedAt?: number;
  serviceStage?: GenerationServiceStage;
}

export interface NodeGenerationActivity {
  phase: GenerationPhase;
  count: number;
  startedAt?: number;
  expectedMs?: number;
  confirmedAt?: number;
  serviceStage?: GenerationServiceStage;
}

export function generationPhase(
  task: Pick<BackendTask, "status" | "phase"> & {
    liveStage?: "queued" | "running" | null;
  },
): GenerationPhase | null {
  if (task.status === "queued") return "queued";
  if (task.status !== "running") return null;
  switch (task.phase) {
    case "queued":
      return "queued";
    case "prepare":
      return "preparing";
    case "submit":
      return "submitting";
    case "download":
    case "check":
    case "save":
    case "adopt":
      return "finishing";
    default:
      return task.liveStage === "queued" ? "queued" : "generating";
  }
}

export const GENERATION_STALE_MS = 30_000;

export interface GenerationLiveness {
  stale: boolean;
  seconds: number;
}

export const GENERATION_LIVENESS_KEYS = {
  confirmed: "generation.activity.confirmed",
  stale: "generation.activity.stale",
} as const;

export function generationLabelKey(
  activity: NodeGenerationActivity,
): MessageKey {
  if (activity.phase === "generating") {
    if (activity.serviceStage === "queued") return "generation.activity.queued";
    if (activity.serviceStage === "running") return "generation.activity.running";
  }
  return GENERATION_LABELS[activity.phase];
}

export function generationLiveness(
  activity: Pick<NodeGenerationActivity, "confirmedAt">,
  now: number,
): GenerationLiveness | null {
  if (activity.confirmedAt === undefined || !Number.isFinite(now)) return null;
  const age = Math.max(0, now - activity.confirmedAt);
  return { stale: age >= GENERATION_STALE_MS, seconds: Math.floor(age / 1000) };
}

const PRIORITY: Record<GenerationPhase, number> = {
  queued: 0,
  finishing: 1,
  preparing: 2,
  submitting: 3,
  generating: 4,
  transcribing: 4,
};

/** One batch may have tasks in different phases. Show active work until every
 * task finishes; a queued sibling must not turn a running node back into a queue. */
export function generationActivities(
  runs: readonly ActiveGeneration[],
  documentId: string,
): ReadonlyMap<string, NodeGenerationActivity> {
  const nodes = new Map<string, NodeGenerationActivity>();
  for (const run of runs) {
    if (run.documentId !== documentId) continue;
    const previous = nodes.get(run.nodeId);
    // Several runs on one node finish together: the earliest start, the longest expectation.
    const startedAt = [previous?.startedAt, run.startedAt].filter(
      (value): value is number => value !== undefined,
    );
    const expectedMs = [previous?.expectedMs, run.expectedMs].filter(
      (value): value is number => value !== undefined,
    );
    const confirmedAt = [previous?.confirmedAt, run.confirmedAt].filter(
      (value): value is number => value !== undefined,
    );
    const stagePriority: Record<GenerationServiceStage, number> = {
      queued: 0,
      running: 1,
    };
    const serviceStage =
      previous?.serviceStage && run.serviceStage
        ? stagePriority[previous.serviceStage] > stagePriority[run.serviceStage]
          ? previous.serviceStage
          : run.serviceStage
        : run.serviceStage ?? previous?.serviceStage;
    nodes.set(run.nodeId, {
      count: (previous?.count ?? 0) + 1,
      phase:
        previous && PRIORITY[previous.phase] > PRIORITY[run.phase]
          ? previous.phase
          : run.phase,
      ...(startedAt.length ? { startedAt: Math.min(...startedAt) } : {}),
      ...(expectedMs.length ? { expectedMs: Math.max(...expectedMs) } : {}),
      ...(confirmedAt.length ? { confirmedAt: Math.max(...confirmedAt) } : {}),
      ...(serviceStage ? { serviceStage } : {}),
    });
  }
  return nodes;
}
