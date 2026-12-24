
import { pinnedReferenceAssets } from "../../library/pinnedReferenceAssets.ts";
import { SaveQueue } from "../saveQueue.ts";
import { useCallback, useEffect, useRef } from "react";
import { flushSync } from "react-dom";
import { errorMessage } from "../../../backend/api.ts";
import { creationClient, CreationCommandError, itemSpec } from "../../../backend/creationClient.ts";
import { rebaseCanvasDocument } from "../../../backend/canvasRebase.ts";
import { getPendingRebase, setPendingRebase } from "./canvasConflictStore.ts";
import { fingerprint } from "../../../backend/generation.ts";

import { getEditingState } from "../../../backend/editSession.ts";
import { openBackendProject } from "../../../backend/projects.ts";
import { createWorkspaceProject, initializeWorkspace, listWorkspaceProjects, openWorkspaceProject, renameWorkspaceProject, saveWorkspaceDocument, trashWorkspaceProject, workspaceProjectPath, workspaceProjection, type WorkspaceProject } from "../../../backend/workspace";

import { fingerprintMatches } from "../../assistant/chatReferenceContent.ts";
import { referenceIssueText, referenceIssue } from "../connectionPolicy";

import { projectFrameCommand, referenceContentCommand } from "../generationReferenceEdit.ts";
import type { GenerationReferenceControls } from "../GenerationReferenceEditor";
import { lockedNodeIds } from "../hierarchy";
import { beginTransaction, commitTransaction, createHistory, executeCommand, recordChange, sameCanvasContent } from "../history";
import { type CanvasCommand, type CanvasDocument, type CanvasNode } from "../../providers/model";

import { deleteOpenProject, persistCurrentDocument } from "../projectManagement";
import type { ModelConfig } from "../../../backend/rules.ts";
import type { WorkspaceRuntime } from "./runtimeTypes.ts";

export function useWorkspaceDocument(rt: WorkspaceRuntime, readOnly: boolean) {
  const {
    doc,
    editing,
    editorOrigin,
    editorSaving,
    flow,
    flowSurface,
    frameCapabilities,
    historyRef,
    historyWriteVersion,
    historyRenderVersion,
    historyReplayQueue,
    historyReplaying,
    importAbort,
    mounted,
    notify,
    pointerGesture,
    projectRenaming,
    quickAction,
    ready,
    referenceAssets,
    referenceTarget,
    resultBinding,
    revealCreatedNodes,
    saveError,
    saveQueue,
    setActionSession,
    setArrivingNodes,
    setAssistantSelectionRequest,
    setAssistantSelectionSuppressed,
    setComposerPromptFocusRequest,
    setBusinessHistory,
    setComposerNodeId,
    setDismissedComposer,
    setEditing,
    setHand,
    setHistory,
    setHistoryReplaying,
    setInitializationError,
    setInteracting,
    setMeasurements,
    setMenu,
    setPageVisible,
    setPanel,
    setPreview,
    setProjectRenaming,
    setReady,
    setRename,
    setSaveStatus,
    setSelected,
    setSelectedEdges,
    setSwitching,
    setTextEditingId,
    setTextWindowId,
    setZoomMenu,
    projectInstallVersion,
    switchPending,
    switching,
    t,
    textEditingId,
    uploadTarget,
  } = rt;
  const workshopOpen = editing?.type === "character_workshop";

  const autosaveEpoch = useRef(0);
  const invalidateScheduledAutosave = useCallback(() => {
    autosaveEpoch.current++;
  }, []);

  const generationReferenceControls = (
    target: CanvasNode,
  ): GenerationReferenceControls => ({
    projectId: doc.id,
    nodes: [...doc.nodes, ...(doc.hiddenNodes ?? [])],
    visibleNodes: doc.nodes,
    assets: referenceAssets.assets,
    pinned: (() => {
      const snapshot = creationClient(doc.id).snapshot;
      const item = snapshot?.canvasItems.find((item) => item.id === target.id);
      const spec = item && itemSpec(snapshot, item);
      return snapshot && spec
        ? pinnedReferenceAssets(snapshot, spec.id)
        : [];
    })(),
    referenceId: (source) =>
      doc.edges.find(
        (edge) =>
          edge.intent !== "post_edit_result" &&
          edge.referenceBinding !== "pinned" &&
          edge.source === source &&
          edge.target === target.id,
      )?.id,
    issue: (source) => {
      const current = historyRef.current.present;
      const issue = referenceIssue(
        {
          ...current,
          nodes: [
            ...current.nodes,
            ...(current.hiddenNodes ?? []),
            ...(!current.nodes.some((node) => node.id === source.id) &&
            !current.hiddenNodes?.some((node) => node.id === source.id)
              ? [source]
              : []),
          ],
          hiddenNodes: [],
        },
        source.id,
        target.id,
      );
      return issue && issue !== "duplicate_relation"
        ? referenceIssueText(issue)
        : null;
    },
    prepareAsset: async (asset, signal) => {
      const bytes = await creationClient(doc.id).blob(asset.id);
      signal.throwIfAborted();
      if (!fingerprintMatches(asset, await fingerprint(bytes)))
        throw new Error(t("canvas.workspace.error.referenceAssetChanged"));
      {
        const client = creationClient(doc.id);
        const record = client.snapshot.assets.find(
          (item) => item.id === asset.id,
        );
        if (!record) throw new Error(t("canvas.workspace.error.assetMissing"));
        signal.throwIfAborted();
        return record.kind === "text"
          ? { text: await client.textContent(record.id) }
          : { src: await client.mediaUrl(record.id, { signal }) };
      }
    },
    onFrame: (source, field) => {
      const current = historyRef.current.present;
      const live = current.nodes.find((node) => node.id === target.id);
      const known = [...current.nodes, ...(current.hiddenNodes ?? [])].find((item) => item.id === source.id);
      const settings = live?.data.settings;
      if (current.id !== doc.id || !live || !settings || settings.videoMode !== "first-last" ||
          !target.data.settings || settings.modelConfigId !== target.data.settings.modelConfigId ||
          settings[field] !== target.data.settings[field] ||
          (known ? known.data.src !== source.data.src || known.data.backendAssetId !== source.data.backendAssetId
            : !source.data.backendAssetId || doc.nodes.some((item) => item.id === source.id)) ||
          lockedNodeIds(current.nodes).has(target.id) ||
          (field === "lastFrameNodeId" && !frameCapabilities.current.supportsLastFrame(settings)))
        throw new Error(t("canvas.workspace.error.referenceBatchStale"));
      const model = rt.backendCatalog.models.find((item: ModelConfig) => item.id === settings.modelConfigId);
      command(projectFrameCommand(current, live, known ?? source, field, model?.protocol));
    },
    onChange: (content, sources, presetEdited) => {
      const current = historyRef.current.present;
      if (current.id !== doc.id || lockedNodeIds(current.nodes).has(target.id))
        throw new Error(t("canvas.workspace.error.referenceBatchStale"));
      const edit = referenceContentCommand(
        current,
        target.id,
        content,
        sources,
        presetEdited,
      );
      command(edit);
    },
    removeReference: (source) => {
      const ids = historyRef.current.present.edges
        .filter(
          (edge) =>
            edge.intent !== "post_edit_result" &&
            edge.source === source.id &&
            edge.target === target.id,
        )
        .map((edge) => edge.id);
      if (ids.length) command({ type: "remove-edges", ids });
    },
  });
  const command = useCallback(
    (value: CanvasCommand) => {
      if (value.type !== "viewport" && getEditingState(historyRef.current.present.id)?.mode === "preview") return;
      setHistory((h) => executeCommand(h, value, frameCapabilities.current));
    },
    [],
  );
  const change = useCallback(
    (fn: (document: CanvasDocument) => CanvasDocument) => {
      if (getEditingState(historyRef.current.present.id)?.mode === "preview") return;
      setHistory((h) => recordChange(h, fn(h.present)));
    },
    [],
  );
  const begin = useCallback(() => {
    if (getEditingState(historyRef.current.present.id)?.mode === "preview") return;
    invalidateScheduledAutosave();
    setHistory(beginTransaction);
  }, [invalidateScheduledAutosave]);
  const end = useCallback(() => setHistory(commitTransaction), []);

  if (!saveQueue.current) {
    saveQueue.current = new SaveQueue(async ({ snapshot, saveView }) => {
      try {
        if (getEditingState(snapshot.id)?.mode === "preview") return false;
        const pending = getPendingRebase();
        if (pending?.projectId === snapshot.id && pending.rebased.merged !== snapshot) return false;
        const projection = workspaceProjection(snapshot.id);
        // Business saves share a barrier with navigation. View saves carry
        // tab preferences and can finish independently of that barrier.
        if (!projection.baseline || !sameCanvasContent(snapshot, projection.baseline))
          await saveWorkspaceDocument(snapshot, { saveView: false });
        saveError.current = "";
        if (historyRef.current.present === snapshot)
          setSaveStatus({ state: "saved" });
        if (saveView) {
          void projection.saveView(snapshot).then(() => {
            if (historyRef.current.present !== snapshot || !projection.viewError) return;
            setSaveStatus({ state: "savedViewFailed", warning: projection.viewError });
          });
        }
        return true;
      } catch (error) {
        const message =
          error instanceof CreationCommandError &&
          error.receipt.issues.some((issue) => issue.code === "revision_conflict")
            ? t("errors.backend.saveConflict")
            : errorMessage(error);
        saveError.current = message;
        setSaveStatus({ state: "failed", error: message });
        return false;
      }
    });
  }
  const persist = useCallback(
    (
      snapshot: CanvasDocument,
      saveView = true,
      automatic = false,
    ): Promise<boolean> =>
      saveQueue.current!.enqueue(
        { snapshot, saveView },
        automatic ? snapshot.id : undefined,
      ),
    [],
  );
  const commitCanvasCommand = async (value: CanvasCommand, failureMessage: string) => {
    const current = historyRef.current;
    if (switchPending.current) throw new Error(failureMessage);
    const next = executeCommand(current, value, frameCapabilities.current).present;
    invalidateScheduledAutosave();
    if (!(await persist(next, false))) throw new Error(saveError.current || failureMessage);
    if (historyRef.current.present.id !== next.id) throw new Error(failureMessage);
    // A caller may open an editor immediately and flush the current document.
    // Publish the acknowledged command before that caller can read the old one.
    flushSync(() => command(value));
  };

  const replayHistory = (forward = false) => {
    if (getEditingState(historyRef.current.present.id)?.mode === "preview") return;
    if (historyReplayQueue.current) {
      historyReplayQueue.current.push(forward);
      return;
    }
    const requests = [forward];
    historyReplayQueue.current = requests;
    setHistoryReplaying(true);
    const projectId = historyRef.current.present.id;
    void (async () => {
      if (!(await persist(historyRef.current.present, false))) return;
      for (const redo of requests) {
        if (switchPending.current || historyRef.current.present.id !== projectId)
          return;
        await creationClient(projectId).undo(redo);
      }
    })()
      .catch((error) => notify(errorMessage(error)))
      .finally(() => {
        historyReplayQueue.current = null;
        setHistoryReplaying(false);
      });
  };

  const installDocument = useCallback(
    (next: CanvasDocument, fit = false) => {
      projectInstallVersion.current++;
      importAbort.current?.abort();
      importAbort.current = null;
      resultBinding.current = null;
      setEditing(null);
      setActionSession(null);
      quickAction.current?.abort();
      setPreview(null);
      editorOrigin.current = null;
      referenceTarget.current = null;

      uploadTarget.current = null;
      setArrivingNodes(new Set());
      setHistory(createHistory(next));
      setSaveStatus({ state: "saved" });
      setMeasurements({});
      setSelected([]);
      setComposerNodeId(null);
      setTextEditingId(null);
      setTextWindowId(null);
      setDismissedComposer(null);
      setInteracting(false);
      pointerGesture.current.cancel();
      flowSurface.current?.cancel();
      setSelectedEdges([]);
      setPanel(null);
      setAssistantSelectionRequest(0);
      setAssistantSelectionSuppressed(null);
      setComposerPromptFocusRequest(null);
      setMenu(null);
      setRename(null);
      setZoomMenu(false);
      setHand(false);
      const { pathname, search, hash } = window.location;
      const projectPath = workspaceProjectPath(next.id);
      if (pathname !== projectPath) {
        window.history.replaceState(window.history.state, "", `${projectPath}${search}${hash}`);
      }
      const fitAll =
        fit ||
        (next.viewPersisted === false && next.nodes.length > 0);
      if (flow.viewportInitialized) {
        void flow.setViewport(next.viewport);
      } else {
        requestAnimationFrame(() => void flow.setViewport(next.viewport));
      }
      if (fitAll) {
        requestAnimationFrame(() =>
          void flow.fitView({ padding: 0.25, maxZoom: 1, duration: 250 }),
        );
      }
    },
    [flow, projectInstallVersion, setSaveStatus],
  );

  const switchDocument = useCallback(
    async (
      read: () => CanvasDocument | Promise<CanvasDocument>,
      fit = false,
      throwOnFailure = false,
    ) => {
      if (switchPending.current) return false;
      switchPending.current = true;
      setSwitching(true);
      const source = creationClient(historyRef.current.present.id);
      source.pauseDisplayReads();
      let installed = false;
      // The workspace is inert until saving and loading finish, so later edits cannot be lost.
      importAbort.current?.abort();
      try {
        if (
          getEditingState(historyRef.current.present.id)?.mode !== "preview" &&
          !(await persistCurrentDocument(
            () => historyRef.current.present,
            persist,
          ))
        ) {
          if (throwOnFailure) throw new Error(t("canvas.workspace.error.switchSaveFailed"));
          return false;
        }
        const next = await read();
        installDocument(next, fit);
        installed = true;
        return true;
      } catch (error) {
        try {
          const current = historyRef.current.present;
          if (getEditingState(current.id)?.mode !== "preview") await openBackendProject(current.id, current.title);
        } catch (reopenError) {
          const message = t("canvas.workspace.error.switchReopenFailed", {
            error: errorMessage(reopenError),
          });
          if (throwOnFailure) throw new Error(message);
          notify(message);
          return false;
        }
        if (throwOnFailure) throw error;
        notify(error instanceof Error ? error.message : t("canvas.workspace.error.openCanvasFailed"));
        return false;
      } finally {
        if (!installed) source.resumeDisplayReads();
        switchPending.current = false;
        setSwitching(false);
      }
    },
    [installDocument, persist, notify],
  );

  const renameCurrentProject = async (name: string) => {
    if (switchPending.current) throw new Error(t("canvas.workspace.error.projectSaving"));
    const projectId = historyRef.current.present.id;
    switchPending.current = true;
    setProjectRenaming(true);
    try {
      if (
        !(await persistCurrentDocument(
          () => historyRef.current.present,
          persist,
        ))
      )
        throw new Error(t("canvas.workspace.error.renameUnsaved"));
      const project = (await listWorkspaceProjects()).projects.find(
        (item) => item.id === projectId,
      );
      if (!project) throw new Error(t("canvas.workspace.error.projectMissing"));
      const renamed = await renameWorkspaceProject(project, name);
      const projectFields = { title: renamed.name, defaultNameIndex: renamed.defaultNameIndex };
      const withProjectName = (document: CanvasDocument) => ({ ...document, ...projectFields });
      const document = withProjectName(historyRef.current.present);
      // Project metadata must stay consistent across canvas undo/redo.
      setHistory((current) => ({
        ...current,
        present: withProjectName(current.present),
        past: current.past.map(withProjectName),
        future: current.future.map(withProjectName),
        transaction: current.transaction ? withProjectName(current.transaction) : null,
      }));
      await saveWorkspaceDocument(document);
    } finally {
      switchPending.current = false;
      setProjectRenaming(false);
    }
  };

  const renameProject = async (project: WorkspaceProject, nextName: string) => {
    if (project.id === historyRef.current.present.id)
      return renameCurrentProject(nextName);
    if (switchPending.current) throw new Error(t("canvas.workspace.error.projectSaving"));
    await renameWorkspaceProject(project, nextName);
  };

  const deleteProject = async (project: WorkspaceProject) => {
    if (switchPending.current) throw new Error(t("canvas.workspace.error.projectSaving"));
    if (project.id !== historyRef.current.present.id) {
      await trashWorkspaceProject(project);
      return;
    }
    // The open project goes away with its lease, so the workspace must move to
    // another document instead of saving into a deleted folder. The move starts
    // once the project is gone; loading the next canvas must not hold the
    // confirmation open, because that can take as long as the project is big.
    switchPending.current = true;
    setSwitching(true);
    importAbort.current?.abort();
    const openNext = async (
      next: WorkspaceProject | undefined,
      taken: Set<string>,
    ) => {
      if (next) installDocument(await openWorkspaceProject(next), true);
      else {
        let freshName = t("canvas.workspace.error.projectUntitled");
        for (let suffix = 2; ; suffix++) {
          if (!taken.has(freshName.toLocaleLowerCase())) break;
          freshName = t("canvas.workspace.error.projectUntitledSuffix", {
            suffix,
          });
        }
        installDocument(
          await openWorkspaceProject(
            await createWorkspaceProject(freshName, crypto.randomUUID()),
          ),
          true,
        );
      }
    };
    try {
      await deleteOpenProject(project, {
        // The open canvas already holds the authoritative revision; deleting it
        // must not transfer the same snapshot again.
        snapshot: creationClient(project.id).snapshot,
        flush: async () => {
          if (
            !(await persistCurrentDocument(
              () => historyRef.current.present,
              persist,
            ))
          )
            throw new Error(t("canvas.workspace.error.deleteUnsaved"));
        },
        list: listWorkspaceProjects,
        trash: trashWorkspaceProject,
        openNext,
        fail: (error) =>
          notify(
            t("canvas.workspace.error.deletedNextOpenFailed", {
              error: errorMessage(error),
            }),
          ),
        settle: () => {
          switchPending.current = false;
          setSwitching(false);
        },
      });
    } catch (error) {
      switchPending.current = false;
      setSwitching(false);
      throw error;
    }
  };

  useEffect(() => {
    let alive = true;
    const init = async () => {
      try {
        const document = await initializeWorkspace();
        if (!alive) return;
        installDocument(document);
        setReady(true);
      } catch (error) {
        if (alive) setInitializationError(errorMessage(error));
      }
    };
    void init();
    return () => {
      alive = false;
      importAbort.current?.abort();
    };
  }, [installDocument, notify]);
  useEffect(() => {
    if (readOnly || !ready || switching || projectRenaming || historyReplaying || editorSaving.current) return;
    // An open editing transaction (inline text, layer and other drag edits) must
    // not be flushed mid-gesture. Saving each keystroke rewrote the text asset,
    // moved the item's binding and re-rendered the field, which dropped the
    // caret and split IME composition. finishTextEdit flushes when the edit ends.
    if (historyRef.current.transaction) return;
    if (getPendingRebase()?.projectId === doc.id) return;
    const baseline = workspaceProjection(doc.id).baseline;
    const contentChanged = !baseline || !sameCanvasContent(doc, baseline);
    const epoch = autosaveEpoch.current;
    if (contentChanged) setSaveStatus({ state: "saving" });
    const timeout = setTimeout(() => {
      // An editor transaction explicitly flushes the current canvas draft.
      // Its preceding timer must not save that old document after the receipt.
      if (epoch === autosaveEpoch.current && !switchPending.current && !editorSaving.current)
        void persist(doc, true, true);
    }, contentChanged ? 450 : 900);
    return () => clearTimeout(timeout);
  }, [doc, ready, switching, projectRenaming, historyReplaying, persist, textEditingId, rt.history.transaction, readOnly]);
  useEffect(() => {
    if (!ready || workshopOpen) return;
    const client = creationClient(doc.id),
      projection = workspaceProjection(doc.id),
      queue = saveQueue.current!;
    let active = true,
      token = 0,
      waitingForSave = false;
    const update = () => {
      // historyRef describes the last render. A queued write already owns the
      // next document, even before that ref changes. Resume after it renders.
      if (!active || historyWriteVersion.current !== historyRenderVersion) return;
      // A pending paste can make a later local delete look clean against
      // the old baseline until the paste receipt reaches the save queue.
      if (queue.busy) {
        if (!waitingForSave) {
          waitingForSave = true;
          void queue.wait().then(() => {
            waitingForSave = false;
            update();
          });
        }
        return;
      }
      const current = historyRef.current.present;
      if (editorSaving.current || historyRef.current.transaction || getPendingRebase()?.projectId === doc.id) return;
      const baseline = projection.baseline;
      if (baseline && !sameCanvasContent(current, baseline)) {
        const snapshot = client.snapshot;
        if (!snapshot || snapshot === projection.basis || readOnly) return;
        const ticket = ++token;
        queue.runWhenIdle(async () => {
          try {
            const next = await projection.read(snapshot);
            if (!active || ticket !== token || queue.hasQueuedSave || editorSaving.current ||
              historyRef.current.transaction || historyWriteVersion.current !== historyRenderVersion ||
              current !== historyRef.current.present || client.snapshot !== snapshot ||
              projection.baseline !== baseline) return;
            invalidateScheduledAutosave();
            let rebased;
            try {
              rebased = rebaseCanvasDocument(baseline, current, next);
            } catch (error) {
              saveError.current = errorMessage(error);
              setSaveStatus({ state: "failed", error: saveError.current });
              return;
            }
            projection.baseline = next;
            projection.basis = snapshot;
            if (rebased.conflicts.length) {
              const partial = sameCanvasContent(rebased.merged, next)
                ? undefined : persist(rebased.merged, false);
              setPendingRebase({ projectId: doc.id, rebased, partial });
            } else if (!sameCanvasContent(current, rebased.merged)) {
              notify(t("canvas.workspace.conflict.autoMerged"));
            }
            setHistory((history) => ({ ...history, present: rebased.merged }));
          } catch (error) {
            if (active) notify(errorMessage(error));
          }
        });
        return;
      }
      const ticket = ++token,
        snapshot = client.snapshot;
      void projection
        .read(snapshot)
        .then((next) => {
          if (active && queue.busy) {
            update();
            return;
          }
          // Editor commits and newer notifications may finish while read()
          // hydrates resources. A late read must not roll their CAS basis back,
          // including when its visible content happens to be unchanged.
          if (
            !active ||
            historyWriteVersion.current !== historyRenderVersion ||
            ticket !== token ||
            editorSaving.current ||
            client.snapshot !== snapshot ||
            historyRef.current.present !== current
          )
            return;
          if (next.title === current.title && sameCanvasContent(next, current)) {
            projection.baseline = current;
            projection.basis = snapshot;
            return;
          }
          const merged = {
            ...next,
            viewport: current.viewport,
            settings: current.settings,
          };
          // Compare authoritative identities, including hidden items that have
          // never been visible. History replay and re-showing retain them.
          const known = new Set(
            (projection.basis?.canvasItems ?? []).map((item) => item.id),
          );
          projection.baseline = merged;
          projection.basis = snapshot;
          setHistory((history) => ({ ...history, present: merged }));
          const created = next.nodes.filter((node) => !known.has(node.id));
          if (created.length) requestAnimationFrame(() => {
            // Installing the refresh restarts this listener. Its viewport work
            // still belongs to the mounted project, not the old subscription.
            if (!readOnly && mounted.current && historyRef.current.present.id === current.id) revealCreatedNodes.current(created, next.nodes);
          });
        })
        .catch((error) => active && notify(errorMessage(error)));
    };
    const unsubscribe = client.listen(update);
    update();
    return () => {
      active = false;
      unsubscribe();
    };
  }, [doc.id, ready, notify, historyRenderVersion, readOnly, rt.history.transaction, workshopOpen]);
  useEffect(() => {
    if (!ready) return;
    const projection = workspaceProjection(doc.id);
    const updateMedia = () => {
      if (projection.baseline)
        projection.baseline = projection.withMediaAvailability(projection.baseline);
      const apply = (document: CanvasDocument) =>
        document.id === doc.id ? projection.withMediaAvailability(document) : document;
      setHistory((history) => ({
        ...history,
        present: apply(history.present),
        past: history.past.map(apply),
        future: history.future.map(apply),
        transaction: history.transaction ? apply(history.transaction) : null,
      }));
    };
    const unsubscribe = creationClient(doc.id).listenMedia(updateMedia);
    updateMedia();
    return unsubscribe;
  }, [doc.id, ready]);
  useEffect(() => {
    if (!ready || switching || workshopOpen) return;
    const abort = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    let active = true,
      loaded = false,
      sequence = 0;
    const refresh = () => {
      const ticket = ++sequence;
      clearTimeout(timer);
      timer = setTimeout(() => {
        void creationClient(doc.id)
          .history(abort.signal)
          .then((entries) => {
            if (active && sequence === ticket) {
              loaded = true;
              const undo = entries.find((entry) => entry.state === "applied");
              const redo = entries.find((entry) => entry.state === "undone");
              setBusinessHistory({
                undo: !!undo, redo: !!redo, undoSource: undo?.source, redoSource: redo?.source,
              });
            }
          })
          .catch((error) => active && notify(errorMessage(error)));
      }, loaded ? 0 : 1500);
    };
    const unsubscribe = creationClient(doc.id).listen(refresh);
    refresh();
    return () => {
      active = false;
      clearTimeout(timer);
      abort.abort();
      unsubscribe();
    };
  }, [doc.id, ready, switching, notify, workshopOpen]);
  useEffect(() => {
    const epoch = autosaveEpoch.current;
    const canPersist = !editorSaving.current;
    const flush = () => {
      setPageVisible(!document.hidden);
      if (document.visibilityState === "hidden" && !readOnly && ready && canPersist &&
        epoch === autosaveEpoch.current && !editorSaving.current)
        void persist(historyRef.current.present);
    };
    document.addEventListener("visibilitychange", flush);
    return () => document.removeEventListener("visibilitychange", flush);
  }, [doc, persist, ready, readOnly]);
  rt.generationReferenceControls = generationReferenceControls;
  rt.command = command;
  rt.commitCanvasCommand = commitCanvasCommand;
  rt.change = change;
  rt.invalidateScheduledAutosave = invalidateScheduledAutosave;
  rt.begin = begin;
  rt.end = end;
  rt.persist = persist;
  rt.replayHistory = replayHistory;
  rt.installDocument = installDocument;
  rt.switchDocument = switchDocument;
  rt.renameCurrentProject = renameCurrentProject;
  rt.renameProject = renameProject;
  rt.deleteProject = deleteProject;
}
