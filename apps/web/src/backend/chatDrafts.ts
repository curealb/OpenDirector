import { clientPartitionId } from "./api.ts";
import { saveChatDraft, type ChatDraft, type Conversation } from "./chat.ts";

// Only unsaved UI drafts live here; the backend owns persisted conversation state.
const latest = new Map<string, { value: Conversation; submitted: boolean }>();
const pending = new Map<string, Promise<void>>();

/**
 * The draft endpoint validates strictly and rejects unknown members, so send
 * the fields it owns instead of forwarding whatever the view happens to hold.
 * `activeTurnId` in particular is only present on a conversation read while a
 * reply is running; echoing it back made every autosave fail with a 422.
 */
export function draftOf(value: Conversation): ChatDraft {
  return {
    conversationId: value.conversationId,
    clientId: clientPartitionId,
    draft: value.draft,
    draftContent: value.draftContent,
    assets: value.assets,
    thinking: value.thinking,
    builtinModelThinking: value.builtinModelThinking,
    modelSelections: value.modelSelections,
    ...(value.automaticImageSelection === undefined ? {} : { automaticImageSelection: value.automaticImageSelection }),
    runtime: value.runtime,
    runtimeModel: value.runtimeModel,
    harnessModels: value.harnessModels,
    skills: value.skills,
  };
}

export function rememberChat(projectId: string, value: Conversation) {
  if (latest.get(projectId)?.value !== value)
    latest.set(projectId, { value, submitted: false });
}
export function currentChat(projectId: string) {
  return latest.get(projectId)?.value;
}
export function markDraftSubmitted(projectId: string, value: Conversation) {
  const draft = latest.get(projectId);
  if (draft?.value === value) draft.submitted = true;
}
const draftSignature = (value: Conversation | undefined) =>
  value ? JSON.stringify(draftOf(value)) : "";
export async function settleChatDraft(projectId: string): Promise<void> {
  for (;;) {
    const before = draftSignature(latest.get(projectId)?.value);
    await flushChatDraft(projectId);
    if (draftSignature(latest.get(projectId)?.value) === before) return;
  }
}

export function flushChatDraft(projectId: string, { forSend = false } = {}): Promise<void> {
  const draft = latest.get(projectId);
  if (!draft) return pending.get(projectId) ?? Promise.resolve();
  const next = (pending.get(projectId) ?? Promise.resolve())
    .catch(() => {})
    .then(async () => {
      if (draft.submitted && !forSend) return;
      await saveChatDraft(projectId, draftOf(draft.value));
      if (forSend) draft.submitted = true;
    });
  pending.set(projectId, next);
  void next
    .finally(() => {
      if (pending.get(projectId) === next) pending.delete(projectId);
    })
    .catch(() => {});
  return next;
}
