import { useEffect, useLayoutEffect, useRef, useState } from "react";
import openDirectorLogo from "../assets/open_director_logo.png";
import {
  runtimeModels,
  type AssistantModelSelection,
  type ChatAsset,
  type ChatMessage,
  type ModelSelections,
} from "../backend/chat";
import { assistantModelSelection } from "./agentPreferences";
import { assistantFailureText } from "./assistantFailure";
import { creationClient } from "../backend/creationClient.ts";
import { fingerprint } from "../backend/generation.ts";
import type { BackendModels } from "../backend/models";
import type { Asset } from "../contracts/generated.ts";
import { loadReferenceCatalog } from "../backend/referenceCatalog.ts";
import "./assistant-panel.css";
import "./assistant-experience.css";
import "./assistant-workspace.css";
import { AttachmentStrip, AttachmentHover } from "./AssistantMedia";
import { AssistantReply } from "./AssistantReply";
import type { ProjectEditorTarget } from "./assistantResultEditors.ts";
import { AssistantResultCard, AssistantTimelineResultCard } from "./AssistantResultCard";
import { useAssistantResults } from "./useAssistantResults.ts";
import { CreationAssetList } from "./CreationAssetList.tsx";
import { AssistantConversations } from "./AssistantConversations";
import { AgentPicker } from "./AgentPicker";
import { ModePicker, ModelPicker } from "./AssistantPickers";
import { QuestionAnswerPanel } from "./QuestionAnswerPanel.tsx";
import {
  applyComposerAnswerInput,
  applyCustomAnswerText,
  isQuestionAnswered,
  readQuestionDraft,
  resolveNextAnswerAction,
  writeQuestionDraft,
  type QuestionAnswerDraftItem,
  type QuestionGroupDraft,
} from "./questionAnswerDrafts.ts";
import { SkillPicker } from "./SkillPicker";
import { CanvasIcon } from "./CanvasIcon";
import {
  currentReferences,
  fingerprintMatches,
  referenceContent,
  type ReferenceAsset,
} from "./chatReferenceContent.ts";
import {
  ChatReferenceEditor,
  type ChatReferenceEditorHandle,
} from "./ChatReferenceEditor";
import { nodeReferenceAsset } from "./generationReferenceContent.ts";
import { pinnedReferenceAsset } from "./pinnedReferenceAssets.ts";
import type { CanvasNode } from "./model";
import {
  pendingCanvasReferences,
  pendingReferenceInsertion,
  samePendingReferences,
} from "./pendingCanvasReferences.ts";
import { assetOptionId, referenceCandidates } from "./referenceCandidates.ts";
import { type MentionOption } from "./referenceMentions";
import { useAssistantChat } from "./useAssistantChat";
import { needsAgentModel } from "./assistantReadiness.ts";
import type { AssistantLayout } from "./useAssistantLayout";
import { usePendingCanvasReferences } from "./usePendingCanvasReferences.ts";
import { useProjectMentionAssets } from "./useProjectMentionAssets";
import { useReferenceUploads } from "./useReferenceUploads.tsx";
import { useT } from "../i18n/I18nProvider.tsx";
import type { MessageKey } from "../i18n/types.ts";
import { AssetMedia } from "./useAssetMedia.tsx";

function kindOf(asset: ChatAsset) {
  return asset.type.startsWith("image/")
    ? "image"
    : asset.type.startsWith("video/")
      ? "video"
      : asset.type.startsWith("audio/")
        ? "audio"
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
  collapsible = true,
  layout,
  selectionRequest,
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
  onEditResult,
}: {
  documentId: string;
  readOnly?: boolean;
  documentTitle: string;
  catalog: BackendModels;
  nodes: CanvasNode[];
  visibleNodes: CanvasNode[];
  selectedNodes: CanvasNode[];
  open: boolean;
  collapsible?: boolean;
  layout: AssistantLayout;
  selectionRequest: number;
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
  onViewResultOnCanvas: (asset: Asset, itemId?: string | null) => Promise<void>;
}) {
  const t = useT();
  const chat = useAssistantChat(documentId, catalog, onTurnEnd, t, open, readOnly);
  const { value } = chat;
  const { results, timelines, snapshot } = useAssistantResults(documentId, open && !collapsible, value.messages);
  const [deepseekLabels, setDeepseekLabels] = useState<Record<string, string>>({});
  const hasDeepseekMessages = value.messages.some((message) => message.runtime === "deepseek");
  useEffect(() => {
    const abort = new AbortController();
    let active = true;
    setDeepseekLabels({});
    if (open && hasDeepseekMessages) {
      runtimeModels(documentId, "deepseek", null, abort.signal).then((models) => {
        if (active) setDeepseekLabels(Object.fromEntries(models.map((model) => [model.id, model.label])));
      }).catch(() => {
        // Keep the harness label when its optional model catalog is unavailable.
        if (active) setDeepseekLabels({});
      });
    }
    return () => { active = false; abort.abort(); };
  }, [documentId, hasDeepseekMessages, open]);

  const uploads = useReferenceUploads(documentId);
  const projectReferences = useProjectMentionAssets(documentId);
  const editor = useRef<ChatReferenceEditorHandle>(null);
  const assetListAnchor = useRef<HTMLSpanElement>(null);
  const [projectAssetsOpen, setProjectAssetsOpen] = useState(false);
  const [slashQuery, setSlashQuery] = useState<string | null>(null);
  const [dismissedDecisionIds, setDismissedDecisionIds] = useState<string[]>(
    [],
  );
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
  );
  const pending = pendingReferences.pending;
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
  const locked =
    readOnly ||
    !chat.loaded ||
    chat.adding ||
    checkingReferences ||
    (chat.sending && !chat.started);
  const latestReply = value.messages.at(-1);
  const showSuggestions = open && !locked && !chat.changing && !chat.sending &&
    chat.canSend && !pending && latestReply?.status === "complete";
  const latest = useRef({ value, selectedNodes, open, showSuggestions });
  latest.current = { value, selectedNodes, open, showSuggestions };
  const currentRuntime = chat.runtimes.find((item) => item.id === (value.runtime ?? "default"));
  const missingAgentModel = needsAgentModel(chat.loaded, currentRuntime, !!chat.agent);
  const referenceDisabled =
    readOnly || !chat.loaded || chat.adding || checkingReferences || chat.sending;
  const sessionDisabledReason = readOnly ? t("canvas.workspace.preview.mode") : chat.changing
    ? t("assistant.sessions.disabled.switching")
    : !chat.loaded
      ? t("assistant.sessions.disabled.loading")
      : chat.sending
        ? t("assistant.sessions.disabled.sending")
        : chat.adding || checkingReferences
          ? t("assistant.sessions.disabled.adding")
          : "";
  const changeConversation = async (id?: string, create = false) => {
    if (sessionDisabledReason) return false;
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
  useEffect(() => {
    if (open && !previouslyOpen.current) {
      // A mode change can reveal chat while the user is still editing elsewhere.
      openFocusTarget.current = collapsible ? document.activeElement : null;
    }
    previouslyOpen.current = open;
    if (!open) {
      openFocusTarget.current = null;
      return;
    }
    if (!chat.loaded) return;
    const active = document.activeElement;
    // Loading a default-open chat must not dismiss a project menu or rename.
    // An explicit open retains focus intent until the user chooses another control.
    if (!active?.closest('[aria-modal="true"]') &&
        (active === document.body || active?.closest("#canvas-assistant") ||
         active === openFocusTarget.current))
      editor.current?.focus();
    openFocusTarget.current = null;
  }, [open, chat.loaded, value.conversationId]);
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
  const confirmPending = async (end: number) => {
    if (!pending || referenceDisabled || confirming.current) return;
    const batch = pending,
      before = latest.current.value;
    const abort = new AbortController();
    confirming.current = abort;
    const unchanged = () =>
      !abort.signal.aborted &&
      latest.current.open &&
      pendingReferences.isCurrent(batch.id) &&
      latest.current.value.draft === before.draft &&
      latest.current.value.draftContent === before.draftContent &&
      samePendingReferences(
        pendingCanvasReferences(latest.current.selectedNodes),
        batch.items,
      );
    try {
      pendingReferenceInsertion("", 0, batch.items);
      setCheckingReferences(true);
      chat.setError("");
      if (!(await onPrepareReferences()) || !unchanged()) return;
      await chat.addNodes(
        batch.items.map((item) => item.node),
        abort.signal,
        (assets) => {
          if (!unchanged()) return false;
          if (!editor.current?.insert(assets, { start: end, end }, true))
            return false;
          pendingReferences.consume(batch.id);
          return true;
        },
      );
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

  const mentionOptions = open
    ? referenceCandidates(visibleNodes, []).map((option) => ({
        ...option,
        disabledReason:
          option.disabledReason ||
          (value.assets.length >= 64 &&
          !value.assets.some((asset) => option.id === assetOptionId(asset))
            ? t("assistant.panel.mentionLimit")
            : null),
      }))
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
      (assets) => editor.current?.insert(assets) ?? false,
    );

  function referenceResult(asset: Asset) {
    const input = editor.current;
    if (!input || referenceDisabled || chat.changing) return;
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

  const latestUser = value.messages.at(-2);
  const latestTurnId =
    latestReply?.role === "assistant"
      ? (latestReply.turnId ??
        (latestUser?.role === "user" ? latestUser.id : undefined))
      : undefined;
  const latestTrace = latestReply?.role === "assistant" && latestTurnId &&
    new URLSearchParams({
      traceProject: documentId,
      ...(value.conversationId ? { conversation: value.conversationId } : {}),
      turn: latestTurnId,
      runtime: latestReply.runtime === "default" ? "opencode" : latestReply.runtime ?? "opencode",
      ...(latestReply.status === "streaming" ? { live: "1" } : {}),
    });
  const decisionsById = new Map(
    (value.decisions ?? []).map((item) => [item.requestId, item]),
  );
  const tasksById = new Map(
    (value.tasks ?? []).map((item) => [item.taskId, item]),
  );
  const latestWaitingDecision =
    [...(value.decisions ?? [])]
      .reverse()
      .find((item) => item.status === "waiting_input") ?? null;
  const activeExpandedDecision =
    !readOnly &&
    latestWaitingDecision &&
    !dismissedDecisionIds.includes(latestWaitingDecision.requestId)
      ? latestWaitingDecision
      : null;
  const answerScope = activeExpandedDecision
    ? `${documentId}:${activeExpandedDecision.taskId}:${activeExpandedDecision.requestId}`
    : null;
  const questionDraft = questionDraftState?.scope === answerScope
    ? questionDraftState.answers
    : {};

  useEffect(() => {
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
  const composerReferencesDisabled = referenceDisabled || Boolean(answerScope);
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
      if (locked || chat.changing || chat.submittingDecision || !typedAnswerText) return;
      const nextDraft = updateQuestionDraft(activeQuestion.id, (prev) =>
        applyCustomAnswerText(prev, typedAnswerText),
      );
      const action = resolveNextAnswerAction(activeExpandedDecision.questions, nextDraft, safeQuestionIndex);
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
          else if (activeExpandedDecision)
            setDismissedDecisionIds((ids) =>
              ids.includes(activeExpandedDecision.requestId)
                ? ids
                : [...ids, activeExpandedDecision.requestId],
            );
          else if (collapsible) onClose();
        }
      }}
      onDragOver={(event) => {
        if (event.dataTransfer.types.includes("Files")) {
          event.preventDefault();
          event.stopPropagation();
          if (!readOnly && !answerScope) setDragOver(true);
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
          if (!answerScope) void upload([...event.dataTransfer.files]);
        }
      }}
    >
      {open && mediaPreview && hoveredAsset && <AttachmentHover key={hoveredAsset.id} projectId={documentId} asset={resolveAsset(hoveredAsset)} anchor={mediaPreview.anchor} />}
      <AssistantConversations
        key={`${documentId}:${open}`}
        activeId={value.conversationId}
        messageCount={value.messages.length}
        hasDraft={Boolean(value.draft.trim() || value.assets.length || value.skills?.length)}
        projectTitle={documentTitle}
        items={chat.threads}
        loading={chat.threadsLoading}
        error={chat.threadsError}
        disabledReason={sessionDisabledReason}
        changing={chat.changing}
        onRefresh={() =>
          void chat.refreshConversations(chat.loaded && !chat.changing)
        }
        onChange={changeConversation}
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
        {!value.messages.length && (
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
        {value.messages.map((message, index) => {
          const previous = value.messages[index - 1];
          const messageTurnId =
            message.role === "assistant"
              ? (message.turnId ??
                (previous?.role === "user" ? previous.id : undefined))
              : undefined;
          const next = value.messages[index + 1];
          const editable = !readOnly && chat.loaded && !chat.changing && message.role === "user" &&
            next?.role === "assistant" &&
            (next.status === "stopped" || next.status === "interrupted") &&
            index === value.messages.length - 2 &&
            !chat.sending;
          const trace = message.role === "assistant" && message !== latestReply && message.status !== "streaming" &&
            messageTurnId && new URLSearchParams({
              traceProject: documentId,
              ...(value.conversationId ? { conversation: value.conversationId } : {}),
              turn: messageTurnId,
              runtime: message.runtime === "default" ? "opencode" : message.runtime ?? "opencode",
            });
          const messageDecision =
            message.role === "assistant"
              ? ((message.decisionRequestId
                  ? decisionsById.get(message.decisionRequestId)
                  : undefined) ??
                value.decisions?.find((item) => item.messageId === message.id) ??
                null)
              : null;
          const messageTask =
            message.role === "assistant"
              ? ((message.taskId ? tasksById.get(message.taskId) : undefined) ??
                (messageTurnId
                  ? value.tasks?.find(
                      (item) =>
                        item.taskId === messageTurnId ||
                        item.segmentTurnIds.includes(messageTurnId),
                    )
                  : undefined) ??
                null)
              : null;
          const showPlanConfirmation = Boolean(
            messageTask?.plan &&
              messageTurnId &&
              messageTask.plan.updatedAtTurnId === messageTurnId &&
              (!messageDecision ||
                messageDecision.status === "completed" ||
                messageDecision.status === "invalidated"),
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
                {(message.modelIsCliDefault || message.model) && <small>{message.modelIsCliDefault
                  ? t("assistant.agent.cliDefault")
                  : message.runtime === "deepseek" && message.model
                  ? (deepseekLabels[message.model] ?? "DeepSeek Harness")
                  : message.model}</small>}
              </div>
            )}
            <div className="cw-assistant-message-text">
              {message.role === "assistant" ? (
                <AssistantReply
                  message={message}
                  thinking={chat.thinkingNow}
                  t={t}
                  decision={messageDecision}
                  task={messageTask}
                  showPlanConfirmation={showPlanConfirmation}
                  decisionExpanded={
                    Boolean(messageDecision) &&
                    activeExpandedDecision?.requestId ===
                      messageDecision?.requestId
                  }
                  busy={readOnly || chat.sending || chat.submittingDecision}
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
                  onToggleDecision={
                    readOnly
                      ? undefined
                      : (requestId) =>
                          setDismissedDecisionIds((ids) =>
                            ids.filter((id) => id !== requestId),
                          )
                  }
                  onContinueDecision={
                    readOnly
                      ? undefined
                      : (continuationId) => {
                          nearBottom.current = true;
                          void chat.continueDecision(continuationId);
                        }
                  }
                  onConfirmPlan={
                    readOnly
                      ? undefined
                      : (taskId, planRevision) => {
                          nearBottom.current = true;
                          void chat.confirmPlan(taskId, planRevision);
                        }
                  }
                  onAdjustPlan={
                    readOnly
                      ? undefined
                      : (taskId, planRevision) => {
                          void chat.adjustPlan(taskId, planRevision);
                        }
                  }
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
                    part.text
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
                message.text ||
                (message.status === "streaming"
                  ? chat.thinkingNow
                    ? t("assistant.activity.thinking")
                    : t("assistant.activity.replying")
                  : assistantFailureText(message, t) || t("assistant.reply.empty"))
              )}
            </div>
            {!collapsible && message.role === "assistant" && previous?.role === "user" &&
              results.get(previous.id)?.map((result) => (
                <AssistantResultCard
                  key={result.resultId ?? result.assetId}
                  projectId={documentId}
                  result={result}
                  readOnly={readOnly}
                  locateDisabled={readOnly && !visibleNodes.some(node => node.id === result.itemId)}
                  referenceDisabled={referenceDisabled || chat.changing}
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
      <div className={`cw-assistant-composer-area${chat.editing ? " is-editing" : ""}`}>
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
          activeExpandedDecision.status === "waiting_input" && (
            <QuestionAnswerPanel
              decision={activeExpandedDecision}
              draft={questionDraft}
              activeIndex={safeQuestionIndex}
              submitting={chat.submittingDecision}
              disabled={readOnly || !chat.loaded || chat.changing}
              onChangeIndex={setActiveQuestionIndex}
              onUpdateDraft={updateQuestionDraft}
              onDefer={() =>
                setDismissedDecisionIds((ids) =>
                  ids.includes(activeExpandedDecision.requestId)
                    ? ids
                    : [...ids, activeExpandedDecision.requestId],
                )
              }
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
          {pending && !answerScope && (
            <div
              className="cw-pending-references"
              data-pending-references
              aria-label={t("assistant.panel.pendingAria")}
              aria-busy={checkingReferences || chat.adding}
            >
              <div className="cw-pending-reference-heading">
                <span role="status">
                  {t("assistant.panel.pendingCount", { count: pending.items.length })} ·{" "}
                  {referenceDisabled
                    ? t("assistant.panel.pendingDisabled")
                    : t("assistant.panel.pendingHint")}
                </span>
                <button
                  type="button"
                  aria-label={t("assistant.panel.pendingCancel")}
                  onClick={pendingReferences.cancel}
                >
                  <CanvasIcon name="close" size={16} />
                </button>
              </div>
              <div className="cw-pending-reference-list">
                {pending.items.map((item) => (
                  <div
                    key={item.nodeId}
                    className={`cw-pending-reference${item.error ? " is-invalid" : ""}`}
                    title={item.error ?? item.title}
                  >
                    {item.thumbnail && !item.error ? (
                      <AssetMedia as="img" src={item.thumbnail} alt="" />
                    ) : (
                      <CanvasIcon name={item.kind} size={20} />
                    )}
                    <span>{item.title}</span>
                    {item.error && (
                      <small className="cw-pending-reference-error">
                        {item.error}
                      </small>
                    )}
                  </div>
                ))}
              </div>
            </div>
          )}
          <ChatReferenceEditor
            key={activeQuestion ? `${answerScope}:${activeQuestion.id}` : `${documentId}:${value.conversationId}`}
            ref={editor}
            placeholder={composerPlaceholder}
            onSlashChange={answerScope ? undefined : setSlashQuery}
            skillsEnabled={!answerScope && currentRuntime?.supportsSkills !== false}
            scope={answerScope ?? documentId}
            value={(() => {
              if (answerScope) return answerText ? [{ type: "text", text: answerText }] : [];
              const content = referenceContent(value.draft, value.assets.map(asset => asset.id), value.assets, value.draftContent, t);
              return value.skills?.length && !content.some(part => part.type === "skill") ? [...content, ...value.skills.map(name => ({type: "skill" as const, name}))] : content;
            })()}
            assets={chat.referenceAssets}
            previews={assetPreviews}
            options={mentionOptions}
            referencesDisabled={!open || composerReferencesDisabled}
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
              pending && !answerScope ? (at) => void confirmPending(at.end) : undefined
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
          {!answerScope && <AttachmentStrip projectId={documentId} assets={value.assets.map(resolveAsset)} />}
          <div className="cw-assistant-toolbar">
            {!readOnly && projectAssetsButton}
            <button
              type="button"
              className="cw-assistant-icon-button cw-assistant-upload"
              aria-label={t("assistant.panel.upload")}
              title={t("assistant.panel.uploadHint")}
              disabled={composerReferencesDisabled || value.assets.length >= 64}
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
              disabled={composerReferencesDisabled}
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
              selected={value.skills ?? []}
              slashQuery={slashQuery}
              disabled={locked || Boolean(answerScope) || currentRuntime?.supportsSkills === false}
              onChange={(skills, fromSlash) => editor.current?.setSkill(skills[0] ?? null, fromSlash)}
            />
            <ModelPicker
              includeAgent={false}
              models={catalog.models}
              selections={value.modelSelections}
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
                    ? locked ||
                      chat.changing ||
                      chat.submittingDecision ||
                      !typedAnswerText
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
      </div>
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
        disabled={readOnly}
        multiple
        accept="image/*,.heic,.heif,video/*,.mkv,audio/*,text/*,.md,.markdown,.txt"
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
          referenceDisabled: referenceDisabled || chat.changing,
          onReference: referenceResult,
          onCreateTimeline: onCreateProjectTimeline,
          onOpenTimeline: onOpenProjectTimeline,
        }}
      />}
      {uploads.dialog}
    </aside>
  );
}
