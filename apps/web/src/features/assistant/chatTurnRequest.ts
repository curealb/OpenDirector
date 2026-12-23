import { assistantModelSelection } from "./agentPreferences.ts";
import type {
  AgentRuntime,
  Conversation,
  ModelSelections,
  Thinking,
} from "../../backend/chat.ts";
import type { ReferenceContent } from "./chatReferenceContent";

export interface ChatEditing {
  turnId: string;
  conversationId: string;
  saved: Pick<Conversation, "draft" | "draftContent" | "assets" | "skills">;
}

export interface TurnRequest {
  id: string;
  conversationId?: string;
  modelId?: string;
  runtime: AgentRuntime;
  runtimeModel?: string | null;
  text: string;
  content?: ReferenceContent | null;
  assets: string[];
  thinking: Thinking;
  modelSelections: ModelSelections;
  automaticImageSelection?: boolean;
  skills: string[];
  revisionOf?: string;
  expectedRevision?: number;
}

export function turnRequest(
  input: Conversation,
  {
    id,
    modelId,
    editing,
    revision,
  }: {
    id: string;
    modelId?: string;
    editing: ChatEditing | null;
    revision?: number;
  },
): TurnRequest {
  return {
    id,
    conversationId: input.conversationId,
    ...assistantModelSelection(input, modelId),
    text: input.draft,
    content: input.draftContent,
    assets: input.assets.map((asset) => asset.id),
    modelSelections: input.modelSelections,
    automaticImageSelection: input.automaticImageSelection,
    skills: input.skills ?? [],
    ...(editing
      ? { revisionOf: editing.turnId, expectedRevision: revision }
      : {}),
  };
}
