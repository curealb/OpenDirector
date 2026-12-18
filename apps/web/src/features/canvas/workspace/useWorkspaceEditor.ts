import { useEffect, useMemo, useRef } from "react";

import { currentAsset } from "../../../backend/creationClient";
import { creationClient, CreationCommandError } from "../../../backend/creationClient.ts";
import { getEditingState } from "../../../backend/editSession.ts";

import { CreationProjection } from "../../../backend/creationProjection";
import { CreationEditorSession } from "../../../backend/creationEditorSession";
import { MediaPublication } from "../../../backend/mediaPublication";
import { backendModel } from "../../../backend/rules.ts";
import { workspaceProjection } from "../../../backend/workspace";

import { prepareProjectEditorItem, resolveProjectEditorItem, type ProjectEditorTarget } from "../../assistant/assistantResultEditors.ts";
import type { CanvasItem, ProjectSnapshot } from "../../../contracts/generated.ts";
import { lockedNodeIds } from "../hierarchy";
import { captureEditorSource, validateNodeActionSource, type LinkedMediaResult, type ResultSource } from "../linkedResults";
import { type CanvasDocument, type CanvasNode, type CanvasNodeData, type MotionData } from "../../providers/model";
import {
  abortMotionRunsMissingNodes,
  abortMotionRunsNotInProject,
} from "../../motion/motionRunStore.ts";
import { continuesOwnClip, createVideoExtensionDraft } from "../nodeActionWorkflow";
import { getNodeGenerationSettings } from "../NodeComposer";
import { resourceFromNode } from "../operations";

import { persistCurrentDocument } from "../projectManagement";
import { createCanvasToolTask, type CanvasToolId, type CanvasToolTask, type ToolParameters } from "../../media-tools/toolCatalog";
import type { WorkspaceRuntime } from "./runtimeTypes.ts";
import type { EditorMode } from "./workspaceChrome.tsx";


export function useWorkspaceEditor(rt: WorkspaceRuntime, readOnly: boolean) {
  const {
    actionNode,
    actionSession,
    backendCatalog,
    change,
    command,
    doc,
    editing,
    editorOrigin,
    editorSaving,
    editorSession,
    focusSelection,
    generationByNode,
    historyRef,
    invalidateScheduledAutosave,
    lockedIds,
    mediaPublications,
    notify,
    persist,
    quickAction,
    resultBinding,
    resultInput,
    root,
    saveQueue,
    setActionSession,
    setEditing,
    setEditorMode,
    setHistory,
    setMenu,
    setPanel,
    setPreview,
    setSelected,
    single,
    t,
  } = rt;

  useEffect(() => {
    if (actionSession && !actionNode) setActionSession(null);
  }, [actionSession, actionNode]);
  useEffect(() => () => quickAction.current?.abort(), [doc.id]);
  useEffect(() => {
    abortMotionRunsNotInProject(doc.id);
  }, [doc.id]);
  useEffect(() => {
    abortMotionRunsMissingNodes(
      doc.id,
      new Set(doc.nodes.map((node) => node.id)),
    );
  }, [doc.id, doc.nodes]);

  const motionWriteQueueRef = useRef<Promise<unknown>>(Promise.resolve());
  const backgroundMotionCommitRef = useRef(false);
  const enqueueMotionWrite = <T,>(task: () => Promise<T>): Promise<T> => {
    const run = motionWriteQueueRef.current
      .catch(() => undefined)
      .then(async () => {
        let spins = 0;
        while (editorSaving.current && spins < 200) {
          await new Promise((resolve) => setTimeout(resolve, 25));
          spins += 1;
        }
        return task();
      });
    motionWriteQueueRef.current = run.catch(() => undefined);
    return run;
  };

  useEffect(() => {
    if (readOnly || editing?.type !== "timeline" || editorSession.current) return;
    const current = historyRef.current.present;
    const node = current.nodes.find((item) => item.id === editing.id);
    if (!node) return;
    editorSession.current = new CreationEditorSession(creationClient(current.id), current, node.id);
    editorOrigin.current = captureEditorSource(current.id, node);
  }, [readOnly, editing, editorOrigin, editorSession, historyRef]);

  const resources = useMemo(
    () =>
      doc.nodes.flatMap((node) => {
        const resource = resourceFromNode(node);
        return resource ? [resource] : [];
      }),
    [doc.nodes],
  );
  const showEditor = (document: CanvasDocument, node: CanvasNode, mode: EditorMode, basis?: ProjectSnapshot, unplaced?: CanvasItem) => {
    editorSession.current = ["image", "timeline", "stack", "tool", "external", "motion"].includes(node.type)
      ? new CreationEditorSession(creationClient(document.id), document, node.id, basis, unplaced) : null;
    const source = captureEditorSource(document.id, node);
    editorOrigin.current = source;
    if (basis && (node.type === "video" || node.type === "audio"))
      mediaPublications.current.set(source, new MediaPublication(creationClient(document.id), basis, node.id, unplaced));
    setActionSession(null);
    setEditorMode(mode);
    setEditing(node);
    setMenu(null);
  };
  const openEditor = async (node: CanvasNode, mode: EditorMode = "default") => {
    if (node.type === "text" && node.data.backendAssetId && node.data.assetState !== "ready") return;
    if (readOnly) {
      if (node.type === "timeline") {
        setEditorMode("default");
        setEditing(node);
      } else if (node.type === "text" || node.data.src) {
        setPreview(node);
      }
      return;
    }
    if (node.type === "subject") return;
    if (lockedIds.has(node.id)) {
      notify(t("canvas.workspace.toast.unlockFirst"));
      return;
    }
    if (node.type === "motion" && generationByNode.has(node.id)) {
      notify(t("motion.ai.generating"));
      return;
    }
    if (node.type === "text") {
      setPreview(node);
      return;
    }
    const projectId = historyRef.current.present.id;
    if (
      ["image", "timeline", "stack", "tool", "external", "motion", "character_workshop"].includes(node.type)
    ) {
      if (
        !(await persistCurrentDocument(
          () => historyRef.current.present,
          persist,
        ))
      ) {
        notify(t("canvas.workspace.toast.editorUnsaved"));
        return;
      }
      const current = historyRef.current.present;
      if (current.id !== projectId) return;
      node = current.nodes.find((item) => item.id === node.id)!;
      if (!node || lockedNodeIds(current.nodes).has(node.id)) return;
    }
    showEditor(historyRef.current.present, node, mode, node.type === "motion" ? workspaceProjection(projectId).basis : undefined);
  };

  // Cards and the project menu can target items outside the visible projection.
  // Hydrate the exact acknowledged item, without installing another workspace.
  const openingProjectEditor = useRef(false);
  const openProjectEditor = async (target: ProjectEditorTarget, signal?: AbortSignal) => {
    const projectId = target.kind === "media" ? target.asset.projectId : target.projectId;
    const active = () => rt.mounted.current && !signal?.aborted && !rt.switchPending.current
      && rt.doc.id === projectId && getEditingState(projectId)?.mode !== "preview" && !rt.editing;
    if (!active() || openingProjectEditor.current) throw new Error(t("canvas.workspace.error.editorUnavailable"));
    openingProjectEditor.current = true;
    try {
      if (!(await persistCurrentDocument(() => historyRef.current.present, persist)))
        throw new Error(t("canvas.workspace.toast.editorUnsaved"));
      if (!active()) return;
      const client = creationClient(projectId);
      await client.refresh();
      if (!active()) return;
      const { itemId, unplaced } = await prepareProjectEditorItem(client, target, rt.center);
      if (!active()) return;
      const snapshot = client.snapshot;
      const source = unplaced ? target : { ...target, itemId };
      const bound = resolveProjectEditorItem(snapshot, source, unplaced?.id);
      const basis = unplaced ? {
        ...snapshot, canvasItems: [...snapshot.canvasItems.filter(item => item.id !== unplaced.id), unplaced],
      } : snapshot;
      // Only this modal sees the provisional item. The workspace keeps the real projection.
      const projection = unplaced ? new CreationProjection(client) : workspaceProjection(projectId);
      const document = await projection.read(basis);
      if (!active()) return;
      const latest = resolveProjectEditorItem(client.snapshot, source, unplaced?.id);
      if ((!unplaced && !latest) || bound?.revision !== latest?.revision)
        throw new Error(t("assistant.result.editorChanged"));
      const node = document.nodes.find(candidate => candidate.id === itemId)
        ?? document.hiddenNodes?.find(candidate => candidate.id === itemId);
      if (!node) throw new Error(t("canvas.workspace.error.editorUnavailable"));
      showEditor(document, node, node.type === "audio" || node.type === "video" ? "trim" : "default", basis, unplaced);
    } finally {
      openingProjectEditor.current = false;
    }
  };

  const closeEditor = () => {
    if (editorSaving.current && !backgroundMotionCommitRef.current) return;
    setEditing(null);
    editorSession.current = null;
    editorOrigin.current = null;
  };
  const commitEditorData = async (data: Partial<CanvasNodeData>) => {
    if (editorSaving.current && backgroundMotionCommitRef.current) {
      await motionWriteQueueRef.current.catch(() => undefined);
    }
    const session = editorSession.current;
    if (!session || editorSaving.current)
      throw new Error(t("canvas.workspace.error.editorUnavailable"));
    const projectId = session.projection.client.id;
    if (historyRef.current.present.id !== projectId)
      throw new Error(t("canvas.workspace.error.editNotCommitted"));
    invalidateScheduledAutosave();
    editorSaving.current = true;
    try {
      await saveQueue.current!.wait();
      if (historyRef.current.present.id !== projectId)
        throw new Error(t("canvas.workspace.error.editNotCommitted"));
      if (!(await persist(historyRef.current.present)))
        throw new Error(t("canvas.workspace.error.editorDraftSaveFailed"));
      await session.apply(data);
      const client = session.projection.client,
        projection = workspaceProjection(projectId);
      const snapshot = client.snapshot;
      let next: CanvasDocument;
      try {
        next = await projection.read(snapshot);
      } catch {
        throw new Error(t("canvas.workspace.error.editorRefreshFailed"));
      }
      if (historyRef.current.present.id === projectId) {
        const current = historyRef.current.present;
        const merged = {
          ...next,
          viewport: current.viewport,
          settings: current.settings,
        };
        projection.baseline = merged;
        projection.basis = snapshot;
        setHistory((history) => ({ ...history, present: merged }));
        const node = merged.nodes.find((item) => item.id === session.itemId)
          ?? merged.hiddenNodes?.find((item) => item.id === session.itemId);
        if (node) editorOrigin.current = captureEditorSource(projectId, node);
      }
      notify(t("canvas.workspace.toast.editorSaved"));
      return true;
    } finally {
      editorSaving.current = false;
      session.projection.client.install(session.projection.client.snapshot);
    }
  };
  const addLinkedOutputs = async (
    source: ResultSource,
    outputs: readonly LinkedMediaResult[],
    sourceTask?: CanvasToolTask,
    internalOpts?: { fromMotionQueue?: boolean },
  ) => {
    if (!internalOpts?.fromMotionQueue && editorSaving.current && backgroundMotionCommitRef.current) {
      await motionWriteQueueRef.current.catch(() => undefined);
    }
    if (editorSaving.current) throw Error(t("canvas.workspace.error.editorSaving"));
    if (historyRef.current.present.id !== source.documentId)
      throw Error(t("canvas.workspace.error.resultNotCommitted"));
    invalidateScheduledAutosave();
    editorSaving.current = true;
    if (internalOpts?.fromMotionQueue) backgroundMotionCommitRef.current = true;
    try {
      await saveQueue.current!.wait();
      const current = historyRef.current.present;
      if (current.id !== source.documentId)
        throw Error(t("canvas.workspace.error.resultNotCommitted"));
      if (!(await persist(current)))
        throw Error(t("canvas.workspace.error.resultSaveFailed"));
      const client = creationClient(current.id);
      let publication = mediaPublications.current.get(source);
      if (!publication) {
        const item = client.snapshot.canvasItems.find(
          (i) => i.id === source.nodeId,
        );
        const expected = source.src && client.assetForSource(source.src);
        if (
          !item ||
          (source.src &&
            (!expected ||
              currentAsset(client.snapshot, item)?.id !== expected.id))
        )
          throw Error(t("canvas.workspace.error.sourceChanged"));
        publication = new MediaPublication(
          client,
          client.snapshot,
          source.nodeId,
        );
        mediaPublications.current.set(source, publication);
      }
      const task = sourceTask;
      const ids = await publication.publish(outputs, task);
      const projection = workspaceProjection(current.id);
      const snapshot = client.snapshot;
      const next = await projection.read(snapshot);
      if (historyRef.current.present.id === current.id) {
        const merged = {
          ...next,
          viewport: historyRef.current.present.viewport,
          settings: historyRef.current.present.settings,
        };
        projection.baseline = merged;
        projection.basis = snapshot;
        setHistory((h) => ({ ...h, present: merged }));
        if (editorSession.current) {
          editorSession.current.projection.baseline = merged;
          editorSession.current.projection.basis = snapshot;
        }
        if (ids.length && !editorSession.current) setSelected(ids);
      }
      notify(
        t("canvas.workspace.toast.resultsSaved", {
          count: ids.length || outputs.length,
        }),
      );
      return true;
    } finally {
      if (internalOpts?.fromMotionQueue) backgroundMotionCommitRef.current = false;
      editorSaving.current = false;
      const client = creationClient(source.documentId);
      if (client.snapshot) client.install(client.snapshot);
    }
  };
  const commitNodeMotion = (
    projectId: string,
    nodeId: string,
    motion: MotionData,
    opts?: { silent?: boolean },
  ): Promise<boolean> =>
    enqueueMotionWrite(async () => {
      const nodeSession = editorSession.current;
      if (!nodeSession || nodeSession.itemId !== nodeId ||
        nodeSession.projection.client.id !== projectId || historyRef.current.present.id !== projectId) return false;
      invalidateScheduledAutosave();
      const isBg = Boolean(opts?.silent);
      editorSaving.current = true;
      if (isBg) backgroundMotionCommitRef.current = true;
      const client = creationClient(projectId);
      try {
        await saveQueue.current!.wait();
        const current = historyRef.current.present;
        if (current.id !== projectId) return false;
        if (!current.nodes.some((item) => item.id === nodeId)) return false;
        if (!(await persist(current))) {
          throw new Error(t("canvas.workspace.error.editorDraftSaveFailed"));
        }
        const latestDoc = historyRef.current.present;
        if (latestDoc.id !== projectId) return false;
        if (!latestDoc.nodes.some((item) => item.id === nodeId)) return false;
        const projection = workspaceProjection(projectId);
        try {
          await nodeSession.apply({ motion });
        } catch (error) {
          if (isBg || !(error instanceof CreationCommandError) ||
            !error.receipt.issues.some((issue) => issue.code === "revision_conflict")) throw error;
          await client.refresh();
          const latest = client.snapshot;
          const fresh = await projection.read(latest);
          const target = fresh.nodes.find((item) => item.id === nodeId);
          if (target?.type !== "motion" || lockedNodeIds(fresh.nodes).has(nodeId) ||
            editorSession.current !== nodeSession ||
            !window.confirm(t("canvas.workspace.conflict.motion"))) throw error;
          nodeSession.rebaseBasis(fresh, latest);
          await nodeSession.apply({ motion });
        }
        const snapshot = client.snapshot;
        let next: CanvasDocument;
        try {
          next = await projection.read(snapshot);
        } catch {
          throw new Error(t("canvas.workspace.error.editorRefreshFailed"));
        }
        if (historyRef.current.present.id === projectId) {
          const cur = historyRef.current.present;
          const merged = {
            ...next,
            viewport: cur.viewport,
            settings: cur.settings,
          };
          projection.baseline = merged;
          projection.basis = snapshot;
          setHistory((history) => ({ ...history, present: merged }));
          if (editorSession.current === nodeSession) nodeSession.rebaseBasis(merged, snapshot);
          const updatedNode = merged.nodes.find((item) => item.id === nodeId);
          if (updatedNode && editorOrigin.current?.nodeId === nodeId) {
            editorOrigin.current = captureEditorSource(projectId, updatedNode);
          }
        }
        if (!opts?.silent) {
          notify(t("canvas.workspace.toast.editorSaved"));
        }
        return true;
      } finally {
        if (isBg) backgroundMotionCommitRef.current = false;
        editorSaving.current = false;
        if (client.snapshot) client.install(client.snapshot);
      }
    });

  const publishNodeMotionResult = (
    source: ResultSource,
    result: LinkedMediaResult,
  ): Promise<boolean> =>
    enqueueMotionWrite(() =>
      addLinkedOutputs(source, [result], undefined, { fromMotionQueue: true }),
    );

  const editorOutputs = (
    outputs: readonly LinkedMediaResult[],
    task?: CanvasToolTask,
  ) => {
    return editorOrigin.current
      ? addLinkedOutputs(editorOrigin.current, outputs, task)
      : false;
  };
  const sourceFor = (node: CanvasNode): ResultSource => ({
    documentId: doc.id,
    nodeId: node.id,
    kind: node.type,
    src: node.data.src,
  });
  const closeAction = () => {
    if (editorSaving.current) return;
    setActionSession(null);
    root.current?.focus({ preventScroll: true });
  };
  const openNodeAction = (
    tool: CanvasToolId,
    source = single,
    parameters?: ToolParameters,
    composite?: import("../../media-tools/videoSelection").CompositeBinding,
  ) => {
    if (!source) return;
    const origin = sourceFor(source);
    const valid = validateNodeActionSource(historyRef.current.present, origin);
    if (valid.error) {
      notify(valid.error);
      return;
    }
    setMenu(null);
    setPanel(null);
    if (tool === "video-extend") {
      const next = createVideoExtensionDraft(
        historyRef.current.present,
        origin,
      );
      if (next.error) {
        notify(next.error);
        return;
      }
      // A model that continues its own clips (H3) extends seamlessly from cached latents.
      const draft = next.document.nodes.find((node) => node.id === next.ids[0]);
      const settings =
        draft && getNodeGenerationSettings(draft, backendCatalog.models);
      if (
        draft &&
        settings &&
        continuesOwnClip(
          source,
          creationClient(historyRef.current.present.id).snapshot?.jobs ?? [],
          settings.modelConfigId,
        ) &&
        backendModel(
          settings,
          backendCatalog.models,
        )?.inputRules.videoModes.includes("continuation")
      )
        draft.data.settings = { ...settings, videoMode: "continuation" };
      setActionSession(null);
      change(() => next.document);
      setSelected(next.ids);
      if (next.ids[0]) focusSelection(next.ids[0]);
      return;
    }
    const modalModes: Partial<Record<CanvasToolId, EditorMode>> = {
      layers: "layers",
      composition: "default",
      crop: "default",
      "audio-trim": "trim",
      "director-stage": "default",
    };
    if (modalModes[tool]) {
      openEditor(source, modalModes[tool]);
      return;
    }
    setEditing(null);
    editorOrigin.current = null;
    setActionSession({ ...origin, tool, token: crypto.randomUUID(), parameters, composite });
    focusSelection(source.id);
  };
  const saveActionDraft = (session: ResultSource, task: CanvasToolTask) => {
    const valid = validateNodeActionSource(historyRef.current.present, session);
    if ("error" in valid || task.sourceNodeIds[0] !== session.nodeId) return;
    if (JSON.stringify(valid.node.data.taskDraft) !== JSON.stringify(task))
      command({
        type: "update-node",
        id: session.nodeId,
        patch: { data: { taskDraft: task } },
      });
  };
  const importActionResults = (
    session: ResultSource & { token: string },
    task: CanvasToolTask,
  ) => {
    const valid = validateNodeActionSource(historyRef.current.present, session);
    if (valid.error) {
      notify(valid.error);
      return;
    }
    saveActionDraft(session, task);
    resultBinding.current = {
      ...session,
      actionToken: session.token,
      task,
    };
    if (resultInput.current) {
      resultInput.current.accept = "image/*,.heic,.heif,video/*,audio/*";
      resultInput.current.click();
    }
  };
  const runQuickAction = async (
    operation: (
      source: ResultSource,
      signal: AbortSignal,
    ) => Promise<LinkedMediaResult[]>,
    tool: CanvasToolId,
    parameters: ToolParameters = {},
  ) => {
    if (!single) return;
    const source = sourceFor(single);
    const valid = validateNodeActionSource(historyRef.current.present, source);
    if (valid.error) {
      notify(valid.error);
      return;
    }
    quickAction.current?.abort();
    const controller = new AbortController();
    quickAction.current = controller;
    setActionSession(null);
    notify(t("canvas.workspace.toast.processingMedia"));
    try {
      const outputs = await operation(source, controller.signal);
      if (!controller.signal.aborted)
        await addLinkedOutputs(
          source,
          outputs,
          createCanvasToolTask(tool, [source.nodeId], parameters),
        );
    } catch (error) {
      if (!controller.signal.aborted)
        notify(error instanceof Error ? error.message : t("canvas.workspace.toast.mediaProcessFailed"));
    } finally {
      if (quickAction.current === controller) quickAction.current = null;
    }
  };

  rt.resources = resources;
  rt.openEditor = openEditor;
  rt.openProjectEditor = openProjectEditor;
  rt.closeEditor = closeEditor;
  rt.commitEditorData = commitEditorData;
  rt.commitNodeMotion = commitNodeMotion;
  rt.publishNodeMotionResult = publishNodeMotionResult;
  rt.addLinkedOutputs = addLinkedOutputs;
  rt.editorOutputs = editorOutputs;
  rt.sourceFor = sourceFor;
  rt.closeAction = closeAction;
  rt.openNodeAction = openNodeAction;
  rt.saveActionDraft = saveActionDraft;
  rt.importActionResults = importActionResults;
  rt.runQuickAction = runQuickAction;
}
