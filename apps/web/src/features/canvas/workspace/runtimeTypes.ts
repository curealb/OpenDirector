import type { Edge, Node, ReactFlowInstance } from "@xyflow/react";
import type { Dispatch, RefObject, SetStateAction } from "react";
import type { useBackendModels } from "../../../backend/models.ts";
import type { useToolCatalog } from "../../../backend/tools.ts";
import type { Translate } from "../../../i18n/I18nProvider.tsx";
import type { Locale } from "../../../i18n/types.ts";
import type { ProjectEditorTarget } from "../../assistant/assistantResultEditors.ts";
import type { GenerationJob } from "../generationHistory.ts";
import type { NodeGenerationActivity } from "../generationActivity.ts";
import type { CanvasHistory } from "../history.ts";
import type { LinkedMediaResult, ResultSource } from "../linkedResults.ts";
import type {
  CanvasCommand,
  CanvasDocument,
  CanvasNode,
  CanvasNodeData,
  CanvasNodeKind,
} from "../../providers/model.ts";
import { SaveQueue } from "../saveQueue.ts";
import type { WorkspaceMode } from "../workspaceMode";
import { multiSelectionGeometry } from "../selectionReferences.ts";
import type { SubjectMediaSlot } from "../../library/subjectMedia.ts";
import type { CanvasToolId, ToolParameters } from "../../media-tools/toolCatalog.ts";
import type { useCanvasReferences } from "../useCanvasReferences.ts";
import {
  type WorkspaceActionSession,
  type WorkspaceSetters,
  type WorkspaceState,
} from "./state.ts";
import type { EditorGuardHandle } from "./editorGuard.ts";
import type { ServiceRun } from "./workspaceChrome.tsx";
import type {
  PipelineCachePolicy,
  PipelineControlAction,
  PipelineExecution,
  PipelineStep,
} from "./useWorkspaceGeneration.ts";

export type WorkspaceFlowNode = Node<CanvasNodeData, CanvasNodeKind>;

type CanvasReferences = ReturnType<typeof useCanvasReferences>;

/**
 * Shared bridge for the workspace hooks. Fields each hook owns stay on this
 * object so later hooks and the view read the same render's values.
 */
export interface WorkspaceRuntime extends WorkspaceState, WorkspaceSetters {
  doc: CanvasDocument;
  openProjectEditor: (target: ProjectEditorTarget, signal?: AbortSignal) => Promise<void>;
  single: CanvasNode | null;
  composerNode: CanvasNode | undefined;
  textWindowNode: CanvasNode | undefined;
  selectedNodes: CanvasNode[];
  actionNode: CanvasNode | undefined;
  activeAction: WorkspaceActionSession | null;
  t: Translate;
  locale: Locale;
  setLocale: (locale: Locale) => void;
  notify: (message: string, options?: { error?: boolean; action?: { label: string; onClick: () => void } }) => void;
  flow: ReactFlowInstance<WorkspaceFlowNode, Edge>;
  jobs: GenerationJob[];
  setJobs: Dispatch<SetStateAction<GenerationJob[]>>;
  readJobs: (signal?: AbortSignal) => Promise<GenerationJob[]>;
  recoverServiceTask: (job: GenerationJob) => Promise<void>;
  activePipeline?: PipelineExecution | null;
  selectedGroupPipeline?: PipelineExecution | null;
  pipelineStepByNode: ReadonlyMap<string, PipelineStep>;
  pipelineControlBusy?: boolean;
  runFromNodePipeline: (itemId: string, groupId?: string) => Promise<void>;
  controlPipeline: (executionId: string, action: PipelineControlAction) => Promise<boolean>;
  command: (value: CanvasCommand) => void;
  commitCanvasCommand: (value: CanvasCommand, failureMessage: string) => Promise<void>;
  change: (fn: (document: CanvasDocument) => CanvasDocument) => void;
  begin: () => void;
  end: () => void;
  persist: (
    snapshot: CanvasDocument,
    saveView?: boolean,
    automatic?: boolean,
  ) => Promise<boolean>;
  invalidateScheduledAutosave: () => void;
  installDocument: (next: CanvasDocument, fit?: boolean) => void;
  switchDocument: (
    read: () => CanvasDocument | Promise<CanvasDocument>,
    fit?: boolean,
    throwOnFailure?: boolean,
  ) => Promise<boolean>;
  historyRef: RefObject<CanvasHistory>;
  mounted: RefObject<boolean>;
  historyWriteVersion: RefObject<number>;
  historyRenderVersion: number;
  selectedRef: RefObject<string[]>;
  actionSessionRef: RefObject<WorkspaceActionSession | null>;
  lockedIds: Set<string>;
  serviceRuns: RefObject<Map<string, ServiceRun>>;
  references: CanvasReferences;
  generationByNode: ReadonlyMap<string, NodeGenerationActivity>;
  backendCatalog: ReturnType<typeof useBackendModels>;
  toolCatalog: ReturnType<typeof useToolCatalog>;
  selectionNodes: CanvasNode[];
  selectionGeometry: ReturnType<typeof multiSelectionGeometry>;
  referencePreviews: { sourceId: string; path: string }[];
  revealCreatedNodes: RefObject<
    (nodes: CanvasNode[], allNodes: CanvasNode[]) => void
  >;
  selectionAtPointerDown: RefObject<string[]>;
  root: RefObject<HTMLDivElement | null>;
  canvasRegion: RefObject<HTMLDivElement | null>;
  workspaceMode: WorkspaceMode;
  changeWorkspaceMode: (mode: WorkspaceMode) => boolean;
  assistantVisible: boolean;
  canvasVisible: boolean;
  composerElement: RefObject<HTMLDivElement | null>;
  toolbarElement: RefObject<HTMLDivElement | null>;
  fileInput: RefObject<HTMLInputElement | null>;
  saveQueue: RefObject<SaveQueue<{
    snapshot: CanvasDocument;
    saveView: boolean;
  }> | null>;
  uploadSource: RefObject<{
    projectId: string;
    node: CanvasNode;
    subjectSlot?: SubjectMediaSlot;
  } | null>;
  runQuickAction: (
    operation: (
      source: ResultSource,
      signal: AbortSignal,
    ) => Promise<LinkedMediaResult[]>,
    tool: CanvasToolId,
    parameters?: ToolParameters,
  ) => Promise<void>;
  registerEditorGuard: (guard: EditorGuardHandle | null) => void;
  requestCloseEditor: () => boolean | Promise<boolean>;
  prepareActiveEditorForAssistant: () => Promise<boolean>;
  [key: string]: any;
}
