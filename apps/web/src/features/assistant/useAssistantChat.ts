import { availabilityBlocker } from "../../backend/availability.ts";
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { assistantModelSelection, preferredMediaModel, rememberAgentSelection, rememberMediaSelection, restoreAgentSelection } from "./agentPreferences";
import { errorMessage } from "../../backend/api";
import {
  attachChat,
  ChatTurnEnded,
  type ChatEvent,
  streamedText,
  conversation,
  conversations,
  activateConversation,
  deleteConversation,
  renameConversation,
  type ConversationSummary,
  chatRuntimeInventory,
  chatRuntimeStatus,
  type AgentRuntime,
  type RuntimeInfo,
  streamChat,
  stopChat,
  type ChatAsset,
  type Conversation,
  type ChatMessage,
  type ModelSelections,
  conversationIsEmpty,
} from "../../backend/chat";
import { flushChatDraft, rememberChat } from "../../backend/chatDrafts";
import { getActiveLocale } from "../../i18n/messages.ts";
import type { BackendModels } from "../../backend/models";
import { loadNodeReferences } from "../../backend/referenceCatalog.ts";
import { isGenerationModel } from "../../backend/rules";
import { resolveGenerationModel } from "../providers/modelResolution.ts";
import {
  contentText,
  referenceContent,
  referenceIds,
  type ReferenceAsset,
  type ReferenceContent,
} from "./chatReferenceContent.ts";
import type { CanvasNode } from "../providers/model";
import { pendingCanvasReferences } from "../canvas/pendingCanvasReferences.ts";
import type { Translate } from "../../i18n/I18nProvider.tsx";
import { turnRequest, type ChatEditing } from "./chatTurnRequest.ts";

export interface ProjectChatAsset extends ReferenceAsset {
  kind: string;
}
export const attachment = ({
  id,
  name,
  type,
  size,
  fingerprint,
}: ChatAsset): ChatAsset => ({ id, name, type, size, fingerprint });
const pendingKey = (conversationId: string) =>
  `opendirector.chat.revision.${conversationId}`;
const pendingTurnId = (conversationId: string) => {
  try {
    const store = globalThis.sessionStorage;
    if (!store) return undefined;
    return store.getItem(pendingKey(conversationId)) ?? undefined;
  } catch {
    return undefined;
  }
};
const rememberPendingTurnId = (conversationId: string, id?: string) => {
  try {
    const store = globalThis.sessionStorage;
    if (!store) return;
    if (id) store.setItem(pendingKey(conversationId), id);
    else store.removeItem(pendingKey(conversationId));
  } catch {
  }
};

const empty = (): Conversation => ({
  messages: [],
  draft: "",
  assets: [],
  thinking: "auto",
  modelSelections: {},
});

/** A streaming reply is interrupted unless its turn is still running on the server. */
function restoreConversation(
  projectId: string,
  saved: Conversation,
  running = false,
): Conversation {
  return {
    ...restoreAgentSelection(projectId, saved),
    messages: saved.messages.map(message => message.status === "streaming" && !running
      ? { ...message, status: "interrupted" } : message),
  };
}

export function useAssistantChat(
  projectId: string,
  catalog: BackendModels,
  onTurnEnd: () => void,
  t: Translate,
  open: boolean,
  readOnly = false,
) {
  const [value, setValue] = useState<Conversation>(empty);
  const [runtimes, setRuntimes] = useState<RuntimeInfo[]>([]);
  const mode = readOnly ? "preview" : "edit";
  const [loadedMode, setLoadedMode] = useState<typeof mode | null>(null);
  const loaded = loadedMode === mode;
  const [runtimesLoading, setRuntimesLoading] = useState(true);
  const [loadAttempt, setLoadAttempt] = useState(0);
  const [sending, setSending] = useState(false);
  const [started, setStarted] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [adding, setAdding] = useState(false);
  const [thinkingNow, setThinkingNow] = useState(false);
  const [threads, setThreads] = useState<ConversationSummary[]>([]);
  const [threadsLoading, setThreadsLoading] = useState(false);
  const [threadsError, setThreadsError] = useState("");
  const [changing, setChanging] = useState(false);
  const [threadBusy, setThreadBusy] = useState<string | null>(null);
  const [cleanupPending, setCleanupPending] = useState(0);
  const [editing, setEditing] = useState<ChatEditing | null>(null);
  const switching = useRef(false);
  const [error, setError] = useState("");
  const displayError = (text: string) =>
    getActiveLocale() === "en-US" && /[\u3400-\u9fff]/.test(text)
      ? t("assistant.error.replyFailed")
      : text;
  const alive = useRef(false);
  const controller = useRef<AbortController | null>(null);
  const uploadController = useRef<AbortController | null>(null);
  const listController = useRef<AbortController | null>(null);
  const submitting = useRef(false);
  const uploading = useRef(false);
  const turnId = useRef<string | null>(null);
  const resume = useRef<(turn: string) => Promise<void>>(async () => {});
  const current = useRef(value);
  current.current = value;
  // Retain metadata for editor undo after a reference is removed from the draft.
  const knownAssets = useRef(new Map<string, ReferenceAsset>());
  value.assets.forEach((asset) =>
    knownAssets.current.set(asset.id, {
      ...knownAssets.current.get(asset.id),
      ...asset,
    }),
  );
  const setContent = (
    content: ReferenceContent,
    added: ReferenceAsset[] = [],
  ) => {
    added.forEach((asset) => knownAssets.current.set(asset.id, asset));
    const assets = referenceIds(content).map((id) => {
      const asset = knownAssets.current.get(id);
      if (!asset) throw new Error(t("assistant.error.referenceMissing"));
      return attachment(asset);
    });
    setValue((previous) => ({
      ...previous,
      draft: contentText(content, false, t),
      draftContent: content,
      skills: content.flatMap(part => part.type === "skill" ? [part.name] : []),
      assets,
    }));
  };
  const onEnd = useRef(onTurnEnd);
  onEnd.current = onTurnEnd;

  const canWrite = useRef(!readOnly);
  canWrite.current = !readOnly;
  const refreshConversations = useCallback(async (saveDraft = false) => {
    listController.current?.abort();
    const abort = new AbortController();
    listController.current = abort;
    setThreadsLoading(true);
    setThreadsError("");
    try {
      if (saveDraft && canWrite.current) {
        rememberChat(projectId, current.current);
        await flushChatDraft(projectId);
        abort.signal.throwIfAborted();
      }
      const list = await conversations(projectId, abort.signal);
      if (!abort.signal.aborted && alive.current) setThreads(list.items);
    } catch (reason) {
      if (!abort.signal.aborted && alive.current)
        setThreadsError(
          t("assistant.error.threads", { detail: errorMessage(reason) }),
        );
    } finally {
      if (listController.current === abort && alive.current) {
        listController.current = null;
        setThreadsLoading(false);
      }
    }
  }, [projectId]);

  useEffect(() => {
    alive.current = true;
    let cancelled = false;
    setLoadedMode(null);
    setRuntimes([]);
    setRuntimesLoading(true);
    setError("");
    const discovery = new AbortController();
    void chatRuntimeInventory(projectId, discovery.signal)
      .then((available) => {
        if (!cancelled) setRuntimes(available);
      })
      .catch((reason) => {
        if (!cancelled)
          setError(
            t("assistant.error.runtimes", { detail: errorMessage(reason) }),
          );
      })
      .finally(() => {
        if (!cancelled) setRuntimesLoading(false);
      });
    void refreshConversations();
    void conversation(projectId)
      .then(({ conversation: saved, activeTurnId }) => {
        if (cancelled) return;
        setValue(restoreConversation(projectId, saved, Boolean(activeTurnId)));
        setLoadedMode(mode);
        // Navigation only detached the previous view; pick the run back up.
        if (activeTurnId) void resume.current(activeTurnId);
      })
      .catch((reason) => {
        if (!cancelled)
          setError(
            t("assistant.error.conversation", { detail: errorMessage(reason) }),
          );
      });
    return () => {
      cancelled = true;
      discovery.abort();
      alive.current = false;
      // Closing the stream detaches this view only; the server keeps the
      // turn running. Release the turn now so the next project starts idle.
      controller.current?.abort();
      controller.current = null;
      submitting.current = false;
      turnId.current = null;
      setSending(false);
      setStarted(false);
      setStopping(false);
      setThinkingNow(false);
      uploadController.current?.abort();
      listController.current?.abort();
    };
  }, [projectId, loadAttempt, refreshConversations, mode]);

  useEffect(() => {
    if (loaded && !runtimesLoading && runtimes.length && value.runtime &&
        !runtimes.some((item) => item.id === value.runtime)) {
      setError(t("assistant.error.runtimeRemoved"));
    }
  }, [loaded, runtimesLoading, runtimes, value.runtime]);

  useLayoutEffect(() => {
    if (loaded && !readOnly) rememberChat(projectId, value);
  }, [projectId, loaded, value, readOnly]);
  useEffect(() => {
    if (
      readOnly || !loaded ||
      !runtimes.some((item) => item.id === (value.runtime ?? "default"))
    )
      return;
    const timer = window.setTimeout(() => {
      void flushChatDraft(projectId).catch((reason) => {
        if (alive.current)
          setError(
            t("assistant.error.draft", { detail: errorMessage(reason) }),
          );
      });
    }, 180);
    return () => clearTimeout(timer);
  }, [
    projectId,
    loaded,
    value.conversationId,
    value.draft,
    value.draftContent,
    value.assets,
    value.thinking,
    value.builtinModelThinking,
    value.modelSelections,
    value.skills,
    value.runtime,
    value.runtimeModel,
    value.harnessModels,
    runtimes,
    readOnly,
  ]);

  useEffect(() => {
    if (!loaded || !catalog.connected || sending) return;
    setValue((previous) => {
      const selections = { ...previous.modelSelections };
      let changed = false;
      for (const kind of ["agent", "image", "video", "audio"] as const) {
        const options = catalog.models.filter(
          (model) => model.kind === kind && isGenerationModel(model),
        );
        const preferred = kind === "agent" ? undefined
          : preferredMediaModel(projectId, previous.conversationId, kind, options);
        let next = preferred ?? selections[kind];
        if (!options.some((model) => model.id === next)) {
          // Canvas creation uses the same deterministic generation fallback
          // before the assistant conversation has loaded. Loading the picker
          // must not silently change that choice to the API's first row.
          const resolution = kind === "agent" ? null
            : resolveGenerationModel({}, kind, catalog.models);
          next = kind === "agent" ? options[0]?.id ?? null
            : resolution?.status === "default" ? resolution.modelConfigId : null;
        }
        if (selections[kind] !== next) {
          selections[kind] = next;
          changed = true;
        }
      }
      return changed ? { ...previous, modelSelections: selections } : previous;
    });
  }, [projectId, loaded, catalog.connected, catalog.models, sending]);

  const agent = catalog.models.find(
    (model) =>
      model.kind === "agent" && model.id === value.modelSelections.agent,
  );
  const currentRuntime = runtimes.find(
    (item) => item.id === (value.runtime ?? "default"),
  );
  const refreshRuntimes = useCallback(async (runtime: AgentRuntime, signal?: AbortSignal, force = false) => {
    try {
      const status = await chatRuntimeStatus(projectId, runtime, signal, force);
      if (!signal?.aborted && alive.current)
        setRuntimes((items) => items.map((item) => item.id === runtime ? status : item));
    } catch (reason) {
      if (!signal?.aborted && alive.current)
        setRuntimes((items) => items.map((item) => item.id === runtime ? { ...item, status: "unknown" } : item));
      throw reason;
    }
  }, [projectId]);

  const runtimeToCheck = currentRuntime?.status === "checking" ? currentRuntime.id : null;
  useEffect(() => {
    if (!open || !loaded || runtimesLoading || !runtimeToCheck) return;
    const abort = new AbortController();
    void refreshRuntimes(runtimeToCheck, abort.signal).catch(() => {});
    return () => abort.abort();
  }, [open, loaded, runtimesLoading, runtimeToCheck, refreshRuntimes]);

  const checkCapabilities = catalog.refreshAvailability;
  useEffect(() => {
    if (open && currentRuntime?.modelSource === "settings" && agent) void checkCapabilities([agent.id]);
  }, [open, currentRuntime?.modelSource, agent?.id, checkCapabilities]);
  const availabilityIssue = currentRuntime?.modelSource === "settings" ? availabilityBlocker(agent, "text_response") : null;
  const canSend =
    !availabilityIssue &&
    currentRuntime?.status === "ready" &&
    !!currentRuntime.available &&
    (currentRuntime.modelSource === "cli" || !!agent);
  const addAssets = (assets: ChatAsset[]) => {
    assets.forEach((asset) =>
      knownAssets.current.set(asset.id, attachment(asset)),
    );
    setValue((previous) => {
      const merged = [
        ...new Map(
          [...previous.assets, ...assets.map(attachment)].map((asset) => [
            asset.id,
            asset,
          ]),
        ).values(),
      ];
      const content = referenceContent(
        previous.draft,
        merged.map((asset) => asset.id),
        merged,
        previous.draftContent,
        t,
      );
      return {
        ...previous,
        draft: contentText(content, false, t),
        draftContent: content,
        assets: referenceIds(content).map((id) => knownAssets.current.get(id)!),
      };
    });
  };
  const add = async (
    read: (signal: AbortSignal) => Promise<ReferenceAsset[]>,
    externalSignal?: AbortSignal,
    commit?: (assets: ReferenceAsset[]) => boolean | Promise<boolean>,
  ) => {
    if (
      !canWrite.current ||
      !loaded ||
      switching.current ||
      uploading.current ||
      submitting.current ||
      externalSignal?.aborted
    )
      return false;
    uploading.current = true;
    const abort = new AbortController();
    const cancel = () => abort.abort();
    externalSignal?.addEventListener("abort", cancel, { once: true });
    uploadController.current = abort;
    setAdding(true);
    setError("");
    try {
      const assets = await read(abort.signal);
      abort.signal.throwIfAborted();
      if (!alive.current || !canWrite.current) return false;
      if (commit) {
        setAdding(false);
        return await commit(assets);
      }
      addAssets(assets);
      return true;
    } catch (reason) {
      if (alive.current && !abort.signal.aborted)
        setError(displayError(errorMessage(reason)));
      return false;
    } finally {
      externalSignal?.removeEventListener("abort", cancel);
      uploading.current = false;
      if (uploadController.current === abort) uploadController.current = null;
      if (alive.current) setAdding(false);
    }
  };
  const upload = (
    files: File[],
    prepare: (files: File[], signal: AbortSignal) => Promise<ReferenceAsset[]>,
    commit?: (assets: ReferenceAsset[]) => boolean | Promise<boolean>,
  ) => add((signal) => prepare(files, signal), undefined, commit);
  const addNodes = (
    nodes: CanvasNode[],
    signal?: AbortSignal,
    commit?: (assets: ReferenceAsset[]) => boolean | Promise<boolean>,
  ) =>
    add(
      async (signal) => {
        const invalid = pendingCanvasReferences(nodes).filter(
          (item) => item.error,
        );
        if (invalid.length)
          throw new Error(
            t("assistant.error.batchNotInserted", {
              detail: invalid
                .map((item) => `${item.title}：${item.error}`)
                .join(" "),
            }),
          );
        {
          // The canvas was saved before this, so the server resolves the nodes'
          // current media itself and checks each file against its recorded
          // fingerprint; media reads also refuse changed bytes. Neither a full
          // canvas re-read nor downloading and hashing every file is needed.
          const catalog = await loadNodeReferences(
            projectId,
            nodes.map((node) => node.id),
            signal,
          );
          return nodes.flatMap((node) => {
            const assets = catalog.filter(
              (asset) => asset.nodeId === node.id && asset.available,
            );
            if (!assets.length)
              throw new Error(t("assistant.error.noUsableAssets"));
            return assets;
          });
        }
      },
      signal,
      commit,
    );

  const send = async () => {
    if (
      !canWrite.current ||
      !loaded ||
      switching.current ||
      submitting.current ||
      uploading.current ||
      !canSend ||
      !current.current.draft.trim()
    )
      return;
    const input = current.current;
    const revising = editing;
    const pending =
      revising && input.conversationId
        ? pendingTurnId(input.conversationId)
        : undefined;
    const id = pending || crypto.randomUUID();
    if (revising && input.conversationId)
      rememberPendingTurnId(input.conversationId, id);
    // The previous POST can have been committed while its start frame never
    // reached this client. Before sending it again, look for that turn in the
    // saved conversation and attach to it instead of duplicating the request.
    if (revising && input.conversationId && pending === id) {
      let saved: { conversation: Conversation; activeTurnId: string | null };
      try {
        saved = await conversation(projectId);
      } catch (reason) {
        if (alive.current) setError(displayError(errorMessage(reason)));
        return;
      }
      const committed = saved.conversation.messages.some((message) => message.id === id);
      if (saved.activeTurnId === id || committed) {
        if (alive.current) setError("");
        let recovered = false;
        if (saved.activeTurnId === id) {
          const accepted = await follow(id, async (turn, signal, onEvent) => {
            try {
              await attachChat(projectId, turn, signal, onEvent, t);
            } catch (reason) {
              if (!(reason instanceof ChatTurnEnded)) throw reason;
              if (!alive.current || signal.aborted) return;
              try {
                // The preflight saw this turn active, but it finished before
                // attach. Re-read the conversation instead of restoring the
                // preflight snapshot, which may miss the final reply.
                const { conversation: latest } = await conversation(projectId);
                if (alive.current)
                  setValue(restoreConversation(projectId, latest));
                recovered = true;
              } catch (readReason) {
                // The turn may still be committed, so keep the pending id and
                // edit state: a retry must be able to attach again instead of
                // posting a second turn.
                if (alive.current)
                  setError(displayError(errorMessage(readReason)));
              }
            }
          });
          // Only a stream that confirmed the turn, or a successful read-back,
          // may clear the retry state. An attach that failed before its start
          // frame leaves the committed turn reachable from the next send.
          recovered = recovered || accepted;
        } else if (alive.current) {
          setValue(restoreConversation(projectId, saved.conversation));
          recovered = true;
        }
        if (!recovered) return;
        rememberPendingTurnId(input.conversationId);
        setEditing(null);
        return;
      }
    }
    const accepted = await follow(id, async (turn, signal, onEvent) => {
      await flushChatDraft(projectId);
      await streamChat(
        projectId,
        turnRequest(input, {
          id: turn,
          modelId: agent?.id,
          editing: revising,
          revision: input.revision,
        }),
        signal,
        onEvent,
        t,
      );
    });
    if (revising && accepted) {
      if (input.conversationId) rememberPendingTurnId(input.conversationId);
      setEditing(null);
    }
  };
  const beginEdit = (turn: ChatMessage) => {
    if (submitting.current || !loaded) return;
    const input = current.current;
    setEditing({
      turnId: turn.id,
      conversationId: input.conversationId ?? "",
      saved: {
        draft: input.draft,
        draftContent: input.draftContent,
        assets: input.assets,
        skills: input.skills,
      },
    });
    const assets = (turn.assets ?? []).flatMap((asset) => {
      const known = knownAssets.current.get(asset.id);
      return known ? [attachment(known)] : [attachment(asset)];
    });
    assets.forEach((asset) => knownAssets.current.set(asset.id, asset));
    const next: Conversation = {
      ...input,
      draft: turn.text,
      draftContent: referenceContent(
        turn.text,
        (turn.assets ?? []).map((asset) => asset.id),
        turn.assets ?? [],
        turn.content,
        t,
      ),
      assets,
      skills: turn.skills ?? input.skills,
    };
    current.current = next;
    rememberChat(projectId, next);
    setValue(next);
    setError("");
  };
  const cancelEdit = () => {
    if (!editing) return;
    const next: Conversation = { ...current.current, ...editing.saved };
    current.current = next;
    rememberChat(projectId, next);
    setValue(next);
    if (next.conversationId) rememberPendingTurnId(next.conversationId);
    setEditing(null);
    setError("");
  };
  /** Re-attach to a turn that kept running while this project was not shown. */
  resume.current = async (id: string) => {
    if (switching.current || submitting.current) return;
    await follow(id, async (turn, signal, onEvent) => {
      try {
        await attachChat(projectId, turn, signal, onEvent, t);
      } catch (reason) {
        if (!(reason instanceof ChatTurnEnded)) throw reason;
        // It finished in between: the saved conversation has the final reply.
        const { conversation: saved } = await conversation(projectId);
        if (alive.current && !signal.aborted)
          setValue(restoreConversation(projectId, saved));
      }
    });
  };
  const follow = async (
    id: string,
    run: (
      id: string,
      signal: AbortSignal,
      onEvent: (event: ChatEvent) => void,
    ) => Promise<void>,
  ) => {
    submitting.current = true;
    setSending(true);
    setStarted(false);
    setError("");
    setThinkingNow(false);
    const abort = new AbortController();
    controller.current = abort;
    turnId.current = id;
    const assistantId = crypto.randomUUID();
    let accepted = false;
    try {
      await run(
        id,
        abort.signal,
        (event) => {
          if (event.type === "start") {
            accepted = true;
            const conversationId = event.conversation.conversationId;
            if (conversationId) {
              const pending = pendingTurnId(conversationId);
              if (pending && event.conversation.messages.some((message) => message.id === pending))
                rememberPendingTurnId(conversationId);
            }
          }
          if (!alive.current) return;
          if (event.type === "start") {
            setStarted(true);
            // Accept the server's draft reset while keeping current picker selections.
            setValue((previous) => ({
              ...previous,
              conversationId: event.conversation.conversationId,
              draft: event.conversation.draft,
              draftContent: event.conversation.draftContent,
              assets: event.conversation.assets,
              skills: event.conversation.skills,
              revision: event.conversation.revision,
              messages: event.conversation.messages.map((message) =>
                message.status === "streaming"
                  ? {
                      ...message,
                      id: assistantId,
                    }
                  : message,
              ),
            }));
          } else if (event.type === "delta" || event.type === "replace") {
            setThinkingNow(false);
            setValue((previous) => ({
              ...previous,
              messages: previous.messages.map((message) =>
                message.id === assistantId
                  ? { ...message, text: streamedText(message.text, event) }
                  : message,
              ),
            }));
          } else if (event.type === "sources") {
            setValue((previous) => ({
              ...previous,
              messages: previous.messages.map((message) => message.id === assistantId
                ? { ...message, sources: Array.from(new Map([
                    ...event.sources.map((source) => [source.id, source] as const),
                    ...(message.sources ?? []).map((source) => [source.id, source] as const),
                  ]).values()) }
                : message),
            }));
          } else if (event.type === "thinking") setThinkingNow(true);
          else if (event.type === "plan") {
            setValue((previous) => ({
              ...previous,
              messages: previous.messages.map((message) => message.id === assistantId
                ? { ...message, plan: event.entries } : message),
            }));
          } else if (event.type === "tool") {
            setThinkingNow(false);
            const { type, ...tool } = event;
            setValue((previous) => ({
              ...previous,
              messages: previous.messages.map((message) => {
                if (message.id !== assistantId) return message;
                const tools = [...(message.tools ?? [])];
                const index = tools.findIndex((item) => item.id === tool.id);
                if (index < 0) tools.push(tool);
                else tools[index] = tool;
                return { ...message, tools };
              }),
            }));
            if (event.status !== "running") onEnd.current();
          } else if (event.type === "end") {
            const messages = event.conversation?.messages;
            // The reply can finish before the next draft reaches autosave.
            if (messages) setValue((previous) => ({ ...previous, messages }));
            if (event.error) setError(displayError(event.error));
          }
        },
      );
    } catch (reason) {
      if (alive.current && !abort.signal.aborted)
        setError(displayError(errorMessage(reason)));
    } finally {
      // A newer view may already own these refs after a project switch.
      if (controller.current === abort) {
        submitting.current = false;
        turnId.current = null;
        controller.current = null;
      }
      if (alive.current && !abort.signal.aborted) {
        // Aborting only detaches this view (project switch, unmount); the
        // turn keeps running on the server and is resumed on return.
        setSending(false);
        setStarted(false);
        setStopping(false);
        setThinkingNow(false);
        onEnd.current();
        void refreshConversations();
      }
    }
    return accepted;
  };
  const openConversation = async (id: string, create = false): Promise<boolean> => {
    const saved = restoreConversation(
      projectId,
      await activateConversation(projectId, id, create),
    );
    if (!alive.current) return false;
    knownAssets.current.clear();
    current.current = saved;
    rememberChat(projectId, saved);
    setValue(saved);
    setThinkingNow(false);
    void refreshConversations();
    return true;
  };
  const changeConversation = async (
    id?: string,
    create = false,
  ): Promise<boolean> => {
    if (!canWrite.current || !loaded || submitting.current || uploading.current || switching.current)
      return false;
    if (create && conversationIsEmpty(current.current)) return true;
    if (!create && current.current.conversationId === id) return true;
    id ??= crypto.randomUUID();
    switching.current = true;
    setChanging(true);
    setLoadedMode(null);
    setError("");
    let opened = false;
    try {
      rememberChat(projectId, current.current);
      await flushChatDraft(projectId);
      opened = await openConversation(id, create);
      return opened;
    } catch (reason) {
      if (alive.current) setError(errorMessage(reason));
      return false;
    } finally {
      switching.current = false;
      if (alive.current) {
        setChanging(false);
        setLoadedMode(mode);
      }
    }
  };
  const renameThread = async (id: string, title: string): Promise<boolean> => {
    if (!canWrite.current || !loaded || threadBusy !== null || switching.current)
      return false;
    setThreadBusy(id);
    setThreadsError("");
    try {
      const saved = await renameConversation(projectId, id, title.trim());
      if (!alive.current || saved.id !== id) return false;
      setThreads((list) =>
        list.map((item) => (item.id === id ? saved : item)),
      );
      return true;
    } catch (reason) {
      if (alive.current) setThreadsError(errorMessage(reason));
      return false;
    } finally {
      if (alive.current) setThreadBusy(null);
    }
  };
  const deleteThread = async (id: string): Promise<boolean> => {
    if (!canWrite.current || !loaded || threadBusy !== null || switching.current)
      return false;
    const removingActive = current.current.conversationId === id;
    setThreadBusy(id);
    setThreadsError("");
    try {
      const next = await deleteConversation(projectId, id);
      if (!alive.current) return false;
      setThreads(next.items);
      setCleanupPending(next.cleanupPending?.length ?? 0);
      if (!removingActive) return true;
      controller.current?.abort();
      controller.current = null;
      turnId.current = null;
      setSending(false);
      setStarted(false);
      setStopping(false);
      switching.current = true;
      setChanging(true);
      setLoadedMode(null);
      let opened = false;
      try {
        opened = await openConversation(next.activeId);
        return opened;
      } catch (reason) {
        if (alive.current)
          setError(
            t("assistant.error.conversation", { detail: errorMessage(reason) }),
          );
        return false;
      } finally {
        switching.current = false;
        if (alive.current) {
          setChanging(false);
          if (opened) setLoadedMode(mode);
        }
      }
    } catch (reason) {
      if (alive.current) setThreadsError(errorMessage(reason));
      return false;
    } finally {
      if (alive.current) setThreadBusy(null);
    }
  };
  const stop = async () => {
    if (!canWrite.current || !turnId.current || stopping) return;
    setStopping(true);
    try {
      await stopChat(projectId, turnId.current);
    } catch (reason) {
      if (alive.current) {
        setError(
          t("assistant.error.stop", { detail: errorMessage(reason) }),
        );
        setStopping(false);
      }
    }
  };
  const updateSelection = (next: Conversation) => {
    current.current = next;
    rememberChat(projectId, next);
    setValue(next);
    setError("");
  };
  return {
    value,
    runtimes,
    runtimesLoading,
    refreshRuntimes,
    selectAgent: (patch: Partial<Conversation>) => {
      const next = {...current.current, ...patch};
      rememberAgentSelection(projectId, next);
      updateSelection(next);
    },
    selectMediaModel: (kind: keyof ModelSelections, id: string) => {
      if (kind === "agent") return;
      const previous = current.current;
      rememberMediaSelection(projectId, previous.conversationId, kind, id);
      updateSelection({ ...previous, modelSelections: { ...previous.modelSelections, [kind]: id } });
    },
    setContent,
    referenceAssets: [...knownAssets.current.values()],
    loaded,
    sending,
    started,
    stopping,
    thinkingNow,
    threads,
    threadsLoading,
    threadsError,
    refreshConversations,
    changing,
    changeConversation,
    threadBusy,
    cleanupPending,
    renameThread,
    deleteThread,
    error,
    setError,
    agent,
    canSend,
    availabilityIssue,
    adding,
    upload,
    addNodes,
    addAssets,
    send,
    editing,
    beginEdit,
    cancelEdit,
    stop,
    reload: () => setLoadAttempt((n) => n + 1),
  };
}
