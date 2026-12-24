import { chatDocumentFormat, XLSX_MIME } from "../library/chatDocuments.ts";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import openDirectorLogo from "../../assets/open_director_logo.png";
import {
  runtimeModels,
  type AgentRuntime,
  type AssistantModelSelection,
  type ChatAsset,
  type ChatCanvasLink,
  type ChatMessage,
  type DecisionRecord,
  type LogicalTaskRecord,
  type ModelSelections,
} from "../../backend/chat";
import { assistantModelSelection } from "./agentPreferences";
import type { CanvasNodeState } from "./assistantCanvasLink";
import { assistantFailureText } from "./assistantFailure";
import { creationClient } from "../../backend/creationClient.ts";
import { fingerprint } from "../../backend/generation.ts";
import type { BackendModels } from "../../backend/models";
import type { Asset } from "../../contracts/generated.ts";
import { loadReferenceCatalog } from "../../backend/referenceCatalog.ts";
import { shouldShowPlanConfirmation } from "./assistantActivity.ts";
import "./assistant-panel.css";
import "./assistant-experience.css";
import "./assistant-workspace.css";
import { AttachmentStrip, AttachmentHover } from "./AssistantMedia";
import { AssistantReply } from "./AssistantReply";
import { canvasMarker } from "./canvasLinks.ts";
import { headingCatalogRuntimes, replyModelLine, type RuntimeCatalogs } from "../canvas/replyHeading.ts";

import type { ProjectEditorTarget } from "./assistantResultEditors.ts";
import { AssistantResultCard, AssistantTimelineResultCard } from "./AssistantResultCard";
import { useAssistantResults } from "./useAssistantResults.ts";
import { assistantTurnId } from "./assistantResults.ts";
import { CreationAssetList } from "../library/CreationAssetList.tsx";
import { AssistantConversations } from "./AssistantConversations";
import { AgentPicker } from "./AgentPicker";
import { ModePicker, ModelPicker } from "./AssistantPickers";
import { QuestionAnswerPanel } from "./QuestionAnswerPanel.tsx";
import {
  applyComposerAnswerInput,
  isQuestionAnswered,
  readQuestionDraft,
  resolveNextAnswerAction,
  writeQuestionDraft,
  type QuestionAnswerDraftItem,
  type QuestionGroupDraft,
} from "./questionAnswerDrafts.ts";
import { editingText } from "./chatReferenceDOM.ts";
import { SkillPicker, useSkillCatalog } from "./SkillPicker";
import { CanvasIcon } from "../canvas/CanvasIcon";
import { maskSecrets } from "../canvas/secretText.ts";
import {
  currentReferences,
  fingerprintMatches,
  referenceContent,
  referencedCanvasNodeIds,
  type ReferenceAsset,
} from "./chatReferenceContent.ts";
import {
  ChatReferenceEditor,
  type ChatReferenceEditorHandle,
} from "./ChatReferenceEditor";
import { nodeReferenceAsset } from "../canvas/generationReferenceContent.ts";
import { pinnedReferenceAsset } from "../library/pinnedReferenceAssets.ts";
import type { CanvasNode } from "../providers/model";
import {
  pendingCanvasReferences,
  pendingReferenceInsertion,
  sameStagedPendingReferences,
  unreferencedPendingItems,
} from "../canvas/pendingCanvasReferences.ts";
import { assetOptionId, referenceCandidates } from "../canvas/referenceCandidates.ts";
import { type MentionOption } from "../canvas/referenceMentions";
import { useAssistantChat } from "./useAssistantChat";
import { needsAgentModel } from "./assistantReadiness.ts";
import type { AssistantLayout } from "./useAssistantLayout";
import { usePendingCanvasReferences } from "../canvas/usePendingCanvasReferences.ts";
import { useProjectMentionAssets } from "../library/useProjectMentionAssets";
import { useReferenceUploads } from "../library/useReferenceUploads.tsx";
import { useT } from "../../i18n/I18nProvider.tsx";
import type { MessageKey } from "../../i18n/types.ts";
import { AssetMedia } from "../library/useAssetMedia.tsx";

type ScriptTask = "adapt" | "review";

const UNUSABLE_RUNTIME = new Set(["not_installed", "needs_login", "needs_configuration", "unsupported_version"]);

function kindOf(asset: ChatAsset) {
  return asset.type.startsWith("image/")
    ? "image"
    : asset.type.startsWith("video/")
      ? "video"
      : asset.type.startsWith("audio/")
        ? "audio"
        : chatDocumentFormat(asset.name)
          ? "file"
          : "text";
}

function submittedJobs(message: ChatMessage) {
  return (message.inheritedJobs ?? []).filter((job) => job.jobId);
}

/** Shared conversation and composer for chat creation and the canvas assistant. */
export function AssistantPanel({
  documentId,
  readOnly = false,
  documentTitle,
  catalog,
  nodes,
  visibleNodes,
  selectedNodes,
  open,
  openRequest = 0,
  collapsible = true,
  layout,
  selectionRequest,
  selectionSuppressed = null,
  promptFocusPending = false,
  lockedIds,
  onClose,
  onTurnEnd,
  onModelSelections,
  onAgentModel,
  onOpenSettings,
  onPrepareReferences,
  onCreateProjectTimeline,
  onOpenProjectTimeline,
  onPreviewResult,
  onViewResultOnCanvas,
  onLocateCanvasItem,
  onEditResult,
  onFocusCanvasNode,
  onRevealCanvasNode,
  onMaterializeCanvasAsset,
  onOpenProject,
  onResolveCanvasLink,
  onFocusLiveCanvasNode,
}: {
  documentId: string;
  readOnly?: boolean;
  documentTitle: string;
  catalog: BackendModels;
  nodes: CanvasNode[];
  visibleNodes: CanvasNode[];
  selectedNodes: CanvasNode[];
  open: boolean;
  openRequest?: number;
  collapsible?: boolean;
  layout: AssistantLayout;
  selectionRequest: number;
  selectionSuppressed?: {
    projectId: string;
    nodeIds: readonly string[];
  } | null;
  promptFocusPending?: boolean;
  lockedIds: ReadonlySet<string>;
  onClose: () => void;
  onTurnEnd: () => void;
  /** Lets the canvas default new nodes to the model this dialog is using. */
  onModelSelections?: (selections: ModelSelections) => void;
  onAgentModel?: (projectId: string, selection: AssistantModelSelection | null) => void;
  onOpenSettings: (kind: keyof ModelSelections) => void;
  onPrepareReferences: () => Promise<boolean>;
  onCreateProjectTimeline: () => Promise<string>;
  onOpenProjectTimeline: (itemId: string) => Promise<void>;
  onPreviewResult: (asset: Asset) => void;
  onEditResult: (target: ProjectEditorTarget, signal?: AbortSignal) => Promise<void>;
  onLocateCanvasItem: (itemId: string) => void;
  onViewResultOnCanvas: (asset: Asset, itemId?: string | null) => Promise<void>;
  onFocusCanvasNode?: (nodeId: string) => CanvasNodeState | void;
  onRevealCanvasNode?: (nodeId: string) => void;
  onMaterializeCanvasAsset?: (assetId: string) => void;
  onOpenProject?: (projectId: string, nodeId?: string) => void;
  onResolveCanvasLink?: (link: ChatCanvasLink) => Promise<ChatCanvasLink>;
  onFocusLiveCanvasNode?: (nodeId: string, isCurrent: () => boolean) => Promise<CanvasNodeState>;
}) {
  const t = useT();
  const navigationSequence = useRef(0);
  const chat = useAssistantChat(documentId, catalog, onTurnEnd, t, open, readOnly);
  const { value } = chat;
  const browsing = chat.browsingWhileRunning;
  const displayed = chat.browsingConversation ?? value;
  const { results, timelines, snapshot } = useAssistantResults(documentId, open && !collapsible, displayed.messages);
  const [headingCatalogs, setHeadingCatalogs] = useState<RuntimeCatalogs>({});
  const unusable = chat.runtimes.filter((item) => UNUSABLE_RUNTIME.has(item.status)).map((item) => item.id);
  const catalogRuntimes = headingCatalogRuntimes(value.messages)
    .filter((runtime) => !unusable.includes(runtime)).join(",");
  useEffect(() => {
    const abort = new AbortController();
    let active = true;
    setHeadingCatalogs({});
    if (open && catalogRuntimes) {
      for (const runtime of catalogRuntimes.split(",") as AgentRuntime[]) {
        runtimeModels(documentId, runtime, null, abort.signal).then((models) => {
          if (active) setHeadingCatalogs((current) => ({ ...current, [runtime]: models }));
        }).catch(() => {
        });
      }
    }
    return () => { active = false; abort.abort(); };
  }, [documentId, catalogRuntimes, open]);

  const uploads = useReferenceUploads(documentId, { allowChatDocuments: true });
  const projectReferences = useProjectMentionAssets(documentId);
  const editor = useRef<ChatReferenceEditorHandle>(null);
  const assetListAnchor = useRef<HTMLSpanElement>(null);
  const [projectAssetsOpen, setProjectAssetsOpen] = useState(false);
  const skillCatalog = useSkillCatalog(documentId);
  const [slashQuery, setSlashQuery] = useState<string | null>(null);
  const [revealed, setRevealed] = useState<ReadonlySet<string>>(() => new Set());
  const [dismissedDecisionIds, setDismissedDecisionIds] = useState<ReadonlySet<string>>(() => new Set());
  const [questionDraftState, setQuestionDraft] = useState<{
    scope: string;
    answers: QuestionGroupDraft;
  } | null>(null);
  const [activeQuestionIndex, setActiveQuestionIndex] = useState(0);
  const [dragOver, setDragOver] = useState(false);
  const [mediaPreview, setMediaPreview] = useState<{assetId: string; anchor: DOMRect} | null>(null);
  const log = useRef<HTMLDivElement>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const [assetPreviews, setAssetPreviews] = useState<Record<string, string>>(
    {},
  );
  const nearBottom = useRef(true);
  const pendingReferences = usePendingCanvasReferences(
    documentId,
    open,
    selectedNodes,
    selectionRequest,
    selectionSuppressed,
  );
  const pending = pendingReferences.pending;
  const referencedNodeIds = referencedCanvasNodeIds(
    value.draftContent,
    chat.referenceAssets,
  );
  const staged = pending
    ? {
        ...pending,
        items: unreferencedPendingItems(pending.items, referencedNodeIds),
      }
    : null;
  const stagedCount = staged?.items.length ?? 0;
  const selected = pending?.items.length === 1 ? pending.items[0] : null;
  const scriptSource = selected?.kind === "text" && !selected.error &&
    selectedNodes.length === 1 && selectedNodes[0]?.id === selected.nodeId ? selected : null;
  const [updateRequest, setUpdateRequest] = useState<{
    batchId: string;
    task: ScriptTask;
    assetId: string;
    fingerprint: string;
  } | null>(null);
  const update = updateRequest && updateRequest.batchId === pending?.id && scriptSource &&
    !(updateRequest.task === "adapt" && lockedIds.has(scriptSource.nodeId)) ? updateRequest : null;
  const [checkingReferences, setCheckingReferences] = useState(false);
  const confirming = useRef<AbortController | null>(null);
  // Keep the canvas defaulting new nodes to the model this dialog is using.
  const report = useRef(onModelSelections);
  report.current = onModelSelections;
  useEffect(() => {
    report.current?.(value.modelSelections);
  }, [value.modelSelections]);
  useLayoutEffect(() => {
    onAgentModel?.(documentId, chat.loaded && !chat.changing ? assistantModelSelection(value, chat.agent?.id) : null);
  }, [documentId, chat.loaded, chat.changing, chat.agent?.id, value.runtime, value.runtimeModel,
    value.thinking, value.builtinModelThinking, onAgentModel]);
  const waitingDecisions = (value.decisions ?? []).filter((item) => item.status === "waiting_input").reverse();
  const activeExpandedDecision = readOnly || browsing || chat.adding || checkingReferences ? null
    : waitingDecisions.find((item) => !dismissedDecisionIds.has(item.requestId));
  const selectDecision = (requestId?: string) => {
    setDismissedDecisionIds((ids) => {
      const next = new Set(ids);
      for (const item of waitingDecisions) {
        if (item.requestId === requestId) next.delete(item.requestId);
        else next.add(item.requestId);
      }
      return next;
    });
  };
  const answerScope = activeExpandedDecision
    ? `${documentId}:${activeExpandedDecision.taskId}:${activeExpandedDecision.requestId}`
    : null;
  const locked =
    readOnly ||
    browsing ||
    !chat.loaded ||
    chat.adding ||
    checkingReferences ||
    (Boolean(answerScope) && chat.submittingDecision) ||
    (chat.sending && !chat.started);
  const latestReply = displayed.messages.at(-1);
  const showSuggestions = open && !answerScope && !locked && !chat.changing && !chat.sending &&
    chat.canSend && !pending && latestReply?.status === "complete";
  const latest = useRef({ value, selectedNodes, open, showSuggestions, lockedIds, answerScope });
  latest.current = { value, selectedNodes, open, showSuggestions, lockedIds, answerScope };
  const currentRuntime = chat.runtimes.find((item) => item.id === (value.runtime ?? "default"));
  const missingAgentModel = needsAgentModel(chat.loaded, currentRuntime, !!chat.agent);
  const referenceDisabled = locked || chat.changing || chat.sending || Boolean(answerScope);
  const sessionDisabledReason = readOnly ? t("canvas.workspace.preview.mode") : chat.changing
    ? t("assistant.sessions.disabled.switching")
    : !chat.loaded
      ? t("assistant.sessions.disabled.loading")
      : chat.sending
        ? t("assistant.sessions.disabled.sending")
        : chat.adding || checkingReferences
          ? t("assistant.sessions.disabled.adding")
          : "";
  const sessionActionDisabledReason = readOnly
    ? t("canvas.workspace.preview.mode")
    : chat.changing
      ? t("assistant.sessions.disabled.switching")
      : !chat.loaded
        ? t("assistant.sessions.disabled.loading")
        : chat.adding || checkingReferences
          ? t("assistant.sessions.disabled.adding")
          : "";
  const changeConversation = async (id?: string, create = false) => {
    if (create ? sessionDisabledReason : sessionActionDisabledReason)
      return false;
    confirming.current?.abort();
    pendingReferences.cancel();
    const changed = await chat.changeConversation(id, create);
    if (changed) {
      setSlashQuery(null);
      nearBottom.current = true;
    }
    return changed;
  };
  useEffect(() => {
    if (!open || chat.sending || !value.draftContent) return;
    const content = currentReferences(
      value.draftContent,
      projectReferences.assets,
    );
    if (JSON.stringify(content) !== JSON.stringify(value.draftContent))
      chat.setContent(content, projectReferences.assets);
  }, [projectReferences.assets]);

  const previouslyOpen = useRef(open);
  const openFocusTarget = useRef<Element | null>(null);
  const lastOpenRequest = useRef(openRequest);
  useEffect(() => {
    const explicitOpen = open && !previouslyOpen.current && openRequest !== lastOpenRequest.current;
    lastOpenRequest.current = openRequest;
    if (open && !previouslyOpen.current) {
      // A mode change can reveal chat while the user is still editing elsewhere.
      openFocusTarget.current = collapsible && explicitOpen ? document.activeElement : null;
    }
    previouslyOpen.current = open;
    if (!open) {
      openFocusTarget.current = null;
      return;
    }
    if (!chat.loaded) return;
    const active = document.activeElement;
    if (promptFocusPending && active?.closest(".cw-composer-dock")) {
      openFocusTarget.current = null;
      return;
    }
    if (active === document.body && promptFocusPending) {
      const timer = window.setTimeout(() => {
        if (document.activeElement === document.body) editor.current?.focus();
      }, 400);
      return () => window.clearTimeout(timer);
    }
    // Loading a default-open chat must not dismiss a project menu or rename.
    // An explicit open retains focus intent until the user chooses another control.
    if (!active?.closest('[aria-modal="true"], .cw-assistant-resizer') &&
        (active === document.body || active?.closest("#canvas-assistant") ||
         active === openFocusTarget.current))
      editor.current?.focus();
    openFocusTarget.current = null;
  }, [open, openRequest, chat.loaded, value.conversationId, promptFocusPending]);
  const displayedAssets = [
    ...new Map(
      [
        ...value.assets,
        ...value.messages.flatMap((message) => message.assets ?? []),
      ].map((asset) => [asset.id, asset]),
    ).values(),
  ];
  const previewKey = displayedAssets
    .filter((asset) => asset.type.startsWith("image/"))
    .map((asset) => `${asset.id}:${asset.fingerprint}`)
    .join("|");
  useEffect(() => {
    let active = true;
    const owned: string[] = [];
    void Promise.all(
      displayedAssets
        .filter((asset) => asset.type.startsWith("image/"))
        .map(async (asset) => {
          let url = "";
          try {
            url = await creationClient(documentId).mediaUrl(asset.id);
          } catch {
            /* The attachment remains available for removal/retry. */
          }
          return [asset.id, url] as const;
        }),
    ).then((entries) => {
      if (active) setAssetPreviews(Object.fromEntries(entries));
    });
    return () => {
      active = false;
      owned.forEach((url) => URL.revokeObjectURL(url));
    };
  }, [documentId, previewKey]);
  useEffect(() => {
    nearBottom.current = true;
    if (log.current) log.current.scrollTop = log.current.scrollHeight;
  }, [value.conversationId]);
  useEffect(() => {
    if (nearBottom.current && log.current)
      log.current.scrollTop = log.current.scrollHeight;
  }, [value.messages, open, results]);
  useEffect(() => () => confirming.current?.abort(), [pending?.id]);
  useEffect(() => {
    if (pending && !stagedCount && !scriptSource) pendingReferences.cancel();
  }, [pending, stagedCount, scriptSource, pendingReferences.cancel]);
  const confirmPending = async (end: number, task?: ScriptTask) => {
    if (!staged || referenceDisabled || confirming.current) return;
    const instruction = task && t(`script.${task}Prompt`);
    const items = task && scriptSource ? [scriptSource] : staged.items;
    const batch = staged,
      before = latest.current.value;
    const abort = new AbortController();
    confirming.current = abort;
    const unchanged = () =>
      !abort.signal.aborted &&
      latest.current.open &&
      !latest.current.answerScope &&
      pendingReferences.isCurrent(batch.id) &&
      latest.current.value.draft === before.draft &&
      latest.current.value.draftContent === before.draftContent &&
      !(task === "adapt" && scriptSource && latest.current.lockedIds.has(scriptSource.nodeId)) &&
      sameStagedPendingReferences(
        latest.current.selectedNodes,
        task ? new Set() : referencedNodeIds,
        items,
      );
    try {
      pendingReferenceInsertion("", 0, items);
      setCheckingReferences(true);
      chat.setError("");
      if (!(await onPrepareReferences()) || !unchanged()) return;
      const insert = (assets: ReferenceAsset[]) => {
        if (!unchanged()) return false;
        const source = assets[0];
        const refresh = task && source && before.draftContent?.some(part =>
          part.type === "reference" && part.binding !== "asset" && part.nodeId === source.nodeId &&
          (part.assetId !== source.id || !part.fingerprint || !fingerprintMatches(source, part.fingerprint)),
        );
        if (refresh && (update?.task !== task || update.assetId !== source.id ||
          update.fingerprint !== source.fingerprint)) {
          setUpdateRequest({ batchId: batch.id, task, assetId: source.id, fingerprint: source.fingerprint });
          return false;
        }
        const skill = instruction && currentRuntime?.supportsSkills !== false &&
          !before.skills?.length && skillCatalog.skills.some(
            item => item.source === "builtin" && item.name === "screenplay",
          ) ? "screenplay" : undefined;
        const added = batch.items.length || refresh ? assets : [];
        if (!editor.current?.insert(added, { start: end, end }, !instruction || !!refresh,
          instruction ? { text: instruction, skill, refresh } : undefined))
          return false;
        pendingReferences.consume(batch.id);
        return true;
      };
      await chat.addNodes(items.map(item => item.node), abort.signal, insert);
    } catch (error) {
      if (!abort.signal.aborted && pendingReferences.isCurrent(batch.id))
        chat.setError(
          error instanceof Error
            ? error.message
            : t("assistant.panel.insertReferenceFailed"),
        );
    } finally {
      if (confirming.current === abort) {
        confirming.current = null;
        setCheckingReferences(false);
      }
    }
  };

  const draft = referenceContent(value.draft, value.assets.map(asset => asset.id), value.assets, value.draftContent, t);
  const content = value.skills?.length && !draft.some(part => part.type === "skill")
    ? [...draft, ...value.skills.map(name => ({ type: "skill" as const, name }))]
    : draft;
  const mentionOptions = open
    ? referenceCandidates(visibleNodes, [])
    : [];
  const chooseMention = async (option: MentionOption, signal: AbortSignal) => {
    if (option.id.startsWith("node:")) {
      const node = nodes.find((item) => `node:${item.id}` === option.id);
      if (!node || !(await onPrepareReferences()) || signal.aborted)
        return null;
      let prepared: ReferenceAsset[] | null = null;
      await chat.addNodes([node], signal, (assets) => {
        prepared = assets;
        return true;
      });
      return prepared;
    }
    const asset = projectReferences.assets.find(
      (item) => assetOptionId(item) === option.id,
    );
    return asset ? [{ ...asset }] : null;
  };

  const upload = (files: File[]) =>
    chat.upload(
      files,
      uploads.prepare,
      (assets) => !latest.current.answerScope && (editor.current?.insert(assets) ?? false),
    );

  function referenceResult(asset: Asset) {
    const input = editor.current;
    if (!input || referenceDisabled) return;
    if (value.draftContent?.some((part) =>
      part.type === "reference" && part.binding === "asset" &&
      part.assetId === asset.id && part.fingerprint === asset.fingerprint
    )) {
      input.focus();
      return;
    }
    // Insert beside a selection so clicking a result keeps any highlighted draft.
    const end = input.caret().end;
    input.insert([pinnedReferenceAsset(asset)], { start: end, end });
  }

  useEffect(() => {setMediaPreview(null);}, [documentId, value.conversationId, open]);
  useEffect(() => {setRevealed(new Set());}, [documentId, value.conversationId]);
  useEffect(() => {
    const closePreview = () => setMediaPreview(null);
    window.addEventListener("resize", closePreview);
    return () => window.removeEventListener("resize", closePreview);
  }, []);
  const resolveAsset = (asset: ChatAsset) => projectReferences.assets.find(item => item.id === asset.id) ?? asset;
  function previewTarget(target: EventTarget | null) {
    if (!(target instanceof Element)) return null;
    const element = target.closest<HTMLElement>("[data-preview-asset], [data-reference]");
    if (!element) return null;
    const assetId = element.dataset.previewAsset ?? JSON.parse(element.dataset.reference!).assetId;
    return {assetId, anchor: element.getBoundingClientRect()};
  }
  const hoveredAsset = mediaPreview && displayedAssets.find(item => item.id === mediaPreview.assetId);

  const projectAssetsButton = !collapsible && (
    <span ref={assetListAnchor} className="cw-asset-list-anchor">
      <button type="button" className="cw-assistant-icon-button" data-chat-project-assets
        aria-label={t("workspaceModes.projectAssets")} title={t("workspaceModes.projectAssets")}
        aria-haspopup="dialog" aria-expanded={projectAssetsOpen}
        onClick={() => setProjectAssetsOpen((previous) => !previous)}>
        <CanvasIcon name="folder" size={18} />
      </button>
    </span>
  );

  const latestTurnId = assistantTurnId(latestReply, displayed.messages.at(-2));
  const latestTrace = latestReply?.role === "assistant" && latestTurnId &&
    new URLSearchParams({
      traceProject: documentId,
      ...(displayed.conversationId ? { conversation: displayed.conversationId } : {}),
      turn: latestTurnId,
      runtime: latestReply.runtime ?? "default",
      ...(latestReply.traceEngine ? { traceEngine: latestReply.traceEngine } : {}),
      ...(latestReply.status === "streaming" ? { live: "1" } : {}),
    });
  const segmentTurns = new Set(displayed.messages.map((message) => message.turnId));
  const { decisionsById, decisionsByMessage, tasksByTurn } = useMemo(() => {
    const decisionsById = new Map<string, DecisionRecord>();
    const decisionsByMessage = new Map<string, DecisionRecord>();
    for (const decision of displayed.decisions ?? []) {
      decisionsById.set(decision.requestId, decision);
      if (!decisionsByMessage.has(decision.messageId)) decisionsByMessage.set(decision.messageId, decision);
    }
    const tasksByTurn = new Map<string, LogicalTaskRecord>();
    for (const task of displayed.tasks ?? []) {
      tasksByTurn.set(task.taskId, task);
      for (const id of task.segmentTurnIds) tasksByTurn.set(id, task);
    }
    return { decisionsById, decisionsByMessage, tasksByTurn };
  }, [displayed.decisions, displayed.tasks]);
  const questionDraft = questionDraftState?.scope === answerScope
    ? questionDraftState.answers
    : {};

  useLayoutEffect(() => {
    if (!activeExpandedDecision || !answerScope) {
      setQuestionDraft(null);
      setActiveQuestionIndex(0);
      return;
    }
    setSlashQuery(null);
    const saved = readQuestionDraft(
      documentId,
      activeExpandedDecision.taskId,
      activeExpandedDecision.requestId,
    );
    setQuestionDraft({ scope: answerScope, answers: saved });
    const firstUnanswered = activeExpandedDecision.questions.findIndex(
      (q) => !isQuestionAnswered(q, saved[q.id]),
    );
    setActiveQuestionIndex(firstUnanswered >= 0 ? firstUnanswered : 0);
  }, [answerScope]);

  const updateQuestionDraft = (
    questionId: string,
    updater: (
      current: QuestionAnswerDraftItem | undefined,
    ) => QuestionAnswerDraftItem,
  ): QuestionGroupDraft => {
    if (!activeExpandedDecision || !answerScope) return questionDraft;
    const next: QuestionGroupDraft = {
      ...questionDraft,
      [questionId]: updater(questionDraft[questionId]),
    };
    writeQuestionDraft(
      documentId,
      activeExpandedDecision.taskId,
      activeExpandedDecision.requestId,
      next,
    );
    setQuestionDraft({ scope: answerScope, answers: next });
    return next;
  };

  const safeQuestionIndex = activeExpandedDecision
    ? Math.min(
        activeQuestionIndex,
        Math.max(0, activeExpandedDecision.questions.length - 1),
      )
    : 0;
  const activeQuestion =
    activeExpandedDecision?.questions[safeQuestionIndex] ?? null;
  const answerText = activeQuestion ? questionDraft[activeQuestion.id]?.composerText ?? "" : "";
  const typedAnswerText = answerText.trim();
  const composerPlaceholder = activeQuestion
    ? activeExpandedDecision!.questions.length > 1
      ? t("assistant.question.composerPlaceholderStep", {
          current: safeQuestionIndex + 1,
          total: activeExpandedDecision!.questions.length,
        })
      : t("assistant.question.composerPlaceholder")
    : undefined;

  const submitComposer = () => {
    nearBottom.current = true;
    if (activeExpandedDecision && activeQuestion) {
      if (locked || chat.changing || !typedAnswerText) return;
      const action = resolveNextAnswerAction(activeExpandedDecision.questions, questionDraft, safeQuestionIndex);
      if (!action) return;
      if ("nextIndex" in action) setActiveQuestionIndex(action.nextIndex);
      else void chat.answerDecision(activeExpandedDecision.requestId, action.answers);
      return;
    }
    pendingReferences.cancel();
    void chat.send();
  };

  return (
    <aside
      id="canvas-assistant"
      className={`cw-assistant-panel${dragOver ? " is-drag-over" : ""}`}
      data-floating={layout.floating || undefined}
      style={layout.floatingStyle}
      aria-label={t("assistant.panel.aria")}
      hidden={!open}
      onScrollCapture={() => setMediaPreview(null)}
      onMouseOver={event => {const target = previewTarget(event.target); if (target) setMediaPreview(previous => previous?.assetId === target.assetId ? previous : target);}}
      onMouseOut={event => {const next = previewTarget(event.relatedTarget); if (!next) setMediaPreview(null);}}
      onFocusCapture={event => {const target = previewTarget(event.target); if (target) setMediaPreview(target);}}
      onBlurCapture={event => {if (!previewTarget(event.relatedTarget)) setMediaPreview(null);}}
      onClickCapture={event => {const target = previewTarget(event.target); if (target) setMediaPreview(target);}}
      onKeyDown={(event) => {
        if (event.key === "Escape" && !event.defaultPrevented) {
          event.preventDefault();
          event.stopPropagation();
          if (mediaPreview) setMediaPreview(null);
          else if (activeExpandedDecision) selectDecision();
          else if (collapsible) onClose();
        }
      }}
      onDragOver={(event) => {
        if (event.dataTransfer.types.includes("Files")) {
          event.preventDefault();
          event.stopPropagation();
          if (!readOnly && !browsing && !answerScope) setDragOver(true);
        }
      }}
      onDragLeave={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null))
          setDragOver(false);
      }}
      onDrop={(event) => {
        if (event.dataTransfer.files.length) {
          event.preventDefault();
          event.stopPropagation();
          setDragOver(false);
          if (!browsing && !answerScope) void upload([...event.dataTransfer.files]);
        }
      }}
    >
      {open && mediaPreview && hoveredAsset && <AttachmentHover key={hoveredAsset.id} projectId={documentId} asset={resolveAsset(hoveredAsset)} anchor={mediaPreview.anchor} />}
      <AssistantConversations
        key={`${documentId}:${open}`}
        activeId={displayed.conversationId}
        messageCount={displayed.messages.length}
        hasDraft={Boolean(displayed.draft.trim() || displayed.assets.length || displayed.skills?.length)}
        projectTitle={documentTitle}
        items={chat.threads}
        runningIds={chat.runningIds}
        loading={chat.threadsLoading}
        error={chat.threadsError}
        disabledReason={sessionDisabledReason}
        actionDisabledReason={sessionActionDisabledReason}
        changing={chat.changing}
        threadBusy={chat.threadBusy}
        cleanupPending={chat.cleanupPending}
        onRefresh={() =>
          void chat.refreshConversations(chat.loaded && !chat.changing)
        }
        onChange={changeConversation}
        onRename={chat.renameThread}
        onDelete={chat.deleteThread}
        onClose={onClose}
        collapsible={collapsible}
        placement={collapsible && !layout.mobile ? layout : undefined}
      />
      <div
        className="cw-assistant-log"
        role="log"
        aria-label={t("assistant.panel.log")}
        aria-live="polite"
        ref={log}
        onScroll={(event) => {
          const el = event.currentTarget;
          nearBottom.current =
            el.scrollHeight - el.scrollTop - el.clientHeight < 80;
        }}
      >
        {browsing && (
          <div role="status" className="cw-assistant-preview">
            <span>{t("assistant.sessions.browsingWhileRunning")}</span>
            <button type="button" onClick={chat.returnToRunningConversation}>
              {t("assistant.sessions.backToRunning")}
            </button>
            <button type="button" disabled={chat.changing || readOnly} onClick={() => void chat.editPreview()}>
              {t("assistant.sessions.editPreview")}
            </button>
          </div>
        )}
        {!displayed.messages.length && (
          <div className="cw-assistant-welcome">
            <div className="cw-assistant-avatar">
              <img src={openDirectorLogo} alt="" />
            </div>
            <h1>{t("assistant.panel.welcomeTitle")}</h1>
            <p>
              {t("assistant.panel.welcomeLead")}
              <br />
              {t("assistant.panel.welcomeBody")}
            </p>
          </div>
        )}
        {displayed.messages.map((message, index) => {
          const previous = displayed.messages[index - 1];
          const messageTurnId = assistantTurnId(message, previous);
          const next = displayed.messages[index + 1];
          const editable = !answerScope && !readOnly && chat.loaded && !chat.changing && message.role === "user" &&
            next?.role === "assistant" &&
            (next.status === "stopped" || next.status === "interrupted") &&
            index === displayed.messages.length - 2 &&
            !chat.sending &&
            !browsing;
          const trace = message.role === "assistant" && message !== latestReply && message.status !== "streaming" &&
            messageTurnId && new URLSearchParams({
              traceProject: documentId,
              ...(displayed.conversationId ? { conversation: displayed.conversationId } : {}),
              turn: messageTurnId,
              runtime: message.runtime ?? "default",
              ...(message.traceEngine ? { traceEngine: message.traceEngine } : {}),
            });
          const hidesSecret = message.role === "user" && !!message.text && maskSecrets(message.text) !== message.text;
          const masked = hidesSecret && !revealed.has(message.id);
          const messageDecision = message.role === "assistant"
            ? decisionsById.get(message.decisionRequestId ?? "") ?? decisionsByMessage.get(message.id)
            : null;
          const messageTask = message.role === "assistant"
            ? tasksByTurn.get(message.taskId ?? "") ?? tasksByTurn.get(messageTurnId ?? "")
            : null;
          const showPlanConfirmation = shouldShowPlanConfirmation(
            messageTask,
            messageDecision?.continuationId && !segmentTurns.has(messageDecision.continuationId) &&
              messageTask?.plan?.updatedAtTurnId === messageDecision.continuationId
              ? messageDecision.continuationId : messageTurnId,
            messageDecision?.status,
          );
          return (
          <article
            key={message.id}
            className={`cw-assistant-message is-${message.role}`}
          >
            {message.role === "assistant" && (
              <div className="cw-assistant-message-heading">
                {!collapsible && <img src={openDirectorLogo} width={20} height={20} alt="" />}
                OpenDirector
                {(() => {
                  const line = replyModelLine(message, chat.runtimes, headingCatalogs, t);
                  return line && <small>{line}</small>;
                })()}
              </div>
            )}
            <div className="cw-assistant-message-text">
              {message.role === "assistant" ? (
                <AssistantReply
                  message={message}
                  thinking={!browsing && chat.thinkingNow}
                  canvas={message.text.includes(canvasMarker) ? {
                    projectId: documentId, visibleNodes, locate: onLocateCanvasItem,
                  } : undefined}
                  compacting={!browsing && chat.compactingNow}
                  t={t}
                  decision={messageDecision}
                  task={messageTask}
                  showPlanConfirmation={showPlanConfirmation}
                  planInputMissing={showPlanConfirmation && !!messageTask && chat.stalePlan(messageTask)}
                  planDrafts={readOnly || browsing ? undefined : chat.planDrafts}
                  decisionExpanded={
                    Boolean(messageDecision) &&
                    activeExpandedDecision?.requestId ===
                      messageDecision?.requestId
                  }
                  busy={locked || chat.changing || chat.sending || chat.peerRunning || chat.submittingDecision}
                  confirming={
                    Boolean(messageTask) &&
                    chat.confirmingTaskId === messageTask?.taskId
                  }
                  conflictNotice={
                    Boolean(messageDecision) &&
                    chat.conflictDecisionIds.includes(
                      messageDecision!.requestId,
                    )
                  }
                  onToggleDecision={readOnly || browsing ? undefined : selectDecision}
                  onContinueDecision={
                    readOnly || browsing
                      ? undefined
                      : (continuationId) => {
                          nearBottom.current = true;
                          void chat.continueDecision(continuationId);
                        }
                  }
                  onConfirmPlan={
                    readOnly || browsing
                      ? undefined
                      : (taskId, planRevision) => {
                          nearBottom.current = true;
                          void chat.confirmPlan(taskId, planRevision);
                        }
                  }
                  onAdjustPlan={readOnly || browsing || chat.peerRunning ? undefined : chat.adjustPlan}
                  onFocusCanvasNode={onFocusCanvasNode}
                  onRevealCanvasNode={onRevealCanvasNode}
                  onMaterializeCanvasAsset={onMaterializeCanvasAsset}
                  onOpenProject={onOpenProject}
                  onResolveCanvasLink={onResolveCanvasLink}
                  onFocusLiveCanvasNode={onFocusLiveCanvasNode}
                  navigationSequence={navigationSequence}
                  onSuggestion={showSuggestions && message === latestReply ? (text) => {
                    if (!latest.current.showSuggestions || latest.current.value !== value) return;
                    editor.current?.replaceText(text);
                  } : undefined}
                />
              ) : message.role === "user" &&
                (message.content || message.assets?.length) ? (
                referenceContent(
                  message.text,
                  (message.assets ?? []).map((asset) => asset.id),
                  message.assets ?? [],
                  message.content,
                  t,
                ).map((part, index) =>
                  part.type === "text" ? (
                    masked ? maskSecrets(part.text) : part.text
                  ) : part.type === "skill" ? (
                    <span key={index} className="cw-chat-skill-token">/{part.name}</span>
                  ) : (
                    <span
                      key={index}
                      className="cw-chat-reference"
                      data-preview-asset={part.assetId}
                    >
                      {assetPreviews[part.assetId] ? (
                        <img src={assetPreviews[part.assetId]} alt="" />
                      ) : (
                        <CanvasIcon
                          name={kindOf(
                            message.assets?.find(
                              (asset) => asset.id === part.assetId,
                            ) ?? ({ type: "text/plain" } as ChatAsset),
                          )}
                          size={18}
                        />
                      )}
                      <span>{part.name}</span>
                    </span>
                  ),
                )
              ) : (
                (masked ? maskSecrets(message.text) : message.text) ||
                (message.status === "streaming"
                  ? !browsing && chat.compactingNow
                    ? t("assistant.activity.compacting")
                    : !browsing && chat.thinkingNow
                      ? t("assistant.activity.thinking")
                      : t("assistant.activity.replying")
                  : assistantFailureText(message, t) || t("assistant.reply.empty"))
              )}
            </div>
            {hidesSecret && (
              <button
                type="button"
                className="cw-assistant-secret-toggle"
                aria-label={t(masked ? "models.service.showKey" : "models.service.hideKey")}
                title={t(masked ? "models.service.showKey" : "models.service.hideKey")}
                onClick={() => setRevealed((previous) => {
                  const next = new Set(previous);
                  if (!next.delete(message.id)) next.add(message.id);
                  return next;
                })}
              >
                <CanvasIcon name={masked ? "preview" : "previewOff"} size={15} />
              </button>
            )}
            {!collapsible && messageTurnId &&
              results.get(messageTurnId)?.map((result) => (
                <AssistantResultCard
                  key={result.resultId ?? result.assetId}
                  projectId={documentId}
                  result={result}
                  readOnly={readOnly}
                  locateDisabled={readOnly && !visibleNodes.some(node => node.id === result.itemId)}
                  referenceDisabled={referenceDisabled}
                  onPreview={onPreviewResult}
                  onReference={referenceResult}
                  onViewOnCanvas={onViewResultOnCanvas}
                  timelines={timelines.get(result.assetId) ?? []}
                  onEdit={onEditResult}
                />
              ))}
            {!collapsible && message.role === "assistant" && message.publishedTimelines?.projectId === documentId &&
              message.publishedTimelines.timelines.map(result => (
                <AssistantTimelineResultCard key={result.editorId} result={result} projectId={documentId}
                  readOnly={readOnly} eventCursor={message.publishedTimelines?.eventCursor} snapshot={snapshot} onEdit={onEditResult} />
              ))}
            {trace && (
              <a className="cw-assistant-message-status cw-assistant-trace-link"
                href={`/?${trace}`} target="_blank" rel="noopener noreferrer">
                {t("assistant.panel.trace")} ↗
              </a>
            )}
            {editable && (
              <button
                type="button"
                className="cw-assistant-message-edit"
                disabled={!!chat.editing}
                onClick={() => chat.beginEdit(message)}
              >
                {t("assistant.panel.editResend")}
              </button>
            )}
            {!!submittedJobs(message).length && (
              <details className="cw-assistant-inherited">
                <summary>
                  {t("assistant.panel.inheritedJobs", {
                    count: submittedJobs(message).length,
                  })}
                </summary>
                <ul>
                  {(message.inheritedJobs ?? []).map((job) => (
                    <li key={job.commandId}>
                      <span>{job.name}</span>
                      {!job.jobId && <small>{t("assistant.panel.inheritedJobNotSubmitted")}</small>}
                    </li>
                  ))}
                </ul>
              </details>
            )}
            {message.role === "user" && !!message.assets?.length && <AttachmentStrip projectId={documentId} assets={message.assets.map(resolveAsset)} />}
            {(message.status === "stopped" ||
              (message.status === "interrupted" && !message.error)) && (
              <small className="cw-assistant-message-status">
                {message.status === "stopped"
                  ? t("assistant.panel.stopped")
                  : t("assistant.panel.interrupted")}
              </small>
            )}
          </article>
        );
        })}
      </div>
      {!browsing && <div className={`cw-assistant-composer-area${chat.editing ? " is-editing" : ""}`}>
        {chat.editing && (
          <div className="cw-assistant-editing" role="status">
            <span>{t("assistant.panel.editingNotice")}</span>
            <button type="button" onClick={chat.cancelEdit}>
              {t("assistant.panel.cancelEdit")}
            </button>
          </div>
        )}
        {readOnly && projectAssetsButton}
        {chat.error && (
          <div className="cw-assistant-error" role="alert">
            <span>{chat.error}</span>
            {!chat.loaded && (
              <button type="button" onClick={chat.reload}>
                {t("assistant.panel.reload")}
              </button>
            )}
            <button
              type="button"
              aria-label={t("assistant.panel.dismissError")}
              onClick={() => chat.setError("")}
            >
              <CanvasIcon name="close" size={14} />
            </button>
          </div>
        )}
        {!catalog.connected && (
          <div className="cw-assistant-error" role="alert">
            <span>{catalog.error || t("assistant.panel.connecting")}</span>
            <button type="button" onClick={() => void catalog.refresh()}>
              {t("assistant.panel.refreshCatalog")}
            </button>
          </div>
        )}
        {activeExpandedDecision &&
          questionDraftState?.scope === answerScope && (
            <QuestionAnswerPanel
              decision={activeExpandedDecision}
              draft={questionDraft}
              activeIndex={safeQuestionIndex}
              submitting={chat.submittingDecision}
              disabled={readOnly || !chat.loaded || chat.changing}
              onChangeIndex={setActiveQuestionIndex}
              onUpdateDraft={updateQuestionDraft}
              onDefer={() => selectDecision()}
              onEditCustomInComposer={(_questionId, text) => {
                editor.current?.replaceText(text);
                editor.current?.focus();
              }}
              onSubmit={async (requestId, answers) => {
                nearBottom.current = true;
                await chat.answerDecision(requestId, answers);
              }}
              t={t}
            />
          )}
        <form
          className={`cw-assistant-composer${activeExpandedDecision ? " is-answering-question" : ""}`}
          aria-label={t("assistant.panel.composer")}
          inert={readOnly}
          onSubmit={(event) => {
            event.preventDefault();
            submitComposer();
          }}
        >
          {staged && !answerScope && (stagedCount > 0 || scriptSource) && (
            <div
              className="cw-pending-references"
              data-pending-references
              aria-label={t(stagedCount ? "assistant.panel.pendingAria" : "script.assistant")}
              aria-busy={checkingReferences || chat.adding}
            >
              <span role="status" className="cw-pending-hint">
                {stagedCount ? (
                  <>
                    {t("assistant.panel.pendingCount", { count: stagedCount })} ·{" "}
                    {t(referenceDisabled ? "assistant.panel.pendingDisabled" : "assistant.panel.pendingHint")}
                  </>
                ) : scriptSource?.title}
              </span>
              {scriptSource ? (
                <details key={staged.id}>
                  <summary title={scriptSource.title + " · " + t("script.assistant")}>
                    <CanvasIcon name="text" size={15} />
                    <span className={stagedCount ? "cw-pending-reference" : undefined}>
                      {stagedCount ? scriptSource.title : t("script.assistant")}
                    </span>
                    <CanvasIcon name="chevron" size={12} />
                  </summary>
                  <div className="cw-script-requests" role="group" aria-label={t("script.assistant")}>
                    {update ? (
                      <>
                        <span role="status">{t("script.versionChanged")}</span>
                        <button
                          type="button"
                          className="cw-script-update"
                          disabled={referenceDisabled}
                          onClick={() => void confirmPending(editingText(content).length, update.task)}
                        >
                          {t("script.updateReference")}
                        </button>
                        <button type="button" disabled={checkingReferences} onClick={() => setUpdateRequest(null)}>
                          {t("common.cancel")}
                        </button>
                      </>
                    ) : (["adapt", "review"] as const).map(task =>
                      task === "adapt" && lockedIds.has(scriptSource.nodeId) ? null : (
                        <button
                          type="button"
                          key={task}
                          disabled={referenceDisabled}
                          title={t(`script.${task}Prompt`)}
                          onClick={() => void confirmPending(editingText(content).length, task)}
                        >
                          {t(`script.${task}`)}
                        </button>
                      )
                    )}
                  </div>
                </details>
              ) : (
                <div className="cw-pending-reference-list">
                  {staged.items.map(item => (
                    <span
                      key={item.nodeId}
                      className={`cw-pending-reference${item.error ? " is-invalid" : ""}`}
                      title={[item.title, item.error].filter(Boolean).join(" · ")}
                    >
                      {item.thumbnail && !item.error ? (
                        <AssetMedia as="img" src={item.thumbnail} alt="" />
                      ) : (
                        <CanvasIcon name={item.kind} size={15} />
                      )}
                      <span>{item.title}</span>
                      {item.error && <small>{item.error}</small>}
                    </span>
                  ))}
                </div>
              )}
              {stagedCount > 1 && <span>{stagedCount}</span>}
              <button
                type="button"
                aria-label={t(stagedCount ? "assistant.panel.pendingCancel" : "common.close")}
                onClick={pendingReferences.cancel}
              >
                <CanvasIcon name="close" size={14} />
              </button>
            </div>
          )}
          <ChatReferenceEditor
            key={activeQuestion ? `${answerScope}:${activeQuestion.id}` : `${documentId}:${value.conversationId}`}
            ref={editor}
            placeholder={composerPlaceholder}
            onSlashChange={answerScope ? undefined : setSlashQuery}
            skillsEnabled={!answerScope && currentRuntime?.supportsSkills !== false}
            scope={answerScope ?? documentId}
            value={answerScope ? (answerText ? [{ type: "text", text: answerText }] : []) : content}
            assets={chat.referenceAssets}
            previews={assetPreviews}
            options={mentionOptions}
            referencesDisabled={!open || referenceDisabled}
            disabled={locked}
            onChoose={chooseMention}
            onPasteReference={answerScope ? undefined : async (part, signal) => {
              if (part.binding === "asset") {
                const asset =
                  projectReferences.assets.find(
                    (asset) => asset.id === part.assetId,
                  ) ??
                  (await loadReferenceCatalog(documentId, signal)).find(
                    (asset) => asset.id === part.assetId,
                  );
                if (
                  !asset ||
                  !part.fingerprint ||
                  !fingerprintMatches(asset, part.fingerprint)
                )
                  throw new Error(t("assistant.error.fixedReferenceMissing"));
                const blob = await creationClient(documentId).blob(asset.id);
                if (!fingerprintMatches(asset, await fingerprint(blob)))
                  throw new Error(t("assistant.error.fixedReferenceFileChanged"));
                return [{ ...asset, binding: "asset" }];
              }
              const source = nodes.find((node) => node.id === part.nodeId);
              if (
                source &&
                part.fingerprint?.startsWith("source:") &&
                part.fingerprint !== nodeReferenceAsset(source).fingerprint
              )
                throw new Error(t("assistant.error.referenceChanged"));
              const option = mentionOptions.find(
                (option) =>
                  option.id === `node:${part.nodeId}` ||
                  option.id ===
                    assetOptionId({
                      id: part.assetId,
                      nodeId: part.nodeId ?? undefined,
                      sourceRole: part.sourceRole,
                    }),
              );
              if (!option && !part.assetId.startsWith("node:")) {
                const inventory = await loadReferenceCatalog(
                  documentId,
                  signal,
                );
                const asset = inventory.find(
                  (asset) =>
                    asset.available &&
                    (part.nodeId
                      ? asset.nodeId === part.nodeId &&
                        asset.sourceRole === part.sourceRole
                      : asset.id === part.assetId),
                );
                if (asset) {
                  const bytes = await creationClient(documentId).blob(asset.id);
                  if (!fingerprintMatches(asset, await fingerprint(bytes)))
                    throw new Error(t("assistant.error.referenceFileChanged"));
                  return [asset];
                }
              }
              if (!option || option.disabledReason)
                throw new Error(
                  option?.disabledReason ||
                    t("assistant.error.referenceVersionUnsupported"),
                );
              return (await chooseMention(option, signal)) ?? [];
            }}
            onOpen={projectReferences.load}
            // Options are the visible canvas nodes, already known here. The
            // catalog only refreshes draft references, so it never blocks them.
            loading={false}
            loadError=""
            onConfirmPending={
              stagedCount > 0 && !answerScope ? (at) => void confirmPending(at.end) : undefined
            }
            onChange={activeQuestion ? (content) => {
              const text = content.map((part) => part.type === "text" ? part.text : "").join("");
              updateQuestionDraft(activeQuestion.id, (item) =>
                applyComposerAnswerInput(item, text),
              );
            } : chat.setContent}
            onPasteFiles={(files) => { if (!answerScope) void upload(files); }}
            onSubmit={submitComposer}
          />
          <div className="cw-assistant-toolbar">
            {!readOnly && projectAssetsButton}
            <button
              type="button"
              className="cw-assistant-icon-button cw-assistant-upload"
              aria-label={t("assistant.panel.upload")}
              title={t("assistant.panel.uploadHint")}
              disabled={referenceDisabled}
              onClick={() => fileInput.current?.click()}
            >
              {collapsible ? (
                <span className="cw-assistant-symbol cw-assistant-symbol-plus" aria-hidden="true">+</span>
              ) : (
                <>
                  <CanvasIcon name="upload" size={16} />
                  <span>{t("assistant.panel.upload")}</span>
                </>
              )}
            </button>
            <button
              type="button"
              className="cw-assistant-icon-button"
              aria-label={t("assistant.panel.mention")}
              title={t("assistant.panel.mentionHint")}
              disabled={referenceDisabled}
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => editor.current?.openPicker()}
            >
              <span className="cw-assistant-symbol cw-assistant-symbol-at" aria-hidden="true">@</span>
            </button>
            <AgentPicker
              projectId={documentId}
              value={value}
              models={catalog.models}
              runtimes={chat.runtimes}
              onRefresh={chat.refreshRuntimes}
              visible={open}
              disabled={readOnly || !chat.loaded}
              initializing={!chat.loaded || !chat.runtimes.length}
              onChange={chat.selectAgent}
              onConfigure={() => onOpenSettings("agent")}
            />
            <SkillPicker
              projectId={documentId}
              catalog={skillCatalog}
              selected={value.skills ?? []}
              slashQuery={slashQuery}
              disabled={locked || Boolean(answerScope) || currentRuntime?.supportsSkills === false}
              onChange={(skills, fromSlash) => editor.current?.setSkill(skills[0] ?? null, fromSlash)}
            />
            <ModelPicker
              includeAgent={false}
              harnessChecking={catalog.harnessChecking}
              models={catalog.generationModels}
              selections={value.modelSelections}
              onStartLocal={catalog.localModels.start}
              disabled={readOnly || !chat.loaded || !catalog.connected}
              onChange={chat.selectMediaModel}
              onConfigure={onOpenSettings}
            />
            <div className="cw-assistant-toolbar-spacer" />
            <ModePicker
              value={chat.taskMode}
              askSupported={chat.askModeSupported}
              disabled={readOnly || !chat.loaded || chat.sending}
              onChange={chat.setTaskMode}
            />
            {chat.sending ? (
              <button
                type="button"
                className="cw-assistant-send"
                aria-label={t("assistant.panel.stop")}
                title={t("assistant.panel.stop")}
                disabled={!chat.started || chat.stopping}
                onClick={() => void chat.stop()}
              >
                <CanvasIcon name="stop" size={16} />
              </button>
            ) : (
              <button
                type="submit"
                className="cw-assistant-send"
                aria-label={t("assistant.panel.send")}
                title={t("assistant.panel.send")}
                disabled={
                  activeExpandedDecision
                    ? locked || chat.changing || !typedAnswerText
                    : !chat.canSend || locked || !value.draft.trim()
                }
              >
                <CanvasIcon name="arrow" size={19} />
              </button>
            )}
          </div>
        </form>
        <div className="cw-assistant-footnote">
          {chat.availabilityIssue ? chat.availabilityIssue : !chat.loaded ? (
            chat.changing
              ? t("assistant.panel.switching")
              : chat.error
                ? t("assistant.panel.loadError")
                : t("assistant.panel.loading")
          ) : chat.runtimes.find((item) => item.id === (value.runtime ?? "default"))?.status === "checking" ? (
            t("assistant.panel.checkingEngine")
          ) : chat.adding ? (
            t("assistant.panel.addingReferences")
          ) : missingAgentModel ? (
            <>
              {t("assistant.agent.noAgentModels")}{" · "}
              <button type="button" onClick={() => onOpenSettings("agent")}>
                {t("assistant.agent.configureModel")}
              </button>
            </>
          ) : (
            `${chat.runtimes.find((item) => item.id === (value.runtime ?? "default"))?.label ?? t("assistant.panel.chooseAgent")}`
          )}
        {latestTrace && (
            <a className="cw-assistant-trace-link cw-assistant-live-trace"
              href={`/?${latestTrace}`} target="_blank" rel="noopener noreferrer">
              {t("assistant.panel.trace")} ↗
            </a>
          )}
        </div>
      </div>}
      {collapsible && !layout.mobile && !layout.floating && (
        <div
          className="cw-assistant-resizer"
          role="separator"
          tabIndex={0}
          aria-label={t("assistant.panel.resize")}
          aria-orientation="vertical"
          aria-valuemin={200}
          aria-valuemax={layout.maxWidth}
          aria-valuenow={layout.width}
          aria-valuetext={t("assistant.panel.resizeValue", {
            width: Math.round(layout.width),
          })}
          title={t("assistant.panel.resizeHint")}
          {...layout.resizer}
        />
      )}
      <input
        ref={fileInput}
        className="sr-only"
        type="file"
        disabled={referenceDisabled}
        multiple
        accept={`image/*,.heic,.heif,video/*,.mkv,audio/*,text/*,.md,.markdown,.txt,.docx,.xlsx,.csv,${XLSX_MIME},application/vnd.openxmlformats-officedocument.wordprocessingml.document`}
        aria-label={t("assistant.panel.selectFiles")}
        onChange={(event) => {
          if (!answerScope && event.target.files?.length) void upload([...event.target.files]);
          event.target.value = "";
        }}
      />
      {dragOver && (
        <div className="cw-assistant-drop">
          <CanvasIcon name="upload" size={28} />
          <span>{t("assistant.panel.dropHint")}</span>
        </div>
      )}
      {projectAssetsOpen && <CreationAssetList
        hidden={!open || collapsible}
        projectId={documentId}
        anchor={assetListAnchor.current}
        onClose={() => setProjectAssetsOpen(false)}
        actions={readOnly ? { kind: "preview", onPreview: onPreviewResult } : {
          kind: "chat",
          referenceDisabled,
          onReference: referenceResult,
          onCreateTimeline: onCreateProjectTimeline,
          onOpenTimeline: onOpenProjectTimeline,
        }}
      />}
      {uploads.dialog}
    </aside>
  );
}
