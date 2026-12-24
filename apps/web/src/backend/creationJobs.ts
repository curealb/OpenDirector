import { creationClient, currentAsset } from "./creationClient.ts";
import type { Asset, ProjectSnapshot } from "../contracts/generated.ts";
import type { GenerationJob } from "../features/canvas/generationHistory.ts";
import { modelLabel } from "./rules.ts";
import {
  generationLabelKey,
  generationPhase,
} from "../features/canvas/generationActivity.ts";
import { generatedVideoLimitFailure, generationFailureMessage } from "../features/canvas/generationFailureText.ts";
import { getActiveLocale, tNow } from "../i18n/messages.ts";

export function generationProjectionNeedsRefresh(
  snapshotCursor: number,
  cachedCursor: number | undefined,
  locale: string,
  cachedLocale: string | undefined,
  liveRevision: number,
  cachedLiveRevision: number | undefined,
): boolean {
  return (
    snapshotCursor > (cachedCursor ?? -1) ||
    cachedLocale !== locale ||
    cachedLiveRevision !== liveRevision
  );
}

/** Activity is snapshot metadata: it must never wait for historical media. */
export function creationJobs(
  snapshot: ProjectSnapshot,
  previous: readonly GenerationJob[] = [],
): GenerationJob[] {
  const cached = new Map(previous.map((job) => [job.id, job]));
  const finals = new Map<string, NonNullable<GenerationJob["serviceTask"]>>();
  for (const job of snapshot.jobs) {
    const source = job.inputSnapshot.sourceDraftJobId;
    if (!source || finals.get(source)?.draftState === "completed") continue;
    if (job.status === "succeeded") finals.set(source, { draftState: "completed" });
    else if (job.status === "queued" || job.status === "running") finals.set(source, { draftState: "pending" });
    else if (job.errorDetails?.stage === "submit" && job.errorDetails.providerCode?.toLowerCase() === "draft_expired")
      finals.set(source, { draftState: "expired" });
    else if (job.recovery === "review" && !job.resumeAllowed && !job.externalTaskId && job.errorDetails?.category === "submission_unknown")
      finals.set(source, { draftState: "unknown", unknownFinalJobId: job.id });
    else if (job.recovery !== "retry") finals.set(source, { draftState: "recover" });
    else finals.delete(source);
  }
  return [...snapshot.jobs].reverse().map((job) => {
    const result = snapshot.results.find((result) => result.jobId === job.id);
    const asset = snapshot.assets.find(
      (asset) => asset.id === result?.asset.assetId,
    );
    const spec = job.inputSnapshot.spec;
    const model = job.inputSnapshot.model;
    const draft = job.execution.kind === "video" && job.execution.resolution === "480P" &&
      job.status === "succeeded" && job.externalTaskId &&
      ((model.protocol === "kling_video" && model.modelId === "kling-4.5-preview" && job.klingDraftOutput) ||
       (model.protocol === "runninghub" && model.modelId === "kling-v4.5-preview" && job.runningHubSucceededAt) ||
       (model.protocol === "higgsfield_open" && model.modelId === "kling-video/v4.5-preview" && job.adapterParameters.draft === true));
    const prior = cached.get(job.id);
    const preview =
      asset &&
      prior?.preview?.assetId === asset.id &&
      prior.preview.state !== "unavailable"
        ? prior.preview
        : undefined;
    const selected =
      snapshot.generationSpecs.find((current) => current.id === spec.id)
        ?.currentResultId === result?.id;
    const displayed =
      asset &&
      snapshot.canvasItems.some(
        (item) =>
          item.visible &&
          item.binding.role === "material" &&
          item.binding.objectRef.assetId === asset.id,
      );
    const origin = snapshot.canvasItems.find((item) => item.id === job.originItemId);
    const delivered =
      job.status === "succeeded" &&
      asset &&
      origin &&
      currentAsset(snapshot, origin)?.id === asset.id
        ? asset.id
        : undefined;
    const phase = generationPhase(job);
    const liveStage =
      job.liveStage === "queued" || job.liveStage === "running"
        ? job.liveStage
        : undefined;
    const videoLimitExceeded = generatedVideoLimitFailure(job.errorDetails) !== null;
    const harnessAdvice = model.protocol === "harness_cli" &&
      (job.errorDetails?.category === "submission_unknown" || job.errorDetails?.providerCode === "harness_text_invalid");
    const failureMessage = job.errorDetails
      ? generationFailureMessage(job.errorDetails)
      : undefined;
    return {
      id: job.id,
      revision: job.revision,
      nodeId: job.originItemId ?? spec.id,
      title: spec.prompt.slice(0, 60) || tNow("errors.backend.generationTask"),
      taskId: job.id,
      status:
        job.status === "queued" || job.status === "running"
          ? "running"
          : job.status,
      time: "",
      createdAt: job.createdAt ? Date.parse(job.createdAt) : undefined,
      durationKey: `generate:${spec.kind}:${job.inputSnapshot.model.modelConfigId}`,
      outputKind: spec.kind,
      generationSource: {
        label: modelLabel(model),
        executionModel: job.harnessExecutionModelId ?? undefined,
        selectedModel: model.harnessModelExplicit ? model.harnessModelId ?? undefined : undefined,
      },
      videoDuration: job.execution.kind === "video"
        ? {
            requestedSeconds: job.execution.durationSeconds ?? undefined,
            resultSeconds: asset?.kind === "video"
              ? asset.metadata.durationSeconds ?? undefined
              : undefined,
          }
        : undefined,
      activityPhase: phase ?? undefined,
      ...(liveStage ? { liveStage } : {}),
      ...(typeof job.liveConfirmedAt === "number"
        ? { liveConfirmedAt: job.liveConfirmedAt }
        : {}),
      ...(delivered ? { deliveredAssetId: delivered } : {}),
      preview:
        preview ??
        (asset ? { assetId: asset.id, state: "pending" } : undefined),
      outputs: preview ? prior?.outputs : undefined,
      videoLimitExceeded,
      failure: getActiveLocale() === "zh-CN" && !videoLimitExceeded && !harnessAdvice
        ? job.errorDetails?.message ?? undefined
        : failureMessage,
      message:
        failureMessage ??
        (preview?.state === "unavailable"
          ? tNow("errors.backend.resultMissing")
          : job.status === "succeeded"
            ? selected
              ? tNow("errors.backend.resultCurrent")
              : displayed
                ? tNow("errors.backend.resultNode")
                : job.adopted
                  ? tNow("errors.backend.resultHistory")
                  : tNow("errors.backend.resultCandidate")
            : phase
              ? tNow(
                  generationLabelKey({
                    phase,
                    count: 1,
                    serviceStage: liveStage,
                  }),
                )
              : job.phase),
      serviceTask: {
        protocol: job.inputSnapshot.model.protocol,
        externalTaskId: job.externalTaskId,
        sourceDraftJobId: job.inputSnapshot.sourceDraftJobId ?? undefined,
        ...(draft ? finals.get(job.id) ?? { draftState: "available" as const } : {}),
        draftExpiresAt: draft && job.klingDraftOutput ? job.klingDraftOutput.expiresAt : model.protocol === "runninghub" &&
          job.execution.kind === "video" && job.execution.resolution === "480P" &&
          job.status === "succeeded" && job.externalTaskId && job.runningHubSucceededAt
          ? Date.parse(job.runningHubSucceededAt) + 14 * 24 * 60 * 60 * 1000
          : undefined,
        recovery: job.recovery,
        resumeAllowed: job.resumeAllowed,
        cancelRequested: job.cancelRequested,
        remoteCancellation: job.remoteCancellation,
      },
    };
  });
}

/** Preview reads carry no task state and cannot overwrite a newer receipt. */
export async function creationJobPreview(
  projectId: string,
  asset: Asset,
): Promise<Pick<GenerationJob, "preview" | "outputs">> {
  const client = creationClient(projectId);
  try {
    const outputs: NonNullable<GenerationJob["outputs"]> =
      asset.kind === "text"
        ? [
            {
              kind: "text",
              title: asset.name,
              text: await client.textContent(asset.id),
            },
          ]
        : ["image", "video", "audio"].includes(asset.kind)
          ? [
              {
                kind: asset.kind as "image" | "video" | "audio",
                title: asset.name,
                src: await client.mediaUrl(asset.id),
                mimeType: asset.metadata.mimeType,
                media: {
                  width: asset.metadata.width ?? undefined,
                  height: asset.metadata.height ?? undefined,
                  durationSeconds: asset.metadata.durationSeconds ?? undefined,
                },
              },
            ]
          : [];
    return { outputs, preview: { assetId: asset.id, state: "ready" } };
  } catch {
    return {
      outputs: [],
      preview: { assetId: asset.id, state: "unavailable" },
    };
  }
}

export function applyCreationPreview(
  current: GenerationJob,
  preview: Pick<GenerationJob, "preview" | "outputs">,
): GenerationJob {
  if (!preview.preview || current.preview?.assetId !== preview.preview.assetId)
    return current;
  return {
    ...current,
    ...preview,
    ...(preview.preview.state === "unavailable" &&
    current.status === "succeeded"
      ? { message: tNow("errors.backend.resultMissing") }
      : {}),
  };
}
