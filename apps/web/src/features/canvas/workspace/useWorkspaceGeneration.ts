import { getEditingState } from "../../../backend/editSession.ts";
import { useEffect, useRef, useState } from "react";
import { errorMessage, json, storageRequest } from "../../../backend/api.ts";
import { creationClient, creationPath } from "../../../backend/creationClient.ts";
import { type GenerationRequest } from "../../../backend/generation.ts";
import { readDelay, resilientRead } from "../../../backend/resilientRead.ts";
import { sameJsonValue } from "../../../backend/sameJsonValue.ts";
import { backendModel, modelLabel } from "../../../backend/rules.ts";
import { workspaceProjection } from "../../../backend/workspace.ts";
import type {
  PipelineExecutionQuery,
  PipelineExecutionsQuery,
} from "../../../contracts/generated.ts";
import type { Locale } from "../../../i18n/messages.ts";

import { deliverTool, pendingToolDelivery } from "../../../backend/toolDeliveries";
import {
  acknowledgeToolPlacement,
  cancelToolTask,
  submitToolTask,
  ToolSubmissionError,
} from "../../../backend/tools.ts";

import { expectedDuration, recordDuration } from "../generationDurations";
import { type GenerationJob as Job } from "../generationHistory";

import { lockedNodeIds } from "../hierarchy";
import { imageAnnotationPayload } from "../../media-tools/imageActionPayload";
import {
  appendPendingResult,
  appendPresetGeneration,
  removePendingResult,
  validateNodeActionSource,
  type LinkedMediaResult,
  type ResultSource,
} from "../linkedResults";
import { newNodeGenerationSettings } from "../../providers/modelResolution.ts";
import { type CanvasNode } from "../../providers/model";
import { incomingReferenceNodes } from "../generationReferenceContent.ts";
import { getNodeGenerationSettings } from "../NodeComposer";
import {
  presetReferenceSources,
  serviceGenerationPlan,
  textGenerationPlan,
} from "../workspaceInteraction.ts";
import { generationPrepareBlock } from "./entryPoints.ts";
import { JobFailureNotifications } from "./jobFailureNotifications.ts";
import { CANVAS_TOOLS, toolModelConfigIds, type CanvasToolTask } from "../../media-tools/toolCatalog";

import { translateToolText } from "../../media-tools/toolText.ts";
import { imagePresetsFromFields, presetImageTitles, presetSkillText } from "../../assistant/promptSkill.ts";
import type { WorkspaceRuntime } from "./runtimeTypes.ts";
import { toolOutputKind, jobTime, incomingNodes } from "./workspaceChrome.tsx";
import type { ServiceRun } from "./workspaceChrome.tsx";

export type PipelineCachePolicy = "reuse" | "force_from_node" | "force_all";
export type PipelineExecutionStatus =
  | "queued"
  | "running"
  | "pausing"
  | "paused"
  | "awaiting_input"
  | "succeeded"
  | "failed"
  | "cancelled";
export type PipelineStepStatus =
  | "pending"
  | "cached"
  | "ready"
  | "running"
  | "awaiting_input"
  | "succeeded"
  | "failed"
  | "skipped"
  | "cancelled";
type PipelineIssue = {
  code: string;
  message: string;
  itemId?: string | null;
  localizedMessages?: Record<Locale, string>;
};
export type PipelineStep = {
  itemId: string;
  kind: "generation" | "assembly";
  upstreamItemIds: readonly string[];
  inputFingerprint: string;
  status: PipelineStepStatus;
  jobId: string | null;
  assetId: string | null;
  issue: PipelineIssue | null;
};
export type PipelineExecution = {
  executionId: string;
  projectId: string;
  scope: { kind: "group"; groupId: string } | { kind: "selection"; itemIds: readonly string[] } | { kind: "from_node"; itemId: string; groupId?: string };
  cachePolicy: PipelineCachePolicy;
  status: PipelineExecutionStatus;
  steps: readonly PipelineStep[];
  issue: PipelineIssue | null;
  createdAt?: number;
  updatedAt?: number;
};
export type PipelineControlAction = "pause" | "resume" | "cancel" | "retry";

function isPipelineActive(status: PipelineExecutionStatus) {
  return status === "queued" || status === "running" || status === "pausing";
}

function readPipelineExecution(query: PipelineExecutionQuery, signal?: AbortSignal): Promise<PipelineExecution> {
  return resilientRead((attemptSignal) => storageRequest<PipelineExecution>(
    `${creationPath(query.projectId)}/queries`, { ...json("POST", query), signal: attemptSignal },
  ), { signal });
}

export async function readPipelineHistory(projectId: string, groupId?: string, signal?: AbortSignal) {
  const query: PipelineExecutionsQuery = {
    type: "pipeline.executions.list",
    queryId: crypto.randomUUID(),
    projectId,
    ...(groupId ? { groupId } : {}),
  };
  const result = await resilientRead((attemptSignal) => storageRequest<{ executions: readonly PipelineExecution[] }>(
    `${creationPath(projectId)}/queries`, { ...json("POST", query), signal: attemptSignal },
  ), { signal });
  return result.executions;
}

export function useWorkspaceGeneration(
  rt: WorkspaceRuntime,
  writePaused: boolean,
) {
  const {
    actionSessionRef,
    addLinkedOutputs,
    arrivingNodes,
    backendCatalog,
    change,
    closeAction,
    doc,
    generationByNode,
    historyRef,
    importAbort,
    jobs,
    locale,
    mounted,
    notify,
    persist,
    readJobs,
    ready,
    referenceAssets,
    resultBinding,
    serviceRuns,
    setActionSession,
    setActiveGenerations,
    setArrivingNodes,
    setJobs,
    snapshotModel,
    t,
    toolCatalog,
  } = rt;
  const failureWatch = useRef({
    documentId: doc.id,
    notifications: new JobFailureNotifications(),
  });
  if (failureWatch.current.documentId !== doc.id)
    failureWatch.current = {
      documentId: doc.id,
      notifications: new JobFailureNotifications(),
    };
  const failureNotifications = failureWatch.current.notifications;
  const recoverServiceTask = async (job: Job) => {
    if (!job.taskId) return;
    const receipt = await creationClient(doc.id).control(job.taskId, "recover");
    if (receipt.status !== "rejected" && job.revision !== undefined)
      failureNotifications.recovered(job.id, job.revision);
    setJobs(await readJobs());
  };

  useEffect(() => {
    if (!arrivingNodes.size) return;
    const timer = window.setTimeout(() => setArrivingNodes(new Set()), 1200);
    return () => window.clearTimeout(timer);
  }, [arrivingNodes]);
  const updateJob = (id: string, patch: Partial<Job>) =>
    setJobs((current) =>
      current.map((job) => (job.id === id ? { ...job, ...patch } : job)),
    );
  const refreshRunning = () =>
    setActiveGenerations(
      [...serviceRuns.current.values()]
        .filter(
          (run) => !run.tool && (!run.controller.signal.aborted || run.unified),
        )
        .map(({ documentId, nodeId, phase, startedAt, expectedMs }) => ({
          documentId,
          nodeId,
          phase,
          startedAt,
          expectedMs,
        })),
    );
  const revealResults = (ids: readonly string[]) =>
    setArrivingNodes((current) => new Set([...current, ...ids]));
  /** Pull finished results this page did not place, e.g. the assistant's. */
  const syncServiceResults = async () => {
    setJobs(await readJobs());
    {
      const snapshot = await creationClient(doc.id).refresh();
      return snapshot.jobs.filter(
        (job) => job.status === "queued" || job.status === "running",
      ).length;
    }
  };
  const runServiceTask = async (
    request: GenerationRequest,
    origin: ResultSource,
    _title: string,
    count = 1,
    current = historyRef.current.present,
  ): Promise<string[]> => {
    const id = crypto.randomUUID();
    let jobIds: string[] = [];
    const run: ServiceRun = {
      controller: new AbortController(),
      unified: true,
      documentId: origin.documentId,
      nodeId: origin.nodeId,
      phase: "preparing",
      startedAt: Date.now(),
      expectedMs: expectedDuration(
        `generate:${request.kind}:${request.config.id}`,
        request.kind,
      ),
    };
    serviceRuns.current.set(id, run);
    refreshRunning();
    try {
      const configured = {
        ...current,
        nodes: current.nodes.map((node) =>
          node.id !== origin.nodeId
            ? node
            : {
                ...node,
                data: {
                  ...node.data,
                  prompt: request.prompt,
                  ...(request.kind === "text"
                    ? {
                        agentSettings: {
                          modelConfigId: request.config.id,
                          thinking: request.thinking ?? "auto",
                          maxTokens: request.maxTokens ?? 8192,
                        },
                      }
                    : {
                        settings: {
                          ...getNodeGenerationSettings(
                            node,
                            backendCatalog.generationModels,
                          ),
                          model: modelLabel(request.config),
                          modelConfigId: request.config.id,
                          prompt: request.prompt,
                        },
                      }),
                },
              },
        ),
      };
      change(() => configured);
      if (!(await persist(configured))) return [];
      run.controller.signal.throwIfAborted();
      run.phase = "submitting";
      refreshRunning();
      const receipt = await creationClient(origin.documentId).submit(
        origin.nodeId,
        "if_current",
        count > 1 ? crypto.randomUUID() : undefined,
        run.controller.signal,
        undefined,
        count > 1 ? count : undefined,
      );
      if (run.controller.signal.aborted) {
        // Once sent, await the original receipt before cancelling its jobs.
        // Never abort delivery and mint a replacement command.
        const client = creationClient(origin.documentId);
        const cancellations = await Promise.allSettled(
          receipt.jobIds.map((jobId) => client.control(jobId, "cancel")),
        );
        const failure = cancellations.find((result) => result.status === "rejected");
        if (failure) throw failure.reason;
      } else if (receipt.status === "accepted") {
        jobIds = [...(receipt.jobIds ?? [])];
        notify(t("canvas.workspace.toast.generationSubmitted"));
      }
    } catch (error) {
      if (!(error instanceof DOMException && error.name === "AbortError"))
        notify(errorMessage(error));
    } finally {
      serviceRuns.current.delete(id);
      refreshRunning();
    }
    return jobIds;
  };
  /** Submit once; the service ledger owns progress/history in both modes. */
  const runToolTask = async (
    origin: ResultSource,
    task: CanvasToolTask,
    entry = toolCatalog.tools.find((item) => item.id === task.tool),
  ) => {
    const present = historyRef.current.present;
    if (
      present.id !== origin.documentId ||
      [...serviceRuns.current.values()].some(
        (run) =>
          run.documentId === origin.documentId && run.nodeId === origin.nodeId,
      )
    )
      return;
    {
      const pending = pendingToolDelivery(present.id, origin.nodeId);
      if (pending) {
        try {
          await deliverTool(present.id, origin.nodeId, pending);
          setJobs(await readJobs());
          notify(t("canvas.workspace.toast.toolDeliveryConfirmed"));
        } catch (error) {
          notify(errorMessage(error));
        }
        return;
      }
    }
    if (!entry?.available) {
      notify(entry?.reason ?? t("canvas.workspace.toast.toolUnavailable"));
      return;
    }
    const sources = task.sourceNodeIds.flatMap((id) => {
      const node = present.nodes.find((item) => item.id === id);
      return node?.data.src && ["image", "video", "audio"].includes(node.type)
        ? [
            {
              kind: node.type as "image" | "video" | "audio",
              title: node.data.title,
              src: node.data.src,
            },
          ]
        : [];
    });
    if (sources.length !== task.sourceNodeIds.length) {
      notify(t("canvas.workspace.toast.sourceMissing"));
      return;
    }
    const validation = validateNodeActionSource(
      historyRef.current.present,
      origin,
    );
    if (validation.error) {
      notify(validation.error);
      return;
    }
    const id = crypto.randomUUID();
    // Keep preset result names tied to the selected recipe.
    const presetLabel =
      task.tool === "image-presets"
        ? toolCatalog.capabilities["image-presets"]?.fields
            ?.find((field) => field.key === "preset")
            ?.options?.find((option) => option.value === task.parameters.preset)
            ?.label
        : undefined;
    const resultLabel =
      task.tool === "video-structure-reference" && task.parameters.output === "subject-depth"
        ? t("tools.videoEditor.structureReference.subjectDepthOutput")
        : task.tool === "video-matting" && task.parameters.background === "mask"
          ? t("tools.videoEditor.composite.mask")
          : undefined;
    const title = resultLabel ?? translateToolText(
      locale,
      presetLabel ??
        CANVAS_TOOLS.find((tool) => tool.id === task.tool)?.title ??
        task.tool,
    );
    if (task.tool === "image-presets" && imagePresetsFromFields(
      toolCatalog.capabilities["image-presets"]?.fields,
    ).some((item) => item.value === task.parameters.preset)) {
      const selected = String(task.parameters.imageModelConfigId ||
        toolCatalog.capabilities["image-presets"]?.models?.["image.edit"]?.[0]?.id || "");
      const settings = newNodeGenerationSettings("image", backendCatalog.models, { image: selected });
      if (!selected || settings.modelConfigId !== selected) {
        notify(t("canvas.workspace.error.modelUnavailable"));
        return;
      }
      const result = appendPresetGeneration(
        present, origin, title, settings, String(task.parameters.preset), task.parameters.faceEmphasis === true,
      );
      if (result.error) {
        notify(result.error);
        return;
      }
      const target = result.document.nodes.at(-1)!;
      const incoming = incomingNodes(result.document, target.id);
      if (!incoming.some((item) => item.id === origin.nodeId)) {
        notify(t("canvas.workspace.error.referenceBatchStale"));
        return;
      }
      closeAction();
      change(() => result.document);
      rt.setSelected([target.id]);
      await runServiceGeneration(target, incoming, result.document);
      return;
    }
    const outputKind = toolOutputKind(task.tool, origin.kind);
    const targetNodeId = outputKind ? crypto.randomUUID() : undefined;
    // Persist the draft and owned placeholder before any execution can be accepted.
    let prepared = {
      ...historyRef.current.present,
      nodes: historyRef.current.present.nodes.map((node) =>
        node.id === origin.nodeId
          ? {
              ...node,
              data: { ...node.data, taskDraft: structuredClone(task) },
            }
          : node,
      ),
    };
    if (targetNodeId && outputKind) {
      const pending = appendPendingResult(
        prepared,
        origin,
        outputKind,
        title,
        targetNodeId,
        outputKind === "text" ? undefined : snapshotModel(outputKind).settings,
      );
      if (pending.error) {
        notify(pending.error);
        return;
      }
      prepared = pending.document;
    }
    const run: ServiceRun = {
      controller: new AbortController(),
      documentId: origin.documentId,
      nodeId: origin.nodeId,
      targetNodeId,
      phase: "preparing",
      tool: task.tool,
      startedAt: Date.now(),
      expectedMs: expectedDuration(
        `tool:${task.tool}`,
        outputKind ?? origin.kind,
      ),
    };
    serviceRuns.current.set(id, run);
    refreshRunning();
    setJobs((current) => [
      {
        id,
        nodeId: origin.nodeId,
        title,
        status: "running",
        time: jobTime(locale),
        createdAt: run.startedAt,
        targetNodeId,
        targetKind: outputKind ?? undefined,
        targetTitle: targetNodeId ? title : undefined,
        durationKey: `tool:${task.tool}`,
        message: t("canvas.workspace.job.preparingTool"),
        tool: { ...task, selection: undefined },
        resultSource: origin,
      },
      ...current,
    ]);
    const submissionDocument = prepared;
    change(() => submissionDocument);
    closeAction();
    try {
      if (!(await persist(submissionDocument))) {
        updateJob(id, {
          status: "failed",
          message: t("canvas.workspace.job.saveFailed"),
        });
        if (targetNodeId && historyRef.current.present.id === origin.documentId)
          change((current) =>
            removePendingResult(current, targetNodeId, title),
          );
        return;
      }
      if (historyRef.current.present.id !== origin.documentId)
        run.controller.abort();
      run.controller.signal.throwIfAborted();
      updateJob(id, { message: t("canvas.workspace.job.uploadingSources") });
      const submitted = await submitToolTask(
        {
          id,
          canvas: {
            nodeId: origin.nodeId,
            sourceNodeIds: task.sourceNodeIds,
            ...(targetNodeId && outputKind
              ? { targetNodeId, targetKind: outputKind, targetTitle: title }
              : {}),
          },
          documentId: present.id,
          documentTitle: present.title,
          tool: task.tool,
          sources,
          parameters: task.parameters,
          modelConfigIds: toolModelConfigIds(task),
          annotatedDataUrl: sources[0]
            ? await imageAnnotationPayload(
                task,
                sources[0].src,
                run.controller.signal,
              )
            : undefined,
          maskDataUrl: task.selection?.maskDataUrl,
          boxes: task.selection?.boxes,
        },
        run.controller.signal,
      );
      Object.assign(run, submitted);
      updateJob(id, { taskId: submitted.taskId });
      const current = historyRef.current.present;
      if (outputKind === "text" && mounted.current && current.id === origin.documentId &&
          rt.selectedRef.current[0] === origin.nodeId) {
        const pair = current.nodes.filter((node) => node.id === origin.nodeId || node.id === targetNodeId);
        if (pair.length === 2) rt.revealCreatedNodes.current(pair, current.nodes);
      }
      setJobs(await readJobs());
    } catch (error) {
      const uncertain = error instanceof ToolSubmissionError && error.uncertain;
      // Admission errors remain visible even if a project switch removes this
      // local job. Claim first so its failed projection cannot also notify.
      const report =
        !run.controller.signal.aborted &&
        (uncertain || failureNotifications.claim(id));
      updateJob(id, {
        status: uncertain
          ? "running"
          : run.controller.signal.aborted
            ? "cancelled"
            : "failed",
        message: uncertain
          ? t("canvas.workspace.job.submitUnconfirmed")
          : errorMessage(error),
      });
      if (
        !uncertain &&
        targetNodeId &&
        historyRef.current.present.id === origin.documentId
      ) {
        const cleaned = removePendingResult(
          historyRef.current.present,
          targetNodeId,
          title,
          outputKind ?? undefined,
        );
        change(() => cleaned);
        await persist(cleaned);
      }
      if (report) notify(`「${title}」：${errorMessage(error)}`);
    } finally {
      serviceRuns.current.delete(id);
      refreshRunning();
    }
  };

  const observedRuns = useRef(new Map<string, number>());
  useEffect(() => {
    for (const job of jobs) {
      if (job.status === "running" && job.createdAt)
        observedRuns.current.set(job.id, job.createdAt);
      if (job.status === "succeeded" && job.createdAt && job.durationKey) {
        const finished =
          job.finishedAt ??
          (observedRuns.current.has(job.id) ? Date.now() : undefined);
        if (finished)
          recordDuration(
            job.durationKey,
            finished - job.createdAt,
            job.taskId ?? job.id,
          );
        observedRuns.current.delete(job.id);
      }
      if (["failed", "cancelled", "interrupted"].includes(job.status))
        observedRuns.current.delete(job.id);
    }
  }, [jobs]);

  /** A job the service gives up on must say so: the node otherwise just stays
   * empty and the prompt looks like it did nothing. Failures that predate this
   * session are history, not news; a job we watched run always qualifies. */
  useEffect(() => {
    for (const job of jobs) {
      if (!failureNotifications.observe(job)) continue;
      const node = [...doc.nodes, ...(doc.hiddenNodes ?? [])].find(
        (item) => item.id === (job.targetNodeId ?? job.nodeId),
      );
      const name = node?.data.title ?? job.targetTitle ?? job.title;
      // Tool jobs keep their reason in `message`; generation jobs have a phase
      // there, so only the explicit failure text may be shown.
      const detail = (
        job.failure ?? (job.tool ? job.message : undefined)
      )?.trim();
      notify(
        detail
          ? t("generation.error.jobFailedDetail", { name, detail })
          : t("generation.error.jobFailed", { name }),
      );
    }
  }, [jobs, doc.nodes, doc.hiddenNodes, failureNotifications, notify, t]);

  const toolPlacementQueue = useRef<Promise<unknown>>(Promise.resolve());
  const placingTools = useRef(new Set<string>());
  const placementRetryAfter = useRef(new Map<string, number>());
  useEffect(() => {
    if (writePaused || !ready || !backendCatalog.connected) return;
    for (const job of jobs) {
      const placementKey = `${doc.id}:${job.id}`;
      if (
        job.targetNodeId &&
        ["failed", "cancelled", "interrupted"].includes(job.status) &&
        job.toolTask &&
        !placingTools.current.has(placementKey)
      ) {
        if (job.toolTask.placement === "pending") {
          placingTools.current.add(placementKey);
          void acknowledgeToolPlacement(doc.id, job.taskId!, "unplaced")
            .then(async () => {
              await creationClient(doc.id).refresh();
              setJobs(await readJobs());
            })
            .catch((error) => notify(errorMessage(error)))
            .finally(() => placingTools.current.delete(placementKey));
        }
        continue;
      }
      if (
        !job.toolTask ||
        job.toolTask.placement !== "pending" ||
        job.status !== "succeeded" ||
        !job.resultSource ||
        !job.outputs?.length ||
        job.toolTask.unavailable ||
        placingTools.current.has(placementKey) ||
        Date.now() < (placementRetryAfter.current.get(placementKey) ?? 0)
      )
        continue;
      placingTools.current.add(placementKey);
      placementRetryAfter.current.set(placementKey, Date.now() + 5000);
      const place = async () => {
        const origin = job.resultSource!;
        const current = () => historyRef.current.present;
        if (
          !mounted.current ||
          current().id !== origin.documentId ||
          rt.switchPending.current ||
          getEditingState(origin.documentId)?.mode === "preview"
        )
          return;
        {
          // The service validates frozen sources/locks and publishes the owned
          // outputs atomically. React Flow only observes the resulting snapshot.
          if (!(await persist(current()))) return;
          await acknowledgeToolPlacement(
            origin.documentId,
            job.taskId!,
            "placed",
          );
          await creationClient(origin.documentId).refresh();
          setJobs(await readJobs());
          return;
        }
      };
      toolPlacementQueue.current = toolPlacementQueue.current
        .catch(() => {})
        .then(place)
        .catch((error) => {
          if (mounted.current && historyRef.current.present.id === doc.id)
            notify(errorMessage(error));
        })
        .finally(() => {
          placingTools.current.delete(placementKey);
        });
    }
  }, [
    jobs,
    ready,
    backendCatalog.connected,
    doc.id,
    change,
    persist,
    notify,
    writePaused,
    rt,
  ]);
  const submissionAssets = () => [
    ...(creationClient(doc.id).snapshot?.assets ?? []),
    ...referenceAssets.assets,
  ];
  const imagePresetSkill = (node: CanvasNode, sources: readonly CanvasNode[] = []) => {
    if (node.type !== "image") return undefined;
    // The persisted choice leads the prompt; the chip only mirrors it.
    const settings = getNodeGenerationSettings(node, backendCatalog.generationModels);
    const value = settings.imagePreset ?? "none";
    if (value === "none") return undefined;
    const preset = imagePresetsFromFields(
      toolCatalog.capabilities["image-presets"]?.fields,
    ).find((item) => item.value === value);
    if (!preset) return undefined;
    const config = backendModel(settings, backendCatalog.generationModels);
    return presetSkillText(preset, presetImageTitles(settings, sources, config), settings.faceEmphasis === true);
  };
  const runServiceGeneration = (node: CanvasNode, incoming: CanvasNode[], document = historyRef.current.present) => {
    const assets = submissionAssets();
    const plan = serviceGenerationPlan({
      document,
      node,
      incoming,
      models: backendCatalog.generationModels,
      assets,
      promptPrefix: imagePresetSkill(node, node.type === "image"
        ? presetReferenceSources({ node, incoming: incomingReferenceNodes(document, node.id, true), assets })
        : []),
    });
    if (plan.status === "blocked") {
      notify(plan.message ?? t("canvas.workspace.error.modelUnavailable"));
      return Promise.resolve<string[]>([]);
    }
    return runServiceTask(plan.request, plan.origin, plan.label, plan.count, document);
  };
  const cancelServiceRuns = (nodeId: string) => {
    for (const job of jobs)
      if (
        job.tool &&
        job.taskId &&
        (job.nodeId === nodeId || job.targetNodeId === nodeId) &&
        job.status === "running"
      )
        void cancelToolTask(doc.id, job.taskId)
          .then(async () => setJobs(await readJobs()))
          .catch((error) => notify(errorMessage(error)));
    for (const run of serviceRuns.current.values())
      if (
        run.tool &&
        (run.nodeId === nodeId || run.targetNodeId === nodeId) &&
        run.documentId === doc.id
      )
        run.controller.abort();
    {
      for (const run of serviceRuns.current.values())
        if (run.unified && run.documentId === doc.id && run.nodeId === nodeId)
          run.controller.abort();
      const client = creationClient(doc.id);
      for (const job of client.snapshot.jobs)
        if (
          job.originItemId === nodeId &&
          (job.status === "queued" || job.status === "running")
        )
          void client
            .control(job.id, "cancel")
            .catch((error) => notify(errorMessage(error)));
      return;
    }
  };
  /** Starts a node's generation; resolves to the accepted job IDs (none when it did not start). */
  const prepareGeneration = (nodeId: string): Promise<string[]> => {
    const none = Promise.resolve<string[]>([]);
    const current = historyRef.current.present;
    const node = current.nodes.find((node) => node.id === nodeId);
    if (
      generationPrepareBlock({
        nodeFound: Boolean(node),
        locked: Boolean(node && lockedNodeIds(current.nodes).has(nodeId)),
        alreadyRunning:
          generationByNode.has(nodeId) ||
          [...serviceRuns.current.values()].some(
            (run) => run.documentId === current.id && run.nodeId === nodeId,
          ),
      })
    )
      return none;
    if (!node) return none;
    const incoming = incomingNodes(current, nodeId);
    if (node.type === "text") {
      const plan = textGenerationPlan({
        document: current,
        node,
        incoming,
        models: backendCatalog.generationModels,
        assets: submissionAssets(),
      });
      if (plan.status === "blocked") {
        notify(plan.message ?? t("canvas.workspace.error.agentUnavailable"));
        return none;
      }
      return runServiceTask(plan.request, plan.origin, plan.label);
    }

    const settings = getNodeGenerationSettings(node, backendCatalog.generationModels);
    if (settings.modelConfigId) {
      try {
        return runServiceGeneration(node, incoming);
      } catch (error) {
        notify(errorMessage(error));
      }
      return none;
    }
    notify(t("canvas.workspace.error.noGenerationModel"));
    return none;
  };
  const onRunCanvas = (projectId: string) => mounted.current && historyRef.current.present.id === projectId;
  const pipelineObservers = useRef(new Map<string, { controller: AbortController; pending: Promise<void> }>());
  const pipelineControlLock = useRef(new Set<string>());
  const [pipelineExecutions, setPipelineExecutions] = useState<ReadonlyMap<string, PipelineExecution>>(new Map());
  const [latestGroupPipelines, setLatestGroupPipelines] = useState<ReadonlyMap<string, string>>(new Map());
  const [activePipelineId, setActivePipelineId] = useState<string | null>(null);
  const [pipelineControlBusy, setPipelineControlBusy] = useState(false);

  const rememberPipeline = (projectId: string, execution: PipelineExecution) => {
    const key = `${projectId}/${execution.executionId}`;
    setPipelineExecutions((previous) => sameJsonValue(previous.get(key), execution)
      ? previous : new Map(previous).set(key, execution));
    if (execution.scope.kind === "group") {
      const groupKey = `${projectId}/${execution.scope.groupId}`;
      setLatestGroupPipelines((previous) => previous.get(groupKey) === execution.executionId
        ? previous : new Map(previous).set(groupKey, execution.executionId));
    }
    setActivePipelineId(execution.executionId);
  };

  const observePipeline = (projectId: string, executionId: string) => {
    const observerKey = `${projectId}/${executionId}`;
    const existing = pipelineObservers.current.get(observerKey);
    if (existing) return existing.pending;
    const controller = new AbortController();
    const pending = (async () => {
      while (onRunCanvas(projectId) && !controller.signal.aborted) {
        const execution = await readPipelineExecution({
          type: "pipeline.execution.get",
          queryId: crypto.randomUUID(),
          projectId,
          objectId: executionId,
        }, controller.signal);
        if (!onRunCanvas(projectId) || controller.signal.aborted) return;
        rememberPipeline(projectId, execution);
        if (isPipelineActive(execution.status)) {
          await readDelay(1000, controller.signal);
          continue;
        }
        await syncServiceResults().catch(() => undefined);
        if (!onRunCanvas(projectId)) return;
        const succeeded = execution.steps.filter((s) => s.status === "succeeded").length;
        const cached = execution.steps.filter((s) => s.status === "cached").length;
        const failed = execution.steps.filter((s) => s.status === "failed").length;
        const skipped = execution.steps.filter((s) => s.status === "skipped").length;
        if (execution.status === "succeeded") {
          notify(cached > 0
            ? t("canvas.workspace.pipeline.doneWithCache", { succeeded, cached })
            : t("canvas.workspace.pipeline.done", { count: succeeded }));
        } else if (execution.status === "paused") {
          notify(t("canvas.workspace.pipeline.paused"));
        } else if (execution.status === "cancelled") {
          notify(t("canvas.workspace.pipeline.cancelled"));
        } else if (execution.status === "failed") {
          notify(t("canvas.workspace.pipeline.incomplete", { succeeded: succeeded + cached, failed, skipped }));
        }
        return;
      }
    })().catch(() => {
      // Transient polling errors do not cancel the backend execution.
    }).finally(() => {
      if (pipelineObservers.current.get(observerKey)?.controller === controller) {
        pipelineObservers.current.delete(observerKey);
      }
    });
    pipelineObservers.current.set(observerKey, { controller, pending });
    return pending;
  };

  useEffect(() => {
    const projectId = doc.id;
    let cancelled = false;
    void readPipelineHistory(projectId).then((executions) => {
      if (cancelled || !onRunCanvas(projectId) || !executions.length) return;
      const latest = executions[0];
      rememberPipeline(projectId, latest);
      if (isPipelineActive(latest.status)) void observePipeline(projectId, latest.executionId);
    }).catch(() => undefined);
    return () => {
      cancelled = true;
      for (const [key, observer] of pipelineObservers.current) {
        if (!key.startsWith(`${projectId}/`)) continue;
        observer.controller.abort();
        pipelineObservers.current.delete(key);
      }
    };
  }, [doc.id]);

  const startPipeline = async (
    scope: PipelineExecution["scope"],
    cachePolicy: PipelineCachePolicy = "reuse",
  ) => {
    const document = historyRef.current.present;
    const projectId = document.id;
    const client = creationClient(projectId);
    const executionId = crypto.randomUUID();
    try {
      const receipt = await client.command(
        "pipeline.start",
        { scope, cachePolicy },
        [],
        undefined,
        executionId,
      );
      if (!onRunCanvas(projectId)) return;
      const resolvedId = receipt.pipelineExecutionId ?? executionId;
      notify(t("canvas.workspace.pipeline.started"));
      await observePipeline(projectId, resolvedId);
    } catch (error) {
      if (onRunCanvas(projectId)) {
        notify(t("canvas.workspace.pipeline.startFailed", { error: errorMessage(error) }));
      }
    }
  };

  const runGroupWorkflow = async (groupId: string, cachePolicy: PipelineCachePolicy = "reuse") =>
    startPipeline({ kind: "group", groupId }, cachePolicy);

  const runFromNodePipeline = async (itemId: string, groupId?: string) =>
    startPipeline({ kind: "from_node", itemId, ...(groupId ? { groupId } : {}) }, "force_all");

  const controlPipeline = async (executionId: string, action: PipelineControlAction): Promise<boolean> => {
    const projectId = historyRef.current.present.id;
    if (pipelineControlLock.current.has(executionId)) return false;
    pipelineControlLock.current.add(executionId);
    setPipelineControlBusy(true);
    try {
      const client = creationClient(projectId);
      const commandType = `pipeline.${action}` as const;
      await client.command(commandType, { executionId });
      if (!onRunCanvas(projectId)) return false;
      if (action === "pause") notify(t("canvas.workspace.pipeline.pauseRequested"));
      else if (action === "resume") notify(t("canvas.workspace.pipeline.resumed"));
      else if (action === "cancel") notify(t("canvas.workspace.pipeline.cancelled"));
      else if (action === "retry") notify(t("canvas.workspace.pipeline.retrying"));
      void observePipeline(projectId, executionId);
      return true;
    } catch (error) {
      if (onRunCanvas(projectId)) {
        notify(t("canvas.workspace.pipeline.actionFailed", { error: errorMessage(error) }));
      }
      return false;
    } finally {
      pipelineControlLock.current.delete(executionId);
      if (mounted.current) setPipelineControlBusy(pipelineControlLock.current.size > 0);
    }
  };

  const activePipeline = activePipelineId
    ? pipelineExecutions.get(`${doc.id}/${activePipelineId}`) ?? null
    : null;
  const selectedGroupPipelineId = rt.single?.type === "group"
    ? latestGroupPipelines.get(`${doc.id}/${rt.single.id}`)
    : undefined;
  const selectedGroupPipeline = selectedGroupPipelineId
    ? pipelineExecutions.get(`${doc.id}/${selectedGroupPipelineId}`) ?? null
    : null;
  const pipelineStepByNode = new Map<string, PipelineStep>(
    (activePipeline?.steps ?? []).map((step) => [step.itemId, step]),
  );
  const importActionResultFiles = async (files: File[]) => {
    const binding = resultBinding.current;
    resultBinding.current = null;
    if (!binding || !files.length) return;
    const source = historyRef.current.present.nodes.find(
      (node) => node.id === binding.nodeId,
    );
    if (!source || historyRef.current.present.id !== binding.documentId) {
      notify(t("canvas.workspace.error.taskSourceInvalid"));
      return;
    }
    const origin = binding;
    const controller = new AbortController();
    importAbort.current?.abort();
    importAbort.current = controller;
    try {
      const outputs: LinkedMediaResult[] = [];
      for (const file of files) {
        const resource = await workspaceProjection(
          origin.documentId,
        ).importFile(file, controller.signal);
        if (resource.kind === "file" || resource.kind === "text")
          throw new Error(t("canvas.workspace.error.resultNotMedia"));
        outputs.push({
          kind: resource.kind,
          src: resource.src!,
          mimeType: resource.mimeType || `${resource.kind}/*`,
          title: resource.title,
          media: {
            ...(resource.width ? { width: resource.width } : {}),
            ...(resource.height ? { height: resource.height } : {}),
            ...(resource.durationSeconds
              ? { durationSeconds: resource.durationSeconds }
              : {}),
          },
        });
      }
      if (controller.signal.aborted) return;
      {
        const applied = await addLinkedOutputs(origin, outputs, binding.task);
        if (applied && actionSessionRef.current?.token === binding.actionToken)
          setActionSession(null);
        return;
      }
    } catch (error) {
      if (!controller.signal.aborted)
        notify(
          error instanceof Error
            ? error.message
            : t("canvas.workspace.error.resultImportFailed"),
        );
    } finally {
      if (importAbort.current === controller) {
        importAbort.current = null;
      }
    }
  };

  const cancelResultImport = () => {
    importAbort.current?.abort();
    resultBinding.current = null;
  };
  rt.updateJob = updateJob;
  rt.refreshRunning = refreshRunning;
  rt.revealResults = revealResults;
  rt.syncServiceResults = syncServiceResults;
  rt.runServiceTask = runServiceTask;
  rt.recoverServiceTask = recoverServiceTask;
  rt.runToolTask = runToolTask;
  rt.observedRuns = observedRuns;
  rt.failureWatch = failureWatch;
  rt.toolPlacementQueue = toolPlacementQueue;
  rt.placingTools = placingTools;
  rt.placementRetryAfter = placementRetryAfter;
  rt.submissionAssets = submissionAssets;
  rt.runServiceGeneration = runServiceGeneration;
  rt.cancelServiceRuns = cancelServiceRuns;
  rt.prepareGeneration = prepareGeneration;
  rt.runGroupWorkflow = runGroupWorkflow;
  rt.runFromNodePipeline = runFromNodePipeline;
  rt.controlPipeline = controlPipeline;
  rt.activePipeline = activePipeline;
  rt.selectedGroupPipeline = selectedGroupPipeline;
  rt.pipelineStepByNode = pipelineStepByNode;
  rt.pipelineControlBusy = pipelineControlBusy;
  rt.importActionResultFiles = importActionResultFiles;
  rt.cancelResultImport = cancelResultImport;
}
