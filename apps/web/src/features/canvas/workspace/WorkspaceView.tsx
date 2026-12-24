import { LeaveWorkspace } from "../folderSwitch";
import { EditorModeSwitchContext, WorkspaceModeSwitch } from "./WorkspaceModeSwitch";
import { WorkspacePreview } from "./WorkspacePreview";
import { EditorHost } from "./EditorHost";
import { GenerationComposerDock } from "./GenerationComposerDock";
import { NodeActionDock } from "./NodeActionDock";
import { WorkspaceSideDrawer } from "./WorkspaceSideDrawer";
import { WorkspaceTopbar } from "./WorkspaceTopbar";
import {
  WorkspaceDraftRetryDialog,
  WorkspaceModalDialogs,
  WorkspaceOverlayDialogs,
} from "./WorkspaceDialogs";
import { useChatResultLocation } from "./useChatResultLocation";
import type { EditingState } from "../../../backend/editSession.ts";
import type { EditSession } from "./EditSession.tsx";
import { projectDisplayName } from "../projectDisplayName";
import { persistCurrentDocument } from "../projectManagement";
import { DesktopSidebar } from "./DesktopSidebar";
import { Background, BackgroundVariant, MiniMap, SelectionMode, ViewportPortal } from "@xyflow/react";

import "@xyflow/react/dist/style.css";
import { videoOrigins, videoSelection, type CompositeBinding } from "../../media-tools/videoSelection";
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore, type CSSProperties } from "react";
import type { NodeConflictResolution } from "../../../backend/canvasRebase.ts";
import { checkConflictChoices, getPendingRebase, setPendingRebase, subscribePendingRebase } from "./canvasConflictStore.ts";
import { NodeConflictOverlay } from "./NodeConflictOverlay.tsx";
import { resolveCanvasLink as resolveChatCanvasLink, type AssistantModelSelection } from "../../../backend/chat.ts";
import { settleChatDraft } from "../../../backend/chatDrafts.ts";
import { createNode, type CanvasNode } from "../../providers/model.ts";

import { errorMessage } from "../../../backend/api.ts";
import { creationClient, objectVersion, visibleItems } from "../../../backend/creationClient.ts";
import { showExistingItem } from "../canvasAssetPlacement.ts";

import { createWorkspaceProject, listWorkspaceProjects, openWorkspaceProject, saveWorkspaceDocument, workspaceProjection, workspaceProjectPath } from "../../../backend/workspace";
import {
  VIDEO_EXAMPLE_ID,
  availableExamples,
  loadExampleCatalog,
  type ExampleEntry,
} from "./example/exampleCatalog.ts";
import { useExampleImport } from "./example/useExampleImport.ts";

import { AssistantPanel } from "../../assistant/AssistantPanel";
import { canvasNodeState, liveFocusInstallAllowed, sameCanvasDocument, type CanvasNodeState } from "../../assistant/assistantCanvasLink";
import { AssetMediaActive } from "../../library/useAssetMedia.tsx";
import { CanvasActionsContext } from "../CanvasActionsContext";
import { CanvasConnectionLine, CanvasConnectionPreview, CanvasInteractionOverlay } from "../CanvasConnections";

import { CanvasCreationMenu, CreationMenuContent } from "../CanvasCreationMenu";
import { CanvasFlowSurface } from "../CanvasFlowSurface";

import { CanvasIcon } from "../CanvasIcon";
import { CanvasPlaybackProvider } from "../CanvasMediaPreview";
import { CanvasNotifications } from "../CanvasNotifications";

import { CanvasToolRail } from "../CanvasToolRail";
import { canStartReference, connectedCreationKinds } from "../connectionPolicy";
import { REFERENCE_PORT_ICON_SIZE, REFERENCE_PORT_SIZE, referencePortDirection, referencePortIcon } from "../connectionPorts";
import { batchCreationKinds, SELECTION_PADDING, SELECTION_PORT_SIZE } from "../selectionReferences";

import "../multi-selection.css";
import { CreationRipples } from "../CreationRipples.tsx";
import { canvasDotGrid } from "../creationRipples.ts";
import "../node-reference-ports.css";
import "../control-theme.css";
import { CANVAS_CREATION_TOOLS } from "../../media-tools/creationTools";
import { absolutePosition, arrangeNodes } from "../geometry";

import "../../library/library.css";

import { canAddReference, MAX_ZOOM, MIN_ZOOM } from "../../providers/model";
import { gridSplitImage } from "../nodeActionWorkflow";

import { NodeSelectionToolbar } from "../NodeSelectionToolbar";
import { TextNodeWindow } from "../TextNodeWindow";
import { SelectionBarAnchor } from "../SelectionBarAnchor";
import { layoutGroup, orderNodesForCanvas, unstackSelection, type GroupLayout } from "../operations";

import {
  appShortcutsAvailable,
  shortcutAriaKeys,
  shortcutKeys,
} from "../shortcuts";
import { useAppShortcuts } from "./useAppShortcuts";
import "../settings.css";
import type { SettingsModelKind } from "../../providers/ModelServiceForm";
import { dismissModelSetup, needsFirstCanvasSetup } from "../../providers/ModelSetup";
import type { WorkspaceMode } from "../workspaceMode";

import { WelcomeScreen } from "../WelcomeScreen";
import { firstRunCapabilities, hasFirstCanvasModel } from "../../providers/firstRunModels";
import { newNodeGenerationSettings } from "../../providers/modelResolution";
import { alignNodes, type Alignment } from "../snapping";

import "../themes.css";
import { TimelineOutputShortcut, useTimelineOutput } from "../../timeline/TimelineOutput";
import { createCanvasToolTask, transcriptionSelection } from "../../media-tools/toolCatalog";

import { translateToolText } from "../../media-tools/toolText.ts";
import { TooltipButton } from "../TooltipButton";

import { toolModelSetup } from "../../providers/ToolModelSetup";
import { captureVideoEndpoint, extractVideoAudio } from "../../media-tools/videoActionRuntime";
import "../workspace.css";
import "../workspace-modes.css";
import "../../../desktop-chrome.css";
import type { WorkspaceRuntime } from "./runtimeTypes.ts";
import { IconButton, nodeKindKeys, nodeTypes, edgeTypes, referenceSideKeys } from "./workspaceChrome.tsx";

const PipelineDrawer = lazy(() => import("../PipelineDrawer").then((m) => ({ default: m.PipelineDrawer })));
const VideoLinkDialog = lazy(() => import("../../media-tools/VideoLinkDialog").then((m) => ({ default: m.VideoLinkDialog })));
const NodeVersionHistory = lazy(() => import("../NodeVersionHistory").then((m) => ({ default: m.NodeVersionHistory })));



export function WorkspaceView({ rt, editingState, editSession }: {
  rt: WorkspaceRuntime;
  editingState?: EditingState;
  editSession: EditSession;
}) {
  const readOnly = editingState?.mode === "preview";
  const editHandoffPending = editSession.working && !readOnly;
  const assistantModel = useRef<{ projectId: string; selection: AssistantModelSelection | null }>(null);
  const reportAssistantRuntime = rt.backendCatalog.reportAssistantRuntime;
  const onAgentModel = useCallback((projectId: string, selection: AssistantModelSelection | null) => {
    assistantModel.current = { projectId, selection };
    reportAssistantRuntime(projectId, selection?.runtime ?? null, selection?.runtimeModel);
  }, [reportAssistantRuntime]);
  const timelineOutput = useTimelineOutput(rt.doc.id, rt.doc.nodes);
  const [framePicker, setFramePicker] = useState<((source: CanvasNode) => void) | undefined>();
  const runLayoutPending = useRef(false);
  const {
    actions,
    activeAction,
    addNode,
    assetListAnchor,
    assistantLayout,
    assistantVisible,
    canvasRegion,
    canvasVisible,
    workspaceMode,
    changeWorkspaceMode,
    assistantOpen,
    assistantOpenRequest,
    assistantSelectionRequest,
    assistantSelectionSuppressed,
    composerPromptFocusRequest,
    backendCatalog,
    begin,
    beginDrag,
    businessHistory,
    bypassSnapping,
    center,
    change,
    changeTool,
    command,
    commitCanvasCommand,
    composerNode,
    connect,
    connectionStarted,
    contextItems,
    copy,
    cut,
    duplicate,
    deleteProject,
    dismiss,
    doc,
    downloadNode,
    downloadGroup,
    runGroupWorkflow,
    activePipeline,
    selectedGroupPipeline,
    controlPipeline,
    pipelineControlBusy,
    editProjectNameId,
    editing,
    invalidateScheduledAutosave,
    saveQueue,
    end,
    endDrag,
    exportDocument,
    fileInput,
    fit,
    flow,
    flowSurface,
    focusSelection,
    group,
    hand,
    hasToolbar,
    help,
    historyRef,
    importAbort,
    historyReplaying,
    importActionResultFiles,
    importCanvasArchive,
    importDocument,
    importFiles,
    importInput,
    importUrl,
    initializationError,
    installDocument,
    interacting,
    jobs,
    libraryOpen,
    locale,
    lockedIds,
    marqueeClick,
    menu,
    menuButton,
    minimap,
    notifications,
    notify,
    onConnectEnd,
    onNodesChange,
    onWorkspaceKey,
    openEditor,
    openFilePicker,
    openNodeAction,
    pageVisible,
    panel,
    panning,
    paste,
    pendingBatchPreviews,
    pendingConnection,
    persist,
    pointerGesture,
    portMetrics,
    preview,
    projectRenaming,
    projected,
    ready,
    referencePreviews,
    referenceTarget,
    references,
    removeSelected,
    renameCurrentProject,
    renameProject,
    replayHistory,
    resultInput,
    root,
    runQuickAction,
    runToolTask,
    saveStatus,
    saveStatusText,
    selectAndFocus,
    selected,
    selectedEdges,
    selectedNodes,
    selectedRef,
    selectionAtPointerDown,
    selectionGeometry,
    selectionNodes,
    selectionPresentation,
    selectionReferenceReason,
    setAssistantModels,
    setAssistantOpen,
    setAssistantSelectionRequest,
    setAssistantSelectionSuppressed,
    setComposerPromptFocusRequest,
    setDismissedComposer,
    setEditProjectNameId,
    setHelp,
    setHistory,
    setHoveredNode,
    setInteracting,
    setLibraryOpen,
    setLocale,
    setMenu,
    setMinimap,
    setPreview,
    setSaveStatus,
    setSelected,
    setSelectedEdges,
    setSettingsModelKind,
    setSettingsOpen,
    setShowEdges,
    setTextEditingId,
    setTextWindowId,
    setVersionHistory,
    setWelcomeOpen,
    setZoom,
    setZoomMenu,
    settingsModelKind,
    settingsOpen,
    showAssistant,
    showEdges,
    single,
    snapshotModel,
    spacePressed,
    stack,
    subjectImport,
    switchDocument,
    setSwitching,
    switching,
    switchPending,
    syncServiceResults,
    t,
    textWindowNode,
    theme,
    togglePanel,
    toolCatalog,
    toolRevision,
    toolbarElement,
    ungroup,
    uploadTarget,
    versionHistory,
    viewportMoving,
    welcomeOpen,
    zoom,
    zoomMenu,
  } = rt;

  const [focusVideoLimit, setFocusVideoLimit] = useState(false);
  const canvasEntry = useRef<((ready: boolean) => void) | null>(null);
  const historyLabel = (action: "undo" | "redo", source?: string) =>
    source === "external" || source === "agent"
      ? t(`canvas.workspace.toolbar.${action}.${source}`)
      : t(`canvas.workspace.toolbar.${action}`);
  const [collabSource, setCollabSource] = useState<"external" | "agent" | null>(null);
  useEffect(() => {
    setCollabSource(null);
    if (!ready) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const unsubscribe = creationClient(doc.id).listenExternalActivity((source) => {
      setCollabSource(source);
      if (timer) clearTimeout(timer);
      timer = setTimeout(() => setCollabSource(null), 8000);
    });
    return () => {
      unsubscribe();
      if (timer) clearTimeout(timer);
    };
  }, [doc.id, ready]);
  const pendingRebase = useSyncExternalStore(
    subscribePendingRebase,
    getPendingRebase,
    getPendingRebase,
  );
  const handleApplyRebaseConflicts = useCallback(
    async (choices: Record<string, NodeConflictResolution>) => {
      if (!pendingRebase || pendingRebase.projectId !== doc.id) return;
      await saveQueue.current!.wait();
      const current = () => getPendingRebase() === pendingRebase && historyRef.current.present.id === doc.id;
      if (!current()) return;
      const projection = workspaceProjection(doc.id);
      const latest = await projection.client.refresh();
      const remote = await projection.read(latest);
      const checked = await checkConflictChoices(pendingRebase, choices, remote);
      if (!current()) return;
      if (projection.client.snapshot !== latest) {
        throw new Error(t("errors.backend.saveConflict"));
      }
      projection.baseline = remote;
      projection.basis = latest;
      setPendingRebase(checked.conflicts.length ? { projectId: doc.id, rebased: checked } : null);
      setHistory((history) => ({ ...history, present: {
        ...checked.merged, viewport: history.present.viewport, settings: history.present.settings,
      } }));
    },
    [pendingRebase, doc.id, historyRef, saveQueue, setHistory, t],
  );
  const currentDraft = useMemo(() => composerNode?.type === "video"
    ? jobs.find((job) => job.nodeId === composerNode.id && job.deliveredAssetId && job.serviceTask?.draftState)
    : undefined, [jobs, composerNode?.id, composerNode?.type]);
  const retryDialog = useRef<HTMLDialogElement>(null);
  const [retry, setRetry] = useState<{ id: string; unknown: string } | null>(null);
  async function finalizeDraft(id: string, confirmed?: string) {
    try {
      if (readOnly || !(await persist(historyRef.current.present))) return;
      const unknown = jobs.find((job) => job.taskId === id)?.serviceTask?.unknownFinalJobId;
      if (confirmed && unknown !== confirmed) return;
      if (unknown && !confirmed) {
        setRetry({ id, unknown });
        retryDialog.current?.showModal();
        return;
      }
      const receipt = await creationClient(doc.id).finalizeDraft(id, unknown);
      if (receipt.status === "accepted") notify(t("canvas.workspace.toast.generationSubmitted"));
    } catch (error) {
      notify(errorMessage(error));
    }
  }
  const origins = useMemo(() => videoOrigins(jobs), [jobs]);
  const videoContext = useMemo(() => videoSelection(
    single ? [single] : selectedNodes, doc.nodes, origins,
  ), [single, selectedNodes, doc.nodes, origins]);
  const applyMask = ({ content, binding }: { content: CanvasNode; binding: CompositeBinding }) => {
    if (readOnly || lockedIds.has(content.id)) return;
    if (content.id !== single?.id) setSelected([content.id]);
    openNodeAction("video-mask-composite", content, undefined, binding);
  };
  const actionCapability = activeAction ? toolCatalog.capabilities[activeAction.tool] : undefined;
  function openModelSettings(kind: SettingsModelKind | null = null) {
    setSettingsModelKind(kind);
    setSettingsOpen(true);
  }

  const modelSetupFor = (requirement: string | typeof actionCapability) =>
    toolModelSetup(toolCatalog.modelSetup, requirement, backendCatalog, openModelSettings,
      backendCatalog.error || toolCatalog.error);
  const actionSetup = activeAction ? modelSetupFor(actionCapability) : undefined;

  const transcriptionQuery = useRef<symbol | null>(null);
  useEffect(() => () => {
    transcriptionQuery.current = null;
  }, [doc.id, single?.id, activeAction?.token, editing, readOnly, settingsOpen]);

  async function transcribe() {
    if (!single || transcriptionQuery.current || switchPending.current) return;
    const origin = rt.sourceFor(single);
    const query = Symbol();
    transcriptionQuery.current = query;
    const tools = await toolCatalog.refresh();
    if (transcriptionQuery.current !== query) return;
    transcriptionQuery.current = null;
    if (switchPending.current || historyRef.current.present.id !== origin.documentId ||
        selectedRef.current.length !== 1 || selectedRef.current[0] !== single.id) return;
    const entry = tools?.find((item) => item.id === "audio-transcribe");
    if (!entry) {
      notify(t("canvas.workspace.toast.toolUnavailable"));
      return;
    }
    const selection = transcriptionSelection(entry);
    if (selection.mode === "direct") {
      const task = createCanvasToolTask(entry.id, [single.id], { transcriptionModelConfigId: selection.modelId });
      void runToolTask(origin, task, entry);
    } else {
      openNodeAction(entry.id, single);
    }
  }

  function resolveCanvasEntry(ready: boolean) {
    canvasEntry.current?.(ready);
    canvasEntry.current = null;
  }
  useEffect(() => () => resolveCanvasEntry(false), [doc.id]);
  const canvasModelReady = () => backendCatalog.connected && !backendCatalog.loading && hasFirstCanvasModel(backendCatalog.generationModels);
  function requestCanvasEntry(): boolean | Promise<boolean> {
    if (readOnly || !needsFirstCanvasSetup() || canvasModelReady()) return true;
    if (canvasEntry.current) return false;
    openModelSettings("image");
    return new Promise(resolve => { canvasEntry.current = resolve; });
  }
  const { viewChatResult, locateCanvasItem } = useChatResultLocation(rt, requestCanvasEntry);

  const waitForCanvasFrame = () =>
    new Promise<void>((resolve) =>
      requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
    );

  const showCanvasSurface = async () => {
    if (workspaceMode !== "canvas") {
      if (!(await requestCanvasEntry())) return false;
      if (assistantLayout.mobile) setAssistantOpen(false);
      else setAssistantOpen(true);
      changeWorkspaceMode("canvas");
      await waitForCanvasFrame();
    } else if (assistantLayout.mobile && assistantOpen) {
      setAssistantOpen(false);
      await waitForCanvasFrame();
    }
    return true;
  };

  const focusCanvasItem = async (id: string) => {
    if (!(await showCanvasSurface())) return false;
    const current = historyRef.current.present;
    const node = current.nodes.find((candidate) => candidate.id === id);
    if (!node) return false;
    selectAndFocus(node);
    return true;
  };

  const focusLiveCanvasNode = async (
    id: string,
    isCurrent: () => boolean = () => true,
  ): Promise<CanvasNodeState> => {
    const client = creationClient(doc.id);
    await client.refresh();
    if (!isCurrent()) return "visible";
    let snapshot = client.snapshot;
    let item = snapshot.canvasItems.find((candidate) => candidate.id === id);
    if (!item) return "missing";
    if (!visibleItems(snapshot).has(item.id)) return "hidden";
    if (!(await showCanvasSurface()))
      throw new Error(t("assistant.reply.canvasLink.unavailable"));
    if (!isCurrent()) return "visible";
    await client.refresh();
    if (!isCurrent()) return "visible";
    snapshot = client.snapshot;
    item = snapshot.canvasItems.find((candidate) => candidate.id === id);
    if (!item) return "missing";
    if (!visibleItems(snapshot).has(item.id)) return "hidden";
    const projection = workspaceProjection(doc.id);
    let next = await projection.read(snapshot);
    if (!isCurrent()) return "visible";
    let current = historyRef.current.present;
    const clean =
      current.id === doc.id &&
      client.snapshot === snapshot &&
      sameCanvasDocument(current, projection.baseline);
    if (!clean) {
      const pending = current;
      invalidateScheduledAutosave();
      if (!(await persist(pending)))
        throw new Error(t("assistant.reply.canvasLink.unavailable"));
      if (!isCurrent() || historyRef.current.present !== pending) return "visible";
      await client.refresh();
      if (!isCurrent()) return "visible";
      snapshot = client.snapshot;
      item = snapshot.canvasItems.find((candidate) => candidate.id === id);
      if (!item) return "missing";
      if (!visibleItems(snapshot).has(item.id)) return "hidden";
      next = await projection.read(snapshot);
      if (!isCurrent()) return "visible";
      current = historyRef.current.present;
      if (
        !liveFocusInstallAllowed(
          doc.id,
          pending,
          current,
          client.snapshot,
          snapshot,
        )
      )
        return "visible";
    }
    projection.baseline = next;
    projection.basis = snapshot;
    setHistory((history) => ({ ...history, present: next }));
    requestAnimationFrame(() => {
      if (!isCurrent()) return;
      const node = historyRef.current.present.nodes.find(
        (candidate) => candidate.id === id,
      );
      if (node) rt.selectAndFocus(node);
    });
    return "visible";
  };

  const revealCanvasItem = (id: string) => {
    if (readOnly) {
      notify(t("canvas.workspace.preview.mode"));
      return;
    }
    void (async () => {
      invalidateScheduledAutosave();
      if (!(await persist(historyRef.current.present))) return;
      const client = creationClient(doc.id);
      await client.refresh();
      if (!client.snapshot.canvasItems.some((candidate) => candidate.id === id)) {
        notify(t("assistant.reply.canvasLink.missing"));
        return;
      }
      if (!(await showCanvasSurface())) return;
      await client.refresh();
      const item = client.snapshot.canvasItems.find(
        (candidate) => candidate.id === id,
      );
      if (!item) {
        notify(t("assistant.reply.canvasLink.missing"));
        return;
      }
      if (!visibleItems(client.snapshot).has(item.id)) {
        await showExistingItem(client, item);
        invalidateScheduledAutosave();
        await client.refresh();
      }
      const projection = workspaceProjection(doc.id),
        snapshot = client.snapshot,
        next = await projection.read(snapshot);
      const current = historyRef.current.present;
      if (
        current.id !== doc.id ||
        client.snapshot.eventCursor !== snapshot.eventCursor ||
        !sameCanvasDocument(current, projection.baseline)
      )
        return;
      projection.baseline = next;
      projection.basis = snapshot;
      setHistory((history) => ({ ...history, present: next }));
      requestAnimationFrame(() => {
        const node = historyRef.current.present.nodes.find(
          (candidate) => candidate.id === id,
        );
        if (node) rt.selectAndFocus(node);
      });
    })().catch((error) => notify(errorMessage(error)));
  };

  const openCanvasLinkProject = (projectId: string, nodeId?: string) => {
    const path = workspaceProjectPath(projectId);
    const target = nodeId
      ? `${path}?focus=${encodeURIComponent(nodeId)}`
      : path;
    if (!window.opendirectorDesktop) {
      window.open(target, "_blank", "noopener,noreferrer");
      return;
    }
    if (switchPending.current) return;
    importAbort.current?.abort();
    importAbort.current = null;
    void leaveWorkspace(async () => {
      window.location.assign(target);
      return true;
    }).catch(error => notify(errorMessage(error)));
  };

  const leaveWorkspace = async (apply: () => Promise<boolean>) => {
    if (switchPending.current || pendingRebase || importAbort.current) {
      throw new Error(t("canvas.workspace.error.switchSaveFailed"));
    }
    switchPending.current = true;
    setSwitching(true);
    const source = creationClient(doc.id);
    source.pauseDisplayReads();
    let leaving = false;
    try {
      if (!readOnly) {
        for (;;) {
          invalidateScheduledAutosave();
          if (!(await persistCurrentDocument(() => historyRef.current.present, persist))) {
            throw new Error(t("canvas.workspace.error.switchSaveFailed"));
          }
          const snapshot = historyRef.current.present;
          await settleChatDraft(doc.id);
          if (historyRef.current.present === snapshot) break;
        }
      }
      leaving = await apply();
    } finally {
      if (!leaving) {
        source.resumeDisplayReads();
        switchPending.current = false;
        setSwitching(false);
      }
    }
  };

  const routedFocus = useRef<string | null>(null);
  useEffect(() => {
    if (!ready || routedFocus.current === doc.id) return;
    routedFocus.current = doc.id;
    const target = new URLSearchParams(window.location.search).get("focus");
    if (!target) return;
    const url = new URL(window.location.href);
    url.searchParams.delete("focus");
    window.history.replaceState(window.history.state, "", url);
    const current = historyRef.current.present;
    const state = canvasNodeState(current.nodes, current.hiddenNodes, target);
    if (state === "visible") {
      void focusCanvasItem(target).catch((error) =>
        notify(errorMessage(error)),
      );
    } else if (state === "hidden") {
      if (readOnly) notify(t("canvas.workspace.preview.mode"));
      else notify(t("assistant.reply.canvasLink.hiddenHint"), {
        action: {
          label: t("assistant.reply.canvasLink.reveal"),
          onClick: () => revealCanvasItem(target),
        },
      });
    } else {
      notify(t("assistant.reply.canvasLink.missing"));
    }
  }, [doc.id, ready]);

  const [exampleEntries, setExampleEntries] = useState<ExampleEntry[] | null>(null);
  const [welcomeExampleId, setWelcomeExampleId] = useState<string | null>(null);
  const [firstRunArriving, setFirstRunArriving] = useState(false);
  const pendingFirstNodes = useRef<{ projectId: string; selection: string; nodes: CanvasNode[] } | null>(null);
  useEffect(() => {
    if (!composerPromptFocusRequest) return;
    if (
      composerPromptFocusRequest.projectId !== doc.id ||
      !selected.includes(composerPromptFocusRequest.nodeId)
    )
      setComposerPromptFocusRequest(null);
  }, [composerPromptFocusRequest, doc.id, selected, setComposerPromptFocusRequest]);
  useEffect(() => {
    if (!composerPromptFocusRequest) return;
    const cancel = () => setComposerPromptFocusRequest(null);
    document.addEventListener("pointerdown", cancel, true);
    document.addEventListener("keydown", cancel, true);
    return () => {
      document.removeEventListener("pointerdown", cancel, true);
      document.removeEventListener("keydown", cancel, true);
    };
  }, [composerPromptFocusRequest, setComposerPromptFocusRequest]);
  const finishFirstRun = (mode: WorkspaceMode = "canvas") => {
    pendingFirstNodes.current = null;
    dismissModelSetup(mode);
    changeWorkspaceMode(mode);
    // On narrow screens, open the canvas pane. The chat layout always shows the conversation.
    if (assistantLayout.mobile) setAssistantOpen(false);
    const url = new URL(window.location.href);
    if (url.searchParams.get("setup") === "welcome") {
      url.searchParams.delete("setup");
      window.history.replaceState(window.history.state, "", url);
    }
    setFirstRunArriving(window.matchMedia("(prefers-reduced-motion: no-preference)").matches);
    setWelcomeOpen(false);
  };
  const [exampleLoading, setExampleLoading] = useState(false);
  const [linkImportPoint, setLinkImportPoint] = useState<{ x: number; y: number } | null>(null);
  const exampleCatalog = useRef<Promise<ExampleEntry[]> | null>(null);
  const optimizedPrompts = useRef(new Map<string, string>());
  const loadExamples = () =>
    (exampleCatalog.current ??= loadExampleCatalog().then((result) =>
      availableExamples(result.catalog),
    ));
  const openExamplePicker = async () => {
    if (exampleLoading) return;
    setExampleLoading(true);
    try {
      setExampleEntries(await loadExamples());
    } finally {
      setExampleLoading(false);
    }
  };
  const welcomeExampleImport = useExampleImport({
    importCanvas: async (archive) => {
      const { switched } = await importCanvasArchive(archive);
      if (!switched) throw new Error(t("canvas.workspace.error.importNotApplied"));
      finishFirstRun();
    },
  });
  const openWelcomeExample = async () => {
    const entries = await loadExamples();
    const entry = entries.find((item) => item.id === VIDEO_EXAMPLE_ID) ?? entries[0];
    if (!entry) throw new Error(t("canvas.example.dialog.empty"));
    setWelcomeExampleId(entry.id);
    await welcomeExampleImport.start(entry);
  };

  const outputState = timelineOutput.state;
  const outputSource = outputState ? doc.nodes.find((node) => node.id === outputState.itemId) : undefined;
  const existingOutput = outputState ? projected.nodes.find((node: { id: string }) => node.id === outputState.output.id) : undefined;
  const outputSize = {
    width: existingOutput?.width ?? 352,
    height: existingOutput?.height ?? 198,
  };
  const pendingOutput = outputSource && outputState && outputState.phase !== "done"
    ? {
        id: outputState.output.id,
        type: "video" as const,
        position: outputState.output.position,
        width: outputSize.width, height: outputSize.height,
        // The injection is rebuilt on every render, so React Flow compares a new
        // node object each time and resets `handleBounds` whenever `measured` is
        // absent. The pending reference edge then has no path and disappears until
        // the node is measured again, which a settled canvas never triggers.
        measured: outputSize,
        style: { width: outputSize.width, height: outputSize.height },
        selectable: false, draggable: false, connectable: false, deletable: false, focusable: false,
        data: {
          kind: "video" as const, title: outputState.output.title,
          timelineOutput: {
            title: outputState.output.title, phase: outputState.phase,
            progress: outputState.progress, error: outputState.error,
            onCancel: timelineOutput.cancel,
            onRetry: () => {
              const source = doc.nodes.find((node) => node.id === outputState.itemId);
              if (source) void timelineOutput.run(source, () => persist(doc, false));
            },
          },
        },
      }
    : null;

  useEffect(() => {
    if (!outputSource || !outputState || outputState.phase === "done") return;
    const output = createNode("video", outputState.output.position, { title: outputState.output.title });
    output.id = outputState.output.id;
    rt.revealCreatedNodes.current([output], doc.nodes.some((node) => node.id === output.id) ? doc.nodes : [...doc.nodes, output]);
  }, [outputState?.output.id]);

  const [workflowGroups, setWorkflowGroups] = useState<ReadonlySet<string>>(() => new Set());
  const [pipelineDrawerOpen, setPipelineDrawerOpen] = useState(false);
  const runWorkflow = (groupId: string, cachePolicy: "reuse" | "force_all" = "reuse") => {
    if (workflowGroups.has(groupId)) return;
    setPipelineDrawerOpen(true);
    setWorkflowGroups((current) => new Set(current).add(groupId));
    void (runGroupWorkflow(groupId, cachePolicy) as Promise<void>).finally(() =>
      setWorkflowGroups((current) => {
        const next = new Set(current);
        next.delete(groupId);
        return next;
      }),
    );
  };
  const groupPipelineStatus = selectedGroupPipeline?.status;
  const groupPipelineActive = groupPipelineStatus === "queued" || groupPipelineStatus === "running" || groupPipelineStatus === "pausing";
  const groupPipelinePaused = groupPipelineStatus === "paused";
  const groupPipelineCanRetry = groupPipelineStatus === "failed" || groupPipelineStatus === "cancelled";
  const runPrimaryAction = single?.type === "group"
    ? groupPipelinePaused && selectedGroupPipeline
      ? () => void controlPipeline(selectedGroupPipeline.executionId, "resume")
      : () => runWorkflow(single.id, "reuse")
    : undefined;

  const desktop = !!window.opendirectorDesktop;
  const [desktopSidebarOpen, setDesktopSidebarOpen] = useState(() => {
    try { return desktop && localStorage.getItem("opendirector.desktop.sidebar.v1") === "open"; }
    catch { return false; }
  });
  useEffect(() => {
    if (!desktop) return;
    try { localStorage.setItem("opendirector.desktop.sidebar.v1", desktopSidebarOpen ? "open" : "closed"); }
    catch { notify(t("desktop.sidebar.saveFailed")); }
  }, [desktop, desktopSidebarOpen]);
  const createDesktopProject = () => {
    const id = crypto.randomUUID();
    void switchDocument(async () => {
      const { projects } = await listWorkspaceProjects();
      const names = new Set(projects.map(project => project.name));
      const base = t("canvas.project.defaultName");
      let name = base;
      for (let suffix = 2; names.has(name); suffix++) name = `${base} ${suffix}`;
      const project = await createWorkspaceProject(name, id);
      const document = await openWorkspaceProject(project);
      await saveWorkspaceDocument(document);
      return document;
    }).then(success => { if (success) setEditProjectNameId(id); });
  };

  const runLayoutGroup = doc.nodes.find(
    (node) => node.id === menu?.nodeId && node.type === "group" && !node.parentId,
  );
  const hasManagedRuns = doc.nodes.some((node) => Boolean(node.autoLayout));
  const applyRunLayout = async (action:
    | { kind: "organize" }
    | { kind: "toggle" | "lock"; group: CanvasNode },
  ) => {
    if (runLayoutPending.current || switchPending.current) return;
    const projectId = doc.id;
    const stillOpen = () =>
      !switchPending.current && historyRef.current.present.id === projectId;
    runLayoutPending.current = true;
    try {
      await new Promise<void>((resolve) => requestAnimationFrame(() => resolve()));
      if (!stillOpen()) return;
      invalidateScheduledAutosave();
      if (!(await persistCurrentDocument(
        () => historyRef.current.present,
        (document) => stillOpen() ? persist(document, false) : Promise.resolve(false),
      )) || !stillOpen()) return;
      const client = creationClient(projectId);
      if (action.kind === "organize") {
        await client.command("canvas.layoutPipelines", {});
        return;
      }
      const { group } = action;
      const item = client.snapshot.canvasItems.find((item) => item.id === group.id);
      if (
        item?.kind !== "group" || item.parentId || item.locked || !item.visible ||
        (Boolean(item.autoLayout)) !== (Boolean(group.autoLayout))
      ) {
        notify(t("canvas.workspace.menu.runGroupChanged"));
        return;
      }
      await client.command("canvas.update", {
        itemId: item.id,
        ...(action.kind === "lock" ? { locked: true } : {
          autoLayout: Boolean(group.autoLayout) ? "free" : "pipeline",
        }),
      }, [objectVersion("canvas_item", item)]);
    } catch (error) {
      if (stillOpen()) notify(errorMessage(error));
    } finally {
      runLayoutPending.current = false;
    }
  };
  const [desktopSearchRequest, setDesktopSearchRequest] = useState(0);
  useAppShortcuts({
    enabled: ready && !switching && !help && !settingsOpen && !projectRenaming,
    handlers: {
      "new-project": createDesktopProject,
      "switch-project": () => {
        setDesktopSidebarOpen(true);
        setDesktopSearchRequest((n) => n + 1);
      },
      settings: () => openModelSettings(),
      assistant: () => {
        if (assistantOpen) setAssistantOpen(false);
        else showAssistant();
      },
    },
  });

  const [showSwitching, setShowSwitching] = useState(false);
  useEffect(() => {
    if (!switching) {
      setShowSwitching(false);
      return;
    }
    const timer = window.setTimeout(() => setShowSwitching(true), 200);
    return () => window.clearTimeout(timer);
  }, [switching]);
  const switchingStatus = switching && showSwitching
    ? t("canvas.workspace.loading.switching")
    : "";

  const modeSwitch = <WorkspaceModeSwitch mode={workspaceMode} onChange={async mode => {
    if (mode === "agent" && !(await rt.prepareActiveEditorForAssistant())) return;
    if (mode !== "canvas" || await requestCanvasEntry()) changeWorkspaceMode(mode);
  }} />;

  const projectSnapshot = creationClient(doc.id).snapshot;
  const canvasItems = projectSnapshot?.canvasItems;
  const selectedGroup = single?.type === "group" ? canvasItems?.find((item) => item.id === single.id) : undefined;
  const planNode = selectedGroup?.kind === "group" && selectedGroup.runPlanItemId
    ? doc.nodes.find((node) => node.type === "text" && node.id === selectedGroup.runPlanItemId)
    : undefined;
  const viewingPublishedPlan = Boolean(textWindowNode && canvasItems?.some(
    (item) => item.kind === "group" && item.runPlanItemId === textWindowNode.id,
  ));

  const workspace = (
    <div
      inert={!ready || switching || editHandoffPending}
      aria-busy={!ready || switching}
      className={`cw-workspace${panning ? " cw-workspace-panning" : ""}${spacePressed ? " cw-workspace-space-panning" : ""}`}
      ref={root}
      data-testid="canvas-workspace"
      data-edit-mode={readOnly ? "preview" : "edit"}
      data-desktop-sidebar={desktop && desktopSidebarOpen ? "open" : "closed"}
      data-edge-motion={pageVisible && canvasVisible}
      data-assistant-open={assistantVisible}
      data-chat-dock={workspaceMode === "canvas" && !assistantLayout.mobile ? assistantLayout.side : undefined}
      data-workspace-mode={workspaceMode}
      data-narrow={assistantLayout.mobile}
      data-canvas-visible={canvasVisible}
      data-assistant-resizing={assistantLayout.dragging}
      data-canvas-interacting={interacting}
      style={
        {
          "--assistant-width": `${assistantLayout.width}px`,
          "--assistant-column-width": `${assistantLayout.columnWidth}px`,
          "--cw-selection-padding": `${SELECTION_PADDING / zoom}px`,
        } as CSSProperties
      }
      tabIndex={-1}
      onPointerMove={references.hover}
      onPointerLeave={() => {
        references.hide();
        setHoveredNode(null);
      }}
      onContextMenuCapture={(event) => {
        // React Flow may open our menu from mouseup. Cancel the actual native
        // contextmenu as well, including repeated right clicks on that menu.
        if (
          event.target instanceof Element &&
          !event.target.closest(".cw-node-title-input") &&
          event.target.closest(".react-flow,.cw-context-menu")
        )
          event.preventDefault();
      }}
      onPointerDownCapture={(event) => {
        marqueeClick.current = false;
        selectionAtPointerDown.current = selectedRef.current;
        bypassSnapping.current = event.metaKey || event.ctrlKey;
        const target = event.target as HTMLElement;
        const surface = Boolean(target.closest(".react-flow"));
        if (surface) selectionPresentation.userNavigation();
        pointerGesture.current.begin(
          event.pointerId,
          event.clientX,
          event.clientY,
          surface,
          panning,
        );
        if (
          surface &&
          !target.closest(
            "button,input,textarea,select,video,audio,a,[contenteditable=true],.nodrag:not(.react-flow__handle)",
          )
        )
          setInteracting(true);
      }}
      onClickCapture={(event) => {
        if (pointerGesture.current.blocksClick(event.detail)) {
          event.preventDefault();
          // Let the pane consume the click ending a marquee. Otherwise its
          // selection flag swallows the next edge/button click instead.
          if (!marqueeClick.current) event.stopPropagation();
          marqueeClick.current = false;
        } else if (
          !readOnly && event.detail === 2 &&
          !pointerGesture.current.blocksDoubleClick() &&
          !panning &&
          (event.target as HTMLElement).classList.contains("react-flow__pane")
        ) {
          // In selection mode onPaneClick receives pointerup (detail=0).
          // Read native click count here; the pan/zoom layer can consume dblclick.
          setMenu({
            mode: "create",
            x: event.clientX,
            y: event.clientY,
            world: flow.screenToFlowPosition({
              x: event.clientX,
              y: event.clientY,
            }),
          });
        }
      }}
      onDoubleClickCapture={(event) => {
        const nodeClick = Boolean(
          (event.target as HTMLElement).closest(".react-flow__node"),
        );
        if (
          pointerGesture.current.blocksDoubleClick(nodeClick && !spacePressed)
        ) {
          event.preventDefault();
          event.stopPropagation();
        }
      }}
      onKeyDownCapture={(event) => {
        if (!readOnly || event.key === "Escape" ||
            (!event.metaKey && !event.ctrlKey && ["h", "v"].includes(event.key.toLowerCase())))
          onWorkspaceKey(event);
      }}
      onKeyUpCapture={(event) => {
        bypassSnapping.current = event.metaKey || event.ctrlKey;
      }}
      onDragOver={(event) => {
        if (readOnly) return;
        if ((event.target as HTMLElement).closest("[role=dialog]")) return;
        if (event.dataTransfer.types.includes("Files")) {
          event.preventDefault();
          event.dataTransfer.dropEffect = "copy";
        }
      }}
      onDrop={(event) => {
        if (
          readOnly || !canvasVisible ||
          !(event.target as HTMLElement).closest(".cw-canvas-region") ||
          event.defaultPrevented ||
          (event.target as HTMLElement).closest("[role=dialog]")
        )
          return;
        if (event.dataTransfer.files.length) {
          event.preventDefault();
          uploadTarget.current = null;
          void importFiles(
            [...event.dataTransfer.files],
            flow.screenToFlowPosition({ x: event.clientX, y: event.clientY }),
          );
        }
      }}
    >
      <WorkspaceTopbar
        docId={doc.id}
        docTitle={doc.title}
        docDefaultNameIndex={doc.defaultNameIndex}
        docNodes={doc.nodes}
        editProjectNameId={editProjectNameId}
        readOnly={readOnly}
        ready={ready}
        switching={switching}
        projectRenaming={projectRenaming}
        locale={locale}
        setLocale={setLocale}
        t={t}
        workspaceMode={workspaceMode}
        editing={editing}
        modeSwitch={modeSwitch}
        editingState={editingState}
        editSession={editSession}
        saveStatus={saveStatus}
        saveStatusText={saveStatusText}
        desktop={desktop}
        desktopSidebarOpen={desktopSidebarOpen}
        switchingStatus={switchingStatus}
        collabSource={collabSource}
        panel={panel}
        assetListAnchor={assetListAnchor}
        importInput={importInput}
        root={root}
        assistantMobile={assistantLayout.mobile}
        onEnableFloatingAssistant={assistantLayout.enableFloating}
        onSetAssistantOpen={setAssistantOpen}
        onChangeWorkspaceMode={changeWorkspaceMode}
        onRequestCanvasEntry={requestCanvasEntry}
        onSelectProject={(read) => switchDocument(read)}
        onCreateProject={createDesktopProject}
        onOpenExamples={() => void openExamplePicker()}
        onRenameCurrent={renameCurrentProject}
        onRenameProject={renameProject}
        onDeleteProject={deleteProject}
        onExportDocument={() => void exportDocument()}
        onInstallDocument={installDocument}
        onResetSaveStatus={() => setSaveStatus({ state: "saved" })}
        onNotify={notify}
        onTogglePanel={togglePanel}
        onPersistForSearch={() => persist(historyRef.current.present, false)}
        onImportDocument={(file) => void importDocument(file)}
        onOpenSettings={() => openModelSettings()}
      />
      {desktop && <DesktopSidebar open={desktopSidebarOpen} currentId={doc.id}
        searchRequest={desktopSearchRequest}
        switchingStatus={switchingStatus}
        disabled={!ready || switching || projectRenaming}
        onToggle={() => setDesktopSidebarOpen(value => !value)}
        onCreate={createDesktopProject}
        onDelete={deleteProject}
        onSelect={project => switchDocument(() => openWorkspaceProject(project))}
        onSettings={() => openModelSettings()} />}
      <div className="cw-canvas-region" ref={canvasRegion} data-testid="canvas-region"
        inert={!canvasVisible} aria-hidden={!canvasVisible} data-visible={canvasVisible}>
      <CanvasPlaybackProvider
        blocked={
          // Dragging a node is intentionally absent here: the video node keeps
          // playing while the node is dragged. Only gestures that move the
          // viewport or open another surface interrupt playback.
          !canvasVisible || panning ||
          references.connecting ||
          Boolean(
            editing ||
            preview ||
            activeAction ||
            menu ||
            libraryOpen ||
            subjectImport,
          )
        }
      >
        <CanvasActionsContext.Provider value={actions}>
          <AssetMediaActive.Provider value={!switching}>
          <CanvasFlowSurface
            ref={flowSurface}
            documentNodes={doc.nodes}
            gesture={pointerGesture}
            bypassSnapping={bypassSnapping}
            proOptions={{ hideAttribution: true }}
            nodes={pendingOutput ? existingOutput ? projected.nodes.map((node: { id: string }) => node.id === pendingOutput.id ? pendingOutput : node) : [...projected.nodes, pendingOutput] : projected.nodes}
            edges={pendingOutput && outputSource && outputState && !projected.edges.some((edge: { source: string; target: string }) => edge.source === outputState.itemId && edge.target === pendingOutput.id)
              ? [...projected.edges, {
                  id: `timeline-pending:${pendingOutput.id}`, source: outputState.itemId, target: pendingOutput.id,
                  type: "reference", hidden: !showEdges, selectable: false, deletable: false,
                  data: { state: "provenance", description: t("errors.refEvidence.editSource"),
                    sourceBounds: { ...outputSource.position, width: outputSource.width, height: outputSource.height },
                    targetBounds: { ...pendingOutput.position, width: pendingOutput.width, height: pendingOutput.height },
                  },
                }]
              : projected.edges}
            nodeTypes={nodeTypes}
            defaultViewport={doc.viewport}
            edgeTypes={edgeTypes}
            onNodesChange={(changes) => onNodesChange(changes.filter((change) => !(pendingOutput && "id" in change && change.id === pendingOutput.id)))}
            onEdgesChange={(changes) => {
              for (const c of changes)
                if (c.type === "select")
                  setSelectedEdges((ids) =>
                    c.selected
                      ? [...new Set([...ids, c.id])]
                      : ids.filter((id) => id !== c.id),
                  );
            }}
            onConnect={connect}
            connectionLineComponent={CanvasConnectionLine}
            onConnectStart={(event) => {
              setMenu(null);
              const point = "touches" in event ? event.touches[0] : event;
              connectionStarted.current = point
                ? { x: point.clientX, y: point.clientY }
                : null;
            }}
            onConnectEnd={onConnectEnd}
            connectOnClick={false}
            elementsSelectable={!spacePressed && !references.connecting}
            nodesDraggable={!readOnly && !spacePressed}
            nodesConnectable={!readOnly && !spacePressed}
            isValidConnection={(c) =>
              !lockedIds.has(c.source) &&
              !lockedIds.has(c.target) &&
              canAddReference(doc, c.source, c.target)
            }
            onEdgeClick={(_, edge) => {
              if (edge.id.startsWith("tool-")) return;
              setSelected([]);
              setMenu(null);
            }}
            onNodeClick={(event, node) => {
              if (
                pointerGesture.current.blocksClick(event.detail) ||
                (event.target as HTMLElement).closest(
                  "button,input,textarea,select,video,audio,a,[contenteditable=true],.nodrag",
                )
              )
                return;
              setMenu(null);
              setSelectedEdges([]);
              setDismissedComposer(null);
              setAssistantSelectionSuppressed(null);
              if (assistantOpen) setAssistantSelectionRequest((n) => n + 1);
              // Keep focus on the canvas when selecting a node. Autofocusing
              // the prompt intercepts keyboard shortcuts for selected nodes.
              root.current?.focus({ preventScroll: true });
              // Read modifiers from the gesture itself, including focus changes between clicks.
              if (event.shiftKey || event.metaKey || event.ctrlKey) {
                const ids = new Set(selectionAtPointerDown.current);
                if (ids.has(node.id)) ids.delete(node.id);
                else ids.add(node.id);
                setSelected([...ids]);
                return;
              }
              setSelected([node.id]);
              focusSelection(node.id);
            }}
            onNodeDoubleClick={(event, node) => {
              if (
                spacePressed ||
                (event.target as HTMLElement).closest(
                  "button,input,textarea,select,video,audio,a,[contenteditable=true],.nodrag",
                )
              )
                return;
              setSelected([node.id]);
              if (node.type === "text" && node.data.backendAssetId && node.data.assetState !== "ready") return;
              if (readOnly) {
                const item = doc.nodes.find((entry) => entry.id === node.id);
                if (item) void openEditor(item);
                return;
              }
              if (node.type === "text" && !lockedIds.has(node.id)) {
                setTextEditingId(node.id);
                return;
              }
              if (node.type === "motion" && !lockedIds.has(node.id)) {
                void openEditor(node);
                return;
              }
              focusSelection(node.id);
            }}
            onNodeContextMenu={(event, node) =>
              actions.contextMenu(node.id, event)
            }
            onNodeMouseEnter={(_, node) => setHoveredNode(node.id)}
            onNodeMouseLeave={() => setHoveredNode(null)}
            onNodeDragStart={beginDrag}
            onNodeDragStop={endDrag}
            onSelectionDragStart={beginDrag}
            onSelectionDragStop={endDrag}
            onSelectionEnd={() => {
              marqueeClick.current = true;
              setAssistantSelectionSuppressed(null);
              if (assistantOpen) setAssistantSelectionRequest((n) => n + 1);
            }}
            onPaneClick={(event) => {
              if (pointerGesture.current.blocksClick(1)) return;
              root.current?.focus({ preventScroll: true });
              setMenu(null);
              setSelected([]);
              setAssistantSelectionSuppressed(null);
              setDismissedComposer(null);
              setSelectedEdges([]);
              setZoomMenu(false);
            }}
            onPaneContextMenu={(event) => {
              event.preventDefault();
              if (readOnly) return;
              // The pan layer also reports right-button releases over nodes.
              // Let the shared node handler own that menu in either tool mode.
              if ((event.target as Element).closest(".react-flow__node"))
                return;
              if (
                panning ||
                pointerGesture.current.moved ||
                pointerGesture.current.cancelled
              ) {
                setMenu(null);
                return;
              }
              root.current?.focus({ preventScroll: true });
              setMenu({
                x: event.clientX,
                y: event.clientY,
                world: flow.screenToFlowPosition({
                  x: event.clientX,
                  y: event.clientY,
                }),
              });
            }}
            onMoveStart={(event) => {
              if (event) {
                selectionPresentation.userNavigation();
                viewportMoving.current = true;
              }
            }}
            onMove={(event, view) => {
              setZoom(view.zoom);
              if (event) setMenu(null);
            }}
            onMoveEnd={(_, viewport) => {
              viewportMoving.current = false;
              command({ type: "viewport", viewport });
            }}
            minZoom={MIN_ZOOM}
            maxZoom={MAX_ZOOM}
            nodeDragThreshold={0}
            nodeClickDistance={4}
            selectionMode={SelectionMode.Partial}
            selectionOnDrag={!panning}
            panOnDrag={
              references.connecting ? false : panning ? [0, 1, 2] : [1, 2]
            }
            panOnScroll
            zoomOnScroll={false}
            zoomOnPinch
            zoomActivationKeyCode={["Meta", "Control"]}
            panActivationKeyCode="Space"
            multiSelectionKeyCode={["Meta", "Control", "Shift"]}
            selectionKeyCode="Shift"
            deleteKeyCode={null}
            zoomOnDoubleClick={false}
            colorMode="dark"
            aria-label={t("canvas.workspace.aria.canvas")}
          >
            <Background
              variant={BackgroundVariant.Dots}
              gap={canvasDotGrid(zoom).gap}
              size={canvasDotGrid(zoom).size}
              color={theme.theme === "dark" ? "#55565d" : "#c7cbd2"}
              bgColor={theme.theme === "dark" ? "#0d0d0d" : "#f7f8fa"}
            />
            <CanvasInteractionOverlay
              guides={[]}
              pending={
                pendingBatchPreviews.length ? undefined : pendingConnection
              }
            />
            <ViewportPortal>
              <CreationRipples
                documentId={doc.id}
                nodes={doc.nodes}
                zoom={zoom}
                active={ready && !switching}
              />
              {selectionGeometry && !interacting && (
                <div
                  className="cw-multi-selection-frame"
                  aria-hidden="true"
                  style={{
                    left: selectionGeometry.frame.x,
                    top: selectionGeometry.frame.y,
                    width: selectionGeometry.frame.width,
                    height: selectionGeometry.frame.height,
                    borderWidth: 1 / zoom,
                    borderRadius: 10 / zoom,
                  }}
                />
              )}
              {referencePreviews.length > 0 && (
                <svg className="cw-interaction-overlay">
                  {referencePreviews.map((preview) => (
                    <g
                      key={preview.sourceId}
                      data-reference-preview-source={preview.sourceId}
                    >
                      <CanvasConnectionPreview
                        path={preview.path}
                        invalid={Boolean(
                          references.targetId &&
                          actions.referenceTargetState(references.targetId) ===
                            "invalid",
                        )}
                      />
                    </g>
                  ))}
                </svg>
              )}
              {selectionGeometry && !interacting && !spacePressed && !menu && (
                <button
                  type="button"
                  className="cw-reference-port cw-selection-reference-port nodrag nopan"
                  aria-label={t("canvas.workspace.aria.batchConnect")}
                  title={
                    selectionReferenceReason ||
                    t("canvas.workspace.aria.batchConnectHint")
                  }
                  disabled={
                    Boolean(selectionReferenceReason) || references.disabled
                  }
                  style={{
                    left:
                      references.selectionPort?.x ?? selectionGeometry.port.x,
                    top:
                      references.selectionPort?.y ?? selectionGeometry.port.y,
                    transform: `translate(-50%, -50%) scale(${1 / zoom})`,
                    opacity: references.connecting ? 0 : undefined,
                  }}
                  onPointerDown={(event) =>
                    references.startSelection(
                      event,
                      selectionNodes.map((node) => node.id),
                      references.selectionPort ?? selectionGeometry.port,
                    )
                  }
                  onClick={(event) => {
                    event.preventDefault();
                    event.stopPropagation();
                  }}
                >
                  <CanvasIcon name="plus" size={SELECTION_PORT_SIZE * 0.6} />
                </button>
              )}
              {selected.length < 2 &&
                !menu &&
                references.ports.map((port) => (
                  <button
                    key={`${port.nodeId}:${port.side}`}
                    type="button"
                    className="cw-reference-port cw-node-reference-port nodrag nopan"
                    aria-label={
                      port.active
                        ? t("canvas.workspace.aria.addDownstream")
                        : t("canvas.workspace.aria.addDownstreamSide", {
                            side: t(referenceSideKeys[port.side]),
                          })
                    }
                    data-reference-source={port.nodeId}
                    data-node-kind={single?.id === port.nodeId ? single.type : undefined}
                    data-side={port.side}
                    data-direction={referencePortDirection(
                      doc.nodes.find((node) => node.id === port.nodeId),
                    )}
                    data-active={port.active}
                    style={{
                      left: port.point.x,
                      top: port.point.y,
                      width: REFERENCE_PORT_SIZE,
                      height: REFERENCE_PORT_SIZE,
                      transform: `translate(-50%, -50%) scale(${portMetrics.scale})`,
                      opacity: references.connecting ? 0 : 1,
                    }}
                    onPointerDown={(event) => references.start(event, port)}
                    onClick={(event) => {
                      event.preventDefault();
                      event.stopPropagation();
                    }}
                  >
                    <CanvasIcon
                      name={referencePortIcon(
                        port.side,
                        referencePortDirection(
                          doc.nodes.find((node) => node.id === port.nodeId),
                        ),
                      )}
                      size={REFERENCE_PORT_ICON_SIZE}
                    />
                  </button>
                ))}
            </ViewportPortal>
          </CanvasFlowSurface>
          </AssetMediaActive.Provider>
        </CanvasActionsContext.Provider>
      </CanvasPlaybackProvider>

      {minimap && (
        <MiniMap
          pannable
          zoomable
          nodeColor={(n) => (n.type === "text" ? "#8b887f" : "#59656c")}
          maskColor={theme.theme === "dark" ? "#080809bb" : "#f7f8fabb"}
          position="bottom-left"
          style={{ bottom: 66, left: 12 }}
        />
      )}

      {versionHistory?.projectId === doc.id && (
        <Suspense fallback={null}>
          <NodeVersionHistory
            key={`${doc.id}:${versionHistory.itemId}`}
          projectId={doc.id}
          itemId={versionHistory.itemId}
          kind={doc.nodes.find((node) => node.id === versionHistory.itemId)?.data.kind}
          title={doc.nodes.find((node) => node.id === versionHistory.itemId)?.data.title}
          readOnly={readOnly}
          anchor={versionHistory.anchor}
          preparation={versionHistory.preparation}
          onRetrySave={versionHistory.retry}
          onClose={() => setVersionHistory(null)}
          exportPosition={() => {
            const nodes = historyRef.current.present.nodes;
            const source = nodes.find((node) => node.id === versionHistory.itemId);
            if (!source) return center();
            const position = absolutePosition(source, nodes);
            let x = position.x + source.width + 40;
            const siblings = nodes.filter((node) => !node.parentId &&
              node.position.y < position.y + source.height + 24 &&
              node.position.y + node.height + 24 > position.y)
              .sort((a, b) => a.position.x - b.position.x);
            for (const sibling of siblings) {
              if (sibling.position.x < x + source.width + 24 &&
                  sibling.position.x + sibling.width + 24 > x)
                x = sibling.position.x + sibling.width + 40;
            }
            return { x, y: position.y };
          }}
          onExported={(id) => {
            setVersionHistory(null);
            setSelected([id]);
            requestAnimationFrame(() => void flow.fitView({
              nodes: [{ id }], padding: 0.7, maxZoom: 1, duration: 200,
            }));
            notify(t("canvasNodes.version.exported"));
          }}
          onApplied={(referencesChanged) => {
            setVersionHistory(null);
            notify(
              referencesChanged
                ? t("canvas.workspace.toast.versionAppliedReferences")
                : t("canvas.workspace.toast.versionApplied"),
            );
          }}
        />
        </Suspense>
      )}
      <div className="cw-canvas-tools">
        <CanvasToolRail
          readOnly={readOnly}
          libraryOpen={libraryOpen}
          onCreate={(kind) => addNode(kind)}
          onAssets={() => setLibraryOpen(true)}
          onUpload={() => openFilePicker()}
        />
        {!doc.nodes.length && ready && (
          <div className="cw-empty">
            <h1>{t("canvas.workspace.empty.title")}</h1>
            <p>{t("canvas.workspace.empty.hint")}</p>
            <button
              type="button"
              disabled={readOnly || exampleLoading}
              onClick={() => void openExamplePicker()}
            >
              {t("canvas.workspace.empty.browseExamples")}
              <CanvasIcon name="chevronRight" size={14} />
            </button>
          </div>
        )}
      </div>
      {!ready && <div className="cw-loading canvas-loading-message"><span className="canvas-loading-spinner" aria-hidden="true" />{t("canvas.workspace.loading.opening")}</div>}

      <div className="cw-bottom-left">
        <div className="cw-settings-control">
          <IconButton
            name="settings"
            label={t("canvas.workspace.toolbar.settings")}
            shortcut={appShortcutsAvailable() ? shortcutKeys("settings") : undefined}
            ariaKeyshortcuts={
              appShortcutsAvailable() ? shortcutAriaKeys("settings") : undefined
            }
            active={settingsOpen}
            onClick={() => {
              setZoomMenu(false);
              openModelSettings();
            }}
          />
        </div>
        <div className="cw-bottom-controls">
          <IconButton
            name={hand ? "hand" : "pointer"}
            label={hand ? t("canvas.workspace.toolbar.selectTool") : t("canvas.workspace.toolbar.handTool")}
            shortcut={shortcutKeys(hand ? "select-tool" : "hand-tool")}
            tooltipDelay={0}
            highlighted
            onClick={() => changeTool(!hand)}
          />
          <IconButton
            name="minimap"
            label={minimap ? t("canvas.workspace.toolbar.hideMinimap") : t("canvas.workspace.toolbar.showMinimap")}
            tooltipDelay={0}
            active={minimap}
            onClick={() => setMinimap(!minimap)}
          />
          <IconButton
            name="connections"
            label={showEdges ? t("canvas.workspace.toolbar.hideEdges") : t("canvas.workspace.toolbar.showEdges")}
            tooltipDelay={0}
            active={showEdges}
            onClick={() => setShowEdges(!showEdges)}
          />
          <span className="cw-vline" />
          <TooltipButton
            className="cw-zoom-button"
            label={t("canvas.workspace.toolbar.zoomOptions")}
            aria-expanded={zoomMenu}
            tooltipDelay={0}
            onClick={() => setZoomMenu(!zoomMenu)}
          >
            {Math.round(zoom * 100)}%<CanvasIcon name="chevron" size={11} />
          </TooltipButton>
        </div>
        <div className="cw-undo-controls">
          <IconButton
            name="undo"
            label={historyLabel("undo", businessHistory.undoSource)}
            shortcut={shortcutKeys("undo")}
            ariaKeyshortcuts={shortcutAriaKeys("undo")}
            tooltipDelay={0}
            disabled={readOnly || !businessHistory.undo || historyReplaying}
            onClick={() => replayHistory()}
          />
          <IconButton
            name="redo"
            label={historyLabel("redo", businessHistory.redoSource)}
            shortcut={shortcutKeys("redo")}
            ariaKeyshortcuts={shortcutAriaKeys("redo")}
            tooltipDelay={0}
            disabled={readOnly || !businessHistory.redo || historyReplaying}
            onClick={() => replayHistory(true)}
          />
        </div>
      </div>
      {zoomMenu && (
        <div className="cw-zoom-menu cw-menu-popover">
          <div className="cw-zoom-row">
            <IconButton
              name="minus"
              label={t("canvas.workspace.toolbar.zoomOut")}
              onClick={() => {
                selectionPresentation.userNavigation();
                void flow.zoomOut();
              }}
            />
            <input
              aria-label={t("canvas.workspace.toolbar.zoomPercent")}
              type="number"
              min="8"
              max="800"
              value={Math.round(zoom * 100)}
              onChange={(e) => {
                const v = Number(e.target.value);
                if (v >= 8 && v <= 800) {
                  selectionPresentation.userNavigation();
                  void flow.zoomTo(v / 100);
                }
              }}
            />
            <span>%</span>
            <IconButton
              name="plus"
              label={t("canvas.workspace.toolbar.zoomIn")}
              onClick={() => {
                selectionPresentation.userNavigation();
                void flow.zoomIn();
              }}
            />
          </div>
          <button
            onClick={() => {
              fit();
              setZoomMenu(false);
            }}
          >
            {t("canvas.workspace.toolbar.fitAll")} <kbd>{shortcutKeys("fit")}</kbd>
          </button>
          <button
            onClick={() => {
              fit(true);
              setZoomMenu(false);
            }}
          >
            {t("canvas.workspace.toolbar.fitSelection")} <kbd>{shortcutKeys("fit-selection")}</kbd>
          </button>
          {[0.5, 1, 2].map((z) => (
            <button
              key={z}
              onClick={() => {
                selectionPresentation.userNavigation();
                void flow.zoomTo(z);
                setZoomMenu(false);
              }}
            >
              {z * 100}%
            </button>
          ))}
        </div>
      )}
      <div className="cw-bottom-right">
        <IconButton
          name="help"
          label={t("canvas.workspace.toolbar.help")}
          shortcut={shortcutKeys("help")}
          ariaKeyshortcuts={shortcutAriaKeys("help")}
          onClick={() => setHelp(true)}
        />
        <TooltipButton
          className="cw-chat-button"
          label={t("canvas.workspace.toolbar.chat")}
          shortcut={appShortcutsAvailable() ? shortcutKeys("assistant") : undefined}
          aria-keyshortcuts={
            appShortcutsAvailable() ? shortcutAriaKeys("assistant") : undefined
          }
          aria-controls="canvas-assistant"
          aria-expanded={assistantOpen}
          onClick={() =>
            assistantOpen ? setAssistantOpen(false) : showAssistant()
          }
        >
          <CanvasIcon name="star" size={18} />{t("canvas.workspace.toolbar.chat")}
        </TooltipButton>
      </div>
      {selectedEdges.length > 0 && selected.length === 0 && (
        <div
          className="cw-selection-bar"
          role="toolbar"
          aria-label={t("canvas.workspace.selection.edgeToolbar")}
        >
          <span>
            {t("canvas.workspace.selection.edgesSelected", {
              count: selectedEdges.length,
            })}
          </span>
          <button
            disabled={readOnly}
            onClick={() => {
              command({ type: "remove-edges", ids: selectedEdges });
              setSelectedEdges([]);
            }}
          >
            {t("canvas.workspace.selection.disconnectReference")}
          </button>
          <button onClick={() => setSelectedEdges([])}>{t("canvas.workspace.selection.clear")}</button>
        </div>
      )}
      {selected.length > 1 && !interacting && !spacePressed && (
        <SelectionBarAnchor nodes={selectedNodes} allNodes={doc.nodes}>
          <span>
            {t("canvas.workspace.selection.nodesSelected", {
              count: selected.length,
            })}
          </span>
          <select
            disabled={readOnly}
            aria-label={t("canvas.workspace.selection.align")}
            value=""
            onChange={(event) => {
              const alignment = event.target.value as Alignment;
              if (alignment)
                change((document) => ({
                  ...document,
                  nodes: alignNodes(document.nodes, selected, alignment),
                }));
            }}
          >
            <option value="" disabled>
              {t("canvas.workspace.selection.alignPlaceholder")}
            </option>
            <option value="left">{t("canvas.workspace.selection.alignLeft")}</option>
            <option value="center">{t("canvas.workspace.selection.alignCenter")}</option>
            <option value="right">{t("canvas.workspace.selection.alignRight")}</option>
            <option value="top">{t("canvas.workspace.selection.alignTop")}</option>
            <option value="middle">{t("canvas.workspace.selection.alignMiddle")}</option>
            <option value="bottom">{t("canvas.workspace.selection.alignBottom")}</option>
            <option value="horizontal" disabled={selected.length < 3}>
              {t("canvas.workspace.selection.distributeHorizontal")}
            </option>
            <option value="vertical" disabled={selected.length < 3}>
              {t("canvas.workspace.selection.distributeVertical")}
            </option>
          </select>
          {videoContext?.apply && (
            <button disabled={readOnly || lockedIds.has(videoContext.apply.content.id)}
              onClick={() => applyMask(videoContext.apply!)}>
              {t("canvas.selection.maskComposite")}
            </button>
          )}
          {videoContext?.choices?.map((choice) => {
            const mask = selectedNodes.find(node => node.id === choice.binding.masks[0].nodeId)!;
            return (
              <button key={mask.id} disabled={readOnly || lockedIds.has(choice.content.id)}
                onClick={() => applyMask(choice)}>
                {t("canvas.selection.useAsMask", { title: mask.data.title })}
              </button>
            );
          })}
          <button disabled={readOnly} onClick={group}>
            <CanvasIcon name="group" size={16} />
            {t("canvas.workspace.selection.group")}
          </button>
          <button disabled={readOnly} onClick={stack}>
            <CanvasIcon name="stack" size={16} />
            {t("canvas.workspace.selection.stack")}
          </button>
          <button
            disabled={readOnly}
            onClick={() =>
              change((d) => ({
                ...d,
                nodes: arrangeNodes(d.nodes, selected),
              }))
            }
          >
            {t("canvas.workspace.selection.autoArrange")}
          </button>
          <IconButton
            name="copy"
            disabled={readOnly}
            label={t("canvas.workspace.selection.duplicate")}
            onClick={() => duplicate()}
          />
          <IconButton disabled={readOnly} name="trash" label={t("canvas.workspace.selection.deleteSelected")} onClick={removeSelected} />
        </SelectionBarAnchor>
      )}
      {hasToolbar && single && (
        <div
          ref={toolbarElement}
          className="cw-node-toolbar-anchor"
          data-published-run={false}
          style={{
            ...selectionPresentation.placement?.toolbar,
            maxWidth: selectionPresentation.toolbarMaxWidth,
          }}
          data-interacting={
            interacting ||
            references.connecting ||
            spacePressed ||
            !selectionPresentation.visible
          }
          aria-hidden={
            interacting ||
            references.connecting ||
            spacePressed ||
            !selectionPresentation.visible
          }
          inert={
            interacting ||
            references.connecting ||
            spacePressed ||
            !selectionPresentation.visible
          }
        >
          <NodeSelectionToolbar
            key={`${single.id}:${toolRevision}`}
            node={single}
            locked={readOnly || lockedIds.has(single.id)}
            style={{ maxWidth: selectionPresentation.toolbarMaxWidth }}
            onOutput={!readOnly && single.type === "timeline" ? () => void timelineOutput.run(single, () => persist(doc, false)) : undefined}
            outputBusy={timelineOutput.busy || !!(timelineOutput.blockedItemId && timelineOutput.blockedItemId !== single.id)}
            maskAction={videoContext?.mask
              ? videoContext.apply && !lockedIds.has(videoContext.apply.content.id) ? "original" : "mask-only"
              : videoContext?.apply ? "apply" : undefined}
            onTool={(tool) => {
              if (tool === "video-mask-composite" && videoContext?.apply) applyMask(videoContext.apply);
              else if (tool === "audio-transcribe") void transcribe();
              else openNodeAction(tool);
            }}
            videoToolStatus={(id) => {
              const capability = toolCatalog.capabilities[id];
              if (!capability || capability.available) return;
              return modelSetupFor(capability)?.missing.length
                ? { setup: true }
                : { reason: capability.reason ?? t("canvas.workspace.toast.toolUnavailable") };
            }}
            presets={toolCatalog.capabilities["image-presets"]?.fields
              ?.find((field) => field.key === "preset")?.options
              ?.map((option) => ({ ...option, label: translateToolText(locale, option.label) }))}
            onPreset={(preset) => {
              const models = toolCatalog.capabilities["image-presets"]?.models?.["image.edit"] ?? [];
              const selected = snapshotModel("image").settings?.modelConfigId;
              const model = models.find((item) => item.id === selected) ?? models[0];
              openNodeAction("image-presets", single, {
                preset,
                ...(model ? { imageModelConfigId: model.id } : {}),
              });
            }}
            onCaptureFrame={(position) =>
              void runQuickAction(
                async (source, signal) => [
                  await captureVideoEndpoint(
                    source.src!,
                    single.data.title,
                    position,
                    signal,
                  ),
                ],
                "video-frame-capture",
                { endpoint: position },
              )
            }
            onGridSplit={(rows, columns) =>
              void runQuickAction(
                (source, signal) =>
                  gridSplitImage(source, rows, columns, signal),
                "grid-split",
                { rows, columns },
              )
            }
            onEdit={(mode) => {
              if (single.type === "text" && (!single.data.backendAssetId || single.data.assetState === "ready")) setTextEditingId(single.id);
              else if (single.type === "video") {
                if (mode === "extract-audio")
                  void runQuickAction(
                    async (source, signal) => [
                      await extractVideoAudio(
                        source.src!,
                        single.data.title,
                        undefined,
                        signal,
                      ),
                    ],
                    "extract-audio",
                  );
                else
                  openNodeAction(
                    mode === "frame" ? "video-frame-capture" : "video-trim",
                  );
              } else openEditor(single, mode);
            }}
            onPreview={() => setPreview(single)}
            onDownload={() =>
              single.type === "group" ? void downloadGroup(single) : downloadNode(single)
            }
            onRunWorkflow={runPrimaryAction}
            workflowRunning={workflowGroups.has(single.id) || groupPipelineActive}
            pipelinePaused={groupPipelinePaused}
            pipelineBusy={Boolean(pipelineControlBusy)}
            onPauseWorkflow={selectedGroupPipeline && (groupPipelineStatus === "queued" || groupPipelineStatus === "running")
              ? () => void controlPipeline(selectedGroupPipeline.executionId, "pause") : undefined}
            onCancelPipeline={selectedGroupPipeline && (groupPipelineActive || groupPipelinePaused)
              ? () => void controlPipeline(selectedGroupPipeline.executionId, "cancel") : undefined}
            onRetryPipeline={selectedGroupPipeline && groupPipelineCanRetry
              ? () => void controlPipeline(selectedGroupPipeline.executionId, "retry") : undefined}
            onForceRerunPipeline={single.type === "group" && !groupPipelineActive
              ? () => runWorkflow(single.id, "force_all") : undefined}
            onOpenPipelineDrawer={selectedGroupPipeline
              ? () => setPipelineDrawerOpen((open) => !open) : undefined}
            onViewGroupPlan={planNode ? () => setTextWindowId(planNode.id) : undefined}
            onUngroup={single.type === "group" ? ungroup : undefined}
            onLayout={
              single.type === "group" && !single.autoLayout
                ? (layout: GroupLayout) => {
                    if (doc.nodes.some((node) => node.parentId === single.id && lockedIds.has(node.id))) {
                      notify(t("canvas.workspace.toast.unlockFirst"));
                      return;
                    }
                    change((d) => layoutGroup(d, single.id, layout));
                  }
                : undefined
            }
            onGroupColor={
              single.type === "group"
                ? (color: string) =>
                    command({
                      type: "update-node",
                      id: single.id,
                      patch: { color: color || undefined },
                    })
                : undefined
            }
            onAssistant={showAssistant}
            onExpand={
              single.type === "text" && (!single.data.backendAssetId || single.data.assetState === "ready")
                ? () => setTextWindowId(single.id)
                : undefined
            }
            onDuplicate={() => { if (!readOnly) duplicate(); }}
          />
        </div>
      )}
      {pipelineDrawerOpen && activePipeline && (() => {
        const groupId = activePipeline.scope.kind === "group" ? activePipeline.scope.groupId : undefined;
        return (
          <Suspense fallback={null}>
            <PipelineDrawer
              execution={activePipeline}
              titleForItem={(itemId) => doc.nodes.find((node) => node.id === itemId)?.data.title ?? itemId.slice(0, 8)}
              busy={Boolean(pipelineControlBusy)}
              onControl={(action) => void controlPipeline(activePipeline.executionId, action)}
              onForceRerun={groupId ? () => runWorkflow(groupId, "force_all") : undefined}
              onFocusNode={(itemId) => {
                setSelected([itemId]);
                focusSelection([itemId]);
              }}
              onClose={() => setPipelineDrawerOpen(false)}
            />
          </Suspense>
        );
      })()}
      <NodeActionDock
        rt={rt}
        actionCapability={actionCapability}
        actionSetup={actionSetup}
        modelSetupFor={modelSetupFor}
        onOpenModelSettings={openModelSettings}
      />
      {!readOnly && canvasVisible && hasToolbar && single?.type === "timeline" && !lockedIds.has(single.id) && (
        <TimelineOutputShortcut node={single} state={timelineOutput.state}
          blocked={timelineOutput.busy && timelineOutput.state?.itemId !== single.id || !!(timelineOutput.blockedItemId && timelineOutput.blockedItemId !== single.id)}
          onRun={() => void timelineOutput.run(single, () => persist(doc, false))} />
      )}
      <GenerationComposerDock
        rt={rt}
        readOnly={readOnly}
        currentDraft={currentDraft}
        assistantModel={assistantModel}
        optimizedPrompts={optimizedPrompts}
        modelSetupFor={modelSetupFor}
        onOpenModelSettings={openModelSettings}
        onFinalizeDraft={finalizeDraft}
        onSetFramePicker={setFramePicker}
      />

      {menu && !menu.nodeId && !menu.connected && (
        <CanvasCreationMenu
          key={`${menu.x}:${menu.y}:${menu.mode ?? "context"}`}
          x={menu.x}
          y={menu.y}
          mode={menu.mode ?? "context"}
          canPaste={!readOnly}
          canUndo={businessHistory.undo && !historyReplaying}
          canRedo={businessHistory.redo && !historyReplaying}
          onCreate={(kind) => addNode(kind, menu.world)}
          onAssets={() => {
            referenceTarget.current = null;
            setAssistantOpen(false);
            setLibraryOpen(true);
          }}
          onUpload={() => openFilePicker()}
          onImportUrl={readOnly ? undefined : () => setLinkImportPoint(menu.world)}
          onPaste={() => void paste(menu.world)}
          onUndo={() => replayHistory()}
          onRedo={() => replayHistory(true)}
          onOrganizeRuns={hasManagedRuns ? () => void applyRunLayout({ kind: "organize" }) : undefined}
          onClose={() => setMenu(null)}
        />
      )}
      {menu &&
        (menu.nodeId || menu.connected) &&
        contextItems(
          menu.nodeId ? (
            <>
              {menuButton(t("canvas.workspace.menu.rename"), "text", () => actions.rename(menu.nodeId!))}
              <button
                role="menuitem"
                disabled={
                  !doc.nodes.some(
                    (n) =>
                      n.id === menu.nodeId &&
                      canStartReference(n) &&
                      !lockedIds.has(n.id),
                  )
                }
                onClick={() => actions.newConnected(menu.nodeId!, "source")}
              >
                <CanvasIcon name="plus" size={16} />
                <span>{t("canvas.workspace.menu.addDownstream")}</span>
              </button>
              {menuButton(t("canvas.workspace.menu.copy"), "copy", copy, shortcutKeys("copy"))}
              {menuButton(t("canvas.workspace.menu.cut"), "copy", cut, shortcutKeys("cut"))}
              {menuButton(t("canvas.workspace.menu.paste"), "copy", () => void paste(menu.world), shortcutKeys("paste"))}
              {menuButton(t("canvas.workspace.selection.duplicate"), "copy", () => duplicate(), shortcutKeys("duplicate"))}
              <hr />
              {menuButton(t("canvas.workspace.selection.group"), "group", group, shortcutKeys("group"))}
              {selected.length > 1 && menuButton(t("canvas.workspace.kind.stack"), "stack", stack)}
              {menuButton(t("canvas.workspace.menu.ungroup"), "group", ungroup, shortcutKeys("ungroup"))}
              {runLayoutGroup && !lockedIds.has(runLayoutGroup.id) &&
                menuButton(
                  t(Boolean(runLayoutGroup.autoLayout)
                    ? "canvas.workspace.menu.disableRunLayout"
                    : "canvas.workspace.menu.enableRunLayout"),
                  "map",
                  () => void applyRunLayout({ kind: "toggle", group: runLayoutGroup }),
                )}
              {runLayoutGroup?.autoLayout && !lockedIds.has(runLayoutGroup.id) &&
                menuButton(t("canvas.workspace.menu.lockRun"), "lock", () =>
                  void applyRunLayout({ kind: "lock", group: runLayoutGroup }))}
              {menuButton(t("canvas.workspace.selection.autoArrange"), "map", () =>
                change((d) => ({
                  ...d,
                  nodes: arrangeNodes(d.nodes, selected),
                })),
              )}
              <hr />
              {selected.some((id) => lockedIds.has(id)) &&
                menuButton(t("canvas.workspace.menu.unlock"), "unlock", () => {
                  const byId = new Map(doc.nodes.map((node) => [node.id, node]));
                  const targets = new Set<string>();
                  for (const id of selected)
                    for (let node = byId.get(id); node; node = node.parentId ? byId.get(node.parentId) : undefined)
                      if (node.locked) targets.add(node.id);
                  command({
                    type: "batch",
                    commands: orderNodesForCanvas(doc.nodes)
                      .filter((node) => targets.has(node.id))
                      .map((node) => ({ type: "update-node" as const, id: node.id, patch: { locked: false } })),
                  });
                })}
              {single?.type === "stack" &&
                menuButton(t("canvas.workspace.menu.unstack"), "stack", () =>
                  change((d) => unstackSelection(d, selected)),
                )}
              {single &&
                ["image", "video", "audio", "file"].includes(single.type) &&
                !lockedIds.has(single.id) &&
                menuButton(
                  single.data.src ? t("canvas.workspace.menu.replaceAsset") : t("canvas.workspace.menu.uploadAsset"),
                  "upload",
                  () => openFilePicker(single.id),
                )}
              {single?.data.src &&
                menuButton(t("canvas.workspace.menu.downloadAsset"), "download", () => downloadNode(single))}
              {single?.type === "image" &&
                single.data.src &&
                menuButton(t("canvas.workspace.menu.editImage"), "crop", () => openEditor(single))}
              {single &&
                ["timeline", "stack", "tool", "external", "motion", "character_workshop"].includes(
                  single.type,
                ) &&
                menuButton(t("canvas.workspace.menu.openEditor"), single.type, () => openEditor(single))}
              {single?.data.src &&
                ["image", "video", "audio"].includes(single.type) &&
                menuButton(t("canvas.workspace.menu.editAsset"), "tool", () =>
                  single.data.taskDraft?.tool === "video-mask-composite" && videoContext?.apply
                    ? applyMask(videoContext.apply)
                    : openNodeAction(
                    (single.data.taskDraft?.tool === "video-mask-composite" ? undefined : single.data.taskDraft?.tool) ??
                      (single.type === "image"
                        ? "smart-edit"
                        : single.type === "video"
                          ? "video-trim"
                          : "audio-trim"),
                  ),
                )}
              <hr />
              {menuButton(t("canvas.workspace.menu.delete"), "trash", removeSelected, shortcutKeys("delete"))}
            </>
          ) : (
            <CreationMenuContent
              allowedKinds={
                menu.connected
                  ? menu.connected.ids && menu.connected.ids.length > 1
                    ? batchCreationKinds(
                        doc,
                        menu.connected.ids,
                        CANVAS_CREATION_TOOLS.filter(
                          (tool) => !tool.unavailable,
                        ).map((tool) => tool.kind),
                      )
                    : connectedCreationKinds(
                        doc,
                        menu.connected.id,
                        menu.connected.direction,
                        CANVAS_CREATION_TOOLS.filter((t) => !t.unavailable).map(
                          (t) => t.kind,
                        ),
                        { allowEmptySource: true },
                      )
                  : undefined
              }
              onCreate={(kind) => addNode(kind, menu.world)}
              onAssets={() => setLibraryOpen(true)}
              onUpload={() => openFilePicker()}
            />
          ),
        )}

      <WorkspaceSideDrawer
        rt={rt}
        readOnly={readOnly}
        onFinalizeDraft={finalizeDraft}
        onRevealCanvasItem={revealCanvasItem}
        onOpenVideoLimitSettings={() => {
          setFocusVideoLimit(true);
          setSettingsOpen(true);
        }}
      />

      </div>
      {workspaceMode === "canvas" && assistantLayout.mobile && assistantOpen && (
        <button
          className="cw-narrow-region-toggle"
          onClick={() => setAssistantOpen(false)}
        >
          {t("workspaceModes.showCanvas")}
        </button>
      )}

      {assistantLayout.dockPreview && (
        <div className="cw-assistant-dock-preview" data-dock-preview={assistantLayout.dockPreview}
          style={{
            top: assistantLayout.surface.top + 14,
            left: assistantLayout.dockPreview === "left" ? assistantLayout.surface.left + 14 : undefined,
          }}>
          <span>{t(assistantLayout.dockPreview === "left" ? "assistant.panel.releaseDockLeft" : "assistant.panel.releaseDockRight")}</span>
        </div>
      )}
      {ready && (!welcomeOpen || readOnly) && (
        <AssistantPanel
          key={doc.id}
          documentId={doc.id}
          readOnly={readOnly}
          documentTitle={projectDisplayName(t, doc.title, doc.defaultNameIndex)}
          catalog={backendCatalog}
          nodes={[...doc.nodes, ...(doc.hiddenNodes ?? [])]}
          visibleNodes={doc.nodes}
          selectedNodes={doc.nodes.filter((node) => selected.includes(node.id))}
          open={assistantVisible}
          openRequest={assistantOpenRequest}
          collapsible={workspaceMode === "canvas"}
          layout={assistantLayout}
          selectionRequest={assistantSelectionRequest}
          selectionSuppressed={assistantSelectionSuppressed}
          promptFocusPending={Boolean(
            composerPromptFocusRequest &&
            composerPromptFocusRequest.projectId === doc.id,
          )}
          lockedIds={lockedIds}
          onCreateProjectTimeline={async () => {
            const node = createNode("timeline", center());
            await commitCanvasCommand({
              type: "add-nodes", nodes: [node], titlePrefix: t(nodeKindKeys.timeline),
            }, t("canvas.workspace.error.timelineUnsaved"));
            return node.id;
          }}
          onOpenProjectTimeline={async (itemId) => {
            const projectId = doc.id;
            if (rt.doc.id !== projectId || rt.switchPending.current) return;
            const snapshot = creationClient(projectId).snapshot;
            const item = snapshot.canvasItems.find((candidate) => candidate.id === itemId);
            const editorId = item?.binding.role === "editor" ? item.binding.objectRef.id : undefined;
            const target = snapshot.editorDocuments.find((candidate) => candidate.id === editorId && candidate.kind === "timeline");
            if (!target) throw new Error(t("timeline.package.targetMissing"));
            await rt.openProjectEditor({ kind: "timeline", projectId, itemId, editorId: target.id, revision: target.revision });
          }}
          onClose={() => {
            if (workspaceMode === "agent") return;
            setAssistantOpen(false);
            requestAnimationFrame(() =>
              root.current
                ?.querySelector<HTMLButtonElement>(".cw-chat-button")
                ?.focus(),
            );
          }}
          onTurnEnd={() => void syncServiceResults()}
          onPreviewResult={setPreview}
          onViewResultOnCanvas={viewChatResult}
          onLocateCanvasItem={locateCanvasItem}
          onEditResult={rt.openProjectEditor}
          onFocusCanvasNode={(id): CanvasNodeState => {
            const current = historyRef.current.present;
            const state = canvasNodeState(
              current.nodes,
              current.hiddenNodes,
              id,
            );
            if (state === "visible")
              void focusCanvasItem(id).catch((error) =>
                notify(errorMessage(error)),
              );
            return state;
          }}
          onFocusLiveCanvasNode={(id, isCurrent) =>
            focusLiveCanvasNode(id, isCurrent)
          }
          onRevealCanvasNode={(id) => revealCanvasItem(id)}
          onMaterializeCanvasAsset={(assetId) => {
            if (readOnly) {
              notify(t("canvas.workspace.preview.mode"));
              return;
            }
            void (async () => {
              const client = creationClient(doc.id);
              await client.refresh();
              const asset = client.snapshot.assets.find(
                (candidate) => candidate.id === assetId,
              );
              if (!asset) {
                notify(t("canvasNodes.assets.versionChanged"));
                return;
              }
              await viewChatResult(asset);
            })().catch((error) => notify(errorMessage(error)));
          }}
          onOpenProject={(projectId, nodeId) =>
            openCanvasLinkProject(projectId, nodeId)
          }
          onResolveCanvasLink={(link) =>
            resolveChatCanvasLink(doc.id, link)
          }
          onModelSelections={setAssistantModels}
          onAgentModel={onAgentModel}
          onPrepareReferences={() => persist(historyRef.current.present)}
          onOpenSettings={openModelSettings}
        />
      )}

      {linkImportPoint && (
        <Suspense fallback={null}>
          <VideoLinkDialog
            onClose={() => setLinkImportPoint(null)}
            onSubmit={(url, signal) => importUrl(url, linkImportPoint, signal)}
          />
        </Suspense>
      )}
      <input
        ref={fileInput}
        className="sr-only"
        type="file"
        multiple
        aria-label={t("canvas.workspace.aria.fileInput")}
        onChange={(e) => {
          if (e.target.files?.length) void importFiles([...e.target.files]);
          e.target.value = "";
        }}
      />
      <input
        ref={resultInput}
        className="sr-only"
        type="file"
        multiple
        aria-label={t("canvas.workspace.aria.resultInput")}
        onChange={(event) => {
          if (event.target.files?.length)
            void importActionResultFiles([...event.target.files]);
          event.target.value = "";
        }}
      />
      <CanvasNotifications notifications={notifications} onDismiss={dismiss} />
      {textWindowNode && (
        <TextNodeWindow
          key={textWindowNode.id}
          node={textWindowNode}
          locked={lockedIds.has(textWindowNode.id)}
          readOnly={viewingPublishedPlan || readOnly}
          selections={actions.textSelections}
          onUpdate={(text) =>
            command({
              type: "update-node",
              id: textWindowNode.id,
              patch: { data: { text } },
            })
          }
          onAssistant={() => {
            setTextWindowId(null);
            setTextEditingId(null);
            setSelected([textWindowNode.id]);
            void persist(historyRef.current.present);
            showAssistant();
          }}
          onClose={() => {
            setTextWindowId(null);
            if (viewingPublishedPlan || readOnly) {
              root.current?.focus({ preventScroll: true });
              return;
            }
            void persist(historyRef.current.present);
            if (!lockedIds.has(textWindowNode.id)) setTextEditingId(textWindowNode.id);
            else root.current?.focus({ preventScroll: true });
          }}
          onBeginEdit={begin}
          onEndEdit={end}
        />
      )}
      <WorkspaceDraftRetryDialog
        retryDialog={retryDialog}
        retry={retry}
        readOnly={readOnly}
        t={t}
        onClearRetry={() => setRetry(null)}
        onFinalizeDraft={(id, unknown) => void finalizeDraft(id, unknown)}
      />
      {preview && (
        <WorkspacePreview key={preview.id} preview={preview}
          onDownloadNode={downloadNode} onClose={() => setPreview(null)} />
      )}
      <EditorHost
        rt={rt}
        readOnly={readOnly}
        getAssistantModel={() => {
          const active = assistantModel.current;
          return active?.projectId === doc.id ? active.selection : null;
        }}
      />
      {firstRunArriving && (
        <div className="cw-first-run-arrival" aria-hidden="true" onAnimationEnd={() => setFirstRunArriving(false)} />
      )}
      {welcomeOpen && !readOnly && <WelcomeScreen
        catalog={backendCatalog}
        projectId={doc.id}
        onEnterWorkspace={finishFirstRun}
        exampleStatus={welcomeExampleId ? welcomeExampleImport.statuses[welcomeExampleId] : undefined}
        onExamples={openWelcomeExample}
        onCancelExample={() => {
          if (welcomeExampleId) welcomeExampleImport.cancel(welcomeExampleId);
        }}
        onImport={async (files) => {
          if (!(await importFiles(files, undefined, true))) {
            throw new Error(t("canvas.workspace.error.importNotApplied"));
          }
          finishFirstRun();
        }}
        onCreate={async (selections) => {
          const current = historyRef.current.present;
          const selection = JSON.stringify(selections.map(({ capability, model }) => [capability, model.id]));
          // Keep the same node identities when retrying an uncertain save.
          if (pendingFirstNodes.current?.projectId !== current.id || pendingFirstNodes.current.selection !== selection) {
            const origin = center();
            const nodes = selections.map(({ capability, model }) => {
              const kind = firstRunCapabilities[capability];
              return createNode(kind, origin, { settings: newNodeGenerationSettings(kind, [model]) });
            });
            pendingFirstNodes.current = {
              projectId: current.id,
              selection,
              nodes: arrangeNodes(nodes, nodes.map((node) => node.id)),
            };
          }
          const { nodes } = pendingFirstNodes.current;
          const missing = nodes.filter((node) => !current.nodes.some((item) => item.id === node.id));
          if (missing.length) {
            await commitCanvasCommand({
              type: "batch",
              commands: missing.map((node) => ({ type: "add-nodes", nodes: [node], titlePrefix: t(nodeKindKeys[node.type]) })),
            }, t("firstRun.createFailed"));
          }
          setAssistantSelectionSuppressed({
            projectId: current.id,
            nodeIds: nodes.map((node) => node.id),
          });
          finishFirstRun();
          setSelected(nodes.map((node) => node.id));
          if (nodes.length === 1) {
            focusSelection(nodes[0].id);
            setComposerPromptFocusRequest({
              projectId: current.id,
              nodeId: nodes[0].id,
              token: crypto.randomUUID(),
            });
          } else rt.revealCreatedNodes.current(nodes, [...current.nodes, ...missing]);
        }}
      />}
      <WorkspaceModalDialogs
        rt={rt}
        settingsModelKind={settingsModelKind}
        focusVideoLimit={focusVideoLimit}
        canvasEntryActive={Boolean(canvasEntry.current)}
        canvasModelReady={canvasModelReady}
        onResolveCanvasEntry={resolveCanvasEntry}
        onClearFocusVideoLimit={() => setFocusVideoLimit(false)}
        onClearSettingsModelKind={() => setSettingsModelKind(null)}
        exampleEntries={exampleEntries}
        onCloseExamples={() => setExampleEntries(null)}
      />
    </div>
  );
  return (
    <>
      <LeaveWorkspace.Provider value={leaveWorkspace}>
        <EditorModeSwitchContext.Provider value={modeSwitch}>{workspace}</EditorModeSwitchContext.Provider>
      </LeaveWorkspace.Provider>
      <WorkspaceOverlayDialogs
        rt={rt}
        readOnly={readOnly}
        framePicker={framePicker}
        onClearFramePicker={() => setFramePicker(undefined)}
      />
      {pendingRebase && pendingRebase.projectId === doc.id && (
        <NodeConflictOverlay
          conflicts={pendingRebase.rebased.conflicts}
          onApply={handleApplyRebaseConflicts}
        />
      )}
      {!ready && (
        <div className="canvas-loading-screen" role="status">
          {initializationError ? (
            <div role="alert">
              <p>{initializationError}</p>
              <button onClick={() => window.location.reload()}>{t("canvas.workspace.loading.reconnect")}</button>
              <a href="/">{t("canvas.workspace.loading.backHome")}</a>
            </div>
          ) : (
            <span className="canvas-loading-message">
              <span className="canvas-loading-spinner" aria-hidden="true" />
              {t("canvas.workspace.loading.opening")}
            </span>
          )}
        </div>
      )}

    </>
  );}
